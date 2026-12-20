from __future__ import annotations

from pathlib import Path

from csr_gen.loader import load_workbook_checked
from csr_gen.runner import run_block_gen
from csr_gen.template_gen import generate_block_template, save_workbook_atomic


def test_block_with_examples_full_peakrdl_pipeline(tmp_path: Path):
    xlsx = tmp_path / "demo_isp.xlsx"
    out_dir = tmp_path / "out"
    generate_block_template(xlsx, with_examples=True, module_name="demo_isp")

    code, bag, stat_hints = run_block_gen(
        xlsx,
        out_dir,
        targets=["rdl", "rtl", "html", "cheader", "uvm", "ipxact"],
    )
    assert code == 0, f"Unexpected exit {code}:\n{bag.format_text(color=False)}"
    assert not bag.has_errors(), bag.format_text(color=False)

    # Check emitted artifacts
    assert (out_dir / "rdl" / "demo_isp.rdl").exists()
    rtl_sv = out_dir / "rtl" / "demo_isp.sv"
    rtl_pkg = out_dir / "rtl" / "demo_isp_pkg.sv"
    assert rtl_sv.exists()
    assert rtl_pkg.exists()
    hwif_rpt = out_dir / "rtl" / "demo_isp_hwif.rpt"
    assert hwif_rpt.exists()
    rpt_text = hwif_rpt.read_text(encoding="utf-8")
    assert "CMD_FIFO" in rpt_text and "GAMMA_LUT" in rpt_text and "IRQ_TOP" in rpt_text
    assert (out_dir / "html" / "index.html").exists()
    assert (out_dir / "cheader" / "demo_isp.h").exists()
    assert (out_dir / "uvm" / "demo_isp_ral.sv").exists()
    assert (out_dir / "ipxact" / "demo_isp.xml").exists()

    # Check SV features: reset port, parity_error, external handshakes, shadow triggers, arrays, counter, razwi
    sv_text = rtl_sv.read_text(encoding="utf-8")
    assert "arst_n" in sv_text
    assert "parity_error" in sv_text
    assert "CMD_FIFO" in sv_text and "GAMMA_LUT" in sv_text
    assert "vsync_commit" in sv_text
    assert "eof_latch" in sv_text
    assert "CH_CFG" in sv_text
    assert "PKT_CNT" in sv_text
    assert "RSVD_GAP" in sv_text

    # Verify generated SV files parse with zero syntax errors under pyslang
    import pyslang
    from pyslang import syntax

    sm = pyslang.SourceManager()
    engine = pyslang.DiagnosticEngine(sm)
    for sv_file in (rtl_pkg, rtl_sv):
        tree = syntax.SyntaxTree.fromFile(str(sv_file), sm)
        sv_errs = [
            engine.formatMessage(d)
            for d in tree.diagnostics
            if engine.getSeverity(d.code, d.location)
            in (pyslang.DiagnosticSeverity.Error, pyslang.DiagnosticSeverity.Fatal)
        ]
        assert not sv_errs, f"SV syntax errors in {sv_file.name}: {sv_errs}"

    # Check INTR stat assign hints (per-event concrete field names)
    assert len(stat_hints) == 2
    assert any("assign hwif_in.IRQ_TOP_STAT.frame_done.next" in h for h in stat_hints)
    assert any("assign hwif_in.IRQ_TOP_STAT.line_done.next" in h for h in stat_hints)
    assert (out_dir / "demo_isp_integration_hints.txt").exists()


def test_traceable_message_printer_on_bad_bind(tmp_path: Path):
    xlsx = tmp_path / "bad_bind.xlsx"
    out_dir = tmp_path / "out"
    generate_block_template(xlsx, module_name="bad_bind")

    wb = load_workbook_checked(xlsx)
    ws = wb["Sheet1"]
    ws.cell(11, 1, "REG")
    ws.cell(11, 2, "0x0")
    ws.cell(11, 3, "CTRL")
    ws.cell(11, 4, "en")
    ws.cell(11, 5, "[0]")
    ws.cell(11, 6, "RW")
    ws.cell(11, 7, "0")
    # Valid Excel row, invalid RDL dynamic bind reference caught only by RDLCompiler
    ws.cell(12, 1, "BIND")
    ws.cell(12, 10, "CTRL.nonexistent_field->hwclr = nonexistent_sig;")
    save_workbook_atomic(wb, xlsx, overwrite=True)

    code, bag, _ = run_block_gen(xlsx, out_dir, targets=["rdl", "rtl"])
    assert code == 2
    assert bag.has_errors()
    err = bag.errors[0]
    assert err.loc.file == str(xlsx)
    assert err.loc.row == 12, f"Expected traceback to Excel row 12, got: {err}"
    assert err.loc.sheet == "Sheet1"


def test_html_is_offline_with_search_fonts_and_math(tmp_path):
    sheet = generate_block_template(tmp_path / "demo.xlsx", with_examples=True)
    wb = load_workbook_checked(sheet)
    wb.active["K14"] = "Enable at $x^2$"
    save_workbook_atomic(wb, sheet, overwrite=True)
    out = tmp_path / "out"
    code, bag, _ = run_block_gen(sheet, out, targets=["html"])
    assert code == 0, bag.format_text()
    page = out / "html/index.html"
    assert list(page.parent.iterdir()) == [page]
    text = page.read_text()
    for token in ("data/ral-data-0.json", "search/bkt-0.json", "data:font/woff2;base64,", "MathML", "CH_CFG"):
        assert token in text
    for token in ('<script src=', 'href="css/', 'cdn.jsdelivr.net', 'fetch(path)', '../fonts/'):
        assert token not in text
