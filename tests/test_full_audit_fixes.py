from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import openpyxl
import pytest
from click.testing import CliRunner
from openpyxl.worksheet.formula import ArrayFormula

from csr_gen.cli import main
from csr_gen.config import load_access_map
from csr_gen.diagnostics import DiagnosticBag
from csr_gen.importers.ral_importer import _eval_sv_int
from csr_gen.loader import load_workbook_checked
from csr_gen.map_runner import run_map_doc, run_map_lint
from csr_gen.runner import build_block_ir, run_block_gen
from csr_gen.template_gen import generate_block_template, generate_map_template, save_workbook_atomic


def _write_block(path: Path, module_name: str, rows: list[list[str]], *, parity: bool = False) -> Path:
    generate_block_template(path, module_name=module_name, overwrite=True)
    wb = load_workbook_checked(path)
    ws = wb["Sheet1"]
    if parity:
        ws.cell(8, 2, "true")
    for idx, vals in enumerate(rows, start=11):
        for col, val in enumerate(vals, start=1):
            if val != "":
                ws.cell(idx, col, val)
    save_workbook_atomic(wb, path, overwrite=True)
    return path


def _write_map(path: Path, module_name: str, rows: list[list[str]]) -> Path:
    generate_map_template(path, module_name=module_name, overwrite=True)
    wb = load_workbook_checked(path)
    ws = wb["Sheet1"]
    ws.cell(2, 2, module_name)
    for idx, vals in enumerate(rows, start=6):
        for col, val in enumerate(vals, start=1):
            if val != "":
                ws.cell(idx, col, val)
    save_workbook_atomic(wb, path, overwrite=True)
    return path


# ---------------------------------------------------------------------------
# Block Pipeline Fixes (B1 - B14)
# ---------------------------------------------------------------------------


def test_b1_secondary_resetsignal_without_field_reset_compiles(tmp_path: Path):
    xlsx = _write_block(
        tmp_path / "sec_rst.xlsx",
        "sec_rst",
        [
            ["SIGNAL", "", "soft_rst", "", "", "", "", "", "", "activelow; async"],
            ["REG", "0x0", "CTRL", "en", "[0]", "RW", "0", "", "", "resetsignal=soft_rst"],
        ],
    )
    out = tmp_path / "out_rst"
    code, bag, _ = run_block_gen(xlsx, out, targets=["rdl", "rtl"])
    assert code == 0, bag.format_text(color=False)
    rdl = (out / "rdl" / "sec_rst.rdl").read_text(encoding="utf-8")
    assert "CTRL.en->resetsignal = soft_rst;" in rdl


def test_b2_array_regfile_trailing_rsvd_gap_materializes_stride(tmp_path: Path):
    xlsx = _write_block(
        tmp_path / "rf_gap.xlsx",
        "rf_gap",
        [
            ["REGFILE", "0x0", "CH[4]"],
            ["REG", "0x0", "A", "f0", "[31:0]", "RW", "0"],
            ["RSVD", "", "PAD", "", "0x10"],
            ["END_REGFILE"],
            ["REG", "", "AFTER", "f1", "[31:0]", "RW", "0"],
        ],
    )
    out = tmp_path / "out_rf"
    code, bag, _ = run_block_gen(xlsx, out, targets=["rdl"])
    assert code == 0, bag.format_text(color=False)
    rdl = (out / "rdl" / "rf_gap.rdl").read_text(encoding="utf-8")
    assert "} CH[4] @ 0x0 += 0x14;" in rdl
    assert "} AFTER @ 0x50;" in rdl


def test_b3_rsvd_first_row_no_spurious_w002_and_cont_row_ignored(tmp_path: Path):
    # First row rsvd with valid reg prop must NOT emit W002
    xlsx1 = _write_block(
        tmp_path / "rsvd_first.xlsx",
        "rsvd_first",
        [
            ["REG", "0x0", "R0", "rsvd", "[31:16]", "", "", "", "", "regwidth=64"],
            ["", "", "", "f0", "[15:0]", "RW", "0"],
        ],
    )
    bag1 = DiagnosticBag()
    ir1 = build_block_ir(xlsx1, load_access_map(), bag1)
    assert not bag1.has_errors()
    assert not bag1.has_warnings(), bag1.format_text(color=False)
    assert ir1.children[0].regwidth == 64

    # Continuation row rsvd with J prop warns W002 and MUST NOT mutate parent regwidth
    xlsx2 = _write_block(
        tmp_path / "rsvd_cont.xlsx",
        "rsvd_cont",
        [
            ["REG", "0x0", "R0", "f0", "[15:0]", "RW", "0"],
            ["", "", "", "rsvd", "[31:16]", "", "", "", "", "regwidth=64"],
        ],
    )
    bag2 = DiagnosticBag()
    ir2 = build_block_ir(xlsx2, load_access_map(), bag2)
    assert not bag2.has_errors()
    assert any(d.code == "W002_IGNORED_MASKED_CELL" for d in bag2.warnings)
    assert ir2.children[0].regwidth is None

    # First row rsvd with cross-scope prefix + non-reg unset
    xlsx3 = _write_block(
        tmp_path / "rsvd_bad.xlsx",
        "rsvd_bad",
        [
            ["REG", "0x0", "R0", "rsvd", "[31:16]", "", "", "", "", "!paritycheck; mem:mementries=4"],
            ["", "", "", "f0", "[15:0]", "RW", "0"],
        ],
    )
    bag3 = DiagnosticBag()
    build_block_ir(xlsx3, load_access_map(), bag3)
    assert any(d.code == "E012_BAD_SYNTAX" for d in bag3.errors)
    assert any(d.code == "W002_IGNORED_MASKED_CELL" for d in bag3.warnings)


