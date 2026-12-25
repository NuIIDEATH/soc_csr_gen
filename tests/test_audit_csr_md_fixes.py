"""Targeted regression tests for csr.md audit fixes (P1-1..P1-8 & key P2 items)."""

from __future__ import annotations

from pathlib import Path

from click.testing import CliRunner

from csr_gen.cli import main
from csr_gen.diagnostics import DiagnosticBag, SourceLoc, SourceMap
from csr_gen.importers.ral_importer import _fast_eval_simple_arith, import_ral_to_rdl
from csr_gen.loader import load_workbook_checked
from csr_gen.map_runner import run_map_lint
from csr_gen.rdl_to_excel import convert_rdl_to_excel
from csr_gen.runner import run_block_gen
from csr_gen.syntax import parse_rdl_props_ops, parse_regname
from csr_gen.template_gen import generate_block_template, generate_map_template, save_workbook_atomic


def _write_block(tmp_path: Path, name: str, rows: list[list[str]], *, parity: bool = False) -> Path:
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


def _write_map(tmp_path: Path, name: str, rows: list[list[str]]) -> Path:
    xlsx = tmp_path / f"{name}.xlsx"
    generate_map_template(xlsx, module_name=name, overwrite=True)
    wb = load_workbook_checked(xlsx)
    ws = wb["Sheet1"]
    for r_off, row in enumerate(rows):
        for c_idx, val in enumerate(row, start=1):
            if val != "":
                ws.cell(6 + r_off, c_idx, val)
    save_workbook_atomic(wb, xlsx, overwrite=True)
    return xlsx


def test_p1_1_block_lint_runs_peakrdl_compile_and_elaborate(tmp_path: Path):
    xlsx = _write_block(
        tmp_path,
        "bad_prop",
        [
            ["PROP", "", "", "", "", "", "", "", "", "no_such_prop = 123;", ""],
            ["REG", "0x0", "R0", "f", "[0]", "RW", "0", "", "", "", ""],
        ],
    )
    runner = CliRunner()
    res = runner.invoke(main, ["lint", str(xlsx)])
    assert res.exit_code == 2, res.output


def test_p1_2_child_map_entry_error_returns_exit_1_not_2(tmp_path: Path):
    sub = _write_map(
        tmp_path,
        "sub_m",
        [
            ["SUBMAP", "u_missing", "0x0", "4K", "XLSX", "./does_not_exist.xlsx", "", ""],
        ],
    )
    top = _write_map(
        tmp_path,
        "top_m",
        [
            ["SUBMAP", "u_sub", "0x0", "4K", "XLSX", f"./{sub.name}", "", ""],
        ],
    )
    code, bag = run_map_lint(top)
    assert code == 1, bag.format_text(color=False)
    assert any(d.code == "E405_SOURCE_NOT_FOUND" for d in bag.errors)


def test_p1_3_map_submap_inst_name_shadowing_type_name(tmp_path: Path):
    _write_block(
        tmp_path,
        "uart",
        [["REG", "0x0", "CTRL", "en", "[0]", "RW", "0", "", "", "", ""]],
    )
    top = _write_map(
        tmp_path,
        "shadow_top",
        [
            ["SUBMAP", "uart", "0x0", "4K", "XLSX", "./uart.xlsx", "", ""],
            ["SUBMAP", "uart_b", "0x1000", "4K", "XLSX", "./uart.xlsx", "", ""],
        ],
    )
    code, bag = run_map_lint(top)
    assert code == 1, bag.format_text(color=False)
    assert any(d.code == "E003_DUPLICATE_NAME" for d in bag.errors)


def test_p1_4_from_rdl_map_array_stride_window_roundtrip(tmp_path: Path):
    child_rdl = tmp_path / "child_ip.rdl"
    child_rdl.write_text(
        "addrmap child_ip { reg { field { sw=rw; hw=r; } f[0:0] = 0; } R0 @ 0x0; };\n",
        encoding="utf-8",
    )
    rdl = tmp_path / "soc_arr.rdl"
    rdl.write_text(
        """
`include "child_ip.rdl"
addrmap soc_arr {
    child_ip u_ip[4] @ 0x0 += 0x1000;
};
""",
        encoding="utf-8",
    )
    out_xlsx = tmp_path / "soc_arr.xlsx"
    code, bag, _ = convert_rdl_to_excel(
        rdl, out_xlsx, top_name="soc_arr", sheet_type="map", include_dirs=[tmp_path], overwrite=True
    )
    assert code == 0, bag.format_text(color=False)
    wb = load_workbook_checked(out_xlsx)
    assert wb["Sheet1"]["D6"].value == "0x4000"
    l_code, l_bag = run_map_lint(out_xlsx)
    assert l_code == 0, l_bag.format_text(color=False)


