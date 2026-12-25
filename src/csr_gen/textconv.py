"""Deterministic plain-text Excel renderer for Git diff textconv integration."""

from __future__ import annotations

from pathlib import Path

from openpyxl.utils import column_index_from_string
from openpyxl.worksheet.formula import ArrayFormula

from .loader import _norm_cell, _sheet_has_type_directive, load_workbook_checked


def _clean_cell(val: str) -> str:
    return val.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n")


def _cell_text(ws_val, ws_frm, r: int, c: int, masked_coords: set[tuple[int, int]]) -> str:
    if (r, c) in masked_coords:
        return ""
    v = ws_val.cell(r, c).value
    if v is not None:
        return _clean_cell(_norm_cell(v))
    f = ws_frm.cell(r, c).value
    if isinstance(f, ArrayFormula) and f.text:
        return _clean_cell(str(f.text).strip())
    if isinstance(f, str) and f.startswith("="):
        return _clean_cell(f.strip())
    return ""


def _masked_merged_coords(ws) -> set[tuple[int, int]]:
    masked: set[tuple[int, int]] = set()
    for rng in ws.merged_cells.ranges:
        for r in range(rng.min_row, rng.max_row + 1):
            for c in range(rng.min_col, rng.max_col + 1):
                if r != rng.min_row or c != rng.min_col:
                    masked.add((r, c))
    return masked


def _visible_cols(ws, max_col: int) -> list[int]:
    hidden: set[int] = set()
    for key, dim in ws.column_dimensions.items():
        if not dim.hidden:
            continue
        c_min = dim.min
        c_max = dim.max
        if c_min is None or c_max is None:
            try:
                idx = column_index_from_string(str(key))
                c_min = idx if c_min is None else c_min
                c_max = idx if c_max is None else c_max
            except ValueError:
                continue
        for c in range(max(1, int(c_min)), min(max_col, int(c_max)) + 1):
            hidden.add(c)
    return [c for c in range(1, max_col + 1) if c not in hidden]


def _render_worksheet(ws_val, ws_frm) -> str:
    masked = _masked_merged_coords(ws_val)
    max_r = ws_val.max_row or 0
    max_c = min(ws_val.max_column or 0, 26)
    vis_cols = _visible_cols(ws_val, max_c)

    # Locate CSR header row (Col A == 'kind', case-insensitive) and @ directives above it
    header_row = 0
    directives: dict[str, tuple[str, str]] = {}
    for r in range(1, min(max_r, 30) + 1):
        a = _cell_text(ws_val, ws_frm, r, 1, masked)
        if a.startswith("@"):
            b = _cell_text(ws_val, ws_frm, r, 2, masked)
            c = _cell_text(ws_val, ws_frm, r, 3, masked)
            directives[a.lower()] = (b, c)
        elif a.lower() == "kind":
            header_row = r
            break

    lines: list[str] = []
    if header_row > 0:
        for key in sorted(directives.keys()):
            b_s, c_s = directives[key]
            lines.append(f"{key} | {b_s} | {c_s}" if c_s else f"{key} | {b_s}")

        # Render header row and all data rows across visible columns (skipping hidden helper columns)
        hdr_vals = [_cell_text(ws_val, ws_frm, header_row, c, masked) for c in vis_cols]
        while hdr_vals and hdr_vals[-1] == "":
            hdr_vals.pop()
        if hdr_vals:
            lines.append(" | ".join(hdr_vals))

        for r in range(header_row + 1, max_r + 1):
            vals = [_cell_text(ws_val, ws_frm, r, c, masked) for c in vis_cols]
            while vals and vals[-1] == "":
                vals.pop()
            if vals:
                lines.append(" | ".join(vals))
        return "\n".join(lines)

    # Raw fallback for non-CSR / draft sheets (skips hidden columns & masked merged cells)
    for r in range(1, max_r + 1):
        vals = [_cell_text(ws_val, ws_frm, r, c, masked) for c in vis_cols]
        while vals and vals[-1] == "":
            vals.pop()
        if vals:
            lines.append(" | ".join(vals))
    return "\n".join(lines)


def format_xlsx_textconv(xlsx_path: str | Path, *, sheet_name: str | None = None) -> str:
    """Render an .xlsx workbook to deterministic plain text suitable for `git diff` textconv."""
    path = Path(xlsx_path)
    if not path.is_file():
        raise FileNotFoundError(f"Workbook not found: {path}")

    wb_val = load_workbook_checked(path, data_only=True)
    wb_frm = load_workbook_checked(path, data_only=False)
    try:
        visible = [ws for ws in wb_val.worksheets if ws.sheet_state == "visible"]
        if not visible:
            raise ValueError(f"No visible worksheets in {path}")
        if sheet_name:
            if sheet_name not in wb_val.sheetnames:
                raise ValueError(f"Sheet '{sheet_name}' not found in {path} (available: {', '.join(wb_val.sheetnames)})")
            target_names = [sheet_name]
        else:
            typed = [ws.title for ws in visible if _sheet_has_type_directive(ws)]
            target_names = typed if typed else [ws.title for ws in visible]

        blocks: list[str] = []
        multi = len(target_names) > 1
        for name in target_names:
            body = _render_worksheet(wb_val[name], wb_frm[name])
            blocks.append(f"=== Sheet: {name} ===\n{body}" if multi else body)
    finally:
        wb_val.close()
        wb_frm.close()
    return "\n\n".join(blocks) + "\n"
