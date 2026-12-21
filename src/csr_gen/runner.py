from __future__ import annotations

import hashlib
import shutil
import tempfile
from pathlib import Path
from typing import Any

from peakrdl_cheader.exporter import CHeaderExporter
from peakrdl_ipxact import IPXACTExporter
from peakrdl_regblock import RegblockExporter
from peakrdl_regblock.cpuif.apb3 import APB3_Cpuif, APB3_Cpuif_flattened
from peakrdl_regblock.cpuif.apb4 import APB4_Cpuif, APB4_Cpuif_flattened
from peakrdl_regblock.cpuif.avalon import Avalon_Cpuif, Avalon_Cpuif_flattened
from peakrdl_regblock.cpuif.axi4lite import AXI4Lite_Cpuif, AXI4Lite_Cpuif_flattened
from peakrdl_regblock.cpuif.obi import OBI_Cpuif, OBI_Cpuif_flattened
from peakrdl_regblock.cpuif.passthrough import PassthroughCpuif
from peakrdl_regblock.cpuif.wishbone import Wishbone_Cpuif, Wishbone_Cpuif_flattened
from peakrdl_regblock.udps import ALL_UDPS
from peakrdl_uvm import UVMExporter
from systemrdl import RDLCompileError, RDLCompiler

from .block_parser import parse_block_sheet
from .config import AccessMapConfig, load_access_map
from .diagnostics import DiagnosticBag, SourceLoc, SourceMap, TraceableMessagePrinter
from .emitter import emit_block_rdl
from .expander import expand_block
from .loader import SheetData, load_sheet
from .models import BlockIR
from .offline_html import export_html
from .publish import publish_outputs
from .validator import validate_block

VALID_BLOCK_TARGETS = frozenset({"rdl", "rtl", "html", "cheader", "uvm", "ipxact"})

CPUIF_MAP: dict[str, type[Any]] = {
    "apb4-flat": APB4_Cpuif_flattened,
    "apb3-flat": APB3_Cpuif_flattened,
    "axi4-lite-flat": AXI4Lite_Cpuif_flattened,
    "avalon-flat": Avalon_Cpuif_flattened,
    "obi-flat": OBI_Cpuif_flattened,
    "wishbone-flat": Wishbone_Cpuif_flattened,
    "apb4": APB4_Cpuif,
    "apb3": APB3_Cpuif,
    "axi4-lite": AXI4Lite_Cpuif,
    "avalon": Avalon_Cpuif,
    "obi": OBI_Cpuif,
    "wishbone": Wishbone_Cpuif,
    "passthrough": PassthroughCpuif,
}


def make_compiler(bag: DiagnosticBag, source_map: SourceMap) -> RDLCompiler:
    printer = TraceableMessagePrinter(bag, source_map)
    rdlc = RDLCompiler(message_printer=printer)
    for udp in ALL_UDPS:
        rdlc.register_udp(udp, soft=False)
    return rdlc


def find_dropped_ipxact_mems(top: Any) -> list[str]:
    """Match peakrdl-ipxact's exact explode rule to find all MemNodes that will be dropped."""
    from systemrdl.node import AddrmapNode as RdlAddrmapNode
    from systemrdl.node import MemNode as RdlMemNode
    from systemrdl.node import RegfileNode as RdlRegfileNode

    children = list(top.children())
    explode = bool(children) and all(
        isinstance(c, (RdlAddrmapNode, RdlMemNode)) and not c.is_array for c in children
    )
    dropped: list[str] = []

    def walk(node: Any, allow_top_mem: bool) -> None:
        for ch in node.children():
            if isinstance(ch, RdlMemNode):
                if not allow_top_mem:
                    dropped.append(ch.get_path())
            elif isinstance(ch, (RdlAddrmapNode, RdlRegfileNode)):
                walk(ch, False)

    walk(top, explode)
    return dropped


