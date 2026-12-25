"""Tests for offline HTML workbench metadata export, bundling, and JS engine unit tests."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from csr_gen.loader import load_workbook_checked
from csr_gen.runner import run_block_gen
from csr_gen.template_gen import generate_block_template, save_workbook_atomic


def _extract_ral_data(html_text: str) -> list[dict]:
    marker = "var RALData = "
    start = html_text.find(marker)
    if start == -1:
        # Newer PeakRDL-html stores RALData inside csrAssets["data/ral-data.json"]
        assets_marker = 'const csrAssets = '
        a_idx = html_text.index(assets_marker) + len(assets_marker)
        end_idx = html_text.index(";\n", a_idx)
        assets = json.loads(html_text[a_idx:end_idx])
        for k, v in assets.items():
            if k.startswith("data/") and k.endswith(".json"):
                parsed = json.loads(v)
                if isinstance(parsed, list):
                    return parsed
        raise AssertionError("Could not locate RALData in embedded csrAssets")
    s = start + len(marker)
    e = html_text.index(";\n", s)
    return json.loads(html_text[s:e])


def test_offline_html_exports_hw_metadata_and_bundles_workbench(tmp_path: Path):
    xlsx = tmp_path / "wb_meta.xlsx"
    generate_block_template(xlsx, module_name="wb_meta", overwrite=True)
    wb = load_workbook_checked(xlsx)
    ws = wb["Sheet1"]
    rows = [
        ["SIGNAL", "", "commit_sig", "", "", "", "", "", "", "activehigh", ""],
        ["REG", "0x0", "CTRL", "en", "[0]", "RW", "0", "", "0:OFF; 1:ON", "", ""],
        ["", "", "", "pulse", "[1]", "W1P", "0", "", "", "", ""],
        ["", "", "", "w1c_f", "[2]", "W1C", "0", "", "", "", ""],
        ["", "", "", "ro_st", "[3]", "RO", "", "", "", "", ""],
        ["", "", "", "rc_f", "[4]", "RC", "0", "", "", "", ""],
        ["REG", "0x4", "SHAD", "cfg", "[7:0]", "RW", "0x10", "W:commit_sig", "", "", ""],
        ["REG", "0x10", "WIDE64", "cnt", "[63:0]", "CNT_RO", "0", "R", "", "regwidth=64; accesswidth=32", ""],
    ]
    for off, rvals in enumerate(rows):
        for c, v in enumerate(rvals, start=1):
            if v != "":
                ws.cell(11 + off, c, v)
    save_workbook_atomic(wb, xlsx, overwrite=True)

    out_dir = tmp_path / "out"
    code, bag, _ = run_block_gen(xlsx, out_dir, targets=["html"])
    assert code == 0, bag.format_text(color=False)

    html_text = (out_dir / "html" / "index.html").read_text(encoding="utf-8")
    assert "csr-dock" in html_text
    assert "csr-crumb-row" in html_text
    assert "csr-wb-line-num" in html_text
    assert "csr-wb-range-in" in html_text
    assert "csr-wb-filter-input" in html_text
    assert "csrTraceSession" in html_text
    assert "csrSidebar" in html_text
    assert "TraceParser" in html_text
    assert "DumpDecoder" in html_text
    assert "csr-snippet-select" in html_text

    ral_data = _extract_ral_data(html_text)
    by_name = {n["name"]: n for n in ral_data if isinstance(n, dict) and "name" in n}

    ctrl = by_name["CTRL"]
    fields = {f["name"]: f for f in ctrl["fields"]}
    assert "sw" not in fields["en"]  # default rw omitted
    assert fields["en"]["hw"] == "r"
    assert fields["en"]["enum"] == {"0": "OFF", "1": "ON"}
    assert fields["pulse"]["sp"] is True
    assert fields["w1c_f"]["ow"] == "woclr"
    assert fields["w1c_f"]["hwm"] is True
    assert fields["ro_st"]["sw"] == "r"
    assert fields["ro_st"]["hwm"] is True
    assert fields["rc_f"]["or"] == "rclr"

    shad = by_name["SHAD"]
    assert shad["bw"] == "commit_sig"

    wide = by_name["WIDE64"]
    assert wide["regwidth"] == 64
    assert wide["aw"] == 32
    assert wide["br"] is True
    assert wide["fields"][0]["hwm"] is True


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_workbench_js_engines_via_node():
    wb_js = Path("src/csr_gen/templates/workbench.js").resolve()
    script = f"""
