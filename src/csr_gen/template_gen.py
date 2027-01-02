from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from zipfile import ZipFile

import openpyxl
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.datavalidation import DataValidation

from .block_parser import VALID_CPUIFS, VALID_RST_STYLES
from .config import AccessMapConfig, load_access_map
from .sheet_design import FONT_MONO, FONT_UI, add_guide_sheet, layout_sheet
from .syntax import is_valid_module_ident

BLOCK_KIND_OPTIONS = [
    "REG",
    "EXT_REG",
    "INTR(raw,en)",
    "INTR(raw,en,force)",
    "INTR(raw,en,stat,force)",
    "INTR(raw,mask,clr)",
    "MEM",
    "REGFILE",
    "REGFILE(external)",
    "END_REGFILE",
    "RSVD",
    "RSVD(razwi)",
    "RSVD(blackbox)",
    "SIGNAL",
    "ENUM",
    "INCLUDE",
    "PROP",
    "BIND",
]

SHADOW_OPTIONS = ["W", "R"]
ENDIAN_OPTIONS = ["bigendian", "littleendian"]
MAP_KIND_OPTIONS = ["SUBMAP", "RSVD", "MEM"]
SRC_TYPE_OPTIONS = ["AUTO", "XLSX", "RDL", "IPXACT", "RAL"]

_ERR_FILL = PatternFill(start_color="FEF2F2", end_color="FEF2F2", fill_type="solid")
_ERR_FONT = Font(name=FONT_UI, color="B91C1C", bold=True)
_ERR_BORDER = Border(
    left=Side(style="thin", color="F87171"),
    right=Side(style="thin", color="F87171"),
    top=Side(style="thin", color="F87171"),
    bottom=Side(style="thin", color="F87171"),
)
_MASK_FILL = PatternFill(start_color="E5E9F0", end_color="E5E9F0", fill_type="solid")
_MASK_FONT = Font(name=FONT_UI, color="94A3B8")
_REQ_FILL = PatternFill(start_color="FFFBEB", end_color="FFFBEB", fill_type="solid")
_REQ_BORDER = Border(
    left=Side(style="thin", color="FCD34D"),
    right=Side(style="thin", color="FCD34D"),
    top=Side(style="thin", color="FCD34D"),
    bottom=Side(style="thin", color="FCD34D"),
)
_SECTION_FILL = PatternFill(start_color="EEF2F6", end_color="EEF2F6", fill_type="solid")
_SECTION_FONT = Font(name=FONT_UI, color="334155", bold=True, italic=True)
_SECTION_BORDER = Border(bottom=Side(style="thin", color="94A3B8"))
_GROUP_BORDER = Border(top=Side(style="thin", color="CBD5E1"), bottom=Side(style="thin", color="F1F5F9"))
_CONT_BORDER = Border(bottom=Side(style="thin", color="F1F5F9"))
_GROUP_FILL = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")


def _add_cf_rule(
    ws: openpyxl.worksheet.worksheet.Worksheet,
    cell_range: str,
    formula: str,
    prio: int,
    *,
    fill: PatternFill | None = None,
    font: Font | None = None,
    border: Border | None = None,
    stop_if_true: bool = True,
) -> int:
    rule = FormulaRule(formula=[formula], fill=fill, font=font, border=border, stopIfTrue=stop_if_true)
    rule.priority = prio
    ws.conditional_formatting.add(cell_range, rule)
    return prio + 1


def _font_color_rule(
    ws: openpyxl.worksheet.worksheet.Worksheet,
    cell_range: str,
    formula: str,
    fg: str,
    prio: int,
) -> int:
    return _add_cf_rule(
        ws,
        cell_range,
        formula,
        prio,
        font=Font(name=FONT_MONO, size=9.5, color=fg, bold=True),
        stop_if_true=False,
    )


def _register_dropdown_list(
    wb: openpyxl.Workbook,
    dd_ws: openpyxl.worksheet.worksheet.Worksheet,
    col_idx: int,
    name: str,
    values: list[str],
) -> None:
    col_l = get_column_letter(col_idx)
    dd_ws.cell(1, col_idx, name)
    for i, val in enumerate(values, start=2):
        dd_ws.cell(i, col_idx, val)
    end_row = max(2, len(values) + 1)
    ref = f"'_dropdowns'!${col_l}$2:${col_l}${end_row}"
    dn = DefinedName(name=name, attr_text=ref)
    wb.defined_names.add(dn)