def test_b4_b5_b6_b7_b8_b9_b10_b12_b13_b14_block_audit_fixes(tmp_path: Path):
    # B4: INTR event !reset and reset=0xFF overflow
    b4 = _write_block(
        tmp_path / "b4.xlsx",
        "b4",
        [
            ["INTR(raw,en)", "0x0", "IRQ", "e0", "[0]", "POS", "", "", "", "!reset"],
            ["", "", "", "e1", "[1]", "POS", "", "", "", "reset=0xFF"],
        ],
    )
    bag4 = DiagnosticBag()
    ir4 = build_block_ir(b4, load_access_map(), bag4)
    assert any(d.code == "E103_RESET_INVALID" for d in bag4.errors)
    assert ir4.children[0].fields[0].reset_val is None

    # B5: MEM and RSVD(blackbox) inside REGFILE rejected at front-end
    b5 = _write_block(
        tmp_path / "b5.xlsx",
        "b5",
        [
            ["REGFILE", "0x0", "RF0"],
            ["MEM", "0x0", "M0[4]", "", "32", "RW"],
            ["RSVD(blackbox)", "0x40", "BB0", "", "0x10"],
            ["REG", "0x80", "R0", "f", "[0]", "RW", "0"],
            ["END_REGFILE"],
        ],
    )
    bag5 = DiagnosticBag()
    build_block_ir(b5, load_access_map(), bag5)
    assert len([d for d in bag5.errors if d.code == "E012_BAD_SYNTAX"]) >= 2

    # B6: REGFILE & MEM !unset and cross-scope prefix validation
    b6 = _write_block(
        tmp_path / "b6.xlsx",
        "b6",
        [
            ["REGFILE", "0x0", "RF0", "", "", "", "", "", "", "rf:shared; !shared; field:sw=r"],
            ["REG", "0x0", "R0", "f", "[0]", "RW", "0"],
            ["END_REGFILE"],
            ["MEM", "0x100", "M0[4]", "", "32", "RW", "", "", "", "mem:sw=r; !sw; rf:shared"],
        ],
    )
    bag6 = DiagnosticBag()
    ir6 = build_block_ir(b6, load_access_map(), bag6)
    assert len([d for d in bag6.errors if d.code == "E012_BAD_SYNTAX"]) >= 2
    assert "shared" not in ir6.children[0].rdl_props
    assert "sw" not in ir6.children[1].rdl_props

    # B7: Shadow trigger unindexed array & indexed field -> E301
    b7 = _write_block(
        tmp_path / "b7.xlsx",
        "b7",
        [
            ["REG", "0x0", "ARR[4]", "go", "[3:0]", "RW", "0"],
            ["REG", "0x10", "R1", "a", "[0]", "RW", "0", "W:ARR"],
            ["REG", "0x14", "R2", "b", "[0]", "RW", "0", "W:ARR[0].go[0]"],
        ],
    )
    bag7 = DiagnosticBag()
    build_block_ir(b7, load_access_map(), bag7)
    assert len([d for d in bag7.errors if d.code == "E301_BAD_SHADOW_TRIGGER"]) == 2

    # B8: !reset on W1P (zero_only) -> E103
    b8 = _write_block(
        tmp_path / "b8.xlsx",
        "b8",
        [["REG", "0x0", "R0", "go", "[0]", "W1P", "0", "", "", "!reset"]],
    )
    bag8 = DiagnosticBag()
    build_block_ir(b8, load_access_map(), bag8)
    assert any(d.code == "E103_RESET_INVALID" for d in bag8.errors)

    # B9 + B10 + B12: !encode drops inline enum; REGFILE alignment honored; desc=true & desc="a" "b" compile
    b9_10_12 = _write_block(
        tmp_path / "b91012.xlsx",
        "b91012",
        [
            ["REG", "0x0", "R0", "f0", "[1:0]", "RW", "0", "", "0:A; 1:B", '!encode; desc=true'],
            ["", "", "", "f1", "[3:2]", "RW", "0", "", "", 'desc="a" "b"'],
            ["REGFILE", "", "RF0", "", "", "", "", "", "", "alignment=0x10"],
            ["REG", "0x0", "IN0", "x", "[0]", "RW", "0"],
            ["END_REGFILE"],
        ],
    )
    out9 = tmp_path / "out_b9"
    code9, bag9, _ = run_block_gen(b9_10_12, out9, targets=["rdl"])
    assert code9 == 0, bag9.format_text(color=False)
    rdl9 = (out9 / "rdl" / "b91012.rdl").read_text(encoding="utf-8")
    assert "enum R0_f0_e" not in rdl9
    assert 'desc = "true";' in rdl9
    assert r'desc = "\"a\" \"b\"";' in rdl9
    assert "} RF0 @ 0x10;" in rdl9

    # B13: REG with Shadow inside REGFILE(external) -> E105
    b13 = _write_block(
        tmp_path / "b13.xlsx",
        "b13",
        [
            ["REGFILE(external)", "0x0", "ERF"],
            ["REG", "0x0", "R0", "f", "[0]", "RW", "0", "W"],
            ["END_REGFILE"],
        ],
    )
    bag13 = DiagnosticBag()
    build_block_ir(b13, load_access_map(), bag13)
    assert any(d.code == "E105_EXT_REG_SHADOW" for d in bag13.errors)

    # B14: nonsticky in INTR RDL_Props -> E104
    b14 = _write_block(
        tmp_path / "b14.xlsx",
        "b14",
        [["INTR(raw,en)", "0x0", "IRQ", "e0", "[0]", "POS", "", "", "", "nonsticky"]],
    )
    bag14 = DiagnosticBag()
    build_block_ir(b14, load_access_map(), bag14)
    assert any(d.code == "E104_INTR_INVALID" for d in bag14.errors)


def test_b11_loader_detects_uncached_array_formula(tmp_path: Path):
    xlsx = _write_block(tmp_path / "arr_f.xlsx", "arr_f", [["REG", "0x0", "R0", "f", "[0]", "RW", "0"]])
    wb = load_workbook_checked(xlsx)
    ws = wb["Sheet1"]
    ws["C11"] = ArrayFormula("C11", '=CONCAT("R","0")')
    save_workbook_atomic(wb, xlsx, overwrite=True)
    bag = DiagnosticBag()
    build_block_ir(xlsx, load_access_map(), bag)
    assert any(d.code == "E005_UNCACHED_FORMULA" for d in bag.errors)


# ---------------------------------------------------------------------------
# Map, CLI, IP-XACT, Publish, Template Fixes (M-H1..M-L12)
# ---------------------------------------------------------------------------