const assert = require("assert");
const fs = require("fs");
eval(fs.readFileSync({json.dumps(str(wb_js))}, "utf8"));
const {{ TraceParser, AddrResolver, ReplayEngine, TraceLinter, DumpDecoder, exportReplayScript }} = globalThis.__csrWorkbench;

// 1. TraceParser: 5 formats + writel(val, addr) swap + baseOffset + TRIG
const log = [
    "// comment line",
    "[10ns] writel(0x00000005, 0x40000000)",
    "[20ns] devmem 0x40000004 32 0x000000AA",
    "TRIG commit_sig",
    "mw.l 0x40000010 0x11223344",
    "UVM_INFO write addr=0x40000014 data=0x55667788",
    "R, 0x40000000, 0x00000001",
    "0x40000008: 0x00000001",
].join("\\n");
const entries = TraceParser.parse(log, {{ baseOffset: 0x40000000n }});
assert.strictEqual(entries.length, 7);
assert.strictEqual(entries[0].op, "W");
assert.strictEqual(entries[0].effAddr, 0n);
assert.strictEqual(entries[0].val, 5n);
assert.strictEqual(entries[2].op, "TRIG");
assert.strictEqual(entries[2].target, "commit_sig");
assert.strictEqual(entries[4].effAddr, 0x14n);
assert.strictEqual(entries[4].val, 0x55667788n);
assert.strictEqual(entries[5].op, "R");
assert.strictEqual(entries[6].op, "W");

// 2. AddrResolver: nested array + 64-bit split
const nodes = [
    {{ name: "top", kind: "Address map", offset: 0n, size: 0x100n, children: [1, 2, 3, 4, 5] }},
    {{
        name: "CTRL", kind: "Register", offset: 0x0n, size: 4n, regwidth: 32,
        fields: [
            {{ name: "en", msb: 0, lsb: 0, hasReset: true, reset: 0, hw: "r" }},
            {{ name: "pulse", msb: 1, lsb: 1, hasReset: true, reset: 0, sw: "w", sp: true }},
            {{ name: "w1c", msb: 2, lsb: 2, hasReset: true, reset: 1, ow: "woclr", hwm: true }},
            {{ name: "ro", msb: 3, lsb: 3, hasReset: false, sw: "r", hwm: true }},
            {{ name: "lock", msb: 4, lsb: 4, hasReset: true, reset: 0, sw: "rw1" }},
            {{ name: "rc", msb: 5, lsb: 5, hasReset: true, reset: 1, sw: "r", or: "rclr", hwm: true }},
        ],
    }},
    {{
        name: "SHAD", kind: "Register", offset: 0x4n, size: 4n, regwidth: 32, bw: "commit_sig",
        fields: [{{ name: "cfg", msb: 7, lsb: 0, hasReset: true, reset: 0 }}],
    }},
    {{
        name: "WIDE64", kind: "Register", offset: 0x10n, size: 8n, regwidth: 64, aw: 32,
        fields: [{{ name: "data", msb: 63, lsb: 0, hasReset: true, reset: 0 }}],
    }},
    {{
        name: "ARR", kind: "Register", offset: 0x20n, size: 4n, dims: [2, 2], stride: 8n, regwidth: 32,
        fields: [{{ name: "v", msb: 7, lsb: 0, hasReset: true, reset: 0 }}],
    }},
    {{
        name: "STATE", kind: "Register", offset: 0x08n, size: 4n, regwidth: 32,
        fields: [{{ name: "mode", msb: 1, lsb: 0, hasReset: true, reset: 0, enum: {{ "1": "RUN" }} }}],
    }},
];
const ral = {{ get_node: id => nodes[id] }};
const resolver = new AddrResolver(ral, [0]);
const hArr = resolver.resolve(0x20n + 3n * 8n);
assert.strictEqual(hArr.kind, "reg");
assert.strictEqual(hArr.path, "top.ARR[1][1]");
assert.strictEqual(resolver.resolve(0x24n).kind, "gap");
const hWideHi = resolver.resolve(0x14n);
assert.strictEqual(hWideHi.byteOff, 4);

