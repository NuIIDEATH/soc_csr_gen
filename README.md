# csr_gen

`csr_gen` 是基于 **SystemRDL 2.0** 与 **PeakRDL** 生态的通用 CSR 自动化前端工具。它将双表 Excel 规范（Block 表与 Map 表）无损编译为标准 `.rdl`，再调度 PeakRDL 官方后端产出 RTL、UVM RAL、C Header、IP-XACT 与交互式 HTML 文档。

## 架构与管线

```text
Excel (.xlsx) -> Loader -> Parser -> Expander -> Validator -> Emitter (.rdl + SourceMap) -> PeakRDL
```

- **Block 表（`@type: block`）**：单 IP 寄存器明细表，产出 `.rdl`、SystemVerilog RTL、UVM RAL、C Header、IP-XACT 与单模块 HTML。
- **Map 表（`@type: map`）**：子系统 / SoC 汇总表，递归挂载下级 Map、Block `.xlsx`、手写 `.rdl`、IP-XACT `.xml` 与 UVM RAL（`.sv`/`.svh`/`.f`，基于 `pyslang` AST 静态解析）。
- **零 VBA 交互模板**：通过隐藏 `_dropdowns` 工作表、`DefinedName`、隐藏推导列 `Z` 与三层 `FormulaRule` 条件格式实现下拉联动、自动屏蔽与误填红框提示。

## 快速上手

```bash
# 安装
uv venv --python 3.12 .venv
uv pip install -e ".[dev]"

# 1. 生成标准模板（可选 --with-examples 预填完整示例；目标已存在时需加 --force）
csr_gen init demo_isp.xlsx --type block --with-examples
csr_gen init soc_top.xlsx --type map --with-examples
# 若要直接验证示例 Map，可先生成其引用的两份子表：
csr_gen init isp/isp_subsys.xlsx --type block --with-examples
csr_gen init uart/uart.xlsx --type block --with-examples

# 2. 静态校验（自动识别 Block / Map；Map 支持全量递归校验与 -D 宏定义）
csr_gen lint demo_isp.xlsx
csr_gen lint soc_top.xlsx --strict --diag-format json -D EXTRA=1

# 3. 单模块生成（.rdl + RTL + HTML + C Header + UVM + IP-XACT）
csr_gen gen demo_isp.xlsx -o out/demo_isp --targets rdl,rtl,html,cheader,uvm,ipxact

# 4. 子系统 / SoC 递归汇总（产出 html/、rdl/manifest.json、<module>_addr_map.md/.csv 与 <out_dir>/.cache/）
csr_gen doc soc_top.xlsx -o out/soc_top --targets html,summary,rdl -D EXTRA=1
```

### 严格模式与输出文件

`lint --strict` 检查输入和静态诊断。要拦截后端的导出告警，请在实际执行的 `gen` 或 `doc` 命令上加 `--strict`。例如，以下命令在检测到 IP-XACT 丢弃存储器时返回 1，保留原有产物。

```bash
csr_gen gen demo_isp.xlsx -o out/demo_isp --targets rdl,ipxact --strict
csr_gen doc soc_top.xlsx -o out/soc_top --targets summary,ipxact --strict
```

生成器先暂存所有目标，再逐文件替换同名产物。写入失败时会尝试恢复本次替换的文件。输出目录中的其他文件会保留，已失效的本模块中断连线提示会删除。Map 的 `.cache/` 独立更新。请为不同工程选择不同的输出目录，避免同名文件互相覆盖。

## 双表填表速查

### Block 表（`@type: block`）

