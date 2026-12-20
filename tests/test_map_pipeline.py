from __future__ import annotations

from pathlib import Path

from csr_gen.loader import load_workbook_checked
from csr_gen.map_runner import run_map_doc
from csr_gen.template_gen import generate_block_template, generate_map_template, save_workbook_atomic


def _write_ipxact_xml(path: Path, map_name: str, reg_name: str, ns: str = "ipxact") -> Path:
    if ns == "ipxact":
        uri = "http://www.accellera.org/XMLSchema/IPXACT/1685-2014"
        tag = "ipxact"
    else:
        uri = "http://www.spiritconsortium.org/XMLSchema/SPIRIT/1685-2009"
        tag = "spirit"
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<{tag}:component xmlns:{tag}="{uri}">
  <{tag}:vendor>acme</{tag}:vendor>
  <{tag}:library>ip</{tag}:library>
  <{tag}:name>{reg_name}_comp</{tag}:name>
  <{tag}:version>1.0</{tag}:version>
  <{tag}:memoryMaps>
    <{tag}:memoryMap>
      <{tag}:name>{map_name}</{tag}:name>
      <{tag}:addressBlock>
        <{tag}:name>ab0</{tag}:name>
        <{tag}:baseAddress>0x0</{tag}:baseAddress>
        <{tag}:range>0x100</{tag}:range>
        <{tag}:width>32</{tag}:width>
        <{tag}:register>
          <{tag}:name>{reg_name}</{tag}:name>
          <{tag}:addressOffset>0x0</{tag}:addressOffset>
          <{tag}:size>32</{tag}:size>
          <{tag}:field>
            <{tag}:name>val</{tag}:name>
            <{tag}:bitOffset>0</{tag}:bitOffset>
            <{tag}:bitWidth>8</{tag}:bitWidth>
            <{tag}:access>read-write</{tag}:access>
          </{tag}:field>
        </{tag}:register>
      </{tag}:addressBlock>
    </{tag}:memoryMap>
  </{tag}:memoryMaps>
