from __future__ import annotations

from pathlib import Path

import openpyxl

from csr_gen.block_parser import parse_block_sheet
from csr_gen.config import load_access_map
from csr_gen.diagnostics import DiagnosticBag
from csr_gen.expander import expand_block
from csr_gen.loader import load_sheet
from csr_gen.template_gen import generate_block_template, generate_map_template
from csr_gen.validator import validate_block


def test_block_template_structure(tmp_path: Path):
    xlsx = tmp_path / "tpl_block.xlsx"
    generate_block_template(xlsx)
    wb = openpyxl.load_workbook(xlsx)
    assert "_dropdowns" in wb.sheetnames
    assert wb["_dropdowns"].sheet_state == "hidden"

    for dn_name in (
        "DV_BLOCK_TYPE",
        "DV_REGWIDTH",
        "DV_RST_STYLE",
        "DV_CPUIF",
        "DV_BOOL",
        "DV_BLOCK_KIND",
        "DV_FIELD_ACCESS",
        "DV_INTR_EDGE",
        "DV_MEM_ACCESS",
        "DV_SHADOW",
        "DV_EMPTY",
    ):
        assert dn_name in wb.defined_names

    ws = wb["Sheet1"]
    assert ws.column_dimensions["Z"].hidden is True
    assert ws["Z10"].value == "_eff_kind"
    assert str(ws["Z11"].value).startswith("=IF(")
    assert "Z10" not in str(ws["Z11"].value)
    z12_f = str(ws["Z12"].value)
    assert "Z11" in z12_f
    assert 'Z11="REG"' in z12_f and 'Z11="ENUM"' in z12_f  # single-row BIND does not propagate
    assert ws.freeze_panes == "A11"

    dv_formulas = [dv.formula1 for dv in ws.data_validations.dataValidation]
    assert any("DV_INTR_EDGE" in f and "DV_MEM_ACCESS" in f and "DV_FIELD_ACCESS" in f for f in dv_formulas)

    priorities = [r.priority for cf in ws.conditional_formatting for r in cf.rules]
    assert len(priorities) > 15
    assert priorities == sorted(priorities)
    assert len(set(priorities)) == len(priorities)

    # Verify non-empty gate COUNTA($A11:$K11)>0, EXT_REGFILE coverage, and red < gray < yellow priority per column
    col_rules: dict[str, list[tuple[int, str]]] = {}
    has_ext_rf = False
    for cf in ws.conditional_formatting:
        sq = str(cf.sqref)
        for r in cf.rules:
            f0 = r.formula[0]
            assert "COUNTA($A11:$K11)>0" in f0, f"Missing active row gate in {sq}: {f0}"
            if 'EXT_REGFILE' in f0:
                has_ext_rf = True
            fill_rgb = r.dxf.fill.start_color.rgb if (r.dxf and r.dxf.fill and r.dxf.fill.start_color) else ""
            col_rules.setdefault(sq, []).append((r.priority, fill_rgb[-6:]))
    assert has_ext_rf
    for sq, items in col_rules.items():
        items_sorted = sorted(items, key=lambda x: x[0])
        colors = [c for _, c in items_sorted]
        if "FEE2E2" in colors and "E5E7EB" in colors:
            assert colors.index("FEE2E2") < colors.index("E5E7EB"), f"Bad order in {sq}: {colors}"
        if "E5E7EB" in colors and "FEF9C3" in colors:
            assert colors.index("E5E7EB") < colors.index("FEF9C3"), f"Bad order in {sq}: {colors}"


