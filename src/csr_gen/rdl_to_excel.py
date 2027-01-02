"""Reverse-convert SystemRDL 2.0 (.rdl) into styled csr_gen Block or Map Excel (.xlsx)."""

from __future__ import annotations

import os
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

from systemrdl import RDLCompileError
from systemrdl.component import Addrmap
from systemrdl.node import (
    AddressableNode,
    AddrmapNode,
    FieldNode,
    MemNode,
    Node,
    RegfileNode,
    RegNode,
    SignalNode,
)
from systemrdl.rdltypes import InterruptType, PropertyReference, UserEnum

from .block_parser import VALID_CPUIFS
from .config import AccessMapConfig, load_access_map
from .diagnostics import DiagnosticBag, SourceLoc, SourceMap
from .loader import load_workbook_checked
from .runner import make_compiler
from .syntax import is_valid_module_ident
from .template_gen import generate_block_template, generate_map_template, save_workbook_atomic

# Field properties that define Access policy matching (compared against access_map.yaml)
_ACCESS_MATCH_KEYS = (
    "sw",
    "hw",
    "onwrite",
    "onread",
    "we",
    "wel",
    "hwset",
    "hwclr",
    "singlepulse",
    "counter",
    "incrwidth",
    "decrwidth",
    "precedence",
)

# Extra field properties preserved verbatim into Col J (RDL_Props)
_EXTRA_FIELD_PROPS = (
    "swmod",
    "swacc",
    "rd_swacc",
    "wr_swacc",
    "saturate",
    "intwidth",
    "fracwidth",
    "is_signed",
    "donttest",
    "dontcompare",
    "sticky",
    "stickybit",
    "swwe",
    "swwel",
)

# Dynamic reference properties that map to BIND rows
_BIND_FIELD_PROPS = (
    "hwclr",
    "hwset",
    "we",
    "wel",
    "swwe",
    "swwel",
    "enable",
    "mask",
    "haltenable",
    "haltmask",
    "next",
)


def _prop_str(val: Any) -> str | bool:
    if isinstance(val, bool):
        return val
    if hasattr(val, "name"):
        return str(val.name)
    return str(val)


def _format_ref_path(ref: Any, root_prefix: str) -> str:
    if isinstance(ref, PropertyReference):
        base = _format_ref_path(ref.node, root_prefix)
        return f"{base}->{ref.name}"
    if isinstance(ref, Node):
        path = ref.get_path()
        if root_prefix and path.startswith(root_prefix + "."):
            return path[len(root_prefix) + 1 :]
        return path
    return str(ref)


def _format_inst_decl(node: AddressableNode) -> str:
    name = node.inst_name
    if node.is_array and node.array_dimensions:
        dims = "".join(f"[{d}]" for d in node.array_dimensions)
        if node.array_stride is not None and node.array_stride != node.size:
            return f"{name}{dims}+=0x{node.array_stride:X}"
        return f"{name}{dims}"
    return name


def _extract_field_access_props(field: FieldNode) -> dict[str, str | bool]:
    out: dict[str, str | bool] = {}
    for key in _ACCESS_MATCH_KEYS:
        val = field.get_property(key, default=None)
        if val is None or isinstance(val, (Node, PropertyReference)):
            continue
        if isinstance(val, bool) and not val:
            continue
        if key == "precedence" and str(_prop_str(val)) == "sw":
            # 'sw' is SystemRDL default precedence; omit unless explicitly relevant
            continue
        out[key] = _prop_str(val)
    return out


