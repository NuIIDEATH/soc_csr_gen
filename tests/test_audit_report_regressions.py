from __future__ import annotations

import json
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest
from click.testing import CliRunner

from csr_gen.cli import main
from csr_gen.config import load_access_map
from csr_gen.diagnostics import DiagnosticBag, SourceLoc, SourceMap, format_src_marker
from csr_gen.importers.ral_importer import _eval_sv_int
from csr_gen.loader import load_workbook_checked
from csr_gen.map_runner import run_map_doc, run_map_lint
from csr_gen.runner import build_block_ir, run_block_gen
from csr_gen.syntax import parse_bits, parse_kind, parse_rdl_props, parse_shadow, parse_size
from csr_gen.template_gen import generate_block_template, generate_map_template, save_workbook_atomic


def _write_block_rows(path: Path, module_name: str, rows: list[list[str]], *, parity: bool = False) -> Path:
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


def _write_map_rows(path: Path, module_name: str, rows: list[list[str]]) -> Path:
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


def test_h01_invalid_map_module_writes_no_files(tmp_path: Path):
    mp = _write_map_rows(tmp_path / "bad.xlsx", "bad-name", [["MEM", "m0", "0x0", "0x10"]])
    out = tmp_path / "out"
    code, bag = run_map_doc(mp, out, targets=["rdl", "summary"])
    assert code == 1
    assert any(d.code == "E002_INVALID_IDENT" for d in bag.errors)
    assert not out.exists()


def test_h02_init_refuses_overwrite_without_force_and_checks_suffix(tmp_path: Path):
    runner = CliRunner()
    xlsx = tmp_path / "keep.xlsx"
    _write_block_rows(xlsx, "keep", [["REG", "0x0", "CTRL", "en", "[0]", "RW", "0"]])
    orig_bytes = xlsx.read_bytes()

    # Refuses overwrite without --force
    res = runner.invoke(main, ["init", str(xlsx), "--type", "block"])
    assert res.exit_code == 3
    assert xlsx.read_bytes() == orig_bytes

    # Bad extension rejected
    res_ext = runner.invoke(main, ["init", str(tmp_path / "bad.txt"), "--type", "block"])
    assert res_ext.exit_code == 3
    assert not (tmp_path / "bad.txt").exists()

    # With --force overwrites cleanly
    res_force = runner.invoke(main, ["init", str(xlsx), "--type", "block", "--force"])
    assert res_force.exit_code == 0


def test_h03_parent_window_must_contain_child_declared_window_and_rsvd_gap(tmp_path: Path):
    _write_block_rows(tmp_path / "leaf.xlsx", "leaf", [["REG", "0x0", "R0", "f", "[0]", "RW", "0"]])
    _write_map_rows(tmp_path / "child.xlsx", "child", [["SUBMAP", "u_leaf", "0", "0x100", "", "leaf.xlsx"]])
    parent = _write_map_rows(
        tmp_path / "parent.xlsx",
        "parent",
        [
            ["SUBMAP", "u_child", "0", "4", "", "child.xlsx"],
            ["MEM", "other", "4", "4"],
        ],
    )
    code_lint, bag_lint = run_map_lint(parent)
    assert code_lint == 1
    assert any(d.code == "E403_WINDOW_OVERFLOW" for d in bag_lint.errors)

    code_doc, _ = run_map_doc(parent, tmp_path / "out_h03", targets=["summary"])
    assert code_doc == 1
    assert not (tmp_path / "out_h03").exists()

    # Trailing RSVD(gap) in leaf block must also count toward declared budget
    _write_block_rows(
        tmp_path / "gap_leaf.xlsx",
        "gap_leaf",
        [
            ["REG", "0x0", "R0", "f", "[0]", "RW", "0"],
            ["RSVD", "0x4", "GAP_TAIL", "", "0x100"],
        ],
    )
    parent_gap = _write_map_rows(
        tmp_path / "parent_gap.xlsx",
        "parent_gap",
        [["SUBMAP", "u_gap", "0", "0x10", "", "gap_leaf.xlsx"]],
    )
    code_gap, bag_gap = run_map_lint(parent_gap)
    assert code_gap == 1
    assert any(d.code == "E403_WINDOW_OVERFLOW" for d in bag_gap.errors)


def test_h04_out_of_order_map_blank_base_uses_previous_end(tmp_path: Path):
    mp = _write_map_rows(
        tmp_path / "ooo.xlsx",
        "ooo",
        [
            ["MEM", "m0", "0x100", "4"],
            ["MEM", "m1", "0x0", "4"],
            ["MEM", "m2", "", "4"],
        ],
    )
    out = tmp_path / "out_ooo"
    code, bag = run_map_doc(mp, out, targets=["summary", "rdl"])
    assert code == 0, bag.format_text(color=False)
    csv_text = (out / "ooo_addr_map.csv").read_text(encoding="utf-8")
    assert "m2,m2,MEM,0x00000004,0x00000007" in csv_text


