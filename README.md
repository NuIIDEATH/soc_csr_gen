<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/readme/hero-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="./assets/readme/hero-light.svg">
    <img src="./assets/readme/hero-light.svg" width="100%" alt="csr_gen — Author chip registers in zero-VBA Excel and compile once to SystemRDL 2.0, SystemVerilog RTL, UVM RAL, C headers, IP-XACT, and offline HTML + Trace Workbench">
  </picture>
</p>

<p align="center">
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/Version-1.1.0-0D9488?style=flat-square" alt="Version 1.1.0"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-2563EB?style=flat-square" alt="License: MIT"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.10+"></a>
  <a href="https://systemrdl.org"><img src="https://img.shields.io/badge/SystemRDL-2.0%20%7C%20PeakRDL-4F46E5?style=flat-square" alt="SystemRDL 2.0 and PeakRDL"></a>
  <a href="examples/output/soc/html/index.html"><img src="https://img.shields.io/badge/Offline%20HTML-Trace%20Workbench-059669?style=flat-square" alt="Offline HTML and Trace Workbench"></a>
</p>

<p align="center">
  <a href="docs/user-guide.md"><strong>User Guide</strong></a> ·
  <a href="docs/user-guide.zh-CN.md"><strong>用户手册</strong></a> ·
  <a href="docs/developer-guide.md">Developer Guide</a> ·
  <a href="docs/developer-guide.zh-CN.md">开发文档</a> ·
  <a href="examples/README.md">Examples</a> ·
  <a href="llms.txt"><code>llms.txt</code></a>
</p>

---

`csr_gen` turns clean, zero-VBA Excel register specifications into **SystemRDL 2.0** and compiles them through the **PeakRDL** ecosystem into SystemVerilog RTL, UVM RAL, C headers, IP-XACT, SoC address maps, and a **single-file offline HTML datasheet with a docked Trace Workbench**.

## See It in Action

### Interactive Register Datasheet & Bit Layout

Double-click `html/index.html` to browse and search offline with zero external dependencies. Click any field bar to locate its row, flip individual bits to inspect live diffs against reset, and copy ready-to-run `C RMW`, `devmem`, `mw.l`, or `mwr` snippets.

<p align="center">
  <img src="./docs/images/html_register_bitmap.png" width="100%" alt="Interactive offline HTML register datasheet showing 32-bit bit layout, live diff chips, inline field descriptions, and C RMW snippet copy">
</p>

### Docked 3-Pane Offline Trace Workbench

Click **Trace** in the top-right breadcrumb bar (or press `T`), or drop any `.log` / `.txt` / `.csv` file anywhere on the page. Replay bus logs with HW semantics (`W1C`, `W1P`, `RW1`, `RC`, `RO`, Shadow buffers), select `[A, B]` ranges by clicking, `Shift+Click`, or dragging the `#` gutter / 10px scrubber, and trace every field change back to its exact log line.

<p align="center">
  <img src="./docs/images/html_trace_workbench.png" width="100%" alt="3-pane docked offline Trace Workbench showing sidebar heat badges, register bit diff with field blame pill, and [A, B] range timeline with diagnostics">
</p>

### SoC Address Map with Live Trace Overlay

Recursive `Map` sheets aggregate child Maps, Block `.xlsx` specs, handwritten `.rdl`, IP-XACT `.xml`, and UVM RAL (`.sv`/`.svh`/`.f`). During a Trace session, address map pages show live `Value (A → B)` and `W/R` rollups per subsystem.

<p align="center">
  <img src="./docs/images/html_soc_addrmap.png" width="100%" alt="SoC top-level offline HTML address map with live Value (A to B) and W/R container rollups alongside the docked Trace Workbench">
</p>

---

## Install & First Run

Requires Python `3.10+` (`3.12` recommended).

```bash
git clone https://github.com/NuIIDEATH/soc_csr_gen.git
cd soc_csr_gen
uv venv --python 3.12 .venv
uv pip install -e ".[dev]"
. .venv/bin/activate
```

### Common Workflows (Block, SoC, Reverse & Diff)

