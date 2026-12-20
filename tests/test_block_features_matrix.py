from __future__ import annotations

from pathlib import Path

import pytest

from csr_gen.config import load_access_map
from csr_gen.diagnostics import DiagnosticBag
from csr_gen.loader import load_workbook_checked
from csr_gen.runner import build_block_ir, run_block_gen
from csr_gen.template_gen import generate_block_template, save_workbook_atomic


def _write_rows(xlsx: Path, module_name: str, rows: list[list[str]], header_overrides: dict[tuple[int, int], str] | None = None) -> Path:
    generate_block_template(xlsx, module_name=module_name)
    wb = load_workbook_checked(xlsx)
    ws = wb["Sheet1"]
    if header_overrides:
        for (r, c), v in header_overrides.items():
            ws.cell(r, c, v)
    for i, vals in enumerate(rows):
        r = 11 + i
        for c, v in enumerate(vals, start=1):
            if v != "":
                ws.cell(r, c, v)
    save_workbook_atomic(wb, xlsx, overwrite=True)
    return xlsx


def test_all_19_field_access_types_compile_to_rtl(tmp_path: Path):
    cfg = load_access_map()
    assert len(cfg.field_access) == 20

    rows: list[list[str]] = []
    for idx, (acc, spec) in enumerate(cfg.field_access.items()):
        rst = "" if spec.reset_policy == "forbidden" else "0"
        bits = "[3:0]" if acc in ("CNT_INC", "CNT_RO", "CNT_INC_RC", "CNT_INC_W1C", "CNT_UPDN", "RC_WE") else "[0]"
        rows.append(["REG", f"0x{idx * 4:04X}", f"R_{acc}", f"f_{acc.lower()}", bits, acc, rst, "", "", "", spec.desc])

    xlsx = _write_rows(tmp_path / "all_acc.xlsx", "all_acc", rows)
    out = tmp_path / "out"
    code, bag, _ = run_block_gen(xlsx, out, targets=["rdl", "rtl"])
    assert code == 0, f"Failed for all 19 access types:\n{bag.format_text(color=False)}"
    assert (out / "rtl" / "all_acc.sv").exists()


def test_reset_policy_and_width_mismatch(tmp_path: Path):
    rows = [
        ["REG", "0x0", "R_POL", "req_miss", "[0]", "RW", "", "", "", "", ""],
        ["", "", "", "forb_set", "[1]", "RO", "0", "", "", "", ""],
        ["", "", "", "opt_empty", "[2]", "RO_WE", "", "", "", "", ""],
        ["", "", "", "opt_val", "[3]", "RO_WE", "1", "", "", "", ""],
        ["", "", "", "zero_empty", "[4]", "W1P", "", "", "", "", ""],
        ["", "", "", "zero_bad", "[5]", "W1P", "1", "", "", "", ""],
        ["", "", "", "w_mis", "[9:6]", "RW", "8'h1", "", "", "", ""],
    ]
    xlsx = _write_rows(tmp_path / "rst_pol.xlsx", "rst_pol", rows)
    bag = DiagnosticBag()
    build_block_ir(xlsx, load_access_map(), bag)
    e103 = [d for d in bag.errors if d.code == "E103_RESET_INVALID"]
    assert len(e103) == 3  # req_miss, forb_set, zero_bad
    assert any(d.code == "W103_RESET_WIDTH_MISMATCH" for d in bag.warnings)


