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
    focusService: "",
    selected: Object.create(null),
    lastAnchorKey: "",
    orderKeys: [],
    nodeByKey: Object.create(null),
    tipEl: null,
    modalBack: null,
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

  function nowMs() {
    return (ST.api && typeof ST.api.NOW === "function") ? ST.api.NOW() : Date.now();
  }

  function toMs(v) {
    if (v == null || v === "") return null;
    var n = Number(v);
    if (!isFinite(n)) return null;
    return n < 1e12 ? n * 1000 : n;
  }

  function isBoardStale(d) {
    if (!d) return false;
    if (ST.api && typeof ST.api.unreach === "function" && ST.api.unreach()) return true;
    var f = d.feed;
    if (!f) return false;
    if (f.stale) return true;
    var now = nowMs();
    var vu = toMs(f.valid_until);
    if (vu != null && now >= vu) return true;
    var asof = toMs(f.asof);
    if (asof != null) {
      var lateS = Number(f.late) > 0 ? Number(f.late) : 180;
      if (now >= asof + lateS * 1000) return true;
    }
    return false;
  }

  function nodeEffStatus(n, boardStale) {
    if (!n) return "stale";
    var st = n.status || "stale";
    if (st === "unmgd") return "unmgd";
    var vu = toMs(n.valid_until);
    if (vu != null && nowMs() >= vu) return "stale";
    if (boardStale && st === "up") return "stale";
    return st;
  }

  function svcLiveCounts(svc, boardStale) {
    var nodes = svc && Array.isArray(svc.nodes) ? svc.nodes : [];
    if (nodes.length) return summarizeNodes(nodes, boardStale);
    var src = (svc && svc.counts) || {};
    var c = {
      down: src.down || 0,
      warn: src.warn || 0,
      up: src.up || 0,
      unmgd: src.unmgd || 0,
      stale: src.stale || 0,
      total: src.total || 0
    };
    if (boardStale && c.up > 0) {
      c.stale += c.up;
      c.up = 0;
    }
    return c;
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
    return d.summary;
  }

  function freshnessSig(d) {
    if (!d || d.err) return "";
    var bs = isBoardStale(d);
    if (bs) return "S";
    var exp = 0;
    var svcs = Array.isArray(d.services) ? d.services : [];
    var now = nowMs();
    for (var i = 0; i < svcs.length; i++) {
      var ns = svcs[i].nodes || [];
      for (var j = 0; j < ns.length; j++) {
        var n = ns[j];
        if (!n || n.status === "unmgd" || n.status === "stale") continue;
        var vu = toMs(n.valid_until);
        if (vu != null && now >= vu) exp++;
      }
    }
    return "O:" + exp;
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

  function summarizeNodes(nodes, boardStale) {
    var c = { down: 0, warn: 0, up: 0, unmgd: 0, stale: 0, total: nodes.length };
    for (var i = 0; i < nodes.length; i++) {
      var st = nodeEffStatus(nodes[i], boardStale);
      c[st] = (c[st] || 0) + 1;
    }
    return c;
  }

  function buildSharePlain(title, subtitle, nodes, boardStale) {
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
      var dur = fmtDur(n.mins_ago);
      var parts = [
        est.toUpperCase(),
        n.name,
        n.site || "??",
        n.svcName || "",
        n.ip || "",
        dur ? ("since " + dur) : "",
        n.why || ""
      ].filter(Boolean);
      lines.push("- " + parts.join(" · "));
    }
    if (nodes.length > limit) lines.push("... and " + (nodes.length - limit) + " more");
    return lines.join("\n");
  }

  function buildShareHtml(title, subtitle, nodes, boardStale) {
    var c = summarizeNodes(nodes, boardStale);
    var rows = [];
    var limit = Math.min(nodes.length, 45);
    for (var i = 0; i < limit; i++) {
      var n = nodes[i];
      var est = nodeEffStatus(n, boardStale);
      var fg = est === "down" ? "#dc2626" : (est === "warn" ? "#b45309" : (est === "up" ? "#15803d" : "#475569"));
      rows.push(
        "<tr>" +
        "<td style='padding:4px 8px;border-bottom:1px solid #e2e8f0;font-weight:700;color:" + fg + "'>" + htmlEsc(est.toUpperCase()) + "</td>" +
        "<td style='padding:4px 8px;border-bottom:1px solid #e2e8f0;font-weight:600'>" + htmlEsc(n.name) + "</td>" +
        "<td style='padding:4px 8px;border-bottom:1px solid #e2e8f0'>" + htmlEsc(n.site || "??") + "</td>" +
        "<td style='padding:4px 8px;border-bottom:1px solid #e2e8f0'>" + htmlEsc(n.svcName || "") + "</td>" +
        "<td style='padding:4px 8px;border-bottom:1px solid #e2e8f0'>" + htmlEsc(n.ip || "") + "</td>" +
        "<td style='padding:4px 8px;border-bottom:1px solid #e2e8f0'>" + htmlEsc(n.why || fmtDur(n.mins_ago) || "-") + "</td>" +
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

    ctx.fillStyle = c.down > 0 ? "#dc2626" : (c.warn > 0 ? "#d97706" : (boardStale ? "#64748b" : "#16a34a"));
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

      var note = n.why || (fmtDur(n.mins_ago) ? ("since " + fmtDur(n.mins_ago)) : statusLabel(est, boardStale));
      ctx.fillStyle = est === "down" ? "#fca5a5" : (est === "warn" ? "#fde047" : "#cbd5e1");
      ctx.fillText(String(note).slice(0, 22), 600, y + 16);
    }

    if (nodes.length > shown) {
      ctx.fillStyle = "#94a3b8";
      ctx.font = "italic 12px system-ui, sans-serif";
      ctx.fillText("+ " + (nodes.length - shown) + " more nodes (see attached text/table)", 20, height - 14);
    }
    return cv;
  }

  function shareNodesToTeams(opts) {
    var cp = window.SAPortalCopy;
    var sorted = (opts.nodes || []).slice().sort(function (a, b) {
      var d = statusOrder(nodeEffStatus(a, opts.stale)) - statusOrder(nodeEffStatus(b, opts.stale));
      if (d !== 0) return d;
      return String(a.name || "").localeCompare(String(b.name || ""));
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
    var dur = fmtDur(node.mins_ago);
    ST.tipEl.appendChild(el("div", "svc-tip-hd", [
      el("span", "svc-tip-dot st-" + est),
      el("strong", "", node.name || ""),
      el("span", "svc-tip-st", statusLabel(est, boardStale) + (dur ? " · " + dur : ""))
    ]));
    ST.tipEl.appendChild(el("div", "svc-tip-meta",
      (node.svcName || "Service Unknown") + " · Site " + (node.site || "??") +
      (node.ip ? " · " + node.ip : "")
    ));
    if (node.why) ST.tipEl.appendChild(el("div", "svc-tip-why", node.why));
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
  }

  function openNodeModal(node, returnFocusEl) {
    closeModal();
    var boardStale = !!(ST.data && ST.data.feed && ST.data.feed.stale);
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

    var kv = el("dl", "svc-kv", [
      el("dt", "", "Status"), el("dd", "st-txt-" + est, statusLabel(est, boardStale).toUpperCase() + (fmtDur(node.mins_ago) ? " · since " + fmtDur(node.mins_ago) : "")),
      el("dt", "", "Service"), el("dd", "", node.svcName || "Service Unknown"),
      el("dt", "", "Site"), el("dd", "", node.site || "??"),
      el("dt", "", "IP"), el("dd", "", node.ip || "—"),
      el("dt", "", "Response / loss"), el("dd", "", (node.rt != null ? node.rt + " ms" : "—") + (node.loss != null ? " · " + node.loss + "% loss" : "")),
      el("dt", "", "Detail"), el("dd", "", node.why || "—")
    ]);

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
    closeBtn.focus();
  }

  function openServiceModal(svc, returnFocusEl) {
    closeModal();
    var boardStale = !!(ST.data && ST.data.feed && ST.data.feed.stale);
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
      list.appendChild(el("div", "svc-ml-row", [
        el("span", "svc-tip-dot st-" + est),
        el("span", "svc-ml-name", n.name),
        el("span", "svc-ml-site", n.site || "??"),
        el("span", "svc-ml-ip", n.ip || ""),
        el("span", "svc-ml-why", n.why || statusLabel(est, boardStale))
      ]));
    }

    card.appendChild(el("div", "svc-modal-hd", [
      el("h3", "", svc.name + " · " + svc.counts.total + " node" + (svc.counts.total === 1 ? "" : "s")),
      countPillsEl(svc.counts, boardStale)
    ]));
    if (svc.source) card.appendChild(el("p", "svc-modal-sub", "Mapped via " + svc.source));
    card.appendChild(list);
    card.appendChild(mBar);
    card.appendChild(el("div", "svc-modal-ft", [shareBtn, closeBtn]));
    back.appendChild(card);
    back.addEventListener("click", function (ev) { if (ev.target === back) closeModal(); });
    document.body.appendChild(back);
    ST.modalBack = back;
    closeBtn.focus();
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
    if (shape === "hex") {
      svg.appendChild(svgEl("polygon", { class: "tile-shape", points: HEX_POINTS }));
      if (node.vm) svg.appendChild(svgEl("circle", { class: "tile-glyph", cx: 14, cy: 15, r: 3.2 }));
    } else {
      svg.appendChild(svgEl("rect", { class: "tile-shape", x: 1.5, y: 1.5, width: 21, height: 21, rx: 4.5 }));
      if (node.vm) svg.appendChild(svgEl("circle", { class: "tile-glyph", cx: 12, cy: 12, r: 2.8 }));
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
    var row = el("section", "svc-row" + (isNetwork ? " is-net" : "") + (hasProblems ? " has-prob" : ""));
    row.setAttribute("data-svc-id", svc.id);

    var chk = el("input", "svc-row-chk");
    chk.type = "checkbox";
    chk.checked = rs.all;
    chk.indeterminate = rs.some;
    chk.setAttribute("aria-label", "Select all nodes in " + svc.name);
    chk.addEventListener("change", function () {
      toggleRowSelection(nodes, chk.checked);
    });

    var left = [chk];
    if (isNetwork) {
      var tog = el("button", "svc-net-toggle", (ST.netExpanded ? "▾ " : "▸ ") + svc.name + " (" + svc.counts.total + ")");
      tog.type = "button";
      tog.setAttribute("aria-expanded", ST.netExpanded ? "true" : "false");
      tog.addEventListener("click", function () {
        ST.netExpanded = !ST.netExpanded;
        renderBoard();
      });
      left.push(tog);
    } else {
      var titleBtn = el("button", "svc-row-title", svc.name);
      titleBtn.type = "button";
      titleBtn.title = "Open " + svc.name + " service page (" + svc.counts.total + " servers)";
      titleBtn.addEventListener("click", function () { ST.focusService = svc.id; renderBoard(); });
      left.push(titleBtn);
      if (svc.pri === 1 || svc.pri === 2 || svc.pri === 3) {
        left.push(el("span", "svc-pri pri-" + svc.pri, "PRI " + svc.pri));
      }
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
        filename: "service-" + svc.id
      });
    });

    var hd = el("div", "svc-row-hd", [
      el("div", "svc-row-left", left),
      el("div", "svc-row-right", [countPillsEl(counts, boardStale), shareRowBtn])
    ]);
    row.appendChild(hd);

    if (!isNetwork || ST.netExpanded) {
      row.appendChild(el("div", "svc-row-body", [renderTilesContainer(nodes, ST.shape, boardStale)]));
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

  function renderServicePage(svc, d, boardStale) {
    var nodes = svc.nodes || [];
    ST.fbBar = window.SAPortalCopy && window.SAPortalCopy.createFeedbackBar
      ? window.SAPortalCopy.createFeedbackBar()
      : el("div", "copy-fb");

    var backLights = el("button", "svc-btn", "\u2190 Lights");
    backLights.type = "button";
    backLights.addEventListener("click", function () {
      ST.focusService = "";
      if (ST.api && typeof ST.api.openLights === "function") ST.api.openLights();
      else renderBoard();
    });

    var backAll = el("button", "svc-btn", "\u2190 All services");
    backAll.type = "button";
    backAll.addEventListener("click", function () {
      ST.focusService = "";
      renderBoard();
    });

    var shareBtn = el("button", "svc-btn svc-btn-pri", "Share service (" + svc.counts.total + ")");
    shareBtn.type = "button";
    shareBtn.disabled = nodes.length === 0;
    shareBtn.addEventListener("click", function () {
      shareNodesToTeams({
        title: svc.name + " (" + svc.counts.total + ")",
        subtitle: svc.source || "ANCC Service detail",
        nodes: nodes,
        stale: boardStale,
        button: shareBtn,
        bar: ST.fbBar,
        itemName: svc.name + " (" + svc.counts.total + ")",
        filename: "service-" + svc.id
      });
    });

    var leftTitle = [el("h2", "svc-title", svc.name)];
    if (svc.pri === 1 || svc.pri === 2 || svc.pri === 3) {
      leftTitle.push(el("span", "svc-pri pri-" + svc.pri, "PRI " + svc.pri));
    }
    if (svc.source) leftTitle.push(el("span", "svc-row-src", svc.source));

    ST.root.appendChild(el("div", "svc-hd svc-detail-hd", [
      el("div", "svc-hd-left", [
        el("div", "svc-detail-nav", [backLights, backAll]),
        el("div", "svc-hd-title-row", leftTitle)
      ]),
      el("div", "svc-hd-right", [
        countPillsEl(svcLiveCounts(svc, boardStale), boardStale),
        el("div", "svc-ctrl-row", [shareBtn])
      ])
    ]));

    if (boardStale) {
      ST.root.appendChild(el("div", "svc-warn-box is-stale", [
        el("strong", "", "NOT CURRENT · SolarWinds age " + ((d.feed && d.feed.mins) != null ? d.feed.mins + "m" : "—")),
        el("span", "", " " + ((d.feed && d.feed.why) || "Collector data is stale; green status suppressed until refreshed."))
      ]));
    }
    ST.root.appendChild(ST.fbBar);

    ST.root.appendChild(el("div", "svc-row", [
      el("div", "svc-row-hd", [el("strong", "", "Servers (" + nodes.length + ")"), el("span", "svc-sub-meta", "Click a tile for details")]),
      el("div", "svc-row-body", [renderTilesContainer(nodes, ST.shape, boardStale)])
    ]));

    var rows = nodes.map(function (n) {
      var est = nodeEffStatus(n, boardStale);
      var dur = fmtDur(n.mins_ago);
      var tr = el("tr", "svc-dt-row st-" + est, [
        el("td", "", [el("span", "svc-pill st-" + est, statusLabel(est, boardStale).toUpperCase())]),
        el("td", "svc-dt-name", n.name || ""),
        el("td", "", n.site || "??"),
        el("td", "svc-dt-mono", n.ip || "—"),
        el("td", "svc-dt-mono", (n.rt != null ? n.rt + " ms" : "—") + (n.loss != null ? " · " + n.loss + "%" : "")),
        el("td", "", (n.why || "—") + (dur ? " (" + dur + ")" : ""))
      ]);
      tr.addEventListener("click", function () { openNodeModal(n, tr); });
      return tr;
    });
    var tbl = el("table", "svc-dt-tbl", [
      el("thead", "", [el("tr", "", [
        el("th", "", "State"), el("th", "", "Server"), el("th", "", "Site"),
        el("th", "", "IP"), el("th", "", "RTT / Loss"), el("th", "", "Detail")
      ])]),
      el("tbody", "", rows.length ? rows : [el("tr", "", [el("td", "svc-empty-row", "No servers in this service.")])])
    ]);
    ST.root.appendChild(el("div", "svc-row svc-dt-wrap", [tbl]));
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

    var services = Array.isArray(d.services) ? d.services : [];
    var net = d.network || { id: "net", name: "Network equipment", source: "", counts: { total: 0 }, nodes: [] };
    for (var si = 0; si < services.length; si++) {
      var sn = services[si].nodes || [];
      for (var ni = 0; ni < sn.length; ni++) ST.nodeByKey[sn[ni].key] = sn[ni];
    }
    var nn = net.nodes || [];
    for (var nj = 0; nj < nn.length; nj++) ST.nodeByKey[nn[nj].key] = nn[nj];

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

    var hd = el("div", "svc-hd", [
      el("div", "svc-hd-left", [
        el("div", "svc-hd-title-row", [
          el("h2", "svc-title", (d.enclave ? d.enclave + " · " : "") + "Services"),
          el("span", "svc-sub-meta", services.length + " services · " + ((d.summary && d.summary.total) || 0) + " servers" + (netCnt ? " · " + netCnt + " network (collapsed)" : ""))
        ]),
        el("div", "svc-scope-note",
          sr.note || ("Mapped from " + (sr.service_from || "group:svc_*") + " & " + (sr.site_from || "group:loc_*") +
            ". Ignored: os_*. Hidden: MAPS-*. Click a tile for details; tick or Ctrl/Shift-click across services to share.")
        )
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

    if (boardStale) {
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
    var listWrap = el("div", "svc-rows");
    for (var i = 0; i < services.length; i++) {
      var svc = services[i];
      var lc = liveCounts[i];
      if (ST.filter === "problems" && !(lc.down || lc.warn || lc.stale)) continue;
      shownRows++;
      listWrap.appendChild(buildServiceRow(svc, boardStale, false));
    }
    if (shownRows === 0) {
      var emptyMsg = ST.filter === "problems"
        ? (notCurrent
            ? "Data not current — cannot confirm services are healthy."
            : (services.length ? "All monitored services are healthy." : "No services reported yet."))
        : "No services reported yet.";
      listWrap.appendChild(el("div", "svc-empty-row" + (notCurrent ? " is-stale" : ""), emptyMsg));
    }
    ST.root.appendChild(listWrap);

    if (net && ((net.nodes && net.nodes.length) || netCnt >= 0)) {
      var netWrap = el("div", "svc-net-wrap");
      netWrap.appendChild(buildServiceRow(net, boardStale, true));
      ST.root.appendChild(netWrap);
    }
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

  function render(api, stage, focusSvc) {
    ST.destroyed = false;
    ST.api = api || {};
    ST.stage = stage;
    ST.shape = readShapePref(ST.api, "square");
    if (focusSvc !== undefined) {
      ST.focusService = String(focusSvc || "");
    } else if (api && api.qs && typeof api.qs.get === "function" && api.qs.get("service")) {
      ST.focusService = String(api.qs.get("service"));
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
    _buildPictureCanvas: buildPictureCanvas
  };
})();