```bash
# 1. Create pre-formatted zero-VBA Excel templates
csr_gen init demo_isp.xlsx --type block --with-examples --module demo_isp
csr_gen init soc_top.xlsx --type map --with-examples

# 2. Static lint (auto-detects Block / Map; exact row/col diagnostics)
csr_gen lint demo_isp.xlsx --strict
csr_gen lint soc_top.xlsx --strict --diag-format json -D EXTRA=1

# 3. Compile single IP Block (RTL, UVM RAL, C header, IP-XACT, offline HTML)
csr_gen gen demo_isp.xlsx -o out/demo_isp --targets all

# 4. Compile recursive SoC Map (HTML, address summary, RDL manifest, C, UVM)
csr_gen doc soc_top.xlsx -o out/soc_top --targets html,summary,rdl -D EXTRA=1

# 5. Reverse RDL -> Excel, semantic ABI diff, and Git textconv
csr_gen from-rdl ip.rdl -o ip.xlsx --force
csr_gen diff old_ip.rdl new_ip.xlsx --format md --fail-on-breaking
csr_gen textconv demo_isp.xlsx
```

Or run the full checked-in SoC example suite (`vision`, `access_demo`, `channels`, `soc`) right away:

```bash
./examples/run.sh
```

Then open `examples/build/soc/html/index.html` (or the checked-in [SoC offline HTML](examples/output/soc/html/index.html)) directly in a browser. See the [Examples Guide](examples/README.md) for a full walkthrough.

---

## Architecture & Pipeline

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/readme/pipeline-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="./assets/readme/pipeline-light.svg">
    <img src="./assets/readme/pipeline-light.svg" width="100%" alt="csr_gen architecture pipeline: Block and Map Excel sheets plus external RDL, IP-XACT, and UVM RAL imports flow through csr_gen validation and SystemRDL 2.0 emission into PeakRDL outputs">
  </picture>
</p>

```text
Excel (.xlsx) ──► Loader ──► Parser ──► Expander ──► Validator ──► Emitter (.rdl + SourceMap) ──► PeakRDL Backends
                                                                                                    ├── rtl (SV + hwif.rpt)
                                                                                                    ├── html (offline + Workbench)
                                                                                                    ├── cheader (.h)
                                                                                                    ├── uvm (_ral.sv)
                                                                                                    ├── ipxact (.xml)
                                                                                                    └── summary (.md / .csv)
```

### Zero-VBA Dual-Sheet Excel Authoring

Every template generated by `csr_gen init` includes hidden dropdown validation, `@` text formatting (so `7:0` never turns into a timestamp), 5-layer conditional formatting, live `OVERVIEW` counters, `LEGEND` badges, column-header-only hover comments, and a built-in English `Guide` tab.

**Block Sheet (`@type: block`)** — single-IP registers, 20 built-in access policies, `INTR` groups, shadow buffering, `REGFILE`, `MEM`, `SIGNAL`, `ENUM`, `BIND`:

<p align="center">
  <img src="./docs/images/excel_block_sheet.png" width="100%" alt="vision.xlsx Block sheet showing metadata header, OVERVIEW counters, LEGEND, and color-coded SIGNAL, REG, INTR, EXT_REG, RSVD, MEM, and BIND rows">
</p>

**Map Sheet (`@type: map`)** — subsystem & SoC integration mounting `XLSX`, `RDL`, `IPXACT`, and `RAL` (`pyslang` AST) with automatic cycle, overlap, and window-overflow checks:

<p align="center">
  <img src="./docs/images/excel_map_sheet.png" width="100%" alt="soc.xlsx Map sheet showing metadata header, summary counters, and SUBMAP, RSVD, and MEM window definitions">
</p>

---

## Core Capabilities

- **Offline HTML & Trace Workbench** — Self-contained single-file `index.html` (`file://`-safe, native MathML for `$...$`). Persistent `csrTraceSession` across page navigation (`Follow` / `Pin`), sidebar filters (`All` / `Chg` / `Tch` / `!`), sparse-tree fallback above 2,048 nodes, `Accum` vs `Isolate` range replay, Shadow `Active` / `Pending` preview, Static Dump decoder, and pruned replay script export (`writel` / `devmem` / `mw.l`).
- **Semantic ABI Diff (`csr_gen diff`)** — Compare any `.xlsx` (Block or Map) and `.rdl` pair. Use `--fail-on-breaking` in CI to catch removed nodes/fields, shifted offsets/bits, or changed access/reset/enum/`sticky`/`external` policies (exit code `1`). Supports `--top-old`/`--top-new`, `-I`, and `--format text|md|json`.
- **Readable Excel Git Diffs (`csr_gen textconv`)** — Render deterministic plain-text snapshots for `git diff` / `git log -p`:

