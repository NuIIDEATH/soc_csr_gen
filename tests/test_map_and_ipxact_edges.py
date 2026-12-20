from __future__ import annotations

from pathlib import Path

from csr_gen.diagnostics import DiagnosticBag
from csr_gen.loader import load_sheet, load_workbook_checked
from csr_gen.map_parser import parse_map_sheet
from csr_gen.map_runner import run_map_doc
from csr_gen.template_gen import generate_map_template, save_workbook_atomic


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


def test_map_masked_cols_bad_window_and_uneven_stride(tmp_path: Path):
    mp = _make_map(
        tmp_path / "edges.xlsx",
        "edges_map",
        [
            ["RSVD", "u_rsvd", "0x0", "4K", "AUTO", "./ignored.rdl", "ignored_top", ""],
            ["MEM", "u_mem", "", "0", "", "", "", "bad size"],
            ["SUBMAP", "u_arr[3]", "", "0x100", "RDL", "./a.rdl", "", "uneven stride"],
            ["RSVD", "u_miss_sz", "", "", "", "", "", "missing size"],
        ],
    )
    bag = DiagnosticBag()
    sheet = load_sheet(mp, bag)
    assert sheet is not None
    parse_map_sheet(sheet, bag)
    w002 = [d for d in bag.warnings if d.code == "W002_IGNORED_MASKED_CELL"]
    assert len(w002) == 3  # E/F/G on RSVD
    e402 = [d for d in bag.errors if d.code == "E402_BAD_WINDOW_SIZE"]
    assert len(e402) == 2
    assert any(d.code == "E406_UNEVEN_ARRAY_STRIDE" for d in bag.errors)


def test_map_autochain_baseaddr_raw_rdl_and_extra_targets(tmp_path: Path):
    raw_rdl = tmp_path / "custom_ip.rdl"
    raw_rdl.write_text(
        """
addrmap helper_map {
    reg { field { sw=rw; hw=na; } v[7:0] = 0; } H @ 0x0;
};
addrmap custom_top {
    reg { field { sw=rw; hw=na; } en[0:0] = 0; } CTRL @ 0x0;
};
""",
        encoding="utf-8",
    )
    # Omitted BaseAddr chains: 0x0 -> 0x1000 -> 0x3000
    mp = _make_map(
        tmp_path / "chain.xlsx",
        "chain_soc",
        [
            ["SUBMAP", "u_custom_auto", "", "4K", "AUTO", "./custom_ip.rdl", "", ""],
            ["SUBMAP", "u_helper", "", "8K", "RDL", "./custom_ip.rdl", "helper_map", ""],
            ["MEM", "u_sram", "", "16K", "", "", "", ""],
        ],
    )
    out = tmp_path / "chain_out"
    code, bag = run_map_doc(mp, out, targets=["html", "summary", "rdl", "cheader", "uvm", "ipxact"])
    assert code == 0, bag.format_text(color=False)
    csv_text = (out / "chain_soc_addr_map.csv").read_text(encoding="utf-8")
    assert "0x00000000" in csv_text
    assert "0x00001000" in csv_text
    assert "0x00003000" in csv_text
    assert (out / "cheader" / "chain_soc.h").exists()
    assert (out / "uvm" / "chain_soc_ral.sv").exists()
    assert (out / "ipxact" / "chain_soc.xml").exists()


