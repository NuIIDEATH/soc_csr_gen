from __future__ import annotations

from importlib import resources
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field


class FieldAccessSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    desc: str = ""
    reset_policy: Literal["required", "optional", "forbidden", "zero_only"]
    props: dict[str, str | bool | int] = Field(default_factory=dict)


class IntrEdgeSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    intr_mod: str
    sticky: bool = True


class MemAccessSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sw: str


class AccessMapConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = "1.0"
    field_access: dict[str, FieldAccessSpec] = Field(default_factory=dict)
    intr_edge: dict[str, IntrEdgeSpec] = Field(default_factory=dict)
    mem_access: dict[str, MemAccessSpec] = Field(default_factory=dict)
    kind_aliases: dict[str, str] = Field(default_factory=dict)


_TOP_SECTIONS = frozenset({"field_access", "intr_edge", "mem_access", "kind_aliases"})


def _merge_access_map(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Merge override into base; replace entries wholesale at section.<KEY> level."""
    result = dict(base)
    for key, val in override.items():
        if key in _TOP_SECTIONS and isinstance(result.get(key), dict) and isinstance(val, dict):
            sec = dict(result[key])
            for k2, v2 in val.items():
                sec[str(k2).upper()] = v2
            result[key] = sec
        else:
            result[key] = val
    return result


def _normalize_keys(raw: dict[str, Any]) -> dict[str, Any]:
    out = dict(raw)
    for sec_name in _TOP_SECTIONS:
        sec = out.get(sec_name)
        if isinstance(sec, dict):
            out[sec_name] = {str(k).upper(): v for k, v in sec.items()}
    return out


def load_access_map(override_path: str | Path | None = None) -> AccessMapConfig:
    data_text = resources.files("csr_gen.data").joinpath("access_map.yaml").read_text(encoding="utf-8")
    raw: dict[str, Any] = _normalize_keys(yaml.safe_load(data_text) or {})
    if override_path is not None:
        override_text = Path(override_path).read_text(encoding="utf-8")
        override_raw = yaml.safe_load(override_text)
        if override_raw is None:
            override_raw = {}
        if not isinstance(override_raw, dict):
            raise ValueError(f"Invalid access_map YAML in {override_path}: root must be a mapping")
        raw = _merge_access_map(raw, _normalize_keys(override_raw))
    return AccessMapConfig.model_validate(raw)