def test_intr_full_matrix_and_errors(tmp_path: Path):
    # Valid matrix: aliases INTR2/3/4 + mask/clr + halten + haltmask + custom stride/suffix
    rows = [
        ["INTR2", "0x0000", "I2", "ev", "[0]", "POS", "", "", "", "", ""],
        ["INTR3", "0x0010", "I3", "ev", "[0]", "NEG", "", "", "", "", ""],
        ["INTR4", "0x0020", "I4", "ev", "[0]", "BOTH", "", "", "", "", ""],
        ["INTR(raw,mask,clr)", "0x0040", "IMC", "ev", "[0]", "LEVEL", "", "", "", "", ""],
        ["INTR(raw,en,halten)", "0x0060", "IEH", "ev", "[0]", "NONSTICKY", "", "", "", "", ""],
        ["INTR(raw,mask,haltmask)", "0x0080", "IMH", "", "", "", "", "", "", "stride=0x8; suffix=R,M,H", "custom"],
        ["", "", "", "ev", "[0]", "POS", "", "", "", "", ""],
    ]
    xlsx = _write_rows(tmp_path / "intr_ok.xlsx", "intr_ok", rows)
    code, bag, hints = run_block_gen(xlsx, tmp_path / "out_intr", targets=["rdl", "rtl"])
    assert code == 0, bag.format_text(color=False)
    assert len(hints) == 1  # from INTR4 (stat)
    rdl_text = (tmp_path / "out_intr" / "rdl" / "intr_ok.rdl").read_text(encoding="utf-8")
    assert "IMH_R" in rdl_text and "IMH_M" in rdl_text and "IMH_H" in rdl_text

    # Invalid INTR cases
    bad_rows = [
        ["INTR(en,mask)", "0x0", "BAD1", "e", "[0]", "POS", "", "", "", "", ""],
        ["INTR(raw,raw)", "0x10", "BAD2", "e", "[0]", "POS", "", "", "", "", ""],
        ["INTR(raw,en)", "0x20", "BAD3", "wide", "[1:0]", "POS", "", "", "", "", ""],
        ["INTR(raw,en)", "0x30", "BAD4", "e", "[0]", "BADEDGE", "", "", "", "", ""],
        ["INTR(raw,en)", "0x40", "BAD5", "", "", "", "", "", "", "suffix=ONLYONE", ""],
        ["", "", "", "e", "[0]", "POS", "", "", "", "", ""],
    ]
    bad_xlsx = _write_rows(tmp_path / "intr_bad.xlsx", "intr_bad", bad_rows)
    bag_bad = DiagnosticBag()
    build_block_ir(bad_xlsx, load_access_map(), bag_bad)
    e104 = [d for d in bag_bad.errors if d.code == "E104_INTR_INVALID"]
    assert len(e104) >= 5


def test_regfile_ext_regfile_rsvd_and_enum(tmp_path: Path):
    rows = [
        ["ENUM", "", "MODE_E", "IDLE", "", "", "0", "", "", "", "Idle"],
        ["", "", "", "RUN", "", "", "1", "", "", "", "Run"],
        ["REGFILE", "0x0000", "CH[2]+=0x20", "", "", "", "", "", "", "", "Channel file"],
        ["REG", "0x0", "CFG", "mode", "[1:0]", "RW", "0", "", "MODE_E", "", ""],
        ["END_REGFILE", "", "", "", "", "", "", "", "", "", ""],
        ["RSVD", "0x0040", "GAP_HOLE", "", "0x40", "", "", "", "", "", "gap"],
        ["RSVD(razwi)", "0x0080", "RAZWI_SP", "", "0x10", "", "", "", "", "", "razwi"],
        ["RSVD(blackbox)", "0x0100", "BB_SP", "", "0x100", "", "", "", "", "", "blackbox"],
    ]
    xlsx = _write_rows(tmp_path / "rf_rsvd.xlsx", "rf_rsvd", rows)
    code, bag, _ = run_block_gen(xlsx, tmp_path / "out_rf", targets=["rdl", "rtl"])
    assert code == 0, bag.format_text(color=False)
    rdl = (tmp_path / "out_rf" / "rdl" / "rf_rsvd.rdl").read_text(encoding="utf-8")
    assert "enum MODE_E" in rdl
    assert "RSVD(gap) GAP_HOLE" in rdl
    assert "RAZWI_SP" in rdl
    assert "external mem" in rdl and "BB_SP" in rdl

    # Error cases: extra END_REGFILE, E202 stride too small, E205 non-multiple, E303 enum overflow
    bad_rows = [
        ["END_REGFILE", "", "", "", "", "", "", "", "", "", ""],
        ["ENUM", "", "SMALL_E", "BIG", "", "", "5", "", "", "", ""],
        ["REG", "0x0", "ARR[2]+=0x2", "m", "[1:0]", "RW", "0", "", "SMALL_E", "", ""],
        ["RSVD(razwi)", "0x10", "BAD_RAZWI", "", "0x6", "", "", "", "", "", ""],
    ]
    bad_xlsx = _write_rows(tmp_path / "rf_bad.xlsx", "rf_bad", bad_rows)
    bag_bad = DiagnosticBag()
    build_block_ir(bad_xlsx, load_access_map(), bag_bad)
    codes = {d.code for d in bag_bad.errors}
    assert {"E004_REGFILE_BALANCE", "E202_STRIDE_TOO_SMALL", "E205_RSVD_SIZE_INVALID", "E303_ENUM_INVALID"} <= codes


