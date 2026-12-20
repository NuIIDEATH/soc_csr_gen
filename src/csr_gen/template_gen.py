from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

import openpyxl
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.datavalidation import DataValidation

from .block_parser import VALID_CPUIFS, VALID_RST_STYLES
from .config import AccessMapConfig, load_access_map
from .loader import BLOCK_CANONICAL_COLS, MAP_CANONICAL_COLS
from .syntax import is_valid_module_ident

BLOCK_KIND_OPTIONS = [
    "REG",
    "EXT_REG",
    "INTR(raw,en)",
    "INTR(raw,en,force)",
    "INTR(raw,en,stat,force)",
    "INTR(raw,mask,clr)",
    "MEM",
    "REGFILE",
    "REGFILE(external)",
    "END_REGFILE",
    "RSVD",
    "RSVD(razwi)",
    "RSVD(blackbox)",
    "SIGNAL",
    "ENUM",
    "INCLUDE",
    "PROP",
    "BIND",
]

SHADOW_OPTIONS = ["W", "R", "W:", "R:"]
MAP_KIND_OPTIONS = ["SUBMAP", "RSVD", "MEM"]
SRC_TYPE_OPTIONS = ["AUTO", "XLSX", "RDL", "IPXACT", "RAL"]

_HDR_FILL = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
_HDR_FONT = Font(color="FFFFFF", bold=True, size=10)
_META_KEY_FILL = PatternFill(start_color="EFF6FF", end_color="EFF6FF", fill_type="solid")
_META_KEY_FONT = Font(color="1D4ED8", bold=True, size=10)
_ERR_FILL = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
_ERR_FONT = Font(color="B91C1C", bold=True)
_MASK_FILL = PatternFill(start_color="E5E7EB", end_color="E5E7EB", fill_type="solid")
_MASK_FONT = Font(color="9CA3AF")
_REQ_FILL = PatternFill(start_color="FEF9C3", end_color="FEF9C3", fill_type="solid")


def _register_dropdown_list(
    wb: openpyxl.Workbook,
    dd_ws: openpyxl.worksheet.worksheet.Worksheet,
    col_idx: int,
    name: str,
    values: list[str],
) -> None:
    col_l = get_column_letter(col_idx)
    dd_ws.cell(1, col_idx, name)
    for i, val in enumerate(values, start=2):
        dd_ws.cell(i, col_idx, val)
    end_row = max(2, len(values) + 1)
    ref = f"'_dropdowns'!${col_l}$2:${col_l}${end_row}"
    dn = DefinedName(name=name, attr_text=ref)
    wb.defined_names.add(dn)


def _apply_3tier_cf(
    ws: openpyxl.worksheet.worksheet.Worksheet,
    cell_range: str,
    mask_formula: str | None,
    req_formula: str | None,
    first_cell: str,
    base_priority: int,
) -> int:
    prio = base_priority
    if mask_formula:
        r1 = FormulaRule(
            formula=[f'AND({mask_formula},{first_cell}<>"")'],
            fill=_ERR_FILL,
            font=_ERR_FONT,
            stopIfTrue=True,
        )
        r1.priority = prio
        ws.conditional_formatting.add(cell_range, r1)
        prio += 1
        r2 = FormulaRule(
            formula=[mask_formula],
            fill=_MASK_FILL,
            font=_MASK_FONT,
            stopIfTrue=True,
        )
        r2.priority = prio
        ws.conditional_formatting.add(cell_range, r2)
        prio += 1
    if req_formula:
        r3 = FormulaRule(
            formula=[f'AND({req_formula},{first_cell}="")'],
            fill=_REQ_FILL,
            stopIfTrue=False,
        )
        r3.priority = prio
        ws.conditional_formatting.add(cell_range, r3)
        prio += 1
    return prio


