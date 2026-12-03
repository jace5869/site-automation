/* 1.153.0: Operations VI & NetApp tabbed workspace (Neon v1)
   Tabs: Overview, VMware, NetApp, What breaks (URL hash + localStorage remembered).
   Feeds: /portal/api/ops (existing live vCenter, ONTAP, SolarWinds & NetApp DB data only).
   Strict CSP: pure DOM/SVG APIs only (no HTML string injection, no inline style attributes). */
(function () {
  "use strict";

  var ROOT = document.getElementById("vi-netapp");
  if (!ROOT) return;

  var SRC = ROOT.getAttribute("data-src") || "/portal/api/ops";
  var FB_SRC = ROOT.getAttribute("data-feedback-src") || "/portal/api/ops/feedback";
  var FB_LIST = ROOT.getAttribute("data-feedback-list") || "/portal/ops/feedback";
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
    openHostsInit: false,
    openDs: {},
    showAllVols: false,
    perfMode: "lat",
    wbSel: null,
    teamsModal: null
  };

  if (ST.tv) document.documentElement.classList.add("vn-tv-mode");

  function csrfToken() {
    var m = document.querySelector('meta[name="portal-token"]');
    return m ? (m.getAttribute("content") || "") : "";
  }

  function el(tag, cls, kids, attrs) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (attrs) {
      var ks = Object.keys(attrs);
      for (var i = 0; i < ks.length; i++) {
        var k = ks[i];
        if (attrs[k] != null && attrs[k] !== false) {
          n.setAttribute(k, attrs[k] === true ? "" : String(attrs[k]));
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

  function chip(cls, text) {
    return el("span", "vn-chip" + (cls ? " " + cls : ""), text);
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
    toastTimer = setTimeout(function () { toastEl.hidden = true; }, 2800);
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

  function matchesFilter(obj, extraHay) {
    if (ST.site && ST.site !== "ALL") {
      var s = obj && obj.site ? String(obj.site).toUpperCase() : "";
      if (s && s !== "VI" && s !== ST.site) return false;
    }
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
    var sevCls = isMaint ? "maint" : isDown ? "crit" : (has && val >= crit) ? "crit" : (has && val >= warn) ? "warn" : "ok";
    var wi = pt(wP, r - 5), wo = pt(wP, r + 4);
    var ci = pt(cP, r - 5), co = pt(cP, r + 4);
    var txt = isDown ? "DOWN" : !has ? "—" : (Math.round(val) + "%");
    var limTxt = "lim " + Math.round(warn) + "/" + Math.round(crit) + "%";
    var kids = [svgEl("path", {d: arc(0, 1), class: "vn-svg-track"})];
    if (pct > 0.01) kids.push(svgEl("path", {d: arc(0, pct), class: "vn-svg-arc " + sevCls}));
    kids.push(
      svgEl("line", {x1: wi[0].toFixed(1), y1: wi[1].toFixed(1), x2: wo[0].toFixed(1), y2: wo[1].toFixed(1), class: "vn-svg-tick-w"}),
      svgEl("line", {x1: ci[0].toFixed(1), y1: ci[1].toFixed(1), x2: co[0].toFixed(1), y2: co[1].toFixed(1), class: "vn-svg-tick-c"}),
      svgEl("text", {x: "40", y: "39", "text-anchor": "middle", "font-size": isDown ? "10.5" : "13", class: "vn-svg-val" + (isDown ? " crit" : isMaint ? " maint" : "")}, txt),
      svgEl("text", {x: "40", y: "53", "text-anchor": "middle", "font-size": "8", class: "vn-svg-lim"}, limTxt)
    );
    return el("div", "vn-gbox", [
      svgEl("svg", {viewBox: "0 0 80 60", role: "img", "aria-label": label + " " + txt + " (" + limTxt + ")"}, kids),
      el("span", "vn-glbl", label)
    ]);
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
    ]);
  }

  /* SVG Limit Bar (100% CSP-safe, zero inline CSS) */
  function meterBox(pct, warn, crit, sev, legendRight) {
    var has = typeof pct === "number" && isFinite(pct);
    var p = has ? Math.max(0, Math.min(100, pct)) : 0;
    var w = Math.max(0, Math.min(100, warn));
    var c = Math.max(0, Math.min(100, crit));
    var kids = [svgEl("rect", {x: "0", y: "2", width: "100", height: "8", rx: "2", class: "vn-meter-bg"})];
    if (has && p > 0) {
      kids.push(svgEl("rect", {x: "0", y: "2", width: p.toFixed(1), height: "8", rx: "2", class: "vn-meter-fill " + (sev || "ok")}));
    }
    kids.push(
      svgEl("line", {x1: w.toFixed(1), y1: "0", x2: w.toFixed(1), y2: "12", class: "vn-meter-mw"}),
      svgEl("line", {x1: c.toFixed(1), y1: "0", x2: c.toFixed(1), y2: "12", class: "vn-meter-mc"})
    );
    var pctTxt = has ? p.toFixed(1) + "%" : "Not read";
    var limTxt = legendRight || ("lim " + Math.round(warn) + "/" + Math.round(crit) + "%");
    return el("div", "vn-meter-wrap", [
      svgEl("svg", {viewBox: "0 0 100 12", preserveAspectRatio: "none", class: "vn-meter-svg", role: "img", "aria-label": pctTxt + " (" + limTxt + ")"}, kids),
      el("div", "vn-meter-legend", [el("span", "", pctTxt), el("span", "", limTxt)])
    ]);
  }

  /* Feedback Bar (Useful / Wrong / Noisy -> POST /portal/api/ops/feedback) */
  function fbControl(itemId, itemType, title, light) {
    var me = (ST.data && ST.data.me) || {};
    if (me.can_feedback === false) return null;
    var sent = ST.fbSent[itemId] || "";
    var isOpen = ST.fbOpen && ST.fbOpen.id === itemId;
    var bar = el("div", "vn-fb-bar" + (light ? " light" : ""));
    bar.addEventListener("click", function (ev) { ev.stopPropagation(); });
    [["useful", "Useful"], ["wrong", "Wrong"], ["noisy", "Noisy"]].forEach(function (pair) {
      var active = (isOpen && ST.fbOpen.rating === pair[0]) || (!isOpen && sent === pair[0]);
      var b = el("button", "vn-fb-btn", pair[1], {type: "button", "aria-pressed": active ? "true" : "false", "data-fb-rating": pair[0]});
      b.addEventListener("click", function (ev) {
        ev.stopPropagation();
        ST.fbOpen = {id: itemId, itemType: itemType, title: title, rating: pair[0]};
        renderContent();
      });
      bar.appendChild(b);
    });
    var wrap = el("div", "", [bar]);
    if (isOpen) {
      var inp = el("input", "", null, {type: "text", placeholder: "Optional note (" + ST.fbOpen.rating + ")…", "aria-label": "Feedback comment", maxlength: "500"});
      var sendBtn = el("button", "vn-btn sm pri", "Send", {type: "button"});
      var cancelBtn = el("button", "vn-btn sm", "Cancel", {type: "button"});
      sendBtn.addEventListener("click", function (ev) {
        ev.stopPropagation();
        submitFeedback(ST.fbOpen, inp.value.trim());
      });
      cancelBtn.addEventListener("click", function (ev) {
        ev.stopPropagation();
        ST.fbOpen = null;
        renderContent();
      });
      var pop = el("div", "vn-fb-pop", [inp, sendBtn, cancelBtn]);
      pop.addEventListener("click", function (ev) { ev.stopPropagation(); });
      wrap.appendChild(pop);
    }
    return wrap;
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
    }).then(function (r) { return r.json().then(function (d) { return {ok: r.ok, d: d}; }); })
      .then(function (res) {
        if (res.ok) {
          ST.fbSent[fb.id] = fb.rating;
          ST.fbOpen = null;
          showToast("Feedback saved (" + fb.rating + ") for " + fb.title);
          renderContent();
        } else {
          showToast((res.d && res.d.error) || "Could not save feedback");
        }
      }).catch(function () {
        showToast("Network error saving feedback");
      });
  }

  /* Native Expand... Dialog (reuses portal's existing Run form in Check mode via portal.js fetchFrag) */
  function openExpandDialog(href, ctxInfo) {
    var dlg = document.getElementById("dlg");
    if (!dlg || !dlg.showModal || typeof window.fetchFrag !== "function") {
      window.location.assign(href);
      return;
    }
    var embedHref = href + (href.indexOf("?") < 0 ? "?embed=1" : "&embed=1");
    window.fetchFrag(embedHref)
      .then(function (frag) {
        var form = frag.querySelector("#run") || frag.querySelector("#f") || frag.querySelector("form");
        var h1 = frag.querySelector("h1, h2");
        if (!form) throw new Error("Form missing");
        var closeBtn = el("button", "dlg-x", "×", {type: "button", "aria-label": "Close"});
        closeBtn.addEventListener("click", function () { dlg.close(); });
        var hd = el("div", "dlg-h", [el("h2", "", (h1 && h1.textContent) || "NetApp - expand a volume", {id: "dlg-t"}), closeBtn]);
        dlg.replaceChildren(hd, frag);
        if (typeof window.initRun === "function") window.initRun(form);
        if (ctxInfo) {
          var btns = form.querySelector(".btns");
          if (btns) btns.before(el("p", "muted-line", ctxInfo));
        }
        dlg.showModal();
      }).catch(function () {
        window.location.assign(href);
      });
  }

  /* Share to Teams Modal (restores SAWallShare incident picture card + Save picture fallback) */
  function openTeamsModal(title, badgeText, summaryText, extra) {
    ST.teamsModal = {title: title, badge: badgeText || "ALERT", summary: summaryText || "", extra: extra || {}};
    renderModal();
  }

  function closeTeamsModal() {
    ST.teamsModal = null;
    renderModal();
  }

  function copyTeamsText(title, summary) {
    var plain = title + "\n" + summary + "\nAs of: " + ((ST.data && ST.data.as_of) || "") + "\n" + window.location.href;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(plain).then(function () {
        showToast("Copied Teams summary to clipboard");
        closeTeamsModal();
      }).catch(function () {
        showToast("Copy blocked by browser; select text in the preview box");
      });
    } else {
      showToast("Select and copy the preview text for Microsoft Teams");
    }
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
    renderShellState();
    renderContent();
  }

  function selectWhatBreaks(kind, id) {
    ST.wbSel = {kind: kind, id: id};
    if (ST.tab !== "whatbreaks") switchTab("whatbreaks");
    else renderContent();
  }

  /* Build Persistent Shell Once (so search input never loses focus) */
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
    var searchClr = el("button", "vn-search-clr" + (ST.q ? "" : " vn-hidden"), "×", {type: "button", "aria-label": "Clear search"});
    searchInp.addEventListener("input", function () {
      ST.q = searchInp.value.trim();
      if (ST.tab !== "whatbreaks") ST.wbSel = null;
      searchClr.classList.toggle("vn-hidden", !ST.q);
      renderContent();
    });
    searchClr.addEventListener("click", function () {
      ST.q = "";
      searchInp.value = "";
      searchClr.classList.add("vn-hidden");
      renderContent();
      searchInp.focus();
    });
    var searchBox = el("div", "vn-search", [el("span", "vn-search-ico", "⌕", {"aria-hidden": "true"}), searchInp, searchClr]);

    var siteSeg = el("div", "vn-seg vn-hidden", null, {role: "group", "aria-label": "Site filter", id: "vn-site-filter"});
    var roChip = el("span", "vn-chip maint", "Read-only", {title: "portal_ops_actions is off; no maintenance or unmanage launch buttons"});
    var pulseDot = el("span", "vn-pulse" + (ST.paused ? " paused" : ""), "", {"aria-hidden": "true"});
    var refreshTxt = el("span", "", ST.paused ? "Auto-refresh PAUSED" : ("Auto-refresh " + ST.countdown + "s"));
    var refreshChip = el("span", "vn-chip auto", [pulseDot, refreshTxt], {title: "Automatic background telemetry polling"});

    var pauseBtn = el("button", "vn-btn sm", ST.paused ? "▶ Resume" : "❚❚ Pause", {type: "button", "aria-pressed": ST.paused ? "true" : "false"});
    pauseBtn.addEventListener("click", function () {
      ST.paused = !ST.paused;
      renderShellState();
    });
    var nowBtn = el("button", "vn-btn sm", "↻ Now", {type: "button", title: "Refresh live feeds now"});
    nowBtn.addEventListener("click", function () {
      ST.countdown = 45;
      fetchData(true);
    });
    var tvBtn = el("button", "vn-btn sm", ST.tv ? "■ Exit TV" : "▣ TV Mode", {type: "button", "aria-pressed": ST.tv ? "true" : "false"});
    tvBtn.addEventListener("click", function () {
      ST.tv = !ST.tv;
      document.documentElement.classList.toggle("vn-tv-mode", ST.tv);
      renderShellState();
      showToast(ST.tv ? "TV Wall Mode ON" : "TV Wall Mode OFF");
    });
    var clockChip = el("span", "vn-chip vn-mono", "", {id: "vn-clock"});
    var fbLink = el("a", "vn-btn sm vn-hide-tv vn-hidden", "Feedback log", {href: FB_LIST});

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
      var b = el("button", "vn-tab-btn", [el("span", "", td[1])], {
        type: "button", role: "tab", "data-tab": td[0],
        "aria-selected": ST.tab === td[0] ? "true" : "false"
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
      renderShellState();
    });
    var freshRight = el("div", "vn-fresh-bar", [freshDots, pinTabBtn]);
    var tabsBar = el("section", "vn-tabs-bar", [tabsList, freshRight], {"aria-label": "Dashboard sections"});

    var searchBanner = el("div", "vn-wb-summary vn-hidden", null, {id: "vn-search-banner"});
    var bodyHost = el("div", "vn-stack", null, {id: "vn-body"});
    var modalHost = el("div", "vn-modal-bg", null, {id: "vn-teams-modal", role: "dialog", "aria-modal": "true", "aria-label": "Share to Microsoft Teams", hidden: true});
    modalHost.addEventListener("click", function (ev) { if (ev.target === modalHost) closeTeamsModal(); });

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

  function renderShellState() {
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

    /* Update Tab Badges & Selection */
    var sum = (d && d.summary) || {};
    var wb = (d && d.what_breaks) || {};
    var hot = wb.hottest;
    var tabSpecs = {
      overview: ["⊞ Overview", [
        sum.p1 ? el("span", "vn-tab-cnt c", sum.p1 + " P1") : null,
        sum.p2 ? el("span", "vn-tab-cnt w", sum.p2 + " P2") : null
      ]],
      vmware: ["🖥 VMware", [el("span", "vn-tab-cnt", (sum.hosts_total || 0) + " hosts · " + (sum.datastores || 0) + " DS")]],
      netapp: ["💾 NetApp", [el("span", "vn-tab-cnt", (sum.aggregates || 0) + " aggr · " + (sum.volumes || 0) + " vol")]],
      whatbreaks: ["⚡ What breaks", [
        (hot && hot.ad_dcs && hot.ad_dcs.length)
          ? el("span", "vn-tab-cnt c", "AD Impact")
          : el("span", "vn-tab-cnt", (sum.datastores || 0) + " chains")
      ]]
    };
    TABS.forEach(function (t) {
      var b = UI.tabBtns[t];
      if (!b) return;
      var spec = tabSpecs[t];
      b.setAttribute("aria-selected", ST.tab === t ? "true" : "false");
      b.replaceChildren.apply(b, [el("span", "", spec[0])].concat(spec[1].filter(Boolean)));
    });

    /* Site filter buttons */
    var sites = (wb && wb.sites) || [];
    if (sites.length >= 2) {
      UI.siteSeg.classList.remove("vn-hidden");
      var opts = ["ALL"].concat(sites);
      if (opts.indexOf(ST.site) < 0) ST.site = "ALL";
      UI.siteSeg.replaceChildren.apply(UI.siteSeg, opts.map(function (sc) {
        var sb = el("button", "", sc === "ALL" ? "All" : sc, {type: "button", "aria-pressed": ST.site === sc ? "true" : "false", "data-site": sc});
        sb.addEventListener("click", function () {
          ST.site = sc;
          renderShellState();
          renderContent();
        });
        return sb;
      }));
    } else {
      UI.siteSeg.classList.add("vn-hidden");
    }

    /* Per-source freshness tags (never leave green badges when a refresh error is active!) */
    var feeds = (d && d.feeds) || [];
    if (ST.err) {
      var errNodes = [el("span", "vn-age stale", "Refresh failed · last data stale", {title: ST.err})];
      feeds.forEach(function (f) {
        errNodes.push(el("span", "vn-age stale", f.name + ": stale (" + (f.age_text || "Not read") + ")", {title: ST.err}));
      });
      UI.freshDots.replaceChildren.apply(UI.freshDots, errNodes);
    } else if (feeds.length) {
      UI.freshDots.replaceChildren.apply(UI.freshDots, feeds.map(function (f) {
        var cls = f.kind === "ontap_db" ? (f.fresh === "ok" ? "db" : "stale") : (f.fresh || "stale");
        var lbl = f.name + ": " + (f.age_text || "Not read");
        return el("span", "vn-age " + cls, lbl, {title: (f.as_of || "") + (f.why ? " · " + f.why : "")});
      }));
    } else {
      UI.freshDots.replaceChildren(el("span", "vn-age stale", "No telemetry feeds configured"));
    }
    updateClock();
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
    var alerts = d.alerts || {p1: [], p2: [], p3: []};
    var p1 = (alerts.p1 || []).filter(function (x) { return matchesFilter(x); });
    var p2 = (alerts.p2 || []).filter(function (x) { return matchesFilter(x); });
    var p3 = (alerts.p3 || []).filter(function (x) { return matchesFilter(x); });

    /* 6 Metro Live Tiles */
    var topDs = dss[0] || null;
    var topAg = aggrs[0] || null;
    var hot = (d.what_breaks && d.what_breaks.hottest) || null;
    var smBad = sm.filter(function (s) { return s.sev === "crit" || s.sev === "warn"; }).length;
    var adP1 = p1.find(function (a) { return a.ad_impact; });
    var tileDefs = [
      {
        id: "t-p1", cls: "t-red", lbl: "P1 CRITICAL", tab: "overview",
        big: p1.length + " P1",
        sub: (sum.hosts_down || 0) + " host down · " + p2.length + " P2 · " + p3.length + " P3",
        foot: adP1 ? ("AD: " + adP1.ad_dc + " · Alert rail ↓") : (p1.length ? "See alert rail ↓" : "All clear")
      },
      {
        id: "t-vi", cls: "t-blue", lbl: "VI FLEET", tab: "vmware",
        big: (sum.hosts_online || 0) + "/" + (sum.hosts_total || 0) + " UP",
        sub: (sum.hosts_down || 0) + " down · " + (sum.hosts_maint || 0) + " grey maint · " + (sum.clusters || 0) + " clusters",
        foot: "Open VMware →"
      },
      {
        id: "t-ds", cls: "t-amber", lbl: "DATASTORES", tab: "vmware",
        big: (topDs && topDs.used_pct != null) ? topDs.used_pct.toFixed(1) + "%" : (dss.length + " DS"),
        sub: topDs ? (topDs.name + " (" + (topDs.days_text || "—") + ")") : "No datastores read",
        foot: "Lim " + Math.round((d.vmware && d.vmware.ds_warn) || 85) + "/" + Math.round((d.vmware && d.vmware.ds_crit) || 95) + "% · VMware →"
      },
      {
        id: "t-na", cls: "t-teal", lbl: "NETAPP RUNWAY", tab: "netapp",
        big: (topAg && topAg.pct != null) ? topAg.pct.toFixed(1) + "%" : (na.configured ? "—" : "OFF"),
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
      var pinBtn = el("button", "vn-pin-btn", pinned ? "◆ PINNED" : "◇ Pin", {type: "button", "aria-pressed": pinned ? "true" : "false"});
      pinBtn.addEventListener("click", function (ev) {
        ev.stopPropagation();
        ST.tilePinned[t.id] = !ST.tilePinned[t.id];
        writeLs(LS_PIN_TILES, ST.tilePinned);
        showToast(ST.tilePinned[t.id] ? "Tile pinned" : "Tile unpinned");
        renderContent();
      });
      var art = el("article", "vn-tile " + t.cls + (pinned ? " pinned" : ""), [
        el("div", "vn-tile-hd", [el("span", "", t.lbl), pinBtn]),
        el("div", "vn-tile-big", t.big),
        el("div", "vn-tile-sub", t.sub),
        fbControl(t.id, "tile", t.lbl, false),
        el("div", "vn-tile-foot", [el("span", "", t.foot)])
      ], {"data-tile-id": t.id});
      art.addEventListener("click", function () {
        if (t.tab !== ST.tab) switchTab(t.tab);
      });
      return art;
    }));

    /* Left: Priority Alert Rail */
    var shareOverviewBtn = el("button", "vn-btn sm", "↗ Share", {type: "button"});
    shareOverviewBtn.addEventListener("click", function () {
      var lines = [];
      p1.slice(0, 5).forEach(function (a) { lines.push("[P1] " + a.title + " — " + a.desc); });
      p2.slice(0, 5).forEach(function (a) { lines.push("[P2] " + a.title + " — " + a.desc); });
      p3.slice(0, 5).forEach(function (a) { lines.push("[P3] " + a.title + " — " + a.desc); });
      openTeamsModal("VI & NetApp Priority Summary", p1.length + " P1 · " + p2.length + " P2", lines.join("\n") || "All clear — no active alerts.",
        {sev: p1.length ? "crit" : p2.length ? "warn" : p3.length ? "info" : "ok"});
    });

    var railBody = el("div", "vn-panel-bd", null, {id: "vn-alert-rail"});
    railBody.appendChild(el("div", "vn-prio-hd p1", [el("span", "", "P1 — IMMEDIATE ACTION"), el("span", "", p1.length + " LOUD")]));
    if (p1.length) {
      p1.forEach(function (a) {
        var targetTab = a.target_slide === 1 ? "netapp" : (a.target_slide === 2 ? "whatbreaks" : "vmware");
        var actRow = el("div", "vn-row", [
          a.ad_impact ? chip("ad", "AD IMPACT · " + (a.ad_dc || "DC")) : null
        ]);
        var shB = el("button", "vn-btn sm", "↗ Share Teams", {type: "button"});
        shB.addEventListener("click", function () {
          openTeamsModal("P1 Alert: " + a.title, a.ad_impact ? "P1 · AD IMPACT" : "P1 CRITICAL", a.title + "\n" + a.desc + "\nAge: " + (a.age || "Active"), {sev: "crit", age: a.age || "Active", site: a.site || ""});
        });
        var goB = el("button", "vn-btn sm", "Inspect →", {type: "button"});
        goB.addEventListener("click", function () {
          if (a.share_ds && targetTab === "whatbreaks") {
            selectWhatBreaks("ds", a.share_ds);
          } else {
            if (a.share_host && targetTab === "vmware") ST.openHosts[a.share_host] = true;
            switchTab(targetTab);
          }
        });
        actRow.append(shB, goB);
        railBody.appendChild(el("article", "vn-alert-p1", [
          el("div", "vn-alert-p1-top", [el("span", "", "● P1 CRITICAL"), el("span", "vn-mono", a.age || "Active")]),
          el("div", "vn-alert-p1-title", a.title),
          el("div", "vn-alert-p1-desc", a.desc),
          actRow,
          fbControl(a.id, "alert", a.title, false)
        ]));
      });
    } else {
      railBody.appendChild(el("div", "vn-muted", "No active P1 alerts."));
    }

    railBody.appendChild(el("div", "vn-prio-hd p2", [el("span", "", "P2 — WARNINGS & FLAGS"), el("span", "", String(p2.length))]));
    if (p2.length) {
      p2.forEach(function (a) {
        railBody.appendChild(el("article", "vn-alert-p2", [
          el("div", "vn-between", [chip("warn", "P2"), el("span", "vn-mono vn-muted", a.age || "Active")]),
          el("div", "vn-alert-p2-title", a.title),
          el("div", "vn-alert-p2-desc", a.desc),
          fbControl(a.id, "alert", a.title, true)
        ]));
      });
    } else {
      railBody.appendChild(el("div", "vn-muted", "No active P2 warnings."));
    }

    var p3List = el("div", "vn-p3-list", p3.length ? p3.map(function (a) {
      return el("div", "vn-p3-row", [el("strong", "", a.title), " — " + a.desc, fbControl(a.id, "alert", a.title, true)]);
    }) : [el("div", "vn-p3-row", "No P3 advisory items.")]);
    railBody.appendChild(el("details", "vn-p3", [
      el("summary", "", [el("span", "", "▸ P3 — Advisory & Planned Maint (" + p3.length + ")"), el("span", "", "Expand")]),
      p3List
    ]));

    var railAside = el("aside", "vn-panel", [
      el("div", "vn-panel-hd", [
        el("h2", "", "⚠ Priority Alert Rail"),
        el("div", "vn-panel-meta", [shareOverviewBtn])
      ]),
      railBody
    ], {"aria-label": "Priority alerts"});

    /* Right: ESXi Host Gauges + 24h Sparklines (Read-Only, NO maintenance/unmanage buttons) */
    var fullViBtn = el("button", "vn-btn sm", "Full VMware View →", {type: "button"});
    fullViBtn.addEventListener("click", function () { switchTab("vmware"); });

    var hostCards = hosts.length ? hosts.map(function (h) {
      var stChip = h.maint ? chip("maint", "◆ PLANNED MAINT (GREY)") :
        h.state === "down" ? chip("crit", "● DOWN" + (h.down_age ? " (" + h.down_age + ")" : "")) :
        h.state === "warn" ? chip("warn", "! WARN") :
        h.state === "ok" ? chip("ok", "✓ ONLINE") : chip("unknown", "? NOT READ");
      var lim = h.limits || {cpu: [80, 92], mem: [85, 95]};
      var flags = el("div", "vn-row", [
        h.ad_impact ? chip("ad", "AD: " + (h.ad_dc || "DC")) : null,
        h.build_drift ? chip("warn", "Build Drift") : null,
        h.maint && h.maint_reason ? chip("maint", h.maint_reason + " (0 alarms)") : null,
        h.unmanaged ? chip(h.unmanaged.flagged ? "warn" : "maint", "Unmanaged " + (h.unmanaged.left_text || "")) : null
      ]);
      var shHost = el("button", "vn-btn sm", "↗ Teams", {type: "button"});
      shHost.addEventListener("click", function () {
        var msg = h.name + " (" + h.cluster + ")\nState: " + h.state + (h.maint ? " (Planned Maint)" : "") +
          "\nCPU: " + (h.cpu != null ? h.cpu + "%" : "—") + " · MEM: " + (h.mem != null ? h.mem + "%" : "—") +
          "\nVMs: " + h.vm_count + " · Build: " + (h.build || "—");
        openTeamsModal("ESXi Host: " + h.short, h.state.toUpperCase(), msg,
          {sev: {down: "crit", warn: "warn", ok: "ok", maint: "info"}[h.state] || "stale"});
      });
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
        flags.childNodes.length ? flags : null,
        el("div", "vn-host-foot", [
          el("span", "vn-muted", (h.datastores || []).length + " datastore" + ((h.datastores || []).length === 1 ? "" : "s") + (h.alarms && h.alarms.length ? " · " + h.alarms.length + " alarm(s)" : "")),
          shHost
        ])
      ]);
    }) : [el("p", "vn-muted", "No ESXi hosts match the current filter.")];

    var vmwLim = (d.vmware && d.vmware.limits) || (hosts[0] && hosts[0].limits) || {cpu: [80, 92], mem: [85, 95]};
    var sparkWinHdr = (d.vmware && d.vmware.spark_window) ? (" (" + d.vmware.spark_window + ")") : "";
    var hostsPanel = el("div", "vn-panel", [
      el("div", "vn-panel-hd", [
        el("h2", "", "ESXi Fleet Gauges & Sparklines" + sparkWinHdr),
        el("div", "vn-panel-meta", [
          chip("", "CPU " + Math.round(vmwLim.cpu[0]) + "/" + Math.round(vmwLim.cpu[1]) + "% · Mem " + Math.round(vmwLim.mem[0]) + "/" + Math.round(vmwLim.mem[1]) + "%"),
          fullViBtn
        ])
      ]),
      el("div", "vn-panel-bd", [el("div", "vn-host-grid", hostCards)])
    ]);

    /* Bottom Preview: Hot Datastores & Aggregates + Top Blast Radius */
    var capItems = dss.slice(0, 3).map(function (ds) {
      return el("div", "vn-cap-item", [
        el("div", "vn-between", [
          el("strong", "vn-mono", ds.name),
          chip(ds.sev, (ds.days_text || "—") + (ds.growth_text && ds.growth_text !== "—" ? " · " + ds.growth_text : ""))
        ]),
        meterBox(ds.used_pct, ds.warn || 85, ds.crit || 95, ds.sev, ds.free_text + " free · lim " + Math.round(ds.warn || 85) + "/" + Math.round(ds.crit || 95) + "%")
      ]);
    });
    if (topAg) {
      capItems.push(el("div", "vn-cap-item", [
        el("div", "vn-between", [
          el("strong", "vn-mono", topAg.name + " (Aggr)"),
          chip(topAg.sev, (topAg.days_text || "—") + (topAg.expand_blocked ? " · Expand BLOCKED" : ""))
        ]),
        meterBox(topAg.pct, topAg.warn || 85, topAg.crit || 97, topAg.sev, topAg.free_text + " free · lim " + Math.round(topAg.warn || 85) + "/" + Math.round(topAg.crit || 97) + "%")
      ]));
    }
    var goNaBtn = el("button", "vn-btn sm", "NetApp →", {type: "button"});
    goNaBtn.addEventListener("click", function () { switchTab("netapp"); });
    var capPanel = el("div", "vn-panel", [
      el("div", "vn-panel-hd", [el("h2", "", "Hot Datastores & Aggregates"), el("div", "vn-panel-meta", [goNaBtn])]),
      el("div", "vn-panel-bd", capItems.length ? capItems : [el("p", "vn-muted", "No datastore or aggregate capacity data read yet.")])
    ]);

    var goWbBtn = el("button", "vn-btn sm", "Open Chain →", {type: "button"});
    goWbBtn.addEventListener("click", function () { switchTab("whatbreaks"); });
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
      ]));
      var traceRow = el("div", "vn-row");
      dss.slice(0, 2).forEach(function (ds, idx) {
        var tb = el("button", "vn-btn sm" + (idx === 0 ? " pri" : ""), "Trace " + ds.name + " →", {type: "button"});
        tb.addEventListener("click", function () { selectWhatBreaks("ds", ds.id); });
        traceRow.appendChild(tb);
      });
      var shWb = el("button", "vn-btn sm", "↗ Share Blast Radius", {type: "button"});
      shWb.addEventListener("click", function () {
        openTeamsModal("Blast Radius: " + hot.ds_name, hasAd ? "P1 · AD IMPACT" : "BLAST RADIUS",
          "Chain: " + (hot.aggr_name || "?") + " -> " + (hot.vol_name || "?") + " -> " + hot.ds_name +
          "\nImpacted VMs: " + hot.vm_count + " (" + hot.p1_count + " P1)\nServices: " + ((hot.services || []).join(", ") || "VMware Workload"),
          {sev: hasAd ? "crit" : hot.sev});
      });
      traceRow.appendChild(shWb);
      wbKids.push(traceRow);
    } else {
      wbKids.push(el("p", "vn-muted", "No matched NetApp-to-VMware datastore chain available yet."));
    }
    var wbPanel = el("div", "vn-panel", [
      el("div", "vn-panel-hd", [el("h2", "", 'Top Blast Radius ("What Breaks")'), el("div", "vn-panel-meta", [goWbBtn])]),
      el("div", "vn-panel-bd", wbKids)
    ]);

    var rightCol = el("div", "vn-stack", [hostsPanel, el("div", "vn-grid2", [capPanel, wbPanel])]);
    return el("div", "vn-stack", [metro, el("div", "vn-split", [railAside, rightCol])]);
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
      ]);
    }) : [el("p", "vn-muted", "No VMware clusters read.")];
    var clPanel = el("div", "vn-panel", [
      el("div", "vn-panel-hd", [
        el("h2", "", "Clusters & vSphere HA State"),
        el("div", "vn-panel-meta", [chip("", clusters.length + " cluster" + (clusters.length === 1 ? "" : "s"))])
      ]),
      el("div", "vn-panel-bd", [el("div", "vn-grid3", clCards)])
    ]);

    /* 2. ESXi Hosts -> Datastores -> VMs with ONTAP "Backed by" */
    var toggleAllBtn = el("button", "vn-btn sm", "Expand / Collapse All", {type: "button"});
    toggleAllBtn.addEventListener("click", function () {
      var anyOpen = hosts.some(function (h) { return !!ST.openHosts[h.id]; });
      hosts.forEach(function (h) { ST.openHosts[h.id] = !anyOpen; });
      renderContent();
    });

    var hierTbody = el("tbody");
    hosts.forEach(function (h) {
      var isOpen = !!ST.openHosts[h.id] || !!ST.q;
      var stChip = h.maint ? chip("maint", "Planned Maint") :
        h.state === "down" ? chip("crit", h.raw_state === "disconnected" ? "Disconnected" : "Not Responding") :
        h.state === "warn" ? chip("warn", "Warn") :
        h.state === "ok" ? chip("ok", "Connected") : chip("unknown", "Not read");
      var dsNames = h.datastores || [];
      var discBtn = el("button", "vn-disc-btn", (isOpen ? "▾ " : "▸ ") + dsNames.length + " DS · " + h.vm_count + " VMs", {
        type: "button", "aria-expanded": isOpen ? "true" : "false"
      });
      discBtn.addEventListener("click", function () {
        ST.openHosts[h.id] = !ST.openHosts[h.id];
        renderContent();
      });
      hierTbody.appendChild(el("tr", "r-" + (h.state || "ok"), [
        el("td", "", [stChip, h.unmanaged ? sub2("Unmgd: " + h.unmanaged.left_text) : null]),
        el("td", "", [
          el("strong", "vn-mono", h.name),
          h.build_drift ? el("span", "", [" ", chip("warn", "Drift")]) : null,
          sub2([h.cluster, h.ip, h.build].filter(Boolean).join(" · "))
        ]),
        el("td", "num", [
          h.state === "down" ? "DOWN" : ((h.cpu != null ? Math.round(h.cpu) + "%" : "—") + " / " + (h.mem != null ? Math.round(h.mem) + "%" : "—")),
          sub2(h.alarms && h.alarms.length ? (h.alarms.length + " alarm(s)") : "0 alarms")
        ]),
        el("td", "", [discBtn])
      ]));
      if (isOpen) {
        var dsSubTbody = el("tbody");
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
            : el("div", "", [chip("unknown", "Not matched"), sub2(bk.reason || "No ONTAP backing matched")]);
          var vmToggle = el("button", "vn-disc-btn", (dsOpen ? "▾ " : "▸ ") + ds.vm_count + " VMs", {
            type: "button", "aria-expanded": dsOpen ? "true" : "false"
          });
          vmToggle.addEventListener("click", function () {
            ST.openDs[dk] = !ST.openDs[dk];
            renderContent();
          });
          var chainBtn = el("button", "vn-btn sm", "Chain →", {type: "button"});
          chainBtn.addEventListener("click", function () { selectWhatBreaks("ds", ds.id); });
          var ex = ds.expand || {};
          var expNode;
          if (ex.enabled && ex.href) {
            expNode = el("a", "vn-btn sm pri", "Expand…", {href: ex.href, "data-expand-ds": ds.name});
            expNode.addEventListener("click", function (ev) {
              ev.preventDefault();
              openExpandDialog(ex.href, "Datastore " + ds.name + " backed by " + (bk.volume || ds.vol_name));
            });
          } else {
            expNode = el("div", "", [
              el("button", "vn-btn sm", "Expand…", {type: "button", disabled: true, title: ex.why || "Unavailable"}),
              ex.why ? sub2(ex.why) : null
            ]);
          }
          dsSubTbody.appendChild(el("tr", "r-" + (ds.sev || "ok"), [
            el("td", "", [chip(ds.sev, ds.used_pct != null ? ds.used_pct.toFixed(1) + "%" : "Not read"), sub2(ds.days_text || "—")]),
            el("td", "", [el("strong", "vn-mono", ds.name), sub2(ds.free_text + " free / " + ds.size_text)]),
            el("td", "", [bkNode]),
            el("td", "", [el("div", "vn-row", [vmToggle, chainBtn])]),
            el("td", "vn-hide-800", [expNode])
          ]));
          if (dsOpen) {
            var vmChips = (ds.vms || []).length ? (ds.vms || []).map(function (v) {
              return chip(v.ad_dc ? "ad" : (v.pri === "P1" ? "crit" : "info"), v.name + " [" + v.pri + " · " + v.svc + " · " + v.power + "]");
            }) : [el("span", "vn-muted", "0 VMs recorded on this datastore.")];
            dsSubTbody.appendChild(el("tr", "vn-sub-row", [
              el("td", "", [el("div", "vn-row", [el("strong", "", "VMs on " + ds.name + ":")].concat(vmChips))], {colSpan: "5"})
            ]));
          }
        });
        var subTbl = dsNames.length
          ? el("table", "vn-tbl", [
              el("thead", "", el("tr", "", [
                el("th", "vn-w-14", "Used"),
                el("th", "vn-w-22", "Datastore"),
                el("th", "vn-w-32", "Backed by (ONTAP)"),
                el("th", "vn-w-18", "VMs & Trace"),
                el("th", "vn-w-14 vn-hide-800", "Expand")
              ])),
              dsSubTbody
            ])
          : el("span", "vn-muted", "No datastores mounted on this host.");
        hierTbody.appendChild(el("tr", "vn-sub-row", [el("td", "", [subTbl], {colSpan: "4"})]));
      }
    });

    var hierPanel = el("div", "vn-panel", [
      el("div", "vn-panel-hd", [
        el("h2", "", 'ESXi Hosts → Datastores → VMs (with ONTAP "Backed by")'),
        el("div", "vn-panel-meta", [chip("", "Click ▸ to expand"), toggleAllBtn])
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
              hierTbody
            ])
          : el("p", "vn-muted", "No ESXi hosts read.")
      ])
    ]);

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
        ]);
      }) : [el("p", "vn-muted", "No datastores read.")])
    ]);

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
                ]);
              }))
            ])
          : el("p", "vn-muted", "No hosts read.")
      ])
    ]);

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
              el("tbody", "", hostAlarms.map(function (a) {
                return el("tr", "r-" + a.sev, [
                  el("td", "", chip(a.sev, a.sev === "crit" ? "RED" : "YELLOW")),
                  el("td", "", [el("strong", "vn-mono", a.short), sub2(a.cluster)]),
                  el("td", "", a.alarm),
                  el("td", "num", a.age || "Active")
                ]);
              }))
            ])
          : el("p", "vn-muted", "No active host alarms.")
      ])
    ]);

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
                ]);
              }))
            ])
          : el("p", "vn-muted", "No orphaned or inaccessible VMs detected.")
      ])
    ]);

    return el("div", "vn-stack", [
      clPanel,
      hierPanel,
      el("div", "vn-grid2", [dsForecastPanel, driftPanel]),
      el("div", "vn-grid2", [alarmsPanel, orphanPanel])
    ]);
  }

  /* ---------------- TAB 3: NETAPP ---------------- */
  function renderNetApp() {
    var d = ST.data;
    var na = d.netapp || {};
    var aggrs = (na.aggregates || []).filter(function (a) { return matchesFilter(a); });
    var allVols = (na.volumes || []).filter(function (v) { return matchesFilter(v); });
    var sm = (na.snapmirror || []).filter(function (s) { return matchesFilter(s); });
    var nodes = (na.nodes || []).filter(function (n) { return matchesFilter(n); });
    var disks = na.disks || {available: false, rows: [], min_spares: 2};
    var diskRows = (disks.rows || []).filter(function (r) { return matchesFilter(r); });
    var ems = na.ems || {available: false, rows: [], counts: {events: 0, kinds: 0, hours: 24}, errors: []};
    var emsRows = (ems.rows || []).filter(function (e) { return matchesFilter(e); });
    var vers = (na.versions || []).filter(function (v) { return matchesFilter(v); });
    var perf = na.perf || {available: false, rows: []};
    var perfRows = (perf.rows || []).filter(function (p) { return matchesFilter(p); });

    if (!na.configured && !aggrs.length && !allVols.length && !emsRows.length) {
      return el("div", "vn-panel", [
        el("div", "vn-panel-hd", [el("h2", "", "NetApp ONTAP Storage")]),
        el("div", "vn-panel-bd", [el("p", "vn-muted", na.why || "No NetApp ONTAP live feed or report database configured.")])
      ]);
    }

    /* 1. Aggregates Capacity & Days-to-Full */
    var aggrLimHdr = "Warn " + Math.round(na.aggr_warn || 85) + "% · Crit " + Math.round(na.aggr_crit || 97) + "% · Expand hard limit " + Math.round(na.aggr_max_pct || 97) + "%";
    var aggrPanel = el("div", "vn-panel", [
      el("div", "vn-panel-hd", [
        el("h2", "", "Aggregates Capacity & Days-to-Full"),
        el("div", "vn-panel-meta", [
          chip("", aggrLimHdr)
        ])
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
                return el("tr", "r-" + a.sev, [
                  el("td", "", [el("strong", "vn-mono", a.name), sub2(a.node + " · " + a.cluster)]),
                  el("td", "", meterBox(a.pct, aWarn, aCrit, a.sev, "lim " + Math.round(aWarn) + "/" + Math.round(aCrit) + "%")),
                  el("td", "num", [a.free_text, sub2("of " + a.size_text)]),
                  el("td", "num vn-hide-800", a.growth_text || "—"),
                  el("td", "", [
                    chip(a.sev, a.days_text || "—"),
                    a.expand_blocked ? sub2("Past " + Math.round(aMax) + "% expand limit")
                      : (a.d97 != null ? sub2(Math.round(a.d97) + "d to " + Math.round(aMax) + "%") : null)
                  ])
                ]);
              }))
            ])
          : el("p", "vn-muted", "No NetApp aggregates read.")
      ])
    ]);

    /* 2. Volumes & LUNs (Days-to-Full, Snapshot Reserve Overflow, Datastore Match, Expand...) */
    var focusVols = allVols.filter(function (v) { return v.ds_id || v.sev !== "ok" || v.snap_overflow || (v.days != null && v.days <= 90); });
    var shownVols = (ST.showAllVols || ST.q || !focusVols.length) ? allVols : focusVols;
    var toggleVolsBtn = allVols.length > focusVols.length && focusVols.length > 0
      ? el("button", "vn-btn sm", ST.showAllVols ? ("Show focus (" + focusVols.length + ")") : ("Show all " + allVols.length), {type: "button"})
      : null;
    if (toggleVolsBtn) {
      toggleVolsBtn.addEventListener("click", function () { ST.showAllVols = !ST.showAllVols; renderContent(); });
    }

    var volPanel = el("div", "vn-panel", [
      el("div", "vn-panel-hd", [
        el("h2", "", "Volumes: Runway, Snapshot Reserve Overflow & Expand"),
        el("div", "vn-panel-meta", [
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
                el("th", "vn-w-18", "Snap Reserve"),
                el("th", "vn-w-20", "Datastore / Aggr"),
                el("th", "vn-w-16", "Expand")
              ])),
              el("tbody", "", shownVols.map(function (v) {
                var dsCell;
                if (v.ds_id) {
                  var dBtn = el("button", "vn-disc-btn", v.ds_name + " →", {type: "button"});
                  dBtn.addEventListener("click", function () { selectWhatBreaks("ds", v.ds_id); });
                  dsCell = [dBtn, sub2(v.aggr || "—")];
                } else {
                  dsCell = [el("span", "vn-muted", v.ds_name && v.ds_name !== "—" ? v.ds_name : "No datastore"), sub2(v.aggr || "—")];
                }
                var ex = v.expand || {};
                var expCell;
                if (ex.enabled && ex.href) {
                  var aEx = el("a", "vn-btn sm pri", "Expand…", {href: ex.href, "data-expand-vol": v.name});
                  aEx.addEventListener("click", function (ev) {
                    ev.preventDefault();
                    openExpandDialog(ex.href, "Volume " + v.name + " on aggregate " + (v.aggr || "?") + " (hard limit " + Math.round(na.aggr_max_pct || 97) + "%).");
                  });
                  expCell = [aEx];
                } else {
                  expCell = [
                    el("button", "vn-btn sm", "Expand…", {type: "button", disabled: true, title: ex.why || "Unavailable"}),
                    ex.why ? sub2(ex.why) : null
                  ];
                }
                var snapTxt = v.snap_pct != null ? (v.snap_pct.toFixed(0) + "%") : "Not read";
                var vWarn = v.warn != null ? v.warn : (na.vol_warn || 85);
                var vCrit = v.crit != null ? v.crit : (na.vol_crit || 95);
                return el("tr", "r-" + v.sev, [
                  el("td", "", [el("strong", "vn-mono", v.name), sub2([v.svm, v.proto].filter(Boolean).join(" · ")), sub2((v.luns || []).join(", "))]),
                  el("td", "", meterBox(v.pct, vWarn, vCrit, v.sev, (v.days_text || "—") + (v.growth_text && v.growth_text !== "—" ? " · " + v.growth_text : ""))),
                  el("td", "", [chip(v.snap_sev || "unknown", snapTxt), sub2(v.snap_note || "")]),
                  el("td", "", dsCell),
                  el("td", "", expCell)
                ]);
              }))
            ])
          : el("p", "vn-muted", "No volumes match the current filter.")
      ])
    ]);

    /* 3. SnapMirror Lag & Health + Top-10 Latency/IOPS (ONLY when perf data exists!) */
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
                  (s.sev === "ok" && s.healthy === true) ? "Healthy" : "Not read"
                );
                return el("tr", "r-" + s.sev, [
                  el("td", "vn-mono", [s.src, sub2("→ " + s.dst)]),
                  el("td", "", [s.state, s.why ? sub2(s.why) : null]),
                  el("td", "num", [el("strong", "", s.lag_text || "—"), sub2("lim " + (s.limit_text || "24h"))]),
                  el("td", "", chip(s.sev, smHealthLbl))
                ]);
              }))
            ])
          : el("p", "vn-muted", "No SnapMirror relationships reported.")
      ])
    ]);

    var perfPanel = null;
    if (perf.available && perfRows.length) {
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
        var b = el("button", "", pair[1], {type: "button", "aria-pressed": ST.perfMode === pair[0] ? "true" : "false"});
        b.addEventListener("click", function () { ST.perfMode = pair[0]; renderContent(); });
        return b;
      }));
      var pRowsEls = [
        el("div", "vn-muted", isLat
          ? ("Threshold markers: " + latW + " ms warn / " + latC + " ms crit (scale 0–" + Math.ceil(maxLat) + " ms)")
          : ("Top " + sortedP.length + " by IOPS (scale 0–" + maxIops.toLocaleString() + " IOPS)"))
      ].concat(sortedP.map(function (p) {
        var hasVal = isLat ? (p.lat != null) : (p.iops != null);
        var pctVal = !hasVal ? 0 : (isLat ? Math.min(100, (p.lat / maxLat) * 100) : Math.min(100, (p.iops / maxIops) * 100));
        var wPos = (latW / maxLat) * 100;
        var cPos = (latC / maxLat) * 100;
        var svgKids = [
          svgEl("rect", {x: "0", y: "2", width: "100", height: "8", rx: "2", class: "vn-meter-bg"})
        ];
        if (hasVal && pctVal > 0) {
          svgKids.push(svgEl("rect", {x: "0", y: "2", width: pctVal.toFixed(1), height: "8", rx: "2", class: "vn-meter-fill " + (isLat ? p.sev : "ok")}));
        }
        if (isLat) {
          svgKids.push(
            svgEl("line", {x1: wPos.toFixed(1), y1: "0", x2: wPos.toFixed(1), y2: "12", class: "vn-meter-mw"}),
            svgEl("line", {x1: cPos.toFixed(1), y1: "0", x2: cPos.toFixed(1), y2: "12", class: "vn-meter-mc"})
          );
        }
        var mainTxt = isLat ? (p.lat != null ? (p.lat.toFixed(1) + " ms") : "Not read") : (p.iops != null ? p.iops.toLocaleString() : "Not read");
        var subTxt = isLat ? (p.iops != null ? (p.iops.toLocaleString() + " IOPS") : "—") : (p.mbs != null ? (p.mbs + " MB/s") : "—");
        return el("div", "vn-perf-row", [
          el("div", "", [el("strong", "vn-mono", p.vol), sub2(p.ds || "—")]),
          svgEl("svg", {viewBox: "0 0 100 12", preserveAspectRatio: "none", class: "vn-meter-svg"}, svgKids),
          el("div", "num", [
            el("strong", "", mainTxt),
            sub2(subTxt)
          ])
        ]);
      }));
      perfPanel = el("div", "vn-panel", [
        el("div", "vn-panel-hd", [el("h2", "", "Top-10 Volume Latency & IOPS"), el("div", "vn-panel-meta", [pSeg])]),
        el("div", "vn-panel-bd", pRowsEls)
      ]);
    }

    /* 4. HA Readiness + Failed Disks / Spares + ONTAP Version Drift */
    var haPanel = el("div", "vn-panel", [
      el("div", "vn-panel-hd", [
        el("h2", "", "HA Readiness & Failed Disks / Spares"),
        el("div", "vn-panel-meta", [chip("", "Min spares: " + (disks.min_spares || 2))])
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
                return el("tr", "r-" + n.sev, [
                  el("td", "", [el("strong", "vn-mono", n.node), sub2("↔ " + (n.partner || "—") + " · " + n.cluster)]),
                  el("td", "", [n.state, n.up_days != null ? sub2("Up " + n.up_days + "d") : null]),
                  el("td", "", n.takeover || "Not read"),
                  el("td", "", chip(n.sev, n.sev === "ok" ? "OK" : n.sev.toUpperCase()))
                ]);
              }))
            ])
          : el("p", "vn-muted", "No ONTAP nodes read."),
        disks.available
          ? el("table", "vn-tbl", [
              el("thead", "", el("tr", "", [
                el("th", "vn-w-36", "Disks by Node"),
                el("th", "vn-w-18 num", "Failed"),
                el("th", "vn-w-18 num", "Rebuild"),
                el("th", "vn-w-14 num", "Spares"),
                el("th", "vn-w-14", "State")
              ])),
              el("tbody", "", diskRows.map(function (dk) {
                return el("tr", "r-" + dk.sev, [
                  el("td", "", [el("strong", "vn-mono", dk.node), dk.why ? sub2(dk.why) : sub2(dk.cluster)]),
                  el("td", "num", dk.failed > 0 ? chip("crit", String(dk.failed)) : "0"),
                  el("td", "num", String(dk.rebuild)),
                  el("td", "num", dk.spares < (disks.min_spares || 2) ? chip("warn", String(dk.spares)) : String(dk.spares)),
                  el("td", "", chip(dk.sev, dk.sev === "ok" ? "OK" : dk.sev.toUpperCase()))
                ]);
              }))
            ])
          : el("p", "vn-muted", "Disks & spares require NetApp - refresh volume list with ontap_live_health enabled in the report DB.")
      ])
    ]);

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
                ]);
              }))
            ])
          : el("p", "vn-muted", "No ONTAP cluster versions reported.")
      ])
    ]);

    /* 5. ONTAP EMS Events (Emergency / Alert / Error from report DB) */
    var emsHours = Math.round((ems.counts && ems.counts.hours) || 24);
    var emsEventsCnt = (ems.counts && ems.counts.events) || emsRows.length;
    var emsHasCrit = emsRows.some(function (e) { return e.sev === "crit"; });
    var emsFailed = ems.errors && ems.errors.length;
    var emsBadgeCls = emsFailed || !ems.available ? "unknown" : (emsHasCrit ? "crit" : (emsRows.length ? "warn" : "ok"));
    var emsBadgeTxt = emsFailed ? "Read error" : !ems.available ? "Not read" : (emsRows.length ? (emsEventsCnt + " event" + (emsEventsCnt === 1 ? "" : "s")) : "0 errors");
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
          el("tbody", "", emsRows.map(function (e) {
            var metaParts = [e.node || e.cluster];
            if (e.n > 1) metaParts.push(e.n + "×");
            if (e.cluster && e.node && e.cluster !== e.node) metaParts.push(e.cluster);
            return el("tr", "r-" + (e.sev || "warn"), [
              el("td", "vn-mono", e.shown || e.t || "—"),
              el("td", "", [el("strong", "vn-mono", e.ev || "—"), sub2(metaParts.filter(Boolean).join(" · "))]),
              el("td", "", chip(e.sev || "warn", e.sev_label || "Error")),
              el("td", "", e.msg || "—")
            ]);
          }))
        ]));
      } else if (!emsFailed) {
        emsKids.push(el("p", "vn-muted", "No emergency, alert or error events in the last " + emsHours + "h."));
      }
      if (ems.errors && ems.errors.length) {
        emsKids.push(el("p", "vn-muted", "Not read: " + ems.errors.join("; ")));
      }
      emsKids.push(el("div", "vn-sub2", "Emergency, alert and error events (ontap_ems_hours); same event on the same node grouped."));
    } else {
      emsKids.push(el("p", "vn-muted", "EMS events require NetApp - refresh volume list with ontap_live_health enabled in the report DB."));
    }
    var emsPanel = el("div", "vn-panel", [
      el("div", "vn-panel-hd", [
        el("h2", "", "ONTAP Errors (EMS, last " + emsHours + "h)"),
        el("div", "vn-panel-meta", [chip(emsBadgeCls, emsBadgeTxt)])
      ]),
      el("div", "vn-panel-bd", emsKids)
    ], {id: "vn-ems-panel"});

    var midSection = perfPanel ? el("div", "vn-grid2", [smPanel, perfPanel]) : smPanel;
    return el("div", "vn-stack", [
      aggrPanel,
      volPanel,
      midSection,
      el("div", "vn-grid2", [haPanel, verPanel]),
      emsPanel
    ]);
  }

  /* ---------------- TAB 4: WHAT BREAKS ---------------- */
  function renderWhatBreaks() {
    var d = ST.data;
    var rawAggrs = (d.netapp && d.netapp.aggregates) || [];
    var rawVols = (d.netapp && d.netapp.volumes) || [];
    var rawDss = d.datastores || [];
    var hosts = allHosts();

    function matchesSiteOnly(obj) {
      if (!ST.site || ST.site === "ALL") return true;
      var s = obj && obj.site ? String(obj.site).toUpperCase() : "";
      return !s || s === "VI" || s === ST.site;
    }

    var aggrs = rawAggrs.filter(matchesSiteOnly);
    var vols = rawVols.filter(matchesSiteOnly);
    var dss = rawDss.filter(matchesSiteOnly);
    hosts = hosts.filter(matchesSiteOnly);

    if (!aggrs.length && !vols.length && !dss.length) {
      return el("div", "vn-panel", [
        el("div", "vn-panel-hd", [el("h2", "", '⚡ "What Breaks" Dependency Chain')]),
        el("div", "vn-panel-bd", [el("p", "vn-muted", (ST.q || (ST.site && ST.site !== "ALL"))
          ? "No dependency chains match the current site or search filter."
          : "No VMware datastores or NetApp volumes read yet to build the chain.")])
      ]);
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
        else return el("p", "vn-muted", "No dependency chains match the current search.");
      } else if (hot && hot.ds_id && dss.some(function (x) { return x.id === hot.ds_id; })) ST.wbSel = {kind: "ds", id: hot.ds_id};
      else if (dss.length) ST.wbSel = {kind: "ds", id: dss[0].id};
      else if (vols.length) ST.wbSel = {kind: "vol", id: vols[0].id};
      else if (aggrs.length) ST.wbSel = {kind: "aggr", id: aggrs[0].id};
    }

    var sel = ST.wbSel;
    var activeAggrs = {}, activeVols = {}, activeDs = {};
    if (sel.kind === "aggr") {
      activeAggrs[sel.id] = true;
      var agObj = rawAggrs.find(function (a) { return a.id === sel.id; });
      rawVols.forEach(function (v) {
        if (v.aggr_id === sel.id || (agObj && v.aggr === agObj.name && v.cluster === agObj.cluster)) {
          activeVols[v.id] = true;
          if (v.ds_id) activeDs[v.ds_id] = true;
        }
      });
      rawDss.forEach(function (ds) {
        var dsCl = (ds.backed_by && ds.backed_by.cluster) || "";
        if (ds.aggr_id === sel.id || (agObj && ds.aggr_name === agObj.name && dsCl && dsCl === agObj.cluster)) activeDs[ds.id] = true;
      });
    } else if (sel.kind === "vol") {
      var vObj = vols.find(function (v) { return v.id === sel.id; });
      if (vObj) {
        activeVols[vObj.id] = true;
        if (vObj.aggr_id) activeAggrs[vObj.aggr_id] = true;
        if (vObj.ds_id) activeDs[vObj.ds_id] = true;
        rawDss.forEach(function (ds) { if (ds.vol_id === vObj.id) activeDs[ds.id] = true; });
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

    var linkedDsList = rawDss.filter(function (ds) { return !!activeDs[ds.id]; });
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

    var shChainBtn = el("button", "vn-btn sm pri", "↗ Share Chain to Teams", {type: "button"});
    shChainBtn.addEventListener("click", function () {
      var agNames = rawAggrs.filter(function (a) { return activeAggrs[a.id]; }).map(function (a) { return a.name + " (" + (a.pct != null ? a.pct + "%" : "?") + ")"; });
      var volNames = rawVols.filter(function (v) { return activeVols[v.id]; }).map(function (v) { return v.name + " (" + (v.pct != null ? v.pct + "%" : "?") + ")"; });
      var dsNames = linkedDsList.map(function (ds) { return ds.name + " (" + (ds.used_pct != null ? ds.used_pct + "%" : "?") + ")"; });
      var txt = "Aggregate: " + (agNames.join(", ") || "—") + "\nVolume: " + (volNames.join(", ") || "—") +
        "\nDatastore: " + (dsNames.join(", ") || "—") + "\nImpacted VMs: " + totVms + " (" + totP1 + " P1)" +
        "\nServices: " + (svcs.join(", ") || "Non-VMware / Unmatched") + (adHit.length ? ("\nAD IMPACT: " + adHit.join(", ")) : "");
      var chainSevs = rawAggrs.filter(function (a) { return activeAggrs[a.id]; })
        .concat(rawVols.filter(function (v) { return activeVols[v.id]; }), linkedDsList)
        .map(function (item) { return item.sev; });
      var worst = ["crit", "warn", "unknown", "ok"].find(function (sev) { return chainSevs.includes(sev); });
      openTeamsModal("What Breaks Chain: " + selLabel, adHit.length ? "P1 · AD IMPACT" : "BLAST RADIUS", txt, {sev: adHit.length ? "crit" : worst});
    });

    var banner = el("div", "vn-wb-summary" + (adHit.length ? " has-ad" : ""), [
      el("div", "", [
        el("strong", "", "Blast Radius for "),
        el("span", "vn-mono", selLabel),
        ": " + totVms + " VMs (" + totP1 + " P1) · Services: " + (svcs.join(", ") || "Non-VMware / Unmatched"),
        adHit.length ? el("span", "", [" ", chip("ad", "AD IMPACT: " + adHit.join(", "))]) : null
      ]),
      shChainBtn
    ]);

    function nodeBtn(kind, item, topRight, subText, isSel, isLink) {
      var b = el("button", "vn-wb-node" + (item.sev === "crit" ? " crit-node" : "") + (isSel ? " selected" : isLink ? " linked" : " dim"), [
        el("div", "vn-between", [el("strong", "vn-mono", item.name), chip(item.sev, topRight)]),
        sub2(subText)
      ], {type: "button"});
      b.addEventListener("click", function () { selectWhatBreaks(kind, item.id); });
      return b;
    }

    if (ST.q) {
      aggrs = aggrs.filter(function (a) { return activeAggrs[a.id] || matchesFilter(a); });
      vols = vols.filter(function (v) { return activeVols[v.id] || matchesFilter(v); });
      dss = dss.filter(function (ds) { return activeDs[ds.id] || matchesFilter(ds); });
    }

    var col1 = el("div", "vn-wb-col", [
      el("div", "vn-wb-col-hd", [el("span", "", "1. NetApp Aggregate"), el("span", "", String(aggrs.length))])
    ].concat(aggrs.length ? aggrs.map(function (a) {
      return nodeBtn("aggr", a, a.pct != null ? a.pct.toFixed(1) + "%" : "—", a.node + " · " + (a.days_text || "—"), sel.kind === "aggr" && sel.id === a.id, !!activeAggrs[a.id]);
    }) : [el("div", "vn-muted", "No aggregates read.")]));

    var col2 = el("div", "vn-wb-col", [
      el("div", "vn-wb-col-hd", [el("span", "", "2. Volume"), el("span", "", String(vols.length))])
    ].concat(vols.length ? vols.map(function (v) {
      var sub = [v.proto, v.snap_pct != null ? ("Snap " + Math.round(v.snap_pct) + "%") : null, v.days_text].filter(Boolean).join(" · ");
      return nodeBtn("vol", v, v.pct != null ? v.pct.toFixed(1) + "%" : "—", sub, sel.kind === "vol" && sel.id === v.id, !!activeVols[v.id]);
    }) : [el("div", "vn-muted", "No volumes read.")]));

    var col3 = el("div", "vn-wb-col", [
      el("div", "vn-wb-col-hd", [el("span", "", "3. VMware Datastore"), el("span", "", String(dss.length))])
    ].concat(dss.length ? dss.map(function (ds) {
      return nodeBtn("ds", ds, ds.used_pct != null ? ds.used_pct.toFixed(1) + "%" : "—", ds.vm_count + " VMs (" + ds.p1_count + " P1) · " + (ds.days_text || "—"), sel.kind === "ds" && sel.id === ds.id, !!activeDs[ds.id]);
    }) : [el("div", "vn-muted", "No datastores read.")]));

    var col4Kids = [el("div", "vn-wb-col-hd", [el("span", "", "4. Impacted VMs & Services"), el("span", "", totVms + " VMs")])];
    if (linkedDsList.length) {
      linkedDsList.filter(matchesSiteOnly).forEach(function (ds) {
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
        ]));
      });
    } else {
      col4Kids.push(el("div", "vn-muted", "No VMware datastore matched to this volume (CIFS / SMB or unmatched)."));
    }
    var col4 = el("div", "vn-wb-col", col4Kids);

    return el("div", "vn-panel", [
      el("div", "vn-panel-hd", [
        el("h2", "", '⚡ "What Breaks" Chain: Aggregate → Volume → Datastore → VMs & Services'),
        el("div", "vn-panel-meta", [chip("info", "Click any card to trace upstream & downstream")])
      ]),
      el("div", "vn-panel-bd", [banner, el("div", "vn-wb-grid", [col1, col2, col3, col4])])
    ]);
  }

  function renderModal() {
    if (!UI.modalHost) return;
    var m = ST.teamsModal;
    if (!m) {
      UI.modalHost.hidden = true;
      UI.modalHost.replaceChildren();
      return;
    }
    var closeBtn = el("button", "vn-btn sm", "× Close", {type: "button"});
    closeBtn.addEventListener("click", closeTeamsModal);
    var bodyDiv = el("div", "vn-modal-bd");
    var box = el("div", "vn-modal", [
      el("div", "vn-modal-hd", [el("h3", "", "↗ Share to Microsoft Teams"), closeBtn]),
      bodyDiv
    ]);
    UI.modalHost.replaceChildren(box);
    UI.modalHost.hidden = false;
    var sh = typeof window !== "undefined" ? window.SAWallShare : null;
    if (sh && typeof sh.open === "function") {
      var ex = m.extra || {};
      var sevVal = ex.sev === "unknown" ? "stale" : (ex.sev || "stale");
      var asOf = (ST.data && ST.data.as_of) || "";
      var payload = {
        sev: sevVal,
        area: "VI & NetApp Operations",
        title: m.title || "VI & NetApp Alert",
        obj: String(m.summary || "").replace(/\n+/g, " · "),
        since: ex.since || asOf || "Active",
        age: ex.age || "Active",
        site: ex.site || ENCLAVE || "",
        stamp: asOf.replace(/[^0-9]/g, "").slice(0, 12) || "",
        zone: (ST.data && ST.data.zone) || "UTC",
        src: "VI & NetApp (vCenter / ONTAP / SolarWinds)",
        asof: asOf,
        check: ex.check || "Open VI & NetApp Operations tab",
        link: window.location.href
      };
      var panel = sh.open(bodyDiv, payload, closeTeamsModal);
      if (panel) {
        var btnsRow = panel.querySelector(".btns");
        var imgEl = panel.querySelector("img.shi");
        if (btnsRow && imgEl) {
          var savePicBtn = el("button", "vn-btn sm", "Save picture", {type: "button", title: "Download incident picture card PNG"});
          savePicBtn.addEventListener("click", function () {
            var u = imgEl.getAttribute("src") || "";
            if (!u) return;
            var a = document.createElement("a");
            a.download = "vi-netapp-card-" + (payload.stamp || "now") + ".png";
            a.href = u;
            document.body.appendChild(a);
            a.click();
            document.body.removeChild(a);
            showToast("Saved incident picture card");
          });
          btnsRow.insertBefore(savePicBtn, btnsRow.lastChild);
        }
      }
    } else {
      var copyBtn = el("button", "vn-btn pri", "Copy for Microsoft Teams", {type: "button"});
      copyBtn.addEventListener("click", function () { copyTeamsText(m.title, m.summary); });
      var close2 = el("button", "vn-btn", "Close", {type: "button"});
      close2.addEventListener("click", closeTeamsModal);
      bodyDiv.append(
        el("div", "vn-teams-preview", [
          el("div", "vn-between", [el("strong", "", m.title), chip(m.badge.indexOf("AD") >= 0 ? "ad" : "crit", m.badge)]),
          el("div", "vn-muted", "As of " + ((ST.data && ST.data.as_of) || "") + " · VI & NetApp Operations"),
          el("pre", "vn-teams-pre", m.summary)
        ]),
        el("div", "vn-row", [copyBtn, close2])
      );
    }
  }

  function renderContent() {
    if (!UI.bodyHost) return;
    if (ST.q) {
      var clr = el("button", "vn-btn sm", "Clear Filter", {type: "button"});
      clr.addEventListener("click", function () {
        ST.q = "";
        UI.searchInp.value = "";
        UI.searchClr.classList.add("vn-hidden");
        renderContent();
      });
      UI.searchBanner.replaceChildren(
        el("span", "", 'Search active: "' + ST.q + '" (filtering hosts, VMs, datastores, volumes, aggregates across tabs)'),
        clr
      );
      UI.searchBanner.classList.remove("vn-hidden");
    } else {
      UI.searchBanner.classList.add("vn-hidden");
    }

    if (ST.err && !ST.data) {
      UI.bodyHost.replaceChildren(el("div", "vn-panel", [
        el("div", "vn-panel-hd", [el("h2", "", "Telemetry unavailable")]),
        el("div", "vn-panel-bd", [el("p", "vn-muted", ST.err)])
      ]));
      return;
    }
    if (!ST.data) {
      UI.bodyHost.replaceChildren(el("p", "vn-muted", "Reading live VMware vCenter, NetApp ONTAP, and SolarWinds feeds…"));
      return;
    }

    var content;
    if (ST.tab === "vmware") content = renderVmware();
    else if (ST.tab === "netapp") content = renderNetApp();
    else if (ST.tab === "whatbreaks") content = renderWhatBreaks();
    else content = renderOverview();

    if (ST.err) {
      var retryBtn = el("button", "vn-btn sm", "↻ Retry now", {type: "button"});
      retryBtn.addEventListener("click", function () { fetchData(true); });
      var errBan = el("div", "vn-err-banner", [
        el("span", "", "Live refresh failed — showing last known data (" + ((ST.data && ST.data.as_of) || "earlier") + "). " + ST.err),
        retryBtn
      ], {role: "alert", id: "vn-refresh-err"});
      UI.bodyHost.replaceChildren(errBan, content);
    } else {
      UI.bodyHost.replaceChildren(content);
    }
  }

  function fetchData(manual) {
    fetch(SRC, {credentials: "same-origin"})
      .then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(function (doc) {
        ST.data = doc;
        ST.err = "";
        renderShellState();
        renderContent();
        if (manual) showToast("Refreshed VI & NetApp telemetry");
      })
      .catch(function (err) {
        ST.err = "Could not load /portal/api/ops (" + String(err.message || err) + ").";
        renderShellState();
        renderContent();
      });
  }

  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape") closeTeamsModal();
  });
  window.addEventListener("hashchange", function () {
    var ht = hashTab();
    if (ht && ht !== ST.tab) switchTab(ht, false);
  });

  mountShell();
  renderShellState();
  fetchData(false);

  if (!FREEZE) {
    setInterval(function () {
      if (!ST.paused) {
        ST.countdown = ST.countdown <= 1 ? 45 : (ST.countdown - 1);
        if (ST.countdown === 45) fetchData(false);
        renderShellState();
      } else {
        updateClock();
      }
    }, 1000);
  }
})();
