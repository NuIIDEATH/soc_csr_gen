"""Tests for RDL -> Excel reverse conversion (from-rdl) and out/spec/ archiving."""

from __future__ import annotations

from pathlib import Path

from click.testing import CliRunner

from csr_gen.cli import main
from csr_gen.loader import load_workbook_checked
from csr_gen.map_runner import run_map_doc
from csr_gen.runner import run_block_gen

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def test_from_rdl_roundtrip_vision_and_channels(tmp_path: Path):
    runner = CliRunner()

    # 1. Vision RDL -> Excel -> lint -> gen (full round-trip)
    vision_rdl = EXAMPLES / "output/vision/rdl/vision.rdl"
    out_xlsx = tmp_path / "vision_rt.xlsx"
    res = runner.invoke(main, ["from-rdl", str(vision_rdl), "-o", str(out_xlsx)])
    assert res.exit_code == 0, res.output
    assert "OK: vision (block," in res.output
    assert out_xlsx.exists()

    wb = load_workbook_checked(out_xlsx)
    ws = wb["Sheet1"]
    assert ws["B1"].value == "block"
    assert ws["B2"].value == "vision"
    assert ws["B4"].value == "arst_n"
    assert ws["C4"].value == "async_low"
    assert ws["B8"].value == "true"

    res_lint = runner.invoke(main, ["lint", str(out_xlsx)])
    assert res_lint.exit_code == 0, res_lint.output

    out_gen = tmp_path / "out_vision_rt"
    res_gen = runner.invoke(main, ["gen", str(out_xlsx), "-o", str(out_gen), "--targets", "rdl,rtl,html,cheader"])
    assert res_gen.exit_code == 0, res_gen.output
    assert (out_gen / "rtl" / "vision.sv").exists()
    assert (out_gen / "html" / "index.html").exists()
    assert (out_gen / "spec" / "vision_rt.xlsx").is_file()

    # 2. Channels RDL (REGFILE array + MEM + resetsignal) -> Excel -> lint -> gen
    ch_rdl = EXAMPLES / "output/channels/rdl/channels.rdl"
    ch_xlsx = tmp_path / "channels_rt.xlsx"
    res_ch = runner.invoke(main, ["from-rdl", str(ch_rdl), "-o", str(ch_xlsx)])
    assert res_ch.exit_code == 0, res_ch.output
    res_ch_gen = runner.invoke(main, ["gen", str(ch_xlsx), "-o", str(tmp_path / "out_ch"), "--targets", "rdl,rtl"])
    assert res_ch_gen.exit_code == 0, res_ch_gen.output


def test_from_rdl_multi_addrmap_top_map_mode_and_guards(tmp_path: Path):
    runner = CliRunner()

    rdl = tmp_path / "agent_soc.rdl"
    rdl.write_text(
        """
addrmap sub_a {
    reg {
        desc = "Control register";
        field { sw = rw; hw = r; } en[0:0] = 0;
        field { sw = rw1; hw = r; } lock[1:1] = 0;
        field { sw = r; hw = w; } busy[2:2];
    } CTRL @ 0x0;
};

addrmap soc_top {
    desc = "Agent generated SoC map";
    sub_a u_a0 @ 0x0;
    sub_a u_a1 @ 0x100;
    external mem { mementries = 256; memwidth = 32; sw = rw; } sram @ 0x1000;
};
""",
        encoding="utf-8",
    )

    # Without --top fails with exit 2 listing candidates
    out_blk = tmp_path / "sub_a.xlsx"
    res_ambig = runner.invoke(main, ["from-rdl", str(rdl), "-o", str(out_blk)])
    assert res_ambig.exit_code == 2
    assert "sub_a" in res_ambig.output and "soc_top" in res_ambig.output

    # With --top sub_a -> auto-detects block, preserves RW1 & RO
    res_blk = runner.invoke(main, ["from-rdl", str(rdl), "-o", str(out_blk), "--top", "sub_a"])
    assert res_blk.exit_code == 0, res_blk.output
    assert runner.invoke(main, ["lint", str(out_blk), "--strict"]).exit_code == 0

    # Refuses overwrite without --force, succeeds with --force
    assert runner.invoke(main, ["from-rdl", str(rdl), "-o", str(out_blk), "--top", "sub_a"]).exit_code == 3
    assert runner.invoke(main, ["from-rdl", str(rdl), "-o", str(out_blk), "--top", "sub_a", "--force"]).exit_code == 0

    # With --top soc_top -> auto-detects map; pass --module so it doesn't collide with soc_top in agent_soc.rdl
    out_map = tmp_path / "soc_top.xlsx"
    res_map = runner.invoke(
        main, ["from-rdl", str(rdl), "-o", str(out_map), "--top", "soc_top", "--module", "soc_top_map"]
    )
    assert res_map.exit_code == 0, res_map.output
    assert "OK: soc_top_map (map," in res_map.output
    res_doc = runner.invoke(main, ["doc", str(out_map), "-o", str(tmp_path / "out_soc"), "--targets", "summary,rdl"])
    assert res_doc.exit_code == 0, res_doc.output
    assert (tmp_path / "out_soc" / "spec" / "soc_top.xlsx").is_file()
    assert (tmp_path / "out_soc" / "spec" / "agent_soc.rdl").is_file()


def test_spec_archive_in_block_gen_and_soc_doc_with_pruning(tmp_path: Path):
    # 1. Block gen archives input xlsx and prunes stale spec when input filename changes
    out_b = tmp_path / "out_blk"
    code1, bag1, _ = run_block_gen(EXAMPLES / "inputs/vision.xlsx", out_b, targets=["rdl"])
    assert code1 == 0, bag1.format_text(color=False)
    assert (out_b / "spec" / "vision.xlsx").is_file()

    code2, bag2, _ = run_block_gen(EXAMPLES / "inputs/access_demo.xlsx", out_b, targets=["rdl"])
    assert code2 == 0, bag2.format_text(color=False)
    assert (out_b / "spec" / "access_demo.xlsx").is_file()
    assert not (out_b / "spec" / "vision.xlsx").exists()

    # 2. Map doc archives root map + all referenced local submap specs preserving relative paths
    out_soc = tmp_path / "out_soc"
    code_s, bag_s = run_map_doc(EXAMPLES / "inputs/soc.xlsx", out_soc, targets=["summary"], defines=["TIMER_BASE=64"])
    assert code_s == 0, bag_s.format_text(color=False)
    for rel in (
        "spec/soc.xlsx",
        "spec/peripherals.xlsx",
        "spec/vision.xlsx",
        "spec/access_demo.xlsx",
        "spec/channels.xlsx",
        "spec/uart.rdl",
        "spec/gpio.xml",
        "spec/ral/files.f",
    ):
        assert (out_soc / rel).is_file(), f"Missing archived spec: {rel}"
