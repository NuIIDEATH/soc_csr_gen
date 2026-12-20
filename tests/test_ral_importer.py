from __future__ import annotations

from pathlib import Path

from csr_gen.diagnostics import DiagnosticBag, SourceLoc, SourceMap
from csr_gen.importers.ral_importer import UVM_ACCESS_MAP, import_ral_to_rdl
from csr_gen.loader import load_workbook_checked
from csr_gen.map_runner import run_map_doc
from csr_gen.template_gen import generate_map_template, save_workbook_atomic


def _build_rich_ral_sv() -> str:
    # Build register with all 25+ UVM Access types across multiple 32-bit regs
    access_list = list(UVM_ACCESS_MAP.keys())
    reg_classes: list[str] = []
    add_lines: list[str] = []
    member_lines: list[str] = []

    for i, acc in enumerate(access_list):
        rcls = f"acc_{acc.lower()}_reg"
        member_lines.append(f"  rand {rcls} r_{acc.lower()};")
        reg_classes.append(
            f"""
// Access test register for {acc}
class {rcls} extends uvm_reg;
  rand uvm_reg_field f0;
  function new(string name = "{rcls}");
    super.new(name, 32, UVM_NO_COVERAGE);
  endfunction
  virtual function void build();
    f0 = uvm_reg_field::type_id::create("f0");
    f0.configure(this, 1, 0, "{acc}", 0, 1'h0, 1, 1, 0);
  endfunction
endclass"""
        )
        add_lines.append(f'    default_map.add_reg(r_{acc.lower()}, 32\'h{i * 4:04X}, "RW");')

    return f"""
`ifdef EXTRA_FEATURE
  // Macro enabled
`endif

// Channel sub-block
class ch_blk extends uvm_reg_block;
  localparam int CH_OFF = 32'h0;
  rand acc_rw_reg cfg;
  function new(string name = "ch_blk");
    super.new(name);
  endfunction
  virtual function void build();
    default_map = create_map("default_map", 0, 4, UVM_LITTLE_ENDIAN);
    cfg = acc_rw_reg::type_id::create("cfg");
    cfg.build();
    default_map.add_reg(cfg, CH_OFF, "RW");
  endfunction
endclass

// Memory block
class lut_mem extends uvm_mem;
  function new(string name = "lut_mem");
    super.new(name, 64, 32, "RW", UVM_NO_COVERAGE);
  endfunction
endclass
{"".join(reg_classes)}

// Top RAL block with for/foreach loops, Block:Map, and dynamic if branch
class top_ral_blk extends uvm_reg_block;
  localparam int N_CH = 4;
  rand ch_blk ch[N_CH];
  rand ch_blk irreg[3];
  rand ch_blk fe_ch[2];
  rand lut_mem lut;
{chr(10).join(member_lines)}
  function new(string name = "top_ral_blk");
    super.new(name);
  endfunction
  virtual function void build();
    default_map = create_map("default_map", 0, 4, UVM_LITTLE_ENDIAN);
    axi_map = create_map("axi_map", 0, 4, UVM_LITTLE_ENDIAN);
{chr(10).join(add_lines)}
    // Arithmetic-progression array (folds to ch[4] @ 0x100 += 0x40)
    for (int i = 0; i < N_CH; i++) begin
      default_map.add_submap(ch[i].default_map, 32'h100 + i * 32'h40);
    end
    // Non-uniform offsets (expands individually)
    default_map.add_submap(irreg[0].default_map, 32'h300);
    default_map.add_submap(irreg[1].default_map, 32'h310);
    default_map.add_submap(irreg[2].default_map, 32'h390);
    // Foreach loop (folds to fe_ch[2] @ 0x600 += 0x20)
    foreach (fe_ch[k]) begin
      default_map.add_submap(fe_ch[k].default_map, 32'h600 + k * 32'h20);
    end
    // Memory
    default_map.add_mem(lut, 32'h400, "RW");
    // Alternate map
    axi_map.add_reg(r_rw, 32'h0, "RO");
    // Dynamic branch triggers W503
    if (cfg_en) begin
      default_map.add_reg(r_ro, 32'hF00, "RO");
    end
  endfunction
endclass
"""


