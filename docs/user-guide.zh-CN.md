# csr_gen 用户手册

> 版本 `1.1.0` · [English](user-guide.md) · [开发文档](developer-guide.zh-CN.md) · [示例说明](../examples/README.md) · [LLM 指南](../llms.txt)

`csr_gen` 将双表 Excel 寄存器规范（`Block` 表与 `Map` 表）编译为 **SystemRDL 2.0**，再调用 **PeakRDL** 生态一键生成 SystemVerilog RTL、UVM RAL、C 头文件、IP-XACT、地址总表，以及自带三栏 **Trace Replay & Static Dump Workbench** 的单文件离线 HTML 手册。

---

## 1. 安装

需要 Python `3.10+`（推荐 `3.12`）。

```bash
git clone https://github.com/NuIIDEATH/soc_csr_gen.git
cd soc_csr_gen
uv venv --python 3.12 .venv
uv pip install -e ".[dev]"
. .venv/bin/activate
csr_gen --version
# csr_gen, version 1.1.0
```

运行端到端示例验证环境：

```bash
./examples/run.sh
```

---

## 2. 核心工作流

### 2.1 生成标准 Excel 模板（`init`）

```bash
# 单个 IP Block 表
csr_gen init my_ip.xlsx --type block --with-examples --module my_ip

# 子系统 / SoC Map 汇总表
csr_gen init soc_top.xlsx --type map --with-examples
```

覆盖已有文件需加 `--force`。生成的工作簿内置隐藏 `_dropdowns` 下拉表、`@` 纯文本格式（防止 Excel 把 `7:0` 变成时间）、表头批注提示、实时 `OVERVIEW` 统计公式、条件格式高亮以及英文 `Guide` 页。

### 2.2 静态校验（`lint`）

```bash
csr_gen lint my_ip.xlsx
csr_gen lint my_ip.xlsx --strict --diag-format json
csr_gen lint soc_top.xlsx -D TIMER_BASE=64 --strict
```

- 自动扫描可见 Sheet 中的 `@type` 识别 `block` 或 `map`。
- 若工作簿含多个带 `@type` 的 Sheet，可用 `--sheet <名称>` 显式指定。
- `--strict` 将 `WARN` 视为失败并返回退出码 `1`。

### 2.3 单模块产物生成（`gen`）

```bash
csr_gen gen my_ip.xlsx -o out/my_ip --targets all
csr_gen gen my_ip.xlsx -o out/my_ip --targets rdl,rtl,html --cpuif axi4-lite-flat --strict
```

默认目标为 `rdl,rtl,html,cheader,uvm`；可选 `rdl`、`rtl`、`html`、`cheader`、`uvm`、`ipxact`、`all`。输入表会自动归档到 `<out>/spec/`。

命令行参数（`--cpuif`、`--err-if-bad-addr`、`--err-if-bad-rw`）会在本次运行中覆盖表头配置。

### 2.4 SoC / 子系统递归汇总（`doc`）

```bash
csr_gen doc soc_top.xlsx -o out/soc_top --targets html,summary,rdl -D TIMER_BASE=64 --strict
```

默认目标为 `html,summary,rdl`；可选 `html`、`summary`、`rdl`、`cheader`、`uvm`、`ipxact`、`all`。输出包含 `<module>_addr_map.md/.csv`、`rdl/manifest.json`（精确编译顺序）、`spec/` 及统一离线网页 `html/index.html`。

### 2.5 SystemRDL 反向转 Excel（`from-rdl`）

```bash
csr_gen from-rdl legacy_ip.rdl -o legacy_ip.xlsx --type auto -I include/ --force
```

当 `.rdl` 含多个 `addrmap` 时使用 `--top <名称>` 指定顶层；可用 `--module <名称>` 覆盖 `@module`，`--cpuif <总线>` 指定默认 `@cpuif`。

### 2.6 语义 ABI 差异对比（`diff`）与 Git 文本化（`textconv`）

支持任意组合比对 `.xlsx`（Block / Map）与 `.rdl`：

