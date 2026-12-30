# csr_gen 开发文档

> 版本 `1.1.0` · [English](developer-guide.md) · [用户手册](user-guide.zh-CN.md) · [LLM 指南](../llms.txt)

本文档面向维护者与贡献者，说明仓库架构、模块职责、离线 HTML/Trace Workbench 前端实现约束、测试方法及发版流程。

---

## 1. 开发环境搭建

```bash
git clone https://github.com/NuIIDEATH/soc_csr_gen.git
cd soc_csr_gen
uv venv --python 3.12 .venv
uv pip install -e ".[dev]"

# 常用检查
.venv/bin/ruff check .
.venv/bin/pytest -q
./examples/run.sh
uv build --offline
```

可选工具：
- `node`：运行 `tests/test_offline_html_workbench.py` 中的 JS 引擎单测。
- `verilator` / `gcc`：可选 RTL 与 C 头文件检查（见 [examples/README.md](../examples/README.md)）。

---

## 2. 总体架构

```text
Block / Map .xlsx
   │
   ▼
loader.py              ── OpenPyXL 双模式读取（data_only=True/False）、@type Sheet 自动识别
   │
   ▼
block_parser.py /      ── 微语法解析（syntax.py）、逐行解析与 SourceLoc 记录
map_parser.py
   │
   ▼
expander.py            ── INTR 展开、Kind 别名、属性继承与 access_map.yaml 策略应用
   │
   ▼
validator.py           ── 静态校验（位段重叠、对齐、复位、触发器、枚举）
   │
   ▼
emitter.py +           ── Jinja2 模板渲染（block.rdl.j2 / map.rdl.j2）+ 行级 SourceMap
templates/*.j2
   │
   ▼
runner.py /            ── SystemRDL 编译、外部导入（IP-XACT / pyslang RAL）、PeakRDL 后端
map_runner.py
   │
   ├── offline_html.py ── 单文件离线 HTML 打包 + templates/{instances,reference,workbench}.{js,css}
   └── publish.py      ── 暂存区原子替换、失败回滚与 .csr_gen_manifest.json 清理
```

---

## 3. 源码模块索引（`src/csr_gen/`）

| 模块 / 资源 | 职责 |
| :--- | :--- |
| `__init__.py` | 包版本号（`__version__ = "1.1.0"`，需与 `pyproject.toml` 同步） |
| `cli.py` | Click 命令行入口：`init`、`lint`、`gen`、`doc`、`from-rdl`、`diff`、`textconv`、`ref` |
| `config.py` | 加载与校验 `data/access_map.yaml` 及用户 `--access-map` 覆写 |
| `data/access_map.yaml` | 20 种内置字段访问策略、`intr_edge`、`mem_access`、`kind_aliases` |
| `models.py` | Block / Map、寄存器、字段、枚举、信号等 Pydantic IR 模型 |
| `diagnostics.py` | `SourceLoc`、`SourceMap`、`DiagnosticBag` 与文本/JSON 格式化 |
| `syntax.py` | 位段、偏移/容量、Verilog 字面量、数组/步长与 `RDL_Props` 微语法解析 |
| `loader.py` | 安全读取 Excel、合并单元格/未缓存公式检测（`E005`）、Sheet 发现 |
| `block_parser.py` | 解析 Block 表（第 1–8 行元数据 + `A:K` 数据）并保存 `cell_locs` |
| `map_parser.py` | 解析 Map 表（第 1–3 行元数据 + `A:H` 数据） |
| `expander.py` | 展开 `INTR(...)`、解析 `ENUM`/`SIGNAL`/别名、执行属性级联 |
| `validator.py` | 静态语义检查（`E101`–`E303`、`W101`–`W108`） |
| `emitter.py` | 通过 `templates/block.rdl.j2` / `map.rdl.j2` 输出带 `@src` 注释的 SystemRDL 2.0 |
| `runner.py` | 单 Block 的 `lint`/`gen` 编排及 PeakRDL 后端调用 |
| `map_runner.py` | Map 递归编译、环/重叠/越界校验（`E401`–`E406`）与 `manifest.json` 输出 |
| `importers/ipxact_importer.py` | IP-XACT `.xml` 导入封装 |
| `importers/ral_importer.py` | 基于 `pyslang` AST 的 UVM RAL（`.sv`/`.svh`/`.f`）静态分析导入 |
| `rdl_to_excel.py` | `.rdl` 反向转标准样式 `.xlsx`（`from-rdl`） |
| `differ.py` | 跨格式（`.xlsx`/`.rdl`）语义 ABI 差异引擎（`BREAKING` / `SAFE`） |
| `textconv.py` | 确定性纯文本 Excel 渲染器（供 Git `diff.csr.textconv` 使用） |
| `template_gen.py` & `sheet_design.py` | 零 VBA 模板生成（下拉、5 层条件格式、`OVERVIEW`、`LEGEND`、`Guide`） |
| `offline_html.py` | 将 PeakRDL-html 打包为单文件 `file://` 可用 `index.html` 并注入硬件语义元数据 |
| `publish.py` | 暂存发布、失败回滚与基于 manifest 摘要的过期产物清理 |

