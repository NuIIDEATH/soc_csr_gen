from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import click

from . import __version__
from .block_parser import VALID_CPUIFS
from .config import load_access_map
from .diagnostics import DiagnosticBag, SourceLoc
from .loader import load_sheet
from .runner import run_block_gen, run_block_lint
from .template_gen import generate_block_template, generate_map_template


def _emit_diags(bag: DiagnosticBag, diag_format: str) -> None:
    if diag_format == "json":
        click.echo(bag.format_json(), err=False)
        return
    if not bag.items:
        return
    click.echo(bag.format_text(), err=True)


def _missing_file_exit(path: Path, diag_format: str) -> None:
    bag = DiagnosticBag()
    msg = f"输入路径是目录而非文件: {path}" if path.is_dir() else f"文件不存在: {path}"
    bag.error("E405_SOURCE_NOT_FOUND", SourceLoc(file=str(path), row=1), msg)
    _emit_diags(bag, diag_format)
    sys.exit(3)


def _parse_bool_opt(val: str | None) -> bool | None:
    if val is None:
        return None
    low = val.strip().lower()
    if low in ("true", "1", "yes"):
        return True
    if low in ("false", "0", "no"):
        return False
    raise click.BadParameter("必须是 true/false/1/0/yes/no")


def _detect_json_flag(args: list[str]) -> bool:
    for idx, a in enumerate(args):
        if a == "--diag-format" and idx + 1 < len(args) and args[idx + 1].lower() == "json":
            return True
        if a.lower() == "--diag-format=json":
            return True
    return False


class _CSRGenGroup(click.Group):
    """Unified CLI error handler: parameter/usage errors exit with code 3 and honor --diag-format json."""

    def main(self, args: list[str] | None = None, standalone_mode: bool = True, **extra: Any) -> Any:
        raw_args = list(args) if args is not None else sys.argv[1:]
        want_json = _detect_json_flag(raw_args)
        try:
            return super().main(args=raw_args, standalone_mode=False, **extra)
        except click.ClickException as exc:
            if want_json:
                bag = DiagnosticBag()
                bag.error("E000_CLI_ERROR", SourceLoc(file="<cli>", row=1), exc.format_message())
                click.echo(bag.format_json(), err=False)
            else:
                exc.show()
            if standalone_mode:
                sys.exit(3)
            return 3
        except click.exceptions.Exit as exc:
            if standalone_mode:
                sys.exit(exc.exit_code)
            return exc.exit_code
        except SystemExit as exc:
            if standalone_mode:
                raise
            return exc.code


@click.group(cls=_CSRGenGroup)
@click.version_option(__version__, prog_name="csr_gen")
def main() -> None:
    """csr_gen: Excel -> SystemRDL 2.0 -> PeakRDL 自动化 CSR 工具。"""


@main.command("ref")
@click.option("--access-map", type=click.Path(path_type=Path), default=None, help="自定义 access_map.yaml 覆写")
@click.option("--diag-format", type=click.Choice(["text", "json"]), default="text", help="诊断输出格式")
def cmd_ref(access_map: Path | None, diag_format: str) -> None:
    """速查内置 Access 策略、中断边沿、Kind 别名与合法 @cpuif 清单。"""
    try:
        cfg = load_access_map(access_map)
    except Exception as exc:
        bag = DiagnosticBag()
        bag.error("E000_IO_ERROR", SourceLoc(file=str(access_map), row=1), f"加载 access_map 失败: {exc}")
        _emit_diags(bag, diag_format)
        sys.exit(3)
    if diag_format == "json":
        payload = {
            "field_access": {
                name: {
                    "desc": spec.desc,
                    "reset_policy": spec.reset_policy,
                    "props": dict(spec.props),
                }
                for name, spec in cfg.field_access.items()
            },
            "intr_edge": {
                name: {
                    "intr_mod": edge.intr_mod,
                    "sticky": edge.sticky,
                }
                for name, edge in cfg.intr_edge.items()
            },
            "mem_access": {name: props.model_dump() for name, props in cfg.mem_access.items()},
            "kind_aliases": dict(cfg.kind_aliases),
            "cpuifs": list(VALID_CPUIFS),
        }
        click.echo(json.dumps(payload, indent=2, ensure_ascii=False))
        return
    click.echo("=== Access 策略 ===")
    click.echo(f"{'Access':<14} {'Reset':<10} {'Props':<36} 描述")
    for name, spec in cfg.field_access.items():
        props_s = "; ".join(f"{k}={v}" for k, v in spec.props.items())
        click.echo(f"{name:<14} {spec.reset_policy:<10} {props_s:<36} {spec.desc}")
    click.echo("\n=== INTR 边沿类型 ===")
    for name, edge in cfg.intr_edge.items():
        click.echo(f"{name:<14} sticky={str(edge.sticky).lower():<6} {edge.intr_mod}")
    click.echo("\n=== Kind 别名 ===")
    for alias, target in cfg.kind_aliases.items():
        click.echo(f"{alias:<14} -> {target}")
    click.echo("\n=== 合法 @cpuif ===")
    click.echo(", ".join(VALID_CPUIFS))