def _match_field_access(
    field: FieldNode,
    cfg: AccessMapConfig,
    *,
    is_external: bool,
) -> tuple[str, list[str]]:
    """Match a SystemRDL FieldNode to the best access_map.yaml key and return (access_name, extra_rdl_props)."""
    actual = _extract_field_access_props(field)
    reset_val = field.get_property("reset", default=None)
    has_int_reset = isinstance(reset_val, int)

    def _policy_ok(policy: str) -> bool:
        if is_external and policy == "required":
            return True
        if policy == "required":
            return has_int_reset
        if policy == "forbidden":
            return not has_int_reset
        if policy == "zero_only":
            return (not has_int_reset) or reset_val == 0
        return True  # optional

    # Pass 1: exact match on all access properties (prefer most specific spec)
    best_exact: tuple[int, str] | None = None
    for name, spec in cfg.field_access.items():
        if not _policy_ok(spec.reset_policy):
            continue
        spec_props = {k: (v if isinstance(v, bool) else str(v)) for k, v in spec.props.items()}
        # Compare ignoring default precedence='hw' vs absent only when exact
        if spec_props == actual:
            score = len(spec_props)
            if best_exact is None or score > best_exact[0]:
                best_exact = (score, name)
    if best_exact is not None:
        return best_exact[1], []

    # Pass 2: match sw + hw base policy and emit delta in RDL_Props
    sw_val = str(actual.get("sw", "rw"))
    hw_val = str(actual.get("hw", "r"))
    base_candidates = []
    for name, spec in cfg.field_access.items():
        if not _policy_ok(spec.reset_policy):
            continue
        sp = spec.props
        if str(sp.get("sw", "")) == sw_val and str(sp.get("hw", "")) == hw_val and len(sp) <= 3:
            # Prefer specs whose extra props are a subset of actual
            if all(actual.get(k) == (v if isinstance(v, bool) else str(v)) for k, v in sp.items()):
                base_candidates.append((len(sp), name, sp))
    if base_candidates:
        base_candidates.sort(key=lambda x: -x[0])
        _, chosen, chosen_props = base_candidates[0]
    else:
        # Fallback to basic RW / RO / WO / RO_WE that satisfies reset policy
        if sw_val == "r":
            chosen = "RO_WE" if (has_int_reset and "RO_WE" in cfg.field_access) else "RO"
        elif sw_val == "w":
            chosen = "WO"
        else:
            chosen = "RW"
        chosen_props = cfg.field_access[chosen].props

    extras: list[str] = []
    norm_chosen = {k: (v if isinstance(v, bool) else str(v)) for k, v in chosen_props.items()}
    for k, v in actual.items():
        if norm_chosen.get(k) == v:
            continue
        if v is True:
            extras.append(k)
        else:
            extras.append(f"{k}={v}")
    for k in norm_chosen:
        if k not in actual and k not in ("sw", "hw"):
            extras.append(f"!{k}")
    return chosen, extras


def _collect_block_stats(top: AddrmapNode) -> tuple[int, SignalNode | None, bool]:
    """Infer default regwidth, default reset signal, and global paritycheck flag."""
    widths: Counter[int] = Counter()
    storage_parity: list[bool] = []
    for node in top.descendants():
        if isinstance(node, RegNode):
            rw = node.get_property("regwidth", default=32)
            if isinstance(rw, int) and rw in (32, 64):
                widths[rw] += 1
        elif isinstance(node, FieldNode):
            parent_reg = node.parent
            if isinstance(parent_reg, RegNode) and parent_reg.external:
                continue
            if node.implements_storage:
                storage_parity.append(bool(node.get_property("paritycheck", default=False)))

    default_rw = widths.most_common(1)[0][0] if widths else 32
    rst_signals: list[SignalNode] = []
    for ch in top.children():
        if isinstance(ch, SignalNode) and (
            ch.get_property("field_reset", default=False) or ch.get_property("cpuif_reset", default=False)
        ):
            rst_signals.append(ch)
    default_rst: SignalNode | None = None
    if len(rst_signals) == 1:
        default_rst = rst_signals[0]
    global_parity = bool(storage_parity) and all(storage_parity)
    return default_rw, default_rst, global_parity


def _infer_reset_style(sig: SignalNode) -> str:
    timing = "sync" if sig.get_property("sync", default=False) else "async"
    pol = "high" if sig.get_property("activehigh", default=False) else "low"
    return f"{timing}_{pol}"


def _format_signal_props(sig: SignalNode) -> str:
    props: list[str] = []
    for flag in ("activehigh", "activelow", "async", "sync", "field_reset", "cpuif_reset"):
        if sig.get_property(flag, default=False):
            props.append(flag)
    return "; ".join(props)


