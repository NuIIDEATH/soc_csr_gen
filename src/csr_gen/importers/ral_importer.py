from __future__ import annotations

import ast
import hashlib
import json
import operator
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..diagnostics import DiagnosticBag, SourceLoc, SourceMap, format_src_marker
from ..emitter import escape_rdl_str
from ..syntax import RDL_KEYWORDS

# IEEE 1800.2 all 26 UVM Access policies -> SystemRDL 2.0 property dict
UVM_ACCESS_MAP: dict[str, dict[str, str]] = {
    "RW": {"sw": "rw"},
    "RO": {"sw": "r"},
    "WO": {"sw": "w"},
    "NOACCESS": {"sw": "na"},
    "W1C": {"sw": "rw", "onwrite": "woclr"},
    "W0C": {"sw": "rw", "onwrite": "wzc"},
    "W1S": {"sw": "rw", "onwrite": "woset"},
    "W0S": {"sw": "rw", "onwrite": "wzs"},
    "W1T": {"sw": "rw", "onwrite": "wot"},
    "W0T": {"sw": "rw", "onwrite": "wzt"},
    "WC": {"sw": "rw", "onwrite": "wclr"},
    "WS": {"sw": "rw", "onwrite": "wset"},
    "RC": {"sw": "r", "onread": "rclr"},
    "RS": {"sw": "r", "onread": "rset"},
    "WRC": {"sw": "rw", "onread": "rclr"},
    "WRS": {"sw": "rw", "onread": "rset"},
    "W1SRC": {"sw": "rw", "onwrite": "woset", "onread": "rclr"},
    "W1CRS": {"sw": "rw", "onwrite": "woclr", "onread": "rset"},
    "W0SRC": {"sw": "rw", "onwrite": "wzs", "onread": "rclr"},
    "W0CRS": {"sw": "rw", "onwrite": "wzc", "onread": "rset"},
    "WSRC": {"sw": "rw", "onwrite": "wset", "onread": "rclr"},
    "WCRS": {"sw": "rw", "onwrite": "wclr", "onread": "rset"},
    "WO1": {"sw": "w1"},
    "W1": {"sw": "rw1"},
    "WOC": {"sw": "w", "onwrite": "wclr"},
    "WOS": {"sw": "w", "onwrite": "wset"},
}

_UVM_STUB = """
`define uvm_object_utils(T)
`define uvm_component_utils(T)
`define uvm_register_cb(T, CB)
`define uvm_field_int(ARG, FLAG)
parameter int UVM_NO_COVERAGE = 0;
parameter int UVM_LITTLE_ENDIAN = 1;
parameter int UVM_BIG_ENDIAN = 2;
class uvm_object; endclass
class uvm_reg_field extends uvm_object; endclass
class uvm_reg extends uvm_object; endclass
class uvm_mem extends uvm_object; endclass
class uvm_reg_map extends uvm_object; endclass
class uvm_reg_block extends uvm_object; endclass
class uvm_reg_file extends uvm_object; endclass
"""

_SV_COMMENT_RE = re.compile(r"//[^\n]*|/\*.*?\*/", re.DOTALL)
_SV_INT_RE = re.compile(r"^(\d+)?'([sS]?[bBoOdDhH])([0-9a-fA-F_]+)$")
_CALL_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_.\[\]]*)\s*\((.*)\)\s*;?\s*$", re.DOTALL)
_ASSIGN_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_.]*)\s*=\s*(.+)$", re.DOTALL)
_CAST_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_:]*\s*'\s*\(")
_MAX_FOR_ITERS = 65536


def _strip_sv_comments(text: str) -> str:
    return _SV_COMMENT_RE.sub("", text).strip()


def _esc_rdl_ident(name: str) -> str:
    """Escape SystemRDL 2.0 reserved keywords with leading backslash (preserving `[N]` suffix)."""
    m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)(.*)$", name)
    if not m:
        return name
    base, rest = m.group(1), m.group(2)
    if base.lower() in RDL_KEYWORDS:
        return f"\\{base}{rest}"
    return name


def _resolve_map_alias(bi: _BlockInfo, map_name: str) -> str:
    cur = map_name
    seen: set[str] = set()
    while cur in bi.map_aliases and cur not in seen:
        seen.add(cur)
        cur = bi.map_aliases[cur]
    return cur


def _strip_this(name: str) -> str:
    s = name.strip()
    if s.startswith("this."):
        return s[5:]
    return s


@dataclass
class _FieldInfo:
    name: str
    size: int
    lsb: int
    access: str
    has_reset: bool
    reset_val: int
    line: int
    src_file: str
    desc: str = ""


@dataclass
class _RegInfo:
    name: str
    width: int = 32
    has_explicit_width: bool = False
    fields: list[_FieldInfo] = field(default_factory=list)
    line: int = 1
    src_file: str = ""
    desc: str = ""


@dataclass
class _MemInfo:
    name: str
    entries: int = 1
    bits: int = 32
    access: str = "RW"
    line: int = 1
    src_file: str = ""
    desc: str = ""


@dataclass
class _BlockMember:
    name: str
    type_name: str
    array_dims: list[int] = field(default_factory=list)
    desc: str = ""


@dataclass
class _MapItem:
    inst_name: str
    type_name: str
    offset: int
    access_override: str | None = None
    is_mem: bool = False
    is_submap: bool = False
    submap_map_name: str | None = None
    line: int = 1
    src_file: str = ""
    desc: str = ""


@dataclass
class _BlockInfo:
    name: str
    members: dict[str, _BlockMember] = field(default_factory=dict)
    maps: dict[str, list[_MapItem]] = field(default_factory=dict)
    map_aliases: dict[str, str] = field(default_factory=dict)
    default_map: str = "default_map"
    line: int = 1
    src_file: str = ""
    desc: str = ""
    warnings: list[str] = field(default_factory=list)


@dataclass
class _ClassRaw:
    name: str
    base_name: str | None
    node: Any
    src_file: str
    line: int
    desc: str = ""
    params: dict[str, int] = field(default_factory=dict)
    extern_methods: dict[str, Any] = field(default_factory=dict)


def _extract_leading_comment(token: Any) -> str:
    comments: list[str] = []
    for tr in token.trivia:
        tk = str(tr.kind)
        if "LineComment" in tk or "BlockComment" in tk:
            raw = tr.getRawText().strip()
            if raw.startswith("//"):
                comments.append(raw[2:].strip())
            elif raw.startswith("/*") and raw.endswith("*/"):
                comments.append(raw[2:-2].strip())
    return " ".join(comments)


def _parse_filelist(flist: Path, _visited: set[Path] | None = None) -> tuple[list[Path], list[str], list[str]]:
    """Parse .f filelist returning (sv_files, incdirs, defines) with trailing comment & cycle handling."""
    visited = _visited if _visited is not None else set()
    resolved_f = flist.resolve()
    if resolved_f in visited:
        return [], [], []
    visited.add(resolved_f)

    sv_files: list[Path] = []
    incdirs: list[str] = []
    defines: list[str] = []
    base = resolved_f.parent
    for raw_line in resolved_f.read_text(encoding="utf-8").splitlines():
        # Strip inline // and # comments
        line = re.sub(r"(?://|#).*$", "", raw_line).strip()
        if not line:
            continue
        if line.startswith("+incdir+"):
            for d in line[len("+incdir+") :].split("+"):
                if d.strip():
                    p = Path(os.path.expandvars(d.strip()))
                    incdirs.append(str(p if p.is_absolute() else (base / p).resolve()))
        elif line.startswith("+define+"):
            for df in line[len("+define+") :].split("+"):
                if df.strip():
                    defines.append(os.path.expandvars(df.strip()))
        elif line.startswith("-f "):
            sub = Path(os.path.expandvars(line[3:].strip()))
            sub_p = sub if sub.is_absolute() else (base / sub).resolve()
            sf, si, sd = _parse_filelist(sub_p, visited)
            sv_files.extend(sf)
            incdirs.extend(si)
            defines.extend(sd)
        else:
            p = Path(os.path.expandvars(line))
            sv_files.append(p if p.is_absolute() else (base / p).resolve())
    return sv_files, incdirs, defines


