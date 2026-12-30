# From Excel to RTL and SoC Address Maps

This example suite models an image-processing subsystem. Start with the [SoC address map](output/soc/soc_addr_map.md) for the global layout, then trace a field from [vision.xlsx](inputs/vision.xlsx) to [SystemRDL](output/vision/rdl/vision.rdl), [RTL](output/vision/rtl/vision.sv), and the [C header](output/vision/cheader/vision.h). All offsets, strides, and address windows are in **bytes**; field widths are in **bits**.

| What to Inspect | Editable Inputs | Generated Outputs |
|---|---|---|
| APB4, shadow regs, counters, interrupts, FIFO, SRAM | [vision.xlsx](inputs/vision.xlsx) | [HWIF report](output/vision/rtl/vision_hwif.rpt) · [IRQ wiring](output/vision/vision_integration_hints.txt) · [UVM](output/vision/uvm/vision_ral.sv) |
| Field access policy matrix | [access_demo.xlsx](inputs/access_demo.xlsx) | [RDL](output/access_demo/rdl/access_demo.rdl) · [HWIF report](output/access_demo/rtl/access_demo_hwif.rpt) · [IP-XACT](output/access_demo/ipxact/access_demo.xml) |
| Regfiles, external windows, property overrides, extended IRQs | [channels.xlsx](inputs/channels.xlsx) · [common.rdl](inputs/common.rdl) | [RDL](output/channels/rdl/channels.rdl) · [RTL](output/channels/rtl/channels.sv) |
| Two-level address map & 4 import sources | [soc.xlsx](inputs/soc.xlsx) · [peripherals.xlsx](inputs/peripherals.xlsx) | [Markdown](output/soc/soc_addr_map.md) · [CSV](output/soc/soc_addr_map.csv) · [Offline HTML](output/soc/html/index.html) |
| External IP imports & macro-driven addresses | [UART RDL](inputs/uart.rdl) · [GPIO XML](inputs/gpio.xml) · [Timer SV](inputs/ral/timer.sv) | [Peripherals RDL](output/soc/rdl/peripherals.rdl) · [Timer RDL](output/soc/rdl/timer_pkg__timer_block__apb.rdl) · [Compile manifest](output/soc/rdl/manifest.json) |

## 1. Run and Inspect Outputs

Run all commands below from the repository root. If your virtual environment is already set up, run line 3 directly. The script prefers `.venv/bin/csr_gen` and falls back to `csr_gen` on `PATH`.

```bash
uv venv --python 3.12 .venv
uv pip install -e ".[dev]"
./examples/run.sh
. .venv/bin/activate
```

Open `examples/build/soc/html/index.html` or the checked-in [SoC offline HTML](output/soc/html/index.html) directly in a browser. Expand `u_vision → CH_CFG` in the tree to inspect `weight`'s bit position and reset value. Every HTML file is standalone and supports offline search without a web server. Click **Trace** at the top-right of the breadcrumb bar (or press `T`) to open the docked 3-pane Trace Replay & Static Dump Workbench right next to the datasheet.

**Single-Block HTML**: `csr_gen gen` defaults to `rdl,rtl,html,cheader,uvm`. Passing `--targets` replaces the default list, so include `html` if you want the web page (e.g. `csr_gen gen examples/inputs/vision.xlsx -o examples/build/vision --targets html`).

| Block | Local Build HTML | Checked-in Snapshot |
|---|---|---|
| vision | `examples/build/vision/html/index.html` | [vision HTML](output/vision/html/index.html) |
| access_demo | `examples/build/access_demo/html/index.html` | [access_demo HTML](output/access_demo/html/index.html) |
| channels | `examples/build/channels/html/index.html` | [channels HTML](output/channels/html/index.html) |

Formulas render as native browser MathML. Exported local images are embedded; remote links or images referenced inside user descriptions still require network access.

- [run.sh](run.sh) runs recursive `lint --strict`, per-block `gen`, and top-level `doc`. Override the output directory with `./examples/run.sh /tmp/csr-demo`.
- `inputs/` holds editable source files. `output/` holds reference snapshots with normalized relative paths and line endings. Re-running writes into `examples/build/` so you can diff against `output/`.
- To iterate on a single IP independently:

