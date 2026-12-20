from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field
from systemrdl.messages import MessagePrinter, Severity
from systemrdl.source_ref import DetailedFileSourceRef, FileSourceRef, SourceRefBase


class SourceLoc(BaseModel):
    file: str
    sheet: str | None = None
    row: int
    col: str | None = None
    col_name: str | None = None
    context: str | None = None

    def format_short(self) -> str:
        raw = self.file
        p = Path(raw)
        if raw.startswith("<") or not p.parent.name:
            display = p.name or raw
        else:
            try:
                display = p.resolve().relative_to(Path.cwd().resolve()).as_posix()
            except ValueError:
                display = f"{p.parent.name}/{p.name}"
        parts = [display]
        if self.sheet:
            parts.append(f"Sheet '{self.sheet}'")
        parts.append(f"Row {self.row}")
        if self.col:
            col_part = f"Col {self.col}"
            if self.col_name:
                col_part += f" ({self.col_name})"
            parts.append(col_part)
        out = ", ".join(parts)
        if self.context:
            out += f" | {self.context}"
        return out


class Diagnostic(BaseModel):
    level: Literal["ERROR", "WARN", "INFO"]
    code: str
    loc: SourceLoc
    message: str
    raw_value: str | None = None
    hint: str | None = None
    related_loc: SourceLoc | None = None
    import_chain: list[SourceLoc] = Field(default_factory=list)


_COLORS = {
    "ERROR": "\033[1;31m",
    "WARN": "\033[1;33m",
    "INFO": "\033[1;36m",
}
_RESET = "\033[0m"
_DIM = "\033[2m"


class DiagnosticBag:
    def __init__(self) -> None:
        self.items: list[Diagnostic] = []

    def add(self, diag: Diagnostic) -> Diagnostic:
        self.items.append(diag)
        return diag

    def error(
        self,
        code: str,
        loc: SourceLoc,
        message: str,
        *,
        raw_value: str | None = None,
        hint: str | None = None,
        related_loc: SourceLoc | None = None,
        import_chain: list[SourceLoc] | None = None,
    ) -> Diagnostic:
        return self.add(
            Diagnostic(
                level="ERROR",
                code=code,
                loc=loc,
                message=message,
                raw_value=raw_value,
                hint=hint,
                related_loc=related_loc,
                import_chain=list(import_chain or []),
            )
        )

    def warn(
        self,
        code: str,
        loc: SourceLoc,
        message: str,
        *,
        raw_value: str | None = None,
        hint: str | None = None,
        related_loc: SourceLoc | None = None,
        import_chain: list[SourceLoc] | None = None,
    ) -> Diagnostic:
        return self.add(
            Diagnostic(
                level="WARN",
                code=code,
                loc=loc,
                message=message,
                raw_value=raw_value,
                hint=hint,
                related_loc=related_loc,
                import_chain=list(import_chain or []),
            )
        )

    def info(
        self,
        code: str,
        loc: SourceLoc,
        message: str,
        *,
        raw_value: str | None = None,
        hint: str | None = None,
        related_loc: SourceLoc | None = None,
        import_chain: list[SourceLoc] | None = None,
    ) -> Diagnostic:
        return self.add(
            Diagnostic(
                level="INFO",
                code=code,
                loc=loc,
                message=message,
                raw_value=raw_value,
                hint=hint,
                related_loc=related_loc,
                import_chain=list(import_chain or []),
            )
        )

    def extend_with_chain(self, other: DiagnosticBag, chain_prefix: list[SourceLoc]) -> None:
        for d in other.items:
            copied = d.model_copy(deep=True)
            copied.import_chain = list(chain_prefix) + copied.import_chain
            self.items.append(copied)

    @property
    def errors(self) -> list[Diagnostic]:
        return [d for d in self.items if d.level == "ERROR"]

    @property
    def warnings(self) -> list[Diagnostic]:
        return [d for d in self.items if d.level == "WARN"]

    def has_errors(self) -> bool:
        return any(d.level == "ERROR" for d in self.items)

    def has_warnings(self) -> bool:
        return any(d.level == "WARN" for d in self.items)

    def _sorted_items(self) -> list[Diagnostic]:
        level_rank = {"INFO": 0, "WARN": 1, "ERROR": 2}

        def _col_key(col: str | None) -> tuple[int, int | str]:
            if not col:
                return (0, 0)
            if col.isdigit():
                return (0, int(col))
            return (1, col)

        return sorted(
            self.items,
            key=lambda d: (level_rank.get(d.level, 9), d.loc.file, d.loc.row, _col_key(d.loc.col)),
        )

    def format_text(self, *, color: bool | None = None) -> str:
        if color is None:
            color = sys.stderr.isatty()
        ordered = self._sorted_items()
        blocks: list[str] = []
        for d in ordered:
            header = f"[{d.level} {d.code}]"
            if color:
                header = f"{_COLORS.get(d.level, '')}{header}{_RESET}"
            lines = [f"{header} {d.loc.format_short()}"]
            if d.import_chain:
                def _short_chain_file(fp: str) -> str:
                    p = Path(fp)
                    if fp.startswith("<") or not p.parent.name:
                        return p.name or fp
                    try:
                        return p.resolve().relative_to(Path.cwd().resolve()).as_posix()
                    except ValueError:
                        return f"{p.parent.name}/{p.name}"

                chain_str = " -> ".join(
                    f"{_short_chain_file(c.file)} (Row {c.row}" + (f": {c.context}" if c.context else "") + ")"
                    for c in d.import_chain
                )
                lines.append(f"  挂载链: {chain_str}")
            if d.raw_value is not None:
                lines.append(f'  输入值: "{d.raw_value}"')
            lines.append(f"  原因:   {d.message}")
            if d.related_loc is not None:
                lines.append(f"  冲突方: {d.related_loc.format_short()}")
            if d.hint:
                lines.append(f"  建议:   {d.hint}")
            blocks.append("\n".join(lines))
        if blocks and (self.errors or self.warnings):
            blocks.append(f"校验完成: {len(self.errors)} errors, {len(self.warnings)} warnings")
        return "\n\n".join(blocks)

    def format_json(self) -> str:
        ordered = self._sorted_items()
        payload: dict[str, Any] = {
            "error_count": len(self.errors),
            "warning_count": len(self.warnings),
            "diagnostics": [d.model_dump() for d in ordered],
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)


