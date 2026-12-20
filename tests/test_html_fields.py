"""Check field descriptions inside individual register pages, not the search index."""

import json
import re
from pathlib import Path

import pytest

from csr_gen.loader import load_workbook_checked
from csr_gen.map_runner import run_map_doc
from csr_gen.runner import run_block_gen

INPUTS = Path(__file__).resolve().parents[1] / "examples/inputs"


@pytest.mark.parametrize("scope", ["block", "soc"])
def test_multi_field_descriptions_and_links(tmp_path, scope):
    block = INPUTS / "vision.xlsx"
    if scope == "block":
        code, bag, _ = run_block_gen(block, tmp_path, targets=["html"], strict=True)
    else:
        code, bag = run_map_doc(INPUTS / "soc.xlsx", tmp_path, targets=["html"], strict=True, defines=["TIMER_BASE=64"])
    assert code == 0, bag.format_text()

    document = (tmp_path / "html/index.html").read_text(encoding="utf-8")
    assets, _ = json.JSONDecoder().raw_decode(document.split("const csrAssets = ", 1)[1])
    pages = [text for path, text in assets.items() if path.startswith("content/") and path.endswith(".html")]
    sheet = load_workbook_checked(block).active
    # CTRL has a separate register description. AWB_GAIN starts with a field.
    # Every interrupt component must retain the two event descriptions.
    groups = {
        "CTRL": range(14, 18),
        "AWB_GAIN": range(19, 21),
        **{f"IRQ_TOP_{suffix}": range(26, 28) for suffix in ("RAW", "EN", "STAT", "FORCE")},
    }
    for register, rows in groups.items():
        (page,) = [p for p in pages if f'<h1 id="_Content.name">{register}</h1>' in p]
        expected = {sheet[f"D{r}"].value: sheet[f"K{r}"].value for r in rows}
        descriptions = re.findall(r'<div id="_Content\.(\w+)\.desc">\s*<p>(.*?)</p>', page, re.S)
        assert len(descriptions) == len(expected)
        assert dict(descriptions) == expected, register
        for r in rows:
            name, bits = sheet[f"D{r}"].value, sheet[f"E{r}"].value
            row = page.split(f'<tr id="{name}">', 1)[1].split("</tr>", 1)[0]
            assert f"<td>{bits}</td>" in row
            assert f'<a href="#{name}.desc">{name}</a>' in row
            assert page.count(f'<h3 id="{name}.desc">') == 1
        if register == "CTRL":
            assert f'<div id="_Content.desc">\n<p>{sheet["K13"].value}</p>' in page
            assert 'id="_Content.rsvd.desc"' not in page
            assert "enum CTRL_mode_e" in page.split('id="_Content.mode.desc">')[1].split("</div>")[0]


@pytest.mark.parametrize(("decl", "stride"), [("CH[8]", 8), ("CH[8]+=0x20", 32), ("CH[2][4]", 8)])
def test_regfile_html_stride_and_children(tmp_path, decl, stride):
    from csr_gen.template_gen import generate_block_template, save_workbook_atomic

    sheet = generate_block_template(tmp_path / "bank.xlsx")
    book = load_workbook_checked(sheet)
    for r, values in enumerate(
        [
            ["REGFILE", "0x100", decl],
            ["REG", "", "CFG", "mode", "[1:0]", "RW", "0"],
            ["REG", "", "LIMIT", "limit_val", "[7:0]", "RW", "4"],
            ["END_REGFILE"],
        ],
        11,
    ):
        for c, value in enumerate(values, 1):
            if value:
                book.active.cell(r, c, value)
    save_workbook_atomic(book, sheet, overwrite=True)
    code, bag, _ = run_block_gen(sheet, tmp_path, targets=["rdl", "html", "rtl"], strict=True)
    assert code == 0, bag.format_text()
    document = (tmp_path / "html/index.html").read_text(encoding="utf-8")
    assets, _ = json.JSONDecoder().raw_decode(document.split("const csrAssets = ", 1)[1])
    nodes = json.loads(assets["data/ral-data-0.json"])
    group = nodes[1]
    assert int(group["stride"], 16) == stride
    assert group["dims"] == ([2, 4] if "][" in decl else [8])
    assert [int(nodes[i]["offset"], 16) for i in group["children"]] == [0, 4]
    assert group["regfile"] is True


def test_register_view_has_offline_bit_layout_and_field_help(tmp_path):
    code, bag, _ = run_block_gen(INPUTS / "vision.xlsx", tmp_path, targets=["html"], strict=True)
    assert code == 0, bag.format_text()
    document = (tmp_path / "html/index.html").read_text(encoding="utf-8")
    for token in ("csr-bitmap", "csr-access", "csr-span", "csr-diff-status", "csr-detail-link", "just-changed", "is-modified"):
        assert token in document
    assets, _ = json.JSONDecoder().raw_decode(document.split("const csrAssets = ", 1)[1])
    nodes = json.loads(assets["data/ral-data-0.json"])
    ctrl = next(n for n in nodes if n["name"] == "CTRL")
    assert ctrl["summary"] == "Global control"
    assert ctrl["kind"] == "Register"
    assert ctrl["regwidth"] == 32
    assert all("hasReset" in f for f in ctrl["fields"])
    assert next(n for n in nodes if n["name"] == "GAMMA_LUT")["kind"] == "Memory"
