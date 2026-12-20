from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import click

from .config import load_access_map
from .diagnostics import DiagnosticBag, SourceLoc
from .loader import load_sheet
from .runner import build_block_ir_from_sheet, run_block_gen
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
    if low == "true":
        return True
    if low == "false":
        return False
    raise click.BadParameter("必须是 true 或 false")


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
                bag.error("E001_BAD_HEADER", SourceLoc(file="<cli>", row=1), exc.format_message())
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
def main() -> None:
    """csr_gen: Excel -> SystemRDL 2.0 -> PeakRDL 自动化 CSR 工具。"""


@main.command("init")
@click.argument("output", type=click.Path(path_type=Path))
@click.option("--type", "sheet_type", type=click.Choice(["block", "map"]), required=True, help="模板类型: block 或 map")
@click.option("--with-examples", is_flag=True, help="预填示例行数据")
@click.option("--force", is_flag=True, help="允许覆盖已存在的目标文件")
@click.option("--diag-format", type=click.Choice(["text", "json"]), default="text", help="诊断输出格式")
def cmd_init(output: Path, sheet_type: str, with_examples: bool, force: bool, diag_format: str) -> None:
    """生成带下拉联动、自动屏蔽与默认值预填的标准 Excel 模板。"""
    try:
        if sheet_type == "block":
            path = generate_block_template(output, with_examples=with_examples, overwrite=force)
        else:
            path = generate_map_template(output, with_examples=with_examples, overwrite=force)
    except (FileExistsError, ValueError, OSError) as exc:
        bag = DiagnosticBag()
        bag.error("E001_BAD_HEADER", SourceLoc(file=str(output), row=1), str(exc))
        _emit_diags(bag, diag_format)
        sys.exit(3)
    if diag_format == "json":
        _emit_diags(DiagnosticBag(), "json")
    else:
        click.echo(f"已生成 {sheet_type} 模板: {path}")


@main.command("lint")
@click.argument("input_file", type=click.Path(path_type=Path))
@click.option("--access-map", type=click.Path(path_type=Path), default=None, help="自定义 access_map.yaml 覆写")
@click.option("-D", "defines", multiple=True, help="传递给 Map 内 RAL 解析器的宏定义 MACRO=VAL")
@click.option("--strict", is_flag=True, help="将 WARN 视为失败（退出码 1）")
@click.option("--diag-format", type=click.Choice(["text", "json"]), default="text", help="诊断输出格式")
def cmd_lint(
    input_file: Path,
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
        bag.error("E001_BAD_HEADER", SourceLoc(file=str(access_map), row=1), f"加载 access_map 失败: {exc}")
        _emit_diags(bag, diag_format)
        sys.exit(3)

    sheet = load_sheet(input_file, bag)
    if sheet is None:
        _emit_diags(bag, diag_format)
        sys.exit(1)

    t_entry = sheet.header_directives.get("@type")
    sheet_type = t_entry[0].lower() if t_entry else ""
    exit_code = 0
    if sheet_type == "block":
        build_block_ir_from_sheet(sheet, cfg, bag)
        if bag.has_errors() or (strict and bag.has_warnings()):
            exit_code = 1
    elif sheet_type == "map":
        from .map_runner import run_map_lint

        map_code, map_bag = run_map_lint(input_file, defines=list(defines), access_map_path=access_map)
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
@click.option("--strict", is_flag=True, help="出现告警时不发布产物，退出码 1")
@click.option("--targets", default="rdl,rtl,html,cheader,uvm", help="逗号分隔目标: rdl,rtl,html,cheader,uvm,ipxact")
@click.option("--cpuif", default=None, help="覆盖表头 @cpuif")
@click.option("--err-if-bad-addr", default=None, help="覆盖表头 @err_if_bad_addr (true|false)")
@click.option("--err-if-bad-rw", default=None, help="覆盖表头 @err_if_bad_rw (true|false)")
@click.option("--access-map", type=click.Path(path_type=Path), default=None, help="自定义 access_map.yaml 覆写")
@click.option("--diag-format", type=click.Choice(["text", "json"]), default="text", help="诊断输出格式")
def cmd_gen(
    block_file: Path,
    out_dir: Path,
    strict: bool,
    targets: str,
    cpuif: str | None,
    err_if_bad_addr: str | None,
    err_if_bad_rw: str | None,
    access_map: Path | None,
    diag_format: str,
) -> None:
    """Block 表生成（.rdl + RTL / HTML / C Header / UVM / IP-XACT）。"""
    if not block_file.is_file():
        _missing_file_exit(block_file, diag_format)

    code, bag, stat_hints = run_block_gen(
        block_file,
        out_dir,
        strict=strict,
        targets=[t.strip() for t in targets.split(",") if t.strip()],
        cpuif_override=cpuif,
        err_if_bad_addr_override=_parse_bool_opt(err_if_bad_addr),
        err_if_bad_rw_override=_parse_bool_opt(err_if_bad_rw),
        access_map_path=access_map,
    )
    _emit_diags(bag, diag_format)
    if code == 0 and stat_hints and diag_format == "text":
        click.echo("\n[INFO] 请在集成层补充以下 INTR stat 连线模板:")
        for line in stat_hints:
            click.echo(f"  {line}")
    sys.exit(code)


@main.command("doc")
@click.argument("map_file", type=click.Path(path_type=Path))
@click.option("-o", "--out-dir", type=click.Path(path_type=Path), required=True, help="输出目录")
@click.option("--strict", is_flag=True, help="出现告警时不发布产物，退出码 1")
@click.option("--targets", default="html,summary,rdl", help="逗号分隔目标: html,summary,rdl,cheader,uvm,ipxact")
@click.option("-D", "defines", multiple=True, help="传递给 RAL 解析器的宏定义 MACRO=VAL")
@click.option("--access-map", type=click.Path(path_type=Path), default=None, help="自定义 access_map.yaml 覆写")
@click.option("--diag-format", type=click.Choice(["text", "json"]), default="text", help="诊断输出格式")
def cmd_doc(
    map_file: Path,
    out_dir: Path,
    strict: bool,
    targets: str,
    defines: tuple[str, ...],
    access_map: Path | None,
    diag_format: str,
) -> None:
    """Map 表递归汇总（算地址、防重叠、出总网页与地址总表）。"""
    if not map_file.is_file():
        _missing_file_exit(map_file, diag_format)

    from .map_runner import run_map_doc

    code, bag = run_map_doc(
        map_file,
        out_dir,
        strict=strict,
        targets=[t.strip() for t in targets.split(",") if t.strip()],
        defines=list(defines),
        access_map_path=access_map,
    )
    _emit_diags(bag, diag_format)
    sys.exit(code)
