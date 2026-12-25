"""Tests for semantic ABI diff (`csr_gen diff`) and Git textconv (`csr_gen textconv`)."""

from __future__ import annotations

import json
from pathlib import Path

from click.testing import CliRunner

from csr_gen.cli import main
from csr_gen.loader import load_workbook_checked
from csr_gen.template_gen import generate_block_template, generate_map_template, save_workbook_atomic


def _write_block(path: Path, name: str, rows: list[list[str]]) -> Path:
    generate_block_template(path, module_name=name, overwrite=True)
    wb = load_workbook_checked(path)
    ws = wb["Sheet1"]
    for off, rvals in enumerate(rows):
        for c, v in enumerate(rvals, start=1):
            if v != "":
                ws.cell(11 + off, c, v)
    save_workbook_atomic(wb, path, overwrite=True)
    return path


def _write_map(path: Path, name: str, rows: list[list[str]]) -> Path:
    generate_map_template(path, module_name=name, overwrite=True)
    wb = load_workbook_checked(path)
    ws = wb["Sheet1"]
    for off, rvals in enumerate(rows):
        for c, v in enumerate(rvals, start=1):
            if v != "":
                ws.cell(6 + off, c, v)
    save_workbook_atomic(wb, path, overwrite=True)
    return path


def test_diff_safe_changes_pass_fail_on_breaking(tmp_path: Path):
    old_rdl = tmp_path / "old.rdl"
    old_rdl.write_text(
        """
addrmap blk {
    default regwidth = 32;
    default accesswidth = 32;
    signal { activelow; async; } arst_n;
    default resetsignal = arst_n;
    enum mode_e { IDLE = 0; };
    reg {
        desc = "Old desc";
        field { sw=rw; hw=r; encode=mode_e; } mode[1:0] = 0;
    } CTRL @ 0x0;
};
""",
        encoding="utf-8",
    )
    new_xlsx = _write_block(
        tmp_path / "new.xlsx",
        "blk",
        [
            ["REG", "0x0", "CTRL", "", "", "", "", "", "", "", "New desc"],
            ["", "", "", "mode", "[1:0]", "RW", "0", "", "0:IDLE; 1:RUN", "", ""],
            ["", "", "", "extra", "[2]", "RW", "0", "", "", "", "Added safe field"],
            ["REG", "0x4", "STATUS", "ok", "[0]", "RO", "", "", "", "", "Added reg"],
        ],
    )
    runner = CliRunner()
    res = runner.invoke(main, ["diff", str(old_rdl), str(new_xlsx), "--format", "json", "--fail-on-breaking"])
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert data["breaking_count"] == 0
    assert data["safe_count"] >= 3
    cats = {it["category"] for it in data["items"]}
    assert {"doc_desc_changed", "enum_added", "field_added", "node_added"} <= cats


def test_diff_breaking_changes_and_formats(tmp_path: Path):
    old_xlsx = _write_block(
        tmp_path / "v1.xlsx",
        "ip",
        [
            ["REG", "0x0", "CTRL", "en", "[0]", "RW", "0", "", "0:OFF; 1:ON", "", ""],
            ["REG", "0x4", "OLD_REG", "v", "[7:0]", "RW", "0", "", "", "", ""],
        ],
    )
    new_xlsx = _write_block(
        tmp_path / "v2.xlsx",
        "ip",
        [
            ["REG", "0x0", "CTRL", "en", "[2:1]", "RO", "", "", "0:OFF; 2:ON", "", ""],
        ],
    )
    runner = CliRunner()

    # Without --fail-on-breaking -> exit 0
    res_ok = runner.invoke(main, ["diff", str(old_xlsx), str(new_xlsx), "--format", "text"])
    assert res_ok.exit_code == 0
    assert "BREAKING" in res_ok.output

    # With --fail-on-breaking -> exit 1
    res_fail = runner.invoke(main, ["diff", str(old_xlsx), str(new_xlsx), "--format", "json", "--fail-on-breaking"])
    assert res_fail.exit_code == 1
    data = json.loads(res_fail.output)
    cats = {it["category"] for it in data["items"] if it["severity"] == "BREAKING"}
    assert {"node_removed", "field_bits_changed", "field_access_changed", "field_reset_changed", "enum_value_changed"} <= cats

    # Markdown output
    res_md = runner.invoke(main, ["diff", str(old_xlsx), str(new_xlsx), "--format", "md"])
    assert res_md.exit_code == 0
    assert "| Severity |" in res_md.output


