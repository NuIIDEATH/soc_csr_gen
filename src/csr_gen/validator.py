from __future__ import annotations

import difflib
import math
import re

from .config import AccessMapConfig
from .diagnostics import DiagnosticBag, SourceLoc
from .models import (
    BlockIR,
    EnumNode,
    MemNode,
    RegFileNode,
    RegNode,
    RsvdNode,
    ScopeItem,
    SignalNode,
)
from .syntax import RESET_ALL_ONES, SV_KEYWORDS

OFFICIAL_UDPS = frozenset(
    {
        "buffer_writes",
        "wbuffer_trigger",
        "buffer_reads",
        "rbuffer_trigger",
        "rd_swacc",
        "wr_swacc",
        "intwidth",
        "fracwidth",
        "is_signed",
    }
)


def _next_pow2(n: int) -> int:
    if n <= 1:
        return 1
    return 1 << (n - 1).bit_length()


def _align_up(addr: int, align: int) -> int:
    if align <= 1:
        return addr
    rem = addr % align
    return addr if rem == 0 else addr + (align - rem)


def _total_elems(dims: list[int]) -> int:
    return math.prod(dims) if dims else 1


def _is_valid_width(w: int) -> bool:
    return w >= 8 and (w & (w - 1)) == 0


def _strip_index(seg: str) -> str:
    return re.sub(r"\[[^\]]*\]", "", seg).strip()


def _extract_indices(seg: str) -> list[str]:
    return [m.group(1).strip() for m in re.finditer(r"\[([^\]]*)\]", seg)]


def _validate_indices(
    seg: str,
    dims: list[int],
    trig: str,
    tloc: SourceLoc,
    target_loc: SourceLoc,
    bag: DiagnosticBag,
    *,
    code: str = "E301_BAD_SHADOW_TRIGGER",
    label: str = "Shadow 触发源",
) -> bool:
    indices = _extract_indices(seg)
    if not indices:
        if dims:
            bag.error(
                code,
                tloc,
                f"{label} '{trig}' 引用数组对象 '{_strip_index(seg)}' 时缺少必需的下标（需要 {len(dims)} 维）。",
                raw_value=trig,
                related_loc=target_loc,
            )
            return False
        return True
    if not dims:
        bag.error(
            code,
            tloc,
            f"{label} '{trig}' 对标量对象 '{_strip_index(seg)}' 使用了数组下标。",
            raw_value=trig,
            related_loc=target_loc,
        )
        return False
    if len(indices) != len(dims):
        bag.error(
            code,
            tloc,
            f"{label} '{trig}' 下标维数 ({len(indices)}) 与目标 '{_strip_index(seg)}' 维数 ({len(dims)}) 不匹配。",
            raw_value=trig,
            related_loc=target_loc,
        )
        return False
    for idx_s, dim in zip(indices, dims, strict=True):
        try:
            idx_v = int(idx_s, 0)
        except ValueError:
            bag.error(
                code,
                tloc,
                f"{label} '{trig}' 的下标 '[{idx_s}]' 不是合法整数。",
                raw_value=trig,
                related_loc=target_loc,
            )
            return False
        if idx_v < 0 or idx_v >= dim:
            bag.error(
                code,
                tloc,
                f"{label} '{trig}' 的下标 [{idx_v}] 超出目标维度 [0..{dim - 1}]。",
                raw_value=trig,
                related_loc=target_loc,
            )
            return False
    return True


