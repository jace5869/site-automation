/* 1.157.0: ops-kit - the portal's small kit for a live operations page (read-only). Pair with ops-kit.css.
   Standard browser JS, no library, strict CSP (never an inline style attribute: widths go on el.style).

   HOW TO BUILD A PAGE WITH IT (static/snapmirror.js is the worked example):
     1. The page's shell markup (containers with ids) - the kit never draws the page frame.
     2. fetch the page's JSON, then on every load:
        OpsKit.tiles(el, defs, activeKey, onPick)            KPI tiles: click one to filter (tone: blue|violet|teal|ok|red|amber|slate)
        OpsKit.live(el, {reads, left, refresh, zone})         the LIVE / STALE / REPORT DB / NOT READ pill with read time, age and the countdown
        OpsKit.table(el, {cols, rows, state, ...})            the data table from a column config (see COLUMN below)
        OpsKit.flowMap(svg, popEl, {nodes, edges, ...})       source -> destination strip: nodes by site (node: {name, site, sub?, cls?}), lines with count + worst state, moving dashes
        OpsKit.crossHighlight(tableEl, map)                   hover a row: its line lights; hover a line: its rows light
        OpsKit.columnsMenu(btn, menu, cols, state, onChange)  the Columns show/hide menu (remembered in localStorage)
        OpsKit.motion(btn, root, key)                         the Motion on/off button (off with prefers-reduced-motion)
        OpsKit.collapsible(card, {key, what, summary})       a card folds to its header line + a one-line summary (remembered per browser)
        OpsKit.search(rows, q, fields)                        every word of q must match one of the row's fields
        OpsKit.select(el, options, value, allLabel)           a filter select (chip look) from [{value, label}]
        OpsKit.chip(st, text, title)                          a status chip (ok | warning | critical | unknown | info | src)
        OpsKit.fmt.bytes / dur / time(iso, zone) / ago(sec)   formatting that never gives 0 for "not read" ("?")
     3. COLUMN = {key, label, kind, width, prio, lim, sort, cell, title}
          kind:  name  - cell(row) -> {main, sub, href, title}: main and sub never wrap or break mid-word (ellipsis + tooltip)
                 num | size | dur | date - row[key] formatted, nowrap, tabular numbers (null -> "?")
                 chip  - cell(row) -> {st, text, title}
                 html  - cell(row) -> markup you made (use OpsKit.esc)
          width: a percentage of the table ("9%"); prio 2 = hidden under 900 px (say so in the page's narrow note), prio 1 = always
          lim:   a small second heading line (a limit, a unit) - at most one line
          sort:  fn(row) -> value (null = last whichever way); title: fn(row) -> tooltip of the cell
        table options: state {sort, dir, cols}, edgeOf(row) -> the map line's id (cross-highlight), whyOf(row) -> {st, text} for a
        sub-row (only when there is one: no empty expands), empty: the text when no row, onSort(), hiddenCols: ids forced visible.
   FORMATTING RULES the kit enforces (ops-kit.css): no overflow-wrap:anywhere / word-break on names; numbers, dates, durations,
   sizes, chips and pills on one line (white-space: nowrap, tabular-nums); headers at most two lines + the lim line; a truncated
   name carries its full text in title; no side scroll: table-layout fixed, every cell overflow hidden. */