_BIN_OPS: dict[type[ast.operator], Any] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.floordiv,  # SV integer division
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.LShift: operator.lshift,
    ast.RShift: operator.rshift,
    ast.BitOr: operator.or_,
    ast.BitAnd: operator.and_,
    ast.BitXor: operator.xor,
}

_UNARY_OPS: dict[type[ast.unaryop], Any] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
    ast.Invert: operator.invert,
}


def _eval_ast_int(node: ast.AST, env: dict[str, int]) -> int:
    if isinstance(node, ast.Expression):
        return _eval_ast_int(node.body, env)
    if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
        return int(node.value)
    if isinstance(node, ast.Name):
        if node.id in env:
            return int(env[node.id])
        raise ValueError(f"unknown name {node.id}")
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return int(_UNARY_OPS[type(node.op)](_eval_ast_int(node.operand, env)))
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left = _eval_ast_int(node.left, env)
        right = _eval_ast_int(node.right, env)
        return int(_BIN_OPS[type(node.op)](left, right))
    raise ValueError(f"unsupported ast node {type(node).__name__}")


def _strip_sv_casts(s: str) -> str:
    """Replace type casts like `uvm_reg_addr_t'(expr)` with `(expr)`."""
    return _CAST_RE.sub("(", s)


def _eval_sv_int(expr: str, env: dict[str, int], *, width: int | None = None) -> int | None:
    """Safely evaluate SV integer literals and constant arithmetic using restricted ast."""
    s = _strip_sv_comments(expr)
    if not s or s.startswith('"'):
        return None
    s = _strip_sv_casts(s).strip()

    # Fill literals: '0 and '1
    if s == "'0":
        return 0
    if s == "'1":
        return ((1 << width) - 1) if (width and width > 0) else 1

    m = _SV_INT_RE.match(s)
    if m:
        base_ch = m.group(2).lower()[-1]
        digits = m.group(3).replace("_", "")
        base = {"b": 2, "o": 8, "d": 10, "h": 16}[base_ch]
        try:
            return int(digits, base)
        except ValueError:
            return None

    if s in env:
        return env[s]

    if re.fullmatch(r"\d[\d_]*", s):
        return int(s.replace("_", ""), 10)

    def repl_sv(match: re.Match[str]) -> str:
        bch = match.group(2).lower()[-1]
        dig = match.group(3).replace("_", "")
        base = {"b": 2, "o": 8, "d": 10, "h": 16}[bch]
        return str(int(dig, base))

    py_expr = re.sub(r"\b(\d+)?'([sS]?[bBoOdDhH])([0-9a-fA-F_]+)\b", repl_sv, s)
    py_expr = re.sub(
        r"'([sS]?[bBoOdDhH])([0-9a-fA-F_]+)\b",
        lambda m2: str(int(m2.group(2).replace("_", ""), {"b": 2, "o": 8, "d": 10, "h": 16}[m2.group(1).lower()[-1]])),
        py_expr,
    )
    py_expr = re.sub(r"(?<!\w)'0(?!\w)", "0", py_expr)
    fill1 = str(((1 << width) - 1) if (width and width > 0) else 1)
    py_expr = re.sub(r"(?<!\w)'1(?!\w)", fill1, py_expr)

    try:
        tree = ast.parse(py_expr, mode="eval")
        return _eval_ast_int(tree, env)
    except Exception:
        return None


def _split_args(arg_str: str) -> tuple[list[str], dict[str, str]]:
    """Split SV call arguments into (positional, named)."""
    pos: list[str] = []
    named: dict[str, str] = {}
    cleaned = _strip_sv_comments(arg_str)
    if not cleaned:
        return pos, named
    cur: list[str] = []
    depth = 0
    in_str = False
    for ch in cleaned:
        if ch == '"' and (not cur or cur[-1] != "\\"):
            in_str = not in_str
        elif not in_str:
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth -= 1
            elif ch == "," and depth == 0:
                tok = "".join(cur).strip()
                cur = []
                if tok:
                    nm = re.match(r"^\.([A-Za-z_][A-Za-z0-9_]*)\s*\((.*)\)$", tok, re.DOTALL)
                    if nm:
                        named[nm.group(1)] = nm.group(2).strip()
                    else:
                        pos.append(tok)
                continue
        cur.append(ch)
    tok = "".join(cur).strip()
    if tok:
        nm = re.match(r"^\.([A-Za-z_][A-Za-z0-9_]*)\s*\((.*)\)$", tok, re.DOTALL)
        if nm:
            named[nm.group(1)] = nm.group(2).strip()
        else:
            pos.append(tok)
    return pos, named


def _strip_quotes(s: str) -> str:
    st = _strip_sv_comments(s)
    if len(st) >= 2 and st[0] == '"' and st[-1] == '"':
        return st[1:-1]
    return st


def _resolve_field_props(field_acc: str, map_acc: str | None) -> tuple[str, dict[str, str]]:
    """Return (effective_access_label, rdl_props_dict) applying map_acc tightening."""
    fa = field_acc.upper()
    ma = map_acc.upper() if map_acc else None
    base_props = dict(UVM_ACCESS_MAP.get(fa, {"sw": "rw"}))

    if not ma or ma == "RW":
        return fa, base_props

    if ma == "RO":
        if fa in ("WO", "WO1", "WOC", "WOS", "NOACCESS"):
            return "NOACCESS", {"sw": "na"}
        props = dict(base_props)
        props["sw"] = "r"
        props.pop("onwrite", None)
        return ("RO" if "onread" not in props else f"{fa}_RO"), props

    if ma == "WO":
        if fa in ("RO", "RC", "RS", "NOACCESS"):
            return "NOACCESS", {"sw": "na"}
        if fa == "W1":
            return "WO1", {"sw": "w1"}
        props = dict(base_props)
        if props.get("sw") in ("rw", "r"):
            props["sw"] = "w"
        props.pop("onread", None)
        return ("WO" if "onwrite" not in props else f"{fa}_WO"), props

    return fa, base_props


