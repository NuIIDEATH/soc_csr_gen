/* Trace Workbench v2: 3-Pane Docked DevTools Layout + Global csrTraceSession + Range [A, B].
 * Pure BigInt math, zero external dependencies, 100% file://-safe.
 * Exports globalThis.__csrWorkbench for direct Node.js unit testing. */
(() => {
    "use strict";

    function toBigInt(raw) {
        if (typeof raw === "bigint") return raw;
        if (typeof raw === "number") return BigInt(Math.trunc(raw));
        if (typeof raw !== "string") return null;
        const s = raw.trim().replace(/_/g, "");
        if (!s) return null;
        const svMatch = s.match(/^(?:\d+)?'([hHdDbBoO])([0-9a-fA-F]+)$/);
        if (svMatch) {
            const base = { h: "0x", d: "", b: "0b", o: "0o" }[svMatch[1].toLowerCase()];
            try { return BigInt(base + svMatch[2]); } catch (_) { return null; }
        }
        if (/^h[0-9a-fA-F]+$/i.test(s)) {
            try { return BigInt("0x" + s.slice(1)); } catch (_) { return null; }
        }
        if (/^0x[0-9a-fA-F]+$/i.test(s) || /^[0-9]+$/.test(s)) {
            try { return BigInt(s); } catch (_) { return null; }
        }
        if (/^[0-9a-fA-F]+$/.test(s)) {
            try { return BigInt("0x" + s); } catch (_) { return null; }
        }
        return null;
    }

    function toHexBigInt(raw) {
        if (typeof raw === "bigint") return raw;
        if (typeof raw === "number") return BigInt(Math.trunc(raw));
        if (typeof raw !== "string") return null;
        const s = raw.trim().replace(/_/g, "");
        if (!s) return null;
        const svMatch = s.match(/^(?:\d+)?'([hHdDbBoO])([0-9a-fA-F]+)$/);
        if (svMatch) {
            const base = { h: "0x", d: "", b: "0b", o: "0o" }[svMatch[1].toLowerCase()];
            try { return BigInt(base + svMatch[2]); } catch (_) { return null; }
        }
        if (/^h[0-9a-fA-F]+$/i.test(s)) {
            try { return BigInt("0x" + s.slice(1)); } catch (_) { return null; }
        }
        if (/^0x[0-9a-fA-F]+$/i.test(s)) {
            try { return BigInt(s); } catch (_) { return null; }
        }
        if (/^[0-9a-fA-F]+$/.test(s)) {
            try { return BigInt("0x" + s); } catch (_) { return null; }
        }
        return null;
    }

    function fmtHex(val, widthBits = 32) {
        const nibbles = Math.max(1, Math.ceil(Number(widthBits) / 4));
        const v = BigInt(val ?? 0n);
        const sign = v < 0n ? "-" : "";
        const abs = v < 0n ? -v : v;
        return sign + "0x" + abs.toString(16).toUpperCase().padStart(nibbles, "0");
    }

    function fieldBounds(f) {
        const lo = Math.min(Number(f.msb), Number(f.lsb));
        const hi = Math.max(Number(f.msb), Number(f.lsb));
        const width = hi - lo + 1;
        const localMask = (1n << BigInt(width)) - 1n;
        return { lo, hi, width, localMask, mask: localMask << BigInt(lo) };
    }

    function stripInlineComment(s) {
        let out = s;
        const idxSlash = out.indexOf("//");
        if (idxSlash >= 0) out = out.slice(0, idxSlash);
        const idxHash = out.indexOf("#");
        if (idxHash >= 0) out = out.slice(0, idxHash);
        return out.trim();
    }

    const HEX_TOK = `(?:0[xX][0-9a-fA-F_]+|(?:\\d+)?'[hHdDbBoO][0-9a-fA-F_]+|\\bh[0-9a-fA-F_]+)`;

    // 1. TraceParser
    const TraceParser = {
        parse(text, opts = {}) {
            const baseOffset = toBigInt(opts.baseOffset ?? 0n) ?? 0n;
            let customRegex = opts.customRegex || null;
            if (typeof customRegex === "string" && customRegex.trim()) {
                try { customRegex = new RegExp(customRegex.trim(), "i"); } catch (_) { customRegex = null; }
            }
            const rawLines = String(text || "").split(/\r?\n/);
            const entries = [];

            const reTrig = /^\s*(?:#trigger|TRIG)\s+([A-Za-z0-9_.[\]]+)\s*$/i;
            const reTsBracket = /^\s*\[([^\]]+)\]\s*(.*)$/;
            const reTsUnit = /^\s*(\d+(?:\.\d+)?\s*(?:fs|ps|ns|us|ms|s))\s*[:|]?\s+(.*)$/i;
            const reWriteValFirst = new RegExp(`\\b(writeq|writel|writew|writeb|iowrite64|iowrite32|iowrite16|iowrite8)\\s*\\(\\s*(${HEX_TOK}|\\d+)\\s*,\\s*(${HEX_TOK}|\\d+)\\s*\\)`, "i");
            const reWriteAddrFirst = new RegExp(`\\b(?:reg_write|CSR_WRITE|csr_write)\\s*\\(\\s*(${HEX_TOK}|\\d+)\\s*,\\s*(${HEX_TOK}|\\d+)\\s*\\)`, "i");
            const reReadFn = new RegExp(`\\b(readq|readl|readw|readb|ioread64|ioread32|ioread16|ioread8|reg_read|CSR_READ|csr_read)\\s*\\(\\s*(${HEX_TOK}|\\d+)\\s*\\)(?:\\s*(?:->|=|:|returns?)\\s*(${HEX_TOK}|\\d+))?`, "i");
            const reDevmem = new RegExp(`\\bdevmem\\s+(${HEX_TOK})(?:\\s+(\\d+))?(?:\\s+(${HEX_TOK}|\\d+))?`, "i");
            const reMwl = new RegExp(`\\bmw(?:\\.([bwlq]))?\\s+(${HEX_TOK})\\s+(${HEX_TOK}|\\d+)`, "i");
            const reMdl = new RegExp(`\\bmd(?:\\.([bwlq]))?\\s+(${HEX_TOK})(?:\\s+(?:->|=)?\\s*(${HEX_TOK}|\\d+))?`, "i");
            const reMwr = new RegExp(`\\bmwr\\s+(${HEX_TOK})\\s+(${HEX_TOK}|\\d+)`, "i");
            const reMrd = new RegExp(`\\bmrd\\s+(${HEX_TOK})(?:\\s*(?:->|=|:)?\\s*(${HEX_TOK}|\\d+))?`, "i");
            const reKvAddr = new RegExp(`\\b(?:addr|address|offset|off)\\s*[:=]\\s*(${HEX_TOK}|\\d+)`, "i");
            const reKvData = new RegExp(`\\b(?:data|val|value|wdata|rdata)\\s*[:=]\\s*(${HEX_TOK}|\\d+)`, "i");
            const reSimpleOp = new RegExp(`^\\s*([WRwr])(?:RITE|EAD)?\\s*[,:\\s]+\\s*(${HEX_TOK})(?:\\s*(?:->|[,:=\\s])+\\s*(${HEX_TOK}|\\d+))?\\s*$`, "i");
            const reSimplePair = new RegExp(`^\\s*(${HEX_TOK})\\s*[:=,]\\s*(${HEX_TOK}|\\d+)\\s*$`);
            const reReadKw = /(?:^|[^A-Za-z0-9])(?:read|rd)(?:[^A-Za-z0-9]|$)|_(?:read|rd)\b/i;
            const reWriteKw = /(?:^|[^A-Za-z0-9])(?:write|wr)(?:[^A-Za-z0-9]|$)|_(?:write|wr)\b/i;
            const reHexAll = new RegExp(HEX_TOK, "g");
            const fnBitsMap = {
                writeb: 8, iowrite8: 8, readb: 8, ioread8: 8,
                writew: 16, iowrite16: 16, readw: 16, ioread16: 16,
                writel: 32, iowrite32: 32, readl: 32, ioread32: 32,
                writeq: 64, iowrite64: 64, readq: 64, ioread64: 64,
            };

            for (let i = 0; i < rawLines.length; i++) {
                const rawLine = rawLines[i];
                const trimmed = rawLine.trim();
                if (!trimmed) continue;
                if (trimmed.startsWith("//")) continue;
                if (trimmed.startsWith("#") && !/^#trigger\b/i.test(trimmed)) continue;

                let ts = null;
                let body = trimmed;
                const mt1 = body.match(reTsBracket);
                if (mt1) { ts = mt1[1].trim(); body = mt1[2].trim(); }
                else {
                    const mt2 = body.match(reTsUnit);
                    if (mt2) { ts = mt2[1].trim(); body = mt2[2].trim(); }
                }
                if (/^#trigger\b/i.test(body)) {
                    const idxSlash = body.indexOf("//");
                    if (idxSlash >= 0) body = body.slice(0, idxSlash).trim();
                } else {
                    body = stripInlineComment(body);
                }
                if (!body) continue;

                let parsed = null;
                if (customRegex) {
                    const cm = body.match(customRegex);
                    if (cm && cm.groups) {
                        const opRaw = (cm.groups.op || "W").toUpperCase();
                        parsed = {
                            op: opRaw.startsWith("R") ? "R" : opRaw.startsWith("T") ? "TRIG" : "W",
                            rawAddr: toBigInt(cm.groups.addr),
                            val: toBigInt(cm.groups.data ?? cm.groups.val),
                            target: cm.groups.target || null,
                            busBits: cm.groups.width ? Number(cm.groups.width) : 32,
                            explicitBusBits: Boolean(cm.groups.width),
                        };
                    }
                }
                if (!parsed) {
                    const tm = body.match(reTrig);
                    if (tm) parsed = { op: "TRIG", target: tm[1], rawAddr: null, val: null, busBits: 32, explicitBusBits: false };
                }
                if (!parsed) {
                    let m = body.match(reWriteValFirst);
                    if (m) {
                        const bits = fnBitsMap[m[1].toLowerCase()] || 32;
                        parsed = { op: "W", val: toBigInt(m[2]), rawAddr: toBigInt(m[3]), busBits: bits, explicitBusBits: true };
                    } else if ((m = body.match(reWriteAddrFirst))) {
                        parsed = { op: "W", rawAddr: toBigInt(m[1]), val: toBigInt(m[2]), busBits: 32, explicitBusBits: false };
                    } else if ((m = body.match(reReadFn))) {
                        const bits = fnBitsMap[m[1].toLowerCase()] || null;
                        parsed = { op: "R", rawAddr: toBigInt(m[2]), val: m[3] ? toBigInt(m[3]) : null, busBits: bits || 32, explicitBusBits: Boolean(bits) };
                    }
                }
                if (!parsed) {
                    let m = body.match(reDevmem);
                    if (m) {
                        const hasW = Boolean(m[2]);
                        const w = hasW ? Number(m[2]) : 32;
                        parsed = m[3]
                            ? { op: "W", rawAddr: toBigInt(m[1]), val: toBigInt(m[3]), busBits: w, explicitBusBits: hasW }
                            : { op: "R", rawAddr: toBigInt(m[1]), val: null, busBits: w, explicitBusBits: hasW };
                    } else if ((m = body.match(reMwl))) {
                        const bitsMap = { b: 8, w: 16, l: 32, q: 64 };
                        parsed = { op: "W", rawAddr: toBigInt(m[2]), val: toBigInt(m[3]), busBits: bitsMap[(m[1] || "l").toLowerCase()] || 32, explicitBusBits: Boolean(m[1]) };
                    } else if ((m = body.match(reMdl))) {
                        const bitsMap = { b: 8, w: 16, l: 32, q: 64 };
                        parsed = { op: "R", rawAddr: toBigInt(m[2]), val: m[3] ? toBigInt(m[3]) : null, busBits: bitsMap[(m[1] || "l").toLowerCase()] || 32, explicitBusBits: Boolean(m[1]) };
                    } else if ((m = body.match(reMwr))) {
                        parsed = { op: "W", rawAddr: toBigInt(m[1]), val: toBigInt(m[2]), busBits: 32, explicitBusBits: false };
                    } else if ((m = body.match(reMrd))) {
                        parsed = { op: "R", rawAddr: toBigInt(m[1]), val: m[2] ? toBigInt(m[2]) : null, busBits: 32, explicitBusBits: false };
                    }
                }
                if (!parsed) {
                    let m = body.match(reSimpleOp);
                    if (m) {
                        const op = m[1].toUpperCase() === "R" ? "R" : "W";
                        parsed = { op, rawAddr: toBigInt(m[2]), val: m[3] ? toBigInt(m[3]) : null, busBits: 32, explicitBusBits: false };
                    } else if ((m = body.match(reSimplePair))) {
                        parsed = { op: "W", rawAddr: toBigInt(m[1]), val: toBigInt(m[2]), busBits: 32, explicitBusBits: false };
                    }
                }
                if (!parsed) {
                    const isRead = reReadKw.test(body);
                    const isWrite = reWriteKw.test(body);
                    if (isRead || isWrite) {
                        const ka = body.match(reKvAddr);
                        const kd = body.match(reKvData);
                        if (ka) {
                            parsed = { op: isRead && !isWrite ? "R" : "W", rawAddr: toBigInt(ka[1]), val: kd ? toBigInt(kd[1]) : null, busBits: 32, explicitBusBits: false };
                        } else {
                            const hexes = body.match(reHexAll) || [];
                            if (hexes.length >= 2) {
                                parsed = { op: isRead && !isWrite ? "R" : "W", rawAddr: toBigInt(hexes[0]), val: toBigInt(hexes[1]), busBits: 32, explicitBusBits: false };
                            } else if (hexes.length === 1 && isRead) {
                                parsed = { op: "R", rawAddr: toBigInt(hexes[0]), val: null, busBits: 32, explicitBusBits: false };
                            }
                        }
                    }
                }
                if (!parsed) continue;
                entries.push({
                    line: i + 1,
                    ts,
                    raw: rawLine,
                    op: parsed.op,
                    target: parsed.target || null,
                    rawAddr: parsed.rawAddr,
                    effAddr: parsed.rawAddr !== null ? parsed.rawAddr - baseOffset : null,
                    outOfBase: parsed.rawAddr !== null ? parsed.rawAddr < baseOffset : false,
                    val: parsed.val,
                    busBits: parsed.busBits || 32,
                    explicitBusBits: Boolean(parsed.explicitBusBits),
                });
            }
            return entries;
        },
    };

    // 2. AddrResolver
    class AddrResolver {
        constructor(ral, rootIds) {
            this.ral = ral;
            this.rootIds = Array.isArray(rootIds) ? rootIds : [0];
            this.childrenCache = new Map();
        }
        _dimsInfo(node) {
            const dims = node.dims || [];
            const size = BigInt(node.size ?? 0);
            if (!dims.length) return { dims: [], totalCount: 1n, stride: 0n, totalSpan: size, size };
            const totalCount = dims.reduce((acc, d) => acc * BigInt(d), 1n);
            const stride = BigInt(node.stride ?? size);
            const totalSpan = stride > 0n ? (totalCount - 1n) * stride + size : size;
            return { dims, totalCount, stride, totalSpan, size };
        }
        _sortedChildren(parentId) {
            if (this.childrenCache.has(parentId)) return this.childrenCache.get(parentId);
            const parent = this.ral.get_node(parentId);
            const kids = (parent && parent.children ? parent.children : []).map(cid => {
                const n = this.ral.get_node(cid);
                const offset = BigInt(n.offset ?? 0);
                const info = this._dimsInfo(n);
                return { id: cid, node: n, offset, end: offset + info.totalSpan, info };
            });
            kids.sort((a, b) => (a.offset < b.offset ? -1 : a.offset > b.offset ? 1 : 0));
            this.childrenCache.set(parentId, kids);
            return kids;
        }
        _bsearch(kids, relAddr) {
            let lo = 0, hi = kids.length - 1, cand = -1;
            while (lo <= hi) {
                const mid = (lo + hi) >> 1;
                if (kids[mid].offset <= relAddr) { cand = mid; lo = mid + 1; }
                else hi = mid - 1;
            }
            return (cand >= 0 && relAddr < kids[cand].end) ? kids[cand] : null;
        }
        _idxSuffix(flatIdx, dims) {
            if (!dims.length) return "";
            let idx = flatIdx, suffix = "";
            for (let d = dims.length - 1; d >= 0; d--) {
                const dim = BigInt(dims[d]);
                suffix = "[" + (idx % dim).toString() + "]" + suffix;
                idx = idx / dim;
            }
            return suffix;
        }
        resolve(addr) {
            const relAddr = toBigInt(addr);
            if (relAddr === null || relAddr < 0n) return { kind: "unmapped" };
            for (const rid of this.rootIds) {
                const rnode = this.ral.get_node(rid);
                if (!rnode) continue;
                const roff = BigInt(rnode.offset ?? 0);
                const rinfo = this._dimsInfo(rnode);
                if (relAddr < roff || relAddr >= roff + rinfo.totalSpan) continue;
                let curId = rid, curNode = rnode, curPath = rnode.name, rem = relAddr - roff, absBase = roff;
                while (true) {
                    const info = this._dimsInfo(curNode);
                    if (info.dims.length) {
                        if (info.stride <= 0n) return { kind: "gap", path: curPath };
                        const flatIdx = rem / info.stride;
                        const inner = rem % info.stride;
                        if (flatIdx >= info.totalCount || inner >= info.size) return { kind: "gap", path: curPath };
                        curPath += this._idxSuffix(flatIdx, info.dims);
                        absBase += flatIdx * info.stride;
                        rem = inner;
                    }
                    if (curNode.kind === "Register" || (Array.isArray(curNode.fields) && curNode.fields.length > 0)) {
                        return { kind: "reg", id: curId, path: curPath, regBaseAddr: absBase, byteOff: Number(rem), node: curNode };
                    }
                    if (curNode.kind === "Memory") {
                        return { kind: "mem", id: curId, path: curPath, memBaseAddr: absBase, wordOff: rem, node: curNode };
                    }
                    const kids = this._sortedChildren(curId);
                    if (!kids.length) return { kind: "gap", path: curPath };
                    const hit = this._bsearch(kids, rem);
                    if (!hit) return { kind: "gap", path: curPath };
                    curId = hit.id; curNode = hit.node; curPath = curPath + "." + curNode.name;
                    absBase += hit.offset; rem = rem - hit.offset;
                }
            }
            return { kind: "unmapped" };
        }
    }

    function _resetBigInt(node) {
        let rst = 0n;
        for (const f of node.fields || []) {
            if (f.reset !== undefined && f.reset !== null && f.hasReset !== false) {
                const { lo, localMask } = fieldBounds(f);
                rst |= (BigInt(f.reset) & localMask) << BigInt(lo);
            }
        }
        return rst;
    }

    function _cloneRegState(st) {
        const blame = new Map();
        for (const [k, v] of st.fieldBlame.entries()) {
            blame.set(k, { lastLine: v.lastLine, lastIdx: v.lastIdx, count: v.count, history: v.history.slice() });
        }
        return {
            path: st.path, id: st.id, regBaseAddr: st.regBaseAddr, node: st.node, width: st.width,
            resetVal: st.resetVal, activeVal: st.activeVal, pendingVal: st.pendingVal, pendingDirty: st.pendingDirty,
            rw1LockedMask: st.rw1LockedMask, pulseCounts: { ...st.pulseCounts },
            writeCount: st.writeCount, readCount: st.readCount, events: st.events.slice(), fieldBlame: blame,
        };
    }

    function _cloneStateMap(m) {
        const out = new Map();
        for (const [k, v] of m.entries()) out.set(k, _cloneRegState(v));
        return out;
    }

    function _cloneMemMap(m) {
        const out = new Map();
        for (const [k, v] of m.entries()) out.set(k, { path: v.path, base: v.base, writes: v.writes, reads: v.reads, words: new Map(v.words) });
        return out;
    }

    // 3. ReplayEngine (with diffRange [A, B] Accumulate & Isolate)
    class ReplayEngine {
        constructor(resolver, entries, opts = {}) {
            this.resolver = resolver;
            this.entries = entries || [];
            this.mode = opts.mode || "hw";
            this.autoCommitSignals = Boolean(opts.autoCommitSignals);
            this.defaultBusBits = opts.busBits || 32;
            this.idxOffset = opts.idxOffset || 0;
            this.diagnostics = [];
            this.lineMeta = new Array(this.entries.length);
            this.checkpoints = [];
            this.memories = new Map();
            this._isolateCache = new Map();
            this._runAll();
        }

        getIsolated(fromIdx) {
            const start = Math.max(0, fromIdx ?? 0);
            if (start === 0 && this.idxOffset === 0) return this;
            if (this._isolateCache.has(start)) return this._isolateCache.get(start);
            const sub = new ReplayEngine(this.resolver, this.entries.slice(start), {
                mode: this.mode,
                autoCommitSignals: this.autoCommitSignals,
                busBits: this.defaultBusBits,
                idxOffset: this.idxOffset + start,
            });
            this._isolateCache.set(start, sub);
            return sub;
        }

        _initRegState(hit) {
            const node = hit.node;
            const width = Number(node.regwidth ?? (BigInt(node.size ?? 4) * 8n));
            const resetVal = _resetBigInt(node);
            return {
                path: hit.path, id: hit.id, regBaseAddr: hit.regBaseAddr, node, width,
                resetVal, activeVal: resetVal, pendingVal: resetVal, pendingDirty: false,
                rw1LockedMask: 0n, pulseCounts: {}, writeCount: 0, readCount: 0,
                events: [], fieldBlame: new Map(),
            };
        }

        _getRegState(map, hit) {
            let st = map.get(hit.path);
            if (!st) { st = this._initRegState(hit); map.set(hit.path, st); }
            return st;
        }

        _commitShadow(st, entry, idx) {
            if (!st.pendingDirty) return false;
            const beforeVal = st.activeVal;
            const afterVal = st.pendingVal;
            const changedMask = beforeVal ^ afterVal;
            st.activeVal = afterVal;
            st.pendingDirty = false;
            const fieldDeltas = [];
            for (const f of st.node.fields || []) {
                const { lo, mask } = fieldBounds(f);
                if ((changedMask & mask) === 0n) continue;
                const b = (beforeVal & mask) >> BigInt(lo);
                const a = (afterVal & mask) >> BigInt(lo);
                fieldDeltas.push({ name: f.name, kind: "commit", before: b, after: a, enumName: f.enum?.[a.toString()] || null });
                const prev = st.fieldBlame.get(f.name) || { lastLine: entry.line, lastIdx: idx, count: 0, history: [] };
                prev.lastLine = entry.line; prev.lastIdx = idx; prev.count++; prev.history.push(entry.line);
                st.fieldBlame.set(f.name, prev);
            }
            st.events.push({
                idx, line: entry.line, ts: entry.ts, op: "COMMIT", rawBusVal: 0n,
                beforeVal, afterVal, changedMask, fieldDeltas, tags: ["commit"],
            });
            return true;
        }

        _bindOwnerIndices(trigPath, ownerPath) {
            if (!trigPath.includes("[]")) return trigPath;
            const tSegs = trigPath.split(".");
            const oSegs = ownerPath.split(".");
            return tSegs.map((seg, i) => {
                if (!seg.endsWith("[]")) return seg;
                const base = seg.slice(0, -2);
                const oSeg = oSegs[i] || "";
                return oSeg.startsWith(base + "[") ? oSeg : seg;
            }).join(".");
        }

        _matchTrigger(trig, ownerPath, hitPath, fieldName, target) {
            if (typeof trig !== "string") return false;
            const clean = trig.split("->", 1)[0];
            const rootDot = ownerPath ? ownerPath.indexOf(".") : -1;
            const rootName = rootDot >= 0 ? ownerPath.slice(0, rootDot) : "";
            const fullRaw = (rootName && clean !== rootName && !clean.startsWith(rootName + "."))
                ? `${rootName}.${clean}`
                : clean;
            const boundFull = this._bindOwnerIndices(fullRaw, ownerPath || "");
            if (target) {
                const norm = s => s.replace(/\[\d+\]/g, "[]");
                const nt = norm(target);
                const nc = norm(clean);
                const nf = norm(boundFull);
                return boundFull === target || clean === target || nc === nt || nf === nt ||
                    boundFull.endsWith("." + target) || nf.endsWith("." + nt);
            }
            if (!hitPath) return false;
            if (fieldName && `${hitPath}.${fieldName}` === boundFull) return true;
            return hitPath === boundFull;
        }

        _stepOne(map, memMap, entry, localIdx, collectDiags) {
            const idx = localIdx + this.idxOffset;
            const meta = { idx, line: entry.line, op: entry.op, hit: null, diags: [], event: null };
            const addDiag = (code, msg, extra = {}) => {
                const d = { code, line: entry.line, idx, msg, ...extra };
                meta.diags.push(d);
                if (collectDiags) this.diagnostics.push(d);
            };

            if (entry.op === "TRIG") {
                for (const st of map.values()) {
                    const bw = st.node.bw;
                    if (st.pendingDirty && typeof bw === "string" && this._matchTrigger(bw, st.path, null, null, entry.target)) {
                        this._commitShadow(st, entry, idx);
                    }
                }
                return meta;
            }
            if (entry.outOfBase || entry.effAddr === null) {
                addDiag("UNMAPPED_ADDR", `Address ${fmtHex(entry.rawAddr ?? 0n)} is below Base Offset`);
                return meta;
            }
            const hit = this.resolver.resolve(entry.effAddr);
            meta.hit = hit;
            if (hit.kind === "unmapped" || hit.kind === "gap") {
                addDiag("UNMAPPED_ADDR", `Unmapped address ${fmtHex(entry.effAddr)}`);
                return meta;
            }
            if (hit.kind === "mem") {
                const memEntry = memMap.get(hit.path) || { path: hit.path, base: hit.memBaseAddr, writes: 0, reads: 0, words: new Map() };
                if (entry.op === "W" && entry.val !== null) { memEntry.writes++; memEntry.words.set(hit.wordOff.toString(16), entry.val); }
                else if (entry.op === "R") memEntry.reads++;
                memMap.set(hit.path, memEntry);
                return meta;
            }

            const st = this._getRegState(map, hit);
            const node = hit.node;
            const accessBits = node.aw != null
                ? Number(node.aw)
                : (entry.explicitBusBits ? Number(entry.busBits) : st.width);
            const accessBytes = Math.max(1, accessBits >> 3);
            if (hit.byteOff % accessBytes !== 0) {
                addDiag("UNALIGNED_ACCESS", `${hit.path} offset +0x${hit.byteOff.toString(16)} is not ${accessBytes}-byte aligned`, { regPath: hit.path });
            }

            const loBit = hit.byteOff * 8;
            const hiBit = Math.min(st.width - 1, loBit + accessBits - 1);
            const sliceMask = hiBit >= loBit ? (((1n << BigInt(hiBit - loBit + 1)) - 1n) << BigInt(loBit)) : 0n;
            const isTopWord = hiBit >= st.width - 1;
            const rawBusVal = entry.val ?? 0n;
            const shiftedBusVal = (rawBusVal << BigInt(loBit)) & sliceMask;

            const beforeVal = st.activeVal;
            const tags = [];
            const fieldDeltas = [];
            let definedMask = 0n;
            let committedOnThisWrite = false;

            if (entry.op === "W") {
                st.writeCount++;
                const isBuffered = Boolean(node.bw) && this.mode === "hw";
                const targetBase = isBuffered ? (st.pendingDirty ? st.pendingVal : st.activeVal) : st.activeVal;
                let nextVal = targetBase;

                if (this.mode === "raw") {
                    nextVal = (st.activeVal & ~sliceMask) | shiftedBusVal;
                    for (const f of node.fields || []) {
                        const { lo, mask } = fieldBounds(f);
                        if ((mask & sliceMask) === 0n) continue;
                        const b = (beforeVal & mask) >> BigInt(lo);
                        const a = (nextVal & mask) >> BigInt(lo);
                        if (a !== b) fieldDeltas.push({ name: f.name, kind: "write", before: b, after: a, enumName: f.enum?.[a.toString()] || null });
                    }
                    st.activeVal = nextVal;
                } else {
                    for (const f of node.fields || []) {
                        const { lo, width: fWidth, mask: fMask } = fieldBounds(f);
                        definedMask |= fMask;
                        const effMask = fMask & sliceMask;
                        if (effMask === 0n) continue;

                        const sw = f.sw || "rw";
                        const wBits = (shiftedBusVal & effMask) >> BigInt(lo);
                        const curBits = (targetBase & fMask) >> BigInt(lo);
                        const curSliceBits = (targetBase & effMask) >> BigInt(lo);

                        if (sw === "r" || sw === "na") {
                            if (wBits !== curSliceBits) addDiag("WRITE_TO_RO", `${hit.path}.${f.name} is ${sw.toUpperCase()}`, { regPath: hit.path, field: f.name });
                            continue;
                        }
                        if (sw === "rw1" || sw === "w1") {
                            if ((st.rw1LockedMask & fMask) !== 0n && wBits !== curSliceBits) {
                                addDiag("RW1_ALREADY_LOCKED", `${hit.path}.${f.name} is already locked (RW1)`, { regPath: hit.path, field: f.name });
                                continue;
                            }
                            st.rw1LockedMask |= fMask;
                        }
                        if (f.sp) {
                            if (wBits !== 0n) {
                                st.pulseCounts[f.name] = (st.pulseCounts[f.name] || 0) + 1;
                                fieldDeltas.push({ name: f.name, kind: "pulse", before: curBits, after: 0n, bus: wBits, enumName: f.enum?.[wBits.toString()] || null });
                            }
                            nextVal &= ~effMask;
                            continue;
                        }

                        const effLocalMask = effMask >> BigInt(lo);
                        const preservedBits = curBits & ~effLocalMask;
                        let sliceNew = curSliceBits;
                        const ow = f.ow || null;
                        if (ow === "woclr") sliceNew = curSliceBits & ~wBits;
                        else if (ow === "wzc") sliceNew = curSliceBits & wBits;
                        else if (ow === "woset") sliceNew = curSliceBits | wBits;
                        else if (ow === "wzs") sliceNew = curSliceBits | (~wBits & effLocalMask);
                        else if (ow === "wot") sliceNew = curSliceBits ^ wBits;
                        else if (ow === "wzt") sliceNew = curSliceBits ^ (~wBits & effLocalMask);
                        else if (ow === "wclr") sliceNew = 0n;
                        else if (ow === "wset") sliceNew = effLocalMask;
                        else sliceNew = wBits;
                        const newBits = preservedBits | (sliceNew & effLocalMask);

                        if (newBits !== curBits) {
                            if (isBuffered && st.pendingDirty && curBits !== ((beforeVal & fMask) >> BigInt(lo))) {
                                tags.push("pending_clobber");
                                addDiag("SHADOW_UNCOMMITTED", `${hit.path}.${f.name} pending shadow value overwritten before commit`, { regPath: hit.path, field: f.name });
                            } else if (!isBuffered && st.fieldBlame.has(f.name)) {
                                tags.push("overwrite");
                            }
                            fieldDeltas.push({ name: f.name, kind: "write", before: curBits, after: newBits, enumName: f.enum?.[newBits.toString()] || null });
                            nextVal = (nextVal & ~fMask) | (newBits << BigInt(lo));
                        }
                    }

                    const rsvdMask = sliceMask & ~definedMask;
                    if ((shiftedBusVal & rsvdMask) !== 0n) {
                        addDiag("WRITE_RESERVED_NONZERO", `${hit.path} reserved bits written non-zero (${fmtHex(shiftedBusVal & rsvdMask, st.width)})`, { regPath: hit.path });
                    }

                    if (isBuffered) {
                        st.pendingVal = nextVal;
                        st.pendingDirty = true;
                        const autoSig = this.autoCommitSignals && node.bwSig === true;
                        if ((node.bw === true && isTopWord) || autoSig) {
                            st.activeVal = st.pendingVal;
                            st.pendingDirty = false;
                            committedOnThisWrite = true;
                        } else {
                            tags.push("pending");
                        }
                    } else {
                        st.activeVal = nextVal;
                    }
                }

                const writtenFields = (node.fields || []).filter(f => {
                    const { mask } = fieldBounds(f);
                    const sw = f.sw || "rw";
                    return (mask & sliceMask) !== 0n && sw !== "r" && sw !== "na";
                });
                for (const other of map.values()) {
                    if (!other.pendingDirty || typeof other.node.bw !== "string") continue;
                    const matchReg = this._matchTrigger(other.node.bw, other.path, hit.path, null, null);
                    const matchFld = writtenFields.some(f => this._matchTrigger(other.node.bw, other.path, hit.path, f.name, null));
                    if (matchReg || matchFld) this._commitShadow(other, entry, idx);
                }
            } else if (entry.op === "R") {
                st.readCount++;
                if (this.mode === "hw" && st.pendingDirty) {
                    addDiag("SHADOW_UNCOMMITTED", `${hit.path} read while buffered write is pending`, { regPath: hit.path });
                }
                const hasRdata = entry.val !== null;
                let afterRead = st.activeVal;
                for (const f of node.fields || []) {
                    const { lo, width: fWidth, mask: fMask } = fieldBounds(f);
                    const effMask = fMask & sliceMask;
                    if (effMask === 0n) continue;
                    const effLocalMask = effMask >> BigInt(lo);
                    const sw = f.sw || "rw";
                    if (sw === "w" || sw === "w1") {
                        addDiag("READ_FROM_WO", `${hit.path}.${f.name} is write-only`, { regPath: hit.path, field: f.name });
                    }
                    const expSlice = (st.activeVal & effMask) >> BigInt(lo);
                    if (hasRdata && this.mode === "hw") {
                        const gotSlice = (shiftedBusVal & effMask) >> BigInt(lo);
                        if (f.hwm || node.ext) {
                            if (gotSlice !== expSlice) {
                                const beforeFull = (afterRead & fMask) >> BigInt(lo);
                                afterRead = (afterRead & ~effMask) | ((gotSlice & effLocalMask) << BigInt(lo));
                                const afterFull = (afterRead & fMask) >> BigInt(lo);
                                fieldDeltas.push({ name: f.name, kind: "hw_obs", before: beforeFull, after: afterFull, enumName: f.enum?.[afterFull.toString()] || null });
                            }
                        } else if (sw !== "w" && sw !== "w1" && sw !== "na" && gotSlice !== expSlice) {
                            tags.push("mismatch");
                            addDiag("READ_MISMATCH", `${hit.path}.${f.name} read ${fmtHex(gotSlice, fWidth)} != expected ${fmtHex(expSlice, fWidth)}`, {
                                regPath: hit.path, field: f.name, expVal: fmtHex(expSlice, fWidth), gotVal: fmtHex(gotSlice, fWidth),
                            });
                        }
                    }
                    if (this.mode === "hw" && (f.or === "rclr" || f.or === "rset")) {
                        const beforeFull = (afterRead & fMask) >> BigInt(lo);
                        afterRead = f.or === "rclr" ? (afterRead & ~effMask) : (afterRead | effMask);
                        const afterFull = (afterRead & fMask) >> BigInt(lo);
                        fieldDeltas.push({ name: f.name, kind: "rclr", before: beforeFull, after: afterFull, enumName: f.enum?.[afterFull.toString()] || null });
                    }
                }
                st.activeVal = afterRead;
            }

            const afterVal = st.activeVal;
            const changedMask = beforeVal ^ afterVal;
            if (entry.op === "W" && changedMask === 0n && fieldDeltas.length === 0 && !committedOnThisWrite) tags.push("noop");

            const evt = {
                idx, line: entry.line, ts: entry.ts, op: entry.op, rawBusVal,
                beforeVal, afterVal, changedMask, fieldDeltas, tags: Array.from(new Set(tags)),
            };
            st.events.push(evt);
            for (const fd of fieldDeltas) {
                const prev = st.fieldBlame.get(fd.name) || { lastLine: entry.line, lastIdx: idx, count: 0, history: [] };
                prev.lastLine = entry.line; prev.lastIdx = idx; prev.count++; prev.history.push(entry.line);
                st.fieldBlame.set(fd.name, prev);
            }
            meta.event = evt;
            return meta;
        }

        _runAll() {
            const state = new Map();
            const memState = new Map();
            this.checkpoints = [{ idx: -1, state: _cloneStateMap(state), mems: _cloneMemMap(memState) }];
            for (let i = 0; i < this.entries.length; i++) {
                this.lineMeta[i] = this._stepOne(state, memState, this.entries[i], i, true);
                if ((i + 1) % 256 === 0) {
                    this.checkpoints.push({ idx: i, state: _cloneStateMap(state), mems: _cloneMemMap(memState) });
                }
            }
            this.finalState = state;
            this.memories = memState;
            for (const st of state.values()) {
                if (st.pendingDirty) {
                    this.diagnostics.push({ code: "SHADOW_UNCOMMITTED", line: st.events.at(-1)?.line || 0, idx: st.events.at(-1)?.idx ?? 0, regPath: st.path, msg: `${st.path} has uncommitted shadow write at end of trace` });
                }
                const allPulse = Boolean(st.node.fields?.length) && st.node.fields.every(f => f.sp);
                if (st.writeCount >= 3 && !st.node.ext && !allPulse) {
                    const lastW = [...st.events].reverse().find(e => e.op === "W") || st.events.at(-1);
                    this.diagnostics.push({ code: "MULTI_WRITE_HOTSPOT", line: lastW?.line || 0, idx: lastW?.idx ?? 0, regPath: st.path, msg: `${st.path} was written ${st.writeCount} times` });
                }
            }
        }

        _replayTo(targetIdx) {
            if (targetIdx < 0 || !this.entries.length) return { state: new Map(), mems: new Map() };
            const clamped = Math.min(targetIdx, this.entries.length - 1);
            let cp = this.checkpoints[0];
            for (const c of this.checkpoints) {
                if (c.idx <= clamped) cp = c;
                else break;
            }
            const state = _cloneStateMap(cp.state);
            const mems = _cloneMemMap(cp.mems);
            for (let i = cp.idx + 1; i <= clamped; i++) {
                this._stepOne(state, mems, this.entries[i], i, false);
            }
            return { state, mems };
        }

        stateAt(targetIdx) { return this._replayTo(targetIdx).state; }

        diffRange(fromIdx, toIdx, opts = {}) {
            const isolate = Boolean(opts.isolate);
            if (!this.entries.length || toIdx < 0) {
                return { regs: new Map(), diagnostics: [], summary: new Map() };
            }
            const start = Math.max(0, fromIdx ?? 0);
            const end = Math.min(this.entries.length - 1, toIdx);
            if (start > end) return { regs: new Map(), diagnostics: [], summary: new Map() };

            let baseState, endState, rangeDiags;
            if (isolate) {
                const iso = this.getIsolated(start);
                baseState = new Map();
                endState = iso.stateAt(end - start);
                rangeDiags = iso.diagnostics.filter(d => d.idx >= start && d.idx <= end);
            } else {
                baseState = start > 0 ? this.stateAt(start - 1) : new Map();
                endState = this.stateAt(end);
                rangeDiags = this.diagnostics.filter(d => d.idx >= start && d.idx <= end);
            }

            const diagByReg = new Set(rangeDiags.filter(d => d.regPath).map(d => d.regPath));
            const regs = new Map();
            const summary = new Map();

            for (const [path, st] of endState.entries()) {
                const bSt = baseState.get(path);
                const baseVal = bSt ? bSt.activeVal : st.resetVal;
                const endVal = st.activeVal;
                const netChangedMask = baseVal ^ endVal;
                const winEvents = isolate ? st.events : st.events.filter(ev => ev.idx >= start && ev.idx <= end);
                const writes = winEvents.filter(e => e.op === "W").length;
                const reads = winEvents.filter(e => e.op === "R").length;
                const pulses = winEvents.reduce((acc, e) => acc + e.fieldDeltas.filter(fd => fd.kind === "pulse").length, 0);
                const fieldBlame = new Map();
                for (const ev of winEvents) {
                    for (const fd of ev.fieldDeltas) {
                        const prev = fieldBlame.get(fd.name) || { lastLine: ev.line, lastIdx: ev.idx, count: 0, history: [] };
                        prev.lastLine = ev.line; prev.lastIdx = ev.idx; prev.count++; prev.history.push(ev.line);
                        fieldBlame.set(fd.name, prev);
                    }
                }
                const lastEvt = winEvents.at(-1);
                const prevHex = fmtHex(lastEvt ? lastEvt.beforeVal : baseVal, st.width);
                const changed = netChangedMask !== 0n;
                const hasError = diagByReg.has(path);

                const view = {
                    path, id: st.id, regBaseAddr: st.regBaseAddr, width: st.width, node: st.node,
                    resetVal: st.resetVal, resetHex: fmtHex(st.resetVal, st.width),
                    baseVal, baseHex: fmtHex(baseVal, st.width),
                    activeVal: endVal, activeHex: fmtHex(endVal, st.width),
                    pendingVal: st.pendingVal, pendingHex: fmtHex(st.pendingVal, st.width),
                    pendingDirty: st.pendingDirty, prevHex, netChangedMask,
                    writes, reads, pulses, changed, hasError,
                    events: winEvents, fieldBlame,
                    activeEventIdx: lastEvt ? lastEvt.idx : -1,
                };
                regs.set(path, view);
                if (writes > 0 || reads > 0 || pulses > 0 || changed || hasError || st.pendingDirty) {
                    summary.set(path, {
                        writes, reads, pulses, changed, hasError, pending: st.pendingDirty,
                        baseHex: view.baseHex, endHex: view.activeHex,
                    });
                }
            }
            return { regs, diagnostics: rangeDiags, summary };
        }
    }

    function exportReplayScript(replay, fromIdx, toIdx, format = "writel", opts = {}) {
        if (!replay || !replay.entries.length || toIdx < 0) return "";
        const start = Math.max(0, fromIdx ?? 0);
        const end = Math.min(replay.entries.length - 1, toIdx);
        if (start > end) return "";
        let metas = replay.lineMeta;
        let metaOff = 0;
        if (opts.isolate) {
            const iso = replay.getIsolated(start);
            metas = iso.lineMeta;
            metaOff = start;
        }
        const lines = [];
        for (let i = start; i <= end; i++) {
            const ent = replay.entries[i];
            const meta = metas[i - metaOff];
            if (ent.op === "TRIG") {
                lines.push(`# trigger ${ent.target}`);
                continue;
            }
            if (ent.op !== "W" || ent.rawAddr === null || ent.val === null) continue;
            if (meta?.event?.tags?.includes("noop")) continue;
            const hitNode = meta?.hit?.node;
            const bits = hitNode?.aw != null
                ? Number(hitNode.aw)
                : (ent.explicitBusBits ? Number(ent.busBits) : Number(hitNode?.regwidth ?? ent.busBits ?? 32));
            const addr = fmtHex(ent.rawAddr, 32);
            const val = fmtHex(ent.val, bits);
            if (format === "devmem") {
                lines.push(`devmem ${addr} ${bits} ${val}`);
            } else if (format === "mwl") {
                const mwSuf = bits <= 8 ? "b" : bits <= 16 ? "w" : bits <= 32 ? "l" : "q";
                lines.push(`mw.${mwSuf} ${addr} ${val}`);
            } else {
                const wrFn = bits <= 8 ? "writeb" : bits <= 16 ? "writew" : bits <= 32 ? "writel" : "writeq";
                lines.push(`${wrFn}(${val}, ${addr});`);
            }
        }
        return lines.join("\n") + (lines.length ? "\n" : "");
    }

    // 4. TraceLinter
    const TraceLinter = { analyze(replay) { return replay.diagnostics.slice(); } };

    // 5. DumpDecoder
    const DumpDecoder = {
        decode(text, resolver, opts = {}) {
            const baseOffset = toBigInt(opts.baseOffset ?? 0n) ?? 0n;
            const lines = String(text || "").split(/\r?\n/);
            const words = [];
            const reHexTok = /^(?:0[xX])?[0-9a-fA-F_]+$/;
            for (const raw of lines) {
                const s = stripInlineComment(raw);
                if (!s) continue;
                const colon = s.indexOf(":");
                if (colon > 0) {
                    const addr = toHexBigInt(s.slice(0, colon).trim());
                    const rhs = s.slice(colon + 1).trim();
                    const rawToks = rhs.split(/[\s,]+/).filter(Boolean);
                    const vals = [];
                    for (const t of rawToks) {
                        if (!reHexTok.test(t)) break;
                        vals.push(t);
                    }
                    if (addr !== null && vals.length) {
                        let byteCursor = 0n;
                        const isMulti = vals.length > 1;
                        for (const v of vals) {
                            const bv = toHexBigInt(v);
                            if (bv === null) continue;
                            const cleanHex = v.replace(/^0[xX]/, "").replace(/_/g, "");
                            const tokBits = cleanHex.length > 8 ? 64 : 32;
                            const stride = BigInt(tokBits >> 3);
                            words.push({ addr: addr + byteCursor, val: bv, multi: isMulti, tokBits });
                            byteCursor += stride;
                        }
                        continue;
                    }
                }
                const toks = s.split(/[\s,]+/).filter(Boolean);
                if (toks.length >= 2) {
                    const addr = toHexBigInt(toks[0]);
                    const val = toHexBigInt(toks[1]);
                    if (addr !== null && val !== null) {
                        const cleanHex = toks[1].replace(/^0[xX]/, "").replace(/_/g, "");
                        words.push({ addr, val, multi: false, tokBits: cleanHex.length > 8 ? 64 : 32 });
                    }
                }
            }
            const grouped = new Map();
            for (const w of words) {
                const eff = w.addr - baseOffset;
                if (eff < 0n) continue;
                const hit = resolver.resolve(eff);
                if (hit.kind !== "reg") continue;
                let entry = grouped.get(hit.path);
                if (!entry) {
                    const width = Number(hit.node.regwidth ?? (BigInt(hit.node.size ?? 4) * 8n));
                    const resetVal = _resetBigInt(hit.node);
                    entry = { path: hit.path, regBaseAddr: hit.regBaseAddr, width, resetVal, val: resetVal, node: hit.node, hasAnyReset: (hit.node.fields || []).some(f => f.hasReset) };
                    grouped.set(hit.path, entry);
                }
                const lo = BigInt(hit.byteOff * 8);
                const remBits = entry.width - hit.byteOff * 8;
                const busBits = hit.node.aw != null
                    ? Number(hit.node.aw)
                    : (w.multi ? w.tokBits : entry.width);
                const wordBits = Math.min(remBits, busBits);
                const wordMask = wordBits > 0 ? ((1n << BigInt(wordBits)) - 1n) : 0n;
                entry.val = (entry.val & ~(wordMask << lo)) | ((w.val & wordMask) << lo);
            }
            const results = [];
            for (const e of grouped.values()) {
                const diff = e.hasAnyReset ? e.val !== e.resetVal : e.val !== 0n;
                if (!diff) continue;
                const fields = [];
                for (const f of e.node.fields || []) {
                    const { lo, hi, localMask } = fieldBounds(f);
                    const fv = (e.val >> BigInt(lo)) & localMask;
                    const fr = f.hasReset && f.reset !== undefined ? (BigInt(f.reset) & localMask) : null;
                    if ((fr !== null && fv !== fr) || (fr === null && fv !== 0n)) {
                        fields.push({ name: f.name, msb: hi, lsb: lo, val: fv, reset: fr, enumName: f.enum?.[fv.toString()] || null });
                    }
                }
                results.push({ ...e, fields });
            }
            return results;
        },
    };

    globalThis.__csrWorkbench = { TraceParser, AddrResolver, ReplayEngine, TraceLinter, DumpDecoder, exportReplayScript, fmtHex, toBigInt };

    if (typeof document === "undefined") return;

    // === Preferences (localStorage with file:// try/catch safety) ===
    const PREF_KEY = "csr_wb_v2_prefs";
    function loadPrefs() {
        try { return JSON.parse(localStorage.getItem(PREF_KEY) || "{}"); } catch (_) { return {}; }
    }
    function savePrefs(patch) {
        try {
            const cur = loadPrefs();
            localStorage.setItem(PREF_KEY, JSON.stringify({ ...cur, ...patch }));
        } catch (_) { /* ignore file:// storage restrictions */ }
    }

    const prefs = loadPrefs();
    const ROW_H = 26;
    const ui = {
        open: false,
        dockPos: prefs.dockPosition || "right",
        dockW: prefs.dockW || 420,
        dockH: prefs.dockH || 300,
        tab: "trace",
        mode: prefs.mode || "hw",
        autoCommit: Boolean(prefs.autoCommit),
        baseOffsetStr: prefs.baseOffset || "0x0",
        rawText: "",
        dumpText: "",
        inputCollapsed: false,
        filterReg: "",
        followCurrentReg: false,
        sbFilter: "all",
        filterKind: "all", // "all" | "writes" | "issues"
        cursor: -1,
        rangeStart: null,
        anchorIdx: null,
        _suppressNextClick: false,
        resolver: null,
        entries: [],
        replay: null,
        rangeData: null,
        dumpDecoded: [],
        filteredIndices: [],
        dom: {},
    };

    function mk(tag, cls, text) {
        const node = document.createElement(tag);
        if (cls) node.className = cls;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    function ensureResolver() {
        if (!ui.resolver && typeof RAL !== "undefined" && typeof RootNodeIds !== "undefined") {
            ui.resolver = new AddrResolver(RAL, RootNodeIds);
        }
        return ui.resolver;
    }

    // === Global Trace Session (window.csrTraceSession) ===
    const session = {
        active: false,
        source: "trace",
        followMode: "follow",
        windowA: null,
        windowB: -1,
        windowALine: 0,
        windowBLine: 0,
        atBaseline: false,
        isolate: false,
        compareMode: "baseline",
        getRegView(path) {
            if (!this.active) return null;
            if (this.source === "dump") {
                const hit = ui.dumpDecoded.find(d => d.path === path);
                if (!hit) return null;
                return {
                    path, width: hit.width,
                    resetHex: fmtHex(hit.resetVal, hit.width),
                    baseHex: fmtHex(hit.resetVal, hit.width),
                    activeHex: fmtHex(hit.val, hit.width),
                    pendingHex: fmtHex(hit.val, hit.width),
                    pendingDirty: false,
                    prevHex: fmtHex(hit.resetVal, hit.width),
                    events: [], allEvents: [], fieldBlame: new Map(), activeEventIdx: -1,
                };
            }
            const fromIdx = this.windowA !== null ? this.windowA : 0;
            const srcEngine = (this.isolate && this.windowA !== null && ui.replay)
                ? ui.replay.getIsolated(fromIdx)
                : ui.replay;
            const finalSt = srcEngine?.finalState?.get(path);
            const allEvents = finalSt ? finalSt.events.filter(ev => ev.idx >= fromIdx) : [];
            if (!this.atBaseline && ui.rangeData?.regs.has(path)) {
                return { ...ui.rangeData.regs.get(path), allEvents };
            }
            if (!finalSt) return null;
            const baseSt = (fromIdx > 0 && !this.isolate) ? ui.replay.stateAt(fromIdx - 1).get(path) : null;
            const baseVal = baseSt ? baseSt.activeVal : finalSt.resetVal;
            const baseHex = fmtHex(baseVal, finalSt.width);
            return {
                path, id: finalSt.id, regBaseAddr: finalSt.regBaseAddr, width: finalSt.width, node: finalSt.node,
                resetVal: finalSt.resetVal, resetHex: fmtHex(finalSt.resetVal, finalSt.width),
                baseVal, baseHex,
                activeVal: baseVal, activeHex: baseHex,
                pendingVal: baseVal, pendingHex: baseHex,
                pendingDirty: false, prevHex: baseHex, netChangedMask: 0n,
                writes: 0, reads: 0, pulses: 0, changed: false, hasError: false,
                events: [], allEvents, fieldBlame: new Map(), activeEventIdx: -1,
            };
        },
        getSummaryMap() {
            if (!this.active) return new Map();
            if (this.source === "dump") {
                const m = new Map();
                for (const d of ui.dumpDecoded) {
                    m.set(d.path, {
                        writes: 0, reads: 0, pulses: 0, changed: true, hasError: false, pending: false,
                        baseHex: fmtHex(d.resetVal, d.width), endHex: fmtHex(d.val, d.width),
                    });
                }
                return m;
            }
            return ui.rangeData?.summary || new Map();
        },
        jumpToBaseline() {
            if (!ui.entries.length) return;
            this.atBaseline = true;
            refreshRangeAndSync(false);
        },
        jumpToLine(idx) {
            if (!ui.entries.length) return;
            if (idx < 0) {
                this.atBaseline = true;
                refreshRangeAndSync(false);
                return;
            }
            applySelection({ cursor: idx, anchorIdx: idx, allowFollow: true, scroll: true });
        },
        setWindowA(idx) {
            if (idx === null || idx === undefined || idx < 0 || !ui.entries.length) {
                ui.rangeStart = null;
                this.windowA = null;
                this.windowALine = 0;
                this.isolate = false;
            } else {
                const clampedA = Math.min(idx, ui.entries.length - 1);
                ui.rangeStart = clampedA;
                this.windowA = clampedA;
                this.windowALine = ui.entries[clampedA]?.line || 0;
                if (this.windowB < clampedA) {
                    ui.cursor = clampedA;
                    this.windowB = clampedA;
                    this.windowBLine = this.windowALine;
                }
            }
            this.atBaseline = false;
            refreshRangeAndSync(false);
        },
        setFollowMode(mode) {
            this.followMode = mode;
            window.csrRefreshTraceView?.();
        },
        setCompareMode(mode) {
            this.compareMode = mode;
            window.csrRefreshTraceView?.();
        },
        exit() {
            this.active = false;
            ui.rangeStart = null;
            ui.cursor = -1;
            ui.anchorIdx = null;
            this.windowA = null;
            this.windowB = -1;
            this.windowALine = 0;
            this.windowBLine = 0;
            this.atBaseline = false;
            this.isolate = false;
            ui.sbFilter = "all";
            if (ui.dom.sbFilterBar) ui.dom.sbFilterBar.hidden = true;
            ui.dom.toggleBtn?.classList.remove("is-session-active");
            window.csrSidebar?.clear();
            window.csrClearSnapshot?.();
            closeDock();
        },
    };
    window.csrTraceSession = session;

    function applySelection({ cursor, rangeStart, anchorIdx, allowFollow = true, scroll = true }) {
        if (!ui.entries.length) return;
        let nextCursor = Math.max(0, Math.min(cursor, ui.entries.length - 1));
        if (rangeStart !== undefined) {
            if (rangeStart === null) {
                ui.rangeStart = null;
                session.windowA = null;
                session.windowALine = 0;
                session.isolate = false;
            } else {
                const clampedA = Math.max(0, Math.min(rangeStart, ui.entries.length - 1));
                ui.rangeStart = clampedA;
                session.windowA = clampedA;
                session.windowALine = ui.entries[clampedA].line;
                if (nextCursor < clampedA) nextCursor = clampedA;
            }
        }
        if (ui.rangeStart !== null && nextCursor < ui.rangeStart) {
            ui.rangeStart = null;
            session.windowA = null;
            session.windowALine = 0;
            session.isolate = false;
        }
        ui.cursor = nextCursor;
        session.windowB = nextCursor;
        session.windowBLine = ui.entries[nextCursor].line;
        session.atBaseline = false;
        if (anchorIdx !== undefined) ui.anchorIdx = anchorIdx;
        refreshRangeAndSync(allowFollow);
        if (scroll) scrollRowIntoView(ui.cursor);
    }

    function findEntryIdxByLine(lineNum) {
        if (!ui.entries.length || !Number.isFinite(lineNum)) return -1;
        let best = 0;
        let bestDist = Infinity;
        for (let i = 0; i < ui.entries.length; i++) {
            const d = Math.abs(ui.entries[i].line - lineNum);
            if (d < bestDist) {
                bestDist = d;
                best = i;
                if (d === 0) break;
            }
        }
        return best;
    }

    function scrollRowIntoView(idx) {
        const vscroll = ui.dom.vscroll;
        if (!vscroll || idx < 0) return;
        const pos = ui.filteredIndices.indexOf(idx);
        if (pos < 0) return;
        const top = pos * ROW_H;
        const bottom = top + ROW_H;
        const viewH = vscroll.clientHeight || 400;
        if (top < vscroll.scrollTop) {
            vscroll.scrollTop = top;
        } else if (bottom > vscroll.scrollTop + viewH) {
            vscroll.scrollTop = bottom - viewH;
        }
    }

    function recomputeTrace({ preserveRange = false, collapseInput = false } = {}) {
        const res = ensureResolver();
        if (!res) return;
        const baseOffset = toBigInt(ui.baseOffsetStr) ?? 0n;
        ui.entries = TraceParser.parse(ui.rawText, { baseOffset });
        ui.replay = new ReplayEngine(res, ui.entries, { mode: ui.mode, autoCommitSignals: ui.autoCommit });
        session.source = "trace";
        session.active = ui.entries.length > 0;
        if (ui.entries.length === 0) {
            ui.rangeStart = null;
            ui.anchorIdx = null;
            ui.cursor = -1;
            session.windowA = null;
            session.windowALine = 0;
            session.windowB = -1;
            session.windowBLine = 0;
            session.isolate = false;
            session.atBaseline = false;
            ui.inputCollapsed = false;
        } else if (preserveRange) {
            const maxIdx = ui.entries.length - 1;
            let nextCur = ui.cursor < 0 ? maxIdx : Math.max(0, Math.min(ui.cursor, maxIdx));
            if (ui.rangeStart !== null) {
                ui.rangeStart = Math.max(0, Math.min(ui.rangeStart, maxIdx));
                if (nextCur < ui.rangeStart) nextCur = ui.rangeStart;
                session.windowA = ui.rangeStart;
                session.windowALine = ui.entries[ui.rangeStart].line;
            } else {
                session.windowA = null;
                session.windowALine = 0;
                session.isolate = false;
            }
            if (ui.anchorIdx !== null) ui.anchorIdx = Math.max(0, Math.min(ui.anchorIdx, maxIdx));
            else ui.anchorIdx = nextCur;
            ui.cursor = nextCur;
            session.windowB = nextCur;
            session.windowBLine = ui.entries[nextCur].line;
            if (collapseInput) ui.inputCollapsed = true;
        } else {
            ui.rangeStart = null;
            session.windowA = null;
            session.windowALine = 0;
            session.isolate = false;
            session.atBaseline = false;
            ui.cursor = ui.entries.length - 1;
            ui.anchorIdx = ui.cursor;
            session.windowB = ui.cursor;
            session.windowBLine = ui.entries[ui.cursor].line;
            if (collapseInput) ui.inputCollapsed = true;
        }
        ui.dom.toggleBtn?.classList.toggle("is-session-active", session.active);
        updateInputCollapseUI();
        refreshRangeAndSync(false);
    }

    function recomputeDump() {
        const res = ensureResolver();
        if (!res) return;
        ui.dumpDecoded = DumpDecoder.decode(ui.dumpText, res, { baseOffset: toBigInt(ui.baseOffsetStr) ?? 0n });
        session.source = "dump";
        session.active = ui.dumpDecoded.length > 0;
        ui.dom.toggleBtn?.classList.toggle("is-session-active", session.active);
        renderDumpTable();
        syncSidebarAndMain(false);
    }

    function refreshRangeAndSync(allowFollowNav) {
        if (ui.replay && ui.entries.length && !session.atBaseline && session.windowB >= 0) {
            const fromIdx = session.windowA !== null ? session.windowA : 0;
            ui.rangeData = ui.replay.diffRange(fromIdx, session.windowB, { isolate: session.isolate });
        } else {
            ui.rangeData = { regs: new Map(), diagnostics: [], summary: new Map() };
        }
        updateRangeControlsUI();
        rebuildFilteredIndices();
        renderScrubber();
        renderVirtualRows();
        renderIssuesTable();
        syncSidebarAndMain(allowFollowNav);
    }

    function syncSidebarAndMain(allowFollowNav) {
        const summary = session.getSummaryMap();
        const activeMeta = session.windowB >= 0 ? ui.replay?.lineMeta[session.windowB] : null;
        const activeHitPath = activeMeta?.hit?.kind === "reg" ? activeMeta.hit.path : null;

        updateSidebarFilterBar(summary);
        if (session.active) {
            window.csrSidebar?.updateAnnotations(summary, ui.sbFilter, activeHitPath);
        } else {
            window.csrSidebar?.clear();
        }

        if (allowFollowNav && session.followMode === "follow" && activeHitPath && typeof load_page_via_path === "function") {
            const curPath = typeof CurrentID === "number" ? RAL.get_path(CurrentID) : "";
            if (curPath !== activeHitPath) {
                load_page_via_path(activeHitPath);
                return;
            }
        }
        window.csrRefreshTraceView?.();
    }

    function updateSidebarFilterBar(summary) {
        const bar = ui.dom.sbFilterBar;
        if (!bar) return;
        bar.hidden = !session.active;
        if (!session.active) return;
        let chg = 0, tch = 0, iss = 0;
        for (const info of summary.values()) {
            if (info.changed) chg++;
            if (info.writes || info.reads || info.pulses || info.changed) tch++;
            if (info.hasError) iss++;
        }
        const defs = [
            ["all", "All"],
            ["changed", `Chg (${chg})`],
            ["touched", `Tch (${tch})`],
            ["issues", `! (${iss})`],
        ];
        bar.replaceChildren();
        for (const [key, lbl] of defs) {
            const b = mk("button", "csr-sb-fbtn" + (ui.sbFilter === key ? " is-active" : ""), lbl);
            b.type = "button";
            b.onclick = () => { ui.sbFilter = key; syncSidebarAndMain(false); };
            bar.append(b);
        }
    }

    function updateInputCollapseUI() {
        if (!ui.dom.inputWrap || !ui.dom.editLogBtn) return;
        ui.dom.inputWrap.hidden = ui.inputCollapsed;
        ui.dom.editLogBtn.textContent = ui.entries.length
            ? `Log (${ui.entries.length}) [${ui.inputCollapsed ? "Edit" : "Hide"}]`
            : "Edit Log";
    }

    function updateRangeControlsUI() {
        const hasA = ui.rangeStart !== null;
        if (ui.dom.rangeAIn && document.activeElement !== ui.dom.rangeAIn) {
            ui.dom.rangeAIn.value = hasA ? String(session.windowALine) : "";
        }
        if (ui.dom.rangeBIn && document.activeElement !== ui.dom.rangeBIn) {
            ui.dom.rangeBIn.value = session.atBaseline
                ? "Base"
                : (session.windowB >= 0 ? String(session.windowBLine) : "");
        }
        if (ui.dom.clrABtn) ui.dom.clrABtn.disabled = !hasA;
        if (ui.dom.pinABtn) {
            const pinnedHere = hasA && ui.rangeStart === ui.cursor;
            ui.dom.pinABtn.disabled = ui.cursor < 0;
            ui.dom.pinABtn.classList.toggle("is-primary", pinnedHere);
            ui.dom.pinABtn.title = pinnedHere
                ? "Click to clear range start (A)"
                : "Pin current line as range start (A)";
        }
        if (ui.dom.isoBtn) {
            ui.dom.isoBtn.disabled = !hasA;
            if (!hasA) {
                session.isolate = false;
                ui.dom.isoBtn.textContent = "Accum";
                ui.dom.isoBtn.classList.remove("is-primary");
                ui.dom.isoBtn.title = "Pin a start line (A) first to isolate replay";
            } else {
                ui.dom.isoBtn.textContent = session.isolate ? "Isolate" : "Accum";
                ui.dom.isoBtn.classList.toggle("is-primary", session.isolate);
                ui.dom.isoBtn.title = "Toggle Accumulate (1..B) vs Isolate (replay A..B from reset)";
            }
        }
    }

    function rebuildFilteredIndices() {
        const curRegPath = typeof CurrentID === "number" ? RAL.get_path(CurrentID) : "";
        const out = [];
        for (let i = 0; i < ui.entries.length; i++) {
            const ent = ui.entries[i];
            const meta = ui.replay?.lineMeta[i];
            const hitPath = meta?.hit?.path || ent.target || (ent.effAddr !== null ? fmtHex(ent.effAddr, 32) : "-");
            if (ui.filterKind === "writes" && ent.op !== "W") continue;
            if (ui.filterKind === "issues" && !(meta?.diags?.length)) continue;
            if (ui.followCurrentReg && curRegPath && hitPath !== curRegPath) continue;
            if (ui.filterReg && !hitPath.toLowerCase().includes(ui.filterReg)) continue;
            out.push(i);
        }
        ui.filteredIndices = out;
        if (ui.dom.vspacer) ui.dom.vspacer.style.height = (out.length * ROW_H) + "px";
    }

    function renderScrubber() {
        const sc = ui.dom.scrubber;
        if (!sc) return;
        sc.replaceChildren();
        const total = ui.entries.length;
        if (!total) return;

        const fromIdx = session.windowA !== null ? session.windowA : 0;
        const toIdx = Math.max(fromIdx, session.windowB);
        const winEl = mk("div", "csr-wb-scrubber-win");
        winEl.style.left = ((fromIdx / total) * 100) + "%";
        winEl.style.width = Math.max(1, ((toIdx - fromIdx + 1) / total) * 100) + "%";
        sc.append(winEl);

        const curRegPath = typeof CurrentID === "number" ? RAL.get_path(CurrentID) : "";
        const numBuckets = Math.min(total, 300);
        const buckets = new Uint8Array(numBuckets);
        for (let i = 0; i < total; i++) {
            const ent = ui.entries[i];
            const meta = ui.replay?.lineMeta[i];
            let pri = 0;
            if (meta?.diags?.length) pri = 3;
            else if (ent.op === "TRIG") pri = 2;
            else if (curRegPath && meta?.hit?.path === curRegPath) pri = 1;
            if (!pri) continue;
            const b = Math.min(numBuckets - 1, Math.floor((i * numBuckets) / total));
            if (pri > buckets[b]) buckets[b] = pri;
        }
        for (let b = 0; b < numBuckets; b++) {
            if (!buckets[b]) continue;
            const cls = buckets[b] === 3 ? "is-err" : buckets[b] === 2 ? "is-trig" : "is-reg";
            const dot = mk("div", "csr-wb-scrubber-dot " + cls);
            dot.style.left = ((b / numBuckets) * 100) + "%";
            sc.append(dot);
        }
    }

    function startLineNumDrag(ev, startIdx) {
        if (ev.button !== 0 || !ui.filteredIndices.length) return;
        ev.preventDefault();
        ev.stopPropagation();
        const vscroll = ui.dom.vscroll;
        if (!vscroll) return;
        const startY = ev.clientY;
        let lastClientY = startY;
        let dragging = false;
        let lastCurIdx = startIdx;
        let rafId = 0;

        const resolveSlotIdx = clientY => {
            const rect = vscroll.getBoundingClientRect();
            const list = ui.filteredIndices;
            if (!list.length) return startIdx;
            const slot = Math.floor((clientY - rect.top + vscroll.scrollTop) / ROW_H);
            const clamped = Math.max(0, Math.min(list.length - 1, slot));
            return list[clamped];
        };

        const applyDragAt = clientY => {
            const curIdx = resolveSlotIdx(clientY);
            if (!dragging && curIdx !== startIdx) {
                dragging = true;
                ui.anchorIdx = startIdx;
            }
            if (dragging && curIdx !== lastCurIdx) {
                lastCurIdx = curIdx;
                applySelection({
                    rangeStart: Math.min(startIdx, curIdx),
                    cursor: Math.max(startIdx, curIdx),
                    allowFollow: false,
                    scroll: false,
                });
            }
        };

        const autoScrollTick = () => {
            const rect = vscroll.getBoundingClientRect();
            const edge = 24;
            let delta = 0;
            if (lastClientY < rect.top + edge) {
                delta = -Math.max(2, Math.round((rect.top + edge - lastClientY) / 3));
            } else if (lastClientY > rect.bottom - edge) {
                delta = Math.max(2, Math.round((lastClientY - (rect.bottom - edge)) / 3));
            }
            if (delta !== 0) {
                const prevTop = vscroll.scrollTop;
                vscroll.scrollTop += delta;
                if (vscroll.scrollTop !== prevTop) applyDragAt(lastClientY);
            }
            rafId = requestAnimationFrame(autoScrollTick);
        };

        const onMove = mv => {
            lastClientY = mv.clientY;
            applyDragAt(mv.clientY);
            if (dragging && !rafId) rafId = requestAnimationFrame(autoScrollTick);
        };

        const onUp = upEv => {
            if (rafId) cancelAnimationFrame(rafId);
            window.removeEventListener("mousemove", onMove);
            window.removeEventListener("mouseup", onUp);
            ui._suppressNextClick = true;
            setTimeout(() => { ui._suppressNextClick = false; }, 0);
            if (dragging) {
                syncSidebarAndMain(true);
            } else if (upEv.shiftKey) {
                const base = ui.anchorIdx ?? (ui.cursor >= 0 ? ui.cursor : startIdx);
                applySelection({
                    rangeStart: Math.min(base, startIdx),
                    cursor: Math.max(base, startIdx),
                    allowFollow: true,
                    scroll: false,
                });
            } else {
                applySelection({ cursor: startIdx, anchorIdx: startIdx, allowFollow: true, scroll: false });
            }
        };

        window.addEventListener("mousemove", onMove);
        window.addEventListener("mouseup", onUp);
    }

    function renderVirtualRows() {
        const vscroll = ui.dom.vscroll;
        const vspacer = ui.dom.vspacer;
        if (!vscroll || !vspacer) return;
        vspacer.replaceChildren();
        const list = ui.filteredIndices;
        if (!list.length) {
            vspacer.style.height = "auto";
            vspacer.append(mk("div", "csr-wb-empty", ui.entries.length ? "No lines match filter." : "Paste or drop a .log file to start."));
            return;
        }
        vspacer.style.height = (list.length * ROW_H) + "px";
        const viewH = vscroll.clientHeight || 400;
        const first = Math.max(0, Math.floor(vscroll.scrollTop / ROW_H) - 30);
        const last = Math.min(list.length - 1, Math.ceil((vscroll.scrollTop + viewH) / ROW_H) + 30);
        const fromA = session.windowA !== null ? session.windowA : 0;

        const frag = document.createDocumentFragment();
        for (let pos = first; pos <= last; pos++) {
            const idx = list[pos];
            const ent = ui.entries[idx];
            const meta = ui.replay?.lineMeta[idx];
            const hitPath = meta?.hit?.path || ent.target || (ent.effAddr !== null ? fmtHex(ent.effAddr, 32) : "-");
            const shortName = hitPath.includes(".") ? hitPath.split(".").slice(-1)[0] : hitPath;

            const row = mk("div", "csr-wb-vrow");
            row.style.top = (pos * ROW_H) + "px";
            row.dataset.idx = String(idx);
            if (!session.atBaseline && idx === session.windowB) row.classList.add("is-cursor");
            else if (session.windowA !== null && idx < session.windowA) row.classList.add("is-before-a");
            else if (session.atBaseline || idx > session.windowB) row.classList.add("is-future");
            if (!session.atBaseline && idx >= fromA && idx <= session.windowB) row.classList.add("is-in-window");
            if (meta?.diags?.length) row.classList.add("is-error");

            row.onmousedown = ev => {
                if (ev.shiftKey) ev.preventDefault();
            };
            row.onclick = ev => {
                if (ui._suppressNextClick) return;
                if (ev.shiftKey) {
                    ev.preventDefault();
                    const base = ui.anchorIdx ?? (ui.cursor >= 0 ? ui.cursor : idx);
                    applySelection({
                        rangeStart: Math.min(base, idx),
                        cursor: Math.max(base, idx),
                        allowFollow: true,
                        scroll: false,
                    });
                } else {
                    applySelection({ cursor: idx, anchorIdx: idx, allowFollow: true, scroll: false });
                }
            };

            const lineNum = mk("span", "csr-wb-line-num", "#" + ent.line);
            lineNum.title = "Drag to select [A, B] range";
            lineNum.onmousedown = ev => startLineNumDrag(ev, idx);

            const isA = ui.rangeStart === idx;
            const aBtn = mk("button", "csr-wb-abtn" + (isA ? " is-a" : ""), "A");
            aBtn.type = "button";
            aBtn.title = isA ? "Click to clear range start" : "Set as range start (A)";
            aBtn.onclick = ev => {
                ev.stopPropagation();
                if (isA) {
                    applySelection({ cursor: ui.cursor >= 0 ? ui.cursor : idx, rangeStart: null, allowFollow: false, scroll: false });
                } else {
                    const nextCur = ui.cursor < idx ? idx : ui.cursor;
                    applySelection({ cursor: nextCur, rangeStart: idx, allowFollow: false, scroll: false });
                }
            };

            const opCls = ent.op === "W" ? "is-w" : ent.op === "R" ? "is-r" : "is-trig";
            const label = mk("span", "csr-wb-text-clip", shortName + (ent.val !== null ? " " + fmtHex(ent.val, ent.busBits) : ""));
            label.title = `${hitPath}${ent.ts ? " @ " + ent.ts : ""}`;

            row.append(
                lineNum,
                aBtn,
                mk("span", "csr-wb-op " + opCls, ent.op),
                label,
                meta?.diags?.length ? mk("span", "csr-wb-badge", meta.diags[0].code) : mk("span", "")
            );
            frag.append(row);
        }
        vspacer.append(frag);
    }

    function renderIssuesTable() {
        const box = ui.dom.issuesScroll;
        if (!box) return;
        const diags = ui.rangeData?.diagnostics || [];
        if (ui.dom.tabIssues) ui.dom.tabIssues.textContent = `Issues (${diags.length})`;
        box.replaceChildren();
        if (!diags.length) {
            box.append(mk("div", "csr-wb-empty", "No anomalies in active window."));
            return;
        }
        const tbl = mk("table", "csr-wb-table");
        tbl.innerHTML = "<thead><tr><th>Line</th><th>Code</th><th>Message</th></tr></thead>";
        const tb = document.createElement("tbody");
        for (const d of diags) {
            const tr = document.createElement("tr");
            tr.onclick = () => { if (d.idx !== undefined) session.jumpToLine(d.idx); };
            tr.append(mk("td", "csr-wb-mono", "#" + d.line), mk("td", "", d.code), mk("td", "", d.msg));
            tb.append(tr);
        }
        tbl.append(tb);
        box.append(tbl);
    }

    function renderDumpTable() {
        const box = ui.dom.dumpScroll;
        if (!box) return;
        box.replaceChildren();
        if (!ui.dumpDecoded.length) {
            box.append(mk("div", "csr-wb-empty", "Paste addr: val or hexdump lines to decode."));
            return;
        }
        const tbl = mk("table", "csr-wb-table");
        tbl.innerHTML = "<thead><tr><th>Addr</th><th>Register</th><th>Value</th></tr></thead>";
        const tb = document.createElement("tbody");
        for (const d of ui.dumpDecoded) {
            const tr = document.createElement("tr");
            tr.onclick = () => { if (typeof load_page_via_path === "function") load_page_via_path(d.path); };
            tr.append(mk("td", "csr-wb-mono", fmtHex(d.regBaseAddr, 32)), mk("td", "csr-wb-mono", d.path), mk("td", "csr-wb-mono", fmtHex(d.val, d.width)));
            tb.append(tr);
        }
        tbl.append(tb);
        box.append(tbl);
    }

    function downloadText(content, filename) {
        const blob = new Blob([content], { type: "text/plain;charset=utf-8" });
        const a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = filename;
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 500);
    }

    function effectiveDockPos() {
        return window.innerWidth < 960 ? "bottom" : ui.dockPos;
    }

    function mountDockInPosition() {
        const dock = ui.dom.dock;
        if (!dock) return;
        const pos = effectiveDockPos();
        const maxW = Math.max(300, Math.floor(window.innerWidth * 0.6));
        const maxH = Math.max(180, Math.floor(window.innerHeight * 0.65));
        const clampedW = Math.max(300, Math.min(maxW, ui.dockW));
        const clampedH = Math.max(180, Math.min(maxH, ui.dockH));
        dock.classList.toggle("is-right", pos === "right");
        dock.classList.toggle("is-bottom", pos === "bottom");
        dock.style.setProperty("--csr-dock-w", clampedW + "px");
        dock.style.setProperty("--csr-dock-h", clampedH + "px");
        const mainPane = document.getElementById("_MainPane");
        if (pos === "bottom" && mainPane) {
            if (dock.parentElement !== mainPane) mainPane.append(dock);
        } else {
            if (dock.parentElement !== document.body) document.body.append(dock);
        }
    }

    function buildDock() {
        if (ui.dom.dock) return;

        // Sidebar filter bar (pinned above scrollable tree)
        const sbContents = document.getElementById("_SBContents");
        const sbTreeWrap = document.getElementById("_SBTreeContainer");
        if (sbContents && sbTreeWrap && !sbContents.querySelector(".csr-sb-filterbar")) {
            const fb = mk("div", "csr-sb-filterbar");
            fb.hidden = true;
            sbContents.insertBefore(fb, sbTreeWrap);
            ui.dom.sbFilterBar = fb;
        } else if (sbTreeWrap && !sbTreeWrap.querySelector(".csr-sb-filterbar")) {
            const fb = mk("div", "csr-sb-filterbar");
            fb.hidden = true;
            sbTreeWrap.prepend(fb);
            ui.dom.sbFilterBar = fb;
        }

        const dock = mk("aside", "csr-dock is-right");
        dock.id = "_CsrDock";
        dock.hidden = true;

        const resizer = mk("div", "csr-dock-resizer");
        resizer.onmousedown = ev => {
            ev.preventDefault();
            const pos = effectiveDockPos();
            const startX = ev.clientX, startY = ev.clientY;
            const startW = ui.dockW, startH = ui.dockH;
            const onMove = mv => {
                if (pos === "right") {
                    const maxW = Math.floor(window.innerWidth * 0.6);
                    ui.dockW = Math.max(300, Math.min(maxW, startW + (startX - mv.clientX)));
                    dock.style.setProperty("--csr-dock-w", ui.dockW + "px");
                } else {
                    const maxH = Math.floor(window.innerHeight * 0.65);
                    ui.dockH = Math.max(180, Math.min(maxH, startH + (startY - mv.clientY)));
                    dock.style.setProperty("--csr-dock-h", ui.dockH + "px");
                }
            };
            const onUp = () => {
                window.removeEventListener("mousemove", onMove);
                window.removeEventListener("mouseup", onUp);
                savePrefs({ dockW: ui.dockW, dockH: ui.dockH });
            };
            window.addEventListener("mousemove", onMove);
            window.addEventListener("mouseup", onUp);
        };
        dock.append(resizer);

        // Row 1: Tabs + Dock Toggle + Close
        const bar1 = mk("div", "csr-wb-bar");
        const tabs = mk("div", "csr-wb-tabs");
        const tabTrace = mk("button", "csr-wb-tab is-active", "Trace");
        const tabDump = mk("button", "csr-wb-tab", "Dump");
        const tabIssues = mk("button", "csr-wb-tab", "Issues (0)");
        tabs.append(tabTrace, tabDump, tabIssues);

        const expSel = document.createElement("select");
        expSel.className = "csr-snippet-select";
        expSel.innerHTML = '<option value="">Export...</option><option value="md">Diff MD</option><option value="json">Diff JSON</option><option value="writel">Script: writel</option><option value="devmem">Script: devmem</option><option value="mwl">Script: mw.l</option>';
        expSel.onchange = () => {
            const v = expSel.value;
            expSel.value = "";
            if (!v) return;
            if (session.source === "dump") {
                if (!ui.dumpDecoded.length) return;
                if (v === "md") {
                    const md = "| Addr | Register | Reset | Value |\n|---|---|---|---|\n" +
                        ui.dumpDecoded.map(d => `| \`${fmtHex(d.regBaseAddr, 32)}\` | \`${d.path}\` | \`${fmtHex(d.resetVal, d.width)}\` | \`${fmtHex(d.val, d.width)}\` |`).join("\n") + "\n";
                    downloadText(md, "csr_dump_diff.md");
                } else if (v === "json") {
                    const payload = {
                        source: "dump",
                        registers: ui.dumpDecoded.map(d => ({
                            addr: fmtHex(d.regBaseAddr, 32),
                            path: d.path,
                            reset: fmtHex(d.resetVal, d.width),
                            value: fmtHex(d.val, d.width),
                            fields: d.fields,
                        })),
                    };
                    downloadText(JSON.stringify(payload, (_, val) => (typeof val === "bigint" ? "0x" + val.toString(16).toUpperCase() : val), 2), "csr_dump_diff.json");
                }
                return;
            }
            if (!ui.replay) return;
            const fromIdx = session.windowA !== null ? session.windowA : 0;
            const toIdx = session.windowB;
            if (v === "writel" || v === "devmem" || v === "mwl") {
                downloadText(exportReplayScript(ui.replay, fromIdx, toIdx, v, { isolate: session.isolate }), `csr_replay_${v}.txt`);
            } else if (v === "md") {
                const rows = Array.from(ui.rangeData?.regs.values() || []).filter(r => r.changed || r.writes || r.reads);
                const md = "| Addr | Register | W/R | Base | Value |\n|---|---|---|---|---|\n" +
                    rows.map(r => `| \`${fmtHex(r.regBaseAddr, 32)}\` | \`${r.path}\` | ${r.writes}/${r.reads} | \`${r.baseHex}\` | \`${r.activeHex}\` |`).join("\n") + "\n";
                downloadText(md, "csr_trace_diff.md");
            } else if (v === "json") {
                const payload = {
                    windowA: session.windowALine, windowB: session.windowBLine,
                    registers: Array.from(ui.rangeData?.summary.entries() || []).map(([p, s]) => ({ path: p, ...s })),
                    diagnostics: ui.rangeData?.diagnostics || [],
                };
                downloadText(JSON.stringify(payload, (_, val) => (typeof val === "bigint" ? "0x" + val.toString(16).toUpperCase() : val), 2), "csr_trace_diff.json");
            }
        };

        const dockToggleBtn = mk("button", "csr-wb-btn", "⬓");
        dockToggleBtn.title = "Toggle Right / Bottom Dock";
        dockToggleBtn.onclick = () => {
            ui.dockPos = ui.dockPos === "right" ? "bottom" : "right";
            savePrefs({ dockPosition: ui.dockPos });
            mountDockInPosition();
        };
        const closeBtn = mk("button", "csr-wb-btn", "×");
        closeBtn.title = "Hide Dock (Esc)";
        closeBtn.onclick = () => closeDock();
        bar1.append(tabs, mk("span", "csr-wb-spacer"), expSel, dockToggleBtn, closeBtn);

        // Row 2: Base, Mode, Auto-commit, Edit Log
        const bar2 = mk("div", "csr-wb-bar");
        const baseWrap = mk("label", "csr-wb-ctrl", "Base");
        const baseIn = document.createElement("input");
        baseIn.type = "text"; baseIn.value = ui.baseOffsetStr; baseIn.style.width = "84px";
        baseIn.onchange = () => {
            ui.baseOffsetStr = baseIn.value.trim() || "0x0";
            savePrefs({ baseOffset: ui.baseOffsetStr });
            if (ui.tab === "dump") recomputeDump();
            else recomputeTrace({ preserveRange: true, collapseInput: false });
        };
        baseWrap.append(baseIn);

        const modeSel = document.createElement("select");
        modeSel.className = "csr-snippet-select";
        modeSel.innerHTML = '<option value="hw">HW</option><option value="raw">Raw</option>';
        modeSel.value = ui.mode;
        modeSel.onchange = () => { ui.mode = modeSel.value; savePrefs({ mode: ui.mode }); recomputeTrace({ preserveRange: true, collapseInput: false }); };

        const acLbl = mk("label", "csr-wb-ctrl");
        const acChk = document.createElement("input"); acChk.type = "checkbox"; acChk.checked = ui.autoCommit;
        acChk.onchange = () => { ui.autoCommit = acChk.checked; savePrefs({ autoCommit: ui.autoCommit }); recomputeTrace({ preserveRange: true, collapseInput: false }); };
        acLbl.append(acChk, document.createTextNode("AutoSig"));

        const editLogBtn = mk("button", "csr-wb-btn", "Edit Log");
        editLogBtn.onclick = () => { ui.inputCollapsed = !ui.inputCollapsed; updateInputCollapseUI(); };
        bar2.append(baseWrap, modeSel, acLbl, mk("span", "csr-wb-spacer"), editLogBtn);

        // Row 3: Editable Range [A -> B] + Pin A + Accum/Isolate + Step
        const bar3 = mk("div", "csr-wb-bar");
        const rangeGrp = mk("span", "csr-wb-range-group");
        rangeGrp.append(mk("span", "", "Range:"));
        const rangeAIn = document.createElement("input");
        rangeAIn.type = "text";
        rangeAIn.className = "csr-wb-range-in";
        rangeAIn.placeholder = "Start";
        rangeAIn.title = "Range start line number (A). Clear to reset.";
        rangeAIn.setAttribute("aria-label", "Range start line A");

        const commitRangeA = () => {
            if (!ui.entries.length) { updateRangeControlsUI(); return; }
            const raw = rangeAIn.value.trim().replace(/^#/, "");
            if (!raw) {
                applySelection({ cursor: Math.max(0, ui.cursor), rangeStart: null, allowFollow: false, scroll: false });
                return;
            }
            const n = parseInt(raw, 10);
            if (!Number.isFinite(n)) { updateRangeControlsUI(); return; }
            const idx = findEntryIdxByLine(n);
            if (idx >= 0) {
                const nextCur = ui.cursor < idx ? idx : ui.cursor;
                applySelection({ cursor: nextCur, rangeStart: idx, allowFollow: false, scroll: true });
            }
        };
        rangeAIn.onkeydown = ev => { if (ev.key === "Enter") { ev.preventDefault(); rangeAIn.blur(); } };
        rangeAIn.onblur = commitRangeA;

        const rangeBIn = document.createElement("input");
        rangeBIn.type = "text";
        rangeBIn.className = "csr-wb-range-in";
        rangeBIn.placeholder = "-";
        rangeBIn.title = "Cursor / range end line number (B)";
        rangeBIn.setAttribute("aria-label", "Range end line B");

        const commitRangeB = () => {
            if (!ui.entries.length) { updateRangeControlsUI(); return; }
            const raw = rangeBIn.value.trim().replace(/^#/, "");
            if (!raw || raw.toLowerCase() === "base") {
                session.jumpToBaseline();
                return;
            }
            const n = parseInt(raw, 10);
            if (!Number.isFinite(n)) { updateRangeControlsUI(); return; }
            const idx = findEntryIdxByLine(n);
            if (idx >= 0) applySelection({ cursor: idx, anchorIdx: idx, allowFollow: true, scroll: true });
        };
        rangeBIn.onkeydown = ev => { if (ev.key === "Enter") { ev.preventDefault(); rangeBIn.blur(); } };
        rangeBIn.onblur = commitRangeB;

        const clrABtn = mk("button", "csr-wb-btn", "×");
        clrABtn.type = "button";
        clrABtn.title = "Clear range start (A)";
        clrABtn.disabled = true;
        clrABtn.onclick = () => session.setWindowA(null);
        rangeGrp.append(rangeAIn, mk("span", "", "→"), rangeBIn, clrABtn);

        const pinABtn = mk("button", "csr-wb-btn", "Pin A");
        pinABtn.type = "button";
        pinABtn.disabled = true;
        pinABtn.title = "Pin current line as range start (A)";
        pinABtn.onclick = () => {
            if (ui.cursor < 0) return;
            if (ui.rangeStart === ui.cursor) session.setWindowA(null);
            else session.setWindowA(ui.cursor);
        };

        const isoBtn = mk("button", "csr-wb-btn", "Accum");
        isoBtn.type = "button";
        isoBtn.disabled = true;
        isoBtn.title = "Pin a start line (A) first to isolate replay";
        isoBtn.onclick = () => {
            if (ui.rangeStart === null) return;
            session.isolate = !session.isolate;
            refreshRangeAndSync(false);
        };

        const btnPrev = mk("button", "csr-wb-btn", "<");
        btnPrev.type = "button";
        btnPrev.title = "Step backward (ArrowUp)";
        btnPrev.onclick = () => {
            if (!session.atBaseline && ui.cursor > 0) applySelection({ cursor: ui.cursor - 1, anchorIdx: ui.cursor - 1 });
            else if (!session.atBaseline && ui.entries.length) session.jumpToBaseline();
        };
        const btnNext = mk("button", "csr-wb-btn", ">");
        btnNext.type = "button";
        btnNext.title = "Step forward (ArrowDown)";
        btnNext.onclick = () => {
            if (session.atBaseline && ui.entries.length) applySelection({ cursor: ui.rangeStart ?? 0, anchorIdx: ui.rangeStart ?? 0 });
            else if (ui.cursor < ui.entries.length - 1) applySelection({ cursor: ui.cursor + 1, anchorIdx: ui.cursor + 1 });
        };
        bar3.append(rangeGrp, mk("span", "csr-wb-spacer"), pinABtn, isoBtn, btnPrev, btnNext);

        // Trace View
        const tracePanel = mk("div", "csr-wb-vscroll");
        tracePanel.style.display = "flex"; tracePanel.style.flexDirection = "column"; tracePanel.style.overflow = "hidden";

        const inputWrap = mk("div", "csr-wb-input-wrap");
        const ta = mk("textarea", "csr-wb-input");
        ta.placeholder = "Paste trace log (writel / devmem / mw.l / UVM / W 0x04 0x100 / TRIG sig) or drop a .log file anywhere...";
        ta.oninput = () => { ui.rawText = ta.value; recomputeTrace({ preserveRange: true, collapseInput: false }); };
        inputWrap.append(ta);

        const scrubber = mk("div", "csr-wb-scrubber");
        scrubber.title = "Click to jump · Drag to select [A, B]";
        scrubber.onmousedown = ev => {
            if (ev.button !== 0 || !ui.entries.length) return;
            ev.preventDefault();
            const idxFromX = clientX => {
                const rect = scrubber.getBoundingClientRect();
                const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / Math.max(1, rect.width)));
                return Math.round(ratio * (ui.entries.length - 1));
            };
            const startIdx = idxFromX(ev.clientX);
            let dragging = false;
            let lastIdx = startIdx;

            const onMove = mv => {
                const curIdx = idxFromX(mv.clientX);
                if (!dragging && curIdx !== startIdx) {
                    dragging = true;
                    ui.anchorIdx = startIdx;
                }
                if (dragging && curIdx !== lastIdx) {
                    lastIdx = curIdx;
                    applySelection({
                        rangeStart: Math.min(startIdx, curIdx),
                        cursor: Math.max(startIdx, curIdx),
                        allowFollow: false,
                        scroll: false,
                    });
                }
            };
            const onUp = () => {
                window.removeEventListener("mousemove", onMove);
                window.removeEventListener("mouseup", onUp);
                if (dragging) {
                    syncSidebarAndMain(true);
                    scrollRowIntoView(ui.cursor);
                } else {
                    applySelection({ cursor: startIdx, anchorIdx: startIdx, allowFollow: true, scroll: true });
                }
            };
            window.addEventListener("mousemove", onMove);
            window.addEventListener("mouseup", onUp);
        };

        const filtBar = mk("div", "csr-wb-bar");
        const filtIn = document.createElement("input");
        filtIn.type = "text";
        filtIn.className = "csr-wb-filter-input";
        filtIn.placeholder = "Filter reg...";
        filtIn.oninput = () => { ui.filterReg = filtIn.value.trim().toLowerCase(); rebuildFilteredIndices(); renderVirtualRows(); };

        const kindBtns = [];
        for (const [k, lbl] of [["all", "All"], ["writes", "Writes"], ["issues", "Issues"]]) {
            const kb = mk("button", "csr-wb-fchip" + (ui.filterKind === k ? " is-active" : ""), lbl);
            kb.type = "button";
            kb.onclick = () => {
                ui.filterKind = k;
                kindBtns.forEach(x => x.btn.classList.toggle("is-active", x.k === k));
                rebuildFilteredIndices();
                renderVirtualRows();
            };
            kindBtns.push({ k, btn: kb });
            filtBar.append(kb);
        }
        filtBar.prepend(filtIn);

        const fRegLbl = mk("label", "csr-wb-ctrl");
        const fRegChk = document.createElement("input"); fRegChk.type = "checkbox";
        fRegChk.onchange = () => { ui.followCurrentReg = fRegChk.checked; rebuildFilteredIndices(); renderVirtualRows(); };
        fRegLbl.append(fRegChk, document.createTextNode("Cur"));
        fRegLbl.title = "Only show lines touching current register";
        filtBar.append(fRegLbl);

        const vscroll = mk("div", "csr-wb-vscroll");
        const vspacer = mk("div", "csr-wb-vspacer");
        vscroll.append(vspacer);
        vscroll.onscroll = () => renderVirtualRows();
        const hintBar = mk("div", "csr-wb-hint", "Click: move B · Shift+Click / Drag #: select [A, B]");
        tracePanel.append(inputWrap, scrubber, filtBar, vscroll, hintBar);

        // Dump View
        const dumpPanel = mk("div", "csr-wb-vscroll");
        dumpPanel.style.display = "none"; dumpPanel.style.flexDirection = "column"; dumpPanel.style.overflow = "hidden";
        const dTa = mk("textarea", "csr-wb-input");
        dTa.placeholder = "Paste static dump (0x0000: 0x00000001 or hexdump)...";
        dTa.oninput = () => { ui.dumpText = dTa.value; recomputeDump(); };
        const dumpScroll = mk("div", "csr-wb-vscroll");
        dumpPanel.append(dTa, dumpScroll);

        // Issues View
        const issuesScroll = mk("div", "csr-wb-vscroll");
        issuesScroll.style.display = "none";

        const setTab = name => {
            ui.tab = name;
            tabTrace.classList.toggle("is-active", name === "trace");
            tabDump.classList.toggle("is-active", name === "dump");
            tabIssues.classList.toggle("is-active", name === "issues");
            tracePanel.style.display = name === "trace" ? "flex" : "none";
            dumpPanel.style.display = name === "dump" ? "flex" : "none";
            issuesScroll.style.display = name === "issues" ? "block" : "none";
            if (name === "dump") {
                if (ui.dumpText.trim()) recomputeDump();
                else {
                    session.source = "dump";
                    session.active = false;
                    ui.dom.toggleBtn?.classList.toggle("is-session-active", false);
                    syncSidebarAndMain(false);
                }
            } else {
                if (ui.rawText.trim()) {
                    if (ui.replay) {
                        session.source = "trace";
                        session.active = ui.entries.length > 0;
                        ui.dom.toggleBtn?.classList.toggle("is-session-active", session.active);
                        refreshRangeAndSync(false);
                    } else {
                        recomputeTrace({ preserveRange: false, collapseInput: false });
                    }
                } else {
                    session.source = "trace";
                    session.active = false;
                    ui.dom.toggleBtn?.classList.toggle("is-session-active", false);
                    syncSidebarAndMain(false);
                }
            }
        };
        tabTrace.onclick = () => setTab("trace");
        tabDump.onclick = () => setTab("dump");
        tabIssues.onclick = () => setTab("issues");

        dock.append(bar1, bar2, bar3, tracePanel, dumpPanel, issuesScroll);
        ui.dom = {
            ...ui.dom, dock, ta, dTa, inputWrap, editLogBtn, rangeAIn, rangeBIn, pinABtn, isoBtn, clrABtn,
            scrubber, vscroll, vspacer, issuesScroll, dumpScroll, tabIssues, setTab,
        };
        mountDockInPosition();
    }

    function openDock() {
        buildDock();
        ui.open = true;
        ui.dom.dock.hidden = false;
        ui.dom.toggleBtn?.classList.add("is-active");
        mountDockInPosition();
        renderVirtualRows();
    }

    function closeDock() {
        ui.open = false;
        if (ui.dom.dock) ui.dom.dock.hidden = true;
        ui.dom.toggleBtn?.classList.remove("is-active");
    }

    function mountToggleButton() {
        const crumb = document.getElementById("_Crumbtrail");
        if (!crumb) return;
        let row = crumb.parentElement?.classList.contains("csr-crumb-row") ? crumb.parentElement : null;
        if (!row) {
            row = mk("div", "csr-crumb-row");
            crumb.before(row);
            row.append(crumb);
        }
        if (row.querySelector(".csr-wb-toggle-btn")) return;
        const btn = mk("button", "csr-wb-toggle-btn");
        btn.type = "button";
        btn.title = "Toggle Trace Workbench (T)";
        btn.setAttribute("aria-label", "Toggle Trace Workbench");
        btn.innerHTML = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><rect x="1.5" y="2.5" width="13" height="11" rx="1.5"/><line x1="10" y1="2.5" x2="10" y2="13.5"/></svg><span>Trace</span>';
        btn.onclick = () => (ui.open ? closeDock() : openDock());
        row.append(btn);
        ui.dom.toggleBtn = btn;
    }

    // Full-page .log drag-and-drop
    window.addEventListener("dragover", ev => {
        if (ev.dataTransfer?.types?.includes("Files")) {
            ev.preventDefault();
            document.body.classList.add("csr-drop-active");
        }
    });
    window.addEventListener("dragleave", ev => {
        if (ev.relatedTarget === null) document.body.classList.remove("csr-drop-active");
    });
    window.addEventListener("drop", ev => {
        document.body.classList.remove("csr-drop-active");
        const file = ev.dataTransfer?.files?.[0];
        if (!file) return;
        ev.preventDefault();
        openDock();
        file.text().then(text => {
            ui.rawText = text;
            if (ui.dom.ta) ui.dom.ta.value = text;
            ui.dom.setTab?.("trace");
            recomputeTrace({ preserveRange: false, collapseInput: true });
        });
    });

    window.addEventListener("resize", () => { if (ui.open) mountDockInPosition(); });

    document.addEventListener("keydown", ev => {
        if (ev.ctrlKey || ev.metaKey || ev.altKey) return;
        if (ev.target && /INPUT|TEXTAREA|SELECT/.test(ev.target.tagName)) return;
        if (ev.key === "t" || ev.key === "T") {
            ev.preventDefault();
            if (ui.open) closeDock();
            else openDock();
        } else if (ev.key === "Escape" && ui.open) {
            closeDock();
        } else if (ui.open && ui.tab === "trace") {
            const ae = document.activeElement;
            const allowStep = !ae || ae === document.body || Boolean(ui.dom.dock?.contains(ae));
            if (!allowStep) return;
            if (ev.key === "ArrowDown") {
                if (session.atBaseline && ui.entries.length) {
                    ev.preventDefault();
                    applySelection({ cursor: ui.rangeStart ?? 0, anchorIdx: ui.rangeStart ?? 0 });
                } else if (ui.cursor < ui.entries.length - 1) {
                    ev.preventDefault();
                    applySelection({ cursor: ui.cursor + 1, anchorIdx: ui.cursor + 1 });
                }
            } else if (ev.key === "ArrowUp" && !session.atBaseline) {
                if (ui.cursor > 0) {
                    ev.preventDefault();
                    applySelection({ cursor: ui.cursor - 1, anchorIdx: ui.cursor - 1 });
                } else if (ui.cursor === 0 && ui.entries.length) {
                    ev.preventDefault();
                    session.jumpToBaseline();
                }
            }
        }
    });

    if (typeof userHooks !== "undefined") {
        const prevLoad = userHooks.onPageLoad;
        userHooks.onPageLoad = () => { prevLoad?.(); mountToggleButton(); };
        const prevContent = userHooks.onContentLoad;
        userHooks.onContentLoad = () => {
            prevContent?.();
            if (ui.followCurrentReg) { rebuildFilteredIndices(); renderVirtualRows(); }
            if (ui.open) renderScrubber();
        };
        const prevAddr = userHooks.onAddressUpdate;
        userHooks.onAddressUpdate = () => {
            prevAddr?.();
            if (ui.followCurrentReg) { rebuildFilteredIndices(); renderVirtualRows(); }
            if (ui.open) renderScrubber();
        };
    }
    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", mountToggleButton);
    } else {
        mountToggleButton();
    }
})();