def test_props_unset_wide_reg_parity_wire_and_bad_resetsignal(tmp_path: Path):
    rows = [
        ["SIGNAL", "", "no_rst_sig", "", "", "", "", "", "", "activehigh", ""],
        ["REG", "0x0", "WIDE_R", "w", "[47:0]", "RO", "", "", "", "", ""],
        ["REG", "0x10", "WIRE_P", "p", "[0]", "RO", "", "", "", "paritycheck=true", ""],
        ["REG", "0x14", "BAD_RST1", "a", "[0]", "RW", "0", "", "", "resetsignal=ghost_rst", ""],
        ["REG", "0x18", "BAD_RST2", "b", "[0]", "RW", "0", "", "", "resetsignal=no_rst_sig", ""],
    ]
    xlsx = _write_rows(tmp_path / "misc_chk.xlsx", "misc_chk", rows)
    bag = DiagnosticBag()
    build_block_ir(xlsx, load_access_map(), bag)
    assert any(d.code == "W101_WIDE_REG_INFERRED" for d in bag.warnings)
    assert any(d.code == "W107_PARITY_ON_WIRE" for d in bag.warnings)
    assert len([d for d in bag.errors if d.code == "E302_BAD_RESET_SIGNAL"]) == 2


@pytest.mark.parametrize(
    ("cpuif", "rst_name", "regwidth", "bad_addr", "bad_rw"),
    [
        ("axi4-lite-flat", "arst_n", "32", "true", "true"),
        ("apb3-flat", "NONE", "32", "false", "false"),
        ("passthrough", "rst_hi", "64", "false", "true"),
    ],
)
def test_header_variants_rtl_gen(
    tmp_path: Path,
    cpuif: str,
    rst_name: str,
    regwidth: str,
    bad_addr: str,
    bad_rw: str,
):
    rows = [["REG", "0x0", "CTRL", "en", "[0]", "RW", "0", "", "", "", ""]]
    hdr = {
        (3, 2): regwidth,
        (4, 2): rst_name,
        (4, 3): "sync_high" if rst_name == "rst_hi" else "async_low",
        (5, 2): cpuif,
        (6, 2): bad_addr,
        (7, 2): bad_rw,
    }
    xlsx = _write_rows(tmp_path / f"hdr_{cpuif}.xlsx", f"hdr_{cpuif.replace('-', '_')}", rows, header_overrides=hdr)
    out = tmp_path / f"out_{cpuif}"
    code, bag, _ = run_block_gen(xlsx, out, targets=["rdl", "rtl"])
    assert code == 0, bag.format_text(color=False)
    rdl = (out / "rdl" / f"hdr_{cpuif.replace('-', '_')}.rdl").read_text(encoding="utf-8")
    if rst_name == "NONE":
        assert "cpuif_reset;" not in rdl
    else:
        assert rst_name in rdl


