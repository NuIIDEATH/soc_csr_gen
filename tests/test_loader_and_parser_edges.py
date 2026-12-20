from __future__ import annotations

from pathlib import Path

from csr_gen.block_parser import parse_block_sheet
from csr_gen.config import load_access_map
from csr_gen.diagnostics import DiagnosticBag
from csr_gen.emitter import emit_block_rdl
from csr_gen.expander import expand_block
from csr_gen.loader import load_sheet, load_workbook_checked
from csr_gen.template_gen import generate_block_template, save_workbook_atomic
from csr_gen.validator import validate_block


def test_merged_cells_dedup_and_comment_row_preservation(tmp_path: Path):
    xlsx = tmp_path / "merged.xlsx"
    generate_block_template(xlsx, module_name="merged_blk")
    wb = load_workbook_checked(xlsx)
    ws = wb["Sheet1"]

    # Put hidden sheet at index 0 to ensure loader picks first visible sheet
    hidden_first = wb.create_sheet("_first_hidden", index=0)
    hidden_first.sheet_state = "hidden"
    hidden_first["A1"] = "@type"
    hidden_first["B1"] = "map"

    # Row 11: merged C11:C13 = "CTRL", plus comment rows and blank row
    ws.cell(11, 1, "REG")
    ws.cell(11, 2, "0x0")
    ws.cell(11, 3, "CTRL")
    ws.cell(11, 4, "f0")
    ws.cell(11, 5, "[0]")
    ws.cell(11, 6, "RW")
    ws.cell(11, 7, "0")

    ws.cell(12, 4, "f1")
    ws.cell(12, 5, "[1]")
    ws.cell(12, 6, "RW")
    ws.cell(12, 7, "0")

    ws.cell(13, 4, "f2")
    ws.cell(13, 5, "[2]")
    ws.cell(13, 6, "RO")
    ws.merge_cells("C11:C13")

    # Row 14: blank, Row 15: # comment, Row 16: // comment
    ws.cell(15, 1, "# comment line")
    ws.cell(16, 1, "// slash comment")

    # Row 17: next reg (preserve row 17 in SourceLoc)
    ws.cell(17, 1, "REG")
    ws.cell(17, 3, "STAT")
    ws.cell(17, 4, "ok")
    ws.cell(17, 5, "[0]")
    ws.cell(17, 6, "RO")
    save_workbook_atomic(wb, xlsx, overwrite=True)

    bag = DiagnosticBag()
    cfg = load_access_map()
    sheet = load_sheet(xlsx, bag)
    assert sheet is not None
    assert sheet.sheet == "Sheet1"
    block = parse_block_sheet(sheet, cfg, bag)
    assert block is not None
    expand_block(block, cfg, bag)
    validate_block(block, cfg, bag)
    assert not bag.has_errors(), bag.format_text(color=False)
    assert len(block.children) == 2
    ctrl, stat = block.children
    assert ctrl.name == "CTRL" and len(ctrl.fields) == 3
    assert stat.name == "STAT" and stat.loc.row == 17


def test_unknown_header_col_warning(tmp_path: Path):
    xlsx = tmp_path / "unk_col.xlsx"
    generate_block_template(xlsx, module_name="unk_col")
    wb = load_workbook_checked(xlsx)
    ws = wb["Sheet1"]
    ws.cell(10, 11, "Descc")  # typo for Desc -> W001_UNKNOWN_COL
    save_workbook_atomic(wb, xlsx, overwrite=True)

    bag = DiagnosticBag()
    sheet = load_sheet(xlsx, bag)
    assert sheet is not None
    w001 = [d for d in bag.warnings if d.code == "W001_UNKNOWN_COL"]
    assert w001
    assert "Desc" in (w001[0].hint or "")


