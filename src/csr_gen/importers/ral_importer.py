from __future__ import annotations

import ast as py_ast
import hashlib
import itertools
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from functools import lru_cache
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

_UVM_PREDEFINES: list[str] = [
    "uvm_object_utils(T)=",
    "uvm_component_utils(T)=",
    "uvm_object_param_utils(T)=",
    "uvm_component_param_utils(T)=",
    "uvm_object_utils_begin(T)=",
    "uvm_object_utils_end=",
    "uvm_register_cb(T,CB)=",
    "uvm_field_int(ARG,FLAG)=",
    "uvm_field_object(ARG,FLAG)=",
]
_RAL_CACHE_VERSION = "v5"

_SV_COMMENT_RE = re.compile(r"//[^\n]*|/\*.*?\*/", re.DOTALL)
_SV_INT_RE = re.compile(r"^(\d+)?'([sS]?[bBoOdDhH])([0-9a-fA-F_]+)$")
_CALL_RE = re.compile(
    r"([A-Za-z_][A-Za-z0-9_]*(?:\s*\[[^\]]*\])*(?:\s*\.\s*[A-Za-z_][A-Za-z0-9_]*(?:\s*\[[^\]]*\])*)*)\s*\((.*)\)\s*;?\s*$",
    re.DOTALL,
)
_ASSIGN_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_.\s\[\]]*?)\s*=\s*(.+)$", re.DOTALL)
_MAX_FOR_ITERS = 65536
_MAX_TOTAL_UNROLL = 100000
_MAX_SHIFT_BITS = 1024

_KNOWN_IGNORED_CALLS = frozenset(
    {
        "create",
        "build",
        "configure",
        "lock_model",
        "reset",
        "set_sequencer",
        "set_hdl_path",
        "set_hdl_path_root",
        "add_hdl_path",
        "add_hdl_path_slice",
        "set_coverage",
        "include_coverage",
        "set_reset",
        "set_compare",
        "set_auto_predict",
        "set_check_on_read",
        "add_callback",
        "print",
        "uvm_report_info",
        "uvm_report_warning",
        "uvm_report_error",
        "uvm_report_fatal",
    }
)


def _strip_sv_comments(text: str) -> str:
    return _SV_COMMENT_RE.sub("", text).strip()


def _norm_dotted(name: str) -> str:
    return re.sub(r"\s*\.\s*", ".", name.strip())


def _safe_rdl_type_ident(raw: str) -> str:
    """Convert SV class/package name to a valid RDL identifier (escaping RDL keywords)."""
    s = raw.replace("::", "__")
    s = re.sub(r"[^A-Za-z0-9_]", "_", s)
    if not s or s[0].isdigit():
        s = f"ral_{s}"
    if s.lower() in RDL_KEYWORDS:
        s = f"ral_{s}"
    return s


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
    s = _norm_dotted(name)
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
    array_dims: list[tuple[int, int]] = field(default_factory=list)
    param_overrides: dict[str, int] = field(default_factory=dict)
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
    param_overrides: dict[str, int] = field(default_factory=dict)
    line: int = 1
    src_file: str = ""
    desc: str = ""


@dataclass
class _BlockInfo:
    name: str
    members: dict[str, _BlockMember] = field(default_factory=dict)
    maps: dict[str, list[_MapItem]] = field(default_factory=dict)
    map_names: dict[str, str] = field(default_factory=dict)
    map_aliases: dict[str, str] = field(default_factory=dict)
    map_n_bytes: dict[str, int] = field(default_factory=dict)
    map_byte_addr: dict[str, bool] = field(default_factory=dict)
    explicit_default_map: str | None = None
    first_created_map: str | None = None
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
    pkg_name: str | None = None
    is_virtual: bool = False
    base_param_args: str | None = None
    desc: str = ""
    params: dict[str, int] = field(default_factory=dict)
    virtual_methods: set[str] = field(default_factory=set)
    param_types: dict[str, str] = field(default_factory=dict)
    param_defaults: dict[str, str | None] = field(default_factory=dict)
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
    raw_text = re.sub(r"/\*.*?\*/", "", resolved_f.read_text(encoding="utf-8"), flags=re.DOTALL)
    for raw_line in raw_text.splitlines():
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
        else:
            fm = re.match(r"^-[fF]\s+(.+)$", line)
            if fm:
                sub = Path(os.path.expandvars(fm.group(1).strip()))
                sub_p = sub if sub.is_absolute() else (base / sub).resolve()
                sf, si, sd = _parse_filelist(sub_p, visited)
                sv_files.extend(sf)
                incdirs.extend(si)
                defines.extend(sd)
                continue
            vm = re.match(r"^-v\s+(.+)$", line)
            if vm:
                p = Path(os.path.expandvars(vm.group(1).strip()))
                sv_files.append(p if p.is_absolute() else (base / p).resolve())
                continue
            ym = re.match(r"^-y\s+(.+)$", line)
            if ym:
                p = Path(os.path.expandvars(ym.group(1).strip()))
                incdirs.append(str(p if p.is_absolute() else (base / p).resolve()))
                continue
            p = Path(os.path.expandvars(line))
            sv_files.append(p if p.is_absolute() else (base / p).resolve())
    return sv_files, incdirs, defines


class _SVInt(int):
    """Keep the declared type when substituting a constant into a later SV expression."""

    width: int
    signed: bool

    def __new__(cls, value: int, width: int, signed: bool) -> _SVInt:
        if not 0 < width <= _MAX_SHIFT_BITS:
            raise ValueError("invalid SV integer width")
        value &= (1 << width) - 1
        if signed and value >= 1 << (width - 1):
            value -= 1 << width
        result = super().__new__(cls, value)
        result.width, result.signed = width, signed
        return result


def _parse_sv_literal_val(width_s: str | None, base_spec: str, digits_s: str) -> int:
    """Parse SV integer literal respecting bit width and signedness (H08)."""
    is_signed = base_spec.lower().startswith("s")
    base_ch = base_spec.lower()[-1]
    base = {"b": 2, "o": 8, "d": 10, "h": 16}[base_ch]
    val = int(digits_s.replace("_", ""), base)
    w = int(width_s) if width_s else (32 if is_signed else None)
    if w is not None and w > 0:
        return _SVInt(val, w, is_signed)
    return val


def _fmt_sv_env_val(v: int) -> str:
    if isinstance(v, _SVInt):
        sign = "s" if v.signed else ""
        return f"({v.width}'{sign}h{v & ((1 << v.width) - 1):X})"
    if -(1 << 31) <= v <= (1 << 31) - 1:
        return f"({v})"
    if v >= 0:
        w = max(64, v.bit_length())
        return f"({w}'h{v:X})"
    w = max(64, (-v).bit_length() + 1)
    return f"(-{w}'sh{(-v):X})"


_SV_LIT_OR_IDENT_RE = re.compile(
    r"((?:\d+)?'[sS]?[bBoOdDhH]\s*[0-9a-fA-F_]+)|((?<![A-Za-z0-9_$])[A-Za-z_][A-Za-z0-9_]*(?:::[A-Za-z_][A-Za-z0-9_]*)*\b)"
)


@lru_cache(maxsize=4096)
def _fold_sv_expression(expr: str) -> int | None:
    """Let slang handle signedness, self-determined widths and SV operators."""
    from pyslang import Diags, ast, syntax

    # Accept only a single numeric expression (wrapped in parens to prevent comma injection).
    if not re.fullmatch(r"[\w\s$'(){}+*/%~^&|<>!=?:,-]+", expr, re.ASCII):
        return None
    if any(int(m) > _MAX_SHIFT_BITS for m in re.findall(r"\b(\d+)'", expr)):
        return None
    tree = syntax.SyntaxTree.fromText(f"module m; localparam V = ({expr}); endmodule")
    if tree.diagnostics:
        return None
    compilation = ast.Compilation()
    compilation.addSyntaxTree(tree)
    sym = compilation.getRoot().topInstances[0].body.find("V")
    if sym is None:
        return None
    value = sym.value.value
    for diag in compilation.getAllDiagnostics():
        if diag.isError():
            return None
        if diag.code == Diags.ShiftCountOverflow and int(diag.args[0].value) > _MAX_SHIFT_BITS:
            return None
    if value is None or getattr(value, "hasUnknown", True):
        return None
    return _SVInt(int(value), value.bitWidth, value.isSigned)


_SIMPLE_ARITH_RE = re.compile(r"^[0-9a-fA-FxX_\s()+*\-<>]+$")
_UNSIGNED_SV_LIT_RE = re.compile(r"(?<!\w)(\d+)?'([hHdDbBoO])([0-9a-fA-F_]+)\b")
_TYPEDEF_CAST_RE = re.compile(r"\b(?:[A-Za-z_]\w*::)*[A-Za-z_]\w*\s*'\s*\(")