def _fold_array_items(items: list[_MapItem]) -> list[dict[str, Any]]:
    """Fold consecutive same-type `prefix_0`, `prefix_1`, ... with constant stride into arrays."""
    out: list[dict[str, Any]] = []
    i = 0
    while i < len(items):
        it = items[i]
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)_(\d+)$", it.inst_name)
        if m and int(m.group(2)) == 0:
            prefix = m.group(1)
            group = [it]
            j = i + 1
            while j < len(items):
                nxt = items[j]
                mj = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)_(\d+)$", nxt.inst_name)
                if (
                    mj
                    and mj.group(1) == prefix
                    and int(mj.group(2)) == len(group)
                    and nxt.type_name == it.type_name
                    and nxt.is_mem == it.is_mem
                    and nxt.is_submap == it.is_submap
                    and nxt.submap_map_name == it.submap_map_name
                    and nxt.access_override == it.access_override
                ):
                    group.append(nxt)
                    j += 1
                else:
                    break
            if len(group) >= 2:
                strides = {group[k + 1].offset - group[k].offset for k in range(len(group) - 1)}
                if len(strides) == 1:
                    stride = next(iter(strides))
                    if stride > 0:
                        out.append(
                            {
                                "inst_name": f"{prefix}[{len(group)}]",
                                "type_name": it.type_name,
                                "offset": it.offset,
                                "stride": stride,
                                "is_mem": it.is_mem,
                                "is_submap": it.is_submap,
                                "submap_map_name": it.submap_map_name,
                                "access_override": it.access_override,
                                "line": it.line,
                                "src_file": it.src_file,
                                "desc": it.desc,
                            }
                        )
                        i = j
                        continue
            for grp_it in group:
                out.append(
                    {
                        "inst_name": grp_it.inst_name,
                        "type_name": grp_it.type_name,
                        "offset": grp_it.offset,
                        "stride": None,
                        "is_mem": grp_it.is_mem,
                        "is_submap": grp_it.is_submap,
                        "submap_map_name": grp_it.submap_map_name,
                        "access_override": grp_it.access_override,
                        "line": grp_it.line,
                        "src_file": grp_it.src_file,
                        "desc": grp_it.desc,
                    }
                )
            i = j
            continue
        out.append(
            {
                "inst_name": it.inst_name,
                "type_name": it.type_name,
                "offset": it.offset,
                "stride": None,
                "is_mem": it.is_mem,
                "is_submap": it.is_submap,
                "submap_map_name": it.submap_map_name,
                "access_override": it.access_override,
                "line": it.line,
                "src_file": it.src_file,
                "desc": it.desc,
            }
        )
        i += 1
    return out


def _parse_param_decl(txt: str, env: dict[str, int]) -> None:
    cleaned = _strip_sv_comments(txt)
    m = re.match(
        r"^(?:localparam|parameter)\b(?:\s+(?:int|integer|bit|logic|unsigned|signed|\[\s*[^\]]+\s*\]))*\s+(.+?)\s*;",
        cleaned,
        re.DOTALL,
    )
    if not m:
        return
    for part in m.group(1).split(","):
        pm = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+)$", part.strip())
        if pm:
            val = _eval_sv_int(pm.group(2), env)
            if val is not None:
                env[pm.group(1)] = val


def _parse_dim_expr(dim_s: str, env: dict[str, int]) -> int | None:
    ds = _strip_sv_comments(dim_s)
    if ":" in ds:
        a, b = ds.split(":", 1)
        va = _eval_sv_int(a, env)
        vb = _eval_sv_int(b, env)
        if va is not None and vb is not None:
            return abs(vb - va) + 1
        return None
    return _eval_sv_int(ds, env)


def _collect_ast(
    node: Any,
    src_file: str,
    sm: Any,
    classes: dict[str, _ClassRaw],
    global_params: dict[str, int],
    extern_methods: dict[str, dict[str, Any]],
) -> None:
    nt = type(node).__name__
    if nt == "ParameterDeclarationStatementSyntax" or nt == "ParameterDeclarationSyntax":
        _parse_param_decl(str(node), global_params)
        return
    if nt == "FunctionDeclarationSyntax":
        # Check for out-of-class definition `function void my_cls::build();`
        try:
            name_str = _strip_sv_comments(str(node.prototype.name))
            if "::" in name_str:
                cls_n, meth_n = name_str.rsplit("::", 1)
                cls_n = cls_n.split("#", 1)[0].strip()
                extern_methods.setdefault(cls_n, {})[meth_n.strip()] = node
        except Exception:
            pass
        return
    if nt == "ClassDeclarationSyntax":
        name = node.name.valueText
        base_name: str | None = None
        if node.extendsClause is not None:
            raw_base = _strip_sv_comments(str(node.extendsClause.baseName)).split("#")[0].strip()
            base_name = raw_base.rsplit("::", 1)[-1].strip()
        line = sm.getLineNumber(node.sourceRange.start)
        desc = _extract_leading_comment(node.getFirstToken())
        params: dict[str, int] = dict(global_params)
        # Parse class parameter port list `#(parameter int N = 4)`
        if hasattr(node, "parameters") and node.parameters is not None:
            p_txt = _strip_sv_comments(str(node.parameters))
            for pm in re.finditer(r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*([^,)]+)", p_txt):
                val = _eval_sv_int(pm.group(2), params)
                if val is not None:
                    params[pm.group(1)] = val
        for item in node.items:
            if type(item).__name__ == "ClassPropertyDeclarationSyntax":
                _parse_param_decl(str(item), params)
        classes[name] = _ClassRaw(
            name=name,
            base_name=base_name,
            node=node,
            src_file=src_file,
            line=line,
            desc=desc,
            params=params,
        )
        return
    if hasattr(node, "members"):
        for m in node.members:
            _collect_ast(m, src_file, sm, classes, global_params, extern_methods)


def _classify_inheritance(name: str, classes: dict[str, _ClassRaw]) -> str | None:
    cur: str | None = name
    visited: set[str] = set()
    while cur and cur not in visited:
        visited.add(cur)
        if cur in ("uvm_reg", "uvm_mem", "uvm_reg_block"):
            return cur
        cr = classes.get(cur)
        cur = cr.base_name if cr else None
    return None


def _inheritance_chain(name: str, classes: dict[str, _ClassRaw]) -> list[_ClassRaw]:
    """Return [oldest_user_ancestor, ..., self] excluding UVM stubs."""
    chain: list[_ClassRaw] = []
    cur: str | None = name
    visited: set[str] = set()
    while cur and cur not in visited:
        visited.add(cur)
        cr = classes.get(cur)
        if cr is None or cr.src_file == "<uvm_stub>":
            break
        chain.append(cr)
        cur = cr.base_name
    chain.reverse()
    return chain


def _iter_methods(cr: _ClassRaw) -> dict[str, Any]:
    methods: dict[str, Any] = {}
    for item in cr.node.items:
        if type(item).__name__ == "ClassMethodDeclarationSyntax":
            decl = item.declaration
            if hasattr(decl, "prototype"):
                mname = decl.prototype.name.getLastToken().valueText
                methods[mname] = decl
    # Merge out-of-class extern implementations (override prototype-only declarations)
    for mname, decl in cr.extern_methods.items():
        methods[mname] = decl
    return methods


def _parse_for_header(stmt: Any, env: dict[str, int]) -> tuple[str, int, int, int] | None:
    """Return (var, start, end_exclusive, step) or None."""
    try:
        inits = list(stmt.initializers)
        if not inits:
            return None
        init_s = _strip_sv_comments(str(inits[0]))
        im = re.match(r"^(?:int|integer)?\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+)$", init_s)
        if not im:
            return None
        var, start_s = im.group(1), im.group(2).strip()
        stop_s = _strip_sv_comments(str(stmt.stopExpr))
        stm = re.match(rf"^{re.escape(var)}\s*(<=|<|>=|>)\s*(.+)$", stop_s)
        if not stm:
            return None
        op, end_s = stm.group(1), stm.group(2).strip()
        steps = list(stmt.steps)
        if not steps:
            return None
        step_s = _strip_sv_comments(str(steps[0]))
    except Exception:
        return None
    start = _eval_sv_int(start_s, env)
    bound = _eval_sv_int(end_s, env)
    if start is None or bound is None:
        return None
    step: int | None = None
    if step_s in (f"{var}++", f"++{var}"):
        step = 1
    elif step_s in (f"{var}--", f"--{var}"):
        step = -1
    else:
        sm = re.match(rf"^{re.escape(var)}\s*(\+=|-=)\s*(.+)$", step_s)
        if sm:
            sv = _eval_sv_int(sm.group(2), env)
            if sv is not None:
                step = sv if sm.group(1) == "+=" else -sv
        else:
            sm2 = re.match(rf"^{re.escape(var)}\s*=\s*{re.escape(var)}\s*(\+|-)\s*(.+)$", step_s)
            if sm2:
                sv = _eval_sv_int(sm2.group(2), env)
                if sv is not None:
                    step = sv if sm2.group(1) == "+" else -sv
    if not step:
        return None
    if op == "<":
        end_ex = bound
    elif op == "<=":
        end_ex = bound + 1
    elif op == ">":
        end_ex = bound
    else:
        end_ex = bound - 1
    return var, start, end_ex, step


