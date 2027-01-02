"""Semantic ABI diff engine comparing .xlsx (Block/Map) and .rdl specifications."""

from __future__ import annotations

import json
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from systemrdl import RDLCompileError
from systemrdl.component import Addrmap
from systemrdl.node import AddrmapNode, FieldNode, MemNode, Node, RegfileNode, RegNode, RootNode
from systemrdl.rdltypes import PropertyReference

from .config import load_access_map
from .diagnostics import DiagnosticBag, SourceLoc, SourceMap
from .emitter import emit_block_rdl
from .loader import load_sheet
from .map_runner import _run_map_core
from .runner import build_block_ir_from_sheet, make_compiler

Severity = Literal["BREAKING", "SAFE"]


@dataclass(frozen=True)
class DiffItem:
    severity: Severity
    category: str
    path: str
    field: str | None
    old_val: str | None
    new_val: str | None
    message: str


def _compile_to_root(
    spec_path: Path,
    *,
    sheet_name: str | None = None,
    top_name: str | None = None,
    defines: list[str] | None = None,
    access_map_path: Path | None = None,
    include_dirs: list[Path] | None = None,
) -> tuple[int, DiagnosticBag, RootNode | None]:
    bag = DiagnosticBag()
    if not spec_path.is_file():
        bag.error("E000_IO_ERROR", SourceLoc(file=str(spec_path), row=1), f"文件不存在: {spec_path}")
        return 3, bag, None

    try:
        cfg = load_access_map(access_map_path)
    except Exception as exc:
        bag.error("E000_IO_ERROR", SourceLoc(file=str(access_map_path), row=1), f"加载 access_map 失败: {exc}")
        return 3, bag, None

    suffix = spec_path.suffix.lower()
    if suffix == ".rdl":
        rdlc = make_compiler(bag, SourceMap())
        search_paths = [str(spec_path.resolve().parent)] + [str(d.resolve()) for d in (include_dirs or [])]
        try:
            rdlc.compile_file(str(spec_path.resolve()), incl_search_paths=search_paths)
            addrmaps = [name for name, comp in rdlc.root.comp_defs.items() if isinstance(comp, Addrmap)]
            if not addrmaps:
                bag.error("E502_IMPORT_FAILED", SourceLoc(file=str(spec_path), row=1), f"RDL '{spec_path.name}' 中未找到任何 addrmap 定义。")
                return 2, bag, None
            if top_name:
                if top_name not in addrmaps:
                    bag.error(
                        "E502_IMPORT_FAILED",
                        SourceLoc(file=str(spec_path), row=1),
                        f"RDL '{spec_path.name}' 中未找到 addrmap '{top_name}'。",
                        raw_value=top_name,
                        hint=f"可选 addrmap: {', '.join(addrmaps)}。",
                    )
                    return 2, bag, None
                target_top = top_name
            elif len(addrmaps) == 1:
                target_top = addrmaps[0]
            else:
                bag.error(
                    "E502_IMPORT_FAILED",
                    SourceLoc(file=str(spec_path), row=1),
                    f"RDL '{spec_path.name}' 包含多个 addrmap ({', '.join(addrmaps)})，请使用 --top-old / --top-new 显式指定。",
                    hint=f"可选 addrmap: {', '.join(addrmaps)}。",
                )
                return 2, bag, None
            root = rdlc.elaborate(top_def_name=target_top)
            return 0, bag, root
        except RDLCompileError:
            return 2, bag, None
        except Exception as exc:
            bag.error("E_PEAKRDL", SourceLoc(file=str(spec_path), row=1), f"RDL 编译/Elaborate 异常: {exc}")
            return 2, bag, None

    if suffix != ".xlsx":
        bag.error("E000_CLI_ERROR", SourceLoc(file=str(spec_path), row=1), f"不支持的比对文件类型 '{spec_path.suffix}'（仅支持 .xlsx / .rdl）。")
        return 3, bag, None

    sheet = load_sheet(spec_path, bag, sheet_name=sheet_name)
    if sheet is None:
        return 2, bag, None

    t_entry = sheet.header_directives.get("@type")
    sheet_type = t_entry[0].lower() if t_entry else ""
    if sheet_type == "block":
        block = build_block_ir_from_sheet(sheet, cfg, bag)
        if block is None or bag.has_errors():
            return 2, bag, None
        with tempfile.TemporaryDirectory(prefix="csr_diff_") as td:
            rdl_path = Path(td) / f"{block.name}.rdl"
            source_map = SourceMap()
            emit_block_rdl(block, rdl_path, source_map=source_map)
            rdlc = make_compiler(bag, source_map)
            search_paths = [str(spec_path.resolve().parent)] + [str(d.resolve()) for d in (include_dirs or [])]
            try:
                rdlc.compile_file(str(rdl_path), incl_search_paths=search_paths)
                root = rdlc.elaborate(top_def_name=block.name)
                return 0, bag, root
            except RDLCompileError:
                return 2, bag, None
            except Exception as exc:
                bag.error("E_PEAKRDL", block.loc, f"PeakRDL 编译/Elaborate 异常: {exc}")
                return 2, bag, None

    if sheet_type == "map":
        with tempfile.TemporaryDirectory(prefix="csr_diff_map_") as td:
            work = Path(td)
            code, map_bag, _, root, _, _ = _run_map_core(
                spec_path,
                work,
                defines=defines,
                access_map_path=access_map_path,
                cache_dir=work / "cache",
                sheet_name=sheet_name,
                include_dirs=include_dirs,
            )
            if code != 0 or root is None:
                return (3 if code == 3 else 2), map_bag, None
            return 0, map_bag, root

    bag.error("E001_BAD_HEADER", SourceLoc(file=str(spec_path), row=1), f"无法识别表类型 @type='{sheet_type}'。")
    return 2, bag, None