def _fast_eval_simple_arith(expr: str) -> int | None:
    """Fast non-negative pure integer arithmetic path (+, -, *, <<, >>) avoiding pyslang Compilation."""
    if "'" in expr:
        narrow_lit = False

        # Convert simple unsigned SV literals (e.g. 32'h100, 'h100) to Python int literals before AST eval.
        # Narrow sized literals (< 32 bits) fall back to pyslang to preserve SV width truncation/wrap semantics.
        def _sv_lit_to_py(m: re.Match[str]) -> str:
            nonlocal narrow_lit
            width_s = m.group(1)
            if width_s is not None and int(width_s) < 32:
                narrow_lit = True
                return m.group(0)
            base_ch = m.group(2).lower()
            digits = m.group(3).replace("_", "")
            base = {"h": 16, "d": 10, "b": 2, "o": 8}[base_ch]
            try:
                return str(int(digits, base))
            except ValueError:
                return m.group(0)

        expr = _UNSIGNED_SV_LIT_RE.sub(_sv_lit_to_py, expr)
        if narrow_lit:
            return None
    if "'" in expr or not _SIMPLE_ARITH_RE.match(expr):
        return None
    try:
        tree = py_ast.parse(expr.replace("_", ""), mode="eval")
    except SyntaxError:
        return None

    def _eval_node(node: py_ast.AST) -> int | None:
        if isinstance(node, py_ast.Expression):
            return _eval_node(node.body)
        if isinstance(node, py_ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
            return node.value if node.value >= 0 else None
        if isinstance(node, py_ast.UnaryOp) and isinstance(node.op, py_ast.UAdd):
            return _eval_node(node.operand)
        if isinstance(node, py_ast.BinOp):
            left = _eval_node(node.left)
            right = _eval_node(node.right)
            if left is None or right is None:
                return None
            res_val: int | None = None
            if isinstance(node.op, py_ast.Add):
                res_val = left + right
            elif isinstance(node.op, py_ast.Sub):
                res_val = (left - right) if left >= right else None
            elif isinstance(node.op, py_ast.Mult):
                res_val = left * right
            elif isinstance(node.op, py_ast.LShift):
                if right < 0 or right > _MAX_SHIFT_BITS:
                    return None
                res_val = left << right
            elif isinstance(node.op, py_ast.RShift):
                if right < 0 or right > _MAX_SHIFT_BITS:
                    return None
                res_val = left >> right
            else:
                return None
            if res_val is None or res_val >= (1 << 31):
                return None
            return res_val
        return None

    result = _eval_node(tree)
    if result is None or result >= (1 << 31):
        return None
    return result


def _eval_sv_int(expr: str, env: dict[str, int], *, width: int | None = None) -> int | None:
    s = _strip_sv_comments(expr)
    if not s or s.startswith('"'):
        return None
    if s in env:
        return env[s]
    if s == "'0":
        return 0
    if s == "'1":
        return ((1 << width) - 1) if width and 0 < width <= _MAX_SHIFT_BITS else 1

    try:
        if re.fullmatch(r"\d[\d_]*", s):
            return int(s.replace("_", ""), 10)
        literal = _SV_INT_RE.fullmatch(s)
        if literal:
            return _parse_sv_literal_val(*literal.groups())
        # UVM typedefs are not present in the standalone expression context.
        s = re.sub(r"\b(?:uvm_pkg::)?uvm_reg_(?:addr|data)_t\s*'\s*\(", "64'(", s)

        def _repl_ident(m: re.Match[str]) -> str:
            if m.group(1) is not None:
                return m.group(1)
            ident = m.group(2)
            if ident in env:
                return _fmt_sv_env_val(env[ident])
            return ident

        s = _SV_LIT_OR_IDENT_RE.sub(_repl_ident, s)
        fast = _fast_eval_simple_arith(s)
        if fast is not None:
            return fast
        res = _fold_sv_expression(s)
        if res is None and _TYPEDEF_CAST_RE.search(s):
            stripped = _TYPEDEF_CAST_RE.sub("(", s)
            res = _fold_sv_expression(stripped)
        return res
    except (ArithmeticError, ValueError, RuntimeError):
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

    if ma == "NOACCESS":
        return "NOACCESS", {"sw": "na"}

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
    existing_names = {it.inst_name for it in items}
    out: list[dict[str, Any]] = []
    i = 0
    while i < len(items):
        it = items[i]
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)_(\d+)$", it.inst_name)
        if m and int(m.group(2)) == 0 and m.group(1) not in existing_names:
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
                    and nxt.param_overrides == it.param_overrides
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
                                "param_overrides": dict(it.param_overrides),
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
                        "param_overrides": dict(grp_it.param_overrides),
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
                "param_overrides": dict(it.param_overrides),
                "line": it.line,
                "src_file": it.src_file,
                "desc": it.desc,
            }
        )
        i += 1
    return out


_INT_WIDTHS = {"byte": 8, "shortint": 16, "int": 32, "integer": 32, "longint": 64, "time": 64,
               "uvm_reg_addr_t": 64, "uvm_reg_data_t": 64, "bit": 1, "logic": 1, "reg": 1}


def _typed_value(expr: str | int, type_text: str, env: dict[str, int]) -> int | None:
    text = _strip_sv_comments(type_text)
    words = text.partition("[")[0].split()
    kind = next((w for w in words if w in _INT_WIDTHS), "")
    width = _INT_WIDTHS.get(kind, 1 if "[" in text else 0)
    for dim in re.findall(r"\[([^\]]+)\]", text):
        bounds = _parse_dim_expr(dim, env)
        if bounds is None:
            return None
        width *= abs(bounds[0] - bounds[1]) + 1
        if width > _MAX_SHIFT_BITS:
            return None
    val = _eval_sv_int(expr, env, width=width) if isinstance(expr, str) else expr
    if val is None or not width:
        return val
    signed = "signed" in words or ("unsigned" not in words and kind in ("byte", "shortint", "int", "integer", "longint"))
    return _SVInt(val, width, signed)


def _parse_param_decl(node: Any, env: dict[str, int]) -> None:
    decl = getattr(node, "parameter", node)
    if type(decl).__name__ != "ParameterDeclarationSyntax":
        return
    for port in decl.declarators:
        if hasattr(port, "name") and port.initializer:
            val = _typed_value(str(port.initializer.expr), str(decl.type), env)
            if val is not None:
                env[port.name.valueText] = val


def _split_top_level_range_colon(ds: str) -> tuple[str, str] | None:
    """Split a range `a : b` on top-level single `:`, ignoring `::` and ternary `? :`."""
    depth = 0
    ternary = 0
    i = 0
    n = len(ds)
    while i < n:
        ch = ds[i]
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif depth == 0:
            if ch == ":" and i + 1 < n and ds[i + 1] == ":":
                i += 2
                continue
            if ch == "?":
                ternary += 1
            elif ch == ":":
                if ternary > 0:
                    ternary -= 1
                else:
                    return ds[:i], ds[i + 1 :]
        i += 1
    return None


def _parse_dim_expr(dim_s: str, env: dict[str, int]) -> tuple[int, int] | None:
    """Return (left, right) inclusive bounds preserving direction (H09)."""
    ds = _strip_sv_comments(dim_s)
    split_r = _split_top_level_range_colon(ds)
    if split_r is not None:
        a, b = split_r
        va = _eval_sv_int(a, env)
        vb = _eval_sv_int(b, env)
        if va is not None and vb is not None:
            return (va, vb)
        return None
    n = _eval_sv_int(ds, env)
    if n is not None and n > 0:
        return (0, n - 1)
    return None


def _dim_range(dim: tuple[int, int]) -> range:
    left, right = dim
    if left <= right:
        return range(left, right + 1)
    return range(left, right - 1, -1)


def _resolve_class_key(type_ref: str, cur_pkg: str | None, classes: dict[str, _ClassRaw]) -> str | None:
    """Resolve a class name (qualified or unqualified) respecting package scope (H10)."""
    ref = type_ref.strip()
    if "::" in ref:
        if ref in classes:
            return ref
        short = ref.rsplit("::", 1)[-1].strip()
        if short in classes:
            return short
        return None
    if cur_pkg:
        q = f"{cur_pkg}::{ref}"
        if q in classes:
            return q
    if ref in classes:
        return ref
    # Fall back to unique package-scoped class if imported via wildcard
    matches = [k for k in classes if k.endswith(f"::{ref}")]
    if len(matches) == 1:
        return matches[0]
    return None


