/* ANCC Ops board wall view (1.149.0): Service x Area matrix (Squares/Dots/Counts/Hexagons), alerts, temperatures, cell drawer. */
(function () {
  "use strict";

  var SVG_NS = "http://www.w3.org/2000/svg";
  var HEX_POINTS = "14,1 26,8 26,22 14,29 2,22 2,8";
  var CELLS_KEY = "sa.ancc.opsboard.cells";
  var VALID_MODES = ["squares", "dots", "counts", "hexagons"];
  var MODE_LABELS = {
    squares: "Squares",
    dots: "Dots",
    counts: "Counts",
    hexagons: "Hexagons"
  };

  var ST = {
    api: null,
    stage: null,
    root: null,
    doc: null,
    anchor: null,
    timer: null,
    tickTimer: null,
    pollSeq: 0,
    appliedPollSeq: 0,
    lastSig: "",
    cellsMode: "squares",
    rightView: "alerts",
    ownerFilter: "",
    statusFilter: "all",
    nodeSearch: "",
    netExpanded: false,
    maybeExpanded: false,
    selectedCell: null,
    sortAlerts: {
      down: { col: "mins", dir: -1 },
      other: { col: "mins", dir: -1 },
      ack: { col: "mins", dir: -1 }
    },
    sortTemps: { col: "max", dir: -1 },
    sortNodes: { col: "status", dir: 1 },
    destroyed: false,
    escBound: false
  };

  function el(tag, cls, children, attrs) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (attrs) {
      var ks = Object.keys(attrs);
      for (var i = 0; i < ks.length; i++) {
        var v = attrs[ks[i]];
        if (v != null) e.setAttribute(ks[i], String(v));
      }
    }
    if (Array.isArray(children)) {
      for (var j = 0; j < children.length; j++) {
        var c = children[j];
        if (c == null) continue;
        e.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
      }
    } else if (typeof children === "string") {
      e.appendChild(document.createTextNode(children));
    }
    return e;
  }

  function clear(node) {
    while (node && node.firstChild) node.removeChild(node.firstChild);
  }

  function svgEl(tag, attrs) {
    var e = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      var ks = Object.keys(attrs);
      for (var i = 0; i < ks.length; i++) e.setAttribute(ks[i], String(attrs[ks[i]]));
    }
    return e;
  }

  function sget(k) {
    try { return localStorage.getItem(k); } catch (e) { return null; }
  }

  function sset(k, v) {
    try { localStorage.setItem(k, v); } catch (e) { /* storage unavailable */ }
  }

  function normCellsMode(v) {
    var s = String(v || "").trim().toLowerCase();
    if (s === "hex" || s === "hexagon") s = "hexagons";
    if (s === "square") s = "squares";
    if (s === "dot") s = "dots";
    if (s === "count") s = "counts";
    return VALID_MODES.indexOf(s) >= 0 ? s : "";
  }

  function readCellsPref(api) {
    var qs = api && api.qs && typeof api.qs.get === "function" ? normCellsMode(api.qs.get("cells")) : "";
    if (qs) return qs;
    var saved = normCellsMode(sget(CELLS_KEY));
    return saved || "squares";
  }

  function wallFresh() {
    return (typeof window !== "undefined" && window.SAWallFresh) || null;
  }

  function nowMs() {
    if (ST.anchor && typeof ST.anchor.nowMs === "function") return ST.anchor.nowMs();
    return (ST.api && typeof ST.api.NOW === "function") ? ST.api.NOW() : Date.now();
  }

  function isUnreach() {
    return !!(ST.api && typeof ST.api.unreach === "function" && ST.api.unreach());
  }

  function isFrozen() {
    return !!(ST.api && typeof ST.api.frozen === "function" && ST.api.frozen());
  }

  function feedFreshInfo(doc) {
    var wf = wallFresh();
    if (!wf || !doc) return { fresh: "stale", stale: true, memInc: true };
    var fresh = wf.feedFreshness(doc.feed, nowMs(), {
      unreach: isUnreach(),
      requireAsof: true,
      anchor: ST.anchor
    });
    var memInc = typeof wf.isMembershipIncomplete === "function"
      ? wf.isMembershipIncomplete(doc.feed, nowMs(), { anchor: ST.anchor })
      : !!(doc.feed && doc.feed.mem_stale);
    return { fresh: fresh, stale: fresh !== "ok", memInc: memInc };
  }

  function evalCell(cell, doc, fi) {
    if (!cell) return null;
    var wf = wallFresh();
    if (!wf) return { status: "stale", counts: { down: 0, warn: 0, up: 0, stale: 0, unmgd: 0, gray: 0, total: 0 } };
    var fvu = doc && doc.feed ? doc.feed.valid_until : null;
    var fn = wf.evaluateMatrixCell || wf.evaluateLightsCell;
    return fn(cell, nowMs(), {
      boardStale: isUnreach() || !!(fi && fi.stale),
      incomplete: !!(fi && fi.memInc),
      feedValidUntil: fvu,
      anchor: ST.anchor
    });
  }

  function cellUiState(ev) {
    if (!ev) return "blank";
    var st = String(ev.status || "stale").toLowerCase();
    if (st === "down") return "down";
    if (st === "warn" || st === "warning") return "warn";
    if (st === "up") return "up";
    if (st === "gray" || st === "unmgd" || st === "unmanaged") return "unmgd";
    return "stale";
  }

  function nodeUiState(node, doc, fi) {
    var wf = wallFresh();
    if (!wf || !node) return "stale";
    var st = wf.memberStatus(node, nowMs(), {
      boardStale: isUnreach() || !!(fi && fi.stale),
      incomplete: !!(fi && fi.memInc),
      feedValidUntil: doc && doc.feed ? doc.feed.valid_until : null,
      anchor: ST.anchor
    });
    return st === "unmgd" ? "unmgd" : st;
  }

  function isNodeLastDown(node, est) {
    if (est !== "stale" || !node) return false;
    var wf = wallFresh();
    var raw = wf ? wf.normStatus(node.raw_status || node.status) : String(node.raw_status || node.status || "").toLowerCase();
    return raw === "down";
  }

  function stateLabel(st, lastDown) {
    if (st === "down") return "Down";
    if (st === "warn") return "Warning";
    if (st === "up") return "Up";
    if (st === "unmgd") return "Unmanaged";
    if (lastDown) return "STALE (LAST DOWN)";
    return "Stale / Unknown";
  }

  function stateClass(st) {
    if (st === "down") return "st-down";
    if (st === "warn") return "st-warn";
    if (st === "up") return "st-up";
    if (st === "unmgd") return "st-unmgd";
    if (st === "blank") return "st-blank";
    return "st-stale";
  }

  function statusRank(st) {
    if (st === "down") return 0;
    if (st === "warn") return 1;
    if (st === "stale") return 2;
    if (st === "unmgd") return 3;
    if (st === "up") return 4;
    return 9;
  }

  function nodeDurText(node) {
    var share = typeof window !== "undefined" ? window.SAWallShare : null;
    if (share && typeof share.nodeDowntime === "function") {
      return share.nodeDowntime(node, nowMs()) || "";
    }
    return "";
  }

  function makeHexSvg(st) {
    var svg = svgEl("svg", {
      class: "ob-hex-svg " + stateClass(st),
      viewBox: "0 0 28 30",
      "aria-hidden": "true",
      focusable: "false"
    });
    svg.appendChild(svgEl("polygon", { class: "ob-hex-poly", points: HEX_POINTS }));
    return svg;
  }

  function renderCellContent(td, mode, st, counts) {
    var total = (counts && counts.total) || 0;
    var downN = (counts && counts.down) || 0;
    var warnN = (counts && counts.warn) || 0;
    if (mode === "hexagons") {
      td.appendChild(makeHexSvg(st));
      return;
    }
    if (mode === "dots") {
      var dotGlyph = st === "down" ? "✕" : st === "warn" ? "!" : st === "stale" ? "◷" : st === "unmgd" ? "–" : "";
      td.appendChild(el("span", "ob-dot " + stateClass(st), dotGlyph));
      return;
    }
    if (mode === "counts") {
      var txt = st === "down" ? (downN + "✕")
        : st === "warn" ? (warnN + "!")
        : st === "stale" ? (total + "◷")
        : st === "unmgd" ? (total + "–")
        : String(total);
      td.appendChild(el("span", "ob-cnt", txt));
      return;
    }
    // Default: squares (A)
    var sqGlyph = st === "down" ? "✕" : st === "warn" ? "!" : st === "stale" ? "◷" : st === "unmgd" ? "–" : "";
    td.appendChild(el("span", "ob-mk", sqGlyph));
  }

  function statusMatchesFilter(st, filterVal) {
    if (!filterVal || filterVal === "all") return true;
    if (filterVal === "stale") return st === "stale" || st === "unknown";
    if (filterVal === "unmgd") return st === "unmgd" || st === "unmanaged" || st === "gray";
    return st === filterVal;
  }

  function openCellDrawer(pri, svcId, svcName, areaCode, nodes, counts, effSt) {
    ST.selectedCell = { pri: pri, svcId: svcId, svcName: svcName, area: areaCode, nodes: nodes, counts: counts, effSt: effSt };
    renderAll();
  }

  function closeDrawer() {
    if (!ST.selectedCell) return;
    ST.selectedCell = null;
    renderAll();
  }

  function findCellForAlertOrNode(svcId, svcName, areaCode) {
    var doc = ST.doc;
    if (!doc || !Array.isArray(doc.rows)) return null;
    for (var i = 0; i < doc.rows.length; i++) {
      var r = doc.rows[i];
      if ((svcId && r.id === svcId) || (svcName && r.name === svcName)) {
        var c = r.cells && r.cells[areaCode];
        if (c) return { row: r, area: areaCode, cell: c };
      }
    }
    return null;
  }

  function buildMatrixPanel(doc, fi) {
    var panel = el("section", "ob-panel ob-mx-panel", null, { "aria-label": "Service and area status matrix" });
    var hd = el("div", "ob-panel-hd");
    var titleWrap = el("div", "ob-mx-hd-left", [
      el("h2", "", ["Service × Area Matrix"]),
      el("span", "ob-mx-sub", [
        (doc.area_mode === "site" ? "Columns: site codes" : "Columns: country / area") +
        " · " + (doc.rows ? doc.rows.length : 0) + " services × " + (doc.areas ? doc.areas.length : 0) + " areas"
      ])
    ]);

    var cellsBar = el("div", "ob-cells-bar", [
      el("span", "ob-cells-lbl", ["Cells:"], { id: "ob-cells-lbl" })
    ], { role: "group", "aria-labelledby": "ob-cells-lbl" });

    VALID_MODES.forEach(function (mode) {
      var on = ST.cellsMode === mode;
      var btn = el("button", "ob-seg-btn" + (on ? " is-on" : ""), [MODE_LABELS[mode]], {
        type: "button",
        "data-ob-cells": mode,
        "aria-pressed": on ? "true" : "false"
      });
      btn.addEventListener("click", function () {
        if (ST.cellsMode === mode) return;
        ST.cellsMode = mode;
        sset(CELLS_KEY, mode);
        renderAll();
      });
      cellsBar.appendChild(btn);
    });

    hd.appendChild(titleWrap);
    hd.appendChild(cellsBar);
    panel.appendChild(hd);

    var areas = Array.isArray(doc.areas) ? doc.areas : [];
    var rows = Array.isArray(doc.rows) ? doc.rows : [];
    var tbl = el("table", "ob-mx mode-" + ST.cellsMode, null, { "data-cells-mode": ST.cellsMode });
    var cg = el("colgroup");
    cg.appendChild(el("col", "ob-c-pri"));
    cg.appendChild(el("col", "ob-c-svc"));
    for (var ai = 0; ai < areas.length; ai++) cg.appendChild(el("col", "ob-c-area"));
    tbl.appendChild(cg);

    // Precompute area worst states dynamically from evaluated cells
    var areaWorst = Object.create(null);
    for (var a0 = 0; a0 < areas.length; a0++) areaWorst[areas[a0].code] = "blank";

    var evalGrid = [];
    for (var ri = 0; ri < rows.length; ri++) {
      var row = rows[ri];
      var rowEvals = [];
      var rowWorstRank = 9;
      var rowMatchesOwner = !ST.ownerFilter;
      var rowMatchesStatus = ST.statusFilter === "all";
      for (var aj = 0; aj < areas.length; aj++) {
        var ac = areas[aj].code;
        var cell = row.cells ? row.cells[ac] : null;
        var ev = evalCell(cell, doc, fi);
        var cst = cellUiState(ev);
        rowEvals.push({ area: ac, cell: cell, ev: ev, st: cst });
        if (cst !== "blank") {
          if (statusRank(cst) < rowWorstRank) rowWorstRank = statusRank(cst);
          if (statusRank(cst) < statusRank(areaWorst[ac])) areaWorst[ac] = cst;
          if (ST.statusFilter !== "all" && statusMatchesFilter(cst, ST.statusFilter)) {
            rowMatchesStatus = true;
          }
          if (ST.ownerFilter && cell && Array.isArray(cell.nodes)) {
            for (var ni = 0; ni < cell.nodes.length; ni++) {
              if (cell.nodes[ni].owner === ST.ownerFilter) { rowMatchesOwner = true; break; }
            }
          }
        }
      }
      evalGrid.push({
        row: row,
        cells: rowEvals,
        dim: !(rowMatchesOwner && rowMatchesStatus)
      });
    }

    var thead = el("thead");
    var trHead = el("tr", "", [
      el("th", "ob-th-pri", ["PRI"], { title: "Priority (1 Critical, 2 Mission Essential, 3 Supporting, 4 Other)" }),
      el("th", "ob-th-svc", ["Service"])
    ]);
    for (var ak = 0; ak < areas.length; ak++) {
      var acode = areas[ak].code;
      var thArea = el("th", "ob-th-area", null, { title: acode + (acode === "??" ? " (No site code)" : "") });
      if (ST.cellsMode === "counts" && areaWorst[acode] !== "blank") {
        thArea.appendChild(el("span", "ob-aw-tick " + stateClass(areaWorst[acode])));
      }
      thArea.appendChild(document.createTextNode(acode));
      trHead.appendChild(thArea);
    }
    thead.appendChild(trHead);
    tbl.appendChild(thead);

    var tbody = el("tbody");
    var prevPri = null;
    if (!evalGrid.length) {
      var emptyRow = el("tr", "ob-mx-empty", [
        el("td", "", ["No services resolved from SolarWinds nodes."], { colspan: String(2 + areas.length) })
      ]);
      tbody.appendChild(emptyRow);
    }
    for (var rIdx = 0; rIdx < evalGrid.length; rIdx++) {
      var item = evalGrid[rIdx];
      var r = item.row;
      var priSep = prevPri !== null && prevPri !== r.pri ? " is-pri-sep" : "";
      prevPri = r.pri;
      var tr = el("tr", "ob-mx-row" + priSep + (item.dim ? " is-dim" : ""), null, {
        "data-pri": String(r.pri),
        "data-svc": r.name
      });
      var priLbl = r.pri <= 3 ? String(r.pri) : "–";
      tr.appendChild(el("td", "ob-td-pri p-" + r.pri, [priLbl], { title: "Priority " + r.pri }));
      tr.appendChild(el("td", "ob-td-svc", [r.name], { title: r.name + " (P" + r.pri + ", " + r.total + " nodes)" }));

      for (var cIdx = 0; cIdx < item.cells.length; cIdx++) {
        var ce = item.cells[cIdx];
        if (!ce.cell || ce.st === "blank") {
          tr.appendChild(el("td", "ob-cell st-blank"));
          continue;
        }
        var cnt = (ce.ev && ce.ev.counts) || ce.cell.counts || { total: 0 };
        var isSel = ST.selectedCell && ST.selectedCell.svcId === r.id && ST.selectedCell.area === ce.area;
        var tip = r.name + " · " + ce.area + " — " + stateLabel(ce.st) + " (" + cnt.total + " node" + (cnt.total === 1 ? "" : "s") + "). Click to inspect.";
        var td = el("td", "ob-cell " + stateClass(ce.st) + (isSel ? " is-sel" : ""), null, {
          "data-pri": String(r.pri),
          "data-svc": r.name,
          "data-svc-id": r.id,
          "data-area": ce.area,
          "data-status": ce.st,
          title: tip,
          tabindex: "0",
          role: "button",
          "aria-label": tip
        });
        renderCellContent(td, ST.cellsMode, ce.st, cnt);
        (function (rowObj, areaCode, cellObj, evalCounts, stVal) {
          function activate() {
            openCellDrawer(rowObj.pri, rowObj.id, rowObj.name, areaCode, cellObj.nodes || [], evalCounts, stVal);
          }
          td.addEventListener("click", activate);
          td.addEventListener("keydown", function (ev) {
            if (ev.key === "Enter" || ev.key === " ") {
              ev.preventDefault();
              activate();
            }
          });
        })(r, ce.area, ce.cell, cnt, ce.st);
        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    }
    tbl.appendChild(tbody);
    panel.appendChild(tbl);

    var foot = el("div", "ob-mx-foot", [
      el("span", "ob-leg-item", [el("span", "ob-sw st-up"), "Up"]),
      el("span", "ob-leg-item", [el("span", "ob-sw st-warn"), "Warning"]),
      el("span", "ob-leg-item", [el("span", "ob-sw st-down"), "Down"]),
      el("span", "ob-leg-item", [el("span", "ob-sw st-stale"), "Stale / Unknown / Unmanaged"]),
      el("span", "ob-foot-note", ["Click any colored cell for node details"])
    ]);
    panel.appendChild(foot);
    return panel;
  }

  function sortData(rows, col, dir) {
    var out = rows.slice();
    out.sort(function (a, b) {
      var av = a[col], bv = b[col];
      if (col === "status") {
        av = statusRank(a.status);
        bv = statusRank(b.status);
      }
      if (av == null && bv == null) return 0;
      if (av == null) return 1;
      if (bv == null) return -1;
      if (typeof av === "number" && typeof bv === "number") {
        return (av - bv) * dir;
      }
      return String(av).localeCompare(String(bv), undefined, { sensitivity: "base" }) * dir;
    });
    return out;
  }

  function buildControlsCard(doc, fi) {
    var card = el("section", "ob-panel ob-ctrl-panel", null, { "aria-label": "Board controls and filters" });
    var top = el("div", "ob-ctrl-top");
    var updText = "Updated: " + (doc.updated_zulu || "never");
    var freshWord = fi.fresh === "ok" ? "Live" : fi.fresh === "late" ? "Late" : "Not current";
    var freshCls = fi.fresh === "ok" ? "is-ok" : fi.fresh === "late" ? "is-late" : "is-stale";
    top.appendChild(el("div", "ob-upd", [
      el("span", "ob-upd-ts", [updText]),
      el("span", "ob-fresh-pill " + freshCls, [freshWord])
    ]));

    var viewToggle = el("div", "ob-view-tog", null, { role: "group", "aria-label": "Right pane view" });
    [
      ["alerts", "View Alerts"],
      ["nodes", "View Nodes"]
    ].forEach(function (pair) {
      var on = ST.rightView === pair[0];
      var b = el("button", "ob-seg-btn" + (on ? " is-on" : ""), [pair[1]], {
        type: "button",
        "data-ob-rview": pair[0],
        "aria-pressed": on ? "true" : "false"
      });
      b.addEventListener("click", function () {
        if (ST.rightView === pair[0]) return;
        ST.rightView = pair[0];
        renderAll();
      });
      viewToggle.appendChild(b);
    });
    top.appendChild(viewToggle);
    card.appendChild(top);

    var showOwner = !!(doc.owner_property);
    var filters = el("div", "ob-filters" + (showOwner ? "" : " no-owner"));
    if (showOwner) {
      var ownerSel = el("select", "ob-select", null, { id: "ob-filter-owner", "aria-label": "Filter by Owner" });
      ownerSel.appendChild(el("option", "", ["Owner: All"], { value: "" }));
      var owners = Array.isArray(doc.owners) ? doc.owners : [];
      for (var i = 0; i < owners.length; i++) {
        var opt = el("option", "", [owners[i]], { value: owners[i] });
        if (ST.ownerFilter === owners[i]) opt.selected = true;
        ownerSel.appendChild(opt);
      }
      ownerSel.addEventListener("change", function () {
        ST.ownerFilter = ownerSel.value;
        renderAll();
      });
      filters.appendChild(ownerSel);
    }

    var stSel = el("select", "ob-select", null, { id: "ob-filter-status", "aria-label": "Filter by Status" });
    [
      ["all", "Status: All"],
      ["down", "Status: Down"],
      ["warn", "Status: Warning"],
      ["stale", "Status: Stale / Unknown"],
      ["unmgd", "Status: Unmanaged"],
      ["up", "Status: Up"]
    ].forEach(function (optSpec) {
      var o = el("option", "", [optSpec[1]], { value: optSpec[0] });
      if (ST.statusFilter === optSpec[0]) o.selected = true;
      stSel.appendChild(o);
    });
    stSel.addEventListener("change", function () {
      ST.statusFilter = stSel.value;
      renderAll();
    });
    filters.appendChild(stSel);

    if (ST.ownerFilter || ST.statusFilter !== "all" || ST.nodeSearch) {
      var clr = el("button", "ob-clr-btn", ["Clear"], { type: "button" });
      clr.addEventListener("click", function () {
        ST.ownerFilter = "";
        ST.statusFilter = "all";
        ST.nodeSearch = "";
        renderAll();
      });
      filters.appendChild(clr);
    }
    card.appendChild(filters);
    return card;
  }

  function buildPriorityLegend() {
    var card = el("section", "ob-panel ob-pri-panel", null, { "aria-label": "Service priority definitions" });
    var list = el("div", "ob-pri-legend");
    [
      ["1 · Critical", "p-1", "Critical Services", "— immediate deterioration of services or ability to administer"],
      ["2 · Mission Essential", "p-2", "Mission Essential Services", "— immediate impact to mission"],
      ["3 · Supporting", "p-3", "Supporting Services", "— deterioration over time"]
    ].forEach(function (item) {
      list.appendChild(el("div", "ob-pri-item", [
        el("span", "ob-pri-badge " + item[1], [item[0]]),
        el("span", "ob-pri-name", [item[2]]),
        el("span", "ob-pri-desc", [item[3]])
      ]));
    });
    card.appendChild(list);
    return card;
  }

  function buildAlertTable(key, title, accentCls, rows, statusObj, doc) {
    var showOwner = !!(doc.owner_property);
    var panel = el("section", "ob-panel " + accentCls, null, {
      "aria-label": title,
      "data-ob-alert-table": key
    });
    var filtered = rows.filter(function (r) {
      if (ST.ownerFilter && r.owner !== ST.ownerFilter) return false;
      if (ST.statusFilter !== "all" && !statusMatchesFilter(r.status, ST.statusFilter)) return false;
      return true;
    });
    var sortSpec = ST.sortAlerts[key];
    var sorted = sortData(filtered, sortSpec.col, sortSpec.dir);

    var hd = el("div", "ob-panel-hd");
    var cntBadge = el("span", "ob-hd-count" + (key === "down" ? " is-down" : key === "other" ? " is-warn" : ""), [
      statusObj && statusObj.read ? String(sorted.length) : "not read"
    ]);
    hd.appendChild(el("h2", "", [title + " ", cntBadge]));
    panel.appendChild(hd);

    var tbl = el("table", "ob-tbl ob-al-tbl" + (showOwner ? "" : " no-owner"));
    var cols = [
      ["node", "Node"],
      ["service", "Service"],
      ["message", "Triggered message"],
      ["triggered_zulu", "Triggered (ZULU)"]
    ];
    if (showOwner) cols.push(["owner", "Owner"]);
    cols.push(["mins", "Time in state (min)"]);

    var thead = el("thead");
    var trH = el("tr");
    cols.forEach(function (c) {
      var isSorted = sortSpec.col === c[0];
      var th = el("th", isSorted ? "is-sorted" : "", null, {
        "aria-sort": isSorted ? (sortSpec.dir === 1 ? "ascending" : "descending") : "none"
      });
      var btn = el("button", "ob-sort-btn", [
        c[1],
        el("span", "ob-sort-arrow", [isSorted ? (sortSpec.dir === 1 ? "▲" : "▼") : "⇅"])
      ], { type: "button", "data-ob-sort": key + ":" + c[0] });
      btn.addEventListener("click", function () {
        if (sortSpec.col === c[0]) sortSpec.dir = -sortSpec.dir;
        else { sortSpec.col = c[0]; sortSpec.dir = c[0] === "mins" ? -1 : 1; }
        renderAll();
      });
      th.appendChild(btn);
      trH.appendChild(th);
    });
    thead.appendChild(trH);
    tbl.appendChild(thead);

    var tbody = el("tbody");
    if (!statusObj || !statusObj.read) {
      var whyTxt = (statusObj && statusObj.why) ? ("Not read — " + statusObj.why) : "Not read";
      tbody.appendChild(el("tr", "ob-state-row is-not-read", [
        el("td", "", [whyTxt], { colspan: String(cols.length), "data-ob-state": "not-read" })
      ]));
    } else if (!sorted.length) {
      tbody.appendChild(el("tr", "ob-state-row is-empty", [
        el("td", "", ["none"], { colspan: String(cols.length), "data-ob-state": "none" })
      ]));
    } else {
      for (var i = 0; i < sorted.length; i++) {
        var r = sorted[i];
        var tr = el("tr", "ob-al-row");
        var nodeCell = el("td", "ob-td-node");
        var hit = findCellForAlertOrNode(r.svcId, r.service, r.area);
        if (hit) {
          var lnk = el("button", "ob-node-link", [r.node], { type: "button", title: "Inspect " + r.service + " · " + r.area });
          (function (h) {
            lnk.addEventListener("click", function () {
              var ev = evalCell(h.cell, doc, feedFreshInfo(doc));
              openCellDrawer(h.row.pri, h.row.id, h.row.name, h.area, h.cell.nodes || [], (ev && ev.counts) || h.cell.counts || {}, cellUiState(ev));
            });
          })(hit);
          nodeCell.appendChild(lnk);
        } else {
          nodeCell.textContent = r.node;
        }
        tr.appendChild(nodeCell);
        tr.appendChild(el("td", "", [r.service || "—"]));
        tr.appendChild(el("td", "ob-td-msg", [r.message || "—"]));
        tr.appendChild(el("td", "ob-td-mono", [r.triggered_zulu || "—"]));
        if (showOwner) tr.appendChild(el("td", "ob-td-mono", [r.owner || "—"]));
        tr.appendChild(el("td", "ob-td-num", [r.mins != null ? String(r.mins) : "—"]));
        tbody.appendChild(tr);
      }
    }
    tbl.appendChild(tbody);
    panel.appendChild(tbl);
    return panel;
  }

  function buildTempsTable(doc) {
    var statusObj = doc.temperatures_status;
    var raw = Array.isArray(doc.temperatures) ? doc.temperatures : [];
    var filtered = raw.filter(function (t) {
      if (ST.ownerFilter && t.owner !== ST.ownerFilter) return false;
      return true;
    });
    var sorted = sortData(filtered, ST.sortTemps.col, ST.sortTemps.dir);

    var panel = el("section", "ob-panel ob-temp-panel", null, {
      "aria-label": "Device Temperatures (last hour)",
      "data-ob-temp-table": "1"
    });
    var hd = el("div", "ob-panel-hd");
    hd.appendChild(el("h2", "", [
      "Device Temperatures (last hour) ",
      el("span", "ob-hd-count", [statusObj && statusObj.read ? String(sorted.length) : "not read"])
    ]));
    panel.appendChild(hd);

    var tbl = el("table", "ob-tbl ob-temp-tbl");
    var cols = [
      ["name", "Device"],
      ["min", "Min"],
      ["avg", "Avg"],
      ["max", "Max"]
    ];
    var thead = el("thead");
    var trH = el("tr");
    cols.forEach(function (c) {
      var isSorted = ST.sortTemps.col === c[0];
      var th = el("th", (c[0] !== "name" ? "ob-th-num " : "") + (isSorted ? "is-sorted" : ""), null, {
        "aria-sort": isSorted ? (ST.sortTemps.dir === 1 ? "ascending" : "descending") : "none"
      });
      var btn = el("button", "ob-sort-btn", [
        c[1],
        el("span", "ob-sort-arrow", [isSorted ? (ST.sortTemps.dir === 1 ? "▲" : "▼") : "⇅"])
      ], { type: "button" });
      btn.addEventListener("click", function () {
        if (ST.sortTemps.col === c[0]) ST.sortTemps.dir = -ST.sortTemps.dir;
        else { ST.sortTemps.col = c[0]; ST.sortTemps.dir = c[0] === "name" ? 1 : -1; }
        renderAll();
      });
      th.appendChild(btn);
      trH.appendChild(th);
    });
    thead.appendChild(trH);
    tbl.appendChild(thead);

    var tbody = el("tbody");
    if (!statusObj || !statusObj.read) {
      var whyTxt = (statusObj && statusObj.why) ? ("Not read — " + statusObj.why) : "Not read";
      tbody.appendChild(el("tr", "ob-state-row is-not-read", [
        el("td", "", [whyTxt], { colspan: "4", "data-ob-state": "not-read" })
      ]));
    } else if (!sorted.length) {
      tbody.appendChild(el("tr", "ob-state-row is-empty", [
        el("td", "", ["none"], { colspan: "4", "data-ob-state": "none" })
      ]));
    } else {
      for (var i = 0; i < sorted.length; i++) {
        var r = sorted[i];
        var unit = r.unit || "°C";
        var maxV = typeof r.max === "number" ? r.max : null;
        var tone = r.status === "down" || r.status === "critical" || r.status === "crit" ? "tone-down"
          : r.status === "warn" ? "tone-warn"
          : maxV >= 70 ? "tone-down" : maxV >= 55 ? "tone-warn" : "tone-ok";
        var pctW = maxV != null ? Math.max(8, Math.min(100, Math.round((maxV / 90) * 100))) : 0;
        var rangeBar = null;
        if (maxV != null) {
          var barFill = el("span", "ob-t-bar " + tone);
          barFill.style.width = pctW + "%";
          rangeBar = el("span", "ob-t-range", [barFill]);
        }
        var maxCell = el("td", "ob-td-num", [
          maxV != null ? (maxV.toFixed(1) + " " + unit) : "—",
          rangeBar
        ]);
        tbody.appendChild(el("tr", "", [
          el("td", "ob-td-mono", [r.name]),
          el("td", "ob-td-num", [typeof r.min === "number" ? (r.min.toFixed(1) + " " + unit) : "—"]),
          el("td", "ob-td-num", [typeof r.avg === "number" ? (r.avg.toFixed(1) + " " + unit) : "—"]),
          maxCell
        ]));
      }
    }
    tbl.appendChild(tbody);
    panel.appendChild(tbl);
    return panel;
  }

  function buildNodesPanel(doc, fi) {
    var showOwner = !!(doc.owner_property);
    var raw = Array.isArray(doc.nodes) ? doc.nodes : [];
    var q = ST.nodeSearch.trim().toLowerCase();
    var filtered = [];
    for (var i = 0; i < raw.length; i++) {
      var n = raw[i];
      var est = nodeUiState(n, doc, fi);
      if (ST.ownerFilter && n.owner !== ST.ownerFilter) continue;
      if (ST.statusFilter !== "all" && !statusMatchesFilter(est, ST.statusFilter)) continue;
      if (q && (String(n.name || "").toLowerCase().indexOf(q) < 0 &&
          String(n.svc || "").toLowerCase().indexOf(q) < 0 &&
          String(n.area || "").toLowerCase().indexOf(q) < 0 &&
          String(n.ip || "").toLowerCase().indexOf(q) < 0)) continue;
      filtered.push(Object.assign({}, n, { status: est }));
    }
    var sorted = sortData(filtered, ST.sortNodes.col, ST.sortNodes.dir);

    var panel = el("section", "ob-panel", null, { "aria-label": "Nodes inventory" });
    var hd = el("div", "ob-panel-hd");
    hd.appendChild(el("h2", "", ["Nodes ", el("span", "ob-hd-count", [String(sorted.length) + " / " + raw.length])]));
    var inp = el("input", "ob-search", null, {
      type: "search",
      placeholder: "Filter node, service, area, IP…",
      value: ST.nodeSearch,
      "aria-label": "Search nodes"
    });
    inp.addEventListener("input", function () {
      ST.nodeSearch = inp.value;
      renderAll();
      var nextInp = ST.root && ST.root.querySelector(".ob-search");
      if (nextInp) {
        nextInp.focus();
        nextInp.setSelectionRange(nextInp.value.length, nextInp.value.length);
      }
    });
    hd.appendChild(inp);
    panel.appendChild(hd);

    var tbl = el("table", "ob-tbl ob-nodes-tbl" + (showOwner ? "" : " no-owner"));
    var cols = [
      ["name", "Node"],
      ["svc", "Service"],
      ["area", "Area"],
      ["status", "Status"]
    ];
    if (showOwner) cols.push(["owner", "Owner"]);

    var thead = el("thead");
    var trH = el("tr");
    cols.forEach(function (c) {
      var isSorted = ST.sortNodes.col === c[0];
      var th = el("th", isSorted ? "is-sorted" : "", null, {
        "aria-sort": isSorted ? (ST.sortNodes.dir === 1 ? "ascending" : "descending") : "none"
      });
      var btn = el("button", "ob-sort-btn", [
        c[1],
        el("span", "ob-sort-arrow", [isSorted ? (ST.sortNodes.dir === 1 ? "▲" : "▼") : "⇅"])
      ], { type: "button" });
      btn.addEventListener("click", function () {
        if (ST.sortNodes.col === c[0]) ST.sortNodes.dir = -ST.sortNodes.dir;
        else { ST.sortNodes.col = c[0]; ST.sortNodes.dir = 1; }
        renderAll();
      });
      th.appendChild(btn);
      trH.appendChild(th);
    });
    thead.appendChild(trH);
    tbl.appendChild(thead);

    var tbody = el("tbody");
    if (!sorted.length) {
      tbody.appendChild(el("tr", "ob-state-row is-empty", [
        el("td", "", ["none"], { colspan: String(cols.length) })
      ]));
    } else {
      var shown = sorted.slice(0, 120);
      for (var j = 0; j < shown.length; j++) {
        var nd = shown[j];
        var dur = nodeDurText(nd);
        var stCell = el("td", "", [
          el("span", "ob-pill " + stateClass(nd.status), [stateLabel(nd.status, isNodeLastDown(nd, nd.status))]),
          dur ? el("div", "ob-node-dur", [dur]) : null
        ]);
        var tr = el("tr", "", [
          el("td", "ob-td-mono", [nd.name]),
          el("td", "", [nd.svc || "—"]),
          el("td", "ob-td-mono", [nd.area || "??"]),
          stCell
        ]);
        if (showOwner) tr.appendChild(el("td", "ob-td-mono", [nd.owner || "—"]));
        tbody.appendChild(tr);
      }
      if (sorted.length > shown.length) {
        tbody.appendChild(el("tr", "ob-state-row", [
          el("td", "", ["Showing first " + shown.length + " of " + sorted.length + " matching nodes — narrow filters or click a matrix cell."], { colspan: String(cols.length) })
        ]));
      }
    }
    tbl.appendChild(tbody);
    panel.appendChild(tbl);
    return panel;
  }

  function buildLightsNotice() {
    if (!ST.api || typeof ST.api.lightsNotice !== "function" || !ST.api.lightsNotice()) return null;
    var dismissBtn = el("button", "ob-notice-x", ["\u00d7"], {
      type: "button",
      "aria-label": "Dismiss notice",
      title: "Dismiss"
    });
    dismissBtn.addEventListener("click", function () {
      if (ST.api && typeof ST.api.dismissLightsNotice === "function") ST.api.dismissLightsNotice();
      renderAll();
    });
    return el("div", "ob-notice", [
      el("span", "ob-notice-txt", ["Lights is now the Ops board"]),
      dismissBtn
    ], { role: "status", "data-lights-notice": "1" });
  }

  function computeSummaryCounts(doc, fi) {
    var wf = wallFresh();
    var nodes = Array.isArray(doc && doc.nodes) ? doc.nodes : [];
    if (wf && nodes.length) {
      var ev = wf.evaluateMembers(nodes, nowMs(), {
        boardStale: isUnreach() || !!(fi && fi.stale),
        incomplete: !!(fi && fi.memInc),
        feedValidUntil: doc && doc.feed ? doc.feed.valid_until : null,
        anchor: ST.anchor
      });
      var c = ev.counts;
      return {
        down: c.down || 0,
        last_down: c.last_down || 0,
        warn: c.warn || 0,
        up: c.up || 0,
        stale: c.stale || 0,
        unmgd: c.unmgd || 0,
        not_up: (c.down || 0) + (c.warn || 0) + (c.stale || 0) + (c.unmgd || 0),
        total: c.total || 0
      };
    }
    var s = (doc && doc.summary) || {};
    var tot = s.total || 0;
    if (isUnreach() || (fi && fi.stale)) {
      return { down: 0, last_down: s.down || 0, warn: 0, up: 0, stale: tot, unmgd: 0, not_up: tot, total: tot };
    }
    return {
      down: s.down || 0,
      last_down: s.last_down || 0,
      warn: s.warn || 0,
      up: (fi && fi.memInc) ? 0 : (s.up || 0),
      stale: (s.stale || 0) + ((fi && fi.memInc) ? (s.up || 0) : 0),
      unmgd: s.unmgd || 0,
      not_up: (s.down || 0) + (s.warn || 0) + (s.stale || 0) + ((fi && fi.memInc) ? (s.up || 0) : 0) + (s.unmgd || 0),
      total: tot
    };
  }

  function buildAdHeaderPanel() {
    var api = ST.api || {};
    var W = typeof api.W === "function" ? api.W() : null;
    var hData = (W && W.health) || {};
    var adp = hData.ad_panel || null;
    var ads = hData.ad_summary || null;
    var kpis = Array.isArray(hData.kpis) ? hData.kpis : [];
    var kAd = null;
    for (var i = 0; i < kpis.length; i++) {
      if (kpis[i] && kpis[i].id === "ad") { kAd = kpis[i]; break; }
    }
    var adF = typeof api.feed === "function" ? api.feed("ad:db") : null;
    var adFresh = isUnreach() ? "stale" : (adF && typeof api.feedFresh === "function" ? api.feedFresh("ad:db") : "stale");
    var adCrit = adp ? (adp.crit || 0) : 0;
    var adWarn = adp ? (adp.warn || 0) : 0;
    var adSt = (isUnreach() || adFresh !== "ok")
      ? ((adFresh === "late" && adCrit > 0) ? "down" : (adFresh === "late" && adWarn > 0) ? "warn" : "stale")
      : (adCrit > 0 ? "down" : adWarn > 0 ? "warn" : "ok");
    var adBadge = adSt === "stale" ? "NOT CURRENT"
      : (adCrit > 0 && adWarn > 0) ? (adCrit + " DOWN \u00b7 " + adWarn + " WARN")
      : adCrit > 0 ? (adCrit + " DOWN")
      : adWarn > 0 ? (adWarn + " WARN")
      : "ALL HEALTHY";
    var metrics = [];
    if (adFresh === "ok" && ads && ads.read) {
      metrics.push(el("span", "ob-ad-chip" + (adCrit ? " is-down" : ""), ["DCs ", el("b", "", [String(ads.dcs || 0)])]));
      metrics.push(el("span", "ob-ad-chip" + (ads.failing ? " is-warn" : ""), ["Repl ", el("b", "", [ads.ok_pairs + "/" + ads.total_pairs])]));
      if (ads.max_lag_min != null) metrics.push(el("span", "ob-ad-chip", ["Lag ", el("b", "", [Math.round(ads.max_lag_min) + "m"])]));
    } else if (adFresh === "ok" && kAd && kAd.value && kAd.value !== "Not read") {
      metrics.push(el("span", "ob-ad-chip", ["Repl ", el("b", "", [String(kAd.value)])]));
    }
    if (adF && adF.asof != null && typeof api.ago === "function" && typeof api.ageS === "function") {
      metrics.push(el("span", "ob-ad-chip" + (adFresh !== "ok" ? " is-stale" : ""), ["AD DB ", el("b", "", [api.ago(api.ageS(adF.asof)).replace(" ago", "")])]));
    } else {
      metrics.push(el("span", "ob-ad-chip is-stale", ["AD DB ", el("b", "", ["not read"])]));
    }
    var wallHref = (api.wallPath || "/portal/wall") + "?view=ad";
    var adLink = el("a", "ob-hdr-ad st-" + adSt, [
      el("span", "ob-ad-top", [
        el("span", "ob-ad-title", ["AD Health"]),
        el("span", "ob-ad-badge st-" + adSt, [adBadge]),
        el("span", "ob-ad-go", ["Open AD \u2192"])
      ]),
      el("span", "ob-ad-metrics", metrics)
    ], {
      id: "ob-ad-panel",
      href: wallHref,
      "data-ob-open-ad": "1",
      title: "Open Active Directory health view"
    });
    adLink.addEventListener("click", function (ev) {
      ev.preventDefault();
      if (typeof api.openView === "function") api.openView("ad");
      else location.assign(wallHref);
    });
    return adLink;
  }

  function buildNetworkHeaderChip(doc, fi) {
    var api = ST.api || {};
    var netDisabled = typeof api.networkDisabled === "function" ? api.networkDisabled() : "";
    if (netDisabled) {
      return el("span", "ob-hdr-net is-later", [
        el("span", "ob-net-name", ["Network"]),
        el("span", "ob-net-badge", ["Coming later"])
      ], {
        id: "ob-net-chip",
        "aria-disabled": "true",
        "data-ob-net-later": "1",
        title: netDisabled
      });
    }
    var wf = wallFresh();
    var W = typeof api.W === "function" ? api.W() : null;
    var hData = (W && W.health) || {};
    var swH = typeof api.feed === "function" ? api.feed("sw:health") : null;
    var netEv = (wf && typeof wf.evaluateNetworkHealth === "function") ? wf.evaluateNetworkHealth({
      nowMs: nowMs(),
      unreach: isUnreach(),
      swHealthFeed: swH,
      healthFeedFresh: swH && typeof api.feedFresh === "function" ? api.feedFresh("sw:health") : "stale",
      healthData: hData,
      networkSummary: doc && doc.network_summary,
      boardStale: !!(fi && fi.stale),
      incomplete: !!(fi && fi.memInc),
      feedValidUntil: doc && doc.feed ? doc.feed.valid_until : null,
      anchor: ST.anchor
    }) : { st: "stale", badge: "NOT CURRENT" };
    var netHref = (api.wallPath || "/portal/wall") + "?view=network";
    var netWorstObj = netEv.netWorst && netEv.netWorst.obj ? netEv.netWorst.obj : "";
    var netLink = el("a", "ob-hdr-net st-" + netEv.st, [
      el("span", "ob-net-name", ["Network"]),
      el("span", "ob-net-badge st-" + netEv.st, [netEv.badge])
    ], {
      id: "ob-net-chip",
      href: netHref,
      "data-ob-open-net": "1",
      title: netWorstObj ? ("Open Network health view \u2014 " + netWorstObj) : "Open Network health view"
    });
    netLink.addEventListener("click", function (ev) {
      ev.preventDefault();
      if (typeof api.openView === "function") api.openView("network");
      else location.assign(netHref);
    });
    return netLink;
  }

  function buildOpsHeader(doc, fi) {
    var cnt = computeSummaryCounts(doc, fi);
    var downLabel = cnt.down + " Down" + (cnt.last_down ? " (+" + cnt.last_down + " last down)" : "");
    var downChip = el("button", "ob-sum-chip " + ((cnt.down > 0 || cnt.last_down > 0) ? "st-down" : "st-muted") + (ST.statusFilter === "down" ? " is-on" : ""), [downLabel], {
      type: "button",
      "data-ob-sum": "down",
      title: "Filter Ops board to Down nodes"
    });
    downChip.addEventListener("click", function () {
      ST.statusFilter = ST.statusFilter === "down" ? "all" : "down";
      renderAll();
    });

    var notUpParts = [];
    if (cnt.down) notUpParts.push(cnt.down + " down");
    if (cnt.warn) notUpParts.push(cnt.warn + " warn");
    if (cnt.stale) notUpParts.push(cnt.stale + " stale");
    if (cnt.unmgd) notUpParts.push(cnt.unmgd + " unmgd");
    var notUpCls = cnt.down ? "st-down" : cnt.warn ? "st-warn" : cnt.not_up ? "st-stale" : (fi.stale || fi.memInc ? "st-stale" : "st-up");
    var notUpChip = el("button", "ob-sum-chip " + notUpCls, [cnt.not_up + " Not up"], {
      type: "button",
      "data-ob-sum": "not-up",
      title: notUpParts.length ? ("Not up breakdown: " + notUpParts.join(", ") + " — click to view nodes") : "All monitored nodes up"
    });
    notUpChip.addEventListener("click", function () {
      ST.rightView = "nodes";
      if (cnt.down > 0) ST.statusFilter = "down";
      else if (cnt.warn > 0) ST.statusFilter = "warn";
      else if (cnt.stale > 0) ST.statusFilter = "stale";
      else ST.statusFilter = "all";
      renderAll();
    });

    var countsBox = el("div", "ob-hdr-counts", [
      downChip,
      notUpChip,
      cnt.warn > 0 ? el("span", "ob-sum-chip st-warn", [cnt.warn + " Warn"], { "data-ob-sum": "warn" }) : null,
      (cnt.stale > 0 || fi.stale || fi.memInc) ? el("span", "ob-sum-chip st-stale", [cnt.stale + " Not current"], { "data-ob-sum": "stale" }) : null,
      el("span", "ob-sum-chip st-meta", [cnt.total + " nodes"], { "data-ob-sum": "total" })
    ]);

    return el("div", "ob-hdr", [
      countsBox,
      buildAdHeaderPanel(),
      buildNetworkHeaderChip(doc, fi)
    ], { "aria-label": "Ops board summary and health" });
  }

  function openNetworkDrawer(titleLabel, nodes, counts, effSt) {
    ST.selectedCell = {
      isNetwork: true,
      pri: 4,
      svcId: "net",
      svcName: titleLabel || "Network equipment",
      area: "Network",
      nodes: Array.isArray(nodes) ? nodes : [],
      counts: counts || {},
      effSt: effSt || "stale"
    };
    renderAll();
    var closeBtn = document.getElementById("ob-drw-close");
    if (closeBtn) closeBtn.focus();
  }

  function buildNetworkBand(doc, fi) {
    var netEq = doc && doc.network_equipment;
    var maybeList = Array.isArray(doc && doc.maybe_network)
      ? doc.maybe_network
      : (netEq && Array.isArray(netEq.maybe_network) ? netEq.maybe_network : []);
    if (!netEq && !maybeList.length) return null;

    var wrap = el("div", "ob-net-band-wrap", null, { "data-ob-network-band": "1" });
    var allNodes = (netEq && Array.isArray(netEq.nodes)) ? netEq.nodes : [];
    var classes = (netEq && Array.isArray(netEq.classes)) ? netEq.classes : [];
    var wf = wallFresh();
    var netEv = (wf && allNodes.length)
      ? wf.evaluateMembers(allNodes, nowMs(), {
          boardStale: isUnreach() || !!(fi && fi.stale),
          incomplete: !!(fi && fi.memInc),
          feedValidUntil: doc && doc.feed ? doc.feed.valid_until : null,
          anchor: ST.anchor
        })
      : { status: (netEq && netEq.status) || "stale", counts: (netEq && netEq.counts) || { total: allNodes.length, up: 0, warn: 0, down: 0, stale: 0, unmgd: 0 } };
    var nc = netEv.counts || {};
    var bandSt = nc.down > 0 ? "down" : (nc.warn > 0 ? "warn" : (nc.stale > 0 || (fi && (fi.stale || fi.memInc)) ? "stale" : "up"));
    var accentCls = bandSt === "down" ? "accent-crit" : (bandSt === "warn" ? "accent-warn" : "accent-info");

    var panel = el("section", "ob-panel ob-net-band " + accentCls, null, {
      "aria-label": "Network equipment",
      "data-net-band": "1"
    });
    var tog = el("button", "ob-net-tog", [
      (ST.netExpanded ? "▾ " : "▸ ") + "Network equipment (" + (nc.total || allNodes.length) + ")"
    ], {
      type: "button",
      "aria-expanded": ST.netExpanded ? "true" : "false",
      "data-ob-net-toggle": "1"
    });
    tog.addEventListener("click", function () {
      ST.netExpanded = !ST.netExpanded;
      renderAll();
    });

    var chips = el("div", "ob-net-chips", [
      nc.down ? el("span", "ob-pill st-down", [nc.down + " Down"]) : null,
      nc.warn ? el("span", "ob-pill st-warn", [nc.warn + " Warn"]) : null,
      (nc.stale || (fi && (fi.stale || fi.memInc) && nc.up)) ? el("span", "ob-pill st-stale", [(nc.stale || 0) + " Stale"]) : null,
      (nc.up && !(fi && (fi.stale || fi.memInc))) ? el("span", "ob-pill st-up", [nc.up + " Up"]) : null,
      nc.unmgd ? el("span", "ob-pill st-unmgd", [nc.unmgd + " Unmgd"]) : null
    ]);

    panel.appendChild(el("div", "ob-panel-hd ob-net-band-hd", [
      el("div", "ob-net-hd-l", [
        tog,
        el("span", "ob-mx-sub", ["Separate from services · by class · worst first"])
      ]),
      chips
    ]));

    if (classes.length) {
      var clsRow = el("div", "ob-net-cls-bar");
      for (var ci = 0; ci < classes.length; ci++) {
        (function (clsObj) {
          var cNodes = Array.isArray(clsObj.nodes) ? clsObj.nodes : [];
          var cEv = (wf && cNodes.length)
            ? wf.evaluateMembers(cNodes, nowMs(), {
                boardStale: isUnreach() || !!(fi && fi.stale),
                incomplete: !!(fi && fi.memInc),
                feedValidUntil: doc && doc.feed ? doc.feed.valid_until : null,
                anchor: ST.anchor
              })
            : { status: clsObj.status || "stale", counts: clsObj.counts || { total: cNodes.length } };
          var cc = cEv.counts || {};
          var cst = cc.down > 0 ? "down" : (cc.warn > 0 ? "warn" : (cc.stale > 0 || (fi && (fi.stale || fi.memInc)) ? "stale" : "up"));
          var lbl = clsObj.name + " " + (cc.total || cNodes.length) +
            (cc.down ? " (" + cc.down + "D)" : cc.warn ? " (" + cc.warn + "W)" : "");
          var btn = el("button", "ob-net-cls-chip " + stateClass(cst), [lbl], {
            type: "button",
            "data-ob-net-class": clsObj.name,
            title: clsObj.name + ": click to inspect devices and classification reasons"
          });
          btn.addEventListener("click", function () {
            openNetworkDrawer("Network equipment · " + clsObj.name, cNodes, cc, cst);
          });
          clsRow.appendChild(btn);
        })(classes[ci]);
      }
      panel.appendChild(clsRow);
    }

    if (ST.netExpanded) {
      var body = el("div", "ob-net-body");
      if (!classes.length) {
        body.appendChild(el("div", "ob-net-empty", ["No network equipment classified."]));
      } else {
        for (var cj = 0; cj < classes.length; cj++) {
          (function (clsObj) {
            var cNodes = Array.isArray(clsObj.nodes) ? clsObj.nodes : [];
            var cEv = (wf && cNodes.length)
              ? wf.evaluateMembers(cNodes, nowMs(), {
                  boardStale: isUnreach() || !!(fi && fi.stale),
                  incomplete: !!(fi && fi.memInc),
                  feedValidUntil: doc && doc.feed ? doc.feed.valid_until : null,
                  anchor: ST.anchor
                })
              : { status: clsObj.status || "stale", counts: clsObj.counts || { total: cNodes.length } };
            var cc = cEv.counts || {};
            var sec = el("div", "ob-net-cls-sec");
            sec.appendChild(el("div", "ob-net-cls-sec-hd", [
              el("span", "ob-net-cls-sec-nm", [clsObj.name + " (" + (cc.total || cNodes.length) + ")"]),
              el("div", "ob-net-chips", [
                cc.down ? el("span", "ob-pill st-down", [cc.down + " Down"]) : null,
                cc.warn ? el("span", "ob-pill st-warn", [cc.warn + " Warn"]) : null,
                cc.stale ? el("span", "ob-pill st-stale", [cc.stale + " Stale"]) : null,
                cc.up ? el("span", "ob-pill st-up", [cc.up + " Up"]) : null
              ])
            ]));
            var grid = el("div", "ob-net-nodes");
            var shown = cNodes.slice(0, 24);
            for (var ni = 0; ni < shown.length; ni++) {
              (function (nd) {
                var est = nodeUiState(nd, doc, fi);
                var nbtn = el("button", "ob-net-node " + stateClass(est), [
                  el("span", "ob-net-dot " + stateClass(est)),
                  el("span", "ob-net-nm", [nd.name || "Unknown"]),
                  nd.site ? el("span", "ob-net-site", [nd.site]) : null
                ], {
                  type: "button",
                  title: (nd.name || "") + " — " + (nd.network_summary || "classified as network equipment")
                });
                nbtn.addEventListener("click", function () {
                  openNetworkDrawer("Network equipment · " + clsObj.name, [nd], { total: 1 }, est);
                });
                grid.appendChild(nbtn);
              })(shown[ni]);
            }
            if (cNodes.length > shown.length) {
              var moreBtn = el("button", "ob-net-more", ["+" + (cNodes.length - shown.length) + " more…"], { type: "button" });
              moreBtn.addEventListener("click", function () {
                var cst = cc.down > 0 ? "down" : (cc.warn > 0 ? "warn" : (cc.stale > 0 ? "stale" : "up"));
                openNetworkDrawer("Network equipment · " + clsObj.name, cNodes, cc, cst);
              });
              grid.appendChild(moreBtn);
            }
            sec.appendChild(grid);
            body.appendChild(sec);
          })(classes[cj]);
        }
      }
      panel.appendChild(body);
    }
    wrap.appendChild(panel);

    if (maybeList.length) {
      var mbTog = el("button", "ob-maybe-tog", [
        (ST.maybeExpanded ? "▾ " : "▸ ") + "Maybe network (check) (" + maybeList.length + ")"
      ], {
        type: "button",
        "aria-expanded": ST.maybeExpanded ? "true" : "false",
        "data-ob-maybe-toggle": "1"
      });
      mbTog.addEventListener("click", function () {
        ST.maybeExpanded = !ST.maybeExpanded;
        renderAll();
      });
      var mbPanel = el("section", "ob-panel ob-maybe-band", [
        el("div", "ob-panel-hd ob-maybe-hd", [
          mbTog,
          el("span", "ob-mx-sub", ["Low score — stayed in their service"])
        ])
      ], { "aria-label": "Maybe network check list", "data-maybe-network": "1" });
      if (ST.maybeExpanded) {
        var mList = el("div", "ob-maybe-list");
        for (var mi = 0; mi < maybeList.length; mi++) {
          var m = maybeList[mi];
          mList.appendChild(el("div", "ob-maybe-row", [
            el("span", "ob-maybe-nm", [m.name || ""]),
            el("span", "ob-maybe-svc", ["in " + (m.svc || "Service Unknown")]),
            m.device_class ? el("span", "ob-maybe-cls", [m.device_class]) : null,
            el("span", "ob-maybe-why", [(Array.isArray(m.reasons) && m.reasons.length) ? m.reasons.join("; ") : (m.summary || "")])
          ]));
        }
        mbPanel.appendChild(mList);
      }
      wrap.appendChild(mbPanel);
    }
    return wrap;
  }

  function buildDrawer(doc, fi) {
    var sel = ST.selectedCell;
    if (!sel) return null;
    // Re-resolve live cell from doc so freshness expiry updates an open drawer
    var liveHit = sel.isNetwork ? null : findCellForAlertOrNode(sel.svcId, sel.svcName, sel.area);
    var liveCell = liveHit ? liveHit.cell : null;
    var liveEv = liveCell ? evalCell(liveCell, doc, fi) : null;
    var effSt = liveEv ? cellUiState(liveEv) : sel.effSt;
    var cnt = (liveEv && liveEv.counts) || sel.counts || {};
    var nlist = liveCell && Array.isArray(liveCell.nodes) ? liveCell.nodes : (Array.isArray(sel.nodes) ? sel.nodes : []);

    var frag = document.createDocumentFragment();
    var backdrop = el("div", "ob-drawer-backdrop");
    backdrop.addEventListener("click", closeDrawer);

    var drw = el("aside", "ob-drawer", null, {
      role: "dialog",
      "aria-modal": "true",
      "aria-labelledby": "ob-drw-title"
    });

    var openSvcBtn = null;
    if (!sel.isNetwork) {
      openSvcBtn = el("button", "ob-drw-svc-btn", ["Open in Services \u2192"], {
        type: "button",
        id: "ob-drw-open-svc",
        "data-ob-open-services": sel.svcId + ":" + sel.area
      });
      openSvcBtn.addEventListener("click", function () {
        var svcId = sel.svcId;
        var areaCode = sel.area;
        closeDrawer();
        if (ST.api && typeof ST.api.openServiceDetail === "function") {
          ST.api.openServiceDetail(svcId, areaCode);
        }
      });
    }

    var closeBtn = el("button", "ob-drw-close", ["Close"], { type: "button", id: "ob-drw-close" });
    closeBtn.addEventListener("click", closeDrawer);

    var drwTitle = sel.isNetwork ? sel.svcName : (sel.svcName + " \u00b7 " + sel.area);
    var drwSub = sel.isNetwork
      ? ("Network equipment \u00b7 " + stateLabel(effSt, !!(liveEv && liveEv.lastDown)) + " \u00b7 " + (cnt.total || nlist.length) + " device" + ((cnt.total || nlist.length) === 1 ? "" : "s"))
      : ("Priority " + (sel.pri <= 3 ? sel.pri : "Other") + " \u00b7 " + stateLabel(effSt, !!(liveEv && liveEv.lastDown)) +
         " \u00b7 " + (cnt.total || nlist.length) + " node" + ((cnt.total || nlist.length) === 1 ? "" : "s"));

    var hd = el("div", "ob-drw-hd", [
      el("div", "ob-drw-hd-text", [
        el("h3", "", [drwTitle], { id: "ob-drw-title" }),
        el("p", "ob-drw-sub", [drwSub])
      ]),
      el("div", "ob-drw-acts", [openSvcBtn, closeBtn])
    ]);
    drw.appendChild(hd);

    var pills = el("div", "ob-drw-pills", [
      cnt.down ? el("span", "ob-pill st-down", [cnt.down + " Down"]) : null,
      cnt.last_down ? el("span", "ob-pill st-stale", [cnt.last_down + " Last down"]) : null,
      cnt.warn ? el("span", "ob-pill st-warn", [cnt.warn + " Warning"]) : null,
      cnt.stale ? el("span", "ob-pill st-stale", [cnt.stale + " Stale"]) : null,
      cnt.unmgd ? el("span", "ob-pill st-unmgd", [cnt.unmgd + " Unmanaged"]) : null,
      cnt.up ? el("span", "ob-pill st-up", [cnt.up + " Up"]) : null
    ]);
    drw.appendChild(pills);

    var body = el("div", "ob-drw-body");
    for (var i = 0; i < nlist.length; i++) {
      var n = nlist[i];
      var est = nodeUiState(n, doc, fi);
      var lastDn = isNodeLastDown(n, est);
      var dur = nodeDurText(Object.assign({}, n, { status: est }));
      var meta = el("div", "ob-drw-meta", [
        n.ip ? el("span", "", ["IP: ", el("b", "", [n.ip])]) : null,
        n.site ? el("span", "", ["Site: ", el("b", "", [n.site])]) : null,
        n.network_class ? el("span", "", ["Class: ", el("b", "", [n.network_class])]) : null,
        (doc.owner_property && n.owner) ? el("span", "", ["Owner: ", el("b", "", [n.owner])]) : null,
        (typeof n.rt === "number" && n.rt >= 0) ? el("span", "", ["RT: ", el("b", "", [Math.round(n.rt) + " ms"])]) : null,
        (typeof n.loss === "number" && n.loss > 0) ? el("span", "", ["Loss: ", el("b", "", [Math.round(n.loss) + "%"])]) : null
      ]);
      var netSummary = n.network_summary || (n.is_network ? ("classified as network equipment" + (Array.isArray(n.network_reasons) && n.network_reasons.length ? ": " + n.network_reasons.join("; ") : "")) : "");
      var card = el("div", "ob-drw-node " + stateClass(est), [
        el("div", "ob-drw-node-top", [
          el("span", "ob-drw-host", [n.name || "Unknown"]),
          el("span", "ob-pill " + stateClass(est), [stateLabel(est, lastDn)])
        ]),
        meta,
        netSummary ? el("div", "ob-drw-net-cls", [netSummary]) : null,
        n.source_tag ? el("div", "ob-drw-why", [n.source_tag], n.service_host_glob ? { title: n.service_host_glob } : null) : null,
        dur ? el("div", "ob-drw-dur", [dur]) : null,
        n.why ? el("div", "ob-drw-why", [n.why]) : null
      ]);
      body.appendChild(card);
    }
    drw.appendChild(body);
    frag.appendChild(backdrop);
    frag.appendChild(drw);
    return frag;
  }

  function renderAll() {
    if (ST.destroyed || !ST.stage || !ST.root) return;
    clear(ST.root);
    var noticeEl = buildLightsNotice();
    if (noticeEl) ST.root.appendChild(noticeEl);
    var doc = ST.doc;
    if (!doc) {
      ST.root.appendChild(el("p", "note", ["Loading Ops board\u2026"]));
      return;
    }
    var fi = feedFreshInfo(doc);

    if (fi.stale || fi.memInc) {
      var why = (doc.feed && doc.feed.why) ? (" (" + doc.feed.why + ")") : "";
      ST.root.appendChild(el("div", "ob-banner is-stale", [
        el("b", "", ["Feed not current"]),
        " \u2014 showing last known state; no service cell is shown green" + why + "."
      ], { role: "status" }));
    }

    ST.root.appendChild(buildOpsHeader(doc, fi));

    var grid = el("div", "ob-grid");
    var leftCol = el("div", "ob-left");
    leftCol.appendChild(buildMatrixPanel(doc, fi));
    var netBand = buildNetworkBand(doc, fi);
    if (netBand) leftCol.appendChild(netBand);
    grid.appendChild(leftCol);

    var right = el("div", "ob-right");
    right.appendChild(buildControlsCard(doc, fi));
    right.appendChild(buildPriorityLegend());

    if (ST.rightView === "nodes") {
      right.appendChild(buildNodesPanel(doc, fi));
    } else {
      var al = doc.alerts || { node_down: [], other: [], acknowledged: [] };
      right.appendChild(buildAlertTable("down", "Node Down Alerts & Time in State", "accent-crit", al.node_down || [], doc.alerts_status, doc));
      right.appendChild(buildAlertTable("other", "Other Alerts & Time in State", "accent-warn", al.other || [], doc.alerts_status, doc));
      right.appendChild(buildAlertTable("ack", "Acknowledged Alerts & Time in State", "accent-info", al.acknowledged || [], doc.alerts_status, doc));
      right.appendChild(buildTempsTable(doc));
    }

    grid.appendChild(right);
    ST.root.appendChild(grid);

    var drw = buildDrawer(doc, fi);
    if (drw) ST.root.appendChild(drw);
  }

  function freshSig(doc) {
    var wf = wallFresh();
    var adSig = (ST.api && typeof ST.api.feedFresh === "function" && ST.api.feed && ST.api.feed("ad:db")) ? ST.api.feedFresh("ad:db") : "";
    if (wf && typeof wf.opsBoardSignature === "function") {
      return wf.opsBoardSignature(doc, nowMs(), {
        unreach: isUnreach(),
        requireAsof: true,
        anchor: ST.anchor
      }) + "|AD:" + adSig;
    }
    var fi = feedFreshInfo(doc);
    return fi.fresh + "|" + (fi.memInc ? "1" : "0") + "|" + (isUnreach() ? "U" : "") + "|AD:" + adSig;
  }

  function fetchBoard() {
    if (ST.destroyed || !ST.api) return Promise.resolve();
    var pollSeq = ++ST.pollSeq;
    var base = String(ST.api.src || "/portal/api/wall").replace(/api\/wall$/, "api/wall/ops-board");
    var sentMono = (typeof performance !== "undefined" && performance && typeof performance.now === "function") ? performance.now() : Date.now();
    return fetch(base, { headers: { Accept: "application/json" }, credentials: "same-origin", cache: "no-store" })
      .then(function (res) {
        if (!res.ok) throw new Error("HTTP " + res.status);
        return res.json();
      })
      .then(function (doc) {
        if (ST.destroyed || pollSeq <= ST.appliedPollSeq) return;
        ST.appliedPollSeq = pollSeq;
        ST.doc = doc;
        var wf = wallFresh();
        if (doc && doc.now != null && !isFrozen()) {
          ST.anchor = (wf && typeof wf.monotonicAnchor === "function")
            ? wf.monotonicAnchor(doc, sentMono, ST.anchor)
            : { sentMonoMs: sentMono, serverNowMs: doc.now * 1000, nowMs: function () { return doc.now * 1000; } };
        }
        ST.lastSig = freshSig(doc);
        renderAll();
      })
      .catch(function (err) {
        if (ST.destroyed || pollSeq <= ST.appliedPollSeq || !ST.root) return;
        if (!ST.doc) {
          clear(ST.root);
          ST.root.appendChild(el("div", "ancc-err", [
            el("h2", "", ["SA-ANCC-01 · Ops board unavailable"]),
            el("p", "", ["Cause: " + String(err && err.message ? err.message : err)])
          ]));
        }
      });
  }

  function onKeyDown(ev) {
    if (ev.key === "Escape" && ST.selectedCell) {
      closeDrawer();
    }
  }

  function leave() {
    ST.destroyed = true;
    ST.appliedPollSeq = ST.pollSeq;
    if (ST.timer !== null) { clearInterval(ST.timer); ST.timer = null; }
    if (ST.tickTimer !== null) { clearInterval(ST.tickTimer); ST.tickTimer = null; }
    if (ST.escBound) {
      document.removeEventListener("keydown", onKeyDown);
      ST.escBound = false;
    }
    ST.selectedCell = null;
    ST.root = null;
    ST.stage = null;
  }

  function render(api, stage) {
    var sameMount = !ST.destroyed && ST.stage === stage && ST.root && ST.root.parentNode === stage;
    ST.api = api;
    ST.stage = stage;
    ST.destroyed = false;

    if (!sameMount) {
      ST.cellsMode = readCellsPref(api);
      ST.root = el("div", "ob-wrap", null, { id: "ops-board-root" });
      clear(stage);
      stage.appendChild(ST.root);
      if (!ST.escBound) {
        document.addEventListener("keydown", onKeyDown);
        ST.escBound = true;
      }
      renderAll();
      fetchBoard();
      if (!isFrozen() && ST.timer === null) {
        ST.timer = setInterval(fetchBoard, 30000);
        ST.tickTimer = setInterval(function () {
          if (!ST.doc) return;
          var sig = freshSig(ST.doc);
          if (sig !== ST.lastSig) {
            ST.lastSig = sig;
            renderAll();
          }
        }, 2000);
      }
    } else {
      renderAll();
    }
  }

  window.SAWallOpsBoard = {
    render: render,
    leave: leave
  };
})();