@main.command("init")
@click.argument("output", type=click.Path(path_type=Path))
@click.option("--type", "sheet_type", type=click.Choice(["block", "map"]), required=True, help="模板类型: block 或 map")
@click.option("--module", "module_name", default=None, help="显式指定表头 @module 名称")
@click.option("--with-examples", is_flag=True, help="预填示例行数据")
@click.option("--force", is_flag=True, help="允许覆盖已存在的目标文件")
@click.option("--diag-format", type=click.Choice(["text", "json"]), default="text", help="诊断输出格式")
def cmd_init(
    output: Path,
    sheet_type: str,
    module_name: str | None,
    with_examples: bool,
    force: bool,
    diag_format: str,
) -> None:
    """生成带下拉联动、自动屏蔽与默认值预填的标准 Excel 模板。"""
    try:
        if sheet_type == "block":
            path = generate_block_template(output, with_examples=with_examples, module_name=module_name, overwrite=force)
        else:
            path = generate_map_template(output, with_examples=with_examples, module_name=module_name, overwrite=force)
    except (FileExistsError, ValueError, OSError) as exc:
        bag = DiagnosticBag()
        code = "E000_CLI_ERROR" if isinstance(exc, ValueError) else "E000_IO_ERROR"
        bag.error(code, SourceLoc(file=str(output), row=1), str(exc))
        _emit_diags(bag, diag_format)
        sys.exit(3)
    if diag_format == "json":
        _emit_diags(DiagnosticBag(), "json")
    else:
        click.echo(f"已生成 {sheet_type} 模板: {path}")


@main.command("lint")
@click.argument("input_file", type=click.Path(path_type=Path))
@click.option("--sheet", "sheet_name", default=None, help="显式指定工作表名称")
@click.option("--access-map", type=click.Path(path_type=Path), default=None, help="自定义 access_map.yaml 覆写")
@click.option("-D", "defines", multiple=True, help="传递给 Map 内 RAL 解析器的宏定义 MACRO=VAL")
@click.option("--strict", is_flag=True, help="将 WARN 视为失败（退出码 1）")
@click.option("--diag-format", type=click.Choice(["text", "json"]), default="text", help="诊断输出格式")
def cmd_lint(
    input_file: Path,
    sheet_name: str | None,
    access_map: Path | None,
    defines: tuple[str, ...],
    strict: bool,
    diag_format: str,
) -> None:
    """纯静态校验（自动识别 block / map）。"""
    if not input_file.is_file():
        _missing_file_exit(input_file, diag_format)

    bag = DiagnosticBag()
    try:
        cfg = load_access_map(access_map)
    except Exception as exc:
        bag.error("E000_IO_ERROR", SourceLoc(file=str(access_map), row=1), f"加载 access_map 失败: {exc}")
        _emit_diags(bag, diag_format)
        sys.exit(3)

    sheet = load_sheet(input_file, bag, sheet_name=sheet_name)
    if sheet is None:
        _emit_diags(bag, diag_format)
        sys.exit(1)

    t_entry = sheet.header_directives.get("@type")
    sheet_type = t_entry[0].lower() if t_entry else ""
    exit_code = 0
    if sheet_type == "block":
        blk_code = run_block_lint(sheet, cfg, bag, input_file.resolve().parent)
        if blk_code != 0:
            exit_code = blk_code
        elif strict and bag.has_warnings():
            exit_code = 1
    elif sheet_type == "map":
        from .map_runner import run_map_lint

        map_code, map_bag = run_map_lint(
            input_file,
            defines=list(defines),
            access_map_path=access_map,
            sheet_name=sheet_name,
        )
        bag = map_bag
        if map_code != 0:
            exit_code = map_code
        elif strict and bag.has_warnings():
            exit_code = 1
    else:
        bag.error(
            "E001_BAD_HEADER",
            t_entry[2] if t_entry else SourceLoc(file=str(input_file), sheet=sheet.sheet, row=1, col="B"),
            f"无法识别表类型 @type='{sheet_type}'。",
            hint="合法值: block 或 map。",
        )
        exit_code = 1

    _emit_diags(bag, diag_format)
    if exit_code != 0:
        sys.exit(exit_code)
    if diag_format == "text":
        click.echo(f"PASS: {input_file} ({len(bag.warnings)} warnings)")


