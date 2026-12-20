# `csr_gen` 完整设计与实现规范（Engineering Specification v1.0）

> 本文档为 `csr_gen` 的唯一完整实现规格书（Single Source of Truth），整合系统边界、双表 Excel 规范、零 VBA 交互式模板（下拉联动 / 自动屏蔽 / 默认值契约）、内置 `access_map.yaml`、全链路精准诊断与 PeakRDL 错误回溯、IR 数据结构、`pyslang` UVM RAL 与 IP-XACT 导入器、CLI 接口及分阶段验收标准，供后续开发与 Agent 直接按图实现。

---

## 1. 项目概述与系统边界

`csr_gen` 是在 **SystemRDL 2.0** 与 **PeakRDL** 生态之外封装的通用 CSR 自动化前端工具。它将工程团队维护的 Excel 表格无损编译为标准 `.rdl` 文本，再调度 PeakRDL 官方后端产出 RTL、UVM RAL、C Header、IP-XACT 与交互式 HTML 网页文档。

### 1.1 核心架构原则
1. **先落标准 `.rdl`，再调 PeakRDL**：采用 `Excel -> IR -> 展开 -> 校验 -> 格式化 .rdl -> PeakRDL` 管线，确保 100% 支持 SystemRDL 2.0 语法、支持清晰 Git Diff 评审，并建立 `.rdl` 到 Excel 单元格的精确反向映射。
2. **双表严格分离**：
   * **Block 表（`@type: block`）**：单 IP 寄存器明细表，产出该 IP 的 `.rdl` 及 RTL / UVM / C Header / 单模块 HTML；禁止挂载外部子模块。
   * **Map 表（`@type: map`）**：子系统 / SoC 层级汇总表，递归挂载下级 Map 表、Block 表、手写 `.rdl`、第三方 IP-XACT（`.xml`）与第三方 UVM RAL（`.sv`/`.f`），负责全层级绝对地址计算、窗口预算/重叠校验并产出交互式总网页与平面地址总表；不负责调度子模块出 RTL。
3. **表即配置，零外部杂项**：不引入强制的项目级 `config.yaml`。Block 表的 RTL 后端参数全部内聚于表头并通过 Excel 下拉菜单约束；默认 `access_map.yaml` 内置打包在工具包内，开箱即用。
4. **100% 继承 PeakRDL 原生能力，v1 严格 0 自研 RTL**：不魔改 PeakRDL 源码，不生成自研 SV Wrapper。高频模式用宏展开与语法糖降噪，长尾特性通过 `RDL_Props` 与 `BIND` 原样透传至 SystemRDL 2.0 及 `peakrdl-regblock` 官方 UDP。
5. **诊断优先（Diagnostics-First）**：所有语法、语义、校验错误一次性收集并精确指向 `(文件, Sheet, 行号, 列号, 列名, 原始输入值)`，附带修复建议与冲突双方坐标；下游 `RDLCompiler`、`pyslang` 与 `peakrdl-ipxact` 抛出的错误自动回溯至源 Excel / SV 坐标及递归挂载链。

### 1.2 v1 能力范围与明确非目标（Non-Goals）

| 能力域 | v1 实现策略 | 边界说明与备注 |
| :--- | :--- | :--- |
| **常规寄存器 / 数组 / 位宽** | 100% PeakRDL 原生 | 原样保留合法标识符大小写；未用 bit 不强制写满 `rsvd` |
| **2/3/4-reg 中断组** | Excel `INTR(...)` 宏展开为标准 RDL | 同表支持任意混搭与顺序；含 `stat` 时展开占位寄存器并在构建报告输出 1 行 SV `assign` 连线模板，不生成 Wrapper |
| **Shadow 寄存器** | 100% 原生 UDP（`buffer_writes` / `buffer_reads`） | **红线说明**：原生 `buffer_writes` 在提交脉冲到来前，软件读回的是当前 Active 值而非未提交 Pending 值（不支持提交前同寄存器 RMW）。外置薄层 Shadow Wrapper 留作 v2 扩展 |
| **硬件计数器（Counter）** | 100% 原生 `counter` | 跨时钟域高速计数由外部逻辑处理后接普通 `RO`（或配 `R:{trigger}` 读锁存） |
| **直连 FIFO / SRAM** | 100% 原生 `external reg` / `external mem` | 自动校验 `external mem` 2 的幂对齐；SRAM ECC 在外部 Wrapper 实现，错包接回中断 |
| **寄存器存储体 Parity** | 100% 原生 `paritycheck` | 支持表头 `@parity` 全局开启与 `RDL_Props` 单字段覆写，顶层输出 `parity_error` |
| **第三方 IP-XACT 接入** | `peakrdl-ipxact` + XML 防撞名预处理 | 完整保留内部层级，总网页可一路下钻至底层字段 |
| **第三方 UVM RAL 接入** | **仅基于 `pyslang` AST 静态解析** | 不做纯 Python 正则降级，不依赖仿真器；覆盖 IEEE 1800.2 全部 25 种 Access 与 `for`/`foreach` 循环展开 |
| **总线接口 Parity（如 APB5）** | **不做（Explicit Non-Goal）** | 统一由外部总线安全桥 / Parity Gasket 处理，本工具仅对接 `peakrdl-regblock` 内置标准 CPUIF |
| **对外客户版脱敏（`--public`）** | **暂不做（Explicit Non-Goal）** | v1 不做 `internal` 字段隐藏与裁剪过滤，后续按需扩展 |
| **Excel 宏（VBA / `.xlsm`）** | **不做（Explicit Non-Goal）** | 严格使用纯 `.xlsx` 标准 OOXML 特性（DataValidation + DefinedName + FormulaRule），兼容 Excel / WPS / LibreOffice / CI |

---

## 2. 系统总体架构与项目目录规划

### 2.1 六阶段编译管线

1. **Stage 1 · Loader（`loader.py`）**：用 `openpyxl` 读取首个可见工作表，按表头有效列宽切片（自动忽略隐藏辅助列 `Z`）；合并单元格仅保留左上角值；执行未缓存公式检测（`E005`）；过滤空行与 `#`/`//` 注释行并保留 1-based 行号与列字母。
2. **Stage 2 · Parser（`syntax.py`, `block_parser.py`, `map_parser.py`）**：读取 `@type` 分流至 Block 状态机或 Map 解析器；解析微语法，对误填屏蔽列报 `W002`，构建带完整 `SourceLoc` 与 `cell_locs` 的 Raw IR。
3. **Stage 3 · Expander（`expander.py`）**：仅针对 Block IR——展开行内 `Enum`、展开 `INTR(...)` 宏、展开 `RSVD(razwi)` / `RSVD(blackbox)`，并按优先级合并 `Access`、`Shadow` 与 `RDL_Props`。
4. **Stage 4 · Validator（`validator.py`）**：通过 `DiagnosticBag` 一次性收集整张表的全部 `ERROR`/`WARN`/`INFO`；执行 4-Pass 字段、地址、对齐、跨符号引用检查及官方 UDP 嗅探。
5. **Stage 5 · Emitter（`emitter.py` + `templates/`）**：使用 Jinja2 渲染格式整洁的标准 `.rdl`，嵌入 `// @src:` 追溯注释并同步构建 `SourceMap: dict[(rdl_path, rdl_line), SourceLoc]`。
6. **Stage 6 · Runner & Importers（`runner.py`, `importers/`）**：
   * 挂载 `TraceableMessagePrinter` 拦截 `RDLCompiler` 错误并反向映射到 Excel 单元格。
   * **Block 流水线**：自动注册 `peakrdl_regblock.udps.ALL_UDPS`，导出 RTL / UVM / C Header / HTML / IP-XACT 与 `stat_assign_hints`。
   * **Map 流水线**：递归构建子模块 DAG（保留 `import_chain`），调度 Block 转换、IP-XACT 防撞名导入与 `pyslang` RAL 导入，拼装顶层 `addrmap`，执行全层级窗口预算与全局重叠终检，导出 `peakrdl-html` 总网页、平面地址总表（`.md`/`.csv`）及可选软件/验证产物。

### 2.2 Python 包目录结构

