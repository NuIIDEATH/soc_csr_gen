# csr_gen User Guide

> Version `1.1.0` · [中文版](user-guide.zh-CN.md) · [Developer Guide](developer-guide.md) · [Examples](../examples/README.md) · [LLM Guide](../llms.txt)

`csr_gen` compiles dual-sheet Excel specifications (`Block` and `Map`) into **SystemRDL 2.0**, then invokes the **PeakRDL** ecosystem to generate SystemVerilog RTL, UVM RAL, C headers, IP-XACT, address summaries, and a single-file offline HTML datasheet with a docked **Trace Replay & Static Dump Workbench**.

---

## 1. Installation

Python `3.10+` is required (`3.12` recommended).

```bash
git clone https://github.com/NuIIDEATH/soc_csr_gen.git
cd soc_csr_gen
uv venv --python 3.12 .venv
uv pip install -e ".[dev]"
. .venv/bin/activate
csr_gen --version
# csr_gen, version 1.1.0
```

Verify the full example suite:

```bash
./examples/run.sh
```

---

## 2. Core Workflows

### 2.1 Create Templates

```bash
# Single IP block
csr_gen init my_ip.xlsx --type block --with-examples --module my_ip

# Subsystem / SoC integration map
csr_gen init soc_top.xlsx --type map --with-examples
```

Pass `--force` to overwrite an existing file. Every generated workbook includes a hidden `_dropdowns` sheet, pre-formatted `@` text columns (so Excel never converts `7:0` to a timestamp), header-only hover comments, live `OVERVIEW` counters, conditional formatting, and an English `Guide` tab.

### 2.2 Validate (`lint`)

```bash
csr_gen lint my_ip.xlsx
csr_gen lint my_ip.xlsx --strict --diag-format json
csr_gen lint soc_top.xlsx -D TIMER_BASE=64 --strict
```

- Auto-detects `block` vs `map` by scanning visible sheets for `@type`.
- Use `--sheet <name>` if a workbook has multiple sheets with `@type`.
- `--strict` treats `WARN` diagnostics as failures (exit code `1`).

### 2.3 Generate Single-Block Outputs (`gen`)

```bash
csr_gen gen my_ip.xlsx -o out/my_ip --targets all
csr_gen gen my_ip.xlsx -o out/my_ip --targets rdl,rtl,html --cpuif axi4-lite-flat --strict
```

Default targets: `rdl,rtl,html,cheader,uvm`. Supported targets: `rdl`, `rtl`, `html`, `cheader`, `uvm`, `ipxact`, `all`. The input workbook is archived under `<out>/spec/` automatically.

CLI overrides (`--cpuif`, `--err-if-bad-addr`, `--err-if-bad-rw`) take precedence over spreadsheet header directives for that run.

### 2.4 Generate SoC / Subsystem Outputs (`doc`)

```bash
csr_gen doc soc_top.xlsx -o out/soc_top --targets html,summary,rdl -D TIMER_BASE=64 --strict
```

Default targets: `html,summary,rdl`. Supported targets: `html`, `summary`, `rdl`, `cheader`, `uvm`, `ipxact`, `all`. Outputs include `<module>_addr_map.md/.csv`, `rdl/manifest.json` (exact compilation order), `spec/`, and the unified offline `html/index.html`.

### 2.5 Reverse-Convert SystemRDL to Excel (`from-rdl`)

```bash
csr_gen from-rdl legacy_ip.rdl -o legacy_ip.xlsx --type auto -I include/ --force
```

Use `--top <addrmap>` when the `.rdl` file contains multiple `addrmap` definitions, `--module <name>` to override `@module`, and `--cpuif <bus>` to set the default `@cpuif`.

### 2.6 Semantic ABI Diff (`diff`) & Git Integration (`textconv`)

Compare any combination of `.xlsx` (Block or Map) and `.rdl`:

```bash
csr_gen diff old_ip.rdl new_ip.xlsx --format md --fail-on-breaking
csr_gen diff v1/top.rdl v2/top.rdl --top-old soc --top-new soc -I include/ --format json
```

Exit code is `1` when `--fail-on-breaking` is set and any `BREAKING` change is found (removed nodes/fields, shifted offsets/bits, changed access/reset/enum/`sticky`/`external`/`mem` access, etc.).

Configure readable `git diff` for `.xlsx` files:

```ini
# .gitattributes
*.xlsx diff=csr
```

```bash
git config diff.csr.textconv "csr_gen textconv"
```

---

## 3. Authoring Block Sheets (`@type: block`)

![Block Sheet Example](images/excel_block_sheet.png)

### 3.1 Metadata Header (`Rows 1–8`)

