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
        OpsKit.collapsible(card, {key, what, summary, pinKey}) a card folds to its header line + a one-line summary; pinKey adds a Pin
                                                              toggle (the card sticks to the top while the page scrolls); both remembered per browser
        OpsKit.search(rows, q, fields)                        every word of q must match one of the row's fields
        OpsKit.select(el, options, value, allLabel)           a filter select (chip look) from [{value, label}]
        OpsKit.chip(st, text, title)                          a status chip (ok | warning | critical | unknown | info | src)
        OpsKit.fmt.bytes / dur / time(iso, zone) / ago(sec)   formatting that never gives 0 for "not read" ("?")
        1.159.0 GROUPS (reusable on any ops-kit page; VI & NetApp is the worked example):
        OpsKit.groupItems(items, {keyOf, nameOf, stateOf, rules, pageGroups, mode, order})
                                                              -> [{name, key, source: page|rule|none, items, worst, counts, also, rule, group}]
                                                              mode none | words | all (words + groups made on the page); order worst | settings.
                                                              1.177.0: mode cluster | name = automatic bands from autoOf(item, mode) (a name or
                                                              ""); no settings needed; what fits no band goes to "Other".
                                                              A page group wins over a word rule; the first word rule wins (also: the
                                                              others it matched); stateOf -> critical | warning | unknown | ok | maint
                                                              (maint = planned: grey, never raises a group); the rest: "Not grouped".
        OpsKit.groupHeader(g, h, {open, key, nouns, words, isNew, canFold})  the band header's nodes (caret, name, where it came from,
                                                              counts, NEW critical, worst chip, Fold/Open) - h(tag, cls, kids, attrs)
        OpsKit.groupRotator({every, idle})                    TV Mode: one group open at a time, next every N s; a group with
                                                              anything critical stays open on top, never rotated away; pause on mouse /
                                                              key, resume after idle s. .tick() each second, .state(groups) -> open set
        OpsKit.groupWords(name) / OpsKit.groupTry(name, rules, pageGroups, key)  the words of a name; which group a name goes to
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
  // One node per cluster, grouped by site. Route downward edges on the right
  // and return paths on the left so cascades and fan-in share their endpoints.
  var NODE_H = 44, GAP_Y = 16, BAND_HEAD = 24, BAND_GAP = 14, PAD_Y = 8, BADGE_H = 20, BADGE_STEP = 24;
  function mapColumn(names, cfgOf, x, w, y0) {
    var bySite = Object.create(null), order = [];
    names.forEach(function (n) { var sName = (cfgOf[n] && cfgOf[n].site) || "No site"; if (!bySite[sName]) { bySite[sName] = []; order.push(sName); } bySite[sName].push(n); });
    order.sort(function (a, b) { return (a === "?") - (b === "?") || (a === "No site") - (b === "No site") || a.localeCompare(b); });
    var y = y0, bands = [], nodes = Object.create(null);
    order.forEach(function (site) {
      var list = bySite[site].slice().sort(), top = y;
      y += BAND_HEAD;
      list.forEach(function (n) { nodes[n] = {x: x, y: y, w: w, h: NODE_H, cx: x + w / 2, cy: y + NODE_H / 2}; y += NODE_H + GAP_Y; });
      bands.push({site: site, x: x - 6, y: top, w: w + 12, h: y - top - GAP_Y + 8, n: list.length});
      y += BAND_GAP;
    });
    return {bands: bands, nodes: nodes, h: y - BAND_GAP};
  }
  K.flowMap = function (svg, pop, o) {
    var width = Math.max(360, ((svg.parentNode && svg.parentNode.clientWidth) || 1200) - 16);
    var cfgOf = Object.create(null);
    o.nodes.forEach(function (c) { cfgOf[c.name] = c; });
    o.edges.forEach(function (e) {
      [e.src, e.dst].forEach(function (name) {
        if (!cfgOf[name]) cfgOf[name] = {name: name, site: "?", sub: o.unknownSub || "", cls: "unknown"};
      });
    });
    var nodeW = Math.min(250, Math.floor(width * 0.46)), lane = (width - nodeW) / 2;
    var column = mapColumn(Object.keys(cfgOf), cfgOf, lane, nodeW, PAD_Y);
    var H = column.h + PAD_Y, s = "", gid = Math.random().toString(36).slice(2, 8);
    s += "<defs>" + ["ok", "warning", "critical", "unknown"].map(function (c) {
      var col = {ok: "var(--ok-ok)", warning: "var(--ok-warn-bar)", critical: "var(--ok-crit)", unknown: "var(--ok-unk)"}[c];
      return '<marker id="ok-ar-' + c + '-' + gid + '" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="4" markerHeight="4" orient="auto"><path d="M0 0L10 5L0 10z" fill="' + col + '"/></marker>';
    }).join("") + "</defs>";
    // 1.159.2: a picked node puts the map in focus - the nodes and lines it has no transfer with fade, the rest stays bright
    // (a picked site: its clusters are the focus - a site's name is never taken for a cluster's)
    var focus = o.selected && o.selected !== "all" ? o.selected : null, near = {};
    var inFocus = function (n) { return cfgOf[focus] ? n === focus : !!(cfgOf[n] && cfgOf[n].site === focus); };
    if (focus) {
      Object.keys(cfgOf).forEach(function (n) { if (inFocus(n)) { near[n] = true; } });
      o.edges.forEach(function (e) { if (inFocus(e.src) || inFocus(e.dst)) { near[e.src] = near[e.dst] = true; } });
    }
    column.bands.forEach(function (b) {
      var label = b.site === "?" ? (o.unknownLabel || "Not read") : b.site === "No site" ? (o.noSiteLabel || "Systems") : (o.siteLabel || "Site ") + b.site;
      s += '<rect class="ok-site" x="' + b.x + '" y="' + b.y + '" width="' + b.w + '" height="' + b.h + '" rx="8"/><text class="ok-site-l" x="' + (b.x + 8) + '" y="' + (b.y + 15) + '">' + K.esc(label + " · " + b.n + " " + (b.n === 1 ? "cluster" : "clusters")) + '</text>';
    });
    Object.keys(column.nodes).forEach(function (name) {
      var p = column.nodes[name], cfg = cfgOf[name] || {}, maxC = Math.max(12, Math.floor((p.w - 14) / 6.8)), short = name.length > maxC ? name.slice(0, maxC - 1) + "…" : name;
      s += '<g class="ok-node' + (o.selected === name ? " sel" : "") + (focus && !near[name] ? " fade" : "") + (cfg.cls ? " " + K.esc(cfg.cls) : "") + '" data-node="' + K.esc(name) + '" tabindex="0" role="button" aria-label="Filter by ' + K.esc(name) + '"><title>' + K.esc(name === "?" ? (o.unknownTitle || "not read") : name + (o.selected === name ? " · click again to show all" : " · click to focus on its transfers")) + '</title>' +
        '<rect x="' + p.x + '" y="' + p.y + '" width="' + p.w + '" height="' + p.h + '" rx="8"/><text x="' + p.cx + '" y="' + (p.cy - 3) + '" text-anchor="middle">' + K.esc(name === "?" ? "not read" : short) + '</text>' +
        '<text class="nsub" x="' + p.cx + '" y="' + (p.cy + 12) + '" text-anchor="middle">' + K.esc(name === "?" ? (o.unknownSub || "") : cfg.sub ? cfg.sub : (cfg.site || o.nodeWord || "")) + '</text></g>';
    });
    var lines = "", placed = [], hidden = [], maxN = 1, legRows = [];
    o.edges.forEach(function (e) { maxN = Math.max(maxN, e.n || 1); });
    var nodes = column.nodes;
    var edges = o.edges.slice().sort(function (a, b) { return nodes[a.src].cy - nodes[b.src].cy || nodes[a.dst].cy - nodes[b.dst].cy; });
    var fits = function (box) { return box[1] >= 0 && box[3] <= H && !placed.some(function (p) { return box[0] < p[2] + 4 && p[0] < box[2] + 4 && box[1] < p[3] + 4 && p[1] < box[3] + 4; }); };
    edges.forEach(function (e) {
      var A = nodes[e.src], B = nodes[e.dst], side = A.cy <= B.cy ? 1 : -1;
      var x = A.cx + side * (nodeW / 2 + 3), y1 = A.cy - 9, y2 = B.cy + 9;
      var span = Math.abs(y2 - y1);
      var bend = x + side * (lane - 12) * (0.25 + 0.75 * Math.sqrt(span / H));
      var mx = x + side * (lane - 6) / 2;
      var d = "M" + x + " " + y1 + " C" + bend + " " + y1 + " " + bend + " " + y2 + " " + x + " " + y2;
      var sw = (2 + 6 * ((e.n || 1) / maxN)).toFixed(1);
      var txt = e.label || (e.n + (e.critical ? " · " + e.critical + " failed" : e.warning ? " · " + e.warning + " warn" : e.unknown === e.n ? " · not read" : " · ok") + (e.transferring ? " · " + e.transferring + "⇄" : ""));
      var fade = focus && !inFocus(e.src) && !inFocus(e.dst);
      if (o.legend) {
        // 1.159.4: the count pills in a legend under the map (o.legend), not on the lines - lines and rows match on hover
        legRows.push('<button type="button" class="ok-leg-row ' + K.esc(e.worst) + (fade ? " fade" : "") + '" data-edge="' + K.esc(e.id) + '" title="' + K.esc(e.src + " → " + e.dst + " · " + txt + " · hover to find its line · click to pin its list") + '">' +
          '<i class="ok-leg-sw ' + K.esc(e.worst) + '"></i><span class="ok-leg-nm">' + K.esc(e.src + " → " + e.dst) + '</span>' + K.chip(e.worst, txt) + '</button>');
        lines += '<g class="ok-lgrp' + (fade ? " fade" : "") + '" data-edge="' + K.esc(e.id) + '" tabindex="0" role="button" aria-label="' + K.esc(e.src + " to " + e.dst + ": " + txt) + '"><title>' + K.esc(e.src + " → " + e.dst + " · " + txt + " · click to pin its list") + '</title>' +
          '<path class="ok-ln ' + K.esc(e.worst) + '" d="' + d + '" marker-end="url(#ok-ar-' + K.esc(e.worst) + '-' + gid + ')" data-sw="' + sw + '"/>' + (e.transferring ? '<path class="ok-flow" d="' + d + '"/>' : "") + '<path class="ok-ln-hit" d="' + d + '"/></g>';
        return;
      }
      var tw = Math.min(lane - 8, txt.length * 6.6 + 14), by = (y1 + y2) / 2, step = 0, box = [mx - tw / 2, by - BADGE_H / 2, mx + tw / 2, by + BADGE_H / 2], ok = fits(box);
      while (!ok && step < 40) { step += 1; var yy = by + (step % 2 ? 1 : -1) * Math.ceil(step / 2) * BADGE_STEP; box = [mx - tw / 2, yy - BADGE_H / 2, mx + tw / 2, yy + BADGE_H / 2]; ok = fits(box); }
      if (ok) { placed.push(box); } else { hidden.push(e.src + " → " + e.dst + ": " + txt); }
      lines += '<g class="ok-lgrp' + (ok ? "" : " nolabel") + (focus && !inFocus(e.src) && !inFocus(e.dst) ? " fade" : "") + '" data-edge="' + K.esc(e.id) + '" tabindex="0" role="button" aria-label="' + K.esc(e.src + " to " + e.dst + ": " + txt) + '"><title>' + K.esc(e.src + " → " + e.dst + " · " + txt + " · click to pin the list") + '</title>' +
        '<path class="ok-ln ' + K.esc(e.worst) + '" d="' + d + '" marker-end="url(#ok-ar-' + K.esc(e.worst) + '-' + gid + ')" data-sw="' + sw + '"/>' + (e.transferring ? '<path class="ok-flow" d="' + d + '"/>' : "") + '<path class="ok-ln-hit" d="' + d + '"/>' +
        '<g class="ok-lbl ' + K.esc(e.worst) + '"><rect x="' + box[0].toFixed(1) + '" y="' + box[1].toFixed(1) + '" width="' + tw.toFixed(1) + '" height="' + BADGE_H + '" rx="10"/><text x="' + ((box[0] + box[2]) / 2).toFixed(1) + '" y="' + (box[1] + 14).toFixed(1) + '" text-anchor="middle">' + K.esc(txt) + '</text></g></g>';
    });
    svg.setAttribute("viewBox", "0 0 " + width + " " + H);
    svg.setAttribute("width", width);
    svg.setAttribute("height", H);
    svg.innerHTML = s + lines;
    svg.classList.toggle("focus", !!focus);
    if (o.legend) { o.legend.innerHTML = legRows.join(""); o.legend.hidden = !legRows.length; }
    Array.prototype.forEach.call(svg.querySelectorAll(".ok-ln[data-sw]"), function (p) { p.style.strokeWidth = p.getAttribute("data-sw") + "px"; });
    var api = {pinned: false, hiddenLabels: hidden};
    api.highlight = function (edge) {
      svg.classList.toggle("dim", !!edge);
      Array.prototype.forEach.call(svg.querySelectorAll(".ok-lgrp"), function (g) { g.classList.toggle("hl", g.getAttribute("data-edge") === edge); });
      if (o.legend) {
        o.legend.classList.toggle("dim", !!edge);
        Array.prototype.forEach.call(o.legend.querySelectorAll(".ok-leg-row"), function (r) { r.classList.toggle("hl", r.getAttribute("data-edge") === edge); });
      }
    };
    api.hidePop = function () { if (pop) { pop.hidden = true; } api.pinned = false; };
    api.showPop = function (g) {
      if (!pop || !o.popHtml) { return; }
      var edge = g.getAttribute("data-edge"), e = o.edges.filter(function (x) { return x.id === edge; })[0];
      pop.innerHTML = o.popHtml(e, api.pinned);
      pop.hidden = false;
      // under the line's badge, a legend row, or the middle of the line (a legend map has no badge)
      var anc = g.querySelector(".ok-lbl rect") || (g.classList.contains("ok-leg-row") ? g : null), mid = !anc;
      var box = svg.parentNode.getBoundingClientRect(), lb = (anc || g.querySelector(".ok-ln-hit") || g).getBoundingClientRect();
      var x = lb.left - box.left + lb.width / 2 - pop.offsetWidth / 2, y = (mid ? lb.top + lb.height / 2 : lb.bottom) - box.top + 6;
      x = Math.max(4, Math.min(x, box.width - pop.offsetWidth - 4));
      if (y + pop.offsetHeight > box.height + 140 || (anc && anc.classList && anc.classList.contains("ok-leg-row"))) { y = Math.max(4, (mid ? lb.top + lb.height / 2 : lb.top) - box.top - pop.offsetHeight - 6); }
      pop.style.left = x + "px"; pop.style.top = y + "px";
    };
    var groups = Array.prototype.slice.call(svg.querySelectorAll(".ok-lgrp")).concat(o.legend ? Array.prototype.slice.call(o.legend.querySelectorAll(".ok-leg-row")) : []);
    groups.forEach(function (g) {
      // a pinned list stays until another click or its x; a legend row only lights its line on hover (its list could cover
      // the row and close on the way to it) - a click opens and pins it
      g.addEventListener("mouseenter", function () {
        if (api.pinned) { return; }
        api.highlight(g.getAttribute("data-edge")); if (o.onHover) { o.onHover(g.getAttribute("data-edge")); }
        if (!g.classList.contains("ok-leg-row")) { api.showPop(g); }
      });
      g.addEventListener("mouseleave", function () { if (!api.pinned) { api.hidePop(); api.highlight(null); if (o.onHover) { o.onHover(null); } } });
      g.addEventListener("click", function () { api.pinned = true; api.showPop(g); api.highlight(g.getAttribute("data-edge")); if (o.onHover) { o.onHover(g.getAttribute("data-edge")); } });
    });
    Array.prototype.forEach.call(svg.querySelectorAll(".ok-node"), function (g) {
      var act = function () { var c = g.getAttribute("data-node"); if (c === "?" || !o.onPick) { return; } o.onPick(c); };
      g.addEventListener("click", act);
      g.addEventListener("keydown", function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); act(); } });
    });
    if (pop) { pop.addEventListener("click", function (e) { if (e.target.closest(".x")) { api.hidePop(); api.highlight(null); if (o.onHover) { o.onHover(null); } } }); }
    if (!svg.__okRedraw) { svg.__okRedraw = true; var last = width; window.addEventListener("resize", function () { var w = svg.parentNode && svg.parentNode.clientWidth; if (w && Math.abs(w - 16 - last) > 40 && svg.__okDraw) { last = w - 16; svg.__okDraw(); } }); }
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
    var what = o.what || "details", open = K.lsGet(o.key) !== "0", pinned = !!o.pinKey && K.lsGet(o.pinKey) === "1";
    var btn = document.createElement("button"), sum = document.createElement("span"), pin = o.pinKey ? document.createElement("button") : null;
    btn.type = "button"; btn.className = "ok-btn ok-collapse"; btn.setAttribute("aria-controls", o.key);
    sum.className = "ok-collapse-sum";
    hd.insertBefore(sum, hd.children[1] || null);
    hd.appendChild(btn);
    if (pin) {
      pin.type = "button"; pin.className = "ok-btn ok-pin"; pin.setAttribute("aria-pressed", pinned ? "true" : "false");
      pin.title = "Pin: the " + what + " stays at the top while the page scrolls (remembered in this browser)";
      hd.appendChild(pin);
      var applyPin = function () { card.classList.toggle("ok-pinned", pinned); pin.setAttribute("aria-pressed", pinned ? "true" : "false"); pin.textContent = (pinned ? "\uD83D\uDCCC Pinned" : "\uD83D\uDCCC Pin"); };
      pin.addEventListener("click", function () { pinned = !pinned; K.lsSet(o.pinKey, pinned ? "1" : "0"); applyPin(); });
      applyPin();
    }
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

  // ---------- 1.159.0: groups (bands) ----------
  var GRANK = {critical: 0, warning: 1, unknown: 2, ok: 3, maint: 4};
  K.groupWords = function (name) {
    var out = [];
    String(name || "").toLowerCase().split(/[-_.\s]+/).forEach(function (w) {
      if (!w) { return; }
      out.push(w);
      var stem = w.replace(/[0-9]+$/, "");
      if (stem && stem !== w) { out.push(stem); }
    });
    return out;
  };
  function ruleHits(name, rules) {
    var ws = K.groupWords(name), hits = [];
    (rules || []).forEach(function (r) {
      if ((r.words || []).some(function (w) { return ws.indexOf(w) >= 0; })) { hits.push(r); }
    });
    return hits;
  }
  K.groupTry = function (name, rules, pageGroups, key) {
    var pg = (pageGroups || []).filter(function (g) { return key && (g.members || []).indexOf(key) >= 0; })[0];
    if (pg) { return {group: pg.name, source: "page", also: []}; }
    var hits = ruleHits(name, rules);
    if (!hits.length) { return {group: "", source: "none", also: [], words: K.groupWords(name)}; }
    return {group: hits[0].name, source: "rule", rule: hits[0], also: hits.slice(1).map(function (r) { return r.name; }), words: K.groupWords(name)};
  };
  K.groupItems = function (items, o) {
    var mode = o.mode || "all", rules = o.rules || [], pgs = mode === "all" ? (o.pageGroups || []) : [];
    if (mode === "none") { return null; }
    var auto = (mode === "cluster" || mode === "name") && typeof o.autoOf === "function";
    if (auto) { rules = []; pgs = []; }
    var byName = {}, order = [];
    function bucket(name, source, extra) {
      var k = source + ":" + name;
      if (!byName[k]) {
        byName[k] = {name: name, key: k, source: source, items: [], counts: {critical: 0, warning: 0, unknown: 0, ok: 0, maint: 0}, also: {},
                     rule: extra && extra.rule, group: extra && extra.group, by: auto ? mode : "", worst: "ok", idx: order.length};
        order.push(byName[k]);
      }
      return byName[k];
    }
    pgs.forEach(function (g) { bucket(g.name, "page", {group: g}); });
    rules.forEach(function (r) { bucket(r.name, "rule", {rule: r}); });
    items.forEach(function (it) {
      var key = o.keyOf(it), name = o.nameOf(it), st = o.stateOf(it) || "unknown";
      if (!(st in GRANK)) { st = "unknown"; }
      var pg = pgs.filter(function (g) { return (g.members || []).indexOf(key) >= 0; })[0];
      var b, hits = [], an = auto ? String(o.autoOf(it, mode) || "") : "";
      if (auto) { b = an ? bucket(an, "auto") : bucket("Other", "none"); }
      else if (pg) { b = bucket(pg.name, "page", {group: pg}); }
      else {
        hits = ruleHits(name, rules);
        b = hits.length ? bucket(hits[0].name, "rule", {rule: hits[0]}) : bucket("Not grouped", "none");
      }
      b.items.push(it);
      b.counts[st] += 1;
      if (hits.length > 1) { b.also[key] = hits.slice(1).map(function (r) { return r.name; }); }
    });
    var out = order.filter(function (b) { return b.items.length; });
    out.forEach(function (b) {
      var w = "maint";
      ["critical", "warning", "unknown", "ok"].some(function (s) { if (b.counts[s]) { w = s; return true; } return false; });
      if (w === "maint" && !b.counts.maint) { w = "ok"; }
      b.worst = w;
    });
    if (auto) {                                    // name: a band of one is no group - it joins Other
      var other = null;
      out = out.filter(function (b) {
        if (mode !== "name" || b.source !== "auto" || b.items.length > 1) { return true; }
        other = other || byName["none:Other"] || bucket("Other", "none");
        b.items.forEach(function (it) { other.items.push(it); });
        Object.keys(b.counts).forEach(function (s) { other.counts[s] += b.counts[s]; });
        return false;
      });
      if (other && out.indexOf(other) < 0) { out.push(other); }
      out.sort(function (a, b) { return a.source === "auto" && b.source === "auto" ? String(a.name).localeCompare(String(b.name)) : 0; });
      out.forEach(function (b, i) { b.idx = i; });
    }
    out.forEach(function (b) {
      var w = "maint";
      ["critical", "warning", "unknown", "ok"].some(function (s) { if (b.counts[s]) { w = s; return true; } return false; });
      if (w === "maint" && !b.counts.maint) { w = "ok"; }
      b.worst = w;
    });
    out.sort(function (a, b) {
      if (a.source === "none" || b.source === "none") { return (a.source === "none") - (b.source === "none"); }    // Not grouped last
      if ((o.order || "worst") === "worst" && GRANK[a.worst] !== GRANK[b.worst]) { return GRANK[a.worst] - GRANK[b.worst]; }
      return a.idx - b.idx;
    });
    return out;
  };
  var WORST_TXT = {critical: "◆ ", warning: "! ", unknown: "? ", ok: "✓ ", maint: "○ "};
  K.groupHeader = function (g, h, o) {
    o = o || {};
    var words = o.words || {critical: "critical", warning: "warn", unknown: "not read", ok: "ok", maint: "planned"};
    var nouns = o.nouns || ["item", "items"], n = g.items.length;
    var parts = [n + " " + nouns[n === 1 ? 0 : 1]];
    ["critical", "warning", "unknown", "ok", "maint"].forEach(function (s) { if (g.counts[s]) { parts.push(g.counts[s] + " " + words[s]); } });
    var AUTO_SRC = {cluster: ["by cluster", "no cluster"], name: ["by name", "name fits no group"]};
    var src = g.by && AUTO_SRC[g.by] ? AUTO_SRC[g.by][g.source === "auto" ? 0 : 1] :
      g.source === "page" ? (o.sharedText || "your group · shared") :
      g.source === "rule" ? "settings · words " + (g.rule.words || []).slice(0, 4).join(", ") + ((g.rule.words || []).length > 4 ? "…" : "") : "no rule matched";
    var srcTitle = g.by === "cluster" ? (g.source === "auto" ? "The vSphere cluster (a datastore: the cluster of the hosts that mount it)" : "Not in one cluster") :
      g.by === "name" ? (g.source === "auto" ? "Names that are the same without the number at the end" : "No other name shares this one without its number") :
      g.source === "page" ? "Made on this page by " + ((g.group && g.group.by) || "an admin") + " - shared: everyone (and the wall TV) sees it" :
      g.source === "rule" ? "From the settings (portal_ops_groups): names holding " + (g.rule.words || []).join(", ") : "No settings word and no page group matched these names";
    var worstN = g.worst === "maint" ? g.counts.maint : g.counts[g.worst];
    var worstTxt = (WORST_TXT[g.worst] || "") + worstN + " " + (g.worst === "ok" ? "OK" : (words[g.worst] || g.worst).toUpperCase());
    var caret = h("button", "ok-band-caret", o.open ? "▾" : "▸", {type: "button", "data-act": "grp-toggle", "data-grp": g.key,
      "aria-expanded": o.open ? "true" : "false", title: (o.open ? "Fold " : "Open ") + g.name + (o.canFold === false ? " (TV rotation decides)" : "")});
    var kids = [caret, h("strong", "ok-band-name", g.name, {title: g.name}),
      h("span", "ok-band-src s-" + g.source, src, {title: srcTitle}),
      h("span", "ok-band-cnt", parts.join(" · "))];
    if (o.isNew) { kids.push(h("span", "ok-band-new", "NEW critical · " + o.isNew, {title: "Turned critical while folded"})); }
    if (o.extra) { kids.push(o.extra); }
    kids.push(h("span", "ok-band-sp", ""));
    kids.push(h("span", "ok-pill " + (g.worst === "maint" ? "unknown" : g.worst), worstTxt, {title: "The worst state in this group (critical > warning > not read > ok; planned stays grey)"}));
    kids.push(h("button", "ok-btn sm", o.open ? "Fold" : "Open", {type: "button", "data-act": "grp-toggle", "data-grp": g.key,
      title: (o.open ? "Fold " : "Open ") + g.name + " (remembered in this browser)"}));
    return kids;
  };
  K.groupRotator = function (o) {
    var R = {every: Math.max(5, Math.min(600, parseInt(o.every, 10) || 30)), idle: o.idle || 20, left: 0, i: 0, paused: false, user: false,
             idleLeft: 0, current: "", list: [], pinned: []};
    R.left = R.every;
    R.state = function (groups) {
      var crit = {}, seen = {};
      groups.forEach(function (g) { if (g.worst === "critical") { crit[g.key] = true; } });
      R.pinned = Object.keys(crit);
      R.list = [];
      groups.forEach(function (g) { if (!crit[g.key] && !seen[g.key]) { seen[g.key] = true; R.list.push(g.key); } });
      if (R.list.indexOf(R.current) < 0) { R.current = R.list[R.i % Math.max(1, R.list.length)] || ""; }
      var open = {};
      R.pinned.forEach(function (k) { open[k] = true; });
      if (R.current) { open[R.current] = true; }
      return open;
    };
    R.next = function () {
      if (!R.list.length) { return ""; }
      var at = R.list.indexOf(R.current);
      return R.list[(at + 1) % R.list.length];
    };
    R.tick = function () {                       // -> true when the open group changed
      if (R.user) {
        R.idleLeft -= 1;
        if (R.idleLeft <= 0) { R.user = false; }
        return false;
      }
      if (R.paused || R.list.length < 2) { return false; }
      R.left -= 1;
      if (R.left > 0) { return false; }
      R.left = R.every;
      R.current = R.next();
      R.i = R.list.indexOf(R.current);
      return true;
    };
    R.touch = function () { R.user = true; R.idleLeft = R.idle; };
    return R;
  };

  // ---------- 1.207.0: shared SVG time-series chart helpers (strict CSP, zero libraries) ----------
  var SVG_NS = "http://www.w3.org/2000/svg";
  K.chart = {
    svg: function (tag, attrs, kids, text) {
      var n = document.createElementNS(SVG_NS, tag);
      Object.keys(attrs || {}).forEach(function (k) {
        if (attrs[k] !== null && attrs[k] !== undefined && attrs[k] !== false) {
          n.setAttribute(k, String(attrs[k]));
        }
      });
      (kids || []).forEach(function (c) { if (c) n.appendChild(c); });
      if (text !== undefined && text !== null) n.textContent = String(text);
      return n;
    },
    lineRuns: function (pts, draw) {
      // Split on null/undefined so missing data is always drawn as a gap, never bridged.
      var run = [];
      for (var i = 0; i < (pts || []).length; i++) {
        var p = pts[i];
        if (p && p[1] !== null && p[1] !== undefined && !isNaN(p[1])) {
          run.push(p);
        } else if (run.length) {
          draw(run);
          run = [];
        }
      }
      if (run.length) draw(run);
    },
    polyPts: function (pts, xOf, yOf, idx) {
      var k = idx === undefined ? 1 : idx;
      return pts.map(function (p) { return xOf(p[0]).toFixed(1) + "," + yOf(p[k]).toFixed(1); }).join(" L");
    },
    nearest: function (pts, t) {
      if (!pts || !pts.length) return null;
      var lo = 0, hi = pts.length - 1;
      while (lo < hi) {
        var mid = (lo + hi) >> 1;
        if (pts[mid][0] < t) lo = mid + 1;
        else hi = mid;
      }
      if (lo > 0 && Math.abs(pts[lo - 1][0] - t) < Math.abs(pts[lo][0] - t)) lo--;
      return pts[lo];
    },
    niceMax: function (hi, minVal) {
      var v = Math.max(Number(hi) || 0, Number(minVal) || 0);
      if (v <= 0) return 100;
      var step = v <= 20 ? 5 : v <= 200 ? 50 : v <= 1000 ? 100 : 500;
      return Math.ceil(v / step) * step;
    },
    fmt: function (zone) {
      var tz = zone || "UTC";
      function mk(opts) {
        try { return new Intl.DateTimeFormat("en-GB", Object.assign({timeZone: tz}, opts)); }
        catch (e) { return new Intl.DateTimeFormat("en-GB", Object.assign({timeZone: "UTC"}, opts)); }
      }
      var fT = mk({weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hour12: false});
      var fD = mk({weekday: "short", day: "numeric", month: "short"});
      var fDs = mk({day: "numeric", month: "short"});
      var fKey = mk({year: "numeric", month: "2-digit", day: "2-digit"});
      var fHM = mk({hour: "2-digit", minute: "2-digit", hour12: false});
      function clean(s) { return s.replace(",", "").replace("Sept", "Sep"); }
      function toMs(k) { return typeof k === "string" ? Date.parse(k.length === 10 ? k + "T12:00:00Z" : k) : k; }
      function keyOf(ms) {
        if (!ms) return "";
        var d = new Date(ms);
        if (isNaN(d.getTime())) return "";
        if (fKey.formatToParts) {
          var parts = fKey.formatToParts(d), y = "", m = "", day = "";
          for (var i = 0; i < parts.length; i++) {
            if (parts[i].type === "year") y = parts[i].value;
            else if (parts[i].type === "month") m = parts[i].value;
            else if (parts[i].type === "day") day = parts[i].value;
          }
          if (y && m && day) return y + "-" + m + "-" + day;
        }
        return d.toISOString().slice(0, 10);
      }
      return {
        time: function (ms) { return ms ? clean(fT.format(new Date(ms))) : ""; },
        day: function (k) { return k ? clean(fD.format(new Date(toMs(k)))) : ""; },
        dayShort: function (k) { return k ? clean(fDs.format(new Date(toMs(k)))) : ""; },
        dayKey: keyOf,
        hm: function (ms) { return ms ? fHM.format(new Date(ms)) : ""; },
        num: function (v, unit) {
          if (v === null || v === undefined || isNaN(v)) return "\u2014";
          if (unit === "%") return (v >= 10 ? Math.round(v) : Math.round(v * 10) / 10) + " %";
          if (unit === "GB") return (Math.round(v * 10) / 10) + " GB";
          if (unit === "MB") return v >= 1024 ? (Math.round(v / 102.4) / 10) + " GB" : Math.round(v) + " MB";
          if (unit === "MHz") return v >= 1000 ? (Math.round(v / 100) / 10) + " GHz" : Math.round(v) + " MHz";
          return String(Math.round(v * 10) / 10) + (unit ? " " + unit : "");
        }
      };
    }
  };

  window.OpsKit = K;
})();