def test_mh1_manifest_prunes_stale_owned_files_while_keeping_user_files(tmp_path: Path):
    b1 = _write_block(tmp_path / "b1.xlsx", "blk_one", [["REG", "0x0", "R0", "f", "[0]", "RW", "0"]])
    b2 = _write_block(tmp_path / "b2.xlsx", "blk_two", [["REG", "0x0", "R0", "f", "[0]", "RW", "0"]])
    mp = _write_map(
        tmp_path / "soc.xlsx",
        "soc",
        [
            ["SUBMAP", "u1", "0x0", "0x100", "XLSX", str(b1)],
            ["SUBMAP", "u2", "0x100", "0x100", "XLSX", str(b2)],
        ],
    )
    out = tmp_path / "out_prune"
    assert run_map_doc(mp, out, targets=["rdl", "summary"])[0] == 0
    assert (out / "rdl" / "blk_two.rdl").exists()

    # Add an unrelated manual note inside rdl/
    user_note = out / "rdl" / "manual_notes.txt"
    user_note.write_text("keep me", encoding="utf-8")

    # Remove u2 and rename map module to soc_v2 -> blk_two.rdl & old soc_addr_map.* pruned, manual_notes kept
    mp2 = _write_map(tmp_path / "soc.xlsx", "soc_v2", [["SUBMAP", "u1", "0x0", "0x100", "XLSX", str(b1)]])
    assert run_map_doc(mp2, out, targets=["rdl", "summary"])[0] == 0
    assert not (out / "rdl" / "blk_two.rdl").exists()
    assert not (out / "soc_addr_map.csv").exists()
    assert (out / "soc_v2_addr_map.csv").exists()
    assert user_note.read_text(encoding="utf-8") == "keep me"


def test_mh2_map_doc_failure_never_creates_out_cache(tmp_path: Path):
    sv = tmp_path / "r.sv"
    sv.write_text(
        """
class r0 extends uvm_reg;
  rand uvm_reg_field f;
  function new(string name="r0"); super.new(name, 32, 0); endfunction
  function void build(); f.configure(this, 8, 0, "RW", 0, 0, 1, 1, 0); endfunction
endclass
class blk extends uvm_reg_block;
  r0 rg;
  function void build();
    default_map = create_map("default_map", 0, 4, UVM_LITTLE_ENDIAN);
    default_map.add_reg(rg, 0);
  endfunction
endclass
""",
        encoding="utf-8",
    )
    mp = _write_map(
        tmp_path / "fail_map.xlsx",
        "fail_map",
        [
            ["SUBMAP", "u_ok", "0x0", "4K", "RAL", "r.sv"],
            ["SUBMAP", "u_missing", "0x1000", "4K", "XLSX", "missing.xlsx"],
        ],
    )
    out = tmp_path / "never_created"
    code, _ = run_map_doc(mp, out, targets=["rdl"])
    assert code == 1
    assert not out.exists()


def test_mh3_mm7_ipxact_addressblock_rebase_and_standalone_wrappers(tmp_path: Path):
    # Multi-addressBlock XML where ab2 is at baseAddress 0x1000, range 0x100 -> must rebase to 0!
    ix = tmp_path / "multi_ab.xml"
    ix.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<ipxact:component xmlns:ipxact="http://www.accellera.org/XMLSchema/IPXACT/1685-2014">
  <ipxact:vendor>v</ipxact:vendor><ipxact:library>l</ipxact:library>
  <ipxact:name>c</ipxact:name><ipxact:version>1.0</ipxact:version>
  <ipxact:memoryMaps><ipxact:memoryMap><ipxact:name>mm</ipxact:name>
    <ipxact:addressBlock>
      <ipxact:name>ab1</ipxact:name><ipxact:baseAddress>0x0</ipxact:baseAddress>
      <ipxact:range>0x100</ipxact:range><ipxact:width>32</ipxact:width>
      <ipxact:register><ipxact:name>R1</ipxact:name><ipxact:addressOffset>0</ipxact:addressOffset>
        <ipxact:size>32</ipxact:size>
        <ipxact:field><ipxact:name>f</ipxact:name><ipxact:bitOffset>0</ipxact:bitOffset><ipxact:bitWidth>1</ipxact:bitWidth></ipxact:field>
      </ipxact:register>
    </ipxact:addressBlock>
    <ipxact:addressBlock>
      <ipxact:name>ab2</ipxact:name><ipxact:baseAddress>0x1000</ipxact:baseAddress>
      <ipxact:range>0x100</ipxact:range><ipxact:width>32</ipxact:width>
      <ipxact:register><ipxact:name>R2</ipxact:name><ipxact:addressOffset>0</ipxact:addressOffset>
        <ipxact:size>32</ipxact:size>
        <ipxact:field><ipxact:name>f</ipxact:name><ipxact:bitOffset>0</ipxact:bitOffset><ipxact:bitWidth>1</ipxact:bitWidth></ipxact:field>
      </ipxact:register>
    </ipxact:addressBlock>
  </ipxact:memoryMap></ipxact:memoryMaps>
</ipxact:component>
""",
        encoding="utf-8",
    )
    # Standalone <memoryMap> root AND non-namespaced wrapper around <ipxact:addressBlock>
    standalone_mm = tmp_path / "only_mm.xml"
    standalone_mm.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<ipxact:memoryMap xmlns:ipxact="http://www.accellera.org/XMLSchema/IPXACT/1685-2014">
  <ipxact:name>mm_only</ipxact:name>
  <ipxact:addressBlock>
    <ipxact:name>ab</ipxact:name><ipxact:baseAddress>0</ipxact:baseAddress>
    <ipxact:range>0x10</ipxact:range><ipxact:width>32</ipxact:width>
    <ipxact:register><ipxact:name>R</ipxact:name><ipxact:addressOffset>0</ipxact:addressOffset>
      <ipxact:size>32</ipxact:size>
      <ipxact:field><ipxact:name>f</ipxact:name><ipxact:bitOffset>0</ipxact:bitOffset><ipxact:bitWidth>1</ipxact:bitWidth></ipxact:field>
    </ipxact:register>
  </ipxact:addressBlock>
</ipxact:memoryMap>
""",
        encoding="utf-8",
    )
    wrapped_ab = tmp_path / "doc_ab.xml"
    wrapped_ab.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<doc>
  <ipxact:addressBlock xmlns:ipxact="http://www.accellera.org/XMLSchema/IPXACT/1685-2014">
    <ipxact:name>ab_inner</ipxact:name><ipxact:baseAddress>0x2000</ipxact:baseAddress>
    <ipxact:range>0x10</ipxact:range><ipxact:width>32</ipxact:width>
    <ipxact:register><ipxact:name>R</ipxact:name><ipxact:addressOffset>0</ipxact:addressOffset>
      <ipxact:size>32</ipxact:size>
      <ipxact:field><ipxact:name>f</ipxact:name><ipxact:bitOffset>0</ipxact:bitOffset><ipxact:bitWidth>1</ipxact:bitWidth></ipxact:field>
    </ipxact:register>
  </ipxact:addressBlock>