```bash
csr_gen init examples/build/new_ip.xlsx --type block --with-examples
csr_gen init examples/build/new_soc.xlsx --type map
csr_gen lint examples/inputs/vision.xlsx --strict
csr_gen gen examples/inputs/vision.xlsx -o examples/build/vision --targets rdl,rtl,html,cheader,uvm --strict
csr_gen doc examples/inputs/soc.xlsx -D TIMER_BASE=64 -o examples/build/soc --targets summary,rdl,html,cheader,uvm --strict
```

### Viewing Multi-Field Registers

Open [Vision offline HTML](output/vision/html/index.html) and select `CTRL` on the left. The [page screenshot](ctrl-fields.png) shows the register description, bit-field table, and field descriptions. Click a field identifier in `Contents` (or a bit in the bit-layout bar) to jump to its details.

Column `K` (`Desc`) attaches per row: Row 13 defines only `CTRL`, so `K13` becomes the register description; Rows 14–17 define individual fields, so `K14:K17` attach to each field. On `AWB_GAIN` (Row 19), both register and field are on the same row, so `K19` attaches to the first field `gain_r`. Use the multi-row style from `CTRL` when you want both a register description and per-field descriptions.

### Tracing One Field End-to-End

Look at `vision.xlsx` Row 22: `CH_CFG[4]+=0x4` starts at `0x10` with a 4-byte stride, and `weight[15:0]` resets to `0x100` (`RW`). Search for `CH_CFG` in [vision.rdl](output/vision/rdl/vision.rdl) — `@src` comments trace back to the exact Excel file, sheet, row, and column.

| Layer | Result for Channel 2 (`CH_CFG[2]`) |
|---|---|
| Block offset | `0x10 + 2 × 4 = 0x18` |
| SoC absolute address | `0x40000000 + 0x18 = 0x40000018` |
| Hardware port | `hwif_out.CH_CFG[2].weight.value[15:0]` |
| C header | `regs->CH_CFG[2]`, mask `VISION__CH_CFG__WEIGHT_bm = 0xffff` |
| UVM RAL | `this.default_map.add_reg(this.CH_CFG[i0], 'h10 + i0*'h4)` |

Try changing column `G` on that row to `0x180`, re-run `./examples/run.sh`, and check `VISION__CH_CFG__WEIGHT_reset` in the C header and RTL. Use [check_layout.c](check_layout.c) to verify array strides, counters, interrupts, and LUT bounds at compile time:

```bash
gcc -std=c11 -fsyntax-only -Iexamples/build/vision/cheader examples/check_layout.c
diff -u examples/output/vision/cheader/vision.h examples/build/vision/cheader/vision.h
```

## 2. Authoring Block Sheets

All templates are in English. The top-left metadata card lists block settings (`A1:F8`), paired with live `OVERVIEW` counters (`H1:I5`) and a color `LEGEND` (`J1:K5`). Hover over any main column header (`A10:K10`) for column syntax notes; data rows carry zero comment clutter.

`csr_gen` reads the first visible sheet containing `@type`. Hidden `_dropdowns` and helper column `Z` drive dropdowns and 5-layer conditional formatting: amber marks required cells, gray masks unused cells, red flags unexpected entries, and rows starting with `#` or `//` render as section banners and are skipped by the parser. Formulas must be cached by Excel before saving (uncached/errored formulas trigger `E005_UNCACHED_FORMULA`).

| Rows | Header | Values & Effect |
|---|---|---|
| 1–2 | `@type`, `@module` | `B1 = block`. `B2` is the module name used for RDL, SV, and filenames (avoid RDL/SV keywords). `C2` is the block description |
| 3 | `@regwidth` | Default register width (`32` or `64`). Individual registers can override `regwidth` and `accesswidth` |
| 4 | `@reset` | `B4` is signal name; `C4` is `async_low`, `async_high`, `sync_low`, or `sync_high` (here `hwif_in.arst_n`, async active-low) |
| 5 | `@cpuif` | `apb3`, `apb4`, `axi4-lite`, `avalon`, `obi`, `wishbone` (interface or `-flat` ports), plus `passthrough`. Here `apb4-flat` |
| 6–7 | `@err_if_bad_addr`, `@err_if_bad_rw` | Controls bus error responses on unmapped addresses or invalid accesses (`false` in examples) |
| 8 | `@parity` | Global parity checking; emits `parity_error` when `true`. Disable per field with `!paritycheck` |

