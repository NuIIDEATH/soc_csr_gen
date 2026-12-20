from __future__ import annotations

import re

from .models import KindSpec, ShadowSpec

RDL_KEYWORDS: frozenset[str] = frozenset(
    {
        "abstract",
        "accesstype",
        "addrmap",
        "addressingtype",
        "alias",
        "all",
        "bit",
        "boolean",
        "bothedge",
        "compact",
        "component",
        "componentwidth",
        "constraint",
        "default",
        "encode",
        "enum",
        "external",
        "false",
        "field",
        "fullalign",
        "hw",
        "inside",
        "internal",
        "level",
        "longint",
        "mem",
        "na",
        "negedge",
        "nonsticky",
        "number",
        "onreadtype",
        "onwritetype",
        "posedge",
        "precedencetype",
        "property",
        "r",
        "rclr",
        "ref",
        "reg",
        "regalign",
        "regfile",
        "rset",
        "ruser",
        "rw",
        "rw1",
        "signal",
        "string",
        "struct",
        "sw",
        "this",
        "true",
        "type",
        "unsigned",
        "w",
        "w1",
        "wclr",
        "woclr",
        "woset",
        "wot",
        "wr",
        "wset",
        "wuser",
        "wzc",
        "wzs",
        "wzt",
    }
)

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_KIND_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)(?:\(([^)]*)\))?$")
_REGNAME_RE = re.compile(
    r"^([A-Za-z_][A-Za-z0-9_]*)((?:\[\s*[^\]]+\s*\])*)(?:\s*\+=\s*([0-9a-zA-Z_]+))?$"
)
_BITS_RANGE_RE = re.compile(r"^\[?\s*(\d+)\s*:\s*(\d+)\s*\]?$")
_BITS_SINGLE_RE = re.compile(r"^\[?\s*(\d+)\s*\]?$")
_VERILOG_LIT_RE = re.compile(r"^(\d+)?'([sS]?[bBoOdDhH])([0-9a-fA-F_]+)$")
_SIZE_RE = re.compile(r"^(0[xX][0-9a-fA-F_]+|\d[\d_]*(?:\.[\d_]+)?)\s*([kKmMgG]?[bB]?)?$")

VALID_BASES = {
    "REG",
    "EXT_REG",
    "INTR",
    "MEM",
    "REGFILE",
    "END_REGFILE",
    "RSVD",
    "SIGNAL",
    "ENUM",
    "INCLUDE",
    "PROP",
    "BIND",
    "SUBMAP",
}


def is_valid_ident(name: str) -> tuple[bool, str | None]:
    if not _IDENT_RE.match(name):
        return False, f"标识符 '{name}' 格式非法，必须匹配 ^[A-Za-z_][A-Za-z0-9_]*$。"
    if name.lower() in RDL_KEYWORDS:
        return False, f"标识符 '{name}' 命中 SystemRDL 2.0 保留关键字。"
    return True, None


def parse_int_literal(text: str) -> int:
    s = text.strip().replace("_", "")
    if not s:
        raise ValueError("数值为空。")
    if s.lower().startswith("0x"):
        return int(s, 16)
    if s.lower().startswith("0b"):
        return int(s, 2)
    if s.lower().startswith("0o"):
        return int(s, 8)
    return int(s, 10)


def parse_kind(raw: str, aliases: dict[str, str] | None = None) -> KindSpec:
    s = raw.strip()
    if not s:
        return KindSpec(base="REG")
    if aliases:
        upper = s.upper()
        if upper in aliases:
            s = aliases[upper]
    m = _KIND_RE.match(s)
    if not m:
        raise ValueError(
            f"无法解析 Kind '{raw}'。合法格式示例: REG, EXT_REG, INTR(raw,en), MEM, REGFILE(external), RSVD(razwi)。"
        )
    base = m.group(1).upper()
    if base not in VALID_BASES:
        raise ValueError(
            f"未知 Kind '{base}'。合法值: {', '.join(sorted(VALID_BASES))}。"
        )
    args_raw = m.group(2)
    args = [a.strip() for a in args_raw.split(",") if a.strip()] if args_raw else []
    if args_raw is not None and not args:
        raise ValueError(f"Kind '{raw}' 的参数括号不能为空。")
    return KindSpec(base=base, args=args)  # type: ignore[arg-type]


