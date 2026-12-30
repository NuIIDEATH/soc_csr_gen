# csr_gen

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](pyproject.toml)
[![Version 1.1.0](https://img.shields.io/badge/Version-1.1.0-0D9488.svg)](pyproject.toml)
[![SystemRDL 2.0](https://img.shields.io/badge/SystemRDL-2.0%20%7C%20PeakRDL-4F46E5.svg)](https://systemrdl.org)

**Excel-to-SystemRDL 2.0 & PeakRDL CSR automation frontend** for IP blocks and SoC address maps.

Author registers in zero-VBA interactive Excel sheets, validate them statically with exact row/column diagnostics, and compile once to SystemVerilog RTL, UVM RAL, C headers, IP-XACT, address summaries, and a **single-file offline HTML datasheet with a built-in Trace Replay & Static Dump Workbench**.

[Quick Start](#quick-start) · [CLI Reference](#cli-reference) · [Offline HTML & Trace Workbench](#offline-html--trace-workbench) · [Semantic Diff & Git](#semantic-diff--git-integration) · [Dual-Sheet Reference](#dual-sheet-reference) · [Examples](examples/README.md) · [License](#license)

> **Documentation**: [User Guide (EN)](docs/user-guide.md) · [用户手册 (中文)](docs/user-guide.zh-CN.md) · [Developer Guide (EN)](docs/developer-guide.md) · [开发文档 (中文)](docs/developer-guide.zh-CN.md) · [LLM Guide (`llms.txt`)](llms.txt)

---

## Key Features

- **Dual-Sheet Workflow**: `Block` sheets (`@type: block`) model single-IP registers, fields, interrupt groups, memories, and regfiles. `Map` sheets (`@type: map`) recursively mount child Maps, Block `.xlsx` files, handwritten `.rdl`, IP-XACT `.xml`, and UVM RAL (`.sv`/`.svh`/`.f` via `pyslang` AST).
- **Zero-VBA Interactive Excel Templates**: Hidden `_dropdowns` sheet, `DefinedName` ranges, hidden helper column `Z`, 5-layer `FormulaRule` conditional formatting, live `OVERVIEW` counters, `LEGEND` badges, column-header-only comments, `@` text formatting, and an English `Guide` tab.
- **Self-Contained Offline HTML**: Single `html/index.html` with embedded PeakRDL data, fonts, styles, search index, native MathML rendering for `$...$` LaTeX, interactive bit-layout diagram, live bit-diff tracking, and snippet copy (`Hex`, `C RMW`, `devmem`, `U-Boot mw.l`, `JTAG mwr`).
- **Docked 3-Pane Trace Workbench**: Replay bus logs (`writel`/`iowrite32`, `devmem`, `mw.l`/`md.l`, `mwr`/`mrd`, UVM RAL, CSV, `#trigger`) with HW-semantic field rules, `[A, B]` range selection, `Accum` vs `Isolate` replay, field blame tags, Shadow `Active`/`Pending` preview, sidebar heat badges, and pruned replay script export.
- **Round-Trip & CI Guardrails**: Convert `.rdl` back to styled `.xlsx` (`from-rdl`), compare any `.xlsx`/`.rdl` pair for ABI-breaking changes (`diff --fail-on-breaking`), and render clean Git diffs for Excel (`textconv`).
- **Atomic Publishing**: Outputs are staged and swapped atomically with rollback on failure and manifest-verified stale artifact cleanup (`.csr_gen_manifest.json`).

---

## Architecture & Pipeline

```text
Excel (.xlsx) ──► Loader ──► Parser ──► Expander ──► Validator ──► Emitter (.rdl + SourceMap) ──► PeakRDL Backends
                                                                                                    ├── rtl (SV + hwif.rpt)
                                                                                                    ├── html (offline + Workbench)
                                                                                                    ├── cheader (.h)
                                                                                                    ├── uvm (_ral.sv)
                                                                                                    ├── ipxact (.xml)
                                                                                                    └── summary (.md / .csv)
```

---

## End-to-End Examples

Start with the [Examples Guide](examples/README.md). Edit [vision.xlsx](examples/inputs/vision.xlsx) and compare it against the generated [RTL](examples/output/vision/rtl/vision.sv), [SoC address map](examples/output/soc/soc_addr_map.md), and [offline interactive HTML](examples/output/soc/html/index.html). The suite demonstrates 20 field access policies, register files, interrupt groups, shadow buffering, and mixed imports from RDL, IP-XACT, and UVM RAL.

Run `./examples/run.sh` to build fresh outputs under `examples/build/` and diff them against `examples/output/`.

---

## Quick Start

### 1. Install

```bash
git clone https://github.com/NuIIDEATH/soc_csr_gen.git
cd soc_csr_gen
uv venv --python 3.12 .venv
uv pip install -e ".[dev]"
. .venv/bin/activate
```

### 2. Common Workflows

```bash
# Generate interactive Excel templates (--with-examples / --module <name> optional; --force to overwrite)
csr_gen init demo_isp.xlsx --type block --with-examples --module demo_isp
csr_gen init soc_top.xlsx --type map --with-examples
# To lint the example Map directly, generate the two child sheets it references:
csr_gen init isp/isp_subsys.xlsx --type block --with-examples
csr_gen init uart/uart.xlsx --type block --with-examples

# Static lint (auto-detects Block / Map; supports --sheet, --strict, --diag-format json, and -D)
csr_gen lint demo_isp.xlsx
csr_gen lint soc_top.xlsx --strict --diag-format json -D EXTRA=1

# Single-block generation (archives input sheet into <out>/spec/)
csr_gen gen demo_isp.xlsx -o out/demo_isp --targets all

# Subsystem / SoC recursive generation (produces html/, rdl/manifest.json, spec/, and <module>_addr_map.md/.csv)
csr_gen doc soc_top.xlsx -o out/soc_top --targets html,summary,rdl -D EXTRA=1

# Reverse RDL-to-Excel conversion, semantic ABI diff, Git textconv & quick reference
csr_gen from-rdl ip.rdl -o ip.xlsx --force
csr_gen diff old_ip.rdl new_ip.xlsx --format md --fail-on-breaking
csr_gen textconv demo_isp.xlsx
csr_gen ref
csr_gen --version
```

---

## CLI Reference

| Command | Purpose | Key Options |
| :--- | :--- | :--- |
| `csr_gen init OUTPUT` | Generate styled Block or Map `.xlsx` template | `--type block\|map` (req), `--module`, `--with-examples`, `--force` |
| `csr_gen lint INPUT` | Static validation (auto-detects Block / Map) | `--sheet`, `--strict`, `--access-map`, `-D MACRO=VAL`, `--diag-format text\|json` |
| `csr_gen gen BLOCK -o DIR` | Generate single-block artifacts | `--targets rdl,rtl,html,cheader,uvm,ipxact,all`, `--cpuif`, `--err-if-bad-addr`, `--err-if-bad-rw`, `--strict`, `--access-map`, `-q` |
| `csr_gen doc MAP -o DIR` | Recursive SoC/subsystem generation | `--targets html,summary,rdl,cheader,uvm,ipxact,all`, `--cache-dir`, `--strict`, `-D MACRO=VAL`, `--access-map`, `-q` |
| `csr_gen from-rdl RDL -o XLSX` | Reverse-convert `.rdl` to styled `.xlsx` | `--top`, `--module`, `--type auto\|block\|map`, `--cpuif`, `-I PATH`, `--access-map`, `--force`, `-q` |
| `csr_gen diff OLD NEW` | Semantic ABI diff across `.xlsx` / `.rdl` | `--format text\|md\|json`, `--fail-on-breaking`, `--sheet-old/--sheet-new`, `--top-old/--top-new`, `-I PATH`, `-D`, `--access-map`, `--diag-format` |
| `csr_gen textconv XLSX` | Deterministic plain-text snapshot for Git | `--sheet` |
| `csr_gen ref` | Print Access policies, INTR edges, Kind aliases, `@cpuif` values | `--diag-format text\|json` |

All commands accept `--help`.

---

## Offline HTML & Trace Workbench

Both `gen` and `doc` `html` targets produce a single self-contained `html/index.html` you can double-click to browse and search offline or share as one file. PeakRDL data, scripts, styles, fonts, and the search index are embedded, and LaTeX math (`$...$`) is rendered to native MathML at build time.

Register pages include:
- An **interactive bit-layout diagram** (click a field span to jump to its row; click a bit cell to flip `0`/`1`).
- **Live value diff tracking** against reset and the previous test value.
- A **Snippet Copy** selector (`Hex`, `C RMW`, `devmem`, `U-Boot mw.l`, `JTAG mwr`).

### Trace Replay & Static Dump Workbench

Click **Trace** at the top-right of the breadcrumb bar (or press `T`) to open the docked 3-pane workbench on the right. Use the dock toggle button to switch to a bottom dock, or drag any `.log`/`.txt`/`.csv` file onto the browser window to load and replay immediately.

- **Persistent Trace Session (`csrTraceSession`)**: Keep the active snapshot across page navigation with **Follow** (auto-jump to hit register) and **Pin** (lock current register while stepping). Sidebar nodes show live heat badges (`W` / `R` / `Δ` / `⚡` / `!`) and filters (`All` / `Chg` / `Tch` / `!`), with container rollups for large hierarchies (plus sparse-tree fallback above 2,048 nodes).
- **Address Map & Register Overlays**: **Address map** pages display live `Value (A → B)` and `W/R` columns with a `Changed only` toggle. Register pages display Shadow **Active / Pending** preview pills and inline field blame tags (`@ #line (Nx)`).
- **Range Selection & Replay (`[A, B]`)**: Inspect any window `[A, B]` in **Accum** mode (cumulative `1..B` state, diffed over `A..B`) or **Isolate** mode (clean replay from reset on `A..B`). Export pruned replay scripts (`writel` / `devmem` / `mw.l`, stripping reads and no-op writes) or Markdown / JSON diffs.
- **Static Dump**: Paste `addr: val` (including bare hex) or hexdump lines to batch-decode all non-default registers and enum fields, with Markdown / JSON export.

| Interaction | Behavior |
| :--- | :--- |
| `T` / **Trace** button | Toggle docked Trace Workbench |
| `Click` row | Move cursor `B` (keeps `A` if `idx >= A`; clears `A` if `idx < A`) |
| `↑` / `↓` | Step backward/forward (stepping above the first line enters `Baseline`) |
| Hover `A` pill / **Pin A** | Set or clear range start `A` |
| `Shift+Click` row | Select normalized range `[min, max]` from anchor |
| Drag `#` line gutter | Vertical range select with virtual-scroll edge auto-scroll (filter-aware) |
| Drag 10px scrubber | Horizontal range select across the full trace timeline |
| **Range** `A → B` inputs | Edit raw log line numbers directly; `×` clears `A` |

### Screenshots

| Interactive Register Bit Layout & Live Diff |
| :---: |
| ![Interactive Register Bit Layout and Live Diff](docs/images/html_register_bitmap.png) |

| 3-Pane Offline Trace Workbench (`[A, B]` Range, Field Blame & Diagnostics) |
| :---: |
| ![3-Pane Offline Trace Workbench](docs/images/html_trace_workbench.png) |

| SoC Address Map with Live Trace Overlay & Container Rollups |
| :---: |
| ![SoC Address Map with Live Trace Overlay](docs/images/html_soc_addrmap.png) |

> External URLs or remote images referenced inside user descriptions still require network access.

---

## Semantic Diff & Git Integration

Compare `.xlsx` (Block or Map) and `.rdl` specs in any combination with `csr_gen diff`. Add `--fail-on-breaking` in CI to fail with exit code `1` on ABI-breaking changes (removed nodes/fields, shifted offsets/bits, changed access/reset/enum/sticky/external values, or `mem` access changes).

```bash
# Block/Map cross-format diff with Markdown report
csr_gen diff old_ip.rdl new_ip.xlsx --format md --fail-on-breaking

# Multi-addrmap RDL files with include paths
csr_gen diff v1/top.rdl v2/top.rdl --top-old soc --top-new soc -I rtl/include --format json
```

Enable readable `git diff` / `git log -p` for `.xlsx` files:

```ini
# .gitattributes
*.xlsx diff=csr
```

```bash
git config diff.csr.textconv "csr_gen textconv"
```

---

## Strict Mode & Atomic Publishing

`lint --strict` checks input syntax and static diagnostics. Pass `--strict` to `gen` or `doc` to also fail on backend export warnings — for example, exiting with code `1` when IP-XACT drops memory nodes inside a mixed `reg` + `mem` `addrmap`, while leaving existing outputs untouched:

```bash
csr_gen gen demo_isp.xlsx -o out/demo_isp --targets rdl,ipxact --strict
csr_gen doc soc_top.xlsx -o out/soc_top --targets summary,ipxact --strict
```

All outputs are staged first and replaced atomically file-by-file, with rollback on write failure. Stale artifacts are removed only after verifying paths and digests against `.csr_gen_manifest.json`. Map `.cache/` write failures also trigger rollback. Use separate output directories per project.

---

## Dual-Sheet Reference

### Block Sheet (`@type: block`)

![Block Sheet Example (vision.xlsx)](docs/images/excel_block_sheet.png)

- **Metadata Header (Rows 1–8)**: `@type`, `@module` (valid SystemRDL and SystemVerilog identifier), `@regwidth` (`32`/`64`), `@reset` (`arst_n` + `async_low`/`async_high`/`sync_low`/`sync_high`), `@cpuif` (`apb4-flat`, `apb4`, `apb3-flat`, `apb3`, `axi4-lite-flat`, `axi4-lite`, `avalon-flat`, `avalon`, `obi-flat`, `obi`, `wishbone-flat`, `wishbone`, `passthrough`), `@err_if_bad_addr`, `@err_if_bad_rw`, `@parity`.
- **11 Main Columns (`A:K`, Row 10 headers with hover comments)**: `Kind | Offset | RegName | FieldName | Bits | Access | Reset | Shadow | Enum | RDL_Props | Desc`. Extra trailing columns whose header starts with `#` or `//` are ignored by the parser. `Offset` and `RSVD` sizes accept `4K`/`4KiB`/`1MiB`; `Reset` accepts `'0`/`'1` all-zeros/all-ones expansion.
- **Supported `Kind` values**: `REG`, `EXT_REG`, `INTR(raw,en,...)` (aliases `INTR2`/`INTR3`/`INTR4`), `MEM`, `REGFILE`/`REGFILE(external)`/`END_REGFILE`, `RSVD`/`RSVD(razwi)`/`RSVD(blackbox)`, `SIGNAL`, `ENUM`, `INCLUDE`, `PROP`, `BIND`.
- **20 Built-in `Access` policies**: `RW`, `RW_NA`, `RW1`, `WO`, `RO`, `RO_WE`, `RO_CONST`, `RW_HW`, `W1P`, `W1C`, `W0C`, `W1S`, `RW_HWCLR`, `RC`, `RC_WE`, `CNT_INC`, `CNT_RO`, `CNT_INC_RC`, `CNT_INC_W1C`, `CNT_UPDN`.
- **Interrupt Edges**: `POS`, `NEG`, `BOTH`, `LEVEL`, `NONSTICKY`.
- **Shadow Syntax**: `W`, `R`, `W:<trigger>`, `R:<trigger>`, `W:<t1>; R:<t2>`.
  > **Note**: With PeakRDL native `buffer_writes`, software reads return the currently active value rather than the uncommitted pending value before the commit trigger fires (do not rely on read-modify-write before commit).
- **`RDL_Props`**: Supports `reg:`, `field:`, `mem:`, `rf:` prefixes and `!key` to unset inherited properties, applied in row and in-cell order. `reset` in column `J` accepts self-contained SystemRDL constant integer expressions (e.g. `reset=1 << 2`). With global `@parity = true`, fields and INTR events can opt out with `!paritycheck`.
- **RTL Helper Outputs**:
  - `rtl/<module>_hwif.rpt`: `hwif_in` / `hwif_out` signal report generated by `peakrdl-regblock`.
  - `<module>_integration_hints.txt`: Per-field SystemVerilog `assign` wiring templates emitted when `INTR(..., stat, ...)` is used.
- **IP-XACT Compatibility**: `peakrdl-ipxact` does not support exporting both `reg` and `mem` inside the same `addrmap`. Mixed nodes emit `W_IPXACT_MEM_DROPPED` (blocking under `--strict`). Place memories in a dedicated `addrmap` or mount them at the Map level to preserve them.

### Map Sheet (`@type: map`)

![SoC Map Sheet Example (soc.xlsx)](docs/images/excel_map_sheet.png)

- **Metadata Header (Rows 1–3)**: `@type` (`map`), `@module`, `@desc`.
- **8 Main Columns (`A:H`, Row 5 headers with hover comments)**: `Kind | InstName | BaseAddr | WindowSize | SourceType | SourcePath | TopName | Desc`. `BaseAddr` supports `0x...`, `64K`, and relative `+64K`; `WindowSize` accepts `4K`/`64K`/`1M`/`4KiB`/`1MiB`.
- **`Kind`**: `SUBMAP`, `RSVD`, `MEM`.
- **`SourceType`**: `AUTO` (inferred from extension), `XLSX`, `RDL`, `IPXACT`, `RAL`.

Handwritten RDL sources share compilation context in mount order; referenced types must be defined first. The same file may be mounted multiple times with different `TopName` values.

`doc --targets rdl` emits `rdl/manifest.json` with `compile_order` recording the exact compilation sequence. Resolve paths relative to the manifest directory, compile each `rdl_file` or import each `ipxact_file` in order, then elaborate `top`.

---

## Diagnostics Reference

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
| `W007_NO_RESET_FIELD` | WARN | `from-rdl` exported a required-reset field without a reset value (annotated `!reset`; add a reset value to pass `lint`) |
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

## CLI Exit Codes

| Code | Meaning |
| :---: | :--- |
| `0` | Success (and zero warnings under `--strict`; or no breaking changes / no `--fail-on-breaking` for `diff`) |
| `1` | Spreadsheet syntax, static validation, window overflow, overlap error, warning under `--strict`, or breaking change under `diff --fail-on-breaking` |
| `2` | PeakRDL compilation or backend export error (also spreadsheet/compile failure during `diff`) |
| `3` | CLI argument, file I/O, or environment error (e.g. missing `pyslang`) |

---

## Cookbook

1. **Prevent Excel from turning `7:0` into a time**: Use templates from `csr_gen init` (columns pre-formatted as `@` text) and write bit slices with brackets like `[7:0]`, `[15:8]`.
2. **Add a secondary reset signal**: Add a `SIGNAL` row with `RDL_Props = activehigh; async` (do not repeat `field_reset`), then set `resetsignal=soft_rst` in the target field's `RDL_Props`.
3. **VSYNC shadow trigger**: Declare a `SIGNAL` row `vsync_commit` (`RDL_Props = activehigh`), then put `W:vsync_commit` in the register row's `Shadow` column (or `wbuffer_trigger=vsync_commit` in `RDL_Props`).
4. **64-bit atomic counter**: Set `Bits = [63:0]`, `Access = CNT_RO`, `Shadow = R`, `RDL_Props = regwidth=64; accesswidth=32; field:saturate`.
5. **Mount a multi-map third-party RAL**: Set `SourceType = RAL`, `SourcePath = ./ral/files.f`, and `TopName = pkg::block_name:apb` (colon selects the target `uvm_reg_map`).
6. **Reverse-engineer an existing `.rdl`**: Run `csr_gen from-rdl legacy.rdl -o legacy.xlsx --force`, review the generated Excel in a browser or Excel, then run `csr_gen diff legacy.rdl legacy.xlsx --fail-on-breaking` to confirm zero ABI drift.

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

## License

This project is licensed under the [MIT License](LICENSE). Generated outputs under `examples/output/` embed static frontend assets from PeakRDL-html (MIT), Font Awesome Free (CC BY 4.0 / SIL OFL / MIT), and fonts bundled with the PeakRDL ecosystem.