CLI flags on `gen` (`--cpuif`, `--err-if-bad-addr`, `--err-if-bad-rw`) override sheet headers for that run. Compare [vision.sv](output/vision/rtl/vision.sv) and [vision_hwif.rpt](output/vision/rtl/vision_hwif.rpt) when wiring top-level ports.

### Main Columns (Row 10 Headers, Data from Row 11)

| Column | Usage |
|---|---|
| `A` Kind | Object type (`REG`, `EXT_REG`, `INTR(...)`, `MEM`, `REGFILE`, etc.). Leave `A:C` blank on continuation field rows |
| `B` Offset | Blank auto-aligns. `0x40` sets an absolute offset in current scope; `+0x10` advances from the cursor and aligns |
| `C` RegName | Name, optional array dimensions and stride (`CH[2]+=0x20`, `MAT[2][4]+=0x8`) |
| `D` FieldName | Field name. Use `rsvd`, `reserved`, or `-` for reserved bits (still checked for overlap) |
| `E` Bits | Bit slice (`[7:0]`, `7:0`, `[0]`, `0`). Entry width in bits for `MEM`; byte size for `RSVD` |
| `F` Access | Field access policy, interrupt edge (`POS`/`NEG`/`BOTH`/`LEVEL`/`NONSTICKY`), or `MEM` access (`RW`/`RO`/`WO`) |
| `G` Reset | Non-negative constant (`0`, `0x100`, `16'h0100`, `'1`). Blank/`-`/`NONE`/`N/A`/`X` means no reset (subject to `reset_policy`) |
| `H` Shadow | Write/read buffering on register first row (`W`, `R`, `W:<sig>`, `R:<sig>`) |
| `I` Enum | Inline `0:IDLE; 1:RUN; 2:BYPASS` or reference to a declared `ENUM` block (e.g. `STATE_E`) |
| `J` RDL_Props | Semicolon-separated properties with optional `reg:`/`field:`/`mem:`/`rf:` prefixes and `!key` unsets |
| `K` Desc | Register, field, or object description (supports LaTeX `$...$`) |

## 3. Field Access Policy Matrix

[access_demo.xlsx](inputs/access_demo.xlsx) places one register per row starting at `0x40001000`. Reset policies apply to internal registers; external registers are stored in external logic. Compare against [access_demo.rdl](output/access_demo/rdl/access_demo.rdl) and [access_demo_hwif.rpt](output/access_demo/rtl/access_demo_hwif.rpt).

| Offset | Access | SW / HW Behavior | Reset |
|---|---|---|---|
| 0x00 | `RW` | SW read/write, HW read-only | required |
| 0x04 | `RW_NA` | SW read/write, no HW port (software scratchpad) | required |
| 0x08 | `WO` | SW write-only, HW read-only | required |
| 0x0C | `RO` | SW read-only, live combinational HW input | forbidden |
| 0x10 | `RO_WE` | SW read-only, HW latches `next` on `we` | optional |
| 0x14 | `RO_CONST` | SW read-only constant (e.g. version/ID) | required |
| 0x18 | `RW_HW` | SW/HW read/write via `we`, HW precedence on collision | required |
| 0x1C | `W1P` | SW write-1 produces single-cycle HW pulse | 0 or blank |
| 0x20 | `W1C` | SW write-1-to-clear, HW sets via `hwset` | required |
| 0x24 | `W0C` | SW write-0-to-clear, HW sets via `hwset` | required |
| 0x28 | `W1S` | SW write-1-to-set, HW clears via `hwclr` | required |
| 0x2C | `RW_HWCLR` | SW read/write, HW clears via `hwclr` | required |
| 0x30 | `RC` | SW read-to-clear, HW sets via `hwset` | required |
| 0x34 | `RC_WE` | SW read-to-clear, HW writes multi-bit value via `we` | required |
| 0x38 | `CNT_INC` | Up counter, SW read/write preload or clear | required |
| 0x3C | `CNT_RO` | Up counter, SW read-only | required |
| 0x40 | `CNT_INC_RC` | Up counter, SW read-to-clear | required |
| 0x44 | `CNT_INC_W1C` | Up counter, SW write-1-to-clear | required |
| 0x48 | `CNT_UPDN` | Up/down counter with `incr`/`decr` and `incrvalue`/`decrvalue` | required |