def test_bad_headers_and_orphan_field(tmp_path: Path):
    xlsx = tmp_path / "bad_hdr.xlsx"
    generate_block_template(xlsx, module_name="bad_hdr")
    wb = load_workbook_checked(xlsx)
    ws = wb["Sheet1"]
    ws.cell(2, 2, "")  # missing @module
    ws.cell(3, 2, "16")  # bad @regwidth
    ws.cell(4, 3, "bad_style")  # bad @reset style
    ws.cell(5, 2, "bad_bus")  # bad @cpuif
    ws.cell(8, 2, "maybe")  # bad @parity
    save_workbook_atomic(wb, xlsx, overwrite=True)

    bag = DiagnosticBag()
    cfg = load_access_map()
    sheet = load_sheet(xlsx, bag)
    assert sheet is not None
    parse_block_sheet(sheet, cfg, bag)
    assert any(d.code == "E001_BAD_HEADER" for d in bag.errors)

    # Bad @regwidth / @reset / @cpuif / @parity when @module is present
    wb2 = load_workbook_checked(xlsx)
    ws2 = wb2["Sheet1"]
    ws2.cell(2, 2, "good_name")
    ws2.cell(11, 4, "orphan")  # orphan continuation field -> E011
    ws2.cell(11, 5, "[0]")
    ws2.cell(11, 6, "RW")
    save_workbook_atomic(wb2, xlsx, overwrite=True)

    bag2 = DiagnosticBag()
    sheet2 = load_sheet(xlsx, bag2)
    assert sheet2 is not None
    parse_block_sheet(sheet2, cfg, bag2)
    e001_msgs = [d.message for d in bag2.errors if d.code == "E001_BAD_HEADER"]
    assert len(e001_msgs) >= 4
    assert any(d.code == "E011_ORPHAN_FIELD" for d in bag2.errors)


def test_prop_bind_c_col_fallback_and_include(tmp_path: Path):
    xlsx = tmp_path / "pbi.xlsx"
    generate_block_template(xlsx, module_name="pbi_blk")
    wb = load_workbook_checked(xlsx)
    ws = wb["Sheet1"]
    ws.cell(11, 1, "INCLUDE")
    ws.cell(11, 3, "common_defs.rdl")
    ws.cell(12, 1, "PROP")
    ws.cell(12, 3, "lsb0;")  # fallback C -> J + W002
    ws.cell(13, 1, "REG")
    ws.cell(13, 2, "0x0")
    ws.cell(13, 3, "CTRL")
    ws.cell(13, 4, "en")
    ws.cell(13, 5, "[0]")
    ws.cell(13, 6, "RW_HWCLR")
    ws.cell(13, 7, "0")
    ws.cell(14, 1, "SIGNAL")
    ws.cell(14, 3, "clr_sig")
    ws.cell(14, 10, "activehigh")
    ws.cell(15, 1, "BIND")
    ws.cell(15, 3, "CTRL.en->hwclr = clr_sig;")  # fallback C -> J + W002
    save_workbook_atomic(wb, xlsx, overwrite=True)

    bag = DiagnosticBag()
    cfg = load_access_map()
    sheet = load_sheet(xlsx, bag)
    assert sheet is not None
    block = parse_block_sheet(sheet, cfg, bag)
    assert block is not None
    expand_block(block, cfg, bag)
    validate_block(block, cfg, bag)
    assert not bag.has_errors(), bag.format_text(color=False)
    w002 = [d for d in bag.warnings if d.code == "W002_IGNORED_MASKED_CELL"]
    assert len(w002) == 2
    rdl, _ = emit_block_rdl(block)
    assert '`include "common_defs.rdl"' in rdl
    assert "lsb0;" in rdl
    assert "CTRL.en->hwclr = clr_sig;" in rdl


def test_loader_formula_error_commented_formula_and_dup_header(tmp_path: Path):
    xlsx = tmp_path / "loader_edges.xlsx"
    generate_block_template(xlsx, module_name="loader_edges")
    wb = load_workbook_checked(xlsx)
    ws = wb["Sheet1"]
    # Duplicate @cpuif on Row 9 (blank row before header Row 10)
    ws.cell(9, 1, "@cpuif")
    ws.cell(9, 2, "apb3-flat")
    # Row 11: Col A has Excel formula error #REF! -> must NOT be skipped as comment
    ws.cell(11, 1, "#REF!")
    # Row 12: Commented row with uncached formula in Col B -> must NOT report E005
    ws.cell(12, 1, "# disabled row")
    ws.cell(12, 2, "=1+2")
    save_workbook_atomic(wb, xlsx, overwrite=True)

    bag = DiagnosticBag()
    sheet = load_sheet(xlsx, bag)
    assert sheet is not None
    # Duplicate @cpuif warning
    assert any(d.code == "W001_UNKNOWN_COL" and "@cpuif" in d.message for d in bag.warnings)
    # Row 11 #REF! reported as E005, Row 12 commented formula NOT reported
    e005_rows = [d.loc.row for d in bag.errors if d.code == "E005_UNCACHED_FORMULA"]
    assert 11 in e005_rows
    assert 12 not in e005_rows

    # Corrupted xlsx returns None with E001 instead of raising BadZipFile
    bad_zip = tmp_path / "corrupt.xlsx"
    bad_zip.write_bytes(b"not a zip file")
    bag2 = DiagnosticBag()
    assert load_sheet(bad_zip, bag2) is None
    assert any(d.code == "E001_BAD_HEADER" for d in bag2.errors)