def _unroll_statements(
    stmts: list[Any],
    env: dict[str, int],
    member_dims: dict[str, list[int]],
    sm: Any,
    src_file: str,
    on_call: Any,
    on_dynamic: Any,
) -> None:
    for st in stmts:
        st_type = type(st).__name__
        line = sm.getLineNumber(st.sourceRange.start)
        st_file_raw = sm.getFileName(st.sourceRange.start)
        st_file = str(Path(st_file_raw).resolve()) if st_file_raw else src_file
        if st_type == "ExpressionStatementSyntax":
            txt_clean = _strip_sv_comments(str(st))
            if txt_clean:
                on_call(txt_clean, env, line, st_file, _extract_leading_comment(st.getFirstToken()))
        elif st_type == "BlockStatementSyntax":
            _unroll_statements(list(st.items), env, member_dims, sm, st_file, on_call, on_dynamic)
        elif st_type == "ForLoopStatementSyntax":
            hdr = _parse_for_header(st, env)
            if hdr is None:
                on_dynamic(line, st_file, f"无法静态求值的 for 循环: {_strip_sv_comments(str(st)).splitlines()[0].strip()}")
                continue
            var, start, end_ex, step = hdr
            rng = range(start, end_ex, step)
            if len(rng) > _MAX_FOR_ITERS:
                on_dynamic(line, st_file, f"for 循环迭代次数 ({len(rng)}) 超出上限 ({_MAX_FOR_ITERS})")
                continue
            body_stmts = [st.statement]
            for idx_val in rng:
                sub_env = dict(env)
                sub_env[var] = idx_val
                _unroll_statements(body_stmts, sub_env, member_dims, sm, st_file, on_call, on_dynamic)
        elif st_type == "ForeachLoopStatementSyntax":
            ll_txt = _strip_sv_comments(str(st.loopList))
            fm = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\s*\[\s*([^\]]+)\s*\]", ll_txt)
            if fm and fm.group(1) in member_dims and member_dims[fm.group(1)]:
                arr_name = fm.group(1)
                vars_list = [v.strip() for v in fm.group(2).split(",") if v.strip()]
                dims = member_dims[arr_name]
                if len(vars_list) == 1:
                    var = vars_list[0]
                    for idx_val in range(dims[0]):
                        sub_env = dict(env)
                        sub_env[var] = idx_val
                        _unroll_statements([st.statement], sub_env, member_dims, sm, st_file, on_call, on_dynamic)
                elif len(vars_list) == 2 and len(dims) >= 2:
                    v0, v1 = vars_list
                    for i0 in range(dims[0]):
                        for i1 in range(dims[1]):
                            sub_env = dict(env)
                            sub_env[v0] = i0
                            sub_env[v1] = i1
                            _unroll_statements([st.statement], sub_env, member_dims, sm, st_file, on_call, on_dynamic)
                else:
                    on_dynamic(line, st_file, f"无法静态展开的 foreach 循环: {_strip_sv_comments(str(st)).splitlines()[0].strip()}")
            else:
                on_dynamic(line, st_file, f"无法静态展开的 foreach 循环: {_strip_sv_comments(str(st)).splitlines()[0].strip()}")
        elif st_type in ("ConditionalStatementSyntax", "CaseStatementSyntax"):
            on_dynamic(line, st_file, f"检测到无法静态求值的动态分支 ({st_type})")


def _resolve_indexed_name(expr: str, env: dict[str, int]) -> str:
    """Replace arr[i] -> arr_0 (and 2D arr[i][j] -> arr_0_1) using env."""
    s = _strip_this(expr)

    def repl(m: re.Match[str]) -> str:
        idx_val = _eval_sv_int(m.group(1), env)
        if idx_val is not None:
            return f"_{idx_val}"
        return m.group(0)

    return re.sub(r"\[\s*([^\]]+)\s*\]", repl, s)


def _parse_member_declarations(txt: str, env: dict[str, int]) -> list[tuple[str, str, list[int]]]:
    """Parse class property declarations including modifiers, multi-var, ranges [0:3], and 2D arrays."""
    cleaned = _strip_sv_comments(txt)
    if cleaned.startswith(("localparam", "parameter", "typedef", "constraint")):
        return []
    # Strip qualifiers
    cleaned = re.sub(r"^(?:(?:rand|randc|local|protected|static|const)\s+)+", "", cleaned).strip()
    m = re.match(r"^([A-Za-z_][A-Za-z0-9_:]*)\s*(?:#\s*\([^)]*\))?\s+(.+?)\s*;$", cleaned, re.DOTALL)
    if not m:
        return []
    tname = m.group(1).rsplit("::", 1)[-1].strip()
    decls_str = m.group(2)
    results: list[tuple[str, str, list[int]]] = []
    for part in decls_str.split(","):
        p = part.strip()
        if "=" in p:
            p = p.split("=", 1)[0].strip()
        vm = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)((?:\s*\[\s*[^\]]+\s*\])*)$", p)
        if not vm:
            continue
        mname = vm.group(1)
        dims_raw = vm.group(2) or ""
        dims: list[int] = []
        for dm in re.finditer(r"\[\s*([^\]]+)\s*\]", dims_raw):
            dv = _parse_dim_expr(dm.group(1), env)
            if dv and dv > 0:
                dims.append(dv)
        results.append((tname, mname, dims))
    return results


