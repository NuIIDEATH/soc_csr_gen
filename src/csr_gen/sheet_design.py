"""Swiss Precision (v2) Excel presentation, 3-column flush header panels, and Guide sheet."""

from __future__ import annotations

from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, NamedStyle, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from .config import AccessMapConfig
from .loader import BLOCK_CANONICAL_COLS, MAP_CANONICAL_COLS

FONT_UI = "Segoe UI"
FONT_MONO = "Consolas"

BLOCK_HEADER_NOTES: dict[str, str] = {
    "Kind": (
        "Row type: REG, EXT_REG, INTR(...), MEM, REGFILE, END_REGFILE, "
        "RSVD, SIGNAL, ENUM, INCLUDE, PROP, BIND.\n"
        "Leave blank to continue previous REG/INTR/ENUM; start with # or // for a section banner."
    ),
    "Offset": "Byte offset (e.g. 0x40, +0x10, 4K). Leave blank to auto-align.",
    "RegName": (
        "Register, INTR group, MEM, REGFILE, SIGNAL, or ENUM name.\n"
        "Arrays: NAME[N] or NAME[N]+=stride (e.g. CH_CFG[4]+=0x10)."
    ),
    "FieldName": "Bit-field name (or enum member name inside ENUM). Use rsvd / reserved / - for gaps.",
    "Bits": (
        "Bit slice: [msb:lsb] or [bit] (e.g. [7:0], [0]).\n"
        "For MEM: entry width in bits. For RSVD: byte size (e.g. 0x10, 4K)."
    ),
    "Access": (
        "Field policy (RW, RO, W1C, W1P, RW1, CNT_RO...), "
        "INTR edge (POS/NEG/BOTH/LEVEL/NONSTICKY), or MEM access (RW/RO/WO).\n"
        "See Guide tab for the full list."
    ),
    "Reset": "Reset value (e.g. 0, 0x1A, 4'b1010, '1, -). For ENUM rows: integer value.",
    "Shadow": "Shadow buffering on REG rows: W, R, W:<trigger_sig>, or R:<trigger_sig> (e.g. W:vsync_commit).",
    "Enum": "Inline enum (0:IDLE; 1:RUN) or name of an ENUM block.",
    "RDL_Props": (
        "Extra SystemRDL properties separated by ';'.\n"
        "Use reg:, field:, or !key prefixes when needed (e.g. regwidth=64; field:saturate)."
    ),
    "Desc": "Description shown in HTML docs and comments (supports LaTeX $...$).",
}

MAP_HEADER_NOTES: dict[str, str] = {
    "Kind": "Entry type: SUBMAP (child IP/map), MEM (SRAM window), or RSVD (reserved hole).\nStart with # or // for a section banner.",
    "InstName": "Instance name. Arrays with stride: u_uart[4]+=0x1000.",
    "BaseAddr": "Base byte address (e.g. 0x4000_0000, 64K, +64K). Leave blank to auto-place.",
    "WindowSize": "Address window size (e.g. 4K, 64K, 1M, 0x1000).",
    "SourceType": "Source format for SUBMAP: AUTO (by extension), XLSX, RDL, IPXACT, or RAL.",
    "SourcePath": "Path to child spec file, relative to this workbook (e.g. ./vision.xlsx).",
    "TopName": "Optional top addrmap/block name when source has multiple candidates (RAL supports pkg::block:map).",
    "Desc": "Description shown in generated address map and HTML docs.",
}


def note(text: str) -> Comment:
    result = Comment(text, "csr_gen")
    result.width = 335
    result.height = 110
    return result


def _fill(color: str) -> PatternFill:
    return PatternFill("solid", fgColor=color)


def _thin(color: str) -> Side:
    return Side(style="thin", color=color)


def _medium(color: str) -> Side:
    return Side(style="medium", color=color)