```bash
csr_gen diff old_ip.rdl new_ip.xlsx --format md --fail-on-breaking
csr_gen diff v1/top.rdl v2/top.rdl --top-old soc --top-new soc -I include/ --format json
```

开启 `--fail-on-breaking` 后，一旦检测到 `BREAKING` 变更（删除节点/字段、偏移/位段变化、访问属性/复位/枚举/`sticky`/`external`/`mem` 访问策略变化等）即返回退出码 `1`。

配置 Git 查看可读的 Excel Diff：

```ini
# .gitattributes
*.xlsx diff=csr
```

```bash
git config diff.csr.textconv "csr_gen textconv"
```

---

## 3. 编写 Block 表（`@type: block`）

![Block 表样例](images/excel_block_sheet.png)

### 3.1 元数据表头（第 1–8 行）

| 行 | 指令 | 说明 |
| :---: | :--- | :--- |
| 1 | `@type` | 固定为 `block` |
| 2 | `@module` | 合法的 SystemRDL / SystemVerilog 标识符；`C2` 为模块描述 |
| 3 | `@regwidth` | 默认寄存器位宽：`32` 或 `64` |
| 4 | `@reset` | `B4` 信号名（如 `arst_n`）；`C4` 极性：`async_low`、`async_high`、`sync_low`、`sync_high` |
| 5 | `@cpuif` | `apb4-flat`、`apb4`、`apb3-flat`、`apb3`、`axi4-lite-flat`、`axi4-lite`、`avalon-flat`、`avalon`、`obi-flat`、`obi`、`wishbone-flat`、`wishbone`、`passthrough` |
| 6 | `@err_if_bad_addr` | `true` / `false` |
| 7 | `@err_if_bad_rw` | `true` / `false` |
| 8 | `@parity` | `true` / `false`（全局奇偶校验；单个字段可用 `!paritycheck` 排除） |

### 3.2 主列说明（`A:K`，第 10 行表头，第 11 行起数据）

| 列 | 表头 | 用途 |
| :---: | :--- | :--- |
| `A` | `Kind` | `REG`、`EXT_REG`、`INTR(...)`、`MEM`、`REGFILE`、`REGFILE(external)`、`END_REGFILE`、`RSVD`、`SIGNAL`、`ENUM`、`INCLUDE`、`PROP`、`BIND` |
| `B` | `Offset` | 绝对偏移（`0x40`、`4K`）或相对偏移（`+0x10`）；留空自动对齐 |
| `C` | `RegName` | 标识符，支持数组与步长（`CH_CFG[4]+=0x4`、`MAT[2][4]+=0x8`） |
| `D` | `FieldName` | 字段名；保留位用 `rsvd`、`reserved` 或 `-` |
| `E` | `Bits` | 位段（`[7:0]`、`[0]`）；`MEM` 为数据位宽；`RSVD` 为字节大小 |
| `F` | `Access` | 20 种内置访问策略、中断边沿或 `MEM` 访问（`RW`/`RO`/`WO`） |
| `G` | `Reset` | 非负常量（`0`、`0x100`、`16'h0100`、`'0`、`'1`）或留空/`-` |
| `H` | `Shadow` | `W`、`R`、`W:<sig>`、`R:<sig>`、`W:<t1>; R:<t2>`（`EXT_REG` 禁用） |
| `I` | `Enum` | 行内 `0:IDLE; 1:RUN` 或已声明的 `ENUM` 名称 |
| `J` | `RDL_Props` | 分号分隔属性（支持 `reg:`/`field:`/`mem:`/`rf:` 前缀与 `!key` 取消） |
| `K` | `Desc` | 描述说明（支持 LaTeX `$...$` 公式） |

表头以 `#` 或 `//` 开头的右侧附加列会被解析器自动忽略，适合放评审备注；`A` 列以 `#` 或 `//` 开头的行渲染为分组分隔横幅。

### 3.3 内置 20 种字段访问策略

