/* 1.153.0 / 1.157.0: Operations VI & NetApp tabbed workspace
   Tabs: Overview (with v2+v3 Alert Workspace), VMware, NetApp, What breaks.
   Feeds: /portal/api/ops (live vCenter, ONTAP, SolarWinds & NetApp DB data) + /portal/api/ops/alerts.
   In-place keyed DOM refresh (45s), window.portalResponseJson for every fetch.
   Strict CSP: pure DOM/SVG APIs only (no HTML string injection, no inline style attributes). */
(function () {
  "use strict";

  var ROOT = document.getElementById("vi-netapp");
  if (!ROOT) return;

  var SRC = ROOT.getAttribute("data-src") || "/portal/api/ops";
  var ALERTS_SRC = ROOT.getAttribute("data-alerts-src") || "/portal/api/ops/alerts";
  var FB_SRC = ROOT.getAttribute("data-feedback-src") || "/portal/api/ops/feedback";
  var FB_LIST = ROOT.getAttribute("data-feedback-list") || "/portal/ops/feedback";
  var BASE = ROOT.getAttribute("data-base") || "/portal/";
  var ENCLAVE = ROOT.getAttribute("data-enclave") || "";
  var MAX_SNOOZE_DAYS = Math.max(1, Math.min(7, parseInt(ROOT.getAttribute("data-max-snooze-days") || "7", 10) || 7));
  var ONLY_TAB = (ROOT.getAttribute("data-only-tab") || "").trim().toLowerCase();
  var SVG_NS = "http://www.w3.org/2000/svg";
  var TABS = ["overview", "vmware", "netapp", "whatbreaks"];
  if (ONLY_TAB && TABS.indexOf(ONLY_TAB) < 0) ONLY_TAB = "";
  var QS = new URLSearchParams(window.location.search || "");
  var FREEZE = QS.get("freeze") === "1";

  var LS_TAB = "sa.vinetapp.tab";
  var LS_PIN_TILES = "sa.vinetapp.pin.tiles";
  var LS_PIN_TAB = "sa.vinetapp.pin.tab";

  function readLsJson(k, def) {
    try {
      var raw = localStorage.getItem(k);
      if (!raw) return def;
      var v = JSON.parse(raw);
      return v && typeof v === "object" ? v : def;
    } catch (e) { return def; }
  }
  function writeLs(k, v) {
    try { localStorage.setItem(k, typeof v === "string" ? v : JSON.stringify(v)); } catch (e) {}
  }

  function hashTab() {
    var h = String(window.location.hash || "").replace(/^#/, "").toLowerCase();
    return TABS.indexOf(h) >= 0 ? h : "";
  }

  function readPinnedTab() {
    try {
      var p = (localStorage.getItem(LS_PIN_TAB) || "").toLowerCase();
      return TABS.indexOf(p) >= 0 ? p : "";
    } catch (e) { return ""; }
  }

  function initialTab() {
    if (ONLY_TAB) return ONLY_TAB;
    var ht = hashTab();
    var pinned = readPinnedTab();
    if (pinned && (!ht || (history.state && history.state.opsTab === ht))) return pinned;
    if (ht) return ht;
    try {
      var saved = (localStorage.getItem(LS_TAB) || "").toLowerCase();
      if (TABS.indexOf(saved) >= 0) return saved;
    } catch (e) {}
    return "overview";
  }

  var ST = {
    data: null,
    err: "",
    tab: initialTab(),
    site: (QS.get("site") || "ALL").toUpperCase(),
    q: (QS.get("q") || "").trim(),
    paused: FREEZE,
    countdown: 45,
    tv: QS.get("tv") === "1",
    pinnedTab: readPinnedTab(),
    tilePinned: readLsJson(LS_PIN_TILES, {}),
    fbOpen: null,
    fbSent: {},
    openHosts: {},
    openHostsInit: false,
    openDs: {},
    showAllVols: false,
    perfMode: "lat",
    wbSel: null,
    alertDrawerKey: null,
    alertDrawerAutoInit: false,
    alertPicks: {},
    showSnoozed: false,
    alertModal: null,
    alertErr: "",
    alertBusy: false,
    hasRendered: false,
    fetching: false,
    reqSeq: 0,
    appliedSeq: 0,
    inflight: 0,
    siteResetNote: ""
  };

  if (ST.tv) document.documentElement.classList.add("vn-tv-mode");

  function csrfToken() {
    var m = document.querySelector('meta[name="portal-token"]');
    return m ? (m.getAttribute("content") || "") : "";
  }

  /* Every fetch response is decoded via the shared portal helper (window.portalResponseJson) */
  function readResponseJson(r) {
    if (typeof window.portalResponseJson === "function") {
      return window.portalResponseJson(r);
    }
    return r.text().then(function (txt) {
      if (!txt || !txt.trim()) {
        if (r.ok) return {};
        throw new Error("HTTP " + r.status);
      }
      return JSON.parse(txt);
    });
  }

  function el(tag, cls, kids, attrs) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (attrs) {
      var ks = Object.keys(attrs);
      for (var i = 0; i < ks.length; i++) {
        var k = ks[i];
        var v = attrs[k];
        if (v != null && v !== false) {
          if (k === "checked") { n.checked = !!v; }
          else if (k === "indeterminate") { n.indeterminate = !!v; }
          else if (k === "value" && (tag === "input" || tag === "select" || tag === "textarea")) { n.value = String(v); n.setAttribute("value", String(v)); }
          else { n.setAttribute(k, v === true ? "" : String(v)); }
        }
      }
    }
    var arr = Array.isArray(kids) ? kids : (kids == null ? [] : [kids]);
    for (var j = 0; j < arr.length; j++) {
      var c = arr[j];
      if (c == null || c === false) continue;
      n.appendChild(typeof c === "string" || typeof c === "number" ? document.createTextNode(String(c)) : c);
    }
    return n;
  }

  function svgEl(tag, attrs, kids) {
    var n = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      var ks = Object.keys(attrs);
      for (var i = 0; i < ks.length; i++) {
        if (attrs[ks[i]] != null) n.setAttribute(ks[i], String(attrs[ks[i]]));
      }
    }
    var arr = Array.isArray(kids) ? kids : (kids == null ? [] : [kids]);
    for (var j = 0; j < arr.length; j++) {
      var c = arr[j];
      if (c == null || c === false) continue;
      n.appendChild(typeof c === "string" || typeof c === "number" ? document.createTextNode(String(c)) : c);
    }
    return n;
  }

  /* ---- Keyed In-Place DOM Reconciler (preserves DOM identity, scroll, expanded rows, drawer, selection, focus) ---- */
  function flashSoft(node) {
    if (!node || node.nodeType !== 1) return;
    node.classList.remove("vn-soft");
    if (node._vnSoftTimer) clearTimeout(node._vnSoftTimer);
    void node.offsetWidth;
    node.classList.add("vn-soft");
    node._vnSoftTimer = setTimeout(function () {
      node.classList.remove("vn-soft");
      node._vnSoftTimer = 0;
    }, 2000);
  }

  function isPreservedAttr(node, name) {
    if (name === "open" && node.tagName === "DETAILS") return true;
    if (name.indexOf("data-probe") === 0 || name.indexOf("data-test") === 0 || name.indexOf("data-mark") === 0) return true;
    return false;
  }

  function syncAttributes(cur, next) {
    var curAttrs = cur.attributes;
    var nextAttrs = next.attributes;
    var i, a, name, val;
    for (i = curAttrs.length - 1; i >= 0; i--) {
      name = curAttrs[i].name;
      if (isPreservedAttr(cur, name)) continue;
      if (!next.hasAttribute(name)) {
        if (name === "class" && cur.classList.contains("vn-soft")) {
          cur.setAttribute("class", "vn-soft");
        } else {
          cur.removeAttribute(name);
        }
      }
    }
    for (i = 0; i < nextAttrs.length; i++) {
      a = nextAttrs[i];
      name = a.name;
      val = a.value;
      if (name === "class" && cur.classList.contains("vn-soft")) {
        var merged = val ? (val + " vn-soft") : "vn-soft";
        if (cur.getAttribute("class") !== merged) cur.setAttribute("class", merged);
      } else if (cur.getAttribute(name) !== val) {
        cur.setAttribute(name, val);
      }
    }
    if (cur.tagName === "INPUT") {
      if (cur.type === "checkbox" || cur.type === "radio") {
        if (cur.checked !== next.checked) cur.checked = next.checked;
        if (cur.indeterminate !== next.indeterminate) cur.indeterminate = next.indeterminate;
      } else if (cur !== document.activeElement && cur.value !== next.value && next.hasAttribute("value")) {
        cur.value = next.value;
      }
    } else if (cur.tagName === "SELECT" && cur !== document.activeElement && next.hasAttribute("value")) {
      if (cur.value !== next.value) cur.value = next.value;
    }
  }

  function patchNode(cur, next, highlight) {
    if (!cur || !next) return next;
    if (cur.nodeType === 3 && next.nodeType === 3) {
      if (cur.nodeValue !== next.nodeValue) {
        cur.nodeValue = next.nodeValue;
        if (highlight && cur.parentElement && cur.parentElement.hasAttribute("data-vn-flash")) {
          flashSoft(cur.parentElement);
        }
      }
      return cur;
    }
    if (cur.nodeType !== 1 || next.nodeType !== 1 || cur.tagName !== next.tagName || cur.namespaceURI !== next.namespaceURI) {
      return next;
    }
    syncAttributes(cur, next);
    patchChildrenByKey(cur, next, highlight);
    return cur;
  }

  function isValidOpsModel(doc) {
    return !!(
      doc && typeof doc === "object" && !Array.isArray(doc) &&
      doc.model_version === 1 &&
      typeof doc.now === "number" &&
      doc.summary && typeof doc.summary === "object" &&
      doc.alerts && typeof doc.alerts === "object" && Array.isArray(doc.alerts.items) &&
      Array.isArray(doc.vcenters) &&
      Array.isArray(doc.datastores) &&
      doc.netapp && typeof doc.netapp === "object"
    );
  }

  function patchChildrenByKey(curParent, nextParent, highlight) {
    var activeEl = document.activeElement;
    var keepFocus = (activeEl && activeEl !== document.body && curParent.contains(activeEl)) ? activeEl : null;
    var selStart = null, selEnd = null;
    if (keepFocus && (keepFocus.tagName === "INPUT" || keepFocus.tagName === "TEXTAREA")) {
      try {
        selStart = keepFocus.selectionStart;
        selEnd = keepFocus.selectionEnd;
      } catch (e) {}
    }
    var existingKeyed = {};
    var i, ch, key;
    for (i = 0; i < curParent.childNodes.length; i++) {
      ch = curParent.childNodes[i];
      if (ch.nodeType === 1) {
        key = ch.getAttribute("data-vn-key");
        if (key) existingKeyed[key] = ch;
      }
    }
    var desired = Array.prototype.slice.call(nextParent.childNodes);
    for (i = 0; i < desired.length; i++) {
      var nChild = desired[i];
      var curAtPos = curParent.childNodes[i] || null;
      var nKey = (nChild.nodeType === 1) ? nChild.getAttribute("data-vn-key") : null;
      if (nKey && existingKeyed[nKey]) {
        var matched = existingKeyed[nKey];
        delete existingKeyed[nKey];
        var patched = patchNode(matched, nChild, highlight);
        if (patched !== matched) {
          if (curAtPos === matched) {
            curParent.replaceChild(patched, matched);
          } else {
            if (matched.parentNode === curParent) curParent.removeChild(matched);
            curParent.insertBefore(patched, curAtPos);
          }
        } else if (curAtPos !== matched) {
          curParent.insertBefore(matched, curAtPos);
        }
      } else if (!nKey && curAtPos && !(curAtPos.nodeType === 1 && curAtPos.hasAttribute("data-vn-key")) &&
                 curAtPos.nodeType === nChild.nodeType &&
                 (curAtPos.nodeType === 3 || (curAtPos.tagName === nChild.tagName && curAtPos.namespaceURI === nChild.namespaceURI))) {
        patchNode(curAtPos, nChild, highlight);
      } else {
        curParent.insertBefore(nChild, curAtPos);
      }
    }
    while (curParent.childNodes.length > desired.length) {
      curParent.removeChild(curParent.lastChild);
    }
    if (keepFocus && keepFocus.isConnected && curParent.contains(keepFocus) && document.activeElement !== keepFocus) {
      try {
        keepFocus.focus({preventScroll: true});
        if (selStart != null && selEnd != null && typeof keepFocus.setSelectionRange === "function") {
          keepFocus.setSelectionRange(selStart, selEnd);
        }
      } catch (e) {
        try { keepFocus.focus(); } catch (e2) {}
      }
    }
  }

  function chip(cls, text, attrs) {
    return el("span", "vn-chip" + (cls ? " " + cls : ""), text, attrs);
  }

  function sub2(text) {
    return el("span", "vn-sub2", text);
  }

  function fmtRemaining(sec) {
    var s = Math.max(0, Math.floor(Number(sec) || 0));
    if (s <= 0) return "0m";
    if (s < 60) return s + "s";
    var m = Math.floor(s / 60);
    if (m < 60) return m + "m";
    if (m < 1440) {
      var h = Math.floor(m / 60);
      var rm = m % 60;
      return rm ? (h + "h " + rm + "m") : (h + "h");
    }
    var d = Math.floor(m / 1440);
    var rh = Math.floor((m % 1440) / 60);
    return rh ? (d + "d " + rh + "h") : (d + "d");
  }

  var toastEl = null, toastTimer = 0;
  function showToast(msg) {
    if (!toastEl) {
      toastEl = el("div", "vn-toast", "", {role: "status", "aria-live": "polite", hidden: true});
      document.body.appendChild(toastEl);
    }
    toastEl.textContent = msg;
    toastEl.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toastEl.hidden = true; }, 3200);
  }

  function allHosts() {
    var out = [];
    var vcs = (ST.data && ST.data.vcenters) || [];
    for (var i = 0; i < vcs.length; i++) {
      var cls = vcs[i].clusters || [];
      for (var j = 0; j < cls.length; j++) {
        var hs = cls[j].hosts || [];
        for (var k = 0; k < hs.length; k++) out.push(hs[k]);
      }
    }
    return out;
  }

  function allAlertsList() {
    var al = (ST.data && ST.data.alerts) || {};
    if (Array.isArray(al.items)) return al.items;
    return [].concat(al.p1 || [], al.p2 || [], al.p3 || []);
  }

  function canActAlerts() {
    return !!(ST.data && ST.data.me && ST.data.me.can_act_alerts);
  }

  function expandHref() {
    var na = (ST.data && ST.data.netapp) || {};
    return na.expand_url || BASE;
  }

  function expandLabel() {
    var na = (ST.data && ST.data.netapp) || {};
    return na.expand_label || "Expand: run NetApp - expand volume";
  }

  function makeExpandLink(keySuffix) {
    return el("a", "vn-btn sm vn-expand-link", expandLabel(), {
      href: expandHref(),
      "data-expand-link": "1",
      "data-vn-key": "expand-link:" + keySuffix,
      title: "Open the NetApp volume expand template page (no prefill)"
    });
  }

  function matchesSiteOnly(obj) {
    if (!ST.site || ST.site === "ALL") return true;
    var s = obj && obj.site ? String(obj.site).toUpperCase() : "";
    return !s || s === "VI" || s === ST.site;
  }

  function matchesFilter(obj, extraHay) {
    if (!matchesSiteOnly(obj)) return false;
    var q = ST.q.toLowerCase();
    if (!q) return true;
    var hay = "";
    try { hay = JSON.stringify(obj).toLowerCase(); } catch (e) {}
    if (extraHay) hay += " " + String(extraHay).toLowerCase();
    return hay.indexOf(q) >= 0;
  }

  /* SVG Radial Arc Gauge with explicit Warn/Crit limit ticks */
  function gaugeSvg(val, warn, crit, label, isMaint, isDown) {
    var has = typeof val === "number" && isFinite(val) && !isDown;
    var pct = has ? Math.max(0, Math.min(1, val / 100)) : 0;
    var wP = Math.max(0, Math.min(1, warn / 100));
    var cP = Math.max(0, Math.min(1, crit / 100));
    var r = 30, cx = 40, cy = 38, sA = -210, span = 240;
    function pt(f, rad) {
      var a = (sA + span * f) * Math.PI / 180;
      return [cx + rad * Math.cos(a), cy + rad * Math.sin(a)];
    }
    function arc(f1, f2) {
      var p1 = pt(f1, r), p2 = pt(f2, r);
      var lg = span * (f2 - f1) > 180 ? 1 : 0;
      return "M " + p1[0].toFixed(1) + " " + p1[1].toFixed(1) + " A " + r + " " + r + " 0 " + lg + " 1 " + p2[0].toFixed(1) + " " + p2[1].toFixed(1);
    }
    var sevCls = isMaint ? "maint" : isDown ? "crit" : !has ? "maint" : (val >= crit) ? "crit" : (val >= warn) ? "warn" : "ok";
    var wi = pt(wP, r - 5), wo = pt(wP, r + 4);
    var ci = pt(cP, r - 5), co = pt(cP, r + 4);
    var txt = isDown ? "DOWN" : !has ? "—" : (Math.round(val) + "%");
    var limTxt = "lim " + Math.round(warn) + "/" + Math.round(crit) + "%";
    var kids = [svgEl("path", {d: arc(0, 1), class: "vn-svg-track"})];
    if (pct > 0.01) kids.push(svgEl("path", {d: arc(0, pct), class: "vn-svg-arc " + sevCls}));
    kids.push(
      svgEl("line", {x1: wi[0].toFixed(1), y1: wi[1].toFixed(1), x2: wo[0].toFixed(1), y2: wo[1].toFixed(1), class: "vn-svg-tick-w"}),
      svgEl("line", {x1: ci[0].toFixed(1), y1: ci[1].toFixed(1), x2: co[0].toFixed(1), y2: co[1].toFixed(1), class: "vn-svg-tick-c"}),
      svgEl("text", {x: "40", y: "39", "text-anchor": "middle", "font-size": isDown ? "10.5" : "13", class: "vn-svg-val" + (isDown ? " crit" : (isMaint || !has) ? " maint" : "")}, txt),
      svgEl("text", {x: "40", y: "53", "text-anchor": "middle", "font-size": "8", class: "vn-svg-lim"}, limTxt)
    );
    return el("div", "vn-gbox", [
      svgEl("svg", {viewBox: "0 0 80 60", role: "img", "aria-label": label + " " + txt + " (" + limTxt + ")"}, kids),
      el("span", "vn-glbl", label)
    ], {"data-vn-key": "gauge:" + label});
  }

  /* SVG Trend Sparkline with dashed limit reference line & real sample window label */
  function sparkBox(arr, warn, clsLine, label, winLabel) {
    var vals = Array.isArray(arr) && arr.length ? arr : [];
    var wy = (20 - (Math.min(100, Math.max(0, warn)) / 100) * 18).toFixed(1);
    var kids = [svgEl("line", {x1: "0", y1: wy, x2: "100", y2: wy, class: "vn-spark-lim"})];
    if (vals.length >= 2) {
      var pts = vals.map(function (v, i) {
        var x = (i / (vals.length - 1)) * 100;
        var y = 20 - (Math.min(100, Math.max(0, Number(v) || 0)) / 100) * 18;
        return x.toFixed(1) + "," + y.toFixed(1);
      }).join(" ");
      kids.push(svgEl("polyline", {points: pts, class: clsLine}));
    }
    var wTxt = winLabel || "current";
    return el("div", "vn-spark-box", [
      svgEl("svg", {viewBox: "0 0 100 22", preserveAspectRatio: "none", role: "img", "aria-label": label + " " + wTxt + " trend, limit " + warn + "%"}, kids),
      el("div", "vn-spark-lbl", [el("span", "", label + " · " + wTxt), el("span", "", "lim " + Math.round(warn) + "%")])
    ], {"data-vn-key": "spark:" + label});
  }

  /* SVG Limit Bar (100% CSP-safe, zero inline CSS; unknown stays grey "Unknown", never 0% / green) */
  function meterBox(pct, warn, crit, sev, legendRight) {
    var has = typeof pct === "number" && isFinite(pct);
    var p = has ? Math.max(0, Math.min(100, pct)) : 0;
    var w = Math.max(0, Math.min(100, warn));
    var c = Math.max(0, Math.min(100, crit));
    var effSev = has ? (sev || "ok") : "unknown";
    var kids = [svgEl("rect", {x: "0", y: "2", width: "100", height: "8", rx: "2", class: "vn-meter-bg"})];
    if (has && p > 0) {
      kids.push(svgEl("rect", {x: "0", y: "2", width: p.toFixed(1), height: "8", rx: "2", class: "vn-meter-fill " + effSev}));
    }
    kids.push(
      svgEl("line", {x1: w.toFixed(1), y1: "0", x2: w.toFixed(1), y2: "12", class: "vn-meter-mw"}),
      svgEl("line", {x1: c.toFixed(1), y1: "0", x2: c.toFixed(1), y2: "12", class: "vn-meter-mc"})
    );
    var pctTxt = has ? p.toFixed(1) + "%" : "Unknown";
    var limTxt = legendRight || ("lim " + Math.round(warn) + "/" + Math.round(crit) + "%");
    return el("div", "vn-meter-wrap" + (has ? "" : " is-unknown"), [
      svgEl("svg", {viewBox: "0 0 100 12", preserveAspectRatio: "none", class: "vn-meter-svg", role: "img", "aria-label": pctTxt + " (" + limTxt + ")"}, kids),
      el("div", "vn-meter-legend", [
        el("span", has ? "" : "vn-unk-txt", pctTxt, {"data-vn-flash": "1"}),
        el("span", "", limTxt)
      ])
    ]);
  }

  /* Feedback Bar (Useful / Wrong / Noisy -> POST /portal/api/ops/feedback, delegated) */
  function fbControl(itemId, itemType, title, light) {
    var me = (ST.data && ST.data.me) || {};
    if (me.can_feedback === false) return null;
    var sent = ST.fbSent[itemId] || "";
    var isOpen = ST.fbOpen && ST.fbOpen.id === itemId;
    var bar = el("div", "vn-fb-bar" + (light ? " light" : ""), [
      ["useful", "Useful"], ["wrong", "Wrong"], ["noisy", "Noisy"]
    ].map(function (pair) {
      var active = (isOpen && ST.fbOpen.rating === pair[0]) || (!isOpen && sent === pair[0]);
      return el("button", "vn-fb-btn", pair[1], {
        type: "button",
        "aria-pressed": active ? "true" : "false",
        "data-act": "fb-open",
        "data-fb-id": itemId,
        "data-fb-type": itemType,
        "data-fb-title": title,
        "data-fb-rating": pair[0],
        title: "Mark " + title + " as " + pair[0]
      });
    }));
    var kids = [bar];
    if (isOpen) {
      kids.push(el("div", "vn-fb-pop", [
        el("input", "", null, {
          type: "text", id: "vn-fb-comment",
          placeholder: "Optional note (" + ST.fbOpen.rating + ")…",
          "aria-label": "Feedback comment", maxlength: "500"
        }),
        el("button", "vn-btn sm pri", "Send", {type: "button", "data-act": "fb-send", title: "Submit feedback"}),
        el("button", "vn-btn sm", "Cancel", {type: "button", "data-act": "fb-cancel", title: "Cancel feedback"})
      ], {"data-vn-key": "fb-pop:" + itemId}));
    }
    return el("div", "vn-fb-wrap", kids, {"data-vn-key": "fb:" + itemId});
  }

  function submitFeedback(fb, comment) {
    fetch(FB_SRC, {
      method: "POST",
      credentials: "same-origin",
      headers: {"Content-Type": "application/json", "X-Portal-Token": csrfToken()},
      body: JSON.stringify({
        item_id: fb.id,
        item_type: fb.itemType,
        item_title: fb.title,
        rating: fb.rating,
        comment: comment,
        layout: ST.tab
      })
    }).then(function (r) {
      return readResponseJson(r).then(function (d) { return {ok: r.ok, d: d}; });
    }).then(function (res) {
      if (res.ok) {
        ST.fbSent[fb.id] = fb.rating;
        ST.fbOpen = null;
        showToast("Feedback saved (" + fb.rating + ") for " + fb.title);
        renderContent(false);
      } else {
        showToast((res.d && res.d.error) || "Could not save feedback");
      }
    }).catch(function (err) {
      showToast((err && err.message) || "Network error saving feedback");
    });
  }

  /* ---- Alert Acknowledge / Snooze / Undo POST (/portal/api/ops/alerts) ---- */
  function submitAlertAction(action, keys, opts) {
    if (!canActAlerts() || !keys || !keys.length || ST.alertBusy) return;
    opts = opts || {};
    var items;
    if (Array.isArray(opts.items) && opts.items.length) {
      items = opts.items.map(function (it) {
        return {key: it.key, sev: it.sev || "", title: it.title || it.key};
      });
    } else {
      var byKey = {};
      allAlertsList().forEach(function (a) { byKey[a.key] = a; });
      items = keys.map(function (k) {
        var a = byKey[k];
        return {key: k, sev: a ? a.pri : "", title: a ? a.title : k};
      });
    }
    var payload = {action: action, items: items};
    if (opts.note) payload.note = String(opts.note).trim();
    if (action === "snooze") payload.minutes = Number(opts.minutes);

    ST.alertBusy = true;
    ST.alertErr = "";
    renderAlertModal();

    fetch(ALERTS_SRC, {
      method: "POST",
      credentials: "same-origin",
      headers: {"Content-Type": "application/json", "X-Portal-Token": csrfToken()},
      body: JSON.stringify(payload)
    }).then(function (r) {
      return readResponseJson(r).then(function (d) { return {ok: r.ok, status: r.status, d: d}; });
    }).then(function (res) {
      ST.alertBusy = false;
      if (res.ok) {
        ST.alertModal = null;
        ST.alertErr = "";
        if (opts.clearPicks) ST.alertPicks = {};
        var verb = action === "ack" ? "Acknowledged" : action === "snooze" ? "Snoozed" : "Undone";
        showToast(verb + " " + items.length + " alert" + (items.length === 1 ? "" : "s"));
        renderAlertModal();
        fetchData(false);
      } else {
        var msg = (res.d && res.d.error) || (
          res.status === 409 ? "alert changed - reload" :
          res.status === 403 ? "Not permitted: Run or Admin role required." :
          "Not saved - check again."
        );
        ST.alertErr = msg;
        ST.alertModal = null;
        renderAlertModal();
        showToast(msg);
        fetchData(false);
      }
    }).catch(function () {
      ST.alertBusy = false;
      ST.alertErr = "Not saved - check again.";
      ST.alertModal = null;
      renderAlertModal();
      showToast("Not saved - check again.");
      fetchData(false);
    });
  }

  function openAlertModal(mode, keys, clearPicks) {
    if (!canActAlerts() || !keys || !keys.length) return;
    var byKey = {};
    allAlertsList().forEach(function (a) { byKey[a.key] = a; });
    var first = byKey[keys[0]];
    var label = keys.length === 1 ? ((first && first.title) || keys[0]) : (keys.length + " selected alerts");
    var snapItems = keys.map(function (k) {
      var a = byKey[k];
      return {key: k, sev: a ? a.pri : "", title: a ? a.title : k};
    });
    ST.alertModal = {
      mode: mode,
      keys: keys.slice(),
      items: snapItems,
      label: label,
      clearPicks: !!clearPicks
    };
    renderAlertModal();
    var focusId = mode === "snooze" ? "vn-aw-duration" : "vn-aw-note";
    var target = document.getElementById(focusId);
    if (target) target.focus();
  }

  function closeAlertModal() {
    if (!ST.alertModal) return;
    ST.alertModal = null;
    renderAlertModal();
  }

  function renderAlertModal() {
    if (!UI.modalHost) return;
    var m = ST.alertModal;
    if (!m) {
      UI.modalHost.hidden = true;
      return;
    }
    var isSnooze = m.mode === "snooze";
    var maxDays = (ST.data && ST.data.me && ST.data.me.max_snooze_days) || MAX_SNOOZE_DAYS;
    var maxMins = maxDays * 1440;
    var titleTxt = (isSnooze ? "Snooze " : "Acknowledge ") + (m.keys.length === 1 ? "alert" : (m.keys.length + " alerts"));

    var formKids = [
      el("div", "vn-modal-hd", [
        el("h3", "", titleTxt, {id: "vn-aw-pop-title"}),
        el("button", "vn-btn sm", "×", {type: "button", "data-act": "modal-cancel", "aria-label": "Close dialog", title: "Close dialog"})
      ]),
      el("div", "vn-modal-bd", [
        el("div", "vn-aw-pop-sub", m.label),
        isSnooze ? el("div", "vn-aw-field", [
          el("label", "", "Snooze duration", {"for": "vn-aw-duration"}),
          el("select", "vn-aw-input", [
            el("option", "", "15 minutes", {value: "15"}),
            el("option", "", "30 minutes", {value: "30"}),
            el("option", "", "60 minutes (1 hour)", {value: "60"}),
            el("option", "", "240 minutes (4 hours)", {value: "240"}),
            el("option", "", "Custom minutes (max " + maxDays + " days)", {value: "custom"})
          ], {id: "vn-aw-duration", name: "duration", "aria-label": "Snooze duration"})
        ]) : null,
        isSnooze ? el("div", "vn-aw-field vn-hidden", [
          el("label", "", "Custom minutes (1 – " + maxMins + ")", {"for": "vn-aw-custom-mins"}),
          el("input", "vn-aw-input", null, {
            id: "vn-aw-custom-mins", name: "custom_minutes", type: "number",
            min: "1", max: String(maxMins), step: "1", value: "90", disabled: true,
            "aria-label": "Custom snooze minutes"
          })
        ], {id: "vn-aw-custom-wrap"}) : null,
        el("div", "vn-aw-field", [
          el("label", "", "Note (optional)", {"for": "vn-aw-note"}),
          el("input", "vn-aw-input", null, {
            id: "vn-aw-note", name: "note", type: "text", maxlength: "300",
            placeholder: isSnooze ? "e.g. Waiting for scheduled maintenance…" : "e.g. Checking management interface…",
            "aria-label": "Optional note"
          })
        ]),
        el("div", "vn-aw-pop-hint", isSnooze
          ? ("Hidden from the default list until expiry (max " + maxDays + " days) or if severity worsens.")
          : "Stays visible and greyed out in the list; excluded from P1/P2 counts and tile colour; re-opens if severity worsens."),
        el("div", "vn-aw-pop-acts", [
          el("button", "vn-btn", "Cancel", {type: "button", "data-act": "modal-cancel", title: "Cancel"}),
          el("button", "vn-btn pri", ST.alertBusy ? "Saving…" : (isSnooze ? "Snooze" : "Acknowledge"), {
            type: "submit", disabled: ST.alertBusy ? true : false,
            title: isSnooze ? "Confirm snooze" : "Confirm acknowledge"
          })
        ])
      ])
    ];

    var form = el("form", "vn-modal vn-aw-pop", formKids, {
      id: "vn-aw-pop-form", "data-vn-key": "modal:" + m.mode + ":" + m.keys.join(",")
    });
    UI.modalHost.replaceChildren(form);
    UI.modalHost.hidden = false;
  }

  /* Tab Switching (URL hash + localStorage remembered) */
  function switchTab(tab, updateHash) {
    if (ONLY_TAB) tab = ONLY_TAB;
    else if (TABS.indexOf(tab) < 0) tab = "overview";
    ST.tab = tab;
    if (!ONLY_TAB) writeLs(LS_TAB, tab);
    if (!ONLY_TAB && updateHash !== false) {
      try {
        var url = window.location.pathname + window.location.search + "#" + tab;
        window.history.replaceState({opsTab: tab}, "", url);
      } catch (e) {
        window.location.hash = tab;
      }
    }
    renderShellState(false);
    renderContent(false);
  }

  function selectWhatBreaks(kind, id) {
    ST.wbSel = {kind: kind, id: id};
    if (ST.tab !== "whatbreaks") switchTab("whatbreaks");
    else renderContent(false);
  }

  /* Build Persistent Shell Once (delegated listeners keep every DOM node alive across refreshes) */
  var UI = {};
  function mountShell() {
    ROOT.replaceChildren();
    var titleEl = el("h1", "", ONLY_TAB === "netapp" ? "NetApp Storage" : "VI & NetApp Operations");
    var subEl = el("div", "vn-subtitle", (ONLY_TAB === "netapp" ? "NetApp ONTAP Report Database" : "VMware vSphere & NetApp ONTAP") + (ENCLAVE ? " · " + ENCLAVE : ""));
    var titleGrp = el("div", "vn-title-grp", [titleEl, subEl]);

    var searchInp = el("input", "", null, {
      type: "search", id: "vn-global-q", value: ST.q,
      placeholder: "Search host, VM, datastore, volume, aggregate…",
      "aria-label": "Search hosts, VMs, datastores, volumes, aggregates"
    });
    var searchClr = el("button", "vn-search-clr" + (ST.q ? "" : " vn-hidden"), "×", {type: "button", "aria-label": "Clear search", title: "Clear search"});
    searchInp.addEventListener("input", function () {
      ST.q = searchInp.value.trim();
      if (ST.tab !== "whatbreaks") ST.wbSel = null;
      searchClr.classList.toggle("vn-hidden", !ST.q);
      renderContent(false);
    });
    searchClr.addEventListener("click", function () {
      ST.q = "";
      searchInp.value = "";
      searchClr.classList.add("vn-hidden");
      renderContent(false);
      searchInp.focus();
    });
    var searchBox = el("div", "vn-search", [el("span", "vn-search-ico", "⌕", {"aria-hidden": "true"}), searchInp, searchClr]);

    var siteSeg = el("div", "vn-seg vn-hidden", null, {role: "group", "aria-label": "Site filter", id: "vn-site-filter"});
    var roChip = el("span", "vn-chip maint", "Read-only", {title: "portal_ops_actions is off; no maintenance or unmanage launch buttons"});
    var pulseDot = el("span", "vn-pulse" + (ST.paused ? " paused" : ""), "", {"aria-hidden": "true"});
    var refreshTxt = el("span", "", ST.paused ? "Auto-refresh PAUSED" : ("Auto-refresh " + ST.countdown + "s"));
    var refreshChip = el("span", "vn-chip auto", [pulseDot, refreshTxt], {title: "In-place background refresh every 45 seconds"});

    var pauseBtn = el("button", "vn-btn sm", ST.paused ? "▶ Resume" : "❚❚ Pause", {
      type: "button", "aria-pressed": ST.paused ? "true" : "false", title: "Pause or resume automatic refresh"
    });
    pauseBtn.addEventListener("click", function () {
      ST.paused = !ST.paused;
      renderShellState(false);
    });
    var nowBtn = el("button", "vn-btn sm", "↻ Now", {type: "button", id: "vn-now-btn", title: "Refresh live feeds in place now"});
    nowBtn.addEventListener("click", function () {
      ST.countdown = 45;
      fetchData(true);
    });
    var tvBtn = el("button", "vn-btn sm", ST.tv ? "■ Exit TV" : "▣ TV Mode", {
      type: "button", "aria-pressed": ST.tv ? "true" : "false", title: "Toggle TV wall display mode"
    });
    tvBtn.addEventListener("click", function () {
      ST.tv = !ST.tv;
      document.documentElement.classList.toggle("vn-tv-mode", ST.tv);
      renderShellState(false);
      showToast(ST.tv ? "TV Wall Mode ON" : "TV Wall Mode OFF");
    });
    var clockChip = el("span", "vn-chip vn-mono", "", {id: "vn-clock", title: "Current dashboard clock"});
    var fbLink = el("a", "vn-btn sm vn-hide-tv vn-hidden", "Feedback log", {href: FB_LIST, title: "View submitted feedback log"});

    var cmdRight = el("div", "vn-cmd-right", [siteSeg, roChip, refreshChip, pauseBtn, nowBtn, tvBtn, fbLink, clockChip]);
    var cmdBar = el("section", "vn-cmdbar", [titleGrp, searchBox, cmdRight], {"aria-label": "VI and NetApp command controls"});

    /* Tabs Bar + Per-Source Freshness */
    var tabsList = el("div", "vn-tabs-list", null, {role: "tablist", id: "vn-tabs"});
    var tabDefs = [
      ["overview", "⊞ Overview"],
      ["vmware", "🖥 VMware"],
      ["netapp", "💾 NetApp"],
      ["whatbreaks", "⚡ What breaks"]
    ];
    var visibleTabs = ONLY_TAB ? tabDefs.filter(function (td) { return td[0] === ONLY_TAB; }) : tabDefs;
    var tabBtns = {};
    visibleTabs.forEach(function (td) {
      var b = el("button", "vn-tab-btn", [el("span", "", td[1], {"data-vn-key": "tab-lbl:" + td[0]})], {
        type: "button", role: "tab", "data-tab": td[0],
        "aria-selected": ST.tab === td[0] ? "true" : "false",
        title: "Open " + td[1].replace(/^[^\s]+\s*/, "") + " tab"
      });
      b.addEventListener("click", function () { switchTab(td[0]); });
      tabBtns[td[0]] = b;
      tabsList.appendChild(b);
    });

    var freshDots = el("div", "vn-fresh-bar", null, {id: "vn-feeds", title: "Live collector freshness per data source"});
    var isCurPinned0 = ST.pinnedTab === ST.tab;
    var pinTabBtn = el("button", "vn-btn sm" + (ONLY_TAB ? " vn-hidden" : ""), isCurPinned0 ? "◆ Tab Pinned" : "◇ Pin Tab", {
      type: "button", "aria-pressed": isCurPinned0 ? "true" : "false", title: "Pin current tab as default"
    });
    pinTabBtn.addEventListener("click", function () {
      if (ST.pinnedTab === ST.tab) {
        ST.pinnedTab = "";
        writeLs(LS_PIN_TAB, "");
        showToast("Tab unpinned");
      } else {
        ST.pinnedTab = ST.tab;
        writeLs(LS_PIN_TAB, ST.tab);
        showToast("Pinned " + ST.tab + " tab");
      }
      renderShellState(false);
    });
    var freshRight = el("div", "vn-fresh-bar", [freshDots, pinTabBtn]);
    var tabsBar = el("section", "vn-tabs-bar", [tabsList, freshRight], {"aria-label": "Dashboard sections"});

    var searchBanner = el("div", "vn-wb-summary vn-hidden", null, {id: "vn-search-banner"});
    var bodyHost = el("div", "vn-stack", null, {id: "vn-body"});
    var modalHost = el("div", "vn-modal-bg", null, {
      id: "vn-alert-modal", role: "dialog", "aria-modal": "true",
      "aria-labelledby": "vn-aw-pop-title", hidden: true
    });

    /* Delegated interactions on ROOT & modalHost (survive in-place DOM patching) */
    siteSeg.addEventListener("click", function (ev) {
      var btn = ev.target.closest("button[data-site]");
      if (!btn) return;
      ST.site = btn.getAttribute("data-site") || "ALL";
      ST.siteResetNote = "";
      renderShellState(false);
      renderContent(false);
    });

    searchBanner.addEventListener("click", function (ev) {
      if (!ev.target.closest('[data-act="clear-search"]')) return;
      ST.q = "";
      UI.searchInp.value = "";
      UI.searchClr.classList.add("vn-hidden");
      renderContent(false);
    });

    bodyHost.addEventListener("click", function (ev) {
      var target = ev.target;
      var actEl = target.closest("[data-act]");
      if (actEl) {
        var act = actEl.getAttribute("data-act");
        if (act === "retry-fetch") { fetchData(true); return; }
        if (act === "goto-tab") {
          var t = actEl.getAttribute("data-goto-tab");
          if (t && t !== ST.tab) switchTab(t);
          return;
        }
        if (act === "pin-tile") {
          ev.stopPropagation();
          var tid = actEl.getAttribute("data-tile-id");
          if (tid) {
            ST.tilePinned[tid] = !ST.tilePinned[tid];
            writeLs(LS_PIN_TILES, ST.tilePinned);
            showToast(ST.tilePinned[tid] ? "Tile pinned" : "Tile unpinned");
            renderContent(false);
          }
          return;
        }
        if (act === "fb-open") {
          ev.stopPropagation();
          ST.fbOpen = {
            id: actEl.getAttribute("data-fb-id"),
            itemType: actEl.getAttribute("data-fb-type"),
            title: actEl.getAttribute("data-fb-title"),
            rating: actEl.getAttribute("data-fb-rating")
          };
          renderContent(false);
          return;
        }
        if (act === "fb-send") {
          ev.stopPropagation();
          var fbInp = document.getElementById("vn-fb-comment");
          if (ST.fbOpen) submitFeedback(ST.fbOpen, fbInp ? fbInp.value.trim() : "");
          return;
        }
        if (act === "fb-cancel") {
          ev.stopPropagation();
          ST.fbOpen = null;
          renderContent(false);
          return;
        }
        if (act === "toggle-snoozed") {
          ST.showSnoozed = !ST.showSnoozed;
          renderContent(false);
          return;
        }
        if (act === "dismiss-alert-err") {
          ST.alertErr = "";
          renderContent(false);
          return;
        }
        if (act === "dismiss-site-reset") {
          ST.siteResetNote = "";
          renderContent(false);
          return;
        }
        if (act === "inspect-alert") {
          ev.stopPropagation();
          var ak = actEl.getAttribute("data-alert-key");
          if (ak) {
            ST.alertDrawerKey = ak;
            renderContent(false);
          }
          return;
        }
        if (act === "close-drawer") {
          ST.alertDrawerKey = null;
          renderContent(false);
          return;
        }
        if (act === "alert-jump") {
          var jTab = actEl.getAttribute("data-jump-tab");
          var jDs = actEl.getAttribute("data-jump-ds");
          var jHost = actEl.getAttribute("data-jump-host");
          if (jDs && jTab === "whatbreaks") selectWhatBreaks("ds", jDs);
          else {
            if (jHost && jTab === "vmware") ST.openHosts[jHost] = true;
            if (jTab) switchTab(jTab);
          }
          return;
        }
        if (act === "alert-ack" || act === "alert-snooze" || act === "alert-undo") {
          ev.stopPropagation();
          if (!canActAlerts()) return;
          var tgt = actEl.getAttribute("data-target");
          var keys = tgt === "bulk" ? Object.keys(ST.alertPicks).filter(function (k) { return !!ST.alertPicks[k]; }) : [tgt];
          keys = keys.filter(Boolean);
          if (!keys.length) return;
          var byK = {};
          allAlertsList().forEach(function (a) { byK[a.key] = a; });
          if (act === "alert-undo") {
            var undoKeys = keys.filter(function (k) { return byK[k] && byK[k].handled; });
            if (!undoKeys.length) undoKeys = keys;
            submitAlertAction("undo", undoKeys, {clearPicks: tgt === "bulk"});
          } else {
            var openKeys = keys.filter(function (k) { return !byK[k] || !byK[k].handled; });
            if (!openKeys.length) openKeys = keys;
            openAlertModal(act === "alert-ack" ? "ack" : "snooze", openKeys, tgt === "bulk");
          }
          return;
        }
        if (act === "wb") {
          var wk = actEl.getAttribute("data-wb-kind");
          var wi = actEl.getAttribute("data-wb-id");
          if (wk && wi) selectWhatBreaks(wk, wi);
          return;
        }
        if (act === "toggle-all-hosts") {
          var hs = allHosts().filter(function (h) { return matchesFilter(h); });
          var anyOpen = hs.some(function (h) { return !!ST.openHosts[h.id]; });
          hs.forEach(function (h) { ST.openHosts[h.id] = !anyOpen; });
          renderContent(false);
          return;
        }
        if (act === "toggle-host") {
          var hid = actEl.getAttribute("data-host-id");
          if (hid) { ST.openHosts[hid] = !ST.openHosts[hid]; renderContent(false); }
          return;
        }
        if (act === "toggle-ds") {
          var dsk = actEl.getAttribute("data-ds-key");
          if (dsk) { ST.openDs[dsk] = !ST.openDs[dsk]; renderContent(false); }
          return;
        }
        if (act === "toggle-all-vols") {
          ST.showAllVols = !ST.showAllVols;
          renderContent(false);
          return;
        }
        if (act === "perf-mode") {
          var pm = actEl.getAttribute("data-perf-mode");
          if (pm) { ST.perfMode = pm; renderContent(false); }
          return;
        }
      }
      if (target.closest(".vn-fb-wrap") || target.closest("input") || target.closest("button") || target.closest("a")) return;
      var awRow = target.closest(".vn-aw-row[data-alert-key]");
      if (awRow) {
        ST.alertDrawerKey = awRow.getAttribute("data-alert-key");
        renderContent(false);
        return;
      }
      var tile = target.closest(".vn-tile[data-goto-tab]");
      if (tile) {
        var tt = tile.getAttribute("data-goto-tab");
        if (tt && tt !== ST.tab) switchTab(tt);
      }
    });

    bodyHost.addEventListener("change", function (ev) {
      var t = ev.target;
      if (!t) return;
      if (t.classList && t.classList.contains("vn-aw-all")) {
        var visKeys = (t.getAttribute("data-visible-keys") || "").split("\n").filter(Boolean);
        if (t.checked) {
          visKeys.forEach(function (k) { ST.alertPicks[k] = true; });
        } else {
          visKeys.forEach(function (k) { delete ST.alertPicks[k]; });
        }
        renderContent(false);
        return;
      }
      if (t.classList && t.classList.contains("vn-aw-pick")) {
        var pk = t.getAttribute("data-pick-key");
        if (pk) {
          if (t.checked) ST.alertPicks[pk] = true;
          else delete ST.alertPicks[pk];
          renderContent(false);
        }
      }
    });

    modalHost.addEventListener("click", function (ev) {
      if (ev.target === modalHost || ev.target.closest('[data-act="modal-cancel"]')) {
        closeAlertModal();
      }
    });
    modalHost.addEventListener("change", function (ev) {
      if (ev.target && ev.target.id === "vn-aw-duration") {
        var isCustom = ev.target.value === "custom";
        var wrap = document.getElementById("vn-aw-custom-wrap");
        var inp = document.getElementById("vn-aw-custom-mins");
        if (wrap) wrap.classList.toggle("vn-hidden", !isCustom);
        if (inp) {
          inp.disabled = !isCustom;
          inp.required = isCustom;
          if (isCustom) inp.focus();
        }
      }
    });
    modalHost.addEventListener("submit", function (ev) {
      ev.preventDefault();
      var m = ST.alertModal;
      if (!m || !canActAlerts()) return;
      var noteEl = document.getElementById("vn-aw-note");
      var note = noteEl ? noteEl.value.trim() : "";
      if (m.mode === "snooze") {
        var durEl = document.getElementById("vn-aw-duration");
        var custEl = document.getElementById("vn-aw-custom-mins");
        var rawM = (durEl && durEl.value === "custom") ? (custEl ? custEl.value : "") : (durEl ? durEl.value : "60");
        var mins = parseInt(String(rawM), 10);
        var maxDays = (ST.data && ST.data.me && ST.data.me.max_snooze_days) || MAX_SNOOZE_DAYS;
        var maxMins = maxDays * 1440;
        if (!isFinite(mins) || mins < 1 || mins > maxMins) {
          showToast("Enter snooze minutes between 1 and " + maxMins + " (" + maxDays + " days max)");
          return;
        }
        submitAlertAction("snooze", m.keys, {minutes: mins, note: note, clearPicks: m.clearPicks, items: m.items});
      } else {
        submitAlertAction("ack", m.keys, {note: note, clearPicks: m.clearPicks, items: m.items});
      }
    });

    ROOT.append(cmdBar, tabsBar, searchBanner, bodyHost, modalHost);
    UI = {
      searchInp: searchInp, searchClr: searchClr, siteSeg: siteSeg,
      pulseDot: pulseDot, refreshTxt: refreshTxt, pauseBtn: pauseBtn, tvBtn: tvBtn,
      clockChip: clockChip, fbLink: fbLink, tabBtns: tabBtns, freshDots: freshDots,
      pinTabBtn: pinTabBtn, searchBanner: searchBanner, bodyHost: bodyHost, modalHost: modalHost
    };
  }

  function updateClock() {
    if (!UI.clockChip) return;
    if (FREEZE && ST.data && ST.data.as_of) {
      UI.clockChip.textContent = ST.data.as_of;
      return;
    }
    var z = (ST.data && ST.data.zone) || "UTC";
    try {
      UI.clockChip.textContent = new Intl.DateTimeFormat("en-GB", {hour: "2-digit", minute: "2-digit", second: "2-digit", timeZone: z, timeZoneName: "short"}).format(new Date());
    } catch (e) {
      UI.clockChip.textContent = new Date().toISOString().slice(11, 19) + " UTC";
    }
  }

  function tickSnoozeCountdowns() {
    var nodes = ROOT.querySelectorAll("[data-snooze-until]");
    if (!nodes.length) return;
    var nowSec = Date.now() / 1000;
    var anyExpired = false;
    for (var i = 0; i < nodes.length; i++) {
      var u = parseFloat(nodes[i].getAttribute("data-snooze-until") || "0");
      if (!u) continue;
      var rem = u - nowSec;
      if (rem <= 0) {
        nodes[i].textContent = "Expiring…";
        anyExpired = true;
      } else {
        var nextTxt = fmtRemaining(rem) + " left";
        if (nodes[i].textContent !== nextTxt) nodes[i].textContent = nextTxt;
      }
    }
    if (anyExpired && !ST.fetching) {
      fetchData(false);
    }
  }

  function renderShellState(highlight) {
    if (!UI.tabBtns) return;
    UI.pulseDot.classList.toggle("paused", ST.paused);
    UI.refreshTxt.textContent = ST.paused ? "Auto-refresh PAUSED" : ("Auto-refresh " + ST.countdown + "s");
    UI.pauseBtn.setAttribute("aria-pressed", ST.paused ? "true" : "false");
    UI.pauseBtn.textContent = ST.paused ? "▶ Resume" : "❚❚ Pause";
    UI.tvBtn.setAttribute("aria-pressed", ST.tv ? "true" : "false");
    UI.tvBtn.textContent = ST.tv ? "■ Exit TV" : "▣ TV Mode";
    var isCurPinned = ST.pinnedTab === ST.tab;
    UI.pinTabBtn.setAttribute("aria-pressed", isCurPinned ? "true" : "false");
    UI.pinTabBtn.textContent = isCurPinned ? "◆ Tab Pinned" : "◇ Pin Tab";

    var d = ST.data;
    if (d && d.me && d.me.is_admin && !ONLY_TAB) UI.fbLink.classList.remove("vn-hidden");
    else UI.fbLink.classList.add("vn-hidden");

    /* Patch Site Filter Buttons In Place (if a selected site disappears, reset to All and tell the operator) */
    var wb = (d && d.what_breaks) || {};
    var sites = (wb && wb.sites) || [];
    var siteGone = false;
    if (d && ST.site && ST.site !== "ALL" && sites.indexOf(ST.site) < 0) {
      var prevSite = ST.site;
      ST.site = "ALL";
      ST.siteResetNote = "Selected site " + prevSite + " is no longer present — showing all sites.";
      siteGone = true;
    }
    if (sites.length >= 2) {
      UI.siteSeg.classList.remove("vn-hidden");
      var opts = ["ALL"].concat(sites);
      var nextSites = el("div", "", opts.map(function (sc) {
        return el("button", "", sc === "ALL" ? "All" : sc, {
          type: "button",
          "aria-pressed": ST.site === sc ? "true" : "false",
          "data-site": sc,
          "data-vn-key": "site:" + sc,
          title: sc === "ALL" ? "Show all sites" : ("Filter to site " + sc)
        });
      }));
      patchChildrenByKey(UI.siteSeg, nextSites, false);
    } else {
      UI.siteSeg.classList.add("vn-hidden");
    }
    if (siteGone) showToast(ST.siteResetNote);

    /* Patch Tab Badges In Place (unhandled P1/P2 counts; site-scoped) */
    var sum = (d && d.summary) || {};
    var siteAlerts = allAlertsList().filter(function (a) { return matchesSiteOnly(a); });
    var siteP1 = siteAlerts.filter(function (a) { return a.pri === "P1" && !a.handled; }).length;
    var siteP2 = siteAlerts.filter(function (a) { return a.pri === "P2" && !a.handled; }).length;
    var siteDss = ((d && d.datastores) || []).filter(function (x) { return matchesSiteOnly(x); });
    var siteHot = siteDss.find(function (ds) { return ds.backed_by && ds.backed_by.matched; }) || siteDss[0] || null;
    var tabSpecs = {
      overview: ["⊞ Overview", [
        siteP1 ? el("span", "vn-tab-cnt c", siteP1 + " P1", {"data-vn-key": "tab-cnt:p1", "data-vn-flash": "1"}) : null,
        siteP2 ? el("span", "vn-tab-cnt w", siteP2 + " P2", {"data-vn-key": "tab-cnt:p2", "data-vn-flash": "1"}) : null
      ]],
      vmware: ["🖥 VMware", [el("span", "vn-tab-cnt", (sum.hosts_total || 0) + " hosts · " + siteDss.length + " DS", {"data-vn-key": "tab-cnt:vi"})]],
      netapp: ["💾 NetApp", [el("span", "vn-tab-cnt", (sum.aggregates || 0) + " aggr · " + (sum.volumes || 0) + " vol", {"data-vn-key": "tab-cnt:na"})]],
      whatbreaks: ["⚡ What breaks", [
        (siteHot && siteHot.ad_dcs && siteHot.ad_dcs.length)
          ? el("span", "vn-tab-cnt c", "AD Impact", {"data-vn-key": "tab-cnt:wb"})
          : el("span", "vn-tab-cnt", siteDss.length + " chains", {"data-vn-key": "tab-cnt:wb"})
      ]]
    };
    TABS.forEach(function (t) {
      var b = UI.tabBtns[t];
      if (!b) return;
      var spec = tabSpecs[t];
      b.setAttribute("aria-selected", ST.tab === t ? "true" : "false");
      var desiredBtn = el("button", "", [el("span", "", spec[0], {"data-vn-key": "tab-lbl:" + t})].concat(spec[1].filter(Boolean)));
      patchChildrenByKey(b, desiredBtn, !!highlight);
    });

    /* Patch Per-Source Freshness Chips In Place */
    var feeds = (d && d.feeds) || [];
    var feedChildren;
    if (ST.err) {
      var staleAt = (d && d.as_of) ? (" · last read " + d.as_of) : "";
      feedChildren = [el("span", "vn-age stale", "Refresh failed · last data stale" + staleAt, {title: ST.err, "data-vn-key": "feed:err"})];
      feeds.forEach(function (f) {
        feedChildren.push(el("span", "vn-age stale", f.name + ": stale (" + (f.age_text || "Not read") + ")", {title: ST.err, "data-vn-key": "feed:" + (f.key || f.name)}));
      });
    } else if (feeds.length) {
      feedChildren = feeds.map(function (f) {
        var cls = f.kind === "ontap_db" ? (f.fresh === "ok" ? "db" : "stale") : (f.fresh || "stale");
        var lbl = f.name + ": " + (f.age_text || "Not read");
        return el("span", "vn-age " + cls, lbl, {
          title: (f.as_of || "") + (f.why ? " · " + f.why : ""),
          "data-vn-key": "feed:" + (f.key || f.name)
        });
      });
    } else {
      feedChildren = [el("span", "vn-age stale", "No telemetry feeds configured", {"data-vn-key": "feed:none"})];
    }
    patchChildrenByKey(UI.freshDots, el("div", "", feedChildren), false);
    updateClock();
  }

  /* ---- Alert Workspace (Combined v2 Side Drawer + v3 Bulk Triage Strip) ---- */
  function alertSevBadge(a) {
    var css = a.sev_css || (a.pri === "P1" ? "crit" : a.pri === "P2" ? "warn" : "info");
    var word = a.sev_word || (a.pri === "P1" ? "Critical" : a.pri === "P2" ? "Warning" : "Info");
    return el("span", "vn-aw-sev " + css, [
      el("i", "vn-aw-dot", "", {"aria-hidden": "true"}),
      word
    ]);
  }

  function alertStateCol(a) {
    var st = a.state || "open";
    var kids = [];
    if (st === "ack" && a.ack) {
      kids.push(el("span", "vn-aw-state ack", "✓ Acknowledged by " + (a.ack.who_short || "operator")));
      if (a.ack.at_hm || a.ack.at_text) {
        kids.push(el("div", "vn-aw-issuer", a.ack.at_hm || a.ack.at_text));
      }
      if (a.ack.note) {
        kids.push(el("div", "vn-aw-issuer vn-aw-note", "“" + a.ack.note + "”"));
      }
    } else if (st === "snoozed" && a.snooze) {
      var remTxt = (a.snooze.countdown || fmtRemaining(a.snooze.remaining_s)) + " left";
      kids.push(el("span", "vn-aw-state sleep", [
        "◷ Snoozed · ",
        el("span", "vn-mono", remTxt, {"data-snooze-until": a.snooze.until ? String(a.snooze.until) : null})
      ]));
      var untilMeta = [(a.snooze.until_hm ? ("until " + a.snooze.until_hm) : ""), a.snooze.who_short || ""].filter(Boolean).join(" · ");
      if (untilMeta) kids.push(el("div", "vn-aw-issuer", untilMeta));
      if (a.snooze.note) kids.push(el("div", "vn-aw-issuer vn-aw-note", "“" + a.snooze.note + "”"));
    } else if (st === "reopened") {
      kids.push(el("span", "vn-aw-state reopened", "↗ Re-opened"));
      if (a.reopen_reason) kids.push(el("div", "vn-aw-issuer", a.reopen_reason));
    } else {
      kids.push(el("span", "vn-aw-state open", "○ Open"));
      if (a.age && a.age !== "Active") kids.push(el("div", "vn-aw-issuer", a.age));
    }
    return el("div", "vn-aw-statecol", kids);
  }

  function alertActionButtons(keys, targetAttr, alertList, compact) {
    if (!canActAlerts() || !keys.length) return [];
    var byK = {};
    alertList.forEach(function (a) { byK[a.key] = a; });
    var hasOpen = keys.some(function (k) { return byK[k] && !byK[k].handled; });
    var hasHandled = keys.some(function (k) { return byK[k] && byK[k].handled; });
    var clsBase = compact ? "vn-btn sm" : "vn-btn sm";
    var btns = [];
    if (hasOpen) {
      btns.push(el("button", clsBase + " pri", "Acknowledge", {
        type: "button",
        "data-act": "alert-ack",
        "data-target": targetAttr,
        "data-vn-key": "act-ack:" + targetAttr,
        title: "Acknowledge alert(s) with an optional note"
      }));
      btns.push(el("button", clsBase, "Snooze ▾", {
        type: "button",
        "data-act": "alert-snooze",
        "data-target": targetAttr,
        "data-vn-key": "act-snooze:" + targetAttr,
        title: "Snooze alert(s) for 15m, 30m, 60m, 240m, or custom (max 7 days)"
      }));
    }
    if (hasHandled) {
      btns.push(el("button", clsBase, "↶ Undo", {
        type: "button",
        "data-act": "alert-undo",
        "data-target": targetAttr,
        "data-vn-key": "act-undo:" + targetAttr,
        title: "Return acknowledged or snoozed alert(s) to open"
      }));
    }
    return btns;
  }

  function buildAlertWorkspace(filteredAlerts) {
    var canAct = canActAlerts();
    var roleLbl = (ST.data && ST.data.me && ST.data.me.role_label) || (canAct ? "Run" : "View");
    var openP1 = filteredAlerts.filter(function (a) { return a.pri === "P1" && !a.handled; });
    var openP2 = filteredAlerts.filter(function (a) { return a.pri === "P2" && !a.handled; });
    var openP3 = filteredAlerts.filter(function (a) { return a.pri === "P3" && !a.handled; });
    var ackedList = filteredAlerts.filter(function (a) { return a.state === "ack"; });
    var snoozedList = filteredAlerts.filter(function (a) { return a.state === "snoozed"; });

    /* Snoozed alerts are hidden from the default list; clicking the "N snoozed" chip reveals them */
    var visibleAlerts = filteredAlerts.filter(function (a) {
      return ST.showSnoozed || a.state !== "snoozed";
    });

    /* Keep picks synced strictly to currently visible alerts */
    var visKeySet = {};
    visibleAlerts.forEach(function (a) { visKeySet[a.key] = true; });
    Object.keys(ST.alertPicks).forEach(function (k) {
      if (!visKeySet[k]) delete ST.alertPicks[k];
    });
    var pickedKeys = visibleAlerts.filter(function (a) { return !!ST.alertPicks[a.key]; }).map(function (a) { return a.key; });

    /* Optional deep-link ?drawer=1 opens first alert once; otherwise preserve user's open/closed choice */
    if (!ST.alertDrawerAutoInit) {
      ST.alertDrawerAutoInit = true;
      if (QS.get("drawer") === "1" && visibleAlerts.length) {
        ST.alertDrawerKey = visibleAlerts[0].key;
      }
      var pickParam = parseInt(QS.get("pick") || "0", 10);
      if (pickParam > 0 && canAct && visibleAlerts.length) {
        visibleAlerts.slice(0, pickParam).forEach(function (a) { ST.alertPicks[a.key] = true; });
        pickedKeys = visibleAlerts.filter(function (a) { return !!ST.alertPicks[a.key]; }).map(function (a) { return a.key; });
      }
    }

    var drawerAlert = ST.alertDrawerKey
      ? (visibleAlerts.find(function (a) { return a.key === ST.alertDrawerKey; }) || null)
      : null;
    if (ST.alertDrawerKey && !drawerAlert) {
      ST.alertDrawerKey = null;
    }

    /* Queue Header */
    var snoozedChipLbl = "◷ " + snoozedList.length + " snoozed" + (ST.showSnoozed ? " (shown)" : "");
    var snoozedChip = el("button", "vn-btn sm vn-aw-snooze-chip" + (snoozedList.length ? " has-snoozed" : ""), snoozedChipLbl, {
      type: "button",
      id: "vn-snoozed-chip",
      "data-act": "toggle-snoozed",
      "aria-pressed": ST.showSnoozed ? "true" : "false",
      "data-vn-key": "aw:snoozed-chip",
      title: ST.showSnoozed ? "Hide snoozed alerts from list" : "Show snoozed alerts and live countdowns"
    });

    var legendKids = [
      el("span", "vn-aw-leg-it", [el("i", "vn-aw-dot crit", "", {"aria-hidden": "true"}), openP1.length + " critical"], {"data-vn-key": "leg:p1", "data-vn-flash": "1"}),
      el("span", "vn-aw-leg-it", [el("i", "vn-aw-dot warn", "", {"aria-hidden": "true"}), openP2.length + " warning"], {"data-vn-key": "leg:p2", "data-vn-flash": "1"}),
      el("span", "vn-aw-leg-it", [el("i", "vn-aw-dot info", "", {"aria-hidden": "true"}), openP3.length + " info"], {"data-vn-key": "leg:p3", "data-vn-flash": "1"})
    ];
    if (ackedList.length) {
      legendKids.push(el("span", "vn-aw-leg-it vn-muted", "✓ " + ackedList.length + " acknowledged", {"data-vn-key": "leg:ack"}));
    }

    var qHead = el("div", "vn-aw-head", [
      el("div", "vn-aw-head-left", [
        el("h2", "", [
          "Alert workspace ",
          el("span", "vn-aw-count", String(visibleAlerts.length), {
            id: "vn-aw-count", "data-vn-flash": "1",
            title: "Alerts currently shown in the workspace"
          })
        ]),
        el("div", "vn-aw-legend", legendKids)
      ]),
      el("div", "vn-aw-tools", [snoozedChip])
    ], {"data-vn-key": "aw:head"});

    /* v3 Bulk Triage Strip (Run & Admin users) */
    var stripNode = null;
    if (canAct) {
      var allChecked = visibleAlerts.length > 0 && pickedKeys.length === visibleAlerts.length;
      var partial = pickedKeys.length > 0 && pickedKeys.length < visibleAlerts.length;
      var bulkBtns = pickedKeys.length
        ? alertActionButtons(pickedKeys, "bulk", visibleAlerts, true)
        : [el("span", "vn-aw-strip-hint", "Select alerts for bulk acknowledge, snooze, or undo", {"data-vn-key": "strip-hint"})];
      stripNode = el("div", "vn-aw-strip" + (pickedKeys.length ? " has-picks" : ""), [
        el("label", "vn-aw-selall", [
          el("input", "vn-aw-all", null, {
            type: "checkbox",
            id: "vn-aw-select-all",
            checked: allChecked,
            indeterminate: partial,
            "data-visible-keys": visibleAlerts.map(function (a) { return a.key; }).join("\n"),
            "aria-label": "Select all visible alerts"
          }),
          el("span", "vn-aw-selcnt", pickedKeys.length + " selected", {"data-vn-key": "selcnt"})
        ], {title: "Select or clear all visible alerts"}),
        el("div", "vn-aw-actions", bulkBtns, {"data-vn-key": "strip-acts"})
      ], {id: "vn-triage-strip", "data-vn-key": "aw:strip"});
    }

    /* Save Error Banner (e.g. "Not saved - check again.") */
    var errNode = ST.alertErr ? el("div", "vn-err-banner vn-aw-err", [
      el("span", "", ST.alertErr),
      el("button", "vn-btn sm", "Dismiss", {type: "button", "data-act": "dismiss-alert-err", title: "Dismiss error"})
    ], {role: "alert", id: "vn-alert-err", "data-vn-key": "aw:err"}) : null;

    /* Alert List (v2 + v3 rows) */
    var listKids = [
      el("div", "vn-aw-row vn-aw-coltitle", [
        canAct ? el("span", "vn-aw-pickwrap", "") : null,
        el("span", "vn-aw-sevcol", "SEVERITY"),
        el("span", "vn-aw-titlecol", "ALERT / RESOURCE"),
        el("span", "vn-aw-statecol", "STATE"),
        el("span", "vn-aw-drcol", "")
      ], {"data-vn-key": "aw:coltitle"})
    ];

    if (visibleAlerts.length) {
      visibleAlerts.forEach(function (a) {
        var isSel = ST.alertDrawerKey === a.key;
        var isPicked = !!ST.alertPicks[a.key];
        var rowCls = "vn-aw-row"
          + (isSel ? " is-selected" : "")
          + (isPicked ? " is-picked" : "")
          + (a.state === "ack" ? " is-acked" : "")
          + (a.state === "snoozed" ? " is-snoozed" : "");
        var metaTxt = [a.asset, a.desc].filter(Boolean).join(" · ");
        listKids.push(el("article", rowCls, [
          canAct ? el("span", "vn-aw-pickwrap", [
            el("input", "vn-aw-pick", null, {
              type: "checkbox",
              checked: isPicked,
              "data-pick-key": a.key,
              "aria-label": "Select " + a.title,
              title: "Select for bulk action"
            })
          ]) : null,
          el("div", "vn-aw-sevcol", [alertSevBadge(a)]),
          el("div", "vn-aw-titlecol", [
            el("h3", "", [
              a.title,
              (a.ad_impact && !a.handled) ? el("span", "", [" ", chip("ad", "AD IMPACT")]) : null
            ]),
            el("div", "vn-aw-meta", metaTxt)
          ]),
          alertStateCol(a),
          el("button", "vn-btn sm vn-aw-drbtn", "›", {
            type: "button",
            "data-act": "inspect-alert",
            "data-alert-key": a.key,
            "aria-label": "Inspect " + a.title,
            "aria-expanded": isSel ? "true" : "false",
            title: "Open alert details and history"
          })
        ], {"data-vn-key": "aw-row:" + a.key, "data-alert-key": a.key}));
      });
    } else {
      var emptyMsg = snoozedList.length
        ? ("All " + snoozedList.length + " alert" + (snoozedList.length === 1 ? " is" : "s are") + " snoozed. Click the snoozed chip above to view or undo.")
        : "No active alerts match the current filter.";
      listKids.push(el("div", "vn-aw-empty", emptyMsg, {"data-vn-key": "aw:empty"}));
    }

    var listEl = el("div", "vn-aw-list", listKids, {id: "vn-alert-list", "data-vn-key": "aw:list"});

    /* v2 Side Drawer (Alert details + actions + timestamped history) */
    var drawerKids = [];
    if (drawerAlert) {
      var targetTab = drawerAlert.target_slide === 1 ? "netapp" : (drawerAlert.target_slide === 2 ? "whatbreaks" : "vmware");
      var jumpLabel = targetTab === "netapp" ? "Open in NetApp →" : (targetTab === "whatbreaks" ? "Trace What breaks →" : "Open in VMware →");
      var drawerBtns = alertActionButtons([drawerAlert.key], drawerAlert.key, visibleAlerts, false);
      drawerBtns.push(el("button", "vn-btn sm", jumpLabel, {
        type: "button",
        "data-act": "alert-jump",
        "data-jump-tab": targetTab,
        "data-jump-ds": drawerAlert.share_ds || "",
        "data-jump-host": drawerAlert.share_host || "",
        "data-vn-key": "dr-jump:" + drawerAlert.key,
        title: "Jump to the affected infrastructure tab"
      }));

      var histEntries = (drawerAlert.history || []).map(function (h, idx) {
        return el("div", "vn-aw-log kind-" + (h.kind || "detected"), [
          el("span", "vn-aw-time", h.time_hm || h.time_text || "—", {title: h.time_text || ""}),
          el("b", "", h.title || ""),
          h.detail ? el("div", "vn-aw-log-det", h.detail) : null
        ], {"data-vn-key": "hist:" + idx + ":" + (h.at || 0) + ":" + (h.kind || "")});
      });

      drawerKids = [
        el("div", "vn-aw-dr-top", [
          el("span", "vn-aw-eyebrow", "ALERT DETAILS"),
          el("button", "vn-btn sm vn-aw-close", "×", {
            type: "button",
            "data-act": "close-drawer",
            "aria-label": "Close details",
            title: "Close alert details drawer"
          })
        ], {"data-vn-key": "dr:top"}),
        el("div", "vn-row", [
          alertSevBadge(drawerAlert),
          chip(drawerAlert.state === "reopened" ? "crit" : drawerAlert.state === "ack" ? "ok" : drawerAlert.state === "snoozed" ? "info" : "maint", drawerAlert.state_label || "Open")
        ], {"data-vn-key": "dr:badges"}),
        el("h3", "vn-aw-dr-title", drawerAlert.title, {"data-vn-key": "dr:title"}),
        el("div", "vn-aw-meta", drawerAlert.asset || "", {"data-vn-key": "dr:asset"}),
        drawerAlert.desc ? el("p", "vn-aw-dr-desc", drawerAlert.desc, {"data-vn-key": "dr:desc"}) : null,
        (drawerAlert.state === "snoozed" && drawerAlert.snooze) ? el("div", "vn-aw-dr-state", [
          "Snoozed by ", el("strong", "", drawerAlert.snooze.who_short || "operator"),
          " · ", el("span", "vn-mono", (drawerAlert.snooze.countdown || fmtRemaining(drawerAlert.snooze.remaining_s)) + " left", {"data-snooze-until": drawerAlert.snooze.until ? String(drawerAlert.snooze.until) : null}),
          drawerAlert.snooze.until_text ? (" (until " + drawerAlert.snooze.until_text + ")") : "",
          drawerAlert.snooze.note ? (" — “" + drawerAlert.snooze.note + "”") : ""
        ], {"data-vn-key": "dr:state"}) : null,
        (drawerAlert.state === "ack" && drawerAlert.ack) ? el("div", "vn-aw-dr-state", [
          "Acknowledged by ", el("strong", "", drawerAlert.ack.who_short || "operator"),
          drawerAlert.ack.at_text ? (" at " + drawerAlert.ack.at_text) : "",
          drawerAlert.ack.note ? (" — “" + drawerAlert.ack.note + "”") : ""
        ], {"data-vn-key": "dr:state"}) : null,
        el("div", "vn-aw-actions", drawerBtns, {"data-vn-key": "dr:acts"}),
        !canAct ? el("div", "vn-aw-ro-note", "View only — Run users and admins can acknowledge or snooze alerts.", {"data-vn-key": "dr:ro"}) : null,
        fbControl(drawerAlert.key, "alert", drawerAlert.title, true),
        el("div", "vn-aw-hist", [
          el("h4", "", "Alert history"),
          el("div", "vn-aw-hist-list", histEntries.length ? histEntries : [el("div", "vn-muted", "No history yet.")])
        ], {"data-vn-key": "dr:hist"})
      ].filter(Boolean);
    }

    var drawerEl = el("aside", "vn-aw-drawer", drawerKids, {
      id: "vn-alert-drawer",
      "aria-label": "Alert details and history",
      "data-vn-key": "aw:drawer",
      hidden: !drawerAlert
    });

    var workspaceEl = el("div", "vn-aw-workspace" + (drawerAlert ? " has-drawer" : ""), [listEl, drawerEl], {"data-vn-key": "aw:ws"});

    var footEl = el("div", "vn-aw-foot", [
      el("span", "", [
        el("strong", "", "Action access"),
        "  Run users and admins can act. Viewers see alert state only. ",
        chip(canAct ? "info" : "maint", "Role: " + roleLbl, {title: "Your current portal role for alert actions"})
      ]),
      el("span", "vn-muted", "Re-opens automatically if severity worsens · Refreshes in place every 45s")
    ], {"data-vn-key": "aw:foot"});

    return el("section", "vn-panel vn-aw-panel", [qHead, stripNode, errNode, workspaceEl, footEl].filter(Boolean), {
      id: "vn-alert-workspace",
      "aria-label": "Alert workspace",
      "data-vn-key": "panel:alerts"
    });
  }

  /* ---------------- TAB 1: OVERVIEW ---------------- */
  function renderOverview() {
    var d = ST.data;
    var sum = d.summary || {};
    var hosts = allHosts().filter(function (h) { return matchesFilter(h); });
    var dss = (d.datastores || []).filter(function (x) { return matchesFilter(x); });
    var na = d.netapp || {};
    var aggrs = (na.aggregates || []).filter(function (x) { return matchesFilter(x); });
    var sm = (na.snapmirror || []).filter(function (x) { return matchesFilter(x); });
    var filteredAlerts = allAlertsList().filter(function (x) { return matchesFilter(x); });
    var openP1 = filteredAlerts.filter(function (x) { return x.pri === "P1" && !x.handled; });
    var openP2 = filteredAlerts.filter(function (x) { return x.pri === "P2" && !x.handled; });
    var openP3 = filteredAlerts.filter(function (x) { return x.pri === "P3" && !x.handled; });
    var ackCnt = filteredAlerts.filter(function (x) { return x.state === "ack"; }).length;
    var snzCnt = filteredAlerts.filter(function (x) { return x.state === "snoozed"; }).length;

    /* 6 Metro Live Tiles (P1 tile count & colour exclude acked/snoozed alerts; Overview preview uses selected site(s) only) */
    var topDs = dss[0] || null;
    var topAg = aggrs[0] || null;
    var hotDs = dss.find(function (ds) { return ds.backed_by && ds.backed_by.matched; }) || dss[0] || null;
    var hot = hotDs ? {
      ds_id: hotDs.id,
      ds_name: hotDs.name,
      ds_pct: hotDs.used_pct,
      vol_id: hotDs.vol_id,
      vol_name: (hotDs.backed_by && hotDs.backed_by.volume) || hotDs.vol_name,
      aggr_id: hotDs.aggr_id,
      aggr_name: hotDs.aggr_name,
      vm_count: hotDs.vm_count || 0,
      p1_count: hotDs.p1_count || 0,
      ad_dcs: hotDs.ad_dcs || [],
      services: hotDs.services || [],
      sev: hotDs.sev
    } : null;
    var hostsDown = hosts.filter(function (h) { return h.state === "down"; }).length;
    var hostsOnline = hosts.filter(function (h) { return h.state === "ok" || h.state === "warn"; }).length;
    var hostsMaint = hosts.filter(function (h) { return h.state === "maint"; }).length;
    var smBad = sm.filter(function (s) { return s.sev === "crit" || s.sev === "warn"; }).length;
    var adP1 = openP1.find(function (a) { return a.ad_impact; });
    var p1Cls = openP1.length ? "t-red" : (openP2.length ? "t-amber" : "t-teal");
    var handledTxt = [ackCnt ? (ackCnt + " ack") : "", snzCnt ? (snzCnt + " snoozed") : ""].filter(Boolean).join(" · ");
    var p1Foot = adP1 ? ("AD: " + adP1.ad_dc + " · Alert workspace ↓")
      : (openP1.length ? "See alert workspace ↓" : (handledTxt ? ("Handled: " + handledTxt) : "All clear"));

    var tileDefs = [
      {
        id: "t-p1", cls: p1Cls, lbl: "P1 CRITICAL", tab: "overview",
        big: openP1.length + " P1",
        sub: hostsDown + " host down · " + openP2.length + " P2 · " + openP3.length + " P3",
        foot: p1Foot
      },
      {
        id: "t-vi", cls: "t-blue", lbl: "VI FLEET", tab: "vmware",
        big: hostsOnline + "/" + hosts.length + " UP",
        sub: hostsDown + " down · " + hostsMaint + " grey maint · " + (sum.clusters || 0) + " clusters",
        foot: "Open VMware →"
      },
      {
        id: "t-ds", cls: "t-amber", lbl: "DATASTORES", tab: "vmware",
        big: (topDs && topDs.used_pct != null) ? topDs.used_pct.toFixed(1) + "%" : (dss.length ? "Unknown" : "0 DS"),
        sub: topDs ? (topDs.name + " (" + (topDs.days_text || "—") + ")") : "No datastores read",
        foot: "Lim " + Math.round((d.vmware && d.vmware.ds_warn) || 85) + "/" + Math.round((d.vmware && d.vmware.ds_crit) || 95) + "% · VMware →"
      },
      {
        id: "t-na", cls: "t-teal", lbl: "NETAPP RUNWAY", tab: "netapp",
        big: (topAg && topAg.pct != null) ? topAg.pct.toFixed(1) + "%" : (na.configured ? "Unknown" : "OFF"),
        sub: topAg ? (topAg.name + " · " + (na.snap_overflow_count || 0) + " snap overflow" + (smBad ? " · " + smBad + " SM issue" : "")) : (na.why || "No aggregates read"),
        foot: "Lim " + Math.round(na.aggr_warn || 85) + "/" + Math.round(na.aggr_max_pct || 97) + "% · NetApp →"
      },
      {
        id: "t-wb", cls: "t-slate", lbl: "WHAT BREAKS", tab: "whatbreaks",
        big: hot ? (hot.vm_count + " VMs") : "0 CHAINS",
        sub: hot ? ((hot.aggr_name || "aggr") + " → " + (hot.vol_name || "vol") + " → " + hot.ds_name) : "No matched datastore chain",
        foot: "Trace blast radius →"
      },
      {
        id: "t-gov", cls: "t-violet", lbl: "GOVERNANCE & DRIFT", tab: "vmware",
        big: (sum.hosts_unmanaged || 0) + " UNMGD",
        sub: (sum.hosts_unmanaged_flagged || 0) + " >" + (d.unmanage_flag_hours || 8) + "h · " + (sum.build_drift || 0) + " ESXi drift · " + (sum.orphaned_vms || 0) + " orphan · " + (sum.ontap_version_drift || 0) + " ONTAP drift",
        foot: "Inspect in VMware →"
      }
    ];

    var metro = el("div", "vn-metro", tileDefs.map(function (t) {
      var pinned = !!ST.tilePinned[t.id];
      return el("article", "vn-tile " + t.cls + (pinned ? " pinned" : ""), [
        el("div", "vn-tile-hd", [
          el("span", "", t.lbl),
          el("button", "vn-pin-btn", pinned ? "◆ PINNED" : "◇ Pin", {
            type: "button",
            "aria-pressed": pinned ? "true" : "false",
            "data-act": "pin-tile",
            "data-tile-id": t.id,
            title: pinned ? "Unpin tile" : "Pin tile"
          })
        ]),
        el("div", "vn-tile-big", t.big, {"data-vn-flash": "1"}),
        el("div", "vn-tile-sub", t.sub),
        fbControl(t.id, "tile", t.lbl, false),
        el("div", "vn-tile-foot", [el("span", "", t.foot)])
      ], {"data-tile-id": t.id, "data-goto-tab": t.tab, "data-vn-key": "tile:" + t.id});
    }), {"data-vn-key": "ov:metro"});

    /* Combined v2 + v3 Alert Workspace */
    var alertPanel = buildAlertWorkspace(filteredAlerts);

    /* ESXi Fleet Gauges & Sparklines (Read-Only) */
    var hostCards = hosts.length ? hosts.map(function (h) {
      var stChip = h.maint ? chip("maint", "◆ PLANNED MAINT (GREY)") :
        h.state === "down" ? chip("crit", "● DOWN" + (h.down_age ? " (" + h.down_age + ")" : "")) :
        h.state === "warn" ? chip("warn", "! WARN") :
        h.state === "ok" ? chip("ok", "✓ ONLINE") : chip("unknown", "? NOT READ");
      var lim = h.limits || {cpu: [80, 92], mem: [85, 95]};
      var flagKids = [
        h.ad_impact ? chip("ad", "AD: " + (h.ad_dc || "DC")) : null,
        h.build_drift ? chip("warn", "Build Drift") : null,
        h.maint && h.maint_reason ? chip("maint", h.maint_reason + " (0 alarms)") : null,
        h.unmanaged ? chip(h.unmanaged.flagged ? "warn" : "maint", "Unmanaged " + (h.unmanaged.left_text || "")) : null
      ].filter(Boolean);
      return el("article", "vn-host-card st-" + (h.state || "unknown"), [
        el("div", "vn-between", [
          el("div", "", [
            el("div", "vn-host-name", [el("span", "", h.short), stChip]),
            el("div", "vn-host-sub", [h.cluster, h.ip, h.vm_count + " VMs", h.build].filter(Boolean).join(" · "))
          ])
        ]),
        el("div", "vn-gauges-row", [
          gaugeSvg(h.cpu, lim.cpu[0], lim.cpu[1], "CPU", h.maint, h.state === "down"),
          gaugeSvg(h.mem, lim.mem[0], lim.mem[1], "MEM", h.maint, h.state === "down")
        ]),
        el("div", "vn-sparks-row", [
          sparkBox(h.cpu_24h, lim.cpu[0], "vn-spark-line-cpu", "CPU", h.cpu_window),
          sparkBox(h.mem_24h, lim.mem[0], "vn-spark-line-mem", "MEM", h.mem_window)
        ]),
        flagKids.length ? el("div", "vn-row", flagKids) : null,
        el("div", "vn-host-foot", [
          el("span", "vn-muted", (h.datastores || []).length + " datastore" + ((h.datastores || []).length === 1 ? "" : "s") + (h.alarms && h.alarms.length ? " · " + h.alarms.length + " alarm(s)" : "")),
          el("button", "vn-btn sm", "Details →", {
            type: "button",
            "data-act": "alert-jump",
            "data-jump-tab": "vmware",
            "data-jump-host": h.id,
            title: "Inspect host in VMware tab"
          })
        ])
      ], {"data-vn-key": "host-card:" + h.id});
    }) : [el("p", "vn-muted", "No ESXi hosts match the current filter.", {"data-vn-key": "host:empty"})];

    var vmwLim = (d.vmware && d.vmware.limits) || (hosts[0] && hosts[0].limits) || {cpu: [80, 92], mem: [85, 95]};
    var sparkWinHdr = (d.vmware && d.vmware.spark_window) ? (" (" + d.vmware.spark_window + ")") : "";
    var hostsPanel = el("div", "vn-panel", [
      el("div", "vn-panel-hd", [
        el("h2", "", "ESXi Fleet Gauges & Sparklines" + sparkWinHdr),
        el("div", "vn-panel-meta", [
          chip("", "CPU " + Math.round(vmwLim.cpu[0]) + "/" + Math.round(vmwLim.cpu[1]) + "% · Mem " + Math.round(vmwLim.mem[0]) + "/" + Math.round(vmwLim.mem[1]) + "%"),
          el("button", "vn-btn sm", "Full VMware View →", {type: "button", "data-act": "goto-tab", "data-goto-tab": "vmware", title: "Open VMware tab"})
        ])
      ]),
      el("div", "vn-panel-bd", [el("div", "vn-host-grid", hostCards, {"data-vn-key": "ov:host-grid"})])
    ], {"data-vn-key": "panel:hosts"});

    /* Bottom Preview: Hot Datastores & Aggregates + Top Blast Radius */
    var capItems = dss.slice(0, 3).map(function (ds) {
      return el("div", "vn-cap-item", [
        el("div", "vn-between", [
          el("strong", "vn-mono", ds.name),
          chip(ds.sev, (ds.days_text || "—") + (ds.growth_text && ds.growth_text !== "—" ? " · " + ds.growth_text : ""))
        ]),
        meterBox(ds.used_pct, ds.warn || 85, ds.crit || 95, ds.sev, ds.free_text + " free · lim " + Math.round(ds.warn || 85) + "/" + Math.round(ds.crit || 95) + "%")
      ], {"data-vn-key": "cap-ds:" + ds.id});
    });
    if (topAg) {
      capItems.push(el("div", "vn-cap-item", [
        el("div", "vn-between", [
          el("strong", "vn-mono", topAg.name + " (Aggr)"),
          chip(topAg.sev, (topAg.days_text || "—") + (topAg.expand_blocked ? " · Expand BLOCKED" : ""))
        ]),
        meterBox(topAg.pct, topAg.warn || 85, topAg.crit || 97, topAg.sev, topAg.free_text + " free · lim " + Math.round(topAg.warn || 85) + "/" + Math.round(topAg.crit || 97) + "%")
      ], {"data-vn-key": "cap-ag:" + topAg.id}));
    }
    var capPanel = el("div", "vn-panel", [
      el("div", "vn-panel-hd", [
        el("h2", "", "Hot Datastores & Aggregates"),
        el("div", "vn-panel-meta", [el("button", "vn-btn sm", "NetApp →", {type: "button", "data-act": "goto-tab", "data-goto-tab": "netapp", title: "Open NetApp tab"})])
      ]),
      el("div", "vn-panel-bd", capItems.length ? capItems : [el("p", "vn-muted", "No datastore or aggregate capacity data read yet.")])
    ], {"data-vn-key": "panel:cap"});

    var wbKids = [];
    if (hot) {
      var hasAd = hot.ad_dcs && hot.ad_dcs.length > 0;
      wbKids.push(el("div", "vn-wb-summary" + (hasAd ? " has-ad" : ""), [
        el("div", "", [
          el("strong", "", "Hottest Blast Radius: "),
          el("span", "vn-mono", (hot.aggr_name || "Aggregate") + " → " + (hot.vol_name || "Volume") + " → " + hot.ds_name),
          " → ",
          el("strong", "", hot.vm_count + " VMs (" + hot.p1_count + " P1" + (hasAd ? ", AD DC: " + hot.ad_dcs.join(", ") : "") + ")")
        ])
      ], {"data-vn-key": "wb-prev:sum"}));
      wbKids.push(el("div", "vn-row", dss.slice(0, 2).map(function (ds, idx) {
        return el("button", "vn-btn sm" + (idx === 0 ? " pri" : ""), "Trace " + ds.name + " →", {
          type: "button",
          "data-act": "wb", "data-wb-kind": "ds", "data-wb-id": ds.id,
          "data-vn-key": "wb-btn:" + ds.id,
          title: "Open blast-radius chain for " + ds.name
        });
      }), {"data-vn-key": "wb-prev:btns"}));
    } else {
      wbKids.push(el("p", "vn-muted", "No verified NetApp-to-VMware datastore chain available yet.", {"data-vn-key": "wb-prev:none"}));
    }
    var wbPanel = el("div", "vn-panel", [
      el("div", "vn-panel-hd", [
        el("h2", "", 'Top Blast Radius ("What Breaks")'),
        el("div", "vn-panel-meta", [el("button", "vn-btn sm", "Open Chain →", {type: "button", "data-act": "goto-tab", "data-goto-tab": "whatbreaks", title: "Open What breaks tab"})])
      ]),
      el("div", "vn-panel-bd", wbKids)
    ], {"data-vn-key": "panel:wb-prev"});

    return el("div", "vn-stack", [
      metro,
      alertPanel,
      hostsPanel,
      el("div", "vn-grid2", [capPanel, wbPanel], {"data-vn-key": "ov:bot2"})
    ], {"data-vn-key": "tab:overview"});
  }

  /* ---------------- TAB 2: VMWARE ---------------- */
  function renderVmware() {
    var d = ST.data;
    var vmw = d.vmware || {};
    var clusters = (vmw.clusters || []).filter(function (c) { return matchesFilter(c); });
    var hosts = allHosts().filter(function (h) { return matchesFilter(h); });
    var allDsByVcName = {};
    (d.datastores || []).forEach(function (ds) { allDsByVcName[JSON.stringify([ds.vc, ds.name])] = ds; });
    var dss = (d.datastores || []).filter(function (ds) { return matchesFilter(ds); });
    var hostAlarms = (vmw.host_alarms || []).filter(function (a) { return matchesFilter(a); });
    var orphans = (vmw.orphaned_vms || []).filter(function (v) { return matchesFilter(v); });

    if (!ST.openHostsInit && hosts.length) {
      ST.openHostsInit = true;
      hosts.forEach(function (h, i) {
        if (i === 0 || h.state === "down" || h.state === "warn") ST.openHosts[h.id] = true;
      });
    }

    /* 1. Clusters with HA State */
    var clCards = clusters.length ? clusters.map(function (c) {
      var haCls = c.ha === true ? "ok" : (c.ha === false ? "crit" : "unknown");
      return el("article", "vn-cl-card " + (c.sev || "unknown"), [
        el("div", "vn-between", [
          el("strong", "vn-mono", c.name),
          chip(haCls, "HA: " + (c.ha_label || "Not read"))
        ]),
        el("div", "vn-row", [
          chip(c.hosts_down > 0 ? "crit" : "ok", c.hosts_online + "/" + c.hosts_total + " hosts up"),
          c.hosts_down > 0 ? chip("crit", c.hosts_down + " down") : null,
          c.hosts_maint > 0 ? chip("maint", c.hosts_maint + " maint") : null,
          c.vsan ? chip("info", "vSAN") : null
        ]),
        el("div", "vn-sub2", [
          c.vc,
          c.cpu_avg != null ? ("Avg CPU " + c.cpu_avg + "%") : null,
          c.mem_avg != null ? ("Avg Mem " + c.mem_avg + "%") : null
        ].filter(Boolean).join(" · "))
      ], {"data-vn-key": "cl:" + c.vc + ":" + c.name});
    }) : [el("p", "vn-muted", "No VMware clusters read.", {"data-vn-key": "cl:none"})];
    var clPanel = el("div", "vn-panel", [
      el("div", "vn-panel-hd", [
        el("h2", "", "Clusters & vSphere HA State"),
        el("div", "vn-panel-meta", [chip("", clusters.length + " cluster" + (clusters.length === 1 ? "" : "s"))])
      ]),
      el("div", "vn-panel-bd", [el("div", "vn-grid3", clCards)])
    ], {"data-vn-key": "vi:clusters"});

    /* 2. ESXi Hosts -> Datastores -> VMs with LIVE-ONLY ONTAP "Backed by" (A1: plain expand link, A2: "Not verified") */
    var hierRows = [];
    hosts.forEach(function (h) {
      var isOpen = !!ST.openHosts[h.id] || !!ST.q;
      var stChip = h.maint ? chip("maint", "Planned Maint") :
        h.state === "down" ? chip("crit", h.raw_state === "disconnected" ? "Disconnected" : "Not Responding") :
        h.state === "warn" ? chip("warn", "Warn") :
        h.state === "ok" ? chip("ok", "Connected") : chip("unknown", "Not read");
      var dsNames = h.datastores || [];
      hierRows.push(el("tr", "r-" + (h.state || "ok"), [
        el("td", "", [stChip, h.unmanaged ? sub2("Unmgd: " + h.unmanaged.left_text) : null]),
        el("td", "", [
          el("strong", "vn-mono", h.name),
          h.build_drift ? el("span", "", [" ", chip("warn", "Drift")]) : null,
          sub2([h.cluster, h.ip, h.build].filter(Boolean).join(" · "))
        ]),
        el("td", "num", [
          el("span", "", h.state === "down" ? "DOWN" : ((h.cpu != null ? Math.round(h.cpu) + "%" : "—") + " / " + (h.mem != null ? Math.round(h.mem) + "%" : "—")), {"data-vn-flash": "1"}),
          sub2(h.alarms && h.alarms.length ? (h.alarms.length + " alarm(s)") : "0 alarms")
        ]),
        el("td", "", [
          el("button", "vn-disc-btn", (isOpen ? "▾ " : "▸ ") + dsNames.length + " DS · " + h.vm_count + " VMs", {
            type: "button",
            "aria-expanded": isOpen ? "true" : "false",
            "data-act": "toggle-host",
            "data-host-id": h.id,
            title: isOpen ? "Collapse host datastores" : "Expand host datastores"
          })
        ])
      ], {"data-vn-key": "hrow:" + h.id}));
      if (isOpen) {
        var dsSubRows = [];
        dsNames.forEach(function (dn) {
          var ds = allDsByVcName[JSON.stringify([h.vc, dn])];
          if (!ds) return;
          var dk = JSON.stringify([h.id, ds.id]);
          var dsOpen = !!ST.openDs[dk];
          var bk = ds.backed_by || {};
          var bkNode = bk.matched
            ? el("div", "", [
                chip("info", bk.protocol || ds.type || "ONTAP"), " ",
                el("strong", "vn-mono", [bk.cluster, bk.svm, bk.volume, bk.lun].filter(Boolean).join(" / ")),
                sub2(ds.proof || bk.proof || "")
              ])
            : el("div", "", [
                chip("unknown", "Not verified", {title: bk.reason || "No live ONTAP backing match"}),
                sub2(bk.reason || "No live ONTAP match")
              ]);
          dsSubRows.push(el("tr", "r-" + (ds.sev || "unknown"), [
            el("td", "", [
              chip(ds.sev || "unknown", ds.used_pct != null ? ds.used_pct.toFixed(1) + "%" : "Unknown"),
              sub2(ds.days_text || "—")
            ]),
            el("td", "", [el("strong", "vn-mono", ds.name), sub2(ds.free_text + " free / " + ds.size_text)]),
            el("td", "", [bkNode]),
            el("td", "", [el("div", "vn-row", [
              el("button", "vn-disc-btn", (dsOpen ? "▾ " : "▸ ") + ds.vm_count + " VMs", {
                type: "button", "aria-expanded": dsOpen ? "true" : "false",
                "data-act": "toggle-ds", "data-ds-key": dk,
                title: dsOpen ? "Hide VMs on datastore" : "Show VMs on datastore"
              }),
              el("button", "vn-btn sm", "Chain →", {
                type: "button", "data-act": "wb", "data-wb-kind": "ds", "data-wb-id": ds.id,
                title: "Trace blast radius for " + ds.name
              })
            ])])
          ], {"data-vn-key": "dsrow:" + dk}));
          if (dsOpen) {
            var vmChips = (ds.vms || []).length ? (ds.vms || []).map(function (v) {
              return chip(v.ad_dc ? "ad" : (v.pri === "P1" ? "crit" : "info"), v.name + " [" + v.pri + " · " + v.svc + " · " + v.power + "]");
            }) : [el("span", "vn-muted", "0 workloads recorded on this datastore.")];
            dsSubRows.push(el("tr", "vn-sub-row", [
              el("td", "", [el("div", "vn-row", [el("strong", "", "Workloads on " + ds.name + ":")].concat(vmChips))], {colSpan: "4"})
            ], {"data-vn-key": "dsvms:" + dk}));
          }
        });
        var subTbl = dsNames.length
          ? el("table", "vn-tbl", [
              el("thead", "", el("tr", "", [
                el("th", "vn-w-14", "Used"),
                el("th", "vn-w-26", "Datastore"),
                el("th", "vn-w-36", "Backed by (ONTAP live)"),
                el("th", "vn-w-24", "VMs & Trace")
              ])),
              el("tbody", "", dsSubRows)
            ])
          : el("span", "vn-muted", "No datastores mounted on this host.");
        hierRows.push(el("tr", "vn-sub-row", [el("td", "", [subTbl], {colSpan: "4"})], {"data-vn-key": "hsub:" + h.id}));
      }
    });

    var hierPanel = el("div", "vn-panel", [
      el("div", "vn-panel-hd", [
        el("h2", "", 'ESXi Hosts → Datastores → VMs (with live ONTAP "Backed by")'),
        el("div", "vn-panel-meta", [
          makeExpandLink("vi"),
          chip("", "Click ▸ to expand"),
          el("button", "vn-btn sm", "Expand / Collapse All", {type: "button", "data-act": "toggle-all-hosts", title: "Expand or collapse all ESXi host rows"})
        ])
      ]),
      el("div", "vn-panel-bd", [
        hosts.length
          ? el("table", "vn-tbl", [
              el("thead", "", el("tr", "", [
                el("th", "vn-w-18", "State"),
                el("th", "vn-w-40", "ESXi Host"),
                el("th", "vn-w-18 num", "CPU / Mem"),
                el("th", "vn-w-24", "Datastores / VMs")
              ])),
              el("tbody", "", hierRows)
            ])
          : el("p", "vn-muted", "No ESXi hosts read.")
      ])
    ], {"data-vn-key": "vi:hier"});

    /* 3. Datastores Days-to-Full + ESXi Build Drift vs Majority */
    var dsForecastPanel = el("div", "vn-panel", [
      el("div", "vn-panel-hd", [
        el("h2", "", "Datastores Days-to-Full Forecast"),
        el("div", "vn-panel-meta", [chip("", "Limits: " + Math.round(vmw.ds_warn || 85) + "% warn / " + Math.round(vmw.ds_crit || 95) + "% crit")])
      ]),
      el("div", "vn-panel-bd", dss.length ? dss.map(function (ds) {
        return el("div", "vn-cap-item", [
          el("div", "vn-between", [
            el("span", "", [el("strong", "vn-mono", ds.name), el("span", "vn-muted", " (" + ds.type + ")")]),
            chip(ds.sev, (ds.days_text || "—") + (ds.growth_text && ds.growth_text !== "—" ? " · " + ds.growth_text : ""))
          ]),
          meterBox(ds.used_pct, ds.warn || 85, ds.crit || 95, ds.sev, ds.free_text + " free of " + ds.size_text + " · lim " + Math.round(ds.warn || 85) + "/" + Math.round(ds.crit || 95) + "%")
        ], {"data-vn-key": "vi-dsf:" + ds.id});
      }) : [el("p", "vn-muted", "No datastores read.")])
    ], {"data-vn-key": "vi:dsf"});

    var buildBaseTxt = vmw.build_baseline ? ("Majority: " + vmw.build_baseline + " (" + vmw.build_majority_count + "/" + vmw.build_total_with_ver + ")") : "No build baseline read";
    var driftPanel = el("div", "vn-panel", [
      el("div", "vn-panel-hd", [
        el("h2", "", "ESXi Build Drift vs Majority"),
        el("div", "vn-panel-meta", [chip(vmw.build_drift_count ? "warn" : "ok", buildBaseTxt)])
      ]),
      el("div", "vn-panel-bd", [
        hosts.length
          ? el("table", "vn-tbl", [
              el("thead", "", el("tr", "", [
                el("th", "vn-w-30", "Host"),
                el("th", "vn-w-42", "ESXi Build"),
                el("th", "vn-w-28", "Drift")
              ])),
              el("tbody", "", hosts.map(function (h) {
                return el("tr", h.build_drift ? "r-warn" : "", [
                  el("td", "", [el("strong", "vn-mono", h.short), sub2(h.cluster)]),
                  el("td", "vn-mono", h.build || "—"),
                  el("td", "", chip(h.build_drift ? "warn" : (vmw.build_baseline ? "ok" : "unknown"), h.build_drift ? "DRIFT" : (vmw.build_baseline ? "Majority" : "Not read")))
                ], {"data-vn-key": "drift:" + h.id});
              }))
            ])
          : el("p", "vn-muted", "No hosts read.")
      ])
    ], {"data-vn-key": "vi:drift"});

    /* 4. Host Alarms + Orphaned VMs */
    var alarmsPanel = el("div", "vn-panel", [
      el("div", "vn-panel-hd", [
        el("h2", "", "Host Alarms"),
        el("div", "vn-panel-meta", [chip("maint", "Planned maintenance alarms suppressed")])
      ]),
      el("div", "vn-panel-bd", [
        hostAlarms.length
          ? el("table", "vn-tbl", [
              el("thead", "", el("tr", "", [
                el("th", "vn-w-16", "Sev"),
                el("th", "vn-w-30", "Host"),
                el("th", "vn-w-40", "Triggered Alarm"),
                el("th", "vn-w-14 num", "Age")
              ])),
              el("tbody", "", hostAlarms.map(function (a, i) {
                return el("tr", "r-" + a.sev, [
                  el("td", "", chip(a.sev, a.sev === "crit" ? "RED" : "YELLOW")),
                  el("td", "", [el("strong", "vn-mono", a.short), sub2(a.cluster)]),
                  el("td", "", a.alarm),
                  el("td", "num", a.age || "Active")
                ], {"data-vn-key": "halm:" + a.host + ":" + a.alarm + ":" + i});
              }))
            ])
          : el("p", "vn-muted", "No active host alarms.")
      ])
    ], {"data-vn-key": "vi:alarms"});

    var orphanPanel = el("div", "vn-panel", [
      el("div", "vn-panel-hd", [
        el("h2", "", "Orphaned & Inaccessible VMs"),
        el("div", "vn-panel-meta", [chip(orphans.length ? "crit" : "ok", orphans.length + " found")])
      ]),
      el("div", "vn-panel-bd", [
        orphans.length
          ? el("table", "vn-tbl", [
              el("thead", "", el("tr", "", [
                el("th", "vn-w-34", "VM"),
                el("th", "vn-w-22", "State"),
                el("th", "vn-w-22", "Host"),
                el("th", "vn-w-22", "Datastore")
              ])),
              el("tbody", "", orphans.map(function (v) {
                return el("tr", "r-crit", [
                  el("td", "", [el("strong", "vn-mono", v.name), sub2(v.power)]),
                  el("td", "", chip("crit", v.conn_label || v.conn)),
                  el("td", "vn-mono", v.host || "—"),
                  el("td", "vn-mono", (v.datastores || []).join(", ") || "—")
                ], {"data-vn-key": "orph:" + v.vc + ":" + v.name});
              }))
            ])
          : el("p", "vn-muted", "No orphaned or inaccessible VMs detected.")
      ])
    ], {"data-vn-key": "vi:orphans"});

    return el("div", "vn-stack", [
      clPanel,
      hierPanel,
      el("div", "vn-grid2", [dsForecastPanel, driftPanel], {"data-vn-key": "vi:g1"}),
      el("div", "vn-grid2", [alarmsPanel, orphanPanel], {"data-vn-key": "vi:g2"})
    ], {"data-vn-key": "tab:vmware"});
  }

  /* ---------------- TAB 3: NETAPP ---------------- */
  function unreadBadge(errors, unreadLabel) {
    var n = Array.isArray(errors) ? errors.length : 0;
    if (!n) return null;
    var lbl = unreadLabel || (n === 1 ? "1 cluster not read" : (n + " clusters not read"));
    return chip("unknown", lbl, {title: errors.join("; ")});
  }

  function renderNetApp() {
    var d = ST.data;
    var na = d.netapp || {};
    var aggrs = (na.aggregates || []).filter(function (a) { return matchesFilter(a); });
    var allVols = (na.volumes || []).filter(function (v) { return matchesFilter(v); });
    var sm = (na.snapmirror || []).filter(function (s) { return matchesFilter(s); });
    var nodes = (na.nodes || []).filter(function (n) { return matchesFilter(n); });
    var disks = na.disks || {available: false, rows: [], min_spares: 2, errors: []};
    var diskRows = (disks.rows || []).filter(function (r) { return matchesFilter(r); });
    var ems = na.ems || {available: false, rows: [], counts: {events: 0, kinds: 0, hours: 24}, errors: []};
    var emsRows = (ems.rows || []).filter(function (e) { return matchesFilter(e); });
    var vers = (na.versions || []).filter(function (v) { return matchesFilter(v); });
    var perf = na.perf || {available: false, rows: [], errors: []};
    var perfRows = (perf.rows || []).filter(function (p) { return matchesFilter(p); });

    if (!na.configured && !aggrs.length && !allVols.length && !emsRows.length) {
      return el("div", "vn-panel", [
        el("div", "vn-panel-hd", [el("h2", "", "NetApp ONTAP Storage")]),
        el("div", "vn-panel-bd", [el("p", "vn-muted", na.why || "No NetApp ONTAP live feed or report database configured.")])
      ], {"data-vn-key": "tab:netapp"});
    }

    /* 1. Aggregates Capacity & Days-to-Full */
    var aggrLimHdr = "Warn " + Math.round(na.aggr_warn || 85) + "% · Crit " + Math.round(na.aggr_crit || 97) + "% · Expand hard limit " + Math.round(na.aggr_max_pct || 97) + "%";
    var aggrPanel = el("div", "vn-panel", [
      el("div", "vn-panel-hd", [
        el("h2", "", "Aggregates Capacity & Days-to-Full"),
        el("div", "vn-panel-meta", [chip("", aggrLimHdr)])
      ]),
      el("div", "vn-panel-bd", [
        aggrs.length
          ? el("table", "vn-tbl", [
              el("thead", "", el("tr", "", [
                el("th", "vn-w-24", "Aggregate"),
                el("th", "vn-w-32", "Used % & Limits"),
                el("th", "vn-w-14 num", "Free / Size"),
                el("th", "vn-w-14 num vn-hide-800", "Growth"),
                el("th", "vn-w-16", "Days to Full")
              ])),
              el("tbody", "", aggrs.map(function (a) {
                var aWarn = a.warn != null ? a.warn : (na.aggr_warn || 85);
                var aCrit = a.crit != null ? a.crit : (na.aggr_crit || na.aggr_max_pct || 97);
                var aMax = a.expand_max_pct != null ? a.expand_max_pct : (na.aggr_max_pct || 97);
                return el("tr", "r-" + (a.sev || "unknown"), [
                  el("td", "", [el("strong", "vn-mono", a.name), sub2(a.node + " · " + a.cluster), a.stale_label ? sub2(a.stale_label) : null]),
                  el("td", "", meterBox(a.pct, aWarn, aCrit, a.sev, "lim " + Math.round(aWarn) + "/" + Math.round(aCrit) + "%")),
                  el("td", "num", [a.free_text, sub2("of " + a.size_text)]),
                  el("td", "num vn-hide-800", a.growth_text || "—"),
                  el("td", "", [
                    chip(a.sev || "unknown", a.pct == null ? "Unknown" : (a.days_text || "—")),
                    a.expand_blocked ? sub2("Past " + Math.round(aMax) + "% expand limit")
                      : (a.d97 != null ? sub2(Math.round(a.d97) + "d to " + Math.round(aMax) + "%") : null)
                  ])
                ], {"data-vn-key": "aggr:" + a.id});
              }))
            ])
          : el("p", "vn-muted", "No NetApp aggregates read.")
      ])
    ], {"data-vn-key": "na:aggrs"});

    /* 2. Volumes & LUNs (A1 plain link, A3 ALL verified datastores, A4 worst LUN state + "N LUNs", A6 Unknown) */
    var focusVols = allVols.filter(function (v) { return v.ds_id || v.sev !== "ok" || v.snap_overflow || v.lun_sev === "crit" || (v.days != null && v.days <= 90); });
    var shownVols = (ST.showAllVols || ST.q || !focusVols.length) ? allVols : focusVols;
    var toggleVolsBtn = allVols.length > focusVols.length && focusVols.length > 0
      ? el("button", "vn-btn sm", ST.showAllVols ? ("Show focus (" + focusVols.length + ")") : ("Show all " + allVols.length), {
          type: "button", "data-act": "toggle-all-vols", title: "Toggle between focus volumes and all volumes"
        })
      : null;

    var volPanel = el("div", "vn-panel", [
      el("div", "vn-panel-hd", [
        el("h2", "", "Volumes & LUNs: Runway & Snapshot Reserve"),
        el("div", "vn-panel-meta", [
          makeExpandLink("na"),
          na.snap_overflow_count > 0 ? chip("crit", na.snap_overflow_count + " Snap Reserve Overflow" + (na.snap_overflow_count === 1 ? "" : "s")) : chip("ok", "0 Snap Overflows"),
          toggleVolsBtn
        ])
      ]),
      el("div", "vn-panel-bd", [
        shownVols.length
          ? el("table", "vn-tbl", [
              el("thead", "", el("tr", "", [
                el("th", "vn-w-22", "Volume / SVM"),
                el("th", "vn-w-24", "Used % & Runway"),
                el("th", "vn-w-16", "LUNs"),
                el("th", "vn-w-16", "Snap Reserve"),
                el("th", "vn-w-22", "Verified Datastores / Aggr")
              ])),
              el("tbody", "", shownVols.map(function (v) {
                var vDss = (Array.isArray(v.datastores) && v.datastores.length)
                  ? v.datastores
                  : (v.ds_id ? [{id: v.ds_id, name: v.ds_name}] : []);
                var dsCell;
                if (vDss.length) {
                  var dsBtns = vDss.map(function (ld) {
                    return el("button", "vn-disc-btn", ld.name + " →", {
                      type: "button",
                      "data-act": "wb", "data-wb-kind": "ds", "data-wb-id": ld.id,
                      "data-vn-key": "vds:" + ld.id,
                      title: "Trace blast radius for " + ld.name
                    });
                  });
                  dsCell = [el("div", "vn-row", dsBtns), sub2(v.aggr || "—")];
                } else {
                  dsCell = [el("span", "vn-muted", "No verified datastore"), sub2(v.aggr || "—")];
                }
                var lunCount = v.lun_count != null ? v.lun_count : ((v.luns || []).length);
                var lunCell;
                if (lunCount > 0) {
                  var lunLbl = v.lun_label || (lunCount === 1 ? "1 LUN" : (lunCount + " LUNs"));
                  var lunBadgeTxt = v.lun_state ? (lunLbl + " · " + v.lun_state) : lunLbl;
                  lunCell = [
                    chip(v.lun_sev || "unknown", lunBadgeTxt, {title: (v.lun_states || []).map(function (ls) { return ls.name + ": " + ls.state; }).join(", ") || lunBadgeTxt}),
                    sub2((v.luns || []).join(", "))
                  ];
                } else {
                  lunCell = [el("span", "vn-muted", "—")];
                }
                var snapTxt = v.snap_pct != null ? (v.snap_pct.toFixed(0) + "%") : "Not read";
                var vWarn = v.warn != null ? v.warn : (na.vol_warn || 85);
                var vCrit = v.crit != null ? v.crit : (na.vol_crit || 95);
                return el("tr", "r-" + (v.sev || "unknown"), [
                  el("td", "", [el("strong", "vn-mono", v.name), sub2([v.svm, v.proto].filter(Boolean).join(" · ")), v.stale_label ? sub2(v.stale_label) : null]),
                  el("td", "", meterBox(v.pct, vWarn, vCrit, v.sev, (v.days_text || "—") + (v.growth_text && v.growth_text !== "—" ? " · " + v.growth_text : ""))),
                  el("td", "", lunCell),
                  el("td", "", [chip(v.snap_sev || "unknown", snapTxt), sub2(v.snap_note || "")]),
                  el("td", "", dsCell)
                ], {"data-vn-key": "vol:" + v.id});
              }))
            ])
          : el("p", "vn-muted", "No volumes match the current filter.")
      ])
    ], {"data-vn-key": "na:vols"});

    /* 3. SnapMirror Lag & Health + Top-10 Latency/IOPS */
    var smPanel = el("div", "vn-panel", [
      el("div", "vn-panel-hd", [
        el("h2", "", "SnapMirror Lag & Health"),
        el("div", "vn-panel-meta", [chip("", sm.length + " relationship" + (sm.length === 1 ? "" : "s"))])
      ]),
      el("div", "vn-panel-bd", [
        sm.length
          ? el("table", "vn-tbl", [
              el("thead", "", el("tr", "", [
                el("th", "vn-w-42", "Source → Destination"),
                el("th", "vn-w-20", "State"),
                el("th", "vn-w-20 num", "Lag / Limit"),
                el("th", "vn-w-18", "Health")
              ])),
              el("tbody", "", sm.map(function (s) {
                var smHealthLbl = s.health_label || (
                  s.healthy === false || /broken/i.test(s.state || "") ? "BROKEN" :
                  s.sev === "crit" ? "Lagging (crit)" :
                  s.sev === "warn" ? "Lagging" :
                  (s.sev === "ok" && s.healthy === true) ? "Healthy" : "Unknown"
                );
                return el("tr", "r-" + (s.sev || "unknown"), [
                  el("td", "vn-mono", [s.src, sub2("→ " + s.dst)]),
                  el("td", "", [s.state, s.why ? sub2(s.why) : null]),
                  el("td", "num", [el("strong", "", s.lag_text || "—", {"data-vn-flash": "1"}), sub2("lim " + (s.limit_text || "24h"))]),
                  el("td", "", chip(s.sev || "unknown", smHealthLbl))
                ], {"data-vn-key": "sm:" + s.id});
              }))
            ])
          : el("p", "vn-muted", "No SnapMirror relationships reported.")
      ])
    ], {"data-vn-key": "na:sm"});

    var perfPanel = null;
    if (perf.available && (perfRows.length || (perf.errors && perf.errors.length))) {
      var isLat = ST.perfMode === "lat";
      var latW = perf.lat_warn_ms || 15;
      var latC = perf.lat_crit_ms || 25;
      var sortedP = perfRows.slice().sort(function (a, b) {
        var av = isLat ? (a.lat != null ? a.lat : -1) : (a.iops != null ? a.iops : -1);
        var bv = isLat ? (b.lat != null ? b.lat : -1) : (b.iops != null ? b.iops : -1);
        return bv - av;
      }).slice(0, perf.top_n || 10);
      var maxIops = Math.max(1000, sortedP.reduce(function (m, r) { return Math.max(m, r.iops != null ? r.iops : 0); }, 0));
      var maxLat = Math.max(latC + 10, sortedP.reduce(function (m, r) { return Math.max(m, r.lat != null ? r.lat : 0); }, 0));
      var pSeg = el("div", "vn-seg", [["lat", "Latency (ms)"], ["iops", "IOPS"]].map(function (pair) {
        return el("button", "", pair[1], {
          type: "button",
          "aria-pressed": ST.perfMode === pair[0] ? "true" : "false",
          "data-act": "perf-mode", "data-perf-mode": pair[0],
          title: "Sort top volumes by " + pair[1]
        });
      }));
      var pRowsEls = [];
      if (sortedP.length) {
        pRowsEls.push(el("div", "vn-muted", isLat
          ? ("Threshold markers: " + latW + " ms warn / " + latC + " ms crit (scale 0–" + Math.ceil(maxLat) + " ms)")
          : ("Top " + sortedP.length + " by IOPS (scale 0–" + maxIops.toLocaleString() + " IOPS)")));
        sortedP.forEach(function (p) {
          var hasVal = isLat ? (p.lat != null) : (p.iops != null);
          var pctVal = !hasVal ? 0 : (isLat ? Math.min(100, (p.lat / maxLat) * 100) : Math.min(100, (p.iops / maxIops) * 100));
          var wPos = (latW / maxLat) * 100;
          var cPos = (latC / maxLat) * 100;
          var svgKids = [svgEl("rect", {x: "0", y: "2", width: "100", height: "8", rx: "2", class: "vn-meter-bg"})];
          if (hasVal && pctVal > 0) {
            svgKids.push(svgEl("rect", {x: "0", y: "2", width: pctVal.toFixed(1), height: "8", rx: "2", class: "vn-meter-fill " + (isLat ? p.sev : "ok")}));
          }
          if (isLat) {
            svgKids.push(
              svgEl("line", {x1: wPos.toFixed(1), y1: "0", x2: wPos.toFixed(1), y2: "12", class: "vn-meter-mw"}),
              svgEl("line", {x1: cPos.toFixed(1), y1: "0", x2: cPos.toFixed(1), y2: "12", class: "vn-meter-mc"})
            );
          }
          var mainTxt = isLat ? (p.lat != null ? (p.lat.toFixed(1) + " ms") : "Unknown") : (p.iops != null ? p.iops.toLocaleString() : "Unknown");
          var subTxt = isLat ? (p.iops != null ? (p.iops.toLocaleString() + " IOPS") : "—") : (p.mbs != null ? (p.mbs + " MB/s") : "—");
          pRowsEls.push(el("div", "vn-perf-row", [
            el("div", "", [el("strong", "vn-mono", p.vol), sub2(p.ds || "—")]),
            svgEl("svg", {viewBox: "0 0 100 12", preserveAspectRatio: "none", class: "vn-meter-svg"}, svgKids),
            el("div", "num", [el("strong", "", mainTxt), sub2(subTxt)])
          ], {"data-vn-key": "perf:" + p.cluster + ":" + p.svm + ":" + p.vol}));
        });
      }
      if (perf.errors && perf.errors.length) {
        pRowsEls.push(el("p", "vn-muted", "Not read: " + perf.errors.join("; ")));
      }
      perfPanel = el("div", "vn-panel", [
        el("div", "vn-panel-hd", [
          el("h2", "", "Top-10 Volume Latency & IOPS"),
          el("div", "vn-panel-meta", [unreadBadge(perf.errors, perf.unread_label), pSeg])
        ]),
        el("div", "vn-panel-bd", pRowsEls)
      ], {"data-vn-key": "na:perf"});
    }

    /* 4. HA Readiness + Failed Disks / Spares + ONTAP Version Drift */
    var diskUnread = unreadBadge(disks.errors, disks.unread_label);
    var haPanel = el("div", "vn-panel", [
      el("div", "vn-panel-hd", [
        el("h2", "", "HA Readiness & Failed Disks / Spares"),
        el("div", "vn-panel-meta", [chip("", "Min spares: " + (disks.min_spares || 2)), diskUnread])
      ]),
      el("div", "vn-panel-bd", [
        nodes.length
          ? el("table", "vn-tbl", [
              el("thead", "", el("tr", "", [
                el("th", "vn-w-30", "Node / Partner"),
                el("th", "vn-w-26", "State"),
                el("th", "vn-w-26", "HA Takeover"),
                el("th", "vn-w-18", "Status")
              ])),
              el("tbody", "", nodes.map(function (n) {
                return el("tr", "r-" + (n.sev || "unknown"), [
                  el("td", "", [el("strong", "vn-mono", n.node), sub2("↔ " + (n.partner || "—") + " · " + n.cluster)]),
                  el("td", "", [n.state, n.up_days != null ? sub2("Up " + n.up_days + "d") : null]),
                  el("td", "", n.takeover || "Not read"),
                  el("td", "", chip(n.sev || "unknown", n.sev === "ok" ? "OK" : (n.sev || "unknown").toUpperCase()))
                ], {"data-vn-key": "node:" + n.cluster + ":" + n.node});
              }))
            ])
          : el("p", "vn-muted", "No ONTAP nodes read."),
        disks.available && diskRows.length
          ? el("table", "vn-tbl", [
              el("thead", "", el("tr", "", [
                el("th", "vn-w-36", "Disks by Node"),
                el("th", "vn-w-18 num", "Failed"),
                el("th", "vn-w-18 num", "Rebuild"),
                el("th", "vn-w-14 num", "Spares"),
                el("th", "vn-w-14", "State")
              ])),
              el("tbody", "", diskRows.map(function (dk) {
                return el("tr", "r-" + (dk.sev || "unknown"), [
                  el("td", "", [el("strong", "vn-mono", dk.node), dk.why ? sub2(dk.why) : sub2(dk.cluster)]),
                  el("td", "num", dk.failed > 0 ? chip("crit", String(dk.failed)) : "0"),
                  el("td", "num", String(dk.rebuild)),
                  el("td", "num", dk.spares < (disks.min_spares || 2) ? chip("warn", String(dk.spares)) : String(dk.spares)),
                  el("td", "", chip(dk.sev || "unknown", dk.sev === "ok" ? "OK" : (dk.sev || "unknown").toUpperCase()))
                ], {"data-vn-key": "disk:" + dk.cluster + ":" + dk.node});
              }))
            ])
          : el("p", "vn-muted", (disks.errors && disks.errors.length)
              ? ("Not read: " + disks.errors.join("; "))
              : "Disks & spares require NetApp - refresh volume list with ontap_live_health enabled in the report DB.")
      ])
    ], {"data-vn-key": "na:ha"});

    var verBaseTxt = na.version_baseline ? ("Baseline: " + na.version_baseline) : "No version baseline";
    var verPanel = el("div", "vn-panel", [
      el("div", "vn-panel-hd", [
        el("h2", "", "ONTAP Version Drift"),
        el("div", "vn-panel-meta", [chip(na.version_drift_count ? "warn" : "ok", verBaseTxt)])
      ]),
      el("div", "vn-panel-bd", [
        vers.length
          ? el("table", "vn-tbl", [
              el("thead", "", el("tr", "", [
                el("th", "vn-w-30", "Cluster"),
                el("th", "vn-w-36", "ONTAP Version"),
                el("th", "vn-w-34", "Status")
              ])),
              el("tbody", "", vers.map(function (v) {
                return el("tr", v.drift ? "r-warn" : "", [
                  el("td", "", [el("strong", "vn-mono", v.cluster), sub2(v.nodes || "")]),
                  el("td", "vn-mono", v.version),
                  el("td", "", [chip(v.sev, v.drift ? "DRIFT" : "Baseline"), " ", v.note || ""])
                ], {"data-vn-key": "ver:" + v.cluster});
              }))
            ])
          : el("p", "vn-muted", "No ONTAP cluster versions reported.")
      ])
    ], {"data-vn-key": "na:ver"});

    /* 5. ONTAP EMS Events (A8: severity = worst KNOWN; unread clusters shown separately and NEVER lower it) */
    var emsHours = Math.round((ems.counts && ems.counts.hours) || 24);
    var emsEventsCnt = (ems.counts && ems.counts.events) || emsRows.length;
    var emsHasCrit = emsRows.some(function (e) { return e.sev === "crit"; });
    var emsFailed = ems.errors ? ems.errors.length : 0;
    var emsKnownSev = emsHasCrit ? "crit" : (emsRows.length ? "warn" : ((!ems.available || emsFailed) ? "unknown" : "ok"));
    var emsBadgeTxt = !ems.available ? "Not read" : (emsRows.length ? (emsEventsCnt + " event" + (emsEventsCnt === 1 ? "" : "s")) : (emsFailed ? "Unknown" : "0 errors"));
    var emsUnread = unreadBadge(ems.errors, ems.unread_label);

    var emsKids = [];
    if (ems.available) {
      if (emsRows.length) {
        emsKids.push(el("table", "vn-tbl", [
          el("thead", "", el("tr", "", [
            el("th", "vn-w-16", "Time"),
            el("th", "vn-w-28", "Event"),
            el("th", "vn-w-14", "Severity"),
            el("th", "vn-w-42", "What ONTAP said")
          ])),
          el("tbody", "", emsRows.map(function (e, idx) {
            var metaParts = [e.node || e.cluster];
            if (e.n > 1) metaParts.push(e.n + "×");
            if (e.cluster && e.node && e.cluster !== e.node) metaParts.push(e.cluster);
            return el("tr", "r-" + (e.sev || "warn"), [
              el("td", "vn-mono", e.shown || e.t || "—"),
              el("td", "", [el("strong", "vn-mono", e.ev || "—"), sub2(metaParts.filter(Boolean).join(" · "))]),
              el("td", "", chip(e.sev || "warn", e.sev_label || "Error")),
              el("td", "", e.msg || "—")
            ], {"data-vn-key": "ems:" + (e.cluster || "") + ":" + (e.node || "") + ":" + (e.ev || "") + ":" + idx});
          }))
        ]));
      } else if (!emsFailed) {
        emsKids.push(el("p", "vn-muted", "No emergency, alert or error events in the last " + emsHours + "h."));
      }
      if (emsFailed) {
        emsKids.push(el("p", "vn-muted", "Not read: " + ems.errors.join("; ")));
      }
      emsKids.push(el("div", "vn-sub2", "Emergency, alert and error events (ontap_ems_hours); same event on the same node grouped."));
    } else {
      emsKids.push(el("p", "vn-muted", "EMS events require NetApp - refresh volume list with ontap_live_health enabled in the report DB."));
    }
    var emsPanel = el("div", "vn-panel", [
      el("div", "vn-panel-hd", [
        el("h2", "", "ONTAP Errors (EMS, last " + emsHours + "h)"),
        el("div", "vn-panel-meta", [
          chip(emsKnownSev, emsBadgeTxt, {"data-ems-sev": emsKnownSev, title: "Worst known EMS severity across read clusters"}),
          emsUnread
        ])
      ]),
      el("div", "vn-panel-bd", emsKids)
    ], {id: "vn-ems-panel", "data-vn-key": "na:ems"});

    var midSection = perfPanel ? el("div", "vn-grid2", [smPanel, perfPanel], {"data-vn-key": "na:mid"}) : smPanel;
    return el("div", "vn-stack", [
      aggrPanel,
      volPanel,
      midSection,
      el("div", "vn-grid2", [haPanel, verPanel], {"data-vn-key": "na:bot"}),
      emsPanel
    ], {"data-vn-key": "tab:netapp"});
  }

  /* ---------------- TAB 4: WHAT BREAKS (A3 multi-ds, A7 site-scoped totals & zero Teams share) ---------------- */
  function renderWhatBreaks() {
    var d = ST.data;
    var rawAggrs = (d.netapp && d.netapp.aggregates) || [];
    var rawVols = (d.netapp && d.netapp.volumes) || [];
    var rawDss = d.datastores || [];
    var hosts = allHosts().filter(matchesSiteOnly);

    var aggrs = rawAggrs.filter(matchesSiteOnly);
    var vols = rawVols.filter(matchesSiteOnly);
    var dss = rawDss.filter(matchesSiteOnly);

    if (!aggrs.length && !vols.length && !dss.length) {
      return el("div", "vn-panel", [
        el("div", "vn-panel-hd", [el("h2", "", '⚡ "What Breaks" Dependency Chain')]),
        el("div", "vn-panel-bd", [el("p", "vn-muted", (ST.q || (ST.site && ST.site !== "ALL"))
          ? "No dependency chains match the current site or search filter."
          : "No VMware datastores or NetApp volumes read yet to build the chain.")])
      ], {"data-vn-key": "tab:whatbreaks"});
    }

    var selValid = ST.wbSel && (
      (ST.wbSel.kind === "ds" && dss.some(function (x) { return x.id === ST.wbSel.id; })) ||
      (ST.wbSel.kind === "vol" && vols.some(function (x) { return x.id === ST.wbSel.id; })) ||
      (ST.wbSel.kind === "aggr" && aggrs.some(function (x) { return x.id === ST.wbSel.id; }))
    );
    if (!selValid) {
      var hot = d.what_breaks && d.what_breaks.hottest;
      if (ST.q) {
        var matchDs = dss.find(function (x) { return matchesFilter(x); });
        var matchVol = vols.find(function (x) { return matchesFilter(x); });
        var matchAg = aggrs.find(function (x) { return matchesFilter(x); });
        if (matchDs) ST.wbSel = {kind: "ds", id: matchDs.id};
        else if (matchVol) ST.wbSel = {kind: "vol", id: matchVol.id};
        else if (matchAg) ST.wbSel = {kind: "aggr", id: matchAg.id};
        else return el("p", "vn-muted", "No dependency chains match the current search.", {"data-vn-key": "tab:whatbreaks"});
      } else if (hot && hot.ds_id && dss.some(function (x) { return x.id === hot.ds_id; })) ST.wbSel = {kind: "ds", id: hot.ds_id};
      else if (dss.length) ST.wbSel = {kind: "ds", id: dss[0].id};
      else if (vols.length) ST.wbSel = {kind: "vol", id: vols[0].id};
      else if (aggrs.length) ST.wbSel = {kind: "aggr", id: aggrs[0].id};
    }

    var sel = ST.wbSel;
    var activeAggrs = {}, activeVols = {}, activeDs = {};
    function markVolDatastores(v) {
      if (v.ds_id) activeDs[v.ds_id] = true;
      (v.ds_ids || []).forEach(function (id) { if (id) activeDs[id] = true; });
    }
    if (sel.kind === "aggr") {
      activeAggrs[sel.id] = true;
      var agObj = aggrs.find(function (a) { return a.id === sel.id; });
      vols.forEach(function (v) {
        if (v.aggr_id === sel.id || (agObj && v.aggr === agObj.name && v.cluster === agObj.cluster)) {
          activeVols[v.id] = true;
          markVolDatastores(v);
        }
      });
      dss.forEach(function (ds) {
        var dsCl = (ds.backed_by && ds.backed_by.cluster) || "";
        if (ds.aggr_id === sel.id || (agObj && ds.aggr_name === agObj.name && dsCl && dsCl === agObj.cluster)) activeDs[ds.id] = true;
      });
    } else if (sel.kind === "vol") {
      var vObj = vols.find(function (v) { return v.id === sel.id; });
      if (vObj) {
        activeVols[vObj.id] = true;
        if (vObj.aggr_id) activeAggrs[vObj.aggr_id] = true;
        markVolDatastores(vObj);
        dss.forEach(function (ds) { if (ds.vol_id === vObj.id) activeDs[ds.id] = true; });
      }
    } else {
      var dObj = dss.find(function (ds) { return ds.id === sel.id; }) || dss[0];
      if (dObj) {
        ST.wbSel = {kind: "ds", id: dObj.id};
        sel = ST.wbSel;
        activeDs[dObj.id] = true;
        if (dObj.vol_id) activeVols[dObj.vol_id] = true;
        if (dObj.aggr_id) activeAggrs[dObj.aggr_id] = true;
      }
    }

    /* Totals strictly match the site-filtered datastores displayed in column 4 */
    var linkedDsList = dss.filter(function (ds) { return !!activeDs[ds.id]; });
    var uniqVms = new Map();
    var maxVms = 0, maxP1 = 0, incomplete = false;
    linkedDsList.forEach(function (ds) {
      var identified = 0;
      (ds.vms || []).forEach(function (v) {
        if (!v.id) return;
        identified++;
        var key = JSON.stringify([ds.vc, v.id]);
        uniqVms.set(key, uniqVms.get(key) || v.pri === "P1");
      });
      maxVms = Math.max(maxVms, ds.vm_count || 0);
      maxP1 = Math.max(maxP1, ds.p1_count || 0);
      if (identified < ds.vm_count) incomplete = true;
    });
    var prefix = incomplete ? "at least " : "";
    var totVms = prefix + Math.max(uniqVms.size, maxVms);
    var totP1 = prefix + Math.max(Array.from(uniqVms.values()).filter(Boolean).length, maxP1);
    var adHit = [];
    var svcs = [];
    linkedDsList.forEach(function (ds) {
      (ds.ad_dcs || []).forEach(function (dc) { if (adHit.indexOf(dc) < 0) adHit.push(dc); });
      (ds.services || []).forEach(function (sv) { if (svcs.indexOf(sv) < 0) svcs.push(sv); });
    });

    var selLabel = sel.id;
    if (sel.kind === "aggr") { var a0 = aggrs.find(function (x) { return x.id === sel.id; }); if (a0) selLabel = a0.name; }
    if (sel.kind === "vol") { var v0 = vols.find(function (x) { return x.id === sel.id; }); if (v0) selLabel = v0.name; }
    if (sel.kind === "ds") { var d0 = dss.find(function (x) { return x.id === sel.id; }); if (d0) selLabel = d0.name; }

    var siteTag = (ST.site && ST.site !== "ALL") ? (" [" + ST.site + "]") : "";
    var banner = el("div", "vn-wb-summary" + (adHit.length ? " has-ad" : ""), [
      el("div", "", [
        el("strong", "", "Blast Radius" + siteTag + " for "),
        el("span", "vn-mono", selLabel),
        ": " + totVms + " VMs (" + totP1 + " P1) · Services: " + (svcs.join(", ") || "Non-VMware / Unmatched"),
        adHit.length ? el("span", "", [" ", chip("ad", "AD IMPACT: " + adHit.join(", "))]) : null
      ])
    ], {"data-vn-key": "wb:banner"});

    function nodeBtn(kind, item, topRight, subText, isSel, isLink) {
      return el("button", "vn-wb-node" + (item.sev === "crit" ? " crit-node" : "") + (isSel ? " selected" : isLink ? " linked" : " dim"), [
        el("div", "vn-between", [el("strong", "vn-mono", item.name), chip(item.sev || "unknown", topRight)]),
        sub2(subText)
      ], {
        type: "button",
        "data-act": "wb", "data-wb-kind": kind, "data-wb-id": item.id,
        "data-vn-key": "wbn:" + kind + ":" + item.id,
        title: "Trace dependencies for " + item.name
      });
    }

    if (ST.q) {
      aggrs = aggrs.filter(function (a) { return activeAggrs[a.id] || matchesFilter(a); });
      vols = vols.filter(function (v) { return activeVols[v.id] || matchesFilter(v); });
      dss = dss.filter(function (ds) { return activeDs[ds.id] || matchesFilter(ds); });
    }

    var col1 = el("div", "vn-wb-col", [
      el("div", "vn-wb-col-hd", [el("span", "", "1. NetApp Aggregate"), el("span", "", String(aggrs.length))])
    ].concat(aggrs.length ? aggrs.map(function (a) {
      return nodeBtn("aggr", a, a.pct != null ? a.pct.toFixed(1) + "%" : "Unknown", a.node + " · " + (a.days_text || "—"), sel.kind === "aggr" && sel.id === a.id, !!activeAggrs[a.id]);
    }) : [el("div", "vn-muted", "No aggregates read.")]), {"data-vn-key": "wb:c1"});

    var col2 = el("div", "vn-wb-col", [
      el("div", "vn-wb-col-hd", [el("span", "", "2. Volume"), el("span", "", String(vols.length))])
    ].concat(vols.length ? vols.map(function (v) {
      var sub = [v.proto, v.lun_label || null, v.snap_pct != null ? ("Snap " + Math.round(v.snap_pct) + "%") : null, v.days_text].filter(Boolean).join(" · ");
      return nodeBtn("vol", v, v.pct != null ? v.pct.toFixed(1) + "%" : "Unknown", sub, sel.kind === "vol" && sel.id === v.id, !!activeVols[v.id]);
    }) : [el("div", "vn-muted", "No volumes read.")]), {"data-vn-key": "wb:c2"});

    var col3 = el("div", "vn-wb-col", [
      el("div", "vn-wb-col-hd", [el("span", "", "3. VMware Datastore"), el("span", "", String(dss.length))])
    ].concat(dss.length ? dss.map(function (ds) {
      return nodeBtn("ds", ds, ds.used_pct != null ? ds.used_pct.toFixed(1) + "%" : "Unknown", ds.vm_count + " VMs (" + ds.p1_count + " P1) · " + (ds.days_text || "—"), sel.kind === "ds" && sel.id === ds.id, !!activeDs[ds.id]);
    }) : [el("div", "vn-muted", "No datastores read.")]), {"data-vn-key": "wb:c3"});

    var col4Kids = [el("div", "vn-wb-col-hd", [el("span", "", "4. Impacted VMs & Services"), el("span", "", totVms + " VMs")])];
    if (linkedDsList.length) {
      linkedDsList.forEach(function (ds) {
        var mounted = hosts.filter(function (h) { return h.vc === ds.vc && (h.datastores || []).indexOf(ds.name) >= 0; }).map(function (h) { return h.short; });
        var svcRow = el("div", "vn-row", (ds.services || []).map(function (s) {
          return chip(s.indexOf("P1") >= 0 ? "crit" : "info", s);
        }));
        var vmRow = el("div", "vn-row", (ds.vms || []).slice(0, 12).map(function (v) {
          return chip(v.ad_dc ? "ad" : (v.pri === "P1" ? "crit" : ""), v.name + " (" + v.power + ")");
        }));
        col4Kids.push(el("div", "vn-wb-node linked static-node", [
          el("strong", "vn-mono", ds.name),
          svcRow.childNodes.length ? svcRow : null,
          vmRow.childNodes.length ? vmRow : sub2("No VM list recorded"),
          sub2("Mounted on: " + (mounted.join(", ") || (ds.hosts || []).join(", ") || "—"))
        ], {"data-vn-key": "wb4:" + ds.id}));
      });
    } else {
      col4Kids.push(el("div", "vn-muted", "No verified VMware datastore matched to this volume (CIFS / SMB or not verified)."));
    }
    var col4 = el("div", "vn-wb-col", col4Kids, {"data-vn-key": "wb:c4"});

    return el("div", "vn-panel", [
      el("div", "vn-panel-hd", [
        el("h2", "", '⚡ "What Breaks" Chain: Aggregate → Volume → Datastore → VMs & Services'),
        el("div", "vn-panel-meta", [chip("info", "Click any card to trace upstream & downstream")])
      ]),
      el("div", "vn-panel-bd", [banner, el("div", "vn-wb-grid", [col1, col2, col3, col4])])
    ], {"data-vn-key": "tab:whatbreaks"});
  }

  function renderContent(isLiveRefresh) {
    if (!UI.bodyHost) return;
    if (ST.q) {
      var sbDesired = el("div", "", [
        el("span", "", 'Search active: "' + ST.q + '" (filtering hosts, VMs, datastores, volumes, aggregates across tabs)', {"data-vn-key": "sb:txt"}),
        el("button", "vn-btn sm", "Clear Filter", {type: "button", "data-act": "clear-search", "data-vn-key": "sb:clr", title: "Clear active search filter"})
      ]);
      patchChildrenByKey(UI.searchBanner, sbDesired, false);
      UI.searchBanner.classList.remove("vn-hidden");
    } else {
      UI.searchBanner.classList.add("vn-hidden");
    }

    var bodyItems = [];
    if (ST.err && !ST.data) {
      bodyItems.push(el("div", "vn-panel", [
        el("div", "vn-panel-hd", [el("h2", "", "Telemetry unavailable")]),
        el("div", "vn-panel-bd", [el("p", "vn-muted", ST.err)])
      ], {"data-vn-key": "body:unavail"}));
    } else if (!ST.data) {
      bodyItems.push(el("p", "vn-muted", "Reading live VMware vCenter, NetApp ONTAP, and SolarWinds feeds…", {"data-vn-key": "body:wait"}));
    } else {
      if (ST.err) {
        bodyItems.push(el("div", "vn-err-banner", [
          el("span", "", "Live refresh failed — showing last known data (" + ((ST.data && ST.data.as_of) || "earlier") + "). " + ST.err),
          el("button", "vn-btn sm", "↻ Retry now", {type: "button", "data-act": "retry-fetch", title: "Retry refreshing telemetry now"})
        ], {role: "alert", id: "vn-refresh-err", "data-vn-key": "body:err"}));
      }
      if (ST.data.alerts && ST.data.alerts.state_unreadable) {
        bodyItems.push(el("div", "vn-err-banner", [
          el("span", "", ST.data.alerts.state_banner || "acknowledge/snooze state not readable")
        ], {role: "alert", id: "vn-alert-state-err", "data-vn-key": "body:alert-state-err"}));
      }
      if (ST.siteResetNote) {
        bodyItems.push(el("div", "vn-wb-summary", [
          el("span", "", ST.siteResetNote),
          el("button", "vn-btn sm", "Dismiss", {type: "button", "data-act": "dismiss-site-reset", title: "Dismiss site reset notice"})
        ], {role: "status", id: "vn-site-reset-note", "data-vn-key": "body:site-reset"}));
      }
      var content;
      if (ST.tab === "vmware") content = renderVmware();
      else if (ST.tab === "netapp") content = renderNetApp();
      else if (ST.tab === "whatbreaks") content = renderWhatBreaks();
      else content = renderOverview();
      bodyItems.push(content);
    }

    var highlight = !!(isLiveRefresh && ST.hasRendered);
    patchChildrenByKey(UI.bodyHost, el("div", "", bodyItems), highlight);
    if (ST.data) ST.hasRendered = true;
  }

  function fetchData(manual) {
    var seq = ++ST.reqSeq;
    ST.inflight += 1;
    ST.fetching = true;
    fetch(SRC, {credentials: "same-origin"})
      .then(function (r) {
        return readResponseJson(r).then(function (doc) {
          if (!r.ok) throw new Error((doc && doc.error) || ("HTTP " + r.status));
          if (!isValidOpsModel(doc)) throw new Error("Empty or invalid ops model response");
          return doc;
        });
      })
      .then(function (doc) {
        ST.inflight = Math.max(0, ST.inflight - 1);
        ST.fetching = ST.inflight > 0;
        if (seq <= ST.appliedSeq) return;
        ST.appliedSeq = seq;
        var isLive = ST.hasRendered;
        ST.data = doc;
        ST.err = "";
        renderShellState(isLive);
        renderContent(isLive);
        if (manual) showToast("Refreshed VI & NetApp telemetry");
      })
      .catch(function (err) {
        ST.inflight = Math.max(0, ST.inflight - 1);
        ST.fetching = ST.inflight > 0;
        if (seq <= ST.appliedSeq) return;
        ST.appliedSeq = seq;
        ST.err = "Could not load /portal/api/ops (" + String((err && err.message) || err) + ").";
        renderShellState(false);
        renderContent(false);
      });
  }

  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape") closeAlertModal();
  });
  window.addEventListener("hashchange", function () {
    var ht = hashTab();
    if (ht && ht !== ST.tab) switchTab(ht, false);
  });

  mountShell();
  renderShellState(false);
  fetchData(false);

  if (!FREEZE) {
    setInterval(function () {
      tickSnoozeCountdowns();
      if (!ST.paused) {
        ST.countdown = ST.countdown <= 1 ? 45 : (ST.countdown - 1);
        if (ST.countdown === 45) fetchData(false);
        renderShellState(false);
      } else {
        updateClock();
      }
    }, 1000);
  }
})();