def _rel_children(node: Node) -> dict[str, Node]:
    out: dict[str, Node] = {}
    for ch in node.children():
        if isinstance(ch, (AddrmapNode, RegfileNode, RegNode, MemNode)):
            out[ch.inst_name] = ch
    return out


def _dims_tuple(node: Node) -> tuple[int, ...]:
    dims = getattr(node, "array_dimensions", None)
    return tuple(dims) if dims else ()


def _stride_val(node: Node) -> int | None:
    return getattr(node, "array_stride", None)


def _sw_changed(old_sw: str | None, new_sw: str | None) -> bool:
    """Any software access policy transition is treated as BREAKING for ABI safety."""
    return (old_sw or "rw").lower() != (new_sw or "rw").lower()


def _get_builtin_prop(node: Node, prop: str) -> Any:
    """Fetch a SystemRDL built-in property preserving its true SystemRDL semantic default."""
    try:
        return node.get_property(prop)
    except LookupError:
        return None


def _format_rdl_prop_val(val: Any, top_prefix: str) -> str | None:
    if val is None:
        return None
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return f"0x{val:X}"
    if isinstance(val, PropertyReference):
        npath = val.node.get_path()
        if top_prefix and npath.startswith(top_prefix + "."):
            npath = npath[len(top_prefix) + 1 :]
        return f"{npath}->{val.name}"
    if isinstance(val, Node):
        npath = val.get_path()
        if top_prefix and npath.startswith(top_prefix + "."):
            npath = npath[len(top_prefix) + 1 :]
        return npath
    if hasattr(val, "name"):
        return str(val.name)
    return str(val)


