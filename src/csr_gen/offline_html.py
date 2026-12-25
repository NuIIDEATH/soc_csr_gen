"""Bundle PeakRDL's generated site into a portable, file://-safe index."""

from __future__ import annotations

import base64
import html
import json
import mimetypes
import re
import tempfile
from importlib.metadata import distribution
from pathlib import Path

from peakrdl_html import HTMLExporter
from systemrdl.node import MemNode, Node, RegfileNode, RegNode, RootNode, SignalNode
from systemrdl.rdltypes import PropertyReference

# Serve the exported content from memory. Only replace PeakRDL's three loaders,
# leaving browser fetch and ordinary hyperlinks alone.
_READER = """
async function csrReadAsset(path) {
    const key = path.split("?")[0];
    if (!Object.prototype.hasOwnProperty.call(csrAssets, key)) {
        throw new Error("Missing embedded asset: " + key);
    }
    return new Response(csrAssets[key]);
}
"""


def _rel_prop_path(val: Node | PropertyReference, root_prefix: str) -> str:
    if isinstance(val, PropertyReference):
        node_path = val.node.get_path(array_suffix="[]")
        raw = f"{node_path}->{val.name}"
    else:
        raw = val.get_path(array_suffix="[]")
    if root_prefix and raw.startswith(root_prefix + "."):
        return raw[len(root_prefix) + 1 :]
    return raw


class _InstanceExporter(HTMLExporter):
    def write_page(self, this_id: int, node: Node, children: dict[int, Node]) -> None:
        entry = self.RALData[this_id]
        entry["kind"] = {RegNode: "Register", MemNode: "Memory", RegfileNode: "Register file"}.get(type(node), "Address map")
        display_name = node.get_property("name")
        if display_name and display_name != node.inst_name:
            entry["displayName"] = display_name
        desc = node.get_property("desc")
        if desc:
            for line in desc.splitlines():
                stripped = re.sub(r"^(?:[#>*-]+|\d+[.)])\s+", "", line.strip()).strip()
                if stripped:
                    entry["summary"] = stripped
                    break
        if isinstance(node, RegNode):
            rw = node.get_property("regwidth")
            entry["regwidth"] = rw
            aw = node.get_property("accesswidth")
            if aw is not None and aw != rw:
                entry["aw"] = aw
            root_prefix = ""
            top_node = node.parent
            while top_node is not None and top_node.parent is not None and not isinstance(top_node.parent, RootNode):
                top_node = top_node.parent
            if top_node is not None:
                root_prefix = top_node.get_path(array_suffix="[]")
            if node.external:
                entry["ext"] = True
            if node.get_property("buffer_writes", default=False):
                wt = node.get_property("wbuffer_trigger", default=None)
                entry["bw"] = _rel_prop_path(wt, root_prefix) if isinstance(wt, (Node, PropertyReference)) else True
                if isinstance(wt, SignalNode):
                    entry["bwSig"] = True
            if node.get_property("buffer_reads", default=False):
                rt = node.get_property("rbuffer_trigger", default=None)
                entry["br"] = _rel_prop_path(rt, root_prefix) if isinstance(rt, (Node, PropertyReference)) else True

            fields_by_name = {f.inst_name: f for f in node.fields(skip_not_present=self.skip_not_present)}
            for ral_field in entry.get("fields", []):
                f = fields_by_name.get(ral_field["name"])
                if f is None:
                    ral_field["hasReset"] = False
                    continue
                ral_field["hasReset"] = isinstance(f.get_property("reset"), int)
                sw_p = f.get_property("sw")
                if sw_p is not None and sw_p.name != "rw":
                    ral_field["sw"] = sw_p.name
                hw_p = f.get_property("hw")
                if hw_p is not None:
                    ral_field["hw"] = hw_p.name
                ow_p = f.get_property("onwrite", default=None)
                if ow_p is not None:
                    ral_field["ow"] = ow_p.name
                or_p = f.get_property("onread", default=None)
                if or_p is not None:
                    ral_field["or"] = or_p.name
                if f.get_property("singlepulse", default=False):
                    ral_field["sp"] = True
                if (
                    (hw_p is not None and hw_p.name in ("w", "rw"))
                    or f.get_property("next", default=None) is not None
                    or any(
                        bool(f.get_property(p, default=False))
                        for p in ("we", "wel", "hwset", "hwclr", "counter", "intr")
                    )
                ):
                    ral_field["hwm"] = True
                enc = f.get_property("encode", default=None)
                if enc is not None:
                    ral_field["enum"] = {str(m.value): m.name for m in enc}
        if isinstance(node, RegfileNode):
            entry["regfile"] = True
            for child_id, child in children.items():
                child_name = child.get_property("name")
                self.RALData[child_id]["displayName"] = child_name if (child_name and child_name != child.inst_name) else "-"
        super().write_page(this_id, node, children)


def _data_url(path: Path) -> str:
    mime = "font/woff2" if path.suffix == ".woff2" else mimetypes.guess_type(path.name)[0]
    payload = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime or 'application/octet-stream'};base64,{payload}"


