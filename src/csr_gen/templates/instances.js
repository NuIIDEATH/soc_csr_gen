// PeakRDL stores one shared node per array definition. Keep the full instance
// path on each link so browsing one channel cannot change another channel's URL.
(() => {
    const hex = value => "0x" + value.toString(16).toUpperCase();
    const limit = 2048;

    function* instances(ids, parent, base) {
        for (const id of ids) {
            const node = RAL.get_node(id);
            const dims = node.dims || [];
            const count = dims.reduce((n, d) => n * d, 1);
            for (let i = 0; i < count; i++) {
                let index = i, suffix = "";
                for (let d = dims.length - 1; d >= 0; d--) {
                    suffix = "[" + (index % dims[d]) + "]" + suffix;
                    index = Math.floor(index / dims[d]);
                }
                const name = node.name + suffix;
                const path = parent ? parent + "." + name : name;
                const address = base + node.offset + BigInt(i) * (node.stride || 0n);
                yield {id, node, name, path, address};
            }
        }
    }

    function link(path, label) {
        const a = document.createElement("a");
        a.href = "?p=" + encodeURIComponent(path);
        a.textContent = label;
        a.onclick = event => {
            if (event.ctrlKey || event.metaKey || event.shiftKey) return;
            event.preventDefault();
            close_search();
            Sidebar.hide();
            load_page_via_path(path);
        };
        return a;
    }

    // Leave the original lazy sidebar in place for very large address spaces.
    const tree = new Map();
    let fullTreeReady = false;
    let savedLazyNodes = null;
    let savedLazySidebarFns = null;
    let sparseActive = false;

    function branch(ids, parent, base, depth = 0) {
        const container = document.createElement("div");
        container.className = "node-children";
        for (const {node, name, path, address} of instances(ids, parent, base)) {
            if (tree.size >= limit) return null;
            const row = document.createElement("div");
            row.className = "node";
            row.dataset.depth = String(depth);
            if (node.kind) row.dataset.kind = node.kind;
            tree.set(path, row);

            const icon = document.createElement("button");
            icon.type = "button";
            icon.className = "node-icon";

            const a = link(path, "");
            a.className = "node-link";
            a.title = path + " (" + hex(address) + ")";
            const label = document.createElement("span");
            label.className = "csr-node-name";
            label.textContent = name;
            const addr = document.createElement("span");
            addr.className = "csr-address";
            addr.textContent = hex(address);
            a.append(label, addr);

            row.append(icon, a);
            container.append(row);

            if (!node.children.length) {
                row.classList.add("leaf");
                icon.tabIndex = -1;
                icon.setAttribute("aria-hidden", "true");
                continue;
            }
            const children = branch(node.children, path, address, depth + 1);
            if (!children) return null;
            container.append(children);
            row.setOpen = open => {
                row.classList.toggle("open", open);
                row.classList.toggle("closed", !open);
                icon.setAttribute("aria-expanded", open ? "true" : "false");
                icon.title = open ? "Collapse " + name : "Expand " + name;
                children.style.display = open ? "" : "none";
            };
            row.setOpen(true);
            icon.onclick = event => {
                event.stopPropagation();
                row.setOpen(row.classList.contains("closed"));
            };
        }
        return container;
    }

    userHooks.onPageLoad = () => {
        const root = branch(RootNodeIds, "", 0n, 0);
        if (!root) {
            tree.clear();
            return;
        }
        // Smart default expansion: expand all for small IP blocks (<= 60 nodes),
        // collapse below top level for large SoC maps so navigation stays scannable.
        if (tree.size > 60) {
            tree.forEach(row => row.setOpen?.(Number(row.dataset.depth) === 0));
        }
        document.getElementById("_SBTree").replaceChildren(...root.children);
        let selected;
        Sidebar.expand_to_id = id => {
            for (const ancestor of RAL.get_ids_in_path(id)) {
                tree.get(RAL.get_path(ancestor))?.setOpen?.(true);
            }
        };
        Sidebar.select_node = id => {
            selected?.classList.remove("selected");
            selected = tree.get(RAL.get_path(id));
            selected?.classList.add("selected");
        };
        Sidebar.scroll_into_view = id => {
            tree.get(RAL.get_path(id))?.scrollIntoView({block: "nearest"});
        };
        Sidebar.collapse_all = () => tree.forEach(row => row.setOpen?.(false));
        Sidebar.expand_all = () => tree.forEach(row => row.setOpen?.(true));
        if (CurrentID != null) {
            Sidebar.expand_to_id(CurrentID);
            Sidebar.select_node(CurrentID);
        }
        fullTreeReady = true;
    };

    function _matchesFilter(info, filterMode) {
        if (!info) return false;
        if (filterMode === "changed") return Boolean(info.changed);
        if (filterMode === "touched") return Boolean(info.writes || info.reads || info.pulses || info.changed);
        if (filterMode === "issues") return Boolean(info.hasError);
        return true;
    }

    function _makeBadge(info, isParent, activePath, path) {
        const wrap = document.createElement("span");
        wrap.className = "csr-sb-badges";
        if (isParent) {
            if (info.childChanged > 0) {
                const b = document.createElement("span");
                b.className = "csr-sb-badge is-rollup";
                b.textContent = "· " + info.childChanged;
                wrap.append(b);
            }
            if (info.hasError) {
                const e = document.createElement("span");
                e.className = "csr-sb-badge is-err";
                e.textContent = "!";
                wrap.append(e);
            }
            return wrap.childNodes.length ? wrap : null;
        }
        if (info.writes > 0) {
            const b = document.createElement("span");
            b.className = "csr-sb-badge is-w" + (activePath === path ? " is-hot" : "");
            b.textContent = "W" + info.writes;
            wrap.append(b);
        }
        if (info.reads > 0) {
            const r = document.createElement("span");
            r.className = "csr-sb-badge is-r" + (!info.writes && activePath === path ? " is-hot" : "");
            r.textContent = "R" + info.reads;
            wrap.append(r);
        }
        if (info.changed && !info.writes && !info.pulses) {
            const d = document.createElement("span");
            d.className = "csr-sb-badge is-delta";
            d.textContent = "Δ";
            wrap.append(d);
        }
        if (info.pulses > 0) {
            const p = document.createElement("span");
            p.className = "csr-sb-badge is-pulse";
            p.textContent = "⚡" + info.pulses;
            wrap.append(p);
        }
        if (info.hasError) {
            const e = document.createElement("span");
            e.className = "csr-sb-badge is-err";
            e.textContent = "!";
            wrap.append(e);
        }
        return wrap.childNodes.length ? wrap : null;
    }

    function _exitSparseTree() {
        if (!sparseActive) return;
        const sbTree = document.getElementById("_SBTree");
        if (sbTree && savedLazyNodes) sbTree.replaceChildren(...savedLazyNodes);
        if (savedLazySidebarFns) {
            Sidebar.expand_to_id = savedLazySidebarFns.expand_to_id;
            Sidebar.select_node = savedLazySidebarFns.select_node;
            Sidebar.scroll_into_view = savedLazySidebarFns.scroll_into_view;
            Sidebar.collapse_all = savedLazySidebarFns.collapse_all;
            savedLazySidebarFns = null;
        }
        sparseActive = false;
        if (typeof CurrentID === "number") {
            try {
                Sidebar.expand_to_id?.(CurrentID);
                Sidebar.select_node?.(CurrentID);
            } catch (_) {}
        }
    }

    function _buildSparseTree(summaryMap, filterMode, activePath) {
        const sbTree = document.getElementById("_SBTree");
        if (!sbTree) return;
        if (!sparseActive) {
            savedLazyNodes = Array.from(sbTree.childNodes);
            savedLazySidebarFns = {
                expand_to_id: Sidebar.expand_to_id,
                select_node: Sidebar.select_node,
                scroll_into_view: Sidebar.scroll_into_view,
                collapse_all: Sidebar.collapse_all,
            };
            Sidebar.expand_to_id = () => {};
            Sidebar.collapse_all = () => {};
            Sidebar.select_node = id => {
                const targetPath = RAL.get_path(id);
                for (const child of sbTree.children) {
                    child.classList.toggle("selected", child.dataset?.path === targetPath);
                }
            };
            Sidebar.scroll_into_view = id => {
                const targetPath = RAL.get_path(id);
                for (const child of sbTree.children) {
                    if (child.dataset?.path === targetPath) {
                        child.scrollIntoView({block: "nearest"});
                        break;
                    }
                }
            };
            sparseActive = true;
        }
        const matched = [];
        for (const [path, info] of summaryMap.entries()) {
            if (_matchesFilter(info, filterMode)) matched.push([path, info]);
        }
        sbTree.replaceChildren();
        if (!matched.length) {
            const empty = document.createElement("div");
            empty.className = "csr-sb-empty";
            empty.textContent = "No matching registers in window.";
            sbTree.append(empty);
            return;
        }
        // Build hierarchical sparse tree grouped by ancestor path
        const groups = new Map();
        for (const [path, info] of matched) {
            const parts = path.split(".");
            const parentKey = parts.length > 1 ? parts.slice(0, -1).join(".") : "";
            if (!groups.has(parentKey)) groups.set(parentKey, []);
            groups.get(parentKey).push([path, parts[parts.length - 1], info]);
        }
        const curPath = typeof CurrentID === "number" ? RAL.get_path(CurrentID) : null;
        for (const [parentKey, items] of groups.entries()) {
            if (parentKey) {
                const hdr = document.createElement("div");
                hdr.className = "node csr-sparse-group";
                hdr.textContent = `${parentKey} · ${items.length}`;
                sbTree.append(hdr);
            }
            for (const [path, leafName, info] of items) {
                const row = document.createElement("div");
                row.className = "node leaf" + (curPath === path ? " selected" : "");
                row.dataset.depth = parentKey ? "1" : "0";
                row.dataset.path = path;
                const a = link(path, "");
                a.className = "node-link";
                const lbl = document.createElement("span");
                lbl.className = "csr-node-name";
                lbl.textContent = leafName;
                a.append(lbl);
                const badge = _makeBadge(info, false, activePath, path);
                if (badge) a.append(badge);
                row.append(a);
                sbTree.append(row);
            }
        }
    }

    window.csrSidebar = {
        isFullTree: () => fullTreeReady,
        updateAnnotations(summaryMap, filterMode = "all", activePath = null) {
            if (!fullTreeReady) {
                if (filterMode === "all") {
                    _exitSparseTree();
                } else {
                    _buildSparseTree(summaryMap, filterMode, activePath);
                }
                return;
            }
            // Compute parent rollups
            const parentRollup = new Map();
            const visiblePaths = new Set();
            for (const [path, info] of summaryMap.entries()) {
                const matched = _matchesFilter(info, filterMode);
                const parts = path.split(".");
                for (let i = 1; i < parts.length; i++) {
                    const anc = parts.slice(0, i).join(".");
                    const cur = parentRollup.get(anc) || { childChanged: 0, hasError: false };
                    if (info.changed) cur.childChanged++;
                    if (info.hasError) cur.hasError = true;
                    parentRollup.set(anc, cur);
                    if (matched) visiblePaths.add(anc);
                }
                if (matched) visiblePaths.add(path);
            }

            for (const [path, row] of tree.entries()) {
                row.querySelector(".csr-sb-badges")?.remove();
                const isLeaf = row.classList.contains("leaf");
                const info = isLeaf ? summaryMap.get(path) : parentRollup.get(path);
                if (info) {
                    const badge = _makeBadge(info, !isLeaf, activePath, path);
                    if (badge) row.querySelector("a.node-link")?.append(badge);
                }
                if (filterMode === "all") {
                    row.hidden = false;
                } else {
                    const show = visiblePaths.has(path);
                    row.hidden = !show;
                    if (show && !isLeaf) row.setOpen?.(true);
                }
            }
        },
        clear() {
            if (!fullTreeReady) {
                _exitSparseTree();
                return;
            }
            for (const row of tree.values()) {
                row.querySelector(".csr-sb-badges")?.remove();
                row.hidden = false;
            }
        },
    };

    // Retain reserved gaps and the original display names in the Contents table.
    // For register files, show descendants relative to the current page's base.
    function expandContents() {
        const base = RAL.get_absolute_addr(CurrentID);
        const parent = RAL.get_path(CurrentID);
        const links = document.querySelectorAll("#_ContentContainer tr > td > a[data-id]");
        const replacements = [];
        let remaining = limit;

        function append(fragment, ids, prefix, start, original, depth) {
            for (const {id, node, path, address} of instances(ids, prefix, start)) {
                if (--remaining < 0) return false;
                const row = original ? original.cloneNode(true) : document.createElement("tr");
                if (!original) {
                    for (let i = 0; i < 4; i++) row.insertCell();
                    row.cells[2].textContent = node.displayName || "-";
                }
                const relative = path.slice(parent.length + 1);
                row.id = relative;
                row.cells[0].className = "address";
                row.cells[0].textContent = hex(address - base);
                const a = link(path, relative);
                a.dataset.csrId = id;
                row.cells[1].replaceChildren(a);
                const anchor = row.querySelector(".headerlink");
                if (anchor) anchor.href = "#" + relative;
                if (node.regfile) {
                    row.className = "csr-group";
                } else if (depth > 0) {
                    row.classList.add("csr-child");
                    row.style.setProperty("--csr-depth", depth);
                }
                const absolute = row.insertCell(1);
                absolute.className = "address";
                absolute.textContent = hex(address);
                fragment.append(row);
                if (node.regfile && !append(fragment, node.children, path, address, null, depth + 1)) {
                    return false;
                }
            }
            return true;
        }

        for (const a of links) {
            const row = a.closest("tr");
            const fragment = document.createDocumentFragment();
            if (!append(fragment, [Number(a.dataset.id)], parent, base, row, 0)) return;
            replacements.push([row, fragment]);
        }
        if (!replacements.length) return;
        const table = links[0].closest("table");
        table.classList.add("csr-has-abs-addr");
        const th = document.createElement("th");
        th.textContent = "Address";
        table.rows[0].cells[0].after(th);
        for (const gap of table.querySelectorAll(".reserved-addr")) {
            const relText = gap.cells[0].textContent.trim();
            const absCell = gap.insertCell(1);
            absCell.className = "address";
            try {
                const parts = relText.split(/\s*[-–]\s*/).filter(Boolean);
                if (parts.length === 2) {
                    const sv = BigInt(parts[0]);
                    const ev = BigInt(parts[1]);
                    gap.cells[0].textContent = hex(sv) + " - " + hex(ev);
                    absCell.textContent = hex(base + sv) + " - " + hex(base + ev);
                } else {
                    const relVal = BigInt(relText);
                    gap.cells[0].textContent = hex(relVal);
                    absCell.textContent = hex(base + relVal);
                }
            } catch (_) {
                absCell.textContent = "–";
            }
        }
        for (const [row, fragment] of replacements) row.replaceWith(fragment);
    }

    userHooks.onContentLoad = expandContents;
    userHooks.onAddressUpdate = () => {
        Sidebar.expand_to_id(CurrentID);
        Sidebar.select_node(CurrentID);
        if (!RAL.is_register(CurrentID)) load_page(CurrentID);
    };
})();
