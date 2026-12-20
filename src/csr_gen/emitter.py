from __future__ import annotations

from pathlib import Path

import jinja2

from .diagnostics import SourceLoc, SourceMap, format_src_marker
from .models import (
    BindNode,
    BlockIR,
    EnumNode,
    FieldNode,
    MemNode,
    PropNode,
    RegFileNode,
    RegNode,
    RsvdNode,
    ScopeItem,
    SignalNode,
)

# Properties that must NOT be emitted as `key = val;` inside field when already handled structurally
_SKIP_FIELD_PROPS = frozenset({"regwidth", "accesswidth"})
_BOOL_FLAG_PROPS = frozenset(
    {
        "singlepulse",
        "we",
        "wel",
        "hwset",
        "hwclr",
        "counter",
        "saturate",
        "buffer_writes",
        "buffer_reads",
        "shared",
        "errextbus",
        "paritycheck",
        "activehigh",
        "activelow",
        "async",
        "sync",
        "cpuif_reset",
        "field_reset",
        "sticky",
        "nonsticky",
    }
)


def escape_rdl_str(text: str) -> str:
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
    return norm.replace("\\", "\\\\").replace('"', '\\"')


def escape_include_path(path: str) -> str:
    return escape_rdl_str(path.replace("\\", "/"))


def _src_comment(loc: SourceLoc, ctx: str | None = None, indent: str = "") -> str:
    return f"{indent}{format_src_marker(loc, ctx)}"


def _is_single_quoted_literal(v: str) -> bool:
    if len(v) < 2 or v[0] != '"' or v[-1] != '"':
        return False
    escaped = False
    for ch in v[1:-1]:
        if escaped:
            escaped = False
            continue
        if ch == "\\":
            escaped = True
            continue
        if ch == '"':
            return False
    return not escaped


def _fmt_prop_line(k: str, v: str | bool, indent: str) -> str:
    if k in ("name", "desc"):
        sv = ("true" if v else "false") if isinstance(v, bool) else v
        # Preserve internal escapes only when user wrote a single balanced quoted string literal
        if _is_single_quoted_literal(sv):
            norm_inner = sv[1:-1].replace("\r\n", "\n").replace("\r", "\n")
            return f'{indent}{k} = "{norm_inner}";'
        return f'{indent}{k} = "{escape_rdl_str(sv)}";'
    if isinstance(v, bool):
        return f"{indent}{k} = {'true' if v else 'false'};"
    if v in ("true", "false") and k in _BOOL_FLAG_PROPS:
        return f"{indent}{k} = {v};"
    return f"{indent}{k} = {v};"


def _fmt_dims(dims: list[int]) -> str:
    return "".join(f"[{d}]" for d in dims)


def _fmt_suffix(offset: int | None, stride: int | None) -> str:
    parts: list[str] = []
    if offset is not None:
        parts.append(f"@ 0x{offset:X}")
    if stride is not None:
        parts.append(f"+= 0x{stride:X}")
    return (" " + " ".join(parts)) if parts else ""


def _render_field(fn: FieldNode, indent: str) -> list[str]:
    if fn.is_reserved:
        return []
    lines: list[str] = []
    lines.append(_src_comment(fn.loc, f"Field '{fn.name}'", indent))
    lines.append(f"{indent}field {{")
    fi = indent + "    "
    if fn.desc and "desc" not in fn.rdl_props:
        lines.append(f'{fi}desc = "{escape_rdl_str(fn.desc)}";')
    if fn.enum_ref and "encode" not in fn.rdl_props:
        lines.append(f"{fi}encode = {fn.enum_ref};")
    for k, v in fn.rdl_props.items():
        if k in _SKIP_FIELD_PROPS:
            continue
        if v is True and k in ("intr", "posedge intr", "negedge intr", "bothedge intr", "nonsticky intr"):
            lines.append(f"{fi}{k};")
            continue
        lines.append(_fmt_prop_line(k, v, fi))
    if fn.intr_mod:
        lines.append(f"{fi}{fn.intr_mod};")
    if fn.reset_val is not None and "reset" not in fn.rdl_props:
        lines.append(f"{fi}reset = 0x{fn.reset_val:X};")
    bit_str = f"{fn.msb}:{fn.lsb}"
    lines.append(f"{indent}}} {fn.name}[{bit_str}];")
    return lines


