/* 1.152.0: Zero Trust tracker client (/portal/zta).
   Codex Variant A base (top sub-tabs, 4 KPI cards, review grid, detail drawer, audit log, tech & owners)
   with Neon Variant C unified 7-pillar status + validation gap matrix.
   No inline HTML/style strings (CSP style-src 'self', XSS-safe textContent DOM construction). */
(function () {
  "use strict";

  var ROOT = document.getElementById("zta-app");
  if (!ROOT) return;

  var ENFORCE = ROOT.getAttribute("data-enforce") === "1";
  var EDIT_HINT = ENFORCE ? "Requires Edit on Admin > Page access" : "Requires Portal User role";
  var BASE = ROOT.getAttribute("data-base") || "/portal/";
  if (BASE.slice(-1) !== "/") BASE += "/";
  var TOKEN_META = document.querySelector('meta[name="portal-token"]');
  var CSRF_TOKEN = TOKEN_META ? (TOKEN_META.getAttribute("content") || "") : "";

  var PILLARS_DEFAULT = [
    "Users",
    "Application & Workload",
    "Device",
    "Data",
    "Automation & Orchestration",
    "Network & Environment",
    "Visibility & Analytics"
  ];

  var STATUS_META = {
    "Fully Met": { cls: "st-met", seg: "met", label: "Fully Met" },
    "Partially Met": { cls: "st-part", seg: "part", label: "Partially Met" },
    "Planned": { cls: "st-plan", seg: "plan", label: "Planned" },
    "Not Implemented": { cls: "st-not", seg: "not", label: "Not Implemented" },
    "Not Applicable": { cls: "st-na", seg: "na", label: "Not Applicable" },
    "": { cls: "st-blank", seg: "blank", label: "Unpopulated" }
  };

  var STATE = {
    data: null,
    error: "",
    tab: "overview",
    dash: { level: "", component: "", owner: "" },
    review: { pillar: "", q: "", status: "", level: "", validation: "", tech: "", owner: "", component: "", page: 1, pageSize: 25 },
    audit: { user: "", pillar: "", action: "", from: "", to: "", page: 1, pageSize: 25 },
    tech: { q: "", owner: "", pillar: "", page: 1, pageSize: 25 },
    drawer: { open: false, itemId: null, detail: null, loading: false, tab: "details", msg: "", msgErr: false, revoking: false },
    importModal: { open: false, b64: "", filename: "", preview: null, loading: false, applying: false, error: "" },
    menuOpen: false
  };

  // --- DOM & SVG helpers (XSS-safe) ---
  function h(tag, cls, text, attrs) {
    var el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text !== undefined && text !== null) el.textContent = String(text);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) {
        if (attrs[k] !== undefined && attrs[k] !== null) el.setAttribute(k, String(attrs[k]));
      });
    }
    return el;
  }

  function svgIcon(kind) {
    var ns = "http://www.w3.org/2000/svg";
    var svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("class", "zta-ic");
    var paths = {
      shield: ["M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z", "M9 12l2 2 4-4"],
      overview: ["M3 3h18v18H3z", "M8 16v-5", "M12 16V8", "M16 16v-3"],
      review: ["M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2", "M9 5a2 2 0 012-2h2a2 2 0 012 2v0a2 2 0 01-2 2h-2a2 2 0 01-2-2z", "M9 12h6", "M9 16h6"],
      audit: ["M12 8v4l3 3", "M21 12a9 9 0 11-18 0 9 9 0 0118 0z"],
      tech: ["M4 6h16v5H4z", "M4 13h16v5H4z", "M8 8.5h.01", "M8 15.5h.01"],
      sheet: ["M14 2H6a2 2 0 00-2 2v16a2 2 0 002 2h12a2 2 0 002-2V8z", "M14 2v6h6", "M8 13h8", "M8 17h8"],
      layers: ["M12 2L2 7l10 5 10-5-10-5z", "M2 17l10 5 10-5", "M2 12l10 5 10-5"],
      doc: ["M14 2H6a2 2 0 00-2 2v16a2 2 0 002 2h12a2 2 0 002-2V8z", "M14 2v6h6"]
    };
    (paths[kind] || paths.doc).forEach(function (d) {
      var p = document.createElementNS(ns, "path");
      p.setAttribute("d", d);
      svg.appendChild(p);
    });
    return svg;
  }

  function showToast(msg, isErr) {
    var t = document.getElementById("zta-toast");
    if (!t) {
      t = h("div", "zta-toast", "", { id: "zta-toast", role: "status", "aria-live": "polite" });
      document.body.appendChild(t);
    }
    t.className = "zta-toast" + (isErr ? " err" : "");
    t.textContent = msg;
    t.hidden = false;
    clearTimeout(t._timer);
    t._timer = setTimeout(function () { t.hidden = true; }, 4500);
  }

  function fmtUtc(iso) {
    if (!iso) return "";
    var m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(iso);
    if (!m) return iso;
    var months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    var mon = months[Math.max(0, Math.min(11, parseInt(m[2], 10) - 1))];
    return parseInt(m[3], 10) + " " + mon + " " + m[1] + " · " + m[4] + ":" + m[5] + " UTC";
  }

  function fmtDatePart(iso) {
    if (!iso) return { d: "", t: "" };
    var m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(iso);
    if (!m) return { d: iso, t: "" };
    var months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    var mon = months[Math.max(0, Math.min(11, parseInt(m[2], 10) - 1))];
    return { d: parseInt(m[3], 10) + " " + mon + " " + m[1], t: m[4] + ":" + m[5] + " UTC" };
  }

  function ownerLabel(it) {
    if (!it.service_owner && !it.service_org) return "";
    return it.service_owner + (it.service_org ? " · " + it.service_org : "");
  }

  function splitTools(s) {
    if (!s) return [];
    return String(s).split(/[,;\n]+/).map(function (x) { return x.trim(); }).filter(Boolean);
  }

  // --- URL sync for drill-downs ---
  function readUrlState() {
    var sp = new URLSearchParams(window.location.search);
    var t = (sp.get("tab") || "overview").toLowerCase();
    if (["overview", "review", "audit", "tech"].indexOf(t) < 0) t = "overview";
    STATE.tab = t;

    STATE.dash.level = sp.get("d_level") || "";
    STATE.dash.component = sp.get("d_component") || "";
    STATE.dash.owner = sp.get("d_owner") || "";

    STATE.review.pillar = sp.get("pillar") || "";
    STATE.review.status = sp.get("status") || "";
    STATE.review.level = sp.get("level") || "";
    STATE.review.validation = sp.get("validation") || "";
    STATE.review.tech = sp.get("tech") || "";
    STATE.review.owner = sp.get("owner") || "";
    STATE.review.component = sp.get("component") || "";
    STATE.review.q = sp.get("q") || "";
    STATE.review.page = 1;

    STATE.audit.user = sp.get("a_user") || "";
    STATE.audit.pillar = sp.get("a_pillar") || "";
    STATE.audit.action = sp.get("a_action") || "";
    STATE.audit.from = sp.get("a_from") || "";
    STATE.audit.to = sp.get("a_to") || "";
    STATE.audit.page = 1;

    STATE.tech.q = sp.get("t_q") || "";
    STATE.tech.owner = sp.get("t_owner") || "";
    STATE.tech.pillar = sp.get("t_pillar") || "";

    var iid = sp.get("item");
    if (iid && /^\d+$/.test(iid)) {
      STATE.drawer.itemId = parseInt(iid, 10);
      STATE.drawer.open = true;
      STATE.drawer.tab = sp.get("drawer_tab") === "history" ? "history" : "details";
    }
  }

  function writeUrlState(push) {
    var sp = new URLSearchParams();
    if (STATE.tab && STATE.tab !== "overview") sp.set("tab", STATE.tab);
    if (STATE.tab === "overview") {
      if (STATE.dash.level) sp.set("d_level", STATE.dash.level);
      if (STATE.dash.component) sp.set("d_component", STATE.dash.component);
      if (STATE.dash.owner) sp.set("d_owner", STATE.dash.owner);
    } else if (STATE.tab === "review") {
      ["pillar", "status", "level", "validation", "tech", "owner", "component", "q"].forEach(function (k) {
        if (STATE.review[k]) sp.set(k, STATE.review[k]);
      });
    } else if (STATE.tab === "audit") {
      if (STATE.audit.user) sp.set("a_user", STATE.audit.user);
      if (STATE.audit.pillar) sp.set("a_pillar", STATE.audit.pillar);
      if (STATE.audit.action) sp.set("a_action", STATE.audit.action);
      if (STATE.audit.from) sp.set("a_from", STATE.audit.from);
      if (STATE.audit.to) sp.set("a_to", STATE.audit.to);
    } else if (STATE.tab === "tech") {
      if (STATE.tech.q) sp.set("t_q", STATE.tech.q);
      if (STATE.tech.owner) sp.set("t_owner", STATE.tech.owner);
      if (STATE.tech.pillar) sp.set("t_pillar", STATE.tech.pillar);
    }
    if (STATE.drawer.open && STATE.drawer.itemId) {
      sp.set("item", String(STATE.drawer.itemId));
      if (STATE.drawer.tab === "history") sp.set("drawer_tab", "history");
    }
    var qs = sp.toString();
    var nextUrl = window.location.pathname + (qs ? "?" + qs : "");
    try {
      if (push) window.history.pushState(null, "", nextUrl);
      else window.history.replaceState(null, "", nextUrl);
    } catch (_e) {}
  }

  function drillToReview(filters) {
    STATE.tab = "review";
    STATE.review.pillar = filters.pillar || "";
    STATE.review.status = filters.status || "";
    STATE.review.level = filters.level !== undefined ? filters.level : STATE.dash.level;
    STATE.review.validation = filters.validation || "";
    STATE.review.tech = filters.tech || "";
    STATE.review.owner = filters.owner !== undefined ? filters.owner : STATE.dash.owner;
    STATE.review.component = filters.component !== undefined ? filters.component : STATE.dash.component;
    STATE.review.q = filters.q || "";
    STATE.review.page = 1;
    writeUrlState(true);
    render();
  }

  // --- API calls ---
  function apiGet(path) {
    return fetch(BASE + path, { credentials: "same-origin" }).then(function (r) {
      return (window.portalResponseJson || function (x) { return x.json(); })(r).then(function (j) {
        if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
        return j;
      });
    });
  }

  function apiPost(path, payload) {
    return fetch(BASE + path, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        "X-Portal-Token": CSRF_TOKEN
      },
      body: JSON.stringify(payload || {})
    }).then(function (r) {
      return (window.portalResponseJson || function (x) { return x.json(); })(r).then(function (j) {
        if (!r.ok) {
          var err = new Error(j.error || ("HTTP " + r.status));
          err.payload = j;
          throw err;
        }
        return j;
      });
    });
  }

  var auditRequest = null;
  var importRequestId = 0;

  function loadAuditPage() {
    var params = new URLSearchParams();
    ["user", "pillar", "action", "from", "to", "page"].forEach(function (key) {
      if (STATE.audit[key]) params.set(key, STATE.audit[key]);
    });
    params.set("limit", STATE.audit.pageSize);
    if (auditRequest && auditRequest.query === params.toString()) return auditRequest;
    var request = { query: params.toString(), loading: true };
    auditRequest = request;
    apiGet("api/zta/audit?" + request.query).then(function (result) {
      if (auditRequest !== request) return;
      request.result = result;
      request.loading = false;
      STATE.audit.page = result.page;
      params.set("page", result.page);
      request.query = params.toString();
      if (STATE.tab === "audit") render();
    }).catch(function (err) {
      if (auditRequest !== request) return;
      request.error = err.message || "Could not load audit events.";
      request.loading = false;
      if (STATE.tab === "audit") render();
    });
    return request;
  }

  function loadSnapshot() {
    return apiGet("api/zta").then(function (doc) {
      STATE.data = doc;
      auditRequest = null;
      STATE.error = "";
      render();
      if (STATE.drawer.open && STATE.drawer.itemId) {
        openDrawer(STATE.drawer.itemId, STATE.drawer.tab, true);
      }
    }).catch(function (err) {
      STATE.error = err.message || "Could not load Zero Trust tracker.";
      render();
    });
  }

  function openDrawer(itemId, tab, skipPush) {
    STATE.drawer.open = true;
    STATE.drawer.itemId = itemId;
    STATE.drawer.tab = tab || "details";
    STATE.drawer.loading = true;
    STATE.drawer.detail = null;
    STATE.drawer.msg = "";
    STATE.drawer.msgErr = false;
    STATE.drawer.revoking = false;
    if (!skipPush) writeUrlState(true);
    render();
    apiGet("api/zta/items/" + itemId).then(function (detail) {
      if (STATE.drawer.itemId !== itemId) return;
      STATE.drawer.detail = detail;
      STATE.drawer.loading = false;
      render();
    }).catch(function (err) {
      STATE.drawer.loading = false;
      STATE.drawer.msg = err.message || "Failed to load outcome details.";
      STATE.drawer.msgErr = true;
      render();
    });
  }

  function closeDrawer() {
    STATE.drawer.open = false;
    STATE.drawer.itemId = null;
    STATE.drawer.detail = null;
    STATE.drawer.revoking = false;
    writeUrlState(false);
    render();
  }

  // --- Client-side filtering & metrics ---
  function filterItems(items, f) {
    var q = (f.q || "").trim().toLowerCase();
    var p = (f.pillar || "").toLowerCase();
    var st = (f.status || "").toLowerCase();
    var lv = (f.level || "").toLowerCase();
    var val = (f.validation || "").toLowerCase();
    var tech = (f.tech || "").toLowerCase();
    var owner = (f.owner || "").toLowerCase();
    var comp = (f.component || "").toLowerCase();

    return items.filter(function (it) {
      if (p && p !== "all" && (it.pillar || "").toLowerCase() !== p) return false;
      if (st) {
        if (st === "unpopulated" || st === "blank") { if (it.status) return false; }
        else if (st === "populated") { if (!it.status) return false; }
        else if ((it.status || "").toLowerCase() !== st) return false;
      }
      if (lv && lv !== "all" && (it.target_level || "").toLowerCase() !== lv) return false;
      if (val && val !== "all") {
        if (val === "validated" && !it.validated) return false;
        if ((val === "needs_validation" || val === "gap") && !(it.status && !it.validated)) return false;
        if (val === "unpopulated" && it.status) return false;
      }
      if (tech) {
        var tools = splitTools(it.technology).map(function (x) { return x.toLowerCase(); });
        if (tools.indexOf(tech) < 0 && (it.technology || "").toLowerCase().indexOf(tech) < 0) return false;
      }
      if (owner) {
        var ol = ownerLabel(it).toLowerCase();
        if (ol !== owner && (it.service_owner || "").toLowerCase() !== owner && (it.service_org || "").toLowerCase() !== owner && ol.indexOf(owner) < 0) return false;
      }
      if (comp) {
        var cs = (it.components || []).map(function (c) { return c.toLowerCase(); });
        if (cs.indexOf(comp) < 0) return false;
      }
      if (q) {
        var hay = [it.code, it.pillar, it.capability, it.operational_activity, it.expected_outcome,
          it.technology, it.documentation, it.supporting_evidence, it.service_owner, it.service_org,
          it.owner_comment, it.status, it.target_date].join(" ").toLowerCase();
        if (hay.indexOf(q) < 0) return false;
      }
      return true;
    });
  }

  function computeMetrics(items, pillars, pillarShort) {
    var total = items.length;
    var pop = 0, val = 0, tTot = 0, tMet = 0, aTot = 0, aMet = 0;
    var byP = {};
    pillars.forEach(function (p) { byP[p] = []; });
    items.forEach(function (it) {
      if (it.status) pop++;
      if (it.validated) val++;
      if (it.target_level === "Advanced") {
        aTot++;
        if (it.status === "Fully Met") aMet++;
      } else {
        tTot++;
        if (it.status === "Fully Met") tMet++;
      }
      if (!byP[it.pillar]) byP[it.pillar] = [];
      byP[it.pillar].push(it);
    });
    var pillarRows = pillars.map(function (p) {
      var list = byP[p] || [];
      var counts = { "Fully Met": 0, "Partially Met": 0, "Planned": 0, "Not Implemented": 0, "Not Applicable": 0, "Unpopulated": 0 };
      var pv = 0;
      list.forEach(function (it) {
        var k = it.status || "Unpopulated";
        counts[k] = (counts[k] || 0) + 1;
        if (it.validated) pv++;
      });
      var n = list.length;
      var pp = n - counts["Unpopulated"];
      return {
        pillar: p,
        short: (pillarShort && pillarShort[p]) || p,
        total: n,
        populated: pp,
        validated: pv,
        gap: Math.max(0, pp - pv),
        populated_pct: n ? Math.round((pp * 1000) / n) / 10 : 0,
        validated_pct: n ? Math.round((pv * 1000) / n) / 10 : 0,
        counts: counts
      };
    });
    return {
      total: total,
      populated: pop,
      unpopulated: total - pop,
      populated_pct: total ? Math.round((pop * 100) / total) : 0,
      validated: val,
      gap: Math.max(0, pop - val),
      validated_pct: total ? Math.round((val * 100) / total) : 0,
      target_total: tTot,
      target_met: tMet,
      target_pct: tTot ? Math.round((tMet * 100) / tTot) : 0,
      adv_total: aTot,
      adv_met: aMet,
      adv_pct: aTot ? Math.round((aMet * 100) / aTot) : 0,
      pillars: pillarRows
    };
  }

  function statusPill(status) {
    var m = STATUS_META[status || ""] || STATUS_META[""];
    var sp = h("span", "zta-pill " + m.cls);
    if (status) sp.appendChild(h("span", "dot"));
    sp.appendChild(document.createTextNode(m.label));
    return sp;
  }

  function validationBadge(it) {
    if (it.validation_state === "Needs re-validation") return h("span", "zta-val-plain", it.validation_state);
    if (!it.status) return h("span", "zta-val-plain unpop", "Unpopulated");
    if (it.validated) {
      var p = h("span", "zta-pill val-ok");
      p.appendChild(svgIcon("shield"));
      p.appendChild(document.createTextNode("Validated"));
      return p;
    }
    return h("span", "zta-val-plain", "Needs validation");
  }

  function exportHref(fmt, scope) {
    var sp = new URLSearchParams();
    sp.set("format", fmt);
    sp.set("scope", scope);
    if (scope === "filtered") {
      ["pillar", "status", "level", "validation", "tech", "owner", "component", "q"].forEach(function (k) {
        if (STATE.review[k]) sp.set(k, STATE.review[k]);
      });
    }
    return BASE + "api/zta/export?" + sp.toString();
  }

  // --- Sub-navigation & Header ---
  function renderTopBar(data) {
    var wrap = h("div", "zta-subtabs");
    var tabs = h("div", "zta-tabs", "", { role: "tablist", "aria-label": "Zero Trust views" });
    var defs = [
      { key: "overview", label: "Overview", icon: "overview", cnt: null },
      { key: "review", label: "Pillar review", icon: "review", cnt: data.items.length },
      { key: "audit", label: "Audit log", icon: "audit", cnt: data.audit_count },
      { key: "tech", label: "Technology & owners", icon: "tech", cnt: data.technologies.length }
    ];
    defs.forEach(function (d) {
      var btn = h("button", "zta-tab" + (STATE.tab === d.key ? " active" : ""), "", {
        type: "button",
        role: "tab",
        "aria-selected": STATE.tab === d.key ? "true" : "false",
        "data-zta-tab": d.key
      });
      btn.appendChild(svgIcon(d.icon));
      btn.appendChild(document.createTextNode(d.label));
      if (d.cnt !== null) btn.appendChild(h("span", "zta-cnt", d.cnt));
      btn.addEventListener("click", function () {
        STATE.tab = d.key;
        writeUrlState(true);
        render();
      });
      tabs.appendChild(btn);
    });
    wrap.appendChild(tabs);

    var roleText = data.roles.can_validate
      ? "Validator · Approver"
      : (data.roles.can_edit ? (ENFORCE ? "Editor · Page access" : "Editor · Portal User") : "Read-only viewer");
    var rtag = h("span", "zta-role-tag" + (data.roles.can_validate ? " val" : ""));
    if (data.roles.can_validate) rtag.appendChild(svgIcon("shield"));
    rtag.appendChild(document.createTextNode(roleText));
    wrap.appendChild(rtag);
    return wrap;
  }

  function openImport() {
    STATE.importModal = { open: true, b64: "", filename: "", preview: null, result: null, loading: false, applying: false, error: "" };
    render();
  }

  function clearScope() {
    STATE.dash.level = ""; STATE.dash.component = ""; STATE.dash.owner = "";
    writeUrlState(false); render();
  }

  // 1.157.0: an empty overview says why - nothing imported yet (Import button) or a scope that matches nothing (Clear scope)
  function overviewEmpty(data, scopedCount) {
    var total = (data.items || []).length;
    if (total && scopedCount) return null;
    var box = h("div", "zta-alert warn zta-empty", "", { "data-zta-empty": total ? "scope" : "none" });
    if (!total) {
      box.appendChild(h("strong", "", "No outcomes imported yet"));
      box.appendChild(h("span", "", " - import the Zero Trust workbook (.xlsx / .csv) to fill the overview."));
      var ib = h("button", "zta-btn pri", "Import .xlsx / .csv…", { type: "button" });
      ib.disabled = !data.roles.can_edit;
      if (!data.roles.can_edit) ib.title = EDIT_HINT;
      ib.addEventListener("click", openImport);
      box.appendChild(ib);
    } else {
      box.appendChild(h("strong", "", "0 of " + total + " outcomes match this scope"));
      box.appendChild(h("span", "", " - the target level, component or owner chosen above leaves none."));
      var cb = h("button", "zta-btn", "Clear scope", { type: "button" });
      cb.addEventListener("click", clearScope);
      box.appendChild(cb);
    }
    return box;
  }

  function renderHeader(title, subtitle, data) {
    var head = h("div", "zta-head");
    var left = h("div", "zta-head-l");
    left.appendChild(h("h1", "", title));
    left.appendChild(h("p", "", subtitle));
    head.appendChild(left);

    var right = h("div", "zta-head-r");
    var mw = h("div", "zta-menu-wrap");
    var trig = h("button", "zta-btn", "", {
      type: "button",
      "aria-haspopup": "menu",
      "aria-expanded": STATE.menuOpen ? "true" : "false"
    });
    trig.appendChild(svgIcon("sheet"));
    trig.appendChild(document.createTextNode("Spreadsheet \u25BE"));
    trig.addEventListener("click", function (ev) {
      ev.stopPropagation();
      STATE.menuOpen = !STATE.menuOpen;
      render();
    });
    mw.appendChild(trig);

    var menu = h("div", "zta-menu", "", { role: "menu" });
    menu.hidden = !STATE.menuOpen;

    var impBtn = h("button", "zta-menu-item", "Import .xlsx / .csv\u2026", { type: "button", role: "menuitem" });
    impBtn.disabled = !data.roles.can_edit;
    if (!data.roles.can_edit) impBtn.title = EDIT_HINT;
    impBtn.addEventListener("click", function () {
      STATE.menuOpen = false;
      openImport();
    });
    menu.appendChild(impBtn);
    menu.appendChild(h("div", "zta-menu-sep"));

    var expFull = h("a", "zta-menu-item", "Export full workbook (.xlsx)", { href: exportHref("xlsx", "full"), role: "menuitem" });
    var expFiltX = h("a", "zta-menu-item", "Export filtered view (.xlsx)", { href: exportHref("xlsx", "filtered"), role: "menuitem" });
    var expFiltC = h("a", "zta-menu-item", "Export filtered view (.csv)", { href: exportHref("csv", "filtered"), role: "menuitem" });
    [expFull, expFiltX, expFiltC].forEach(function (a) {
      a.addEventListener("click", function () { STATE.menuOpen = false; });
      menu.appendChild(a);
    });

    mw.appendChild(menu);
    right.appendChild(mw);
    head.appendChild(right);
    return head;
  }

  function buildSelect(id, label, options, value, onChange) {
    var fld = h("div", "zta-field");
    fld.appendChild(h("label", "", label, { for: id }));
    var sel = h("select", "zta-select", "", { id: id });
    options.forEach(function (opt) {
      var o = h("option", "", opt.label, { value: opt.value });
      if (opt.value === value) o.selected = true;
      sel.appendChild(o);
    });
    sel.addEventListener("change", function () { onChange(sel.value); });
    fld.appendChild(sel);
    return fld;
  }

  // --- Screen 1: Executive Overview (Codex A KPIs + Neon C Unified Pillar Matrix) ---
  function renderOverview(data) {
    var frag = document.createDocumentFragment();
    frag.appendChild(renderHeader(
      "Zero Trust overview",
      "Executive dashboard \u00B7 " + data.pillars.length + " pillars \u00B7 Report DB",
      data
    ));

    // Scope filters
    var scope = h("div", "zta-scope");
    scope.appendChild(h("span", "zta-scope-lbl", "Scope"));
    scope.appendChild(buildSelect("zta-d-lvl", "Target level", [
      { value: "", label: "All levels" },
      { value: "Target", label: "Target" },
      { value: "Advanced", label: "Advanced" }
    ], STATE.dash.level, function (v) { STATE.dash.level = v; writeUrlState(false); render(); }));

    var compOpts = [{ value: "", label: "All components" }].concat(data.components.map(function (c) { return { value: c, label: c }; }));
    scope.appendChild(buildSelect("zta-d-comp", "Component", compOpts, STATE.dash.component, function (v) {
      STATE.dash.component = v; writeUrlState(false); render();
    }));

    var ownOpts = [{ value: "", label: "All owners" }].concat(data.facets.owners.map(function (o) { return { value: o, label: o }; }));
    scope.appendChild(buildSelect("zta-d-own", "Service owner", ownOpts, STATE.dash.owner, function (v) {
      STATE.dash.owner = v; writeUrlState(false); render();
    }));

    if (STATE.dash.level || STATE.dash.component || STATE.dash.owner) {
      var clr = h("button", "zta-link-btn", "Clear scope", { type: "button" });
      clr.addEventListener("click", clearScope);
      scope.appendChild(clr);
    }
    frag.appendChild(scope);

    var scopedItems = filterItems(data.items, {
      level: STATE.dash.level,
      component: STATE.dash.component,
      owner: STATE.dash.owner
    });
    var m = computeMetrics(scopedItems, data.pillars || PILLARS_DEFAULT, data.pillar_short || {});
    var empty = overviewEmpty(data, scopedItems.length);
    if (empty) frag.appendChild(empty);

    // 4 Big KPI cards (Codex Variant A)
    var kpis = h("div", "zta-kpis");

    function makeKpiCard(title, iconName, bigNum, subText, cls, onClick) {
      var btn = h("button", "zta-kpi" + (cls ? " " + cls : ""), "", { type: "button" });
      var top = h("div", "zta-kpi-top");
      var tt = h("span", "zta-kpi-title");
      tt.appendChild(svgIcon(iconName));
      tt.appendChild(document.createTextNode(title));
      top.appendChild(tt);
      top.appendChild(h("span", "zta-kpi-cue", "\u2197", { "aria-hidden": "true" }));
      btn.appendChild(top);
      btn.appendChild(h("div", "zta-kpi-num", bigNum));
      btn.appendChild(h("div", "zta-kpi-sub", subText));
      btn.addEventListener("click", onClick);
      return btn;
    }

    kpis.appendChild(makeKpiCard(
      "Expected outcomes", "layers", String(m.total),
      "Across " + data.pillars.length + " pillars", "",
      function () { drillToReview({}); }
    ));
    kpis.appendChild(makeKpiCard(
      "Populated", "doc", m.populated_pct + "%",
      m.populated + " of " + m.total + " with status", "",
      function () { drillToReview({ status: "populated" }); }
    ));
    kpis.appendChild(makeKpiCard(
      "Validated", "shield", m.validated_pct + "%",
      m.validated + " of " + m.total + " populated & validated", "val-card",
      function () { drillToReview({ validation: "validated" }); }
    ));

    // 4th card: Completion by level (Target vs Advanced)
    var lvlCard = h("div", "zta-kpi");
    var lTop = h("div", "zta-kpi-top");
    lTop.appendChild(h("span", "zta-kpi-title", "Completion by level"));
    lvlCard.appendChild(lTop);
    var lRows = h("div", "zta-lvl-rows");

    [
      { lvl: "Target", met: m.target_met, tot: m.target_total, pct: m.target_pct },
      { lvl: "Advanced", met: m.adv_met, tot: m.adv_total, pct: m.adv_pct }
    ].forEach(function (r) {
      var rb = h("button", "zta-lvl-row", "", { type: "button" });
      var meta = h("span", "zta-lvl-meta");
      meta.appendChild(h("b", "", r.lvl));
      meta.appendChild(h("span", "", r.met + " / " + r.tot + " met"));
      rb.appendChild(meta);
      var pct = h("span", "zta-lvl-pct", r.pct + "% ");
      pct.appendChild(h("span", "zta-kpi-cue", "\u2197"));
      rb.appendChild(pct);
      rb.addEventListener("click", function () { drillToReview({ level: r.lvl, status: "Fully Met" }); });
      lRows.appendChild(rb);
    });
    lvlCard.appendChild(lRows);
    kpis.appendChild(lvlCard);
    frag.appendChild(kpis);

    // Unified 7-Pillar Status & Validation Gap Matrix (Neon Variant C inside Codex A card)
    var mxCard = h("section", "zta-card", "", { "aria-label": "Pillar status and validation matrix" });
    var mxHead = h("div", "zta-matrix-head");
    var mxTitle = h("div");
    mxTitle.appendChild(h("h2", "", "Pillar status & validation coverage"));
    mxTitle.appendChild(h("p", "", "Upper bar: implementation status \u00B7 Lower bar: validated (solid indigo) vs awaiting validation (hatched) \u00B7 Click any bar or link to drill down"));
    mxHead.appendChild(mxTitle);

    var mxActs = h("div", "zta-matrix-actions");
    var gapBtn = h("button", "zta-gap-cta", "", { type: "button" });
    gapBtn.appendChild(svgIcon("shield"));
    gapBtn.appendChild(document.createTextNode(m.gap + " awaiting validation \u2197"));
    gapBtn.addEventListener("click", function () { drillToReview({ validation: "needs_validation" }); });
    mxActs.appendChild(gapBtn);
    mxHead.appendChild(mxActs);
    mxCard.appendChild(mxHead);

    // Legend
    var leg = h("div", "zta-legend");
    var lg1 = h("div", "zta-leg-group");
    [
      ["met", "Fully Met"], ["part", "Partially Met"], ["plan", "Planned"],
      ["not", "Not Implemented"], ["na", "Not Applicable"], ["blank", "Unpopulated"]
    ].forEach(function (pair) {
      var li = h("span", "zta-leg-item");
      li.appendChild(h("span", "zta-swatch " + pair[0]));
      li.appendChild(document.createTextNode(pair[1]));
      lg1.appendChild(li);
    });
    var lg2 = h("div", "zta-leg-group");
    [["val", "Validated"], ["gap", "Needs validation"]].forEach(function (pair) {
      var li = h("span", "zta-leg-item");
      li.appendChild(h("span", "zta-swatch " + pair[0]));
      li.appendChild(document.createTextNode(pair[1]));
      lg2.appendChild(li);
    });
    leg.appendChild(lg1);
    leg.appendChild(lg2);
    mxCard.appendChild(leg);

    // Matrix grid
    var grid = h("div", "zta-mx-grid");

    function makeScaleRow(cls, leftTxt, rightTxt) {
      var row = h("div", cls);
      row.appendChild(h("span", "", leftTxt));
      var sc = h("div", "zta-mx-scale");
      ["0%", "25%", "50%", "75%", "100%"].forEach(function (t) { sc.appendChild(h("span", "", t)); });
      row.appendChild(sc);
      row.appendChild(h("span", "", rightTxt));
      return row;
    }

    grid.appendChild(makeScaleRow("zta-mx-hdr", "Pillar & volume", "Validated & gap"));

    if (m.total === 0) {
      grid.appendChild(h("div", "zta-alert", (data.items || []).length ? "0 of " + data.items.length + " outcomes match this scope." : "No outcomes imported yet."));
    } else {
      m.pillars.forEach(function (pr) {
        var row = h("div", "zta-mx-row");

        // Left: pillar name & populated %
        var pCol = h("div", "zta-mx-pillar");
        var pBtn = h("button", "zta-mx-pbtn", pr.short + " \u203A", { type: "button", title: "Review " + pr.pillar });
        pBtn.addEventListener("click", function () { drillToReview({ pillar: pr.pillar }); });
        pCol.appendChild(pBtn);
        pCol.appendChild(h("span", "zta-mx-psub", pr.total + " items \u00B7 " + pr.populated_pct + "% pop"));
        row.appendChild(pCol);

        // Center: stacked status bar + validation bar directly underneath
        var bars = h("div", "zta-mx-bars");
        var sbar = h("div", "zta-sbar", "", { role: "group", "aria-label": pr.pillar + " implementation status" });
        var segOrder = [
          { key: "Fully Met", cls: "met", filter: "Fully Met" },
          { key: "Partially Met", cls: "part", filter: "Partially Met" },
          { key: "Planned", cls: "plan", filter: "Planned" },
          { key: "Not Implemented", cls: "not", filter: "Not Implemented" },
          { key: "Not Applicable", cls: "na", filter: "Not Applicable" },
          { key: "Unpopulated", cls: "blank", filter: "unpopulated" }
        ];
        segOrder.forEach(function (sg) {
          var cnt = pr.counts[sg.key] || 0;
          if (!cnt || !pr.total) return;
          var pct = (cnt * 100) / pr.total;
          var segBtn = h("button", "zta-seg " + sg.cls, pct >= 8.5 ? String(cnt) : "", {
            type: "button",
            title: pr.pillar + " \u00B7 " + sg.key + ": " + cnt + " (" + Math.round(pct) + "%) \u2014 click to review"
          });
          segBtn.style.width = pct.toFixed(2) + "%";
          segBtn.addEventListener("click", function () { drillToReview({ pillar: pr.pillar, status: sg.filter }); });
          sbar.appendChild(segBtn);
        });
        bars.appendChild(sbar);

        // Validation bar right underneath
        var vbar = h("div", "zta-vbar", "", { role: "group", "aria-label": pr.pillar + " validation coverage" });
        if (pr.total > 0) {
          var valPct = (pr.validated * 100) / pr.total;
          var gapPct = (pr.gap * 100) / pr.total;
          if (valPct > 0) {
            var vbVal = h("button", "zta-vbar-val", "", {
              type: "button",
              title: pr.pillar + " validated: " + pr.validated + "/" + pr.total + " (" + pr.validated_pct + "%)"
            });
            vbVal.style.width = valPct.toFixed(2) + "%";
            vbVal.addEventListener("click", function () { drillToReview({ pillar: pr.pillar, validation: "validated" }); });
            vbar.appendChild(vbVal);
          }
          if (gapPct > 0) {
            var vbGap = h("button", "zta-vbar-gap", "", {
              type: "button",
              title: pr.pillar + " awaiting validation: " + pr.gap + " populated outcomes"
            });
            vbGap.style.width = gapPct.toFixed(2) + "%";
            vbGap.addEventListener("click", function () { drillToReview({ pillar: pr.pillar, validation: "needs_validation" }); });
            vbar.appendChild(vbGap);
          }
        }
        bars.appendChild(vbar);
        row.appendChild(bars);

        // Right: validated % + gap "validate" link
        var rCol = h("div", "zta-mx-right");
        var vt = h("span", "zta-mx-valtxt");
        vt.appendChild(svgIcon("shield"));
        vt.appendChild(document.createTextNode(pr.validated_pct + "% (" + pr.validated + "/" + pr.total + ")"));
        rCol.appendChild(vt);
        if (pr.gap > 0) {
          var vl = h("button", "zta-val-link", "Validate " + pr.gap + " \u203A", {
            type: "button",
            title: "Open " + pr.gap + " outcomes awaiting validation in " + pr.pillar
          });
          vl.addEventListener("click", function () { drillToReview({ pillar: pr.pillar, validation: "needs_validation" }); });
          rCol.appendChild(vl);
        } else {
          rCol.appendChild(h("span", "zta-val-done", "All validated \u2713"));
        }
        row.appendChild(rCol);

        grid.appendChild(row);
      });
    }

    grid.appendChild(makeScaleRow("zta-mx-ftr", "Scale (%)", "Click to drill \u203A"));
    mxCard.appendChild(grid);
    frag.appendChild(mxCard);

    var foot = h("div", "zta-dash-foot");
    foot.appendChild(h("span", "", "Report DB \u00B7 MySQL \u00B7 Live store"));
    foot.appendChild(h("span", "", "\u2197 Select any metric, segment, or gap pill to review its outcomes"));
    frag.appendChild(foot);
    return frag;
  }

  // --- Screen 2: Weekly Pillar Review ---
  function renderReview(data) {
    var frag = document.createDocumentFragment();
    frag.appendChild(renderHeader(
      "Weekly pillar review",
      "Review expected outcomes, evidence, notes, and validator sign-off.",
      data
    ));

    var card = h("div", "zta-tbl-card");
    var pad = h("div", "zta-tbl-pad");

    // Pillar count tabs (All + 7 pillars)
    var pills = h("div", "zta-pillar-pills");
    var pCounts = {};
    data.items.forEach(function (it) { pCounts[it.pillar] = (pCounts[it.pillar] || 0) + 1; });

    function addPPill(label, val, cnt) {
      var b = h("button", "zta-ppill" + (STATE.review.pillar === val ? " active" : ""), "", { type: "button" });
      b.appendChild(document.createTextNode(label));
      b.appendChild(h("span", "n", cnt));
      b.addEventListener("click", function () {
        STATE.review.pillar = val;
        STATE.review.page = 1;
        writeUrlState(false);
        render();
      });
      pills.appendChild(b);
    }

    addPPill("All", "", data.items.length);
    (data.pillars || PILLARS_DEFAULT).forEach(function (p) {
      addPPill(p, p, pCounts[p] || 0);
    });
    pad.appendChild(pills);

    // Search + Clear filters
    var ftop = h("div", "zta-filter-top");
    var sbox = h("div", "zta-field zta-search-box");
    sbox.appendChild(h("label", "", "Search outcomes", { for: "zta-r-q" }));
    var sinp = h("input", "zta-input", "", {
      id: "zta-r-q",
      type: "search",
      placeholder: "Search outcome, activity, tool, or ID",
      value: STATE.review.q
    });
    sinp.addEventListener("input", function () {
      STATE.review.q = sinp.value;
      STATE.review.page = 1;
      writeUrlState(false);
      renderReviewRows(data);
    });
    sbox.appendChild(sinp);
    ftop.appendChild(sbox);

    var clr = h("button", "zta-link-btn", "Clear filters", { type: "button" });
    clr.addEventListener("click", function () {
      STATE.review = { pillar: "", q: "", status: "", level: "", validation: "", tech: "", owner: "", component: "", page: 1, pageSize: STATE.review.pageSize };
      writeUrlState(false);
      render();
    });
    ftop.appendChild(clr);
    pad.appendChild(ftop);

    // 6 Facets
    var facets = h("div", "zta-facets");
    facets.appendChild(buildSelect("zta-r-st", "Status", [
      { value: "", label: "Any status" },
      { value: "populated", label: "Populated (any status)" },
      { value: "Fully Met", label: "Fully Met" },
      { value: "Partially Met", label: "Partially Met" },
      { value: "Planned", label: "Planned" },
      { value: "Not Implemented", label: "Not Implemented" },
      { value: "Not Applicable", label: "Not Applicable" },
      { value: "unpopulated", label: "Unpopulated" }
    ], STATE.review.status, function (v) { STATE.review.status = v; STATE.review.page = 1; writeUrlState(false); render(); }));

    facets.appendChild(buildSelect("zta-r-lv", "Target level", [
      { value: "", label: "Any level" },
      { value: "Target", label: "Target" },
      { value: "Advanced", label: "Advanced" }
    ], STATE.review.level, function (v) { STATE.review.level = v; STATE.review.page = 1; writeUrlState(false); render(); }));

    facets.appendChild(buildSelect("zta-r-val", "Validation state", [
      { value: "", label: "Any state" },
      { value: "validated", label: "Validated" },
      { value: "needs_validation", label: "Populated - needs validation" },
      { value: "unpopulated", label: "Unpopulated" }
    ], STATE.review.validation, function (v) { STATE.review.validation = v; STATE.review.page = 1; writeUrlState(false); render(); }));

    var techOpts = [{ value: "", label: "Any technology" }].concat(data.facets.technologies.map(function (t) { return { value: t, label: t }; }));
    facets.appendChild(buildSelect("zta-r-tech", "Technology", techOpts, STATE.review.tech, function (v) {
      STATE.review.tech = v; STATE.review.page = 1; writeUrlState(false); render();
    }));

    var ownOpts = [{ value: "", label: "Any owner" }].concat(data.facets.owners.map(function (o) { return { value: o, label: o }; }));
    facets.appendChild(buildSelect("zta-r-own", "Service owner", ownOpts, STATE.review.owner, function (v) {
      STATE.review.owner = v; STATE.review.page = 1; writeUrlState(false); render();
    }));

    var compOpts = [{ value: "", label: "Any component" }].concat(data.components.map(function (c) { return { value: c, label: c }; }));
    facets.appendChild(buildSelect("zta-r-comp", "Component", compOpts, STATE.review.component, function (v) {
      STATE.review.component = v; STATE.review.page = 1; writeUrlState(false); render();
    }));
    pad.appendChild(facets);
    card.appendChild(pad);

    var dynHost = h("div", "", "", { id: "zta-review-host" });
    card.appendChild(dynHost);
    frag.appendChild(card);

    // Populate table rows synchronously right after mounting
    setTimeout(function () { renderReviewRows(data); }, 0);
    return frag;
  }

  function renderReviewRows(data) {
    var host = document.getElementById("zta-review-host");
    if (!host) return;
    host.textContent = "";

    var matched = filterItems(data.items, STATE.review);
    var nVal = 0, nNeed = 0, nUnp = 0;
    matched.forEach(function (it) {
      if (!it.status) nUnp++;
      else if (it.validated) nVal++;
      else nNeed++;
    });

    var sum = h("div", "zta-summary-bar");
    var stats = h("div", "zta-summary-stats");
    stats.appendChild(h("b", "", matched.length + " outcomes"));
    var vs = h("span", "val-stat");
    vs.appendChild(svgIcon("shield"));
    vs.appendChild(document.createTextNode(nVal + " validated"));
    stats.appendChild(vs);
    stats.appendChild(h("span", "", nNeed + " need validation"));
    stats.appendChild(h("span", "", nUnp + " unpopulated"));
    sum.appendChild(stats);

    var expBtns = h("div", "zta-pager-btns");
    expBtns.appendChild(h("a", "zta-btn sm", "Export CSV", { href: exportHref("csv", "filtered") }));
    expBtns.appendChild(h("a", "zta-btn sm", "Export XLSX", { href: exportHref("xlsx", "filtered") }));
    sum.appendChild(expBtns);
    host.appendChild(sum);

    var tbl = h("table", "zta-tbl review");
    var thead = h("thead");
    var hr = h("tr");
    [
      ["c-id", "Outcome"],
      ["c-act", "Operational activity"],
      ["c-st", "Status"],
      ["c-val", "Validation"],
      ["c-tech", "Technology / owner"]
    ].forEach(function (c) { hr.appendChild(h("th", c[0], c[1])); });
    thead.appendChild(hr);
    tbl.appendChild(thead);

    var totalPages = Math.max(1, Math.ceil(matched.length / STATE.review.pageSize));
    if (STATE.review.page > totalPages) STATE.review.page = totalPages;
    var start = (STATE.review.page - 1) * STATE.review.pageSize;
    var slice = matched.slice(start, start + STATE.review.pageSize);

    var tbody = h("tbody");
    if (slice.length === 0) {
      var er = h("tr");
      er.appendChild(h("td", "", "No outcomes match the current filters.", { colspan: "5" }));
      tbody.appendChild(er);
    } else {
      slice.forEach(function (it) {
        var tr = h("tr", "clickable" + (STATE.drawer.open && STATE.drawer.itemId === it.id ? " selected" : ""), "", {
          "data-item-id": String(it.id)
        });
        tr.addEventListener("click", function () { openDrawer(it.id, "details"); });

        var tdId = h("td", "c-id");
        var codeBtn = h("button", "zta-code-link", it.code + " \u203A", { type: "button" });
        codeBtn.addEventListener("click", function (ev) { ev.stopPropagation(); openDrawer(it.id, "details"); });
        tdId.appendChild(codeBtn);
        tdId.appendChild(h("span", "zta-sub", it.target_level));
        tr.appendChild(tdId);

        var tdAct = h("td", "c-act");
        tdAct.appendChild(h("div", "zta-act-title", it.operational_activity));
        tdAct.appendChild(h("span", "zta-sub", (it.capability ? it.capability + " \u00B7 " : "") + it.pillar));
        tr.appendChild(tdAct);

        var tdSt = h("td", "c-st");
        tdSt.appendChild(statusPill(it.status));
        if (it.target_date) tdSt.appendChild(h("span", "zta-sub", "Due " + it.target_date));
        tr.appendChild(tdSt);

        var tdVal = h("td", "c-val");
        tdVal.appendChild(validationBadge(it));
        if (it.validated && it.validated_by) tdVal.appendChild(h("span", "zta-sub", it.validated_by));
        tr.appendChild(tdVal);

        var tdTech = h("td", "c-tech");
        tdTech.appendChild(h("div", "", it.technology || "\u2014"));
        var own = ownerLabel(it);
        if (own) tdTech.appendChild(h("span", "zta-sub", own));
        tr.appendChild(tdTech);

        tbody.appendChild(tr);
      });
    }
    tbl.appendChild(tbody);
    host.appendChild(tbl);

    var pager = h("div", "zta-pager");
    var endIdx = Math.min(matched.length, start + slice.length);
    pager.appendChild(h("span", "", matched.length ? ((start + 1) + "\u2013" + endIdx + " of " + matched.length + " outcomes") : "0 outcomes"));
    var pbtns = h("div", "zta-pager-btns");
    var prev = h("button", "zta-btn sm", "\u2039 Previous", { type: "button" });
    prev.disabled = STATE.review.page <= 1;
    prev.addEventListener("click", function () { STATE.review.page--; renderReviewRows(data); });
    var next = h("button", "zta-btn sm", "Next \u203A", { type: "button" });
    next.disabled = STATE.review.page >= totalPages;
    next.addEventListener("click", function () { STATE.review.page++; renderReviewRows(data); });
    pbtns.appendChild(prev);
    pbtns.appendChild(next);
    pager.appendChild(pbtns);
    host.appendChild(pager);
  }

  // --- Screen 3A: Audit Log ---
  function renderAudit(data) {
    var frag = document.createDocumentFragment();
    frag.appendChild(renderHeader(
      "Audit log",
      "Immutable, append-only record of edits, notes, validation sign-offs, revocations, and imports.",
      data
    ));

    var card = h("div", "zta-tbl-card");
    var pad = h("div", "zta-tbl-pad");
    var facets = h("div", "zta-audit-facets");

    var uOpts = [{ value: "", label: "All users" }].concat((data.facets.audit_users || []).map(function (u) { return { value: u, label: u }; }));
    facets.appendChild(buildSelect("zta-a-u", "User", uOpts, STATE.audit.user, function (v) { STATE.audit.user = v; STATE.audit.page = 1; writeUrlState(false); render(); }));

    var pOpts = [{ value: "", label: "All pillars" }].concat((data.pillars || PILLARS_DEFAULT).map(function (p) { return { value: p, label: p }; }));
    facets.appendChild(buildSelect("zta-a-p", "Pillar", pOpts, STATE.audit.pillar, function (v) { STATE.audit.pillar = v; STATE.audit.page = 1; writeUrlState(false); render(); }));

    var actOpts = [
      { value: "", label: "All actions" },
      { value: "Edit", label: "Edit" },
      { value: "Note", label: "Note" },
      { value: "Validated", label: "Validated" },
      { value: "Validation revoked", label: "Validation revoked" },
      { value: "Validation reset by edit", label: "Validation reset by edit" },
      { value: "Import", label: "Import" }
    ];
    facets.appendChild(buildSelect("zta-a-act", "Action", actOpts, STATE.audit.action, function (v) { STATE.audit.action = v; STATE.audit.page = 1; writeUrlState(false); render(); }));

    var fFrom = h("div", "zta-field");
    fFrom.appendChild(h("label", "", "From", { for: "zta-a-from" }));
    var iFrom = h("input", "zta-input", "", { id: "zta-a-from", type: "date", value: STATE.audit.from });
    iFrom.addEventListener("change", function () { STATE.audit.from = iFrom.value; STATE.audit.page = 1; writeUrlState(false); render(); });
    fFrom.appendChild(iFrom);
    facets.appendChild(fFrom);

    var fTo = h("div", "zta-field");
    fTo.appendChild(h("label", "", "To", { for: "zta-a-to" }));
    var iTo = h("input", "zta-input", "", { id: "zta-a-to", type: "date", value: STATE.audit.to });
    iTo.addEventListener("change", function () { STATE.audit.to = iTo.value; STATE.audit.page = 1; writeUrlState(false); render(); });
    fTo.appendChild(iTo);
    facets.appendChild(fTo);

    pad.appendChild(facets);
    var clrRow = h("div", "zta-filter-top");
    clrRow.appendChild(h("span", ""));
    var clr = h("button", "zta-link-btn", "Clear filters", { type: "button" });
    clr.addEventListener("click", function () {
      STATE.audit = { user: "", pillar: "", action: "", from: "", to: "", page: 1, pageSize: STATE.audit.pageSize };
      writeUrlState(false); render();
    });
    clrRow.appendChild(clr);
    pad.appendChild(clrRow);
    card.appendChild(pad);

    var request = loadAuditPage();
    if (request.loading || request.error) {
      card.appendChild(h("p", request.error ? "zta-alert err" : "zta-alert", request.error || "Loading audit events…"));
      frag.appendChild(card);
      return frag;
    }
    var result = request.result;
    var slice = result.audit;
    var total = result.total;
    var sum = h("div", "zta-summary-bar");
    sum.appendChild(h("b", "", total + " events"));
    sum.appendChild(h("span", "zta-sub", "Newest first \u00B7 UTC \u00B7 Append-only"));
    card.appendChild(sum);

    var totalPages = Math.max(1, Math.ceil(total / STATE.audit.pageSize));
    var start = (result.page - 1) * STATE.audit.pageSize;

    var tbl = h("table", "zta-tbl audit");
    var thead = h("thead");
    var hr = h("tr");
    [
      ["c-time", "Time"],
      ["c-user", "Card identity"],
      ["c-item", "Outcome / pillar"],
      ["c-chg", "Field and change"],
      ["c-act", "Action"]
    ].forEach(function (c) { hr.appendChild(h("th", c[0], c[1])); });
    thead.appendChild(hr);
    tbl.appendChild(thead);

    var tbody = h("tbody");
    if (!slice.length) {
      var er = h("tr");
      er.appendChild(h("td", "", "No audit events match the current filters.", { colspan: "5" }));
      tbody.appendChild(er);
    } else {
      slice.forEach(function (ev) {
        var tr = h("tr");
        var dt = fmtDatePart(ev.created_at);
        var tdT = h("td", "c-time");
        tdT.appendChild(h("b", "", dt.d));
        tdT.appendChild(h("span", "zta-sub", dt.t));
        tr.appendChild(tdT);

        tr.appendChild(h("td", "c-user mono", ev.user_cn));

        var tdI = h("td", "c-item");
        if (ev.item_id) {
          var lb = h("button", "zta-code-link", (ev.item_code || ("#" + ev.item_id)) + " \u203A", { type: "button" });
          lb.addEventListener("click", function () { openDrawer(ev.item_id, "history"); });
          tdI.appendChild(lb);
        } else {
          tdI.appendChild(h("span", "mono", ev.item_code || "Workbook"));
        }
        if (ev.pillar) tdI.appendChild(h("span", "zta-sub", ev.pillar));
        tr.appendChild(tdI);

        var tdC = h("td", "c-chg");
        tdC.appendChild(h("b", "", ev.field_name || "change"));
        var diff = h("span", "zta-sub");
        diff.textContent = (ev.old_value ? ev.old_value : "\u2014") + " \u2192 " + (ev.new_value || "\u2014");
        tdC.appendChild(diff);
        tr.appendChild(tdC);

        var tdA = h("td", "c-act");
        if (ev.action === "Validated") {
          var vp = h("span", "zta-pill val-ok");
          vp.appendChild(svgIcon("shield"));
          vp.appendChild(document.createTextNode("Validated"));
          tdA.appendChild(vp);
        } else if (ev.action === "Validation revoked") {
          tdA.appendChild(h("span", "zta-pill val-rev", "Revoked"));
        } else {
          tdA.appendChild(h("span", "zta-pill act-tag", ev.action));
        }
        tr.appendChild(tdA);
        tbody.appendChild(tr);
      });
    }
    tbl.appendChild(tbody);
    card.appendChild(tbl);

    var pager = h("div", "zta-pager");
    pager.appendChild(h("span", "", total ? ((start + 1) + "\u2013" + (start + slice.length) + " of " + total + " events") : "0 events"));
    var pb = h("div", "zta-pager-btns");
    var prev = h("button", "zta-btn sm", "\u2039 Previous", { type: "button" });
    prev.disabled = STATE.audit.page <= 1;
    prev.addEventListener("click", function () { STATE.audit.page--; render(); });
    var next = h("button", "zta-btn sm", "Next \u203A", { type: "button" });
    next.disabled = STATE.audit.page >= totalPages;
    next.addEventListener("click", function () { STATE.audit.page++; render(); });
    pb.appendChild(prev); pb.appendChild(next);
    pager.appendChild(pb);
    card.appendChild(pager);

    frag.appendChild(card);
    return frag;
  }

  // --- Screen 3B: Technology & Owners ---
  function renderTech(data) {
    var frag = document.createDocumentFragment();
    frag.appendChild(renderHeader(
      "Technology & owners",
      "Track service ownership, dependent outcomes, and validation coverage per tool.",
      data
    ));

    var card = h("div", "zta-tbl-card");
    var pad = h("div", "zta-tbl-pad");
    var facets = h("div", "zta-tech-facets");

    var sbox = h("div", "zta-field");
    sbox.appendChild(h("label", "", "Search technology", { for: "zta-t-q" }));
    var sinp = h("input", "zta-input", "", { id: "zta-t-q", type: "search", placeholder: "Search tool, owner, or org", value: STATE.tech.q });
    sinp.addEventListener("input", function () {
      STATE.tech.q = sinp.value;
      STATE.tech.page = 1;
      writeUrlState(false);
      renderTechRows(data);
    });
    sbox.appendChild(sinp);
    facets.appendChild(sbox);

    var techOwners = [];
    var seenO = {};
    (data.technologies || []).forEach(function (t) {
      var k = t.service_owner + (t["org"] ? " · " + t["org"] : "");
      if (k && !seenO[k]) { seenO[k] = true; techOwners.push(k); }
    });
    techOwners.sort();
    facets.appendChild(buildSelect("zta-t-own", "Service owner", [{ value: "", label: "All owners" }].concat(techOwners.map(function (o) { return { value: o, label: o }; })), STATE.tech.owner, function (v) {
      STATE.tech.owner = v; STATE.tech.page = 1; writeUrlState(false); render();
    }));

    facets.appendChild(buildSelect("zta-t-p", "Pillar", [{ value: "", label: "All pillars" }].concat((data.pillars || PILLARS_DEFAULT).map(function (p) { return { value: p, label: p }; })), STATE.tech.pillar, function (v) {
      STATE.tech.pillar = v; STATE.tech.page = 1; writeUrlState(false); render();
    }));

    var clr = h("button", "zta-link-btn", "Clear filters", { type: "button" });
    clr.addEventListener("click", function () {
      STATE.tech = { q: "", owner: "", pillar: "", page: 1, pageSize: STATE.tech.pageSize };
      writeUrlState(false); render();
    });
    facets.appendChild(clr);
    pad.appendChild(facets);
    card.appendChild(pad);

    var host = h("div", "", "", { id: "zta-tech-host" });
    card.appendChild(host);
    frag.appendChild(card);

    setTimeout(function () { renderTechRows(data); }, 0);
    return frag;
  }

  function renderTechRows(data) {
    var host = document.getElementById("zta-tech-host");
    if (!host) return;
    host.textContent = "";

    var q = (STATE.tech.q || "").trim().toLowerCase();
    var all = data.technologies || [];
    var matched = all.filter(function (t) {
      if (STATE.tech.owner) {
        var o = t.service_owner + (t["org"] ? " · " + t["org"] : "");
        if (o !== STATE.tech.owner) return false;
      }
      if (STATE.tech.pillar) {
        var plist = (t.pillars_display || t.pillars_to_validate || []);
        if (plist.indexOf(STATE.tech.pillar) < 0) return false;
      }
      if (q) {
        var hay = [t.technology, t.service_owner, t["org"], t.key_capabilities, t.transition_note].join(" ").toLowerCase();
        if (hay.indexOf(q) < 0) return false;
      }
      return true;
    });

    var sum = h("div", "zta-summary-bar");
    sum.appendChild(h("b", "", matched.length + " of " + all.length + " tools"));
    var right = h("span", "zta-summary-stats");
    var vs = h("span", "val-stat");
    vs.appendChild(svgIcon("shield"));
    vs.appendChild(document.createTextNode("Validation is based on dependent outcomes"));
    right.appendChild(vs);
    sum.appendChild(right);
    host.appendChild(sum);

    var totalPages = Math.max(1, Math.ceil(matched.length / STATE.tech.pageSize));
    if (STATE.tech.page > totalPages) STATE.tech.page = totalPages;
    var start = (STATE.tech.page - 1) * STATE.tech.pageSize;
    var slice = matched.slice(start, start + STATE.tech.pageSize);

    var tbl = h("table", "zta-tbl tech");
    var thead = h("thead");
    var hr = h("tr");
    var showCapabilities = (data.missing_columns || []).indexOf("key_capabilities") < 0;
    var columns = [
      ["c-name", "Technology / transition note"],
      ["c-own", "Owner / org"],
      ["c-pil", "Pillars to validate"],
      ["c-dep", "Dependencies"],
      ["c-prog", "Validation progress"]
    ];
    if (showCapabilities) columns.splice(3, 0, ["c-caps", "Key Capabilities to Validate"]);
    columns.forEach(function (c) { hr.appendChild(h("th", c[0], c[1])); });
    thead.appendChild(hr);
    tbl.appendChild(thead);

    var tbody = h("tbody");
    if (!slice.length) {
      var er = h("tr");
      er.appendChild(h("td", "", "No technologies match the current filters.", { colspan: String(columns.length) }));
      tbody.appendChild(er);
    } else {
      var pShort = data.pillar_short || {};
      slice.forEach(function (t) {
        var tr = h("tr");

        var tdN = h("td", "c-name");
        var nb = h("button", "zta-code-link", t.technology + " \u203A", { type: "button" });
        nb.addEventListener("click", function () { drillToReview({ tech: t.technology, level: "", owner: "", component: "" }); });
        tdN.appendChild(nb);
        if (t.transition_note) tdN.appendChild(h("span", "zta-sub", t.transition_note));
        tr.appendChild(tdN);

        var tdO = h("td", "c-own");
        tdO.appendChild(h("div", "", t.service_owner || "\u2014"));
        if (t["org"]) tdO.appendChild(h("span", "zta-sub", t["org"]));
        tr.appendChild(tdO);

        var tdP = h("td", "c-pil");
        var plist = t.pillars_display || t.pillars_to_validate || [];
        if (plist.length) {
          var tl = h("div", "zta-tag-list");
          plist.forEach(function (p) { tl.appendChild(h("span", "zta-mini-tag", pShort[p] || p)); });
          tdP.appendChild(tl);
        } else {
          tdP.appendChild(h("span", "zta-sub", "None pending"));
        }
        tr.appendChild(tdP);
        if (showCapabilities) tr.appendChild(h("td", "c-caps", t.key_capabilities || "\u2014"));

        var tdD = h("td", "c-dep");
        var db = h("button", "zta-code-link", t.dependent_count + " outcomes \u2197", { type: "button" });
        db.addEventListener("click", function () { drillToReview({ tech: t.technology, level: "", owner: "", component: "" }); });
        tdD.appendChild(db);
        tr.appendChild(tdD);

        var tdPr = h("td", "c-prog");
        var ph = h("div", "zta-prog-head");
        ph.appendChild(h("span", "", t.validated_count + " / " + t.dependent_count));
        ph.appendChild(h("span", "pct", Math.round(t.validation_pct || 0) + "%"));
        tdPr.appendChild(ph);
        var trk = h("div", "zta-prog-trk");
        var fl = h("div", "zta-prog-fill");
        fl.style.width = Math.max(0, Math.min(100, t.validation_pct || 0)) + "%";
        trk.appendChild(fl);
        tdPr.appendChild(trk);
        tr.appendChild(tdPr);

        tbody.appendChild(tr);
      });
    }
    tbl.appendChild(tbody);
    host.appendChild(tbl);

    var pager = h("div", "zta-pager");
    pager.appendChild(h("span", "", matched.length ? ((start + 1) + "\u2013" + Math.min(matched.length, start + slice.length) + " of " + matched.length + " tools") : "0 tools"));
    var pb = h("div", "zta-pager-btns");
    var prev = h("button", "zta-btn sm", "\u2039 Previous", { type: "button" });
    prev.disabled = STATE.tech.page <= 1;
    prev.addEventListener("click", function () { STATE.tech.page--; renderTechRows(data); });
    var next = h("button", "zta-btn sm", "Next \u203A", { type: "button" });
    next.disabled = STATE.tech.page >= totalPages;
    next.addEventListener("click", function () { STATE.tech.page++; renderTechRows(data); });
    pb.appendChild(prev); pb.appendChild(next);
    pager.appendChild(pb);
    host.appendChild(pager);
  }

  // --- Detail Drawer (Codex Variant A) ---
  function renderDrawer(data) {
    var back = document.getElementById("zta-drw-back");
    if (!back) {
      back = h("div", "zta-drw-back", "", { id: "zta-drw-back" });
      back.addEventListener("click", function (ev) { if (ev.target === back) closeDrawer(); });
      document.body.appendChild(back);
    }
    if (!STATE.drawer.open) {
      back.hidden = true;
      back.textContent = "";
      return;
    }
    back.hidden = false;
    back.textContent = "";

    var drw = h("aside", "zta-drw", "", { role: "dialog", "aria-modal": "true", "aria-label": "Outcome details" });

    var item = (STATE.drawer.detail && STATE.drawer.detail.item)
      || (data.items || []).find(function (x) { return x.id === STATE.drawer.itemId; });
    var notes = (STATE.drawer.detail && STATE.drawer.detail.notes) || [];
    var history = (STATE.drawer.detail && STATE.drawer.detail.history) || [];

    // Header
    var top = h("div", "zta-drw-top");
    var trow = h("div", "zta-drw-title-row");
    var tl = h("div");
    tl.appendChild(h("div", "zta-drw-eyebrow", item ? (item.code + " \u00B7 " + item.pillar) : "Loading\u2026"));
    tl.appendChild(h("h2", "zta-drw-h2", item ? item.operational_activity : "Outcome"));
    trow.appendChild(tl);
    var xBtn = h("button", "zta-drw-x", "\u00D7", { type: "button", "aria-label": "Close drawer" });
    xBtn.addEventListener("click", closeDrawer);
    trow.appendChild(xBtn);
    top.appendChild(trow);

    if (item) {
      var badges = h("div", "zta-drw-badges");
      badges.appendChild(statusPill(item.status));
      badges.appendChild(validationBadge(item));
      if (item.target_date) badges.appendChild(h("span", "zta-mini-tag", "Due " + item.target_date));
      top.appendChild(badges);
    }

    var dtabs = h("div", "zta-drw-tabs");
    [
      { k: "details", lbl: "Details & notes" },
      { k: "history", lbl: "History (" + history.length + ")" }
    ].forEach(function (t) {
      var tb = h("button", "zta-tab" + (STATE.drawer.tab === t.k ? " active" : ""), t.lbl, { type: "button" });
      tb.addEventListener("click", function () {
        STATE.drawer.tab = t.k;
        writeUrlState(false);
        renderDrawer(data);
      });
      dtabs.appendChild(tb);
    });
    top.appendChild(dtabs);
    drw.appendChild(top);

    // Body
    var body = h("div", "zta-drw-body");
    if (!item) {
      body.appendChild(h("p", "zta-sub", "Outcome not found."));
    } else if (STATE.drawer.tab === "history") {
      if (!history.length) {
        body.appendChild(h("div", "zta-alert", "No audit history recorded for this outcome yet."));
      } else {
        var htbl = h("table", "zta-tbl audit");
        var hth = h("thead");
        var htr = h("tr");
        ["Time", "User", "Field", "Change", "Action"].forEach(function (c) { htr.appendChild(h("th", "", c)); });
        hth.appendChild(htr);
        htbl.appendChild(hth);
        var htb = h("tbody");
        history.forEach(function (ev) {
          var r = h("tr");
          r.appendChild(h("td", "", fmtUtc(ev.created_at)));
          r.appendChild(h("td", "mono", ev.user_cn));
          r.appendChild(h("td", "", ev.field_name));
          r.appendChild(h("td", "", (ev.old_value || "\u2014") + " \u2192 " + (ev.new_value || "\u2014")));
          r.appendChild(h("td", "", ev.action));
          htb.appendChild(r);
        });
        htbl.appendChild(htb);
        body.appendChild(htbl);
      }
    } else {
      // Prominent Validation Banner
      var vbox = h("div", "zta-val-box");
      var vh = h("div", "zta-val-box-h");
      var vtitle = h("div", "zta-val-box-title");
      vtitle.appendChild(svgIcon("shield"));
      var vtText = h("div");
      if (item.validated) {
        vtText.appendChild(h("b", "", "Validated by " + item.validated_by));
        vtText.appendChild(h("span", "", fmtUtc(item.validated_at) + (item.validation_note ? " \u00B7 " + item.validation_note : "")));
      } else {
        vtText.appendChild(h("b", "", "Validation"));
        vtText.appendChild(h("span", "", item.validation_state === "Needs re-validation"
          ? item.validation_state
          : (item.status ? "Needs validation \u00B7 Record evidence review as " + data.user
            : "Unpopulated \u00B7 Set an implementation status before validating")));
      }
      vtitle.appendChild(vtText);
      vh.appendChild(vtitle);
      vbox.appendChild(vh);

      var vctrls = h("div", "zta-val-controls");
      if (data.roles.can_validate) {
        if (!item.validated) {
          var vnFld = h("div", "zta-field");
          vnFld.appendChild(h("label", "", "Validation note", { for: "zta-val-note" }));
          var vnInp = h("input", "zta-input", "", { id: "zta-val-note", type: "text", placeholder: "Evidence reviewed, policy verified\u2026" });
          vnFld.appendChild(vnInp);
          vctrls.appendChild(vnFld);
          var vBtn = h("button", "zta-btn val", "", { type: "button" });
          vBtn.disabled = !item.status;
          vBtn.appendChild(svgIcon("shield"));
          vBtn.appendChild(document.createTextNode("Mark as validated"));
          vBtn.addEventListener("click", function () {
            apiPost("api/zta/items/" + item.id + "/validate", { note: vnInp.value }).then(function () {
              showToast("Marked " + item.code + " as validated.");
              return loadSnapshot().then(function () { openDrawer(item.id, "details", true); });
            }).catch(function (err) {
              STATE.drawer.msg = err.message; STATE.drawer.msgErr = true; renderDrawer(data);
            });
          });
          vctrls.appendChild(vBtn);
        } else {
          var revFld = h("div", "zta-field");
          revFld.appendChild(h("label", "", "Revocation reason (optional)", { for: "zta-rev-note" }));
          var revInp = h("input", "zta-input", "", { id: "zta-rev-note", type: "text", placeholder: "Why validation is being revoked\u2026" });
          revFld.appendChild(revInp);
          vctrls.appendChild(revFld);
          var rBtn = h("button", "zta-btn danger", "Revoke validation", { type: "button" });
          rBtn.addEventListener("click", function () {
            apiPost("api/zta/items/" + item.id + "/revoke", { reason: revInp.value }).then(function () {
              showToast("Revoked validation on " + item.code + ".");
              return loadSnapshot().then(function () { openDrawer(item.id, "details", true); });
            }).catch(function (err) {
              STATE.drawer.msg = err.message; STATE.drawer.msgErr = true; renderDrawer(data);
            });
          });
          vctrls.appendChild(rBtn);
        }
      } else {
        vctrls.appendChild(h("span", "zta-sub", "Validation sign-off and revocation require the Portal Approver role."));
      }
      vbox.appendChild(vctrls);
      body.appendChild(vbox);

      // Two-column form + Notes feed
      var cols = h("div", "zta-drw-cols");
      var form = h("div", "zta-drw-form");
      var canEdit = !!data.roles.can_edit;
      var formInputs = {};

      function addText(key, label, val, multi, readOnly) {
        var f = h("div", "zta-field");
        var id = "zta-f-" + key;
        f.appendChild(h("label", "", label, { for: id }));
        var inp = multi
          ? h("textarea", "zta-textarea", "", { id: id })
          : h("input", "zta-input", "", { id: id, type: "text" });
        inp.value = val || "";
        inp.disabled = !canEdit;
        inp.readOnly = !!readOnly;
        if (!readOnly) formInputs[key] = inp;
        f.appendChild(inp);
        return f;
      }

      form.appendChild(addText("capability", "Capability", item.capability, false, true));
      form.appendChild(addText("operational_activity", "Operational activity", item.operational_activity, false, true));
      form.appendChild(addText("expected_outcome", "Expected outcome", item.expected_outcome, true, true));
      form.appendChild(addText("technology", "Technology (comma-separated)", item.technology, false));
      form.appendChild(addText("documentation", "Documentation", item.documentation, true));

      if ("workbook_notes" in item) form.appendChild(addText("workbook_notes", "MJ Notes", item.workbook_notes, true));

      var r2 = h("div", "zta-form-row2");
      var stFld = h("div", "zta-field");
      stFld.appendChild(h("label", "", "Status", { for: "zta-f-status" }));
      var stSel = h("select", "zta-select", "", { id: "zta-f-status" });
      stSel.disabled = !canEdit;
      [
        ["", "Unpopulated"],
        ["Fully Met", "Fully Met"],
        ["Partially Met", "Partially Met"],
        ["Planned", "Planned"],
        ["Not Implemented", "Not Implemented"],
        ["Not Applicable", "Not Applicable"]
      ].forEach(function (pair) {
        var o = h("option", "", pair[1], { value: pair[0] });
        if ((item.status || "") === pair[0]) o.selected = true;
        stSel.appendChild(o);
      });
      formInputs.status = stSel;
      stFld.appendChild(stSel);
      r2.appendChild(stFld);
      r2.appendChild(addText("target_date", "Target date (e.g. Q2 FY27)", item.target_date, false));
      form.appendChild(r2);

      form.appendChild(addText("supporting_evidence", "Supporting evidence", item.supporting_evidence, false));

      var r3 = h("div", "zta-form-row2");
      r3.appendChild(addText("service_owner", "Service owner", item.service_owner, false));
      r3.appendChild(addText("service_org", "Organization", item.service_org, false));
      form.appendChild(r3);

      var r4 = h("div", "zta-form-row2");
      var lvFld = h("div", "zta-field");
      lvFld.appendChild(h("label", "", "Target level", { for: "zta-f-level" }));
      var lvSel = h("select", "zta-select", "", { id: "zta-f-level" });
      lvSel.disabled = !canEdit;
      ["Target", "Advanced"].forEach(function (lv) {
        var o = h("option", "", lv, { value: lv });
        if (item.target_level === lv) o.selected = true;
        lvSel.appendChild(o);
      });
      formInputs.target_level = lvSel;
      lvFld.appendChild(lvSel);
      r4.appendChild(lvFld);
      r4.appendChild(addText("owner_comment", "Owner comment", item.owner_comment, false));
      form.appendChild(r4);

      // Component tags checkboxes
      var cfld = h("div", "zta-field");
      cfld.appendChild(h("label", "", "Component tags"));
      var cgrid = h("div", "zta-comp-grid");
      var compChecks = [];
      (data.components || []).forEach(function (comp) {
        var lb = h("label", "zta-comp-chk");
        var cb = h("input", "", "", { type: "checkbox", value: comp });
        cb.checked = (item.components || []).indexOf(comp) >= 0;
        cb.disabled = !canEdit;
        compChecks.push(cb);
        lb.appendChild(cb);
        lb.appendChild(document.createTextNode(comp));
        cgrid.appendChild(lb);
      });
      (item.components || []).forEach(function (comp) {
        if (data.components.indexOf(comp) < 0) cgrid.appendChild(h("span", "zta-comp-chk", comp));
      });
      cfld.appendChild(cgrid);
      form.appendChild(cfld);
      cols.appendChild(form);

      // Right column: Notes feed + Latest change
      var nCard = h("div", "zta-notes-card");
      nCard.appendChild(h("h3", "", "Notes feed (" + notes.length + ")"));
      if (notes.length) {
        notes.forEach(function (n) {
          var ni = h("div", "zta-note-item");
          var nm = h("div", "zta-note-meta");
          nm.appendChild(h("span", "", n.user_cn));
          nm.appendChild(h("span", "ts", fmtUtc(n.created_at)));
          ni.appendChild(nm);
          ni.appendChild(h("div", "zta-note-text", n.note_text));
          nCard.appendChild(ni);
        });
      } else {
        nCard.appendChild(h("span", "zta-sub", "No notes yet."));
      }

      if (canEdit) {
        var addNF = h("div", "zta-field");
        addNF.appendChild(h("label", "", "Add to notes", { for: "zta-new-note" }));
        var nta = h("textarea", "zta-textarea", "", { id: "zta-new-note", placeholder: "Write a review note\u2026" });
        addNF.appendChild(nta);
        nCard.appendChild(addNF);
        var pBtn = h("button", "zta-btn sm", "Post note", { type: "button" });
        pBtn.addEventListener("click", function () {
          if (!nta.value.trim()) return;
          apiPost("api/zta/items/" + item.id + "/notes", { text: nta.value }).then(function () {
            showToast("Note added to " + item.code + ".");
            return loadSnapshot().then(function () { openDrawer(item.id, "details", true); });
          }).catch(function (err) {
            STATE.drawer.msg = err.message; STATE.drawer.msgErr = true; renderDrawer(data);
          });
        });
        nCard.appendChild(pBtn);
      } else {
        nCard.appendChild(h("span", "zta-sub", "Adding notes requires Edit access to the tracker."));
      }

      if (history.length) {
        var lc = history[0];
        var lbox = h("div", "zta-note-item");
        lbox.appendChild(h("h3", "", "Latest change"));
        lbox.appendChild(h("div", "zta-sub", fmtUtc(lc.created_at) + " \u00B7 " + lc.user_cn));
        lbox.appendChild(h("div", "zta-note-text", lc.field_name + ": " + (lc.old_value || "\u2014") + " \u2192 " + (lc.new_value || "\u2014")));
        var vhLink = h("button", "zta-link-btn", "\u2192 View history", { type: "button" });
        vhLink.addEventListener("click", function () { STATE.drawer.tab = "history"; renderDrawer(data); });
        lbox.appendChild(vhLink);
        nCard.appendChild(lbox);
      }
      cols.appendChild(nCard);
      body.appendChild(cols);

      var loadedInputs = {};
      Object.keys(formInputs).forEach(function (key) { loadedInputs[key] = formInputs[key].value; });
      var loadedComponents = item.components || [];
      var checkboxValues = compChecks.map(function (c) { return c.value; });
      drw._collectPatch = function () {
        var changes = {};
        var original = {};
        Object.keys(formInputs).forEach(function (key) {
          if (formInputs[key].value === loadedInputs[key]) return;
          changes[key] = formInputs[key].value;
          original[key] = item[key];
        });
        if (compChecks.some(function (c) { return c.checked !== (loadedComponents.indexOf(c.value) >= 0); })) {
          var selected = compChecks.filter(function (c) { return c.checked; }).map(function (c) { return c.value; });
          changes.components = loadedComponents.filter(function (c) { return checkboxValues.indexOf(c) < 0; }).concat(selected);
          original.components = loadedComponents;
        }
        return { changes: changes, original: original };
      };
    }

    drw.appendChild(body);

    // Footer
    var foot = h("div", "zta-drw-foot");
    var leftF = h("span", STATE.drawer.msg ? ("zta-drw-msg" + (STATE.drawer.msgErr ? " err" : "")) : "zta-sub",
      STATE.drawer.msg || "Report DB \u00B7 MySQL");
    foot.appendChild(leftF);

    var rightF = h("div", "zta-pager-btns");
    var cBtn = h("button", "zta-btn", "Close", { type: "button" });
    cBtn.addEventListener("click", closeDrawer);
    rightF.appendChild(cBtn);
    if (item && STATE.drawer.tab === "details" && data.roles.can_edit && !STATE.drawer.loading) {
      var sBtn = h("button", "zta-btn pri", "Save changes", { type: "button" });
      sBtn.addEventListener("click", function () {
        var patch = drw._collectPatch();
        if (!Object.keys(patch.changes).length) {
          showToast("No changes to save.");
          return;
        }
        sBtn.disabled = true;
        apiPost("api/zta/items/" + item.id, patch).then(function (res) {
          showToast(res.changed ? ("Saved " + res.changed + " change(s) to " + item.code + ".") : "No changes to save.");
          return loadSnapshot().then(function () { openDrawer(item.id, "details", true); });
        }).catch(function (err) {
          sBtn.disabled = false;
          leftF.textContent = err.message;
          leftF.className = "zta-drw-msg err";
        });
      });
      rightF.appendChild(sBtn);
    }
    foot.appendChild(rightF);
    drw.appendChild(foot);
    back.appendChild(drw);
  }

  // 1.157.0: what an applied import came to - "err" when no outcome was saved, "warn" when rows were left out
  function importResultLevel(res) {
    var outcomes = (res.new || 0) + (res.changed || 0) + (res.unchanged || 0);
    if (outcomes === 0) return "err";
    return (res.skipped_rows || 0) > 0 ? "warn" : "ok";
  }

  function importResultPanel(res) {
    var lvl = importResultLevel(res);
    var outcomes = (res.new || 0) + (res.changed || 0) + (res.unchanged || 0);
    var p = h("div", "zta-alert zta-result " + lvl, "", { role: "alert", "data-zta-result": lvl });
    p.appendChild(h("strong", "", (outcomes === 0 ? "Import applied, but 0 outcomes saved" : "Import applied with rows left out") +
      " - " + res.filename));
    var ul = h("ul", "zta-skip-list");
    ul.appendChild(h("li", "", "Outcomes: +" + (res.new || 0) + " new, ~" + (res.changed || 0) + " changed, " +
      (res.unchanged || 0) + " unchanged; tools: +" + (res.tech_new || 0) + " new, ~" + (res.tech_changed || 0) + " changed."));
    (res.sheets || []).forEach(function (sh) {
      ul.appendChild(h("li", "", sh.name + ": " + (sh.kind === "skipped" ? "not imported" :
        sh.new + " new, " + sh.changed + " changed, " + sh.unchanged + " unchanged") +
        (sh.skipped ? ", " + sh.skipped + " row(s) left out" : "") + " (" + sh.total_rows + " row(s) in the sheet)"));
    });
    (res.skip_lines || []).forEach(function (line) { ul.appendChild(h("li", "zta-skip-why", line)); });
    p.appendChild(ul);
    return p;
  }

  // --- Import Modal (.xlsx / .csv) ---
  // 1.157.0: ONE file input for the page, outside the modal (never rebuilt): a re-render of the modal while the browser's
  // file dialog is open can no longer drop the file chosen (a removed input loses its dialog), and its change listener
  // reads the import state when the file arrives, not the state of the render that made it
  var importInput = null;
  function importFileInput() {
    if (importInput) return importInput;
    var inp = h("input", "zta-imp-file", "", { id: "zta-imp-file", type: "file", accept: ".xlsx,.csv", "aria-label": "Workbook file" });
    inp.hidden = true;
    inp.addEventListener("change", function () {
      var modal = STATE.importModal;
      var file = inp.files && inp.files[0];
      inp.value = "";                          // the same file picked again is a change too
      if (!file || !modal.open || modal.applying) return;
      var requestId = ++importRequestId;
      function isCurrent() {
        return STATE.importModal === modal && modal.open && requestId === importRequestId;
      }
      function previewError(err) {
        if (!isCurrent()) return;
        modal.error = err.message || "Preview failed.";
        modal.loading = false;
        renderImportModal();
      }
      modal.filename = file.name;
      modal.b64 = "";
      modal.loading = true;
      modal.error = "";
      modal.preview = null;
      modal.result = null;
      renderImportModal();
      if (file.size > 10 * 1024 * 1024) {
        previewError(new Error("File exceeds 10 MB size limit."));
        return;
      }
      var rd = new FileReader();
      rd.onerror = function () { previewError(rd.error); };
      rd.onload = function () {
        if (!isCurrent()) return;
        var bytes = new Uint8Array(rd.result);
        var chunks = [];
        for (var i = 0; i < bytes.length; i += 8192) {
          chunks.push(String.fromCharCode.apply(null, bytes.subarray(i, i + 8192)));
        }
        var b64 = btoa(chunks.join(""));
        apiPost("api/zta/import/preview", { filename: file.name, content_b64: b64 }).then(function (prev) {
          if (!isCurrent()) return;
          modal.b64 = b64;
          modal.preview = prev;
          modal.loading = false;
          renderImportModal();
        }).catch(previewError);
      };
      rd.readAsArrayBuffer(file);
    });
    document.body.appendChild(inp);
    importInput = inp;
    return inp;
  }

  function renderImportModal() {
    try {
      renderImportModalInner();
    } catch (e) {
      // never a blank or silent dialog: say what broke, keep Close
      var back = document.getElementById("zta-imp-back");
      if (!back) return;
      back.hidden = false;
      back.textContent = "";
      var m = h("div", "zta-modal", "", { role: "dialog", "aria-modal": "true", "aria-label": "Import workbook" });
      var mb = h("div", "zta-modal-body");
      mb.appendChild(h("div", "zta-alert err", "The import dialog failed: " + (e && e.message ? e.message : String(e)) + " - reload the page and try again."));
      var mf = h("div", "zta-modal-foot");
      var cb = h("button", "zta-btn", "Close", { type: "button" });
      cb.addEventListener("click", function () { STATE.importModal.open = false; renderImportModal(); });
      mf.appendChild(cb);
      m.appendChild(mb);
      m.appendChild(mf);
      back.appendChild(m);
      if (window.console) console.error(e);
    }
  }

  function renderImportModalInner() {
    var back = document.getElementById("zta-imp-back");
    if (!back) {
      back = h("div", "zta-modal-back", "", { id: "zta-imp-back" });
      back.addEventListener("click", function (ev) {
        if (ev.target === back) { STATE.importModal.open = false; renderImportModal(); }
      });
      document.body.appendChild(back);
    }
    if (!STATE.importModal.open) {
      back.hidden = true;
      back.textContent = "";
      return;
    }
    back.hidden = false;
    back.textContent = "";

    var m = h("div", "zta-modal", "", { role: "dialog", "aria-modal": "true", "aria-label": "Import workbook" });
    var mh = h("div", "zta-modal-head");
    mh.appendChild(h("h2", "", "Import Zero Trust workbook (.xlsx / .csv)"));
    var xb = h("button", "zta-drw-x", "\u00D7", { type: "button", "aria-label": "Close import dialog" });
    xb.addEventListener("click", function () { STATE.importModal.open = false; renderImportModal(); });
    mh.appendChild(xb);
    m.appendChild(mh);

    var mb = h("div", "zta-modal-body");
    mb.appendChild(h("p", "zta-sub", "Matches outcomes by normalized Operational Activity + Expected Outcome. Import never overwrites validation sign-offs or notes."));

    var modal = STATE.importModal;
    var ff = h("div", "zta-field");
    var inp = importFileInput();
    var pick = h("button", "zta-btn", "Choose .xlsx or .csv file\u2026", { type: "button", id: "zta-imp-pick", "aria-controls": "zta-imp-file" });
    pick.disabled = !!modal.applying;
    pick.addEventListener("click", function () { inp.click(); });
    ff.appendChild(pick);
    ff.appendChild(h("span", "zta-imp-name", modal.filename || "No file chosen"));
    mb.appendChild(ff);

    if (STATE.importModal.loading) {
      mb.appendChild(h("div", "zta-alert", "Analyzing " + STATE.importModal.filename + "\u2026"));
    }
    if (STATE.importModal.error) {
      mb.appendChild(h("div", "zta-alert err", STATE.importModal.error));
    }
    if (modal.result) {
      mb.appendChild(importResultPanel(modal.result));
    }
    var prev = STATE.importModal.preview;
    if (prev) {
      var s = prev.summary || {};
      // 1.157.0: green only when outcomes will be saved and no row is left out
      var outcomes = (s.new || 0) + (s.changed || 0) + (s.unchanged || 0);
      var skippedRows = prev.skipped_rows || 0;
      var bannerCls = outcomes === 0 ? "err" : (skippedRows ? "warn" : "ok");
      mb.appendChild(h("div", "zta-alert " + bannerCls,
        (outcomes === 0 ? "0 outcomes would be saved from " : "Preview ready for ") + prev.filename + ": +" + (s.new || 0) +
        " new, ~" + (s.changed || 0) + " changed, " + (s.unchanged || 0) + " unchanged outcomes; +" + (s.tech_new || 0) +
        " new / ~" + (s.tech_changed || 0) + " changed tools." +
        (skippedRows ? " " + skippedRows + " row(s) left out - reasons below." : ""),
        { "data-zta-preview": bannerCls }));
      var notImported = (prev.sheets || []).filter(function (sh) { return sh.kind === "skipped"; });
      if (notImported.length || (prev.skip_top || []).length) {
        // every row error grouped by reason (count, up to 3 example values or rows), red, before Apply
        var sk = h("div", "zta-alert zta-skips err", "", { "data-zta-skips": "1" });
        if (notImported.length) {
          sk.appendChild(h("strong", "", "Not imported: " + notImported.map(function (sh) { return sh.name; }).join(", ")));
        }
        sk.appendChild(h("strong", "", "Rows left out (" + skippedRows + "), by reason, the most first:"));
        var ul = h("ul", "zta-skip-list");
        (prev.skip_top || []).forEach(function (line) { ul.appendChild(h("li", "", line)); });
        sk.appendChild(ul);
        mb.appendChild(sk);
      }

      var stbl = h("table", "zta-tbl");
      var sth = h("thead");
      var shr = h("tr");
      ["Sheet", "Kind", "New", "Changed", "Unchanged", "Errors"].forEach(function (c) { shr.appendChild(h("th", "", c)); });
      sth.appendChild(shr);
      stbl.appendChild(sth);
      var stb = h("tbody");
      (prev.sheets || []).forEach(function (sh) {
        var r = h("tr");
        r.appendChild(h("td", "", sh.name));
        r.appendChild(h("td", "", sh.kind));
        r.appendChild(h("td", "mono", String(sh.new_count)));
        r.appendChild(h("td", "mono", String(sh.changed_count)));
        r.appendChild(h("td", "mono", String(sh.unchanged_count)));
        r.appendChild(h("td", "mono" + (sh.error_count ? " zta-cell-err" : ""), String(sh.error_count)));
        if (sh.kind === "skipped") r.className = "zta-row-skipped";
        stb.appendChild(r);
      });
      stbl.appendChild(stb);
      mb.appendChild(stbl);

      var unm = [];
      var unmatchedCount = 0;
      var noField = [];
      (prev.sheets || []).forEach(function (sh) {
        if (sh.unmatched_columns && sh.unmatched_columns.length) {
          unmatchedCount += sh.unmatched_columns.length;
          unm.push(sh.name + ": " + sh.unmatched_columns.join(", "));
        }
        if (sh.no_field_columns && sh.no_field_columns.length) {
          noField.push(sh.name + ": " + sh.no_field_columns.join(", "));
        }
        if (sh.missing_columns && sh.missing_columns.length) {
          mb.appendChild(h("div", "zta-alert err", sh.name + " skipped. Missing required columns: " + sh.missing_columns.join(", ")));
        }
      });
      if (noField.length) {
        mb.appendChild(h("p", "zta-import-note", "Not imported: " + noField.join(" | ") + ". " + prev.column_warning));
      }
      if (unm.length) {
        mb.appendChild(h("div", "zta-alert warn", "Columns not imported (" + unmatchedCount + "): " + unm.join(" | ")));
      }
      if (prev.cut_count) {
        mb.appendChild(h("div", "zta-alert warn", "Cells shortened (" + prev.cut_count + "): " + prev.cut_examples.join("; ")));
      }
      if (prev.bad_statuses && prev.bad_statuses.length) {
        var btxt = prev.bad_statuses.slice(0, 8).map(function (b) {
          return b.sheet + " row " + b.row + ": '" + b.raw_status + "'";
        }).join("; ");
        mb.appendChild(h("div", "zta-alert err", "Invalid statuses (" + prev.bad_statuses.length + "): " + btxt));
      }
    }
    m.appendChild(mb);

    var mf = h("div", "zta-modal-foot");
    var cancelBtn = h("button", "zta-btn", modal.result ? "Close" : "Cancel", { type: "button" });
    cancelBtn.addEventListener("click", function () { STATE.importModal.open = false; renderImportModal(); });
    mf.appendChild(cancelBtn);
    var busy = !!(modal.loading || modal.applying);
    var nBad = prev ? (prev.bad_status_count || (prev.bad_statuses || []).length) : 0;
    var sPrev = prev ? (prev.summary || {}) : {};
    var anyRows = prev && ((sPrev.new || 0) + (sPrev.changed || 0) + (sPrev.unchanged || 0) + (sPrev.tech_new || 0) +
      (sPrev.tech_changed || 0) + (sPrev.tech_unchanged || 0)) > 0;
    // 1.157.0: Apply is off while rows have an invalid status - say so, and offer to apply without those rows (skip_invalid)
    if (prev && !prev.can_apply && !busy) {
      mf.appendChild(h("span", "zta-apply-why", "", { "data-zta-apply-why": nBad ? "status" : "empty" }));
      mf.lastChild.textContent = nBad
        ? "Apply import is off: " + nBad + " row(s) have an invalid status (listed above). Fix them in the workbook, or apply without them."
        : "Nothing to import from this file (see the reasons above).";
    }
    var applyBtn = h("button", "zta-btn pri", "Apply import", { type: "button" });
    applyBtn.disabled = !(prev && prev.revision && prev.can_apply && !busy);
    applyBtn.addEventListener("click", function () { doApply(false); });
    var skipBtn = null;
    if (prev && prev.revision && !prev.can_apply && nBad && anyRows && !busy) {
      skipBtn = h("button", "zta-btn warn", "Apply without the " + nBad + " invalid row(s)", { type: "button", "data-zta-apply-skip": "1" });
      skipBtn.addEventListener("click", function () { doApply(true); });
    }
    function doApply(skipInvalid) {
      modal.applying = true;
      renderImportModal();
      apiPost("api/zta/import/apply", { filename: modal.filename, content_b64: modal.b64, revision: prev.revision,
                                        skip_invalid: !!skipInvalid }).then(function (res) {
        modal.applying = false;
        // 1.157.0: nothing saved, or rows left out -> a red/amber panel that stays (the toast only when all went in)
        if (importResultLevel(res) !== "ok") {
          modal.result = res;
          modal.preview = null;
          renderImportModal();
        } else {
          modal.open = false;
          showToast("Imported " + res.filename + ": +" + res.new + " new, ~" + res.changed + " changed, " + res.unchanged + " unchanged.");
        }
        loadSnapshot();
      }).catch(function (err) {
        modal.error = err.message || "Apply failed.";
        modal.preview = null;
        modal.applying = false;
        renderImportModal();
      });
    }
    if (skipBtn) mf.appendChild(skipBtn);
    mf.appendChild(applyBtn);
    m.appendChild(mf);
    back.appendChild(m);
  }

  // --- Master render ---
  function render() {
    ROOT.textContent = "";
    if (STATE.error) {
      ROOT.appendChild(h("div", "zta-alert err", STATE.error));
      return;
    }
    if (!STATE.data) {
      ROOT.appendChild(h("p", "note", "Loading Zero Trust tracker\u2026"));
      return;
    }
    var data = STATE.data;
    ROOT.appendChild(renderTopBar(data));
    if (STATE.tab === "overview") ROOT.appendChild(renderOverview(data));
    else if (STATE.tab === "review") ROOT.appendChild(renderReview(data));
    else if (STATE.tab === "audit") ROOT.appendChild(renderAudit(data));
    else if (STATE.tab === "tech") ROOT.appendChild(renderTech(data));

    renderDrawer(data);
    renderImportModal();
  }

  document.addEventListener("click", function () {
    if (STATE.menuOpen) { STATE.menuOpen = false; render(); }
  });

  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape") {
      if (STATE.importModal.open) { STATE.importModal.open = false; renderImportModal(); }
      else if (STATE.drawer.open) closeDrawer();
      else if (STATE.menuOpen) { STATE.menuOpen = false; render(); }
    }
  });

  window.addEventListener("popstate", function () {
    readUrlState();
    render();
  });

  readUrlState();
  loadSnapshot();
})();