def build_block_ir_from_sheet(
    sheet: SheetData,
    cfg: AccessMapConfig,
    bag: DiagnosticBag,
    *,
    cpuif_override: str | None = None,
) -> BlockIR | None:
    block = parse_block_sheet(sheet, cfg, bag, cpuif_override=cpuif_override)
    if block is None:
        return None
    expand_block(block, cfg, bag)
    validate_block(block, cfg, bag)
    return block


def run_block_lint(
    sheet: SheetData,
    cfg: AccessMapConfig,
    bag: DiagnosticBag,
    src_dir: str | Path,
) -> int:
    """Validate Block sheet through IR expansion, validator, RDL emission, and PeakRDL compile/elaborate."""
    block = build_block_ir_from_sheet(sheet, cfg, bag)
    if block is None or bag.has_errors():
        return 1
    with tempfile.TemporaryDirectory(prefix="csr_gen_lint_") as stage_td:
        rdl_path = Path(stage_td) / f"{block.name}.rdl"
        source_map = SourceMap()
        emit_block_rdl(block, rdl_path, source_map=source_map)
        rdlc = make_compiler(bag, source_map)
        try:
            rdlc.compile_file(str(rdl_path), incl_search_paths=[str(Path(src_dir).resolve())])
            rdlc.elaborate(top_def_name=block.name)
        except RDLCompileError:
            return 2
        except Exception as exc:
            bag.error("E_PEAKRDL", block.loc, f"PeakRDL 编译/Elaborate 异常: {exc}")
            return 2
    return 0


def build_block_ir(
    xlsx_path: str | Path,
    cfg: AccessMapConfig,
    bag: DiagnosticBag,
    *,
    cpuif_override: str | None = None,
    sheet_name: str | None = None,
) -> BlockIR | None:
    sheet = load_sheet(xlsx_path, bag, sheet_name=sheet_name)
    if sheet is None:
        return None
    return build_block_ir_from_sheet(sheet, cfg, bag, cpuif_override=cpuif_override)