def _validate_reg_fields(
    reg: RegNode,
    default_regwidth: int,
    cfg: AccessMapConfig,
    bag: DiagnosticBag,
    parity_default: bool,
    *,
    in_external: bool = False,
) -> None:
    if (reg.external or in_external) and (
        reg.shadow is not None
        or reg.rdl_props.get("buffer_writes") is True
        or reg.rdl_props.get("buffer_reads") is True
    ):
        bag.error(
            "E105_EXT_REG_SHADOW",
            reg.cell_locs.get("shadow", reg.cell_locs.get("props", reg.loc)),
            f"EXT_REG / REGFILE(external) 中的寄存器 '{reg.name}' 禁止叠加 Shadow / buffer_writes / buffer_reads 属性。",
        )

    non_rsvd = [f for f in reg.fields if not f.is_reserved]
    if reg.name in SV_KEYWORDS:
        bag.warn(
            "W005_SV_KEYWORD",
            reg.cell_locs.get("regname", reg.loc),
            f"寄存器名 '{reg.name}' 命中 SystemVerilog 保留关键字，生成 RTL/UVM 时可能冲突。",
            raw_value=reg.name,
            hint="建议改用非 SystemVerilog 关键字的命名（如添加后缀）。",
        )
    for fn in non_rsvd:
        if fn.name in SV_KEYWORDS:
            bag.warn(
                "W005_SV_KEYWORD",
                fn.cell_locs.get("name", fn.loc),
                f"字段名 '{fn.name}' 命中 SystemVerilog 保留关键字，生成 RTL/UVM 时可能冲突。",
                raw_value=fn.name,
                hint="建议改用非 SystemVerilog 关键字的命名（如添加后缀）。",
            )
    if not non_rsvd:
        bag.error(
            "E012_BAD_SYNTAX",
            reg.loc,
            f"寄存器 '{reg.name}' 不包含任何有效字段（不能为 0 字段寄存器）。",
            hint="请至少为该寄存器添加一个非保留字段。",
        )

    if reg.regwidth is not None and not _is_valid_width(reg.regwidth):
        bag.error(
            "E012_BAD_SYNTAX",
            reg.cell_locs.get("prop:regwidth", reg.cell_locs.get("props", reg.loc)),
            f"寄存器 '{reg.name}' 的 regwidth ({reg.regwidth}) 必须是 >= 8 的 2 的幂。",
            raw_value=str(reg.regwidth),
            hint="合法值示例: 8, 16, 32, 64, 128。",
        )
    if reg.accesswidth is not None and not _is_valid_width(reg.accesswidth):
        bag.error(
            "E012_BAD_SYNTAX",
            reg.cell_locs.get("prop:accesswidth", reg.cell_locs.get("props", reg.loc)),
            f"寄存器 '{reg.name}' 的 accesswidth ({reg.accesswidth}) 必须是 >= 8 的 2 的幂。",
            raw_value=str(reg.accesswidth),
            hint="合法值示例: 8, 16, 32, 64。",
        )

    explicit_rw = reg.regwidth
    explicit_aw = reg.accesswidth
    max_msb = max((f.msb for f in reg.fields), default=0)

    if explicit_rw is None and max_msb >= default_regwidth:
        inferred_rw = max(64, _next_pow2(max_msb + 1))
        reg.regwidth = inferred_rw
        if explicit_aw is None:
            reg.accesswidth = default_regwidth
            reg.rdl_props.setdefault("accesswidth", str(default_regwidth))
        reg.rdl_props.setdefault("regwidth", str(inferred_rw))
        eff_inferred_aw = reg.accesswidth if reg.accesswidth is not None else default_regwidth
        bag.warn(
            "W101_WIDE_REG_INFERRED",
            reg.loc,
            f"寄存器 '{reg.name}' 字段最高位 ({max_msb}) 达到或超过默认 regwidth ({default_regwidth})，已自动推导 regwidth={inferred_rw}; accesswidth={eff_inferred_aw}。",
            hint="如需跨拍原子读写，请按需在 Shadow 列手动配置 W 或 R。",
        )

    eff_rw = reg.regwidth if (reg.regwidth is not None and _is_valid_width(reg.regwidth)) else default_regwidth
    eff_aw = reg.accesswidth if (reg.accesswidth is not None and _is_valid_width(reg.accesswidth)) else default_regwidth
    if eff_aw > eff_rw:
        if explicit_aw is not None:
            bag.error(
                "E012_BAD_SYNTAX",
                reg.cell_locs.get("prop:accesswidth", reg.cell_locs.get("props", reg.loc)),
                f"寄存器 '{reg.name}' 显式指定的 accesswidth ({eff_aw}) 不能大于 regwidth ({eff_rw})。",
                raw_value=f"regwidth={eff_rw};accesswidth={eff_aw}",
            )
        else:
            reg.accesswidth = eff_rw
            reg.rdl_props["accesswidth"] = str(eff_rw)

    # O(N log N) sorted interval sweep for bit overlap (including rsvd fields)
    intervals = sorted(reg.fields, key=lambda f: (f.lsb, f.msb))
    prev_f = None
    for fn in intervals:
        if prev_f is not None and fn.lsb <= prev_f.msb:
            bag.error(
                "E102_BIT_OVERLAP",
                fn.cell_locs.get("bits", fn.loc),
                f"字段 '{fn.name}' [{fn.msb}:{fn.lsb}] 与字段 '{prev_f.name}' [{prev_f.msb}:{prev_f.lsb}] 位域重叠。",
                raw_value=f"[{fn.msb}:{fn.lsb}]",
                related_loc=prev_f.loc,
                hint="调整位域范围消除重叠。",
            )
            if fn.msb > prev_f.msb:
                prev_f = fn
        else:
            prev_f = fn

    seen_fields: dict[str, SourceLoc] = {}
    for fn in reg.fields:
        # Bit range check
        if fn.msb >= eff_rw:
            bag.error(
                "E101_BIT_OUT_OF_RANGE",
                fn.cell_locs.get("bits", fn.loc),
                f"字段 '{fn.name}' 位域 [{fn.msb}:{fn.lsb}] 超出寄存器 '{reg.name}' 位宽 ({eff_rw})。",
                raw_value=f"[{fn.msb}:{fn.lsb}]",
                hint=f"将最高位调整至 <= {eff_rw - 1}，或显式设置 regwidth。",
            )

        if fn.is_reserved:
            continue

        # Duplicate field name
        if fn.name in seen_fields:
            bag.error(
                "E003_DUPLICATE_NAME",
                fn.loc,
                f"寄存器 '{reg.name}' 内字段 '{fn.name}' 重名。",
                raw_value=fn.name,
                related_loc=seen_fields[fn.name],
            )
        else:
            seen_fields[fn.name] = fn.loc

        # Only macro-expanded fields (origin != "user") bypass field_access validation
        acc_key = fn.access.upper()
        is_macro_field = fn.origin != "user"
        acc_spec = None if is_macro_field else cfg.field_access.get(acc_key)

        if not is_macro_field and acc_spec is None:
            matches = difflib.get_close_matches(acc_key, list(cfg.field_access.keys()), n=3, cutoff=0.4)
            hint = f"是否指 {', '.join(matches)}？" if matches else f"合法值示例: {', '.join(list(cfg.field_access.keys())[:8])}。"
            bag.error(
                "E106_UNKNOWN_ACCESS",
                fn.cell_locs.get("access", fn.loc),
                f"未知的 Access 属性 '{fn.access}'。",
                raw_value=fn.access,
                hint=hint,
            )

        # Reset validation (expand '1 to all-ones before range/policy checks, bounded to avoid OOM)
        width = max(1, fn.msb - fn.lsb + 1)
        if fn.reset_val == RESET_ALL_ONES:
            if width <= eff_rw and width <= 1024:
                fn.reset_val = (1 << width) - 1
            elif width <= eff_rw:
                bag.error(
                    "E103_RESET_INVALID",
                    fn.cell_locs.get("reset", fn.loc),
                    f"字段 '{fn.name}' ({width}-bit) 位宽超过 1024-bit，不支持 '1 全 1 展开。",
                    raw_value=fn.reset_raw,
                    hint="请改用显式数值或缩小字段位宽。",
                )
                fn.reset_val = None
            else:
                fn.reset_val = 0
        if fn.reset_val is not None:
            if fn.reset_val.bit_length() > width:
                max_hint = f"0x{(1 << width) - 1:x}" if width <= 64 else f"2^{width}-1"
                bag.error(
                    "E103_RESET_INVALID",
                    fn.cell_locs.get("reset", fn.loc),
                    f"字段 '{fn.name}' ({width}-bit) 复位值 {fn.reset_raw or fn.reset_val} 超出最大值 {max_hint}。",
                    raw_value=fn.reset_raw,
                    hint=f"请将复位值调整到 [0, {max_hint}] 范围内。",
                )
            if fn.reset_lit_width is not None and fn.reset_lit_width != width:
                bag.warn(
                    "W103_RESET_WIDTH_MISMATCH",
                    fn.cell_locs.get("reset", fn.loc),
                    f"字段 '{fn.name}' ({width}-bit) 的复位字面量声明位宽为 {fn.reset_lit_width}-bit。",
                    raw_value=fn.reset_raw,
                    hint=f"建议改为 {width}'h... 或 {width}'b... 以保持位宽一致。",
                )

        if acc_spec is not None:
            pol = acc_spec.reset_policy
            # EXT_REG / REGFILE(external) relaxes required -> optional
            if (reg.external or in_external) and pol == "required":
                pol = "optional"
            if pol == "required" and fn.reset_val is None:
                bag.error(
                    "E103_RESET_INVALID",
                    fn.cell_locs.get("reset", fn.loc),
                    f"字段 '{fn.name}' (Access={fn.access}) 的 reset_policy 为 required，必须填写复位值。",
                    raw_value=fn.reset_raw,
                    hint="请填写显式复位值（如 0x0）。",
                )
            elif pol == "forbidden" and fn.reset_val is not None:
                bag.error(
                    "E103_RESET_INVALID",
                    fn.cell_locs.get("reset", fn.loc),
                    f"字段 '{fn.name}' (Access={fn.access}) 的 reset_policy 为 forbidden，不允许填写复位值。",
                    raw_value=fn.reset_raw,
                    hint="请清空 Reset 列或填写 '-'。",
                )
            elif pol == "zero_only":
                if fn.reset_val is None:
                    if "reset" in fn.unset_props:
                        bag.error(
                            "E103_RESET_INVALID",
                            fn.cell_locs.get("props", fn.loc),
                            f"字段 '{fn.name}' (Access={fn.access}) 的 reset_policy 为 zero_only，不能使用 !reset 取消复位值。",
                            raw_value="!reset",
                        )
                    else:
                        fn.reset_val = 0
                        fn.reset_raw = "0"
                elif fn.reset_val != 0:
                    bag.error(
                        "E103_RESET_INVALID",
                        fn.cell_locs.get("reset", fn.loc),
                        f"字段 '{fn.name}' (Access={fn.access}) 的 reset_policy 为 zero_only，复位值必须为 0。",
                        raw_value=fn.reset_raw,
                        hint="请将 Reset 改为 0 或留空。",
                    )

        # Apply field unset_props
        for k in list(fn.unset_props):
            fn.rdl_props.pop(k, None)

        # W107 & paritycheck on pure wire field
        sw_p = fn.rdl_props.get("sw")
        hw_p = fn.rdl_props.get("hw")
        has_we = (fn.rdl_props.get("we") is True) or (fn.rdl_props.get("wel") is True)
        is_pure_wire = (
            sw_p == "r"
            and hw_p == "w"
            and not has_we
            and not fn.rdl_props.get("hwset")
            and not fn.rdl_props.get("hwclr")
            and not fn.rdl_props.get("onread")
            and not fn.rdl_props.get("counter")
            and fn.rdl_props.get("sticky") is not True
            and fn.rdl_props.get("stickybit") is not True
            and fn.intr_mod in (None, "nonsticky intr")
        )
        explicit_parity = fn.rdl_props.get("paritycheck") is True
        if is_pure_wire and explicit_parity:
            bag.warn(
                "W107_PARITY_ON_WIRE",
                fn.cell_locs.get("props", fn.loc),
                f"纯组合线网字段 '{fn.name}' (sw=r; hw=w 无 we) 显式开启了 paritycheck。",
                hint="组合输入无存储体，建议移除 paritycheck=true 或使用 !paritycheck。",
            )
        # Removing a local assignment alone would inherit the addrmap default.
        if parity_default and "paritycheck" in fn.unset_props:
            fn.rdl_props["paritycheck"] = False
            fn.unset_props.discard("paritycheck")
        elif parity_default and is_pure_wire and not explicit_parity and fn.rdl_props.get("paritycheck") is not False:
            fn.rdl_props["paritycheck"] = False

        # 1.9: paritycheck on a field with local storage requires an explicit reset value
        eff_parity = fn.rdl_props.get("paritycheck") is True or (
            parity_default and fn.rdl_props.get("paritycheck") is not False and "paritycheck" not in fn.unset_props
        )
        if eff_parity and not reg.external and not in_external and not is_pure_wire and fn.reset_val is None:
            bag.error(
                "E103_RESET_INVALID",
                fn.cell_locs.get("reset", fn.loc),
                f"字段 '{fn.name}' 开启了 paritycheck 且包含本地存储，必须指定复位值。",
                raw_value=fn.reset_raw,
                hint="请填写 Reset 值（如 0），或在 RDL_Props 中添加 !paritycheck 关闭该字段校验。",
            )


