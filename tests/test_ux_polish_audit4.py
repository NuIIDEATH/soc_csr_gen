"""Regression tests for all 4 batches of audit.md (Round 4 UX Polish & Bug Fixes)."""

from __future__ import annotations

import datetime
import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from csr_gen.cli import main
from csr_gen.config import load_access_map
from csr_gen.diagnostics import DiagnosticBag, SourceLoc
from csr_gen.importers.ipxact_importer import prepare_ipxact_xml
from csr_gen.importers.ral_importer import _eval_sv_int, import_ral_to_rdl
from csr_gen.loader import load_sheet, load_workbook_checked
from csr_gen.map_runner import run_map_doc, run_map_lint
from csr_gen.offline_html import _math
from csr_gen.runner import build_block_ir, run_block_gen
from csr_gen.syntax import RESET_ALL_ONES, parse_bits, parse_offset, parse_reset, parse_size
from csr_gen.template_gen import generate_block_template, generate_map_template, save_workbook_atomic


def _write_block(path: Path, mod: str, rows: list[list[str]], *, parity: bool = False) -> Path:
    generate_block_template(path, module_name=mod, overwrite=True)
    wb = load_workbook_checked(path)
    ws = wb["Sheet1"]
    if parity:
        ws.cell(8, 2, "true")
    for idx, vals in enumerate(rows):
        for col, val in enumerate(vals, start=1):
            if val != "":
                ws.cell(11 + idx, col, val)
    save_workbook_atomic(wb, path, overwrite=True)
    return path


def _write_map(path: Path, mod: str, rows: list[list[str]]) -> Path:
    generate_map_template(path, module_name=mod, overwrite=True)
    wb = load_workbook_checked(path)
    ws = wb["Sheet1"]
    for idx, vals in enumerate(rows):
        for col, val in enumerate(vals, start=1):
            if val != "":
                ws.cell(6 + idx, col, val)
    save_workbook_atomic(wb, path, overwrite=True)
    return path


# ---------------------------------------------------------------------------
# Batch 1: Core Bug Fixes & Compatibility
# ---------------------------------------------------------------------------


def test_b1_publish_symlink_out_dir_and_manifest_cleanup(tmp_path: Path):
    real_out = tmp_path / "real_out"
    real_out.mkdir()
    link_out = tmp_path / "out_link"
    link_out.symlink_to(real_out)

    blk = _write_block(tmp_path / "blk.xlsx", "blk", [["REG", "0x0", "R0", "f", "[0]", "RW", "0"]])
    mp = _write_map(tmp_path / "soc.xlsx", "soc", [["SUBMAP", "u0", "0x0", "0x100", "XLSX", "blk.xlsx"]])

    # 1.4: Publishing into symlinked out dir succeeds and creates rdl/manifest.json
    code_m, bag_m = run_map_doc(mp, link_out, targets=["rdl"])
    assert code_m == 0, bag_m.format_text(color=False)
    assert (real_out / "rdl" / "manifest.json").exists()

    # Switching back to Block gen in same dir prunes stale rdl/manifest.json
    code_b, bag_b, _ = run_block_gen(blk, link_out, targets=["rdl"])
    assert code_b == 0, bag_b.format_text(color=False)
    assert not (real_out / "rdl" / "manifest.json").exists()


def test_b1_offline_html_math_fallback_and_markdown_summary(tmp_path: Path):
    import re

    # 1.5: Invalid LaTeX degrades to <code> instead of crashing
    m = re.match(
        r'<span class="MathJax_Preview">.*?</span>\s*<script type="math/tex(; mode=display)?">(.*?)</script>',
        '<span class="MathJax_Preview">x</span><script type="math/tex">\\invalid_cmd{</script>',
    )
    assert m is not None
    rendered = _math(m)
    assert rendered.startswith("<code>")

    # Markdown prefix stripped from RALData summary
    blk = _write_block(
        tmp_path / "md_blk.xlsx",
        "md_blk",
        [
            ["REG", "0x0", "CTRL", "", "", "", "", "", "", "", "## Main control"],
            ["", "", "", "f", "[0]", "RW", "0"],
        ],
    )
    out = tmp_path / "out_html"
    assert run_block_gen(blk, out, targets=["html"])[0] == 0
    doc = (out / "html" / "index.html").read_text(encoding="utf-8")
    assets, _ = json.JSONDecoder().raw_decode(doc.split("const csrAssets = ", 1)[1])
    nodes = json.loads(assets["data/ral-data-0.json"])
    ctrl = next(n for n in nodes if n["name"] == "CTRL")
    assert ctrl["summary"] == "Main control"


