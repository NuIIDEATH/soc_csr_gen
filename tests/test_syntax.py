from __future__ import annotations

import pytest

from csr_gen.config import load_access_map
from csr_gen.syntax import (
    is_valid_ident,
    parse_bits,
    parse_inline_enum,
    parse_int_literal,
    parse_kind,
    parse_offset,
    parse_rdl_props,
    parse_regname,
    parse_reset,
    parse_shadow,
    parse_size,
)


def test_ident_validation():
    assert is_valid_ident("CTRL")[0]
    assert is_valid_ident("_foo_123")[0]
    assert not is_valid_ident("123abc")[0]
    assert not is_valid_ident("a-b")[0]
    assert not is_valid_ident("reg")[0]
    assert not is_valid_ident("ADDRMAP")[0]
    assert not is_valid_ident("field")[0]


def test_parse_kind_and_aliases():
    cfg = load_access_map()
    assert parse_kind("").base == "REG"
    assert parse_kind("EXT_REG").base == "EXT_REG"
    k = parse_kind("INTR(raw,en,force)", cfg.kind_aliases)
    assert k.base == "INTR" and k.args == ["raw", "en", "force"]
    assert parse_kind("INTR2", cfg.kind_aliases).args == ["raw", "en"]
    assert parse_kind("INTR4", cfg.kind_aliases).args == ["raw", "en", "stat", "force"]
    assert parse_kind("EXT_REGFILE", cfg.kind_aliases).base == "REGFILE"
    assert parse_kind("EXT_REGFILE", cfg.kind_aliases).args == ["external"]
    assert parse_kind("RSVD(razwi)").args == ["razwi"]
    with pytest.raises(ValueError):
        parse_kind("INTR()")
    with pytest.raises(ValueError):
        parse_kind("BOGUS")


def test_parse_regname():
    assert parse_regname("CTRL") == ("CTRL", [], None)
    assert parse_regname("CH_CFG[4]") == ("CH_CFG", [4], None)
    assert parse_regname("CH_CFG[4]+=0x10") == ("CH_CFG", [4], 0x10)
    assert parse_regname("MAT[2][4]+=0x8") == ("MAT", [2, 4], 8)
    assert parse_regname("u_uart[4]+=4K") == ("u_uart", [4], 4096)
    with pytest.raises(ValueError):
        parse_regname("CH[0]")
    with pytest.raises(ValueError):
        parse_regname("BAD-NAME")
    with pytest.raises(ValueError):
        parse_regname("CTRL+=0x10")


def test_parse_bits():
    assert parse_bits("[7:0]") == (7, 0)
    assert parse_bits("7:0") == (7, 0)
    assert parse_bits("[0]") == (0, 0)
    assert parse_bits("31") == (31, 31)
    with pytest.raises(ValueError):
        parse_bits("[3:7]")
    with pytest.raises(ValueError):
        parse_bits("abc")


def test_parse_reset():
    assert parse_reset("0x10") == (0x10, None)
    assert parse_reset("12'h100") == (0x100, 12)
    assert parse_reset("1'b1") == (1, 1)
    assert parse_reset("4'd9") == (9, 4)
    assert parse_reset("-") == (None, None)
    assert parse_reset("NONE") == (None, None)
    assert parse_reset("N/A") == (None, None)
    assert parse_reset("X") == (None, None)
    assert parse_reset("") == (None, None)
    with pytest.raises(ValueError):
        parse_reset("-5")
    with pytest.raises(ValueError):
        parse_reset("xyz")


def test_parse_size_and_offset():
    assert parse_size("0x100") == 0x100
    assert parse_size("4K") == 4096
    assert parse_size("1M") == 1024 * 1024
    assert parse_size("2GB") == 2 * 1024**3
    assert parse_size("64") == 64
    assert parse_size("1_024") == 1024
    assert parse_size("1.5K") == 1536
    with pytest.raises(ValueError):
        parse_size("1.3")
    assert parse_offset("") == (None, None)
    assert parse_offset("0x100") == (0x100, None)
    assert parse_offset("+0x10") == (None, 0x10)
    assert parse_int_literal("0x4000_0000") == 0x40000000
    with pytest.raises(ValueError):
        parse_size("0x10K")
    with pytest.raises(ValueError):
        parse_offset("-0x4")


def test_parse_shadow():
    s = parse_shadow("W:vsync_commit; R:eof_latch")
    assert s is not None
    assert s.write_buf and s.write_trigger == "vsync_commit"
    assert s.read_buf and s.read_trigger == "eof_latch"
    s2 = parse_shadow("W")
    assert s2 is not None and s2.write_buf and s2.write_trigger is None
    with pytest.raises(ValueError):
        parse_shadow("W:")
    with pytest.raises(ValueError):
        parse_shadow("X:foo")


def test_parse_rdl_props_and_inline_enum():
    props, unset = parse_rdl_props('reg:shared; intwidth=8; !paritycheck; desc="a; b"; we=False; hwset=TRUE')
    assert props == {"reg:shared": True, "intwidth": "8", "desc": '"a; b"', "we": False, "hwset": True}
    assert unset == {"paritycheck"}
    # Single quote in Verilog literals must NOT swallow subsequent properties (P0-6)
    vp, vu = parse_rdl_props("reset=4'hA; swmod; incrvalue=4'd2; saturate")
    assert vp == {"reset": "4'hA", "swmod": True, "incrvalue": "4'd2", "saturate": True}
    assert vu == set()
    # Set -> unset -> re-set
    p2, u2 = parse_rdl_props("a=1; !a; a=2")
    assert p2 == {"a": "2"} and u2 == set()
    en = parse_inline_enum("0:IDLE; 1:RUN; 2:ERR")
    assert en == [(0, "IDLE", ""), (1, "RUN", ""), (2, "ERR", "")]
    with pytest.raises(ValueError):
        parse_inline_enum("0_BAD")
    with pytest.raises(ValueError):
        parse_inline_enum("-1:ERR")
    with pytest.raises(ValueError):
        parse_rdl_props('desc="unclosed; swmod')