def test_batch_b_audit_regressions(tmp_path: Path):
    # 1. INTR first row with field + stride/suffix + Reset=0/1 + backward ENUM/SIGNAL + EXT_REG empty Reset + cross-scope Shadow
    rows = [
        ["REG", "0x0000", "CTRL", "mode", "[1:0]", "RW", "0", "W:late_trig", "LATE_E", "reg:shared", ""],
        ["REGFILE", "0x0010", "RF", "", "", "", "", "", "", "rf:alignment=4", ""],
        ["REG", "0x0", "INNER", "v", "[7:0]", "RW", "0", "W:late_trig", "", "resetsignal=arst_n", ""],
        ["END_REGFILE", "", "", "", "", "", "", "", "", "", ""],
        ["INTR(raw,mask,stat)", "0x0020", "IRQ", "ev0", "[0]", "POS", "1", "", "", "stride=0x8; suffix=R,M,S", ""],
        ["", "", "", "ev1", "[1]", "POS", "", "", "", "", ""],
        ["EXT_REG", "0x0040", "FIFO", "data", "[31:0]", "WO", "", "", "", "", "EXT_REG allows empty Reset"],
        # ENUM and SIGNAL defined at bottom of table (backward reference!)
        ["ENUM", "", "LATE_E", "A", "", "", "0", "", "", "", ""],
        ["", "", "", "B", "", "", "1", "", "", "", ""],
        ["SIGNAL", "", "late_trig", "", "", "", "", "", "", "activehigh", ""],
    ]
    xlsx = _write_rows(tmp_path / "batch_b_ok.xlsx", "batch_b_ok", rows)
    out = tmp_path / "out_b_ok"
    code, bag, hints = run_block_gen(xlsx, out, targets=["rdl", "rtl"])
    assert code == 0, bag.format_text(color=False)
    rdl = (out / "rdl" / "batch_b_ok.rdl").read_text(encoding="utf-8")
    assert "reg:shared" not in rdl and "rf:alignment" not in rdl
    assert "CTRL->wbuffer_trigger = late_trig;" in rdl
    assert "RF.INNER->wbuffer_trigger = late_trig;" in rdl
    assert "RF.INNER.v->resetsignal = arst_n;" in rdl
    # Concrete field names in stat_assign_hints
    assert any("IRQ_S.ev0.next" in h for h in hints)
    assert any("IRQ_S.ev1.next" in h for h in hints)

    # 2. Invalid cases: regular REG using POS/RAZWI, empty reg, empty enum, NONSTICKY+force, we=false, unknown @cpulf
    bad_rows = [
        ["REG", "0x0", "BAD_ACC", "f0", "[0]", "POS", "0", "", "", "", ""],
        ["", "", "", "f1", "[1]", "RAZWI", "0", "", "", "", ""],
        ["REG", "0x4", "EMPTY_REG", "", "", "", "", "", "", "", "no fields"],
        ["ENUM", "", "EMPTY_E", "", "", "", "", "", "", "", ""],
        ["INTR(raw,en,force)", "0x10", "NS_BAD", "ev", "[0]", "NONSTICKY", "", "", "", "", ""],
        ["REG", "0x30", "WE_FALSE", "w", "[0]", "RO", "", "", "", "we=false; paritycheck=true", ""],
    ]
    bad_xlsx = _write_rows(tmp_path / "batch_b_bad.xlsx", "batch_b_bad", bad_rows)
    wb = load_workbook_checked(bad_xlsx)
    ws = wb["Sheet1"]
    ws.cell(9, 1, "@cpulf")  # typo header -> W001
    ws.cell(9, 2, "apb4-flat")
    save_workbook_atomic(wb, bad_xlsx, overwrite=True)

    bag_bad = DiagnosticBag()
    build_block_ir(bad_xlsx, load_access_map(), bag_bad)
    err_codes = {d.code for d in bag_bad.errors}
    warn_codes = {d.code for d in bag_bad.warnings}
    assert "E106_UNKNOWN_ACCESS" in err_codes
    assert "E012_BAD_SYNTAX" in err_codes  # EMPTY_REG
    assert "E303_ENUM_INVALID" in err_codes  # EMPTY_E
    assert "E104_INTR_INVALID" in err_codes  # NONSTICKY + force
    assert "W107_PARITY_ON_WIRE" in warn_codes  # we=false must NOT count as we=True
    assert "W001_UNKNOWN_COL" in warn_codes  # @cpulf