def test_b1_expander_shadow_trigger_auto_enable_parity_pushdown_and_prop_loc(tmp_path: Path):
    # 1.6: Standalone wbuffer_trigger auto-enables buffer_writes; explicit !buffer_writes warns
    blk = _write_block(
        tmp_path / "shd.xlsx",
        "shd",
        [
            ["SIGNAL", "", "vsync", "", "", "", "", "", "", "activehigh"],
            ["REG", "0x0", "R_AUTO", "f", "[0]", "RW", "0", "", "", "wbuffer_trigger=vsync"],
            ["REG", "0x4", "R_OFF", "f", "[0]", "RW", "0", "", "", "wbuffer_trigger=vsync; !buffer_writes"],
        ],
    )
    bag = DiagnosticBag()
    ir = build_block_ir(blk, load_access_map(), bag)
    assert ir is not None and not bag.has_errors(), bag.format_text(color=False)
    r_auto = next(c for c in ir.children if getattr(c, "name", "") == "R_AUTO")
    assert r_auto.rdl_props.get("buffer_writes") is True
    assert r_auto.lifted_wbuffer_trigger == "vsync"
    assert any(d.code == "W108_SHADOW_TRIGGER_IGNORED" for d in bag.warnings)

    # 1.7: Fieldless first row paritycheck pushes down to storage fields without breaking PeakRDL compile
    blk_p = _write_block(
        tmp_path / "par_push.xlsx",
        "par_push",
        [
            ["REG", "0x0", "R0", "", "", "", "", "", "", "!paritycheck"],
            ["", "", "", "f0", "[0]", "RO_WE", ""],
            ["INTR(raw,en,stat)", "0x10", "IRQ", "", "", "", "", "", "", "!paritycheck"],
            ["", "", "", "ev0", "[0]", "POS"],
        ],
        parity=True,
    )
    code_p, bag_p, _ = run_block_gen(blk_p, tmp_path / "out_p", targets=["rdl", "rtl"])
    assert code_p == 0, bag_p.format_text(color=False)

    # 1.8: Bad regwidth on continuation row reports the continuation row (Row 12), not first row (Row 11)
    blk_loc = _write_block(
        tmp_path / "bad_rw.xlsx",
        "bad_rw",
        [
            ["REG", "0x0", "R0", "f0", "[0]", "RW", "0"],
            ["", "", "", "f1", "[1]", "RW", "0", "", "", "regwidth=24"],
        ],
    )
    bag_loc = DiagnosticBag()
    build_block_ir(blk_loc, load_access_map(), bag_loc)
    rw_errs = [d for d in bag_loc.errors if "regwidth" in d.message]
    assert rw_errs and rw_errs[0].loc.row == 12


def test_b1_validator_ext_regfile_reset_relax_and_parity_storage_check(tmp_path: Path):
    # 1.9a: REGFILE(external) relaxes required reset -> optional
    blk_ext = _write_block(
        tmp_path / "ext_rf.xlsx",
        "ext_rf",
        [
            ["REGFILE(external)", "0x0", "ERF"],
            ["REG", "0x0", "R0", "f", "[7:0]", "RW", ""],
            ["END_REGFILE"],
        ],
    )
    bag_e = DiagnosticBag()
    build_block_ir(blk_ext, load_access_map(), bag_e)
    assert not bag_e.has_errors(), bag_e.format_text(color=False)

    # 1.9b: @parity=true + RO_WE without reset -> E103_RESET_INVALID at lint time
    blk_par = _write_block(
        tmp_path / "par_no_rst.xlsx",
        "par_no_rst",
        [["REG", "0x0", "R0", "f", "[7:0]", "RO_WE", ""]],
        parity=True,
    )
    bag_p = DiagnosticBag()
    build_block_ir(blk_par, load_access_map(), bag_p)
    assert any(d.code == "E103_RESET_INVALID" for d in bag_p.errors)