// 3. ReplayEngine: W1P, W1C, RW1, RC, RO, Shadow, Read Mismatch, events & blame
const rLog = [
    "W 0x00 0x1F",          // en=1, pulse=1 (stays 0), w1c cleared (0), ro write ignored, lock=1 (locks)
    "W 0x00 0x00",          // lock=0 ignored (RW1_ALREADY_LOCKED)
    "R 0x00 0x20",          // en expected 1 got 0 -> READ_MISMATCH; rc cleared (0)
    "W 0x04 0xAB",          // shadow pending
    "TRIG commit_sig",      // shadow committed
    "W 0x10 0x11223344",    // wide64 low
    "W 0x14 0x55667788",    // wide64 high
].join("\\n");
const rEnts = TraceParser.parse(rLog);
const replay = new ReplayEngine(resolver, rEnts, {{ mode: "hw" }});
const stCtrl = replay.finalState.get("top.CTRL");
assert.strictEqual(stCtrl.pulseCounts.pulse, 1);
assert.strictEqual(stCtrl.activeVal, 0x10n); // en cleared to 0 by line 2, lock stays 1; w1c=0, rc=0, pulse=0
assert.strictEqual(stCtrl.events.length, 3);
assert.strictEqual(stCtrl.fieldBlame.get("en").lastLine, 2);
assert.strictEqual(replay.finalState.get("top.SHAD").activeVal, 0xABn);
assert.strictEqual(replay.finalState.get("top.WIDE64").activeVal, 0x5566778811223344n);

const diagCodes = new Set(TraceLinter.analyze(replay).map(d => d.code));
assert(diagCodes.has("WRITE_TO_RO"));
assert(diagCodes.has("RW1_ALREADY_LOCKED"));
assert(diagCodes.has("READ_MISMATCH"));

// 4. DumpDecoder: decode non-default regs with enum translation
const decoded = DumpDecoder.decode("0x40000008: 0x00000001 // inline comment", resolver, {{ baseOffset: 0x40000000n }});
assert.strictEqual(decoded.length, 1);
assert.strictEqual(decoded[0].path, "top.STATE");
assert.strictEqual(decoded[0].fields[0].enumName, "RUN");

// 5. Audit fixes: P0-2, P0-3, P0-4, P1-8, P1-9
const p8Log = [
    "R 0x0008 -> 0x1234",
    "APB_RD 0x0008 0x5678",
    "UVM write addr=0x0000 data=0",
    "iowrite16(0x00AB, 0x0004)",
].join("\\n");
const p8 = TraceParser.parse(p8Log);
assert.strictEqual(p8.length, 4);
assert.strictEqual(p8[0].op, "R");
assert.strictEqual(p8[0].val, 0x1234n);
assert.strictEqual(p8[1].op, "R");
assert.strictEqual(p8[1].val, 0x5678n);
assert.strictEqual(p8[2].val, 0n);
assert.strictEqual(p8[3].busBits, 16);
assert.strictEqual(p8[3].val, 0xABn);

// P0-2: READ_MISMATCH diagnostics serialize cleanly via JSON.stringify
JSON.stringify(replay.diagnostics);

// P0-4: Shadow TRIG appends COMMIT event with updated afterVal
const shadEvts = replay.finalState.get("top.SHAD").events;
assert.strictEqual(shadEvts.at(-1).op, "COMMIT");
assert.strictEqual(shadEvts.at(-1).afterVal, 0xABn);

