// 1.136.0: the ops wall's "Ops monitor" area (?area=monitor) - every node SolarWinds watches, up or down, by service group,
// compared with vCenter (roles/site_portal_stack/files/wall_fleet.py makes /api/wall/fleet). One board in every wall style (the
// style's colours and type): the services strip (server group verdict; click = the Spotlight), one square a node on a canvas (down: a
// red ring and its name; warning: amber with a notch; grey hollow: unmanaged; grey: no current data - never green),
// "Not up · worst first" with checkboxes, "SolarWinds vs vCenter", and a Spotlight that steps through the groups, problems first.
// A click on a node (a square, a row, a chip) opens its card: Copy text / picture / both, Save picture;
// Ctrl / Shift + click selects several, "Share selected to Teams" shares them at once. No HTML from strings (the page's CSP): the
// DOM is built node by node, every value from the answer goes in as text.
(function () {
  "use strict";
  var A = null, F = null, FAIL = "", LOADED_AT = 0, lastBoot = 0, lastSeq = 0, BUSY = false, VER = 0;
  var B = null, P = {};                       // the board (kept across the page's redraws, so an open card survives them) and its parts
  var SEL = Object.create(null), LAST_SEL = "", OV = null;          // no prototype: a key from the address (?node=) is only ever a node                    // the selection (node keys), the open card or list
  var SPOT = {g: null, left: 20, pausedUntil: 0}, DWELL = 20;
  var LAY = {blocks: [], S: 10, k: 1};
  var ST_WORD = {d: "DOWN", w: "WARN", p: "OFF", m: "UNMANAGED", x: "UNKNOWN", u: "UP"};
  var KIND = {g: "SolarWinds group", c: "custom property", n: "in SolarWinds, no group", v: "vCenter inventory only"};
  var DRAWER = {open: false, tab: "notup", selectMode: false, expanded: Object.create(null), otherOpen: false, netOpen: false, maybeOpen: false};
  var SITE_FLT = Object.create(null);
  var SVF = {query: "", issuesOnly: false};
  var GUID_RE = /^(?:(MAPS|GRP|AUTO)[-_])?([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$/i;

  function siteCodeOfName(name) {
    var s = String(name || "").trim().split(".")[0];
    var sub = s.slice(2, 6);
    return /^[a-z]{2}[0-9]{2}$/i.test(sub) ? sub.toLowerCase() : "";
  }
  function orderSiteCodes(codes, orderList) {
    var order = Array.isArray(orderList) && orderList.length ? orderList.map(function (x) { return String(x || "").toLowerCase(); }) : ["xa01", "xb02", "xc", "xd"];
    var keyOf = function (c) {
      var low = String(c || "").trim().toLowerCase();
      if (!low || low === "??") return [2, 0, "??"];
      for (var i = 0; i < order.length; i++) {
        if (low === order[i] || low.indexOf(order[i]) === 0) return [0, i, low];
      }
      return [1, 0, low];
    };
    return (codes || []).slice().sort(function (a, b) {
      var ka = keyOf(a), kb = keyOf(b);
      if (ka[0] !== kb[0]) return ka[0] - kb[0];
      if (ka[1] !== kb[1]) return ka[1] - kb[1];
      return ka[2].localeCompare(kb[2]);
    });
  }

  function isGuidGroup(name) {
    return GUID_RE.test(String(name || "").trim());
  }
  function shortGroupName(name) {
    var s = String(name || "").trim();
    var m = GUID_RE.exec(s);
    if (!m) return s;
    return (m[1] ? (m[1].toUpperCase() + "-") : "") + m[2].slice(0, 8) + "\u2026";
  }
  function ruleGlob(rule, fallback) {
    var raw = String(rule || fallback || "").trim();
    var idx = raw.indexOf(":");
    var kind = idx > 0 ? raw.slice(0, idx).toLowerCase() : "group";
    var pat = idx > 0 ? raw.slice(idx + 1).trim() : raw;
    if (kind !== "property") kind = "group";
    if (!pat) pat = fallback && fallback.indexOf(":") > 0 ? fallback.split(":")[1] : "*";
    var wild = pat.search(/[*?[\]]/);
    var prefix = wild >= 0 ? pat.slice(0, wild) : "";
    return {kind: kind, pat: pat, prefix: prefix, re: kind === "group" ? globToRe(pat) : null};
  }
  function stripRulePrefix(name, ruleObj) {
    var s = String(name || "").trim();
    if (ruleObj && ruleObj.prefix && s.toLowerCase().indexOf(ruleObj.prefix.toLowerCase()) === 0) {
      var trimmed = s.slice(ruleObj.prefix.length).trim();
      if (trimmed) return trimmed;
    }
    return s;
  }

  function h(t, c, k, a) { return A.h(t, c, k, a); }
  function W() { return A.W(); }
  function NOW() { return F ? F.now * 1000 + (A.frozen && frozen() ? 0 : performance.now() - F.receipt) : A.NOW(); }
  function current(until) { return Number.isFinite(until) && NOW() < until * 1000; }
  function frozen() { return A.frozen(); }
  function clear(e) { while (e.firstChild) e.removeChild(e.firstChild); return e; }
  function soon(fn) { requestAnimationFrame(function () { fn(); }); }      // after the layout (never the page's test queue)

  // ---------------------------------------------------------------- the answer
  function accept(a) {
    if (!Number.isSafeInteger(a.boot) || !Number.isSafeInteger(a.seq)) return false;
    if (a.boot < lastBoot || (a.boot === lastBoot && a.seq < lastSeq)) return false;
    lastBoot = a.boot; lastSeq = a.seq;
    return true;
  }
  function encoded(value) {
    var s = String(value);
    return encodeURIComponent(s.toWellFormed ? s.toWellFormed() :
      s.replace(/[\uD800-\uDBFF][\uDC00-\uDFFF]|[\uD800-\uDFFF]/g, function (m) { return m.length === 2 ? m : "\uFFFD"; }));
  }
  function globToRe(pat) {
    var s = String(pat || "").trim();
    if (!s || s === "(none)") return null;
    var re = s.replace(/[.+^${}()|[\]\\]/g, "\\$&").replace(/\*/g, ".*").replace(/\?/g, ".");
    return new RegExp("^" + re + "$", "i");
  }
  function parseGlobs(raw) {
    var list = Array.isArray(raw) ? raw : String(raw || "").split(",");
    return list.map(globToRe).filter(Boolean);
  }
  function isVmExcluded(n, res) {
    if (!res || !res.length || !n) return false;
    var vals = [n.name, n.model];
    return vals.some(function (v) {
      var s = String(v || "").trim();
      return s && res.some(function (re) { return re.test(s); });
    });
  }
  function url() { return A.src + "/fleet"; }
  function adapt(a) {
    var receipt = performance.now();
    var arr = function (x) { return Array.isArray(x) ? x : []; };
    var groups = arr(a.groups).map(function (g, i) { return {i: i, name: String(g[0] || ""), kind: g[1] || "g", verdict: g[3] || {}, nodes: []}; });
    var hosts = arr(a.hosts), models = arr(a.models), vcs = arr(a.vcs), vmw = a.vmw || {};
    var vmExRe = parseGlobs((a.cmp || {}).vm_exclude);
    var nodes = arr(a.nodes).filter(Array.isArray).map(function (r) {
      var n = {g: +r[0] || 0, name: String(r[1] == null ? "" : r[1]), ip: String(r[2] || ""), c: ST_WORD[r[3]] ? r[3] : "x", rt: typeof r[4] === "number" ? r[4] : null,
               loss: typeof r[5] === "number" ? r[5] : null, since: r[6] ? r[6] * 1000 : 0, exact: !!r[7], why: String(r[8] || ""), vm: vmw[r[9]] || "",
               host: hosts[r[10]] || "", vc: vcs[r[11]] ? String(vcs[r[11]][0]) : "", flags: String(r[12] || ""), key: String(r[13]), also: arr(r[14]),
               polled: typeof r[15] === "number" ? r[15] : null, said: String(r[16] || ""), model: models[r[17]] || "", vci: typeof r[11] === "number" ? r[11] : -1};
      n.verdict = r[18] || "unk"; n.until = r[19];
      var nmeta = (a.node_meta && a.node_meta[n.key]) || null;
      n.unmanaged = !!(nmeta && nmeta.unmanaged) || n.c === "m";
      n.unmanage_from = (nmeta && typeof nmeta.unmanage_from === "number") ? nmeta.unmanage_from : null;
      n.unmanage_until = (nmeta && typeof nmeta.unmanage_until === "number") ? nmeta.unmanage_until : null;
      n.down_since_src = (nmeta && nmeta.down_since_src) ? String(nmeta.down_since_src) : "";
      n.vcAt = (vcs[n.vci] || [])[1];
      n.vconly = n.flags.indexOf("v") >= 0;
      n.vmExcluded = isVmExcluded(n, vmExRe);
      if (n.vmExcluded) {
        n.vm = "";
        n.host = "";
        n.flags = n.flags.replace(/[na]/g, "");
      }
      return n;
    }).filter(function (n) { return !(n.vconly && n.vmExcluded); });
    // g.nodes: its squares (each node once, in its first group); g.members: every node in it (a node in two groups counts in both)
    groups.forEach(function (g) { g.members = []; });
    nodes.forEach(function (n) { var g = groups[n.g]; if (g) { g.nodes.push(n); g.members.push(n); } else n.g = -1; });
    nodes.forEach(function (n) { if (n.g >= 0) n.also.forEach(function (i) { if (groups[i] && i !== n.g) groups[i].members.push(n); }); });
    nodes = nodes.filter(function (n) { return n.g >= 0; });
    var siteRule = ruleGlob(a.site_from, "group:loc_*");
    var allG = a.all_groups && Array.isArray(a.all_groups.names) ? a.all_groups : null;
    var allGNames = allG ? allG.names : [];
    var allGByNode = allG && a.all_groups.by_node ? a.all_groups.by_node : {};
    var nodeProps = a.node_props && typeof a.node_props === "object" ? a.node_props : {};
    var hasSites = false;
    nodes.forEach(function (n) {
      var sites = [], seenSite = Object.create(null);
      if (siteRule.kind === "property") {
        var sval = String((nodeProps[n.key] && nodeProps[n.key].site) || "").trim();
        if (sval && !/^os_/i.test(sval) && !isGuidGroup(sval)) {
          sites.push(sval);
        }
      } else {
        var rawNames = [];
        if (allG && Array.isArray(allGByNode[n.key])) {
          allGByNode[n.key].forEach(function (gi) {
            if (typeof gi === "number" && allGNames[gi]) rawNames.push(String(allGNames[gi]));
          });
        } else {
          if (groups[n.g] && groups[n.g].name) rawNames.push(groups[n.g].name);
          n.also.forEach(function (gi) { if (groups[gi] && groups[gi].name) rawNames.push(groups[gi].name); });
        }
        rawNames.forEach(function (gn) {
          var s = String(gn || "").trim();
          if (!s || /^os_/i.test(s) || isGuidGroup(s)) return;
          if (siteRule.re && siteRule.re.test(s)) {
            var code = stripRulePrefix(s, siteRule);
            var cf = code.toLowerCase();
            if (code && !seenSite[cf]) {
              seenSite[cf] = 1;
              sites.push(code);
            }
          }
        });
      }
      var hsc = siteCodeOfName(n.name);
      if (hsc && !seenSite[hsc]) {
        sites.unshift(hsc);
      }
      sites = orderSiteCodes(sites, a.site_order);
      n.sites = sites;
      if (sites.length) hasSites = true;
    });
    var by = Object.create(null);
    nodes.forEach(function (n) { by[n.key] = n; });
    var resolvedServices = (a.resolved_services && Array.isArray(a.resolved_services.services)) ? a.resolved_services.services : null;
    if (resolvedServices) {
      resolvedServices.forEach(function (svc) {
        (svc.nodes || []).forEach(function (sn) {
          var nodeObj = by[sn.nid];
          if (nodeObj) {
            nodeObj._isVm = !!sn.is_vm;
            nodeObj._isInfra = !!sn.is_infra;
            if (!nodeObj._resolvedSvc && svc.name) nodeObj._resolvedSvc = svc.name;
            if (nodeObj._svcPri == null && svc.pri != null) nodeObj._svcPri = svc.pri;
            if (svc.is_unassigned || sn.source_kind === "unassigned" || String(svc.name || "").indexOf("Unassigned (") === 0) nodeObj._svcUnassigned = true;
            if (svc.id === "unknown" || svc.name === "Service Unknown") nodeObj._svcUnknown = true;
            if (!nodeObj._sourceKind && sn.source_kind) nodeObj._sourceKind = sn.source_kind;
            if (!nodeObj._sourceTag && sn.source_tag) nodeObj._sourceTag = sn.source_tag;
            if (!nodeObj._serviceHostGlob && sn.service_host_glob) nodeObj._serviceHostGlob = sn.service_host_glob;
            if (sn.is_infra) {
              nodeObj.vmExcluded = true;
              nodeObj.vm = "";
              nodeObj.host = "";
            }
          }
        });
      });
    }
    var networkEq = (a.network_equipment && typeof a.network_equipment === "object") ? a.network_equipment : null;
    if (networkEq && Array.isArray(networkEq.nodes)) {
      networkEq.nodes.forEach(function (nn) {
        var nodeObj = by[nn.nid];
        if (nodeObj) {
          nodeObj._isNetwork = true;
          nodeObj._networkClass = nn.network_class || "Other network";
          nodeObj._networkSummary = nn.network_summary || "";
          nodeObj._networkReasons = Array.isArray(nn.network_reasons) ? nn.network_reasons : [];
          nodeObj._resolvedSvc = "Network equipment";
        }
      });
    }
    var f = a.feed || {};
    var deadlines = nodes.map(function (n) { return n.until; }).concat(groups.map(function (g) { return g.verdict.valid_until; }))
      .filter(Number.isFinite).map(function (t) { return t * 1000; }).sort(function (a, b) { return a - b; });
    VER++;
    return {now: a.now, receipt: receipt, coverageUntil: (a.verdict || {}).valid_until, deadlines: deadlines, expired: 0, groups: groups, nodes: nodes, by: by, cmp: a.cmp || {}, counts: a.counts || {}, vcs: vcs, incomplete: arr(a.incomplete), notes: arr(a.notes),
            seconds: a.seconds || 60, feed: f, zone: a.zone || "UTC", title: a.title || "", enclave: a.enclave || "", group_by: a.group_by || "groups",
            groupsConfigured: !!a.groups_configured, serviceFrom: a.service_from || "group:svc_*", siteFrom: a.site_from || "group:loc_*", hasSites: hasSites,
            siteOrder: arr(a.site_order), resolvedServices: resolvedServices, networkEquipment: networkEq, infraHosts: arr(a.infra_hosts),
            vmRule: (a.cmp || {}).vm_rule || "", vmExclude: (a.cmp || {}).vm_exclude || "", late: +a.late || 180, stale: +a.stale || 600};
  }
  async function load(first) {
    if (BUSY) return;
    BUSY = true;
    var timeout, requested = performance.now();
    try {
      var opts = {headers: {Accept: "application/json"}, credentials: "same-origin", cache: "no-store"};
      if (typeof AbortController === "function") {
        var controller = new AbortController();
        opts.signal = controller.signal;
        timeout = setTimeout(function () { controller.abort(); }, 60000);
      }
      var res = await fetch(url(), opts);
      if (res.status !== 200) {
        var error = new Error("HTTP " + res.status);
        if (res.json) {
          var body = await res.json();
          error.boot = body && body.boot; error.seq = body && body.seq;
        }
        throw error;
      }
      var a = await res.json();
      if (!a || !Array.isArray(a.nodes) || !Array.isArray(a.groups)) throw new Error("invalid fleet answer");
      if (!Number.isFinite(a.now)) throw new Error("missing fleet time");
      if (!accept(a)) return;
      F = adapt(a);
      F.receipt = requested;  // Time in transit counts against the server's deadlines.
      FAIL = ""; LOADED_AT = performance.now();
      Object.keys(SEL).forEach(function (k) { if (!F.by[k]) delete SEL[k]; });
      if (A && A.S.area === "monitor") { refresh(); firstOpen(); }
      else if (A && A.render) A.render();
    } catch (e) {
      if (e && Number.isSafeInteger(e.seq) && !accept(e)) return;
      FAIL = (e && e.message) || "not reachable";
      if (A && A.S.area === "monitor") refresh();
    } finally { clearTimeout(timeout); BUSY = false; }
  }

  // ---------------------------------------------------------------- the one rule: green only when current
  // freshness from the rows on screen: their own answer's read times (never the wall's other poll), the portal reachable,
  // this answer fetched; LATE / STALE as the answer says (SolarWinds: stretched with portal_wall_monitor_seconds)
  function age(asof) { return asof == null ? null : Math.max(0, (NOW() - asof * 1000) / 1000); }
  function fr(asof, state, late, stale) {
    if (FAIL || A.unreach() || state !== "ok" || asof == null) return "stale";
    var a = age(asof);
    return a >= stale ? "stale" : a >= late ? "late" : "ok";
  }
  function swFresh() {                 // the worse of this answer's own read and the wall's newer word on SolarWinds
    if (!F) return "stale";
    var a = fr(F.feed.asof, F.feed.state, F.late, F.stale);
    if (A.feed("sw:fleet")) return worse(a, A.feedFresh("sw:fleet"));
    return W() && W().feeds ? "stale" : a;
  }
  var RK = {ok: 0, late: 1, stale: 2};
  function worse(a, b) { return RK[b] > RK[a] ? b : a; }
  function vcFreshI(i) {                // the worse of this answer's read of that vCenter and the wall's newer word on it
    var v = F && F.vcs[i];
    if (!v) return "stale";
    var a = fr(v[1], v[2], (W() && W().late) || 180, (W() && W().stale) || 600);
    return A.feed("vc:" + v[0]) ? worse(a, A.feedFresh("vc:" + v[0])) : a;
  }
  // a vCenter-only VM: its vCenter's read, and SolarWinds' (that it is not in SolarWinds is only known from a current read)
  function fresh(n) { return n.vconly ? worse(vcFreshI(n.vci), swFresh()) : swFresh(); }
  function sig() {
    var k = VER + "|" + FAIL + "|" + (A.unreach() ? 1 : 0);
    if (F) {
      var now = NOW();
      while (F.expired < F.deadlines.length && F.deadlines[F.expired] <= now) F.expired++;
    }
    var x = [k, swFresh(), F && F.expired];
    (F ? F.vcs : []).forEach(function (v, i) { x.push(vcFreshI(i)); });
    return x.join(",");
  }
  // what a node is drawn as: up (green, only when its source is current), down, warn, off (hollow grey), unk (grey),
  // lastdown / lastwarn (its source not current: grey, "last known")
  function inventoriesCurrent() {
    return F.vcs.every(function (v, i) { return vcFreshI(i) === "ok"; });
  }
  function shown(n) {
    if (n.vconly) return "info";
    if (n.c === "p" && !n.vmExcluded && !inventoriesCurrent()) return "unk";
    if (n.verdict !== "unk" && swFresh() === "ok" && current(n.until)) return n.verdict;
    if (n.c === "d") return "lastdown";
    if (n.c === "w") return "lastwarn";
    return "unk";
  }
  var RANK = {down: 0, warn: 1, lastdown: 2, lastwarn: 3, unk: 4, off: 5, up: 6};
  function statusWord(n, s) {
    if (s === "off") return n.c === "m" ? "UNMANAGED" : "POWERED OFF";
    return {info: "INFO", up: "UP", unk: "UNKNOWN", down: "DOWN", warn: "WARN", lastdown: "LAST KNOWN DOWN", lastwarn: "LAST KNOWN WARN"}[s];
  }
  function sevOf(s) { return s === "down" ? "crit" : s === "warn" ? "warn" : s === "up" ? "ok" : s === "off" ? "off" : "stale"; }
  // a group's state from every member (a node in two groups counts in both), kept until the data or a source's freshness changes
  function gState(g) {
    if (g.kind === "v") return {st: "info", label: "information only", up: 0, down: 0, warn: 0, n: coverageCurrent() ? g.verdict.total : "–"};
    var v = g.verdict, usable = swFresh() === "ok" && current(v.valid_until) && (!v.powered_off || inventoriesCurrent());
    return {st: usable ? v.state : "stale", label: usable ? v.label : "not current",
            up: usable ? v.up : 0, down: usable ? v.down : 0, warn: usable ? v.warn : 0, n: v.total || 0};
  }
  function svcOf(n) {
    if (n && n._resolvedSvc) return n._resolvedSvc;
    var g = F.groups[n.g];
    if (!g) return "";
    if (g.kind === "n") return "no group";
    var svcRule = ruleGlob(F.serviceFrom || "group:svc_*", "group:svc_*");
    var isSvc = function (nm) { return svcRule.kind === "group" && svcRule.re ? svcRule.re.test(String(nm || "").trim()) : /^svc_/i.test(String(nm || "").trim()); };
    var raw = g.name;
    if (F.group_by === "groups" && !isSvc(g.name)) {
      var alt = (n.also || []).map(function (i) { return F.groups[i]; }).find(function (ag) { return ag && ag.name && isSvc(ag.name); });
      if (alt) raw = alt.name;
    }
    return serviceDisplay(raw, svcRule).label || raw;
  }
  function hm(ms) { return A.hm(ms); }
  function nodeDowntimeTxt(n) {
    var sh = typeof window !== "undefined" ? window.SAWallShare : null;
    if (!sh || typeof sh.nodeDowntime !== "function" || !n) return "";
    var s = shown(n);
    var isUnmgd = !!(n.unmanaged || n.c === "m");
    var isDown = !isUnmgd && (s === "down" || s === "lastdown");
    if (!isDown && !isUnmgd) return "";
    return sh.nodeDowntime({
      status: isUnmgd ? "unmgd" : "down",
      unmanaged: isUnmgd,
      since: n.since || null,
      exact: n.exact,
      down_since_src: n.down_since_src || "",
      unmanage_from: n.unmanage_from,
      unmanage_until: n.unmanage_until
    }, NOW());
  }
  function phrase(n) {
    var s = shown(n), d = n.since ? A.dur(NOW() - n.since) : "";
    var dt = nodeDowntimeTxt(n);
    if (dt) {
      if (s === "lastdown") return dt + (n.vconly ? "" : " · " + pollText(n));
      return dt;
    }
    var since = n.since ? " (since " + hm(n.since) + (n.exact ? "" : " or earlier") + ")" : " (since not known yet)";
    if (s === "info") return "vCenter inventory only";
    if (s === "unk") return "unknown - no current data";
    if (s === "lastdown" || s === "lastwarn") return statusWord(n, s).toLowerCase() + (n.vconly ? "" : " · " + pollText(n));
    if (s === "down") return "down" + (d ? (n.exact ? " " : " at least ") + d : "") + since;
    if (s === "warn") return (n.why || "warning") + (d ? " (" + d + (n.exact ? "" : "+") + ", since " + hm(n.since) + (n.exact ? "" : " or earlier") + ")" : "");
    if (s === "up") return "up" + (n.rt != null ? " · " + n.rt + " ms" : "");
    return n.why || ST_WORD[n.c].toLowerCase();
  }
  function agoS(asof) { return asof == null ? "never read" : A.ago(age(asof)); }
  function staleText() {
    if (FAIL) return "the Ops monitor answer could not be read (" + FAIL + ") - the last one shown";
    if (A.unreach()) return "the portal is not answering - the last answer shown";
    var f = F.feed, fv = swFresh();
    if (fv === "ok") return "";
    if (!f.asof) return "SolarWinds not read yet" + (f.why ? ": " + f.why : "");
    return "SolarWinds last read " + agoS(f.asof) + (f.state !== "ok" && f.why ? " - " + f.why : "") + (fv === "late" ? " (late)" : "");
  }
  function srcOf(n) { return n.vconly ? {name: "vCenter " + n.vc, asof: (F.vcs[n.vci] || [])[1]} : {name: "SolarWinds", asof: F.feed.asof}; }
  function pollText(n) { return n.polled == null ? "SolarWinds last poll unknown" : "SolarWinds last polled " + hm(n.polled * 1000); }
  function vmText(n) {
    var freshness = vcFreshI(n.vci);
    return n.vm && (n.vm + ", as of " + (n.vcAt == null ? "unknown" : hm(n.vcAt * 1000)) +
      (freshness === "ok" ? "" : freshness === "late" ? " (LATE)" : " (NOT CURRENT)"));
  }
  function share(n) {
    var s = shown(n);
    var word = n.unmanaged ? "UNMANAGED" : statusWord(n, s);
    if (!n.vconly && !n.unmanaged && (s === "lastdown" || s === "lastwarn")) word = (s === "lastdown" ? "DOWN" : "WARN") + " - last known, " + pollText(n);
    var sh = typeof window !== "undefined" ? window.SAWallShare : null;
    var dt = nodeDowntimeTxt(n);
    var sinceLocal, durText;
    if (dt && sh) {
      if (n.unmanaged) {
        var fm = sh.toEpochMs(n.unmanage_from);
        var um = sh.toEpochMs(n.unmanage_until);
        sinceLocal = fm ? sh.fmtBerlinTime(fm) : "not known";
        durText = dt;
      } else {
        var isLup = n.down_since_src === "LastSystemUpTimePollUtc";
        sinceLocal = (n.since && n.exact) ? ((isLup ? "last answered " : "") + sh.fmtBerlinTime(n.since)) : "start time not known";
        durText = (n.since && n.exact) ? ((isLup ? "about " : "") + sh.fmtCompactDur(Math.max(0, (NOW() - n.since) / 1000))) : "start time not known";
      }
    } else {
      sinceLocal = n.since ? ((A && A.when ? A.when(n.since) : hm(n.since)) + (n.exact ? "" : " or earlier"))
        : (s === "up" || s === "off" || s === "info" ? "\u2014" : "not known");
      durText = n.since ? (A.dur(Math.max(0, NOW() - n.since)) + (n.exact ? "" : "+")) : "\u2014";
    }
    var serverStr = (n.ip && n.host) ? (n.ip + " / " + n.host) : (n.ip || n.host || "no IP");
    return {st: word, sev: sevOf(s), name: n.name, svc: svcOf(n), pri: n._svcPri,
            is_unassigned: !!n._svcUnassigned, is_unknown: !!n._svcUnknown,
            ip: n.ip, host: n.host || "", server: serverStr,
            since: n.since || 0, exact: !!n.exact, downSince: sinceLocal, downFor: durText,
            downSec: n.since ? Math.max(0, Math.round((NOW() - n.since) / 1000)) : null,
            unmanaged: !!n.unmanaged, unmanage_from: n.unmanage_from, unmanage_until: n.unmanage_until,
            downtime: dt, phrase: phrase(n), loss: n.loss, vc: vmText(n),
            said: sevOf(s) === "stale" ? phrase(n) : n.why, up: s === "up" || s === "off"};
  }
  function ctx(L, kind) {
    var w = W(), z = F.zone || "UTC", day = "", bulk = kind === "bulk", one = L.length === 1 && !bulk ? L[0] : null;
    try { day = new Intl.DateTimeFormat("en-GB", {timeZone: z, day: "2-digit", month: "short"}).format(new Date(NOW())); } catch (e) { day = ""; }
    var base = location.origin + A.src.replace(/api\/wall$/, "wall") + "?area=monitor";
    var src = one ? srcOf(one) : null, vco = L.some(function (n) { return n.vconly; }), sw = L.some(function (n) { return !n.vconly; });
    var notCur = L.filter(function (n) { var s = shown(n); return fresh(n) !== "ok" || s === "lastdown" || s === "lastwarn" || s === "unk"; });
    var stale = !notCur.length ? "" : notCur.some(function (n) { return !n.vconly; }) && swFresh() !== "ok" ? staleText() :
      notCur.some(function (n) { return n.vconly && fresh(n) !== "ok"; }) ? "vCenter " + notCur.filter(function (n) { return n.vconly; })[0].vc + " not current - the last known state" :
      notCur.some(function (n) { return n.flags.indexOf("o") >= 0; }) ? "SolarWinds itself has not polled some of these lately - their state is not current" :
      F.incomplete.length ? "the read is not whole: " + F.incomplete[0] :
      "a source of these is not current - the last known state";
    return {site: w.enclave || "", stamp: hm(NOW()), day: day, zone: A.zoneName(), tz: z, bulk: bulk,
            src: one ? src.name + (one.vconly ? "" : " every " + F.seconds + " s") : (sw ? "SolarWinds every " + F.seconds + " s" : "") + (sw && vco ? " · " : "") + (vco ? "vCenter (VMs not in SolarWinds)" : ""),
            asof: src && src.asof ? hm(src.asof * 1000) : hm(NOW()), link: one ? base + "&node=" + encoded(one.key) : base, stale: stale};
  }

  // ---------------------------------------------------------------- the board
  function setDrawer(open, tab) {
    DRAWER.open = !!open;
    if (tab) DRAWER.tab = tab;
    if (P.drawerOv) P.drawerOv.classList.toggle("on", DRAWER.open);
    if (P.drawer) {
      P.drawer.classList.toggle("on", DRAWER.open);
      P.drawer.setAttribute("aria-hidden", DRAWER.open ? "false" : "true");
    }
    if (P.panelsBtn) P.panelsBtn.setAttribute("aria-expanded", DRAWER.open ? "true" : "false");
    setDrawerTab(DRAWER.tab);
    if (DRAWER.open && DRAWER.tab === "notup") soon(fitList);
    if (DRAWER.open && DRAWER.tab === "spot") soon(drawGrid);
  }
  function setDrawerTab(tab) {
    DRAWER.tab = tab || "notup";
    if (P.drawerTabs) {
      P.drawerTabs.forEach(function (b) {
        var on = b.getAttribute("data-tab") === DRAWER.tab;
        b.classList.toggle("is-on", on);
        b.setAttribute("aria-selected", on ? "true" : "false");
      });
    }
    if (P.drawerPanes) {
      Object.keys(P.drawerPanes).forEach(function (k) {
        P.drawerPanes[k].classList.toggle("is-on", k === DRAWER.tab);
      });
    }
  }
  function build() {
    B = h("div", "wx wx-fleet", null, {"aria-label": "Ops monitor"});
    P.title = h("b", "", ["Ops monitor"]);
    P.small = h("small", "", [""]);
    P.site = h("span", "fl-site", [""]);
    P.pills = h("div", "fl-pills", null, {"aria-live": "polite"});
    P.src = h("div", "fl-src");
    P.panelsBtn = h("button", "btn fl-panels-btn", ["Panels"], {
      type: "button",
      "aria-expanded": "false",
      "aria-controls": "flDrawer",
      title: "Open Not up, SolarWinds vs vCenter, and Spotlight drawer"
    });
    P.clock = h("span", "wx-clock", [h("b", "", [""]), h("small", "", [""])]);
    P.logo = h("span", "fl-logo");
    B.appendChild(h("header", "fl-hd", [P.logo, h("div", "fl-ttl", [P.small, P.title]), P.site, P.pills, P.src, P.panelsBtn, P.clock]));
    P.ban = h("div", "fl-ban", null, {role: "status"});
    B.appendChild(P.ban);

    var cp = getCopy();
    var mkFleetShare = cp && (cp.createShareControl || cp.createSplitControl);
    P.boardSelBtn = h("button", "btn fl-selmode-btn", ["Select nodes"], {type: "button", "aria-pressed": "false", title: "Toggle node selection mode across groups"});
    P.boardSelAllDown = h("button", "btn", ["Select all down"], {type: "button"});
    P.boardSelCount = h("span", "selc", ["0 selected"], {"aria-live": "polite"});
    P.boardClr = h("button", "btn lnk", ["Clear"], {type: "button", hidden: true});
    P.boardShare = mkFleetShare ? mkFleetShare({
      cls: "pri fl-board-share", scope: "all", withCount: true, count: 0,
      title: "Share selected or Not up nodes to Teams (picture card + text)",
      ariaLabel: "Share to Teams",
      isEmpty: function () { return !(selected().length || notUpList().length); },
      onShare: function (btn, finish) {
        var sel = selected(), L = sel.length ? sel : notUpList();
        if (!L.length) { finish(); return Promise.resolve(); }
        return copyNodesList(L, "both", btn, P.boardCopyBar, finish);
      }
    }) : null;
    P.boardCopyBar = cp && cp.createFeedbackBar ? cp.createFeedbackBar() : h("div", "copy-bar", null, {hidden: true});
    P.boardBar = h("div", "fl-board-bar", [
      P.boardSelBtn, P.boardSelAllDown, P.boardShare, P.boardSelCount, P.boardClr,
      h("span", "cue fl-click", ["Click any tile for details · Ctrl/Shift-click or tick to select"])
    ]);
    B.appendChild(P.boardBar);
    B.appendChild(P.boardCopyBar);

    P.ctxBar = h("div", "fl-ctx-bar");
    P.svc = h("div", "fl-svc fl-board");
    P.cv = h("canvas", "fl-cv", null, {role: "img", "aria-label": "Every node as a square, by service group"});
    P.tip = h("div", "fl-tip", null, {role: "tooltip"});
    P.gw = h("div", "fl-gw", [P.cv, P.tip]);
    P.gcue = h("span", "cue fl-click", ["each square = one node · click for its card · Ctrl+click to select"]);
    var left = h("section", "fl-panel fl-left", [
      h("div", "ph", [h("h3", "", ["Services & groups"]), h("span", "cue", [h("span", "", [""], {id: "flSvcCue"}), h("span", "fl-click", [" · click 0-down row to expand"])])]),
      P.ctxBar,
      P.svc
    ]);

    P.ncount = h("span", "cue", [""]);
    P.selall = h("button", "btn", ["Select all down"], {type: "button", title: "Tick every node that is down now"});
    P.selc = h("span", "selc", ["0 selected"], {"aria-live": "polite"});
    P.clr = h("button", "btn lnk", ["Clear"], {type: "button", title: "Untick every node", hidden: true});
    P.selcue = h("span", "srv-sel-cue fl-click", ["Tick or Space to select · Shift+click range"]);
    P.copyBar = cp && cp.createFeedbackBar ? cp.createFeedbackBar() : h("div", "copy-bar", null, {hidden: true});
    P.copyAll = mkFleetShare ? mkFleetShare({
      cls: "pri fl-copy-all", scope: "all", withCount: true, count: 0,
      title: "Share shown or selected Not up nodes to Teams (picture card + text)",
      ariaLabel: "Share Not up nodes to Teams",
      isEmpty: function () { return !(selected().length || notUpList().length); },
      onShare: function (btn, finish) {
        var sel = selected(), L = sel.length ? sel : notUpList();
        if (!L.length) { finish(); return Promise.resolve(); }
        return copyNodesList(L, "both", btn, P.copyBar, finish);
      }
    }) : null;
    P.evs = h("div", "fl-evs");
    P.more = h("button", "fl-more", [""], {type: "button", hidden: true, title: "Every node not up, with checkboxes"});
    var list = h("section", "fl-panel fl-list", [h("div", "ph", [h("h3", "", ["Not up · worst first"]), P.ncount]),
      h("div", "evh", [P.selall, P.copyAll, P.selc, P.clr, P.selcue]), P.evs, P.more, P.copyBar]);
    P.cmp = h("div", "fl-cmp");
    P.cmpcue = h("span", "cue", [""]);
    var cmp = h("section", "fl-panel fl-cov", [h("div", "ph", [h("h3", "", ["SolarWinds vs vCenter"]), P.cmpcue]), P.cmp]);
    P.sph = h("h3", "", ["Spotlight"]);
    P.spcue = h("span", "cue", [""]);
    P.dw = h("i");
    P.prev = h("button", "stp", ["◀"], {type: "button", title: "The group before (←)"});
    P.next = h("button", "stp", ["▶"], {type: "button", title: "The next group (→)"});
    P.chips = h("div", "fl-chips");
    var spot = h("section", "fl-panel fl-spot", [h("div", "ph", [P.sph, P.spcue, h("span", "stps", [P.prev, P.next])]), h("div", "dwell", [P.dw], {"aria-hidden": "true"}), P.chips,
      h("div", "fl-spot-grid-wrap", [h("div", "ph", [h("h4", "", ["Every node, by service group"]), P.gcue]), P.gw])]);

    B.appendChild(h("div", "fl-main is-fullwidth", [left]));

    var tNotUp = h("button", "fl-dtab is-on", ["Not up"], {type: "button", role: "tab", "aria-selected": "true", "data-tab": "notup"});
    var tCmp = h("button", "fl-dtab", ["SW vs vCenter"], {type: "button", role: "tab", "aria-selected": "false", "data-tab": "cmp"});
    var tSpot = h("button", "fl-dtab", ["Spotlight"], {type: "button", role: "tab", "aria-selected": "false", "data-tab": "spot"});
    P.drawerTabs = [tNotUp, tCmp, tSpot];
    P.drawerClose = h("button", "fl-dclose", ["×"], {type: "button", "aria-label": "Close panels drawer", title: "Close (Esc)"});
    var paneNotUp = h("div", "fl-tab-pane is-on", [list], {"data-pane": "notup"});
    var paneCmp = h("div", "fl-tab-pane", [cmp], {"data-pane": "cmp"});
    var paneSpot = h("div", "fl-tab-pane", [spot], {"data-pane": "spot"});
    P.drawerPanes = {notup: paneNotUp, cmp: paneCmp, spot: paneSpot};
    P.drawer = h("aside", "fl-drawer", [
      h("div", "fl-drawer-hd", [h("strong", "", ["Panels"]), P.drawerClose]),
      h("div", "fl-drawer-tabs", P.drawerTabs, {role: "tablist"}),
      h("div", "fl-drawer-body", [paneNotUp, paneCmp, paneSpot])
    ], {id: "flDrawer", role: "dialog", "aria-label": "Ops monitor panels", "aria-hidden": "true"});
    P.drawerOv = h("div", "fl-drawer-ov", null, {role: "presentation"});
    B.appendChild(P.drawerOv);
    B.appendChild(P.drawer);

    P.ft = h("footer", "fl-ft");
    B.appendChild(P.ft);
    P.ov = h("div", "fl-ov", null, {role: "presentation"});
    B.appendChild(P.ov);
    P.probe = h("span", "fl-probe", null, {"aria-hidden": "true"});
    B.appendChild(P.probe);
    wire();
  }
  function render(api, stage) {
    A = api;
    if (!B) { build(); load(true); }
    else if (performance.now() - LOADED_AT > 30000) load(false);          // back on the area after a while: read it again at once
    stage.appendChild(B);
    refresh();
  }
  function fitted(k) { LAY.k = k || 1; if (A && A.S.area === "monitor") soon(drawGrid); }

  function refresh() {
    LASTSIG = A ? sig() : "";
    if (!B || !A || !W()) return;
    var w = W();
    clear(P.logo);
    if (A.logo) P.logo.appendChild(h("span", "wx-logo", [h("img", "", null, {src: A.logo, alt: w.title || "Logo"})]));
    else P.logo.appendChild(h("span", "wx-logo badge", [h("b", "", [((w.title || "O").charAt(0) || "O").toUpperCase()])], {"aria-hidden": "true"}));
    P.small.textContent = (w.title || "Ops center") + " · " + A.styleName();
    P.site.textContent = w.enclave || "";
    P.site.hidden = !w.enclave;
    P.clock.firstChild.textContent = A.hms(NOW());
    P.clock.lastChild.textContent = A.zoneName();
    srcs();
    if (!F) {
      clear(P.pills); clear(P.svc); clear(P.evs); clear(P.cmp); clear(P.chips); clear(P.ft);
      P.ban.className = "fl-ban on"; P.ban.textContent = FAIL ? "The Ops monitor area could not be read: " + FAIL + ". It tries again every 30 s." : "Reading SolarWinds…";
      return;
    }
    if (P.panelsBtn) {
      var nc = notUpList().length;
      P.panelsBtn.textContent = nc ? ("Panels (" + nc + ")") : "Panels";
    }
    pills(); banner(); services(); notUp(); compare(); spotlight(); footer();
    if (P.tip) P.tip.classList.remove("on");
    if (OV && OV.kind === "list") openList(OV.title, OV.filter, OV.note, OV.limit);
    else if (OV) {
      var current = OV.keys.map(function (k) { return F.by[k]; }).filter(Boolean);
      if (current.length) openCard(current, OV.kind, true);
      else closeOv();
    }
    soon(drawGrid);
  }
  function srcs() {
    clear(P.src);
    var mk = function (fk, name, ref, why) {
      var e = h("span", "fd", [h("i"), h("span", "", [name + " "]), h("b", "age", [""])],
                {"data-d": "feed:" + fk, tabindex: "0", role: "button", title: name + (why ? " - " + why : "") + " · read by the portal itself · click for the source's card"});
      e.setAttribute("data-fl-age", ref);
      return e;
    };
    if (!F) return;
    P.src.appendChild(mk("sw:fleet", "SolarWinds", "sw", F.feed.why));
    F.vcs.forEach(function (v, i) { P.src.appendChild(mk("vc:" + v[0], "vCenter " + String(v[0]).split(".")[0], "vc" + i, "")); });
    ages();
  }
  // each source's age, as the wall's rule says it: "35 s", LATE, NOT CURRENT - from the Ops monitor answer's own read times (ticks every second)
  function ages() {
    if (!F) return;
    P.src.querySelectorAll("[data-fl-age]").forEach(function (e) {
      var r = e.getAttribute("data-fl-age"), i = r === "sw" ? -1 : +r.slice(2), asof = i < 0 ? F.feed.asof : (F.vcs[i] || [])[1];
      var fv = i < 0 ? swFresh() : vcFreshI(i), ag = asof != null ? A.ago(age(asof)).replace(" ago", "") : "never read";
      e.className = "fd " + fv;
      e.lastChild.textContent = fv === "ok" ? ag : fv === "late" ? "LATE " + ag : "NOT CURRENT" + (asof != null ? " · " + ag : "");
    });
  }
  function counts() {
    var c = {down: 0, warn: 0, up: 0, off: 0, unk: 0, lastdown: 0, lastwarn: 0}, seen = {};
    F.nodes.forEach(function (n) { if (!n.vconly && !seen[n.key]) { seen[n.key] = 1; c[shown(n)]++; } });
    return c;
  }
  function pills() {
    var c = counts(), last = c.lastdown + c.lastwarn;
    clear(P.pills);
    var p = function (cls, st, txt, title, tabTarget) {
      var attrs = {title: title};
      if (tabTarget) { attrs.tabindex = "0"; attrs.role = "button"; attrs["data-open-drawer"] = tabTarget; }
      return h("span", "pill " + cls + (tabTarget ? " is-btn" : ""), [A.word(st, txt)], attrs);
    };
    add(P.pills, [
      p("c" + (c.down ? " on" : ""), c.down ? "crit" : "off", c.down + " down", "nodes down now (SolarWinds) · click for Not up panel", "notup"),
      p("w" + (c.warn ? " on" : ""), c.warn ? "warn" : "off", c.warn + " warning", "packet loss or slow answers · click for Not up panel", "notup"),
      p("o", c.up ? "ok" : "off", c.up.toLocaleString("en") + " up", "up, from a current read", ""),
      p("g", "off", c.off + " off", "powered off or unmanaged", ""),
      c.unk || last ? p("s", "stale", (c.unk + last).toLocaleString("en") + " no current data", "grey: no current read - never green" + (last ? " · " + last + " of them last known not up (in the Not up list)" : ""), "notup") : null]);
  }
  function add(e, kids) { return A.add(e, kids); }
  function banner() {
    var t = staleText(), inc = F.incomplete;
    P.ban.className = "fl-ban" + (t || inc.length ? " on" : "");
    clear(P.ban);
    if (t) add(P.ban, [A.word("stale", "NOT CURRENT"), h("span", "", [t + " - grey = no current data; nothing here is green until SolarWinds is read again."])]);
    else if (inc.length) add(P.ban, [A.word("stale", "NOT WHOLE"), h("span", "", [inc.slice(0, 2).join(" · ") + " - the area is not shown OK until the read is whole."])]);
    else if (F.notes.length) { P.ban.className = "fl-ban on note"; add(P.ban, [A.word("off", "NOTE"), h("span", "", [F.notes.slice(0, 2).join(" · ")])]); }
  }
  function makeGroupShareBtn(g, nodes) {
    var shareBtn = h("button", "btn fl-grp-share", ["Share (" + nodes.length + ")"], {type: "button", title: "Share " + shortGroupName(g.name) + " (" + nodes.length + ") to Teams"});
    shareBtn.addEventListener("click", function (ev) {
      ev.stopPropagation();
      if (nodes.length) copyNodesList(nodes, "both", shareBtn, P.boardCopyBar || P.copyBar);
    });
    return shareBtn;
  }
  function makeTileGrid(nodes, g) {
    var grid = h("div", "fl-tgrid");
    var ordered = (nodes || []).slice().sort(nodeOrder);
    ordered.forEach(function (n) {
      var st = shown(n), sel = !!SEL[n.key];
      var cls = "fl-ntile st-" + (st === "up" ? "up" : st === "warn" || st === "lastwarn" ? "warn" : st === "down" || st === "lastdown" ? "down" : st === "off" ? "off" : "stale") + (sel ? " is-sel" : "");
      var sym = st === "down" || st === "lastdown" ? "\u2715 " : st === "warn" || st === "lastwarn" ? "! " : st === "unk" ? "? " : st === "off" ? "\u2013 " : "";
      var siteCode = n.sites && n.sites.length ? n.sites[0] : "";
      var isVm = (n._isVm === true) || (n._isVm === undefined && !!n.vm && !n.vmExcluded && !n._isInfra);
      var swGrp = (g && g.swGroupByKey && g.swGroupByKey[n.key]) || "";
      var hostGlob = (g && g.hostGlobByKey && g.hostGlobByKey[n.key]) || (n._sourceKind === "service_hosts" ? (n._serviceHostGlob || "portal_wall_service_hosts") : "");
      var tipTxt = n.name + (siteCode ? " (" + siteCode + ")" : "") + (n.ip ? " \u00b7 " + n.ip : "") + (isVm ? " \u00b7 VM" : "") + (hostGlob ? " \u00b7 from portal_wall_service_hosts: " + hostGlob : (swGrp ? " \u00b7 from SolarWinds group: " + swGrp : "")) + " \u00b7 " + phrase(n);
      var kids = [h("span", "fl-nt-dot", null), h("span", "fl-nt-nm", [(sym ? sym : "") + n.name])];
      if (siteCode) kids.push(h("span", "fl-nt-site", [siteCode]));
      if (isVm) kids.push(h("span", "fl-nt-kind is-vm", ["VM"]));
      if (hostGlob) {
        kids.push(h("span", "fl-nt-src is-host", ["from portal_wall_service_hosts"], {
          title: "from portal_wall_service_hosts: " + hostGlob
        }));
      } else if (swGrp) {
        kids.push(h("span", "fl-nt-src is-sw", ["from SolarWinds group"], {
          "data-sw-group-tag": "1",
          "data-raw-group": swGrp,
          title: "from SolarWinds group: " + swGrp
        }));
      }
      var tb = h("button", cls, kids, {
        type: "button",
        "data-k": n.key,
        title: tipTxt,
        "aria-label": n.name + (siteCode ? " at " + siteCode : "") + ": " + statusWord(n, st) + " · " + phrase(n),
        "aria-pressed": sel ? "true" : "false"
      });
      tb.addEventListener("click", function (ev) {
        ev.stopPropagation();
        if (DRAWER.selectMode || ev.ctrlKey || ev.metaKey || ev.shiftKey) {
          if (SEL[n.key]) delete SEL[n.key];
          else SEL[n.key] = 1;
          LAST_SEL = n.key;
          services(); notUp(); drawGrid();
        } else {
          openCard([n]);
        }
      });
      grid.appendChild(tb);
    });
    return grid;
  }
  function makeHealthBar(c, isStale) {
    var bar = h("div", "fl-hbar", null, {"aria-hidden": "true"});
    var tot = Math.max(1, c.n || 1);
    var addSeg = function (cls, cnt) {
      if (!cnt) return;
      var seg = h("span", "fl-hseg " + cls);
      if (seg.style) seg.style.width = ((cnt / tot) * 100).toFixed(2) + "%";
      bar.appendChild(seg);
    };
    addSeg("is-down", c.down);
    addSeg("is-warn", c.warn);
    if (isStale) addSeg("is-stale", c.up + (c.unk || 0));
    else {
      addSeg("is-up", c.up);
      addSeg("is-stale", c.unk || 0);
    }
    addSeg("is-off", c.off || 0);
    return bar;
  }
  function siteSummaryOfGroup(g) {
    var bySite = Object.create(null);
    var members = g.members || g.nodes || [];
    members.forEach(function (n) {
      var list = n.sites && n.sites.length ? n.sites : [];
      var st = shown(n);
      list.forEach(function (sc) {
        if (!bySite[sc]) bySite[sc] = {site: sc, down: 0, warn: 0, up: 0, notcur: 0, off: 0, total: 0};
        var s = bySite[sc];
        if (st === "down" || st === "lastdown") s.down++;
        else if (st === "warn" || st === "lastwarn") s.warn++;
        else if (st === "up") s.up++;
        else if (st === "off") s.off++;
        else s.notcur++;
        s.total++;
      });
    });
    var ordered = orderSiteCodes(Object.keys(bySite), F && F.siteOrder);
    return ordered.map(function (k) { return bySite[k]; });
  }
  function renderSiteTagsRow(g, expandOnClick) {
    var sites = siteSummaryOfGroup(g);
    if (!sites.length) return null;
    var active = SITE_FLT[g.name] || "";
    var isStale = swFresh() !== "ok";
    var tags = sites.map(function (s) {
      var stCls = isStale ? "st-notcur" : (s.down > 0 ? "st-down" : s.warn > 0 ? "st-warn" : s.notcur > 0 ? "st-notcur" : "st-up");
      var detail = isStale ? (s.total + " nodes") : (s.down > 0 ? s.down + " down" : s.warn > 0 ? s.warn + " warn" : s.notcur > 0 ? s.notcur + " late" : s.total + " up");
      var isAct = active === s.site;
      var btn = h("button", "fl-site-tag " + stCls + (isAct ? " is-active" : ""), [
        h("span", "fl-st-dot", null, {"aria-hidden": "true"}),
        s.site + " \u00b7 " + detail
      ], {type: "button", "data-sfilter": g.name + ":" + s.site, "aria-pressed": isAct ? "true" : "false", title: "Filter " + (g.label || g.name) + " nodes by " + s.site});
      btn.addEventListener("click", function (ev) {
        ev.stopPropagation();
        SITE_FLT[g.name] = active === s.site ? "" : s.site;
        if (expandOnClick && SITE_FLT[g.name]) DRAWER.expanded[g.name] = true;
        services();
      });
      return btn;
    });
    return h("div", "fl-site-tags-row", [h("span", "fl-site-tags-lbl", ["Sites:"])].concat(tags));
  }
  function filterBySite(g, members) {
    var active = SITE_FLT[g.name] || "";
    var out = members;
    if (active) {
      var filtered = members.filter(function (n) { return n.sites && n.sites.indexOf(active) >= 0; });
      if (filtered.length) out = filtered;
    }
    var q = (SVF.query || "").trim().toLowerCase();
    if (q && ((g.label || g.name || "").toLowerCase().indexOf(q) < 0)) {
      var qf = out.filter(function (n) {
        return (n.name || "").toLowerCase().indexOf(q) >= 0 || (n.ip || "").toLowerCase().indexOf(q) >= 0 ||
          (n.sites || []).some(function (sc) { return sc.toLowerCase().indexOf(q) >= 0; });
      });
      if (qf.length) out = qf;
    }
    return out;
  }
  function serviceDisplay(name, svcRule, gObj) {
    if (gObj && gObj.label) {
      var sk = gObj.source_kind || "";
      var codeTxt = sk === "name" ? ("prefix: " + (gObj.raw_name || "")) : sk === "unassigned" ? "Unassigned" : "";
      return {label: gObj.label, code: codeTxt};
    }
    var s = String(name || "").trim();
    if (isGuidGroup(s)) return {label: shortGroupName(s), code: ""};
    if (svcRule && svcRule.kind === "group" && svcRule.re && svcRule.re.test(s)) {
      var trimmed = stripRulePrefix(s, svcRule).replace(/_/g, " ");
      return {label: trimmed || s, code: ""};
    }
    if (/^svc_/i.test(s)) {
      var clean = s.replace(/^svc_/i, "").replace(/_/g, " ").trim();
      return {label: clean || s, code: ""};
    }
    return {label: s, code: ""};
  }
  function makeInspectBtn(g) {
    if (!g || !g.id || !(A && typeof A.openServiceDetail === "function")) return null;
    var btn = h("button", "btn fl-insp-btn", ["Inspect \u2192"], {type: "button", title: "Open " + (g.label || g.name) + " Service Detail"});
    btn.addEventListener("click", function (ev) {
      ev.stopPropagation();
      A.openServiceDetail(g.id, SITE_FLT[g.name] || "");
    });
    return btn;
  }
  function renderFoldedRow(g, useShort, svcRule) {
    var c = gState(g), members = g.members || g.nodes || [];
    var isStale = swFresh() !== "ok" || c.st === "stale";
    var exp = !!DRAWER.expanded[g.name];
    var dInfo = useShort ? {label: shortGroupName(g.name), code: ""} : serviceDisplay(g.name, svcRule, g);
    var wrap = h("div", "fl-fold-item " + c.st + (exp ? " is-open" : ""));
    var rowKids = [
      h("span", "fl-fold-chev", [exp ? "\u25be" : "\u25b8"]),
      h("span", "fl-fold-name", [dInfo.label])
    ];
    if (dInfo.code) rowKids.push(h("span", "fl-svc-code", [dInfo.code]));
    rowKids.push(
      makeHealthBar(c, isStale),
      h("span", "fl-fold-word", [A.word(c.st === "ok" && !isStale ? "ok" : c.st, isStale ? "not current" : (c.warn ? c.warn + " warn" : c.up + "/" + c.n + " up"))]),
      h("span", "fl-fold-cnt", [c.n + " nodes"])
    );
    var rowBtn = h("button", "fl-fold-row", rowKids, {
      type: "button",
      "aria-expanded": exp ? "true" : "false",
      title: (g.label || g.name) + (useShort ? " (auto-generated GUID group; click to expand)" : " \u00b7 click to expand " + c.n + " nodes")
    });
    rowBtn.addEventListener("click", function () {
      DRAWER.expanded[g.name] = !exp;
      services();
    });
    var inspBtn = !useShort ? makeInspectBtn(g) : null;
    var shareBtn = makeGroupShareBtn(g, members);
    var headLine = h("div", "fl-fold-head", [rowBtn, inspBtn, shareBtn]);
    wrap.appendChild(headLine);
    var siteRow = renderSiteTagsRow(g, true);
    if (siteRow) {
      siteRow.className = "fl-site-tags-row fl-fold-sites";
      wrap.appendChild(siteRow);
    }
    if (exp) wrap.appendChild(h("div", "fl-fold-body", [makeTileGrid(filterBySite(g, members), g)]));
    return wrap;
  }
  // the full-width board: grouped by svc_* service sections with clickable site tags, 0-down groups folded, outages never hidden
  function isNetOrOsGroup(name) {
    return /^(?:net[_-]|os_)/i.test(String(name || "").trim());
  }
  function confirmedDownCount(g) {
    var members = g.members || g.nodes || [];
    var n = 0;
    for (var i = 0; i < members.length; i++) {
      if (shown(members[i]) === "down") n++;
    }
    return n;
  }
  function confirmedWarnCount(g) {
    var members = g.members || g.nodes || [];
    var n = 0;
    for (var i = 0; i < members.length; i++) {
      if (shown(members[i]) === "warn") n++;
    }
    return n;
  }
  function notCurrentMemberCount(g) {
    var members = g.members || g.nodes || [];
    var n = 0;
    for (var i = 0; i < members.length; i++) {
      var s = shown(members[i]);
      if (s === "unk" || s === "lastdown" || s === "lastwarn") n++;
    }
    return n;
  }
  function evalFleetMembers(items, opts) {
    var nowMs = NOW();
    var Fw = typeof window !== "undefined" ? window.SAWallFresh : null;
    if (Fw && Fw.evaluateMembers) {
      return Fw.evaluateMembers(items, nowMs, opts);
    }
    var boardStale = !!(opts && opts.boardStale);
    var incomplete = !!(opts && opts.incomplete);
    var feedVu = opts && opts.feedValidUntil;
    var down = 0, warn = 0, up = 0, unmgd = 0, stale = 0, vu = null;
    var active = [];
    (items || []).forEach(function (m) {
      var st = String((m && m.status) || "stale").toLowerCase();
      if (st === "unmgd" || st === "off") { unmgd++; return; }
      var mvu = m && typeof m.valid_until === "number" ? m.valid_until : feedVu;
      var exp = (mvu == null) || (nowMs >= mvu * 1000);
      if (boardStale || exp || st === "stale" || st === "unk") st = "stale";
      if (st === "down") down++;
      else if (st === "warn") warn++;
      else if (st === "up") up++;
      else { st = "stale"; stale++; }
      active.push({st: st, vu: mvu});
    });
    if (incomplete && up > 0 && down === 0 && warn === 0 && stale === 0) {
      stale += up;
      up = 0;
      active.forEach(function (a) { if (a.st === "up") a.st = "stale"; });
    }
    var win = down > 0 ? "crit" : warn > 0 ? "warn" : stale > 0 ? "stale" : up > 0 ? "ok" : (unmgd > 0 ? "unmgd" : "empty");
    if (win === "crit" || win === "warn" || win === "ok") {
      var wSt = win === "crit" ? "down" : win === "warn" ? "warn" : "up";
      var minVu = null;
      active.forEach(function (a) {
        if (a.st === wSt && typeof a.vu === "number" && (minVu == null || a.vu < minVu)) minVu = a.vu;
      });
      vu = minVu;
    }
    return {status: win, up: up, down: down, warn: warn, stale: stale, unmgd: unmgd, total: (items || []).length, valid_until: vu};
  }
  function resolvedGroups() {
    if (!F || !Array.isArray(F.resolvedServices) || !F.resolvedServices.length) return null;
    var out = [];
    var swBad = swFresh() !== "ok";
    var inc = !!(F.incomplete && F.incomplete.length);
    F.resolvedServices.forEach(function (svc, idx) {
      if (svc.id === "unknown" && !(svc.nodes && svc.nodes.length)) return;
      var members = [];
      var swGroupByKey = Object.create(null);
      var hostGlobByKey = Object.create(null);
      (svc.nodes || []).forEach(function (sn) {
        var real = F.by[sn.nid];
        if (real) {
          members.push(real);
          if (sn.source_kind === "sw_group") {
            swGroupByKey[real.key] = sn.raw_group || svc.raw_name || "SolarWinds group";
          } else if (sn.source_kind === "service_hosts") {
            hostGlobByKey[real.key] = sn.service_host_glob || svc.raw_name || "portal_wall_service_hosts";
          }
        }
      });
      if (!members.length) return;
      var items = members.map(function (n) {
        var s = shown(n);
        var st = s === "down" ? "down" : s === "warn" ? "warn" : s === "up" ? "up" : s === "off" ? "unmgd" : "stale";
        return {status: st, valid_until: n.until};
      });
      var ev = evalFleetMembers(items, {boardStale: swBad, incomplete: inc, feedValidUntil: F.coverageUntil});
      var state = ev.status === "empty" || ev.status === "unmgd" ? "off" : ev.status;
      var vu = ev.valid_until != null ? ev.valid_until : F.coverageUntil;
      var label = svc.name || "";
      var keyName = svc.id || svc.name;
      out.push({
        i: idx,
        id: svc.id,
        name: keyName,
        label: label,
        raw_name: svc.raw_name || "",
        source_kind: svc.source_kind || "",
        pri: svc.pri,
        is_unassigned: !!(svc.is_unassigned || svc.source_kind === "unassigned" || label.indexOf("Unassigned (") === 0),
        is_unknown: svc.id === "unknown" || label === "Service Unknown",
        swGroupByKey: swGroupByKey,
        hostGlobByKey: hostGlobByKey,
        kind: "s",
        verdict: {
          state: state,
          label: state,
          up: ev.up,
          down: ev.down,
          warn: ev.warn,
          unk: ev.stale,
          off: ev.unmgd,
          total: members.length,
          valid_until: vu
        },
        nodes: members,
        members: members
      });
    });
    return out;
  }
  function boardGroups() {
    var svcRule = ruleGlob(F.serviceFrom || "group:svc_*", "group:svc_*");
    var rgs = resolvedGroups();
    if (rgs && rgs.length) {
      return {groups: rgs, svcGrouped: true, svcRule: svcRule, resolved: true};
    }
    var gs = F.groups.filter(function (g) { return g.kind === "g" || g.kind === "c"; });
    var siteRule = ruleGlob(F.siteFrom || "group:loc_*", "group:loc_*");
    var isConfiguredSvc = function (name) {
      var s = String(name || "").trim();
      if (svcRule.kind === "group" && svcRule.re) return svcRule.re.test(s);
      return /^svc_/i.test(s);
    };
    var isConfiguredLoc = function (name) {
      var s = String(name || "").trim();
      if (siteRule.kind === "group" && siteRule.re) return siteRule.re.test(s);
      return /^loc_/i.test(s);
    };
    var groupHasOutage = function (g) {
      if (gState(g).down > 0) return true;
      return (g.members || g.nodes || []).some(function (n) {
        var sn = shown(n);
        return sn === "down" || sn === "lastdown";
      });
    };

    var svcGrouped = false;
    if (F.group_by === "groups") {
      if (F.groupsConfigured) {
        svcGrouped = gs.some(function (g) { return isConfiguredSvc(g.name); });
      } else {
        var svcGs = gs.filter(function (g) { return isConfiguredSvc(g.name); });
        if (svcGs.length) {
          svcGrouped = true;
          var coveredDown = Object.create(null);
          var markCovered = function (g) {
            (g.members || g.nodes || []).forEach(function (n) {
              var sn = shown(n);
              if (sn === "down" || sn === "lastdown") coveredDown[n.key] = 1;
            });
          };
          var hasUncoveredDown = function (g) {
            return (g.members || g.nodes || []).some(function (n) {
              var sn = shown(n);
              return (sn === "down" || sn === "lastdown") && !coveredDown[n.key];
            });
          };
          svcGs.forEach(markCovered);
          var kept = [];
          var deferred = [];
          gs.forEach(function (g) {
            if (isConfiguredSvc(g.name)) {
              kept.push(g);
            } else if (isConfiguredLoc(g.name) || /^os_/i.test(String(g.name || "").trim()) || isGuidGroup(g.name)) {
              deferred.push(g);
            } else if (/^net[_-]/i.test(String(g.name || "").trim())) {
              if (hasUncoveredDown(g)) {
                kept.push(g);
                markCovered(g);
              }
            } else if (groupHasOutage(g) || hasUncoveredDown(g)) {
              kept.push(g);
              markCovered(g);
            }
          });
          deferred.forEach(function (g) {
            if (hasUncoveredDown(g)) {
              kept.push(g);
              markCovered(g);
            }
          });
          gs = kept;
        } else {
          gs = gs.filter(function (g) { return !isNetOrOsGroup(g.name) || groupHasOutage(g); });
        }
      }
    }
    return {groups: gs, svcGrouped: svcGrouped, svcRule: svcRule};
  }
  function services() {
    clear(P.svc);
    var bg = boardGroups();
    var allGroups = bg.groups, svcGrouped = bg.svcGrouped, svcRule = bg.svcRule;
    var q = (SVF.query || "").trim().toLowerCase();
    var gs = allGroups.filter(function (g) {
      if (SVF.issuesOnly) {
        var c0 = gState(g);
        if (c0.down === 0 && confirmedDownCount(g) === 0 && c0.warn === 0 && confirmedWarnCount(g) === 0 && notCurrentMemberCount(g) === 0 && c0.st !== "stale") return false;
      }
      if (!q) return true;
      if ((g.label || g.name || "").toLowerCase().indexOf(q) >= 0) return true;
      return (g.members || g.nodes || []).some(function (n) {
        return (n.name || "").toLowerCase().indexOf(q) >= 0 || (n.ip || "").toLowerCase().indexOf(q) >= 0 ||
          (n.sites || []).some(function (sc) { return sc.toLowerCase().indexOf(q) >= 0; });
      });
    });
    var cue = typeof document !== "undefined" && document.getElementById ? document.getElementById("flSvcCue") : null;
    if (cue) cue.textContent = (bg.resolved ? "Service swimlanes (name prefix & SolarWinds groups)" : svcGrouped ? ("Grouped by service (" + svcRule.pat + ")") : (F.group_by === "groups" ? "SolarWinds groups" : "by custom property " + F.group_by.slice(7))) + " \u00b7 ordered by portal_wall_site_order";
    if (!allGroups.length && F.feed.asof == null) { P.svc.appendChild(h("p", "wx-empty", ["SolarWinds not read yet - no service to show."])); return; }
    if (!allGroups.length) { P.svc.appendChild(h("p", "wx-empty", [F.group_by === "groups" ? "No SolarWinds group with nodes in it - every node is under Workloads (no group)." : "No node has a value in " + F.group_by.slice(7) + "."])); return; }

    var isStale = swFresh() !== "ok";
    var rk = {crit: 0, warn: 1, stale: 2, ok: 3, off: 4};
    var downGroups = [], foldGroups = [], guidGroups = [];
    gs.forEach(function (g) {
      var hasConfirmedDown = gState(g).down > 0 || confirmedDownCount(g) > 0;
      if (hasConfirmedDown) downGroups.push(g);
      else if (isGuidGroup(g.name)) guidGroups.push(g);
      else foldGroups.push(g);
    });
    var svcPriRank = function (g) {
      if (!g) return 9;
      if (g.is_unknown || g.id === "unknown" || g.label === "Service Unknown" || g.name === "Service Unknown") return 4;
      if (g.is_unassigned || g.source_kind === "unassigned" || String(g.label || g.name || "").indexOf("Unassigned (") === 0) return 3;
      if (g.pri === 1) return 0;
      if (g.pri === 2) return 1;
      return 2;
    };
    downGroups.sort(function (a, b) {
      var pa = svcPriRank(a), pb = svcPriRank(b);
      if (pa !== pb) return pa - pb;
      var sa = gState(a), sb = gState(b);
      var da = Math.max(sa.down, confirmedDownCount(a)), db = Math.max(sb.down, confirmedDownCount(b));
      var wa = Math.max(sa.warn, confirmedWarnCount(a)), wb = Math.max(sb.warn, confirmedWarnCount(b));
      var ua = notCurrentMemberCount(a), ub = notCurrentMemberCount(b);
      return db - da || wb - wa || ub - ua || String(a.label || a.name || "").toLowerCase().localeCompare(String(b.label || b.name || "").toLowerCase());
    });
    foldGroups.sort(function (a, b) {
      var pa = svcPriRank(a), pb = svcPriRank(b);
      if (pa !== pb) return pa - pb;
      var sa = gState(a), sb = gState(b);
      var wa = Math.max(sa.warn, confirmedWarnCount(a)), wb = Math.max(sb.warn, confirmedWarnCount(b));
      var ua = notCurrentMemberCount(a), ub = notCurrentMemberCount(b);
      return (rk[sa.st] || 9) - (rk[sb.st] || 9) || wb - wa || ub - ua || String(a.label || a.name || "").toLowerCase().localeCompare(String(b.label || b.name || "").toLowerCase());
    });
    guidGroups.sort(function (a, b) {
      var sa = gState(a), sb = gState(b);
      return sb.down - sa.down || (rk[sa.st] || 9) - (rk[sb.st] || 9) || a.name.localeCompare(b.name);
    });

    if (P.ctxBar) {
      var hadSrch = typeof document !== "undefined" && document.activeElement && document.activeElement.className === "fl-search";
      clear(P.ctxBar);
      var srchIn = h("input", "fl-search", null, {type: "search", placeholder: "Search service, node, site\u2026", value: SVF.query, "aria-label": "Search Ops monitor"});
      srchIn.addEventListener("input", function () { SVF.query = srchIn.value; services(); });
      var issBtn = h("button", "btn" + (SVF.issuesOnly ? " pri" : ""), ["Issues & Stale only"], {type: "button", "aria-pressed": SVF.issuesOnly ? "true" : "false"});
      issBtn.addEventListener("click", function () { SVF.issuesOnly = !SVF.issuesOnly; services(); });
      add(P.ctxBar, [
        h("span", "fl-ctx-note", [
          bg.resolved ? "Service swimlanes (worst first)" : (svcGrouped ? ("Grouped by service (" + svcRule.pat + ", not location groups)") : "Grouped by SolarWinds service"),
          F.hasSites ? " \u00b7 Clickable site filters inside each swimlane" : ""
        ]),
        h("div", "fl-ctx-flt", [srchIn, issBtn]),
        h("div", "fl-legend", [
          h("span", "fl-leg-it", [h("i", "fl-leg-sw down", ["\u2715"], {"aria-hidden": "true"}), "Down"]),
          h("span", "fl-leg-it", [h("i", "fl-leg-sw warn", ["!"], {"aria-hidden": "true"}), "Warn"]),
          h("span", "fl-leg-it", [h("i", "fl-leg-sw up", null, {"aria-hidden": "true"}), "Up"]),
          h("span", "fl-leg-it", [h("i", "fl-leg-sw notcur", ["?"], {"aria-hidden": "true"}), "Not current"]),
          h("span", "fl-leg-it", [h("i", "fl-leg-sw unmgd", ["\u2013"], {"aria-hidden": "true"}), "Unmanaged"])
        ])
      ]);
      if (hadSrch && srchIn.focus) {
        srchIn.focus();
        try { srchIn.setSelectionRange(srchIn.value.length, srchIn.value.length); } catch (e) {}
      }
    }

    if (!gs.length) {
      P.svc.appendChild(h("p", "wx-empty", ["No services match the active filter."]));
    }

    if (downGroups.length) {
      var downHdr = h("div", "fl-sec-hdr", [
        h("h4", "", [h("span", "fl-sec-dot", null, {"aria-hidden": "true"}), "Services with Managed Down (" + downGroups.length + ")"]),
        h("span", "fl-sec-cue", ["Click a site tag to filter tiles \u00b7 Click a node tile for details"])
      ]);
      var dgrid = h("div", "fl-down-grid", null, {title: "Down service swimlanes \u00b7 current member state"});
      downGroups.forEach(function (g) {
        var c = gState(g), members = g.members || g.nodes || [];
        var downN = Math.max(c.down, confirmedDownCount(g));
        var warnN = Math.max(c.warn, confirmedWarnCount(g));
        var unkN = notCurrentMemberCount(g);
        var dInfo = serviceDisplay(g.name, svcRule, g);
        var inspBtn = makeInspectBtn(g);
        var spotBtn = h("button", "sv-spot-btn" + (SPOT.g === g.i ? " on" : ""), ["Spotlight"], {"data-g": String(g.i), type: "button", title: "Focus " + (g.label || g.name) + " in Spotlight"});
        var ttlKids = [h("b", "", [dInfo.label], {title: g.name})];
        if (dInfo.code) ttlKids.push(h("span", "fl-svc-code", [dInfo.code]));
        var countChips = [
          downN ? h("span", "fl-mc d", [downN + " down"]) : null,
          warnN ? h("span", "fl-mc w", [warnN + " warn"]) : null,
          c.up && !isStale && c.st !== "stale" ? h("span", "fl-mc u", [c.up + " up"]) : null,
          (isStale || unkN > 0 || c.st === "stale") ? h("span", "fl-mc nc", [(isStale ? c.n : (unkN || c.n)) + " not current"]) : null
        ].filter(Boolean);
        var worstDown = members.filter(function (n) { return shown(n) === "down" || shown(n) === "lastdown"; })
          .sort(function (a, b) { return (a.since || 9e15) - (b.since || 9e15); })[0];
        var worstTxt = worstDown
          ? ("Worst: " + worstDown.name + (worstDown.sites && worstDown.sites.length ? " (" + worstDown.sites[0] + (worstDown.ip ? ", " + worstDown.ip : "") + ")" : (worstDown.ip ? " (" + worstDown.ip + ")" : "")) + " \u00b7 " + phrase(worstDown))
          : "";
        var cardSt = (c.st === "stale" && downN > 0) ? "crit" : c.st;
        var rail = h("div", "fl-swim-rail", [
          h("div", "fl-dcard-ttl", [
            h("div", "fl-dcard-nm-row", ttlKids),
            h("span", "ln", countChips.concat([h("small", "", [(isStale || c.st === "stale") ? (c.n + " members \u00b7 incomplete") : (c.up + "/" + c.n + " up")])]))
          ]),
          makeHealthBar(c, isStale || c.st === "stale"),
          worstTxt ? h("div", "fl-dcard-call", [worstTxt]) : null,
          renderSiteTagsRow(g, false),
          h("div", "fl-dcard-acts", [inspBtn, spotBtn, makeGroupShareBtn(g, members)])
        ].filter(Boolean));
        var lane = h("div", "fl-swim-lane", [makeTileGrid(filterBySite(g, members), g)]);
        var card = h("article", "fl-dcard fl-swim " + cardSt + (SPOT.g === g.i ? " on" : ""), [rail, lane]);
        dgrid.appendChild(card);
      });
      P.svc.appendChild(h("section", "fl-sec", [downHdr, dgrid], {title: "Down service swimlanes \u00b7 current member state", "aria-label": "Services with nodes down"}));
    }

    if (foldGroups.length) {
      var anyFoldStale = isStale || foldGroups.some(function (g) { return gState(g).st === "stale"; });
      var foldTitle = isStale
        ? "Other Services — Not Current (" + foldGroups.length + ")"
        : anyFoldStale
          ? "Other Services — 0 Confirmed Down · Some Not Current (" + foldGroups.length + ")"
          : "Other Services — 0 Managed Down (" + foldGroups.length + ")";
      var foldHdr = h("div", "fl-sec-hdr", [
        h("h4", "", [h("span", "fl-sec-dot " + (anyFoldStale ? "is-stale" : "is-ok"), null, {"aria-hidden": "true"}), foldTitle]),
        h("span", "fl-sec-cue", ["Folded by default · Click to expand nodes"])
      ]);
      var foldWrap = h("div", "fl-fold-list", null, {title: "Service groups · 0 down"});
      foldGroups.forEach(function (g) { foldWrap.appendChild(renderFoldedRow(g, false, svcRule)); });
      P.svc.appendChild(h("section", "fl-sec", [foldHdr, foldWrap], {"aria-label": "Services with nothing down"}));
    }

    if (guidGroups.length) {
      var ogBtn = h("button", "fl-other-toggle", [
        (DRAWER.otherOpen ? "▾ " : "▸ ") + "Other groups (" + guidGroups.length + " auto GUID)"
      ], {type: "button", "aria-expanded": DRAWER.otherOpen ? "true" : "false", title: "Auto-generated MAPS-/GRP-/AUTO- GUID groups (shortened IDs; hover name for full ID)"});
      ogBtn.addEventListener("click", function () {
        DRAWER.otherOpen = !DRAWER.otherOpen;
        services();
      });
      var ogWrap = h("div", "fl-other-wrap", [ogBtn]);
      if (DRAWER.otherOpen) {
        var ogList = h("div", "fl-fold-list is-other");
        guidGroups.forEach(function (g) { ogList.appendChild(renderFoldedRow(g, true, svcRule)); });
        ogWrap.appendChild(ogList);
      }
      P.svc.appendChild(ogWrap);
    }

    if (F.networkEquipment && ((Array.isArray(F.networkEquipment.nodes) && F.networkEquipment.nodes.length) || (Array.isArray(F.networkEquipment.maybe_network) && F.networkEquipment.maybe_network.length))) {
      var ne = F.networkEquipment;
      var netClasses = Array.isArray(ne.classes) ? ne.classes : [];
      var netNodesAll = (Array.isArray(ne.nodes) ? ne.nodes : []).map(function (nn) { return F.by[nn.nid]; }).filter(Boolean);
      var netFiltered = netNodesAll.filter(function (n) {
        if (SVF.issuesOnly) {
          var s = shown(n);
          if (s !== "down" && s !== "warn" && s !== "lastdown" && s !== "lastwarn" && s !== "unk") return false;
        }
        if (!q) return true;
        return ((n.name || "") + " " + (n.ip || "") + " " + (n._networkClass || "") + " " + (n.sites || []).join(" ")).toLowerCase().indexOf(q) >= 0;
      });
      var netItemsEval = netNodesAll.map(function (n) {
        var s = shown(n);
        return {status: s === "down" ? "down" : s === "warn" ? "warn" : s === "up" ? "up" : s === "off" ? "unmgd" : "stale", valid_until: n.until};
      });
      var netEv = evalFleetMembers(netItemsEval, {boardStale: isStale, incomplete: !!(F.incomplete && F.incomplete.length), feedValidUntil: F.coverageUntil});
      var netCounts = netEv.counts || netEv;
      var netDotCls = netCounts.down > 0 ? "is-down" : (netCounts.warn > 0 ? "is-warn" : (netCounts.stale > 0 || isStale ? "is-stale" : "is-ok"));
      var netTog = h("button", "fl-other-toggle fl-net-tog", [
        (DRAWER.netOpen ? "▾ " : "▸ ") + "Network equipment (" + netNodesAll.length + ")"
      ], {type: "button", "aria-expanded": DRAWER.netOpen ? "true" : "false", "data-fl-net-toggle": "1"});
      netTog.addEventListener("click", function () {
        DRAWER.netOpen = !DRAWER.netOpen;
        services();
      });
      var netChips = [
        netCounts.down ? h("span", "fl-mc d", [netCounts.down + " down"]) : null,
        netCounts.warn ? h("span", "fl-mc w", [netCounts.warn + " warn"]) : null,
        (netCounts.stale || isStale) ? h("span", "fl-mc nc", [(netCounts.stale || netNodesAll.length) + " not current"]) : null,
        (!isStale && netCounts.up) ? h("span", "fl-mc u", [netCounts.up + " up"]) : null
      ].filter(Boolean);
      var netSecKids = [
        h("div", "fl-sec-hdr fl-net-hdr", [
          h("h4", "", [h("span", "fl-sec-dot " + netDotCls, null, {"aria-hidden": "true"}), netTog]),
          h("div", "fl-net-hdr-r", netChips.concat([h("span", "fl-sec-cue", ["Separate from services · by class · worst first"])]))
        ])
      ];
      if (netClasses.length) {
        var cBar = h("div", "fl-net-cls-bar", netClasses.map(function (cg) {
          var cMembers = (cg.nodes || []).map(function (nn) { return F.by[nn.nid]; }).filter(Boolean);
          var cEv = evalFleetMembers(cMembers.map(function (n) {
            var s = shown(n);
            return {status: s === "down" ? "down" : s === "warn" ? "warn" : s === "up" ? "up" : s === "off" ? "unmgd" : "stale", valid_until: n.until};
          }), {boardStale: isStale, incomplete: !!(F.incomplete && F.incomplete.length), feedValidUntil: F.coverageUntil});
          var clsSt = cEv.down > 0 ? "d" : (cEv.warn > 0 ? "w" : (cEv.stale > 0 || isStale ? "nc" : "u"));
          var btn = h("button", "fl-net-cls-chip " + clsSt, [cg.name + " " + cMembers.length + (cEv.down ? " (" + cEv.down + " down)" : "")], {type: "button"});
          btn.addEventListener("click", function () { DRAWER.netOpen = true; services(); });
          return btn;
        }));
        netSecKids.push(cBar);
      }
      if (DRAWER.netOpen) {
        var clsWrap = h("div", "fl-net-classes");
        netClasses.forEach(function (cg) {
          var cMembers = (cg.nodes || []).map(function (nn) { return F.by[nn.nid]; }).filter(Boolean).filter(function (n) {
            return netFiltered.indexOf(n) >= 0;
          });
          if (!cMembers.length) return;
          var cEv = evalFleetMembers(cMembers.map(function (n) {
            var s = shown(n);
            return {status: s === "down" ? "down" : s === "warn" ? "warn" : s === "up" ? "up" : s === "off" ? "unmgd" : "stale", valid_until: n.until};
          }), {boardStale: isStale, incomplete: !!(F.incomplete && F.incomplete.length), feedValidUntil: F.coverageUntil});
          clsWrap.appendChild(h("div", "fl-net-cls-card", [
            h("div", "fl-net-cls-hd", [
              h("strong", "", [cg.name + " (" + cMembers.length + ")"]),
              h("span", "fl-net-cls-cnts", [
                cEv.down ? h("span", "fl-mc d", [cEv.down + " down"]) : null,
                cEv.warn ? h("span", "fl-mc w", [cEv.warn + " warn"]) : null,
                (!isStale && cEv.up) ? h("span", "fl-mc u", [cEv.up + " up"]) : null
              ].filter(Boolean))
            ]),
            makeTileGrid(cMembers, {name: "net:" + cg.id, label: "Network equipment · " + cg.name})
          ]));
        });
        if (!clsWrap.childNodes.length) {
          clsWrap.appendChild(h("p", "wx-empty", ["No network devices match the active filter."]));
        }
        netSecKids.push(clsWrap);
      }
      var mbList = Array.isArray(ne.maybe_network) ? ne.maybe_network : [];
      if (mbList.length) {
        var mbTog = h("button", "fl-other-toggle", [
          (DRAWER.maybeOpen ? "▾ " : "▸ ") + "Maybe network (check) (" + mbList.length + ")"
        ], {type: "button", "aria-expanded": DRAWER.maybeOpen ? "true" : "false"});
        mbTog.addEventListener("click", function () { DRAWER.maybeOpen = !DRAWER.maybeOpen; services(); });
        var mbBox = h("div", "fl-maybe-wrap", [mbTog]);
        if (DRAWER.maybeOpen) {
          mbBox.appendChild(h("div", "fl-maybe-list", mbList.map(function (m) {
            return h("div", "fl-maybe-row", [
              h("strong", "mono", [m.name || ""]),
              h("span", "mute", ["in " + (m.svc || "Service Unknown")]),
              m.device_class ? h("span", "fl-svc-code", [m.device_class]) : null,
              h("span", "", [(Array.isArray(m.reasons) && m.reasons.length) ? m.reasons.join("; ") : (m.summary || "")])
            ].filter(Boolean));
          })));
        }
        netSecKids.push(mbBox);
      }
      P.svc.appendChild(h("section", "fl-sec fl-net-sec", netSecKids, {"aria-label": "Network equipment", "data-fl-network-band": "1"}));
    }

    if (Array.isArray(F.infraHosts) && F.infraHosts.length) {
      var Fw = typeof window !== "undefined" ? window.SAWallFresh : null;
      var nowMsI = NOW();
      var swBadI = swFresh() !== "ok";
      var vcByName = Object.create(null);
      (F.vcs || []).forEach(function (v, idx) { vcByName[v[0]] = idx; });
      var infraEval = F.infraHosts.map(function (ih) {
        var rawSt = ih.status === "crit" ? "down" : (ih.status === "warn" ? "warn" : (ih.status === "up" ? "up" : (ih.status === "off" ? "unmgd" : "stale")));
        var srcBad = ih.vc && (ih.vc in vcByName) ? vcFreshI(vcByName[ih.vc]) !== "ok" : (ih.kind === "esxi" ? !inventoriesCurrent() : swBadI);
        var vu = typeof ih.valid_until === "number" ? ih.valid_until : (ih.vc ? null : F.coverageUntil);
        var eff;
        if (Fw && Fw.memberStatus) {
          eff = Fw.memberStatus({status: rawSt, valid_until: vu}, nowMsI, {boardStale: srcBad, feedValidUntil: vu});
        } else {
          eff = (srcBad || vu == null || nowMsI >= vu * 1000) ? (rawSt === "unmgd" ? "unmgd" : "stale") : rawSt;
        }
        var dispSt = eff === "down" ? "crit" : (eff === "warn" ? "warn" : (eff === "up" ? "up" : (eff === "unmgd" ? "off" : "stale")));
        return Object.assign({}, ih, {status: dispSt});
      });
      var infraItems = infraEval.filter(function (ih) {
        if (!SVF.issuesOnly || ih.status === "crit" || ih.status === "warn" || ih.status === "stale") {
          return !q || ((ih.name || "") + " " + (ih.site || "") + " " + (ih.kind || "") + " " + (ih.ip || "")).toLowerCase().indexOf(q) >= 0;
        }
        return false;
      });
      if (infraItems.length) {
        var infHasDown = infraItems.some(function (ih) { return ih.status === "crit"; });
        var infHasWarn = infraItems.some(function (ih) { return ih.status === "warn"; });
        var infHasStale = infraItems.some(function (ih) { return ih.status === "stale"; });
        var infDotCls = infHasDown ? "is-down" : infHasWarn ? "is-warn" : infHasStale ? "is-stale" : "is-ok";
        var infTiles = infraItems.map(function (ih) {
          var stCls = ih.status === "up" ? "up" : (ih.status === "crit" ? "down" : (ih.status === "warn" ? "warn" : "stale"));
          var kindLbl = ih.kind === "vcenter" ? "vCenter" : (ih.kind === "photon" ? "Photon" : "ESXi");
          return h("div", "fl-infra-item st-" + stCls, [
            h("div", "fl-infra-top", [
              h("span", "fl-infra-nm", [ih.name]),
              h("span", "fl-infra-kind", [kindLbl]),
              ih.site ? h("span", "fl-infra-site", [ih.site]) : null
            ]),
            h("div", "fl-infra-sub", [
              (ih.status || "stale").toUpperCase(),
              ih.ip ? (" \u00b7 " + ih.ip) : "",
              ih.nvms != null ? (" \u00b7 " + ih.nvms + " VMs") : "",
              ih.cpu != null ? (" \u00b7 CPU " + Math.round(ih.cpu) + "%") : ""
            ])
          ]);
        });
        P.svc.appendChild(h("section", "fl-sec fl-infra-card", [
          h("div", "fl-sec-hdr", [
            h("h4", "", [h("span", "fl-sec-dot " + infDotCls, null, {"aria-hidden": "true"}), "ESXi & vCenter Infrastructure (" + infraItems.length + ")"]),
            h("span", "fl-sec-cue", ["Hypervisors & appliances \u2014 never counted as VMs"])
          ]),
          h("div", "fl-infra-grid", infTiles)
        ], {"aria-label": "ESXi and vCenter infrastructure console"}));
      }
    }
  }
  function notUpList() {
    return F.nodes.filter(function (n) { var s = shown(n); return s === "down" || s === "warn" || s === "lastdown" || s === "lastwarn"; })
      .sort(function (a, b) { return RANK[shown(a)] - RANK[shown(b)] || (a.since || 9e15) - (b.since || 9e15) || (a.name < b.name ? -1 : 1); });
  }
  function nodeToServer(n) {
    var s = shown(n), st = statusWord(n, s), sev = s === "down" ? "critical" : s === "warn" ? "warning" : (s === "lastdown" || s === "lastwarn" || s === "unk") ? "unknown" : s === "up" ? "ok" : "info";
    var checkHint = n.vconly ? "vSphere Client of " + n.vc + " > VM " + n.name + " > Summary"
      : "SolarWinds > Node Details of " + n.name + (n.vm ? "; vSphere Client > VM > Summary" : "");
    var findings = [];
    if (sev !== "ok") {
      findings.push({sev: sev, sevLabel: st, title: [svcOf(n), phrase(n)].filter(Boolean).join(" - ") || st,
        evidence: n.said || "", whatToDo: "Check " + checkHint});
      if (n.vm) findings.push({sev: "info", sevLabel: "Info", title: "vCenter: " + vmText(n), evidence: "", whatToDo: "Verify VM state in vSphere Client."});
    }
    return {host: n.name, ip: n.ip || "", sev: sev, statusLabel: st, worst: phrase(n) || st, summary: [svcOf(n), phrase(n)].filter(Boolean).join(" - "),
      findings: findings, totalFindings: findings.length, cappedCount: 0};
  }
  function fleetCopyCtx(L) {
    var c = ctx(L);
    return {site: c.site || "", report: "Ops monitor", dateTime: [c.day, c.stamp, c.zone].filter(Boolean).join(" "), url: c.link || (typeof location !== "undefined" ? location.href : "")};
  }
  function copyOneNode(n, mode, btn, bar, finish) {
    var cp = getCopy();
    if (!cp || !cp.shareToTeams) { if (finish) finish(); return Promise.resolve(); }
    var srv = nodeToServer(n), c = fleetCopyCtx([n]);
    var fmt = cp.formatOneServer(srv, c);
    var pic = cp.drawOneServerCard(srv, c);
    return cp.shareToTeams({
      plain: fmt.plain, html: fmt.html, canvas: pic.canvas, dataUrl: pic.dataUrl, width: 700, alt: srv.host + " status card",
      filename: (String(n.name || "node").toLowerCase().replace(/[^a-z0-9]+/g, "-")) + ".png",
      button: btn, focusEl: btn, bar: bar, onDone: finish
    });
  }
  function copyNodesList(L, mode, btn, bar, finish) {
    var cp = getCopy();
    if (!cp || !cp.shareToTeams) { if (finish) finish(); return Promise.resolve(); }
    var servers = L.map(nodeToServer), c = fleetCopyCtx(L);
    var fmt = cp.formatAllShown(servers, c);
    var pic = cp.drawAllShownCard(servers, c);
    return cp.shareToTeams({
      plain: fmt.plain, html: fmt.html, canvas: pic.canvas, dataUrl: pic.dataUrl, width: 700, alt: "Ops monitor summary card",
      filename: "ops-monitor-summary.png", button: btn, focusEl: btn, bar: bar, onDone: finish
    });
  }
  function row(n, cls, barEl) {
    var s = shown(n), ticked = !!SEL[n.key];
    var cb = h("input", "srv-sel-cb", null, {type: "checkbox", "data-k": n.key, "aria-label": "select " + n.name,
      title: "Select " + n.name + " (Space to toggle, Shift+click for range)", checked: ticked});
    var cp = getCopy();
    var mkRow = cp && (cp.createShareControl || cp.createSplitControl);
    var cp = mkRow ? mkRow({
      cls: "sm fl-row-copy", scope: "server",
      title: "Share " + n.name + " status and findings to Teams (picture card + text)",
      ariaLabel: "Share " + n.name + " to Teams",
      onShare: function (btn, finish) { return copyOneNode(n, "both", btn, barEl || P.copyBar, finish); }
    }) : null;
    return h("div", "ev " + sevOf(s) + (ticked ? " srv-selected" : "") + (cls ? " " + cls : ""), [
      h("span", "s", [statusWord(n, s)]), h("span", "n", [cb, h("b", "", [n.name])]), h("span", "a", [n.since ? A.dur(NOW() - n.since) + (n.exact ? "" : "+") : ""]),
      cp,
      h("span", "d", [[svcOf(n), n.ip || "no IP", phrase(n)].filter(Boolean).join(" · ")])],
      {"data-k": n.key, tabindex: "0", role: "button", title: n.name + ": click for its card"});
  }
  function notUp() {
    var L = notUpList(), nsel = Object.keys(SEL).length;
    if (P.panelsBtn) {
      P.panelsBtn.textContent = L.length ? ("Panels (" + L.length + ")") : "Panels";
    }
    if (P.boardSelBtn) {
      P.boardSelBtn.classList.toggle("pri", DRAWER.selectMode);
      P.boardSelBtn.setAttribute("aria-pressed", DRAWER.selectMode ? "true" : "false");
      P.boardSelBtn.textContent = DRAWER.selectMode ? "Done selecting" : "Select nodes";
    }
    if (P.boardSelCount) {
      P.boardSelCount.textContent = nsel + " selected";
      P.boardSelCount.classList.toggle("has-sel", nsel > 0);
    }
    if (P.boardClr) P.boardClr.hidden = !nsel;
    if (P.boardShare && P.boardShare.setSelection) P.boardShare.setSelection(nsel, L.length, "node");
    else if (P.boardShare && P.boardShare.setCount) P.boardShare.setCount(nsel || L.length);
    P.ncount.textContent = L.length ? L.length + " node" + (L.length === 1 ? "" : "s") : "";
    P.selc.textContent = nsel + " selected";
    P.selc.classList.toggle("has-sel", nsel > 0);
    P.clr.hidden = !nsel;
    if (P.copyAll && P.copyAll.setSelection) P.copyAll.setSelection(nsel, L.length, "node");
    else if (P.copyAll && P.copyAll.setCount) P.copyAll.setCount(nsel || L.length);
    clear(P.evs);
    if (!L.length) {
      var cn = counts();
      P.evs.appendChild(h("p", "wx-empty", [swFresh() !== "ok" || F.incomplete.length ? "No current, whole read - nothing can be said up or down here." :
        cn.unk ? "Nothing down or warning in the current read - " + cn.unk + " without current data (grey)." :
        !cn.up && cn.off ? "All monitored nodes are off." : !cn.up ? "No monitored nodes." : "Every monitored node is up, powered off or unmanaged."]));
      P.more.hidden = true;
      P.evs.__n = 0;
      return;
    }
    L.slice(0, 40).forEach(function (n) { P.evs.appendChild(row(n, "", P.copyBar)); });
    P.evs.__n = L.length;
    soon(fitList);
  }
  // as many rows as the panel shows (whole rows only); the rest behind "+N more" - measured again after every fit and draw
  function fitList() {
    var rows = P.evs.querySelectorAll(".ev"), box = P.evs.getBoundingClientRect(), shownN = 0;
    if (!box || box.height <= 0) {
      for (var k = 0; k < rows.length; k++) rows[k].classList.remove("cut");
      P.more.hidden = (P.evs.__n || 0) <= rows.length;
      return;
    }
    for (var i = 0; i < rows.length; i++) {
      var r = rows[i].getBoundingClientRect(), vis = r.bottom <= box.bottom + 0.5;
      rows[i].classList.toggle("cut", !vis);
      if (vis) shownN++;
    }
    var n = P.evs.__n || 0;
    P.more.hidden = n <= shownN;
    P.more.textContent = "+" + (n - shownN) + " more · open the full list";
  }
  function coverageCurrent() {
    var wallFleet = W() && W().fleet;
    return F.cmp.vc_only != null && !(wallFleet && wallFleet.complete === false) && swFresh() === "ok" && current(F.coverageUntil);
  }
  function compare() {
    var c = F.cmp;
    clear(P.cmp);
    P.cmpcue.textContent = "compared at each read · click a line for the list";
    if (!F.vcs.length) { P.cmp.appendChild(h("p", "wx-empty", ["No vCenter on the wall - nothing compared (the VMware area needs the \"VMware vCenter\" credential)."])); return; }
    var line = function (n, cls, t, sub, ref) {
      var real = typeof n === "number" && n > 0;
      return h("div", "r" + (real ? " " + cls : " flat"), [h("b", "", [String(n)]), h("div", "", [t, h("small", "", [sub])])],
               ref && real ? {"data-cmp": ref, tabindex: "0", role: "button", title: "The list of these nodes"} : null);
    };
    var curVc = F.vcs.every(function (v, i) { return vcFreshI(i) === "ok"; });
    var vco = coverageCurrent() ? c.vc_only : null, nf = c.vc_read && curVc ? c.not_in_vc || 0 : null;
    var vmRuleNote = "identified by SolarWinds Vendor or MachineType (" + F.vmRule + ")" + (F.vmExclude && F.vmExclude !== "(none)" ? "; excluding " + F.vmExclude : "");
    add(P.cmp, [
      line(vco == null ? "–" : vco, "", "VMs in vCenter, not monitored in SolarWinds", vco == null ? "not counted: SolarWinds' read is not whole and current" : "grey inventory rows in the vCenter only group", "v"),
      line(nf == null ? "–" : nf, "", "SolarWinds VMs not found in vCenter", nf != null ? vmRuleNote : "not counted: not every vCenter's read is current", "n"),
      c.ambiguous ? line(c.ambiguous, "", "Ambiguous inventory matches", "more than one node or VM fits the available names and IPs", "a") : null,
      curVc ? null : h("p", "wx-empty", ["A vCenter is not current: its last read is dated on matched cards."])]);
  }
  // the Spotlight: one group at a time, problems first; steps every DWELL s, or by ◀ ▶ (a click pauses it for 60 s)
  function spotOrder() {
    var rk = {crit: 0, warn: 1, stale: 2, ok: 3, off: 4, info: 5};
    var bg = boardGroups();
    var allowed = bg.groups.concat(F.groups.filter(function (g) {
      return (g.kind === "n" && !bg.svcGrouped) || (g.kind === "v" && coverageCurrent());
    }));
    var priOf = function (g) {
      if (!g) return 9;
      if (g.is_unknown || g.id === "unknown" || g.label === "Service Unknown" || g.name === "Service Unknown") return 4;
      if (g.is_unassigned || g.source_kind === "unassigned" || String(g.label || g.name || "").indexOf("Unassigned (") === 0) return 3;
      if (g.pri === 1) return 0;
      if (g.pri === 2) return 1;
      return 2;
    };
    return allowed.filter(function (g) { return (g.members || g.nodes).length; }).map(function (g) { return {g: g, s: gState(g)}; })
      .sort(function (a, b) { return priOf(a.g) - priOf(b.g) || rk[a.s.st] - rk[b.s.st] || b.s.down - a.s.down || b.s.warn - a.s.warn || String(a.g.label || a.g.name || "").toLowerCase().localeCompare(String(b.g.label || b.g.name || "").toLowerCase()); }).map(function (x) { return x.g; });
  }
  function spotlight() {
    var order = spotOrder();
    if (!order.length) { P.sph.textContent = "Spotlight"; P.spcue.textContent = ""; clear(P.chips); return; }
    var idx = order.map(function (g) { return g.i; }).indexOf(SPOT.g);
    if (idx < 0) { idx = 0; SPOT.g = order[0].i; }
    var g = order[idx];
    var spDisp = serviceDisplay(g.name, ruleGlob(F.serviceFrom || "group:svc_*", "group:svc_*"), g);
    P.sph.textContent = "Spotlight · " + (g.label || spDisp.label || g.name);
    spotCue(idx, order.length);
    clear(P.chips);
    var ns = (g.members || g.nodes).slice().sort(function (a, b) { return RANK[shown(a)] - RANK[shown(b)] || (a.name < b.name ? -1 : 1); });
    var max = 15, show = ns.length > max ? ns.slice(0, max - 1) : ns;
    show.forEach(function (n) {
      var s = shown(n);
      P.chips.appendChild(h("div", "chip " + s, [h("i"), h("b", "", [n.name]),
        h("span", "", [s === "lastdown" || s === "lastwarn" ? phrase(n) : s === "down" ? "down" : s === "off" ? (n.c === "m" ? "unmanaged" : phrase(n)) : n.c === "w" ? (n.loss ? n.loss + "% loss" : n.rt != null ? n.rt + " ms" : "warn") : s === "info" ? "info" : s === "unk" ? "?" : n.rt != null ? n.rt + " ms" : "up"])],
        {"data-k": n.key, tabindex: "0", role: "button", title: n.name + ": click for its card"}));
    });
    var rest = ns.slice(show.length), allUp = rest.every(function (n) { return shown(n) === "up"; });
    if (rest.length) P.chips.appendChild(h("div", "chip rest", [h("b", "", ["+" + rest.length + " more" + (allUp ? " up" : "")])]));
  }
  function spotCue(idx, n) {
    var moving = !frozen() && !OV && SPOT.pausedUntil <= Date.now() && n > 1;
    P.spcue.textContent = "group " + (idx + 1) + " of " + n + " · problems first · " + (OV ? "held while a card is open" : !moving ? (n > 1 ? (SPOT.pausedUntil > Date.now() ? "paused 60 s after a click" : "stepping off") : "one group") : "next in " + SPOT.left + " s") + " · ◀ ▶ to step";
    P.dw.style.width = (moving ? Math.max(0, Math.min(100, (DWELL - SPOT.left) / DWELL * 100)) : 0) + "%";
  }
  function step(d, byHand) {
    var order = spotOrder();
    if (!order.length) return;
    var idx = order.map(function (g) { return g.i; }).indexOf(SPOT.g);
    SPOT.g = order[((idx < 0 ? 0 : idx) + d + order.length) % order.length].i;
    SPOT.left = DWELL;
    if (byHand) SPOT.pausedUntil = Date.now() + 60000;
    services(); spotlight(); drawGrid();
  }
  function footer() {
    clear(P.ft);
    var k = function (cls, t) { return h("span", "k", [h("i", cls), t]); };
    add(P.ft, [k("up", "up"), k("warn", "warning (loss or slow)"), k("down", "down"), k("off", "powered off or unmanaged"), k("unk", "no current data"),
      h("span", "rule", ["SolarWinds every " + F.seconds + " s · current vCenter power can explain a down node"]),
      h("span", "rot rotcue", [A.ROT.on ? "Rotating " + (A.ROT.mode === "styles" ? "styles" : "areas") + " every " + A.ROT.every + " s" : "Rotation off"])]);
  }

  // ---------------------------------------------------------------- the grid (canvas)
  var COLC = {k: "", v: null};
  function colours() {
    var de = document.documentElement, key = de.className + "|" + (de.getAttribute("data-theme") || "") + "|" + (window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)").matches : "");
    if (COLC.k === key && COLC.v) return COLC.v;
    var cs = {}, pr = P.probe;
    ["--fl-up", "--fl-warn", "--fl-crit", "--fl-grey", "--fl-accent", "--wx-ink", "--wx-mute", "--fl-label-ink", "--wx-panel", "--fl-notch"].forEach(function (t) {
      pr.style.color = ""; pr.style.color = "var(" + t + ")"; cs[t] = getComputedStyle(pr).color;
    });
    var f = getComputedStyle(B);
    cs.sans = f.getPropertyValue("--wx-sans").trim() || "sans-serif"; cs.mono = f.getPropertyValue("--wx-mono").trim() || "monospace";
    COLC = {k: key, v: cs};
    return cs;
  }
  // the square size that fits every group in the room: the biggest of 18 to 3 px, in 1 to 3 columns (the shortest column first)
  function layout(gs, Wd, Hd) {
    var best = null;
    [18, 16, 14, 12, 11, 10, 9, 8, 7, 6, 5, 4, 3].some(function (S) {
      [1, 2, 3].some(function (C) {
        var gap = Math.max(1, Math.round(S * 0.24)), colW = (Wd - (C - 1) * 18) / C, per = Math.max(1, Math.floor((colW + gap) / (S + gap)));
        var hs = [], cols = [], i;
        for (i = 0; i < C; i++) { hs.push(0); cols.push([]); }
        gs.forEach(function (g) {
          var rows = Math.ceil(g.nodes.length / per), hh = 22 + rows * (S + gap) + 14, j = hs.indexOf(Math.min.apply(null, hs));
          cols[j].push({g: g, y: hs[j], rows: rows}); hs[j] += hh;
        });
        if (Math.max.apply(null, hs) <= Hd) { best = {S: S, gap: gap, C: C, colW: colW, per: per, cols: cols}; return true; }
        return false;
      });
      return !!best;
    });
    if (!best) {
      var S = 3, gap = 1, C = 3, colW = (Wd - 36) / 3, per = Math.floor((colW + gap) / (S + gap)), hs = [0, 0, 0], cols = [[], [], []];
      gs.forEach(function (g) { var rows = Math.ceil(g.nodes.length / per), j = hs.indexOf(Math.min.apply(null, hs)); cols[j].push({g: g, y: hs[j], rows: rows}); hs[j] += 22 + rows * (S + gap) + 14; });
      best = {S: S, gap: gap, C: C, colW: colW, per: per, cols: cols, cut: true};
    }
    return best;
  }
  function drawGrid() {
    if (!B || !F || !P.gw.isConnected) return;
    var Wd = Math.max(200, P.gw.clientWidth), Hd = Math.max(120, P.gw.clientHeight), dpr = (window.devicePixelRatio || 1) * (LAY.k || 1);
    var cv = P.cv, x = !P.gridList && cv.getContext("2d"), pw = Math.round(Wd * dpr), ph = Math.round(Hd * dpr);
    if (!x) {
      if (!P.gridList) {
        clear(P.gw);
        P.gridList = h("div", "fl-evs all");
        P.gw.appendChild(P.gridList);
        P.gcue.textContent = "click a row for its card · tick to select";
      }
      clear(P.gridList);
      F.nodes.forEach(function (n) { P.gridList.appendChild(row(n)); });
      return;
    }
    if (cv.width !== pw || cv.height !== ph) {                    // the backing store only when the size changed
      cv.style.width = Wd + "px"; cv.style.height = Hd + "px";
      cv.width = pw; cv.height = ph;
    }
    x.setTransform(dpr, 0, 0, dpr, 0, 0);
    x.clearRect(0, 0, Wd, Hd);
    var C = colours(), gs = F.groups.filter(function (g) { return g.nodes.length; }), L = layout(gs, Wd, Hd), S = L.S, gap = L.gap;
    LAY.blocks = []; LAY.S = S;
    var labels = [];
    L.cols.forEach(function (col, ci) {
      var x0 = ci * (L.colW + 18);
      col.forEach(function (b) {
        var g = b.g, c = gState(g), y = b.y;
        x.textBaseline = "alphabetic"; x.textAlign = "left";
        x.font = "600 16px " + C.sans; x.fillStyle = C["--wx-ink"];
        var nm = g.kind === "n" ? "Workloads" : g.name, tw = Math.min(x.measureText(nm).width, L.colW * 0.5);
        x.fillText(fit(x, nm, L.colW * 0.5), x0, y + 15);
        x.font = "500 14px " + C.mono; x.fillStyle = C["--wx-mute"];
        x.fillText(fit(x, KIND[g.kind] || "", L.colW * 0.5 - tw - 30), x0 + tw + 10, y + 15);
        x.fillStyle = c.down ? C["--fl-crit"] : c.warn ? C["--fl-warn"] : C["--wx-mute"]; x.textAlign = "right";
        x.fillText(fit(x, c.n.toLocaleString("en") + " nodes · " + c.label, L.colW * 0.48), x0 + L.colW, y + 15);
        x.textAlign = "left";
        var top = y + 22;
        LAY.blocks.push({name: g.name, kind: g.kind, keys: g.nodes.map(function (n) { return n.key; }), x: x0, y: y, top: top, w: L.colW, per: L.per, rows: b.rows});
        g.nodes.forEach(function (n, i) {
          var cx = x0 + (i % L.per) * (S + gap), cy = top + Math.floor(i / L.per) * (S + gap), s = shown(n);
          if (s === "off") { x.strokeStyle = C["--fl-grey"]; x.lineWidth = Math.max(1, S / 8); x.strokeRect(cx + .75, cy + .75, S - 1.5, S - 1.5); }
          else {
            x.fillStyle = s === "down" ? C["--fl-crit"] : s === "warn" ? C["--fl-warn"] : s === "up" ? C["--fl-up"] : C["--fl-grey"];
            if (s === "unk") x.globalAlpha = .45;
            x.fillRect(cx, cy, S, S);
            x.globalAlpha = 1;
            if (s === "warn" && S >= 7) { x.fillStyle = C["--fl-notch"]; x.fillRect(cx + S * .3, cy + S * .3, S * .4, S * .4); }       // a shape, not a colour only
            if ((s === "lastdown" || s === "lastwarn") && S >= 5) { x.strokeStyle = s === "lastdown" ? C["--fl-crit"] : C["--fl-warn"]; x.setLineDash([2, 2]); x.lineWidth = 1.5; x.strokeRect(cx + .75, cy + .75, S - 1.5, S - 1.5); x.setLineDash([]); }
          }
          if (s === "down") { x.strokeStyle = C["--fl-crit"]; x.lineWidth = 2; x.beginPath(); x.arc(cx + S / 2, cy + S / 2, Math.max(S, 7), 0, 7); x.stroke(); labels.push({n: n, x: cx, y: cy}); }
          if (SEL[n.key]) { x.strokeStyle = C["--fl-accent"]; x.lineWidth = 3; x.strokeRect(cx - 3, cy - 3, S + 6, S + 6); }
        });
        if (SPOT.g === g.i) { x.strokeStyle = C["--fl-accent"]; x.lineWidth = 2; x.strokeRect(x0 - 5, y - 4, L.colW + 10, 22 + b.rows * (S + gap) + 6); }
      });
    });
    // the names of the nodes down: the longest down first, at most 14
    labels.sort(function (a, b) { return (a.n.since || 9e15) - (b.n.since || 9e15); }).slice(0, 14).forEach(function (l) {
      x.font = "700 14px " + C.mono;
      var t = fit(x, l.n.name, 220), w = x.measureText(t).width + 12, lx = Math.min(l.x + S + Math.max(S, 7) / 2 + 6, Wd - w - 2), ly = Math.max(0, Math.min(Hd - 24, l.y + S / 2 - 12));
      x.fillStyle = C["--fl-crit"]; x.beginPath(); if (x.roundRect) x.roundRect(lx, ly, w, 24, 6); else x.rect(lx, ly, w, 24); x.fill();
      x.fillStyle = C["--fl-label-ink"]; x.fillText(t, lx + 6, ly + 16);
    });
    fitList();
    if (L.cut) { x.font = "600 14px " + C.mono; x.fillStyle = C["--wx-mute"]; x.fillText("more nodes than this screen shows at 3 px - the list and the Spotlight have them all", 0, Hd - 4); }
  }
  function fit(x, t, w) {
    t = String(t || "");
    if (w <= 8) return "";
    if (x.measureText(t).width <= w) return t;
    while (t.length > 1 && x.measureText(t + "…").width > w) t = t.slice(0, -1);
    return t + "…";
  }
  function hit(e) {
    var r = P.cv.getBoundingClientRect(), k = r.width / Math.max(1, P.cv.clientWidth || 1), mx = (e.clientX - r.left) / k, my = (e.clientY - r.top) / k, S = LAY.S;
    for (var i = 0; i < LAY.blocks.length; i++) {
      var b = LAY.blocks[i], gap = Math.max(1, Math.round(S * 0.24));
      if (mx < b.x - 4 || mx > b.x + b.w + 4) continue;
      if (my >= b.y - 4 && my < b.top) return {g: F.groups.find(function (g) { return g.name === b.name && g.kind === b.kind; })};
      if (my >= b.top && my < b.top + b.rows * (S + gap)) {
        var col = Math.floor((mx - b.x) / (S + gap)), rw = Math.floor((my - b.top) / (S + gap)), idx = rw * b.per + col;
        if (col >= 0 && col < b.per && idx < b.keys.length) return {n: F.by[b.keys[idx]], mx: mx, my: my};
      }
    }
    return {};
  }

  // ---------------------------------------------------------------- the card (one node) and Share (many)
  function kv(rows) {
    var t = h("div", "kv");
    rows.forEach(function (r) { if (r) { t.appendChild(h("span", "", [r[0]])); t.appendChild(h("b", r[2] || "", [r[1]])); } });
    return t;
  }
  function closeOv() {
    if (!OV) return false;
    OV = null;
    P.ov.classList.remove("on");
    clear(P.ov);
    spotlight();
    return true;
  }
  function cardDetails(n, s) {
    var g = F.groups[n.g] || {}, also = (n.also || []).map(function (i) { return (F.groups[i] || {}).name; }).filter(Boolean);
    var fr = fresh(n), sr = srcOf(n), dt = nodeDowntimeTxt(n);
    var svcDisp = n._resolvedSvc || (g.kind === "n" ? "no group (Workloads)" : g.name || "-");
    var srcNote = n._sourceKind === "service_hosts" ? "from portal_wall_service_hosts" : (n._sourceTag || "");
    return [
      n._isNetwork
        ? ["Group", "Network equipment" + (n._networkClass ? " · " + n._networkClass : "")]
        : ["Service", svcDisp + (srcNote ? " · " + srcNote : "") + (also.length ? " · also in " + also.join(", ") : "")],
      n._isNetwork ? ["Classification", n._networkSummary || ("classified as network equipment" + (n._networkReasons && n._networkReasons.length ? ": " + n._networkReasons.join("; ") : ""))] : null,
      ["IP", n.ip || "none known", "mono"],
      ["Status", (n.unmanaged ? "unmanaged" : statusWord(n, s).toLowerCase()) + (n.why && (n.c !== "p" || s === "off") ? " · " + n.why : ""), sevOf(s)],
      n.vconly ? null : ["Since", dt || (n.since ? hm(n.since) + (n.exact ? "" : " or earlier") + " (" + A.dur(NOW() - n.since) + (n.exact ? "" : "+") + ")" : n.c === "u" ? "-" : "not known yet (seen at the first read)")],
      n.vconly ? null : ["Response / loss", (n.c === "d" ? "no reply" : n.rt != null ? n.rt + " ms" : "-") + " · " + (n.loss != null ? n.loss + "% loss" : "loss not read"), "mono"],
      n.vm ? ["vCenter says:", vmText(n)] : null,
      n.vconly ? null : ["SolarWinds says", (sevOf(s) !== "stale" && n.said || "-") + (n.model ? " · " + n.model : "") + (n.polled != null ? " · polled " + A.hms(n.polled * 1000) : "")],
      ["Source", sr.name + " · " + (sr.asof != null ? "as of " + A.hms(sr.asof * 1000) + " (" + agoS(sr.asof) + ")" : "never read") + (fr === "ok" ? "" : fr === "late" ? " · LATE" : " · NOT CURRENT")],
      ["Check", n.vconly ? "vSphere Client of " + n.vc + " › VM " + n.name + " › Summary" : "SolarWinds › Node Details of " + n.name + (n.vm ? "; vSphere Client › VM › Summary" : "")]];
  }
  function nodeOrder(a, b) {
    return RANK[shown(a)] - RANK[shown(b)] || (a.since || 9e15) - (b.since || 9e15) || (a.name < b.name ? -1 : a.name > b.name ? 1 : 0);
  }
  function openCard(L, kind, refreshing) {
    L = L.filter(Boolean);
    if (!L.length) return;
    var one = L.length === 1 && kind !== "bulk";
    if (!one) L = L.slice().sort(nodeOrder);
    var n = L[0], s = shown(n);
    var keys = L.map(function (m) { return m.key; }), rows = L.map(share), context = ctx(L, kind);
    var details = one ? cardDetails(n, s) : null;
    // The share's creation time is stamped when it opens. Only changes to the selected content need a new preview.
    var signature = JSON.stringify([keys, rows, details, context.stale, context.site, context.src, context.zone, one ? context.asof : null]);
    if (refreshing && signature === OV.signature) return;
    var focusIndex = refreshing ? Array.prototype.indexOf.call(P.ov.querySelectorAll("button"), document.activeElement) : -1;
    OV = {kind: kind || "card", keys: keys, signature: signature};
    clear(P.ov);
    var x = h("button", "x", ["×"], {type: "button", title: "Close (Esc)", "aria-label": "Close"});
    x.addEventListener("click", closeOv);
    var head = one ? h("h2", "", [h("span", "tag " + sevOf(s), [statusWord(n, s)]), h("span", "nm", [n.name]), h("small", "", [svcOf(n)]), x]) :
      h("h2", "", [h("span", "nm", ["Share " + L.length + " node" + (L.length === 1 ? "" : "s") + " to Teams"]),
        h("small", "", [L.filter(function (m) { return shown(m) === "down"; }).length + " down · " + L.filter(function (m) { return shown(m) === "warn"; }).length + " warning"]), x]);
    var extra = [];
    if (one) {
      var as = h("button", "", [SEL[n.key] ? "Remove from selection" : "Add to selection"], {type: "button", title: "Tick it in the Not up list (to share several at once)"});
      as.addEventListener("click", function () { if (SEL[n.key]) delete SEL[n.key]; else SEL[n.key] = 1; as.textContent = SEL[n.key] ? "Remove from selection" : "Add to selection"; notUp(); drawGrid(); });
      extra.push(as);
    }
    var sh = nodesPanel(rows, context, extra, function () {
      var latest = keys.map(function (key) { return F.by[key]; }).filter(Boolean);
      if (!one) latest.sort(nodeOrder);
      return [latest.map(share), ctx(latest, kind)];
    });
    var card = h("div", "fl-card" + (one ? "" : " bulk"), [head, details ? h("div", "fl-cb", [kv(details)]) : null, sh], {role: "dialog", "aria-modal": "true", "aria-label": one ? n.name : "Share to Teams"});
    P.ov.appendChild(card);
    P.ov.classList.add("on");
    var focus = focusIndex >= 0 ? P.ov.querySelectorAll("button")[focusIndex] : null;
    if (focus) focus.focus();
    else if (!refreshing && sh.__focus) sh.__focus.focus();
    spotlight();
  }
  // the full list (from "+N more") and the comparison's lists: rows with checkboxes, Share these
  function comparisonRows(w) {
    return F.nodes.filter(function (n) {
      if (n.vmExcluded) return false;
      if (w === "v") return coverageCurrent() && n.vconly;
      if (w === "n" && !F.vcs.every(function (_, i) { return vcFreshI(i) === "ok"; })) return false;
      return n.flags.includes(w);
    });
  }
  function openList(title, filter, note, limit) {
    var L = filter ? comparisonRows(filter) : notUpList();
    OV = {kind: "list", title: title, filter: filter, note: note};
    clear(P.ov);
    var x = h("button", "x", ["×"], {type: "button", title: "Close (Esc)", "aria-label": "Close"});
    x.addEventListener("click", closeOv);
    var selB = h("button", "btn", ["Tick all of these"], {type: "button"});
    var selcModal = h("span", "selc", ["0 selected"], {"aria-live": "polite"});
    var clrModal = h("button", "btn lnk", ["Clear"], {type: "button", title: "Untick selected nodes in this list", hidden: true});
    var cp = getCopy();
    var modalBar = cp && cp.createFeedbackBar ? cp.createFeedbackBar() : h("div", "copy-bar", null, {hidden: true});
    var pickedInList = function () {
      return L.map(function (n) { return F.by[n.key]; }).filter(function (n) { return n && SEL[n.key]; }).sort(nodeOrder);
    };
    var mkModalShare = cp && (cp.createShareControl || cp.createSplitControl);
    var copyAllModal = mkModalShare ? mkModalShare({
      cls: "pri fl-copy-all", scope: "all", withCount: true, count: L.length,
      title: "Share shown or selected nodes in this list to Teams (picture card + text)",
      ariaLabel: "Share nodes to Teams",
      isEmpty: function () { return !(pickedInList().length || L.length); },
      onShare: function (btn, finish) {
        var sel = pickedInList();
        var now = sel.length ? sel : L.map(function (n) { return F.by[n.key]; }).filter(Boolean);
        if (!now.length) { finish(); return Promise.resolve(); }
        return copyNodesList(now, "both", btn, modalBar, finish);
      }
    }) : null;
    var box = h("div", "fl-evs all");
    var syncModalSel = function () {
      var nsel = pickedInList().length;
      selcModal.textContent = nsel + " selected";
      selcModal.classList.toggle("has-sel", nsel > 0);
      clrModal.hidden = nsel === 0;
      if (copyAllModal && copyAllModal.setSelection) copyAllModal.setSelection(nsel, L.length, "node");
      else if (copyAllModal && copyAllModal.setCount) copyAllModal.setCount(nsel || L.length);
      box.querySelectorAll(".ev").forEach(function (ev) {
        var k = ev.getAttribute("data-k"), cb = ev.querySelector("input[type=checkbox][data-k]");
        var on = !!(k && SEL[k]);
        if (cb) cb.checked = on;
        ev.classList.toggle("srv-selected", on);
      });
    };
    OV.syncSel = syncModalSel;
    var shownRows = 0, more = h("button", "btn", [""], {type: "button"});
    var page = function () {                                           // 200 rows at a time: every one reachable, none built ahead
      L.slice(shownRows, shownRows + 200).forEach(function (n) { box.insertBefore(row(n, "", modalBar), more); });
      shownRows = Math.min(L.length, shownRows + 200);
      OV.limit = shownRows;
      more.hidden = shownRows >= L.length;
      more.textContent = "Show " + Math.min(200, L.length - shownRows) + " more (" + (L.length - shownRows) + " not shown yet)";
    };
    box.appendChild(more);
    more.addEventListener("click", function (e) { e.stopPropagation(); page(); });
    do { page(); } while (shownRows < Math.min(limit || 200, L.length));
    selB.addEventListener("click", function () { L.forEach(function (n) { if (F.by[n.key]) SEL[n.key] = 1; }); syncModalSel(); notUp(); drawGrid(); });
    clrModal.addEventListener("click", function () { L.forEach(function (n) { delete SEL[n.key]; }); LAST_SEL = ""; syncModalSel(); notUp(); drawGrid(); });
    syncModalSel();
    P.ov.appendChild(h("div", "fl-card list", [h("h2", "", [h("span", "nm", [title]), h("small", "", [filter === "v" && !coverageCurrent() ? "–" : L.length + " node" + (L.length === 1 ? "" : "s")]), x]),
      note ? h("p", "fl-note", [note]) : null, h("div", "evh", [selB, copyAllModal, selcModal, clrModal, h("span", "srv-sel-cue fl-click", ["Tick or Space to select · Shift+click range · click row for card"])]), box, modalBar], {role: "dialog", "aria-modal": "true", "aria-label": title}));
    P.ov.classList.add("on");
    if (!limit) x.focus();
    spotlight();
  }
  function selected() { return Object.keys(SEL).map(function (k) { return F.by[k]; }).filter(Boolean).sort(nodeOrder); }

  // ---------------------------------------------------------------- events
  function wire() {
    B.addEventListener("click", function (e) {
      if (!F) return;
      var t = e.target;
      if (t.closest && t.closest(".copy-split,.share-teams")) return;
      if (t.closest(".fl-card") && t.closest("button") && !t.closest(".fl-evs")) return;    // the card's own buttons
      var cb = t.closest("input[type=checkbox][data-k]");
      if (cb) {
        var ck = cb.getAttribute("data-k"), inList = P.evs.contains(cb), on = !!cb.checked;
        if (e.shiftKey && LAST_SEL && LAST_SEL !== ck) {
          var scope = cb.closest(".fl-evs") || P.evs;
          var ks = [].map.call(scope.querySelectorAll("input[type=checkbox][data-k]"), function (x) { return x.getAttribute("data-k"); });
          var aI = ks.indexOf(LAST_SEL), bI = ks.indexOf(ck);
          if (aI >= 0 && bI >= 0) {
            for (var ri = Math.min(aI, bI); ri <= Math.max(aI, bI); ri++) { if (on) SEL[ks[ri]] = 1; else delete SEL[ks[ri]]; }
          }
        }
        if (on) SEL[ck] = 1; else delete SEL[ck];
        LAST_SEL = ck;
        if (inList) { notUp(); var again = P.evs.querySelector('input[data-k="' + (window.CSS && CSS.escape ? CSS.escape(ck) : ck) + '"]'); if (again) again.focus(); }
        else { notUp(); if (OV && OV.syncSel) OV.syncSel(); }                    // ticked in the full list: the panel's boxes and count follow
        drawGrid(); e.stopPropagation(); return;
      }
      var k = t.closest("[data-k]");
      if (k && F.by[k.getAttribute("data-k")]) { openCard([F.by[k.getAttribute("data-k")]]); return; }
      var g = t.closest("[data-g]");
      if (g) { SPOT.g = +g.getAttribute("data-g"); SPOT.left = DWELL; SPOT.pausedUntil = Date.now() + 60000; services(); spotlight(); drawGrid(); return; }
      var cm = t.closest("[data-cmp]");
      if (cm) {
        var w = cm.getAttribute("data-cmp");
        openList({v: "VMs in vCenter, not monitored in SolarWinds", n: "SolarWinds VMs not found in vCenter", a: "Ambiguous inventory matches"}[w], w,
                 w === "n" ? "A node is a VM by its Vendor or MachineType (" + F.vmRule + ")" + (F.vmExclude && F.vmExclude !== "(none)" ? ", excluding " + F.vmExclude : "") + "; not found by exact name or guest IP in any vCenter." : "");
        return;
      }
      var dtb = t.closest("[data-tab]");
      if (dtb && P.drawer && P.drawer.contains(dtb)) { setDrawerTab(dtb.getAttribute("data-tab")); if (DRAWER.tab === "notup") soon(fitList); if (DRAWER.tab === "spot") soon(drawGrid); return; }
      var dp = t.closest("[data-open-drawer]");
      if (dp) { setDrawer(true, dp.getAttribute("data-open-drawer") || "notup"); return; }
      if (t === P.panelsBtn) { setDrawer(!DRAWER.open); return; }
      if (t === P.drawerClose || t === P.drawerOv) { setDrawer(false); return; }
      if (t === P.boardSelBtn) { DRAWER.selectMode = !DRAWER.selectMode; services(); notUp(); return; }
      if (t === P.boardSelAllDown) { notUpList().forEach(function (n) { if (shown(n) === "down") SEL[n.key] = 1; }); services(); notUp(); drawGrid(); return; }
      if (t === P.boardClr) { SEL = Object.create(null); LAST_SEL = ""; services(); notUp(); drawGrid(); return; }
      if (t === P.selall) { notUpList().forEach(function (n) { if (shown(n) === "down") SEL[n.key] = 1; }); services(); notUp(); drawGrid(); return; }
      if (t === P.clr) { SEL = Object.create(null); LAST_SEL = ""; services(); notUp(); drawGrid(); return; }
      if (t === P.more) { openList("Not up · worst first"); return; }
      if (t === P.prev || t === P.next) { step(t === P.next ? 1 : -1, true); return; }
      if (t === P.ov) closeOv();
    });
    B.addEventListener("keydown", function (e) {           // a source's chip ([data-d]) is the page's own: it opens the source's card
      if (!F) return;
      if ((e.key === "Enter" || e.key === " ") && e.target.matches("[role=button]") && !e.target.closest("button,input,[data-d]")) { e.preventDefault(); e.target.click(); }
    });
    P.cv.addEventListener("mousemove", function (e) {
      var r = hit(e);
      if (!r.n) { P.tip.classList.remove("on"); P.cv.style.cursor = r.g ? "pointer" : "default"; return; }
      P.cv.style.cursor = "pointer";
      var n = r.n, s = shown(n);
      clear(P.tip);
      add(P.tip, [h("b", "", [n.name]), " · " + svcOf(n), h("br"), (n.ip || "no IP") + " · " + phrase(n),
        h("br"), h("span", "mute", [s === "unk" ? "grey: no current data" : "click for the card · Ctrl+click to select"])]);
      P.tip.classList.add("on");
      P.tip.style.left = Math.max(0, Math.min(r.mx + 18, P.gw.clientWidth - 340)) + "px";
      P.tip.style.top = Math.max(0, Math.min(r.my + 18, P.gw.clientHeight - 96)) + "px";
    });
    P.cv.addEventListener("mouseleave", function () { P.tip.classList.remove("on"); });
    P.cv.addEventListener("click", function (e) {
      var r = hit(e);
      if (r.n) {
        if (e.ctrlKey || e.metaKey || e.shiftKey) { if (SEL[r.n.key]) delete SEL[r.n.key]; else SEL[r.n.key] = 1; notUp(); drawGrid(); }
        else openCard([r.n]);
      } else if (r.g) { SPOT.g = r.g.i; SPOT.left = DWELL; SPOT.pausedUntil = Date.now() + 60000; services(); spotlight(); drawGrid(); }
    });
    // Esc closes the card first, then the drawer (and never leaves kiosk while one is open); ← → step the Spotlight
    document.addEventListener("keydown", function (e) {
      if (!F || !A || A.S.area !== "monitor" || !B || !B.isConnected) return;
      if (e.key === "Escape" && OV) { e.stopImmediatePropagation(); e.preventDefault(); closeOv(); return; }
      if (e.key === "Escape" && DRAWER.open) { e.stopImmediatePropagation(); e.preventDefault(); setDrawer(false); return; }
      if (OV || (e.target.closest && e.target.closest("select,input,textarea"))) return;
      if (e.key === "ArrowRight" || e.key === "ArrowLeft") { e.preventDefault(); step(e.key === "ArrowRight" ? 1 : -1, true); }
    }, true);
  }
  // the test harness (data-test) only: ?monitor=one | bulk opens a card at once (the screenshots); ?node=<key> on any wall: its card
  var OPENED = false;
  function firstOpen() {
    if (OPENED || !F) return;
    OPENED = true;
    var q = A.qs, k = q.get("node");
    if (k && Object.prototype.hasOwnProperty.call(F.by, k)) { openCard([F.by[k]]); return; }
    if (!A.test) return;
    var downs = notUpList().filter(function (n) { return shown(n) === "down"; });
    if (q.get("monitor") === "one" && downs.length) openCard([downs[0]]);
    if (q.get("monitor") === "bulk" && downs.length) { downs.forEach(function (n) { SEL[n.key] = 1; }); notUp(); drawGrid(); openCard(selected(), "bulk"); }
    if (q.get("monitor") === "list") openList("Not up · worst first");
  }

  // ---------------------------------------------------------------- the clock: the Spotlight's dwell, a read every 30 s, the hold while a card is open
  var tick = 0, LASTSIG = "";
  setInterval(function () {
    if (!A || !B || !B.isConnected || A.S.area !== "monitor" || document.hidden) return;
    tick++;
    if (OV && A.ROT.on) A.ROT.resumeAt = Date.now() + A.idleResume * 1000;     // a card open holds the rotation
    if (!frozen() && tick % 30 === 0) load(false);
    if (!F || frozen()) return;
    P.clock.firstChild.textContent = A.hms(NOW());
    ages();
    if (sig() !== LASTSIG) { refresh(); return; }       // a source went LATE / NOT CURRENT: drawn again at once
    if (!OV && SPOT.pausedUntil <= Date.now()) {
      SPOT.left--;
      if (SPOT.left <= 0) { step(1, false); return; }
    }
    var order = spotOrder();
    if (order.length) spotCue(Math.max(0, order.map(function (g) { return g.i; }).indexOf(SPOT.g)), order.length);
  }, 1000);

  function esc(t) {
    return String(t == null ? "" : t).replace(/[&<>"']/g, function (ch) { return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[ch]; });
  }
  function shareElement(tag, cls, kids, at) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    for (var k in at || {}) if (at[k] != null) e.setAttribute(k, at[k]);
    (kids || []).forEach(function (c) { if (c != null) e.appendChild(typeof c === "string" ? document.createTextNode(c) : c); });
    return e;
  }
  // 1.145.0: single shared clipboard helper from portal.js (window.SAPortalCopy); never a diverged copy.
  function getCopy() {
    return window.SAPortalCopy || null;
  }
  // Monitor share control: unified Share to Teams via window.SAPortalCopy (picture card + text together).
  function actions(o) {
    var cp = getCopy();
    var say = o.say;
    var runShare = function (btn, finish) {
      var c = getCopy();
      if (!c || !c.shareToTeams) {
        if (say) say.textContent = "Copy helper is not loaded.";
        if (finish) finish();
        return Promise.resolve();
      }
      if (o.prepare) o.prepare();
      var cv = o.canvas ? o.canvas() : null;
      return c.shareToTeams({
        plain: o.text(), html: o.html(), canvas: cv, width: 720,
        alt: o.pic || "Ops monitor snapshot", filename: o.file || "ops-monitor.png",
        button: btn, focusEl: btn, bar: say, onDone: finish
      });
    };
    if (cp && (cp.createShareControl || cp.createSplitControl)) {
      return [(cp.createShareControl || cp.createSplitControl)({
        cls: "pri", scope: "fleet-share",
        title: "Share picture card and text to Teams",
        onShare: runShare
      })];
    }
    var lbl = shareElement("span", "t", ["Share to Teams"]);
    var shareBtn = shareElement("button", "share-teams pri", [lbl], {
      type: "button", title: "Share picture card and text to Teams"
    });
    shareBtn.addEventListener("click", function (ev) {
      ev.preventDefault(); ev.stopPropagation();
      var finished = false;
      var finish = function () { finished = true; shareBtn.disabled = false; };
      runShare(shareBtn, finish);
      if (!finished) shareBtn.disabled = true;
    });
    return [shareBtn];
  }
  var NSEV = {crit: {c: "#e0454b", ink: "#ffffff"}, warn: {c: "#e8a92c", ink: "#1a1200"}, stale: {c: "#8b95a3", ink: "#111418"},
              off: {c: "#8b95a3", ink: "#111418"}, ok: {c: "#2f9e65", ink: "#ffffff"}};
  var S_RK = {crit: 0, warn: 1, stale: 2, off: 3, ok: 4};
  var PIC_MAX = 40, TEXT_MAX = 200;
  function rowSinceMs(n) {
    if (n && typeof n.since === "number" && n.since > 0) return n.since < 1e11 ? n.since * 1000 : n.since;
    return 0;
  }
  function fmtDurSec(sec) {
    var m = Math.max(0, Math.round(sec / 60));
    if (m < 60) return m + " min";
    if (m >= 1440) { var dd = Math.floor(m / 1440), hh = Math.floor((m % 1440) / 60); return dd + " d" + (hh ? " " + hh + " h" : ""); }
    return Math.floor(m / 60) + " h" + (m % 60 ? " " + (m % 60) + " min" : "");
  }
  function rowServer(n) {
    if (n.server) return String(n.server);
    if (n.ip && n.host) return n.ip + " / " + n.host;
    return n.ip || n.host || "no IP";
  }
  function rowService(n) { return n.svc || "no group"; }
  function rowDownSince(n, ctx) {
    if (n.downSince) return String(n.downSince);
    var ms = rowSinceMs(n);
    if (ms) {
      var z = (ctx && (ctx.tz || ctx.zone)) || "UTC", t = "";
      try {
        var nowMs = (ctx && typeof ctx.now === "number") ? (ctx.now < 1e11 ? ctx.now * 1000 : ctx.now) : Date.now();
        var hmFmt = new Intl.DateTimeFormat("en-GB", {timeZone: z, hour: "2-digit", minute: "2-digit", hour12: false});
        t = nowMs - ms > 20 * 3600000
          ? new Intl.DateTimeFormat("en-GB", {timeZone: z, day: "2-digit", month: "short"}).format(new Date(ms)) + " " + hmFmt.format(new Date(ms))
          : hmFmt.format(new Date(ms));
      } catch (e) { t = new Date(ms).toISOString().slice(11, 16); }
      return t + (n.exact === false ? " or earlier" : "");
    }
    var ph = String(n.phrase || "");
    var m = ph.match(/\(since\s+([^)]+)\)/i) || ph.match(/\bsince\s+([^,)]+)/i);
    if (m) return m[1].trim();
    return "\u2014";
  }
  function rowDownFor(n) {
    if (n.downFor) return String(n.downFor);
    if (typeof n.downSec === "number" && Number.isFinite(n.downSec)) return fmtDurSec(n.downSec) + (n.exact === false ? "+" : "");
    var ph = String(n.phrase || "");
    var m = ph.match(/^down\s+(at least\s+)?([^(]+)/i);
    if (m) return m[2].trim() + (m[1] ? "+" : "");
    var m2 = ph.match(/\(([^,)]+?)(?:,\s*since|\))/i);
    if (m2 && !/^since\b/i.test(m2[1].trim())) return m2[1].trim();
    return ph || "\u2014";
  }
  function rowDownSec(n) {
    if (typeof n.downSec === "number" && Number.isFinite(n.downSec)) return n.downSec;
    var dur = rowDownFor(n);
    if (!dur || dur === "-" || dur === "\u2014") return -1;
    var sec = 0, hit = false, m;
    if ((m = dur.match(/(\d+)\s*d\b/i))) { sec += (+m[1]) * 86400; hit = true; }
    if ((m = dur.match(/(\d+)\s*h\b/i))) { sec += (+m[1]) * 3600; hit = true; }
    if ((m = dur.match(/(\d+)\s*m(?:in)?\b/i))) { sec += (+m[1]) * 60; hit = true; }
    if ((m = dur.match(/(\d+)\s*s\b/i))) { sec += (+m[1]); hit = true; }
    return hit ? sec : -1;
  }
  function sortShareRows(L) {
    var rows = L || [];
    var hasPri = rows.some(function (n) { return n && (n.pri === 1 || n.pri === 2 || n.pri === 3 || n.pri === 0 || n.is_unassigned || n.is_unknown); });
    var priRankOf = function (n) {
      if (!n) return 9;
      var sv = String(n.svc || "");
      if (n.is_unknown || sv === "Service Unknown") return 4;
      if (n.is_unassigned || sv.indexOf("Unassigned (") === 0) return 3;
      if (n.pri === 1) return 0;
      if (n.pri === 2) return 1;
      return 2;
    };
    return rows.map(function (n, i) { return [n, i]; }).sort(function (a, b) {
      var na = a[0], nb = b[0];
      if (hasPri) {
        var pa = priRankOf(na), pb = priRankOf(nb);
        if (pa !== pb) return pa - pb;
      }
      var ra = S_RK[na.sev] !== undefined ? S_RK[na.sev] : 2;
      var rb = S_RK[nb.sev] !== undefined ? S_RK[nb.sev] : 2;
      if (ra !== rb) return ra - rb;
      if (hasPri) {
        var svCmp = String(na.svc || "").toLowerCase().localeCompare(String(nb.svc || "").toLowerCase());
        if (svCmp !== 0) return svCmp;
      }
      var sa = rowSinceMs(na), sb = rowSinceMs(nb);
      if (sa && sb && sa !== sb) return sa - sb;
      if (sa && !sb) return -1;
      if (!sa && sb) return 1;
      var da = rowDownSec(na), db = rowDownSec(nb);
      if (da >= 0 && db >= 0 && da !== db) return db - da;
      if (da >= 0 && db < 0) return -1;
      if (da < 0 && db >= 0) return 1;
      return a[1] - b[1];
    }).map(function (p) { return p[0]; });
  }
  function isSingleCard(L, ctx) { return L.length === 1 && !(ctx && ctx.bulk); }
  function nline(n, ctx, mixed) {
    var c = ctx && typeof ctx === "object" ? ctx : null;
    var nodeCol = (mixed === true && n.st && n.st !== "DOWN" ? "[" + n.st + "] " : "") + (n.name || "unknown");
    return [nodeCol, rowServer(n), rowService(n), rowDownSince(n, c), rowDownFor(n)].join(" | ");
  }
  function nhead(L, ctx) {
    ctx = ctx || {};
    if (isSingleCard(L, ctx)) return "[" + L[0].st + "] " + L[0].name + " - " + (L[0].svc || "no group");
    var down = L.filter(function (n) { return n.st === "DOWN" || n.sev === "crit"; }).length;
    var warn = L.filter(function (n) { return n.sev === "warn"; }).length;
    var other = L.length - down - warn;
    var allBad = L.every(function (n) { return !n.up && n.st !== "INFO"; });
    var timeStr = [ctx.day, ctx.stamp, ctx.zone].filter(Boolean).join(" ");
    var cntStr = down === L.length
      ? down + " node" + (down === 1 ? "" : "s") + " down"
      : down > 0
        ? down + " node" + (down === 1 ? "" : "s") + " down" + (warn ? ", " + warn + " warning" : "") + (other ? ", " + other + " other" : "")
        : warn === L.length
          ? warn + " node" + (warn === 1 ? "" : "s") + " warning"
          : L.length + (allBad ? " nodes not up" : " nodes");
    return [ctx.site, timeStr, cntStr].filter(Boolean).join(" \u00b7 ");
  }
  // the link back to the wall: http(s) only (anything else: the wall's own path, never a script)
  function safeLink(u) { return /^https?:\/\//i.test(String(u || "")) ? String(u) : "#"; }
  function ntext(L, ctx) {
    ctx = ctx || {};
    var one = isSingleCard(L, ctx);
    var rows = one ? L : sortShareRows(L);
    var out = [nhead(rows, ctx)];
    if (one) {
      var n = rows[0];
      out.push("IP " + (n.ip || "none") + (n.host ? " · Host " + n.host : "") + " · " + n.phrase + (n.loss ? " · " + n.loss + "% loss" : ""));
      if (n.vc) out.push("vCenter says: " + n.vc);
      out.push("Source: " + ctx.src + " · as of " + (ctx.asof || ctx.stamp) + (ctx.site ? " · " + ctx.site : ""));
      if (ctx.stale) out.push("Not current: " + ctx.stale);
      return out.join("\n") + "\nWall: " + ctx.link;
    }
    var mixed = !rows.every(function (n) { return n.st === "DOWN"; });
    out.push("");
    out.push("Node | Server | Service | Down since | Down for");
    rows.slice(0, TEXT_MAX).forEach(function (n) {
      out.push(nline(n, ctx, mixed) + (n.vc ? " · vCenter says: " + n.vc : ""));
    });
    if (rows.length > TEXT_MAX) out.push("+" + (rows.length - TEXT_MAX) + " more on the wall");
    if (ctx.stale) out.push("Not current: " + ctx.stale);
    out.push("");
    out.push("Wall: " + ctx.link);
    return out.join("\n");
  }
  function nhtml(L, ctx) {
    ctx = ctx || {};
    var td = function (t, st) { return "<td" + (st ? ' style="' + st + '"' : "") + ">" + esc(t) + "</td>"; };
    var th = function (t, st) { return "<th" + (st ? ' style="' + st + '"' : "") + ">" + esc(t) + "</th>"; };
    var one = isSingleCard(L, ctx);
    var rows = one ? L : sortShareRows(L);
    var link = safeLink(ctx.link);
    var linkTxt = link === "#" ? "Open on the wall" : ctx.link;
    if (one) {
      var n0 = rows[0], c0 = (NSEV[n0.sev] || NSEV.stale).c;
      var oneRow = "<tr>" + td(n0.st, "color:" + c0 + ";font-weight:700;padding-right:10px") + "<td style=\"padding-right:10px\"><b>" + esc(n0.name) + "</b></td>" +
        td(rowService(n0), "padding-right:10px") + td(rowServer(n0), "padding-right:10px") + td(n0.phrase) + "</tr>";
      return "<p><b>" + esc(nhead(rows, ctx)) + "</b>" + (ctx.site ? " · " + esc(ctx.site) : "") + "</p><table>" + oneRow + "</table>" +
        (n0.vc ? "<p>vCenter says: " + esc(n0.vc) + "</p>" : "") +
        "<p>Source: " + esc(ctx.src) + " · as of " + esc(ctx.asof || ctx.stamp) + "</p>" +
        (ctx.stale ? "<p><i>Not current: " + esc(ctx.stale) + "</i></p>" : "") +
        '<p><a href="' + esc(link) + '">Open on the wall</a> · ' + esc(ctx.src) + "</p>";
    }
    var mixed = !rows.every(function (n) { return n.st === "DOWN"; });
    var thSt = "text-align:left;padding:4px 10px 4px 0;border-bottom:1px solid #8b95a3;font-weight:700";
    var headRow = "<tr>" + th("Node", thSt) + th("Server", thSt) + th("Service", thSt) + th("Down since", thSt) + th("Down for", thSt) + "</tr>";
    var bodyRows = rows.slice(0, TEXT_MAX).map(function (n) {
      var c = (NSEV[n.sev] || NSEV.stale).c;
      var tag = mixed && n.st && n.st !== "DOWN" ? '<span style="color:' + c + ';font-weight:700">[' + esc(n.st) + ']</span> ' : "";
      var durStyle = "padding:3px 10px 3px 0;font-weight:700" + (n.sev === "crit" ? ";color:" + c : n.sev === "warn" ? ";color:#b87800" : "");
      return "<tr><td style=\"padding:3px 10px 3px 0\">" + tag + "<b>" + esc(n.name) + "</b></td>" +
        td(rowServer(n), "padding:3px 10px 3px 0") + td(rowService(n), "padding:3px 10px 3px 0") +
        td(rowDownSince(n, ctx), "padding:3px 10px 3px 0") +
        td(rowDownFor(n) + (n.vc ? " · vCenter says: " + n.vc : ""), durStyle) + "</tr>";
    }).join("");
    return "<p><b>" + esc(nhead(rows, ctx)) + "</b></p><table style=\"border-collapse:collapse\"><thead>" + headRow + "</thead><tbody>" + bodyRows + "</tbody></table>" +
      (rows.length > TEXT_MAX ? "<p>+" + (rows.length - TEXT_MAX) + " more on the wall</p>" : "") +
      (ctx.stale ? "<p><i>Not current: " + esc(ctx.stale) + "</i></p>" : "") +
      '<p>Wall: <a href="' + esc(link) + '">' + esc(linkTxt) + "</a> · " + esc(ctx.src) + "</p>";
  }
  function npicture(L, ctx) {
    ctx = ctx || {};
    var cv = document.createElement("canvas"), x = cv.getContext("2d");
    if (!x) return null;
    var one = isSingleCard(L, ctx);
    var rows = one ? L : sortShareRows(L);
    var shown = rows.slice(0, PIC_MAX), more = rows.length - shown.length;
    var sans = "Figtree, 'Segoe UI', Arial, sans-serif", mono = "'Fira Code', Consolas, monospace";
    var worst = one ? rows[0].sev : rows.some(function (n) { return n.sev === "crit"; }) ? "crit" : rows.some(function (n) { return n.sev === "warn"; }) ? "warn" : "stale";
    if (one) {
      var Wd = 1000, Hh = 330;
      cv.width = Wd * 2; cv.height = Hh * 2; x.scale(2, 2);
      x.fillStyle = "#15181d"; x.fillRect(0, 0, Wd, Hh);
      x.fillStyle = (NSEV[worst] || NSEV.stale).c; x.fillRect(0, 0, 12, Hh);
      x.fillStyle = "#f3f5f7"; x.font = "700 30px " + sans;
      x.fillText(fit(x, rows[0].name, 560), 36, 52);
      x.font = "600 16px " + mono; x.fillStyle = "#9aa3ae"; x.textAlign = "right";
      x.fillText(fit(x, (ctx.site ? ctx.site + " · " : "") + [ctx.day, ctx.stamp, ctx.zone].filter(Boolean).join(" "), 360), Wd - 30, 50);
      x.textAlign = "left"; x.fillStyle = "#c9d0d8"; x.font = "500 18px " + sans;
      x.fillText(fit(x, rowService(rows[0]) + " · " + rowServer(rows[0]), Wd - 72), 36, 82);
      var n = rows[0], s = NSEV[n.sev] || NSEV.stale;
      x.fillStyle = s.c; x.fillRect(36, 110, 6, 112);
      x.font = "700 15px " + mono; var bw = x.measureText(n.st).width + 20;
      x.fillRect(58, 112, bw, 26); x.fillStyle = s.ink; x.fillText(n.st, 68, 130);
      x.fillStyle = "#f3f5f7"; x.font = "700 26px " + sans; x.fillText(fit(x, n.phrase, Wd - 120 - bw), 70 + bw, 134);
      x.fillStyle = "#c9d0d8"; x.font = "500 19px " + sans;
      x.fillText(fit(x, n.said || "", Wd - 110), 58, 170);
      x.fillText(fit(x, n.vc ? "vCenter says: " + n.vc : "", Wd - 110), 58, 202);
      if (ctx.stale) { x.fillStyle = "#f3c46a"; x.font = "600 17px " + sans; x.fillText(fit(x, "NOT CURRENT: " + ctx.stale, Wd - 110), 58, 236); }
      x.fillStyle = "#9aa3ae"; x.font = "500 14px " + mono;
      x.fillText(fit(x, "Source " + ctx.src + (ctx.asof ? " · as of " + ctx.asof : "") + (ctx.link ? " · Wall: " + ctx.link : " · Ops center wall"), Wd - 72), 36, Hh - 18);
      return cv;
    }
    var mixed = !rows.every(function (n) { return n.st === "DOWN"; });
    var Wd = 1120, compact = shown.length > 15, rowH = compact ? 26 : 30;
    var headH = ctx.stale ? 104 : 84, colH = 26, moreH = more > 0 ? 30 : 0, footH = 34;
    var Hh = headH + colH + shown.length * rowH + moreH + footH;
    cv.width = Wd * 2; cv.height = Hh * 2; x.scale(2, 2);
    x.fillStyle = "#141922"; x.fillRect(0, 0, Wd, Hh);
    x.fillStyle = (NSEV[worst] || NSEV.stale).c; x.fillRect(0, 0, 8, Hh);
    x.textAlign = "left";
    x.fillStyle = "#96adc2"; x.font = "600 11px " + mono;
    x.fillText(mixed ? "OPS MONITOR · NODE STATUS REPORT CARD" : "OPS MONITOR · DOWN NODES REPORT CARD", 28, 24);
    x.textAlign = "right"; x.fillStyle = ctx.stale ? "#f3c46a" : "#96adc2";
    x.fillText(fit(x, (ctx.src || "SolarWinds") + (ctx.stale ? " · NOT CURRENT" : ""), 420), Wd - 24, 24);
    x.textAlign = "left";
    x.fillStyle = "#f4f7fa"; x.font = "700 22px " + sans;
    x.fillText(fit(x, nhead(rows, ctx), Wd - 56), 28, 55);
    x.fillStyle = "#9ab0c4"; x.font = "500 11.5px " + mono;
    x.fillText(fit(x, "Longest down first" + (more > 0 ? " · showing first " + shown.length + " of " + rows.length : " · " + rows.length + " total"), Wd - 56), 28, 74);
    if (ctx.stale) {
      x.fillStyle = "#f3c46a"; x.font = "600 12px " + sans;
      x.fillText(fit(x, "NOT CURRENT: " + ctx.stale, Wd - 56), 28, 94);
    }
    var y = headH;
    x.fillStyle = "#202836"; x.fillRect(24, y, Wd - 48, colH);
    x.fillStyle = "#9eb5ca"; x.font = "700 11px " + mono;
    x.fillText("NODE", 34, y + 17);
    x.fillText("SERVER (IP / HOST)", 264, y + 17);
    x.fillText("SERVICE", 584, y + 17);
    x.fillText("DOWN SINCE", 798, y + 17);
    x.textAlign = "right";
    x.fillText("DOWN FOR", Wd - 32, y + 17);
    x.textAlign = "left";
    y += colH;
    var fSize = compact ? 12 : 13, baseOff = compact ? 17 : 20;
    shown.forEach(function (n, i) {
      var s = NSEV[n.sev] || NSEV.stale;
      x.fillStyle = i % 2 ? "#161d28" : "#1b2330";
      x.fillRect(24, y, Wd - 48, rowH);
      x.fillStyle = s.c; x.fillRect(24, y, 3, rowH);
      x.fillStyle = "#263140"; x.fillRect(24, y + rowH - 1, Wd - 48, 1);
      var nodeTxt = (mixed && n.st && n.st !== "DOWN" ? "[" + n.st + "] " : "") + (n.name || "unknown");
      x.fillStyle = "#f4f7fa"; x.font = "700 " + fSize + "px " + mono;
      x.fillText(fit(x, nodeTxt, 222), 34, y + baseOff);
      x.fillStyle = "#d3e0ec"; x.font = "500 " + fSize + "px " + mono;
      x.fillText(fit(x, rowServer(n), 310), 264, y + baseOff);
      x.fillStyle = "#dce6f0"; x.font = "500 " + fSize + "px " + sans;
      x.fillText(fit(x, rowService(n), 204), 584, y + baseOff);
      x.fillStyle = "#c8d6e3"; x.font = "500 " + fSize + "px " + mono;
      x.fillText(fit(x, rowDownSince(n, ctx), 166), 798, y + baseOff);
      x.textAlign = "right";
      x.fillStyle = n.sev === "crit" ? "#ff8f94" : n.sev === "warn" ? "#f3c46a" : "#c8d6e3";
      x.font = "700 " + fSize + "px " + mono;
      x.fillText(fit(x, rowDownFor(n), 118), Wd - 32, y + baseOff);
      x.textAlign = "left";
      y += rowH;
    });
    if (more > 0) {
      x.fillStyle = "#202836"; x.fillRect(24, y, Wd - 48, moreH - 4);
      x.fillStyle = "#f3c46a"; x.font = "700 12.5px " + mono;
      x.fillText("+" + more + " more on the wall (showing " + shown.length + " longest down)", 34, y + 18);
      y += moreH;
    }
    x.fillStyle = "#2b3748"; x.fillRect(24, Hh - footH, Wd - 48, 1);
    x.fillStyle = "#9ab0c4"; x.font = "500 11.5px " + mono;
    x.fillText(fit(x, "Wall: " + (ctx.link || "Ops center wall"), Wd - 56), 28, Hh - 12);
    return cv;
  }
  // the share panel for nodes, built node by node: the message as it pastes, the buttons, what happened, the picture
  function nodesPanel(L, ctx, extra, current) {
    ctx = ctx || {};
    var one = isSingleCard(L, ctx);
    var rows = one ? L : sortShareRows(L);
    var mixed = !rows.every(function (n) { return n.st === "DOWN"; });
    var say = shareElement("p", "shd", [""], {role: "status", "aria-live": "polite"});
    var tb = shareElement("table", "fl-msgt", null);
    if (!one) {
      tb.appendChild(shareElement("thead", "", [shareElement("tr", "", [
        shareElement("th", "", ["Node"]), shareElement("th", "", ["Server"]), shareElement("th", "", ["Service"]),
        shareElement("th", "", ["Down since"]), shareElement("th", "", ["Down for"])
      ])]));
    }
    var tbody = shareElement("tbody", "", null);
    rows.slice(0, TEXT_MAX).forEach(function (n) {
      if (one) {
        tbody.appendChild(shareElement("tr", "", [shareElement("td", "s " + n.sev, [n.st]), shareElement("td", "", [shareElement("b", "", [n.name])]), shareElement("td", "", [rowService(n)]),
          shareElement("td", "", [rowServer(n)]), shareElement("td", "", [n.phrase])]));
      } else {
        var nodeCellKids = mixed && n.st && n.st !== "DOWN"
          ? [shareElement("span", "s " + n.sev, ["[" + n.st + "] "]), shareElement("b", "", [n.name])]
          : [shareElement("b", "", [n.name])];
        tbody.appendChild(shareElement("tr", "", [
          shareElement("td", "", nodeCellKids),
          shareElement("td", "mono", [rowServer(n)]),
          shareElement("td", "", [rowService(n)]),
          shareElement("td", "mono", [rowDownSince(n, ctx)]),
          shareElement("td", "s mono " + n.sev, [rowDownFor(n)])
        ]));
      }
    });
    tb.appendChild(tbody);
    var msg = shareElement("div", "msg", [shareElement("p", "", [shareElement("b", "", [nhead(rows, ctx)])]), tb,
      rows.length > TEXT_MAX ? shareElement("p", "", ["+" + (rows.length - TEXT_MAX) + " more on the wall"]) : null,
      ctx.stale ? shareElement("p", "", ["Not current: " + ctx.stale]) : null, shareElement("p", "", ["Wall: " + ctx.link])]);
    var cv = npicture(rows, ctx), picture;
    if (cv) {
      var img = shareElement("img", "shi", null, {alt: "The picture: " + nhead(rows, ctx)});
      img.src = cv.toDataURL("image/png");
      picture = shareElement("div", "", [shareElement("p", "lab", ["Picture - drawn from the wall's data, not a screen grab" + (rows.length > PIC_MAX ? " (the first " + PIC_MAX + ")" : "")]), img]);
      if (document.fonts && document.fonts.load) {
        Promise.all([document.fonts.load("700 30px Figtree"), document.fonts.load("600 16px 'Fira Code'")])
          .then(function () { var updated = npicture(rows, ctx); if (updated) img.src = updated.toDataURL("image/png"); }, function () { /* the system font stays */ });
      }
    }
    var content;
    var acts = actions({prepare: function () { content = current(); },
                        text: function () { return ntext.apply(null, content); }, html: function () { return nhtml.apply(null, content); },
                        canvas: cv && function () { return npicture.apply(null, content); },
                        file: (one ? rows[0].name : "nodes-down").replace(/[^A-Za-z0-9._-]+/g, "-").slice(0, 60) + "-" + String(ctx.stamp || "").replace(/[^0-9]/g, "") + ".png",
                        say: say, pic: "The picture on the right, as a PNG"});
    var panel = shareElement("div", "fl-share", [
      shareElement("div", "", [shareElement("p", "lab", ["Message - pastes formatted"]), msg, shareElement("div", "btns", acts.concat(extra || [])), say,
        shareElement("p", "hint", ["Click Share to Teams, then press Ctrl+V in Teams."])]),
      picture]);
    panel.__focus = acts[0];
    return panel;
  }
  function fleetTile(api, sevWord) {
    var w = api.W(), f = w.fleet || {}, c = f.counts || {}, st = api.areaState("monitor"), n = api.areaCounts("monitor"), tot = f.total || 0;
    var up = f.up || 0;
    if (st === "stale") n = {crit: 0, warn: 0};
    return {id: "monitor", word: st === "off" && f.state === "off" ? f.label : sevWord(st), st: st, n: n, m: null, big: st !== "stale" && tot ? up.toLocaleString("en") + "/" + tot.toLocaleString("en") : "–", unit: st === "stale" ? "no current data" : tot ? "nodes up" : "no value read",
            sub: st === "stale" ? "" : st === "off" ? f.label : n.crit + n.warn ? api.nowList("monitor").filter(function (i) { return i.type === "cond"; }).slice(0, 1).map(function (i) { return i.t; })[0] || "" :
              tot ? (+c.d || 0) + " down · " + (+c.p || 0) + " powered off · " + (+c.m || 0) + " unmanaged · " + (f.groups || 0) + " groups" : ""};
  }

  function groupChart(api, a, box) {
    var h = api.h;
    var fw = (api.W().fleet || {}).worst || [], last = a.st === "stale";
    box.appendChild(h("div", "sx-chart", [h("div", "ch", [h("b", "", ["Service groups with a node not up"]), h("span", "", ["click for the Ops monitor area"])])].concat(
      !last && fw.length ? fw.map(function (g) {
        var st = g[1] ? "crit" : "warn";
        return h("div", "crow " + st, [h("span", "nm", [String(g[0])]), api.word(st, [g[1] ? g[1] + " down" : "", g[2] ? g[2] + " warning" : ""].filter(Boolean).join(" · "))],
                 {"data-goto": "monitor", tabindex: "0", role: "button", title: "Open Ops monitor"});
      }) : [h("p", "wx-empty", [a.st === "ok" ? "No service group with a node down or warning." : "No current data."])]).concat([
      h("button", "sx-insp", ["Open Ops monitor →"], {type: "button", "data-goto": "monitor", title: "Every node by service group"})])));
  }

  var monitorIcon = [["rect", {x: 3, y: 3, width: 5, height: 5, rx: 1}], ["rect", {x: 9.5, y: 3, width: 5, height: 5, rx: 1}], ["rect", {x: 16, y: 3, width: 5, height: 5, rx: 1}],
            ["rect", {x: 3, y: 9.5, width: 5, height: 5, rx: 1}], ["rect", {x: 9.5, y: 9.5, width: 5, height: 5, rx: 1}], ["circle", {cx: 18.5, cy: 12, r: 3}],
            ["rect", {x: 3, y: 16, width: 5, height: 5, rx: 1}], ["rect", {x: 9.5, y: 16, width: 5, height: 5, rx: 1}], ["rect", {x: 16, y: 16, width: 5, height: 5, rx: 1}]];
  var fleetApi = {icon: monitorIcon, tile: fleetTile, groupChart: groupChart, render: render, fitted: fitted, failed: function () { return !!FAIL; },
    nodes: {line: nline, text: ntext, html: nhtml, picture: npicture, panel: nodesPanel}, _adapt: adapt};
  Object.defineProperty(fleetApi, "copy", {
    enumerable: true, configurable: true,
    get: function () { return getCopy(); }
  });
  window.SAWallFleet = fleetApi;
})();
