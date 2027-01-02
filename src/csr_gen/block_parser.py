from __future__ import annotations

import difflib
from typing import Literal

from .config import AccessMapConfig
from .diagnostics import DiagnosticBag, SourceLoc
from .expander import REG_PROP_WHITELIST
from .loader import SheetData
from .models import (
    BindNode,
    BlockIR,
    EnumItem,
    EnumNode,
    FieldNode,
    IntrGroupNode,
    MemNode,
    PropNode,
    RegFileNode,
    RegNode,
    RsvdNode,
    ScopeItem,
    SignalNode,
)
from .syntax import (
    BLOCK_BASES,
    RESET_ALL_ONES,
    is_valid_ident,
    is_valid_module_ident,
    parse_bits,
    parse_kind,
    parse_offset,
    parse_rdl_props,
    parse_rdl_props_ops,
    parse_regname,
    parse_reset,
    parse_shadow,
    parse_size,
)

VALID_BLOCK_HEADERS = (
    "@type",
    "@module",
    "@regwidth",
    "@reset",
    "@cpuif",
    "@err_if_bad_addr",
    "@err_if_bad_rw",
    "@parity",
    "@endian",
)

VALID_CPUIFS = (
    "apb4-flat",
    "apb3-flat",
    "axi4-lite-flat",
    "avalon-flat",
    "obi-flat",
    "wishbone-flat",
    "apb4",
    "apb3",
    "axi4-lite",
    "avalon",
    "obi",
    "wishbone",
    "passthrough",
)
VALID_RST_STYLES = ("async_low", "async_high", "sync_low", "sync_high")
VALID_RSVD_MODES = ("gap", "razwi", "blackbox")
RESERVED_FIELD_NAMES = frozenset({"rsvd", "reserved", "-"})

# Masked columns per kind (first row and continuation row)
_BLOCK_MASKED: dict[str, tuple[str, ...]] = {
    "REG_FIRST": (),
    "REG_CONT": ("B", "C", "H"),
    "EXT_REG_FIRST": ("H",),
    "EXT_REG_CONT": ("B", "C", "H"),
    "INTR_FIRST": ("H", "I"),
    "INTR_CONT": ("B", "C", "H", "I"),
    "MEM": ("D", "G", "H", "I"),
    "REGFILE": ("D", "E", "F", "G", "H", "I"),
    "END_REGFILE": ("B", "C", "D", "E", "F", "G", "H", "I", "J"),
    "RSVD": ("D", "F", "G", "H", "I", "J"),
    "SIGNAL": ("B", "D", "E", "F", "G", "H", "I"),
    "ENUM_FIRST": ("B", "E", "F", "H", "I", "J"),
    "ENUM_CONT": ("B", "C", "E", "F", "H", "I", "J"),
    "INCLUDE": ("B", "D", "E", "F", "G", "H", "I", "J"),
    "PROP": ("B", "C", "D", "E", "F", "G", "H", "I"),
    "BIND": ("B", "C", "D", "E", "F", "G", "H", "I"),
}


def _check_masked_cols(
    sheet: SheetData,
    row_idx: int,
    row: dict[str, str],
    mask_key: str,
    kind_label: str,
    bag: DiagnosticBag,
    *,
    skip_cols: tuple[str, ...] = (),
    used_c_fallback: bool = False,
) -> None:
    masked = _BLOCK_MASKED.get(mask_key, ())
    for col in masked:
        if col in skip_cols:
            continue
        val = row.get(col, "")
        if val:
            hint = "当前 Kind 下该列会被忽略，请清空。"
            if mask_key in ("PROP", "BIND") and col == "C":
                if used_c_fallback:
                    hint = f"{mask_key} 内容应填写在 J (RDL_Props) 列；已兼容读取 C 列，建议迁至 J 列。"
                else:
                    hint = f"{mask_key} 已读取 J (RDL_Props) 列，C 列多余内容已被忽略，请清空 C 列。"
            bag.warn(
                "W002_IGNORED_MASKED_CELL",
                sheet.cell_loc(row_idx, col, context=kind_label),
                f"在 '{kind_label}' 行中，{col} ({sheet.col_names.get(col, col)}) 属于屏蔽列，但填写了非空值。",
                raw_value=val,
                hint=hint,
            )


def _parse_bool(val: str, default: bool, key: str, loc: SourceLoc, bag: DiagnosticBag) -> bool:
    if not val:
        return default
    low = val.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    bag.error(
        "E001_BAD_HEADER",
        loc,
        f"表头 {key} 的值 '{val}' 非法。",
        raw_value=val,
        hint="合法值为 'true' 或 'false'。",
    )
    return default


def _append_field(parent: RegNode | IntrGroupNode, fn: FieldNode) -> None:
    """Record register operations as each row is read, including field rows."""
    if isinstance(parent, RegNode):
        parent.fields.append(fn)
        props, unset = parent.raw_props, parent.raw_unset
    else:
        parent.events.append(fn)
        props, unset = parent.rdl_props, parent.unset_props
    field_ops = []
    for op, key, value in fn.raw_prop_ops:
        if not key.startswith("reg:") and key not in REG_PROP_WHITELIST:
            field_ops.append((op, key, value))
            continue
        fn.raw_props.pop(key, None)
        fn.raw_unset.discard(key)
        bare_key = key[4:] if key.startswith("reg:") else key
        parent.cell_locs[f"prop:{bare_key}"] = fn.cell_locs.get("props", fn.loc)
        parent.raw_prop_ops.append((op, key, value))
        if op == "unset":
            props.pop(key, None)
            unset.add(key)
        else:
            assert value is not None
            props[key] = value
            unset.discard(key)
    fn.raw_prop_ops = field_ops


def _parse_intr_suffix(
    raw_val: object,
    intr_name: str,
    loc: SourceLoc,
    bag: DiagnosticBag,
    raw_display: str,
) -> list[str] | None:
    if not isinstance(raw_val, str) or not raw_val.strip():
        bag.error(
            "E104_INTR_INVALID",
            loc,
            "INTR suffix 必须指定逗号分隔的后缀名，如 suffix=RAW,EN。",
            raw_value=raw_display,
        )
        return None
    suffix_list = [s.strip() for s in raw_val.split(",")]
    for s_item in suffix_list:
        cand_ident = f"{intr_name}{s_item if s_item.startswith('_') else '_' + s_item}"
        ok_s, err_s = is_valid_ident(cand_ident)
        if not s_item or not ok_s:
            bag.error(
                "E104_INTR_INVALID",
                loc,
                f"INTR suffix 项 '{s_item}' 拼出的寄存器名非法: {err_s or ''}",
                raw_value=raw_display,
            )
    return suffix_list


