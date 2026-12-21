from __future__ import annotations

import datetime
import difflib
from dataclasses import dataclass, field
from pathlib import Path
from zipfile import BadZipFile

import openpyxl
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.worksheet.formula import ArrayFormula

from .diagnostics import DiagnosticBag, SourceLoc

BLOCK_CANONICAL_COLS = [
    "Kind",
    "Offset",
    "RegName",
    "FieldName",
    "Bits",
    "Access",
    "Reset",
    "Shadow",
    "Enum",
    "RDL_Props",
    "Desc",
]

MAP_CANONICAL_COLS = [
    "Kind",
    "InstName",
    "BaseAddr",
    "WindowSize",
    "SourceType",
    "SourcePath",
    "TopName",
    "Desc",
]

_EXCEL_FORMULA_ERRORS = frozenset(
    {
        "#REF!",
        "#NAME?",
        "#VALUE!",
        "#N/A",
        "#DIV/0!",
        "#NUM!",
        "#NULL!",
    }
)


@dataclass
class SheetData:
    file: str
    sheet: str
    header_directives: dict[str, tuple[str, str, SourceLoc, SourceLoc]] = field(default_factory=dict)
    # key -> (b_val, c_val, b_loc, c_loc)
    header_row_idx: int = 0
    col_names: dict[str, str] = field(default_factory=dict)  # col_letter -> header_name
    rows: list[tuple[int, dict[str, str]]] = field(default_factory=list)  # (1-based row, {col_letter: str})
    excel_time_cells: set[tuple[int, str]] = field(default_factory=set)

    def cell_loc(self, row: int, col_letter: str, context: str | None = None) -> SourceLoc:
        return SourceLoc(
            file=self.file,
            sheet=self.sheet,
            row=row,
            col=col_letter,
            col_name=self.col_names.get(col_letter),
            context=context,
        )


_ZERO_WIDTH_TRANS = str.maketrans({
    "\ufeff": "",
    "\u200b": "",
    "\u200c": "",
    "\u200d": "",
    "\u00a0": " ",
})


def _norm_cell(val: object) -> str:
    if val is None:
        return ""
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (datetime.time, datetime.timedelta, datetime.datetime, datetime.date)):
        return str(val)
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    return str(val).translate(_ZERO_WIDTH_TRANS).strip()


def _sheet_has_type_directive(ws: openpyxl.worksheet.worksheet.Worksheet) -> bool:
    limit = min(ws.max_row or 0, 20)
    for r in range(1, limit + 1):
        val = ws.cell(r, 1).value
        if isinstance(val, str) and val.translate(_ZERO_WIDTH_TRANS).strip().lower() == "@type":
            b_val = ws.cell(r, 2).value
            if isinstance(b_val, str) and b_val.translate(_ZERO_WIDTH_TRANS).strip().lower() in ("block", "map"):
                return True
    return False


def load_workbook_checked(path: Path, *, data_only: bool = False) -> openpyxl.Workbook:
    for attempt in range(3):
        try:
            return openpyxl.load_workbook(path, data_only=data_only)
        except BadZipFile as exc:
            if not str(exc).startswith("Bad CRC-32") or attempt == 2:
                raise
    raise AssertionError("unreachable")


