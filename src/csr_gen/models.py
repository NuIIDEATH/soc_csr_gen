from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from .diagnostics import SourceLoc


class KindSpec(BaseModel):
    base: Literal[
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
    ]
    args: list[str] = Field(default_factory=list)


class ShadowSpec(BaseModel):
    write_buf: bool = False
    write_trigger: str | None = None
    read_buf: bool = False
    read_trigger: str | None = None


class FieldNode(BaseModel):
    loc: SourceLoc
    cell_locs: dict[str, SourceLoc] = Field(default_factory=dict)
    name: str
    msb: int
    lsb: int
    access: str
    reset_raw: str | None = None
    reset_val: int | None = None
    reset_lit_width: int | None = None
    enum_ref: str | None = None
    rdl_props: dict[str, str | bool] = Field(default_factory=dict)
    unset_props: set[str] = Field(default_factory=set)
    intr_mod: str | None = None
    desc: str = ""
    is_reserved: bool = False
    origin: Literal["user", "intr", "razwi"] = "user"
    lifted_resetsignal: str | None = None
    # Internal raw props parsed from RDL_Props before merge
    raw_props: dict[str, str | bool] = Field(default_factory=dict)
    raw_unset: set[str] = Field(default_factory=set)
    raw_prop_ops: list[tuple[str, str, str | bool | None]] = Field(default_factory=list)


class RegNode(BaseModel):
    loc: SourceLoc
    cell_locs: dict[str, SourceLoc] = Field(default_factory=dict)
    name: str
    external: bool = False
    offset: int | None = None
    rel_offset: int | None = None
    array_dims: list[int] = Field(default_factory=list)
    stride: int | None = None
    regwidth: int | None = None
    accesswidth: int | None = None
    shadow: ShadowSpec | None = None
    lifted_wbuffer_trigger: str | None = None
    lifted_rbuffer_trigger: str | None = None
    rdl_props: dict[str, str | bool] = Field(default_factory=dict)
    unset_props: set[str] = Field(default_factory=set)
    raw_props: dict[str, str | bool] = Field(default_factory=dict)
    raw_unset: set[str] = Field(default_factory=set)
    raw_prop_ops: list[tuple[str, str, str | bool | None]] = Field(default_factory=list)
    fields: list[FieldNode] = Field(default_factory=list)
    desc: str = ""
    computed_offset: int | None = None
    computed_size: int | None = None


class IntrGroupNode(BaseModel):
    loc: SourceLoc
    cell_locs: dict[str, SourceLoc] = Field(default_factory=dict)
    name: str
    components: list[str]
    offset: int | None = None
    rel_offset: int | None = None
    stride: int | None = None
    suffix_list: list[str] | None = None
    rdl_props: dict[str, str | bool] = Field(default_factory=dict)
    unset_props: set[str] = Field(default_factory=set)
    raw_prop_ops: list[tuple[str, str, str | bool | None]] = Field(default_factory=list)
    events: list[FieldNode] = Field(default_factory=list)
    desc: str = ""


class MemNode(BaseModel):
    loc: SourceLoc
    cell_locs: dict[str, SourceLoc] = Field(default_factory=dict)
    name: str
    entries: int
    memwidth: int
    sw_access: str
    offset: int | None = None
    rel_offset: int | None = None
    rdl_props: dict[str, str | bool] = Field(default_factory=dict)
    desc: str = ""
    computed_offset: int | None = None
    computed_size: int | None = None


class RsvdNode(BaseModel):
    loc: SourceLoc
    cell_locs: dict[str, SourceLoc] = Field(default_factory=dict)
    name: str
    mode: Literal["gap", "razwi", "blackbox"] = "gap"
    size_bytes: int
    offset: int | None = None
    rel_offset: int | None = None
    desc: str = ""
    computed_offset: int | None = None
    computed_size: int | None = None


class SignalNode(BaseModel):
    loc: SourceLoc
    name: str
    props: dict[str, str | bool] = Field(default_factory=dict)
    desc: str = ""


class EnumItem(BaseModel):
    loc: SourceLoc
    name: str
    value: int
    desc: str = ""


class EnumNode(BaseModel):
    loc: SourceLoc
    name: str
    items: list[EnumItem] = Field(default_factory=list)


class BindNode(BaseModel):
    loc: SourceLoc
    expr: str


class PropNode(BaseModel):
    loc: SourceLoc
    raw: str


class RegFileNode(BaseModel):
    loc: SourceLoc
    cell_locs: dict[str, SourceLoc] = Field(default_factory=dict)
    name: str
    external: bool = False
    offset: int | None = None
    rel_offset: int | None = None
    array_dims: list[int] = Field(default_factory=list)
    stride: int | None = None
    rdl_props: dict[str, str | bool] = Field(default_factory=dict)
    children: list[ScopeItem] = Field(default_factory=list)
    desc: str = ""
    computed_offset: int | None = None
    computed_size: int | None = None


ScopeItem = (
    RegNode
    | IntrGroupNode
    | MemNode
    | RsvdNode
    | RegFileNode
    | SignalNode
    | EnumNode
    | BindNode
    | PropNode
)

RegFileNode.model_rebuild()


class BlockIR(BaseModel):
    loc: SourceLoc
    name: str
    desc: str = ""
    regwidth: int = 32
    reset_name: str | None = "arst_n"
    reset_style: Literal["async_low", "async_high", "sync_low", "sync_high"] = "async_low"
    cpuif: str = "apb4-flat"
    err_if_bad_addr: bool = False
    err_if_bad_rw: bool = False
    parity: bool = False
    endian: Literal["bigendian", "littleendian"] | None = None
    includes: list[tuple[SourceLoc, str]] = Field(default_factory=list)
    children: list[ScopeItem] = Field(default_factory=list)
    used_udps: set[str] = Field(default_factory=set)
    stat_assign_hints: list[str] = Field(default_factory=list)


class MapEntry(BaseModel):
    loc: SourceLoc
    cell_locs: dict[str, SourceLoc] = Field(default_factory=dict)
    kind: Literal["SUBMAP", "RSVD", "MEM"]
    inst_name: str
    array_dims: list[int] = Field(default_factory=list)
    stride: int | None = None
    base_addr: int | None = None
    window_size: int
    source_type: Literal["AUTO", "XLSX", "RDL", "IPXACT", "RAL"] = "AUTO"
    source_path: str | None = None
    top_name: str | None = None
    desc: str = ""


class MapIR(BaseModel):
    loc: SourceLoc
    name: str
    desc: str = ""
    endian: Literal["bigendian", "littleendian"] | None = None
    entries: list[MapEntry] = Field(default_factory=list)