def _parse_reg_class(
    cr: _ClassRaw,
    sm: Any,
    classes: dict[str, _ClassRaw],
    bag: DiagnosticBag,
    import_chain: list[SourceLoc],
) -> _RegInfo:
    chain = _inheritance_chain(cr.name, classes)
    ri = _RegInfo(name=cr.name, line=cr.line, src_file=cr.src_file, desc=cr.desc)

    merged_params: dict[str, int] = {}
    member_dims: dict[str, list[int]] = {}
    member_descs: dict[str, str] = {}

    for anc in chain:
        merged_params.update(anc.params)
        for item in anc.node.items:
            if type(item).__name__ == "ClassPropertyDeclarationSyntax":
                comment = _extract_leading_comment(item.getFirstToken())
                for tname, mname, dims in _parse_member_declarations(str(item), merged_params):
                    if tname == "uvm_reg_field":
                        if comment:
                            member_descs[mname] = comment
                        if dims:
                            member_dims[mname] = dims

        methods = _iter_methods(anc)
        if "new" in methods:
            for st in methods["new"].items:
                txt = _strip_sv_comments(str(st))
                cm = _CALL_RE.match(txt)
                if cm and cm.group(1) == "super.new":
                    pos, named = _split_args(cm.group(2))
                    w_s = named.get("n_bits") or (pos[1] if len(pos) > 1 else None)
                    if w_s:
                        wv = _eval_sv_int(w_s, merged_params)
                        if wv:
                            ri.width = wv
                            ri.has_explicit_width = True

    def run_build_for(target_cr: _ClassRaw) -> None:
        methods = _iter_methods(target_cr)
        if "build" not in methods:
            return

        def on_call(txt: str, env: dict[str, int], line: int, src_file: str, comment: str) -> None:
            if re.match(r"^super\.build(?:\s*\(\s*\))?\s*;?$", txt):
                idx_cur = chain.index(target_cr)
                if idx_cur > 0:
                    run_build_for(chain[idx_cur - 1])
                return
            cm = _CALL_RE.match(txt)
            if not cm:
                return
            callee = _strip_this(cm.group(1))
            if not callee.endswith(".configure"):
                return
            fld_raw = callee[: -len(".configure")]
            fld_name = _resolve_indexed_name(fld_raw, env)
            base_fld = fld_raw.split("[")[0]
            pos, named = _split_args(cm.group(2))
            size_s = named.get("size") or (pos[1] if len(pos) > 1 else "1")
            lsb_s = named.get("lsb_pos") or (pos[2] if len(pos) > 2 else "0")
            acc_s = named.get("access") or (pos[3] if len(pos) > 3 else '"RW"')
            rst_s = named.get("reset") or (pos[5] if len(pos) > 5 else "0")
            has_rst_s = named.get("has_reset") or (pos[6] if len(pos) > 6 else "1")
            size_v = _eval_sv_int(size_s, env)
            if size_v is None or size_v <= 0:
                on_dyn(line, src_file, f"字段 '{fld_name}' 的 size '{size_s}' 无法静态求值，已按 1-bit 兜底。")
                size_v = 1
            lsb_v = _eval_sv_int(lsb_s, env)
            if lsb_v is None or lsb_v < 0:
                on_dyn(line, src_file, f"字段 '{fld_name}' 的 lsb_pos '{lsb_s}' 无法静态求值，已按 0 兜底。")
                lsb_v = 0
            rst_raw_v = _eval_sv_int(rst_s, env, width=size_v)
            if rst_raw_v is None:
                on_dyn(line, src_file, f"字段 '{fld_name}' 的 reset '{rst_s}' 无法静态求值，已按 0 兜底。")
                rst_v = 0
            else:
                rst_v = rst_raw_v & ((1 << size_v) - 1)
            has_rst = (_eval_sv_int(has_rst_s, env) or 0) != 0
            ri.fields.append(
                _FieldInfo(
                    name=fld_name,
                    size=size_v,
                    lsb=lsb_v,
                    access=_strip_quotes(acc_s).upper(),
                    has_reset=has_rst,
                    reset_val=rst_v,
                    line=line,
                    src_file=src_file,
                    desc=comment or member_descs.get(base_fld, ""),
                )
            )

        def on_dyn(line: int, src_file: str, msg: str) -> None:
            bag.warn(
                "W503_RAL_DYNAMIC_BRANCH",
                SourceLoc(file=src_file, row=line, context=f"uvm_reg '{target_cr.name}'"),
                msg,
                hint="该分支将被跳过，请人工核对字段定义。",
                import_chain=import_chain,
            )

        _unroll_statements(
            list(methods["build"].items),
            dict(merged_params),
            member_dims,
            sm,
            target_cr.src_file,
            on_call,
            on_dyn,
        )

    # Run build on self (if self has no build, fall back to nearest ancestor with build)
    for cand in reversed(chain):
        if "build" in _iter_methods(cand):
            run_build_for(cand)
            break

    if not ri.fields:
        bag.warn(
            "W503_RAL_DYNAMIC_BRANCH",
            SourceLoc(file=cr.src_file, row=cr.line, context=f"uvm_reg '{cr.name}'"),
            f"uvm_reg '{cr.name}' 未解析到任何字段，已自动填充 {ri.width}-bit 占位字段防止编译失败。",
            import_chain=import_chain,
        )
        ri.fields.append(
            _FieldInfo(
                name="data",
                size=ri.width,
                lsb=0,
                access="RW",
                has_reset=True,
                reset_val=0,
                line=cr.line,
                src_file=cr.src_file,
                desc="Auto-generated placeholder (0 fields parsed)",
            )
        )

    return ri


def _parse_mem_class(cr: _ClassRaw, classes: dict[str, _ClassRaw]) -> _MemInfo:
    chain = _inheritance_chain(cr.name, classes)
    mi = _MemInfo(name=cr.name, line=cr.line, src_file=cr.src_file, desc=cr.desc)
    merged_params: dict[str, int] = {}
    for anc in chain:
        merged_params.update(anc.params)
        methods = _iter_methods(anc)
        if "new" in methods:
            for st in methods["new"].items:
                txt = _strip_sv_comments(str(st))
                cm = _CALL_RE.match(txt)
                if cm and cm.group(1) == "super.new":
                    pos, named = _split_args(cm.group(2))
                    ent_s = named.get("size") or (pos[1] if len(pos) > 1 else None)
                    bits_s = named.get("n_bits") or (pos[2] if len(pos) > 2 else None)
                    acc_s = named.get("access") or (pos[3] if len(pos) > 3 else None)
                    if ent_s:
                        ev = _eval_sv_int(ent_s, merged_params)
                        if ev:
                            mi.entries = ev
                    if bits_s:
                        bv = _eval_sv_int(bits_s, merged_params)
                        if bv:
                            mi.bits = bv
                    if acc_s:
                        mi.access = _strip_quotes(acc_s).upper()
    return mi