def _collect_ast(
    node: Any,
    src_file: str,
    sm: Any,
    classes: dict[str, _ClassRaw],
    global_params: dict[str, int],
    extern_methods: dict[str, dict[str, Any]],
    *,
    pkg_name: str | None = None,
    pkg_exports: dict[str, dict[str, int]] | None = None,
) -> None:
    if pkg_exports is None:
        pkg_exports = {}
    nt = type(node).__name__
    if (
        nt == "ModuleDeclarationSyntax"
        and hasattr(node, "header")
        and getattr(getattr(node.header, "moduleKeyword", None), "valueText", "") == "package"
    ):
        p_name = node.header.name.valueText
        pkg_params = dict(global_params)
        before_keys = set(pkg_params.keys())
        if hasattr(node, "members"):
            for m in node.members:
                _collect_ast(
                    m, src_file, sm, classes, pkg_params, extern_methods, pkg_name=p_name, pkg_exports=pkg_exports
                )
        # Export package params for `pkg::PARAM` and `import pkg::*;` (R7)
        exported = {k: v for k, v in pkg_params.items() if k not in before_keys or global_params.get(k) != v}
        pkg_exports.setdefault(p_name, {}).update(exported)
        for k, v in exported.items():
            if "::" not in k:
                global_params[f"{p_name}::{k}"] = v
        return
    if nt == "PackageImportDeclarationSyntax":
        imp_txt = _strip_sv_comments(str(node))
        for im in re.finditer(r"([A-Za-z_][A-Za-z0-9_]*)\s*::\s*(\*|[A-Za-z_][A-Za-z0-9_]*)", imp_txt):
            imp_pkg, imp_sym = im.group(1), im.group(2)
            p_map = pkg_exports.get(imp_pkg, {})
            if imp_sym == "*":
                for k, v in p_map.items():
                    if "::" not in k:
                        global_params[k] = v
            elif imp_sym in p_map:
                global_params[imp_sym] = p_map[imp_sym]
        return
    if nt == "ParameterDeclarationStatementSyntax" or nt == "ParameterDeclarationSyntax":
        _parse_param_decl(node, global_params)
        return
    if nt == "FunctionDeclarationSyntax":
        # Check for out-of-class definition `function void my_cls::build();`
        try:
            name_str = _strip_sv_comments(str(node.prototype.name))
            if "::" in name_str:
                cls_n, meth_n = name_str.rsplit("::", 1)
                cls_n = cls_n.split("#", 1)[0].strip()
                qcls = f"{pkg_name}::{cls_n}" if (pkg_name and "::" not in cls_n) else cls_n
                extern_methods.setdefault(qcls, {})[meth_n.strip()] = node
        except Exception:
            pass
        return
    if nt == "ClassDeclarationSyntax":
        name = node.name.valueText
        qname = f"{pkg_name}::{name}" if pkg_name else name
        base_name: str | None = None
        base_param_args: str | None = None
        if node.extendsClause is not None:
            raw_ext = _strip_sv_comments(str(node.extendsClause.baseName)).strip()
            base_part, marker, ext_p = raw_ext.partition("#")
            base_name = base_part.strip()
            if marker:
                ext_p = ext_p.strip()
                if ext_p.startswith("(") and ext_p.endswith(")"):
                    base_param_args = ext_p[1:-1]
        vtok = getattr(node, "virtualOrInterface", None)
        is_virtual = bool(vtok and getattr(vtok, "valueText", "") in ("virtual", "interface"))
        line = sm.getLineNumber(node.sourceRange.start)
        real_file_raw = sm.getFileName(node.sourceRange.start)
        real_file = str(Path(real_file_raw).resolve()) if (real_file_raw and src_file != "<uvm_stub>" and Path(real_file_raw).exists()) else src_file
        desc = _extract_leading_comment(node.getFirstToken())
        defaults: dict[str, str | None] = {}
        param_types: dict[str, str] = {}
        virtual_methods = set()
        for item in node.items:
            item_kind = type(item).__name__
            if item_kind == "ClassMethodDeclarationSyntax" and any(
                q.valueText == "virtual" for q in item.qualifiers
            ):
                proto = getattr(item.declaration, "prototype", item.declaration)
                virtual_methods.add(proto.name.getLastToken().valueText)
            elif item_kind == "ClassMethodPrototypeSyntax" and any(
                q.valueText == "virtual" for q in item.qualifiers
            ):
                proto = getattr(item, "prototype", item)
                if hasattr(proto, "name"):
                    virtual_methods.add(proto.name.getLastToken().valueText)
        if node.parameters is not None:
            for declaration in node.parameters.declarations:
                decl_kind = type(declaration).__name__
                if decl_kind == "TypeParameterDeclarationSyntax":
                    for port in getattr(declaration, "declarators", []):
                        if hasattr(port, "name"):
                            param_types[port.name.valueText] = "type"
                            defaults[port.name.valueText] = None
                    continue
                for port in getattr(declaration, "declarators", []):
                    if hasattr(port, "name"):
                        param_types[port.name.valueText] = str(getattr(declaration, "type", ""))
                        init_node = getattr(port, "initializer", None)
                        defaults[port.name.valueText] = str(init_node.expr) if init_node is not None and hasattr(init_node, "expr") else None
        classes[qname] = _ClassRaw(
            name=qname,
            base_name=base_name,
            node=node,
            src_file=real_file,
            line=line,
            pkg_name=pkg_name,
            is_virtual=is_virtual,
            base_param_args=base_param_args,
            desc=desc,
            params=dict(global_params),
            param_types=param_types,
            virtual_methods=virtual_methods,
            param_defaults=defaults,
        )
        return
    if hasattr(node, "members"):
        for m in node.members:
            _collect_ast(m, src_file, sm, classes, global_params, extern_methods, pkg_name=pkg_name, pkg_exports=pkg_exports)


def _classify_inheritance(name: str, classes: dict[str, _ClassRaw]) -> str | None:
    cur: str | None = name
    visited: set[str] = set()
    while cur and cur not in visited:
        visited.add(cur)
        short = cur.rsplit("::", 1)[-1]
        if short in ("uvm_reg", "uvm_mem", "uvm_reg_block"):
            return short
        cr = classes.get(cur)
        if cr is None or not cr.base_name:
            return None
        nxt = _resolve_class_key(cr.base_name, cr.pkg_name, classes)
        cur = nxt if nxt is not None else cr.base_name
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
        if not cr.base_name:
            break
        nxt = _resolve_class_key(cr.base_name, cr.pkg_name, classes)
        cur = nxt if nxt is not None else cr.base_name
    chain.reverse()
    return chain


def _class_params(chain: list[_ClassRaw], overrides: dict[str, int] | None) -> dict[str, int]:
    """Resolve defaults, parameterized inheritance (`extends base #(ARGS)`), and class localparams (R4)."""
    # Pre-compute per-class parameter overrides passed via child's `extends base #(ARGS)`
    per_cr_overrides: list[dict[str, int]] = [{} for _ in chain]
    if overrides and chain:
        per_cr_overrides[-1] = dict(overrides)

    # First pass from child to parent to propagate `extends base #(ARGS)` downward
    for idx in range(len(chain) - 1, 0, -1):
        child = chain[idx]
        parent = chain[idx - 1]
        if child.base_param_args:
            child_eval_env = dict(child.params)
            for k, expr in child.param_defaults.items():
                arg = per_cr_overrides[idx].get(k, expr)
                if arg is not None:
                    v = _typed_value(arg, child.param_types[k], child_eval_env)
                    if v is not None:
                        child_eval_env[k] = v
            pos_p, named_p = _split_args(child.base_param_args)
            p_names = list(parent.param_defaults)
            for p_i, pexpr in enumerate(pos_p):
                pv = _eval_sv_int(pexpr, child_eval_env)
                if pv is not None and p_i < len(p_names):
                    per_cr_overrides[idx - 1][p_names[p_i]] = pv
            for pk, pexpr in named_p.items():
                pv = _eval_sv_int(pexpr, child_eval_env)
                if pv is not None:
                    per_cr_overrides[idx - 1][pk] = pv

    # Second pass from oldest ancestor to self: class-owned params are NEVER shadowed by child's package params
    class_owned: dict[str, int] = {}
    env: dict[str, int] = {}
    for idx, cr in enumerate(chain):
        # Package/global params from cr only fill keys not already owned by an ancestor class
        for k, v in cr.params.items():
            if k not in class_owned:
                env[k] = v
        ovr = per_cr_overrides[idx]
        for name, expr in cr.param_defaults.items():
            arg = ovr.get(name, expr)
            if arg is not None:
                value = _typed_value(arg, cr.param_types[name], env)
                if value is not None:
                    env[name] = value
                    class_owned[name] = value
        before_local = dict(env)
        for item in cr.node.items:
            if type(item).__name__ == "ClassPropertyDeclarationSyntax":
                _parse_param_decl(item.declaration, env)
        for k, v in env.items():
            if k not in before_local or before_local[k] != v:
                class_owned[k] = v
    return env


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


def _find_helper_method(
    chain: list[_ClassRaw], methods: dict[int, dict[str, Any]], caller: _ClassRaw, name: str,
) -> tuple[_ClassRaw, Any] | None:
    visible = chain[:next(i for i, cr in enumerate(chain) if cr is caller) + 1]
    # Once declared virtual, an override remains virtual without repeating the keyword.
    candidates = chain if any(name in cr.virtual_methods for cr in visible) else visible
    for cr in reversed(candidates):
        if name in methods[id(cr)]:
            return cr, methods[id(cr)][name]
    return None