def _collect_udps(block: BlockIR) -> None:
    def walk(items: list[ScopeItem]) -> None:
        for item in items:
            if isinstance(item, RegFileNode):
                for k in item.rdl_props:
                    if k in OFFICIAL_UDPS:
                        block.used_udps.add(k)
                walk(item.children)
            elif isinstance(item, RegNode):
                for k in item.rdl_props:
                    if k in OFFICIAL_UDPS:
                        block.used_udps.add(k)
                if item.lifted_wbuffer_trigger:
                    block.used_udps.add("wbuffer_trigger")
                if item.lifted_rbuffer_trigger:
                    block.used_udps.add("rbuffer_trigger")
                for fn in item.fields:
                    for k in fn.rdl_props:
                        if k in OFFICIAL_UDPS:
                            block.used_udps.add(k)
            elif isinstance(item, MemNode):
                for k in item.rdl_props:
                    if k in OFFICIAL_UDPS:
                        block.used_udps.add(k)

    walk(block.children)


def _validate_enum_node(en: EnumNode, bag: DiagnosticBag) -> None:
    if not en.items:
        bag.error(
            "E303_ENUM_INVALID",
            en.loc,
            f"枚举 '{en.name}' 不包含任何枚举项。",
            hint="请至少为该 ENUM 添加一个枚举项。",
        )
        return
    seen_names: dict[str, SourceLoc] = {}
    seen_vals: dict[int, SourceLoc] = {}
    for ei in en.items:
        if ei.name in seen_names:
            bag.error(
                "E303_ENUM_INVALID",
                ei.loc,
                f"枚举 '{en.name}' 中存在重名枚举项 '{ei.name}'。",
                raw_value=ei.name,
                related_loc=seen_names[ei.name],
            )
        else:
            seen_names[ei.name] = ei.loc
        if ei.value in seen_vals:
            bag.error(
                "E303_ENUM_INVALID",
                ei.loc,
                f"枚举 '{en.name}' 中枚举项 '{ei.name}' 的值 ({ei.value}) 与已有项重复。",
                raw_value=str(ei.value),
                related_loc=seen_vals[ei.value],
            )
        else:
            seen_vals[ei.value] = ei.loc


