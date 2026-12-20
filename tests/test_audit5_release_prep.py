"""Regression tests for audit5.md (Round 5 Release Prep)."""

from __future__ import annotations

import datetime
from pathlib import Path

from click.testing import CliRunner

from csr_gen.cli import main
from csr_gen.config import load_access_map
from csr_gen.diagnostics import DiagnosticBag
from csr_gen.importers.ral_importer import _eval_sv_int, _fast_eval_simple_arith
from csr_gen.loader import load_sheet, load_workbook_checked
from csr_gen.map_runner import run_map_doc, run_map_lint
from csr_gen.runner import build_block_ir
from csr_gen.template_gen import generate_block_template, generate_map_template, save_workbook_atomic


def _write_block(path: Path, mod: str, rows: list[list[str]]) -> Path:
    generate_block_template(path, module_name=mod, overwrite=True)
    wb = load_workbook_checked(path)
    ws = wb["Sheet1"]
    for idx, vals in enumerate(rows):
        for col, val in enumerate(vals, start=1):
            if val != "":
                ws.cell(11 + idx, col, val)
    save_workbook_atomic(wb, path, overwrite=True)
    return path


def test_audit5_p0_signal_sv_keyword_no_crash_and_mem_rf_warn(tmp_path: Path):
    blk = _write_block(
        tmp_path / "sv_kw.xlsx",
        "sv_kw_mod",
        [
            ["SIGNAL", "", "logic", "", "", "", "", "", "", "activehigh"],
            ["REGFILE", "0x0", "wire"],
            ["REG", "0x0", "R0", "f", "[0]", "RW", "0"],
            ["END_REGFILE"],
            ["MEM", "0x100", "assign[4]", "", "32", "RW"],
        ],
    )
    bag = DiagnosticBag()
    ir = build_block_ir(blk, load_access_map(), bag)
    assert ir is not None and not bag.has_errors(), bag.format_text(color=False)
    w005 = [d for d in bag.warnings if d.code == "W005_SV_KEYWORD"]
    assert len(w005) >= 3  # signal 'logic', regfile 'wire', mem 'bit'


def test_audit5_p0_from_rdl_intr_no_reset_and_wide_accesswidth_roundtrip(tmp_path: Path):
    runner = CliRunner()
    rdl = tmp_path / "complex.rdl"
    rdl.write_text(
        """
addrmap complex_ip {
    reg {
        regwidth = 64;
        accesswidth = 64;
        field { sw = rw; hw = r; } wide_val[63:0] = 0;
    } WIDE64 @ 0x0;

    reg {
        field { sw = rw; hw = w; onwrite = woclr; posedge intr; } ev_pos[0:0] = 0;
        field { sw = rw; hw = w; onwrite = woclr; negedge intr; } ev_neg[1:1] = 0;
        field { sw = r; hw = w; nonsticky intr; } ev_ns[2:2];
    } IRQ_RAW @ 0x10;
};
""",
        encoding="utf-8",
    )
    xlsx = tmp_path / "complex_ip.xlsx"
    res = runner.invoke(main, ["from-rdl", str(rdl), "-o", str(xlsx)])
    assert res.exit_code == 0, res.output

    wb = load_workbook_checked(xlsx)
    ws = wb["Sheet1"]
    assert ws["B4"].value == "NONE"  # No reset signal in source RDL -> NONE

    out = tmp_path / "out_rt"
    res_g = runner.invoke(main, ["gen", str(xlsx), "-o", str(out), "--targets", "rdl,rtl"])
    assert res_g.exit_code == 0, res_g.output
    gen_rdl = (out / "rdl" / "complex_ip.rdl").read_text(encoding="utf-8")
    assert "posedge intr;" in gen_rdl
    assert "negedge intr;" in gen_rdl
    assert "nonsticky intr;" in gen_rdl
    assert "posedge intr = true" not in gen_rdl
    assert "accesswidth = 64;" in gen_rdl


def test_audit5_p1_no_excel_time_sentinel_leak_and_huge_all_ones_oom_guard(tmp_path: Path):
    xlsx = generate_block_template(tmp_path / "time_leak.xlsx", module_name="time_leak", overwrite=True)
    wb = load_workbook_checked(xlsx)
    ws = wb["Sheet1"]
    ws.cell(2, 3, datetime.date(2026, 12, 20))  # @desc as date -> must NOT contain __EXCEL_TIME__
    ws.cell(11, 1, "REG")
    ws.cell(11, 2, "0x0")
    ws.cell(11, 3, "R0")
    ws.cell(11, 4, "f0")
    ws.cell(11, 5, datetime.time(7, 0))
    ws.cell(11, 6, "RW")
    ws.cell(11, 7, "0")
    ws.cell(12, 1, "REG")
    ws.cell(12, 2, "0x4")
    ws.cell(12, 3, "R_HUGE")
    ws.cell(12, 4, "big")
    ws.cell(12, 5, "[999999:0]")
    ws.cell(12, 6, "RW")
    ws.cell(12, 7, "'1")
    ws.cell(12, 10, "regwidth=32")
    save_workbook_atomic(wb, xlsx, overwrite=True)

    bag = DiagnosticBag()
    sheet = load_sheet(xlsx, bag)
    assert sheet is not None
    assert "__EXCEL_TIME__" not in sheet.header_directives["@module"][1]

    bag2 = DiagnosticBag()
    build_block_ir(xlsx, load_access_map(), bag2)
    txt = bag2.format_text(color=False)
    assert "__EXCEL_TIME__" not in txt
    assert "时间格式" in txt
    assert any(d.code == "E101_BIT_OUT_OF_RANGE" for d in bag2.errors)


