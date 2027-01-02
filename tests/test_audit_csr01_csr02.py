"""Regression tests for csr_gen_audit.md findings CSR-01 (endianness) and CSR-02 (swwe/swwel)."""

from __future__ import annotations

import json
from pathlib import Path

from click.testing import CliRunner
from systemrdl import RDLCompiler

from csr_gen.cli import main


def _elaborate_top(rdl_path: Path, *, top_name: str | None = None, incl_dirs: list[Path] | None = None):
    rdlc = RDLCompiler()
    search = [str(rdl_path.parent)] + [str(d) for d in (incl_dirs or [])]
    rdlc.compile_file(str(rdl_path), incl_search_paths=search)
    return rdlc.elaborate(top_def_name=top_name).top


def _subword_field_map(top, reg_path: str) -> dict[int, list[str]]:
    """Independently compute subword byte-offset -> field names according to SystemRDL endianness."""
    reg = top.find_by_path(reg_path)
    assert reg is not None
    rw = reg.get_property("regwidth")
    aw = reg.get_property("accesswidth")
    n_words = rw // aw
    word_bytes = aw // 8
    is_big = bool(top.get_property("bigendian"))
    base = reg.absolute_address
    mapping: dict[int, list[str]] = {}
    for w_idx in range(n_words):
        addr = base + w_idx * word_bytes
        bit_word = (n_words - 1 - w_idx) if is_big else w_idx
        lo_bit = bit_word * aw
        hi_bit = lo_bit + aw - 1
        fields = [
            f.inst_name
            for f in reg.fields()
            if not (f.high < lo_bit or f.low > hi_bit)
        ]
        mapping[addr] = fields
    return mapping


def test_csr01_block_bigendian_and_littleendian_roundtrip_independent_check(tmp_path: Path):
    runner = CliRunner()
    base_rdl = """
addrmap demo {
    __ENDIAN__
    reg { field { sw=rw; hw=r; reset=0; } flag[0:0]; } cfg @ 0x0;
    reg {
        regwidth = 64;
        accesswidth = 32;
        field { sw=rw; hw=r; reset=0; } lo[31:0];
        field { sw=rw; hw=r; reset=0; } hi[63:32];
    } data @ 0x8;
};
"""
    for endian_kw in ("bigendian", "littleendian"):
        src_rdl = tmp_path / f"{endian_kw}.rdl"
        src_rdl.write_text(base_rdl.replace("__ENDIAN__", f"{endian_kw};"), encoding="utf-8")
        out_xlsx = tmp_path / f"{endian_kw}.xlsx"
        out_dir = tmp_path / f"out_{endian_kw}"

        r_conv = runner.invoke(main, ["from-rdl", str(src_rdl), "-o", str(out_xlsx)])
        assert r_conv.exit_code == 0, r_conv.output

        r_lint = runner.invoke(main, ["lint", str(out_xlsx), "--strict"])
        assert r_lint.exit_code == 0, r_lint.output

        r_gen = runner.invoke(main, ["gen", str(out_xlsx), "-o", str(out_dir), "--targets", "rdl"])
        assert r_gen.exit_code == 0, r_gen.output

        rt_rdl = out_dir / "rdl" / "demo.rdl"
        src_top = _elaborate_top(src_rdl)
        rt_top = _elaborate_top(rt_rdl)

        # Independent SystemRDL property + subword address mapping verification
        assert rt_top.get_property("bigendian") is (endian_kw == "bigendian")
        assert rt_top.get_property("littleendian") is (endian_kw == "littleendian")
        assert _subword_field_map(rt_top, "data") == _subword_field_map(src_top, "data")
        if endian_kw == "bigendian":
            assert _subword_field_map(rt_top, "data") == {0x8: ["hi"], 0xC: ["lo"]}
        else:
            assert _subword_field_map(rt_top, "data") == {0x8: ["lo"], 0xC: ["hi"]}

        # Project diff confirms 0 semantic changes
        r_diff = runner.invoke(main, ["diff", str(src_rdl), str(rt_rdl), "--fail-on-breaking"])
        assert r_diff.exit_code == 0, r_diff.output