- **表头（Row 1–8）**：`@type`、`@module`（须同时为合法 SystemRDL 与 SystemVerilog 标识符）、`@regwidth` (`32`/`64`)、`@reset` (`arst_n` + `async_low`/`async_high`/`sync_low`/`sync_high`)、`@cpuif`（支持 `apb4-flat`, `apb4`, `apb3-flat`, `apb3`, `axi4-lite-flat`, `axi4-lite`, `avalon-flat`, `avalon`, `obi-flat`, `obi`, `wishbone-flat`, `wishbone`, `passthrough`）、`@err_if_bad_addr`、`@err_if_bad_rw`、`@parity`。
- **主体 11 列（`A:K`）**：`Kind | Offset | RegName | FieldName | Bits | Access | Reset | Shadow | Enum | RDL_Props | Desc`。
- **支持的 `Kind`**：`REG`、`EXT_REG`、`INTR(raw,en,...)`（别名 `INTR2`/`INTR3`/`INTR4`）、`MEM`、`REGFILE`/`REGFILE(external)`/`END_REGFILE`、`RSVD`/`RSVD(razwi)`/`RSVD(blackbox)`、`SIGNAL`、`ENUM`、`INCLUDE`、`PROP`、`BIND`。
- **常用 `Access`**：`RW`、`RW_NA`、`WO`、`RO`、`RO_WE`、`RO_CONST`、`RW_HW`、`W1P`、`W1C`、`W0C`、`W1S`、`RW_HWCLR`、`RC`、`RC_WE`、`CNT_INC`、`CNT_RO`、`CNT_INC_RC`、`CNT_INC_W1C`、`CNT_UPDN`。
- **中断边沿**：`POS`、`NEG`、`BOTH`、`LEVEL`、`NONSTICKY`。
- **Shadow 语法**：`W`、`R`、`W:<trigger>`、`R:<trigger>`、`W:<t1>; R:<t2>`。
  > **红线说明**：PeakRDL 原生 `buffer_writes` 在提交脉冲到来前，软件读回的是当前 Active 值而非未提交 Pending 值（不支持提交前同寄存器 RMW）。
- **`RDL_Props`** 支持 `reg:`、`field:`、`mem:`、`rf:` 前缀与 `!key` 取消属性。按表格行号和单元格内的书写顺序依次生效。J 列的 `reset` 支持独立可求值的 SystemRDL 整数常量表达式，例如 `reset=1 << 2`。启用全局奇偶校验时，普通字段与 INTR 事件都可用 `!paritycheck` 关闭校验。
- **RTL 辅助产物**：
  - `rtl/<module>_hwif.rpt`：`peakrdl-regblock` 生成的 `hwif_in` / `hwif_out` 端口信号清单报告。
  - `<module>_integration_hints.txt`：当表内含 `INTR(..., stat, ...)` 时输出的逐字段 SV `assign` 连线模板。
- **IP-XACT 后端兼容性说明**：`peakrdl-ipxact` 不支持在同一个 `addrmap` 内同时导出 `reg` 与 `mem`；当检测到混合节点时，`csr_gen` 会发出 `W_IPXACT_MEM_DROPPED` 告警（`--strict` 下可阻断）。如需在 IP-XACT 中保留独立存储器，建议将其拆分为独立 `addrmap` 或在 Map 层单独挂载。

### Map 表（`@type: map`）

- **表头（Row 1–3）**：`@type` (`map`)、`@module`、`@desc`。
- **主体 8 列（`A:H`）**：`Kind | InstName | BaseAddr | WindowSize | SourceType | SourcePath | TopName | Desc`。
- **`Kind`**：`SUBMAP`、`RSVD`、`MEM`。
- **`SourceType`**：`AUTO`（按扩展名推断）、`XLSX`、`RDL`、`IPXACT`、`RAL`。

手写 RDL 按挂载顺序共享编译上下文。被引用的类型应先定义。同一文件可以通过不同 `TopName` 挂载多次。

`doc --targets rdl` 生成的 `rdl/manifest.json` 用 `compile_order` 记录实际编译顺序。重建时以清单目录为基准，依次编译 `rdl_file` 或通过 IP-XACT 导入器加载 `ipxact_file`，最后用 `top` 指定顶层。每份 RDL 编译单元只列一次，已展开 include。原始 `source` 路径仅用于追溯。

## 错误与警告码排查表

