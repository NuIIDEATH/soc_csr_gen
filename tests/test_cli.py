from __future__ import annotations

import json
from pathlib import Path

from click.testing import CliRunner

from csr_gen.cli import main
from csr_gen.loader import load_workbook_checked
from csr_gen.template_gen import save_workbook_atomic


def test_cli_init_lint_gen_and_exit_codes(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()

    # 1. init block & map with examples -> exit 0
    blk = tmp_path / "demo.xlsx"
    res = runner.invoke(main, ["init", str(blk), "--type", "block", "--with-examples"])
    assert res.exit_code == 0, res.output
    assert blk.exists()

    mp = tmp_path / "soc.xlsx"
    res_m = runner.invoke(main, ["init", str(mp), "--type", "map", "--with-examples"])
    assert res_m.exit_code == 0, res_m.output
    assert mp.exists()

    # 2. lint valid block -> exit 0
    res_lint = runner.invoke(main, ["lint", str(blk)])
    assert res_lint.exit_code == 0, res_lint.output
    assert "PASS" in res_lint.output

    # 3. lint missing file -> exit 3
    res_miss = runner.invoke(main, ["lint", str(tmp_path / "missing.xlsx")])
    assert res_miss.exit_code == 3

    # 4. gen valid block -> exit 0
    out_dir = tmp_path / "gen_out"
    res_gen = runner.invoke(main, ["gen", str(blk), "-o", str(out_dir), "--targets", "rdl,rtl,html"])
    assert res_gen.exit_code == 0, res_gen.output
    assert (out_dir / "rtl" / "demo.sv").exists()
    assert (out_dir / "html" / "index.html").exists()

    # 5. lint with --diag-format json ALWAYS outputs valid JSON even with 0 diagnostics (P1-3)
    res_json = runner.invoke(main, ["lint", str(blk), "--diag-format", "json"])
    assert res_json.exit_code == 0
    data = json.loads(res_json.output)
    assert data["error_count"] == 0
    assert data["warning_count"] == 0
    assert data["diagnostics"] == []

    # 6. doc on valid standalone map (MEM + RSVD) -> exit 0
    mp_ok = tmp_path / "mem_only.xlsx"
    runner.invoke(main, ["init", str(mp_ok), "--type", "map"])

    wb = load_workbook_checked(mp_ok)
    ws = wb["Sheet1"]
    ws.cell(6, 1, "MEM")
    ws.cell(6, 2, "u_sram")
    ws.cell(6, 3, "0x0")
    ws.cell(6, 4, "4K")
    save_workbook_atomic(wb, mp_ok, overwrite=True)
    doc_out = tmp_path / "doc_out"
    res_doc = runner.invoke(main, ["doc", str(mp_ok), "-o", str(doc_out), "--targets", "html,summary,rdl"])
    assert res_doc.exit_code == 0, res_doc.output
    assert (doc_out / "mem_only_addr_map.md").exists()

    # 7. lint --strict fails on warnings (exit 1), normal lint passes (exit 0)
    warn_blk = tmp_path / "warn.xlsx"
    runner.invoke(main, ["init", str(warn_blk), "--type", "block"])
    wbw = load_workbook_checked(warn_blk)
    wsw = wbw["Sheet1"]
    wsw.cell(11, 1, "SIGNAL")
    wsw.cell(11, 3, "sig_def")  # triggers W003_SIGNAL_DEFAULT_POLARITY
    wsw.cell(12, 1, "REG")
    wsw.cell(12, 2, "0x0")
    wsw.cell(12, 3, "R0")
    wsw.cell(12, 4, "f")
    wsw.cell(12, 5, "[0]")
    wsw.cell(12, 6, "RW")
    wsw.cell(12, 7, "0")
    save_workbook_atomic(wbw, warn_blk, overwrite=True)
    assert runner.invoke(main, ["lint", str(warn_blk)]).exit_code == 0
    assert runner.invoke(main, ["lint", str(warn_blk), "--strict"]).exit_code == 1

    # 8. gen with CLI overrides + custom --access-map
    custom_yaml = tmp_path / "custom.yaml"
    custom_yaml.write_text(
        "field_access:\n  RW_MY:\n    desc: custom\n    reset_policy: required\n    props: { sw: rw, hw: r }\n",
        encoding="utf-8",
    )
    res_ovr = runner.invoke(
        main,
        [
            "gen",
            str(blk),
            "-o",
            str(tmp_path / "ovr_out"),
            "--targets",
            "rdl,rtl",
            "--cpuif",
            "axi4-lite-flat",
            "--err-if-bad-addr",
            "true",
            "--err-if-bad-rw",
            "true",
            "--access-map",
            str(custom_yaml),
        ],
    )
    assert res_ovr.exit_code == 0, res_ovr.output

    # 9. gen exit code 2 on PeakRDL error with JSON traceback
    bad_blk = tmp_path / "bad_bind.xlsx"
    runner.invoke(main, ["init", str(bad_blk), "--type", "block"])
    wbb = load_workbook_checked(bad_blk)
    wsb = wbb["Sheet1"]
    wsb.cell(11, 1, "REG")
    wsb.cell(11, 2, "0x0")
    wsb.cell(11, 3, "CTRL")
    wsb.cell(11, 4, "en")
    wsb.cell(11, 5, "[0]")
    wsb.cell(11, 6, "RW")
    wsb.cell(11, 7, "0")
    wsb.cell(12, 1, "BIND")
    wsb.cell(12, 10, "CTRL.nope->hwclr = missing_s;")
    save_workbook_atomic(wbb, bad_blk, overwrite=True)
    res_e2 = runner.invoke(
        main,
        ["gen", str(bad_blk), "-o", str(tmp_path / "e2_out"), "--targets", "rdl,rtl", "--diag-format", "json"],
    )
    assert res_e2.exit_code == 2
    payload = json.loads(res_e2.output)
    assert payload["error_count"] >= 1
    assert payload["diagnostics"][0]["loc"]["row"] == 12

    # 10. doc -D passes define macro to RAL importer
    sv_d = tmp_path / "opt_ral.sv"
    sv_d.write_text(
        """
class opt_reg extends uvm_reg;
  rand uvm_reg_field x;
  function new(string name="opt_reg"); super.new(name, 32, UVM_NO_COVERAGE); endfunction
  virtual function void build();
    x = uvm_reg_field::type_id::create("x");
    x.configure(this, 1, 0, "RW", 0, 1'h0, 1, 1, 0);
  endfunction
endclass
class opt_blk extends uvm_reg_block;
  rand opt_reg r0;
  `ifdef EXTRA
  rand opt_reg r1;
  `endif
  function new(string name="opt_blk"); super.new(name); endfunction
  virtual function void build();
    default_map = create_map("default_map", 0, 4, UVM_LITTLE_ENDIAN);
    default_map.add_reg(r0, 32'h0, "RW");
    `ifdef EXTRA
    default_map.add_reg(r1, 32'h4, "RW");
    `endif
  endfunction
endclass
""",
        encoding="utf-8",
    )
    mp_d = tmp_path / "map_d.xlsx"
    runner.invoke(main, ["init", str(mp_d), "--type", "map"])
    wbd = load_workbook_checked(mp_d)
    wsd = wbd["Sheet1"]
    wsd.cell(6, 1, "SUBMAP")
    wsd.cell(6, 2, "u_opt")
    wsd.cell(6, 3, "0x0")
    wsd.cell(6, 4, "4K")
    wsd.cell(6, 5, "RAL")
    wsd.cell(6, 6, "./opt_ral.sv")
    save_workbook_atomic(wbd, mp_d, overwrite=True)
    out_d = tmp_path / "out_d"
    res_d = runner.invoke(main, ["doc", str(mp_d), "-o", str(out_d), "--targets", "rdl,summary", "-D", "EXTRA=1"])
    assert res_d.exit_code == 0, res_d.output
    ral_rdls = list((out_d / ".cache" / "ral").glob("*_opt_blk.rdl"))
    assert ral_rdls and any("r1" in p.read_text(encoding="utf-8") for p in ral_rdls)

    # 11. Invalid --targets, empty --targets, invalid --cpuif, missing file JSON -> exit code 3
    res_bad_t = runner.invoke(main, ["gen", str(blk), "-o", str(tmp_path / "bt"), "--targets", "rdl,rlt"])
    assert res_bad_t.exit_code == 3
    res_empty_t = runner.invoke(main, ["gen", str(blk), "-o", str(tmp_path / "et"), "--targets", ""])
    assert res_empty_t.exit_code == 3
    res_bad_cpu = runner.invoke(main, ["gen", str(blk), "-o", str(tmp_path / "bc"), "--targets", "rdl", "--cpuif", "bogus"])
    assert res_bad_cpu.exit_code == 3
    res_miss_j = runner.invoke(main, ["lint", str(tmp_path / "no_such.xlsx"), "--diag-format", "json"])
    assert res_miss_j.exit_code == 3
    assert json.loads(res_miss_j.output)["error_count"] == 1

    # 12. lint on E005 Block does not double-print loader error
    f_blk = tmp_path / "e005_blk.xlsx"
    runner.invoke(main, ["init", str(f_blk), "--type", "block"])
    wbf = load_workbook_checked(f_blk)
    wsf = wbf["Sheet1"]
    wsf.cell(11, 1, "REG")
    wsf.cell(11, 2, "=1+1")
    wsf.cell(11, 3, "R0")
    wsf.cell(11, 4, "f")
    wsf.cell(11, 5, "[0]")
    wsf.cell(11, 6, "RW")
    wsf.cell(11, 7, "0")
    save_workbook_atomic(wbf, f_blk, overwrite=True)
    res_e005 = runner.invoke(main, ["lint", str(f_blk), "--diag-format", "json"])
    assert res_e005.exit_code == 1
    e005_diags = [d for d in json.loads(res_e005.output)["diagnostics"] if d["code"] == "E005_UNCACHED_FORMULA"]
    assert len(e005_diags) == 1

    # 13. lint on invalid Map (missing source) returns exit code 1
    bad_mp = tmp_path / "bad_mp.xlsx"
    runner.invoke(main, ["init", str(bad_mp), "--type", "map"])
    wbm = load_workbook_checked(bad_mp)
    wsm = wbm["Sheet1"]
    wsm.cell(6, 1, "SUBMAP")
    wsm.cell(6, 2, "u_missing")
    wsm.cell(6, 3, "0x0")
    wsm.cell(6, 4, "4K")
    wsm.cell(6, 5, "AUTO")
    wsm.cell(6, 6, "./nonexistent.xlsx")
    save_workbook_atomic(wbm, bad_mp, overwrite=True)
    assert runner.invoke(main, ["lint", str(bad_mp)]).exit_code == 1

    # 14. lint <map.xlsx> -D EXTRA=1, doc --targets "" & bogus -> exit 3
    assert runner.invoke(main, ["lint", str(mp_d), "-D", "EXTRA=1"]).exit_code == 0
    assert runner.invoke(main, ["doc", str(mp_ok), "-o", str(tmp_path / "d1"), "--targets", ""]).exit_code == 3
    assert runner.invoke(main, ["doc", str(mp_ok), "-o", str(tmp_path / "d2"), "--targets", "bogus"]).exit_code == 3

    # 15. lint on Map with E404 overlap returns exit code 1
    ov_mp = tmp_path / "ov_mp.xlsx"
    runner.invoke(main, ["init", str(ov_mp), "--type", "map"])
    wbov = load_workbook_checked(ov_mp)
    wsov = wbov["Sheet1"]
    wsov.cell(6, 1, "RSVD")
    wsov.cell(6, 2, "r0")
    wsov.cell(6, 3, "0x0")
    wsov.cell(6, 4, "0x20")
    wsov.cell(7, 1, "RSVD")
    wsov.cell(7, 2, "r1")
    wsov.cell(7, 3, "0x10")
    wsov.cell(7, 4, "0x20")
    save_workbook_atomic(wbov, ov_mp, overwrite=True)
    assert runner.invoke(main, ["lint", str(ov_mp)]).exit_code == 1