def test_diff_map_and_textconv(tmp_path: Path):
    _write_block(tmp_path / "sub.xlsx", "sub", [["REG", "0x0", "R0", "f", "[0]", "RW", "0", "", "", "", ""]])
    m1 = _write_map(tmp_path / "m1.xlsx", "soc", [["SUBMAP", "u_sub", "0x0", "4K", "XLSX", "./sub.xlsx", "", ""]])
    m2 = _write_map(tmp_path / "m2.xlsx", "soc", [["SUBMAP", "u_sub", "0x1000", "4K", "XLSX", "./sub.xlsx", "", ""]])

    runner = CliRunner()
    res = runner.invoke(main, ["diff", str(m1), str(m2), "--fail-on-breaking"])
    assert res.exit_code == 1
    assert "offset_changed" in res.output

    # textconv on Block and Map workbooks is deterministic
    t1 = runner.invoke(main, ["textconv", str(m1)])
    t2 = runner.invoke(main, ["textconv", str(m1)])
    assert t1.exit_code == 0
    assert t1.output == t2.output
    assert "@type | map" in t1.output
    assert "SUBMAP | u_sub" in t1.output

    tb = runner.invoke(main, ["textconv", str(tmp_path / "sub.xlsx")])
    assert tb.exit_code == 0
    assert "@type | block" in tb.output
    assert "REG | 0x0 | R0" in tb.output

    # Missing file -> exit 3
    tm = runner.invoke(main, ["textconv", str(tmp_path / "missing.xlsx")])
    assert tm.exit_code == 3


def test_diff_audit_p1_rules_and_textconv_fallback(tmp_path: Path):
    import openpyxl

    # P1-1: Inner-dimension expansion is BREAKING; P1-2: MemNode sw change is BREAKING
    rdl_a = tmp_path / "a.rdl"
    rdl_b = tmp_path / "b.rdl"
    rdl_a.write_text(
        """
addrmap top {
    default regwidth = 32;
    reg { field { sw=rw; hw=r; } f[0:0] = 0; } MAT[2][2] @ 0x0 += 0x4;
    external mem { mementries = 16; memwidth = 32; sw = rw; } SRAM @ 0x100;
    signal { activehigh; async; } dyn_sig;
    reg {
        desc = "Line1
Line2 | pipe";
        field { sw=rw; hw=r; } x[0:0];
    } DYN @ 0x200;
    DYN.x->reset = dyn_sig;
};
""",
        encoding="utf-8",
    )
    rdl_b.write_text(
        """
addrmap top {
    default regwidth = 32;
    reg { field { sw=rw; hw=r; } f[0:0] = 0; } MAT[2][4] @ 0x0 += 0x4;
    external mem { mementries = 16; memwidth = 32; sw = r; } SRAM @ 0x100;
    signal { activehigh; async; } dyn_sig;
    reg {
        desc = "Updated
Line2 | pipe";
        field { sw=rw; hw=r; } x[0:0];
    } DYN @ 0x200;
    DYN.x->reset = dyn_sig;
};
""",
        encoding="utf-8",
    )
    runner = CliRunner()

    # P1-3: Dynamic reset self-diff produces 0 changes
    self_res = runner.invoke(main, ["diff", str(rdl_a), str(rdl_a), "--format", "json", "--fail-on-breaking"])
    assert self_res.exit_code == 0, self_res.output
    assert json.loads(self_res.output)["breaking_count"] == 0

    # P1-1 & P1-2: Inner dim expansion and MemNode sw change are BREAKING
    ab_res = runner.invoke(main, ["diff", str(rdl_a), str(rdl_b), "--format", "json", "--fail-on-breaking"])
    assert ab_res.exit_code == 1
    ab_data = json.loads(ab_res.output)
    breaking_cats = {it["category"] for it in ab_data["items"] if it["severity"] == "BREAKING"}
    assert "array_dims_changed" in breaking_cats
    assert "mem_access_changed" in breaking_cats

    # P1-4: Markdown escapes newlines and pipes
    md_res = runner.invoke(main, ["diff", str(rdl_a), str(rdl_b), "--format", "md"])
    assert md_res.exit_code == 0
    for line in md_res.output.splitlines():
        if line.startswith("| `"):
            assert line.endswith("|")

    # P1-6: textconv handles non-CSR workbook & multiline cells cleanly
    raw_xlsx = tmp_path / "notes.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.cell(1, 1, "Note")
    ws.cell(1, 2, "Line1\nLine2")
    wb.save(raw_xlsx)
    tc_res = runner.invoke(main, ["textconv", str(raw_xlsx)])
    assert tc_res.exit_code == 0
    assert "Note | Line1\\nLine2" in tc_res.output


