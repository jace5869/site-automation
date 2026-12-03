/* 1.150.0: ANCC Operations (VI & NetApp) — Split (neon-A) & Grid (neon-C) layouts.
   Strict CSP: DOM APIs only (no innerHTML, no eval, no inline style attributes). */
(function () {
  "use strict";

  var root = document.getElementById("ancc-ops");
  if (!root) return;

  var SRC = root.getAttribute("data-src") || "/portal/api/ops";
  var ACTION_SRC = root.getAttribute("data-action-src") || "/portal/api/ops/action";
  var FEEDBACK_SRC = root.getAttribute("data-feedback-src") || "/portal/api/ops/feedback";
  var FEEDBACK_LIST = root.getAttribute("data-feedback-list") || "/portal/ops/feedback";
  var JOBS_API = root.getAttribute("data-jobs-api") || "/portal/api/jobs/";
  var TITLE = root.getAttribute("data-title") || "ANCC";
  var TEST = root.getAttribute("data-test") === "1";
  var QS = new URLSearchParams(location.search);
  var FREEZE = TEST && QS.get("freeze") === "1";
  var LAYOUT_KEY = "sa.ancc.ops.layout";
  var SVG_NS = "http://www.w3.org/2000/svg";
  var DONE_STATES = { successful: 1, failed: 1, error: 1, canceled: 1 };

  function sget(k) {
    try { return localStorage.getItem(k); } catch (e) { return null; }
  }
  function sset(k, v) {
    try { localStorage.setItem(k, v); } catch (e) { /* ignore */ }
  }
  function token() {
    var m = document.querySelector('meta[name="portal-token"]');
    return m ? (m.getAttribute("content") || "") : "";
  }
  function normLayout(v) {
    var s = String(v || "").trim().toLowerCase();
    return (s === "grid" || s === "split") ? s : "";
  }

  var initLayout = normLayout(QS.get("layout")) || normLayout(sget(LAYOUT_KEY)) || "split";

  var ST = {
    data: null,
    layout: initLayout,
    tv: QS.get("tv") === "1",
    slideIdx: 0,
    rotSec: 15,
    remSec: 15,
    paused: false,
    hoverPaused: false,
    stagePinned: false,
    tileFace: {},
    tileTick: {},
    tilePinned: {},
    selectedHosts: {},
    collapsedVc: {},
    collapsedCl: {},
    selectedDsId: "",
    tracedVolId: "",
    pendingMaint: "enter",
    seenP1: null,
    newP1Banner: null,
    activeJob: null,
    jobTimer: null,
    fbOpen: null, // { item_id, item_type, item_title, rating }
    fbSent: {},   // item_id -> rating
    toastTimer: null,
    durVal: "4h",
    reasonVal: ""
  };

  function el(tag, cls, kids, attrs) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (attrs) {
      var keys = Object.keys(attrs);
      for (var i = 0; i < keys.length; i++) {
        var v = attrs[keys[i]];
        if (v != null && v !== false) {
          n.setAttribute(keys[i], v === true ? "" : String(v));
        }
      }
    }
    appendKids(n, kids);
    return n;
  }
  function appendKids(parent, kids) {
    if (kids == null || kids === false) return;
    if (Array.isArray(kids)) {
      for (var i = 0; i < kids.length; i++) appendKids(parent, kids[i]);
    } else if (typeof kids === "string" || typeof kids === "number") {
      parent.appendChild(document.createTextNode(String(kids)));
    } else {
      parent.appendChild(kids);
    }
  }
  function svgEl(tag, attrs, kids) {
    var n = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      var keys = Object.keys(attrs);
      for (var i = 0; i < keys.length; i++) {
        if (attrs[keys[i]] != null) n.setAttribute(keys[i], String(attrs[keys[i]]));
      }
    }
    appendKids(n, kids);
    return n;
  }
  function clear(node) {
    while (node && node.firstChild) node.removeChild(node.firstChild);
  }

  function showToast(msg) {
    var t = document.getElementById("ops-toast");
    if (!t) return;
    t.textContent = msg;
    t.classList.add("show");
    clearTimeout(ST.toastTimer);
    ST.toastTimer = setTimeout(function () { t.classList.remove("show"); }, 3200);
  }

  function formatClock() {
    var tz = (ST.data && ST.data.zone) || "Europe/Berlin";
    try {
      var parts = new Intl.DateTimeFormat("en-GB", {
        timeZone: tz, hour: "2-digit", minute: "2-digit", second: "2-digit",
        hour12: false, timeZoneName: "short"
      }).formatToParts(new Date());
      var map = {};
      for (var i = 0; i < parts.length; i++) map[parts[i].type] = parts[i].value;
      var hh = map.hour === "24" ? "00" : (map.hour || "00");
      var z = map.timeZoneName || "UTC";
      if (z === "GMT+1" || z === "UTC+1") z = "CET";
      else if (z === "GMT+2" || z === "UTC+2") z = "CEST";
      return hh + ":" + (map.minute || "00") + ":" + (map.second || "00") + " " + z;
    } catch (e) {
      return new Date().toISOString().slice(11, 19) + " UTC";
    }
  }

  function allHostRecs() {
    var out = [];
    if (!ST.data) return out;
    (ST.data.vcenters || []).forEach(function (vc) {
      (vc.clusters || []).forEach(function (cl) {
        (cl.hosts || []).forEach(function (h) {
          out.push({ vc: vc, cl: cl, h: h });
        });
      });
    });
    return out;
  }
  function findHostRec(id) {
    var list = allHostRecs();
    for (var i = 0; i < list.length; i++) {
      if (list[i].h.id === id) return list[i];
    }
    return null;
  }
  function selectedIds() {
    return Object.keys(ST.selectedHosts).filter(function (k) { return !!ST.selectedHosts[k]; });
  }
  function canRun() {
    return !!(ST.data && ST.data.me && ST.data.me.actions_enabled && ST.data.me.can_run);
  }
  function canFeedback() {
    return !!(ST.data && ST.data.me && ST.data.me.can_feedback);
  }
  function isAdmin() {
    return !!(ST.data && ST.data.me && ST.data.me.is_admin);
  }

  /* SVG Radial Arc Gauge with Warn / Crit Limit Marks */
  function buildGauge(val, max, warn, crit, unit, label, isMaint, isDown) {
    var hasVal = typeof val === "number" && isFinite(val);
    var pct = (isDown || !hasVal) ? 0 : Math.max(0, Math.min(1, val / max));
    var wPct = Math.max(0, Math.min(1, warn / max));
    var cPct = Math.max(0, Math.min(1, crit / max));
    var r = 34, cx = 44, cy = 44, startAng = -210, span = 240;
    function pt(f, rad) {
      var a = (startAng + span * f) * Math.PI / 180;
      return [cx + rad * Math.cos(a), cy + rad * Math.sin(a)];
    }
    function arc(f1, f2) {
      var p1 = pt(f1, r), p2 = pt(f2, r);
      var lg = (span * (f2 - f1)) > 180 ? 1 : 0;
      return "M " + p1[0].toFixed(1) + " " + p1[1].toFixed(1) + " A " + r + " " + r + " 0 " + lg + " 1 " + p2[0].toFixed(1) + " " + p2[1].toFixed(1);
    }
    var col = "var(--ops-g-ok)";
    if (isMaint || isDown || !hasVal) col = "#94a3b8";
    else if (val >= crit) col = "var(--ops-g-crit)";
    else if (val >= warn) col = "var(--ops-g-warn)";

    var wi = pt(wPct, r - 6), wo = pt(wPct, r + 5);
    var ci = pt(cPct, r - 6), co = pt(cPct, r + 5);
    var txt = isDown ? "DOWN" : (!hasVal ? "—" : (unit === "ms" ? val.toFixed(1) : Math.round(val) + unit));
    var txtFill = isDown ? "var(--ops-crit)" : (isMaint ? "var(--ops-unk)" : "var(--ops-ink)");
    var limTxt = unit === "ms" ? ("ms · " + warn + "/" + crit) : ("lim " + warn + "/" + crit + "%");

    var kids = [
      svgEl("path", { d: arc(0, 1), fill: "none", stroke: "var(--ops-g-track)", "stroke-width": "7.5", "stroke-linecap": "round" })
    ];
    if (pct > 0.005) {
      kids.push(svgEl("path", { d: arc(0, pct), fill: "none", stroke: col, "stroke-width": "7.5", "stroke-linecap": "round" }));
    }
    kids.push(
      svgEl("line", { x1: wi[0].toFixed(1), y1: wi[1].toFixed(1), x2: wo[0].toFixed(1), y2: wo[1].toFixed(1), stroke: "#995200", "stroke-width": "2.1" }),
      svgEl("line", { x1: ci[0].toFixed(1), y1: ci[1].toFixed(1), x2: co[0].toFixed(1), y2: co[1].toFixed(1), stroke: "#c0262d", "stroke-width": "2.3" }),
      svgEl("text", { x: "44", y: "45", "text-anchor": "middle", "font-weight": "800", "font-size": isDown ? "12" : "15", fill: txtFill }, txt),
      svgEl("text", { x: "44", y: "59", "text-anchor": "middle", "font-weight": "600", "font-size": "8.5", fill: "var(--ops-muted)" }, limTxt)
    );
    return el("div", "ops-gbox", [
      svgEl("svg", { viewBox: "0 0 88 68", role: "img", "aria-label": label + " " + txt }, kids),
      el("span", "ops-glbl", label)
    ]);
  }

  function buildSpark(arr, stroke, label) {
    var data = (Array.isArray(arr) && arr.length >= 2) ? arr : [0, 0];
    var pts = [];
    for (var i = 0; i < data.length; i++) {
      var x = (i / (data.length - 1)) * 100;
      var v = Math.min(100, Math.max(0, Number(data[i]) || 0));
      var y = 16 - (v / 100) * 14;
      pts.push(x.toFixed(1) + "," + y.toFixed(1));
    }
    return el("div", "ops-spark-box", [
      svgEl("svg", { viewBox: "0 0 100 18", preserveAspectRatio: "none", "aria-label": label + " 24h trend" }, [
        svgEl("polyline", { fill: "none", stroke: stroke, "stroke-width": "1.9", points: pts.join(" ") })
      ]),
      el("div", "ops-spark-lbl", label + " 24h")
    ]);
  }

  function buildMeter(pct, warn, crit, sev) {
    var m = el("div", "ops-meter");
    var fill = el("div", "ops-meter-fill " + (sev === "crit" ? "crit" : (sev === "warn" ? "warn" : "")));
    var p = typeof pct === "number" && isFinite(pct) ? Math.max(0, Math.min(100, pct)) : 0;
    fill.style.width = p + "%";
    var wm = el("div", "ops-meter-mark");
    wm.style.left = Math.max(0, Math.min(100, warn)) + "%";
    var cm = el("div", "ops-meter-mark");
    cm.style.left = Math.max(0, Math.min(100, crit)) + "%";
    m.appendChild(fill);
    m.appendChild(wm);
    m.appendChild(cm);
    return m;
  }

  /* Feedback Bar (per tile & per alert) */
  function buildFeedbackControls(itemId, itemType, itemTitle, lightBg) {
    if (!canFeedback()) return null;
    var sentRating = ST.fbSent[itemId] || "";
    var isOpen = ST.fbOpen && ST.fbOpen.item_id === itemId;
    var bar = el("div", "ops-fb-bar" + (lightBg ? " light-bg" : ""), null, { "data-fb-bar": itemId });
    var ratings = [["useful", "Useful"], ["wrong", "Wrong"], ["noisy", "Noisy"]];
    for (var i = 0; i < ratings.length; i++) {
      (function (rk, rlbl) {
        var active = (isOpen && ST.fbOpen.rating === rk) || (!isOpen && sentRating === rk);
        var b = el("button", "ops-fb-btn", rlbl, {
          type: "button",
          "aria-pressed": active ? "true" : "false",
          title: "Mark " + itemTitle + " as " + rlbl.toLowerCase(),
          "data-fb-pick": rk
        });
        b.addEventListener("click", function (ev) {
          ev.stopPropagation();
          ST.fbOpen = { item_id: itemId, item_type: itemType, item_title: itemTitle, rating: rk };
          renderAll();
        });
        bar.appendChild(b);
      })(ratings[i][0], ratings[i][1]);
    }
    if (!isOpen) return bar;

    var inp = el("input", "", null, {
      type: "text",
      placeholder: "Optional comment (" + ST.fbOpen.rating + ")…",
      maxlength: "500",
      "aria-label": "Feedback comment for " + itemTitle
    });
    var sendBtn = el("button", "ops-btn pri sm", "Send", { type: "button" });
    var cancelBtn = el("button", "ops-btn sm", "Cancel", { type: "button" });
    sendBtn.addEventListener("click", function (ev) {
      ev.stopPropagation();
      submitFeedback(itemId, itemType, itemTitle, ST.fbOpen.rating, inp.value.trim());
    });
    cancelBtn.addEventListener("click", function (ev) {
      ev.stopPropagation();
      ST.fbOpen = null;
      renderAll();
    });
    inp.addEventListener("click", function (ev) { ev.stopPropagation(); });
    inp.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter") {
        ev.preventDefault();
        submitFeedback(itemId, itemType, itemTitle, ST.fbOpen.rating, inp.value.trim());
      } else if (ev.key === "Escape") {
        ST.fbOpen = null;
        renderAll();
      }
    });
    var pop = el("div", "ops-fb-pop" + (lightBg ? " light-bg" : ""), [inp, sendBtn, cancelBtn]);
    pop.addEventListener("click", function (ev) { ev.stopPropagation(); });
    return el("div", "", [bar, pop]);
  }

  function submitFeedback(itemId, itemType, itemTitle, rating, comment) {
    fetch(FEEDBACK_SRC, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        "X-Portal-Token": token()
      },
      body: JSON.stringify({
        item_id: itemId,
        item_type: itemType,
        item_title: itemTitle,
        rating: rating,
        comment: comment,
        layout: ST.layout
      })
    }).then(function (r) {
      return (window.portalResponseJson || function (x) { return x.json(); })(r).then(function (d) { return { ok: r.ok, d: d }; });
    }).then(function (res) {
      if (res.ok) {
        ST.fbSent[itemId] = rating;
        ST.fbOpen = null;
        renderAll();
        showToast("Feedback saved (" + rating + ") for " + itemTitle);
      } else {
        showToast((res.d && res.d.error) || "Could not save feedback");
      }
    }).catch(function (err) {
      showToast(err.status ? err.message : "Feedback failed: portal not reachable");
    });
  }

  /* Share to Teams (reuses window.SAWallShare) */
  function openTeamsShare(opts) {
    var modalBg = document.getElementById("ops-teams-modal");
    var bodyEl = document.getElementById("ops-teams-body");
    if (!modalBg || !bodyEl) return;
    clear(bodyEl);
    var sh = typeof window !== "undefined" ? window.SAWallShare : null;
    var vms = opts.vms || [];
    var nowMs = ST.data && ST.data.now ? ST.data.now * 1000 : Date.now();
    var nodes = vms.map(function (v) {
      return {
        name: v.name + " [" + v.pri + " · " + v.svc + "]",
        status: /down|unreachable|lost|stuck/i.test(v.power || "") ? "down" : "up",
        since: opts.since || null
      };
    });
    var vmSummary = vms.length
      ? (vms.length + " VMs (" + vms.filter(function (v) { return v.pri === "P1"; }).length + " P1): " +
         vms.slice(0, 6).map(function (v) { return "[" + v.pri + "] " + v.short + " (" + v.svc + " - " + v.power + ")"; }).join("; ") +
         (vms.length > 6 ? " +" + (vms.length - 6) + " more" : ""))
      : "No running VMs impacted";

    var payload = {
      sev: opts.sev || "crit",
      area: "ANCC Operations",
      title: opts.title || "VI / NetApp Incident",
      obj: opts.target + " · " + vmSummary,
      since: opts.sinceText || (ST.data && ST.data.as_of) || "Active",
      age: opts.downtime || "Active",
      nodeDowntime: opts.downtime || "",
      nodes: nodes,
      now: nowMs,
      site: opts.site || (ST.data && ST.data.enclave) || "",
      src: "ANCC Operations (vCenter / NetApp / SolarWinds)",
      asof: (ST.data && ST.data.as_of) || "",
      check: opts.check || "Check vSphere Client & NetApp System Manager",
      link: location.href
    };
    if (sh && typeof sh.open === "function") {
      sh.open(bodyEl, payload, function () { modalBg.classList.remove("show"); });
    } else {
      bodyEl.appendChild(el("pre", "ops-mono", payload.title + "\n" + payload.obj + "\nDowntime: " + payload.age));
    }
    modalBg.classList.add("show");
  }

  /* Maintenance Mode Confirmation Dialog */
  function openMaintModal(mode) {
    var ids = selectedIds();
    if (!ids.length) {
      showToast("Select hosts or click a cluster first");
      return;
    }
    ST.pendingMaint = mode;
    var recs = ids.map(findHostRec).filter(Boolean);
    var isEnter = mode === "enter";
    var hasVsan = recs.some(function (r) { return r.cl.vsan; });
    var bg = document.getElementById("ops-maint-modal");
    var titleEl = document.getElementById("ops-maint-title");
    var bd = document.getElementById("ops-maint-body");
    if (!bg || !bd) return;
    clear(bd);
    titleEl.textContent = isEnter ? "◆ Enter Maintenance Mode — Confirm vMotion Plan" : "✓ Exit Maintenance Mode — Confirm Return";

    bd.appendChild(el("div", "ops-safety-box", isEnter
      ? "✓ Never powers off VMs — live vMotion only. Task pauses/aborts safely if any VM cannot migrate cleanly."
      : "✓ Never powers off VMs — hosts exit planned maintenance and rejoin DRS load balancing automatically."));
    bd.appendChild(el("div", "ops-vsan-box", hasVsan
      ? "▲ vSAN Cluster Detected: Uses Ensure Accessibility by default. Verify FTT=1 slack and zero active resyncs before entering maintenance."
      : "● Storage Note: Selected hosts use FC/NFS datastores (vSAN clusters default to Ensure Accessibility)."));

    var vmsToMove = [];
    recs.forEach(function (r) {
      (r.h.vms || []).forEach(function (v) {
        vmsToMove.push({ host: r.h.short, vm: v });
      });
    });

    bd.appendChild(el("div", "", [
      el("strong", "", (isEnter ? "Entering maintenance on " : "Exiting maintenance on ") + recs.length + " host(s): "),
      el("span", "ops-mono", recs.map(function (r) { return r.h.short; }).join(", ")),
      isEnter ? el("span", "", " · " + vmsToMove.length + " VM(s) to live-vMotion") : null
    ]));

    var vmList = el("div", "ops-vm-list");
    if (isEnter) {
      if (vmsToMove.length) {
        vmsToMove.forEach(function (item) {
          var v = item.vm;
          vmList.appendChild(el("div", "ops-vm-row " + v.pri.toLowerCase(), [
            el("div", "", [el("strong", "ops-mono", v.name), " · " + v.svc + " ", el("span", "ops-mono", "(from " + item.host + ")")]),
            el("div", "ops-badges", [
              el("span", "ops-chip " + (v.pri === "P1" ? "crit" : (v.pri === "P2" ? "warn" : "maint")), v.pri),
              el("span", "ops-chip info", "→ Live vMotion")
            ])
          ]));
        });
      } else {
        vmList.appendChild(el("div", "ops-vm-row", "0 VMs to migrate — selected hosts are already evacuated."));
      }
    } else {
      vmList.appendChild(el("div", "ops-vm-row", "Selected hosts will exit grey planned maintenance state and re-enable normal monitoring."));
    }
    bd.appendChild(vmList);

    var reasonInput = el("input", "ops-modal-input", null, {
      type: "text",
      id: "ops-maint-reason",
      value: ST.reasonVal || "Planned ESXi maintenance window",
      placeholder: "Ticket / Reason…"
    });
    if (isEnter) {
      bd.appendChild(el("label", "", [
        el("div", "ops-sec-lbl", "Maintenance Ticket / Reason"),
        reasonInput
      ]));
    }

    var tmplName = (ST.data && ST.data.me && ST.data.me.templates && ST.data.me.templates.maint) || "VMware - host maintenance mode";
    bd.appendChild(el("div", "ops-host-sub ops-mono", "AAP Job Template: " + tmplName + " · dry_run: false"));

    var cancelBtn = el("button", "ops-btn sm", "Cancel", { type: "button" });
    cancelBtn.addEventListener("click", function () { bg.classList.remove("show"); });
    var confirmBtn = el("button", "ops-btn pri sm", (isEnter ? "Confirm Enter Maintenance (" : "Confirm Exit Maintenance (") + recs.length + ")", { type: "button", id: "ops-btn-confirm-maint" });
    confirmBtn.addEventListener("click", function () {
      bg.classList.remove("show");
      launchAction(isEnter ? "enter_maintenance" : "exit_maintenance", recs.map(function (r) { return r.h.name; }), "", reasonInput.value.trim());
    });
    bd.appendChild(el("div", "ops-tools", [cancelBtn, confirmBtn]));
    bg.classList.add("show");
  }

  /* Launch AAP Job Template via POST /portal/api/ops/action */
  function launchAction(action, hosts, duration, reason) {
    if (!hosts.length) {
      showToast("Select at least one host first");
      return;
    }
    showToast("Launching AAP job for " + hosts.length + " host(s)…");
    fetch(ACTION_SRC, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        "X-Portal-Token": token()
      },
      body: JSON.stringify({
        hosts: hosts,
        action: action,
        duration: duration || "",
        reason: reason || ""
      })
    }).then(function (r) {
      return (window.portalResponseJson || function (x) { return x.json(); })(r).then(function (d) { return { ok: r.ok, code: r.status, d: d }; });
    }).then(function (res) {
      if (!res.ok) {
        showToast((res.d && res.d.error) || ("Action refused (HTTP " + res.code + ")"));
        return;
      }
      ST.selectedHosts = {};
      ST.activeJob = {
        job: res.d.job,
        status: res.d.status || "pending",
        template: res.d.template,
        action: res.d.action,
        hosts: res.d.hosts || hosts,
        job_url: res.d.job_url,
        aap_url: res.d.aap_url || "",
        warning: res.d.warning || ""
      };
      renderAll();
      showToast("Started AAP Job #" + res.d.job + " (" + res.d.template + ")");
      pollActiveJob();
    }).catch(function (err) {
      showToast(err.status ? err.message : "Could not launch AAP job — portal unreachable");
    });
  }

  function pollActiveJob() {
    clearTimeout(ST.jobTimer);
    if (!ST.activeJob || !ST.activeJob.job || FREEZE) return;
    if (DONE_STATES[String(ST.activeJob.status || "").toLowerCase()]) return;
    ST.jobTimer = setTimeout(function () {
      if (!ST.activeJob || !ST.activeJob.job) return;
      fetch(JOBS_API + encodeURIComponent(ST.activeJob.job), { credentials: "same-origin" })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) {
          if (d && d.status && ST.activeJob) {
            ST.activeJob.status = d.status;
            renderAll();
          }
          if (ST.activeJob && !DONE_STATES[String(ST.activeJob.status || "").toLowerCase()]) {
            pollActiveJob();
          }
        }).catch(function () { /* retry quietly */ });
    }, 5000);
  }

  /* Render Active Job Banner */
  function buildJobBanner() {
    if (!ST.activeJob) return null;
    var j = ST.activeJob;
    var st = String(j.status || "pending").toLowerCase();
    var cls = "ops-job-banner" + (st === "successful" ? " st-ok" : (st === "failed" || st === "error" || st === "canceled" ? " st-bad" : ""));
    var chipCls = st === "successful" ? "ok" : (st === "failed" || st === "error" ? "crit" : "info");
    var dismiss = el("button", "ops-btn sm", "✕ Dismiss", { type: "button" });
    dismiss.addEventListener("click", function () { ST.activeJob = null; clearTimeout(ST.jobTimer); renderAll(); });
    return el("div", cls, [
      el("div", "ops-job-meta", [
        el("span", "ops-chip " + chipCls, "AAP Job #" + j.job + " · " + st.toUpperCase()),
        el("strong", "", j.template),
        el("span", "ops-mono", j.action + " (" + (j.hosts || []).length + " host" + ((j.hosts || []).length === 1 ? "" : "s") + ")"),
        j.warning ? el("span", "ops-chip warn", j.warning) : null
      ]),
      el("div", "ops-tools", [
        j.job_url ? el("a", "ops-btn pri sm", "View Job #" + j.job + " →", { href: j.job_url }) : null,
        j.aap_url ? el("a", "ops-btn sm", "Open in AAP", { href: j.aap_url, target: "_blank", rel: "noopener noreferrer" }) : null,
        dismiss
      ])
    ], { role: "status", "aria-live": "polite" });
  }

  /* Render Command Bar */
  function buildCommandBar() {
    var d = ST.data;
    var feeds = (d && d.feeds) || [];
    var anyStale = !feeds.length || feeds.some(function (f) { return f.fresh !== "ok" || f.state !== "ok"; });
    var freshLbl = !feeds.length ? "Feeds not read" : (anyStale ? "Feeds stale / partial" : "Live · " + (feeds[0].age_text || "current"));

    var btnSplit = el("button", "", "Split", {
      type: "button",
      "aria-pressed": ST.layout === "split" ? "true" : "false",
      "data-layout-pick": "split",
      title: "Split layout: Metro live tiles + Priority rail + rotating stage"
    });
    var btnGrid = el("button", "", "Grid", {
      type: "button",
      "aria-pressed": ST.layout === "grid" ? "true" : "false",
      "data-layout-pick": "grid",
      title: "Grid layout: Priority strip + live tiles + unified VI & NetApp grid"
    });
    btnSplit.addEventListener("click", function () { setLayout("split"); });
    btnGrid.addEventListener("click", function () { setLayout("grid"); });

    var tvBtn = el("button", "ops-btn sm", ST.tv ? "■ Exit TV Mode" : "■ TV Mode", {
      type: "button",
      id: "ops-btn-tv",
      "aria-pressed": ST.tv ? "true" : "false",
      title: "Toggle full-bleed TV wall mode (scales 1080p / 2K / 4K)"
    });
    tvBtn.addEventListener("click", function () {
      ST.tv = !ST.tv;
      document.documentElement.classList.toggle("ops-tv-mode", ST.tv);
      renderAll();
      showToast(ST.tv ? "TV Wall Mode ON — scales 1080p / 2K / 4K" : "TV Wall Mode OFF");
    });

    var pauseTilesBtn = null;
    if (ST.layout === "grid") {
      pauseTilesBtn = el("button", "ops-btn sm", ST.paused ? "▶ Resume Tiles" : "⏸ Pause Tiles", {
        type: "button",
        "aria-pressed": ST.paused ? "true" : "false"
      });
      pauseTilesBtn.addEventListener("click", function () {
        ST.paused = !ST.paused;
        renderAll();
      });
    }

    var adminFbLink = isAdmin() ? el("a", "ops-btn sm ops-hide-tv", "Feedback list", {
      href: FEEDBACK_LIST,
      title: "View submitted operations tile/alert feedback (Admin)"
    }) : null;

    var tools = el("div", "ops-tools", [
      el("span", "ops-chip " + (anyStale ? "warn" : "ok"), freshLbl),
      canRun() ? null : el("span", "ops-chip maint", d.me && d.me.actions_enabled
        ? "Read-only (no Run role)" : "Actions off (portal_ops_actions)"),
      el("div", "ops-seg ops-hide-tv", [btnSplit, btnGrid], { role: "group", "aria-label": "Operations layout" }),
      pauseTilesBtn,
      adminFbLink,
      tvBtn,
      el("span", "ops-clock", formatClock(), { id: "ops-clock" })
    ]);

    return el("header", "ops-cmdbar", [
      el("div", "ops-brand", [
        el("span", "ops-mark", TITLE.slice(0, 2).toUpperCase(), { "aria-hidden": "true" }),
        el("div", "ops-brand-txt", [
          el("h1", "", TITLE + " Operations"),
          el("div", "ops-brand-sub", "VI (vCenter / ESXi) & NetApp · " + (ST.layout === "split" ? "Split View" : "Command Grid") + (d && d.enclave ? " · " + d.enclave : ""))
        ])
      ]),
      tools
    ]);
  }

  function setLayout(mode) {
    if (mode !== "split" && mode !== "grid") return;
    ST.layout = mode;
    sset(LAYOUT_KEY, mode);
    root.setAttribute("data-layout", mode);
    renderAll();
  }

  /* Render New P1 Live Jump Banner */
  function buildP1Banner() {
    if (!ST.newP1Banner) return null;
    var a = ST.newP1Banner;
    var dismiss = el("button", "ops-btn sm", "Dismiss", { type: "button" });
    dismiss.addEventListener("click", function () { ST.newP1Banner = null; renderAll(); });
    return el("div", "ops-p1-banner", [
      el("span", "", [
        "● NEW P1 ALERT — " + a.title + " · " + a.desc + " ",
        a.ad_impact ? el("span", "ops-chip ad-tag", "AD IMPACT") : null
      ]),
      el("div", "ops-tools", [dismiss])
    ], { role: "alert" });
  }

  /* Render Metro Live Tiles */
  function buildMetroTiles(mode) {
    var list = (ST.data && ST.data.tiles && ST.data.tiles[mode]) || [];
    var wrapCls = mode === "split" ? "ops-metro-strip" : "ops-metro-row";
    var sec = el("section", wrapCls, null, { "aria-label": "Live operational Metro tiles" });
    list.forEach(function (t, ti) {
      if (ST.tileFace[t.id] == null) ST.tileFace[t.id] = 0;
      if (ST.tileTick[t.id] == null) ST.tileTick[t.id] = (ti * 2) % 7;
      var faces = t.faces || [];
      var idx = faces.length ? (ST.tileFace[t.id] % faces.length) : 0;
      var pinned = !!ST.tilePinned[t.id];

      var pinBtn = el("button", "ops-tile-btn", pinned ? "◆ PINNED" : "◇ Pin", {
        type: "button",
        "aria-pressed": pinned ? "true" : "false",
        "data-pin-tile": t.id,
        title: pinned ? "Unpin tile to resume live rotation" : "Pin tile to stop live flip"
      });
      pinBtn.addEventListener("click", function (ev) {
        ev.stopPropagation();
        ST.tilePinned[t.id] = !ST.tilePinned[t.id];
        renderAll();
        showToast(ST.tilePinned[t.id] ? ("Pinned " + t.label) : ("Unpinned " + t.label));
      });

      var nextBtn = null;
      if (faces.length > 1) {
        nextBtn = el("button", "ops-tile-btn", "›", { type: "button", title: "Next face", "aria-label": "Next face on " + t.label });
        nextBtn.addEventListener("click", function (ev) {
          ev.stopPropagation();
          ST.tileFace[t.id] = (idx + 1) % faces.length;
          ST.tileTick[t.id] = 0;
          renderAll();
        });
      }

      var bodyKids = faces.map(function (f, fi) {
        var dots = el("span", "ops-dots");
        for (var di = 0; di < faces.length; di++) {
          dots.appendChild(el("i", di === fi ? "on" : ""));
        }
        return el("div", "ops-face" + (fi === idx ? " active" : ""), [
          el("div", "", [
            el("div", "ops-big", f.big),
            el("div", "ops-sub", f.sub)
          ]),
          el("div", "ops-foot", [
            el("span", "", f.foot || ""),
            dots
          ])
        ]);
      });

      var prog = el("div", "ops-prog", null, { id: "ops-prog-" + t.id });
      prog.style.width = (pinned ? 100 : Math.round((ST.tileTick[t.id] / 6) * 100)) + "%";

      var fbNode = buildFeedbackControls(t.id, "tile", t.label, false);

      var card = el("article", "ops-tile " + (t.color || "t-blue") + (t.pulse ? " pulse-tile" : "") + (pinned ? " is-pinned" : ""), [
        el("div", "ops-tile-hd", [
          el("span", "", t.label),
          el("span", "ops-tile-ctrls", [nextBtn, pinBtn])
        ]),
        el("div", "ops-tile-body", bodyKids),
        fbNode,
        prog
      ], { "data-tile-id": t.id });

      card.addEventListener("click", function () {
        var curFace = faces[idx];
        if (curFace && curFace.ds_id) {
          ST.selectedDsId = curFace.ds_id;
        }
        if (ST.layout === "split" && typeof t.slide === "number") {
          setSlide(t.slide);
        } else {
          renderAll();
        }
      });
      sec.appendChild(card);
    });
    return sec;
  }

  /* Alert Card Builders (Strictly P1 Loud -> P2 Amber -> P3 Muted Collapsed) */
  function buildP1Card(a) {
    var shareBtn = null;
    if (a.share_host || a.share_ds) {
      shareBtn = el("button", "ops-btn sm", "↗ Share to Teams", { type: "button" });
      shareBtn.addEventListener("click", function () {
        if (a.share_host) shareHostById(a.share_host);
        else if (a.share_ds) shareDsById(a.share_ds);
      });
    }
    return el("article", "ops-alert-p1", [
      el("div", "ops-p1-top", [
        el("span", "ops-p1-badge", [el("span", "ops-p1-dot"), "P1 CRITICAL"]),
        el("span", "ops-mono", a.age || "Active")
      ]),
      el("div", "ops-p1-title", a.title),
      el("div", "ops-p1-desc", a.desc),
      el("div", "ops-p1-meta", [
        a.ad_impact ? el("span", "ops-chip ad-tag", "AD IMPACT" + (a.ad_dc ? " · " + a.ad_dc.split(".")[0] : "")) : null,
        shareBtn
      ]),
      buildFeedbackControls(a.id, "alert", a.title, false)
    ], { "data-alert-id": a.id, "data-pri": "P1" });
  }

  function buildP2Card(a) {
    return el("article", "ops-alert-p2", [
      el("div", "ops-p2-top", [
        el("span", "ops-chip warn", "P2"),
        el("span", "ops-mono", a.age || "Active")
      ]),
      el("div", "ops-p2-title", a.title),
      el("div", "ops-p2-desc", a.desc),
      buildFeedbackControls(a.id, "alert", a.title, true)
    ], { "data-alert-id": a.id, "data-pri": "P2" });
  }

  function buildP3Drawer(p3List) {
    var rows = p3List.length
      ? p3List.map(function (a) {
          return el("div", "ops-p3-row", [
            el("div", "", [el("strong", "", a.title), " — " + a.desc]),
            buildFeedbackControls(a.id, "alert", a.title, true)
          ]);
        })
      : [el("div", "ops-p3-row", "No P3 advisory or planned maintenance items.")];

    return el("details", "ops-p3-drawer", [
      el("summary", "", [
        el("span", "", "▸ P3 — Advisory & Planned Watches (" + p3List.length + ")"),
        el("span", "", "Collapsed")
      ]),
      el("div", "ops-p3-list", rows)
    ]);
  }

  function buildPriorityRail() {
    var al = (ST.data && ST.data.alerts) || { p1: [], p2: [], p3: [] };
    var bd = el("div", "ops-panel-bd");
    bd.appendChild(el("div", "ops-prio-hd p1", [el("span", "", "P1 — IMMEDIATE ACTION"), el("span", "", al.p1.length + " LOUD")]));
    if (al.p1.length) {
      al.p1.forEach(function (a) { bd.appendChild(buildP1Card(a)); });
    } else {
      bd.appendChild(el("div", "ops-chip ok", "✓ 0 P1 critical alerts"));
    }
    bd.appendChild(el("div", "ops-prio-hd p2", [el("span", "", "P2 — WARNINGS & DEGRADED"), el("span", "", al.p2.length + " CALMER")]));
    if (al.p2.length) {
      al.p2.forEach(function (a) { bd.appendChild(buildP2Card(a)); });
    } else {
      bd.appendChild(el("div", "ops-chip ok", "✓ 0 P2 warnings"));
    }
    bd.appendChild(buildP3Drawer(al.p3));

    return el("aside", "ops-panel", [
      el("div", "ops-panel-hd", [
        el("h2", "", "● Priority Alerts"),
        el("div", "ops-badges", [
          el("span", "ops-chip crit", "P1: " + al.p1.length),
          el("span", "ops-chip warn", "P2: " + al.p2.length),
          el("span", "ops-chip maint", "P3: " + al.p3.length)
        ])
      ]),
      bd
    ], { "aria-label": "Priority alerts" });
  }

  function buildPriorityStrip() {
    var al = (ST.data && ST.data.alerts) || { p1: [], p2: [], p3: [] };
    var band = el("section", "ops-prio-band", null, { "aria-label": "Priority alerts", id: "ops-prio-band" });
    if (al.p1.length) {
      var s1 = el("div", "ops-p1-strip");
      al.p1.forEach(function (a) { s1.appendChild(buildP1Card(a)); });
      band.appendChild(s1);
    } else {
      band.appendChild(el("div", "ops-chip ok", "✓ 0 P1 critical alerts across VI & NetApp"));
    }
    if (al.p2.length) {
      var s2 = el("div", "ops-p2-strip");
      al.p2.forEach(function (a) { s2.appendChild(buildP2Card(a)); });
      band.appendChild(s2);
    }
    band.appendChild(buildP3Drawer(al.p3));
    return band;
  }

  /* Share helpers */
  function shareHostById(hid) {
    var rec = findHostRec(hid);
    if (!rec) return;
    var h = rec.h;
    openTeamsShare({
      sev: h.state === "down" ? "crit" : "warn",
      title: "ESXi Host: " + h.name + " (" + rec.cl.name + ")",
      target: h.name,
      site: h.site,
      downtime: h.down_age || (h.state === "maint" ? "Planned maintenance" : "Live alert"),
      since: h.down_since,
      vms: h.vms || [],
      check: "vSphere Client (" + rec.vc.name + ") › " + rec.cl.name + " › " + h.short
    });
  }
  function shareDsById(dsId) {
    var list = (ST.data && ST.data.datastores) || [];
    var ds = null;
    for (var i = 0; i < list.length; i++) {
      if (list[i].id === dsId) { ds = list[i]; break; }
    }
    if (!ds) return;
    openTeamsShare({
      sev: ds.sev === "crit" ? "crit" : "warn",
      title: "Datastore: " + ds.name + " (" + ds.vol_name + ")",
      target: ds.name + " (" + ds.cap_text + ")",
      downtime: ds.accessible === false ? "Inaccessible" : ("Capacity " + (ds.used_pct != null ? ds.used_pct + "%" : "alert")),
      vms: ds.vms || [],
      check: "vSphere Client (" + ds.vc + ") › Storage › " + ds.name
    });
  }

  /* Render VI Fleet (vCenters -> Clusters -> Per-Host Gauges; NO cluster resource bars) */
  function buildVcHealthStrip() {
    var vcs = (ST.data && ST.data.vcenters) || [];
    var bar = el("div", "ops-vc-health");
    vcs.forEach(function (vc) {
      bar.appendChild(el("div", "ops-vc-hcard", [
        el("div", "", [
          el("div", "ops-mono", el("strong", "", vc.name)),
          el("div", "ops-host-sub", vc.site + " · " + vc.svc_note)
        ]),
        el("div", "ops-badges", [
          el("span", "ops-chip " + vc.cert_state, vc.cert_days != null ? ("CERT: " + vc.cert_days + "d left") : "CERT: Not read"),
          el("span", "ops-chip " + vc.svc_state, "SVC: " + vc.svc_health)
        ])
      ]));
    });
    return bar;
  }

  function buildHostCard(vc, cl, h) {
    var isMaint = h.state === "maint";
    var isDown = h.state === "down";
    var isSel = !!ST.selectedHosts[h.id];
    var cls = "ops-host-card" + (isMaint ? " st-maint" : (isDown ? " st-down" : (h.state === "warn" ? " st-warn" : (h.state === "unknown" ? " st-unknown" : "")))) + (isSel ? " selected" : "");
    var stBadge = isMaint
      ? el("span", "ops-chip maint", "IN MAINT · PLANNED")
      : isDown
        ? el("span", "ops-chip crit", "DOWN" + (h.down_age ? " · " + h.down_age : ""))
        : h.state === "warn"
          ? el("span", "ops-chip warn", "WARNING")
          : h.state === "unknown"
            ? el("span", "ops-chip unknown", "NOT READ")
            : el("span", "ops-chip ok", "HEALTHY");

    var chk = null;
    if (canRun()) {
      chk = el("input", "ops-host-chk", null, {
        type: "checkbox",
        "aria-label": "Select " + h.name,
        checked: isSel ? "checked" : false
      });
      chk.checked = isSel;
      chk.addEventListener("change", function () {
        ST.selectedHosts[h.id] = chk.checked;
        renderAll();
      });
    }

    var lim = h.limits || { cpu: [80, 92], mem: [85, 95], lat: [15, 25] };
    var badges = el("div", "ops-badges");
    if (isMaint) {
      badges.appendChild(el("span", "ops-chip maint", "MAINT: " + h.maint_reason + " (0 alarms)"));
    }
    if (h.ad_impact) {
      badges.appendChild(el("span", "ops-chip ad-tag", "AD IMPACT" + (h.ad_dc ? " · " + h.ad_dc.split(".")[0] : "")));
    }
    if (!isMaint && h.snaps && h.snaps.count > 0) {
      badges.appendChild(el("span", "ops-chip " + h.snaps.sev, "SNAP: " + h.snaps.count + " · " + h.snaps.oldest_days + "d / " + h.snaps.size_gb + " GB"));
    }
    if (h.unmanaged) {
      var u = h.unmanaged;
      badges.appendChild(el("span", "ops-chip " + (u.flagged ? "warn" : "info"), "⏸ Unmanaged: " + u.left_text + (u.flagged ? " · >" + (ST.data.unmanage_flag_hours || 8) + "h FLAG" : "")));
    }

    var shareBtn = el("button", "ops-btn sm", "↗ Share to Teams", { type: "button" });
    shareBtn.addEventListener("click", function () { shareHostById(h.id); });

    var subParts = [h.ip || null, h.vm_count + " VMs", h.net_gbps != null ? (h.net_gbps + " Gbps") : null].filter(Boolean).join(" · ");

    return el("article", cls, [
      el("div", "ops-host-top", [
        el("div", "ops-host-id", [
          chk,
          el("div", "", [
            el("div", "ops-host-name", h.short),
            el("div", "ops-host-sub ops-mono", subParts)
          ])
        ]),
        stBadge
      ]),
      el("div", "ops-gauges", [
        buildGauge(h.cpu, 100, lim.cpu[0], lim.cpu[1], "%", "CPU", isMaint, isDown),
        buildGauge(h.mem, 100, lim.mem[0], lim.mem[1], "%", "MEM", isMaint, isDown),
        buildGauge(h.lat, 30, lim.lat[0], lim.lat[1], "ms", "LATENCY", isMaint, isDown)
      ]),
      el("div", "ops-spark-row", [
        buildSpark(h.cpu_24h, isMaint ? "#94a3b8" : "var(--ops-accent)", "CPU"),
        buildSpark(h.mem_24h, isMaint ? "#94a3b8" : "var(--ops-spark)", "MEM")
      ]),
      badges,
      el("div", "ops-host-foot", [
        el("span", "", isMaint ? "Maintenance (Planned)" : ("SW: " + h.sw_status)),
        shareBtn
      ])
    ], { "data-host-id": h.id });
  }

  function buildViFleet() {
    var vcs = (ST.data && ST.data.vcenters) || [];
    var wrap = el("div", "ops-prio-band");
    if (!vcs.length) {
      wrap.appendChild(el("div", "ops-st-card", "No vCenter inventory read yet. Configure portal_wall_vcenter / VMware vCenter credential."));
      return wrap;
    }
    var runAllowed = canRun();
    vcs.forEach(function (vc) {
      var vCol = !!ST.collapsedVc[vc.id];
      var vcHostIds = [];
      (vc.clusters || []).forEach(function (c) { (c.hosts || []).forEach(function (h) { vcHostIds.push(h.id); }); });
      var vcSel = vcHostIds.filter(function (id) { return !!ST.selectedHosts[id]; }).length;
      var vcAll = vcHostIds.length > 0 && vcSel === vcHostIds.length;

      var colBtn = el("button", "ops-coll-btn", vCol ? "▸" : "▾", {
        type: "button",
        "aria-label": (vCol ? "Expand " : "Collapse ") + vc.name,
        "aria-expanded": vCol ? "false" : "true"
      });
      colBtn.addEventListener("click", function () {
        ST.collapsedVc[vc.id] = !ST.collapsedVc[vc.id];
        renderAll();
      });

      var vcTitleNode;
      if (runAllowed) {
        vcTitleNode = el("button", "ops-sel-zone" + (vcAll ? " all-sel" : ""), [
          el("strong", "ops-mono", vc.name),
          el("span", "ops-chip info", vc.site),
          el("span", "ops-chip " + (vcSel ? "info" : ""), (vcAll ? "☑ All " : "☐ ") + vcSel + "/" + vcHostIds.length + " sel")
        ], { type: "button", title: "Click vCenter to select all its hosts" });
        vcTitleNode.addEventListener("click", function () {
          vcHostIds.forEach(function (id) { ST.selectedHosts[id] = !vcAll; });
          renderAll();
          showToast((vcAll ? "Unselected " : "Selected ") + vcHostIds.length + " host(s) in " + vc.short);
        });
      } else {
        vcTitleNode = el("div", "ops-badges", [
          el("strong", "ops-mono", vc.name),
          el("span", "ops-chip info", vc.site)
        ]);
      }

      var vcBd = el("div", "ops-vc-bd" + (vCol ? " collapsed" : ""));
      (vc.clusters || []).forEach(function (cl) {
        var cCol = !!ST.collapsedCl[cl.id];
        var cIds = (cl.hosts || []).map(function (h) { return h.id; });
        var cSel = cIds.filter(function (id) { return !!ST.selectedHosts[id]; }).length;
        var cAll = cIds.length > 0 && cSel === cIds.length;

        var cColBtn = el("button", "ops-coll-btn", cCol ? "▸" : "▾", {
          type: "button",
          "aria-label": (cCol ? "Expand " : "Collapse ") + cl.name,
          "aria-expanded": cCol ? "false" : "true"
        });
        cColBtn.addEventListener("click", function () {
          ST.collapsedCl[cl.id] = !ST.collapsedCl[cl.id];
          renderAll();
        });

        var clTitleNode;
        if (runAllowed) {
          clTitleNode = el("button", "ops-sel-zone" + (cAll ? " all-sel" : ""), [
            el("strong", "ops-mono", cl.name),
            cl.datacenter ? el("span", "ops-chip", cl.datacenter) : null,
            el("span", "ops-chip", cl.vsan ? "vSAN" : "FC/NFS"),
            el("span", "ops-chip " + (cSel ? "info" : ""), (cAll ? "☑ " : "☐ ") + cSel + "/" + cIds.length + " hosts")
          ], { type: "button", title: "Click cluster to select all its hosts" });
          clTitleNode.addEventListener("click", function () {
            cIds.forEach(function (id) { ST.selectedHosts[id] = !cAll; });
            renderAll();
            showToast((cAll ? "Unselected " : "Selected ") + cIds.length + " host(s) in " + cl.name);
          });
        } else {
          clTitleNode = el("div", "ops-badges", [
            el("strong", "ops-mono", cl.name),
            cl.datacenter ? el("span", "ops-chip", cl.datacenter) : null,
            el("span", "ops-chip", cl.vsan ? "vSAN" : "FC/NFS"),
            el("span", "ops-chip", cIds.length + " hosts")
          ]);
        }

        var hostGrid = el("div", "ops-cl-bd" + (cCol ? " collapsed" : ""));
        (cl.hosts || []).forEach(function (h) {
          hostGrid.appendChild(buildHostCard(vc, cl, h));
        });

        vcBd.appendChild(el("div", "ops-cl-block", [
          el("div", "ops-cl-hd", [
            el("div", "ops-badges", [cColBtn, clTitleNode]),
            runAllowed ? el("span", "ops-click-hint ops-hide-tv", "Click cluster to select all (" + cIds.length + ")") : null
          ]),
          hostGrid
        ]));
      });

      wrap.appendChild(el("div", "ops-vc-block", [
        el("div", "ops-vc-hd", [
          el("div", "ops-badges", [
            colBtn,
            vcTitleNode,
            el("span", "ops-chip " + vc.cert_state, vc.cert_days != null ? ("Cert " + vc.cert_days + "d") : "Cert ?"),
            el("span", "ops-chip " + vc.svc_state, vc.svc_health)
          ])
        ]),
        vcBd
      ]));
    });
    return wrap;
  }

  /* Render Blast Box ("What Breaks") */
  function buildBlastBox(ds) {
    if (!ds) {
      return el("div", "ops-st-card", "No datastore selected or available.");
    }
    var shareBtn = el("button", "ops-btn pri sm", "↗ Share Datastore to Teams", { type: "button" });
    shareBtn.addEventListener("click", function () { shareDsById(ds.id); });

    var vmList = el("div", "ops-vm-list");
    var vms = ds.vms || [];
    if (!vms.length) {
      vmList.appendChild(el("div", "ops-vm-row", "No workload VMs recorded on this datastore."));
    } else {
      vms.forEach(function (v) {
        var bad = /down|unreachable|lost|stuck/i.test(v.power || "");
        vmList.appendChild(el("div", "ops-vm-row " + v.pri.toLowerCase(), [
          el("div", "", [el("strong", "ops-mono", v.name), " · " + v.svc]),
          el("div", "ops-badges", [
            v.ad_dc ? el("span", "ops-chip ad-tag", "AD IMPACT") : null,
            el("span", "ops-chip " + (v.pri === "P1" ? "crit" : (v.pri === "P2" ? "warn" : "maint")), v.pri),
            el("span", "ops-chip " + (bad ? "crit" : "ok"), v.power),
            el("span", "ops-chip ops-mono", v.host)
          ])
        ]));
      });
    }
    return el("div", "ops-blast", [
      el("div", "ops-host-top", [
        el("div", "", [
          el("strong", "", [ '▲ "What Breaks" — ', el("span", "ops-mono", ds.name) ]),
          el("div", "ops-host-sub", [
            "Lineage: ", el("span", "ops-mono", ds.vol_name), " → ", el("span", "ops-mono", ds.name),
            " → ", el("strong", "", vms.length + " VMs")
          ])
        ]),
        shareBtn
      ]),
      vmList
    ]);
  }

  /* NetApp Section (used in Split Slide 1 and Grid Companion) */
  function buildNetAppContent(compact) {
    var na = (ST.data && ST.data.netapp) || { aggregates: [], volumes: [], snapmirror: [] };
    var dss = (ST.data && ST.data.datastores) || [];
    var bd = el("div", "ops-panel-bd");

    bd.appendChild(el("div", "ops-sec-lbl", "Aggregates Near Capacity (Warn / Crit Limits Marked)"));
    var agWrap = el("div", compact ? "ops-prio-band" : "ops-grid-3");
    if (!na.aggregates.length) {
      agWrap.appendChild(el("div", "ops-st-card", na.why || "No NetApp aggregates read."));
    } else {
      na.aggregates.slice(0, compact ? 4 : 12).forEach(function (a) {
        agWrap.appendChild(el("div", "ops-st-card", [
          el("div", "ops-host-top", [
            el("strong", "ops-mono", a.name),
            el("span", "ops-chip " + a.sev, a.pct != null ? (a.pct + "%") : "Not read")
          ]),
          buildMeter(a.pct, a.warn, a.crit, a.sev),
          el("div", "ops-host-sub", "Node " + a.node + " · " + a.cap_text)
        ]));
      });
    }
    bd.appendChild(agWrap);

    bd.appendChild(el("div", "ops-sec-lbl", "Volumes → Datastores → VMs (Click Volume to Trace Blast Radius)"));
    var volWrap = el("div", compact ? "ops-prio-band" : "ops-grid-3");
    if (!na.volumes.length) {
      volWrap.appendChild(el("div", "ops-st-card", "No NetApp volumes matched yet."));
    } else {
      na.volumes.slice(0, compact ? 5 : 12).forEach(function (v) {
        var act = (v.ds_id && ST.selectedDsId === v.ds_id) || ST.tracedVolId === v.id;
        var card = el("div", "ops-st-card clickable" + (act ? " active-focus" : ""), [
          el("div", "ops-host-top", [
            el("strong", "ops-mono", v.name),
            el("span", "ops-chip " + v.sev, v.pct != null ? (v.pct + "%") : "—")
          ]),
          el("div", "ops-chain", [
            el("span", "", v.node),
            el("span", "ops-chain-arrow", "→"),
            el("span", "", v.ds_name),
            el("span", "ops-chain-arrow", "→"),
            el("span", "", v.vm_count + " VMs")
          ]),
          el("div", "ops-host-sub", v.cap_text + " · Click to trace VMs")
        ]);
        card.addEventListener("click", function () {
          ST.tracedVolId = v.id;
          if (v.ds_id) ST.selectedDsId = v.ds_id;
          renderAll();
        });
        volWrap.appendChild(card);
      });
    }
    bd.appendChild(volWrap);

    var activeDs = null;
    for (var i = 0; i < dss.length; i++) {
      if (dss[i].id === ST.selectedDsId) { activeDs = dss[i]; break; }
    }
    if (!activeDs && dss.length) activeDs = dss[0];
    bd.appendChild(buildBlastBox(activeDs));

    bd.appendChild(el("div", "ops-sec-lbl", "SnapMirror Replication Lag"));
    var smWrap = el("div", compact ? "ops-prio-band" : "ops-grid-3");
    if (!na.snapmirror.length) {
      smWrap.appendChild(el("div", "ops-st-card", "No SnapMirror relationships reported."));
    } else {
      na.snapmirror.slice(0, compact ? 4 : 9).forEach(function (s) {
        smWrap.appendChild(el("div", "ops-st-card sm-" + (s.sev === "crit" ? "crit" : (s.sev === "warn" ? "warn" : "ok")), [
          el("div", "ops-host-top", [
            el("span", "ops-chip " + s.sev, "Lag: " + s.lag_text),
            el("span", "ops-host-sub", "RPO: " + s.limit_min + "m")
          ]),
          el("div", "ops-mono ops-host-sub", s.src + " → " + s.dst),
          el("div", "ops-host-sub", s.why || s.state)
        ]));
      });
    }
    bd.appendChild(smWrap);
    return bd;
  }

  /* Datastores Slide (Split Slide 2) */
  function buildDatastoresPanel() {
    var dss = (ST.data && ST.data.datastores) || [];
    var bd = el("div", "ops-panel-bd");
    var grid = el("div", "ops-grid-3");
    var activeDs = null;
    for (var i = 0; i < dss.length; i++) {
      if (dss[i].id === ST.selectedDsId) { activeDs = dss[i]; break; }
    }
    if (!activeDs && dss.length) {
      activeDs = dss[0];
      ST.selectedDsId = activeDs.id;
    }
    dss.forEach(function (ds) {
      var act = activeDs && activeDs.id === ds.id;
      var card = el("div", "ops-st-card clickable" + (act ? " active-focus" : ""), [
        el("div", "ops-host-top", [
          el("strong", "ops-mono", ds.name),
          el("span", "ops-chip " + ds.sev, ds.used_pct != null ? (ds.used_pct + "%") : "Not read")
        ]),
        buildMeter(ds.used_pct, ds.warn, ds.crit, ds.sev),
        el("div", "ops-host-sub", ds.cap_text + " · " + ds.vol_name),
        el("div", "ops-host-top", [
          el("span", "ops-chip " + (ds.p1_count ? "crit" : "info"), ds.vm_count + " VMs (" + ds.p1_count + " P1)"),
          el("span", "ops-click-hint", "What Breaks →")
        ])
      ]);
      card.addEventListener("click", function () {
        ST.selectedDsId = ds.id;
        renderAll();
      });
      grid.appendChild(card);
    });
    bd.appendChild(grid);
    bd.appendChild(buildBlastBox(activeDs));

    return el("div", "ops-panel", [
      el("div", "ops-panel-hd", [
        el("h2", "", '■ Datastores — "What Breaks" & Teams Impact'),
        el("span", "ops-chip info", "Click any datastore to inspect affected VMs")
      ]),
      bd
    ]);
  }

  /* Host Selection & Lifecycle Bar (ONLY shown when canRun() is true!) */
  function buildSelectionBar(inline) {
    if (!canRun()) return null;
    var ids = selectedIds();
    var all = allHostRecs();
    var durSel = el("select", "", [
      el("option", "", "Unmanage 1h", { value: "1h", selected: ST.durVal === "1h" ? "selected" : false }),
      el("option", "", "Unmanage 4h", { value: "4h", selected: ST.durVal === "4h" ? "selected" : false }),
      el("option", "", "Unmanage 8h", { value: "8h", selected: ST.durVal === "8h" ? "selected" : false }),
      el("option", "", "Until re-manage", { value: "until", selected: ST.durVal === "until" ? "selected" : false })
    ], { "aria-label": "Unmanage duration" });
    durSel.value = ST.durVal;
    durSel.addEventListener("change", function () { ST.durVal = durSel.value; });

    var reasonInp = el("input", "", null, {
      type: "text",
      placeholder: "Reason (e.g. CHG-1510 patch)",
      value: ST.reasonVal,
      "aria-label": "Action reason"
    });
    reasonInp.addEventListener("input", function () { ST.reasonVal = reasonInp.value; });

    var btnUnmg = el("button", "ops-btn pri sm", "⏸ Unmanage", { type: "button", "data-ops-act": "unmanage" });
    btnUnmg.addEventListener("click", function () {
      var names = selectedIds().map(function (i) { var r = findHostRec(i); return r ? r.h.name : ""; }).filter(Boolean);
      launchAction("unmanage", names, durSel.value, reasonInp.value.trim());
    });

    var btnRemg = el("button", "ops-btn sm", "▶ Re-manage", { type: "button", "data-ops-act": "remanage" });
    btnRemg.addEventListener("click", function () {
      var names = selectedIds().map(function (i) { var r = findHostRec(i); return r ? r.h.name : ""; }).filter(Boolean);
      launchAction("remanage", names, "", reasonInp.value.trim());
    });

    var btnEnterM = el("button", "ops-btn maint-btn sm", "◆ Enter Maintenance", { type: "button", "data-ops-act": "enter_maintenance" });
    btnEnterM.addEventListener("click", function () { openMaintModal("enter"); });

    var btnExitM = el("button", "ops-btn exit-btn sm", "✓ Exit Maintenance", { type: "button", "data-ops-act": "exit_maintenance" });
    btnExitM.addEventListener("click", function () { openMaintModal("exit"); });

    var btnClr = el("button", "ops-btn ghost sm", "Clear", { type: "button" });
    btnClr.addEventListener("click", function () { ST.selectedHosts = {}; renderAll(); });

    var btnAll = null;
    if (inline) {
      var allOn = all.length > 0 && ids.length === all.length;
      btnAll = el("button", "ops-btn sm", (allOn ? "☑ Unselect All (" : "☑ Select All (") + all.length + ")", { type: "button" });
      btnAll.addEventListener("click", function () {
        all.forEach(function (x) { ST.selectedHosts[x.h.id] = !allOn; });
        renderAll();
      });
    }

    var cls = inline ? "ops-sel-bar ops-hide-tv" : ("ops-sw-bar ops-hide-tv" + (ids.length > 0 ? " show" : ""));
    return el("div", cls, [
      el("span", "ops-sel-cnt", ids.length + " host" + (ids.length === 1 ? "" : "s") + " selected"),
      btnAll,
      el("div", "ops-sel-grp", [durSel, reasonInp, btnUnmg, btnRemg]),
      el("div", "ops-sel-grp", [btnEnterM, btnExitM, btnClr])
    ], { role: "region", "aria-label": "Selected host actions", id: inline ? "ops-sel-bar" : "ops-sw-bar" });
  }

  /* Stage Rotation Control Bar (Split Layout) */
  function setSlide(idx) {
    ST.slideIdx = idx;
    ST.remSec = ST.rotSec;
    renderAll();
  }

  function buildRotBar() {
    var d = ST.data || {};
    var al = d.alerts || { p1: [], p2: [] };
    var hasP1 = al.p1.length > 0;
    var tabsData = [
      { idx: 0, lbl: "VI Hosts", dot: hasP1 ? "crit" : (al.p2.length ? "warn" : "") },
      { idx: 1, lbl: "NetApp & Lineage", dot: ((d.netapp && d.netapp.aggregates) || []).some(function (a) { return a.sev === "crit"; }) ? "crit" : "" },
      { idx: 2, lbl: 'Datastore "What Breaks"', dot: (d.datastores || []).some(function (ds) { return ds.sev === "crit"; }) ? "crit" : "" }
    ];
    var tabs = el("div", "ops-rot-tabs", tabsData.map(function (td) {
      var b = el("button", "ops-rot-tab" + (ST.slideIdx === td.idx ? " active" : ""), [
        el("span", "ops-dot" + (td.dot ? " " + td.dot : "")),
        td.lbl
      ], { type: "button", role: "tab", "aria-selected": ST.slideIdx === td.idx ? "true" : "false" });
      b.addEventListener("click", function () { setSlide(td.idx); });
      return b;
    }), { role: "tablist" });

    var stTxt = ST.stagePinned
      ? "◆ STAGE PINNED"
      : (ST.paused || ST.hoverPaused)
        ? ("⏸ PAUSED (" + (ST.paused ? "manual" : "hover") + ") · " + ST.remSec + "s")
        : ("⟳ Live Stage · " + ST.remSec + "s");
    var stCls = "ops-rot-status" + (ST.stagePinned ? " pinned" : ((ST.paused || ST.hoverPaused) ? " paused" : ""));

    var btnPause = el("button", "ops-btn sm", ST.paused ? "▶ Resume" : "⏸ Pause", {
      type: "button",
      "aria-pressed": ST.paused ? "true" : "false"
    });
    btnPause.addEventListener("click", function () { ST.paused = !ST.paused; renderAll(); });

    var btnPin = el("button", "ops-btn sm", ST.stagePinned ? "◆ Pinned" : "◇ Pin Stage", {
      type: "button",
      "aria-pressed": ST.stagePinned ? "true" : "false"
    });
    btnPin.addEventListener("click", function () { ST.stagePinned = !ST.stagePinned; renderAll(); });

    var prog = el("div", "ops-rot-progress", null, { id: "ops-rot-progress" });
    prog.style.width = ST.stagePinned ? "100%" : (Math.round(((ST.rotSec - ST.remSec) / ST.rotSec) * 100) + "%");

    return el("section", "ops-rot-bar" + (ST.stagePinned ? " is-pinned" : ((ST.paused || ST.hoverPaused) ? " is-paused" : "")), [
      tabs,
      el("div", "ops-rot-meta", [
        el("span", stCls, stTxt, { id: "ops-rot-status" }),
        btnPause,
        btnPin
      ]),
      el("div", "ops-rot-prog-wrap", [prog])
    ], { "aria-label": "Stage rotation controls" });
  }

  /* Build Split Layout (neon-A) */
  function buildSplitLayout() {
    var all = allHostRecs();
    var ids = selectedIds();
    var allOn = all.length > 0 && ids.length === all.length;
    var selAllBtn = null;
    if (canRun()) {
      selAllBtn = el("button", "ops-btn sm ops-hide-tv", (allOn ? "☑ Unselect All (" : "☑ Select All (") + all.length + ")", { type: "button" });
      selAllBtn.addEventListener("click", function () {
        all.forEach(function (x) { ST.selectedHosts[x.h.id] = !allOn; });
        renderAll();
      });
    }

    var slide0 = el("section", "ops-slide" + (ST.slideIdx === 0 ? " active" : ""), [
      el("div", "ops-panel", [
        el("div", "ops-panel-hd", [
          el("h2", "", "■ VI Fleet — vCenter Health & Per-Host Gauges"),
          el("div", "ops-badges", [
            canRun() ? el("span", "ops-chip info ops-hide-tv", "Click vCenter / Cluster to select all hosts") : null,
            selAllBtn
          ])
        ]),
        el("div", "ops-panel-bd", [buildVcHealthStrip(), buildViFleet()])
      ])
    ]);

    var na = (ST.data && ST.data.netapp) || {};
    var topAggr = (na.aggregates || [])[0];
    var topSm = (na.snapmirror || [])[0];
    var naSummary = topAggr ? (topAggr.name + " " + (topAggr.pct != null ? topAggr.pct + "%" : "—") + (topSm ? (" · Lag " + topSm.lag_text) : "")) : "NetApp lineage";
    var slide1 = el("section", "ops-slide" + (ST.slideIdx === 1 ? " active" : ""), [
      el("div", "ops-panel", [
        el("div", "ops-panel-hd", [
          el("h2", "", "■ NetApp Storage & Volume → Datastore → VM Lineage"),
          el("span", "ops-chip " + (topAggr && topAggr.sev ? topAggr.sev : "info"), naSummary)
        ]),
        buildNetAppContent(false)
      ])
    ]);

    var slide2 = el("section", "ops-slide" + (ST.slideIdx === 2 ? " active" : ""), [
      buildDatastoresPanel()
    ]);

    var stage = el("div", "ops-prio-band", [slide0, slide1, slide2], { id: "ops-stage" });
    stage.addEventListener("mouseenter", function () { ST.hoverPaused = true; updateRotTextOnly(); });
    stage.addEventListener("mouseleave", function () { ST.hoverPaused = false; updateRotTextOnly(); });

    return [
      buildMetroTiles("split"),
      buildRotBar(),
      el("section", "ops-split", [buildPriorityRail(), stage]),
      buildSelectionBar(false)
    ];
  }

  /* Build Grid Layout (neon-C) */
  function buildGridLayout() {
    var na = (ST.data && ST.data.netapp) || {};
    var topAggr = (na.aggregates || [])[0];
    var topSm = (na.snapmirror || [])[0];
    var naSummary = topAggr ? (topAggr.name + " " + (topAggr.pct != null ? topAggr.pct + "%" : "—") + (topSm ? (" · Lag " + topSm.lag_text) : "")) : "NetApp Inspector";

    var viPanel = el("div", "ops-panel", [
      el("div", "ops-panel-hd", [
        el("h2", "", "■ VI Fleet — vCenters, Clusters & Per-Host Gauges"),
        canRun()
          ? el("span", "ops-chip info ops-hide-tv", "Click vCenter / Cluster header to select all hosts")
          : null
      ]),
      el("div", "ops-panel-bd", [
        buildSelectionBar(true),
        buildViFleet()
      ])
    ]);

    var stPanel = el("aside", "ops-panel", [
      el("div", "ops-panel-hd", [
        el("h2", "", "■ NetApp → Datastore → What Breaks"),
        el("span", "ops-chip " + (topAggr && topAggr.sev ? topAggr.sev : "info"), naSummary)
      ]),
      buildNetAppContent(true)
    ], { "aria-label": "NetApp and Datastore blast radius" });

    return [
      buildPriorityStrip(),
      buildMetroTiles("grid"),
      el("section", "ops-work-grid", [viPanel, stPanel])
    ];
  }

  /* Ensure Persistent Modals & Toast exist */
  function ensureOverlays() {
    if (!document.getElementById("ops-teams-modal")) {
      var tClose = el("button", "ops-btn sm", "✕ Close", { type: "button" });
      var tModal = el("div", "ops-modal-bg", [
        el("div", "ops-modal", [
          el("div", "ops-modal-hd", [el("strong", "", "↗ Share to Teams — Incident Impact"), tClose]),
          el("div", "ops-modal-bd", null, { id: "ops-teams-body" })
        ])
      ], { id: "ops-teams-modal", role: "dialog", "aria-modal": "true" });
      tClose.addEventListener("click", function () { tModal.classList.remove("show"); });
      document.body.appendChild(tModal);
    }
    if (canRun() && !document.getElementById("ops-maint-modal")) {
      var mClose = el("button", "ops-btn sm", "✕ Close", { type: "button" });
      var mModal = el("div", "ops-modal-bg", [
        el("div", "ops-modal", [
          el("div", "ops-modal-hd", [el("strong", "", "◆ Confirm Maintenance Mode", { id: "ops-maint-title" }), mClose]),
          el("div", "ops-modal-bd", null, { id: "ops-maint-body" })
        ])
      ], { id: "ops-maint-modal", role: "dialog", "aria-modal": "true" });
      mClose.addEventListener("click", function () { mModal.classList.remove("show"); });
      document.body.appendChild(mModal);
    }
    if (!document.getElementById("ops-toast")) {
      document.body.appendChild(el("div", "ops-toast", "", { id: "ops-toast", role: "status", "aria-live": "polite" }));
    }
  }

  function renderAll() {
    if (!ST.data) return;
    ensureOverlays();
    root.setAttribute("data-layout", ST.layout);
    document.documentElement.classList.toggle("ops-tv-mode", ST.tv);

    var wrap = el("div", "ops-wrap", [
      buildCommandBar(),
      buildJobBanner(),
      buildP1Banner()
    ]);
    var parts = ST.layout === "grid" ? buildGridLayout() : buildSplitLayout();
    parts.forEach(function (p) { if (p) wrap.appendChild(p); });

    clear(root);
    root.appendChild(wrap);
  }

  function updateRotTextOnly() {
    var st = document.getElementById("ops-rot-status");
    var prog = document.getElementById("ops-rot-progress");
    if (st) {
      st.textContent = ST.stagePinned
        ? "◆ STAGE PINNED"
        : (ST.paused || ST.hoverPaused)
          ? ("⏸ PAUSED (" + (ST.paused ? "manual" : "hover") + ") · " + ST.remSec + "s")
          : ("⟳ Live Stage · " + ST.remSec + "s");
      st.className = "ops-rot-status" + (ST.stagePinned ? " pinned" : ((ST.paused || ST.hoverPaused) ? " paused" : ""));
    }
    if (prog) {
      prog.style.width = ST.stagePinned ? "100%" : (Math.round(((ST.rotSec - ST.remSec) / ST.rotSec) * 100) + "%");
    }
  }

  /* Handle New P1 Alert Jump */
  function detectNewP1(data) {
    var p1List = (data && data.alerts && data.alerts.p1) || [];
    var ids = {};
    p1List.forEach(function (a) { ids[a.id] = a; });
    if (ST.seenP1 === null) {
      ST.seenP1 = ids;
      return;
    }
    var newest = null;
    for (var i = 0; i < p1List.length; i++) {
      if (!ST.seenP1[p1List[i].id]) {
        newest = p1List[i];
        break;
      }
    }
    ST.seenP1 = ids;
    if (newest) {
      ST.newP1Banner = newest;
      ST.slideIdx = typeof newest.target_slide === "number" ? newest.target_slide : 0;
      ST.remSec = ST.rotSec;
      showToast("New P1 alert: " + newest.title + " — jumped to alert view");
      if (ST.layout === "grid") {
        var band = document.getElementById("ops-prio-band");
        if (band && band.scrollIntoView) band.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    }
  }

  function loadData() {
    return fetch(SRC, { credentials: "same-origin" })
      .then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(function (d) {
        ST.data = d;
        if (!ST.selectedDsId && d.datastores && d.datastores.length) {
          ST.selectedDsId = d.datastores[0].id;
        }
        detectNewP1(d);
        renderAll();
      })
      .catch(function (err) {
        if (!ST.data) {
          clear(root);
          root.appendChild(el("div", "ops-wrap", [
            el("p", "note bad", "Could not load ANCC Operations feeds (" + (err && err.message ? err.message : "error") + ").")
          ]));
        }
      });
  }

  /* Live Timers (Clock, Stage Rotation, Metro Tile Flip, Auto-refresh) */
  if (!FREEZE) {
    setInterval(function () {
      var clk = document.getElementById("ops-clock");
      if (clk) clk.textContent = formatClock();
      if (!ST.data) return;

      if (ST.layout === "split" && !ST.paused && !ST.hoverPaused && !ST.stagePinned) {
        ST.remSec--;
        if (ST.remSec <= 0) {
          ST.slideIdx = (ST.slideIdx + 1) % 3;
          ST.remSec = ST.rotSec;
          renderAll();
        } else {
          updateRotTextOnly();
        }
      }

      if (!ST.paused) {
        var tiles = (ST.data.tiles && ST.data.tiles[ST.layout]) || [];
        var flipped = false;
        tiles.forEach(function (t) {
          if (ST.tilePinned[t.id] || !t.faces || t.faces.length < 2) return;
          ST.tileTick[t.id] = ((ST.tileTick[t.id] || 0) + 1) % 7;
          var pEl = document.getElementById("ops-prog-" + t.id);
          if (pEl) pEl.style.width = Math.round((ST.tileTick[t.id] / 6) * 100) + "%";
          if (ST.tileTick[t.id] === 0) {
            ST.tileFace[t.id] = ((ST.tileFace[t.id] || 0) + 1) % t.faces.length;
            flipped = true;
          }
        });
        if (flipped) renderAll();
      }
    }, 1000);

    setInterval(function () {
      loadData();
    }, 30000);
  }

  loadData();
})();