def _parse_block_class(
    cr: _ClassRaw,
    sm: Any,
    classes: dict[str, _ClassRaw],
    bag: DiagnosticBag,
    import_chain: list[SourceLoc],
) -> _BlockInfo:
    chain = _inheritance_chain(cr.name, classes)
    bi = _BlockInfo(name=cr.name, line=cr.line, src_file=cr.src_file, desc=cr.desc)
    merged_params: dict[str, int] = {}
    member_dims: dict[str, list[int]] = {}

    for anc in chain:
        merged_params.update(anc.params)
        for item in anc.node.items:
            if type(item).__name__ == "ClassPropertyDeclarationSyntax":
                comment = _extract_leading_comment(item.getFirstToken())
                for tname, mname, dims in _parse_member_declarations(str(item), merged_params):
                    if tname in classes:
                        if dims:
                            member_dims[mname] = dims
                        bi.members[mname] = _BlockMember(
                            name=mname,
                            type_name=tname,
                            array_dims=dims,
                            desc=comment,
                        )

    def run_build_for(target_cr: _ClassRaw) -> None:
        methods = _iter_methods(target_cr)
        if "build" not in methods:
            return

        def on_call(txt: str, env: dict[str, int], line: int, src_file: str, comment: str) -> None:
            if re.match(r"^super\.build(?:\s*\(\s*\))?\s*;?$", txt):
                idx_cur = chain.index(target_cr)
                if idx_cur > 0:
                    run_build_for(chain[idx_cur - 1])
                return

            am = _ASSIGN_RE.match(txt)
            if am and "create_map(" in am.group(2):
                map_var = _strip_this(am.group(1))
                bi.maps.setdefault(map_var, [])
                if "default_map" not in bi.maps:
                    bi.default_map = map_var
                else:
                    bi.default_map = "default_map"
                return
            if am:
                lhs_var = _strip_this(am.group(1))
                rhs_var = _strip_this(am.group(2).rstrip(";").strip())
                resolved_rhs = _resolve_map_alias(bi, rhs_var)
                if resolved_rhs in bi.maps:
                    bi.map_aliases[lhs_var] = resolved_rhs
                    if lhs_var == "default_map":
                        bi.default_map = resolved_rhs
                    return

            cm = _CALL_RE.match(txt)
            if not cm:
                return
            callee = _strip_this(cm.group(1))
            pos, named = _split_args(cm.group(2))
            if "." not in callee:
                return
            obj_name, meth = callee.rsplit(".", 1)
            obj_name = _resolve_map_alias(bi, _strip_this(obj_name))
            if meth not in ("add_reg", "add_mem", "add_submap"):
                return

            bi.maps.setdefault(obj_name, [])
            if meth in ("add_reg", "add_mem"):
                inst_raw = named.get("rg") if meth == "add_reg" else named.get("mem")
                if not inst_raw:
                    inst_raw = pos[0] if pos else ""
                inst_raw = _strip_this(inst_raw)
                off_raw = named.get("offset") or (pos[1] if len(pos) > 1 else "0")
                acc_raw = named.get("rights") or (pos[2] if len(pos) > 2 else None)
                base_member = inst_raw.split("[")[0].strip()
                inst_name = _resolve_indexed_name(inst_raw, env)
                off_val = _eval_sv_int(off_raw, env)
                if off_val is None:
                    msg = f"{meth} 偏移表达式 '{off_raw}' 无法静态求值"
                    bi.warnings.append(msg)
                    bag.warn(
                        "W503_RAL_DYNAMIC_BRANCH",
                        SourceLoc(file=src_file, row=line, context=cr.name),
                        msg,
                        import_chain=import_chain,
                    )
                    return
                mem_info = bi.members.get(base_member)
                tname = mem_info.type_name if mem_info else base_member
                acc_ovr = _strip_quotes(acc_raw).upper() if acc_raw else None
                if acc_ovr == "RW":
                    acc_ovr = None
                bi.maps[obj_name].append(
                    _MapItem(
                        inst_name=inst_name,
                        type_name=tname,
                        offset=off_val,
                        access_override=acc_ovr,
                        is_mem=(meth == "add_mem"),
                        line=line,
                        src_file=src_file,
                        desc=comment or (mem_info.desc if mem_info else ""),
                    )
                )
            elif meth == "add_submap":
                sm_raw = named.get("child_map") or (pos[0] if pos else "")
                sm_raw = _strip_this(sm_raw)
                off_raw = named.get("offset") or (pos[1] if len(pos) > 1 else "0")
                if "." in sm_raw:
                    inst_raw, child_map_name = sm_raw.rsplit(".", 1)
                else:
                    inst_raw, child_map_name = sm_raw, "default_map"
                base_member = _strip_this(inst_raw).split("[")[0].strip()
                inst_name = _resolve_indexed_name(inst_raw, env)
                off_val = _eval_sv_int(off_raw, env)
                if off_val is None:
                    msg = f"add_submap 偏移表达式 '{off_raw}' 无法静态求值"
                    bi.warnings.append(msg)
                    bag.warn(
                        "W503_RAL_DYNAMIC_BRANCH",
                        SourceLoc(file=src_file, row=line, context=cr.name),
                        msg,
                        import_chain=import_chain,
                    )
                    return
                mem_info = bi.members.get(base_member)
                tname = mem_info.type_name if mem_info else base_member
                bi.maps[obj_name].append(
                    _MapItem(
                        inst_name=inst_name,
                        type_name=tname,
                        offset=off_val,
                        is_submap=True,
                        submap_map_name=child_map_name.strip(),
                        line=line,
                        src_file=src_file,
                        desc=comment or (mem_info.desc if mem_info else ""),
                    )
                )

        def on_dyn(line: int, src_file: str, msg: str) -> None:
            bi.warnings.append(f"Line {line}: {msg}")
            bag.warn(
                "W503_RAL_DYNAMIC_BRANCH",
                SourceLoc(file=src_file, row=line, context=f"uvm_reg_block '{cr.name}'"),
                msg,
                hint="该分支将被跳过，请人工核对生成地址图。",
                import_chain=import_chain,
            )

        _unroll_statements(
            list(methods["build"].items),
            dict(merged_params),
            member_dims,
            sm,
            target_cr.src_file,
            on_call,
            on_dyn,
        )

    for cand in reversed(chain):
        if "build" in _iter_methods(cand):
            run_build_for(cand)
            break

    if not bi.maps.get(bi.default_map) and bi.maps.get("default_map"):
        bi.default_map = "default_map"

    return bi