```text
csr_gen/
├── pyproject.toml                  # Python >= 3.10，依赖声明与 console_scripts 入口 `csr_gen`
├── src/csr_gen/
│   ├── __init__.py
│   ├── cli.py                      # Click / Typer CLI: init, lint, gen, doc
│   ├── diagnostics.py              # SourceLoc, Diagnostic, DiagnosticBag, 终端/JSON 输出, PeakRDL 回溯 Printer
│   ├── models.py                   # Pydantic v2 IR 模型（BlockIR / MapIR 及全部节点）
│   ├── config.py                   # 加载内置 access_map.yaml 及可选 --access-map 覆写
│   ├── data/
│   │   └── access_map.yaml         # 内置读写属性、中断边沿、MEM 权限与 Kind 别名
│   ├── loader.py                   # openpyxl 读取、合并单元格去重、未缓存公式探测、注释行跳过
│   ├── syntax.py                   # 纯函数微语法解析（Kind/RegName/Bits/Reset/Shadow/Props/Size/Offset）
│   ├── block_parser.py             # Block 表行级状态机（Header + Body + REGFILE 嵌套栈 + 屏蔽列检查）
│   ├── map_parser.py               # Map 表解析器（Header + 8 列主体 + 屏蔽列检查）
│   ├── expander.py                 # INTR(...) 宏展开、行内 Enum 展开、RSVD 展开与属性合并
│   ├── validator.py                # Block 4-Pass 静态校验 + Map 循环依赖/预算/重叠校验
│   ├── emitter.py                  # Jinja2 渲染 Block/Map .rdl + 生成 RDL->Excel SourceMap
│   ├── template_gen.py             # `csr_gen init` 生成带 _dropdowns、下拉联动与三层条件格式的模板
│   ├── runner.py                   # Block 导出调度 + Map 递归 DAG 编排 + 地址总表生成
│   ├── importers/
│   │   ├── ipxact_importer.py      # IP-XACT XML 防撞名清洗 + peakrdl-ipxact 导入
│   │   └── ral_importer.py         # 基于 pyslang AST 的 UVM RAL 解析器 + SHA-256 缓存 + RDL 渲染
│   └── templates/
│       ├── block.rdl.j2            # 单模块 SystemRDL 2.0 渲染模板
│       ├── map.rdl.j2              # 子系统/SoC 顶层 addrmap 拼装模板
│       └── addr_summary.md.j2      # 平面地址总表 Markdown 模板
└── tests/
    ├── test_syntax.py              # 微语法单元测试
    ├── test_template_and_defaults.py  # 模板结构、下拉/条件格式、屏蔽列误填与全量默认值测试
    ├── test_diagnostics.py         # 多错误聚合、未缓存公式报错、冲突双坐标、PeakRDL 回溯测试
    ├── test_block_pipeline.py      # Block 解析、INTR 展开、校验规则与 PeakRDL 编译集成测试
    ├── test_map_pipeline.py        # 递归 Map、IP-XACT 防撞名、窗口溢出与重叠测试
    ├── test_ral_importer.py        # pyslang UVM RAL 解析、25 种 Access、for/foreach 展开测试
    └── fixtures/                   # 示例 Block/Map Excel、模拟第三方 IP-XACT 与 UVM RAL 文件
```

### 2.3 运行时依赖

| 依赖项 | 分组 | 用途 |
| :--- | :--- | :--- |
| `openpyxl` | 核心必选 | 读写 `.xlsx`、合并单元格处理、未缓存公式探测、生成下拉与条件格式模板 |
| `pydantic >= 2.0` | 核心必选 | 强类型 IR 与诊断模型 |
| `PyYAML` | 核心必选 | 加载内置与自定义 `access_map.yaml` |
| `Jinja2` | 核心必选 | 渲染 `.rdl` 与地址总表 Markdown |
| `systemrdl-compiler` | 核心必选 | SystemRDL 2.0 编译、校验与地址树遍历 |
| `peakrdl-regblock` | 核心必选 | RTL 导出及官方 UDP（`ALL_UDPS`）注册 |
| `peakrdl-html` | 核心必选 | 交互式总网页文档导出 |
| `peakrdl-ipxact` | 核心必选 | IP-XACT 导入与导出 |
| `pyslang` | 核心必选 | UVM RAL 高精度 AST 解析（未安装且 Map 表引用 `.sv` 时报 `E501`） |
| `peakrdl-uvm` / `peakrdl-cheader` | 推荐必选 | UVM RAL 与 C Header 导出 |

---

## 3. 双表 Excel 规格规范

### 3.1 通用解析规则（`loader.py`）
* **工作表定位**：默认读取工作簿中**第一个可见（`sheet_state == "visible"`）工作表**，自动忽略隐藏的 `_dropdowns` 辅助页。
* **有效列切片**：扫描到主体表头行（A 列忽略大小写等于 `kind`）后，仅按表头列范围（Block 为 `A:K`，Map 为 `A:H`）切片读取，天然忽略隐藏辅助列 `Z`。若表头出现未识别列名，输出 `W001_UNKNOWN_COL`（附模糊匹配建议）。
* **合并单元格规则（关键防坑）**：遍历 `ws.merged_cells.ranges`，仅保留左上角 `(min_row, min_col)` 的值，区域内其余单元格强制置空 `""`，防止续行字段被误判为开启同名新寄存器。
* **未缓存公式检测**：主读取使用 `data_only=True`，同时与 `data_only=False` 对照检查。若单元格在 `data_only=True` 下为 `None` 而公式态以 `=` 开头，立即记录 `E005_UNCACHED_FORMULA` 报错，打印公式原文并提示重新打开保存刷新缓存。
* **行清洗**：单元格值转字符串并 `.strip()`；整行为空或 A 列以 `#`、`//` 开头则跳过；完整保留 1-based Excel 行号 `row_idx` 与列字母。
* **标识符规则**：必须匹配 `^[A-Za-z_][A-Za-z0-9_]*$`，原样保留大小写，且不得命中 SystemRDL 2.0 保留关键字（`addrmap`, `regfile`, `reg`, `field`, `mem`, `signal`, `enum`, `default`, `external`, `internal`, `property`, `struct`, `constraint`, `true`, `false` 等）。

---

### 3.2 Block 表规范（`@type: block`）

固定行号约定：**Row 1–8** 为 `@` 表头区，**Row 9** 为视觉留白行，**Row 10** 为主体表头（冻结 `A11`），**Row 11–510** 为预设 500 行交互区（解析器本身动态定位 `Kind` 表头行，不硬编码死行号）。

#### ① 自包含表头区（Row 1–8，A~C 列）

| 行 | A 列（指令） | B 列（值 / 默认值） | C 列（合法选项 / 说明） | 对应 RDL / PeakRDL 行为 |
| :---: | :--- | :--- | :--- | :--- |
| 1 | `@type` | `block`（必填） | 固定 `block` | 路由至 `block_parser` |
| 2 | `@module` | *(必填)* | 模块描述（写入 `addrmap` 的 `name`/`desc`） | `addrmap {module} { ... };` |
| 3 | `@regwidth` | `32` | `32` / `64` | `default regwidth = {val}; default accesswidth = {val};` |
| 4 | `@reset` | `arst_n` | `async_low`（默认）/ `async_high` / `sync_low` / `sync_high` | 在 `addrmap` 内部顶部生成 `signal { async/sync; activelow/activehigh; cpuif_reset; field_reset; } {name};`（B 列填 `NONE`/`-` 则不生成） |
| 5 | `@cpuif` | `apb4-flat` | `apb4-flat`, `apb3-flat`, `axi4-lite-flat`, `ahb-flat`, `apb4`, `axi4-lite`, `passthrough` | 映射到 `peakrdl_regblock.cpuif` 对应内置类（CLI `--cpuif` 优先级更高） |
| 6 | `@err_if_bad_addr` | `false` | `false` / `true` | 传给 `RegblockExporter.export(..., err_if_bad_addr=...)` |
| 7 | `@err_if_bad_rw` | `false` | `false` / `true` | 传给 `RegblockExporter.export(..., err_if_bad_rw=...)` |
| 8 | `@parity` | `false` | `false` / `true` | 为 `true` 时在 `addrmap` 内部顶部生成 `default paritycheck = true;` |

#### ② 主体 11 列定义（`A:K`）

| 列 | 列名 | 作用域 | 格式与规则 |
| :---: | :--- | :--- | :--- |
| A | **`Kind`** | 块首行 | 留空默认 `REG`（`RegName` 非空时）或续行继承（`RegName` 为空时）；全量枚举见 3.2.③ |
| B | **`Offset`** | 块首行 | 绝对地址 `0x0100`、相对跳过 `+0x10`、或留空按对齐自动顺延 |
| C | **`RegName`** | 块首行 | 合法标识符；支持多维数组与步长 `CH_CFG[4]+=0x10`；`MEM` 行写 `GAMMA_LUT[1024]`（括号内为 `mementries`） |
| D | **`FieldName`** | 字段行 | 合法标识符；`rsvd`/`reserved`/`-` 仅作位域防重叠占位，不生成硬件 |
| E | **`Bits`** | 字段/块 | 字段行：`[7:0]`、`7:0`、`0`、`[0]`；`MEM` 行：位宽整数（留空继承 `@regwidth`）；`RSVD` 行：字节大小如 `0x100`、`4K` |
| F | **`Access`** | 字段/块 | `REG`/`EXT_REG` 查 `field_access`；`INTR` 查 `intr_edge`（留空默认 `POS`）；`MEM` 查 `mem_access`（留空默认 `RW`） |
| G | **`Reset`** | 字段行 | `0x0`、`12'h100`、`1'b0`、十进制整数；`-`/`NONE` 表示无复位属性（受 `reset_policy` 约束） |
| H | **`Shadow`** | 块首行 | 写缓冲 `W` / `W:{trigger}`；读缓冲 `R` / `R:{trigger}`；可分号组合 `W:{t1}; R:{t2}` |
| I | **`Enum`** | 字段行 | 引用 `ENUM` 块名（如 `MODE_E`），或行内简写 `0:IDLE; 1:RUN; 2:ERR` |
| J | **`RDL_Props`** | 块/字段 | 分号分隔的原生 SystemRDL / UDP 属性透传，优先级最高；`PROP` 与 `BIND` 行亦统一填写在此列 |
| K | **`Desc`** | 块/字段 | Markdown 文本描述；若块首行 `FieldName` 留空，则该行 `Desc` 归属寄存器/块级描述，后续行填各字段 |

