"""Regression tests for v1.0.0 final release patches (csr.md P1 #1-#7 & P2)."""

from __future__ import annotations

import json
from pathlib import Path

from click.testing import CliRunner

from csr_gen import __version__
from csr_gen.cli import main
from csr_gen.importers.ral_importer import _fast_eval_simple_arith
from csr_gen.loader import load_workbook_checked
from csr_gen.rdl_to_excel import convert_rdl_to_excel
from csr_gen.runner import run_block_gen
from csr_gen.template_gen import generate_block_template, generate_map_template, save_workbook_atomic


def _make_block(tmp_path: Path, name: str, rows: list[list[str]], *, parity: bool = False) -> Path:
    xlsx = tmp_path / f"{name}.xlsx"
    generate_block_template(xlsx, module_name=name, overwrite=True)
    wb = load_workbook_checked(xlsx)
    ws = wb["Sheet1"]
    if parity:
        ws["B8"] = "true"
    for r_off, row in enumerate(rows):
        for c_idx, val in enumerate(row, start=1):
            if val != "":
                ws.cell(11 + r_off, c_idx, val)
    save_workbook_atomic(wb, xlsx, overwrite=True)
    return xlsx


def test_p1_1_intr_continuation_suffix_strict_validation(tmp_path: Path):
    for bad_suffix in ("suffix", "suffix=RAW,,EN", "suffix=RAW,EN-1"):
        xlsx = _make_block(
            tmp_path,
            "intr_suf",
            [
                ["INTR(raw,en)", "0x0", "IRQ", "", "", "", "", "", "", "", ""],
                ["", "", "", "", "", "", "", "", "", bad_suffix, ""],
                ["", "", "", "ev0", "[0]", "POS", "", "", "", "", ""],
            ],
        )
        code, bag, _ = run_block_gen(xlsx, tmp_path / "out", targets=["rdl"])
        assert code == 1, f"Expected exit 1 for {bad_suffix}, got {code}"
        assert any(d.code == "E104_INTR_INVALID" for d in bag.errors), bag.format_text(color=False)


def test_p1_2_cli_ref_json_output():
    runner = CliRunner()
    res = runner.invoke(main, ["ref", "--diag-format", "json"])
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert set(data.keys()) >= {"field_access", "intr_edge", "mem_access", "kind_aliases", "cpuifs"}
    assert "RW" in data["field_access"]
    assert "POS" in data["intr_edge"]
    assert "apb4-flat" in data["cpuifs"]
    assert __version__ == "1.1.0"


def test_p1_3_parity_allows_nonsticky_intr_ro_wire(tmp_path: Path):
    xlsx = _make_block(
        tmp_path,
        "par_ns",
        [
            ["REG", "0x0", "STAT", "raw_ev", "[0]", "RO", "", "", "", "nonsticky intr", ""],
        ],
        parity=True,
    )
    code, bag, _ = run_block_gen(xlsx, tmp_path / "out", targets=["rdl"])
    assert code == 0, bag.format_text(color=False)
    assert not any(d.code == "E103_RESET_INVALID" for d in bag.errors)


def test_p1_4_ral_fast_eval_sv_width_protection():
    # Unsized hex literal works cleanly
    assert _fast_eval_simple_arith("'h100 + 4") == 0x104
    assert _fast_eval_simple_arith("32'h10 + 32'h20") == 0x30
    # Narrow (< 32-bit) sized literals fall back to None for strict SV truncation semantics
    assert _fast_eval_simple_arith("8'hFF + 8'h1") is None
    assert _fast_eval_simple_arith("4'h8 << 1") is None
    # Overflow >= 2^32 falls back to None
    assert _fast_eval_simple_arith("32'hFFFF_FFFF + 1") is None


def test_p1_5_rdl_to_excel_mixed_warn_no_stickybit_and_w007(tmp_path: Path):
    rdl = tmp_path / "mixed.rdl"
    rdl.write_text(
        """
addrmap child_blk {
    reg { field { sw=rw; hw=r; } f[0:0] = 0; } R0 @ 0x0;
};
addrmap mixed_top {
    reg {
        field { sw=rw; hw=r; } no_rst[0:0];
        field { sw=rw; hw=r; onwrite=woclr; posedge intr; } irq0[1:1] = 0;
    } CTRL @ 0x0;
    child_blk u_sub @ 0x100;
    addrmap {
        reg { field { sw=rw; hw=r; } x[0:0] = 0; } RX @ 0x0;
    } u_inline @ 0x200;
};
""",
        encoding="utf-8",
    )
    # Block mode warns on skipped sub-addrmap, uses W007_NO_RESET_FIELD, and omits redundant stickybit
    blk_xlsx = tmp_path / "mixed_blk.xlsx"
    code_b, bag_b, _ = convert_rdl_to_excel(rdl, blk_xlsx, top_name="mixed_top", sheet_type="block", overwrite=True)
    assert code_b == 0
    warn_codes_b = {d.code for d in bag_b.warnings}
    assert "W007_NO_RESET_FIELD" in warn_codes_b
    assert "W103_NO_RESET_FIELD" not in warn_codes_b
    assert "W008_MIXED_ADDRMAP_SKIPPED" in warn_codes_b

    wb_b = load_workbook_checked(blk_xlsx)
    ws_b = wb_b["Sheet1"]
    j_vals = [str(ws_b.cell(r, 10).value or "") for r in range(11, 20)]
    assert any("posedge intr" in v for v in j_vals)
    assert all("stickybit" not in v for v in j_vals)

    # Map mode warns on skipped top-level RegNode and anonymous inline sub-addrmap
    map_xlsx = tmp_path / "mixed_map.xlsx"
    code_m, bag_m, _ = convert_rdl_to_excel(rdl, map_xlsx, top_name="mixed_top", sheet_type="map", overwrite=True)
    assert code_m == 0
    warn_codes_m = {d.code for d in bag_m.warnings}
    assert "W008_MIXED_ADDRMAP_SKIPPED" in warn_codes_m
    assert "W008_INLINE_SUBMAP" in warn_codes_m


