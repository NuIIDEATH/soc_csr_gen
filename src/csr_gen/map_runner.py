from __future__ import annotations

import csv
import hashlib
import itertools
import json
import math
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from peakrdl_cheader.exporter import CHeaderExporter
from peakrdl_ipxact import IPXACTExporter
from peakrdl_uvm import UVMExporter
from systemrdl import RDLCompileError
from systemrdl.component import Addrmap
from systemrdl.node import AddrmapNode

from .config import AccessMapConfig, load_access_map
from .diagnostics import DiagnosticBag, SourceLoc, SourceMap, format_src_marker
from .emitter import _get_jinja_env, emit_block_rdl, escape_rdl_str
from .importers.ipxact_importer import import_ipxact_into_compiler, prepare_ipxact_xml
from .loader import load_sheet
from .map_parser import parse_map_sheet
from .models import MapEntry, MapIR
from .offline_html import export_html
from .publish import publish_outputs
from .runner import build_block_ir_from_sheet, find_dropped_ipxact_mems, make_compiler
from .syntax import is_valid_ident

VALID_MAP_TARGETS = frozenset({"html", "summary", "rdl", "cheader", "uvm", "ipxact"})

_SUMMARY_CSV_COLUMNS: list[tuple[str, str]] = [
    ("Hierarchy", "hierarchy"),
    ("Instance", "instance"),
    ("Type", "type"),
    ("StartAddr", "start_addr"),
    ("EndAddr", "end_addr"),
    ("ActualSize", "actual_size"),
    ("WindowSize", "window_size"),
    ("Utilization", "utilization"),
    ("Source", "source"),
    ("Desc", "desc"),
]