def test_audit5_p1_targets_all_bogus_ref_io_error_and_external_spec_dedup(tmp_path: Path):
    runner = CliRunner()
    blk = _write_block(tmp_path / "b.xlsx", "b_mod", [["REG", "0x0", "R0", "f", "[0]", "RW", "0"]])

    # --targets all,bogus must fail with exit code 3 (E000_CLI_ERROR)
    res_bad = runner.invoke(main, ["gen", str(blk), "-o", str(tmp_path / "o"), "--targets", "all,bogus"])
    assert res_bad.exit_code == 3

    # ref with missing --access-map exits 3 cleanly
    res_ref = runner.invoke(main, ["ref", "--access-map", str(tmp_path / "nope.yaml")])
    assert res_ref.exit_code == 3

    # Two external submaps with identical filename in different directories must not overwrite each other in spec/_external
    ext1 = tmp_path / "dir1"
    ext2 = tmp_path / "dir2"
    map_dir = tmp_path / "map_dir"
    ext1.mkdir()
    ext2.mkdir()
    map_dir.mkdir()
    _write_block(ext1 / "ip.xlsx", "ip_one", [["REG", "0x0", "R0", "f", "[0]", "RW", "0"]])
    _write_block(ext2 / "ip.xlsx", "ip_two", [["REG", "0x0", "R0", "f", "[0]", "RW", "0"]])
    mp = map_dir / "top.xlsx"
    generate_map_template(mp, module_name="top_map", overwrite=True)
    wb = load_workbook_checked(mp)
    ws = wb["Sheet1"]
    for idx, vals in enumerate(
        [
            ["SUBMAP", "u1", "0x0", "0x100", "XLSX", "../dir1/ip.xlsx"],
            ["SUBMAP", "u2", "0x100", "0x100", "XLSX", "../dir2/ip.xlsx"],
        ]
    ):
        for c, v in enumerate(vals, start=1):
            ws.cell(6 + idx, c, v)
    save_workbook_atomic(wb, mp, overwrite=True)

    out_m = tmp_path / "out_m"
    code, bag = run_map_doc(mp, out_m, targets=["summary"])
    assert code == 0, bag.format_text(color=False)
    ext_specs = list((out_m / "spec" / "_external").glob("*_ip.xlsx"))
    assert len(ext_specs) == 2


def test_audit5_p1_guide_sheet_at_type_ral_fast_path_and_map_sv_keyword(tmp_path: Path):
    # Guide sheet containing '@type' text in Col A (not block/map in Col B) does NOT confuse multi-sheet detection
    xlsx = _write_block(tmp_path / "guide_ok.xlsx", "guide_ok", [["REG", "0x0", "R0", "f", "[0]", "RW", "0"]])
    wb = load_workbook_checked(xlsx)
    ws_cover = wb.create_sheet("Cover", index=0)
    ws_cover.cell(1, 1, "Cover Page")
    wb["Guide"].cell(3, 1, "@type")
    wb["Guide"].cell(3, 2, "Example explanation")
    save_workbook_atomic(wb, xlsx, overwrite=True)
    bag = DiagnosticBag()
    sheet = load_sheet(xlsx, bag)
    assert sheet is not None and sheet.sheet == "Sheet1"
    assert not bag.has_errors()

    # RAL fast path handles unsigned SV literals directly
    assert _fast_eval_simple_arith("32'h100 + 2 * 32'h40") == 0x180
    assert _eval_sv_int("32'h100 + i * 32'h40", {"i": 3}) == 0x1C0

    # Map @module hitting SV keyword rejected with E002
    mp_kw = tmp_path / "kw_map.xlsx"
    generate_map_template(mp_kw, module_name="logic", overwrite=True)
    wb_m = load_workbook_checked(mp_kw)
    wb_m["Sheet1"].cell(6, 1, "MEM")
    wb_m["Sheet1"].cell(6, 2, "ram")
    wb_m["Sheet1"].cell(6, 3, "0x0")
    wb_m["Sheet1"].cell(6, 4, "4K")
    save_workbook_atomic(wb_m, mp_kw, overwrite=True)
    code_m, bag_m = run_map_lint(mp_kw)
    assert code_m == 1
    assert any(d.code == "E002_INVALID_IDENT" for d in bag_m.errors)