def _is_map_like(top: AddrmapNode) -> bool:
    children = [ch for ch in top.children() if isinstance(ch, AddressableNode)]
    if not children:
        return False
    has_submap = any(isinstance(ch, AddrmapNode) for ch in children)
    has_block_item = any(isinstance(ch, (RegNode, RegfileNode)) for ch in children)
    return has_submap and not has_block_item


def _extract_addrmap_endian(
    node: AddrmapNode,
    bag: DiagnosticBag,
    src_loc: SourceLoc,
) -> tuple[str | None, bool]:
    is_big = bool(node.get_property("bigendian"))
    is_little = bool(node.get_property("littleendian"))
    if is_big and is_little:
        bag.error(
            "E502_IMPORT_FAILED",
            src_loc,
            f"addrmap '{node.get_path()}' 同时声明 bigendian 与 littleendian，无法无损导出。",
        )
        return None, False
    if is_big:
        return "bigendian", True
    if is_little:
        return "littleendian", True
    return None, True


def _build_block_rows(
    top: AddrmapNode,
    cfg: AccessMapConfig,
    default_rw: int,
    default_rst: SignalNode | None,
    global_parity: bool,
    bag: DiagnosticBag,
    src_loc: SourceLoc,
    *,
    top_endian: str | None = None,
) -> list[list[str]]:
    rows: list[list[str]] = []
    binds: list[str] = []
    root_prefix = top.get_path()
    if top_endian:
        rows.append(["PROP", "", "", "", "", "", "", "", "", f"{top_endian};", ""])

    # Count enum usage so shared enums or enums with member descriptions become named ENUM blocks
    enum_uses: Counter[type[UserEnum]] = Counter()
    for node in top.descendants():
        if isinstance(node, FieldNode):
            enc = node.get_property("encode", default=None)
            if enc is not None:
                enum_uses[enc] += 1

    # Deduplicate distinct UserEnum classes that share the same __name__ across scopes
    enum_name_map: dict[type[UserEnum], str] = {}
    used_enum_names: set[str] = set()
    named_enum_types: list[type[UserEnum]] = []
    for enc, cnt in enum_uses.items():
        has_desc = any(getattr(m, "rdl_desc", None) for m in enc)
        if cnt > 1 or has_desc:
            base_n = enc.__name__
            cand_n = base_n
            idx_n = 1
            while cand_n in used_enum_names:
                cand_n = f"{base_n}_{idx_n}"
                idx_n += 1
            used_enum_names.add(cand_n)
            enum_name_map[enc] = cand_n
            named_enum_types.append(enc)

    # Emit shared / descriptive ENUM blocks at the top of the sheet
    for enc in named_enum_types:
        ename = enum_name_map[enc]
        members = list(enc)
        for idx, member in enumerate(members):
            desc = (getattr(member, "rdl_desc", None) or "").strip()
            val_str = "0" if member.value == 0 else f"0x{member.value:X}"
            if idx == 0:
                rows.append(["ENUM", "", ename, member.name, "", "", val_str, "", "", "", desc])
            else:
                rows.append(["", "", "", member.name, "", "", val_str, "", "", "", desc])

    def _walk(scope: Node, *, is_root: bool, in_external: bool) -> None:
        # 1. Signals first so Shadow/resetsignal references are declared before use
        for ch in scope.children():
            if isinstance(ch, SignalNode):
                if is_root and default_rst is not None and ch.get_path() == default_rst.get_path():
                    continue
                sig_props = _format_signal_props(ch)
                sig_desc = (ch.get_property("desc", default="") or "").strip()
                rows.append(["SIGNAL", "", ch.inst_name, "", "", "", "", "", "", sig_props, sig_desc])

        # 2. Addressable children in source/offset order
        for ch in scope.children():
            if isinstance(ch, RegNode):
                is_ext = ch.external or in_external
                kind = "EXT_REG" if ch.external else "REG"
                offset = f"0x{ch.raw_address_offset:04X}"
                reg_decl = _format_inst_decl(ch)
                reg_desc = (ch.get_property("desc", default="") or "").strip()

                def _format_scoped_ref(ref_obj: Any) -> str:
                    target_node = ref_obj.node if isinstance(ref_obj, PropertyReference) else ref_obj
                    if hasattr(target_node, "get_path"):
                        t_path = target_node.get_path()
                        ancestors: list[Node] = []
                        cur: Node | None = scope
                        while cur is not None and cur != top:
                            cp = cur.get_path()
                            if t_path.startswith(cp + "."):
                                rel = _format_ref_path(ref_obj, cp)
                                lead = rel.split(".", 1)[0].split("[", 1)[0].split("->", 1)[0]
                                shadowed = any(
                                    any(c.inst_name == lead for c in inter.children())
                                    for inter in ancestors
                                )
                                if not shadowed:
                                    return rel
                            ancestors.append(cur)
                            cur = cur.parent
                    return _format_ref_path(ref_obj, root_prefix)

                # Shadow column (prefer nearest ancestor scope path; skip unexpressible cross-array refs)
                def _fmt_shadow_trig(trig: Any, mode_ch: str, reg_inst_name: str = ch.inst_name) -> str:
                    if trig is None:
                        return mode_ch
                    trig_str = _format_scoped_ref(trig)
                    if "[]" in trig_str:
                        bag.warn(
                            "W006_ARRAY_BIND_SKIPPED",
                            src_loc,
                            f"数组跨作用域 Shadow 触发源 '{reg_inst_name}: {mode_ch}:{trig_str}' 无法用扁平路径表达，已降级为 '{mode_ch}'。",
                        )
                        return mode_ch
                    return f"{mode_ch}:{trig_str}"

                shadow_parts: list[str] = []
                if not is_ext:
                    if ch.get_property("buffer_writes", default=False):
                        wt = ch.get_property("wbuffer_trigger", default=None)
                        shadow_parts.append(_fmt_shadow_trig(wt, "W"))
                    if ch.get_property("buffer_reads", default=False):
                        rt = ch.get_property("rbuffer_trigger", default=None)
                        shadow_parts.append(_fmt_shadow_trig(rt, "R"))
                shadow_str = "; ".join(shadow_parts)

                # Register-level RDL_Props
                reg_props: list[str] = []
                rw = ch.get_property("regwidth", default=default_rw)
                aw = ch.get_property("accesswidth", default=default_rw)
                if rw != default_rw:
                    reg_props.append(f"regwidth={rw}")
                if aw != default_rw:
                    reg_props.append(f"accesswidth={aw}")
                if ch.get_property("shared", default=False):
                    reg_props.append("shared")
                reg_props_str = "; ".join(reg_props)

                fields = sorted(ch.fields(), key=lambda f: f.lsb)
                if not fields:
                    continue

                separate_reg_row = bool(reg_desc)
                if separate_reg_row:
                    rows.append([kind, offset, reg_decl, "", "", "", "", shadow_str, "", reg_props_str, reg_desc])

                for f_idx, fn in enumerate(fields):
                    bits = f"[{fn.msb}:{fn.lsb}]" if fn.msb != fn.lsb else f"[{fn.lsb}]"
                    acc_name, acc_extras = _match_field_access(fn, cfg, is_external=is_ext)

                    rst_prop = fn.get_property("reset", default=None)
                    if isinstance(rst_prop, int):
                        rst_str = "0" if rst_prop == 0 else f"0x{rst_prop:X}"
                    else:
                        rst_str = ""
                        if isinstance(rst_prop, (Node, PropertyReference)):
                            reg_path = _format_ref_path(ch, root_prefix)
                            rhs_path = _format_ref_path(rst_prop, root_prefix)
                            if "[]" in reg_path or "[]" in rhs_path:
                                bag.warn(
                                    "W006_ARRAY_BIND_SKIPPED",
                                    src_loc,
                                    f"数组内动态 reset 绑定 '{reg_path}.{fn.inst_name}->reset = {rhs_path}' 无法用扁平 BIND 表达，已跳过。",
                                )
                            else:
                                binds.append(f"{reg_path}.{fn.inst_name}->reset = {rhs_path};")

                    # Enum column
                    enc = fn.get_property("encode", default=None)
                    enum_str = ""
                    if enc is not None:
                        if enc in enum_name_map:
                            enum_str = enum_name_map[enc]
                        else:
                            enum_str = "; ".join(
                                f"{('0' if m.value == 0 else f'0x{m.value:X}')}:{m.name}" for m in enc
                            )

                    # Field RDL_Props
                    f_props: list[str] = list(acc_extras)
                    acc_spec = cfg.field_access.get(acc_name)
                    if not is_ext and not isinstance(rst_prop, int) and acc_spec is not None and acc_spec.reset_policy == "required":
                        f_props.append("!reset")
                        bag.warn(
                            "W007_NO_RESET_FIELD",
                            src_loc,
                            f"字段 '{ch.inst_name}.{fn.inst_name}' (Access={acc_name}) 在源 RDL 中无复位值，已补充 !reset；需补充复位值后才能通过 `lint`。",
                        )
                    if fn.get_property("intr", default=False):
                        props_present = set(fn.list_properties())
                        is_nonsticky = "stickybit" in props_present and fn.get_property("stickybit") is False
                        if is_nonsticky:
                            f_props.append("nonsticky intr")
                        else:
                            itype = fn.get_property("intr type") if "intr type" in props_present else None
                            intr_kw = {
                                InterruptType.posedge: "posedge intr",
                                InterruptType.negedge: "negedge intr",
                                InterruptType.bothedge: "bothedge intr",
                                InterruptType.level: "intr",
                            }.get(itype, "intr")
                            f_props.append(intr_kw)
                    rst_sig = fn.get_property("resetsignal", default=None)
                    if isinstance(rst_sig, SignalNode) and (
                        default_rst is None or rst_sig.get_path() != default_rst.get_path()
                    ):
                        rst_ref = _format_scoped_ref(rst_sig)
                        if "[]" in rst_ref:
                            bag.warn(
                                "W006_ARRAY_BIND_SKIPPED",
                                src_loc,
                                f"数组内跨作用域 resetsignal '{ch.inst_name}.{fn.inst_name}: {rst_ref}' 无法用扁平路径表达，已跳过。",
                            )
                        else:
                            f_props.append(f"resetsignal={rst_ref}")

                    # Parity handling
                    if not is_ext and fn.implements_storage:
                        f_par = bool(fn.get_property("paritycheck", default=False))
                        if global_parity and not f_par:
                            f_props.append("!paritycheck")
                        elif not global_parity and f_par:
                            f_props.append("paritycheck")

                    for ep in _EXTRA_FIELD_PROPS:
                        ev = fn.get_property(ep, default=None)
                        if ev is None or isinstance(ev, (Node, PropertyReference)):
                            continue
                        if ep == "stickybit" and fn.get_property("intr", default=False) and ev is True:
                            continue
                        if isinstance(ev, bool):
                            if ep == "is_signed" and fn.get_property("intwidth", default=None) is not None:
                                f_props.append(f"is_signed={'true' if ev else 'false'}")
                            elif ev:
                                f_props.append(ep)
                        else:
                            f_props.append(f"{ep}={_prop_str(ev)}")

                    # Dynamic property bindings -> BIND rows
                    for bp in _BIND_FIELD_PROPS:
                        bv = fn.get_property(bp, default=None)
                        if isinstance(bv, (Node, PropertyReference)):
                            reg_path = _format_ref_path(ch, root_prefix)
                            rhs_path = _format_ref_path(bv, root_prefix)
                            if "[]" in reg_path or "[]" in rhs_path:
                                bag.warn(
                                    "W006_ARRAY_BIND_SKIPPED",
                                    src_loc,
                                    f"数组内动态绑定 '{reg_path}.{fn.inst_name}->{bp} = {rhs_path}' 无法用扁平 BIND 表达，已跳过。",
                                )
                            else:
                                binds.append(f"{reg_path}.{fn.inst_name}->{bp} = {rhs_path};")

                    f_desc = (fn.get_property("desc", default="") or "").strip()

                    if f_idx == 0 and not separate_reg_row:
                        combined_props = "; ".join(p for p in (reg_props_str, "; ".join(f_props)) if p)
                        rows.append([kind, offset, reg_decl, fn.inst_name, bits, acc_name, rst_str, shadow_str, enum_str, combined_props, f_desc])
                    else:
                        rows.append(["", "", "", fn.inst_name, bits, acc_name, rst_str, "", enum_str, "; ".join(f_props), f_desc])

            elif isinstance(ch, RegfileNode):
                kind = "REGFILE(external)" if ch.external else "REGFILE"
                offset = f"0x{ch.raw_address_offset:04X}"
                rf_decl = _format_inst_decl(ch)
                rf_props: list[str] = []
                if ch.get_property("shared", default=False):
                    rf_props.append("shared")
                rf_desc = (ch.get_property("desc", default="") or "").strip()
                rows.append([kind, offset, rf_decl, "", "", "", "", "", "", "; ".join(rf_props), rf_desc])
                _walk(ch, is_root=False, in_external=in_external or ch.external)
                rows.append(["END_REGFILE"])

            elif isinstance(ch, MemNode):
                offset = f"0x{ch.raw_address_offset:04X}"
                entries = ch.get_property("mementries", default=1)
                mwidth = ch.get_property("memwidth", default=default_rw)
                sw = ch.get_property("sw", default=None)
                sw_name = sw.name if sw is not None else "rw"
                mem_acc = {"rw": "RW", "r": "RO", "w": "WO"}.get(sw_name, "RW")
                mem_desc = (ch.get_property("desc", default="") or "").strip()
                rows.append(["MEM", offset, f"{ch.inst_name}[{entries}]", "", str(mwidth), mem_acc, "", "", "", "", mem_desc])

            elif isinstance(ch, AddrmapNode):
                bag.warn(
                    "W008_MIXED_ADDRMAP_SKIPPED",
                    src_loc,
                    f"Block 模式已跳过嵌套子 addrmap '{ch.inst_name}'；如需保留层级请改用 --type map。",
                )

    _walk(top, is_root=True, in_external=False)
    for b_expr in binds:
        rows.append(["BIND", "", "", "", "", "", "", "", "", b_expr, ""])
    return rows