def _parse_for_header(stmt: Any, env: dict[str, int]) -> tuple[str, int, int, int] | None:
    """Return (var, start, end_exclusive, step) or None."""
    try:
        inits = list(stmt.initializers)
        steps = list(stmt.steps)
        # Reject multi-variable for loops cleanly (R15) so caller emits W503 instead of ignoring 2nd var
        if len(inits) != 1 or len(steps) != 1:
            return None
        init_s = _strip_sv_comments(str(inits[0]))
        im = re.match(
            r"^(?:(?:(?:int|integer|shortint|longint|byte|bit|logic|unsigned|signed)(?:\s*\[\s*[^\]]+\s*\])*)\s+)*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+)$",
            init_s,
        )
        if not im:
            return None
        var, start_s = im.group(1), im.group(2).strip()
        stop_s = _strip_sv_comments(str(stmt.stopExpr))
        stm = re.match(rf"^{re.escape(var)}\s*(<=|<|>=|>)\s*(.+)$", stop_s)
        if not stm:
            return None
        op, end_s = stm.group(1), stm.group(2).strip()
        step_s = _strip_sv_comments(str(steps[0]))
    except Exception:
        return None
    start = _eval_sv_int(start_s, env)
    bound = _eval_sv_int(end_s, env)
    if start is None or bound is None:
        return None
    step: int | None = None
    if re.fullmatch(rf"(?:{re.escape(var)}\s*\+\+|\+\+\s*{re.escape(var)})", step_s):
        step = 1
    elif re.fullmatch(rf"(?:{re.escape(var)}\s*--|--\s*{re.escape(var)})", step_s):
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
    member_dims: dict[str, list[tuple[int, int]]],
    sm: Any,
    src_file: str,
    on_call: Any,
    on_dynamic: Any,
    *,
    budget: list[int] | None = None,
    local_types: dict[str, str] | None = None,
    declared: set[str] | None = None,
) -> None:
    if local_types is None:
        local_types = {}
    if declared is None:
        declared = set()

    def scoped(items: list[Any], bindings: dict[str, int]) -> None:
        inner = {**env, **bindings}
        shadowed = set(bindings)
        _unroll_statements(
            items, inner, member_dims, sm, st_file, on_call, on_dynamic, budget=budget,
            local_types=dict(local_types), declared=shadowed,
        )
        for name in local_types.keys() - shadowed:
            if name in inner:
                env[name] = inner[name]
            else:
                env.pop(name, None)

    if budget is None:
        budget = [0]
    for st in stmts:
        budget[0] += 1
        if budget[0] > _MAX_TOTAL_UNROLL:
            line = sm.getLineNumber(st.sourceRange.start)
            on_dynamic(line, src_file, f"累计语句展开数超出上限 ({_MAX_TOTAL_UNROLL})，已中止剩余展开")
            return
        st_type = type(st).__name__
        line = sm.getLineNumber(st.sourceRange.start)
        st_file_raw = sm.getFileName(st.sourceRange.start)
        st_file = str(Path(st_file_raw).resolve()) if st_file_raw else src_file
        if st_type == "ExpressionStatementSyntax":
            txt_clean = _strip_sv_comments(str(st))
            assignment = re.fullmatch(r"(\w+)\s*([+*/%&|^-]|<<|>>)?=\s*(.+);", txt_clean, re.DOTALL)
            inc = re.fullmatch(r"(?:(\+\+|--)\s*(\w+)|(\w+)\s*(\+\+|--))\s*;", txt_clean)
            if assignment and assignment[1] in local_types:
                name, op, rhs = assignment.groups()
                expr = f"{name} {op} ({rhs})" if op else rhs
            elif inc and (inc[2] or inc[3]) in local_types:
                name = inc[2] or inc[3]
                expr = f"{name} {(inc[1] or inc[4])[0]} 1"
            else:
                if txt_clean:
                    on_call(txt_clean, env, line, st_file, _extract_leading_comment(st.getFirstToken()))
                continue
            val = _typed_value(expr, local_types[name], env)
            if val is None:
                env.pop(name, None)
                on_dynamic(line, st_file, f"无法静态求值的局部变量赋值 {txt_clean}")
            else:
                env[name] = val
        elif st_type == "ParameterDeclarationStatementSyntax":
            _parse_param_decl(st, env)
            declared.update(p.name.valueText for p in st.parameter.declarators if hasattr(p, "name"))
        elif st_type == "DataDeclarationSyntax":
            type_text = _strip_sv_comments(str(st.type))
            for decl in st.declarators:
                if not hasattr(decl, "name"):
                    continue
                name = decl.name.valueText
                declared.add(name)
                env.pop(name, None)
                local_types.pop(name, None)
                if any(w in _INT_WIDTHS for w in type_text.partition("[")[0].split()):
                    local_types[name] = type_text
                if decl.initializer is not None:
                    expr = _strip_sv_comments(str(decl.initializer.expr))
                    val = _typed_value(expr, type_text, env)
                    if val is not None:
                        env[name] = val
                        local_types[name] = type_text
                    else:
                        on_call(f"{name} = {expr};", env, line, st_file, _extract_leading_comment(st.getFirstToken()))
        elif st_type == "BlockStatementSyntax":
            scoped(list(st.items), {})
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
                scoped(body_stmts, {var: idx_val})
                if budget[0] > _MAX_TOTAL_UNROLL:
                    return
        elif st_type == "ForeachLoopStatementSyntax":
            ll_txt = _strip_sv_comments(str(st.loopList))
            fm = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\s*\[\s*([^\]]+)\s*\]", ll_txt)
            if fm and fm.group(1) in member_dims and member_dims[fm.group(1)]:
                arr_name = fm.group(1)
                # R5: Preserve empty slots in `foreach (arr[, j])` so j binds to dims[1], not dims[0]!
                raw_vars = [v.strip() for v in fm.group(2).split(",")]
                dims = member_dims[arr_name]
                active_pairs = [(v_n, dims[k]) for k, v_n in enumerate(raw_vars) if v_n and k < len(dims)]
                if len(raw_vars) <= len(dims) and active_pairs:
                    ranges = [_dim_range(d) for _, d in active_pairs]
                    var_names = [v_n for v_n, _ in active_pairs]
                    for idx_tuple in itertools.product(*ranges):
                        scoped([st.statement], dict(zip(var_names, idx_tuple, strict=True)))
                        if budget[0] > _MAX_TOTAL_UNROLL:
                            return
                else:
                    on_dynamic(line, st_file, f"无法静态展开的 foreach 循环: {_strip_sv_comments(str(st)).splitlines()[0].strip()}")
            else:
                on_dynamic(line, st_file, f"无法静态展开的 foreach 循环: {_strip_sv_comments(str(st)).splitlines()[0].strip()}")
        elif st_type in ("ConditionalStatementSyntax", "CaseStatementSyntax"):
            on_dynamic(line, st_file, f"检测到无法静态求值的动态分支 ({st_type})")


def _resolve_indexed_name(expr: str, env: dict[str, int]) -> tuple[str, bool]:
    """Replace arr[i] -> arr_0 (and negative arr[-1] -> arr_n1) using env. Returns (name, had_unresolved)."""
    s = _strip_this(expr)
    unresolved = False

    def repl(m: re.Match[str]) -> str:
        nonlocal unresolved
        idx_val = _eval_sv_int(m.group(1), env)
        if idx_val is not None:
            return f"_n{abs(idx_val)}" if idx_val < 0 else f"_{idx_val}"
        unresolved = True
        return m.group(0)

    return re.sub(r"\[\s*([^\]]+)\s*\]", repl, s), unresolved


def _parse_member_declarations(
    item: Any,
    env: dict[str, int],
    *,
    cur_pkg: str | None = None,
    classes: dict[str, _ClassRaw] | None = None,
) -> list[tuple[str, str, list[tuple[int, int]], dict[str, int]]]:
    """Use SV declarator boundaries so nested parameter expressions stay intact."""
    decl = item.declaration
    if not hasattr(decl, "declarators") or not hasattr(decl, "type"):
        return []
    type_text = _strip_sv_comments(str(decl.type))
    raw_tname, marker, params = type_text.partition("#")
    raw_tname = raw_tname.strip()
    param_raw = params.strip()[1:-1] if marker else None

    resolved_tname = raw_tname
    if classes is not None:
        rk = _resolve_class_key(raw_tname, cur_pkg, classes)
        if rk is not None:
            resolved_tname = rk

    param_overrides: dict[str, int] = {}
    if param_raw is not None:
        pos_p, named_p = _split_args(param_raw)
        target_cr = classes.get(resolved_tname) if classes else None
        p_names = list(target_cr.param_defaults) if target_cr else []
        for idx, pexpr in enumerate(pos_p):
            pv = _eval_sv_int(pexpr, env)
            if pv is not None and idx < len(p_names):
                param_overrides[p_names[idx]] = pv
        for pk, pexpr in named_p.items():
            pv = _eval_sv_int(pexpr, env)
            if pv is not None:
                param_overrides[pk] = pv

    results: list[tuple[str, str, list[tuple[int, int]], dict[str, int]]] = []
    for member in decl.declarators:
        if not hasattr(member, "dimensions"):
            continue
        dims = []
        for dim in member.dimensions:
            bounds = _parse_dim_expr(_strip_sv_comments(str(dim))[1:-1], env)
            if bounds is not None:
                dims.append(bounds)
        results.append((resolved_tname, member.name.valueText, dims, dict(param_overrides)))
    return results


def _formal_types(method: Any) -> dict[str, str]:
    ports = method.prototype.portList
    if ports is None:
        return {}
    return {p.declarator.name.valueText: str(p.dataType) for p in ports.ports if hasattr(p, "declarator")}


def _bind_helper_args(method: Any, args: str, caller: dict[str, int], params: dict[str, int]) -> dict[str, int] | None:
    """Evaluate actuals in caller scope, defaults in the callee's scope."""
    pos, named = _split_args(args)
    port_list = method.prototype.portList
    ports = [p for p in port_list.ports if hasattr(p, "declarator")] if port_list else []
    if len(pos) > len(ports):
        return None
    frame = dict(params)
    for idx, formal in enumerate(ports):
        port = formal.declarator
        name = port.name.valueText
        if idx < len(pos):
            value = _eval_sv_int(pos[idx], caller)
        elif name in named:
            value = _eval_sv_int(named.pop(name), caller)
        elif port.initializer is not None:
            value = _eval_sv_int(str(port.initializer.expr), frame)
        else:
            return None
        if value is None:
            return None
        bound = _typed_value(value, str(formal.dataType), frame)
        if bound is None:
            return None
        frame[name] = bound
    return None if named else frame