**Driver notes**: When clearing `W1C` bits, write only the target bit mask — writing back the full read value clears other pending events. Reading `RC` fields has side effects; debugger polling consumes events.

To customize access policies, copy an entry from [access_map.yaml](../src/csr_gen/data/access_map.yaml). [access_override.yaml](inputs/access_override.yaml) changes `RW_HW` to software precedence (`precedence = sw;`). Pass the same `--access-map` file to `lint`, `gen`, and `doc`:

```bash
csr_gen gen examples/inputs/access_demo.xlsx -o examples/build/custom --targets rdl,rtl --strict \
  --access-map examples/inputs/access_override.yaml
```

## 4. `vision` Timing, Shadowing, and Interrupts

### Shadow Buffers, Counters, and External Interfaces

| Offset | Object | Behavior |
|---|---|---|
| 0x00 | `CTRL` | bit 0 enable, bits 2:1 mode, bit 3 `W1P` soft reset, bit 4 load request (cleared on VSYNC via Row 31 `BIND`) |
| 0x04 | `AWB_GAIN` | `W:vsync_commit` buffers writes until VSYNC. Two U8.8 gains reset to `0x0100` (1.0): low 16 bits red, high 16 bits blue |
| 0x08 | `FRAME_STAT` | HW updates `sum_luma.next` with `we`; `R:eof_latch` snapshots at end of frame for SW reads |
| 0x10–0x1F | `CH_CFG` | 4 channels, low 16 bits hold per-channel weight |
| 0x40, 0x44 | `PKT_CNT` | 64-bit saturating counter on 32-bit bus; `R` shadow latches full 64-bit value when reading low word |
| 0xA0 | `CMD_FIFO` | `EXT_REG` write port; external logic consumes `req`/`wr_data`/`wr_biten` and returns `wr_ack` |
| 0xB0–0xBF | `RSVD_GAP` | `RSVD(razwi)` reads zero and ignores writes (4 placeholder registers) |
| 0x400–0x7FF | `GAMMA_LUT` | `MEM` `GAMMA_LUT[256]` × 32-bit (1024 bytes); external SRAM handles `req`/`addr`/`req_is_wr` and returns ack/data |

Column `H` also accepts `W`, `R`, or `W:vsync_commit; R:eof_latch`. Explicit trigger signals must declare polarity. **Before a write buffer commits, reads return the active value** — software should track pending values or write the full register at once. Shadowing is disallowed on `EXT_REG` and inside `EXT_REGFILE`.

### Interrupt Group Expansion

`INTR2` expands to `INTR(raw,en)` (`ERR_INTR` @ `0x60`), `INTR3` to `INTR(raw,en,force)` (`WARN_INTR` @ `0x70`), and `INTR4` to `INTR(raw,en,stat,force)`. `IRQ_TOP` (Rows 26–27) expands to:

| Offset | Register | bit 0 `frame_done`, bit 1 `line_done` |
|---|---|---|
| 0x80 | `IRQ_TOP_RAW` | Raw sticky events, write-1-to-clear |
| 0x84 | `IRQ_TOP_EN` | Enable mask (1 = enabled, default 0) |
| 0x88 | `IRQ_TOP_STAT` | Read-only masked status, wired externally as `RAW & EN` |
| 0x8C | `IRQ_TOP_FORCE` | Write-1 single-cycle set pulse for bring-up/testing |

Wire `STAT` using the generated [integration hints](output/vision/vision_integration_hints.txt):