| Row | Directive | Values / Notes |
| :---: | :--- | :--- |
| 1 | `@type` | Must be `block` |
| 2 | `@module` | Valid SystemRDL & SystemVerilog identifier; `C2` is block description |
| 3 | `@regwidth` | Default register width: `32` or `64` |
| 4 | `@reset` | `B4`: signal name (e.g. `arst_n`); `C4`: `async_low`, `async_high`, `sync_low`, `sync_high` |
| 5 | `@cpuif` | `apb4-flat`, `apb4`, `apb3-flat`, `apb3`, `axi4-lite-flat`, `axi4-lite`, `avalon-flat`, `avalon`, `obi-flat`, `obi`, `wishbone-flat`, `wishbone`, `passthrough` |
| 6 | `@err_if_bad_addr` | `true` / `false` |
| 7 | `@err_if_bad_rw` | `true` / `false` |
| 8 | `@parity` | `true` / `false` (enable global parity check; opt out per field with `!paritycheck`) |

### 3.2 Main Columns (`A:K`, Row 10 Header, Data from Row 11)

| Col | Header | Purpose |
| :---: | :--- | :--- |
| `A` | `Kind` | `REG`, `EXT_REG`, `INTR(...)`, `MEM`, `REGFILE`, `REGFILE(external)`, `END_REGFILE`, `RSVD`, `SIGNAL`, `ENUM`, `INCLUDE`, `PROP`, `BIND` |
| `B` | `Offset` | Absolute (`0x40`, `4K`) or relative (`+0x10`); blank auto-aligns |
| `C` | `RegName` | Identifier, optional array/stride (`CH_CFG[4]+=0x4`, `MAT[2][4]+=0x8`) |
| `D` | `FieldName` | Field identifier; use `rsvd`/`reserved`/`-` for reserved bits |
| `E` | `Bits` | Bit slice (`[7:0]`, `[0]`), `MEM` word width in bits, or `RSVD` byte size |
| `F` | `Access` | One of the 20 built-in access policies, INTR edge, or `MEM` access (`RW`/`RO`/`WO`) |
| `G` | `Reset` | Non-negative constant (`0`, `0x100`, `16'h0100`, `'0`, `'1`), or blank/`-` |
| `H` | `Shadow` | `W`, `R`, `W:<sig>`, `R:<sig>`, `W:<t1>; R:<t2>` (not allowed on `EXT_REG`) |
| `I` | `Enum` | Inline `0:IDLE; 1:RUN` or name of a declared `ENUM` |
| `J` | `RDL_Props` | Semicolon-separated properties (`reg:`/`field:`/`mem:`/`rf:` prefixes, `!key` to unset) |
| `K` | `Desc` | Description (supports inline LaTeX `$...$`) |

Trailing columns whose header starts with `#` or `//` are ignored by the parser and safe for review notes. Rows starting with `#` or `//` in column `A` act as section banners.

### 3.3 Built-in Field Access Policies (20)

| Group | Policies | Reset Policy |
| :--- | :--- | :--- |
| Basic SW/HW | `RW`, `RW_NA`, `RW1`, `WO`, `RO_CONST`, `RW_HW` | `required` |
| Read-only HW | `RO` | `forbidden` |
| Read-only latched | `RO_WE` | `optional` |
| Pulse | `W1P` | `zero_only` |
| Clear / Set | `W1C`, `W0C`, `W1S`, `RW_HWCLR`, `RC`, `RC_WE` | `required` |
| Counters | `CNT_INC`, `CNT_RO`, `CNT_INC_RC`, `CNT_INC_W1C`, `CNT_UPDN` | `required` |

Customize policies with `--access-map <custom.yaml>` (see [access_map.yaml](../src/csr_gen/data/access_map.yaml) and [access_override.yaml](../examples/inputs/access_override.yaml)).

### 3.4 Interrupt Groups (`INTR`)

- Shorthand aliases: `INTR2` = `INTR(raw,en)`, `INTR3` = `INTR(raw,en,force)`, `INTR4` = `INTR(raw,en,stat,force)`.
- Supported components: `raw` (required), `en` / `mask` (mutually exclusive), `stat`, `force`, `clr`, `halten` / `haltmask` (mutually exclusive).
- Supported edges (col `F`): `POS`, `NEG`, `BOTH`, `LEVEL`, `NONSTICKY`.
- Group props (col `J`): `stride=0x8`, `suffix=R,M,H`.
- When `stat` is present, `<module>_integration_hints.txt` emits ready-to-paste SystemVerilog `assign` templates.

### 3.5 Shadow Buffering

- `W:vsync_commit` enables `buffer_writes` triggered by signal `vsync_commit`.
- `R:eof_latch` enables `buffer_reads` triggered by signal `eof_latch`.
- `R` on a 64-bit register with 32-bit `accesswidth` provides atomic read latching across words.
- **Important**: With PeakRDL native `buffer_writes`, reads before the commit trigger return the **active** value, not the uncommitted pending value.

---

## 4. Authoring Map Sheets (`@type: map`)

![SoC Map Sheet Example](images/excel_map_sheet.png)