def test_b1_map_array_both_overflows_and_windows_backslash_path(tmp_path: Path):
    sub_dir = tmp_path / "sub"
    sub_dir.mkdir()
    blk = _write_block(
        sub_dir / "ip.xlsx",
        "ip",
        [["REG", "0x10", "R0", "f", "[0]", "RW", "0"]],
    )
    assert blk.exists()

    # 1.10a: Windows relative backslash path resolves on POSIX; Windows drive path gives clear hint
    mp_bs = _write_map(
        tmp_path / "bs.xlsx",
        "bs",
        [["SUBMAP", "u0", "0x0", "0x100", "XLSX", r"sub\ip.xlsx"]],
    )
    code_bs, bag_bs = run_map_lint(mp_bs)
    assert code_bs == 0, bag_bs.format_text(color=False)

    mp_drv = _write_map(
        tmp_path / "drv.xlsx",
        "drv",
        [["SUBMAP", "u0", "0x0", "0x100", "XLSX", r"C:\work\ip.xlsx"]],
    )
    code_drv, bag_drv = run_map_lint(mp_drv)
    assert code_drv == 1
    assert any("Windows" in (d.hint or "") for d in bag_drv.errors)

    # 1.10b: Array with stride too small AND total > window_size reports BOTH E403 errors
    mp_ov = _write_map(
        tmp_path / "ov.xlsx",
        "ov",
        [["SUBMAP", "u_arr[4]+=0x8", "0x0", "0x10", "XLSX", "sub/ip.xlsx"]],
    )
    code_ov, bag_ov = run_map_lint(mp_ov)
    assert code_ov == 1
    e403 = [d for d in bag_ov.errors if d.code == "E403_WINDOW_OVERFLOW"]
    assert len(e403) == 2


# ---------------------------------------------------------------------------
# Batch 2: Excel UX & Micro-Syntax Upgrades
# ---------------------------------------------------------------------------


def test_b2_template_text_format_1500_rows_and_time_zero_width_fullwidth(tmp_path: Path):
    # 2.1 & 2.3: Template sets '@' text format, 1500 rows, zoomScale=100
    tpl = generate_block_template(tmp_path / "t.xlsx", overwrite=True)
    wb = load_workbook_checked(tpl)
    ws = wb["Sheet1"]
    assert ws.sheet_view.zoomScale == 100
    assert ws.cell(11, 5).number_format == "@"
    assert ws.cell(1510, 26).value is not None

    # 2.1: datetime.time in Bits col produces explicit Excel-time hint
    ws.cell(11, 1, "REG")
    ws.cell(11, 2, "0x0")
    ws.cell(11, 3, "R0")
    ws.cell(11, 4, "\ufeff\u200bf0\u00a0")  # 2.2 zero-width & NBSP cleaned
    ws.cell(11, 5, datetime.time(7, 0))
    ws.cell(11, 6, "RW")
    ws.cell(11, 7, "0")
    save_workbook_atomic(wb, tpl, overwrite=True)

    bag = DiagnosticBag()
    ir = build_block_ir(tpl, load_access_map(), bag)
    assert ir is not None
    assert ir.children[0].fields[0].name == "f0"
    assert any("时间格式" in d.message for d in bag.errors)

    # 2.2: Fullwidth punctuation produces explicit hint
    with pytest.raises(ValueError, match="全角符号"):
        parse_bits("［7：0］")