---

## 4. 离线 HTML 与 Trace Workbench 实现约定

`src/csr_gen/templates/` 下的前端资源**必须保持 100% 离线、零外部 JS/CSS 依赖**。

| 文件 | 作用 |
| :--- | :--- |
| `instances.js` | 侧栏树数组展开（超过 2,048 节点自动退回懒加载/稀疏树），暴露 `window.csrSidebar` |
| `reference.css` | 明暗主题变量、手册排版、交互位图与打印样式 |
| `reference.js` | 寄存器/地址页增强、交互位图、实时位差异、Snippet Copy、`syncTraceBannerAndReg()`、`syncTraceAddressTable()` |
| `workbench.css` | 三栏停靠布局、右上角 Trace 开关、刻度条、虚拟滚动行、统一表单控件与侧栏热力徽章 |
| `workbench.js` | 纯 `BigInt` 引擎（`TraceParser`、`AddrResolver`、`ReplayEngine`、`TraceLinter`、`DumpDecoder`、`exportReplayScript`）、`window.csrTraceSession`、拖选与偏好持久化 |

### 关键开发约束

1. **纯 `BigInt` 计算**：地址与 32/64 位寄存器值禁止转为 JS `Number` 做位运算。
2. **禁止污染 `RegValueRegistery`**：`syncTraceBannerAndReg()` 更新 `editor.value` 时需用 `suppressEditorHook = true` 包裹 `update_field_value_testers()`，清空 `activeReg.lastDeltaBits = []`，设置 `lastVal` 后直接调用 `refreshBits(true)`。
3. **SystemRDL 内建属性默认值**：在 Python（如 `differ.py`、`offline_html.py`）中读取 `sw`、`hw`、`resetsignal` 等内建属性时，**不要传 `default=None`**，否则会覆盖 SystemRDL 的默认语义。
4. **`Isolate` 重放缓存**：`ReplayEngine.getIsolated(fromIdx)` 使用 `idxOffset = fromIdx` 缓存子引擎，保证事件/blame/诊断下标与原始日志行严格对齐。
5. **Node.js 可测性**：`workbench.js` 挂载 `globalThis.__csrWorkbench`，并在 `typeof document === "undefined"` 时提前返回。
6. **`file://` 安全性**：`localStorage` 读写必须用 `try/catch` 包裹；内嵌脚本数据需转义 `</script`（见 `offline_html.py`）。

---

## 5. 常见开发任务

### 新增访问策略
1. 在 `src/csr_gen/data/access_map.yaml` 的 `field_access` 中新增条目。
2. 明确 `reset_policy`（`required`/`optional`/`forbidden`/`zero_only`）与 SystemRDL `props`。
3. 在 `tests/test_block_features_matrix.py` 补充测试（如需展示可同步更新 `examples/inputs/access_demo.xlsx`）。

### 新增诊断码
1. 使用 `bag.error(code, loc, message, ...)` 或 `bag.warn(...)` 上报，优先传入精细的 `cell_locs` 位置。
2. 在 `README.md` 的 `Diagnostics Reference` 表中同步登记。
3. 编写 pytest 断言诊断码与 `loc.row`。

### 测试与浏览器验证
- 全量单测：`.venv/bin/pytest -q`（含 Node.js 前端引擎测试）。
- 代码检查：`.venv/bin/ruff check .`。
- 打包验证：`uv build --offline`，确认 wheel 内包含全部模板与 `data/access_map.yaml`。
- **无头 Chromium CDP**：修改 `offline_html.py` 或前端模板后，应在 `examples/build/vision/html/index.html` 与 `examples/build/soc/html/index.html` 上实测，确认 0 console error 与 0 未捕获异常。

---

## 6. 发版检查清单

1. 同步更新 `pyproject.toml` 中的 `version` 与 `src/csr_gen/__init__.py` 中的 `__version__`（以及测试中的版本断言）。
2. 执行 `.venv/bin/ruff check . && .venv/bin/pytest -q`。
3. 执行 `./examples/run.sh`。
4. 执行 `uv build --offline` 并核对 `.venv/bin/csr_gen --version`。
5. 提交、打标签（`git tag -a vX.Y.Z -m "Release vX.Y.Z"`）并推送 `main` 与标签。