def _parse_reg_class(
    cr: _ClassRaw,
    sm: Any,
    classes: dict[str, _ClassRaw],
    bag: DiagnosticBag,
    import_chain: list[SourceLoc],
    *,
    param_overrides: dict[str, int] | None = None,
) -> _RegInfo:
    chain = _inheritance_chain(cr.name, classes)
    ri = _RegInfo(name=cr.name, line=cr.line, src_file=cr.src_file, desc=cr.desc)

    merged_params = _class_params(chain, param_overrides)
    member_dims: dict[str, list[tuple[int, int]]] = {}
    member_descs: dict[str, str] = {}

    all_methods_by_cr: dict[int, dict[str, Any]] = {}
    for anc in chain:
        for item in anc.node.items:
            if type(item).__name__ == "ClassPropertyDeclarationSyntax":
                comment = _extract_leading_comment(item.getFirstToken())
                for tname, mname, dims, _ in _parse_member_declarations(
                    item, merged_params, cur_pkg=anc.pkg_name, classes=classes
                ):
                    if tname.rsplit("::", 1)[-1] == "uvm_reg_field":
                        if comment:
                            member_descs[mname] = comment
                        if dims:
                            member_dims[mname] = dims

        methods = _iter_methods(anc)
        all_methods_by_cr[id(anc)] = methods
        if "new" in methods:
            for st in methods["new"].items:
                txt = _strip_sv_comments(str(st))
                cm = _CALL_RE.match(txt)
                if cm and _norm_dotted(cm.group(1)) == "super.new":
                    pos, named = _split_args(cm.group(2))
                    w_s = named.get("n_bits") or (pos[1] if len(pos) > 1 else None)
                    if w_s:
                        wv = _eval_sv_int(w_s, merged_params)
                        if wv:
                            ri.width = wv
                            ri.has_explicit_width = True

    call_stack: set[tuple[int, str]] = set()
    budget = [0]

    def run_method_for(
        target_cr: _ClassRaw, method_name: str = "build", frame_env: dict[str, int] | None = None,
    ) -> None:
        methods = all_methods_by_cr.get(id(target_cr), {})
        if method_name not in methods:
            return
        frame = (id(target_cr), method_name)
        if frame in call_stack:
            return
        call_stack.add(frame)

        def on_call(txt: str, env: dict[str, int], line: int, src_file: str, comment: str) -> None:
            # R6: Support `super.<method>(...)` for both `build` and overridden helper methods
            sup_m = re.match(r"^super\s*\.\s*([A-Za-z_][A-Za-z0-9_]*)(?:\s*\((.*)\))?\s*;?$", txt, re.DOTALL)
            if sup_m:
                sup_meth = sup_m.group(1)
                sup_args = sup_m.group(2) or ""
                idx_cur = chain.index(target_cr)
                for anc_cr in reversed(chain[:idx_cur]):
                    anc_methods = all_methods_by_cr.get(id(anc_cr), {})
                    if sup_meth in anc_methods:
                        if sup_meth == "build" and not sup_args.strip():
                            run_method_for(anc_cr, "build")
                        else:
                            bindings = _bind_helper_args(anc_methods[sup_meth], sup_args, env, merged_params)
                            if bindings is None:
                                on_dyn(line, src_file, f"无法静态绑定 super.{sup_meth} 的参数。")
                            else:
                                run_method_for(anc_cr, sup_meth, bindings)
                        break
                return
            cm = _CALL_RE.match(txt)
            if not cm:
                return
            callee = _strip_this(cm.group(1))
            if "." not in callee:
                helper = _find_helper_method(chain, all_methods_by_cr, target_cr, callee)
                if helper is not None:
                    bindings = _bind_helper_args(helper[1], cm.group(2), env, merged_params)
                    if bindings is None:
                        on_dyn(line, src_file, f"无法静态绑定辅助方法 '{callee}' 的参数。")
                    else:
                        run_method_for(helper[0], callee, bindings)
                    return
                if callee not in _KNOWN_IGNORED_CALLS:
                    on_dyn(line, src_file, f"未识别的方法调用 '{callee}()'，无法静态展开其副作用。")
                return
            if not callee.endswith(".configure"):
                meth_tail = callee.rsplit(".", 1)[-1]
                if meth_tail not in _KNOWN_IGNORED_CALLS and "::" not in callee:
                    on_dyn(line, src_file, f"未识别的方法调用 '{callee}()'，无法静态展开。")
                return
            fld_raw = callee[: -len(".configure")]
            fld_name, idx_unres = _resolve_indexed_name(fld_raw, env)
            if idx_unres:
                on_dyn(line, src_file, f"字段 '{fld_raw}' 数组下标无法静态求值，已跳过。")
                return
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
            has_rst_v = _eval_sv_int(has_rst_s, env)
            if has_rst_v is None:
                on_dyn(line, src_file, f"字段 '{fld_name}' 的 has_reset '{has_rst_s}' 无法静态求值，已按 UVM 默认 1 兜底。")
                has_rst = True
            else:
                has_rst = has_rst_v != 0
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

        try:
            _unroll_statements(
                list(methods[method_name].items),
                dict(merged_params) if frame_env is None else frame_env,
                member_dims,
                sm,
                target_cr.src_file,
                on_call,
                on_dyn,
                budget=budget,
                local_types=_formal_types(methods[method_name]),
            )
        finally:
            call_stack.discard(frame)

    # Run build on self (if self has no build, fall back to nearest ancestor with build)
    for cand in reversed(chain):
        if "build" in all_methods_by_cr.get(id(cand), {}):
            run_method_for(cand, "build")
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