#### ③ Block 表支持的全部 `Kind` 与展开语义

| `Kind` | 参数 / 别名 | 展开规则与约束 |
| :--- | :--- | :--- |
| `REG`（留空默认） | 无 | 生成标准 `reg { ... } NAME[dims] @ OFFSET += STRIDE;` |
| `EXT_REG` | 无 | 生成 `external reg { ... }`（供 FIFO 握手或外置逻辑）；**禁止**叠加 `Shadow`（`E105`） |
| `INTR(t1,t2,...)` | 别名：`INTR2`, `INTR3`, `INTR4` | 按括号内顺序展开连续多寄存器组 + 作用域末尾原生 `BIND`（详见 3.2.④） |
| `MEM` | 无 | `RegName` 必须带 `[entries]`，`Bits` 填 `memwidth`（默认 `@regwidth`），展开为 `external mem`；**强制校验** 2 的幂对齐（`E201`） |
| `REGFILE` | `REGFILE(external)` / 别名 `EXT_REGFILE` | 开启 `regfile`（或 `external regfile`）作用域并压栈，支持数组与步长，直到 `END_REGFILE` 弹栈 |
| `END_REGFILE` | 无 | 结束当前 `REGFILE` 作用域 |
| `RSVD` | `RSVD`（默认 `gap`）/ `RSVD(razwi)` / `RSVD(blackbox)` | `gap`：仅占地址区间防重叠并推进游标，输出 RDL 注释；`razwi`：展开为 `sw=rw; hw=na; onwrite=wclr;` 且复位 0 的占位寄存器数组，避免开启 `err_if_bad_addr` 时误报总线错；`blackbox`：展开为 `external mem` 撑大空间 |
| `SIGNAL` | 无 | `RegName` 为信号名，`RDL_Props` 为极性/复位属性（留空默认 `activehigh` 并报 `W003`），在当前作用域生成 `signal { ... } {name};` |
| `ENUM` | 无 | `RegName` 为枚举名，本行及续行 `FieldName`=`item_name`、`Reset`=`value`、`Desc`=`desc`，在当前 `addrmap` 内生成 `enum {name} { ... };` |
| `INCLUDE` | 无 | `RegName` 为相对文件路径，在 `.rdl` 顶部输出 `` `include "{path}" `` |
| `PROP` | 无 | `J (RDL_Props)` 列为原生属性声明（如 `lsb0; addressing=compact;`），原样透传至当前作用域（兼容若 `J` 空 `C` 非空则读取并报 `W002`） |
| `BIND` | 无 | `J (RDL_Props)` 列为原生动态引用表达式（如 `CTRL.load_en->hwclr = vsync_commit;`），原样输出到当前作用域末尾（兼容若 `J` 空 `C` 非空则读取并报 `W002`） |

#### ④ `INTR(...)` 宏展开矩阵
合法组件集合：`{"raw", "en", "mask", "stat", "force", "clr", "halten", "haltmask"}`。
* **强制约束**：参数非空、无重复、必须含 `raw`、`en` 与 `mask` 互斥；每个中断事件行必须为 **1-bit**（`msb == lsb`）。
* **组级微调（写在 `INTR` 首行 `RDL_Props`）**：`stride=0x8`（默认 `regwidth // 8`）；`suffix=INT_RAW,INT_EN,...`（长度须等于组件数，否则报 `E104`）。

| Token | 默认后缀 | 字段基础属性（受 `RDL_Props` 覆写前） | 默认复位 | 作用域末尾自动追加的原生 `BIND` / 行为 |
| :--- | :--- | :--- | :---: | :--- |
| `raw`（无 `clr`） | `_RAW` | `sw=rw; hw=w; onwrite=woclr; precedence=hw; {intr_mod};` | `0` | PeakRDL 原生输出 `hwif_out.{RAW}.intr` |
| `raw`（含 `clr`） | `_RAW` | `sw=r; hw=w; precedence=hw; {intr_mod};` | `0` | 清零交由 `clr` 驱动 |
| `en` | `_EN` | `sw=rw; hw=r;` | `0` | `{RAW}.{f}->enable = {EN}.{f};` |
| `mask` | `_MASK` | `sw=rw; hw=r;` | `1` | `{RAW}.{f}->mask = {MASK}.{f};` |
| `force` | `_FORCE` | `sw=w; hw=r; singlepulse=true;` | `0` | `{RAW}.{f}->hwset = {FORCE}.{f};` |
| `clr` | `_CLR` | `sw=w; hw=r; singlepulse=true;` | `0` | `{RAW}.{f}->hwclr = {CLR}.{f};` |
| `halten` | `_HALT_EN` | `sw=rw; hw=r;` | `0` | `{RAW}.{f}->haltenable = {HALT_EN}.{f};` |
| `haltmask` | `_HALT_MASK` | `sw=rw; hw=r;` | `1` | `{RAW}.{f}->haltmask = {HALT_MASK}.{f};` |
| `stat` | `_STAT` | `sw=r; hw=w;` | 无 | 无 RDL 绑定；在构建报告输出 1 行标准 SV `assign` 连线模板 |

#### ⑤ `RDL_Props` 透传、作用域路由与优先级
* **语法**：分号 `;` 分隔；支持 `key=val`、`key`（布尔 `true`）、`!key`（移除前序层生成的属性）。
* **作用域路由**：显式前缀优先（`reg:`、`field:`、`mem:`、`rf:`）；无前缀时命中寄存器白名单（`regwidth`, `accesswidth`, `shared`, `errextbus`, `alignment`, `buffer_writes`, `buffer_reads`, `wbuffer_trigger`, `rbuffer_trigger`）归属当前寄存器，其余归属当前字段。
* **覆盖优先级（低到高）**：`表头默认值` -> `Access 映射 / INTR 宏默认` -> `Shadow 列` -> **`RDL_Props`（含 `!key` 取消，最高）**。

---

### 3.3 Map 表规范（`@type: map`）

固定行号约定：**Row 1–3** 为 `@` 表头区，**Row 4** 为留白行，**Row 5** 为主体表头（冻结 `A6`），**Row 6–505** 为预设 500 行交互区。

#### ① 表头区（Row 1–3，A~C 列）
| 行 | A 列（指令） | B 列（值） | C 列（说明） |
| :---: | :--- | :--- | :--- |
| 1 | `@type` | `map`（必填） | 路由至 `map_parser` |
| 2 | `@module` | *(必填)* | 顶层或子系统 `addrmap` 名称（如 `soc_top`、`isp_subsys`） |
| 3 | `@desc` | *(选填)* | 顶层说明文本（显示在 `peakrdl-html` 首页） |

#### ② 主体 8 列定义（`A:H`）
| 列 | 列名 | 必填性 | 格式示例 | 说明 |
| :---: | :--- | :--- | :--- | :--- |
| A | **`Kind`** | 必填 | `SUBMAP` / `RSVD` / `MEM` | 挂载下级模块、保留地址洞、或片上纯存储窗口（ROM/SRAM） |
| B | **`InstName`** | 必填 | `u_uart[4]+=0x1000` | 实例名，支持数组 `[N]` 与步长 `+=stride` |
| C | **`BaseAddr`** | 选填 | `0x4000_0000` | 相对本层基地址；留空自动顺延为上一项的 `BaseAddr + WindowSize`（首行默认 `0x0`） |
| D | **`WindowSize`** | **必填** | `0x10000` / `64K` / `1M` | 地址预算窗口大小（支持 `K`/`M`/`G` 后缀，强制防溢出校验） |
| E | **`SourceType`** | `SUBMAP` 选填 | `AUTO` / `XLSX` / `RDL` / `IPXACT` / `RAL` | 留空默认 `AUTO`：`.xlsx`->`XLSX`、`.rdl`->`RDL`、`.xml`->`IPXACT`、`.sv`/`.svh`/`.f`->`RAL` |
| F | **`SourcePath`** | `SUBMAP` 必填 | `./isp/isp_awb.xlsx` | 相对当前 Map 表所在目录的路径（或绝对路径） |
| G | **`TopName`** | `SUBMAP` 选填 | `pcie_reg_block` 或 `pcie_blk:axi_map` | 指定 `addrmap` / `memoryMap` / `uvm_reg_block` 名；多 map RAL 支持 `Block:Map` |
| H | **`Desc`** | 选填 | Markdown 文本 | 模块说明、负责人或手册链接，直接渲染到网页与地址总表 |

---

## 4. 零 VBA 交互式模板、自动屏蔽与默认值契约（`template_gen.py`）

### 4.1 隐藏数据源与上下文推导机制
* **隐藏页 `_dropdowns` + `DefinedName`**：所有下拉列表候选值从内置 `access_map.yaml` 动态写入隐藏工作表 `_dropdowns`（`sheet_state = "hidden"`）并注册为工作簿级 `DefinedName`（规避 Excel 内联下拉 255 字符截断及跨表 `IF` 损坏弹窗）。
* **Block 表隐藏辅助列 `Z`**：`ws.column_dimensions["Z"].hidden = True`，`Z10 = "_eff_kind"`，`Z11:Z510` 填充上下文推导公式，实时识别首行与续行所处块类型：
  ```excel
  =IF(A11<>"", UPPER(TRIM(A11)), IF(C11<>"", "REG", IF(COUNTA(D11:K11)>0, Z10, "")))
  ```