def _render_ral_rdl(
    top_block_name: str,
    emitted_top_name: str,
    selected_map: str | None,
    regs: dict[str, _RegInfo],
    mems: dict[str, _MemInfo],
    blocks: dict[str, _BlockInfo],
    bag: DiagnosticBag,
    import_chain: list[SourceLoc],
) -> str:
    """Render RAL into a self-contained top addrmap.
    All nested type definitions use a `__t` suffix so `rand ctrl ctrl;` never collides in SystemRDL.
    """
    def_lines: list[str] = []
    emitted_blocks: dict[tuple[str, str | None], str] = {}
    emitted_regs: set[str] = set()
    emitted_mems: set[str] = set()

    def emit_reg(rname: str, access_override: str | None = None, indent: str = "    ") -> str:
        eff_type = f"{rname}__t" if not access_override else f"{rname}__{access_override}__t"
        if eff_type in emitted_regs:
            return eff_type
        emitted_regs.add(eff_type)
        ri = regs[rname]
        max_msb = max((fn.lsb + fn.size - 1 for fn in ri.fields), default=0)
        eff_width = ri.width
        if max_msb >= eff_width:
            eff_width = max(32, 1 << max_msb.bit_length())
        loc_r = SourceLoc(file=ri.src_file, row=ri.line)
        def_lines.append(f"{indent}{format_src_marker(loc_r, f'reg {eff_type}')}")
        def_lines.append(f"{indent}reg {eff_type} {{")
        if ri.desc:
            def_lines.append(f'{indent}    desc = "{escape_rdl_str(ri.desc)}";')
        def_lines.append(f"{indent}    regwidth = {eff_width};")
        for fn in ri.fields:
            eff_acc, props = _resolve_field_props(fn.access, access_override)
            if eff_acc == "RO" and not fn.has_reset:
                props.setdefault("hw", "w")
            msb = fn.lsb + fn.size - 1
            loc_f = SourceLoc(file=fn.src_file, row=fn.line)
            def_lines.append(f"{indent}    {format_src_marker(loc_f, f'field {fn.name}')}")
            def_lines.append(f"{indent}    field {{")
            if fn.desc:
                def_lines.append(f'{indent}        desc = "{escape_rdl_str(fn.desc)}";')
            if eff_acc == "NOACCESS":
                props["sw"] = "r"
                props["hw"] = "na"
                def_lines.append(f"{indent}        // UVM access: NOACCESS (mapped to sw=r; hw=na; for SystemRDL legality)")
            for pk, pv in props.items():
                def_lines.append(f"{indent}        {pk} = {pv};")
            if fn.has_reset:
                def_lines.append(f"{indent}        reset = 0x{fn.reset_val:X};")
            elif eff_acc == "NOACCESS":
                def_lines.append(f"{indent}        reset = 0x0;")
            def_lines.append(f"{indent}    }} {_esc_rdl_ident(fn.name)}[{msb}:{fn.lsb}];")
        def_lines.append(f"{indent}}};")
        def_lines.append("")
        return eff_type

    def emit_mem(mname: str, indent: str = "    ") -> str:
        eff_type = f"{mname}__t"
        if eff_type in emitted_mems:
            return eff_type
        emitted_mems.add(eff_type)
        mi = mems[mname]
        sw = "r" if mi.access == "RO" else ("w" if mi.access == "WO" else "rw")
        loc_m = SourceLoc(file=mi.src_file, row=mi.line)
        def_lines.append(f"{indent}{format_src_marker(loc_m, f'mem {eff_type}')}")
        def_lines.append(f"{indent}mem {eff_type} {{")
        if mi.desc:
            def_lines.append(f'{indent}    desc = "{escape_rdl_str(mi.desc)}";')
        def_lines.append(f"{indent}    mementries = {mi.entries};")
        def_lines.append(f"{indent}    memwidth = {mi.bits};")
        def_lines.append(f"{indent}    sw = {sw};")
        def_lines.append(f"{indent}}};")
        def_lines.append("")
        return eff_type

    def resolve_block_items(bi: _BlockInfo, map_name: str | None) -> list[tuple[dict[str, Any], str]]:
        resolved_req = _resolve_map_alias(bi, map_name) if map_name else None
        chosen_map = resolved_req if (resolved_req and resolved_req in bi.maps) else _resolve_map_alias(bi, bi.default_map)
        if chosen_map not in bi.maps and bi.maps:
            chosen_map = next(iter(bi.maps.keys()))
        items = bi.maps.get(chosen_map, [])
        folded = _fold_array_items(items)
        resolved: list[tuple[dict[str, Any], str]] = []
        for fi in folded:
            tn = fi["type_name"]
            if fi["is_submap"] and tn in blocks:
                sub_t = emit_sub_block(tn, fi.get("submap_map_name"))
                resolved.append((fi, sub_t))
            elif fi["is_mem"] and tn in mems:
                resolved.append((fi, emit_mem(tn)))
            elif tn in regs:
                resolved.append((fi, emit_reg(tn, fi["access_override"])))
            else:
                msg = f"无法解析 RAL 实例 '{fi['inst_name']}' 的类型 '{tn}'，已跳过。"
                bi.warnings.append(msg)
                bag.warn(
                    "W503_RAL_DYNAMIC_BRANCH",
                    SourceLoc(file=fi["src_file"], row=fi["line"], context=bi.name),
                    msg,
                    import_chain=import_chain,
                )
        return resolved

    def emit_sub_block(bname: str, map_name: str | None) -> str:
        bi = blocks[bname]
        eff_map = map_name if (map_name and map_name in bi.maps) else bi.default_map
        key = (bname, eff_map)
        if key in emitted_blocks:
            return emitted_blocks[key]
        rdl_tname = f"{bname}__t" if (not map_name or eff_map == bi.default_map) else f"{bname}__{eff_map}__t"
        emitted_blocks[key] = rdl_tname

        resolved_decls = resolve_block_items(bi, eff_map)
        loc_b = SourceLoc(file=bi.src_file, row=bi.line)
        def_lines.append(f"    {format_src_marker(loc_b, f'addrmap {rdl_tname}')}")
        def_lines.append(f"    addrmap {rdl_tname} {{")
        desc = bi.desc
        if bi.warnings:
            note = "NOTE (W503 dynamic RAL): " + "; ".join(bi.warnings)
            desc = f"{desc}\n\n{note}" if desc else note
        if desc:
            def_lines.append(f'        desc = "{escape_rdl_str(desc)}";')
        for fi, eff_t in resolved_decls:
            stride_s = f" += 0x{fi['stride']:X}" if fi["stride"] is not None else ""
            prefix_s = "external " if fi["is_mem"] else ""
            loc_i = SourceLoc(file=fi["src_file"], row=fi["line"])
            def_lines.append(f"        {format_src_marker(loc_i, fi['inst_name'])}")
            def_lines.append(f"        {prefix_s}{eff_t} {_esc_rdl_ident(fi['inst_name'])} @ 0x{fi['offset']:X}{stride_s};")
        def_lines.append("    };")
        def_lines.append("")
        return rdl_tname

    top_bi = blocks[top_block_name]
    top_resolved = resolve_block_items(top_bi, selected_map)

    out_lines: list[str] = []
    loc_top = SourceLoc(file=top_bi.src_file, row=top_bi.line)
    out_lines.append(format_src_marker(loc_top, f"addrmap {emitted_top_name}"))
    out_lines.append(f"addrmap {emitted_top_name} {{")
    desc = top_bi.desc
    if top_bi.warnings:
        note = "NOTE (W503 dynamic RAL): " + "; ".join(top_bi.warnings)
        desc = f"{desc}\n\n{note}" if desc else note
    if desc:
        out_lines.append(f'    desc = "{escape_rdl_str(desc)}";')
    out_lines.extend(def_lines)
    for fi, eff_t in top_resolved:
        stride_s = f" += 0x{fi['stride']:X}" if fi["stride"] is not None else ""
        prefix_s = "external " if fi["is_mem"] else ""
        loc_i = SourceLoc(file=fi["src_file"], row=fi["line"])
        out_lines.append(f"    {format_src_marker(loc_i, fi['inst_name'])}")
        out_lines.append(f"    {prefix_s}{eff_t} {_esc_rdl_ident(fi['inst_name'])} @ 0x{fi['offset']:X}{stride_s};")
    out_lines.append("};")
    out_lines.append("")
    return "\n".join(out_lines)


def _hash_files(paths: list[Path], incdirs: list[str], defines: list[str], top_name: str | None) -> str:
    hasher = hashlib.sha256()
    for sf in paths:
        if sf.exists():
            hasher.update(str(sf.resolve()).encode("utf-8"))
            hasher.update(sf.read_bytes())
    for inc in incdirs:
        hasher.update(inc.encode("utf-8"))
    for d in defines:
        hasher.update(d.encode("utf-8"))
    if top_name:
        hasher.update(top_name.encode("utf-8"))
    return hasher.hexdigest()[:12]