| 类别 | 策略名 | 复位要求 |
| :--- | :--- | :--- |
| 常规读写 | `RW`、`RW_NA`、`RW1`、`WO`、`RO_CONST`、`RW_HW` | `required` |
| 硬件实时只读 | `RO` | `forbidden` |
| 硬件锁存只读 | `RO_WE` | `optional` |
| 单拍脉冲 | `W1P` | `zero_only` |
| 写清/写置/读清 | `W1C`、`W0C`、`W1S`、`RW_HWCLR`、`RC`、`RC_WE` | `required` |
| 计数器 | `CNT_INC`、`CNT_RO`、`CNT_INC_RC`、`CNT_INC_W1C`、`CNT_UPDN` | `required` |

可通过 `--access-map <custom.yaml>` 自定义或覆写策略（参考 [access_map.yaml](../src/csr_gen/data/access_map.yaml) 与 [access_override.yaml](../examples/inputs/access_override.yaml)）。

### 3.4 中断组（`INTR`）

- 简写别名：`INTR2` = `INTR(raw,en)`，`INTR3` = `INTR(raw,en,force)`，`INTR4` = `INTR(raw,en,stat,force)`。
- 支持组件：`raw`（必选）、`en` / `mask`（互斥）、`stat`、`force`、`clr`、`halten` / `haltmask`（互斥）。
- 支持边沿（`F` 列）：`POS`、`NEG`、`BOTH`、`LEVEL`、`NONSTICKY`。
- 组级属性（`J` 列）：`stride=0x8`、`suffix=R,M,H`。
- 使用 `stat` 组件时，会生成 `<module>_integration_hints.txt`，提供可粘贴的 SystemVerilog `assign` 连线模板。

### 3.5 Shadow 影子缓冲

- `W:vsync_commit`：启用 `buffer_writes`，由 `vsync_commit` 触发提交。
- `R:eof_latch`：启用 `buffer_reads`，由 `eof_latch` 触发锁存。
- 64 位宽寄存器在 32 位总线上写 `R` 可实现跨字原子读锁存。
- **注意**：PeakRDL 原生 `buffer_writes` 在提交触发前读取寄存器返回的是**当前生效值（active）**，而非待提交值（pending）。

---

## 4. 编写 Map 表（`@type: map`）

![SoC Map 表样例](images/excel_map_sheet.png)

- **元数据表头（第 1–3 行）**：`@type = map`、`@module`、`@desc`。
- **主列（`A:H`，第 5 行表头，第 6 行起数据）**：`Kind | InstName | BaseAddr | WindowSize | SourceType | SourcePath | TopName | Desc`。
- **`Kind`**：`SUBMAP`、`RSVD`、`MEM`。
- **`SourceType`**：`AUTO`（按后缀推断）、`XLSX`、`RDL`、`IPXACT`、`RAL`。
- **挂载 UVM RAL**：支持 `.sv`、`.svh` 和 `.f` 文件列表；通过 `TopName`（如 `pkg::block_name:apb`）选择 Block 与 `uvm_reg_map`，通过 `-D NAME=VALUE` 传入宏定义。

---

## 5. 离线 HTML 与 Trace Workbench

双击 `<out>/html/index.html` 即可通过 `file://` 离线打开，无需本地服务或联网。

### 5.1 交互式寄存器手册

![寄存器位图](images/html_register_bitmap.png)

- 点击位图中的字段条可高亮并定位到对应表格行。
- 点击任意位格可翻转 `0`/`1`，实时显示相对复位值与上一步值的位变化。
- 勾选 **Modified only** 仅查看发生变化的字段。
- 右上角 **Snippet Copy** 支持一键复制 `Hex`、`C RMW`、`devmem`、`U-Boot mw.l`、`JTAG mwr` 代码片段。

### 5.2 三栏停靠 Trace Workbench

![Trace Workbench](images/html_trace_workbench.png)

点击顶部面包屑右侧的 **Trace** 按钮（或按 `T`）在右侧展开工作台；支持一键切换为底部停靠；可将 `.log`/`.txt`/`.csv` 文件拖放到页面任意位置直接解析回放。

