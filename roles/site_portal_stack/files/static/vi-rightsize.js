/* VI & NetApp Right-sizing tab.
   Variant B (lanes by next step) with Variant C's fleet map under the lanes, plus a view switch
   for Lanes (default) / Map / Table (Variant A columns). Reads /api/ops/rightsize live from the
   report database table vm_rightsize_result. Strict CSP: pure DOM/SVG APIs, zero innerHTML. */
(function () {
  "use strict";

  var KIT = window.OpsKit || null;
  var DOT_LIMIT = 300;
  var NS = "http://www.w3.org/2000/svg";
  var LS_VIEW = "sa.virs.view";
  var VIEWS = [
    {k: "lanes", label: "Lanes"},
    {k: "map", label: "Map"},
    {k: "table", label: "Table"}
  ];
  var LANES = [
    {k: "back", label: "Give back", sev: "info", mark: "\u25BC",
     doing: "Too big and nothing in the way: tick rows to copy ticket text, most freed first."},
    {k: "add", label: "Add", sev: "warn", mark: "\u25B2",
     doing: "Too small. Check that the cluster has room."},
    {k: "check", label: "Check first", sev: "warn", mark: "!",
     doing: "Something is in the way: a CPU limit, memory taken back, vCPUs to add while waiting for CPU, or check in guest."},
    {k: "held", label: "Held by Aria", sev: "maint", mark: "\u25CC",
     doing: "Looks too big, but history includes Aria Operations days (no ready, ballooning or swap there), so no cuts yet."},
    {k: "wait", label: "Waiting for history", sev: "notread", mark: "\u25CB",
     doing: "Each VM is sized once it has enough days of history."},
    {k: "none", label: "No action", sev: "ok", mark: "\u2713",
     doing: "About right."}
  ];
  var LBY = Object.create(null);
  LANES.forEach(function (l) { LBY[l.k] = l; });
  var VERDICT_META = {
    "Too small": {sev: "warn", mark: "\u25B2", cls: "small"},
    "Limited": {sev: "warn", mark: "\u25A0", cls: "limited"},
    "Too big": {sev: "info", mark: "\u25BC", cls: "big"},
    "About right": {sev: "ok", mark: "\u2713", cls: "right"},
    "Not enough history": {sev: "notread", mark: "\u25CB", cls: "short"}
  };
  var REASON_ORDER = ["CPU limit", "Taken back", "Waits for CPU", "Check guest", "Check first"];
  var REASON_HEAD = {
    "CPU limit": "Held back by a CPU limit - check the limit first",
    "Taken back": "Memory taken back by the host - check the host",
    "Waits for CPU": "Waits for a physical CPU - check the host",
    "Check first": "Check first",
    "Check guest": "Check in the guest - little active, most consumed"
  };

  function lsGet(k) {
    if (KIT && KIT.lsGet) return KIT.lsGet(k);
    try { return localStorage.getItem(k); } catch (e) { return null; }
  }
  function lsSet(k, v) {
    if (KIT && KIT.lsSet) { KIT.lsSet(k, v); return; }
    try { localStorage.setItem(k, v); } catch (e) {}
  }
  function readView() {
    var v = lsGet(LS_VIEW);
    return (v === "lanes" || v === "map" || v === "table") ? v : "lanes";
  }
  function E(tag, cls, kids, attrs) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (attrs) {
      Object.keys(attrs).forEach(function (k) {
        var v = attrs[k];
        if (k === "text") { if (v !== null && v !== undefined) n.textContent = String(v); }
        else if (k === "on" && v) Object.keys(v).forEach(function (ev) { n.addEventListener(ev, v[ev]); });
        else if (k === "checked") n.checked = !!v;
        else if (k === "selected") n.selected = !!v;
        else if (k === "value" && (tag === "input" || tag === "select" || tag === "textarea")) n.value = v == null ? "" : String(v);
        else if (v !== null && v !== undefined && v !== false) n.setAttribute(k, v === true ? "" : String(v));
      });
    }
    function appendKid(parent, c) {
      if (c === null || c === undefined || c === false) return;
      if (Array.isArray(c)) { c.forEach(function (x) { appendKid(parent, x); }); return; }
      parent.appendChild(typeof c === "string" || typeof c === "number" ? document.createTextNode(String(c)) : c);
    }
    appendKid(n, kids);
    return n;
  }
  function S(tag, attrs, kids) {
    var n = document.createElementNS(NS, tag);
    if (attrs) Object.keys(attrs).forEach(function (k) {
      if (attrs[k] !== null && attrs[k] !== undefined && attrs[k] !== false) n.setAttribute(k, String(attrs[k]));
    });
    (kids || []).forEach(function (c) { if (c) n.appendChild(c); });
    return n;
  }
  function clear(n) { while (n && n.firstChild) n.removeChild(n.firstChild); return n; }
  function isNum(v) { return typeof v === "number" && isFinite(v); }
  function fmtN(v) { return isNum(v) ? String(v).replace(/\B(?=(\d{3})+(?!\d))/g, ",") : "\u2014"; }
  function fmtPct(v) { return isNum(v) ? ((v >= 10 ? Math.round(v) : Math.round(v * 10) / 10) + " %") : "\u2014"; }
  function fmtGb(v) { return isNum(v) ? ((Math.round(v * 10) / 10) + " GB") : "\u2014"; }
  function fmtMb(v) {
    if (!isNum(v)) return "\u2014";
    return v >= 1024 ? ((Math.round(v / 102.4) / 10) + " GB") : (Math.round(v) + " MB");
  }
  function fmtPlural(n, one, many) { return fmtN(n) + " " + (n === 1 ? one : (many || one + "s")); }
  function narrow() { return window.innerWidth < 1000; }

  var ST = {
    src: "",
    api: null,
    pane: null,
    data: null,
    loading: false,
    refreshPending: false,
    loaded: false,
    err: "",
    view: readView(),
    lane: "back",
    cluster: "all",
    source: "all",
    conf: "all",
    verdict: "change",
    q: "",
    sort: "most",
    tblSort: "",
    tblDir: 1,
    site: "ALL",
    shown: 30,
    moreCluster: Object.create(null),
    foldCluster: Object.create(null),
    openRows: Object.create(null),
    ticks: Object.create(null),
    pickedIds: null,
    pickedBefore: null,
    pendingVm: "",
    copyFallback: ""
  };
  var mapHandle = null;
  var bulkEl = null;
  var vmFetchSeq = 0;
  var lastNarrow = narrow();

  function readJson(r) {
    if (typeof window.portalResponseJson === "function") return window.portalResponseJson(r);
    return r.text().then(function (txt) { return txt && txt.trim() ? JSON.parse(txt) : {}; });
  }
  function toast(msg) {
    if (ST.api && typeof ST.api.toast === "function") ST.api.toast(msg);
  }
  function notifyTab() {
    if (document.dispatchEvent && typeof CustomEvent === "function") {
      document.dispatchEvent(new CustomEvent("vi-rightsize-updated"));
    }
  }
  function inSite(o) {
    if (ST.site === "ALL") return true;
    if (ST.site === "NONE") return !o.site;
    return o.site === ST.site;
  }
  function baseVms() {
    var vms = (ST.data && Array.isArray(ST.data.vms)) ? ST.data.vms : [];
    return vms.filter(function (o) { return inSite(o); });
  }
  function activeVms() {
    return baseVms().filter(function (o) { return !o.ignored; });
  }
  function byId(id) {
    var vms = (ST.data && Array.isArray(ST.data.vms)) ? ST.data.vms : [];
    for (var i = 0; i < vms.length; i++) if (vms[i].id === id) return vms[i];
    return null;
  }
  function calcTotals(list) {
    var t = {checked: 0, ignored: 0, back: 0, add: 0, check: 0, held: 0, wait: 0, none: 0,
             big: 0, small: 0, limited: 0, right: 0, short: 0,
             vcpuBack: 0, gbBack: 0, vcpuAdd: 0, gbAdd: 0, vcpuHeld: 0, gbHeld: 0, toAct: 0};
    list.forEach(function (o) {
      if (o.ignored) { t.ignored++; return; }
      t.checked++;
      if (t[o.lane] !== undefined) t[o.lane]++;
      if (o.lane === "back" || o.lane === "add" || o.lane === "check") t.toAct++;
      if (o.verdict === "Too big") t.big++;
      else if (o.verdict === "Too small") t.small++;
      else if (o.verdict === "Limited") t.limited++;
      else if (o.verdict === "Not enough history") t.short++;
      else t.right++;
      if (o.cpu.change === "down") t.vcpuBack += Math.max(0, o.cpu.now - o.cpu.sug);
      else if (o.cpu.change === "up") t.vcpuAdd += Math.max(0, o.cpu.sug - o.cpu.now);
      if (o.mem.change === "down") t.gbBack += Math.max(0, o.mem.now - o.mem.sug);
      else if (o.mem.change === "up") t.gbAdd += Math.max(0, o.mem.sug - o.mem.now);
      if (o.lane === "held") {
        if (isNum(o.cpu.held)) t.vcpuHeld += Math.max(0, o.cpu.now - o.cpu.held);
        if (isNum(o.mem.held)) t.gbHeld += Math.max(0, o.mem.now - o.mem.held);
      }
    });
    t.gbBack = Math.round(t.gbBack * 10) / 10;
    t.gbAdd = Math.round(t.gbAdd * 10) / 10;
    t.gbHeld = Math.round(t.gbHeld * 10) / 10;
    return t;
  }
  function reasonOf(o) {
    return REASON_ORDER.indexOf(o.lane_reason) >= 0 ? o.lane_reason : "Check first";
  }
  function clusterKey(o) {
    return JSON.stringify([o.vcenter || o.vc, o.vcenter ? o.cluster || "(no cluster)" : o.name]);
  }
  function clusterLabel(o) {
    return (o.vcenter ? o.cluster || "(no cluster)" : o.name) + " · " + (o.vcenter || o.vc);
  }
  function staleCue(o) {
    return o.stale ? E("span", "rs-stale", "Stale · from " + o.run_text) : null;
  }
  function gainOf(o) {
    var dCpu = Math.abs(o.cpu.now - o.cpu.sug) * 4;
    var dMem = Math.abs(o.mem.now - o.mem.sug);
    var hCpu = isNum(o.cpu.held) ? Math.max(0, o.cpu.now - o.cpu.held) * 4 : 0;
    var hMem = isNum(o.mem.held) ? Math.max(0, o.mem.now - o.mem.held) : 0;
    return dCpu + dMem + hCpu + hMem;
  }
  function confRank(c) { return {High: 0, Medium: 1, Low: 2}[c] !== undefined ? {High: 0, Medium: 1, Low: 2}[c] : 3; }
  function verdictRank(v) { return {"Too small": 0, "Limited": 1, "Too big": 2, "About right": 3, "Not enough history": 4}[v] !== undefined ? {"Too small": 0, "Limited": 1, "Too big": 2, "About right": 3, "Not enough history": 4}[v] : 5; }
  function matchQuery(o, q) {
    if (!q || !q.trim()) return true;
    var words = q.trim().toLowerCase().split(/\s+/);
    var hay = [o.name, o.cluster, o.svc, o.host, o.source_label, o.os].join(" ").toLowerCase();
    return words.every(function (w) { return hay.indexOf(w) >= 0; });
  }
  function laneRows(laneKey) {
    var list = activeVms().filter(function (o) {
      if (o.lane !== laneKey) return false;
      if (ST.cluster !== "all" && clusterKey(o) !== ST.cluster) return false;
      if (ST.source !== "all" && o.source !== ST.source) return false;
      if (ST.conf !== "all" && o.confidence !== ST.conf) return false;
      if (!matchQuery(o, ST.q)) return false;
      return true;
    });
    list.sort(ST.sort === "name" ? function (a, b) { return a.name.localeCompare(b.name); }
      : ST.sort === "sure" ? function (a, b) { return confRank(a.confidence) - confRank(b.confidence) || gainOf(b) - gainOf(a); }
        : function (a, b) { return gainOf(b) - gainOf(a) || a.name.localeCompare(b.name); });
    if (laneKey === "check") list.sort(function (a, b) {
      return REASON_ORDER.indexOf(reasonOf(a)) - REASON_ORDER.indexOf(reasonOf(b));
    });
    return list;
  }
  function filteredVms() {
    var list = activeVms().filter(function (o) {
      if (ST.pickedIds && !ST.pickedIds[o.id]) return false;
      if (ST.cluster !== "all" && clusterKey(o) !== ST.cluster) return false;
      if (ST.source !== "all" && o.source !== ST.source) return false;
      if (ST.conf !== "all" && o.confidence !== ST.conf) return false;
      if (ST.verdict === "change") {
        if (!(o.verdict === "Too big" || o.verdict === "Too small" || o.verdict === "Limited")) return false;
      } else if (ST.verdict === "held") {
        if (o.lane !== "held") return false;
      } else if (ST.verdict !== "all") {
        if (o.verdict !== ST.verdict) return false;
      }
      if (!matchQuery(o, ST.q)) return false;
      return true;
    });
    if (!ST.tblSort) {
      list.sort(function (a, b) {
        return verdictRank(a.verdict) - verdictRank(b.verdict) || confRank(a.confidence) - confRank(b.confidence) || gainOf(b) - gainOf(a) || a.name.localeCompare(b.name);
      });
      return list;
    }
    var col = ST.tblSort;
    var val = function (o) {
      if (col === "name") return o.name.toLowerCase();
      if (col === "vcpu") return o.cpu.sug;
      if (col === "mem") return o.mem.sug;
      if (col === "cpu_p95") return o.cpu_p95;
      if (col === "mem_p95") return o.mem_p95;
      if (col === "src") return o.source_label;
      if (col === "conf") return o.confidence ? confRank(o.confidence) : null;
      return verdictRank(o.verdict);
    };
    list.sort(function (a, b) {
      var x = val(a), y = val(b);
      if ((x === null || x === undefined) !== (y === null || y === undefined)) return (x === null || x === undefined) ? 1 : -1;
      if (x === y) return a.name.localeCompare(b.name);
      return ST.tblDir * (x < y ? -1 : 1);
    });
    return list;
  }

  /* ---------- small chips & arrows ---------- */
  function verdictChip(o) {
    var m = VERDICT_META[o.verdict] || {sev: "notread", mark: "?", cls: "other"};
    return E("span", "gl-chip xs s-" + m.sev + " rs-chip", [E("i", "gl-mark", m.mark, {"aria-hidden": "true"}), o.verdict]);
  }
  function confChip(o) {
    if (!o.confidence) return E("span", "rs-muted", "\u2014");
    var tip = o.doubts && o.doubts.length ? ("Doubts: " + o.doubts.join("; ")) : "No doubts";
    return E("span", "rs-conf rs-conf-" + o.confidence.toLowerCase(), o.confidence, {title: tip});
  }
  function sizeArrow(part, unit) {
    unit = unit || "";
    if (!part.change) return E("span", "rs-size num", String(part.now) + unit);
    return E("span", "rs-size num rs-" + part.change, [
      String(part.now),
      E("span", "rs-arr", " \u2192 ", {"aria-hidden": "true"}),
      E("b", null, String(part.sug) + unit)
    ], {title: part.now + unit + " now, " + part.sug + unit + " suggested"});
  }
  function heldArrow(o) {
    var bits = [];
    if (isNum(o.cpu.held) && o.cpu.held !== o.cpu.now) {
      bits.push(E("span", "rs-size num rs-held", [String(o.cpu.now), E("span", "rs-arr", " \u21E2 ", {"aria-hidden": "true"}), E("b", null, o.cpu.held + " vCPU")],
        {title: "Would be " + o.cpu.held + " vCPU - held (Aria Operations history)"}));
    } else bits.push(sizeArrow(o.cpu, " vCPU"));
    if (isNum(o.mem.held) && o.mem.held !== o.mem.now) {
      bits.push(E("span", "rs-size num rs-held", [String(o.mem.now), E("span", "rs-arr", " \u21E2 ", {"aria-hidden": "true"}), E("b", null, o.mem.held + " GB")],
        {title: "Would be " + o.mem.held + " GB - held (Aria Operations history)"}));
    } else bits.push(sizeArrow(o.mem, " GB"));
    return bits;
  }
  function srcChip(o, withDays) {
    var cls = "rs-src rs-src-" + (o.source || "none");
    return E("span", cls, withDays ? (o.source_detail || o.source_label || "No history") : (o.source_label || "No history"),
      {title: o.source_detail || o.source_label || "No history"});
  }
  function flagChips(o) {
    var out = [];
    if (o.lane === "held") out.push(E("span", "gl-chip xs s-maint rs-flag", "Cut held: Aria"));
    if (o.watch && o.watch.length) out.push(E("span", "gl-chip xs s-none rs-flag", "Watch: " + o.watch.join(" + ")));
    if (o.taken_back) out.push(E("span", "gl-chip xs s-warn rs-flag", "Memory taken back"));
    if (o.check_guest) out.push(E("span", "gl-chip xs s-none rs-flag", "Check in the guest"));
    if (isNum(o.ready_p95) && o.rules && o.ready_p95 >= o.rules.ready_warn) {
      out.push(E("span", "gl-chip xs s-warn rs-flag", "CPU ready " + fmtPct(o.ready_p95)));
    }
    return out;
  }

  /* ---------- ticket text copy ---------- */
  function ticketLine(o) {
    var cpuStr = o.cpu.change ? (o.cpu.now + " -> " + o.cpu.sug + " vCPU") : (o.cpu.now + " vCPU");
    var memStr = o.mem.change ? (o.mem.now + " -> " + o.mem.sug + " GB") : (o.mem.now + " GB");
    if (o.lane === "held") {
      if (isNum(o.cpu.held)) cpuStr = o.cpu.now + " vCPU (held, would be " + o.cpu.held + ")";
      if (isNum(o.mem.held)) memStr = o.mem.now + " GB (held, would be " + o.mem.held + ")";
    }
    var p95 = "CPU p95 " + fmtPct(o.cpu_p95) + ", Mem p95 " + fmtPct(o.mem_p95);
    var src = o.source_detail || o.source_label || "No history";
    var reason = o.reason || (o.why && o.why[0]) || "";
    if (o.lane === "check") reason = [reasonOf(o), reason].filter(Boolean).join(" - ");
    var conf = o.confidence ? (" [" + o.confidence + "]") : "";
    return "- " + o.name + " (" + clusterLabel(o) + "): " + o.verdict + conf + " | " + cpuStr + ", " + memStr + " | " + p95 + " | " + src + (reason ? " | " + reason : "") + (o.stale ? " | Stale · from " : " | from ") + o.run_text;
  }
  function buildTicketText(list) {
    var header = "VM right-sizing (" + list.length + " VM" + (list.length === 1 ? "" : "s") + ")";
    return [header, ""].concat(list.map(ticketLine)).join("\n");
  }
  function copyText(text, label) {
    ST.copyFallback = "";
    function fallback() {
      var ok = false;
      try {
        var ta = E("textarea", "rs-copy-tmp", null, {value: text, "aria-label": "Ticket text"});
        ta.value = text;
        document.body.appendChild(ta);
        ta.select();
        ok = document.execCommand && document.execCommand("copy");
        document.body.removeChild(ta);
      } catch (e) { ok = false; }
      if (ok) {
        toast("Copied ticket text for " + label);
      } else {
        ST.copyFallback = text;
        toast("Clipboard unavailable - copy from the box below");
        redraw();
      }
    }
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      navigator.clipboard.writeText(text).then(function () {
        toast("Copied ticket text for " + label);
      }, fallback);
    } else {
      fallback();
    }
  }

  /* ---------- single-axis bar in row detail ---------- */
  function metricBar(label, pct, target, high, unit) {
    var W = 280, H = 40, L = 4, R = 4, pw = W - L - R;
    var x = function (v) { return L + Math.max(0, Math.min(100, v)) / 100 * pw; };
    var svg = S("svg", {viewBox: "0 0 " + W + " " + H, class: "rs-mbar", role: "img",
      "aria-label": label + " " + (isNum(pct) ? fmtPct(pct) : "no reading")});
    svg.appendChild(S("rect", {x: L, y: 14, width: pw, height: 12, rx: 4, class: "rs-mbar-trk"}));
    if (isNum(pct)) {
      var cls = (isNum(high) && pct >= high) ? "rs-mbar-fill over" : (isNum(target) && pct >= target ? "rs-mbar-fill near" : "rs-mbar-fill");
      svg.appendChild(S("rect", {x: L, y: 14, width: Math.max(2, x(pct) - L), height: 12, rx: 4, class: cls}));
    }
    if (isNum(target)) {
      svg.appendChild(S("line", {x1: x(target), x2: x(target), y1: 10, y2: 28, class: "rs-mbar-lim target"}));
      var t1 = S("text", {x: x(target), y: 9, "text-anchor": "middle", class: "rs-mbar-lbl target"});
      t1.textContent = target + (unit || "%");
      svg.appendChild(t1);
    }
    if (isNum(high)) {
      svg.appendChild(S("line", {x1: x(high), x2: x(high), y1: 10, y2: 28, class: "rs-mbar-lim grow"}));
      var t2 = S("text", {x: x(high), y: 38, "text-anchor": "middle", class: "rs-mbar-lbl grow"});
      t2.textContent = high + "% grow";
      svg.appendChild(t2);
    }
    var zero = S("text", {x: L, y: 38, "text-anchor": "start", class: "rs-mbar-lbl muted"});
    zero.textContent = "0";
    svg.appendChild(zero);
    return svg;
  }

  /* ---------- in-place row detail ---------- */
  function detailBox(o) {
    var rules = o.rules || {};
    var answer;
    if (o.verdict === "Not enough history") {
      answer = o.reason || "Not enough history.";
    } else if (o.lane === "check") {
      answer = REASON_HEAD[reasonOf(o)] + ".";
    } else if (o.verdict === "Too big" || o.verdict === "Too small") {
      var add = [], back = [];
      if (o.cpu.change === "up") add.push((o.cpu.sug - o.cpu.now) + " vCPU");
      if (o.cpu.change === "down") back.push((o.cpu.now - o.cpu.sug) + " vCPU");
      if (o.mem.change === "up") add.push((Math.round((o.mem.sug - o.mem.now) * 10) / 10) + " GB memory");
      if (o.mem.change === "down") back.push((Math.round((o.mem.now - o.mem.sug) * 10) / 10) + " GB memory");
      answer = [add.length ? "Add " + add.join(" and ") : "", back.length ? (add.length ? "give back " : "Give back ") + back.join(" and ") : ""].filter(Boolean).join(", ") +
        (o.confidence ? " - " + o.confidence + " confidence." : ".");
    } else if (o.lane === "held") {
      answer = "Looks too big, but cuts are held because history includes Aria Operations days.";
    } else {
      answer = "Size fits its use. Nothing to do.";
    }
    var acts = E("div", "rs-d-acts");
    acts.appendChild(E("button", "gl-btn sm", "Copy ticket text", {
      type: "button",
      title: "Copy ticket text for " + o.name,
      on: {click: function (ev) { ev.stopPropagation(); copyText(buildTicketText([o]), o.name); }}
    }));
    if ((o.limited || o.lane === "check") && o.host_id) {
      acts.appendChild(E("a", "gl-btn sm ghost", ["Check host " + (o.host_short || ""), E("span", "gl-chev", " \u203A", {"aria-hidden": "true"})],
        {href: "#vmware/host/" + encodeURIComponent(o.host_id), title: "Open the host sheet in VMware tab"}));
    }

    var cpuCard = E("section", "rs-card", [
      E("div", "rs-card-h", [E("h4", null, "CPU"), sizeArrow(o.cpu, " vCPU")]),
      E("dl", "rs-stats", [
        E("div", null, [E("dt", null, "p95 CPU"), E("dd", "num", fmtPct(o.cpu_p95))]),
        E("div", null, [E("dt", null, "Busiest"), E("dd", "num", fmtPct(o.cpu_peak))]),
        E("div", null, [E("dt", null, "CPU ready p95"), E("dd", "num", isNum(o.ready_p95) ? fmtPct(o.ready_p95) : (o.source === "aria" ? "not in Aria" : "\u2014"))])
      ]),
      metricBar("CPU p95", o.cpu_p95, rules.cpu_target, rules.cpu_high, "% target"),
      E("p", "rs-cap", isNum(o.cpu_limit_mhz) ? ("CPU limit: " + fmtN(o.cpu_limit_mhz) + " MHz") : "No CPU limit set.")
    ]);
    var memCard = E("section", "rs-card", [
      E("div", "rs-card-h", [E("h4", null, "Memory"), sizeArrow(o.mem, " GB")]),
      E("dl", "rs-stats", [
        E("div", null, [E("dt", null, "Active p95"), E("dd", "num", fmtPct(o.mem_p95))]),
        E("div", null, [E("dt", null, "Consumed p95"), E("dd", "num", fmtGb(o.consumed_gb_p95))]),
        E("div", null, [E("dt", null, "Balloon / Swap"), E("dd", "num",
          isNum(o.balloon_mb_max) ? (fmtMb(o.balloon_mb_max) + " / " + (isNum(o.swapped_mb_max) ? fmtMb(o.swapped_mb_max) : "\u2014"))
            : (o.source === "aria" ? "not in Aria" : "\u2014"))])
      ]),
      metricBar("Active memory p95", o.mem_p95, null, rules.mem_high, "%"),
      E("p", "rs-cap", "Memory is the less certain part: check databases and Java apps first.")
    ]);

    var whyLines = [].concat(o.why || [], o.notes || []);
    if (!whyLines.length && o.reason) whyLines.push(o.reason);
    if (isNum(rules.ready_warn)) {
      whyLines.unshift("CPU ready warning at " + rules.ready_warn + " %. Growth needs " + rules.grow_days +
        " busy days. Minimum history is " + rules.min_days + " days.");
    }

    return E("div", "rs-detail", [
      E("div", "rs-d-head", [E("p", "rs-d-answer", answer), acts]),
      E("div", "rs-cards", [cpuCard, memCard]),
      E("div", "rs-d-foot", [
        E("div", "rs-d-src", [
          E("b", null, "History "),
          srcChip(o, true),
          o.history_since ? E("span", "rs-muted", " since " + o.history_since) : null
        ]),
        (o.doubts && o.doubts.length) ? E("div", "rs-d-doubts", [E("b", null, "Doubts "), o.doubts.join("; ")]) : null,
        whyLines.length ? E("ul", "rs-why", whyLines.slice(0, 6).map(function (w) { return E("li", null, w); })) : null
      ])
    ]);
  }

  /* ---------- fleet map (Variant C: CPU p95 vs Memory p95, one axis pair) ---------- */
  function markerKey(o) { return o.lane === "held" ? "held" : (VERDICT_META[o.verdict] ? VERDICT_META[o.verdict].cls : "right"); }
  function markerLabel(k) {
    return {big: "Too big", small: "Too small", limited: "Limited", right: "About right", held: "Held by Aria", short: "Not enough history"}[k] || k;
  }
  function glyph(key) {
    var g = S("g", {class: "rsc-glyph rsc-" + key});
    if (key === "held") {
      g.appendChild(S("circle", {r: 4, class: "rsc-halo"}));
      g.appendChild(S("circle", {r: 4, class: "rsc-ring"}));
    } else if (key === "right") {
      g.appendChild(S("circle", {r: 3.3}));
    } else {
      var paths = {
        big: "M-5 -3.8 H5 L0 4.8 Z",
        small: "M-5 3.8 H5 L0 -4.8 Z",
        limited: "M-4.5 -4.5 H4.5 V4.5 H-4.5 Z",
        short: "M0 -5 L5 0 0 5 -5 0 Z"
      };
      g.appendChild(S("path", {d: paths[key] || paths.right}));
    }
    return g;
  }
  function buildFleetMap(fleet, highlightedSet, opts) {
    opts = opts || {};
    var rules = fleet.length && fleet[0].rules;
    var common = rules && isNum(rules.cpu_high) && fleet.every(function (o) {
      return o.rules && ["cpu_target", "cpu_high", "mem_high", "mem_low"].every(function (k) { return o.rules[k] === rules[k]; });
    });
    var grid = S("g"), muted = S("g", {class: "rsc-dim"}), active = S("g");
    var brushRect = S("rect", {class: "rsc-brush", visibility: "hidden"});
    var focusRing = S("circle", {class: "rsc-focus", r: 8, visibility: "hidden"});
    var svg = S("svg", {
      class: "rsc-map", width: "100%", role: "img",
      "aria-label": "Fleet map: CPU p95 against active memory p95 with limit lines labelled. Hover or focus a dot to inspect a VM."
    }, [grid, muted, active, brushRect, focusRing]);
    var tip = E("div", "rsc-tooltip", null, {hidden: true, role: "tooltip"});
    var wrap = E("div", "rsc-plot", [svg, tip]);
    var pickBtn = E("button", "rsc-pick", "", {
      type: "button", hidden: !ST.pickedIds,
      title: "Clear map selection",
      on: {click: function () {
        if (ST.pickedBefore) { ST.cluster = ST.pickedBefore.cluster; ST.verdict = ST.pickedBefore.verdict; }
        ST.pickedIds = null; ST.pickedBefore = null;
        redraw();
      }}
    });
    if (ST.pickedIds) pickBtn.textContent = "Picked on map: " + fmtPlural(Object.keys(ST.pickedIds).length, "VM") + " \u00D7";

    var keyRow = E("div", "rsc-key", ["big", "small", "limited", "right", "held", "short"].map(function (k) {
      return E("span", null, [S("svg", {viewBox: "-8 -8 16 16", width: 15, height: 15, "aria-hidden": "true"}, [glyph(k)]), markerLabel(k)]);
    }));
    var panel = E("section", "rsc-panel rsc-chart", [
      E("div", "rsc-head", [
        E("h3", null, "Fleet map"),
        fleet.length > DOT_LIMIT ? E("span", "rs-muted", "showing " + DOT_LIMIT + " of " + fleet.length + " dots") : null,
        fleet.length && !common ? E("span", "rs-muted", "See each VM for its report limits.") : null,
        pickBtn,
        E("span", "rs-muted", "CPU p95 vs memory p95 \u00B7 hover or focus a dot \u00B7 click to open")
      ]),
      wrap,
      keyRow
    ]);

    var order = ["right", "held", "big", "small", "short", "limited"];
    var dots = fleet.slice(0, DOT_LIMIT).map(function (o) {
      var valid = isNum(o.cpu_p95) && isNum(o.mem_p95);
      var mk = markerKey(o);
      var node = S("g", {
        class: "rsc-dot", tabindex: "0", role: "button",
        "data-vm": o.id,
        "aria-label": o.name + ", " + o.verdict + (valid ? (", CPU p95 " + fmtPct(o.cpu_p95) + ", memory p95 " + fmtPct(o.mem_p95)) : ", awaiting p95")
      }, [S("circle", {r: 7, class: "rsc-hit"}), glyph(mk)]);
      return {o: o, node: node, valid: valid, rank: order.indexOf(mk), x: 0, y: 0};
    }).sort(function (a, b) { return a.rank - b.rank; });

    var W = 0, H = 0, drag = null, hovered = null, observer = null;
    function showTip(d) {
      if (d === hovered) return;
      hovered = d;
      tip.hidden = !d;
      focusRing.setAttribute("visibility", d ? "visible" : "hidden");
      svg.classList.toggle("rsc-pointing", !!d);
      if (!d) return;
      focusRing.setAttribute("cx", String(d.x));
      focusRing.setAttribute("cy", String(d.y));
      clear(tip);
      var o = d.o;
      tip.appendChild(E("b", "rsc-tip-n", o.name));
      if (o.stale) tip.appendChild(staleCue(o));
      tip.appendChild(E("span", null, o.verdict + (o.lane === "held" ? " \u00B7 Held by Aria" : "")));
      tip.appendChild(E("span", null, o.cpu.now + " \u2192 " + o.cpu.sug + " vCPU \u00B7 " + o.mem.now + " \u2192 " + o.mem.sug + " GB"));
      tip.appendChild(E("span", null, d.valid ? ("CPU " + fmtPct(o.cpu_p95) + " \u00B7 Mem " + fmtPct(o.mem_p95)) : "Awaiting p95"));
      tip.appendChild(E("span", "rsc-tip-src", o.source_detail || o.source_label || "No history"));
      var tw = tip.offsetWidth || 210, th = tip.offsetHeight || 86;
      tip.style.left = Math.max(0, d.x + 14 + tw < W ? d.x + 14 : d.x - tw - 14) + "px";
      tip.style.top = Math.max(0, Math.min(H - th, d.y - 36)) + "px";
    }
    function openDot(o) {
      hooks.route("vm", o.id);
    }
    dots.forEach(function (d) {
      d.node.addEventListener("focus", function () { showTip(d); });
      d.node.addEventListener("blur", function () { if (hovered === d) showTip(null); });
      d.node.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); openDot(d.o); }
        else if (ev.key === "Escape") { showTip(null); }
      });
    });

    function layout() {
      var w = svg.clientWidth, h = svg.clientHeight;
      if (!w || !h || (w === W && h === H)) return;
      W = w; H = h;
      svg.setAttribute("viewBox", "0 0 " + w + " " + h);
      clear(grid);
      var x = function (n) { return 46 + n * (w - 64) / 100; };
      var y = function (n) { return 26 + (100 - n) * (h - 64) / 100; };
      function ln(x1, y1, x2, y2, cls) { grid.appendChild(S("line", {x1: x1, y1: y1, x2: x2, y2: y2, class: cls || "rsc-grid"})); }
      function tx(xx, yy, txt, anchor, cls) {
        var n = S("text", {x: xx, y: yy, "text-anchor": anchor || "middle", class: cls || "rsc-tick"});
        n.textContent = txt;
        grid.appendChild(n);
        return n;
      }
      [0, 20, 40, 60, 80, 100].forEach(function (n) { ln(x(n), y(0), x(n), y(100)); tx(x(n), y(0) + 15, n); });
      [0, 25, 50, 75, 100].forEach(function (n) { ln(x(0), y(n), x(100), y(n)); tx(x(0) - 8, y(n) + 4, n, "end"); });
      tx(x(50), h - 5, "CPU p95 (% of current vCPU)", "middle", "rsc-axis");
      tx(0, 0, "Active memory p95 (%)", "middle", "rsc-axis").setAttribute("transform", "translate(13 " + y(50) + ") rotate(-90)");

      if (common) {
        ln(x(rules.cpu_target), 19, x(rules.cpu_target), y(0), "rsc-limit rsc-target");
        tx(x(rules.cpu_target) - 3, 13, "CPU target " + rules.cpu_target + " %", "end", "rsc-label rsc-target");
        ln(x(rules.cpu_high), 19, x(rules.cpu_high), y(0), "rsc-limit rsc-grow");
        tx(x(rules.cpu_high), 13, rules.cpu_high + " % grow", "middle", "rsc-label rsc-grow");
        ln(x(0), y(rules.mem_high), x(100), y(rules.mem_high), "rsc-limit rsc-grow");
        tx(x(0) + 6, y(rules.mem_high) - 5, rules.mem_high + " % mem grow", "start", "rsc-label rsc-grow");
        ln(x(0), y(rules.mem_low), x(100), y(rules.mem_low), "rsc-limit rsc-floor");
        tx(x(100) - 6, y(rules.mem_low) + 14, rules.mem_low + " % low active", "end", "rsc-label rsc-floor");
      }

      var missing = 0;
      dots.forEach(function (d) {
        if (d.valid) {
          d.x = x(Math.max(0, Math.min(100, d.o.cpu_p95)));
          d.y = y(Math.max(0, Math.min(100, d.o.mem_p95)));
        } else {
          d.x = x(0) + 8 + 16 * missing++;
          d.y = 11;
        }
        d.node.setAttribute("transform", "translate(" + d.x + " " + d.y + ")");
        (highlightedSet && !highlightedSet[d.o.id] ? muted : active).appendChild(d.node);
      });
      if (missing) tx(x(0) + 14 + 16 * missing, 15, "Awaiting p95", "start", "rsc-tick");
    }
    function point(ev) {
      var b = svg.getBoundingClientRect();
      return {x: ev.clientX - b.left, y: ev.clientY - b.top};
    }
    function nearest(p) {
      var best = null, dist = 64;
      dots.forEach(function (d) {
        var dd = (p.x - d.x) * (p.x - d.x) + (p.y - d.y) * (p.y - d.y);
        if (dd < dist) { dist = dd; best = d; }
      });
      return best;
    }
    function rectOf(p) {
      var px = Math.max(0, Math.min(W, p.x)), py = Math.max(0, Math.min(H, p.y));
      return {x: Math.min(drag.x, px), y: Math.min(drag.y, py), width: Math.abs(px - drag.x), height: Math.abs(py - drag.y)};
    }
    function cancelDrag() { drag = null; brushRect.setAttribute("visibility", "hidden"); }
    svg.addEventListener("pointerdown", function (ev) {
      if (drag || ev.button !== 0 || ev.isPrimary === false) return;
      showTip(null);
      var pt = point(ev);
      drag = {x: pt.x, y: pt.y, id: ev.pointerId, moved: false};
      if (svg.setPointerCapture) svg.setPointerCapture(ev.pointerId);
    });
    svg.addEventListener("pointermove", function (ev) {
      var pt = point(ev);
      if (!drag) { showTip(nearest(pt)); return; }
      if (drag.id !== ev.pointerId) return;
      var r = rectOf(pt);
      if (r.width + r.height < 6 && !drag.moved) return;
      drag.moved = true;
      brushRect.setAttribute("x", String(r.x));
      brushRect.setAttribute("y", String(r.y));
      brushRect.setAttribute("width", String(r.width));
      brushRect.setAttribute("height", String(r.height));
      brushRect.setAttribute("visibility", "visible");
    });
    svg.addEventListener("pointerup", function (ev) {
      if (!drag || drag.id !== ev.pointerId) return;
      var r = rectOf(point(ev));
      var isBrush = drag.moved || r.width + r.height >= 6;
      var d = !isBrush ? nearest(point(ev)) : null;
      cancelDrag();
      if (d) { openDot(d.o); return; }
      if (isBrush) {
        var picked = Object.create(null);
        dots.forEach(function (item) {
          if (item.x >= r.x && item.x <= r.x + r.width && item.y >= r.y && item.y <= r.y + r.height) picked[item.o.id] = true;
        });
        ST.pickedBefore = ST.pickedBefore || {cluster: ST.cluster, verdict: ST.verdict};
        ST.pickedIds = picked;
        ST.verdict = "all";
        if (opts.onBrush) opts.onBrush();
        else redraw();
      }
    });
    svg.addEventListener("pointerleave", function () { showTip(null); });
    svg.addEventListener("pointercancel", cancelDrag);

    return {
      panel: panel,
      dragging: function () { return !!drag; },
      mount: function () {
        layout();
        if (window.ResizeObserver) {
          observer = new ResizeObserver(function () { W = 0; layout(); });
          observer.observe(svg);
        }
      },
      destroy: function () { if (observer) observer.disconnect(); }
    };
  }

  /* ---------- scope + view switch ---------- */
  function viewSwitch() {
    var curLabel = VIEWS.filter(function (v) { return v.k === ST.view; })[0].label;
    return E("div", "rs-view-wrap", [
      E("span", "rs-view-cue", "View: " + curLabel, {"aria-live": "polite", "data-rs-view-cue": ST.view}),
      E("div", "rs-view-sw", VIEWS.map(function (v) {
        var on = ST.view === v.k;
        return E("button", "gl-btn sm rs-view-btn" + (on ? " on" : ""),
          [on ? E("i", "gl-mark", "\u2713 ", {"aria-hidden": "true"}) : null, v.label], {
            type: "button",
            "data-rs-view": v.k,
            "aria-pressed": on ? "true" : "false",
            title: "Switch view to " + v.label,
            on: {click: function () {
              if (ST.view === v.k) return;
              ST.view = v.k;
              lsSet(LS_VIEW, v.k);
              redraw();
            }}
          });
      }), {role: "group", "aria-label": "Right-sizing view"})
    ]);
  }
  function scopeBar(t) {
    var d = ST.data || {};
    var freshCls = d.stale ? "rs-fresh stale" : "rs-fresh";
    var freshTxt = d.run_text ? ((d.stale ? "Stale \u00B7 from " : "from ") + d.run_text + (d.age_text ? " (" + d.age_text + ")" : "")) : "";
    var ignoredNote = (d.ignored_count || 0) > 0 ? (" \u00B7 " + fmtN(d.ignored_count) + " ignored") : "";
    return E("div", "rsb-scope", [
      E("div", "rsb-scope-l", [
        E("b", "num", fmtN(t.checked) + " VMs checked"),
        d.total > d.shown ? E("span", "rs-muted", "showing " + d.shown + " of " + d.total + " saved rows") : null,
        ignoredNote ? E("span", "rs-muted", ignoredNote) : null,
        freshTxt ? E("span", freshCls, freshTxt, {"data-rs-fresh": d.stale ? "stale" : "ok", title: "Latest VM right-sizing report"}) : null
      ]),
      E("div", "rsb-scope-r", [
        viewSwitch(),
        E("button", "gl-btn sm ghost", "Refresh", {type: "button", title: "Read latest rows from the report database", on: {click: function () { fetchData(true); }}})
      ])
    ]);
  }

  /* ---------- resize request helpers ---------- */
  function resizeInfo() {
    var rz = ST.data && ST.data.resize;
    if (rz && rz.gated === true && rz.reason) return rz;   // 1.208.0: feature off - button shown disabled
    return (rz && rz.enabled === true && rz.url) ? rz : null;
  }
  function fmtGbShort(v) {
    var n = Math.round(Number(v || 0) * 10) / 10;
    return (n === Math.floor(n) ? String(Math.floor(n)) : String(n)) + " GB";
  }
  function tickedResizeState(ids) {
    var rz = resizeInfo();
    if (!rz) return null;
    var max = isNum(rz.max) && rz.max > 0 ? Math.floor(rz.max) : 10;
    var tabStale = !!(ST.data && ST.data.stale);
    if (rz.gated === true) {
      return {rz: rz, max: max, tabStale: tabStale, gated: true, usable: [], blocked: Object.create(null),
        backCpu: 0, backGb: 0, addCpu: 0, addGb: 0, disabled: true, reason: rz.reason};
    }
    var blocked = Object.create(null);
    var usable = [];
    var usedPartners = Object.create(null);
    var backCpu = 0, backGb = 0, addCpu = 0, addGb = 0;

    ids.forEach(function (id) {
      var o = byId(id);
      if (!o) return;
      if (o.resize_block && o.resize_block.why) {
        blocked[id] = o.resize_block.why;
        return;
      }
      if (o.stale) {
        blocked[id] = "Results are older than 36 h. Run the full VM - right-sizing report first.";
        return;
      }
      var groups = Array.isArray(o.resize_groups) ? o.resize_groups : [];
      var conflict = null;
      for (var i = 0; i < groups.length; i++) {
        if (usedPartners[groups[i]]) { conflict = usedPartners[groups[i]]; break; }
      }
      if (conflict) {
        blocked[id] = "Cluster partner " + conflict + " is also ticked. Request one partner at a time.";
        return;
      }
      groups.forEach(function (g) { usedPartners[g] = o.name; });
      usable.push(o);
      if (o.cpu && o.cpu.change === "down") backCpu += Math.max(0, o.cpu.now - o.cpu.sug);
      else if (o.cpu && o.cpu.change === "up") addCpu += Math.max(0, o.cpu.sug - o.cpu.now);
      if (o.mem && o.mem.change === "down") backGb += Math.max(0, Number(o.mem.now) - Number(o.mem.sug));
      else if (o.mem && o.mem.change === "up") addGb += Math.max(0, Number(o.mem.sug) - Number(o.mem.now));
    });

    backGb = Math.round(backGb * 10) / 10;
    addGb = Math.round(addGb * 10) / 10;
    var reason = "";
    if (!ids.length) reason = "Tick at least one VM first";
    else if (tabStale) reason = "Results are older than 36 h";
    else if (!usable.length) reason = "No ticked VM can be requested";
    else if (usable.length > max) reason = "At most " + max + " VMs per request";

    return {
      rz: rz,
      max: max,
      tabStale: tabStale,
      usable: usable,
      blocked: blocked,
      backCpu: backCpu,
      backGb: backGb,
      addCpu: addCpu,
      addGb: addGb,
      disabled: !!reason,
      reason: reason
    };
  }
  function tickWhyEl(id, rsState) {
    if (!rsState || !ST.ticks[id] || !rsState.blocked[id]) return null;
    return E("span", "rs-tick-why", "Cannot request: " + rsState.blocked[id], {"data-rs-tick-why": id});
  }
  function syncTickCues() {
    if (!ST.pane) return;
    var ids = Object.keys(ST.ticks).filter(function (id) { return !!byId(id); });
    var rsState = tickedResizeState(ids);
    var rows = ST.pane.querySelectorAll("[data-rs-row]");
    for (var i = 0; i < rows.length; i++) {
      var row = rows[i];
      var id = row.getAttribute("data-rs-row");
      var old = row.querySelector("[data-rs-tick-why]");
      if (old && old.parentNode) old.parentNode.removeChild(old);
      var msg = tickWhyEl(id, rsState);
      if (msg) {
        var host = row.querySelector(".rsb-vm") || row.querySelector("td.c-vm");
        if (host) host.appendChild(msg);
      }
    }
  }
  function openResizeRequest(ids, rsState) {
    if (!rsState || rsState.disabled) return;
    var send = [];
    rsState.usable.forEach(function (o) { if (send.length < 50) send.push(o.id); });
    ids.forEach(function (id) { if (send.length < 50 && send.indexOf(id) < 0) send.push(id); });
    window.location.href = rsState.rz.url + "?ids=" + encodeURIComponent(send.join(","));
  }

  /* ---------- sticky ticket text bar ---------- */
  function drawBulk() {
    if (!bulkEl) return;
    clear(bulkEl);
    var ids = Object.keys(ST.ticks).filter(function (id) { return !!byId(id); });
    var rsState = tickedResizeState(ids);
    if (!ids.length) {
      bulkEl.appendChild(E("span", "rs-muted", rsState
        ? "Tick VMs to request a resize or copy ticket text (nothing ticked at start)."
        : "Tick VMs to copy ticket text for them (nothing ticked at start)."));
      var btns0 = [E("button", "gl-btn sm" + (rsState ? " ghost" : ""), "Copy as ticket text", {
        type: "button", disabled: true, "data-rs-copy": "1", title: "Tick at least one VM first"
      })];
      if (rsState) {
        btns0.push(E("button", "gl-btn sm primary", "Request resize \u203A", {
          type: "button", disabled: true, "data-rs-resize": "1",
          title: rsState.gated ? rsState.reason : (rsState.tabStale ? "Results are older than 36 h" : "Tick at least one VM first")
        }));
        if (rsState.gated) btns0.push(E("span", "rs-rz-reason", [E("b", null, "Not enabled"), " \u00B7 " + rsState.reason], {"data-rs-resize-reason": "1", role: "status"}));
      }
      bulkEl.appendChild(E("span", "rsb-bulk-b", btns0));
      return;
    }
    var list = ids.map(byId);
    if (rsState) {
      var parts = [ids.length + " ticked", rsState.usable.length + " can be requested"];
      if (rsState.backCpu || rsState.backGb) parts.push("gives back " + rsState.backCpu + " vCPU, " + fmtGbShort(rsState.backGb));
      if (rsState.addCpu || rsState.addGb) parts.push("adds " + rsState.addCpu + " vCPU, " + fmtGbShort(rsState.addGb));
      bulkEl.appendChild(E("span", "rsb-bulk-t num", [E("b", null, parts[0]), " \u00B7 " + parts.slice(1).join(" \u00B7 ")]));
      var acts = [
        E("button", "gl-btn sm ghost", "Untick all", {type: "button", on: {click: function () { ST.ticks = Object.create(null); redraw(); }}}),
        E("button", "gl-btn sm ghost", "Copy as ticket text", {
          type: "button", "data-rs-copy": "1",
          title: "Copy plain ticket text for " + ids.length + " ticked VM(s)",
          on: {click: function () { copyText(buildTicketText(list), ids.length + " VM" + (ids.length === 1 ? "" : "s")); }}
        })
      ];
      if (rsState.disabled) {
        acts.push(E("span", "rs-rz-reason", rsState.gated ? [E("b", null, "Not enabled"), " \u00B7 " + rsState.reason] : rsState.reason, {"data-rs-resize-reason": "1", role: "status"}));
      }
      acts.push(E("button", "gl-btn sm primary", "Request resize \u203A", {
        type: "button", disabled: rsState.disabled, "data-rs-resize": "1",
        title: rsState.disabled ? rsState.reason : ("Open resize request for " + rsState.usable.length + " eligible VM(s)"),
        on: {click: function () { openResizeRequest(ids, rsState); }}
      }));
      bulkEl.appendChild(E("span", "rsb-bulk-b", acts));
      return;
    }
    var t = calcTotals(list);
    var bits = [];
    if (t.vcpuBack || t.gbBack) bits.push("back " + t.vcpuBack + " vCPU \u00B7 " + fmtN(t.gbBack) + " GB");
    if (t.vcpuAdd || t.gbAdd) bits.push("add " + t.vcpuAdd + " vCPU \u00B7 " + fmtN(t.gbAdd) + " GB");
    bulkEl.appendChild(E("span", "rsb-bulk-t num", [E("b", null, ids.length + " ticked"), bits.length ? (" \u00B7 " + bits.join(" \u00B7 ")) : ""]));
    bulkEl.appendChild(E("span", "rsb-bulk-b", [
      E("button", "gl-btn sm ghost", "Untick all", {type: "button", on: {click: function () { ST.ticks = Object.create(null); redraw(); }}}),
      E("button", "gl-btn sm primary", "Copy as ticket text", {
        type: "button", "data-rs-copy": "1",
        title: "Copy plain ticket text for " + ids.length + " ticked VM(s)",
        on: {click: function () { copyText(buildTicketText(list), ids.length + " VM" + (ids.length === 1 ? "" : "s")); }}
      })
    ]));
  }

  /* ---------- shared filter controls ---------- */
  function clusterOptions() {
    var list = ((ST.data && ST.data.clusters) || []).filter(inSite);
    return [["all", "All clusters"]].concat(list.map(function (c) { return [clusterKey(c), clusterLabel(c)]; }));
  }
  var SOURCES = [
    ["all", "All sources", "Start here. Each VM uses the best history it has."],
    ["collector", "vCenter collector", "Most reliable, best with 21 days or more. It also sees CPU ready, ballooning and swap."],
    ["both", "Collector + Aria", "Longer history. Cuts wait under Held by Aria until the Aria days leave the window."],
    ["aria", "Aria only", "VMs the collector has not read. Usually none."],
    ["vcenter", "vCenter averages", "Rough: averages hide short peaks. Used when too little is stored for the VM."],
    ["none", "No history", "Too new to judge."]
  ];
  function sourceOptions(lanes) {
    var was = ST.source;
    ST.source = "all";                                  // every other filter counts, so a number is what a pick shows
    var vms = lanes ? laneRows(ST.lane) : filteredVms();
    ST.source = was;
    return SOURCES.map(function (s) {
      var n = s[0] === "all" ? vms.length : vms.filter(function (o) { return o.source === s[0]; }).length;
      return [s[0], s[1] + " (" + n + ")"];
    });
  }
  function sourceHelp() {
    var box = E("details", "rsb-help", [
      E("summary", null, "Which history should I use?"),
      E("dl", null, SOURCES.reduce(function (rows, s) { return rows.concat([E("dt", null, s[1]), E("dd", null, s[2])]); }, [])
        .concat([E("dt", null, "Memory"), E("dd", null, "Less certain than CPU with every source. Check databases and Java in the guest first.")]))
    ], {open: ST.sourceHelp});
    box.addEventListener("toggle", function () { ST.sourceHelp = box.open; });
    return box;
  }
  function selectField(label, value, opts, onChange) {
    var s = E("select", "rsb-sel", opts.map(function (o) {
      return E("option", null, o[1], {value: o[0], selected: value === o[0]});
    }), {"aria-label": label});
    s.addEventListener("change", function () { onChange(s.value); });
    return E("label", "rsb-f" + (value !== "all" && value !== "change" && value !== "most" ? " set" : ""), [E("span", null, label), s]);
  }
  function filterBar(countText, showVerdict, showOrder) {
    var find = E("input", "rsb-q", null, {type: "search", value: ST.q, placeholder: "VM or service", "aria-label": "Find a VM or service"});
    find.addEventListener("input", function () {
      ST.q = find.value;
      clearTimeout(find._t);
      find._t = setTimeout(function () { redraw(true); }, 160);
    });
    var any = ST.cluster !== "all" || ST.source !== "all" || ST.conf !== "all" || !!ST.q || (showVerdict && ST.verdict !== "change");
    var kids = [selectField("Cluster", ST.cluster, clusterOptions(), function (v) { ST.cluster = v; ST.shown = 30; redraw(); })];
    if (showVerdict) {
      kids.push(selectField("Verdict", ST.verdict, [
        ["change", "To change"], ["all", "All verdicts"], ["Too big", "Too big"], ["Too small", "Too small"],
        ["Limited", "Limited"], ["held", "Held by Aria"], ["About right", "About right"], ["Not enough history", "Not enough history"]
      ], function (v) { ST.verdict = v; ST.shown = 30; redraw(); }));
    }
    kids.push(selectField("History", ST.source, sourceOptions(!showVerdict), function (v) { ST.source = v; ST.shown = 30; redraw(); }));
    kids.push(selectField("Confidence", ST.conf, [["all", "Any"], ["High", "High"], ["Medium", "Medium"], ["Low", "Low"]],
      function (v) { ST.conf = v; ST.shown = 30; redraw(); }));
    if (showOrder) {
      kids.push(selectField("Order", ST.sort, [["most", "Most freed first"], ["sure", "Most sure first"], ["name", "Name"]],
        function (v) { ST.sort = v; redraw(); }));
    }
    kids.push(E("label", "rsb-f rsb-fq", [E("span", null, "Find"), find]));
    kids.push(E("span", "rsb-count num", countText));
    kids.push(E("button", "gl-btn sm ghost", "Clear", {
      type: "button", disabled: !any,
      on: {click: function () {
        ST.cluster = "all"; ST.source = "all"; ST.conf = "all"; ST.q = ""; ST.verdict = "change"; ST.pickedIds = null; ST.pickedBefore = null;
        redraw();
      }}
    }));
    kids.push(sourceHelp());
    return E("div", "rsb-fbar", kids);
  }

  /* ---------- Variant B lane row ---------- */
  function laneRow(o, allowTick, showHeld) {
    var open = !!ST.openRows[o.id];
    var li = E("li", "rsb-row" + (open ? " open" : ""), null, {id: "rs-vm-" + o.id, "data-rs-row": o.id});
    var line = E("div", "rsb-line", null, {tabindex: "0", role: "button", "aria-expanded": open ? "true" : "false", title: "Details of " + o.name});
    if (allowTick) {
      var cb = E("input", "rsb-tick", null, {type: "checkbox", checked: !!ST.ticks[o.id], "data-rs-tick": o.id, "aria-label": "Tick " + o.name});
      cb.addEventListener("click", function (ev) { ev.stopPropagation(); });
      cb.addEventListener("change", function () { if (cb.checked) ST.ticks[o.id] = true; else delete ST.ticks[o.id]; syncTickCues(); drawBulk(); });
      line.appendChild(E("label", "rsb-tickl", cb, {title: "Tick for ticket text"}));
    } else {
      line.appendChild(E("span", "rsb-tickl"));
    }
    var subTxt = clusterLabel(o) + (o.svc ? (" \u00B7 " + o.svc) : "") + (narrow() ? (" \u00B7 " + o.source_detail) : "");
    line.appendChild(E("span", "rsb-vm", [E("b", null, o.name, {title: o.name}), E("small", null, subTxt, {title: subTxt}), staleCue(o)]));
    line.appendChild(E("span", "rsb-sizes", showHeld ? heldArrow(o) : [sizeArrow(o.cpu, " vCPU"), sizeArrow(o.mem, " GB")]));
    var tag = o.lane === "check" ? E("span", "gl-chip xs s-warn", reasonOf(o) || "Check first")
      : o.lane === "none" ? verdictChip(o)
        : o.lane === "wait" ? E("span", "rs-muted num", fmtN(o.days_used) + " d")
          : confChip(o);
    line.appendChild(E("span", "rsb-tag", tag));
    if (!narrow()) {
      line.appendChild(E("span", "rsb-why", flagChips(o).slice(0, 1).concat([o.reason || (o.why && o.why[0]) || ""]), {title: o.reason || ""}));
      line.appendChild(E("span", "rsb-src", srcChip(o, true)));
    }
    line.appendChild(E("span", "rsb-chev", open ? "\u25BE" : "\u203A", {"aria-hidden": "true"}));
    function toggle() { ST.openRows[o.id] = !ST.openRows[o.id]; redraw(); }
    line.addEventListener("click", toggle);
    line.addEventListener("keydown", function (ev) { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); toggle(); } });
    li.appendChild(line);
    if (open) li.appendChild(detailBox(o));
    return li;
  }

  /* ---------- cluster bars panel ---------- */
  function clusterBars(laneKey, list) {
    var cls = ((ST.data && ST.data.clusters) || []).filter(inSite);
    if (!cls.length) return null;
    var items = cls.map(function (c) {
      var l = list.filter(function (o) { return clusterKey(o) === clusterKey(c); });
      var t = calcTotals(l);
      var v = laneKey === "back" ? t.vcpuBack : laneKey === "add" ? t.vcpuAdd : laneKey === "held" ? t.vcpuHeld : l.length;
      var g = laneKey === "back" ? t.gbBack : laneKey === "add" ? t.gbAdd : laneKey === "held" ? t.gbHeld : 0;
      return {c: c, n: l.length, v: v, g: g};
    });
    var max = Math.max.apply(null, items.map(function (x) { return x.v; }).concat([1]));
    var unit = laneKey === "back" || laneKey === "add" || laneKey === "held";
    var box = E("div", "rsb-lands", [
      E("div", "rsb-lands-h", [
        E("h3", null, laneKey === "add" ? "Missing per cluster, and its room" : laneKey === "held" ? "Held per cluster" : laneKey === "back" ? "Back per cluster" : "VMs per cluster"),
        E("span", "rs-muted", "Click a cluster to filter" + (laneKey === "add" ? " \u00B7 tick = CPU warning line" : ""))
      ])
    ]);
    items.forEach(function (x) {
      var on = ST.cluster === clusterKey(x.c);
      var barFill = E("i", "rsb-" + (laneKey === "add" ? "miss" : laneKey === "held" ? "bheld" : laneKey === "back" ? "back" : "cnt"));
      barFill.style.width = (x.v / max * 100) + "%";
      var room = null;
      if (laneKey === "add" && isNum(x.c.cpu_avg) && isNum(x.c.cpu_limit)) {
        var lim = x.c.cpu_limit, tight = x.c.cpu_avg >= lim;
        var rf = E("i"); rf.style.width = Math.min(100, x.c.cpu_avg) + "%";
        var rt = E("b", null, null, {title: lim + " % CPU line"}); rt.style.left = lim + "%";
        room = E("span", "rsb-room" + (tight ? " tight" : ""), [
          E("span", "rsb-room-bar", [rf, rt]),
          E("span", "num", "CPU " + Math.round(x.c.cpu_avg) + " %" + (tight ? " - tight" : ""))
        ]);
      }
      var btn = E("button", "rsb-land" + (on ? " on" : "") + (x.n ? "" : " zero"), [
        E("span", "rsb-land-n", clusterLabel(x.c), {title: clusterLabel(x.c)}),
        E("span", "rsb-land-bar", barFill),
        E("span", "rsb-land-v num", unit ? (fmtN(x.v) + " vCPU \u00B7 " + fmtN(x.g) + " GB") : fmtPlural(x.n, "VM")),
        room
      ], {type: "button", "aria-pressed": on ? "true" : "false", on: {click: function () {
        ST.cluster = on ? "all" : clusterKey(x.c); ST.shown = 30; redraw();
      }}});
      box.appendChild(btn);
    });
    return box;
  }

  /* ---------- render Lanes view (default, with map underneath) ---------- */
  function renderLanesView(container, allVms) {
    var nav = E("div", "rsb-lanes", null, {role: "tablist", "aria-label": "What to do next"});
    LANES.forEach(function (l) {
      var list = allVms.filter(function (o) { return o.lane === l.k; });
      var lt = calcTotals(list);
      var sub = l.k === "back" ? (lt.vcpuBack + " vCPU \u00B7 " + fmtN(lt.gbBack) + " GB")
        : l.k === "add" ? (lt.vcpuAdd + " vCPU \u00B7 " + fmtN(lt.gbAdd) + " GB")
          : l.k === "held" ? (lt.vcpuHeld + " vCPU \u00B7 " + fmtN(lt.gbHeld) + " GB later")
            : l.k === "check" ? (list.filter(function (o) { return o.verdict === "Too big" || o.verdict === "Too small" || o.verdict === "Limited"; }).length + " with change")
              : l.k === "wait" ? "short history" : "about right";
      var on = ST.lane === l.k;
      nav.appendChild(E("button", "rsb-lane s-" + l.sev + (on ? " on" : ""), [
        E("span", "rsb-lane-l", [E("i", "rsb-lane-m", l.mark, {"aria-hidden": "true"}), E("span", "rsb-lane-t", l.label)]),
        E("span", "rsb-lane-n num", fmtN(list.length)),
        E("span", "rsb-lane-s num", sub, {title: sub}),
        E("span", "rsb-lane-go", on ? "Open \u25BE" : "Open \u203A", {"aria-hidden": "true"})
      ], {type: "button", role: "tab", "data-rs-lane": l.k, "aria-selected": on ? "true" : "false", title: l.doing, on: {click: function () {
        ST.lane = l.k; ST.cluster = "all"; ST.source = "all"; ST.conf = "all"; ST.shown = 30; redraw();
      }}}));
    });
    container.appendChild(nav);

    var L = LBY[ST.lane];
    var listAll = allVms.filter(function (o) { return o.lane === ST.lane; });
    var rows = laneRows(ST.lane);
    var body = E("section", "rsb-body s-" + L.sev, [
      E("div", "rsb-body-h", [E("h2", null, [L.label, E("span", "rsb-body-n num", " " + listAll.length)]), E("p", null, L.doing)])
    ]);
    if (ST.lane !== "wait" && ST.lane !== "none") {
      var cb = clusterBars(ST.lane, listAll);
      if (cb) body.appendChild(cb);
    }
    body.appendChild(filterBar(fmtN(rows.length) + " in " + L.label, false, true));

    var listBox = E("div", "rsb-list");
    if (!rows.length) {
      listBox.appendChild(E("p", "rsb-empty", "No VMs in this lane with these filters."));
    } else {
      var groups = ST.lane === "check"
        ? REASON_ORDER.map(function (r) { return [REASON_HEAD[r], rows.filter(function (o) { return reasonOf(o) === r; })]; })
        : [["", rows]];
      var budget = ST.shown;
      groups.forEach(function (g) {
        if (!g[1].length || budget <= 0) return;
        if (g[0]) listBox.appendChild(E("h4", "rsb-gh", [g[0], E("span", "rsb-gh-n num", " " + g[1].length)]));
        var ul = E("ul", "rsb-rows");
        g[1].slice(0, budget).forEach(function (o) { ul.appendChild(laneRow(o, true, ST.lane === "held")); });
        budget -= g[1].length;
        listBox.appendChild(ul);
      });
      if (rows.length > ST.shown) {
        listBox.appendChild(E("button", "gl-btn sm ghost rsb-more", "Show " + Math.min(30, rows.length - ST.shown) + " more of " + (rows.length - ST.shown), {
          type: "button", on: {click: function () { ST.shown += 30; redraw(); }}
        }));
      }
    }
    body.appendChild(listBox);
    bulkEl = E("div", "rsb-bulk", null, {role: "region", "aria-label": "Ticked VMs"});
    body.appendChild(bulkEl);
    drawBulk();
    container.appendChild(body);

    // Variant C fleet map directly under the lanes.
    var hi = Object.create(null);
    rows.forEach(function (o) { hi[o.id] = true; });
    mapHandle = buildFleetMap(allVms, hi, {onBrush: function () { ST.view = "map"; lsSet(LS_VIEW, "map"); redraw(); }});
    container.appendChild(mapHandle.panel);
  }

  /* ---------- render Map view ---------- */
  function renderMapView(container, allVms) {
    var rows = filteredVms();
    var hi = Object.create(null);
    rows.forEach(function (o) { hi[o.id] = true; });
    mapHandle = buildFleetMap(allVms, hi);
    var overview = E("div", "rsc-overview-one", [mapHandle.panel]);
    container.appendChild(overview);

    var panel = E("section", "rsb-body", [filterBar(fmtN(rows.length) + " of " + fmtN(allVms.length) + " VMs", true, true)]);
    if (!rows.length) {
      panel.appendChild(E("p", "rsb-empty", "No VMs match these filters."));
    } else {
      var ul = E("ul", "rsb-rows");
      rows.slice(0, ST.shown).forEach(function (o) { ul.appendChild(laneRow(o, true, o.lane === "held")); });
      panel.appendChild(ul);
      if (rows.length > ST.shown) {
        panel.appendChild(E("button", "gl-btn sm ghost rsb-more", "Show " + Math.min(30, rows.length - ST.shown) + " more", {
          type: "button", on: {click: function () { ST.shown += 30; redraw(); }}
        }));
      }
    }
    bulkEl = E("div", "rsb-bulk", null, {role: "region", "aria-label": "Ticked VMs"});
    panel.appendChild(bulkEl);
    drawBulk();
    container.appendChild(panel);
  }

  /* ---------- render Table view (Variant A columns, grouped by cluster) ---------- */
  function renderTableView(container, allVms) {
    var rows = filteredVms();
    var cols = [
      {k: "tick", label: "", cls: "c-tick"},
      {k: "chev", label: "", cls: "c-chev"},
      {k: "name", label: "VM", cls: "c-vm", sort: true},
      {k: "verdict", label: "Verdict", cls: "c-v"},
      {k: "vcpu", label: "vCPU", cls: "c-sz", sort: true},
      {k: "mem", label: "Memory GB", cls: "c-sz", sort: true},
      {k: "cpu_p95", label: "CPU p95", cls: "c-n wide", sort: true, wide: true},
      {k: "mem_p95", label: "Mem p95", cls: "c-n wide", sort: true, wide: true},
      {k: "src", label: "History", cls: "c-src wide", sort: true, wide: true},
      {k: "conf", label: "Sure", cls: "c-conf", sort: true}
    ];
    var visCols = narrow() ? cols.filter(function (c) { return !c.wide; }) : cols;

    var panel = E("section", "rsb-body", [filterBar(fmtN(rows.length) + " of " + fmtN(allVms.length) + " VMs", true, false)]);
    if (!rows.length) {
      panel.appendChild(E("p", "rsb-empty", "No VMs match these filters."));
    } else {
      var tbl = E("table", "gl-tbl rsa-tbl");
      tbl.appendChild(E("colgroup", null, visCols.map(function (c) { return E("col", c.cls); })));
      var hr = E("tr");
      visCols.forEach(function (c) {
        var th = E("th", c.cls, null, {scope: "col"});
        if (c.sort) {
          var on = ST.tblSort === c.k;
          th.appendChild(E("button", "rsa-sort" + (on ? " on" : ""), [c.label, E("span", "rsa-sort-i", on ? (ST.tblDir > 0 ? " \u25B2" : " \u25BC") : " \u2195", {"aria-hidden": "true"})], {
            type: "button", on: {click: function () {
              if (ST.tblSort === c.k) { ST.tblDir = -ST.tblDir; if (ST.tblDir > 0 && c.k !== "name") ST.tblSort = ""; }
              else { ST.tblSort = c.k; ST.tblDir = c.k === "name" ? 1 : -1; }
              redraw();
            }}
          }));
        } else th.textContent = c.label;
        hr.appendChild(th);
      });
      tbl.appendChild(E("thead", null, hr));
      var tb = E("tbody");

      var clMap = Object.create(null), clOrder = [];
      rows.forEach(function (o) {
        var key = clusterKey(o);
        if (!clMap[key]) { clMap[key] = []; clOrder.push(key); }
        clMap[key].push(o);
      });
      clOrder.sort(function (a, b) {
        var ta = calcTotals(clMap[a]), tb2 = calcTotals(clMap[b]);
        return (tb2.small + tb2.limited) - (ta.small + ta.limited) || (tb2.vcpuBack * 4 + tb2.gbBack) - (ta.vcpuBack * 4 + ta.gbBack);
      });
      clOrder.forEach(function (ckey) {
        var grp = clMap[ckey], gt = calcTotals(grp), folded = !!ST.foldCluster[ckey];
        var chips = [];
        if (gt.small) chips.push(E("span", "rsa-gc s-warn", gt.small + " too small"));
        if (gt.limited) chips.push(E("span", "rsa-gc s-warn", gt.limited + " limited"));
        if (gt.big) chips.push(E("span", "rsa-gc s-info", gt.big + " too big"));
        if (gt.held) chips.push(E("span", "rsa-gc s-maint", gt.held + " held"));
        var gbtn = E("button", "rsa-grp-b", [
          E("span", "rsa-chev", folded ? "\u203A" : "\u25BE", {"aria-hidden": "true"}),
          E("b", "rsa-grp-n", clusterLabel(grp[0])),
          E("span", "rsa-grp-meta num", fmtPlural(grp.length, "VM")),
          E("span", "rsa-grp-chips", chips),
          gt.vcpuBack || gt.gbBack ? E("span", "rsa-grp-cap num", "back " + gt.vcpuBack + " vCPU \u00B7 " + fmtN(gt.gbBack) + " GB") : null
        ], {type: "button", "aria-expanded": folded ? "false" : "true", on: {click: function () { ST.foldCluster[ckey] = !folded; redraw(); }}});
        tb.appendChild(E("tr", "rsa-grp", E("td", null, gbtn, {colspan: String(visCols.length)})));
        if (folded) return;
        var lim = ST.moreCluster[ckey] ? grp.length : 12;
        grp.slice(0, lim).forEach(function (o) {
          var open = !!ST.openRows[o.id];
          var cb = E("input", "rsb-tick", null, {type: "checkbox", checked: !!ST.ticks[o.id], "data-rs-tick": o.id, "aria-label": "Tick " + o.name});
          cb.addEventListener("click", function (ev) { ev.stopPropagation(); });
          cb.addEventListener("change", function () { if (cb.checked) ST.ticks[o.id] = true; else delete ST.ticks[o.id]; syncTickCues(); drawBulk(); });
          var tr = E("tr", "rsa-row" + (open ? " open" : ""), null, {id: "rs-vm-" + o.id, tabindex: "0", "aria-expanded": open ? "true" : "false", "data-rs-row": o.id});
          tr.appendChild(E("td", "c-tick", cb));
          tr.appendChild(E("td", "c-chev", E("span", "rsa-chev", open ? "\u25BE" : "\u203A", {"aria-hidden": "true"})));
          var sub = (o.svc || o.os || "") + (narrow() ? (" \u00B7 " + o.source_detail) : "");
          tr.appendChild(E("td", "c-vm", [E("span", "rsa-vm", o.name, {title: o.name}), sub ? E("span", "rsa-svc", sub, {title: sub}) : null, staleCue(o)]));
          tr.appendChild(E("td", "c-v", [verdictChip(o)].concat(flagChips(o).slice(0, narrow() ? 0 : 1))));
          tr.appendChild(E("td", "c-sz", sizeArrow(o.cpu)));
          tr.appendChild(E("td", "c-sz", sizeArrow(o.mem)));
          if (!narrow()) {
            tr.appendChild(E("td", "c-n wide num", fmtPct(o.cpu_p95)));
            tr.appendChild(E("td", "c-n wide num", fmtPct(o.mem_p95)));
            tr.appendChild(E("td", "c-src wide", srcChip(o, true)));
          }
          tr.appendChild(E("td", "c-conf", confChip(o)));
          function toggle() { ST.openRows[o.id] = !ST.openRows[o.id]; redraw(); }
          tr.addEventListener("click", function (ev) { if (ev.target.closest("a,button,input,select")) return; toggle(); });
          tr.addEventListener("keydown", function (ev) { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); toggle(); } });
          tb.appendChild(tr);
          if (open) tb.appendChild(E("tr", "rsa-drow", E("td", null, detailBox(o), {colspan: String(visCols.length)})));
        });
        if (grp.length > lim) {
          tb.appendChild(E("tr", "rsa-more", E("td", null, E("button", "gl-btn sm ghost", "Show " + (grp.length - lim) + " more in " + clusterLabel(grp[0]), {
            type: "button", on: {click: function () { ST.moreCluster[ckey] = true; redraw(); }}
          }), {colspan: String(visCols.length)})));
        }
      });
      tbl.appendChild(tb);
      panel.appendChild(E("div", "rsa-tbl-box", tbl));
    }
    bulkEl = E("div", "rsb-bulk", null, {role: "region", "aria-label": "Ticked VMs"});
    panel.appendChild(bulkEl);
    drawBulk();
    container.appendChild(panel);
  }

  /* ---------- copy fallback modal-free box ---------- */
  function fallbackBox() {
    if (!ST.copyFallback) return null;
    var ta = E("textarea", "rs-copy-fallback", null, {readonly: true, rows: 6, value: ST.copyFallback, "aria-label": "Ticket text to copy"});
    ta.value = ST.copyFallback;
    return E("div", "rs-copy-box", [
      E("div", "rs-copy-box-h", [
        E("b", null, "Copy ticket text manually"),
        E("button", "gl-btn sm ghost", "Close", {type: "button", on: {click: function () { ST.copyFallback = ""; redraw(); }}})
      ]),
      ta
    ]);
  }

  /* ---------- how it decides ---------- */
  function howBox() {
    return E("details", "rsb-how", [
      E("summary", null, ["How it decides", E("span", "rs-muted", " \u00B7 read-only suggestions")]),
      E("ul", null, [
        "Give back uses the report's CPU target and memory headroom.",
        "Add requires repeated busy days. Open the VM to see its report limits.",
        "Check first covers CPU limits, waiting for CPU when growing, memory taken back, or low active memory with high consumption.",
        "History rule: per VM and UTC day, vCenter collector wins; Aria Operations is used only where the collector has no day.",
        "Any Aria day in the window holds cuts back because Aria has no ready, ballooning or swap counters.",
        "Hidden VMs are omitted; never-hide exceptions stay visible; ignored VMs stay out of counts."
      ].map(function (x) { return E("li", null, x); }))
    ]);
  }

  /* ---------- main render ---------- */
  function redraw(keepFocus) {
    if (!ST.pane) return;
    if (mapHandle) { mapHandle.destroy(); mapHandle = null; }
    var y = window.scrollY;
    var focusQ = keepFocus && document.activeElement && document.activeElement.classList.contains("rsb-q");
    var qSel = focusQ ? document.activeElement.selectionStart : null;
    var root = E("div", "rs-root rsb");

    if (!ST.loaded && !ST.err) {
      root.appendChild(E("p", "rs-state", "Reading right-sizing results from the report database\u2026"));
    } else if (ST.err || (ST.data && ST.data.state === "error")) {
      root.appendChild(E("div", "gl-err-banner", [
        E("span", null, ST.err || ST.data.message || "Could not read right-sizing results."),
        E("button", "gl-btn sm", "\u21BB Retry", {type: "button", on: {click: function () { fetchData(true); }}})
      ], {role: "alert"}));
    } else if (!ST.data || ST.data.state === "unconfigured" || ST.data.state === "empty") {
      var msg = (ST.data && ST.data.message) || 'No right-sizing results yet. Run "VM - right-sizing report" with a Report database credential.';
      root.appendChild(E("div", "rs-empty-box", [
        E("p", "rs-state", msg, {"data-rs-empty": "1"}),
        E("button", "gl-btn sm ghost", "Check again", {type: "button", on: {click: function () { fetchData(true); }}})
      ]));
    } else {
      var active = activeVms();
      var t = calcTotals(active);
      root.appendChild(scopeBar(t));
      var fb = fallbackBox();
      if (fb) root.appendChild(fb);
      if (ST.view === "map") renderMapView(root, active);
      else if (ST.view === "table") renderTableView(root, active);
      else renderLanesView(root, active);
      root.appendChild(howBox());
    }

    clear(ST.pane);
    ST.pane.appendChild(root);
    syncTickCues();
    if (mapHandle) mapHandle.mount();
    if (focusQ) {
      var qEl = ST.pane.querySelector(".rsb-q");
      if (qEl) { qEl.focus(); try { if (qSel !== null) qEl.setSelectionRange(qSel, qSel); } catch (e) {} }
    }
    window.scrollTo(0, y);
  }

  function fetchOneVm(id) {
    if (!ST.src || !id) return;
    var seq = vmFetchSeq;
    var url = ST.src + "?id=" + encodeURIComponent(id);
    fetch(url, {credentials: "same-origin", cache: "no-store"})
      .then(function (r) {
        return readJson(r).then(function (d) { return {ok: r.ok, d: d}; });
      })
      .then(isolated(function (res) {
        if (seq !== vmFetchSeq || ST.pendingVm !== id || !res.ok || !res.d || !res.d.vm || res.d.vm.id !== id) return;
        var row = res.d.vm;
        if (!ST.data || ST.data.state !== "ok") return;
        if (!Array.isArray(ST.data.vms)) ST.data.vms = [];
        if (!byId(row.id)) {
          ST.data.vms.push(row);
          notifyTab();
        }
        revealVm(row.id, true);
      }), isolated(function () {}));
  }

  function revealVm(id, noFetch) {
    var o = byId(id);
    if (!o) {
      if (!noFetch && ST.data && ST.data.state === "ok") fetchOneVm(id);
      return false;
    }
    ST.pendingVm = "";
    if (!inSite(o)) {
      ST.site = "ALL";
      if (ST.api && ST.api.setSite) ST.api.setSite("ALL");
    }
    ST.lane = o.lane;
    ST.cluster = "all";
    ST.source = "all";
    ST.conf = "all";
    ST.q = "";
    ST.verdict = "all";
    ST.pickedIds = null;
    ST.foldCluster[clusterKey(o)] = false;
    ST.moreCluster[clusterKey(o)] = true;
    if (ST.view !== "table") {
      var idx = (ST.view === "map" ? filteredVms() : laneRows(o.lane)).indexOf(o);
      if (idx >= ST.shown) ST.shown = idx + 1;
    }
    ST.openRows[o.id] = true;
    redraw();
    var node = document.getElementById("rs-vm-" + o.id);
    if (node && node.scrollIntoView) node.scrollIntoView({block: "center"});
    return true;
  }

  function busy() {
    return ST.pane && !ST.pane.hidden && (ST.pane.querySelector(".rsb-q:focus, .rs-detail, details[open], textarea:focus") ||
      (mapHandle && mapHandle.dragging()));
  }
  function isolated(fn) {
    return function () {
      try { return fn.apply(null, arguments); }
      catch (e) {
        var pane = ST.pane || document.querySelector('[data-pane="rightsize"]');
        if (pane) pane.textContent = "Could not display Right-sizing.";
        return null;
      }
    };
  }
  function fetchData(force) {
    if (!ST.src) return;
    if (ST.loading) {
      if (force) ST.refreshPending = true;
      return;
    }
    if (ST.loaded && !force) return;
    ST.loading = true;
    ST.err = "";
    if (!ST.loaded) redraw();
    fetch(ST.src, {credentials: "same-origin", cache: "no-store"})
      .then(function (r) {
        return readJson(r).then(function (d) {
          if (!r.ok) throw new Error((d && d.error) || ("HTTP " + r.status));
          return d;
        });
      })
      .then(isolated(function (d) {
        ST.data = d;
        var firstLoad = !ST.loaded;
        ST.loaded = true;
        ST.loading = false;
        // Prune ticks for VMs no longer present.
        var valid = Object.create(null);
        (d.vms || []).forEach(function (v) { valid[v.id] = true; });
        Object.keys(ST.ticks).forEach(function (k) { if (!valid[k]) delete ST.ticks[k]; });
        notifyTab();
        if (!busy()) redraw();
        if (firstLoad && ST.pendingVm) revealVm(ST.pendingVm);
      }), isolated(function () {
        ST.loading = false;
        ST.err = "Could not read right-sizing results.";
        notifyTab();
        if (!busy()) redraw();
      })).then(isolated(function () {
        if (ST.refreshPending) {
          ST.refreshPending = false;
          fetchData(true);
        }
      }));
  }

  window.addEventListener("resize", function () {
    clearTimeout(window.__rsResizeT);
    window.__rsResizeT = setTimeout(function () {
      if (narrow() !== lastNarrow) {
        lastNarrow = narrow();
        notifyTab();
        redraw();
      }
    }, 150);
  });

  var hooks = {
    init: function (src, api) {
      ST.src = src || "";
      ST.api = api || null;
      ST.site = (api && api.site) || "ALL";
      if (ST.src) fetchData(false);
    },
    render: function (pane) {
      ST.pane = pane;
      if (ST.src && !ST.loaded && !ST.loading && !ST.err) fetchData(false);
      if (!busy()) redraw();
    },
    setSite: function (site) {
      ST.site = site || "ALL";
      ST.cluster = "all";
      notifyTab();
      redraw();
    },
    refresh: function () {
      fetchData(true);
    },
    route: function (kind, id) {
      vmFetchSeq++;
      ST.pendingVm = kind === "vm" && id ? id : "";
      if (!ST.pendingVm) return;
      if (!ST.loaded) {
        if (!ST.loading) fetchData(false);
        return;
      }
      revealVm(id);
    },
    tabCount: function () {
      if (!ST.data || ST.data.state !== "ok") return null;
      var t = calcTotals(activeVms());
      return {n: t.toAct, full: t.toAct + " to act on", short: String(t.toAct)};
    }
  };
  window.SARightsize = {};
  Object.keys(hooks).forEach(function (key) { window.SARightsize[key] = isolated(hooks[key]); });
})();