def test_p1_6_template_cf_3tier_before_structural_borders(tmp_path: Path):
    for gen, target_sq, border_sq in (
        (generate_block_template, "B11:B1510", "A11:K1510"),
        (generate_map_template, "F6:F505", "A6:H505"),
    ):
        xlsx = tmp_path / f"cf_{gen.__name__}.xlsx"
        gen(xlsx, overwrite=True)
        wb = load_workbook_checked(xlsx)
        ws = wb["Sheet1"]

        err_prios: list[int] = []
        mask_stop_flags: list[bool] = []
        struct_border_prios: list[int] = []
        for cf in ws.conditional_formatting:
            sq = str(cf.sqref)
            for rule in cf.rules:
                fill_rgb = (
                    rule.dxf.fill.start_color.rgb[-6:]
                    if (rule.dxf and rule.dxf.fill and rule.dxf.fill.start_color and rule.dxf.fill.start_color.rgb)
                    else ""
                )
                has_border = bool(rule.dxf and rule.dxf.border)
                if sq == target_sq and fill_rgb == "FEF2F2":
                    err_prios.append(rule.priority)
                if sq == target_sq and fill_rgb == "F7F8FA":
                    mask_stop_flags.append(bool(rule.stopIfTrue))
                if sq == border_sq and has_border and not fill_rgb:
                    struct_border_prios.append(rule.priority)
        assert err_prios and struct_border_prios
        assert max(err_prios) < min(struct_border_prios)
        assert mask_stop_flags and all(flag is False for flag in mask_stop_flags)


def test_p1_7_reference_js_and_css_fixes():
    js_path = Path("src/csr_gen/templates/reference.js")
    css_path = Path("src/csr_gen/templates/reference.css")
    js = js_path.read_text(encoding="utf-8")
    css = css_path.read_text(encoding="utf-8")
    assert 'bitEl.classList.toggle("is-modified", isMod || isNonZeroNoReset);' in js
    assert "if (!diffReset.length && !nonZeroNoReset.length)" in js
    # Copy icon uses solid weight 900 to match fa-solid-900.woff2
    copy_block = css.split(".csr-copy-addr::before", 1)[1].split("}", 1)[0]
    assert "font-weight: 900;" in copy_block


def test_p2_map_sv_keyword_warning_and_expander_parity_skip_ro(tmp_path: Path):
    # P2: Map InstName hitting SV keyword emits W005_SV_KEYWORD
    from csr_gen.diagnostics import DiagnosticBag
    from csr_gen.loader import load_sheet
    from csr_gen.map_parser import parse_map_sheet

    m_xlsx = tmp_path / "kw_map.xlsx"
    generate_map_template(m_xlsx, module_name="kw_map", overwrite=True)
    wb = load_workbook_checked(m_xlsx)
    ws = wb["Sheet1"]
    ws.cell(6, 1, "MEM")
    ws.cell(6, 2, "module")
    ws.cell(6, 3, "0x0")
    ws.cell(6, 4, "4K")
    save_workbook_atomic(wb, m_xlsx, overwrite=True)
    bag = DiagnosticBag()
    sheet = load_sheet(m_xlsx, bag)
    assert sheet is not None
    parse_map_sheet(sheet, bag)
    assert any(d.code == "W005_SV_KEYWORD" for d in bag.warnings)

    # P2: Fieldless REG paritycheck=true skips RO wire field
    b_xlsx = _make_block(
        tmp_path,
        "par_push",
        [
            ["REG", "0x0", "MIX", "", "", "", "", "", "", "paritycheck", ""],
            ["", "", "", "cfg", "[0]", "RW", "0", "", "", "", ""],
            ["", "", "", "wire_st", "[1]", "RO", "", "", "", "", ""],
        ],
        parity=False,
    )
    code, b_bag, _ = run_block_gen(b_xlsx, tmp_path / "out_par", targets=["rdl"])
    assert code == 0, b_bag.format_text(color=False)
    assert not any(d.code == "W107_PARITY_ON_WIRE" for d in b_bag.warnings)
