"""Regression tests for Round 6 final release patches."""

from __future__ import annotations

import json
from pathlib import Path

from click.testing import CliRunner

from csr_gen.cli import main
from csr_gen.diagnostics import DiagnosticBag, SourceLoc, SourceMap
from csr_gen.importers.ral_importer import _fast_eval_simple_arith, import_ral_to_rdl
from csr_gen.loader import load_workbook_checked
from csr_gen.map_runner import run_map_lint
from csr_gen.rdl_to_excel import convert_rdl_to_excel
from csr_gen.template_gen import generate_block_template, generate_map_template, save_workbook_atomic


def test_r6_1_map_shadowing_covers_mem_and_rsvd(tmp_path: Path):
    blk = tmp_path / "uart.xlsx"
    generate_block_template(blk, module_name="uart", overwrite=True)
    wb = load_workbook_checked(blk)
    ws = wb["Sheet1"]
    for c, v in enumerate(["REG", "0x0", "CTRL", "en", "[0]", "RW", "0"], start=1):
        ws.cell(11, c, v)
    save_workbook_atomic(wb, blk, overwrite=True)

    mp = tmp_path / "top_mem_shadow.xlsx"
    generate_map_template(mp, module_name="top_mem_shadow", overwrite=True)
    wm = load_workbook_checked(mp)
    wsm = wm["Sheet1"]
    for c, v in enumerate(["MEM", "uart", "0x0", "4K"], start=1):
        wsm.cell(6, c, v)
    for c, v in enumerate(["SUBMAP", "u_uart", "0x1000", "4K", "XLSX", "./uart.xlsx"], start=1):
        wsm.cell(7, c, v)
    save_workbook_atomic(wm, mp, overwrite=True)

    code, bag = run_map_lint(mp)
    assert code == 1, bag.format_text(color=False)
    assert any(d.code == "E003_DUPLICATE_NAME" for d in bag.errors)


def test_r6_2_ral_importer_indexed_create_map_and_set_default_map(tmp_path: Path):
    sv = tmp_path / "arr_maps.sv"
    sv.write_text(
        """
package mp;
  class r0_c extends uvm_reg;
    rand uvm_reg_field f;
    function new(string name = "r0_c");
      super.new(name, 32, UVM_NO_COVERAGE);
    endfunction
    virtual function void build();
      f = uvm_reg_field::type_id::create("f");
      f.configure(this, 1, 0, "RW", 0, 1'h0, 1, 1, 1);
    endfunction
  endclass

  class top_c extends uvm_reg_block;
    uvm_reg_map maps[2];
    r0_c R0;
    function new(string name = "top_c");
      super.new(name, UVM_NO_COVERAGE);
    endfunction
    virtual function void build();
      R0 = new("R0");
      R0.build();
      for (int i = 0; i < 2; i++) begin
        maps[i] = create_map($sformatf("map_%0d", i), 'h0, 4, UVM_LITTLE_ENDIAN);
        maps[i].add_reg(R0, 'h0, "RW");
      end
      set_default_map(maps[1]);
    endfunction
  endclass
endpackage
""",
        encoding="utf-8",
    )
    bag = DiagnosticBag()
    res = import_ral_to_rdl(
        sv,
        top_name="mp::top_c",
        defines=[],
        cache_dir=tmp_path / "cache",
        loc=SourceLoc(file=str(sv), row=1),
        import_chain=[],
        bag=bag,
        source_map=SourceMap(),
    )
    assert res is not None, bag.format_text(color=False)
    assert not bag.has_errors(), bag.format_text(color=False)


def test_r6_3_from_rdl_array_regfile_local_shadow_trigger(tmp_path: Path):
    rdl = tmp_path / "rf_shadow.rdl"
    rdl.write_text(
        """
addrmap rf_shadow {
    regfile ch_rf {
        signal { activehigh; async; } trig;
        reg {
            buffer_writes;
            wbuffer_trigger = trig;
            field { sw=rw; hw=r; } val[7:0] = 0;
        } CFG @ 0x0;
    } CH[2] @ 0x0 += 0x10;
};
""",
        encoding="utf-8",
    )
    out_xlsx = tmp_path / "rf_shadow.xlsx"
    code, bag, _ = convert_rdl_to_excel(rdl, out_xlsx, top_name="rf_shadow", sheet_type="block", overwrite=True)
    assert code == 0, bag.format_text(color=False)
    runner = CliRunner()
    res = runner.invoke(main, ["lint", str(out_xlsx)])
    assert res.exit_code == 0, res.output


def test_r6_p2_fast_eval_intermediate_and_ref_json_mem_access():
    # Intermediate 1<<31 then >>1 must return None to preserve SV 32-bit signed/width behavior
    assert _fast_eval_simple_arith("(1 << 31) >> 1") is None
    assert _fast_eval_simple_arith("(1 << 20) >> 4") == (1 << 16)

    runner = CliRunner()
    res = runner.invoke(main, ["ref", "--diag-format", "json"])
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert data["mem_access"]["RW"]["sw"] == "rw"