def parse_block_sheet(
    sheet: SheetData,
    cfg: AccessMapConfig,
    bag: DiagnosticBag,
    *,
    cpuif_override: str | None = None,
) -> BlockIR | None:
    hd = sheet.header_directives
    file_loc = SourceLoc(file=sheet.file, sheet=sheet.sheet, row=1, col="B")

    # Check for unknown @ header directives
    for key, (_bv, _cv, b_loc, _c_loc) in hd.items():
        if key not in VALID_BLOCK_HEADERS:
            matches = difflib.get_close_matches(key, list(VALID_BLOCK_HEADERS), n=2, cutoff=0.5)
            hint = f"是否想写 {', '.join(matches)}？" if matches else f"合法表头: {', '.join(VALID_BLOCK_HEADERS)}"
            bag.warn(
                "W001_UNKNOWN_COL",
                SourceLoc(file=b_loc.file, sheet=b_loc.sheet, row=b_loc.row, col="A", col_name=key),
                f"未知的 Block 表头指令 '{key}'，已被忽略。",
                raw_value=key,
                hint=hint,
            )

    # @type
    type_entry = hd.get("@type")
    if not type_entry or not type_entry[0]:
        bag.error(
            "E001_BAD_HEADER",
            file_loc,
            "缺少必填表头 '@type'。",
            hint="在 Row 1 填写 A1='@type', B1='block'。",
        )
        return None
    if type_entry[0].lower() != "block":
        bag.error(
            "E001_BAD_HEADER",
            type_entry[2],
            f"@type 值 '{type_entry[0]}' 与 Block 解析器不匹配。",
            raw_value=type_entry[0],
            hint="Block 表 @type 应为 'block'。",
        )
        return None

    # @module
    mod_entry = hd.get("@module")
    if not mod_entry or not mod_entry[0]:
        bag.error(
            "E001_BAD_HEADER",
            mod_entry[2] if mod_entry else SourceLoc(file=sheet.file, sheet=sheet.sheet, row=2, col="B"),
            "缺少必填表头 '@module'。",
            hint="在 Row 2 填写 A2='@module', B2='<模块名>'。",
        )
        return None
    module_name = mod_entry[0]
    ok, err = is_valid_module_ident(module_name)
    if not ok:
        bag.error("E002_INVALID_IDENT", mod_entry[2], err or "模块名非法", raw_value=module_name)
    module_desc = mod_entry[1]

    # @regwidth
    regwidth = 32
    rw_entry = hd.get("@regwidth")
    if rw_entry and rw_entry[0]:
        try:
            regwidth = int(rw_entry[0])
            if regwidth not in (32, 64):
                raise ValueError("must be 32 or 64")
        except ValueError:
            bag.error(
                "E001_BAD_HEADER",
                rw_entry[2],
                f"@regwidth 值 '{rw_entry[0]}' 非法。",
                raw_value=rw_entry[0],
                hint="合法值: 32 或 64。",
            )
            regwidth = 32

    # @reset
    reset_name: str | None = "arst_n"
    reset_style = "async_low"
    rst_entry = hd.get("@reset")
    if rst_entry:
        b_val, c_val, b_loc, c_loc = rst_entry
        if b_val.upper() in ("NONE", "-"):
            reset_name = None
        elif b_val:
            ok, err = is_valid_ident(b_val)
            if not ok:
                bag.error("E002_INVALID_IDENT", b_loc, err or "复位信号名非法", raw_value=b_val)
            reset_name = b_val
        if c_val:
            if c_val.lower() in VALID_RST_STYLES:
                reset_style = c_val.lower()
            else:
                bag.error(
                    "E001_BAD_HEADER",
                    c_loc,
                    f"@reset 风格 '{c_val}' 非法。",
                    raw_value=c_val,
                    hint=f"合法值: {', '.join(VALID_RST_STYLES)}。",
                )

    # @cpuif (valid CLI --cpuif override supersedes header validation)
    cpuif = "apb4-flat"
    if cpuif_override is not None:
        cpuif = cpuif_override.strip().lower()
    else:
        cpuif_entry = hd.get("@cpuif")
        if cpuif_entry and cpuif_entry[0]:
            cand = cpuif_entry[0].lower()
            if cand in VALID_CPUIFS:
                cpuif = cand
            else:
                bag.error(
                    "E001_BAD_HEADER",
                    cpuif_entry[2],
                    f"@cpuif 值 '{cpuif_entry[0]}' 非法。",
                    raw_value=cpuif_entry[0],
                    hint=f"合法值: {', '.join(VALID_CPUIFS)}。",
                )

    err_if_bad_addr = (
        _parse_bool(hd["@err_if_bad_addr"][0], False, "@err_if_bad_addr", hd["@err_if_bad_addr"][2], bag)
        if "@err_if_bad_addr" in hd
        else False
    )
    err_if_bad_rw = (
        _parse_bool(hd["@err_if_bad_rw"][0], False, "@err_if_bad_rw", hd["@err_if_bad_rw"][2], bag)
        if "@err_if_bad_rw" in hd
        else False
    )
    parity = (
        _parse_bool(hd["@parity"][0], False, "@parity", hd["@parity"][2], bag)
        if "@parity" in hd
        else False
    )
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

    block = BlockIR(
        loc=mod_entry[2],
        name=module_name,
        desc=module_desc,
        regwidth=regwidth,
        reset_name=reset_name,
        reset_style=reset_style,  # type: ignore[arg-type]
        cpuif=cpuif,
        err_if_bad_addr=err_if_bad_addr,
        err_if_bad_rw=err_if_bad_rw,
        parity=parity,
        endian=endian,
    )

    scope_stack: list[list[ScopeItem]] = [block.children]
    rf_stack: list[RegFileNode] = []
    active_node: RegNode | IntrGroupNode | EnumNode | None = None

    def cur_children() -> list[ScopeItem]:
        return scope_stack[-1]

    def parse_field_on_row(
        row_idx: int,
        row: dict[str, str],
        parent_ctx: str,
        *,
        is_intr_event: bool = False,
        override_raw_props: dict[str, str | bool] | None = None,
        override_raw_unset: set[str] | None = None,
        override_raw_ops: list[tuple[str, str, str | bool | None]] | None = None,
    ) -> FieldNode | None:
        d_val = row.get("D", "")
        e_val = row.get("E", "")
        f_val = row.get("F", "")
        g_val = row.get("G", "")
        i_val = row.get("I", "")
        j_val = row.get("J", "")
        k_val = row.get("K", "")

        is_rsvd = d_val.lower() in RESERVED_FIELD_NAMES
        if is_rsvd:
            rsvd_masked = ("F", "G") if is_intr_event else ("F", "G", "I")
            rsvd_hint = "保留位仅需填写 Bits，请清空 F/G 列。" if is_intr_event else "保留位仅需填写 Bits，请清空 F/G/I 列。"
            for mcol in rsvd_masked:
                mv = row.get(mcol, "")
                if mv:
                    bag.warn(
                        "W002_IGNORED_MASKED_CELL",
                        sheet.cell_loc(row_idx, mcol, context=f"{parent_ctx} / Field '{d_val}'"),
                        f"保留位 '{d_val}' 中 {mcol} ({sheet.col_names.get(mcol, mcol)}) 属于屏蔽列，但填写了非空值。",
                        raw_value=mv,
                        hint=rsvd_hint,
                    )
            if j_val and override_raw_props is None and override_raw_ops is None:
                bag.warn(
                    "W002_IGNORED_MASKED_CELL",
                    sheet.cell_loc(row_idx, "J", context=f"{parent_ctx} / Field '{d_val}'"),
                    f"保留位 '{d_val}' 续行中的 J (RDL_Props) 属于屏蔽列，但填写了非空值。",
                    raw_value=j_val,
                    hint="保留位不生成硬件字段，请清空 J (RDL_Props) 列。",
                )
        else:
            ok, err = is_valid_ident(d_val)
            if not ok:
                bag.error(
                    "E002_INVALID_IDENT",
                    sheet.cell_loc(row_idx, "D", context=parent_ctx),
                    err or "字段名非法",
                    raw_value=d_val,
                )

        msb = lsb = 0
        if not e_val:
            bag.error(
                "E012_BAD_SYNTAX",
                sheet.cell_loc(row_idx, "E", context=f"{parent_ctx} / Field '{d_val}'"),
                f"字段 '{d_val}' 缺少必填的 Bits 列。",
                hint="示例: [7:0], 7:0, [0], 0。",
            )
        elif (row_idx, "E") in sheet.excel_time_cells:
            bag.error(
                "E012_BAD_SYNTAX",
                sheet.cell_loc(row_idx, "E", context=f"{parent_ctx} / Field '{d_val}'"),
                f"无法解析 Bits '{e_val}'。检测到 Excel 将位域自动转为了时间格式，请加方括号写作 '[7:0]' 或将单元格设为文本格式 '@'。",
                raw_value=e_val,
            )
        else:
            try:
                msb, lsb = parse_bits(e_val)
            except ValueError as exc:
                bag.error(
                    "E012_BAD_SYNTAX",
                    sheet.cell_loc(row_idx, "E", context=f"{parent_ctx} / Field '{d_val}'"),
                    str(exc),
                    raw_value=e_val,
                )

        access_val = f_val.strip().upper()
        if not is_rsvd and not access_val:
            if is_intr_event:
                access_val = "POS"
            else:
                bag.error(
                    "E012_BAD_SYNTAX",
                    sheet.cell_loc(row_idx, "F", context=f"{parent_ctx} / Field '{d_val}'"),
                    f"字段 '{d_val}' 缺少必填的 Access 列。",
                    hint=f"合法值示例: {', '.join(list(cfg.field_access.keys())[:8])}。",
                )

        reset_val: int | None = None
        reset_lit_width: int | None = None
        if g_val and not is_rsvd:
            try:
                reset_val, reset_lit_width = parse_reset(g_val)
            except ValueError as exc:
                bag.error(
                    "E012_BAD_SYNTAX",
                    sheet.cell_loc(row_idx, "G", context=f"{parent_ctx} / Field '{d_val}'"),
                    str(exc),
                    raw_value=g_val,
                )

        raw_props: dict[str, str | bool] = {}
        raw_unset: set[str] = set()
        raw_prop_ops: list[tuple[str, str, str | bool | None]] = []
        if override_raw_ops is not None:
            raw_prop_ops = list(override_raw_ops)
            for op, k, v in raw_prop_ops:
                if op == "unset":
                    raw_unset.add(k)
                    raw_props.pop(k, None)
                else:
                    assert v is not None
                    raw_props[k] = v
                    raw_unset.discard(k)
        elif override_raw_props is not None:
            raw_props = dict(override_raw_props)
            raw_unset = set(override_raw_unset or set())
        elif j_val and not is_rsvd:
            try:
                raw_prop_ops = parse_rdl_props_ops(j_val)
                for op, k, v in raw_prop_ops:
                    if op == "unset":
                        raw_unset.add(k)
                        raw_props.pop(k, None)
                    else:
                        assert v is not None
                        raw_props[k] = v
                        raw_unset.discard(k)
            except ValueError as exc:
                bag.error(
                    "E012_BAD_SYNTAX",
                    sheet.cell_loc(row_idx, "J", context=f"{parent_ctx} / Field '{d_val}'"),
                    str(exc),
                    raw_value=j_val,
                )

        cell_locs = {
            "name": sheet.cell_loc(row_idx, "D", context=f"{parent_ctx} / Field '{d_val}'"),
            "bits": sheet.cell_loc(row_idx, "E", context=f"{parent_ctx} / Field '{d_val}'"),
            "access": sheet.cell_loc(row_idx, "F", context=f"{parent_ctx} / Field '{d_val}'"),
            "reset": sheet.cell_loc(row_idx, "G", context=f"{parent_ctx} / Field '{d_val}'"),
            "enum": sheet.cell_loc(row_idx, "I", context=f"{parent_ctx} / Field '{d_val}'"),
            "props": sheet.cell_loc(row_idx, "J", context=f"{parent_ctx} / Field '{d_val}'"),
        }

        return FieldNode(
            loc=cell_locs["name"],
            cell_locs=cell_locs,
            name=d_val,
            msb=msb,
            lsb=lsb,
            access=access_val,
            reset_raw=None if is_rsvd else (g_val or None),
            reset_val=reset_val,
            reset_lit_width=reset_lit_width,
            enum_ref=None if is_rsvd else (i_val or None),
            desc=k_val,
            is_reserved=is_rsvd,
            origin="user",
            raw_props=raw_props,
            raw_unset=raw_unset,
            raw_prop_ops=raw_prop_ops,
        )

    for row_idx, row in sheet.rows:
        a_val = row.get("A", "")
        b_val = row.get("B", "")
        c_val = row.get("C", "")
        d_val = row.get("D", "")
        e_val = row.get("E", "")
        f_val = row.get("F", "")
        g_val = row.get("G", "")
        h_val = row.get("H", "")
        i_val = row.get("I", "")
        j_val = row.get("J", "")
        k_val = row.get("K", "")

        is_continuation = (not a_val) and (not c_val)
        if is_continuation:
            if active_node is None:
                bag.error(
                    "E011_ORPHAN_FIELD",
                    sheet.cell_loc(row_idx, "D"),
                    "续行字段找不到归属的活跃 REG / EXT_REG / INTR / ENUM 块。",
                    raw_value=d_val or e_val,
                    hint="请在上方先定义寄存器行，或补充 Kind / RegName 开启新块。",
                )
                continue

            if isinstance(active_node, RegNode):
                mk = "EXT_REG_CONT" if active_node.external else "REG_CONT"
                _check_masked_cols(sheet, row_idx, row, mk, f"Reg '{active_node.name}'", bag)
                if d_val:
                    fn = parse_field_on_row(row_idx, row, f"Reg '{active_node.name}'")
                    if fn is not None:
                        _append_field(active_node, fn)
                elif any((e_val, f_val, g_val, i_val)):
                    bag.error(
                        "E012_BAD_SYNTAX",
                        sheet.cell_loc(row_idx, "D", context=f"Reg '{active_node.name}'"),
                        "续行填写了 Bits/Access/Reset/Enum，但缺少必填的 FieldName。",
                        hint="请在 D (FieldName) 列填写字段名，或清空该行。",
                    )
                elif j_val:
                    try:
                        cont_ops = parse_rdl_props_ops(j_val)
                        j_loc = sheet.cell_loc(row_idx, "J", context=f"Reg '{active_node.name}'")
                        for op, k, v in cont_ops:
                            if k.startswith(("field:", "mem:", "rf:")):
                                bag.error(
                                    "E012_BAD_SYNTAX",
                                    j_loc,
                                    f"无字段续行不支持跨作用域属性前缀 '{k}'。",
                                    raw_value=j_val,
                                )
                                continue
                            bare_k = k[4:] if k.startswith("reg:") else k
                            active_node.cell_locs[f"prop:{bare_k}"] = j_loc
                            active_node.raw_prop_ops.append((op, k, v))
                            if op == "unset":
                                active_node.raw_unset.add(k)
                                active_node.raw_props.pop(k, None)
                            else:
                                assert v is not None
                                active_node.raw_props[k] = v
                                active_node.raw_unset.discard(k)
                    except ValueError as exc:
                        bag.error(
                            "E012_BAD_SYNTAX",
                            sheet.cell_loc(row_idx, "J", context=f"Reg '{active_node.name}'"),
                            str(exc),
                            raw_value=j_val,
                        )
            elif isinstance(active_node, IntrGroupNode):
                _check_masked_cols(sheet, row_idx, row, "INTR_CONT", f"INTR '{active_node.name}'", bag)
                if d_val:
                    fn = parse_field_on_row(row_idx, row, f"INTR '{active_node.name}'", is_intr_event=True)
                    if fn is not None:
                        _append_field(active_node, fn)
                elif any((e_val, f_val, g_val)):
                    bag.error(
                        "E012_BAD_SYNTAX",
                        sheet.cell_loc(row_idx, "D", context=f"INTR '{active_node.name}'"),
                        "INTR 续行填写了 Bits/Access/Reset，但缺少必填的 FieldName。",
                    )
                elif j_val:
                    try:
                        cont_ops = parse_rdl_props_ops(j_val)
                        j_loc = sheet.cell_loc(row_idx, "J", context=f"INTR '{active_node.name}'")
                        for op, k, v in cont_ops:
                            if k.startswith(("field:", "mem:", "rf:")):
                                bag.error(
                                    "E012_BAD_SYNTAX",
                                    j_loc,
                                    f"INTR 无字段续行不支持跨作用域属性前缀 '{k}'。",
                                    raw_value=j_val,
                                )
                                continue
                            bare_k = k[4:] if k.startswith("reg:") else k
                            if bare_k == "stride":
                                if op == "unset":
                                    active_node.stride = None
                                else:
                                    try:
                                        sv = parse_size(str(v))
                                        if sv <= 0:
                                            raise ValueError("stride 必须大于 0。")
                                        active_node.stride = sv
                                        active_node.cell_locs["prop:stride"] = j_loc
                                    except ValueError as exc:
                                        bag.error("E012_BAD_SYNTAX", j_loc, f"INTR stride 非法: {exc}", raw_value=str(v))
                                continue
                            if bare_k == "suffix":
                                if op == "unset":
                                    active_node.suffix_list = None
                                    active_node.cell_locs.pop("prop:suffix", None)
                                else:
                                    active_node.suffix_list = _parse_intr_suffix(
                                        v, active_node.name, j_loc, bag, j_val
                                    )
                                    active_node.cell_locs["prop:suffix"] = j_loc
                                continue
                            active_node.cell_locs[f"prop:{bare_k}"] = j_loc
                            active_node.raw_prop_ops.append((op, k, v))
                            if op == "unset":
                                active_node.unset_props.add(k)
                                active_node.rdl_props.pop(k, None)
                            else:
                                assert v is not None
                                active_node.rdl_props[k] = v
                                active_node.unset_props.discard(k)
                    except ValueError as exc:
                        bag.error(
                            "E012_BAD_SYNTAX",
                            sheet.cell_loc(row_idx, "J", context=f"INTR '{active_node.name}'"),
                            str(exc),
                            raw_value=j_val,
                        )
            elif isinstance(active_node, EnumNode):
                _check_masked_cols(sheet, row_idx, row, "ENUM_CONT", f"ENUM '{active_node.name}'", bag)
                if d_val:
                    ok, err = is_valid_ident(d_val)
                    if not ok:
                        bag.error(
                            "E002_INVALID_IDENT",
                            sheet.cell_loc(row_idx, "D", context=f"ENUM '{active_node.name}'"),
                            err or "枚举项名非法",
                            raw_value=d_val,
                        )
                    if not g_val:
                        bag.error(
                            "E012_BAD_SYNTAX",
                            sheet.cell_loc(row_idx, "G", context=f"ENUM '{active_node.name}' / '{d_val}'"),
                            f"枚举项 '{d_val}' 缺少必填的 Reset (枚举值) 列。",
                        )
                    else:
                        try:
                            ev, _ = parse_reset(g_val)
                            if ev is None or ev == RESET_ALL_ONES:
                                raise ValueError(f"枚举项 '{d_val}' 必须填写显式非负整数值（不能为 '-'/'NONE'/'1）。")
                            active_node.items.append(
                                EnumItem(
                                    loc=sheet.cell_loc(row_idx, "D", context=f"ENUM '{active_node.name}'"),
                                    name=d_val,
                                    value=ev,
                                    desc=k_val,
                                )
                            )
                        except ValueError as exc:
                            bag.error(
                                "E012_BAD_SYNTAX",
                                sheet.cell_loc(row_idx, "G", context=f"ENUM '{active_node.name}' / '{d_val}'"),
                                str(exc),
                                raw_value=g_val,
                            )
                elif g_val:
                    bag.error(
                        "E012_BAD_SYNTAX",
                        sheet.cell_loc(row_idx, "D", context=f"ENUM '{active_node.name}'"),
                        "ENUM 续行填写了枚举值，但缺少 FieldName。",
                    )
            continue

        # New block row
        try:
            kind_spec = parse_kind(a_val, cfg.kind_aliases, allowed_bases=BLOCK_BASES)
        except ValueError as exc:
            bag.error(
                "E012_BAD_SYNTAX",
                sheet.cell_loc(row_idx, "A"),
                str(exc),
                raw_value=a_val,
            )
            active_node = None
            continue

        base = kind_spec.base

        # Validate per-Kind argument constraints (H07)
        if base in ("REG", "EXT_REG", "MEM", "SIGNAL", "ENUM", "INCLUDE", "PROP", "BIND", "END_REGFILE"):
            if kind_spec.args:
                bag.error(
                    "E012_BAD_SYNTAX",
                    sheet.cell_loc(row_idx, "A"),
                    f"Kind '{base}' 不接受参数: ({', '.join(kind_spec.args)})。",
                    raw_value=a_val,
                )
                active_node = None
                continue
        elif base == "REGFILE":
            if len(kind_spec.args) > 1 or (kind_spec.args and kind_spec.args[0].lower() != "external"):
                bag.error(
                    "E012_BAD_SYNTAX",
                    sheet.cell_loc(row_idx, "A"),
                    f"REGFILE 参数 '{', '.join(kind_spec.args)}' 非法，仅支持 REGFILE 或 REGFILE(external)。",
                    raw_value=a_val,
                )
                active_node = None
                continue
        elif base == "RSVD":
            if len(kind_spec.args) > 1:
                bag.error(
                    "E012_BAD_SYNTAX",
                    sheet.cell_loc(row_idx, "A"),
                    f"RSVD 最多只接受 1 个模式参数: ({', '.join(kind_spec.args)})。",
                    raw_value=a_val,
                    hint=f"合法值: {', '.join(VALID_RSVD_MODES)}。",
                )
                active_node = None
                continue

        # END_REGFILE
        if base == "END_REGFILE":
            _check_masked_cols(sheet, row_idx, row, "END_REGFILE", "END_REGFILE", bag)
            if not rf_stack:
                bag.error(
                    "E004_REGFILE_BALANCE",
                    sheet.cell_loc(row_idx, "A"),
                    "遇到多余的 END_REGFILE，没有匹配的 REGFILE。",
                    hint="删除多余的 END_REGFILE，或在上方补充 REGFILE。",
                )
            else:
                rf_stack.pop()
                scope_stack.pop()
            active_node = None
            continue

        # INCLUDE
        if base == "INCLUDE":
            _check_masked_cols(sheet, row_idx, row, "INCLUDE", "INCLUDE", bag)
            if not c_val:
                bag.error(
                    "E012_BAD_SYNTAX",
                    sheet.cell_loc(row_idx, "C"),
                    "INCLUDE 行缺少文件路径（填在 C RegName 列）。",
                )
            else:
                block.includes.append((sheet.cell_loc(row_idx, "C", context="INCLUDE"), c_val))
            active_node = None
            continue

        # PROP / BIND
        if base in ("PROP", "BIND"):
            used_c_fallback = (not j_val) and bool(c_val)
            expr = c_val if used_c_fallback else j_val
            _check_masked_cols(sheet, row_idx, row, base, base, bag, used_c_fallback=used_c_fallback)
            expr_col = "C" if used_c_fallback else "J"
            if not expr:
                bag.error(
                    "E012_BAD_SYNTAX",
                    sheet.cell_loc(row_idx, "J", context=base),
                    f"{base} 行缺少内容（请填写在 J RDL_Props 列）。",
                )
            elif base == "PROP":
                cur_children().append(PropNode(loc=sheet.cell_loc(row_idx, expr_col, context="PROP"), raw=expr))
            else:
                cur_children().append(BindNode(loc=sheet.cell_loc(row_idx, expr_col, context="BIND"), expr=expr))
            active_node = None
            continue

        # Parse offset helper
        abs_off: int | None = None
        rel_off: int | None = None
        if b_val and base in ("REG", "EXT_REG", "INTR", "MEM", "REGFILE", "RSVD"):
            try:
                abs_off, rel_off = parse_offset(b_val)
            except ValueError as exc:
                bag.error(
                    "E012_BAD_SYNTAX",
                    sheet.cell_loc(row_idx, "B", context=f"{base} '{c_val}'"),
                    str(exc),
                    raw_value=b_val,
                )

        # SIGNAL
        if base == "SIGNAL":
            _check_masked_cols(sheet, row_idx, row, "SIGNAL", f"SIGNAL '{c_val}'", bag)
            if not c_val:
                bag.error("E012_BAD_SYNTAX", sheet.cell_loc(row_idx, "C"), "SIGNAL 行缺少信号名。")
                active_node = None
                continue
            ok, err = is_valid_ident(c_val)
            if not ok:
                bag.error("E002_INVALID_IDENT", sheet.cell_loc(row_idx, "C"), err or "信号名非法", raw_value=c_val)
            sig_props: dict[str, str | bool] = {}
            if not j_val:
                sig_props["activehigh"] = True
                bag.warn(
                    "W003_SIGNAL_DEFAULT_POLARITY",
                    sheet.cell_loc(row_idx, "J", context=f"SIGNAL '{c_val}'"),
                    f"SIGNAL '{c_val}' 未填写 RDL_Props，已默认按 'activehigh' 生成。",
                    hint="请在 J (RDL_Props) 列显式填写 activehigh 或 activelow（以及可选 async/sync、field_reset 等）。",
                )
            else:
                try:
                    sig_props, sig_unset = parse_rdl_props(j_val)
                    for pk in list(sig_props):
                        if pk.startswith(("reg:", "field:", "mem:", "rf:")):
                            bag.error(
                                "E012_BAD_SYNTAX",
                                sheet.cell_loc(row_idx, "J", context=f"SIGNAL '{c_val}'"),
                                f"SIGNAL 行不支持跨作用域属性前缀 '{pk}'。",
                                raw_value=j_val,
                            )
                            sig_props.pop(pk, None)
                    for uk in list(sig_unset):
                        if uk.startswith(("reg:", "field:", "mem:", "rf:")):
                            bag.error(
                                "E012_BAD_SYNTAX",
                                sheet.cell_loc(row_idx, "J", context=f"SIGNAL '{c_val}'"),
                                f"SIGNAL 行不支持跨作用域属性前缀 '!{uk}'。",
                                raw_value=j_val,
                            )
                except ValueError as exc:
                    bag.error(
                        "E012_BAD_SYNTAX",
                        sheet.cell_loc(row_idx, "J", context=f"SIGNAL '{c_val}'"),
                        str(exc),
                        raw_value=j_val,
                    )
            cur_children().append(
                SignalNode(
                    loc=sheet.cell_loc(row_idx, "C", context=f"SIGNAL '{c_val}'"),
                    name=c_val,
                    props=sig_props,
                    desc=k_val,
                )
            )
            active_node = None
            continue

        # ENUM
        if base == "ENUM":
            _check_masked_cols(sheet, row_idx, row, "ENUM_FIRST", f"ENUM '{c_val}'", bag)
            if not c_val:
                bag.error("E012_BAD_SYNTAX", sheet.cell_loc(row_idx, "C"), "ENUM 行缺少枚举名。")
                active_node = None
                continue
            ok, err = is_valid_ident(c_val)
            if not ok:
                bag.error("E002_INVALID_IDENT", sheet.cell_loc(row_idx, "C"), err or "枚举名非法", raw_value=c_val)
            en = EnumNode(loc=sheet.cell_loc(row_idx, "C", context=f"ENUM '{c_val}'"), name=c_val)
            if d_val:
                ok_i, err_i = is_valid_ident(d_val)
                if not ok_i:
                    bag.error(
                        "E002_INVALID_IDENT",
                        sheet.cell_loc(row_idx, "D", context=f"ENUM '{c_val}'"),
                        err_i or "枚举项名非法",
                        raw_value=d_val,
                    )
                if not g_val:
                    bag.error(
                        "E012_BAD_SYNTAX",
                        sheet.cell_loc(row_idx, "G", context=f"ENUM '{c_val}' / '{d_val}'"),
                        f"枚举项 '{d_val}' 缺少必填的 Reset (枚举值) 列。",
                    )
                else:
                    try:
                        ev, _ = parse_reset(g_val)
                        if ev is None or ev == RESET_ALL_ONES:
                            raise ValueError(f"枚举项 '{d_val}' 必须填写显式非负整数值（不能为 '-'/'NONE'/'1）。")
                        en.items.append(
                            EnumItem(
                                loc=sheet.cell_loc(row_idx, "D", context=f"ENUM '{c_val}'"),
                                name=d_val,
                                value=ev,
                                desc=k_val,
                            )
                        )
                    except ValueError as exc:
                        bag.error(
                            "E012_BAD_SYNTAX",
                            sheet.cell_loc(row_idx, "G", context=f"ENUM '{c_val}' / '{d_val}'"),
                            str(exc),
                            raw_value=g_val,
                        )
            elif g_val:
                bag.error(
                    "E012_BAD_SYNTAX",
                    sheet.cell_loc(row_idx, "D", context=f"ENUM '{c_val}'"),
                    "ENUM 首行填写了枚举值，但缺少 FieldName。",
                )
            cur_children().append(en)
            active_node = en
            continue

        # Parse RegName (name, dims, stride)
        if not c_val:
            bag.error(
                "E012_BAD_SYNTAX",
                sheet.cell_loc(row_idx, "C", context=base),
                f"{base} 行缺少必填的 RegName 列。",
            )
            active_node = None
            continue
        try:
            name, dims, stride = parse_regname(c_val)
        except ValueError as exc:
            bag.error("E012_BAD_SYNTAX", sheet.cell_loc(row_idx, "C", context=base), str(exc), raw_value=c_val)
            active_node = None
            continue
        ok, err = is_valid_ident(name)
        if not ok:
            bag.error("E002_INVALID_IDENT", sheet.cell_loc(row_idx, "C", context=base), err or "名称非法", raw_value=name)

        # REGFILE
        if base == "REGFILE":
            _check_masked_cols(sheet, row_idx, row, "REGFILE", f"REGFILE '{name}'", bag)
            is_ext = any(a.lower() == "external" for a in kind_spec.args)
            rf_props: dict[str, str | bool] = {}
            if j_val:
                try:
                    for op, pk, pv in parse_rdl_props_ops(j_val):
                        if pk.startswith(("field:", "mem:")):
                            bag.error(
                                "E012_BAD_SYNTAX",
                                sheet.cell_loc(row_idx, "J", context=f"REGFILE '{name}'"),
                                f"REGFILE 不支持跨作用域属性前缀 '{pk}'。",
                                raw_value=j_val,
                            )
                            continue
                        norm_k = pk[3:] if pk.startswith("rf:") else (pk[4:] if pk.startswith("reg:") else pk)
                        if op == "unset":
                            rf_props.pop(norm_k, None)
                        else:
                            assert pv is not None
                            rf_props[norm_k] = pv
                except ValueError as exc:
                    bag.error(
                        "E012_BAD_SYNTAX",
                        sheet.cell_loc(row_idx, "J", context=f"REGFILE '{name}'"),
                        str(exc),
                        raw_value=j_val,
                    )
            rf = RegFileNode(
                loc=sheet.cell_loc(row_idx, "C", context=f"REGFILE '{name}'"),
                cell_locs={
                    "offset": sheet.cell_loc(row_idx, "B", context=f"REGFILE '{name}'"),
                    "regname": sheet.cell_loc(row_idx, "C", context=f"REGFILE '{name}'"),
                    "props": sheet.cell_loc(row_idx, "J", context=f"REGFILE '{name}'"),
                },
                name=name,
                external=is_ext,
                offset=abs_off,
                rel_offset=rel_off,
                array_dims=dims,
                stride=stride,
                rdl_props=rf_props,
                desc=k_val,
            )
            cur_children().append(rf)
            rf_stack.append(rf)
            scope_stack.append(rf.children)
            active_node = None
            continue

        # RSVD
        if base == "RSVD":
            _check_masked_cols(sheet, row_idx, row, "RSVD", f"RSVD '{name}'", bag)
            if dims or stride is not None:
                bag.error(
                    "E012_BAD_SYNTAX",
                    sheet.cell_loc(row_idx, "C", context=f"RSVD '{name}'"),
                    f"RSVD '{c_val}' 不支持数组维度或步长语法，请在 E (Bits) 列指定总字节大小。",
                    raw_value=c_val,
                )
            mode = kind_spec.args[0].lower() if kind_spec.args else "gap"
            if mode not in VALID_RSVD_MODES:
                bag.error(
                    "E012_BAD_SYNTAX",
                    sheet.cell_loc(row_idx, "A", context=f"RSVD '{name}'"),
                    f"RSVD 模式 '{mode}' 非法。",
                    raw_value=a_val,
                    hint=f"合法值: {', '.join(VALID_RSVD_MODES)}。",
                )
                mode = "gap"
            if mode == "blackbox" and rf_stack:
                bag.error(
                    "E012_BAD_SYNTAX",
                    sheet.cell_loc(row_idx, "A", context=f"RSVD '{name}'"),
                    f"REGFILE '{rf_stack[-1].name}' 内禁止放置 RSVD(blackbox)（SystemRDL 2.0 禁止在 regfile 内定义 mem）。",
                    raw_value=a_val,
                    hint="请改用 RSVD(gap) / RSVD(razwi)，或移至 REGFILE 外部。",
                )
            size_bytes = 0
            if not e_val:
                bag.error(
                    "E012_BAD_SYNTAX",
                    sheet.cell_loc(row_idx, "E", context=f"RSVD '{name}'"),
                    f"RSVD '{name}' 缺少必填的字节大小（填在 E Bits 列，如 0x100 或 4K）。",
                )
            else:
                try:
                    size_bytes = parse_size(e_val)
                    if size_bytes <= 0:
                        raise ValueError("大小必须大于 0。")
                except ValueError as exc:
                    bag.error(
                        "E012_BAD_SYNTAX",
                        sheet.cell_loc(row_idx, "E", context=f"RSVD '{name}'"),
                        str(exc),
                        raw_value=e_val,
                    )
            cur_children().append(
                RsvdNode(
                    loc=sheet.cell_loc(row_idx, "C", context=f"RSVD '{name}'"),
                    cell_locs={
                        "offset": sheet.cell_loc(row_idx, "B", context=f"RSVD '{name}'"),
                        "regname": sheet.cell_loc(row_idx, "C", context=f"RSVD '{name}'"),
                        "bits": sheet.cell_loc(row_idx, "E", context=f"RSVD '{name}'"),
                    },
                    name=name,
                    mode=mode,  # type: ignore[arg-type]
                    size_bytes=size_bytes,
                    offset=abs_off,
                    rel_offset=rel_off,
                    desc=k_val,
                )
            )
            active_node = None
            continue

        # MEM
        if base == "MEM":
            _check_masked_cols(sheet, row_idx, row, "MEM", f"MEM '{name}'", bag)
            if rf_stack:
                bag.error(
                    "E012_BAD_SYNTAX",
                    sheet.cell_loc(row_idx, "A", context=f"MEM '{name}'"),
                    f"REGFILE '{rf_stack[-1].name}' 内禁止放置 MEM（SystemRDL 2.0 禁止在 regfile 内定义 mem）。",
                    raw_value=a_val,
                    hint="请将 MEM 移至 REGFILE 外部（Block 顶层）。",
                )
                active_node = None
                continue
            if stride is not None:
                bag.error(
                    "E012_BAD_SYNTAX",
                    sheet.cell_loc(row_idx, "C", context=f"MEM '{name}'"),
                    f"MEM '{c_val}' 不支持 +=stride 语法。",
                    raw_value=c_val,
                )
            if not dims:
                bag.error(
                    "E012_BAD_SYNTAX",
                    sheet.cell_loc(row_idx, "C", context=f"MEM '{name}'"),
                    f"MEM '{name}' 必须在名称中指定深度，如 {name}[1024]。",
                    raw_value=c_val,
                )
                entries = 1
            else:
                entries = 1
                for d in dims:
                    entries *= d
            memwidth = block.regwidth
            if e_val:
                try:
                    memwidth = int(e_val)
                    if memwidth <= 0:
                        raise ValueError("memwidth must be positive")
                except ValueError:
                    bag.error(
                        "E012_BAD_SYNTAX",
                        sheet.cell_loc(row_idx, "E", context=f"MEM '{name}'"),
                        f"MEM 位宽 '{e_val}' 必须是正整数。",
                        raw_value=e_val,
                    )
                    memwidth = block.regwidth
            sw_acc = f_val.upper() if f_val else "RW"
            if sw_acc not in cfg.mem_access:
                bag.error(
                    "E106_UNKNOWN_ACCESS",
                    sheet.cell_loc(row_idx, "F", context=f"MEM '{name}'"),
                    f"未知的 MEM 权限 '{sw_acc}'。",
                    raw_value=f_val,
                    hint=f"合法值: {', '.join(cfg.mem_access.keys())}。",
                )
                sw_acc = "RW"
            mem_props: dict[str, str | bool] = {}
            if j_val:
                try:
                    for op, pk, pv in parse_rdl_props_ops(j_val):
                        if pk.startswith(("field:", "rf:")):
                            bag.error(
                                "E012_BAD_SYNTAX",
                                sheet.cell_loc(row_idx, "J", context=f"MEM '{name}'"),
                                f"MEM 不支持跨作用域属性前缀 '{pk}'。",
                                raw_value=j_val,
                            )
                            continue
                        norm_k = pk[4:] if pk.startswith(("mem:", "reg:")) else pk
                        if op == "unset":
                            mem_props.pop(norm_k, None)
                        else:
                            assert pv is not None
                            mem_props[norm_k] = pv
                except ValueError as exc:
                    bag.error(
                        "E012_BAD_SYNTAX",
                        sheet.cell_loc(row_idx, "J", context=f"MEM '{name}'"),
                        str(exc),
                        raw_value=j_val,
                    )
            cur_children().append(
                MemNode(
                    loc=sheet.cell_loc(row_idx, "C", context=f"MEM '{name}'"),
                    cell_locs={
                        "offset": sheet.cell_loc(row_idx, "B", context=f"MEM '{name}'"),
                        "regname": sheet.cell_loc(row_idx, "C", context=f"MEM '{name}'"),
                        "bits": sheet.cell_loc(row_idx, "E", context=f"MEM '{name}'"),
                        "access": sheet.cell_loc(row_idx, "F", context=f"MEM '{name}'"),
                        "props": sheet.cell_loc(row_idx, "J", context=f"MEM '{name}'"),
                    },
                    name=name,
                    entries=entries,
                    memwidth=memwidth,
                    sw_access=cfg.mem_access[sw_acc].sw,
                    offset=abs_off,
                    rel_offset=rel_off,
                    rdl_props=mem_props,
                    desc=k_val,
                )
            )
            active_node = None
            continue

        # INTR
        if base == "INTR":
            _check_masked_cols(sheet, row_idx, row, "INTR_FIRST", f"INTR '{name}'", bag)
            if dims or stride is not None:
                bag.error(
                    "E012_BAD_SYNTAX",
                    sheet.cell_loc(row_idx, "C", context=f"INTR '{name}'"),
                    f"INTR '{c_val}' 不支持数组维度或 +=stride 语法（如需自定义寄存器步长请在 J 列写 stride=0x...）。",
                    raw_value=c_val,
                )
            # Always parse j_val on INTR first row to extract group-level stride/suffix/reg props even when d_val is non-empty
            parsed_j_ops: list[tuple[str, str, str | bool | None]] = []
            parsed_j: dict[str, str | bool] = {}
            parsed_j_unset: set[str] = set()
            if j_val:
                try:
                    parsed_j_ops = parse_rdl_props_ops(j_val)
                    for op, k, v in parsed_j_ops:
                        if op == "unset":
                            parsed_j_unset.add(k)
                            parsed_j.pop(k, None)
                        else:
                            assert v is not None
                            parsed_j[k] = v
                            parsed_j_unset.discard(k)
                except ValueError as exc:
                    bag.error(
                        "E012_BAD_SYNTAX",
                        sheet.cell_loc(row_idx, "J", context=f"INTR '{name}'"),
                        str(exc),
                        raw_value=j_val,
                    )
            intr_stride: int | None = None
            intr_stride_keys = [k for k in list(parsed_j) if (k[4:] if k.startswith("reg:") else k) == "stride"]
            for sk in intr_stride_keys:
                s_val = parsed_j.pop(sk)
                if not isinstance(s_val, str) or not s_val.strip():
                    bag.error(
                        "E012_BAD_SYNTAX",
                        sheet.cell_loc(row_idx, "J", context=f"INTR '{name}'"),
                        "INTR stride 必须指定数值，如 stride=0x8。",
                        raw_value=j_val,
                    )
                else:
                    try:
                        intr_stride = parse_size(s_val)
                        if intr_stride <= 0:
                            raise ValueError("stride 必须大于 0。")
                    except ValueError as exc:
                        bag.error(
                            "E012_BAD_SYNTAX",
                            sheet.cell_loc(row_idx, "J", context=f"INTR '{name}'"),
                            f"INTR stride 非法: {exc}",
                            raw_value=j_val,
                        )
            suffix_list: list[str] | None = None
            suffix_loc = None
            intr_suffix_keys = [k for k in list(parsed_j) if (k[4:] if k.startswith("reg:") else k) == "suffix"]
            for sk in intr_suffix_keys:
                suf_val = parsed_j.pop(sk)
                suffix_loc = sheet.cell_loc(row_idx, "J", context=f"INTR '{name}'")
                suffix_list = _parse_intr_suffix(
                    suf_val,
                    name,
                    suffix_loc,
                    bag,
                    j_val,
                )
            for uk in list(parsed_j_unset):
                if (uk[4:] if uk.startswith("reg:") else uk) in ("stride", "suffix"):
                    parsed_j_unset.discard(uk)

            first_intr_is_rsvd = bool(d_val and d_val.lower() in RESERVED_FIELD_NAMES)

            filtered_j_ops = [
                (op, k, v)
                for op, k, v in parsed_j_ops
                if (k[4:] if k.startswith("reg:") else k) not in ("stride", "suffix")
            ]
            event_ops: list[tuple[str, str, str | bool | None]] = []
            group_ops: list[tuple[str, str, str | bool | None]] = []
            if not d_val:
                group_props = dict(parsed_j)
                group_unset = set(parsed_j_unset)
                group_ops = list(filtered_j_ops)
            elif first_intr_is_rsvd:
                group_props = {}
                group_unset = set()
                for op, pk, pv in filtered_j_ops:
                    if pk.startswith(("mem:", "rf:", "field:")):
                        bag.error(
                            "E012_BAD_SYNTAX",
                            sheet.cell_loc(row_idx, "J", context=f"INTR '{name}' / Field '{d_val}'"),
                            f"保留位 '{d_val}' 同行不支持跨作用域属性前缀 '{pk}'。",
                            raw_value=j_val,
                        )
                        continue
                    if pk.startswith("reg:") or pk in REG_PROP_WHITELIST:
                        group_ops.append((op, pk, pv))
                        if op == "unset":
                            group_unset.add(pk)
                            group_props.pop(pk, None)
                        else:
                            assert pv is not None
                            group_props[pk] = pv
                            group_unset.discard(pk)
                    else:
                        bag.warn(
                            "W002_IGNORED_MASKED_CELL",
                            sheet.cell_loc(row_idx, "J", context=f"INTR '{name}' / Field '{d_val}'"),
                            f"保留位 '{d_val}' 同行 J 列包含非寄存器级属性 '{'!' + pk if op == 'unset' else pk}'，已被忽略。",
                            raw_value=j_val,
                        )
            else:
                group_props = {}
                group_unset = set()
                event_ops = filtered_j_ops
            ig = IntrGroupNode(
                loc=sheet.cell_loc(row_idx, "C", context=f"INTR '{name}'"),
                cell_locs={
                    "kind": sheet.cell_loc(row_idx, "A", context=f"INTR '{name}'"),
                    "offset": sheet.cell_loc(row_idx, "B", context=f"INTR '{name}'"),
                    "regname": sheet.cell_loc(row_idx, "C", context=f"INTR '{name}'"),
                    "props": sheet.cell_loc(row_idx, "J", context=f"INTR '{name}'"),
                    **({"prop:suffix": suffix_loc} if suffix_loc is not None else {}),
                },
                name=name,
                components=[c.lower() for c in kind_spec.args],
                offset=abs_off,
                rel_offset=rel_off,
                stride=intr_stride,
                suffix_list=suffix_list,
                rdl_props=group_props,
                unset_props=group_unset,
                raw_prop_ops=group_ops,
                desc="" if d_val else k_val,
            )
            if d_val:
                fn = parse_field_on_row(
                    row_idx,
                    row,
                    f"INTR '{name}'",
                    is_intr_event=True,
                    override_raw_ops=[] if first_intr_is_rsvd else event_ops,
                )
                if fn is not None:
                    _append_field(ig, fn)
            elif any((e_val, f_val, g_val)):
                bag.error(
                    "E012_BAD_SYNTAX",
                    sheet.cell_loc(row_idx, "D", context=f"INTR '{name}'"),
                    "INTR 首行填写了 Bits/Access/Reset，但缺少必填的 FieldName。",
                )
            cur_children().append(ig)
            active_node = ig
            continue

        # REG / EXT_REG
        is_ext = base == "EXT_REG"
        skip_h = ("H",) if (is_ext and h_val) else ()
        _check_masked_cols(
            sheet,
            row_idx,
            row,
            "EXT_REG_FIRST" if is_ext else "REG_FIRST",
            f"{base} '{name}'",
            bag,
            skip_cols=skip_h,
        )
        shadow = None
        if h_val:
            if is_ext:
                bag.error(
                    "E105_EXT_REG_SHADOW",
                    sheet.cell_loc(row_idx, "H", context=f"EXT_REG '{name}'"),
                    f"EXT_REG '{name}' 禁止叠加 Shadow 属性。",
                    raw_value=h_val,
                    hint="清空 Shadow 列，或将 Kind 改为 REG。",
                )
            else:
                try:
                    shadow = parse_shadow(h_val)
                except ValueError as exc:
                    bag.error(
                        "E012_BAD_SYNTAX",
                        sheet.cell_loc(row_idx, "H", context=f"REG '{name}'"),
                        str(exc),
                        raw_value=h_val,
                    )

        reg_raw_props: dict[str, str | bool] = {}
        reg_raw_unset: set[str] = set()
        reg_raw_ops: list[tuple[str, str, str | bool | None]] = []
        first_is_rsvd = bool(d_val and d_val.lower() in RESERVED_FIELD_NAMES)
        if j_val and (not d_val or first_is_rsvd):
            try:
                parsed_reg_ops = parse_rdl_props_ops(j_val)
                if first_is_rsvd:
                    for op, pk, pv in parsed_reg_ops:
                        if pk.startswith(("mem:", "rf:", "field:")):
                            bag.error(
                                "E012_BAD_SYNTAX",
                                sheet.cell_loc(row_idx, "J", context=f"{base} '{name}' / Field '{d_val}'"),
                                f"保留位 '{d_val}' 同行不支持跨作用域属性前缀 '{pk}'。",
                                raw_value=j_val,
                            )
                            continue
                        if pk.startswith("reg:") or pk in REG_PROP_WHITELIST:
                            reg_raw_ops.append((op, pk, pv))
                            if op == "unset":
                                reg_raw_unset.add(pk)
                                reg_raw_props.pop(pk, None)
                            else:
                                assert pv is not None
                                reg_raw_props[pk] = pv
                                reg_raw_unset.discard(pk)
                        else:
                            bag.warn(
                                "W002_IGNORED_MASKED_CELL",
                                sheet.cell_loc(row_idx, "J", context=f"{base} '{name}' / Field '{d_val}'"),
                                f"保留位 '{d_val}' 同行 J 列包含非寄存器级属性 '{'!' + pk if op == 'unset' else pk}'，已被忽略。",
                                raw_value=j_val,
                            )
                else:
                    reg_raw_ops = parsed_reg_ops
                    for op, pk, pv in reg_raw_ops:
                        if op == "unset":
                            reg_raw_unset.add(pk)
                            reg_raw_props.pop(pk, None)
                        else:
                            assert pv is not None
                            reg_raw_props[pk] = pv
                            reg_raw_unset.discard(pk)
            except ValueError as exc:
                bag.error(
                    "E012_BAD_SYNTAX",
                    sheet.cell_loc(row_idx, "J", context=f"{base} '{name}'"),
                    str(exc),
                    raw_value=j_val,
                )

        reg = RegNode(
            loc=sheet.cell_loc(row_idx, "C", context=f"{base} '{name}'"),
            cell_locs={
                "offset": sheet.cell_loc(row_idx, "B", context=f"{base} '{name}'"),
                "regname": sheet.cell_loc(row_idx, "C", context=f"{base} '{name}'"),
                "shadow": sheet.cell_loc(row_idx, "H", context=f"{base} '{name}'"),
                "props": sheet.cell_loc(row_idx, "J", context=f"{base} '{name}'"),
            },
            name=name,
            external=is_ext,
            offset=abs_off,
            rel_offset=rel_off,
            array_dims=dims,
            stride=stride,
            shadow=shadow,
            raw_props=reg_raw_props,
            raw_unset=reg_raw_unset,
            raw_prop_ops=reg_raw_ops,
            desc="" if d_val else k_val,
        )
        if d_val:
            fn = parse_field_on_row(
                row_idx,
                row,
                f"Reg '{name}'",
                override_raw_ops=[] if first_is_rsvd else None,
            )
            if fn is not None:
                _append_field(reg, fn)
        elif any((e_val, f_val, g_val, i_val)):
            bag.error(
                "E012_BAD_SYNTAX",
                sheet.cell_loc(row_idx, "D", context=f"Reg '{name}'"),
                "寄存器首行填写了 Bits/Access/Reset/Enum，但缺少必填的 FieldName。",
            )
        cur_children().append(reg)
        active_node = reg

    # Unclosed REGFILE check
    while rf_stack:
        unclosed = rf_stack.pop()
        bag.error(
            "E004_REGFILE_BALANCE",
            unclosed.loc,
            f"REGFILE '{unclosed.name}' 未闭合，缺少对应的 END_REGFILE。",
            hint="在 REGFILE 末尾添加 Kind='END_REGFILE' 行。",
        )

    return block