def _calc_map_window_size(ch: AddressableNode) -> int:
    total = ch.total_size
    if getattr(ch, "is_array", False) and getattr(ch, "array_stride", None) and getattr(ch, "array_dimensions", None):
        n_elems = 1
        for dim in ch.array_dimensions:
            n_elems *= dim
        return max(total, n_elems * ch.array_stride)
    return total


def _build_map_rows(
    top: AddrmapNode,
    out_parent: Path,
    fallback_rdl: Path,
    bag: DiagnosticBag,
    src_loc: SourceLoc,
) -> list[list[str]]:
    rows: list[list[str]] = []
    for ch in top.children():
        if isinstance(ch, AddrmapNode):
            inst_decl = _format_inst_decl(ch)
            base_str = f"0x{ch.raw_address_offset:08X}"
            win_str = f"0x{_calc_map_window_size(ch):X}"
            desc = (ch.get_property("desc", default="") or "").strip()
            orig_def = getattr(ch.inst, "original_def", None)
            orig_props = getattr(orig_def, "properties", None) or {}
            is_inline = not getattr(orig_def, "type_name", None)
            for ep in ("bigendian", "littleendian"):
                inst_val = bool(ch.get_property(ep))
                def_val = bool(orig_props.get(ep, False))
                if inst_val != def_val or (is_inline and inst_val):
                    bag.error(
                        "E502_IMPORT_FAILED",
                        src_loc,
                        f"无法无损导出端序属性 '{ch.get_path()}->{ep}' = {str(inst_val).lower()}；Map SUBMAP 无法表达实例级或匿名内联端序，请将其声明在独立具名 addrmap 定义中。",
                    )
            if is_inline:
                bag.warn(
                    "W008_INLINE_SUBMAP",
                    src_loc,
                    f"子 addrmap '{ch.inst_name}' 为匿名内联定义，建议拆出独立具名 addrmap .rdl 文件以便 Map 挂载。",
                )
            src_file = fallback_rdl
            def_ref = getattr(ch.inst, "def_src_ref", None)
            ref_path = getattr(def_ref, "path", None)
            if ref_path and Path(ref_path).is_file():
                src_file = Path(ref_path).resolve()
            try:
                rel_rdl_path = Path(os.path.relpath(src_file, out_parent)).as_posix()
            except ValueError:
                rel_rdl_path = src_file.as_posix()
            rows.append(["SUBMAP", inst_decl, base_str, win_str, "RDL", rel_rdl_path, ch.type_name or ch.inst_name, desc])
        elif isinstance(ch, MemNode):
            inst_decl = _format_inst_decl(ch)
            base_str = f"0x{ch.raw_address_offset:08X}"
            win_str = f"0x{_calc_map_window_size(ch):X}"
            desc = (ch.get_property("desc", default="") or "").strip()
            rows.append(["MEM", inst_decl, base_str, win_str, "", "", "", desc])
        elif isinstance(ch, (RegNode, RegfileNode)):
            bag.warn(
                "W008_MIXED_ADDRMAP_SKIPPED",
                src_loc,
                f"Map 模式已跳过顶层寄存器/寄存器组 '{ch.inst_name}'；如需导出寄存器明细请改用 --type block。",
            )
    return rows


