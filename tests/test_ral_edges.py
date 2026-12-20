from __future__ import annotations

import sys
from pathlib import Path

from csr_gen.diagnostics import DiagnosticBag, SourceLoc, SourceMap
from csr_gen.importers.ral_importer import import_ral_to_rdl
from csr_gen.loader import load_workbook_checked
from csr_gen.template_gen import save_workbook_atomic


def test_ral_filelist_defines_named_configure_and_transitive_inheritance(tmp_path: Path):
    inc_dir = tmp_path / "inc"
    inc_dir.mkdir()
    (inc_dir / "defs.svh").write_text("`define MY_BASE_OFF 32'h20\n", encoding="utf-8")

    sv_regs = tmp_path / "regs.sv"
    sv_regs.write_text(
        """
`include "defs.svh"
class base_reg extends uvm_reg;
  function new(string name = "base_reg");
    super.new(name, 32, UVM_NO_COVERAGE);
  endfunction
endclass

class leaf_reg extends base_reg;
  rand uvm_reg_field mode;
  function new(string name = "leaf_reg");
    super.new(name);
  endfunction
  virtual function void build();
    mode = uvm_reg_field::type_id::create("mode");
    mode.configure(.parent(this), .size(4), .lsb_pos(8), .access("W1C"), .volatile(0), .reset(4'hA), .has_reset(1), .is_rand(1), .individually_accessible(0));
  endfunction
endclass
""",
        encoding="utf-8",
    )
    sv_top = tmp_path / "top.sv"
    sv_top.write_text(
        """
`include "defs.svh"
class fl_blk extends uvm_reg_block;
  rand leaf_reg cfg;
  `ifdef HAS_OPT
  rand leaf_reg opt;
  `endif
  function new(string name = "fl_blk");
    super.new(name);
  endfunction
  virtual function void build();
    default_map = create_map("default_map", 0, 4, UVM_LITTLE_ENDIAN);
    default_map.add_reg(cfg, `MY_BASE_OFF, "RW");
    `ifdef HAS_OPT
    default_map.add_reg(opt, 32'h40, "RW");
    `endif
  endfunction
endclass
""",
        encoding="utf-8",
    )
    sub_f = tmp_path / "sub.f"
    sub_f.write_text(f"+incdir+{inc_dir}\n+define+HAS_OPT=1\n{sv_regs}\n", encoding="utf-8")
    top_f = tmp_path / "ral.f"
    top_f.write_text(f"-f {sub_f}\n{sv_top}\n", encoding="utf-8")

    bag = DiagnosticBag()
    res = import_ral_to_rdl(
        top_f,
        top_name="fl_blk",
        defines=[],
        cache_dir=tmp_path / "cache",
        loc=SourceLoc(file="m.xlsx", row=6),
        import_chain=[],
        bag=bag,
        source_map=SourceMap(),
    )
    assert res is not None, bag.format_text(color=False)
    rdl = res[0].read_text(encoding="utf-8")
    assert "leaf_reg__t cfg @ 0x20;" in rdl
    assert "leaf_reg__t opt @ 0x40;" in rdl
    assert "mode[11:8];" in rdl
    assert "reset = 0xA;" in rdl
    assert "onwrite = woclr;" in rdl