@pytest.mark.skipif(shutil.which("verilator") is None, reason="verilator not installed")
def test_h05_intr_stat_hints_compile_with_verilator_including_nested_regfile_array(tmp_path: Path):
    xlsx = _write_block_rows(
        tmp_path / "nested_irq.xlsx",
        "nested_irq",
        [
            ["REGFILE", "0x0", "CH[2]+=0x20"],
            ["INTR(raw,en,stat,force)", "0x0", "IRQ", "done", "[0]", "POS"],
            ["", "", "", "err", "[1]", "NEG"],
            ["END_REGFILE"],
        ],
    )
    out = tmp_path / "out_irq"
    code, bag, hints = run_block_gen(xlsx, out, targets=["rdl", "rtl"])
    assert code == 0, bag.format_text(color=False)
    assert len(hints) == 4
    assert any("CH[0].IRQ_STAT.done.next" in h and "CH[0].IRQ_RAW.done.value" in h for h in hints)
    assert any("CH[1].IRQ_STAT.err.next" in h and "CH[1].IRQ_RAW.err.value" in h for h in hints)

    hints_sv = tmp_path / "hints_nested.sv"
    hints_sv.write_text(
        f"""
module hints_nested;
    nested_irq_pkg::nested_irq__in_t hwif_in;
    nested_irq_pkg::nested_irq__out_t hwif_out;
    `include "{out / 'nested_irq_integration_hints.txt'}"
endmodule
""",
        encoding="utf-8",
    )
    res = subprocess.run(
        ["verilator", "--lint-only", str(out / "rtl" / "nested_irq_pkg.sv"), str(hints_sv)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr


def test_h06_unset_reset_encode_paritycheck_and_ordered_ops(tmp_path: Path):
    # !reset; !encode; !paritycheck on @parity=true (RO_WE has optional reset_policy)
    xlsx = _write_block_rows(
        tmp_path / "unset_test.xlsx",
        "unset_test",
        [
            [
                "REG",
                "0x0",
                "R0",
                "f0",
                "[1:0]",
                "RO_WE",
                "0",
                "",
                "0:A; 1:B",
                "!reset; !encode; !paritycheck",
            ],
            ["", "", "", "f1", "[2]", "RW", "0", "", "", "!reset; field:reset=1"],
        ],
        parity=True,
    )
    out = tmp_path / "out_unset"
    code, bag, _ = run_block_gen(xlsx, out, targets=["rdl"])
    assert code == 0, bag.format_text(color=False)
    rdl = (out / "rdl" / "unset_test.rdl").read_text(encoding="utf-8")
    # f0 must have paritycheck = false and no encode/reset
    f0_block = rdl.split("} f0[1:0];")[0].split("field {")[-1]
    assert "paritycheck = false;" in f0_block
    assert "encode =" not in f0_block
    assert "reset =" not in f0_block
    # f1 had !reset then field:reset=1 -> reset = 0x1
    f1_block = rdl.split("} f1[2:2];")[0].split("field {")[-1]
    assert "reset = 0x1;" in f1_block

    # !reset on required-reset RW field must report E103_RESET_INVALID
    xlsx_req = _write_block_rows(
        tmp_path / "unset_req.xlsx",
        "unset_req",
        [["REG", "0x0", "R0", "f0", "[0]", "RW", "0", "", "", "!reset"]],
    )
    bag_req = DiagnosticBag()
    build_block_ir(xlsx_req, load_access_map(), bag_req)
    assert any(d.code == "E103_RESET_INVALID" for d in bag_req.errors)


def test_h07_invalid_kind_and_args_rejected_in_block(tmp_path: Path):
    xlsx = _write_block_rows(
        tmp_path / "bad_kind.xlsx",
        "bad_kind",
        [
            ["SUBMAP", "0x0", "R0", "f", "[0]", "RW", "0"],
            ["REGFILE(externl)", "0x10", "RF0"],
            ["INTR(raw,,en)", "0x20", "IRQ", "e0", "[0]", "POS"],
        ],
    )
    bag = DiagnosticBag()
    build_block_ir(xlsx, load_access_map(), bag)
    assert len(bag.errors) >= 3
    assert all(d.loc.col == "A" for d in bag.errors[:3])


def test_h08_sv_constant_eval_signed_and_trunc_div():
    assert _eval_sv_int("8'shFC + 8", {}) == 4
    assert _eval_sv_int("-3 / 2", {}) == -1
    assert _eval_sv_int("-3 % 2", {}) == -1
    assert _eval_sv_int("1 << 2000", {}) is None


def test_h09_h10_h11_h12_h13_h14_h16_ral_comprehensive(tmp_path: Path):
    sv = tmp_path / "complex_ral.sv"
    sv.write_text(
        """
package pa;
  localparam int W = 8;
  class reg_t #(parameter int BW = W) extends uvm_reg;
    `uvm_object_utils(reg_t)
    rand uvm_reg_field flag;
    function new(string name="reg_t"); super.new(name, 32, 0); endfunction
    function void build();
      flag.configure(this, BW, 0, "RW", 0, 0, 1, 1, 0);
    endfunction
  endclass
endpackage

package pb;
  localparam int W = 16;
  class reg_t extends uvm_reg;
    rand uvm_reg_field flag;
    function new(string name="reg_t"); super.new(name, 32, 0); endfunction
    function void build();
      flag.configure(this, W, 0, "RW", 0, 0, 1, 1, 0);
    endfunction
  endclass
endpackage

class gp_reg extends uvm_reg;
  rand uvm_reg_field gp_f;
  function new(string name="gp_reg"); super.new(name, 32, 0); endfunction
  function void build();
    gp_f.configure(this, 4, 0, "RW", 0, 0, 1, 1, 0);
  endfunction
endclass

class mid_reg extends gp_reg;
  function new(string name="mid_reg"); super.new(name); endfunction
endclass

class child_reg extends mid_reg;
  function new(string name="child_reg"); super.new(name); endfunction
  function void build();
    super.build();
  endfunction
endclass

class my_mem extends uvm_mem;
  function new(string name="my_mem"); super.new(name, 16, 32, "RW"); endfunction
endclass

class sub_blk extends uvm_reg_block;
  pa::reg_t sreg;
  uvm_reg_map apb;
  uvm_reg_map axi;
  uvm_reg_map view_map;
  function void build();
    apb = create_map("apb", 0, 4, UVM_LITTLE_ENDIAN);
    default_map = apb;
    axi = create_map("axi", 0, 4, UVM_LITTLE_ENDIAN);
    view_map = axi;
    apb.add_reg(sreg, 0);
    axi.add_reg(sreg, 32'h40);
  endfunction
endclass

// Top block named 'level' (RDL keyword -> M16!)
class level extends uvm_reg_block;
  pa::reg_t r_pa;
  pb::reg_t r_pb;
  pa::reg_t #(12) r_p12;
  pa::reg_t ch[4:5];
  child_reg r_inh;
  pa::reg_t r_unmapped;
  pa::reg_t r_helper;
  my_mem ram;
  sub_blk sub_def;
  sub_blk sub_view;
  uvm_reg_map word_map;

  function void setup_extra();
    default_map . add_reg(r_helper, 32'h80);
  endfunction

  function void build();
    default_map = create_map("default_map", 0, 4, UVM_LITTLE_ENDIAN, 1);
    default_map.add_reg(r_pa, 8'shFC + 8); // H08 -> 0x4
    default_map.add_reg(r_pb, 32'h8);
    default_map.add_reg(r_p12, 32'hC);
    foreach (ch[i]) default_map.add_reg(ch[i], i * 4); // H09 -> 0x10, 0x14
    default_map.add_reg(r_inh, 32'h20); // H12 3-level super.build
    default_map.add_reg(r_unmapped, 32'h24, "RW", 1); // H14 unmapped skipped
    default_map.add_mem(ram, 32'h40, "RO"); // H13 tightened to RO
    default_map.add_submap(sub_def.default_map, 32'h100); // H11 explicit default_map=apb (offset 0)
    default_map.add_submap(sub_view.view_map, 32'h200); // H11 alias view_map -> axi (offset 0x40)
    setup_extra(); // H12 helper + space around dot

    word_map = create_map("word_map", 0, 4, UVM_LITTLE_ENDIAN, 0);
    word_map.add_reg(r_pa, 4); // H14 word-addressed -> 0x10
  endfunction
endclass
""",
        encoding="utf-8",
    )

    mp = _write_map_rows(
        tmp_path / "soc_ral.xlsx",
        "soc_ral",
        [
            ["SUBMAP", "u_def", "0x0", "4K", "RAL", "complex_ral.sv", ""],
            ["SUBMAP", "u_word", "0x1000", "4K", "RAL", "complex_ral.sv", "level:word_map"],
        ],
    )
    out = tmp_path / "out_ral"
    code, bag = run_map_doc(mp, out, targets=["rdl", "summary"])
    assert code == 0, bag.format_text(color=False)

    rdl_def = (out / "rdl" / "ral_level.rdl").read_text(encoding="utf-8")
    assert "addrmap ral_level {" in rdl_def  # M16 keyword escaped
    assert "r_pa @ 0x4;" in rdl_def  # H08
    assert "flag[7:0];" in rdl_def  # H10 pa::reg_t
    assert "flag[15:0];" in rdl_def  # H10 pb::reg_t
    assert "flag[11:0];" in rdl_def  # H10 pa::reg_t #(12)
    assert "ch_4 @ 0x10;" in rdl_def and "ch_5 @ 0x14;" in rdl_def  # H09
    assert "gp_f[3:0];" in rdl_def  # H12 3-level super.build
    assert "r_unmapped" not in rdl_def  # H14 unmapped skipped
    assert "r_helper @ 0x80;" in rdl_def  # H12 helper + dot whitespace
    assert "sw = r;" in rdl_def  # H13 mem rights tightened to RO
    assert "sreg @ 0x0;" in rdl_def and "sreg @ 0x40;" in rdl_def  # H11 default_map + view_map alias

    rdl_word = (out / "rdl" / "level__word_map.rdl").read_text(encoding="utf-8")
    assert "r_pa @ 0x10;" in rdl_word  # H14 word-addressed 4 * 4 = 0x10

    # M18: manifest.json exists in rdl/
    manifest = json.loads((out / "rdl" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["top"] == "soc_ral"


def test_h15_ral_cache_missing_filelist_member_not_skipped(tmp_path: Path):
    sv_ok = tmp_path / "ok.sv"
    sv_ok.write_text(
        """
class r0 extends uvm_reg;
  rand uvm_reg_field f;
  function new(string name="r0"); super.new(name, 32, 0); endfunction
  function void build(); f.configure(this, 8, 0, "RW", 0, 0, 1, 1, 0); endfunction
endclass
class blk extends uvm_reg_block;
  r0 reg0;
  function void build();
    default_map = create_map("default_map", 0, 4, UVM_LITTLE_ENDIAN);
    default_map.add_reg(reg0, 0);
  endfunction
endclass
""",
        encoding="utf-8",
    )
    flist = tmp_path / "ral.f"
    flist.write_text("ok.sv\n", encoding="utf-8")
    mp = _write_map_rows(tmp_path / "soc.xlsx", "soc", [["SUBMAP", "u", "0x0", "4K", "RAL", "ral.f"]])
    out = tmp_path / "out"
    code1, _ = run_map_doc(mp, out, targets=["rdl"])
    assert code1 == 0

    # Append missing file to .f -> warm cache MUST fail with E405
    flist.write_text("ok.sv\nmissing_file.sv\n", encoding="utf-8")
    code2, bag2 = run_map_doc(mp, out, targets=["rdl"])
    assert code2 == 1
    assert any(d.code == "E405_SOURCE_NOT_FOUND" for d in bag2.errors)


def test_h16_ipxact_mixed_mem_reg_emits_warning(tmp_path: Path):
    xlsx = tmp_path / "demo.xlsx"
    generate_block_template(xlsx, with_examples=True, overwrite=True)
    code, bag, _ = run_block_gen(xlsx, tmp_path / "out_ix", targets=["ipxact"])
    assert code == 0
    assert any(d.code == "W_IPXACT_MEM_DROPPED" for d in bag.warnings)


def test_m01_to_m12_block_regressions(tmp_path: Path):
    # M01 + M02 + M03 + M04 + M05 + M06 + M07 + M08 + M09 + M10 + M11 + M12
    # M03: INTR first row with event + reg:regwidth=64
    m03 = _write_block_rows(
        tmp_path / "m03.xlsx",
        "m03",
        [["INTR(raw,en)", "0x0", "IRQ", "e0", "[0]", "POS", "", "", "", "reg:regwidth=64"]],
    )
    bag = DiagnosticBag()
    ir = build_block_ir(m03, load_access_map(), bag)
    assert not bag.has_errors(), bag.format_text(color=False)
    assert [c.computed_offset for c in ir.children[:2]] == [0, 8]

    # M04: MEM mementries override before layout
    m04 = _write_block_rows(
        tmp_path / "m04.xlsx",
        "m04",
        [
            ["MEM", "0x0", "RAM[1]", "", "32", "RW", "", "", "", "mem:mementries=4"],
            ["REG", "", "AFTER", "f", "[0]", "RW", "0"],
        ],
    )
    bag4 = DiagnosticBag()
    ir4 = build_block_ir(m04, load_access_map(), bag4)
    assert not bag4.has_errors(), bag4.format_text(color=False)
    assert ir4.children[1].computed_offset == 16

    # M05: explicit accesswidth > regwidth -> E012
    m05 = _write_block_rows(
        tmp_path / "m05.xlsx",
        "m05",
        [["REG", "0x0", "R0", "f", "[7:0]", "RW", "0", "", "", "regwidth=16;accesswidth=32"]],
    )
    bag5 = DiagnosticBag()
    build_block_ir(m05, load_access_map(), bag5)
    assert any(d.code == "E012_BAD_SYNTAX" for d in bag5.errors)

    # M06: J-col reset=2 on 1-bit field -> E103
    m06 = _write_block_rows(
        tmp_path / "m06.xlsx",
        "m06",
        [["REG", "0x0", "R0", "f", "[0]", "RW", "0", "", "", "reset=2"]],
    )
    bag6 = DiagnosticBag()
    build_block_ir(m06, load_access_map(), bag6)
    assert any(d.code == "E103_RESET_INVALID" for d in bag6.errors)

    # M07: W:ghost + !wbuffer_trigger passes; W:ARR[9] fails E301
    m07_ok = _write_block_rows(
        tmp_path / "m07_ok.xlsx",
        "m07_ok",
        [["REG", "0x0", "R0", "f", "[0]", "RW", "0", "W:ghost", "", "!wbuffer_trigger"]],
    )
    bag7ok = DiagnosticBag()
    build_block_ir(m07_ok, load_access_map(), bag7ok)
    assert not bag7ok.has_errors(), bag7ok.format_text(color=False)

    m07_bad = _write_block_rows(
        tmp_path / "m07_bad.xlsx",
        "m07_bad",
        [
            ["REG", "0x0", "ARR[2]", "f", "[0]", "RW", "0"],
            ["REG", "0x10", "R1", "f", "[0]", "RW", "0", "W:ARR[9]"],
        ],
    )
    bag7bad = DiagnosticBag()
    build_block_ir(m07_bad, load_access_map(), bag7bad)
    assert any(d.code == "E301_BAD_SHADOW_TRIGGER" for d in bag7bad.errors)

    # M08: EXT_REG with buffer_writes in J-col -> E105; INTR(raw,halten,haltmask) -> E104
    m08 = _write_block_rows(
        tmp_path / "m08.xlsx",
        "m08",
        [
            ["EXT_REG", "0x0", "E0", "f", "[0]", "RW", "0", "", "", "buffer_writes"],
            ["INTR(raw,halten,haltmask)", "0x10", "IRQ", "e0", "[0]", "POS"],
        ],
    )
    bag8 = DiagnosticBag()
    build_block_ir(m08, load_access_map(), bag8)
    codes8 = {d.code for d in bag8.errors}
    assert "E105_EXT_REG_SHADOW" in codes8
    assert "E104_INTR_INVALID" in codes8

    # M09: duplicate field_reset with default @reset -> E302
    m09 = _write_block_rows(
        tmp_path / "m09.xlsx",
        "m09",
        [
            ["SIGNAL", "", "rst2", "", "", "", "", "", "", "field_reset;activehigh;sync"],
            ["REG", "0x0", "R0", "f", "[0]", "RW", "0"],
        ],
    )
    bag9 = DiagnosticBag()
    build_block_ir(m09, load_access_map(), bag9)
    assert any(d.code == "E302_BAD_RESET_SIGNAL" for d in bag9.errors)

    # M10: multiline desc in RSVD(gap) compiles cleanly
    m10 = _write_block_rows(
        tmp_path / "m10.xlsx",
        "m10",
        [
            ["REG", "0x0", "R0", "f", "[0]", "RW", "0"],
            ["RSVD", "0x4", "GAP0", "", "0x10", "", "", "", "", "", "line1\nline2\n第三行"],
        ],
    )
    code10, bag10, _ = run_block_gen(m10, tmp_path / "out_m10", targets=["rdl"])
    assert code10 == 0, bag10.format_text(color=False)

    # M11: @module=module (SV keyword) rejected
    m11 = _write_block_rows(tmp_path / "m11.xlsx", "module", [["REG", "0x0", "R0", "f", "[0]", "RW", "0"]])
    bag11 = DiagnosticBag()
    build_block_ir(m11, load_access_map(), bag11)
    assert any(d.code == "E002_INVALID_IDENT" for d in bag11.errors)

    # M12: continuation row with only J col reg:regwidth=64 works; field:regwidth=64 fails
    m12_ok = _write_block_rows(
        tmp_path / "m12_ok.xlsx",
        "m12_ok",
        [
            ["REG", "0x0", "R0", "f", "[0]", "RW", "0"],
            ["", "", "", "", "", "", "", "", "", "reg:regwidth=64"],
        ],
    )
    bag12ok = DiagnosticBag()
    ir12 = build_block_ir(m12_ok, load_access_map(), bag12ok)
    assert not bag12ok.has_errors()
    assert ir12.children[0].regwidth == 64

    m12_bad = _write_block_rows(
        tmp_path / "m12_bad.xlsx",
        "m12_bad",
        [["REG", "0x0", "R0", "f", "[0]", "RW", "0", "", "", "field:regwidth=64"]],
    )
    bag12bad = DiagnosticBag()
    build_block_ir(m12_bad, load_access_map(), bag12bad)
    assert any(d.code == "E012_BAD_SYNTAX" for d in bag12bad.errors)


def test_m13_m17_m19_m20_m21_m22_m23_and_lows(tmp_path: Path):
    # M13: RDL string literal containing 'addrmap example {' ignored; included top addrmap discovered
    (tmp_path / "inc_top.rdl").write_text(
        'addrmap real_top { reg { field { sw=rw; } f[0:0]=0; } R0 @ 0x0; };\n',
        encoding="utf-8",
    )
    (tmp_path / "wrap.rdl").write_text(
        '`include "inc_top.rdl"\n// desc = "addrmap fake {"\n',
        encoding="utf-8",
    )
    mp13 = _write_map_rows(
        tmp_path / "m13.xlsx",
        "m13",
        [["SUBMAP", "u0", "0x0", "0x100", "RDL", "wrap.rdl", "real_top"]],
    )
    code13, bag13 = run_map_doc(mp13, tmp_path / "out_m13", targets=["summary"])
    assert code13 == 0, bag13.format_text(color=False)
    # M17: summary-only does NOT create out/rdl/
    assert not (tmp_path / "out_m13" / "rdl").exists()

    # M19: 2D array u[2][2] keeps notation and effective size
    leaf = _write_block_rows(tmp_path / "leaf19.xlsx", "leaf19", [["REG", "0x0", "R0", "f", "[0]", "RW", "0"]])
    mp19 = _write_map_rows(
        tmp_path / "m19.xlsx",
        "m19",
        [["SUBMAP", "u[2][2]+=0x40", "0x0", "0x100", "XLSX", str(leaf)]],
    )
    out19 = tmp_path / "out_m19"
    code19, bag19 = run_map_doc(mp19, out19, targets=["summary"])
    assert code19 == 0, bag19.format_text(color=False)
    csv19 = (out19 / "m19_addr_map.csv").read_text(encoding="utf-8")
    assert "u[2][2],u,leaf19,0x00000000,0x000000FF,0x10,0x100,6.2%" in csv19

    # M20: IP-XACT TopName matching unique addressBlock inside single memoryMap
    ix_xml = tmp_path / "ab.xml"
    ix_xml.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<ipxact:component xmlns:ipxact="http://www.accellera.org/XMLSchema/IPXACT/1685-2014">
  <ipxact:vendor>v</ipxact:vendor><ipxact:library>l</ipxact:library>
  <ipxact:name>c</ipxact:name><ipxact:version>1.0</ipxact:version>
  <ipxact:memoryMaps><ipxact:memoryMap><ipxact:name>mm0</ipxact:name>
    <ipxact:addressBlock>
      <ipxact:name>ab0</ipxact:name><ipxact:baseAddress>0</ipxact:baseAddress>
      <ipxact:range>0x10</ipxact:range><ipxact:width>32</ipxact:width>
      <ipxact:register><ipxact:name>R0</ipxact:name><ipxact:addressOffset>0</ipxact:addressOffset>
        <ipxact:size>32</ipxact:size>
        <ipxact:field><ipxact:name>f</ipxact:name><ipxact:bitOffset>0</ipxact:bitOffset><ipxact:bitWidth>1</ipxact:bitWidth></ipxact:field>
      </ipxact:register>
    </ipxact:addressBlock>
  </ipxact:memoryMap></ipxact:memoryMaps>
</ipxact:component>
""",
        encoding="utf-8",
    )
    mp20 = _write_map_rows(
        tmp_path / "m20.xlsx",
        "m20",
        [["SUBMAP", "u_ab", "0x0", "0x100", "IPXACT", "ab.xml", "ab0"]],
    )
    code20, bag20 = run_map_lint(mp20)
    assert code20 == 0, bag20.format_text(color=False)

    # M21: empty ZIP (not valid xlsx) -> clean E001, no KeyError traceback; out_dir is existing file -> exit 3
    bad_zip = tmp_path / "empty.xlsx"
    with zipfile.ZipFile(bad_zip, "w"):
        pass
    bag21 = DiagnosticBag()
    assert build_block_ir(bad_zip, load_access_map(), bag21) is None
    assert any(d.code == "E001_BAD_HEADER" for d in bag21.errors)

    file_as_out = tmp_path / "not_a_dir"
    file_as_out.write_text("hi", encoding="utf-8")
    code_nd, _ = run_map_doc(mp13, file_as_out, targets=["summary"])
    assert code_nd == 3

    # M22: CLI bad boolean with --diag-format json -> exit 3 + JSON output
    runner = CliRunner()
    res_cli = runner.invoke(main, ["gen", str(leaf), "-o", str(tmp_path / "o_cli"), "--err-if-bad-addr", "abc", "--diag-format", "json"])
    assert res_cli.exit_code == 3
    parsed_json = json.loads(res_cli.output)
    assert parsed_json["error_count"] >= 1

    # M23: Map with both missing file (E405) AND overlap (E404) reports BOTH
    mp23 = _write_map_rows(
        tmp_path / "m23.xlsx",
        "m23",
        [
            ["SUBMAP", "u_miss", "0x0", "0x20", "XLSX", "does_not_exist.xlsx"],
            ["MEM", "m_ov", "0x10", "0x20"],
        ],
    )
    code23, bag23 = run_map_lint(mp23)
    assert code23 == 1
    codes23 = {d.code for d in bag23.errors}
    assert "E405_SOURCE_NOT_FOUND" in codes23
    assert "E404_MAP_OVERLAP" in codes23

    # L03: syntax strictness & Decimal precision
    with pytest.raises(ValueError):
        parse_bits("[0")
    with pytest.raises(ValueError):
        parse_bits("0]")
    with pytest.raises(ValueError):
        parse_shadow("W:a; W:b")
    with pytest.raises(ValueError):
        parse_rdl_props("sw=")
    with pytest.raises(ValueError):
        parse_kind("INTR(raw,,en)")
    assert parse_size("9007199254740993.0") == 9007199254740993

    # L04: config override non-mapping root rejected
    bad_yaml = tmp_path / "bad_override.yaml"
    bad_yaml.write_text("[]\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_access_map(bad_yaml)

    # L05: reversible percent-encoding in SourceMap
    sm = SourceMap()
    loc_pct = SourceLoc(file="a%7C|b.xlsx", sheet="Sheet1", row=5, col="C")
    marker = format_src_marker(loc_pct)
    sm.register_file(tmp_path / "t.rdl", marker + "\nreg {};\n")
    found_loc, _ = sm.resolve(tmp_path / "t.rdl", 2)
    assert found_loc is not None and found_loc.file == "a%7C|b.xlsx"


_CTRL = ["REG", "", "CTRL", "data", "[3:0]", "RW", "0"]
_A_RDL = "addrmap A_t { reg { field {} data[0:0]; } ctrl; };\n"
_B_RDL = "addrmap B_t { A_t nested @ 0; };\n"


def test_html_preserves_unrelated_files(tmp_path):
    block = _write_block_rows(tmp_path / "demo.xlsx", "demo", [_CTRL])
    keep = tmp_path / "out/html/manual/keep.txt"
    keep.parent.mkdir(parents=True)
    keep.write_text("notes")
    code, bag, _ = run_block_gen(block, tmp_path / "out", targets=["html"])
    assert code == 0, bag.format_text()
    assert keep.read_text() == "notes"


@pytest.mark.parametrize("is_map", [False, True])
def test_publish_conflict_keeps_previous_rdl(tmp_path, is_map):
    out = tmp_path / "out"
    (out / "rdl").mkdir(parents=True)
    old = out / "rdl/demo.rdl"
    old.write_text("old")
    (out / "uvm").write_text("keep")
    targets = ["rdl", "uvm"]
    if is_map:
        sheet = _write_map_rows(tmp_path / "demo.xlsx", "demo", [["MEM", "ram", "0", "4K"]])
        code, _ = run_map_doc(sheet, out, targets=targets)
    else:
        sheet = _write_block_rows(tmp_path / "demo.xlsx", "demo", [_CTRL])
        code, _, _ = run_block_gen(sheet, out, targets=targets)
    assert code == 3
    assert old.read_text() == "old"
    assert (out / "uvm").read_text() == "keep"


@pytest.mark.parametrize("mode", ["dependency", "two_tops", "include"])
def test_map_manifest_rebuilds_without_original_sources(tmp_path, mode):
    from csr_gen.runner import make_compiler

    src = tmp_path / "src"
    src.mkdir()
    (src / "a.rdl").write_text(_A_RDL)
    (src / "b.rdl").write_text(_B_RDL)
    rows = [
        ["SUBMAP", "u_a", "0", "4K", "RDL", "a.rdl", "A_t"],
        ["SUBMAP", "u_b", "0x1000", "4K", "RDL", "b.rdl", "B_t"],
    ]
    if mode == "two_tops":
        (src / "a.rdl").write_text(_A_RDL + _B_RDL)
        rows[1][5] = "a.rdl"
    elif mode == "include":
        (src / "both.rdl").write_text('`include "a.rdl"\n`include "b.rdl"\n')
        rows = [["SUBMAP", "u_b", "0", "4K", "RDL", "both.rdl", "B_t"]]
    sheet = _write_map_rows(src / "soc.xlsx", "soc", rows)
    code, bag = run_map_doc(sheet, tmp_path / "out", targets=["rdl"])
    assert code == 0, bag.format_text()
    src.rename(tmp_path / "unavailable")
    rdl = tmp_path / "out/rdl"
    manifest = json.loads((rdl / "manifest.json").read_text())
    compiler = make_compiler(DiagnosticBag(), SourceMap())
    for entry in manifest["compile_order"]:
        compiler.compile_file(str(rdl / entry["rdl_file"]))
    assert compiler.elaborate(top_def_name=manifest["top"]).top.find_by_path("u_b.nested.ctrl") is not None


def _ral_case(tmp_path, members, calls, *, extra="", create=True):
    init = 'default_map = create_map("d", 0, 4, UVM_LITTLE_ENDIAN);' if create else ""
    (tmp_path / "main.sv").write_text(f"""
class reg_t #(parameter int BW=8) extends uvm_reg;
    rand uvm_reg_field flag;
    function new(string name); super.new(name, 32, 0); endfunction
    function void build(); flag.configure(this, BW, 0, "RW", 0, 0, 1, 1, 0); endfunction
endclass
{extra}
class top_blk extends uvm_reg_block;
    {members}
    function void build(); {init} {calls} endfunction
endclass
""")
    mp = _write_map_rows(tmp_path / "soc.xlsx", "soc", [["SUBMAP", "u", "0", "4K", "RAL", "main.sv", "top_blk"]])
    code, bag = run_map_doc(mp, tmp_path / "out", targets=["rdl"])
    assert code == 0 and not bag.warnings, bag.format_text()
    return (tmp_path / "out/rdl/top_blk.rdl").read_text()


def test_ral_signed_logical_shift(tmp_path):
    text = _ral_case(
        tmp_path, "localparam int OFF = (32'sh80000000 >> 28) & 32'hFF; reg_t ctrl;", "default_map.add_reg(ctrl, OFF);"
    )
    assert "ctrl @ 0x8;" in text


def test_ral_child_block_specializations(tmp_path):
    text = _ral_case(
        tmp_path,
        "child #(16) u1; child #(32) u2;",
        "default_map.add_submap(u1.default_map, 0); default_map.add_submap(u2.default_map, 256);",
        extra="""
class child #(parameter int OFF=4) extends uvm_reg_block;
    reg_t ctrl;
    function void build();
        default_map = create_map("d", 0, 4, UVM_LITTLE_ENDIAN);
        default_map.add_reg(ctrl, OFF);
    endfunction
endclass""",
    )
    assert "ctrl @ 0x10;" in text and "ctrl @ 0x20;" in text


def test_ral_named_parameter(tmp_path):
    text = _ral_case(
        tmp_path,
        "reg_t #(.BW(4 + (2 * 4))) ctrl; reg_t other;",
        "default_map.add_reg(ctrl, 0); default_map.add_reg(other, 8);",
    )
    assert "flag[11:0]" in text and "ctrl @ 0x0;" in text


def test_ral_first_map_alias_and_scale(tmp_path):
    text = _ral_case(
        tmp_path,
        "reg_t ctrl, other; uvm_reg_map apb;",
        'apb = create_map("apb", 0, 4, UVM_LITTLE_ENDIAN, 0); default_map.add_reg(ctrl, 2); apb.add_reg(other, 0);',
        create=False,
    )
    assert "ctrl @ 0x8;" in text and "other @ 0x0;" in text


@pytest.mark.parametrize("argument", ["16", ".OFF(8 + 8)"])
def test_ral_helper_parameters_shadow_class_constants(tmp_path, argument):
    text = _ral_case(
        tmp_path,
        """reg_t ctrl;
        localparam int OFF=4;
        function void setup(int OFF); default_map.add_reg(ctrl, OFF); endfunction""",
        f"setup({argument});",
    )
    assert "ctrl @ 0x10;" in text


def test_later_property_row_controls_register_layout(tmp_path):
    xlsx = _write_block_rows(
        tmp_path / "demo.xlsx",
        "demo",
        [
            _CTRL + ["", "", "reg:regwidth=32"],
            [""] * 9 + ["reg:regwidth=64"],
            ["REG", "", "NEXT", "en", "0", "RW", "0"],
        ],
    )
    code, bag, _ = run_block_gen(xlsx, tmp_path / "out", targets=["rdl"])
    assert code == 0, bag.format_text()
    assert "NEXT @ 0x8;" in (tmp_path / "out/rdl/demo.rdl").read_text()


def test_intr_parity_unset_disables_rtl(tmp_path):
    xlsx = _write_block_rows(
        tmp_path / "demo.xlsx",
        "demo",
        [["INTR2", "0", "I2", "ev", "[0]", "POS", "", "", "", "!paritycheck"]],
        parity=True,
    )
    code, bag, _ = run_block_gen(xlsx, tmp_path / "out", targets=["rtl"])
    assert code == 0, bag.format_text()
    assert ".ev.parity" not in (tmp_path / "out/rtl/demo.sv").read_text()


def test_j_reset_expression(tmp_path):
    xlsx = _write_block_rows(tmp_path / "demo.xlsx", "demo", [_CTRL + ["", "", "reset=1 << 2"]])
    code, bag, _ = run_block_gen(xlsx, tmp_path / "out", targets=["rdl", "rtl"])
    assert code == 0, bag.format_text()
    assert "reset = 0x4;" in (tmp_path / "out/rdl/demo.rdl").read_text()


@pytest.mark.parametrize("keyword", ["tri", "fork", "join_any", "endproperty"])
def test_reject_sv_module_keywords(tmp_path, keyword):
    xlsx = _write_block_rows(tmp_path / "demo.xlsx", keyword, [_CTRL])
    code, bag, _ = run_block_gen(xlsx, tmp_path / "out", targets=["rtl"])
    assert code == 1 and any(d.code == "E002_INVALID_IDENT" for d in bag.errors)


@pytest.mark.parametrize("command", ["gen", "doc"])
def test_strict_export_stops_before_publishing(tmp_path, command):
    block = generate_block_template(tmp_path / "demo.xlsx", with_examples=True)
    sheet = (
        block
        if command == "gen"
        else _write_map_rows(tmp_path / "soc.xlsx", "soc", [["SUBMAP", "u", "0", "4K", "XLSX", block.name]])
    )
    out = tmp_path / "out"
    result = CliRunner().invoke(main, [command, str(sheet), "-o", str(out), "--targets", "rdl,ipxact", "--strict"])
    assert result.exit_code == 1 and "W_IPXACT_MEM_DROPPED" in result.output, result.output
    assert not (out / "rdl").exists() and not (out / "ipxact").exists()


def test_publish_rolls_back_late_replace_error(tmp_path, monkeypatch):
    import os

    block = _write_block_rows(tmp_path / "demo.xlsx", "demo", [_CTRL])
    out = tmp_path / "out"
    (out / "rdl").mkdir(parents=True)
    old = out / "rdl/demo.rdl"
    old.write_text("previous")
    replace = os.replace

    def fail_uvm(src, dst):
        if Path(dst) == out / "uvm/demo_ral.sv":
            raise OSError("simulated I/O failure")
        replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_uvm)
    code, _, _ = run_block_gen(block, out, targets=["rdl", "uvm"])
    assert code == 3
    assert old.read_text() == "previous"
    assert not (out / "uvm").exists()


def test_ral_register_helper_width_uses_caller_argument(tmp_path):
    text = _ral_case(
        tmp_path,
        "custom_reg ctrl;",
        "default_map.add_reg(ctrl, 0);",
        extra="""
class custom_reg extends uvm_reg;
    rand uvm_reg_field flag;
    function new(string name); super.new(name, 32, 0); endfunction
    function void setup(int w, int bitpos=4); flag.configure(this, w, bitpos, "RW", 0, 0, 1, 1, 0); endfunction
    function void build(); setup(8); endfunction
endclass""",
    )
    assert "flag[11:4]" in text


def test_ral_arithmetic_and_logical_right_shift():
    assert _eval_sv_int("8'sh80 >> 2", {}) == 32
    assert _eval_sv_int("8'sh80 >>> 2", {}) == -32
    assert _eval_sv_int("(16'hFF00 | 16'hAA) >> 8", {}) == 255


def test_ral_dependent_parameters_recomputed_for_submap(tmp_path):
    text = _ral_case(
        tmp_path,
        "child #(.BASE(8)) sub;",
        "default_map.add_submap(sub.default_map, 0);",
        extra="""
class child #(parameter int BASE=2, parameter int STEP=(BASE + 4)) extends uvm_reg_block;
    localparam int ADDR = STEP * 4;
    reg_t #(STEP) ctrl;
    function void build();
        default_map = create_map("d", 0, 4, UVM_LITTLE_ENDIAN);
        default_map.add_reg(ctrl, ADDR);
    endfunction
endclass""",
    )
    assert "ctrl @ 0x30;" in text and "flag[11:0]" in text


def test_ral_logical_shift_by_operand_width():
    assert _eval_sv_int("8'hFF >> 8", {}) == 0