def test_ipxact_multiple_memory_maps_requires_top_name(tmp_path: Path):
    xml_path = tmp_path / "dual_mm.xml"
    xml_path.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<ipxact:component xmlns:ipxact="http://www.accellera.org/XMLSchema/IPXACT/1685-2014">
  <ipxact:vendor>acme</ipxact:vendor>
  <ipxact:library>ip</ipxact:library>
  <ipxact:name>dual_comp</ipxact:name>
  <ipxact:version>1.0</ipxact:version>
  <ipxact:memoryMaps>
    <ipxact:memoryMap>
      <ipxact:name>map_ctrl</ipxact:name>
      <ipxact:addressBlock>
        <ipxact:name>ab0</ipxact:name>
        <ipxact:baseAddress>0x0</ipxact:baseAddress>
        <ipxact:range>0x100</ipxact:range>
        <ipxact:width>32</ipxact:width>
        <ipxact:register>
          <ipxact:name>CTRL</ipxact:name>
          <ipxact:addressOffset>0x0</ipxact:addressOffset>
          <ipxact:size>32</ipxact:size>
          <ipxact:field><ipxact:name>en</ipxact:name><ipxact:bitOffset>0</ipxact:bitOffset><ipxact:bitWidth>1</ipxact:bitWidth></ipxact:field>
        </ipxact:register>
      </ipxact:addressBlock>
    </ipxact:memoryMap>
    <ipxact:memoryMap>
      <ipxact:name>map_data</ipxact:name>
      <ipxact:addressBlock>
        <ipxact:name>ab1</ipxact:name>
        <ipxact:baseAddress>0x0</ipxact:baseAddress>
        <ipxact:range>0x100</ipxact:range>
        <ipxact:width>32</ipxact:width>
        <ipxact:register>
          <ipxact:name>DATA</ipxact:name>
          <ipxact:addressOffset>0x0</ipxact:addressOffset>
          <ipxact:size>32</ipxact:size>
          <ipxact:field><ipxact:name>d</ipxact:name><ipxact:bitOffset>0</ipxact:bitOffset><ipxact:bitWidth>8</ipxact:bitWidth></ipxact:field>
        </ipxact:register>
      </ipxact:addressBlock>
    </ipxact:memoryMap>
  </ipxact:memoryMaps>