```ini
# .gitattributes
*.xlsx diff=csr
```

```bash
git config diff.csr.textconv "csr_gen textconv"
```

- **Reverse RDL-to-Excel (`csr_gen from-rdl`)** — Convert existing `.rdl` specs back into styled Block or Map `.xlsx` workbooks (`csr_gen from-rdl ip.rdl -o ip.xlsx --force`) and verify zero ABI drift with `csr_gen diff`.
- **Strict Mode & Atomic Publishing** — `--strict` blocks publishing on warnings; outputs are staged and swapped atomically with rollback and `.csr_gen_manifest.json` stale-file cleanup.

---

## CLI Quick Reference

| Command | What It Does | Common Usage |
| :--- | :--- | :--- |
| `init` | Create styled Block or Map `.xlsx` template | `csr_gen init ip.xlsx --type block --with-examples` |
| `lint` | Static validation (auto-detects Block / Map) | `csr_gen lint ip.xlsx --strict --diag-format json` |
| `gen` | Generate single-block RTL, HTML, C, UVM, IP-XACT | `csr_gen gen ip.xlsx -o out/ip --targets all` |
| `doc` | Recursive SoC/subsystem HTML, summary & RDL tree | `csr_gen doc soc.xlsx -o out/soc --targets html,summary,rdl` |
| `from-rdl` | Reverse-convert `.rdl` to styled `.xlsx` | `csr_gen from-rdl ip.rdl -o ip.xlsx --force` |
| `diff` | Semantic ABI diff across `.xlsx` and `.rdl` | `csr_gen diff old.rdl new.xlsx --format md --fail-on-breaking` |
| `textconv` | Deterministic plain-text Excel renderer for Git | `csr_gen textconv ip.xlsx` |
| `ref` | Print all 20 Access policies, INTR edges & `@cpuif` values | `csr_gen ref` |

### Trace Workbench Shortcuts

| Action | Behavior |
| :--- | :--- |
| `T` / **Trace** button | Toggle docked workbench (right dock by default, one-click bottom dock) |
| `Click` row / `↑` `↓` | Move cursor `B` (keeps `A` when `idx >= A`; clears `A` when `idx < A`) |
| Hover `A` pill / **Pin A** | Set or clear range start `A` |
| `Shift+Click` row | Select normalized range `[min, max]` from anchor |
| Drag `#` gutter / 10px scrubber | Drag-select `[A, B]` range (filter-aware with virtual-scroll auto-scroll) |
| **Range** `A → B` inputs | Jump by raw log line number; `×` clears `A` |

---

## CI Integration

```yaml
- name: Lint CSR spreadsheets
  run: |
    .venv/bin/csr_gen lint hw/isp_awb.xlsx --strict --diag-format json

- name: Guard against ABI-breaking register changes
  run: |
    git show origin/main:hw/isp_awb.rdl > /tmp/isp_awb_old.rdl
    .venv/bin/csr_gen diff /tmp/isp_awb_old.rdl hw/isp_awb.xlsx --format md --fail-on-breaking
```

---

## Reference & Recipes

<details>
<summary><strong>Cookbook (6 common hardware patterns)</strong></summary>