// P0-3: 64-bit split Read does NOT clobber the unread half or false-flag READ_MISMATCH
const w64Log = [
    "W 0x10 0x11223344",
    "W 0x14 0x55667788",
    "R 0x10 0x11223344",
    "R 0x14 0x55667788",
].join("\\n");
const r64 = new ReplayEngine(resolver, TraceParser.parse(w64Log), {{ mode: "hw" }});
assert.strictEqual(r64.finalState.get("top.WIDE64").activeVal, 0x5566778811223344n);
assert.strictEqual(r64.diagnostics.filter(d => d.code === "READ_MISMATCH").length, 0);

// P1-9: DumpDecoder 64-bit single-beat preserves resetVal on unread half & strips inline comments
nodes[3].fields[0].reset = 0xAABBCCDD00000000n;
const d64 = DumpDecoder.decode("0x10: 0x00001234 # low half only", resolver);
assert.strictEqual(d64.length, 1);
assert.strictEqual(d64[0].val, 0xAABBCCDD00001234n);

// 6. Trace Workbench v2: diffRange (Accumulate vs Isolate), exportReplayScript & large trace perf
const winLog = [
    "W 0x00 0x01", // idx 0: en=1
    "W 0x00 0x01", // idx 1: noop write
    "W 0x08 0x01", // idx 2: STATE.mode=1 (RUN)
    "R 0x08 0x01", // idx 3: read
    "W 0x08 0x02", // idx 4: STATE.mode=2
].join("\\n");
const wRep = new ReplayEngine(resolver, TraceParser.parse(winLog), {{ mode: "hw" }});
const acc = wRep.diffRange(2, 4, {{ isolate: false }});
// In Accumulate mode [2..4], CTRL was already 0x01 before idx 2 so netChangedMask == 0n
assert.strictEqual(acc.regs.get("top.CTRL").netChangedMask, 0n);
assert.strictEqual(acc.regs.get("top.STATE").baseVal, 0n);
assert.strictEqual(acc.regs.get("top.STATE").activeVal, 2n);
assert.strictEqual(acc.regs.get("top.STATE").writes, 2);
assert.strictEqual(acc.regs.get("top.STATE").reads, 1);

const iso = wRep.diffRange(2, 4, {{ isolate: true }});
assert.strictEqual(iso.regs.has("top.CTRL"), false);
assert.strictEqual(iso.regs.get("top.STATE").activeVal, 2n);

// exportReplayScript strips reads and noop writes
const scriptOut = exportReplayScript(wRep, 0, 4, "writel");
const scriptLines = scriptOut.trim().split("\\n");
assert.strictEqual(scriptLines.length, 3);
assert(scriptLines[0].includes("writel(0x00000001, 0x00000000);"));
assert(exportReplayScript(wRep, 2, 4, "devmem").includes("devmem 0x00000008 32 0x00000002"));
assert(exportReplayScript(wRep, 2, 4, "mwl").includes("mw.l 0x00000008 0x00000002"));

// Large trace (2000 lines) checkpoint time-travel speed check
const bigLines = [];
for (let i = 0; i < 2000; i++) bigLines.push("W 0x08 0x" + (i & 3).toString(16));
const bigRep = new ReplayEngine(resolver, TraceParser.parse(bigLines.join("\\n")), {{ mode: "hw" }});
const t0 = Date.now();
const mid = bigRep.diffRange(500, 1500, {{ isolate: false }});
const elapsedMs = Date.now() - t0;
assert(mid.regs.has("top.STATE"));
assert(elapsedMs < 500, "diffRange took too long: " + elapsedMs + "ms");

// 7. Deep audit frontend regressions: P0 #3, P0 #4, P1 #12, P1 #13, P2 #18, P2 #19
// P0 #3: DumpDecoder bare-hex (no 0x prefix, all-digit hex, short hex)
const bareDump = DumpDecoder.decode("40000008: 00000001\\n40000020: 1a", resolver, {{ baseOffset: 0x40000000n }});
assert.strictEqual(bareDump.length, 2);
assert.strictEqual(bareDump[0].path, "top.STATE");
assert.strictEqual(bareDump[0].val, 1n);
assert.strictEqual(bareDump[1].path, "top.ARR[0][0]");
assert.strictEqual(bareDump[1].val, 0x1an);

