/* 1.198.0: VI & NetApp Sources panel (Variant A sheet + B's filter chips + C's "What happens" lines).
   CSP-safe DOM construction only (no innerHTML). Never keeps a password after submit. */
(function () {
  "use strict";
  var ROOT = document.getElementById("vi-netapp");
  if (!ROOT) return;
  var SRC_URL = ROOT.getAttribute("data-sources-src") || "";
  if (!SRC_URL) return;
  var WALL = new URLSearchParams(window.location.search).get("wall") === "1";
  if (WALL) return;

  var KIND_LABEL = {vcenter: "vCenter", ontap: "NetApp"};
  var KIND_ICON = {vcenter: "\u25A6", ontap: "\u25A4"};
  var STATE_SEV = {read: "ok", first: "notread", stale: "warn", error: "crit", login: "crit", stopped: "crit"};
  var STATE_WORD = {read: "Read", first: "First read running", stale: "Not read", error: "Not read", login: "Login failed", stopped: "Logins stopped"};
  var STATE_ORDER = {stopped: 0, login: 1, error: 2, stale: 3, first: 4, read: 5};
  var SEV_CLS = {ok: "s-ok", warn: "s-warn", crit: "s-crit", info: "s-info", notread: "s-notread"};
  var SEV_MARK = {ok: "\u2713", warn: "\u25B2", crit: "\u25CF", info: "\u25CB", notread: "\u25A0"};
  var CHECK_LABELS = {dns: "Name (DNS)", port: "Port 443", cert: "Certificate", login: "Login", version: "Version", uuid: "Instance id"};
  var CODE_FIX = {
    "SA-SRC-01": "Check the name or DNS",
    "SA-SRC-02": "Check the firewall",
    "SA-SRC-03": "Check account and password; nothing was saved",
    "SA-SRC-04": "Give the vCenter or cluster name",
    "SA-SRC-05": "Add the CA to portal_trust_host_cas, run Site portal - deploy",
    "SA-SRC-06": "Nothing to add",
    "SA-SRC-07": "Fix the named login, run Site portal - deploy",
    "SA-SRC-08": "Run AAP - set up job templates, then AAP - set up portal actions",
    "SA-SRC-09": "Run Site portal - deploy",
    "SA-SRC-10": "See aap/credential_types/README.md",
    "SA-SRC-11": "Give it organization admin",
    "SA-SRC-12": "Test again, then Add",
    "SA-SRC-13": "Use a name in the allowed domains, or add the domain to portal_sources_domains and run Site portal - deploy",
    "SA-SRC-14": "Create the credential in AAP and pick it"
  };

  var ST = {
    doc: null,
    err: "",
    view: "list",
    filter: "all",
    open: {},
    sheet: null,
    add: null,
    pollTimer: 0,
    firstTimer: 0,
    prevFirst: {},
    reloadingLogins: false,
    busyIds: {},
    activeRun: null
  };

  function el(tag, cls, kids, attrs) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    Object.keys(attrs || {}).forEach(function (k) {
      var v = attrs[k];
      if (k === "text") n.textContent = v;
      else if (k.slice(0, 2) === "on") n.addEventListener(k.slice(2), v);
      else if (v !== null && v !== undefined && v !== false) n.setAttribute(k, v === true ? "" : String(v));
    });
    (Array.isArray(kids) ? kids : kids == null ? [] : [kids]).forEach(function (c) {
      if (c == null || c === false) return;
      n.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
    });
    return n;
  }

  function csrfToken() {
    if (window.__viOps && typeof window.__viOps.token === "function") return window.__viOps.token();
    var m = document.querySelector('meta[name="portal-token"]');
    return m ? (m.getAttribute("content") || "") : "";
  }

  function chip(sev, text, title) {
    return el("span", "gl-chip " + (SEV_CLS[sev] || "s-notread"), [
      el("i", "gl-mark", SEV_MARK[sev] || "\u25A0", {"aria-hidden": "true"}),
      el("span", null, text)
    ], {title: title || text});
  }

  function needsYou(s) {
    return s.state === "login" || s.state === "stale" || s.state === "error" || s.state === "stopped";
  }

  function stateChip(s) {
    var sev = STATE_SEV[s.state] || "notread";
    var word = STATE_WORD[s.state] || s.state;
    if (s.state === "stale" && s.last) word = "Not read since " + s.last;
    if (s.state === "first") {
      return el("span", "gl-chip s-notread", [
        el("span", "sa-spin", null, {"aria-hidden": "true"}),
        el("span", null, "First read running")
      ], {title: "Waiting for the collector's first read"});
    }
    return chip(sev, word, s.why || word);
  }

  function portalZone() {
    return (ST.doc && ST.doc.zone) || "UTC";
  }

  function fmtParts(ts, withDate) {
    if (typeof ts !== "number" || !isFinite(ts)) return "";
    var z = portalZone();
    try {
      var opts = withDate
        ? {year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: z, timeZoneName: "short"}
        : {hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: z, timeZoneName: "short"};
      var parts = new Intl.DateTimeFormat("en-GB", opts).formatToParts(new Date(ts * 1000));
      var p = {};
      parts.forEach(function (part) { p[part.type] = part.value; });
      var hh = p.hour === "24" ? "00" : (p.hour || "00");
      var mm = p.minute || "00";
      var tz = p.timeZoneName ? " " + p.timeZoneName : "";
      if (withDate) return (p.year || "") + "-" + (p.month || "") + "-" + (p.day || "") + " " + hh + ":" + mm + tz;
      return hh + ":" + mm + tz;
    } catch (e) {
      var iso = new Date(ts * 1000).toISOString();
      return withDate ? (iso.slice(0, 16).replace("T", " ") + " UTC") : (iso.slice(11, 16) + " UTC");
    }
  }

  function fmtTs(ts) {
    return fmtParts(ts, false);
  }

  function fmtDate(ts) {
    return fmtParts(ts, true);
  }

  function credNameNode(name) {
    var s = String(name || "");
    var m = /^(.+)( - \d+)$/.exec(s);
    if (m) {
      return el("span", "sa-cred-name sa-cred-split", [
        el("span", "sa-cred-head", m[1], {title: s}),
        el("span", "sa-cred-tail", m[2])
      ], {title: s});
    }
    return el("span", "sa-cred-name", s, {title: s});
  }

  function parseError(data, fallback) {
    if (!data) return {code: "", text: fallback || "Request failed.", fix: ""};
    if (typeof data === "string") return {code: "", text: data, fix: ""};
    var code = typeof data.code === "string" ? data.code.trim() : "";
    var text = typeof data.text === "string" ? data.text.trim() : "";
    var fix = typeof data.fix === "string" ? data.fix.trim() : "";
    if (!fix && code && CODE_FIX[code]) fix = CODE_FIX[code];
    if (!text) text = (typeof data.error === "string" && data.error.trim()) || fallback || "Request failed.";
    return {code: code, text: text, fix: fix};
  }

  function renderErrorBox(err) {
    var e = parseError(err);
    var head = e.code ? (e.code + ": " + e.text) : e.text;
    return el("div", "sa-code s-crit", [
      el("b", null, head),
      e.fix ? el("p", "sa-fix", "Fix: " + e.fix) : null
    ]);
  }

  function isEnabled() { return !!(ST.doc && ST.doc.enabled !== false); }
  function canEdit() { return !!(ST.doc && ST.doc.can_edit && isEnabled()); }
  function aapOk() { return !!(ST.doc && ST.doc.aap && ST.doc.aap.ok); }
  function isStopped() { return !!(ST.doc && ST.doc.stopped && ST.doc.stopped.on); }
  function contactText() { return (ST.doc && ST.doc.contact) || "your portal admin"; }

  function sourcesList() {
    return (ST.doc && Array.isArray(ST.doc.sources)) ? ST.doc.sources : [];
  }

  /* ---------- API ---------- */
  function fetchSources(cb) {
    return fetch(SRC_URL, {credentials: "same-origin", cache: "no-store"})
      .then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(function (doc) {
        var prevFirst = ST.prevFirst;
        var nextFirst = {};
        var newlyRead = [];
        (doc.sources || []).forEach(function (s) {
          if (s.state === "first") nextFirst[s.id] = s;
          else if (s.state === "read" && prevFirst[s.id]) newlyRead.push(s);
        });
        ST.prevFirst = nextFirst;
        ST.doc = doc;
        ST.err = "";
        syncPageHooks();
        if (ST.sheet && !ST.sheet.hidden && ST.view === "list") drawSheet();
        newlyRead.forEach(function (s) {
          doneToast(s);
          if (window.__viOps && typeof window.__viOps.refresh === "function") window.__viOps.refresh();
        });
        scheduleFirstReadPoll();
        if (cb) cb(doc);
      })
      .catch(function (err) {
        ST.err = "Could not load Sources (" + (err && err.message ? err.message : "network error") + ").";
        syncPageHooks();
        if (cb) cb(null);
      });
  }

  function postSources(payload) {
    return fetch(SRC_URL, {
      method: "POST",
      credentials: "same-origin",
      headers: {"Content-Type": "application/json", "X-Portal-Token": csrfToken()},
      body: JSON.stringify(payload)
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) {
        return {status: r.status, ok: r.ok, data: data};
      });
    });
  }

  function pollRun(runId, onUpdate, onDone) {
    clearTimeout(ST.pollTimer);
    function step() {
      fetch(SRC_URL + "/run?run=" + encodeURIComponent(runId), {credentials: "same-origin", cache: "no-store"})
        .then(function (r) {
          return r.json().catch(function () { return {}; }).then(function (data) {
            return {ok: r.ok, status: r.status, data: data};
          });
        })
        .then(function (resp) {
          if (!resp.ok) {
            onDone({state: "failed", job: 0, result: {ok: false, code: "SA-SRC-09", text: (resp.data && resp.data.error) || "Could not read job status"}});
            return;
          }
          var d = resp.data || {};
          onUpdate(d);
          if (d.state === "running") {
            ST.pollTimer = setTimeout(step, 2000);
          } else {
            onDone(d);
          }
        })
        .catch(function () {
          onDone({state: "failed", job: 0, result: {ok: false, code: "SA-SRC-09", text: "Lost connection while polling the job"}});
        });
    }
    step();
  }

  function scheduleFirstReadPoll() {
    clearTimeout(ST.firstTimer);
    if (!sourcesList().some(function (s) { return s.state === "first"; })) return;
    ST.firstTimer = setTimeout(function () { fetchSources(); }, 5000);
  }

  /* ---------- page entry & banners ---------- */
  function syncPageHooks() {
    renderEntryButton();
    hookNotReadChip();
    renderPageCallouts();
  }

  function renderEntryButton() {
    var headR = ROOT.querySelector(".gl-head-r");
    if (!headR) return;
    var existing = headR.querySelector(".sa-entry");
    var list = sourcesList();
    var bad = list.filter(needsYou).length;
    var first = list.filter(function (s) { return s.state === "first"; }).length;
    var btn = el("button", "gl-btn sm sa-entry" + (bad ? " sa-entry-bad" : ""), [
      el("span", "sa-ico", "\u29C9", {"aria-hidden": "true"}),
      "Sources",
      el("span", "sa-n num", String(ST.doc ? list.length : "\u2014")),
      bad ? el("span", "sa-dot", null, {title: bad + " need" + (bad === 1 ? "s" : "") + " you"}) : null,
      first ? el("span", "sa-spin", null, {title: "First read running"}) : null,
      el("span", "gl-chev", "\u203A", {"aria-hidden": "true"})
    ], {
      type: "button",
      title: "vCenters and NetApp clusters this page reads - open Sources",
      onclick: function () { openSheet("list"); }
    });
    if (existing) {
      existing.replaceWith(btn);
      return;
    }
    var helpBtn = [].slice.call(headR.querySelectorAll("button")).filter(function (b) {
      return /Help$/.test(b.textContent.trim());
    })[0];
    if (helpBtn && helpBtn.parentNode === headR) headR.insertBefore(btn, helpBtn);
    else headR.appendChild(btn);
  }

  function hookNotReadChip() {
    var read = ROOT.querySelector(".gl-read");
    if (!read) return;
    var c = read.querySelector(".gl-chip.s-notread");
    if (!c || c.dataset.saHooked) return;
    c.dataset.saHooked = "1";
    c.classList.add("sa-click");
    if (!c.querySelector(".gl-chev")) {
      c.appendChild(el("span", "gl-chev", "\u203A", {"aria-hidden": "true"}));
    }
    c.setAttribute("role", "button");
    c.tabIndex = 0;
    c.title = (c.title ? c.title + "\n" : "") + "Click: open Sources";
    c.addEventListener("click", function () { openSheet("list"); });
    c.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); openSheet("list"); }
    });
  }

  function renderPageCallouts() {
    var tabsRow = ROOT.querySelector(".gl-tabs-row");
    if (!tabsRow || !tabsRow.parentNode) return;
    var oldStop = ROOT.querySelector(".sa-page-stopped");
    if (oldStop) oldStop.remove();
    var oldEmpty = ROOT.querySelector(".sa-pagempty");
    if (oldEmpty) oldEmpty.remove();
    if (!ST.doc) return;

    var insertAfter = tabsRow;
    if (isStopped()) {
      var stopBanner = el("div", "sa-banner s-crit sa-page-stopped", [
        el("b", null, "SA-SRC-07 Live logins are stopped"),
        el("p", null, ST.doc.stopped.why || "A login was refused, so the portal stopped every live login."),
        el("p", "sa-fix", ["Fix: ", "Fix the named login, run Site portal - deploy."]),
        el("div", "sa-actions", [
          el("button", "gl-btn sm", "Open Sources \u203A", {type: "button", onclick: function () { openSheet("list"); }})
        ])
      ], {role: "alert"});
      insertAfter.parentNode.insertBefore(stopBanner, insertAfter.nextSibling);
      insertAfter = stopBanner;
    }

    if (!sourcesList().length) {
      var action = null;
      if (!isEnabled()) {
        action = el("span", "sa-help", "Adding from the portal is off on this server.");
      } else if (canEdit() && aapOk() && !isStopped()) {
        action = el("button", "gl-btn primary sm", "+ Add the first source", {
          type: "button",
          onclick: function () { openSheet("add"); }
        });
      } else if (!aapOk()) {
        action = el("span", "sa-help", "SA-SRC-08: AAP did not answer.");
      } else if (!ST.doc.can_edit) {
        action = el("span", "sa-help", "Ask " + contactText() + " for the Sources right to add one.");
      }
      var emptyBox = el("div", "sa-pagempty", [
        el("span", "sa-empty-ico", "\u29C9", {"aria-hidden": "true"}),
        el("div", null, [
          el("b", null, "No vCenter or NetApp yet. "),
          "This page reads nothing until a source is added."
        ]),
        action
      ]);
      insertAfter.parentNode.insertBefore(emptyBox, insertAfter.nextSibling);
    }
  }

  /* ---------- sheet ---------- */
  function ensureSheet() {
    if (ST.sheet) return ST.sheet;
    var s = el("aside", "gl-sheet sa-sheet", null, {
      role: "dialog", "aria-modal": "false", "aria-labelledby": "sa-title", hidden: true
    });
    var head = el("div", "gl-sheet-head", [
      el("button", "gl-btn gl-back", [el("span", "gl-chev", "\u2190", {"aria-hidden": "true"}), "Back"], {
        type: "button", title: "Back (Esc)", onclick: back
      }),
      el("nav", "gl-crumbs sa-crumbs", null, {"aria-label": "Where you are"}),
      el("button", "gl-x", "\u00D7", {type: "button", "aria-label": "Close (Esc)", title: "Close (Esc)", onclick: closeSheet})
    ]);
    s.appendChild(head);
    s.appendChild(el("div", "gl-sheet-body sa-body"));
    document.body.appendChild(s);
    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape" && !s.hidden && !document.querySelector("dialog[open]")) back();
    });
    ST.sheet = s;
    return s;
  }

  function back() {
    if (ST.view === "list") closeSheet();
    else openSheet("list");
  }

  function closeSheet() {
    clearTimeout(ST.pollTimer);
    if (ST.sheet) ST.sheet.hidden = true;
  }

  function crumbs(parts) {
    var c = ST.sheet.querySelector(".sa-crumbs");
    c.textContent = "";
    parts.forEach(function (p, i) {
      if (i) c.appendChild(el("span", "gl-crumb-sep", "\u203A", {"aria-hidden": "true"}));
      c.appendChild(p.fn
        ? el("a", "gl-crumb", p.label, {href: "#", onclick: function (e) { e.preventDefault(); p.fn(); }})
        : el("span", "gl-crumb cur", p.label));
    });
  }

  function openSheet(view, arg) {
    if (window.__viOps && typeof window.__viOps.closeSheet === "function") window.__viOps.closeSheet();
    ensureSheet();
    ST.view = view;
    ST.sheet.hidden = false;
    if (view === "add") {
      ST.add = Object.assign({
        kind: "vcenter",
        name: "",
        cred_id: null,
        isNew: false,
        newUser: "",
        tested: null,
        testRun: null,
        testResult: null,
        testJob: 0,
        testRunning: false,
        msg: null
      }, arg || {});
    }
    drawSheet();
    ST.sheet.querySelector(".sa-body").scrollTop = 0;
    if (view === "list" && !ST.doc) fetchSources();
  }

  function drawSheet() {
    if (!ST.sheet) return;
    var body = ST.sheet.querySelector(".sa-body");
    body.textContent = "";
    if (ST.view === "list") {
      crumbs([{label: "VI & NetApp", fn: closeSheet}, {label: "Sources"}]);
      drawList(body);
    } else {
      crumbs([{label: "VI & NetApp", fn: closeSheet}, {label: "Sources", fn: function () { openSheet("list"); }}, {label: "Add"}]);
      drawAdd(body);
    }
  }

  function banner(sev, title, line, fix) {
    return el("div", "sa-banner s-" + sev, [
      el("b", null, title),
      line ? el("p", null, line) : null,
      fix ? el("p", "sa-fix", ["Fix: ", fix]) : null
    ], {role: "alert"});
  }

  /* ---------- list ---------- */
  function drawList(body) {
    var list = sourcesList();
    var vc = list.filter(function (s) { return s.kind === "vcenter"; });
    var na = list.filter(function (s) { return s.kind === "ontap"; });
    var bad = list.filter(needsYou).length;

    body.appendChild(el("div", "gl-sheet-title", [
      el("div", "gl-eyebrow", "VI & NetApp \u00B7 what this page reads"),
      el("div", "gl-sheet-trow", [
        el("h2", null, "Sources", {id: "sa-title"}),
        el("span", "sa-count num", vc.length + " vCenter" + (vc.length === 1 ? "" : "s")),
        el("span", "sa-count num", na.length + " NetApp"),
        bad ? chip("warn", bad + " need" + (bad === 1 ? "s" : "") + " you") : null
      ]),
      el("p", "gl-sub", "Read live by the portal with the picked AAP credential. Passwords stay in AAP and on the portal server, never on this page.")
    ]));

    if (ST.err) body.appendChild(banner("warn", "Could not refresh Sources", ST.err, "Reload the page or try again."));
    if (!ST.doc) {
      body.appendChild(el("p", "sa-help", "Loading sources\u2026"));
      return;
    }
    if (isStopped()) {
      body.appendChild(banner("crit", "SA-SRC-07 Live logins are stopped",
        ST.doc.stopped.why || "A login was refused, so the portal stopped every live login.",
        "Fix the named login, run Site portal - deploy."));
    }
    if (!aapOk()) {
      body.appendChild(banner("warn", 'SA-SRC-08 AAP did not start "Site portal - sources"',
        "The list below is the portal's own copy. Adding, testing and removing need AAP.",
        CODE_FIX["SA-SRC-08"]));
    }
    if (!isEnabled()) {
      body.appendChild(banner("info", "Adding from the portal is off on this server",
        "portal_sources is set to false. Sources from settings continue to work as usual.", ""));
    }
    if (ST.doc.damaged) {
      body.appendChild(banner("warn", "Sources list is read-only",
        ST.doc.damaged_why || "ops-sources.json could not be read.",
        "Fix or restore ops-sources.json on the portal data volume."));
    }

    var tools = el("div", "sa-tools");
    if (!isEnabled()) {
      tools.appendChild(el("p", "sa-ro", "Adding from the portal is off on this server."));
    } else if (ST.doc.can_edit || (ST.doc.damaged && ST.doc.logins)) {
      var addDisabled = !canEdit() || isStopped() || !aapOk();
      tools.appendChild(el("button", "gl-btn primary", "+ Add a vCenter or NetApp", {
        type: "button",
        disabled: addDisabled ? true : null,
        title: isStopped() ? "SA-SRC-07: Live logins are stopped" : !aapOk() ? "SA-SRC-08: AAP is not reachable" : ST.doc.damaged ? "Sources list is read-only" : "Add a source, test its login, and start reading",
        onclick: function () { openSheet("add"); }
      }));
      if (isStopped()) tools.appendChild(el("span", "sa-why", "Add and Test are off while logins are stopped."));
      else if (!aapOk()) tools.appendChild(el("span", "sa-why", "Actions are off while AAP does not answer."));
    } else {
      tools.appendChild(el("p", "sa-ro", [
        "Adding and removing sources needs the ", el("b", null, "Sources"), " right. Ask ", contactText(), "."
      ]));
    }
    body.appendChild(tools);

    if (!list.length) {
      body.appendChild(el("div", "sa-empty", [
        el("div", "sa-empty-ico", "\u29C9", {"aria-hidden": "true"}),
        el("h3", null, "No source yet"),
        el("p", null, "Add a vCenter or NetApp cluster to fill the gauges and center cards."),
        el("ul", "sa-need", [
          el("li", null, ["An AAP credential of type ", el("b", null, "VMware vCenter"), " or ", el("b", null, "NetApp ONTAP")]),
          el("li", null, "A host name inside the allowed domains, port 443 open"),
          el("li", null, "Its certificate's CA trusted by the portal (portal_trust_host_cas)")
        ])
      ]));
      return;
    }

    /* Variant B's filter chips */
    var filters = el("div", "sa-filters", [
      filterBtn("all", "All " + list.length),
      filterBtn("vcenter", "vCenters " + vc.length),
      filterBtn("ontap", "NetApp " + na.length),
      filterBtn("issues", "Needs you " + bad)
    ], {role: "group", "aria-label": "Filter sources"});
    body.appendChild(filters);

    var filtered = list.filter(function (s) {
      if (ST.filter === "vcenter") return s.kind === "vcenter";
      if (ST.filter === "ontap") return s.kind === "ontap";
      if (ST.filter === "issues") return needsYou(s);
      return true;
    });
    if (!filtered.length) {
      body.appendChild(el("p", "sa-help", "No sources match this filter."));
      return;
    }

    var groups = [
      ["vCenters", filtered.filter(function (s) { return s.kind === "vcenter"; })],
      ["NetApp clusters", filtered.filter(function (s) { return s.kind === "ontap"; })]
    ];
    groups.forEach(function (g) {
      if (!g[1].length) return;
      var rows = g[1].slice().sort(function (a, b) {
        return (STATE_ORDER[a.state] != null ? STATE_ORDER[a.state] : 9) - (STATE_ORDER[b.state] != null ? STATE_ORDER[b.state] : 9) ||
          a.name.localeCompare(b.name);
      });
      var sec = el("section", "gl-sec sa-group", [
        el("h3", "sa-gh", [g[0], el("span", "sa-gn num", String(rows.length))])
      ]);
      rows.forEach(function (s) { sec.appendChild(sourceRow(s)); });
      body.appendChild(sec);
    });

    body.appendChild(el("details", "sa-fold sa-how", [
      el("summary", null, "How it works"),
      el("p", null, "The portal reads every source live, read-only. Portal sources appear on this page and its VMware/NetApp tables, but not in e-mail reports or the report database."),
      el("p", null, "Sources from settings are locked here: change them in group_vars/all.yml and run Site portal - deploy."),
      el("p", null, "A refused login stops every live login until Site portal - deploy runs again. That is why Add needs a passed Test.")
    ]));
  }

  function filterBtn(id, label) {
    return el("button", "sa-fchip" + (ST.filter === id ? " on" : ""), label, {
      type: "button",
      "aria-pressed": ST.filter === id ? "true" : "false",
      onclick: function () { ST.filter = id; drawSheet(); }
    });
  }

  function sourceRow(s) {
    var open = !!ST.open[s.id];
    var addedAt = s.at_text || fmtDate(s.at);
    var origin = s.origin === "portal"
      ? el("span", "sa-origin", ["Added by " + (s.by || "portal"), addedAt ? ", " + addedAt : ""])
      : el("span", "sa-origin sa-locked", [el("span", "sa-lock", "\uD83D\uDD12\uFE0E", {"aria-hidden": "true"}), "Settings"], {
          title: s.lock || "From settings"
        });
    var head = el("button", "sa-row-head", [
      el("span", "sa-kind", KIND_ICON[s.kind] || "\u25A6", {"aria-hidden": "true", title: KIND_LABEL[s.kind] || s.kind}),
      el("span", "sa-main", [
        el("span", "sa-l1", [
          el("span", "sa-name", s.name, {title: s.name}),
          stateChip(s)
        ]),
        el("span", "sa-l2", [
          el("span", "sa-when num", s.last ? "last read " + s.last : s.state === "first" ? "starting" : "never read"),
          s.cred_name ? el("span", "sa-cred", s.cred_name, {title: "Login: " + s.cred_name}) : null,
          origin,
          s.live_only ? el("span", "sa-live", "Not in e-mail reports", {
            title: "Read live on this page and its VMware/NetApp tables. Not in e-mail reports or the report database."
          }) : null
        ])
      ]),
      el("span", "sa-more", [open ? "Hide" : "Details", el("span", "gl-chev", open ? "\u2303" : "\u203A", {"aria-hidden": "true"})])
    ], {
      type: "button",
      "aria-expanded": open ? "true" : "false",
      onclick: function () { ST.open[s.id] = !open; drawSheet(); }
    });
    var r = el("div", "sa-row" + (needsYou(s) ? " sa-bad" : "") + (s.state === "first" ? " sa-first" : ""), [head], {"data-id": s.id});
    if (s.state === "first") {
      r.appendChild(el("div", "sa-progress", [
        el("div", "sa-first-line", [el("span", "sa-spin", null, {"aria-hidden": "true"}), el("span", null, "First read running")]),
        el("p", "sa-hint", "You can close this panel. The Sources button updates when the read finishes.")
      ], {"aria-live": "polite"}));
    }
    if (open) r.appendChild(sourceDetails(s));
    return r;
  }

  function sourceDetails(s) {
    var d = el("div", "sa-det");
    if (s.why) {
      d.appendChild(el("div", "sa-code " + (s.state === "stale" ? "s-warn" : "s-crit"), [
        el("b", null, s.why),
        s.state === "stopped" ? el("p", null, ["Fix: ", CODE_FIX["SA-SRC-07"]]) : null
      ]));
    }
    var pairs = [
      ["Address", s.name + ":443"],
      ["Type", KIND_LABEL[s.kind] || s.kind],
      ["Origin", s.origin === "portal" ? "Added in the portal" : "Settings (locked)"]
    ];
    if (s.cred_name || s.user) pairs.push(["Login", (s.cred_name || "AAP credential") + (s.user ? " (" + s.user + ")" : "")]);
    if (s.version) pairs.push(["Version", s.version]);
    pairs.push(["Last read", s.last || "never"]);
    pairs.push(["Reach", s.live_only ? "Live page and its tables (not in e-mail reports or report DB)" : "Live page, tables and settings-based reports"]);
    var dl = el("dl", "sa-dl");
    pairs.forEach(function (x) {
      dl.appendChild(el("dt", null, x[0]));
      dl.appendChild(el("dd", null, x[1], {title: x[1]}));
    });
    d.appendChild(dl);
    if (s.origin !== "portal") {
      d.appendChild(el("p", "sa-lockline", [
        el("span", "sa-lock", "\uD83D\uDD12\uFE0E", {"aria-hidden": "true"}),
        " ",
        s.lock || "From settings. Change in group_vars/all.yml and run Site portal - deploy."
      ]));
    }

    var acts = el("div", "sa-actions");
    var busy = !!ST.busyIds[s.id];
    var statusBox = el("div", "sa-op-status");
    if (s.origin === "portal" && isEnabled() && canEdit()) {
      acts.appendChild(el("button", "gl-btn sm", busy ? "Running\u2026" : "Test again", {
        type: "button",
        disabled: (!aapOk() || busy) ? true : null,
        title: !aapOk() ? "SA-SRC-08: AAP is not reachable" : "Copies the login from AAP again, tests, and saves",
        onclick: function () { runRowOp(s, "again", statusBox); }
      }));
      acts.appendChild(el("button", "gl-btn sm danger", "Remove\u2026", {
        type: "button",
        disabled: (!aapOk() || busy) ? true : null,
        title: !aapOk() ? "SA-SRC-08: AAP is not reachable" : "Stop live reads of this source",
        onclick: function () { confirmRemove(s); }
      }));
    }
    acts.appendChild(el("a", "gl-btn sm ghost", s.kind === "vcenter" ? "Open on the VMware tab \u203A" : "Open on the NetApp tab \u203A", {
      href: s.kind === "vcenter" ? "#vmware" : "#netapp",
      onclick: closeSheet
    }));
    d.appendChild(acts);
    d.appendChild(statusBox);
    return d;
  }

  function runRowOp(s, op, statusBox) {
    ST.busyIds[s.id] = true;
    statusBox.textContent = "";
    statusBox.appendChild(el("div", "sa-run-line", [el("span", "sa-spin", null, {"aria-hidden": "true"}), "Starting job in AAP\u2026"]));
    postSources({op: op, id: s.id}).then(function (resp) {
      if (!resp.ok) {
        delete ST.busyIds[s.id];
        statusBox.textContent = "";
        statusBox.appendChild(renderErrorBox(parseError(resp.data, "Request failed.")));
        return;
      }
      var runId = resp.data.run, jobId = resp.data.job;
      pollRun(runId, function (p) {
        statusBox.textContent = "";
        if (p.state === "running") {
          statusBox.appendChild(el("div", "sa-run-line", [
            el("span", "sa-spin", null, {"aria-hidden": "true"}),
            "Job " + (p.job || jobId) + " in AAP \u2014 running\u2026"
          ]));
        }
      }, function (done) {
        delete ST.busyIds[s.id];
        var res = done.result || {};
        statusBox.textContent = "";
        if (done.state === "ok" && res.ok) {
          statusBox.appendChild(el("div", "sa-code s-ok", el("b", null, op === "again" ? "Login tested and saved." : "Done.")));
          fetchSources();
        } else {
          statusBox.appendChild(el("div", "sa-code s-crit", [
            el("b", null, (res.code ? res.code + " " : "") + (res.text || "Job failed")),
            res.code && CODE_FIX[res.code] ? el("p", null, ["Fix: ", CODE_FIX[res.code]]) : null
          ]));
        }
      });
    });
  }

  /* ---------- add ---------- */
  function drawAdd(body) {
    var a = ST.add;
    body.appendChild(el("div", "gl-sheet-title", [
      el("div", "gl-eyebrow", "Sources \u00B7 add"),
      el("div", "gl-sheet-trow", [el("h2", null, "Add a vCenter or NetApp", {id: "sa-title"})]),
      el("p", "gl-sub", a.isNew
        ? "Enter the host name, pick or add a login, test, then add. Nothing is added to this page before you press Add."
        : "Enter the host name, pick or add a login, test, then add. Nothing is saved before you press Add.")
    ]));

    if (!isEnabled()) {
      body.appendChild(banner("info", "Adding from the portal is off on this server", "", ""));
      return;
    }
    if (isStopped()) {
      body.appendChild(banner("crit", "SA-SRC-07 Live logins are stopped", ST.doc.stopped.why || "", CODE_FIX["SA-SRC-07"]));
    }
    if (!aapOk()) {
      body.appendChild(banner("warn", 'SA-SRC-08 AAP did not start "Site portal - sources"', "", CODE_FIX["SA-SRC-08"]));
    }

    var form = el("div", "sa-form");
    body.appendChild(form);

    function resetTest() {
      a.tested = null;
      a.testRun = null;
      a.testResult = null;
      a.testJob = 0;
      a.msg = null;
    }

    /* 1. What */
    var seg = el("div", "sa-seg", ["vcenter", "ontap"].map(function (k) {
      return el("button", null, [
        el("span", "sa-kind", KIND_ICON[k], {"aria-hidden": "true"}),
        k === "vcenter" ? "vCenter" : "NetApp cluster"
      ], {
        type: "button",
        "aria-pressed": a.kind === k ? "true" : "false",
        onclick: function () {
          if (a.kind !== k) {
            a.kind = k;
            a.cred_id = null;
            a.isNew = false;
            resetTest();
            drawSheet();
          }
        }
      });
    }));
    var reachHelp = a.kind === "ontap"
      ? "Shown live on this page and its NetApp tables. Not in e-mail reports or the report database."
      : "Shown live on this page and its VMware tables. Not in e-mail reports or the report database.";
    form.appendChild(field("1", "What", seg, el("p", "sa-help", reachHelp)));

    /* 2. Name (host name only, port 443 fixed, no IPv4) */
    var nameIn = el("input", "sa-in", null, {
      type: "text",
      value: a.name,
      placeholder: a.kind === "vcenter" ? "vc02.sitea.corp.example.mil" : "na02.sitea.corp.example.mil",
      spellcheck: "false",
      autocomplete: "off",
      maxlength: "253",
      "aria-label": "Host name"
    });
    var domList = (ST.doc && Array.isArray(ST.doc.domains)) ? ST.doc.domains : [];
    nameIn.addEventListener("input", function () {
      a.name = nameIn.value.trim();
      resetTest();
      syncControls();
    });
    form.appendChild(field("2", "Host name", nameIn,
      el("p", "sa-help", "Host name only (no IPv4), port 443. Allowed domains: " + (domList.length ? domList.join(", ") : "none configured") + ".")));

    /* 3. Login */
    var loginsMeta = (ST.doc && ST.doc.logins) ? ST.doc.logins : {at: null, items: []};
    var items = (loginsMeta.items || []).filter(function (x) { return x.kind === a.kind; });
    var credsWrap = el("div", "sa-creds");
    items.forEach(function (c) {
      var selected = !a.isNew && a.cred_id === c.id;
      credsWrap.appendChild(el("label", "sa-cred-opt" + (selected ? " on" : ""), [
        el("input", null, null, {
          type: "radio",
          name: "sa-cred",
          value: String(c.id),
          checked: selected ? true : null,
          onchange: function () {
            a.isNew = false;
            a.cred_id = c.id;
            resetTest();
            drawSheet();
          }
        }),
        el("span", "sa-cred-main", [
          credNameNode(c.name),
          el("span", "sa-cred-meta", c.user || "")
        ])
      ]));
    });
    if (!items.length) {
      credsWrap.appendChild(el("p", "sa-help", "No saved " + (a.kind === "vcenter" ? "VMware vCenter" : "NetApp ONTAP") + " logins in the list yet."));
    }
    var newSelected = !!a.isNew;
    credsWrap.appendChild(el("label", "sa-cred-opt" + (newSelected ? " on" : ""), [
      el("input", null, null, {
        type: "radio",
        name: "sa-cred",
        value: "0",
        checked: newSelected ? true : null,
        onchange: function () {
          a.isNew = true;
          a.cred_id = 0;
          resetTest();
          drawSheet();
        }
      }),
      el("span", "sa-cred-main", [
        el("span", "sa-cred-name", "New login"),
        el("span", "sa-cred-meta", "Create a new AAP credential for this system")
      ])
    ]));

    var newUserIn = null, newPassIn = null;
    if (a.isNew) {
      newUserIn = el("input", "sa-in", null, {
        type: "text",
        value: a.newUser,
        placeholder: "svc-read",
        autocomplete: "off",
        maxlength: "256",
        "aria-label": "Username"
      });
      newPassIn = el("input", "sa-in", null, {
        type: "password",
        value: "",
        autocomplete: "new-password",
        maxlength: "512",
        "aria-label": "Password"
      });
      newUserIn.addEventListener("input", function () { a.newUser = newUserIn.value.trim(); resetTest(); syncControls(); });
      newPassIn.addEventListener("input", function () { resetTest(); syncControls(); });
      credsWrap.appendChild(el("div", "sa-new-login", [
        el("label", "sa-sublbl", ["Username", newUserIn]),
        el("label", "sa-sublbl", ["Password", newPassIn]),
        el("p", "sa-help sa-keep-note", "The new login is stored in AAP and stays there.")
      ]));
    }

    var listAt = loginsMeta.at_text || fmtTs(loginsMeta.at);
    var loginMetaLine = el("p", "sa-help sa-login-meta", [
      listAt ? "List read " + listAt + ". " : "List not read yet. ",
      el("button", "gl-btn sm sa-read-again", ST.reloadingLogins ? "Reading\u2026" : "Read again", {
        type: "button",
        disabled: (!aapOk() || !canEdit() || ST.reloadingLogins) ? true : null,
        title: "Reads the credential list from AAP again",
        onclick: reloadLogins
      })
    ]);
    form.appendChild(field("3", "Login", credsWrap, loginMetaLine));

    /* 4. Test */
    var testBox = el("div", "sa-testbox");
    form.appendChild(field("4", "Test", testBox));

    /* Variant C's "What happens" 3 lines above Add */
    var whatBox = el("div", "sa-what", [
      el("h3", "sa-what-h", "What happens"),
      el("dl", "sa-dl", [
        el("dt", null, "Runs in AAP"), el("dd", null, "Site portal - sources"),
        el("dt", null, "Stores"), el("dd", null, a.isNew
          ? "Name and credential ID in the portal, plus a new AAP credential (stays in AAP); login stays in AAP and on the portal server"
          : "Name and credential ID in the portal; login stays in AAP and on the portal server"),
        el("dt", null, "Approval"), el("dd", null, "none")
      ])
    ]);
    form.appendChild(whatBox);

    var foot = el("div", "sa-foot");
    form.appendChild(foot);

    function syncControls() {
      testBox.textContent = "";
      var hasLogin = a.isNew ? (a.newUser && newPassIn && newPassIn.value.length > 0) : (typeof a.cred_id === "number" && a.cred_id > 0);
      var testReady = !!(a.name && (hasLogin || a.tested) && !a.testRunning && canEdit() && aapOk() && !isStopped());
      testBox.appendChild(el("div", "sa-actions", [
        el("button", "gl-btn" + (a.tested ? "" : " primary"), a.testRunning ? "Testing\u2026" : (a.tested ? "Test again" : "Test"), {
          type: "button",
          disabled: testReady ? null : true,
          onclick: function () { runAddTest(newPassIn); }
        }),
        el("span", "sa-help", a.testRunning
          ? ("Job " + (a.testJob || "\u2026") + " in AAP")
          : (a.isNew
            ? "Stores the new login in AAP; adds nothing to this page until Add."
            : "Reads only, saves nothing until Add."))
      ]));
      if (a.testRunning) {
        testBox.appendChild(el("div", "sa-run-line", [
          el("span", "sa-spin", null, {"aria-hidden": "true"}),
          el("span", null, "Job " + (a.testJob || "\u2026") + " in AAP \u2014 checking DNS, port 443, certificate, login and version\u2026")
        ]));
      }
      if (a.msg) {
        testBox.appendChild(renderErrorBox(a.msg));
      }
      if (a.testResult) {
        testBox.appendChild(renderChecks(a.testResult, a.testJob));
      }

      foot.textContent = "";
      var canAdd = !!(a.tested && a.testRun && a.testResult && a.testResult.ok && !a.testRunning && canEdit() && aapOk() && !isStopped());
      var shortName = (a.name || "source").split(".")[0];
      foot.appendChild(el("div", "sa-actions", [
        el("button", "gl-btn primary", "Add " + shortName, {
          type: "button",
          disabled: canAdd ? null : true,
          title: canAdd ? "Tests once more, saves, and starts the first read" : "Add opens after a passed Test",
          onclick: doAdd
        }),
        el("button", "gl-btn", "Cancel", {type: "button", onclick: function () { openSheet("list"); }}),
        el("span", "sa-help", canAdd ? "Passed Test matches this name and login." : "Add opens after a passed Test.")
      ]));
    }

    function runAddTest(passInput) {
      var payload = {op: "test", kind: a.kind, name: a.name};
      if (a.isNew) {
        var pw = passInput ? passInput.value : "";
        payload.new = {user: a.newUser, password: pw};
        if (passInput) passInput.value = "";
      } else {
        payload.cred_id = a.cred_id;
      }
      a.testRunning = true;
      a.testResult = null;
      a.testRun = null;
      a.tested = null;
      a.testJob = 0;
      a.msg = null;
      syncControls();
      postSources(payload).then(function (resp) {
        payload.new = null;
        if (!resp.ok) {
          a.testRunning = false;
          a.msg = parseError(resp.data, "Test did not start.");
          syncControls();
          return;
        }
        var runId = resp.data.run;
        a.testJob = resp.data.job || 0;
        syncControls();
        pollRun(runId, function (p) {
          if (p.job) a.testJob = p.job;
          if (p.state === "running") syncControls();
        }, function (done) {
          a.testRunning = false;
          a.testJob = done.job || a.testJob;
          a.testResult = done.result || {ok: false, code: "SA-SRC-09", text: "No answer from job"};
          if (done.state === "ok" && a.testResult.ok) {
            a.tested = true;
            a.testRun = runId;
            if (a.isNew && a.testResult.cred_id) {
              a.cred_id = a.testResult.cred_id;
              a.isNew = false;
            }
          }
          syncControls();
        });
      });
    }

    function doAdd() {
      if (!a.testRun) return;
      a.testRunning = true;
      a.msg = null;
      syncControls();
      postSources({op: "add", run: a.testRun}).then(function (resp) {
        if (!resp.ok) {
          a.testRunning = false;
          a.msg = parseError(resp.data, "Could not add source.");
          syncControls();
          return;
        }
        var runId = resp.data.run;
        a.testJob = resp.data.job || 0;
        syncControls();
        pollRun(runId, function (p) {
          if (p.job) a.testJob = p.job;
          if (p.state === "running") syncControls();
        }, function (done) {
          a.testRunning = false;
          if (done.state === "ok" && done.result && done.result.ok) {
            fetchSources(function () {
              openSheet("list");
            });
          } else {
            a.msg = parseError(done.result, "Add failed.");
            syncControls();
          }
        });
      });
    }

    syncControls();
  }

  function reloadLogins() {
    ST.reloadingLogins = true;
    drawSheet();
    postSources({op: "logins"}).then(function (resp) {
      if (!resp.ok) {
        ST.reloadingLogins = false;
        ST.err = (resp.data && resp.data.error) || "Could not reload logins.";
        drawSheet();
        return;
      }
      pollRun(resp.data.run, function () {}, function () {
        ST.reloadingLogins = false;
        fetchSources(function () { drawSheet(); });
      });
    });
  }

  function renderChecks(result, jobId) {
    var box = el("div", "sa-checks");
    var group = el("div", "sa-cgroup", [
      el("div", "sa-cg-h", [
        "Checked by AAP job ",
        el("b", null, jobId ? String(jobId) : "\u2014"),
        " \u00B7 Site portal - sources"
      ])
    ]);
    var checks = Array.isArray(result.checks) ? result.checks : [];
    checks.forEach(function (c) {
      var cls = c.ok === true ? "ok" : c.ok === false ? (c.code === "SA-SRC-05" ? "warn" : "bad") : "skip";
      var mark = c.ok === true ? "\u2713" : c.ok === false ? (c.code === "SA-SRC-05" ? "\u25B2" : "\u2715") : "\u2013";
      var note = el("span", "sa-cn");
      if (c.ok === false) {
        var code = c.code || result.code;
        var reason = result.text || c.text || "Failed";
        note.appendChild(el("span", "sa-cc", [code ? el("b", null, code) : null, reason]));
        if (code && CODE_FIX[code] && reason.indexOf(" - ") < 0) note.appendChild(el("span", "sa-cfix", "Fix: " + CODE_FIX[code]));
      } else {
        note.textContent = c.text || (c.ok === true ? "OK" : "Not run");
      }
      group.appendChild(el("div", "sa-check " + cls, [
        el("i", "sa-ci", mark, {"aria-hidden": "true"}),
        el("span", "sa-cl", CHECK_LABELS[c.id] || c.id),
        note
      ]));
    });
    if (!checks.length && !result.ok) {
      group.appendChild(el("div", "sa-check bad", [
        el("i", "sa-ci", "\u2715", {"aria-hidden": "true"}),
        el("span", "sa-cl", "Result"),
        el("span", "sa-cn", [
          el("span", "sa-cc", [result.code ? el("b", null, result.code) : null, result.text || "Failed"]),
          result.code && CODE_FIX[result.code] ? el("span", "sa-cfix", "Fix: " + CODE_FIX[result.code]) : null
        ])
      ]));
    }
    box.appendChild(group);
    return box;
  }

  function field(n, label, ctl, help) {
    return el("div", "sa-field", [
      el("div", "sa-flabel", [n ? el("span", "sa-num num", n) : el("span", "sa-num sa-num0"), label]),
      el("div", "sa-fctl", [ctl, help || null])
    ]);
  }

  /* ---------- remove (single confirm, no history choice, no undo) ---------- */
  function confirmRemove(s) {
    var shortName = s.name.split(".")[0];
    var status = el("div", "sa-op-status");
    var rmBtn = el("button", "gl-btn danger", "Remove " + shortName, {
      type: "button",
      onclick: function () {
        rmBtn.disabled = true;
        cancelBtn.disabled = true;
        status.textContent = "";
        status.appendChild(el("div", "sa-run-line", [el("span", "sa-spin", null, {"aria-hidden": "true"}), "Starting removal job\u2026"]));
        postSources({op: "remove", id: s.id}).then(function (resp) {
          if (!resp.ok) {
            rmBtn.disabled = false;
            cancelBtn.disabled = false;
            status.textContent = "";
            status.appendChild(renderErrorBox(parseError(resp.data, "Remove failed.")));
            return;
          }
          pollRun(resp.data.run, function (p) {
            if (p.state === "running") {
              status.textContent = "";
              status.appendChild(el("div", "sa-run-line", [
                el("span", "sa-spin", null, {"aria-hidden": "true"}),
                "Job " + (p.job || resp.data.job) + " in AAP \u2014 removing\u2026"
              ]));
            }
          }, function (done) {
            if (done.state === "ok" && done.result && done.result.ok) {
              dlg.close();
              dlg.remove();
              delete ST.open[s.id];
              fetchSources(function () {
                if (window.__viOps && typeof window.__viOps.refresh === "function") window.__viOps.refresh();
              });
            } else {
              rmBtn.disabled = false;
              cancelBtn.disabled = false;
              status.textContent = "";
              status.appendChild(renderErrorBox(parseError(done.result, "Remove failed.")));
            }
          });
        });
      }
    });
    var cancelBtn = el("button", "gl-btn", "Cancel", {type: "button", onclick: function () { dlg.close(); dlg.remove(); }});
    var dlg = el("dialog", "sa-dlg", [
      el("h3", null, "Remove " + shortName + "?"),
      el("p", "gl-sub", s.name + " \u00B7 " + (KIND_LABEL[s.kind] || s.kind)),
      el("p", "sa-rm-copy", "Live reads stop. Pins show Not read. The AAP login stays in AAP."),
      status,
      el("div", "sa-actions sa-dlg-act", [rmBtn, cancelBtn])
    ]);
    document.body.appendChild(dlg);
    dlg.showModal();
  }

  /* ---------- toast ---------- */
  function doneToast(s) {
    var shortName = s.name.split(".")[0];
    var t = el("div", "sa-toast", [
      el("span", "gl-mark", "\u2713", {"aria-hidden": "true"}),
      el("span", null, [el("b", null, shortName), " is on VI & NetApp."]),
      el("a", "gl-btn sm", "Open \u203A", {
        href: s.kind === "vcenter" ? "#vmware" : "#netapp",
        onclick: function () { t.remove(); closeSheet(); }
      }),
      el("button", "gl-x", "\u00D7", {type: "button", "aria-label": "Close", onclick: function () { t.remove(); }})
    ], {role: "status"});
    document.body.appendChild(t);
  }

  /* ---------- boot ---------- */
  document.addEventListener("vi-ops-rendered", syncPageHooks);
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () { syncPageHooks(); fetchSources(); });
  } else {
    syncPageHooks();
    fetchSources();
  }
})();
