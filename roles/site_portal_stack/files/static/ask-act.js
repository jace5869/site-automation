/* Ask ACT. Keep the current conversation in this tab only. */
(() => {
  "use strict";
  const config = document.getElementById("ask-act").dataset;
  const endpoint = config.base + "api/ask-act";
  const pageKindCfg = config.askKind || (config.key ? "report" : "");
  const pageKeyCfg = config.askKey || config.key || "";
  const report = !config.askKind && !!config.key;
  const hasPageContext = !!pageKindCfg && !!pageKeyCfg && pageKindCfg !== "demand";
  const $ = sel => document.querySelector(sel);
  const all = sel => Array.from(document.querySelectorAll(sel));
  const containers = !report && !config.askKind && $("#containers");
  const paths = {
    ai: "M10 3Q10 11 2 12Q10 13 10 21Q11 13 19 12Q11 11 10 3Z M19 2v6 M16 5h6 M19 17v4 M17 19h4",
    clock: "M3 12a9 9 0 1 0 3-6L3 9m0-5v5h5m4-2v5l4 2", close: "M5 5l14 14M19 5 5 19",
    send: "M12 20V4m-7 7 7-7 7 7", lock: "M5 10h14v11H5z M8 10V7a4 4 0 0 1 8 0v3M12 14v3",
    copy: "M8 8h12v13H8z M15 5V3H4v13h1", save: "M6 3h12v18l-6-4-6 4z",
    up: "M6 10v11H2V10z M6 10l5-7q4-1 2 7h7q2 0 1 4l-2 7H6",
    down: "M6 14V3H2v11z M6 14l5 7q4 1 2-7h7q2 0 1-4l-2-7H6",
    grip: "M9 6h.01M9 12h.01M9 18h.01M15 6h.01M15 12h.01M15 18h.01",
    resize: "M14 20L20 14 M8 20L20 8"
  };
  function icon(name) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    const path = document.createElementNS(svg.namespaceURI, "path");
    path.setAttribute("d", paths[name]);
    svg.append(path);
    return svg;
  }
  function el(tag, cls, text = "") {
    const node = document.createElement(tag);
    node.className = cls;
    node.textContent = text;
    return node;
  }
  function button(label, fn, cls = "", symbol = "", hide = false) {
    const b = el("button", cls, hide ? "" : label);
    b.type = "button";
    if (symbol) b.prepend(icon(symbol));
    if (hide) { b.title = label; b.setAttribute("aria-label", label); }
    b.onclick = fn;
    return b;
  }

  // Capture original order before any sort. Published reports defer rows past 100.
  const rows = [], numbers = new Map();
  if (report) {
    for (const tr of all("tr,script.defer-main,script.defer-mini")) {
      if (tr.parentElement.closest("tr") || tr.matches(".xr,.pt-fold")) continue;
      if (tr.tagName === "SCRIPT") {
        const table = tr.closest("table");
        for (const id of JSON.parse(tr.dataset.ids || "[]")) {
          numbers.set(id, rows.length + 1);
          rows.push(() => {
            if (tr.isConnected && table._expand) { table._expand(); table._capApply(); }
            return document.getElementById(id);
          });
        }
      } else if (Array.from(tr.cells).some(c => c.tagName === "TD")) {
        numbers.set(tr, rows.length + 1);
        rows.push(() => tr);
      }
    }
  }
  let current;
  // Only this page knows the original fleet selection for each answer.
  const fleetIds = new Map();
  const sections = {
    "S:tap": ["TAP", ".dm-tap"], "S:discussion": ["Discussion", "#discussion"],
    "S:review": ["ACT review", ".dm-records"], "S:fields": ["Fields", ".dm-cover"]
  };
  function citations(reply, context, files = [], ids) {
    const refs = el("div", "ask-refs"), seen = new Map();
    // History has no original payload. Only link targets still on this page.
    const sent = context && new Set(Array.from(context.matchAll(/^(R\d+|S:[a-z]+)(?= |$)/gm), m => m[1]));
    function source(ref) {
      if (!report && /^S:file-[1-9]\d*$/.test(ref)) {
        const id = ref.slice(7);
        if (!$('.dm-records[data-files~="' + id + '"]')) return;
        const file = files.find(f => f.id === ref);
        if (sent && !file?.state.match(/^(sent$|shortened )/)) return;
        const label = "File " + id;
        return {short: label, label, title: file?.name || label};
      }
      if (sent && !sent.has(ref)) return;
      if (/^R[1-9]\d*$/.test(ref) && !report && current?.container) {
        const id = ids?.get(ref);
        if (!id) return;
        const node = current.container.row(id);
        return {short: ref, label: "Row " + ref.slice(1), title: node?.textContent.trim().slice(0, 100) || ref};
      }
      if (report) {
        if (!/^R[1-9]\d*$/.test(ref)) return;
        const n = Number(ref.slice(1)), cell = rows[n - 1]?.()?.cells[0];
        if (!cell) return;
        const copy = cell.cloneNode(true);
        copy.querySelectorAll(".ask-row").forEach(node => node.remove());
        const title = copy.textContent.trim().replace(/\s+/g, " ");
        copy.querySelectorAll("details").forEach(node => node.remove());
        const name = copy.textContent.trim().replace(/\s+/g, " ") || title;
        return {short: ref, label: "Row " + n + " · " + Array.from(name).slice(0, 40).join(""), title};
      }
      const section = sections[ref];
      if (section && $(section[1])) return {short: section[0], label: section[0], title: section[0]};
    }
    function append(text) {
      let start = 0;
      for (const match of text.matchAll(/\[(R\d+|S:[\w.-]+)\]/gi)) {
        reply.append(text.slice(start, match.index));
        start = match.index + match[0].length;
        const id = match[1], ref = id[0].toUpperCase() + id.slice(1).toLowerCase();
        if (!seen.has(ref)) {
          const info = source(ref);
          seen.set(ref, info);
          if (info) {
            const chip = button(info.label, () => showSource(ref, ids?.get(ref)));
            chip.title = info.title;
            refs.append(chip);
          }
        }
        const info = seen.get(ref);
        if (!info) reply.append(id);
        else {
          const pill = button(info.short, () => showSource(ref, ids?.get(ref)), "ask-cite");
          pill.title = info.title;
          reply.append(pill);
        }
      }
      reply.append(text.slice(start));
    }
    return {refs, append};
  }
  function showSource(ref, id) {
    let source;
    if (current?.container) {
      source = current.container.source(ref, id);
    } else if (report) {
      source = rows[Number(ref.slice(1)) - 1]?.();
      if (!source) return;
      if (source._c) {
        const tb = source.closest("table");
        tb._open = true;
        tb._capApply();
      }
      source.hidden = false;
      source.classList.remove("hide");
      source.querySelector('.xb[aria-expanded="false"]')?.click();
      const evidence = source.querySelector("details");
      if (evidence) evidence.open = true;
    } else if (ref.startsWith("S:file-")) {
      $('[data-act="tab/Artifacts"]')?.click();
      $('[data-act="label-filter/All labels"]')?.click();
      source = $("#dm-file-" + ref.slice(7));
    } else {
      if (ref === "S:review") $('[data-act="tab/ACT review"]')?.click();
      source = $(sections[ref][1]);
    }
    if (!source) return;
    close();
    for (let p = source; p; p = p.parentElement) if (p.tagName === "DETAILS") {
      p.hidden = false;
      p.open = true;
    }
    source.classList.add("ask-highlight");
    source.scrollIntoView({block: "center"});
    setTimeout(() => source.classList.remove("ask-highlight"), 5500);
  }
  function scope() {
    if (!report) return {description: "this demand, TAP, review, discussion and attachments"};
    const visible = [], checked = [];
    let filtered = false;
    for (const tr of all("tr")) {
      const n = numbers.get(tr) || numbers.get(tr.id);
      if (!n) continue;
      if (tr.querySelector('input[type="checkbox"]:checked') || tr.matches('[aria-selected="true"],.selected')) checked.push(n);
      // A row folded by the publisher's display cap still matches the filter.
      if ((tr.hidden && !tr._c) || tr.matches(".hide") || tr.parentElement.closest("[hidden]")) filtered = true;
      else visible.push(n);
    }
    const filters = all('input[type="search"],.find input,.tw input[type="text"],select:not(#look),button[aria-pressed="true"]')
      .filter(e => !e.closest("#ask-panel"))
      .map(e => e.tagName === "BUTTON" ? e.textContent.trim() : e.value).filter(Boolean).join(" · ");
    const selected = current.row ? [current.row] : checked;
    const selection = selected.length ? selected : filtered ? visible : null;
    return {filters, selection, description: "this report (" + rows.length + " rows), " +
      (filtered ? "filters applied · " + visible.length + " shown" : "no filters") + ", " +
      (current.row ? "R" + current.row + " selected" : selected.length ? selected.length + " selected" : "no selection")};
  }
  function prompts(title, kind) {
    if (containers || kind === "container") return ["What needs attention first?", "Explain the warnings", "What should I check next?"];
    if (kind === "job") return ["Why did it fail?", "What do I check first?", "Did other hosts hit this?"];
    if (kind === "actions") return ["Which action fits my task?", "Which actions need approval?", "Which actions failed recently?"];
    if (kind === "approval") return ["What does this plan change?", "Is anything risky here?", "Which hosts are affected?"];
    if (!report && !kind) return ["What is missing from the TAP?", "Summarize the discussion"];
    if (/log analysis|logs/i.test(title)) return ["Summarize the errors", "Which hosts are related?", "Draft a ticket"];
    if (/vmware|storage|netapp/i.test(title)) return ["Where is capacity tight?", "Explain storage alarms", "Which cluster needs review?"];
    if (/AAP/i.test(title)) return ["What needs fixing first?", "Why did these jobs fail?", "Explain capacity"];
    return ["What needs fixing first?", "Summarize the findings", "Draft a ticket"];
  }

  /* ---- 1.191.0: Client-side card validator & renderer (Format A + C command box, text nodes only) ---- */
  // A table too wide for the panel shows each row as a block of name and value: nothing is cut, no side scroll.
  const tableRoom = new ResizeObserver(entries => {
    for (const {target: box} of entries) {
      const width = box.clientWidth, table = box.querySelector(".ask-tbl");
      if (!width || !table || box._askWidth === width) continue;
      box._askWidth = width;
      box.classList.remove("ask-stacked");
      if (table.scrollWidth > width + 1) box.classList.add("ask-stacked");
    }
  });
  function fitTable(box) { tableRoom.observe(box); }
  const CARD_KINDS = new Set(["summary", "item", "group", "compare", "note", "done"]);
  const CARD_LEVELS = new Set(["critical", "warning", "ok", "info", "unknown"]);
  const ESXI_CERT_CMD = "Get-VIMachineCertificate -VMHost <host> | Select-Object Subject,NotAfter";
  const WIDE_STORE = "sa_act_wide_v1";       // 1.191.0 kept a "Wider" choice here; the window form has one size, the key is dropped
  try { localStorage.removeItem(WIDE_STORE); } catch {}
  const WIN_STORE = "sa_ask_win_v1";
  const WIN_MIN_W = 560, WIN_MIN_H = 360, WIN_MARGIN_X = 64, WIN_MARGIN_Y = 32;
  const RAIL_MIN = 160, RAIL_MAX = 420, RAIL_DEFAULT = 228, MAIN_MIN_W = 320, RAIL_TRACK = 8, THREAD_MIN_H = 120;
  // the widest rail that leaves the answer column MAIN_MIN_W (6 px divider + 2 px window border)
  const railMax = panelW => Math.max(RAIL_MIN, Math.min(RAIL_MAX, Math.floor(panelW - MAIN_MIN_W - RAIL_TRACK)));
  // the viewport without a classic scrollbar (a fixed window under the scrollbar cannot be reached)
  const viewW = () => document.documentElement.clientWidth || window.innerWidth;
  const viewH = () => document.documentElement.clientHeight || window.innerHeight;
  function clamp(n, lo, hi) { return Math.max(lo, Math.min(hi, n)); }
  function winBounds(vw, vh) {
    const maxW = Math.min(vw, Math.max(WIN_MIN_W, vw - WIN_MARGIN_X));
    const maxH = Math.min(vh, Math.max(WIN_MIN_H, vh - WIN_MARGIN_Y));
    return {minW: Math.min(WIN_MIN_W, maxW), maxW, minH: Math.min(WIN_MIN_H, maxH), maxH};
  }
  function arrowDelta(key, step) {
    if (key === "ArrowLeft") return [-step, 0];
    if (key === "ArrowRight") return [step, 0];
    if (key === "ArrowUp") return [0, -step];
    if (key === "ArrowDown") return [0, step];
    return null;
  }
  function readWinState(vw, vh, getHeadH) {
    const out = {x: null, y: null, w: null, h: null, rail: null};
    let raw = null;
    try { raw = localStorage.getItem(WIN_STORE); } catch { return out; }
    if (!raw) return out;
    let parsed;
    try { parsed = JSON.parse(raw); } catch { return out; }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return out;
    const b = winBounds(vw, vh);
    if (typeof parsed.w === "number" && Number.isFinite(parsed.w) &&
        typeof parsed.h === "number" && Number.isFinite(parsed.h) &&
        parsed.w >= b.minW && parsed.w <= b.maxW &&
        parsed.h >= b.minH && parsed.h <= b.maxH) {
      out.w = Math.round(parsed.w);
      out.h = Math.round(parsed.h);
    }
    const effW = out.w != null ? out.w : Math.min(1240, Math.max(b.minW, vw - WIN_MARGIN_X));
    if (typeof parsed.x === "number" && Number.isFinite(parsed.x) &&
        typeof parsed.y === "number" && Number.isFinite(parsed.y) &&
        parsed.x >= 0 && parsed.y >= 0 &&
        parsed.x + effW <= vw && parsed.y + getHeadH() <= vh) {
      out.x = Math.round(parsed.x);
      out.y = Math.round(parsed.y);
    }
    if (typeof parsed.rail === "number" && Number.isFinite(parsed.rail) &&
        parsed.rail >= RAIL_MIN && parsed.rail <= RAIL_MAX) {
      const r = Math.round(parsed.rail);
      out.rail = r === RAIL_DEFAULT ? null : r;
    }
    return out;
  }
  function saveWinState(st) {
    const payload = {};
    if (st.x != null && st.y != null) { payload.x = Math.round(st.x); payload.y = Math.round(st.y); }
    if (st.w != null && st.h != null) { payload.w = Math.round(st.w); payload.h = Math.round(st.h); }
    if (st.rail != null && st.rail !== RAIL_DEFAULT) payload.rail = Math.round(st.rail);
    try {
      if (Object.keys(payload).length) localStorage.setItem(WIN_STORE, JSON.stringify(payload));
      else localStorage.removeItem(WIN_STORE);
    } catch {}
  }
  // 1.191.1: one form on every width - a centred workspace window over the page. The page under it is not moved or
  // narrowed; the backdrop and Esc close it; Tab stays inside while it is open.
  function setOpen(panel, on) {
    document.documentElement.classList.toggle("ask-panel-open", !!on);
    if (panel._askBackdrop) panel._askBackdrop.hidden = !on;
    if (on) panel._askSyncWin?.(true);
    else panel._askCancelDrag?.();
  }
  const FOCUSABLE = 'button,[href],input,textarea,select,summary,[tabindex]:not([tabindex="-1"])';
  function focusable(panel, rule) {
    return Array.from(panel.querySelectorAll(rule || FOCUSABLE)).filter(n => !n.disabled && !n.closest("[hidden]") && n.getClientRects().length);
  }
  function focusIn(panel) { (focusable(panel, "textarea")[0] || focusable(panel)[0])?.focus(); }
  function dressWindow(panel, closeFn) {
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-modal", "true");
    const backdrop = el("div", "ask-backdrop");
    backdrop.hidden = true;
    let resetAt = 0;   // when Reset window was pressed: the second click of a double click lands on the backdrop
    backdrop.addEventListener("click", e => {
      if (e.detail > 1 && Date.now() - resetAt < 600) return;
      closeFn(e);
    });
    panel.before(backdrop);
    panel._askBackdrop = backdrop;
    panel.addEventListener("keydown", e => {
      if (e.key !== "Tab") return;
      const nodes = focusable(panel);
      if (!nodes.length) return;
      const first = nodes[0], last = nodes[nodes.length - 1];
      if (e.shiftKey && (document.activeElement === first || !panel.contains(document.activeElement))) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && (document.activeElement === last || !panel.contains(document.activeElement))) { e.preventDefault(); first.focus(); }
    });
    // focus that lands on the page behind the window comes back in (a dialog on top keeps its own focus)
    document.addEventListener("focusin", e => {
      if (!panel.isConnected || panel.hidden || panel.contains(e.target) || e.target.closest("dialog, .ask-onrow")) return;
      focusIn(panel);
    });
    mountRail(panel);

    const head = panel.querySelector(".ask-head"), rail = panel.querySelector(".ask-rail");
    const moveGrip = button("Move Ask ACT window", () => {}, "ask-move-grip", "grip", true);
    moveGrip.title = "Drag to move";
    head?.prepend(moveGrip);
    const winReset = button("Reset window", () => { resetAt = Date.now(); resetWin(true); }, "ask-win-reset");
    head?.addEventListener("click", e => {
      if (e.detail > 1 && Date.now() - resetAt < 600) { e.preventDefault(); e.stopPropagation(); }
    }, true);
    winReset.hidden = true;
    const beforeBtn = head?.querySelector(".ask-reset-btn") || head?.querySelector("button[title='Conversation history']");
    if (beforeBtn) head.insertBefore(winReset, beforeBtn);
    else head?.append(winReset);
    const railGrip = button("Resize question list", () => {}, "ask-rail-grip", "", true);
    railGrip.title = "Drag to resize question list";
    rail?.after(railGrip);
    const resizeGrip = button("Resize Ask ACT window", () => {}, "ask-resize-grip", "resize", true);
    resizeGrip.title = "Drag to resize";
    panel.append(resizeGrip);

    let winState = {x: null, y: null, w: null, h: null, rail: null};
    let stopDrag = null, dragPointer = null, dragEl = null;
    const isDesktop = () => window.innerWidth > 950;
    const headHeight = () => Math.max(head?.offsetHeight || 48, 32);
    // the window height that leaves the answer thread THREAD_MIN_H with the head, context and composer shown
    function minPanelH() {
      const th = Array.from(panel.querySelectorAll(".ask-thread, .ask-history")).find(n => n.getClientRects().length);
      if (!th) return 0;
      return headHeight() + (th.parentElement.scrollHeight - th.offsetHeight) + THREAD_MIN_H + 2;
    }
    function applyWin() {
      if (!isDesktop()) { if (stopDrag) stopDrag(); winReset.hidden = true; return; }
      if (stopDrag && dragEl === railGrip && window.innerWidth <= 1100) stopDrag();   // the divider is hidden: end, save nothing
      const vw = viewW(), vh = viewH(), b = winBounds(vw, vh);
      winReset.hidden = !(winState.x != null || winState.w != null ||
        (winState.rail != null && winState.rail !== RAIL_DEFAULT && window.innerWidth > 1100));
      if (winState.w != null && winState.h != null) {
        panel.classList.add("ask-sized");
        panel.style.setProperty("--ask-w", clamp(winState.w, b.minW, b.maxW) + "px");
        panel.style.setProperty("--ask-h", clamp(Math.max(winState.h, minPanelH()), b.minH, b.maxH) + "px");
      } else {
        panel.classList.remove("ask-sized");
        panel.style.removeProperty("--ask-w");
        panel.style.removeProperty("--ask-h");
      }
      // measured after the size and the Reset window button are applied: the head height is final here
      const effW = winState.x != null || winState.rail != null ? panel.offsetWidth : 0;
      if (winState.x != null && winState.y != null) {
        const dx = clamp(winState.x, 0, Math.max(0, vw - effW));
        const dy = clamp(winState.y, 0, Math.max(0, vh - headHeight()));
        panel.classList.add("ask-moved");
        panel.style.setProperty("--ask-x", dx + "px");
        panel.style.setProperty("--ask-y", dy + "px");
      } else {
        panel.classList.remove("ask-moved");
        panel.style.removeProperty("--ask-x");
        panel.style.removeProperty("--ask-y");
      }
      if (winState.rail != null) panel.style.setProperty("--ask-rail-w", clamp(winState.rail, RAIL_MIN, railMax(effW)) + "px");
      else panel.style.removeProperty("--ask-rail-w");
    }
    // saves store what is shown (the clamped position); winState keeps the wish, so a shrunk viewport gives it back on grow
    const shownState = () => panel.classList.contains("ask-moved") ? {...winState,
      x: parseFloat(panel.style.getPropertyValue("--ask-x")), y: parseFloat(panel.style.getPropertyValue("--ask-y"))} : winState;
    // winLoaded: the stored window was read for this opening. A narrow-then-wide resize must not read it again
    // (a read at a smaller width would drop the position the wider window gets back).
    let winLoaded = false;
    function syncWin(reload) {
      if (reload) {
        winLoaded = isDesktop();
        if (winLoaded) winState = readWinState(viewW(), viewH(), headHeight);
      }
      applyWin();
    }
    // the head, context and composer change height after open (Start over, read time, follow-up bar): clamp again
    const watch = typeof ResizeObserver === "function" ? new ResizeObserver(() => {
      if (!panel.isConnected) { watch.disconnect(); return; }
      if (!panel.hidden && isDesktop()) applyWin();
    }) : null;
    panel._askWatch = node => { if (watch) for (const n of node.querySelectorAll(".ask-head, .ask-context, .ask-compose, .ask-message")) watch.observe(n); };
    panel._askWatch(panel);
    function resetWin(restoreFocus) {
      if (!isDesktop()) return;
      winState = {x: null, y: null, w: null, h: null, rail: null};
      saveWinState(winState);
      applyWin();
      if (restoreFocus) (moveGrip.getClientRects().length ? moveGrip : focusable(panel)[0])?.focus?.();
    }
    panel._askSyncWin = syncWin;
    panel._askCancelDrag = () => { if (stopDrag) stopDrag(); };

    function startDrag(e, captureEl, onMove, onDone) {
      if (e.pointerType === "mouse" && e.button !== 0) return;
      if (stopDrag && dragPointer !== e.pointerId) { e.preventDefault(); return; }   // a second finger never takes over a drag
      if (stopDrag) stopDrag();
      dragPointer = e.pointerId;
      dragEl = captureEl;
      e.preventDefault();
      try { captureEl.setPointerCapture(e.pointerId); } catch {}
      const startX = e.clientX, startY = e.clientY;
      let moved = false;
      function onPointerMove(ev) {
        if (ev.pointerId !== e.pointerId) return;
        if (ev.pointerType === "mouse" && ev.buttons === 0) { finish(true); return; }   // released outside the window
        const dx = ev.clientX - startX, dy = ev.clientY - startY;
        if (!moved) {
          if (Math.abs(dx) < 2 && Math.abs(dy) < 2) return;
          moved = true;
          panel.classList.add("ask-dragging");
        }
        onMove(dx, dy, ev);
      }
      function finish(save) {
        window.removeEventListener("pointermove", onPointerMove);
        window.removeEventListener("pointerup", onUp);
        window.removeEventListener("pointercancel", onCancel);
        window.removeEventListener("blur", onLost);
        captureEl.removeEventListener("lostpointercapture", onLost);
        panel.classList.remove("ask-dragging");
        try { captureEl.releasePointerCapture(e.pointerId); } catch {}
        stopDrag = null;
        if (save && moved) onDone();
      }
      function onUp(ev) { if (ev.pointerId === e.pointerId) finish(true); }
      function onCancel(ev) { if (ev.pointerId === e.pointerId) finish(false); }
      function onLost(ev) {   // window blur or this pointer's capture lost: end the drag where it is
        if (ev && ev.type === "lostpointercapture" && ev.pointerId !== e.pointerId) return;
        finish(true);
      }
      window.addEventListener("pointermove", onPointerMove);
      window.addEventListener("pointerup", onUp);
      window.addEventListener("pointercancel", onCancel);
      window.addEventListener("blur", onLost);
      captureEl.addEventListener("lostpointercapture", onLost);
      stopDrag = () => finish(false);
    }

    const isHeadControl = t => !!t?.closest?.("button:not(.ask-move-grip), a, input, select, textarea, [contenteditable]");
    head?.addEventListener("pointerdown", e => {
      if (!isDesktop() || isHeadControl(e.target)) return;
      const r = panel.getBoundingClientRect();
      startDrag(e, moveGrip.contains(e.target) ? moveGrip : head, (dx, dy) => {
        const vw = viewW(), vh = viewH();
        winState.x = clamp(Math.round(r.left + dx), 0, Math.max(0, vw - Math.round(r.width)));
        winState.y = clamp(Math.round(r.top + dy), 0, Math.max(0, vh - headHeight()));
        applyWin();
      }, () => saveWinState(shownState()));
    });
    head?.addEventListener("dblclick", e => {
      if (!isDesktop() || isHeadControl(e.target)) return;
      resetWin(false);
    });
    resizeGrip.addEventListener("pointerdown", e => {
      if (!isDesktop()) return;
      const r = panel.getBoundingClientRect();
      startDrag(e, resizeGrip, (dx, dy) => {
        const vw = viewW(), vh = viewH(), b = winBounds(vw, vh);
        const maxRightW = Math.min(b.maxW, Math.max(b.minW, vw - Math.round(r.left)));
        const w = clamp(Math.round(r.width + dx), b.minW, maxRightW);
        const h = clamp(Math.round(r.height + dy), b.minH, b.maxH);
        winState.w = w;
        winState.h = h;
        winState.x = clamp(Math.round(r.left), 0, Math.max(0, vw - w));
        winState.y = clamp(Math.round(r.top), 0, Math.max(0, vh - headHeight()));
        applyWin();
      }, () => saveWinState(shownState()));
    });
    railGrip.addEventListener("pointerdown", e => {
      if (window.innerWidth <= 1100 || !rail) return;
      const startRail = rail.getBoundingClientRect().width || RAIL_DEFAULT;
      const panelW = panel.getBoundingClientRect().width;
      startDrag(e, railGrip, dx => {
        const next = clamp(Math.round(startRail + dx), RAIL_MIN, railMax(panelW));
        winState.rail = next === RAIL_DEFAULT ? null : next;
        applyWin();
      }, () => saveWinState(shownState()));
    });

    moveGrip.addEventListener("keydown", e => {
      if (!isDesktop()) return;
      const d = arrowDelta(e.key, e.shiftKey ? 64 : 16);
      if (!d) return;
      e.preventDefault();
      const vw = viewW(), vh = viewH(), r = panel.getBoundingClientRect();
      winState.x = clamp(Math.round(r.left) + d[0], 0, Math.max(0, vw - Math.round(r.width)));
      winState.y = clamp(Math.round(r.top) + d[1], 0, Math.max(0, vh - headHeight()));
      applyWin();
      saveWinState(shownState());
    });
    resizeGrip.addEventListener("keydown", e => {
      if (!isDesktop()) return;
      const d = arrowDelta(e.key, e.shiftKey ? 64 : 16);
      if (!d) return;
      e.preventDefault();
      const vw = viewW(), vh = viewH(), b = winBounds(vw, vh), r = panel.getBoundingClientRect();
      winState.w = clamp(Math.round(r.width) + d[0], b.minW, b.maxW);
      winState.h = clamp(Math.round(r.height) + d[1], b.minH, b.maxH);
      if (winState.x != null) winState.x = clamp(winState.x, 0, Math.max(0, vw - winState.w));
      applyWin();
      saveWinState(shownState());
    });
    railGrip.addEventListener("keydown", e => {
      if (window.innerWidth <= 1100 || !rail) return;
      const step = e.shiftKey ? 64 : 16;
      const d = e.key === "ArrowLeft" ? -step : e.key === "ArrowRight" ? step : 0;
      if (!d) return;
      e.preventDefault();
      const next = clamp(Math.round(rail.getBoundingClientRect().width || RAIL_DEFAULT) + d, RAIL_MIN, railMax(panel.getBoundingClientRect().width));
      winState.rail = next === RAIL_DEFAULT ? null : next;
      applyWin();
      saveWinState(shownState());
    });

    let wasDesktop = isDesktop();
    function onWinResize() {
      if (!panel.isConnected) { window.removeEventListener("resize", onWinResize); return; }
      const widened = !wasDesktop && isDesktop();   // opened full screen, now wide: the stored window applies
      wasDesktop = isDesktop();
      if (!panel.hidden) syncWin(widened && !winLoaded);
    }
    window.addEventListener("resize", onWinResize);
    syncWin(true);
  }
  // The rail lists the questions of this conversation (the thread that is showing); a click scrolls to the answer.
  function mountRail(panel) {
    const list = panel.querySelector(".ask-rail-list"), main = panel.querySelector(".ask-main");
    if (!list || !main) return;
    let frame = 0;
    function update() {
      frame = 0;
      const turns = Array.from(main.querySelectorAll(".ask-thread > .ask-turn")).filter(t => !t.closest("[hidden]") && t.querySelector(":scope > .ask-query"));
      list.replaceChildren();
      if (!turns.length) { list.append(el("p", "ask-rail-empty", "The questions you ask here appear in this list.")); return; }
      for (const t of turns) {
        const q = t.querySelector(":scope > .ask-query").textContent.trim();
        const b = button("", () => t.scrollIntoView({block: "start"}), "ask-rail-q");
        b.append(el("span", "ask-rail-qt", q));
        b.title = q;
        list.append(b);
      }
    }
    new MutationObserver(() => { if (!frame) frame = requestAnimationFrame(update); }).observe(main, {childList: true, subtree: true, attributes: true, attributeFilter: ["hidden"]});
    update();
  }
  const RAIL_HTML = '<nav class="ask-rail" aria-label="Questions in this conversation"><b>Questions</b><div class="ask-rail-list"></div></nav>';
  function shortHostName(h, allHosts) {
    const s = String(h || "").trim();
    if (!s || /^\d+(?:\.\d+)+$/.test(s) || !s.includes(".")) return s;
    const parts = s.split(".");
    if (parts.length < 3) return s;
    const dom = parts.slice(1).join(".").toLowerCase();
    const shared = (allHosts || []).filter(x => String(x || "").toLowerCase().endsWith("." + dom)).length;
    return shared >= 1 ? parts[0] : s;
  }
  function validateClientCards(rawText, serverCards, maxRow, validHosts) {
    const hostSet = new Set();
    const shortMap = new Map();
    for (const vh of validHosts || []) {
      const low = String(vh || "").trim().toLowerCase();
      if (!low) continue;
      hostSet.add(low);
      const sh = low.split(".")[0];
      if (sh && !shortMap.has(sh)) shortMap.set(sh, low);
    }
    const checkHost = h => {
      if (typeof h !== "string") return "";
      const c = h.trim().toLowerCase();
      if (!c) return "";
      if (!hostSet.size) return c.slice(0, 120);
      if (hostSet.has(c)) return c;
      if (!c.includes(".") && shortMap.has(c)) return shortMap.get(c);
      return "";
    };
    const checkRows = arr => {
      if (!Array.isArray(arr)) return [];
      const out = [], seen = new Set();
      for (const x of arr.slice(0, 100)) {
        if (typeof x === "number" && Number.isInteger(x) && x >= 1 && (!maxRow || x <= maxRow) && !seen.has(x)) {
          seen.add(x); out.push(x);
        }
      }
      return out.sort((a, b) => a - b);
    };
    // P1-4: Cards come EXCLUSIVELY from server-validated payloads; never parse raw model text into cards.
    if (!serverCards || typeof serverCards !== "object" || serverCards.format !== "cards" || !Array.isArray(serverCards.blocks) || !serverCards.blocks.length) {
      return {format: "plain", blocks: []};
    }
    const source = serverCards.blocks;
    const blocks = [];
    for (const b of source.slice(0, 30)) {
      if (!b || typeof b !== "object") continue;
      const kind = String(b.kind || "").toLowerCase();
      if (!CARD_KINDS.has(kind) || kind === "done") continue;
      if (kind === "summary") {
        const txt = String(b.text || b.summary || "").trim().slice(0, 600);
        if (txt) blocks.push({kind, text: txt, rows: checkRows(b.rows)});
      } else if (kind === "item" || kind === "group") {
        const level = CARD_LEVELS.has(String(b.level || "").toLowerCase()) ? String(b.level).toLowerCase() : "info";
        const title = String(b.title || "").trim().slice(0, 180);
        const problem = String(b.problem || "").trim().slice(0, 600);
        const doThis = String(b.do || b.do_this || "").trim().slice(0, 600);
        if (!title && !problem && !doThis) continue;
        const hosts = [];
        for (const h of (Array.isArray(b.hosts) ? b.hosts.slice(0, 50) : [])) {
          const ch = checkHost(h);
          if (ch && !hosts.includes(ch)) hosts.push(ch);
        }
        const commands = [];
        for (const cm of (Array.isArray(b.commands) ? b.commands.slice(0, 4) : [])) {
          if (!cm || typeof cm !== "object") continue;
          const cmd = String(cm.cmd || "").trim().slice(0, 500);
          if (!cmd) continue;
          commands.push({
            label: String(cm.label || "Command").trim().slice(0, 120),
            cmd,
            os: String(cm.os || "").trim().slice(0, 24),
            changes: cm.changes !== false,
          });
        }
        // Only accept server-resolved safe relative job links from serverCards; never arbitrary model URLs
        let job = null;
        if (b.job && typeof b.job === "object" && typeof b.job.url === "string" && b.job.url.startsWith(config.base + "actions/")) {
          job = {
            label: String(b.job.label || "Open job").slice(0, 120),
            url: b.job.url,
            approval: !!b.job.approval,
            note: String(b.job.note || "Opens the Run form, never starts the job.").slice(0, 160),
          };
        }
        blocks.push({kind, level, title: title || "Finding", hosts, problem, do: doThis, commands, rows: checkRows(b.rows), job, no_job: !!b.no_job && !job});
      } else if (kind === "compare" && Array.isArray(b.columns) && Array.isArray(b.rows_data)) {
        const cols = b.columns.slice(0, 8).map(c => String(c || "").slice(0, 80)).filter(Boolean);
        const rdata = b.rows_data.slice(0, 40).filter(Array.isArray).map(r => r.slice(0, cols.length).map(x => String(x || "").slice(0, 200)));
        if (cols.length && rdata.length) blocks.push({kind, title: String(b.title || "").slice(0, 180), columns: cols, rows_data: rdata, rows: checkRows(b.rows)});
      } else if (kind === "note") {
        const txt = String(b.text || "").trim().slice(0, 600);
        if (txt) blocks.push({kind, text: txt, rows: checkRows(b.rows)});
      }
    }
    return blocks.length ? {format: "cards", blocks} : {format: "plain", blocks: []};
  }

  let markBarEl = null;
  function clearPageMarks() {
    for (const node of all(".ask-highlight")) node.classList.remove("ask-highlight");
    if (markBarEl) { markBarEl.remove(); markBarEl = null; }
  }
  function showMarksOnPage(rowNums, closeOnNarrow) {
    clearPageMarks();
    const matched = [];
    for (const n of rowNums || []) {
      const node = rows[n - 1]?.();
      if (node) { node.classList.add("ask-highlight"); matched.push(node); }
    }
    if (!matched.length) return 0;
    markBarEl = el("div", "ask-mark-bar");
    const txt = el("span", "ask-fill", "Ask ACT marked " + matched.length + (matched.length === 1 ? " row" : " rows"));
    const clr = button("Clear", clearPageMarks);
    markBarEl.append(txt, clr);
    const main = $("main") || document.body;
    main.insertBefore(markBarEl, main.firstChild);
    if (closeOnNarrow && current && !current.panel.hidden) close();       // the window covers the page: close, then jump and mark
    matched[0].scrollIntoView({block: "center"});
    return matched.length;
  }

  function renderPlainFallback(container, text, showSourceFn) {
    const wrap = el("div", "ask-plain");
    wrap.append(el("span", "ask-plain-badge", "Shown as plain text"));
    const appendInline = (parent, line) => {
      const rx = /(\*\*[^*]+\*\*|`[^`]+`|\[R\d+\])/g;
      let last = 0, m;
      while ((m = rx.exec(line))) {
        if (m.index > last) parent.append(document.createTextNode(line.slice(last, m.index)));
        const tok = m[0];
        if (tok.startsWith("**")) parent.append(el("strong", "", tok.slice(2, -2)));
        else if (tok.startsWith("`")) parent.append(el("code", "", tok.slice(1, -1)));
        else {
          const ref = tok.slice(1, -1).toUpperCase();
          const b = button("Row " + ref.slice(1), () => showSourceFn && showSourceFn(ref), "ask-cite");
          parent.append(b);
        }
        last = m.index + tok.length;
      }
      if (last < line.length) parent.append(document.createTextNode(line.slice(last)));
    };
    for (const para of String(text || "").split(/\n\s*\n/)) {
      const lines = para.split(/\r?\n/).filter(l => l.trim());
      if (!lines.length) continue;
      if (lines.every(l => /^\s*(\d+\.|-|\*)\s+/.test(l))) {
        const list = el(/^\s*\d+\./.test(lines[0]) ? "ol" : "ul", "");
        for (const l of lines) {
          const li = el("li", "");
          appendInline(li, l.replace(/^\s*(\d+\.|-|\*)\s+/, ""));
          list.append(li);
        }
        wrap.append(list);
      } else {
        const p = el("p", "");
        appendInline(p, lines.join(" ").replace(/^#+\s*/, ""));
        wrap.append(p);
      }
    }
    container.append(wrap);
  }

  function renderCards(container, rawText, serverCards, opts) {
    opts = opts || {};
    const parsed = validateClientCards(rawText, serverCards, opts.maxRow || rows.length, opts.validHosts || []);
    if (parsed.format !== "cards") {
      renderPlainFallback(container, rawText, opts.showSource);
      return parsed;
    }
    const wrap = el("div", "ask-cards");
    const allHosts = parsed.blocks.flatMap(b => b.hosts || []);
    let sawJobBtn = false;
    for (const b of parsed.blocks) {
      if (b.kind === "summary") {
        wrap.append(el("p", "ask-summary", b.text));
      } else if (b.kind === "note") {
        wrap.append(el("div", "ask-card-note", b.text));
      } else if (b.kind === "compare") {
        const box = el("div", "ask-tbl-box");
        if (b.title) box.append(el("div", "ask-tbl-hd", b.title));
        const tbl = el("table", "ask-tbl"), th = el("thead", ""), htr = el("tr", ""), tb = el("tbody", "");
        for (const col of b.columns) htr.append(el("th", "", col));
        th.append(htr);
        for (const r of b.rows_data) {
          const tr = el("tr", "");
          for (const cell of r) tr.append(el("td", "", cell));
          tb.append(tr);
        }
        tbl.append(th, tb);
        for (const tr of tb.rows) Array.from(tr.cells).forEach((td, i) => { td.dataset.label = b.columns[i] || ""; });
        box.append(tbl);
        fitTable(box);
        wrap.append(box);
      } else if (b.kind === "item" || b.kind === "group") {
        const card = el("article", "ask-card lvl-" + b.level);
        const hd = el("div", "ask-card-hd");
        hd.append(el("span", "ask-lvl lvl-" + b.level, b.level), el("h4", "", b.title));
        card.append(hd);
        if (b.hosts && b.hosts.length) {
          const hRow = el("div", "ask-hosts");
          for (const h of b.hosts.slice(0, 6)) {
            const chip = el("span", "ask-host-chip", shortHostName(h, allHosts));
            chip.title = h;
            hRow.append(chip);
          }
          if (b.hosts.length > 6) {
            const more = el("span", "ask-host-chip", "+" + (b.hosts.length - 6) + " more");
            more.title = b.hosts.slice(6).join(", ");
            hRow.append(more);
          }
          card.append(hRow);
        }
        const kv = el("div", "ask-kv");
        if (b.problem) { kv.append(el("b", "", "Problem"), el("span", "", b.problem)); }
        if (b.do) { kv.append(el("b", "", "Do this"), el("span", "", b.do)); }
        if (kv.childNodes.length) card.append(kv);
        if (b.commands && b.commands.length) {
          const cs = el("div", "ask-cmds");
          for (const cm of b.commands) {
            const cbox = el("div", "ask-cmd");
            const top = el("div", "ask-cmd-top");
            top.append(el("span", "ask-fill", cm.label || "Command"));
            if (cm.os) top.append(el("span", "ask-os", cm.os));
            if (cm.changes) {
              const tag = el("span", "ask-change-tag", "changes the host");
              tag.title = "Server-side safety check: this command may modify the host.";
              top.append(tag);
            }
            const body = el("div", "ask-cmd-body");
            const code = el("code", "", cm.cmd);
            const cp = button("Copy", async () => {
              try { await navigator.clipboard.writeText(cm.cmd); cp.textContent = "Copied"; }
              catch { cp.textContent = "Copy unavailable"; }
              setTimeout(() => { cp.textContent = "Copy"; }, 1400);
            }, "ask-cp", "copy");
            body.append(code, cp);
            cbox.append(top, body);
            cs.append(cbox);
          }
          card.append(cs);
        }
        if (b.job) {
          sawJobBtn = true;
          const jrow = el("div", "ask-job-row");
          const a = el("a", "ask-btn-link ask-primary", b.job.label);
          a.href = b.job.url;
          a.title = b.job.note || "Opens the Run form, never starts the job.";
          jrow.append(a);
          if (b.job.approval) jrow.append(el("span", "ask-badge info", "needs approval"));
          card.append(jrow);
        } else if (b.no_job) {
          card.append(el("div", "ask-nojob", "No job for this yet"));
        }
        if (b.rows && b.rows.length) {
          const ev = el("details", "ask-ev-fold");
          const sum = el("summary", "", "Evidence · " + b.rows.length + (b.rows.length === 1 ? " row" : " rows"));
          const evRow = el("div", "ask-ev-row");
          evRow.append(el("span", "ask-muted", "Row" + (b.rows.length === 1 ? " " : "s ") + b.rows.join(", ")));
          if (report) {
            evRow.append(button("Show on page", () => showMarksOnPage(b.rows, true)));
          }
          ev.append(sum, evRow);
          card.append(ev);
        }
        wrap.append(card);
      }
    }
    if (sawJobBtn) wrap.append(el("div", "ask-job-note", "Opens the Run form, never starts the job."));
    container.append(wrap);
    return parsed;
  }

  function scrollToTurnTop(scroller, node) {
    if (!scroller || !node) return;
    const top = node.getBoundingClientRect().top - scroller.getBoundingClientRect().top;
    scroller.scrollTop = Math.max(0, scroller.scrollTop + top - 8);
  }

  function contextHostsFromPage() {
    const out = new Set();
    const rx = /\b([a-zA-Z0-9][a-zA-Z0-9-]{0,62}(?:\.[a-zA-Z0-9-]{1,62}){2,})\b/g;
    const main = $("main") || document.body;
    const text = (main && main.textContent ? main.textContent : "").slice(0, 120000);
    let m;
    while ((m = rx.exec(text))) {
      const h = m[1].toLowerCase();
      if (!/\.(html|json|yml|yaml|css|js|csv|txt|service|pdf)$/.test(h) && !/^\d+(\.\d+)+$/.test(h)) out.add(h);
    }
    return Array.from(out);
  }
  function close() {
    if (!current) return;
    current.cancel();
    current.panel.hidden = true;
    setOpen(current.panel, false);
    current.trigger.setAttribute("aria-expanded", "false");
    current.trigger.focus({preventScroll: true});
  }
  document.addEventListener("keydown", e => {
    if (!current) return;
    if (e.altKey && e.code === "KeyA") {
      e.preventDefault();
      if (current.panel.hidden) current.open(); else close();
    } else if (e.key === "Escape" && !current.panel.hidden &&
               !Array.from(document.querySelectorAll("dialog[open]")).some(d => !d.contains(current.panel))) { e.preventDefault(); close(); }
  });

  async function stream(response, onEvent) {
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let pending = "";
    while (true) {
      const part = await reader.read();
      if (part.done) break;
      pending += part.value;
      const records = pending.split(/\r?\n\r?\n/);
      pending = records.pop();
      for (const record of records) {
        const event = /^event: *(.*)$/m.exec(record), data = /^data: *(.*)$/m.exec(record);
        if (event && data) await onEvent(event[1], JSON.parse(data[1]));
      }
    }
  }

  function duration(seconds) {
    return Math.floor(seconds / 60) + ":" + String(Math.floor(seconds % 60)).padStart(2, "0");
  }

  function progress(turn, reply) {
    const line = el("div", "ask-progress"), glyph = el("span", "ask-spinner", "✻");
    const label = el("span", "ask-step"), timer = el("span", "ask-timer", "0:00");
    glyph.setAttribute("aria-hidden", "true");
    label.setAttribute("role", "status");
    line.append(glyph, label, timer);
    turn.insertBefore(line, reply);
    const reduced = matchMedia("(prefers-reduced-motion: reduce)");
    const start = performance.now(), steps = [];
    const elapsed = () => (performance.now() - start) / 1000;
    let current, caption, model, counts, frame = 0, waiting = false, finished = false;
    const frames = "✻✶✳✢·";
    const tick = setInterval(() => {
      const now = elapsed(), time = duration(now);
      if (timer.textContent !== time) timer.textContent = time;
      frame = reduced.matches ? 0 : (frame + 1) % frames.length;
      if (glyph.textContent !== frames[frame]) glyph.textContent = frames[frame];
      if (current?.step === "asking" && !waiting && now - current.since >= 30) {
        waiting = true;
        caption.append(" - still waiting on GenAI, Stop to cancel");
      }
    }, 120);

    function update(data) {
      if (finished || current?.step === data.step) return;
      current = {...data, since: elapsed()};
      steps.push(current);
      if (data.model) model = data.model;
      if (data.step === "masking") counts = data;
      const previous = caption;
      caption = el("span", "ask-caption", data.text);
      label.replaceChildren(caption);
      if (previous && !reduced.matches) {
        previous.className = "ask-previous";
        previous.setAttribute("aria-hidden", "true");
        label.append(previous);
        setTimeout(() => previous.remove(), 160);
      }
    }

    function finish(state, message) {
      if (finished) return;
      finished = true;
      clearInterval(tick);
      const total = elapsed();
      if (state !== "done") {
        line.className = "ask-" + state;
        line.setAttribute("role", state === "failed" ? "alert" : "status");
        line.textContent = state === "failed" ? "✗ " + message : "■ Stopped at " + duration(total);
        return;
      }
      const details = el("details", "ask-timing"), summary = el("summary", "");
      summary.append(el("span", "ask-check", "✓"), " " + duration(total) + " · " + model);
      if (counts) {
        const names = counts.masking ? counts.names + (counts.names === 1 ? " name masked" : " names masked") : "name masking off";
        summary.append(" · " + counts.rows + " " + counts.unit + ", " + names);
      }
      details.append(summary);
      steps.forEach((step, i) => {
        const next = steps[i + 1];
        const seconds = next ? next.elapsed - step.elapsed : total - step.since;
        const row = el("div", "ask-line");
        row.append(el("span", "ask-fill", step.text),
          el("span", "ask-timer", seconds < .1 ? "<0.1s" : seconds.toFixed(1) + "s"));
        details.append(row);
      });
      line.remove();
      reply.after(details);
    }
    function words(n) {
      if (!finished && current?.step === "writing") caption.textContent = current.text + " · " + n + (n === 1 ? " word" : " words");
    }
    return {update, finish, words};
  }

  function attach(key, title, quote, container, kindOverride) {
    if (current && current.key !== key) {
      current.cancel();
      setOpen(current.panel, false);
      current.panel._askBackdrop?.remove();
      current.panel.remove();
      if (!current.reusedGlobal) current.trigger.remove();
      current = null;
    }
    if (!key) return;
    if (current) {
      if (!container && !current.reusedGlobal) $(".dm-coverintro .dm-tools")?.prepend(current.trigger);
      return;
    }
    const pageKind = kindOverride || (container ? "container" : report ? "report" : "demand");
    const page = {kind: pageKind, key};
    const isCtxPage = pageKind === "job" || pageKind === "actions" || pageKind === "approval";
    const panel = el("aside", "ask-panel");
    panel.hidden = true;
    panel.id = "ask-panel";
    panel.setAttribute("aria-label", "Ask ACT");
    panel.innerHTML = `
      <div class="ask-head ask-line"><span class="ask-icon"></span><div class="ask-fill"><strong>Ask ACT</strong><div class="ask-about"></div></div><div class="ask-scope-bar" hidden></div></div>
      ` + RAIL_HTML + `
      <div class="ask-main">
      <div class="ask-context"><b>ACT sees </b><span></span><div class="ask-cut"></div>
        <details><summary> What is sent</summary><small></small><pre></pre></details>
      </div>
      <div class="ask-thread"><b>Suggested questions</b><div class="ask-prompts"></div></div>
      <div class="ask-history" hidden></div>
      <div class="ask-message" role="alert"></div>
      <div class="ask-compose">
        <div class="ask-follow-bar" hidden><span class="ask-fu-chip"><span class="ask-fu-lbl">Follow-up uses the last answer</span><button type="button" class="ask-fu-reset">Start over</button></span></div>
        <div class="ask-write">
          <textarea aria-label="Ask ACT" rows="1" maxlength="4096" title="Enter to send, Shift + Enter for a new line"></textarea>
          <div class="ask-line"></div>
        </div>
        <div class="ask-fine">ACT can be wrong - check the rows it cites</div>
      </div>
      </div>`;
    const get = selector => panel.querySelector(selector);
    const thread = get(".ask-thread"), history = get(".ask-history"), composer = get(".ask-compose");
    const box = get("textarea"), error = get(".ask-message"), sent = get("details"), payload = get("pre");
    const fuBar = get(".ask-follow-bar");
    const existingGlobal = !container && document.getElementById("ask-global-trigger");
    const reusedGlobal = !!existingGlobal;
    const trigger = existingGlobal || button("Ask ACT", open, "ask-trigger", "ai");
    if (!reusedGlobal) {
      trigger.append(el("kbd", "", "Alt A"));
      trigger.setAttribute("aria-controls", panel.id);
      trigger.setAttribute("aria-expanded", "false");
    } else {
      trigger.setAttribute("aria-controls", panel.id);
      trigger.setAttribute("aria-expanded", "false");
      trigger.addEventListener("click", () => {
        if (panel.hidden) {
          if (chat.setMode) chat.setMode("page");
          open();
        } else close();
      });
    }
    const saved = button("", () => {
      open();
      if (history.hidden) toggleHistory();
    }, "ask-saved", "save");
    saved.hidden = true;
    const chat = current = {key, kind: pageKind, open, panel, trigger, container, reusedGlobal, cancel() {
      clearTimeout(previewTimer);
      stopRequest();
    }};
    if (container) container.tools.append(trigger);
    else if (!reusedGlobal) {
      if (report) {
        const h1 = $("h1");
        if (h1) h1.after(trigger, saved);
        else ($("header") || document.body).prepend(trigger);
      } else $(".dm-coverintro .dm-tools")?.prepend(trigger);
    } else if (report) {
      const h1 = $("h1");
      if (h1) h1.after(saved);
    }
    (container?.dialog || document.body).append(panel);
    get(".ask-icon").append(icon("ai"));
    get(".ask-about").textContent = "About " + title;
    get(".ask-head").append(button("Conversation history", toggleHistory, "", "clock", true),
      button("Close Ask ACT", close, "", "close", true));
    if (config.vmware === "1" && typeof window.askActMountSwitch === "function") {
      window.askActMountSwitch(panel, get(".ask-scope-bar"), trigger, close, title, chat);
    }
    dressWindow(panel, close);
    get("summary").prepend(icon("lock"));
    for (const prompt of prompts(title, pageKind)) {
      get(".ask-prompts").append(button(prompt, () => send(prompt)));
    }
    box.placeholder = "Ask about this " + (pageKind === "actions" ? "Actions page" : pageKind) + "…";
    const submit = button("Send", () => send(box.value), "ask-primary", "send");
    const stop = button("■ Stop", stopRequest);
    stop.hidden = true;
    get(".ask-write .ask-line").append(stop, submit);
    box.onkeydown = e => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        send(box.value);
      }
    };
    let request, items = [], blocked = false, lastContext, previewTimer, generation = 0;
    let lastAnswerId = "", warnedOnce = false;
    const rowLastId = new Map();
    const inlineListeners = [];
    const turnsData = [];
    const notifyInline = () => { for (const fn of inlineListeners) { try { fn(); } catch {} } };
    const startOverPage = () => {
      lastAnswerId = ""; warnedOnce = false; turnsData.length = 0; rowLastId.clear();
      if (fuBar) fuBar.hidden = true;
      clearPageMarks();
      thread.replaceChildren(el("b", "", "Suggested questions"));
      const pw = el("div", "ask-prompts");
      for (const p of prompts(title, pageKind)) pw.append(button(p, () => send(p)));
      thread.append(pw);
      notifyInline();
    };
    const fuReset = get(".ask-fu-reset");
    if (fuReset) fuReset.onclick = startOverPage;
    const disconnected = "SA-ASK-05: Connection interrupted. Try again.";
    function parseRowKey(rk) {
      if (typeof rk !== "string" || !rk) return null;
      const idx = rk.indexOf(":");
      if (idx <= 0 || idx === rk.length - 1) return null;
      const knd = rk.slice(0, idx), ky = rk.slice(idx + 1);
      if (!["job", "actions", "approval"].includes(knd)) return null;
      return {kind: knd, key: ky};
    }
    function post(path, values, pageOverride) {
      return fetch(endpoint + path, {
        method: "POST",
        headers: {"Content-Type": "application/json", "X-Portal-Token": config.token},
        body: JSON.stringify({...(pageOverride || page), ...values})
      });
    }
    async function update(path, data, pageOverride) {
      try {
        const response = await post(path, data, pageOverride);
        if (response.ok) return true;
        error.textContent = (await response.json()).error;
      } catch { error.textContent = disconnected; }
      return false;
    }
    function displayContext(ids) {
      if (container) {
        const {description, ...selectors} = container.scope(ids);
        get(".ask-context span").textContent = description;
        return selectors;
      }
      if (isCtxPage) {
        const desc = pageKind === "job" ? "this job's status, hosts, steps, answers and redacted output" :
                     pageKind === "actions" ? "the actions you may open on this page" :
                     "the approvals you may decide or started";
        get(".ask-context span").textContent = desc;
        return {filters: ""};
      }
      const {description, filters, selection} = scope();
      get(".ask-context span").textContent = description;
      if (chat.row) {
        get(".ask-context span").append(button("Clear selection", () => {
          chat.row = null;
          displayContext();
          preview();
        }, "ask-link"));
      }
      return {filters, selection};
    }
    function evidence(data) {
      const files = (data.files || []).map(f => f.id + " · " + f.name + " · " + f.state);
      return (files.length ? files.join("\n") + "\n\n" : "") + (data.text || data.error);
    }
    function preview() {
      clearTimeout(previewTimer);
      const seq = ++generation;
      if (!sent.open || request || blocked || current !== chat) return;
      if (lastContext && !box.value) {
        payload.textContent = evidence(lastContext);
        sent.querySelector("small").textContent = "Last question sent to ACT";
        return;
      }
      payload.textContent = "";
      sent.querySelector("small").textContent = "Preview · Not yet sent to ACT";
      previewTimer = setTimeout(async () => {
        try {
          const prevFields = lastAnswerId ? {previous_id: lastAnswerId} : {};
          const res = await post("/preview", {...displayContext(), ...prevFields, question: box.value});
          const data = await res.json();
          if (seq !== generation) return;
          payload.textContent = evidence(data);
          get(".ask-cut").textContent = data.notice || "";
        } catch { if (seq === generation) payload.textContent = disconnected; }
      }, 350);
    }
    sent.ontoggle = box.oninput = preview;
    function open() {
      panel.hidden = false;
      setOpen(panel, true);
      trigger.setAttribute("aria-expanded", "true");
      if (!request) { displayContext(); preview(); }
      if (!history.hidden) toggleHistory();
      focusIn(panel);
      refresh();
    }
    async function refresh() {
      try {
        const res = await fetch(endpoint + "/history?" + new URLSearchParams(page));
        const data = await res.json();
        if (data.error || blocked) {
          error.textContent = data.error || "";
          blocked = !!data.error;
          busy(!!request);
        }
        items = data.history || [];
        if (report) {
          const count = items.filter(item => item.saved).length;
          saved.hidden = !count;
          saved.replaceChildren(icon("save"), count + " saved");
        }
        if (!history.hidden) showHistory();
      } catch { error.textContent = "SA-ASK-06: History unavailable."; }
    }
    function toggleHistory() {
      history.hidden = !history.hidden;
      thread.hidden = composer.hidden = !history.hidden;
      if (!history.hidden) { showHistory(); refresh(); }
      else box.focus();
    }
    function showHistory() {
      history.replaceChildren(el("strong", "", "Page history"), button("Back to chat", toggleHistory, "ask-link"),
        el("p", "", "Names hidden in history."));
      if (!items.length) history.append(el("p", "", "No questions on this page yet."));
      for (const item of items) {
        const entry = el("details", "ask-entry"), reply = el("div", "ask-reply");
        entry.append(el("summary", "", item.question), el("small", "", (item.saved ? "Saved to this run · " : "") + item.at),
          reply);
        const cardRes = renderCards(reply, item.answer, item.cards || null, {maxRow: rows.length, showSource});
        const refsEl = el("div", "ask-refs");
        if (cardRes.format !== "cards") {
          reply.replaceChildren();
          const links = citations(reply, null, [], fleetIds.get(item.id));
          links.append(item.answer);
          actions(entry, item, links.refs);
        } else {
          actions(entry, item, refsEl);
        }
        history.append(entry);
      }
    }
    function actions(parent, item, refs, pageOverride) {
      const bar = el("div", "ask-actions");
      const copy = button("Copy", async () => {
        try { await navigator.clipboard.writeText(item.answer); copy.textContent = "Copied"; }
        catch { copy.textContent = "Copy unavailable"; }
      }, "", "copy");
      bar.append(copy);
      if (quote) bar.append(button("Quote into Discussion", () => {
        if (current !== chat || !$("#dm-body")) return;
        close();
        quote("Ask ACT — " + item.question + "\n" + item.answer);
      }, "ask-link"));
      if (report && config.write === "1" && !item.shared) {
        const save = button(item.saved ? "Saved to this run" : "Save to this run", async () => {
          if (await update("/save", {id: item.id}, pageOverride)) {
            save.disabled = true;
            save.textContent = "Saved to this run";
            refresh();
          }
        }, "ask-link", "save");
        save.disabled = item.saved;
        bar.append(save);
      }
      if (!item.shared) {
        const rateRow = el("div", "ask-rate-row");
        rateRow.append(el("span", "", "Was this useful?"));
        for (const [rating, lbl] of [[1, "Helpful"], [-1, "Not helpful"]]) {
          const vote = button(lbl, async () => {
            if (await update("/rate", {id: item.id, rating}, pageOverride)) {
              rateRow.querySelectorAll("[aria-pressed]").forEach(b => b.setAttribute("aria-pressed", String(b === vote)));
            }
          }, "", rating === 1 ? "up" : "down");
          vote.setAttribute("aria-pressed", String(item.rating === rating));
          rateRow.append(vote);
        }
        parent.append(refs, bar, rateRow);
        return;
      }
      parent.append(refs, bar);
    }
    if (report) {
      refresh();
      for (const name of ["input", "change", "click"]) {
        document.addEventListener(name, e => {
          if (panel.hidden || request || panel.contains(e.target) || trigger.contains(e.target)) return;
          clearTimeout(chat.syncTimer);
          chat.syncTimer = setTimeout(() => { displayContext(); preview(); }, 180);
        });
      }
    }
    function busy(on) {
      panel.setAttribute("aria-busy", String(on));
      box.disabled = submit.disabled = on || blocked;
      get(".ask-prompts").querySelectorAll("button").forEach(b => b.disabled = on || blocked);
      submit.hidden = on;
      stop.hidden = !on;
    }
    async function stopRequest() {
      if (!request || request.stopped) return;
      const active = request;
      active.stopped = true;
      active.status.finish("stopped");
      if (!active.revealing) await update("/stop", {request_id: active.request_id});
    }
    async function send(question, inlineRowKey) {
      if (request || blocked || !question.trim()) return;
      const active = request = {request_id: Array.from(crypto.getRandomValues(new Uint32Array(4))).join("-")};
      ++generation;
      clearTimeout(previewTimer);
      busy(true);
      error.textContent = payload.textContent = get(".ask-cut").textContent = "";
      const turn = el("div", "ask-turn"), reply = el("div", "ask-reply");
      turn.append(el("div", "ask-query", question), reply);
      const status = active.status = progress(turn, reply);
      thread.append(turn);
      scrollToTurnTop(thread, turn);
      box.value = "";
      const rec = {question, text: "", cards: null, id: "", error: "", rowKey: inlineRowKey || "", done: false};
      turnsData.push(rec);
      notifyInline();
      let done = false, failure;
      const rowTarget = parseRowKey(inlineRowKey);
      const prevId = rowTarget ? (rowLastId.get(inlineRowKey) || "") : lastAnswerId;
      try {
        const ids = container && key === "fleet" ? new Map() : undefined;
        const prevFields = prevId ? {previous_id: prevId} : {};
        const reqSel = rowTarget ? {filters: ""} : displayContext(ids);
        const res = await post("", {...reqSel, ...prevFields, question, request_id: active.request_id}, rowTarget);
        if (!res.ok) {
          failure = (await res.json()).error;
          rec.error = failure;
          return;
        }
        await stream(res, async (event, data) => {
          if (event === "status") {
            status.update(data);
            if (active.stopped && !active.retried) {
              active.retried = true;
              await update("/stop", {request_id: active.request_id}, rowTarget);
            }
          }
          if (event === "context") {
            lastContext = data;
            payload.textContent = evidence(data);
            get(".ask-cut").textContent = data.notice || "";
            sent.querySelector("small").textContent = "Last question sent to ACT";
          }
          if (event === "error" && !active.stopped) {
            failure = data.error;
            rec.error = failure;
          }
          if (event !== "answer") return;
          active.revealing = true;
          if (ids && data.id) fleetIds.set(data.id, ids);
          rec.text = data.text || "";
          rec.cards = data.cards || null;
          rec.id = data.id || "";
          rec.done = true;
          if (rowTarget) {
            if (data.id) rowLastId.set(inlineRowKey, data.id);
          } else {
            if (data.id) lastAnswerId = data.id;
            if (fuBar) {
              fuBar.hidden = !lastAnswerId;
              get(".ask-fu-lbl").textContent = lastContext?.fresh
                ? "New question - earlier filters not used. Follow-up uses the last answer"
                : "Follow-up uses the last answer";
            }
          }
          if (data.dropped_previous) {
            turn.append(el("div", "ask-card-note", "Previous answer could not be reused; started a fresh question."));
          }
          const cardRes = renderCards(reply, data.text, data.cards, {maxRow: rows.length, showSource});
          const refsEl = el("div", "ask-refs");
          if (cardRes.format !== "cards") {
            // Also preserve interactive citation links for legacy plain-text replies
            reply.replaceChildren();
            reply.append(el("span", "ask-plain-badge", "Shown as plain text"));
            const bodyP = el("div", "");
            const links = citations(bodyP, lastContext && lastContext.text, lastContext && lastContext.files, ids);
            links.append(data.text);
            reply.append(bodyP);
            refsEl.append(links.refs);
          }
          done = true;
          status.finish("done");
          if (!warnedOnce) {
            warnedOnce = true;
            turn.append(el("div", "ask-warn-once", "ACT can be wrong. Check a command before you run it; a job button only opens the Run form."));
          }
          actions(turn, {id: data.id, answer: data.text, question: data.question}, refsEl, rowTarget);
          scrollToTurnTop(thread, turn);
          notifyInline();
        });
      } catch { failure = disconnected; rec.error = failure; }
      finally {
        if (!done && !active.stopped) {
          status.finish("failed", failure || disconnected);
          box.value = question;
          notifyInline();
        }
        request = null;
        busy(false);
        if (!panel.hidden && !history.hidden) refresh();
        if (!panel.hidden && history.hidden) box.focus();
      }
    }
    chat.send = send;
    chat.turnsData = turnsData;
    chat.onInline = fn => inlineListeners.push(fn);
    chat.validHosts = contextHostsFromPage;
    chat.showSource = showSource;
    chat.renderInlineCard = (hostEl, rowKey, defaultQuestion) => {
      const card = el("div", "ask-onrow");
      const draw = () => {
        card.replaceChildren();
        const hd = el("div", "ask-onrow-head");
        hd.append(el("b", "", "Ask ACT"), el("span", "ask-muted", "this row"));
        const links = el("span", "ask-onrow-links");
        if (rowLastId.get(rowKey)) {
          links.append(button("Start over", () => {
            rowLastId.delete(rowKey);
            for (let i = turnsData.length - 1; i >= 0; i--) {
              if (turnsData[i].rowKey === rowKey) turnsData.splice(i, 1);
            }
            draw();
          }));
        }
        links.append(button("Open in the panel ↗", () => { if (chat.setMode) chat.setMode("page"); open(); }));
        links.append(button("Close", () => { card.remove(); }));
        hd.append(links);
        card.append(hd);
        const list = turnsData.filter(t => t.rowKey === rowKey);
        if (!list.length) card.append(el("p", "ask-muted", "Asking ACT…"));
        for (const t of list) {
          const tbox = el("div", "ask-turn");
          tbox.append(el("div", "ask-query", t.question));
          if (t.error) tbox.append(el("div", "ask-failed", "✗ " + t.error));
          else if (!t.done) tbox.append(el("div", "ask-muted", "Waiting for ACT…"));
          else {
            const rb = el("div", "ask-reply");
            renderCards(rb, t.text, t.cards, {maxRow: rows.length, showSource});
            tbox.append(rb);
          }
          card.append(tbox);
        }
        const frow = el("div", "ask-write");
        const finp = el("input", "");
        finp.type = "text";
        finp.maxLength = 4096;
        finp.placeholder = "Ask a follow-up…";
        finp.setAttribute("aria-label", "Follow-up question");
        const fbtn = button("Ask", () => {
          const q = finp.value.trim();
          if (q) { finp.value = ""; send(q, rowKey); }
        }, "ask-primary");
        finp.onkeydown = ev => { if (ev.key === "Enter") { ev.preventDefault(); fbtn.click(); } };
        frow.append(finp, fbtn);
        card.append(frow);
      };
      inlineListeners.push(() => { if (card.isConnected) draw(); });
      draw();
      if (!turnsData.some(t => t.rowKey === rowKey)) {
        send(defaultQuestion || ("Explain " + rowKey), rowKey);
      }
      return card;
    };
  }

  /* 1.188.0: Global Layout A fly-out for live VMware questions (every portal page, sessionStorage persistence) */
  const VM_STORE = "sa_act_vmware_chat_v1";
  const MARK_STORE = "sa_ask_mark_v1";
  const PAGE_ROWS = 10;

  // the tab outlives a card swap: another person's questions, rows and marks are dropped before anything is shown
  function dropOthersChat() {
    for (const key of [VM_STORE, MARK_STORE]) {
      try {
        const raw = sessionStorage.getItem(key);
        if (!raw) continue;
        let owner = "";
        try { owner = JSON.parse(raw).user; } catch {}
        if (!config.user || owner !== config.user) sessionStorage.removeItem(key);
      } catch {}
    }
  }
  dropOthersChat();

  function loadVmState() {
    try {
      const raw = sessionStorage.getItem(VM_STORE);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed && Array.isArray(parsed.turns)) return parsed;
      }
    } catch {}
    return {turns: [], lastReading: null, lastSummary: ""};
  }
  function saveVmState(st) {
    try { sessionStorage.setItem(VM_STORE, JSON.stringify({user: config.user, turns: st.turns.slice(-20), lastReading: st.lastReading, lastSummary: st.lastSummary})); } catch {}
  }

  function createVmController(opts) {
    const base = config.base;
    const token = config.token;
    const state = loadVmState();
    let meta = null, activeReq = null, openerEl = opts.opener || null;

    const wrap = el("div", "ask-vm-wrap");
    const vAbout = opts.aboutEl;
    const ctxBar = el("div", "ask-context");
    const ctxTxt = el("span", "", "Loading VI & NetApp live status…");
    const ctxCut = el("div", "ask-cut");
    const sentDet = el("details", "");
    const sentSum = el("summary", "", " What is sent");
    sentSum.prepend(icon("lock"));
    const sentSmall = el("small", "", "Rows are read by the portal and are not sent to the model.");
    const sentPre = el("pre", "", "");
    sentDet.append(sentSum, sentSmall, sentPre);
    ctxBar.append(el("b", "", "ACT sees "), ctxTxt, ctxCut, sentDet);

    const thread = el("div", "ask-thread");
    const histPane = el("div", "ask-history");
    histPane.hidden = true;
    const errBox = el("div", "ask-message");
    errBox.setAttribute("role", "alert");

    const followBar = el("div", "ask-follow-bar");
    followBar.hidden = true;
    const followTxt = el("span", "ask-follow-txt", "");
    const newConvBtn = button("Start over", startOver, "ask-link");
    followBar.append(followTxt, newConvBtn);

    const comp = el("div", "ask-compose");
    const write = el("div", "ask-write");
    const ta = el("textarea", "");
    ta.setAttribute("aria-label", "Ask ACT about VI & NetApp live");
    ta.rows = 1;
    ta.maxLength = 4096;
    ta.title = "Enter to send, Shift + Enter for a new line";
    ta.placeholder = "Ask about hosts, VMs, datastores, volumes, snapshots…";
    const foot = el("div", "ask-line");
    const stopBtn = button("■ Stop", stopActive);
    stopBtn.hidden = true;
    const sendBtn = button("Send", () => sendQuestion(ta.value), "ask-primary", "send");
    foot.append(stopBtn, sendBtn);
    write.append(ta, foot);
    const fine = el("div", "ask-fine", "Rows are read by the portal and are not sent to the model. ACT never launches jobs.");
    comp.append(followBar, write, fine);
    wrap.append(ctxBar, thread, histPane, errBox, comp);

    async function apiPost(path, payload) {
      return fetch(base + path, {
        method: "POST",
        headers: {"Content-Type": "application/json", "X-Portal-Token": token},
        body: JSON.stringify(payload),
      });
    }

    function updateHeader() {
      if (!vAbout) return;
      if (!meta) vAbout.textContent = "Live VMware data";
      else if (!meta.allowed) vAbout.textContent = "Live VMware data · Access required";
      else vAbout.textContent = "Live VMware data" + (meta.read_at ? " · read " + meta.read_at : "");
    }

    function updateContext() {
      if (!meta) { ctxTxt.textContent = "Checking access and live vCenter read…"; return; }
      if (!meta.allowed) { ctxTxt.textContent = "VI & NetApp access required for live VMware rows."; return; }
      const keyNote = meta.has_key ? "" : " · No model key (suggested questions still work)";
      ctxTxt.textContent = "Live vCenter read" + (meta.read_at ? " at " + meta.read_at : " (not read yet)") + keyNote;
      if (meta.stale_warnings && meta.stale_warnings.length) {
        ctxCut.textContent = meta.stale_warnings[0];
      } else {
        ctxCut.textContent = "";
      }
    }

    // answers kept in this tab whose page the person may no longer open go before anything is shown
    function dropLostPages() {
      if (!Array.isArray(meta.allowed_pages)) return;
      const kept = state.turns.filter(t => t.error || (Array.isArray(t.pages) && t.pages.length && t.pages.every(p => meta.allowed_pages.includes(p))));
      if (kept.length === state.turns.length) return;
      state.turns = kept;
      state.lastReading = null;
      state.lastSummary = "";
      try { sessionStorage.removeItem(MARK_STORE); } catch {}
      saveVmState(state);
    }

    async function loadMeta() {
      try {
        const res = await fetch(base + "api/ask-act/vmware/meta", {cache: "no-store"});
        meta = await res.json();
      } catch {
        meta = {allowed: false, message: "SA-ASK-05: Could not check Ask ACT status.", suggestions: [], request_item: null};
      }
      dropLostPages();
      updateHeader();
      updateContext();
      renderThread();
    }

    async function refreshPreview() {
      if (!sentDet.open || !meta || !meta.allowed) return;
      try {
        const res = await apiPost("api/ask-act/vmware", {action: "preview", question: ta.value, reading: state.lastReading});
        const data = await res.json();
        sentPre.textContent = data.text || data.error || "";
        sentSmall.textContent = data.notice || "Zero vCenter rows sent to the model";
      } catch {
        sentPre.textContent = "SA-ASK-05: Preview unavailable.";
      }
    }
    sentDet.ontoggle = refreshPreview;
    ta.oninput = () => { delete ta.dataset.askKey; if (sentDet.open) refreshPreview(); };

    function renderAccessForm(parent, reqItem, introText) {
      const box = el("div", "ask-denied-card");
      box.append(el("p", "ask-denied-msg", introText || "You do not have access to this item."));
      if (!reqItem) { parent.append(box); return; }
      const toggle = button("Ask for access", () => {
        form.hidden = !form.hidden;
        if (!form.hidden) reason.focus();
      }, "ask-primary");
      const form = el("div", "ask-req-inline");
      form.hidden = true;
      const reason = el("textarea", "");
      reason.rows = 2;
      reason.maxLength = 300;
      reason.placeholder = "Optional reason (max 300 characters)";
      reason.setAttribute("aria-label", "Reason for access request");
      const status = el("div", "ask-req-status");
      status.setAttribute("role", "status");
      const sub = button("Send request", async () => {
        sub.disabled = true;
        status.textContent = "Sending…";
        try {
          const res = await apiPost("api/access-requests", {
            item_kind: reqItem.kind,
            item_key: reqItem.key,
            reason: reason.value,
          });
          const data = await res.json();
          if (res.ok) {
            status.className = "ask-req-status ok";
            status.textContent = data.message || "Request sent. Track it in My access.";
            reason.value = "";
            toggle.disabled = true;
            toggle.textContent = "Requested";
            form.hidden = true;
          } else {
            status.className = "ask-req-status bad";
            status.textContent = data.error || "Could not send request.";
          }
        } catch {
          status.className = "ask-req-status bad";
          status.textContent = "SA-ASK-05: Connection interrupted.";
        } finally {
          sub.disabled = false;
        }
      }, "ask-primary");
      form.append(reason, sub);
      box.append(toggle, form, status);
      parent.append(box);
    }

    function renderJobCard(parent, card) {
      if (card.denied) {
        renderAccessForm(parent, card.request_item, card.template + ": " + (card.desc || "You do not have access to this template."));
        return;
      }
      if (!card.available) {
        parent.append(el("div", "ask-nojob", "No job for this yet"));
        return;
      }
      const box = el("div", "ask-job-card");
      if ((card.badges || []).includes("Changes things")) {
        box.append(el("div", "ask-job-eye", "ACT cannot do this itself"));
      }
      const head = el("div", "ask-job-head");
      head.append(el("strong", "", card.title || card.template));
      for (const b of card.badges || []) {
        const cls = b === "Changes things" ? "ask-badge warn" : b === "Needs approval" ? "ask-badge info" : "ask-badge";
        head.append(el("span", cls, b));
      }
      box.append(head);
      if (card.desc) box.append(el("p", "ask-job-desc", card.desc));
      if (card.prefill_summary && card.prefill_summary.length) {
        const tbl = el("table", "ask-job-kv");
        const tb = el("tbody", "");
        for (const [k, v] of card.prefill_summary) {
          const tr = el("tr", "");
          tr.append(el("th", "", String(k)), el("td", "", String(v)));
          tb.append(tr);
        }
        tbl.append(tb);
        box.append(tbl);
      }
      const acts = el("div", "ask-job-acts");
      if (card.can_run && card.run_url) {
        const a = el("a", "ask-btn-link ask-primary", "Fill in the Run form");
        a.href = card.run_url;
        acts.append(a);
      } else if (card.request_item) {
        const reqWrap = el("div", "ask-job-req");
        renderAccessForm(reqWrap, card.request_item, card.available ? "View-only access. Request Run access to launch." : "Not yet published in AAP.");
        box.append(reqWrap);
      }
      if (card.last_report && card.last_report.url) {
        const rep = el("a", "ask-btn-link", "Last report" + (card.last_report.when ? " (" + card.last_report.when + ")" : ""));
        rep.href = card.last_report.url;
        acts.append(rep);
      }
      if (acts.childNodes.length) box.append(acts);
      if (card.can_run) box.append(el("div", "ask-job-foot", "ACT does not start jobs. You press Run on the next page."));
      parent.append(box);
    }

    function renderBarCell(val, col) {
      const num = typeof val === "number" ? val : parseFloat(val);
      if (!isFinite(num)) return el("span", "ask-muted", "—");
      const warn = col.warn != null ? Number(col.warn) : (col.limit != null ? Number(col.limit) : 85);
      const crit = col.crit != null ? Number(col.crit) : warn;
      const pct = Math.max(0, Math.min(100, num));
      const lvl = num >= crit ? "crit" : num >= warn ? "warn" : "ok";
      const lbl = col.limit != null ? (num <= col.limit ? "OK" : "Over") : (lvl === "crit" ? "Critical" : lvl === "warn" ? "Warning" : "OK");
      const box = el("div", "ask-bar-cell");
      const trk = el("div", "ask-bar-trk");
      const fill = el("div", "ask-bar-fill " + lvl);
      fill.style.width = pct.toFixed(1) + "%";
      const lim = el("span", "ask-bar-lim");
      lim.style.left = Math.max(2, Math.min(98, warn)).toFixed(1) + "%";
      lim.title = "Limit: " + warn + "%";
      trk.append(fill, lim);
      box.append(trk, el("span", "ask-bar-val " + lvl, num.toFixed(1) + "% " + lbl));
      return box;
    }

    function renderHowto(parent, {howto, note}) {
      const reply = el("div", "ask-reply ask-plain");
      const lines = [];
      if (howto.title) {
        const title = el("div", "");
        title.append(el("strong", "", howto.title));
        reply.append(title);
        lines.push(howto.title);
      }
      if (howto.answer) {
        reply.append(el("p", "", howto.answer));
        lines.push(howto.answer);
      }
      for (const [label, items, numbered] of [["Check first", howto.before], ["Steps", howto.steps, true], ["Then check", howto.after]]) {
        if (!Array.isArray(items) || !items.length) continue;
        const list = el(numbered ? "ol" : "ul", "");
        lines.push("", label);
        items.forEach((text, i) => {
          list.append(el("li", "", text));
          lines.push((numbered ? (i + 1) + ". " : "- ") + text);
        });
        reply.append(el("strong", "", label), list);
      }
      reply.append(el("div", "ask-muted", note));
      lines.push("", note);
      const acts = el("div", "ask-actions");
      const copy = button("Copy", async () => {
        try { await navigator.clipboard.writeText(lines.join("\n")); copy.textContent = "Copied"; }
        catch { copy.textContent = "Copy unavailable"; }
      }, "", "copy");
      acts.append(copy);
      parent.append(reply, acts);
    }

    function renderTurn(turn) {
      const card = el("div", "ask-turn");
      card.append(el("div", "ask-query", turn.question || ""));
      if (turn.error) {
        card.append(el("div", "ask-failed", "✗ " + turn.error));
        return card;
      }
      const metaLine = [];
      if (turn.model) metaLine.push(turn.model === "stored" ? "Stored query" : turn.model === "local" ? "Filtered locally" : turn.model === "guard" ? "Read-only guard" : turn.model);
      if (turn.read_at) metaLine.push("read " + turn.read_at);
      if (turn.has_stale) metaLine.push("stale source");
      if (metaLine.length) card.append(el("div", "ask-meta-line", metaLine.join(" · ")));
      if (turn.howto) renderHowto(card, turn);
      else if (turn.sentence) card.append(el("div", "ask-reply", turn.sentence));

      if (turn.chips && turn.chips.length) {
        const chipBar = el("div", "ask-chip-bar");
        chipBar.append(el("span", "ask-chip-lbl", "How I read it:"));
        for (const ch of turn.chips) {
          const pill = el("span", "ask-chip", ch.label);
          if (ch.removable && turn.reading) {
            const x = button("×", () => rerunWithoutChip(turn.reading, ch.id, turn.question), "ask-chip-x");
            x.title = "Remove filter: " + ch.label;
            x.setAttribute("aria-label", "Remove filter " + ch.label);
            pill.append(x);
          }
          chipBar.append(pill);
        }
        card.append(chipBar);
      }

      if (turn.columns && turn.columns.length && turn.rows) {
        const tblBox = el("div", "ask-tbl-box");
        if (turn.title) tblBox.append(el("div", "ask-tbl-hd", turn.title + " (" + turn.total + (turn.total === 1 ? " row)" : " rows)")));
        const sortSt = turn._sort || {idx: -1, dir: 1};
        const rowsWithMeta = turn.rows.map((r, i) => ({r, m: (turn.row_meta && turn.row_meta[i]) || {}}));
        if (sortSt.idx >= 0) {
          rowsWithMeta.sort((a, b) => {
            const av = a.r[sortSt.idx], bv = b.r[sortSt.idx];
            const an = typeof av === "number" ? av : (String(av || "").match(/^-?\d+(\.\d+)?$/) ? Number(av) : NaN);
            const bn = typeof bv === "number" ? bv : (String(bv || "").match(/^-?\d+(\.\d+)?$/) ? Number(bv) : NaN);
            if (!isNaN(an) && !isNaN(bn)) return (an - bn) * sortSt.dir;
            return String(av || "").localeCompare(String(bv || "")) * sortSt.dir;
          });
        }
        const tbl = el("table", "ask-tbl");
        const thead = el("thead", "");
        const htr = el("tr", "");
        turn.columns.forEach((col, idx) => {
          const arrow = sortSt.idx === idx ? (sortSt.dir === 1 ? " ▲" : " ▼") : " ↕";
          const th = el("th", "");
          const sb = button((col.label || col.key) + arrow, () => {
            if (sortSt.idx === idx) turn._sort = {idx, dir: -sortSt.dir};
            else turn._sort = {idx, dir: 1};
            renderThread();
          }, "ask-sort-btn");
          th.append(sb);
          htr.append(th);
        });
        thead.append(htr);
        const tbody = el("tbody", "");
        const showAll = !!turn._showAll;
        const vis = showAll ? rowsWithMeta : rowsWithMeta.slice(0, PAGE_ROWS);
        for (const item of vis) {
          const tr = el("tr", item.m.stale ? "ask-row-stale" : "");
          if (item.m.stale && item.m.stale_at) tr.title = "Last good read from " + item.m.stale_at + " (SA-ASK-13)";
          turn.columns.forEach((col, idx) => {
            const val = item.r[idx];
            const td = el("td", col.key === "site" ? "ask-col-nowrap" : "");
            td.dataset.label = col.label || col.key;
            if (col.type === "bar") td.append(renderBarCell(val, col));
            else {
              td.textContent = val === null || val === undefined || val === "" ? "—" : String(val);
              if (idx === 0 && item.m.stale) td.append(el("span", "ask-stale-tag", " stale " + (item.m.stale_at || "")));
            }
            tr.append(td);
          });
          tbody.append(tr);
        }
        tbl.append(thead, tbody);
        tblBox.append(tbl);
        if (turn.limits_note) tblBox.append(el("div", "ask-limits-note", turn.limits_note));
        if (rowsWithMeta.length > PAGE_ROWS) {
          const moreBtn = button(showAll ? "Show fewer" : "Show more (" + (rowsWithMeta.length - PAGE_ROWS) + " more)", () => {
            turn._showAll = !showAll;
            renderThread();
          }, "ask-link ask-show-more");
          tblBox.append(moreBtn);
        }
        card.append(tblBox);
        fitTable(tblBox);
      }

      if (turn.count_by && turn.count_by.rows && turn.count_by.rows.length) {
        const cbTbl = el("table", "ask-tbl ask-cb-tbl");
        const ch = el("tr", "");
        ch.append(el("th", "", turn.count_by.label || "Group"), el("th", "", "Count"));
        const cbBody = el("tbody", "");
        for (const [k, v] of turn.count_by.rows) {
          const tr = el("tr", "");
          tr.append(el("td", "", String(k)), el("td", "", String(v)));
          cbBody.append(tr);
        }
        cbTbl.append(el("thead", "", ""), cbBody);
        cbTbl.querySelector("thead").append(ch);
        card.append(cbTbl);
      }

      if (turn.reading && turn.rows && turn.rows.length) {
        const acts = el("div", "ask-actions");
        if (turn.can_mark && turn.mark_keys && turn.mark_keys.length) {
          acts.append(button("Show these on VI & NetApp", () => {
            const payload = {user: config.user, keys: turn.mark_keys, summary: turn.mark_summary || turn.title || ""};
            try { sessionStorage.setItem(MARK_STORE, JSON.stringify(payload)); } catch {}
            if (typeof window.viNetAppMark === "function") {
              window.viNetAppMark(payload);
              opts.close();
            } else {
              window.location.href = base + "ops#vmware";
            }
          }));
        }
        acts.append(button("Download CSV", () => downloadCsv(turn.reading)));
        const copyBtn = button("Copy", async () => {
          const lines = [turn.sentence || ""];
          if (turn.columns && turn.rows) {
            lines.push(turn.columns.map(c => c.label).join("\t"));
            for (const r of turn.rows) lines.push(r.join("\t"));
          }
          try { await navigator.clipboard.writeText(lines.join("\n")); copyBtn.textContent = "Copied"; }
          catch { copyBtn.textContent = "Copy unavailable"; }
        }, "", "copy");
        acts.append(copyBtn);
        card.append(acts);
      }

      if (turn.alt_suggestion && meta && meta.suggestions) {
        const alt = meta.suggestions.find(s => s.id === turn.alt_suggestion);
        if (alt) {
          card.append(button(alt.label, () => sendSuggestion(alt), "ask-alt-sugg"));
        }
      }

      if (turn.job_cards && turn.job_cards.length) {
        for (const jc of turn.job_cards) renderJobCard(card, jc);
      }
      if (turn.id) {
        const rateRow = el("div", "ask-rate-row");
        rateRow.append(el("span", "", "Was this useful?"));
        for (const [rating, lbl] of [[1, "Helpful"], [-1, "Not helpful"]]) {
          const vb = button(lbl, async () => {
            const res = await apiPost("api/ask-act/rate", {kind: "vmware", key: "live", id: turn.id, rating}).catch(() => null);
            if (res && res.ok) {
              turn._rating = rating;
              rateRow.querySelectorAll("[aria-pressed]").forEach(b => b.setAttribute("aria-pressed", String(b === vb)));
            }
          }, "", rating === 1 ? "up" : "down");
          vb.setAttribute("aria-pressed", String(turn._rating === rating));
          rateRow.append(vb);
        }
        card.append(rateRow);
      }
      return card;
    }

    function renderThread() {
      thread.replaceChildren();
      errBox.textContent = "";
      if (!meta) {
        thread.append(el("p", "ask-muted", "Loading…"));
        comp.hidden = true;
        return;
      }
      if (!meta.allowed) {
        comp.hidden = true;
        renderAccessForm(thread, meta.request_item, meta.message || "Ask ACT live VMware questions require access to the VI & NetApp page.");
        return;
      }
      comp.hidden = false;
      if (meta.suggestions && meta.suggestions.length) {
        thread.append(el("b", "", "Suggested questions"));
        const pWrap = el("div", "ask-prompts");
        for (const s of meta.suggestions) {
          const b = button(s.label, () => sendSuggestion(s));
          if (s.kind === "job") b.title = "Opens job report / approval workflow card";
          pWrap.append(b);
        }
        thread.append(pWrap);
      }
      for (const t of state.turns) thread.append(renderTurn(t));
      if (state.lastSummary) {
        followBar.hidden = false;
        const latest = state.turns[state.turns.length - 1];
        followTxt.textContent = "Follow-ups use: " + state.lastSummary;
        const previous = state.turns[state.turns.length - 2];
        if (latest?.fresh && Object.keys(previous?.reading || {}).length) {
          followTxt.prepend(el("strong", "", "New question - earlier filters not used"), el("br", ""));
        }
      } else {
        followBar.hidden = true;
      }
      if (state.turns.length && thread.lastElementChild) {
        scrollToTurnTop(thread, thread.lastElementChild);
      }
    }

    function setBusy(on) {
      ta.disabled = sendBtn.disabled = on;
      sendBtn.hidden = on;
      stopBtn.hidden = !on;
      thread.querySelectorAll(".ask-prompts button").forEach(b => b.disabled = on);
    }

    async function stopActive() {
      if (!activeReq) return;
      const rid = activeReq.rid;
      activeReq.stopped = true;
      await apiPost("api/ask-act/stop", {kind: "vmware", key: "live", request_id: rid}).catch(() => {});
    }

    function pushTurn(data) {
      state.turns.push(data);
      if (!data.howto && data.reading && !data.error) {
        state.lastReading = data.reading;
        state.lastSummary = data.reading.ask_key ? data.question : (data.chips || []).map(c => c.label).join(", ") || data.title || "";
      }
      saveVmState(state);
      renderThread();
    }

    async function downloadCsv(query) {
      try {
        const res = await apiPost("api/ask-act/vmware/csv", {query});
        if (!res.ok) {
          const err = await res.json().catch(() => ({}));
          errBox.textContent = err.error || "CSV export denied.";
          return;
        }
        const blob = await res.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = "vmware-ask.csv";
        document.body.append(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      } catch {
        errBox.textContent = "SA-ASK-05: CSV download failed.";
      }
    }

    async function sendSuggestion(s) {
      if (activeReq) return;
      setBusy(true);
      try {
        const res = await apiPost("api/ask-act/vmware", {action: "suggestion", suggestion_id: s.id, question: s.question});
        const data = await res.json();
        if (!res.ok) pushTurn({question: s.question, error: data.error || "Request failed."});
        else pushTurn(data);
      } catch {
        pushTurn({question: s.question, error: "SA-ASK-05: Connection interrupted."});
      } finally {
        setBusy(false);
        ta.focus();
      }
    }

    async function rerunWithoutChip(reading, chipId, origQuestion) {
      if (activeReq) return;
      setBusy(true);
      try {
        const res = await apiPost("api/ask-act/vmware", {action: "rerun", reading, remove_chip: chipId, question: origQuestion});
        const data = await res.json();
        if (!res.ok) pushTurn({question: origQuestion, error: data.error || "Filter update failed."});
        else pushTurn(data);
      } catch {
        pushTurn({question: origQuestion, error: "SA-ASK-05: Connection interrupted."});
      } finally {
        setBusy(false);
      }
    }

    async function sendQuestion(qText) {
      const q = String(qText || "").trim();
      if (!q || activeReq) return;
      const askKey = ta.dataset.askKey;
      delete ta.dataset.askKey;
      ta.value = "";
      const rid = Array.from(crypto.getRandomValues(new Uint32Array(4))).join("-");
      const req = activeReq = {rid, stopped: false};
      setBusy(true);
      errBox.textContent = "";
      const liveTurn = el("div", "ask-turn");
      liveTurn.append(el("div", "ask-query", q));
      const waitNote = el("div", "ask-muted", "Reading question…");
      liveTurn.append(waitNote);
      thread.append(liveTurn);
      thread.scrollTop = thread.scrollHeight;
      try {
        const res = await apiPost("api/ask-act/vmware", {
          action: "ask",
          question: q,
          ask_key: askKey,
          reading: state.lastReading,
          request_id: rid,
        });
        const ctype = (res.headers.get("Content-Type") || "").toLowerCase();
        if (ctype.includes("text/event-stream")) {
          let handled = false;
          await stream(res, async (event, data) => {
            if (event === "status" && data.text) waitNote.textContent = data.text;
            if (event === "context") {
              sentPre.textContent = data.text || "";
              sentSmall.textContent = data.notice || "Zero vCenter rows sent to the model";
            }
            if (event === "error") {
              handled = true;
              pushTurn({question: q, error: data.error || "Error."});
            }
            if (event === "answer") {
              handled = true;
              pushTurn(data);
            }
          });
          if (!handled && req.stopped) pushTurn({question: q, error: "SA-ASK-04: Stopped."});
        } else {
          const data = await res.json();
          if (!res.ok) pushTurn({question: q, error: data.error || "Request failed."});
          else pushTurn(data);
        }
      } catch {
        pushTurn({question: q, error: req.stopped ? "SA-ASK-04: Stopped." : "SA-ASK-05: Connection interrupted."});
      } finally {
        activeReq = null;
        setBusy(false);
        ta.focus();
      }
    }

    function startOver() {
      state.turns = [];
      state.lastReading = null;
      state.lastSummary = "";
      saveVmState(state);
      renderThread();
      ta.focus();
    }

    async function toggleHistory() {
      histPane.hidden = !histPane.hidden;
      thread.hidden = comp.hidden = !histPane.hidden;
      if (histPane.hidden) { ta.focus(); return; }
      histPane.replaceChildren(el("strong", "", "VI & NetApp Ask history"), button("Back to chat", toggleHistory, "ask-link"));
      if (!meta || !meta.allowed) { histPane.append(el("p", "ask-muted", "VI & NetApp access required.")); return; }
      try {
        const res = await fetch(base + "api/ask-act/history?" + new URLSearchParams({kind: "vmware", key: "live"}));
        const data = await res.json();
        const items = data.history || [];
        if (!items.length) histPane.append(el("p", "ask-muted", "No live questions yet."));
        for (const it of items) {
          const det = el("details", "ask-entry");
          det.append(el("summary", "", it.question || ""), el("small", "", it.at || ""));
          let parsedTbl = null, guidance = null;
          if (typeof it.answer === "string" && it.answer.trim().startsWith("{")) {
            try {
              const obj = JSON.parse(it.answer);
              if (obj?.kind === "howto" && obj.howto) guidance = obj;
              if (obj && obj.kind === "table" && Array.isArray(obj.columns) && Array.isArray(obj.rows)) parsedTbl = obj;
            } catch {}
          }
          if (guidance) {
            renderHowto(det, guidance);
          } else if (parsedTbl) {
            if (parsedTbl.sentence) det.append(el("div", "ask-reply", parsedTbl.sentence));
            const tblBox = el("div", "ask-tbl-box");
            if (parsedTbl.title) tblBox.append(el("div", "ask-tbl-hd", parsedTbl.title + (parsedTbl.total != null ? " (" + parsedTbl.total + ")" : "")));
            const tbl = el("table", "ask-tbl"), th = el("thead", ""), htr = el("tr", ""), tb = el("tbody", "");
            for (const c of parsedTbl.columns) htr.append(el("th", "", c.label || c.key || ""));
            th.append(htr);
            for (const r of parsedTbl.rows.slice(0, PAGE_ROWS)) {
              const tr = el("tr", "");
              parsedTbl.columns.forEach((c, idx) => {
                const td = el("td", c.key === "site" ? "ask-col-nowrap" : "");
                td.dataset.label = c.label || c.key;
                if (c.type === "bar") td.append(renderBarCell(r[idx], c));
                else td.textContent = r[idx] === null || r[idx] === undefined || r[idx] === "" ? "—" : String(r[idx]);
                tr.append(td);
              });
              tb.append(tr);
            }
            tbl.append(th, tb);
            tblBox.append(tbl);
            if (parsedTbl.limits_note) tblBox.append(el("div", "ask-limits-note", parsedTbl.limits_note));
            det.append(tblBox);
            fitTable(tblBox);
          } else {
            det.append(el("div", "ask-reply", it.answer || ""));
          }
          histPane.append(det);
        }
      } catch {
        histPane.append(el("p", "ask-failed", "SA-ASK-06: History unavailable."));
      }
    }

    ta.onkeydown = e => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        sendQuestion(ta.value);
      }
    };

    return {wrap, loadMeta, toggleHistory, startOver, stopActive, focusInput: () => ta.focus()};
  }

  window.askActMountSwitch = (panel, scopeBar, trigger, closeFn, pageTitle, chatObj) => {
    const aboutEl = panel.querySelector(".ask-about");
    const pageEls = [panel.querySelector(".ask-context"), panel.querySelector(".ask-thread"), panel.querySelector(".ask-history"), panel.querySelector(".ask-message"), panel.querySelector(".ask-compose")];
    let vmCtrl = null, mode = "page";
    const head = panel.querySelector(".ask-head");
    const resetBtn = button("Start over", () => { if (vmCtrl && mode === "vmware") vmCtrl.startOver(); }, "ask-reset-btn");
    resetBtn.hidden = true;
    head.insertBefore(resetBtn, head.querySelector("button[title='Conversation history']"));

    const bPage = button("This page", () => setMode("page"), "ask-scope-btn");
    const bVm = button("VI & NetApp live", () => setMode("vmware"), "ask-scope-btn");
    scopeBar.hidden = false;
    scopeBar.append(bPage, bVm);

    function setMode(next) {
      mode = next;
      bPage.setAttribute("aria-pressed", String(mode === "page"));
      bVm.setAttribute("aria-pressed", String(mode === "vmware"));
      const isVm = mode === "vmware";
      resetBtn.hidden = !isVm;
      for (const node of pageEls) if (node) node.hidden = isVm || (node.classList.contains("ask-history"));
      if (isVm) {
        if (!vmCtrl) {
          vmCtrl = createVmController({panel, aboutEl, opener: trigger, close: closeFn});
          (panel.querySelector(".ask-main") || panel).append(vmCtrl.wrap);
          panel._askWatch?.(vmCtrl.wrap);
          vmCtrl.loadMeta();
        }
        vmCtrl.wrap.hidden = false;
        vmCtrl.focusInput();
      } else {
        if (vmCtrl) vmCtrl.wrap.hidden = true;
        if (aboutEl) aboutEl.textContent = "About " + pageTitle;
      }
    }
    if (chatObj) chatObj.setMode = setMode;
    setMode(config.page === "ops" ? "vmware" : "page");
    const globalBtn = document.getElementById("ask-global-trigger");
    if (globalBtn && (!chatObj || !chatObj.reusedGlobal)) {
      globalBtn.addEventListener("click", () => {
        if (panel.hidden) {
          trigger.click();
          setMode(config.page === "ops" || !hasPageContext ? "vmware" : "page");
        } else closeFn();
      });
    }
  };

  function attachGlobalOnly() {
    const globalBtn = document.getElementById("ask-global-trigger");
    if (!globalBtn || current) return;
    const panel = el("aside", "ask-panel");
    panel.hidden = true;
    panel.id = "ask-panel";
    panel.setAttribute("aria-label", "Ask ACT");
    const head = el("div", "ask-head ask-line");
    const iconBox = el("span", "ask-icon");
    iconBox.append(icon("ai"));
    const titleWrap = el("div", "ask-fill");
    const aboutEl = el("div", "ask-about", "VI & NetApp live");
    titleWrap.append(el("strong", "", "Ask ACT"), aboutEl);
    const vmCtrl = createVmController({panel, aboutEl, opener: globalBtn, close: closeGlobal});
    const resetBtn = button("Start over", () => vmCtrl.startOver(), "ask-reset-btn");
    const histBtn = button("Conversation history", () => vmCtrl.toggleHistory(), "", "clock", true);
    const closeBtn = button("Close Ask ACT", closeGlobal, "", "close", true);
    head.append(iconBox, titleWrap, resetBtn, histBtn, closeBtn);
    const main = el("div", "ask-main");
    main.append(vmCtrl.wrap);
    panel.append(head);
    panel.insertAdjacentHTML("beforeend", RAIL_HTML);
    panel.append(main);
    document.body.append(panel);
    dressWindow(panel, closeGlobal);

    function openGlobal() {
      vmCtrl.loadMeta();
      panel.hidden = false;
      setOpen(panel, true);
      globalBtn.setAttribute("aria-expanded", "true");
      vmCtrl.focusInput();
    }
    function closeGlobal() {
      vmCtrl.stopActive();
      panel.hidden = true;
      setOpen(panel, false);
      globalBtn.setAttribute("aria-expanded", "false");
      globalBtn.focus({preventScroll: true});
    }
    current = {key: "global-vmware", open: openGlobal, panel, trigger: globalBtn, cancel: () => vmCtrl.stopActive()};
    globalBtn.setAttribute("aria-controls", panel.id);
    globalBtn.addEventListener("click", () => { if (panel.hidden) openGlobal(); else closeGlobal(); });
  }

  // Row mount point: data-ask-key="<kind>:<id>" opens the card under the row sharing the same thread
  function mountAskRows() {
    if (!current || typeof current.renderInlineCard !== "function") return;
    for (const host of all("[data-ask-key]:not(script)")) {
      const rk = host.getAttribute("data-ask-key") || "";
      if (!rk || host.dataset.askMounted === "1") continue;
      if (config.page === "ops") continue; // VI & NetApp uses its own side-panel Ask ACT button
      host.dataset.askMounted = "1";
      const btn = button("Ask ACT", e => {
        e.stopPropagation();
        const existing = host.nextElementSibling?.matches(".ask-onrow,.ask-onrow-tr") ? host.nextElementSibling : null;
        if (existing) { existing.remove(); btn.setAttribute("aria-expanded", "false"); return; }
        btn.setAttribute("aria-expanded", "true");
        const q = rk.startsWith("job:") ? "Why did this job fail and what should I check first?" :
                  rk.startsWith("approval:") ? "What does this approval change and is anything risky?" :
                  "Explain this item";
        const card = current.renderInlineCard(host, rk, q);
        if (host.tagName === "TR") {
          const tr = el("tr", "ask-onrow-tr"), td = el("td", "");
          td.colSpan = host.cells ? Math.max(1, host.cells.length) : 5;
          td.append(card);
          tr.append(td);
          host.after(tr);
        } else if (host.tagName === "LI") {
          host.append(card);
        } else {
          host.after(card);
        }
      }, "ask-row-trigger", "ai");
      btn.setAttribute("aria-expanded", "false");
      if (host.tagName === "TR") {
        const lastCell = host.cells && host.cells[0];
        if (lastCell) lastCell.append(btn);
      } else if (host.matches(".banner2")) {
        host.append(btn);
      } else {
        const acts = host.querySelector(".acts2") || host;
        acts.append(btn);
      }
    }
  }
  window.askActMountRows = mountAskRows;
  window.askActValidateCards = validateClientCards;
  window.askActEsxiCertCmd = ESXI_CERT_CMD;

  if (containers) {
    Object.assign(sections, {
      "S:container": ["Container", "#pc-title"], "S:logs": ["Logs", "#pc-status"],
      "S:inspect": ["Inspect", "#pc-status"]
    });
    window.askActContainer = (key, title, view) => attach(key, title, null, view);
    const gBtn = document.getElementById("ask-global-trigger");
    if (gBtn && config.vmware === "1") {
      gBtn.addEventListener("click", () => { if (!current) attachGlobalOnly(); }, {once: true});
    }
    return;
  }
  if (config.askKind && config.askKey && config.askKind !== "demand") {
    attach(config.askKey, $("h1")?.textContent.trim() || document.title, null, null, config.askKind);
    mountAskRows();
    const obs = new MutationObserver(() => mountAskRows());
    obs.observe(document.body, {childList: true, subtree: true});
    return;
  }
  if (!report) {
    // 1.177.0: no Ask ACT panel on Demands (ACT review is the one ACT button there); Formalize keeps the stream
    window.askActStream = {stream, progress};
    if (config.vmware === "1") attachGlobalOnly();
    return;
  }
  attach(config.key, $("h1")?.textContent.trim() || document.title);
  function addRowButton(target, tr) {
    if (!tr) return;
    const n = numbers.get(tr) || numbers.get(tr.id);
    if (!n || target.querySelector(".ask-row")) return;
    target.append(button("Ask about this row", e => {
      e.stopPropagation();
      if (current.panel.getAttribute("aria-busy") === "true") return current.open();
      current.row = n;
      current.panel.querySelector("textarea").value = "Explain row R" + n;
      current.open();
    }, "ask-row", "ai"));
  }
  // The report script creates the detail row on its first expansion.
  document.addEventListener("click", e => {
    const tr = e.target.closest(".xb")?.closest("tr");
    if (tr) queueMicrotask(() => {
      const cell = tr.nextElementSibling?.matches(".xr") && tr.nextElementSibling.cells[0];
      if (cell) addRowButton(cell, tr);
    });
  });
  document.addEventListener("toggle", e => {
    const tr = e.target.closest("tr");
    if (tr && e.target.open) addRowButton(e.target, tr.classList.contains("xr") ? tr.previousElementSibling : tr);
  }, true);
})();