def test_map_template_structure(tmp_path: Path):
    from csr_gen.map_parser import parse_map_sheet

    xlsx = tmp_path / "tpl_map.xlsx"
    generate_map_template(xlsx)
    wb = openpyxl.load_workbook(xlsx)
    assert wb["_dropdowns"].sheet_state == "hidden"
    for dn_name in ("DV_MAP_TYPE", "DV_MAP_KIND", "DV_SRC_TYPE", "DV_EMPTY"):
        assert dn_name in wb.defined_names
    ws = wb["Sheet1"]
    assert ws.freeze_panes == "A6"
    assert len(list(ws.conditional_formatting)) > 0
    dv_formulas = [dv.formula1 for dv in ws.data_validations.dataValidation]
    assert any("DV_SRC_TYPE" in f and "DV_EMPTY" in f for f in dv_formulas)
    # Verify Map B/D required CF rules include non-comment gate
    bd_formulas = [r.formula[0] for cf in ws.conditional_formatting if str(cf.sqref) in ("B6:B505", "D6:D505") for r in cf.rules]
    assert len(bd_formulas) == 2
    assert all('LEFT(TRIM($A6),1)<>"#"' in f and 'LEFT(TRIM($A6),2)<>"//"' in f for f in bd_formulas)

    # Map defaults regression: omitting BaseAddr, SourceType, TopName
    ws.cell(6, 1, "SUBMAP")
    ws.cell(6, 2, "u_a")
    ws.cell(6, 4, "4K")
    ws.cell(6, 6, "./a.xlsx")
    ws.cell(7, 1, "RSVD")
    ws.cell(7, 2, "u_hole")
    ws.cell(7, 4, "4K")
    wb.save(xlsx)

    bag = DiagnosticBag()
    sheet = load_sheet(xlsx, bag)
    assert sheet is not None
    map_ir = parse_map_sheet(sheet, bag)
    assert map_ir is not None and not bag.has_errors(), bag.format_text(color=False)
    assert map_ir.entries[0].base_addr == 0x0
    assert map_ir.entries[0].source_type == "XLSX"
    assert map_ir.entries[0].top_name is None
    assert map_ir.entries[1].base_addr == 0x1000


def test_defaults_and_masked_cell_warning(tmp_path: Path):
    xlsx = tmp_path / "minimal.xlsx"
    generate_block_template(xlsx)
    wb = openpyxl.load_workbook(xlsx)
    ws = wb["Sheet1"]
    # Leave defaults in header, add minimal entries + masked cell misuse
    ws.cell(11, 1, "")  # blank Kind -> REG
    ws.cell(11, 3, "CTRL")
    ws.cell(11, 4, "en")
    ws.cell(11, 5, "[0]")
    ws.cell(11, 6, "W1P")  # zero_only -> default 0
    # Continuation with masked Offset col B filled -> W002
    ws.cell(12, 2, "0x10")
    ws.cell(12, 4, "flag")
    ws.cell(12, 5, "[1]")
    ws.cell(12, 6, "RO")  # forbidden -> empty ok
    # SIGNAL with empty RDL_Props -> W003
    ws.cell(13, 1, "SIGNAL")
    ws.cell(13, 3, "trig_in")
    # MEM with empty Bits and empty Access -> defaults to regwidth=32, RW
    ws.cell(14, 1, "MEM")
    ws.cell(14, 3, "LUT[16]")
    # INTR with default POS edge and MASK default reset 1
    ws.cell(15, 1, "INTR(raw,mask)")
    ws.cell(15, 3, "IRQ")
    ws.cell(15, 4, "ev")
    ws.cell(15, 5, "[0]")
    # Clear optional header rows 3..8 to verify all header defaults
    for hr in range(3, 9):
        ws.cell(hr, 1, "")
        ws.cell(hr, 2, "")
        ws.cell(hr, 3, "")
    wb.save(xlsx)

    cfg = load_access_map()
    bag = DiagnosticBag()
    sheet = load_sheet(xlsx, bag)
    assert sheet is not None
    block = parse_block_sheet(sheet, cfg, bag)
    assert block is not None
    expand_block(block, cfg, bag)
    validate_block(block, cfg, bag)

    assert not bag.has_errors(), bag.format_text(color=False)
    assert block.regwidth == 32 and block.cpuif == "apb4-flat" and block.reset_name == "arst_n"
    ctrl_reg = next(c for c in block.children if getattr(c, "name", "") == "CTRL")
    assert ctrl_reg.fields[0].reset_val == 0  # W1P zero_only -> 0
    lut_mem = next(c for c in block.children if getattr(c, "name", "") == "LUT")
    assert lut_mem.memwidth == 32
    irq_mask = next(c for c in block.children if getattr(c, "name", "") == "IRQ_MASK")
    assert irq_mask.fields[0].reset_val == 1
    irq_raw = next(c for c in block.children if getattr(c, "name", "") == "IRQ_RAW")
    assert irq_raw.fields[0].intr_mod == "posedge intr"
    codes = {d.code for d in bag.warnings}
    assert "W002_IGNORED_MASKED_CELL" in codes
    assert "W003_SIGNAL_DEFAULT_POLARITY" in codes
