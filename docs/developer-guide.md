# csr_gen Developer Guide

> Version `1.1.0` · [中文版](developer-guide.zh-CN.md) · [User Guide](user-guide.md) · [LLM Guide](../llms.txt)

This guide covers repository architecture, core modules, frontend offline HTML/Workbench internals, testing workflows, and extension points for contributors.

---

## 1. Development Setup

```bash
git clone https://github.com/NuIIDEATH/soc_csr_gen.git
cd soc_csr_gen
uv venv --python 3.12 .venv
uv pip install -e ".[dev]"

# Quality checks
.venv/bin/ruff check .
.venv/bin/pytest -q
./examples/run.sh
uv build --offline
```

Optional tools used by tests/checks:
- `node` — runs JS engine unit tests in `tests/test_offline_html_workbench.py`.
- `verilator` / `gcc` — optional RTL & C header checks documented in [examples/README.md](../examples/README.md).

---

## 2. Architecture Overview

```text
Block / Map .xlsx
   │
   ▼
loader.py              ── OpenPyXL dual-load (data_only=True/False), sheet auto-selection
   │
   ▼
block_parser.py /      ── Micro-syntax (syntax.py), row parsing, SourceLoc tracking
map_parser.py
   │
   ▼
expander.py            ── INTR expansion, Kind aliases, property inheritance, access_map.yaml
   │
   ▼
validator.py           ── Static checks (bit overlap, alignment, resets, triggers, enums)
   │
   ▼
emitter.py +           ── Jinja2 templates (block.rdl.j2 / map.rdl.j2) + line-level SourceMap
templates/*.j2
   │
   ▼
runner.py /            ── SystemRDL compile, importers (IP-XACT / pyslang RAL), PeakRDL backends
map_runner.py
   │
   ├── offline_html.py ── Self-contained HTML bundler + templates/{instances,reference,workbench}.{js,css}
   └── publish.py      ── Staging, atomic file-by-file swap, rollback, .csr_gen_manifest.json cleanup
```

---

## 3. Source Module Map (`src/csr_gen/`)

| Module / Asset | Responsibility |
| :--- | :--- |
| `__init__.py` | Package version (`__version__ = "1.1.0"`; keep in sync with `pyproject.toml`) |
| `cli.py` | Click CLI entrypoints: `init`, `lint`, `gen`, `doc`, `from-rdl`, `diff`, `textconv`, `ref` |
| `config.py` | Loads & validates `data/access_map.yaml` (and user `--access-map` overrides) |
| `data/access_map.yaml` | 20 built-in field access policies, `intr_edge`, `mem_access`, `kind_aliases` |
| `models.py` | Pydantic IR models for Block & Map specs, registers, fields, enums, signals, nodes |
| `diagnostics.py` | `SourceLoc`, `SourceMap`, `DiagnosticBag`, text/JSON formatting |
| `syntax.py` | Parsers for bit slices, offsets/sizes, Verilog literals, arrays/strides, `RDL_Props` |
| `loader.py` | Safe workbook loading, merged/formula checks (`E005`), `@type` sheet discovery |
| `block_parser.py` | Parses Block sheets (`A:K` + metadata rows 1–8) into raw IR with `cell_locs` |
| `map_parser.py` | Parses Map sheets (`A:H` + metadata rows 1–3) |
| `expander.py` | Expands `INTR(...)`, resolves `ENUM`/`SIGNAL`/aliases, applies property cascade |
| `validator.py` | Static semantic checks (`E101`–`E303`, `W101`–`W108`) |
| `emitter.py` | Renders SystemRDL 2.0 via `templates/block.rdl.j2` / `map.rdl.j2` with `@src` comments |
| `runner.py` | Single-block `lint`/`gen` orchestration & PeakRDL backend invocations |
| `map_runner.py` | Recursive Map compilation, cycle/overlap/window checks (`E401`–`E406`), `manifest.json` |
| `importers/ipxact_importer.py` | IP-XACT `.xml` import wrapper |
| `importers/ral_importer.py` | `pyslang` AST static analyzer for UVM RAL (`.sv`, `.svh`, `.f`) |
| `rdl_to_excel.py` | Reverse `.rdl` → styled `.xlsx` converter (`from-rdl`) |
| `differ.py` | Semantic ABI diff engine across `.xlsx`/`.rdl` (`BREAKING` vs `SAFE`) |
| `textconv.py` | Deterministic plain-text Excel renderer for Git `diff.csr.textconv` |
| `template_gen.py` & `sheet_design.py` | Zero-VBA Excel generator (dropdowns, 5-layer CF, `OVERVIEW`, `LEGEND`, `Guide`) |
| `offline_html.py` | Bundles PeakRDL-html into one `file://`-safe `index.html` + HW metadata injection |
| `publish.py` | Atomic staged publishing, rollback on error, manifest digest cleanup |