| 代码 | 级别 | 说明 |
| :--- | :---: | :--- |
| `E001_BAD_HEADER` | ERROR | 缺少 `@type`/`@module` 或表头枚举值非法 |
| `E002_INVALID_IDENT` | ERROR | 非法标识符或命中 SystemRDL 2.0 保留关键字 |
| `E003_DUPLICATE_NAME` | ERROR | 同作用域重名对象或同寄存器重名字段 |
| `E004_REGFILE_BALANCE` | ERROR | `REGFILE` 未闭合或多余的 `END_REGFILE` |
| `E005_UNCACHED_FORMULA` | ERROR | 单元格含未缓存求值的 Excel 公式 |
| `E011_ORPHAN_FIELD` | ERROR | 续行字段找不到活跃归属块 |
| `E012_BAD_SYNTAX` | ERROR | 微语法解析失败 |
| `W001_UNKNOWN_COL` | WARN | 表头含未识别列名 |
| `W002_IGNORED_MASKED_CELL` | WARN | 当前 `Kind` 下屏蔽列被误填 |
| `W003_SIGNAL_DEFAULT_POLARITY` | WARN | `SIGNAL` 未填 `RDL_Props`，默认按 `activehigh` |
| `W004_EMPTY_SCOPE` | WARN | Block 或 `REGFILE` 不包含任何寄存器/存储器/子 `REGFILE` |
| `E101_BIT_OUT_OF_RANGE` | ERROR | 字段最高位超出显式 `regwidth` |
| `W101_WIDE_REG_INFERRED` | WARN | 字段超出默认位宽，已自动推导 `regwidth`/`accesswidth` |
| `E102_BIT_OVERLAP` | ERROR | 同寄存器字段位域重叠（含 `rsvd`） |
| `E103_RESET_INVALID` | ERROR | 复位值溢出或违反 `reset_policy` |
| `W103_RESET_WIDTH_MISMATCH` | WARN | Verilog 复位字面量声明位宽与字段位宽不一致 |
| `E104_INTR_INVALID` | ERROR | `INTR` 事件非 1-bit、边沿非法或组件/suffix 错误 |
| `E105_EXT_REG_SHADOW` | ERROR | `EXT_REG` 禁止叠加 `Shadow` |
| `E106_UNKNOWN_ACCESS` | ERROR | 未知 `Access` 属性 |
| `W107_PARITY_ON_WIRE` | WARN | 纯组合线网字段显式开启 `paritycheck` |
| `E201_MEM_UNALIGNED` | ERROR | `MEM`/`EXT_REGFILE` 未按最小 2 的幂对齐 |
| `E202_STRIDE_TOO_SMALL` | ERROR | 数组步长小于单元素大小 |
| `E203_ADDR_OVERLAP` | ERROR | 同作用域地址区间重叠 |
| `E204_OFFSET_UNALIGNED` | ERROR | 寄存器偏移未按 `accesswidth/8` 对齐 |
| `E205_RSVD_SIZE_INVALID` | ERROR | `RSVD(razwi)`/`RSVD(blackbox)` 大小不能整除 `regwidth/8` |
| `E301_BAD_SHADOW_TRIGGER` | ERROR | `Shadow` 触发源未声明或缺少极性属性 |
| `E302_BAD_RESET_SIGNAL` | ERROR | `resetsignal` 未声明或缺少 `field_reset` |
| `E303_ENUM_INVALID` | ERROR | 枚举未定义或枚举值超出字段位宽 |
| `E401_CYCLIC_MAP` | ERROR | Map 递归挂载存在循环依赖 |
| `E402_BAD_WINDOW_SIZE` | ERROR | `WindowSize` 缺失或非法 |
| `E403_WINDOW_OVERFLOW` | ERROR | 子模块或数组实际大小超出 `WindowSize`/`stride` |
| `E404_MAP_OVERLAP` | ERROR | Map 层级地址窗口重叠 |
| `E405_SOURCE_NOT_FOUND` | ERROR | `SourcePath` 文件不存在 |
| `E406_UNEVEN_ARRAY_STRIDE` | ERROR | 数组实例未写 `+=stride` 且 `WindowSize` 不能整除长度 |
| `E501_PYSLANG_MISSING` | ERROR | 挂载 `.sv`/`.f` RAL 但未安装 `pyslang` |
| `E502_IMPORT_FAILED` | ERROR | IP-XACT / `pyslang` RAL 解析失败或存在多个候选名 |
| `W503_RAL_DYNAMIC_BRANCH` | WARN | RAL 中存在无法静态求值的动态分支、未识别调用或权限降级 |
| `W_IPXACT_MEM_DROPPED` | WARN | 同一 `addrmap` 混合 `reg` 与 `mem` 导致 IP-XACT 导出丢弃 `mem` 节点 |

## CLI 退出码

| 退出码 | 含义 |
| :---: | :--- |
| `0` | 成功（`--strict` 下需同时无 `WARN`） |
| `1` | 表格语法、静态校验、窗口溢出或地址重叠失败，或严格模式检测到告警 |
| `2` | PeakRDL 编译或后端导出异常（已回溯至源坐标） |
| `3` | CLI 参数、文件 I/O 或环境错误（如缺少 `pyslang`） |

## CI 集成示例

```yaml
- name: Lint CSR spreadsheets
  run: |
    .venv/bin/csr_gen lint hw/isp_awb.xlsx --strict --diag-format json
```
