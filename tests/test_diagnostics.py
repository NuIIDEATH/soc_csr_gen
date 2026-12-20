from __future__ import annotations

from pathlib import Path

from csr_gen.block_parser import parse_block_sheet
from csr_gen.config import load_access_map
from csr_gen.diagnostics import DiagnosticBag
from csr_gen.expander import expand_block
from csr_gen.loader import load_sheet, load_workbook_checked
from csr_gen.template_gen import generate_block_template, save_workbook_atomic
from csr_gen.validator import validate_block


def test_multi_error_aggregation_in_one_lint(tmp_path: Path):
    xlsx = tmp_path / "errors.xlsx"
    generate_block_template(xlsx)
    wb = load_workbook_checked(xlsx)
    ws = wb["Sheet1"]

    rows = [
        # Row 11: valid reg at 0x0000
        ["REG", "0x0000", "REG_A", "f0", "[7:0]", "RW", "0", "", "", "", ""],
        # Row 12: bit overlap with f0 (E102)
        ["", "", "", "f1", "[11:4]", "RW", "0", "", "", "", ""],
        # Row 13: duplicate field name f0 (E003)
        ["", "", "", "f0", "[15:12]", "RW", "0", "", "", "", ""],
        # Row 14: reset overflow (E103)
        ["", "", "", "f2", "[19:16]", "RW", "0xFF", "", "", "", ""],
        # Row 15: unknown access (E106)
        ["", "", "", "f3", "[23:20]", "RW_BOGUS", "0", "", "", "", ""],
        # Row 16: bit out of range on explicit regwidth=32 (E101)
        ["", "", "", "f4", "[35:32]", "RW", "0", "", "", "reg:regwidth=32", ""],
        # Row 17: addr overlap with REG_A (E203)
        ["REG", "0x0000", "REG_B", "x", "[0]", "RW", "0", "", "", "", ""],
        # Row 18: unaligned offset (E204)
        ["REG", "0x0002", "REG_C", "x", "[0]", "RW", "0", "", "", "", ""],
        # Row 19: EXT_REG with Shadow (E105)
        ["EXT_REG", "0x0010", "FIFO_R", "d", "[7:0]", "WO", "0", "W", "", "", ""],
        # Row 20: MEM unaligned (E201) — 64B needs 64B alignment
        ["MEM", "0x0014", "BAD_MEM[16]", "", "32", "RW", "", "", "", "", ""],
        # Row 21: uncached formula (E005)
        ["REG", "0x0100", "FRM_REG", "y", "[0]", "RO", "", "", "", "", ""],
        # Row 22: undefined enum (E303)
        ["REG", "0x0104", "ENUM_REG", "m", "[1:0]", "RW", "0", "", "NO_SUCH_ENUM", "", ""],
        # Row 23: bad shadow trigger (E301)
        ["REG", "0x0108", "SHD_REG", "v", "[0]", "RW", "0", "W:missing_trig", "", "", ""],
        # Row 24: reserved keyword name (E002)
        ["REG", "0x010C", "field", "v", "[0]", "RW", "0", "", "", "", ""],
    ]
    for i, vals in enumerate(rows):
        r = 11 + i
        for c, v in enumerate(vals, start=1):
            if v != "":
                ws.cell(r, c, v)
    # Put an uncached formula in Row 21 Col B
    ws.cell(21, 2, "=0x100+4")
    # Unclosed REGFILE
    ws.cell(25, 1, "REGFILE")
    ws.cell(25, 3, "OPEN_RF")
    save_workbook_atomic(wb, xlsx, overwrite=True)

    cfg = load_access_map()
    bag = DiagnosticBag()
    sheet = load_sheet(xlsx, bag)
    assert sheet is not None
    block = parse_block_sheet(sheet, cfg, bag)
    assert block is not None
    expand_block(block, cfg, bag)
    validate_block(block, cfg, bag)

    error_codes = {d.code for d in bag.errors}
    expected = {
        "E005_UNCACHED_FORMULA",
        "E002_INVALID_IDENT",
        "E003_DUPLICATE_NAME",
        "E004_REGFILE_BALANCE",
        "E101_BIT_OUT_OF_RANGE",
        "E102_BIT_OVERLAP",
        "E103_RESET_INVALID",
        "E105_EXT_REG_SHADOW",
        "E106_UNKNOWN_ACCESS",
        "E201_MEM_UNALIGNED",
        "E203_ADDR_OVERLAP",
        "E204_OFFSET_UNALIGNED",
        "E301_BAD_SHADOW_TRIGGER",
        "E303_ENUM_INVALID",
    }
    missing = expected - error_codes
    assert not missing, f"Missing error codes: {missing}\nGot: {error_codes}\n{bag.format_text(color=False)}"

    # Verify related_loc on overlap errors
    ov_diags = [d for d in bag.errors if d.code in ("E102_BIT_OVERLAP", "E203_ADDR_OVERLAP")]
    assert all(d.related_loc is not None for d in ov_diags)


def test_diagnostics_sorting_summary_and_pipe_sheet_sourcemap(tmp_path: Path):
    import json

    from csr_gen.diagnostics import SourceLoc, SourceMap, format_src_marker

    bag = DiagnosticBag()
    bag.error("E1", SourceLoc(file="b.xlsx", row=20, col="10"), "err b20")
    bag.warn("W1", SourceLoc(file="a.xlsx", row=5, col="2"), "warn a5")
    bag.error("E2", SourceLoc(file="b.xlsx", row=20, col="2"), "err b20 col2")

    txt = bag.format_text(color=False)
    assert txt.index("a.xlsx") < txt.index("Col 2") < txt.index("Col 10")
    assert "校验完成: 2 errors, 1 warnings" in txt

    jdata = json.loads(bag.format_json())
    assert [d["code"] for d in jdata["diagnostics"]] == ["W1", "E2", "E1"]

    # Pipe in Sheet name round-trips cleanly through format_src_marker & SourceMap
    loc_pipe = SourceLoc(file="demo.xlsx", sheet="ISP|Top", row=15, col="C", context="Reg 'A|B'")
    marker = format_src_marker(loc_pipe)
    sm = SourceMap()
    rdl_p = tmp_path / "pipe.rdl"
    sm.register_file(rdl_p, f"{marker}\nreg A {{}};\n")
    resolved, _ = sm.resolve(rdl_p, 2)
    assert resolved is not None
    assert resolved.sheet == "ISP|Top"
    assert resolved.context == "Reg 'A|B'"