def _save_workbook_atomic(wb: openpyxl.Workbook, out: Path, *, overwrite: bool = False) -> Path:
    if out.suffix.lower() != ".xlsx":
        raise ValueError(f"输出文件必须以 .xlsx 结尾: {out}")
    if out.exists():
        if out.is_dir():
            raise IsADirectoryError(f"输出路径是已存在的目录: {out}")
        if not overwrite:
            raise FileExistsError(f"目标文件已存在（如需覆盖请使用 --force）: {out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(out.parent), prefix=f".{out.stem}_", suffix=".xlsx.tmp")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        wb.save(tmp_path)
        os.replace(tmp_path, out)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return out


def _sanitize_default_module(stem: str) -> str:
    """Sanitize a filename stem into a valid SystemRDL & SystemVerilog module identifier."""
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", stem).strip("_") or "csr_mod"
    if cleaned[0].isdigit():
        cleaned = f"m_{cleaned}"
    ok, _ = is_valid_module_ident(cleaned)
    if not ok:
        cleaned = f"{cleaned}_mod"
    return cleaned


def generate_block_template(
    output_path: str | Path,
    *,
    with_examples: bool = False,
    cfg: AccessMapConfig | None = None,
    module_name: str | None = None,
    overwrite: bool = False,
) -> Path:
    cfg = cfg or load_access_map()
    out = Path(output_path)
    if out.suffix.lower() != ".xlsx":
        raise ValueError(f"输出文件必须以 .xlsx 结尾: {out}")
    if out.exists() and not overwrite:
        raise FileExistsError(f"目标文件已存在（如需覆盖请使用 --force）: {out}")
    stem = module_name or _sanitize_default_module(out.stem)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"

    # Hidden _dropdowns sheet
    dd = wb.create_sheet("_dropdowns")
    dd.sheet_state = "hidden"
    _register_dropdown_list(wb, dd, 1, "DV_BLOCK_TYPE", ["block"])
    _register_dropdown_list(wb, dd, 2, "DV_REGWIDTH", ["32", "64"])
    _register_dropdown_list(wb, dd, 3, "DV_RST_STYLE", list(VALID_RST_STYLES))
    _register_dropdown_list(wb, dd, 4, "DV_CPUIF", list(VALID_CPUIFS))
    _register_dropdown_list(wb, dd, 5, "DV_BOOL", ["false", "true"])
    _register_dropdown_list(wb, dd, 6, "DV_BLOCK_KIND", BLOCK_KIND_OPTIONS)
    _register_dropdown_list(wb, dd, 7, "DV_FIELD_ACCESS", list(cfg.field_access.keys()))
    _register_dropdown_list(wb, dd, 8, "DV_INTR_EDGE", list(cfg.intr_edge.keys()))
    _register_dropdown_list(wb, dd, 9, "DV_MEM_ACCESS", list(cfg.mem_access.keys()))
    _register_dropdown_list(wb, dd, 10, "DV_SHADOW", SHADOW_OPTIONS)
    _register_dropdown_list(wb, dd, 11, "DV_EMPTY", [""])

    # Row 1-8 metadata header
    meta_rows = [
        ("@type", "block", "固定值 block"),
        ("@module", stem, f"{stem} register block"),
        ("@regwidth", "32", "默认寄存器位宽（32 / 64）"),
        ("@reset", "arst_n", "async_low"),
        ("@cpuif", "apb4-flat", "PeakRDL 内置 CPUIF 总线接口"),
        ("@err_if_bad_addr", "false", "未映射地址返回总线错误"),
        ("@err_if_bad_rw", "false", "非法读写权限返回总线错误"),
        ("@parity", "true" if with_examples else "false", "全局开启寄存器存储体 paritycheck"),
    ]
    for idx, (k, v, d) in enumerate(meta_rows, start=1):
        ck = ws.cell(idx, 1, k)
        ck.fill = _META_KEY_FILL
        ck.font = _META_KEY_FONT
        ws.cell(idx, 2, v)
        ws.cell(idx, 3, d)

    # Row 10 body header
    hdr_row = 10
    for col_i, col_name in enumerate(BLOCK_CANONICAL_COLS, start=1):
        cell = ws.cell(hdr_row, col_i, col_name)
        cell.fill = _HDR_FILL
        cell.font = _HDR_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center")

    # Column widths
    widths = [24, 12, 22, 20, 10, 14, 14, 16, 22, 34, 42]
    for col_i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(col_i)].width = w

    ws.freeze_panes = "A11"

    # Hidden helper column Z (_eff_kind)
    ws.column_dimensions["Z"].hidden = True
    ws.cell(10, 26, "_eff_kind")
    # Row 11 must NOT reference Z10 ("_eff_kind")
    ws.cell(11, 26, '=IF(OR(LEFT(TRIM(A11),1)="#",LEFT(TRIM(A11),2)="//"),"",IF(A11<>"",UPPER(TRIM(A11)),IF(C11<>"","REG","")))')
    for r in range(12, 511):
        prev_cont = f'IF(OR(Z{r-1}="REG",Z{r-1}="EXT_REG",LEFT(Z{r-1},4)="INTR",Z{r-1}="ENUM"),Z{r-1},"")'
        ws.cell(
            r,
            26,
            f'=IF(OR(COUNTA(A{r}:K{r})=0,LEFT(TRIM(A{r}),1)="#",LEFT(TRIM(A{r}),2)="//"),{prev_cont},IF(A{r}<>"",UPPER(TRIM(A{r})),IF(C{r}<>"","REG",{prev_cont})))',
        )

    # Data validations (header)
    def add_dv(sqref: str, formula1: str, err_style: str = "stop") -> None:
        dv = DataValidation(
            type="list",
            formula1=formula1,
            allow_blank=True,
            errorStyle=err_style,
            showErrorMessage=True,
        )
        ws.add_data_validation(dv)
        dv.add(sqref)

    add_dv("B1", "=DV_BLOCK_TYPE", "stop")
    add_dv("B3", "=DV_REGWIDTH", "stop")
    add_dv("C4", "=DV_RST_STYLE", "stop")
    add_dv("B5", "=DV_CPUIF", "stop")
    add_dv("B6:B8", "=DV_BOOL", "stop")
    add_dv("A11:A510", "=DV_BLOCK_KIND", "information")
    add_dv(
        "F11:F510",
        '=IF(LEFT($Z11,4)="INTR",DV_INTR_EDGE,IF($Z11="MEM",DV_MEM_ACCESS,IF(OR($Z11="REG",$Z11="EXT_REG",$Z11=""),DV_FIELD_ACCESS,DV_EMPTY)))',
        "information",
    )
    add_dv("H11:H510", "=DV_SHADOW", "information")

    # 3-tier Conditional formatting (Row 11:510) gated by non-empty & non-comment row
    active_gate = 'COUNTA($A11:$K11)>0,LEFT(TRIM($A11),1)<>"#",LEFT(TRIM($A11),2)<>"//"'
    rf_cond = 'LEFT($Z11,7)="REGFILE",$Z11="EXT_REGFILE"'
    raw_masks = {
        "B": 'OR(AND($A11="",$C11="",$Z11<>""),$Z11="END_REGFILE",$Z11="SIGNAL",$Z11="ENUM",$Z11="INCLUDE",$Z11="PROP",$Z11="BIND")',
        "C": 'OR(AND($A11="",$C11="",$Z11<>""),$Z11="END_REGFILE",$Z11="PROP",$Z11="BIND")',
        "D": f'OR($Z11="MEM",{rf_cond},$Z11="END_REGFILE",LEFT($Z11,4)="RSVD",$Z11="SIGNAL",$Z11="INCLUDE",$Z11="PROP",$Z11="BIND")',
        "E": f'OR({rf_cond},$Z11="END_REGFILE",$Z11="SIGNAL",$Z11="ENUM",$Z11="INCLUDE",$Z11="PROP",$Z11="BIND")',
        "F": f'OR({rf_cond},$Z11="END_REGFILE",LEFT($Z11,4)="RSVD",$Z11="SIGNAL",$Z11="ENUM",$Z11="INCLUDE",$Z11="PROP",$Z11="BIND",LOWER(TRIM($D11))="rsvd",LOWER(TRIM($D11))="reserved",TRIM($D11)="-")',
        "G": f'OR($Z11="MEM",{rf_cond},$Z11="END_REGFILE",LEFT($Z11,4)="RSVD",$Z11="SIGNAL",$Z11="INCLUDE",$Z11="PROP",$Z11="BIND",UPPER(TRIM($F11))="RO",LOWER(TRIM($D11))="rsvd",LOWER(TRIM($D11))="reserved",TRIM($D11)="-")',
        "H": f'OR(AND($A11="",$C11="",$Z11<>""),$Z11="EXT_REG",LEFT($Z11,4)="INTR",$Z11="MEM",{rf_cond},$Z11="END_REGFILE",LEFT($Z11,4)="RSVD",$Z11="SIGNAL",$Z11="ENUM",$Z11="INCLUDE",$Z11="PROP",$Z11="BIND")',
        "I": f'OR(LEFT($Z11,4)="INTR",$Z11="MEM",{rf_cond},$Z11="END_REGFILE",LEFT($Z11,4)="RSVD",$Z11="SIGNAL",$Z11="ENUM",$Z11="INCLUDE",$Z11="PROP",$Z11="BIND",LOWER(TRIM($D11))="rsvd",LOWER(TRIM($D11))="reserved",TRIM($D11)="-")',
        "J": 'OR($Z11="END_REGFILE",LEFT($Z11,4)="RSVD",$Z11="ENUM",$Z11="INCLUDE")',
    }
    req_reset_acc = [
        f'UPPER(TRIM($F11))="{k.upper()}"'
        for k, spec in cfg.field_access.items()
        if spec.reset_policy == "required"
    ]
    req_reset_expr = f'AND($D11<>"",$Z11="REG",OR({",".join(req_reset_acc)}))' if req_reset_acc else "FALSE"
    raw_reqs = {
        "C": 'AND($A11<>"",$Z11<>"END_REGFILE",$Z11<>"PROP",$Z11<>"BIND")',
        "D": 'AND($A11="",$C11="",$Z11<>"",OR($Z11="REG",$Z11="EXT_REG",LEFT($Z11,4)="INTR",$Z11="ENUM"))',
        "E": 'OR(AND($D11<>"",OR($Z11="REG",$Z11="EXT_REG",LEFT($Z11,4)="INTR")),LEFT($Z11,4)="RSVD")',
        "F": 'AND($D11<>"",LOWER(TRIM($D11))<>"rsvd",LOWER(TRIM($D11))<>"reserved",TRIM($D11)<>"-",OR($Z11="REG",$Z11="EXT_REG"))',
        "G": f'OR(AND($D11<>"",$Z11="ENUM"),{req_reset_expr})',
        "J": 'OR($Z11="PROP",$Z11="BIND")',
    }
    masks = {k: f"AND({active_gate},{v})" for k, v in raw_masks.items()}
    reqs = {k: f"AND({active_gate},{v})" for k, v in raw_reqs.items()}
    prio = 1
    for col_l in ("B", "C", "D", "E", "F", "G", "H", "I", "J"):
        prio = _apply_3tier_cf(
            ws,
            f"{col_l}11:{col_l}510",
            masks.get(col_l),
            reqs.get(col_l),
            f"{col_l}11",
            prio,
        )

    if with_examples:
        example_rows = [
            # Signals for shadow triggers
            ["SIGNAL", "", "vsync_commit", "", "", "", "", "", "", "activehigh", "VSYNC 写缓冲提交触发脉冲"],
            ["SIGNAL", "", "eof_latch", "", "", "", "", "", "", "activehigh", "EOF 读缓冲锁存触发脉冲"],
            # Normal REG with inline enum + W1P + RW_HWCLR
            ["REG", "0x0000", "CTRL", "", "", "", "", "", "", "", "模块全局控制寄存器"],
            ["", "", "", "enable", "[0]", "RW", "0", "", "", "", "全局使能"],
            ["", "", "", "mode", "[2:1]", "RW", "0", "", "0:IDLE; 1:RUN; 2:BYPASS", "", "工作模式选择"],
            ["", "", "", "soft_rst", "[3]", "W1P", "0", "", "", "", "软件复位脉冲"],
            ["", "", "", "load_en", "[4]", "RW_HWCLR", "0", "", "", "", "配置加载请求（硬件清零）"],
            ["", "", "", "rsvd", "[31:5]", "", "", "", "", "", "保留位"],
            # Shadow W: fixed-point gain UDP
            ["REG", "0x0004", "AWB_GAIN", "gain_r", "[15:0]", "RW", "0x0100", "W:vsync_commit", "", "intwidth=8; fracwidth=8; is_signed=false", "红色通道增益 U8.8"],
            ["", "", "", "gain_b", "[31:16]", "RW", "0x0100", "", "", "intwidth=8; fracwidth=8; is_signed=false", "蓝色通道增益 U8.8"],
            # Shadow R: RO status latch
            ["REG", "0x0008", "FRAME_STAT", "sum_luma", "[31:0]", "RO_WE", "0", "R:eof_latch", "", "", "帧亮度累加值（EOF 锁存）"],
            # Array register (dense 4-byte stride for C header compatibility)
            ["REG", "0x0010", "CH_CFG[4]+=0x4", "weight", "[15:0]", "RW", "0x100", "", "", "", "多通道权重配置"],
            # 64-bit saturating counter (auto regwidth=64/accesswidth=32, R shadow for atomic read)
            ["REG", "0x0040", "PKT_CNT", "cnt", "[63:0]", "CNT_RO", "0", "R", "", "regwidth=64; accesswidth=32; field:saturate", "64 位饱和数据包计数器"],
            # Mixed INTR groups
            ["INTR(raw,en)", "0x0060", "ERR_INTR", "ovf_err", "[0]", "POS", "", "", "", "", "FIFO 溢出中断"],
            ["INTR(raw,en,force)", "0x0070", "WARN_INTR", "crc_warn", "[0]", "LEVEL", "", "", "", "", "CRC 告警中断"],
            ["INTR(raw,en,stat,force)", "0x0080", "IRQ_TOP", "frame_done", "[0]", "POS", "", "", "", "", "帧完成中断"],
            ["", "", "", "line_done", "[1]", "NEG", "", "", "", "", "行完成中断"],
            # External reg (FIFO) - Reset blank (relaxed policy for EXT_REG)
            ["EXT_REG", "0x00A0", "CMD_FIFO", "data", "[31:0]", "WO", "", "", "", "", "命令 FIFO 写端口"],
            # RSVD(razwi)
            ["RSVD(razwi)", "0x00B0", "RSVD_GAP", "", "0x10", "", "", "", "", "", "RAZ/WI 保留空洞"],
            # External MEM (SRAM)
            ["MEM", "0x0400", "GAMMA_LUT[256]", "", "32", "RW", "", "", "", "", "256x32 Gamma 查找表 SRAM"],
            # BIND example
            ["BIND", "", "", "", "", "", "", "", "", "CTRL.load_en->hwclr = vsync_commit;", "VSYNC 到来时自动清零 load_en"],
        ]
        for offset_r, row_vals in enumerate(example_rows):
            r = 11 + offset_r
            for c, val in enumerate(row_vals, start=1):
                if val != "":
                    ws.cell(r, c, val)

    return _save_workbook_atomic(wb, out, overwrite=overwrite)