</doc>
""",
        encoding="utf-8",
    )
    mp = _write_map(
        tmp_path / "ix_soc.xlsx",
        "ix_soc",
        [
            ["SUBMAP", "u_ab2", "0x0", "0x100", "IPXACT", "multi_ab.xml", "ab2"],
            ["SUBMAP", "u_mm", "0x100", "0x100", "IPXACT", "only_mm.xml", ""],
            ["SUBMAP", "u_doc", "0x200", "0x100", "IPXACT", "doc_ab.xml", ""],
        ],
    )
    code, bag = run_map_lint(mp)
    assert code == 0, bag.format_text(color=False)


def test_mm4_mm5_mm6_mm8_ml9_ml10_ml11_ml12_misc_map_cli_fixes(tmp_path: Path):
    # M-M4 & M-M11: external RDL with two addrmaps detects duplicate against xlsx as E003 (exit 1), and manifest records top_names
    lib_rdl = tmp_path / "lib.rdl"
    lib_rdl.write_text(
        """
addrmap blk_a { reg { field { sw=rw; } f[0:0]=0; } R0 @ 0x0; };
addrmap blk_b { reg { field { sw=rw; } f[0:0]=0; } R1 @ 0x0; };
""",
        encoding="utf-8",
    )
    blk_a_xlsx = _write_block(tmp_path / "blk_a.xlsx", "blk_a", [["REG", "0x0", "R0", "f", "[0]", "RW", "0"]])
    mp_dup = _write_map(
        tmp_path / "dup_rdl.xlsx",
        "dup_rdl",
        [
            ["SUBMAP", "u_b", "0x0", "0x100", "RDL", "lib.rdl", "blk_b"],
            ["SUBMAP", "u_a", "0x100", "0x100", "XLSX", str(blk_a_xlsx)],
        ],
    )
    code_dup, bag_dup = run_map_lint(mp_dup)
    assert code_dup == 1
    assert any(d.code == "E003_DUPLICATE_NAME" for d in bag_dup.errors)

    mp_multi = _write_map(
        tmp_path / "multi_rdl.xlsx",
        "multi_rdl",
        [
            ["SUBMAP", "u_a", "0x0", "0x100", "RDL", "lib.rdl", "blk_a"],
            ["SUBMAP", "u_b", "0x100", "0x100", "RDL", "lib.rdl", "blk_b"],
        ],
    )
    out_m = tmp_path / "out_multi"
    assert run_map_doc(mp_multi, out_m, targets=["rdl"])[0] == 0
    manifest = json.loads((out_m / "rdl" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["compile_order"][0]["top_names"] == ["blk_a", "blk_b"]

    # M-M5: Block with REGFILE + MEM (no top-level REG) emits W_IPXACT_MEM_DROPPED
    rf_mem = _write_block(
        tmp_path / "rf_mem.xlsx",
        "rf_mem",
        [
            ["REGFILE", "0x0", "RF"],
            ["REG", "0x0", "R0", "f", "[0]", "RW", "0"],
            ["END_REGFILE"],
            ["MEM", "0x100", "M0[4]", "", "32", "RW"],
        ],
    )
    code_ix, bag_ix, _ = run_block_gen(rf_mem, tmp_path / "out_ix", targets=["ipxact"])
    assert code_ix == 0
    assert any(d.code == "W_IPXACT_MEM_DROPPED" for d in bag_ix.warnings)

    # M-M8: Block with INCLUDE produces standalone preprocessed RDL
    (tmp_path / "my_types.rdl").write_text("property my_tag { type = string; component = reg; };\n", encoding="utf-8")
    inc_blk = _write_block(
        tmp_path / "inc_blk.xlsx",
        "inc_blk",
        [
            ["INCLUDE", "", "my_types.rdl"],
            ["REG", "0x0", "R0", "m", "[0]", "RW", "0", "", "", 'reg:my_tag="ok"'],
        ],
    )
    out_inc = tmp_path / "out_inc"
    assert run_block_gen(inc_blk, out_inc, targets=["rdl"])[0] == 0
    assert "`include" not in (out_inc / "rdl" / "inc_blk.rdl").read_text(encoding="utf-8")
    assert "property my_tag" in (out_inc / "rdl" / "inc_blk.rdl").read_text(encoding="utf-8")

    # M-L9: --cpuif CLI override supersedes invalid @cpuif in Excel header
    bad_cpu = _write_block(tmp_path / "bad_cpu.xlsx", "bad_cpu", [["REG", "0x0", "R0", "f", "[0]", "RW", "0"]])
    wb = load_workbook_checked(bad_cpu)
    wb["Sheet1"].cell(5, 2, "not_a_bus")
    save_workbook_atomic(wb, bad_cpu, overwrite=True)
    code_cpu, bag_cpu, _ = run_block_gen(bad_cpu, tmp_path / "out_cpu", targets=["rtl"], cpuif_override="apb4")
    assert code_cpu == 0, bag_cpu.format_text(color=False)

    # M-L10: init sanitizes hyphen/digit/keyword filename stems so lint passes immediately
    runner = CliRunner()
    hyp = tmp_path / "01-my-reg.xlsx"
    assert runner.invoke(main, ["init", str(hyp), "--type", "block", "--with-examples"]).exit_code == 0
    assert runner.invoke(main, ["lint", str(hyp)]).exit_code == 0

    # M-L12: directory passed as input to lint/gen/doc exits 3
    assert runner.invoke(main, ["lint", str(tmp_path)]).exit_code == 3
    assert runner.invoke(main, ["gen", str(tmp_path), "-o", str(tmp_path / "o")]).exit_code == 3
    assert runner.invoke(main, ["doc", str(tmp_path), "-o", str(tmp_path / "o")]).exit_code == 3


# ---------------------------------------------------------------------------
# UVM RAL Importer Fixes (R1 - R19)
# ---------------------------------------------------------------------------


def test_r1_sv_const_eval_large_params_based_literals_clog2_and_comma_injection():
    assert _eval_sv_int("BASE + 4", {"BASE": 0x8000_0000}) == 0x8000_0004
    assert _eval_sv_int("BASE + 8", {"BASE": 0x1_0000_0000}) == 0x1_0000_0008
    assert _eval_sv_int("8'h0 + h0", {"h0": 5}) == 5
    assert _eval_sv_int("8'h a", {"a": 1}) == 10
    assert _eval_sv_int("$clog2(16)", {}) == 4
    assert _eval_sv_int("{4'hA, 4'h5}", {}) == 0xA5
    assert _eval_sv_int("1, W = 2", {}) is None


def test_r2_to_r19_ral_comprehensive_fixes(tmp_path: Path):
    sv = tmp_path / "audit_ral.sv"
    sv.write_text(
        """