def test_ral_importer_rich_features(tmp_path: Path):
    sv = tmp_path / "pcie_ral.sv"
    sv.write_text(_build_rich_ral_sv(), encoding="utf-8")

    bag = DiagnosticBag()
    sm = SourceMap()
    chain = [SourceLoc(file="soc_top.xlsx", sheet="Sheet1", row=7, col="B", context="u_pcie")]
    res = import_ral_to_rdl(
        sv,
        top_name="top_ral_blk:default_map",
        defines=["EXTRA_FEATURE=1"],
        cache_dir=tmp_path / "cache",
        loc=SourceLoc(file="soc_top.xlsx", sheet="Sheet1", row=7, col="F"),
        import_chain=chain,
        bag=bag,
        source_map=sm,
    )
    assert res is not None, bag.format_text(color=False)
    assert not bag.has_errors(), bag.format_text(color=False)
    rdl_path, top_name = res
    assert top_name == "top_ral_blk__default_map"
    rdl_text = rdl_path.read_text(encoding="utf-8")

    # Verify W503 emitted for dynamic `if` branch
    assert any(d.code == "W503_RAL_DYNAMIC_BRANCH" for d in bag.warnings)
    assert "W503" in rdl_text

    # Verify array folding vs non-uniform expansion (with __t internal type suffix)
    assert "ch_blk__t ch[4] @ 0x100 += 0x40;" in rdl_text
    assert "ch_blk__t fe_ch[2] @ 0x600 += 0x20;" in rdl_text
    assert "ch_blk__t irreg_0 @ 0x300;" in rdl_text
    assert "ch_blk__t irreg_1 @ 0x310;" in rdl_text
    assert "ch_blk__t irreg_2 @ 0x390;" in rdl_text
    assert "lut_mem__t lut @ 0x400;" in rdl_text

    # Verify all 26 UVM access mappings emitted with exact sw/onwrite/onread properties
    for acc, exp_props in UVM_ACCESS_MAP.items():
        rname = f"reg acc_{acc.lower()}_reg__t {{"
        assert rname in rdl_text
        seg = rdl_text.split(rname, 1)[1].split("};", 1)[0]
        if acc == "NOACCESS":
            assert "sw = r;" in seg and "hw = na;" in seg
        else:
            for pk, pv in exp_props.items():
                assert f"{pk} = {pv};" in seg, f"Access {acc} missing {pk}={pv}"

    # Verify Block:Map selection works for axi_map with RO tightening
    bag2 = DiagnosticBag()
    res2 = import_ral_to_rdl(
        sv,
        top_name="top_ral_blk:axi_map",
        defines=[],
        cache_dir=tmp_path / "cache2",
        loc=SourceLoc(file="soc_top.xlsx", row=7),
        import_chain=[],
        bag=bag2,
        source_map=SourceMap(),
    )
    assert res2 is not None, bag2.format_text(color=False)
    assert res2[1] == "top_ral_blk__axi_map"
    rdl2 = res2[0].read_text(encoding="utf-8")
    assert "acc_rw_reg__RO__t" in rdl2


def test_ral_broken_sv_syntax_traceback_and_map_e2e(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    bad_sv = tmp_path / "bad.sv"
    bad_sv.write_text("class broken extends uvm_reg_block;\n  int ;\nendclass\n", encoding="utf-8")
    map_bad = tmp_path / "bad_map.xlsx"
    generate_map_template(map_bad, module_name="bad_map")
    wb = load_workbook_checked(map_bad)
    ws = wb["Sheet1"]
    ws.cell(6, 1, "SUBMAP")
    ws.cell(6, 2, "u_bad_ral")
    ws.cell(6, 3, "0x0")
    ws.cell(6, 4, "4K")
    ws.cell(6, 5, "RAL")
    ws.cell(6, 6, "./bad.sv")
    save_workbook_atomic(wb, map_bad, overwrite=True)

    code, bag = run_map_doc(map_bad, tmp_path / "out_bad", targets=["rdl"])
    assert code == 1
    errs = [d for d in bag.errors if d.code == "E502_IMPORT_FAILED"]
    assert errs
    assert errs[0].loc.file == str(bad_sv.resolve())
    assert errs[0].loc.row == 2
    assert len(errs[0].import_chain) >= 1
    assert errs[0].import_chain[0].context == "u_bad_ral"

    # End-to-end valid RAL mounted in Map -> PeakRDL HTML + Summary
    good_sv = tmp_path / "good_ral.sv"
    good_sv.write_text(_build_rich_ral_sv(), encoding="utf-8")
    map_ok = tmp_path / "soc_ral_map.xlsx"
    generate_map_template(map_ok, module_name="soc_ral_map")
    wb2 = load_workbook_checked(map_ok)
    ws2 = wb2["Sheet1"]
    ws2.cell(6, 1, "SUBMAP")
    ws2.cell(6, 2, "u_pcie")
    ws2.cell(6, 3, "0x5000_0000")
    ws2.cell(6, 4, "64K")
    ws2.cell(6, 5, "AUTO")
    ws2.cell(6, 6, "./good_ral.sv")
    ws2.cell(6, 7, "top_ral_blk:default_map")
    save_workbook_atomic(wb2, map_ok, overwrite=True)

    out_ok = tmp_path / "out_ok"
    code_ok, bag_ok = run_map_doc(map_ok, out_ok, targets=["html", "summary", "rdl"])
    assert code_ok == 0, f"Unexpected exit {code_ok}:\n{bag_ok.format_text(color=False)}"
    assert (out_ok / "html" / "index.html").exists()
    assert "0x50000000" in (out_ok / "soc_ral_map_addr_map.csv").read_text(encoding="utf-8")