### 4.2 全量下拉菜单配置（`DataValidation`）

| 表类型 | 目标区域 | `DefinedName` / 公式 | 候选项清单 | `errorStyle` |
| :--- | :--- | :--- | :--- | :---: |
| **Block 表头** | `B1` (`@type`) | `DV_BLOCK_TYPE` | `block` | `stop` |
| | `B3` (`@regwidth`) | `DV_REGWIDTH` | `32`, `64` | `stop` |
| | `C4` (`@reset` 风格) | `DV_RST_STYLE` | `async_low`, `async_high`, `sync_low`, `sync_high` | `stop` |
| | `B5` (`@cpuif`) | `DV_CPUIF` | `apb4-flat`, `apb3-flat`, `axi4-lite-flat`, `ahb-flat`, `apb4`, `axi4-lite`, `passthrough` | `stop` |
| | `B6:B8` (`@err_*`, `@parity`) | `DV_BOOL` | `false`, `true` | `stop` |
| **Block 主体** | `A11:A510` (`Kind`) | `DV_BLOCK_KIND` | `REG`, `EXT_REG`, `INTR(raw,en)`, `INTR(raw,en,force)`, `INTR(raw,en,stat,force)`, `INTR(raw,mask,clr)`, `MEM`, `REGFILE`, `REGFILE(external)`, `END_REGFILE`, `RSVD`, `RSVD(razwi)`, `RSVD(blackbox)`, `SIGNAL`, `ENUM`, `INCLUDE`, `PROP`, `BIND` | `information` |
| | `F11:F510` (`Access`) | 动态联动公式（见下） | `REG`/`EXT_REG`->`DV_FIELD_ACCESS`；`INTR*`->`DV_INTR_EDGE`；`MEM`->`DV_MEM_ACCESS`；屏蔽行->`DV_EMPTY` | `information` |
| | `H11:H510` (`Shadow`) | `DV_SHADOW` | `W`, `R`, `W:`, `R:` | `information` |
| **Map 表头** | `B1` (`@type`) | `DV_MAP_TYPE` | `map` | `stop` |
| **Map 主体** | `A6:A505` (`Kind`) | `DV_MAP_KIND` | `SUBMAP`, `RSVD`, `MEM` | `stop` |
| | `E6:E505` (`SourceType`) | `DV_SRC_TYPE` | `AUTO`, `XLSX`, `RDL`, `IPXACT`, `RAL` | `stop` |

* **Block 表 `F11:F510`（`Access`）动态下拉公式**：
  ```excel
  =IF(LEFT($Z11,4)="INTR", DV_INTR_EDGE, IF($Z11="MEM", DV_MEM_ACCESS, IF(OR($Z11="REG",$Z11="EXT_REG",$Z11=""), DV_FIELD_ACCESS, DV_EMPTY)))
  ```

### 4.3 自动屏蔽矩阵（列适用性真值表）

图例：**`必填`** = 必填项（活跃行留空柔和标黄）；**`选填`** = 合法选填项（留空走默认值）；**`屏蔽`** = 自动灰底禁用（误填立刻红底报错 + 解析器报 `W002`）。

#### ① Block 表自动屏蔽矩阵（`A:K`）

| 行状态 / `Kind` | `A` Kind | `B` Offset | `C` RegName | `D` FieldName | `E` Bits | `F` Access | `G` Reset | `H` Shadow | `I` Enum | `J` RDL_Props | `K` Desc |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`REG`（首行）** | 选填 | 选填 | **必填** | 选填* | 随D必填 | 随D必填 | 随F策略 | 选填 | 选填 | 选填 | 选填 |
| **`REG`（续行）** | 空 | **屏蔽** | **屏蔽** | **必填** | **必填** | **必填** | 随F策略 | **屏蔽** | 选填 | 选填 | 选填 |
| **`EXT_REG`（首行）** | **必填** | 选填 | **必填** | 选填* | 随D必填 | 随D必填 | 随F策略 | **屏蔽** | 选填 | 选填 | 选填 |
| **`EXT_REG`（续行）** | 空 | **屏蔽** | **屏蔽** | **必填** | **必填** | **必填** | 随F策略 | **屏蔽** | 选填 | 选填 | 选填 |
| **`INTR(...)`（首行）** | **必填** | 选填 | **必填** | 选填* | 随D必填 | 选填(边沿) | 选填 | **屏蔽** | **屏蔽** | 选填 | 选填 |
| **`INTR(...)`（续行）** | 空 | **屏蔽** | **屏蔽** | **必填** | **必填** | 选填(边沿) | 选填 | **屏蔽** | **屏蔽** | 选填 | 选填 |
| **`MEM`** | **必填** | 选填 | **必填** | **屏蔽** | 选填(位宽) | 选填(权限) | **屏蔽** | **屏蔽** | **屏蔽** | 选填 | 选填 |
| **`REGFILE` / `(external)`** | **必填** | 选填 | **必填** | **屏蔽** | **屏蔽** | **屏蔽** | **屏蔽** | **屏蔽** | **屏蔽** | 选填 | 选填 |
| **`END_REGFILE`** | **必填** | **屏蔽** | **屏蔽** | **屏蔽** | **屏蔽** | **屏蔽** | **屏蔽** | **屏蔽** | **屏蔽** | **屏蔽** | 选填 |
| **`RSVD` / `(razwi)` / `(blackbox)`** | **必填** | 选填 | **必填** | **屏蔽** | **必填**(字节) | **屏蔽** | **屏蔽** | **屏蔽** | **屏蔽** | **屏蔽** | 选填 |
| **`SIGNAL`** | **必填** | **屏蔽** | **必填** | **屏蔽** | **屏蔽** | **屏蔽** | **屏蔽** | **屏蔽** | **屏蔽** | 选填(极性) | 选填 |
| **`ENUM`（首行）** | **必填** | **屏蔽** | **必填** | 选填* | **屏蔽** | **屏蔽** | 随D必填 | **屏蔽** | **屏蔽** | **屏蔽** | 选填 |
| **`ENUM`（续行）** | 空 | **屏蔽** | **屏蔽** | **必填** | **屏蔽** | **屏蔽** | **必填** | **屏蔽** | **屏蔽** | **屏蔽** | 选填 |
| **`INCLUDE`** | **必填** | **屏蔽** | **必填** | **屏蔽** | **屏蔽** | **屏蔽** | **屏蔽** | **屏蔽** | **屏蔽** | **屏蔽** | 选填 |
| **`PROP` / `BIND`** | **必填** | **屏蔽** | **屏蔽** | **屏蔽** | **屏蔽** | **屏蔽** | **屏蔽** | **屏蔽** | **屏蔽** | **必填** | 选填 |

*\* 块首行若 `FieldName` 留空仅写块级描述，则该行 `E/F/G/I` 不触发缺项标黄。另外，当 `FieldName` 填 `rsvd`/`reserved`/`-` 时 `F/G/I` 自动灰化；当 `Access` 填 `RO` 时 `G (Reset)` 自动灰化。*

#### ② Map 表自动屏蔽矩阵（`A:H`）

| `Kind` | `A` Kind | `B` InstName | `C` BaseAddr | `D` WindowSize | `E` SourceType | `F` SourcePath | `G` TopName | `H` Desc |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`SUBMAP`** | **必填** | **必填** | 选填 | **必填** | 选填 | **必填** | 选填 | 选填 |
| **`RSVD`** | **必填** | **必填** | 选填 | **必填** | **屏蔽** | **屏蔽** | **屏蔽** | 选填 |
| **`MEM`** | **必填** | **必填** | 选填 | **必填** | **屏蔽** | **屏蔽** | **屏蔽** | 选填 |

### 4.4 三层条件格式规则（`openpyxl` `FormulaRule`）

每列按优先级从高到低绑定 3 层规则（保证 `priority` 严格递增）：
1. **Priority 1 · 误填红框警报**：`AND(<屏蔽公式>, <单元格><>"")` -> 浅红填充 `#FEE2E2` + 深红粗体 `#B91C1C`。
2. **Priority 2 · 屏蔽列自动灰化**：`<屏蔽公式>` -> 浅灰填充 `#E5E7EB` + 暗灰字 `#9CA3AF`。
3. **Priority 3 · 活跃行缺必填项提醒**：`AND(<本列必填条件>, <单元格>="")` -> 淡暖黄填充 `#FEF9C3`（空行保持纯白）。