def test_batch_d_extern_this_comments_inheritance_wo_noaccess_cache_and_26_access(tmp_path: Path):

    from csr_gen.importers.ral_importer import UVM_ACCESS_MAP
    from csr_gen.map_runner import run_map_doc
    from csr_gen.template_gen import generate_map_template

    # 1. Extern method + leading comments + this. prefix + 64-bit base + super.build() + submap axi_map + WO tightening + '1 + (32/8)<<2
    sv1 = tmp_path / "ral_a.sv"
    sv1.write_text(
        """
// Base 64-bit register
class base64_reg extends uvm_reg;
  // base field
  rand uvm_reg_field base_f;
  function new(string name = "base64_reg");
    // call super
    super.new(name, 64, UVM_NO_COVERAGE);
  endfunction
  virtual function void build();
    this.base_f = uvm_reg_field::type_id::create("base_f");
    this.base_f.configure(this, 4, 0, "W1C", 0, '1, 1, 1, 0);
  endfunction
endclass

// Same-named ctrl_reg in RAL A (will coexist with RAL B!)
class ctrl_reg extends base64_reg;
  // child field with NOACCESS & has_reset=0
  rand uvm_reg_field na_f;
  // RO field with has_reset=0
  rand uvm_reg_field ro_f;
  function new(string name = "ctrl_reg");
    super.new(name);
  endfunction
  extern virtual function void build();
endclass

function void ctrl_reg::build();
  super.build();
  this.na_f = uvm_reg_field::type_id::create("na_f");
  this.na_f.configure(this, 1, 4, "NOACCESS", 0, 0, 0, 1, 0);
  this.ro_f = uvm_reg_field::type_id::create("ro_f");
  this.ro_f.configure(this, 1, 5, "RO", 0, 0, 0, 1, 0);
endfunction

class sub_multi extends uvm_reg_block;
  // reg with leading comment
  rand ctrl_reg r_sub;
  function new(string name = "sub_multi"); super.new(name); endfunction
  extern virtual function void build();
endclass

function void sub_multi::build();
  this.default_map = create_map("default_map", 0, 8, UVM_LITTLE_ENDIAN);
  this.axi_map = create_map("axi_map", 0, 8, UVM_LITTLE_ENDIAN);
  this.default_map.add_reg(this.r_sub, 0, "RW");
  this.axi_map.add_reg(this.r_sub, (32 / 8) << 2, "WO");
endfunction

class ral_a_top extends uvm_reg_block;
  // sub block
  rand sub_multi u_sub;
  function new(string name = "ral_a_top"); super.new(name); endfunction
  virtual function void build();
    this.default_map = create_map("default_map", 0, 8, UVM_LITTLE_ENDIAN);
    this.default_map.add_submap(this.u_sub.axi_map, 32'h100);
  endfunction
endclass
""",
        encoding="utf-8",
    )

    # RAL B also defines `ctrl_reg` (different layout) to test namespace isolation
    sv2 = tmp_path / "ral_b.sv"
    sv2.write_text(
        """
class ctrl_reg extends uvm_reg;
  rand uvm_reg_field b_en;
  function new(string name = "ctrl_reg"); super.new(name, 32, UVM_NO_COVERAGE); endfunction
  virtual function void build();
    b_en = uvm_reg_field::type_id::create("b_en");
    b_en.configure(this, 1, 0, "RW", 0, 0, 1, 1, 0);
  endfunction
endclass
class ral_b_top extends uvm_reg_block;
  rand ctrl_reg r_b;
  function new(string name = "ral_b_top"); super.new(name); endfunction
  virtual function void build();
    default_map = create_map("default_map", 0, 4, UVM_LITTLE_ENDIAN);
    default_map.add_reg(r_b, 32'h0, "RW");
  endfunction
endclass
""",
        encoding="utf-8",
    )

    # Mount both RAL A and RAL B in one Map and compile through PeakRDL!
    mp = tmp_path / "dual_ral_map.xlsx"
    generate_map_template(mp, module_name="dual_ral_map")
    wb = load_workbook_checked(mp)
    ws = wb["Sheet1"]
    ws.cell(6, 1, "SUBMAP")
    ws.cell(6, 2, "u_ral_a")
    ws.cell(6, 3, "0x0")
    ws.cell(6, 4, "4K")
    ws.cell(6, 5, "RAL")
    ws.cell(6, 6, "./ral_a.sv")
    ws.cell(7, 1, "SUBMAP")
    ws.cell(7, 2, "u_ral_b")
    ws.cell(7, 3, "0x1000")
    ws.cell(7, 4, "4K")
    ws.cell(7, 5, "RAL")
    ws.cell(7, 6, "./ral_b.sv")
    save_workbook_atomic(wb, mp, overwrite=True)

    out_dir = tmp_path / "out_dual"
    code, bag = run_map_doc(mp, out_dir, targets=["rdl", "summary", "html"])
    assert code == 0, bag.format_text(color=False)

    ral_a_rdls = list((out_dir / ".cache" / "ral").glob("*_ral_a_top.rdl"))
    assert ral_a_rdls
    rdl_a = ral_a_rdls[0].read_text(encoding="utf-8")
    assert "regwidth = 64;" in rdl_a
    assert "reset = 0xF;" in rdl_a  # '1 on 4-bit field -> 0xF
    assert "@ 0x10;" in rdl_a  # (32 / 8) << 2 == 16 == 0x10
    assert "sw = w;" in rdl_a and "onwrite = woclr;" in rdl_a  # WO tightening on W1C
    assert "sub_multi__axi_map" in rdl_a

    # 2. Second import hits SHA-256 cache (.meta.json)
    cache_dir = tmp_path / "c_hit"
    bag1 = DiagnosticBag()
    res1 = import_ral_to_rdl(
        sv1,
        top_name="ral_a_top",
        defines=[],
        cache_dir=cache_dir,
        loc=SourceLoc(file="m.xlsx", row=6),
        import_chain=[],
        bag=bag1,
        source_map=SourceMap(),
    )
    assert res1 is not None
    mtime1 = res1[0].stat().st_mtime_ns
    bag2 = DiagnosticBag()
    res2 = import_ral_to_rdl(
        sv1,
        top_name="ral_a_top",
        defines=[],
        cache_dir=cache_dir,
        loc=SourceLoc(file="m.xlsx", row=6),
        import_chain=[],
        bag=bag2,
        source_map=SourceMap(),
    )
    assert res2 is not None
    assert res2[0].stat().st_mtime_ns == mtime1  # cache hit, not rewritten

    # 3. Verify all 26 UVM Access entries in UVM_ACCESS_MAP
    assert len(UVM_ACCESS_MAP) == 26
    for acc, expected_props in UVM_ACCESS_MAP.items():
        assert "sw" in expected_props, f"Missing sw for {acc}"