def test_csr01_map_endianness_roundtrip_and_lossy_override_rejection(tmp_path: Path):
    runner = CliRunner()
    sub_rdl = tmp_path / "sub.rdl"
    sub_rdl.write_text(
        """
addrmap sub {
    reg { field { sw=rw; hw=r; reset=0; } v[7:0]; } r0 @ 0x0;
};
""",
        encoding="utf-8",
    )

    # 1. Lossless top-level bigendian Map round-trip
    map_rdl = tmp_path / "top_big.rdl"
    map_rdl.write_text(
        """
`include "sub.rdl"
addrmap top_big {
    bigendian;
    sub u_sub @ 0x0;
};
""",
        encoding="utf-8",
    )
    map_xlsx = tmp_path / "top_big.xlsx"
    r_conv = runner.invoke(main, ["from-rdl", str(map_rdl), "--top", "top_big", "-o", str(map_xlsx)])
    assert r_conv.exit_code == 0, r_conv.output

    out_dir = tmp_path / "map_out"
    r_doc = runner.invoke(main, ["doc", str(map_xlsx), "-o", str(out_dir), "--targets", "rdl"])
    assert r_doc.exit_code == 0, r_doc.output

    rdlc = RDLCompiler()
    rdlc.compile_file(str(out_dir / "rdl" / "sub.rdl"))
    rdlc.compile_file(str(out_dir / "rdl" / "top_big.rdl"))
    rt_top = rdlc.elaborate(top_def_name="top_big").top
    assert rt_top.get_property("bigendian") is True
    assert rt_top.get_property("littleendian") is False

    # 2. Lossy instance-level endianness override on child submap is rejected loudly with property path
    lossy_rdl = tmp_path / "top_lossy.rdl"
    lossy_rdl.write_text(
        """
`include "sub.rdl"
addrmap top_lossy {
    sub u_override @ 0x0;
    u_override->bigendian = true;
};
""",
        encoding="utf-8",
    )
    lossy_xlsx = tmp_path / "top_lossy.xlsx"
    r_lossy = runner.invoke(main, ["from-rdl", str(lossy_rdl), "--top", "top_lossy", "-o", str(lossy_xlsx)])
    assert r_lossy.exit_code == 1
    assert "top_lossy.u_override->bigendian" in r_lossy.output
    assert not lossy_xlsx.exists()


def test_csr01_diff_top_and_nested_addrmap_endianness(tmp_path: Path):
    runner = CliRunner()

    plain = tmp_path / "plain.rdl"
    big = tmp_path / "big.rdl"
    little = tmp_path / "little.rdl"
    for p, end_stmt in ((plain, ""), (big, "bigendian;"), (little, "littleendian;")):
        p.write_text(
            f"""
addrmap child {{
    reg {{ field {{ sw=rw; hw=r; reset=0; }} v[0:0]; }} r0 @ 0x0;
}};
addrmap top {{
    {end_stmt}
    child u_c @ 0x0;
}};
""",
            encoding="utf-8",
        )

    # Top explicit bigendian -> unspecified flags both top and inherited child effective endianness
    r_bp = runner.invoke(main, ["diff", str(big), str(plain), "--top-old", "top", "--top-new", "top", "--format", "json", "--fail-on-breaking"])
    assert r_bp.exit_code == 1, r_bp.output
    bp_items = json.loads(r_bp.output)["items"]
    assert any(it["category"] == "addrmap_endianness_changed" and it["path"] == "top" for it in bp_items)
    assert any(it["category"] == "addrmap_endianness_changed" and it["path"] == "u_c" for it in bp_items)

    # Top bigendian -> littleendian
    r_bl = runner.invoke(main, ["diff", str(big), str(little), "--top-old", "top", "--top-new", "top", "--format", "json", "--fail-on-breaking"])
    assert r_bl.exit_code == 1, r_bl.output

    # Nested child explicit override: child explicit littleendian vs child inheriting parent bigendian
    nested_override = tmp_path / "nested_override.rdl"
    nested_override.write_text(
        """
addrmap child {
    littleendian;
    reg { field { sw=rw; hw=r; reset=0; } v[0:0]; } r0 @ 0x0;
};
addrmap top {
    bigendian;
    child u_c @ 0x0;
};
""",
        encoding="utf-8",
    )
    r_ov = runner.invoke(main, ["diff", str(nested_override), str(big), "--top-old", "top", "--top-new", "top", "--format", "json", "--fail-on-breaking"])
    assert r_ov.exit_code == 1, r_ov.output
    ov_items = json.loads(r_ov.output)["items"]
    assert any(
        it["category"] == "addrmap_endianness_changed"
        and it["path"] == "u_c"
        and it["old_val"] == "littleendian"
        and it["new_val"] == "bigendian"
        for it in ov_items
    )

    # Nested child explicit bigendian vs inherited bigendian (explicit constraint removed)
    nested_explicit_big = tmp_path / "nested_exp_big.rdl"
    nested_explicit_big.write_text(
        """
addrmap child {
    bigendian;
    reg { field { sw=rw; hw=r; reset=0; } v[0:0]; } r0 @ 0x0;
};
addrmap top {
    bigendian;
    child u_c @ 0x0;
};
""",
        encoding="utf-8",
    )
    r_exp = runner.invoke(main, ["diff", str(nested_explicit_big), str(big), "--top-old", "top", "--top-new", "top", "--format", "json", "--fail-on-breaking"])
    assert r_exp.exit_code == 1, r_exp.output
    exp_items = json.loads(r_exp.output)["items"]
    assert any(
        it["category"] == "addrmap_explicit_endianness_changed"
        and it["path"] == "u_c"
        and it["old_val"] == "bigendian"
        and it["new_val"] == "inherited"
        for it in exp_items
    )