---

## 4. Offline HTML & Trace Workbench Internals

All frontend assets live in `src/csr_gen/templates/` and **must stay 100% offline with zero external JS/CSS dependencies**.

| File | Role |
| :--- | :--- |
| `instances.js` | Expands array instances in the sidebar tree (fallback to lazy/sparse tree above 2,048 nodes) and exposes `window.csrSidebar` (`updateAnnotations`, `clear`, `isFullTree`) |
| `reference.css` | Core light/dark theme tokens, datasheet layout, interactive bitmap, print rules |
| `reference.js` | Decorates register/address pages, builds interactive bit layout, handles live bit-diff tracking, Snippet Copy, `syncTraceBannerAndReg()`, and `syncTraceAddressTable()` |
| `workbench.css` | 3-pane docked layout, top-right Trace toggle, scrubber, virtual scroll rows, unified inputs, range pills, sidebar heat badges |
| `workbench.js` | Pure-`BigInt` engines (`TraceParser`, `AddrResolver`, `ReplayEngine`, `TraceLinter`, `DumpDecoder`, `exportReplayScript`), `window.csrTraceSession`, virtual scroll, drag selection, `localStorage` prefs |

### Key Frontend Contracts & Invariants

1. **Pure `BigInt`**: Never convert 32-bit/64-bit register values or addresses to JS `Number` for bit manipulation.
2. **Do not pollute PeakRDL's `RegValueRegistery`**: `syncTraceBannerAndReg()` updates `editor.value`, guards `update_field_value_testers()` with `suppressEditorHook = true`, clears `activeReg.lastDeltaBits = []`, sets `activeReg.lastVal`, and calls `refreshBits(true)` directly.
3. **SystemRDL built-in property defaults**: In Python (`differ.py`, `offline_html.py`), call `node.get_property(prop)` **without** `default=None` for built-in RDL properties (e.g. `sw`, `hw`, `resetsignal`), because passing `default=None` overrides SystemRDL's semantic defaults.
4. **Isolate replay caching**: `ReplayEngine.getIsolated(fromIdx)` caches isolated sub-engines with `idxOffset = fromIdx`, keeping event/blame/diagnostic indices aligned with original trace lines.
5. **Node.js testability**: `workbench.js` exports `globalThis.__csrWorkbench` and returns early when `typeof document === "undefined"`.
6. **File URL safety**: Wrap `localStorage` access in `try/catch` and escape `</script` sequences inside embedded payloads (`offline_html.py`).

---

## 5. Common Development Tasks

### Adding a New Access Policy
1. Add the entry under `field_access` in `src/csr_gen/data/access_map.yaml`.
2. Verify `reset_policy` (`required`, `optional`, `forbidden`, `zero_only`) and SystemRDL `props`.
3. Add coverage in `tests/test_block_features_matrix.py` (and `examples/inputs/access_demo.xlsx` if showcasing it).

### Adding a Diagnostic Code
1. Emit via `bag.error(code, loc, message, ...)` or `bag.warn(...)` using the nearest `cell_locs` entry.
2. Document the code in the `Diagnostics Reference` table in `README.md`.
3. Add a targeted pytest asserting both the code and `loc.row`.

### Testing & Browser Verification
- Full suite: `.venv/bin/pytest -q` (includes Node.js engine tests).
- Lint: `.venv/bin/ruff check .`.
- Packaging: `uv build --offline` and verify templates + `data/access_map.yaml` are inside `dist/csr_gen-*.whl`.
- **Headless Chromium CDP**: `offline_html.py` changes should be smoke-tested on both `examples/build/vision/html/index.html` and `examples/build/soc/html/index.html` with zero console errors or uncaught exceptions.

---

## 6. Release Checklist

1. Bump `version` in `pyproject.toml` and `__version__` in `src/csr_gen/__init__.py` (plus version assertions in tests).
2. Run `.venv/bin/ruff check . && .venv/bin/pytest -q`.
3. Run `./examples/run.sh`.
4. Run `uv build --offline` and verify `.venv/bin/csr_gen --version`.
5. Commit, tag (`git tag -a vX.Y.Z -m "Release vX.Y.Z"`), and push `main` and the tag.