def parse_regname(raw: str) -> tuple[str, list[int], int | None]:
    s = raw.strip()
    m = _REGNAME_RE.match(s)
    if not m:
        raise ValueError(
            f"无法解析名称 '{raw}'。合法格式示例: CTRL, CH_CFG[4], CH_CFG[4]+=0x10, GAMMA_LUT[1024]。"
        )
    name = m.group(1)
    dims_raw = m.group(2) or ""
    stride_raw = m.group(3)
    dims: list[int] = []
    for dim_match in re.finditer(r"\[\s*([^\]]+)\s*\]", dims_raw):
        dim_s = dim_match.group(1).strip()
        try:
            d = parse_int_literal(dim_s)
        except ValueError as exc:
            raise ValueError(f"数组维度 '[{dim_s}]' 必须是正整数。") from exc
        if d <= 0:
            raise ValueError(f"数组维度 '[{dim_s}]' 必须大于 0。")
        dims.append(d)
    stride: int | None = None
    if stride_raw:
        if not dims:
            raise ValueError(f"非数组名称 '{name}' 不能指定 +=stride。")
        try:
            stride = parse_size(stride_raw)
        except ValueError as exc:
            raise ValueError(f"步长 '+= {stride_raw}' 非法: {exc}") from exc
        if stride <= 0:
            raise ValueError(f"步长 '+= {stride_raw}' 必须大于 0。")
    return name, dims, stride


def parse_bits(raw: str) -> tuple[int, int]:
    s = raw.strip()
    m = _BITS_RANGE_RE.match(s)
    if m:
        msb = int(m.group(1))
        lsb = int(m.group(2))
        if msb < lsb:
            raise ValueError(f"位域 '{raw}' 高位 ({msb}) 不能小于低位 ({lsb})。")
        return msb, lsb
    m = _BITS_SINGLE_RE.match(s)
    if m:
        bit = int(m.group(1))
        return bit, bit
    raise ValueError(f"无法解析 Bits '{raw}'。合法格式示例: [7:0], 7:0, [0], 0。")


def parse_reset(raw: str) -> tuple[int | None, int | None]:
    """Return (reset_val, declared_literal_width). Returns (None, None) for '-'/'NONE'/'N/A'/'X'."""
    s = raw.strip()
    if not s or s.upper() in ("-", "NONE", "N/A", "X"):
        return None, None
    m = _VERILOG_LIT_RE.match(s)
    if m:
        width_s, base_ch, digits = m.group(1), m.group(2).lower()[-1], m.group(3).replace("_", "")
        lit_width = int(width_s) if width_s else None
        base = {"b": 2, "o": 8, "d": 10, "h": 16}[base_ch]
        try:
            val = int(digits, base)
        except ValueError as exc:
            raise ValueError(f"Verilog 复位字面量 '{raw}' 数字非法。") from exc
        return val, lit_width
    try:
        val = parse_int_literal(s)
    except ValueError as exc:
        raise ValueError(
            f"无法解析 Reset '{raw}'。合法格式示例: 0x0, 12'h100, 1'b0, 0, - 或 NONE。"
        ) from exc
    if val < 0:
        raise ValueError(f"Reset '{raw}' 不能为负数。")
    return val, None


def parse_size(raw: str) -> int:
    s = raw.strip()
    m = _SIZE_RE.match(s)
    if not m:
        raise ValueError(f"无法解析大小 '{raw}'。合法格式示例: 0x100, 4K, 1M, 1G, 64。")
    num_s = m.group(1).replace("_", "")
    suffix = (m.group(2) or "").upper().rstrip("B")
    mult = {"": 1, "K": 1024, "M": 1024**2, "G": 1024**3}[suffix]
    if num_s.lower().startswith("0x"):
        if suffix:
            raise ValueError(f"十六进制大小 '{raw}' 不应再附带单位后缀 '{suffix}'。")
        return int(num_s, 16)
    if "." in num_s:
        val_f = float(num_s) * mult
        if not val_f.is_integer():
            raise ValueError(f"大小 '{raw}' 换算后不是整数字节。")
        return int(val_f)
    return int(num_s, 10) * mult