def _validate_scope(
    items: list[ScopeItem],
    default_regwidth: int,
    cfg: AccessMapConfig,
    bag: DiagnosticBag,
    parity_default: bool,
    parent_signals: dict[str, SignalNode],
    parent_regs: dict[str, RegNode],
    parent_regfiles: dict[str, RegFileNode],
    parent_enums: dict[str, EnumNode],
    initial_seen: dict[str, SourceLoc] | None = None,
    in_external: bool = False,
) -> tuple[int, int]:
    """Validate a scope (Pass 1, 2, 3) and return (total_span_bytes, concrete_rdl_span_bytes)."""
    local_signals: dict[str, SignalNode] = {}
    local_regs: dict[str, RegNode] = {}
    local_regfiles: dict[str, RegFileNode] = {}
    local_enums: dict[str, EnumNode] = {}
    seen_names: dict[str, SourceLoc] = dict(initial_seen or {})

    # Pre-register signals, enums, regs, regfiles for Pass 3 cross-refs and Pass 1 dup checks
    scope_field_reset: tuple[str, SourceLoc] | None = None
    for s_name, s_node in parent_signals.items():
        if initial_seen and s_name in initial_seen and s_node.props.get("field_reset") is True:
            scope_field_reset = (s_name, s_node.loc)
            break

    for item in items:
        if isinstance(item, SignalNode):
            if item.name in SV_KEYWORDS:
                bag.warn(
                    "W005_SV_KEYWORD",
                    item.loc,
                    f"信号名 '{item.name}' 命中 SystemVerilog 保留关键字，生成 RTL 时可能冲突。",
                    raw_value=item.name,
                    hint="建议改用非 SystemVerilog 关键字的命名（如添加后缀）。",
                )
            if item.name in seen_names:
                bag.error(
                    "E003_DUPLICATE_NAME",
                    item.loc,
                    f"同作用域存在重名对象 '{item.name}'。",
                    raw_value=item.name,
                    related_loc=seen_names[item.name],
                )
            else:
                seen_names[item.name] = item.loc
            local_signals[item.name] = item
            # M09: check field_reset polarity & duplicate field_reset in same hierarchy
            if item.props.get("field_reset") is True:
                if (item.props.get("activehigh") is not True) and (item.props.get("activelow") is not True):
                    bag.error(
                        "E302_BAD_RESET_SIGNAL",
                        item.loc,
                        f"复位信号 '{item.name}' 声明了 field_reset，但缺少 activehigh 或 activelow 极性。",
                        raw_value=item.name,
                    )
                if scope_field_reset is not None and scope_field_reset[0] != item.name:
                    bag.error(
                        "E302_BAD_RESET_SIGNAL",
                        item.loc,
                        f"同层级已存在默认复位信号 '{scope_field_reset[0]}'，不能重复声明 field_reset 信号 '{item.name}'。",
                        raw_value=item.name,
                        related_loc=scope_field_reset[1],
                        hint="若需额外独立复位信号，请在 SIGNAL 行移除 field_reset 或将 @reset 设为 NONE。",
                    )
                else:
                    scope_field_reset = (item.name, item.loc)
        elif isinstance(item, EnumNode):
            _validate_enum_node(item, bag)
            if item.name in seen_names:
                bag.error(
                    "E003_DUPLICATE_NAME",
                    item.loc,
                    f"同作用域存在重名枚举 '{item.name}'。",
                    raw_value=item.name,
                    related_loc=seen_names[item.name],
                )
            else:
                seen_names[item.name] = item.loc
            local_enums[item.name] = item
        elif isinstance(item, (RegNode, MemNode, RsvdNode, RegFileNode)):
            if item.name in seen_names:
                bag.error(
                    "E003_DUPLICATE_NAME",
                    item.loc,
                    f"同作用域存在重名对象 '{item.name}'。",
                    raw_value=item.name,
                    related_loc=seen_names[item.name],
                )
            else:
                seen_names[item.name] = item.loc
            if isinstance(item, RegNode):
                local_regs[item.name] = item
            elif isinstance(item, RegFileNode):
                local_regfiles[item.name] = item

    all_signals = {**parent_signals, **local_signals}
    all_regs = {**parent_regs, **local_regs}
    all_regfiles = {**parent_regfiles, **local_regfiles}
    all_enums = {**parent_enums, **local_enums}

    # Pass 1 & 2
    cursor = 0
    concrete_cursor = 0
    placed: list[tuple[int, int, str, SourceLoc]] = []  # (start, end, name, loc)

    def check_overlap(start: int, end: int, name: str, loc: SourceLoc) -> None:
        for p_start, p_end, p_name, p_loc in placed:
            if start < p_end and p_start < end:
                bag.error(
                    "E203_ADDR_OVERLAP",
                    loc,
                    f"对象 '{name}' 占用地址 [0x{start:04X}, 0x{end:04X})，与 '{p_name}' 占用区间 [0x{p_start:04X}, 0x{p_end:04X}) 重叠。",
                    raw_value=f"0x{start:04X}",
                    related_loc=p_loc,
                    hint=f"将 '{name}' 的 Offset 调整至 >= 0x{p_end:04X}，或清空 Offset 列自动顺延。",
                )
                break
        placed.append((start, end, name, loc))

    for item in items:
        if isinstance(item, RegNode):
            _validate_reg_fields(item, default_regwidth, cfg, bag, parity_default, in_external=in_external)
            eff_rw = item.regwidth if (item.regwidth is not None and _is_valid_width(item.regwidth)) else default_regwidth
            eff_aw = item.accesswidth if (item.accesswidth is not None and _is_valid_width(item.accesswidth)) else default_regwidth
            elem_size = eff_rw // 8
            align = max(1, eff_aw // 8)
            n_elems = _total_elems(item.array_dims)

            if item.stride is not None:
                if item.stride < elem_size:
                    bag.error(
                        "E202_STRIDE_TOO_SMALL",
                        item.cell_locs.get("regname", item.loc),
                        f"数组 '{item.name}' 步长 (0x{item.stride:X}) 小于单元素大小 (0x{elem_size:X})。",
                        hint=f"将步长调整为 >= 0x{elem_size:X}。",
                    )
                if item.stride % align != 0:
                    bag.error(
                        "E204_OFFSET_UNALIGNED",
                        item.cell_locs.get("regname", item.loc),
                        f"数组 '{item.name}' 步长 (0x{item.stride:X}) 未按 accesswidth/8 ({align}B) 对齐。",
                        raw_value=f"0x{item.stride:X}",
                    )
                total_size = n_elems * item.stride
            else:
                total_size = n_elems * elem_size

            if item.offset is not None:
                addr = item.offset
            elif item.rel_offset is not None:
                addr = _align_up(cursor + item.rel_offset, align)
            else:
                addr = _align_up(cursor, align)

            if addr % align != 0:
                bag.error(
                    "E204_OFFSET_UNALIGNED",
                    item.cell_locs.get("offset", item.loc),
                    f"寄存器 '{item.name}' 偏移 0x{addr:04X} 未按 accesswidth/8 ({align}B) 对齐。",
                    raw_value=f"0x{addr:04X}",
                    hint=f"建议对齐地址: 0x{_align_up(addr, align):04X}。",
                )

            item.computed_offset = addr
            item.computed_size = total_size
            check_overlap(addr, addr + total_size, item.name, item.cell_locs.get("offset", item.loc))
            cursor = max(cursor, addr + total_size)
            concrete_cursor = max(concrete_cursor, addr + total_size)

        elif isinstance(item, MemNode):
            if item.name in SV_KEYWORDS:
                bag.warn(
                    "W005_SV_KEYWORD",
                    item.cell_locs.get("regname", item.loc),
                    f"存储器名 '{item.name}' 命中 SystemVerilog 保留关键字，生成 RTL/UVM 时可能冲突。",
                    raw_value=item.name,
                    hint="建议改用非 SystemVerilog 关键字的命名（如添加后缀）。",
                )
            # SystemRDL 2.0: mem word stride is next power-of-2 >= ceil(memwidth / 8)
            word_bytes = _next_pow2(max(1, math.ceil(item.memwidth / 8)))
            total_size = item.entries * word_bytes
            pow2_align = _next_pow2(total_size)

            if item.offset is not None:
                addr = item.offset
            elif item.rel_offset is not None:
                addr = _align_up(cursor + item.rel_offset, pow2_align)
            else:
                addr = _align_up(cursor, pow2_align)

            if addr % pow2_align != 0:
                suggested = _align_up(addr, pow2_align)
                bag.error(
                    "E201_MEM_UNALIGNED",
                    item.cell_locs.get("offset", item.loc),
                    f"MEM '{item.name}' (总大小 0x{total_size:X}) 的偏移 0x{addr:04X} 未按 2 的幂对齐 (0x{pow2_align:X})。",
                    raw_value=f"0x{addr:04X}",
                    hint=f"建议将 Offset 调整为 0x{suggested:04X}。",
                )

            item.computed_offset = addr
            item.computed_size = total_size
            check_overlap(addr, addr + total_size, item.name, item.cell_locs.get("offset", item.loc))
            cursor = max(cursor, addr + total_size)
            concrete_cursor = max(concrete_cursor, addr + total_size)

        elif isinstance(item, RsvdNode):
            align = max(1, default_regwidth // 8)
            if item.offset is not None:
                addr = item.offset
            elif item.rel_offset is not None:
                addr = _align_up(cursor + item.rel_offset, align)
            else:
                addr = _align_up(cursor, align)
            item.computed_offset = addr
            item.computed_size = item.size_bytes
            if item.size_bytes > 0:
                check_overlap(addr, addr + item.size_bytes, item.name, item.cell_locs.get("offset", item.loc))
                cursor = max(cursor, addr + item.size_bytes)

        elif isinstance(item, RegFileNode):
            if item.name in SV_KEYWORDS:
                bag.warn(
                    "W005_SV_KEYWORD",
                    item.cell_locs.get("regname", item.loc),
                    f"REGFILE 名 '{item.name}' 命中 SystemVerilog 保留关键字，生成 RTL/UVM 时可能冲突。",
                    raw_value=item.name,
                    hint="建议改用非 SystemVerilog 关键字的命名（如添加后缀）。",
                )
            has_rf_addr = any(
                isinstance(ch, (RegNode, MemNode, RegFileNode)) or (isinstance(ch, RsvdNode) and ch.mode != "gap")
                for ch in item.children
            )
            if not has_rf_addr:
                bag.warn(
                    "W004_EMPTY_SCOPE",
                    item.loc,
                    f"REGFILE '{item.name}' 不包含任何寄存器、存储器或子 REGFILE 定义。",
                    hint="请在 REGFILE 内添加至少一个地址对象，或删除空 REGFILE。",
                )
            elem_size, concrete_elem_size = _validate_scope(
                item.children,
                default_regwidth,
                cfg,
                bag,
                parity_default,
                all_signals,
                all_regs,
                all_regfiles,
                all_enums,
                in_external=in_external or item.external,
            )
            n_elems = _total_elems(item.array_dims)
            rf_base_align = max(1, default_regwidth // 8)
            # B10: Honor explicit `alignment` on RegFileNode in layout & alignment checks
            rf_explicit_align = 1
            if "alignment" in item.rdl_props:
                al_raw = item.rdl_props["alignment"]
                if isinstance(al_raw, bool):
                    bag.error(
                        "E012_BAD_SYNTAX",
                        item.cell_locs.get("props", item.loc),
                        f"REGFILE '{item.name}' 的 alignment 必须是正的 2 的幂整数。",
                        raw_value=str(al_raw),
                    )
                else:
                    try:
                        al_v = int(str(al_raw), 0)
                        if al_v <= 0 or (al_v & (al_v - 1)) != 0:
                            raise ValueError("not pow2")
                        rf_explicit_align = al_v
                    except ValueError:
                        bag.error(
                            "E012_BAD_SYNTAX",
                            item.cell_locs.get("props", item.loc),
                            f"REGFILE '{item.name}' 的 alignment '{al_raw}' 必须是正的 2 的幂整数。",
                            raw_value=str(al_raw),
                        )

            # B2: If array REGFILE has trailing RSVD(gap) extending elem_size beyond concrete RDL children,
            # materialize explicit stride so emitted RDL matches validator layout.
            if item.array_dims and item.stride is None and elem_size > concrete_elem_size:
                item.stride = elem_size

            if item.stride is not None:
                if item.stride < elem_size:
                    bag.error(
                        "E202_STRIDE_TOO_SMALL",
                        item.cell_locs.get("regname", item.loc),
                        f"REGFILE 数组 '{item.name}' 步长 (0x{item.stride:X}) 小于单元素大小 (0x{elem_size:X})。",
                        hint=f"将步长调整为 >= 0x{elem_size:X}。",
                    )
                if item.stride % rf_base_align != 0:
                    bag.error(
                        "E204_OFFSET_UNALIGNED",
                        item.cell_locs.get("regname", item.loc),
                        f"REGFILE 数组 '{item.name}' 步长 (0x{item.stride:X}) 未按 {rf_base_align}B 对齐。",
                        raw_value=f"0x{item.stride:X}",
                    )
                total_size = n_elems * item.stride
            else:
                total_size = n_elems * elem_size

            align = max(_next_pow2(total_size) if item.external else rf_base_align, rf_explicit_align)
            if item.offset is not None:
                addr = item.offset
            elif item.rel_offset is not None:
                addr = _align_up(cursor + item.rel_offset, align)
            else:
                addr = _align_up(cursor, align)

            if item.external and addr % align != 0:
                suggested = _align_up(addr, align)
                bag.error(
                    "E201_MEM_UNALIGNED",
                    item.cell_locs.get("offset", item.loc),
                    f"EXT_REGFILE '{item.name}' (总大小 0x{total_size:X}) 的偏移 0x{addr:04X} 未按 2 的幂对齐 (0x{align:X})。",
                    raw_value=f"0x{addr:04X}",
                    hint=f"建议将 Offset 调整为 0x{suggested:04X}。",
                )
            elif not item.external and addr % align != 0:
                suggested = _align_up(addr, align)
                bag.error(
                    "E204_OFFSET_UNALIGNED",
                    item.cell_locs.get("offset", item.loc),
                    f"REGFILE '{item.name}' 的偏移 0x{addr:04X} 未按 {align}B 对齐。",
                    raw_value=f"0x{addr:04X}",
                    hint=f"建议对齐地址: 0x{suggested:04X}。",
                )

            item.computed_offset = addr
            item.computed_size = total_size
            if total_size > 0:
                check_overlap(addr, addr + total_size, item.name, item.cell_locs.get("offset", item.loc))
                cursor = max(cursor, addr + total_size)
                concrete_end = addr + (n_elems * item.stride if item.stride is not None else n_elems * concrete_elem_size)
                concrete_cursor = max(concrete_cursor, concrete_end)

    # Pass 3: cross-symbol reference checks
    def _trig_loc(reg_item: RegNode) -> SourceLoc:
        if reg_item.shadow is None:
            return reg_item.cell_locs.get("props", reg_item.loc)
        return reg_item.cell_locs.get("shadow", reg_item.loc)

    def _validate_regfile_path(rf: RegFileNode, rest: list[str], trig: str, reg_item: RegNode) -> None:
        tloc = _trig_loc(reg_item)
        if not rest:
            bag.error(
                "E301_BAD_SHADOW_TRIGGER",
                tloc,
                f"Shadow 触发源 '{trig}' 指向 REGFILE '{rf.name}'，请指定具体寄存器或信号。",
                raw_value=trig,
            )
            return
        head = _strip_index(rest[0])
        tail = rest[1:]
        for ch in rf.children:
            if isinstance(ch, SignalNode) and ch.name == head:
                _validate_indices(rest[0], [], trig, tloc, ch.loc, bag)
                if tail:
                    bag.error(
                        "E301_BAD_SHADOW_TRIGGER",
                        tloc,
                        f"Shadow 触发源 '{trig}' 在信号 '{ch.name}' 后存在多余路径段 '{'.'.join(tail)}'。",
                        raw_value=trig,
                        related_loc=ch.loc,
                    )
                    return
                if (ch.props.get("activehigh") is not True) and (ch.props.get("activelow") is not True):
                    bag.error(
                        "E301_BAD_SHADOW_TRIGGER",
                        tloc,
                        f"Shadow 触发信号 '{trig}' 缺少 activehigh 或 activelow 属性。",
                        raw_value=trig,
                        related_loc=ch.loc,
                    )
                return
            if isinstance(ch, RegNode) and ch.name == head:
                _validate_indices(rest[0], ch.array_dims, trig, tloc, ch.loc, bag)
                if len(tail) > 1:
                    bag.error(
                        "E301_BAD_SHADOW_TRIGGER",
                        tloc,
                        f"Shadow 触发源 '{trig}' 存在多余路径段 '{'.'.join(tail[1:])}'。",
                        raw_value=trig,
                        related_loc=ch.loc,
                    )
                    return
                if tail:
                    _validate_indices(tail[0], [], trig, tloc, ch.loc, bag)
                    fld_name = _strip_index(tail[0])
                    if not any(f.name == fld_name and not f.is_reserved for f in ch.fields):
                        bag.error(
                            "E301_BAD_SHADOW_TRIGGER",
                            tloc,
                            f"Shadow 触发源 '{trig}' 中寄存器 '{ch.name}' 不包含字段 '{fld_name}'。",
                            raw_value=trig,
                            related_loc=ch.loc,
                        )
                return
            if isinstance(ch, RegFileNode) and ch.name == head:
                _validate_indices(rest[0], ch.array_dims, trig, tloc, ch.loc, bag)
                _validate_regfile_path(ch, tail, trig, reg_item)
                return
        bag.error(
            "E301_BAD_SHADOW_TRIGGER",
            tloc,
            f"Shadow 触发源 '{trig}' 中 REGFILE '{rf.name}' 不包含子成员 '{head}'。",
            raw_value=trig,
            related_loc=rf.loc,
        )

    for item in items:
        if not isinstance(item, RegNode):
            continue
        triggers_to_check: list[str] = []
        if item.lifted_wbuffer_trigger:
            triggers_to_check.append(item.lifted_wbuffer_trigger)
        elif item.shadow is not None and item.shadow.write_trigger:
            triggers_to_check.append(item.shadow.write_trigger)
        if item.lifted_rbuffer_trigger:
            triggers_to_check.append(item.lifted_rbuffer_trigger)
        elif item.shadow is not None and item.shadow.read_trigger:
            triggers_to_check.append(item.shadow.read_trigger)

        tloc = _trig_loc(item)
        for trig in triggers_to_check:
            trig_target = trig.split("->", 1)[0].strip() if "->" in trig else trig
            parts = trig_target.split(".")
            base_trig = _strip_index(parts[0])
            if base_trig in all_signals:
                sig = all_signals[base_trig]
                _validate_indices(parts[0], [], trig, tloc, sig.loc, bag)
                if len(parts) > 1:
                    bag.error(
                        "E301_BAD_SHADOW_TRIGGER",
                        tloc,
                        f"Shadow 触发源 '{trig}' 在信号 '{base_trig}' 后存在多余路径段。",
                        raw_value=trig,
                        related_loc=sig.loc,
                    )
                elif (sig.props.get("activehigh") is not True) and (sig.props.get("activelow") is not True):
                    bag.error(
                        "E301_BAD_SHADOW_TRIGGER",
                        tloc,
                        f"Shadow 触发信号 '{base_trig}' 缺少 activehigh 或 activelow 属性。",
                        raw_value=trig,
                        related_loc=sig.loc,
                    )
            elif base_trig in all_regs:
                target_reg = all_regs[base_trig]
                _validate_indices(parts[0], target_reg.array_dims, trig, tloc, target_reg.loc, bag)
                if len(parts) > 2:
                    bag.error(
                        "E301_BAD_SHADOW_TRIGGER",
                        tloc,
                        f"Shadow 触发源 '{trig}' 存在多余路径段 '{'.'.join(parts[2:])}'。",
                        raw_value=trig,
                        related_loc=target_reg.loc,
                    )
                elif len(parts) == 2:
                    _validate_indices(parts[1], [], trig, tloc, target_reg.loc, bag)
                    fld_name = _strip_index(parts[1])
                    if not any(f.name == fld_name and not f.is_reserved for f in target_reg.fields):
                        bag.error(
                            "E301_BAD_SHADOW_TRIGGER",
                            tloc,
                            f"Shadow 触发源 '{trig}' 中寄存器 '{base_trig}' 不包含字段 '{fld_name}'。",
                            raw_value=trig,
                            related_loc=target_reg.loc,
                        )
            elif base_trig in all_regfiles:
                target_rf = all_regfiles[base_trig]
                _validate_indices(parts[0], target_rf.array_dims, trig, tloc, target_rf.loc, bag)
                _validate_regfile_path(target_rf, parts[1:], trig, item)
            else:
                bag.error(
                    "E301_BAD_SHADOW_TRIGGER",
                    tloc,
                    f"Shadow 触发源 '{trig}' 未在当前或父作用域声明为 SIGNAL 或 REG。",
                    raw_value=trig,
                    hint=f"请在表中添加 SIGNAL '{base_trig}' 并指定 activehigh/activelow。",
                )

        for fn in item.fields:
            if fn.is_reserved:
                continue
            # resetsignal check using dedicated lifted_resetsignal field
            rst_sig = fn.lifted_resetsignal or (
                fn.rdl_props.get("resetsignal") if isinstance(fn.rdl_props.get("resetsignal"), str) else None
            )
            if isinstance(rst_sig, str) and rst_sig:
                resolved_sig: SignalNode | None = all_signals.get(rst_sig)
                if resolved_sig is None and "." not in rst_sig:
                    base_rst = _strip_index(rst_sig)
                    if base_rst in all_signals:
                        resolved_sig = all_signals[base_rst]
                        _validate_indices(
                            rst_sig,
                            [],
                            rst_sig,
                            fn.cell_locs.get("props", fn.loc),
                            resolved_sig.loc,
                            bag,
                            code="E302_BAD_RESET_SIGNAL",
                            label="resetsignal",
                        )
                elif resolved_sig is None and "." in rst_sig:
                    raw_sig_parts = rst_sig.split(".")
                    sig_parts = [_strip_index(p) for p in raw_sig_parts]
                    if sig_parts[0] in all_regfiles:
                        cur_rf = all_regfiles[sig_parts[0]]
                        _validate_indices(
                            raw_sig_parts[0],
                            cur_rf.array_dims,
                            rst_sig,
                            fn.cell_locs.get("props", fn.loc),
                            cur_rf.loc,
                            bag,
                            code="E302_BAD_RESET_SIGNAL",
                            label="resetsignal",
                        )
                        cur_children = cur_rf.children
                        for raw_seg, seg in zip(raw_sig_parts[1:-1], sig_parts[1:-1], strict=True):
                            nxt_rf = next((c for c in cur_children if isinstance(c, RegFileNode) and c.name == seg), None)
                            if nxt_rf is None:
                                cur_children = []
                                break
                            _validate_indices(
                                raw_seg,
                                nxt_rf.array_dims,
                                rst_sig,
                                fn.cell_locs.get("props", fn.loc),
                                nxt_rf.loc,
                                bag,
                                code="E302_BAD_RESET_SIGNAL",
                                label="resetsignal",
                            )
                            cur_children = nxt_rf.children
                        resolved_sig = next(
                            (c for c in cur_children if isinstance(c, SignalNode) and c.name == sig_parts[-1]),
                            None,
                        )
                        if resolved_sig is not None:
                            _validate_indices(
                                raw_sig_parts[-1],
                                [],
                                rst_sig,
                                fn.cell_locs.get("props", fn.loc),
                                resolved_sig.loc,
                                bag,
                                code="E302_BAD_RESET_SIGNAL",
                                label="resetsignal",
                            )
                if resolved_sig is None:
                    bag.error(
                        "E302_BAD_RESET_SIGNAL",
                        fn.cell_locs.get("props", fn.loc),
                        f"字段 '{fn.name}' 的 resetsignal '{rst_sig}' 未声明。",
                        raw_value=rst_sig,
                    )
                else:
                    sig_props = resolved_sig.props
                    has_pol = (sig_props.get("activehigh") is True) or (sig_props.get("activelow") is True)
                    has_rst_timing = (
                        (sig_props.get("field_reset") is True)
                        or (sig_props.get("async") is True)
                        or (sig_props.get("sync") is True)
                    )
                    if not has_pol or not has_rst_timing:
                        bag.error(
                            "E302_BAD_RESET_SIGNAL",
                            fn.cell_locs.get("props", fn.loc),
                            f"信号 '{rst_sig}' 用作 resetsignal 但缺少极性 (activehigh/activelow) 或复位属性 (async/sync/field_reset)。",
                            raw_value=rst_sig,
                            related_loc=resolved_sig.loc,
                            hint="次级复位信号请在 SIGNAL 行填写 activehigh/activelow 与 async/sync（同层已有 @reset 时无需再写 field_reset）。",
                        )

            # enum check
            if fn.enum_ref:
                if fn.enum_ref not in all_enums:
                    matches = difflib.get_close_matches(fn.enum_ref, list(all_enums.keys()), n=2, cutoff=0.4)
                    hint = f"是否指 {', '.join(matches)}？" if matches else "请先使用 ENUM 块定义或使用行内格式 0:IDLE; 1:RUN。"
                    bag.error(
                        "E303_ENUM_INVALID",
                        fn.cell_locs.get("enum", fn.loc),
                        f"字段 '{fn.name}' 引用的枚举 '{fn.enum_ref}' 未定义。",
                        raw_value=fn.enum_ref,
                        hint=hint,
                    )
                else:
                    en = all_enums[fn.enum_ref]
                    width = max(1, fn.msb - fn.lsb + 1)
                    for ei in en.items:
                        if ei.value.bit_length() > width:
                            max_hint = f"{(1 << width) - 1}" if width <= 64 else f"2^{width}-1"
                            bag.error(
                                "E303_ENUM_INVALID",
                                fn.cell_locs.get("enum", fn.loc),
                                f"枚举 '{en.name}' 的项 '{ei.name}' 值 ({ei.value}) 超出字段 '{fn.name}' ({width}-bit) 最大值 ({max_hint})。",
                                raw_value=fn.enum_ref,
                                related_loc=ei.loc,
                            )

    return cursor, concrete_cursor


def validate_block(block: BlockIR, cfg: AccessMapConfig, bag: DiagnosticBag) -> BlockIR:
    root_signals: dict[str, SignalNode] = {}
    initial_seen: dict[str, SourceLoc] = {}
    if block.reset_name:
        rst_sync = "async" if block.reset_style.startswith("async") else "sync"
        rst_active = "activelow" if block.reset_style.endswith("low") else "activehigh"
        root_signals[block.reset_name] = SignalNode(
            loc=block.loc,
            name=block.reset_name,
            props={"field_reset": True, "cpuif_reset": True, rst_sync: True, rst_active: True},
        )
        initial_seen[block.reset_name] = block.loc

    has_addr_item = any(
        isinstance(ch, (RegNode, MemNode, RegFileNode)) or (isinstance(ch, RsvdNode) and ch.mode != "gap")
        for ch in block.children
    )
    if not has_addr_item:
        bag.warn(
            "W004_EMPTY_SCOPE",
            block.loc,
            f"Block '{block.name}' 不包含任何寄存器、存储器或 REGFILE 定义。",
            hint="请在主体区域添加至少一个 REG / MEM / REGFILE。",
        )

    _validate_scope(
        block.children,
        block.regwidth,
        cfg,
        bag,
        block.parity,
        root_signals,
        {},
        {},
        {},
        initial_seen=initial_seen,
    )
    _collect_udps(block)
    return block
