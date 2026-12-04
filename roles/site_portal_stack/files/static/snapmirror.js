/* 1.157.0: Operations > SnapMirror - every relationship (table first, slim map strip). Reads /portal/api/ops/snapmirror
   (live ONTAP + report DB, as the VI & NetApp dashboard), asks again every 45 s. Read-only: no action here. Strict CSP:
   no inline styles in markup (widths set on el.style). */
(function () {
  "use strict";
  var root = document.getElementById("snapmirror");
  if (!root) { return; }
  var SRC = root.getAttribute("data-src") || "";
  var BASE = root.getAttribute("data-base") || "/portal/";
  var OPS = root.getAttribute("data-ops") || (BASE + "ops");
  var REFRESH = parseInt(root.getAttribute("data-refresh") || "45", 10) || 45;
  var TEST = root.getAttribute("data-test") === "1";
  var QS = new URLSearchParams(window.location.search || "");
  var LS_COLS = "sm.cols", LS_MOTION = "sm.motion";
  var RANK = {critical: 0, warning: 1, unknown: 2, ok: 3};
  var S = {q: (QS.get("q") || "").trim(), f: "all", sys: QS.get("system") || "all", kind: "all", state: "all", seen: "all",
           sort: "h", dir: 1, motion: true, cols: {}, pinned: false, hover: null, doc: null, left: REFRESH};
  var KIND_OPTS = ["Mirror", "Vault", "Mirror-vault", "Synchronous", "SVM-DR", "Consistency group", "Load-sharing"];
  var COLS = [
    ["health", "Health", "9%"], ["type", "Type", "8%"], ["src", "Source", "15%"], ["dst", "Target", "15%"], ["state", "Mirror state", "9%"],
    ["status", "Status", "9%"], ["last", "Last transfer", "11%"], ["time", "Transfer time", "7%"], ["lag", "Lag", "9%"], ["pol", "Policy / schedule", "8%"]
  ];

  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return {"&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;"}[c]; }); }
  function lsGet(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
  function lsSet(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* private window */ } }
  function bytes(n) {
    if (n == null || isNaN(n)) { return "?"; }
    var u = ["B", "KB", "MB", "GB", "TB", "PB"], i = 0, v = Number(n);
    while (v >= 1000 && i < u.length - 1) { v /= 1000; i++; }
    return (i === 0 ? String(Math.round(v)) : v.toFixed(v >= 100 ? 0 : 1)) + " " + u[i];
  }
  function dur(s) {
    if (s == null || isNaN(s)) { return "?"; }
    s = Math.round(Number(s));
    var d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
    if (d) { return d + "d " + h + "h"; }
    if (h) { return h + "h " + (m < 10 ? "0" : "") + m + "m"; }
    if (m) { return m + "m " + (s % 60 < 10 ? "0" : "") + (s % 60) + "s"; }
    return s + "s";
  }
  function fmtTime(iso) {
    if (!iso) { return "never"; }
    var d = new Date(iso);
    if (isNaN(d.getTime())) { return String(iso); }
    var zone = (S.doc && S.doc.zone) || undefined;
    try {
      return new Intl.DateTimeFormat(undefined, {month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: zone}).format(d).replace(",", "");
    } catch (e) {
      return d.toISOString().slice(5, 16).replace("T", " ");
    }
  }
  function ago(sec) {
    if (sec == null) { return "not read"; }
    return dur(sec) + " ago";
  }
  function lagClass(r) {
    if (r.lag == null) { return "unknown"; }
    var L = S.doc.limits;
    return r.lag >= L.crit_h * 3600 ? "critical" : r.lag >= L.warn_h * 3600 ? "warning" : "ok";
  }
  function volLink(cluster, svm, vol) {
    var q = [vol, svm].filter(Boolean).join(" ");
    return OPS + "?q=" + encodeURIComponent(q) + "#netapp";
  }
  function wordOf(r) { return r.word || (r.st === "ok" ? "Healthy" : r.st === "unknown" ? "Not read" : r.st); }

  // ---------- filters ----------
  function matchSys(r) {
    if (S.sys === "all") { return true; }
    return r.src_cluster === S.sys || r.dst_cluster === S.sys || r.src_site === S.sys || r.dst_site === S.sys;
  }
  function matchF(r) {
    switch (S.f) {
      case "all": return true;
      case "ok": return r.st === "ok" && !r.transferring;
      case "crit": return r.st === "critical";
      case "warn": return r.st === "warning";
      case "unk": return r.st === "unknown";
      case "lag": return r.word === "Lagging";
      case "xfer": return !!r.transferring;
      default: return true;
    }
  }
  function matchQ(r) {
    if (!S.q) { return true; }
    var s = [r.src, r.dst, r.src_cluster, r.dst_cluster, r.src_svm, r.dst_svm, r.src_site, r.dst_site, r.state, r.status, r.policy, r.sched, r.why, r.kind, r.type, wordOf(r)].join(" ").toLowerCase();
    return S.q.toLowerCase().split(/\s+/).every(function (w) { return s.indexOf(w) >= 0; });
  }
  function matchCol(r) {
    if (S.kind !== "all" && r.kind !== S.kind) { return false; }
    if (S.state !== "all" && String(r.state || "").toLowerCase().replace(/-/g, "_") !== S.state) { return false; }
    if (S.seen !== "all" && r.seen !== S.seen) { return false; }
    return true;
  }
  function rows() { return S.doc.rows.filter(function (r) { return matchSys(r) && matchF(r) && matchQ(r) && matchCol(r); }); }
  var SORTS = {
    h: function (r) { return RANK[r.st] * 1e9 + (r.transferring ? 0 : 1e8) - (r.lag || 0); },
    type: function (r) { return r.kind + " " + r.type; },
    src: function (r) { return r.src_vol + " " + r.src_cluster; },
    dst: function (r) { return r.dst_vol + " " + r.dst_cluster; },
    state: function (r) { return r.state; },
    status: function (r) { return (r.transferring ? "0" : "1") + r.status; },
    last: function (r) { return r.last || "9999"; },
    time: function (r) { return r.last_dur == null ? null : r.last_dur; },     // not read: last, whichever way the sort goes
    lag: function (r) { return r.lag == null ? null : r.lag; },
    pol: function (r) { return r.policy + " " + r.sched; }
  };

  // ---------- shell ----------
  function shell() {
    root.classList.add("sm-ready");
    root.innerHTML =
      '<div class="sm-hd"><h1>SnapMirror relationships</h1><span class="sm-scope" id="sm-scope"></span>' +
      '<span class="sm-live" id="sm-live" title="Read from ONTAP live (then the report database); the page asks again every ' + REFRESH + ' s"><b></b><span id="sm-live-t">reading…</span></span>' +
      '<button type="button" class="sm-btn" id="sm-mot" aria-pressed="true" title="Moving dashes and stripes show transfers; off with the system\'s reduced-motion setting">▶ Motion on</button></div>' +
      '<div class="sm-tiles" id="sm-tiles" role="group" aria-label="Summary - click a tile to filter"></div>' +
      '<div class="sm-card sm-mapcard"><div class="sm-card-hd"><h2>Clusters and sites</h2><span class="sm-hint">source → destination lines: count · worst state · hover a row or a line to match them · click a line to pin its list · click a cluster to filter</span>' +
      '<span class="sm-legend"><span><i class="sm-sw ok"></i>healthy</span><span><i class="sm-sw warn"></i>warning</span><span><i class="sm-sw crit"></i>failed</span><span><i class="sm-sw unk"></i>not read</span><span><i class="sm-sw flow"></i>transferring</span></span></div>' +
      '<div class="sm-mapbox"><svg class="sm-map" id="sm-map" role="img" aria-label="Clusters with SnapMirror lines"></svg><div class="sm-pop" id="sm-pop" hidden></div></div>' +
      '<div class="sm-mstat" id="sm-mstat"></div></div>' +
      '<div class="sm-card"><div class="sm-bar">' +
      '<input class="sm-search" id="sm-q" type="search" placeholder="Search volume, SVM, cluster, site, policy, reason…" aria-label="Search relationships">' +
      '<select class="sm-chip" id="sm-sys" aria-label="Filter by system or site" title="Source or destination system / site"></select>' +
      '<select class="sm-chip" id="sm-kind" aria-label="Filter by type" title="Relationship type"></select>' +
      '<select class="sm-chip" id="sm-state" aria-label="Filter by mirror state" title="Mirror state"></select>' +
      '<select class="sm-chip" id="sm-seen" aria-label="Filter by where it was seen" title="Read on the destination cluster, or only listed by the source"><option value="all">Seen: any side</option><option value="destination">Seen on destination</option><option value="source">Source only</option></select>' +
      '<span class="sm-cols"><button type="button" class="sm-btn" id="sm-colsbtn" aria-expanded="false" aria-haspopup="true" title="Show or hide columns">Columns ▾</button><div class="sm-cols-menu" id="sm-colsmenu" hidden></div></span>' +
      '<span class="sm-count" id="sm-count"></span></div>' +
      '<p class="sm-narrow-note">Narrow screen: Type, Transfer time and Policy / schedule are hidden (Columns brings one back).</p>' +
      '<div class="sm-tw"><table class="sm-t" id="sm-t"><thead id="sm-thead"></thead></table></div>' +
      '<div class="sm-foot" id="sm-foot"></div></div>' +
      '<details class="sm-reads" id="sm-reads"><summary></summary><ul></ul></details>';
    document.getElementById("sm-q").value = S.q;
    document.getElementById("sm-q").addEventListener("input", function (e) { S.q = e.target.value; renderTable(); renderMapState(); });
    document.getElementById("sm-sys").addEventListener("change", function (e) { S.sys = e.target.value; render(); });
    document.getElementById("sm-kind").addEventListener("change", function (e) { S.kind = e.target.value; renderTable(); renderMapState(); });
    document.getElementById("sm-state").addEventListener("change", function (e) { S.state = e.target.value; renderTable(); renderMapState(); });
    document.getElementById("sm-seen").addEventListener("change", function (e) { S.seen = e.target.value; renderTable(); renderMapState(); });
    var mb = document.getElementById("sm-mot");
    var rm = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    S.motion = !rm && lsGet(LS_MOTION) !== "0";
    applyMotion(mb, rm);
    mb.addEventListener("click", function () { S.motion = !S.motion; lsSet(LS_MOTION, S.motion ? "1" : "0"); applyMotion(mb, rm); });
    var cb = document.getElementById("sm-colsbtn"), cm = document.getElementById("sm-colsmenu");
    cb.addEventListener("click", function () { var open = cm.hidden; cm.hidden = !open; cb.setAttribute("aria-expanded", open ? "true" : "false"); });
    document.addEventListener("click", function (e) { if (!cm.hidden && !e.target.closest(".sm-cols")) { cm.hidden = true; cb.setAttribute("aria-expanded", "false"); } });
    try { S.cols = JSON.parse(lsGet(LS_COLS) || "{}") || {}; } catch (e) { S.cols = {}; }
    cm.innerHTML = COLS.map(function (c) { return '<label><input type="checkbox" data-col="' + c[0] + '"' + (S.cols[c[0]] === false ? "" : " checked") + '> ' + esc(c[1]) + '</label>'; }).join("");
    cm.addEventListener("change", function (e) {
      var k = e.target.getAttribute("data-col"); if (!k) { return; }
      S.cols[k] = e.target.checked; lsSet(LS_COLS, JSON.stringify(S.cols)); applyCols();
    });
    applyCols();
    document.getElementById("sm-pop").addEventListener("click", function (e) { if (e.target.closest(".x")) { S.pinned = false; hidePop(); hlPair(null); } });
  }
  function applyMotion(mb, rm) {
    root.classList.toggle("sm-motion-off", !S.motion);
    mb.setAttribute("aria-pressed", S.motion ? "true" : "false");
    mb.textContent = rm ? "Motion off (system setting)" : (S.motion ? "▶ Motion on" : "⏸ Motion off");
    mb.disabled = !!rm;
  }
  function applyCols() {
    var forced = false;
    COLS.forEach(function (c) {
      var hide = S.cols[c[0]] === false;
      root.classList.toggle("sm-colhide-" + c[0], hide);
      if (S.cols[c[0]] === true && (c[0] === "type" || c[0] === "time" || c[0] === "pol")) { forced = true; }
    });
    root.classList.toggle("sm-cols-forced", forced);
  }

  // ---------- tiles ----------
  function renderTiles() {
    var base = S.doc.rows.filter(matchSys), n = base.length;
    var c = {
      all: n, ok: base.filter(function (r) { return r.st === "ok" && !r.transferring; }).length, crit: base.filter(function (r) { return r.st === "critical"; }).length,
      warn: base.filter(function (r) { return r.st === "warning"; }).length, lag: base.filter(function (r) { return r.word === "Lagging"; }).length,
      xfer: base.filter(function (r) { return r.transferring; }).length, unk: base.filter(function (r) { return r.st === "unknown"; }).length
    };
    var cap = S.doc.capacity || {}, capSum = null, capBasis = cap.basis;
    if (capBasis === "total_bytes" || capBasis === "last_size") {
      var key = capBasis === "total_bytes" ? "total_bytes" : "last_size";
      capSum = base.reduce(function (s, r) { return r[key] != null ? s + r[key] : s; }, 0);
    }
    var pct = function (x) { return n ? Math.round(x / n * 100) + "%" : "-"; };
    var L = S.doc.limits;
    var T = [
      ["all", "t-blue", "Relationships", n, c.unk ? c.unk + " not read" : "every type, both sides", "click: show all", "Every relationship the live reads and the report database know"],
      ["cap", "t-violet", "Replicated capacity", capSum == null ? "?" : bytes(capSum), capBasis === "total_bytes" ? "total bytes transferred" : capBasis === "last_size" ? "sum of last transfer sizes" : "not read", capBasis === "total_bytes" ? "ONTAP total-transfer-bytes" : capBasis === "last_size" ? "total bytes not read" : "older ONTAP or run", cap.label || ""],
      ["xfer", "t-teal", "Transferring now", c.xfer, "live · refresh " + REFRESH + " s", "click to filter", "Relationships with a transfer running"],
      ["ok", "t-ok", "Healthy", c.ok, pct(c.ok) + " of relationships", "click to filter", "Healthy, idle, inside the lag limits"],
      ["crit", "t-red", "Failed / unhealthy", c.crit, "broken off, unhealthy, lag ≥ " + L.crit_h + "h", "click to filter", "Critical relationships"],
      ["lag", "t-amber", "Lagging", c.lag, "lag ≥ " + L.warn_h + "h warn · " + L.crit_h + "h crit · or 2× schedule", "click to filter", "Behind their schedule or the lag limits"]
    ];
    document.getElementById("sm-tiles").innerHTML = T.map(function (t) {
      var isCap = t[0] === "cap";
      return '<button type="button" class="sm-tile ' + t[1] + (S.f === t[0] ? " on" : "") + (isCap ? " static" : "") + '" data-f="' + t[0] + '" title="' + esc(t[6]) + '"' + (isCap ? ' aria-disabled="true"' : "") + '>' +
        '<span class="k">' + esc(t[2]) + '</span><span class="v">' + esc(t[3]) + '</span><span class="s">' + esc(t[4]) + '</span><span class="f">' + esc(t[5]) + '</span></button>';
    }).join("");
    Array.prototype.forEach.call(document.querySelectorAll(".sm-tile"), function (b) {
      b.addEventListener("click", function () {
        var f = b.getAttribute("data-f"); if (f === "cap") { return; }
        S.f = (S.f === f || f === "all") ? "all" : f; render();
      });
    });
  }

  // ---------- selects ----------
  function fillSelects() {
    var sys = document.getElementById("sm-sys"), sites = {}, cls = {};
    S.doc.clusters.forEach(function (c) { cls[c.name] = c.site; if (c.site) { sites[c.site] = 1; } });
    S.doc.rows.forEach(function (r) { [r.src_cluster, r.dst_cluster].forEach(function (c) { if (c && !(c in cls)) { cls[c] = ""; } }); });
    var h = '<option value="all">All systems</option>';
    Object.keys(sites).sort().forEach(function (s) { h += '<option value="' + esc(s) + '">Site ' + esc(s) + '</option>'; });
    Object.keys(cls).sort().forEach(function (c) { h += '<option value="' + esc(c) + '">' + esc(c) + (cls[c] ? " · " + esc(cls[c]) : "") + '</option>'; });
    sys.innerHTML = h; sys.value = (S.sys in cls || S.sys in sites) ? S.sys : "all"; S.sys = sys.value; sys.classList.toggle("on", S.sys !== "all");
    var kinds = {}; S.doc.rows.forEach(function (r) { kinds[r.kind] = (kinds[r.kind] || 0) + 1; });
    var kind = document.getElementById("sm-kind");
    kind.innerHTML = '<option value="all">All types</option>' + KIND_OPTS.concat(Object.keys(kinds).filter(function (k) { return KIND_OPTS.indexOf(k) < 0; })).map(function (k) {
      return '<option value="' + esc(k) + '">' + esc(k) + ' (' + (kinds[k] || 0) + ')</option>'; }).join("");
    kind.value = S.kind; if (kind.value !== S.kind) { S.kind = "all"; kind.value = "all"; } kind.classList.toggle("on", S.kind !== "all");
    var states = {}; S.doc.rows.forEach(function (r) { var k = String(r.state || "").toLowerCase().replace(/-/g, "_"); if (k) { states[k] = (states[k] || 0) + 1; } });
    var st = document.getElementById("sm-state");
    st.innerHTML = '<option value="all">All mirror states</option>' + Object.keys(states).sort().map(function (k) { return '<option value="' + esc(k) + '">' + esc(k.replace(/_/g, " ")) + ' (' + states[k] + ')</option>'; }).join("");
    st.value = S.state; if (st.value !== S.state) { S.state = "all"; st.value = "all"; } st.classList.toggle("on", S.state !== "all");
    var seen = document.getElementById("sm-seen"); seen.value = S.seen; seen.classList.toggle("on", S.seen !== "all");
  }

  // ---------- table ----------
  function thead() {
    var L = S.doc.limits;
    var lims = {lag: "warn " + L.warn_h + "h · crit " + L.crit_h + "h", last: "time · size", time: "last · total", status: "idle / transferring", src: "volume · cluster · SVM", dst: "volume · cluster · SVM", type: "kind · ONTAP type"};
    var h = "<tr>";
    COLS.forEach(function (c) {
      var on = S.sort === c[0];
      h += '<th class="sm-c-' + c[0] + (on ? " sorted" : "") + '" data-k="' + c[0] + '" scope="col" title="Sort by ' + esc(c[1]) + '">' + esc(c[1]) + '<span class="ar">' + (on ? (S.dir > 0 ? "▲" : "▼") : "↕") + '</span>' + (lims[c[0]] ? '<span class="lim">' + esc(lims[c[0]]) + '</span>' : "") + '</th>';
    });
    var th = document.getElementById("sm-thead");
    th.innerHTML = h + "</tr>";
    Array.prototype.forEach.call(th.querySelectorAll("th"), function (el) {
      el.addEventListener("click", function () { var k = el.getAttribute("data-k"); if (S.sort === k) { S.dir *= -1; } else { S.sort = k; S.dir = 1; } renderTable(); });
    });
  }
  function nameCell(vol, cluster, svm, site, link) {
    var full = (cluster ? cluster + "://" : "") + (svm || "?") + ":" + (vol || "");
    var v = vol || (svm ? "(SVM)" : "?");
    var inner = link ? '<a href="' + esc(link) + '" title="Open ' + esc(v) + ' on the VI &amp; NetApp page (information)">' + esc(v) + ' ↗</a>' : esc(v);
    return '<span class="sm-name" title="' + esc(full) + '">' + inner + '</span><span class="sm-sub" title="' + esc([cluster || "cluster not read", svm, site].filter(Boolean).join(" · ")) + '">' +
      esc(cluster || "cluster ?") + (svm ? " · " + esc(svm) : "") + (site ? " · " + esc(site) : "") + '</span>';
  }
  function lagCell(r) {
    if (r.lag == null) { return '<span class="sm-lagv unknown" title="Lag not read">?</span><div class="sm-lag" title="warn ' + S.doc.limits.warn_h + 'h, crit ' + S.doc.limits.crit_h + 'h"><span class="tk w"></span><span class="tk c"></span></div><span class="sm-sub">not read</span>'; }
    var c = lagClass(r), L = S.doc.limits, span = L.crit_h * 1.5 * 3600, w = Math.min(100, r.lag / span * 100);
    var sub = r.per ? "schedule every " + dur(r.per) : (r.sched ? "schedule " + r.sched : "");
    return '<span class="sm-lagv ' + c + '">' + esc(dur(r.lag)) + '</span><div class="sm-lag" title="lag ' + esc(dur(r.lag)) + ' · warn ' + L.warn_h + 'h · crit ' + L.crit_h + 'h"><i class="' + c + '" data-w="' + w.toFixed(1) + '"></i><span class="tk w"></span><span class="tk c"></span></div>' +
      (sub ? '<span class="sm-sub" title="' + esc(sub) + '">' + esc(sub) + '</span>' : "");
  }
  function statusCell(r) {
    var s = String(r.status || "").toLowerCase() || (r.seen === "source" ? "?" : "idle");
    if (r.transferring) {
      return '<span class="sm-xs transferring" title="A transfer is running">transferring</span><div class="sm-pbar" title="running - size so far ' + esc(r.prog != null ? bytes(r.prog) : "not read") + '"><i></i></div>' +
        '<span class="sm-sub sm-num">' + (r.prog != null ? esc(bytes(r.prog)) + " so far" : "size not read") + '</span>';
    }
    return '<span class="sm-xs ' + esc(s.replace(/[^a-z_]/g, "")) + '" title="' + esc(s) + '">' + esc(s) + '</span>';
  }
  function renderTable() {
    thead();
    var list = rows().slice(), k = SORTS[S.sort] || SORTS.h;
    list.sort(function (a, b) {
      var x = k(a), y = k(b);
      if (x == null || y == null) { return x == null && y == null ? 0 : x == null ? 1 : -1; }
      return (x > y ? 1 : x < y ? -1 : 0) * S.dir;
    });
    var t = document.getElementById("sm-t");
    Array.prototype.forEach.call(t.querySelectorAll("tbody"), function (b) { b.remove(); });
    var h = "", ncols = COLS.length;
    list.forEach(function (r) {
      var why = r.why || "";
      var stateK = String(r.state || "").toLowerCase().replace(/-/g, "_");
      h += '<tbody data-id="' + esc(r.id) + '" data-edge="' + esc(r.edge) + '" data-st="' + esc(r.st) + '"><tr class="sm-main' + (why ? " has-why" : "") + '">' +
        '<td class="sm-c-health"><span class="sm-hb ' + esc(r.st) + '" title="' + esc(wordOf(r)) + (r.stale ? " · stale read" : "") + '"><span class="sm-dot ' + esc(r.st) + '"></span><span class="w">' + esc(wordOf(r)) + '</span></span>' +
        (r.stale ? '<span class="sm-sub" title="the read is stale">stale</span>' : "") + (r.seen === "source" ? '<span class="sm-pill src" title="listed by the source cluster only - its destination cluster is not read">source only</span>' : "") + '</td>' +
        '<td class="sm-c-type"><span class="sm-name" title="' + esc(r.kind + (r.type ? " · " + r.type : "") + (r.ptype ? " · policy type " + r.ptype : "")) + '">' + esc(r.kind) + '</span><span class="sm-sub">' + esc(r.type || r.ptype || "") + '</span></td>' +
        '<td class="sm-c-src">' + nameCell(r.src_vol, r.src_cluster, r.src_svm, r.src_site, r.src_vol ? volLink(r.src_cluster, r.src_svm, r.src_vol) : "") + '</td>' +
        '<td class="sm-c-dst">' + nameCell(r.dst_vol, r.dst_cluster, r.dst_svm, r.dst_site, r.dst_vol ? volLink(r.dst_cluster, r.dst_svm, r.dst_vol) : "") + '</td>' +
        '<td class="sm-c-state"><span class="sm-pill ' + esc(stateK) + '" title="' + esc(r.state || "state not read") + '">' + esc(r.state || "?") + '</span></td>' +
        '<td class="sm-c-status">' + statusCell(r) + '</td>' +
        '<td class="sm-c-last"><span class="sm-name sm-num" title="' + esc(r.last || "never") + '">' + esc(fmtTime(r.last)) + '</span><span class="sm-sub sm-num">' + esc(r.last_size != null ? bytes(r.last_size) : "size ?") + (r.last_type ? " · " + esc(r.last_type) : "") + '</span></td>' +
        '<td class="sm-c-time"><span class="sm-name sm-num" title="last transfer took ' + esc(dur(r.last_dur)) + '">' + esc(dur(r.last_dur)) + '</span><span class="sm-sub sm-num" title="total transfer time ' + esc(dur(r.total_secs)) + (r.total_bytes != null ? " · " + esc(bytes(r.total_bytes)) : "") + '">total ' + esc(dur(r.total_secs)) + '</span></td>' +
        '<td class="sm-c-lag">' + lagCell(r) + '</td>' +
        '<td class="sm-c-pol"><span class="sm-name" title="' + esc(r.policy || "policy not read") + '">' + esc(r.policy || "?") + '</span><span class="sm-sub" title="' + esc(r.sched ? "schedule " + r.sched : "no schedule read") + '">' + esc(r.sched || "—") + '</span></td>' +
        '</tr>' + (why ? '<tr class="sm-why ' + esc(r.st) + '"><td colspan="' + ncols + '">⚠ ' + esc(why) + '</td></tr>' : "") + '</tbody>';
    });
    if (!list.length) { h = '<tbody class="sm-empty"><tr><td colspan="' + ncols + '">' + (S.doc.rows.length ? "No relationships match these filters." : "No SnapMirror relationships were read.") + '</td></tr></tbody>'; }
    t.insertAdjacentHTML("beforeend", h);
    Array.prototype.forEach.call(t.querySelectorAll(".sm-lag i[data-w]"), function (i) { i.style.width = i.getAttribute("data-w") + "%"; });
    // every truncated name or sub-line carries its full text as a tooltip
    Array.prototype.forEach.call(t.querySelectorAll(".sm-name:not([title]), .sm-sub:not([title])"), function (el) { if (!el.querySelector("[title]")) { el.setAttribute("title", el.textContent.trim()); } });
    Array.prototype.forEach.call(t.querySelectorAll("tbody[data-edge]"), function (b) {
      b.addEventListener("mouseenter", function () { hlPair(b.getAttribute("data-edge"), b.getAttribute("data-id")); });
      b.addEventListener("mouseleave", function () { hlPair(null); });
    });
    document.getElementById("sm-count").textContent = list.length + " of " + S.doc.rows.length + " relationships";
    var foot = [];
    foot.push("<span>Lag limits: warn " + S.doc.limits.warn_h + " h · crit " + S.doc.limits.crit_h + " h · or over twice the schedule</span>");
    if (S.doc.counts.source_only) { foot.push("<span>" + S.doc.counts.source_only + " seen from the source only</span>"); }
    if (S.doc.capped) { foot.push('<span class="sm-lagv critical">List cut at ' + S.doc.max_rows + " relationships</span>"); }
    foot.push("<span>Read-only: this board is for information</span>");
    document.getElementById("sm-foot").innerHTML = foot.join("");
  }

  // ---------- map ----------
  var MAPG = {nodes: {}, w: 0, h: 0};
  function buildMap() {
    var svg = document.getElementById("sm-map");
    var bySite = {}, order = [];
    S.doc.clusters.forEach(function (c) { var s = c.site || "No site"; if (!bySite[s]) { bySite[s] = []; order.push(s); } bySite[s].push(c.name); });
    var hasUnknown = S.doc.edges.some(function (e) { return e.dst === "?" || e.src === "?"; });
    if (hasUnknown) { bySite["?"] = ["?"]; order.push("?"); }
    order.sort(function (a, b) { return (a === "?") - (b === "?") || (a === "No site") - (b === "No site") || a.localeCompare(b); });
    var nSites = order.length || 1, maxRows = 1;
    order.forEach(function (s) { maxRows = Math.max(maxRows, bySite[s].length); });
    var W = Math.max(640, Math.min(1240, nSites * 300)), colW = W / nSites, r = Math.min(78, colW * 0.36), rowH = 56, pad = 30;
    var H = pad + Math.min(maxRows, 4) * rowH + 16;
    var nodes = {}, s = "", gid = Math.random().toString(36).slice(2, 8);
    s += "<defs>" + ["ok", "warning", "critical", "unknown"].map(function (c) {
      var col = {ok: "#3f9b62", warning: "#d97706", critical: "#c0262d", unknown: "#566079"}[c];
      return '<marker id="sm-ar-' + c + '-' + gid + '" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5" markerHeight="5" orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" fill="' + col + '"/></marker>';
    }).join("") + "</defs>";
    order.forEach(function (site, i) {
      var x = i * colW + 8, list = bySite[site], n = list.length, perCol = Math.min(n, 4), cols = Math.ceil(n / 4);
      s += '<rect class="sm-site" x="' + x + '" y="6" width="' + (colW - 16) + '" height="' + (H - 12) + '" rx="10"/><text class="sm-site-l" x="' + (x + 10) + '" y="22">' + esc(site === "?" ? "Destination not read" : site === "No site" ? "Clusters" : "Site " + site) + " · " + n + '</text>';
      list.forEach(function (name, j) {
        var ci = Math.floor(j / 4), ri = j % 4, cx = x + (colW - 16) / (cols + 1) * (ci + 1), cy = pad + 20 + ri * rowH + (perCol < 4 ? (4 - perCol) * rowH / 2 : 0);
        nodes[name] = [cx, cy];
        var short = name.length > 16 ? name.slice(0, 15) + "…" : name;
        s += '<g class="sm-node' + (S.sys === name ? " sel" : "") + '" data-cl="' + esc(name) + '" tabindex="0" role="button" aria-label="Filter by ' + esc(name) + '"><title>' + esc(name === "?" ? "destination cluster not read" : name + " · click to filter the table") + '</title>' +
          '<rect x="' + (cx - r) + '" y="' + (cy - 19) + '" width="' + (r * 2) + '" height="38" rx="8"/><text x="' + cx + '" y="' + (cy - 2) + '" text-anchor="middle">' + esc(name === "?" ? "not read" : short) + '</text>' +
          '<text class="nsub" x="' + cx + '" y="' + (cy + 12) + '" text-anchor="middle">' + esc(name === "?" ? "destination" : (site === "No site" ? "cluster" : site)) + '</text></g>';
      });
    });
    var lines = "";
    S.doc.edges.forEach(function (e, idx) {
      var A = nodes[e.src] || nodes["?"], B = nodes[e.dst] || nodes["?"];
      if (!A || !B) { return; }
      var same = A === B;
      var dx = B[0] - A[0], dy = B[1] - A[1], L = Math.hypot(dx, dy) || 1, nx = -dy / L, ny = dx / L, off = same ? 60 : 28 * (L / 300 + .4) * ((idx % 2) ? -1 : 1);
      var cx = (A[0] + B[0]) / 2 + nx * off, cy = (A[1] + B[1]) / 2 + ny * off;
      if (same) { cx = A[0]; cy = A[1] - 60; }
      var clip = function (P, Q) { var ux = Q[0] - P[0], uy = Q[1] - P[1], f = Math.min((r + 3) / Math.abs(ux || 1e-9), 23 / Math.abs(uy || 1e-9)); return [P[0] + ux * f, P[1] + uy * f]; };
      var se = clip(A, [cx, cy]), ee = clip(B, [cx, cy]);
      var d = "M" + se[0].toFixed(1) + " " + se[1].toFixed(1) + " Q" + cx.toFixed(1) + " " + cy.toFixed(1) + " " + ee[0].toFixed(1) + " " + ee[1].toFixed(1);
      var mx = .25 * se[0] + .5 * cx + .25 * ee[0], my = .25 * se[1] + .5 * cy + .25 * ee[1];
      var txt = e.n + (e.critical ? " · " + e.critical + " failed" : e.warning ? " · " + e.warning + " warn" : e.unknown === e.n ? " · not read" : " · ok") + (e.transferring ? " · " + e.transferring + "⇄" : "");
      var tw = txt.length * 6.6 + 14;
      lines += '<g class="sm-lgrp" data-edge="' + esc(e.id) + '" tabindex="0" role="button" aria-label="' + esc(e.src + " to " + e.dst + ": " + txt) + '"><title>' + esc(e.src + " → " + e.dst + " · " + txt + " · click to pin the list") + '</title>' +
        '<path class="sm-ln ' + esc(e.worst) + '" d="' + d + '" marker-end="url(#sm-ar-' + esc(e.worst) + '-' + gid + ')"/>' + (e.transferring ? '<path class="sm-flow" d="' + d + '"/>' : "") + '<path class="sm-ln-hit" d="' + d + '"/>' +
        '<g class="sm-lbl ' + esc(e.worst) + '"><rect x="' + (mx - tw / 2).toFixed(1) + '" y="' + (my - 10).toFixed(1) + '" width="' + tw.toFixed(1) + '" height="20" rx="10"/><text x="' + mx.toFixed(1) + '" y="' + (my + 4).toFixed(1) + '" text-anchor="middle">' + esc(txt) + '</text></g></g>';
    });
    svg.setAttribute("viewBox", "0 0 " + W + " " + H);
    svg.innerHTML = s + lines;
    MAPG = {nodes: nodes, w: W, h: H};
    Array.prototype.forEach.call(svg.querySelectorAll(".sm-lgrp"), function (g) {
      g.addEventListener("mouseenter", function () { hlPair(g.getAttribute("data-edge")); showPop(g); });
      g.addEventListener("mouseleave", function () { if (!S.pinned) { hidePop(); hlPair(null); } });
      g.addEventListener("click", function () { S.pinned = true; showPop(g); hlPair(g.getAttribute("data-edge")); });
    });
    Array.prototype.forEach.call(svg.querySelectorAll(".sm-node"), function (g) {
      var act = function () { var c = g.getAttribute("data-cl"); if (c === "?") { return; } S.sys = S.sys === c ? "all" : c; render(); };
      g.addEventListener("click", act);
      g.addEventListener("keydown", function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); act(); } });
    });
    renderMapState();
  }
  function renderMapState() {
    var vis = rows(), tot = S.doc.rows.length;
    var m = document.getElementById("sm-mstat");
    var sites = {}; S.doc.clusters.forEach(function (c) { if (c.site) { sites[c.site] = 1; } });
    m.innerHTML = '<div title="clusters with relationships">Clusters<b>' + S.doc.clusters.length + '</b></div><div title="sites by the wall\'s site pattern">Sites<b>' + Object.keys(sites).length + '</b></div>' +
      '<div title="source → destination lines">Lines<b>' + S.doc.edges.length + '</b></div>';
    document.getElementById("sm-scope").textContent = (S.doc.source === "live" ? "Live from ONTAP (" + S.doc.reads.filter(function (x) { return x.source === "live" && x.state === "ok"; }).length + " clusters)" :
      S.doc.source === "report_db" ? "From the report database (no live ONTAP source)" : "No source read") + " · " + tot + " relationships · showing " + vis.length + (S.sys !== "all" ? " · system " + S.sys : "");
  }
  function hlPair(edge, id) {
    var svg = document.getElementById("sm-map");
    svg.classList.toggle("dim", !!edge);
    Array.prototype.forEach.call(svg.querySelectorAll(".sm-lgrp"), function (g) { g.classList.toggle("hl", g.getAttribute("data-edge") === edge); });
    Array.prototype.forEach.call(document.querySelectorAll("#sm-t tbody[data-edge]"), function (b) {
      b.classList.toggle("hl", !!edge && b.getAttribute("data-edge") === edge && (id == null || b.getAttribute("data-id") === id));
    });
  }
  function showPop(g) {
    var edge = g.getAttribute("data-edge"), list = S.doc.rows.filter(function (r) { return r.edge === edge; });
    var pop = document.getElementById("sm-pop"), box = document.querySelector(".sm-mapbox").getBoundingClientRect(), lb = g.querySelector(".sm-lbl").getBoundingClientRect();
    var e = S.doc.edges.filter(function (x) { return x.id === edge; })[0] || {worst: "unknown", src: "?", dst: "?"};
    pop.innerHTML = '<div class="sm-pop-hd"><span class="sm-dot ' + esc(e.worst) + '"></span><span class="t" title="' + esc(e.src + " → " + e.dst) + '">' + esc(e.src) + ' → ' + esc(e.dst) + ' <span class="sm-sub">(' + list.length + ')</span></span><button type="button" class="x" title="Close">×</button></div><ul>' +
      list.slice(0, 200).map(function (r) {
        return '<li><span class="sm-dot ' + esc(r.st) + '"></span><span><span class="sm-name" title="' + esc(r.src + " → " + r.dst) + '">' + esc(r.src_vol || r.src) + ' → ' + esc(r.dst_vol || r.dst) + '</span>' +
          '<span class="m">' + esc(r.state || "state ?") + ' · ' + esc(r.transferring ? "transferring" : (r.status || "idle")) + ' · lag ' + esc(dur(r.lag)) + '</span></span>' +
          (r.dst_vol ? '<a class="sm-pill src" href="' + esc(volLink(r.dst_cluster, r.dst_svm, r.dst_vol)) + '" title="Open the destination volume on the VI &amp; NetApp page (information)">Volume ↗</a>' : "<span></span>") + '</li>';
      }).join("") + (list.length > 200 ? '<li><span></span><span class="m">… ' + (list.length - 200) + " more: filter the table by this system</span><span></span></li>" : "") +
      '</ul><div class="ft">' + (S.pinned ? "Pinned · × to close" : "Click the line to pin this list") + '</div>';
    pop.hidden = false;
    var x = lb.left - box.left + lb.width / 2 - 190, y = lb.bottom - box.top + 6;
    x = Math.max(4, Math.min(x, box.width - pop.offsetWidth - 4));
    if (y + pop.offsetHeight > box.height + 140) { y = Math.max(4, lb.top - box.top - pop.offsetHeight - 6); }
    pop.style.left = x + "px"; pop.style.top = y + "px";
  }
  function hidePop() { document.getElementById("sm-pop").hidden = true; }

  // ---------- freshness ----------
  function renderLive() {
    var el = document.getElementById("sm-live"), t = document.getElementById("sm-live-t");
    var live = S.doc.reads.filter(function (x) { return x.source === "live"; }), db = S.doc.reads.filter(function (x) { return x.source === "report_db"; })[0];
    var okLive = live.filter(function (x) { return x.state === "ok"; });
    var cls = "sm-live", txt;
    if (okLive.length) {
      var newest = okLive.reduce(function (a, b) { return (a.age_s == null || (b.age_s != null && b.age_s < a.age_s)) ? b : a; });
      var stale = okLive.some(function (x) { return x.fresh === "stale"; });
      cls += stale ? " stale" : "";
      txt = (stale ? "STALE" : "LIVE") + " · read " + fmtTime(newest.at) + " · " + ago(newest.age_s) + (live.length > okLive.length ? " · " + (live.length - okLive.length) + " cluster(s) not read" : "");
    } else if (db && db.state === "ok") {
      cls += " db";
      txt = "REPORT DB · run " + fmtTime(db.at) + " · " + ago(db.age_s) + (live.length ? " · live ONTAP not read" : "");
    } else {
      cls += " bad";
      txt = "NOT READ" + (live.length ? " · " + live.length + " ONTAP source(s) failed" : "") + (db ? " · " + (db.why || "no report DB run") : "");
    }
    el.className = cls;
    t.textContent = txt + " · next " + S.left + " s";
    var d = document.getElementById("sm-reads"), ul = d.querySelector("ul"), sm = d.querySelector("summary");
    var errs = S.doc.errors || [];
    sm.textContent = "Sources: " + S.doc.reads.length + " read" + (errs.length ? " · " + errs.length + " note(s)" : "") + " · details";
    ul.innerHTML = S.doc.reads.map(function (x) {
      return "<li><b>" + esc(x.name) + "</b> · " + esc(x.state) + (x.at ? " · " + esc(fmtTime(x.at)) + " (" + esc(ago(x.age_s)) + ")" : "") + (x.fresh === "stale" ? " · stale" : "") + (x.rows_added != null ? " · " + x.rows_added + " row(s) only here" : "") + (x.why ? " · " + esc(x.why) : "") + "</li>";
    }).join("") + errs.map(function (e) { return '<li class="sm-lagv warning">' + esc(e) + "</li>"; }).join("");
  }

  function render() {
    fillSelects();
    renderTiles();
    buildMap();
    renderTable();
    renderLive();
  }

  // ---------- load + refresh ----------
  var timer = null;
  function load() {
    return fetch(SRC, {credentials: "same-origin", cache: "no-store"}).then(function (r) {
      if (!r.ok) { throw new Error("HTTP " + r.status); }
      return r.json();
    }).then(function (doc) {
      if (!doc || !Array.isArray(doc.rows)) { throw new Error("odd answer"); }
      var first = !S.doc;
      S.doc = doc;
      S.left = REFRESH;
      if (first) { shell(); }
      var popWasOpen = S.pinned;
      render();
      if (popWasOpen) { hidePop(); S.pinned = false; }
    }).catch(function (e) {
      var w = document.getElementById("sm-wait");
      if (w) { w.className = "note bad"; w.textContent = "SA-OPS-04: the SnapMirror page could not read " + SRC + " (" + (e && e.message ? e.message : "no answer") + "). Cause: the portal did not answer or you are not allowed. See docs/SITE_PORTAL.md#sa-ops-04"; }
      var t = document.getElementById("sm-live-t");
      if (t) { t.textContent = "NOT READ · " + (e && e.message ? e.message : "no answer") + " · retry in " + S.left + " s"; document.getElementById("sm-live").className = "sm-live bad"; }
    });
  }
  function tick() {
    S.left -= 1;
    if (S.left <= 0) { S.left = REFRESH; load(); return; }
    var t = document.getElementById("sm-live-t");
    if (t && S.doc) { t.textContent = t.textContent.replace(/next \d+ s$/, "next " + S.left + " s"); }
  }
  load().then(function () { if (!TEST) { timer = setInterval(tick, 1000); } });
  window.__smState = S;
})();