```excel
# === Block 表各列屏蔽公式（Row 11 为基准，应用至 Row 11:510） ===
# Col B (Offset):
OR(AND($A11="",$C11="",$Z11<>""), $Z11="END_REGFILE", $Z11="SIGNAL", $Z11="ENUM", $Z11="INCLUDE", $Z11="PROP", $Z11="BIND")
# Col C (RegName):
OR(AND($A11="",$C11="",$Z11<>""), $Z11="END_REGFILE", $Z11="PROP", $Z11="BIND")
# Col D (FieldName):
OR($Z11="MEM", LEFT($Z11,7)="REGFILE", $Z11="END_REGFILE", LEFT($Z11,4)="RSVD", $Z11="SIGNAL", $Z11="INCLUDE", $Z11="PROP", $Z11="BIND")
# Col E (Bits):
OR(LEFT($Z11,7)="REGFILE", $Z11="END_REGFILE", $Z11="SIGNAL", $Z11="ENUM", $Z11="INCLUDE", $Z11="PROP", $Z11="BIND")
# Col F (Access):
OR(LEFT($Z11,7)="REGFILE", $Z11="END_REGFILE", LEFT($Z11,4)="RSVD", $Z11="SIGNAL", $Z11="ENUM", $Z11="INCLUDE", $Z11="PROP", $Z11="BIND", LOWER(TRIM($D11))="rsvd", LOWER(TRIM($D11))="reserved", TRIM($D11)="-")
# Col G (Reset):
OR($Z11="MEM", LEFT($Z11,7)="REGFILE", $Z11="END_REGFILE", LEFT($Z11,4)="RSVD", $Z11="SIGNAL", $Z11="INCLUDE", $Z11="PROP", $Z11="BIND", UPPER(TRIM($F11))="RO", LOWER(TRIM($D11))="rsvd", LOWER(TRIM($D11))="reserved", TRIM($D11)="-")
# Col H (Shadow):
OR(AND($A11="",$C11="",$Z11<>""), $Z11="EXT_REG", LEFT($Z11,4)="INTR", $Z11="MEM", LEFT($Z11,7)="REGFILE", $Z11="END_REGFILE", LEFT($Z11,4)="RSVD", $Z11="SIGNAL", $Z11="ENUM", $Z11="INCLUDE", $Z11="PROP", $Z11="BIND")
# Col I (Enum):
OR(LEFT($Z11,4)="INTR", $Z11="MEM", LEFT($Z11,7)="REGFILE", $Z11="END_REGFILE", LEFT($Z11,4)="RSVD", $Z11="SIGNAL", $Z11="ENUM", $Z11="INCLUDE", $Z11="PROP", $Z11="BIND", LOWER(TRIM($D11))="rsvd", LOWER(TRIM($D11))="reserved", TRIM($D11)="-")
# Col J (RDL_Props):
OR($Z11="END_REGFILE", LEFT($Z11,4)="RSVD", $Z11="ENUM", $Z11="INCLUDE")

# === Map 表屏蔽与缺项公式（Row 6 为基准，应用至 Row 6:505） ===
# Col E / F / G 屏蔽: OR(UPPER(TRIM($A6))="RSVD", UPPER(TRIM($A6))="MEM")
# Col B / D 必填提醒: AND($A6<>"", B6="")  |  AND($A6<>"", D6="")
# Col F 必填提醒:     AND(UPPER(TRIM($A6))="SUBMAP", F6="")
```

### 4.5 全量默认值契约表

| 归属 | 字段 / 场景 | `init` 预填 / 留空时的精确解析器行为 |
| :--- | :--- | :--- |
| **Block 表头** | `@type` / `@module` | `init` 预填 `block` / 文件名 stem；解析时**必填无默认**（缺报 `E001`） |
| | `@regwidth` | 默认 `32`（同时作默认 `accesswidth`） |
| | `@reset` | `B` 留空默认 `arst_n`（填 `NONE`/`-` 不生成）；`C` 留空默认 `async_low` |
| | `@cpuif` | 默认 `apb4-flat` |
| | `@err_if_bad_addr` / `@err_if_bad_rw` / `@parity` | 默认 `false` |
| **Block 主体** | `Kind`（`RegName` 非空 / 为空） | 非空默认 `REG`；为空继承活跃块续行（无活跃块报 `E011`） |
| | `Offset`（普通 / `MEM` & `EXT_REGFILE`） | 普通按 `regwidth // 8` 对齐顺延（首项 `0x0`）；`MEM`/`EXT_REGFILE` 按不小于总字节数的最小 2 的幂对齐顺延 |
| | `Bits`（`MEM` / 其他） | `MEM` 留空默认继承 `@regwidth`；普通字段 / `INTR` / `RSVD` **必填无默认** |
| | `Access`（`INTR` / `MEM` / `rsvd` / 普通） | `INTR` 默认 `POS`；`MEM` 默认 `RW`；`rsvd` 允许留空跳过；普通字段 **必填无默认** |
| | `Reset`（按 `reset_policy` & `INTR`） | `zero_only` 默认 `0`；`forbidden`/`optional` 留空等同 `-`；`INTR` 中 `MASK`/`HALT_MASK` 默认 `1`，其余有效项默认 `0`，`STAT` 无复位；`required`（如 `RW`/`W1C`/`RO_CONST`）**必填无默认，绝不静默补 0** |
| | `Shadow` | 留空直通；仅 `W`/`R` 展开为原生 `buffer_writes=true`/`buffer_reads=true` |
| | `INTR(...)` 组参数 | `stride` 默认 `regwidth // 8`；`suffix` 默认大写组件名；`raw` 默认 `precedence=hw` |
| | `RSVD` 无参数 / `SIGNAL` 无属性 | `RSVD` 默认 `gap`；`SIGNAL` 默认 `activehigh` 并报 `W003` 提示显式确认 |
| **Map 表** | `@type` / `@module` / `@desc` | `init` 预填 `map` / stem；`@type`/`@module` 必填，`@desc` 默认 `""` |
| | `Kind` / `InstName` / `WindowSize` | **强制必填无默认**；数组 `[N]` 未写 `+=stride` 时默认 `stride = WindowSize // N`（不整除报 `E406`） |
| | `BaseAddr` | 留空顺延为上一项 `BaseAddr + WindowSize`（首行默认 `0x0`） |
| | `SourceType` / `SourcePath` | `SUBMAP` 下 `SourceType` 默认 `AUTO`，`SourcePath` **必填**；`RSVD`/`MEM` 自动屏蔽 |
| | `TopName`（`SUBMAP` 留空推导） | `XLSX`->子表 `@module`；`RDL`->末个 `addrmap`；`IPXACT`->唯一 `memoryMap`；`RAL`->唯一根 `uvm_reg_block`（若存在多个候选则报 `E502` 列出候选名要求显式指定） |

---

## 5. 内置 `access_map.yaml` 完整规范

文件路径：`src/csr_gen/data/access_map.yaml`（打包进 wheel，日常零配置；可选 `--access-map` 局部覆写）。

```yaml
version: "1.0"

# reset_policy: required(必填数值) | optional(数值或-) | forbidden(须-或空) | zero_only(须0或空补0)
field_access:
  RW:
    desc: "软读写，硬只读（标准配置寄存器）"
    reset_policy: required
    props: { sw: rw, hw: r }
  RW_NA:
    desc: "软读写，硬不访问（纯软件 Scratchpad）"
    reset_policy: required
    props: { sw: rw, hw: na }
  WO:
    desc: "软只写，硬只读"
    reset_policy: required
    props: { sw: w, hw: r }
  RO:
    desc: "软只读，硬直连状态（纯组合输入，不生成 DFF）"
    reset_policy: forbidden
    props: { sw: r, hw: w }
  RO_WE:
    desc: "软只读，硬带写使能锁存（生成 DFF + we）"
    reset_policy: optional
    props: { sw: r, hw: w, we: true }
  RO_CONST:
    desc: "软只读硬件常量（如 VERSION / ID）"
    reset_policy: required
    props: { sw: r, hw: na }
  RW_HW:
    desc: "软硬双向可读写（带硬件写使能 we，默认硬件优先）"
    reset_policy: required
    props: { sw: rw, hw: rw, we: true, precedence: hw }

  W1P:
    desc: "写 1 产生单周期硬件脉冲"
    reset_policy: zero_only
    props: { sw: w, hw: r, singlepulse: true }
  W1C:
    desc: "软件写 1 清零，硬件通过 hwset 置位（避开 hw=w 无 we 每拍覆盖）"
    reset_policy: required
    props: { sw: rw, hw: r, onwrite: woclr, hwset: true, precedence: hw }
  W0C:
    desc: "软件写 0 清零，硬件通过 hwset 置位"
    reset_policy: required
    props: { sw: rw, hw: r, onwrite: wzc, hwset: true, precedence: hw }
  W1S:
    desc: "软件写 1 置位，硬件通过 hwclr 清零"
    reset_policy: required
    props: { sw: rw, hw: r, onwrite: woset, hwclr: true, precedence: hw }
  RW_HWCLR:
    desc: "软件正常读写，硬件可通过 hwclr 清零（如 VSYNC load_en）"
    reset_policy: required
    props: { sw: rw, hw: r, hwclr: true, precedence: hw }
  RC:
    desc: "软件读清零，硬件通过 hwset 置位"
    reset_policy: required
    props: { sw: r, hw: r, onread: rclr, hwset: true, precedence: hw }
  RC_WE:
    desc: "软件读清零，硬件通过 we 写入多 bit 值"
    reset_policy: required
    props: { sw: r, hw: rw, we: true, onread: rclr, precedence: hw }

  CNT_INC:
    desc: "递增计数器，软件可读写清零/预置"
    reset_policy: required
    props: { sw: rw, hw: na, counter: true }
  CNT_RO:
    desc: "递增计数器，软件只读"
    reset_policy: required
    props: { sw: r, hw: na, counter: true }
  CNT_INC_RC:
    desc: "递增计数器，软件读后清零"
    reset_policy: required
    props: { sw: r, hw: na, counter: true, onread: rclr }
  CNT_INC_W1C:
    desc: "递增计数器，软件写 1 清零"
    reset_policy: required
    props: { sw: rw, hw: na, counter: true, onwrite: woclr }
  CNT_UPDN:
    desc: "双向加减计数器（自动暴露 1-bit incr 与 decr 端口）"
    reset_policy: required
    props: { sw: rw, hw: r, counter: true, incrwidth: 1, decrwidth: 1 }

intr_edge:
  POS:       { intr_mod: "posedge intr",   sticky: true }
  NEG:       { intr_mod: "negedge intr",   sticky: true }
  BOTH:      { intr_mod: "bothedge intr",  sticky: true }
  LEVEL:     { intr_mod: "intr",           sticky: true }
  NONSTICKY: { intr_mod: "nonsticky intr", sticky: false }

mem_access:
  RW: { sw: rw }
  RO: { sw: r }
  WO: { sw: w }

kind_aliases:
  INTR2:       "INTR(raw,en)"
  INTR3:       "INTR(raw,en,force)"
  INTR4:       "INTR(raw,en,stat,force)"
  EXT_REGFILE: "REGFILE(external)"
```