def _escape_md_cell(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", " ").replace("|", "\\|").replace("`", "\\`")


def _escape_md_code(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", " ").replace("|", "\\|").replace("`", "'")


@dataclass
class _PreparedSubmap:
    key: tuple[str, str, str | None]
    source_type: str  # XLSX_BLOCK | XLSX_MAP | RDL | IPXACT | RAL
    source_path: Path
    top_name: str
    rdl_path: Path | None = None
    cleaned_xml_path: Path | None = None
    map_ctx: _MapContext | None = None
    import_chain: list[SourceLoc] = field(default_factory=list)
    declared_size: int = 0
    preprocessed: str | None = None
    all_top_names: list[str] = field(default_factory=list)


@dataclass
class _MapContext:
    map_ir: MapIR
    map_path: Path
    import_chain: list[SourceLoc] = field(default_factory=list)
    entry_types: dict[str, str] = field(default_factory=dict)  # inst_name -> type_name
    entry_sources: dict[str, Path] = field(default_factory=dict)  # inst_name -> resolved source path
    rdl_path: Path | None = None
    sub_contexts: dict[str, _MapContext] = field(default_factory=dict)  # inst_name -> child _MapContext


def _safe_rdl_path(rdl_dir: Path, module_name: str) -> Path | None:
    ok, _ = is_valid_ident(module_name)
    if not ok:
        return None
    cand = (rdl_dir / f"{module_name}.rdl").resolve()
    try:
        if not cand.is_relative_to(rdl_dir.resolve()):
            return None
    except ValueError:
        return None
    return cand


class _MapCompiler:
    """Compile in traversal order and record exactly the units used for export."""

    def __init__(self, bag: DiagnosticBag, source_map: SourceMap, include_dirs: list[Path] | None = None):
        self.bag = bag
        self.rdlc = make_compiler(bag, source_map)
        self.units: list[_PreparedSubmap] = []
        self.definitions: dict[Path, list[str]] = {}
        self.ral_types: set[tuple[Path, str]] = set()
        self.extra_include_dirs: list[str] = [str(d.resolve()) for d in (include_dirs or [])]

    def compile(self, prep: _PreparedSubmap) -> list[str]:
        if prep.cleaned_xml_path is not None:
            if not import_ipxact_into_compiler(
                self.rdlc,
                prep.cleaned_xml_path,
                expected_type_name=prep.top_name,
                loc=SourceLoc(file=str(prep.source_path), row=1),
                import_chain=prep.import_chain,
                bag=self.bag,
            ):
                raise RDLCompileError("IP-XACT import failed")
            self.units.append(prep)
            return [prep.top_name]

        assert prep.rdl_path is not None
        path = prep.rdl_path.resolve()
        if path in self.definitions:
            return self.definitions[path]
        if prep.source_type == "RAL":
            key = (prep.source_path.resolve(), prep.top_name)
            if key in self.ral_types:
                return [prep.top_name]
            self.ral_types.add(key)

        before = set(self.rdlc.root.comp_defs)
        info = self.rdlc.compile_file(str(path), incl_search_paths=[str(prep.source_path.parent), *self.extra_include_dirs])
        names = [
            name for name, comp in self.rdlc.root.comp_defs.items() if name not in before and isinstance(comp, Addrmap)
        ]
        prep.preprocessed = info.preprocessed_text
        prep.all_top_names = list(names)
        self.definitions[path] = names
        self.units.append(prep)
        return names


def _probe_rdl_addrmaps(src_path: Path, extra_include_dirs: list[str] | None = None) -> list[str] | None:
    """Compile an external .rdl in an isolated compiler to list its top-level Addrmap names without mutating main compiler."""
    tmp_bag = DiagnosticBag()
    tmp_rdlc = make_compiler(tmp_bag, SourceMap())
    try:
        tmp_rdlc.compile_file(str(src_path), incl_search_paths=[str(src_path.parent), *(extra_include_dirs or [])])
    except Exception:
        return None
    return [name for name, comp in tmp_rdlc.root.comp_defs.items() if isinstance(comp, Addrmap)]


def _fmt_inst_decl(entry: MapEntry) -> str:
    dims = "".join(f"[{d}]" for d in entry.array_dims)
    parts = [f"{entry.inst_name}{dims}"]
    if entry.base_addr is not None:
        parts.append(f"@ 0x{entry.base_addr:X}")
    if entry.stride is not None:
        parts.append(f"+= 0x{entry.stride:X}")
    return " ".join(parts)


def _register_module_owner(
    module_name: str,
    src_path: Path,
    loc: SourceLoc,
    module_owners: dict[str, tuple[Path, SourceLoc]],
    bag: DiagnosticBag,
    import_chain: list[SourceLoc],
) -> bool:
    existing = module_owners.get(module_name)
    if existing is not None and existing[0] != src_path:
        bag.error(
            "E003_DUPLICATE_NAME",
            loc,
            f"不同源文件声明了相同的模块名 '{module_name}' ({src_path.name} 与 {existing[0].name})。",
            raw_value=module_name,
            related_loc=existing[1],
            hint="请修改其中一个文件的 @module 名称以避免 RDL 命名空间冲突。",
            import_chain=import_chain,
        )
        return False
    module_owners[module_name] = (src_path, loc)
    return True


def _build_map_tree(
    map_path: Path,
    cfg: AccessMapConfig,
    bag: DiagnosticBag,
    *,
    rdl_dir: Path,
    cache_dir: Path,
    source_map: SourceMap,
    defines: list[str],
    import_chain: list[SourceLoc],
    active_stack: list[Path],
    prepared_cache: dict[tuple[str, str, str | None], _PreparedSubmap],
    compiler: _MapCompiler,
    module_owners: dict[str, tuple[Path, SourceLoc]],
    env_missing_pyslang: list[bool],
    sheet_name: str | None = None,
) -> _MapContext | None:
    resolved_map = map_path.resolve()
    if resolved_map in active_stack:
        cycle_idx = active_stack.index(resolved_map)
        cycle_paths = active_stack[cycle_idx:] + [resolved_map]
        cycle_str = " -> ".join(p.name for p in cycle_paths)
        bag.error(
            "E401_CYCLIC_MAP",
            SourceLoc(file=str(resolved_map), row=1),
            f"Map 递归挂载存在循环依赖: {cycle_str}",
            import_chain=import_chain,
        )
        return None

    local_bag = DiagnosticBag()
    sheet = load_sheet(resolved_map, local_bag, sheet_name=sheet_name)
    if sheet is None:
        bag.extend_with_chain(local_bag, import_chain)
        return None
    map_ir = parse_map_sheet(sheet, local_bag)
    has_local_err = local_bag.has_errors()
    if local_bag.items:
        bag.extend_with_chain(local_bag, import_chain)
    if map_ir is None:
        return None

    owner_ok = False
    if not has_local_err:
        owner_ok = _register_module_owner(map_ir.name, resolved_map, map_ir.loc, module_owners, bag, import_chain)

    ctx = _MapContext(map_ir=map_ir, map_path=resolved_map, import_chain=list(import_chain))
    active_stack.append(resolved_map)
    err_mark = len(bag.errors)

    try:
        for entry in map_ir.entries:
            if entry.kind != "SUBMAP" or not entry.source_path:
                continue
            raw_src = entry.source_path
            src_candidate = Path(raw_src)
            if not src_candidate.is_absolute():
                src_candidate = (resolved_map.parent / src_candidate).resolve()
            else:
                src_candidate = src_candidate.resolve()

            if not src_candidate.exists() and "\\" in raw_src and not re.match(r"^[A-Za-z]:[\\/]", raw_src):
                alt_candidate = (resolved_map.parent / raw_src.replace("\\", "/")).resolve()
                if alt_candidate.exists():
                    src_candidate = alt_candidate

            if not src_candidate.exists():
                hint_msg = f"基准目录: {resolved_map.parent}"
                if re.match(r"^[A-Za-z]:[\\/]", raw_src):
                    hint_msg = "检测到 Windows 盘符绝对路径，请改用相对路径并使用正斜杠 '/'。"
                bag.error(
                    "E405_SOURCE_NOT_FOUND",
                    entry.cell_locs.get("source_path", entry.loc),
                    f"SUBMAP '{entry.inst_name}' 引用的文件不存在: {src_candidate}",
                    raw_value=entry.source_path,
                    hint=hint_msg,
                    import_chain=import_chain,
                )
                continue

            ctx.entry_sources[entry.inst_name] = src_candidate
            child_chain = list(import_chain) + [
                SourceLoc(
                    file=str(resolved_map),
                    sheet=entry.loc.sheet,
                    row=entry.loc.row,
                    col=entry.loc.col,
                    context=entry.inst_name,
                )
            ]
            cache_key = (str(src_candidate), entry.source_type, entry.top_name)

            if cache_key in prepared_cache:
                cached = prepared_cache[cache_key]
                ctx.entry_types[entry.inst_name] = cached.top_name
                if cached.map_ctx is not None:
                    ctx.sub_contexts[entry.inst_name] = cached.map_ctx
                continue

            st = entry.source_type
            if st == "XLSX":
                child_bag = DiagnosticBag()
                child_sheet = load_sheet(src_candidate, child_bag)
                if child_sheet is None:
                    bag.extend_with_chain(child_bag, child_chain)
                    continue
                ct_entry = child_sheet.header_directives.get("@type")
                ctype = ct_entry[0].lower() if ct_entry else ""
                if ctype == "map":
                    sub_ctx = _build_map_tree(
                        src_candidate,
                        cfg,
                        bag,
                        rdl_dir=rdl_dir,
                        cache_dir=cache_dir,
                        source_map=source_map,
                        defines=defines,
                        import_chain=child_chain,
                        active_stack=active_stack,
                        prepared_cache=prepared_cache,
                        compiler=compiler,
                        module_owners=module_owners,
                        env_missing_pyslang=env_missing_pyslang,
                    )
                    if sub_ctx is not None and sub_ctx.rdl_path is not None:
                        if entry.top_name and entry.top_name != sub_ctx.map_ir.name:
                            bag.error(
                                "E502_IMPORT_FAILED",
                                entry.cell_locs.get("top_name", entry.loc),
                                f"子 Map 表 '{src_candidate.name}' 的 @module 为 '{sub_ctx.map_ir.name}'，与指定 TopName '{entry.top_name}' 不匹配。",
                                raw_value=entry.top_name,
                                import_chain=import_chain,
                            )
                            continue
                        prep = _PreparedSubmap(
                            key=cache_key,
                            source_type="XLSX_MAP",
                            source_path=src_candidate,
                            top_name=sub_ctx.map_ir.name,
                            rdl_path=sub_ctx.rdl_path,
                            map_ctx=sub_ctx,
                            import_chain=child_chain,
                        )
                        prepared_cache[cache_key] = prep
                        prepared_cache[(str(src_candidate), "XLSX", sub_ctx.map_ir.name)] = prep
                        prepared_cache[(str(src_candidate), "XLSX", None)] = prep
                        compiler.compile(prep)
                        ctx.entry_types[entry.inst_name] = prep.top_name
                        ctx.sub_contexts[entry.inst_name] = sub_ctx
                elif ctype == "block":
                    block = build_block_ir_from_sheet(child_sheet, cfg, child_bag)
                    if child_bag.items:
                        bag.extend_with_chain(child_bag, child_chain)
                    if block is None or child_bag.has_errors():
                        continue
                    if entry.top_name and entry.top_name != block.name:
                        bag.error(
                            "E502_IMPORT_FAILED",
                            entry.cell_locs.get("top_name", entry.loc),
                            f"子 Block 表 '{src_candidate.name}' 的 @module 为 '{block.name}'，与指定 TopName '{entry.top_name}' 不匹配。",
                            raw_value=entry.top_name,
                            import_chain=import_chain,
                        )
                        continue
                    if not _register_module_owner(block.name, src_candidate, block.loc, module_owners, bag, child_chain):
                        continue
                    out_rdl = _safe_rdl_path(rdl_dir, block.name)
                    if out_rdl is None:
                        continue
                    emit_block_rdl(block, out_rdl, source_map=source_map, import_chain=child_chain)
                    declared_block_size = max(
                        (
                            (ch.computed_offset or 0) + (ch.computed_size or 0)
                            for ch in block.children
                            if getattr(ch, "computed_offset", None) is not None
                            and getattr(ch, "computed_size", None) is not None
                        ),
                        default=0,
                    )
                    prep = _PreparedSubmap(
                        key=cache_key,
                        source_type="XLSX_BLOCK",
                        source_path=src_candidate,
                        top_name=block.name,
                        rdl_path=out_rdl,
                        import_chain=child_chain,
                        declared_size=declared_block_size,
                    )
                    prepared_cache[cache_key] = prep
                    prepared_cache[(str(src_candidate), "XLSX", block.name)] = prep
                    prepared_cache[(str(src_candidate), "XLSX", None)] = prep
                    compiler.compile(prep)
                    ctx.entry_types[entry.inst_name] = prep.top_name
                else:
                    bag.error(
                        "E001_BAD_HEADER",
                        entry.cell_locs.get("source_path", entry.loc),
                        f"子表 '{src_candidate.name}' 的 @type='{ctype}' 无效，需为 block 或 map。",
                        import_chain=child_chain,
                    )
            elif st == "RDL":
                try:
                    rdl_text = src_candidate.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError) as exc:
                    bag.error(
                        "E502_IMPORT_FAILED",
                        entry.cell_locs.get("source_path", entry.loc),
                        f"读取 RDL 文件 '{src_candidate.name}' 失败: {exc}",
                        import_chain=child_chain,
                    )
                    continue
                source_map.register_file(src_candidate, rdl_text, import_chain=child_chain)
                # M-M4: Probe external RDL definitions before main compile so duplicate addrmaps report E003 (exit 1)
                probed = _probe_rdl_addrmaps(src_candidate, compiler.extra_include_dirs)
                if probed is not None:
                    dup_err = False
                    for def_n in probed:
                        if not _register_module_owner(
                            def_n,
                            src_candidate,
                            SourceLoc(file=str(src_candidate), row=1),
                            module_owners,
                            bag,
                            child_chain,
                        ):
                            dup_err = True
                    if dup_err:
                        continue
                prep = _PreparedSubmap(
                    key=cache_key,
                    source_type="RDL",
                    source_path=src_candidate,
                    top_name="",
                    rdl_path=src_candidate,
                    import_chain=child_chain,
                )
                addrmaps = compiler.compile(prep)
                if entry.top_name:
                    if entry.top_name not in addrmaps:
                        bag.error(
                            "E502_IMPORT_FAILED",
                            entry.cell_locs.get("top_name", entry.loc),
                            f"RDL '{src_candidate.name}' 中未找到 addrmap '{entry.top_name}'。",
                            hint=f"可选 addrmap: {', '.join(addrmaps)}。",
                            import_chain=child_chain,
                        )
                        continue
                    top_n = entry.top_name
                elif addrmaps:
                    top_n = addrmaps[-1]
                else:
                    bag.error(
                        "E502_IMPORT_FAILED",
                        entry.cell_locs.get("source_path", entry.loc),
                        f"RDL '{src_candidate.name}' 中未找到任何 addrmap 定义。",
                        import_chain=child_chain,
                    )
                    continue
                for def_n in addrmaps:
                    _register_module_owner(
                        def_n,
                        src_candidate,
                        SourceLoc(file=str(src_candidate), row=1),
                        module_owners,
                        bag,
                        child_chain,
                    )
                prep.top_name = top_n
                prepared_cache[cache_key] = prep
                prepared_cache[(str(src_candidate), "RDL", top_n)] = prep
                ctx.entry_types[entry.inst_name] = top_n
            elif st == "IPXACT":
                res = prepare_ipxact_xml(
                    src_candidate,
                    top_name=entry.top_name,
                    cache_dir=cache_dir,
                    loc=entry.loc,
                    import_chain=child_chain,
                    bag=bag,
                )
                if res is None:
                    continue
                cleaned_xml, uniq_name = res
                if not _register_module_owner(
                    uniq_name,
                    src_candidate,
                    SourceLoc(file=str(src_candidate), row=1),
                    module_owners,
                    bag,
                    child_chain,
                ):
                    continue
                prep = _PreparedSubmap(
                    key=cache_key,
                    source_type="IPXACT",
                    source_path=src_candidate,
                    top_name=uniq_name,
                    cleaned_xml_path=cleaned_xml,
                    import_chain=child_chain,
                )
                prepared_cache[cache_key] = prep
                prepared_cache[(str(src_candidate), "IPXACT", uniq_name)] = prep
                compiler.compile(prep)
                ctx.entry_types[entry.inst_name] = uniq_name
            elif st == "RAL":
                from .importers.ral_importer import import_ral_to_rdl

                res_ral = import_ral_to_rdl(
                    src_candidate,
                    top_name=entry.top_name,
                    defines=defines,
                    cache_dir=cache_dir,
                    loc=entry.loc,
                    import_chain=child_chain,
                    bag=bag,
                    source_map=source_map,
                )
                if any(d.code == "E501_PYSLANG_MISSING" for d in bag.errors):
                    env_missing_pyslang.append(True)
                    continue
                if res_ral is None:
                    continue
                ral_rdl_path, ral_top_name = res_ral
                if not _register_module_owner(ral_top_name, src_candidate, SourceLoc(file=str(src_candidate), row=1), module_owners, bag, child_chain):
                    continue
                prep = _PreparedSubmap(
                    key=cache_key,
                    source_type="RAL",
                    source_path=src_candidate,
                    top_name=ral_top_name,
                    rdl_path=ral_rdl_path,
                    import_chain=child_chain,
                )
                prepared_cache[cache_key] = prep
                prepared_cache[(str(src_candidate), "RAL", ral_top_name)] = prep
                compiler.compile(prep)
                ctx.entry_types[entry.inst_name] = ral_top_name
    finally:
        active_stack.pop()

    # Emit this map's .rdl
    tmpl_items: list[dict[str, Any]] = []
    for entry in map_ir.entries:
        if entry.kind == "SUBMAP":
            tname = ctx.entry_types.get(entry.inst_name)
            if not tname:
                continue
            tmpl_items.append(
                {
                    "loc": entry.loc,
                    "kind": "SUBMAP",
                    "inst_name": entry.inst_name,
                    "type_name": tname,
                    "inst_decl": _fmt_inst_decl(entry),
                    "desc": entry.desc,
                }
            )
        else:
            n_elems = math.prod(entry.array_dims) if entry.array_dims else 1
            if entry.array_dims and entry.stride is not None:
                elem_bytes = entry.stride
            else:
                elem_bytes = max(1, entry.window_size // n_elems)
            if elem_bytes % 4 == 0 and ((entry.base_addr or 0) % 4 == 0):
                memwidth = 32
                mementries = max(1, elem_bytes // 4)
            else:
                memwidth = 8
                mementries = max(1, elem_bytes)
            tmpl_items.append(
                {
                    "loc": entry.loc,
                    "kind": entry.kind,
                    "inst_name": entry.inst_name,
                    "mementries": mementries,
                    "memwidth": memwidth,
                    "inst_decl": _fmt_inst_decl(entry),
                    "desc": entry.desc,
                }
            )

    # Check for SystemRDL lexical shadowing: any entry inst_name == addrmap type_name used in same map
    used_type_names = set(ctx.entry_types.values())
    shadow_err = False
    for entry in map_ir.entries:
        if entry.inst_name in used_type_names:
            bag.error(
                "E003_DUPLICATE_NAME",
                entry.cell_locs.get("inst_name", entry.loc),
                f"{entry.kind} 实例名 '{entry.inst_name}' 与当前 Map 中引用的 addrmap 类型名重名，会触发 SystemRDL 作用域遮蔽。",
                raw_value=entry.inst_name,
                hint=f"请为实例名添加前缀，例如 'u_{entry.inst_name}'。",
                import_chain=import_chain,
            )
            shadow_err = True

    # H01: Do NOT emit this map's .rdl when local or child errors exist or module name is invalid/colliding
    if has_local_err or not owner_ok or shadow_err or len(bag.errors) > err_mark:
        return ctx
    map_rdl_path = _safe_rdl_path(rdl_dir, map_ir.name)
    if map_rdl_path is None:
        return ctx

    env = _get_jinja_env()
    tmpl = env.get_template("map.rdl.j2")
    rendered = tmpl.render(
        map_ir=map_ir,
        items=tmpl_items,
        esc=escape_rdl_str,
        src_marker=format_src_marker,
    )
    map_rdl_path.write_text(rendered, encoding="utf-8")
    source_map.register_file(map_rdl_path, rendered, import_chain=import_chain)
    ctx.rdl_path = map_rdl_path
    return ctx


def _precheck_map_overlaps_recursive(ctx: _MapContext, bag: DiagnosticBag, visited: set[int] | None = None) -> None:
    if visited is None:
        visited = set()
    if id(ctx) in visited:
        return
    visited.add(id(ctx))

    pre_placed: list[tuple[int, int, str, SourceLoc]] = []
    for entry in ctx.map_ir.entries:
        start = entry.base_addr or 0
        end = start + entry.window_size
        for p_start, p_end, p_name, p_loc in pre_placed:
            if start < p_end and p_start < end:
                bag.error(
                    "E404_MAP_OVERLAP",
                    entry.cell_locs.get("base_addr", entry.loc),
                    f"实例 '{entry.inst_name}' 窗口 [0x{start:08X}, 0x{end:08X}) 与 '{p_name}' [0x{p_start:08X}, 0x{p_end:08X}) 重叠。",
                    raw_value=f"0x{entry.base_addr:X}" if entry.base_addr is not None else None,
                    related_loc=p_loc,
                    hint=f"将 '{entry.inst_name}' 的 BaseAddr 调整至 >= 0x{p_end:X}。",
                    import_chain=ctx.import_chain,
                )
                break
        pre_placed.append((start, end, entry.inst_name, entry.loc))

    for sub_ctx in ctx.sub_contexts.values():
        _precheck_map_overlaps_recursive(sub_ctx, bag, visited)


def _precheck_leaf_budgets_recursive(
    ctx: _MapContext,
    rdlc: Any,
    bag: DiagnosticBag,
    leaf_size_cache: dict[str, int],
    leaf_declared_sizes: dict[str, int] | None = None,
    map_span_cache: dict[int, tuple[int, int]] | None = None,
) -> tuple[bool, int, int]:
    """Unconditionally check all leaf & child-Map budgets bottom-up before top elaborate.
    Returns (ok, actual_span_bytes, declared_span_bytes). Never calls rdlc.elaborate on child Map nodes.
    """
    if map_span_cache is None:
        map_span_cache = {}
    if id(ctx) in map_span_cache:
        act_s, dec_s = map_span_cache[id(ctx)]
        return True, act_s, dec_s

    decl_map = leaf_declared_sizes or {}
    actual_span = 0
    declared_span = 0
    for entry in ctx.map_ir.entries:
        n_elems = math.prod(entry.array_dims) if entry.array_dims else 1
        base = entry.base_addr or 0

        if entry.kind == "SUBMAP":
            sub_ctx = ctx.sub_contexts.get(entry.inst_name)
            if sub_ctx is not None:
                ok, actual_single, child_declared = _precheck_leaf_budgets_recursive(
                    sub_ctx, rdlc, bag, leaf_size_cache, decl_map, map_span_cache
                )
                if not ok:
                    return False, 0, 0
                required_single = max(actual_single, child_declared)
            else:
                tname = ctx.entry_types.get(entry.inst_name)
                if not tname:
                    continue
                if tname not in leaf_size_cache:
                    mark = len(bag.items)
                    try:
                        sub_root = rdlc.elaborate(top_def_name=tname)
                        leaf_size_cache[tname] = sub_root.top.size
                        # Roll back non-error warnings/infos so top elaborate reports them only once
                        if not any(d.level == "ERROR" for d in bag.items[mark:]):
                            del bag.items[mark:]
                    except RDLCompileError:
                        return False, 0, 0
                actual_single = leaf_size_cache[tname]
                required_single = max(actual_single, decl_map.get(tname, 0))

            if entry.array_dims and entry.stride is not None:
                actual_total = n_elems * entry.stride
                if required_single > entry.stride:
                    bag.error(
                        "E403_WINDOW_OVERFLOW",
                        entry.cell_locs.get("window_size", entry.loc),
                        f"数组 '{entry.inst_name}' 单实例所需跨度 (0x{required_single:X}) 大于 stride (0x{entry.stride:X})。",
                        hint=f"请将 stride 增大至 >= 0x{required_single:X}。",
                        import_chain=ctx.import_chain,
                    )
                if actual_total > entry.window_size:
                    bag.error(
                        "E403_WINDOW_OVERFLOW",
                        entry.cell_locs.get("window_size", entry.loc),
                        f"数组 '{entry.inst_name}' 总跨度 (0x{actual_total:X}) 超出 WindowSize (0x{entry.window_size:X})。",
                        raw_value=f"0x{entry.window_size:X}",
                        hint=f"请将 WindowSize 增大至 >= 0x{actual_total:X}。",
                        import_chain=ctx.import_chain,
                    )
            else:
                actual_total = n_elems * actual_single
                required_total = n_elems * required_single
                if required_total > entry.window_size:
                    bag.error(
                        "E403_WINDOW_OVERFLOW",
                        entry.cell_locs.get("window_size", entry.loc),
                        f"子模块 '{entry.inst_name}' 所需跨度 (0x{required_total:X}，实际节点 0x{actual_total:X}) 超出 WindowSize (0x{entry.window_size:X})。",
                        raw_value=f"0x{entry.window_size:X}",
                        hint=f"请将 WindowSize 增大至 >= 0x{required_total:X}。",
                        import_chain=ctx.import_chain,
                    )
            actual_span = max(actual_span, base + actual_total)
            declared_span = max(declared_span, base + entry.window_size)
        else:
            # MEM / RSVD
            if entry.array_dims and entry.stride is not None:
                total_span = n_elems * entry.stride
                if total_span > entry.window_size:
                    bag.error(
                        "E403_WINDOW_OVERFLOW",
                        entry.cell_locs.get("window_size", entry.loc),
                        f"{entry.kind} 数组 '{entry.inst_name}' 总跨度 (0x{total_span:X}) 超出 WindowSize (0x{entry.window_size:X})。",
                        raw_value=f"0x{entry.window_size:X}",
                        hint=f"请将 WindowSize 增大至 >= 0x{total_span:X}。",
                        import_chain=ctx.import_chain,
                    )
                actual_span = max(actual_span, base + total_span)
            else:
                actual_span = max(actual_span, base + entry.window_size)
            declared_span = max(declared_span, base + entry.window_size)

    map_span_cache[id(ctx)] = (actual_span, declared_span)
    return True, actual_span, declared_span


def _check_map_budgets_and_overlaps(
    ctx: _MapContext,
    addrmap_node: AddrmapNode,
    bag: DiagnosticBag,
    summary_rows: list[dict[str, str]],
    prefix: str = "",
) -> None:
    placed: list[tuple[int, int, str, SourceLoc]] = []
    base_abs = addrmap_node.absolute_address

    for entry in ctx.map_ir.entries:
        child_node = addrmap_node.get_child_by_name(entry.inst_name)
        if child_node is None:
            continue

        n_elems = math.prod(entry.array_dims) if entry.array_dims else 1
        actual_total = child_node.total_size
        if entry.array_dims and entry.stride is not None:
            elem_size = child_node.size
            if elem_size > entry.stride:
                bag.error(
                    "E403_WINDOW_OVERFLOW",
                    entry.cell_locs.get("window_size", entry.loc),
                    f"数组 '{entry.inst_name}' 单实例实际大小 (0x{elem_size:X}) 大于 stride (0x{entry.stride:X})。",
                    hint=f"请将 stride 增大至 >= 0x{elem_size:X}。",
                    import_chain=ctx.import_chain,
                )
            if actual_total > entry.window_size:
                bag.error(
                    "E403_WINDOW_OVERFLOW",
                    entry.cell_locs.get("window_size", entry.loc),
                    f"数组 '{entry.inst_name}' 总占用 (0x{actual_total:X}) 超出 WindowSize (0x{entry.window_size:X})。",
                    raw_value=f"0x{entry.window_size:X}",
                    hint=f"请将 WindowSize 增大至 >= 0x{actual_total:X}。",
                    import_chain=ctx.import_chain,
                )
        elif actual_total > entry.window_size:
            bag.error(
                "E403_WINDOW_OVERFLOW",
                entry.cell_locs.get("window_size", entry.loc),
                f"子模块 '{entry.inst_name}' 实际大小 (0x{actual_total:X}) 超出 WindowSize (0x{entry.window_size:X})。",
                raw_value=f"0x{entry.window_size:X}",
                hint=f"请将 WindowSize 增大至 >= 0x{actual_total:X}。",
                import_chain=ctx.import_chain,
            )

        start = base_abs + (entry.base_addr or 0)
        end = start + max(entry.window_size, actual_total)

        for p_start, p_end, p_name, p_loc in placed:
            if start < p_end and p_start < end:
                bag.error(
                    "E404_MAP_OVERLAP",
                    entry.cell_locs.get("base_addr", entry.loc),
                    f"实例 '{entry.inst_name}' 地址区间 [0x{start:08X}, 0x{end:08X}) 与 '{p_name}' [0x{p_start:08X}, 0x{p_end:08X}) 重叠。",
                    raw_value=f"0x{entry.base_addr:X}" if entry.base_addr is not None else None,
                    related_loc=p_loc,
                    hint=f"将 '{entry.inst_name}' 的 BaseAddr 调整至 >= 0x{(p_end - base_abs):X}。",
                    import_chain=ctx.import_chain,
                )
                break
        placed.append((start, end, entry.inst_name, entry.loc))

        effective_size = n_elems * child_node.size if entry.array_dims else actual_total
        util = f"{(effective_size / entry.window_size * 100):.1f}%" if entry.window_size > 0 else "N/A"
        dims_str = "".join(f"[{d}]" for d in entry.array_dims)
        hier = f"{prefix}{entry.inst_name}{dims_str}"
        src_str = str(entry.source_path) if entry.source_path else "-"
        summary_rows.append(
            {
                "hierarchy": hier,
                "instance": entry.inst_name,
                "type": ctx.entry_types.get(entry.inst_name, entry.kind),
                "start_addr": f"0x{start:08X}",
                "end_addr": f"0x{end - 1:08X}",
                "actual_size": f"0x{effective_size:X}",
                "window_size": f"0x{entry.window_size:X}",
                "utilization": util,
                "source": src_str,
                "desc": entry.desc.replace("\r\n", " ").replace("\r", " ").replace("\n", " "),
            }
        )

        # Recurse into child map context (handle both scalar and array AddrmapNode!)
        sub_ctx = ctx.sub_contexts.get(entry.inst_name)
        if sub_ctx is not None and isinstance(child_node, AddrmapNode):
            if child_node.is_array and child_node.array_dimensions:
                for idx_tuple in itertools.product(*(range(d) for d in child_node.array_dimensions)):
                    child_node.current_idx = list(idx_tuple)
                    idx_suffix = "".join(f"[{i}]" for i in idx_tuple)
                    _check_map_budgets_and_overlaps(
                        sub_ctx,
                        child_node,
                        bag,
                        summary_rows,
                        prefix=f"{prefix}{entry.inst_name}{idx_suffix}.",
                    )
                child_node.current_idx = None
            else:
                _check_map_budgets_and_overlaps(
                    sub_ctx,
                    child_node,
                    bag,
                    summary_rows,
                    prefix=f"{hier}.",
                )


def _run_map_core(
    map_path: str | Path,
    work_dir: Path,
    *,
    defines: list[str] | None,
    access_map_path: str | Path | None,
    cache_dir: Path,
    sheet_name: str | None = None,
    include_dirs: list[Path] | None = None,
) -> tuple[int, DiagnosticBag, _MapContext | None, Any, list[dict[str, str]], list[_PreparedSubmap]]:
    bag = DiagnosticBag()
    try:
        cfg = load_access_map(access_map_path)
    except Exception as exc:
        bag.error("E000_IO_ERROR", SourceLoc(file=str(access_map_path), row=1), f"加载 access_map 失败: {exc}")
        return 3, bag, None, None, [], []

    rdl_dir = work_dir / "rdl"
    rdl_dir.mkdir(parents=True, exist_ok=True)

    source_map = SourceMap()
    prepared_cache: dict[tuple[str, str, str | None], _PreparedSubmap] = {}
    compiler = _MapCompiler(bag, source_map, include_dirs=include_dirs)
    compile_order = compiler.units
    module_owners: dict[str, tuple[Path, SourceLoc]] = {}
    env_missing_pyslang: list[bool] = []

    try:
        root_ctx = _build_map_tree(
            Path(map_path),
            cfg,
            bag,
            rdl_dir=rdl_dir,
            cache_dir=cache_dir,
            source_map=source_map,
            defines=defines or [],
            import_chain=[],
            active_stack=[],
            prepared_cache=prepared_cache,
            compiler=compiler,
            module_owners=module_owners,
            env_missing_pyslang=env_missing_pyslang,
            sheet_name=sheet_name,
        )
    except RDLCompileError:
        return 2, bag, None, None, [], compile_order
    except (OSError, UnicodeError) as exc:
        bag.error("E502_IMPORT_FAILED", SourceLoc(file=str(map_path), row=1), f"读取依赖失败: {exc}")
        return 2, bag, None, None, [], compile_order
    if env_missing_pyslang:
        return 3, bag, None, None, [], compile_order

    # M23: Always run structural overlap pre-check even if some SUBMAP files were missing (E405)
    has_build_errors = bag.has_errors()
    if root_ctx is not None:
        _precheck_map_overlaps_recursive(root_ctx, bag)

    if root_ctx is None or has_build_errors:
        return 1, bag, None, None, [], compile_order

    rdlc = compiler.rdlc
    leaf_declared_sizes = {prep.top_name: prep.declared_size for prep in compile_order if prep.declared_size}

    if root_ctx.rdl_path is None:
        return 1, bag, None, None, [], compile_order

    # Unconditionally pre-check ALL leaf & child-Map budgets across the entire tree (H03)
    leaf_size_cache: dict[str, int] = {}
    ok_pre, _, _ = _precheck_leaf_budgets_recursive(
        root_ctx, rdlc, bag, leaf_size_cache, leaf_declared_sizes=leaf_declared_sizes
    )
    if not ok_pre:
        return 2, bag, None, None, [], compile_order

    if bag.has_errors():
        return 1, bag, None, None, [], compile_order

    try:
        rdlc.compile_file(str(root_ctx.rdl_path), incl_search_paths=[str(root_ctx.map_path.parent), *compiler.extra_include_dirs])
        root = rdlc.elaborate(top_def_name=root_ctx.map_ir.name)
    except RDLCompileError:
        return 2, bag, None, None, [], compile_order
    except Exception as exc:
        bag.error("E_PEAKRDL", root_ctx.map_ir.loc, f"Map 顶层 Elaborate 异常: {exc}")
        return 2, bag, None, None, [], compile_order

    summary_rows: list[dict[str, str]] = []
    _check_map_budgets_and_overlaps(root_ctx, root.top, bag, summary_rows)
    if bag.has_errors():
        exit_c = 2 if any(d.code == "E_PEAKRDL" for d in bag.errors) else 1
        return exit_c, bag, root_ctx, root, summary_rows, compile_order

    return 0, bag, root_ctx, root, summary_rows, compile_order


def _check_ipxact_mixed_mem_reg(node: AddrmapNode, bag: DiagnosticBag, loc: SourceLoc) -> None:
    dropped = find_dropped_ipxact_mems(node)
    if dropped:
        bag.warn(
            "W_IPXACT_MEM_DROPPED",
            loc,
            f"PeakRDL IP-XACT 导出限制: addrmap '{node.get_path()}' 中存储器节点 ({', '.join(dropped)}) 将不会出现在 IP-XACT XML 中。",
            hint="如需在 IP-XACT 中保留独立存储器，请将其拆分为独立顶层 addrmap。",
        )


def run_map_lint(
    map_path: str | Path,
    *,
    defines: list[str] | None = None,
    access_map_path: str | Path | None = None,
    sheet_name: str | None = None,
) -> tuple[int, DiagnosticBag]:
    """Run full recursive Map lint (cycle, missing source, budget, overlap, child blocks)."""
    with tempfile.TemporaryDirectory(prefix="csr_gen_lint_") as td:
        work = Path(td)
        code, bag, _, _, _, _ = _run_map_core(
            map_path,
            work,
            defines=defines,
            access_map_path=access_map_path,
            cache_dir=work / ".cache",
            sheet_name=sheet_name,
        )
        return code, bag


def run_map_doc(
    map_path: str | Path,
    out_dir: str | Path,
    *,
    targets: list[str],
    strict: bool = False,
    defines: list[str] | None = None,
    access_map_path: str | Path | None = None,
    cache_dir: str | Path | None = None,
    sheet_name: str | None = None,
    summary_out: dict[str, Any] | None = None,
) -> tuple[int, DiagnosticBag]:
    """Run full recursive Map pipeline with staged output commit. Returns (exit_code, bag)."""
    raw_targets = {t.strip().lower() for t in targets if t.strip()}
    if "all" in raw_targets:
        target_set = (raw_targets - {"all"}) | VALID_MAP_TARGETS
    else:
        target_set = raw_targets
    if not target_set:
        bag = DiagnosticBag()
        bag.error(
            "E000_CLI_ERROR",
            SourceLoc(file=str(map_path), row=1),
            "导出目标 --targets 不能为空。",
            hint=f"合法目标: {', '.join(sorted(VALID_MAP_TARGETS))}, all。",
        )
        return 3, bag
    unknown_targets = sorted(target_set - VALID_MAP_TARGETS)
    if unknown_targets:
        bag = DiagnosticBag()
        bag.error(
            "E000_CLI_ERROR",
            SourceLoc(file=str(map_path), row=1),
            f"不支持的导出目标: {', '.join(unknown_targets)}。",
            hint=f"合法目标: {', '.join(sorted(VALID_MAP_TARGETS))}, all。",
        )
        return 3, bag

    out = Path(out_dir)
    if out.exists() and not out.is_dir():
        bag = DiagnosticBag()
        bag.error(
            "E000_IO_ERROR",
            SourceLoc(file=str(out), row=1),
            f"输出目录路径已存在且不是目录: {out}",
        )
        return 3, bag

    eff_cache = Path(cache_dir) if cache_dir is not None else (out / ".cache")

    with tempfile.TemporaryDirectory(prefix="csr_gen_map_stage_") as td:
        stage = Path(td)
        # M-H2: Stage cache operations inside temp dir so out_dir is untouched on any error or --strict abort
        stage_cache = stage / ".cache"
        if eff_cache.is_dir() and not eff_cache.is_symlink():
            try:
                shutil.copytree(
                    eff_cache, stage_cache, dirs_exist_ok=True,
                    ignore=lambda directory, names: [n for n in names if (Path(directory) / n).is_symlink()],
                )
            except OSError:
                pass
        code, bag, root_ctx, root, summary_rows, compile_order = _run_map_core(
            map_path,
            stage,
            defines=defines,
            access_map_path=access_map_path,
            cache_dir=stage_cache,
            sheet_name=sheet_name,
        )
        if code != 0 or root_ctx is None or root is None:
            return code, bag

        try:
            if "html" in target_set:
                export_html(root, stage / "html")
            if "summary" in target_set:
                env = _get_jinja_env()
                md_text = env.get_template("addr_summary.md.j2").render(
                    module_name=root_ctx.map_ir.name,
                    rows=summary_rows,
                    esc_md=_escape_md_cell,
                    esc_md_code=_escape_md_code,
                )
                (stage / f"{root_ctx.map_ir.name}_addr_map.md").write_text(md_text, encoding="utf-8")
                csv_path = stage / f"{root_ctx.map_ir.name}_addr_map.csv"
                with csv_path.open("w", newline="", encoding="utf-8") as fh:
                    writer = csv.writer(fh)
                    writer.writerow([hdr for hdr, _ in _SUMMARY_CSV_COLUMNS])
                    for r in summary_rows:
                        writer.writerow([r[key] for _, key in _SUMMARY_CSV_COLUMNS])
            if "cheader" in target_set:
                ch_dir = stage / "cheader"
                ch_dir.mkdir(parents=True, exist_ok=True)
                CHeaderExporter().export(root, str(ch_dir / f"{root_ctx.map_ir.name}.h"))
            if "uvm" in target_set:
                uvm_dir = stage / "uvm"
                uvm_dir.mkdir(parents=True, exist_ok=True)
                UVMExporter().export(root, str(uvm_dir / f"{root_ctx.map_ir.name}_ral.sv"), reuse_class_definitions=True)
            if "ipxact" in target_set:
                _check_ipxact_mixed_mem_reg(root.top, bag, root_ctx.map_ir.loc)
                ix_dir = stage / "ipxact"
                ix_dir.mkdir(parents=True, exist_ok=True)
                IPXACTExporter().export(root, str(ix_dir / f"{root_ctx.map_ir.name}.xml"))
            if "rdl" in target_set:
                # M18: Copy external RDL/RAL sources and write manifest.json into staged rdl/
                stage_rdl = stage / "rdl"
                manifest_entries: list[dict[str, Any]] = []
                for prep in compile_order:
                    entry_info: dict[str, Any] = {
                        "source_type": prep.source_type,
                        "top_name": prep.top_name,
                        "source": str(prep.source_path),
                    }
                    if len(prep.all_top_names) > 1:
                        entry_info["top_names"] = list(prep.all_top_names)
                    if prep.preprocessed is not None:
                        dst = _safe_rdl_path(stage_rdl, prep.top_name)
                        if dst is None:
                            raise ValueError(f"无效的 RDL 输出名称 {prep.top_name!r}")
                        # 3.5: Preserve readable comments/formatting on plain generated XLSX/RAL RDL without directives
                        orig_text: str | None = None
                        if prep.source_type in ("XLSX_BLOCK", "XLSX_MAP", "RAL") and prep.rdl_path is not None and prep.rdl_path.is_file():
                            candidate_text = prep.rdl_path.read_text(encoding="utf-8")
                            if not re.search(r"^\s*`(?:include|define|ifdef|ifndef)\b", candidate_text, flags=re.M):
                                orig_text = candidate_text
                        if orig_text is not None:
                            if prep.rdl_path.resolve() != dst.resolve():
                                dst.write_text(orig_text, encoding="utf-8")
                        else:
                            # Embed includes after preprocessing, independent of source paths.
                            dst.write_text(prep.preprocessed, encoding="utf-8")
                        entry_info["rdl_file"] = dst.name
                    elif prep.cleaned_xml_path is not None and prep.cleaned_xml_path.exists():
                        dst_name = prep.cleaned_xml_path.name
                        shutil.copy2(prep.cleaned_xml_path, stage_rdl / dst_name)
                        entry_info["ipxact_file"] = dst_name
                    manifest_entries.append(entry_info)
                manifest_entries.append(
                    {
                        "source_type": "TOP_MAP",
                        "top_name": root_ctx.map_ir.name,
                        "source": str(root_ctx.map_path),
                        "rdl_file": f"{root_ctx.map_ir.name}.rdl",
                    }
                )
                (stage_rdl / "manifest.json").write_text(
                    json.dumps({"top": root_ctx.map_ir.name, "compile_order": manifest_entries}, indent=2, ensure_ascii=False),
                    encoding="utf-8",
                )
        except RDLCompileError:
            return 2, bag
        except Exception as exc:
            bag.error("E_PEAKRDL", root_ctx.map_ir.loc, f"Map 导出异常: {exc}")
            return 2, bag

        if strict and bag.has_warnings():
            return 1, bag
        try:
            # Archive root Map Excel and all referenced local spec inputs into out/spec/
            spec_dir = stage / "spec"
            spec_dir.mkdir(parents=True, exist_ok=True)
            root_base = root_ctx.map_path.resolve().parent
            seen_specs: set[Path] = set()

            def _archive_spec_file(fp: Path) -> None:
                rp = fp.resolve()
                if rp in seen_specs or not rp.is_file():
                    return
                seen_specs.add(rp)
                try:
                    rel_p = rp.relative_to(root_base)
                except ValueError:
                    tag = hashlib.sha256(str(rp).encode("utf-8")).hexdigest()[:6]
                    rel_p = Path("_external") / f"{tag}_{rp.name}"
                dst_p = spec_dir / rel_p
                dst_p.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(rp, dst_p)

            def _collect_ctx_specs(c: _MapContext, visited_c: set[int]) -> None:
                if id(c) in visited_c:
                    return
                visited_c.add(id(c))
                _archive_spec_file(c.map_path)
                for sp in c.entry_sources.values():
                    _archive_spec_file(sp)
                for sc in c.sub_contexts.values():
                    _collect_ctx_specs(sc, visited_c)

            _collect_ctx_specs(root_ctx, set())
            publish_outputs(stage, out, target_set, spec=True, cache_dir=eff_cache)
        except OSError as exc:
            bag.error("E000_IO_ERROR", SourceLoc(file=str(out), row=1), f"写入输出目录失败: {exc}")
            return 3, bag

        if summary_out is not None:
            artifacts: list[str] = [str(out / "spec" / root_ctx.map_path.name)]
            if "html" in target_set:
                artifacts.append(str(out / "html" / "index.html"))
            if "summary" in target_set:
                artifacts.append(str(out / f"{root_ctx.map_ir.name}_addr_map.md"))
            if "rdl" in target_set:
                artifacts.append(str(out / "rdl" / f"{root_ctx.map_ir.name}.rdl"))
            if "cheader" in target_set:
                artifacts.append(str(out / "cheader" / f"{root_ctx.map_ir.name}.h"))
            if "uvm" in target_set:
                artifacts.append(str(out / "uvm" / f"{root_ctx.map_ir.name}_ral.sv"))
            if "ipxact" in target_set:
                artifacts.append(str(out / "ipxact" / f"{root_ctx.map_ir.name}.xml"))
            summary_out.update(
                {
                    "module": root_ctx.map_ir.name,
                    "entries": len(summary_rows),
                    "size": root.top.size,
                    "targets": sorted(target_set),
                    "artifacts": artifacts,
                }
            )

    return 0, bag