1. **Prevent Excel from turning `7:0` into a time**: Start from `csr_gen init` templates (`@` text format) and write bit slices in brackets like `[7:0]`, `[15:8]`.
2. **Add a secondary reset signal**: Add a `SIGNAL` row with `RDL_Props = activehigh; async` (do not repeat `field_reset`), then set `resetsignal=soft_rst` in the target field's `RDL_Props`.
3. **VSYNC shadow trigger**: Declare `SIGNAL` `vsync_commit` (`RDL_Props = activehigh`), then put `W:vsync_commit` in the register row's `Shadow` column.
4. **64-bit atomic counter**: Set `Bits = [63:0]`, `Access = CNT_RO`, `Shadow = R`, `RDL_Props = regwidth=64; accesswidth=32; field:saturate`.
5. **Mount a multi-map third-party UVM RAL**: Set `SourceType = RAL`, `SourcePath = ./ral/files.f`, and `TopName = pkg::block_name:apb` (colon selects the target `uvm_reg_map`).
6. **Reverse-engineer a legacy `.rdl`**: Run `csr_gen from-rdl legacy.rdl -o legacy.xlsx --force`, then verify zero ABI drift with `csr_gen diff legacy.rdl legacy.xlsx --fail-on-breaking`.

</details>

<details>
<summary><strong>Full Diagnostics Reference & CLI Exit Codes</strong></summary>

### CLI Exit Codes

| Code | Meaning |
| :---: | :--- |
| `0` | Success (and zero warnings under `--strict`; or no breaking changes / no `--fail-on-breaking` for `diff`) |
| `1` | Spreadsheet syntax, static validation, window overflow, overlap error, warning under `--strict`, or breaking change under `diff --fail-on-breaking` |
| `2` | PeakRDL compilation or backend export error (also spreadsheet/compile failure during `diff`) |
| `3` | CLI argument, file I/O, or environment error (e.g. missing `pyslang`) |

### Diagnostic Codes