def run_block_gen(
    xlsx_path: str | Path,
    out_dir: str | Path,
    *,
    targets: list[str],
    strict: bool = False,
    cpuif_override: str | None = None,
    err_if_bad_addr_override: bool | None = None,
    err_if_bad_rw_override: bool | None = None,
    access_map_path: str | Path | None = None,
    sheet_name: str | None = None,
    summary_out: dict[str, Any] | None = None,
) -> tuple[int, DiagnosticBag, list[str]]:
    """Run full Block pipeline. Returns (exit_code, bag, stat_assign_hints)."""
    bag = DiagnosticBag()

    raw_targets = {t.strip().lower() for t in targets if t.strip()}
    if "all" in raw_targets:
        target_set = (raw_targets - {"all"}) | VALID_BLOCK_TARGETS
    else:
        target_set = raw_targets
    if not target_set:
        bag.error(
            "E000_CLI_ERROR",
            SourceLoc(file=str(xlsx_path), row=1),
            "导出目标 --targets 不能为空。",
            hint=f"合法目标: {', '.join(sorted(VALID_BLOCK_TARGETS))}, all。",
        )
        return 3, bag, []
    unknown_targets = sorted(target_set - VALID_BLOCK_TARGETS)
    if unknown_targets:
        bag.error(
            "E000_CLI_ERROR",
            SourceLoc(file=str(xlsx_path), row=1),
            f"不支持的导出目标: {', '.join(unknown_targets)}。",
            hint=f"合法目标: {', '.join(sorted(VALID_BLOCK_TARGETS))}, all。",
        )
        return 3, bag, []

    if cpuif_override is not None and cpuif_override.strip().lower() not in CPUIF_MAP:
        bag.error(
            "E000_CLI_ERROR",
            SourceLoc(file=str(xlsx_path), row=1),
            f"不支持的 CPUIF '{cpuif_override}'。",
            raw_value=cpuif_override,
            hint=f"合法值: {', '.join(CPUIF_MAP.keys())}。",
        )
        return 3, bag, []

    try:
        cfg = load_access_map(access_map_path)
    except Exception as exc:
        bag.error("E000_IO_ERROR", SourceLoc(file=str(access_map_path), row=1), f"加载 access_map 失败: {exc}")
        return 3, bag, []

    block = build_block_ir(xlsx_path, cfg, bag, cpuif_override=cpuif_override, sheet_name=sheet_name)
    if block is None or bag.has_errors():
        return 1, bag, []

    out = Path(out_dir)
    if out.exists() and not out.is_dir():
        bag.error(
            "E000_IO_ERROR",
            SourceLoc(file=str(out), row=1),
            f"输出路径 '{out}' 已存在且不是目录。",
        )
        return 3, bag, []

    eff_cpuif = (cpuif_override.strip() if cpuif_override is not None else block.cpuif).lower()
    if eff_cpuif not in CPUIF_MAP:
        bag.error(
            "E000_CLI_ERROR",
            block.loc,
            f"不支持的 CPUIF '{eff_cpuif}'。",
            hint=f"合法值: {', '.join(CPUIF_MAP.keys())}。",
        )
        return 3, bag, block.stat_assign_hints

    eff_bad_addr = block.err_if_bad_addr if err_if_bad_addr_override is None else err_if_bad_addr_override
    eff_bad_rw = block.err_if_bad_rw if err_if_bad_rw_override is None else err_if_bad_rw_override

    # Stage all artifacts in a temporary directory and commit atomically on success (H01 / M17)
    with tempfile.TemporaryDirectory(prefix="csr_gen_stage_") as stage_td:
        stage = Path(stage_td)
        rdl_dir = stage / "rdl"
        rdl_dir.mkdir(parents=True, exist_ok=True)
        rdl_path = rdl_dir / f"{block.name}.rdl"

        source_map = SourceMap()
        emit_block_rdl(block, rdl_path, source_map=source_map)

        rdlc = make_compiler(bag, source_map)
        src_dir = str(Path(xlsx_path).resolve().parent)
        try:
            comp_info = rdlc.compile_file(str(rdl_path), incl_search_paths=[src_dir])
            root = rdlc.elaborate(top_def_name=block.name)
        except RDLCompileError:
            return 2, bag, block.stat_assign_hints
        except Exception as exc:
            bag.error("E_PEAKRDL", block.loc, f"PeakRDL 编译/Elaborate 异常: {exc}")
            return 2, bag, block.stat_assign_hints

        # M-M8: Make published block RDL self-contained when INCLUDE directives were used
        if "rdl" in target_set and block.includes and getattr(comp_info, "preprocessed_text", None):
            rdl_path.write_text(comp_info.preprocessed_text, encoding="utf-8")

        try:
            if "rtl" in target_set:
                rtl_dir = stage / "rtl"
                rtl_dir.mkdir(parents=True, exist_ok=True)
                exp = RegblockExporter()
                exp.export(
                    root,
                    str(rtl_dir),
                    cpuif_cls=CPUIF_MAP[eff_cpuif],
                    err_if_bad_addr=eff_bad_addr,
                    err_if_bad_rw=eff_bad_rw,
                    retime_read_response=False,
                    generate_hwif_report=True,
                    module_name=block.name,
                )
            if "html" in target_set:
                export_html(root, stage / "html")
            if "cheader" in target_set:
                ch_dir = stage / "cheader"
                ch_dir.mkdir(parents=True, exist_ok=True)
                CHeaderExporter().export(root, str(ch_dir / f"{block.name}.h"))
            if "uvm" in target_set:
                uvm_dir = stage / "uvm"
                uvm_dir.mkdir(parents=True, exist_ok=True)
                UVMExporter().export(root, str(uvm_dir / f"{block.name}_ral.sv"), reuse_class_definitions=True)
            if "ipxact" in target_set:
                dropped_mems = find_dropped_ipxact_mems(root.top)
                if dropped_mems:
                    bag.warn(
                        "W_IPXACT_MEM_DROPPED",
                        block.loc,
                        f"PeakRDL IP-XACT 导出限制: addrmap '{block.name}' 中存储器节点 ({', '.join(dropped_mems)}) 将不会出现在 IP-XACT XML 中。",
                        hint="如需在 IP-XACT 中保留独立存储器，请将其拆分为独立 addrmap 或在 Map 层单独挂载。",
                    )
                ix_dir = stage / "ipxact"
                ix_dir.mkdir(parents=True, exist_ok=True)
                IPXACTExporter().export(root, str(ix_dir / f"{block.name}.xml"))
        except RDLCompileError:
            return 2, bag, block.stat_assign_hints
        except Exception as exc:
            bag.error("E_PEAKRDL", block.loc, f"PeakRDL 后端导出异常: {exc}")
            return 2, bag, block.stat_assign_hints

        if strict and bag.has_warnings():
            return 1, bag, block.stat_assign_hints
        try:
            hints_name = f"{block.name}_integration_hints.txt"
            if block.stat_assign_hints:
                (stage / hints_name).write_text("\n".join(block.stat_assign_hints) + "\n", encoding="utf-8")
            # Archive input spec (.xlsx and any local INCLUDE files) into out/spec/
            spec_dir = stage / "spec"
            spec_dir.mkdir(parents=True, exist_ok=True)
            src_xlsx = Path(xlsx_path).resolve()
            shutil.copy2(src_xlsx, spec_dir / src_xlsx.name)
            for _inc_loc, inc_raw in block.includes:
                inc_p = (src_xlsx.parent / inc_raw).resolve()
                if not inc_p.is_file() and "\\" in inc_raw:
                    alt_inc = (src_xlsx.parent / inc_raw.replace("\\", "/")).resolve()
                    if alt_inc.is_file():
                        inc_p = alt_inc
                if inc_p.is_file():
                    try:
                        rel_inc = inc_p.relative_to(src_xlsx.parent)
                    except ValueError:
                        tag = hashlib.sha256(str(inc_p).encode("utf-8")).hexdigest()[:6]
                        rel_inc = Path("_external") / f"{tag}_{inc_p.name}"
                    dst_inc = spec_dir / rel_inc
                    dst_inc.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(inc_p, dst_inc)
            publish_outputs(stage, out, target_set, hints=True, spec=True)
        except OSError as exc:
            bag.error("E000_IO_ERROR", SourceLoc(file=str(out), row=1), f"写入输出目录失败: {exc}")
            return 3, bag, block.stat_assign_hints

        if summary_out is not None:
            from systemrdl.node import RegNode as RdlRegNode

            reg_count = sum(1 for n in root.top.descendants() if isinstance(n, RdlRegNode))
            artifacts: list[str] = [str(out / "spec" / Path(xlsx_path).name)]
            if "rdl" in target_set:
                artifacts.append(str(out / "rdl" / f"{block.name}.rdl"))
            if "rtl" in target_set:
                artifacts.append(str(out / "rtl" / f"{block.name}.sv"))
            if "html" in target_set:
                artifacts.append(str(out / "html" / "index.html"))
            if "cheader" in target_set:
                artifacts.append(str(out / "cheader" / f"{block.name}.h"))
            if "uvm" in target_set:
                artifacts.append(str(out / "uvm" / f"{block.name}_ral.sv"))
            if "ipxact" in target_set:
                artifacts.append(str(out / "ipxact" / f"{block.name}.xml"))
            summary_out.update(
                {
                    "module": block.name,
                    "regs": reg_count,
                    "size": root.top.size,
                    "targets": sorted(target_set),
                    "artifacts": artifacts,
                }
            )

    return 0, bag, block.stat_assign_hints