def _apply_3tier_cf(
    ws: openpyxl.worksheet.worksheet.Worksheet,
    cell_range: str,
    mask_formula: str | None,
    req_formula: str | None,
    first_cell: str,
    base_priority: int,
) -> int:
    prio = base_priority
    if mask_formula:
        r1 = FormulaRule(
            formula=[f'AND({mask_formula},{first_cell}<>"")'],
            fill=_ERR_FILL,
            font=_ERR_FONT,
            border=_ERR_BORDER,
            stopIfTrue=True,
        )
        r1.priority = prio
        ws.conditional_formatting.add(cell_range, r1)
        prio += 1
        r2 = FormulaRule(
            formula=[mask_formula],
            fill=_MASK_FILL,
            font=_MASK_FONT,
            stopIfTrue=False,
        )
        r2.priority = prio
        ws.conditional_formatting.add(cell_range, r2)
        prio += 1
    if req_formula:
        r3 = FormulaRule(
            formula=[f'AND({req_formula},{first_cell}="")'],
            fill=_REQ_FILL,
            border=_REQ_BORDER,
            stopIfTrue=False,
        )
        r3.priority = prio
        ws.conditional_formatting.add(cell_range, r3)
        prio += 1
    return prio


def save_workbook_atomic(wb: openpyxl.Workbook, out: Path, *, overwrite: bool = False) -> Path:
    if out.suffix.lower() != ".xlsx":
        raise ValueError(f"输出文件必须以 .xlsx 结尾: {out}")
    if out.exists():
        if out.is_dir():
            raise IsADirectoryError(f"输出路径是已存在的目录: {out}")
        if not overwrite:
            raise FileExistsError(f"目标文件已存在（如需覆盖请使用 --force）: {out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(out.parent), prefix=f".{out.stem}_", suffix=".xlsx.tmp")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        # Verify the ZIP members before replacing a usable template. Retry one
        # transient checksum failure, but never publish a persistently bad file.
        for _ in range(2):
            wb.save(tmp_path)
            with ZipFile(tmp_path) as archive:
                bad_member = archive.testzip()
            if bad_member is None:
                break
        else:
            raise OSError(f"写入模板时 CRC 校验失败: {bad_member}")
        os.replace(tmp_path, out)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return out


def _sanitize_default_module(stem: str) -> str:
    """Sanitize a filename stem into a valid SystemRDL & SystemVerilog module identifier."""
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", stem).strip("_") or "csr_mod"
    if cleaned[0].isdigit():
        cleaned = f"m_{cleaned}"
    ok, _ = is_valid_module_ident(cleaned)
    if not ok:
        cleaned = f"{cleaned}_mod"
    return cleaned


def generate_block_template(
    output_path: str | Path,
    *,
    with_examples: bool = False,
    cfg: AccessMapConfig | None = None,
    module_name: str | None = None,
    overwrite: bool = False,
) -> Path:
    cfg = cfg or load_access_map()
    out = Path(output_path)
    if out.suffix.lower() != ".xlsx":
        raise ValueError(f"输出文件必须以 .xlsx 结尾: {out}")
    if out.exists() and not overwrite:
        raise FileExistsError(f"目标文件已存在（如需覆盖请使用 --force）: {out}")
    stem = module_name or _sanitize_default_module(out.stem)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"

    # Visible Tab 2: Quick Reference Guide
    add_guide_sheet(wb, cfg, is_block=True)

    # Hidden _dropdowns sheet
    dd = wb.create_sheet("_dropdowns")
    dd.sheet_state = "hidden"
    _register_dropdown_list(wb, dd, 1, "DV_BLOCK_TYPE", ["block"])
    _register_dropdown_list(wb, dd, 2, "DV_REGWIDTH", ["32", "64"])
    _register_dropdown_list(wb, dd, 3, "DV_RST_STYLE", list(VALID_RST_STYLES))
    _register_dropdown_list(wb, dd, 4, "DV_CPUIF", list(VALID_CPUIFS))
    _register_dropdown_list(wb, dd, 5, "DV_BOOL", ["false", "true"])
    _register_dropdown_list(wb, dd, 6, "DV_BLOCK_KIND", BLOCK_KIND_OPTIONS)
    _register_dropdown_list(wb, dd, 7, "DV_FIELD_ACCESS", list(cfg.field_access.keys()))
    _register_dropdown_list(wb, dd, 8, "DV_INTR_EDGE", list(cfg.intr_edge.keys()))
    _register_dropdown_list(wb, dd, 9, "DV_MEM_ACCESS", list(cfg.mem_access.keys()))
    _register_dropdown_list(wb, dd, 10, "DV_SHADOW", SHADOW_OPTIONS)
    _register_dropdown_list(wb, dd, 11, "DV_EMPTY", [""])
    _register_dropdown_list(wb, dd, 12, "DV_ENDIAN", ENDIAN_OPTIONS)

    # Row 1-8 metadata header
    meta_rows = [
        ("@type", "block", "Register definition sheet"),
        ("@module", stem, f"{stem} register block"),
        ("@regwidth", "32", "Default register width in bits"),
        ("@reset", "arst_n", "async_low"),
        ("@cpuif", "apb4-flat", "Bus interface for generated RTL"),
        ("@err_if_bad_addr", "false", "Report unmapped addresses"),
        ("@err_if_bad_rw", "false", "Report invalid reads and writes"),
        ("@parity", "true" if with_examples else "false", "Check parity on stored fields"),
    ]
    layout_sheet(ws, meta_rows)

    # Hidden helper column Z (_eff_kind)
    ws.column_dimensions["Z"].hidden = True
    ws.cell(10, 26, "_eff_kind")
    # Row 11 must NOT reference Z10 ("_eff_kind")
    ws.cell(11, 26, '=IF(OR(LEFT(TRIM(A11),1)="#",LEFT(TRIM(A11),2)="//"),"",IF(A11<>"",UPPER(TRIM(A11)),IF(C11<>"","REG","")))')
    for r in range(12, 1511):
        prev_cont = f'IF(OR(Z{r-1}="REG",Z{r-1}="EXT_REG",LEFT(Z{r-1},4)="INTR",Z{r-1}="ENUM"),Z{r-1},"")'
        ws.cell(
            r,
            26,
            f'=IF(OR(COUNTA(A{r}:K{r})=0,LEFT(TRIM(A{r}),1)="#",LEFT(TRIM(A{r}),2)="//"),{prev_cont},IF(A{r}<>"",UPPER(TRIM(A{r})),IF(C{r}<>"","REG",{prev_cont})))',
        )

    # Data validations (header)
    def add_dv(
        sqref: str,
        formula1: str,
        err_style: str = "stop",
        *,
        prompt_title: str | None = None,
        prompt: str | None = None,
    ) -> None:
        dv = DataValidation(
            type="list",
            formula1=formula1,
            allow_blank=True,
            errorStyle=err_style,
            showErrorMessage=True,
            showInputMessage=bool(prompt),
            promptTitle=prompt_title,
            prompt=prompt,
        )
        ws.add_data_validation(dv)
        dv.add(sqref)

    def add_mask_dv(sqref: str, allow_formula: str) -> None:
        dv = DataValidation(
            type="custom",
            formula1=allow_formula,
            allow_blank=True,
            errorStyle="warning",
            showErrorMessage=True,
            errorTitle="Not used for this row",
            error="This cell is masked for the current Kind / Field / Access and will be ignored. Clear it or continue only if intentional.",
            showInputMessage=False,
        )
        ws.add_data_validation(dv)
        dv.add(sqref)

    add_dv("B1", "=DV_BLOCK_TYPE", "stop")
    add_dv("B3", "=DV_REGWIDTH", "stop")
    add_dv("C4", "=DV_RST_STYLE", "stop")
    add_dv("B5", "=DV_CPUIF", "stop")
    add_dv("B6:B8", "=DV_BOOL", "stop")
    add_dv(
        "A11:A1510",
        "=DV_BLOCK_KIND",
        "information",
        prompt_title="Kind",
        prompt="REG / EXT_REG / INTR(...) / MEM / REGFILE / END_REGFILE / RSVD / SIGNAL / ENUM / BIND. Start with # for a section banner.",
    )
    add_dv(
        "F11:F1510",
        '=IF($Z11="MEM",DV_MEM_ACCESS,IF(OR(AND($D11="",OR($A11<>"",$C11<>"")),TRIM($D11)="rsvd",TRIM($D11)="reserved",TRIM($D11)="-"),DV_EMPTY,IF(LEFT($Z11,4)="INTR",DV_INTR_EDGE,IF(OR($Z11="REG",$Z11="EXT_REG",$Z11=""),DV_FIELD_ACCESS,DV_EMPTY))))',
        "information",
        prompt_title="Access",
        prompt="Field policy (RW, RO, W1C, RW1, CNT_RO...), INTR edge (POS/NEG/LEVEL/NONSTICKY), or MEM (RW/RO/WO). See Guide tab.",
    )
    add_dv(
        "H11:H1510",
        '=IF(AND($Z11="REG",OR($A11<>"",$C11<>"")),DV_SHADOW,DV_EMPTY)',
        "information",
        prompt_title="Shadow",
        prompt="Available on REG first rows: select W or R, or type W:<trigger> / R:<trigger> (e.g. W:vsync_commit).",
    )

    # Interactive warning-level DataValidations on free-text masked columns (kept <= 255 chars for Excel OOXML)
    add_mask_dv(
        "B11:B1510",
        '=NOT(OR(AND($A11="",$C11="",$Z11<>""),$Z11="END_REGFILE",$Z11="SIGNAL",$Z11="ENUM",$Z11="INCLUDE",$Z11="PROP",$Z11="BIND"))',
    )
    add_mask_dv(
        "C11:C1510",
        '=NOT(OR(AND($A11="",$C11="",$Z11<>""),$Z11="END_REGFILE",$Z11="PROP",$Z11="BIND"))',
    )
    add_mask_dv(
        "D11:D1510",
        '=OR($Z11="",$Z11="REG",$Z11="EXT_REG",LEFT($Z11,4)="INTR",$Z11="ENUM")',
    )
    add_mask_dv(
        "E11:E1510",
        '=OR($Z11="",$Z11="MEM",LEFT($Z11,4)="RSVD",AND(OR($Z11="REG",$Z11="EXT_REG",LEFT($Z11,4)="INTR"),OR($D11<>"",AND($A11="",$C11=""))))',
    )
    forbid_reset_names = [k for k, spec in cfg.field_access.items() if spec.reset_policy == "forbidden"]
    forbid_dv_clause = "".join(f',TRIM($F11)<>"{k}"' for k in forbid_reset_names)
    g_dv_base = '=OR($Z11="",AND(OR($Z11="REG",$Z11="EXT_REG",LEFT($Z11,4)="INTR",$Z11="ENUM"),OR($D11<>"",AND($A11="",$C11="")),TRIM($D11)<>"rsvd",TRIM($D11)<>"reserved",TRIM($D11)<>"-"'
    g_dv_formula = f"{g_dv_base}{forbid_dv_clause}))"
    if len(g_dv_formula) > 255:
        g_dv_formula = f"{g_dv_base}))"
    add_mask_dv("G11:G1510", g_dv_formula)
    add_mask_dv(
        "I11:I1510",
        '=OR($Z11="",AND(OR($Z11="REG",$Z11="EXT_REG"),OR($D11<>"",AND($A11="",$C11="")),TRIM($D11)<>"rsvd",TRIM($D11)<>"reserved",TRIM($D11)<>"-"))',
    )
    add_mask_dv(
        "J11:J1510",
        '=NOT(OR($Z11="END_REGFILE",LEFT($Z11,4)="RSVD",$Z11="ENUM",$Z11="INCLUDE",AND($A11="",$C11="",OR(TRIM($D11)="rsvd",TRIM($D11)="reserved",TRIM($D11)="-"))))',
    )

    # 5-layer Conditional formatting (Row 11:1510), all gated by COUNTA($A11:$K11)>0
    active_gate = 'COUNTA($A11:$K11)>0,LEFT(TRIM($A11),1)<>"#",LEFT(TRIM($A11),2)<>"//"'
    rf_cond = 'LEFT($Z11,7)="REGFILE",$Z11="EXT_REGFILE"'
    hdr_no_field = 'AND($D11="",OR($A11<>"",$C11<>""))'
    forbid_reset_acc = [
        f'UPPER(TRIM($F11))="{k.upper()}"'
        for k, spec in cfg.field_access.items()
        if spec.reset_policy == "forbidden"
    ]
    forbid_reset_expr = ",".join(forbid_reset_acc) if forbid_reset_acc else "FALSE"
    zero_only_acc = [
        f'UPPER(TRIM($F11))="{k.upper()}"'
        for k, spec in cfg.field_access.items()
        if spec.reset_policy == "zero_only"
    ]
    raw_masks = {
        "B": 'OR(AND($A11="",$C11="",$Z11<>""),$Z11="END_REGFILE",$Z11="SIGNAL",$Z11="ENUM",$Z11="INCLUDE",$Z11="PROP",$Z11="BIND")',
        "C": 'OR(AND($A11="",$C11="",$Z11<>""),$Z11="END_REGFILE",$Z11="PROP",$Z11="BIND")',
        "D": f'OR($Z11="MEM",{rf_cond},$Z11="END_REGFILE",LEFT($Z11,4)="RSVD",$Z11="SIGNAL",$Z11="INCLUDE",$Z11="PROP",$Z11="BIND")',
        "E": f'OR({rf_cond},$Z11="END_REGFILE",$Z11="SIGNAL",$Z11="ENUM",$Z11="INCLUDE",$Z11="PROP",$Z11="BIND",AND({hdr_no_field},OR($Z11="REG",$Z11="EXT_REG",LEFT($Z11,4)="INTR")))',
        "F": f'OR({rf_cond},$Z11="END_REGFILE",LEFT($Z11,4)="RSVD",$Z11="SIGNAL",$Z11="ENUM",$Z11="INCLUDE",$Z11="PROP",$Z11="BIND",LOWER(TRIM($D11))="rsvd",LOWER(TRIM($D11))="reserved",TRIM($D11)="-",AND({hdr_no_field},OR($Z11="REG",$Z11="EXT_REG",LEFT($Z11,4)="INTR")))',
        "G": f'OR($Z11="MEM",{rf_cond},$Z11="END_REGFILE",LEFT($Z11,4)="RSVD",$Z11="SIGNAL",$Z11="INCLUDE",$Z11="PROP",$Z11="BIND",{forbid_reset_expr},LOWER(TRIM($D11))="rsvd",LOWER(TRIM($D11))="reserved",TRIM($D11)="-",AND({hdr_no_field},OR($Z11="REG",$Z11="EXT_REG",LEFT($Z11,4)="INTR",$Z11="ENUM")))',
        "H": f'OR(AND($A11="",$C11="",$Z11<>""),$Z11="EXT_REG",LEFT($Z11,4)="INTR",$Z11="MEM",{rf_cond},$Z11="END_REGFILE",LEFT($Z11,4)="RSVD",$Z11="SIGNAL",$Z11="ENUM",$Z11="INCLUDE",$Z11="PROP",$Z11="BIND")',
        "I": f'OR(LEFT($Z11,4)="INTR",$Z11="MEM",{rf_cond},$Z11="END_REGFILE",LEFT($Z11,4)="RSVD",$Z11="SIGNAL",$Z11="ENUM",$Z11="INCLUDE",$Z11="PROP",$Z11="BIND",LOWER(TRIM($D11))="rsvd",LOWER(TRIM($D11))="reserved",TRIM($D11)="-",AND({hdr_no_field},OR($Z11="REG",$Z11="EXT_REG")))',
        "J": 'OR($Z11="END_REGFILE",LEFT($Z11,4)="RSVD",$Z11="ENUM",$Z11="INCLUDE",AND($A11="",$C11="",OR(LOWER(TRIM($D11))="rsvd",LOWER(TRIM($D11))="reserved",TRIM($D11)="-")))',
    }
    req_reset_acc = [
        f'UPPER(TRIM($F11))="{k.upper()}"'
        for k, spec in cfg.field_access.items()
        if spec.reset_policy == "required"
    ]
    req_reset_expr = f'AND($D11<>"",$Z11="REG",OR({",".join(req_reset_acc)}))' if req_reset_acc else "FALSE"
    raw_reqs = {
        "C": 'AND($A11<>"",$Z11<>"END_REGFILE",$Z11<>"PROP",$Z11<>"BIND")',
        "D": 'AND($A11="",$C11="",$Z11<>"",OR($Z11="REG",$Z11="EXT_REG",LEFT($Z11,4)="INTR",$Z11="ENUM"))',
        "E": 'OR(AND($D11<>"",OR($Z11="REG",$Z11="EXT_REG",LEFT($Z11,4)="INTR")),$Z11="MEM",LEFT($Z11,4)="RSVD")',
        "F": 'OR($Z11="MEM",AND($D11<>"",LOWER(TRIM($D11))<>"rsvd",LOWER(TRIM($D11))<>"reserved",TRIM($D11)<>"-",OR($Z11="REG",$Z11="EXT_REG",LEFT($Z11,4)="INTR")))',
        "G": f'OR(AND($D11<>"",$Z11="ENUM"),{req_reset_expr})',
        "J": 'OR($Z11="PROP",$Z11="BIND")',
    }
    masks = {k: f"AND({active_gate},{v})" for k, v in raw_masks.items()}
    reqs = {k: f"AND({active_gate},{v})" for k, v in raw_reqs.items()}

    prio = 1
    # Layer 1: Section comment banner (# / //)
    prio = _add_cf_rule(
        ws,
        "A11:K1510",
        'AND(COUNTA($A11:$K11)>0,OR(LEFT(TRIM($A11),1)="#",LEFT(TRIM($A11),2)="//"))',
        prio,
        fill=_SECTION_FILL,
        font=_SECTION_FONT,
        border=_SECTION_BORDER,
        stop_if_true=True,
    )
    # Layer 2: 3-tier error / mask / required rules (before structural borders so red/amber 4-side borders stay intact)
    for col_l in ("B", "C", "D", "E", "F", "G", "H", "I", "J"):
        if col_l == "G" and zero_only_acc:
            zero_only_err = (
                f'AND({active_gate},OR($Z11="REG",$Z11="EXT_REG"),$D11<>"",'
                f'OR({",".join(zero_only_acc)}),G11<>"",'
                'NOT(OR(LOWER(TRIM(G11))="0",LOWER(TRIM(G11))="0x0",LOWER(TRIM(G11))="0x00",'
                'LOWER(TRIM(G11))="\'0",LOWER(TRIM(G11))="1\'b0",LOWER(TRIM(G11))="1\'h0",LOWER(TRIM(G11))="1\'d0")))'
            )
            prio = _add_cf_rule(
                ws,
                "G11:G1510",
                zero_only_err,
                prio,
                fill=_ERR_FILL,
                font=_ERR_FONT,
                border=_ERR_BORDER,
                stop_if_true=True,
            )
        prio = _apply_3tier_cf(
            ws,
            f"{col_l}11:{col_l}1510",
            masks.get(col_l),
            reqs.get(col_l),
            f"{col_l}11",
            prio,
        )
    # Layer 3: Structural row dividers (Border only, stopIfTrue=False; masked cells also receive top/bottom divider)
    prio = _add_cf_rule(
        ws,
        "A11:K1510",
        f'AND({active_gate},OR($A11<>"",$C11<>""))',
        prio,
        border=_GROUP_BORDER,
        stop_if_true=False,
    )
    prio = _add_cf_rule(
        ws,
        "A11:K1510",
        f'AND({active_gate},$A11="",$C11="")',
        prio,
        border=_CONT_BORDER,
        stop_if_true=False,
    )
    # Layer 4: Pure font-color syntax highlighting on Kind (A) and Access (F) (no fill)
    kind_colors = [
        ('UPPER(TRIM($A11))="REG"', "0F172A"),
        ('UPPER(TRIM($A11))="EXT_REG"', "0369A1"),
        ('LEFT(UPPER(TRIM($A11)),4)="INTR"', "B45309"),
        ('UPPER(TRIM($A11))="MEM"', "6D28D9"),
        ('OR(LEFT(UPPER(TRIM($A11)),7)="REGFILE",UPPER(TRIM($A11))="EXT_REGFILE",UPPER(TRIM($A11))="END_REGFILE")', "0F766E"),
        ('LEFT(UPPER(TRIM($A11)),4)="RSVD"', "64748B"),
        ('OR(UPPER(TRIM($A11))="SIGNAL",UPPER(TRIM($A11))="ENUM",UPPER(TRIM($A11))="BIND",UPPER(TRIM($A11))="PROP",UPPER(TRIM($A11))="INCLUDE")', "0E7490"),
    ]
    for cond, fg in kind_colors:
        prio = _font_color_rule(ws, "A11:A1510", f"AND({active_gate},{cond})", fg, prio)

    access_colors = [
        ('LEFT(UPPER(TRIM($F11)),2)="RW"', "15803D"),
        ('LEFT(UPPER(TRIM($F11)),2)="RO"', "1D4ED8"),
        ('OR(UPPER(TRIM($F11))="WO",UPPER(TRIM($F11))="W1P")', "C2410C"),
        ('OR(UPPER(TRIM($F11))="W1C",UPPER(TRIM($F11))="W0C",UPPER(TRIM($F11))="W1S",LEFT(UPPER(TRIM($F11)),2)="RC")', "BE123C"),
        ('LEFT(UPPER(TRIM($F11)),4)="CNT_"', "7E22CE"),
    ]
    for cond, fg in access_colors:
        prio = _font_color_rule(ws, "F11:F1510", f"AND({active_gate},{cond})", fg, prio)

    # Layer 5: New register / block first-row soft surface fill (Fill only, lowest priority)
    prio = _add_cf_rule(
        ws,
        "A11:K1510",
        f'AND({active_gate},OR($A11<>"",$C11<>""))',
        prio,
        fill=_GROUP_FILL,
        stop_if_true=False,
    )

    if with_examples:
        example_rows = [
            ["# === Global Control & Shadow ==="],
            # Signals for shadow triggers
            ["SIGNAL", "", "vsync_commit", "", "", "", "", "", "", "activehigh", "Commit buffered writes at VSYNC"],
            ["SIGNAL", "", "eof_latch", "", "", "", "", "", "", "activehigh", "Capture a snapshot at end of frame"],
            # Normal REG with inline enum + W1P + RW_HWCLR
            ["REG", "0x0000", "CTRL", "", "", "", "", "", "", "", "Global control"],
            ["", "", "", "enable", "[0]", "RW", "0", "", "", "", "Enable image processing"],
            ["", "", "", "mode", "[2:1]", "RW", "0", "", "0:IDLE; 1:RUN; 2:BYPASS", "", "Select the operating mode"],
            ["", "", "", "soft_rst", "[3]", "W1P", "0", "", "", "", "Pulse the software reset"],
            ["", "", "", "load_en", "[4]", "RW_HWCLR", "0", "", "", "", "Request a configuration update"],
            ["", "", "", "rsvd", "[31:5]", "", "", "", "", "", "Reserved"],
            # Shadow W: fixed-point gain UDP
            ["REG", "0x0004", "AWB_GAIN", "gain_r", "[15:0]", "RW", "0x0100", "W:vsync_commit", "", "intwidth=8; fracwidth=8; is_signed=false", "Red gain in unsigned Q8.8 format"],
            ["", "", "", "gain_b", "[31:16]", "RW", "0x0100", "", "", "intwidth=8; fracwidth=8; is_signed=false", "Blue gain in unsigned Q8.8 format"],
            # Shadow R: RO status latch
            ["REG", "0x0008", "FRAME_STAT", "sum_luma", "[31:0]", "RO_WE", "0", "R:eof_latch", "", "", "Luminance sum at end of frame"],
            # Array register (dense 4-byte stride for C header compatibility)
            ["REG", "0x0010", "CH_CFG[4]+=0x4", "weight", "[15:0]", "RW", "0x100", "", "", "", "Per-channel weight"],
            # 64-bit saturating counter (auto regwidth=64/accesswidth=32, R shadow for atomic read)
            ["REG", "0x0040", "PKT_CNT", "cnt", "[63:0]", "CNT_RO", "0", "R", "", "regwidth=64; accesswidth=32; field:saturate", "64-bit saturating packet counter"],
            ["# === Interrupts ==="],
            # Mixed INTR groups
            ["INTR(raw,en)", "0x0060", "ERR_INTR", "ovf_err", "[0]", "POS", "", "", "", "", "FIFO overflow"],
            ["INTR(raw,en,force)", "0x0070", "WARN_INTR", "crc_warn", "[0]", "LEVEL", "", "", "", "", "CRC warning"],
            ["INTR(raw,en,stat,force)", "0x0080", "IRQ_TOP", "frame_done", "[0]", "POS", "", "", "", "", "Frame complete"],
            ["", "", "", "line_done", "[1]", "NEG", "", "", "", "", "Line complete"],
            ["# === External Interface & Memory ==="],
            # External reg (FIFO) - Reset blank (relaxed policy for EXT_REG)
            ["EXT_REG", "0x00A0", "CMD_FIFO", "data", "[31:0]", "WO", "", "", "", "", "Command FIFO write port"],
            # RSVD(razwi)
            ["RSVD(razwi)", "0x00B0", "RSVD_GAP", "", "0x10", "", "", "", "", "", "Read zero and ignore writes"],
            # External MEM (SRAM)
            ["MEM", "0x0400", "GAMMA_LUT[256]", "", "32", "RW", "", "", "", "", "Gamma lookup table, 256 x 32 bits"],
            # BIND example
            ["BIND", "", "", "", "", "", "", "", "", "CTRL.load_en->hwclr = vsync_commit;", "Clear load_en on the next VSYNC"],
        ]
        for offset_r, row_vals in enumerate(example_rows):
            r = 11 + offset_r
            for c, val in enumerate(row_vals, start=1):
                if val != "":
                    ws.cell(r, c, val)

    return save_workbook_atomic(wb, out, overwrite=overwrite)


def generate_map_template(
    output_path: str | Path,
    *,
    with_examples: bool = False,
    module_name: str | None = None,
    overwrite: bool = False,
) -> Path:
    out = Path(output_path)
    if out.suffix.lower() != ".xlsx":
        raise ValueError(f"输出文件必须以 .xlsx 结尾: {out}")
    if out.exists() and not overwrite:
        raise FileExistsError(f"目标文件已存在（如需覆盖请使用 --force）: {out}")
    stem = module_name or _sanitize_default_module(out.stem)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"

    # Visible Tab 2: Quick Reference Guide
    add_guide_sheet(wb, load_access_map(), is_block=False)

    dd = wb.create_sheet("_dropdowns")
    dd.sheet_state = "hidden"
    _register_dropdown_list(wb, dd, 1, "DV_MAP_TYPE", ["map"])
    _register_dropdown_list(wb, dd, 2, "DV_MAP_KIND", MAP_KIND_OPTIONS)
    _register_dropdown_list(wb, dd, 3, "DV_SRC_TYPE", SRC_TYPE_OPTIONS)
    _register_dropdown_list(wb, dd, 4, "DV_EMPTY", [""])
    _register_dropdown_list(wb, dd, 5, "DV_ENDIAN", ENDIAN_OPTIONS)

    meta_rows = [
        ("@type", "map", "Address map sheet"),
        ("@module", stem, "Top or subsystem identifier"),
        ("@desc", f"{stem} address map", "Description in HTML output"),
    ]
    layout_sheet(ws, meta_rows)

    def add_dv(
        sqref: str,
        formula1: str,
        err_style: str = "stop",
        *,
        prompt_title: str | None = None,
        prompt: str | None = None,
    ) -> None:
        dv = DataValidation(
            type="list",
            formula1=formula1,
            allow_blank=True,
            errorStyle=err_style,
            showErrorMessage=True,
            showInputMessage=bool(prompt),
            promptTitle=prompt_title,
            prompt=prompt,
        )
        ws.add_data_validation(dv)
        dv.add(sqref)

    def add_mask_dv(sqref: str, allow_formula: str) -> None:
        dv = DataValidation(
            type="custom",
            formula1=allow_formula,
            allow_blank=True,
            errorStyle="warning",
            showErrorMessage=True,
            errorTitle="Not used for this row",
            error="This cell is masked for the current Kind / SourceType and will be ignored. Clear it or continue only if intentional.",
            showInputMessage=False,
        )
        ws.add_data_validation(dv)
        dv.add(sqref)

    add_dv("B1", "=DV_MAP_TYPE", "stop")
    add_dv(
        "A6:A505",
        "=DV_MAP_KIND",
        "stop",
        prompt_title="Kind",
        prompt="SUBMAP (child IP/Map), MEM (SRAM window), or RSVD (reserved hole).",
    )
    add_dv(
        "E6:E505",
        '=IF(UPPER(TRIM($A6))="SUBMAP",DV_SRC_TYPE,DV_EMPTY)',
        "stop",
        prompt_title="SourceType",
        prompt="AUTO detects by extension, or explicitly choose XLSX / RDL / IPXACT / RAL.",
    )
    add_mask_dv("F6:F505", '=NOT(OR(TRIM($A6)="RSVD",TRIM($A6)="MEM"))')
    add_mask_dv(
        "G6:G505",
        '=NOT(OR(TRIM($A6)="RSVD",TRIM($A6)="MEM",TRIM($E6)="XLSX",AND(OR($E6="",TRIM($E6)="AUTO"),RIGHT(TRIM($F6),5)=".xlsx")))',
    )

    prio = 1
    map_active = 'COUNTA($A6:$H6)>0,LEFT(TRIM($A6),1)<>"#",LEFT(TRIM($A6),2)<>"//"'
    # Layer 1: Section comment banner (# / //)
    prio = _add_cf_rule(
        ws,
        "A6:H505",
        'AND(COUNTA($A6:$H6)>0,OR(LEFT(TRIM($A6),1)="#",LEFT(TRIM($A6),2)="//"))',
        prio,
        fill=_SECTION_FILL,
        font=_SECTION_FONT,
        border=_SECTION_BORDER,
        stop_if_true=True,
    )
    # Layer 2: 3-tier error / mask / required rules (before structural borders so red/amber 4-side borders stay intact)
    prio = _apply_3tier_cf(ws, "A6:A505", None, 'COUNTA($B6:$H6)>0', "A6", prio)
    map_masks = {
        "E": f'AND({map_active},OR(UPPER(TRIM($A6))="RSVD",UPPER(TRIM($A6))="MEM"))',
        "F": f'AND({map_active},OR(UPPER(TRIM($A6))="RSVD",UPPER(TRIM($A6))="MEM"))',
        "G": f'AND({map_active},OR(UPPER(TRIM($A6))="RSVD",UPPER(TRIM($A6))="MEM",UPPER(TRIM($E6))="XLSX",AND(OR($E6="",UPPER(TRIM($E6))="AUTO"),RIGHT(LOWER(TRIM($F6)),5)=".xlsx")))',
    }
    for col_l in ("E", "F", "G"):
        req_f = f'AND({map_active},UPPER(TRIM($A6))="SUBMAP")' if col_l == "F" else None
        prio = _apply_3tier_cf(ws, f"{col_l}6:{col_l}505", map_masks[col_l], req_f, f"{col_l}6", prio)
    for col_l in ("B", "D"):
        prio = _apply_3tier_cf(
            ws,
            f"{col_l}6:{col_l}505",
            None,
            'AND($A6<>"",LEFT(TRIM($A6),1)<>"#",LEFT(TRIM($A6),2)<>"//")',
            f"{col_l}6",
            prio,
        )
    # Layer 3: Active row bottom divider (Border only)
    prio = _add_cf_rule(
        ws,
        "A6:H505",
        f"AND({map_active})",
        prio,
        border=_CONT_BORDER,
        stop_if_true=False,
    )
    # Layer 4: Pure font-color syntax highlighting on Map Kind (A)
    for cond, fg in (
        ('UPPER(TRIM($A6))="SUBMAP"', "1D4ED8"),
        ('UPPER(TRIM($A6))="MEM"', "6D28D9"),
        ('UPPER(TRIM($A6))="RSVD"', "64748B"),
    ):
        prio = _font_color_rule(ws, "A6:A505", f"AND({map_active},{cond})", fg, prio)

    if with_examples:
        ex = [
            ["# === Subsystems & Peripherals ==="],
            ["SUBMAP", "u_isp_subsys", "0x4000_0000", "1M", "AUTO", "./isp/isp_subsys.xlsx", "", "Image processing subsystem"],
            ["SUBMAP", "u_uart[4]+=0x1000", "0x4010_0000", "16K", "AUTO", "./uart/uart.xlsx", "", "Four UART instances"],
            ["# === Memory & Reserved ==="],
            ["MEM", "u_sram", "0x4020_0000", "64K", "", "", "", "Shared on-chip SRAM"],
            ["RSVD", "u_rsvd_hole", "0x4030_0000", "64K", "", "", "", "Reserved for future use"],
        ]
        for offset_r, row_vals in enumerate(ex):
            r = 6 + offset_r
            for c, val in enumerate(row_vals, start=1):
                if val != "":
                    ws.cell(r, c, val)

    return save_workbook_atomic(wb, out, overwrite=overwrite)
