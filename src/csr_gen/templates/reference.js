// Enhance PeakRDL-html views with a datasheet layout, interactive bit diagram,
// live bit-diff tracking, and inline field descriptions while preserving all
// PeakRDL editors, search, navigation, and full field descriptions below.
(() => {
    const byId = id => document.getElementById(id);
    const el = (tag, cls, text) => {
        const node = document.createElement(tag);
        if (cls) node.className = cls;
        if (text !== undefined) node.textContent = text;
        return node;
    };

    const hexUpper = str => {
        const t = str.trim();
        return /^0x[0-9a-f]+$/i.test(t) ? "0x" + t.slice(2).toUpperCase() : str;
    };

    const parseBigInt = raw => BigInt(String(raw ?? "").trim().replace(/_/g, ""));

    const reducedMotion = () =>
        typeof window.matchMedia === "function" &&
        window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    function copyText(text, btn) {
        const done = () => {
            if (!btn) return;
            if (btn.dataset.origText === undefined) btn.dataset.origText = btn.textContent;
            const orig = btn.dataset.origText;
            btn.classList.add("is-copied");
            if (orig) btn.textContent = "Copied";
            if (btn._copyTimer) clearTimeout(btn._copyTimer);
            btn._copyTimer = setTimeout(() => {
                btn.classList.remove("is-copied");
                if (orig) btn.textContent = orig;
                btn._copyTimer = null;
            }, 1200);
        };
        if (navigator.clipboard?.writeText) {
            navigator.clipboard.writeText(text).then(done).catch(() => {
                fallbackCopy(text);
                done();
            });
        } else {
            fallbackCopy(text);
            done();
        }
    }

    function fallbackCopy(text) {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.append(ta);
        ta.select();
        try {
            document.execCommand("copy");
        } catch (_) {}
        ta.remove();
    }

    function formatMaskHex(msb, lsb, width) {
        const mask = ((1n << BigInt(msb - lsb + 1)) - 1n) << BigInt(lsb);
        const digits = Math.max(1, Math.ceil(width / 4));
        return "0x" + mask.toString(16).toUpperCase().padStart(digits, "0");
    }

    function formatBitRanges(bits) {
        if (!bits.length) return "";
        const sorted = [...bits].sort((a, b) => b - a);
        const ranges = [];
        let start = sorted[0], end = sorted[0];
        for (let i = 1; i < sorted.length; i++) {
            if (sorted[i] === end - 1) {
                end = sorted[i];
            } else {
                ranges.push(start === end ? "[" + start + "]" : "[" + start + ":" + end + "]");
                start = end = sorted[i];
            }
        }
        ranges.push(start === end ? "[" + start + "]" : "[" + start + ":" + end + "]");
        return ranges.join(", ");
    }

    // Active register & address table state for live Trace Session v2 binding.
    let activeReg = null;
    let activeAddrTable = null;
    let previewPending = false;
    let addrChangedOnly = false;
    let suppressEditorHook = false;

    window.csrRefreshTraceView = function csrRefreshTraceView() {
        syncTraceBannerAndReg();
        syncTraceAddressTable();
    };

    window.csrApplySnapshot = function csrApplySnapshot() {
        syncTraceBannerAndReg();
    };

    window.csrClearSnapshot = function csrClearSnapshot() {
        previewPending = false;
        addrChangedOnly = false;
        document.querySelector(".csr-snap-banner")?.remove();
        document.querySelector(".csr-shadow-toggle")?.remove();
        document.querySelectorAll(".csr-field-blame-pill").forEach(n => n.remove());
        if (activeReg) {
            activeReg.lastVal = null;
            activeReg.lastDeltaBits = [];
            if (typeof init_reg_value === "function") {
                init_reg_value();
            } else {
                const editor = byId("_RegValueTester");
                if (editor) {
                    editor.value = "0x" + activeReg.resetVal.toString(16).toUpperCase();
                    editor.classList.remove("invalid");
                }
            }
            refreshBits(false);
        }
        syncTraceAddressTable();
    };

    function formatSnippet(fmt, regNode, width, valueBigInt) {
        const absText = byId("_AbsAddr")?.firstChild?.textContent?.trim() || "0x0";
        const absVal = (() => { try { return parseBigInt(absText); } catch (_) { return 0n; } })();
        const hexNibbles = Math.max(1, Math.ceil(width / 4));
        const valHex = "0x" + valueBigInt.toString(16).toUpperCase().padStart(hexNibbles, "0");
        const addrHex = "0x" + absVal.toString(16).toUpperCase().padStart(8, "0");
        if (fmt === "devmem") return `devmem ${addrHex} ${width} ${valHex}`;
        if (fmt === "mwl") {
            const mwSuf = width <= 8 ? "b" : width <= 16 ? "w" : width <= 32 ? "l" : "q";
            return `mw.${mwSuf} ${addrHex} ${valHex}`;
        }
        if (fmt === "mwr") return `mwr ${addrHex} ${valHex}`;
        if (fmt === "crmw") {
            const rdFn = width <= 8 ? "readb" : width <= 16 ? "readw" : width <= 32 ? "readl" : "readq";
            const wrFn = width <= 8 ? "writeb" : width <= 16 ? "writew" : width <= 32 ? "writel" : "writeq";
            const suf = width > 32 ? "ULL" : "U";
            let mask = 0n;
            const terms = [];
            for (const f of regNode.fields || []) {
                const lo = Math.min(f.msb, f.lsb);
                const hi = Math.max(f.msb, f.lsb);
                const fw = hi - lo + 1;
                const fLocal = (1n << BigInt(fw)) - 1n;
                const fMask = fLocal << BigInt(lo);
                const fv = (valueBigInt >> BigInt(lo)) & fLocal;
                const fr = (f.hasReset && f.reset !== undefined) ? (BigInt(f.reset) & fLocal) : 0n;
                if (fv !== fr) {
                    mask |= fMask;
                    terms.push(`(0x${fv.toString(16).toUpperCase()}${suf} << ${lo})`);
                }
            }
            if (!mask) return `${wrFn}(${valHex}${suf}, BASE + ${addrHex});`;
            return `val = (${rdFn}(BASE + ${addrHex}) & ~0x${mask.toString(16).toUpperCase()}${suf}) | ${terms.join(" | ")};\n${wrFn}(val, BASE + ${addrHex});`;
        }
        return valHex;
    }

    function syncTraceBannerAndReg() {
        document.querySelector(".csr-snap-banner")?.remove();
        document.querySelector(".csr-shadow-toggle")?.remove();
        document.querySelectorAll(".csr-field-blame-pill").forEach(n => n.remove());

        const session = window.csrTraceSession;
        const title = byId("_Content.name");
        if (!session || !session.active || !title || typeof CurrentID !== "number") return;

        const curPath = RAL.get_path(CurrentID);
        const regView = activeReg && typeof session.getRegView === "function" ? session.getRegView(curPath) : null;

        // Top trace session banner
        const banner = el("div", "csr-snap-banner");
        const winLabel = session.source === "dump"
            ? "Static Dump Active"
            : session.atBaseline
                ? (session.windowA !== null ? `Trace Active · Baseline (before #${session.windowALine})` : "Trace Active · Baseline (Reset)")
                : session.windowA !== null
                    ? `Trace Active · #${session.windowALine} → #${session.windowBLine}${session.isolate ? " (Isolate)" : ""}`
                    : session.windowBLine
                        ? `Trace Active · #${session.windowBLine}`
                        : "Trace Active";
        banner.append(el("strong", "", winLabel));

        if (activeReg) {
            const allEvts = regView?.allEvents || regView?.events || [];
            if (allEvts.length) {
                const pills = el("div", "csr-snap-pills");
                const atBase = Boolean(session.atBaseline || !regView || regView.activeEventIdx < 0);
                const bPill = el("button", "csr-snap-pill" + (atBase ? " is-active" : ""), "Baseline");
                bPill.type = "button";
                bPill.onclick = () => session.jumpToBaseline?.();
                pills.append(bPill);
                allEvts.slice(-12).forEach(ev => {
                    const isAct = !atBase && ev.idx === regView.activeEventIdx;
                    const p = el("button", "csr-snap-pill" + (isAct ? " is-active" : ""), "#" + ev.line);
                    p.type = "button";
                    p.onclick = () => session.jumpToLine(ev.idx);
                    pills.append(p);
                });
                banner.append(pills);

                const curRef = atBase ? -1 : session.windowB;
                const prevEvt = [...allEvts].reverse().find(e => e.idx < curRef);
                const nextEvt = allEvts.find(e => e.idx > curRef);
                const prevBtn = el("button", "csr-wb-btn", "◀ Prev");
                prevBtn.type = "button"; prevBtn.disabled = !prevEvt;
                prevBtn.onclick = () => prevEvt && session.jumpToLine(prevEvt.idx);
                const nextBtn = el("button", "csr-wb-btn", "Next ▶");
                nextBtn.type = "button"; nextBtn.disabled = !nextEvt;
                nextBtn.onclick = () => nextEvt && session.jumpToLine(nextEvt.idx);
                banner.append(prevBtn, nextBtn);
            } else {
                banner.append(el("span", "csr-status-chip is-clean", "Untouched in window (at baseline)"));
            }

            const modes = ["baseline", "reset", "prev"];
            const modeLabels = { baseline: session.windowA !== null ? "vs A" : "vs Reset", reset: "vs Reset", prev: "vs Prev" };
            const cmpBtn = el("button", "csr-wb-btn", "Compare: " + (modeLabels[session.compareMode] || "vs A"));
            cmpBtn.type = "button";
            cmpBtn.onclick = () => {
                const nextMode = modes[(modes.indexOf(session.compareMode) + 1) % modes.length];
                session.setCompareMode?.(nextMode);
            };
            banner.append(cmpBtn);
        }

        const pinBtn = el("button", "csr-wb-btn" + (session.followMode === "pin" ? " is-primary" : ""), session.followMode === "pin" ? "📌 Pinned" : "📌 Pin");
        pinBtn.type = "button";
        pinBtn.onclick = () => session.setFollowMode?.(session.followMode === "pin" ? "follow" : "pin");
        banner.append(pinBtn);

        const exitBtn = el("button", "csr-wb-btn", "Exit Trace");
        exitBtn.type = "button";
        exitBtn.onclick = () => session.exit?.();
        banner.append(exitBtn);
        title.before(banner);

        if (!activeReg) return;

        // Shadow dual-state preview pill (Active vs Pending)
        if (regView?.pendingDirty) {
            const titleGroup = document.querySelector(".csr-layout-title-group");
            if (titleGroup) {
                const shWrap = el("div", "csr-shadow-toggle");
                const bAct = el("button", "csr-snap-pill" + (!previewPending ? " is-active" : ""), `Active: ${regView.activeHex}`);
                bAct.type = "button";
                bAct.onclick = () => { previewPending = false; syncTraceBannerAndReg(); };
                const bPend = el("button", "csr-snap-pill" + (previewPending ? " is-active" : ""), `Pending: ${regView.pendingHex} ⏳`);
                bPend.type = "button";
                bPend.onclick = () => { previewPending = true; syncTraceBannerAndReg(); };
                shWrap.append(bAct, bPend);
                titleGroup.append(shWrap);
            }
        } else {
            previewPending = false;
        }

        // Apply active/pending value & baseline diff without mutating PeakRDL's persisted RegValueRegistery
        const editor = byId("_RegValueTester");
        if (editor) {
            const digits = Math.max(1, Math.ceil(activeReg.width / 4));
            const rstHex = "0x" + activeReg.resetVal.toString(16).toUpperCase().padStart(digits, "0");
            const targetHex = regView
                ? ((regView.pendingDirty && previewPending) ? regView.pendingHex : regView.activeHex)
                : rstHex;
            const prevHex = regView
                ? (session.compareMode === "reset"
                    ? regView.resetHex
                    : session.compareMode === "prev"
                        ? regView.prevHex
                        : regView.baseHex)
                : rstHex;
            activeReg.lastDeltaBits = [];
            editor.value = targetHex;
            editor.classList.remove("invalid");
            if (typeof update_field_value_testers === "function") {
                suppressEditorHook = true;
                try {
                    update_field_value_testers();
                } finally {
                    suppressEditorHook = false;
                }
            }
            try { activeReg.lastVal = parseBigInt(prevHex); } catch (_) { activeReg.lastVal = activeReg.resetVal; }
            refreshBits(true);
        }

        // Field-level inline blame badges in Description column (cells[5])
        if (regView?.fieldBlame && regView.fieldBlame.size) {
            for (const meta of activeReg.fieldsMeta) {
                const bl = regView.fieldBlame.get(meta.name);
                if (!bl) continue;
                const descCell = meta.row.cells[5] || meta.row.cells[meta.row.cells.length - 1];
                if (!descCell) continue;
                const pill = el("button", "csr-field-blame-pill", `@ #${bl.lastLine} (${bl.count}x)`);
                pill.type = "button";
                pill.title = `Jump to line #${bl.lastLine}`;
                pill.onclick = ev => {
                    ev.stopPropagation();
                    if (bl.lastIdx !== undefined) session.jumpToLine(bl.lastIdx);
                };
                descCell.append(pill);
            }
        }
    }

    function syncTraceAddressTable() {
        const tbl = activeAddrTable;
        if (!tbl) return;
        const session = window.csrTraceSession;
        const heading = (tbl.closest(".csr-grid") || tbl).previousElementSibling;
        heading?.querySelector(".csr-addr-changed-filter")?.remove();
        tbl.querySelectorAll(".csr-trace-col").forEach(n => n.remove());
        for (let r = 1; r < tbl.rows.length; r++) tbl.rows[r].hidden = false;

        if (!session || !session.active || typeof session.getSummaryMap !== "function") return;
        const summary = session.getSummaryMap();
        const headRow = tbl.rows[0];
        if (!headRow) return;

        const thVal = el("th", "csr-trace-col", "Value (A → B)");
        const thWr = el("th", "csr-trace-col", "W/R");
        headRow.append(thVal, thWr);

        const curBase = typeof CurrentID === "number" ? RAL.get_path(CurrentID) : "";
        const applyRowFilter = () => {
            for (let r = 1; r < tbl.rows.length; r++) {
                const row = tbl.rows[r];
                if (!addrChangedOnly) { row.hidden = false; continue; }
                row.hidden = row.dataset.csrTraceChanged !== "1";
            }
        };

        if (heading) {
            const lbl = el("label", "csr-addr-changed-filter");
            const chk = document.createElement("input");
            chk.type = "checkbox";
            chk.checked = addrChangedOnly;
            chk.onchange = () => { addrChangedOnly = chk.checked; applyRowFilter(); };
            lbl.append(chk, document.createTextNode(" Changed only"));
            heading.append(lbl);
        }

        for (let r = 1; r < tbl.rows.length; r++) {
            const row = tbl.rows[r];
            const tdVal = el("td", "csr-trace-col csr-wb-mono", "–");
            const tdWr = el("td", "csr-trace-col csr-wb-mono", "–");
            row.dataset.csrTraceChanged = "0";
            if (!row.classList.contains("reserved-addr")) {
                const a = row.querySelector("a[data-id], a[data-csr-id]");
                let fullPath = "";
                if (a?.href) {
                    try { fullPath = new URL(a.href, window.location.href).searchParams.get("p") || ""; } catch (_) {}
                }
                if (!fullPath) {
                    const rel = a?.textContent?.trim() || "";
                    fullPath = curBase ? `${curBase}.${rel}` : rel;
                }
                const info = summary.get(fullPath);
                if (info) {
                    tdVal.textContent = info.changed ? `${info.baseHex} → ${info.endHex}` : info.endHex;
                    tdWr.textContent = `${info.writes}/${info.reads}` + (info.pulses ? ` ⚡${info.pulses}` : "");
                    if (info.changed) {
                        tdVal.classList.add("is-changed");
                        row.dataset.csrTraceChanged = "1";
                    }
                } else if (fullPath) {
                    const dotPrefix = fullPath + ".";
                    const brkPrefix = fullPath + "[";
                    let chg = 0, w = 0, rd = 0, pls = 0, err = false;
                    for (const [sp, sinfo] of summary.entries()) {
                        if (!sp.startsWith(dotPrefix) && !sp.startsWith(brkPrefix)) continue;
                        if (sinfo.changed) chg++;
                        w += sinfo.writes || 0;
                        rd += sinfo.reads || 0;
                        pls += sinfo.pulses || 0;
                        if (sinfo.hasError) err = true;
                    }
                    if (chg || w || rd || pls || err) {
                        tdVal.textContent = chg ? `${chg} changed` : "touched";
                        tdWr.textContent = `${w}/${rd}` + (pls ? ` ⚡${pls}` : "") + (err ? " !" : "");
                        if (chg) {
                            tdVal.classList.add("is-changed");
                            row.dataset.csrTraceChanged = "1";
                        }
                    }
                }
            }
            row.append(tdVal, tdWr);
        }
        applyRowFilter();
    }

    function enhanceSidebarChrome() {
        const strip = document.querySelector("#_SBTitlebar .sb-button-strip");
        if (!strip || strip.dataset.csrEnhanced) return;
        strip.dataset.csrEnhanced = "1";

        const collapseBtn = strip.querySelector(".collapse-button");
        if (collapseBtn && typeof Sidebar.expand_all === "function") {
            const expandBtn = el("button", "expand-button no-stretchy", "");
            expandBtn.type = "button";
            expandBtn.title = "Expand All";
            expandBtn.setAttribute("aria-label", "Expand All");
            expandBtn.onclick = () => Sidebar.expand_all();
            collapseBtn.after(expandBtn);
        }

        const searchBtn = byId("_SBSearchButton");
        if (searchBtn) {
            searchBtn.title = "Search (/)";
            searchBtn.setAttribute("aria-label", "Search (press /)");
        }
    }

    function updateDiffStatus(justChanged, diffReset, reservedSet, isInvalid, anyFieldHasReset, nonZeroNoReset) {
        if (!activeReg?.statusEl) return;
        const box = activeReg.statusEl;
        box.replaceChildren();

        if (isInvalid) {
            box.append(el("span", "csr-status-chip is-error", "Invalid hex/number value"));
            return;
        }

        if (justChanged.length) {
            box.append(el("span", "csr-status-chip is-delta", "Changed: " + formatBitRanges(justChanged)));
        }

        if (!anyFieldHasReset) {
            box.append(el("span", "csr-status-chip is-clean", "No reset defined"));
            if (nonZeroNoReset.length) {
                box.append(el("span", "csr-status-chip is-modified", "Non-zero: " + formatBitRanges(nonZeroNoReset)));
            }
        } else {
            if (diffReset.length) {
                const label = diffReset.length === 1
                    ? "1 bit differs from reset: " + formatBitRanges(diffReset)
                    : diffReset.length + " bits differ from reset: " + formatBitRanges(diffReset);
                box.append(el("span", "csr-status-chip is-modified", label));
            }
            if (nonZeroNoReset.length) {
                box.append(el("span", "csr-status-chip is-modified", "Non-zero: " + formatBitRanges(nonZeroNoReset)));
            }
            if (!diffReset.length && !nonZeroNoReset.length) {
                box.append(el("span", "csr-status-chip is-clean", "Matches reset value"));
            }
        }

        if (reservedSet.length) {
            box.append(el("span", "csr-status-chip is-warn", "Reserved bits set: " + formatBitRanges(reservedSet)));
        }
    }

    function refreshBits(trackDelta = true) {
        if (!activeReg) return;
        const editor = byId("_RegValueTester");
        if (!editor) return;
        if (editor.classList.contains("invalid")) {
            updateDiffStatus([], [], [], true, true, []);
            return;
        }

        let currentVal;
        try {
            currentVal = parseBigInt(editor.value);
        } catch (_) {
            updateDiffStatus([], [], [], true, true, []);
            return;
        }

        const {width, owners, fieldsMeta, resetVal} = activeReg;
        const anyFieldHasReset = fieldsMeta.some(m => m.hasReset);
        const prevVal = activeReg.lastVal;
        const hasDelta = trackDelta && prevVal !== null && currentVal !== prevVal;
        const deltaMask = hasDelta ? (currentVal ^ prevVal) : 0n;

        const justChanged = [];
        const diffReset = [];
        const nonZeroNoReset = [];
        const reservedSet = [];

        for (let n = width - 1; n >= 0; n--) {
            const bitEl = activeReg.bitEls.get(n);
            const high = (currentVal >> BigInt(n)) & 1n;
            const owner = owners.get(n);
            if (!owner) {
                if (bitEl) {
                    const isSet = high === 1n;
                    bitEl.textContent = isSet ? "1" : "–";
                    bitEl.classList.toggle("is-reserved-set", isSet);
                    if (isSet) reservedSet.push(n);
                    if (hasDelta) {
                        const flipped = ((deltaMask >> BigInt(n)) & 1n) === 1n;
                        bitEl.classList.toggle("just-changed", flipped);
                    } else {
                        bitEl.classList.remove("just-changed");
                    }
                }
                continue;
            }

            const isMod = owner.resetBit !== null && high !== owner.resetBit;
            const isNonZeroNoReset = owner.resetBit === null && high === 1n;
            if (isMod) diffReset.push(n);
            if (isNonZeroNoReset) nonZeroNoReset.push(n);

            if (bitEl) {
                bitEl.textContent = high.toString();
                bitEl.classList.toggle("high", high === 1n);
                bitEl.classList.toggle("is-modified", isMod || isNonZeroNoReset);
                if (hasDelta) {
                    const flipped = ((deltaMask >> BigInt(n)) & 1n) === 1n;
                    bitEl.classList.toggle("just-changed", flipped);
                    if (flipped) {
                        justChanged.push(n);
                        bitEl.classList.remove("csr-flash");
                        void bitEl.offsetWidth;
                        bitEl.classList.add("csr-flash");
                    }
                } else {
                    bitEl.classList.remove("just-changed");
                }
            }
        }

        // Keep previously recorded just-changed list visible when unrelated UI refreshes occur
        if (!hasDelta && activeReg.lastDeltaBits && currentVal !== resetVal) {
            justChanged.push(...activeReg.lastDeltaBits);
        } else if (hasDelta) {
            activeReg.lastDeltaBits = [...justChanged];
        } else {
            activeReg.lastDeltaBits = [];
        }

        // Sync modified/changed state on field table rows and span headers
        for (const meta of fieldsMeta) {
            const mask = (1n << BigInt(meta.msb - meta.lsb + 1)) - 1n;
            const curField = (currentVal >> BigInt(meta.lsb)) & mask;
            const fieldMod = meta.hasReset ? (curField !== meta.reset) : (curField !== 0n);
            meta.row.classList.toggle("csr-row-modified", fieldMod);
            if (hasDelta) {
                const fieldChanged = ((deltaMask >> BigInt(meta.lsb)) & mask) !== 0n;
                meta.row.classList.toggle("csr-row-changed", fieldChanged);
                for (const sp of meta.spanEls) {
                    sp.classList.toggle("just-changed", fieldChanged);
                }
            } else {
                meta.row.classList.remove("csr-row-changed");
                for (const sp of meta.spanEls) {
                    sp.classList.remove("just-changed");
                }
            }
            for (const sp of meta.spanEls) {
                sp.classList.toggle("is-modified", fieldMod);
            }
        }

        updateDiffStatus(justChanged, diffReset, reservedSet, false, anyFieldHasReset, nonZeroNoReset);
        activeReg.lastVal = currentVal;
        updateFilterEmptyState();
    }

    function updateFilterEmptyState() {
        if (!activeReg) return;
        const {table, emptyFilterRow} = activeReg;
        if (!emptyFilterRow) return;
        if (!table.classList.contains("filter-modified")) {
            emptyFilterRow.hidden = true;
            return;
        }
        const anyMod = Boolean(table.querySelector("tr.csr-row-modified"));
        emptyFilterRow.hidden = anyMod;
    }

    function toggleBit(bitIndex, fieldName) {
        const editor = byId("_RegValueTester");
        if (!editor) return;
        let currentVal = 0n;
        try {
            currentVal = parseBigInt(editor.value);
        } catch (_) {
            return;
        }
        const nextVal = currentVal ^ (1n << BigInt(bitIndex));
        editor.value = "0x" + nextVal.toString(16).toUpperCase();
        editor.classList.remove("invalid");
        onEncodedRegInput(editor);
        if (fieldName) selectField(fieldName, bitIndex, false);
    }

    function selectField(fieldName, clickedBit, shouldScroll) {
        if (!activeReg) return;
        const {table, fieldsByName, bitEls} = activeReg;
        const target = fieldsByName.get(fieldName);
        if (!target) return;

        for (const row of table.rows) {
            row.classList.toggle("csr-focus", row === target.row);
        }
        for (const meta of fieldsByName.values()) {
            const active = meta.name === fieldName;
            for (const sp of meta.spanEls) sp.classList.toggle("is-selected", active);
        }
        for (const [n, bitEl] of bitEls.entries()) {
            const sameField = bitEl.dataset.field === fieldName;
            bitEl.classList.toggle("is-selected", sameField);
            bitEl.classList.toggle("is-active-bit", clickedBit !== null && n === clickedBit);
        }

        if (shouldScroll) {
            target.row.scrollIntoView({
                behavior: reducedMotion() ? "auto" : "smooth",
                block: "nearest",
            });
        } else if (clickedBit === null) {
            const firstBit = bitEls.get(target.lsb);
            firstBit?.scrollIntoView({behavior: "auto", inline: "nearest", block: "nearest"});
        }
    }

    function buildInlineSummary(field, row) {
        const nameCell = row.cells[5];
        const origName = nameCell.textContent.trim();
        const descContainer = byId("_Content." + field.name + ".desc");

        const hasCustomTitle = Boolean(origName && origName !== "-" && origName !== field.name);
        const firstPara = descContainer?.querySelector(":scope > p");
        const firstListItem = !firstPara ? descContainer?.querySelector(":scope > ul > li, :scope > ol > li") : null;
        const summarySrc = firstPara || firstListItem;
        const enumTable = descContainer?.querySelector(":scope > table");
        const extraBlocks = descContainer
            ? Array.from(descContainer.children).filter(child => child !== firstPara).length
            : 0;

        if (!hasCustomTitle && !summarySrc && !enumTable) {
            nameCell.replaceChildren(el("span", "csr-muted", "-"));
            return;
        }

        nameCell.replaceChildren();
        const wrap = el("div", "csr-field-desc");

        if (hasCustomTitle) {
            wrap.append(el("div", "csr-field-title", origName));
        }

        if (summarySrc) {
            const summary = el("div", "csr-summary");
            for (const child of summarySrc.childNodes) {
                if (child.nodeType === Node.ELEMENT_NODE && (child.tagName === "UL" || child.tagName === "OL")) {
                    continue;
                }
                summary.append(child.cloneNode(true));
            }
            wrap.append(summary);
        }

        if (enumTable || extraBlocks > 0) {
            const link = el("a", "csr-detail-link");
            link.href = "#" + field.name + ".desc";
            if (enumTable) {
                const enumHeading = enumTable.querySelector("th")?.textContent?.trim();
                link.textContent = enumHeading ? enumHeading + " ↓" : "Enum & details ↓";
            } else {
                link.textContent = "Full details ↓";
            }
            wrap.append(link);
        }

        nameCell.append(wrap);
    }

    function enhanceFieldDescriptions(fieldsMeta) {
        for (const meta of fieldsMeta) {
            const h3 = byId(meta.name + ".desc");
            if (!h3) continue;
            h3.classList.add("csr-desc-heading", meta.color);

            const bitLabel = meta.msb === meta.lsb
                ? "[" + meta.lsb + "]"
                : "[" + meta.msb + ":" + meta.lsb + "]";
            const metaChip = el("span", "csr-desc-meta", bitLabel + (meta.accessText ? " · " + meta.accessText : ""));
            const anchor = h3.querySelector(".headerlink");
            if (anchor) anchor.before(metaChip);
            else h3.append(metaChip);

            const descDiv = byId("_Content." + meta.name + ".desc");
            if (descDiv) {
                descDiv.classList.add("csr-desc-body");
                for (const tbl of descDiv.querySelectorAll(":scope > table")) {
                    if (tbl.parentElement.classList.contains("csr-enum-wrap")) continue;
                    const wrap = el("div", "csr-enum-wrap");
                    tbl.before(wrap);
                    wrap.append(tbl);
                }
            }
        }
    }

    function buildBitmap(panel, width, owners, fieldsByName) {
        const bitmap = el("div", "csr-bitmap");
        const bitEls = new Map();
        const rowSize = Math.min(width, 32);

        for (let rowHigh = width - 1; rowHigh >= 0; rowHigh -= rowSize) {
            const rowLow = Math.max(0, rowHigh - rowSize + 1);
            const cols = rowHigh - rowLow + 1;
            const rowBox = el("div", "csr-bitrow");
            rowBox.style.setProperty("--cols", cols);

            // 1. Bit index ruler
            const ruler = el("div", "csr-ruler");
            for (let n = rowHigh; n >= rowLow; n--) {
                const idx = el("span", "csr-index", String(n));
                if (n % 8 === 0 || n % 8 === 7 || n === rowHigh || n === rowLow) {
                    idx.classList.add("is-byte-edge");
                }
                if (n !== rowLow && n % 8 === 0) idx.classList.add("byte-sep");
                else if (n !== rowLow && n % 4 === 0) idx.classList.add("nibble-sep");
                ruler.append(idx);
            }

            // 2. Contiguous field span track
            const spans = el("div", "csr-spans");
            let cursor = rowHigh;
            while (cursor >= rowLow) {
                const owner = owners.get(cursor);
                let segLow = cursor;
                while (segLow - 1 >= rowLow) {
                    const nextOwner = owners.get(segLow - 1);
                    if ((owner && nextOwner && owner.name === nextOwner.name) || (!owner && !nextOwner)) {
                        segLow--;
                    } else {
                        break;
                    }
                }
                const startCol = (rowHigh - cursor) + 1;
                const spanLen = cursor - segLow + 1;

                if (owner) {
                    const btn = el("button", "csr-span " + owner.color);
                    btn.type = "button";
                    btn.style.gridColumn = startCol + " / span " + spanLen;
                    btn.dataset.field = owner.name;
                    btn.dataset.span = String(spanLen);
                    const rangeText = owner.msb === owner.lsb
                        ? "[" + owner.lsb + "]"
                        : "[" + owner.msb + ":" + owner.lsb + "]";
                    const maskText = formatMaskHex(owner.msb, owner.lsb, width);
                    btn.title = owner.name + " " + rangeText + (owner.accessText ? " (" + owner.accessText + ")" : "") + " · Mask: " + maskText;
                    const nameEl = el("span", "csr-span-name", owner.name);
                    btn.append(nameEl);
                    if (spanLen >= 5) {
                        btn.append(el("span", "csr-span-bits", rangeText));
                    }
                    btn.onclick = () => selectField(owner.name, null, true);
                    spans.append(btn);
                    fieldsByName.get(owner.name).spanEls.push(btn);
                } else {
                    const rsvd = el("span", "csr-span is-reserved");
                    rsvd.style.gridColumn = startCol + " / span " + spanLen;
                    const rRange = cursor === segLow ? "[" + cursor + "]" : "[" + cursor + ":" + segLow + "]";
                    rsvd.title = "Reserved " + rRange;
                    if (spanLen >= 2) rsvd.textContent = "RSVD";
                    spans.append(rsvd);
                }
                cursor = segLow - 1;
            }

            // 3. Individual live bit buttons
            const bitsRow = el("div", "csr-bits");
            for (let n = rowHigh; n >= rowLow; n--) {
                const owner = owners.get(n);
                let cell;
                if (owner) {
                    cell = el("button", "csr-bit " + owner.color, "0");
                    cell.type = "button";
                    cell.dataset.bit = String(n);
                    cell.dataset.field = owner.name;
                    const rText = owner.msb === owner.lsb ? "[" + owner.lsb + "]" : "[" + owner.msb + ":" + owner.lsb + "]";
                    const rstText = owner.resetBit === null ? "— (none)" : owner.resetBit.toString();
                    const maskText = formatMaskHex(owner.msb, owner.lsb, width);
                    cell.title = "Bit " + n + " · " + owner.name + " " + rText + " · Reset: " + rstText + " · Mask: " + maskText + " (click to flip)";
                    cell.setAttribute("aria-label", "Bit " + n + ", field " + owner.name + ", click to toggle");
                    cell.onclick = () => toggleBit(n, owner.name);
                } else {
                    cell = el("span", "csr-bit is-reserved", "–");
                    cell.dataset.bit = String(n);
                    cell.title = "Bit " + n + " · Reserved";
                }
                if (n !== rowLow && n % 8 === 0) cell.classList.add("byte-sep");
                else if (n !== rowLow && n % 4 === 0) cell.classList.add("nibble-sep");
                bitsRow.append(cell);
                bitEls.set(n, cell);
            }

            rowBox.append(ruler, spans, bitsRow);
            bitmap.append(rowBox);
        }

        panel.append(bitmap);
        return bitEls;
    }

    function decorateRegisterPage(table, node) {
        const width = Number(node.regwidth || (node.size * 8n));
        table.classList.add("csr-fields-table");
        const heading = table.previousElementSibling;
        let fieldsHeadBar = null;
        if (heading) {
            heading.textContent = "Fields";
            fieldsHeadBar = el("div", "csr-section-head");
            heading.before(fieldsHeadBar);
            fieldsHeadBar.append(heading);
            const filterLabel = el("label", "csr-filter-toggle");
            const filterCb = document.createElement("input");
            filterCb.type = "checkbox";
            filterCb.className = "csr-mod-only";
            filterCb.onchange = () => {
                table.classList.toggle("filter-modified", filterCb.checked);
                updateFilterEmptyState();
            };
            filterLabel.append(filterCb, document.createTextNode("Modified only"));
            fieldsHeadBar.append(filterLabel);
        }
        if (table.rows[0]?.cells[5]) table.rows[0].cells[5].textContent = "Description";

        // Format reserved field rows cleanly
        for (const rsvd of table.querySelectorAll("tr.reserved-field")) {
            if (rsvd.cells[1]?.textContent.trim() === "-") {
                rsvd.cells[1].replaceChildren(el("span", "csr-reserved-label", "Reserved"));
            }
            if (rsvd.cells[5]?.textContent.trim() === "-") {
                rsvd.cells[5].replaceChildren(el("span", "csr-muted", "-"));
            }
        }

        // Order fields matching the rendered table (MSB-first)
        const fieldByName = new Map(node.fields.map(f => [f.name, f]));
        const orderedFields = [];
        for (let r = 1; r < table.rows.length; r++) {
            const row = table.rows[r];
            if (row.id && fieldByName.has(row.id)) {
                orderedFields.push({field: fieldByName.get(row.id), row});
            }
        }
        // Fallback if any field row wasn't matched by row.id
        for (const field of node.fields) {
            if (!orderedFields.some(x => x.field === field)) {
                const input = byId("_FieldValueTester" + field.name);
                if (input) orderedFields.push({field, row: input.closest("tr")});
            }
        }

        const owners = new Map();
        const fieldsMeta = [];
        const fieldsByName = new Map();
        let resetVal = 0n;

        orderedFields.forEach(({field, row}, index) => {
            const color = "tone-" + (index % 6);
            row.classList.add(color);

            // Normalize reset hex casing in column 3
            if (row.cells[3] && !row.cells[3].querySelector("a")) {
                row.cells[3].textContent = hexUpper(row.cells[3].textContent);
            }

            // Style access semantic pills in column 2
            const accessTokens = [];
            for (const span of row.cells[2].querySelectorAll("span")) {
                const tok = span.textContent.trim();
                span.classList.add("csr-access");
                span.dataset.access = tok;
                accessTokens.push(tok);
            }
            const accessText = accessTokens.join(", ");

            // Inject inline description + optional jump link to enum/full details
            buildInlineSummary(field, row);

            const lsb = Math.min(field.lsb, field.msb);
            const msb = Math.max(field.lsb, field.msb);
            const mask = (1n << BigInt(msb - lsb + 1)) - 1n;
            const hasReset = field.hasReset !== false && field.reset !== null && field.reset !== undefined;
            const fieldReset = hasReset ? (BigInt(field.reset) & mask) : 0n;
            if (hasReset) resetVal |= fieldReset << BigInt(lsb);

            const meta = {
                name: field.name,
                lsb,
                msb,
                reset: fieldReset,
                hasReset,
                row,
                color,
                accessText,
                spanEls: [],
            };
            fieldsMeta.push(meta);
            fieldsByName.set(field.name, meta);

            if (width <= 256) {
                for (let n = lsb; n <= msb; n++) {
                    const resetBit = hasReset ? ((fieldReset >> BigInt(n - lsb)) & 1n) : null;
                    owners.set(n, {
                        name: field.name,
                        row,
                        color,
                        lsb,
                        msb,
                        resetBit,
                        accessText,
                    });
                }
            }

            // Clicking a table row highlights its bits in the bitmap
            row.addEventListener("click", ev => {
                if (ev.target.closest("a, button, input, select, label")) return;
                selectField(field.name, null, false);
            });
        });

        enhanceFieldDescriptions(fieldsMeta);

        // Reparent PeakRDL's register value editor into the Bit Layout panel
        const editorInput = byId("_RegValueTester");
        const editorWrap = editorInput.closest("p");
        editorWrap.className = "csr-editor";
        const editorLabel = editorWrap.querySelector("label");
        if (editorLabel) {
            for (const child of Array.from(editorLabel.childNodes)) {
                if (child.nodeType === Node.TEXT_NODE && child.textContent.includes("Encoded Register Value")) {
                    child.textContent = "Test value ";
                }
            }
        }
        const resetBtn = editorWrap.querySelector(".reset-button");
        if (resetBtn) {
            resetBtn.classList.add("csr-action-btn");
            resetBtn.textContent = "Reset";
        }
        const copyBtn = el("button", "csr-action-btn csr-copy-btn", "Copy");
        copyBtn.type = "button";
        copyBtn.title = "Copy test value / snippet";
        const snipSel = el("select", "csr-snippet-select");
        snipSel.title = "Copy snippet format";
        snipSel.innerHTML = [
            '<option value="hex">Hex</option>',
            '<option value="crmw">C RMW</option>',
            '<option value="devmem">devmem</option>',
            '<option value="mwl">U-Boot mw.l</option>',
            '<option value="mwr">JTAG mwr</option>',
        ].join("");
        copyBtn.onclick = () => {
            let curV = 0n;
            try { curV = parseBigInt(editorInput.value); } catch (_) { curV = 0n; }
            copyText(formatSnippet(snipSel.value, node, width, curV), copyBtn);
        };
        editorWrap.append(snipSel, copyBtn);

        editorInput.addEventListener("input", () => {
            if (editorInput.classList.contains("invalid")) {
                updateDiffStatus([], [], [], true, true, []);
            }
        });

        const statusEl = el("div", "csr-diff-status");
        statusEl.setAttribute("aria-live", "polite");

        let bitEls = new Map();
        let panel = null;
        if (width <= 256) {
            panel = el("section", "csr-layout");
            const head = el("div", "csr-layout-head");
            const titleGroup = el("div", "csr-layout-title-group");
            const title = el("h2", "csr-layout-title", "Bit layout");
            const metaText = width + " bits · " + fieldsMeta.length + (fieldsMeta.length === 1 ? " field" : " fields");
            titleGroup.append(title, el("span", "csr-layout-meta", metaText));
            head.append(titleGroup, editorWrap);
            panel.append(head);

            bitEls = buildBitmap(panel, width, owners, fieldsByName);

            const foot = el("div", "csr-layout-foot");
            const legend = el("div", "csr-legend");
            const anyReset = fieldsMeta.some(m => m.hasReset);
            legend.append(
                el("span", "csr-legend-item is-delta", "Changed now"),
                el("span", "csr-legend-item is-modified", anyReset ? "Differs from reset" : "Non-zero"),
                el("span", "csr-legend-hint", "Click field bar to locate · Click bit to flip")
            );
            foot.append(statusEl, legend);
            panel.append(foot);
            (fieldsHeadBar || heading).before(panel);
        } else {
            editorWrap.append(statusEl);
        }

        const emptyFilterRow = document.createElement("tr");
        emptyFilterRow.className = "csr-empty-filter";
        emptyFilterRow.hidden = true;
        const emptyCell = emptyFilterRow.insertCell();
        emptyCell.colSpan = table.rows[0]?.cells.length || 7;
        emptyCell.textContent = fieldsMeta.some(m => m.hasReset)
            ? "No fields differ from reset value."
            : "No non-zero fields.";
        (table.tBodies[0] || table).append(emptyFilterRow);

        activeReg = {
            width,
            table,
            owners,
            fieldsMeta,
            fieldsByName,
            bitEls,
            statusEl,
            emptyFilterRow,
            resetVal,
            lastVal: null,
            lastDeltaBits: [],
        };
        refreshBits(false);
        syncTraceBannerAndReg();

        // On narrow screens where the bitmap scrolls horizontally, reveal the lowest defined bit initially.
        const bitmapEl = panel?.querySelector(".csr-bitmap");
        if (bitmapEl && bitmapEl.scrollWidth > bitmapEl.clientWidth && fieldsMeta.length) {
            const minLsb = Math.min(...fieldsMeta.map(f => f.lsb));
            bitEls.get(minLsb)?.scrollIntoView({behavior: "auto", inline: "end", block: "nearest"});
        }
    }

    function decorateAddressTable(table) {
        table.classList.add("csr-addr-table");
        const heading = table.previousElementSibling;
        if (heading) heading.textContent = "Address map";
        const head = table.rows[0];
        if (head && head.cells.length >= 2) {
            head.cells[head.cells.length - 2].textContent = "Description";
        }

        for (let r = 1; r < table.rows.length; r++) {
            const row = table.rows[r];
            if (row.classList.contains("reserved-addr")) {
                const idCellIdx = head.cells.length - 3;
                const descCellIdx = head.cells.length - 2;
                if (row.cells[idCellIdx]) {
                    row.cells[idCellIdx].replaceChildren(el("span", "csr-reserved-label", "Reserved"));
                }
                if (row.cells[descCellIdx]) {
                    row.cells[descCellIdx].replaceChildren(el("span", "csr-muted", "-"));
                }
                continue;
            }
            const a = row.querySelector("a[data-id], a[data-csr-id]");
            if (!a) continue;
            const item = RAL.get_node(Number(a.dataset.csrId ?? a.dataset.id));
            const cell = row.cells[row.cells.length - 2];
            const raw = cell.textContent.trim();

            if (item.summary) {
                if (raw && raw !== "-" && raw !== item.name && raw !== item.summary) {
                    cell.replaceChildren(
                        el("span", "csr-desc-title", raw),
                        el("span", "csr-desc-sep", " · "),
                        el("span", "csr-desc-text", item.summary)
                    );
                } else {
                    cell.textContent = item.summary;
                }
            } else if (raw === "-" || raw === item.name) {
                cell.replaceChildren(el("span", "csr-muted", "-"));
            }

            a.classList.add("csr-identifier");
            if (item.kind && item.kind !== "Register") {
                const tag = el("span", "csr-type", item.kind);
                tag.dataset.kind = item.kind;
                a.after(tag);
            }
        }
    }

    function decorateNodeInfo(panel) {
        const dl = panel.querySelector(":scope > dl.node-info");
        if (!dl) return;
        for (const dd of dl.querySelectorAll("dd.address")) {
            if (dd.id === "_AbsAddr") {
                const first = dd.firstChild;
                if (first && first.nodeType === Node.TEXT_NODE) {
                    first.textContent = hexUpper(first.textContent);
                }
                const infoBtn = dd.querySelector("div");
                if (infoBtn) {
                    infoBtn.title = "Toggle address breakdown";
                    infoBtn.setAttribute("role", "button");
                    infoBtn.setAttribute("tabindex", "0");
                    infoBtn.setAttribute("aria-label", "Toggle address breakdown");
                    infoBtn.onkeydown = ev => {
                        if (ev.key === "Enter" || ev.key === " ") {
                            ev.preventDefault();
                            onClickAbsAddrDetailsInfo();
                        }
                    };
                }
                if (!dd.querySelector(".csr-copy-addr")) {
                    const cp = el("button", "csr-copy-addr copy-button", "");
                    cp.type = "button";
                    cp.title = "Copy absolute address";
                    cp.setAttribute("aria-label", "Copy absolute address");
                    cp.onclick = ev => {
                        ev.stopPropagation();
                        const addrStr = dd.firstChild?.textContent?.trim() || "";
                        copyText(addrStr, cp);
                    };
                    dd.append(cp);
                }
            } else {
                dd.textContent = hexUpper(dd.textContent);
            }
        }
        // Uppercase stride hex too
        for (const dd of dl.querySelectorAll("dd")) {
            const t = dd.textContent.trim();
            if (/^\+0x[0-9a-f]+$/i.test(t)) {
                dd.textContent = "+0x" + t.slice(3).toUpperCase();
            }
        }
        // Group each dt/dd pair into a clean flex item so label-value spacing never collapses on mobile.
        const children = Array.from(dl.children);
        for (let i = 0; i < children.length; i++) {
            if (children[i].tagName === "DT" && children[i + 1]?.tagName === "DD") {
                const pair = el("div", "csr-kv");
                children[i].before(pair);
                pair.append(children[i], children[i + 1]);
                i++;
            }
        }
    }

    function decoratePage() {
        activeReg = null;
        activeAddrTable = null;
        previewPending = false;
        const node = RAL.get_node(CurrentID);
        const panel = byId("_ContentContainer")?.firstElementChild;
        const title = byId("_Content.name");
        if (!panel || !title) return;

        title.append(el("span", "csr-kind", node.kind));
        const desc = byId("_Content.desc");
        if (desc?.previousElementSibling?.tagName === "H2") {
            desc.previousElementSibling.hidden = true;
            title.after(desc);
        }

        decorateNodeInfo(panel);

        const tables = Array.from(panel.querySelectorAll(":scope > table"));
        if (!tables.length) {
            syncTraceBannerAndReg();
            return;
        }

        let primaryTable = null;
        if (node.fields && node.fields.length && byId("_RegValueTester")) {
            primaryTable = byId("_FieldValueTester" + node.fields[0].name)?.closest("table") || tables[tables.length - 1];
            decorateRegisterPage(primaryTable, node);
        } else {
            primaryTable = tables.find(t => t.querySelector("a[data-id], a[data-csr-id]")) || null;
            if (primaryTable) {
                activeAddrTable = primaryTable;
                decorateAddressTable(primaryTable);
                syncTraceAddressTable();
            }
            syncTraceBannerAndReg();
        }

        for (const t of tables) {
            if (t.parentElement.classList.contains("csr-grid")) continue;
            const wrap = el("div", "csr-grid");
            t.before(wrap);
            wrap.append(t);
        }
    }

    const prevPageLoad = userHooks.onPageLoad;
    userHooks.onPageLoad = () => {
        prevPageLoad?.();
        enhanceSidebarChrome();
    };

    const prevContentLoad = userHooks.onContentLoad;
    userHooks.onContentLoad = () => {
        prevContentLoad?.();
        decoratePage();
    };

    const prevAddressUpdate = userHooks.onAddressUpdate;
    userHooks.onAddressUpdate = () => {
        prevAddressUpdate?.();
        const panel = byId("_ContentContainer")?.firstElementChild;
        if (panel) decorateNodeInfo(panel);
        syncTraceBannerAndReg();
        syncTraceAddressTable();
    };

    userHooks.onRegValueEditorChange = () => {
        if (!suppressEditorHook) refreshBits(true);
    };
})();