// P0 #4 & P2 #19: 64-bit reg WITHOUT narrow aw preserves full 64-bit write, and external reg Read has 0 READ_MISMATCH
const nodesExt = [
    {{ name: "top", kind: "Address map", offset: 0n, size: 0x100n, children: [1, 2, 3, 4] }},
    {{
        name: "FULL64", kind: "Register", offset: 0x0n, size: 8n, regwidth: 64,
        fields: [{{ name: "v", msb: 63, lsb: 0, hasReset: true, reset: 0 }}],
    }},
    {{
        name: "EXT_REG", kind: "Register", offset: 0x8n, size: 4n, regwidth: 32, ext: true,
        fields: [{{ name: "st", msb: 7, lsb: 0, hasReset: true, reset: 0 }}],
    }},
    {{
        name: "CH", kind: "Register file", offset: 0x20n, size: 0x10n, dims: [2], stride: 0x10n, children: [5, 6],
    }},
    {{
        name: "OTHER", kind: "Register", offset: 0x40n, size: 4n, regwidth: 32,
        fields: [{{ name: "go", msb: 0, lsb: 0, hasReset: true, reset: 0 }}],
    }},
    {{
        name: "CFG", kind: "Register", offset: 0x0n, size: 4n, regwidth: 32, bw: "CH[].TRIG",
        fields: [{{ name: "v", msb: 7, lsb: 0, hasReset: true, reset: 0 }}],
    }},
    {{
        name: "TRIG", kind: "Register", offset: 0x4n, size: 4n, regwidth: 32,
        fields: [{{ name: "go", msb: 0, lsb: 0, hasReset: true, reset: 0 }}],
    }},
];
const resExt = new AddrResolver({{ get_node: id => nodesExt[id] }}, [0]);
const extLog = [
    "W 0x00 0x1122334455667788 // inline comment with 0xDEAD",
    "mwr 0x08 0x01 # inline hash comment",
    "R 0x08 0x77",
    "W 0x20 0xAA",       // CH[0].CFG pending
    "W 0x34 0x01",       // CH[1].TRIG must NOT commit CH[0].CFG
    "W 0x24 0x00",       // CH[0].TRIG same-value write MUST commit CH[0].CFG
].join("\\n");
const extEnts = TraceParser.parse(extLog);
assert.strictEqual(extEnts.length, 6);
const extRep = new ReplayEngine(resExt, extEnts, {{ mode: "hw" }});
assert.strictEqual(extRep.finalState.get("top.FULL64").activeVal, 0x1122334455667788n);
assert.strictEqual(extRep.diagnostics.filter(d => d.code === "READ_MISMATCH").length, 0);
// After line 5 (CH[1].TRIG), CH[0].CFG must still be pending (activeVal == 0)
assert.strictEqual(extRep.stateAt(4).get("top.CH[0].CFG").activeVal, 0n);
assert.strictEqual(extRep.stateAt(4).get("top.CH[0].CFG").pendingDirty, true);
// After line 6 (CH[0].TRIG), CH[0].CFG is committed (activeVal == 0xAA)
assert.strictEqual(extRep.finalState.get("top.CH[0].CFG").activeVal, 0xAAn);
assert.strictEqual(extRep.finalState.get("top.CH[0].CFG").pendingDirty, false);

// P1 #12: exportReplayScript chooses writeq / mw.q for 64-bit reg and respects isolate mode
const qScript = exportReplayScript(extRep, 0, 0, "writel");
assert(qScript.includes("writeq(0x1122334455667788, 0x00000000);"), qScript);
const mqScript = exportReplayScript(extRep, 0, 0, "mwl");
assert(mqScript.includes("mw.q 0x00000000 0x1122334455667788"), mqScript);
// In isolate mode [1..1], second write to CTRL=0x01 is NOT a noop (since isolated from idx 0)
const isoScript = exportReplayScript(wRep, 1, 1, "writel", {{ isolate: true }});
assert(isoScript.includes("writel(0x00000001, 0x00000000);"), isoScript);