- **支持日志格式**：`writel`/`writeq`/`writew`/`writeb`、`iowrite*`、`readl`/`readq`/`readw`/`readb`、`ioread*`、`reg_write`/`reg_read`、`devmem`、`mw.*`/`md.*`、`mwr`/`mrd`、UVM 键值（`addr=... data=...`）、`W/R 0xADDR 0xDATA`、`0xADDR: 0xDATA`、`#trigger <sig>` / `TRIG <sig>`。
- **硬件语义回放**：完整模拟 `W1C`、`W0C`、`W1S`、`W1P`、`RW1`、`RC`、`RO`、`ext` 与 Shadow `Active`/`Pending` 双态，自动诊断 `UNMAPPED_ADDR`、`UNALIGNED_ACCESS`、`WRITE_TO_RO`、`READ_FROM_WO`、`RW1_ALREADY_LOCKED`、`WRITE_RESERVED_NONZERO`、`SHADOW_UNCOMMITTED`、`READ_MISMATCH`、`MULTI_WRITE_HOTSPOT`。
- **区间选择 `[A, B]`**：
  - 单击行：移动终点 `B`（若落在 `A` 之后保留 `A`，落在 `A` 之前自动清除 `A`）。
  - `↑` / `↓`：单步前后移动（首行继续按 `↑` 进入 `Baseline`）。
  - 悬浮行内 `A` 胶囊 / 工具栏 **Pin A**：钉住或清除起点 `A`。
  - `Shift+Click`：从锚点自动归一化 `[min, max]` 框选区间。
  - 拖拽 `#` 行号列：垂直拖选区间，支持虚拟滚动边缘自动滚动（过滤态精确映射）。
  - 拖拽顶部 10px 刻度条：横向拖选全量时间轴区间。
  - 顶部可编辑 **Range** 输入框：直接输入原始日志行号定位，`×` 清除 `A`。
- **`Accum` vs `Isolate`**：
  - `Accum`：从第 1 行累计回放到 `B`，统计/高亮 `[A, B]` 区间增量。
  - `Isolate`（钉住 `A` 后可用）：仅取 `[A, B]` 从复位态独立重放。
- **常驻会话（`csrTraceSession`）**：切换左侧目录树任意页面不丢快照；支持 **Follow**（自动跟随）与 **Pin**（锁住当前页）双模式。
- **侧栏与地址表联动**：侧栏显示热力徽章（`W`、`R`、`Δ`、`⚡`、`!`）、筛选（`All`、`Chg`、`Tch`、`!`）与父容器汇总；地址表追加 `Value (A → B)`、`W/R` 列与 `Changed only` 筛选。
- **Static Dump**：切到 **Dump** 标签粘贴 `addr: val`（含无前缀裸 hex）或 hexdump，批量解码非默认值寄存器与枚举名称。
- **导出**：支持导出 Markdown/JSON 差异报告，以及剔除读操作与无效写（no-op）后的精简复现脚本（`writel` / `devmem` / `mw.l`）。

---

## 6. 常见问题与排查

- **Excel 把 `7:0` 变成时间**：请始终使用 `csr_gen init` 生成的模板，并使用方括号写法 `[7:0]`。
- **未缓存公式报错（`E005_UNCACHED_FORMULA`）**：用 Excel/LibreOffice 打开并保存一次，确保写入公式缓存值。
- **IP-XACT 丢失 `mem` 节点（`W_IPXACT_MEM_DROPPED`）**：`peakrdl-ipxact` 不支持同一 `addrmap` 内混排 `reg` 与 `mem`；请拆到独立 `addrmap` 或挂在 Map 层。
- **多 `addrmap` 的 `.rdl`**：使用 `from-rdl --top` 或 `diff --top-old` / `--top-new` 指定顶层。
- **退出码含义**：`0` 成功；`1` 校验/规范错误、`--strict` 告警或 `diff --fail-on-breaking` 发现破坏性变更；`2` PeakRDL/编译错误；`3` CLI 参数/IO/环境错误。