def test_audit2_batch1_block_regressions(tmp_path: Path):
    # 1. INTR inside REGFILE with resetsignal=arst_n, NONSTICKY + resetsignal, stat + hwclr,
    #    INTR(raw,en,stat,force) Reset=1, INTR(raw,mask) Reset=0, Desc+RDL_Props desc, INTR bit [64]
    rows = [
        ["REGFILE", "0x0000", "SUB_RF", "", "", "", "", "", "", "", ""],
        ["INTR(raw,en,stat,force)", "0x0", "RF_IRQ", "ev0", "[0]", "POS", "1", "", "", "resetsignal=arst_n; hwclr", ""],
        ["INTR(raw,stat)", "0x20", "NS_IRQ", "ns0", "[0]", "NONSTICKY", "", "", "", "resetsignal=arst_n; hwclr", ""],
        ["END_REGFILE", "", "", "", "", "", "", "", "", "", ""],
        ["INTR(raw,mask)", "0x0040", "MASK_IRQ", "m0", "[0]", "POS", "0", "", "", "", ""],
        ["REG", "0x0050", "DESC_R", "f", "[0]", "RW", "0", "", "", 'desc="override_desc"', "col_desc"],
        ["INTR(raw,en)", "0x0060", "WIDE_IRQ", "w64", "[64]", "POS", "", "", "", "", ""],
        ["REG", "0x00A0", "SHD_RF", "v", "[0]", "RW", "0", "W:SUB_RF.RF_IRQ_RAW", "", "", ""],
        ["REG", "0x00A4", "SHD_PROP", "v", "[0]", "RW", "0", "", "", "buffer_writes; wbuffer_trigger=SUB_RF.RF_IRQ_RAW", ""],
    ]
    xlsx = _write_rows(tmp_path / "a2_b1_ok.xlsx", "a2_b1_ok", rows)
    out = tmp_path / "out_a2_b1"
    code, bag, _ = run_block_gen(xlsx, out, targets=["rdl", "rtl"])
    assert code == 0, bag.format_text(color=False)
    rdl = (out / "rdl" / "a2_b1_ok.rdl").read_text(encoding="utf-8")
    assert "SUB_RF.RF_IRQ_RAW.ev0->resetsignal = arst_n;" in rdl
    assert "override_desc" in rdl and "col_desc" not in rdl
    assert "regwidth = 128;" in rdl  # bit [64] -> 128-bit INTR

    # 2. Invalid regwidth=24 (E012), bad RegFile.reg / [idx] / RDL_Props E301, empty REGFILE (W004)
    bad_rows = [
        ["REGFILE", "0x0", "RF_EMPTY", "", "", "", "", "", "", "", ""],
        ["END_REGFILE", "", "", "", "", "", "", "", "", "", ""],
        ["REGFILE", "0x10", "RF_A[2]", "", "", "", "", "", "", "", ""],
        ["REG", "0x0", "R0", "f0", "[0]", "RW", "0", "", "", "", ""],
        ["END_REGFILE", "", "", "", "", "", "", "", "", "", ""],
        ["REG", "0x20", "BAD_W", "x", "[7:0]", "RW", "0", "", "", "regwidth=24", ""],
        ["REG", "0x24", "BAD_T1", "x", "[0]", "RW", "0", "W:RF_A[0].NO_REG", "", "", ""],
        ["REG", "0x28", "BAD_T2", "x", "[0]", "RW", "0", "", "", "buffer_writes; wbuffer_trigger=GHOST_SIG", ""],
    ]
    bad_xlsx = _write_rows(tmp_path / "a2_b1_bad.xlsx", "a2_b1_bad", bad_rows)
    bag_b = DiagnosticBag()
    build_block_ir(bad_xlsx, load_access_map(), bag_b)
    err_codes = {d.code for d in bag_b.errors}
    warn_codes = {d.code for d in bag_b.warnings}
    assert "E012_BAD_SYNTAX" in err_codes  # regwidth=24
    assert len([d for d in bag_b.errors if d.code == "E301_BAD_SHADOW_TRIGGER"]) == 2
    assert "W004_EMPTY_SCOPE" in warn_codes