def test_b2_comment_columns_and_multi_sheet_cover_skip(tmp_path: Path):
    # 2.4: Trailing #Owner column ignored without W001; cover sheet skipped automatically
    xlsx = _write_block(tmp_path / "cover.xlsx", "cov_mod", [["REG", "0x0", "R0", "f", "[0]", "RW", "0"]])
    wb = load_workbook_checked(xlsx)
    ws_data = wb["Sheet1"]
    ws_data.title = "Registers"
    ws_data.cell(10, 12, "#Owner")
    ws_data.cell(11, 12, "alice")
    cover = wb.create_sheet("Revision", index=0)
    cover.cell(1, 1, "Revision History")
    save_workbook_atomic(wb, xlsx, overwrite=True)

    bag = DiagnosticBag()
    sheet = load_sheet(xlsx, bag)
    assert sheet is not None and sheet.sheet == "Registers"
    assert not bag.has_warnings(), bag.format_text(color=False)
    assert any(d.code == "I001_SHEET_SELECTED" for d in bag.items)

    # Explicit --sheet works via CLI too
    runner = CliRunner()
    res = runner.invoke(main, ["lint", str(xlsx), "--sheet", "Registers", "--strict"])
    assert res.exit_code == 0, res.output


def test_b2_syntax_kib_offset_baseaddr_all_ones_rw1_and_sv_keyword(tmp_path: Path):
    # 2.5: KiB/MiB/GiB, Offset=4K, Reset='0/'1
    assert parse_size("4KiB") == 4096
    assert parse_size("1MiB") == 1024 * 1024
    assert parse_size("2GiB") == 2 * 1024**3
    assert parse_offset("4K") == (4096, None)
    assert parse_offset("+64K") == (None, 65536)
    assert parse_reset("'0") == (0, None)
    assert parse_reset("'1") == (RESET_ALL_ONES, None)

    # '1 expands to 0xF on 4-bit field, RW1 compiles, SV keyword 'logic' emits W004_SV_KEYWORD
    blk = _write_block(
        tmp_path / "syn.xlsx",
        "syn",
        [
            ["REG", "4K", "LOCK", "key", "[3:0]", "RW1", "'1"],
            ["REG", "", "R1", "logic", "[0]", "RW", "'0"],
        ],
    )
    bag = DiagnosticBag()
    ir = build_block_ir(blk, load_access_map(), bag)
    assert ir is not None and not bag.has_errors(), bag.format_text(color=False)
    assert ir.children[0].computed_offset == 4096
    assert ir.children[0].fields[0].reset_val == 0xF
    assert ir.children[0].fields[0].rdl_props.get("sw") == "rw1"
    assert any(d.code == "W005_SV_KEYWORD" for d in bag.warnings)

    # Map BaseAddr supports 64K and +64K
    mp = _write_map(
        tmp_path / "m_off.xlsx",
        "m_off",
        [
            ["MEM", "m0", "64K", "4K"],
            ["MEM", "m1", "+64K", "4K"],
        ],
    )
    code_m, bag_m = run_map_lint(mp)
    assert code_m == 0, bag_m.format_text(color=False)


# ---------------------------------------------------------------------------
# Batch 3: CLI UX & Diagnostics
# ---------------------------------------------------------------------------