package cfg_pkg;
  localparam int NUM = 2;
  localparam uvm_reg_addr_t STEP = 64'h8;
endpackage

import cfg_pkg::*;

package p1;
  class base_r #(parameter int W = 32) extends uvm_reg;
    rand uvm_reg_field d;
    function new(string name="base_r"); super.new(name, W, 0); endfunction
    function void build();
      d.configure(this, W, 0, "RW", 0, 0, 1, 1, 0);
    endfunction
  endclass
  class a extends uvm_reg;
    rand uvm_reg_field fa;
    function new(string name="a"); super.new(name, 32, 0); endfunction
    function void build(); fa.configure(this, 8, 0, "RW", 0, 0, 1, 1, 0); endfunction
  endclass
endpackage

package p2;
  localparam int W = 8;
  class child_r extends p1::base_r #(16);
    function new(string name="child_r"); super.new(name); endfunction
  endclass
endpackage

// Colliding sanitized name with p1::a -> must NOT overwrite p1::a (R9)
class p1__a extends uvm_reg;
  rand uvm_reg_field fb;
  function new(string name="p1__a"); super.new(name, 32, 0); endfunction
  function void build(); fb.configure(this, 16, 0, "RW", 0, 0, 1, 1, 0); endfunction
endclass

// Non-power-of-2 width (24 -> rounded to 32) + expression-indexed fields (R2, R10)
class odd_reg extends uvm_reg;
  rand uvm_reg_field f[4];
  function new(string name="odd_reg"); super.new(name, 24, 0); endfunction
  function void build();
    for (int unsigned i = 0; i < 2; i++) begin
      f[i * 2 + 1].configure(this, 4, i * 8, "RW", 0, 0, 1, 1, 0);
    end
  endfunction
endclass

// Unused virtual base class & virtual block must NOT break root detection or emit spurious W503 (R13)
virtual class virt_reg extends uvm_reg;
  function new(string name="virt_reg"); super.new(name, 32, 0); endfunction
endclass

class sub_b extends uvm_reg_block;
  p1::a sr;
  function void build();
    create_map("sub_m", 0, 4, UVM_LITTLE_ENDIAN, 0); // R8 standalone create_map word-addressed
    default_map.add_reg(sr, 2); // -> 0x8
  endfunction
endclass