@main.command("gen")
@click.argument("block_file", type=click.Path(path_type=Path))
@click.option("-o", "--out-dir", type=click.Path(path_type=Path), required=True, help="输出目录")
@click.option("--sheet", "sheet_name", default=None, help="显式指定工作表名称")
@click.option("--strict", is_flag=True, help="出现告警时不发布产物，退出码 1")
@click.option("--targets", default="rdl,rtl,html,cheader,uvm", help="逗号分隔目标: rdl,rtl,html,cheader,uvm,ipxact,all")
@click.option("--cpuif", default=None, help="覆盖表头 @cpuif")
@click.option("--err-if-bad-addr", default=None, help="覆盖表头 @err_if_bad_addr (true|false|1|0|yes|no)")
@click.option("--err-if-bad-rw", default=None, help="覆盖表头 @err_if_bad_rw (true|false|1|0|yes|no)")
@click.option("--access-map", type=click.Path(path_type=Path), default=None, help="自定义 access_map.yaml 覆写")
@click.option("-q", "--quiet", is_flag=True, help="成功时不打印构建摘要")
@click.option("--diag-format", type=click.Choice(["text", "json"]), default="text", help="诊断输出格式")
def cmd_gen(
    block_file: Path,
    out_dir: Path,
    sheet_name: str | None,
    strict: bool,
    targets: str,
    cpuif: str | None,
    err_if_bad_addr: str | None,
    err_if_bad_rw: str | None,
    access_map: Path | None,
    quiet: bool,
    diag_format: str,
) -> None:
    """Block 表生成（.rdl + RTL / HTML / C Header / UVM / IP-XACT）。"""
    if not block_file.is_file():
        _missing_file_exit(block_file, diag_format)

    summary: dict[str, Any] = {}
    code, bag, stat_hints = run_block_gen(
        block_file,
        out_dir,
        strict=strict,
        targets=[t.strip() for t in targets.split(",") if t.strip()],
        cpuif_override=cpuif,
        err_if_bad_addr_override=_parse_bool_opt(err_if_bad_addr),
        err_if_bad_rw_override=_parse_bool_opt(err_if_bad_rw),
        access_map_path=access_map,
        sheet_name=sheet_name,
        summary_out=summary,
    )
    if not (quiet and diag_format == "text" and not bag.has_errors() and not bag.has_warnings()):
        _emit_diags(bag, diag_format)
    if code == 0 and diag_format == "text" and not quiet:
        if summary:
            click.echo(
                f"OK: {summary['module']} ({summary['regs']} regs, span 0x{summary['size']:X}) -> {out_dir}"
            )
            for art in summary.get("artifacts", []):
                click.echo(f"  - {art}")
        if stat_hints:
            click.echo("\n[INFO] 请在集成层补充以下 INTR stat 连线模板:")
            for line in stat_hints:
                click.echo(f"  {line}")
    sys.exit(code)