def test_audit2_ral_same_type_inst_dual_maps_pkg_alias_super_and_inc_cache(tmp_path: Path):

    from csr_gen.map_runner import run_map_doc
    from csr_gen.template_gen import generate_map_template

    inc_svh = tmp_path / "off.svh"
    inc_svh.write_text("`define R_OFF 32'h8\n", encoding="utf-8")

    sv = tmp_path / "vendor_ral.sv"
    sv.write_text(
        """
`include "off.svh"
class base_v extends uvm_pkg::uvm_reg;
  rand uvm_pkg::uvm_reg_field bf;
  function new(string name="base_v"); super.new(name, 32, UVM_NO_COVERAGE); endfunction
  virtual function void build();
    bf = uvm_reg_field::type_id::create("bf");
    bf.configure(this, 8, 0, "RW", 0, ~8'h0, 1, 1, 0);
  endfunction
endclass

// Same class name and instance name (`rand ctrl_reg ctrl_reg;`), paren-less `super.build;`
class ctrl_reg extends ip_pkg::base_v;
  function new(string name="ctrl_reg"); super.new(name); endfunction
  virtual function void build();
    super.build;
  endfunction
endclass

class dual_map_blk extends uvm_pkg::uvm_reg_block;
  rand ctrl_reg ctrl_reg;
  function new(string name="dual_map_blk"); super.new(name); endfunction
  virtual function void build();
    apb_map = create_map("apb_map", 0, 4, UVM_LITTLE_ENDIAN);
    axi_map = create_map("axi_map", 0, 4, UVM_LITTLE_ENDIAN);
    default_map = apb_map;
    apb_map.add_reg(ctrl_reg, `R_OFF, "RW");
    axi_map.add_reg(ctrl_reg, 32'h10, "RO");
  endfunction
endclass
""",
        encoding="utf-8",
    )

    # Mount BOTH `dual_map_blk:apb_map` and `dual_map_blk:axi_map` from the same file in one Map (P0-4, P0-5, P1-8)
    mp = tmp_path / "same_file_maps.xlsx"
    generate_map_template(mp, module_name="same_file_maps")
    wb = load_workbook_checked(mp)
    ws = wb["Sheet1"]
    ws.cell(6, 1, "SUBMAP")
    ws.cell(6, 2, "u_apb")
    ws.cell(6, 3, "0x0")
    ws.cell(6, 4, "4K")
    ws.cell(6, 5, "RAL")
    ws.cell(6, 6, "./vendor_ral.sv")
    ws.cell(6, 7, "dual_map_blk:apb_map")
    ws.cell(7, 1, "SUBMAP")
    ws.cell(7, 2, "u_axi")
    ws.cell(7, 3, "0x1000")
    ws.cell(7, 4, "4K")
    ws.cell(7, 5, "RAL")
    ws.cell(7, 6, "./vendor_ral.sv")
    ws.cell(7, 7, "dual_map_blk:axi_map")
    save_workbook_atomic(wb, mp, overwrite=True)

    out_dir = tmp_path / "out_same"
    code, bag = run_map_doc(mp, out_dir, targets=["rdl", "summary"])
    assert code == 0, bag.format_text(color=False)
    apb_rdl = next((out_dir / ".cache" / "ral").glob("*_dual_map_blk__apb_map.rdl")).read_text(encoding="utf-8")
    assert "ctrl_reg__t ctrl_reg @ 0x8;" in apb_rdl
    assert "reset = 0xFF;" in apb_rdl  # ~8'h0 masked to 8-bit -> 0xFF

    # Cache invalidation when included .svh changes
    cdir = tmp_path / "inc_cache"
    r1 = import_ral_to_rdl(
        sv,
        top_name="dual_map_blk",
        defines=[],
        cache_dir=cdir,
        loc=SourceLoc(file="m.xlsx", row=6),
        import_chain=[],
        bag=DiagnosticBag(),
        source_map=SourceMap(),
    )
    assert r1 is not None and "@ 0x8;" in r1[0].read_text(encoding="utf-8")
    inc_svh.write_text("`define R_OFF 32'h24\n", encoding="utf-8")
    r2 = import_ral_to_rdl(
        sv,
        top_name="dual_map_blk",
        defines=[],
        cache_dir=cdir,
        loc=SourceLoc(file="m.xlsx", row=6),
        import_chain=[],
        bag=DiagnosticBag(),
        source_map=SourceMap(),
    )
    assert r2 is not None and "@ 0x24;" in r2[0].read_text(encoding="utf-8")