---

## 6. 全链路精准报错与错误回溯机制（`diagnostics.py`）

### 6.1 富坐标诊断模型与输出格式

```python
from __future__ import annotations
from typing import Literal
from pydantic import BaseModel, Field

class SourceLoc(BaseModel):
    file: str                          # 源文件路径（.xlsx / .sv / .xml / .rdl）
    sheet: str | None = None           # Excel Sheet 名
    row: int                           # 1-based 行号
    col: str | None = None             # Excel 列字母（如 "E"）或 SV 列号
    col_name: str | None = None        # 语义列名（如 "Bits"、"Offset"）
    context: str | None = None         # 上下文（如 "Reg 'AWB_GAIN' / Field 'gain'"）

class Diagnostic(BaseModel):
    level: Literal["ERROR", "WARN", "INFO"]
    code: str                          # 错误码，如 "E203_ADDR_OVERLAP"
    loc: SourceLoc
    message: str                       # 明确指出“哪里错、为什么错”
    raw_value: str | None = None       # 引发错误的原始单元格或代码文本
    hint: str | None = None            # 可直接照做的修复建议（含 difflib 拼写提示）
    related_loc: SourceLoc | None = None   # 冲突类错误指向另一方坐标
    import_chain: list[SourceLoc] = Field(default_factory=list)  # Map 递归挂载链
```

终端统一输出格式（支持彩色 TTY、非 TTY 自动去色及 `--diag-format json`）：

```text
[ERROR E203_ADDR_OVERLAP] isp_awb.xlsx, Sheet 'Sheet1', Row 18, Col B (Offset) | Reg 'STAT_SUM_R'
  挂载链: soc_top.xlsx (Row 6: u_isp_subsys) -> isp_subsys.xlsx (Row 6: u_isp_awb)
  输入值: "0x0014"
  原因:   寄存器 'STAT_SUM_R' 占用地址 [0x0014, 0x0018)，与上方已定义对象地址区间重叠。
  冲突方: isp_awb.xlsx, Sheet 'Sheet1', Row 16, Col B (Offset) | Reg 'FRAME_CNT' 占用 [0x0010, 0x0018)
  建议:   将 'STAT_SUM_R' 的 Offset 调整至 >= 0x0018，或清空 Offset 列由工具自动顺延。
```

### 6.2 下游工具错误回溯（SourceMap + `TraceableMessagePrinter`）
1. **RDL -> Excel 反向映射**：`emitter.py` 在每个生成节点前输出 `// @src: {file}|{sheet}|{row}|{col}|{context}`，渲染完成后立刻扫描构建内存索引 `SourceMap: dict[(rdl_path, rdl_line), SourceLoc]`（查询块内行号时向上匹配最近标记）。
2. **拦截 PeakRDL 编译器报错**：继承 `systemrdl.messages.MessagePrinter` 覆写 `emit_message(lines, src_ref)`，将 PeakRDL 原生报错同时展示 **原生原因 + `.rdl` 问题行 + 反查到的源 Excel 行列坐标 + `import_chain`**。
3. **包装第三方解析错误**：`pyslang` 语法错通过 `DiagnosticEngine` 提取 `(sv_file, line, col, msg)`、`xml.etree` / `IPXACTImporter` 异常提取 XML 行号，均附加引用它的 Map 行号后统一转成 `Diagnostic` 输出。
4. **遇错不中断 + 抑制级联假错**：单行报错后记录进 `DiagnosticBag` 并继续扫描整表；未知枚举/Access/触发源使用 `difflib.get_close_matches` 在 `hint` 中给出近似候选建议。

### 6.3 全量错误与警告码总表

| 阶段 | 代码 | 级别 | 触发条件与定位要求 |
| :--- | :--- | :---: | :--- |
| **Loader / Parser** | `E001_BAD_HEADER` | ERROR | 缺少 `@type`/`@module`，或 `@type`/`@cpuif`/`@reset` 风格值非法（hint 列出合法值） |
| | `E002_INVALID_IDENT` | ERROR | 非法标识符或命中 SystemRDL 2.0 保留字（精确指到 `RegName`/`FieldName` 列） |
| | `E003_DUPLICATE_NAME` | ERROR | 同作用域重名对象或同寄存器重名字段（`related_loc` 指首次定义行） |
| | `E004_REGFILE_BALANCE` | ERROR | `REGFILE` 未闭合或多余的 `END_REGFILE` |
| | `E005_UNCACHED_FORMULA` | ERROR | 单元格含未求值 Excel 公式（打印公式原文，提示重新打开保存） |
| | `E011_ORPHAN_FIELD` | ERROR | 续行字段找不到归属的活跃寄存器 / `INTR` / `ENUM` 块 |
| | `E012_BAD_SYNTAX` | ERROR | `Kind`、`RegName`、`Bits`、`Reset`、`Shadow`、`Offset`、`Size` 微语法解析失败 |
| | `W001_UNKNOWN_COL` | WARN | 表头出现未识别列名（带 `difflib` 拼写建议） |
| | `W002_IGNORED_MASKED_CELL` | WARN | 在当前 `Kind` 下属于屏蔽列的单元格非空（告知已忽略；`PROP`/`BIND` 填在 `C` 列时提示迁至 `J` 列） |
| | `W003_SIGNAL_DEFAULT_POLARITY` | WARN | `SIGNAL` 行未填 `RDL_Props`，已默认按 `activehigh` 生成，提示显式确认 |
| **Pass 1（字段）** | `E101_BIT_OUT_OF_RANGE` | ERROR | 字段最高位超出显式 `regwidth` |
| | `W101_WIDE_REG_INFERRED` | WARN | 字段最高位大于等于默认 `@regwidth`：自动推导 `regwidth=64; accesswidth=32;`，提醒按需手动配 `Shadow=W/R` |
| | `E102_BIT_OVERLAP` | ERROR | 同寄存器内字段位域重叠（含显式 `rsvd`，`related_loc` 指冲突字段行） |
| | `E103_RESET_INVALID` | ERROR | 复位值溢出位宽，或违反 `access_map.yaml` 的 `reset_policy` |
| | `W103_RESET_WIDTH_MISMATCH` | WARN | Verilog 复位字面量声明位宽与字段位宽不匹配 |
| | `E104_INTR_INVALID` | ERROR | `INTR` 事件非 1-bit、非法边沿、组件列表非法或 `suffix` 数量不匹配 |
| | `E105_EXT_REG_SHADOW` | ERROR | `EXT_REG` 叠加了 `Shadow` 属性 |
| | `E106_UNKNOWN_ACCESS` | ERROR | 未知 `Access` 简写（带 `difflib` 建议） |
| | `W107_PARITY_ON_WIRE` | WARN | 纯组合线网字段（`sw=r; hw=w` 且无 `we`/`wel`）显式开启 `paritycheck` |
| **Pass 2（地址）** | `E201_MEM_UNALIGNED` | ERROR | `MEM` 或 `EXT_REGFILE` 的 `Offset` 未按不小于总字节数的最小 2 的幂对齐（hint 给出建议对齐地址） |
| | `E202_STRIDE_TOO_SMALL` | ERROR | 数组步长 `stride` 小于单元素字节大小 |
| | `E203_ADDR_OVERLAP` | ERROR | 同作用域任意对象（含 `RSVD`）地址区间重叠（打印双方区间与 `related_loc`） |
| | `E204_OFFSET_UNALIGNED` | ERROR | 寄存器偏移未按 `accesswidth // 8` 对齐 |
| | `E205_RSVD_SIZE_INVALID` | ERROR | `RSVD(razwi)`/`RSVD(blackbox)` 字节数不能整除 `regwidth // 8` |
| **Pass 3（引用）** | `E301_BAD_SHADOW_TRIGGER` | ERROR | `Shadow` 触发源未在当前/父作用域声明为 `SIGNAL`/`REG`，或 `SIGNAL` 缺 `activehigh`/`activelow` |
| | `E302_BAD_RESET_SIGNAL` | ERROR | `resetsignal` 引用的信号未声明或缺少 `field_reset` 属性 |
| | `E303_ENUM_INVALID` | ERROR | 引用枚举未定义（带模糊提示），或枚举项最大值超出字段位宽 |
| **Map 与导入** | `E401_CYCLIC_MAP` | ERROR | Map 递归挂载存在环路，打印完整闭环路径 |
| | `E402_BAD_WINDOW_SIZE` | ERROR | `WindowSize` 缺失或非正整数 |
| | `E403_WINDOW_OVERFLOW` | ERROR | 子模块实际占用字节数大于 `WindowSize`（或数组单实例大于 `stride` / 总占大于 `WindowSize`） |
| | `E404_MAP_OVERLAP` | ERROR | 本层或全局绝对地址区间重叠（打印双方 `InstName`、区间与 `related_loc`） |
| | `E405_SOURCE_NOT_FOUND` | ERROR | `SourcePath` 文件不存在（打印解析后的绝对路径与基准目录） |
| | `E406_UNEVEN_ARRAY_STRIDE` | ERROR | Map 数组实例未显式写 `+=stride` 且 `WindowSize` 不能整除数组长度 |
| | `E501_PYSLANG_MISSING` | ERROR | Map 表挂载了 `.sv`/`.f` RAL 但未安装 `pyslang`，提示执行 `pip install pyslang` |
| | `E502_IMPORT_FAILED` | ERROR | IP-XACT XML 或 `pyslang` RAL 解析失败，或自动推导 `TopName` 存在多个候选名 |
| | `W503_RAL_DYNAMIC_BRANCH` | WARN | RAL 中存在无法静态求值的 `if/case` 动态条件或非常规封装调用（输出 SV 行号并附注至网页描述） |