def _parse_mem_class(
    cr: _ClassRaw,
    classes: dict[str, _ClassRaw],
    *,
    param_overrides: dict[str, int] | None = None,
) -> _MemInfo:
    chain = _inheritance_chain(cr.name, classes)
    mi = _MemInfo(name=cr.name, line=cr.line, src_file=cr.src_file, desc=cr.desc)
    merged_params = _class_params(chain, param_overrides)
    for anc in chain:
        methods = _iter_methods(anc)
        if "new" in methods:
            for st in methods["new"].items:
                txt = _strip_sv_comments(str(st))
                cm = _CALL_RE.match(txt)
                if cm and _norm_dotted(cm.group(1)) == "super.new":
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
    *,
    param_overrides: dict[str, int] | None = None,
) -> _BlockInfo:
    chain = _inheritance_chain(cr.name, classes)
    bi = _BlockInfo(name=cr.name, line=cr.line, src_file=cr.src_file, desc=cr.desc)
    merged_params = _class_params(chain, param_overrides)
    member_dims: dict[str, list[tuple[int, int]]] = {}

    all_methods_by_cr: dict[int, dict[str, Any]] = {}
    for anc in chain:
        all_methods_by_cr[id(anc)] = _iter_methods(anc)
        for item in anc.node.items:
            if type(item).__name__ == "ClassPropertyDeclarationSyntax":
                comment = _extract_leading_comment(item.getFirstToken())
                for tname, mname, dims, p_ovr in _parse_member_declarations(
                    item, merged_params, cur_pkg=anc.pkg_name, classes=classes
                ):
                    if tname in classes:
                        if dims:
                            member_dims[mname] = dims
                        bi.members[mname] = _BlockMember(
                            name=mname,
                            type_name=tname,
                            array_dims=dims,
                            param_overrides=p_ovr,
                            desc=comment,
                        )

    call_stack: set[tuple[int, str]] = set()
    budget = [0]
    created_map_count = [0]

    def _register_created_map(
        map_var: str, create_args: str, env: dict[str, int], line: int, src_file: str, on_dyn: Any
    ) -> None:
        c_pos, c_named = _split_args(create_args)
        name_s = c_named.get("name") or (c_pos[0] if c_pos else None)
        base_s = c_named.get("base_addr") or (c_pos[1] if len(c_pos) > 1 else None)
        nb_s = c_named.get("n_bytes") or (c_pos[2] if len(c_pos) > 2 else None)
        ba_s = c_named.get("byte_addressing") or (c_pos[4] if len(c_pos) > 4 else None)
        n_bytes_v = 4
        byte_addr_v = True
        if nb_s:
            nb_eval = _eval_sv_int(nb_s, env)
            if nb_eval is not None and nb_eval > 0:
                n_bytes_v = nb_eval
        if ba_s:
            ba_eval = _eval_sv_int(ba_s, env)
            if ba_eval is not None:
                byte_addr_v = ba_eval != 0
        if base_s:
            b_eval = _eval_sv_int(base_s, env)
            if b_eval is not None and b_eval != 0:
                on_dyn(
                    line,
                    src_file,
                    f"create_map('{map_var}') 指定了非零 base_addr (0x{b_eval:X})，Map 挂载时由外部 BaseAddr 定位，忽略内部基址。",
                )

        # R8: Avoid merging two distinct create_map calls assigned to the same variable
        created_map_count[0] += 1
        map_label = _strip_quotes(name_s) if name_s else ""
        # Handles can be reassigned. Saved aliases must retain the original map object.
        slot = f"@map{created_map_count[0]}"
        bi.maps[slot] = []
        bi.map_names[slot] = map_var
        bi.map_aliases[map_var] = slot
        if map_label:
            bi.map_aliases.setdefault(map_label, slot)
        if bi.first_created_map is None:
            bi.first_created_map = slot
            if map_var != "default_map":
                bi.map_aliases["default_map"] = slot
        if map_var == "default_map":
            bi.explicit_default_map = slot
        bi.map_n_bytes[slot] = n_bytes_v
        bi.map_byte_addr[slot] = byte_addr_v

    def run_method_for(
        target_cr: _ClassRaw, method_name: str = "build", frame_env: dict[str, int] | None = None,
    ) -> None:
        methods = all_methods_by_cr.get(id(target_cr), {})
        if method_name not in methods:
            return
        frame = (id(target_cr), method_name)
        if frame in call_stack:
            return
        call_stack.add(frame)

        def on_call(txt: str, env: dict[str, int], line: int, src_file: str, comment: str) -> None:
            # R6: Support `super.<method>(...)` for both `build` and overridden helper methods
            sup_m = re.match(r"^super\s*\.\s*([A-Za-z_][A-Za-z0-9_]*)(?:\s*\((.*)\))?\s*;?$", txt, re.DOTALL)
            if sup_m:
                sup_meth = sup_m.group(1)
                sup_args = sup_m.group(2) or ""
                idx_cur = chain.index(target_cr)
                for anc_cr in reversed(chain[:idx_cur]):
                    anc_methods = all_methods_by_cr.get(id(anc_cr), {})
                    if sup_meth in anc_methods:
                        if sup_meth == "build" and not sup_args.strip():
                            run_method_for(anc_cr, "build")
                        else:
                            bindings = _bind_helper_args(anc_methods[sup_meth], sup_args, env, merged_params)
                            if bindings is None:
                                on_dyn(line, src_file, f"无法静态绑定 super.{sup_meth} 的参数。")
                            else:
                                run_method_for(anc_cr, sup_meth, bindings)
                        break
                return

            am = _ASSIGN_RE.match(txt)
            if am and re.search(r"\bcreate_map\s*\(", am.group(2)):
                map_var, _ = _resolve_indexed_name(_strip_this(am.group(1)), env)
                cm_create = re.search(r"\bcreate_map\s*\((.*)\)", am.group(2), re.DOTALL)
                _register_created_map(map_var, cm_create.group(1) if cm_create else "", env, line, src_file, on_dyn)
                return
            if am:
                lhs_var, _ = _resolve_indexed_name(_strip_this(am.group(1)), env)
                rhs_var, _ = _resolve_indexed_name(_strip_this(am.group(2).rstrip(";").strip()), env)
                resolved_rhs = _resolve_map_alias(bi, rhs_var)
                if resolved_rhs in bi.maps:
                    bi.map_aliases[lhs_var] = resolved_rhs
                    if lhs_var == "default_map":
                        bi.explicit_default_map = resolved_rhs
                    return

            cm = _CALL_RE.match(txt)
            if not cm:
                return
            callee = _strip_this(cm.group(1))
            pos, named = _split_args(cm.group(2))
            if callee == "create_map":
                # R8: Standalone `create_map(...)` sets default_map in UVM
                _register_created_map("default_map", cm.group(2), env, line, src_file, on_dyn)
                return
            if callee == "set_default_map":
                # R17: `set_default_map(m)` updates default_map
                m_arg = named.get("map") or (pos[0] if pos else "")
                if m_arg:
                    m_name, _ = _resolve_indexed_name(_strip_this(m_arg), env)
                    resolved_m = _resolve_map_alias(bi, m_name)
                    if resolved_m in bi.maps:
                        bi.map_aliases["default_map"] = resolved_m
                        bi.explicit_default_map = resolved_m
                return
            if "." not in callee:
                helper = _find_helper_method(chain, all_methods_by_cr, target_cr, callee)
                if helper is not None:
                    bindings = _bind_helper_args(helper[1], cm.group(2), env, merged_params)
                    if bindings is None:
                        on_dyn(line, src_file, f"无法静态绑定辅助方法 '{callee}' 的参数。")
                    else:
                        run_method_for(helper[0], callee, bindings)
                    return
                if callee not in _KNOWN_IGNORED_CALLS:
                    on_dyn(line, src_file, f"未识别的方法调用 '{callee}()'，无法静态展开其地址映射。")
                return
            obj_name, meth = callee.rsplit(".", 1)
            obj_name_resolved, _ = _resolve_indexed_name(obj_name, env)
            obj_name = _resolve_map_alias(bi, obj_name_resolved)
            if meth == "set_base_addr":
                b_arg = named.get("offset") or (pos[0] if pos else "")
                bv = _eval_sv_int(b_arg, env) if b_arg else None
                if bv is None or bv != 0:
                    on_dyn(line, src_file, f"检测到 {callee}({b_arg}) 设置非零内部基址，Map 挂载时由外部 BaseAddr 定位。")
                return
            if meth not in ("add_reg", "add_mem", "add_submap"):
                if meth not in _KNOWN_IGNORED_CALLS and "::" not in callee:
                    on_dyn(line, src_file, f"未识别的方法调用 '{callee}()'，无法静态展开。")
                return

            bi.maps.setdefault(obj_name, [])
            is_byte_addr = bi.map_byte_addr.get(obj_name, True)
            n_bytes_scale = 1 if is_byte_addr else bi.map_n_bytes.get(obj_name, 4)

            if meth in ("add_reg", "add_mem"):
                inst_raw = named.get("rg") if meth == "add_reg" else named.get("mem")
                if not inst_raw:
                    inst_raw = pos[0] if pos else ""
                inst_raw = _strip_this(inst_raw)
                off_raw = named.get("offset") or (pos[1] if len(pos) > 1 else "0")
                acc_raw = named.get("rights") or (pos[2] if len(pos) > 2 else None)
                unmapped_raw = named.get("unmapped") or (pos[3] if len(pos) > 3 else None)
                # H14: skip unmapped registers/memories
                if unmapped_raw is not None:
                    um_val = _eval_sv_int(unmapped_raw, env)
                    if um_val is not None and um_val != 0:
                        return
                base_member = inst_raw.split("[")[0].strip()
                inst_name, idx_unres = _resolve_indexed_name(inst_raw, env)
                if idx_unres:
                    on_dyn(line, src_file, f"{meth} 实例 '{inst_raw}' 的数组下标无法静态求值，已跳过。")
                    return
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
                off_val *= n_bytes_scale
                mem_info = bi.members.get(base_member)
                tname = mem_info.type_name if mem_info else base_member
                p_ovr = dict(mem_info.param_overrides) if mem_info else {}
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
                        param_overrides=p_ovr,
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
                # R16: Support `sub.get_default_map()` and `sub.get_map_by_name("apb")`
                cm_clean = child_map_name.strip()
                if re.fullmatch(r"get_default_map\s*\(\s*\)", cm_clean):
                    cm_clean = "default_map"
                else:
                    gm = re.fullmatch(r"get_map_by_name\s*\((.*)\)", cm_clean, re.DOTALL)
                    if gm:
                        cm_clean = _strip_quotes(gm.group(1))
                base_member = _strip_this(inst_raw).split("[")[0].strip()
                inst_name, idx_unres = _resolve_indexed_name(inst_raw, env)
                if idx_unres:
                    on_dyn(line, src_file, f"add_submap 实例 '{inst_raw}' 的数组下标无法静态求值，已跳过。")
                    return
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
                off_val *= n_bytes_scale
                mem_info = bi.members.get(base_member)
                tname = mem_info.type_name if mem_info else base_member
                p_ovr = dict(mem_info.param_overrides) if mem_info else {}
                bi.maps[obj_name].append(
                    _MapItem(
                        inst_name=inst_name,
                        type_name=tname,
                        offset=off_val,
                        is_submap=True,
                        submap_map_name=cm_clean,
                        param_overrides=p_ovr,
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

        try:
            _unroll_statements(
                list(methods[method_name].items),
                dict(merged_params) if frame_env is None else frame_env,
                member_dims,
                sm,
                target_cr.src_file,
                on_call,
                on_dyn,
                budget=budget,
                local_types=_formal_types(methods[method_name]),
            )
        finally:
            call_stack.discard(frame)

    for cand in reversed(chain):
        if "build" in all_methods_by_cr.get(id(cand), {}):
            run_method_for(cand, "build")
            break

    # H11: explicit default_map takes priority over first_created_map
    chosen_default = bi.explicit_default_map or bi.first_created_map or "default_map"
    bi.default_map = _resolve_map_alias(bi, chosen_default)
    if bi.default_map not in bi.maps and "default_map" in bi.maps:
        bi.default_map = "default_map"

    return bi


def _intersect_mem_access(mem_acc: str, map_acc: str | None) -> str:
    ma = mem_acc.upper()
    ov = map_acc.upper() if map_acc else None
    if not ov or ov == "RW":
        return ma
    if ma == "NOACCESS" or ov == "NOACCESS":
        return "NOACCESS"
    if ma == "RW":
        return ov if ov in ("RO", "WO") else ma
    if ma == ov:
        return ma
    return "NOACCESS"


def _param_suffix(param_overrides: dict[str, int]) -> str:
    if not param_overrides:
        return ""
    parts = [f"{k}_{v}".replace("-", "neg") for k, v in sorted(param_overrides.items())]
    return "__p_" + "_".join(parts)


def _render_ral_rdl(
    top_block_name: str,
    emitted_top_name: str,
    selected_map: str | None,
    regs: dict[str, _RegInfo],
    mems: dict[str, _MemInfo],
    blocks: dict[str, _BlockInfo],
    bag: DiagnosticBag,
    import_chain: list[SourceLoc],
    *,
    classes: dict[str, _ClassRaw] | None = None,
    sm: Any = None,
) -> str | None:
    """Render RAL into a self-contained top addrmap.
    All nested type definitions use a `__t` suffix so `rand ctrl ctrl;` never collides in SystemRDL.
    Returns None if a fatal semantic error (e.g., E502 missing explicit submap) occurred.
    """
    def_lines: list[str] = []
    used_type_names: set[str] = {emitted_top_name}
    emitted_blocks: dict[tuple[str, str, str], str] = {}
    specializations: dict[tuple[str, str], _BlockInfo] = {}
    emitted_regs: dict[tuple[str, str | None, str], str] = {}
    emitted_mems: dict[tuple[str, str, str], str] = {}
    had_fatal = False

    def _alloc_type_name(desired: str) -> str:
        # R9: Guarantee collision-free RDL type names even when `p::a` and `p__a` sanitize identically
        if desired not in used_type_names:
            used_type_names.add(desired)
            return desired
        idx = 2
        while f"{desired}_{idx}" in used_type_names:
            idx += 1
        chosen = f"{desired}_{idx}"
        used_type_names.add(chosen)
        return chosen

    def emit_reg(
        rname: str,
        access_override: str | None = None,
        param_overrides: dict[str, int] | None = None,
        indent: str = "    ",
    ) -> str:
        p_suf = _param_suffix(param_overrides or {})
        reg_key = (rname, access_override, p_suf)
        if reg_key in emitted_regs:
            return emitted_regs[reg_key]
        safe_base = _safe_rdl_type_ident(rname)
        desired = f"{safe_base}{p_suf}__t" if not access_override else f"{safe_base}{p_suf}__{access_override}__t"
        eff_type = _alloc_type_name(desired)
        emitted_regs[reg_key] = eff_type
        if param_overrides and classes and rname in classes and sm is not None:
            ri = _parse_reg_class(classes[rname], sm, classes, bag, import_chain, param_overrides=param_overrides)
        elif rname in regs:
            ri = regs[rname]
        else:
            assert classes is not None and sm is not None
            ri = _parse_reg_class(classes[rname], sm, classes, bag, import_chain)
            regs[rname] = ri
        max_msb = max((fn.lsb + fn.size - 1 for fn in ri.fields), default=0)
        # R10: Ensure emitted regwidth is always a power of 2 >= 8 and >= max_msb + 1
        req_bits = max(8, ri.width, max_msb + 1)
        eff_width = 1 << (req_bits - 1).bit_length()
        loc_r = SourceLoc(file=ri.src_file, row=ri.line)
        def_lines.append(f"{indent}{format_src_marker(loc_r, f'reg {eff_type}')}")
        def_lines.append(f"{indent}reg {eff_type} {{")
        if ri.desc:
            def_lines.append(f'{indent}    desc = "{escape_rdl_str(ri.desc)}";')
        def_lines.append(f"{indent}    regwidth = {eff_width};")
        for fn in ri.fields:
            if fn.access.upper() not in UVM_ACCESS_MAP:
                bag.warn(
                    "W503_RAL_DYNAMIC_BRANCH",
                    SourceLoc(file=fn.src_file, row=fn.line, context=f"uvm_reg '{ri.name}'"),
                    f"字段 '{fn.name}' 使用了非标准 UVM 访问策略 '{fn.access}'，已按 RW 兜底。",
                    import_chain=import_chain,
                )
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
                bag.warn(
                    "W503_RAL_DYNAMIC_BRANCH",
                    SourceLoc(file=fn.src_file, row=fn.line, context=f"uvm_reg '{ri.name}'"),
                    f"字段 '{fn.name}' 有效访问权限为 NOACCESS，SystemRDL 无法表达 sw=na;hw=na，已降级映射为 sw=r;hw=na。",
                    import_chain=import_chain,
                )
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

    def emit_mem(
        mname: str,
        access_override: str | None = None,
        param_overrides: dict[str, int] | None = None,
        indent: str = "    ",
    ) -> str:
        if param_overrides and classes and mname in classes:
            mi = _parse_mem_class(classes[mname], classes, param_overrides=param_overrides)
        elif mname in mems:
            mi = mems[mname]
        else:
            assert classes is not None
            mi = _parse_mem_class(classes[mname], classes)
            mems[mname] = mi
        eff_acc = _intersect_mem_access(mi.access, access_override)
        p_suf = _param_suffix(param_overrides or {})
        mem_key = (mname, eff_acc, p_suf)
        if mem_key in emitted_mems:
            return emitted_mems[mem_key]
        safe_base = _safe_rdl_type_ident(mname)
        desired = f"{safe_base}{p_suf}__{eff_acc}__t" if access_override else f"{safe_base}{p_suf}__t"
        eff_type = _alloc_type_name(desired)
        emitted_mems[mem_key] = eff_type
        if eff_acc == "NOACCESS":
            bag.warn(
                "W503_RAL_DYNAMIC_BRANCH",
                SourceLoc(file=mi.src_file, row=mi.line, context=f"uvm_mem '{mi.name}'"),
                f"存储器 '{mi.name}' 权限交集为 NOACCESS，已按 sw=r 兜底发射。",
                import_chain=import_chain,
            )
            sw = "r"
        else:
            sw = "r" if eff_acc == "RO" else ("w" if eff_acc == "WO" else "rw")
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
        nonlocal had_fatal
        resolved_req = _resolve_map_alias(bi, map_name) if map_name else None
        chosen_map = resolved_req if (resolved_req and resolved_req in bi.maps) else _resolve_map_alias(bi, bi.default_map)
        if chosen_map not in bi.maps and bi.maps:
            chosen_map = next(iter(bi.maps.keys()))
        items = bi.maps.get(chosen_map, [])
        folded = _fold_array_items(items)
        resolved: list[tuple[dict[str, Any], str]] = []
        for fi in folded:
            tn = fi["type_name"]
            p_ovr = fi.get("param_overrides") or {}
            cls_kind = _classify_inheritance(tn, classes) if (classes and tn in classes) else None
            if fi["is_submap"] and (tn in blocks or cls_kind == "uvm_reg_block"):
                sub_t = emit_sub_block(tn, fi.get("submap_map_name"), fi["src_file"], fi["line"], p_ovr)
                if sub_t is None:
                    had_fatal = True
                    continue
                resolved.append((fi, sub_t))
            elif fi["is_mem"] and (tn in mems or cls_kind == "uvm_mem"):
                resolved.append((fi, emit_mem(tn, fi["access_override"], p_ovr)))
            elif tn in regs or cls_kind == "uvm_reg":
                resolved.append((fi, emit_reg(tn, fi["access_override"], p_ovr)))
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

    def emit_sub_block(
        bname: str, map_name: str | None, ref_file: str, ref_line: int, overrides: dict[str, int],
    ) -> str | None:
        suffix = _param_suffix(overrides)
        if overrides and classes and sm is not None:
            spec_key = (bname, suffix)
            if spec_key not in specializations:
                specializations[spec_key] = _parse_block_class(
                    classes[bname], sm, classes, bag, import_chain, param_overrides=overrides,
                )
            bi = specializations[spec_key]
        elif bname in blocks:
            bi = blocks[bname]
        else:
            assert classes is not None and sm is not None
            bi = _parse_block_class(classes[bname], sm, classes, bag, import_chain)
            blocks[bname] = bi
        # H11: Resolve map alias BEFORE checking membership & caching; reject missing explicit submap
        resolved_req = _resolve_map_alias(bi, map_name) if map_name else None
        if map_name and map_name != "default_map" and resolved_req not in bi.maps:
            avail = sorted((set(bi.maps) - set(bi.map_names)) | set(bi.map_aliases))
            bag.error(
                "E502_IMPORT_FAILED",
                SourceLoc(file=ref_file, row=ref_line, context=bname),
                f"子 block '{bname}' 中未找到指定的 submap '{map_name}'。",
                raw_value=map_name,
                hint=f"可选 map: {', '.join(avail)}。" if avail else "该子 block 未定义任何 map。",
                import_chain=import_chain,
            )
            return None
        eff_map = resolved_req if (resolved_req and resolved_req in bi.maps) else _resolve_map_alias(bi, bi.default_map)
        key = (bname, eff_map, suffix)
        if key in emitted_blocks:
            return emitted_blocks[key]
        safe_bname = _safe_rdl_type_ident(bname) + suffix
        desired = (
            f"{safe_bname}__t"
            if (not map_name or eff_map == bi.default_map)
            else f"{safe_bname}__{_safe_rdl_type_ident(bi.map_names.get(eff_map, eff_map))}__t"
        )
        rdl_tname = _alloc_type_name(desired)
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
    if had_fatal:
        return None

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
    """Structured, length-delimited cache key hash including converter version (H15)."""
    file_entries: list[list[str]] = []
    for sf in paths:
        rp = sf.resolve()
        file_entries.append([str(rp), hashlib.sha256(rp.read_bytes()).hexdigest()])
    payload = json.dumps(
        {
            "version": _RAL_CACHE_VERSION,
            "files": file_entries,
            "incdirs": incdirs,
            "defines": defines,
            "top_name": top_name,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


def _atomic_write_text(dest: Path, text: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(dest.parent), prefix=f".{dest.name}.", suffix=".tmp")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        tmp_path.write_text(text, encoding="utf-8")
        os.replace(tmp_path, dest)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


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
        try:
            sv_files, incdirs, file_defs = _parse_filelist(src)
        except (OSError, UnicodeDecodeError) as exc:
            bag.error("E405_SOURCE_NOT_FOUND", loc, f"读取 RAL 文件列表失败: {exc}", import_chain=import_chain)
            return None
    else:
        sv_files, incdirs, file_defs = [src], [str(src.parent)], []

    # H15 & R19: Verify ALL listed SV files exist AND are regular files BEFORE cache lookup
    for sf in sv_files:
        if not sf.is_file():
            bag.error("E405_SOURCE_NOT_FOUND", loc, f"RAL 文件不存在或不是普通文件: {sf}", import_chain=import_chain)
            return None

    all_defs = list(file_defs) + list(defines)

    # Parse TopName as BlockName or BlockName:MapName
    req_block: str | None = None
    req_map: str | None = None
    if top_name:
        parts = re.split(r"(?<!:):(?!:)", top_name, maxsplit=1)
        req_block = parts[0].strip()
        if len(parts) == 2:
            req_map = parts[1].strip()

    digest = _hash_files(sv_files, incdirs, all_defs, top_name)
    cdir = Path(cache_dir) / "ral"
    meta_path = cdir / f"{digest}.meta.json"

    def _snapshot_incdirs(deps: dict[str, str]) -> list[str]:
        # Check the same relative include paths in all search roots, including
        # higher-priority directories that didn't contain the file last time.
        paths = {Path(name) for name in deps}
        roots = {Path(d).resolve() for d in incdirs} | {p.parent for p in paths}
        names = {p.relative_to(root) for p in paths for root in roots if p.is_relative_to(root)}
        return sorted(str(root / name) for root in roots for name in names if (root / name).is_file())

    # Real SHA-256 cache lookup (verifies version, location, mandatory RDL hash, dep hashes, and incdir entries)
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if meta.get("version") != _RAL_CACHE_VERSION:
                raise ValueError("cache version mismatch")
            rdl_file_name = meta.get("rdl_file")
            if isinstance(rdl_file_name, str) and rdl_file_name:
                cached_rdl = (cdir / rdl_file_name).resolve()
            else:
                cached_rdl = Path(meta["rdl_path"]).resolve()
            if not cached_rdl.is_relative_to(cdir.resolve()):
                raise ValueError("cached rdl outside cache_dir")
            expected_sha = meta.get("rdl_sha256")
            if not isinstance(expected_sha, str) or not expected_sha:
                raise ValueError("missing rdl_sha256")
            deps_ok = cached_rdl.is_file() and hashlib.sha256(cached_rdl.read_bytes()).hexdigest() == expected_sha
            if deps_ok and meta.get("incdir_files") != _snapshot_incdirs(meta["dep_hashes"]):
                deps_ok = False
            if deps_ok:
                for dep_path_s, dep_hash in meta.get("dep_hashes", {}).items():
                    dp = Path(dep_path_s)
                    if not dp.is_file() or hashlib.sha256(dp.read_bytes()).hexdigest() != dep_hash:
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
    # M15: Inject default UVM macro predefines before user defines
    user_def_names = {d.split("=", 1)[0].split("(", 1)[0].strip() for d in all_defs}
    eff_predefines = [
        d for d in _UVM_PREDEFINES if d.split("=", 1)[0].split("(", 1)[0].strip() not in user_def_names
    ] + all_defs
    pp_opts.predefines = eff_predefines
    pp_opts.additionalIncludePaths = incdirs
    pyslang_bag = pyslang.Bag([pp_opts])

    classes: dict[str, _ClassRaw] = {}
    global_params: dict[str, int] = {}
    pkg_exports: dict[str, dict[str, int]] = {}
    extern_methods: dict[str, dict[str, Any]] = {}
    trees: list[Any] = []
    local_warn_start = len(bag.items)

    # Parse stub + user files
    stub_tree = syntax.SyntaxTree.fromText(_UVM_STUB, sm, "<uvm_stub>")
    trees.append(stub_tree)
    _collect_ast(stub_tree.root, "<uvm_stub>", sm, classes, global_params, extern_methods, pkg_exports=pkg_exports)

    for sf in sv_files:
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
        _collect_ast(tree.root, str(sf), sm, classes, global_params, extern_methods, pkg_exports=pkg_exports)

    # Attach out-of-class extern methods to their classes
    for cls_n, meth_map in extern_methods.items():
        if cls_n in classes:
            classes[cls_n].extern_methods.update(meth_map)

    # R13: Parse regs/mems lazily on demand during _render_ral_rdl so unused virtual/template classes
    # never emit spurious W503 warnings. Only parse concrete uvm_reg_block classes for root detection.
    regs: dict[str, _RegInfo] = {}
    mems: dict[str, _MemInfo] = {}
    blocks: dict[str, _BlockInfo] = {}
    all_block_names: list[str] = []

    for cname, cr in classes.items():
        if cr.src_file == "<uvm_stub>":
            continue
        if _classify_inheritance(cname, classes) == "uvm_reg_block":
            all_block_names.append(cname)
            if not cr.is_virtual:
                blocks[cname] = _parse_block_class(cr, sm, classes, bag, import_chain)

    if not all_block_names:
        bag.error(
            "E502_IMPORT_FAILED",
            loc,
            f"RAL '{src.name}' 中未找到任何继承自 uvm_reg_block 的类。",
            import_chain=import_chain,
        )
        return None

    # Determine root block (supports both short and pkg::qualified TopName; skips virtual bases)
    if req_block:
        resolved_req_block = _resolve_class_key(req_block, None, classes)
        if resolved_req_block is None or resolved_req_block not in all_block_names:
            bag.error(
                "E502_IMPORT_FAILED",
                loc,
                f"RAL '{src.name}' 中未找到指定的 uvm_reg_block '{req_block}'。",
                raw_value=top_name,
                hint=f"可选 block: {', '.join(blocks.keys() or all_block_names)}。",
                import_chain=import_chain,
            )
            return None
        if resolved_req_block not in blocks:
            blocks[resolved_req_block] = _parse_block_class(
                classes[resolved_req_block], sm, classes, bag, import_chain
            )
        top_block_name = resolved_req_block
    else:
        if not blocks:
            for cname in all_block_names:
                blocks[cname] = _parse_block_class(classes[cname], sm, classes, bag, import_chain)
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
            avail = sorted((set(top_bi.maps) - set(top_bi.map_names)) | set(top_bi.map_aliases))
            bag.error(
                "E502_IMPORT_FAILED",
                loc,
                f"RAL '{top_block_name}' 中未找到指定的 map '{req_map}'。",
                raw_value=top_name,
                hint=f"可选 map: {', '.join(avail)}。" if avail else "该 block 未定义任何 map。",
                import_chain=import_chain,
            )
            return None

    # 4.3: Warn if top block has no parsed maps while defining non-new methods (including inherited & extern)
    top_bi_check = blocks[top_block_name]
    if not top_bi_check.maps:
        other_methods: list[str] = []
        top_cr = classes.get(top_block_name)
        if top_cr is not None:
            cur_cr: _ClassRaw | None = top_cr
            seen_chain: set[str] = set()
            while cur_cr is not None and cur_cr.name not in seen_chain:
                seen_chain.add(cur_cr.name)
                for mname in _iter_methods(cur_cr):
                    if mname and mname != "new" and mname not in other_methods:
                        other_methods.append(mname)
                if cur_cr.base_name:
                    base_key = _resolve_class_key(cur_cr.base_name, cur_cr.pkg_name, classes)
                    cur_cr = classes.get(base_key) if base_key else None
                else:
                    cur_cr = None
        if other_methods:
            bag.warn(
                "W503_RAL_DYNAMIC_BRANCH",
                loc,
                f"顶层 RAL block '{top_block_name}' 未解析到任何 uvm_reg_map（检测到类内方法: {', '.join(other_methods)}）。",
                hint="请确认建表逻辑是否在自定义方法名中调用，或是否需要通过 -D 传入条件编译宏。",
                import_chain=import_chain,
            )

    raw_top = f"{top_block_name}__{req_map}" if req_map else top_block_name
    emitted_top_name = _safe_rdl_type_ident(raw_top)
    cdir.mkdir(parents=True, exist_ok=True)
    out_rdl = cdir / f"{digest}_{emitted_top_name}.rdl"
    rdl_text = _render_ral_rdl(
        top_block_name,
        emitted_top_name,
        req_map,
        regs,
        mems,
        blocks,
        bag,
        import_chain,
        classes=classes,
        sm=sm,
    )
    if rdl_text is None:
        return None
    _atomic_write_text(out_rdl, rdl_text)
    source_map.register_file(out_rdl, rdl_text, import_chain=import_chain)

    # H15: Collect ALL real preprocessed file dependencies directly from pyslang SourceManager!
    dep_hashes: dict[str, str] = {}
    for bid in sm.getAllBuffers():
        try:
            fp_raw = str(sm.getFullPath(bid))
            if fp_raw:
                fp = Path(fp_raw).resolve()
                if fp.is_file():
                    key_s = str(fp)
                    if key_s not in dep_hashes:
                        dep_hashes[key_s] = hashlib.sha256(fp.read_bytes()).hexdigest()
        except Exception:
            continue
    for sf in sv_files:
        rp = sf.resolve()
        if rp.is_file() and str(rp) not in dep_hashes:
            dep_hashes[str(rp)] = hashlib.sha256(rp.read_bytes()).hexdigest()
    if src.is_file() and str(src) not in dep_hashes:
        dep_hashes[str(src)] = hashlib.sha256(src.read_bytes()).hexdigest()

    new_warnings = [
        {"code": d.code, "loc": d.loc.model_dump(), "message": d.message, "hint": d.hint}
        for d in bag.items[local_warn_start:]
        if d.level == "WARN"
    ]
    meta_payload = json.dumps(
        {
            "version": _RAL_CACHE_VERSION,
            "top_block_name": emitted_top_name,
            "rdl_file": out_rdl.name,
            "rdl_path": str(out_rdl.resolve()),
            "rdl_sha256": hashlib.sha256(rdl_text.encode("utf-8")).hexdigest(),
            "dep_hashes": dep_hashes,
            "incdir_files": _snapshot_incdirs(dep_hashes),
            "warnings": new_warnings,
        },
        ensure_ascii=False,
        indent=2,
    )
    _atomic_write_text(meta_path, meta_payload)

    return out_rdl, emitted_top_name