def generate_map_template(
    output_path: str | Path,
    *,
    with_examples: bool = False,
    module_name: str | None = None,
    overwrite: bool = False,
) -> Path:
    out = Path(output_path)
    if out.suffix.lower() != ".xlsx":
        raise ValueError(f"输出文件必须以 .xlsx 结尾: {out}")
    if out.exists() and not overwrite:
        raise FileExistsError(f"目标文件已存在（如需覆盖请使用 --force）: {out}")
    stem = module_name or _sanitize_default_module(out.stem)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"

    dd = wb.create_sheet("_dropdowns")
    dd.sheet_state = "hidden"
    _register_dropdown_list(wb, dd, 1, "DV_MAP_TYPE", ["map"])
    _register_dropdown_list(wb, dd, 2, "DV_MAP_KIND", MAP_KIND_OPTIONS)
    _register_dropdown_list(wb, dd, 3, "DV_SRC_TYPE", SRC_TYPE_OPTIONS)
    _register_dropdown_list(wb, dd, 4, "DV_EMPTY", [""])

    meta_rows = [
        ("@type", "map", "固定值 map"),
        ("@module", stem, "顶层或子系统 addrmap 名称"),
        ("@desc", f"{stem} address map", "顶层说明文本（显示在 HTML 首页）"),
    ]
    for idx, (k, v, d) in enumerate(meta_rows, start=1):
        ck = ws.cell(idx, 1, k)
        ck.fill = _META_KEY_FILL
        ck.font = _META_KEY_FONT
        ws.cell(idx, 2, v)
        ws.cell(idx, 3, d)

    hdr_row = 5
    for col_i, col_name in enumerate(MAP_CANONICAL_COLS, start=1):
        cell = ws.cell(hdr_row, col_i, col_name)
        cell.fill = _HDR_FILL
        cell.font = _HDR_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center")

    widths = [14, 22, 16, 14, 14, 34, 24, 40]
    for col_i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(col_i)].width = w

    ws.freeze_panes = "A6"

    def add_dv(sqref: str, formula1: str, err_style: str = "stop") -> None:
        dv = DataValidation(
            type="list",
            formula1=formula1,
            allow_blank=True,
            errorStyle=err_style,
            showErrorMessage=True,
        )
        ws.add_data_validation(dv)
        dv.add(sqref)

    add_dv("B1", "=DV_MAP_TYPE", "stop")
    add_dv("A6:A505", "=DV_MAP_KIND", "stop")
    add_dv("E6:E505", '=IF(UPPER(TRIM($A6))="SUBMAP",DV_SRC_TYPE,DV_EMPTY)', "stop")

    prio = 1
    prio = _apply_3tier_cf(ws, "A6:A505", None, 'COUNTA($B6:$H6)>0', "A6", prio)
    for col_l in ("E", "F", "G"):
        mask_f = 'OR(UPPER(TRIM($A6))="RSVD",UPPER(TRIM($A6))="MEM")'
        if col_l == "F":
            prio = _apply_3tier_cf(ws, f"{col_l}6:{col_l}505", mask_f, 'UPPER(TRIM($A6))="SUBMAP"', f"{col_l}6", prio)
        else:
            prio = _apply_3tier_cf(ws, f"{col_l}6:{col_l}505", mask_f, None, f"{col_l}6", prio)
    for col_l in ("B", "D"):
        prio = _apply_3tier_cf(
            ws,
            f"{col_l}6:{col_l}505",
            None,
            'AND($A6<>"",LEFT(TRIM($A6),1)<>"#",LEFT(TRIM($A6),2)<>"//")',
            f"{col_l}6",
            prio,
        )

    if with_examples:
        ex = [
            ["SUBMAP", "u_isp_subsys", "0x4000_0000", "1M", "AUTO", "./isp/isp_subsys.xlsx", "", "ISP 子系统"],
            ["SUBMAP", "u_uart[4]+=0x1000", "0x4010_0000", "16K", "AUTO", "./uart/uart.xlsx", "", "4 路 UART"],
            ["MEM", "u_sram", "0x4020_0000", "64K", "", "", "", "片上共享 SRAM"],
            ["RSVD", "u_rsvd_hole", "0x4030_0000", "64K", "", "", "", "预留扩展空间"],
        ]
        for offset_r, row_vals in enumerate(ex):
            r = 6 + offset_r
            for c, val in enumerate(row_vals, start=1):
                if val != "":
                    ws.cell(r, c, val)

    return _save_workbook_atomic(wb, out, overwrite=overwrite)