def test_p1_5_p1_6_p1_7_from_rdl_block_roundtrip_edge_cases(tmp_path: Path):
    rdl = tmp_path / "edge_blk.rdl"
    rdl.write_text(
        """
addrmap edge_blk {
    signal { activelow; async; cpuif_reset; } cpu_rst_n;
    signal { activelow; async; field_reset; } fld_rst_n;
    reg {
        desc = "= 0: disable, = 1: enable";
        field { sw=rw; hw=r; swmod; } load[0:0] = 0;
    } CTRL @ 0x0;
    reg {
        buffer_writes;
        field { sw=rw; hw=r; } data[7:0] = 0;
    } DATA @ 0x4;
    DATA->wbuffer_trigger = CTRL.load->swmod;
    regfile rf {
        signal { activehigh; async; } local_rst;
        reg {
            field { sw=rw; hw=r; resetsignal=local_rst; } val[3:0] = 0;
        } SUB @ 0x0;
    } rf @ 0x10;
};
""",
        encoding="utf-8",
    )
    out_xlsx = tmp_path / "edge_blk.xlsx"
    code, bag, _ = convert_rdl_to_excel(rdl, out_xlsx, top_name="edge_blk", sheet_type="block", overwrite=True)
    assert code == 0, bag.format_text(color=False)

    # Verify '=' description was written as plain string, not uncached formula
    wb = load_workbook_checked(out_xlsx)
    ws = wb["Sheet1"]
    assert ws["B4"].value == "NONE"  # split cpuif_reset/field_reset preserved as SIGNAL rows
    descs = [ws.cell(r, 11).value for r in range(11, 25)]
    assert "= 0: disable, = 1: enable" in descs

    # Verify lint succeeds cleanly with no E005/E301/E302 errors
    runner = CliRunner()
    res = runner.invoke(main, ["lint", str(out_xlsx)])
    assert res.exit_code == 0, res.output


def test_p1_8_ral_importer_type_parameter_no_crash(tmp_path: Path):
    sv = tmp_path / "param_blk.sv"
    sv.write_text(
        """
package p;
  class base_reg #(type T = uvm_reg, int W = 32) extends uvm_reg;
    rand uvm_reg_field f;
    function new(string name = "base_reg");
      super.new(name, W, UVM_NO_COVERAGE);
    endfunction
    virtual function void build();
      f = uvm_reg_field::type_id::create("f");
      f.configure(this, 1, 0, "RW", 0, 1'h0, 1, 1, 1);
    endfunction
  endclass

  class my_blk extends uvm_reg_block;
    base_reg #(uvm_reg, 32) R0;
    function new(string name = "my_blk");
      super.new(name, UVM_NO_COVERAGE);
    endfunction
    virtual function void build();
      default_map = create_map("default_map", 'h0, 4, UVM_LITTLE_ENDIAN);
      R0 = new("R0");
      R0.build();
      default_map.add_reg(R0, 'h0, "RW");
    endfunction
  endclass
endpackage
""",
        encoding="utf-8",
    )
    bag = DiagnosticBag()
    res = import_ral_to_rdl(
        sv,
        top_name="p::my_blk",
        defines=[],
        cache_dir=tmp_path / "cache",
        loc=SourceLoc(file=str(sv), row=1),
        import_chain=[],
        bag=bag,
        source_map=SourceMap(),
    )
    assert res is not None, bag.format_text(color=False)
    assert not bag.has_errors(), bag.format_text(color=False)


def test_p2_syntax_parity_and_fast_eval_edges(tmp_path: Path):
    # P2-7: decimal stride in parse_regname and reject !key=val
    name, dims, stride = parse_regname("CH[2]+=1.5K")
    assert (name, dims, stride) == ("CH", [2], 1536)
    try:
        parse_rdl_props_ops("!reset=0")
        raise AssertionError("Expected ValueError for !reset=0")
    except ValueError:
        pass

    # P2-12: 1 << 31 falls back to None to match SV signedness
    assert _fast_eval_simple_arith("1 << 31") is None
    assert _fast_eval_simple_arith("1 << 30") == (1 << 30)

    # P2-1/P2-2: @parity=true auto-sets paritycheck=false on pure wire RO fields
    xlsx = _write_block(
        tmp_path,
        "par_wire",
        [["REG", "0x0", "STAT", "live", "[0]", "RO", "", "", "", "", ""]],
        parity=True,
    )
    code, bag, _ = run_block_gen(xlsx, tmp_path / "out_pw", targets=["rdl"])
    assert code == 0, bag.format_text(color=False)
    rdl_text = (tmp_path / "out_pw" / "rdl" / "par_wire.rdl").read_text(encoding="utf-8")
    assert "paritycheck = false;" in rdl_text


def test_p1_5_resetsignal_oob_index_reports_e302_not_e301(tmp_path: Path):
    xlsx = _write_block(
        tmp_path,
        "rst_oob",
        [
            ["REGFILE", "0x0", "RF[2]", "", "", "", "", "", "", "", ""],
            ["SIGNAL", "", "srst", "", "", "", "", "", "", "activehigh; async", ""],
            ["REG", "0x0", "R0", "a", "[0]", "RW", "0", "", "", "", ""],
            ["END_REGFILE", "", "", "", "", "", "", "", "", "", ""],
            ["REG", "0x20", "TOP_R", "b", "[0]", "RW", "0", "", "", "resetsignal=RF[5].srst", ""],
        ],
    )
    code, bag, _ = run_block_gen(xlsx, tmp_path / "out_oob", targets=["rdl"])
    assert code == 1
    assert any(d.code == "E302_BAD_RESET_SIGNAL" for d in bag.errors)
    assert not any(d.code == "E301_BAD_SHADOW_TRIGGER" for d in bag.errors)
