/* Operations > SnapMirror: live ONTAP reads and saved report database runs, rendered with ops-kit.js. */
(function () {
  "use strict";
  var root = document.getElementById("snapmirror"), K = window.OpsKit;
  if (!root || !K) { return; }
  var SRC = root.getAttribute("data-src") || "", BASE = root.getAttribute("data-base") || "/portal/", OPS = root.getAttribute("data-ops");
  var REFRESH = parseInt(root.getAttribute("data-refresh") || "45", 10) || 45, TEST = root.getAttribute("data-test") === "1";
  var QS = new URLSearchParams(window.location.search || "");
  var S = {q: (QS.get("q") || "").trim(), f: "all", sys: QS.get("system") || "all", kind: "all", state: "all", seen: "all",
           t: {sort: "health", dir: 1, cols: {}}, doc: null, left: REFRESH};
  var KIND_OPTS = ["Mirror", "Vault", "Mirror-vault", "Synchronous", "SVM-DR", "Consistency group", "Load-sharing"];
  var esc = K.esc, fmt = K.fmt, map = null, cross = null;
  try { S.t.cols = JSON.parse(K.lsGet("sm.cols") || "{}") || {}; } catch (e) { S.t.cols = {}; }

  function wordOf(r) { return r.word || (r.st === "ok" ? "Healthy" : r.st === "unknown" ? "Not read" : r.st); }
  function volLink(svm, vol) { return OPS + "?q=" + encodeURIComponent([vol, svm].filter(Boolean).join(" ")) + "#netapp"; }
  function lagClass(r) { var L = S.doc.limits; return r.lag == null ? "unknown" : r.lag >= L.crit_h * 3600 ? "critical" : r.lag >= L.warn_h * 3600 ? "warning" : "ok"; }
  function lims() { return S.doc.limits; }

  // ---------- the columns (ops-kit COLUMN config) ----------
  var COLS = [
    {key: "health", label: "Health", kind: "html", width: "8%", prio: 1, sort: function (r) { return K.RANK[r.st] * 1e9 + (r.transferring ? 0 : 1e8) - (r.lag || 0); },
     cell: function (r) {
       return '<span class="ok-hb ' + esc(r.st) + '" title="' + esc(wordOf(r) + (r.stale ? " · stale read" : "")) + '"><span class="ok-dot ' + esc(r.st) + '"></span><span class="w">' + esc(wordOf(r)) + '</span></span>' +
         (r.stale ? '<span class="ok-sub ok-stale' + (r.retained ? " retained" : "") + '" title="' + esc((r.retained ? "the live read failed: last snapshot, read " : "stale read: ") + fmt.time(r.read_at, S.doc.zone) + (r.age_s != null ? " (" + fmt.ago(r.age_s) + ")" : "")) + '">stale · ' + esc(fmt.time(r.read_at, S.doc.zone)) + (r.age_s != null ? " (" + esc(fmt.ago(r.age_s)) + ")" : "") + '</span>' : "") + (r.both ? '<span class="ok-sub" title="' + esc(r.both) + '">' + esc(r.both) + '</span>' : "") +
         (r.seen === "source" ? K.chip("src", "source only", "listed by the source cluster only - its destination cluster is not read") : "");
     }},
    {key: "type", label: "Type", kind: "name", width: "7%", prio: 2, sort: function (r) { return r.kind + " " + r.type; },
     cell: function (r) { return {main: r.kind, sub: r.type || r.ptype || "", title: r.kind + (r.type ? " · " + r.type : "") + (r.ptype ? " · policy type " + r.ptype : "")}; }},
    {key: "src", label: "Source", kind: "name", width: "14%", prio: 1, lim: "volume · cluster", sort: function (r) { return r.src_vol + " " + r.src_cluster; }, cell: function (r) { return nameOf(r, "src"); }},
    {key: "dst", label: "Target", kind: "name", width: "14%", prio: 1, lim: "volume · cluster", sort: function (r) { return r.dst_vol + " " + r.dst_cluster; }, cell: function (r) { return nameOf(r, "dst"); }},
    {key: "state", label: "Mirror state", kind: "chip", width: "9%", prio: 1, sort: function (r) { return r.state; },
     cell: function (r) { return {st: String(r.state || "").toLowerCase().replace(/-/g, "_"), text: r.state || "?", title: r.state || "state not read"}; }},
    {key: "status", label: "Status", kind: "html", width: "8%", prio: 1, sort: function (r) { return (r.transferring ? "0" : "1") + r.status; },
     cell: function (r) {
       var s = String(r.status || "").toLowerCase() || (r.seen === "source" ? "?" : "idle");
       if (!r.transferring) { return '<span class="ok-xs ' + esc(s.replace(/[^a-z_]/g, "")) + '" title="' + esc(s) + '">' + esc(s) + '</span>'; }
       return '<span class="ok-xs transferring" title="A transfer is running">transferring</span><div class="ok-pbar" title="running - size so far ' + esc(r.prog != null ? fmt.bytes(r.prog) : "not read") + '"><i></i></div>' +
         '<span class="ok-sub ok-num">' + (r.prog != null ? esc(fmt.bytes(r.prog)) + " so far" : "size not read") + '</span>';
     }},
    {key: "last", label: "Last transfer", kind: "name", width: "10%", prio: 1, lim: "time · size", sort: function (r) { return r.transferring && !r.last ? Infinity : (r.last ? Date.parse(r.last) : null); },
     cell: function (r) {
       if (r.transferring && !r.last) {
         var age = r.lag == null ? "last done: not read" : "last done ~" + fmt.ago(r.lag);
         var title = "Last completion estimated from lag (age of the newest transferred snapshot)";
         return {main: "running now", sub: age, title: title, subTitle: title};
       }
       return {main: fmt.time(r.last, S.doc.zone), sub: (r.last_size != null ? fmt.bytes(r.last_size) : "size ?") + (r.last_type ? " · " + r.last_type : ""), title: r.last || "never"}; }},
    {key: "time", label: "Transfer time", kind: "name", width: "7%", prio: 2, sort: function (r) { return r.last_dur; },
     cell: function (r) { return {main: fmt.dur(r.last_dur), sub: "total " + fmt.dur(r.total_secs), title: "last transfer took " + fmt.dur(r.last_dur), subTitle: "total transfer time " + fmt.dur(r.total_secs) + (r.total_bytes != null ? " · " + fmt.bytes(r.total_bytes) : "")}; }},
    {key: "lag", label: "Lag", kind: "html", width: "9%", prio: 1, sort: function (r) { return r.lag; },
     cell: function (r) {
       var L = lims();
       if (r.lag == null) { return '<span class="ok-lagv unknown" title="Lag not read">?</span><div class="ok-lag" title="warn ' + L.warn_h + 'h, crit ' + L.crit_h + 'h"><span class="tk w"></span><span class="tk c"></span></div><span class="ok-sub">not read</span>'; }
       var c = lagClass(r), w = Math.min(100, r.lag / (L.crit_h * 1.5 * 3600) * 100), sub = r.per ? "schedule every " + fmt.dur(r.per) : (r.sched ? "schedule " + r.sched : "");
       return '<span class="ok-lagv ' + c + '">' + esc(fmt.dur(r.lag)) + '</span><div class="ok-lag" title="lag ' + esc(fmt.dur(r.lag)) + ' · warn ' + L.warn_h + 'h · crit ' + L.crit_h + 'h"><i class="' + c + '" data-w="' + w.toFixed(1) + '"></i><span class="tk w"></span><span class="tk c"></span></div>' +
         (sub ? '<span class="ok-sub" title="' + esc(sub) + '">' + esc(sub) + '</span>' : "");
     }},
    {key: "pol", label: "Policy", kind: "name", width: "14%", prio: 2, lim: "schedule", sort: function (r) { return r.policy + " " + r.sched; },
     cell: function (r) { return {main: r.policy || "?", sub: r.sched || "—", title: r.policy || "policy not read", subTitle: r.sched ? "schedule " + r.sched : "no schedule read"}; }}
  ];
  function nameOf(r, side) {
    var vol = r[side + "_vol"], cl = r[side + "_cluster"], svm = r[side + "_svm"], site = r[side + "_site"];
    return {main: vol || (svm ? "(SVM)" : "?"), href: OPS && vol ? volLink(svm, vol) : "", linkTitle: "Open " + (vol || "") + " on the VI & NetApp page (information)",
            title: (cl ? cl + "://" : "") + (svm || "?") + ":" + (vol || ""),
            sub: (site || "No site") + " · " + (cl || "cluster ?") + (svm ? " · " + svm : ""), subTitle: [site || "No site", cl || "cluster not read", svm].filter(Boolean).join(" · ")};
  }

  // ---------- filters ----------
  function matchSys(r) { return S.sys === "all" || r.src_cluster === S.sys || r.dst_cluster === S.sys || r.src_site === S.sys || r.dst_site === S.sys; }
  function matchF(r) {
    return S.f === "all" || (S.f === "ok" && r.st === "ok" && !r.transferring) || (S.f === "crit" && r.st === "critical") || (S.f === "warn" && r.st === "warning") ||
      (S.f === "unk" && r.st === "unknown") || (S.f === "lag" && r.word === "Lagging") || (S.f === "xfer" && !!r.transferring);
  }
  function matchCol(r) {
    return (S.kind === "all" || r.kind === S.kind) && (S.state === "all" || String(r.state || "").toLowerCase().replace(/-/g, "_") === S.state) && (S.seen === "all" || r.seen === S.seen);
  }
  var Q_FIELDS = ["src", "dst", "src_cluster", "dst_cluster", "src_svm", "dst_svm", "src_site", "dst_site", "state", "status", "policy", "sched", "why", "kind", "type", wordOf];
  function rows() { return K.search(S.doc.rows.filter(function (r) { return matchSys(r) && matchF(r) && matchCol(r); }), S.q, Q_FIELDS); }

  var days = [], runs = [], day = "", generation = 0, pending = false;
  var emptyHistory = "History: no saved runs yet - NetApp - refresh volume list saves one each run (its schedule)";
  function el(id) { return document.getElementById("sm-" + id); }
  function navButton(id, label) {
    return '<button type="button" class="ok-btn" id="sm-' + id + '">' + label + '</button>';
  }
  // ---------- shell ----------
  function shell() {
    root.innerHTML =
      '<div class="sm-hd"><h1>SnapMirror relationships</h1><span class="sm-scope" id="sm-scope"></span>' +
      '<span class="ok-live" id="sm-live" title="Read from ONTAP live - the VI & NetApp dashboard\'s reads; the page asks again every ' + REFRESH + ' s"><b></b><span id="sm-live-t">reading…</span></span>' +
      '<button type="button" class="ok-btn" id="sm-mot" aria-pressed="true" title="Moving dashes and stripes show transfers; off with the system\'s reduced-motion setting">▶ Motion on</button></div>' +
      '<div class="ok-card sm-timebar" aria-label="SnapMirror history"><div class="sm-time-controls">' +
      navButton("prev-run", "◀ Run") + navButton("prev-day", "−1 day") +
      '<input class="ok-btn" id="sm-date" aria-label="Saved run date" type="date"><select class="ok-btn" id="sm-run-time" aria-label="Saved run time"></select>' +
      navButton("next-run", "Run ▶") + navButton("next-day", "+1 day") + navButton("now", "● Now") +
      '</div><div class="sm-days" id="sm-days" role="group" aria-label="Saved days"></div></div>' +
      '<div id="sm-history-banner" role="status" hidden><span></span><a id="sm-back" title="Return to the live ONTAP reads">Back to now</a></div>' +
      '<div id="sm-content" hidden><div class="ok-tiles" id="sm-tiles" role="group" aria-label="Summary - click a tile to filter"></div>' +
      '<div class="ok-card" id="sm-mapcard"><div class="ok-card-hd"><h2>Clusters and sites</h2><span class="ok-hint">source → destination lines · count and worst state in the legend under the map · hover a legend row, a table row or a line to match them · click one to pin its list · click a cluster to focus its transfers (again: all)</span>' +
      '<span class="ok-legend"><span><i class="ok-sw ok"></i>healthy</span><span><i class="ok-sw warn"></i>warning</span><span><i class="ok-sw crit"></i>failed</span><span><i class="ok-sw unk"></i>not read</span><span><i class="ok-sw flow"></i>transferring</span></span></div>' +
      '<div class="ok-mapbox"><svg class="ok-map" id="sm-map" role="img" aria-label="Clusters with SnapMirror lines"></svg><div class="ok-flow-legend" id="sm-leg" role="group" aria-label="Lines: count and worst state"></div><div class="ok-pop" id="sm-pop" hidden></div></div>' +
      '<div class="sm-mstat" id="sm-mstat"></div></div>' +
      '<div class="ok-card"><div class="ok-bar">' +
      '<input class="ok-search" id="sm-q" type="search" placeholder="Search volume, SVM, cluster, site, policy, reason…" aria-label="Search relationships">' +
      '<select class="ok-chip" id="sm-sys" aria-label="Filter by system or site" title="Source or destination system / site"></select>' +
      '<select class="ok-chip" id="sm-kind" aria-label="Filter by type" title="Relationship type"></select>' +
      '<select class="ok-chip" id="sm-state" aria-label="Filter by mirror state" title="Mirror state"></select>' +
      '<select class="ok-chip" id="sm-seen" aria-label="Filter by where it was seen" title="Read on the destination cluster, or only listed by the source"></select>' +
      '<span class="ok-cols"><button type="button" class="ok-btn" id="sm-colsbtn" aria-expanded="false" aria-haspopup="true" title="Show or hide columns">Columns ▾</button><div class="ok-cols-menu" id="sm-colsmenu" hidden></div></span>' +
      '<span class="ok-count" id="sm-count"></span></div>' +
      '<p class="sm-narrow-note">Narrow screen: Type, Transfer time and Policy are hidden (Columns brings one back).</p>' +
      '<div class="ok-tw"><table class="ok-t" id="sm-t"></table></div><div class="ok-foot" id="sm-foot"></div></div>' +
      '<details class="sm-reads" id="sm-reads"><summary></summary><ul></ul></details></div>';
    if (window.SAOpsFeedback && typeof window.SAOpsFeedback.button === "function") {
      var smFb = window.SAOpsFeedback.button(root, {btnClass: "ok-btn"});
      var smHd = root.querySelector(".sm-hd");
      if (smFb && smHd) smHd.appendChild(smFb);
    }
    el("prev-run").onclick = function () { stepRun(-1); };
    el("next-run").onclick = function () { stepRun(1); };
    el("prev-day").onclick = function () { pick({day: adjacent(-1)}); };
    el("next-day").onclick = function () { pick({day: adjacent(1)}); };
    el("date").onchange = function () { pick({day: this.value}); };
    el("days").onclick = function (e) { if (e.target.dataset.day) { pick({day: e.target.dataset.day}); } };
    el("run-time").onchange = function () { pick({id: this.value}); };
    el("now").onclick = function () { pick({}); };
    el("back").onclick = function (e) { e.preventDefault(); pick({}); };
    var q = document.getElementById("sm-q");
    q.value = S.q;
    q.addEventListener("input", function (e) { S.q = e.target.value; renderTable(); renderScope(); });
    document.getElementById("sm-sys").addEventListener("change", function (e) { S.sys = e.target.value; render(); });
    document.getElementById("sm-kind").addEventListener("change", function (e) { S.kind = e.target.value; renderTable(); renderScope(); });
    document.getElementById("sm-state").addEventListener("change", function (e) { S.state = e.target.value; renderTable(); renderScope(); });
    document.getElementById("sm-seen").addEventListener("change", function (e) { S.seen = e.target.value; renderTable(); renderScope(); });
    K.motion(document.getElementById("sm-mot"), root, "sm.motion");
    K.columnsMenu(document.getElementById("sm-colsbtn"), document.getElementById("sm-colsmenu"), COLS, S.t, function () { K.lsSet("sm.cols", JSON.stringify(S.t.cols)); K.applyCols(root, COLS, S.t); });
    K.applyCols(root, COLS, S.t);
    mapCard = K.collapsible(document.getElementById("sm-mapcard"), {key: "sm.map", what: "map", summary: mapSummary, pinKey: "sm.map.pin"});
  }
  var mapCard = null;
  function mapSummary() {
    if (!S.doc) { return ""; }
    var sites = {}; S.doc.clusters.forEach(function (c) { if (c.site) { sites[c.site] = 1; } });
    var c = S.doc.counts;
    var hid = map && map.hiddenLabels && map.hiddenLabels.length ? " \u00B7 " + map.hiddenLabels.length + " line label(s) on hover only: " + map.hiddenLabels.join("; ") : "";
    return S.doc.clusters.length + " clusters \u00B7 " + Object.keys(sites).length + " sites \u00B7 " + S.doc.edges.length + " lines" + (c.critical ? " \u00B7 " + c.critical + " failed" : "") + (c.warning ? " \u00B7 " + c.warning + " warning" : "") + (c.clusters_not_read ? " \u00B7 " + c.clusters_not_read + " not read" : "") + hid;
  }

  // ---------- tiles ----------
  function renderTiles() {
    var base = S.doc.rows.filter(matchSys), n = base.length, L = lims(), cap = S.doc.capacity || {}, basis = cap.basis, capSum = null;
    var c = function (fn) { return base.filter(fn).length; };
    var ok = c(function (r) { return r.st === "ok" && !r.transferring; }), crit = c(function (r) { return r.st === "critical"; }), lag = c(function (r) { return r.word === "Lagging"; });
    var xfer = c(function (r) { return r.transferring; }), unk = c(function (r) { return r.st === "unknown"; });
    var withV = 0, withoutV = 0;
    if (basis === "total_bytes" || basis === "last_size") {
      capSum = base.reduce(function (s, r) { if (r[basis] != null) { withV += 1; return s + r[basis]; } withoutV += 1; return s; }, 0);
      if (!withV) { capSum = null; }                 // no shown row has a size: "?", never 0 B
    }
    K.tiles(document.getElementById("sm-tiles"), [
      {key: "all", tone: "blue", label: "Relationships", value: n, sub: (unk ? unk + " unknown" : "every type") + (S.doc.counts.clusters_not_read ? " \u00B7 " + S.doc.counts.clusters_not_read + " cluster(s) not read" : ""), foot: "click: show all", title: (historical() ? "Every relationship in the saved run" : "Every relationship the live ONTAP reads know") + (S.doc.not_read.length ? " - not read: " + S.doc.not_read.join(", ") : "")},
      {key: "cap", tone: "violet", static: true, label: "Replicated capacity", value: capSum == null ? "?" : (withoutV ? "\u2265 " : "") + fmt.bytes(capSum),
       sub: capSum == null ? "no size read" : (withoutV ? withoutV + " without size \u00B7 " : "") + (basis === "total_bytes" ? "total bytes transferred" : "sum of last transfer sizes"),
       foot: basis === "total_bytes" ? "ONTAP total bytes" : basis === "last_size" ? "total bytes not read" : "older ONTAP", title: (cap.label || "") + (withoutV ? " - " + withoutV + " shown relationship(s) have no size" : "")},
      {key: "xfer", tone: "teal", label: historical() ? "Transferring at run" : "Transferring now", value: xfer, sub: historical() ? "at saved read" : "live · refresh " + REFRESH + " s", foot: "click to filter", title: "Relationships with a transfer running"},
      {key: "ok", tone: "ok", label: "Healthy", value: ok, sub: (n ? Math.round(ok / n * 100) + "%" : "-") + " of relationships", foot: "click to filter", title: "Healthy, idle, inside the lag limits"},
      {key: "crit", tone: "red", label: "Failed / unhealthy", value: crit, sub: "broken off, unhealthy", foot: "click to filter", title: "Critical relationships"},
      {key: "lag", tone: "amber", label: "Lagging", value: lag, sub: "≥" + L.warn_h + "h · crit " + L.crit_h + "h", foot: "click to filter", title: "Behind their schedule or the lag limits"}
    ], S.f, function (key) { S.f = (S.f === key || key === "all") ? "all" : key; render(); });
  }

  // ---------- selects ----------
  function fillSelects() {
    var sites = {}, cls = {};
    S.doc.clusters.forEach(function (c) { cls[c.name] = c.site; if (c.site) { sites[c.site] = 1; } });
    S.doc.rows.forEach(function (r) { [r.src_cluster, r.dst_cluster].forEach(function (c) { if (c && !(c in cls)) { cls[c] = ""; } }); });
    S.sys = K.select(document.getElementById("sm-sys"), Object.keys(sites).sort().map(function (s) { return {value: s, label: "Site " + s}; })
      .concat(Object.keys(cls).sort().map(function (c) { return {value: c, label: c + (cls[c] ? " · " + cls[c] : "")}; })), S.sys, "All systems");
    var kinds = {}; S.doc.rows.forEach(function (r) { kinds[r.kind] = (kinds[r.kind] || 0) + 1; });
    S.kind = K.select(document.getElementById("sm-kind"), KIND_OPTS.concat(Object.keys(kinds).filter(function (k) { return KIND_OPTS.indexOf(k) < 0; })).map(function (k) { return {value: k, label: k + " (" + (kinds[k] || 0) + ")"}; }), S.kind, "All types");
    var states = {}; S.doc.rows.forEach(function (r) { var k = String(r.state || "").toLowerCase().replace(/-/g, "_"); if (k) { states[k] = (states[k] || 0) + 1; } });
    S.state = K.select(document.getElementById("sm-state"), Object.keys(states).sort().map(function (k) { return {value: k, label: k.replace(/_/g, " ") + " (" + states[k] + ")"}; }), S.state, "All mirror states");
    S.seen = K.select(document.getElementById("sm-seen"), [{value: "destination", label: "Seen on destination"}, {value: "source", label: "Source only"}], S.seen, "Seen: any side");
  }

  // ---------- table ----------
  function renderTable() {
    var list = K.table(document.getElementById("sm-t"), {
      cols: COLS, rows: rows(), state: S.t, onSort: renderTable, edgeOf: function (r) { return r.edge; },
      whyOf: function (r) { return {st: r.st, text: r.why || ""}; },
      empty: S.doc.rows.length ? "No relationships match these filters." : "No SnapMirror relationships were read.",
      onHover: function (edge, id) { if (cross) { cross.fromTable(edge, id); } }
    });
    el("t").querySelectorAll("tbody[data-id]").forEach(function (body, i) {
      var r = list[i], title = nameOf(r, "src").title + " → " + nameOf(r, "dst").title;
      body.querySelector(".ok-c-src").append(window.SAPortalCopy.summaryButton("SnapMirror", title,
        [wordOf(r), r.state, r.read_at].filter(Boolean)));   // 1.162.4 gate: never r.why (a raw transfer error)
    });
    document.getElementById("sm-count").textContent = list.length + " of " + S.doc.rows.length + " relationships";
    var L = lims(), foot = ["<span>Lag limits: warn " + L.warn_h + " h · crit " + L.crit_h + " h · or over twice the schedule</span><span class=\"wrap\">Limits from " + esc(L.source || "the dashboard's setting") + "</span>"];
    if (S.doc.counts.source_only) { foot.push("<span>" + S.doc.counts.source_only + " seen from the source only</span>"); }
    if (S.doc.counts.both) { foot.push("<span>" + S.doc.counts.both + " reported by both sides</span>"); }
    S.doc.not_read.forEach(function (c) { var rd = S.doc.reads.filter(function (x) { return x.cluster === c; })[0] || {}; foot.push('<span class="ok-lagv warning">cluster ' + esc(c) + " not read " + (historical() ? "in this run" : "(last live read " + (rd.at ? esc(fmt.time(rd.at, S.doc.zone)) : "never") + ")") + "</span>"); });
    S.doc.reads.filter(function (x) { return x.retained; }).forEach(function (x) { foot.push('<span class="ok-lagv warning">cluster ' + esc(x.cluster) + " read failed: last snapshot shown, read " + esc(fmt.time(x.at, S.doc.zone)) + " (" + esc(fmt.ago(x.age_s)) + ")</span>"); });
    if (S.doc.counts.incomplete) { foot.push('<span class="ok-lagv warning">list incomplete: ' + S.doc.rows.length + "+ relationships</span>"); }
    if (S.doc.capped) { foot.push('<span class="ok-lagv critical">List cut at ' + S.doc.max_rows + " relationships</span>"); }
    foot.push("<span>Read-only: this board is for information</span>");
    document.getElementById("sm-foot").innerHTML = foot.join("");
  }

  // ---------- map ----------
  function renderMap() {
    var svg = document.getElementById("sm-map"), pop = document.getElementById("sm-pop");
    map = K.flowMap(svg, pop, {
      nodes: S.doc.clusters.map(function (c) { return c.read === false ? {name: c.name, site: c.site, sub: "not read", cls: "unread"} : c.retained ? {name: c.name, site: c.site, sub: "read failed · last snapshot", cls: "db stale"} : c; }),
      edges: S.doc.edges, selected: S.sys, legend: document.getElementById("sm-leg"), nodeWord: "cluster", unknownLabel: "Destination not read", unknownSub: "destination", unknownTitle: "destination cluster not read",
      onPick: function (c) { S.sys = S.sys === c ? "all" : c; render(); },
      onHover: function (edge) { if (cross) { cross.fromMap(edge); } },
      popHtml: function (e, pinned) {
        var list = S.doc.rows.filter(function (r) { return r.edge === e.id; });
        return '<div class="ok-pop-hd"><span class="ok-dot ' + esc(e.worst) + '"></span><span class="t" title="' + esc(e.src + " → " + e.dst) + '">' + esc(e.src) + ' → ' + esc(e.dst) + ' <span class="ok-sub">(' + list.length + ')</span></span><button type="button" class="x" title="Close">×</button></div><ul>' +
          list.slice(0, 200).map(function (r) {
            return '<li><span class="ok-dot ' + esc(r.st) + '"></span><span><span class="ok-name" title="' + esc(r.src + " → " + r.dst) + '">' + esc(r.src_vol || r.src) + ' → ' + esc(r.dst_vol || r.dst) + '</span>' +
              '<span class="m">' + esc(r.state || "state ?") + ' · ' + esc(r.transferring ? "transferring" : (r.status || "idle")) + ' · lag ' + esc(fmt.dur(r.lag)) + '</span></span>' +
              (OPS && r.dst_vol ? '<a class="ok-pill src" href="' + esc(volLink(r.dst_svm, r.dst_vol)) + '" title="Open the destination volume on the VI &amp; NetApp page (information)">Volume ↗</a>' : "<span></span>") + '</li>';
          }).join("") + (list.length > 200 ? '<li><span></span><span class="m">… ' + (list.length - 200) + " more: filter the table by this system</span><span></span></li>" : "") +
          '</ul><div class="ft">' + (pinned ? "Pinned · × to close" : "Click the line or its legend row to pin this list") + '</div>';
      }
    });
    cross = K.crossHighlight(document.getElementById("sm-t"), map);
    var sites = {}; S.doc.clusters.forEach(function (c) { if (c.site) { sites[c.site] = 1; } });
    if (mapCard) { mapCard.refresh(); }
    var hid = map.hiddenLabels || [];
    document.getElementById("sm-mstat").innerHTML = '<div title="clusters with relationships">Clusters<b>' + S.doc.clusters.length + '</b></div><div title="sites by the wall\'s site pattern">Sites<b>' + Object.keys(sites).length + '</b></div><div title="source \u2192 destination lines' + (hid.length ? " - " + hid.length + " label(s) shown on hover only: " + esc(hid.join("; ")) : "") + '">Lines<b>' + S.doc.edges.length + (hid.length ? ' <span class="ok-sub">' + hid.length + " label(s) on hover</span>" : "") + '</b></div>';
  }
  function renderScope() {
    var tot = S.doc.rows.length, vis = rows().length, live = S.doc.reads.filter(function (x) { return x.source === "live" && x.state === "ok"; }).length;
    document.getElementById("sm-scope").textContent = (historical() ? "Saved ONTAP run" : S.doc.source === "live" ? "Live from ONTAP (" + live + " clusters read)" : "No ONTAP cluster read") +
      " · " + tot + " relationships · showing " + vis + (S.sys !== "all" ? " · system " + S.sys : "");
    shareSummary([el("scope").textContent, mapSummary(), historical() ? localTime(S.doc.at).time : ""]);
  }
  function shareSummary(lines) {
    var header = root.querySelector(".sm-hd");
    var share = window.SAPortalCopy.summaryButton("Operations", "SnapMirror relationships", lines);
    var previous = header.querySelector(".share-teams");
    if (previous) previous.replaceWith(share); else header.append(share);
  }
  var liveFailed = false;
  function livePill() {
    var reads = S.doc.reads;
    if (liveFailed) {
      reads = reads.map(function (r) {
        return Object.assign({}, r, {fresh: "stale", age_s: r.at ? Math.max(0, (Date.now() - Date.parse(r.at)) / 1000) : null});
      });
    }
    K.live(el("live"), {reads: reads, left: S.left, zone: S.doc.zone});
  }
  function renderReads() {
    var pill = el("live");
    if (historical()) {
      var stamp = localTime(S.doc.at);
      pill.className = "ok-live sm-history-pill";
      pill.title = "Saved run in " + S.doc.zone + " · auto-refresh paused";
      el("live-t").textContent = "⏱ HISTORY · " + stamp.day.slice(5) + " " + stamp.time;
    } else {
      pill.title = "Live ONTAP reads · refresh every " + REFRESH + " s";
      livePill();
    }
    var d = document.getElementById("sm-reads"), errs = S.doc.errors || [];
    d.querySelector("summary").textContent = "Sources: " + S.doc.reads.length + " read" + (errs.length ? " · " + errs.length + " note(s)" : "") + " · details";
    d.querySelector("ul").innerHTML = S.doc.reads.map(function (x) {
      return "<li><b>" + esc(x.name) + "</b> · " + esc(x.state) + (x.at ? " · " + esc(fmt.time(x.at, S.doc.zone)) + " (" + esc(fmt.ago(x.age_s)) + ")" : "") + (x.fresh === "stale" ? " · stale" : "") +
        (x.retained ? " · read failed, last snapshot shown" : "") + (x.why ? " · " + esc(x.why) : "") + "</li>";
    }).join("") + errs.map(function (e) { return '<li class="ok-lagv warning">' + esc(e) + "</li>"; }).join("");
  }
  function render() { fillSelects(); renderTiles(); renderMap(); renderTable(); renderScope(); renderReads(); }

  function historical() { return S.doc && S.doc.source === "history"; }
  function localTime(iso) {
    var parts = {};
    new Intl.DateTimeFormat("en-GB", {timeZone: S.doc.zone, weekday: "short", year: "numeric", month: "2-digit",
      day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23"}).formatToParts(new Date(iso)).forEach(function (p) { parts[p.type] = p.value; });
    return {day: parts.year + "-" + parts.month + "-" + parts.day, time: parts.hour + ":" + parts.minute, weekday: parts.weekday};
  }
  function adjacent(dir) {
    var matches = days.filter(function (d) { return d.runs && (dir < 0 ? d.day < day : d.day > day); });
    return matches.length ? matches[dir < 0 ? matches.length - 1 : 0].day : "";
  }
  function position() {
    return historical() ? runs.findIndex(function (r) { return String(r.run_id) === String(S.doc.run_id); }) : runs.length;
  }
  function stepRun(dir) {
    var r = runs[position() + dir];
    if (r) { pick({id: r.run_id}); }
    else { pick({day: adjacent(dir), first: dir > 0}); }
  }
  function control(id, title, reason) {
    var node = el(id);
    node.disabled = !!reason;
    node.title = reason || title;
  }
  function controls() {
    var have = days.some(function (d) { return d.runs > 0; }), pos = position();
    var off = pending ? "Reading saved runs" : !have ? "No saved runs available" : "";
    control("prev-run", "Show the previous saved run", off || (!runs[pos - 1] && !adjacent(-1) && "At the oldest saved run"));
    control("next-run", "Show the next saved run", off || (!historical() && "At the live view") || (!runs[pos + 1] && !adjacent(1) && "At the newest saved run"));
    control("prev-day", "Show the previous day with saved runs", off || (!adjacent(-1) && "No earlier day has saved runs"));
    control("next-day", "Show the next day with saved runs", off || (!adjacent(1) && "No later day has saved runs"));
    control("date", "Pick a date with saved runs", off);
    el("date").value = day;
    if (days.length) { el("date").min = days[0].day; el("date").max = days[days.length - 1].day; }
    control("run-time", "Pick a saved run time", pending ? off : !runs.length && "No saved runs on this day");
    el("run-time").innerHTML = (historical() ? "" : '<option value="" selected disabled>Time</option>') + runs.map(function (r) {
      return '<option value="' + esc(r.run_id) + '">' + esc(localTime(r.read_at).time) + '</option>';
    }).join("");
    if (historical()) { el("run-time").value = S.doc.run_id; }
    control("now", "Return to live and resume auto-refresh", !pending && !historical() && !new URL(location.href).searchParams.has("at") && "Already showing live reads");
    var strip = el("days");
    strip.innerHTML = (days.length ? '<span>14 days</span>' : "") + days.map(function (d) {
      var st = Object.prototype.hasOwnProperty.call(K.RANK, d.worst) ? d.worst : "unknown";
      var title = d.day + (d.runs ? " · " + d.runs + " saved runs · worst " + st : " · no saved runs");
      return '<button type="button" class="sm-day ' + st + (!d.runs ? " empty" : "") + '" data-day="' + esc(d.day) +
        '" title="' + esc(title) + '" aria-label="' + esc(title) + '" aria-pressed="' + (d.day === day) + '"' +
        (!d.runs ? " disabled" : "") + '>' + esc(d.day.slice(-2)) + '</button>';
    }).join("");
    if (indexRead && !have && !pending) { strip.insertAdjacentHTML("beforeend", '<span class="sm-no-runs">' + emptyHistory + '</span>'); }
    var url = new URL(location.href);
    url.searchParams.delete("at");
    el("back").href = url.href;
  }
  function banner(text, back) {
    var b = el("history-banner");
    b.querySelector("span").textContent = text;
    b.hidden = !text;
    el("back").hidden = !back;
  }
  function showDocument(doc) {
    if (!doc || !Array.isArray(doc.rows)) { throw new Error("Unrecognized SnapMirror data"); }
    if (doc.zone === "Z") { doc.zone = "UTC"; }
    liveFailed = false;
    S.doc = doc;
    S.left = REFRESH;
    el("content").hidden = false;
    render();
  }
  async function get(suffix) {
    var response = await fetch(SRC + suffix, {credentials: "same-origin", cache: "no-store"});
    var data = await response.json();
    if (!response.ok || data.error) { throw new Error(data.error || "HTTP " + response.status); }
    return data;
  }
  function dayRuns(date) { return get("/runs?day=" + encodeURIComponent(date)).then(function (data) { return data.runs; }); }
  function setUrl(id) {
    var url = new URL(location.href);
    if (id == null) { url.searchParams.delete("at"); } else { url.searchParams.set("at", id); }
    if (url.href !== location.href) { window.history.pushState(null, "", url); }
  }
  function historyBanner(doc, note) {
    var stamp = localTime(doc.at), age = Math.max(0, (Date.now() - Date.parse(doc.at)) / 1000);
    var positionText = position() >= 0 ? " · run " + (position() + 1) + " of " + runs.length + " that day" : "";
    banner("⏱ HISTORY · as of " + stamp.weekday + " " + stamp.day + " " + stamp.time + " (" + fmt.ago(age) +
      ")" + positionText + " · not live, auto-refresh paused" +
      (doc.incomplete ? " · List incomplete. " + (doc.errors || []).join(" · ") : "") + (note ? " · " + note : ""), true);
  }
  var indexRead = 0;
  async function pick(choice) {
    var seq = ++generation, doc, selected, list, target = choice.id, live = target == null && choice.day == null;
    pending = true;
    controls();
    try {
      if (live) {
        doc = await get("");
        if (seq !== generation) { return; }
        runs = []; day = "";
        showDocument(doc); setUrl(null); banner("", false);
      }
      if (target != null) {
        doc = await get("/run?at=" + encodeURIComponent(target));
        if (seq !== generation) { return; }
        showDocument(doc); setUrl(target);
        selected = localTime(doc.at).day;
        day = selected; runs = [];
        historyBanner(doc);
      }
      if (!indexRead || (live && Date.now() - indexRead >= 60000)) {
        var index = await get("/days");
        if (seq !== generation) { return; }
        days = index.days;
        indexRead = Date.now();
      }
      if (live) {
        var populated = days.filter(function (d) { return d.runs; });
        selected = populated.length ? populated[populated.length - 1].day : "";
      } else if (choice.day != null) {
        selected = choice.day;
        if (!days.some(function (d) { return d.day === selected && d.runs; })) { throw new Error("No saved runs on this day"); }
      }
      list = selected ? await dayRuns(selected) : [];
      if (seq !== generation) { return; }
      if (choice.day != null) {
        if (!list.length) { throw new Error("No saved runs on this day"); }
        target = list[choice.first ? 0 : list.length - 1].run_id;
        doc = await get("/run?at=" + encodeURIComponent(target));
        if (seq !== generation) { return; }
      }
      runs = list; day = selected;
      if (!live) {
        if (choice.day != null) { showDocument(doc); setUrl(target); }
        historyBanner(doc);
      }
    } catch (e) {
      if (seq !== generation) { return; }
      var atLink = new URL(location.href).searchParams.has("at");
      if (live && !doc && S.doc && !historical()) { liveFailed = true; livePill(); }
      if (!doc) shareSummary([historical() ? "Saved run" : "Latest read unavailable", el("scope").textContent]);
      if (!S.doc) {
        el("live").className = "ok-live bad";
        el("live-t").textContent = live ? "NOT READ" : "RUN UNAVAILABLE";
      }
      if (doc && historical() && doc === S.doc) { historyBanner(doc, e.message); return; }
      banner((live && !doc ? "SA-OPS-05: unable to read live SnapMirror data · " : "") + e.message, atLink || historical());
    } finally {
      if (seq === generation) { pending = false; controls(); }
    }
  }
  function fromUrl() {
    var at = new URL(location.href).searchParams.get("at");
    pick(at === null ? {} : {id: at});
  }
  function tick() {
    if (pending || historical() || new URL(location.href).searchParams.has("at")) { return; }
    S.left -= 1;
    if (S.left <= 0) { S.left = REFRESH; pick({}); return; }
    if (liveFailed) { livePill(); }
    else if (S.doc) { K.liveTick(el("live"), S.left); }
  }
  root.classList.add("ok-root"); shell(); fromUrl();
  window.addEventListener("popstate", fromUrl);
  if (!TEST) { setInterval(tick, 1000); }
  window.__smState = S;
})();