def test_diff_and_textconv_deep_audit_regressions(tmp_path: Path):
    import openpyxl

    runner = CliRunner()

    # P0 #1: Implicit built-in defaults in .rdl vs explicit defaults in .xlsx -> 0 BREAKING diffs
    implicit_rdl = tmp_path / "implicit.rdl"
    implicit_rdl.write_text(
        """
addrmap blk {
    signal { activelow; async; } arst_n;
    default resetsignal = arst_n;
    reg {
        field {} en[0:0] = 0;
    } CTRL @ 0x0;
};
""",
        encoding="utf-8",
    )
    explicit_xlsx = _write_block(
        tmp_path / "explicit.xlsx",
        "blk",
        [["REG", "0x0", "CTRL", "en", "[0]", "RW", "0", "", "", "", ""]],
    )
    r_imp = runner.invoke(main, ["diff", str(implicit_rdl), str(explicit_xlsx), "--format", "json", "--fail-on-breaking"])
    assert r_imp.exit_code == 0, r_imp.output
    assert json.loads(r_imp.output)["breaking_count"] == 0

    # And missing default resetsignal vs arst_n IS detected as BREAKING (field_resetsignal_changed)
    no_rst_rdl = tmp_path / "no_rst.rdl"
    no_rst_rdl.write_text("addrmap blk { reg { field {} en[0:0] = 0; } CTRL @ 0x0; };\n", encoding="utf-8")
    r_nrst = runner.invoke(main, ["diff", str(no_rst_rdl), str(explicit_xlsx), "--format", "json", "--fail-on-breaking"])
    assert r_nrst.exit_code == 1
    assert any(it["category"] == "field_resetsignal_changed" for it in json.loads(r_nrst.output)["items"])

    # P1 #2 & #3: Concrete array index wiring change ([0] -> [1]) AND virtual reg inside mem diffed
    rdl_v1 = tmp_path / "mem_v1.rdl"
    rdl_v2 = tmp_path / "mem_v2.rdl"
    rdl_v1.write_text(
        """
addrmap top {
    regfile {
        reg { field { sw=rw; hw=r; } trig[0:0] = 0; } T @ 0x0;
    } CH[2] @ 0x0 += 0x10;
    reg {
        buffer_writes;
        field { sw=rw; hw=r; } d[7:0] = 0;
    } SHAD @ 0x40;
    SHAD->wbuffer_trigger = CH[0].T;
    external mem {
        mementries = 16;
        memwidth = 32;
        reg { field { sw=rw; hw=r; } v[7:0]; } DESC @ 0x0;
    } SRAM @ 0x100;
};
""",
        encoding="utf-8",
    )
    rdl_v2.write_text(
        """
addrmap top {
    regfile {
        reg { field { sw=rw; hw=r; } trig[0:0] = 0; } T @ 0x0;
    } CH[2] @ 0x0 += 0x10;
    reg {
        buffer_writes;
        field { sw=rw; hw=r; } d[7:0] = 0;
    } SHAD @ 0x40;
    SHAD->wbuffer_trigger = CH[1].T;
    external mem {
        mementries = 16;
        memwidth = 32;
        reg { field { sw=rw; hw=r; } v[15:0]; } DESC @ 0x0;
    } SRAM @ 0x100;
};
""",
        encoding="utf-8",
    )
    r_v12 = runner.invoke(main, ["diff", str(rdl_v1), str(rdl_v2), "--format", "json", "--fail-on-breaking"])
    assert r_v12.exit_code == 1, r_v12.output
    cats_v12 = {it["category"] for it in json.loads(r_v12.output)["items"] if it["severity"] == "BREAKING"}
    assert "reg_wbuffer_trigger_changed" in cats_v12
    assert "field_bits_changed" in cats_v12

    # P1 #4: Multi-addrmap .rdl fails without --top-old/--top-new and succeeds with them
    multi_rdl = tmp_path / "multi.rdl"
    multi_rdl.write_text(
        """
addrmap ip_a { reg { field { sw=rw; } a[0:0] = 0; } RA @ 0x0; };
addrmap ip_b { reg { field { sw=rw; } b[0:0] = 0; } RB @ 0x0; };
""",
        encoding="utf-8",
    )
    r_no_top = runner.invoke(main, ["diff", str(multi_rdl), str(multi_rdl)])
    assert r_no_top.exit_code == 2
    r_with_top = runner.invoke(main, ["diff", str(multi_rdl), str(multi_rdl), "--top-old", "ip_a", "--top-new", "ip_a"])
    assert r_with_top.exit_code == 0, r_with_top.output

    # P1 #7 & #8: textconv preserves comment rows, trailing annotation cols, uncached formulas, skips hidden col Z
    wb_tc = load_workbook_checked(explicit_xlsx)
    ws_tc = wb_tc["Sheet1"]
    ws_tc.cell(12, 1, "# section comment")
    ws_tc.cell(11, 12, "Owner: Alice")
    ws_tc.cell(13, 1, "REG")
    ws_tc.cell(13, 2, "=0x4")
    ws_tc.cell(13, 3, "F_REG")
    ws_tc.cell(13, 4, "v")
    ws_tc.cell(13, 5, "[0]")
    ws_tc.cell(13, 6, "RW")
    save_workbook_atomic(wb_tc, explicit_xlsx, overwrite=True)
    tc_out = runner.invoke(main, ["textconv", str(explicit_xlsx)])
    assert tc_out.exit_code == 0, tc_out.output
    assert "# section comment" in tc_out.output
    assert "Owner: Alice" in tc_out.output
    assert "=0x4" in tc_out.output
    # Ensure hidden helper column Z is NOT dumped across 1,500 empty template rows
    assert len(tc_out.output.splitlines()) < 30

    # Missing sheet flag exits with error
    tc_bad_sh = runner.invoke(main, ["textconv", str(explicit_xlsx), "--sheet", "NO_SUCH_SHEET"])
    assert tc_bad_sh.exit_code == 3

    # Missing diff file exits with 3
    r_miss = runner.invoke(main, ["diff", str(tmp_path / "nope.rdl"), str(explicit_xlsx)])
    assert r_miss.exit_code == 3

    # Multi-sheet non-CSR workbook dumps all visible sheets
    multi_wb = tmp_path / "multi_notes.xlsx"
    wb2 = openpyxl.Workbook()
    s1 = wb2.active
    s1.title = "First"
    s1.cell(1, 1, "Alpha")
    s2 = wb2.create_sheet("Second")
    s2.cell(1, 1, "Beta")
    wb2.save(multi_wb)
    tc_multi = runner.invoke(main, ["textconv", str(multi_wb)])
    assert tc_multi.exit_code == 0
    assert "Alpha" in tc_multi.output and "Beta" in tc_multi.output