- **Metadata Header (`Rows 1–3`)**: `@type = map`, `@module`, `@desc`.
- **Main Columns (`A:H`, Row 5 Header, Data from Row 6)**: `Kind | InstName | BaseAddr | WindowSize | SourceType | SourcePath | TopName | Desc`.
- **`Kind`**: `SUBMAP`, `RSVD`, `MEM`.
- **`SourceType`**: `AUTO` (infer from extension), `XLSX`, `RDL`, `IPXACT`, `RAL`.
- **UVM RAL mounting**: Accepts `.sv`, `.svh`, and `.f` filelists. Select block and map via `TopName` (`pkg::block_name:apb`). Pass macros with `-D NAME=VALUE`.

---

## 5. Offline HTML & Trace Workbench

Open `<out>/html/index.html` directly via `file://` — no web server or internet access required.

### 5.1 Interactive Register Datasheet

![Register Bit Layout](images/html_register_bitmap.png)

- Click any field span in the bit-layout diagram to highlight and scroll to its table row.
- Click any bit cell to flip `0`/`1` and inspect live diffs against reset and the previous value.
- Use **Modified only** to filter changed fields.
- Use the **Snippet Copy** dropdown (`Hex`, `C RMW`, `devmem`, `U-Boot mw.l`, `JTAG mwr`) to copy driver/bring-up snippets.

### 5.2 Docked 3-Pane Trace Workbench

![Trace Workbench](images/html_trace_workbench.png)

Click **Trace** at the top-right of the breadcrumb bar (or press `T`) to open the right dock. Click the dock toggle button to switch between right and bottom docking. Drag any `.log`, `.txt`, or `.csv` file anywhere onto the page to replay it immediately.

- **Supported log formats**: `writel`/`writeq`/`writew`/`writeb`, `iowrite*`, `readl`/`readq`/`readw`/`readb`, `ioread*`, `reg_write`/`reg_read`, `devmem`, `mw.*`/`md.*`, `mwr`/`mrd`, UVM key-value (`addr=... data=...`), `W/R 0xADDR 0xDATA`, `0xADDR: 0xDATA`, and `#trigger <sig>` / `TRIG <sig>`.
- **HW-Semantic Replay**: Models `W1C`, `W0C`, `W1S`, `W1P`, `RW1`, `RC`, `RO`, `ext`, and shadow `Active`/`Pending` buffers. Reports `UNMAPPED_ADDR`, `UNALIGNED_ACCESS`, `WRITE_TO_RO`, `READ_FROM_WO`, `RW1_ALREADY_LOCKED`, `WRITE_RESERVED_NONZERO`, `SHADOW_UNCOMMITTED`, `READ_MISMATCH`, and `MULTI_WRITE_HOTSPOT`.
- **Range Selection `[A, B]`**:
  - `Click` row: move cursor `B` (keeps `A` when `idx >= A`; clears `A` when `idx < A`).
  - `↑` / `↓`: step backward/forward (`↑` above the first row enters `Baseline`).
  - Hover `A` pill / **Pin A**: pin or clear start `A`.
  - `Shift+Click` row: normalized `[min, max]` selection from anchor.
  - Drag `#` line gutter: vertical drag with edge auto-scroll (accurate under filters).
  - Drag 10px scrubber bar: horizontal drag across the full trace.
  - Editable **Range** inputs: enter raw log line numbers; `×` clears `A`.
- **Accum vs Isolate**:
  - `Accum`: cumulative replay from line 1 to `B`, showing changes across `[A, B]`.
  - `Isolate` (enabled when `A` is pinned): replays only `[A, B]` from reset.
- **Persistent Session (`csrTraceSession`)**: Keep Trace active when clicking across registers or address maps. Toggle **Follow** vs **Pin** in the top banner.
- **Sidebar & Address Map Overlays**: Live heat badges (`W`, `R`, `Δ`, `⚡`, `!`), filters (`All`, `Chg`, `Tch`, `!`), container rollups, and `Value (A → B)` / `W/R` columns on address map pages.
- **Static Dump**: Switch to the **Dump** tab and paste `addr: val` (including bare hex) or hexdump output to decode non-default registers and enum names.
- **Export**: Download Markdown/JSON diffs or pruned replay scripts (`writel` / `devmem` / `mw.l` with reads and no-op writes removed).

---

## 6. Troubleshooting & Tips

- **Excel turns `7:0` into a time**: Always start from `csr_gen init` templates and enclose bit slices in brackets (`[7:0]`).
- **Formula errors (`E005_UNCACHED_FORMULA`)**: Open and save the `.xlsx` file in Excel/LibreOffice so cached formula values are written before running `csr_gen`.
- **IP-XACT drops `mem` nodes (`W_IPXACT_MEM_DROPPED`)**: `peakrdl-ipxact` cannot mix `reg` and `mem` in one `addrmap`. Put memories in a separate `addrmap` or mount them at the Map level.
- **Multi-addrmap `.rdl` with `diff` or `from-rdl`**: Pass `--top` (or `--top-old` / `--top-new`) to select the root `addrmap`.
- **Non-zero exit codes**: `0` = OK, `1` = lint/validation/strict-warning/breaking-diff failure, `2` = PeakRDL/compile error, `3` = CLI/IO/environment error.