@main.command("doc")
@click.argument("map_file", type=click.Path(path_type=Path))
@click.option("-o", "--out-dir", type=click.Path(path_type=Path), required=True, help="输出目录")
@click.option("--sheet", "sheet_name", default=None, help="显式指定工作表名称")
@click.option("--cache-dir", type=click.Path(path_type=Path), default=None, help="自定义 RAL/IP-XACT 缓存目录")
@click.option("--strict", is_flag=True, help="出现告警时不发布产物，退出码 1")
@click.option("--targets", default="html,summary,rdl", help="逗号分隔目标: html,summary,rdl,cheader,uvm,ipxact,all")
@click.option("-D", "defines", multiple=True, help="传递给 RAL 解析器的宏定义 MACRO=VAL")
@click.option("--access-map", type=click.Path(path_type=Path), default=None, help="自定义 access_map.yaml 覆写")
@click.option("-q", "--quiet", is_flag=True, help="成功时不打印构建摘要")
@click.option("--diag-format", type=click.Choice(["text", "json"]), default="text", help="诊断输出格式")
def cmd_doc(
    map_file: Path,
    out_dir: Path,
    sheet_name: str | None,
    cache_dir: Path | None,
    strict: bool,
    targets: str,
    defines: tuple[str, ...],
    access_map: Path | None,
    quiet: bool,
    diag_format: str,
) -> None:
    """Map 表递归汇总（算地址、防重叠、出总网页与地址总表）。"""
    if not map_file.is_file():
        _missing_file_exit(map_file, diag_format)

    from .map_runner import run_map_doc

    summary: dict[str, Any] = {}
    code, bag = run_map_doc(
        map_file,
        out_dir,
        strict=strict,
        targets=[t.strip() for t in targets.split(",") if t.strip()],
        defines=list(defines),
        access_map_path=access_map,
        cache_dir=cache_dir,
        sheet_name=sheet_name,
        summary_out=summary,
    )
    if not (quiet and diag_format == "text" and not bag.has_errors() and not bag.has_warnings()):
        _emit_diags(bag, diag_format)
    if code == 0 and diag_format == "text" and not quiet and summary:
        click.echo(
            f"OK: {summary['module']} ({summary['entries']} entries, span 0x{summary['size']:X}) -> {out_dir}"
        )
        for art in summary.get("artifacts", []):
            click.echo(f"  - {art}")
    sys.exit(code)


@main.command("from-rdl")
@click.argument("rdl_file", type=click.Path(path_type=Path))
@click.option("-o", "--out", "out_xlsx", type=click.Path(path_type=Path), required=True, help="输出 Excel 路径 (.xlsx)")
@click.option("--top", "top_name", default=None, help="多 addrmap 时指定顶层名称")
@click.option("--module", "module_name", default=None, help="覆盖输出表头 @module 名称")
@click.option("--type", "sheet_type", type=click.Choice(["auto", "block", "map"]), default="auto", help="输出表类型: auto|block|map")
@click.option("--cpuif", default="apb4-flat", help="Block 表头默认 @cpuif")
@click.option("-I", "include_dirs", multiple=True, type=click.Path(path_type=Path), help="额外 SystemRDL include 目录")
@click.option("--access-map", type=click.Path(path_type=Path), default=None, help="自定义 access_map.yaml 覆写")
@click.option("--force", is_flag=True, help="允许覆盖已存在的目标文件")
@click.option("-q", "--quiet", is_flag=True, help="成功时不打印摘要")
@click.option("--diag-format", type=click.Choice(["text", "json"]), default="text", help="诊断输出格式")
def cmd_from_rdl(
    rdl_file: Path,
    out_xlsx: Path,
    top_name: str | None,
    module_name: str | None,
    sheet_type: str,
    cpuif: str,
    include_dirs: tuple[Path, ...],
    access_map: Path | None,
    force: bool,
    quiet: bool,
    diag_format: str,
) -> None:
    """反向解析 SystemRDL (.rdl) 为标准样式的 Block / Map Excel (.xlsx)。"""
    if not rdl_file.is_file():
        _missing_file_exit(rdl_file, diag_format)

    from .rdl_to_excel import convert_rdl_to_excel

    code, bag, summary = convert_rdl_to_excel(
        rdl_file,
        out_xlsx,
        top_name=top_name,
        module_name=module_name,
        sheet_type=sheet_type,
        cpuif=cpuif,
        include_dirs=list(include_dirs),
        access_map_path=access_map,
        overwrite=force,
    )
    if not (quiet and diag_format == "text" and not bag.has_errors() and not bag.has_warnings()):
        _emit_diags(bag, diag_format)
    if code == 0 and diag_format == "text" and not quiet and summary:
        click.echo(
            f"OK: {summary['module']} ({summary['type']}, {summary['rows']} rows) -> {summary['output']}"
        )
    sys.exit(code)