def format_src_marker(loc: SourceLoc, ctx: str | None = None) -> str:
    def _esc(s: str) -> str:
        return s.replace("%", "%25").replace("|", "%7C").replace("\r", " ").replace("\n", " ")

    c = ctx if ctx is not None else (loc.context or "")
    parts = [
        _esc(loc.file),
        _esc(loc.sheet or ""),
        str(loc.row),
        _esc(loc.col or ""),
        _esc(c),
    ]
    return f"{SourceMap.SRC_PREFIX}{'|'.join(parts)}"


class SourceMap:
    """Maps generated (rdl_path, rdl_line) back to original Excel/SV SourceLoc."""

    SRC_PREFIX = "// @src: "

    def __init__(self) -> None:
        self._entries: dict[str, list[tuple[int, SourceLoc]]] = {}
        self._chains: dict[str, list[SourceLoc]] = {}

    def register_file(
        self,
        rdl_path: str | Path,
        rdl_text: str,
        import_chain: list[SourceLoc] | None = None,
    ) -> None:
        key = str(Path(rdl_path).resolve())
        markers: list[tuple[int, SourceLoc]] = []

        def _unesc(s: str) -> str:
            return s.replace("%7C", "|").replace("%25", "%")

        for idx, line in enumerate(rdl_text.splitlines(), start=1):
            stripped = line.lstrip()
            if not stripped.startswith(self.SRC_PREFIX):
                continue
            payload = stripped[len(self.SRC_PREFIX) :].strip()
            parts = payload.split("|", 4)
            if len(parts) < 5:
                continue
            src_file, sheet, row_str, col, context = parts
            try:
                row_num = int(row_str)
            except ValueError:
                row_num = 1
            loc = SourceLoc(
                file=_unesc(src_file),
                sheet=_unesc(sheet) or None,
                row=row_num,
                col=_unesc(col) or None,
                context=_unesc(context) or None,
            )
            markers.append((idx, loc))
        self._entries[key] = markers
        if import_chain is not None:
            self._chains[key] = list(import_chain)

    def merge(self, other: SourceMap) -> None:
        self._entries.update(other._entries)
        self._chains.update(other._chains)

    def resolve(self, rdl_path: str | Path, rdl_line: int) -> tuple[SourceLoc | None, list[SourceLoc]]:
        key = str(Path(rdl_path).resolve())
        markers = self._entries.get(key)
        chain = list(self._chains.get(key, []))
        if not markers:
            return None, chain
        best: SourceLoc | None = None
        for m_line, loc in markers:
            if m_line <= rdl_line:
                best = loc
            else:
                break
        if best is None:
            best = markers[0][1]
        return best, chain


class TraceableMessagePrinter(MessagePrinter):
    """PeakRDL MessagePrinter that maps errors back to source Excel/SV locations."""

    def __init__(self, bag: DiagnosticBag, source_map: SourceMap) -> None:
        super().__init__()
        self.bag = bag
        self.source_map = source_map

    def print_message(self, severity: Severity, text: str, src_ref: SourceRefBase | None) -> None:
        if severity >= Severity.ERROR:
            level: Literal["ERROR", "WARN", "INFO"] = "ERROR"
            code = "E_PEAKRDL"
        elif severity >= Severity.WARNING:
            level = "WARN"
            code = "W_PEAKRDL"
        else:
            level = "INFO"
            code = "I_PEAKRDL"

        loc: SourceLoc | None = None
        chain: list[SourceLoc] = []
        raw_value: str | None = None
        rdl_hint: str | None = None

        if isinstance(src_ref, DetailedFileSourceRef):
            src_ref.derive_coordinates()
            line_num = src_ref.line if src_ref.line is not None else 1
            col_num = (src_ref.line_selection[0] + 1) if src_ref.line_selection is not None else 1
            loc, chain = self.source_map.resolve(src_ref.path, line_num)
            raw_value = src_ref.line_text.strip() if src_ref.line_text is not None else None
            rdl_hint = f"PeakRDL 定位: {Path(src_ref.path).name}:{line_num}:{col_num}"
            if loc is None:
                loc = SourceLoc(
                    file=str(src_ref.path),
                    row=line_num,
                    col=str(col_num),
                )
        elif isinstance(src_ref, FileSourceRef):
            loc, chain = self.source_map.resolve(src_ref.path, 1)
            if loc is None:
                loc = SourceLoc(file=str(src_ref.path), row=1)
        else:
            loc = SourceLoc(file="<peakrdl>", row=1)

        self.bag.add(
            Diagnostic(
                level=level,
                code=code,
                loc=loc,
                message=text,
                raw_value=raw_value,
                hint=rdl_hint,
                import_chain=chain,
            )
        )

    def emit_message(self, lines: list[str]) -> None:  # pragma: no cover - overridden via print_message
        return None
