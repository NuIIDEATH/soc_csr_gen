from __future__ import annotations

import difflib
import itertools
import re
from typing import Any

from systemrdl import RDLCompileError, RDLCompiler
from systemrdl.messages import MessageExceptionRaiser

from .config import AccessMapConfig
from .diagnostics import DiagnosticBag, SourceLoc
from .models import (
    BindNode,
    BlockIR,
    EnumItem,
    EnumNode,
    FieldNode,
    IntrGroupNode,
    MemNode,
    RegFileNode,
    RegNode,
    RsvdNode,
    ScopeItem,
    SignalNode,
)
from .syntax import parse_inline_enum, parse_reset

VALID_INTR_COMPONENTS = frozenset({"raw", "en", "mask", "stat", "force", "clr", "halten", "haltmask"})
DEFAULT_INTR_SUFFIX: dict[str, str] = {
    "raw": "_RAW",
    "en": "_EN",
    "mask": "_MASK",
    "stat": "_STAT",
    "force": "_FORCE",
    "clr": "_CLR",
    "halten": "_HALT_EN",
    "haltmask": "_HALT_MASK",
}

REG_PROP_WHITELIST = frozenset(
    {
        "regwidth",
        "accesswidth",
        "shared",
        "errextbus",
        "buffer_writes",
        "buffer_reads",
        "wbuffer_trigger",
        "rbuffer_trigger",
    }
)

_RAW_ONLY_INTR_PROPS = frozenset({"precedence", "sticky"})
_STORAGE_ONLY_PROPS = frozenset({"resetsignal", "paritycheck", "hwclr", "hwset", "we", "wel", "singlepulse"})
_INTR_MOD_PROPS = frozenset({"intr", "posedge intr", "negedge intr", "bothedge intr", "nonsticky intr"})


def _parse_reset_prop(raw: str) -> tuple[int | None, int | None]:
    try:
        return parse_reset(raw)
    except ValueError:
        # Evaluate constant expressions with SystemRDL's width and operator semantics.
        try:
            value = RDLCompiler(message_printer=MessageExceptionRaiser()).eval(raw)
        except (RDLCompileError, ValueError, ArithmeticError) as exc:
            raise ValueError(f"无法解析 reset 常量表达式 '{raw}'。{exc}") from exc
        if type(value) is not int or value < 0:
            raise ValueError(f"reset 常量表达式 '{raw}' 必须为非负整数。") from None
        return value, None


def _next_pow2(n: int) -> int:
    if n <= 1:
        return 1
    return 1 << (n - 1).bit_length()


def _strip_prefix(key: str, allowed_prefixes: tuple[str, ...]) -> str:
    for p in allowed_prefixes:
        if key.startswith(p):
            return key[len(p) :]
    return key


def _route_props(
    raw_props: dict[str, str | bool],
    raw_unset: set[str],
    reg: RegNode,
    field: FieldNode | None,
    *,
    raw_ops: list[tuple[str, str, str | bool | None]] | None = None,
    bag: DiagnosticBag | None = None,
    loc: SourceLoc | None = None,
) -> None:
    """Route properties with explicit prefixes (reg:/field:) or reg whitelist in exact source order."""
    ops: list[tuple[str, str, str | bool | None]]
    if raw_ops:
        ops = raw_ops
    else:
        ops = [("set", k, v) for k, v in raw_props.items()] + [("unset", k, None) for k in raw_unset]

    err_loc = loc or (field.cell_locs.get("props", field.loc) if field is not None else reg.cell_locs.get("props", reg.loc))

    for op, k, v in ops:
        if k.startswith(("mem:", "rf:")):
            if bag is not None:
                bag.error(
                    "E012_BAD_SYNTAX",
                    err_loc,
                    f"REG/Field 不支持跨作用域属性前缀 '{k}'。",
                    raw_value=k,
                )
            continue
        if k.startswith("reg:"):
            rk = k[4:]
            if field is not None or f"prop:{rk}" not in reg.cell_locs:
                reg.cell_locs[f"prop:{rk}"] = err_loc
            if op == "unset":
                reg.rdl_props.pop(rk, None)
                reg.unset_props.add(rk)
            else:
                assert v is not None
                reg.rdl_props[rk] = v
                reg.unset_props.discard(rk)
        elif k.startswith("field:"):
            fk = k[6:]
            if fk in ("regwidth", "accesswidth", "buffer_writes", "buffer_reads", "wbuffer_trigger", "rbuffer_trigger", "shared", "errextbus"):
                if bag is not None:
                    bag.error(
                        "E012_BAD_SYNTAX",
                        err_loc,
                        f"属性 '{fk}' 为寄存器级属性，不能使用 'field:' 前缀。",
                        raw_value=k,
                    )
                continue
            if field is None:
                if bag is not None:
                    bag.error(
                        "E012_BAD_SYNTAX",
                        err_loc,
                        f"当前行无字段，不能使用 'field:' 前缀属性 '{k}'。",
                        raw_value=k,
                    )
                continue
            if op == "unset":
                field.rdl_props.pop(fk, None)
                field.unset_props.add(fk)
            else:
                assert v is not None
                field.rdl_props[fk] = v
                field.unset_props.discard(fk)
        elif k in REG_PROP_WHITELIST:
            if field is not None or f"prop:{k}" not in reg.cell_locs:
                reg.cell_locs[f"prop:{k}"] = err_loc
            if op == "unset":
                reg.rdl_props.pop(k, None)
                reg.unset_props.add(k)
            else:
                assert v is not None
                reg.rdl_props[k] = v
                reg.unset_props.discard(k)
        else:
            if field is not None:
                if op == "unset":
                    field.rdl_props.pop(k, None)
                    field.unset_props.add(k)
                else:
                    assert v is not None
                    field.rdl_props[k] = v
                    field.unset_props.discard(k)
            else:
                if op == "unset":
                    reg.rdl_props.pop(k, None)
                    reg.unset_props.add(k)
                else:
                    assert v is not None
                    reg.rdl_props[k] = v
                    reg.unset_props.discard(k)


