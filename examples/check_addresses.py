"""Compile the exported SoC in manifest order and check the guide's addresses."""

import json
import sys
from pathlib import Path

from peakrdl_ipxact import IPXACTImporter

from csr_gen.diagnostics import DiagnosticBag, SourceMap
from csr_gen.runner import make_compiler

EXPECTED = {
    "u_vision.CH_CFG[2]": 0x40000018,
    "u_channels.CH[1].LIMIT": 0x40002024,
    "u_periph.u_uart[1].STATUS": 0x40005004,
    "u_periph.u_gpio.ab0.LED": 0x40006000,
    "u_periph.u_timer.channel[1]": 0x40007044,
    "sram": 0x40008000,
}


def check_addresses(directory: Path) -> None:
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    compiler = make_compiler(DiagnosticBag(), SourceMap())
    for entry in manifest["compile_order"]:
        if "ipxact_file" in entry:
            IPXACTImporter(compiler).import_file(str(directory / entry["ipxact_file"]))
        else:
            compiler.compile_file(str(directory / entry["rdl_file"]))
    top = compiler.elaborate(top_def_name=manifest["top"]).top
    for path, expected in EXPECTED.items():
        node = top.find_by_path(path)
        if node is None:
            raise ValueError(f"找不到 {path}")
        if node.absolute_address != expected:
            raise ValueError(f"{path} 地址为 {node.absolute_address:#x}，预期 {expected:#x}")
        print(f"{node.absolute_address:#010x}  {path}")


if __name__ == "__main__":
    check_addresses(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / "output/soc/rdl")