| Code | Level | Description |
| :--- | :---: | :--- |
| `E000_CLI_ERROR` | ERROR | Invalid CLI arguments, target name, or option (exit code 3) |
| `E000_IO_ERROR` | ERROR | File exists without `--force`, non-directory output path, or disk I/O failure (exit code 3) |
| `I001_SHEET_SELECTED` | INFO | First visible sheet lacked `@type`; automatically switched to the sheet containing `@type` |
| `E001_BAD_HEADER` | ERROR | Missing `@type`/`@module` or invalid header enum value |
| `E002_INVALID_IDENT` | ERROR | Invalid identifier or reserved SystemRDL 2.0 keyword |
| `E003_DUPLICATE_NAME` | ERROR | Duplicate object name in scope or duplicate field name in register |
| `E004_REGFILE_BALANCE` | ERROR | Unclosed `REGFILE` or unmatched `END_REGFILE` |
| `E005_UNCACHED_FORMULA` | ERROR | Excel formula cell has no cached evaluated value |
| `E011_ORPHAN_FIELD` | ERROR | Continuation field row has no active parent register/group |
| `E012_BAD_SYNTAX` | ERROR | Micro-syntax parse error |
| `W001_UNKNOWN_COL` | WARN | Unrecognized column header |
| `W002_IGNORED_MASKED_CELL` | WARN | Value entered in a cell masked/ignored for the current `Kind` |
| `W003_SIGNAL_DEFAULT_POLARITY` | WARN | `SIGNAL` has empty `RDL_Props`; defaulting to `activehigh` |
| `W004_EMPTY_SCOPE` | WARN | Block or `REGFILE` contains no registers, memories, or child regfiles |
| `W005_SV_KEYWORD` | WARN | Identifier collides with a SystemVerilog reserved keyword |
| `W006_ARRAY_BIND_SKIPPED` | WARN | Dynamic property binding inside an array cannot be expressed as a flat `BIND` row and was skipped |
| `W007_NO_RESET_FIELD` | WARN | `from-rdl` exported a required-reset field without a reset value (annotated `!reset`) |
| `W008_MIXED_ADDRMAP_SKIPPED` | WARN | `from-rdl` skipped a sub-`addrmap` in `block` mode or a top-level `reg`/`regfile` in `map` mode |
| `W008_INLINE_SUBMAP` | WARN | `from-rdl` encountered an anonymous inline child `addrmap` in `map` mode |
| `E_PEAKRDL` / `W_PEAKRDL` | ERROR / WARN | Diagnostic reported directly by the SystemRDL compiler or PeakRDL exporter (exit code 2 on error) |
| `E101_BIT_OUT_OF_RANGE` | ERROR | Field MSB exceeds explicit `regwidth` |
| `W101_WIDE_REG_INFERRED` | WARN | Field exceeds default width; `regwidth`/`accesswidth` inferred automatically |
| `E102_BIT_OVERLAP` | ERROR | Overlapping bit slices within the same register (including `rsvd`) |
| `E103_RESET_INVALID` | ERROR | Reset value overflows field width or violates `reset_policy` |
| `W103_RESET_WIDTH_MISMATCH` | WARN | Verilog literal bit width does not match field width |
| `E104_INTR_INVALID` | ERROR | `INTR` event is not 1-bit, edge is invalid, or component/suffix mismatch |
| `E105_EXT_REG_SHADOW` | ERROR | `Shadow` is not allowed on `EXT_REG` |
| `E106_UNKNOWN_ACCESS` | ERROR | Unknown `Access` policy |
| `W107_PARITY_ON_WIRE` | WARN | Combinational wire field explicitly enables `paritycheck` |
| `W108_SHADOW_TRIGGER_IGNORED` | WARN | Shadow trigger ignored because `buffer_writes`/`buffer_reads` was disabled |
| `E201_MEM_UNALIGNED` | ERROR | `MEM` or `EXT_REGFILE` is not aligned to the next power-of-two size |
| `E202_STRIDE_TOO_SMALL` | ERROR | Array stride is smaller than a single element |
| `E203_ADDR_OVERLAP` | ERROR | Overlapping address ranges in the same scope |
| `E204_OFFSET_UNALIGNED` | ERROR | Register offset is not aligned to `accesswidth/8` |
| `E205_RSVD_SIZE_INVALID` | ERROR | `RSVD(razwi)`/`RSVD(blackbox)` size is not a multiple of `regwidth/8` |
| `E301_BAD_SHADOW_TRIGGER` | ERROR | Undeclared `Shadow` trigger signal or missing polarity |
| `E302_BAD_RESET_SIGNAL` | ERROR | Undeclared `resetsignal`, missing polarity/reset attribute, or duplicate `field_reset` |
| `E303_ENUM_INVALID` | ERROR | Undefined enum reference or enum value exceeds field width |
| `E401_CYCLIC_MAP` | ERROR | Circular dependency in recursive Map mounting |
| `E402_BAD_WINDOW_SIZE` | ERROR | Missing or invalid `WindowSize` |
| `E403_WINDOW_OVERFLOW` | ERROR | Child span or array exceeds declared `WindowSize`/`stride` |
| `E404_MAP_OVERLAP` | ERROR | Overlapping address windows in Map |
| `E405_SOURCE_NOT_FOUND` | ERROR | `SourcePath` file does not exist |
| `E406_UNEVEN_ARRAY_STRIDE` | ERROR | Array instance omits `+=stride` and `WindowSize` is not evenly divisible |
| `E501_PYSLANG_MISSING` | ERROR | Mounting `.sv`/`.f` RAL requires `pyslang` |
| `E502_IMPORT_FAILED` | ERROR | IP-XACT / `pyslang` RAL import failed or multiple top candidates found |
| `W503_RAL_DYNAMIC_BRANCH` | WARN | Dynamic branch, unrecognized call, or access downgrade in RAL import |
| `W_IPXACT_MEM_DROPPED` | WARN | IP-XACT export dropped `mem` nodes inside a mixed `reg` + `mem` `addrmap` |

</details>

---

## Documentation

- [User Guide (EN)](docs/user-guide.md) / [用户手册 (中文)](docs/user-guide.zh-CN.md) — Excel authoring, 20 access policies, `INTR`, `Shadow`, offline HTML & Trace Workbench
- [Developer Guide (EN)](docs/developer-guide.md) / [开发文档 (中文)](docs/developer-guide.zh-CN.md) — Architecture, module map, frontend invariants, release workflow
- [Examples Guide](examples/README.md) — End-to-end `vision`, `access_demo`, `channels`, and `soc` walkthrough
- [LLM Guide (`llms.txt`)](llms.txt) — Concise reference for AI coding agents

## License

Licensed under the [MIT License](LICENSE). Generated outputs under `examples/output/` embed static frontend assets from PeakRDL-html (MIT), Font Awesome Free (CC BY 4.0 / SIL OFL / MIT), and fonts bundled with the PeakRDL ecosystem.