</ipxact:component>
""",
        encoding="utf-8",
    )

    # Without TopName -> E502 listing both candidates
    m1 = _make_map(tmp_path / "m1.xlsx", "m1", [["SUBMAP", "u_d", "0x0", "4K", "IPXACT", "./dual_mm.xml", "", ""]])
    c1, b1 = run_map_doc(m1, tmp_path / "o1", targets=["rdl"])
    assert c1 == 1
    e502 = [d for d in b1.errors if d.code == "E502_IMPORT_FAILED"]
    assert e502 and "map_ctrl" in e502[0].message and "map_data" in e502[0].message

    # With TopName="map_data" -> succeeds
    m2 = _make_map(tmp_path / "m2.xlsx", "m2", [["SUBMAP", "u_d", "0x0", "4K", "IPXACT", "./dual_mm.xml", "map_data", ""]])
    c2, b2 = run_map_doc(m2, tmp_path / "o2", targets=["rdl", "summary"])
    assert c2 == 0, b2.format_text(color=False)


def test_batch_c_array_submap_shared_submap_hyphen_ipxact_dup_module_and_include(tmp_path: Path):
    from csr_gen.runner import run_block_gen
    from csr_gen.template_gen import generate_block_template

    # 1. Kind=INCLUDE real file compilation
    (tmp_path / "inc_defs.rdl").write_text("// included file\n", encoding="utf-8")
    inc_blk = tmp_path / "inc_blk.xlsx"
    generate_block_template(inc_blk, module_name="inc_blk")
    wb = load_workbook_checked(inc_blk)
    ws = wb["Sheet1"]
    ws.cell(11, 1, "INCLUDE")
    ws.cell(11, 3, "inc_defs.rdl")
    ws.cell(12, 1, "REG")
    ws.cell(12, 2, "0x0")
    ws.cell(12, 3, "CTRL")
    ws.cell(12, 4, "en")
    ws.cell(12, 5, "[0]")
    ws.cell(12, 6, "RW")
    ws.cell(12, 7, "0")
    save_workbook_atomic(wb, inc_blk, overwrite=True)
    code_inc, bag_inc, _ = run_block_gen(inc_blk, tmp_path / "inc_out", targets=["rdl", "rtl"])
    assert code_inc == 0, bag_inc.format_text(color=False)
    assert (tmp_path / "inc_out" / "rtl" / "inc_blk_hwif.rpt").exists()

    # 2. Array SUBMAP pointing to child Map + shared submap mounted twice + hyphenated IP-XACT + RSVD full export
    child_map = _make_map(
        tmp_path / "sub_m.xlsx",
        "sub_m",
        [["SUBMAP", "u_blk", "0x0", "4K", "AUTO", "./inc_blk.xlsx", "", "Inner | block"]],
    )
    hyphen_xml = tmp_path / "pcie-gen4.xml"
    hyphen_xml.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<ipxact:component xmlns:ipxact="http://www.accellera.org/XMLSchema/IPXACT/1685-2014">
  <ipxact:vendor>acme</ipxact:vendor>
  <ipxact:library>ip</ipxact:library>
  <ipxact:name>pcie-gen4</ipxact:name>
  <ipxact:version>1.0</ipxact:version>
  <ipxact:memoryMaps>
    <ipxact:memoryMap>
      <ipxact:name>default_map</ipxact:name>
      <ipxact:addressBlock>
        <ipxact:name>ab0</ipxact:name>
        <ipxact:baseAddress>0x0</ipxact:baseAddress>
        <ipxact:range>0x100</ipxact:range>
        <ipxact:width>32</ipxact:width>
        <ipxact:register>
          <ipxact:name>ID</ipxact:name>
          <ipxact:addressOffset>0x0</ipxact:addressOffset>
          <ipxact:size>32</ipxact:size>
          <ipxact:field><ipxact:name>v</ipxact:name><ipxact:bitOffset>0</ipxact:bitOffset><ipxact:bitWidth>8</ipxact:bitWidth></ipxact:field>
        </ipxact:register>
      </ipxact:addressBlock>
    </ipxact:memoryMap>
  </ipxact:memoryMaps>
</ipxact:component>
""",
        encoding="utf-8",
    )
    top_map = _make_map(
        tmp_path / "top_c.xlsx",
        "top_c",
        [
            ["SUBMAP", "u_arr[2]+=0x10000", "0x0", "0x20000", "AUTO", f"./{child_map.name}", "", "Subsys array"],
            ["SUBMAP", "u_shared", "0x20000", "0x10000", "AUTO", f"./{child_map.name}", "", "Shared subsys"],
            ["SUBMAP", "u_pcie", "0x30000", "4K", "IPXACT", "./pcie-gen4.xml", "", "PCIe IP"],
            ["RSVD", "u_rsvd", "0x40000", "4K", "", "", "", "Reserved window"],
        ],
    )
    out_c = tmp_path / "out_c"
    c_ok, b_ok = run_map_doc(top_map, out_c, targets=["html", "summary", "rdl", "cheader", "uvm", "ipxact"])
    assert c_ok == 0, b_ok.format_text(color=False)
    csv_text = (out_c / "top_c_addr_map.csv").read_text(encoding="utf-8")
    assert "u_arr[0].u_blk" in csv_text
    assert "u_arr[1].u_blk" in csv_text
    assert "u_shared.u_blk" in csv_text
    md_text = (out_c / "top_c_addr_map.md").read_text(encoding="utf-8")
    assert "Inner \\| block" in md_text
    top_rdl = (out_c / "rdl" / "top_c.rdl").read_text(encoding="utf-8")
    assert 'u_pcie->desc = "PCIe IP";' in top_rdl

    # 3. Duplicate @module across two different source files -> E003_DUPLICATE_NAME
    d1 = tmp_path / "dir1"
    d2 = tmp_path / "dir2"
    d1.mkdir()
    d2.mkdir()
    for d in (d1, d2):
        p = d / "dup.xlsx"
        generate_block_template(p, module_name="same_mod")
        wb2 = load_workbook_checked(p)
        ws2 = wb2["Sheet1"]
        ws2.cell(11, 1, "REG")
        ws2.cell(11, 2, "0x0")
        ws2.cell(11, 3, "R0")
        ws2.cell(11, 4, "f")
        ws2.cell(11, 5, "[0]")
        ws2.cell(11, 6, "RW")
        ws2.cell(11, 7, "0")
        save_workbook_atomic(wb2, p, overwrite=True)
    dup_map = _make_map(
        tmp_path / "dup_map.xlsx",
        "dup_map",
        [
            ["SUBMAP", "u1", "0x0", "4K", "AUTO", "./dir1/dup.xlsx", "", ""],
            ["SUBMAP", "u2", "0x1000", "4K", "AUTO", "./dir2/dup.xlsx", "", ""],
        ],
    )
    c_dup, b_dup = run_map_doc(dup_map, tmp_path / "out_dup", targets=["rdl"])
    assert c_dup == 1
    assert any(d.code == "E003_DUPLICATE_NAME" for d in b_dup.errors)