def _css(sheet: Path) -> str:
    # Keep only the WOFF2 variant of each face, dropping legacy EOT/TTF/SVG fallbacks.
    def embed_face(match: re.Match[str]) -> str:
        face = match[0]
        font = re.search(r'url\("([^"]+\.woff2)"\)', face)
        if not font:
            raise ValueError("PeakRDL font has no WOFF2 source")
        url = _data_url(sheet.parent / font[1])
        face = re.sub(r"\bsrc\s*:[^;}]*;?", "", face)
        return face[:-1] + f'\n    src: url("{url}") format("woff2");\n}}'

    return re.sub(r"@font-face\s*\{[^}]+\}", embed_face, sheet.read_text(encoding="utf-8"))


def _math(match: re.Match[str]) -> str:
    raw_tex = html.unescape(match[2])
    try:
        from latex2mathml.converter import convert

        return convert(raw_tex, display="block" if match[1] else "inline")
    except Exception:
        return f"<code>{html.escape(raw_tex)}</code>"


def _content(page: Path, images: dict[str, Path]) -> str:
    text = page.read_text(encoding="utf-8")
    text = re.sub(
        r'<span class="MathJax_Preview">.*?</span>\s*<script type="math/tex(; mode=display)?">(.*?)</script>',
        _math,
        text,
        flags=re.S,
    )

    def image(match: re.Match[str]) -> str:
        # Only embed images already copied into the temporary export by PeakRDL.
        path = images.get(html.unescape(match[2]).replace("\\", "/"))
        return match[1] + _data_url(path) + '"' if path else match[0]

    return re.sub(r'(<img\b[^>]*?\bsrc=")([^"]+)"', image, text)


def _bundle(site: Path) -> str:
    files = {p.relative_to(site).as_posix(): p for p in sorted(site.rglob("*")) if p.is_file()}
    assets = {}
    for name, path in files.items():
        if name.startswith("content/") and path.suffix == ".html":
            assets[name] = _content(path, files)
        elif name.startswith(("data/", "search/")) and path.suffix == ".json":
            assets[name] = path.read_text(encoding="utf-8")
    # A description can contain literal closing tags. Never let it terminate the script.
    payload = json.dumps(assets, separators=(",", ":")).replace("<", r"\u003c")
    index = files["index.html"].read_text(encoding="utf-8")
    index = re.sub(r'<script async src="[^"]*MathJax.js"></script>', "", index)
    index = re.sub(r'<script type="text/x-mathjax-config">.*?</script>', "", index, flags=re.S)

    def script(match: re.Match[str]) -> str:
        code = files[match[1]].read_text(encoding="utf-8")
        # History may switch between two instances of the same definition.
        if match[1] == "js/nav.js":
            code = code.replace(
                "var prev_id = CurrentID;", "const prevPath = CurrentID == null ? null : RAL.get_path(CurrentID);"
            )
            code = code.replace("if(prev_id != CurrentID)", "if(prevPath !== RAL.get_path(CurrentID))")
            # parse_path already supplies every index, including implicit zeroes.
            code = code.replace("RAL.reset_indexes_to_next(id);", "", 1)
        elif match[1] == "js/field_testers.js":
            code = code.replace("BigInt(el.value)", 'BigInt(el.value.trim().replace(/_/g, ""))')
            code = code.replace("BigInt(reg_el.value)", 'BigInt(reg_el.value.trim().replace(/_/g, ""))')
        code = code.replace("fetch(path)", "csrReadAsset(path)")
        code = re.sub(r"MathJax\.Hub\.Queue\(.*?\);", "", code)
        code = re.sub(r"(?i)</script", lambda m: r"<\/" + m[0][2:], code)
        return "<script>\n" + code + "\n</script>"

    index = re.sub(r'<script src="([^"?]+)[^"]*"[^>]*></script>', script, index)
    index = re.sub(
        r'<link rel="stylesheet" href="([^"?]+)[^"]*">', lambda m: "<style>" + _css(files[m[1]]) + "</style>", index
    )
    index = index.replace('href="favicon.png"', f'href="{_data_url(files["favicon.png"])}"')
    licenses = distribution("peakrdl-html")
    notices = "\n".join(licenses.read_text("licenses/" + n) or "" for n in ("LICENSE", "LICENSE-3RD-PARTY"))
    templates = Path(__file__).parent / "templates"
    instances = (templates / "instances.js").read_text(encoding="utf-8")
    theme = (templates / "reference.css").read_text(encoding="utf-8")
    wb_css = (templates / "workbench.css").read_text(encoding="utf-8")
    view = (templates / "reference.js").read_text(encoding="utf-8")
    wb_js = re.sub(r"(?i)</script", lambda m: r"<\/" + m[0][2:], (templates / "workbench.js").read_text(encoding="utf-8"))
    embedded = f"""<style>{theme}</style>
    <style>{wb_css}</style>
    <script>const csrAssets = {payload};
    {_READER}
    {instances}
    {view}
    {wb_js}</script>"""
    return index.replace("</head>", embedded + "\n</head>", 1).replace(
        "</body>", f"<pre hidden>{html.escape(notices)}</pre>\n</body>", 1
    )


def export_html(root: RootNode, out: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="csr-html-") as tmp:
        _InstanceExporter().export(root, tmp)
        document = _bundle(Path(tmp))
    out.mkdir(parents=True, exist_ok=True)
    (out / "index.html").write_text(document, encoding="utf-8")