def test_audit2_missing_fieldname_rsvd_masked_and_header_order(tmp_path: Path):
    xlsx = tmp_path / "hdr_order.xlsx"
    generate_block_template(xlsx, module_name="hdr_order")
    wb = load_workbook_checked(xlsx)
    ws = wb["Sheet1"]
    # Missing FieldName but Bits filled -> E012; rsvd with F/G/I filled -> W002
    ws.cell(11, 1, "REG")
    ws.cell(11, 2, "0x0")
    ws.cell(11, 3, "CTRL")
    ws.cell(11, 5, "[0]")  # FieldName missing!
    ws.cell(12, 4, "rsvd")
    ws.cell(12, 5, "[3:1]")
    ws.cell(12, 6, "RO")  # W002
    ws.cell(12, 7, "0")  # W002
    ws.cell(12, 9, "E")  # W002
    save_workbook_atomic(wb, xlsx, overwrite=True)

    bag = DiagnosticBag()
    sheet = load_sheet(xlsx, bag)
    assert sheet is not None
    parse_block_sheet(sheet, load_access_map(), bag)
    assert any(d.code == "E012_BAD_SYNTAX" and "FieldName" in d.message for d in bag.errors)
    assert len([d for d in bag.warnings if d.code == "W002_IGNORED_MASKED_CELL"]) == 3

    # Swapped header column order -> E001_BAD_HEADER
    swap_xlsx = tmp_path / "swap.xlsx"
    generate_block_template(swap_xlsx, module_name="swap")
    wbs = load_workbook_checked(swap_xlsx)
    wss = wbs["Sheet1"]
    wss.cell(10, 2, "RegName")
    wss.cell(10, 3, "Offset")
    save_workbook_atomic(wbs, swap_xlsx, overwrite=True)
    bag_s = DiagnosticBag()
    load_sheet(swap_xlsx, bag_s)
    assert any(d.code == "E001_BAD_HEADER" and "列序错位" in d.message for d in bag_s.errors)

    # Deleted header column -> E001_BAD_HEADER
    del_xlsx = tmp_path / "del_col.xlsx"
    generate_block_template(del_xlsx, module_name="del_col")
    wbd = load_workbook_checked(del_xlsx)
    wsd = wbd["Sheet1"]
    wsd.cell(10, 11, "")  # delete Desc
    save_workbook_atomic(wbd, del_xlsx, overwrite=True)
    bag_d = DiagnosticBag()
    load_sheet(del_xlsx, bag_d)
    assert any(d.code == "E001_BAD_HEADER" and "缺少必要列" in d.message for d in bag_d.errors)


def test_audit3_extra_trailing_col_cont_rsvd_props_and_prop_both_cj(tmp_path: Path):
    xlsx = tmp_path / "a3_loader.xlsx"
    generate_block_template(xlsx, module_name="a3_loader")
    wb = load_workbook_checked(xlsx)
    ws = wb["Sheet1"]
    # Col 12 (L): duplicate canonical header 'Desc' -> W001 (P1-4)
    ws.cell(10, 12, "Desc")
    ws.cell(11, 1, "REG")
    ws.cell(11, 2, "0x0")
    ws.cell(11, 3, "CTRL")
    ws.cell(11, 4, "en")
    ws.cell(11, 5, "[0]")
    ws.cell(11, 6, "RW")
    ws.cell(11, 7, "0")
    # Continuation rsvd with RDL_Props filled -> W002 (P1-5)
    ws.cell(12, 4, "rsvd")
    ws.cell(12, 5, "[7:1]")
    ws.cell(12, 10, "swmod")
    # PROP with BOTH C and J filled -> W002 hint says C ignored (NOT fallback)
    ws.cell(13, 1, "PROP")
    ws.cell(13, 3, "ignored_c;")
    ws.cell(13, 10, "lsb0;")
    save_workbook_atomic(wb, xlsx, overwrite=True)

    bag = DiagnosticBag()
    sheet = load_sheet(xlsx, bag)
    assert sheet is not None
    parse_block_sheet(sheet, load_access_map(), bag)
    assert any(d.code == "W001_UNKNOWN_COL" and "超出标准" in d.message for d in bag.warnings)
    w002 = [d for d in bag.warnings if d.code == "W002_IGNORED_MASKED_CELL"]
    assert any(d.loc.row == 12 and d.loc.col == "J" for d in w002)
    prop_w = [d for d in w002 if d.loc.row == 13 and d.loc.col == "C"]
    assert prop_w and "已读取 J" in (prop_w[0].hint or "")