```systemverilog
assign hwif_in.IRQ_TOP_STAT.frame_done.next = hwif_out.IRQ_TOP_RAW.frame_done.value & hwif_out.IRQ_TOP_EN.frame_done.value;
```

[channels.xlsx](inputs/channels.xlsx) Rows 21–27 cover additional combinations:
- Each event is 1 bit. Edges: `POS`, `NEG`, `BOTH`, `LEVEL`, `NONSTICKY` (`NONSTICKY` cannot pair with `force` or `clr`).
- `raw` is required. `mask` (1 = masked) is mutually exclusive with `en`; `clr` provides a dedicated clear pulse (making sticky `RAW` read-only); `halten` and `haltmask` are mutually exclusive.
- Column `G` sets reset for `en`/`halten` (default 0) and `mask`/`haltmask` (default 1). `reset=1` in column `J` also affects sticky `RAW`. `FORCE`/`CLR` always reset to 0; `STAT` and non-sticky `RAW` have no reset and skip parity.
- Components emit in listed order. `stride=0x8; suffix=R,M,H` places `STOP_IRQ_R/M/H` at `0xE0/0xE8/0xF0`.

## 5. `channels` Scopes and RDL Extensions

### Automatic vs. Explicit `REGFILE` Stride

`CH[8]` computes stride from the actual regfile size; add `+=stride` only when fixed spacing is required by the address map:

| Syntax | `CH[0].LIMIT` | `CH[1].CFG` | `CH[1].LIMIT` |
|---|---|---|---|
| `CH[8]` | `0x104` | `0x108` | `0x10C` |
| `CH[8]+=0x20` | `0x104` | `0x120` | `0x124` |

In [channels HTML](output/channels/html/index.html), `CH` keeps the explicit `0x20` stride (`CH[1].LIMIT` at `0x24`, or `0x40002024` in [SoC HTML](output/soc/html/index.html); see [expanded view](regfile-expanded.png)). Arrays expanding past 2048 nodes fall back to on-demand index switching to keep browser rendering fast.

### Row-by-Row Highlights

| Input | Expansion Effect |
|---|---|
| Row 11 `INCLUDE` | Includes [common.rdl](inputs/common.rdl) defining UDP `board_id` (see top of [channels.rdl](output/channels/rdl/channels.rdl)) |
| Row 12 `PROP` | Native scope statement `lsb0; board_id = 17;` |
| Row 13 `SIGNAL` | `soft_reset` (`activelow; async`), referenced by fields via `resetsignal=soft_reset` |
| Rows 14–15 `ENUM` | Declares named enum `STATE_E` reused by `CFG` in column `I` |
| Rows 16–19 `REGFILE` | `CH[2]+=0x20` closed by `END_REGFILE` |
| Rows 20, 28 `RSVD` | Default `gap` reserves space with a comment; `blackbox` emits external mem; `razwi` emits read-zero/write-ignore regs |
| Rows 29–31 `REGFILE(external)` | Alias `EXT_REGFILE`; external regfiles and `MEM` must be power-of-two aligned |
| `vision` Row 31 `BIND` | `CTRL.load_en->hwclr = vsync_commit;` emitted at scope tail |

Column `J` applies overrides in row and in-cell order (`saturate`, `we=false`, `!paritycheck`, `reg:`/`field:`/`mem:`/`rf:` prefixes, and constant expressions like `reset=1 << 2`).

## 6. SoC Integration & External IP Imports

Map sheets use Rows 1–3 for `@type=map`, `@module`, `@desc`, Row 5 for headers, and Row 6+ for entries. Mounting [soc.xlsx](inputs/soc.xlsx) and [peripherals.xlsx](inputs/peripherals.xlsx) produces [soc_addr_map.md](output/soc/soc_addr_map.md):