def test_csr02_diff_swwe_and_swwel_all_four_categories(tmp_path: Path):
    runner = CliRunner()

    def _write(name: str, extra_body: str, *, top_name: str = "demo") -> Path:
        p = tmp_path / f"{name}.rdl"
        p.write_text(
            f"""
addrmap {top_name} {{
    signal {{ activehigh; }} sig_a;
    signal {{ activehigh; }} sig_b;
    regfile {{
        reg {{ field {{ sw=rw; hw=r; reset=0; }} lk[0:0]; }} L @ 0x0;
    }} CH[2] @ 0x20 += 0x10;
    reg {{ field {{ sw=rw; hw=r; reset=0; }} flag[0:0]; }} cfg @ 0x0;
    {extra_body}
}};
""",
            encoding="utf-8",
        )
        return p

    ungated = _write("ungated", "")
    pos_bool = _write("pos_bool", "cfg.flag->swwe = true;")
    neg_bool = _write("neg_bool", "cfg.flag->swwel = true;")
    pos_sig_a = _write("pos_sig_a", "cfg.flag->swwe = sig_a;")
    pos_sig_a_renamed_top = _write("pos_sig_a_v2", "cfg.flag->swwe = sig_a;", top_name="demo_v2")
    pos_sig_b = _write("pos_sig_b", "cfg.flag->swwe = sig_b;")
    neg_sig_a = _write("neg_sig_a", "cfg.flag->swwel = sig_a;")
    pos_ch0 = _write("pos_ch0", "cfg.flag->swwe = CH[0].L.lk;")
    pos_ch1 = _write("pos_ch1", "cfg.flag->swwe = CH[1].L.lk;")
    pos_ch0_anded = _write("pos_ch0_anded", "cfg.flag->swwe = CH[0].L.lk->anded;")

    # Verify independent SystemRDL elaboration first
    assert _elaborate_top(ungated).find_by_path("cfg.flag").get_property("swwe") is False
    assert _elaborate_top(pos_bool).find_by_path("cfg.flag").get_property("swwe") is True
    assert _elaborate_top(neg_bool).find_by_path("cfg.flag").get_property("swwel") is True

    # All write-enable transitions MUST fail with exit code 1 and category == field_swwe_changed
    breaking_pairs = [
        (ungated, pos_bool),       # 无门控 -> 正使能
        (ungated, neg_bool),       # 无门控 -> 负使能
        (pos_bool, neg_bool),      # 正使能 -> 负使能
        (pos_sig_a, neg_sig_a),    # 正使能引用 -> 负使能引用
        (pos_bool, pos_sig_a),     # 布尔使能 -> 信号引用
        (pos_sig_a, pos_sig_b),    # 信号引用换绑
        (pos_ch0, pos_ch1),        # 数组索引换绑 [0] -> [1]
        (pos_ch0, pos_ch0_anded),  # 属性引用变化
    ]
    for old_f, new_f in breaking_pairs:
        res = runner.invoke(main, ["diff", str(old_f), str(new_f), "--format", "json", "--fail-on-breaking"])
        assert res.exit_code == 1, f"Expected BREAKING for {old_f.name} -> {new_f.name}: {res.output}"
        data = json.loads(res.output)
        assert any(
            it["severity"] == "BREAKING"
            and it["category"] == "field_swwe_changed"
            and it["path"] == "cfg"
            and it["field"] == "flag"
            for it in data["items"]
        ), data

    # Identical binding across different top addrmap names normalizes cleanly (exit 0, 0 breaking)
    res_same = runner.invoke(main, ["diff", str(pos_sig_a), str(pos_sig_a_renamed_top), "--format", "json", "--fail-on-breaking"])
    assert res_same.exit_code == 0, res_same.output
    assert json.loads(res_same.output)["breaking_count"] == 0