def test_audit3_ral_alias_mix_wrong_map_keywords_and_param_extern(tmp_path: Path):

    from csr_gen.map_runner import run_map_doc
    from csr_gen.template_gen import generate_map_template

    sv = tmp_path / "a3_ral.sv"
    sv.write_text(
        """
localparam int OFF_A = 4, OFF_B = 8;

class my_param_reg #(parameter int W = 32) extends uvm_reg;
  rand uvm_reg_field level;
  rand uvm_reg_field field;
  rand uvm_reg_field signal;
  function new(string name = "my_param_reg"); super.new(name, W, UVM_NO_COVERAGE); endfunction
  extern virtual function void build();
endclass

function void my_param_reg::build();
  level = uvm_reg_field::type_id::create("level");
  level.configure(this, 4, 0, "RW", 0, 0, 1, 1, 0);
  field = uvm_reg_field::type_id::create("field");
  field.configure(this, 4, 4, "RW", 0, 0, 1, 1, 0);
  signal = uvm_reg_field::type_id::create("signal");
  signal.configure(this, 4, 8, "RW", 0, 0, 1, 1, 0);
endfunction

class mix_alias_blk extends uvm_reg_block;
  rand my_param_reg level;
  rand my_param_reg mem;
  function new(string name = "mix_alias_blk"); super.new(name); endfunction
  virtual function void build();
    apb_map = create_map("apb_map", 0, 4, UVM_LITTLE_ENDIAN);
    default_map = apb_map;
    apb_map.add_reg(level, OFF_A, "RW");
    default_map.add_reg(mem, OFF_B, "RW");
  endfunction
endclass
""",
        encoding="utf-8",
    )

    # 1. Wrong map name -> E502_IMPORT_FAILED (P1-6)
    bag_bad = DiagnosticBag()
    res_bad = import_ral_to_rdl(
        sv,
        top_name="mix_alias_blk:wrong_map",
        defines=[],
        cache_dir=tmp_path / "c_bad",
        loc=SourceLoc(file="m.xlsx", row=6),
        import_chain=[],
        bag=bag_bad,
        source_map=SourceMap(),
    )
    assert res_bad is None
    assert any(d.code == "E502_IMPORT_FAILED" and "wrong_map" in d.message for d in bag_bad.errors)

    # 2. Mixed apb_map/default_map alias + RDL keyword fields/instances + parameterized extern build -> compiles in PeakRDL!
    mp = tmp_path / "a3_map.xlsx"
    generate_map_template(mp, module_name="a3_map")
    wb = load_workbook_checked(mp)
    ws = wb["Sheet1"]
    ws.cell(6, 1, "SUBMAP")
    ws.cell(6, 2, "u_mix")
    ws.cell(6, 3, "0x0")
    ws.cell(6, 4, "4K")
    ws.cell(6, 5, "RAL")
    ws.cell(6, 6, "./a3_ral.sv")
    save_workbook_atomic(wb, mp, overwrite=True)

    out_dir = tmp_path / "out_a3_ral"
    code, bag = run_map_doc(mp, out_dir, targets=["rdl", "summary"])
    assert code == 0, bag.format_text(color=False)
    rdl = next((out_dir / ".cache" / "ral").glob("*_mix_alias_blk.rdl")).read_text(encoding="utf-8")
    assert "\\level @ 0x4;" in rdl
    assert "\\mem @ 0x8;" in rdl
    assert "} \\field[7:4];" in rdl
    assert "} \\signal[11:8];" in rdl





