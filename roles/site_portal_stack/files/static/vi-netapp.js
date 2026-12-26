/* 1.153.0 / 1.157.0: Operations VI & NetApp tabbed workspace
   Tabs: Overview (with v2+v3 Alert Workspace), VMware, NetApp, What breaks.
   Feeds: /portal/api/ops (live vCenter, ONTAP, SolarWinds & NetApp DB data). Alerts are read-only (no acknowledge).
   In-place keyed DOM refresh (45s), window.portalResponseJson for every fetch.
   Strict CSP: pure DOM/SVG APIs only (no HTML string injection, no inline style attributes). */
(function () {
  "use strict";

  var ROOT = document.getElementById("vi-netapp");
  if (!ROOT) return;

  var SRC = ROOT.getAttribute("data-src") || "/portal/api/ops";
  var FB_SRC = ROOT.getAttribute("data-feedback-src") || "/portal/api/ops/feedback";
  var FB_LIST = ROOT.getAttribute("data-feedback-list") || "/portal/ops/feedback";
  var BASE = ROOT.getAttribute("data-base") || "/portal/";
  var ENCLAVE = ROOT.getAttribute("data-enclave") || "";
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
    openDs: {},
    showAllVols: false,
    showAllStores: false,
    perfMode: "lat",
    wbSel: null,
    dataAtHm: "",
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
      if (cur.tagName === "DETAILS" && name === "open") continue;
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

  /* One rule for a refresh: the response is applied only if EVERY alert is an object with the required fields
     (null / garbage anywhere = the whole response is invalid) and it renders without throwing. */
  function isValidAlert(a) {
    return !!(
      a && typeof a === "object" && !Array.isArray(a) &&
      typeof a.key === "string" && a.key &&
      (a.pri === "P1" || a.pri === "P2" || a.pri === "P3") &&
      typeof a.title === "string"
    );
  }

  function isValidOpsModel(doc) {
    if (!(
      doc && typeof doc === "object" && !Array.isArray(doc) &&
      doc.model_version === 1 &&
      typeof doc.now === "number" &&
      doc.summary && typeof doc.summary === "object" &&
      doc.alerts && typeof doc.alerts === "object" && Array.isArray(doc.alerts.items) &&
      Array.isArray(doc.vcenters) &&
      Array.isArray(doc.datastores) &&
      doc.netapp && typeof doc.netapp === "object"
    )) return false;
    var lists = [doc.alerts.items, doc.alerts.p1 || [], doc.alerts.p2 || [], doc.alerts.p3 || []];
    for (var i = 0; i < lists.length; i++) {
      if (!Array.isArray(lists[i]) || !lists[i].every(isValidAlert)) return false;
    }
    return true;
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
    if (obj.src_site === ST.site) return true;
    return siteOf(obj) === ST.site;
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
  function meterBox(pct, warn, crit, sev, legendRight, expandMax) {
    var has = typeof pct === "number" && isFinite(pct);
    var p = has ? Math.max(0, Math.min(100, pct)) : 0;
    var w = Math.max(0, Math.min(100, warn));
    var c = Math.max(0, Math.min(100, crit));
    // The meter describes used capacity only. The adjacent chip covers all checks.
    var effSev = !has ? "unknown" : p >= crit ? "crit" : p >= warn ? "warn" : sev === "unknown" ? "unknown" : "ok";
    var kids = [svgEl("rect", {x: "0", y: "2", width: "100", height: "8", rx: "2", class: "vn-meter-bg"})];
    if (has && p > 0) {
      kids.push(svgEl("rect", {x: "0", y: "2", width: p.toFixed(1), height: "8", rx: "2", class: "vn-meter-fill " + effSev}));
    }
    kids.push(
      svgEl("line", {x1: w.toFixed(1), y1: "0", x2: w.toFixed(1), y2: "12", class: "vn-meter-mw"}),
      svgEl("line", {x1: c.toFixed(1), y1: "0", x2: c.toFixed(1), y2: "12", class: "vn-meter-mc"})
    );
    if (expandMax != null) kids.push(svgEl("line", {x1: expandMax, x2: expandMax, y1: 0, y2: 12, class: "vn-meter-max"}));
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
  function share(title, lines) {
    var button = window.SAPortalCopy.summaryButton("VI & NetApp", title, lines);
    button.dataset.vnKey = "share:" + title;
    return button;
  }
  /* 1.165.1 field: the Build column showed only the bare build number with a "Majority" chip - show the ESXi version, the build
     under it, and say in plain words whether it matches most hosts */
  function esxiVersion(full) {
    var m = /ESXi\s+(\d+(?:\.\d+)*(?:\s*U\d+\w*)?)/i.exec(String(full || ""));
    return m ? "ESXi " + m[1] : null;
  }
  function buildCell(h, vmw) {
    var ver = esxiVersion(h.build), num = h.build_number;
    if (!ver && !num) return [el("span", "", "Not read")];
    var most = vmw.build_baseline ? (vmw.build_majority_count + " of " + vmw.build_total_with_ver + " hosts") : "";
    return [el("span", "", ver || h.build), num ? sub2("build " + num) : null,
      h.build_drift ? chip("warn", "Differs from most") :
        (vmw.build_baseline && h.build === vmw.build_baseline ? el("span", "vn-build-same", "Same as most", {title: "Same build as " + most}) : null)];
  }
  function hostShare(h) {
    return share(h.name, [h.cluster, hostState(h), h.vm_count + " VMs"]);
  }
  function storeShare(ds) {
    return share(ds.name, [ds.free_text + " free / " + ds.size_text, ds.vm_count + " VMs", ds.days_text]);
  }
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

    /* Delegated interactions on ROOT (survive in-place DOM patching) */
    siteSeg.addEventListener("change", function (ev) {
      ST.site = ev.target.value;
      ST.siteResetNote = "";
      renderShellState(false);
      renderContent(false);
    });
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
        if (act === "center") {
          ST.site = ST.site === actEl.dataset.site ? "ALL" : actEl.dataset.site;
          ST.siteResetNote = "";
          renderShellState(false);
          renderContent(false);
          return;
        }
        if (act === "wbs-risk" || act === "wbs-all") {
          if (act === "wbs-risk") {
            expanded["wbs:risk"] = !isOpen("wbs:risk");
          } else {
            const open = actEl.dataset.open === "true";
            // Collapse back to the service list, keeping the P1 and P2 summaries visible.
            priorities.forEach(pri => { expanded["wbs:"+pri] = open || pri !== "P3"; });
            for (const row of serviceRows((ST.data.datastores || []).filter(matchesSiteOnly))) {
              const sub = "wbs:"+row.pri+":"+row.site;
              expanded[sub] = true;
              expanded[row.key] = open;
            }
          }
          writeLs(foldStore,expanded);
          renderContent(false);
          return;
        }
        if (act === "tree-all" || act === "fold") {
          if (act === "fold") expanded[actEl.dataset.fold] = actEl.getAttribute("aria-expanded") !== "true";
          else {
            const open = actEl.dataset.open === "true";
            expanded["aw:more"] = open;
            alertBands.forEach(pri => { expanded["aw:"+pri] = open; });
            alertChains().forEach(row => {
              expanded["aw:"+row.pri+":"+row.site] = open;
              expanded["aw:chain:"+row.id] = open;
            });
          }
          writeLs(foldStore,expanded);
          renderContent(false);
          return;
        }
        if (act === "aggr") { openAggregate(actEl.dataset.aggr, actEl.closest("tr")?.querySelector("button") || actEl); return; }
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
        if (act === "dismiss-site-reset") {
          ST.siteResetNote = "";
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
        if (act === "wb") {
          var wk = actEl.getAttribute("data-wb-kind");
          var wi = actEl.getAttribute("data-wb-id");
          const trace = actEl.dataset.trace;
          if (trace) {
            for (const panel of ["aggrs","vols","dss","impact"]) expanded["wb:"+panel+":"+trace] = true;
            writeLs(foldStore,expanded);
          }
          if (wk && wi) selectWhatBreaks(wk, wi);
          if (trace) {
            const target = UI.bodyHost.querySelector(".vn-wb-node.selected");
            target?.focus({preventScroll:true});
            target?.scrollIntoView({block:"center"});
          }
          return;
        }
        if (act === "clear-ask-marks") {
          clearAskMarks();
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
        if (act === "toggle-stores") {
          ST.showAllStores = !ST.showAllStores;
          renderContent(false);
          return;
        }
        if (act === "toggle-all-vols") {
          ST.showAllVols = !ST.showAllVols;
          renderContent(false);
          return;
        }
        if (act.indexOf("grp-") === 0) { grpAct(act, actEl); return; }
        if (act === "perf-mode") {
          var pm = actEl.getAttribute("data-perf-mode");
          if (pm) { ST.perfMode = pm; renderContent(false); }
          return;
        }
      }
      if (target.closest(".vn-fb-wrap") || target.closest("input") || target.closest("button") || target.closest("a")) return;
      var tile = target.closest(".vn-tile[data-goto-tab]");
      if (tile) {
        if (tile.dataset.hotAggr) { openAggregate(tile.dataset.hotAggr, tile.querySelector("[data-act=aggr]")); return; }
        var tt = tile.getAttribute("data-goto-tab");
        if (tt && tt !== ST.tab) switchTab(tt);
      }
    });

    ROOT.append(cmdBar, tabsBar, searchBanner, bodyHost);
    var askMarkBar = el("div", "vn-ask-mark-bar", [
      el("span", "vn-ask-mark-txt", ""),
      el("button", "vn-btn sm", "Clear", {type: "button", "data-act": "clear-ask-marks", title: "Clear Ask ACT row marks"})
    ], {role: "status", "aria-live": "polite", hidden: "hidden"});
    ROOT.insertBefore(askMarkBar, bodyHost);
    UI = {
      searchInp: searchInp, searchClr: searchClr, siteSeg: siteSeg,
      pulseDot: pulseDot, refreshTxt: refreshTxt, pauseBtn: pauseBtn, tvBtn: tvBtn,
      clockChip: clockChip, fbLink: fbLink, tabBtns: tabBtns, freshDots: freshDots,
      pinTabBtn: pinTabBtn, searchBanner: searchBanner, bodyHost: bodyHost, askMarkBar: askMarkBar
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
    var sites = d?.centers?.map(c => c.code) || (wb?.sites || []).slice();
    if (d?.has_no_site) sites.push(NO_SITE);
    var siteGone = false;
    if (d && ST.site && ST.site !== "ALL" && sites.indexOf(ST.site) < 0) {
      var prevSite = ST.site;
      ST.site = "ALL";
      ST.siteResetNote = "Selected site " + siteName(prevSite) + " is no longer present — showing all sites.";
      siteGone = true;
    }
    if (sites.length > 4) {
      UI.siteSeg.classList.remove("vn-hidden");
      const picker = el("select","vn-btn",["ALL",...sites].map(code =>
        el("option","",code === "ALL" ? "All centers" : siteName(code),{value:code,"data-vn-key":"option:"+code})
      ),{"aria-label":"Filter by center","data-vn-key":"site:picker"});
      patchChildrenByKey(UI.siteSeg,el("div","",picker),false);
      UI.siteSeg.querySelector("select").value = ST.site;
    } else if (sites.length >= 2 || ST.site !== "ALL") {
      UI.siteSeg.classList.remove("vn-hidden");
      var opts = ["ALL"].concat(sites);
      var nextSites = el("div", "", opts.map(function (sc) {
        return el("button", "", sc === "ALL" ? "All" : siteName(sc), {
          type: "button",
          "aria-pressed": ST.site === sc ? "true" : "false",
          "data-site": sc,
          "data-vn-key": "site:" + sc,
          title: sc === "ALL" ? "Show all sites" : ("Filter to " + siteName(sc))
        });
      }));
      patchChildrenByKey(UI.siteSeg, nextSites, false);
    } else {
      UI.siteSeg.classList.add("vn-hidden");
    }
    if (siteGone) showToast(ST.siteResetNote);

    /* Patch Tab Badges In Place (unhandled P1/P2 counts; site-scoped) */
    var sum = (d && d.summary) || {};
    var siteAlerts = alertChains().map(row => row.first).filter(matchesSiteOnly).filter(a => !a.not_read);
    var siteP1 = siteAlerts.filter(function (a) { return a.pri === "P1"; }).length;
    var siteP2 = siteAlerts.filter(function (a) { return a.pri === "P2"; }).length;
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
    if (d && (sites.length > 1 || ST.site !== "ALL")) {
      const codes = ST.site === "ALL" ? sites : [ST.site];
      const bySite = list => new Map(buckets(list || [], siteOf));
      const alerts = bySite(siteAlerts), stores = bySite(siteDss), hosts = bySite(allHosts());
      const aggregates = bySite(d.netapp.aggregates), volumes = bySite(d.netapp.volumes);
      for (const spec of Object.values(tabSpecs)) spec[1] = [];
      for (const code of codes) {
        const here = alerts.get(code) || [], ds = stores.get(code) || [];
        const p1 = here.filter(a => a.pri === "P1").length, p2 = here.filter(a => a.pri === "P2").length;
        const ad = ds.some(x => x.ad_dcs?.length);
        const badge = (tab,label,color = "") => tabSpecs[tab][1].push(
          el("span","vn-tab-cnt"+color,siteName(code)+" · "+label,{"data-vn-key":"tab:"+tab+":"+code}));
        badge("overview",p1+" P1 · "+p2+" P2",p1 ? " c" : p2 ? " w" : "");
        badge("vmware",(hosts.get(code) || []).length+" hosts · "+ds.length+" DS");
        badge("netapp",(aggregates.get(code) || []).length+" aggr · "+(volumes.get(code) || []).length+" vol");
        badge("whatbreaks",countText(ds.length,"chain")+(ad ? " · AD Impact" : ""),ad ? " c" : "");
      }
    }
    var tab = tabSpecs[ST.tab], tabName = tab[0].replace(/^\S+\s*/, "");
    var summary = tab[1].filter(Boolean).map(function (node) { return node.textContent; });
    if (!d) summary = [ST.err ? "Telemetry not read - see the page" : "Waiting for telemetry"];   /* 1.162.4 gate: never the raw error */
    else if (!summary.length) summary = ["0 P1 and P2 alerts"];
    var grp = ROOT.querySelector(".vn-title-grp");
    var nextShare = share(tabName, summary.concat(ST.site !== "ALL" ? [siteName(ST.site)] : []));
    var prevShare = grp.querySelector(".share-teams");
    if (prevShare) patchNode(prevShare, nextShare, false); else grp.append(nextShare);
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

  /* ---- Alert list (read-only: no acknowledge, no snooze in 1.157.0) ---- */
  const NO_SITE = "__NO_SITE__";
  const noSiteLabel = "No site";
  const priorities = ["P1", "P2", "P3"];
  const alertBands = [...priorities, "unread"];
  const priorityClass = {P1:"crit", P2:"warn", P3:"info"};
  const foldStore = "sa.vinetapp.bands";
  const expanded = readLsJson(foldStore, {});
  const siteOf = x => !x?.site || ["VI","unknown"].includes(x.site) ? NO_SITE : x.site;
  const siteName = code => code === NO_SITE ? "No site" : code;
  const multi = () => (ST.data?.centers || []).length > 1;
  const countText = (n, noun) => n + " " + noun + (n === 1 ? "" : "s");
  const isOpen = (key, initial = true) => expanded[key] ?? initial;

  function buckets(items, keyOf) {
    const groups = new Map();
    for (const item of items) {
      const key = keyOf(item);
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(item);
    }
    return Array.from(groups);
  }

  function ageMinutes(age) {
    return Array.from(String(age).matchAll(/(\d+(?:\.\d+)?)\s*([wdhms])/gi))
      .reduce((n, m) => n + Number(m[1]) * ({w:10080,d:1440,h:60,m:1,s:1/60})[m[2].toLowerCase()], 0) || Number(age) || 0;
  }

  function alertChains() {
    return buckets(allAlertsList(), a => (a.not_read ? "unread:" : "") + (a.chain_id || JSON.stringify([siteOf(a), a.asset]))).map(([id, alerts]) => {
      alerts.sort((a,b) => a.pri.localeCompare(b.pri) || b.sev_rank - a.sev_rank || ageMinutes(b.age) - ageMinutes(a.age));
      const first = alerts[0];
      const hits = buckets(alerts.flatMap(a => a.services_hit || []).filter(s => s.pri === "P1"), s => s.name)
        .map(([, list]) => list.sort((a,b) => b.vms - a.vms)[0]);
      return {id, alerts, hits, first, site:siteOf(first), pri:first.not_read ? "unread" : first.pri};
    }).sort((a,b) => b.first.sev_rank - a.first.sev_rank ||
      ageMinutes(b.first.age) - ageMinutes(a.first.age) || b.hits.length - a.hits.length);
  }

  function centerOrder(chains) {
    const counts = new Map();
    for (const row of chains) {
      if (!counts.has(row.site)) counts.set(row.site, {P1:0,P2:0,P3:0,unread:0});
      counts.get(row.site)[row.pri]++;
    }
    return (a,b) => Number(a === NO_SITE) - Number(b === NO_SITE) ||
      (counts.get(b)?.P1 || 0) - (counts.get(a)?.P1 || 0) ||
      (counts.get(b)?.P2 || 0) - (counts.get(a)?.P2 || 0) || a.localeCompare(b);
  }

  function foldButton(key, label, counts, initial = true, cls = "") {
    const open = isOpen(key, initial);
    return el("button", "vn-band " + cls, [
      el("span", "vn-chevron", open ? "⌄" : "›", {"aria-hidden":"true"}),
      el("strong", "vn-cut", label, {title:label}),
      ...counts.map(c => c?.nodeType === 1 ? c : chip("", c)),
      cls === "vn-more" || key === "svc:more" ? null : el("span", "vn-band-action", open ? "Hide" : "Show")
    ], {type:"button", "data-vn-key":"toggle:"+key, "data-act":"fold", "data-fold":key, "aria-expanded":String(open)});
  }

  function renderCenters(chains) {
    const d = ST.data, na = d.netapp || {}, vi = d.vmware || {};
    const centers = (d.centers || []).slice();
    const hosts = allHosts();
    if (d.has_no_site) centers.push({code:NO_SITE, place:"Unmatched names"});
    const compare = centerOrder(chains);
    centers.sort((a,b) => compare(a.code,b.code));
    const cards = centers.map(({code, place}) => {
      const here = x => siteOf(x) === code;
      const rows = chains.filter(here), localHosts = hosts.filter(here);
      const up = localHosts.filter(h => ["ok","warn"].includes(h.state)).length;
      const lag = (na.snapmirror || []).filter(s => s.dst_site === code).sort((a,b) => b.lag_min - a.lag_min)[0];
      function peak(label, items, field, warn, crit) {
        const worst = (items || []).filter(here).filter(x => x[field] != null).sort((a,b) => b[field]-a[field])[0];
        return el("div", "vn-peak", [label, worst ? meterBox(worst[field], worst.warn ?? warn, worst.crit ?? crit, worst.sev) : "—"],
          {title:worst?.name, "data-vn-key":"peak:"+code+":"+field});
      }
      return el("button", "vn-center", [
        el("span", "vn-center-name", [chip("",siteName(code)), el("strong","vn-cut",place,{title:place})]),
        el("span","vn-row", priorities.slice(0,2).map(pri => {
          const n = rows.filter(r => r.pri === pri).length;
          return chip(n ? priorityClass[pri] : "", pri+" · "+n, {title:countText(n,"chain")});
        })),
        code === NO_SITE ? el("span","vn-muted",noSiteLabel) : [
          el("span","vn-between",["Hosts up",el("b","",up+"/"+localHosts.length)]),
          peak("Datastore",d.datastores,"used_pct",vi.ds_warn || 85,vi.ds_crit || 95),
          peak("Aggregate",na.aggregates,"pct",na.aggr_warn || 85,na.aggr_crit || 97),
          el("span","vn-between",["SnapMirror lag",chip(lag?.sev,lag?.lag_text || "—",{title:lag?.src})])
        ],
        el("span","vn-center-link",ST.site === code ? "Show all →" : "Filter to "+siteName(code)+" →")
      ].flat(), {type:"button","data-act":"center","data-site":code,"aria-pressed":String(ST.site === code),"data-vn-key":"center:"+code});
    });
    return el("section","vn-centers",[
      el("h2","","Centers"), el("div","vn-center-grid",cards)
    ],{"data-vn-key":"ov:centers"});
  }

  function chainRow(row) {
    const {first, alerts, hits, id} = row;
    const key = "aw:chain:"+id, open = isOpen(key,false);
    function line(a, member) {
      const tab = ["vmware","netapp","whatbreaks"][a.target_slide] || "vmware";
      const title = member ? a.title : alerts.find(x => x.chain_label)?.chain_label || first.title;
      const detail = [...new Set([a.title !== title && a.title,a.asset,a.desc].filter(Boolean))].join(" · ");
      const tags = [];
      if (a.ad_impact) tags.push(chip("ad","AD IMPACT"));
      if (!member) {
        hits.forEach(s => tags.push(chip("crit",s.name+" "+countText(s.vms,"VM"),{"data-vn-key":key+":svc:"+s.name})));
        if (alerts.length > 1) tags.push(foldButton(key, open ? "On this chain" : "+"+(alerts.length-1)+" on this chain",[],false,"vn-inline"));
      }
      if (a.pri !== "P3") {
        const copy = share(title,[a.not_read ? "Not read" : a.pri,a.title !== title ? a.title : "",a.asset,a.age || "Active"].filter(Boolean));
        copy.dataset.vnKey = "aw:copy:"+a.key;
        tags.push(copy);
      }
      return el("div","vn-aw-row vn-chain-line"+(member ? " vn-member":""),[
        a.not_read ? chip("unknown","Not read",{title:"Last priority "+a.pri}) : chip(priorityClass[a.pri],a.pri),
        el("div","vn-chain-text",[
          el("h3","vn-cut",title,{title}),
          el("span","vn-cut vn-muted",detail,{title:detail}),
          tags.length ? el("div","vn-row",tags) : null
        ]),
        el("span","vn-muted",a.age || "Active"),
        el("button","vn-btn sm",({vmware:"VMware",netapp:"NetApp",whatbreaks:"What breaks"})[tab]+" →",{
          type:"button","data-act":"alert-jump","data-jump-tab":tab,"data-jump-ds":a.share_ds || "",
          "data-jump-host":a.share_host || "", title:"Jump to the affected infrastructure tab", "aria-label":"Open "+a.title+" in "+tab
        })
      ],{"data-vn-key":member ? "aw:line:"+a.key : key+":primary","data-alert-key":a.key});
    }
    return el("article","vn-alert-chain",[line(first,false),...(open ? alerts.slice(1).map(a => line(a,true)) : [])],{"data-vn-key":key});
  }

  function alertTree(rows) {
    const compare = centerOrder(rows);
    const counts = list => [countText(list.length,"chain"), countText(list.reduce((n,r) => n+r.alerts.length,0),"alert")];
    const controls = el("div","vn-tree-tools",[
      el("strong","",multi() ? "Group: Priority > Center > Chain" : "Group: Priority > Chain"),
      el("span","vn-muted",ST.site === "ALL" ? "All centers" : siteName(ST.site)),
      ...["Expand","Collapse"].map(action => el("button","vn-btn sm",action+" all",{
        type:"button","data-vn-key":"aw:"+action,"data-act":"tree-all","data-open":String(action === "Expand")
      }))
    ],{"data-vn-key":"aw:tools"});
    const tree = [controls];
    if (!rows.length) return [el("div","vn-aw-empty","No active alerts match the current filter.",{"data-vn-key":"aw:empty"})];
    for (const pri of alertBands) {
      const list = rows.filter(r => r.pri === pri), key = "aw:"+pri;
      if (!list.length) continue;
      const label = {P1:"P1 · Critical", P2:"P2 · Warning", P3:"P3 · Info", unread:"Not read"}[pri];
      tree.push(foldButton(key,label,counts(list),pri !== "P3","vn-priority "+pri));
      if (!isOpen(key,pri !== "P3")) continue;
      const more = pri === "P2" && list.length > 8;
      let left = more && !isOpen("aw:more",false) ? 5 : list.length;
      const groups = buckets(list,r => !multi() && r.site !== NO_SITE ? "" : r.site)
        .sort(([a],[b]) => compare(a,b));
      for (const [site,group] of groups) {
        if (!left) break;
        const sub = key+":"+site, visible = group.slice(0,left);
        left -= visible.length;
        if (site) tree.push(foldButton(sub,site === NO_SITE ? noSiteLabel : site,counts(group),true,"vn-sub-band"));
        if (!site || isOpen(sub)) tree.push(...visible.map(chainRow));
      }
      if (more) tree.push(foldButton("aw:more",isOpen("aw:more",false) ? "Show first 5" : "Show "+(list.length-5)+" more",[],false,"vn-more"));
    }
    return tree;
  }

  function buildAlertWorkspace(filteredAlerts, rows, counts) {
    var legendKids = [
      el("span", "vn-aw-leg-it vn-muted", counts.unread + " Not read", {"data-vn-key":"leg:unread"}),
      el("span", "vn-aw-leg-it", [el("i", "vn-aw-dot crit", "", {"aria-hidden": "true"}), counts.p1 + " critical"], {"data-vn-key": "leg:p1", "data-vn-flash": "1"}),
      el("span", "vn-aw-leg-it", [el("i", "vn-aw-dot warn", "", {"aria-hidden": "true"}), counts.p2 + " warning"], {"data-vn-key": "leg:p2", "data-vn-flash": "1"}),
      el("span", "vn-aw-leg-it", [el("i", "vn-aw-dot info", "", {"aria-hidden": "true"}), counts.p3 + " info"], {"data-vn-key": "leg:p3", "data-vn-flash": "1"})
    ];
    var qHead = el("div", "vn-aw-head", [
      el("div", "vn-aw-head-left", [
        el("h2", "", [
          "Alert workspace ",
          el("span", "vn-aw-count", String(filteredAlerts.length), {
            id: "vn-aw-count", "data-vn-flash": "1",
            title: "Alerts currently shown in the workspace"
          })
        ]),
        el("div", "vn-aw-legend", legendKids)
      ])
    ], {"data-vn-key": "aw:head"});

    var listKids = alertTree(rows);
    var listEl = el("div", "vn-aw-list", listKids, {id: "vn-alert-list", "data-vn-key": "aw:list"});
    var footEl = el("div", "vn-aw-foot", [
      el("span", "vn-muted", "Read-only alert list · acknowledge comes in a later release · Refreshes in place every 45s")
    ], {"data-vn-key": "aw:foot"});

    return el("section", "vn-panel vn-aw-panel", [qHead, listEl, footEl], {
      id: "vn-alert-workspace",
      "aria-label": "Alert workspace",
      "data-vn-key": "panel:alerts"
    });
  }

  /* ---------------- 1.159.0: GROUPS (OpsKit.groupItems / groupHeader / groupRotator) ----------------
     Hosts and datastores fold into bands: groups made on this page (SHARED on the portal - everyone and the wall TV see
     them; admins change them, each change is in Activity) win over the settings' word rules (portal_ops_groups); the rest
     is "Not grouped". TV Mode: one group open at a time, the next every N s (&every=, default 30); a group with anything
     critical stays open on top and is never rotated away; pause on mouse / key, resume after 20 s idle. */
  var KIT = window.OpsKit || null;
  var GROUPS_SRC = ROOT.getAttribute("data-groups-src") || "";
  var LS_GRP = "sa.vinetapp.grp";
  var GRP_MODES = ["none", "center", "cluster", "name", "words", "all"];
  var GRP = (function () {
    var saved = readLsJson(LS_GRP, {});
    var every = parseInt(QS.get("every") || "", 10);
    return {
      on: !!(KIT && GROUPS_SRC),
      mode: GRP_MODES.indexOf(saved.mode) >= 0 ? saved.mode : "cluster",   // 1.177.0: the site default (portal_ops_group_default) replaces it once read
      savedMode: GRP_MODES.indexOf(saved.mode) >= 0,
      order: saved.order === "settings" ? "settings" : "worst",
      fold: saved.fold && typeof saved.fold === "object" ? saved.fold : {},
      rules: [], groups: [], revision: 0, canEdit: false, warnings: [], loaded: false, err: "",
      select: false, picked: {}, newName: "", addTo: "",
      critSeen: null, newAt: {},
      rot: KIT ? KIT.groupRotator({every: isNaN(every) ? 30 : every, idle: 20}) : null
    };
  })();
  function grpSave() { writeLs(LS_GRP, {mode: GRP.mode, order: GRP.order, fold: GRP.fold}); }
  function grpActive() { return GRP.on && (GRP.loaded || GRP.mode === "center") && GRP.mode !== "none"; }
  function grpRotating() { return grpActive() && ST.tv && !FREEZE && !!GRP.rot; }
  function hostState(h) {
    var st = h.maint ? "maint" : h.state === "down" ? "critical" : h.state === "warn" ? "warning" : h.state === "ok" ? "ok" : "unknown";
    // 1.177.0 gate 14: an expiring or expired host certificate (a P3 / P2 alert) raises a folded group too - never above warning
    return st === "ok" && (h.cert_state === "crit" || h.cert_state === "warn") ? "warning" : st;
  }
  function dsState(ds) { return ds.maint ? "maint" : ({crit: "critical", warn: "warning", ok: "ok"})[ds.sev] || "unknown"; }
  /* 1.177.0: automatic bands. Name: the name without its domain and the number at the end ("esx-prod01.corp" -> "esx-prod").
     Cluster: the host's cluster; a datastore takes its hosts' cluster when they are all in one. */
  function grpStem(name) {
    var n = String(name || "").split(".")[0].replace(/[-_ ]*\d+[a-z]?$/i, "").replace(/[-_ ]+$/, "");
    return n && n.length < String(name || "").split(".")[0].length ? n.toLowerCase() : "";
  }
  var grpHostCluster = {}, grpDupCluster = {};
  function grpClusterName(cluster, vc) {
    // gate 14: the same cluster name in two vCenters stays two bands
    return cluster ? cluster + (grpDupCluster[cluster] ? " · " + String(vc || "") : "") : "";
  }
  function grpCluster(x, kind) {
    if (kind === "host") return grpClusterName(x.cluster, x.vc);
    var cl = {};
    (x.hosts || []).forEach(function (hn) { var c = grpHostCluster[JSON.stringify([x.vc, String(hn).toLowerCase()])]; cl[c || ""] = 1; });
    var keys = Object.keys(cl);
    return keys.length === 1 ? keys[0] : "";
  }
  function grpOf(items, kind) {
    if (!grpActive()) return null;
    if (GRP.mode === "cluster") {
      var vcOf = {};
      grpHostCluster = {};
      grpDupCluster = {};
      allHosts().forEach(function (h) {
        if (h.cluster) {
          if (vcOf[h.cluster] !== undefined && vcOf[h.cluster] !== h.vc) grpDupCluster[h.cluster] = 1;
          vcOf[h.cluster] = h.vc;
        }
      });
      allHosts().forEach(function (h) {
        if (h.name) grpHostCluster[JSON.stringify([h.vc, String(h.name).toLowerCase()])] = grpClusterName(h.cluster, h.vc);
      });
    }
    // OpsKit uses its cluster mode for automatic groups that retain singletons.
    const groups = KIT.groupItems(items, {
      keyOf: function (x) { return kind + ":" + x.id; },
      nameOf: function (x) { return kind === "host" ? (x.short || x.name) : x.name; },
      stateOf: kind === "host" ? hostState : dsState,
      autoOf: function (x, mode) { if (GRP.mode === "center") return siteOf(x) === NO_SITE ? noSiteLabel : x.site; return mode === "cluster" ? grpCluster(x, kind) : grpStem(kind === "host" ? (x.short || x.name) : x.name); },
      rules: GRP.rules, pageGroups: GRP.groups, mode: GRP.mode === "center" ? "cluster" : GRP.mode, order: GRP.order
    });
    if (GRP.mode === "center") {
      const compare = centerOrder(alertChains());
      groups.forEach(g => { g.key = "center:"+g.name; });
      if (GRP.order === "worst") groups.sort((a,b) => compare(siteOf(a.items[0]),siteOf(b.items[0])));
    }
    return groups;
  }
  var grpOpenSet = null;
  function grpTrack(groups, stateFn) {
    /* NEW critical: an item that turned critical since the last read, while its group is folded */
    var now = Date.now(), seen = {};
    groups.forEach(function (g) {
      g.items.forEach(function (x) { if (stateFn(x) === "critical") seen[g.key + "|" + (x.id || "")] = 1; });
    });
    if (GRP.critSeen) {
      Object.keys(seen).forEach(function (k) { if (!GRP.critSeen[k]) GRP.newAt[k.split("|")[0]] = now; });
    }
    GRP.critSeen = Object.assign(GRP.critSeen || {}, seen);
  }
  function grpIsOpen(g) {
    if (grpRotating()) return !!(grpOpenSet && grpOpenSet[g.key]);
    return !GRP.fold[g.key];
  }
  function grpNewText(g, open) {
    var at = GRP.newAt[g.key];
    if (!at || open || g.worst !== "critical") return "";
    var m = Math.floor((Date.now() - at) / 60000);
    return m > 60 ? "" : (m < 1 ? "now" : m + "m");
  }
  function grpPick(key, label) {
    if (!GRP.select) return null;
    var on = !!GRP.picked[key];
    return el("label", "ok-pick", [el("input", "", null, {type: "checkbox", checked: on, "data-act": "grp-pick", "data-pick": key, "data-pick-label": label,
      "aria-label": "Select " + label + " to group"}), "select"], {"data-vn-key": "pick:" + key + ":" + (on ? 1 : 0), title: "Select to put it in a group"});
  }
  function grpAlso(g, key) {
    var also = g && g.also && g.also[key];
    return also && also.length ? el("span", "ok-also", "also " + also.join(", "), {title: "Its name matches these settings groups too; the first rule wins"}) : null;
  }
  var HOST_WORDS = {critical: "down", warning: "warn", unknown: "not read", ok: "ok", maint: "planned"};
  var DS_WORDS = {critical: "over crit", warning: "over warn", unknown: "not read", ok: "ok", maint: "planned"};
  function centerGroupHeader(panel, g, nouns, words, open) {
    const n = g.items.length, fresh = grpNewText(g,open);
    const counts = [n+" "+nouns[n === 1 ? 0 : 1]];
    Object.keys(g.counts).forEach(state => {
      if (g.counts[state]) counts.push(g.counts[state]+" "+words[state]);
    });
    if (fresh) counts.push("NEW critical · "+fresh);
    const header = foldButton(panel+":"+g.key,g.name,counts,open);
    header.disabled = grpRotating();
    header.removeAttribute("data-fold");
    header.setAttribute("data-act","grp-toggle");
    header.setAttribute("data-grp",g.key);
    return header;
  }
  function grpBand(panel, g, nouns, words, body) {
    var open = grpIsOpen(g);
    var hdr = GRP.mode === "center" ? centerGroupHeader(panel, g, nouns, words, open) : KIT.groupHeader(g, el, {open: open, nouns: nouns, words: words, isNew: grpNewText(g, open), canFold: !grpRotating(),
      sharedText: "your group · shared"});
    return el("section", "ok-band w-" + g.worst + (open ? "" : " folded"), [
      el("div", "ok-band-hd", hdr),
      open ? el("div", "ok-band-bd", body(g), {"data-vn-key": panel + ":bd:" + g.key}) : null
    ], {"data-vn-key": panel + ":band:" + g.key, "aria-label": g.name + " group"});
  }
  function grpBandRow(panel, g, nouns, words, cols) {
    var open = grpIsOpen(g);
    var hdr = GRP.mode === "center" ? centerGroupHeader(panel, g, nouns, words, open) : KIT.groupHeader(g, el, {open: open, nouns: nouns, words: words, isNew: grpNewText(g, open), canFold: !grpRotating()});
    return el("tr", "ok-band-tr w-" + g.worst + (open ? "" : " folded"), [el("td", "", [el("div", "ok-band-hd", hdr)], {colSpan: String(cols)})],
      {"data-vn-key": panel + ":bandrow:" + g.key});
  }
  function grpBar() {
    if (!GRP.on) return null;
    var seg = function (act, cur, opts) {
      return el("div", "ok-seg", opts.map(function (o) {
        return el("button", "", o[1], {type: "button", "data-act": act, "data-v": o[0], "aria-pressed": cur === o[0] ? "true" : "false", title: o[2]});
      }), {role: "group"});
    };
    var kids = [
      el("span", "lb", "Group by"),
      seg("grp-mode", GRP.mode, [["none", "None", "No groups: the page as before"],
        ...(multi() ? [["center","Center","Group hosts and datastores by center"]] : []),
        ["cluster", "Cluster", "Automatic: one band per vSphere cluster (a datastore: its hosts' cluster, or Other when they are in several)"],
        ["name", "Name", "Automatic: names that are the same without the number at the end (esx-prod01, esx-prod02 -> esx-prod)"],
        ["words", "Name words", "Only the settings' word rules (portal_ops_groups)"],
        ["all", "Words + your groups", "Groups made on this page (shared) first, then the word rules"]]),
      el("span", "lb", "Order"),
      seg("grp-order", GRP.order, [["worst", "Worst first", "Groups with the worst state on top"], ["settings", "Settings order", "As listed: page groups, then the settings' rules"]]),
      el("button", "ok-btn" + (GRP.select ? " on" : ""), (GRP.select ? "☑ " : "☐ ") + "Select to group", {type: "button", "data-act": "grp-select",
        "aria-pressed": GRP.select ? "true" : "false", disabled: GRP.canEdit && grpActive() ? null : true,
        title: GRP.canEdit ? "Tick hosts or datastores, then add them to a group (shared: everyone sees it)" : "Only portal admins change the shared groups"}),
      el("button", "ok-btn", "Edit groups…", {type: "button", "data-act": "grp-edit", title: "The settings' numbered rules, Try a name, and the groups made here"}),
      el("button", "ok-btn", "Fold all", {type: "button", "data-act": "grp-foldall", title: "Fold or open every group (remembered in this browser)", disabled: grpActive() && !grpRotating() ? null : true})
    ];
    if (GRP.err) kids.push(el("span", "ok-gwarn", GRP.mode === "center" ? "Shared groups unavailable" : GRP.err));
    else if (GRP.warnings.length) kids.push(el("span", "ok-gwarn", "⚠ " + GRP.warnings[0] + (GRP.warnings.length > 1 ? " (+" + (GRP.warnings.length - 1) + ")" : ""), {title: GRP.warnings.join("\n")}));
    if (grpRotating()) {
      var R = GRP.rot, nxt = R.next(), nm = grpNameOf(nxt);
      var paused = R.paused || R.user;
      var txt = R.list.length < 2 ? "TV · " + (R.list.length ? "one group to show" : "only critical groups open") :
        (paused ? (R.paused ? "Rotation paused" : "Paused while you use the page · resumes after " + Math.max(0, R.idleLeft) + " s idle") :
         "Rotating · next: " + nm + " in " + R.left + " s");
      var pct = R.list.length < 2 || paused ? 0 : Math.round(100 * (R.every - R.left) / R.every);
      var bar = el("span", "ok-rot-bar", [el("i", "vn-w-p" + Math.max(0, Math.min(100, Math.round(pct / 5) * 5)))]);
      kids.push(el("span", "ok-rot" + (paused ? " paused" : ""), [el("span", "", txt, {id: "vn-grp-rot-txt"}), bar,
        el("button", "ok-btn sm", R.paused ? "▶ Resume" : "❚❚ Pause", {type: "button", "data-act": "grp-rot-pause",
          title: "Pause or resume the group rotation (critical groups always stay open)"})], {id: "vn-grp-rot", "aria-live": "off"}));
    }
    return el("div", "ok-gbar", kids, {"data-vn-key": "grp:bar", role: "toolbar", "aria-label": "Groups"});
  }
  var grpNames = {};
  function grpNameOf(key) { return grpNames[key] || "the next group"; }
  function grpSelBar() {
    if (!GRP.select) return null;
    var keys = Object.keys(GRP.picked);
    if (!keys.length) return el("div", "ok-selbar", [el("b", "", "Select to group"), el("span", "names", "Tick hosts or datastores (the “select” box on each)."),
      el("button", "ok-btn", "Done", {type: "button", "data-act": "grp-cancel", title: "Stop selecting"})], {"data-vn-key": "grp:selbar:0"});
    var names = keys.map(function (k) { return GRP.picked[k]; });
    var pg = GRP.groups.filter(function (g) { return g.page === "vi-netapp"; });
    var sel = el("select", "ok-btn", [el("option", "", "Add to group…", {value: ""})].concat(pg.map(function (g) {
      return el("option", "", g.name, {value: g.id});
    })), {"data-act-change": "grp-addto", "aria-label": "Add to an existing group", disabled: pg.length ? null : true,
          title: pg.length ? "Move the selection into a group made here" : "No group made here yet: make a new one"});
    return el("div", "ok-selbar", [
      el("b", "", keys.length + " selected"), el("span", "names", names.join(", "), {title: names.join(", ")}),
      sel, el("button", "ok-btn", "Add", {type: "button", "data-act": "grp-add", disabled: pg.length ? null : true, title: "Add the selection to the group picked"}),
      el("input", "", null, {type: "text", id: "vn-grp-new", maxlength: "60", placeholder: "New group name", "aria-label": "New group name"}),
      el("button", "ok-btn on", "New group…", {type: "button", "data-act": "grp-new", title: "Make a shared group of the selection (everyone sees it; in Activity)"}),
      el("span", "vn-muted", "They move together from now on · shared on the portal"),
      el("button", "ok-btn", "Cancel", {type: "button", "data-act": "grp-cancel", title: "Clear the selection"})
    ], {"data-vn-key": "grp:selbar:1"});
  }
  function grpFetch() {
    if (!GRP.on) return;
    fetch(GROUPS_SRC, {credentials: "same-origin"}).then(function (r) {
      return readResponseJson(r).then(function (d) { if (!r.ok) throw new Error((d && d.error) || ("HTTP " + r.status)); return d; });
    }).then(function (d) {
      GRP.rules = Array.isArray(d.rules) ? d.rules : [];
      GRP.groups = Array.isArray(d.groups) ? d.groups : [];
      GRP.revision = d.revision || 0;
      GRP.canEdit = !!d.can_edit;
      GRP.warnings = Array.isArray(d.warnings) ? d.warnings : [];
      if (!GRP.savedMode && !(ST.data && multi()) && GRP_MODES.indexOf(d.default_mode) >= 0) GRP.mode = d.default_mode;
      GRP.loaded = true;
      GRP.err = "";
      if (!GRP.canEdit) GRP.select = false;
      renderContent(false);
    }).catch(function (e) {
      GRP.err = "Groups not read (" + String((e && e.message) || e) + ") - the page shows no groups";
      renderContent(false);
    });
  }
  function grpPost(body, done) {
    body.revision = GRP.revision;
    body.page = "vi-netapp";
    fetch(GROUPS_SRC, {method: "POST", credentials: "same-origin", headers: {"Content-Type": "application/json", "X-Portal-Token": csrfToken()},
      body: JSON.stringify(body)}).then(function (r) {
      return readResponseJson(r).then(function (d) { return {ok: r.ok, d: d}; });
    }).then(function (res) {
      if (!res.ok) { showToast((res.d && res.d.error) || "Not saved"); grpFetch(); return; }
      GRP.groups = res.d.groups || [];
      GRP.revision = res.d.revision || 0;
      showToast("Saved for everyone: " + (res.d.done || "groups changed"));
      if (done) done();
      renderContent(false);
      if (UI.grpDlg && UI.grpDlg.open) grpDialog();
    }).catch(function (e) { showToast("Not saved (" + String((e && e.message) || e) + ")"); });
  }
  function grpDialog() {
    var dlg = UI.grpDlg;
    if (!dlg) {
      dlg = el("dialog", "ok-gdlg", null, {"aria-label": "Edit groups"});
      ROOT.appendChild(dlg);
      UI.grpDlg = dlg;
      dlg.addEventListener("click", function (ev) {
        var b = ev.target.closest("[data-gd]");
        if (!b) { if (ev.target === dlg) dlg.close(); return; }
        var a = b.getAttribute("data-gd"), id = b.getAttribute("data-id");
        if (a === "close") dlg.close();
        if (a === "rename") {
          var inp = dlg.querySelector('input[data-rename="' + id + '"]');
          if (inp && inp.value.trim()) grpPost({op: "rename", id: id, name: inp.value.trim()});
        }
        if (a === "delete") {
          var g = GRP.groups.filter(function (x) { return x.id === id; })[0];
          if (g && window.confirm("Delete the shared group " + g.name + "? Its members go back to the word rules (in Activity).")) grpPost({op: "delete", id: id});
        }
        if (a === "remove") grpPost({op: "remove", id: id, members: [b.getAttribute("data-m")]});
      });
      dlg.addEventListener("input", function (ev) {
        if (ev.target.id !== "ok-try-in") return;
        var out = dlg.querySelector("#ok-try-out"), v = ev.target.value.trim();
        if (!v) { out.textContent = "Type a host or datastore name."; return; }
        var r = KIT.groupTry(v, GRP.rules, [], "");
        out.textContent = r.group ? "→ " + r.group + " (rule " + (GRP.rules.indexOf(r.rule) + 1) + ", word " +
          r.rule.words.filter(function (w) { return r.words.indexOf(w) >= 0; }).join(", ") + ")" + (r.also.length ? " · also matches " + r.also.join(", ") + " (first rule wins)" : "")
          : "→ Not grouped (words: " + (r.words || []).join(", ") + ")";
      });
    }
    var items = allHosts().map(function (h) { return {k: "host", n: h.short || h.name}; }).concat(((ST.data && ST.data.datastores) || []).map(function (d) { return {k: "ds", n: d.name}; }));
    var rules = GRP.rules.length ? el("ol", "ok-rules", GRP.rules.map(function (r) {
      var n = items.filter(function (x) { var t = KIT.groupTry(x.n, GRP.rules, [], ""); return t.group === r.name; }).length;
      return el("li", "", [el("span", "", [el("b", "", r.name), el("div", "w", "words: " + r.words.join(", "))]), el("span", "n", n + " match now")]);
    })) : el("p", "vn-muted", "No word rules in the settings (portal_ops_groups). Example: {Testing: [test, tst], Backup: [bkp, backup]}.");
    var mine = GRP.groups.length ? el("ul", "ok-mine", GRP.groups.map(function (g) {
      return el("li", "", [
        el("b", "", g.name), el("span", "m", g.members.length + " member" + (g.members.length === 1 ? "" : "s") + " · " + g.members.map(function (m) { return m.replace(/^(host|ds):[^:]*:/, ""); }).join(", "),
          {title: g.members.join("\n")}),
        GRP.canEdit ? el("input", "", null, {type: "text", maxlength: "60", value: g.name, "data-rename": g.id, "aria-label": "New name for " + g.name}) : null,
        GRP.canEdit ? el("button", "ok-btn", "Rename", {type: "button", "data-gd": "rename", "data-id": g.id}) : null,
        GRP.canEdit ? el("button", "ok-btn", "Delete", {type: "button", "data-gd": "delete", "data-id": g.id, title: "Delete this shared group"}) : null
      ]);
    })) : el("p", "vn-muted", "No group made here yet. Use “Select to group” on the page.");
    dlg.replaceChildren(
      el("div", "ok-gdlg-hd", [el("h2", "", "Edit groups"), el("button", "ok-btn", "Close", {type: "button", "data-gd": "close"})]),
      el("div", "ok-gdlg-bd", [
        el("h3", "", "1. Groups made on this page · shared on the portal" + (GRP.canEdit ? "" : " (read-only: portal admins change them)")),
        mine,
        el("h3", "", "2. Word rules from the settings (portal_ops_groups) · the first rule a name matches wins"),
        rules,
        el("h3", "", "Try a name"),
        el("div", "ok-try", [el("input", "", null, {type: "text", id: "ok-try-in", placeholder: "e.g. esx-test-bkp01", "aria-label": "Try a name"}),
          el("span", "ok-try-out", "Type a host or datastore name.", {id: "ok-try-out", "aria-live": "polite"})]),
        el("p", "vn-muted", "Names split at - _ . (any case); a word with digits at the end counts without them too (bkp01 → bkp). " +
          "Groups made on the page win over the word rules. Planned maintenance stays grey and never raises a group.")
      ])
    );
    if (!dlg.open) { try { dlg.showModal(); } catch (e) { dlg.setAttribute("open", ""); } }
  }
  function grpPrepare(groupsList) {
    /* one pass per render: names for the rotation chip, the NEW-critical tracking, the TV open set */
    groupsList.forEach(function (g) { grpNames[g.key] = g.name; });
    if (grpRotating()) grpOpenSet = GRP.rot.state(groupsList);
  }
  function grpTvTick() {
    if (!grpRotating()) return;
    if (GRP.rot.tick()) renderContent(false);
    else {
      var bar = grpBar();
      var cur = document.querySelector('[data-vn-key="grp:bar"]');
      if (bar && cur) { keyParts(bar); patchNode(cur, bar, false); }
    }
  }
  document.addEventListener("mousemove", function () { if (grpRotating()) GRP.rot.touch(); }, {passive: true});
  document.addEventListener("keydown", function () { if (grpRotating()) GRP.rot.touch(); });
  document.addEventListener("pointerdown", function () { if (grpRotating()) GRP.rot.touch(); }, {passive: true});

  function grpAct(act, b) {
    var v = b.getAttribute("data-v");
    if (act === "grp-mode" && v) { GRP.mode = v; GRP.savedMode = true; grpSave(); if (v === "none") { GRP.select = false; GRP.picked = {}; } }
    else if (act === "grp-order" && v) { GRP.order = v; grpSave(); }
    else if (act === "grp-toggle") {
      var k = b.getAttribute("data-grp");
      if (grpRotating()) { GRP.rot.touch(); showToast("TV Mode: the rotation opens the groups (move the mouse = pause)"); return; }
      if (k) { GRP.fold[k] = !GRP.fold[k]; if (!GRP.fold[k]) delete GRP.newAt[k]; grpSave(); }
    } else if (act === "grp-foldall") {
      var keys = Object.keys(grpNames), anyOpen = keys.some(function (k2) { return !GRP.fold[k2]; });
      keys.forEach(function (k2) { GRP.fold[k2] = anyOpen; });
      grpSave();
    } else if (act === "grp-select") { GRP.select = !GRP.select; if (!GRP.select) GRP.picked = {}; }
    else if (act === "grp-cancel") { GRP.select = false; GRP.picked = {}; }
    else if (act === "grp-pick") {
      var pk = b.getAttribute("data-pick");
      if (b.checked) GRP.picked[pk] = b.getAttribute("data-pick-label") || pk; else delete GRP.picked[pk];
    } else if (act === "grp-edit") { grpDialog(); return; }
    else if (act === "grp-rot-pause") { GRP.rot.paused = !GRP.rot.paused; GRP.rot.user = false; }
    else if (act === "grp-new") {
      var inp = document.getElementById("vn-grp-new"), nm = inp ? inp.value.trim() : "";
      if (!nm) { showToast("Type a name for the new group"); if (inp) inp.focus(); return; }
      grpPost({op: "create", name: nm, members: Object.keys(GRP.picked)}, function () { GRP.picked = {}; GRP.select = false; });
      return;
    } else if (act === "grp-add") {
      var sel = document.querySelector('[data-act-change="grp-addto"]');
      if (!sel || !sel.value) { showToast("Pick a group to add to"); return; }
      grpPost({op: "add", id: sel.value, members: Object.keys(GRP.picked)}, function () { GRP.picked = {}; GRP.select = false; });
      return;
    }
    renderContent(false);
  }

  /* ---------------- TAB 1: OVERVIEW ---------------- */
  function renderOverview() {
    var d = ST.data;
    const vmw = d.vmware || {};
    const clusters = (vmw.clusters || []).filter(matchesSiteOnly);
    const orphans = (vmw.orphaned_vms || []).filter(matchesSiteOnly);
    var hosts = allHosts().filter(function (h) { return matchesFilter(h); });
    var dss = (d.datastores || []).filter(function (x) { return matchesFilter(x); });
    var na = d.netapp || {};
    var aggrs = (na.aggregates || []).filter(function (x) { return matchesFilter(x); });
    var sm = (na.snapmirror || []).filter(function (x) { return matchesFilter(x); });
    const chains = alertChains();
    const rows = chains.filter(row => row.alerts.some(a => matchesFilter(a)));
    var filteredAlerts = rows.flatMap(row => row.alerts);
    const counts = {
      p1: rows.filter(r => r.pri === "P1").length,
      p2: rows.filter(r => r.pri === "P2").length,
      p3: filteredAlerts.filter(a => !a.not_read && a.pri === "P3").length,
      unread: filteredAlerts.filter(a => a.not_read).length
    };

    /* 6 Metro Live Tiles (Overview preview uses the selected site only) */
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
    var adP1 = filteredAlerts.find(a => !a.not_read && a.pri === "P1" && a.ad_impact);
    var p1Cls = counts.p1 ? "t-red" : (counts.p2 ? "t-amber" : "t-teal");
    /* After a failed refresh the tile shows the OLD count marked Stale - never "All clear" */
    var p1Foot = ST.err ? ("Stale · refresh failed · data from " + (ST.dataAtHm || "earlier"))
      : adP1 ? ("AD: " + adP1.ad_dc + " · Alert workspace ↓")
      : (counts.p1 || counts.p2 || counts.unread ? "See alert workspace ↓" : "All clear");

    var tileDefs = [
      {
        id: "t-p1", cls: p1Cls, lbl: "P1 CRITICAL", tab: "overview",
        big: counts.p1 + " P1",
        sub: hostsDown + " host down · " + counts.p2 + " P2 · " + counts.p3 + " P3",
        foot: p1Foot
      },
      {
        id: "t-vi", cls: "t-blue", lbl: "VI HOSTS", tab: "vmware",
        big: hostsOnline + "/" + hosts.length + " UP",
        sub: hostsDown + " down · " + hostsMaint + " grey maint · " + clusters.length + " clusters",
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
        sub: topAg ? (topAg.name + " · " + (na.volumes || []).filter(v => v.snap_overflow && matchesSiteOnly(v)).length + " snap overflow" + (smBad ? " · " + smBad + " SM issue" : "")) : (na.why || "No aggregates read"),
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
        big: hosts.filter(h => h.unmanaged).length + " UNMGD",
        sub: hosts.filter(h => h.unmanaged?.flagged).length + " >" + (d.unmanage_flag_hours || 8) + "h · " + hosts.filter(h => h.build_drift).length + " ESXi drift · " + orphans.length + " orphan · " + (na.versions || []).filter(v => v.drift && matchesSiteOnly(v)).length + " ONTAP drift",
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
        el("div", "vn-tile-foot", [t.id === "t-na" && topAg ? aggregateButton(topAg, "Inspect hottest aggregate ›") : el("span", "", t.foot)])
      ], {"data-tile-id": t.id, "data-goto-tab": t.tab,
          "data-aggr-warn": t.id === "t-na" ? (na.aggr_warn || 85) : null,
          "data-aggr-crit": t.id === "t-na" ? (na.aggr_crit || na.aggr_max_pct || 97) : null,
          "data-hot-aggr": t.id === "t-na" && topAg ? topAg.id : null, "data-vn-key": "tile:" + t.id});
    }), {"data-vn-key": "ov:metro"});

    /* Combined v2 + v3 Alert Workspace */
    var alertPanel = buildAlertWorkspace(filteredAlerts, rows, counts);

    /* ESXi host load (Read-Only); 1.159.0: folded into group bands */
    var hostGroups = grpOf(hosts, "host");
    var hostGroupOf = {};
    if (hostGroups) {
      grpTrack(hostGroups, hostState);
      grpPrepare(hostGroups);
      hostGroups.forEach(function (g) { g.items.forEach(function (h) { hostGroupOf[h.id] = g; }); });
    }
    function hostCard(h) {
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
      var pk = "host:" + h.id;
      return el("article", "vn-host-card st-" + (h.state || "unknown") + (GRP.picked[pk] ? " ok-picked" : ""), [
        el("div", "vn-between", [
          el("div", "", [
            el("div", "vn-host-name", [el("span", "vn-cut", h.short, {title:h.name}), stChip, grpAlso(hostGroupOf[h.id], pk)]),
            el("div", "vn-host-sub", [h.cluster, h.ip, h.vm_count + " VMs", h.build].filter(Boolean).join(" · "))
          ]),
          grpPick(pk, h.short || h.name)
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
        el("div", "vn-host-foot", [hostShare(h),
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
    }
    var hostCards = hosts.length ? hosts.map(hostCard) : [el("p", "vn-muted", "No ESXi hosts match the current filter.", {"data-vn-key": "host:empty"})];
    var hostBody = hostGroups && hosts.length ? hostGroups.map(function (g) {
      return grpBand("ov-hosts", g, ["host", "hosts"], HOST_WORDS, function (gg) {
        return el("div", "vn-host-grid", gg.items.map(hostCard), {"data-vn-key": "ov:host-grid:" + gg.key});
      });
    }) : [el("div", "vn-host-grid", hostCards, {"data-vn-key": "ov:host-grid"})];

    var vmwLim = (d.vmware && d.vmware.limits) || (hosts[0] && hosts[0].limits) || {cpu: [80, 92], mem: [85, 95]};
    var sparkWinHdr = (d.vmware && d.vmware.spark_window) ? (" (" + d.vmware.spark_window + ")") : "";
    var hostsPanel = el("div", "vn-panel", [
      el("div", "vn-panel-hd", [
        el("h2", "", "ESXi host load" + sparkWinHdr),
        el("div", "vn-panel-meta", [
          chip("", "CPU " + Math.round(vmwLim.cpu[0]) + "/" + Math.round(vmwLim.cpu[1]) + "% · Mem " + Math.round(vmwLim.mem[0]) + "/" + Math.round(vmwLim.mem[1]) + "%"),
          hostGroups ? chip("", hostGroups.length + " group" + (hostGroups.length === 1 ? "" : "s") + " · " + hosts.length + " hosts") : null,
          el("button", "vn-btn sm", "Full VMware View →", {type: "button", "data-act": "goto-tab", "data-goto-tab": "vmware", title: "Open VMware tab"})
        ])
      ]),
      el("div", "vn-panel-bd", hostBody, {"data-vn-key": "ov:hosts-bd:" + (hostGroups ? "g" : "n")})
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
        hot.aggr_id ? aggregateButton({id: hot.aggr_id}, "Inspect aggregate ›") : null,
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
      multi() ? renderCenters(chains) : null,
      alertPanel,
      grpBar(),
      hostsPanel,
      grpSelBar(),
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
    (d.datastores || []).forEach(function (ds) { allDsByVcName[JSON.stringify([ds.vc, ds.datacenter || "", ds.name])] = ds; });   /* same key as the collector */
    var dss = (d.datastores || []).filter(function (ds) { return matchesFilter(ds); });
    var hostAlarms = (vmw.host_alarms || []).filter(function (a) { return matchesFilter(a); });
    var orphans = (vmw.orphaned_vms || []).filter(function (v) { return matchesFilter(v); });

    const centers = d.vcenters.filter(vc => matchesFilter(vc));
    var vcPanel = el("section", "vn-panel", [
      el("div", "vn-panel-hd", el("h2", "", "vCenters")),
      el("div", "vn-panel-bd vn-grid3", centers.length ? centers.map(function (vc) {
        return el("article", "vn-cl-card", [
          el("div", "vn-between", [chip("",siteName(siteOf(vc))), el("strong", "vn-mono vn-cut", vc.name),
            chip(vc.up ? "ok" : "unknown", vc.up ? "Reachable" : (vc.state === "error" ? "Unreachable" : "Not read"), {title: vc.why})]),
          sub2("Version " + (vc.version || "not read") + " · Build " + (vc.build || "not read")),
          chip(vc.cert_state, "Cert " + (vc.cert_days == null ? "not read" : vc.cert_days + "d"), {title: vc.cert_note}),
          sub2("Alarms " + (vc.alarms_read ? vc.alarms.length : "not read") + " · Read " + vc.age_text)
        ], {"data-vn-key": "vc:" + (vc.id || vc.name)});
      }) : [sub2("No vCenters read.")])
    ], {"data-vn-key": "vi:vcenters"});

    /* 1. Clusters with HA State */
    var clLabelCount = {};
    clusters.forEach(function (c) { var k = c.vc + "|" + (c.datacenter || "") + "|" + c.name; clLabelCount[k] = (clLabelCount[k] || 0) + 1; });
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
          chip(c.drs == null ? "unknown" : "info", "DRS: " + (c.drs == null ? "Not read" : c.drs ? "Enabled" : "Disabled")),
          chip(c.n_plus_one == null ? "unknown" : c.n_plus_one ? "ok" : "warn",
            "N+1 spare: " + (c.n_plus_one == null ? "Not read" : c.n_plus_one ? "Sufficient" : "Insufficient"),
            {title: "Can the remaining hosts carry the current load below the CPU and memory critical limits?"}),
          c.vsan ? chip("info", "vSAN") : null
        ]),
        el("div", "vn-sub2", [
          c.vc,
          c.datacenter || null,
          clLabelCount[c.vc + "|" + (c.datacenter || "") + "|" + c.name] > 1 ? "ref " + (c.ref || c.id) : null,
          c.cpu_avg != null ? ("Avg CPU " + c.cpu_avg + "%") : null,
          c.mem_avg != null ? ("Avg Mem " + c.mem_avg + "%") : null
        ].filter(Boolean).join(" · "))
      ], {"data-vn-key": "cl:" + (c.id || (c.vc + ":" + (c.datacenter || "") + ":" + c.name)),
          "data-ask-key": safeAskKey(c.ask_key)});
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
    var viGroups = grpOf(hosts, "host");
    var viGroupOf = {};
    if (viGroups) {
      grpTrack(viGroups, hostState);
      grpPrepare(viGroups);
      viGroups.forEach(function (g) { g.items.forEach(function (h) { viGroupOf[h.id] = g; }); });
    }
    function pushHostRows(h) {
      var isOpen = !!ST.openHosts[h.id] || !!ST.q;
      var stChip = h.maint ? chip("maint", "Planned Maint") :
        h.state === "down" ? chip("crit", h.raw_state === "disconnected" ? "Disconnected" : "Not Responding") :
        h.state === "warn" ? chip("warn", "Warn") :
        h.state === "ok" ? chip("ok", "Connected") : chip("unknown", "Not read");
      var dsNames = h.datastores || [];
      function loadBar(metric) {
        var limits = (h.limits || vmw.limits)[metric];
        var value = h.state === "down" ? null : h[metric];
        return meterBox(value, limits[0], limits[1], value >= limits[1] ? "crit" : value >= limits[0] ? "warn" : "ok");
      }
      hierRows.push(el("tr", "r-" + (h.state || "ok"), [
        el("td", "", [el("strong", "vn-mono", h.name), sub2([h.cluster, h.ip].filter(Boolean).join(" · ")), stChip,
          h.unmanaged ? sub2("Unmgd: " + h.unmanaged.left_text) : null,
          grpAlso(viGroupOf[h.id], "host:" + h.id), grpPick("host:" + h.id, h.name), hostShare(h)]),
        el("td", "", loadBar("cpu")), el("td", "", loadBar("mem")),
        el("td", "", [el("button", "vn-disc-btn", (isOpen ? "▾ " : "▸ ") + h.vm_count + " VMs", {
          type: "button", "aria-expanded": String(isOpen), "data-act": "toggle-host", "data-host-id": h.id,
          title: "Show mounted datastores and workloads"}), sub2("Uptime " + (h.uptime || "not read"))]),
        el("td", "", buildCell(h, vmw)),
        el("td", "", chip(h.cert_state || "unknown", h.cert_days == null ? "Not read" : h.cert_days < 0 ? "Expired" : h.cert_days + "d",
          {title: h.cert_note || "Not read"})),
        el("td", "", String((h.alarms || []).length))
      ], {"data-vn-key": "hrow:" + h.id, "data-ask-key": safeAskKey(h.ask_key)}));
      if (isOpen) {
        var dsSubRows = [];
        dsNames.forEach(function (dn) {
          var ds = allDsByVcName[JSON.stringify([h.vc, h.datacenter || "", dn])];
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
            el("td", "", [bkNode, storeShare(ds)]),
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
          ], {"data-vn-key": "dsrow:" + dk, "data-ask-key": safeAskKey(ds.ask_key)}));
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
        hierRows.push(el("tr", "vn-sub-row", [el("td", "", [subTbl], {colSpan: "7"})], {"data-vn-key": "hsub:" + h.id}));
      }
    }
    if (viGroups) {
      viGroups.forEach(function (g) {
        hierRows.push(grpBandRow("vi-hosts", g, ["host", "hosts"], HOST_WORDS, 7));
        if (grpIsOpen(g)) g.items.forEach(pushHostRows);
      });
    } else {
      hosts.forEach(pushHostRows);
    }

    var hierPanel = el("div", "vn-panel", [
      el("div", "vn-panel-hd", [
        el("h2", "", 'ESXi Hosts'),
        el("div", "vn-panel-meta", [
          /* 1.177.0: the separate "ESXi Build Drift vs Majority" table repeated every host's row - only its baseline stays, here */
          chip(vmw.build_drift_count ? "warn" : (vmw.build_baseline ? "ok" : "unknown"),
            vmw.build_baseline ? ("Most hosts: " + vmw.build_baseline + " (" + vmw.build_majority_count + "/" + vmw.build_total_with_ver + ")" +
              (vmw.build_drift_count ? " · " + vmw.build_drift_count + " differ" : "")) : "No build baseline read",
            {title: "The ESXi build most hosts run; a host on another build says \"Differs from most\" in its row"}),
          makeExpandLink("vi"),
          chip("", "Click ▸ to expand"),
          el("button", "vn-btn sm", "Expand / Collapse All", {type: "button", "data-act": "toggle-all-hosts", title: "Expand or collapse all ESXi host rows"})
        ])
      ]),
      el("div", "vn-panel-bd", [
        hosts.length
          ? el("table", "vn-tbl", [
              el("thead", "", el("tr", "", [
                el("th", "vn-w-24", "Host / state"), el("th", "", "CPU"), el("th", "", "Memory"),
                el("th", "", "VMs / uptime"), el("th", "", "Build"), el("th", "", "Cert days"), el("th", "", "Alarms")
              ])),
              el("tbody", "", hierRows)
            ])
          : el("p", "vn-muted", "No ESXi hosts read.")
      ])
    ], {"data-vn-key": "vi:hier"});

    /* 3. Datastores Days-to-Full + ESXi Build Drift vs Majority; 1.159.0: datastores fold into the same groups */
    var dsGroups = grpOf(dss, "ds");
    var dsGroupOf = {};
    if (dsGroups) {
      grpTrack(dsGroups, dsState);
      grpPrepare(viGroups ? viGroups.concat(dsGroups) : dsGroups);
      dsGroups.forEach(function (g) { g.items.forEach(function (x) { dsGroupOf[x.id] = g; }); });
    }
    var aggregates = new Map((d.netapp.aggregates || []).map(function (a) { return [a.id, a]; }));
    function storeTable(items) {
      return el("table", "vn-tbl", [
        el("thead", "", el("tr", "", ["Datastore", "Used", "Days to full", "VMs", "Aggregate"].map(function (t) { return el("th", "", t); }))),
        el("tbody", "", items.map(function (ds) {
          var a = aggregates.get(ds.aggr_id), pk = "ds:" + ds.id;
          return el("tr", "", [
            el("td", "", [el("strong", "vn-mono", ds.name), sub2(ds.type), storeShare(ds),
              ds.accessible === false ? chip(ds.sev, "Inaccessible") : null, grpAlso(dsGroupOf[ds.id], pk), grpPick(pk, ds.name)]),
            el("td", "", [meterBox(ds.used_pct, ds.warn, ds.crit, ds.sev), sub2(ds.free_text + " free / " + ds.size_text)]),
            el("td", "", [ds.days_text, sub2(ds.growth_text)]), el("td", "", ds.vm_count),
            el("td", "", a ? aggregateButton(a) : (ds.aggr_id ? ds.aggr_name + " · capacity not read" : "Not verified"))
          ], {"data-vn-key": "vi-dsf:" + ds.id, "data-ask-key": safeAskKey(ds.ask_key)});
        }))
      ]);
    }
    var storeRows = dsGroups ? dsGroups.map(function (g) {
      return grpBand("vi-dsf", g, ["datastore", "datastores"], DS_WORDS, function () {
        return [storeTable(g.items)];
      });
    }) : [storeTable(ST.showAllStores ? dss : dss.slice(0, 3))];
    var dsForecastPanel = el("section", "vn-panel", [
      el("div", "vn-panel-hd", el("h2", "", "Datastores")),
      el("div", "vn-panel-bd", dss.length ? storeRows.concat(!dsGroups && dss.length > 3 ? [
        el("button", "vn-disc-btn", ST.showAllStores ? "▾ Show top 3" : "▸ Remaining " + (dss.length - 3) + " datastores",
          {type: "button", "aria-expanded": String(ST.showAllStores), "data-act": "toggle-stores"})
      ] : []) : [sub2("No datastores read.")])
    ], {"data-vn-key": "vi:dsf"});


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
                ], {"data-vn-key": "halm:" + a.host + ":" + a.alarm + ":" + i, "data-ask-key": safeAskKey(a.ask_key)});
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
                ], {"data-vn-key": "orph:" + v.vc + ":" + v.name, "data-ask-key": safeAskKey(v.ask_key)});
              }))
            ])
          : el("p", "vn-muted", "No orphaned or inaccessible VMs detected.")
      ])
    ], {"data-vn-key": "vi:orphans"});

    return el("div", "vn-stack", [
      el("div", (d.vcenters.length >= 3 ? "vn-stack" : "vn-grid2")+" vn-vi-health", [vcPanel, clPanel], {"data-vn-key":"vi:health"}),
      grpBar(),
      hierPanel,
      grpSelBar(),
      el("div", "vn-grid2", [alarmsPanel, orphanPanel], {"data-vn-key": "vi:g2"}), dsForecastPanel
    ], {"data-vn-key": "tab:vmware"});
  }

  /* ---------------- TAB 3: NETAPP ---------------- */
  var aggregateDialog, aggregateOpener, copyLines = [];

  function aggregateButton(a, label) {
    return el("button", "vn-btn sm", label || (a.cluster + ":" + a.name + " " +
      (a.pct == null ? "not read" : Math.round(a.pct) + "%") + " ›"),
      {type: "button", "data-act": "aggr", "data-aggr": a.id, title: "Inspect aggregate storage dependencies for " + (a.name || a.id)});
  }

  function openAggregate(id, opener) {
    aggregateOpener = opener;
    history.replaceState(history.state, "", "#aggr=" + encodeURIComponent(id));
    syncAggregate();
  }

  function closeAggregate() {
    history.replaceState({opsTab: ST.tab}, "", "#" + ST.tab);
    syncAggregate();
  }

  function diskUsed(bytes) {
    return bytes == null ? "Not read" : (bytes / 1073741824).toLocaleString(undefined, {maximumFractionDigits: 2}) + " GiB";
  }

  function vmTable(vms) {
    return el("table", "vn-tbl", [
      el("thead", "", el("tr", "", ["VM", "Host", "Power", "Disk used"].map(function (t) { return el("th", "", t); }))),
      el("tbody", "", vms.map(function (v) {
        return el("tr", "", [v.name, v.host, v.power, diskUsed(v.committed)].map(function (t) { return el("td", "", el("span", "vn-cut", t, {title: t})); }),
          {"data-vn-key": "vm:" + (v.id || v.name)});
      }))
    ]);
  }

  function aggregateBody(a) {
    var stores = new Map((ST.data.datastores || [])
      .map(function (d) { return [d.id, d]; }));
    var volumeIds = new Set(a.volume_ids || []);
    var volumes = (ST.data.netapp.volumes || []).filter(function (v) { return volumeIds.has(v.id); });
    var unmapped = [];
    copyLines = ["Aggregate " + a.cluster + ":" + a.name];
    var unavailable = "datastores/VMs: not read (vCenter mapping unavailable)";
    var totals = a.mapping_available ? a.ds_count + " datastores, " + (a.vm_count_partial ? "at least " : "") +
      a.vm_count + " VMs" + (a.vm_unread_count ? ", " + a.vm_unread_count + " not read in detail" : " affected") : unavailable;
    copyLines.push(totals);
    var tree = volumes.map(function (v, i) {
      copyLines.push("  Volume " + v.svm + ":" + v.name);
      var children = (v.ds_ids || []).map(function (id) { return stores.get(id); })
        .filter(function (d) { return d && d.vol_id === v.id; });
      if (!children.length && a.mapping_available) { unmapped.push(v.name); copyLines.push("    Not mapped"); }
      return el("details", "vn-dependency", [
        el("summary", "", v.name + " · " + (v.pct == null ? "Not read" : v.pct + "% used")),
        sub2("Size " + v.size_text + " · Growth " + v.growth_text + " · Snapshot reserve " +
          diskUsed(v.snap_reserve) + " · SnapMirror " + (v.mirror_role || "not read")),
        ...children.map(function (d, j) {
          copyLines.push("    Datastore " + d.vc + " / " + d.name);
          var ranked = (d.vms || []).slice().sort(function (x, y) {
            return (y.committed ?? -1) - (x.committed ?? -1) || x.name.localeCompare(y.name);
          });
          ranked.forEach(function (vm) { copyLines.push("      VM " + [vm.name, vm.host, vm.power, diskUsed(vm.committed)].join(" · ")); });
          (d.unread_vm_ids || []).forEach(function (id) { copyLines.push("      VM " + id + " · not read in detail"); });
          return el("details", "vn-store", [
            el("summary", "", d.name + " · " + d.vm_count + " VMs" +
              (d.unread_vm_ids?.length ? ", " + d.unread_vm_ids.length + " not read in detail" : "")),
            sub2(ranked.some(function (vm) { return vm.committed != null; }) ? "Biggest VMs by disk used" : "VMs (disk used per VM not read)"), vmTable(ranked.slice(0, 3)),
            ranked.length > 3 ? el("details", "vn-more", [
              el("summary", "", "Show " + (ranked.length - 3) + " more"), vmTable(ranked.slice(3))
            ]) : null
          ], {open: i === 0 && j === 0, "data-vn-key": "store:" + d.id});
        })
      ], {open: i === 0, "data-vn-key": "volume:" + v.id});
    });
    return [
      el("div", "vn-row", [chip(a.sev, a.sev), sub2(a.stale_label || ("Read " + (a.age_text || "not read")))]),
      meterBox(a.pct, a.warn, a.crit, a.sev, "Warn " + a.warn + "% · Crit " + a.crit + "% · Expand max " +
        a.expand_max_pct + "%", a.expand_max_pct),
      share(a.cluster + ":" + a.name, [a.sev, a.free_text + " free / " + a.size_text, totals]),
      el("p", "", "Size " + a.size_text + " · Free " + a.free_text + " · Days to full " + a.days_text),
      el("div", "vn-row", [el("a", "vn-btn sm", "NetApp - expand", {href: expandHref()}),
        share("Affected list · " + a.name, copyLines),
        el("button", "vn-btn sm", "Copy list", {type: "button", "data-copy-aggr": "1"}),
        el("span", "vn-sub2", "", {role: "status", "data-copy-status": "1"})]),
      el("h3", "", "Storage dependencies"), sub2(volumes.length + " volumes, " + totals),
      ...tree, unmapped.length ? el("p", "", [el("strong", "", "Not mapped"), sub2(unmapped.join(", "))]) : null
    ];
  }

  function syncAggregate() {
    var id = "";
    if (location.hash.startsWith("#aggr=")) {
      try { id = decodeURIComponent(location.hash.slice(6)); } catch (e) {}
    }
    if (!id) {
      if (aggregateDialog && aggregateDialog.open) {
        aggregateDialog.close();
        (aggregateOpener && aggregateOpener.isConnected ? aggregateOpener : UI.tabBtns[ST.tab]).focus();
        aggregateOpener = null;
      }
      return;
    }
    if (!aggregateDialog) {
      aggregateDialog = el("dialog", "vn-aggr-dialog", null, {"aria-labelledby": "vn-aggr-title"});
      ROOT.appendChild(aggregateDialog);
      aggregateDialog.addEventListener("cancel", function (e) { e.preventDefault(); closeAggregate(); });
      aggregateDialog.addEventListener("click", function (e) {
        if (e.target.closest("[data-close-aggr]") || (e.target === aggregateDialog &&
            e.clientX < aggregateDialog.getBoundingClientRect().left)) closeAggregate();
        else if (e.target.closest("[data-copy-aggr]")) {
          var status = aggregateDialog.querySelector("[data-copy-status]");
          if (!navigator.clipboard) { status.textContent = "Clipboard unavailable"; return; }
          navigator.clipboard.writeText(copyLines.join("\n")).then(function () { status.textContent = "Dependency list copied"; },
            function () { status.textContent = "Clipboard unavailable"; });
        }
      });
    }
    var a = (ST.data.netapp.aggregates || []).find(function (x) { return x.id === id; });
    var header = el("header", "vn-between", [
      el("h2", "", a ? a.cluster + ":" + a.name : "Aggregate unavailable", {id: "vn-aggr-title"}),
      el("button", "vn-btn sm", "Close", {type: "button", "data-close-aggr": "1", autofocus: true})
    ]);
    patchChildrenByKey(aggregateDialog, el("div", "", [header, el("section", "vn-aggr-body",
      a ? aggregateBody(a) : "This aggregate is missing from the current inventory.", {"data-vn-key": "inspect:" + id})]), false);
    if (!aggregateDialog.open) aggregateDialog.showModal();
  }

  function unreadBadge(errors, unreadLabel) {
    var n = Array.isArray(errors) ? errors.length : 0;
    if (!n) return null;
    var lbl = unreadLabel || (n === 1 ? "1 cluster not read" : (n + " clusters not read"));
    return chip("unknown", lbl, {title: errors.join("; ")});
  }

  function bandRows(items, panel, render, selected) {
    const route = panel === "mirror";
    const columns = route ? 4 : selected == null ? 5 : 0;
    const broken = s => /broken/i.test(s.state+" "+s.health_label) || s.healthy === false;
    const severity = x => route && broken(x) ? 4 : ({crit:3,warn:2,ok:0})[x.sev] ?? 1;
    const worst = (a,b) => severity(b)-severity(a) ||
      (b.lag_min ?? b.pct ?? b.used_pct ?? 0) - (a.lag_min ?? a.pct ?? a.used_pct ?? 0);
    if (!multi() && !route && !items.some(x => siteOf(x) === NO_SITE)) return items.slice().sort(worst).map(render);
    const groups = buckets(items, route ? s => (s.src_site || noSiteLabel)+" → "+(s.dst_site || noSiteLabel) : siteOf);
    const compare = centerOrder(alertChains());
    groups.forEach(([,list]) => list.sort(worst));
    groups.sort(([a,x],[b,y]) => route ? worst(x[0],y[0]) || a.localeCompare(b) :
      Number(b === selected)-Number(a === selected) || compare(a,b));
    return groups.flatMap(([label,list]) => {
      const key = panel+":"+label;
      const counts = route ? [list.length+" · "+list.filter(broken).length+" broken"] : [String(list.length)];
      if (columns && !route) {
        const peak = list.reduce((max,x) => Math.max(max,x.pct ?? -1),-1);
        if (peak >= 0) counts.push("Peak "+peak.toFixed(1)+"%");
      }
      if (!multi() && !route && label !== NO_SITE) return list.map(render);
      const button = foldButton(key,label === NO_SITE ? noSiteLabel : label,counts);
      const header = columns ? el("tr","vn-band-row",el("td","",button,{colspan:columns}),{"data-vn-key":"band:"+key}) : button;
      return [header,...(isOpen(key) ? list.map(render) : [])];
    });
  }

  function cascade(s, links) {
    const before = s.src_cluster && links.inbound.get(JSON.stringify([s.src_cluster,s.src]));
    const after = s.dst_cluster && links.outbound.get(JSON.stringify([s.dst_cluster,s.dst]));
    return before || after ? sub2([before?.src_site,s.src_site,s.dst_site,after?.dst_site].filter(Boolean).join(" → ")) : null;
  }

  function serviceRows(datastores) {
    const byId = new Map(datastores.map(ds => [ds.id,ds]));
    const rows = [];
    for (const svc of ST.data.what_breaks?.services || []) {
      if (!matchesSiteOnly(svc)) continue;
      const chains = svc.chains.map(id => byId.get(id)).filter(Boolean);
      if (!chains.length) continue;
      if (ST.q && !matchesFilter({name:svc.name,pri:svc.pri,site:svc.site}) && !chains.some(ds => {
        const {vms,services,...storage} = ds;
        return matchesFilter(storage) || vms.some(vm => (vm.svc === svc.name || vm.memberships?.some(m => m.name === svc.name)) && matchesFilter({...vm,site:ds.site}));
      })) continue;
      const site = siteOf(svc);
      rows.push({...svc,site,chains,p1:svc.pri === "P1" ? svc.vms : 0,key:"wbs:"+svc.pri+":"+site+":"+svc.name});
    }
    return rows;
  }

  function serviceTree(datastores) {
    const rows = serviceRows(datastores);
    const riskOnly = isOpen("wbs:risk");
    const worst = (a,b) => b.rank-a.rank || b.p1-a.p1 || a.name.localeCompare(b.name);
    const states = ["ok","warn","crit"];
    const places = new Map((ST.data?.centers || []).map(c => [c.code,c.place]));
    function summary(list) {
      const chains = new Set(list.flatMap(r => r.chains));
      return [countText(new Set(list.flatMap(r => r.vm_ids)).size,"VM"),countText(chains.size,"chain")];
    }
    function counts(list) {
      return [list.filter(r => r.rank).length+" at risk",...summary(list)];
    }
    const na = ST.data.netapp;
    const aggregates = new Map((na.aggregates || []).map(a => [a.id,a]));
    const volumes = new Map((na.volumes || []).map(v => [v.id,v]));
    const alerts = new Map(allAlertsList().map(a => [a.key,a]));
    const words = {ok:"OK",warn:"Warning",crit:"Critical",unknown:"Unknown"};
    function chainCard(row,ds) {
      const key = row.key+":ds:"+ds.id;
      const parts = [
        ["Aggr",aggregates.get(ds.chain_aggr_id),ds.aggr_name,na.aggr_warn,na.aggr_crit],
        ["Vol",volumes.get(ds.vol_id),ds.vol_name,na.vol_warn,na.vol_crit],
        ["DS",ds,ds.name,ds.warn,ds.crit]
      ];
      const hits = ds.chain_alerts.map(id => alerts.get(id)).filter(Boolean);
      const p1 = (ds.vms || []).filter(v => v.pri === "P1");
      const summary = countText(hits.length,"alert")+(hits.length ? ": "+hits.map(a => a.title).join(" · ") : "");
      const sev = ["crit","warn","unknown","ok"].find(state => ds.chain_states.includes(state));
      return el("article","vn-chain "+sev,[
        el("div","vn-chain-head",[
          chip(sev,words[sev]),el("strong","vn-cut",ds.name,{title:ds.name}),
          el("button","vn-btn sm","Trace →",{
            type:"button","data-act":"wb","data-wb-kind":"ds","data-wb-id":ds.id,
            "data-trace":row.site,"aria-label":"Trace "+ds.name,"data-vn-key":key+":trace"
          })
        ]),
        p1.length ? el("div","vn-impact-names",countText(p1.length,"P1 VM")+" · "+p1.slice(0,3).map(v => v.name).join(", ")+
          (p1.length > 3 ? " +"+(p1.length-3)+" more" : "")) : null,
        ...parts.map(([label,item,fallback,w,c],i) => {
          const name = item?.name || fallback || "Unmatched";
          const state = ds.chain_states[i], warn = item?.warn ?? w, crit = item?.crit ?? c;
          const latency = i === 1 && hits.find(a => a.condition === "perf_latency");
          const reason = [item?.reason, latency && latency.title, i === 2 && ds.accessible === false && "Inaccessible"]
            .filter(Boolean).join(" · ");
          const bar = meterBox(i === 2 ? ds.used_pct : item?.pct,warn,crit,state,"W "+warn+" · C "+crit+"%");
          bar.title = "Warning "+warn+"% · Critical "+crit+"%";
          return el("div","vn-part",[
            el("span","vn-kind",(i ? "↳ " : "")+label),el("span","vn-cut",name,{title:name}),
            bar,chip(state,words[state]),
            reason ? chip(state+" vn-reason",reason,{title:reason}) : null
          ],{"data-vn-key":key+":"+label});
        }),
        el("span","vn-cut",summary,{title:summary})
      ],{"data-vn-key":key});
    }
    function service(row) {
      const state = row.rank ? states[row.rank] : row.chains.some(ds => ds.chain_states.includes("unknown")) ? "unknown" : "ok";
      const button = foldButton(row.key,row.name,[countText(row.vms,"VM"),
        chip(state,words[state]),"on "+countText(row.chains.length,"chain")],false,"vn-wbs-service");
      return [button,isOpen(row.key,false) ? el("div","vn-chains",row.chains.map(ds => chainCard(row,ds)),
        {"data-vn-key":row.key+":cards"}) : null];
    }
    const tree = [el("div","vn-tree-tools",[
      el("strong","",multi() ? "Group: Priority > Center > Service" : "Group: Priority > Service"),
      el("span","vn-muted",ST.site === "ALL" ? "All centers" : siteName(ST.site)),
      ...["Expand","Collapse"].map(action => el("button","vn-btn sm",action+" all",{
        type:"button","data-act":"wbs-all","data-open":String(action === "Expand"),"data-vn-key":"wbs:"+action
      })),
      el("button","vn-btn sm vn-risk-toggle",[el("span","vn-switch"),"Only at risk"],{
        type:"button","data-act":"wbs-risk","aria-pressed":String(riskOnly),"data-vn-key":"wbs:risk"
      })
    ],{"data-vn-key":"wbs:tools"})];
    for (const pri of priorities) {
      const list = rows.filter(r => r.pri === pri), key = "wbs:"+pri;
      const visible = list.filter(r => !riskOnly || r.rank);
      const totals = counts(visible);
      if (multi()) totals.push(countText(new Set(visible.map(r => r.site).filter(s => s !== NO_SITE)).size,"center"));
      tree.push(foldButton(key,pri+" services",totals,pri !== "P3","vn-priority "+pri));
      if (!isOpen(key,pri !== "P3")) continue;
      const groups = buckets(visible,r => r.site).map(([name,items]) => ({
        name,items:items.sort(worst),rank:items[0].rank,p1:items.reduce((n,r) => n+r.p1,0)
      })).sort((a,b) => Number(a.name === NO_SITE)-Number(b.name === NO_SITE) || worst(a,b));
      for (const {name,items} of groups) {
        const sub = key+":"+name;
        if (multi() || name === NO_SITE) {
          const label = name === NO_SITE ? noSiteLabel : [name,places.get(name)].filter(Boolean).join(" ");
          tree.push(foldButton(sub,label,counts(items),true,"vn-sub-band"));
          if (!isOpen(sub)) continue;
        }
        tree.push(...items.flatMap(service));
      }
      if (!visible.length) tree.push(el("div","vn-aw-empty","No matching "+pri+" services.",{"data-vn-key":key+":empty"}));
    }
    return el("section","vn-panel vn-wbs",[
      el("div","vn-panel-hd",el("h2","","P1 and P2 services at risk")), ...tree
    ],{"data-vn-key":"wbs:panel"});
  }

  function collectServices(datastores) {
    const services = new Map();
    function add(name, pri, vm) {
      if (!name) return;
      name = name.replace(/\s*\(P[123]\)$/,"");
      const key = name.trim().toLowerCase();
      if (!services.has(key)) services.set(key,{name,pri:pri || "P3",vms:new Set()});
      const svc = services.get(key);
      if (pri && pri < svc.pri) svc.pri = pri;
      if (vm) svc.vms.add(vm);
    }
    datastores.forEach(ds => {
      (ds.services || []).forEach(label => add(label,label.match(/P[123](?=\)$)/)?.[0]));
      (ds.vms || []).forEach(v => {
        const id = JSON.stringify([ds.vc,v.id || v.name]);
        add(v.svc,v.pri,id);
        (v.memberships || []).forEach(m => add(m.name,m.pri,id));
      });
    });
    return services;
  }

  function serviceGroups(datastores) {
    const services = collectServices(datastores);
    if (!services.size) return sub2("Non-VMware / Unmatched");
    return el("div","vn-services",priorities.map(pri => {
      const rows = Array.from(services.values()).filter(s => s.pri === pri)
        .sort((a,b) => b.vms.size-a.vms.size || a.name.localeCompare(b.name));
      if (!rows.length) return null;
      const key = "svc:"+pri;
      const limited = pri === "P2" && rows.length > 8;
      const initial = pri !== "P3";
      const label = !initial && !isOpen(key,false) ? "+"+rows.length+" P3" : pri+" services";
      const visible = limited && !isOpen("svc:more",false) ? rows.slice(0,5) : rows;
      return el("div","vn-row",[
        foldButton(key,label,[countText(new Set(rows.flatMap(r => Array.from(r.vms))).size,"VM")],initial,"vn-inline"),
        ...(isOpen(key,initial) ? visible.map(s => chip(priorityClass[pri],s.name+" · "+countText(s.vms.size,"VM"),
          {"data-vn-key":key+":"+s.name})) : []),
        limited && isOpen(key) ? foldButton("svc:more",isOpen("svc:more",false) ? "Show first 5" : "Show "+(rows.length-5)+" more",[],false,"vn-inline") : null
      ],{"data-vn-key":key});
    }),{"data-vn-key":"wb:services"});
  }

  // Supply scoped keys for the fixed parts of a row, including nested meter SVGs.
  function keyParts(node) {
    const slots = new Map();
    for (const child of node.children) {
      if (!child.hasAttribute("data-vn-key")) {
        const slot = child.localName+"."+(child.classList[0] || "")+":"+(child.dataset.act || "");
        const n = slots.get(slot) || 0;
        slots.set(slot,n+1);
        child.dataset.vnKey = "part:"+slot+n;
      }
      if (!child.title && child.matches(".vn-chip,.vn-mono,.vn-sub2,.vn-host-sub,.vn-disc-btn,.vn-meter-legend span,.vn-tbl td,.vn-tile-sub,.vn-tile-foot")) {
        child.title = child.textContent;
      }
      keyParts(child);
    }
  }

  function renderNetApp() {
    var d = ST.data;
    var na = d.netapp || {};
    var aggrs = (na.aggregates || []).filter(function (a) { return matchesFilter(a); });
    var allVols = (na.volumes || []).filter(function (v) { return matchesFilter(v); });
    var sm = (na.snapmirror || []).filter(function (s) { return matchesFilter(s); });
    const links = {inbound:new Map(),outbound:new Map()};
    for (const rel of na.snapmirror || []) {
      if (rel.src_cluster === rel.dst_cluster && rel.src === rel.dst) continue;
      links.inbound.set(JSON.stringify([rel.dst_cluster,rel.dst]),rel);
      links.outbound.set(JSON.stringify([rel.src_cluster,rel.src]),rel);
    }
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
              el("tbody", "", bandRows(aggrs, "aggregates", function (a) {
                var aWarn = a.warn != null ? a.warn : (na.aggr_warn || 85);
                var aCrit = a.crit != null ? a.crit : (na.aggr_crit || na.aggr_max_pct || 97);
                var aMax = a.expand_max_pct != null ? a.expand_max_pct : (na.aggr_max_pct || 97);
                return el("tr", "vn-aggr-row r-" + (a.sev || "unknown"), [
                  el("td", "", [aggregateButton(a, a.name + " ›"), sub2(a.node + " · " + a.cluster), a.stale_label ? sub2(a.stale_label) : null]),
                  el("td", "", meterBox(a.pct, aWarn, aCrit, a.sev, "lim " + Math.round(aWarn) + "/" + Math.round(aCrit) + "%")),
                  el("td", "num", [a.free_text, sub2("of " + a.size_text)]),
                  el("td", "num vn-hide-800", a.growth_text || "—"),
                  el("td", "", [
                    chip(a.sev || "unknown", a.pct == null ? "Unknown" : (a.days_text || "—")),
                    a.expand_blocked ? sub2("Past " + Math.round(aMax) + "% expand limit")
                      : (a.d97 != null ? sub2(Math.round(a.d97) + "d to " + Math.round(aMax) + "%") : null)
                  ])
                ], {"data-vn-key": "aggr:" + a.id, "data-act": "aggr", "data-aggr": a.id});
              }))
            ])
          : el("p", "vn-muted", "No NetApp aggregates read.")
      ])
    ], {"data-vn-key": "na:aggrs"});

    /* 2. Volumes & LUNs (A1 plain link, A3 ALL verified datastores, A4 worst LUN state + "N LUNs", A6 Unknown) */
    const overflows = allVols.filter(v => v.snap_overflow).length;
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
          overflows > 0 ? chip("crit", overflows + " Snap Reserve Overflow" + (overflows === 1 ? "" : "s")) : chip("ok", "0 Snap Overflows"),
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
              el("tbody", "", bandRows(shownVols, "volumes", function (v) {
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
                var snapTxt = v.snap_sev === "info" ? "No reserve" : v.snap_pct != null ? (v.snap_pct.toFixed(0) + "%") : "Not read";
                var vWarn = v.warn != null ? v.warn : (na.vol_warn || 85);
                var vCrit = v.crit != null ? v.crit : (na.vol_crit || 95);
                return el("tr", "r-" + (v.sev || "unknown"), [
                  el("td", "", [el("strong", "vn-mono", v.name), sub2([v.svm, v.proto].filter(Boolean).join(" · ")), v.reason ? chip(v.sev+" vn-reason", v.reason, {title:v.reason}) : null, v.stale_label ? sub2(v.stale_label) : null]),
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
              el("tbody", "", bandRows(sm, "mirror", function (s) {
                var smHealthLbl = s.health_label || (
                  s.healthy === false || /broken/i.test(s.state || "") ? "BROKEN" :
                  s.sev === "crit" ? "Lagging (crit)" :
                  s.sev === "warn" ? "Lagging" :
                  (s.sev === "ok" && s.healthy === true) ? "Healthy" : "Unknown"
                );
                return el("tr", "r-" + (s.sev || "unknown"), [
                  el("td", "vn-mono", [(s.src_site || noSiteLabel)+" · "+s.src, sub2("→ " + (s.dst_site || noSiteLabel)+" · "+s.dst),cascade(s,links)]),
                  el("td", "", [s.state, s.why ? sub2(s.why) : null]),
                  el("td", "num", [el("strong", "", s.lag_text || "—", {"data-vn-flash": "1"}), sub2("lim " + (s.limit_text || "24h"))]),
                  el("td", "", chip(s.sev || "unknown", smHealthLbl))
                ], {"data-vn-key": "sm:" + (s.id || JSON.stringify([s.src_cluster,s.src,s.dst_cluster,s.dst]))});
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
    var emsEventsCnt = (ST.site === "ALL" && !ST.q && ems.counts?.events) || emsRows.reduce((n,e) => n + (e.n || 1), 0);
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

    const tree = serviceTree(dss);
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
        if ((v.aggr_ids || []).includes(sel.id) || v.aggr_id === sel.id || (agObj && v.aggr === agObj.name && v.cluster === agObj.cluster)) {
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
        (vObj.aggr_ids || [vObj.aggr_id]).forEach(function (id) { if (id) activeAggrs[id] = true; });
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
        var volume = vols.find(function (v) { return v.id === dObj.vol_id; });
        (volume?.aggr_ids || []).forEach(function (id) { activeAggrs[id] = true; });
      }
    }

    /* Totals strictly match the site-filtered datastores displayed in column 4 */
    var linkedDsList = dss.filter(function (ds) { return !!activeDs[ds.id]; });
    var uniqVms = new Map();
    var maxVms = 0, maxP1 = 0, incomplete = false;
    linkedDsList.forEach(function (ds) {
      var identified = (ds.unread_vm_ids || []).length;
      (ds.unread_vm_ids || []).forEach(function (id) {
        var key = JSON.stringify([ds.vc, id]);
        if (!uniqVms.has(key)) uniqVms.set(key, false);
      });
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
    var partialP1 = incomplete || linkedDsList.some(function (ds) { return ds.unread_vm_ids?.length; });
    var totP1 = (partialP1 ? "at least " : "") + Math.max(Array.from(uniqVms.values()).filter(Boolean).length, maxP1);
    var adHit = [];
    linkedDsList.forEach(function (ds) {
      (ds.ad_dcs || []).forEach(function (dc) { if (adHit.indexOf(dc) < 0) adHit.push(dc); });
    });

    const selectedItem = agObj || vObj || dObj;
    const selLabel = selectedItem?.name || sel.id;
    const selected = siteOf(selectedItem);
    var siteTag = (ST.site && ST.site !== "ALL") ? (" [" + siteName(ST.site) + "]") : "";
    var banner = el("div", "vn-wb-summary" + (adHit.length ? " has-ad" : ""), [
      el("div", "", [
        el("strong", "", "Blast Radius" + siteTag + " for "),
        el("span", "vn-mono vn-cut", selLabel),
        ": " + totVms + " VMs (" + totP1 + " P1)",
        adHit.length ? el("span", "", [" ", chip("ad", "AD IMPACT: " + adHit.join(", "))]) : null
      ]), serviceGroups(linkedDsList)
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
    ].concat(aggrs.length ? bandRows(aggrs, "wb:aggrs", function (a) {
      return nodeBtn("aggr", a, a.pct != null ? a.pct.toFixed(1) + "%" : "Unknown", a.node + " · " + (a.days_text || "—"), sel.kind === "aggr" && sel.id === a.id, !!activeAggrs[a.id]);
    }, selected) : [el("div", "vn-muted", "No aggregates read.")]), {"data-vn-key": "wb:c1"});

    var col2 = el("div", "vn-wb-col", [
      el("div", "vn-wb-col-hd", [el("span", "", "2. Volume"), el("span", "", String(vols.length))])
    ].concat(vols.length ? bandRows(vols, "wb:vols", function (v) {
      var sub = [v.proto, v.lun_label || null, v.snap_pct != null ? ("Snap " + Math.round(v.snap_pct) + "%") : null, v.days_text].filter(Boolean).join(" · ");
      return nodeBtn("vol", v, v.pct != null ? v.pct.toFixed(1) + "%" : "Unknown", sub, sel.kind === "vol" && sel.id === v.id, !!activeVols[v.id]);
    }, selected) : [el("div", "vn-muted", "No volumes read.")]), {"data-vn-key": "wb:c2"});

    var col3 = el("div", "vn-wb-col", [
      el("div", "vn-wb-col-hd", [el("span", "", "3. VMware Datastore"), el("span", "", String(dss.length))])
    ].concat(dss.length ? bandRows(dss, "wb:dss", function (ds) {
      return nodeBtn("ds", ds, ds.used_pct != null ? ds.used_pct.toFixed(1) + "%" : "Unknown", ds.vm_count + " VMs (" + ds.p1_count + " P1) · " + (ds.days_text || "—"), sel.kind === "ds" && sel.id === ds.id, !!activeDs[ds.id]);
    }, selected) : [el("div", "vn-muted", "No datastores read.")]), {"data-vn-key": "wb:c3"});

    var col4Kids = [el("div", "vn-wb-col-hd", [el("span", "", "4. Impacted VMs & Services"), el("span", "", totVms + " VMs")])];
    if (linkedDsList.length) {
      col4Kids.push(...bandRows(linkedDsList, "wb:impact", function (ds) {
        var mounted = hosts.filter(function (h) { return h.vc === ds.vc && (h.datastores || []).indexOf(ds.name) >= 0; }).map(function (h) { return h.short; });
        var svcRow = el("div", "vn-row", (ds.services || []).map(function (s) {
          return chip(s.indexOf("P1") >= 0 ? "crit" : "info", s);
        }));
        const key = "wb:vms:"+ds.id, open = isOpen(key,false);
        const vms = (ds.vms || []).slice().sort((a,b) => a.pri.localeCompare(b.pri));
        const vmRow = el("div", "vn-impact-vms", (open ? vms : vms.slice(0,12)).map(v =>
          el("div","vn-row",[chip(priorityClass[v.pri],v.pri), v.name+" · "+v.svc+" ("+v.power+")",
            v.ad_dc ? chip("ad","AD DC") : null])
        ));
        return el("div", "vn-wb-node linked static-node", [
          el("strong", "vn-mono", ds.name),
          svcRow.childNodes.length ? svcRow : null,
          vmRow.childNodes.length ? vmRow : sub2("No VM list recorded"),
          vms.length > 12 ? foldButton(key,open ? "Show first 12" : "+"+(vms.length-12)+" more",[],false,"vn-more") : null,
          sub2("Mounted on: " + (mounted.join(", ") || (ds.hosts || []).join(", ") || "—"))
        ], {"data-vn-key": "wb4:" + ds.id});
      }, selected));
    } else {
      col4Kids.push(el("div", "vn-muted", "No verified VMware datastore matched to this volume (CIFS / SMB or not verified)."));
    }
    var col4 = el("div", "vn-wb-col", col4Kids, {"data-vn-key": "wb:c4"});

    return el("div", "vn-stack", [tree, el("div", "vn-panel", [
      el("div", "vn-panel-hd", [
        el("h2", "", '⚡ "What Breaks" Chain: Aggregate → Volume → Datastore → VMs & Services'),
        el("div", "vn-panel-meta", [chip("info", "Click any card to trace upstream & downstream")])
      ]),
      el("div", "vn-panel-bd", [banner, el("div", "vn-wb-grid", [col1, col2, col3, col4])])
    ], {"data-vn-key":"wb:chain"})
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
          el("span", "", ST.err),
          el("button", "vn-btn sm", "↻ Retry now", {type: "button", "data-act": "retry-fetch", title: "Retry refreshing telemetry now"})
        ], {role: "alert", id: "vn-refresh-err", "data-vn-key": "body:err"}));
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
      keyParts(content);
      bodyItems.push(content);
    }

    var highlight = !!(isLiveRefresh && ST.hasRendered);
    patchChildrenByKey(UI.bodyHost, el("div", "", bodyItems), highlight);
    if (ST.data) { ST.hasRendered = true; syncAggregate(); applyAskMarks(false); }
  }

  /* 1.188.0: Ask ACT row marking on VI & NetApp (safe keys only, persists across 45s in-place refresh) */
  var ASK_MARK_STORE = "sa_ask_mark_v1";
  var ASK_MARK = {keys: [], summary: ""};

  function askUser() {
    var s = document.getElementById("ask-act");
    return (s && s.dataset.user) || "";
  }

  function safeAskKey(k) {
    var s = String(k || "");
    return /^[a-z0-9-]+$/.test(s) ? s : "";
  }

  function clearAskMarks() {
    ASK_MARK = {keys: [], summary: ""};
    try { sessionStorage.removeItem(ASK_MARK_STORE); } catch (e) {}
    applyAskMarks(false);
  }

  function applyAskMarks(scrollToFirst) {
    if (!UI.bodyHost || !UI.askMarkBar) return;
    var prev = UI.bodyHost.querySelectorAll(".vn-ask-marked");
    for (var i = 0; i < prev.length; i++) prev[i].classList.remove("vn-ask-marked");
    if (!ASK_MARK.keys.length) {
      UI.askMarkBar.hidden = true;
      return;
    }
    var want = {};
    for (var j = 0; j < ASK_MARK.keys.length; j++) want[ASK_MARK.keys[j]] = true;
    var matched = 0, first = null;
    var nodes = UI.bodyHost.querySelectorAll("[data-ask-key]");
    for (var n = 0; n < nodes.length; n++) {
      var ak = nodes[n].getAttribute("data-ask-key");
      if (ak && want[ak]) {
        nodes[n].classList.add("vn-ask-marked");
        if (!first) first = nodes[n];
        matched++;
      }
    }
    var txt = UI.askMarkBar.querySelector(".vn-ask-mark-txt");
    if (txt) {
      var label = matched + (matched === 1 ? " row marked" : " rows marked");
      if (ASK_MARK.summary) label += ": " + ASK_MARK.summary;
      txt.textContent = label;
    }
    UI.askMarkBar.hidden = false;
    if (scrollToFirst && first) first.scrollIntoView({block: "center"});
  }

  function markFromAskAct(payload) {
    if (!payload || !Array.isArray(payload.keys)) return;
    var cleaned = payload.keys.map(safeAskKey).filter(Boolean);
    if (!cleaned.length) { clearAskMarks(); return; }
    ASK_MARK = {user: askUser(), keys: cleaned, summary: String(payload.summary || "").slice(0, 180)};
    try { sessionStorage.setItem(ASK_MARK_STORE, JSON.stringify(ASK_MARK)); } catch (e) {}
    ST.showAllStores = true;
    if (ST.tab !== "vmware" && !ONLY_TAB) {
      switchTab("vmware", false);
    } else if (ST.data) {
      renderContent(false);
    }
    applyAskMarks(true);
  }
  window.viNetAppMark = markFromAskAct;
  try {
    var pendingMark = sessionStorage.getItem(ASK_MARK_STORE);
    if (pendingMark) {
      var parsedMark = JSON.parse(pendingMark);
      if (!askUser() || !parsedMark || parsedMark.user !== askUser()) {      // another person's marks in this tab
        sessionStorage.removeItem(ASK_MARK_STORE);
      } else if (Array.isArray(parsedMark.keys)) {
        ASK_MARK = {user: parsedMark.user, keys: parsedMark.keys.map(safeAskKey).filter(Boolean), summary: String(parsedMark.summary || "").slice(0, 180)};
        if (ASK_MARK.keys.length) {
          ST.showAllStores = true;
          if (!ONLY_TAB) ST.tab = "vmware";
        }
      }
    }
  } catch (e) {}

  function hmNow() {
    var z = (ST.data && ST.data.zone) || "UTC";
    try {
      return new Intl.DateTimeFormat("en-GB", {hour: "2-digit", minute: "2-digit", timeZone: z}).format(new Date());
    } catch (e) {
      return new Date().toISOString().slice(11, 16);
    }
  }

  /* ONE rule: a response is applied (and appliedSeq advances) only if it fully validates AND renders without throwing.
     Anything else (error, empty 200, invalid shape, render throw) keeps the old board, shows the red
     "Refresh failed HH:MM - showing data from HH:MM" banner and marks the P1 tile Stale; appliedSeq does NOT advance,
     so an older in-flight response that is valid may still land. */
  function fetchData(manual) {
    var seq = ++ST.reqSeq;
    ST.inflight += 1;
    ST.fetching = true;
    function done() {
      ST.inflight = Math.max(0, ST.inflight - 1);
      ST.fetching = ST.inflight > 0;
    }
    fetch(SRC, {credentials: "same-origin"})
      .then(function (r) {
        return readResponseJson(r).then(function (doc) {
          if (!r.ok) throw new Error((doc && doc.error) || ("HTTP " + r.status));
          if (!isValidOpsModel(doc)) throw new Error("Empty or invalid ops model response");
          return doc;
        });
      })
      .then(function (doc) {
        if (seq <= ST.appliedSeq) { done(); return; }
        var prevData = ST.data, prevErr = ST.err, prevAt = ST.dataAtHm, prevSite = ST.site, prevNote = ST.siteResetNote;
        var isLive = ST.hasRendered, prevMode = GRP.mode, prevPick = ST.wbSel;
        ST.data = doc;
        if (multi() && !GRP.savedMode) GRP.mode = "center";
        if (!multi() && GRP.mode === "center") GRP.mode = "cluster";
        ST.err = "";
        ST.dataAtHm = hmNow();
        try {
          renderShellState(isLive);
          renderContent(isLive);
        } catch (e) {
          ST.data = prevData;
          GRP.mode = prevMode;
          ST.wbSel = prevPick;
          ST.err = prevErr;
          ST.dataAtHm = prevAt;
          ST.site = prevSite;             /* a response that dropped the selected site must not reset it when it is thrown away */
          ST.siteResetNote = prevNote;
          throw e;
        }
        ST.appliedSeq = seq;
        done();
        grpFetch();                     /* 1.159.0: the shared groups too (the wall TV picks up a change within one refresh) */
        if (manual) showToast("Refreshed VI & NetApp telemetry");
      })
      .catch(function (err) {
        done();
        if (seq <= ST.appliedSeq) return;
        ST.err = "Refresh failed " + hmNow() + " - showing data from " + (ST.dataAtHm || "earlier") + " (" + String((err && err.message) || err) + ")";
        try {
          renderShellState(false);
          renderContent(false);
        } catch (e2) {}
      });
  }

  window.addEventListener("hashchange", function () {
    var ht = hashTab();
    if (ht && ht !== ST.tab) switchTab(ht, false);
    else if (ST.data) syncAggregate();
  });

  mountShell();
  renderShellState(false);
  fetchData(false);

  if (!FREEZE) {
    setInterval(function () {
      grpTvTick();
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