</{tag}:component>
"""
    path.write_text(xml, encoding="utf-8")
    return path


def _make_simple_block(path: Path, module_name: str, extra_reg: bool = False) -> Path:
    generate_block_template(path, module_name=module_name)
    wb = load_workbook_checked(path)
    ws = wb["Sheet1"]
    ws.cell(11, 1, "REG")
    ws.cell(11, 2, "0x0")
    ws.cell(11, 3, "CTRL")
    ws.cell(11, 4, "en")
    ws.cell(11, 5, "[0]")
    ws.cell(11, 6, "RW")
    ws.cell(11, 7, "0")
    if extra_reg:
        ws.cell(12, 1, "REG")
        ws.cell(12, 2, "0x100")
        ws.cell(12, 3, "BIG_REG")
        ws.cell(12, 4, "d")
        ws.cell(12, 5, "[31:0]")
        ws.cell(12, 6, "RW")
        ws.cell(12, 7, "0")
    save_workbook_atomic(wb, path, overwrite=True)
    return path


def _make_map(path: Path, module_name: str, rows: list[list[str]]) -> Path:
    generate_map_template(path, module_name=module_name)
    wb = load_workbook_checked(path)
    ws = wb["Sheet1"]
    for i, vals in enumerate(rows):
        r = 6 + i
        for c, v in enumerate(vals, start=1):
            if v != "":
                ws.cell(r, c, v)
    save_workbook_atomic(wb, path, overwrite=True)
    return path


def test_recursive_map_with_colliding_ipxact(tmp_path: Path):
    isp_dir = tmp_path / "isp"
    isp_dir.mkdir()
    _make_simple_block(isp_dir / "isp_awb.xlsx", "isp_awb")
    _make_simple_block(isp_dir / "isp_gamma.xlsx", "isp_gamma")
    _make_simple_block(tmp_path / "uart.xlsx", "uart")
    _write_ipxact_xml(tmp_path / "ip_a.xml", "default_map", "REG_A", ns="ipxact")
    _write_ipxact_xml(tmp_path / "ip_b.xml", "default_map", "REG_B", ns="spirit")

    _make_map(
        isp_dir / "isp_subsys.xlsx",
        "isp_subsys",
        [
            ["SUBMAP", "u_awb", "0x0", "4K", "AUTO", "./isp_awb.xlsx", "", "AWB"],
            ["SUBMAP", "u_gamma", "0x1000", "4K", "AUTO", "./isp_gamma.xlsx", "", "Gamma"],
        ],
    )
    soc_map = _make_map(
        tmp_path / "soc_top.xlsx",
        "soc_top",
        [
            ["SUBMAP", "u_isp_subsys", "0x4000_0000", "64K", "AUTO", "./isp/isp_subsys.xlsx", "", "ISP"],
            ["SUBMAP", "u_uart[4]+=0x1000", "0x4001_0000", "16K", "AUTO", "./uart.xlsx", "", "UARTs"],
            ["SUBMAP", "u_ip_a", "0x4002_0000", "4K", "IPXACT", "./ip_a.xml", "", "IP-A"],
            ["SUBMAP", "u_ip_b", "0x4003_0000", "4K", "IPXACT", "./ip_b.xml", "", "IP-B"],
            ["RSVD", "u_hole", "0x4004_0000", "64K", "", "", "", "Reserved hole"],
            ["MEM", "u_sram", "0x4005_0000", "64K", "", "", "", "Shared SRAM"],
        ],
    )

    out_dir = tmp_path / "doc_out"
    code, bag = run_map_doc(soc_map, out_dir, targets=["html", "summary", "rdl"])
    assert code == 0, f"Unexpected exit {code}:\n{bag.format_text(color=False)}"
    page = out_dir / "html/index.html"
    assert list(page.parent.iterdir()) == [page]
    assert "csrReadAsset" in page.read_text(encoding="utf-8")
    md = (out_dir / "soc_top_addr_map.md").read_text(encoding="utf-8")
    csv_text = (out_dir / "soc_top_addr_map.csv").read_text(encoding="utf-8")
    assert "u_isp_subsys.u_awb" in md
    assert "u_ip_a" in md and "u_ip_b" in md
    assert "0x40000000" in csv_text
    assert "0x40030000" in csv_text


def test_map_cycle_overflow_overlap_and_import_chain(tmp_path: Path):
    # 1. Cycle detection (E401)
    map_a = _make_map(
        tmp_path / "a.xlsx",
        "map_a",
        [["SUBMAP", "u_b", "0x0", "4K", "AUTO", "./b.xlsx", "", ""]],
    )
    _make_map(
        tmp_path / "b.xlsx",
        "map_b",
        [["SUBMAP", "u_a", "0x0", "4K", "AUTO", "./a.xlsx", "", ""]],
    )
    code, bag = run_map_doc(map_a, tmp_path / "o1", targets=["rdl"])
    assert code == 1
    assert any(d.code == "E401_CYCLIC_MAP" for d in bag.errors)

    # 2. Window overflow (E403) + Overlap (E404)
    _make_simple_block(tmp_path / "big.xlsx", "big_blk", extra_reg=True)
    ov_map = _make_map(
        tmp_path / "ov.xlsx",
        "ov_map",
        [
            ["SUBMAP", "u_big", "0x0", "0x10", "AUTO", "./big.xlsx", "", ""],
            ["RSVD", "u_dup", "0x8", "0x20", "", "", "", ""],
        ],
    )
    code, bag = run_map_doc(ov_map, tmp_path / "o2", targets=["rdl"])
    assert code == 1
    codes = {d.code for d in bag.errors}
    assert "E403_WINDOW_OVERFLOW" in codes
    assert "E404_MAP_OVERLAP" in codes

    # 3. Missing source (E405)
    miss_map = _make_map(
        tmp_path / "miss.xlsx",
        "miss_map",
        [["SUBMAP", "u_none", "0x0", "4K", "AUTO", "./nope.xlsx", "", ""]],
    )
    code, bag = run_map_doc(miss_map, tmp_path / "o3", targets=["rdl"])
    assert code == 1
    assert any(d.code == "E405_SOURCE_NOT_FOUND" for d in bag.errors)

    # 4. Child Block error carries import_chain
    bad_blk = tmp_path / "bad_blk.xlsx"
    generate_block_template(bad_blk, module_name="bad_blk")
    wb = load_workbook_checked(bad_blk)
    ws = wb["Sheet1"]
    ws.cell(11, 1, "REG")
    ws.cell(11, 2, "0x0")
    ws.cell(11, 3, "field")  # reserved keyword -> E002
    ws.cell(11, 4, "x")
    ws.cell(11, 5, "[0]")
    ws.cell(11, 6, "RW")
    ws.cell(11, 7, "0")
    save_workbook_atomic(wb, bad_blk, overwrite=True)
    parent = _make_map(
        tmp_path / "parent.xlsx",
        "parent_map",
        [["SUBMAP", "u_bad", "0x0", "4K", "AUTO", "./bad_blk.xlsx", "", ""]],
    )
    code, bag = run_map_doc(parent, tmp_path / "o4", targets=["rdl"])
    assert code == 1
    e002 = [d for d in bag.errors if d.code == "E002_INVALID_IDENT"]
    assert e002 and len(e002[0].import_chain) >= 1
    assert e002[0].import_chain[0].context == "u_bad"


def test_audit2_map_overflow_child_overlap_non4b_and_unknown_header(tmp_path: Path):
    # 1. Declared windows do NOT overlap, but actual submap size overflows into neighbor -> exit code 1 + E403 (P0-1)
    _make_simple_block(tmp_path / "big2.xlsx", "big2_blk", extra_reg=True)
    m_ovf = _make_map(
        tmp_path / "m_ovf.xlsx",
        "m_ovf",
        [
            ["SUBMAP", "u_big", "0x0", "0x20", "AUTO", "./big2.xlsx", "", ""],
            ["RSVD", "u_next", "0x20", "0x20", "", "", "", ""],
        ],
    )
    c_ovf, b_ovf = run_map_doc(m_ovf, tmp_path / "o_ovf", targets=["rdl"])
    assert c_ovf == 1, b_ovf.format_text(color=False)
    assert any(d.code == "E403_WINDOW_OVERFLOW" for d in b_ovf.errors)

    # 2. Child Map has internal E404 overlap -> exit code 1 (NOT 2!) (P0-1)
    child_ov = _make_map(
        tmp_path / "child_ov.xlsx",
        "child_ov",
        [
            ["RSVD", "r0", "0x0", "0x20", "", "", "", ""],
            ["RSVD", "r1", "0x10", "0x20", "", "", "", ""],
        ],
    )
    parent_ov = _make_map(
        tmp_path / "parent_ov.xlsx",
        "parent_ov",
        [["SUBMAP", "u_child", "0x0", "4K", "AUTO", f"./{child_ov.name}", "", ""]],
    )
    c_ch, b_ch = run_map_doc(parent_ov, tmp_path / "o_ch", targets=["rdl"])
    assert c_ch == 1, b_ch.format_text(color=False)
    assert any(d.code == "E404_MAP_OVERLAP" for d in b_ch.errors)

    # 3. Array RSVD/MEM + non-4B WindowSize (0x6) + unknown Map header @descc (P1-2)
    m_misc = _make_map(
        tmp_path / "m_misc.xlsx",
        "m_misc",
        [
            ["RSVD", "u_r6", "0x0", "0x6", "", "", "", "6-byte rsvd"],
            ["MEM", "u_marr[2]+=0x8", "0x10", "0x10", "", "", "", "2x8B mem"],
        ],
    )
    wbm = load_workbook_checked(m_misc)
    wsm = wbm["Sheet1"]
    wsm.cell(4, 1, "@descc")
    wsm.cell(4, 2, "typo")
    save_workbook_atomic(wbm, m_misc, overwrite=True)
    c_m, b_m = run_map_doc(m_misc, tmp_path / "o_misc", targets=["rdl", "summary"])
    assert c_m == 0, b_m.format_text(color=False)
    assert any(d.code == "W001_UNKNOWN_COL" and "@descc" in d.message for d in b_m.warnings)


def test_audit3_child_map_span_overflow_array_stride_and_xlsx_topname_mismatch(tmp_path: Path):
    # 1. Child Map internally valid, but total span (0x2000) overflows parent WindowSize (0x1000) -> exit 1 + E403 (P0-1)
    _make_simple_block(tmp_path / "b1.xlsx", "b1_mod")
    child_big = _make_map(
        tmp_path / "child_big.xlsx",
        "child_big",
        [
            ["SUBMAP", "u0", "0x0", "0x1000", "AUTO", "./b1.xlsx", "", ""],
            ["SUBMAP", "u1", "0x1000", "0x1000", "AUTO", "./b1.xlsx", "", ""],
        ],
    )
    parent_small = _make_map(
        tmp_path / "parent_small.xlsx",
        "parent_small",
        [
            ["SUBMAP", "u_sub", "0x0", "0x1000", "AUTO", f"./{child_big.name}", "", ""],
            ["RSVD", "u_next", "0x1000", "0x1000", "", "", "", ""],
        ],
    )
    c1, b1 = run_map_doc(parent_small, tmp_path / "o_p1", targets=["rdl"])
    assert c1 == 1, b1.format_text(color=False)
    assert any(d.code == "E403_WINDOW_OVERFLOW" for d in b1.errors)

    # 2. SUBMAP array: (n_elems - 1)*stride + single <= WindowSize < n_elems*stride -> E403 (P1-2)
    arr_ovf = _make_map(
        tmp_path / "arr_ovf.xlsx",
        "arr_ovf",
        [["SUBMAP", "u_b[4]+=0x100", "0x0", "0x380", "AUTO", "./b1.xlsx", "", ""]],
    )
    c2, b2 = run_map_doc(arr_ovf, tmp_path / "o_p2", targets=["rdl"])
    assert c2 == 1, b2.format_text(color=False)
    assert any(d.code == "E403_WINDOW_OVERFLOW" for d in b2.errors)

    # 3. XLSX child TopName != @module -> E502_IMPORT_FAILED
    bad_top = _make_map(
        tmp_path / "bad_top.xlsx",
        "bad_top",
        [["SUBMAP", "u_b", "0x0", "4K", "AUTO", "./b1.xlsx", "wrong_mod_name", ""]],
    )
    c3, b3 = run_map_doc(bad_top, tmp_path / "o_p3", targets=["rdl"])
    assert c3 == 1
    assert any(d.code == "E502_IMPORT_FAILED" for d in b3.errors)