def import_ral_to_rdl(
    source_path: str | Path,
    *,
    top_name: str | None,
    defines: list[str],
    cache_dir: str | Path,
    loc: SourceLoc,
    import_chain: list[SourceLoc],
    bag: DiagnosticBag,
    source_map: SourceMap,
) -> tuple[Path, str] | None:
    """Parse UVM RAL (.sv/.svh/.f) using pyslang AST and emit cached .rdl."""
    try:
        import pyslang
        from pyslang import parsing, syntax
    except ImportError:
        bag.error(
            "E501_PYSLANG_MISSING",
            loc,
            "Map 表挂载了 UVM RAL 文件，但当前环境未安装 pyslang。",
            hint="请执行: pip install pyslang",
            import_chain=import_chain,
        )
        return None

    src = Path(source_path).resolve()
    if src.suffix.lower() == ".f":
        sv_files, incdirs, file_defs = _parse_filelist(src)
    else:
        sv_files, incdirs, file_defs = [src], [str(src.parent)], []

    all_defs = list(file_defs) + list(defines)

    # Parse TopName as BlockName or BlockName:MapName
    req_block: str | None = None
    req_map: str | None = None
    if top_name:
        if ":" in top_name:
            req_block, req_map = (p.strip() for p in top_name.split(":", 1))
        else:
            req_block = top_name.strip()

    digest = _hash_files(sv_files, incdirs, all_defs, top_name)
    cdir = Path(cache_dir) / "ral"
    meta_path = cdir / f"{digest}.meta.json"

    # Real SHA-256 cache lookup (verifies all included files haven't changed)
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            cached_rdl = Path(meta["rdl_path"])
            deps_ok = cached_rdl.exists()
            for dep_path_s, dep_hash in meta.get("dep_hashes", {}).items():
                dp = Path(dep_path_s)
                if not dp.exists() or hashlib.sha256(dp.read_bytes()).hexdigest() != dep_hash:
                    deps_ok = False
                    break
            if deps_ok:
                rdl_text = cached_rdl.read_text(encoding="utf-8")
                source_map.register_file(cached_rdl, rdl_text, import_chain=import_chain)
                for w_dict in meta.get("warnings", []):
                    bag.warn(
                        w_dict["code"],
                        SourceLoc.model_validate(w_dict["loc"]),
                        w_dict["message"],
                        hint=w_dict.get("hint"),
                        import_chain=import_chain,
                    )
                return cached_rdl, str(meta["top_block_name"])
        except Exception:
            pass

    sm = pyslang.SourceManager()
    for inc in incdirs:
        sm.addUserDirectories(inc)

    pp_opts = parsing.PreprocessorOptions()
    pp_opts.predefines = all_defs
    pp_opts.additionalIncludePaths = incdirs
    pyslang_bag = pyslang.Bag([pp_opts])

    classes: dict[str, _ClassRaw] = {}
    global_params: dict[str, int] = {}
    extern_methods: dict[str, dict[str, Any]] = {}
    trees: list[Any] = []
    local_warn_start = len(bag.items)

    # Parse stub + user files
    stub_tree = syntax.SyntaxTree.fromText(_UVM_STUB, sm, "<uvm_stub>")
    trees.append(stub_tree)
    _collect_ast(stub_tree.root, "<uvm_stub>", sm, classes, global_params, extern_methods)

    for sf in sv_files:
        if not sf.exists():
            bag.error("E405_SOURCE_NOT_FOUND", loc, f"RAL 文件不存在: {sf}", import_chain=import_chain)
            return None
        tree = syntax.SyntaxTree.fromFile(str(sf), sm, pyslang_bag)
        trees.append(tree)
        if tree.diagnostics:
            engine = pyslang.DiagnosticEngine(sm)
            has_err = False
            for diag in tree.diagnostics:
                sev = engine.getSeverity(diag.code, diag.location)
                if sev == pyslang.DiagnosticSeverity.Error or sev == pyslang.DiagnosticSeverity.Fatal:
                    has_err = True
                    line = sm.getLineNumber(diag.location)
                    col = sm.getColumnNumber(diag.location)
                    real_file_raw = sm.getFileName(diag.location)
                    real_file = str(Path(real_file_raw).resolve()) if real_file_raw else str(sf)
                    msg = engine.formatMessage(diag)
                    bag.error(
                        "E502_IMPORT_FAILED",
                        SourceLoc(file=str(real_file), row=line, col=str(col)),
                        f"SV 语法错误: {msg}",
                        import_chain=import_chain,
                    )
            if has_err:
                return None
        _collect_ast(tree.root, str(sf), sm, classes, global_params, extern_methods)

    # Attach out-of-class extern methods to their classes
    for cls_n, meth_map in extern_methods.items():
        if cls_n in classes:
            classes[cls_n].extern_methods.update(meth_map)

    regs: dict[str, _RegInfo] = {}
    mems: dict[str, _MemInfo] = {}
    blocks: dict[str, _BlockInfo] = {}

    for cname, cr in classes.items():
        if cr.src_file == "<uvm_stub>":
            continue
        kind = _classify_inheritance(cname, classes)
        if kind == "uvm_reg":
            regs[cname] = _parse_reg_class(cr, sm, classes, bag, import_chain)
        elif kind == "uvm_mem":
            mems[cname] = _parse_mem_class(cr, classes)
        elif kind == "uvm_reg_block":
            blocks[cname] = _parse_block_class(cr, sm, classes, bag, import_chain)

    if not blocks:
        bag.error(
            "E502_IMPORT_FAILED",
            loc,
            f"RAL '{src.name}' 中未找到任何继承自 uvm_reg_block 的类。",
            import_chain=import_chain,
        )
        return None

    # Determine root block
    if req_block:
        if req_block not in blocks:
            bag.error(
                "E502_IMPORT_FAILED",
                loc,
                f"RAL '{src.name}' 中未找到指定的 uvm_reg_block '{req_block}'。",
                raw_value=top_name,
                hint=f"可选 block: {', '.join(blocks.keys())}。",
                import_chain=import_chain,
            )
            return None
        top_block_name = req_block
    else:
        child_types: set[str] = set()
        for bi in blocks.values():
            for items in bi.maps.values():
                for it in items:
                    if it.is_submap:
                        child_types.add(it.type_name)
        roots = [bn for bn in blocks if bn not in child_types]
        if len(roots) == 1:
            top_block_name = roots[0]
        else:
            bag.error(
                "E502_IMPORT_FAILED",
                loc,
                f"RAL '{src.name}' 存在多个候选根 uvm_reg_block ({', '.join(roots or blocks.keys())})，请在 TopName 列显式指定。",
                hint=f"候选名: {', '.join(roots or blocks.keys())}。",
                import_chain=import_chain,
            )
            return None

    # Validate explicit req_map exists (never silently fall back to default_map)
    if req_map:
        top_bi = blocks[top_block_name]
        resolved_req_map = _resolve_map_alias(top_bi, req_map)
        if resolved_req_map not in top_bi.maps:
            avail = sorted(set(top_bi.maps.keys()) | set(top_bi.map_aliases.keys()))
            bag.error(
                "E502_IMPORT_FAILED",
                loc,
                f"RAL '{top_block_name}' 中未找到指定的 map '{req_map}'。",
                raw_value=top_name,
                hint=f"可选 map: {', '.join(avail)}。" if avail else "该 block 未定义任何 map。",
                import_chain=import_chain,
            )
            return None

    emitted_top_name = f"{top_block_name}__{req_map}" if req_map else top_block_name
    cdir.mkdir(parents=True, exist_ok=True)
    out_rdl = cdir / f"{digest}_{emitted_top_name}.rdl"
    rdl_text = _render_ral_rdl(top_block_name, emitted_top_name, req_map, regs, mems, blocks, bag, import_chain)
    out_rdl.write_text(rdl_text, encoding="utf-8")
    source_map.register_file(out_rdl, rdl_text, import_chain=import_chain)

    # Recursively collect all `include dependency hashes (handles nested .svh includes)
    dep_hashes: dict[str, str] = {}

    def _collect_inc_deps(cur_file: Path) -> None:
        resolved = cur_file.resolve()
        key_s = str(resolved)
        if key_s in dep_hashes or not resolved.exists():
            return
        raw_b = resolved.read_bytes()
        dep_hashes[key_s] = hashlib.sha256(raw_b).hexdigest()
        text = raw_b.decode("utf-8", errors="ignore")
        for inc_m in re.finditer(r'`include\s+"([^"]+)"', text):
            inc_name = inc_m.group(1)
            for idir in [str(resolved.parent)] + incdirs:
                cand = Path(idir) / inc_name
                if cand.exists():
                    _collect_inc_deps(cand)
                    break

    for sf in sv_files:
        _collect_inc_deps(sf)

    new_warnings = [
        {"code": d.code, "loc": d.loc.model_dump(), "message": d.message, "hint": d.hint}
        for d in bag.items[local_warn_start:]
        if d.level == "WARN"
    ]
    meta_path.write_text(
        json.dumps(
            {
                "top_block_name": emitted_top_name,
                "rdl_path": str(out_rdl.resolve()),
                "dep_hashes": dep_hashes,
                "warnings": new_warnings,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    return out_rdl, emitted_top_name