def _expand_hwif_prefixes(scope_path: list[tuple[str, list[int]]]) -> list[str]:
    if not scope_path:
        return [""]
    prefixes = [""]
    for rf_name, dims in scope_path:
        next_prefixes: list[str] = []
        if dims:
            for p in prefixes:
                for idxs in itertools.product(*(range(d) for d in dims)):
                    idx_s = "".join(f"[{i}]" for i in idxs)
                    next_prefixes.append(f"{p}{rf_name}{idx_s}.")
        else:
            for p in prefixes:
                next_prefixes.append(f"{p}{rf_name}.")
        prefixes = next_prefixes
    return prefixes


def _expand_intr(
    ig: IntrGroupNode,
    default_regwidth: int,
    cfg: AccessMapConfig,
    bag: DiagnosticBag,
    stat_hints: list[str],
    scope_path: list[tuple[str, list[int]]] | None = None,
) -> tuple[list[RegNode], list[BindNode]]:
    comps = ig.components
    err = False
    if not comps:
        bag.error("E104_INTR_INVALID", ig.loc, f"INTR '{ig.name}' 组件列表不能为空。")
        return [], []
    if len(set(comps)) != len(comps):
        bag.error("E104_INTR_INVALID", ig.loc, f"INTR '{ig.name}' 存在重复组件: {comps}。")
        err = True
    bad = [c for c in comps if c not in VALID_INTR_COMPONENTS]
    if bad:
        bag.error(
            "E104_INTR_INVALID",
            ig.loc,
            f"INTR '{ig.name}' 包含非法组件: {', '.join(bad)}。",
            hint=f"合法组件: {', '.join(sorted(VALID_INTR_COMPONENTS))}。",
        )
        err = True
    if "raw" not in comps:
        bag.error("E104_INTR_INVALID", ig.loc, f"INTR '{ig.name}' 必须包含 'raw' 组件。")
        err = True
    if "en" in comps and "mask" in comps:
        bag.error("E104_INTR_INVALID", ig.loc, f"INTR '{ig.name}' 中 'en' 与 'mask' 互斥，不能同时使用。")
        err = True
    if "halten" in comps and "haltmask" in comps:
        bag.error("E104_INTR_INVALID", ig.loc, f"INTR '{ig.name}' 中 'halten' 与 'haltmask' 互斥，不能同时使用。")
        err = True

    active_events = [ev for ev in ig.events if not ev.is_reserved]
    if not active_events:
        bag.error("E104_INTR_INVALID", ig.loc, f"INTR '{ig.name}' 至少需要 1 个有效中断事件字段。")
        err = True

    if ig.suffix_list is not None:
        if len(ig.suffix_list) != len(comps):
            bag.error(
                "E104_INTR_INVALID",
                ig.cell_locs.get("prop:suffix", ig.cell_locs.get("props", ig.loc)),
                f"INTR '{ig.name}' 的 suffix 数量 ({len(ig.suffix_list)}) 与组件数量 ({len(comps)}) 不匹配。",
            )
            err = True
            suffixes = [DEFAULT_INTR_SUFFIX[c] for c in comps if c in DEFAULT_INTR_SUFFIX]
        else:
            suffixes = [s if s.startswith("_") else f"_{s}" for s in ig.suffix_list]
    else:
        suffixes = [DEFAULT_INTR_SUFFIX[c] for c in comps if c in DEFAULT_INTR_SUFFIX]

    has_clr = "clr" in comps
    has_force = "force" in comps

    # Validate events (1-bit + valid edge + NONSTICKY vs force/clr)
    for ev in active_events:
        if ev.msb != ev.lsb:
            bag.error(
                "E104_INTR_INVALID",
                ev.cell_locs.get("bits", ev.loc),
                f"INTR '{ig.name}' 事件 '{ev.name}' 必须是 1-bit，当前为 [{ev.msb}:{ev.lsb}]。",
                hint="将 Bits 改为单比特，例如 [0] 或 0。",
            )
        edge = ev.access.upper() or "POS"
        if edge not in cfg.intr_edge:
            matches = difflib.get_close_matches(edge, list(cfg.intr_edge.keys()), n=2, cutoff=0.4)
            hint = f"合法边沿: {', '.join(cfg.intr_edge.keys())}。" + (f" 是否指 {', '.join(matches)}？" if matches else "")
            bag.error(
                "E104_INTR_INVALID",
                ev.cell_locs.get("access", ev.loc),
                f"INTR '{ig.name}' 事件 '{ev.name}' 的边沿类型 '{edge}' 非法。",
                raw_value=ev.access,
                hint=hint,
            )
        elif not cfg.intr_edge[edge].sticky and (has_force or has_clr):
            bag.error(
                "E104_INTR_INVALID",
                ev.cell_locs.get("access", ev.loc),
                f"INTR '{ig.name}' 事件 '{ev.name}' 为 NONSTICKY，不能与 force/clr 组件同时使用。",
                raw_value=ev.access,
                hint="请移除 force/clr 组件，或将事件边沿改为 POS/NEG/BOTH/LEVEL。",
            )
            err = True

    if err:
        return [], []

    # Resolve prefixed and unprefixed operations in sheet order before stride calculation.
    group = RegNode(loc=ig.loc, name=ig.name)
    _route_props(
        ig.rdl_props,
        ig.unset_props,
        group,
        None,
        raw_ops=ig.raw_prop_ops,
        bag=bag,
        loc=ig.cell_locs.get("props", ig.loc),
    )

    def width_prop(key: str) -> int | None:
        value = group.rdl_props.get(key)
        if value is None:
            return None
        try:
            return int(str(value), 0)
        except ValueError:
            bag.error(
                "E012_BAD_SYNTAX",
                ig.cell_locs.get(f"prop:{key}", ig.cell_locs.get("props", ig.loc)),
                f"INTR '{ig.name}' 的 {key} 必须是整数。",
                raw_value=str(value),
            )
            return None

    def _valid_pow2_width(w: int | None) -> bool:
        return w is not None and w >= 8 and (w & (w - 1)) == 0

    explicit_rw = width_prop("regwidth")
    explicit_aw = width_prop("accesswidth")

    max_msb = max((ev.msb for ev in ig.events), default=0)
    inferred_wide = False
    if _valid_pow2_width(explicit_rw):
        assert explicit_rw is not None
        eff_reg_bits = explicit_rw
    elif max_msb >= default_regwidth:
        eff_reg_bits = max(64, _next_pow2(max_msb + 1))
        inferred_wide = True
    else:
        eff_reg_bits = default_regwidth
    eff_reg_bytes = eff_reg_bits // 8
    stride = ig.stride if ig.stride is not None else eff_reg_bytes

    if inferred_wide:
        bag.warn(
            "W101_WIDE_REG_INFERRED",
            ig.loc,
            f"INTR '{ig.name}' 事件最高位 ({max_msb}) 达到或超过默认 regwidth ({default_regwidth})，已自动推导 regwidth={eff_reg_bits}; accesswidth={default_regwidth}。",
            hint="如需跨拍原子读写，请按需配置宽寄存器同步策略。",
        )

    if ig.stride is not None and ig.stride < eff_reg_bytes:
        bag.error(
            "E202_STRIDE_TOO_SMALL",
            ig.cell_locs.get("prop:stride", ig.cell_locs.get("props", ig.loc)),
            f"INTR '{ig.name}' 自定义 stride (0x{ig.stride:X}) 小于单寄存器字节大小 (0x{eff_reg_bytes:X})。",
            hint=f"请将 stride 调整为 >= 0x{eff_reg_bytes:X}。",
        )
    eff_aw_bits = explicit_aw if _valid_pow2_width(explicit_aw) else default_regwidth
    eff_aw_bytes = max(1, min(eff_aw_bits, eff_reg_bits) // 8)
    if ig.stride is not None and ig.stride % eff_aw_bytes != 0:
        bag.error(
            "E204_OFFSET_UNALIGNED",
            ig.cell_locs.get("prop:stride", ig.cell_locs.get("props", ig.loc)),
            f"INTR '{ig.name}' 自定义 stride (0x{ig.stride:X}) 未按 accesswidth/8 ({eff_aw_bytes}B) 对齐。",
            raw_value=f"0x{ig.stride:X}",
        )

    raw_idx = comps.index("raw")
    raw_reg_name = f"{ig.name}{suffixes[raw_idx]}"
    has_stat = "stat" in comps

    regs: list[RegNode] = []
    binds: list[BindNode] = []

    for idx, comp in enumerate(comps):
        reg_name = f"{ig.name}{suffixes[idx]}"
        off = (ig.offset + idx * stride) if ig.offset is not None else None
        rel = ig.rel_offset if (idx == 0 and ig.offset is None) else None
        if ig.offset is None and idx > 0 and stride > eff_reg_bytes:
            rel = stride - eff_reg_bytes

        reg = RegNode(
            loc=ig.loc,
            cell_locs=dict(ig.cell_locs),
            name=reg_name,
            offset=off,
            rel_offset=rel,
            regwidth=explicit_rw if explicit_rw is not None else (eff_reg_bits if eff_reg_bits > default_regwidth else None),
            accesswidth=explicit_aw if explicit_aw is not None else (default_regwidth if eff_reg_bits > default_regwidth else None),
            rdl_props=dict(group.rdl_props),
            unset_props=set(group.unset_props),
            desc=f"{ig.desc} ({comp})" if ig.desc else f"{ig.name} {comp} register",
        )
        # Pop reg-level resetsignal / paritycheck (if written on fieldless INTR first row) to push down to storage fields
        group_rst_sig = reg.rdl_props.pop("resetsignal", None)
        group_parity = reg.rdl_props.pop("paritycheck", None)
        group_parity_unset = "paritycheck" in reg.unset_props
        reg.unset_props.discard("paritycheck")

        for ev in ig.events:
            if ev.is_reserved:
                # Keep reserved bits on raw reg so Pass 1 catches E102 bit overlap
                if comp == "raw":
                    reg.fields.append(ev.model_copy(deep=True))
                continue

            edge_key = ev.access.upper() or "POS"
            edge_spec = cfg.intr_edge.get(edge_key)
            intr_mod = edge_spec.intr_mod if edge_spec else "posedge intr"
            is_sticky = edge_spec.sticky if edge_spec else True

            props: dict[str, str | bool] = {}
            reset_val: int | None = 0
            if comp == "raw":
                raw_hw = "rw" if has_stat else "w"
                if not is_sticky:
                    props = {"sw": "r", "hw": "w"}
                    reset_val = None
                elif has_clr:
                    props = {"sw": "r", "hw": raw_hw, "precedence": "hw"}
                    reset_val = 0
                else:
                    props = {"sw": "rw", "hw": raw_hw, "onwrite": "woclr", "precedence": "hw"}
                    reset_val = 0
            elif comp == "en":
                props = {"sw": "rw", "hw": "r"}
                reset_val = ev.reset_val if ev.reset_val is not None else 0
                binds.append(BindNode(loc=ev.loc, expr=f"{raw_reg_name}.{ev.name}->enable = {reg_name}.{ev.name};"))
            elif comp == "mask":
                props = {"sw": "rw", "hw": "r"}
                reset_val = ev.reset_val if ev.reset_val is not None else 1
                binds.append(BindNode(loc=ev.loc, expr=f"{raw_reg_name}.{ev.name}->mask = {reg_name}.{ev.name};"))
            elif comp == "force":
                props = {"sw": "w", "hw": "r", "singlepulse": True}
                reset_val = 0
                binds.append(BindNode(loc=ev.loc, expr=f"{raw_reg_name}.{ev.name}->hwset = {reg_name}.{ev.name};"))
            elif comp == "clr":
                props = {"sw": "w", "hw": "r", "singlepulse": True}
                reset_val = 0
                binds.append(BindNode(loc=ev.loc, expr=f"{raw_reg_name}.{ev.name}->hwclr = {reg_name}.{ev.name};"))
            elif comp == "halten":
                props = {"sw": "rw", "hw": "r"}
                reset_val = ev.reset_val if ev.reset_val is not None else 0
                binds.append(
                    BindNode(loc=ev.loc, expr=f"{raw_reg_name}.{ev.name}->haltenable = {reg_name}.{ev.name};")
                )
            elif comp == "haltmask":
                props = {"sw": "rw", "hw": "r"}
                reset_val = ev.reset_val if ev.reset_val is not None else 1
                binds.append(
                    BindNode(loc=ev.loc, expr=f"{raw_reg_name}.{ev.name}->haltmask = {reg_name}.{ev.name};")
                )
            elif comp == "stat":
                props = {"sw": "r", "hw": "w"}
                reset_val = None

            # Filter event-level raw_props by component
            is_non_storage = (comp == "stat") or (comp == "raw" and not is_sticky)
            event_ops = []
            if isinstance(group_rst_sig, str) and group_rst_sig and not is_non_storage:
                event_ops.append(("set", "resetsignal", group_rst_sig))
            if not is_non_storage:
                if group_parity is not None:
                    event_ops.append(("set", "paritycheck", group_parity))
                elif group_parity_unset:
                    event_ops.append(("unset", "paritycheck", None))
            for op, pk, pv in ev.raw_prop_ops:
                bare = _strip_prefix(pk, ("field:", "reg:"))
                # Pulse generators require zero reset. Combinational views have no storage.
                if bare == "reset" and (is_non_storage or comp in ("force", "clr")):
                    continue
                if bare == "nonsticky":
                    if comp == "raw":
                        bag.error(
                            "E104_INTR_INVALID",
                            ev.cell_locs.get("props", ev.loc),
                            f"INTR '{ig.name}' 事件 '{ev.name}' 不能在 RDL_Props 中直接写 'nonsticky'。",
                            raw_value=pk,
                            hint="请将 F (Access) 列的边沿类型设为 NONSTICKY。",
                        )
                    continue
                if bare in _INTR_MOD_PROPS:
                    if comp == "raw":
                        bag.error(
                            "E104_INTR_INVALID",
                            ev.cell_locs.get("props", ev.loc),
                            f"INTR '{ig.name}' 事件 '{ev.name}' 不能在 RDL_Props 中直接写 '{bare}'。",
                            raw_value=pk,
                            hint="请将 F (Access) 列的边沿类型设为 POS/NEG/BOTH/LEVEL/NONSTICKY。",
                        )
                    continue
                if bare in _RAW_ONLY_INTR_PROPS and comp != "raw":
                    continue
                if op == "set" and bare in _STORAGE_ONLY_PROPS and is_non_storage:
                    continue
                event_ops.append((op, pk, pv))

            keep_ev_reset = bool(
                comp in ("en", "mask", "halten", "haltmask") and ev.reset_raw and ev.reset_val is not None
            )
            fn = FieldNode(
                loc=ev.loc,
                cell_locs=dict(ev.cell_locs),
                name=ev.name,
                msb=ev.msb,
                lsb=ev.lsb,
                access=ev.access,
                reset_raw=ev.reset_raw if keep_ev_reset else (None if reset_val is None else str(reset_val)),
                reset_val=reset_val,
                reset_lit_width=ev.reset_lit_width if keep_ev_reset else None,
                rdl_props=props,
                intr_mod=intr_mod if comp == "raw" else None,
                desc=ev.desc,
                origin="intr",
            )
            if is_non_storage:
                fn.unset_props.add("paritycheck")
            if event_ops:
                _route_props(
                    {}, set(), reg, fn, raw_ops=event_ops,
                    bag=bag,
                    loc=ev.cell_locs.get("props", ev.loc),
                )
            # Sync !reset / reset=... on INTR event fields (B4)
            if "reset" in fn.unset_props:
                fn.reset_val = None
                fn.reset_raw = None
                fn.reset_lit_width = None
                fn.rdl_props.pop("reset", None)
            elif "reset" in fn.rdl_props:
                rst_prop = fn.rdl_props.pop("reset")
                if isinstance(rst_prop, bool):
                    bag.error(
                        "E012_BAD_SYNTAX",
                        fn.cell_locs.get("props", fn.loc),
                        f"事件 '{fn.name}' 的 reset 属性必须是整数或 Verilog 字面量。",
                        raw_value=str(rst_prop),
                    )
                else:
                    try:
                        rv, rw = _parse_reset_prop(str(rst_prop))
                        fn.reset_val = rv
                        fn.reset_lit_width = rw
                        fn.reset_raw = str(rst_prop)
                        fn.cell_locs["reset"] = fn.cell_locs.get("props", fn.loc)
                    except ValueError as exc:
                        bag.error(
                            "E012_BAD_SYNTAX",
                            fn.cell_locs.get("props", fn.loc),
                            str(exc),
                            raw_value=str(rst_prop),
                        )
            reg.fields.append(fn)

        if comp == "stat":
            en_or_mask = "en" if "en" in comps else ("mask" if "mask" in comps else None)
            hwif_prefixes = _expand_hwif_prefixes(scope_path or [])
            for pfx in hwif_prefixes:
                for ev in active_events:
                    edge_key = ev.access.upper() or "POS"
                    edge_spec = cfg.intr_edge.get(edge_key)
                    ev_sticky = edge_spec.sticky if edge_spec else True
                    raw_expr = (
                        f"hwif_out.{pfx}{raw_reg_name}.{ev.name}.value"
                        if ev_sticky
                        else f"hwif_in.{pfx}{raw_reg_name}.{ev.name}.next"
                    )
                    if en_or_mask == "en":
                        em_name = f"{ig.name}{suffixes[comps.index('en')]}"
                        stat_hints.append(
                            f"assign hwif_in.{pfx}{reg_name}.{ev.name}.next = {raw_expr} & hwif_out.{pfx}{em_name}.{ev.name}.value;"
                        )
                    elif en_or_mask == "mask":
                        em_name = f"{ig.name}{suffixes[comps.index('mask')]}"
                        stat_hints.append(
                            f"assign hwif_in.{pfx}{reg_name}.{ev.name}.next = {raw_expr} & ~hwif_out.{pfx}{em_name}.{ev.name}.value;"
                        )
                    else:
                        stat_hints.append(
                            f"assign hwif_in.{pfx}{reg_name}.{ev.name}.next = {raw_expr};"
                        )

        regs.append(reg)

    return regs, binds


def _collect_local_symbols(items: list[ScopeItem]) -> set[str]:
    names: set[str] = set()
    for it in items:
        if isinstance(it, IntrGroupNode):
            names.add(it.name)
            if it.suffix_list and len(it.suffix_list) == len(it.components):
                sufs = [s if s.startswith("_") else f"_{s}" for s in it.suffix_list]
            else:
                sufs = [DEFAULT_INTR_SUFFIX[c] for c in it.components if c in DEFAULT_INTR_SUFFIX]
            for suf in sufs:
                names.add(f"{it.name}{suf}")
        elif isinstance(it, (SignalNode, RegNode, RegFileNode, MemNode)):
            names.add(it.name)
    return names


def _lift_resetsignals(reg: RegNode, route_dynamic_bind: Any) -> None:
    for fn in reg.fields:
        if fn.is_reserved:
            continue
        rst_sig = fn.rdl_props.get("resetsignal")
        if isinstance(rst_sig, str) and rst_sig:
            fn.rdl_props.pop("resetsignal", None)
            fn.lifted_resetsignal = rst_sig
            route_dynamic_bind(
                rst_sig,
                f"{reg.name}.{fn.name}->resetsignal",
                rst_sig,
                fn.cell_locs.get("props", fn.loc),
            )


def _expand_scope(
    items: list[ScopeItem],
    default_regwidth: int,
    cfg: AccessMapConfig,
    bag: DiagnosticBag,
    stat_hints: list[str],
    *,
    is_root: bool = True,
    parent_symbols: set[str] | None = None,
    scope_path: list[tuple[str, list[int]]] | None = None,
) -> tuple[list[ScopeItem], list[tuple[str, str, str, SourceLoc]]]:
    """Expand a scope and return (expanded_items, lifted_binds[(target_base, rel_lhs, rhs, loc)])."""
    out: list[ScopeItem] = []
    trailing_binds: list[BindNode] = []
    lifted_to_parent: list[tuple[str, str, str, SourceLoc]] = []

    local_syms = _collect_local_symbols(items)
    all_parent_syms = set(parent_symbols or set())

    def route_dynamic_bind(target_sym: str, lhs: str, rhs: str, loc: SourceLoc) -> None:
        base_sym = re.sub(r"\[.*$", "", target_sym.split(".", 1)[0]).strip()
        if base_sym in local_syms or is_root:
            trailing_binds.append(BindNode(loc=loc, expr=f"{lhs} = {rhs};"))
        elif base_sym in all_parent_syms:
            lifted_to_parent.append((base_sym, lhs, rhs, loc))
        else:
            trailing_binds.append(BindNode(loc=loc, expr=f"{lhs} = {rhs};"))

    for item in items:
        if isinstance(item, RegFileNode):
            # Strip rf:/reg: prefixes on RegFileNode
            if item.rdl_props:
                item.rdl_props = {_strip_prefix(k, ("rf:", "reg:")): v for k, v in item.rdl_props.items()}
            sub_items, sub_lifted = _expand_scope(
                item.children,
                default_regwidth,
                cfg,
                bag,
                stat_hints,
                is_root=False,
                parent_symbols=all_parent_syms | local_syms,
                scope_path=[*(scope_path or []), (item.name, list(item.array_dims))],
            )
            item.children = sub_items
            for target_base, sub_lhs, sub_rhs, sub_loc in sub_lifted:
                route_dynamic_bind(target_base, f"{item.name}.{sub_lhs}", sub_rhs, sub_loc)
            out.append(item)

        elif isinstance(item, MemNode):
            if item.rdl_props:
                item.rdl_props = {_strip_prefix(k, ("mem:", "reg:")): v for k, v in item.rdl_props.items()}
                # M04: apply explicit mementries / memwidth from RDL_Props before layout
                if "mementries" in item.rdl_props:
                    me_raw = item.rdl_props.pop("mementries")
                    if isinstance(me_raw, bool):
                        bag.error(
                            "E012_BAD_SYNTAX",
                            item.cell_locs.get("props", item.loc),
                            f"MEM '{item.name}' 的 mementries 必须是正整数。",
                            raw_value=str(me_raw),
                        )
                    else:
                        try:
                            me_val = int(str(me_raw), 0)
                            if me_val <= 0:
                                raise ValueError("must be > 0")
                            item.entries = me_val
                        except ValueError:
                            bag.error(
                                "E012_BAD_SYNTAX",
                                item.cell_locs.get("props", item.loc),
                                f"MEM '{item.name}' 的 mementries '{me_raw}' 必须是静态正整数。",
                                raw_value=str(me_raw),
                            )
                if "memwidth" in item.rdl_props:
                    mw_raw = item.rdl_props.pop("memwidth")
                    if isinstance(mw_raw, bool):
                        bag.error(
                            "E012_BAD_SYNTAX",
                            item.cell_locs.get("props", item.loc),
                            f"MEM '{item.name}' 的 memwidth 必须是正整数。",
                            raw_value=str(mw_raw),
                        )
                    else:
                        try:
                            mw_val = int(str(mw_raw), 0)
                            if mw_val <= 0:
                                raise ValueError("must be > 0")
                            item.memwidth = mw_val
                        except ValueError:
                            bag.error(
                                "E012_BAD_SYNTAX",
                                item.cell_locs.get("props", item.loc),
                                f"MEM '{item.name}' 的 memwidth '{mw_raw}' 必须是静态正整数。",
                                raw_value=str(mw_raw),
                            )
            out.append(item)

        elif isinstance(item, IntrGroupNode):
            regs, binds = _expand_intr(
                item,
                default_regwidth,
                cfg,
                bag,
                stat_hints,
                scope_path=scope_path,
            )
            for expanded_reg in regs:
                _lift_resetsignals(expanded_reg, route_dynamic_bind)
            out.extend(regs)
            trailing_binds.extend(binds)

        elif isinstance(item, RsvdNode):
            word_bytes = default_regwidth // 8
            if item.mode in ("razwi", "blackbox"):
                if item.size_bytes <= 0 or item.size_bytes % word_bytes != 0:
                    bag.error(
                        "E205_RSVD_SIZE_INVALID",
                        item.cell_locs.get("bits", item.loc),
                        f"RSVD({item.mode}) '{item.name}' 大小 ({item.size_bytes}B) 不能整除 regwidth/8 ({word_bytes}B)。",
                        hint=f"请将大小调整为 {word_bytes} 字节的整数倍。",
                    )
                    out.append(item)
                elif item.mode == "razwi":
                    n_words = item.size_bytes // word_bytes
                    reg = RegNode(
                        loc=item.loc,
                        cell_locs=dict(item.cell_locs),
                        name=item.name,
                        offset=item.offset,
                        rel_offset=item.rel_offset,
                        array_dims=[n_words] if n_words > 1 else [],
                        stride=word_bytes if n_words > 1 else None,
                        desc=item.desc or "RAZ/WI reserved space",
                        fields=[
                            FieldNode(
                                loc=item.loc,
                                name="rsvd_razwi",
                                msb=default_regwidth - 1,
                                lsb=0,
                                access="RAZWI",
                                reset_raw="0",
                                reset_val=0,
                                origin="razwi",
                                rdl_props={"sw": "rw", "hw": "na", "onwrite": "wclr"},
                            )
                        ],
                    )
                    out.append(reg)
                else:  # blackbox
                    n_words = item.size_bytes // word_bytes
                    mem = MemNode(
                        loc=item.loc,
                        cell_locs=dict(item.cell_locs),
                        name=item.name,
                        entries=n_words,
                        memwidth=default_regwidth,
                        sw_access="rw",
                        offset=item.offset,
                        rel_offset=item.rel_offset,
                        desc=item.desc or "Blackbox reserved space",
                    )
                    out.append(mem)
            else:
                out.append(item)

        elif isinstance(item, RegNode):
            # Route reg-level raw_props first
            if item.raw_props or item.raw_unset or item.raw_prop_ops:
                _route_props(
                    item.raw_props,
                    item.raw_unset,
                    item,
                    None,
                    raw_ops=item.raw_prop_ops or None,
                    bag=bag,
                    loc=item.cell_locs.get("props", item.loc),
                )
            # If fieldless first row had `resetsignal` or `paritycheck`, push down to fields
            reg_rst_sig = item.rdl_props.pop("resetsignal", None)
            if isinstance(reg_rst_sig, str) and reg_rst_sig:
                for fn in item.fields:
                    if fn.is_reserved or "resetsignal" in fn.raw_props or "resetsignal" in fn.raw_unset:
                        continue
                    acc_spec_rst = cfg.field_access.get(fn.access.upper())
                    if acc_spec_rst is not None and acc_spec_rst.reset_policy == "forbidden":
                        continue
                    fn.rdl_props.setdefault("resetsignal", reg_rst_sig)
            reg_parity = item.rdl_props.pop("paritycheck", None)
            reg_parity_unset = "paritycheck" in item.unset_props
            item.unset_props.discard("paritycheck")
            if reg_parity is not None or reg_parity_unset:
                for fn in item.fields:
                    if fn.is_reserved:
                        continue
                    has_explicit = any(
                        _strip_prefix(pk, ("field:", "reg:")) == "paritycheck" for _, pk, _ in fn.raw_prop_ops
                    ) or "paritycheck" in fn.raw_props or "paritycheck" in fn.raw_unset
                    if has_explicit:
                        continue
                    if reg_parity is not None:
                        if reg_parity is True:
                            acc_spec_p = cfg.field_access.get(fn.access.upper())
                            if acc_spec_p is not None and acc_spec_p.reset_policy == "forbidden":
                                continue
                        fn.rdl_props.setdefault("paritycheck", reg_parity)
                    elif reg_parity_unset:
                        fn.unset_props.add("paritycheck")

            # Apply Shadow props (keep buffer_writes/buffer_reads on reg; lift triggers to BindNode)
            if item.shadow is not None:
                if item.shadow.write_buf and "buffer_writes" not in item.unset_props:
                    item.rdl_props.setdefault("buffer_writes", True)
                if item.shadow.read_buf and "buffer_reads" not in item.unset_props:
                    item.rdl_props.setdefault("buffer_reads", True)

            # Merge field properties BEFORE expanding inline enums so !encode / encode= overrides don't emit dead enums (B9)
            new_enums: list[EnumNode] = []
            for fn in item.fields:
                if fn.is_reserved:
                    continue

                # Apply access_map props (lowest priority)
                acc_spec = cfg.field_access.get(fn.access.upper())
                if acc_spec is not None:
                    merged: dict[str, str | bool] = {}
                    for pk, pv in acc_spec.props.items():
                        merged[pk] = pv if isinstance(pv, bool) else str(pv)
                    fn.rdl_props = {**merged, **fn.rdl_props}

                # Apply raw_props / raw_unset from RDL_Props (highest priority, in source order)
                if fn.raw_props or fn.raw_unset or fn.raw_prop_ops:
                    _route_props(
                        fn.raw_props,
                        fn.raw_unset,
                        item,
                        fn,
                        raw_ops=fn.raw_prop_ops or None,
                        bag=bag,
                        loc=fn.cell_locs.get("props", fn.loc),
                    )

                # Normalize standalone interrupt modifiers written in RDL_Props -> fn.intr_mod
                for intr_k in list(fn.rdl_props):
                    if intr_k in _INTR_MOD_PROPS:
                        intr_v = fn.rdl_props.pop(intr_k)
                        if intr_v is True:
                            fn.intr_mod = intr_k

                # H06 & M06: sync reset, encode, paritycheck overrides/unsets
                if "reset" in fn.unset_props:
                    fn.reset_val = None
                    fn.reset_raw = None
                    fn.reset_lit_width = None
                    fn.rdl_props.pop("reset", None)
                elif "reset" in fn.rdl_props:
                    rst_prop = fn.rdl_props.pop("reset")
                    if isinstance(rst_prop, bool):
                        bag.error(
                            "E012_BAD_SYNTAX",
                            fn.cell_locs.get("props", fn.loc),
                            f"字段 '{fn.name}' 的 reset 属性必须是整数或 Verilog 字面量。",
                            raw_value=str(rst_prop),
                        )
                    else:
                        try:
                            rv, rw = _parse_reset_prop(str(rst_prop))
                            fn.reset_val = rv
                            fn.reset_lit_width = rw
                            fn.reset_raw = str(rst_prop)
                            fn.cell_locs["reset"] = fn.cell_locs.get("props", fn.loc)
                        except ValueError as exc:
                            bag.error(
                                "E012_BAD_SYNTAX",
                                fn.cell_locs.get("props", fn.loc),
                                str(exc),
                                raw_value=str(rst_prop),
                            )

                if "encode" in fn.unset_props:
                    fn.enum_ref = None
                    fn.rdl_props.pop("encode", None)
                elif "encode" in fn.rdl_props:
                    enc_prop = fn.rdl_props.pop("encode")
                    fn.enum_ref = str(enc_prop).strip()
                    fn.cell_locs["enum"] = fn.cell_locs.get("props", fn.loc)

                # Expand inline enum only if it survived RDL_Props overrides
                if fn.enum_ref and ":" in fn.enum_ref:
                    enum_name = f"{item.name}_{fn.name}_e"
                    try:
                        parsed_items = parse_inline_enum(fn.enum_ref)
                        en = EnumNode(
                            loc=fn.cell_locs.get("enum", fn.loc),
                            name=enum_name,
                            items=[
                                EnumItem(
                                    loc=fn.cell_locs.get("enum", fn.loc),
                                    name=ename,
                                    value=eval_,
                                    desc=edesc,
                                )
                                for eval_, ename, edesc in parsed_items
                            ],
                        )
                        new_enums.append(en)
                        fn.enum_ref = enum_name
                    except ValueError as exc:
                        bag.error(
                            "E012_BAD_SYNTAX",
                            fn.cell_locs.get("enum", fn.loc),
                            str(exc),
                            raw_value=fn.enum_ref,
                        )
                        fn.enum_ref = None

            # 1.6: Auto-enable buffer_writes/buffer_reads if trigger explicitly set without disabling buffer
            wbuf_explicit_off = (item.rdl_props.get("buffer_writes") is False) or ("buffer_writes" in item.unset_props)
            rbuf_explicit_off = (item.rdl_props.get("buffer_reads") is False) or ("buffer_reads" in item.unset_props)
            if "wbuffer_trigger" in item.rdl_props:
                if wbuf_explicit_off:
                    bag.warn(
                        "W108_SHADOW_TRIGGER_IGNORED",
                        item.cell_locs.get("prop:wbuffer_trigger", item.cell_locs.get("props", item.loc)),
                        f"寄存器 '{item.name}' 显式关闭了 buffer_writes，wbuffer_trigger 将被忽略。",
                        raw_value=str(item.rdl_props["wbuffer_trigger"]),
                    )
                else:
                    item.rdl_props.setdefault("buffer_writes", True)
            if "rbuffer_trigger" in item.rdl_props:
                if rbuf_explicit_off:
                    bag.warn(
                        "W108_SHADOW_TRIGGER_IGNORED",
                        item.cell_locs.get("prop:rbuffer_trigger", item.cell_locs.get("props", item.loc)),
                        f"寄存器 '{item.name}' 显式关闭了 buffer_reads，rbuffer_trigger 将被忽略。",
                        raw_value=str(item.rdl_props["rbuffer_trigger"]),
                    )
                else:
                    item.rdl_props.setdefault("buffer_reads", True)

            # Apply reg-level unset
            for k in list(item.unset_props):
                item.rdl_props.pop(k, None)

            # M07: if buffer_writes/buffer_reads or triggers were unset/disabled, clear shadow triggers
            wbuf_active = item.rdl_props.get("buffer_writes") is True
            rbuf_active = item.rdl_props.get("buffer_reads") is True
            if not wbuf_active:
                item.rdl_props.pop("wbuffer_trigger", None)
                if item.shadow is not None:
                    item.shadow.write_buf = False
                    item.shadow.write_trigger = None
            if not rbuf_active:
                item.rdl_props.pop("rbuffer_trigger", None)
                if item.shadow is not None:
                    item.shadow.read_buf = False
                    item.shadow.read_trigger = None
            if "wbuffer_trigger" in item.unset_props and item.shadow is not None:
                item.shadow.write_trigger = None
            if "rbuffer_trigger" in item.unset_props and item.shadow is not None:
                item.shadow.read_trigger = None

            # Lift wbuffer_trigger / rbuffer_trigger (from Shadow or RDL_Props) to BindNode
            w_trig = item.rdl_props.pop("wbuffer_trigger", None)
            w_trig_loc = item.cell_locs.get("prop:wbuffer_trigger", item.cell_locs.get("shadow", item.loc))
            if w_trig is None and wbuf_active and item.shadow is not None and "wbuffer_trigger" not in item.unset_props:
                w_trig = item.shadow.write_trigger
                w_trig_loc = item.cell_locs.get("shadow", item.loc)
            if isinstance(w_trig, str) and w_trig:
                item.lifted_wbuffer_trigger = w_trig
                route_dynamic_bind(
                    w_trig,
                    f"{item.name}->wbuffer_trigger",
                    w_trig,
                    w_trig_loc,
                )

            r_trig = item.rdl_props.pop("rbuffer_trigger", None)
            r_trig_loc = item.cell_locs.get("prop:rbuffer_trigger", item.cell_locs.get("shadow", item.loc))
            if r_trig is None and rbuf_active and item.shadow is not None and "rbuffer_trigger" not in item.unset_props:
                r_trig = item.shadow.read_trigger
                r_trig_loc = item.cell_locs.get("shadow", item.loc)
            if isinstance(r_trig, str) and r_trig:
                item.lifted_rbuffer_trigger = r_trig
                route_dynamic_bind(
                    r_trig,
                    f"{item.name}->rbuffer_trigger",
                    r_trig,
                    r_trig_loc,
                )

            # Lift field resetsignal to BindNode
            _lift_resetsignals(item, route_dynamic_bind)

            # Promote regwidth/accesswidth from rdl_props if present
            if "regwidth" in item.rdl_props:
                rw_raw = item.rdl_props["regwidth"]
                rw_loc = item.cell_locs.get("prop:regwidth", item.cell_locs.get("props", item.loc))
                if isinstance(rw_raw, bool):
                    bag.error(
                        "E012_BAD_SYNTAX",
                        rw_loc,
                        f"寄存器 '{item.name}' 的 regwidth 必须是整数。",
                        raw_value=str(rw_raw),
                    )
                else:
                    try:
                        item.regwidth = int(str(rw_raw), 0)
                    except ValueError:
                        bag.error(
                            "E012_BAD_SYNTAX",
                            rw_loc,
                            f"寄存器 '{item.name}' 的 regwidth '{rw_raw}' 不是合法整数。",
                            raw_value=str(rw_raw),
                        )
            if "accesswidth" in item.rdl_props:
                aw_raw = item.rdl_props["accesswidth"]
                aw_loc = item.cell_locs.get("prop:accesswidth", item.cell_locs.get("props", item.loc))
                if isinstance(aw_raw, bool):
                    bag.error(
                        "E012_BAD_SYNTAX",
                        aw_loc,
                        f"寄存器 '{item.name}' 的 accesswidth 必须是整数。",
                        raw_value=str(aw_raw),
                    )
                else:
                    try:
                        item.accesswidth = int(str(aw_raw), 0)
                    except ValueError:
                        bag.error(
                            "E012_BAD_SYNTAX",
                            aw_loc,
                            f"寄存器 '{item.name}' 的 accesswidth '{aw_raw}' 不是合法整数。",
                            raw_value=str(aw_raw),
                        )

            out.extend(new_enums)
            out.append(item)

        elif isinstance(item, BindNode):
            trailing_binds.append(item)
        else:
            out.append(item)

    out.extend(trailing_binds)
    return out, lifted_to_parent


def expand_block(block: BlockIR, cfg: AccessMapConfig, bag: DiagnosticBag) -> BlockIR:
    root_syms = _collect_local_symbols(block.children)
    if block.reset_name:
        root_syms.add(block.reset_name)
    expanded, leftover = _expand_scope(
        block.children,
        block.regwidth,
        cfg,
        bag,
        block.stat_assign_hints,
        is_root=True,
        parent_symbols=root_syms,
        scope_path=[],
    )
    for _, lhs, rhs, loc in leftover:
        expanded.append(BindNode(loc=loc, expr=f"{lhs} = {rhs};"))
    block.children = expanded
    return block