| Address Range | Hierarchy | Source / Role |
|---|---|---|
| `0x40000000–0x40000FFF` | `u_vision` | Block sheet (span `0x800`, 50% of window) |
| `0x40001000–0x40001FFF` | `u_access` | Field access policy matrix |
| `0x40002000–0x40002FFF` | `u_channels` | Channel regfiles & external window |
| `0x40003000–0x40003FFF` | `future` | Map-level `RSVD` placeholder |
| `0x40004000–0x40005FFF` | `u_periph.u_uart[2]` | Two instances of the same RDL (4K each) |
| `0x40006000–0x40006FFF` | `u_periph.u_gpio` | IP-XACT `gpio` memoryMap |
| `0x40007000–0x40007FFF` | `u_periph.u_timer` | SystemVerilog UVM RAL `apb` map |
| `0x40008000–0x4000FFFF` | `sram` | Map-level `MEM` (32K RW window) |

- **XLSX**: Recursively mounts Block or child Map sheets with cycle, overlap, and window-overflow checks.
- **RDL**: Compiles in mount order sharing context; select `addrmap` with `TopName`.
- **IP-XACT**: Select `memoryMap` with `TopName`.
- **RAL**: Supports `.sv`, `.svh`, and `.f` filelists ([files.f](inputs/ral/files.f) uses `+incdir+include` for [offsets.svh](inputs/ral/include/offsets.svh)). Pass macros via `+define+NAME=VALUE` or `-D NAME=VALUE`. `TopName` accepts `Block`, `Block:Map`, or `pkg::block:map` (`timer_pkg::timer_block:apb`).

### Macro-Driven Addresses

Passing `-D TIMER_BASE=64` updates [timer_pkg__timer_block__apb.rdl](output/soc/rdl/timer_pkg__timer_block__apb.rdl):

```systemrdl
timer_pkg__period_reg__t channel[2] @ 0x40 += 0x4;
```

Omitting `-D` falls back to `0x20` from `offsets.svh`:

```bash
csr_gen doc examples/inputs/soc.xlsx -o examples/build/default_timer --targets rdl,summary --strict
grep 'channel\[2\]' examples/build/default_timer/rdl/timer_pkg__timer_block__apb.rdl
```

## 7. Exports, Verification, and Troubleshooting

| Target | Purpose |
|---|---|
| `rdl` | Single-block RDL (`gen`), or full RDL tree + [manifest.json](output/soc/rdl/manifest.json) (`doc`) |
| `rtl` | `gen` only. Compile `*_pkg.sv` before `*.sv`; wire using `*_hwif.rpt` and `*_integration_hints.txt` |
| `cheader` | C register structs, masks, shifts, widths, and reset macros ([soc.h](output/soc/cheader/soc.h)) |
| `uvm` | UVM RAL packages ([soc_ral.sv](output/soc/uvm/soc_ral.sv)) |
| `html` | Self-contained offline HTML with address tree, bit layout, live diff, and search |
| `summary` | `doc` only. Markdown and CSV address maps |
| `ipxact` | IP-XACT XML (demonstrated on register-only `access_demo`) |

Recompile from the manifest and verify 6 key addresses with [check_addresses.py](check_addresses.py):

```bash
python examples/check_addresses.py
python examples/check_addresses.py examples/build/soc/rdl
```

**IP-XACT boundary**: Exporting `vision` to IP-XACT emits `W_IPXACT_MEM_DROPPED` (failing with exit code `1` under `--strict`):

```bash
csr_gen lint examples/inputs/soc.xlsx -D TIMER_BASE=64 --diag-format json --strict
csr_gen gen examples/inputs/vision.xlsx -o examples/build/rejected --targets rdl,ipxact --strict
```

Optional RTL, C header, ABI diff, round-trip, and Git textconv checks:

```bash
verilator --lint-only --top-module vision -Wno-fatal \
  examples/output/vision/rtl/vision_pkg.sv examples/output/vision/rtl/vision.sv
gcc -std=c11 -fsyntax-only -Iexamples/output/vision/cheader examples/check_layout.c

# Compare checked-in RDL against editable Excel (exit 0 when ABI-equivalent)
csr_gen diff examples/output/vision/rdl/vision.rdl examples/inputs/vision.xlsx --fail-on-breaking

# Round-trip RDL back to a styled Excel workbook
csr_gen from-rdl examples/output/vision/rdl/vision.rdl -o examples/build/vision_roundtrip.xlsx --force

# Render deterministic plain-text Excel output for Git diffs
csr_gen textconv examples/inputs/soc.xlsx
```
