/* ANCC Services wall view (1.147.0): service rows, Square/Hex tiles, multi-select, Share service (n). */
(function () {
  "use strict";

  var SVG_NS = "http://www.w3.org/2000/svg";
  var HEX_POINTS = "14,1 26,8 26,22 14,29 2,22 2,8";

  var ST = {
    api: null,
    stage: null,
    root: null,
    data: null,
    timer: null,
    tickTimer: null,
    lastFreshSig: "",
    shape: "square",
    filter: "all",
    selectMode: false,
    netExpanded: false,
    maybeExpanded: false,
    focusService: "",
    focusSite: "",
    detailFilter: "all",
    detailQuery: "",
    selected: Object.create(null),
    lastAnchorKey: "",
    orderKeys: [],
    nodeByKey: Object.create(null),
    tipEl: null,
    modalBack: null,
    openModal: null,
    fbBar: null,
    destroyed: false
  };

  function el(tag, cls, children) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (Array.isArray(children)) {
      for (var i = 0; i < children.length; i++) {
        var c = children[i];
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

  function readShapePref(api, serverDefault) {
    var qs = api && api.qs && typeof api.qs.get === "function" ? api.qs.get("tiles") : "";
    if (qs === "hex" || qs === "hexagon" || qs === "square") {
      return qs === "hexagon" ? "hex" : qs;
    }
    var saved = sget("portal_wall_tile_shape");
    if (saved === "hex" || saved === "square") return saved;
    var attr = api && api.tileShape ? String(api.tileShape).toLowerCase() : "";
    if (attr === "hex" || attr === "square") return attr;
    return serverDefault === "hex" ? "hex" : "square";
  }

  function statusOrder(st) {
    if (st === "down") return 0;
    if (st === "warn") return 1;
    if (st === "stale") return 2;
    if (st === "up") return 3;
    return 4;
  }

  function statusLabel(st, stale) {
    if (stale && st !== "down" && st !== "unmgd") return "not current";
    if (st === "stale") return "not current";
    if (st === "unmgd") return "unmanaged";
    return st || "unknown";
  }

  function wallFresh() { return (typeof window !== "undefined" && window.SAWallFresh) || null; }

  function nowMs() {
    return (ST.api && typeof ST.api.NOW === "function") ? ST.api.NOW() : Date.now();
  }

  function isUnreach() {
    return !!(ST.api && typeof ST.api.unreach === "function" && ST.api.unreach());
  }

  function feedValidUntilOf(d) {
    return (d && d.feed && d.feed.valid_until != null) ? d.feed.valid_until : null;
  }

  function isBoardStale(d) {
    if (!d) return true;
    var wf = wallFresh();
    if (!wf) return true;
    return wf.isBoardStale(d.feed, nowMs(), {unreach: isUnreach()});
  }

  function isMemIncomplete(d) {
    if (!d) return false;
    var wf = wallFresh();
    if (wf && typeof wf.isMembershipIncomplete === "function") return wf.isMembershipIncomplete(d.feed, nowMs());
    return !!(d.feed && d.feed.mem_stale);
  }

  function nodeEffStatus(n, boardStale) {
    if (!n) return "stale";
    var wf = wallFresh();
    if (!wf) return n.status === "unmgd" ? "unmgd" : "stale";
    return wf.memberStatus(n, nowMs(), {
      boardStale: !!boardStale,
      incomplete: isMemIncomplete(ST.data),
      feedValidUntil: feedValidUntilOf(ST.data)
    });
  }

  function svcLiveCounts(svc, boardStale) {
    var nodes = svc && Array.isArray(svc.nodes) ? svc.nodes : [];
    var wf = wallFresh();
    if (!wf) {
      var tot0 = nodes.length || ((svc && svc.counts && svc.counts.total) || 0);
      return {down: 0, warn: 0, up: 0, unmgd: 0, stale: tot0, total: tot0};
    }
    var ev = wf.evaluateMembers(nodes, nowMs(), {
      boardStale: !!boardStale,
      incomplete: isMemIncomplete(ST.data),
      feedValidUntil: feedValidUntilOf(ST.data),
      fallbackCounts: (svc && svc.counts) || null
    });
    return ev.counts;
  }

  function boardLiveSummary(d, services, boardStale) {
    var seen = Object.create(null);
    var uniq = [];
    for (var i = 0; i < services.length; i++) {
      var ns = services[i].nodes || [];
      for (var j = 0; j < ns.length; j++) {
        var n = ns[j];
        var k = n.nid != null ? String(n.nid) : String(n.key || (i + ":" + j));
        if (!seen[k]) {
          seen[k] = true;
          uniq.push(n);
        }
      }
    }
    if (uniq.length) return summarizeNodes(uniq, boardStale);
    return svcLiveCounts({counts: d && d.summary}, boardStale);
  }

  function freshnessSig(d) {
    if (!d || d.err) return "";
    var wf = wallFresh();
    if (!wf) return "S";
    return wf.servicesSignature(d, nowMs(), {unreach: isUnreach()});
  }

  function fmtDur(mins) {
    if (mins == null || isNaN(mins) || mins < 0) return "";
    if (mins < 60) return Math.round(mins) + "m";
    var h = Math.floor(mins / 60);
    if (h < 48) return h + "h";
    return Math.floor(h / 24) + "d";
  }

  function htmlEsc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function evalNodes(nodes, boardStale, fallbackCounts) {
    var list = Array.isArray(nodes) ? nodes : [];
    var wf = wallFresh();
    if (!wf) {
      var tot0 = list.length || (fallbackCounts && fallbackCounts.total) || 0;
      return {status: "stale", counts: {down: 0, warn: 0, up: 0, unmgd: 0, stale: tot0, total: tot0}, worst: null, incomplete: true};
    }
    return wf.evaluateMembers(list, nowMs(), {
      boardStale: !!boardStale,
      incomplete: isMemIncomplete(ST.data),
      feedValidUntil: feedValidUntilOf(ST.data),
      fallbackCounts: fallbackCounts || null
    });
  }

  function summarizeNodes(nodes, boardStale) {
    return evalNodes(nodes, boardStale).counts;
  }

  function nodeDowntimeTxt(n, boardStale, nowOverride) {
    if (!n) return "";
    var est = nodeEffStatus(n, boardStale);
    var isUnmgd = est === "unmgd" || n.unmanaged === true;
    var isDown = !isUnmgd && (est === "down" || (est === "stale" && n.raw_status === "down"));
    if (!isDown && !isUnmgd) return "";
    var sh = typeof window !== "undefined" ? window.SAWallShare : null;
    if (sh && typeof sh.nodeDowntime === "function") {
      var nowVal = nowOverride != null ? nowOverride : (ST.data && ST.data.now != null ? ST.data.now : Date.now());
      return sh.nodeDowntime({
        status: isUnmgd ? "unmgd" : "down",
        unmanaged: isUnmgd,
        since: n.since,
        since_exact: n.since_exact,
        down_since_src: n.down_since_src || "",
        unmanage_from: n.unmanage_from,
        unmanage_until: n.unmanage_until
      }, nowVal);
    }
    return isDown ? "down (start time not known)" : "unmanaged (no end set)";
  }

  function buildSharePlain(title, subtitle, nodes, boardStale, nowOverride) {
    var c = summarizeNodes(nodes, boardStale);
    var head = title + " (" + c.total + " node" + (c.total === 1 ? "" : "s") +
      " — " + c.down + " down, " + c.warn + " warn, " + c.up + " up" +
      (c.unmgd ? ", " + c.unmgd + " off" : "") +
      (c.stale ? ", " + c.stale + " not current" : "") + ")";
    var lines = [head];
    if (subtitle) lines.push(subtitle);
    if (boardStale) lines.push("Notice: feed is NOT CURRENT (green suppressed; showing last known state).");
    var limit = Math.min(nodes.length, 60);
    for (var i = 0; i < limit; i++) {
      var n = nodes[i];
      var est = nodeEffStatus(n, boardStale);
      var dt = nodeDowntimeTxt(n, boardStale, nowOverride);
      var dur = dt ? "" : fmtDur(n.mins_ago);
      var parts = [
        est.toUpperCase(),
        n.name,
        n.site || "??",
        n.svcName || "",
        n.ip || "",
        dt || (dur ? ("since " + dur) : ""),
        n.why || ""
      ].filter(Boolean);
      lines.push("- " + parts.join(" · "));
    }
    if (nodes.length > limit) lines.push("... and " + (nodes.length - limit) + " more");
    return lines.join("\n");
  }

  function buildShareHtml(title, subtitle, nodes, boardStale, nowOverride) {
    var c = summarizeNodes(nodes, boardStale);
    var rows = [];
    var limit = Math.min(nodes.length, 45);
    for (var i = 0; i < limit; i++) {
      var n = nodes[i];
      var est = nodeEffStatus(n, boardStale);
      var fg = est === "down" ? "#dc2626" : (est === "warn" ? "#b45309" : (est === "up" ? "#15803d" : "#475569"));
      var dt = nodeDowntimeTxt(n, boardStale, nowOverride);
      var detail = dt ? (n.why && n.why !== dt ? (dt + " · " + n.why) : dt) : (n.why || fmtDur(n.mins_ago) || "-");
      rows.push(
        "<tr>" +
        "<td style='padding:4px 8px;border-bottom:1px solid #e2e8f0;font-weight:700;color:" + fg + "'>" + htmlEsc(est.toUpperCase()) + "</td>" +
        "<td style='padding:4px 8px;border-bottom:1px solid #e2e8f0;font-weight:600'>" + htmlEsc(n.name) + "</td>" +
        "<td style='padding:4px 8px;border-bottom:1px solid #e2e8f0'>" + htmlEsc(n.site || "??") + "</td>" +
        "<td style='padding:4px 8px;border-bottom:1px solid #e2e8f0'>" + htmlEsc(n.svcName || "") + "</td>" +
        "<td style='padding:4px 8px;border-bottom:1px solid #e2e8f0'>" + htmlEsc(n.ip || "") + "</td>" +
        "<td style='padding:4px 8px;border-bottom:1px solid #e2e8f0'>" + htmlEsc(detail) + "</td>" +
        "</tr>"
      );
    }
    var extra = nodes.length > limit ? "<p><em>+ " + (nodes.length - limit) + " more nodes not shown in table.</em></p>" : "";
    return "<div><p><strong>" + htmlEsc(title) + "</strong> — " +
      c.down + " down, " + c.warn + " warn, " + c.up + " up (" + c.total + " total)</p>" +
      (subtitle ? "<p>" + htmlEsc(subtitle) + "</p>" : "") +
      "<table style='border-collapse:collapse;font-family:sans-serif;font-size:12px'>" +
      "<thead><tr>" +
      "<th style='text-align:left;padding:4px 8px;border-bottom:2px solid #94a3b8'>State</th>" +
      "<th style='text-align:left;padding:4px 8px;border-bottom:2px solid #94a3b8'>Node</th>" +
      "<th style='text-align:left;padding:4px 8px;border-bottom:2px solid #94a3b8'>Site</th>" +
      "<th style='text-align:left;padding:4px 8px;border-bottom:2px solid #94a3b8'>Service</th>" +
      "<th style='text-align:left;padding:4px 8px;border-bottom:2px solid #94a3b8'>IP</th>" +
      "<th style='text-align:left;padding:4px 8px;border-bottom:2px solid #94a3b8'>Detail</th>" +
      "</tr></thead><tbody>" + rows.join("") + "</tbody></table>" + extra + "</div>";
  }

  function buildPictureCanvas(title, subtitle, nodes, boardStale) {
    var c = summarizeNodes(nodes, boardStale);
    var shown = Math.min(nodes.length, 28);
    var width = 760;
    var rowH = 26;
    var topH = subtitle ? 86 : 68;
    var footH = (nodes.length > shown ? 28 : 14);
    var height = topH + shown * rowH + footH + 12;
    var cv = document.createElement("canvas");
    cv.width = width;
    cv.height = height;
    var ctx = cv.getContext && cv.getContext("2d");
    if (!ctx) return cv;

    ctx.fillStyle = "#0f172a";
    ctx.fillRect(0, 0, width, height);

    ctx.fillStyle = c.down > 0 ? "#dc2626" : (c.warn > 0 ? "#d97706" : ((boardStale || c.stale > 0 || isMemIncomplete(ST.data)) ? "#64748b" : "#16a34a"));
    ctx.fillRect(0, 0, width, 6);

    ctx.fillStyle = "#f8fafc";
    ctx.font = "700 18px system-ui, sans-serif";
    ctx.fillText(title, 20, 34);

    ctx.fillStyle = "#cbd5e1";
    ctx.font = "500 13px system-ui, sans-serif";
    var badge = c.total + " total · " + c.down + " down · " + c.warn + " warn · " + c.up + " up" +
      (c.unmgd ? " · " + c.unmgd + " off" : "") +
      (c.stale ? " · " + c.stale + " not current" : "");
    ctx.fillText(badge, 20, 56);
    if (subtitle) {
      ctx.fillStyle = "#94a3b8";
      ctx.font = "400 12px system-ui, sans-serif";
      ctx.fillText(subtitle.slice(0, 96), 20, 74);
    }

    var y0 = topH;
    for (var i = 0; i < shown; i++) {
      var n = nodes[i];
      var y = y0 + i * rowH;
      ctx.fillStyle = (i % 2 === 0) ? "#1e293b" : "#162032";
      ctx.fillRect(16, y, width - 32, rowH - 2);

      var est = nodeEffStatus(n, boardStale);
      ctx.fillStyle = est === "down" ? "#ef4444" : (est === "warn" ? "#eab308" : (est === "up" ? "#22c55e" : "#64748b"));
      ctx.fillRect(24, y + 6, 8, 12);

      ctx.fillStyle = "#f1f5f9";
      ctx.font = "600 12px system-ui, sans-serif";
      ctx.fillText(String(n.name || "").slice(0, 28), 40, y + 16);

      ctx.fillStyle = "#94a3b8";
      ctx.font = "500 12px system-ui, sans-serif";
      ctx.fillText(String(n.site || "??").slice(0, 10), 255, y + 16);
      ctx.fillText(String(n.svcName || "").slice(0, 18), 335, y + 16);
      ctx.fillText(String(n.ip || "").slice(0, 16), 475, y + 16);

      var dt = nodeDowntimeTxt(n, boardStale);
      var note = dt || n.why || (fmtDur(n.mins_ago) ? ("since " + fmtDur(n.mins_ago)) : statusLabel(est, boardStale));
      ctx.fillStyle = est === "down" ? "#fca5a5" : (est === "warn" ? "#fde047" : "#cbd5e1");
      ctx.fillText(String(note).slice(0, 26), 590, y + 16);
    }

    if (nodes.length > shown) {
      ctx.fillStyle = "#94a3b8";
      ctx.font = "italic 12px system-ui, sans-serif";
      ctx.fillText("+ " + (nodes.length - shown) + " more nodes (see attached text/table)", 20, height - 14);
    }
    return cv;
  }

  function nodePriRank(n) {
    if (!n) return 9;
    var sid = String(n.svcId || "");
    var snm = String(n.svcName || "");
    if (sid === "unknown" || snm === "Service Unknown") return 4;
    if (n.is_unassigned || n.source_kind === "unassigned" || snm.indexOf("Unassigned (") === 0) return 3;
    var p = n.pri;
    if (p == null && ST.data && Array.isArray(ST.data.services)) {
      for (var i = 0; i < ST.data.services.length; i++) {
        var s = ST.data.services[i];
        if (s && (s.id === sid || s.name === snm)) { p = s.pri; break; }
      }
    }
    if (p === 1) return 0;
    if (p === 2) return 1;
    return 2;
  }

  function shareNodesToTeams(opts) {
    var cp = window.SAPortalCopy;
    var sorted = (opts.nodes || []).slice().sort(function (a, b) {
      var pa = nodePriRank(a), pb = nodePriRank(b);
      if (pa !== pb) return pa - pb;
      var d = statusOrder(nodeEffStatus(a, opts.stale)) - statusOrder(nodeEffStatus(b, opts.stale));
      if (d !== 0) return d;
      var sv = String(a.svcName || "").toLowerCase().localeCompare(String(b.svcName || "").toLowerCase());
      if (sv !== 0) return sv;
      return String(a.name || "").toLowerCase().localeCompare(String(b.name || "").toLowerCase());
    });
    if (!sorted.length) return;
    var plain = buildSharePlain(opts.title, opts.subtitle, sorted, opts.stale);
    var html = buildShareHtml(opts.title, opts.subtitle, sorted, opts.stale);
    var cv = buildPictureCanvas(opts.title, opts.subtitle, sorted, opts.stale);
    var slug = String(opts.filename || opts.title || "ancc-services")
      .toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "ancc-services";
    if (cp && typeof cp.shareToTeams === "function") {
      cp.shareToTeams({
        plain: plain,
        html: html,
        canvas: cv,
        width: cv.width,
        alt: opts.title,
        filename: slug + ".png",
        itemName: opts.itemName || opts.title,
        button: opts.button,
        focusEl: opts.focusEl || opts.button,
        bar: opts.bar || ST.fbBar
      });
    } else if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(plain);
    }
  }

  function countPillsEl(counts, boardStale) {
    var wrap = el("div", "svc-counts");
    var c = counts || {};
    var downN = c.down || 0;
    var warnN = c.warn || 0;
    var upN = boardStale ? 0 : (c.up || 0);
    var staleN = (c.stale || 0) + (boardStale ? (c.up || 0) : 0);
    var offN = c.unmgd || 0;
    if (downN) wrap.appendChild(el("span", "svc-cnt is-down", downN + " down"));
    if (warnN) wrap.appendChild(el("span", "svc-cnt is-warn", warnN + " warn"));
    if (upN) wrap.appendChild(el("span", "svc-cnt is-up", upN + " up"));
    if (staleN) wrap.appendChild(el("span", "svc-cnt is-stale", staleN + " not current"));
    if (offN) wrap.appendChild(el("span", "svc-cnt is-off", offN + " off"));
    wrap.appendChild(el("span", "svc-cnt is-tot", (c.total || 0) + " total"));
    return wrap;
  }

  function showTip(node, anchorEl, boardStale) {
    if (!ST.tipEl || !node || !anchorEl) return;
    clear(ST.tipEl);
    var est = nodeEffStatus(node, boardStale);
    var dt = nodeDowntimeTxt(node, boardStale);
    var dur = dt ? "" : fmtDur(node.mins_ago);
    ST.tipEl.appendChild(el("div", "svc-tip-hd", [
      el("span", "svc-tip-dot st-" + est),
      el("strong", "", node.name || ""),
      el("span", "svc-tip-st", statusLabel(est, boardStale) + (dur ? " · " + dur : ""))
    ]));
    ST.tipEl.appendChild(el("div", "svc-tip-meta",
      (node.svcName || "Service Unknown") + " · Site " + (node.site || "??") +
      (node.ip ? " · " + node.ip : "")
    ));
    if (dt) ST.tipEl.appendChild(el("div", "svc-tip-why", dt));
    if (node.why && node.why !== dt) ST.tipEl.appendChild(el("div", "svc-tip-why", node.why));
    ST.tipEl.classList.add("on");
    var r = anchorEl.getBoundingClientRect();
    var tw = 270;
    var left = Math.min(window.innerWidth - tw - 12, Math.max(8, r.left + r.width / 2 - tw / 2));
    var top = r.top > 120 ? Math.max(8, r.top - ST.tipEl.offsetHeight - 8) : Math.min(window.innerHeight - 90, r.bottom + 8);
    ST.tipEl.style.left = Math.round(left) + "px";
    ST.tipEl.style.top = Math.round(top) + "px";
  }

  function hideTip() {
    if (ST.tipEl) ST.tipEl.classList.remove("on");
  }

  function selectedList() {
    var out = [];
    var ks = Object.keys(ST.selected);
    for (var i = 0; i < ks.length; i++) {
      if (ST.selected[ks[i]] && ST.nodeByKey[ks[i]]) out.push(ST.nodeByKey[ks[i]]);
    }
    return out;
  }

  function closeModal() {
    if (ST.modalBack && ST.modalBack.parentNode) ST.modalBack.parentNode.removeChild(ST.modalBack);
    ST.modalBack = null;
    ST.openModal = null;
  }

  function openNodeModal(node, returnFocusEl, again) {
    closeModal();
    ST.openModal = { kind: "node", key: node && node.key ? node.key : "" };
    var boardStale = isBoardStale(ST.data);
    var est = nodeEffStatus(node, boardStale);
    var back = el("div", "svc-modal-back");
    var card = el("div", "svc-modal", []);
    card.setAttribute("role", "dialog");
    card.setAttribute("aria-modal", "true");
    card.setAttribute("aria-label", node.name || "Node detail");

    var mBar = window.SAPortalCopy && window.SAPortalCopy.createFeedbackBar ? window.SAPortalCopy.createFeedbackBar() : el("div", "svc-m-fb");
    var closeBtn = el("button", "svc-btn", "Close");
    closeBtn.type = "button";
    closeBtn.addEventListener("click", function () {
      closeModal();
      if (returnFocusEl && typeof returnFocusEl.focus === "function") returnFocusEl.focus();
    });

    var shareBtn = el("button", "svc-btn svc-btn-pri", "Share to Teams");
    shareBtn.type = "button";
    shareBtn.addEventListener("click", function () {
      shareNodesToTeams({
        title: node.name + " · " + (node.svcName || "Service"),
        subtitle: "Site " + (node.site || "??") + (node.ip ? " · " + node.ip : ""),
        nodes: [node],
        stale: boardStale,
        button: shareBtn,
        bar: mBar,
        itemName: node.name,
        filename: "node-" + node.name
      });
    });

    var isSel = !!ST.selected[node.key];
    var selBtn = el("button", "svc-btn", isSel ? "Remove from selection" : "Add to selection");
    selBtn.type = "button";
    selBtn.addEventListener("click", function () {
      if (ST.selected[node.key]) delete ST.selected[node.key];
      else ST.selected[node.key] = true;
      closeModal();
      renderBoard();
    });

    var dt = nodeDowntimeTxt(node, boardStale);
    var svcDdKids = [node.svcName || "Service Unknown"];
    if (node.source_kind === "service_hosts" || node.source_tag === "from portal_wall_service_hosts") {
      var hTag = el("span", "svcd-src-tag is-host", "from portal_wall_service_hosts");
      if (node.service_host_glob) hTag.title = "from portal_wall_service_hosts: " + node.service_host_glob;
      svcDdKids.push(" ", hTag);
    } else if (node.source_kind === "sw_group") {
      var swTag = el("span", "svcd-src-tag is-sw", "from SolarWinds group");
      swTag.setAttribute("data-sw-group-tag", "1");
      if (node.raw_group) swTag.title = "from SolarWinds group: " + node.raw_group;
      svcDdKids.push(" ", swTag);
    } else if (node.source_tag) {
      svcDdKids.push(" ", el("span", "svcd-src-tag is-name", node.source_tag));
    }
    var kvItems = [
      el("dt", "", "Status"), el("dd", "st-txt-" + est, dt || (statusLabel(est, boardStale).toUpperCase() + (fmtDur(node.mins_ago) ? " · since " + fmtDur(node.mins_ago) : ""))),
      el("dt", "", node.is_network ? "Group" : "Service"), el("dd", "", node.is_network ? ("Network equipment" + (node.network_class ? " · " + node.network_class : "")) : svcDdKids)
    ];
    if (node.is_network || node.network_summary) {
      var clsTxt = node.network_summary || ("classified as network equipment" + (Array.isArray(node.network_reasons) && node.network_reasons.length ? ": " + node.network_reasons.join("; ") : ""));
      kvItems.push(el("dt", "", "Classification"), el("dd", "svc-net-reason", clsTxt));
    }
    kvItems.push(
      el("dt", "", "Site"), el("dd", "", node.site || "??"),
      el("dt", "", "IP"), el("dd", "", node.ip || "—"),
      el("dt", "", "Response / loss"), el("dd", "", (node.rt != null ? node.rt + " ms" : "—") + (node.loss != null ? " · " + node.loss + "% loss" : "")),
      el("dt", "", "Detail"), el("dd", "", node.why || "—")
    );
    var kv = el("dl", "svc-kv", kvItems);

    card.appendChild(el("div", "svc-modal-hd", [
      el("h3", "", node.name || ""),
      el("span", "svc-pill st-" + est, statusLabel(est, boardStale).toUpperCase())
    ]));
    card.appendChild(kv);
    card.appendChild(mBar);
    card.appendChild(el("div", "svc-modal-ft", [selBtn, shareBtn, closeBtn]));
    back.appendChild(card);
    back.addEventListener("click", function (ev) { if (ev.target === back) closeModal(); });
    document.body.appendChild(back);
    ST.modalBack = back;
    if (!again) closeBtn.focus();
  }

  function openServiceModal(svc, returnFocusEl, again) {
    closeModal();
    ST.openModal = { kind: "service", id: svc && svc.id ? svc.id : "" };
    var boardStale = isBoardStale(ST.data);
    var liveSvcCounts = svcLiveCounts(svc, boardStale);
    var back = el("div", "svc-modal-back");
    var card = el("div", "svc-modal svc-modal-wide");
    card.setAttribute("role", "dialog");
    card.setAttribute("aria-modal", "true");
    card.setAttribute("aria-label", svc.name);

    var mBar = window.SAPortalCopy && window.SAPortalCopy.createFeedbackBar ? window.SAPortalCopy.createFeedbackBar() : el("div", "svc-m-fb");
    var closeBtn = el("button", "svc-btn", "Close");
    closeBtn.type = "button";
    closeBtn.addEventListener("click", function () {
      closeModal();
      if (returnFocusEl && typeof returnFocusEl.focus === "function") returnFocusEl.focus();
    });

    var shareBtn = el("button", "svc-btn svc-btn-pri", "Share service (" + svc.counts.total + ")");
    shareBtn.type = "button";
    shareBtn.addEventListener("click", function () {
      shareNodesToTeams({
        title: svc.name + " (" + svc.counts.total + ")",
        subtitle: svc.source || "ANCC Services",
        nodes: svc.nodes || [],
        stale: boardStale,
        button: shareBtn,
        bar: mBar,
        itemName: svc.name,
        filename: "service-" + svc.name
      });
    });

    var list = el("div", "svc-modal-list");
    var nodes = svc.nodes || [];
    for (var i = 0; i < nodes.length; i++) {
      var n = nodes[i];
      var est = nodeEffStatus(n, boardStale);
      var dt = nodeDowntimeTxt(n, boardStale);
      list.appendChild(el("div", "svc-ml-row", [
        el("span", "svc-tip-dot st-" + est),
        el("span", "svc-ml-name", n.name),
        el("span", "svc-ml-site", n.site || "??"),
        el("span", "svc-ml-ip", n.ip || ""),
        el("span", "svc-ml-why", dt || n.why || statusLabel(est, boardStale))
      ]));
    }

    card.appendChild(el("div", "svc-modal-hd", [
      el("h3", "", svc.name + " · " + liveSvcCounts.total + " node" + (liveSvcCounts.total === 1 ? "" : "s")),
      countPillsEl(liveSvcCounts, boardStale)
    ]));
    if (svc.source) card.appendChild(el("p", "svc-modal-sub", "Mapped via " + svc.source));
    card.appendChild(list);
    card.appendChild(mBar);
    card.appendChild(el("div", "svc-modal-ft", [shareBtn, closeBtn]));
    back.appendChild(card);
    back.addEventListener("click", function (ev) { if (ev.target === back) closeModal(); });
    document.body.appendChild(back);
    ST.modalBack = back;
    if (!again) closeBtn.focus();
  }

  function handleTileActivate(ev, node, btn) {
    hideTip();
    var multi = ST.selectMode || ev.ctrlKey || ev.metaKey || ev.shiftKey;
    if (multi) {
      if (ev.shiftKey && ST.lastAnchorKey && ST.orderKeys.length) {
        var i1 = ST.orderKeys.indexOf(ST.lastAnchorKey);
        var i2 = ST.orderKeys.indexOf(node.key);
        if (i1 !== -1 && i2 !== -1) {
          var a = Math.min(i1, i2), b = Math.max(i1, i2);
          for (var i = a; i <= b; i++) ST.selected[ST.orderKeys[i]] = true;
        } else {
          ST.selected[node.key] = true;
        }
      } else {
        if (ST.selected[node.key]) delete ST.selected[node.key];
        else ST.selected[node.key] = true;
        ST.lastAnchorKey = node.key;
      }
      renderBoard();
      return;
    }
    openNodeModal(node, btn);
  }

  function makeTileEl(node, shape, boardStale) {
    var est = nodeEffStatus(node, boardStale);
    var isSel = !!ST.selected[node.key];
    var btn = el("button", "svc-tile shape-" + shape + " st-" + est + (isSel ? " is-sel" : ""));
    btn.type = "button";
    btn.setAttribute("data-key", node.key);
    btn.setAttribute("data-status", est);
    btn.setAttribute("aria-pressed", isSel ? "true" : "false");
    btn.setAttribute("aria-label", node.name + " · " + statusLabel(est, boardStale) +
      " · " + (node.svcName || "") + " · Site " + (node.site || "??"));

    var svg = svgEl("svg", {
      viewBox: shape === "hex" ? "0 0 28 30" : "0 0 24 24",
      "aria-hidden": "true",
      focusable: "false"
    });
    var isVm = (node.is_vm === true) || (node.is_vm === undefined && !!node.vm && !node.is_infra);
    if (shape === "hex") {
      svg.appendChild(svgEl("polygon", { class: "tile-shape", points: HEX_POINTS }));
      if (isVm) svg.appendChild(svgEl("circle", { class: "tile-glyph", cx: 14, cy: 15, r: 3.2 }));
    } else {
      svg.appendChild(svgEl("rect", { class: "tile-shape", x: 1.5, y: 1.5, width: 21, height: 21, rx: 4.5 }));
      if (isVm) svg.appendChild(svgEl("circle", { class: "tile-glyph", cx: 12, cy: 12, r: 2.8 }));
    }
    btn.appendChild(svg);
    if (isSel) btn.appendChild(el("span", "svc-tile-chk", "✓"));

    btn.addEventListener("pointerenter", function () { showTip(node, btn, boardStale); });
    btn.addEventListener("pointerleave", hideTip);
    btn.addEventListener("focus", function () { showTip(node, btn, boardStale); });
    btn.addEventListener("blur", hideTip);
    btn.addEventListener("click", function (ev) { handleTileActivate(ev, node, btn); });
    return btn;
  }

  function renderTilesContainer(nodes, shape, boardStale) {
    if (!nodes.length) return el("div", "svc-empty-row", "No devices match this filter.");
    if (shape === "hex") {
      var wrap = el("div", "svc-hex-wrap");
      var perRow = 18;
      var rowIdx = 0;
      for (var i = 0; i < nodes.length; i += perRow) {
        var r = el("div", "svc-hex-row" + (rowIdx % 2 === 1 ? " is-odd" : ""));
        var end = Math.min(i + perRow, nodes.length);
        for (var j = i; j < end; j++) {
          ST.orderKeys.push(nodes[j].key);
          r.appendChild(makeTileEl(nodes[j], "hex", boardStale));
        }
        wrap.appendChild(r);
        rowIdx++;
      }
      return wrap;
    }
    var grid = el("div", "svc-sq-grid");
    for (var k = 0; k < nodes.length; k++) {
      ST.orderKeys.push(nodes[k].key);
      grid.appendChild(makeTileEl(nodes[k], "square", boardStale));
    }
    return grid;
  }

  function rowSelState(nodes) {
    var hit = 0;
    for (var i = 0; i < nodes.length; i++) {
      if (ST.selected[nodes[i].key]) hit++;
    }
    return { all: nodes.length > 0 && hit === nodes.length, some: hit > 0 && hit < nodes.length, hit: hit };
  }

  function toggleRowSelection(nodes, checked) {
    for (var i = 0; i < nodes.length; i++) {
      if (checked) ST.selected[nodes[i].key] = true;
      else delete ST.selected[nodes[i].key];
    }
    renderBoard();
  }

  function buildServiceRow(svc, boardStale, isNetwork) {
    var nodes = svc.nodes || [];
    var rs = rowSelState(nodes);
    var counts = svcLiveCounts(svc, boardStale);
    var hasProblems = (counts.down || 0) > 0 || (counts.warn || 0) > 0;
    var hasDown = (counts.down || 0) > 0;
    var row = el("section", "svc-row" + (isNetwork ? " is-net" : "") + (hasProblems ? " has-prob" : "") + (hasDown ? " has-down" : ""));
    row.setAttribute("data-svc-id", svc.id);

    var chk = el("input", "svc-row-chk");
    chk.type = "checkbox";
    chk.checked = rs.all;
    chk.indeterminate = rs.some;
    chk.setAttribute("aria-label", "Select all nodes in " + svc.name);
    chk.addEventListener("change", function () {
      toggleRowSelection(nodes, chk.checked);
    });

    var left = [];
    if (isNetwork) {
      left.push(chk);
      var tog = el("button", "svc-net-toggle", (ST.netExpanded ? "▾ " : "▸ ") + svc.name + " (" + svc.counts.total + ")");
      tog.type = "button";
      tog.setAttribute("aria-expanded", ST.netExpanded ? "true" : "false");
      tog.addEventListener("click", function () {
        ST.netExpanded = !ST.netExpanded;
        renderBoard();
      });
      left.push(tog);
    } else {
      var isUn = !!(svc.is_unassigned || svc.id === "unknown" || svc.name === "Service Unknown");
      var priNum = isUn ? 0 : (svc.pri === 1 ? 1 : svc.pri === 2 ? 2 : 3);
      left.push(el("span", "svc-mini-pri svc-pri pri-" + priNum + (isUn ? " pu" : (" p" + priNum)), isUn ? "UN" : ("P" + priNum)));
      left.push(chk);
      var titleBtn = el("button", "svc-row-title", svc.name);
      titleBtn.type = "button";
      titleBtn.title = "Open " + svc.name + " service page (" + svc.counts.total + " servers)";
      titleBtn.addEventListener("click", function () { ST.focusService = svc.id; ST.focusSite = ""; ST.detailFilter = "all"; renderBoard(); });
      left.push(titleBtn);
    }
    if (svc.source) left.push(el("span", "svc-row-src", svc.source));

    var shareRowBtn = el("button", "svc-btn svc-share-row", "Share service (" + svc.counts.total + ")");
    shareRowBtn.type = "button";
    shareRowBtn.disabled = nodes.length === 0;
    shareRowBtn.addEventListener("click", function () {
      shareNodesToTeams({
        title: svc.name + " (" + svc.counts.total + ")",
        subtitle: svc.source || "ANCC Services",
        nodes: nodes,
        stale: boardStale,
        button: shareRowBtn,
        bar: ST.fbBar,
        itemName: svc.name + " (" + svc.counts.total + ")",
        filename: (isNetwork ? "network-" : "service-") + svc.id
      });
    });

    var hd = el("div", "svc-row-hd", [
      el("div", "svc-row-left", left),
      el("div", "svc-row-right", [countPillsEl(counts, boardStale), shareRowBtn])
    ]);
    row.appendChild(hd);

    var netClasses = isNetwork && Array.isArray(svc.classes) ? svc.classes : [];
    if (isNetwork && netClasses.length) {
      var clsChips = el("div", "svc-net-cls-chips");
      for (var ci = 0; ci < netClasses.length; ci++) {
        var cg = netClasses[ci];
        var cc = evalNodes(cg.nodes || [], boardStale, cg.counts).counts;
        var cSt = cc.down > 0 ? "st-down" : (cc.warn > 0 ? "st-warn" : (cc.stale > 0 ? "st-stale" : "st-up"));
        var cLbl = cg.name + " " + cc.total + (cc.down ? " (" + cc.down + " down)" : cc.warn ? " (" + cc.warn + " warn)" : "");
        var chipBtn = el("button", "svc-net-chip " + cSt, cLbl);
        chipBtn.type = "button";
        chipBtn.addEventListener("click", function () {
          ST.netExpanded = true;
          renderBoard();
        });
        clsChips.appendChild(chipBtn);
      }
      row.appendChild(clsChips);
    }

    if (!isNetwork) {
      row.appendChild(el("div", "svc-row-body", [renderTilesContainer(nodes, ST.shape, boardStale)]));
    } else if (ST.netExpanded) {
      if (netClasses.length) {
        var clsWrap = el("div", "svc-net-classes");
        for (var cj = 0; cj < netClasses.length; cj++) {
          var gObj = netClasses[cj];
          var gNodes = gObj.nodes || [];
          var gCounts = evalNodes(gNodes, boardStale, gObj.counts).counts;
          clsWrap.appendChild(el("div", "svc-net-cls", [
            el("div", "svc-net-cls-hd", [
              el("span", "svc-net-cls-nm", gObj.name + " (" + gCounts.total + ")"),
              countPillsEl(gCounts, boardStale)
            ]),
            renderTilesContainer(gNodes, ST.shape, boardStale)
          ]));
        }
        row.appendChild(el("div", "svc-row-body", [clsWrap]));
      } else {
        row.appendChild(el("div", "svc-row-body", [renderTilesContainer(nodes, ST.shape, boardStale)]));
      }
    }
    return row;
  }

  function buildErrorBox(err) {
    var doc = err.doc || ("docs/SITE_PORTAL.md#" + String(err.code || "SA-ANCC-01").toLowerCase());
    return el("div", "svc-warn-box is-err", [
      el("strong", "", (err.code || "SA-ANCC-01") + " · " + (err.title || "Services view unavailable")),
      el("div", "", "Cause: " + (err.cause || "SolarWinds collector not ready.") + " See " + doc)
    ]);
  }

  function orderSiteCodes(codes, siteOrder) {
    var order = Array.isArray(siteOrder) ? siteOrder.map(function (x) { return String(x || "").toLowerCase(); }) : ["xa01", "xb02", "xc", "xd"];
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

  function makePropHealthBar(counts, boardStale, cls) {
    var bar = el("div", cls || "svcd-hbar");
    bar.setAttribute("aria-hidden", "true");
    var c = counts || {};
    var downN = c.down || 0;
    var warnN = c.warn || 0;
    var upN = boardStale ? 0 : (c.up || 0);
    var staleN = (c.stale || 0) + (boardStale ? (c.up || 0) : 0);
    var offN = c.unmgd || 0;
    var tot = Math.max(1, downN + warnN + upN + staleN + offN);
    var addSeg = function (sc, cnt) {
      if (!cnt) return;
      var seg = el("span", "svcd-hseg " + sc);
      if (seg.style) seg.style.width = ((cnt / tot) * 100).toFixed(2) + "%";
      bar.appendChild(seg);
    };
    addSeg("is-down", downN);
    addSeg("is-warn", warnN);
    addSeg("is-stale", staleN);
    addSeg("is-up", upN);
    addSeg("is-off", offN);
    return bar;
  }

  function svcPriRank(svc) {
    if (!svc) return 9;
    if (svc.id === "unknown" || svc.name === "Service Unknown") return 4;
    if (svc.is_unassigned || svc.source_kind === "unassigned" || String(svc.name || "").indexOf("Unassigned (") === 0) return 3;
    if (svc.pri === 1) return 0;
    if (svc.pri === 2) return 1;
    return 2;
  }

  function sortServicesList(list, boardStale) {
    return (Array.isArray(list) ? list : []).slice().sort(function (a, b) {
      var pa = svcPriRank(a), pb = svcPriRank(b);
      if (pa !== pb) return pa - pb;
      var ca = svcLiveCounts(a, boardStale), cb = svcLiveCounts(b, boardStale);
      var sa = (ca.down > 0) ? 0 : (ca.warn > 0) ? 1 : (ca.stale > 0) ? 2 : 3;
      var sb = (cb.down > 0) ? 0 : (cb.warn > 0) ? 1 : (cb.stale > 0) ? 2 : 3;
      if (sa !== sb) return sa - sb;
      if ((cb.down || 0) !== (ca.down || 0)) return (cb.down || 0) - (ca.down || 0);
      if ((cb.warn || 0) !== (ca.warn || 0)) return (cb.warn || 0) - (ca.warn || 0);
      if ((cb.stale || 0) !== (ca.stale || 0)) return (cb.stale || 0) - (ca.stale || 0);
      return String(a.name || "").toLowerCase().localeCompare(String(b.name || "").toLowerCase());
    });
  }

  function renderServicePage(svc, d, boardStale) {
    var nodes = svc.nodes || [];
    var allSvcs = sortServicesList(Array.isArray(d.services) ? d.services : [svc], boardStale);
    ST.fbBar = window.SAPortalCopy && window.SAPortalCopy.createFeedbackBar
      ? window.SAPortalCopy.createFeedbackBar()
      : el("div", "copy-fb");

    var backOpsBoard = el("button", "svc-btn", "\u2190 Ops board");
    backOpsBoard.type = "button";
    backOpsBoard.addEventListener("click", function () {
      ST.focusService = "";
      ST.focusSite = "";
      if (ST.api && typeof ST.api.openOpsBoard === "function") ST.api.openOpsBoard();
      else renderBoard();
    });

    var backAll = el("button", "svc-btn", "\u2190 All services");
    backAll.type = "button";
    backAll.addEventListener("click", function () {
      ST.focusService = "";
      ST.focusSite = "";
      renderBoard();
    });

    var picker = el("select", "svcd-picker");
    picker.setAttribute("aria-label", "Switch service");
    allSvcs.forEach(function (item) {
      var opt = el("option", "", item.name + " (" + (item.counts ? item.counts.total : (item.nodes || []).length) + ")");
      opt.value = item.id;
      if (item.id === svc.id) opt.selected = true;
      picker.appendChild(opt);
    });
    picker.addEventListener("change", function () {
      ST.focusService = picker.value;
      ST.focusSite = "";
      ST.detailFilter = "all";
      ST.detailQuery = "";
      renderBoard();
    });

    var memInc = isMemIncomplete(d);
    var staleBar = boardStale || memInc;
    var evAll = evalNodes(nodes, boardStale, svc.counts);
    var cAll = evAll.counts;

    var shareBtn = el("button", "svc-btn svc-btn-pri", "Share service (" + cAll.total + ")");
    shareBtn.type = "button";
    shareBtn.disabled = nodes.length === 0;
    shareBtn.addEventListener("click", function () {
      shareNodesToTeams({
        title: svc.name + " (" + cAll.total + ")",
        subtitle: svc.source || "ANCC Service detail",
        nodes: nodes,
        stale: staleBar,
        button: shareBtn,
        bar: ST.fbBar,
        itemName: svc.name + " (" + cAll.total + ")",
        filename: "service-" + svc.id
      });
    });

    var swN = 0, nameN = 0, hostN = 0, unN = 0, vmN = 0, srvN = 0;
    var bySite = Object.create(null);
    nodes.forEach(function (n) {
      if (n.source_kind === "service_hosts") hostN++;
      else if (n.source_kind === "sw_group") swN++;
      else if (n.source_kind === "name") nameN++;
      else if (n.source_kind === "unassigned") unN++;
      if (n.is_vm) vmN++;
      else if (!n.is_infra) srvN++;
      var sc = n.site || "??";
      if (!bySite[sc]) bySite[sc] = [];
      bySite[sc].push(n);
    });
    function siteMatchesFocus(sc, focus) {
      if (!focus) return true;
      var f = String(focus).trim().toLowerCase();
      var s = String(sc || "??").trim().toLowerCase();
      if (s === f) return true;
      if (f.length === 2 && f !== "??" && s !== "??" && s.slice(0, 2) === f) return true;
      return false;
    }
    var orderedSites = orderSiteCodes(Object.keys(bySite), d.site_order);
    var focusIsArea = false;
    if (ST.focusSite) {
      if (orderedSites.indexOf(ST.focusSite) < 0) {
        var lc = ST.focusSite.toLowerCase();
        var matchSc = orderedSites.find(function (sc) { return sc.toLowerCase() === lc; });
        if (matchSc) {
          ST.focusSite = matchSc;
        } else if (orderedSites.some(function (sc) { return siteMatchesFocus(sc, ST.focusSite); })) {
          ST.focusSite = String(ST.focusSite).trim().toUpperCase();
          focusIsArea = true;
        } else {
          ST.focusSite = "";
        }
      }
    }

    var leftTitle = [el("h2", "svc-title", svc.name)];
    if (svc.pri === 1 || svc.pri === 2 || svc.pri === 3) {
      leftTitle.push(el("span", "svc-pri pri-" + svc.pri, "PRI " + svc.pri));
    } else if (svc.is_unassigned) {
      leftTitle.push(el("span", "svc-pri", "UNASSIGNED"));
    }
    if (hostN) leftTitle.push(el("span", "svcd-src-tag is-host", hostN + " from portal_wall_service_hosts"));
    if (nameN) leftTitle.push(el("span", "svcd-src-tag is-name", nameN + " name prefix"));
    if (swN) leftTitle.push(el("span", "svcd-src-tag is-sw", swN + " from SolarWinds group"));
    if (unN) leftTitle.push(el("span", "svcd-src-tag is-un", unN + " unassigned"));

    var upShown = staleBar ? 0 : (cAll.up || 0);
    var staleShown = (cAll.stale || 0) + (staleBar ? (cAll.up || 0) : 0);
    var totPct = function (v) { return cAll.total ? Math.round((v / cAll.total) * 100) + "%" : "0%"; };
    var legParts = [
      cAll.down ? el("span", "svcd-leg is-down", cAll.down + " down (" + totPct(cAll.down) + ")") : null,
      cAll.warn ? el("span", "svcd-leg is-warn", cAll.warn + " warn (" + totPct(cAll.warn) + ")") : null,
      staleShown ? el("span", "svcd-leg is-stale", staleShown + " not current (" + totPct(staleShown) + ")") : null,
      upShown ? el("span", "svcd-leg is-up", upShown + " up (" + totPct(upShown) + ")") : null,
      cAll.unmgd ? el("span", "svcd-leg is-off", cAll.unmgd + " unmanaged") : null,
      el("span", "svcd-leg is-meta", vmN + " VMs \u00b7 " + srvN + " physical/other")
    ].filter(Boolean);

    ST.root.appendChild(el("div", "svc-hd svc-detail-hd", [
      el("div", "svcd-top-grid", [
        el("div", "svc-hd-left", [
          el("div", "svc-detail-nav", [backOpsBoard, backAll, picker]),
          el("div", "svc-hd-title-row", leftTitle)
        ]),
        el("div", "svc-hd-right", [
          countPillsEl(cAll, staleBar),
          el("div", "svc-ctrl-row", [shareBtn])
        ])
      ]),
      makePropHealthBar(cAll, staleBar, "svcd-hbar"),
      el("div", "svcd-leg-row", legParts)
    ]));

    if (boardStale || isMemIncomplete(d)) {
      ST.root.appendChild(el("div", "svc-warn-box is-stale", [
        el("strong", "", "NOT CURRENT \u00b7 SolarWinds age " + ((d.feed && d.feed.mins) != null ? d.feed.mins + "m" : "\u2014")),
        el("span", "", " " + ((d.feed && d.feed.why) || "Collector data is stale; green status suppressed until refreshed."))
      ]));
    }
    ST.root.appendChild(ST.fbBar);

    // Filter bar
    var fButtons = [
      ["all", "All (" + nodes.length + ")"],
      ["issues", "Issues & Stale"],
      ["vm", "VMs (" + vmN + ")"],
      ["srv", "Servers (" + srvN + ")"],
      hostN ? ["host", "from portal_wall_service_hosts (" + hostN + ")"] : null,
      swN ? ["sw", "from SolarWinds group (" + swN + ")"] : null,
      nameN ? ["name", "Name prefix (" + nameN + ")"] : null
    ].filter(Boolean).map(function (f) {
      var b = el("button", "svc-seg-btn" + (ST.detailFilter === f[0] ? " is-on" : ""), f[1]);
      b.type = "button";
      b.setAttribute("aria-pressed", ST.detailFilter === f[0] ? "true" : "false");
      b.addEventListener("click", function () { ST.detailFilter = f[0]; renderBoard(); });
      return b;
    });
    var qIn = el("input", "svcd-search");
    qIn.type = "search";
    qIn.placeholder = "Filter host, IP, site\u2026";
    qIn.value = ST.detailQuery;
    qIn.setAttribute("aria-label", "Filter service nodes");
    qIn.addEventListener("input", function () { ST.detailQuery = qIn.value; renderBoard(); });

    ST.root.appendChild(el("div", "svcd-filter-bar", [
      el("div", "svc-seg", fButtons),
      qIn
    ]));

    // Site jump strip (ordered strictly by d.site_order)
    var sitePills = [];
    var allSitePill = el("button", "svcd-site-pill" + (!ST.focusSite ? " is-on" : ""), "All sites (" + orderedSites.length + ")");
    allSitePill.type = "button";
    allSitePill.addEventListener("click", function () { ST.focusSite = ""; renderBoard(); });
    sitePills.push(allSitePill);
    if (focusIsArea && ST.focusSite) {
      var areaPill = el("button", "svcd-site-pill is-on", "Area: " + ST.focusSite + " \u00d7");
      areaPill.type = "button";
      areaPill.setAttribute("data-area-pill", ST.focusSite);
      areaPill.title = "Clear area filter " + ST.focusSite;
      areaPill.addEventListener("click", function () { ST.focusSite = ""; renderBoard(); });
      sitePills.push(areaPill);
    }
    orderedSites.forEach(function (sc) {
      var sn = bySite[sc];
      var siteEv = evalNodes(sn, boardStale);
      var cSite = siteEv.counts;
      var stCls = "st-" + (siteEv.status === "gray" ? "unmgd" : siteEv.status);
      var label = sc + " (" + (cSite.down ? cSite.down + "D/" : "") + cSite.total + ")";
      var sp = el("button", "svcd-site-pill " + stCls + (siteMatchesFocus(sc, ST.focusSite) && ST.focusSite ? " is-on" : ""), [
        el("span", "svcd-site-dot " + stCls),
        el("span", "svcd-site-code", sc),
        el("span", "svcd-site-cnt", String(cSite.down ? (cSite.down + "\u2715/" + cSite.total) : cSite.total))
      ]);
      sp.type = "button";
      sp.setAttribute("data-site-pill", sc);
      sp.title = label;
      sp.addEventListener("click", function () {
        ST.focusSite = ST.focusSite === sc ? "" : sc;
        renderBoard();
      });
      sitePills.push(sp);
    });
    ST.root.appendChild(el("div", "svcd-sites", sitePills));

    // Per-site Neon D panes
    var q = (ST.detailQuery || "").trim().toLowerCase();
    var matchNode = function (n) {
      var est = nodeEffStatus(n, boardStale);
      if (ST.detailFilter === "issues" && est !== "down" && est !== "warn" && est !== "stale") return false;
      if (ST.detailFilter === "vm" && !n.is_vm) return false;
      if (ST.detailFilter === "srv" && (n.is_vm || n.is_infra)) return false;
      if (ST.detailFilter === "host" && n.source_kind !== "service_hosts") return false;
      if (ST.detailFilter === "sw" && n.source_kind !== "sw_group") return false;
      if (ST.detailFilter === "name" && n.source_kind !== "name") return false;
      if (q && ((n.name || "") + " " + (n.ip || "") + " " + (n.site || "") + " " + (n.host || "") + " " + (n.model || "")).toLowerCase().indexOf(q) < 0) return false;
      return true;
    };

    var panes = el("div", "svcd-panes");
    var visibleSites = ST.focusSite ? orderedSites.filter(function (sc) { return siteMatchesFocus(sc, ST.focusSite); }) : orderedSites;
    var renderedAny = false;
    visibleSites.forEach(function (sc) {
      var sNodes = (bySite[sc] || []).filter(matchNode);
      if (!sNodes.length) return;
      renderedAny = true;
      var scEv = evalNodes(sNodes, boardStale);
      var scCounts = scEv.counts;
      var paneSt = "st-" + (scEv.status === "gray" ? "unmgd" : scEv.status);
      var rows = sNodes.map(function (n) {
        var est = nodeEffStatus(n, boardStale);
        var dur = fmtDur(n.mins_ago);
        var kindPill = n.is_vm
          ? el("span", "svcd-kind is-vm", "VM")
          : (n.is_infra ? el("span", "svcd-kind is-infra", "INFRA") : el("span", "svcd-kind is-srv", "SRV"));
        var srcBadge = n.source_kind === "service_hosts"
          ? el("span", "svcd-src-tag is-host", "from portal_wall_service_hosts")
          : n.source_kind === "sw_group"
            ? el("span", "svcd-src-tag is-sw", "from SolarWinds group")
            : (n.source_kind === "unassigned" ? el("span", "svcd-src-tag is-un", "Unassigned") : null);
        if (srcBadge && n.source_kind === "service_hosts" && n.service_host_glob) {
          srcBadge.title = "from portal_wall_service_hosts: " + n.service_host_glob;
        }
        if (srcBadge && n.source_kind === "sw_group") {
          srcBadge.setAttribute("data-sw-group-tag", "1");
          if (n.raw_group) {
            srcBadge.setAttribute("data-raw-group", n.raw_group);
            srcBadge.title = "from SolarWinds group: " + n.raw_group;
          }
        }
        var hostTxt = n.host ? ("ESXi: " + n.host) : (n.model || "\u2014");
        var tr = el("tr", "svc-dt-row st-" + est, [
          el("td", "", [el("span", "svc-pill st-" + est, statusLabel(est, boardStale).toUpperCase())]),
          el("td", "svc-dt-name", [
            el("span", "svcd-node-nm", n.name || ""),
            kindPill,
            srcBadge
          ]),
          el("td", "svc-dt-mono svcd-col-hide-sm", hostTxt),
          el("td", "svc-dt-mono", n.ip || "\u2014"),
          el("td", "svc-dt-mono svcd-col-hide-sm", (n.rt != null ? n.rt + " ms" : "\u2014") + (n.loss != null ? " \u00b7 " + n.loss + "%" : "")),
          el("td", "", (n.why || "\u2014") + (dur ? " (" + dur + ")" : ""))
        ]);
        tr.addEventListener("click", function () { openNodeModal(n, tr); });
        return tr;
      });
      var tbl = el("table", "svc-dt-tbl", [
        el("thead", "", [el("tr", "", [
          el("th", "", "State"), el("th", "", "Workload"),
          el("th", "svcd-col-hide-sm", "Host / Platform"), el("th", "", "IP"),
          el("th", "svcd-col-hide-sm", "RTT / Loss"), el("th", "", "Detail")
        ])]),
        el("tbody", "", rows)
      ]);
      panes.appendChild(el("section", "svcd-pane " + paneSt, [
        el("div", "svcd-pane-hd", [
          el("div", "svcd-pane-tl", [
            el("span", "svcd-pane-code", sc),
            countPillsEl(scCounts, staleBar)
          ]),
          makePropHealthBar(scCounts, staleBar, "svcd-shbar")
        ]),
        el("div", "svc-dt-wrap", [tbl])
      ]));
    });
    if (!renderedAny) {
      panes.appendChild(el("div", "svc-empty-row", "No servers match the active filter."));
    }
    ST.root.appendChild(panes);
  }

  function renderBoard() {
    if (!ST.root || ST.destroyed) return;
    hideTip();
    clear(ST.root);
    ST.orderKeys = [];
    ST.nodeByKey = Object.create(null);

    var d = ST.data;
    if (!d) {
      ST.root.appendChild(el("div", "svc-loading", "Loading ANCC Services view..."));
      return;
    }
    if (d.err) {
      ST.root.appendChild(buildErrorBox(d.err));
      return;
    }

    var boardStale = isBoardStale(d);
    ST.lastFreshSig = freshnessSig(d);
    ST.root.setAttribute("data-stale", boardStale ? "1" : "0");

    var services = sortServicesList(Array.isArray(d.services) ? d.services : [], boardStale);
    var net = d.network || { id: "net", name: "Network equipment", source: "", counts: { total: 0 }, nodes: [] };
    for (var si = 0; si < services.length; si++) {
      var sn = services[si].nodes || [];
      for (var ni = 0; ni < sn.length; ni++) ST.nodeByKey[sn[ni].key] = sn[ni];
    }
    var nn = net.nodes || [];
    for (var nj = 0; nj < nn.length; nj++) ST.nodeByKey[nn[nj].key] = nn[nj];

    var syncOpenModal = function () {
      if (!ST.modalBack || !ST.openModal) return;
      if (ST.openModal.kind === "node") {
        var curN = ST.nodeByKey[ST.openModal.key];
        if (curN) openNodeModal(curN, null, true);
        else closeModal();
      } else if (ST.openModal.kind === "service") {
        var curS = null;
        if (net && net.id === ST.openModal.id) curS = net;
        else {
          for (var mi = 0; mi < services.length; mi++) {
            if (services[mi] && services[mi].id === ST.openModal.id) { curS = services[mi]; break; }
          }
        }
        if (curS) openServiceModal(curS, null, true);
        else closeModal();
      }
    };

    if (ST.focusService) {
      var fKey = String(ST.focusService).toLowerCase();
      var focusMatch = null;
      for (var fi = 0; fi < services.length; fi++) {
        if (String(services[fi].id || "").toLowerCase() === fKey) {
          focusMatch = services[fi];
          break;
        }
      }
      if (!focusMatch) {
        for (var fn = 0; fn < services.length; fn++) {
          if (String(services[fn].name || "").toLowerCase() === fKey) {
            focusMatch = services[fn];
            break;
          }
        }
      }
      if (focusMatch) {
        renderServicePage(focusMatch, d, boardStale);
        syncOpenModal();
        return;
      }
      ST.focusService = "";
    }

    // Drop stale selection keys after refresh
    var curSelKeys = Object.keys(ST.selected);
    for (var sk = 0; sk < curSelKeys.length; sk++) {
      if (!ST.nodeByKey[curSelKeys[sk]]) delete ST.selected[curSelKeys[sk]];
    }

    var netCnt = (net.counts && net.counts.total) || 0;
    var sr = d.source_rules || {};

    // Header / toolbar
    var sqBtn = el("button", "svc-seg-btn" + (ST.shape === "square" ? " is-on" : ""), "Squares");
    sqBtn.type = "button";
    sqBtn.setAttribute("aria-pressed", ST.shape === "square" ? "true" : "false");
    sqBtn.addEventListener("click", function () {
      ST.shape = "square";
      sset("portal_wall_tile_shape", "square");
      renderBoard();
    });

    var hxBtn = el("button", "svc-seg-btn" + (ST.shape === "hex" ? " is-on" : ""), "Hexagons");
    hxBtn.type = "button";
    hxBtn.setAttribute("aria-pressed", ST.shape === "hex" ? "true" : "false");
    hxBtn.addEventListener("click", function () {
      ST.shape = "hex";
      sset("portal_wall_tile_shape", "hex");
      renderBoard();
    });

    var allBtn = el("button", "svc-seg-btn" + (ST.filter === "all" ? " is-on" : ""), "All services");
    allBtn.type = "button";
    allBtn.setAttribute("aria-pressed", ST.filter === "all" ? "true" : "false");
    allBtn.addEventListener("click", function () { ST.filter = "all"; renderBoard(); });

    var probBtn = el("button", "svc-seg-btn" + (ST.filter === "problems" ? " is-on" : ""), "Issues only");
    probBtn.type = "button";
    probBtn.setAttribute("aria-pressed", ST.filter === "problems" ? "true" : "false");
    probBtn.addEventListener("click", function () { ST.filter = "problems"; renderBoard(); });

    var selToggle = el("button", "svc-btn" + (ST.selectMode ? " is-on" : ""), ST.selectMode ? "Done selecting" : "Select tiles");
    selToggle.type = "button";
    selToggle.setAttribute("aria-pressed", ST.selectMode ? "true" : "false");
    selToggle.addEventListener("click", function () { ST.selectMode = !ST.selectMode; renderBoard(); });

    var priCounts = {1: 0, 2: 0, 3: 0};
    for (var pi = 0; pi < services.length; pi++) {
      var pNum = services[pi].pri === 1 ? 1 : services[pi].pri === 2 ? 2 : 3;
      priCounts[pNum]++;
    }
    var priLegend = el("div", "pri-legend", [
      el("span", "pri-leg-item", [el("span", "pri-dot p1"), "P1 Critical (" + priCounts[1] + ")"]),
      el("span", "pri-leg-item", [el("span", "pri-dot p2"), "P2 Core (" + priCounts[2] + ")"]),
      el("span", "pri-leg-item", [el("span", "pri-dot p3"), "P3 Standard (" + priCounts[3] + ")"])
    ]);
    priLegend.setAttribute("aria-label", "Priority tiers");

    var hd = el("div", "svc-hd", [
      el("div", "svc-hd-left", [
        el("div", "svc-hd-title-row", [
          el("h2", "svc-title", (d.enclave ? d.enclave + " · " : "") + "Services"),
          el("span", "svc-sub-meta", services.length + " services · " + ((d.summary && d.summary.total) || 0) + " servers" + (netCnt ? " · " + netCnt + " network (collapsed)" : "") + " · ordered by priority")
        ]),
        el("div", "svc-scope-note",
          sr.note || ("Mapped from " + (sr.service_from || "group:svc_*") + " & " + (sr.site_from || "group:loc_*") +
            ". Ignored: os_*. Hidden: MAPS-*. Click a tile for details; tick or Ctrl/Shift-click across services to share.")
        ),
        priLegend
      ]),
      el("div", "svc-hd-right", [
        countPillsEl(boardLiveSummary(d, services, boardStale), boardStale),
        el("div", "svc-ctrl-row", [
          el("div", "svc-seg", [sqBtn, hxBtn]),
          el("div", "svc-seg", [allBtn, probBtn]),
          selToggle
        ])
      ])
    ]);
    ST.root.appendChild(hd);

    if (boardStale || isMemIncomplete(d)) {
      ST.root.appendChild(el("div", "svc-warn-box is-stale", [
        el("strong", "", "NOT CURRENT · SolarWinds age " + ((d.feed && d.feed.mins) != null ? d.feed.mins + "m" : "—")),
        el("span", "", " " + ((d.feed && d.feed.why) || "Collector data is stale; green status suppressed until refreshed."))
      ]));
    }

    var warnings = Array.isArray(d.warnings) ? d.warnings : [];
    for (var wi = 0; wi < warnings.length; wi++) {
      var w = warnings[wi];
      ST.root.appendChild(el("div", "svc-warn-box", [
        el("strong", "", w.code + " · " + w.title + " — "),
        el("span", "", "Cause: " + w.cause + " See " + (w.doc || "docs/SITE_PORTAL.md"))
      ]));
    }

    var selArr = selectedList();
    if (ST.selectMode || selArr.length > 0) {
      var svcSet = Object.create(null);
      for (var sx = 0; sx < selArr.length; sx++) svcSet[selArr[sx].svcName || ""] = true;
      var svcSpan = Object.keys(svcSet).length;

      var allDownNodes = [];
      var allKs = Object.keys(ST.nodeByKey);
      for (var dk = 0; dk < allKs.length; dk++) {
        var dn = ST.nodeByKey[allKs[dk]];
        if (nodeEffStatus(dn, boardStale) === "down") allDownNodes.push(dn);
      }

      var selDownBtn = el("button", "svc-btn", "Select all down (" + allDownNodes.length + ")");
      selDownBtn.type = "button";
      selDownBtn.disabled = allDownNodes.length === 0;
      selDownBtn.addEventListener("click", function () {
        for (var i = 0; i < allDownNodes.length; i++) ST.selected[allDownNodes[i].key] = true;
        renderBoard();
      });

      var shareSelBtn = el("button", "svc-btn svc-btn-pri", "Share selected to Teams");
      shareSelBtn.type = "button";
      shareSelBtn.disabled = selArr.length === 0;
      shareSelBtn.addEventListener("click", function () {
        shareNodesToTeams({
          title: selArr.length + " selected node" + (selArr.length === 1 ? "" : "s") +
            (svcSpan ? (" across " + svcSpan + " service" + (svcSpan === 1 ? "" : "s")) : ""),
          subtitle: "ANCC Services selection",
          nodes: selArr,
          stale: boardStale,
          button: shareSelBtn,
          bar: ST.fbBar,
          itemName: selArr.length + " selected",
          filename: "ancc-services-selected"
        });
      });

      var clrBtn = el("button", "svc-btn", "Clear");
      clrBtn.type = "button";
      clrBtn.disabled = selArr.length === 0;
      clrBtn.addEventListener("click", function () {
        ST.selected = Object.create(null);
        ST.lastAnchorKey = "";
        renderBoard();
      });

      ST.root.appendChild(el("div", "svc-selbar", [
        el("span", "svc-selcount", [
          el("strong", "", selArr.length + " selected"),
          el("span", "", svcSpan ? (" across " + svcSpan + " service" + (svcSpan === 1 ? "" : "s")) : " · click tiles or row boxes")
        ]),
        el("div", "svc-selacts", [selDownBtn, shareSelBtn, clrBtn])
      ]));
    }

    ST.fbBar = window.SAPortalCopy && window.SAPortalCopy.createFeedbackBar
      ? window.SAPortalCopy.createFeedbackBar()
      : el("div", "copy-fb");
    ST.root.appendChild(ST.fbBar);

    var liveCounts = services.map(function (s) { return svcLiveCounts(s, boardStale); });
    var hasStaleNodes = liveCounts.some(function (c) { return (c && c.stale) > 0; });
    var hasIncomplete = Array.isArray(d.incomplete) && d.incomplete.length > 0;
    var notCurrent = boardStale || hasStaleNodes || hasIncomplete;
    var shownRows = 0;
    var bands = [
      {pri: 1, tag: "PRI 1", title: "Mission Critical", spine: "PRI 1 · CRITICAL", label: "Priority 1 · Mission Critical", list: []},
      {pri: 2, tag: "PRI 2", title: "Core Operations", spine: "PRI 2 · CORE", label: "Priority 2 · Core Operations", list: []},
      {pri: 3, tag: "PRI 3", title: "Standard Support", spine: "PRI 3 · STD", label: "Priority 3 · Standard Support", list: []}
    ];
    for (var i = 0; i < services.length; i++) {
      var svc = services[i];
      var lc = liveCounts[i];
      if (ST.filter === "problems" && !(lc.down || lc.warn || lc.stale)) continue;
      shownRows++;
      var pn = svc.pri === 1 ? 0 : svc.pri === 2 ? 1 : 2;
      bands[pn].list.push(svc);
    }
    var listWrap = el("div", "vb-bands svc-bands");
    if (shownRows === 0) {
      var emptyMsg = ST.filter === "problems"
        ? (notCurrent
            ? "Data not current — cannot confirm services are healthy."
            : (services.length ? "All monitored services are healthy." : "No services reported yet."))
        : "No services reported yet.";
      listWrap.appendChild(el("div", "svc-empty-row" + (notCurrent ? " is-stale" : ""), emptyMsg));
    } else {
      for (var bi = 0; bi < bands.length; bi++) {
        var bnd = bands[bi];
        if (!bnd.list.length) continue;
        var bandSec = el("section", "vb-band svc-band pri-" + bnd.pri);
        bandSec.setAttribute("aria-label", bnd.label);
        var bandHd = el("header", "vb-band-hd", [
          el("div", "vb-band-left", [
            el("span", "vb-band-tag", bnd.tag),
            el("span", "vb-band-title", bnd.title),
            el("span", "vb-band-sub", bnd.list.length + " service" + (bnd.list.length === 1 ? "" : "s"))
          ]),
          countPillsEl(boardLiveSummary(d, bnd.list, boardStale), boardStale)
        ]);
        var bandRows = el("div", "vb-rows svc-rows");
        for (var si = 0; si < bnd.list.length; si++) {
          bandRows.appendChild(buildServiceRow(bnd.list[si], boardStale, false));
        }
        var spine = el("div", "vb-spine", bnd.spine);
        spine.setAttribute("aria-hidden", "true");
        bandSec.appendChild(bandHd);
        bandSec.appendChild(el("div", "vb-band-body", [spine, bandRows]));
        listWrap.appendChild(bandSec);
      }
    }
    ST.root.appendChild(listWrap);

    if (net && ((net.nodes && net.nodes.length) || netCnt >= 0)) {
      var netWrap = el("div", "svc-net-wrap");
      netWrap.setAttribute("data-net-group", "1");
      netWrap.appendChild(buildServiceRow(net, boardStale, true));
      var maybeList = Array.isArray(d.maybe_network) ? d.maybe_network : (Array.isArray(net.maybe_network) ? net.maybe_network : []);
      if (maybeList.length) {
        var mbTog = el("button", "svc-maybe-toggle", (ST.maybeExpanded ? "▾ " : "▸ ") + "Maybe network (check) (" + maybeList.length + ")");
        mbTog.type = "button";
        mbTog.setAttribute("aria-expanded", ST.maybeExpanded ? "true" : "false");
        mbTog.addEventListener("click", function () {
          ST.maybeExpanded = !ST.maybeExpanded;
          renderBoard();
        });
        var mbBox = el("section", "svc-maybe-wrap", [
          el("div", "svc-maybe-hd", [
            mbTog,
            el("span", "svc-maybe-note", "Low-confidence network signals — kept in their current service; override via portal_wall_network_force / _never")
          ])
        ]);
        mbBox.setAttribute("data-maybe-network", "1");
        if (ST.maybeExpanded) {
          var ul = el("div", "svc-maybe-list");
          for (var mi = 0; mi < maybeList.length; mi++) {
            var m = maybeList[mi];
            ul.appendChild(el("div", "svc-maybe-item", [
              el("span", "svc-maybe-nm", m.name || ""),
              el("span", "svc-maybe-svc", "in " + (m.svc || "Service Unknown")),
              m.device_class ? el("span", "svc-maybe-cls", m.device_class) : null,
              el("span", "svc-maybe-why", (Array.isArray(m.reasons) && m.reasons.length) ? m.reasons.join("; ") : (m.summary || ""))
            ]));
          }
          mbBox.appendChild(ul);
        }
        netWrap.appendChild(mbBox);
      }
      ST.root.appendChild(netWrap);
    }
    syncOpenModal();
  }

  function loadData() {
    if (!ST.api || ST.destroyed) return;
    var base = String(ST.api.src || "/api/wall").replace(/\/+$/, "");
    fetch(base + "/services", { headers: { Accept: "application/json" } })
      .then(function (r) {
        return r.json().then(function (j) { return { status: r.status, body: j }; })
          .catch(function () { return { status: r.status, body: null }; });
      })
      .then(function (res) {
        if (ST.destroyed) return;
        if (res.status >= 400 || !res.body) {
          var errObj = (res.body && res.body.err) || {
            code: (res.body && res.body.code) || "SA-ANCC-01",
            title: "Services view unavailable",
            cause: (res.body && res.body.cause) || "portal_wall_monitor is disabled or SolarWinds collector has not completed yet.",
            doc: (res.body && res.body.doc) || "docs/SITE_PORTAL.md#sa-ancc-01"
          };
          ST.data = { err: errObj };
        } else {
          ST.data = res.body;
          ST.shape = readShapePref(ST.api, ST.data.tile_shape);
        }
        renderBoard();
      })
      .catch(function () {
        if (ST.destroyed) return;
        ST.data = {
          err: {
            code: "SA-ANCC-01",
            title: "Services feed unreachable",
            cause: "Could not reach " + base + "/services.",
            doc: "docs/SITE_PORTAL.md#sa-ancc-01"
          }
        };
        renderBoard();
      });
  }

  function render(api, stage, focusSvc, focusSite) {
    ST.destroyed = false;
    ST.api = api || {};
    ST.stage = stage;
    ST.shape = readShapePref(ST.api, "square");
    if (focusSvc !== undefined) {
      ST.focusService = String(focusSvc || "");
    } else if (api && api.qs && typeof api.qs.get === "function" && api.qs.get("service")) {
      ST.focusService = String(api.qs.get("service"));
    }
    if (focusSite !== undefined) {
      ST.focusSite = String(focusSite || "");
    } else if (api && api.qs && typeof api.qs.get === "function") {
      var qsSite = api.qs.get("site") || (ST.focusService ? api.qs.get("area") : "");
      if (qsSite) ST.focusSite = String(qsSite);
    }
    clear(stage);

    if (!ST.tipEl) {
      ST.tipEl = el("div", "svc-tip");
      ST.tipEl.setAttribute("role", "tooltip");
      document.body.appendChild(ST.tipEl);
    }
    ST.root = el("div", "svc-board");
    stage.appendChild(ST.root);
    renderBoard();
    loadData();
    if (ST.timer) clearInterval(ST.timer);
    if (ST.tickTimer) clearInterval(ST.tickTimer);
    if (!(api && typeof api.frozen === "function" && api.frozen())) {
      ST.timer = setInterval(loadData, 20000);
      ST.tickTimer = setInterval(function () {
        if (!ST.data || ST.destroyed) return;
        var sig = freshnessSig(ST.data);
        if (sig !== ST.lastFreshSig) renderBoard();
      }, 2000);
    }
  }

  function leave() {
    ST.destroyed = true;
    if (ST.timer) { clearInterval(ST.timer); ST.timer = null; }
    if (ST.tickTimer) { clearInterval(ST.tickTimer); ST.tickTimer = null; }
    hideTip();
    closeModal();
    if (ST.tipEl && ST.tipEl.parentNode) { ST.tipEl.parentNode.removeChild(ST.tipEl); ST.tipEl = null; }
  }

  window.SAWallServices = {
    render: render,
    leave: leave,
    focus: function (svcId) { ST.focusService = String(svcId || ""); if (ST.root && !ST.destroyed) renderBoard(); },
    _buildPictureCanvas: buildPictureCanvas,
    _buildSharePlain: buildSharePlain,
    _buildShareHtml: buildShareHtml
  };
})();