def _write_str_cell(ws: Any, row: int, col: int, val: Any) -> None:
    cell = ws.cell(row, col, val)
    if isinstance(val, str):
        cell.data_type = "s"


def convert_rdl_to_excel(
    rdl_path: str | Path,
    out_xlsx: str | Path,
    *,
    top_name: str | None = None,
    module_name: str | None = None,
    sheet_type: str = "auto",
    cpuif: str = "apb4-flat",
    include_dirs: list[str | Path] | None = None,
    access_map_path: str | Path | None = None,
    overwrite: bool = False,
) -> tuple[int, DiagnosticBag, dict[str, Any]]:
    """Reverse-convert a SystemRDL .rdl file into a styled csr_gen Excel workbook.
    Returns (exit_code, bag, summary_dict).
    """
    bag = DiagnosticBag()
    src = Path(rdl_path)
    out = Path(out_xlsx)

    if not src.is_file():
        bag.error("E405_SOURCE_NOT_FOUND", SourceLoc(file=str(src), row=1), f"RDL 文件不存在: {src}")
        return 3, bag, {}
    if out.suffix.lower() != ".xlsx":
        bag.error("E000_CLI_ERROR", SourceLoc(file=str(out), row=1), f"输出文件必须以 .xlsx 结尾: {out}")
        return 3, bag, {}
    if out.exists() and not overwrite:
        bag.error("E000_IO_ERROR", SourceLoc(file=str(out), row=1), f"目标文件已存在（如需覆盖请使用 --force）: {out}")
        return 3, bag, {}
    if cpuif.strip().lower() not in VALID_CPUIFS:
        bag.error(
            "E000_CLI_ERROR",
            SourceLoc(file=str(src), row=1),
            f"不支持的 CPUIF '{cpuif}'。",
            hint=f"合法值: {', '.join(VALID_CPUIFS)}。",
        )
        return 3, bag, {}

    try:
        cfg = load_access_map(access_map_path)
    except Exception as exc:
        bag.error("E000_IO_ERROR", SourceLoc(file=str(access_map_path), row=1), f"加载 access_map 失败: {exc}")
        return 3, bag, {}

    source_map = SourceMap()
    rdlc = make_compiler(bag, source_map)
    search_paths = [str(src.resolve().parent)] + [str(Path(d).resolve()) for d in (include_dirs or [])]
    try:
        rdlc.compile_file(str(src.resolve()), incl_search_paths=search_paths)
    except RDLCompileError:
        return 2, bag, {}

    addrmaps = [name for name, comp in rdlc.root.comp_defs.items() if isinstance(comp, Addrmap)]
    if not addrmaps:
        bag.error("E502_IMPORT_FAILED", SourceLoc(file=str(src), row=1), f"RDL '{src.name}' 中未找到任何 addrmap 定义。")
        return 2, bag, {}

    if top_name:
        if top_name not in addrmaps:
            bag.error(
                "E502_IMPORT_FAILED",
                SourceLoc(file=str(src), row=1),
                f"RDL '{src.name}' 中未找到 addrmap '{top_name}'。",
                raw_value=top_name,
                hint=f"可选 addrmap: {', '.join(addrmaps)}。",
            )
            return 2, bag, {}
        target_top = top_name
    elif len(addrmaps) == 1:
        target_top = addrmaps[0]
    else:
        bag.error(
            "E502_IMPORT_FAILED",
            SourceLoc(file=str(src), row=1),
            f"RDL '{src.name}' 包含多个 addrmap ({', '.join(addrmaps)})，请使用 --top 显式指定。",
            hint=f"可选 addrmap: {', '.join(addrmaps)}。",
        )
        return 2, bag, {}

    try:
        top = rdlc.elaborate(top_def_name=target_top).top
    except RDLCompileError:
        return 2, bag, {}

    eff_type = sheet_type.lower()
    if eff_type == "auto":
        eff_type = "map" if _is_map_like(top) else "block"

    mod_name = module_name or top.inst_name or target_top
    ok_mod, mod_err = is_valid_module_ident(mod_name)
    if not ok_mod:
        bag.warn(
            "W005_SV_KEYWORD",
            SourceLoc(file=str(src), row=1),
            f"顶层名 '{mod_name}' 不符合模块命名约束 ({mod_err})。",
        )

    src_loc = SourceLoc(file=str(src), row=1)
    top_endian, endian_ok = _extract_addrmap_endian(top, bag, src_loc)
    if not endian_ok:
        return 1, bag, {}

    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="csr_from_rdl_") as td:
        tmp_xlsx = Path(td) / out.name
        if eff_type == "map":
            rows = _build_map_rows(top, out.resolve().parent, src.resolve(), bag, src_loc)
            if bag.has_errors():
                return 1, bag, {}
            generate_map_template(tmp_xlsx, module_name=mod_name, overwrite=True)
            wb = load_workbook_checked(tmp_xlsx)
            try:
                ws = wb["Sheet1"]
                top_desc = (top.get_property("desc", default="") or "").strip()
                if top_desc:
                    _write_str_cell(ws, 3, 2, top_desc)
                if top_endian:
                    _write_str_cell(ws, 4, 1, "@endian")
                    _write_str_cell(ws, 4, 2, top_endian)
                    _write_str_cell(ws, 4, 3, "Explicit addrmap endianness")
                    ws.row_dimensions[4].height = 20
                for idx, vals in enumerate(rows):
                    for c, v in enumerate(vals, start=1):
                        if v != "":
                            _write_str_cell(ws, 6 + idx, c, v)
                save_workbook_atomic(wb, out, overwrite=overwrite)
            finally:
                wb.close()
            return 0, bag, {"module": mod_name, "type": "map", "rows": len(rows), "output": str(out)}

        default_rw, default_rst, global_parity = _collect_block_stats(top)
        rows = _build_block_rows(
            top, cfg, default_rw, default_rst, global_parity, bag, src_loc, top_endian=top_endian
        )
        if bag.has_errors():
            return 1, bag, {}
        generate_block_template(tmp_xlsx, module_name=mod_name, overwrite=True)
        wb = load_workbook_checked(tmp_xlsx)
        try:
            ws = wb["Sheet1"]
            top_desc = (top.get_property("desc", default="") or "").strip()
            if top_desc:
                _write_str_cell(ws, 2, 3, top_desc)
            _write_str_cell(ws, 3, 2, str(default_rw))
            if default_rst is not None:
                _write_str_cell(ws, 4, 2, default_rst.inst_name)
                _write_str_cell(ws, 4, 3, _infer_reset_style(default_rst))
            else:
                _write_str_cell(ws, 4, 2, "NONE")
                _write_str_cell(ws, 4, 3, "")
            _write_str_cell(ws, 5, 2, cpuif.strip().lower())
            _write_str_cell(ws, 8, 2, "true" if global_parity else "false")

            for idx, vals in enumerate(rows):
                for c, v in enumerate(vals, start=1):
                    if v != "":
                        _write_str_cell(ws, 11 + idx, c, v)
            save_workbook_atomic(wb, out, overwrite=overwrite)
        finally:
            wb.close()
        return 0, bag, {"module": mod_name, "type": "block", "rows": len(rows), "output": str(out)}