// 8. Final patch regressions: P1-5 lowercase write/read + dec & mixed key-value, P1-4 Isolate RW1, P2-2 MULTI_WRITE_HOTSPOT line
const lcEnts = TraceParser.parse("write 0x0004 1\\nread 0x0004 -> 0\\nwrite 0x0004 data=0x5\\nread 0x0004 rdata=0x7");
assert.strictEqual(lcEnts.length, 4);
assert.strictEqual(lcEnts[0].op, "W");
assert.strictEqual(lcEnts[0].val, 1n);
assert.strictEqual(lcEnts[1].op, "R");
assert.strictEqual(lcEnts[1].val, 0n);
assert.strictEqual(lcEnts[2].op, "W");
assert.strictEqual(lcEnts[2].effAddr, 4n);
assert.strictEqual(lcEnts[2].val, 5n);
assert.strictEqual(lcEnts[3].op, "R");
assert.strictEqual(lcEnts[3].effAddr, 4n);
assert.strictEqual(lcEnts[3].val, 7n);

// P1-4: Lock RW1 before A (idx 0), then write lock=0 at idx 1 -> Accumulate blocks it, Isolate [1..1] allows it
const rw1Log = [
    "W 0x00 0x10", // idx 0: locks RW1 field 'lock' (bit 4)
    "W 0x00 0x00", // idx 1: writes lock=0 (RW1_ALREADY_LOCKED in Accumulate, clean in Isolate)
    "W 0x00 0x01", // idx 2: writes en=1, lock=0 (no lock change)
].join("\\n");
const rw1Rep = new ReplayEngine(resolver, TraceParser.parse(rw1Log), {{ mode: "hw" }});
const accRw1 = rw1Rep.diffRange(1, 2, {{ isolate: false }});
assert.strictEqual(accRw1.diagnostics.filter(d => d.code === "RW1_ALREADY_LOCKED").length, 2);
const isoRw1 = rw1Rep.diffRange(1, 2, {{ isolate: true }});
assert.strictEqual(isoRw1.diagnostics.filter(d => d.code === "RW1_ALREADY_LOCKED").length, 0);
const isoFinalEvents = rw1Rep.getIsolated(1).finalState.get("top.CTRL").events;
assert.strictEqual(isoFinalEvents[0].idx, 1);
assert.strictEqual(isoFinalEvents.length, 2);

// P2-2: MULTI_WRITE_HOTSPOT points to 3rd write (line 3), NOT trailing read (line 4)
const hotLog = [
    "W 0x08 0x01", // line 1
    "W 0x08 0x02", // line 2
    "W 0x08 0x03", // line 3
    "R 0x08 0x03", // line 4
].join("\\n");
const hotRep = new ReplayEngine(resolver, TraceParser.parse(hotLog), {{ mode: "hw" }});
const hotDiag = hotRep.diagnostics.find(d => d.code === "MULTI_WRITE_HOTSPOT");
assert(hotDiag, "Expected MULTI_WRITE_HOTSPOT diagnostic");
assert.strictEqual(hotDiag.line, 3);
assert.strictEqual(hotDiag.idx, 2);

// P0-1, P0-2, P1-1, P1-3 static contract checks
const wbSrc = fs.readFileSync({json.dumps(str(wb_js))}, "utf8");
assert(wbSrc.includes("ta.oninput = () => {{ ui.rawText = ta.value; recomputeTrace({{ preserveRange: true, collapseInput: false }}); }}"), "ta.oninput must not auto-collapse");
assert(wbSrc.includes("if (ui.replay) {{"), "setTab must preserve replay when returning to trace");
const refSrc = fs.readFileSync({json.dumps(str(Path("src/csr_gen/templates/reference.js").resolve()))}, "utf8");
assert(refSrc.includes("activeReg.lastDeltaBits = [];"), "syncTraceBannerAndReg must clear lastDeltaBits");
assert(refSrc.includes("suppressEditorHook = true;") && refSrc.includes("refreshBits(true);"), "syncTraceBannerAndReg must guard hook and unconditionally refreshBits(true)");
console.log("NODE_WB_OK");
"""
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"
    assert "NODE_WB_OK" in res.stdout
