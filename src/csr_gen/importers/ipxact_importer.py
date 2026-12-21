from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from peakrdl_ipxact import IPXACTImporter
from systemrdl import RDLCompiler

from ..diagnostics import DiagnosticBag, SourceLoc

_XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def _ns_prefix(tag: str) -> str:
    if tag.startswith("{") and "}" in tag:
        return tag.split("}", 1)[0] + "}"
    return ""


def _find_child_text(elem: ET.Element, name: str) -> str | None:
    for ch in elem:
        if _local_tag(ch.tag) == name and ch.text:
            return ch.text.strip()
    return None


def _set_child_text(elem: ET.Element, name: str, value: str, *, before_tag: str | None = None) -> None:
    for ch in elem:
        if _local_tag(ch.tag) == name:
            ch.text = value
            return
    ns = _ns_prefix(elem.tag)
    new_el = ET.Element(f"{ns}{name}")
    new_el.text = value
    if before_tag:
        for idx, ch in enumerate(elem):
            if _local_tag(ch.tag) == before_tag:
                elem.insert(idx, new_el)
                return
    for idx, ch in enumerate(elem):
        if _local_tag(ch.tag) == "name":
            elem.insert(idx + 1, new_el)
            return
    elem.insert(0, new_el)


def _sanitize_ident(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", raw)
    if not cleaned or cleaned[0].isdigit():
        cleaned = f"ipxact_{cleaned}"
    return cleaned


def prepare_ipxact_xml(
    xml_path: str | Path,
    *,
    top_name: str | None,
    cache_dir: str | Path,
    loc: SourceLoc,
    import_chain: list[SourceLoc],
    bag: DiagnosticBag,
) -> tuple[Path, str] | None:
    """Sanitize IP-XACT XML to prevent memoryMap name collisions.

    Supports both IEEE 1685-2009 (spirit) and IEEE 1685-2014 (ipxact).
    Returns (cleaned_xml_path, unique_rdl_type_name) or None on error.
    """
    src = Path(xml_path).resolve()
    try:
        raw_bytes = src.read_bytes()
        root = ET.fromstring(raw_bytes)
    except ET.ParseError as exc:
        bag.error(
            "E502_IMPORT_FAILED",
            SourceLoc(file=str(src), row=exc.position[0], col=str(exc.position[1])),
            f"IP-XACT XML 解析失败: {exc}",
            import_chain=import_chain,
        )
        return None
    except OSError as exc:
        bag.error("E405_SOURCE_NOT_FOUND", loc, f"无法读取 IP-XACT 文件: {exc}", import_chain=import_chain)
        return None

    # Register detected namespace prefixes cleanly (including xsi)
    ET.register_namespace("xsi", _XSI_NS)

    def _register_elem_ns(el: ET.Element) -> str:
        ns_p = _ns_prefix(el.tag)
        if ns_p:
            uri = ns_p[1:-1]
            if "spirit" in uri:
                ET.register_namespace("spirit", uri)
            elif "ipxact" in uri or uri:
                ET.register_namespace("ipxact", uri)
        return ns_p

    _register_elem_ns(root)

    # Locate memoryMaps (with single addressBlock fallback per M20)
    mem_maps = [el for el in root.iter() if _local_tag(el.tag) == "memoryMap"]
    if not mem_maps:
        addr_blocks = [el for el in root.iter() if _local_tag(el.tag) == "addressBlock"]
        if not addr_blocks:
            bag.error(
                "E502_IMPORT_FAILED",
                SourceLoc(file=str(src), row=1),
                "IP-XACT XML 中未找到任何 <memoryMap> 或 <addressBlock> 元素。",
                import_chain=import_chain,
            )
            return None
        ab_cands = [(ab, _find_child_text(ab, "name") or "") for ab in addr_blocks]
        if top_name:
            matched_abs = [ab for ab, nm in ab_cands if nm == top_name]
            if len(matched_abs) != 1:
                names_str = ", ".join(nm for _, nm in ab_cands)
                bag.error(
                    "E502_IMPORT_FAILED",
                    loc,
                    f"IP-XACT '{src.name}' 中未找到唯一匹配的 addressBlock '{top_name}'。",
                    raw_value=top_name,
                    hint=f"可选 addressBlock: {names_str}。",
                    import_chain=import_chain,
                )
                return None
            target_ab = matched_abs[0]
        elif len(ab_cands) > 1:
            names_str = ", ".join(nm for _, nm in ab_cands)
            bag.error(
                "E502_IMPORT_FAILED",
                loc,
                f"IP-XACT '{src.name}' 包含多个 addressBlock ({names_str})，请在 TopName 列显式指定。",
                import_chain=import_chain,
            )
            return None
        else:
            target_ab = ab_cands[0][0]
        # Rebase isolated addressBlock to 0 and derive namespace from target_ab first (M-H3, M-M7)
        _set_child_text(target_ab, "baseAddress", "0")
        ns = _register_elem_ns(target_ab) or _ns_prefix(root.tag)
        comp = ET.Element(f"{ns}component")
        for tag_n, text_v in (("vendor", "csr_gen"), ("library", "import"), ("name", "wrapped"), ("version", "1.0")):
            el = ET.SubElement(comp, f"{ns}{tag_n}")
            el.text = text_v
        mms = ET.SubElement(comp, f"{ns}memoryMaps")
        target_mm = ET.SubElement(mms, f"{ns}memoryMap")
        mm_nm = ET.SubElement(target_mm, f"{ns}name")
        mm_nm.text = _find_child_text(target_ab, "name") or "default_map"
        target_mm.append(target_ab)
        root = comp
        mem_maps = [target_mm]

    candidates: list[tuple[ET.Element, str]] = []
    for mm in mem_maps:
        nm = _find_child_text(mm, "name") or ""
        candidates.append((mm, nm))

    target_mm: ET.Element | None = None
    if top_name:
        exact_mms = [mm for mm, nm in candidates if nm == top_name]
        if len(exact_mms) > 1:
            bag.error(
                "E502_IMPORT_FAILED",
                loc,
                f"IP-XACT '{src.name}' 存在 {len(exact_mms)} 个同名 memoryMap '{top_name}'，存在歧义。",
                raw_value=top_name,
                import_chain=import_chain,
            )
            return None
        if len(exact_mms) == 1:
            target_mm = exact_mms[0]
        elif len(candidates) == 1:
            # Fallback: match addressBlock name inside the sole memoryMap and rebase to 0 (M20, M-H3)
            sole_mm = candidates[0][0]
            abs_in_mm = [ch for ch in sole_mm if _local_tag(ch.tag) == "addressBlock"]
            matched_abs = [ab for ab in abs_in_mm if (_find_child_text(ab, "name") or "") == top_name]
            if len(matched_abs) == 1:
                for ab in abs_in_mm:
                    if ab is not matched_abs[0]:
                        sole_mm.remove(ab)
                _set_child_text(matched_abs[0], "baseAddress", "0")
                target_mm = sole_mm
        if target_mm is None:
            names_str = ", ".join(nm for _, nm in candidates)
            hint_str = f"可选 memoryMap: {names_str}。"
            if len(candidates) == 1:
                ab_names = [
                    (_find_child_text(ch, "name") or "")
                    for ch in candidates[0][0]
                    if _local_tag(ch.tag) == "addressBlock"
                ]
                ab_names = [n for n in ab_names if n]
                if ab_names:
                    hint_str = f"可选 memoryMap: {names_str}；可选 addressBlock: {', '.join(ab_names)}。"
            bag.error(
                "E502_IMPORT_FAILED",
                loc,
                f"IP-XACT '{src.name}' 中未找到指定的 memoryMap '{top_name}'。",
                raw_value=top_name,
                hint=hint_str,
                import_chain=import_chain,
            )
            return None
    else:
        if len(candidates) > 1:
            names_str = ", ".join(nm for _, nm in candidates)
            bag.error(
                "E502_IMPORT_FAILED",
                loc,
                f"IP-XACT '{src.name}' 包含多个 memoryMap ({names_str})，请在 TopName 列显式指定。",
                hint=f"可选 memoryMap: {names_str}。",
                import_chain=import_chain,
            )
            return None
        target_mm, _ = candidates[0]

    # Wrap standalone <memoryMap> (or non-<component> root) in <component><memoryMaps> (M-M7)
    if _local_tag(root.tag) != "component":
        ns = _register_elem_ns(target_mm) or _ns_prefix(root.tag)
        comp = ET.Element(f"{ns}component")
        for tag_n, text_v in (("vendor", "csr_gen"), ("library", "import"), ("name", "wrapped"), ("version", "1.0")):
            el = ET.SubElement(comp, f"{ns}{tag_n}")
            el.text = text_v
        mms = ET.SubElement(comp, f"{ns}memoryMaps")
        mms.append(target_mm)
        root = comp

    # Build unique collision-free valid RDL identifier
    digest = hashlib.sha256(raw_bytes + str(src).encode("utf-8") + (top_name or "").encode("utf-8")).hexdigest()[:6]
    raw_unique = f"{top_name}_{digest}" if top_name else f"ipxact_{src.stem}_{digest}"
    unique_name = _sanitize_ident(raw_unique)

    _set_child_text(target_mm, "name", unique_name)
    # peakrdl-ipxact names the top addrmap `<component_name>__<memoryMap_name>`
    _set_child_text(root, "name", unique_name, before_tag="version")
    rdl_type_name = f"{unique_name}__{unique_name}"

    # Ensure only target memoryMap remains in memoryMaps container to avoid name collisions
    for parent in root.iter():
        if _local_tag(parent.tag) == "memoryMaps":
            to_remove = [ch for ch in parent if _local_tag(ch.tag) == "memoryMap" and ch is not target_mm]
            for ch in to_remove:
                parent.remove(ch)

    cdir = Path(cache_dir) / "ipxact"
    cdir.mkdir(parents=True, exist_ok=True)
    cleaned_path = cdir / f"{unique_name}.xml"
    tree = ET.ElementTree(root)
    tree.write(cleaned_path, encoding="utf-8", xml_declaration=True)
    return cleaned_path, rdl_type_name


def import_ipxact_into_compiler(
    rdlc: RDLCompiler,
    cleaned_xml_path: Path,
    *,
    expected_type_name: str | None = None,
    loc: SourceLoc,
    import_chain: list[SourceLoc],
    bag: DiagnosticBag,
) -> bool:
    try:
        importer = IPXACTImporter(rdlc)
        importer.import_file(str(cleaned_xml_path))
        if expected_type_name and expected_type_name not in rdlc.root.comp_defs:
            bag.error(
                "E502_IMPORT_FAILED",
                loc,
                f"peakrdl-ipxact 导入后未在编译器中注册预期类型 '{expected_type_name}'。",
                import_chain=import_chain,
            )
            return False
        return True
    except Exception as exc:
        bag.error(
            "E502_IMPORT_FAILED",
            loc,
            f"peakrdl-ipxact 导入失败 ({cleaned_xml_path.name}): {exc}",
            import_chain=import_chain,
        )
        return False