def test_audit3_block_indexed_shadow_intr_regwidth_mem_dedup_and_neg_regwidth(tmp_path: Path):
    # 1. Sub-REGFILE reg referencing parent array `W:CH_CFG[0]` & `W:RF_A[0].R0`,
    #    explicit INTR reg:regwidth=64, WIDE_IRQ bit [64] -> W101,
    #    detailed INTR reset/prop assertions, MEM sw=r override no duplicate
    rows = [
        ["REG", "0x0000", "CH_CFG[2]+=0x4", "en", "[0]", "RW", "0", "", "", "", ""],
        ["REGFILE", "0x0010", "RF_A[2]+=0x10", "", "", "", "", "", "", "", ""],
        ["REG", "0x0", "R0", "v", "[0]", "RW", "0", "", "", "", ""],
        ["END_REGFILE", "", "", "", "", "", "", "", "", "", ""],
        ["REGFILE", "0x0040", "RF_B", "", "", "", "", "", "", "", ""],
        ["REG", "0x0", "SHD1", "d", "[7:0]", "RW", "0", "W:CH_CFG[0]", "", "", ""],
        ["REG", "0x4", "SHD2", "d", "[7:0]", "RW", "0", "W:RF_A[0].R0", "", "", ""],
        ["END_REGFILE", "", "", "", "", "", "", "", "", "", ""],
        ["INTR(raw,en,stat,force)", "0x0060", "IRQ64", "", "", "", "", "", "", "reg:regwidth=64; reg:accesswidth=32", ""],
        ["", "", "", "e0", "[0]", "POS", "1", "", "", "hwclr", ""],
        ["INTR(raw,mask)", "0x0090", "MASK_I", "m0", "[0]", "POS", "0", "", "", "", ""],
        ["INTR(raw,en)", "0x00A0", "WIDE_I", "w64", "[64]", "POS", "", "", "", "", ""],
        ["MEM", "0x0400", "LUT_RO[64]", "", "32", "RW", "", "", "", "sw=r", "override sw=r"],
    ]
    xlsx = _write_rows(tmp_path / "a3_ok.xlsx", "a3_ok", rows)
    out = tmp_path / "out_a3"
    code, bag, _ = run_block_gen(xlsx, out, targets=["rdl", "rtl"])
    assert code == 0, bag.format_text(color=False)
    assert any(d.code == "W101_WIDE_REG_INFERRED" for d in bag.warnings)

    rdl = (out / "rdl" / "a3_ok.rdl").read_text(encoding="utf-8")
    assert "RF_B.SHD1->wbuffer_trigger = CH_CFG[0];" in rdl
    assert "RF_B.SHD2->wbuffer_trigger = RF_A[0].R0;" in rdl
    # Detailed INTR assertions
    en_blk = rdl.split("} IRQ64_EN", 1)[0].rsplit("reg {", 1)[-1]
    assert "reset = 0x1;" in en_blk
    raw_blk = rdl.split("} IRQ64_RAW", 1)[0].rsplit("reg {", 1)[-1]
    assert "reset = 0x0;" in raw_blk
    frc_blk = rdl.split("} IRQ64_FORCE", 1)[0].rsplit("reg {", 1)[-1]
    assert "reset = 0x0;" in frc_blk
    stat_blk = rdl.split("} IRQ64_STAT", 1)[0].rsplit("reg {", 1)[-1]
    assert "reset =" not in stat_blk and "hwclr" not in stat_blk
    mask_blk = rdl.split("} MASK_I_MASK", 1)[0].rsplit("reg {", 1)[-1]
    assert "reset = 0x0;" in mask_blk
    # MEM sw=r not duplicated
    mem_blk = rdl.split("} LUT_RO", 1)[0].rsplit("external mem {", 1)[-1]
    assert mem_blk.count("sw =") == 1 and "sw = r;" in mem_blk

    # 2. regwidth=-8 does not produce inverted address interval overlap (P1-10)
    bad_rows = [
        ["REG", "0x0", "R_NEG", "x", "[7:0]", "RW", "0", "", "", "regwidth=-8", ""],
        ["REG", "0x4", "R_OK", "y", "[7:0]", "RW", "0", "", "", "", ""],
    ]
    bad_xlsx = _write_rows(tmp_path / "neg_rw.xlsx", "neg_rw", bad_rows)
    bag_n = DiagnosticBag()
    build_block_ir(bad_xlsx, load_access_map(), bag_n)
    assert any(d.code == "E012_BAD_SYNTAX" for d in bag_n.errors)
    assert not any(d.code == "E203_ADDR_OVERLAP" for d in bag_n.errors)