---

## 7. 核心 IR 数据结构（`models.py`）

所有 IR 节点采用 Pydantic v2 强类型定义，携带 `loc` 与单元格级坐标字典 `cell_locs`（用于精确报错到列）：

```python
from __future__ import annotations
from typing import Literal, Union
from pydantic import BaseModel, Field
from .diagnostics import SourceLoc

class KindSpec(BaseModel):
    base: Literal[
        "REG", "EXT_REG", "INTR", "MEM", "REGFILE", "END_REGFILE",
        "RSVD", "SIGNAL", "ENUM", "INCLUDE", "PROP", "BIND", "SUBMAP"
    ]
    args: list[str] = Field(default_factory=list)

class ShadowSpec(BaseModel):
    write_buf: bool = False
    write_trigger: str | None = None
    read_buf: bool = False
    read_trigger: str | None = None

class FieldNode(BaseModel):
    loc: SourceLoc
    cell_locs: dict[str, SourceLoc] = Field(default_factory=dict)  # "bits"/"access"/"reset"/"enum"/"props"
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

class RegNode(BaseModel):
    loc: SourceLoc
    cell_locs: dict[str, SourceLoc] = Field(default_factory=dict)  # "offset"/"regname"/"shadow"/"props"
    name: str
    external: bool = False
    offset: int | None = None
    rel_offset: int | None = None
    array_dims: list[int] = Field(default_factory=list)
    stride: int | None = None
    regwidth: int | None = None
    accesswidth: int | None = None
    shadow: ShadowSpec | None = None
    rdl_props: dict[str, str | bool] = Field(default_factory=dict)
    unset_props: set[str] = Field(default_factory=set)
    fields: list[FieldNode] = Field(default_factory=list)
    desc: str = ""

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

class RsvdNode(BaseModel):
    loc: SourceLoc
    cell_locs: dict[str, SourceLoc] = Field(default_factory=dict)
    name: str
    mode: Literal["gap", "razwi", "blackbox"] = "gap"
    size_bytes: int
    offset: int | None = None
    rel_offset: int | None = None
    desc: str = ""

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

ScopeItem = Union[
    RegNode, IntrGroupNode, MemNode, RsvdNode, RegFileNode,
    SignalNode, EnumNode, BindNode, PropNode
]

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
    entries: list[MapEntry] = Field(default_factory=list)
```

---

## 8. 关键子系统实现细则

### 8.1 微语法解析（`syntax.py`）与宏展开（`expander.py`）
* `syntax.py` 全部实现为无状态纯函数（`parse_kind`, `parse_regname`, `parse_bits`, `parse_reset`, `parse_size`, `parse_offset`, `parse_shadow`, `parse_rdl_props`），出错时抛出含合法格式示例的 `ValueError`，由 Parser 捕获转为带列坐标的 `E012_BAD_SYNTAX`。
* `expander.py` 递归处理 `BlockIR`：
  1. 行内枚举 `0:IDLE; 1:RUN` 展开为当前作用域的 `EnumNode(name=f"{reg.name}_{field.name}_e")`。
  2. `INTR(...)` 展开为 `len(components)` 个 `RegNode`（完整继承原 Excel 行与事件行坐标），并在作用域末尾生成 `BindNode`；含 `stat` 时生成 SV `assign` 模板写入 `stat_assign_hints`。
  3. `RSVD(razwi)` / `RSVD(blackbox)` 展开为对应 `RegNode` / `MemNode`（`size_bytes` 不能整除 `regwidth // 8` 时报 `E205`）；`RSVD(gap)` 保留用于 Pass 2 游标与重叠检查，Emitter 仅输出注释。
  4. 按优先级合并 `field_access` -> `Shadow` -> `RDL_Props` -> 删除 `unset_props`。

### 8.2 RDL 发射器规范（`emitter.py`）
* **严格局部作用域**：所有 `signal`（含 `@reset` 自动生成的默认复位信号）和 `enum` 必须生成在 `addrmap {module} { ... };` **内部**，绝不放在全局顶层，彻底消除 Map 拼装时的跨模块命名冲突。
* **字符串转义**：所有 `desc` 与 `name` 转义 `\` 与 `"`，保留原始换行以支持 `peakrdl-html` 的 Markdown 渲染。
* **嵌入 SourceMap**：每个块、字段、信号、枚举、绑定前写入 `// @src: {file}|{sheet}|{row}|{col}|{context}`，渲染后同步生成 `SourceMap`。

### 8.3 第三方异构导入器（`importers/`）

#### ① IP-XACT 导入器（`ipxact_importer.py`）
* 使用 `xml.etree.ElementTree` 同时兼容 IEEE 1685-2009（`spirit`）与 IEEE 1685-2014（`ipxact`）。
* **防撞名预处理**：读取目标 `<memoryMap>/<name>`（或单 `<addressBlock>/<name>`），按 `TopName`（未指定时用 `ipxact_{stem}_{hash6}`）重写为唯一类型名，写入缓存 `.csr_gen_cache/ipxact/` 后调用 `IPXACTImporter(rdlc).import_file(...)`。若 XML 含多个 `memoryMap` 且未填 `TopName`，报 `E502` 并列出全部候选名。

#### ② UVM RAL 静态解析器（`ral_importer.py`，纯 `pyslang` 后端）
1. **加载与预编译**：延迟 `import pyslang`（缺失即报 `E501_PYSLANG_MISSING`）。支持单 `.sv`/`.svh` 或 `.f` 文件列表（解析 `+incdir+`、`-f`、`+define+K=V`），并透传 CLI `-D MACRO=VAL`。自动注入轻量级 UVM 基类声明 stub，无需用户提供完整 UVM 源码库即可构建干净 AST。
2. **符号表与继承解析**：遍历 `ClassDeclarationSyntax`，识别直接或传递继承自 `uvm_reg`、`uvm_mem`、`uvm_reg_block` 的类；提取类内 `localparam`/`parameter`、成员变量及静态数组维度（如 `rand dma_ch_blk ch[4];`）；抓取声明上方紧邻的 `//` 或 `/* */` 注释作为 `desc`。
3. **方法体 AST 提取与静态循环求值**：
   * `uvm_reg`：解析 `new()` 位宽与 `build()` 内所有 `.configure(...)`（兼容位置参数与具名参数 `.size(...)`）。
   * `uvm_mem`：解析 `new()` 的 `(entries, n_bits, access)`。
   * `uvm_reg_block`：解析 `create_map(...)`、`add_reg(...)`、`add_mem(...)`、`add_submap(...)`；支持 `TopName` 为 `BlockName:MapName` 选择特定 map（默认 `default_map`）；若 `add_reg(..., "RO")` 收紧权限则与字段级取交集。
   * **静态循环与数组折叠**：对 `for (int i = S; i < E; i += STEP)` 和 `foreach (arr[i])` 进行常量界展开，安全求值 SV 字面量（`32'h100`, `'h40`, `8'b1010`）与偏移算术表达式。展开后同类同前缀实例若偏移严格等差，**折叠为 SystemRDL 原生数组** `ch_blk ch[4] @ 0x100 += 0x40;`；偏移不规则则逐个展开为 `ch_0`, `ch_1`，绝不算错地址。
   * **动态分支诚实报警**：遇到无法静态求值的 `if (cfg.xxx)` 分支或未知封装函数调用时，输出 `W503_RAL_DYNAMIC_BRANCH`（附 SV 行号）并在生成模块的 `desc` 中附注提示。
4. **IEEE 1800.2 全部 25 种 UVM Access 映射表**：