def test_b3_cli_version_ref_all_summary_quiet_and_error_sorting(tmp_path: Path):
    runner = CliRunner()

    # 3.2: --version and ref
    res_v = runner.invoke(main, ["--version"])
    assert res_v.exit_code == 0 and "1.0.0" in res_v.output
    res_ref = runner.invoke(main, ["ref"])
    assert res_ref.exit_code == 0 and "RW1" in res_ref.output and "apb4-flat" in res_ref.output

    # 3.2: init --module
    blk = tmp_path / "demo.xlsx"
    res_i = runner.invoke(main, ["init", str(blk), "--type", "block", "--module", "custom_ip", "--with-examples"])
    assert res_i.exit_code == 0, res_i.output

    # 3.1 & 3.2: gen --targets all prints compact summary; -q suppresses it; --err-if-bad-addr yes works
    out_all = tmp_path / "out_all"
    res_g = runner.invoke(
        main, ["gen", str(blk), "-o", str(out_all), "--targets", "all", "--err-if-bad-addr", "yes"]
    )
    assert res_g.exit_code == 0, res_g.output
    assert "OK: custom_ip" in res_g.output
    assert (out_all / "ipxact" / "custom_ip.xml").exists()

    res_q = runner.invoke(main, ["gen", str(blk), "-o", str(tmp_path / "out_q"), "--targets", "rdl", "-q"])
    assert res_q.exit_code == 0 and res_q.output.strip() == ""

    # 3.3: CLI error uses E000_CLI_ERROR
    res_bad = runner.invoke(main, ["gen", str(blk), "-o", str(tmp_path / "o"), "--targets", "bogus", "--diag-format", "json"])
    assert res_bad.exit_code == 3
    assert json.loads(res_bad.output)["diagnostics"][0]["code"] == "E000_CLI_ERROR"

    # 3.4: ERROR sorted after WARN regardless of filename
    bag = DiagnosticBag()
    bag.error("E_TOP", SourceLoc(file="a.xlsx", row=1), "err first file")
    bag.warn("W_BOT", SourceLoc(file="z.xlsx", row=99), "warn last file")
    txt = bag.format_text(color=False)
    assert txt.index("W_BOT") < txt.index("E_TOP")

    # 3.5: doc --targets rdl preserves comments on plain Block RDL
    mp = _write_map(tmp_path / "soc.xlsx", "soc", [["SUBMAP", "u0", "0x0", "4K", "XLSX", "demo.xlsx"]])
    out_doc = tmp_path / "out_doc"
    res_d = runner.invoke(main, ["doc", str(mp), "-o", str(out_doc), "--targets", "rdl", "--cache-dir", str(tmp_path / "mycache")])
    assert res_d.exit_code == 0, res_d.output
    assert "OK: soc" in res_d.output
    assert "// @src:" in (out_doc / "rdl" / "custom_ip.rdl").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Batch 4: Importers & HTML UX Tokens
# ---------------------------------------------------------------------------


def test_b4_ral_fast_arith_typedef_cast_empty_maps_and_ipxact_hint(tmp_path: Path):
    # 4.3a: Fast arithmetic + custom typedef cast fallback
    assert _eval_sv_int("BASE + i * 4", {"BASE": 0x100, "i": 3}) == 0x10C
    assert _eval_sv_int("my_pkg::addr_t'(32'h10 + 4)", {}) == 0x14

    # 4.3b: Empty maps warns with class methods
    sv = tmp_path / "empty_blk.sv"
    sv.write_text(
        """
class my_empty_blk extends uvm_reg_block;
  function new(string name="my_empty_blk"); super.new(name); endfunction
  function void custom_init(); endfunction
endclass
""",
        encoding="utf-8",
    )
    bag = DiagnosticBag()
    from csr_gen.diagnostics import SourceMap

    import_ral_to_rdl(
        sv,
        top_name=None,
        defines=[],
        cache_dir=tmp_path / "c",
        loc=SourceLoc(file="m.xlsx", row=6),
        import_chain=[],
        bag=bag,
        source_map=SourceMap(),
    )
    assert any(d.code == "W503_RAL_DYNAMIC_BRANCH" and "custom_init" in d.message for d in bag.warnings)

    # 4.4: IP-XACT single memoryMap miss lists addressBlock candidates too
    ix = tmp_path / "one_mm.xml"
    ix.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<ipxact:component xmlns:ipxact="http://www.accellera.org/XMLSchema/IPXACT/1685-2014">
  <ipxact:vendor>v</ipxact:vendor><ipxact:library>l</ipxact:library>
  <ipxact:name>c</ipxact:name><ipxact:version>1.0</ipxact:version>
  <ipxact:memoryMaps><ipxact:memoryMap><ipxact:name>mm0</ipxact:name>
    <ipxact:addressBlock><ipxact:name>ab_ctrl</ipxact:name><ipxact:baseAddress>0</ipxact:baseAddress>
      <ipxact:range>0x10</ipxact:range><ipxact:width>32</ipxact:width>
    </ipxact:addressBlock>
  </ipxact:memoryMap></ipxact:memoryMaps>
</ipxact:component>
""",
        encoding="utf-8",
    )
    bag_ix = DiagnosticBag()
    prepare_ipxact_xml(ix, top_name="wrong", cache_dir=tmp_path / "c", loc=SourceLoc(file="m.xlsx", row=6), import_chain=[], bag=bag_ix)
    assert any("ab_ctrl" in (d.hint or "") for d in bag_ix.errors)