def layout_sheet(ws: Worksheet, metadata: list[tuple[str, str, str]]) -> None:
    block = metadata[0][1] == "block"
    names = BLOCK_CANONICAL_COLS if block else MAP_CANONICAL_COLS
    widths = [24, 15, 22, 18, 12, 16, 13, 20, 26, 38, 46] if block else [16, 28, 18, 16, 15, 34, 30, 42]
    header = len(metadata) + 2
    accent = "0F766E" if block else "1D4ED8"

    ws.sheet_view.showGridLines = False
    ws.sheet_view.zoomScale = 100
    ws.sheet_properties.tabColor = accent
    ws.freeze_panes = f"A{header + 1}"
    ws.sheet_format.defaultRowHeight = 24

    left = Alignment(vertical="center", indent=1)
    left_wrap = Alignment(vertical="center", indent=1, wrap_text=True)
    right = Alignment(vertical="center", horizontal="right", indent=1)
    center = Alignment(vertical="center", horizontal="center")

    row_div = Border(bottom=_thin("E5E7EB"))
    key_border = Border(left=_medium(accent), bottom=_thin("E5E7EB"))
    card_hdr_border = Border(bottom=_thin("CBD5E1"))

    # 1. Left metadata config card (Block: A1:F8, Map: A1:D3)
    merge_end = 6 if block else 4
    for row, (key, value, info) in enumerate(metadata, 1):
        ws.row_dimensions[row].height = 24
        ws.merge_cells(start_row=row, end_row=row, start_column=3, end_column=merge_end)
        for col, text in ((1, key), (2, value), (3, info)):
            cell = ws.cell(row, col, text)
            if col == 1:
                cell.fill = _fill("F8FAFC")
                cell.font = Font(name=FONT_UI, size=9.5, bold=True, color="334155")
                cell.border = key_border
            elif col == 2 or (block and row in (2, 4) and col == 3):
                cell.fill = _fill("FFFFFF")
                cell.font = Font(name=FONT_MONO if col == 2 else FONT_UI, size=9.5, bold=True, color=accent)
                cell.border = row_div
            else:
                cell.fill = _fill("F8FAFC")
                cell.font = Font(name=FONT_UI, size=9.5, color="64748B")
                cell.border = row_div
            cell.alignment = left
        for c_m in range(4, merge_end + 1):
            c_extra = ws.cell(row, c_m)
            c_extra.border = row_div
            c_extra.fill = _fill("FFFFFF" if (block and row in (2, 4)) else "F8FAFC")

    # 2. Flush right panels (Block: gap G1:G8 + Overview H1:I8 + Legend/Syntax J1:K8; Map: gap E1:E3 + F1:H3)
    if block:
        # Middle column: H1:I8 (OVERVIEW)
        ws.merge_cells("H1:I1")
        ov_hdr = ws.cell(1, 8, "OVERVIEW")
        ov_hdr.fill = _fill("F1F5F9")
        ov_hdr.font = Font(name=FONT_UI, size=9.5, bold=True, color="475569")
        ov_hdr.alignment = left
        ov_hdr.border = card_hdr_border
        ws.cell(1, 9).border = card_hdr_border
        ws.cell(1, 9).fill = _fill("F1F5F9")

        stats = [
            ("Registers", '=COUNTIF(A11:A1510,"REG")+COUNTIF(A11:A1510,"EXT_REG")+COUNTIFS(A11:A1510,"",C11:C1510,"<>")'),
            ("Fields", '=COUNTIFS(D11:D1510,"<>",D11:D1510,"<>rsvd",D11:D1510,"<>reserved",D11:D1510,"<>-",A11:A1510,"<>#*",A11:A1510,"<>//*")-COUNTIFS(Z11:Z1510,"ENUM",D11:D1510,"<>",A11:A1510,"<>#*",A11:A1510,"<>//*")'),
            ("INTR Groups", '=COUNTIF(A11:A1510,"INTR*")'),
            ("MEM / RF", '=COUNTIF(A11:A1510,"MEM")+COUNTIF(A11:A1510,"REGFILE*")+COUNTIF(A11:A1510,"EXT_REGFILE")'),
        ]
        for idx, (label, formula) in enumerate(stats, start=2):
            lc = ws.cell(idx, 8, label)
            lc.fill = _fill("F8FAFC")
            lc.font = Font(name=FONT_UI, size=9.5, color="64748B")
            lc.alignment = left
            lc.border = row_div

            vc = ws.cell(idx, 9, formula)
            vc.fill = _fill("FFFFFF")
            vc.font = Font(name=FONT_MONO, size=10.5, bold=True, color=accent)
            vc.alignment = right
            vc.border = row_div

        # Right column: J1:K5 (LEGEND, aligned 5 rows with OVERVIEW H1:I5)
        ws.merge_cells("J1:K1")
        lg_hdr = ws.cell(1, 10, "LEGEND")
        lg_hdr.fill = _fill("F1F5F9")
        lg_hdr.font = Font(name=FONT_UI, size=9.5, bold=True, color="475569")
        lg_hdr.alignment = left
        lg_hdr.border = card_hdr_border
        ws.cell(1, 11).border = card_hdr_border
        ws.cell(1, 11).fill = _fill("F1F5F9")

        legend_rows = [
            (2, "Required", "Required for this row", "FFFBEB", "1E293B", "FCD34D", False),
            (3, "Not used", "Ignored for this Kind", "E5E9F0", "64748B", "CBD5E1", False),
            (4, "Check entry", "Unexpected value in cell", "FEF2F2", "B91C1C", "F87171", False),
            (5, "# Section", "Comment / section banner", "EEF2F6", "334155", "CBD5E1", True),
        ]
        for r_l, badge, desc, bg, fg, bd, italic in legend_rows:
            c = ws.cell(r_l, 10, badge)
            c.fill = _fill(bg)
            c.font = Font(name=FONT_UI, size=9, bold=True, italic=italic, color=fg)
            c.alignment = center
            c.border = Border(left=_thin(bd), right=_thin(bd), top=_thin(bd), bottom=_thin(bd))

            dc = ws.cell(r_l, 11, desc)
            dc.fill = _fill("F8FAFC")
            dc.font = Font(name=FONT_UI, size=9, color="64748B")
            dc.alignment = left
            dc.border = row_div
    else:
        # Map right panel F1:H3 (gap E1:E3 is pure white borderless)
        map_stats = [
            ("Submaps", '=COUNTIF(A6:A505,"SUBMAP")', "Required", "FFFBEB", "1E293B", "FCD34D"),
            ("MEM / RSVD", '=COUNTIF(A6:A505,"MEM")+COUNTIF(A6:A505,"RSVD")', "Not used", "E5E9F0", "64748B", "CBD5E1"),
            ("Total Entries", "=G1+G2", "Check entry", "FEF2F2", "B91C1C", "F87171"),
        ]
        for idx, (label, formula, leg_txt, leg_bg, leg_fg, leg_bd) in enumerate(map_stats, start=1):
            lc = ws.cell(idx, 6, label)
            lc.fill = _fill("F8FAFC")
            lc.font = Font(name=FONT_UI, size=9.5, color="64748B")
            lc.alignment = left
            lc.border = row_div

            vc = ws.cell(idx, 7, formula)
            vc.fill = _fill("FFFFFF")
            vc.font = Font(name=FONT_MONO, size=10.5, bold=True, color=accent)
            vc.alignment = right
            vc.border = row_div

            lg = ws.cell(idx, 8, leg_txt)
            lg.fill = _fill(leg_bg)
            lg.font = Font(name=FONT_UI, size=9, bold=True, color=leg_fg)
            lg.alignment = center
            lg.border = Border(left=_thin(leg_bd), right=_thin(leg_bd), top=_thin(leg_bd), bottom=_thin(leg_bd))

    # 3. Spacer buffer row (Row 9 for Block / Row 4 for Map)
    ws.row_dimensions[header - 1].height = 12

    # 4. Light-surface main header row with accent bottom bar and header-only comments
    ws.row_dimensions[header].height = 30
    header_border = Border(bottom=_medium(accent))
    header_notes = BLOCK_HEADER_NOTES if block else MAP_HEADER_NOTES
    right_headers = {"Offset", "BaseAddr"}
    left_headers = {"RegName", "InstName", "FieldName", "Shadow", "Enum", "RDL_Props", "SourcePath", "TopName", "Desc"}
    for col, name in enumerate(names, 1):
        ws.column_dimensions[get_column_letter(col)].width = widths[col - 1]
        cell = ws.cell(header, col, name)
        cell.fill = _fill("F1F5F9")
        cell.font = Font(name=FONT_UI, color="0F172A", bold=True, size=10)
        cell.alignment = right if name in right_headers else left if name in left_headers else center
        cell.border = header_border
        if name in header_notes:
            cell.comment = note(header_notes[name])

    # 5. Borderless white canvas for data rows (borders drawn dynamically on active rows via Layer 2 CF)
    no_border = Border()
    styles_spec = {
        "csr_kind": (FONT_MONO, 9.5, True, center),
        "csr_offset": (FONT_MONO, 9.5, False, right),
        "csr_regname": (FONT_MONO, 10, True, left),
        "csr_field": (FONT_MONO, 9.5, False, left),
        "csr_center_mono": (FONT_MONO, 9.5, False, center),
        "csr_access": (FONT_MONO, 9.5, True, center),
        "csr_code_wrap": (FONT_MONO, 9, False, left_wrap),
        "csr_desc": (FONT_UI, 9.5, False, left_wrap),
    }
    for sname, (fname, fsize, fbold, align) in styles_spec.items():
        st = NamedStyle(
            name=sname,
            font=Font(name=fname, size=fsize, bold=fbold, color="1E293B"),
            fill=_fill("FFFFFF"),
            border=no_border,
            alignment=align,
        )
        st.number_format = "@"
        ws.parent.add_named_style(st)

    col_style_map = {
        "Kind": "csr_kind",
        "Offset": "csr_offset",
        "BaseAddr": "csr_offset",
        "RegName": "csr_regname",
        "InstName": "csr_regname",
        "FieldName": "csr_field",
        "Bits": "csr_center_mono",
        "Reset": "csr_center_mono",
        "WindowSize": "csr_center_mono",
        "SourceType": "csr_center_mono",
        "Access": "csr_access",
        "Shadow": "csr_code_wrap",
        "Enum": "csr_code_wrap",
        "RDL_Props": "csr_code_wrap",
        "SourcePath": "csr_code_wrap",
        "TopName": "csr_code_wrap",
        "Desc": "csr_desc",
    }

    data_rows = 1500 if block else 500
    for cells in ws.iter_rows(min_row=header + 1, max_row=header + data_rows, max_col=len(names)):
        for name, cell in zip(names, cells, strict=True):
            cell.style = col_style_map.get(name, "csr_desc")