def test_final_patch_backend_regressions(tmp_path: Path):
    import openpyxl
    from openpyxl.worksheet.dimensions import ColumnDimension

    runner = CliRunner()

    # P2-4: textconv skips grouped hidden column ranges (min=12, max=26, hidden=True)
    hid_wb_path = tmp_path / "hidden_range.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.cell(1, 1, "VisibleCol")
    ws.cell(1, 13, "SecretColM")
    ws.cell(1, 26, "SecretColZ")
    ws.column_dimensions["L"] = ColumnDimension(ws, min=12, max=26, hidden=True)
    wb.save(hid_wb_path)
    tc_hid = runner.invoke(main, ["textconv", str(hid_wb_path)])
    assert tc_hid.exit_code == 0, tc_hid.output
    assert "VisibleCol" in tc_hid.output
    assert "SecretColM" not in tc_hid.output
    assert "SecretColZ" not in tc_hid.output

    # P2-5: differ catches Regfile external change & field sticky property change as BREAKING
    rf_v1 = tmp_path / "rf_v1.rdl"
    rf_v2 = tmp_path / "rf_v2.rdl"
    rf_v1.write_text(
        """
addrmap top {
    regfile {
        reg { field { sw=rw; hw=w; sticky; } st[3:0] = 0; } R0 @ 0x0;
    } RF @ 0x0;
};
""",
        encoding="utf-8",
    )
    rf_v2.write_text(
        """
addrmap top {
    external regfile {
        reg { field { sw=rw; hw=w; } st[3:0] = 0; } R0 @ 0x0;
    } RF @ 0x0;
};
""",
        encoding="utf-8",
    )
    r_rf = runner.invoke(main, ["diff", str(rf_v1), str(rf_v2), "--format", "json", "--fail-on-breaking"])
    assert r_rf.exit_code == 1, r_rf.output
    rf_cats = {it["category"] for it in json.loads(r_rf.output)["items"] if it["severity"] == "BREAKING"}
    assert "regfile_external_changed" in rf_cats
    assert "field_sticky_changed" in rf_cats

    # P2-6: INTR continuation row suffix count mismatch points to continuation row (row 12), not first row (row 11)
    intr_xlsx = _write_block(
        tmp_path / "intr_suf.xlsx",
        "intr_blk",
        [
            ["INTR(raw,en,st)", "0x0", "IRQ", "", "", "", "", "", "", "", ""],
            ["", "", "", "", "", "", "", "", "", "suffix=RAW,EN", ""],
            ["", "", "", "ev0", "[0]", "W1C", "0", "", "", "", ""],
        ],
    )
    r_intr = runner.invoke(main, ["lint", str(intr_xlsx), "--diag-format", "json"])
    assert r_intr.exit_code == 1, r_intr.output
    diags = json.loads(r_intr.output)["diagnostics"]
    suf_errs = [d for d in diags if d["code"] == "E104_INTR_INVALID" and "suffix" in d["message"]]
    assert len(suf_errs) == 1
    assert suf_errs[0]["loc"]["row"] == 12