def parse_offset(raw: str) -> tuple[int | None, int | None]:
    """Return (abs_offset, rel_offset)."""
    s = raw.strip()
    if not s:
        return None, None
    if s.startswith("+"):
        rel = parse_size(s[1:].strip())
        if rel < 0:
            raise ValueError(f"相对偏移 '{raw}' 不能为负数。")
        return None, rel
    abs_val = parse_int_literal(s)
    if abs_val < 0:
        raise ValueError(f"偏移地址 '{raw}' 不能为负数。")
    return abs_val, None


def parse_shadow(raw: str) -> ShadowSpec | None:
    s = raw.strip()
    if not s:
        return None
    spec = ShadowSpec()
    for part in s.split(";"):
        p = part.strip()
        if not p:
            continue
        if ":" in p:
            mode, trig = p.split(":", 1)
            mode = mode.strip().upper()
            trig = trig.strip()
            if not trig:
                raise ValueError(f"Shadow 触发源不能为空: '{raw}'。示例: W:vsync_commit。")
        else:
            mode = p.upper()
            trig = None
        if mode == "W":
            spec.write_buf = True
            spec.write_trigger = trig
        elif mode == "R":
            spec.read_buf = True
            spec.read_trigger = trig
        else:
            raise ValueError(
                f"无法解析 Shadow '{raw}'。合法格式示例: W, R, W:vsync_trig, R:eof_trig, W:t1; R:t2。"
            )
    return spec


def _split_semicolon_quote_aware(raw: str) -> list[str]:
    parts: list[str] = []
    cur: list[str] = []
    in_quote = False
    escaped = False
    for ch in raw:
        if escaped:
            cur.append(ch)
            escaped = False
            continue
        if ch == "\\" and in_quote:
            cur.append(ch)
            escaped = True
            continue
        if ch == '"':
            in_quote = not in_quote
            cur.append(ch)
            continue
        if ch == ";" and not in_quote:
            parts.append("".join(cur))
            cur = []
            continue
        cur.append(ch)
    if in_quote:
        raise ValueError(f"RDL_Props 存在未闭合的双引号: '{raw}'。")
    parts.append("".join(cur))
    return parts


def parse_rdl_props(raw: str) -> tuple[dict[str, str | bool], set[str]]:
    """Parse semicolon-separated RDL properties into (props, unset_keys)."""
    props: dict[str, str | bool] = {}
    unset: set[str] = set()
    if not raw.strip():
        return props, unset
    for part in _split_semicolon_quote_aware(raw):
        p = part.strip()
        if not p:
            continue
        if p.startswith("!"):
            key = p[1:].strip()
            if not key:
                raise ValueError(f"无效的取消属性语法 '{p}'。")
            unset.add(key)
            props.pop(key, None)
        elif "=" in p:
            key, val = p.split("=", 1)
            key = key.strip()
            val = val.strip()
            if not key:
                raise ValueError(f"属性名为空: '{p}'。")
            if val.lower() == "true":
                props[key] = True
            elif val.lower() == "false":
                props[key] = False
            else:
                props[key] = val
            unset.discard(key)
        else:
            props[p] = True
            unset.discard(p)
    return props, unset


def parse_inline_enum(raw: str) -> list[tuple[int, str, str]]:
    """Parse '0:IDLE; 1:RUN; 2:ERR' -> [(0, 'IDLE', ''), ...]."""
    items: list[tuple[int, str, str]] = []
    for part in _split_semicolon_quote_aware(raw):
        p = part.strip()
        if not p:
            continue
        if ":" not in p:
            raise ValueError(f"行内枚举项 '{p}' 缺少冒号。示例: 0:IDLE; 1:RUN; 2:ERR。")
        val_s, name = p.split(":", 1)
        val = parse_int_literal(val_s.strip())
        if val < 0:
            raise ValueError(f"行内枚举值 '{val_s.strip()}' 不能为负数。")
        name = name.strip()
        ok, err = is_valid_ident(name)
        if not ok:
            raise ValueError(err or f"非法枚举名 '{name}'")
        items.append((val, name, ""))
    if not items:
        raise ValueError(f"行内枚举 '{raw}' 为空。")
    return items