virtual class base_blk extends uvm_reg_block;
  p1::a r_base;
  virtual function void add_extra();
    default_map.add_reg(r_base, 32'h0);
  endfunction
  function void build();
    uvm_reg_map m = create_map("m", 0, 4, UVM_LITTLE_ENDIAN); // R8 local decl
    set_default_map(m); // R17
    add_extra(); // R6 virtual dispatch to derived_blk::add_extra()
  endfunction
endclass

class top_blk extends base_blk;
  p2::child_r r_ch;
  p1__a r_col;
  odd_reg r_odd;
  p1::a arr2d[2][3];
  p1::a neg[-1:0];
  p1::a pkg_arr[cfg_pkg::NUM];
  p1::a ctrl;
  p1::a ctrl_0;
  p1::a ctrl_1;
  p1::a noacc_r;
  sub_b sub;

  virtual function void add_extra();
    super.add_extra(); // R6 super.<helper>()
    default_map.add_reg(r_ch, 32'h10);
    default_map.add_reg(r_col, 32'h14);
    default_map.add_reg(r_odd, 32'h18);
    foreach (arr2d[, j]) default_map.add_reg(arr2d[0][j], 32'h20 + j * 4); // R5 skipped dim -> 3 regs
    foreach (neg[i]) default_map.add_reg(neg[i], 32'h40 + (i + 1) * 4); // R12 neg_-1 -> neg_n1
    for (int unsigned k = 0; k < NUM; k++) default_map.add_reg(pkg_arr[k], 32'h60 + k * STEP); // R7, R15
    default_map.add_reg(ctrl, 32'h80); // R11 prevents ctrl_0/ctrl_1 folding into ctrl[2]
    default_map.add_reg(ctrl_0, 32'h84);
    default_map.add_reg(ctrl_1, 32'h88);
    default_map.add_reg(noacc_r, 32'h90, "NOACCESS"); // R3 NOACCESS tightening
    default_map.add_submap(sub.get_default_map(), 32'h100); // R16 get_default_map()
    reset(); // R17 no spurious W503
  endfunction
endclass
""",
        encoding="utf-8",
    )
    mp = _write_map(tmp_path / "soc.xlsx", "soc", [["SUBMAP", "u", "0x0", "4K", "RAL", "audit_ral.sv", ""]])
    out = tmp_path / "out_ral"
    code, bag = run_map_doc(mp, out, targets=["rdl", "summary"])
    assert code == 0, bag.format_text(color=False)

    rdl = (out / "rdl" / "top_blk.rdl").read_text(encoding="utf-8")
    assert "r_base @ 0x0;" in rdl  # R6 super.add_extra()
    assert "r_ch @ 0x10;" in rdl and "d[15:0];" in rdl  # R4 extends #(16) & p2::W=8 didn't shadow
    assert "fa[7:0];" in rdl and "fb[15:0];" in rdl  # R9 p1::a and p1__a both preserved!
    assert "regwidth = 32;" in rdl and "f_1[3:0];" in rdl and "f_3[11:8];" in rdl  # R2, R10
    assert "arr2d_0[3] @ 0x20" in rdl  # R5 skipped dim (0..2 folded into [3])
    assert "neg_n1 @ 0x40;" in rdl and "neg_0 @ 0x44;" in rdl  # R12 negative bound sanitized
    assert "pkg_arr[2] @ 0x60 += 0x8;" in rdl  # R7, R15
    assert "ctrl @ 0x80;" in rdl and "ctrl_0 @ 0x84;" in rdl and "ctrl_1 @ 0x88;" in rdl  # R11
    assert "UVM access: NOACCESS" in rdl  # R3
    assert "sr @ 0x8;" in rdl  # R8 standalone create_map word-addressed + R16 get_default_map()


def test_r19_ral_filelist_comments_dir_guard_and_incdir_shadow_invalidation(tmp_path: Path):
    inc1 = tmp_path / "inc1"
    inc2 = tmp_path / "inc2"
    inc1.mkdir()
    inc2.mkdir()
    (inc2 / "defs.svh").write_text("`define OFF 32'h4\n", encoding="utf-8")
    (tmp_path / "main.sv").write_text(
        """
`include "defs.svh"
class r0 extends uvm_reg;
  rand uvm_reg_field f;
  function new(string name="r0"); super.new(name, 32, 0); endfunction
  function void build(); f.configure(this, 8, 0, "RW", 0, 0, 1, 1, 0); endfunction
endclass
class blk extends uvm_reg_block;
  r0 rg;
  function void build();
    default_map = create_map("default_map", 0, 4, UVM_LITTLE_ENDIAN);
    default_map.add_reg(rg, `OFF);
  endfunction
endclass
""",
        encoding="utf-8",
    )
    flist = tmp_path / "ral.f"
    flist.write_text("/* block comment */\n+incdir+inc1+inc2\nmain.sv\n", encoding="utf-8")
    mp = _write_map(tmp_path / "soc.xlsx", "soc", [["SUBMAP", "u", "0x0", "4K", "RAL", "ral.f"]])
    out = tmp_path / "out_inc"
    assert run_map_doc(mp, out, targets=["rdl"])[0] == 0
    assert "rg @ 0x4;" in (out / "rdl" / "blk.rdl").read_text(encoding="utf-8")

    # Add a shadowing defs.svh in earlier incdir (inc1) -> cache MUST invalidate!
    (inc1 / "defs.svh").write_text("`define OFF 32'h20\n", encoding="utf-8")
    assert run_map_doc(mp, out, targets=["rdl"])[0] == 0
    assert "rg @ 0x20;" in (out / "rdl" / "blk.rdl").read_text(encoding="utf-8")

    # Directory listed in .f -> clean E405 (no IsADirectoryError crash)
    bad_f = tmp_path / "bad.f"
    bad_f.write_text("inc1\n", encoding="utf-8")
    mp_bad = _write_map(tmp_path / "soc_bad.xlsx", "soc_bad", [["SUBMAP", "u", "0x0", "4K", "RAL", "bad.f"]])
    code_b, bag_b = run_map_lint(mp_bad)
    assert code_b == 1
    assert any(d.code == "E405_SOURCE_NOT_FOUND" for d in bag_b.errors)


@pytest.mark.skipif(shutil.which("verilator") is None, reason="verilator not installed")
def test_e2e_verilator_and_gcc_smoke(tmp_path: Path):
    xlsx = tmp_path / "demo_isp.xlsx"
    generate_block_template(xlsx, with_examples=True, overwrite=True)
    out = tmp_path / "demo"
    code, bag, _ = run_block_gen(xlsx, out, targets=["rdl", "rtl", "cheader", "ipxact"])
    assert code == 0, bag.format_text(color=False)
    if shutil.which("gcc"):
        r_gcc = subprocess.run(
            ["gcc", "-std=c11", "-fsyntax-only", "-x", "c", str(out / "cheader" / "demo_isp.h")],
            capture_output=True,
            text=True,
            check=False,
        )
        assert r_gcc.returncode == 0, r_gcc.stderr
    hints_sv = tmp_path / "hints.sv"
    hints_sv.write_text(
        f"""
module hints;
    demo_isp_pkg::demo_isp__in_t hwif_in;
    demo_isp_pkg::demo_isp__out_t hwif_out;
    `include "{out / 'demo_isp_integration_hints.txt'}"
endmodule
""",
        encoding="utf-8",
    )
    r_ver = subprocess.run(
        ["verilator", "--lint-only", str(out / "rtl" / "demo_isp_pkg.sv"), str(hints_sv)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_ver.returncode == 0, r_ver.stderr

    rtl = out / "rtl"
    full = subprocess.run(
        ["verilator", "--lint-only", "--top-module", "demo_isp", "-Wno-fatal",
         str(rtl / "demo_isp_pkg.sv"), str(rtl / "demo_isp.sv")],
        capture_output=True, text=True, check=False,
    )
    assert full.returncode == 0, full.stderr
    # Keep diagnostics visible and allow only the known PeakRDL patterns.
    lines = full.stderr.splitlines()
    for idx, line in enumerate(lines):
        if not line.startswith("%Warning"):
            continue
        context = "\n".join(lines[idx:idx + 4])
        if line.startswith("%Warning-MULTIDRIVEN:") and line.endswith(("'field_combo'", "'field_storage'")):
            continue
        if line.startswith("%Warning-WIDTHEXPAND:") and "64'hffffffffffffffff" in context:
            continue
        if line.startswith("%Warning-CMPCONST:") and "11'h400 + 11'h3ff" in context:
            continue
        pytest.fail(context)


def test_only_prune_owned_outputs(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    manual = [out / "manual_integration_hints.txt", out / "manual_addr_map.md", out / "manual_addr_map.csv"]
    for path in manual:
        path.write_text("handwritten")
    block = _write_block(tmp_path / "ctrl.xlsx", "ctrl", [["INTR4", "0", "IRQ", "irq", "0", "POS"]])
    soc = _write_map(tmp_path / "soc.xlsx", "soc", [["MEM", "ram", "0", "4K"]])
    assert run_block_gen(block, out, targets=["rtl"])[0] == 0
    assert run_map_doc(soc, out, targets=["summary"])[0] == 0
    assert (out / "ctrl_integration_hints.txt").is_file()
    assert all(path.is_file() for path in manual)
    block = _write_block(block, "ctrl", [["REG", "0", "R0", "f", "0", "RW", "0"]])
    assert run_block_gen(block, out, targets=["rtl"])[0] == 0
    assert not (out / "ctrl_integration_hints.txt").exists()
    assert (out / "soc_addr_map.csv").is_file()


def test_invalid_manifest_entries_never_pruned(tmp_path):
    out = tmp_path / "out"
    (out / "rdl").mkdir(parents=True)
    keep = [tmp_path / "keep.txt", out / "notes.txt", out / "rdl/notes.txt"]
    for path in keep:
        path.write_text("user notes")
    (out / ".csr_gen_manifest.json").write_text(json.dumps({
        "rdl": ["notes.txt", "rdl/notes.txt"],
        "__root__": ["notes.txt"],
    }))
    block = _write_block(tmp_path / "ctrl.xlsx", "ctrl", [["REG", "0", "R0", "f", "0", "RW", "0"]])
    assert run_block_gen(block, out, targets=["rdl"])[0] == 0
    assert all(p.is_file() for p in keep)
    digest = hashlib.sha256(b"user notes").hexdigest()
    invalid = ["../keep.txt", str(keep[0]), "notes.txt", "rdl/notes.txt", "rdl/../notes.txt"]
    (out / ".csr_gen_manifest.json").write_text(json.dumps({"rdl": dict.fromkeys(invalid, digest)}))
    assert run_block_gen(block, out, targets=["rdl"])[0] == 0
    assert all(p.is_file() and p.read_text() == "user notes" for p in keep)


def test_map_cache_error_restores_previous_files(tmp_path):
    out = tmp_path / "out"
    (out / "rdl").mkdir(parents=True)
    old = out / "rdl/soc.rdl"
    old.write_text("old")
    (out / ".cache").write_text("conflict")
    (tmp_path / "main.sv").write_text(_SV_REG + """
class top_blk extends uvm_reg_block;
  reg_t ctrl;
  function void build(); default_map.add_reg(ctrl, 0); endfunction
endclass
""")
    soc = _write_map(tmp_path / "soc.xlsx", "soc", [["SUBMAP", "u", "0", "4K", "RAL", "main.sv"]])
    code, _ = run_map_doc(soc, out, targets=["rdl", "summary"])
    assert code == 3
    assert old.read_text() == "old" and not (out / "soc_addr_map.csv").exists()
    assert not (out / ".csr_gen_manifest.json").exists()


def test_intr_reset_override_not_applied_to_pulse_or_wire(tmp_path):
    block = _write_block(tmp_path / "ctrl.xlsx", "ctrl", [["INTR4", "0", "IRQ", "ev", "0", "POS", "", "", "", "reset=1"]])
    code, bag, _ = run_block_gen(block, tmp_path / "out", targets=["rdl", "rtl"])
    assert code == 0, bag.format_text()
    ir = build_block_ir(block, load_access_map(), DiagnosticBag())
    resets = {node.name: node.fields[0].reset_val for node in ir.children if hasattr(node, "fields")}
    assert resets["IRQ_FORCE"] == 0 and resets["IRQ_STAT"] is None and resets["IRQ_EN"] == 1


_SV_REG = """
class reg_t extends uvm_reg;
  rand uvm_reg_field flag;
  function new(string name); super.new(name,32,0); endfunction
  function void build(); flag.configure(this,8,0,"RW",0,0,1,1,0); endfunction
endclass
"""


def _ral_view(tmp_path, body, *, members="reg_t ctrl;", parent="uvm_reg_block", extra="", top="top_blk"):
    (tmp_path / "main.sv").write_text(_SV_REG + extra + f"""
class top_blk extends {parent};
  {members}
  function void build(); {body} endfunction
endclass
""")
    soc = _write_map(tmp_path / "soc.xlsx", "soc", [["SUBMAP", "u", "0", "4K", "RAL", "main.sv", top]])
    code, bag = run_map_doc(soc, tmp_path / "out", targets=["rdl"], strict=True)
    assert code == 0, bag.format_text()
    return (tmp_path / "out/rdl" / f"{top.replace(':', '__')}.rdl").read_text()


@pytest.mark.parametrize(("statements", "offset"), [
    ("int x=4; x=16;", 16),
    ("int x=4; begin int x=16; end", 4),
    ("int x=4; begin x+=4; end", 8),
    ("int x=0; for(int i=0;i<3;i++) x+=4;", 12),
    ("logic [7:0] x=16'h108;", 8),
    ("localparam logic [7:0] A=4; localparam int x=$bits(A);", 8),
    ("localparam logic [7:0] A=12'h110; localparam int x=A;", 16),
])
def test_ral_scope_and_typed_values(tmp_path, statements, offset):
    text = _ral_view(tmp_path, statements + " default_map.add_reg(ctrl,x);")
    assert f"ctrl @ 0x{offset:X};" in text


@pytest.mark.parametrize("select", ["", "set_default_map(saved);"])
def test_ral_map_reassignment_keeps_object_identity(tmp_path, select):
    text = _ral_view(tmp_path, """
        m=create_map("apb",0,4,UVM_LITTLE_ENDIAN);
        saved=m;
        m.add_reg(ctrl,0);
        m=create_map("axi",0,4,UVM_LITTLE_ENDIAN);
        m.add_reg(other,16);
    """ + select, members="reg_t ctrl,other; uvm_reg_map m,saved;")
    assert "ctrl @ 0x0;" in text and "other @" not in text


def test_nonvirtual_base_helpers_are_statically_bound(tmp_path):
    text = _ral_view(tmp_path, "super.build();", parent="base_blk", extra="""
virtual class base_reg extends uvm_reg;
  rand uvm_reg_field flag;
  function new(string name); super.new(name,32,0); endfunction
  function void setup(); flag.configure(this,8,0,"RW",0,0,1,1,0); endfunction
  function void build(); setup(); endfunction
endclass
class child_reg extends base_reg;
  function void setup(); flag.configure(this,16,0,"RW",0,0,1,1,0); endfunction
endclass
virtual class base_blk extends uvm_reg_block;
  child_reg ctrl;
  function void setup(); default_map.add_reg(ctrl,4); endfunction
  function void build(); setup(); endfunction
endclass
""", members="function void setup(); default_map.add_reg(ctrl,16); endfunction")
    assert "ctrl @ 0x4;" in text and "flag[7:0]" in text


def test_nested_include_precedence_invalidates_cache(tmp_path):
    for root in ("a", "b"):
        (tmp_path / root / "sub").mkdir(parents=True)
    (tmp_path / "b/sub/defs.svh").write_text("`define OFF 4\n")
    (tmp_path / "main.sv").write_text('`include "sub/defs.svh"\n' + _SV_REG + """
class top_blk extends uvm_reg_block;
  reg_t ctrl;
  function void build(); default_map.add_reg(ctrl,`OFF); endfunction
endclass
""")
    (tmp_path / "ral.f").write_text("+incdir+a+b\nmain.sv\n")
    soc = _write_map(tmp_path / "soc.xlsx", "soc", [["SUBMAP", "u", "0", "4K", "RAL", "ral.f"]])
    out = tmp_path / "out"
    assert run_map_doc(soc, out, targets=["rdl"])[0] == 0
    assert "ctrl @ 0x4;" in (out / "rdl/top_blk.rdl").read_text()
    (tmp_path / "a/sub/defs.svh").write_text("`define OFF 32\n")
    assert run_map_doc(soc, out, targets=["rdl"])[0] == 0
    assert "ctrl @ 0x20;" in (out / "rdl/top_blk.rdl").read_text()


def test_nonsticky_interrupt_with_global_parity(tmp_path):
    xlsx = _write_block(tmp_path / "ctrl.xlsx", "ctrl", [
        ["INTR2", "0", "IRQ", "busy", "0", "NONSTICKY"],
    ], parity=True)
    code, bag, _ = run_block_gen(xlsx, tmp_path / "out", targets=["rdl", "rtl"], strict=True)
    assert code == 0, bag.format_text()


def test_template_verifies_crc_before_replace(tmp_path, monkeypatch):
    from zipfile import ZipFile

    output = tmp_path / "demo.xlsx"
    output.write_bytes(b"previous")
    monkeypatch.setattr(ZipFile, "testzip", lambda self: "xl/worksheets/sheet1.xml")
    with pytest.raises(OSError, match="CRC"):
        generate_block_template(output, overwrite=True)
    assert output.read_bytes() == b"previous"


def test_xlsx_transient_crc_read_and_real_corruption(tmp_path, monkeypatch):
    from zipfile import BadZipFile

    xlsx = generate_block_template(tmp_path / "demo.xlsx", with_examples=True)
    load = openpyxl.load_workbook
    failures = [True]

    def flaky(*args, **kwargs):
        if failures and failures.pop():
            raise BadZipFile("Bad CRC-32 for file 'xl/worksheets/sheet1.xml'")
        return load(*args, **kwargs)

    monkeypatch.setattr(openpyxl, "load_workbook", flaky)
    bag = DiagnosticBag()
    assert build_block_ir(xlsx, load_access_map(), bag) is not None, bag.format_text()
    failures.extend([True] * 5)
    assert build_block_ir(xlsx, load_access_map(), bag) is None
    assert "Bad CRC-32" in bag.format_text()


def test_example_soc_ral_offsets_and_summary(tmp_path):
    source = Path(__file__).resolve().parents[1] / "examples/inputs/soc.xlsx"
    code, bag = run_map_doc(source, tmp_path, targets=["rdl", "summary"], strict=True, defines=["TIMER_BASE=64"])
    assert code == 0, bag.format_text()
    summary = (tmp_path / "soc_addr_map.md").read_text()
    assert "0x40007000" in summary and "0x40007FFF" in summary
    timer = (tmp_path / "rdl/timer_pkg__timer_block__apb.rdl").read_text()
    assert "channel[2] @ 0x40 += 0x4;" in timer


def test_virtual_helper_override_preserves_formal_width_on_assignment(tmp_path):
    text = _ral_view(tmp_path, "super.build();", parent="base_blk", extra="""
virtual class base_blk extends uvm_reg_block;
  reg_t ctrl;
  virtual function void setup(input logic [7:0] off); default_map.add_reg(ctrl,4); endfunction
  function void build(); setup(16'h1fc); endfunction
endclass
""", members="""
  function void setup(input logic [7:0] off);
    off += 12;
    default_map.add_reg(ctrl,off);
  endfunction
""")
    assert "ctrl @ 0x8;" in text


def test_edited_generated_files_survive_pruning(tmp_path):
    out = tmp_path / "out"
    first = _write_map(tmp_path / "first.xlsx", "first", [["MEM", "ram", "0", "4K"]])
    second = _write_map(tmp_path / "second.xlsx", "second", [["MEM", "ram", "0", "4K"]])
    assert run_map_doc(first, out, targets=["summary"])[0] == 0
    edited = out / "first_addr_map.md"
    edited.write_text("hand-edited")
    assert run_map_doc(second, out, targets=["summary"])[0] == 0
    assert edited.read_text() == "hand-edited"
    assert not (out / "first_addr_map.csv").exists()