@main.command("diff")
@click.argument("old_file", type=click.Path(path_type=Path))
@click.argument("new_file", type=click.Path(path_type=Path))
@click.option("--format", "out_format", type=click.Choice(["text", "md", "json"]), default="text", help="Diff 输出格式")
@click.option("--fail-on-breaking", is_flag=True, help="存在 BREAKING 变更时返回退出码 1")
@click.option("--sheet-old", default=None, help="旧表工作表名称")
@click.option("--sheet-new", default=None, help="新表工作表名称")
@click.option("--top-old", default=None, help="旧 RDL 多 addrmap 时指定顶层名称")
@click.option("--top-new", default=None, help="新 RDL 多 addrmap 时指定顶层名称")
@click.option("-D", "defines", multiple=True, help="传递给 Map 内 RAL 解析器的宏定义 MACRO=VAL")
@click.option("-I", "include_dirs", multiple=True, type=click.Path(path_type=Path), help="额外 SystemRDL include 目录")
@click.option("--access-map", type=click.Path(path_type=Path), default=None, help="自定义 access_map.yaml 覆写")
@click.option("--diag-format", type=click.Choice(["text", "json"]), default="text", help="诊断输出格式")
def cmd_diff(
    old_file: Path,
    new_file: Path,
    out_format: str,
    fail_on_breaking: bool,
    sheet_old: str | None,
    sheet_new: str | None,
    top_old: str | None,
    top_new: str | None,
    defines: tuple[str, ...],
    include_dirs: tuple[Path, ...],
    access_map: Path | None,
    diag_format: str,
) -> None:
    """语义 ABI 变更对比（支持 .xlsx / .rdl 跨格式两两比对）。"""
    if not old_file.is_file():
        _missing_file_exit(old_file, diag_format)
    if not new_file.is_file():
        _missing_file_exit(new_file, diag_format)

    from .differ import diff_specs, format_diff_json, format_diff_md, format_diff_text

    code, bag, items = diff_specs(
        old_file,
        new_file,
        sheet_old=sheet_old,
        sheet_new=sheet_new,
        top_old=top_old,
        top_new=top_new,
        defines=list(defines),
        access_map_path=access_map,
        include_dirs=list(include_dirs),
    )
    if code != 0:
        _emit_diags(bag, diag_format)
        sys.exit(code)

    if out_format == "json":
        click.echo(format_diff_json(items))
    elif out_format == "md":
        click.echo(format_diff_md(items), nl=False)
    else:
        click.echo(format_diff_text(items))

    if fail_on_breaking and any(it.severity == "BREAKING" for it in items):
        sys.exit(1)


@main.command("textconv")
@click.argument("xlsx_file", type=click.Path(path_type=Path))
@click.option("--sheet", "sheet_name", default=None, help="显式指定工作表名称")
def cmd_textconv(xlsx_file: Path, sheet_name: str | None) -> None:
    """将 .xlsx 渲染为确定性纯文本快照，供 Git diff textconv 使用。"""
    from .textconv import format_xlsx_textconv

    try:
        text = format_xlsx_textconv(xlsx_file, sheet_name=sheet_name)
    except Exception as exc:
        click.echo(f"ERROR: {exc}", err=True)
        sys.exit(3)
    click.echo(text, nl=False)
