from __future__ import annotations

import difflib
import math
from pathlib import Path
from typing import Literal

from .diagnostics import DiagnosticBag, SourceLoc
from .loader import SheetData
from .models import MapEntry, MapIR
from .syntax import SV_KEYWORDS, is_valid_ident, is_valid_module_ident, parse_offset, parse_regname, parse_size

VALID_MAP_HEADERS = ("@type", "@module", "@desc", "@endian")
VALID_MAP_KINDS = ("SUBMAP", "RSVD", "MEM")
VALID_SRC_TYPES = ("AUTO", "XLSX", "RDL", "IPXACT", "RAL")


def _infer_source_type(source_path: str) -> str:
    low = Path(source_path).suffix.lower()
    if low == ".xlsx":
        return "XLSX"
    if low == ".rdl":
        return "RDL"
    if low == ".xml":
        return "IPXACT"
    if low in (".sv", ".svh", ".f"):
        return "RAL"
    return "AUTO"


def parse_map_sheet(sheet: SheetData, bag: DiagnosticBag) -> MapIR | None:
    hd = sheet.header_directives
    file_loc = SourceLoc(file=sheet.file, sheet=sheet.sheet, row=1, col="B")

    for key, (_bv, _cv, b_loc, _c_loc) in hd.items():
        if key not in VALID_MAP_HEADERS:
            matches = difflib.get_close_matches(key, list(VALID_MAP_HEADERS), n=2, cutoff=0.5)
            hint = f"是否想写 {', '.join(matches)}？" if matches else f"合法表头: {', '.join(VALID_MAP_HEADERS)}"
            bag.warn(
                "W001_UNKNOWN_COL",
                SourceLoc(file=b_loc.file, sheet=b_loc.sheet, row=b_loc.row, col="A", col_name=key),
                f"未知的 Map 表头指令 '{key}'，已被忽略。",
                raw_value=key,
                hint=hint,
            )

    t_entry = hd.get("@type")
    if not t_entry or t_entry[0].lower() != "map":
        bag.error(
            "E001_BAD_HEADER",
            t_entry[2] if t_entry else file_loc,
            "Map 表缺少 @type='map' 或值不匹配。",
            raw_value=t_entry[0] if t_entry else None,
            hint="在 Row 1 填写 A1='@type', B1='map'。",
        )
        return None

    m_entry = hd.get("@module")
    if not m_entry or not m_entry[0]:
        bag.error(
            "E001_BAD_HEADER",
            m_entry[2] if m_entry else SourceLoc(file=sheet.file, sheet=sheet.sheet, row=2, col="B"),
            "缺少必填表头 '@module'。",
            hint="在 Row 2 填写 A2='@module', B2='<顶层模块名>'。",
        )
        return None
    mod_name = m_entry[0]
    ok, err = is_valid_module_ident(mod_name)
    if not ok:
        bag.error("E002_INVALID_IDENT", m_entry[2], err or "模块名非法", raw_value=mod_name)

    d_entry = hd.get("@desc")
    mod_desc = d_entry[0] if d_entry else ""

    endian: Literal["bigendian", "littleendian"] | None = None
    if "@endian" in hd:
        end_raw = hd["@endian"][0].strip().lower()
        if end_raw == "":
            endian = None
        elif end_raw in ("bigendian", "littleendian"):
            endian = end_raw  # type: ignore[assignment]
        else:
            bag.error(
                "E001_BAD_HEADER",
                hd["@endian"][2],
                f"@endian 取值 '{hd['@endian'][0]}' 非法。",
                raw_value=hd["@endian"][0],
                hint="合法值: bigendian, littleendian（或留空）。",
            )

    map_ir = MapIR(loc=m_entry[2], name=mod_name, desc=mod_desc, endian=endian)

    prev_end = 0
    seen_insts: dict[str, SourceLoc] = {}

    for row_idx, row in sheet.rows:
        a_val = row.get("A", "").upper()
        b_val = row.get("B", "")
        c_val = row.get("C", "")
        d_val = row.get("D", "")
        e_val = row.get("E", "").upper()
        f_val = row.get("F", "")
        g_val = row.get("G", "")
        h_val = row.get("H", "")

        if not a_val:
            bag.error(
                "E012_BAD_SYNTAX",
                sheet.cell_loc(row_idx, "A"),
                "Map 行缺少必填的 Kind 列。",
                hint="合法值: SUBMAP, RSVD, MEM。",
            )
            continue
        if a_val not in VALID_MAP_KINDS:
            bag.error(
                "E012_BAD_SYNTAX",
                sheet.cell_loc(row_idx, "A"),
                f"Map 行 Kind '{a_val}' 非法。",
                raw_value=a_val,
                hint="合法值: SUBMAP, RSVD, MEM。",
            )
            continue

        # Masked columns for RSVD / MEM
        if a_val in ("RSVD", "MEM"):
            for col in ("E", "F", "G"):
                val = row.get(col, "")
                if val:
                    bag.warn(
                        "W002_IGNORED_MASKED_CELL",
                        sheet.cell_loc(row_idx, col, context=f"{a_val} '{b_val}'"),
                        f"在 '{a_val}' 行中，{col} ({sheet.col_names.get(col, col)}) 属于屏蔽列，但填写了非空值。",
                        raw_value=val,
                        hint="当前 Kind 下该列会被忽略，请清空。",
                    )

        # InstName
        if not b_val:
            bag.error(
                "E012_BAD_SYNTAX",
                sheet.cell_loc(row_idx, "B", context=a_val),
                f"{a_val} 行缺少必填的 InstName 列。",
            )
            continue
        try:
            inst_name, dims, stride = parse_regname(b_val)
        except ValueError as exc:
            bag.error("E012_BAD_SYNTAX", sheet.cell_loc(row_idx, "B", context=a_val), str(exc), raw_value=b_val)
            continue
        ok, err = is_valid_ident(inst_name)
        if not ok:
            bag.error("E002_INVALID_IDENT", sheet.cell_loc(row_idx, "B", context=a_val), err or "实例名非法", raw_value=inst_name)
        elif inst_name in SV_KEYWORDS:
            bag.warn(
                "W005_SV_KEYWORD",
                sheet.cell_loc(row_idx, "B", context=a_val),
                f"实例名 '{inst_name}' 命中 SystemVerilog 保留关键字。",
                raw_value=inst_name,
            )

        if inst_name in seen_insts:
            bag.error(
                "E003_DUPLICATE_NAME",
                sheet.cell_loc(row_idx, "B", context=f"{a_val} '{inst_name}'"),
                f"Map '{mod_name}' 中存在重名实例 '{inst_name}'。",
                raw_value=inst_name,
                related_loc=seen_insts[inst_name],
            )
        else:
            seen_insts[inst_name] = sheet.cell_loc(row_idx, "B", context=f"{a_val} '{inst_name}'")

        # WindowSize (required)
        if not d_val:
            bag.error(
                "E402_BAD_WINDOW_SIZE",
                sheet.cell_loc(row_idx, "D", context=f"{a_val} '{inst_name}'"),
                f"'{inst_name}' 缺少必填的 WindowSize 列。",
                hint="示例: 0x10000, 64K, 1M。",
            )
            continue
        try:
            window_size = parse_size(d_val)
            if window_size <= 0:
                raise ValueError("WindowSize 必须大于 0。")
        except ValueError as exc:
            bag.error(
                "E402_BAD_WINDOW_SIZE",
                sheet.cell_loc(row_idx, "D", context=f"{a_val} '{inst_name}'"),
                str(exc),
                raw_value=d_val,
            )
            continue

        # Array stride default
        if dims and stride is None:
            n_elems = math.prod(dims)
            if window_size % n_elems != 0:
                bag.error(
                    "E406_UNEVEN_ARRAY_STRIDE",
                    sheet.cell_loc(row_idx, "D", context=f"{a_val} '{inst_name}'"),
                    f"数组实例 '{b_val}' 未显式指定 +=stride，且 WindowSize (0x{window_size:X}) 不能整除元素数 ({n_elems})。",
                    raw_value=d_val,
                    hint=f"请在 InstName 中显式填写 +=stride，或将 WindowSize 调整为 {n_elems} 的倍数。",
                )
            else:
                stride = window_size // n_elems

        # BaseAddr (supports 0x4000_0000, 64K, +64K relative offset)
        if c_val:
            try:
                abs_addr, rel_addr = parse_offset(c_val)
                if rel_addr is not None:
                    base_addr = prev_end + rel_addr
                else:
                    assert abs_addr is not None
                    base_addr = abs_addr
                if base_addr < 0:
                    raise ValueError("BaseAddr 不能为负数。")
            except ValueError as exc:
                bag.error(
                    "E012_BAD_SYNTAX",
                    sheet.cell_loc(row_idx, "C", context=f"{a_val} '{inst_name}'"),
                    str(exc),
                    raw_value=c_val,
                )
                base_addr = prev_end
        else:
            base_addr = prev_end

        prev_end = base_addr + window_size

        # SourceType / SourcePath
        src_type = "AUTO"
        src_path: str | None = None
        top_name: str | None = None
        if a_val == "SUBMAP":
            if e_val:
                if e_val not in VALID_SRC_TYPES:
                    bag.error(
                        "E012_BAD_SYNTAX",
                        sheet.cell_loc(row_idx, "E", context=f"SUBMAP '{inst_name}'"),
                        f"未知 SourceType '{e_val}'。",
                        raw_value=e_val,
                        hint=f"合法值: {', '.join(VALID_SRC_TYPES)}。",
                    )
                else:
                    src_type = e_val
            if not f_val:
                bag.error(
                    "E405_SOURCE_NOT_FOUND",
                    sheet.cell_loc(row_idx, "F", context=f"SUBMAP '{inst_name}'"),
                    f"SUBMAP '{inst_name}' 缺少必填的 SourcePath 列。",
                )
            else:
                src_path = f_val
                if src_type == "AUTO":
                    inferred = _infer_source_type(src_path)
                    if inferred == "AUTO":
                        bag.error(
                            "E012_BAD_SYNTAX",
                            sheet.cell_loc(row_idx, "E", context=f"SUBMAP '{inst_name}'"),
                            f"无法从路径 '{src_path}' 后缀自动推断 SourceType。",
                            raw_value=src_path,
                            hint="请显式指定 SourceType: XLSX / RDL / IPXACT / RAL。",
                        )
                    else:
                        src_type = inferred
            top_name = g_val or None

        map_ir.entries.append(
            MapEntry(
                loc=sheet.cell_loc(row_idx, "B", context=f"{a_val} '{inst_name}'"),
                cell_locs={
                    "kind": sheet.cell_loc(row_idx, "A", context=f"{a_val} '{inst_name}'"),
                    "inst_name": sheet.cell_loc(row_idx, "B", context=f"{a_val} '{inst_name}'"),
                    "base_addr": sheet.cell_loc(row_idx, "C", context=f"{a_val} '{inst_name}'"),
                    "window_size": sheet.cell_loc(row_idx, "D", context=f"{a_val} '{inst_name}'"),
                    "source_type": sheet.cell_loc(row_idx, "E", context=f"{a_val} '{inst_name}'"),
                    "source_path": sheet.cell_loc(row_idx, "F", context=f"{a_val} '{inst_name}'"),
                    "top_name": sheet.cell_loc(row_idx, "G", context=f"{a_val} '{inst_name}'"),
                },
                kind=a_val,  # type: ignore[arg-type]
                inst_name=inst_name,
                array_dims=dims,
                stride=stride,
                base_addr=base_addr,
                window_size=window_size,
                source_type=src_type,  # type: ignore[arg-type]
                source_path=src_path,
                top_name=top_name,
                desc=h_val,
            )
        )

    return map_ir