(function () {
  "use strict";
  var K = {};
  var RANK = {critical: 0, warning: 1, unknown: 2, ok: 3};
  K.RANK = RANK;

  K.esc = function (s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return {"&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;"}[c]; }); };
  K.lsGet = function (k) { try { return localStorage.getItem(k); } catch (e) { return null; } };
  K.lsSet = function (k, v) { try { localStorage.setItem(k, v); } catch (e) { /* a private window */ } };

  K.fmt = {
    bytes: function (n) {
      if (n == null || isNaN(n)) { return "?"; }
      var u = ["B", "KB", "MB", "GB", "TB", "PB"], i = 0, v = Number(n);
      while (v >= 1000 && i < u.length - 1) { v /= 1000; i++; }
      return (i === 0 ? String(Math.round(v)) : v.toFixed(v >= 100 ? 0 : 1)) + " " + u[i];
    },
    dur: function (s) {
      if (s == null || isNaN(s)) { return "?"; }
      s = Math.round(Number(s));
      var d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
      if (d) { return d + "d " + h + "h"; }
      if (h) { return h + "h " + (m < 10 ? "0" : "") + m + "m"; }
      if (m) { return m + "m " + (s % 60 < 10 ? "0" : "") + (s % 60) + "s"; }
      return s + "s";
    },
    time: function (iso, zone) {
      if (!iso) { return "never"; }
      var d = new Date(iso);
      if (isNaN(d.getTime())) { return String(iso); }
      try {
        return new Intl.DateTimeFormat(undefined, {month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: zone || undefined}).format(d).replace(",", "");
      } catch (e) {
        return d.toISOString().slice(5, 16).replace("T", " ");
      }
    },
    ago: function (sec) { return sec == null ? "not read" : K.fmt.dur(sec) + " ago"; }
  };

  K.chip = function (st, text, title) {
    return '<span class="ok-pill ' + K.esc(st || "unknown") + '" title="' + K.esc(title || text) + '">' + K.esc(text) + '</span>';
  };

  K.search = function (rows, q, fields) {
    q = String(q || "").trim().toLowerCase();
    if (!q) { return rows; }
    var words = q.split(/\s+/);
    return rows.filter(function (r) {
      var s = fields.map(function (f) { return typeof f === "function" ? f(r) : r[f]; }).join(" ").toLowerCase();
      return words.every(function (w) { return s.indexOf(w) >= 0; });
    });
  };

  K.select = function (el, options, value, allLabel) {
    var h = allLabel ? '<option value="all">' + K.esc(allLabel) + '</option>' : "";
    options.forEach(function (o) { h += '<option value="' + K.esc(o.value) + '">' + K.esc(o.label) + '</option>'; });
    el.innerHTML = h;
    el.value = value;
    if (el.value !== value) { el.value = "all"; }
    el.classList.toggle("on", el.value !== "all");
    return el.value;
  };

  // ---------- tiles ----------
  K.tiles = function (el, defs, active, onPick) {
    el.innerHTML = defs.map(function (t) {
      return '<button type="button" class="ok-tile t-' + K.esc(t.tone || "slate") + (active === t.key ? " on" : "") + (t.static ? " static" : "") + '" data-f="' + K.esc(t.key) + '" title="' + K.esc(t.title || t.label) + '"' + (t.static ? ' aria-disabled="true"' : "") + '>' +
        '<span class="k">' + K.esc(t.label) + '</span><span class="v">' + K.esc(t.value) + '</span><span class="s">' + K.esc(t.sub || "") + '</span><span class="f">' + K.esc(t.foot || "") + '</span></button>';
    }).join("");
    Array.prototype.forEach.call(el.querySelectorAll(".ok-tile"), function (b) {
      b.addEventListener("click", function () {
        var d = defs.filter(function (t) { return t.key === b.getAttribute("data-f"); })[0];
        if (!d || d.static) { return; }
        onPick(d.key);
      });
    });
  };

  // ---------- the live pill ----------
  K.live = function (el, o) {
    var reads = o.reads || [], live = reads.filter(function (x) { return x.source === "live"; }), db = reads.filter(function (x) { return x.source === "report_db"; })[0];
    var okLive = live.filter(function (x) { return x.state === "ok"; }), cls = "ok-live", txt, dot = el.querySelector("b"), t = el.querySelector("span");
    if (okLive.length) {
      var newest = okLive.reduce(function (a, b) { return (a.age_s == null || (b.age_s != null && b.age_s < a.age_s)) ? b : a; });
      var stale = okLive.some(function (x) { return x.fresh === "stale"; });
      cls += stale ? " stale" : "";
      txt = (stale ? "STALE" : "LIVE") + " · read " + K.fmt.time(newest.at, o.zone) + " · " + K.fmt.ago(newest.age_s) + (live.length > okLive.length ? " · " + (live.length - okLive.length) + " cluster(s) not read" : "");
    } else if (db && db.state === "ok") {
      cls += " db";
      txt = "REPORT DB · run " + K.fmt.time(db.at, o.zone) + " · " + K.fmt.ago(db.age_s) + (live.length ? " · live source not read" : "");
    } else {
      cls += " bad";
      txt = "NOT READ" + (live.length ? " · " + live.length + " live source(s) failed" : "") + (db ? " · " + (db.why || "no report DB run") : "");
    }
    el.className = cls;
    if (!dot) { el.insertAdjacentHTML("afterbegin", "<b></b><span></span>"); t = el.querySelector("span"); }
    t.textContent = txt + (o.left != null ? " · next " + o.left + " s" : "");
  };
  K.liveTick = function (el, left) {
    var t = el && el.querySelector("span");
    if (t) { t.textContent = t.textContent.replace(/next \d+ s$/, "next " + left + " s"); }
  };

  // ---------- motion ----------
  K.motion = function (btn, root, key) {
    var rm = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    var on = !rm && K.lsGet(key) !== "0";
    var apply = function () {
      root.classList.toggle("ok-motion-off", !on);
      btn.setAttribute("aria-pressed", on ? "true" : "false");
      btn.textContent = rm ? "Motion off (system setting)" : (on ? "▶ Motion on" : "⏸ Motion off");
      btn.disabled = !!rm;
    };
    apply();
    btn.addEventListener("click", function () { on = !on; K.lsSet(key, on ? "1" : "0"); apply(); });
  };

  // ---------- columns menu ----------
  K.columnsMenu = function (btn, menu, cols, state, onChange) {
    btn.addEventListener("click", function () { var open = menu.hidden; menu.hidden = !open; btn.setAttribute("aria-expanded", open ? "true" : "false"); });
    document.addEventListener("click", function (e) { if (!menu.hidden && !e.target.closest(".ok-cols")) { menu.hidden = true; btn.setAttribute("aria-expanded", "false"); } });
    menu.innerHTML = cols.map(function (c) { return '<label><input type="checkbox" data-col="' + K.esc(c.key) + '"' + (state.cols[c.key] === false ? "" : " checked") + '> ' + K.esc(c.label) + '</label>'; }).join("");
    menu.addEventListener("change", function (e) {
      var k = e.target.getAttribute("data-col"); if (!k) { return; }
      state.cols[k] = e.target.checked; onChange();
    });
  };
  K.applyCols = function (root, cols, state) {
    var forced = false;
    cols.forEach(function (c) {
      root.classList.toggle("ok-colhide-" + c.key, state.cols[c.key] === false);
      if (state.cols[c.key] === true && c.prio >= 2) { forced = true; }
    });
    root.classList.toggle("ok-cols-forced", forced);
  };

  // ---------- table ----------
  function nameCell(v) {
    v = v || {};
    var main = v.main == null ? "?" : String(v.main), title = v.title || (v.sub ? main + " · " + v.sub : main);
    var inner = v.href ? '<a href="' + K.esc(v.href) + '" title="' + K.esc(v.linkTitle || ("Open " + main)) + '">' + K.esc(main) + ' ↗</a>' : K.esc(main);
    return '<span class="ok-name" title="' + K.esc(title) + '">' + inner + '</span>' + (v.sub != null ? '<span class="ok-sub" title="' + K.esc(v.subTitle || v.sub) + '">' + K.esc(v.sub) + '</span>' : "");
  }
  function kindCell(c, r) {
    var v = c.cell ? c.cell(r) : r[c.key];
    switch (c.kind) {
      case "name": return nameCell(v);
      case "chip": v = v || {}; return K.chip(v.st, v.text == null ? "?" : v.text, v.title) + (v.sub ? '<span class="ok-sub" title="' + K.esc(v.sub) + '">' + K.esc(v.sub) + '</span>' : "");
      case "size": return '<span class="ok-num" title="' + K.esc(c.title ? c.title(r) : K.fmt.bytes(v)) + '">' + K.esc(K.fmt.bytes(v)) + '</span>';
      case "dur": return '<span class="ok-num" title="' + K.esc(c.title ? c.title(r) : K.fmt.dur(v)) + '">' + K.esc(K.fmt.dur(v)) + '</span>';
      case "date": return '<span class="ok-num" title="' + K.esc(c.title ? c.title(r) : (v || "never")) + '">' + K.esc(K.fmt.time(v, c.zone)) + '</span>';
      case "num": return '<span class="ok-num" title="' + K.esc(c.title ? c.title(r) : (v == null ? "not read" : v)) + '">' + K.esc(v == null ? "?" : v) + '</span>';
      case "html": return v == null ? "" : String(v);
      default: return '<span class="ok-name" title="' + K.esc(v == null ? "" : v) + '">' + K.esc(v == null ? "?" : v) + '</span>';
    }
  }
  K.table = function (el, o) {
    var cols = o.cols, st = o.state, rows = o.rows.slice();
    var sortCol = cols.filter(function (c) { return c.key === st.sort; })[0];
    var k = (sortCol && sortCol.sort) || o.defaultSort || function (r) { return r.id; };
    rows.sort(function (a, b) {
      var x = k(a), y = k(b);
      if (x == null || y == null) { return x == null && y == null ? 0 : x == null ? 1 : -1; }   // not read: last, whichever way the sort goes
      return (x > y ? 1 : x < y ? -1 : 0) * (st.dir || 1);
    });
    var h = '<thead><tr>' + cols.map(function (c) {
      var on = st.sort === c.key;
      return '<th class="ok-c-' + K.esc(c.key) + (on ? " sorted" : "") + (c.prio >= 2 ? " ok-prio2" : "") + '" data-k="' + K.esc(c.key) + '" scope="col" title="Sort by ' + K.esc(c.label) + '">' +
        K.esc(c.label) + '<span class="ar">' + (on ? (st.dir > 0 ? "▲" : "▼") : "↕") + '</span>' + (c.lim ? '<span class="lim">' + K.esc(c.lim) + '</span>' : "") + '</th>';
    }).join("") + '</tr></thead>';
    var ncols = cols.length;
    rows.forEach(function (r) {
      var why = o.whyOf ? o.whyOf(r) : null, edge = o.edgeOf ? o.edgeOf(r) : "";
      h += '<tbody data-id="' + K.esc(r.id) + '"' + (edge ? ' data-edge="' + K.esc(edge) + '"' : "") + '><tr class="ok-main' + (why && why.text ? " has-why" : "") + '">' +
        cols.map(function (c) { return '<td class="ok-c-' + K.esc(c.key) + (c.prio >= 2 ? " ok-prio2" : "") + '">' + kindCell(c, r) + '</td>'; }).join("") + '</tr>' +
        (why && why.text ? '<tr class="ok-why ' + K.esc(why.st || "unknown") + '"><td colspan="' + ncols + '">⚠ ' + K.esc(why.text) + '</td></tr>' : "") + '</tbody>';
    });
    if (!rows.length) { h += '<tbody class="ok-empty"><tr><td colspan="' + ncols + '">' + K.esc(o.empty || "Nothing to show.") + '</td></tr></tbody>'; }
    el.innerHTML = h;
    Array.prototype.forEach.call(el.querySelectorAll("th[data-k]"), function (th) {
      th.addEventListener("click", function () { var key = th.getAttribute("data-k"); if (st.sort === key) { st.dir = -(st.dir || 1); } else { st.sort = key; st.dir = 1; } if (o.onSort) { o.onSort(); } });
    });
    Array.prototype.forEach.call(el.querySelectorAll("[data-w]"), function (i) { i.style.width = i.getAttribute("data-w") + "%"; });
    K.fitCols(el, cols);
    if (!el.__okFit) { el.__okFit = function () { K.fitCols(el, cols); }; fitQueue.push(el.__okFit); }
    Array.prototype.forEach.call(el.querySelectorAll(".ok-name:not([title]), .ok-sub:not([title])"), function (x) { if (!x.querySelector("[title]")) { x.setAttribute("title", x.textContent.trim()); } });
    if (o.onHover) {
      Array.prototype.forEach.call(el.querySelectorAll("tbody[data-edge]"), function (b) {
        b.addEventListener("mouseenter", function () { o.onHover(b.getAttribute("data-edge"), b.getAttribute("data-id")); });
        b.addEventListener("mouseleave", function () { o.onHover(null); });
      });
    }
    return rows;
  };
  // the visible columns share the width by their config (table-layout fixed counts hidden columns otherwise): again on resize
  K.fitCols = function (el, cols) {
    var ths = Array.prototype.slice.call(el.querySelectorAll("thead th[data-k]")), vis = [], sum = 0;
    ths.forEach(function (th) {
      var c = cols.filter(function (x) { return x.key === th.getAttribute("data-k"); })[0], w = c && parseFloat(c.width) || 10;
      if (th.offsetParent !== null) { vis.push([th, w]); sum += w; }
    });
    vis.forEach(function (p) { p[0].style.width = (p[1] / (sum || 1) * 100).toFixed(2) + "%"; });
  };
  var fitQueue = [];
  window.addEventListener("resize", function () { fitQueue.forEach(function (f) { f(); }); });
  K.tableHighlight = function (el, edge, id) {
    Array.prototype.forEach.call(el.querySelectorAll("tbody[data-edge]"), function (b) {
      b.classList.toggle("hl", !!edge && b.getAttribute("data-edge") === edge && (id == null || b.getAttribute("data-id") === id));
    });
  };

  // ---------- the flow map strip ----------
  // Nodes on a grid inside each site box (fixed node size and spacing, the box sized to its count); the boxes flow left to right
  // and wrap to the next row when the strip is narrow, at a 1:1 scale (text stays 11 px, nothing clipped). Lines are quadratic
  // curves between node edges, bent to one side by direction (a pair's two directions never share a path), the label a pill at the
  // curve's midpoint. Drawn again on resize.
  var NODE_W = 150, NODE_H = 38, GAP_X = 14, GAP_Y = 16, BOX_PAD = 12, BOX_HEAD = 26, BOX_GAP = 18, MAX_COLS = 3, LINE_ROOM = 64;   // LINE_ROOM: space under the boxes for the curves and their labels
  function mapLayout(o, width) {
    var bySite = {}, order = [];
    o.nodes.forEach(function (c) { var s = c.site || "No site"; if (!bySite[s]) { bySite[s] = []; order.push(s); } bySite[s].push(c.name); });
    if (o.edges.some(function (e) { return e.dst === "?" || e.src === "?"; })) { bySite["?"] = ["?"]; order.push("?"); }
    order.sort(function (a, b) { return (a === "?") - (b === "?") || (a === "No site") - (b === "No site") || a.localeCompare(b); });
    var W = Math.max(360, width || 1200), boxes = [], x = 8, y = 6, rowH = 0, nodes = {};
    order.forEach(function (site) {
      var list = bySite[site], n = list.length, cols = Math.min(MAX_COLS, n), rows = Math.ceil(n / cols);
      var bw = BOX_PAD * 2 + cols * NODE_W + (cols - 1) * GAP_X, bh = BOX_HEAD + BOX_PAD + rows * NODE_H + (rows - 1) * GAP_Y;
      if (x + bw > W - 8 && x > 8) { x = 8; y += rowH + BOX_GAP + LINE_ROOM; rowH = 0; }     // a second row: room for the lines between
      boxes.push({site: site, x: x, y: y, w: bw, h: bh, n: n});
      list.forEach(function (name, j) {
        var ci = j % cols, ri = Math.floor(j / cols);
        nodes[name] = [x + BOX_PAD + ci * (NODE_W + GAP_X) + NODE_W / 2, y + BOX_HEAD + ri * (NODE_H + GAP_Y) + NODE_H / 2];
      });
      rowH = Math.max(rowH, bh); x += bw + BOX_GAP;
    });
    return {boxes: boxes, nodes: nodes, w: W, h: y + rowH + 8 + LINE_ROOM};
  }
  K.flowMap = function (svg, pop, o) {
    var width = (svg.parentNode && svg.parentNode.clientWidth) || 1200;
    var L = mapLayout(o, width - 16), nodes = L.nodes, s = "", gid = Math.random().toString(36).slice(2, 8);
    s += "<defs>" + ["ok", "warning", "critical", "unknown"].map(function (c) {
      var col = {ok: "#3f9b62", warning: "#d97706", critical: "#c0262d", unknown: "#566079"}[c];
      return '<marker id="ok-ar-' + c + '-' + gid + '" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5" markerHeight="5" orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" fill="' + col + '"/></marker>';
    }).join("") + "</defs>";
    L.boxes.forEach(function (b) {
      var label = b.site === "?" ? (o.unknownLabel || "Not read") : b.site === "No site" ? (o.noSiteLabel || "Systems") : (o.siteLabel || "Site ") + b.site;
      s += '<rect class="ok-site" x="' + b.x + '" y="' + b.y + '" width="' + b.w + '" height="' + b.h + '" rx="10"/><text class="ok-site-l" x="' + (b.x + 10) + '" y="' + (b.y + 17) + '">' + K.esc(label) + " · " + b.n + '</text>';
    });
    o.nodes.map(function (c) { return [c.name, c.site || "No site", c]; }).concat(nodes["?"] ? [["?", "?", {}]] : []).forEach(function (pair) {
      var name = pair[0], site = pair[1], cfg = pair[2] || {}, p = nodes[name], cx = p[0], cy = p[1];
      var short = name.length > 18 ? name.slice(0, 17) + "…" : name;
      s += '<g class="ok-node' + (o.selected === name ? " sel" : "") + (cfg.cls ? " " + K.esc(cfg.cls) : "") + '" data-node="' + K.esc(name) + '" tabindex="0" role="button" aria-label="Filter by ' + K.esc(name) + '"><title>' + K.esc(name === "?" ? (o.unknownTitle || "not read") : name + " · click to filter") + '</title>' +
        '<rect x="' + (cx - NODE_W / 2) + '" y="' + (cy - NODE_H / 2) + '" width="' + NODE_W + '" height="' + NODE_H + '" rx="8"/><text x="' + cx + '" y="' + (cy - 2) + '" text-anchor="middle">' + K.esc(name === "?" ? "not read" : short) + '</text>' +
        '<text class="nsub" x="' + cx + '" y="' + (cy + 12) + '" text-anchor="middle">' + K.esc(name === "?" ? (o.unknownSub || "") : cfg.sub ? cfg.sub : (site === "No site" ? (o.nodeWord || "") : site)) + '</text></g>';
    });
    var lines = "", seenPair = {}, placed = [];
    var nodeBoxes = Object.keys(nodes).map(function (n) { return [nodes[n][0] - NODE_W / 2, nodes[n][1] - NODE_H / 2, nodes[n][0] + NODE_W / 2, nodes[n][1] + NODE_H / 2]; });
    L.boxes.forEach(function (b) { nodeBoxes.push([b.x, b.y, b.x + b.w, b.y + BOX_HEAD]); });     // the site labels are kept clear too
    var hits = function (b) { return placed.concat(nodeBoxes).some(function (p) { return b[0] < p[2] - 1 && p[0] < b[2] - 1 && b[1] < p[3] - 1 && p[1] < b[3] - 1; }); };
    o.edges.forEach(function (e) {
      var A = nodes[e.src] || nodes["?"], B = nodes[e.dst] || nodes["?"];
      if (!A || !B) { return; }
      var pk = [e.src, e.dst].sort().join("|"), k = (seenPair[pk] = (seenPair[pk] || 0) + 1);
      var same = A === B, dx = B[0] - A[0], dy = B[1] - A[1], len = Math.hypot(dx, dy) || 1, nx = -dy / len, ny = dx / len;
      var sign = e.src < e.dst ? 1 : -1, off = sign * (44 + 26 * (k - 1) + len * 0.12);
      var cx = (A[0] + B[0]) / 2 + nx * off, cy = (A[1] + B[1]) / 2 + ny * off;
      if (same) { cx = A[0]; cy = A[1] - NODE_H - 30; }
      var clip = function (P, Q) { var ux = Q[0] - P[0], uy = Q[1] - P[1], f = Math.min((NODE_W / 2 + 3) / Math.abs(ux || 1e-9), (NODE_H / 2 + 4) / Math.abs(uy || 1e-9)); return [P[0] + ux * f, P[1] + uy * f]; };
      var se = clip(A, [cx, cy]), ee = clip(B, [cx, cy]);
      var d = "M" + se[0].toFixed(1) + " " + se[1].toFixed(1) + " Q" + cx.toFixed(1) + " " + cy.toFixed(1) + " " + ee[0].toFixed(1) + " " + ee[1].toFixed(1);
      var mx = .25 * se[0] + .5 * cx + .25 * ee[0], my = .25 * se[1] + .5 * cy + .25 * ee[1];
      var txt = e.label || (e.n + (e.critical ? " · " + e.critical + " failed" : e.warning ? " · " + e.warning + " warn" : e.unknown === e.n ? " · not read" : " · ok") + (e.transferring ? " · " + e.transferring + "⇄" : ""));
      var tw = txt.length * 6.6 + 14;
      // the label: a pill at the curve's midpoint, moved off a node or another label (up and down by turns) until it is clear
      var box = function (yy) { return [mx - tw / 2, yy - 10, mx + tw / 2, yy + 10]; }, step = 0;
      while (hits(box(my)) && step < 12) { step += 1; my += (step % 2 ? 1 : -1) * step * 12; }
      my = Math.max(12, Math.min(L.h - 12, my));
      placed.push(box(my));
      lines += '<g class="ok-lgrp" data-edge="' + K.esc(e.id) + '" tabindex="0" role="button" aria-label="' + K.esc(e.src + " to " + e.dst + ": " + txt) + '"><title>' + K.esc(e.src + " → " + e.dst + " · " + txt + " · click to pin the list") + '</title>' +
        '<path class="ok-ln ' + K.esc(e.worst) + '" d="' + d + '" marker-end="url(#ok-ar-' + K.esc(e.worst) + '-' + gid + ')"/>' + (e.transferring ? '<path class="ok-flow" d="' + d + '"/>' : "") + '<path class="ok-ln-hit" d="' + d + '"/>' +
        '<g class="ok-lbl ' + K.esc(e.worst) + '"><rect x="' + (mx - tw / 2).toFixed(1) + '" y="' + (my - 10).toFixed(1) + '" width="' + tw.toFixed(1) + '" height="20" rx="10"/><text x="' + mx.toFixed(1) + '" y="' + (my + 4).toFixed(1) + '" text-anchor="middle">' + K.esc(txt) + '</text></g></g>';
    });
    svg.setAttribute("viewBox", "0 0 " + L.w + " " + L.h);
    svg.setAttribute("width", L.w);
    svg.setAttribute("height", L.h);
    svg.innerHTML = s + lines;
    var api = {pinned: false};
    api.highlight = function (edge) {
      svg.classList.toggle("dim", !!edge);
      Array.prototype.forEach.call(svg.querySelectorAll(".ok-lgrp"), function (g) { g.classList.toggle("hl", g.getAttribute("data-edge") === edge); });
    };
    api.hidePop = function () { if (pop) { pop.hidden = true; } api.pinned = false; };
    api.showPop = function (g) {
      if (!pop || !o.popHtml) { return; }
      var edge = g.getAttribute("data-edge"), e = o.edges.filter(function (x) { return x.id === edge; })[0];
      pop.innerHTML = o.popHtml(e, api.pinned);
      pop.hidden = false;
      var box = svg.parentNode.getBoundingClientRect(), lb = g.querySelector(".ok-lbl").getBoundingClientRect();
      var x = lb.left - box.left + lb.width / 2 - pop.offsetWidth / 2, y = lb.bottom - box.top + 6;
      x = Math.max(4, Math.min(x, box.width - pop.offsetWidth - 4));
      if (y + pop.offsetHeight > box.height + 140) { y = Math.max(4, lb.top - box.top - pop.offsetHeight - 6); }
      pop.style.left = x + "px"; pop.style.top = y + "px";
    };
    Array.prototype.forEach.call(svg.querySelectorAll(".ok-lgrp"), function (g) {
      g.addEventListener("mouseenter", function () { api.highlight(g.getAttribute("data-edge")); if (o.onHover) { o.onHover(g.getAttribute("data-edge")); } api.showPop(g); });
      g.addEventListener("mouseleave", function () { if (!api.pinned) { api.hidePop(); api.highlight(null); if (o.onHover) { o.onHover(null); } } });
      g.addEventListener("click", function () { api.pinned = true; api.showPop(g); api.highlight(g.getAttribute("data-edge")); if (o.onHover) { o.onHover(g.getAttribute("data-edge")); } });
    });
    Array.prototype.forEach.call(svg.querySelectorAll(".ok-node"), function (g) {
      var act = function () { var c = g.getAttribute("data-node"); if (c === "?" || !o.onPick) { return; } o.onPick(c); };
      g.addEventListener("click", act);
      g.addEventListener("keydown", function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); act(); } });
    });
    if (pop) { pop.addEventListener("click", function (e) { if (e.target.closest(".x")) { api.hidePop(); api.highlight(null); if (o.onHover) { o.onHover(null); } } }); }
    if (!svg.__okRedraw) { svg.__okRedraw = true; var last = width; window.addEventListener("resize", function () { var w = svg.parentNode && svg.parentNode.clientWidth; if (w && Math.abs(w - last) > 40 && svg.__okDraw) { last = w; svg.__okDraw(); } }); }
    svg.__okDraw = function () { K.flowMap(svg, pop, o); };
    return api;
  };
  K.crossHighlight = function (tableEl, map) {
    return {
      fromTable: function (edge, id) { map.highlight(edge); K.tableHighlight(tableEl, edge, id); },
      fromMap: function (edge) { K.tableHighlight(tableEl, edge); }
    };
  };

  // ---------- a collapsible card ----------
  // K.collapsible(card, {key, summary}) - the card's header (.ok-card-hd) gets a chevron button "Hide <what>" / "Show <what>"
  // (aria-expanded); collapsed = the header line only, with summary() (one line of text) next to the title; the state is
  // remembered per browser under key (localStorage, try/catch), open by default. Returns {set(open), refresh()} - call
  // refresh() after a render to update the summary text.
  K.collapsible = function (card, o) {
    var hd = card.querySelector(".ok-card-hd"), body = Array.prototype.filter.call(card.children, function (c) { return c !== hd; });
    var what = o.what || "details", open = K.lsGet(o.key) !== "0";
    var btn = document.createElement("button"), sum = document.createElement("span");
    btn.type = "button"; btn.className = "ok-btn ok-collapse"; btn.setAttribute("aria-controls", o.key);
    sum.className = "ok-collapse-sum";
    hd.insertBefore(sum, hd.children[1] || null);
    hd.appendChild(btn);
    var api = {};
    api.refresh = function () {
      body.forEach(function (el) { el.hidden = !open; });
      Array.prototype.forEach.call(hd.querySelectorAll(".ok-hint, .ok-legend"), function (el) { el.hidden = !open; });
      card.classList.toggle("ok-collapsed", !open);
      btn.setAttribute("aria-expanded", open ? "true" : "false");
      btn.textContent = (open ? "\u25B4 Hide " : "\u25BE Show ") + what;
      btn.title = open ? "Fold the " + what + " away (remembered in this browser)" : "Show the " + what;
      sum.textContent = open ? "" : (o.summary ? o.summary() : "");
      sum.hidden = open;
    };
    api.set = function (v) { open = !!v; K.lsSet(o.key, open ? "1" : "0"); api.refresh(); };
    btn.addEventListener("click", function () { api.set(!open); });
    api.refresh();
    return api;
  };

  window.OpsKit = K;
})();