def load_sheet(xlsx_path: str | Path, bag: DiagnosticBag, *, sheet_name: str | None = None) -> SheetData | None:
    path = Path(xlsx_path)
    file_str = str(path)

    wb_val = None
    wb_frm = None
    try:
        try:
            wb_val = load_workbook_checked(path, data_only=True)
            wb_frm = load_workbook_checked(path, data_only=False)
        except (OSError, BadZipFile, InvalidFileException, KeyError, ValueError) as exc:
            bag.error(
                "E001_BAD_HEADER",
                SourceLoc(file=file_str, row=1),
                f"无法打开或解析工作簿: {exc}",
                hint="请确认文件为有效的 .xlsx 格式且未损坏。",
            )
            return None

        visible_sheets = [ws for ws in wb_val.worksheets if ws.sheet_state == "visible"]
        if not visible_sheets:
            bag.error(
                "E001_BAD_HEADER",
                SourceLoc(file=file_str, row=1),
                "工作簿中没有可见的工作表。",
                hint="确保至少存在一个非隐藏的工作表（_dropdowns 为隐藏辅助页）。",
            )
            return None

        ws_val = None
        if sheet_name is not None:
            if sheet_name in wb_val.sheetnames:
                ws_val = wb_val[sheet_name]
            else:
                avail = ", ".join(ws.title for ws in visible_sheets)
                bag.error(
                    "E001_BAD_HEADER",
                    SourceLoc(file=file_str, row=1),
                    f"工作簿中未找到指定工作表 '{sheet_name}'。",
                    raw_value=sheet_name,
                    hint=f"可用可见工作表: {avail}。",
                )
                return None
        else:
            first_ws = visible_sheets[0]
            if _sheet_has_type_directive(first_ws) or len(visible_sheets) == 1:
                ws_val = first_ws
            else:
                candidates = [ws for ws in visible_sheets if _sheet_has_type_directive(ws)]
                if len(candidates) == 1:
                    ws_val = candidates[0]
                    bag.info(
                        "I001_SHEET_SELECTED",
                        SourceLoc(file=file_str, sheet=ws_val.title, row=1),
                        f"首个工作表 '{first_ws.title}' 不含 @type，已自动切换至 '{ws_val.title}'。",
                    )
                elif len(candidates) > 1:
                    names_str = ", ".join(ws.title for ws in candidates)
                    bag.error(
                        "E001_BAD_HEADER",
                        SourceLoc(file=file_str, row=1),
                        f"工作簿存在多个包含 @type 的工作表 ({names_str})，请显式指定工作表。",
                        hint=f"请使用 --sheet 指定目标工作表。候选: {names_str}。",
                    )
                    return None
                else:
                    ws_val = first_ws

        resolved_sheet_name = ws_val.title
        ws_frm = wb_frm[resolved_sheet_name]

        # Build merged cell mask (keep only top-left cell)
        blank_coords: set[tuple[int, int]] = set()
        for rng in ws_val.merged_cells.ranges:
            for r in range(rng.min_row, rng.max_row + 1):
                for c in range(rng.min_col, rng.max_col + 1):
                    if (r, c) != (rng.min_row, rng.min_col):
                        blank_coords.add((r, c))

        max_row = ws_val.max_row or 0
        max_col = min(ws_val.max_column or 0, 20)  # never scan hidden col Z (26)

        def is_formula_error_cell(r: int, c: int) -> bool:
            if (r, c) in blank_coords:
                return False
            cell_v = ws_val.cell(r, c)
            if cell_v.data_type == "e":
                return True
            if isinstance(cell_v.value, str) and cell_v.value.strip().upper() in _EXCEL_FORMULA_ERRORS:
                return True
            return False

        data = SheetData(file=file_str, sheet=resolved_sheet_name)

        def read_cell(r: int, c: int) -> str:
            if (r, c) in blank_coords:
                return ""
            cell_v = ws_val.cell(r, c)
            v_val = cell_v.value
            v_frm = ws_frm.cell(r, c).value
            col_l = get_column_letter(c)

            if cell_v.data_type == "e" or (
                isinstance(v_val, str) and v_val.strip().upper() in _EXCEL_FORMULA_ERRORS
            ):
                bag.error(
                    "E005_UNCACHED_FORMULA",
                    SourceLoc(file=file_str, sheet=resolved_sheet_name, row=r, col=col_l),
                    f"单元格包含 Excel 公式求值错误 ({v_val})。",
                    raw_value=str(v_frm if v_frm is not None else v_val),
                    hint="请检查并修复该单元格的 Excel 公式错误后重新保存。",
                )
                return ""

            is_uncached_formula = (
                (isinstance(v_frm, str) and v_frm.startswith("="))
                or (isinstance(v_frm, ArrayFormula) and bool(v_frm.text))
            )
            if v_val is None and is_uncached_formula and cell_v.data_type != "str":
                raw_f = v_frm.text if isinstance(v_frm, ArrayFormula) else v_frm
                bag.error(
                    "E005_UNCACHED_FORMULA",
                    SourceLoc(file=file_str, sheet=resolved_sheet_name, row=r, col=col_l),
                    "单元格包含未缓存求值的 Excel 公式，无法读取结果。",
                    raw_value=str(raw_f),
                    hint="请在 Excel / LibreOffice / WPS 中重新打开并保存文件以刷新公式缓存。",
                )
                return ""
            if isinstance(v_val, (datetime.time, datetime.timedelta, datetime.datetime, datetime.date)):
                data.excel_time_cells.add((r, col_l))
            return _norm_cell(v_val)

        # Locate body header row (Col A == 'kind', case-insensitive)
        header_row = 0
        for r in range(1, max_row + 1):
            a_val = read_cell(r, 1)
            if a_val.startswith("@"):
                key = a_val.lower()
                b_val = read_cell(r, 2)
                c_val = read_cell(r, 3)
                b_loc = SourceLoc(file=file_str, sheet=resolved_sheet_name, row=r, col="B", col_name=key)
                c_loc = SourceLoc(file=file_str, sheet=resolved_sheet_name, row=r, col="C", col_name=key)
                if key in data.header_directives:
                    prev_loc = data.header_directives[key][2]
                    bag.warn(
                        "W001_UNKNOWN_COL",
                        b_loc,
                        f"表头指令 '{key}' 重复定义，后者将覆盖前者。",
                        raw_value=b_val,
                        related_loc=prev_loc,
                        hint="请删除重复的表头指令行。",
                    )
                data.header_directives[key] = (b_val, c_val, b_loc, c_loc)
            elif a_val.lower() == "kind":
                header_row = r
                break

        if header_row == 0:
            bag.error(
                "E001_BAD_HEADER",
                SourceLoc(file=file_str, sheet=resolved_sheet_name, row=1, col="A"),
                "未找到主体表头行（A 列需为 'Kind'）。",
                hint="使用 'csr_gen init' 生成标准 Block 或 Map 模板。",
            )
            return data

        data.header_row_idx = header_row

        # Slice strictly to contiguous non-empty header columns starting at A
        sheet_type = data.header_directives.get("@type", ("", "", None, None))[0].lower()
        canonical = MAP_CANONICAL_COLS if sheet_type == "map" else BLOCK_CANONICAL_COLS
        canonical_lower = {name.lower(): name for name in canonical}

        active_cols: list[tuple[int, str]] = []
        for idx, c in enumerate(range(1, max_col + 1)):
            hdr = read_cell(header_row, c)
            if not hdr:
                break
            col_l = get_column_letter(c)
            if idx >= len(canonical):
                if hdr.startswith(("#", "//")):
                    continue
                bag.warn(
                    "W001_UNKNOWN_COL",
                    SourceLoc(file=file_str, sheet=resolved_sheet_name, row=header_row, col=col_l, col_name=hdr),
                    f"表头第 {idx + 1} 列 '{hdr}' 超出标准 {len(canonical)} 列范围，该列数据将被忽略。",
                    raw_value=hdr,
                    hint=f"请删除标准表头 ({', '.join(canonical)}) 之后的多余列，或以 '#' 开头作为注释列。",
                )
                continue
            data.col_names[col_l] = hdr
            active_cols.append((c, col_l))
            if hdr.lower() not in canonical_lower:
                matches = difflib.get_close_matches(hdr, canonical, n=2, cutoff=0.5)
                hint = f"是否想写 {', '.join(matches)}？" if matches else f"合法列名: {', '.join(canonical)}"
                bag.warn(
                    "W001_UNKNOWN_COL",
                    SourceLoc(file=file_str, sheet=resolved_sheet_name, row=header_row, col=col_l, col_name=hdr),
                    f"表头存在未识别列名 '{hdr}'。",
                    raw_value=hdr,
                    hint=hint,
                )
            elif hdr.lower() != canonical[idx].lower():
                bag.error(
                    "E001_BAD_HEADER",
                    SourceLoc(file=file_str, sheet=resolved_sheet_name, row=header_row, col=col_l, col_name=hdr),
                    f"表头列序错位: 第 {idx + 1} 列应为 '{canonical[idx]}'，实际为 '{hdr}'。",
                    raw_value=hdr,
                    hint=f"请保持标准列序: {', '.join(canonical)}。",
                )

        if len(active_cols) < len(canonical):
            missing_cols = canonical[len(active_cols) :]
            bag.error(
                "E001_BAD_HEADER",
                SourceLoc(file=file_str, sheet=resolved_sheet_name, row=header_row, col="A"),
                f"主体表头缺少必要列: {', '.join(missing_cols)}。",
                hint=f"标准表头需包含全部 {len(canonical)} 列: {', '.join(canonical)}。",
            )

        # Read body rows: inspect Col A first to skip comment lines before reading other cells
        for r in range(header_row + 1, max_row + 1):
            a_is_err = is_formula_error_cell(r, 1)
            a_val = read_cell(r, 1)
            if not a_is_err and (a_val.startswith("#") or a_val.startswith("//")):
                continue

            row_dict: dict[str, str] = {"A": a_val}
            non_empty = bool(a_val)
            for c, col_l in active_cols:
                if c == 1:
                    continue
                val = read_cell(r, c)
                row_dict[col_l] = val
                if val:
                    non_empty = True
            if not non_empty:
                continue
            data.rows.append((r, row_dict))

        return data
    finally:
        if wb_val is not None:
            wb_val.close()
        if wb_frm is not None:
            wb_frm.close()