def test_ral_multiple_root_blocks_requires_top_name(tmp_path: Path):
    sv = tmp_path / "two_roots.sv"
    sv.write_text(
        """
class blk_a extends uvm_reg_block;
  function new(string name = "blk_a"); super.new(name); endfunction
  virtual function void build(); default_map = create_map("default_map", 0, 4, UVM_LITTLE_ENDIAN); endfunction
endclass
class blk_b extends uvm_reg_block;
  function new(string name = "blk_b"); super.new(name); endfunction
  virtual function void build(); default_map = create_map("default_map", 0, 4, UVM_LITTLE_ENDIAN); endfunction
endclass
""",
        encoding="utf-8",
    )
    bag = DiagnosticBag()
    res = import_ral_to_rdl(
        sv,
        top_name=None,
        defines=[],
        cache_dir=tmp_path / "cache",
        loc=SourceLoc(file="m.xlsx", row=6),
        import_chain=[],
        bag=bag,
        source_map=SourceMap(),
    )
    assert res is None
    e502 = [d for d in bag.errors if d.code == "E502_IMPORT_FAILED"]
    assert e502 and "blk_a" in e502[0].message and "blk_b" in e502[0].message


def test_ral_missing_pyslang_reports_e501(tmp_path: Path, monkeypatch):
    sv = tmp_path / "any.sv"
    sv.write_text("class x extends uvm_reg_block; endclass\n", encoding="utf-8")
    monkeypatch.setitem(sys.modules, "pyslang", None)
    bag = DiagnosticBag()
    res = import_ral_to_rdl(
        sv,
        top_name=None,
        defines=[],
        cache_dir=tmp_path / "cache",
        loc=SourceLoc(file="m.xlsx", row=6),
        import_chain=[],
        bag=bag,
        source_map=SourceMap(),
    )
    assert res is None
    assert any(d.code == "E501_PYSLANG_MISSING" for d in bag.errors)