def _render_scope_items(items: list[ScopeItem], indent: str) -> list[str]:
    """Render scope items in dependency-safe order:
    PropNode -> SignalNode -> EnumNode -> (RegNode / MemNode / RegFileNode / RsvdNode) -> BindNode.
    """
    props_nodes: list[PropNode] = []
    signal_nodes: list[SignalNode] = []
    enum_nodes: list[EnumNode] = []
    addr_nodes: list[RegNode | MemNode | RegFileNode | RsvdNode] = []
    bind_nodes: list[BindNode] = []

    for item in items:
        if isinstance(item, PropNode):
            props_nodes.append(item)
        elif isinstance(item, SignalNode):
            signal_nodes.append(item)
        elif isinstance(item, EnumNode):
            enum_nodes.append(item)
        elif isinstance(item, BindNode):
            bind_nodes.append(item)
        elif isinstance(item, (RegNode, MemNode, RegFileNode, RsvdNode)):
            addr_nodes.append(item)

    lines: list[str] = []

    for item in props_nodes:
        lines.append(_src_comment(item.loc, "PROP", indent))
        raw = item.raw.strip()
        if not raw.endswith(";"):
            raw += ";"
        lines.append(f"{indent}{raw}")

    for item in signal_nodes:
        lines.append(_src_comment(item.loc, f"SIGNAL '{item.name}'", indent))
        lines.append(f"{indent}signal {{")
        si = indent + "    "
        if item.desc and "desc" not in item.props:
            lines.append(f'{si}desc = "{escape_rdl_str(item.desc)}";')
        for k, v in item.props.items():
            if v is True and k in ("activehigh", "activelow", "async", "sync", "cpuif_reset", "field_reset"):
                lines.append(f"{si}{k};")
            else:
                lines.append(_fmt_prop_line(k, v, si))
        lines.append(f"{indent}}} {item.name};")

    for item in enum_nodes:
        lines.append(_src_comment(item.loc, f"ENUM '{item.name}'", indent))
        lines.append(f"{indent}enum {item.name} {{")
        ei = indent + "    "
        for it in item.items:
            if it.desc:
                lines.append(f'{ei}{it.name} = 0x{it.value:X} {{ desc = "{escape_rdl_str(it.desc)}"; }};')
            else:
                lines.append(f"{ei}{it.name} = 0x{it.value:X};")
        lines.append(f"{indent}}};")

    for item in addr_nodes:
        if isinstance(item, RsvdNode):
            lines.append(_src_comment(item.loc, f"RSVD(gap) '{item.name}'", indent))
            off = item.computed_offset if item.computed_offset is not None else (item.offset or 0)
            header_line = f"{indent}// RSVD(gap) {item.name}: [0x{off:04X}, 0x{off + item.size_bytes:04X}) ({item.size_bytes}B)"
            if item.desc:
                desc_lines = item.desc.replace("\r\n", "\n").replace("\r", "\n").split("\n")
                lines.append(f"{header_line} - {desc_lines[0]}")
                for extra_line in desc_lines[1:]:
                    lines.append(f"{indent}// {extra_line}")
            else:
                lines.append(header_line)
        elif isinstance(item, MemNode):
            lines.append(_src_comment(item.loc, f"MEM '{item.name}'", indent))
            off = item.computed_offset if item.computed_offset is not None else item.offset
            lines.append(f"{indent}external mem {{")
            mi = indent + "    "
            if item.desc and "desc" not in item.rdl_props:
                lines.append(f'{mi}desc = "{escape_rdl_str(item.desc)}";')
            if "mementries" not in item.rdl_props:
                lines.append(f"{mi}mementries = {item.entries};")
            if "memwidth" not in item.rdl_props:
                lines.append(f"{mi}memwidth = {item.memwidth};")
            if "sw" not in item.rdl_props:
                lines.append(f"{mi}sw = {item.sw_access};")
            for k, v in item.rdl_props.items():
                lines.append(_fmt_prop_line(k, v, mi))
            lines.append(f"{indent}}} {item.name}{_fmt_suffix(off, None)};")
        elif isinstance(item, RegNode):
            lines.append(_src_comment(item.loc, f"Reg '{item.name}'", indent))
            prefix = "external reg" if item.external else "reg"
            lines.append(f"{indent}{prefix} {{")
            ri = indent + "    "
            if item.desc and "desc" not in item.rdl_props:
                lines.append(f'{ri}desc = "{escape_rdl_str(item.desc)}";')
            if item.regwidth is not None and "regwidth" not in item.rdl_props:
                lines.append(f"{ri}regwidth = {item.regwidth};")
            if item.accesswidth is not None and "accesswidth" not in item.rdl_props:
                lines.append(f"{ri}accesswidth = {item.accesswidth};")
            for k, v in item.rdl_props.items():
                lines.append(_fmt_prop_line(k, v, ri))
            for fn in item.fields:
                lines.extend(_render_field(fn, ri))
            off = item.computed_offset if item.computed_offset is not None else item.offset
            lines.append(f"{indent}}} {item.name}{_fmt_dims(item.array_dims)}{_fmt_suffix(off, item.stride)};")
        elif isinstance(item, RegFileNode):
            lines.append(_src_comment(item.loc, f"REGFILE '{item.name}'", indent))
            prefix = "external regfile" if item.external else "regfile"
            lines.append(f"{indent}{prefix} {{")
            ri = indent + "    "
            if item.desc and "desc" not in item.rdl_props:
                lines.append(f'{ri}desc = "{escape_rdl_str(item.desc)}";')
            for k, v in item.rdl_props.items():
                lines.append(_fmt_prop_line(k, v, ri))
            lines.extend(_render_scope_items(item.children, ri))
            off = item.computed_offset if item.computed_offset is not None else item.offset
            lines.append(f"{indent}}} {item.name}{_fmt_dims(item.array_dims)}{_fmt_suffix(off, item.stride)};")

    if bind_nodes:
        lines.append("")
        for b in bind_nodes:
            lines.append(_src_comment(b.loc, "BIND", indent))
            expr = b.expr.strip()
            if not expr.endswith(";"):
                expr += ";"
            lines.append(f"{indent}{expr}")

    return lines


def _get_jinja_env() -> jinja2.Environment:
    return jinja2.Environment(
        loader=jinja2.PackageLoader("csr_gen", "templates"),
        autoescape=False,
        trim_blocks=False,
        lstrip_blocks=False,
    )


def emit_block_rdl(
    block: BlockIR,
    out_path: str | Path | None = None,
    *,
    source_map: SourceMap | None = None,
    import_chain: list[SourceLoc] | None = None,
) -> tuple[str, SourceMap]:
    env = _get_jinja_env()
    tmpl = env.get_template("block.rdl.j2")
    rst_sync = "async" if block.reset_style.startswith("async") else "sync"
    rst_active = "activelow" if block.reset_style.endswith("low") else "activehigh"
    body_lines = _render_scope_items(block.children, "    ")
    rendered = tmpl.render(
        block=block,
        body="\n".join(body_lines),
        rst_sync=rst_sync,
        rst_active=rst_active,
        esc=escape_rdl_str,
        esc_inc=escape_include_path,
        src_marker=format_src_marker,
    )
    sm = source_map if source_map is not None else SourceMap()
    if out_path is not None:
        p = Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(rendered, encoding="utf-8")
        sm.register_file(p, rendered, import_chain=import_chain)
    return rendered, sm