def add_guide_sheet(wb, cfg: AccessMapConfig, *, is_block: bool) -> None:
    """Add visible Tab 2 'Guide' styled with Swiss Precision light headers."""
    ws = wb.create_sheet("Guide")
    ws.sheet_view.showGridLines = False
    ws.sheet_view.zoomScale = 100
    ws.sheet_properties.tabColor = "64748B"
    ws.sheet_format.defaultRowHeight = 23

    accent = "0F766E" if is_block else "1D4ED8"
    left = Alignment(vertical="center", indent=1, wrap_text=True)
    center = Alignment(vertical="center", horizontal="center")
    hdr_fill = _fill("F1F5F9")
    hdr_border = Border(bottom=_medium(accent))
    row_border = Border(bottom=_thin("F1F5F9"))

    ws.merge_cells("A1:D1")
    t = ws.cell(1, 1, "csr_gen Quick Reference Guide")
    t.fill = hdr_fill
    t.font = Font(name=FONT_UI, size=11.5, bold=True, color="0F172A")
    t.alignment = left
    for cm in range(1, 5):
        ws.cell(1, cm).border = hdr_border
    ws.row_dimensions[1].height = 32

    ws.merge_cells("A2:D2")
    sub = ws.cell(
        2,
        1,
        "Sheet1 is parsed by csr_gen; this tab is reference only. All data columns use text format '@' — write bit slices as [7:0] to avoid Excel date/time conversion.",
    )
    sub.fill = _fill("F8FAFC")
    sub.font = Font(name=FONT_UI, size=9.5, color="64748B")
    sub.alignment = left
    ws.row_dimensions[2].height = 24

    for col, w in enumerate((18, 36, 15, 52), start=1):
        ws.column_dimensions[get_column_letter(col)].width = w

    r = 4
    if is_block:
        for col, h in enumerate(("Access", "RDL Properties (sw / hw)", "Reset Policy", "Description"), start=1):
            c = ws.cell(r, col, h)
            c.fill = hdr_fill
            c.font = Font(name=FONT_UI, size=9.5, bold=True, color="0F172A")
            c.alignment = center if col in (1, 3) else left
            c.border = hdr_border
        ws.row_dimensions[r].height = 26
        r += 1

        for name, spec in cfg.field_access.items():
            props_s = "; ".join(f"{k}={str(v).lower() if isinstance(v, bool) else v}" for k, v in spec.props.items())
            vals = (name, props_s, spec.reset_policy, spec.desc)
            for col, v in enumerate(vals, start=1):
                c = ws.cell(r, col, v)
                c.font = Font(
                    name=FONT_MONO if col <= 3 else FONT_UI,
                    size=9.5,
                    bold=(col == 1),
                    color=accent if col == 1 else "1E293B",
                )
                c.alignment = center if col in (1, 3) else left
                c.border = row_border
            r += 1

        r += 1
        for col, h in enumerate(("Common Pattern", "How to Write", "Columns", "Notes"), start=1):
            c = ws.cell(r, col, h)
            c.fill = hdr_fill
            c.font = Font(name=FONT_UI, size=9.5, bold=True, color="0F172A")
            c.alignment = center if col == 3 else left
            c.border = hdr_border
        ws.row_dimensions[r].height = 26
        r += 1

        patterns = [
            ("Shadow write trigger", "SIGNAL: vsync_commit (activehigh) + REG Shadow: W:vsync_commit", "A / H / J", "Buffer writes until vsync_commit pulses"),
            ("Secondary reset signal", "SIGNAL: soft_rst (activehigh; async) + field resetsignal=soft_rst", "A / J", "Do not repeat field_reset on secondary reset signals"),
            ("64-bit atomic counter", "Bits=[63:0], Access=CNT_RO, Shadow=R, RDL_Props=regwidth=64; accesswidth=32", "E / F / H / J", "Reading low 32 bits latches high 32 bits atomically"),
            ("4-reg interrupt group", "Kind=INTR(raw,en,stat,force), Access=POS/NEG/LEVEL/NONSTICKY", "A / F", "Expands RAW/EN/STAT/FORCE and prints wiring hints"),
            ("Byte ordering (@endian)", "Add header row: @endian = bigendian or littleendian", "Header", "Optional addrmap byte order; DV_ENDIAN lists valid options"),
            ("Section banner", "Start col A with # or //, e.g. # === Interrupts ===", "A", "Styled as a section divider; ignored by parser"),
        ]
        for row_vals in patterns:
            for col, v in enumerate(row_vals, start=1):
                c = ws.cell(r, col, v)
                c.font = Font(name=FONT_MONO if col == 2 else FONT_UI, size=9.5, bold=(col == 1), color="1E293B")
                c.alignment = center if col == 3 else left
                c.border = row_border
            ws.row_dimensions[r].height = 34
            r += 1
    else:
        for col, h in enumerate(("Common Pattern", "Example", "Columns", "Notes"), start=1):
            c = ws.cell(r, col, h)
            c.fill = hdr_fill
            c.font = Font(name=FONT_UI, size=9.5, bold=True, color="0F172A")
            c.alignment = center if col == 3 else left
            c.border = hdr_border
        ws.row_dimensions[r].height = 26
        r += 1

        map_patterns = [
            ("Mount child spec", "Kind=SUBMAP, SourceType=AUTO, SourcePath=./vision.xlsx", "A / E / F", "Auto-detects XLSX / RDL / IPXACT / RAL by extension"),
            ("Array instance", "InstName=u_uart[2]+=0x1000, WindowSize=8K", "B / D", "2 instances with 4KiB stride inside an 8KiB window"),
            ("Relative address offset", "BaseAddr=+64K (or blank to auto-place)", "C", "Supports 0x4000_0000, 64K, and +64K"),
            ("Select top candidate", "TopName=timer_pkg::timer_block:apb", "G", "RAL supports :map suffix to pick target uvm_reg_map"),
            ("Byte ordering (@endian)", "Add header row: @endian = bigendian or littleendian", "Header", "Optional addrmap byte order; DV_ENDIAN lists valid options"),
            ("Section banner", "Start col A with # or //", "A", "Styled as a section divider; ignored by parser"),
        ]
        for row_vals in map_patterns:
            for col, v in enumerate(row_vals, start=1):
                c = ws.cell(r, col, v)
                c.font = Font(name=FONT_MONO if col == 2 else FONT_UI, size=9.5, bold=(col == 1), color="1E293B")
                c.alignment = center if col == 3 else left
                c.border = row_border
            ws.row_dimensions[r].height = 34
            r += 1