def _escape_md_cell(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", " ").replace("|", "\\|").replace("`", "\\`")


def _escape_md_code(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", " ").replace("|", "\\|").replace("`", "'")


def _format_swwe_policy(field: FieldNode, top_prefix: str) -> str | None:
    """Normalize software write-enable gating (presence, effective polarity, and binding target)."""
    parts: list[str] = []
    for prop, polarity in (("swwe", "activehigh"), ("swwel", "activelow")):
        val = _get_builtin_prop(field, prop)
        if val is None or val is False:
            continue
        target = "true" if val is True else _format_rdl_prop_val(val, top_prefix)
        parts.append(f"{prop}({polarity})={target}")
    return "; ".join(parts) if parts else None


def _explicit_endian(node: AddrmapNode) -> str | None:
    is_big = bool(_get_builtin_prop(node, "bigendian"))
    is_little = bool(_get_builtin_prop(node, "littleendian"))
    if is_big and is_little:
        return "bigendian+littleendian"
    if is_big:
        return "bigendian"
    if is_little:
        return "littleendian"
    return None


def _diff_addrmap_endian(
    path: str,
    old_am: AddrmapNode,
    new_am: AddrmapNode,
    old_inherited: str | None,
    new_inherited: str | None,
    items: list[DiffItem],
) -> tuple[str | None, str | None]:
    o_exp = _explicit_endian(old_am)
    n_exp = _explicit_endian(new_am)
    o_eff = o_exp if o_exp is not None else old_inherited
    n_eff = n_exp if n_exp is not None else new_inherited
    if o_eff != n_eff:
        items.append(
            DiffItem(
                severity="BREAKING",
                category="addrmap_endianness_changed",
                path=path,
                field=None,
                old_val=o_eff or "unspecified",
                new_val=n_eff or "unspecified",
                message=f"Addrmap '{path}' effective endianness changed ({o_eff or 'unspecified'} -> {n_eff or 'unspecified'}).",
            )
        )
    elif o_exp != n_exp:
        items.append(
            DiffItem(
                severity="BREAKING",
                category="addrmap_explicit_endianness_changed",
                path=path,
                field=None,
                old_val=o_exp or "inherited",
                new_val=n_exp or "inherited",
                message=f"Addrmap '{path}' explicit endianness changed ({o_exp or 'inherited'} -> {n_exp or 'inherited'}).",
            )
        )
    return o_eff, n_eff


def _diff_fields(path: str, old_reg: RegNode, new_reg: RegNode, old_top: str, new_top: str, items: list[DiffItem]) -> None:
    old_fields = {f.inst_name: f for f in old_reg.fields()}
    new_fields = {f.inst_name: f for f in new_reg.fields()}

    for fname, of in old_fields.items():
        if fname not in new_fields:
            items.append(
                DiffItem(
                    severity="BREAKING",
                    category="field_removed",
                    path=path,
                    field=fname,
                    old_val=f"[{of.msb}:{of.lsb}]",
                    new_val=None,
                    message=f"Field '{path}.{fname}' was removed.",
                )
            )
            continue
        nf = new_fields[fname]
        if (of.msb, of.lsb) != (nf.msb, nf.lsb):
            items.append(
                DiffItem(
                    severity="BREAKING",
                    category="field_bits_changed",
                    path=path,
                    field=fname,
                    old_val=f"[{of.msb}:{of.lsb}]",
                    new_val=f"[{nf.msb}:{nf.lsb}]",
                    message=f"Field '{path}.{fname}' bit range changed from [{of.msb}:{of.lsb}] to [{nf.msb}:{nf.lsb}].",
                )
            )

        o_sw = _get_builtin_prop(of, "sw")
        n_sw = _get_builtin_prop(nf, "sw")
        if _sw_changed(o_sw.name if o_sw else None, n_sw.name if n_sw else None):
            items.append(
                DiffItem(
                    severity="BREAKING",
                    category="field_access_changed",
                    path=path,
                    field=fname,
                    old_val=o_sw.name if o_sw else None,
                    new_val=n_sw.name if n_sw else None,
                    message=f"Field '{path}.{fname}' sw access changed ({o_sw.name if o_sw else None} -> {n_sw.name if n_sw else None}).",
                )
            )

        for prop_key in ("onwrite", "onread", "singlepulse", "intr", "intr type", "stickybit", "sticky", "counter", "resetsignal"):
            ov = _get_builtin_prop(of, prop_key)
            nv = _get_builtin_prop(nf, prop_key)
            os_v = _format_rdl_prop_val(ov, old_top)
            ns_v = _format_rdl_prop_val(nv, new_top)
            if os_v != ns_v:
                cat_key = prop_key.replace(" ", "_")
                items.append(
                    DiffItem(
                        severity="BREAKING",
                        category=f"field_{cat_key}_changed",
                        path=path,
                        field=fname,
                        old_val=os_v,
                        new_val=ns_v,
                        message=f"Field '{path}.{fname}' {prop_key} changed ({os_v} -> {ns_v}).",
                    )
                )

        o_swwe = _format_swwe_policy(of, old_top)
        n_swwe = _format_swwe_policy(nf, new_top)
        if o_swwe != n_swwe:
            items.append(
                DiffItem(
                    severity="BREAKING",
                    category="field_swwe_changed",
                    path=path,
                    field=fname,
                    old_val=o_swwe,
                    new_val=n_swwe,
                    message=f"Field '{path}.{fname}' software write-enable changed ({o_swwe} -> {n_swwe}).",
                )
            )

        o_rst = _get_builtin_prop(of, "reset")
        n_rst = _get_builtin_prop(nf, "reset")
        o_rst_s = _format_rdl_prop_val(o_rst, old_top)
        n_rst_s = _format_rdl_prop_val(n_rst, new_top)
        if o_rst_s != n_rst_s:
            items.append(
                DiffItem(
                    severity="BREAKING",
                    category="field_reset_changed",
                    path=path,
                    field=fname,
                    old_val=o_rst_s,
                    new_val=n_rst_s,
                    message=f"Field '{path}.{fname}' reset changed ({o_rst_s} -> {n_rst_s}).",
                )
            )

        _diff_enum(path, fname, of, nf, items)
        _diff_doc_props(path, fname, of, nf, items)

    for fname, nf in new_fields.items():
        if fname not in old_fields:
            items.append(
                DiffItem(
                    severity="SAFE",
                    category="field_added",
                    path=path,
                    field=fname,
                    old_val=None,
                    new_val=f"[{nf.msb}:{nf.lsb}]",
                    message=f"Field '{path}.{fname}' [{nf.msb}:{nf.lsb}] was added.",
                )
            )


def _diff_enum(path: str, fname: str, of: FieldNode, nf: FieldNode, items: list[DiffItem]) -> None:
    o_enc = of.get_property("encode", default=None)
    n_enc = nf.get_property("encode", default=None)
    if o_enc is None and n_enc is None:
        return
    o_map = {m.name: m.value for m in o_enc} if o_enc is not None else {}
    n_map = {m.name: m.value for m in n_enc} if n_enc is not None else {}
    for mname, oval in o_map.items():
        if mname not in n_map:
            items.append(
                DiffItem(
                    severity="BREAKING",
                    category="enum_removed",
                    path=path,
                    field=fname,
                    old_val=f"{mname}=0x{oval:X}",
                    new_val=None,
                    message=f"Enum member '{mname}' removed from '{path}.{fname}'.",
                )
            )
        elif n_map[mname] != oval:
            items.append(
                DiffItem(
                    severity="BREAKING",
                    category="enum_value_changed",
                    path=path,
                    field=fname,
                    old_val=f"{mname}=0x{oval:X}",
                    new_val=f"{mname}=0x{n_map[mname]:X}",
                    message=f"Enum member '{mname}' in '{path}.{fname}' changed (0x{oval:X} -> 0x{n_map[mname]:X}).",
                )
            )
    for mname, nval in n_map.items():
        if mname not in o_map:
            items.append(
                DiffItem(
                    severity="SAFE",
                    category="enum_added",
                    path=path,
                    field=fname,
                    old_val=None,
                    new_val=f"{mname}=0x{nval:X}",
                    message=f"Enum member '{mname}=0x{nval:X}' added to '{path}.{fname}'.",
                )
            )


def _diff_doc_props(path: str, fname: str | None, old_n: Node, new_n: Node, items: list[DiffItem]) -> None:
    for prop in ("name", "desc"):
        ov = old_n.get_property(prop, default=None)
        nv = new_n.get_property(prop, default=None)
        os_v = (str(ov).strip() or None) if ov is not None else None
        ns_v = (str(nv).strip() or None) if nv is not None else None
        if os_v != ns_v:
            target = f"{path}.{fname}" if fname else path
            items.append(
                DiffItem(
                    severity="SAFE",
                    category=f"doc_{prop}_changed",
                    path=path,
                    field=fname,
                    old_val=os_v,
                    new_val=ns_v,
                    message=f"'{target}' {prop} updated.",
                )
            )


def _diff_scope(
    prefix: str,
    old_node: Node,
    new_node: Node,
    old_top: str,
    new_top: str,
    items: list[DiffItem],
    *,
    old_endian: str | None = None,
    new_endian: str | None = None,
) -> None:
    old_ch = _rel_children(old_node)
    new_ch = _rel_children(new_node)

    for name, oc in old_ch.items():
        path = f"{prefix}.{name}" if prefix else name
        if name not in new_ch:
            items.append(
                DiffItem(
                    severity="BREAKING",
                    category="node_removed",
                    path=path,
                    field=None,
                    old_val=type(oc).__name__,
                    new_val=None,
                    message=f"Node '{path}' ({type(oc).__name__}) was removed.",
                )
            )
            continue
        nc = new_ch[name]
        if type(oc) is not type(nc):
            items.append(
                DiffItem(
                    severity="BREAKING",
                    category="node_type_changed",
                    path=path,
                    field=None,
                    old_val=type(oc).__name__,
                    new_val=type(nc).__name__,
                    message=f"Node '{path}' changed type ({type(oc).__name__} -> {type(nc).__name__}).",
                )
            )
            continue

        o_off = getattr(oc, "raw_address_offset", None)
        n_off = getattr(nc, "raw_address_offset", None)
        if o_off != n_off:
            o_off_s = f"0x{o_off:X}" if o_off is not None else None
            n_off_s = f"0x{n_off:X}" if n_off is not None else None
            items.append(
                DiffItem(
                    severity="BREAKING",
                    category="offset_changed",
                    path=path,
                    field=None,
                    old_val=o_off_s,
                    new_val=n_off_s,
                    message=f"'{path}' offset changed ({o_off_s} -> {n_off_s}).",
                )
            )

        o_dims, n_dims = _dims_tuple(oc), _dims_tuple(nc)
        o_stride, n_stride = _stride_val(oc), _stride_val(nc)
        if o_dims != n_dims:
            expanded = (
                len(o_dims) == len(n_dims)
                and bool(o_dims)
                and o_dims[1:] == n_dims[1:]
                and n_dims[0] > o_dims[0]
                and o_stride == n_stride
            )
            items.append(
                DiffItem(
                    severity="SAFE" if expanded else "BREAKING",
                    category="array_dims_changed",
                    path=path,
                    field=None,
                    old_val=str(list(o_dims)),
                    new_val=str(list(n_dims)),
                    message=f"'{path}' array dimensions changed ({list(o_dims)} -> {list(n_dims)}).",
                )
            )
        if o_dims and n_dims and o_stride != n_stride:
            os_hex = f"0x{o_stride:X}" if o_stride is not None else None
            ns_hex = f"0x{n_stride:X}" if n_stride is not None else None
            items.append(
                DiffItem(
                    severity="BREAKING",
                    category="array_stride_changed",
                    path=path,
                    field=None,
                    old_val=os_hex,
                    new_val=ns_hex,
                    message=f"'{path}' array stride changed ({os_hex} -> {ns_hex}).",
                )
            )

        if isinstance(oc, RegNode) and isinstance(nc, RegNode):
            for wp in ("regwidth", "accesswidth"):
                ow = _get_builtin_prop(oc, wp)
                nw = _get_builtin_prop(nc, wp)
                if ow != nw:
                    items.append(
                        DiffItem(
                            severity="BREAKING",
                            category=f"{wp}_changed",
                            path=path,
                            field=None,
                            old_val=str(ow),
                            new_val=str(nw),
                            message=f"'{path}' {wp} changed ({ow} -> {nw}).",
                        )
                    )
            if oc.external != nc.external:
                items.append(
                    DiffItem(
                        severity="BREAKING",
                        category="reg_external_changed",
                        path=path,
                        field=None,
                        old_val=str(oc.external).lower(),
                        new_val=str(nc.external).lower(),
                        message=f"'{path}' external flag changed ({oc.external} -> {nc.external}).",
                    )
                )
            for rp, rdef in (("buffer_writes", False), ("buffer_reads", False), ("wbuffer_trigger", None), ("rbuffer_trigger", None)):
                ov = _format_rdl_prop_val(oc.get_property(rp, default=rdef), old_top)
                nv = _format_rdl_prop_val(nc.get_property(rp, default=rdef), new_top)
                if ov != nv:
                    items.append(
                        DiffItem(
                            severity="BREAKING",
                            category=f"reg_{rp}_changed",
                            path=path,
                            field=None,
                            old_val=ov,
                            new_val=nv,
                            message=f"'{path}' {rp} changed ({ov} -> {nv}).",
                        )
                    )
            _diff_doc_props(path, None, oc, nc, items)
            _diff_fields(path, oc, nc, old_top, new_top, items)
        elif isinstance(oc, MemNode) and isinstance(nc, MemNode):
            o_me = _get_builtin_prop(oc, "mementries")
            n_me = _get_builtin_prop(nc, "mementries")
            o_mw = _get_builtin_prop(oc, "memwidth")
            n_mw = _get_builtin_prop(nc, "memwidth")
            o_sw = _format_rdl_prop_val(_get_builtin_prop(oc, "sw"), old_top)
            n_sw = _format_rdl_prop_val(_get_builtin_prop(nc, "sw"), new_top)
            if o_sw != n_sw:
                items.append(
                    DiffItem(
                        severity="BREAKING",
                        category="mem_access_changed",
                        path=path,
                        field=None,
                        old_val=o_sw,
                        new_val=n_sw,
                        message=f"Memory '{path}' sw access changed ({o_sw} -> {n_sw}).",
                    )
                )
            if o_mw != n_mw:
                items.append(
                    DiffItem(
                        severity="BREAKING",
                        category="memwidth_changed",
                        path=path,
                        field=None,
                        old_val=str(o_mw),
                        new_val=str(n_mw),
                        message=f"Memory '{path}' memwidth changed ({o_mw} -> {n_mw}).",
                    )
                )
            if o_me != n_me:
                sev: Severity = "SAFE" if (isinstance(o_me, int) and isinstance(n_me, int) and n_me > o_me) else "BREAKING"
                items.append(
                    DiffItem(
                        severity=sev,
                        category="mementries_changed",
                        path=path,
                        field=None,
                        old_val=str(o_me),
                        new_val=str(n_me),
                        message=f"Memory '{path}' mementries changed ({o_me} -> {n_me}).",
                    )
                )
            _diff_doc_props(path, None, oc, nc, items)
            _diff_scope(path, oc, nc, old_top, new_top, items, old_endian=old_endian, new_endian=new_endian)
        else:
            ch_o_end, ch_n_end = old_endian, new_endian
            if isinstance(oc, AddrmapNode) and isinstance(nc, AddrmapNode):
                ch_o_end, ch_n_end = _diff_addrmap_endian(path, oc, nc, old_endian, new_endian, items)
            elif isinstance(oc, RegfileNode) and isinstance(nc, RegfileNode) and oc.external != nc.external:
                items.append(
                    DiffItem(
                        severity="BREAKING",
                        category="regfile_external_changed",
                        path=path,
                        field=None,
                        old_val=str(oc.external).lower(),
                        new_val=str(nc.external).lower(),
                        message=f"'{path}' regfile external flag changed ({oc.external} -> {nc.external}).",
                    )
                )
            _diff_doc_props(path, None, oc, nc, items)
            _diff_scope(path, oc, nc, old_top, new_top, items, old_endian=ch_o_end, new_endian=ch_n_end)

    for name, nc in new_ch.items():
        if name not in old_ch:
            path = f"{prefix}.{name}" if prefix else name
            n_off = getattr(nc, "raw_address_offset", None)
            items.append(
                DiffItem(
                    severity="SAFE",
                    category="node_added",
                    path=path,
                    field=None,
                    old_val=None,
                    new_val=f"0x{n_off:X}" if n_off is not None else type(nc).__name__,
                    message=f"Node '{path}' ({type(nc).__name__}) was added.",
                )
            )


def diff_roots(old_root: RootNode, new_root: RootNode) -> list[DiffItem]:
    items: list[DiffItem] = []
    old_top_path = old_root.top.get_path()
    new_top_path = new_root.top.get_path()
    o_end, n_end = _diff_addrmap_endian(old_top_path, old_root.top, new_root.top, None, None, items)
    _diff_scope("", old_root.top, new_root.top, old_top_path, new_top_path, items, old_endian=o_end, new_endian=n_end)
    return items


def diff_specs(
    old_path: str | Path,
    new_path: str | Path,
    *,
    sheet_old: str | None = None,
    sheet_new: str | None = None,
    top_old: str | None = None,
    top_new: str | None = None,
    defines: list[str] | None = None,
    access_map_path: str | Path | None = None,
    include_dirs: list[Path] | None = None,
) -> tuple[int, DiagnosticBag, list[DiffItem]]:
    amap = Path(access_map_path) if access_map_path else None
    code_o, bag_o, root_o = _compile_to_root(
        Path(old_path),
        sheet_name=sheet_old,
        top_name=top_old,
        defines=defines,
        access_map_path=amap,
        include_dirs=include_dirs,
    )
    if code_o != 0 or root_o is None:
        return code_o, bag_o, []
    code_n, bag_n, root_n = _compile_to_root(
        Path(new_path),
        sheet_name=sheet_new,
        top_name=top_new,
        defines=defines,
        access_map_path=amap,
        include_dirs=include_dirs,
    )
    if code_n != 0 or root_n is None:
        return code_n, bag_n, []
    return 0, DiagnosticBag(), diff_roots(root_o, root_n)


def format_diff_text(items: list[DiffItem]) -> str:
    breaking = [it for it in items if it.severity == "BREAKING"]
    safe = [it for it in items if it.severity == "SAFE"]
    lines: list[str] = []
    if breaking:
        lines.append(f"BREAKING ({len(breaking)}):")
        for it in breaking:
            lines.append(f"  [BREAKING] {it.category}: {it.message}")
    if safe:
        lines.append(f"SAFE ({len(safe)}):")
        for it in safe:
            lines.append(f"  [SAFE] {it.category}: {it.message}")
    if not items:
        lines.append("No semantic changes.")
    lines.append(f"Summary: {len(breaking)} breaking, {len(safe)} safe")
    return "\n".join(lines)


def format_diff_md(items: list[DiffItem]) -> str:
    if not items:
        return "No semantic changes.\n"
    breaking = sum(1 for it in items if it.severity == "BREAKING")
    safe = sum(1 for it in items if it.severity == "SAFE")
    lines = [
        f"**Summary**: {breaking} breaking, {safe} safe",
        "",
        "| Severity | Category | Path | Field | Old | New | Message |",
        "| :---: | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for it in items:
        lines.append(
            f"| `{_escape_md_code(it.severity)}` | `{_escape_md_code(it.category)}` | `{_escape_md_code(it.path)}` | `{_escape_md_code(it.field or '-')}` | "
            f"`{_escape_md_code(it.old_val or '-')}` | `{_escape_md_code(it.new_val or '-')}` | {_escape_md_cell(it.message)} |"
        )
    return "\n".join(lines) + "\n"


def format_diff_json(items: list[DiffItem]) -> str:
    payload: dict[str, Any] = {
        "breaking_count": sum(1 for it in items if it.severity == "BREAKING"),
        "safe_count": sum(1 for it in items if it.severity == "SAFE"),
        "items": [asdict(it) for it in items],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False)