| UVM Access | SystemRDL 属性 | UVM Access | SystemRDL 属性 |
| :--- | :--- | :--- | :--- |
| `RW` | `sw=rw;` | `RO` | `sw=r;`（若 `has_reset==0` 补 `hw=w;`） |
| `WO` | `sw=w;` | `NOACCESS` | `sw=na;` |
| `W1C` | `sw=rw; onwrite=woclr;` | `W0C` | `sw=rw; onwrite=wzc;` |
| `W1S` | `sw=rw; onwrite=woset;` | `W0S` | `sw=rw; onwrite=wzs;` |
| `W1T` | `sw=rw; onwrite=wot;` | `W0T` | `sw=rw; onwrite=wzt;` |
| `WC` | `sw=rw; onwrite=wclr;` | `WS` | `sw=rw; onwrite=wset;` |
| `RC` | `sw=r; onread=rclr;` | `RS` | `sw=r; onread=rset;` |
| `WRC` | `sw=rw; onread=rclr;` | `WRS` | `sw=rw; onread=rset;` |
| `W1SRC` | `sw=rw; onwrite=woset; onread=rclr;` | `W1CRS` | `sw=rw; onwrite=woclr; onread=rset;` |
| `W0SRC` | `sw=rw; onwrite=wzs; onread=rclr;` | `W0CRS` | `sw=rw; onwrite=wzc; onread=rset;` |
| `WSRC` | `sw=rw; onwrite=wset; onread=rclr;` | `WCRS` | `sw=rw; onwrite=wclr; onread=rset;` |
| `WO1` | `sw=w1;` | `W1` | `sw=rw1;` |
| `WOC` | `sw=w; onwrite=wclr;` | `WOS` | `sw=w; onwrite=wset;` |

5. **缓存**：按所有输入 `.sv`/`.f` 文件内容及 `-D` 宏计算 SHA-256，落地至 `.csr_gen_cache/ral/{hash12}_{top}.rdl`（含 `// @src:` SV 行号标记）复用。

### 8.4 Runner 调度与 PeakRDL 集成（`runner.py`）
* **官方 UDP 自动注册**：每次构造 `RDLCompiler` 时挂载 `TraceableMessagePrinter`，并统一循环调用 `rdlc.register_udp(udp, soft=False)` 注册 `peakrdl_regblock.udps.ALL_UDPS`。
* **Block 导出（`gen`）**：读取表头 `cpuif`、`err_if_bad_addr`、`err_if_bad_rw`（允许 CLI 覆盖）；按 `--targets` 导出 `rdl`、`rtl`（`RegblockExporter` + `hwif_report`）、`html`、`cheader`、`uvm`、`ipxact`；若存在 `stat_assign_hints`，在终端高亮打印并写入 `{out_dir}/{module}_integration_hints.txt`。
* **Map 递归汇总（`doc`）**：
  1. 递归扫描 Map 树，做循环依赖检查（`E401`）与拓扑排序，按 `(source_path, top_name)` 去重。
  2. 自底向上准备全部依赖（Block `.xlsx` -> `.rdl`、IP-XACT `.xml` -> 防撞名清洗、RAL `.sv` -> `pyslang` `.rdl`、下级 Map -> `.rdl`；`RSVD`/`MEM` 渲染为 `external mem` 占位）。
  3. 顶层 `elaborate(top_def_name=root_map.name)` 后，读取所有子节点的真实 `node.size`，执行 `E403_WINDOW_OVERFLOW` 与 `E404_MAP_OVERLAP` 终检。
  4. 默认输出：
     * `{out_dir}/html/`：`peakrdl-html` 交互式总网页；
     * `{out_dir}/rdl/`：拼装后的全部 `.rdl`；
     * `{out_dir}/{module}_addr_map.md` 与 `.csv`：全层级平面地址总表（列：`Hierarchy | Instance | Type | StartAddr | EndAddr | ActualSize | WindowSize | Utilization | Source | Desc`）。
  5. 通过 `--targets` 支持额外导出全芯片 `cheader`、`uvm`（默认 `reuse_class_definitions=True`）、`ipxact`。

---

## 9. CLI 接口与退出码规范（`cli.py`）

```bash
# 1. 生成带下拉联动、自动屏蔽、默认值预填与可选示例数据的标准模板
csr_gen init <output.xlsx> --type block|map [--with-examples]

# 2. 纯静态校验（自动识别 block/map，适合 Git pre-commit / CI）
csr_gen lint <input.xlsx> [--access-map custom.yaml] [--strict] [--diag-format text|json]

# 3. Block 表生成（单 IP 产出 .rdl + RTL + 可选文档/验证产物）
csr_gen gen <block.xlsx> -o <out_dir> \
    [--targets rdl,rtl,html,cheader,uvm,ipxact] \
    [--cpuif apb4-flat] [--err-if-bad-addr true|false] [--err-if-bad-rw true|false] \
    [--access-map custom.yaml] [--diag-format text|json]

# 4. Map 表递归汇总（算地址、防重叠、出总网页与地址总表）
csr_gen doc <map.xlsx> -o <out_dir> \
    [--targets html,summary,rdl,cheader,uvm,ipxact] \
    [-D MACRO=VAL ...] [--diag-format text|json]
```

| 退出码 | 含义 |
| :---: | :--- |
| `0` | 成功（无 `ERROR`；开启 `--strict` 时需同时无 `WARN`） |
| `1` | 表格语法、静态校验、窗口溢出或地址重叠失败 |
| `2` | PeakRDL 编译或后端导出异常（已通过 SourceMap 回溯源坐标） |
| `3` | CLI 参数、文件 I/O 或缺少 `pyslang` 等环境错误 |

---

## 10. 分阶段实施计划与验收标准（Agent Execution Plan）

开发 Agent 按以下 5 个里程碑顺序推进，每个里程碑的 `pytest` 用例必须 100% 通过后方可进入下一阶段：

| 里程碑 | 交付模块 | 核心验收测试与通过条件 |
| :--- | :--- | :--- |
| **M1 · 诊断、模板与 Block 前端** | `pyproject.toml`, `diagnostics.py`, `data/access_map.yaml`, `models.py`, `config.py`, `loader.py`, `syntax.py`, `block_parser.py`, `expander.py`, `validator.py`, `template_gen.py` | 1) `test_syntax.py` 100% 覆盖全部微语法；<br>2) `test_template_and_defaults.py` 验证 `_dropdowns`、`DefinedName`、隐藏列 `Z`、动态 `Access` 下拉、三层条件格式优先级、屏蔽列误填报 `W002`、以及极简留空表全量默认值回归与必填项拦截；<br>3) `test_diagnostics.py` 单张表塞入 10+ 类错误（含未缓存公式 `E005`、位域/地址重叠、重名、`MEM` 未对齐、复位溢出），验证一次 `lint` 全量报出且精确到 `(Sheet, Row, Col, 列名, 原值)` 与双方行号。 |
| **M2 · Block 发射与 PeakRDL 闭环** | `emitter.py`, `templates/block.rdl.j2`, `runner.py`（Block + `TraceableMessagePrinter`）, `cli.py`（`init`/`lint`/`gen`） | 1) 用 `csr_gen init --type block --with-examples` 生成覆盖普通 `REG`、数组、定点数 UDP、VSYNC `W:` Shadow、EOF `R:` Shadow、64-bit 饱和计数器、同表混用 `INTR(raw,en)`+`INTR(raw,en,force)`+`INTR(raw,en,stat,force)`、`EXT_REG`(FIFO)、`MEM`(SRAM)、`RSVD(razwi)`、`@parity=true`、`BIND` 的样表，实测 `csr_gen gen` 调通 `RDLCompiler` + `regblock` + `html` + `cheader` + `uvm` 零报错；<br>2) 验证生成的 SV 含预期复位口、`parity_error`、`external` 握手口与 `stat_assign_hints`；<br>3) 在 `BIND` 注入前端不拦截的非法 RDL 语句，验证 `TraceableMessagePrinter` 准确回溯到 Excel 原行。 |
| **M3 · Map 递归汇总与 IP-XACT** | `map_parser.py`, `importers/ipxact_importer.py`, `templates/map.rdl.j2`, `templates/addr_summary.md.j2`, `runner.py`（Map）, `cli.py`（`doc`） | 1) 构造 3 层递归 `soc_top_map.xlsx -> isp_subsys_map.xlsx`（2 个 Block + `u_uart[4]+=0x1000`）+ 2 份同叫 `default_map` 的 IP-XACT XML + `RSVD`；<br>2) 验证撞名 XML 防冲突导入成功；验证 `E401`（环路）、`E403`（溢出）、`E404`（重叠）准确拦截且子表报错携带完整 `import_chain`；<br>3) 验证 `peakrdl-html` 可一路下钻至底层字段，且 `addr_map.md`/`.csv` 地址与 PeakRDL 完全一致。 |
| **M4 · `pyslang` UVM RAL 导入器** | `importers/ral_importer.py`, `tests/test_ral_importer.py` | 1) 构造含嵌套 `uvm_reg_block`、25 种 Access、`uvm_mem`、`` `define ``、`localparam`、`for`/`foreach` 循环（等差折叠 + 非等差展开）、`Block:Map` 指定及动态 `if (cfg.en)` 分支的模拟 RAL；<br>2) 验证地址树 100% 精确、`W503` 正确报警并附注网页描述、故意破坏 SV 语法时报精确 SV 行号 + Map 挂载链；<br>3) 挂入 M3 的 `soc_top_map.xlsx` 跑通端到端 `csr_gen doc`。 |
| **M5 · 工程收尾与文档交付** | `README.md` 及全套回归测试 | 编写快速上手、双表填表速查、错误码排查表与 CI 集成示例；执行 `pip install -e .` 与全套 `pytest` 全绿无残留临时文件。 |