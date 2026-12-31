/* 1.189.0: VI & NetApp Glance UI (Layout A "Needs attention first").
   Real portal wiring for /portal/ops and /portal/ops?wall=1 (1920x1080 TV view).
   Strict CSP: pure DOM/SVG APIs only, no HTML strings, no inline style attributes
   (CSSOM widths/positions only for limit bars and ticks).
   Every fetch response is decoded through window.portalResponseJson.
   Reuses window.OpsKit for grouping and window.SAPortalCopy for Share to Teams. */
(function () {
  "use strict";

  var ROOT = document.getElementById("vi-netapp");
  if (!ROOT) return;

  var SRC = ROOT.getAttribute("data-src") || "/portal/api/ops";
  var FB_SRC = ROOT.getAttribute("data-feedback-src") || "/portal/api/ops/feedback";
  var FB_LIST = ROOT.getAttribute("data-feedback-list") || "/portal/ops/feedback";
  var GROUPS_SRC = ROOT.getAttribute("data-groups-src") || "";
  var PINS_SRC = ROOT.getAttribute("data-pins-src") || "";
  var HIDE_SRC = ROOT.getAttribute("data-hide-src") || "";
  var RS_SRC = ROOT.getAttribute("data-rightsize-src") || "";
  var VM_HIST_SRC = ROOT.getAttribute("data-vm-history-src") || "";
  var BASE = ROOT.getAttribute("data-base") || "/portal/";
  var ENCLAVE = ROOT.getAttribute("data-enclave") || "";
  var ONLY_TAB = (ROOT.getAttribute("data-only-tab") || "").trim().toLowerCase();
  if (ONLY_TAB && ONLY_TAB !== "netapp") ONLY_TAB = "";
  var REPORT_LINKS_INIT = (function () {
    var raw = ROOT.getAttribute("data-report-links");
    if (!raw) return [];
    try {
      var parsed = JSON.parse(raw);
      return Array.isArray(parsed) ? validReportLinks(parsed) : [];
    } catch (e) { return []; }
  })();

  var QS = new URLSearchParams(window.location.search || "");
  var FREEZE = QS.get("freeze") === "1";
  var TEST_MODE = ROOT.getAttribute("data-test") === "1";
  var WALL = !ONLY_TAB && (QS.get("wall") === "1" || QS.get("tv") === "1" || String(window.location.hash || "").toLowerCase() === "#wall");
  if (WALL) {
    document.documentElement.classList.add("gl-wall");
    if (document.body) document.body.classList.add("a-wall-page");
  }

  var TABS = ONLY_TAB ? [ONLY_TAB] : ["overview", "vmware", "netapp", "rightsize"];
  var LS_TAB = "sa.vinetapp.tab";
  var LS_GUIDE = "sa.viglance.guide";
  var LS_GRP = "sa.vinetapp.grp";
  try { localStorage.removeItem("sa.viglance.pins"); } catch (e) {}
  var ASK_MARK_STORE = "sa_ask_mark_v1";
  var REFRESH_SEC = 45;
  var KIT = window.OpsKit || null;
  var GRP_MODES = ["none", "center", "cluster", "name", "words", "all"];

  /* ---------- small safe helpers ---------- */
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
  function csrfToken() {
    var m = document.querySelector('meta[name="portal-token"]');
    return m ? (m.getAttribute("content") || "") : "";
  }
  function safeHref(raw, fallback) {
    var s = String(raw || "").trim();
    if (!s || s.indexOf("\\") >= 0) return fallback || BASE;
    if (s.charAt(0) === "/" && s.charAt(1) !== "/" && s.indexOf(BASE) === 0 && s.indexOf("/../") < 0 && s.indexOf("/./") < 0) return s;   // 1.190.0: portal paths only
    return fallback || BASE;
  }
  function safeAskKey(k) {
    var s = String(k || "");
    return /^[a-z0-9-]+$/.test(s) ? s : "";
  }
  function isNum(v) {
    return typeof v === "number" && isFinite(v);
  }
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

  /* ---------- DOM helpers (text only, zero HTML injection) ---------- */
  function add(n, kids) {
    if (Array.isArray(kids)) {
      for (var i = 0; i < kids.length; i++) add(n, kids[i]);
    } else if (kids === null || kids === undefined || kids === false) {
      return n;
    } else if (typeof kids === "string" || typeof kids === "number") {
      n.appendChild(document.createTextNode(String(kids)));
    } else {
      n.appendChild(kids);
    }
    return n;
  }
  function el(tag, cls, kids, attrs) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (attrs) {
      var ks = Object.keys(attrs);
      for (var i = 0; i < ks.length; i++) {
        var k = ks[i];
        var v = attrs[k];
        if (k === "text" || k === "html") {
          if (v !== null && v !== undefined) n.textContent = String(v);
        } else if (k === "on" && v && typeof v === "object") {
          var evs = Object.keys(v);
          for (var j = 0; j < evs.length; j++) n.addEventListener(evs[j], v[evs[j]]);
        } else if (k === "checked") {
          n.checked = !!v;
        } else if (k === "value" && (tag === "input" || tag === "select" || tag === "textarea")) {
          if (v !== null && v !== undefined) {
            n.value = String(v);
            n.setAttribute("value", String(v));
          }
        } else if (v !== null && v !== undefined && v !== false) {
          n.setAttribute(k, v === true ? "" : String(v));
        }
      }
    }
    if (kids !== undefined && kids !== null) add(n, kids);
    return n;
  }
  function clear(n) {
    while (n && n.firstChild) n.removeChild(n.firstChild);
    return n;
  }

  /* ---------- Keyed In-Place DOM Reconciler ---------- */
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
        } else if (name === "class" && cur.classList.contains("gl-ask-marked")) {
          cur.setAttribute("class", "gl-ask-marked");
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
      if (name === "class") {
        var extra = [];
        if (cur.classList.contains("vn-soft") && val.indexOf("vn-soft") < 0) extra.push("vn-soft");
        if (cur.classList.contains("gl-ask-marked") && val.indexOf("gl-ask-marked") < 0) extra.push("gl-ask-marked");
        var merged = extra.length ? (val ? val + " " + extra.join(" ") : extra.join(" ")) : val;
        if (cur.getAttribute("class") !== merged) cur.setAttribute("class", merged);
      } else if (cur.getAttribute(name) !== val) {
        cur.setAttribute(name, val);
      }
    }
    if (cur.tagName === "INPUT") {
      if (cur.type === "checkbox" || cur.type === "radio") {
        if (cur.checked !== next.checked) cur.checked = next.checked;
      } else if (cur !== document.activeElement && next.hasAttribute("value") && cur.value !== next.value) {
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
    if (next.getAttribute("data-hx-preserve") === "1" && cur.id && cur.id === next.id && cur.getAttribute("data-vn-key") === next.getAttribute("data-vn-key")) {
      return cur;
    }
    if (cur.tagName === "DIV" && cur.classList.contains("gl-bar-fill") && next.style.width) {
      cur.style.width = next.style.width;
    } else if (cur.tagName === "I" && cur.classList.contains("gl-bar-tick") && next.style.left) {
      cur.style.left = next.style.left;
    }
    syncAttributes(cur, next);
    patchChildrenByKey(cur, next, highlight);
    return cur;
  }
  function patchChildrenByKey(curParent, nextParent, highlight) {
    var activeEl = document.activeElement;
    var keepFocus = (activeEl && activeEl !== document.body && curParent.contains(activeEl)) ? activeEl : null;
    /* a row that moves to another list (a warning turns critical) is drawn new there: the focus follows its key */
    var focusKey = keepFocus && keepFocus.getAttribute("data-vn-key");
    var selStart = null, selEnd = null;
    if (keepFocus && (keepFocus.tagName === "INPUT" || keepFocus.tagName === "TEXTAREA")) {
      try { selStart = keepFocus.selectionStart; selEnd = keepFocus.selectionEnd; } catch (e) {}
    }
    var existingKeyed = Object.create(null);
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
          if (curAtPos === matched) curParent.replaceChild(patched, matched);
          else {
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
        if (selStart !== null && selEnd !== null && typeof keepFocus.setSelectionRange === "function") {
          keepFocus.setSelectionRange(selStart, selEnd);
        }
      } catch (e) {
        try { keepFocus.focus(); } catch (e2) {}
      }
    } else if (focusKey && !keepFocus.isConnected) {
      var again = curParent.querySelector('[data-vn-key="' + CSS.escape(focusKey) + '"]');
      if (again) again.focus({preventScroll: true});
    }
  }
  function keyParts(node) {
    if (!node || !node.children) return;
    var slots = Object.create(null);
    for (var i = 0; i < node.children.length; i++) {
      var child = node.children[i];
      if (!child.hasAttribute("data-vn-key")) {
        var slot = child.tagName + "." + (child.classList[0] || "");
        var n = slots[slot] || 0;
        slots[slot] = n + 1;
        child.setAttribute("data-vn-key", "p:" + slot + ":" + n);
      }
      keyParts(child);
    }
  }

  /* ---------- words, states & glossary ---------- */
  var SEV = {
    crit: {word: "Critical", mark: "\u25CF", cls: "crit", short: "P1"},
    warn: {word: "Warning", mark: "\u25B2", cls: "warn", short: "P2"},
    info: {word: "Housekeeping", mark: "\u25CB", cls: "info", short: "P3"},
    ok: {word: "OK", mark: "\u2713", cls: "ok", short: "OK"},
    notread: {word: "Not read", mark: "\u25A0", cls: "notread", short: "?"},
    unknown: {word: "Not read", mark: "\u25A0", cls: "notread", short: "?"},
    none: {word: "None here", mark: "\u2013", cls: "none", short: "-"},
    maint: {word: "Maintenance", mark: "\u2692", cls: "maint", short: "M"},
    down: {word: "Down", mark: "\u25CF", cls: "crit", short: "DOWN"}
  };
  function sevOf(x) { return SEV[x] || SEV.unknown; }
  function priSev(p) { return {P1: "crit", P2: "warn", P3: "info"}[p] || "unknown"; }
  function sevChip(sev, text, opts) {
    var s = sevOf(sev);
    opts = opts || {};
    return el("span", "gl-chip s-" + s.cls + (opts.cls ? " " + opts.cls : ""), [
      el("i", "gl-mark", null, {text: s.mark, "aria-hidden": "true"}),
      el("span", null, null, {text: text || s.word})
    ], {title: opts.title || text || s.word});
  }
  function stateWord(sev) { return sevOf(sev).word; }
  function okMark(text) {
    return el("span", "gl-okmark", [
      el("i", "gl-mark", "\u2713", {"aria-hidden": "true"}),
      el("span", null, null, {text: text || "OK"})
    ]);
  }
  function pctTxt(x) { return !isNum(x) ? "?" : (Math.round(x) + " %"); }
  function plural(n, one, many) { return n + " " + (n === 1 ? one : (many || one + "s")); }
  function limLabel(w, c, unit) {
    if (isNum(w) && isNum(c)) return "limits " + Math.round(w) + " / " + Math.round(c) + (unit || " %");
    return "";
  }
  function bar(pct, warn, crit, opts) {
    opts = opts || {};
    var hasP = isNum(pct), hasW = isNum(warn), hasC = isNum(crit);
    var sev = opts.sev || (!hasP ? "notread" : (hasC && pct >= crit) ? "crit" : (hasW && pct >= warn) ? "warn" : "ok");
    var limStr = limLabel(warn, crit, " %");
    var aria = (opts.label ? opts.label + ": " : "") + (hasP ? pctTxt(pct) + " used" : "not read") + (limStr ? ", " + limStr : "");
    var titleTxt = (hasP ? pctTxt(pct) + " used" : "not read") + (limStr ? " \u00B7 " + limStr : "") + (opts.extra ? " \u00B7 " + opts.extra : "");
    var w = el("div", "gl-bar s-" + sevOf(sev).cls + (opts.cls ? " " + opts.cls : ""), null, {
      role: "img", "aria-label": aria, title: titleTxt
    });
    var trk = el("div", "gl-bar-trk");
    var fill = el("div", "gl-bar-fill");
    fill.style.width = (!hasP ? 0 : Math.max(0, Math.min(100, pct))) + "%";
    trk.appendChild(fill);
    if (hasW) {
      var t1 = el("i", "gl-bar-tick warn", null, {title: "warn at " + Math.round(warn) + " %"});
      t1.style.left = Math.max(0, Math.min(100, warn)) + "%";
      trk.appendChild(t1);
    }
    if (hasC) {
      var t2 = el("i", "gl-bar-tick crit", null, {title: "critical at " + Math.round(crit) + " %"});
      t2.style.left = Math.max(0, Math.min(100, crit)) + "%";
      trk.appendChild(t2);
    }
    w.appendChild(trk);
    if (!opts.noval) {
      w.appendChild(el("span", "gl-bar-val num", null, {text: !hasP ? "not read" : Math.round(pct) + " %"}));
    }
    return w;
  }

  var GLOSSARY = {
    "aggregate": "A NetApp pool of disks. Volumes live inside it. When the aggregate is full, every volume in it stops growing.",
    "volume": "A slice of an aggregate that the NetApp exports. One volume usually becomes one VMware datastore (NFS).",
    "datastore": "The disk space vCenter gives VMs. Here each datastore is a NetApp volume mounted on the hosts of a cluster.",
    "host": "An ESXi server. It runs VMs; a cluster is a group of hosts that cover for each other.",
    "cluster": "A group of ESXi hosts. HA restarts VMs of a dead host on the others; DRS balances load.",
    "N+1": "The cluster can lose one host and still run every VM. 'N+1 lost' = one more host failure means VMs stay down.",
    "HA": "vSphere High Availability: when a host dies, its VMs restart on the other hosts in a few minutes.",
    "DRS": "Distributed Resource Scheduler: vCenter moves VMs between hosts (vMotion) to balance CPU and memory.",
    "SnapMirror": "NetApp replication: a copy of a volume at another center. 'Lag' = how old the copy is.",
    "lag": "Age of the newest data in the copy. Over its limit = the copy is behind; 'broken off' = the copy no longer updates.",
    "snap reserve": "Space set aside in a volume for its snapshots. Over 100 % = snapshots eat the VMs' space.",
    "snapshot": "A point-in-time copy. NetApp snapshots live in the volume; VM snapshots live in the datastore and slow the VM when old.",
    "takeover": "In a NetApp HA pair the partner node takes a failed node's disks. 'Disabled' = no automatic failover right now.",
    "spare": "A disk kept free to replace a failed one. Below the spare limit a second failure can lose data.",
    "maintenance mode": "The host runs no VMs (they were moved away) so it can be patched or repaired.",
    "unmanaged": "SolarWinds stopped alerting on the host (planned work). Forgotten unmanaged = silent failures.",
    "build drift": "The host runs another ESXi build than the fleet's baseline - it missed a patch wave.",
    "days to full": "At the measured growth per day, how long until the space is used up (not a promise).",
    "SVM": "A storage virtual machine: the NetApp's tenant that owns volumes and exports.",
    "LUN": "A block disk the NetApp presents over iSCSI/FC (VMFS datastores). NFS datastores have no LUN.",
    "NFS": "File protocol for datastores: the host mounts the NetApp volume by its export path.",
    "EMS": "ONTAP's event log. The page shows only the alerts (disk failures and the like).",
    "vMotion": "Moving a running VM to another host without downtime.",
    "latency": "How long a storage read/write takes. High latency makes VMs feel slow.",
    "vCenter": "The server that manages the ESXi hosts; the portal reads the VMware side from it.",
    "P1": "Priority of the service a VM belongs to (from SolarWinds groups): P1 = the site cannot work without it, P2 = important, P3 = nice to have. A P1 problem is one that touches a P1 service or the platform under it.",
    "feed": "One source the portal reads (a vCenter, a NetApp cluster, SolarWinds). 'Not read' means no fresh data, not 'fine'."
  };
  var termSeq = 0;
  function closeTerms(except) {
    document.querySelectorAll(".gl-term-wrap.open").forEach(function (w) { if (w !== except) w.classList.remove("open"); });
  }
  function term(word, key) {
    var k = key || word;
    var meaning = GLOSSARY[k];
    if (!meaning) return el("span", null, null, {text: word});
    var id = "gl-term-" + (++termSeq);
    var b = el("button", "gl-term", [
      el("span", null, null, {text: word}),
      el("i", "gl-term-q", null, {text: "?", "aria-hidden": "true"})
    ], {
      type: "button", "aria-describedby": id, "aria-label": word + " - what this means",
      title: "What is " + word + "? Click for the plain meaning"
    });
    var pop = el("span", "gl-term-pop", [
      el("b", null, null, {text: word}),
      el("span", null, null, {text: meaning})
    ], {role: "tooltip", id: id});
    var wrap = el("span", "gl-term-wrap", [b, pop]);
    b.addEventListener("click", function (ev) {
      ev.stopPropagation();
      ev.preventDefault();
      var open = wrap.classList.toggle("open");
      closeTerms(open ? wrap : null);
    });
    return wrap;
  }
  function withTerms(text, seen) {
    var keys = Object.keys(GLOSSARY).sort(function (a, b) { return b.length - a.length; });
    var re = new RegExp("\\b(" + keys.map(function (k) { return k.replace(/[+]/g, "\\+"); }).join("|") + ")s?\\b", "g");
    var out = el("span", "gl-words");
    var last = 0, m;
    var used = seen || {};
    var s = String(text || "");
    while ((m = re.exec(s))) {
      var k = keys.filter(function (kk) { return m[1].toLowerCase() === kk.toLowerCase(); })[0] || m[1];
      if (used[k]) continue;
      used[k] = 1;
      out.appendChild(document.createTextNode(s.slice(last, m.index)));
      out.appendChild(term(m[0], k));
      last = m.index + m[0].length;
    }
    out.appendChild(document.createTextNode(s.slice(last)));
    return out;
  }

  /* ---------- runbooks (read-only checks first, changes marked with owner) ---------- */
  var RUNBOOK = {
    host_down: {
      means: "vCenter lost contact with the host. Its VMs may have been restarted by HA on other hosts; the cluster has one host less, so N+1 may be lost. Everything under Check first is read-only; the Then steps are changes and say who owns them.",
      first: [
        "Console (iLO/iDRAC): power state, hardware LEDs, purple screen. Really off or faulted = hardware; nothing in vCenter will fix it.",
        "Ping the management address and open the host client (<host>/ui). Answers = 'Not responding', not down. Then check running tasks on that host in vCenter (vMotion, backup), uplinks / LACP on the switch side, and vSAN health if used.",
        "Check the cluster HA events to confirm whether VMs restarted on other hosts; tell the service owners about any failed restarts."
      ],
      then: [
        "Change, the VMware owner's, only if the host answers and nothing runs on it: restart the management agents from the console (services.sh restart). Running vMotions and backups on that host abort.",
        "Hardware: open the vendor case. Leave the host in the cluster so HA admission control still counts it. Change, the VMware owner's: maintenance mode, only after its VMs are confirmed on other hosts.",
        "Change, network only: the network team fixes the uplink / VLAN first, then the VMware owner agrees to Reconnect in vCenter."
      ],
      source: "Broadcom KB 344682 / 345273 (not responding vs disconnected), vSphere 8 HA"
    },
    ds_inaccessible: {
      means: "Hosts cannot read the NFS export behind the datastore. VMs on it freeze on disk I/O; after a while vCenter marks them inaccessible. Nothing to change until the cause is known.",
      first: [
        "From one affected host: vmkping the NetApp data address. No answer = network / VLAN between hosts and the SVM.",
        "On the NetApp (read-only): volume show - is the volume online? export-policy rule show - do the hosts still match a rule?",
        "What changed? A LIF move, a firewall change, a volume rename, a switch upgrade. Check the change calendar."
      ],
      then: [
        "No change on the datastore itself: once the export answers, it comes back by itself. Bringing a volume online or changing an export rule is the storage owner's.",
        "Change, the VM owner's: VMs whose OS gave up on the disk need a guest restart.",
        "Change, the VMware owner's, no data touched: if only some hosts lost it, vMotion the VMs to hosts that still see it."
      ],
      source: "vSphere 8 NFS datastore troubleshooting; ONTAP 9 export policies"
    },
    capacity: {
      means: "Space is running out in the chain aggregate > volume > datastore. VMs cannot write at 100 %, and the NetApp stops growing volumes once the aggregate is full. Check before freeing anything: snapshots can be the base of a SnapMirror copy or a clone.",
      first: [
        "Which level is full? Fix the highest full level first: aggregate, then volume, then datastore.",
        "Snapshots (read-only): volume snapshot show - age, size and owner. A snapshot marked busy or used by SnapMirror / a clone is a base: deleting it breaks the copy or the clone.",
        "Thin or thick? Space from a deleted snapshot returns to the aggregate only if the volume is thin (space-guarantee none); a thick volume keeps it.",
        "Growth: 'days to full' says how urgent. Under 14 days = this week. Who owns the data?"
      ],
      then: [
        "Change, the storage owner's, volume full and the aggregate has room: grow the volume (Actions: NetApp - expand volume); the NFS datastore follows.",
        "Change, the storage owner's, only when it is not a base snapshot: delete the oldest snapshots (NetApp snapshots page).",
        "Change, the storage owner's, aggregate full: volume move to an aggregate with free space AND load headroom (latency, IOPS), outside peak hours; or add disks. Expanding is blocked above the expand limit.",
        "Datastore full but the volume has room: Storage > Refresh capacity in vCenter. It only reads the size again."
      ],
      source: "NetApp KB: Aggregate Space Full; ONTAP 9 snapshot autodelete and SnapMirror base snapshots"
    },
    snapmirror: {
      means: "The copy at the other center is late or no longer updating. The source VMs run fine; the DR copy is at risk. A resync overwrites the destination: it rolls back to the last common snapshot and discards everything written on the copy since. Never resync a copy somebody may be using.",
      first: [
        "Broken off: who did it? A DR test, a failover or a change ticket breaks the copy on purpose - the destination may be in use right now.",
        "Is the destination volume mounted or written to (read-only check: volume show -fields type, junction-path; lun mapping show)? If yes, stop here and call the storage owner.",
        "Lagging: on the destination, snapmirror show -fields lag-time,state,status - transfer running, failed, or never scheduled?",
        "Cascade (A to B to C): the last hop lags when the middle hop is late. Find the first late hop."
      ],
      then: [
        "Change, only after the storage owner confirms the destination is not in use: snapmirror resync from the destination. Lost: all writes on the destination since the last common snapshot.",
        "Lag over the limit with a running transfer: no change - wait, then check the schedule and the link throughput.",
        "No common snapshot left: a new baseline (snapmirror initialize) - plan the bandwidth; nothing is lost on the source."
      ],
      source: "NetApp KB: How to troubleshoot SnapMirror lag issues; ONTAP 9 resync behaviour"
    },
    disk: {
      means: "A disk failed in a NetApp node. The RAID group rebuilds onto a spare; data is safe unless a second disk fails before it ends.",
      first: [
        "How many spares are left (storage disk show -container-type spare)? Low spares need replacement disks right away.",
        "Is the rebuild running (storage aggregate show-status)? A stuck rebuild is urgent - call the storage owner."
      ],
      then: [
        "Open the hardware case with the disk serial from the EMS event (disk.fail.reported) and tell the storage owner before the disk is replaced. ONTAP takes the new disk as a spare by itself."
      ],
      source: "ONTAP 9 disk and aggregate management"
    },
    node_ha: {
      means: "Storage failover is off for this node. If its partner dies, the partner's volumes go offline instead of moving over.",
      first: [
        "storage failover show: why disabled? A giveback in progress, a firmware update, or someone switched it off. Is a change ticket open?"
      ],
      then: [
        "Change, when that work is done and the storage owner agrees: storage failover modify -node <node> -enabled true.",
        "Never planned? Treat it like a P1 at the next change window."
      ],
      source: "ONTAP 9 HA pair management"
    },
    host_load: {
      means: "The host runs above its CPU or memory limit for a while. VMs on it get slow; DRS should move some away.",
      first: [
        "Cluster view: only this host hot, or all of them? One host = DRS not balancing (rules, affinity, DRS off).",
        "Which VMs? Sort the host's VMs by CPU; one runaway VM is common - tell its owner."
      ],
      then: [
        "Change, the VMware owner's, one host: let DRS move VMs (Run DRS now) or vMotion the biggest VM by hand - no downtime, but load moves.",
        "Whole cluster near its limit: no change on the host; that is a capacity request."
      ],
      source: "vSphere 8 DRS"
    },
    cert: {
      means: "The vCenter or host certificate ends soon. When it ends, logins and the portal's feed stop; running VMs are not touched.",
      first: [
        "Who owns the renewal? It needs a change window: vCenter services restart and logins drop for minutes."
      ],
      then: [
        "Change, the VMware owner's, in the window: Administration > Certificates > Certificate Management > Machine SSL - Renew.",
        "Afterwards tell the portal admin if the portal pins the certificate."
      ],
      source: "vSphere 8 certificate management"
    },
    cluster_ha: {
      means: "The cluster is not ready for a host failure: with HA off, the VMs of a failed host stay off until someone starts them; without a spare host the others have no room for them.",
      first: [
        "HA off: vCenter > cluster > Configure > vSphere Availability. Recent Tasks says who switched it off. It is often off during work on the storage or the network - is that work still going on?",
        "No spare host (N+1 lost): is a host in maintenance or missing? If all are there, the VMs have outgrown the cluster."
      ],
      then: [
        "Change, the VMware owner's, when the work is done: switch HA on again. Running VMs are not touched.",
        "Change, the VMware owner's: take the host out of maintenance. All hosts there and still no room: ask for capacity, or switch off VMs their owners no longer need."
      ],
      source: "vSphere 8 Availability guide"
    },
    lun_state: {
      means: "The NetApp reports this LUN as not online (offline, or an error state). A server or datastore on it cannot read or write its disk now. This is a confirmed state, not a missed reading.",
      first: [
        "On the NetApp (read-only): lun show -fields state,volume,mapped. Offline by hand, or an error?",
        "Is its volume online and not full (volume show)? A full volume can take a LUN offline.",
        "What changed? Someone may have taken it offline on purpose: a migration, a clone, a retired server. Check the change calendar and ask the storage owner.",
        "Which server uses it: lun mapping show. Tell its owner."
      ],
      then: [
        "Change, the storage owner's: free or grow the volume first if it is full, then bring the LUN online.",
        "Change, the VMware owner's or the server owner's, once the LUN is back: rescan the storage; a server that gave up on the disk needs a restart."
      ],
      source: "ONTAP 9 SAN administration: LUNs offline"
    },
    vc_services: {
      means: "Some services on this vCenter are stopped or degraded. Its hosts and VMs may be missing from this page.",
      first: [
        "Appliance management (port 5480) > Services: what is stopped? Disk space on the appliance (a full /storage/log is the usual cause)?"
      ],
      then: [
        "Change, the VMware owner's: start the stopped service; if it stops again, free the log partition first."
      ],
      source: "vSphere 8 VAMI"
    },
    unread: {
      means: "The portal could not read this system. Everything on it is unknown here, not OK. The VMs and the storage may run normally.",
      first: [
        "Open its own web page (vCenter or NetApp System Manager). It opens = only the portal is affected; it does not = check the system and the network.",
        "Is the portal's read-only account expired, locked, or its password changed?",
        "Until it is read again, look at that center in vCenter or System Manager itself."
      ],
      then: [
        "Change, account: the portal admin puts the new password in AAP and runs Site portal - deploy.",
        "Change, system does not answer: treat it as an outage of that vCenter or NetApp and call its owner."
      ],
      source: ""
    },
    drift: {
      means: "This NetApp cluster runs another ONTAP version than the others. Nothing is down. It missed an update, or it went first.",
      first: [
        "Is an upgrade going on right now? Then the difference is expected until the last cluster is done.",
        "Which version is the planned one, and is a SnapMirror partner on a version that far apart still supported?"
      ],
      then: ["Change, planned, the storage owner's: the next ONTAP upgrade, one node at a time."],
      source: "ONTAP 9 upgrade and SnapMirror version compatibility"
    },
    vm_snapshot: {
      means: "An old VM snapshot grows and slows the VM; deleting it later takes longer.",
      first: ["Ask the VM owner whether it is still needed; check the size and the datastore's free space."],
      then: ["Change, owner's call: delete or consolidate in vCenter (Snapshots > Delete all) outside business hours - it loads the datastore."],
      source: ""
    },
    unmanaged: {
      means: "SolarWinds does not alert on this host. Fine during planned work; a risk when forgotten.",
      first: ["Is the maintenance over? Who set it?"],
      then: ["Change, once whoever set it says the work is over: re-manage it (Actions: SolarWinds - unmanage / re-manage hosts)."],
      source: ""
    },
    other: {means: "", first: [], then: [], source: ""}
  };

  /* ---------- state ---------- */
  var ST = {
    data: null,
    etag: "",
    err: "",
    tab: initialTab(),
    site: (QS.get("site") || "ALL").toUpperCase(),
    q: (QS.get("q") || "").trim(),
    paused: FREEZE,
    countdown: REFRESH_SEC,
    showP2: false,
    showP3: false,
    folds: {},
    pins: [],
    pinsRev: 0,
    pinsError: "",
    pendingRefresh: null,
    dataAtHm: "",
    hasRendered: false,
    fetching: false,
    reqSeq: 0,
    appliedSeq: 0,
    inflight: 0,
    siteResetNote: "",
    fbOpen: null,
    fbSent: {},
    actForm: null,
    actBusy: false,
    actMsg: null,
    sheetRoute: null,
    focusVm: "",
    focusLun: "",
    showGroupsBar: false
  };

  var GRP = (function () {
    var saved = readLsJson(LS_GRP, {});
    return {
      on: !ONLY_TAB && !!(KIT && GROUPS_SRC),
      mode: GRP_MODES.indexOf(saved.mode) >= 0 ? saved.mode : "none",
      savedMode: GRP_MODES.indexOf(saved.mode) >= 0,
      order: saved.order === "settings" ? "settings" : "worst",
      fold: saved.fold && typeof saved.fold === "object" ? saved.fold : {},
      rules: [],
      groups: [],
      revision: 0,
      canEdit: false,
      warnings: [],
      loaded: false,
      err: "",
      select: false,
      picked: {},
      critSeen: null,
      newAt: {}
    };
  })();
  var grpNames = {};

  function initialTab() {
    if (ONLY_TAB) return ONLY_TAB;
    var h = String(window.location.hash || "").replace(/^#/, "");
    if (h.indexOf("aggr=") === 0) return "netapp";
    var first = h.split("/")[0].toLowerCase();
    if (TABS.indexOf(first) >= 0) return first;
    if (first === "whatbreaks") return "overview";
    try {
      var saved = (localStorage.getItem(LS_TAB) || "").toLowerCase();
      if (TABS.indexOf(saved) >= 0) return saved;
    } catch (e) {}
    return "overview";
  }

  /* ---------- model checks & validation ---------- */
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
  function missingGlanceKeys(doc) {
    if (!doc) return ["causes", "center_health", "verdict", "read", "counts"];
    var miss = [];
    if (!Array.isArray(doc.causes)) miss.push("causes");
    if (!Array.isArray(doc.center_health)) miss.push("center_health");
    if (!doc.verdict || typeof doc.verdict !== "object" || typeof doc.verdict.sev !== "string") miss.push("verdict");
    if (!doc.read || typeof doc.read !== "object" || !Array.isArray(doc.read.not_read)) miss.push("read");
    if (!doc.counts || typeof doc.counts !== "object") miss.push("counts");
    return miss;
  }
  function hasGlanceKeys(doc) { return missingGlanceKeys(doc).length === 0; }
  function effectiveVerdict(doc) {
    var miss = missingGlanceKeys(doc);
    if (miss.length) {
      return {
        sev: "notread",
        headline: "Not fully read",
        text: "The /api/ops answer is missing overview summary keys (" + miss.join(", ") + "). Cannot confirm status.",
        sub: "Check that the portal model update is deployed; inventory tabs still show available data."
      };
    }
    var v = doc.verdict;
    var nr = doc.read.not_read || [];
    var sev = v.sev;
    if (sev === "ok" && nr.length) sev = "notread";
    if (sev === "ok" && ST.err) sev = "notread";
    var headline = sev === "ok" ? "All good" : sev === "notread" ? "Not fully read" : sev === "crit" ? "Action needed" : "Watch";
    var text = String(v.text || "");
    if (ST.err) {
      /* the sentence of the last good read may no longer be true: "All good" goes, open problems stay as old values */
      text = "The last refresh failed" + (ST.dataAtHm ? ": these are the values from " + ST.dataAtHm : "") + ". What changed since then is unknown, not OK." + (v.sev === "ok" ? "" : " Before that: " + text);
    } else if (sev !== v.sev) {
      text = nr.map(function (f) { return f.name; }).join(", ") + " late or not read: unknown, not OK.";
    }
    return {
      sev: sev,
      headline: headline,
      text: text,
      sub: String(v.sub || "")
    };
  }

  function allOkLine(rows, one, many, what) {
    if (!rows.length) return el("p", "gl-muted", null, {text: "No " + (many || one + "s") + " known here."});
    return el("p", "gl-okline", [el("i", "gl-mark", "\u2713", {"aria-hidden": "true"}), (rows.length === 1 ? "The " : "All ") + (rows.length === 1 ? one : plural(rows.length, one, many || undefined)) + " " + what + "."]);
  }

  function nothingAt(what, list, idPrefix) {
    var p = el("p", "gl-muted gl-none-line", ["No " + what + " at "], {"data-vn-key": idPrefix + "none"});
    list.forEach(function (c, i) {
      if (i) p.appendChild(document.createTextNode(", "));
      p.appendChild(el("span", "gl-site", null, {id: idPrefix + c.code, text: c.code}));
    });
    p.appendChild(document.createTextNode(" - every " + what + " source was read and has nothing there."));
    return p;
  }

  /* ---------- center helpers (works even if center_health is missing) ---------- */
  function allCenters(doc) {
    if (!doc) return [];
    if (Array.isArray(doc.centers) && doc.centers.length) return doc.centers;
    if (Array.isArray(doc.center_health) && doc.center_health.length) {
      return doc.center_health.map(function (c) { return {code: c.code, place: c.place || ""}; });
    }
    var seen = Object.create(null), out = [];
    function addSite(code) {
      if (!code || code === "VI" || code === "unknown" || seen[code]) return;
      seen[code] = 1;
      out.push({code: code, place: ""});
    }
    (doc.vcenters || []).forEach(function (vc) { addSite(vc.site); });
    (doc.datastores || []).forEach(function (ds) { addSite(ds.site); });
    ((doc.netapp && doc.netapp.aggregates) || []).forEach(function (a) { addSite(a.site); });
    ((doc.netapp && doc.netapp.volumes) || []).forEach(function (v) { addSite(v.site); });
    return out;
  }
  function centerHealthList(doc) {
    if (doc && Array.isArray(doc.center_health) && doc.center_health.length) return doc.center_health;
    return allCenters(doc).map(function (c) {
      return {
        code: c.code,
        place: c.place || "",
        p1: 0, p2: 0, p3: 0,
        vmware: {name: "", read: false, age_text: "not read", state: "notread", hosts_total: 0, hosts_up: 0, hosts_maint: 0, n1_short: [], problems: []},
        netapp: {name: "", read: false, age_text: "not read", state: "notread", aggr_worst: null, sm_total: 0, sm_ok: 0, problems: []}
      };
    });
  }
  function inSite(x) {
    if (ST.site === "ALL") return true;
    if (ST.site === "NONE") return !x;
    return x === ST.site;
  }
  function rightsize(method, a, b) {
    if (WALL || ONLY_TAB || !RS_SRC) return null;
    try {
      return window.SARightsize[method](a, b);
    } catch (e) {
      if (UI.panes && UI.panes.rightsize) UI.panes.rightsize.textContent = "Could not display Right-sizing.";
      return null;
    }
  }
  function setSite(s) {
    ST.site = String(s || "ALL").toUpperCase();
    ST.siteResetNote = "";
    attnResetWork(true);
    rightsize("setSite", ST.site);
    renderAll(false);
  }
  function allHosts(doc) {
    var out = [];
    ((doc && doc.vcenters) || []).forEach(function (vc) {
      (vc.clusters || []).forEach(function (cl) {
        (cl.hosts || []).forEach(function (h) { out.push({host: h, cluster: cl, vc: vc}); });
      });
    });
    return out;
  }

  /* ---------- guide & pins ---------- */
  function guideOn() { try { return localStorage.getItem(LS_GUIDE) !== "off"; } catch (e) { return true; } }
  function setGuide(on) {
    writeLs(LS_GUIDE, on ? "on" : "off");
    document.documentElement.classList.toggle("gl-guide-off", !on);
  }
  document.documentElement.classList.toggle("gl-guide-off", !guideOn());

  /* ---------- toasts ---------- */
  var toastBox = null;
  function toast(msg) {
    if (!toastBox) {
      toastBox = el("div", "gl-toasts", null, {"aria-live": "polite", role: "status"});
      document.body.appendChild(toastBox);
    }
    var t = el("div", "gl-toast", null, {text: msg});
    toastBox.appendChild(t);
    setTimeout(function () {
      t.classList.add("out");
      setTimeout(function () { if (t.parentNode) t.parentNode.removeChild(t); }, 400);
    }, 2800);
  }

  /* ---------- clock ---------- */
  function hmAt(tsMs) {
    var z = (ST.data && ST.data.zone) || "UTC";
    try {
      return new Intl.DateTimeFormat("en-GB", {hour: "2-digit", minute: "2-digit", hour12: false, timeZone: z}).format(new Date(tsMs));
    } catch (e) {
      return new Date(tsMs).toISOString().slice(11, 16);
    }
  }
  function hmNow() {
    return hmAt(Date.now());
  }
  function wallUrl(on) {
    var u = new URL(window.location.href);
    if (on) {
      u.searchParams.set("wall", "1");
    } else {
      u.searchParams.delete("wall");
      u.searchParams.delete("tv");
    }
    if (u.hash === "#wall") u.hash = "";
    return u.pathname + u.search + u.hash;
  }
  function expandHref() {
    var na = (ST.data && ST.data.netapp) || {};
    return safeHref(na.expand_url, BASE);
  }
  function expandLabel() {
    var na = (ST.data && ST.data.netapp) || {};
    return na.expand_label || "Expand volume";
  }

  /* ---------- routing: hash = tab [/kind/id] ---------- */
  var scrollPos = {};
  function decoded(x) {
    try { return decodeURIComponent(x); } catch (e) { return x; }
  }
  /* the only place that decodes an id: "100%25 data" must not be decoded again on the next refresh */
  function parseHash(h) {
    h = String(h === undefined ? window.location.hash : h || "").replace(/^#/, "");
    if (ONLY_TAB) {
      if (h.indexOf("aggr=") === 0) return {tab: ONLY_TAB, kind: "aggr", id: decoded(h.slice(5))};
      var po = h.split("/");
      if (po[1]) return {tab: ONLY_TAB, kind: po[1], id: decoded(po.slice(2).join("/"))};
      return {tab: ONLY_TAB, kind: "", id: ""};
    }
    if (h === "wall") return {tab: "overview", kind: "", id: "", wall: true};
    if (h.indexOf("aggr=") === 0) {
      return {tab: "netapp", kind: "aggr", id: decoded(h.slice(5))};
    }
    if (h === "whatbreaks") {
      var d = ST.data;
      var hot = d && Array.isArray(d.causes)
        ? d.causes.filter(function (c) { return c.kind === "capacity" || c.kind === "ds_inaccessible"; })[0] || d.causes.filter(function (c) { return c.chain && (c.chain.aggr || (c.chain.dss && c.chain.dss.length)); })[0]
        : null;
      if (hot) return {tab: "overview", kind: "cause", id: hot.id};
      if (d && d.what_breaks && d.what_breaks.hottest && d.what_breaks.hottest.ds_id) {
        return {tab: "vmware", kind: "ds", id: d.what_breaks.hottest.ds_id};
      }
      return {tab: "netapp", kind: "", id: ""};
    }
    var p = h.split("/");
    var tab = TABS.indexOf(p[0]) >= 0 ? p[0] : (TABS.indexOf(ST.tab) >= 0 ? ST.tab : "overview");
    if (p[0] && TABS.indexOf(p[0]) < 0 && !p[1]) tab = "overview";
    return {tab: tab, kind: p[1] || "", id: decoded(p.slice(2).join("/"))};
  }
  function hashOf(r) {
    return "#" + r.tab + (r.kind ? "/" + r.kind + "/" + encodeURIComponent(r.id || "") : "");
  }
  function nav(r, opts) {
    opts = opts || {};
    var cur = parseHash();
    var targetHash = typeof r === "string" ? r : hashOf(r);
    var next = parseHash(targetHash);
    if (cur.tab !== next.tab && !sheetOpen()) scrollPos[cur.tab] = window.scrollY;
    if (window.location.hash === targetHash) {
      onRoute(next);
      return;
    }
    if (opts.replace) {
      history.replaceState({gl: 1, depth: (history.state && history.state.depth) || 0}, "", targetHash);
    } else {
      history.pushState({gl: 1, depth: ((history.state && history.state.depth) || 0) + 1}, "", targetHash);
    }
    onRoute(next);
  }
  function backFromSheet(toTab) {
    if (history.state && history.state.gl && history.state.depth > 0) {
      history.back();
    } else {
      nav({tab: toTab || parseHash().tab}, {replace: true});
    }
  }
  function restoreScroll(tab) {
    if (scrollPos[tab] !== undefined) window.scrollTo(0, scrollPos[tab]);
  }

  /* ---------- menus ---------- */
  function closeMenus(except) {
    document.querySelectorAll(".gl-menu-wrap.open").forEach(function (w) {
      if (w === except) return;
      w.classList.remove("open");
      var mm = w.querySelector(".gl-menu");
      if (mm) mm.hidden = true;
      var bb = w.querySelector("[aria-expanded]");
      if (bb) bb.setAttribute("aria-expanded", "false");
    });
  }
  /* one listener for every menu: panels are drawn again on each refresh, and one per menu would pile up */
  document.addEventListener("click", function (ev) {
    closeMenus(ev.target.closest ? ev.target.closest(".gl-menu-wrap") : null);
  });
  function menu(btn, items) {
    var wrap = el("div", "gl-menu-wrap");
    btn.setAttribute("aria-haspopup", "menu");
    btn.setAttribute("aria-expanded", "false");
    var m = el("div", "gl-menu", null, {role: "menu", hidden: true});
    wrap.appendChild(btn);
    wrap.appendChild(m);
    function close() {
      m.hidden = true;
      btn.setAttribute("aria-expanded", "false");
      wrap.classList.remove("open");
    }
    function build() {
      clear(m);
      var list = typeof items === "function" ? items() : items;
      list.forEach(function (it) {
        if (!it) return;
        if (it.sep) { m.appendChild(el("div", "gl-menu-sep")); return; }
        if (it.head) { m.appendChild(el("div", "gl-menu-head", null, {text: it.head})); return; }
        if (it.node) {
          it.node.addEventListener("click", function () { setTimeout(close, 0); });
          m.appendChild(it.node);
          return;
        }
        if (it.href) {
          var a = el("a", "gl-menu-item", [
            el("span", null, null, {text: it.label}),
            it.sub ? el("small", null, null, {text: it.sub}) : null
          ], {href: safeHref(it.href, BASE), role: "menuitem"});
          a.addEventListener("click", function () { close(); });
          m.appendChild(a);
          return;
        }
        var b = el("button", "gl-menu-item" + (it.checked ? " on" : ""), [
          it.checked !== undefined ? el("i", "gl-check", it.checked ? "\u2713" : "", {"aria-hidden": "true"}) : null,
          el("span", null, null, {text: it.label}),
          it.sub ? el("small", null, null, {text: it.sub}) : null
        ], {type: "button", role: "menuitem"});
        b.addEventListener("click", function (ev) {
          ev.stopPropagation();
          close();
          if (it.on) it.on();
        });
        m.appendChild(b);
      });
    }
    function open() {
      closeMenus(wrap);
      build();
      m.hidden = false;
      btn.setAttribute("aria-expanded", "true");
      wrap.classList.add("open");
      var f = m.querySelector("button, a");
      if (f) f.focus();
    }
    btn.addEventListener("click", function (ev) {
      ev.stopPropagation();
      if (m.hidden) open(); else close();
    });
    m.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape") {
        ev.stopPropagation();
        close();
        btn.focus();
      }
    });
    return wrap;
  }

  /* ---------- Share to Teams (reuses portal.js SAPortalCopy) ---------- */
  function shareButton(title, lines, opts) {
    opts = opts || {};
    if (window.SAPortalCopy && typeof window.SAPortalCopy.summaryButton === "function") {
      var btn = window.SAPortalCopy.summaryButton("VI & NetApp", title, lines || [], window.location.href);
      btn.classList.add("gl-btn", "sm");
      if (opts.cls) btn.classList.add(opts.cls);
      btn.setAttribute("data-vn-key", opts.key || ("share:" + title));
      return btn;
    }
    var fb = el("button", "gl-btn sm share-teams", "Share to Teams", {
      type: "button", title: "Share summary to Teams", "data-vn-key": opts.key || ("share:" + title)
    });
    fb.addEventListener("click", function () {
      toast("Share helper unavailable on this page");
    });
    return fb;
  }

  /* ---------- Ask ACT integration ---------- */
  function askUser() {
    var s = document.getElementById("ask-act");
    return (s && s.dataset.user) || "";
  }
  function openAskAct(question, askKey) {
    var gBtn = document.getElementById("ask-global-trigger");
    if (!gBtn) {
      toast("Ask ACT is not enabled on this portal.");
      return;
    }
    var panel = document.getElementById("ask-panel");
    if (!panel || panel.hidden) gBtn.click();
    setTimeout(function () {
      var p = document.getElementById("ask-panel");
      if (!p) return;
      var ta = p.querySelector(".ask-vm-wrap > .ask-compose > .ask-write > textarea");
      if (ta) {
        ta.value = question;
        ta.dispatchEvent(new Event("input", {bubbles: true}));
        var key = safeAskKey(askKey);
        if (key) ta.dataset.askKey = key;
        else delete ta.dataset.askKey;
        ta.focus();
      }
    }, 50);
  }
  function askActBtn(what, askKey) {
    if (!document.getElementById("ask-global-trigger")) return null;
    var b = el("button", "gl-btn sm act", [
      el("i", "gl-act-ic", "\u2731", {"aria-hidden": "true"}),
      "Ask ACT about this"
    ], {type: "button", title: "Opens Ask ACT with this row already in the question"});
    b.addEventListener("click", function () {
      openAskAct("What should I check first for " + what + "?", askKey);
    });
    return b;
  }

  /* ---------- Ask ACT row marking (sa_ask_mark_v1) ---------- */
  var ASK_MARK = {user: "", keys: [], summary: ""};
  function clearAskMarks() {
    ASK_MARK = {user: "", keys: [], summary: ""};
    try { sessionStorage.removeItem(ASK_MARK_STORE); } catch (e) {}
    applyAskMarks(false);
  }
  function applyAskMarks(scrollToFirst) {
    if (!UI.askMarkBar || !UI.panes) return;
    var prev = ROOT.querySelectorAll(".gl-ask-marked");
    for (var i = 0; i < prev.length; i++) prev[i].classList.remove("gl-ask-marked");
    if (!ASK_MARK.keys.length) {
      UI.askMarkBar.hidden = true;
      return;
    }
    var want = Object.create(null);
    ASK_MARK.keys.forEach(function (k) { want[k] = true; });
    var matched = 0, first = null;
    var nodes = ROOT.querySelectorAll("[data-ask-key]");
    for (var j = 0; j < nodes.length; j++) {
      var ak = nodes[j].getAttribute("data-ask-key");
      if (ak && want[ak]) {
        nodes[j].classList.add("gl-ask-marked");
        var foldBody = nodes[j].closest(".gl-fold-body");
        if (foldBody && foldBody.hidden) {
          foldBody.hidden = false;
          var fk = foldBody.getAttribute("data-fold-key");
          if (fk) ST.folds[fk] = true;
          var btn = foldBody.previousSibling;
          if (btn && btn.classList && btn.classList.contains("gl-fold")) {
            btn.setAttribute("aria-expanded", "true");
            if (btn.firstChild) btn.firstChild.textContent = "\u25BE";
          }
        }
        if (!first) first = nodes[j];
        matched++;
      }
    }
    var txt = UI.askMarkBar.querySelector(".gl-ask-mark-txt");
    if (txt) {
      var lbl = matched + (matched === 1 ? " row marked" : " rows marked");
      if (ASK_MARK.summary) lbl += ": " + ASK_MARK.summary;
      txt.textContent = lbl;
    }
    UI.askMarkBar.hidden = false;
    if (scrollToFirst && first && first.scrollIntoView) first.scrollIntoView({block: "center"});
  }
  function markFromAskAct(payload) {
    if (!payload || !Array.isArray(payload.keys)) return;
    var cleaned = payload.keys.map(safeAskKey).filter(Boolean);
    if (!cleaned.length) { clearAskMarks(); return; }
    ASK_MARK = {user: askUser(), keys: cleaned, summary: String(payload.summary || "").slice(0, 180)};
    try { sessionStorage.setItem(ASK_MARK_STORE, JSON.stringify(ASK_MARK)); } catch (e) {}
    if (!ONLY_TAB) {
      var hasNa = cleaned.some(function (k) { return /^(vol|ag|sm|ns)-/.test(k); });
      var hasCa = cleaned.some(function (k) { return /^ca-/.test(k); });
      var wantTab = hasCa ? "overview" : (hasNa ? "netapp" : "vmware");
      if (ST.tab !== wantTab) {
        nav({tab: wantTab}, {replace: true});
      } else if (ST.data) {
        renderAll(false);
      }
    } else if (ST.data) {
      renderAll(false);
    }
    applyAskMarks(true);
  }
  window.viNetAppMark = markFromAskAct;
  try {
    var pendingMark = sessionStorage.getItem(ASK_MARK_STORE);
    if (pendingMark) {
      var parsedMark = JSON.parse(pendingMark);
      if (!askUser() || !parsedMark || parsedMark.user !== askUser()) {
        sessionStorage.removeItem(ASK_MARK_STORE);
      } else if (Array.isArray(parsedMark.keys)) {
        ASK_MARK = {
          user: parsedMark.user,
          keys: parsedMark.keys.map(safeAskKey).filter(Boolean),
          summary: String(parsedMark.summary || "").slice(0, 180)
        };
        if (ASK_MARK.keys.length && !ONLY_TAB) ST.tab = "vmware";
      }
    }
  } catch (e) {}

  /* ---------- feedback (POST /api/ops/feedback with CSRF token) ---------- */
  function submitFeedback(fb, comment) {
    fetch(FB_SRC, {
      method: "POST",
      credentials: "same-origin",
      headers: {"Content-Type": "application/json", "X-Portal-Token": csrfToken()},
      body: JSON.stringify({
        item_id: fb.id,
        item_type: fb.itemType || "alert",
        item_title: fb.title || fb.id,
        rating: fb.rating,
        comment: comment || "",
        layout: ST.tab
      })
    }).then(function (r) {
      return readResponseJson(r).then(function (d) { return {ok: r.ok, d: d}; });
    }).then(function (res) {
      if (res.ok) {
        ST.fbSent[fb.id] = fb.rating;
        ST.fbOpen = null;
        toast("Feedback saved (" + fb.rating + ") for " + (fb.title || fb.id));
        refreshOpenSheet();
      } else {
        toast((res.d && res.d.error) || "Could not save feedback");
      }
    }).catch(function (err) {
      toast((err && err.message) || "Network error saving feedback");
    });
  }
  function feedbackMenu(id, title, itemType) {
    var me = (ST.data && ST.data.me) || {};
    if (me.can_feedback === false) return null;
    var sent = ST.fbSent[id] || "";
    var lbl = sent ? ("Feedback: " + sent) : "Feedback";
    var b = el("button", "gl-btn sm" + (sent ? " on" : ""), [
      el("span", null, null, {text: lbl}),
      el("span", "gl-chev", "\u25BE", {"aria-hidden": "true"})
    ], {type: "button", title: "Tell the portal whether this row helped"});
    var items = [
      {head: "Was this row\u2026"},
      {label: "Useful", checked: sent === "useful", on: function () { ST.fbOpen = {id: id, itemType: itemType || "alert", title: title, rating: "useful"}; refreshOpenSheet(); }},
      {label: "Wrong", checked: sent === "wrong", on: function () { ST.fbOpen = {id: id, itemType: itemType || "alert", title: title, rating: "wrong"}; refreshOpenSheet(); }},
      {label: "Noisy", checked: sent === "noisy", on: function () { ST.fbOpen = {id: id, itemType: itemType || "alert", title: title, rating: "noisy"}; refreshOpenSheet(); }}
    ];
    if (me.is_admin) {
      items.push({sep: true}, {label: "Open the feedback log", href: FB_LIST});
    }
    return menu(b, items);
  }
  function feedbackForm(itemId) {
    if (!ST.fbOpen || ST.fbOpen.id !== itemId) return null;
    var fb = ST.fbOpen;
    var inp = el("input", "gl-input", null, {
      type: "text", maxlength: "500",
      placeholder: "Optional note (" + fb.rating + ")\u2026",
      "aria-label": "Feedback comment"
    });
    var sendBtn = el("button", "gl-btn sm primary", "Send feedback", {type: "button"});
    sendBtn.addEventListener("click", function () {
      if (ST.fbOpen) submitFeedback(ST.fbOpen, inp.value.trim());
    });
    var cancelBtn = el("button", "gl-btn sm", "Cancel", {type: "button"});
    cancelBtn.addEventListener("click", function () { ST.fbOpen = null; refreshOpenSheet(); });
    return el("div", "gl-fb-pop", [
      el("div", "gl-lbl", null, {text: "Mark as " + fb.rating + " \u00B7 " + (fb.title || fb.id)}),
      el("div", "gl-fb-row", [inp, sendBtn, cancelBtn])
    ], {"data-vn-key": "fb-pop:" + itemId});
  }

  /* ---------- host actions (maintenance / unmanage / re-manage) ---------- */
  function canRunOps() {
    var me = (ST.data && ST.data.me) || {};
    return !!(me.actions_enabled && me.can_run);
  }
  function submitHostAction(fqdn, action, duration, reason, confirmation) {
    if (ST.actBusy) return;
    ST.actBusy = true;
    ST.actMsg = {host: fqdn, cls: "", text: "Launching action\u2026"};
    refreshOpenSheet();
    var payload = {hosts: [fqdn], action: action, duration: duration || "", reason: reason || ""};
    if (confirmation) payload.confirmation = confirmation;
    fetch(BASE + "api/ops/action", {
      method: "POST",
      credentials: "same-origin",
      headers: {"Content-Type": "application/json", "X-Portal-Token": csrfToken()},
      body: JSON.stringify(payload)
    }).then(function (r) {
      return readResponseJson(r).then(function (d) { return {ok: r.ok, status: r.status, d: d}; });
    }).then(function (res) {
      ST.actBusy = false;
      if (res.ok) {
        var jid = (res.d && (res.d.job || res.d.job_id || res.d.id)) || "";
        ST.actMsg = {host: fqdn, cls: "ok", text: "Launched " + ((res.d && res.d.template) || action) + (jid ? " (job " + jid + ")" : "") + ".", job: jid};
        ST.actForm = null;
        toast(ST.actMsg.text);
      } else {
        ST.actMsg = {host: fqdn, cls: "err", text: (res.d && res.d.error) || ("Action refused (HTTP " + res.status + ")")};
      }
      refreshOpenSheet();
    }).catch(function (err) {
      ST.actBusy = false;
      ST.actMsg = {host: fqdn, cls: "err", text: (err && err.message) || "Network error launching action"};
      refreshOpenSheet();
    });
  }
  function hostActionForm(hostFqdn) {
    if (!ST.actForm || ST.actForm.host !== hostFqdn) {
      if (ST.actMsg && ST.actMsg.host === hostFqdn) {
        return el("div", "gl-act-form", [
          el("div", "gl-act-status " + ST.actMsg.cls, [
            el("span", null, null, {text: ST.actMsg.text}),
            ST.actMsg.job ? el("span", null, [" ", el("a", null, "Open job", {href: BASE + "jobs/" + encodeURIComponent(String(ST.actMsg.job))})]) : null
          ])
        ], {"data-vn-key": "act-msg:" + hostFqdn});
      }
      return null;
    }
    var kind = ST.actForm.kind;
    var isMaint = kind === "maint";
    var actSel = el("select", "gl-input", isMaint ? [
      el("option", null, "Start maintenance mode", {value: "enter_maintenance"}),
      el("option", null, "Exit maintenance mode", {value: "exit_maintenance"})
    ] : [
      el("option", null, "Unmanage in SolarWinds", {value: "unmanage"}),
      el("option", null, "Re-manage in SolarWinds", {value: "remanage"})
    ], {"aria-label": "Action"});
    if (ST.actForm.defaultAction) actSel.value = ST.actForm.defaultAction;
    var durInp = el("input", "gl-input", null, {type: "text", placeholder: "e.g. 2h or 4h", value: isMaint ? "" : "4h", "aria-label": "Duration"});
    var reasonInp = el("input", "gl-input", null, {type: "text", placeholder: "Change ticket or reason", "aria-label": "Reason"});
    var goBtn = el("button", "gl-btn sm primary", "Run action", {type: "button", disabled: ST.actBusy});
    goBtn.addEventListener("click", function () {
      ST.actMsg = {host: hostFqdn, cls: "", text: ""};
      submitHostAction(hostFqdn, actSel.value, durInp.value.trim(), reasonInp.value.trim(), "");
    });
    var cancelBtn = el("button", "gl-btn sm", "Cancel", {type: "button"});
    cancelBtn.addEventListener("click", function () { ST.actForm = null; refreshOpenSheet(); });
    return el("div", "gl-act-form", [
      el("h4", null, null, {text: (isMaint ? "Host maintenance mode" : "SolarWinds unmanage / re-manage") + " \u00B7 " + hostFqdn}),
      el("label", null, ["Action", actSel]),
      !isMaint ? el("label", null, ["Duration", durInp]) : null,
      el("label", null, ["Reason / ticket", reasonInp]),
      ST.actMsg && ST.actMsg.text ? el("div", "gl-act-status " + ST.actMsg.cls, null, {text: ST.actMsg.text}) : null,
      el("div", "gl-actions", [goBtn, cancelBtn])
    ], {"data-vn-key": "act-form:" + hostFqdn + ":" + kind});
  }

  /* ---------- fly-out detail sheet ---------- */
  var sheet = null, sheetState = {open: false, lastFocus: null};
  function ensureSheet() {
    if (sheet) return sheet;
    sheet = el("aside", "gl-sheet", null, {
      role: "dialog", "aria-modal": "false", "aria-labelledby": "gl-sheet-title", hidden: true
    });
    var head = el("div", "gl-sheet-head");
    var backBtn = el("button", "gl-btn gl-back", [
      el("span", "gl-chev", null, {text: "\u2190", "aria-hidden": "true"}),
      "Back"
    ], {type: "button", title: "Back to the list (Esc)", "data-act": "sheet-back"});
    backBtn.addEventListener("click", function () { closeSheet(true); });
    var crumbs = el("nav", "gl-crumbs", null, {"aria-label": "Where you are"});
    var x = el("button", "gl-x", "\u00D7", {type: "button", "aria-label": "Close (Esc)", title: "Close (Esc)"});
    x.addEventListener("click", function () { closeSheet(true); });
    head.appendChild(backBtn);
    head.appendChild(crumbs);
    head.appendChild(x);
    sheet.appendChild(head);
    sheet.appendChild(el("div", "gl-sheet-body"));
    document.body.appendChild(sheet);
    return sheet;
  }
  function openSheet(o) {
    var s = ensureSheet();
    var crumbs = s.querySelector(".gl-crumbs");
    var body = s.querySelector(".gl-sheet-body");
    var nextCrumbs = el("nav", "gl-crumbs");
    (o.crumbs || []).forEach(function (c, i) {
      if (i) nextCrumbs.appendChild(el("span", "gl-crumb-sep", "\u203A", {"aria-hidden": "true"}));
      if (c.hash) {
        var a = el("a", "gl-crumb", null, {href: c.hash, text: c.label});
        a.addEventListener("click", function (ev) { ev.preventDefault(); nav(c.hash); });
        nextCrumbs.appendChild(a);
      } else {
        nextCrumbs.appendChild(el("span", "gl-crumb cur", null, {text: c.label, "aria-current": "page"}));
      }
    });
    clear(crumbs);
    while (nextCrumbs.firstChild) crumbs.appendChild(nextCrumbs.firstChild);

    var title = el("div", "gl-sheet-title", null, {"data-vn-key": "sh:title"});
    if (o.eyebrow) title.appendChild(el("div", "gl-eyebrow", null, {text: o.eyebrow}));
    var row = el("div", "gl-sheet-trow", [el("h2", null, null, {id: "gl-sheet-title", text: o.title})]);
    if (o.sev) row.appendChild(sevChip(o.sev, o.sevText));
    title.appendChild(row);
    if (o.sub) title.appendChild(el("p", "gl-sub", null, {text: o.sub}));
    var nextBody = el("div", "gl-sheet-body", [title]);
    add(nextBody, o.body);
    keyParts(nextBody);

    var wasOpen = sheetState.open;
    if (o.isRefresh && wasOpen) {
      patchChildrenByKey(body, nextBody, true);
    } else {
      clear(body);
      while (nextBody.firstChild) body.appendChild(nextBody.firstChild);
      body.scrollTop = 0;
    }
    if (!wasOpen) {
      var ae = document.activeElement;
      sheetState.lastFocus = (ae && ae !== document.body) ? ae : null;
      sheetState.open = true;
      s.hidden = false;
      document.documentElement.classList.add("gl-sheet-open");
      var f = s.querySelector(".gl-back");
      if (f) f.focus({preventScroll: true});
    }
  }
  function closeSheet(viaUser) {
    if (!sheet || !sheetState.open) return;
    sheetState.open = false;
    ST.sheetRoute = null;
    ST.focusLun = "";
    sheet.hidden = true;
    document.documentElement.classList.remove("gl-sheet-open");
    var lf = sheetState.lastFocus;
    sheetState.lastFocus = null;
    if (lf && lf.isConnected && lf.focus) {
      try { lf.focus({preventScroll: true}); } catch (e) {}
    }
    if (viaUser) {
      var r = parseHash();
      if (r.kind) backFromSheet(r.tab);
    }
  }
  function sheetOpen() { return sheetState.open; }
  function refreshOpenSheet() {
    if (sheetState.open && ST.sheetRoute && ST.data) {
      detail(ST.sheetRoute, true);
    }
  }

  /* ---------- small reusable view parts ---------- */
  function kv(label, val, opts) {
    opts = opts || {};
    return el("div", "gl-kv" + (opts.cls ? " " + opts.cls : ""), [el("dt", null, label), el("dd", opts.num ? "num" : null, val)]);
  }
  function kvList(rows) {
    var dl = el("dl", "gl-kvs");
    rows.forEach(function (r) { if (r) dl.appendChild(r); });
    return dl;
  }
  function h3(text, extra) { return el("h3", "gl-h3", [text, extra || null]); }
  function foldBtn(foldKey, label, target, opts) {
    opts = opts || {};
    var open = ST.folds[foldKey] !== undefined ? !!ST.folds[foldKey] : !!opts.open;
    target.hidden = !open;
    target.setAttribute("data-fold-key", foldKey);
    function foldText(lbl, isOpen) {
      return String(lbl || "").replace(/ - show them$/, isOpen ? " - hide" : /^1 /.test(String(lbl || "")) ? " - show it" : " - show them");
    }
    var b = el("button", "gl-fold", [
      el("span", "gl-chev", open ? "\u25BE" : "\u25B8", {"aria-hidden": "true"}),
      el("span", null, null, {text: foldText(label, open)})
    ], {type: "button", "aria-expanded": open ? "true" : "false", "data-vn-key": "fold:" + foldKey, "data-fold-btn": foldKey, "data-fold-label": label});
    b.addEventListener("click", function () {
      var curOpen = b.getAttribute("aria-expanded") === "true";
      var nextOpen = !curOpen;
      var curTarget = b.nextElementSibling && b.nextElementSibling.getAttribute && b.nextElementSibling.getAttribute("data-fold-key") === foldKey
        ? b.nextElementSibling
        : target;
      ST.folds[foldKey] = nextOpen;
      if (curTarget) curTarget.hidden = !nextOpen;
      b.setAttribute("aria-expanded", nextOpen ? "true" : "false");
      b.firstChild.textContent = nextOpen ? "\u25BE" : "\u25B8";
      b.lastChild.textContent = foldText(b.getAttribute("data-fold-label"), nextOpen);
      if (opts.onToggle) opts.onToggle(nextOpen);
    });
    return b;
  }
  function serviceChips(services, max) {
    var w = el("div", "gl-svcs");
    (services || []).slice(0, max || 6).forEach(function (s) {
      w.appendChild(el("span", "gl-svc p-" + String(s.pri || "p3").toLowerCase(), [
        el("b", null, null, {text: s.pri || ""}),
        el("span", null, null, {text: s.name || "", title: s.name || ""}),
        s.vms ? el("small", "num", null, {text: s.vms + " VMs"}) : null
      ], {title: (s.name || "") + " (" + (s.pri || "") + ")" + (s.vms ? " - " + s.vms + " VMs" : "")}));
    });
    if ((services || []).length > (max || 6)) {
      w.appendChild(el("span", "gl-svc more", null, {text: "+" + (services.length - (max || 6)) + " more"}));
    }
    return w;
  }
  function serviceText(services) {
    var by = {};
    (services || []).forEach(function (x) {
      var p = x.pri || "P3";
      (by[p] = by[p] || []).push(x.name || "");
    });
    var parts = [];
    ["P1", "P2", "P3"].forEach(function (p) {
      if (!by[p]) return;
      var names = by[p], shown = names.slice(0, p === "P1" ? 3 : 1);
      parts.push(p + " " + shown.join(", ") + (names.length > shown.length ? " +" + (names.length - shown.length) : ""));
    });
    return parts.join(" \u00B7 ");
  }
  function vmList(vms, opts) {
    opts = opts || {};
    var by = {};
    (vms || []).forEach(function (vm) {
      var s = vm.svc || "Other";
      (by[s] = by[s] || {name: s, pri: vm.pri || "P3", vms: []}).vms.push(vm);
    });
    var groups = Object.keys(by).map(function (k) { return by[k]; }).sort(function (a, b) {
      return a.pri.localeCompare(b.pri) || b.vms.length - a.vms.length || a.name.localeCompare(b.name);
    });
    var w = el("div", "gl-vmlist");
    if (!groups.length) {
      w.appendChild(el("p", "gl-muted", "No VMs read on this object."));
      return w;
    }
    var shown = 0, cap = opts.cap || 8;
    var rest = el("div", "gl-vmlist-rest");
    groups.forEach(function (g) {
      var box = el("div", "gl-vmgroup");
      box.appendChild(el("div", "gl-vmgroup-h", [
        el("b", "gl-pri p-" + g.pri.toLowerCase(), null, {text: g.pri}),
        el("span", null, null, {text: g.name}),
        el("small", "num", null, {text: plural(g.vms.length, "VM")})
      ]));
      var ul = el("ul", "gl-vms");
      g.vms.forEach(function (vm) {
        var li = el("li", opts.hit && opts.hit === vm.name ? "hit" : null, [
          vmNameNode(vm),
          vm.power && vm.power !== "Powered On" && vm.power !== "poweredOn" ? el("span", "gl-chip s-notread xs", vm.power === "Powered Off" || vm.power === "poweredOff" ? "off" : String(vm.power).toLowerCase()) : null,
          vm.ad_dc ? el("span", "gl-chip s-info xs", "AD DC", {title: "Active Directory domain controller"}) : null,
          opts.host && vm.host ? el("small", "gl-muted", null, {text: vm.host}) : null
        ]);
        ul.appendChild(li);
      });
      box.appendChild(ul);
      (shown < cap ? w : rest).appendChild(box);
      shown += g.vms.length;
    });
    if (rest.childNodes.length) {
      var rem = (vms || []).length - w.querySelectorAll(".gl-vms li").length;
      w.appendChild(foldBtn(opts.foldKey || ("vms:" + (opts.title || "list")), "Show " + plural(rem, "more VM"), rest));
      w.appendChild(rest);
    }
    return w;
  }
  // Only what the server matched to this one volume, for a person who may open it.
  function volLinks(v) {
    return (v && (v.expand_href || v.expand_options || v.expand_why) ? ["expand"] : []).concat(v && v.snapshots_href ? ["snapshots"] : []);
  }
  // The form opens with this item selected. Several LUNs: the person picks one. Neither: say why, never an empty form.
  function expandBtn(o, label) {
    label = label || expandLabel();
    if (o && o.expand_href) {
      return el("a", "gl-btn sm", [label, el("span", "gl-chev", "\u203A", {"aria-hidden": "true"})], {
        href: safeHref(o.expand_href, expandHref()), "data-expand-link": "1", title: "Open the expand form with this one selected"
      });
    }
    var opts = (o && o.expand_options) || [];
    if (opts.length) {
      var wrap = menu(el("button", "gl-btn sm", [label, el("span", "gl-chev", "\u25BE", {"aria-hidden": "true"})],
        {type: "button", "data-expand-menu": "1", title: "Pick which one to expand"}), [{head: "Expand which one?"}].concat(opts));
      wrap.classList.add("gl-expand-pick");
      return wrap;
    }
    return o && o.expand_why ? el("span", "gl-muted gl-expand-why", null, {text: "Expand not offered: " + o.expand_why}) : null;
  }
  function actionRow(ctx) {
    var row = el("div", "gl-actions");
    var ab = askActBtn(ctx.what, ctx.askKey);
    if (ab) row.appendChild(ab);
    (ctx.links || []).forEach(function (k) {
      if (k === "ask_act" || k === "act_host") return;
      if (k === "actions_maint" && ctx.hostFqdn) {
        if (!canRunOps()) return;
        var bm = el("button", "gl-btn sm", "Maintenance mode", {type: "button", title: "Run VMware - host maintenance mode"});
        bm.addEventListener("click", function () { ST.actForm = {host: ctx.hostFqdn, kind: "maint"}; ST.actMsg = null; refreshOpenSheet(); });
        row.appendChild(bm);
      } else if (k === "actions_unmanage" && ctx.hostFqdn) {
        if (!canRunOps()) return;
        var bu = el("button", "gl-btn sm", "Unmanage / Re-manage", {type: "button", title: "Run SolarWinds - unmanage / re-manage hosts"});
        bu.addEventListener("click", function () { ST.actForm = {host: ctx.hostFqdn, kind: "unmanage"}; ST.actMsg = null; refreshOpenSheet(); });
        row.appendChild(bu);
      } else if (k === "expand") {
        var xb = expandBtn(ctx.expand || ctx.volume, ctx.expandLabel);
        if (xb) row.appendChild(xb);
      } else if (k === "snapshots") {
        row.appendChild(el("a", "gl-btn sm", ["NetApp snapshots", el("span", "gl-chev", "\u203A", {"aria-hidden": "true"})], {
          href: safeHref((ctx.volume || {}).snapshots_href, BASE + "ops/snapshots"), title: "Open NetApp snapshots page"
        }));
      } else if (k === "snapmirror") {
        row.appendChild(el("a", "gl-btn sm", ["SnapMirror page", el("span", "gl-chev", "\u203A", {"aria-hidden": "true"})], {
          href: BASE + "ops/snapmirror", title: "Open SnapMirror page"
        }));
      }
    });
    row.appendChild(shareButton(ctx.what, ctx.shareLines || [ctx.what], {key: "sh-share:" + (ctx.pinId || ctx.what)}));
    if (ctx.feedback) {
      var fm = feedbackMenu(ctx.id, ctx.what, ctx.itemType || "alert");
      if (fm) row.appendChild(fm);
    }
    return row;
  }
  function guideBlock(kind) {
    var rb = RUNBOOK[kind] || RUNBOOK.other;
    if (!rb.means) return null;
    var box = el("section", "gl-guide-box", null, {"aria-label": "Guide"});
    var inner = el("div", "gl-guide-inner"), seen = {};
    inner.appendChild(el("h4", null, "What this means"));
    inner.appendChild(el("p", null, [withTerms(rb.means, seen)]));
    if (rb.first.length) {
      inner.appendChild(el("h4", null, "Check first"));
      var ol = el("ol");
      rb.first.forEach(function (s) { ol.appendChild(el("li", null, [withTerms(s, seen)])); });
      inner.appendChild(ol);
    }
    if (rb.then.length) {
      inner.appendChild(el("h4", null, "Then"));
      var ol2 = el("ol");
      rb.then.forEach(function (s) { ol2.appendChild(el("li", null, [withTerms(s, seen)])); });
      inner.appendChild(ol2);
    }
    if (rb.source) inner.appendChild(el("p", "gl-source", null, {text: "Practice: " + rb.source}));
    var head = el("div", "gl-guide-head", [
      el("span", "gl-guide-tag", [el("i", null, "\u2139", {"aria-hidden": "true"}), "Guide"]),
      el("span", "gl-muted", "for someone new to VI")
    ]);
    var tog = el("button", "gl-link", null, {type: "button", text: guideOn() ? "Hide" : "Show"});
    tog.addEventListener("click", function () {
      var hid = inner.hidden = !inner.hidden;
      tog.textContent = hid ? "Show" : "Hide";
    });
    head.appendChild(tog);
    box.appendChild(head);
    box.appendChild(inner);
    if (!guideOn()) inner.hidden = true;
    return box;
  }
  function rawAlerts(ids) {
    var d = ST.data;
    if (!d || !ids || !ids.length) return null;
    var idSet = Object.create(null);
    ids.forEach(function (i) { idSet[i] = 1; });
    var al = ((d.alerts && d.alerts.items) || []).filter(function (a) { return !!(idSet[a.id] || idSet[a.key]); });
    if (!al.length) return null;
    var ul = el("ul", "gl-raw");
    al.forEach(function (a) {
      ul.appendChild(el("li", null, [
        sevChip(priSev(a.pri), a.pri, {cls: "xs"}),
        el("span", null, null, {text: a.title}),
        el("small", "gl-muted", null, {text: " \u00B7 " + (a.desc || "") + (a.age ? " \u00B7 " + a.age : "") + (a.stale && a.stale_label ? " \u00B7 " + a.stale_label : "")})
      ]));
    });
    var box = el("div", "gl-raw-box");
    box.appendChild(foldBtn("raw:" + ids[0], plural(al.length, "raw alert") + " behind this row", ul));
    box.appendChild(ul);
    return box;
  }

  /* ---------- lookups (disambiguate duplicates across vCenters / clusters) ---------- */
  function findHost(idOrShort) {
    var list = allHosts(ST.data);
    for (var i = 0; i < list.length; i++) {
      if (list[i].host.id === idOrShort || list[i].host.name === idOrShort) return list[i];
    }
    for (var j = 0; j < list.length; j++) {
      if (list[j].host.short === idOrShort) return list[j];
    }
    return null;
  }
  function findCluster(idOrName) {
    var d = ST.data;
    if (!d) return null;
    var vcs = d.vcenters || [], metas = (d.vmware && d.vmware.clusters) || [];
    var byName = null;
    for (var i = 0; i < vcs.length; i++) {
      var cls = vcs[i].clusters || [];
      for (var j = 0; j < cls.length; j++) {
        var cl = cls[j];
        /* two datacenters of one vCenter can both have a cluster of this name: the id decides */
        var m = metas.filter(function (x) { return x.id && x.id === cl.id; })[0]
          || metas.filter(function (x) { return !(x.id && cl.id) && x.name === cl.name && (!x.vc || x.vc === vcs[i].name); })[0] || null;
        var hit = {cluster: cl, vc: vcs[i], meta: m};
        if ((cl.id && cl.id === idOrName) || (m && m.id === idOrName)) return hit;
        if (cl.name === idOrName) byName = byName || hit;
      }
    }
    return byName;
  }
  function findDs(idOrName) {
    var dss = (ST.data && ST.data.datastores) || [];
    return dss.filter(function (x) { return x.id === idOrName; })[0] ||
           dss.filter(function (x) { return x.name === idOrName; })[0] ||
           hxCachedObj("ds", idOrName) || null;
  }
  function findVol(idOrName) {
    var vols = (ST.data && ST.data.netapp && ST.data.netapp.volumes) || [];
    return vols.filter(function (x) { return x.id === idOrName; })[0] ||
           vols.filter(function (x) { return x.name === idOrName; })[0] ||
           hxCachedObj("vol", idOrName) || null;
  }
  function findAggr(idOrName) {
    var ags = (ST.data && ST.data.netapp && ST.data.netapp.aggregates) || [];
    return ags.filter(function (x) { return x.id === idOrName; })[0] ||
           ags.filter(function (x) { return x.name === idOrName; })[0] ||
           hxCachedObj("aggr", idOrName) || null;
  }
  function findSm(id) {
    var sms = (ST.data && ST.data.netapp && ST.data.netapp.snapmirror) || [];
    return sms.filter(function (x) { return x.id === id || x.dst === id; })[0] || hxCachedObj("copy", id);
  }
  function findNode(name) {
    var nodes = (ST.data && ST.data.netapp && ST.data.netapp.nodes) || [];
    return nodes.filter(function (x) { return x.node === name; })[0] || null;
  }
  function findCause(id) {
    var cs = (ST.data && ST.data.causes) || [];
    return cs.filter(function (c) { return c.id === id; })[0] || null;
  }
  function causesFor(objKind, name, objId) {
    var cs = (ST.data && ST.data.causes) || [];
    return cs.filter(function (c) {
      if (objId && c.obj_id === objId) return true;
      if (c.obj_name === name || c.obj_id === name) return true;
      if (c.members && c.members.some(function (m) { return m.name === name; })) return true;
      var ch = c.chain || {};
      if (objKind === "ds" && (ch.dss || []).some(function (x) { return x.name === name; })) return true;
      if (objKind === "vol" && (ch.vols || []).some(function (x) { return x.name === name; })) return true;
      if (objKind === "aggr" && (ch.aggr === name || (objId && ch.aggr_id === objId))) return true;
      if (objKind === "host" && ch.host === name) return true;
      return false;
    });
  }

  /* ---------- chain picture (inside detail sheet) ---------- */
  function chainPicture(ch) {
    var d = ST.data;
    var na = (d && d.netapp) || {};
    var vmw = (d && d.vmware) || {};
    var w = el("div", "gl-chain", null, {role: "group", "aria-label": "How the parts hang together"});
    function node(kind, label, lines, sev, hash) {
      var n = el(hash ? "a" : "div", "gl-chain-node s-" + sevOf(sev).cls, null, hash ? {href: hash, title: "Open " + label} : {});
      n.appendChild(el("span", "gl-chain-kind", [term(kind)]));
      n.appendChild(el("span", "gl-chain-name", null, {text: label, title: label}));
      (lines || []).forEach(function (l) { n.appendChild(el("span", "gl-chain-line num", null, {text: l, title: l})); });
      if (hash) n.addEventListener("click", function (ev) { if (ev.target.closest(".gl-term")) return; ev.preventDefault(); nav(hash); });
      return n;
    }
    function arrow(t) { return el("span", "gl-chain-arrow", [el("i", null, "\u2192", {"aria-hidden": "true"}), t ? el("small", null, null, {text: t}) : null]); }
    var hosts = ch.hosts || [];
    var hostLabel = ch.host ? ch.host : (hosts.length ? plural(hosts.length, "host") : "hosts");
    var cl = ch.cluster || "";
    w.appendChild(node("host", hostLabel, [cl ? "cluster " + cl.replace(/^DC-/, "") : (ch.site || "")], ch.host ? "crit" : "ok", ch.host ? "#vmware/host/" + encodeURIComponent(ch.host) : null));
    w.appendChild(arrow("mounts"));
    var dss = ch.dss || [];
    if (dss.length) {
      var box = el("div", "gl-chain-stack");
      dss.slice(0, 3).forEach(function (x) {
        var dsObj = findDs(x.id || x.name);
        var dw = (dsObj && isNum(dsObj.warn)) ? dsObj.warn : vmw.ds_warn;
        var dc = (dsObj && isNum(dsObj.crit)) ? dsObj.crit : vmw.ds_crit;
        var sev = !isNum(x.pct) ? "notread" : (isNum(dc) && x.pct >= dc) ? "crit" : (isNum(dw) && x.pct >= dw) ? "warn" : "ok";
        box.appendChild(node("datastore", x.name, [pctTxt(x.pct) + " used \u00B7 " + (x.vms || 0) + " VMs" + (x.p1 ? " (" + x.p1 + " P1)" : "")], sev, "#vmware/ds/" + encodeURIComponent(x.id || x.name)));
      });
      if (dss.length > 3) box.appendChild(el("div", "gl-chain-more", null, {text: "+" + (dss.length - 3) + " more"}));
      w.appendChild(box);
    } else {
      w.appendChild(node("datastore", "no datastore", ["volume not mounted"], "ok"));
    }
    w.appendChild(arrow("is the volume"));
    var vols = ch.vols || [];
    if (vols.length) {
      var vb = el("div", "gl-chain-stack");
      vols.slice(0, 3).forEach(function (v) {
        var vObj = findVol(v.id || v.name);
        var vw = (vObj && isNum(vObj.warn)) ? vObj.warn : na.vol_warn;
        var vc = (vObj && isNum(vObj.crit)) ? vObj.crit : na.vol_crit;
        var sev = !isNum(v.pct) ? "notread" : (isNum(vc) && v.pct >= vc) ? "crit" : (isNum(vw) && v.pct >= vw) ? "warn" : "ok";
        vb.appendChild(node("volume", v.name, [pctTxt(v.pct) + " used" + (isNum(v.snap_pct) ? " \u00B7 snapshots " + Math.round(v.snap_pct) + " % of reserve" : "")], sev, "#netapp/vol/" + encodeURIComponent(v.id || v.name)));
      });
      if (vols.length > 3) vb.appendChild(el("div", "gl-chain-more", null, {text: "+" + (vols.length - 3) + " more"}));
      w.appendChild(vb);
    } else {
      w.appendChild(node("volume", "no volume read", ["mapping not available"], "notread"));
    }
    w.appendChild(arrow("lives in"));
    var agObj = findAggr(ch.aggr_id || ch.aggr);
    var aw = (agObj && isNum(agObj.warn)) ? agObj.warn : na.aggr_warn;
    var ac = (agObj && isNum(agObj.crit)) ? agObj.crit : na.aggr_crit;
    var aSev = !isNum(ch.aggr_pct) ? "notread" : (isNum(ac) && ch.aggr_pct >= ac) ? "crit" : (isNum(aw) && ch.aggr_pct >= aw) ? "warn" : "ok";
    w.appendChild(node("aggregate", ch.aggr || "aggregate", [
      isNum(ch.aggr_pct) ? pctTxt(ch.aggr_pct) + " used" : "not read",
      ch.site ? "NetApp " + ch.site : ""
    ], aSev, (ch.aggr_id || ch.aggr) ? "#netapp/aggr/" + encodeURIComponent(ch.aggr_id || ch.aggr) : null));
    return w;
  }

  /* ---------- search ---------- */
  function searchIndex(d) {
    if (!d) return [];
    var ix = [];
    (d.vcenters || []).forEach(function (vc) {
      ix.push({kind: "vCenter", name: vc.short || vc.name, site: vc.site, sub: vc.name, hash: "#vmware/vcenter/" + encodeURIComponent(vc.short || vc.name)});
      (vc.clusters || []).forEach(function (cl) {
        ix.push({kind: "Cluster", name: cl.name, site: vc.site, sub: plural((cl.hosts || []).length, "host"), hash: "#vmware/cluster/" + encodeURIComponent(cl.id || cl.name)});
        (cl.hosts || []).forEach(function (h) {
          var hKey = h.id || h.short || h.name;
          ix.push({kind: "Host", name: h.short || h.name, site: h.site, sub: cl.name + " \u00B7 " + stateWord(h.state === "maint" ? "maint" : h.state), hash: "#vmware/host/" + encodeURIComponent(hKey), sev: h.state});
          (h.vms || []).forEach(function (vm) {
            ix.push({kind: "VM", name: vm.name, site: h.site, sub: (vm.svc || "") + (vm.pri ? " (" + vm.pri + ")" : "") + " on " + (h.short || h.name), hash: "#vmware/host/" + encodeURIComponent(hKey), vm: vm.name});
          });
        });
      });
    });
    (d.datastores || []).forEach(function (x) {
      ix.push({kind: "Datastore", name: x.name, site: x.site, sub: pctTxt(x.used_pct) + " used \u00B7 " + (x.vm_count || 0) + " VMs", hash: "#vmware/ds/" + encodeURIComponent(x.id || x.name), sev: x.sev});
    });
    var na = d.netapp || {};
    (na.aggregates || []).forEach(function (x) {
      ix.push({kind: "Aggregate", name: x.name, site: x.site, sub: pctTxt(x.pct) + " used \u00B7 " + (x.cluster || ""), hash: "#netapp/aggr/" + encodeURIComponent(x.id || x.name), sev: x.sev});
    });
    (na.volumes || []).forEach(function (x) {
      ix.push({kind: "Volume", name: x.name, site: x.site, sub: pctTxt(x.pct) + " used \u00B7 " + (x.ds_name && x.ds_name !== "\u2014" ? x.ds_name : "no datastore"), hash: "#netapp/vol/" + encodeURIComponent(x.id || x.name), sev: x.sev});
    });
    (na.snapmirror || []).forEach(function (x) {
      var dn = String(x.dst || "").split(":")[1] || x.dst || "";
      ix.push({kind: "SnapMirror", name: dn, site: x.dst_site, sub: (x.src_site || "") + " to " + (x.dst_site || "") + " \u00B7 " + (x.health_label || ""), hash: "#netapp/sm/" + encodeURIComponent(x.id || x.dst), sev: x.sev});
    });
    (na.nodes || []).forEach(function (x) {
      ix.push({kind: "NetApp node", name: x.node, site: x.site, sub: (x.model || x.cluster || "") + " \u00B7 takeover " + (x.takeover || "unknown"), hash: "#netapp/node/" + encodeURIComponent(x.node), sev: x.sev});
    });
    (d.causes || []).forEach(function (c) {
      ix.push({kind: "Problem", name: c.title, site: c.site, sub: c.where || "", hash: "#overview/cause/" + encodeURIComponent(c.id), sev: c.sev});
    });
    return ix;
  }
  function searchQuery(ix, q) {
    q = String(q || "").trim().toLowerCase();
    if (q.length < 2) return [];
    var terms = q.split(/\s+/);
    return ix.filter(function (r) {
      var hay = (r.name + " " + r.kind + " " + (r.site || "") + " " + (r.sub || "")).toLowerCase();
      return terms.every(function (t) { return hay.indexOf(t) >= 0; });
    }).sort(function (a, b) {
      var ai = a.name.toLowerCase().indexOf(q), bi = b.name.toLowerCase().indexOf(q);
      return (ai < 0 ? 9 : ai === 0 ? 0 : 1) - (bi < 0 ? 9 : bi === 0 ? 0 : 1) || a.name.localeCompare(b.name);
    }).slice(0, 12);
  }
  function createSearchBox() {
    var wrap = el("div", "gl-search", null, {role: "search"});
    var inp = el("input", "gl-input", null, {
      type: "search", id: "vn-global-q", value: ST.q,
      placeholder: "Find host, VM, datastore, volume\u2026",
      "aria-label": "Find any object by name",
      autocomplete: "off", spellcheck: "false"
    });
    var list = el("div", "gl-search-list", null, {role: "listbox", hidden: true});
    wrap.appendChild(el("span", "gl-search-ic", "\u2315", {"aria-hidden": "true"}));
    wrap.appendChild(inp);
    wrap.appendChild(list);
    var res = [], sel = -1;
    function renderList() {
      clear(list);
      sel = -1;
      if (!res.length) {
        if (inp.value.trim().length >= 2) {
          list.appendChild(el("div", "gl-search-none", null, {text: "Nothing named like that in " + (ST.site === "ALL" ? "any center" : ST.site) + "."}));
          list.hidden = false;
        } else {
          list.hidden = true;
        }
        return;
      }
      res.forEach(function (r, i) {
        var b = el("button", "gl-search-row", [
          el("span", "gl-search-kind", null, {text: r.kind}),
          el("span", "gl-search-name", null, {text: r.name, title: r.name}),
          el("span", "gl-search-sub", null, {text: (r.site ? r.site + " \u00B7 " : "") + (r.sub || "")}),
          el("span", "gl-chev", "\u203A", {"aria-hidden": "true"})
        ], {type: "button", role: "option", "data-i": String(i)});
        b.addEventListener("click", function () { go(r); });
        list.appendChild(b);
      });
      list.hidden = false;
    }
    function go(r) {
      list.hidden = true;
      inp.value = "";
      ST.q = "";
      ST.focusVm = r.vm || "";
      nav(r.hash);
    }
    inp.addEventListener("input", function () {
      ST.q = inp.value.trim();
      var ix = searchIndex(ST.data);
      res = searchQuery(ix, inp.value).filter(function (r) { return inSite(r.site); });
      renderList();
    });
    inp.addEventListener("keydown", function (ev) {
      if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
        ev.preventDefault();
        var bs = list.querySelectorAll("button");
        if (!bs.length) return;
        sel = (sel + (ev.key === "ArrowDown" ? 1 : -1) + bs.length) % bs.length;
        bs.forEach(function (b, i) { b.classList.toggle("sel", i === sel); });
        bs[sel].scrollIntoView({block: "nearest"});
      } else if (ev.key === "Enter") {
        if (res.length) {
          ev.preventDefault();
          go(res[sel < 0 ? 0 : sel]);
        }
      } else if (ev.key === "Escape") {
        list.hidden = true;
        inp.blur();
      }
    });
    inp.addEventListener("focus", function () {
      if (inp.value.trim().length >= 2) {
        res = searchQuery(searchIndex(ST.data), inp.value).filter(function (r) { return inSite(r.site); });
        renderList();
      }
    });
    document.addEventListener("click", function (ev) {
      if (!wrap.contains(ev.target)) list.hidden = true;
    });
    return wrap;
  }

  /* ---------- read line ---------- */
  function readLine(short) {
    var d = ST.data;
    var w = el("div", "gl-read num", null, {"data-vn-key": "read-line"});
    if (ST.err) {
      w.appendChild(sevChip("crit", "Refresh failed", {title: ST.err}));
      w.appendChild(el("span", "gl-read-why", null, {text: "showing data from " + (ST.dataAtHm || "earlier"), title: ST.err}));
      return w;
    }
    if (!d) {
      w.appendChild(sevChip("notread", "Reading feeds\u2026"));
      return w;
    }
    if (!hasGlanceKeys(d)) {
      w.appendChild(sevChip("notread", "Summary not read"));
      w.appendChild(el("span", "gl-read-why", null, {text: "missing " + missingGlanceKeys(d).join(", ")}));
      return w;
    }
    var r = d.read;
    var nr = r.not_read || [];
    if (nr.length) {
      var whys = nr.map(function (f) { return f.name + ": last read " + (f.age_text || "never") + (f.why ? " \u00B7 " + f.why : ""); });
      w.appendChild(sevChip("notread", nr.length + " of " + r.total + " feeds not read", {title: whys.join("\n")}));
      if (!short) nr.forEach(function (f, i) {
        w.appendChild(el("span", "gl-read-why", null, {text: whys[i], title: f.why || ""}));
      });
    } else if (!r.total) {
      w.appendChild(sevChip("notread", "No feeds yet", {title: "No vCenter or NetApp sources configured yet"}));
    } else {
      w.appendChild(el("span", "gl-read-ok", [
        el("i", "gl-mark", "\u2713", {"aria-hidden": "true"}),
        "All " + r.total + " feeds read \u00B7 oldest " + (r.oldest_text || "just now")
      ], {title: "Data as of " + (r.as_of || "")}));
    }
    if (r.as_of) {
      w.appendChild(el("span", "gl-muted num", null, {text: " \u00B7 " + String(r.as_of).replace(/^\d{4}-\d{2}-\d{2} /, ""), title: "Data as of " + r.as_of}));
    }
    return w;
  }

  /* ---------- verdict line ---------- */
  function verdictLine() {
    var v = effectiveVerdict(ST.data);
    var s = sevOf(v.sev);
    var w = el("section", "gl-verdict s-" + s.cls, null, {
      "aria-label": "Right now", "aria-live": "polite", "data-vn-key": "ov:verdict"
    });
    w.appendChild(el("div", "gl-verdict-mark", [
      el("i", null, null, {text: s.mark, "aria-hidden": "true"}),
      el("span", "gl-verdict-word", null, {text: v.headline})
    ]));
    var t = el("div", "gl-verdict-text");
    t.appendChild(el("p", "gl-verdict-p", null, {text: v.text, "data-vn-flash": "1"}));
    if (v.sub) t.appendChild(el("p", "gl-verdict-sub num", null, {text: v.sub}));
    w.appendChild(t);
    return w;
  }

  /* ---------- cause row ---------- */
  function staleLabelFor(c) {
    var d = ST.data;
    if (!d || !c.alerts || !c.alerts.length) return "";
    var idSet = Object.create(null);
    c.alerts.forEach(function (i) { idSet[i] = 1; });
    var found = ((d.alerts && d.alerts.items) || []).filter(function (a) { return (idSet[a.id] || idSet[a.key]) && a.stale; })[0];
    return found ? (found.stale_label || "stale read") : "";
  }
  function groupedAggregateVolumes(c) {
    if (!c || c.obj_kind !== "aggr") return [];
    var ids = new Set((c.members || []).filter(function (m) { return m.kind === "vol"; }).map(function (m) { return m.id; }));
    if (!ids.size) return [];
    var na = (ST.data && ST.data.netapp) || {};
    return (na.volumes || []).filter(function (v) {
      if (!ids.has(v.id) || v.stale || isQuiet(v)) return false;
      var lim = isNum(v.warn) ? v.warn : na.vol_warn;
      return v.sev === "crit" || (isNum(v.pct) && isNum(lim) && v.pct >= lim);
    }).sort(worstFirst);
  }
  var groupedCriticalVolumes = groupedAggregateVolumes;
  function causeRow(c, opts) {
    opts = opts || {};
    var row = el("button", "gl-cause s-" + sevOf(c.sev).cls + (opts.compact ? " compact" : ""), null, {
      "data-ask-key": safeAskKey(c.ask_key) || null,
      type: "button",
      "data-cause": c.id,
      "data-vn-key": (opts.prefix || "cause:") + c.id,
      title: "Details: what it hits, what to do, how the parts hang together",
      "aria-label": c.title + " - details"
    });
    var sevc = el("div", "gl-cause-sev", [sevChip(c.sev, sevOf(c.sev).word)]);
    var main = el("div", "gl-cause-main");
    main.appendChild(el("div", "gl-cause-title", null, {text: c.title, title: c.title}));
    var siteTxt = c.site || "No center";
    var whereTxt = String(c.where || "");
    if (whereTxt === siteTxt) whereTxt = "";
    else if (whereTxt.indexOf(siteTxt + " \u00B7 ") === 0) whereTxt = whereTxt.slice(siteTxt.length + 3);
    var where = el("div", "gl-cause-where", [
      siteMark(c.site),
      whereTxt ? el("span", null, null, {text: " \u00B7 " + whereTxt}) : null,
      ageOf(c) ? el("span", "gl-muted num", null, {text: " \u00B7 " + ageOf(c)}) : null
    ]);
    var aggrVols = groupedAggregateVolumes(c);
    if (aggrVols.length) {
      var vLabel = plural(aggrVols.length, "volume");
      if (!opts.hideVolChip) where.appendChild(el("span", "attn-vchip num", vLabel));
      row.setAttribute("aria-label", c.title + " - " + vLabel + " - details");
    }
    var staleLbl = staleLabelFor(c);
    if (staleLbl) where.appendChild(sevChip("notread", staleLbl, {cls: "xs"}));
    main.appendChild(where);
    var cta = el("div", "gl-cause-cta", [el("span", "gl-btn sm ghost", ["Details", el("span", "gl-chev", "\u203A", {"aria-hidden": "true"})])]);
    row.appendChild(sevc);
    row.appendChild(main);
    row.appendChild(cta);
    if (!opts.compact) {
      var imp = c.impact || {};
      var svcTxt = serviceText(imp.services || []);
      var fullHits = (imp.text || "") + (imp.services && imp.services.length ? " \u2014 " + imp.services.map(function (x) { return x.name + " (" + x.pri + ")"; }).join(", ") : "");
      var hits = el("div", "gl-cause-hits", [
        el("span", "gl-lbl", "Hits"),
        el("span", "gl-clamp1", null, {text: (imp.text || "") + (svcTxt ? " \u00B7 " + svcTxt : ""), title: fullHits})
      ]);
      var next = el("div", "gl-cause-next", [
        el("span", "gl-lbl", "Next"),
        el("span", "gl-clamp1", null, {text: c.next || "", title: c.next || ""})
      ]);
      row.appendChild(el("div", "gl-cause-body", [hits, next]));
    }
    row.addEventListener("click", function () {
      nav("#" + (opts.tab || "overview") + "/cause/" + encodeURIComponent(c.id));
    });
    return row;
  }

  /* "Active" from the model means: open, start time not known */
  function ageOf(c) { return c.age && c.age !== "Active" ? c.age : ""; }

  /* ---------- center cards ---------- */
  function siteMark(code) { return el("span", "gl-site" + (code ? "" : " none"), null, {text: code || "No center"}); }
  function siteHash(tab, code) { return tab === "netapp" && code ? vfHash({site: code}) : "#" + tab + "/center/" + encodeURIComponent(code || "NONE"); }
  function placeOf(ch) { return ch.code ? ch.place || "" : "not matched to a center"; }
  function isRead(b) { return !!b && b.read !== false && b.state !== "notread"; }
  function lamp(sev, label, hash) {
    var s = sevOf(sev);
    var n = el("a", "gl-lamp s-" + s.cls, [
      el("i", "gl-mark", null, {text: s.mark, "aria-hidden": "true"}),
      el("span", null, null, {text: label}),
      el("b", null, null, {text: s.word})
    ], {href: hash, title: label + ": " + s.word + " - open"});
    n.addEventListener("click", function (ev) { ev.preventDefault(); nav(hash); });
    return n;
  }
  function blockReasons(ch, which) {
    var ids = ((which === "vmware" ? ch.vmware.problems : ch.netapp.problems) || []);
    return ids.map(findCause).filter(function (c) { return c && c.pri !== "P3"; }).slice(0, 2).map(function (c) { return c.short || c.title; });
  }
  function blockLines(ch, which) {
    var vm = ch.vmware || {}, na = ch.netapp || {};
    var reasons = blockReasons(ch, which), nums = [];
    var blk = which === "vmware" ? vm : na;
    if (blk.state === "none") return ["", ""];
    if (blk.state === "crit" && !isRead(blk)) {
      return [reasons.join(" \u00B7 "), "not fully read" + (/\d/.test(blk.age_text || "") ? " \u00B7 last read " + blk.age_text : "")];
    }
    if (which === "vmware") {
      if (vm.state === "notread") {
        var age = String(vm.age_text || "").replace(" ago", "");
        return [
          "not read" + (age ? " for " + age : "") + (vm.hosts_total ? " \u00B7 " + plural(vm.hosts_total, "host") + " unknown" : ""),
          vm.as_of ? "last good read " + String(vm.as_of).replace(/^\d{4}-\d{2}-\d{2} /, "") : "last good read unknown"
        ];
      }
      if (vm.hosts_total) {
        nums.push((vm.hosts_up || 0) + " of " + vm.hosts_total + " hosts up" + (vm.hosts_maint ? " (" + vm.hosts_maint + " maint)" : ""));
      }
      if (vm.n1_short && vm.n1_short.length && !reasons.some(function (p) { return /N\+1/.test(p); })) {
        nums.push("N+1 lost " + vm.n1_short.join(", "));
      }
      if (nums.length < 2 && vm.ds_worst && !reasons.some(function (p) { return p.indexOf(vm.ds_worst.name) >= 0; })) {
        nums.push("fullest " + vm.ds_worst.name + " " + pctTxt(vm.ds_worst.pct));
      }
    } else {
      if (na.state === "notread") {
        return ["not read" + (na.age_text ? " (" + na.age_text + ")" : ""), ""];
      }
      if (na.aggr_worst && !reasons.some(function (p) { return p.indexOf(na.aggr_worst.name) >= 0; })) {
        nums.push("fullest " + na.aggr_worst.name + " " + pctTxt(na.aggr_worst.pct) + (na.aggr_worst.days_text && na.aggr_worst.days_text !== "\u2014" ? " \u00B7 " + na.aggr_worst.days_text + " to full" : ""));
      }
      if (na.sm_total) {
        nums.push(na.sm_ok === na.sm_total ? "all " + na.sm_total + " copies in/out on time" : na.sm_ok + " of " + na.sm_total + " copies in/out on time");
      }
    }
    return [reasons.join(" \u00B7 "), nums.join(" \u00B7 ")];
  }
  function blockLine(ch, which) {
    var l = blockLines(ch, which);
    return l[0] || l[1];
  }
  function centerCard(ch) {
    var vm = ch.vmware || {}, na = ch.netapp || {};
    var worst = (vm.state === "crit" || na.state === "crit") ? "crit" :
                (vm.state === "notread" || na.state === "notread") ? "notread" :
                (vm.state === "warn" || na.state === "warn") ? "warn" : "ok";
    var card = el("section", "gl-center s-" + worst, null, {"aria-label": ch.code || "No center", "data-vn-key": "center:" + (ch.code || "NONE")});
    var cntTxt = ((ch.p1 ? ch.p1 + " critical" : "") + (ch.p1 && ch.p2 ? " \u00B7 " : "") + (ch.p2 ? plural(ch.p2, "warning") : "")) ||
                 ((vm.state === "notread" || na.state === "notread") ? "" : "no problems");
    card.appendChild(el("div", "gl-center-head", [
      el("h3", null, [siteMark(ch.code), el("small", null, null, {text: placeOf(ch)})]),
      el("span", "gl-center-cnt num", null, {text: cntTxt})
    ]));
    var vmLines = blockLines(ch, "vmware"), naLines = blockLines(ch, "netapp");
    function top(which, lines) {
      var r = blockReasons(ch, which);
      return r.length > 1 ? r[0] + " +" + (r.length - 1) + " more" : lines[0];
    }
    function block(label, which, sub, sev, lines, hash, age) {
      var b = el("div", "gl-cblock", null, {title: label + " " + (sub || "") + (age ? " \u00B7 read " + age : "")});
      var lp = lamp(sev, label, hash);
      lp.title = label + ": " + sevOf(sev).word + (sub ? " \u00B7 " + sub : "") + (age ? " \u00B7 read " + age : "") + " \u00B7 open";
      b.appendChild(el("div", "gl-cblock-h", [lp, lines[0] ? el("span", "gl-cblock-l1", null, {text: top(which, lines), title: lines[0]}) : null]));
      if (lines[1]) b.appendChild(el("div", "gl-cblock-l2", null, {text: lines[1], title: lines[1]}));
      return b;
    }
    /* the "No center" card only shows the side that has something */
    if (ch.code || vm.present !== false) card.appendChild(block("VMware", "vmware", vm.name, vm.state || "notread", vmLines, siteHash("vmware", ch.code), vm.age_text));
    if (ch.code || na.present !== false) card.appendChild(block("NetApp", "netapp", na.name, na.state || "notread", naLines, siteHash("netapp", ch.code), na.age_text));
    return card;
  }

  /* ---------- live chain map guide card ---------- */
  function layerState(items, sevFn) {
    var worst = "ok";
    items.forEach(function (x) {
      var s = sevFn(x);
      if (s === "crit") worst = "crit";
      else if ((s === "notread" || s === "unknown") && worst !== "crit") worst = "notread";
      else if (s === "warn" && worst === "ok") worst = "warn";
    });
    return worst;
  }
  function chainMap() {
    var d = ST.data;
    var na = (d && d.netapp) || {};
    var map = el("div", "gl-cmap", null, {role: "group", "aria-label": "The chain, live"});
    var centers = centerHealthList(d).filter(function (c) { return inSite(c.code); });
    centers.forEach(function (ch) {
      var code = ch.code;
      var hosts = [], vmHash = siteHash("vmware", code), naHash = siteHash("netapp", code);
      function here(x) { return (x.site || "") === code; }
      (d.vcenters || []).forEach(function (vc) {
        if (here(vc)) (vc.clusters || []).forEach(function (cl) { hosts = hosts.concat(cl.hosts || []); });
      });
      var cls = ((d.vmware && d.vmware.clusters) || []).filter(here);
      var dss = (d.datastores || []).filter(here);
      var vols = (na.volumes || []).filter(here);
      var ags = (na.aggregates || []).filter(here);
      var nr = !isRead(ch.vmware), naNr = !isRead(ch.netapp);
      var causes = (d.causes || []).filter(here);
      /* nothing in a layer is "None here", never a green tick */
      function layer(list, unread, sev) { return unread ? (sev === "crit" ? "crit" : "notread") : list.length ? sev : "none"; }
      function badges(kinds, objKinds) {
        var cs = causes.filter(function (c) { return kinds.indexOf(c.kind) >= 0 && (!objKinds || objKinds.indexOf(c.obj_kind) >= 0); }).slice(0, 2);
        if (!cs.length) return null;
        var w = el("div", "gl-cmap-badges");
        cs.forEach(function (c) {
          var a = el("a", "gl-cmap-badge s-" + sevOf(c.sev).cls, [
            el("i", "gl-mark", null, {text: sevOf(c.sev).mark, "aria-hidden": "true"}),
            el("span", null, null, {text: c.obj_name || c.title, title: c.title})
          ], {href: "#overview/cause/" + encodeURIComponent(c.id), title: c.title + " - open"});
          a.addEventListener("click", function (ev) { ev.preventDefault(); nav("#overview/cause/" + encodeURIComponent(c.id)); });
          w.appendChild(a);
        });
        return w;
      }
      function box(kind, label, count, sev, line, hash, bd) {
        var s = sevOf(sev);
        var b = el("div", "gl-cmap-box s-" + s.cls);
        var a = el("a", "gl-cmap-a", [
          el("span", "gl-cmap-top", [el("b", "num", null, {text: String(count)}), el("span", "gl-cmap-lbl", [term(label, kind)])]),
          el("span", "gl-cmap-state", [el("i", "gl-mark", null, {text: s.mark, "aria-hidden": "true"}), el("span", null, null, {text: s.word})]),
          el("span", "gl-cmap-line num", typeof line === "string" ? null : line, typeof line === "string" ? {text: line, title: line} : {})
        ], {href: hash, title: label + " in " + (code || "no center") + ": " + s.word + " - open the list"});
        a.addEventListener("click", function (ev) {
          if (ev.target.closest(".gl-term")) return;
          ev.preventDefault();
          nav(hash);
        });
        b.appendChild(a);
        if (bd) b.appendChild(bd);
        return b;
      }
      var row = el("div", "gl-cmap-row", null, {"data-center": code || "NONE"});
      row.appendChild(el("div", "gl-cmap-center", [
        siteMark(code),
        el("small", null, null, {text: placeOf(ch)})
      ]));
      var down = hosts.filter(function (h) { return h.state === "down"; }).length;
      var maint = hosts.filter(function (h) { return h.state === "maint"; }).length;
      var hot = hosts.filter(function (h) { return h.state === "warn"; }).length;
      var hs = layer(hosts, nr, down ? "crit" : hot ? "warn" : "ok");
      row.appendChild(box("host", "Hosts", hosts.length, hs,
        nr ? "not read" : !hosts.length ? "" : [(hosts.length - down - maint) + " up", down ? down + " down" : "", maint ? maint + " maint" : "", hot ? hot + " hot" : ""].filter(Boolean).join(" \u00B7 "),
        vmHash, badges(["host_down", "host_load"])));
      var n1 = cls.filter(function (c) { return c.n_plus_one === false && !alone(c); }).length;
      var n1Unread = cls.some(function (c) { return typeof c.n_plus_one !== "boolean"; });
      row.appendChild(box("cluster", "Clusters", cls.length,
        layer(cls, nr, layerState(cls, function (c) { return c.sev; })),
        nr ? "not read" : !cls.length ? "" : [n1 ? n1 + " " : "", term("N+1"), n1 ? " lost" : n1Unread ? " not read" : cls.every(alone) ? ": one host only" : " intact", cls.some(function (c) { return c.ha === false && c.hosts_total !== 1; }) ? " \u00B7 HA off" : cls.every(function (c) { return c.ha; }) ? " \u00B7 HA on" : ""].filter(Boolean),
        vmHash, null));
      var chScope = (ch.counted && ch.totals && ch.fullest) ? ch : null;
      var countedDss = hxCountedRows(dss, chScope, "ds");
      var dsTotal = chScope ? chScope.totals.ds : countedDss.length;
      var unr = countedDss.filter(function (x) { return x.accessible === false; }).length;
      var dsWin = (chScope && chScope.fullest.ds) ? countedDss.filter(function (x) { return x.id === chScope.fullest.ds; })[0] : null;
      var dsPcts = countedDss.map(function (x) { return x.used_pct; }).filter(isNum);
      var dsw = dsWin && isNum(dsWin.used_pct) ? dsWin.used_pct : (chScope ? null : (dsPcts.length ? Math.max.apply(null, dsPcts) : null));
      row.appendChild(box("datastore", "Datastores", dsTotal,
        layer(countedDss, nr, unr ? "crit" : layerState(countedDss, function (x) { return x.sev; })),
        nr ? "not read" : [unr ? unr + " unreachable" : "", dsw !== null ? "fullest " + Math.round(dsw) + " %" : ""].filter(Boolean).join(" \u00B7 "),
        vmHash, badges(["ds_inaccessible", "capacity"], ["ds"])));
      var countedVols = hxCountedRows(vols, chScope, "vol");
      var volTotal = chScope ? chScope.totals.vol : countedVols.length;
      var vWin = (chScope && chScope.fullest.vol) ? countedVols.filter(function (x) { return x.id === chScope.fullest.vol; })[0] : null;
      var vPcts = countedVols.map(function (x) { return x.pct; }).filter(isNum);
      var vw = vWin && isNum(vWin.pct) ? vWin.pct : (chScope ? null : (vPcts.length ? Math.max.apply(null, vPcts) : null));
      row.appendChild(box("volume", "Volumes", volTotal,
        layer(countedVols, naNr, layerState(countedVols, function (x) { return x.sev; })),
        (naNr && countedVols.length ? "not fully read \u00B7 " : naNr ? "not read" : "") + (vw !== null ? "fullest " + Math.round(vw) + " %" : ""),
        naHash, badges(["capacity", "lun_state", "snapmirror"], ["vol", "snapmirror"])));
      var countedAgs = hxCountedRows(ags, chScope, "aggr");
      var agTotal = chScope ? chScope.totals.aggr : countedAgs.length;
      var aw = chScope
        ? (chScope.fullest.aggr ? countedAgs.filter(function (x) { return x.id === chScope.fullest.aggr; })[0] || null : null)
        : (countedAgs.length ? countedAgs.reduce(function (m, x) { return (isNum(x.pct) ? x.pct : -1) > (m && isNum(m.pct) ? m.pct : -1) ? x : m; }, null) : null);
      row.appendChild(box("aggregate", "Aggregates", agTotal,
        layer(countedAgs, naNr, layerState(countedAgs, function (x) { return x.sev; })),
        aw && isNum(aw.pct) ? Math.round(aw.pct) + " %" + (aw.days_text && aw.days_text !== "\u2014" ? " \u00B7 " + aw.days_text + " to full" : "") : naNr ? "not read" : "",
        naHash, badges(["capacity", "disk", "node_ha"], ["aggr", "node"])));
      map.appendChild(row);
    });
    var sms = (na.snapmirror || []).filter(function (x) { return !isQuiet(x); });
    var okc = sms.filter(function (x) { return x.sev === "ok"; }).length;
    var late = sms.filter(function (x) { return x.sev === "warn"; }).length;
    var broken = sms.filter(function (x) { return x.sev === "crit"; }).length;
    var cp = el("a", "gl-cmap-copies s-" + (broken ? "crit" : late ? "warn" : sms.length ? "ok" : "none"), [
      el("span", "gl-lbl", "Copies between centers"),
      el("span", "num", null, {text: !sms.length ? "no copies known" : okc + " of " + sms.length + " on time" + (late ? " \u00B7 " + late + " late" : "") + (broken ? " \u00B7 " + broken + " broken" : "")}),
      el("span", "gl-chev", "\u203A", {"aria-hidden": "true"})
    ], {href: "#netapp", title: "Every SnapMirror copy - open NetApp tab"});
    cp.addEventListener("click", function (ev) { ev.preventDefault(); nav("#netapp"); });
    map.appendChild(cp);
    return map;
  }
  function guideCard() {
    var card = el("section", "gl-card gl-guidecard", null, {"aria-label": "How the parts hang together", "data-vn-key": "ov:guide"});
    var head = el("div", "gl-card-head", [
      el("h2", null, [el("span", "gl-guide-tag", [el("i", null, "\u2139", {"aria-hidden": "true"}), "Guide"]), "How the parts hang together, live"]),
      el("span", "gl-muted", null, {text: "per center, left to right: hosts form clusters, mount datastores, which are NetApp volumes inside aggregates \u00B7 a box opens its list, a badge opens the problem"})
    ]);
    var hide = el("button", "gl-link", null, {type: "button", text: "Hide guide", title: "Turns the guide off on this page (the Guide button turns it back on)"});
    hide.addEventListener("click", function () {
      setGuide(false);
      if (UI.guideBtn) {
        UI.guideBtn.setAttribute("aria-pressed", "false");
        UI.guideBtn.lastChild.textContent = "Guide off";
      }
      toast("Guide off - the Guide button in the header turns it back on");
    });
    head.appendChild(hide);
    card.appendChild(head);
    card.appendChild(chainMap());
    return card;
  }

  /* ---------- tables (fixed layout, no side scroll) ---------- */
  function table(cols, rows, opts) {
    opts = opts || {};
    var t = el("table", "gl-tbl" + (opts.cls ? " " + opts.cls : ""));
    var colg = el("colgroup");
    cols.forEach(function (c) { colg.appendChild(el("col", c.cls || null)); });
    t.appendChild(colg);
    var tr = el("tr");
    cols.forEach(function (c) {
      tr.appendChild(el("th", (c.cls || "") + (c.num ? " num" : ""), typeof c.label === "function" ? c.label() : c.label, {scope: "col"}));
    });
    t.appendChild(el("thead", null, tr));
    var tb = el("tbody");
    rows.forEach(function (r) { tb.appendChild(r); });
    t.appendChild(tb);
    return t;
  }
  function nameCell(name, hash, sub) {
    var a = el("a", "gl-name", null, {href: hash, text: name, title: name + " - open"});
    a.addEventListener("click", function (ev) { ev.preventDefault(); nav(hash); });
    return el("td", "name", [a, sub ? el("small", "gl-muted", null, {text: sub, title: sub}) : null]);
  }
  function td(cls, kids, attrs) { return el("td", cls, kids, attrs); }

  function hostRows(hosts, opts) {
    opts = opts || {};
    var d = ST.data;
    var vmwLim = (d.vmware && d.vmware.limits) || {};
    var bad = hosts.filter(function (h) { return h.state !== "ok"; });
    var ok = hosts.filter(function (h) { return h.state === "ok"; });
    function row(h) {
      var lim = h.limits || vmwLim;
      var cpuLim = lim.cpu || [], memLim = lim.mem || [];
      var st = h.state === "maint" ? "maint" : h.state === "down" ? "down" : h.state === "unknown" ? "notread" : h.state;
      var tr = el("tr", "s-" + sevOf(st).cls, null, {
        "data-vn-key": "hrow:" + (h.id || h.name),
        "data-ask-key": safeAskKey(h.ask_key) || null
      });
      tr.appendChild(nameCell(h.short || h.name, "#vmware/host/" + encodeURIComponent(h.id || h.short || h.name), h.ip));
      tr.appendChild(td("state", [
        st === "ok" ? okMark("OK") : sevChip(st, sevOf(st).word + (h.down_age ? " " + h.down_age : "")),
        h.maint_reason ? el("small", "gl-muted", null, {text: h.maint_reason}) : null
      ]));
      tr.appendChild(td("bar c2", (h.state === "unknown" || h.state === "down") ? el("span", "gl-muted", "\u2014") : bar(h.cpu, cpuLim[0], cpuLim[1], {label: "CPU"})));
      tr.appendChild(td("bar c2", (h.state === "unknown" || h.state === "down") ? el("span", "gl-muted", "\u2014") : bar(h.mem, memLim[0], memLim[1], {label: "Memory"})));
      tr.appendChild(td("num c3", String(h.vm_count !== undefined ? h.vm_count : (h.vms || []).length)));
      var bStr = String(h.build || "").replace("VMware ESXi ", "");
      tr.appendChild(td("c3", h.build_drift ? [sevChip("info", "differs", {cls: "xs"}), el("small", "num", " " + bStr)] : el("small", "gl-muted num", bStr)));
      return tr;
    }
    var cols = [
      {label: "Host", cls: "name"}, {label: "State", cls: "state"},
      {label: "CPU", cls: "bar c2"}, {label: "Memory", cls: "bar c2"},
      {label: "VMs", cls: "c3", num: true}, {label: "Build", cls: "c3"}
    ];
    var w = el("div", "gl-hosts");
    var rows = (opts.all ? bad.concat(ok) : bad).map(row);
    if (rows.length) w.appendChild(table(cols, rows));
    if (!opts.all && ok.length) {
      var more = el("div", "gl-fold-body");
      more.appendChild(table(cols, ok.map(row)));
      w.appendChild(foldBtn(opts.foldKey || ("ok-hosts:" + (hosts[0] && hosts[0].cluster || "all")), plural(ok.length, "host") + " OK - show them", more));
      w.appendChild(more);
    }
    if (!bad.length && !opts.all) {
      w.insertBefore(allOkLine(hosts, "host", "", "up and under their limits"), w.firstChild);
    }
    return w;
  }

  function dsTable(dss, opts) {
    opts = opts || {};
    var vmw = (ST.data && ST.data.vmware) || {};
    var rows = dss.slice().sort(function (a, b) {
      return (a.accessible === b.accessible ? 0 : a.accessible === false ? -1 : 1) ||
             ((isNum(b.used_pct) ? b.used_pct : -1) - (isNum(a.used_pct) ? a.used_pct : -1));
    });
    function row(x) {
      var st = x.accessible === false ? "crit" : x.stale ? "notread" : x.sev;
      var tr = el("tr", "s-" + sevOf(st).cls + hxRowCls(x), null, {
        "data-vn-key": "dsrow:" + (x.id || x.name) + hxRowKey(x),
        "data-ask-key": safeAskKey(x.ask_key) || null
      });
      tr.appendChild(nameCell(x.name, "#vmware/ds/" + encodeURIComponent(x.id || x.name), opts.compact ? null : (x.type || "") + " \u00B7 " + plural((x.hosts || []).length, "host")));
      tr.appendChild(td("bar", x.accessible === false ? sevChip("crit", "Unreachable") : bar(x.used_pct, x.warn, x.crit, {label: "Used", extra: x.cap_text})));
      tr.appendChild(td("num c2", x.days_sev && x.days_sev !== "ok" && x.days_sev !== "unknown" ? el("span", "gl-badword num", [el("i", "gl-mark", "\u25CF", {"aria-hidden": "true"}), " " + (x.days_text || "\u2014")]) : (x.days_text || "\u2014")));
      tr.appendChild(td("num" + (opts.compact ? "" : " ds-vms"), (x.vm_count || 0) + (x.p1_count ? " (" + x.p1_count + " P1)" : "")));
      if (!opts.compact) {
        tr.appendChild(td("c3", x.backed_by && x.backed_by.matched ? [el("small", null, null, {text: (x.vol_name || "") + " / " + (x.aggr_name || "")})] : el("small", "gl-muted", "no volume match")));
        tr.appendChild(td("vp-pcol", objPinBtn("ds", x)));
        if (hasHide()) tr.appendChild(td("hx-col", hxRowCell("ds", x)));
      }
      return tr;
    }
    var limStr = limLabel(vmw.ds_warn, vmw.ds_crit, " %");
    var cols = [
      {label: "Datastore", cls: "name"},
      {label: limStr ? ("Used (" + limStr.replace("limits ", "") + ")") : "Used", cls: "bar"},
      {label: "To full", cls: "c2", num: true},
      {label: "VMs", cls: opts.compact ? null : "ds-vms", num: true}
    ];
    if (!opts.compact) {
      cols.push({label: "Volume / aggregate", cls: "c3"}, {label: canPin() ? "Pin" : "Pinned", cls: "vp-pcol"});
      if (hasHide()) cols.push({label: canHide() ? "Hide" : "Hidden", cls: "hx-col"});
    }
    if (opts.compact) return table(cols, rows.map(row), {cls: "compact"});
    var bad = rows.filter(function (x) { return !isQuiet(x) && (x.accessible === false || x.sev !== "ok" || x.stale); });
    var ign = rows.filter(isQuiet);
    var ok = rows.filter(function (x) { return !isQuiet(x) && x.accessible !== false && x.sev === "ok" && !x.stale; });
    var w = el("div");
    var okLbl = isNum(vmw.ds_warn) ? ("under " + Math.round(vmw.ds_warn) + " %") : "OK";
    if (bad.length) w.appendChild(table(cols, bad.concat(ign).map(row)));
    else {
      w.appendChild(allOkLine(rows.filter(function (x) { return !isQuiet(x); }), "datastore", "", "reachable and " + okLbl));
      if (ign.length) w.appendChild(table(cols, ign.map(row)));
    }
    if (ok.length) {
      var more = el("div", "gl-fold-body");
      more.appendChild(table(cols, ok.map(row)));
      w.appendChild(foldBtn(opts.foldKey || ("ok-ds:" + (rows[0] && rows[0].site || "all")), plural(ok.length, "datastore") + " " + okLbl + " - show them", more, {open: !bad.length && opts.openOk}));
      w.appendChild(more);
    }
    return w;
  }

  function volTable(vols, opts) {
    opts = opts || {};
    var na = (ST.data && ST.data.netapp) || {};
    var rows = vols.slice().sort(function (a, b) { return (isNum(b.pct) ? b.pct : -1) - (isNum(a.pct) ? a.pct : -1); });
    function row(v) {
      var tr = el("tr", "s-" + sevOf(v.sev).cls + hxRowCls(v), null, {"data-vn-key": "vol:" + (v.id || v.name) + hxRowKey(v), "data-ask-key": safeAskKey(v.ask_key) || null});
      tr.appendChild(nameCell(v.name, "#netapp/vol/" + encodeURIComponent(v.id || v.name), opts.compact ? null : [v.svm, v.proto].filter(Boolean).join(" \u00B7 ")));
      tr.appendChild(td("bar", bar(v.pct, isNum(v.warn) ? v.warn : na.vol_warn, isNum(v.crit) ? v.crit : na.vol_crit, {label: "Used", sev: v.stale ? "notread" : null, extra: v.cap_text})));
      tr.appendChild(td("bar c2", isNum(v.snap_pct) ? bar(v.snap_pct, 90, 100, {label: "Snapshot reserve used", cls: "thin"}) : el("span", "gl-muted", v.snap_sev === "info" ? "no reserve" : "not read")));
      tr.appendChild(td("c3", (v.ds_names || []).length ? el("small", null, null, {text: v.ds_names.join(", ")}) : el("small", "gl-muted", /_(dr|vlt)$/.test(v.name) ? "DR copy" : "no datastore")));
      if (!opts.compact) tr.appendChild(td("num", (v.vm_count || 0) + (v.p1_count ? " (" + v.p1_count + " P1)" : "")));
      tr.appendChild(td("vp-pcol", objPinBtn("vol", v)));
      if (hasHide()) tr.appendChild(td("hx-col", hxRowCell("vol", v)));
      return tr;
    }
    var limStr = limLabel(na.vol_warn, na.vol_crit, " %");
    var cols = [
      {label: "Volume", cls: "name"},
      {label: limStr ? ("Used (" + limStr.replace("limits ", "") + ")") : "Used", cls: "bar"},
      {label: function () { return [term("snap reserve")]; }, cls: "bar c2"},
      {label: "Datastore", cls: "c3"}
    ];
    if (!opts.compact) cols.push({label: "VMs", num: true});
    cols.push({label: canPin() ? "Pin" : "Pinned", cls: "vp-pcol"});
    if (hasHide()) cols.push({label: canHide() ? "Hide" : "Hidden", cls: "hx-col"});
    if (opts.all) return table(cols, rows.map(row), {cls: opts.compact ? "compact" : ""});
    var bad = rows.filter(function (x) { return x.sev !== "ok"; });
    var ok = rows.filter(function (x) { return x.sev === "ok"; });
    var w = el("div");
    var okLbl = isNum(na.vol_warn) ? ("under " + Math.round(na.vol_warn) + " %") : "OK";
    if (bad.length) w.appendChild(table(cols, bad.map(row)));
    else w.appendChild(allOkLine(rows, "volume", "", okLbl));
    if (ok.length) {
      var more = el("div", "gl-fold-body");
      more.appendChild(table(cols, ok.map(row)));
      w.appendChild(foldBtn(opts.foldKey || ("ok-vol:" + (rows[0] && rows[0].site || "all")), plural(ok.length, "volume") + " " + okLbl + " - show them", more));
      w.appendChild(more);
    }
    return w;
  }

  function lagBar(s) {
    var pct = (isNum(s.lag_min) && isNum(s.limit_min) && s.limit_min > 0) ? Math.min(100, Math.round(100 * s.lag_min / s.limit_min)) : null;
    return bar(pct, 80, 100, {sev: s.sev, label: "Lag vs limit", noval: true, cls: "thin", extra: "lag " + (s.lag_text || "?") + " of " + (s.limit_text || "?")});
  }
  function smTable(sms, opts) {
    opts = opts || {};
    var rows = sms.slice().sort(function (a, b) {
      return ({crit: 0, warn: 1, unknown: 2, ok: 3}[a.sev] || 2) - ({crit: 0, warn: 1, unknown: 2, ok: 3}[b.sev] || 2) ||
             String(a.src_site || "").localeCompare(String(b.src_site || ""));
    });
    function row(s) {
      var dVol = String(s.dst || "").split(":")[1] || s.dst || "";
      var sVol = String(s.src || "").split(":")[1] || s.src || "";
      var tr = el("tr", "s-" + sevOf(s.sev).cls + hxRowCls(s), null, {"data-vn-key": "sm:" + (s.id || s.dst) + hxRowKey(s), "data-ask-key": safeAskKey(s.ask_key) || null});
      tr.appendChild(nameCell(dVol, "#netapp/sm/" + encodeURIComponent(s.id || s.dst), (s.src_site || "?") + " \u2192 " + (s.dst_site || "?") + (opts.compact ? "" : " \u00B7 from " + sVol)));
      tr.appendChild(td("state", [
        s.sev === "ok" ? okMark(s.health_label || "OK") : sevChip(s.sev, s.health_label || sevOf(s.sev).word),
        s.hx ? hxTag(s.hx) : null
      ]));
      tr.appendChild(td("bar", [lagBar(s), el("small", "num", null, {text: (s.lag_text || "\u2014") + " of " + (s.limit_text || "\u2014")})]));
      if (!opts.compact) tr.appendChild(td("c3", s.kind || "\u2014"));
      return tr;
    }
    var cols = [
      {label: "Copy (route)", cls: "name"},
      {label: "State", cls: "state"},
      {label: function () { return [term("lag"), " vs limit"]; }, cls: "bar"}
    ];
    if (!opts.compact) cols.push({label: "Kind", cls: "c3"});
    if (opts.compact || opts.all) return table(cols, rows.map(row), {cls: opts.compact ? "compact" : ""});
    var bad = rows.filter(function (x) { return x.sev !== "ok"; });
    var ok = rows.filter(function (x) { return x.sev === "ok"; });
    var w = el("div");
    if (bad.length) w.appendChild(table(cols, bad.map(row)));
    else w.appendChild(allOkLine(rows, "copy", "copies", "on time"));
    if (ok.length) {
      var more = el("div", "gl-fold-body");
      more.appendChild(table(cols, ok.map(row)));
      w.appendChild(foldBtn("ok-sm", plural(ok.length, "copy", "copies") + " on time - show them", more));
      w.appendChild(more);
    }
    return w;
  }

  function sectionHead(code, place, sub, sev, id) {
    var h = el("div", "gl-sec-head s-" + sevOf(sev).cls, null, {id: id});
    h.appendChild(el("h2", null, [siteMark(code), el("small", null, null, {text: place || ""})]));
    h.appendChild(el("span", "gl-sec-sub num", null, {text: sub, title: sub}));
    h.appendChild(sevChip(sev, sevOf(sev).word));
    return h;
  }

  /* ---------- groups (OpsKit.groupItems / groupHeader / groupTry, /api/ops/groups) ---------- */
  function grpSave() { writeLs(LS_GRP, {mode: GRP.mode, order: GRP.order, fold: GRP.fold}); }
  function grpActive() { return GRP.on && GRP.mode !== "none" && (GRP.loaded || GRP.mode === "center" || GRP.mode === "cluster" || GRP.mode === "name"); }
  function hostGrpState(h) {
    var st = h.maint || h.state === "maint" ? "maint" : h.state === "down" ? "critical" : h.state === "warn" ? "warning" : h.state === "ok" ? "ok" : "unknown";
    return st === "ok" && (h.cert_state === "crit" || h.cert_state === "warn") ? "warning" : st;
  }
  function dsGrpState(ds) {
    return ds.maint ? "maint" : ({crit: "critical", warn: "warning", ok: "ok"})[ds.sev] || "unknown";
  }
  function grpStem(name) {
    var n = String(name || "").split(".")[0].replace(/[-_ ]*\d+[a-z]?$/i, "").replace(/[-_ ]+$/, "");
    return n && n.length < String(name || "").split(".")[0].length ? n.toLowerCase() : "";
  }
  function grpOf(items, kind) {
    if (!grpActive()) return null;
    var hostCluster = Object.create(null);
    var dupCluster = Object.create(null);
    if (GRP.mode === "cluster") {
      var vcOf = Object.create(null);
      allHosts(ST.data).forEach(function (pair) {
        var h = pair.host;
        if (h.cluster) {
          if (vcOf[h.cluster] !== undefined && vcOf[h.cluster] !== pair.vc.name) dupCluster[h.cluster] = 1;
          vcOf[h.cluster] = pair.vc.name;
        }
      });
      allHosts(ST.data).forEach(function (pair) {
        var h = pair.host;
        var label = h.cluster ? h.cluster + (dupCluster[h.cluster] ? " \u00B7 " + pair.vc.name : "") : "";
        if (h.name) hostCluster[JSON.stringify([pair.vc.name, String(h.name).toLowerCase()])] = label;
      });
    }
    return KIT.groupItems(items, {
      keyOf: function (x) { return kind + ":" + (x.id || x.name); },
      nameOf: function (x) { return kind === "host" ? (x.short || x.name) : x.name; },
      stateOf: kind === "host" ? hostGrpState : dsGrpState,
      autoOf: function (x, mode) {
        if (GRP.mode === "center") return x.site || "No center";
        if (mode === "cluster") {
          if (kind === "host") return x.cluster ? x.cluster + (dupCluster[x.cluster] ? " \u00B7 " + (x.vc || "") : "") : "";
          var cl = Object.create(null);
          (x.hosts || []).forEach(function (hn) {
            var c = hostCluster[JSON.stringify([x.vc || "", String(hn).toLowerCase()])];
            cl[c || ""] = 1;
          });
          var keys = Object.keys(cl);
          return keys.length === 1 ? keys[0] : "";
        }
        return grpStem(kind === "host" ? (x.short || x.name) : x.name);
      },
      rules: GRP.rules,
      pageGroups: GRP.groups,
      mode: GRP.mode === "center" ? "cluster" : GRP.mode,
      order: GRP.order
    });
  }
  function grpFetch() {
    if (!GRP.on) return;
    fetch(GROUPS_SRC, {credentials: "same-origin"}).then(function (r) {
      return readResponseJson(r).then(function (d) {
        if (!r.ok) throw new Error((d && d.error) || ("HTTP " + r.status));
        return d;
      });
    }).then(function (d) {
      GRP.rules = Array.isArray(d.rules) ? d.rules : [];
      GRP.groups = Array.isArray(d.groups) ? d.groups : [];
      GRP.revision = d.revision || 0;
      GRP.canEdit = !!d.can_edit;
      GRP.warnings = Array.isArray(d.warnings) ? d.warnings : [];
      if (!GRP.savedMode && GRP_MODES.indexOf(d.default_mode) >= 0) {
        GRP.mode = d.default_mode;
      }
      GRP.loaded = true;
      GRP.err = "";
      if (!GRP.canEdit) GRP.select = false;
      if (ST.showGroupsBar && ST.data && !WALL) renderPane("vmware");
    }).catch(function (e) {
      GRP.err = "Groups not read (" + String((e && e.message) || e) + ")";
      if (ST.showGroupsBar && ST.data && !WALL) renderPane("vmware");
    });
  }
  function grpPost(body, done) {
    body.revision = GRP.revision;
    body.page = "vi-netapp";
    fetch(GROUPS_SRC, {
      method: "POST",
      credentials: "same-origin",
      headers: {"Content-Type": "application/json", "X-Portal-Token": csrfToken()},
      body: JSON.stringify(body)
    }).then(function (r) {
      return readResponseJson(r).then(function (d) { return {ok: r.ok, d: d}; });
    }).then(function (res) {
      if (!res.ok) {
        toast((res.d && res.d.error) || "Not saved");
        grpFetch();
        return;
      }
      GRP.groups = res.d.groups || [];
      GRP.revision = res.d.revision || 0;
      toast("Saved for everyone: " + (res.d.done || "groups changed"));
      if (done) done();
      renderPane("vmware");
      if (UI.grpDlg && UI.grpDlg.open) grpDialog();
    }).catch(function (e) {
      toast("Not saved (" + String((e && e.message) || e) + ")");
    });
  }
  function grpDialog() {
    if (!KIT) return;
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
          if (g && window.confirm("Delete the shared group " + g.name + "? Its members go back to the word rules.")) {
            grpPost({op: "delete", id: id});
          }
        }
      });
      dlg.addEventListener("input", function (ev) {
        if (ev.target.id !== "ok-try-in") return;
        var out = dlg.querySelector("#ok-try-out"), v = ev.target.value.trim();
        if (!v) { out.textContent = "Type a host or datastore name."; return; }
        var r = KIT.groupTry(v, GRP.rules, [], "");
        out.textContent = r.group ? "\u2192 " + r.group + " (rule " + (GRP.rules.indexOf(r.rule) + 1) + ")" : "\u2192 Not grouped";
      });
    }
    var items = allHosts(ST.data).map(function (p) { return {n: p.host.short || p.host.name}; })
      .concat(((ST.data && ST.data.datastores) || []).map(function (d) { return {n: d.name}; }));
    var rulesEl = GRP.rules.length ? el("ol", "ok-rules", GRP.rules.map(function (r) {
      var n = items.filter(function (x) { return KIT.groupTry(x.n, GRP.rules, [], "").group === r.name; }).length;
      return el("li", null, [el("span", null, [el("b", null, null, {text: r.name}), el("div", "w", null, {text: "words: " + (r.words || []).join(", ")})]), el("span", "n", null, {text: n + " match now"})]);
    })) : el("p", "gl-muted", "No word rules in settings (portal_ops_groups).");
    var mineEl = GRP.groups.length ? el("ul", "ok-mine", GRP.groups.map(function (g) {
      return el("li", null, [
        el("b", null, null, {text: g.name}),
        el("span", "m", null, {text: plural((g.members || []).length, "member")}),
        GRP.canEdit ? el("input", null, null, {type: "text", maxlength: "60", value: g.name, "data-rename": g.id, "aria-label": "New name for " + g.name}) : null,
        GRP.canEdit ? el("button", "ok-btn", "Rename", {type: "button", "data-gd": "rename", "data-id": g.id}) : null,
        GRP.canEdit ? el("button", "ok-btn", "Delete", {type: "button", "data-gd": "delete", "data-id": g.id}) : null
      ]);
    })) : el("p", "gl-muted", "No shared groups made yet.");
    clear(dlg);
    dlg.appendChild(el("div", "ok-gdlg-hd", [el("h2", null, "Groups & word rules"), el("button", "ok-btn", "Close", {type: "button", "data-gd": "close"})]));
    dlg.appendChild(el("div", "ok-gdlg-bd", [
      el("h3", null, "1. Shared groups made on this page" + (GRP.canEdit ? "" : " (read-only: portal admins change them)")),
      mineEl,
      el("h3", null, "2. Word rules from settings (portal_ops_groups)"),
      rulesEl,
      el("h3", null, "Try a name"),
      el("div", "ok-try", [
        el("input", null, null, {type: "text", id: "ok-try-in", placeholder: "e.g. esx-test-bkp01", "aria-label": "Try a name"}),
        el("span", "ok-try-out", "Type a host or datastore name.", {id: "ok-try-out", "aria-live": "polite"})
      ])
    ]));
    if (!dlg.open) {
      try { dlg.showModal(); } catch (e) { dlg.setAttribute("open", ""); }
    }
  }
  function grpBar() {
    if (!GRP.on || !ST.showGroupsBar) return null;
    var seg = function (cur, opts, onPick) {
      return el("div", "ok-seg", opts.map(function (o) {
        var b = el("button", null, null, {type: "button", text: o[1], "aria-pressed": cur === o[0] ? "true" : "false", title: o[2]});
        b.addEventListener("click", function () { onPick(o[0]); });
        return b;
      }), {role: "group"});
    };
    var kids = [
      el("span", "lb", "Group by"),
      seg(GRP.mode, [
        ["none", "Center (default)", "Default per-center sections"],
        ["cluster", "Cluster", "One band per vSphere cluster"],
        ["name", "Name", "Names matching without trailing numbers"],
        ["words", "Word rules", "Settings word rules (portal_ops_groups)"],
        ["all", "Words + own", "Shared page groups first, then word rules"]
      ], function (v) { GRP.mode = v; GRP.savedMode = true; grpSave(); if (v === "none") { GRP.select = false; GRP.picked = {}; } renderPane("vmware"); }),
      el("span", "lb", "Order"),
      seg(GRP.order, [
        ["worst", "Worst first", "Groups with the worst state on top"],
        ["settings", "Settings order", "As listed in settings"]
      ], function (v) { GRP.order = v; grpSave(); renderPane("vmware"); })
    ];
    var selBtn = el("button", "ok-btn" + (GRP.select ? " on" : ""), (GRP.select ? "\u2611 " : "\u2610 ") + "Select to group", {
      type: "button", "aria-pressed": GRP.select ? "true" : "false",
      disabled: !(GRP.canEdit && GRP.mode !== "none")
    });
    selBtn.addEventListener("click", function () { GRP.select = !GRP.select; if (!GRP.select) GRP.picked = {}; renderPane("vmware"); });
    kids.push(selBtn);
    var editBtn = el("button", "ok-btn", "Edit groups\u2026", {type: "button"});
    editBtn.addEventListener("click", grpDialog);
    kids.push(editBtn);
    var closeBtn = el("button", "ok-btn", "Hide bar", {type: "button"});
    closeBtn.addEventListener("click", function () { ST.showGroupsBar = false; renderPane("vmware"); });
    kids.push(closeBtn);
    if (GRP.err) kids.push(el("span", "ok-gwarn", null, {text: GRP.err}));
    else if (GRP.warnings.length) kids.push(el("span", "ok-gwarn", null, {text: "\u26A0 " + GRP.warnings[0]}));
    return el("div", "ok-gbar", kids, {"data-vn-key": "grp:bar", role: "toolbar", "aria-label": "Groups"});
  }
  function grpSelBar() {
    if (!GRP.select || !ST.showGroupsBar) return null;
    var keys = Object.keys(GRP.picked);
    if (!keys.length) {
      var doneBtn = el("button", "ok-btn", "Done", {type: "button"});
      doneBtn.addEventListener("click", function () { GRP.select = false; renderPane("vmware"); });
      return el("div", "ok-selbar", [el("b", null, "Select to group"), el("span", "names", "Tick hosts or datastores below."), doneBtn], {"data-vn-key": "grp:selbar:0"});
    }
    var inp = el("input", null, null, {type: "text", maxlength: "60", placeholder: "New group name", "aria-label": "New group name"});
    var mkBtn = el("button", "ok-btn on", "New group\u2026", {type: "button"});
    mkBtn.addEventListener("click", function () {
      var curKeys = Object.keys(GRP.picked);
      if (!curKeys.length) return;
      var nm = inp.value.trim();
      if (!nm) { toast("Type a name for the new group"); inp.focus(); return; }
      grpPost({op: "create", name: nm, members: curKeys}, function () { GRP.picked = {}; GRP.select = false; });
    });
    var cancelBtn = el("button", "ok-btn", "Cancel", {type: "button"});
    cancelBtn.addEventListener("click", function () { GRP.select = false; GRP.picked = {}; renderPane("vmware"); });
    return el("div", "ok-selbar", [
      el("b", null, null, {text: plural(keys.length, "item") + " selected"}),
      inp, mkBtn, cancelBtn
    ], {"data-vn-key": "grp:selbar:1"});
  }
  function renderGroupedSection(items, kind, nouns, words, renderItems) {
    var groups = grpOf(items, kind);
    if (!groups || !groups.length) return null;
    return groups.map(function (g) {
      grpNames[g.key] = g.name;
      var open = !GRP.fold[g.key];
      var hdrKids = KIT.groupHeader(g, el, {open: open, nouns: nouns, words: words, sharedText: "your group \u00B7 shared"});
      var sec = el("section", "ok-band w-" + g.worst + (open ? "" : " folded"), [
        el("div", "ok-band-hd", hdrKids),
        open ? el("div", "ok-band-bd", renderItems(g)) : null
      ], {"data-vn-key": "grpband:" + kind + ":" + g.key, "aria-label": g.name + " group"});
      sec.querySelectorAll('[data-act="grp-toggle"]').forEach(function (bt) {
        bt.addEventListener("click", function () {
          GRP.fold[g.key] = !GRP.fold[g.key];
          grpSave();
          renderPane("vmware");
        });
      });
      return sec;
    });
  }

  /* ---------- detail views ---------- */
  function crumbsFor(tab, label) {
    var labels = {overview: "Overview", vmware: "VMware", netapp: "NetApp"};
    var out = [{label: "VI & NetApp", hash: "#" + (ONLY_TAB || "overview")}];
    if (!ONLY_TAB) out.push({label: labels[tab] || "Overview", hash: "#" + tab});
    out.push({label: label});
    return out;
  }
  function problemsOn(kind, name, objId) {
    var cs = causesFor(kind, name, objId);
    if (!cs.length) return el("p", "gl-okline", [el("i", "gl-mark", "\u2713", {"aria-hidden": "true"}), "No open problem on it."]);
    var w = el("div", "gl-prob-list");
    cs.forEach(function (c) { w.appendChild(causeRow(c, {compact: true, tab: ST.tab, prefix: "sh-cause:"})); });
    return w;
  }
  function detailCause(c, tab, isRefresh) {
    var body = [];
    body.push(el("div", "gl-next-big", [el("span", "gl-lbl", "Next step"), el("p", null, null, {text: c.next || "Nothing to do now; watch it."})]));
    var imp = c.impact || {};
    var impBox = el("section", "gl-sec", [h3("What it hits")]);
    impBox.appendChild(el("p", null, null, {text: imp.text || ""}));
    if (imp.services && imp.services.length) impBox.appendChild(serviceChips(imp.services, 8));
    if (imp.ad_dcs && imp.ad_dcs.length) impBox.appendChild(el("p", "gl-ad", [sevChip("info", "AD domain controller", {cls: "xs"}), " " + imp.ad_dcs.join(", ")]));
    if (imp.hosts && imp.hosts.length && c.kind !== "drift") {
      impBox.appendChild(el("p", "gl-muted", null, {text: "Hosts: " + imp.hosts.slice(0, 6).join(", ") + (imp.hosts.length > 6 ? " +" + (imp.hosts.length - 6) + " more" : "")}));
    }
    (c.related || []).forEach(function (r) {
      impBox.appendChild(el("p", "gl-related", [sevChip("warn", "Related", {cls: "xs"}), " " + r.text]));
    });
    body.push(impBox);
    var aggrVols = groupedAggregateVolumes(c);
    if (aggrVols.length) {
      var agTitle = aggrVols.every(function (v) { return objState(v) === "crit"; }) ? "Critical volumes" : "Volumes at or over a limit";
      body.push(el("section", "gl-sec", [h3(agTitle), volTable(aggrVols, {compact: true, all: true})]));
    }
    var hostMatch = (c.kind === "host_down" || c.kind === "host_load") ? findHost(c.obj_id || c.obj_name) : null;
    body.push(actionRow({
      links: c.links || [],
      volume: c.obj_kind === "vol" ? findVol(c.obj_id || c.obj_name) : c,
      expand: c,
      expandLabel: c.obj_kind === "ds" ? "Expand datastore" : "",
      what: c.title,
      askKey: c.ask_key,
      id: c.id,
      itemType: "alert",
      pinId: "cause:" + c.id,
      feedback: true,
      hostFqdn: hostMatch ? hostMatch.host.name : "",
      shareLines: [sevOf(c.sev).word + " (" + (c.pri || "") + ")", c.where || "", imp.text || "", c.next || ""].filter(Boolean)
    }));
    var fbf = feedbackForm(c.id);
    if (fbf) body.push(fbf);
    if (hostMatch) {
      var hf = hostActionForm(hostMatch.host.name);
      if (hf) body.push(hf);
    }
    var gb = guideBlock(c.not_read ? "unread" : c.kind);
    if (gb) body.push(gb);
    var ch = c.chain || {};
    if (ch.aggr || ch.host || (ch.dss && ch.dss.length) || (ch.vols && ch.vols.length)) {
      var sec = el("section", "gl-sec", [h3("Where it sits", el("small", "gl-muted", " \u00B7 click a box to open it"))]);
      sec.appendChild(chainPicture(ch));
      body.push(sec);
    }
    if (c.kind === "snapmirror" && ch.src) {
      var sm = findSm(c.obj_id || ch.dst);
      if (sm) {
        body.push(el("section", "gl-sec", [h3("The copy"), kvList([
          kv("From", (sm.src_site || "") + " \u00B7 " + (sm.src || "")),
          kv("To", (sm.dst_site || "") + " \u00B7 " + (sm.dst || "")),
          kv("Kind", sm.kind || "\u2014"),
          kv("Lag", (sm.lag_text || "\u2014") + " (limit " + (sm.limit_text || "\u2014") + ")", {num: true}),
          kv("State", sm.state || "\u2014"),
          sm.why ? kv("Why", sm.why) : null
        ])]));
      }
    }
    if (c.kind === "host_down" && hostMatch) {
      body.push(el("section", "gl-sec", [
        h3("VMs that were on " + (c.obj_name || hostMatch.host.short)),
        vmList(hostMatch.host.vms, {foldKey: "cause-vms:" + c.id})
      ]));
    }
    var ra = rawAlerts(c.alerts);
    if (ra) body.push(ra);
    openSheet({
      eyebrow: "Problem \u00B7 " + (c.site || "no center") + (ageOf(c) ? " \u00B7 " + ageOf(c) : ""),
      title: c.title,
      sev: c.sev,
      sub: c.where,
      crumbs: crumbsFor(tab, c.obj_name || c.title),
      body: body,
      isRefresh: isRefresh
    });
  }
  function detailHost(idOrShort, tab, isRefresh) {
    var f = findHost(idOrShort);
    if (!f) {
      return openSheet({title: idOrShort, sub: "Not in the last read", crumbs: crumbsFor(tab, idOrShort), body: el("p", null, "This host is in no vCenter the portal read."), isRefresh: isRefresh});
    }
    var h = f.host, cl = f.cluster, d = ST.data;
    var st = h.state === "maint" ? "maint" : h.state === "down" ? "down" : h.state === "unknown" ? "notread" : h.state;
    var lim = h.limits || (d.vmware && d.vmware.limits) || {};
    var cpuLim = lim.cpu || [], memLim = lim.mem || [];
    var body = [];
    body.push(kvList([
      kv("State", [sevChip(st, sevOf(st).word), h.down_age ? el("span", "num", " for " + h.down_age) : null, h.maint_reason ? el("span", null, null, {text: " \u00B7 " + h.maint_reason}) : null]),
      kv("Where", (h.site || "no center") + " \u00B7 cluster " + cl.name + " \u00B7 vCenter " + (f.vc.short || f.vc.name)),
      kv("Address", h.ip || "\u2014", {num: true}),
      kv("Build", (h.build || "\u2014") + (h.build_drift ? " \u00B7 differs from baseline " + ((d.vmware && d.vmware.build_baseline) || "") : "")),
      kv("VMs", String(h.vm_count !== undefined ? h.vm_count : (h.vms || []).length), {num: true})
    ]));
    if (h.state !== "unknown" && h.state !== "down") {
      body.push(el("section", "gl-sec", [
        h3("Load", el("small", "gl-muted", " \u00B7 " + (h.cpu_window || "now"))),
        el("div", "gl-load", [
          el("div", "gl-load-row", [el("span", "gl-lbl", "CPU"), bar(h.cpu, cpuLim[0], cpuLim[1], {label: "CPU"})]),
          el("div", "gl-load-row", [el("span", "gl-lbl", "Memory"), bar(h.mem, memLim[0], memLim[1], {label: "Memory"})])
        ])
      ]));
    } else if (h.state === "unknown") {
      body.push(el("p", "gl-notread-note", [sevChip("notread"), " Its vCenter did not answer: load and VM states are from the last successful read" + (f.vc.age_text ? ", " + f.vc.age_text : "") + "."]));
    }
    body.push(el("section", "gl-sec", [h3("Problems on it"), problemsOn("host", h.short || h.name, h.id)]));
    body.push(actionRow({
      links: ["actions_maint", "actions_unmanage"],
      what: "host " + (h.short || h.name),
      pinId: "host:" + (h.id || h.short || h.name),
      hostFqdn: h.name,
      shareLines: [cl.name, sevOf(st).word, (h.vm_count || 0) + " VMs"]
    }));
    var hf = hostActionForm(h.name);
    if (hf) body.push(hf);
    var dss = (d.datastores || []).filter(function (x) {
      return (!x.vc || !h.vc || x.vc === h.vc) && (x.hosts || []).some(function (n) { return n === h.name || n.split(".")[0] === (h.short || h.name); });
    });
    if (dss.length) body.push(el("section", "gl-sec", [h3("Datastores it mounts"), dsTable(dss, {compact: true})]));
    var want = ST.focusVm || "";
    body.push(el("section", "gl-sec", [
      h3("VMs on it", el("small", "gl-muted", " \u00B7 by service, priority once")),
      vmList(h.vms, {hit: want, foldKey: "host-vms:" + (h.id || h.short)})
    ]));
    openSheet({
      eyebrow: "Host \u00B7 " + (h.site || "no center"),
      title: h.short || h.name,
      sev: st,
      sub: h.name,
      crumbs: crumbsFor(tab, h.short || h.name),
      body: body,
      isRefresh: isRefresh
    });
    if (want) {
      var hitEl = document.querySelector(".gl-sheet .gl-vms li.hit");
      if (hitEl) {
        var rest = hitEl.closest(".gl-vmlist-rest");
        if (rest) {
          rest.hidden = false;
          var fb = rest.previousSibling;
          if (fb && fb.classList && fb.classList.contains("gl-fold")) {
            fb.setAttribute("aria-expanded", "true");
            if (fb.firstChild) fb.firstChild.textContent = "\u25BE";
          }
        }
        hitEl.scrollIntoView({block: "center"});
      }
      ST.focusVm = "";
    }
  }
  /* a cluster of one host never has a spare: said, but not a warning */
  function alone(c) { return c.n_plus_one === false && c.hosts_total === 1; }
  function loadGap(m) {
    var n = Math.max(m.cpu_unread || 0, m.mem_unread || 0);
    return n ? el("p", "gl-muted gl-wide", null, {text: "Average without " + plural(n, "host") + " that " + (n === 1 ? "was" : "were") + " not read"}) : null;
  }
  function detailCluster(idOrName, tab, isRefresh) {
    var f = findCluster(idOrName);
    if (!f) return openSheet({title: idOrName, crumbs: crumbsFor(tab, idOrName), body: el("p", null, "Unknown cluster."), isRefresh: isRefresh});
    var cl = f.cluster, m = f.meta || {}, d = ST.data;
    var vmwLim = (d.vmware && d.vmware.limits) || {};
    var cpuLim = vmwLim.cpu || [], memLim = vmwLim.mem || [];
    var sev = m.sev === "unknown" ? "notread" : (m.sev || "unknown");
    var body = [];
    body.push(kvList([
      kv("Hosts", [el("span", "num", (m.hosts_online || 0) + " of " + (m.hosts_total || (cl.hosts || []).length) + " up"), m.hosts_down ? el("span", null, " \u00B7 " + plural(m.hosts_down, "down")) : null, m.hosts_maint ? el("span", null, " \u00B7 " + m.hosts_maint + " in maintenance") : null]),
      kv([term("N+1")], m.n_plus_one === true ? "Yes - one host can fail" : alone(m) ? "One host only, no spare" : m.n_plus_one === false ? [sevChip("warn", "Lost", {cls: "xs"}), " one more failure leaves VMs down"] : "Not read"),
      kv([term("HA")], m.ha === true ? "On (" + (m.ha_label || "Enabled") + ")" : m.ha === false ? "Off" : "Not read"),
      kv([term("DRS")], m.drs === true ? "On" : m.drs === false ? "Off" : "Not read"),
      kv("Where", (m.site || f.vc.site || "no center") + " \u00B7 " + (f.vc.short || f.vc.name) + (m.datacenter ? " \u00B7 " + m.datacenter : ""))
    ]));
    body.push(el("section", "gl-sec", [
      h3("Load, cluster average"),
      el("div", "gl-load", [
        el("div", "gl-load-row", [el("span", "gl-lbl", "CPU"), bar(m.cpu_avg, cpuLim[0], cpuLim[1], {label: "CPU"})]),
        el("div", "gl-load-row", [el("span", "gl-lbl", "Memory"), bar(m.mem_avg, memLim[0], memLim[1], {label: "Memory"})])
      ]),
      loadGap(m)
    ]));
    body.push(el("section", "gl-sec", [h3("Hosts"), hostRows(cl.hosts || [], {all: true})]));
    var dss = (d.datastores || []).filter(function (x) {
      return (!m.site || x.site === m.site) && (x.hosts || []).some(function (n) { return (cl.hosts || []).some(function (h) { return h.name === n; }); });
    });
    if (dss.length) body.push(el("section", "gl-sec", [h3("Datastores"), dsTable(dss, {compact: true})]));
    body.push(actionRow({links: [], what: "cluster " + cl.name, pinId: "cluster:" + (cl.id || cl.name)}));
    openSheet({eyebrow: "Cluster \u00B7 " + (m.site || f.vc.site || "no center"), title: cl.name, sev: sev, crumbs: crumbsFor(tab, cl.name), body: body, isRefresh: isRefresh});
  }
  function detailVcenter(short, tab, isRefresh) {
    var vc = (ST.data.vcenters || []).filter(function (v) { return v.short === short || v.name === short || v.id === short; })[0];
    if (!vc) return openSheet({title: short, crumbs: crumbsFor(tab, short), body: el("p", null, "Unknown vCenter."), isRefresh: isRefresh});
    var sev = vc.state === "notread" || vc.state === "error" ? "notread" : vc.cert_state === "warn" ? "warn" : "ok";
    var body = [kvList([
      kv("Read", vc.state === "notread" || vc.state === "error" ? [sevChip("notread"), " " + (vc.why || "not read")] : "OK \u00B7 " + (vc.age_text || "")),
      kv("Version", (vc.version || "not read") + (vc.build ? " build " + vc.build : "")),
      kv("Certificate", vc.cert_note || (isNum(vc.cert_days) ? vc.cert_days + " d" : "not read"), {num: true}),
      kv("Services", (vc.svc_health || "not read") + (vc.svc_note ? " \u00B7 " + vc.svc_note : "")),
      kv("Clusters", String((vc.clusters || []).length), {num: true})
    ])];
    body.push(el("section", "gl-sec", [h3("Problems on it"), problemsOn("vcenter", vc.short || vc.name, vc.id)]));
    body.push(actionRow({links: [], what: "vCenter " + (vc.short || vc.name), pinId: "vc:" + (vc.short || vc.name)}));
    var ul = el("ul", "gl-plain");
    (vc.clusters || []).forEach(function (cl) {
      var a = el("a", null, null, {href: "#vmware/cluster/" + encodeURIComponent(cl.id || cl.name), text: cl.name});
      a.addEventListener("click", function (ev) { ev.preventDefault(); nav("#vmware/cluster/" + encodeURIComponent(cl.id || cl.name)); });
      ul.appendChild(el("li", null, [a, el("small", "gl-muted num", " \u00B7 " + plural((cl.hosts || []).length, "host"))]));
    });
    body.push(el("section", "gl-sec", [h3("Clusters"), ul]));
    openSheet({eyebrow: "vCenter \u00B7 " + (vc.site || "no center"), title: vc.short || vc.name, sev: sev, sub: vc.name, crumbs: crumbsFor(tab, vc.short || vc.name), body: body, isRefresh: isRefresh});
  }
  function detailDs(idOrName, tab, isRefresh) {
    var x = findDs(idOrName);
    if (!x && hxMaybeFetchDetail("ds", idOrName, tab, isRefresh)) return;
    if (!x && goneDetail("ds", idOrName, tab, isRefresh)) return;
    if (!x && hxUnavailableDetail("ds", idOrName, tab, isRefresh)) return;
    if (!x) return openSheet({title: idOrName, crumbs: crumbsFor(tab, idOrName), body: el("p", null, "Unknown datastore."), isRefresh: isRefresh});
    var sev = x.accessible === false ? "crit" : x.stale ? "notread" : x.sev;
    var volObj = x.vol_id ? findVol(x.vol_id) : findVol(x.vol_name);
    var agObj = x.aggr_id ? findAggr(x.aggr_id) : findAggr(x.aggr_name);
    var body = [];
    body.push(el("div", "gl-bigbar", [
      bar(x.used_pct, x.warn, x.crit, {label: "Used", sev: x.stale ? "notread" : null, extra: x.cap_text}),
      el("span", "gl-muted num", null, {text: (x.cap_text || x.size_text || "") + " \u00B7 " + (x.free_text || "?") + " free"})
    ]));
    body.push(pinLine("ds", x));
    body.push(hxDetailLine("ds", x));
    body.push(kvList([
      kv("State", x.accessible === false ? [sevChip("crit", "Unreachable"), " on " + plural((x.hosts || []).length, "host")] : x.stale ? [sevChip("notread"), " " + (x.stale_label || "stale")] : sevChip(x.sev, sevOf(x.sev).word)),
      kv([term("days to full")], (x.days_text || "\u2014") + (x.growth_text && x.growth_text !== "\u2014" ? " \u00B7 " + x.growth_text : ""), {num: true}),
      kv("Type", (x.type || "\u2014") + (x.mount_or_extent && x.mount_or_extent !== "\u2014" ? " \u00B7 " + x.mount_or_extent : "")),
      kv("Backed by", x.backed_by && x.backed_by.matched ? (x.vol_name || "") + " on " + (x.aggr_name || "") + " (" + (x.backed_by.cluster || "") + (x.proof ? ", " + x.proof : "") + ")" : "Not verified"),
      kv("Mounted on", plural((x.hosts || []).length, "host") + (x.site ? " \u00B7 " + x.site : "")),
      kv("VMs", (x.vm_count || 0) + " (" + (x.p1_count || 0) + " P1)", {num: true})
    ]));
    body.push(el("section", "gl-sec", [h3("Problems on it"), problemsOn("ds", x.name, x.id)]));
    body.push(actionRow({
      links: volLinks({expand_href: x.expand_href, expand_options: x.expand_options, expand_why: x.expand_why, snapshots_href: x.vol_id && volObj && volObj.snapshots_href}),
      volume: volObj,
      expand: x,
      expandLabel: "Expand datastore",
      what: "datastore " + x.name,
      pinId: "ds:" + (x.id || x.name),
      shareLines: [(x.free_text || "?") + " free / " + (x.size_text || "?"), (x.vm_count || 0) + " VMs", x.days_text || ""]
    }));
    body.push(el("section", "gl-sec", [
      h3("Where it sits", el("small", "gl-muted", " \u00B7 click a box to open it")),
      chainPicture({
        site: x.site,
        aggr: x.aggr_name,
        aggr_id: x.aggr_id || (agObj && agObj.id),
        aggr_pct: agObj ? agObj.pct : null,
        vols: x.backed_by && x.backed_by.matched && x.vol_name ? [{name: x.vol_name, id: x.vol_id || (volObj && volObj.id), pct: volObj ? volObj.pct : null, snap_pct: volObj ? volObj.snap_pct : null}] : [],
        dss: [{name: x.name, id: x.id, pct: x.used_pct, vms: x.vm_count, p1: x.p1_count}],
        hosts: (x.hosts || []).map(function (h) { return h.split(".")[0]; })
      })
    ]));
    body.push(el("section", "gl-sec", [
      h3("VMs on it", el("small", "gl-muted", " \u00B7 by service, priority once")),
      vmList(x.vms, {host: true, foldKey: "ds-vms:" + (x.id || x.name)})
    ]));
    openSheet({eyebrow: "Datastore \u00B7 " + (x.site || "no center"), title: x.name, sev: sev, sub: x.vc, crumbs: crumbsFor(tab, x.name), body: body, isRefresh: isRefresh});
  }
  function detailVol(idOrName, tab, isRefresh) {
    var v = findVol(idOrName);
    if (!v && hxMaybeFetchDetail("vol", idOrName, tab, isRefresh)) return;
    if (!v && goneDetail("vol", idOrName, tab, isRefresh)) return;
    if (!v && hxUnavailableDetail("vol", idOrName, tab, isRefresh)) return;
    if (!v) return openSheet({title: idOrName, crumbs: crumbsFor(tab, idOrName), body: el("p", null, "Unknown volume."), isRefresh: isRefresh});
    var na = (ST.data && ST.data.netapp) || {};
    var agObj = v.aggr_id ? findAggr(v.aggr_id) : findAggr(v.aggr);
    var body = [];
    body.push(el("div", "gl-bigbar", [
      v.stale ? sevChip("notread", v.stale_label) : null,
      bar(v.pct, isNum(v.warn) ? v.warn : na.vol_warn, isNum(v.crit) ? v.crit : na.vol_crit, {label: "Used", sev: v.stale ? "notread" : null, extra: v.cap_text || v.size_text}),
      el("span", "gl-muted num", null, {text: (v.cap_text || v.size_text || "") + " \u00B7 " + (v.free_text || "?") + " free"})
    ]));
    body.push(pinLine("vol", v));
    body.push(hxDetailLine("vol", v));
    body.push(kvList([
      kv([term("snap reserve")], isNum(v.snap_pct) ? [bar(v.snap_pct, 90, 100, {label: "Snapshot reserve used", cls: "inline"}), el("span", "num", " " + (isNum(v.snap_reserve) ? v.snap_reserve + " % reserved" : ""))] : (v.snap_note || "not read")),
      kv([term("days to full")], (v.days_text || "\u2014") + (v.growth_text && v.growth_text !== "\u2014" ? " \u00B7 " + v.growth_text : ""), {num: true}),
      kv("Protocol", (v.proto || "\u2014") + (v.lun_count ? " \u00B7 " + plural(v.lun_count, "LUN") + (v.lun_state ? " " + v.lun_state : "") : "")),
      kv("Datastore", (v.ds_names || []).length ? v.ds_names.join(", ") : "none (archive, DR copy or vault)"),
      kv([term("aggregate")], (v.aggr || "\u2014") + " \u00B7 " + (v.cluster || "") + (v.site ? " \u00B7 " + v.site : "")),
      kv([term("SVM")], v.svm || "\u2014"),
      kv("VMs", (v.vm_count || 0) + " (" + (v.p1_count || 0) + " P1)", {num: true})
    ]));
    var lunSec = hxLunSection(v);
    if (lunSec) body.push(lunSec);
    var sms = (na.snapmirror || []).filter(function (s) {
      return String(s.src || "").split(":")[1] === v.name || String(s.dst || "").split(":")[1] === v.name;
    });
    if (sms.length) body.push(el("section", "gl-sec", [h3("Copies (" + plural(sms.length, "SnapMirror relationship") + ")"), smTable(sms, {compact: true})]));
    body.push(el("section", "gl-sec", [h3("Problems on it"), problemsOn("vol", v.name, v.id)]));
    body.push(actionRow({links: volLinks(v), volume: v, what: "volume " + v.name, pinId: "vol:" + (v.id || v.name)}));
    var dss = (v.ds_ids || []).map(findDs).filter(Boolean);
    if (!dss.length) dss = (v.ds_names || []).map(findDs).filter(Boolean);
    body.push(el("section", "gl-sec", [
      h3("Where it sits", el("small", "gl-muted", " \u00B7 click a box to open it")),
      chainPicture({
        site: v.site,
        aggr: v.aggr,
        aggr_id: v.aggr_id || (agObj && agObj.id),
        aggr_pct: agObj ? agObj.pct : null,
        vols: [{name: v.name, id: v.id, pct: v.pct, snap_pct: v.snap_pct}],
        dss: dss.map(function (x) { return {name: x.name, id: x.id, pct: x.used_pct, vms: x.vm_count, p1: x.p1_count}; }),
        hosts: dss.length ? (dss[0].hosts || []).map(function (h) { return h.split(".")[0]; }) : []
      })
    ]));
    openSheet({eyebrow: "Volume \u00B7 " + (v.site || "no center"), title: v.name, sev: objState(v), sub: (v.cluster || "") + " / " + (v.svm || ""), crumbs: crumbsFor(tab, v.name), body: body, isRefresh: isRefresh});
    if (ST.focusLun) {
      var lunHit = document.querySelector('.gl-sheet [data-hx-lun-id="' + CSS.escape(ST.focusLun) + '"]');
      if (lunHit) lunHit.scrollIntoView({block: "center"});
    }
  }
  // An aggregate itself does not grow here: pick one of its volumes or LUNs, fullest first.
  function aggrExpand(a, vols) {
    if (((ST.data && ST.data.me && ST.data.me.links) || []).indexOf("expand") < 0) return null;
    if (a.expand_blocked) return {expand_why: "the aggregate is over its limit"};
    var opts = [], targets = Object.create(null), ambiguous = false;
    function add(v, lun, sub, href) {
      if (!href) return;
      var label = vols.length > 1 ? v.svm + " / " + v.name + (lun ? " \u00B7 " + lun : "") : lun || v.name;
      if (targets[label] && targets[label] !== href) ambiguous = true;
      if (!targets[label]) opts.push({label: label, sub: sub, href: href});
      targets[label] = href;
    }
    vols.slice().sort(function (x, y) { return (isNum(y.pct) ? y.pct : -1) - (isNum(x.pct) ? x.pct : -1); }).forEach(function (v) {
      if (v.expand_href) add(v, v.lun_rows && v.lun_rows.length === 1 ? v.lun_rows[0].name : "", pctTxt(v.pct), v.expand_href);
      else (v.expand_options || []).forEach(function (o) { add(v, o.label, o.sub, o.href); });
    });
    if (ambiguous) return {expand_why: "more than one target has the same name"};
    if (opts.length) return {expand_options: opts};
    return vols.some(function (v) { return v.expand_why; }) ? {expand_why: "none of its volumes can be expanded now \u2014 open a volume to see why"} : null;
  }
  function detailAggr(idOrName, tab, isRefresh) {
    var a = findAggr(idOrName);
    if (!a && hxMaybeFetchDetail("aggr", idOrName, tab, isRefresh)) return;
    if (!a && goneDetail("aggr", idOrName, tab, isRefresh)) return;
    if (!a && hxUnavailableDetail("aggr", idOrName, tab, isRefresh)) return;
    if (!a) return openSheet({title: idOrName, crumbs: crumbsFor(tab, idOrName), body: el("p", null, "This aggregate is missing from the current inventory."), isRefresh: isRefresh});
    var na = (ST.data && ST.data.netapp) || {};
    var maxPct = isNum(a.expand_max_pct) ? a.expand_max_pct : na.aggr_max_pct;
    var vols = (na.volumes || []).filter(function (v) {
      return (a.id && (v.aggr_id === a.id || (v.aggr_ids || []).indexOf(a.id) >= 0)) ||
        (!v.aggr_id && !(v.aggr_ids || []).length && v.aggr === a.name && v.cluster === a.cluster);
    });
    var body = [];
    body.push(el("div", "gl-bigbar", [
      a.stale ? sevChip("notread", a.stale_label) : null,
      bar(a.pct, isNum(a.warn) ? a.warn : na.aggr_warn, isNum(a.crit) ? a.crit : na.aggr_crit, {label: "Used", sev: a.stale ? "notread" : null, extra: (a.size_text || "") + " total"}),
      el("span", "gl-muted num", null, {text: (a.free_text || "?") + " free of " + (a.size_text || "?")})
    ]));
    body.push(pinLine("aggr", a));
    body.push(hxDetailLine("aggr", a));
    body.push(kvList([
      kv([term("days to full")], (a.days_text || "\u2014") + (a.growth_text && a.growth_text !== "\u2014" ? " \u00B7 " + a.growth_text : ""), {num: true}),
      isNum(maxPct) ? kv("Expand limit", a.expand_blocked ? [sevChip("crit", "Blocked", {cls: "xs"}), " volumes cannot grow above " + Math.round(maxPct) + " % aggregate use"] : "Volumes may grow up to " + Math.round(maxPct) + " % aggregate use", {num: true}) : null,
      kv("Node", (a.node || "\u2014") + " \u00B7 " + (a.cluster || "") + (a.site ? " \u00B7 " + a.site : "")),
      kv("Holds", plural(vols.length, "volume") + " \u00B7 " + plural(a.ds_count || 0, "datastore") + " \u00B7 " + plural(a.vm_count || 0, "VM"), {num: true})
    ]));
    body.push(el("section", "gl-sec", [h3("Problems on it"), problemsOn("aggr", a.name, a.id)]));
    body.push(actionRow({
      links: ["expand", "snapshots"],
      expand: aggrExpand(a, vols),
      what: "aggregate " + a.cluster + ":" + a.name,
      pinId: "aggr:" + (a.id || a.name),
      shareLines: [sevOf(a.sev).word, (a.free_text || "?") + " free / " + (a.size_text || "?"), a.days_text || ""]
    }));
    body.push(el("section", "gl-sec", [h3("Volumes in it", el("small", "gl-muted", " \u00B7 fullest first")), volTable(vols, {compact: true, all: true})]));
    openSheet({eyebrow: "Aggregate \u00B7 " + (a.site || "no center"), title: a.name, sev: objState(a), sub: a.cluster, crumbs: crumbsFor(tab, a.name), body: body, isRefresh: isRefresh});
  }
  function detailSm(id, tab, isRefresh) {
    var s = findSm(id);
    if (!s && hxMaybeFetchDetail("copy", id, tab, isRefresh)) return;
    if (!s && hxUnavailableDetail("copy", id, tab, isRefresh)) return;
    if (!s) return openSheet({title: id, crumbs: crumbsFor(tab, id), body: el("p", null, "Unknown SnapMirror relationship."), isRefresh: isRefresh});
    var c = ((ST.data && ST.data.causes) || []).filter(function (x) { return x.obj_id === s.id; })[0];
    if (c) return detailCause(c, tab, isRefresh);
    var dVol = String(s.dst || "").split(":")[1] || s.dst || "";
    var body = [
      s.hx ? hxDetailLine("copy", s) : null,
      kvList([
        kv("From", (s.src_site || "?") + " \u00B7 " + (s.src || "")),
        kv("To", (s.dst_site || "?") + " \u00B7 " + (s.dst || "")),
        kv("Kind", s.kind || "\u2014"),
        kv([term("lag")], [lagBar(s), el("span", "num", " " + (s.lag_text || "\u2014") + " of " + (s.limit_text || "\u2014"))]),
        kv("State", (s.health_label || "") + (s.state ? " \u00B7 " + s.state : ""))
      ])
    ];
    body.push(actionRow({links: ["snapmirror"], what: "copy " + s.dst, pinId: "sm:" + (s.id || s.dst)}));
    openSheet({eyebrow: "SnapMirror \u00B7 to " + (s.dst_site || "?"), title: dVol, sev: s.sev, sub: (s.src || "") + " \u2192 " + (s.dst || ""), crumbs: crumbsFor(tab, dVol), body: body, isRefresh: isRefresh});
  }
  /* 1.194.0: an EMS event as a short block: what happened, when, who, and ONTAP's own text behind a click */
  var EMS_PLAIN = {
    "nblade.nosmbvernegotiated": {
      title: "A client could not connect over SMB",
      what: "It offered only SMB versions that are off on this Vserver. Often an old device or a scanner that asks for SMB1. Not a storage fault.",
      next: "Look up the client. If it needs the share, turn on SMB 2 or 3 on the client.",
      facts: [["Vserver", /\bVserver "([^"]+)"/i], ["Client", /\bclient\s+"?([^\s",]+)/i]]
    }
  };
  function emsList(rows, withNode) {
    var ul = el("ul", "gl-ems");
    rows.forEach(function (e) {
      var ev = e.ev || "Event", msg = e.msg || "", full = msg + (e.msg_cut ? "\u2026" : "");
      var name = ev.toLowerCase(), long = msg.length > 200;
      var plain = Object.prototype.hasOwnProperty.call(EMS_PLAIN, name) && EMS_PLAIN[name];
      var key = [e.cluster, e.node, ev, e.client, e.sev_label].join(":");
      var facts = plain ? plain.facts.map(function (f) { var m = f[1].exec(msg); return m ? kv(f[0], m[1]) : null; }).filter(Boolean) : [];
      ul.appendChild(el("li", "s-" + sevOf(e.sev).cls, [
        el("div", "gl-ems-h", [sevChip(e.sev, e.sev_label || sevOf(e.sev).word, {cls: "xs"}), el("b", null, null, {text: plain ? plain.title : ev})]),
        el("p", "gl-muted num", null, {text: [e.shown || e.t, withNode ? e.node || e.cluster : "", (e.n || 1) > 1 ? e.n + " times" : "once",
          e.texts > 1 ? "latest of " + e.texts + " different texts" : ""].filter(Boolean).join(" \u00B7 ")}),
        plain ? el("p", null, null, {text: plain.what}) : msg ? el("p", null, null, {text: long ? msg.slice(0, 200).replace(/\s+\S*$/, "") + "\u2026" : full}) : null,
        facts.length ? kvList(facts) : null,
        plain ? el("p", null, [el("b", null, "Next: "), plain.next]) : null,
        msg && (plain || long) ? el("details", null, [
          el("summary", null, "ONTAP message"),
          el("p", "gl-ems-raw", [plain ? el("b", null, null, {text: ev}) : null, el("span", null, null, {text: (plain ? " " : "") + full}), e.msg_cut ? el("span", "gl-muted", " Cut after 400 characters.") : null])
        ], {"data-vn-key": "emsd:" + key}) : null
      ], {"data-vn-key": "ems:" + key}));
    });
    return ul;
  }
  function detailNode(name, tab, isRefresh) {
    var n = findNode(name);
    if (!n) return openSheet({title: name, crumbs: crumbsFor(tab, name), body: el("p", null, "Unknown NetApp node."), isRefresh: isRefresh});
    var na = (ST.data && ST.data.netapp) || {};
    var minSpares = (na.disks && isNum(na.disks.min_spares)) ? na.disks.min_spares : null;
    var dk = ((na.disks && na.disks.rows) || []).filter(function (r) { return r.node === name; })[0];
    var ems = ((na.ems && na.ems.rows) || []).filter(function (r) { return r.node === name; });
    var aggrs = (na.aggregates || []).filter(function (a) { return a.node === name; });
    var body = [kvList([
      kv("State", (n.state || "unknown") + (isNum(n.up_days) ? " \u00B7 up " + n.up_days + " days" : "")),
      kv([term("takeover")], n.takeover_ok === true ? "Possible (partner " + (n.partner || "?") + ")" : [sevChip("warn", n.takeover || "Disabled", {cls: "xs"}), " partner " + (n.partner || "?")]),
      kv("Model", n.model || "\u2014"),
      dk ? kv("Disks", [
        dk.failed ? sevChip("crit", plural(dk.failed, "failed"), {cls: "xs"}) : el("span", "num", "0 failed"),
        el("span", "num", " \u00B7 " + plural(dk.spares || 0, "spare") + (minSpares !== null && (dk.spares || 0) < minSpares ? " (below " + minSpares + ")" : "") + (dk.rebuild ? " \u00B7 " + dk.rebuild + " rebuilding" : ""))
      ]) : null,
      kv("Aggregates", aggrs.length ? aggrs.map(function (a) {
        return el("a", "gl-link", a.name, {href: "#netapp/aggr/" + encodeURIComponent(a.id || a.name)});
      }) : "\u2014")
    ])];
    if (ems.length) {
      body.push(el("section", "gl-sec", [h3("EMS alerts, last " + Math.round(((na.ems && na.ems.counts && na.ems.counts.hours) || 24)) + " h"), emsList(ems)]));
    }
    body.push(el("section", "gl-sec", [h3("Problems on it"), problemsOn("node", n.node, n.node)]));
    body.push(actionRow({links: [], what: "node " + n.node, pinId: "node:" + n.node}));
    openSheet({eyebrow: "NetApp node \u00B7 " + (n.site || "no center"), title: n.node, sev: n.sev, sub: n.cluster, crumbs: crumbsFor(tab, n.node), body: body, isRefresh: isRefresh});
  }
  /* Help links to the monitoring SOP in Docs and as a PDF. */
  function detailHelp(tab, isRefresh) {
    var inner = el("div", "gl-guide-inner gl-help");
    function part(title, kids) { inner.appendChild(el("h4", null, title)); add(inner, kids); }
    function list(tag, rows) {
      var l = el(tag, tag === "ul" ? "gl-help-ul" : null);
      rows.forEach(function (x) { l.appendChild(el("li", null, x)); });
      return l;
    }
    function b(t) { return el("b", null, t); }
    part("Read it from the top", [list("ol", ONLY_TAB ? [
      [b("The cards"), " show each center's storage and the worst thing there."],
      [b("The tables"), " show every aggregate, volume and copy, the fullest or latest first."],
      [b("Click a name"), " to see its numbers, its limits and where it sits."]
    ] : [
      [b("The headline"), " says whether something needs action now."],
      [b("The gauges"), " show the worst value of each kind. The thin outer band marks the limits: green, amber from the warn limit, red from the critical limit. A grey piece was not read. Click a gauge to open what is behind it."],
      [b("The center cards"), " show VMware, NetApp and the worst thing at each center."],
      [b("Needs attention"), " lists the problems, worst first, one row per cause: what it hits and what to do next."],
      [b("Click a row"), " for what it means, what to check first, what to do then, and where it sits."]
    ])]);
    part("The states", [el("div", "gl-help-states", [
      ["crit", "Down, or about to be. Open it now."],
      ["warn", "Nothing is down yet. Plan it this week."],
      ["info", "Housekeeping, when there is time."],
      ["ok", "Read and inside its limits."],
      ["notread", "No fresh data. It does not mean OK."]
    ].map(function (x) { return el("div", "gl-help-state", [sevChip(x[0]), el("span", null, x[1])]); }))]);
    part("Get around", [list("ul", [
      [b("Back"), " or the ", b("Esc"), " key closes this panel. ", ONLY_TAB ? null : b("Overview"), ONLY_TAB ? null : " is always the main page."],
      [b("Search"), " finds a host, VM or datastore by a part of its name."],
      ["A word with a small ", b("?"), " explains itself: click it."],
      [b("Guide"), " shows or hides the explanations and steps."]
    ])]);
    part("Is it safe?", [el("p", null, [b("Check first"), " steps only look. ", b("Then"), " steps are changes and say who must agree. " + (canRunOps() ? "Looking never changes anything: only Maintenance mode and Unmanage on a host start a job, after a form." : "This page only reads.")])]);
    var links = el("p", "gl-help-links", [
      el("a", "gl-btn", "SOP: how to use this page", {href: BASE + "docs/vi-monitoring-sop", title: "Opens the Docs page: what things are and how to operate"}),
      el("a", "gl-btn", "SOP as a PDF", {href: BASE + "docs/pdf/Site-Automation-VI-Monitoring-SOP.pdf", title: "Opens the SOP as a PDF to print"})
    ]);
    openSheet({title: "How to read this page", sub: "One screen, for someone new to VI", crumbs: crumbsFor(tab, "Help"), body: [inner, links], isRefresh: isRefresh});
  }
  function detail(r, isRefresh) {
    var k = r.kind, id = r.id || "", tab = r.tab || ST.tab;
    ST.sheetRoute = {tab: tab, kind: k, id: id};
    if (k !== "lun" && !(k === "vol" && ST.focusLun && ST.focusLun.indexOf(id + ":") === 0)) {
      ST.focusLun = "";
    }
    if (k === "hidden") return hxSheetRoute(r, tab, isRefresh);
    if (k === "lun") return hxOpenLunVolume(id, tab, isRefresh);
    if (k === "help") return detailHelp(tab, isRefresh);
    if (k === "cause") {
      var c = findCause(id);
      return c ? detailCause(c, tab, isRefresh) : openSheet({title: "Problem gone", crumbs: crumbsFor(tab, id), body: el("p", null, "This problem is no longer in the feed."), isRefresh: isRefresh});
    }
    if (k === "vm" && VMH) return detailVm(id, tab, isRefresh);
    if (k === "host") return detailHost(id, tab, isRefresh);
    if (k === "cluster") return detailCluster(id, tab, isRefresh);
    if (k === "vcenter") return detailVcenter(id, tab, isRefresh);
    if (k === "ds") return detailDs(id, tab, isRefresh);
    if (k === "vol") return detailVol(id, tab, isRefresh);
    if (k === "aggr") return detailAggr(id, tab, isRefresh);
    if (k === "sm") return detailSm(id, tab, isRefresh);
    if (k === "node") return detailNode(id, tab, isRefresh);
    closeSheet(false);
  }

  /* ---------- gauges: eight dials, the same on the Overview, the NetApp page and the wall ---------- */
  var SVG_NS = "http://www.w3.org/2000/svg";
  function svgEl(tag, attrs, kids) {
    var n = document.createElementNS(SVG_NS, tag);
    Object.keys(attrs || {}).forEach(function (k) { n.setAttribute(k, String(attrs[k])); });
    (kids || []).forEach(function (k) { n.appendChild(k); });
    return n;
  }
  /* one piece of a half circle; from and to are parts of 100 */
  function arcPart(cls, r, from, to) {
    from = Math.max(0, Math.min(100, from));
    to = Math.max(from, Math.min(100, to));
    return svgEl("path", {
      "class": cls, d: "M" + (60 - r) + " 60 A" + r + " " + r + " 0 0 1 " + (60 + r) + " 60", pathLength: 100,
      "stroke-dasharray": (to - from).toFixed(2) + " 300", "stroke-dashoffset": (-from).toFixed(2)
    });
  }
  /* g: {id, label, big, parts: [{sev, n}] of total or pct + warn + crit, sev, word, sub, lim, hash} */
  function gaugeDial(g) {
    var kids = [arcPart("gl-dial-trk", 44, 0, 100)];
    if (isNum(g.pct)) {
      if (isNum(g.warn) && isNum(g.crit)) {
        kids.push(arcPart("gl-dial-lim s-ok", 55, 0, g.warn - 1), arcPart("gl-dial-lim s-warn", 55, g.warn, g.crit - 1), arcPart("gl-dial-lim s-crit", 55, g.crit, 100));
      }
      kids.push(arcPart("gl-dial-val s-" + sevOf(g.sev).cls, 44, 0, g.pct));
    } else if (g.parts) {
      var used = g.parts.filter(function (p) { return p.n > 0; });
      var total = used.reduce(function (m, p) { return m + p.n; }, 0);
      /* one failed host of 200 still has to be seen: no piece is smaller than 4 of 100 */
      var small = used.filter(function (p) { return p.n / total < 0.04; });
      var bigSum = total - small.reduce(function (m, p) { return m + p.n; }, 0);
      var at = 0;
      used.forEach(function (p, i) {
        var len = small.indexOf(p) >= 0 ? 4 : (100 - 4 * small.length) * p.n / bigSum;
        kids.push(arcPart("gl-dial-val s-" + sevOf(p.sev).cls, 44, at, at + len - (i < used.length - 1 ? 1.5 : 0)));
        at += len;
      });
    }
    var txt = svgEl("text", {"class": "gl-dial-num" + (String(g.big).length > 6 ? " long" : ""), x: 60, y: 57, "text-anchor": "middle"});
    txt.textContent = g.big;
    kids.push(txt);
    return svgEl("svg", {"class": "gl-dial", viewBox: "0 0 120 64", "aria-hidden": "true", focusable: "false"}, kids);
  }
  function gaugeCard(g, still) {
    var s = sevOf(g.sev);
    var tip = g.label + ": " + g.big + (g.sub ? " · " + g.sub : "") + (g.lim ? " · " + g.lim : "") + " · " + g.word;
    var link = !still && g.hash;
    var n = el(link ? "a" : "div", "gl-gauge s-" + s.cls, [
      el("span", "gl-gauge-l", null, {text: g.label}),
      gaugeDial(g),
      el("span", "gl-gauge-w", [el("i", "gl-mark", null, {text: s.mark, "aria-hidden": "true"}), el("b", null, null, {text: g.word})]),
      el("span", "gl-gauge-s", null, {text: g.sub || ""}),
      el("span", "gl-gauge-m num", null, {text: g.lim || ""})
    ], {"data-vn-key": "gauge:" + g.id, "data-gauge": g.id, title: tip + (link ? " - open" : ""), "aria-label": tip, href: link ? g.hash : null, role: link ? null : "img"});
    if (link) n.addEventListener("click", function (ev) { ev.preventDefault(); nav(this.getAttribute("href")); });
    return n;
  }
  /* {vmware: [...], netapp: [...]}; a gauge is green only when everything behind it was read */
  function gaugeList(d) {
    var na = d.netapp || {}, health = centerHealthList(d).filter(function (c) { return inSite(c.code); });
    function unread(which) {
      return health.some(function (c) { var b = c[which] || {}; return b.present !== false && b.read === false; }) || !health.length;
    }
    var vmUnread = unread("vmware"), naUnread = unread("netapp");
    var vmTab = ST.site === "ALL" ? "#vmware" : siteHash("vmware", ST.site === "NONE" ? "" : ST.site);
    var naTab = ST.site === "ALL" ? "#netapp" : siteHash("netapp", ST.site === "NONE" ? "" : ST.site);
    function judged(sev, part) { return (sev === "ok" || sev === "maint") && (part || ST.err) ? "notread" : sev; }
    function wordOf(sev, okWord, part) {
      return sev === "ok" ? okWord : sev === "notread" && part ? (ST.err ? "Old value" : "Not all read") : sevOf(sev).word;
    }
    function nothing(id, label, what, part, hash) {
      return {id: id, label: label, big: part ? "?" : "–", sev: part ? "notread" : "none", word: part ? "Not read" : "None here", sub: part ? "no fresh data" : "no " + what, hash: hash};
    }
    function fullest(id, label, what, rows, key, kind, tab, part, winnerId) {
      var known = rows.filter(function (x) { return isNum(x[key]); });
      if (!known.length) return nothing(id, label, what, part || rows.length > 0, tab);
      part = part || known.length < rows.length || known.some(function (x) { return x.stale || x.part; });
      function rank(x) { return isNum(x.crit) && x[key] >= x.crit ? 2 : isNum(x.warn) && x[key] >= x.warn ? 1 : 0; }
      var w;
      if (winnerId !== undefined) {
        if (!winnerId) return nothing(id, label, what, part || rows.length > 0, tab);
        w = known.filter(function (x) { return x.id === winnerId; })[0];
        if (!w) return nothing(id, label, what, part || rows.length > 0, tab);
      } else {
        w = known.slice().sort(function (a, b) { return rank(b) - rank(a) || b[key] - a[key]; })[0];
      }
      var sev = judged(["ok", "warn", "crit"][rank(w)], part);
      var days = w.days_text && isNum(w.days) ? " · full in " + w.days_text : "";
      return {id: id, label: label, big: pctTxt(w[key]), pct: w[key], warn: w.warn, crit: w.crit, sev: sev, word: wordOf(sev, "Inside limits", part),
              sub: w.name + (w.stale ? " (old value)" : "") + days, lim: limLabel(w.warn, w.crit, " %"), hash: tab.split("/")[0] + "/" + kind + "/" + encodeURIComponent(w.id || w.name)};
    }
    /* parts in the order bad, worse known first; the arc and the words come from the same numbers */
    function share(id, label, what, okN, bad, notRead, okWord, part, hash, plannedWord) {
      var total = okN + notRead + bad.reduce(function (m, b) { return m + b.n; }, 0);
      if (!total) return nothing(id, label, what, part, hash);
      var worst = bad.filter(function (b) { return b.n; })[0];
      part = part || notRead > 0;
      var sev = judged(worst && worst.sev !== "maint" ? worst.sev : "ok", part);
      var said = bad.filter(function (b) { return b.n; }).map(function (b) { return b.n + " " + b.word; });
      if (notRead) said.push(notRead + " not read");
      return {id: id, label: label, big: okN + " of " + total, sev: sev, word: wordOf(sev, worst ? plannedWord : okWord, part), sub: said.join(" · "),
              parts: [{sev: ST.err ? "notread" : "ok", n: okN}].concat(bad, [{sev: "notread", n: notRead}]), hash: hash};
    }
    function count(rows, test) { return rows.filter(test).length; }

    var hosts = allHosts(d).map(function (x) { return x.host; }).filter(function (h) { return inSite(h.site); });
    var cls = ((d.vmware && d.vmware.clusters) || []).filter(function (c) { return inSite(c.site); });
    var lim = (d.vmware && d.vmware.limits) || {};
    var load = [];
    cls.forEach(function (c) {
      [["CPU", c.cpu_avg, lim.cpu, c.cpu_unread], ["memory", c.mem_avg, lim.mem, c.mem_unread]].forEach(function (m) {
        load.push({id: c.id, name: c.name + " " + m[0], load: m[1], part: m[3] > 0, warn: (m[2] || [])[0], crit: (m[2] || [])[1]});
      });
    });
    var nodes = (na.nodes || []).filter(function (n) { return inSite(n.site); });
    var disks = na.disks || {};
    var dRows = (disks.rows || []).filter(function (r) { return inSite(r.site); });
    /* a node whose disks were not read is a grey piece, not left out */
    var noDisks = Math.max(disks.unread_count || 0, count(nodes, function (n) {
      return !dRows.some(function (r) { return r.node === n.node && r.cluster === n.cluster; });
    }));
    var failed = dRows.reduce(function (m, r) { return m + (r.failed || 0); }, 0);
    var sms = (na.snapmirror || []).filter(function (s) { return !isQuiet(s) && (inSite(s.src_site) || inSite(s.dst_site)); });
    var n1Bad = count(cls, function (c) { return c.n_plus_one === false && !alone(c); });
    var n1One = count(cls, alone);
    var dk = share("disks", "NetApp disks", "NetApp nodes", count(dRows, function (r) { return r.sev === "ok"; }), [
      {sev: "crit", n: count(dRows, function (r) { return r.sev === "crit"; }), word: "need a disk"},
      {sev: "warn", n: count(dRows, function (r) { return r.sev === "warn" || r.sev === "info"; }), word: "to check"}
    ], count(dRows, function (r) { return ["ok", "warn", "crit", "info"].indexOf(r.sev) < 0; }) + noDisks, "All healthy", naUnread || disks.available === false, naTab);
    if (dRows.length) dk.sub = plural(failed, "failed disk") + " · " + plural(dRows.reduce(function (m, r) { return m + (r.spares || 0); }, 0), "spare") + (noDisks ? " · " + noDisks + " not read" : "");
    if (dk.parts) dk.lim = "nodes without a problem";
    var scope = hxStorageScope(d);
    return {
      vmware: [
        share("hosts", "Hosts up", "hosts", count(hosts, function (h) { return h.state === "ok" || h.state === "warn"; }), [
          {sev: "crit", n: count(hosts, function (h) { return h.state === "down"; }), word: "down"},
          {sev: "maint", n: count(hosts, function (h) { return h.state === "maint"; }), word: "in maintenance"}
        ], count(hosts, function (h) { return ["ok", "warn", "down", "maint"].indexOf(h.state) < 0; }), "All up", vmUnread, vmTab, "None down"),
        share("n1", "Room for a failure", "clusters", count(cls, function (c) { return c.n_plus_one === true; }), [
          {sev: "warn", n: n1Bad, word: n1Bad === 1 ? "has no spare host" : "have no spare host"},
          {sev: "maint", n: n1One, word: n1One === 1 ? "has one host only" : "have one host only"}
        ], count(cls, function (c) { return c.n_plus_one !== true && c.n_plus_one !== false; }), "All have a spare", vmUnread, vmTab, "Others have a spare"),
        fullest("load", "Busiest cluster", "clusters", load, "load", "cluster", vmTab, vmUnread),
        fullest("ds", "Fullest datastore", "datastores", hxCountedRows(d.datastores, scope, "ds"), "used_pct", "ds", vmTab, vmUnread, scope ? scope.fullest.ds : undefined)
      ],
      netapp: [
        fullest("aggr", "Fullest aggregate", "aggregates", hxCountedRows(na.aggregates, scope, "aggr"), "pct", "aggr", naTab, naUnread, scope ? scope.fullest.aggr : undefined),
        dk,
        share("takeover", "Takeover ready", "NetApp nodes", count(nodes, function (n) { return n.takeover_ok === true; }), [
          {sev: "warn", n: count(nodes, function (n) { return n.takeover_ok === false; }), word: "switched off"}
        ], count(nodes, function (n) { return n.takeover_ok !== true && n.takeover_ok !== false; }), "All ready", naUnread, naTab),
        share("copies", "Copies on time", "copies between centers", count(sms, function (s) { return s.sev === "ok"; }), [
          {sev: "crit", n: count(sms, function (s) { return s.sev === "crit"; }), word: "broken or far behind"},
          {sev: "warn", n: count(sms, function (s) { return s.sev === "warn" || s.sev === "info"; }), word: "late"}
        ], count(sms, function (s) { return ["ok", "warn", "crit", "info"].indexOf(s.sev) < 0; }), "All on time", naUnread, naTab)
      ]
    };
  }
  function validReportLinks(list) {
    if (!Array.isArray(list)) return [];
    var out = [];
    for (var i = 0; i < list.length; i++) {
      var it = list[i];
      if (!it || typeof it !== "object") continue;
      if (it.key !== "vmware" && it.key !== "netapp") continue;
      var lbl = String(it.label || "").trim();
      var href = safeHref(it.href, "");
      if (!lbl || !href || href.indexOf(BASE + "reports/") !== 0) continue;
      out.push({
        key: it.key,
        label: lbl,
        href: href,
        area: String(it.area || ""),
        area_name: String(it.area_name || "")
      });
    }
    return out;
  }
  function activeReportLinks() {
    if (ST.data && ST.data.me && Array.isArray(ST.data.me.report_links)) {
      return validReportLinks(ST.data.me.report_links);
    }
    return REPORT_LINKS_INIT;
  }
  function reportLinkEl(item, cls) {
    return el("a", cls || "gl-btn sm gl-report-link", [
      el("span", null, null, {text: item.label}),
      el("i", "gl-ext", "\u2197", {"aria-hidden": "true"})
    ], {
      href: item.href,
      "data-report-area": item.area || "",
      "data-report-key": item.key,
      title: "Opens Reports at " + (item.area_name || item.label)
    });
  }
  function renderReportLinks() {
    if (!UI.reportLinks) return;
    var links = activeReportLinks();
    clear(UI.reportLinks);
    if (!links.length) {
      UI.reportLinks.hidden = true;
      return;
    }
    UI.reportLinks.appendChild(el("span", "gl-lbl", "Reports"));
    links.forEach(function (it) {
      UI.reportLinks.appendChild(reportLinkEl(it, "gl-btn sm gl-report-link"));
    });
    UI.reportLinks.hidden = false;
  }
  function gaugeStrip(d, opts) {
    opts = opts || {};
    var g = gaugeList(d);
    var rlinks = (!opts.still && !WALL) ? activeReportLinks() : [];
    var w = el("section", "gl-gauges" + (opts.still ? " still" : ""), null, {"aria-label": "Gauges", "data-vn-key": "gauges"});
    [["vmware", "VMware"], ["netapp", "NetApp"]].forEach(function (x) {
      if (opts.only && opts.only !== x[0]) return;
      var row = el("div", "gl-gauge-row");
      g[x[0]].forEach(function (one) { row.appendChild(gaugeCard(one, opts.still)); });
      var match = null;
      for (var i = 0; i < rlinks.length; i++) {
        if (rlinks[i].key === x[0]) { match = rlinks[i]; break; }
      }
      var headNode = match
        ? el("div", "gl-gauge-head", [el("h2", "gl-gauge-h", x[1]), reportLinkEl(match, "gl-btn xs gl-report-link")])
        : el("h2", "gl-gauge-h", x[1]);
      w.appendChild(el("div", "gl-gauge-grp", [headNode, row]));
    });
    return w;
  }

  /* ---------- 1.194.0: team-shared pins (aggregates, volumes, datastores) ----------
     Backed by GET/POST /portal/api/ops/pins (ops-pins.json on the portal data volume).
     One pin = {kind: aggr|vol|ds, id, name, site, cluster, by, at, last?}; array order is the team's order. */
  var PIN_MAX = 40;
  var PIN_WORD = {aggr: "Aggregate", vol: "Volume", ds: "Datastore"};
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  var TICK = {};
  var dragKey = "";
  var undoBox = null, undoTimer = 0;

  function pinKey(kind, id) { return kind + "|" + id; }
  function pinRef(key) {
    var i = key.indexOf("|");
    return {kind: key.slice(0, i), id: key.slice(i + 1)};
  }
  function pinList() { return Array.isArray(ST.pins) ? ST.pins : []; }
  function pinFind(key) {
    var list = pinList();
    for (var i = 0; i < list.length; i++) {
      if (pinKey(list[i].kind, list[i].id) === key) return list[i];
    }
    return null;
  }
  function pinHas(kind, id) { return !!pinFind(pinKey(kind, id)); }
  function canPin() {
    return !WALL && !!(PINS_SRC && ST.data && ST.data.me && ST.data.me.can_pin && !ST.pinsError);
  }
  function pinContact() {
    return (ST.data && ST.data.me && ST.data.me.access_contact) || "your portal administrator";
  }
  function byId(list, id) {
    for (var i = 0; i < (list || []).length; i++) {
      if (list[i].id === id) return list[i];
    }
    return null;
  }
  function findVolId(id) { return byId(ST.data && ST.data.netapp && ST.data.netapp.volumes, id); }
  function findAggrId(id) { return byId(ST.data && ST.data.netapp && ST.data.netapp.aggregates, id); }
  function findDsId(id) { return byId(ST.data && ST.data.datastores, id); }
  function pinObj(kind, id) {
    return kind === "vol" ? findVolId(id) : kind === "aggr" ? findAggrId(id) : findDsId(id);
  }
  function applyPinsReply(doc) {
    if (Array.isArray(doc.pins)) ST.pins = doc.pins;
    if (typeof doc.revision === "number") ST.pinsRev = doc.revision;
    ST.pinsError = "";
    if (ST.data) {
      ST.data.pins = ST.pins;
      ST.data.pins_revision = ST.pinsRev;
      ST.data.pins_error = ST.pinsError;
    }
  }
  function pinPost(payload, onOk, onErr) {
    if (!PINS_SRC) return;
    var body = Object.assign({revision: ST.pinsRev}, payload);
    fetch(PINS_SRC, {
      method: "POST",
      credentials: "same-origin",
      headers: {"Content-Type": "application/json", "X-Portal-Token": csrfToken()},
      body: JSON.stringify(body)
    })
      .then(function (r) {
        return readResponseJson(r).then(function (doc) { return {status: r.status, ok: r.ok, doc: doc || {}}; });
      })
      .then(function (res) {
        if (res.ok) {
          applyPinsReply(res.doc);
          ST.etag = "";
          renderAll(false);
          if (typeof onOk === "function") onOk(res.doc);
          return;
        }
        if (res.status === 409 && res.doc.conflict && Array.isArray(res.doc.pins)) {
          applyPinsReply(res.doc);
          ST.etag = "";
          renderAll(false);
          var cMsg = res.doc.error || "Pins changed since this page loaded - showing the current list.";
          if (typeof onErr === "function") onErr(res.status, cMsg, res.doc);
          else toast(cMsg);
          return;
        }
        if (res.status === 503 && res.doc.code === "SA-OPS-06") {
          ST.pinsError = res.doc.error || "SA-OPS-06: Pinned items file could not be read.";
          renderAll(false);
        }
        var eMsg = res.doc.error || "Could not save pins.";
        if (typeof onErr === "function") onErr(res.status, eMsg, res.doc);
        else toast(eMsg);
      })
      .catch(function (err) {
        var nMsg = "Could not save pins (" + String((err && err.message) || err) + ")";
        if (typeof onErr === "function") onErr(0, nMsg, {});
        else toast(nMsg);
      });
  }
  function pinUndo(undoId) {
    if (!undoId) return;
    pinPost({op: "restore", undo_id: undoId});
  }
  function pinAdd(keys, onDone) {
    if (!canPin()) return 0;
    var list = pinList(), have = Object.create(null), items = [], firstObj = null;
    list.forEach(function (p) { have[pinKey(p.kind, p.id)] = 1; });
    keys.forEach(function (k) {
      if (have[k]) return;
      have[k] = 1;
      var ref = pinRef(k);
      var o = pinObj(ref.kind, ref.id);
      if (o) {
        if (!firstObj) firstObj = o;
        items.push(ref);
      }
    });
    var room = Math.max(0, PIN_MAX - list.length);
    if (items.length > room) {
      toast("The overview holds " + PIN_MAX + " pins. Unpin some first (" + room + " free).");
      return 0;
    }
    if (!items.length) return 0;
    pinPost({op: "add", items: items}, function (doc) {
      var n = doc.added || items.length;
      var msg = n === 1 && firstObj ? "Pinned for the team: " + firstObj.name : n + " pinned for the team";
      if (doc.undo_id) toastUndo(msg, function () { pinUndo(doc.undo_id); });
      else toast(msg);
      if (typeof onDone === "function") onDone();
    });
    return items.length;
  }
  function pinRemove(keys) {
    if (!canPin()) return;
    var gone = pinList().filter(function (p) { return keys.indexOf(pinKey(p.kind, p.id)) >= 0; });
    if (!gone.length) return;
    var items = gone.map(function (p) { return {kind: p.kind, id: p.id}; });
    pinPost({op: "remove", items: items}, function (doc) {
      var n = doc.removed || gone.length;
      var msg = n === 1 ? "Unpinned for the team: " + gone[0].name : n + " unpinned for the team";
      if (doc.undo_id) toastUndo(msg, function () { pinUndo(doc.undo_id); });
      else toast(msg);
    });
  }
  function pinPlace(key, target, after) {
    if (!canPin() || key === target) return;
    pinPost({op: "move", item: pinRef(key), target: pinRef(target), after: !!after});
  }
  function clusterRead(kind, name) {
    var d = ST.data;
    if (!d || !d.read || !Array.isArray(d.read.not_read)) return false;
    var target = String(name || "").toLowerCase();
    if (!target) return false;
    function matchesVC(full) { return full === target; }      // the full name: two vCenters may share a first label
    var read = false;
    if (kind === "ds") {
      var vcs = d.vcenters || [];
      for (var i = 0; i < vcs.length; i++) {
        var vc = vcs[i];
        if (matchesVC(String(vc.name || vc.short || "").toLowerCase())) {
          if (!vc.up || vc.state !== "ok" || vc.fresh !== "ok") return false;
          read = true;
        }
      }
    } else if (d.netapp && d.netapp.db_old && d.netapp.source !== "live") {
      return false;
    } else {
      var na = d.netapp || {};
      read = (d.feeds || []).some(function (f) {
        if (f.state !== "ok" || f.fresh !== "ok" || f.read === false || !isNum(f.age_s) || f.age_s < 0) return false;
        if (f.kind === "ontap_db" && na.source === "report_db") {
          return (na.aggregates || []).concat(na.volumes || []).some(function (o) {
            return !o.stale && String(o.cluster || "").toLowerCase() === target;
          });
        }
        return f.kind === "ontap" && String(f.cluster || (f.name || "").replace(/^ONTAP /i, "")).toLowerCase() === target;
      });
    }
    var notRead = d.read.not_read;
    for (var j = 0; j < notRead.length; j++) {
      var fn = String((notRead[j] && notRead[j].name) || "").toLowerCase();
      if (!fn) continue;
      if (kind !== "ds" && d.netapp && d.netapp.source === "report_db" && fn === "ontap db") return false;
      if (kind === "ds" ? matchesVC(fn.replace(/^vcenter /, "")) : fn === "ontap " + target || fn === target) return false;
    }
    return read;
  }
  function dayText(at) {
    var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(at || ""));
    return m ? Number(m[3]) + " " + MONTHS[Number(m[2]) - 1] : "date unknown";
  }
  function pinWho(p) {
    var s = String(p.at || "");
    return "Pinned by " + (p.by || "someone") + ", " + dayText(s) + (s.length >= 16 ? " " + s.slice(11, 16) : "");
  }
  function goneText(kind) {
    return kind === "ds" ? "No longer in vCenter" : "No longer on the NetApp";
  }
  /* Everything a pin row draws; a pin never vanishes by itself. */
  function pinView(p) {
    var o = pinObj(p.kind, p.id), na = (ST.data && ST.data.netapp) || {};
    var v = {
      key: pinKey(p.kind, p.id), pin: p, kind: p.kind, kindWord: PIN_WORD[p.kind] || p.kind,
      name: p.name, site: p.site || "", cluster: p.cluster || "", obj: o,
      hash: "#" + (p.kind === "ds" ? "vmware/ds/" : "netapp/" + p.kind + "/") + encodeURIComponent(p.id),
      sub: p.kind === "vol" && o ? o.aggr : "", pct: null, warn: null, crit: null,
      free: "\u2014", size: "", days: "\u2014", daysLow: false, state: "ok", sev: "ok", word: "OK", note: ""
    };
    if (p.kind === "ds" && !/^\d+\.\d+\.\d+\.\d+$/.test(v.cluster) && v.cluster.indexOf(":") < 0) v.cluster = v.cluster.split(".")[0];
    if (!o) {
      var read = clusterRead(p.kind, p.cluster);
      v.state = read ? "gone" : "notread";
      v.sev = "notread";
      v.word = read ? "Not found" : "Not read";
      v.note = (read ? goneText(p.kind) : "Not read") +
        (p.last ? " \u00B7 last seen " + dayText(p.last.at) + (isNum(p.last.pct) ? ", " + pctTxt(p.last.pct) + " used" : "") : "");
      return v;
    }
    v.pct = p.kind === "ds" ? o.used_pct : o.pct;
    v.warn = isNum(o.warn) ? o.warn : p.kind === "vol" ? na.vol_warn : na.aggr_warn;
    v.crit = isNum(o.crit) ? o.crit : p.kind === "vol" ? na.vol_crit : na.aggr_crit;
    v.free = o.free_text || "\u2014";
    v.size = o.size_text || "";
    v.days = o.days_text || "\u2014";
    v.daysLow = isNum(o.days) && o.days <= 30;
    if (o.stale) {
      v.state = "notread";
      v.sev = "notread";
      v.word = "Not read";
      var wasPct = isNum(v.pct) ? pctTxt(v.pct) + " used" : (p.last && isNum(p.last.pct) ? pctTxt(p.last.pct) + " used" : "unknown");
      v.note = (o.stale_label || (p.last ? "last seen " + dayText(p.last.at) : "last read unknown")) + " \u00B7 was " + wasPct;
    } else if (p.kind === "ds" && o.accessible === false) {
      v.sev = "crit";
      v.word = "Unreachable";
    } else {
      v.sev = o.sev === "unknown" ? "notread" : (o.sev || "notread");
      v.word = sevOf(v.sev).word;
      if (v.sev === "notread") v.state = "notread";
    }
    v.quiet = isQuiet(o);
    return v;
  }
  function pinViews() { return pinList().map(pinView).filter(function (v) { return inSite(v.site); }); }
  function pinCounts(vs) {
    var n = {crit: 0, warn: 0, notread: 0, gone: 0, ok: 0, ignored: 0};
    vs.forEach(function (v) { n[v.quiet ? "ignored" : v.state === "gone" ? "gone" : v.sev] += 1; });
    return n;
  }
  function pinCountsText(vs) {
    var n = pinCounts(vs);
    return [n.crit ? n.crit + " critical" : "", n.warn ? plural(n.warn, "warning") : "",
      n.notread ? n.notread + " not read" : "", n.gone ? n.gone + " not found" : "",
      n.ok ? n.ok + " OK" : "",
      n.ignored ? n.ignored + " ignored, not counted" : ""].filter(Boolean).join(" \u00B7 ");
  }
  function pinBar(v, opts) {
    opts = opts || {};
    if (v.state === "gone") return el("span", "vp-note", null, {text: v.note, title: v.note});
    return bar(v.pct, v.warn, v.crit, {
      label: v.kindWord + " " + v.name,
      sev: v.sev === "notread" ? "notread" : null,
      extra: v.state === "notread" ? v.note : v.free + " free of " + v.size,
      cls: opts.cls || ""
    });
  }
  function pinIcon() {
    return svgEl("svg", {"class": "vp-ic", viewBox: "0 0 16 16", width: 13, height: 13, "aria-hidden": "true"},
      [svgEl("path", {d: "M5 1.5h6M6 1.5v4.6L3.8 9h8.4L10 6.1V1.5M8 9v5.5"})]);
  }
  function objPinBtn(kind, obj, opts) {
    opts = opts || {};
    var p = pinFind(pinKey(kind, obj.id)), on = !!p;
    if (!canPin()) {
      return on ? el("span", "vp-pinned-ro", [pinIcon(), "Pinned"], {title: pinWho(p)}) : (opts.quiet ? null : el("span", "gl-muted", ""));
    }
    return el("button", "gl-btn sm vp-pin" + (on ? " on" : ""), [pinIcon(), el("span", null, null, {text: on ? "Pinned" : "Pin"})], {
      type: "button", "data-pin": pinKey(kind, obj.id), "aria-pressed": on ? "true" : "false",
      "data-vn-key": "pb:" + pinKey(kind, obj.id),
      title: on ? pinWho(p) + ". Click to unpin for the team" : "Pin " + obj.name + " to the overview for the whole team"
    });
  }
  function unpinBtn(v, text) {
    if (!canPin()) return null;
    return el("button", "gl-btn sm vp-unpin", [text || "Unpin"], {
      type: "button", "data-unpin": v.key,
      title: pinWho(v.pin) + ". Unpin " + v.name + " for the team",
      "aria-label": "Unpin " + v.name
    });
  }
  function moveBtns(v) {
    if (!canPin()) return null;
    return el("span", "vp-move", [
      el("button", "vp-mv", "\u25B2", {type: "button", "data-pin-up": v.key, title: "Move up", "aria-label": "Move " + v.name + " up"}),
      el("button", "vp-mv", "\u25BC", {type: "button", "data-pin-down": v.key, title: "Move down", "aria-label": "Move " + v.name + " down"})
    ]);
  }
  function dragGrip() {
    return canPin() ? el("span", "vp-grip", "\u2807", {title: "Drag to change the order", "aria-hidden": "true"}) : null;
  }
  function pinLine(kind, obj) {
    var p = pinFind(pinKey(kind, obj.id));
    if (!p && !canPin()) return null;
    return el("div", "vp-line" + (p ? " on" : ""), [
      objPinBtn(kind, obj, {quiet: true}),
      el("span", "gl-muted", null, {
        text: p ? pinWho(p) + " \u00B7 on the team's overview and the TV view" : "Shows it on the team's overview and the TV view"
      })
    ], {"data-vn-key": "pinline"});
  }
  function goneDetail(kind, id, tab, isRefresh) {
    var p = pinFind(pinKey(kind, id));
    if (!p) return false;
    var v = pinView(p);
    openSheet({
      eyebrow: v.kindWord + " \u00B7 " + (p.site || "no center"), title: p.name,
      sev: "notread", sevText: v.word, sub: v.cluster, crumbs: crumbsFor(tab, p.name), isRefresh: isRefresh,
      body: [
        el("p", "gl-notread-note", null, {text: v.note}),
        el("div", "vp-line on", [unpinBtn(v), el("span", "gl-muted", null, {text: pinWho(p)})]),
        el("p", null, v.state === "gone" ?
          "The cluster was read and this name is not on it any more: deleted, renamed or moved. The pin stays until someone removes it." :
          "The cluster was not read, so its state is unknown.")
      ]
    });
    return true;
  }

  /* ---------- ticks: pin, hide or ignore several ---------- */
  function canTick() { return canPin() || canHide(); }
  function tickBox(kind, obj) {
    if (!canTick()) return null;
    var k = pinKey(kind, obj.id);
    return el("label", "vp-tick", [el("input", null, null, {type: "checkbox", "data-tick": k, checked: !!TICK[k], "aria-label": "Tick " + obj.name})], {
      title: canPin() && canHide() ? "Tick to pin, hide or ignore several at once" : canHide() ? "Tick to hide or ignore several at once" : "Tick to pin several at once"
    });
  }
  function tickAllBox(keys, what) {
    if (!canTick() || !keys.length) return null;
    return el("label", "vp-tick", [el("input", null, null, {type: "checkbox", "data-tick-all": JSON.stringify(keys), checked: keys.every(function (k) { return TICK[k]; }), "aria-label": "Tick " + what})], {title: "Tick " + what});
  }
  function tickedKeys() { return Object.keys(TICK).filter(function (k) { return TICK[k]; }); }
  function tickBar() {
    var ks = tickedKeys();
    if (!canTick() || !ks.length) return null;
    var fresh = ks.filter(function (k) { return !pinFind(k); });
    var overHide = ks.length > HX_MAX_BATCH;
    return el("div", "vp-tickbar", [
      el("b", "num", null, {text: ks.length + " ticked"}),
      canPin() && fresh.length < ks.length && fresh.length ? el("span", "gl-muted", null, {text: (ks.length - fresh.length) + " already pinned"}) : null,
      !canPin() ? null : fresh.length ? el("button", "gl-btn vp-go", [pinIcon(), el("span", null, null, {text: "Pin " + fresh.length + " to overview"})], {type: "button", "data-pin-ticked": "1"}) :
        el("button", "gl-btn", null, {type: "button", "data-unpin-ticked": "1", text: "Unpin " + ks.length}),
      canHide() ? el("button", "gl-btn hx-tickbtn", [hxIcon("hide"), el("span", null, "Hide or ignore " + ks.length), el("span", "hx-car", "\u25BE", {"aria-hidden": "true"})], {
        type: "button", "data-hx-ticked": "1", disabled: overHide,
        title: overHide ? (HX_MAX_BATCH + " at most at once") : "One reason, end date and critical switch for all ticked objects"
      }) : null,
      canHide() && overHide ? el("span", "attn-limit", HX_MAX_BATCH + " at most at once") : null,
      el("button", "gl-btn", null, {type: "button", "data-tick-clear": "1", text: "Clear ticks"})
    ], {role: "status", "data-vn-key": "tickbar"});
  }

  /* ---------- volume list: one filter state, kept in the address (#netapp/list/state=warn&site=SITEA) ---------- */
  var VF = {q: "", site: "", aggr: "", svm: "", state: "", capacity: ""};
  var VF_STATES = [["", "Any state"], ["over", "At or over a limit"], ["crit", "Critical"], ["warn", "Warning"], ["ok", "OK"], ["notread", "Not read"], ["pinned", "Pinned"]];
  function vfRead(s) {
    Object.keys(VF).forEach(function (k) { VF[k] = ""; });
    new URLSearchParams(s || "").forEach(function (v, k) { if (k in VF) VF[k] = v; });
  }
  function vfHash(o) {
    var u = new URLSearchParams();
    Object.keys(VF).forEach(function (k) { var v = o ? o[k] : VF[k]; if (v) u.set(k, v); });
    var s = u.toString();
    return "#netapp" + (s ? "/list/" + encodeURIComponent(s) : "");
  }
  function vfActive() { return Object.keys(VF).some(function (k) { return VF[k]; }); }
  function vfApply() {
    history.replaceState(history.state || {gl: 1, depth: 0}, "", vfHash());
    renderPane("netapp");
  }
  function vfSet(k, v) {
    VF[k] = v;
    if (k === "site") { VF.aggr = ""; VF.svm = ""; }
    if (k === "state") VF.capacity = "";
    vfApply();
  }
  function objState(o) { return o.stale ? "notread" : o.sev === "unknown" ? "notread" : o.sev; }
  function volWarnIds() {
    var m = Object.create(null);
    volWarnCauses().forEach(function (c) { m[c.obj_id] = 1; });
    return m;
  }
  function stateMatch(kind, o, warnIds) {
    if (VF.state === "ignored") return isQuiet(o);
    if (VF.capacity) return kind === "vol" && !!(warnIds || volWarnIds())[o.id];
    var s = objState(o);
    if (VF.state && ["over", "crit", "warn", "notread"].indexOf(VF.state) >= 0 && isQuiet(o)) return false;
    return !VF.state || (VF.state === "over" ? vpOverLimit(o, kind) : VF.state === "pinned" ? pinHas(kind, o.id) : s === VF.state);
  }
  function volMatch(v, warnIds) {
    if (!inSite(v.site) || (VF.site && v.site !== VF.site) || (VF.aggr && v.aggr_id !== VF.aggr) || (VF.svm && v.svm !== VF.svm)) return false;
    if (VF.q && (v.name + " " + v.svm + " " + v.aggr + " " + v.cluster + " " + (v.ds_names || []).join(" ")).toLowerCase().indexOf(VF.q.toLowerCase().trim()) < 0) return false;
    return stateMatch("vol", v, warnIds);
  }
  var ST_RANK = {crit: 0, warn: 1, notread: 2, ok: 3};
  function worstFirst(a, b) {
    return (ST_RANK[objState(a)] - ST_RANK[objState(b)]) || ((isNum(b.pct) ? b.pct : -1) - (isNum(a.pct) ? a.pct : -1));
  }
  function volsShown() {
    var warnIds = VF.capacity ? volWarnIds() : null;
    return ((ST.data.netapp || {}).volumes || []).filter(function (v) { return volMatch(v, warnIds); }).sort(worstFirst);
  }
  function aggrGroups() {
    var na = ST.data.netapp || {}, by = Object.create(null), shown = Object.create(null);
    (na.volumes || []).forEach(function (v) { (by[v.aggr_id] = by[v.aggr_id] || []).push(v); });
    volsShown().forEach(function (v) { (shown[v.aggr_id] = shown[v.aggr_id] || []).push(v); });
    var narrow = !!(VF.q || VF.svm || VF.state);
    return (na.aggregates || []).filter(function (a) {
      return inSite(a.site) && (!VF.site || a.site === VF.site) && (!VF.aggr || a.id === VF.aggr) &&
        (!narrow || (shown[a.id] || []).length || (VF.state && !VF.q && !VF.svm && stateMatch("aggr", a)));
    }).sort(worstFirst).map(function (a) { return {aggr: a, all: by[a.id] || [], shown: shown[a.id] || []}; });
  }
  function overCount(vs) {
    var n = {crit: 0, warn: 0, notread: 0, ok: 0};
    vs.forEach(function (v) { n[objState(v)] += 1; });
    return n;
  }
  function vfSelect(k, label, opts) {
    var s = el("select", "vp-sel" + (VF[k] ? " on" : ""), opts.map(function (o) {
      return el("option", null, null, {value: o[0], text: o[1], selected: o[0] === VF[k]});
    }), {"data-vf": k, "aria-label": label, "data-vn-key": "vf:" + k + ":" + opts.length});
    s.value = VF[k];
    s.setAttribute("value", VF[k]);
    return s;
  }
  function filterBar() {
    var na = ST.data.netapp || {};
    function uniq(rows, f) { var m = Object.create(null); rows.forEach(function (r) { m[f(r)] = 1; }); return Object.keys(m).sort(); }
    var vs = (na.volumes || []).filter(function (v) { return inSite(v.site) && (!VF.site || v.site === VF.site); });
    var ags = (na.aggregates || []).filter(function (a) { return inSite(a.site) && (!VF.site || a.site === VF.site); }).sort(function (a, b) { return a.name.localeCompare(b.name); });
    return el("div", "vp-filters", [
      el("input", "vp-q", null, {type: "search", placeholder: "Search volume, SVM, aggregate, datastore", "aria-label": "Search volumes", "data-vf": "q", value: VF.q, id: "vp-q", autocomplete: "off", "data-vn-key": "vf:q"}),
      vfSelect("site", "Center", [["", "All centers"]].concat(uniq((na.volumes || []).filter(function (v) { return inSite(v.site); }), function (v) { return v.site; }).map(function (c) { return [c, c]; }))),
      vfSelect("aggr", "Aggregate", [["", "All aggregates"]].concat(ags.map(function (a) { return [a.id, a.name]; }))),
      vfSelect("svm", "SVM", [["", "All SVMs"]].concat(uniq(vs, function (v) { return v.svm; }).map(function (c) { return [c, c]; }))),
      vfSelect("state", "State", hasHide() ? VF_STATES.concat([["ignored", "Ignored (grey)"]]) : VF_STATES),
      vfActive() ? el("button", "gl-btn sm", "Clear filters", {type: "button", "data-vf-clear": "1"}) : null
    ], {"data-vn-key": "vf:bar", role: "search"});
  }
  function stateChips() {
    var n = {over: 0, crit: 0, warn: 0, notread: 0, pinned: 0, ignored: 0};
    ((ST.data.netapp || {}).volumes || []).forEach(function (v) {
      if (!inSite(v.site) || (VF.site && v.site !== VF.site)) return;
      if (pinHas("vol", v.id)) n.pinned += 1;
      if (isQuiet(v)) { n.ignored += 1; return; }
      var s = objState(v);
      if (s in n) n[s] += 1;
      if (s === "crit" || s === "warn") n.over += 1;
    });
    var list = [["crit", "Critical"], ["warn", "Warning"], ["notread", "Not read"], ["pinned", "Pinned"]].map(function (x) {
      var on = VF.state === x[0];
      return el("button", "vp-chip s-" + x[0] + (on ? " on" : ""), [
        x[0] === "pinned" ? pinIcon() : el("i", "gl-mark", null, {text: sevOf(x[0]).mark, "aria-hidden": "true"}),
        el("span", null, null, {text: x[1]}),
        el("b", "num", null, {text: String(n[x[0]])})
      ], {
        type: "button", "data-vf-set": "state:" + (on ? "" : x[0]), "aria-pressed": on ? "true" : "false",
        "data-vn-key": "vfc:" + x[0], title: on ? "Show every state again" : "Show only these volumes"
      });
    });
    if (hasHide()) {
      var hxN = hxCounts();
      var onIgn = VF.state === "ignored";
      if (n.ignored || onIgn) {
        list.push(el("button", "vp-chip hx-c" + (onIgn ? " on" : ""), [
          hxIcon("ignore"),
          el("span", null, "Ignored"),
          el("b", "num", String(n.ignored))
        ], {
          type: "button", "data-vf-set": "state:" + (onIgn ? "" : "ignored"), "aria-pressed": onIgn ? "true" : "false",
          "data-vn-key": "vfc:ignored", title: "Show only the ignored volumes of this list (grey, not counted)"
        }));
      }
      var hidN = hxN.hidden;
      list.push(el("button", "vp-chip hx-c", [
        hxIcon("hide"),
        el("span", null, "Hidden"),
        el("b", "num", String(hidN)),
        el("span", "gl-chev", "\u203A", {"aria-hidden": "true"})
      ], {
        type: "button", "data-hx-sheet": "objects", "data-vn-key": "vfc:hidden",
        title: "Open the Hidden and ignored sheet"
      }));
    }
    return el("div", "vp-chips", list, {"data-vn-key": "vf:chips"});
  }
  function foldOpen(key, def) { return ST.folds[key] === undefined ? !!def : !!ST.folds[key]; }

  /* ---------- overview: volume warnings as one row, critical volumes fold after five ---------- */
  function isVolCause(c) { return c.kind === "capacity" && c.obj_kind === "vol"; }
  function isRolledVolWarn(c) {
    if (!c || c.ack || (c.hide_target && c.hide_target.kind === "snap")) return false;
    if (c.pri !== "P2" || !isVolCause(c)) return false;
    var v = findVolId(c.obj_id);
    if (!v || v.stale || isQuiet(v)) return false;
    var limit = isNum(v.warn) ? v.warn : (ST.data && ST.data.netapp && ST.data.netapp.vol_warn);
    return isNum(v.pct) && isNum(limit) && v.pct >= limit;
  }
  function volPct(c) { var v = findVolId(c.obj_id); return v && isNum(v.pct) ? v.pct : 0; }
  function volWarnCauses(all) {
    var list = all || ((ST.data && ST.data.causes) || []).filter(function (c) { return inSite(c.site); });
    var seen = Object.create(null);
    return list.filter(function (c) {
      if (!isRolledVolWarn(c) || seen[c.obj_id]) return false;
      seen[c.obj_id] = 1;
      return true;
    }).sort(function (a, b) {
      return volPct(b) - volPct(a) || String(a.obj_name || "").localeCompare(String(b.obj_name || ""));
    });
  }
  function volWarnRow(all, ix) {
    var members = volWarnCauses(all);
    if (!members.length) return null;
    var per = Object.create(null);
    members.forEach(function (c) {
      var v = findVolId(c.obj_id);
      var s = (v && v.site) || c.site || "No center";
      per[s] = (per[s] || 0) + 1;
    });
    var siteKeys = Object.keys(per).sort();
    var siteSummary = siteKeys.length > 1 ? siteKeys.map(function (k) { return k + " " + per[k]; }).join(" \u00B7 ") : "";
    var hash = vfHash({state: "warn", capacity: "1", site: ST.site === "ALL" || ST.site === "NONE" ? "" : ST.site});
    var title = plural(members.length, "volume") + " at or over " + (members.length === 1 ? "its" : "their") + " warn limit";
    var g = {
      group: true,
      key: "volwarn",
      title: title,
      meta: {title: title},
      members: members,
      worst: members[0],
      pri: "P2",
      worstDetail: volPct(members[0]) ? pctTxt(volPct(members[0])) : "",
      extraCls: "vp-roll",
      dataGo: hash,
      siteSummary: siteSummary
    };
    return attnGroupCard(g, ix || attnIndex(all || ((ST.data && ST.data.causes) || [])));
  }

  /* ---------- TV view: up to 8 pins, worst first, rest counted ---------- */
  function wallPins(max) {
    var vs = pinViews();
    if (!vs.length) return null;
    max = max || 8;
    var show = vs;
    if (vs.length > max) {
      var rank = {crit: 0, warn: 1, notread: 2, ok: 3, ignored: 4};
      show = vs.map(function (v, i) { return [v.quiet ? 4 : (rank[v.sev] === undefined ? 3 : rank[v.sev]), i, v]; })
        .sort(function (a, b) { return a[0] - b[0] || a[1] - b[1]; })
        .slice(0, max).map(function (x) { return x[2]; });
    }
    var rest = vs.filter(function (v) { return show.indexOf(v) < 0; });
    return el("section", "vp-wall", [
      el("div", "vp-wall-h", [el("h2", null, "Pinned"), el("span", "num", null, {text: rest.length ? show.length + " of " + vs.length + " \u00B7 more on the page: " + pinCountsText(rest) : pinCountsText(vs)})]),
      el("div", "vp-wall-grid", show.map(function (v) {
        var tileCls = v.quiet ? "hx-quiet" : ("s-" + sevOf(v.sev).cls);
        return el("div", "vp-wall-pin " + tileCls, [
          el("div", "vp-wall-n", null, {text: v.name, title: v.name}),
          v.state === "gone" ? el("div", "vp-note", null, {text: goneText(v.kind)}) : pinBar(v),
          el("div", "vp-wall-m num", [
            v.quiet ? el("b", "hx-ign-lbl", "Ignored, not counted") :
              el("b", "s-" + sevOf(v.sev).cls, [el("i", "gl-mark", null, {text: sevOf(v.sev).mark, "aria-hidden": "true"}), " " + v.word]),
            !v.quiet && v.state === "ok" ? el("span", null, null, {text: v.free + " free"}) : null,
            el("span", null, null, {text: v.site})
          ])
        ], {"data-vn-key": "wp:" + v.key + (v.quiet ? ":q" : "")});
      }))
    ], {"data-vn-key": "wall:pins", "aria-label": "Pinned"});
  }

  /* ---------- toast with Undo (6 s) ---------- */
  function toastUndo(msg, fn) {
    if (!undoBox) {
      undoBox = el("div", "vp-undo", null, {role: "status", "aria-live": "polite", hidden: true});
      document.body.appendChild(undoBox);
    }
    clear(undoBox);
    var b = el("button", "gl-btn sm", "Undo", {type: "button"});
    b.addEventListener("click", function () { undoBox.hidden = true; fn(); });
    add(undoBox, [el("span", null, null, {text: msg}), b]);
    undoBox.hidden = false;
    clearTimeout(undoTimer);
    undoTimer = setTimeout(function () { undoBox.hidden = true; }, 6000);
  }

  /* ---------- delegated listeners (survive live refresh) ---------- */
  function neighbour(key, dir) {
    var it = ROOT.querySelector('[data-pin-item="' + CSS.escape(key) + '"]');
    var box = it && it.closest("[data-pin-list]");
    if (!box) return null;
    var all = Array.prototype.slice.call(box.querySelectorAll("[data-pin-item]"));
    var n = all[all.indexOf(it) + dir];
    return n ? n.getAttribute("data-pin-item") : null;
  }
  document.addEventListener("click", function (ev) {
    var t = ev.target && ev.target.closest ? ev.target.closest("[data-pin],[data-unpin],[data-pin-up],[data-pin-down],[data-pin-ticked],[data-unpin-ticked],[data-tick-clear],[data-vf-set],[data-vf-clear],[data-fold-tog],[data-go]") : null;
    if (!t) return;
    function at(n) { return t.getAttribute("data-" + n); }
    if (t.hasAttribute("data-pin")) {
      ev.preventDefault();
      if (pinFind(at("pin"))) pinRemove([at("pin")]);
      else pinAdd([at("pin")]);
    } else if (t.hasAttribute("data-unpin")) {
      ev.preventDefault();
      pinRemove([at("unpin")]);
    } else if (t.hasAttribute("data-pin-up") || t.hasAttribute("data-pin-down")) {
      var up = t.hasAttribute("data-pin-up"), k = at(up ? "pin-up" : "pin-down"), n = neighbour(k, up ? -1 : 1);
      if (n) {
        pinPlace(k, n, !up);
        var again = ROOT.querySelector((up ? '[data-pin-up="' : '[data-pin-down="') + CSS.escape(k) + '"]');
        if (again) again.focus({preventScroll: true});
      } else {
        toast(up ? "Already first" : "Already last");
      }
    } else if (t.hasAttribute("data-pin-ticked")) {
      pinAdd(tickedKeys(), function () { TICK = {}; renderPane("netapp"); });
    } else if (t.hasAttribute("data-unpin-ticked")) {
      var ks = tickedKeys();
      TICK = {};
      pinRemove(ks);
    } else if (t.hasAttribute("data-tick-clear")) {
      TICK = {};
      renderPane("netapp");
    } else if (t.hasAttribute("data-vf-set")) {
      var s = at("vf-set"), i = s.indexOf(":");
      vfSet(s.slice(0, i), s.slice(i + 1));
    } else if (t.hasAttribute("data-vf-clear")) {
      vfRead("");
      var qi = document.getElementById("vp-q");
      if (qi) qi.value = "";
      vfApply();
    } else if (t.hasAttribute("data-fold-tog")) {
      var f = at("fold-tog");
      ST.folds[f] = t.getAttribute("aria-expanded") !== "true";
      renderPane(ST.tab);
    } else if (t.hasAttribute("data-go")) {
      if (t.classList && t.classList.contains("vp-roll") && ev.target && ev.target.closest && ev.target.closest("button,a,input,select,textarea,label,.attn-grp-open,.attn-strip,.attn-ackform,.attn-gtoggle")) {
        return;
      }
      ev.preventDefault();
      nav(at("go"));
    }
  });
  document.addEventListener("input", function (ev) {
    if (ev.target && ev.target.getAttribute && ev.target.getAttribute("data-vf") === "q") vfSet("q", ev.target.value);
  });
  document.addEventListener("change", function (ev) {
    var t = ev.target;
    if (!t || !t.getAttribute) return;
    if (t.tagName === "SELECT" && t.hasAttribute("data-vf")) vfSet(t.getAttribute("data-vf"), t.value);
    else if (t.hasAttribute("data-tick")) { TICK[t.getAttribute("data-tick")] = t.checked; renderPane("netapp"); }
    else if (t.hasAttribute("data-tick-all")) {
      JSON.parse(t.getAttribute("data-tick-all")).forEach(function (k) { TICK[k] = t.checked; });
      renderPane("netapp");
    }
  });
  document.addEventListener("dragstart", function (ev) {
    var it = ev.target && ev.target.closest && ev.target.closest("[data-pin-item]");
    if (!it || !canPin()) return;
    dragKey = it.getAttribute("data-pin-item");
    if (ev.dataTransfer) {
      ev.dataTransfer.effectAllowed = "move";
      ev.dataTransfer.setData("text/plain", dragKey);
    }
    it.classList.add("vp-dragging");
  });
  function dropSpot(ev) {
    var it = dragKey && ev.target && ev.target.closest && ev.target.closest("[data-pin-item]");
    if (!it || it.getAttribute("data-pin-item") === dragKey) return null;
    var r = it.getBoundingClientRect();
    var listEl = it.closest("[data-pin-list]");
    var across = listEl && listEl.getAttribute("data-pin-list") === "grid";
    return {it: it, after: across ? ev.clientX > r.left + r.width / 2 : ev.clientY > r.top + r.height / 2};
  }
  function dropClear() {
    ROOT.querySelectorAll(".vp-drop-a,.vp-drop-b").forEach(function (n) { n.classList.remove("vp-drop-a", "vp-drop-b"); });
  }
  document.addEventListener("dragover", function (ev) {
    var s = dropSpot(ev);
    dropClear();
    if (s) { ev.preventDefault(); s.it.classList.add(s.after ? "vp-drop-a" : "vp-drop-b"); }
  });
  document.addEventListener("drop", function (ev) {
    var s = dropSpot(ev);
    dropClear();
    if (s) { ev.preventDefault(); pinPlace(dragKey, s.it.getAttribute("data-pin-item"), s.after); }
  });
  document.addEventListener("dragend", function () {
    dragKey = "";
    dropClear();
    ROOT.querySelectorAll(".vp-dragging").forEach(function (n) { n.classList.remove("vp-dragging"); });
    if (ST.pendingRefresh) {
      var pending = ST.pendingRefresh;
      ST.pendingRefresh = null;
      applyOpsRefresh(pending.res, pending.manual, pending.seq, pending.done, pending.fromTimer);
    }
  });

  /* ---------- Site C layout: side column pins on Overview, unified list on NetApp ---------- */
  function vpFold(key, open, label, cls, title) {
    return el("button", cls || "gl-fold", [
      el("span", "pc-chevron", open ? "\u2304" : "\u203A", {"aria-hidden": "true"}), label
    ], {
      type: "button", "data-vn-key": "toggle:" + key, "data-fold-tog": key,
      "aria-expanded": String(open), title: title
    });
  }
  function pinNote(note) {
    return el("span", "vp-note", note.split(" \u00B7 ").map(function (part, i) {
      return el("span", null, (i ? " \u00B7 " : "") + part, {"data-vn-key": "note:" + i});
    }), {title: note});
  }
  function pinRow(v, arrange) {
    var live = v.state === "ok";
    var title = v.kindWord + " \u00B7 " + v.name + " \u00B7 " + v.cluster;
    var metrics = live ? [
      el("span", "num", v.free + " free"),
      el("span", "num" + (v.daysLow ? " pc-low" : ""), v.days + " to full")
    ] : pinNote(v.note);
    return el("div", "pc-row pc-" + v.sev + (v.quiet ? " hx-quiet" : ""), [
      dragGrip(v),
      el("button", "pc-open", [
        el("span", "pc-first", [
          v.quiet ? el("span", "hx-tag ignore", [hxIcon("ignore"), "Ignored"]) : sevChip(v.sev, v.word, {cls: "xs"}),
          el("span", "pc-name", v.name, {title: v.name}),
          live ? el("b", "pc-pct num", pctTxt(v.pct)) : null
        ]),
        el("span", "pc-second", [
          v.state === "gone" ? null : pinBar(v),
          metrics, siteMark(v.site)
        ])
      ], {type: "button", "data-go": v.hash, title: title + " \u00B7 " + pinWho(v.pin) + (v.quiet ? " \u00B7 Ignored, not counted" : "")}),
      arrange ? el("div", "pc-tools", [moveBtns(v), unpinBtn(v)]) : null
    ], {
      "data-vn-key": "pin:" + v.key + ":" + v.state + ":" + arrange + (v.quiet ? ":q" : ""),
      "data-pin-item": v.key, draggable: canPin() ? "true" : null
    });
  }
  function pinnedSection() {
    var views = pinViews(), edit = canPin();
    var arrange = edit && foldOpen("pc:arrange");
    var open = foldOpen("pc:more");
    var first = views.slice(0, 8);
    var rest = views.filter(function (v) { return first.indexOf(v) < 0; });
    var more = null;
    if (rest.length) {
      var c = pinCounts(rest), counts = [];
      if (c.crit) counts.push(c.crit + " critical");
      if (c.warn) counts.push(plural(c.warn, "warning"));
      if (c.ok) counts.push(c.ok + " OK");
      if (c.notread) counts.push(c.notread + " not read");
      if (c.gone) counts.push(c.gone + " not found");
      if (c.ignored) counts.push(c.ignored + " ignored");
      more = vpFold("pc:more", open, open ? "Show fewer pins" : [
        el("span", "num", plural(rest.length, "more pin")),
        el("span", "gl-muted", counts.join(" \u00B7 "))
      ], "gl-fold pc-more");
    }
    var head = el("div", "a-sec-head pc-head", [
      el("h2", "gl-h2", [pinIcon(), "Pinned", el("small", "num", views.length)]),
      ST.pinsError ? null : el("span", "gl-muted", "Shared by the team"),
      edit && views.length ? vpFold("pc:arrange", arrange, arrange ? "Done" : "Arrange",
        "gl-btn sm", "Move or unpin items for the team") : null,
      !edit && !ST.pinsError && PINS_SRC ? el("span", "gl-muted vp-ro-note", null, {text: "Ask " + pinContact() + " for Pin access"}) : null
    ]);
    var body;
    if (ST.pinsError) {
      body = el("div", "gl-card pc-empty vp-err", [
        el("span", null, null, {text: ST.pinsError})
      ], {role: "alert", "data-vn-key": "pc:error"});
    } else if (views.length) {
      body = el("div", "gl-card pc-list", [
        open ? more : null,
        el("div", "pc-items", (open ? views : first).map(function (v) { return pinRow(v, arrange); }),
          {"data-pin-list": "rows", "data-vn-key": "pc:items"}),
        open ? null : more
      ], {"data-vn-key": "pc:list"});
    } else {
      body = el("div", "gl-card pc-empty", [
        el("span", "gl-muted", edit ?
          "Nothing pinned yet. Press Pin beside an aggregate, volume or datastore and the whole team sees it here." :
          "The team can pin aggregates and volumes here from NetApp."),
        el("button", "gl-btn sm", "Open NetApp", {type: "button", "data-go": "#netapp"})
      ], {"data-vn-key": "pc:empty"});
    }
    return el("section", "pc-pins", [head, body], {"data-vn-key": "ov:pins", "aria-label": "Pinned"});
  }
  function vpOverLimit(v, kind) {
    if (isQuiet(v)) return false;
    var s = objState(v);
    var limit = isNum(v.warn) ? v.warn : (ST.data.netapp || {})[kind === "aggr" ? "aggr_warn" : "vol_warn"];
    return (s === "crit" || s === "warn") && isNum(v.pct) && isNum(limit) && v.pct >= limit;
  }
  function vpHeading(label, detail) {
    return el("div", "a-sec-head pc-heading", [
      el("h2", "gl-h2", label), el("span", "gl-muted num", detail)
    ]);
  }
  function vpColumns(kind, objects, scope, nested) {
    var ag = kind === "aggr";
    var cols = [
      {label: "State", cls: "pc-state"},
      {label: ag ? "Aggregate" : "Volume", cls: "name"},
      {label: "Used", cls: "pc-used"},
      {label: "Free", cls: "pc-free", num: true},
      {label: "Days to full", cls: "pc-days", num: true}
    ];
    if (!ag && !nested) cols.splice(2, 0, {label: "Aggregate", cls: "pc-context"});
    if (canTick()) {
      cols.unshift({cls: "pc-check", label: function () {
        return tickAllBox(objects.map(function (o) { return pinKey(kind, o.id); }), scope);
      }});
    }
    if (ag) cols.push({label: "Volumes", cls: "pc-count"});
    cols.push({label: canPin() ? "Pin" : "Pinned", cls: "vp-pcol"});
    if (hasHide()) cols.push({label: canHide() ? "Hide" : "Hidden", cls: "hx-col"});
    return cols;
  }
  function vpObjectRow(kind, o, volumes, nested) {
    var ag = kind === "aggr", na = ST.data.netapp || {};
    var state = objState(o), stale = state === "notread";
    var hash = "#netapp/" + kind + "/" + encodeURIComponent(o.id);
    var context = ag ? o.cluster : o.aggr;
    var sub = [o.site, context].filter(Boolean).join(" \u00B7 ");
    var name = nameCell(o.name, hash, ag ? null : o.svm);
    name.appendChild(el("small", "gl-muted pc-short", sub, {title: sub}));
    var used = bar(o.pct, isNum(o.warn) ? o.warn : na[kind + "_warn"],
      isNum(o.crit) ? o.crit : na[kind + "_crit"], {
        label: o.name, sev: stale ? "notread" : null,
        extra: stale ? o.stale_label : o.cap_text
      });
    return el("tr", "pc-object s-" + sevOf(state).cls + hxRowCls(o), [
      canTick() ? td("pc-check", tickBox(kind, o)) : null,
      td("pc-state", sevChip(state, null, {cls: "xs", title: o.stale_label || null})),
      name,
      ag || nested ? null : td("pc-context", [
        el("span", "pc-context-name", context, {title: context}), siteMark(o.site)
      ]),
      td("pc-used", used),
      td("pc-free num", o.stale ? "\u2014" : o.free_text || "\u2014", {title: o.stale_label || o.cap_text}),
      td("pc-days num" + (!stale && isNum(o.days) && o.days <= 30 ? " pc-low" : ""),
        o.stale ? "\u2014" : o.days_text || "\u2014", {title: o.stale_label || o.growth_text}),
      ag ? td("pc-count", volumes) : null,
      td("vp-pcol", objPinBtn(kind, o)),
      hasHide() ? td("hx-col", hxRowCell(kind, o)) : null
    ], {"data-vn-key": "pc:" + kind + ":" + o.id + ":" + state + hxRowKey(o), "data-ask-key": safeAskKey(o.ask_key) || null});
  }
  function vpVolumeTable(vols, scope, nested) {
    return table(vpColumns("vol", vols, scope, nested), vols.map(function (v) {
      return vpObjectRow("vol", v, null, nested);
    }), {cls: "pc-table pc-volumes" + (nested ? " pc-in" : "")});
  }
  function vpOverSection(vols) {
    var open = foldOpen("pc:over"), more = vols.slice(10), c = overCount(more);
    var label = open ? "Show only the first 10 volumes" :
      "Show " + plural(more.length, "more volume") + " \u00B7 " +
      (c.crit ? c.crit + " critical \u00B7 " : "") + plural(c.warn, "warning");
    return el("section", "pc-over", [
      vpHeading("At or over a limit", plural(vols.length, "volume") + " \u00B7 fullest first"),
      vols.length ? vpVolumeTable(open ? vols : vols.slice(0, 10), "visible volumes at or over a limit") : null,
      more.length ? vpFold("pc:over", open, label) : null
    ], {"data-vn-key": "pc:over"});
  }
  function vpGroupCount(key, open, a, n, above) {
    var text = plural(n, "volume");
    return [
      n ? vpFold(key, open, text, "gl-fold pc-toggle", (open ? "Hide " : "Show ") + text + " in " + a.name) :
        el("span", "gl-muted num", text),
      above ? el("small", "gl-muted", [
        "+ " + above, el("span", "pc-long", " in the list"), " above"
      ], {title: above + " at or over a limit, in the list above"}) : null
    ];
  }
  function vpAggregateTable(groups, filtered, total) {
    var cols = vpColumns("aggr", groups.map(function (g) { return g.aggr; }), "listed aggregates");
    var rows = [];
    groups.forEach(function (g) {
      var a = g.aggr;
      var vols = filtered ? g.shown : g.shown.filter(function (v) { return !vpOverLimit(v); });
      var key = (filtered ? "pc:results:" : "pc:all:") + a.id;
      var open = foldOpen(key, filtered && total <= 30);
      var counts = vpGroupCount(key, open, a, vols.length, g.shown.length - vols.length);
      rows.push(vpObjectRow("aggr", a, counts));
      if (open && vols.length) {
        rows.push(el("tr", "pc-detail", [
          td("pc-nested", vpVolumeTable(vols, "listed volumes in " + a.name, true), {colspan: cols.length})
        ], {"data-vn-key": "pc:children:" + a.id}));
      }
    });
    return table(cols, rows, {cls: "pc-table pc-aggregates"});
  }
  function vpStorageSection() {
    var filtered = vfActive(), groups = aggrGroups(), vols = volsShown();
    var over = filtered ? [] : vols.filter(vpOverLimit);
    var listed = new Set(groups.map(function (g) { return g.aggr.id; }));
    var unmatched = vols.filter(function (v) { return !listed.has(v.aggr_id) && (filtered || !vpOverLimit(v)); });
    var totals = plural(groups.length, "aggregate") + " \u00B7 " + plural(vols.length, "volume");
    return el("section", "gl-csec pc-store", [
      el("div", "pc-filter-head", [
        vpHeading("Aggregates and volumes", filtered ? "Filtered" : totals), stateChips()
      ]),
      filterBar(),
      hxFilterRuleBar(),
      filtered ? null : vpOverSection(over),
      el("section", "pc-groups", [
        vpHeading(filtered ? "Filter results" : "All aggregates",
          filtered ? totals : plural(vols.length - over.length, "volume") + " below"),
        groups.length ? vpAggregateTable(groups, filtered, vols.length) : unmatched.length ? null :
          el("p", "gl-muted", filtered ? "No matches. Try a different search or clear the filters." : "No aggregates in this center.")
      ], {"data-vn-key": "pc:groups:" + filtered}),
      unmatched.length ? el("section", "pc-groups", [
        vpHeading("Aggregate not read", plural(unmatched.length, "volume")),
        vpVolumeTable(unmatched, "volumes without an aggregate")
      ], {"data-vn-key": "pc:unmatched"}) : null,
      canTick() ? tickBar() : null
    ], {id: "vp-vols", "data-vn-key": "na:store"});
  }

  /* ---------- tab renderers ---------- */
  function renderOverview(pane) {
    var d = ST.data;
    var out = el("div", "a-pane pc-overview");
    out.appendChild(verdictLine());
    if (!hasGlanceKeys(d)) {
      pane.replaceChildren();
      keyParts(out);
      patchChildrenByKey(pane, out, false);
      return;
    }
    out.appendChild(gaugeStrip(d));
    var strip = el("section", "a-strip", null, {"aria-label": "Centers", "data-vn-key": "ov:strip"});
    var cards = el("div", "a-centers");
    centerHealthList(d).filter(function (c) { return inSite(c.code); }).forEach(function (ch) { cards.appendChild(centerCard(ch)); });
    strip.appendChild(cards);

    var grid = el("div", "a-grid pc-grid", null, {"data-vn-key": "ov:grid"});
    var left = el("section", "a-attn", null, {id: "attn-section", "aria-label": "Needs attention", "data-vn-key": "ov:attn"});
    var all = (d.causes || []).filter(function (c) { return inSite(c.site); });
    var attnPlan = attnBuildOverview(d, all);
    var volWarnList = volWarnCauses(all);
    attnPruneDrawn(attnPlan, volWarnList);
    var roll = volWarnRow(all, attnPlan.ix);
    var roNote = (hasHide() && d.me && d.me.can_hide === false)
      ? el("span", "attn-ro", "Ask " + hideContact() + " for the Hide right")
      : null;
    var heldCue = attnIsHeld() ? el("div", "attn-held", [
      el("span", "attn-held-txt", attnHeldText()),
      el("button", "gl-btn sm attn-held-btn", "Refresh now", {type: "button", "data-attn-refresh": "1"})
    ], {role: "status", "data-vn-key": "attn:held"}) : null;
    var noticeCue = (ATTN.notice && ATTN.notice.msg) ? el("div", "attn-notice", [
      el("span", "attn-notice-txt", null, {text: ATTN.notice.msg}),
      el("button", "gl-btn sm ghost attn-notice-x", "\u00D7", {type: "button", "aria-label": "Dismiss", "data-attn-notice-dismiss": "1"})
    ], {role: "alert", "data-vn-key": "attn:notice"}) : null;
    left.appendChild(el("div", "a-sec-head attn-head", [
      el("h2", "gl-h2", "Needs attention"),
      (all.length || roll) ? el("span", "gl-muted", ["worst first \u00B7 ", term("P1"), " / P2 / P3 = service priority \u00B7 a row opens what it hits, the steps and where it sits"]) : null,
      roNote,
      heldCue,
      noticeCue
    ]));
    var v = effectiveVerdict(d);
    if (!all.length && !roll) {
      if (v.sev === "ok" && !ST.err) {
        left.appendChild(el("div", "a-empty s-ok", [
          el("i", "gl-mark", "\u2713", {"aria-hidden": "true"}),
          el("div", null, [
            el("b", null, "Nothing needs attention."),
            el("p", null, null, {text: "Every configured feed is read, every host is up, storage is under its warn limit and copies are on time."})
          ])
        ], {"data-vn-key": "ov:empty"}));
      } else {
        left.appendChild(el("p", "gl-notread-note", [
          sevChip("notread"),
          " No open cause rows for this filter, but status is not confirmed OK."
        ], {"data-vn-key": "ov:empty-nr"}));
      }
    }
    var p1Items = attnPlan.p1, p2Items = attnPlan.p2, p3Items = attnPlan.p3;
    if (p1Items.length) {
      left.appendChild(attnRenderList("ov:p1", p1Items));
    }
    var bwSec = attnBeingWorkedSection(attnPlan.acked, attnPlan.ix);
    if (bwSec) left.appendChild(bwSec);
    if (roll) left.appendChild(el("div", "gl-causes", [roll], {"data-vn-key": "ov:roll"}));
    if (p2Items.length) {
      var l2 = attnRenderList("ov:p2", p2Items, "a-fold");
      var b2 = foldBtn("ov:p2", attnPlan.p2Count + " other warning" + (attnPlan.p2Count === 1 ? "" : "s") + " to plan this week", l2, {
        open: ST.showP2 || !p1Items.length,
        onToggle: function (o) { ST.showP2 = o; if (!o && attnIsHeld()) renderPane("overview"); }
      });
      b2.classList.add("a-foldbtn", "s-warn");
      left.appendChild(b2);
      left.appendChild(l2);
    }
    if (p3Items.length) {
      var l3 = attnRenderList("ov:p3", p3Items, "a-fold");
      var b3 = foldBtn("ov:p3", plural(attnPlan.p3Count, "housekeeping item"), l3, {
        open: ST.showP3,
        onToggle: function (o) { ST.showP3 = o; if (!o && attnIsHeld()) renderPane("overview"); }
      });
      b3.classList.add("a-foldbtn");
      left.appendChild(b3);
      left.appendChild(l3);
    }
    attnFocusAckInput();
    grid.appendChild(left);
    grid.appendChild(pinnedSection());
    out.appendChild(grid);
    out.appendChild(strip);
    out.appendChild(guideCard());
    var notes = el("details", "a-notes", null, {"data-vn-key": "ov:notes"});
    notes.appendChild(el("summary", null, "Where the old controls went"));
    notes.appendChild(el("ul", null, [
      el("li", null, "Center filter, pause / refresh now, group by, share to Teams, feedback log: the More menu (top right)."),
      el("li", null, "Share to Teams, Useful / Wrong / Noisy, Ask ACT, host actions, expand volume, snapshots and SnapMirror pages: inside each row's Details."),
      el("li", null, "What breaks: the chain picture in every problem and object detail, and the guide card above."),
      el("li", null, "Build drift, certificates, orphaned VMs, host alarms, unmanaged, maintenance: VMware tab > Fleet checks. Disks, EMS, latency, versions: NetApp tab.")
    ]));
    out.appendChild(notes);
    keyParts(out);
    patchChildrenByKey(pane, out, ST.hasRendered);
  }

  function renderVmware(pane) {
    var d = ST.data;
    var vmw = d.vmware || {};
    var out = el("div", "a-pane");
    var gb = grpBar();
    if (gb) out.appendChild(gb);
    var sb = grpSelBar();
    if (sb) out.appendChild(sb);
    var vmhTop = VMH ? VMH.vmwareTop({site: ST.site}) : null;
    if (vmhTop) out.appendChild(vmhTop);
    var allCh = centerHealthList(d);
    var known = Object.create(null);
    allCh.forEach(function (c) { known[c.code] = 1; });
    var centers = allCh.filter(function (c) { return inSite(c.code); });
    var allDs = (d.datastores || []).filter(function (x) { return inSite(x.site); });
    var hostsFlat = allHosts(d).map(function (p) { return p.host; }).filter(function (h) { return inSite(h.site); });
    var grouped = grpActive() && GRP.mode !== "none" && ST.showGroupsBar;
    if (grouped) {
      var hBands = renderGroupedSection(hostsFlat, "host", ["host", "hosts"], {critical: "down", warning: "warn", unknown: "not read", ok: "ok", maint: "planned"}, function (g) {
        return [hostRows(g.items, {all: true})];
      });
      var dBands = renderGroupedSection(allDs, "ds", ["datastore", "datastores"], {critical: "over crit", warning: "over warn", unknown: "not read", ok: "ok", maint: "planned"}, function (g) {
        return [dsTable(g.items, {compact: true})];
      });
      if (hBands) out.appendChild(el("section", "gl-csec", [el("h2", "gl-h2", "Hosts by group")].concat(hBands), {"data-vn-key": "vm:grp-hosts"}));
      if (dBands) out.appendChild(el("section", "gl-csec", [el("h2", "gl-h2", "Datastores by group")].concat(dBands), {"data-vn-key": "vm:grp-ds"}));
    }
    function renderVmCenterSec(code, place, sub, state, clusters, dss, keySuffix, vc) {
      var sec = el("section", "gl-csec", null, {"aria-label": (code || "No center") + " VMware", "data-vn-key": "vm-sec:" + keySuffix});
      sec.appendChild(sectionHead(code, place, sub, state, "vm-" + keySuffix));
      if (!vc && !clusters.length && !dss.length) {
        sec.appendChild(el("p", "gl-muted", null, {text: "VMware was not read at this center: unknown, not OK."}));
        return sec;
      }
      if (vc && state === "notread") {
        sec.appendChild(el("p", "gl-notread-note", [sevChip("notread"), " " + (vc.why && !/^not read$/i.test(vc.why) ? vc.why + ". " : "") + "Hosts and datastores below are from the last successful read" + (vc.age_text ? " (" + vc.age_text + ")" : "") + " and may have changed."]));
      }
      var sortedClusters = clusters.slice().sort(function (a, b) {
        return ({crit: 0, unknown: 1, warn: 2, ok: 3}[a.sev] || 3) - ({crit: 0, unknown: 1, warn: 2, ok: 3}[b.sev] || 3);
      });
      var grid = el("div", "gl-clusters");
      var vmwLim = vmw.limits || {};
      var cpuLim = vmwLim.cpu || [], memLim = vmwLim.mem || [];
      sortedClusters.forEach(function (m) {
        var f = findCluster(m.id || m.name);
        var sev = m.sev === "unknown" ? "notread" : (m.sev || "unknown");
        /* no host of it was read: its numbers are unknown, only an open critical stays red */
        var chosts = (f && f.cluster.hosts) || [];
        if (sev !== "crit" && chosts.length && chosts.every(function (h) { return h.state === "unknown"; })) sev = "notread";
        var box = el("div", "gl-cluster s-" + sevOf(sev).cls, null, {
          "data-vn-key": "cl:" + (m.id || m.name),
          "data-ask-key": safeAskKey(m.ask_key) || null
        });
        var a = el("a", "gl-cluster-name", [el("span", null, null, {text: m.name}), el("span", "gl-chev", "\u203A", {"aria-hidden": "true"})], {
          href: "#vmware/cluster/" + encodeURIComponent(m.id || m.name), title: "Open cluster " + m.name
        });
        a.addEventListener("click", function (ev) { ev.preventDefault(); nav("#vmware/cluster/" + encodeURIComponent(m.id || m.name)); });
        var facts = el("div", "gl-cluster-facts num", [
          el("span", null, null, {text: sev === "notread" ? plural(m.hosts_total || 0, "host") + " not read" : (m.hosts_online || 0) + " of " + (m.hosts_total || 0) + " hosts up"}),
          m.hosts_down ? sevChip("crit", plural(m.hosts_down, "down"), {cls: "xs"}) : null,
          m.hosts_maint ? sevChip("maint", m.hosts_maint + " maint", {cls: "xs"}) : null,
          sev === "notread" ? null : (m.n_plus_one === true ? el("span", "gl-okmark", [el("i", "gl-mark", "\u2713", {"aria-hidden": "true"}), term("N+1")]) : alone(m) ? el("span", "gl-muted", "one host only") : m.n_plus_one === false ? el("span", "gl-badword", [el("i", "gl-mark", "\u25CF", {"aria-hidden": "true"}), term("N+1"), " lost"]) : null),
          typeof m.ha !== "boolean" && typeof m.drs !== "boolean"
            ? el("span", "gl-muted", [term("HA"), " / ", term("DRS"), " not read"])
            : el("span", "gl-muted", [term("HA"), " " + (m.ha === true ? "on" : m.ha === false ? "off" : "not read"), " \u00B7 ", term("DRS"), " " + (m.drs === true ? "on" : m.drs === false ? "off" : "not read")])
        ]);
        var bars = el("div", "gl-cluster-bars", sev === "notread" ? el("span", "gl-muted gl-wide", "CPU and memory not read") : [
          el("span", "gl-lbl", "CPU"), bar(m.cpu_avg, cpuLim[0], cpuLim[1], {label: "CPU avg", cls: "thin"}),
          el("span", "gl-lbl", "Mem"), bar(m.mem_avg, memLim[0], memLim[1], {label: "Memory avg", cls: "thin"}),
          loadGap(m)
        ]);
        box.appendChild(el("div", "gl-cluster-h", [a, facts]));
        box.appendChild(bars);
        if (f) box.appendChild(hostRows(f.cluster.hosts || [], {foldKey: "ok-hosts:" + (m.id || m.name)}));
        grid.appendChild(box);
      });
      sec.appendChild(el("h3", "gl-h3", ["Clusters and hosts", el("small", "gl-muted", " \u00B7 problems first, OK hosts folded")]));
      sec.appendChild(grid);
      var dsLim = limLabel(vmw.ds_warn, vmw.ds_crit, " %");
      sec.appendChild(el("h3", "gl-h3", ["Datastores", el("small", "gl-muted", " \u00B7 fullest first" + (dsLim ? " \u00B7 " + dsLim : ""))]));
      var dsRb = hxDsRuleBar(dss);
      if (dsRb) sec.appendChild(dsRb);
      sec.appendChild(dsTable(dss, {foldKey: "ok-ds:" + keySuffix}));
      return sec;
    }
    /* the model's own "No center" entry is drawn by the block below, once */
    centers = centers.filter(function (c) { return c.code; });
    var vmNone = centers.filter(function (c) { return c.vmware && c.vmware.state === "none"; });
    centers = centers.filter(function (c) { return vmNone.indexOf(c) < 0; });
    var uClusters = (ST.site === "ALL" || ST.site === "NONE") ? (vmw.clusters || []).filter(function (c) { return !c.site || !known[c.site]; }) : [];
    var uDss = (ST.site === "ALL" || ST.site === "NONE") ? (d.datastores || []).filter(function (x) { return !x.site || !known[x.site]; }) : [];
    if (!centers.length && !uClusters.length && !uDss.length) {
      out.appendChild(el("p", "gl-muted", "No center matches the filter."));
    }
    centers.forEach(function (ch) {
      var vc = (d.vcenters || []).filter(function (v) { return v.site === ch.code; })[0];
      var sub = vc ? "vCenter " + (vc.short || vc.name) + (vc.version ? " \u00B7 " + vc.version : "") + (vc.age_text ? " \u00B7 read " + vc.age_text : "") + (isNum(vc.cert_days) ? " \u00B7 cert " + vc.cert_days + " d" : "") : "no vCenter";
      var clusters = (vmw.clusters || []).filter(function (c) { return c.site === ch.code; });
      var dss = (d.datastores || []).filter(function (x) { return x.site === ch.code; });
      out.appendChild(renderVmCenterSec(ch.code, ch.place, sub, ch.vmware ? ch.vmware.state : "notread", clusters, dss, ch.code, vc));
    });
    if (uClusters.length || uDss.length) {
      var uRank = {crit: 0, notread: 1, unknown: 1, warn: 2, ok: 3};
      var uState = "ok";
      uClusters.forEach(function (c) {
        var cs = c.sev === "unknown" ? "notread" : (c.sev || "ok");
        if ((uRank[cs] !== undefined ? uRank[cs] : 1) < (uRank[uState] !== undefined ? uRank[uState] : 3)) uState = cs;
      });
      uDss.forEach(function (x) {
        var xs = x.accessible === false ? "crit" : x.stale ? "notread" : (x.sev === "unknown" ? "notread" : (x.sev || "ok"));
        if ((uRank[xs] !== undefined ? uRank[xs] : 1) < (uRank[uState] !== undefined ? uRank[uState] : 3)) uState = xs;
      });
      out.appendChild(renderVmCenterSec("", "not matched to a center", plural(uClusters.length, "cluster") + " \u00B7 " + plural(uDss.length, "datastore"), uState, uClusters, uDss, "NONE", null));
    }
    if (vmNone.length) out.appendChild(nothingAt("VMware", vmNone, "vm-"));
    /* Fleet checks card */
    var fc = el("section", "gl-csec gl-fleet", null, {"aria-label": "Fleet checks", "data-vn-key": "vm:fleet"});
    fc.appendChild(el("h2", "gl-h2", ["Fleet checks", el("small", "gl-muted", " \u00B7 build drift, certificates, alarms and housekeeping")]));
    var ul = el("ul", "gl-checks");
    function chk(sev, text, hash) {
      var li = el("li", "s-" + sevOf(sev).cls, [
        el("i", "gl-mark", null, {text: sevOf(sev).mark, "aria-hidden": "true"}),
        hash ? (function () {
          var a = el("a", null, null, {href: hash, text: text});
          a.addEventListener("click", function (ev) { ev.preventDefault(); nav(hash); });
          return a;
        })() : el("span", null, null, {text: text})
      ]);
      ul.appendChild(li);
    }
    var sum = d.summary || {};
    var hasDriftCause = ((d.causes || []).some(function (c) { return c.id === "drift" || c.kind === "drift"; }));
    chk(vmw.build_drift_count ? "info" : "ok",
      "ESXi builds: " + (vmw.build_majority_count || 0) + " of " + (vmw.build_total_with_ver || 0) + " on " + String(vmw.build_baseline || "unknown").replace("VMware ", "") + (vmw.build_drift_count ? " \u00B7 " + plural(vmw.build_drift_count, "host") + " differ" : " \u00B7 no drift"),
      vmw.build_drift_count && hasDriftCause ? "#overview/cause/drift" : null);
    (d.vcenters || []).forEach(function (vc) {
      var cDays = vc.cert_days;
      var cSev = vc.cert_state === "warn" || vc.cert_state === "crit" ? vc.cert_state : (isNum(cDays) && cDays < 30 ? "warn" : isNum(cDays) ? "ok" : "notread");
      chk(cSev, "Certificate " + (vc.short || vc.name) + ": " + (isNum(cDays) ? cDays + " days left" : "not read"), "#vmware/vcenter/" + encodeURIComponent(vc.short || vc.name));
    });
    chk(sum.orphaned_vms ? "warn" : "ok", "Orphaned VMs: " + (sum.orphaned_vms || 0));
    chk(sum.host_alarms ? "warn" : "ok", "Host alarms in vCenter: " + (sum.host_alarms || 0));
    chk(sum.hosts_unmanaged ? "info" : "ok", "Unmanaged in SolarWinds: " + (sum.hosts_unmanaged || 0) + (sum.hosts_unmanaged && d.unmanage_flag_hours ? " (flag after " + d.unmanage_flag_hours + " h)" : ""));
    chk(sum.hosts_maint ? "maint" : "ok", "Planned maintenance: " + plural(sum.hosts_maint || 0, "host"));
    fc.appendChild(ul);
    out.appendChild(fc);
    keyParts(out);
    patchChildrenByKey(pane, out, ST.hasRendered);
  }

  function renderNetApp(pane) {
    var d = ST.data;
    var na = d.netapp || {};
    var out = el("div", "a-pane");
    if (ONLY_TAB) out.appendChild(gaugeStrip(d, {only: "netapp"}));   /* this page has no Overview */
    if (!na.configured && !(na.aggregates || []).length && !(na.volumes || []).length && !(na.snapmirror || []).length) {
      out.appendChild(el("section", "gl-csec", [
        el("h2", "gl-h2", "NetApp ONTAP Storage"),
        el("p", "gl-muted", na.why || "No NetApp ONTAP live feed or report database configured.")
      ], {"data-vn-key": "na:off"}));
      keyParts(out);
      patchChildrenByKey(pane, out, false);
      return;
    }
    var allNaCh = centerHealthList(d);
    var naKnown = Object.create(null);
    allNaCh.forEach(function (c) { naKnown[c.code] = 1; });
    var centers = allNaCh.filter(function (c) { return inSite(c.code); });
    function renderNaCenterSec(code, place, sub, state, ags, vols, nodes, keySuffix) {
      var sec = el("section", "gl-csec", null, {"aria-label": (code || "No center") + " NetApp", "data-vn-key": "na-sec:" + keySuffix});
      sec.appendChild(sectionHead(code, place, sub, state, "na-" + keySuffix));
      if (!ags.length && !vols.length && !nodes.length) {
        sec.appendChild(el("p", "gl-muted", null, {text: "NetApp was not read at this center: unknown, not OK."}));
        return sec;
      }
      if (nodes.length) {
        var minSp = (na.disks && isNum(na.disks.min_spares)) ? na.disks.min_spares : null;
        var nl = el("div", "gl-nodes");
        nodes.forEach(function (n) {
          var dk = ((na.disks && na.disks.rows) || []).filter(function (r) { return r.node === n.node; })[0];
          var nSev = (n.sev === "ok" && dk && dk.sev !== "ok") ? dk.sev : n.sev;
          var a = el("a", "gl-node s-" + sevOf(nSev).cls, [
            el("span", "gl-node-body", [
              el("span", "gl-node-name", [el("b", null, null, {text: n.node}), el("small", "gl-muted", null, {text: n.model || n.cluster || ""})]),
              el("span", "num", [
                n.takeover_ok === true ? okMark("takeover possible") : sevChip("warn", "takeover " + String(n.takeover || "unknown").toLowerCase(), {cls: "xs"}),
                el("span", null, null, {text: " \u00B7 " + (n.state || "unknown") + (isNum(n.up_days) ? " \u00B7 up " + n.up_days + " d" : "")})
              ]),
              dk ? el("span", "num", [
                dk.failed ? sevChip("crit", plural(dk.failed, "failed disk"), {cls: "xs"}) : okMark("disks OK"),
                el("span", null, null, {text: " \u00B7 " + plural(dk.spares || 0, "spare") + (minSp !== null && (dk.spares || 0) < minSp ? " (below " + minSp + ")" : "")})
              ]) : el("span", "gl-muted", "disks not read")
            ]),
            el("span", "gl-chev", "\u203A", {"aria-hidden": "true"})
          ], {href: "#netapp/node/" + encodeURIComponent(n.node), title: "Open node " + n.node});
          a.addEventListener("click", function (ev) { ev.preventDefault(); nav("#netapp/node/" + encodeURIComponent(n.node)); });
          nl.appendChild(a);
        });
        sec.appendChild(el("h3", "gl-h3", ["Nodes and disks", el("small", "gl-muted", [" \u00B7 ", term("takeover"), " \u00B7 ", term("spare", "spare"), minSp !== null ? " (keep " + minSp + ")" : ""])]));
        sec.appendChild(nl);
      }
      return sec;
    }
    out.appendChild(vpStorageSection());
    var naNone = [];
    centers.forEach(function (ch) {
      if (!ch.code) return;                    /* drawn below, once */
      if (ch.netapp && ch.netapp.state === "none") { naNone.push(ch); return; }
      var ags = (na.aggregates || []).filter(function (a) { return a.site === ch.code; });
      var vols = (na.volumes || []).filter(function (v) { return v.site === ch.code; });
      var nodes = (na.nodes || []).filter(function (n) { return n.site === ch.code; });
      var ver = (na.versions || []).filter(function (v) { return v.site === ch.code; })[0];
      var sub = "ONTAP " + ((ch.netapp && ch.netapp.name) || "") +
                (ver ? " \u00B7 " + ver.version + (ver.drift ? " (differs from " + (na.version_baseline || "") + ")" : "") : "") +
                (ch.netapp && ch.netapp.age_text ? " \u00B7 read " + ch.netapp.age_text : "");
      out.appendChild(renderNaCenterSec(ch.code, ch.place, sub, ch.netapp ? ch.netapp.state : "notread", ags, vols, nodes, ch.code));
    });
    if (ST.site === "ALL" || ST.site === "NONE") {
      var uAgs = (na.aggregates || []).filter(function (a) { return !a.site || !naKnown[a.site]; });
      var uVols = (na.volumes || []).filter(function (v) { return !v.site || !naKnown[v.site]; });
      var uNodes = (na.nodes || []).filter(function (n) { return !n.site || !naKnown[n.site]; });
      if (uAgs.length || uVols.length || uNodes.length) {
        var naRank = {crit: 0, notread: 1, unknown: 1, warn: 2, ok: 3};
        var uNaState = "ok";
        uAgs.concat(uVols, uNodes).forEach(function (x) {
          var xs = x.stale ? "notread" : (x.sev === "unknown" ? "notread" : (x.sev || "ok"));
          if ((naRank[xs] !== undefined ? naRank[xs] : 1) < (naRank[uNaState] !== undefined ? naRank[uNaState] : 3)) uNaState = xs;
        });
        out.appendChild(renderNaCenterSec("", "not matched to a center", plural(uAgs.length, "aggregate") + " \u00B7 " + plural(uVols.length, "volume"), uNaState, uAgs, uVols, uNodes, "NONE"));
      }
    }
    if (naNone.length) out.appendChild(nothingAt("NetApp", naNone, "na-"));
    /* Replication */
    var rep = el("section", "gl-csec", null, {"aria-label": "Replication", "data-vn-key": "na:rep"});
    rep.appendChild(el("h2", "gl-h2", [term("Replication", "SnapMirror"), el("small", "gl-muted", " \u00B7 every copy between centers \u00B7 late and broken first")]));
    var sms = (na.snapmirror || []).filter(function (s) { return inSite(s.src_site) || inSite(s.dst_site); });
    rep.appendChild(smTable(sms, {}));
    rep.appendChild(el("div", "gl-actions", [
      el("a", "gl-btn sm", ["SnapMirror page", el("span", "gl-chev", "\u203A", {"aria-hidden": "true"})], {href: BASE + "ops/snapmirror"}),
      el("a", "gl-btn sm", ["NetApp snapshots page", el("span", "gl-chev", "\u203A", {"aria-hidden": "true"})], {href: BASE + "ops/snapshots"})
    ]));
    out.appendChild(rep);

    /* ONTAP version drift */
    var vers = (na.versions || []).filter(function (v) { return inSite(v.site); });
    if (vers.length) {
      var verSec = el("section", "gl-csec", null, {"aria-label": "ONTAP versions", "data-vn-key": "na:ver"});
      verSec.appendChild(el("h2", "gl-h2", ["ONTAP versions", el("small", "gl-muted", na.version_baseline ? " \u00B7 baseline " + na.version_baseline : "")]));
      var vul = el("ul", "gl-plain num");
      vers.forEach(function (v) {
        vul.appendChild(el("li", null, [
          v.drift ? sevChip("warn", "DRIFT", {cls: "xs"}) : okMark("baseline"),
          " " + v.cluster + " \u00B7 " + v.version + (v.note ? " \u00B7 " + v.note : "")
        ]));
      });
      verSec.appendChild(vul);
      out.appendChild(verSec);
    }

    /* EMS events (worst KNOWN severity + separate unread clusters badge) + Latency */
    var ems = na.ems || {available: false, rows: [], counts: {events: 0, hours: 24}, errors: []};
    var emsRows = ems.rows || [];
    var emsHours = Math.round((ems.counts && ems.counts.hours) || 24);
    var emsFailed = (ems.errors || []).length;
    var emsKnownSev = emsRows.some(function (e) { return e.sev === "crit"; }) ? "crit" :
                      emsRows.length ? "warn" :
                      (!ems.available || emsFailed) ? "notread" : "ok";
    var emsBadgeTxt = !ems.available ? "Not read" : emsRows.length ? plural((ems.counts && ems.counts.events) || emsRows.length, "event") : (emsFailed ? "Unknown" : "0 errors");
    var emsSec = el("section", "gl-csec", null, {"aria-label": "Events", id: "vn-ems-panel", "data-vn-key": "na:ems"});
    emsSec.appendChild(el("h2", "gl-h2", [
      term("EMS", "EMS"), " alerts, last " + emsHours + " h ",
      sevChip(emsKnownSev, emsBadgeTxt, {cls: "xs", "data-ems-sev": emsKnownSev}),
      emsFailed ? sevChip("notread", ems.unread_label || plural(emsFailed, "cluster") + " not read", {cls: "xs", title: ems.errors.join("; ")}) : null
    ]));
    if (emsRows.length) {
      emsSec.appendChild(emsList(emsRows, true));
    } else if (!emsFailed && ems.available) {
      emsSec.appendChild(el("p", "gl-okline", [el("i", "gl-mark", "\u2713", {"aria-hidden": "true"}), "No EMS alert in the last " + emsHours + " h."]));
    }
    if (emsFailed) {
      emsSec.appendChild(el("p", "gl-notread-note", [sevChip("notread"), " Not read: " + ems.errors.join("; ")]));
    }
    var perf = na.perf || {};
    var pRows = perf.rows || [];
    if (perf.available && pRows.length) {
      var pLatLim = (isNum(perf.lat_warn_ms) && isNum(perf.lat_crit_ms)) ? [perf.lat_warn_ms, perf.lat_crit_ms] : ((d.vmware && d.vmware.limits && d.vmware.limits.lat) || []);
      var pLimStr = limLabel(pLatLim[0], pLatLim[1], " ms");
      emsSec.appendChild(el("h3", "gl-h3", [term("Latency", "latency"), el("small", "gl-muted", pLimStr ? " \u00B7 " + pLimStr : "")]));
      var pf = el("ul", "gl-plain num");
      pRows.forEach(function (p) {
        pf.appendChild(el("li", null, [
          sevChip(p.sev, "", {cls: "xs"}),
          " " + p.vol +
          (isNum(p.lat) ? " \u00B7 " + p.lat.toFixed(1) + " ms" : " \u00B7 latency unknown") +
          (isNum(p.iops) ? " \u00B7 " + p.iops + " IOPS" : "") +
          (isNum(p.mbs) ? " \u00B7 " + p.mbs.toFixed(0) + " MB/s" : "") +
          (p.ds ? " \u00B7 " + p.ds : "")
        ]));
      });
      emsSec.appendChild(pf);
    }
    out.appendChild(emsSec);
    keyParts(out);
    patchChildrenByKey(pane, out, ST.hasRendered);
  }

  /* ---------- wall view (1920x1080 TV, stale/error always unmistakable) ---------- */
  function factTile(big, label, sev) {
    return el("div", "a-wall-fact s-" + sevOf(sev || "ok").cls, [
      el("b", "num", null, {text: big}),
      el("span", null, null, {text: label})
    ]);
  }
  /* what no gauge shows */
  function calmFacts(d) {
    var vc = (d.vcenters || []).filter(function (v) { return isNum(v.cert_days); }).sort(function (a, b) { return a.cert_days - b.cert_days; })[0];
    var w = el("div", "a-wall-facts");
    w.appendChild(factTile("Nothing to do", "every feed is read and inside its limits"));
    if (vc) w.appendChild(factTile(vc.cert_days + " d", "until the next vCenter certificate ends (" + (vc.short || vc.name) + ")"));
    var dsCnt = (d.totals && typeof d.totals.ds === "number")
      ? String(d.totals.ds)
      : String((d.datastores || []).filter(function (x) { return !isQuiet(x); }).length);
    w.appendChild(factTile(dsCnt, "datastores read"));
    return w;
  }
  function renderWall() {
    var d = ST.data;
    var exitBtn = el("a", "gl-btn gl-wall-exit", ["Exit TV view", el("span", "gl-chev", "\u203A", {"aria-hidden": "true"})], {
      href: wallUrl(false), title: "Back to the page view"
    });
    if (!d) {
      var waitW = el("div", "a-wall s-notread", [
        el("div", "a-wall-top", [
          el("div", "a-wall-title", [el("span", "gl-eyebrow", "VI & NetApp" + (ENCLAVE ? " \u00B7 " + ENCLAVE : "")), el("h1", null, ST.err ? "Refresh failed" : "Reading\u2026")]),
          el("p", "a-wall-verdict", null, {text: ST.err || "Reading live VMware vCenter, NetApp ONTAP, and SolarWinds feeds\u2026"}),
          exitBtn
        ]),
        ST.err ? el("div", "a-wall-stale", null, {role: "alert", id: "vn-refresh-err", text: ST.err}) : el("div"),
        el("div", "a-wall-body"),
        el("div", "a-wall-foot num", [readLine(), el("span", "gl-live" + (ST.err ? " bad" : ""), [el("i", null, null, {"aria-hidden": "true"}), "refreshes every " + REFRESH_SEC + " s \u00B7 no clicks needed"])])
      ], {"data-vn-key": "wall:root"});
      keyParts(waitW);
      patchChildrenByKey(ROOT, el("div", "", [waitW]), false);
      return;
    }
    var v = effectiveVerdict(d);
    var topSev = ST.err ? "notread" : v.sev;
    var w = el("div", "a-wall s-" + sevOf(topSev).cls, null, {"data-vn-key": "wall:root"});
    var top = el("div", "a-wall-top", [
      el("div", "a-wall-title", [
        el("span", "gl-eyebrow", "VI & NetApp" + (ENCLAVE || d.enclave ? " \u00B7 " + (ENCLAVE || d.enclave) : "")),
        el("h1", null, null, {text: v.headline})
      ]),
      el("p", "a-wall-verdict", null, {text: v.text}),
      exitBtn
    ]);
    w.appendChild(top);
    if (ST.err) {
      w.appendChild(el("div", "a-wall-stale", null, {role: "alert", id: "vn-refresh-err", text: ST.err}));
    } else if (!hasGlanceKeys(d)) {
      w.appendChild(el("div", "a-wall-stale", null, {role: "alert", text: "Overview summary keys missing from /api/ops \u2014 status unknown, never All good."}));
    } else if ((d.read.not_read || []).length) {
      w.appendChild(el("div", "a-wall-stale", null, {role: "status", text: plural(d.read.not_read.length, "feed") + " not read: " + d.read.not_read.map(function (f) { return f.name + " (" + (f.age_text || "not read") + ")"; }).join(", ")}));
    } else {
      w.appendChild(el("div", "gl-hidden"));
    }
    var hxWallCrit = hxWallCritBanner();
    if (hxWallCrit) w.appendChild(hxWallCrit);

    w.appendChild(hasGlanceKeys(d) ? gaugeStrip(d, {still: true}) : el("div", "gl-hidden"));

    var body = el("div", "a-wall-body" + (topSev === "ok" ? " calm" : ""));
    var list = el("div", "a-wall-list");
    if (topSev === "ok" && !ST.err && hasGlanceKeys(d)) {
      list.appendChild(calmFacts(d));
    } else if (hasGlanceKeys(d)) {
      var important, moreP1, moreP2, moreP3;
      if (d.tv && Array.isArray(d.tv.keys) && d.tv.more) {
        var byKey = Object.create(null);
        (d.causes || []).forEach(function (c) { if (c.key) byKey[c.key] = c; });
        important = d.tv.keys.map(function (k) { return byKey[k]; }).filter(Boolean);
        moreP1 = Number(d.tv.more.p1) || 0;
        moreP2 = Number(d.tv.more.p2) || 0;
        moreP3 = Number(d.tv.more.p3) || 0;
      } else {
        important = (d.causes || []).filter(function (c) {
          if (c.ack) return false;
          return c.pri === "P1" || ["host_down", "ds_inaccessible", "snapmirror", "disk", "node_ha"].indexOf(c.kind) >= 0 || (c.kind === "capacity" && c.obj_kind === "aggr");
        }).slice(0, 5);
        var restOf = function (pri) { return (d.causes || []).filter(function (c) { return !c.ack && c.pri === pri && important.indexOf(c) < 0; }).length; };
        moreP1 = restOf("P1");
        moreP2 = restOf("P2");
        moreP3 = restOf("P3");
      }
      important.forEach(function (c) {
        list.appendChild(el("div", "a-wall-row s-" + sevOf(c.sev).cls, [
          sevChip(c.sev, sevOf(c.sev).word),
          el("div", "a-wall-row-main", [
            el("b", null, null, {text: c.title}),
            el("span", null, null, {text: (c.site || "no center") + (c.impact && c.impact.text ? " \u00B7 " + c.impact.text : "")})
          ]),
          el("span", "a-wall-age num", null, {text: ageOf(c)})
        ], {"data-pri": c.pri}));
      });
      list.appendChild(el("p", "a-wall-more", null, {"data-p1": String(moreP1), "data-p2": String(moreP2), "data-p3": String(moreP3)}));
    }
    body.appendChild(list);

    var cenList = centerHealthList(d);
    /* one line per center; from five centers on, only the states (the rows beside them say what is wrong) */
    var cen = el("div", "a-wall-centers" + (cenList.length > 4 ? " many" : ""));
    cenList.forEach(function (ch) {
      var vm = ch.vmware || {}, na = ch.netapp || {};
      var card = el("div", "a-wall-center");
      card.appendChild(el("div", "a-wall-center-h", [siteMark(ch.code), ch.code && placeOf(ch) ? el("small", null, null, {text: placeOf(ch)}) : null]));
      function lampRow(label, state, line) {
        var s = sevOf(state || "notread");
        return el("div", "a-wall-lamp s-" + s.cls + (label === "NetApp" ? " na" : ""), [
          el("i", "gl-mark", null, {text: s.mark, "aria-hidden": "true"}),
          el("span", "a-wall-lamp-l", null, {text: label}),
          el("b", null, null, {text: s.word}),
          s.cls === "none" ? null : el("span", "a-wall-lamp-line", null, {text: line || ""})
        ]);
      }
      if (ch.code || vm.present !== false) card.appendChild(lampRow("VMware", vm.state, blockLine(ch, "vmware")));
      if (ch.code || na.present !== false) card.appendChild(lampRow("NetApp", na.state, blockLine(ch, "netapp")));
      cen.appendChild(card);
    });
    body.appendChild(cen);
    w.appendChild(body);
    var wp = wallPins(8);
    if (wp) w.appendChild(wp);
    var hxWallNote = hxWallSummary();
    if (hxWallNote) w.appendChild(hxWallNote);
    w.appendChild(el("div", "a-wall-foot num", [
      readLine(),
      el("span", "gl-live" + (ST.err ? " bad" : ST.paused ? " paused" : ""), [
        el("i", null, null, {"aria-hidden": "true"}),
        ST.err ? "refresh failed \u00B7 retrying" : ST.paused ? "paused" : ("refreshes every " + REFRESH_SEC + " s \u00B7 no clicks needed")
      ])
    ]));
    keyParts(w);
    patchChildrenByKey(ROOT, el("div", "", [w]), ST.hasRendered);
    fitWall();
  }
  /* nobody scrolls a wall: rows that do not fit are counted in the "More on the page" line, the worst stay */
  function fitWall() {
    var more = ROOT.querySelector(".a-wall-more"), cen = ROOT.querySelector(".a-wall-centers");
    var rows = Array.prototype.slice.call(ROOT.querySelectorAll(".a-wall-row"));
    function say() {
      if (!more) return;
      var n = {};
      ["P1", "P2", "P3"].forEach(function (p) { n[p] = Number(more.getAttribute("data-" + p.toLowerCase())) || 0; });
      rows.forEach(function (r) { if (r.hidden) n[r.getAttribute("data-pri")]++; });
      var parts = [n.P1 ? n.P1 + " critical" : "", n.P2 ? plural(n.P2, "warning") : "", n.P3 ? n.P3 + " housekeeping" : ""].filter(Boolean);
      more.hidden = !parts.length;
      more.classList.toggle("s-crit", n.P1 > 0);
      more.textContent = "More on the page: " + parts.join(" \u00B7 ");
    }
    function over() { return window.innerWidth > 1100 && document.documentElement.scrollHeight > window.innerHeight; }
    rows.forEach(function (r) { r.hidden = false; });
    if (cen) cen.classList.toggle("many", cen.children.length > 4);
    say();
    while (over()) {
      var open = rows.filter(function (r) { return !r.hidden; });
      var tall = cen ? cen.offsetHeight : 0, list = ROOT.querySelector(".a-wall-list");
      if (cen && !cen.classList.contains("many") && (open.length < 2 || tall >= list.offsetHeight)) cen.classList.add("many");
      else if (open.length > 1 && list.offsetHeight > tall) { open[open.length - 1].hidden = true; say(); }
      else break;
    }
  }

  /* ---------- persistent shell (normal view) ---------- */
  var UI = {};
  function scopeLineText() {
    var d = ST.data;
    if (!d) return "Reading live VMware vCenter, NetApp ONTAP, and SolarWinds feeds\u2026";
    var s = d.summary || {};
    var cCount = allCenters(d).length;
    var sms = ((d.netapp && d.netapp.snapmirror) || []).length;
    if (ONLY_TAB === "netapp") {
      return [plural(s.aggregates || 0, "aggregate"), plural(s.volumes || 0, "volume"), plural(sms, "copy", "copies")].join(" \u00B7 ");
    }
    return [
      plural(cCount, "center"),
      plural(s.hosts_total || 0, "host"),
      plural(s.datastores || 0, "datastore"),
      plural(s.aggregates || 0, "aggregate"),
      plural(s.volumes || 0, "volume"),
      plural(sms, "copy", "copies")
    ].join(" \u00B7 ");
  }
  function moreItems() {
    var d = ST.data;
    var items = [];
    if (!ONLY_TAB && d) {
      items.push({head: "Center"});
      items.push({label: "All centers", checked: ST.site === "ALL", on: function () { setSite("ALL"); toast("Showing all centers"); }});
      allCenters(d).forEach(function (c) {
        items.push({
          label: c.code + (c.place ? " \u00B7 " + c.place : ""),
          checked: ST.site === c.code,
          on: function () { setSite(c.code); toast("Showing " + c.code); }
        });
      });
      if (d.has_no_site) {
        items.push({label: "No center (unmatched names)", checked: ST.site === "NONE", on: function () { setSite("NONE"); toast("Showing unmatched names"); }});
      }
      items.push({sep: true});
    }
    items.push({head: "Refresh"});
    items.push({
      label: ST.paused ? "Resume auto-refresh" : "Pause auto-refresh",
      sub: "every " + REFRESH_SEC + " s",
      on: function () {
        ST.paused = !ST.paused;
        /* the 5-minute limit does not run while paused: Resume starts it again, it never fires at once */
        if (!ST.paused && attnIsHeld()) attnTouchHold();
        renderReadSlot();
        attnUpdateHeldText();
        toast(ST.paused ? "Paused - the page keeps what it shows" : "Auto-refresh on (every " + REFRESH_SEC + " s)");
      }
    });
    items.push({label: "Refresh now", on: function () {
      ST.countdown = REFRESH_SEC;
      fetchData(true);
    }});
    if (!ONLY_TAB) {
      items.push({sep: true}, {head: "List"});
      if (GRP.on) {
        items.push({
          label: "Group by \u2026",
          sub: "cluster \u00B7 name \u00B7 own groups",
          on: function () {
            ST.showGroupsBar = true;
            if (!GRP.loaded) grpFetch();
            renderPane("vmware");
            if (ST.tab !== "vmware") nav("#vmware");
          }
        });
      }
    }
    items.push({sep: true});
    items.push({
      node: shareButton(
        "VI & NetApp " + ST.tab,
        [scopeLineText()].concat(d && hasGlanceKeys(d) ? [effectiveVerdict(d).text] : ["Status not read"]),
        {key: "more-share"}
      )
    });
    if (d && d.me && d.me.is_admin && !ONLY_TAB) {
      items.push({label: "Feedback log", href: FB_LIST});
    }
    items.push({label: "Docs: Operations", href: BASE + "docs"});
    return items;
  }
  function mountShell() {
    clear(ROOT);
    if (WALL) return;
    var head = el("header", "gl-head");
    var l = el("div", "gl-head-l");
    l.appendChild(el("div", "gl-eyebrow", "Operations"));
    l.appendChild(el("h1", null, ONLY_TAB === "netapp" ? "NetApp" : "VI & NetApp"));
    UI.scope = el("p", "gl-scope num", null, {text: scopeLineText()});
    l.appendChild(UI.scope);
    UI.sitePill = el("span", "gl-chip s-info xs gl-site-pill", null, {hidden: true});
    l.appendChild(UI.sitePill);
    UI.roChip = el("span", "gl-chip s-maint xs gl-ro-chip", [
      el("i", "gl-mark", "\u25CB", {"aria-hidden": "true"}),
      "Read-only"
    ], {title: "Host actions are off (portal_ops_actions is false or you do not have run permission)", hidden: true});
    l.appendChild(UI.roChip);
    head.appendChild(l);

    var r = el("div", "gl-head-r");
    r.appendChild(createSearchBox());
    var gOn = guideOn();
    UI.guideBtn = el("button", "gl-btn", [
      el("i", "gl-act-ic", "\u2139", {"aria-hidden": "true"}),
      el("span", null, null, {text: gOn ? "Guide on" : "Guide off"})
    ], {type: "button", "aria-pressed": gOn ? "true" : "false", title: "Adds plain-word meanings (the dotted words) and steps for someone new to VI"});
    UI.guideBtn.addEventListener("click", function () {
      var on = !guideOn();
      setGuide(on);
      UI.guideBtn.setAttribute("aria-pressed", on ? "true" : "false");
      UI.guideBtn.lastChild.textContent = on ? "Guide on" : "Guide off";
    });
    r.appendChild(UI.guideBtn);
    var helpBtn = el("button", "gl-btn", [
      el("i", "gl-act-ic", "?", {"aria-hidden": "true"}),
      "Help"
    ], {type: "button", title: "How to read this page, in one screen"});
    helpBtn.addEventListener("click", function () { nav({tab: ST.tab, kind: "help", id: "page"}); });
    r.appendChild(helpBtn);
    if (!ONLY_TAB) {
      r.appendChild(el("a", "gl-btn", [
        el("i", "gl-act-ic", "\u25A3", {"aria-hidden": "true"}),
        "TV view"
      ], {href: wallUrl(true), title: "This page for a TV: big, no clicks. Exit brings you back"}));
    }
    UI.pageFb = (window.SAOpsFeedback && typeof window.SAOpsFeedback.button === "function")
      ? window.SAOpsFeedback.button(ROOT, {btnClass: "gl-btn", getLayout: function () { return ST.tab || "overview"; }})
      : null;
    if (UI.pageFb) r.appendChild(UI.pageFb);
    var moreBtn = el("button", "gl-btn", ["More", el("span", "gl-chev", "\u25BE", {"aria-hidden": "true"})], {
      type: "button", title: "Center filter, pause, pins, groups, share, feedback log"
    });
    r.appendChild(menu(moreBtn, moreItems));
    head.appendChild(r);
    UI.reportLinks = el("nav", "gl-report-links", null, {"aria-label": "Reports", hidden: true});
    head.appendChild(UI.reportLinks);
    renderReportLinks();
    ROOT.appendChild(head);

    var tabsRow = el("div", "gl-tabs-row");
    UI.tabsNav = el("nav", "gl-tabs", null, {"aria-label": "Views", role: "tablist"});
    UI.tabBtns = {};
    TABS.forEach(function (t) {
      var lbl = {overview: "Overview", vmware: "VMware", netapp: "NetApp", rightsize: "Right-sizing"}[t];
      var a = el("a", "gl-tab" + (ST.tab === t ? " active" : ""), [el("span", null, null, {text: lbl})], {
        href: "#" + t, role: "tab", "data-tab": t, "aria-selected": ST.tab === t ? "true" : "false", title: "Open " + lbl
      });
      a.addEventListener("click", function (ev) { ev.preventDefault(); nav({tab: t}); });
      UI.tabBtns[t] = a;
      UI.tabsNav.appendChild(a);
    });
    tabsRow.appendChild(UI.tabsNav);
    UI.readSlot = el("div", "gl-read-slot");
    tabsRow.appendChild(UI.readSlot);
    ROOT.appendChild(tabsRow);

    UI.askMarkBar = el("div", "gl-ask-mark-bar", [
      el("span", "gl-ask-mark-txt", ""),
      el("button", "gl-btn sm", "Clear", {type: "button", title: "Clear Ask ACT row marks", on: {click: clearAskMarks}})
    ], {role: "status", "aria-live": "polite", hidden: true});
    ROOT.appendChild(UI.askMarkBar);

    UI.bannerSlot = el("div", "a-strip");
    ROOT.appendChild(UI.bannerSlot);

    UI.panes = {};
    TABS.forEach(function (t) {
      var p = el("section", "a-pane", null, {role: "tabpanel", "data-pane": t, hidden: t !== ST.tab});
      ROOT.appendChild(p);
      UI.panes[t] = p;
    });
  }
  function renderReadSlot() {
    if (!UI.readSlot) return;
    /* a held page says so in the head too: the cue above the list is not in view on the other tabs */
    var held = attnIsHeld();
    if (held && !ST.paused && !ATTN.holdUntil) attnTouchHold();
    var heldLine = "Held while a form is open or members are ticked in Needs attention." +
      (ST.paused ? "" : (" Refreshes by itself at " + hmAt(ATTN.holdUntil) + "."));
    var liveTxt = ST.err ? (held ? "error, held" : "error")
      : ST.paused ? "paused"
        : held ? "held"
          : ("every " + REFRESH_SEC + " s");
    var liveTitle = ST.err
      ? (held ? (ST.err + " " + (ST.paused ? "Auto-refresh is paused (More > Resume). " : "") + heldLine) : ST.err)
      : ST.paused
        ? (held ? ("Auto-refresh is paused (More > Resume). " + heldLine) : "Auto-refresh is paused (More > Resume)")
        : held ? heldLine
          : ("The page reads feeds again every " + REFRESH_SEC + " s (More > Pause)");
    var wrap = el("div", "gl-read-slot", [
      hxHeaderChip(),
      readLine(true),
      el("span", "gl-live" + (ST.err ? " bad" : (ST.paused || held) ? " paused" : ""), [
        el("i", null, null, {"aria-hidden": "true"}),
        liveTxt
      ], {title: liveTitle})
    ]);
    keyParts(wrap);
    patchChildrenByKey(UI.readSlot, wrap, false);
    ST.heldShown = held;
  }
  function renderHeaderState() {
    if (WALL || !UI.scope) return;
    UI.scope.textContent = scopeLineText();
    if (ST.site !== "ALL") {
      clear(UI.sitePill);
      UI.sitePill.appendChild(document.createTextNode("Filter: " + (ST.site === "NONE" ? "No center" : ST.site) + " "));
      var clr = el("button", "gl-site-clr", "\u00D7", {type: "button", "aria-label": "Clear center filter", title: "Show all centers"});
      clr.addEventListener("click", function () { setSite("ALL"); });
      UI.sitePill.appendChild(clr);
      UI.sitePill.hidden = false;
    } else {
      UI.sitePill.hidden = true;
    }
    var d = ST.data;
    if (d && d.me) {
      UI.roChip.hidden = !!(d.me.actions_enabled && d.me.can_run);
      if (UI.pageFb) UI.pageFb.hidden = d.me.can_feedback === false;
    } else {
      UI.roChip.hidden = true;
    }
    /* Tab pills (totals only) */
    var s = (d && d.summary) || {};
    var c = (d && d.counts) || {};
    var nrLen = (d && d.read && Array.isArray(d.read.not_read)) ? d.read.not_read.length : 0;
    var okGood = !!(d && hasGlanceKeys(d) && !ST.err && effectiveVerdict(d).sev === "ok");
    var defs = {
      overview: {
        label: "Overview",
        cnt: !d ? [] : !hasGlanceKeys(d) ? [["notread", "not read"]] : okGood ? [["ok", "all good"]] : [
          c.p1 ? ["crit", c.p1 + " critical"] : null,
          c.p2 ? ["warn", c.p2 + " warnings"] : null,
          nrLen ? ["notread", nrLen + " not read"] : null
        ].filter(Boolean)
      },
      vmware: {label: "VMware", cnt: d ? [["", plural(s.hosts_total || 0, "host") + " \u00B7 " + plural(s.datastores || 0, "datastore")]] : []},
      netapp: {label: "NetApp", cnt: d ? [["", plural(s.aggregates || 0, "aggregate") + " \u00B7 " + plural(s.volumes || 0, "volume")]] : []},
      rightsize: {label: "Right-sizing", cnt: (function () {
        var rc = rightsize("tabCount");
        return rc ? [["", rc.full, rc.short]] : [];
      })()}
    };
    TABS.forEach(function (t) {
      var btn = UI.tabBtns[t];
      if (!btn) return;
      var def = defs[t];
      btn.classList.toggle("active", ST.tab === t);
      btn.setAttribute("aria-selected", ST.tab === t ? "true" : "false");
      var nextBtn = el("a", "", [el("span", null, null, {text: def.label})].concat(def.cnt.map(function (x, i) {
        var kids = x.length >= 3 ? [
          el("span", "gl-cnt-full", null, {text: x[1]}),
          el("span", "gl-cnt-short", null, {text: x[2]})
        ] : [x[1]];
        return el("span", "gl-cnt" + (x[0] ? " s-" + x[0] : "") + (i ? " second" : ""), kids, {"data-vn-key": "tcnt:" + t + ":" + i});
      })));
      keyParts(nextBtn);
      patchChildrenByKey(btn, nextBtn, false);
    });
    renderReadSlot();
    renderReportLinks();

    /* Error / site-reset banners */
    var banners = [];
    if (ST.err) {
      var retry = el("button", "gl-btn sm", "\u21BB Retry now", {type: "button", on: {click: function () { fetchData(true); }}});
      banners.push(el("div", "gl-err-banner", [el("span", null, null, {text: ST.err}), retry], {role: "alert", id: "vn-refresh-err", "data-vn-key": "bn:err"}));
    }
    if (ST.siteResetNote) {
      var dis = el("button", "gl-btn sm", "Dismiss", {type: "button", on: {click: function () { ST.siteResetNote = ""; renderHeaderState(); }}});
      banners.push(el("div", "gl-note-banner", [el("span", null, null, {text: ST.siteResetNote}), dis], {role: "status", id: "vn-site-reset-note", "data-vn-key": "bn:site"}));
    }
    var hxErrMsg = hxError();
    if (hasHide() && hxErrMsg) {
      banners.push(el("div", "gl-err-banner", [
        el("span", null, null, {text: hxErrMsg}),
        HIDE_SRC ? el("button", "gl-btn sm", "\u21BB Retry", {type: "button", on: {click: function () { hxFetchSheet(true); fetchData(true); }}}) : null
      ], {role: "alert", id: "vn-hide-err", "data-vn-key": "bn:hide"}));
    }
    patchChildrenByKey(UI.bannerSlot, el("div", "", banners), false);
    if (document.dispatchEvent && typeof CustomEvent === "function") {
      document.dispatchEvent(new CustomEvent("vi-ops-rendered"));
    }
  }
  function renderPane(t) {
    if (WALL || !UI.panes || !UI.panes[t]) return;
    if (t === "rightsize") {
      rightsize("render", UI.panes.rightsize);
      return;
    }
    if (!ST.data) {
      var msg = ST.err ? ST.err : "Reading live VMware vCenter, NetApp ONTAP, and SolarWinds feeds\u2026";
      var wait = el("div", "a-pane", [el("section", "gl-csec", [el("h2", "gl-h2", ST.err ? "Telemetry unavailable" : "Loading"), el("p", "gl-muted", msg)])]);
      keyParts(wait);
      patchChildrenByKey(UI.panes[t], wait, false);
      return;
    }
    if (t === "overview") renderOverview(UI.panes.overview);
    else if (t === "vmware") renderVmware(UI.panes.vmware);
    else if (t === "netapp") renderNetApp(UI.panes.netapp);
    applyAskMarks(false);
  }
  function renderAll(isLiveRefresh) {
    if (WALL) {
      renderWall();
      if (ST.data) ST.hasRendered = true;
      return;
    }
    /* If selected center vanished, reset to ALL and note it */
    if (ST.data && ST.site !== "ALL" && ST.site !== "NONE") {
      var codes = allCenters(ST.data).map(function (c) { return c.code; });
      if (codes.length && codes.indexOf(ST.site) < 0) {
        ST.siteResetNote = "Selected center " + ST.site + " is no longer present \u2014 showing all centers.";
        ST.site = "ALL";
        rightsize("setSite", "ALL");
      }
    }
    renderHeaderState();
    TABS.forEach(function (t) { if (!isLiveRefresh || t !== "rightsize") renderPane(t); });
    if (sheetState.open && ST.sheetRoute && ST.data) {
      detail(ST.sheetRoute, true);
    }
    if (ST.data) ST.hasRendered = true;
  }
  function setTab(t) {
    if (TABS.indexOf(t) < 0) t = TABS[0];
    ST.tab = t;
    if (!ONLY_TAB) writeLs(LS_TAB, t);
    if (!WALL && UI.panes) {
      if (VMH && VMH.setVmViewClass) VMH.setVmViewClass(t === "vmware");
      TABS.forEach(function (k) {
        UI.panes[k].hidden = k !== t;
        if (UI.tabBtns[k]) {
          UI.tabBtns[k].classList.toggle("active", k === t);
          UI.tabBtns[k].setAttribute("aria-selected", k === t ? "true" : "false");
        }
      });
    }
  }
  function onRoute(r) {
    if (WALL) return;
    var changed = r.tab !== ST.tab;
    setTab(r.tab);
    if (r.tab === "rightsize") {
      closeSheet(false);
      rightsize("render", UI.panes.rightsize);
      rightsize("route", r.kind, r.id);
      return;
    }
    rightsize("route", "", "");
    if (r.tab === "netapp" && (!r.kind || r.kind === "list")) {
      vfRead(r.kind === "list" ? r.id : "");
      if (ST.data) renderPane("netapp");
    }
    if (r.kind && r.kind !== "center" && r.kind !== "list") {
      if (ST.data || r.kind === "help") detail(r, false);
      else ST.sheetRoute = {tab: r.tab, kind: r.kind, id: r.id};
    } else {
      closeSheet(false);
      if (r.kind === "center") {
        var elId = (r.tab === "vmware" ? "vm-" : "na-") + r.id;
        var target = document.getElementById(elId);
        if (target && target.scrollIntoView) target.scrollIntoView({block: "start"});
      } else if (r.kind === "list" && changed) {
        var vl = document.getElementById("vp-vols");
        if (vl && vl.scrollIntoView) vl.scrollIntoView({block: "start"});
      } else if (changed) {
        if (scrollPos[r.tab] === undefined) window.scrollTo(0, 0);
        restoreScroll(r.tab);
      }
    }
  }

  /* ---------- fetching with ETag & sequence ordering ---------- */
  function applyOpsRefresh(res, manual, seq, done, fromTimer) {
    if (seq <= ST.appliedSeq) { done(); return; }
    if (attnIsHeld()) { done(); ATTN.owed = true; return; }
    if (res.notModified) {
      var failedBefore = !!ST.err;
      ST.etag = res.etag;
      ST.err = "";
      ST.dataAtHm = hmNow();
      ST.appliedSeq = seq;
      ATTN.owed = false;
      done();
      if (WALL || failedBefore) renderAll(true);
      else renderHeaderState();
      if (hasHide() && HX.owed) hxFetchSheet(true);
      if (manual) toast("Read again - nothing changed");
      return;
    }
    var prev = {
      data: ST.data, etag: ST.etag, err: ST.err, at: ST.dataAtHm,
      site: ST.site, note: ST.siteResetNote,
      pins: ST.pins, pinsRev: ST.pinsRev, pinsError: ST.pinsError,
      listRev: ATTN.listRev, hxRev: HX.rev
    };
    ST.data = res.doc;
    ST.etag = res.etag;
    ST.err = "";
    ST.dataAtHm = hmNow();
    if (Array.isArray(res.doc.pins)) ST.pins = res.doc.pins;
    if (typeof res.doc.pins_revision === "number") ST.pinsRev = res.doc.pins_revision;
    if (typeof res.doc.pins_error === "string") ST.pinsError = res.doc.pins_error;
    if (res.doc.hx && typeof res.doc.hx.revision === "number") {
      ATTN.listRev = res.doc.hx.revision;
      if (HX.rev !== res.doc.hx.revision) {
        HX.rev = res.doc.hx.revision;
        HX.detailCache = Object.create(null);
        HX.detailMissing = Object.create(null);
      }
    }
    try {
      renderAll(ST.hasRendered);
      if (!WALL && ST.sheetRoute && !sheetState.open) {
        detail(ST.sheetRoute, false);
      } else if (!WALL && String(window.location.hash || "").toLowerCase() === "#whatbreaks") {
        onRoute(parseHash("#whatbreaks"));
      }
    } catch (e) {
      ST.data = prev.data;
      ST.etag = prev.etag;
      ST.err = prev.err;
      ST.dataAtHm = prev.at;
      ST.site = prev.site;
      ST.siteResetNote = prev.note;
      ST.pins = prev.pins;
      ST.pinsRev = prev.pinsRev;
      ST.pinsError = prev.pinsError;
      ATTN.listRev = prev.listRev;
      HX.rev = prev.hxRev;
      throw e;
    }
    ST.appliedSeq = seq;
    ATTN.owed = false;
    done();
    if (GRP.on) grpFetch();
    if (hasHide()) hxFetchSheet(!!HX.owed);
    if (manual && VMH && VMH.onRefresh && ST.hasRendered) VMH.onRefresh(true);
    if (manual) toast("Refreshed VI & NetApp telemetry");
  }
  function fetchData(manual, opts) {
    opts = opts || {};
    var fromTimer = !!opts.fromTimer;
    if (!fromTimer && attnIsHeld()) {
      if (!manual) {
        ATTN.owed = true;
        return;
      }
      attnResetWork(true);
      if (!WALL && ST.data) renderPane("overview");
    }
    var seq = ++ST.reqSeq;
    // The report DB refresh is independent of the ops ETag, including after a Hide save.
    if (seq > 1) rightsize("refresh", true);
    if (!fromTimer) {
      ATTN.settleN += 1;
      ATTN.settleUntil = Date.now() + ATTN_SETTLE_MS;
    }
    ST.inflight += 1;
    ST.fetching = true;
    var finished = false;
    function done() {
      if (finished) return;
      finished = true;
      ST.inflight = Math.max(0, ST.inflight - 1);
      ST.fetching = ST.inflight > 0;
      if (!fromTimer) {
        ATTN.settleN = Math.max(0, ATTN.settleN - 1);
        if (ATTN.settleN === 0) ATTN.settleUntil = 0;
      }
    }
    var headers = {};
    if (ST.etag) headers["If-None-Match"] = ST.etag;
    fetch(SRC, {credentials: "same-origin", headers: headers})
      .then(function (r) {
        if (r.status === 304) {
          return {notModified: true, etag: r.headers.get("ETag") || ST.etag};
        }
        return readResponseJson(r).then(function (doc) {
          if (!r.ok) throw new Error((doc && doc.error) || ("HTTP " + r.status));
          if (!isValidOpsModel(doc)) throw new Error("Empty or invalid ops model response");
          return {notModified: false, doc: doc, etag: r.headers.get("ETag") || ""};
        });
      })
      .then(function (res) {
        if (dragKey) {
          if (ST.pendingRefresh) {
            if (seq <= ST.pendingRefresh.seq) { done(); return; }
            ST.pendingRefresh.done();
          }
          ST.pendingRefresh = {res: res, manual: manual, seq: seq, done: done, fromTimer: fromTimer};
          return;
        }
        applyOpsRefresh(res, manual, seq, done, fromTimer);
      })
      .catch(function (err) {
        done();
        if (seq <= ST.appliedSeq) return;
        if (attnIsHeld()) { ATTN.owed = true; return; }
        ST.err = "Refresh failed " + hmNow() + " - showing data from " + (ST.dataAtHm || "earlier") + " (" + String((err && err.message) || err) + ")";
        try {
          /* everything again from the kept data: "All good" goes, and nothing half drawn stays */
          renderAll(true);
        } catch (e2) {}
      });
  }

  /* ---------- global keyboard & routing listeners ---------- */
  document.addEventListener("click", function () { closeTerms(null); });
  document.addEventListener("keydown", function (ev) {
    if (ev.key !== "Escape") return;
    if (document.querySelector(".gl-term-wrap.open")) {
      closeTerms(null);
      return;
    }
    var askPanel = document.getElementById("ask-panel");
    if (askPanel && !askPanel.hidden) return;
    if (document.querySelector(".gl-menu-wrap.open")) return;
    if (sheetState.open) {
      ev.preventDefault();
      closeSheet(true);
    }
  });
  window.addEventListener("popstate", function () { onRoute(parseHash()); });
  window.addEventListener("hashchange", function () { onRoute(parseHash()); });

  /* ---------- 1.199.0: Hide or ignore objects (shared team list, /api/ops/hide) ---------- */
  var HX_REASONS = [
    ["full", "Full on purpose"],
    ["test", "Test or lab"],
    ["retire", "Being retired"],
    ["ticket", "Known issue, ticket open"],
    ["team", "Another team's"],
    ["copy", "DR copy or vault"],
    ["other", "Other (short note)"]
  ];
  var HX_UNTIL = [
    ["", "No end date"],
    ["1", "1 day"],
    ["7", "1 week"],
    ["30", "30 days"],
    ["90", "90 days"],
    ["date", "Pick a date"]
  ];
  var HX_SCOPES = [
    ["svm", "All volumes on one SVM"],
    ["aggr", "An aggregate and its volumes"],
    ["prefix:vol", "Volumes whose name starts with\u2026"],
    ["prefix:ds", "Datastores whose name starts with\u2026"],
    ["ls", "Load-sharing copies of one SVM root"],
    ["route", "Copies from one center to another"],
    ["snapsvm", "Snapshot findings on one SVM"],
    ["hostcl", "Hosts in one cluster (load and certificate findings)"],
    ["prefix:vm", "VMs whose name starts with\u2026"]
  ];
  var HX_SCOPE_WHAT = {svm: "vol", aggr: "vol", ls: "copy", route: "copy", snapsvm: "snap", hostcl: "host"};
  var HX_KIND_WORD = {aggr: "Aggregate", vol: "Volume", lun: "LUN", ds: "Datastore", copy: "Copy", snap: "Snapshot finding", host: "Host", vm: "VM"};
  var HX_KIND_PLURAL = {aggr: "Aggregates", vol: "Volumes", lun: "LUNs", ds: "Datastores", copy: "Copies (SnapMirror)", snap: "Snapshot findings", host: "Hosts", vm: "VMs"};
  var HX_STAYS = {
    snap: "Only the snapshot finding: the volume stays on the page and in the counts.",
    copy: "Only this copy\u2019s problems: the volumes on both sides stay.",
    host: "Only its load, certificate and SolarWinds findings. \u201CHost down\u201D is never hidden.",
    vm: "Only its locked-VM and old-snapshot problems: the VM stays everywhere else."
  };
  var HX_MAX_BATCH = 100;
  var HX_HIST_PAGE = 30;
  var HX_FOLD_STEP = 50;

  var HX = {
    doc: null,
    rev: 0,
    sheetRev: -1,
    sheetSeq: 0,
    waiters: [],
    loaded: false,
    loading: false,
    loadingUntil: 0,
    owed: false,
    error: "",
    byId: Object.create(null),
    detailCache: Object.create(null),
    detailMissing: Object.create(null),
    detailLoading: Object.create(null),
    tab: "objects",
    filter: "all",
    ticks: Object.create(null),
    ticksRev: null,
    ticksBusy: false,
    ticksErr: "",
    gShown: Object.create(null),
    histLimit: HX_HIST_PAGE,
    ruleDraft: null,
    ruleDraftNeedsChoices: false,
    rulePreview: {key: "", loading: false, error: "", data: null, seq: 0},
    ruleCoverOpen: Object.create(null),
    flashRule: "",
    pop: null,
    lunOpen: Object.create(null),
    dsPrefix: Object.create(null),
    scrollRuleForm: false
  };

  function hasHide() {
    return !!(HIDE_SRC && ST.data && ST.data.hx);
  }
  function hxStorageScope(d) {
    if (!d) return null;
    if (ST.site === "ALL") return (d.counted && d.totals && d.fullest) ? d : null;
    var want = ST.site === "NONE" ? "" : ST.site;
    var ch = centerHealthList(d).filter(function (c) { return (c.code || "") === want; })[0];
    return (ch && ch.counted && ch.totals && ch.fullest) ? ch : null;
  }
  function hxCountedRows(rows, scope, kind) {
    var list = rows || [];
    if (scope && scope.counted && Array.isArray(scope.counted[kind])) {
      var allow = new Set(scope.counted[kind]);
      return list.filter(function (x) { return allow.has(x.id); });
    }
    return list.filter(function (x) { return inSite(x.site) && !isQuiet(x); });
  }
  function hxErrLine(code, msg) {
    var s = String(msg || "");
    if (code && s.indexOf(code) !== 0) return code + ": " + s;
    return s;
  }
  function hxMeta() {
    return (ST.data && ST.data.hx) || {};
  }
  function hxCounts() {
    var m = hxMeta().n || (HX.doc && HX.doc.n) || {};
    return {
      hidden: m.hidden || 0,
      ignored: m.ignored || 0,
      back: m.back || 0,
      pinKept: m.pinKept || 0,
      critKept: m.critKept || 0,
      notCounted: m.notCounted || 0,
      items: m.items || 0,
      rules: m.rules || 0
    };
  }
  function hxError() {
    return String(hxMeta().error || HX.error || "");
  }
  function canHide() {
    return !WALL && !!(hasHide() && ST.data.me && ST.data.me.can_hide && !hxError());
  }
  function hideContact() {
    return (ST.data && ST.data.me && ST.data.me.access_contact) || "your portal administrator";
  }
  function isQuiet(o) {
    return !!(o && o.hx && o.hx.quiet);
  }
  function hxRowCls(o) {
    if (!o || !o.hx) return "";
    if (o.hx.quiet) return " hx-quiet hx-" + (o.hx.mode || "ignore");
    if (o.hx.back) return " hx-back";
    if (o.hx.pinKept) return " hx-pinkept";
    return "";
  }
  function hxRowKey(o) {
    if (!o || !o.hx) return "";
    return ":hx" + (o.hx.mode || "") + (o.hx.quiet ? "q" : o.hx.back ? "b" : o.hx.pinKept ? "p" : o.hx.exception ? "e" : "");
  }
  function hxToday() {
    var t = hxMeta().today || (HX.doc && HX.doc.today) || "";
    if (/^\d{4}-\d{2}-\d{2}$/.test(t)) return t;
    var z = (ST.data && ST.data.zone) || "Europe/Berlin";
    try {
      return new Intl.DateTimeFormat("en-CA", {year: "numeric", month: "2-digit", day: "2-digit", timeZone: z}).format(new Date());
    } catch (e) {
      return new Date().toISOString().slice(0, 10);
    }
  }
  function hxAddDays(iso, days) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(String(iso || ""))) return "";
    var d = new Date(iso + "T12:00:00Z");
    d.setUTCDate(d.getUTCDate() + Number(days || 0));
    return d.toISOString().slice(0, 10);
  }
  function hxDayText(iso) {
    var s = String(iso || "");
    var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(s);
    if (!m) return s || "date unknown";
    var curYear = hxToday().slice(0, 4);
    return Number(m[3]) + " " + MONTHS[Number(m[2]) - 1] + (m[1] !== curYear ? " " + m[1] : "");
  }
  function hxStampText(iso) {
    var s = String(iso || "");
    var day = hxDayText(s);
    var tm = /T(\d{2}:\d{2})/.exec(s) || /\s(\d{2}:\d{2})/.exec(s);
    return tm ? day + " " + tm[1] : day;
  }
  function hxUntilIso(sel, dateVal) {
    if (!sel) return "";
    if (sel === "date") return /^\d{4}-\d{2}-\d{2}$/.test(String(dateVal || "")) ? dateVal : "";
    if (/^\d{4}-\d{2}-\d{2}$/.test(String(sel))) return sel;
    return hxAddDays(hxToday(), Number(sel));
  }
  function hxReturnDateText(untilIso) {
    if (!untilIso) return "no end date";
    var ret = hxAddDays(untilIso, 1);
    return "last day " + hxDayText(untilIso) + (ret ? " \u00B7 returns " + hxDayText(ret) : "");
  }
  function hxEndsSoon(untilIso) {
    if (!untilIso || !/^\d{4}-\d{2}-\d{2}$/.test(untilIso)) return false;
    var td = hxToday();
    return untilIso >= td && untilIso <= hxAddDays(td, 7);
  }
  function hxReasonText(e) {
    if (!e) return "";
    if (e.reason === "other" && e.note) return String(e.note);
    for (var i = 0; i < HX_REASONS.length; i++) {
      if (HX_REASONS[i][0] === e.reason) return HX_REASONS[i][1];
    }
    return e.reason ? String(e.reason) : "No reason";
  }
  function hxModeWord(m) {
    return m === "hide" ? "Hidden" : m === "ignore" ? "Ignored" : "Shown";
  }
  function hxRuleText(r) {
    if (!r) return "";
    var lbl = r.label || r.value || "";
    if (r.scope === "svm") return "All volumes on SVM " + lbl;
    if (r.scope === "aggr") return "Aggregate and its volumes: " + lbl;
    if (r.scope === "ls") return "Load-sharing copies of " + lbl;
    if (r.scope === "route") return "Copies " + String(lbl).replace(">", " to ");
    if (r.scope === "snapsvm") return "Snapshot findings on SVM " + lbl;
    if (r.scope === "hostcl") return "Hosts in cluster " + lbl;
    if (r.scope === "prefix") return (r.what === "ds" ? "Datastores" : r.what === "vm" ? "VMs" : "Volumes") + " starting with " + lbl;
    return String(lbl);
  }
  function hxSrcEntry(state) {
    if (!state || !state.src) return null;
    return HX.byId[state.src] || null;
  }
  function hxSrcLine(state) {
    if (!state) return "";
    var e = hxSrcEntry(state);
    if (!e) {
      if (state.via === "rule") return "Covered by a rule";
      if (state.via === "aggr") return "Inherited from its aggregate";
      if (state.via === "vol") return "Inherited from its volume";
      return state.exception ? "Exception" : hxModeWord(state.mode);
    }
    var by;
    if (state.via === "rule") by = "Rule: " + hxRuleText(e);
    else if (state.via === "aggr") by = "With aggregate " + (e.name || e.label || "");
    else if (state.via === "vol") by = "With volume " + (e.name || e.label || "");
    else by = hxReasonText(e);
    var parts = [by];
    if (e.by) parts.push(e.by);
    if (e.at) parts.push(hxDayText(e.at));
    parts.push(e.until ? "until " + hxDayText(e.until) : "no end date");
    return parts.join(" \u00B7 ");
  }
  function hxObjSev(kind, o) {
    if (!o) return "notread";
    if (kind === "ds") return o.accessible === false ? "crit" : o.stale ? "notread" : (o.sev === "unknown" ? "notread" : (o.sev || "notread"));
    if (kind === "lun") {
      if (o.sev) return o.sev === "unknown" ? "notread" : o.sev;
      var st = String(o.state || "").toLowerCase();
      return st === "online" ? "ok" : (!st || st === "unknown" || st === "state unknown") ? "notread" : "crit";
    }
    return o.stale ? "notread" : (o.sev === "unknown" ? "notread" : (o.sev || "notread"));
  }
  function hxObjWhere(kind, o) {
    if (!o) return "";
    if (kind === "lun") return [o.cluster, o.svm, o.vol || o.vol_name].filter(Boolean).join(" \u00B7 ");
    if (kind === "ds") return [o.site, String(o.vc || "").split(".")[0]].filter(Boolean).join(" \u00B7 ");
    if (kind === "copy") return [o.src_site && o.dst_site ? o.src_site + " to " + o.dst_site : o.site, o.kind || ""].filter(Boolean).join(" \u00B7 ");
    if (kind === "snap") return [o.site, o.cluster, o.svm].filter(Boolean).join(" \u00B7 ");
    if (kind === "host") return [o.site, o.cluster ? "cluster " + o.cluster : ""].filter(Boolean).join(" \u00B7 ");
    if (kind === "vm") return o.where || o.site || "";
    return [o.site, o.cluster, o.svm].filter(Boolean).join(" \u00B7 ");
  }
  function hxHashFor(kind, id, o) {
    if (kind === "lun") return "#netapp/lun/" + encodeURIComponent(id);
    if (kind === "ds") return "#vmware/ds/" + encodeURIComponent(id);
    if (kind === "snap") return "#netapp/vol/" + encodeURIComponent(id);
    if (kind === "copy") return "#netapp/sm/" + encodeURIComponent(id);
    if (kind === "host") return "#vmware/host/" + encodeURIComponent(id);
    if (kind === "vm") {
      var cs = (ST.data && ST.data.causes) || [];
      for (var i = 0; i < cs.length; i++) {
        if (cs[i].hide_target && cs[i].hide_target.kind === "vm" && cs[i].hide_target.id === id) {
          return "#overview/cause/" + encodeURIComponent(cs[i].id);
        }
      }
      var vcs = (ST.data && ST.data.vcenters) || [];
      for (var vi = 0; vi < vcs.length; vi++) {
        var vc = vcs[vi], cls = vc.clusters || [];
        for (var ci = 0; ci < cls.length; ci++) {
          var hs = cls[ci].hosts || [];
          for (var hi = 0; hi < hs.length; hi++) {
            var vms = hs[hi].vms || [];
            for (var mi = 0; mi < vms.length; mi++) {
              var ref = vc.id && vms[mi].id ? vc.id + ":" + encodeURIComponent(vms[mi].id) : "";
              if (ref === id || vms[mi].id === id) {
                return "#vmware/host/" + encodeURIComponent(hs[hi].id || hs[hi].short || hs[hi].name);
              }
            }
          }
        }
      }
      return "#vmware";
    }
    return "#netapp/" + kind + "/" + encodeURIComponent(id);
  }
  function hxIsPinned(kind, id) {
    return kind !== "lun" && pinHas(kind, id);
  }
  function hxIcon(kind) {
    var d = kind === "hide"
      ? "M1.5 8s2.4-4.5 6.5-4.5S14.5 8 14.5 8s-2.4 4.5-6.5 4.5S1.5 8 1.5 8zM8 10a2 2 0 1 0 0-4 2 2 0 0 0 0 4zM2.5 13.5l11-11"
      : kind === "ignore"
        ? "M8 1.5a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13zM4.5 8h7"
        : kind === "back"
          ? "M3 8a5 5 0 1 0 1.5-3.6M3 2.5v2.5h2.5"
          : "M3 5h10M3 8h10M3 11h6";
    return svgEl("svg", {"class": "hx-ic", viewBox: "0 0 16 16", width: 14, height: 14, "aria-hidden": "true"}, [svgEl("path", {d: d})]);
  }
  function hxTag(state) {
    if (!state) return null;
    if (state.exception) {
      return el("span", "hx-tag", [hxIcon("back"), "Exception"], {title: "A rule or parent covers this object, but the team keeps this one shown"});
    }
    if (state.back) {
      return el("span", "hx-tag back", [hxIcon("back"), "Back: critical"], {title: "Hidden or ignored by the team, back on the page and counted because it is critical now"});
    }
    if (state.pinKept) {
      return el("span", "hx-tag pin", [pinIcon(), "Pinned, kept"], {title: "A hide rule matches it, but pinned objects stay on the page"});
    }
    var m = state.mode === "hide" ? "hide" : "ignore";
    return el("span", "hx-tag " + m, [hxIcon(m), hxModeWord(m)], {
      title: m === "hide" ? "Off the page and out of the counts." : "Stays grey on the page and out of the counts."
    });
  }
  function hxRebuildIndex() {
    var m = Object.create(null);
    if (HX.doc) {
      (HX.doc.entries || []).forEach(function (e) { if (e && e.id) m[e.id] = e; });
      (HX.doc.rules || []).forEach(function (r) { if (r && r.id) m[r.id] = r; });
    }
    HX.byId = m;
  }
  function hxCachedObj(kind, idOrName) {
    var direct = HX.detailCache[kind + "|" + idOrName];
    if (direct && direct.object) {
      var obj = Object.assign({}, direct.object);
      if (direct.state) obj.hx = direct.state;
      return obj;
    }
    var keys = Object.keys(HX.detailCache);
    for (var i = 0; i < keys.length; i++) {
      if (keys[i].indexOf(kind + "|") !== 0) continue;
      var hit = HX.detailCache[keys[i]];
      if (hit && hit.object && (hit.object.id === idOrName || hit.object.name === idOrName)) {
        var copy = Object.assign({}, hit.object);
        if (hit.state) copy.hx = hit.state;
        return copy;
      }
    }
    return null;
  }
  function hxFindRow(kind, id) {
    if (!HX.doc || !Array.isArray(HX.doc.rows)) return null;
    for (var i = 0; i < HX.doc.rows.length; i++) {
      var r = HX.doc.rows[i];
      if (r.kind === kind && r.id === id) return r;
    }
    return null;
  }
  function hxWithRowState(kind, id, obj) {
    if (!obj || obj.hx) return obj;
    var row = hxFindRow(kind, id);
    if (row && row.state) return Object.assign({}, obj, {hx: row.state});
    return obj;
  }
  function hxFindObj(kind, id) {
    var d = ST.data, na = (d && d.netapp) || {};
    var i, list;
    if (kind === "vol") {
      list = na.volumes || [];
      for (i = 0; i < list.length; i++) if (list[i].id === id) return hxWithRowState(kind, id, list[i]);
    } else if (kind === "aggr") {
      list = na.aggregates || [];
      for (i = 0; i < list.length; i++) if (list[i].id === id) return hxWithRowState(kind, id, list[i]);
    } else if (kind === "ds") {
      list = (d && d.datastores) || [];
      for (i = 0; i < list.length; i++) if (list[i].id === id) return hxWithRowState(kind, id, list[i]);
    } else if (kind === "copy") {
      list = na.snapmirror || [];
      for (i = 0; i < list.length; i++) {
        if (list[i].id === id) {
          return hxWithRowState(kind, id, Object.assign({}, list[i], {name: list[i].name || ((list[i].src || "") + " \u2192 " + (list[i].dst || "")), site: list[i].dst_site || list[i].src_site || ""}));
        }
      }
    } else if (kind === "snap") {
      list = na.volumes || [];
      for (i = 0; i < list.length; i++) {
        if (list[i].id === id) {
          return hxWithRowState(kind, id, {id: list[i].id, name: list[i].name, site: list[i].site, cluster: list[i].cluster, svm: list[i].svm, sev: list[i].snap_sev || list[i].sev, hx: list[i].snap_hx});
        }
      }
    } else if (kind === "host") {
      var hf = findHost(id);
      if (hf && hf.host) return hxWithRowState(kind, id, hf.host);
    } else if (kind === "lun") {
      list = na.volumes || [];
      for (i = 0; i < list.length; i++) {
        var v = list[i];
        var lrows = Array.isArray(v.lun_rows) ? v.lun_rows : [];
        for (var j = 0; j < lrows.length; j++) {
          if (lrows[j].id === id) {
            return hxWithRowState(kind, id, Object.assign({vol_id: v.id, vol: v.name, cluster: v.cluster, svm: v.svm, site: v.site}, lrows[j]));
          }
        }
      }
    }
    var cached = hxCachedObj(kind, id);
    if (cached) return cached;
    var row = hxFindRow(kind, id);
    if (row) return {kind: row.kind, id: row.id, name: row.name, site: row.site, where: row.where, sev: row.sev, availability: row.availability, hx: row.state};
    return null;
  }

  /* ---------- API calls ---------- */
  function hxFlushWaiters(ok) {
    var ws = HX.waiters.slice();
    HX.waiters = [];
    ws.forEach(function (fn) { try { fn(ok); } catch (e) {} });
  }
  function hxFetchSheet(force, cb) {
    if (!hasHide() || WALL) { if (cb) cb(false); return; }
    var metaRev = hxMeta().revision;
    if (!force && HX.loaded && typeof metaRev === "number" && metaRev === HX.sheetRev) {
      if (cb) cb(true);
      return;
    }
    if (cb) HX.waiters.push(cb);
    if (HX.loading && !force) return;
    var seq = ++HX.sheetSeq;
    HX.loading = true;
    HX.loadingUntil = Date.now() + ATTN_SETTLE_MS;
    HX.owed = false;
    fetch(HIDE_SRC, {credentials: "same-origin", cache: "no-store"})
      .then(function (r) {
        return readResponseJson(r).then(function (doc) { return {ok: r.ok, status: r.status, doc: doc || {}}; });
      })
      .then(function (res) {
        if (seq !== HX.sheetSeq) return;
        HX.loading = false;
        HX.loadingUntil = 0;
        if (attnIsHeld()) {
          HX.owed = true;
          ATTN.owed = true;
          return;
        }
        if (!res.ok) {
          HX.error = res.doc.error || ("SA-HIDE-07: Hide list cannot be read (HTTP " + res.status + ").");
          renderHeaderState();
          if (sheetState.open && ST.sheetRoute && ST.sheetRoute.kind === "hidden") refreshOpenSheet();
          hxFlushWaiters(false);
          return;
        }
        HX.doc = res.doc;
        HX.sheetRev = typeof res.doc.revision === "number" ? res.doc.revision : 0;
        HX.rev = HX.sheetRev;
        HX.error = res.doc.error || "";
        HX.loaded = true;
        hxRebuildIndex();
        renderHeaderState();
        if (ST.data && !WALL) {
          renderPane("overview");
          /* both panes: a tab switch only unhides a pane, it does not draw it again */
          renderPane("netapp");
          renderPane("vmware");
        }
        if (sheetState.open && ST.sheetRoute) {
          if (ST.sheetRoute.kind === "hidden") hxSheetRoute(ST.sheetRoute, ST.sheetRoute.tab, true);
          else if (["vol", "aggr", "ds"].indexOf(ST.sheetRoute.kind) >= 0) refreshOpenSheet();
        }
        hxFlushWaiters(true);
      })
      .catch(function (err) {
        if (seq !== HX.sheetSeq) return;
        HX.loading = false;
        HX.loadingUntil = 0;
        if (attnIsHeld()) {
          HX.owed = true;
          ATTN.owed = true;
          return;
        }
        HX.error = "Hide list cannot be read (" + String((err && err.message) || err) + ").";
        renderHeaderState();
        hxFlushWaiters(false);
      });
  }
  function hxFetchLunDetail(lunId) {
    if (!hasHide() || !lunId) return;
    var key = "lun|" + lunId;
    if (HX.detailCache[key] || HX.detailLoading[key] || HX.detailMissing[key]) return;
    var row = hxFindRow("lun", lunId);
    if (!row || !row.state || !row.state.hidden) return;
    HX.detailLoading[key] = true;
    var url = HIDE_SRC + "?kind=lun&id=" + encodeURIComponent(lunId);
    fetch(url, {credentials: "same-origin", cache: "no-store"})
      .then(function (r) {
        return readResponseJson(r).then(function (doc) { return {ok: r.ok, status: r.status, doc: doc || {}}; });
      })
      .then(function (res) {
        delete HX.detailLoading[key];
        if (!res.ok || !res.doc.object) {
          HX.detailMissing[key] = true;
          return;
        }
        HX.detailCache[key] = {object: res.doc.object, state: res.doc.state || res.doc.object.hx || null, rev: res.doc.revision};
        if (sheetState.open && ST.sheetRoute && ST.sheetRoute.kind === "vol") refreshOpenSheet();
      })
      .catch(function () {
        delete HX.detailLoading[key];
        HX.detailMissing[key] = true;
      });
  }
  function hxUnavailableDetail(kind, idOrName, tab, isRefresh) {
    if (!hasHide() || !idOrName) return false;
    var row = hxFindRow(kind, idOrName);
    if (!row || (row.availability !== "Not found" && row.availability !== "Not read")) return false;
    var obj = {kind: row.kind, id: row.id, name: row.name, site: row.site, where: row.where, sev: row.sev, availability: row.availability, hx: row.state};
    var body = [
      el("p", "gl-muted", row.availability === "Not found" ? "This object was not found in the last successful read. Its saved choice is kept until you bring it back." : "Its source was not read. Its saved choice is kept until the next successful read."),
      hxDetailLine(kind, obj),
      kvList([
        kv("Status", sevChip("notread", row.availability)),
        kv("Where", row.where || row.site || "\u2014")
      ])
    ];
    openSheet({eyebrow: (HX_KIND_WORD[kind] || kind) + " \u00B7 " + (row.site || "no center"), title: row.name || row.id, sev: "notread", sub: row.where || "", crumbs: crumbsFor(tab, row.name || row.id), body: body, isRefresh: isRefresh});
    return true;
  }
  function hxMaybeFetchDetail(kind, id, tab, isRefresh) {
    if (!hasHide() || !id || hxCounts().hidden <= 0) return false;
    var key = kind + "|" + id;
    if (HX.detailMissing[key]) return false;
    if (!HX.loaded || (typeof hxMeta().revision === "number" && HX.sheetRev !== hxMeta().revision)) {
      openSheet({eyebrow: HX_KIND_WORD[kind] || kind, title: id, crumbs: crumbsFor(tab, id), body: [el("p", "gl-muted", "Loading object details\u2026")], isRefresh: isRefresh});
      hxFetchSheet(false, function () {
        if (sheetState.open && ST.sheetRoute && ST.sheetRoute.kind === kind && ST.sheetRoute.id === id) {
          detail(ST.sheetRoute, true);
        }
      });
      return true;
    }
    var row = hxFindRow(kind, id);
    if (!row || !row.state || !row.state.hidden) return false;
    if (HX.detailLoading[key]) {
      openSheet({eyebrow: HX_KIND_WORD[kind] || kind, title: row.name || id, crumbs: crumbsFor(tab, row.name || id), body: [el("p", "gl-muted", "Loading object details\u2026")], isRefresh: isRefresh});
      return true;
    }
    HX.detailLoading[key] = true;
    openSheet({eyebrow: HX_KIND_WORD[kind] || kind, title: row.name || id, crumbs: crumbsFor(tab, row.name || id), body: [el("p", "gl-muted", "Loading object details\u2026")], isRefresh: isRefresh});
    var url = HIDE_SRC + "?kind=" + encodeURIComponent(kind) + "&id=" + encodeURIComponent(id);
    fetch(url, {credentials: "same-origin", cache: "no-store"})
      .then(function (r) {
        return readResponseJson(r).then(function (doc) { return {ok: r.ok, status: r.status, doc: doc || {}}; });
      })
      .then(function (res) {
        delete HX.detailLoading[key];
        if (!res.ok || !res.doc.object) {
          HX.detailMissing[key] = true;
          hxFetchSheet(true);
          fetchData(false);
        } else {
          HX.detailCache[key] = {object: res.doc.object, state: res.doc.state || res.doc.object.hx || null, rev: res.doc.revision};
        }
        if (sheetState.open && ST.sheetRoute && ST.sheetRoute.kind === kind && ST.sheetRoute.id === id) {
          detail(ST.sheetRoute, true);
        }
      })
      .catch(function () {
        delete HX.detailLoading[key];
        HX.detailMissing[key] = true;
        if (sheetState.open && ST.sheetRoute && ST.sheetRoute.kind === kind && ST.sheetRoute.id === id) {
          detail(ST.sheetRoute, true);
        }
      });
    return true;
  }
  function hxPost(payload, opts) {
    opts = opts || {};
    if (!HIDE_SRC) return;
    var batch = payload && (payload.keys || payload.items || payload.ids);
    if (Array.isArray(batch) && batch.length > HX_MAX_BATCH) {
      var bMsg = HX_MAX_BATCH + " at most at once.";
      if (opts.onErr) opts.onErr("SA-HIDE-06", bMsg, 400, {});
      if (!opts.quietErr) toast(hxErrLine("SA-HIDE-06", bMsg));
      return;
    }
    var rev = (payload && typeof payload.revision === "number") ? payload.revision : HX.rev;
    var body = Object.assign({}, payload, {revision: rev});
    fetch(HIDE_SRC, {
      method: "POST",
      credentials: "same-origin",
      cache: "no-store",
      headers: {"Content-Type": "application/json", "X-Portal-Token": csrfToken()},
      body: JSON.stringify(body)
    })
      .then(function (r) {
        return readResponseJson(r).then(function (doc) { return {ok: r.ok, status: r.status, doc: doc || {}}; });
      })
      .then(function (res) {
        if (res.ok) {
          if (typeof res.doc.revision === "number") HX.rev = res.doc.revision;
          HX.error = "";
          HX.detailCache = Object.create(null);
          HX.detailMissing = Object.create(null);
          ST.etag = "";
          if (opts.onOk) opts.onOk(res.doc);
          attnResetWork(true);
          if (!WALL && ST.data) renderPane("overview");
          hxFetchSheet(true);
          fetchData(false);
          var undoMsg = typeof opts.undoMsg === "function" ? opts.undoMsg(res.doc) : opts.undoMsg;
          var okMsg = typeof opts.msg === "function" ? opts.msg(res.doc) : opts.msg;
          if (res.doc.undo_id && undoMsg) {
            var uid = res.doc.undo_id;
            toastUndo(undoMsg, function () {
              hxPost({op: "restore", undo_id: uid}, {msg: "Change undone for the team"});
            });
          } else if (okMsg) {
            toast(okMsg);
          }
          return;
        }
        var code = res.doc.code || "";
        var errMsg = res.doc.error || ("Could not save (HTTP " + res.status + ").");
        if (code === "SA-HIDE-07") {
          HX.error = errMsg;
          renderHeaderState();
        }
        if (opts.onErr) opts.onErr(code, errMsg, res.status, res.doc);
        if (res.status === 409) {
          if (typeof res.doc.revision === "number") HX.rev = res.doc.revision;
          attnResetWork(false);
          if (!WALL && ST.data) renderPane("overview");
          ST.etag = "";
          hxFetchSheet(true);
          fetchData(false);
        }
        if (!opts.quietErr && !(res.status === 409 && opts.quiet409)) toast(hxErrLine(code, errMsg));
      })
      .catch(function (err) {
        var nMsg = "Changes could not be saved (" + String((err && err.message) || err) + ").";
        if (opts.onErr) opts.onErr("SA-HIDE-08", nMsg, 0, {});
        if (!opts.quietErr) toast(nMsg);
      });
  }
  function hxFetchPreview(draft, isRetry) {
    if (!hasHide() || !draft || !draft.scope || !draft.value) {
      HX.rulePreview = {key: "", loading: false, error: "", data: null, seq: HX.rulePreview.seq + 1};
      return;
    }
    var key = [draft.scope, draft.what || "", draft.value, draft.mode || "ignore", draft.crit || "back", HX.rev].join("|");
    if (!isRetry && HX.rulePreview.key === key && (HX.rulePreview.loading || HX.rulePreview.data || HX.rulePreview.error)) return;
    var seq = HX.rulePreview.seq + 1;
    HX.rulePreview = {key: key, loading: true, error: "", data: null, seq: seq};
    hxUpdatePreviewBox();
    fetch(HIDE_SRC, {
      method: "POST",
      credentials: "same-origin",
      cache: "no-store",
      headers: {"Content-Type": "application/json", "X-Portal-Token": csrfToken()},
      body: JSON.stringify({
        revision: HX.rev,
        op: "preview",
        scope: draft.scope,
        what: draft.what || "vol",
        value: draft.value,
        mode: draft.mode || "ignore",
        crit: draft.crit || "back"
      })
    })
      .then(function (r) {
        return readResponseJson(r).then(function (doc) { return {ok: r.ok, status: r.status, doc: doc || {}}; });
      })
      .then(function (res) {
        if (seq !== HX.rulePreview.seq) return;
        if (res.status === 409 && !isRetry && typeof res.doc.revision === "number") {
          HX.rev = res.doc.revision;
          hxFetchPreview(draft, true);
          return;
        }
        if (!res.ok) {
          HX.rulePreview = {key: key, loading: false, error: res.doc.error || ("Preview failed (HTTP " + res.status + ")"), data: null, seq: seq};
        } else {
          HX.rulePreview = {key: key, loading: false, error: "", data: res.doc, seq: seq};
        }
        hxUpdatePreviewBox();
      })
      .catch(function (err) {
        if (seq !== HX.rulePreview.seq) return;
        HX.rulePreview = {key: key, loading: false, error: "Preview failed (" + String((err && err.message) || err) + ")", data: null, seq: seq};
        hxUpdatePreviewBox();
      });
  }
  function hxPreviewContent() {
    var pv = HX.rulePreview;
    if (pv.loading) return [el("span", "gl-muted", "Calculating preview\u2026")];
    if (pv.error) return [el("span", "hx-crit", pv.error)];
    var d = pv.data;
    if (!d) return [el("span", "gl-muted", "Pick a group to preview what it covers.")];
    var kids = [
      el("b", "num", "Covers " + (d.n || 0) + " now" + (d.luns > 0 ? " and " + plural(d.luns, "LUN") + " on them" + (d.luns_critical > 0 ? ", " + d.luns_critical + " critical" : "") : "") + ", and new ones later"),
      el("span", "num gl-muted", [
        (d.critical || 0) + " critical",
        (d.warning || 0) + " warning",
        (d.notread || 0) + " not read",
        (d.ok || 0) + " OK"
      ].join(" \u00B7 ") + (d.pinned ? " \u00B7 " + d.pinned + " pinned (stay on the page)" : "") + (d.exceptions ? " \u00B7 " + d.exceptions + " exception" + (d.exceptions === 1 ? "" : "s") : ""))
    ];
    if (typeof d.overlaps === "number" && d.overlaps > 0) {
      kids.push(el("div", "hx-pv-overlap", "Overlaps existing rules on " + plural(d.overlaps, "object") + " (first saved rule wins)."));
    }
    var sample = Array.isArray(d.sample) ? d.sample.slice(0, 6) : [];
    if (sample.length) {
      var names = sample.map(function (nm) { return el("span", "hx-pv", null, {text: String(nm), title: String(nm)}); });
      if ((d.n || 0) > sample.length) names.push(el("span", "gl-muted num", "+" + ((d.n || 0) - sample.length) + " more"));
      kids.push(el("div", "hx-pv-names", names));
    }
    return kids;
  }
  function hxUpdatePreviewBox() {
    var box = document.getElementById("hx-rule-preview-box");
    if (!box) return;
    clear(box);
    add(box, hxPreviewContent());
    var warnEl = document.getElementById("hx-rule-crit-warn");
    if (warnEl && HX.ruleDraft) {
      var hasCrit = !!(HX.rulePreview.data && HX.rulePreview.data.critical > 0);
      var showWarn = hasCrit && HX.ruleDraft.crit === "back";
      warnEl.hidden = !hasCrit;
      warnEl.className = "hx-means" + (showWarn ? " warn" : "");
      warnEl.textContent = showWarn
        ? "Some matching objects are critical right now, so with the switch on they stay on the page and counted. Turn the switch off to quiet them now."
        : "Some matching objects are critical right now; with the switch off they will stay out of sight even while critical.";
    }
    if (HX.scrollRuleForm && !HX.rulePreview.loading) {
      HX.scrollRuleForm = false;
      hxScrollRuleForm();
    }
  }

  /* ---------- header chip & TV view cues ---------- */
  function hxHeaderChip() {
    if (!hasHide()) return null;
    var n = hxCounts();
    var total = n.hidden + n.ignored;
    var err = hxError();
    var kids = [hxIcon("hide")];
    if (err) {
      kids.push(el("span", "hx-crit-txt", "Hide list unavailable"));
    } else if (total) {
      kids.push(el("span", "num", n.hidden + " hidden"));
      if (n.ignored) kids.push(el("span", "hx-sep num", " \u00B7 " + n.ignored + " ignored"));
    } else {
      kids.push(el("span", null, "Nothing hidden"));
    }
    if (!err && n.critKept > 0) {
      kids.push(" ");
      kids.push(el("span", "hx-dot", null, {"aria-hidden": "true"}));
      kids.push(el("span", "hx-crit-cue num", " " + n.critKept + " critical kept out of sight"));
    }
    kids.push(" ");
    kids.push(el("span", "gl-chev", "\u203A", {"aria-hidden": "true"}));
    var title = err ? err : ("Hidden and ignored by the team: open to review or bring back" + (n.critKept ? " \u00B7 " + n.critKept + " critical kept out of sight" : ""));
    return el("button", "hx-chip" + (err || n.critKept > 0 ? " crit" : ""), kids, {
      type: "button",
      "data-hx-sheet": "objects",
      "data-vn-key": "hx:chip:" + n.hidden + ":" + n.ignored + ":" + n.critKept + (err ? ":err" : ""),
      title: title
    });
  }
  function hxWallCritBanner() {
    if (!hasHide()) return null;
    var n = hxCounts();
    if (!n.critKept) return null;
    return el("div", "hx-wall-crit", [
      el("span", "hx-dot", null, {"aria-hidden": "true"}),
      el("span", "num", n.critKept + " critical kept out of sight (hidden or ignored with Bring back off)")
    ], {role: "alert", "data-vn-key": "hx:wall-crit:" + n.critKept});
  }
  function hxWallSummary() {
    if (!hasHide()) return null;
    var n = hxCounts();
    if (!n.hidden && !n.ignored && !n.notCounted) return null;
    var parts = [];
    if (n.notCounted) parts.push(plural(n.notCounted, "problem") + " not counted");
    parts.push(n.hidden + " hidden");
    parts.push(n.ignored + " ignored");
    return el("div", "hx-wall num", [
      hxIcon("hide"),
      el("span", null, "Not counted on this screen: " + parts.join(" \u00B7 "))
    ], {"data-vn-key": "hx:wall:" + n.hidden + ":" + n.ignored + ":" + n.notCounted});
  }

  /* ---------- row button, detail line, LUN table ---------- */
  function hxRowCell(kind, o) {
    if (!hasHide()) return null;
    var id = o.id || o.name;
    if (o.hx) {
      return el("button", "hx-state-btn", [
        hxTag(o.hx),
        canHide() ? el("span", "hx-car", "\u25BE", {"aria-hidden": "true"}) : null
      ], {
        type: "button",
        "data-hx-open": kind + "|" + id,
        title: hxSrcLine(o.hx) + (canHide() ? " \u00B7 click to change or bring back" : " \u00B7 click for details"),
        "aria-label": o.name + " is " + (o.hx.exception ? "an exception" : o.hx.back ? "back because critical" : o.hx.pinKept ? "pinned, kept" : hxModeWord(o.hx.mode).toLowerCase()) + (canHide() ? " - change or bring back" : " - details"),
        "data-vn-key": "hxbtn:" + kind + ":" + id + ":" + (o.hx.mode || "") + (o.hx.quiet ? "q" : "")
      });
    }
    if (!canHide()) return el("span", "gl-muted", "");
    var isPin = hxIsPinned(kind, id);
    return el("button", "gl-btn sm hx-hide-btn" + (isPin ? " pinned" : ""), [
      hxIcon("hide"),
      el("span", "hx-t", "Hide"),
      el("span", "hx-car", "\u25BE", {"aria-hidden": "true"})
    ], {
      type: "button",
      "data-hx-open": kind + "|" + id,
      "data-vn-key": "hxbtn:" + kind + ":" + id + ":none:" + (isPin ? "p" : "u"),
      "aria-label": "Hide or ignore " + o.name,
      title: isPin ? "Pinned: unpin first or pick Ignore" : "Hide or ignore " + o.name + " for the whole team"
    });
  }
  function hxDetailLine(kind, o) {
    if (!hasHide() || !o) return null;
    var id = o.id || o.name;
    if (o.hx) {
      var st = o.hx;
      var prefix = st.exception ? "Exception: shown and counted. " : st.back ? "Critical, so back on the page and counted. " : st.pinKept ? "Pinned, so kept on the page. " : st.hidden ? "Not on the page. " : st.quiet ? "Grey on the page, not counted. " : "";
      return el("div", "hx-dline " + (st.back ? "back" : st.pinKept ? "pin" : (st.mode || "ignore")), [
        hxTag(st),
        el("span", "hx-dtext", null, {text: prefix + hxSrcLine(st)}),
        canHide() ? el("button", "gl-btn sm", ["Change", el("span", "hx-car", "\u25BE", {"aria-hidden": "true"})], {
          type: "button", "data-hx-open": kind + "|" + id, title: "Change or bring back"
        }) : el("span", "gl-muted hx-ro-inline", "Read-only")
      ], {"data-vn-key": "hx:d:" + (st.mode || "") + (st.quiet ? "q" : "")});
    }
    if (!canHide()) return null;
    var isPin = hxIsPinned(kind, id);
    return el("div", "hx-dline", [
      el("button", "gl-btn sm hx-hide-btn" + (isPin ? " pinned" : ""), [
        hxIcon("hide"),
        el("span", "hx-t", "Hide or ignore"),
        el("span", "hx-car", "\u25BE", {"aria-hidden": "true"})
      ], {type: "button", "data-hx-open": kind + "|" + id, title: isPin ? "Pinned: unpin first or pick Ignore" : "Hide or ignore for the whole team"}),
      el("span", "gl-muted", isPin ? "Pinned: unpin first to hide, or pick Ignore." : "Hide: off the page \u00B7 Ignore: grey, not counted.")
    ], {"data-vn-key": "hx:d:none:" + (isPin ? "p" : "u")});
  }
  function hxHiddenLunsFor(v) {
    var cnt = typeof v.hidden_luns === "number" ? v.hidden_luns : 0;
    if (!cnt || !HX.doc || !Array.isArray(HX.doc.rows)) return [];
    var prefix = String(v.id || "") + ":";
    var out = [];
    HX.doc.rows.forEach(function (r) {
      if (r.kind !== "lun" || !r.state || !r.state.hidden) return;
      if (!prefix || String(r.id || "").indexOf(prefix) !== 0) return;
      var cached = hxCachedObj("lun", r.id);
      if (cached) {
        out.push(cached);
        return;
      }
      var stWord = r.availability === "Not found" ? "not found"
        : (r.availability === "Not read" || r.sev === "unknown") ? "state unknown"
        : r.sev === "ok" ? "online"
        : sevOf(r.sev).word;
      out.push({id: r.id, name: r.name, path: r.where || "", size_text: "", state: stWord, sev: r.sev || "notread", hx: r.state});
    });
    return out;
  }
  function hxLunSection(v) {
    if (!v) return null;
    var vis = Array.isArray(v.lun_rows) ? v.lun_rows : [];
    var hid = hxHiddenLunsFor(v);
    var hidCount = typeof v.hidden_luns === "number" ? v.hidden_luns : 0;
    if (!vis.length && !hidCount) return null;
    var cols = [
      {label: "LUN", cls: "name"},
      {label: "Size", num: true, cls: "c2"},
      {label: "State", cls: "state"}
    ];
    var canExpand = vis.concat(hid).some(function (l) { return l.expand_href; });
    if (canExpand) cols.push({label: "Expand", cls: "gl-lun-x"});
    if (hasHide()) cols.push({label: canHide() ? "Hide" : "Hidden", cls: "hx-col"});
    function lunRow(l) {
      var lv = Object.assign({vol_id: v.id, vol: v.name, cluster: v.cluster, svm: v.svm, site: v.site}, l);
      var stLow = String(l.state || "").toLowerCase();
      var stChip = stLow === "online" ? okMark("Online")
        : (!stLow || stLow === "unknown" || stLow === "state unknown") ? sevChip("notread", "Not read", {cls: "xs"})
        : sevChip(l.sev || "crit", l.state || "Offline", {cls: "xs"});
      var sel = ST.focusLun && ST.focusLun === l.id;
      var trCls = (l.hx && l.hx.quiet ? "hx-quiet" : "") + (sel ? " hx-lun-selected" : "");
      return el("tr", trCls.trim(), [
        el("td", "name", [
          el("span", "gl-name hx-lun-name", null, {text: l.name || l.path || l.id, title: l.path || l.name || l.id}),
          l.path && l.path !== l.name ? el("small", "gl-muted hx-lun-path", null, {text: l.path, title: l.path}) : null
        ]),
        el("td", "num c2", l.size_text || "\u2014"),
        el("td", "state", stChip),
        canExpand ? el("td", "gl-lun-x", l.expand_href ? expandBtn(l, "Expand") : el("span", "gl-muted", "Not offered", {title: l.expand_why || ""})) : null,
        hasHide() ? td("hx-col", hxRowCell("lun", lv)) : null
      ], {"data-vn-key": "lun:" + l.id + hxRowKey(l), "data-hx-lun-id": l.id});
    }
    var subText = " \u00B7 " + vis.length + (hidCount ? " shown, " + hidCount + " hidden" : "");
    var kids = [h3("LUNs on it", el("small", "gl-muted num", subText))];
    if (vis.length) kids.push(table(cols, vis.map(lunRow), {cls: "hx-luns"}));
    else kids.push(el("p", "gl-muted", "All LUNs on this volume are hidden."));
    if (hidCount > 0) {
      var wantOpen = !!HX.lunOpen[v.id] || (ST.focusLun && hid.some(function (l) { return l.id === ST.focusLun; }));
      if (wantOpen) {
        HX.lunOpen[v.id] = true;
        hid.forEach(function (l) { hxFetchLunDetail(l.id); });
      }
      var foldLbl = hidCount + " hidden LUN" + (hidCount === 1 ? "" : "s") + (wantOpen ? " \u2014 hide" : " \u2014 show");
      var fbtn = el("button", "gl-fold", [
        el("span", "pc-chevron", wantOpen ? "\u2304" : "\u203A", {"aria-hidden": "true"}),
        foldLbl
      ], {type: "button", "data-hx-lunfold": v.id, "aria-expanded": wantOpen ? "true" : "false"});
      kids.push(fbtn);
      if (wantOpen) {
        if (hid.length) kids.push(table(cols, hid.map(lunRow), {cls: "hx-luns"}));
        else kids.push(el("p", "gl-muted", "Open Hidden and ignored to view hidden LUNs."));
      }
    }
    return el("section", "gl-sec", kids, {"data-vn-key": "hx:luns:" + v.id + ":" + vis.length + ":" + hidCount + ":" + (HX.lunOpen[v.id] ? "1" : "0")});
  }
  function hxOpenLunVolume(lunId, tab, isRefresh) {
    var volId = "";
    var na = (ST.data && ST.data.netapp) || {};
    var vols = na.volumes || [];
    for (var i = 0; i < vols.length; i++) {
      var ls = Array.isArray(vols[i].lun_rows) ? vols[i].lun_rows : [];
      if (ls.some(function (l) { return l.id === lunId; })) { volId = vols[i].id; break; }
    }
    if (!volId) {
      var parts = String(lunId || "").split(":");
      if (parts.length >= 3) volId = parts.slice(0, 3).join(":");
    }
    if (!volId) {
      return openSheet({title: lunId, crumbs: crumbsFor(tab, lunId), body: el("p", null, "Parent volume not found for this LUN."), isRefresh: isRefresh});
    }
    ST.focusLun = lunId;
    return detailVol(volId, tab, isRefresh);
  }

  /* ---------- shared form (pop-up + Rules tab) ---------- */
  var hxFormSeq = 0;
  function hxForm(opts) {
    opts = opts || {};
    var val0 = Object.assign({mode: "hide", reason: "", note: "", until: "", date: "", crit: "back"}, opts.value || {});
    var fid = "hxf" + (++hxFormSeq);
    var wrap = el("div", "hx-form" + (opts.compact ? " compact" : ""));
    var modes = el("div", "hx-modes", null, {role: "radiogroup", "aria-label": "Hide or ignore"});
    [
      ["hide", "Hide", "Off the page and out of the counts."],
      ["ignore", "Ignore", "Stays grey on the page and out of the counts."]
    ].forEach(function (m) {
      var dis = !!(opts.noHide && m[0] === "hide");
      var inp = el("input", null, null, {type: "radio", name: fid + "m", value: m[0], checked: val0.mode === m[0], disabled: dis});
      modes.appendChild(el("label", "hx-mode" + (val0.mode === m[0] ? " on" : "") + (dis ? " off" : ""), [
        inp,
        el("span", "hx-mode-ic", hxIcon(m[0])),
        el("b", null, m[1]),
        el("small", null, dis ? opts.noHide : m[2])
      ], {title: dis ? opts.noHide : m[2]}));
    });
    if (!opts.modeFixed) wrap.appendChild(modes);

    var rs = el("select", "hx-sel", [el("option", null, null, {value: "", text: "Pick a reason"})].concat(HX_REASONS.map(function (r) {
      return el("option", null, null, {value: r[0], text: r[1], selected: val0.reason === r[0]});
    })), {"aria-label": "Why"});
    rs.value = val0.reason || "";
    var note = el("input", "hx-note", null, {
      type: "text", maxLength: 60, value: val0.note || "",
      placeholder: "Short note (1\u201360 characters)",
      "aria-label": "Short note"
    });
    var untilOpts = opts.needEnd
      ? [["", "Pick an end date"]].concat(HX_UNTIL.filter(function (u) {
          return u[0] && u[0] !== "date" && Number(u[0]) <= (opts.maxDays || 30);
        })).concat([["date", "Pick a date"]])
      : HX_UNTIL;
    var maxDays = opts.maxDays || 30;
    var us = el("select", "hx-sel", untilOpts.map(function (u) {
      return el("option", null, null, {value: u[0], text: u[1], selected: val0.until === u[0]});
    }), {"aria-label": "Until"});
    us.value = val0.until || "";
    var todayIso = hxToday();
    var dateAttrs = {
      type: "date", min: todayIso, value: val0.date || hxAddDays(todayIso, opts.needEnd ? Math.min(14, maxDays) : 14),
      "aria-label": "End date"
    };
    if (opts.needEnd) dateAttrs.max = hxAddDays(todayIso, maxDays);
    var dt = el("input", "hx-date", null, dateAttrs);
    var fDate = el("label", "hx-f hx-f-date", [el("span", "hx-lbl", "End date"), dt]);
    var fNote = el("label", "hx-f hx-f-note", [el("span", "hx-lbl", "Note (for Other)"), note]);
    wrap.appendChild(el("div", "hx-fields", [
      el("label", "hx-f", [el("span", "hx-lbl", "Why"), rs]),
      el("label", "hx-f", [el("span", "hx-lbl", "Until"), us]),
      fDate,
      fNote
    ]));
    var critCb = el("input", null, null, {type: "checkbox", checked: val0.crit !== "stay"});
    var critLbl = opts.worse ? "Bring it back if it gets worse" : "Bring it back if it turns critical";
    wrap.appendChild(el("label", "hx-switch", [
      critCb,
      el("span", "hx-sw", null, {"aria-hidden": "true"}),
      el("span", null, critLbl)
    ], {title: opts.worse ? "On by default: comes back if the problem gets worse" : "On by default: critical objects come back to the page and counts"}));

    var said = el("p", "hx-means");
    wrap.appendChild(said);

    function getVal() {
      var m = wrap.querySelector('input[name="' + fid + 'm"]:checked');
      var untilSel = us.value;
      var iso = hxUntilIso(untilSel, dt.value);
      return {
        mode: opts.modeFixed || (m ? m.value : val0.mode),
        reason: rs.value,
        note: rs.value === "other" ? note.value.trim() : "",
        until: untilSel,
        date: dt.value,
        untilIso: iso,
        crit: critCb.checked ? "back" : "stay"
      };
    }
    function sync() {
      var x = getVal();
      modes.querySelectorAll(".hx-mode").forEach(function (lbl) {
        var inp = lbl.querySelector("input");
        lbl.classList.toggle("on", !!(inp && inp.checked));
      });
      fDate.hidden = x.until !== "date";
      fNote.hidden = x.reason !== "other";
      var parts = [x.mode === "hide" ? "Hide: off the page and out of the counts." : "Ignore: stays grey on the page and out of the counts."];
      if (x.untilIso) parts.push("End date: " + hxReturnDateText(x.untilIso) + ".");
      else parts.push(opts.needEnd ? ("Required: choose an end date within " + maxDays + " days.") : "No end date.");
      if (opts.worse) {
        parts.push(x.crit === "back" ? "Back by itself if it gets worse." : "Stays out of sight even if it gets worse.");
      } else if (opts.critNow) {
        parts.push(x.crit === "back"
          ? "It is critical now: with this switch on, it stays on the page and counted. Turn it off to quiet it now."
          : "It is critical now: with this switch off, it stays out of sight and out of the counts.");
      }
      said.textContent = parts.join(" ");
      said.classList.toggle("warn", !!(!opts.worse && opts.critNow && x.crit === "back"));
      if (opts.onChange) opts.onChange(x);
    }
    wrap.addEventListener("change", sync);
    wrap.addEventListener("input", sync);
    sync();
    return {
      node: wrap,
      value: getVal,
      valid: function () {
        var x = getVal();
        if (!x.reason) return {ok: false, msg: "Pick a reason first.", focus: rs};
        if (x.reason === "other" && (x.note.length < 1 || x.note.length > 60)) {
          return {ok: false, msg: "Enter a short note (1\u201360 characters) for Other.", focus: note};
        }
        if (opts.needEnd) {
          var maxIso = hxAddDays(hxToday(), maxDays);
          if (!x.untilIso || !/^\d{4}-\d{2}-\d{2}$/.test(x.untilIso) || x.untilIso < hxToday() || x.untilIso > maxIso) {
            return {ok: false, msg: opts.endWhy || ("Choose an end date within " + maxDays + " days."), focus: x.until === "date" ? dt : us};
          }
        } else if (x.until === "date" && (!/^\d{4}-\d{2}-\d{2}$/.test(x.date) || x.date < hxToday())) {
          return {ok: false, msg: "Pick a valid end date (today or later).", focus: dt};
        }
        return {ok: true};
      }
    };
  }

  /* ---------- pop-up ("Hide or ignore") ---------- */
  function hxClosePop(restoreFocus, skipOverviewRender) {
    if (!HX.pop) return;
    var p = HX.pop;
    HX.pop = null;
    if (p.el && p.el.parentNode) p.el.parentNode.removeChild(p.el);
    if (!attnIsHeld()) ATTN.holdUntil = 0;
    if (!skipOverviewRender && !WALL && ST.data && p.popOpts && p.popOpts.fromAttn) {
      renderPane("overview");
    }
    if (restoreFocus && p.lastFocus && p.lastFocus.isConnected && p.lastFocus.focus) {
      try { p.lastFocus.focus({preventScroll: true}); } catch (e) {}
    }
  }
  function hxPlacePop(popEl, anchor) {
    var vw = document.documentElement.clientWidth, vh = window.innerHeight;
    var w = Math.min(430, vw - 24);
    popEl.style.width = w + "px";
    var left = 12, top = 12;
    var ph = popEl.offsetHeight || 320;
    if (anchor && anchor.isConnected && anchor.getBoundingClientRect) {
      var r = anchor.getBoundingClientRect();
      left = Math.min(Math.max(12, r.right - w), vw - w - 12);
      top = r.bottom + 6;
      if (top + ph > vh - 8) top = Math.max(8, r.top - ph - 6);
    }
    top = Math.max(8, Math.min(top, Math.max(8, vh - ph - 8)));
    popEl.style.left = left + "px";
    popEl.style.top = top + "px";
  }
  function hxIsBrokenCopyObj(o) {
    if (!o) return false;
    var st = String(o.state || "").toLowerCase().replace("_", "-");
    var hl = String(o.health_label || "").toLowerCase();
    return st === "broken-off" || hl === "broken off";
  }
  function hxOpenPop(anchor, targets, key, popOpts) {
    popOpts = popOpts || {};
    if (HX.pop && key && HX.pop.key === key) { hxClosePop(true); return; }
    if (popOpts.fromAttn && !attnCanStartHold()) return;
    hxClosePop(false, !!popOpts.fromAttn);
    var one = targets.length === 1 ? targets[0] : null;
    var o = one && one.obj;
    var st = o && o.hx;
    var isBackRehide = !!(one && st && st.back);
    var backKeys = (popOpts.keys && popOpts.keys.length) ? popOpts.keys : (isBackRehide ? ((ST.data && ST.data.causes) || []).filter(function (c) {
      return c && c.hide_target && c.hide_target.kind === one.kind && c.hide_target.id === one.id
        && c.hide_policy && c.hide_policy.hide !== "never";
    }).map(function (c) { return c.key; }) : []);
    var pinnedOnes = targets.filter(function (t) { return hxIsPinned(t.kind, t.id); });
    var allSameKind = targets.length > 0 && targets.every(function (t) { return t.kind === targets[0].kind; });
    var staysText = (!one || !st || isBackRehide) && allSameKind && HX_STAYS[targets[0].kind] ? HX_STAYS[targets[0].kind] : "";
    var popEl = el("div", "hx-pop", null, {role: "dialog", "aria-label": "Hide or ignore"});
    var state = {
      el: popEl, anchor: anchor, targets: targets, key: key || "", popOpts: popOpts,
      openRev: (typeof popOpts.openRev === "number") ? popOpts.openRev : HX.rev,
      form: null, confirmUnpin: false, busy: false, error: "", stepMsg: "",
      lastFocus: (document.activeElement && document.activeElement !== document.body) ? document.activeElement : anchor
    };
    HX.pop = state;
    if (popOpts.fromAttn) {
      attnTouchHold();
      popEl.addEventListener("input", function () { attnTouchHold(); attnUpdateHeldText(); });
      popEl.addEventListener("change", function () { attnTouchHold(); attnUpdateHeldText(); });
      if (!WALL && ST.data) {
        renderPane("overview");
        if ((!state.anchor || !state.anchor.isConnected) && key) {
          var reAnchor = document.querySelector('[data-hxa-open="' + CSS.escape(key) + '"]');
          if (reAnchor) state.anchor = anchor = reAnchor;
        }
      }
    }

    function handlePopErr(c, msg, status, doc) {
      setPopBusy(false);
      if (popOpts.fromAttn && status === 409) {
        attnResetWork(false);
        ATTN.notice = {msg: ATTN_CONFLICT_MSG};
        renderPane("overview");
        return;
      }
      if (!popOpts.fromAttn && status === 409 && doc && typeof doc.revision === "number") state.openRev = doc.revision;
      showPopErr(hxErrLine(c, msg));
    }

    function setPopBusy(busy, btn, busyText) {
      state.busy = !!busy;
      var btns = popEl.querySelectorAll(".hx-btns button");
      for (var bi = 0; bi < btns.length; bi++) {
        var b = btns[bi];
        if (busy) {
          if (!b.hasAttribute("data-orig-txt")) b.setAttribute("data-orig-txt", b.textContent || "");
          b.disabled = true;
          if (b === btn && busyText) b.textContent = busyText;
        } else {
          b.disabled = false;
          if (b.hasAttribute("data-orig-txt")) {
            b.textContent = b.getAttribute("data-orig-txt");
            b.removeAttribute("data-orig-txt");
          }
        }
      }
    }

    function showPopErr(msg) {
      state.error = msg;
      var box = popEl.querySelector(".hx-pop-err");
      if (!box) {
        box = el("div", "hx-pop-err", null, {role: "alert"});
        var foot = popEl.querySelector(".hx-foot");
        popEl.insertBefore(box, foot);
      }
      box.textContent = msg;
    }
    function setStepStatus(msg) {
      var box = popEl.querySelector(".hx-pop-status");
      if (!box) {
        box = el("div", "hx-pop-status", null, {role: "status"});
        var foot = popEl.querySelector(".hx-foot");
        popEl.insertBefore(box, foot);
      }
      box.textContent = msg;
    }
    function buildBody() {
      clear(popEl);
      var titleTxt;
      if (targets.length > 1) {
        if (allSameKind) {
          titleTxt = "Hide or ignore " + targets.length + " " + String(HX_KIND_PLURAL[targets[0].kind] || "objects").replace(/ \(.*\)$/, "").toLowerCase();
        } else {
          titleTxt = "Hide or ignore (" + targets.length + ")";
        }
      } else if (one && !st && HX_STAYS[one.kind]) {
        titleTxt = (HX_KIND_WORD[one.kind] || one.kind) + ": hide or ignore";
      } else {
        titleTxt = "Hide or ignore";
      }
      var xBtn = el("button", "hx-x", "\u00D7", {type: "button", "aria-label": "Close", title: "Close (Esc)"});
      xBtn.addEventListener("click", function () { hxClosePop(true); });
      popEl.appendChild(el("div", "hx-pop-h", [el("b", null, titleTxt), xBtn]));

      if (one) {
        var loc = hxObjWhere(one.kind, o);
        popEl.appendChild(el("div", "hx-pop-target", [
          el("div", "hx-pop-n", null, {text: o.name || one.id, title: o.name || one.id}),
          loc ? el("div", "hx-pop-loc", null, {text: (HX_KIND_WORD[one.kind] || one.kind) + " \u00B7 " + loc}) : null
        ]));
      } else {
        var firstNames = targets.slice(0, 3).map(function (t) { return (t.obj && t.obj.name) || t.id; }).join(", ");
        var more = targets.length > 3 ? " +" + (targets.length - 3) + " more" : "";
        popEl.appendChild(el("div", "hx-pop-n", null, {text: targets.length + " objects: " + firstNames + more, title: firstNames + more}));
      }
      if (staysText) popEl.appendChild(el("p", "hx-note hx-stays", staysText));
      if (popOpts.note) popEl.appendChild(el("p", "hx-note", popOpts.note));
      if (popOpts.needEnd && popOpts.endWhy) popEl.appendChild(el("p", "hx-note hx-dated-why", popOpts.endWhy));
      else if (isBackRehide && one && one.kind === "copy" && hxIsBrokenCopyObj(o)) {
        popEl.appendChild(el("p", "hx-note hx-dated-why", "A broken copy needs an end date within 30 days."));
      }

      if (targets.length > HX_MAX_BATCH) {
        popEl.appendChild(el("p", "hx-note back", "Too many objects at once (at most " + HX_MAX_BATCH + " per save). Use a rule to cover a whole group instead."));
        popEl.appendChild(el("div", "hx-btns", [
          el("button", "gl-btn sm hx-go", ["Make a rule", el("span", "gl-chev", "\u203A", {"aria-hidden": "true"})], {
            type: "button", on: {click: function () { hxClosePop(false); HX.tab = "rules"; HX.ruleDraft = {scope: "svm", what: "vol", value: "", mode: "ignore", reason: "", note: "", until: "", date: "", crit: "back", openRev: HX.rev}; nav("#" + (ST.tab || "netapp") + "/hidden/rules"); }}
          }),
          el("button", "gl-btn sm", "Cancel", {type: "button", on: {click: function () { hxClosePop(true); }}})
        ]));
        popEl.appendChild(el("p", "hx-foot", "One shared list for the whole team."));
        hxPlacePop(popEl, anchor);
        return;
      }

      if (state.confirmUnpin) {
        var vSave = state.savedVal;
        popEl.appendChild(el("div", "hx-unpin-steps", [
          el("b", null, "Two steps: unpin, then hide"),
          el("ol", null, [
            el("li", null, "Step 1: Unpin " + plural(pinnedOnes.length, "object") + " for the team."),
            el("li", null, "Step 2: Hide " + plural(targets.length, "object") + " for the team.")
          ]),
          el("p", "hx-note", "If Step 1 succeeds and Step 2 fails, the object stays unpinned and shown on the page. You will see the exact result.")
        ]));
        if (state.stepMsg) popEl.appendChild(el("div", "hx-pop-status", state.stepMsg, {role: "status"}));
        if (state.error) popEl.appendChild(el("div", "hx-pop-err", state.error, {role: "alert"}));
        var go2 = el("button", "gl-btn sm hx-go", state.busy ? "Working\u2026" : "Confirm: unpin then hide", {
          type: "button", disabled: state.busy,
          on: {click: function () { runTwoStepUnpinHide(vSave); }}
        });
        var back2 = el("button", "gl-btn sm", "Back", {
          type: "button", disabled: state.busy,
          on: {click: function () { state.confirmUnpin = false; state.error = ""; state.stepMsg = ""; buildBody(); }}
        });
        var cancel2 = el("button", "gl-btn sm", "Cancel", {
          type: "button", disabled: state.busy,
          on: {click: function () { hxClosePop(true); }}
        });
        popEl.appendChild(el("div", "hx-btns", [go2, back2, cancel2]));
        popEl.appendChild(el("p", "hx-foot", "Requires both Pin and Hide rights."));
        hxPlacePop(popEl, anchor);
        return;
      }

      if (one && st) {
        popEl.appendChild(el("div", "hx-who", [hxTag(st), el("span", null, null, {text: hxSrcLine(st)})]));
        if (st.back) popEl.appendChild(el("p", "hx-note back", "It turned critical, so it is back on the page and counted."));
        if (st.pinKept) popEl.appendChild(el("p", "hx-note", "Pinned objects stay on the page even when a hide rule matches. Unpin it first to let the rule hide it."));
        if (!canHide()) {
          popEl.appendChild(el("p", "hx-note", "You can look, not change. Ask " + hideContact() + " for Hide in Admin > Access."));
          popEl.appendChild(el("div", "hx-btns", [el("button", "gl-btn sm", "Close", {type: "button", on: {click: function () { hxClosePop(true); }}})]));
        } else if (st.via === "rule") {
          popEl.appendChild(el("div", "hx-btns", [
            el("button", "gl-btn sm", ["Open rule", el("span", "gl-chev", "\u203A", {"aria-hidden": "true"})], {
              type: "button", on: {click: function () { hxClosePop(false); HX.tab = "rules"; HX.flashRule = st.src || ""; nav("#" + (ST.tab || "netapp") + "/hidden/rules"); }}
            }),
            el("button", "gl-btn sm hx-go", "Bring back only this one", {
              type: "button", on: {click: function (ev) {
                if (state.busy) return;
                setPopBusy(true, ev.currentTarget, "Saving\u2026");
                hxPost({op: "except", revision: state.openRev, item: {kind: one.kind, id: one.id}, src: st.src}, {
                  quiet409: !!popOpts.fromAttn,
                  undoMsg: "Exception saved: " + o.name + " stays shown",
                  onOk: function () { setPopBusy(false); hxClosePop(true); },
                  onErr: handlePopErr
                });
              }}
            }),
            el("button", "gl-btn sm", "Cancel", {type: "button", on: {click: function () { hxClosePop(true); }}})
          ]));
        } else if (st.via === "aggr" || st.via === "vol") {
          var pLabel = st.via === "aggr" ? "Open aggregate" : "Open volume";
          popEl.appendChild(el("div", "hx-btns", [
            el("button", "gl-btn sm", [pLabel, el("span", "gl-chev", "\u203A", {"aria-hidden": "true"})], {
              type: "button", on: {click: function () {
                var srcE = hxSrcEntry(st);
                var pid = (srcE && srcE.ref) || st.src;
                hxClosePop(false);
                nav("#netapp/" + st.via + "/" + encodeURIComponent(pid));
              }}
            }),
            el("button", "gl-btn sm hx-go", "Bring back only this one", {
              type: "button", on: {click: function (ev) {
                if (state.busy) return;
                setPopBusy(true, ev.currentTarget, "Saving\u2026");
                hxPost({op: "except", revision: state.openRev, item: {kind: one.kind, id: one.id}, src: st.src}, {
                  quiet409: !!popOpts.fromAttn,
                  undoMsg: "Exception saved: " + o.name + " stays shown",
                  onOk: function () { setPopBusy(false); hxClosePop(true); },
                  onErr: handlePopErr
                });
              }}
            }),
            el("button", "gl-btn sm", "Cancel", {type: "button", on: {click: function () { hxClosePop(true); }}})
          ]));
        } else if (st.exception) {
          popEl.appendChild(el("p", "hx-note", "This object is kept visible as an exception. Bring back removes the exception so the rule or parent applies again."));
          popEl.appendChild(el("div", "hx-btns", [
            el("button", "gl-btn sm hx-go", [hxIcon("back"), "Bring back"], {
              type: "button", on: {click: function (ev) {
                if (state.busy) return;
                setPopBusy(true, ev.currentTarget, "Working\u2026");
                hxPost({op: "remove", revision: state.openRev, ids: [st.src]}, {
                  quiet409: !!popOpts.fromAttn,
                  undoMsg: "Exception removed for " + o.name,
                  onOk: function () { setPopBusy(false); hxClosePop(true); },
                  onErr: handlePopErr
                });
              }}
            }),
            el("button", "gl-btn sm", "Cancel", {type: "button", on: {click: function () { hxClosePop(true); }}})
          ]));
        } else {
          var eObj = hxSrcEntry(st) || {};
          var isPinEdit = hxIsPinned(one.kind, one.id);
          var copyBrokenEdit = one.kind === "copy" && hxIsBrokenCopyObj(o);
          var canRefreshBaseline = !!(backKeys.length || eObj.baseline);
          var useWorse = !!(popOpts.worse || (isBackRehide && canRefreshBaseline) || (!isBackRehide && eObj.baseline));
          var fEdit = hxForm({
            compact: true,
            critNow: hxObjSev(one.kind, o) === "crit" && !useWorse,
            worse: useWorse,
            needEnd: copyBrokenEdit || !!popOpts.needEnd,
            maxDays: copyBrokenEdit ? 30 : (popOpts.maxDays || 30),
            endWhy: copyBrokenEdit ? "A broken copy needs an end date within 30 days." : (popOpts.endWhy || ""),
            noHide: isPinEdit ? "Pinned: unpin first" : "",
            value: {
              mode: eObj.mode || st.mode || "ignore",
              reason: eObj.reason || "",
              note: eObj.note || "",
              until: eObj.until ? "date" : "",
              date: eObj.until || "",
              crit: eObj.crit || "back"
            }
          });
          state.form = fEdit;
          popEl.appendChild(fEdit.node);
          if (one.kind === "aggr") {
            popEl.appendChild(el("p", "hx-note", "Hiding an aggregate hides its volumes too. Ignoring it keeps its volumes counted."));
          }
          if (state.error) popEl.appendChild(el("div", "hx-pop-err", state.error, {role: "alert"}));
          var btnsE = [
            el("button", "gl-btn sm hx-go", "Save changes", {
              type: "button", on: {click: function (ev) {
                if (state.busy) return;
                var chk = fEdit.valid();
                if (!chk.ok) { showPopErr(chk.msg); if (chk.focus) chk.focus.focus(); return; }
                var v = fEdit.value();
                var payload;
                if (isBackRehide) {
                  payload = {op: "set", revision: state.openRev, mode: v.mode, reason: v.reason, note: v.note, until: v.untilIso, crit: v.crit};
                  if (backKeys.length) payload.keys = backKeys;
                  else payload.items = [{kind: one.kind, id: one.id}];
                } else {
                  payload = {op: "edit", revision: state.openRev, id: st.src, mode: v.mode, reason: v.reason, note: v.note, until: v.untilIso, crit: v.crit};
                }
                setPopBusy(true, ev.currentTarget, "Saving\u2026");
                hxPost(payload, {
                  quiet409: !!popOpts.fromAttn,
                  undoMsg: "Saved changes for " + o.name,
                  onOk: function () { setPopBusy(false); hxClosePop(true); },
                  onErr: handlePopErr
                });
              }}
            }),
            el("button", "gl-btn sm", [hxIcon("back"), "Bring back"], {
              type: "button", on: {click: function (ev) {
                if (state.busy) return;
                setPopBusy(true, ev.currentTarget, "Working\u2026");
                hxPost({op: "remove", revision: state.openRev, ids: [st.src]}, {
                  quiet409: !!popOpts.fromAttn,
                  undoMsg: "Brought back " + o.name,
                  onOk: function () { setPopBusy(false); hxClosePop(true); },
                  onErr: handlePopErr
                });
              }}
            })
          ];
          if (isPinEdit && canPin() && canHide()) {
            btnsE.push(el("button", "gl-btn sm", [pinIcon(), "Unpin and hide"], {
              type: "button", title: "Two steps: unpin first, then hide",
              on: {click: function () {
                var chk = fEdit.valid();
                if (!chk.ok) { showPopErr(chk.msg); if (chk.focus) chk.focus.focus(); return; }
                state.savedVal = Object.assign({}, fEdit.value(), {mode: "hide"});
                state.confirmUnpin = true;
                state.error = "";
                buildBody();
              }}
            }));
          }
          btnsE.push(el("button", "gl-btn sm", "Cancel", {type: "button", on: {click: function () { hxClosePop(true); }}}));
          popEl.appendChild(el("div", "hx-btns", btnsE));
        }
      } else {
        var anyCrit = targets.some(function (t) { return hxObjSev(t.kind, t.obj) === "crit"; });
        var fNew = hxForm({
          compact: targets.length > 1,
          critNow: anyCrit && !popOpts.worse,
          worse: !!popOpts.worse,
          needEnd: !!popOpts.needEnd,
          maxDays: popOpts.maxDays || 30,
          endWhy: popOpts.endWhy || "",
          value: {mode: pinnedOnes.length ? "ignore" : "hide", crit: "back"},
          noHide: pinnedOnes.length ? "Pinned: unpin first" : ""
        });
        state.form = fNew;
        popEl.appendChild(fNew.node);
        if (targets.some(function (t) { return t.kind === "aggr"; })) {
          popEl.appendChild(el("p", "hx-note", "Hiding an aggregate hides its volumes too. Ignoring it keeps its volumes counted."));
        }
        if (pinnedOnes.length && !canPin()) {
          popEl.appendChild(el("p", "hx-note", "To unpin and hide, you need both Pin and Hide rights. Pick Ignore instead, or ask " + hideContact() + " for Pin access."));
        }
        if (state.error) popEl.appendChild(el("div", "hx-pop-err", state.error, {role: "alert"}));
        var btnsN = [
          el("button", "gl-btn sm hx-go", "Save for the team", {
            type: "button", on: {click: function (ev) {
              if (state.busy) return;
              var chk = fNew.valid();
              if (!chk.ok) { showPopErr(chk.msg); if (chk.focus) chk.focus.focus(); return; }
              var v = fNew.value();
              if (v.mode === "hide" && pinnedOnes.length) { showPopErr("Pinned objects cannot be hidden: unpin first or pick Ignore."); return; }
              var payload = {
                op: "set",
                revision: state.openRev,
                mode: v.mode, reason: v.reason, note: v.note, until: v.untilIso, crit: v.crit
              };
              if (popOpts.keys && popOpts.keys.length) payload.keys = popOpts.keys;
              else payload.items = targets.map(function (t) { return {kind: t.kind, id: t.id}; });
              setPopBusy(true, ev.currentTarget, "Saving\u2026");
              hxPost(payload, {
                quiet409: !!popOpts.fromAttn,
                undoMsg: (v.mode === "hide" ? "Hidden" : "Ignored") + " for the team: " + (one ? o.name : targets.length + " objects"),
                onOk: function () {
                  setPopBusy(false);
                  if (targets.length > 1) TICK = {};
                  hxClosePop(true);
                },
                onErr: handlePopErr
              });
            }}
          })
        ];
        if (pinnedOnes.length && canPin() && canHide()) {
          btnsN.push(el("button", "gl-btn sm", [pinIcon(), "Unpin and hide"], {
            type: "button", title: "Two steps: unpin first, then hide",
            on: {click: function () {
              var chk = fNew.valid();
              if (!chk.ok) { showPopErr(chk.msg); if (chk.focus) chk.focus.focus(); return; }
              state.savedVal = Object.assign({}, fNew.value(), {mode: "hide"});
              state.confirmUnpin = true;
              state.error = "";
              buildBody();
            }}
          }));
        }
        btnsN.push(el("button", "gl-btn sm", "Cancel", {type: "button", on: {click: function () { hxClosePop(true); }}}));
        popEl.appendChild(el("div", "hx-btns", btnsN));
      }
      popEl.appendChild(el("p", "hx-foot", "One list for the whole team \u00B7 e-mail reports still list these objects."));
      hxPlacePop(popEl, anchor);
    }

    function runTwoStepUnpinHide(vSave) {
      if (state.busy) return;
      state.busy = true;
      state.error = "";
      state.stepMsg = "Step 1 of 2: Unpinning\u2026";
      buildBody();
      var pinItems = pinnedOnes.map(function (t) { return {kind: t.kind, id: t.id}; });
      pinPost({op: "remove", items: pinItems}, function () {
        state.stepMsg = "Step 1 done (unpinned). Step 2 of 2: Hiding\u2026";
        setStepStatus(state.stepMsg);
        var step2 = {
          op: "set",
          revision: state.openRev,
          mode: "hide",
          reason: vSave.reason,
          note: vSave.note,
          until: vSave.untilIso,
          crit: vSave.crit
        };
        if (popOpts.keys && popOpts.keys.length) step2.keys = popOpts.keys;
        else if (isBackRehide && backKeys.length) step2.keys = backKeys;
        else step2.items = targets.map(function (t) { return {kind: t.kind, id: t.id}; });
        hxPost(step2, {
          quietErr: true,
          quiet409: !!popOpts.fromAttn,
          undoMsg: "Unpinned and hidden: " + (one ? o.name : targets.length + " objects"),
          onOk: function () {
            state.busy = false;
            if (targets.length > 1) TICK = {};
            hxClosePop(true);
          },
          onErr: function (code, msg, status, doc) {
            state.busy = false;
            if (popOpts.fromAttn && status === 409) {
              attnResetWork(false);
              ATTN.notice = {msg: ATTN_CONFLICT_MSG};
              renderPane("overview");
              return;
            }
            if (!popOpts.fromAttn && status === 409 && doc && typeof doc.revision === "number") state.openRev = doc.revision;
            state.stepMsg = "Step 1 done (unpinned). Step 2 failed.";
            state.error = "Unpinned, but Hide failed (" + hxErrLine(code, msg) + "). The object stays unpinned and shown on the page.";
            buildBody();
            if (!popOpts.fromAttn) fetchData(false);
          }
        });
      }, function (status, msg) {
        state.busy = false;
        state.stepMsg = "";
        state.error = "Could not unpin (" + msg + "). Nothing was hidden; the object stays pinned and shown.";
        buildBody();
      });
    }

    document.body.appendChild(popEl);
    buildBody();
    var first = popEl.querySelector(".hx-mode.on input:not(:disabled), select, button.hx-go, button");
    if (first) first.focus({preventScroll: true});
  }

  /* ---------- B's rule bar ("Make these N a rule ›") ---------- */
  function hxChoices() {
    return (HX.doc && Array.isArray(HX.doc.choices)) ? HX.doc.choices : [];
  }
  function hxFindChoice(scope, what, value) {
    var list = hxChoices();
    for (var i = 0; i < list.length; i++) {
      var c = list[i];
      if (c.scope === scope && c.value === value && (!what || c.what === what)) return c;
    }
    return null;
  }
  function hxScrollRuleForm() {
    var rf = document.getElementById("hx-rule-form-wrap");
    if (rf && rf.scrollIntoView) rf.scrollIntoView({block: "start"});
  }
  function hxOpenRulePrefill(scope, what, value, tab) {
    HX.tab = "rules";
    HX.ruleDraft = {scope: scope, what: what || HX_SCOPE_WHAT[scope] || "vol", value: value, mode: "ignore", reason: "", note: "", until: "", date: "", crit: "back", editId: "", openRev: HX.rev};
    HX.ruleDraftNeedsChoices = !HX.loaded;
    HX.rulePreview = {key: "", loading: false, error: "", data: null, seq: HX.rulePreview.seq + 1};
    HX.scrollRuleForm = true;
    nav("#" + (tab || ST.tab || "netapp") + "/hidden/rules");
    hxScrollRuleForm();
    hxFetchPreview(HX.ruleDraft);
  }
  function hxFilterRuleBar() {
    if (!canHide() || !HX.doc) return null;
    if (VF.state || VF.capacity) return null;
    var globalFiltered = ST.site !== "ALL";
    var localSite = VF.site || (globalFiltered ? ST.site : "");
    var cand = null;
    if (VF.aggr && !VF.svm && !VF.q) {
      var cAg = hxFindChoice("aggr", "", VF.aggr);
      if (cAg) cand = cAg;
    } else if (VF.svm && !VF.aggr && !VF.q) {
      var cSvm = hxFindChoice("svm", "vol", VF.svm);
      if (cSvm) {
        if (!localSite) cand = cSvm;
        else {
          var allInSite = ((ST.data.netapp || {}).volumes || []).filter(function (v) { return v.svm === VF.svm; }).every(function (v) { return v.site === localSite; });
          if (allInSite && cSvm.n === ((ST.data.netapp || {}).volumes || []).filter(function (v) { return v.svm === VF.svm; }).length) cand = cSvm;
        }
      }
    } else if (VF.q && !VF.aggr && !VF.svm && !localSite) {
      var cPf = hxFindChoice("prefix", "vol", VF.q);
      if (cPf) cand = cPf;
    }
    if (!cand) return null;
    var label = cand.scope === "aggr" ? ("Aggregate " + cand.label) : cand.scope === "svm" ? ("SVM " + cand.label) : ("Name starts with " + cand.label);
    return el("div", "hx-rulebar", [
      el("span", "hx-rbar-txt", [
        el("b", null, label),
        el("span", "gl-muted", " \u00B7 Rules cover objects added later too.")
      ]),
      el("button", "gl-btn sm hx-rbar-btn", [
        hxIcon("hide"),
        el("span", null, "Make these " + cand.n + " a rule"),
        el("span", "gl-chev", "\u203A", {"aria-hidden": "true"})
      ], {
        type: "button",
        "data-vn-key": "hx:rbar:" + cand.scope + ":" + (cand.what || "") + ":" + cand.value,
        on: {click: function () { hxOpenRulePrefill(cand.scope, cand.what, cand.value, "netapp"); }}
      })
    ], {"data-vn-key": "hx:rulebar:" + cand.scope + ":" + (cand.what || "") + ":" + cand.value});
  }
  function hxDsRuleBar(dss) {
    if (!canHide() || !HX.doc) return null;
    var key = (dss && dss[0] && dss[0].site) || "ALL";
    function livePrefixes() {
      var allDs = (ST.data && Array.isArray(ST.data.datastores)) ? ST.data.datastores : (dss || []);
      var siteDs = key === "ALL" ? allDs : allDs.filter(function (d) { return d && d.site === key; });
      return hxChoices().filter(function (c) {
        if (c.scope !== "prefix" || c.what !== "ds") return false;
        return !siteDs.length || siteDs.some(function (d) { return String(d.name || "").indexOf(c.value) === 0; });
      });
    }
    var prefixes = livePrefixes();
    if (!prefixes.length) return null;
    var curVal = HX.dsPrefix[key] || (prefixes.length === 1 ? prefixes[0].value : "");
    var curChoice = prefixes.filter(function (p) { return p.value === curVal; })[0] || null;
    var sel = el("select", "hx-sel hx-ds-pref-sel", [el("option", null, null, {value: "", text: "Pick datastore name start\u2026"})].concat(prefixes.map(function (c) {
      return el("option", null, null, {value: c.value, text: c.label + " \u00B7 " + c.n + " datastores" + (c.where ? " \u00B7 " + c.where : ""), selected: c.value === curVal});
    })), {"aria-label": "Datastore name start for a rule"});
    sel.value = curVal;
    var btn = el("button", "gl-btn sm hx-rbar-btn", [
      hxIcon("hide"),
      el("span", null, curChoice ? ("Make these " + curChoice.n + " a rule") : "Make a rule"),
      el("span", "gl-chev", "\u203A", {"aria-hidden": "true"})
    ], {
      type: "button",
      disabled: !curChoice,
      title: "Opens the Rules tab with this datastore prefix prefilled",
      on: {click: function () {
        var chosen = livePrefixes().filter(function (p) { return p.value === sel.value; })[0];
        if (chosen) hxOpenRulePrefill("prefix", "ds", chosen.value, "vmware");
      }}
    });
    sel.addEventListener("change", function () {
      HX.dsPrefix[key] = sel.value;
      var chosen = livePrefixes().filter(function (p) { return p.value === sel.value; })[0] || null;
      btn.disabled = !chosen;
      btn.querySelector("span").textContent = chosen ? ("Make these " + chosen.n + " a rule") : "Make a rule";
    });
    return el("div", "hx-rulebar hx-ds-rulebar", [
      el("span", "hx-rbar-txt", [el("b", null, "Datastore rule"), el("span", "gl-muted", " \u00B7 pick a name start")]),
      sel,
      btn
    ], {"data-vn-key": "hx:dsrbar:" + key});
  }

  /* ---------- the single "Hidden and ignored" sheet ---------- */
  function hxCompareTable() {
    var cols = [
      {label: "Where", cls: "hx-vs-w"},
      {label: "Show", cls: "hx-vs-c"},
      {label: "Ignore", cls: "hx-vs-c"},
      {label: "Hide", cls: "hx-vs-c"}
    ];
    var data = [
      ["Lists and tables", "Normal", "Shown grey", "Not shown"],
      ["Tiles and To fix", "Counted", "Not counted", "Not counted"],
      ["TV view", "Counted", "Not counted", "Not shown"],
      ["Pinned objects", "Allowed", "Allowed, grey", "Unpin first"]
    ];
    return el("div", "hx-vs-wrap", [
      el("h3", "gl-h3 hx-vsh", "Hide vs Ignore: what counts where"),
      table(cols, data.map(function (r) {
        return el("tr", "", r.map(function (txt, idx) { return el("td", idx ? "hx-vs-c" : "hx-vs-w", txt); }));
      }), {cls: "hx-vs"}),
      el("p", "hx-email-note", [el("b", null, "E-mail reports still list these objects.")])
    ], {"data-vn-key": "hx:vs"});
  }
  function hxObjectsTab() {
    var rows = (HX.doc && Array.isArray(HX.doc.rows)) ? HX.doc.rows : [];
    var n = hxCounts();
    var critN = rows.filter(function (r) { return r.state && (r.state.back || r.state.critKept); }).length;
    var soonN = rows.filter(function (r) { var e = hxSrcEntry(r.state); return e && hxEndsSoon(e.until); }).length;
    var fl = [
      ["all", "All", rows.length],
      ["hidden", "Hidden", n.hidden],
      ["ignored", "Ignored", n.ignored],
      ["crit", "Critical", critN],
      ["soon", "Ends soon", soonN]
    ];
    var barEl = el("div", "hx-filters", fl.map(function (f) {
      var on = HX.filter === f[0];
      return el("button", "vp-chip" + (on ? " on" : "") + (f[0] === "crit" && n.critKept ? " crit" : ""), [
        el("span", null, f[1]),
        el("b", "num", String(f[2] || 0))
      ], {
        type: "button", "data-hx-filter": f[0], "aria-pressed": on ? "true" : "false",
        title: f[0] === "soon" ? "Ends in the next 7 days" : ("Show " + f[1].toLowerCase())
      });
    }));

    var filtered = rows.filter(function (r) {
      var st = r.state || {};
      var e = hxSrcEntry(st);
      if (HX.filter === "hidden") return !!st.hidden;
      if (HX.filter === "ignored") return !!(st.quiet && !st.hidden);
      if (HX.filter === "crit") return !!(st.back || st.critKept);
      if (HX.filter === "soon") return !!(e && hxEndsSoon(e.until));
      return true;
    }).sort(function (a, b) {
      var sa = a.state || {}, sb = b.state || {};
      var ra = sa.critKept ? 0 : sa.back ? 1 : sa.hidden ? 2 : sa.quiet ? 3 : 4;
      var rb = sb.critKept ? 0 : sb.back ? 1 : sb.hidden ? 2 : sb.quiet ? 3 : 4;
      return ra - rb || String(a.name || a.id).localeCompare(String(b.name || b.id));
    });

    var out = [barEl];
    var sel = Object.keys(HX.ticks).filter(function (k) { return HX.ticks[k]; });
    if (canHide() && sel.length) {
      var selOver = sel.length > HX_MAX_BATCH;
      out.push(el("div", "vp-tickbar hx-tickbar", [
        el("b", "num", sel.length + " ticked"),
        selOver ? el("span", "attn-limit", HX_MAX_BATCH + " at most at once") : null,
        HX.ticksErr ? el("span", "hx-crit", HX.ticksErr, {role: "alert"}) : null,
        el("button", "gl-btn sm hx-go", [hxIcon("back"), HX.ticksBusy ? "Working\u2026" : "Bring back " + sel.length], {
          type: "button", disabled: selOver || HX.ticksBusy,
          on: {click: function () {
            var curSel = Object.keys(HX.ticks).filter(function (k) { return HX.ticks[k]; });
            if (HX.ticksBusy || !curSel.length || curSel.length > HX_MAX_BATCH) return;
            HX.ticksBusy = true;
            HX.ticksErr = "";
            refreshOpenSheet();
            var sendRev = (typeof HX.ticksRev === "number") ? HX.ticksRev : HX.rev;
            hxPost({op: "remove", revision: sendRev, ids: curSel}, {
              quiet409: true,
              undoMsg: "Brought back " + plural(curSel.length, "entry", "entries"),
              onOk: function () { HX.ticksBusy = false; HX.ticksErr = ""; HX.ticksRev = null; HX.ticks = Object.create(null); },
              onErr: function (code, msg, status) {
                HX.ticksBusy = false;
                if (status === 409) {
                  HX.ticks = Object.create(null);
                  HX.ticksRev = null;
                  HX.ticksErr = ATTN_CONFLICT_MSG;
                } else {
                  HX.ticksErr = hxErrLine(code, msg);
                }
                refreshOpenSheet();
              }
            });
          }}
        }),
        el("button", "gl-btn sm", "Clear", {type: "button", disabled: HX.ticksBusy, on: {click: function () { HX.ticks = Object.create(null); HX.ticksRev = null; HX.ticksErr = ""; refreshOpenSheet(); }}})
      ], {role: "status", "data-vn-key": "hx:otick"}));
    } else if (canHide() && HX.ticksErr) {
      out.push(el("div", "hx-pop-err", HX.ticksErr, {role: "alert", "data-vn-key": "hx:otickerr"}));
    }

    var groups = ["aggr", "vol", "lun", "ds", "copy", "snap", "host", "vm"];
    groups.forEach(function (gk) {
      var gr = filtered.filter(function (r) { return r.kind === gk; });
      if (!gr.length) return;
      var limit = HX.gShown[gk] || 8;
      var slice = gr.slice(0, limit);
      out.push(el("div", "hx-ghead", [el("h3", null, HX_KIND_PLURAL[gk]), el("span", "gl-muted num", String(gr.length))]));
      out.push(el("div", "hx-list", slice.map(function (r) {
        var rKind = r.kind, rId = r.id;
        function liveRow() { return hxFindRow(rKind, rId) || r; }
        var st = r.state || {};
        var e = hxSrcEntry(st) || {};
        var isDirect = st.via === "item" && !!st.src;
        var availChip = r.availability === "Not found" ? sevChip("notread", "Not found", {cls: "xs"})
          : r.availability === "Not read" ? sevChip("notread", "Not read", {cls: "xs"}) : null;
        var acts = [];
        if (canHide()) {
          if (st.via !== "rule" && st.via !== "aggr" && st.via !== "vol" && st.src && !st.exception) {
            var nextCrit = (e.crit || "back") === "back" ? "stay" : "back";
            var critBtnLbl = nextCrit === "stay" ? (e.baseline ? "Back if worse" : "Back if critical") : "Stays if critical";
            acts.push(el("button", "hx-critbtn" + (nextCrit === "stay" ? " on" : ""), [
              el("span", "hx-sw", null, {"aria-hidden": "true"}),
              el("span", null, critBtnLbl)
            ], {
              type: "button", "aria-pressed": nextCrit === "stay" ? "true" : "false",
              on: {click: function () {
                var cr = liveRow(), cst = cr.state || {}, ce = hxSrcEntry(cst) || {};
                if (!cst.src) return;
                var nCrit = (ce.crit || "back") === "back" ? "stay" : "back";
                hxPost({op: "edit", id: cst.src, mode: ce.mode || cst.mode, reason: ce.reason, note: ce.note || "", until: ce.until || "", crit: nCrit}, {
                  undoMsg: nCrit === "back" ? "Comes back when critical" : "Stays out of sight when critical"
                });
              }}
            }));
          }
          if (st.via === "rule") {
            acts.push(el("button", "gl-btn sm", ["Rule", el("span", "gl-chev", "\u203A", {"aria-hidden": "true"})], {
              type: "button", on: {click: function () {
                var cr = liveRow(), cst = cr.state || {};
                HX.tab = "rules"; HX.flashRule = cst.src || ""; nav("#" + (ST.tab || "netapp") + "/hidden/rules", {replace: true});
              }}
            }));
            acts.push(el("button", "gl-btn sm", "Bring back only this one", {
              type: "button", on: {click: function () {
                var cr = liveRow(), cst = cr.state || {};
                if (!cst.src) return;
                hxPost({op: "except", item: {kind: cr.kind, id: cr.id}, src: cst.src}, {
                  undoMsg: "Exception saved: " + (cr.name || cr.id) + " stays shown"
                });
              }}
            }));
          } else if (st.via === "aggr" || st.via === "vol") {
            acts.push(el("button", "gl-btn sm", "Bring back only this one", {
              type: "button", on: {click: function () {
                var cr = liveRow(), cst = cr.state || {};
                if (!cst.src) return;
                hxPost({op: "except", item: {kind: cr.kind, id: cr.id}, src: cst.src}, {
                  undoMsg: "Exception saved: " + (cr.name || cr.id) + " stays shown"
                });
              }}
            }));
          } else if (isDirect) {
            acts.push(el("button", "gl-btn sm", ["Change", el("span", "hx-car", "\u25BE", {"aria-hidden": "true"})], {
              type: "button", "data-hx-open": r.kind + "|" + r.id, title: "Change or bring back"
            }));
            acts.push(el("button", "gl-btn sm", [hxIcon("back"), "Bring back"], {
              type: "button", on: {click: function () {
                var cr = liveRow(), cst = cr.state || {};
                if (!cst.src) return;
                hxPost({op: "remove", ids: [cst.src]}, {
                  undoMsg: "Brought back " + (cr.name || cr.id)
                });
              }}
            }));
          }
        }
        return el("div", "hx-row" + (st.critKept ? " crit" : ""), [
          canHide() && isDirect ? el("label", "hx-tick", [
            el("input", null, null, {
              type: "checkbox", checked: !!HX.ticks[st.src], "aria-label": "Tick " + (r.name || r.id),
              on: {change: function (ev) {
                var cr = liveRow(), cst = cr.state || {};
                if (!cst.src) return;
                HX.ticksErr = "";
                var hadAny = Object.keys(HX.ticks).some(function (k) { return HX.ticks[k]; });
                if (ev.target.checked) {
                  if (!hadAny) HX.ticksRev = HX.rev;
                  HX.ticks[cst.src] = true;
                } else {
                  delete HX.ticks[cst.src];
                  if (!Object.keys(HX.ticks).some(function (k) { return HX.ticks[k]; })) { HX.ticksRev = null; }
                }
                refreshOpenSheet();
              }}
            })
          ]) : el("span", "hx-tick"),
          el("div", "hx-main", [
            el("div", "hx-l1", [
              el("span", "hx-kind", HX_KIND_WORD[r.kind] || r.kind),
              el("a", "hx-name", null, {
                href: hxHashFor(r.kind, r.id), text: r.name || r.id, title: (r.name || r.id) + " \u2014 open details",
                on: {click: function (ev) { ev.preventDefault(); nav(hxHashFor(rKind, rId)); }}
              }),
              hxTag(st),
              availChip,
              r.sev === "crit" ? sevChip("crit", st.critKept ? "Critical, kept" : "Critical", {cls: "xs"}) : null
            ]),
            el("div", "hx-l2", null, {text: [r.where || r.site, hxSrcLine(st)].filter(Boolean).join(" \u00B7 "), title: [r.where || r.site, hxSrcLine(st)].filter(Boolean).join(" \u00B7 ")})
          ]),
          acts.length ? el("div", "hx-acts", acts) : null
        ], {"data-vn-key": "hx:or:" + r.kind + ":" + r.id + ":" + (st.src || "") + ":" + (st.mode || "") + ":" + (e.crit || "") + (st.quiet ? "q" : "")});
      })));
      if (gr.length > limit) {
        var rem = gr.length - limit;
        var nextAdd = Math.min(rem, HX_FOLD_STEP);
        out.push(el("button", "gl-fold", [
          el("span", "pc-chevron", "\u203A", {"aria-hidden": "true"}),
          "Show " + nextAdd + " more " + HX_KIND_PLURAL[gk].toLowerCase() + (rem > nextAdd ? " (" + rem + " left)" : "")
        ], {type: "button", "data-vn-key": "hx:more:" + gk, on: {click: function () { HX.gShown[gk] = (HX.gShown[gk] || 8) + HX_FOLD_STEP; refreshOpenSheet(); }}}));
      } else if (limit > 8 && gr.length > 8) {
        out.push(el("button", "gl-fold", [
          el("span", "pc-chevron", "\u2304", {"aria-hidden": "true"}),
          "Show fewer"
        ], {type: "button", "data-vn-key": "hx:less:" + gk, on: {click: function () { delete HX.gShown[gk]; refreshOpenSheet(); }}}));
      }
    });

    if (!filtered.length) {
      out.push(el("p", "gl-muted hx-empty", rows.length ? "Nothing matches this filter." : "Nothing is hidden or ignored. Use Hide beside an aggregate, volume, LUN or datastore."));
    }
    return out;
  }
  function hxRulesTab(preserveDraft) {
    var rules = (HX.doc && Array.isArray(HX.doc.rules)) ? HX.doc.rules : [];
    var rows = (HX.doc && Array.isArray(HX.doc.rows)) ? HX.doc.rows : [];
    var out = [el("p", "hx-lede", "A rule covers a whole group, including new objects added later.")];
    rules.forEach(function (r) {
      var covered = rows.filter(function (x) { return x.state && x.state.via === "rule" && x.state.src === r.id; });
      var excCount = rows.filter(function (x) { var e = hxSrcEntry(x.state); return x.state && x.state.exception && e && e.src === r.id; }).length;
      var critCnt = covered.filter(function (x) { return x.sev === "crit"; }).length;
      var pinCnt = covered.filter(function (x) { return x.state && x.state.pinKept; }).length;
      var openCov = !!HX.ruleCoverOpen[r.id];
      var cardKids = [
        el("div", "hx-l1", [el("b", "hx-rname", null, {text: hxRuleText(r), title: hxRuleText(r)}), hxTag({mode: r.mode})]),
        el("div", "hx-l2", null, {text: [hxReasonText(r) + (r.note && r.reason !== "other" ? " (" + r.note + ")" : ""), r.by, r.at ? hxDayText(r.at) : "", r.until ? "until " + hxDayText(r.until) : "no end date"].filter(Boolean).join(" \u00B7 ")}),
        el("div", "hx-l3 num", [
          el("span", null, "Covers " + covered.length + " now"),
          critCnt ? el("span", "hx-crit", " \u00B7 " + critCnt + " critical (" + (r.crit === "back" ? "back" : "kept out of sight") + ")") : null,
          pinCnt ? el("span", null, " \u00B7 " + pinCnt + " pinned, kept") : null,
          excCount ? el("span", null, " \u00B7 " + excCount + " exception" + (excCount === 1 ? "" : "s")) : null
        ])
      ];
      if (canHide()) {
        var ruleId = r.id;
        function liveRule() {
          return ((HX.doc && HX.doc.rules) || []).filter(function (x) { return x.id === ruleId; })[0] || r;
        }
        var rBtns = [
          el("button", "hx-critbtn" + (r.crit === "back" ? " on" : ""), [
            el("span", "hx-sw", null, {"aria-hidden": "true"}),
            el("span", null, r.crit === "back" ? "Back if critical" : "Stays if critical")
          ], {
            type: "button", "aria-pressed": r.crit === "back" ? "true" : "false",
            on: {click: function () {
              var cr = liveRule();
              var nextC = cr.crit === "back" ? "stay" : "back";
              hxPost({op: "edit", id: cr.id, mode: cr.mode, reason: cr.reason, note: cr.note || "", until: cr.until || "", crit: nextC}, {
                undoMsg: nextC === "back" ? "Rule brings critical objects back" : "Rule keeps critical objects out of sight"
              });
            }}
          }),
          el("button", "gl-btn sm", "Edit", {type: "button", on: {click: function () {
            var cr = liveRule();
            HX.ruleDraft = {scope: cr.scope, what: cr.what || "vol", value: cr.value, label: cr.label || cr.value, mode: cr.mode, reason: cr.reason, note: cr.note || "", until: cr.until ? "date" : "", date: cr.until || "", crit: cr.crit || "back", editId: cr.id, openRev: HX.rev};
            hxFetchPreview(HX.ruleDraft);
            hxSheetRoute(ST.sheetRoute || {tab: ST.tab, kind: "hidden", id: "rules"}, ST.tab, false);
          }}}),
          el("button", "gl-btn sm", [hxIcon("back"), "Remove rule"], {
            type: "button", on: {click: function () {
              var cr = liveRule();
              hxPost({op: "remove", ids: [cr.id]}, {undoMsg: "Removed rule: " + hxRuleText(cr)});
            }}
          })
        ];
        if (covered.length) {
          rBtns.push(el("button", "gl-btn sm ghost", [openCov ? "Hide objects" : "Not this one (" + covered.length + ")", el("span", "gl-chev", openCov ? "\u2304" : "\u203A", {"aria-hidden": "true"})], {
            type: "button", on: {click: function () { HX.ruleCoverOpen[ruleId] = !HX.ruleCoverOpen[ruleId]; refreshOpenSheet(); }}
          }));
        }
        cardKids.push(el("div", "hx-btns", rBtns));
      }
      if (canHide() && openCov && covered.length) {
        cardKids.push(el("div", "hx-rule-cov", covered.slice(0, 30).map(function (obj) {
          return el("div", "hx-rule-cov-row", [
            el("span", "hx-name", null, {text: obj.name || obj.id, title: obj.name || obj.id}),
            el("button", "gl-btn sm", "Not this one", {
              type: "button", on: {click: function () {
                hxPost({op: "except", item: {kind: obj.kind, id: obj.id}, src: r.id}, {
                  undoMsg: "Exception saved: " + (obj.name || obj.id) + " stays shown"
                });
              }}
            })
          ], {"data-vn-key": "hx:rcov:" + r.id + ":" + obj.kind + ":" + obj.id});
        })));
      }
      out.push(el("div", "hx-rule" + (HX.flashRule === r.id ? " flash" : ""), cardKids, {"data-vn-key": "hx:rule:" + r.id + ":" + r.crit}));
    });
    if (!rules.length) out.push(el("p", "gl-muted", "No rules yet."));
    if (!canHide()) return out;

    if (!HX.ruleDraft) {
      out.push(el("button", "gl-btn hx-newrule", ["+ Add a rule", el("span", "gl-chev", "\u203A", {"aria-hidden": "true"})], {
        type: "button", on: {click: function () {
          HX.ruleDraft = {scope: "", what: "vol", value: "", mode: "ignore", reason: "", note: "", until: "", date: "", crit: "back", editId: "", openRev: HX.rev};
          HX.rulePreview = {key: "", loading: false, error: "", data: null, seq: HX.rulePreview.seq + 1};
          hxSheetRoute(ST.sheetRoute || {tab: ST.tab, kind: "hidden", id: "rules"}, ST.tab, false);
        }}
      }));
      return out;
    }

    if (preserveDraft && !HX.ruleDraftNeedsChoices && document.getElementById("hx-rule-form-wrap")) {
      out.push(el("div", "hx-ruleform", null, {id: "hx-rule-form-wrap", "data-vn-key": "hx:rf:" + ((HX.ruleDraft && HX.ruleDraft.editId) || "new"), "data-hx-preserve": "1"}));
      return out;
    }
    if (HX.loaded) HX.ruleDraftNeedsChoices = false;

    var dr = HX.ruleDraft;
    var rfWrap = el("div", "hx-ruleform", null, {id: "hx-rule-form-wrap", "data-vn-key": "hx:rf:" + (dr.editId || "new")});
    rfWrap.appendChild(el("h3", null, dr.editId ? "Edit rule" : "New rule"));
    var scopeKey = dr.scope === "prefix" ? ("prefix:" + (dr.what || "vol")) : (dr.scope || "");
    if (!dr.editId) {
      var scopeSel = el("select", "hx-sel", [el("option", null, null, {value: "", text: "1. Pick what kind of group"})].concat(HX_SCOPES.map(function (s) {
        return el("option", null, null, {value: s[0], text: s[1], selected: scopeKey === s[0]});
      })), {"aria-label": "Kind of group"});
      scopeSel.value = scopeKey;
      scopeSel.addEventListener("change", function () {
        var v = scopeSel.value;
        if (v.indexOf("prefix:") === 0) { dr.scope = "prefix"; dr.what = v.slice(7); }
        else { dr.scope = v; dr.what = HX_SCOPE_WHAT[v] || "vol"; }
        dr.value = "";
        HX.rulePreview = {key: "", loading: false, error: "", data: null, seq: HX.rulePreview.seq + 1};
        hxSheetRoute(ST.sheetRoute || {tab: ST.tab, kind: "hidden", id: "rules"}, ST.tab, false);
      });
      rfWrap.appendChild(scopeSel);

      if (dr.scope) {
        var opts = hxChoices().filter(function (c) {
          return c.scope === dr.scope && (dr.scope !== "prefix" || c.what === dr.what);
        });
        var valSel = el("select", "hx-sel", [el("option", null, null, {value: "", text: "2. Pick which one (" + opts.length + ")"})].concat(opts.map(function (c) {
          var countTxt = c.scope === "aggr" ? plural(c.n, "object")
            : c.what === "ds" ? plural(c.n, "datastore")
            : c.what === "copy" ? plural(c.n, "copy", "copies")
            : c.what === "snap" ? plural(c.n, "snapshot finding")
            : c.what === "host" ? plural(c.n, "host")
            : c.what === "vm" ? plural(c.n, "VM")
            : plural(c.n, "volume");
          var txt = c.label + " \u00B7 " + countTxt + (c.where ? " \u00B7 " + c.where : "");
          return el("option", null, null, {value: c.value, text: txt, selected: dr.value === c.value});
        })), {"aria-label": "Which group"});
        valSel.value = dr.value || "";
        valSel.addEventListener("change", function () {
          dr.value = valSel.value;
          hxFetchPreview(dr);
          hxSheetRoute(ST.sheetRoute || {tab: ST.tab, kind: "hidden", id: "rules"}, ST.tab, false);
        });
        rfWrap.appendChild(valSel);
      }
    } else {
      rfWrap.appendChild(el("div", "hx-rname", null, {text: hxRuleText(dr)}));
    }

    if (dr.value) {
      rfWrap.appendChild(el("div", "hx-preview", hxPreviewContent(), {id: "hx-rule-preview-box", "data-vn-key": "hx:pv"}));
      rfWrap.appendChild(el("p", "hx-means", "", {id: "hx-rule-crit-warn", hidden: true}));
      var rForm = hxForm({
        value: {mode: dr.mode, reason: dr.reason, note: dr.note, until: dr.until, date: dr.date, crit: dr.crit},
        onChange: function (x) {
          var modeOrCritChanged = x.mode !== dr.mode || x.crit !== dr.crit;
          dr.mode = x.mode; dr.reason = x.reason; dr.note = x.note; dr.until = x.until; dr.date = x.date; dr.crit = x.crit;
          if (modeOrCritChanged) hxFetchPreview(dr);
        }
      });
      rfWrap.appendChild(rForm.node);
      var rErr = el("div", "hx-pop-err", "", {role: "alert", hidden: true});
      rfWrap.appendChild(rErr);
      var rBusy = false;
      var rSaveLbl = dr.editId ? "Save changes" : "Save the rule for the team";
      var rSaveBtn = el("button", "gl-btn sm hx-go", rSaveLbl, {
        type: "button", on: {click: function () {
          if (rBusy) return;
          var chk = rForm.valid();
          if (!chk.ok) { rErr.textContent = chk.msg; rErr.hidden = false; if (chk.focus) chk.focus.focus(); return; }
          rErr.hidden = true;
          var v = rForm.value();
          var sendRev = (typeof dr.openRev === "number") ? dr.openRev : HX.rev;
          var payload = dr.editId
            ? {op: "edit", revision: sendRev, id: dr.editId, mode: v.mode, reason: v.reason, note: v.note, until: v.untilIso, crit: v.crit}
            : {op: "add_rule", revision: sendRev, scope: dr.scope, what: dr.what || "vol", value: dr.value, mode: v.mode, reason: v.reason, note: v.note, until: v.untilIso, crit: v.crit};
          rBusy = true;
          rSaveBtn.disabled = true;
          rSaveBtn.textContent = "Saving\u2026";
          hxPost(payload, {
            undoMsg: dr.editId ? "Saved rule changes" : ("Rule saved for the team: " + dr.value),
            onOk: function () { rBusy = false; HX.ruleDraft = null; HX.scrollRuleForm = false; },
            onErr: function (code, msg, status, doc) {
              rBusy = false;
              rSaveBtn.disabled = false;
              rSaveBtn.textContent = rSaveLbl;
              if (status === 409 && doc && typeof doc.revision === "number") dr.openRev = doc.revision;
              rErr.textContent = hxErrLine(code, msg);
              rErr.hidden = false;
            }
          });
        }}
      });
      rfWrap.appendChild(el("div", "hx-btns", [
        rSaveBtn,
        el("button", "gl-btn sm", "Cancel", {type: "button", on: {click: function () { HX.ruleDraft = null; HX.scrollRuleForm = false; hxSheetRoute(ST.sheetRoute || {tab: ST.tab, kind: "hidden", id: "rules"}, ST.tab, false); }}})
      ]));
      hxFetchPreview(dr);
    } else {
      rfWrap.appendChild(el("div", "hx-btns", [
        el("button", "gl-btn sm", "Cancel", {type: "button", on: {click: function () { HX.ruleDraft = null; HX.scrollRuleForm = false; hxSheetRoute(ST.sheetRoute || {tab: ST.tab, kind: "hidden", id: "rules"}, ST.tab, false); }}})
      ]));
    }
    out.push(rfWrap);
    return out;
  }
  function hxHistoryLine(h) {
    var op = String(h.op || "");
    if (h.mode === "ack") {
      if (op === "ack") return "Acknowledged" + (h.note ? " \u00B7 " + h.note : "");
      if (op === "unack") return "Acknowledgement removed" + (h.note ? " \u00B7 " + h.note : "");
      if (op === "gone") return "Acknowledgement ended: problem gone";
      if (op === "worse") return "Acknowledgement ended: got worse";
      if (op === "restore") return "Undone";
      return op || "Changed";
    }
    var base = "";
    if (op === "expire") base = "End date passed" + (h.until ? " (" + hxDayText(h.until) + ")" : "");
    else if (op === "add_rule") base = "Rule added (" + hxModeWord(h.mode) + ")";
    else if (op === "set") base = hxModeWord(h.mode) + " for the team";
    else if (op === "edit") {
      base = "Edited";
      if (h.previous && h.new) {
        var diffs = [];
        ["mode", "reason", "note", "until", "crit"].forEach(function (k) {
          if (h.previous[k] !== undefined && h.previous[k] !== h.new[k]) {
            diffs.push(k + ": " + (h.previous[k] || "none") + " \u2192 " + (h.new[k] || "none"));
          }
        });
        if (diffs.length) base += " (" + diffs.join(", ") + ")";
      }
    } else if (op === "except") base = "Exception added (kept shown)";
    else if (op === "remove") base = "Brought back";
    else if (op === "restore") base = "Undone";
    else if (op === "back") base = "Returned automatically: turned critical";
    else if (op === "renew") base = "Exclusion renewed automatically: no longer critical";
    else base = op || "Changed";
    if (h.reason) base += " \u00B7 " + hxReasonText(h);
    return base;
  }
  function hxHistoryTab() {
    var hist = (HX.doc && Array.isArray(HX.doc.history)) ? HX.doc.history : [];
    var out = [el("p", "hx-lede", "Newest first. Keeps the newest 10,000 rows or 90 days, whichever comes first.")];
    if (!hist.length) {
      out.push(el("p", "gl-muted", "No history yet."));
      return out;
    }
    var slice = hist.slice(0, HX.histLimit);
    out.push(el("div", "hx-list", slice.map(function (r, idx) {
      var kindLbl = r.mode === "ack" ? "Ack" : (r.kind ? (HX_KIND_WORD[r.kind] || r.kind) : "Rule");
      var line = hxHistoryLine(r) + " \u00B7 " + (r.by || "automatic") + " \u00B7 " + hxStampText(r.at);
      return el("div", "hx-row hist", [
        el("span", "hx-tick"),
        el("div", "hx-main", [
          el("div", "hx-l1", [el("span", "hx-kind", kindLbl), el("span", "hx-name", null, {text: r.name || r.id || "", title: r.name || r.id || ""})]),
          el("div", "hx-l2", null, {text: line, title: line})
        ])
      ], {"data-vn-key": "hx:h:" + (r.revision || idx) + ":" + (r.id || idx)});
    })));
    if (hist.length > HX.histLimit) {
      out.push(el("button", "gl-fold", [
        el("span", "pc-chevron", "\u203A", {"aria-hidden": "true"}),
        "Show more (" + (hist.length - HX.histLimit) + " older)"
      ], {type: "button", on: {click: function () { HX.histLimit += HX_HIST_PAGE; refreshOpenSheet(); }}}));
    }
    return out;
  }
  function hxSheetRoute(r, tab, isRefresh) {
    if (r && r.id && ["objects", "rules", "history"].indexOf(r.id) >= 0) HX.tab = r.id;
    if (HIDE_SRC && !HX.loaded && !HX.loading) hxFetchSheet(true);
    var n = hxCounts();
    var histLen = (HX.doc && Array.isArray(HX.doc.history)) ? HX.doc.history.length : 0;
    var err = hxError();
    var preserveDraft = !!(isRefresh && HX.tab === "rules" && HX.ruleDraft);
    var sum = el("div", "hx-sum", [
      el("div", "hx-k", [el("b", "num", String(n.hidden)), el("span", null, "Hidden"), el("small", null, "not on the page")]),
      el("div", "hx-k", [el("b", "num", String(n.ignored)), el("span", null, "Ignored"), el("small", null, "grey, not counted")]),
      el("div", "hx-k" + (n.critKept ? " crit" : ""), [el("b", "num", String(n.back + n.critKept)), el("span", null, "Critical"), el("small", "num", n.back + " back \u00B7 " + n.critKept + " kept")]),
      el("div", "hx-k", [el("b", "num", String(n.notCounted)), el("span", null, "Problems not counted now"), el("small", null, "excluded right now")])
    ]);
    var objCnt = (HX.doc && Array.isArray(HX.doc.rows)) ? HX.doc.rows.length : (n.hidden + n.ignored + n.back + n.pinKept);
    var tabs = el("div", "hx-tabs", [
      ["objects", "Objects", objCnt],
      ["rules", "Rules", n.rules],
      ["history", "History", histLen]
    ].map(function (t) {
      var on = HX.tab === t[0];
      return el("button", "hx-tab" + (on ? " on" : ""), [t[1], el("span", "gl-cnt num", String(t[2] || 0))], {
        type: "button", "data-hx-tab": t[0], "aria-pressed": on ? "true" : "false", role: "tab", "aria-selected": on ? "true" : "false"
      });
    }), {role: "tablist"});
    var body = [
      err ? el("div", "gl-err-banner", [el("span", null, null, {text: err})], {role: "alert"}) : null,
      sum,
      hxCompareTable(),
      canHide() ? null : el("p", "hx-ro", [hxIcon("hide"), "You can look, not change. Ask " + hideContact() + " for Hide in Admin > Access."]),
      tabs
    ].concat(HX.tab === "rules" ? hxRulesTab(preserveDraft) : HX.tab === "history" ? hxHistoryTab() : hxObjectsTab());
    body.push(el("p", "hx-foot", "One shared list for everybody \u00B7 Changes affect VI & NetApp, TV view and To fix only. E-mail reports still list these objects."));
    openSheet({
      eyebrow: "VI & NetApp \u00B7 shared by the team",
      title: "Hidden and ignored",
      crumbs: crumbsFor(tab, "Hidden and ignored"),
      body: body,
      isRefresh: isRefresh
    });
    if (HX.flashRule) setTimeout(function () { HX.flashRule = ""; }, 1600);
  }

  /* ---------- 1.204.0: Needs attention actions, groups, member table, Being worked ---------- */
  var ATTN_CONFLICT_MSG = "The list changed. Check it and try again.";
  var ATTN_HOLD_MS = 5 * 60 * 1000;
  var ATTN_SETTLE_MS = 10 * 1000;
  var ATTN_HOLD_EXPIRED_MSG = "Refreshed after 5 minutes. The open form and the ticks were dropped.";
  var ATTN = {
    openGrps: Object.create(null),
    ticks: Object.create(null),
    ackForm: null,
    ackFocus: false,
    unackBusy: Object.create(null),
    bwAll: false,
    menu: null,
    menuKey: "",
    menuAnchor: null,
    listRev: 0,
    holdUntil: 0,
    owed: false,
    settleN: 0,
    settleUntil: 0,
    notice: null
  };

  function attnOpsSettling() {
    return ATTN.settleN > 0 && Date.now() < ATTN.settleUntil;
  }
  function attnSettling() {
    return attnOpsSettling() || (HX.loading && Date.now() < HX.loadingUntil);
  }
  function attnCanStartHold() {
    if (attnIsHeld() || !attnSettling()) return true;
    toast("Reading the list again. Try again in a moment.");
    return false;
  }
  function attnHasTicks() {
    var gks = Object.keys(ATTN.ticks);
    for (var i = 0; i < gks.length; i++) {
      var gt = ATTN.ticks[gks[i]];
      if (gt && Object.keys(gt).some(function (k) { return !!gt[k]; })) return true;
    }
    return false;
  }
  function attnHasOpenForm() {
    return !!(ATTN.ackForm || ATTN.menu || (HX.pop && HX.pop.popOpts && HX.pop.popOpts.fromAttn));
  }
  function attnIsHeld() {
    return attnHasOpenForm() || attnHasTicks();
  }
  function attnTouchHold() {
    ATTN.holdUntil = Date.now() + ATTN_HOLD_MS;
  }
  function attnHeldText() {
    var who = attnHasOpenForm()
      ? "Page held while the form is open."
      : "Page held while members are ticked.";
    if (ST.paused) return who + " Auto-refresh is paused.";
    if (!ATTN.holdUntil) attnTouchHold();
    return who + " Refreshes by itself at " + hmAt(ATTN.holdUntil) + ".";
  }
  function attnUpdateHeldText() {
    if (!attnIsHeld() || !document.querySelector) return;
    var node = document.querySelector(".attn-held-txt");
    if (node) node.textContent = attnHeldText();
    if (!WALL) renderReadSlot();
  }
  function attnResetWork(clearNotice) {
    ATTN.ackForm = null;
    ATTN.ackFocus = false;
    attnCloseMenu(true);
    if (HX.pop && HX.pop.popOpts && HX.pop.popOpts.fromAttn) hxClosePop(false, true);
    ATTN.ticks = Object.create(null);
    ATTN.holdUntil = 0;
    if (clearNotice) ATTN.notice = null;
  }
  function attnPruneDrawn(attnPlan, volWarnMembers) {
    var p1Items = (attnPlan && attnPlan.p1) || [];
    var p2Items = (attnPlan && attnPlan.p2) || [];
    var p3Items = (attnPlan && attnPlan.p3) || [];
    var vw = volWarnMembers || [];
    var showP2 = p2Items.length > 0 && (ST.folds["ov:p2"] !== undefined ? !!ST.folds["ov:p2"] : !!(ST.showP2 || !p1Items.length));
    var showP3 = p3Items.length > 0 && (ST.folds["ov:p3"] !== undefined ? !!ST.folds["ov:p3"] : !!ST.showP3);
    var drawnOpenGrpMembers = Object.create(null);
    var drawnGrpOrder = Object.create(null);
    var drawnFormKeys = Object.create(null);
    var drawnMenuKeys = Object.create(null);
    var ce = canHide();

    function scanGroup(gKey, members) {
      if (!ce || !members || !members.length) return;
      if (members.some(function (c) { return !!(c && c.hide_policy); }) && members.length <= HX_MAX_BATCH) {
        drawnFormKeys["grp:" + gKey] = true;
        drawnMenuKeys["grp|" + gKey] = true;
      }
      if (ATTN.openGrps[gKey]) {
        var map = Object.create(null);
        var order = [];
        members.forEach(function (c) {
          if (c && c.key) { map[c.key] = true; order.push(c.key); }
        });
        drawnOpenGrpMembers[gKey] = map;
        drawnGrpOrder[gKey] = order;
      }
    }
    function scanItems(items) {
      items.forEach(function (it) {
        if (it.group) {
          scanGroup(it.key, it.members);
        } else if (ce && it.c && it.c.hide_policy) {
          drawnFormKeys["row:" + it.c.key] = true;
          drawnMenuKeys["cause|" + it.c.key] = true;
        }
      });
    }
    scanItems(p1Items);
    if (vw.length) scanGroup("volwarn", vw);
    if (showP2) scanItems(p2Items);
    if (showP3) scanItems(p3Items);

    Object.keys(ATTN.ticks).forEach(function (gk) {
      var gt = ATTN.ticks[gk];
      var allowed = drawnOpenGrpMembers[gk];
      if (!gt || !allowed) {
        delete ATTN.ticks[gk];
        return;
      }
      var kept = 0;
      Object.keys(gt).forEach(function (mk) {
        if (!gt[mk] || !allowed[mk]) delete gt[mk];
        else kept += 1;
      });
      if (!kept) delete ATTN.ticks[gk];
    });
    Object.keys(drawnOpenGrpMembers).forEach(function (gk) {
      if (ATTN.ticks[gk]) drawnFormKeys["tick:" + gk] = true;
    });

    if (ATTN.ackForm && ATTN.ackForm.formKey.indexOf("tick:") === 0) {
      var tGk = ATTN.ackForm.formKey.slice(5);
      var tMap = ATTN.ticks[tGk];
      var tOrd = drawnGrpOrder[tGk] || [];
      var curKeys = tMap ? tOrd.filter(function (k) { return !!tMap[k]; }) : [];
      if (!curKeys.length) {
        ATTN.ackForm = null;
        ATTN.ackFocus = false;
      } else {
        ATTN.ackForm.keys = curKeys;
        ATTN.ackForm.label = plural(curKeys.length, "problem");
      }
    }
    if (ATTN.ackForm && !drawnFormKeys[ATTN.ackForm.formKey]) {
      ATTN.ackForm = null;
      ATTN.ackFocus = false;
    }
    if (ATTN.menu && !drawnMenuKeys[ATTN.menuKey]) {
      if (ATTN.menu.parentNode) ATTN.menu.parentNode.removeChild(ATTN.menu);
      ATTN.menu = null;
      ATTN.menuKey = "";
      ATTN.menuAnchor = null;
    }
    if (!attnIsHeld()) ATTN.holdUntil = 0;
    else if (!ATTN.holdUntil) attnTouchHold();
    if (!WALL && !!ST.heldShown !== attnIsHeld()) renderReadSlot();
  }
  function attnAckConfirmText(doc, fallbackLbl) {
    var skipped = Number(doc && doc.skipped) || 0;
    if (skipped > 0) {
      var changed = Number(doc && doc.changed) || 0;
      var by = Array.isArray(doc && doc.skipped_by)
        ? doc.skipped_by.map(function (x) { return String(x || ""); }).filter(Boolean)
        : [];
      var who = by.length ? (" by " + by.join(", ")) : "";
      return changed + " acknowledged. " + skipped + " already being worked" + who + ".";
    }
    return "Acknowledged: " + (fallbackLbl || plural(Number(doc && doc.changed) || 0, "problem"));
  }

  function attnEncodeKeys(keys) {
    return JSON.stringify(keys || []);
  }
  function attnDecodeKeys(raw) {
    if (!raw) return [];
    var s = String(raw);
    if (s.charAt(0) === "[") {
      try {
        var arr = JSON.parse(s);
        return Array.isArray(arr) ? arr.filter(Boolean) : [];
      } catch (e) {}
    }
    return s.split(",").filter(Boolean);
  }
  function attnTickedKeysForGroup(gk) {
    var gTicks = ATTN.ticks[gk] || Object.create(null);
    var all = ((ST.data && ST.data.causes) || []).filter(function (c) { return inSite(c.site); });
    var members;
    if (gk === "volwarn") {
      members = volWarnCauses(all);
    } else {
      members = all.filter(function (c) { return !c.ack && !isRolledVolWarn(c) && c.group && c.group.key === gk; });
    }
    return members.filter(function (c) { return !!gTicks[c.key]; }).map(function (c) { return c.key; });
  }

  function attnCheckIcon() {
    return svgEl("svg", {"class": "attn-ic", viewBox: "0 0 16 16", width: 13, height: 13, "aria-hidden": "true"}, [
      svgEl("path", {d: "M3.2 8.4l3 3 6.6-6.8"})
    ]);
  }
  function attnIndex(allCauses) {
    var byKey = Object.create(null);
    var groupMeta = Object.create(null);
    var memberByKey = Object.create(null);
    (allCauses || []).forEach(function (c) {
      if (c && c.key) byKey[c.key] = c;
      if (c && c.group && c.group.key) {
        if (!groupMeta[c.group.key] || Array.isArray(c.group.members)) {
          groupMeta[c.group.key] = c.group;
        }
        if (Array.isArray(c.group.members)) {
          c.group.members.forEach(function (m) {
            if (m && m.key) memberByKey[m.key] = m;
          });
        }
      }
    });
    return {byKey: byKey, groupMeta: groupMeta, memberByKey: memberByKey};
  }
  function attnGroupItems(list, ix) {
    var buckets = Object.create(null);
    var order = [];
    (list || []).forEach(function (c) {
      var gk = c && c.group && c.group.key;
      var k = gk ? "g:" + gk : "s:" + (c.key || c.id);
      if (!buckets[k]) {
        buckets[k] = {gk: gk || "", members: []};
        order.push(k);
      }
      buckets[k].members.push(c);
    });
    var out = [];
    order.forEach(function (k) {
      var b = buckets[k];
      if (!b.gk || b.members.length < 2) {
        b.members.forEach(function (c) { out.push({group: false, c: c, pri: c.pri}); });
        return;
      }
      var meta = ix.groupMeta[b.gk] || {};
      var fullCount = Array.isArray(meta.members) ? meta.members.length : b.members.length;
      var title = meta.title || (b.members.length + " related problems");
      if (b.members.length !== fullCount) {
        title = title.replace(/^\d+/, String(b.members.length));
      }
      var worst = b.members[0];
      var m0 = ix.memberByKey[worst.key] || {};
      var worstDetail = m0.detail && m0.detail !== worst.title && m0.detail !== title ? m0.detail : "";
      out.push({
        group: true,
        key: b.gk,
        title: title,
        meta: meta,
        members: b.members,
        worst: worst,
        pri: worst.pri,
        worstDetail: worstDetail
      });
    });
    return out;
  }
  function attnBuildOverview(d, all) {
    var ix = attnIndex((d && d.causes) || []);
    var openCauses = all.filter(function (c) { return !c.ack && !isRolledVolWarn(c); });
    var acked = all.filter(function (c) { return !!c.ack; });
    var items = attnGroupItems(openCauses, ix);
    var p1 = [], p2 = [], p3 = [];
    var p2Count = 0, p3Count = 0;
    items.forEach(function (it) {
      var n = it.group ? it.members.length : 1;
      if (it.pri === "P1") p1.push(it);
      else if (it.pri === "P2") { p2.push(it); p2Count += n; }
      else { p3.push(it); p3Count += n; }
    });
    return {ix: ix, p1: p1, p2: p2, p3: p3, p2Count: p2Count, p3Count: p3Count, acked: acked};
  }
  function attnSinceText(epochSec) {
    if (!isNum(epochSec)) return "\u2014";
    var dt = new Date(epochSec * 1000);
    if (isNaN(dt.getTime())) return "\u2014";
    var z = (ST.data && ST.data.zone) || "Europe/Berlin";
    try {
      return new Intl.DateTimeFormat("en-GB", {day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: z}).format(dt);
    } catch (e) {
      return dt.toISOString().slice(5, 16).replace("T", " ");
    }
  }
  function attnMemberName(c, ix) {
    var m = ix && c && ix.memberByKey[c.key];
    return (m && m.name) || (c && (c.obj_name || c.title)) || "";
  }
  function attnLikeThis(causes) {
    for (var i = 0; i < (causes || []).length; i++) {
      if (causes[i] && causes[i].like_this) return causes[i].like_this;
    }
    return null;
  }
  function attnHidePayload(causes, anchorKey, clearGrpKey) {
    var targets = [], keys = [], seenT = Object.create(null), skipped = 0;
    var worse = false, needEnd = false, maxDays = 0, endWhy = "";
    (causes || []).forEach(function (c) {
      if (!c || !c.hide_policy || c.hide_policy.hide === "never" || !c.hide_target) {
        skipped += 1;
        return;
      }
      var t = c.hide_target;
      if (keys.indexOf(c.key) < 0) keys.push(c.key);
      var tk = t.kind + "|" + t.id;
      if (!seenT[tk]) {
        seenT[tk] = 1;
        var obj = hxFindObj(t.kind, t.id) || {
          id: t.id, name: c.obj_name || c.title, site: c.site || "", where: c.where || "", sev: c.sev || "warn"
        };
        targets.push({kind: t.kind, id: t.id, obj: obj});
      }
      if (c.pri === "P1" || c.sev === "crit") worse = true;
      if (c.hide_policy.hide === "dated") {
        needEnd = true;
        var md = Number(c.hide_policy.max_days) || 30;
        if (!maxDays || md < maxDays) maxDays = md;
        if (!endWhy && c.hide_policy.why) endWhy = c.hide_policy.why;
      }
    });
    var opts = {
      keys: keys,
      worse: worse,
      needEnd: needEnd,
      maxDays: maxDays || 30,
      endWhy: endWhy,
      clearGrpKey: clearGrpKey || "",
      fromAttn: true,
      openRev: ATTN.listRev
    };
    if (skipped && targets.length) {
      opts.note = skipped + " cannot be hidden and will stay open.";
    }
    return {targets: targets, keys: keys, opts: opts, skipped: skipped, anchorKey: anchorKey || ""};
  }
  function attnCausesByKeys(keys) {
    var ix = attnIndex((ST.data && ST.data.causes) || []);
    return (keys || []).map(function (k) { return ix.byKey[k]; }).filter(Boolean);
  }
  function attnCloseMenu(skipRender) {
    if (ATTN.menu) {
      if (ATTN.menu.parentNode) ATTN.menu.parentNode.removeChild(ATTN.menu);
      ATTN.menu = null;
      ATTN.menuKey = "";
      ATTN.menuAnchor = null;
      if (!attnIsHeld()) ATTN.holdUntil = 0;
      if (skipRender !== true && !WALL && ST.data) renderPane("overview");
    }
  }
  function attnPlaceMenu(menu, anchor) {
    var r = anchor.getBoundingClientRect();
    var vw = document.documentElement.clientWidth, vh = window.innerHeight;
    var w = Math.min(260, vw - 16);
    menu.style.minWidth = Math.min(210, w) + "px";
    menu.style.maxWidth = w + "px";
    var left = Math.min(Math.max(8, r.right - menu.offsetWidth), vw - menu.offsetWidth - 8);
    menu.style.left = left + "px";
    var top = r.bottom + 4;
    if (top + menu.offsetHeight > vh - 8) top = Math.max(8, r.top - menu.offsetHeight - 4);
    menu.style.top = top + "px";
  }
  function attnOpenHideMenu(anchor, causes, anchorKey) {
    if (ATTN.menu && ATTN.menuKey === anchorKey) { attnCloseMenu(); return; }
    attnCloseMenu(true);
    var pay = attnHidePayload(causes, anchorKey, "");
    if (!pay.targets.length) return;
    var like = attnLikeThis(causes);
    var keysStr = attnEncodeKeys(causes.map(function (c) { return c.key; }));
    var menu = el("div", "attn-menu", [
      el("button", "attn-mi", [
        hxIcon("hide"),
        el("span", null, causes.length > 1 ? "Hide or ignore these " + pay.targets.length : "Hide or ignore this one")
      ], {type: "button", role: "menuitem", "data-hxa-keep": "1", "data-attn-pop": keysStr, "data-attn-pop-key": anchorKey}),
      like ? el("button", "attn-mi", [
        hxIcon("rule"),
        el("span", null, "Hide all " + like.count + " like this")
      ], {
        type: "button", role: "menuitem", "data-hxa-keep": "1",
        "data-attn-rule": JSON.stringify([like.scope, like.what, like.value]),
        title: like.label || ""
      }) : null
    ], {role: "menu", "aria-label": "Hide options", "data-hxa-keep": "1"});
    document.body.appendChild(menu);
    ATTN.menu = menu;
    ATTN.menuKey = anchorKey;
    ATTN.menuAnchor = anchor;
    attnTouchHold();
    if (!WALL && ST.data) {
      renderPane("overview");
      if ((!ATTN.menuAnchor || !ATTN.menuAnchor.isConnected) && anchorKey) {
        var reAnchor = document.querySelector('[data-hxa-open="' + CSS.escape(anchorKey) + '"]');
        if (reAnchor) ATTN.menuAnchor = anchor = reAnchor;
      }
    }
    if (ATTN.menu === menu) {
      attnPlaceMenu(menu, anchor);
      var firstBtn = menu.querySelector("button");
      if (firstBtn) firstBtn.focus({preventScroll: true});
    }
  }
  function attnActionStrip(causes, formKey, label, anchorKey) {
    if (!canHide() || !causes || !causes.some(function (c) { return !!c.hide_policy; })) return null;
    if (causes.length > HX_MAX_BATCH) {
      var likeBig = attnLikeThis(causes);
      return el("div", "attn-strip", [
        el("span", "attn-limit", HX_MAX_BATCH + " at most at once", {title: "Open this group and tick up to " + HX_MAX_BATCH + " members at once"}),
        likeBig ? el("button", "gl-btn sm attn-btn", [
          hxIcon("rule"),
          el("span", null, "Hide all " + likeBig.count + " like this")
        ], {
          type: "button", "data-attn-rule": JSON.stringify([likeBig.scope, likeBig.what, likeBig.value]),
          title: likeBig.label || ""
        }) : null
      ]);
    }
    var keysStr = attnEncodeKeys(causes.map(function (c) { return c.key; }));
    var pay = attnHidePayload(causes, anchorKey, "");
    var like = attnLikeThis(causes);
    var hideCtl;
    if (!pay.targets.length) {
      var why = (causes.length === 1 && causes[0].hide_policy && causes[0].hide_policy.why)
        ? causes[0].hide_policy.why
        : "Always shown \u2014 acknowledge instead.";
      hideCtl = el("span", "attn-always", "Always shown", {title: why, "aria-label": "Always shown: " + why});
    } else if (like) {
      hideCtl = el("button", "gl-btn sm attn-btn attn-hide", [
        hxIcon("hide"),
        el("span", null, "Hide"),
        el("span", "hx-car", "\u25BE", {"aria-hidden": "true"})
      ], {
        type: "button", "data-hxa-keep": "1", "data-hxa-open": anchorKey,
        "data-attn-hidemenu": keysStr, "data-attn-menu-key": anchorKey,
        "aria-haspopup": "menu", title: "Hide or ignore, or hide all " + like.count + " like this"
      });
    } else {
      hideCtl = el("button", "gl-btn sm attn-btn attn-hide", [
        hxIcon("hide"),
        el("span", null, "Hide")
      ], {
        type: "button", "data-hxa-keep": "1", "data-hxa-open": anchorKey,
        "data-attn-pop": keysStr, "data-attn-pop-key": anchorKey,
        title: "Hide or ignore for the team"
      });
    }
    var ackOpen = !!(ATTN.ackForm && ATTN.ackForm.formKey === formKey);
    return el("div", "attn-strip", [
      el("button", "gl-btn sm attn-btn attn-ack" + (ackOpen ? " on" : ""), [
        attnCheckIcon(),
        el("span", null, "Acknowledge")
      ], {
        type: "button", "data-attn-ackopen": formKey, "data-attn-keys": keysStr, "data-attn-lbl": label,
        "aria-expanded": ackOpen ? "true" : "false",
        title: causes.length > 1 ? "Mark all " + causes.length + " as being worked" : "Mark as seen, being worked"
      }),
      hideCtl
    ]);
  }
  function attnAckFormNode(formKey) {
    if (!ATTN.ackForm || ATTN.ackForm.formKey !== formKey) return null;
    var af = ATTN.ackForm;
    var isTick = formKey.indexOf("tick:") === 0;
    var overLim = af.keys.length > HX_MAX_BATCH;
    var lblTxt = isTick ? ("Note for " + af.keys.length + " ticked") : (af.keys.length > 1 ? ("Note for " + af.keys.length) : "Note");
    var inp = el("input", "attn-ack-inp", null, {
      type: "text", maxLength: 60, value: af.note || "",
      placeholder: "Optional note (e.g. ticket CHG-0000456)",
      "aria-label": "Acknowledgement note",
      "data-attn-ack-inp": "1"
    });
    inp.addEventListener("input", function () {
      if (ATTN.ackForm && ATTN.ackForm.formKey === formKey) {
        ATTN.ackForm.note = inp.value;
        attnTouchHold();
        attnUpdateHeldText();
      }
    });
    return el("div", "attn-ackform", [
      el("div", "attn-ackform-row", [
        el("span", "attn-ack-lbl", lblTxt),
        inp,
        el("button", "gl-btn sm hx-go attn-ack-save", af.busy ? "Saving\u2026" : "Save", {
          type: "button", disabled: !!(af.busy || overLim || !af.keys.length), "data-attn-ack-save": "1",
          title: overLim ? (HX_MAX_BATCH + " at most at once") : (!af.keys.length ? "Tick members to act" : "")
        }),
        el("button", "gl-btn sm ghost attn-ack-cancel", "Cancel", {type: "button", disabled: !!af.busy, "data-attn-ack-cancel": "1"})
      ]),
      overLim ? el("div", "attn-ack-err", HX_MAX_BATCH + " at most at once.", {role: "alert"}) : (af.err ? el("div", "attn-ack-err", af.err, {role: "alert"}) : null)
    ], {"data-vn-key": "attn:af:" + formKey});
  }
  function attnCommitAck() {
    var af = ATTN.ackForm;
    if (!af || !af.keys.length || af.busy) return;
    if (af.keys.length > HX_MAX_BATCH) {
      af.err = HX_MAX_BATCH + " at most at once.";
      renderPane("overview");
      return;
    }
    var inp = document.querySelector("[data-attn-ack-inp]");
    var note = inp ? inp.value.trim() : String(af.note || "").trim();
    af.note = note;
    af.busy = true;
    af.err = "";
    renderPane("overview");
    var keys = af.keys.slice();
    var lbl = af.label || plural(keys.length, "problem");
    var sendRev = (typeof af.openRev === "number") ? af.openRev : ATTN.listRev;
    hxPost({op: "ack", revision: sendRev, keys: keys, note: note}, {
      quiet409: true,
      undoMsg: function (doc) { return attnAckConfirmText(doc, lbl); },
      msg: function (doc) { return attnAckConfirmText(doc, lbl); },
      onOk: function () {
        attnResetWork(true);
        renderPane("overview");
      },
      onErr: function (code, msg, status) {
        if (status === 409) {
          attnResetWork(false);
          ATTN.notice = {msg: ATTN_CONFLICT_MSG};
          renderPane("overview");
          return;
        }
        var line = hxErrLine(code, msg);
        if (ATTN.ackForm === af) {
          af.busy = false;
          af.err = line;
          renderPane("overview");
          if (!ATTN.ackForm || !document.querySelector(".attn-ackform")) {
            ATTN.ackForm = null;
            ATTN.ackFocus = false;
            ATTN.notice = {msg: line};
            renderPane("overview");
          }
        }
      }
    });
  }
  function attnFocusAckInput() {
    if (!ATTN.ackFocus) return;
    ATTN.ackFocus = false;
    setTimeout(function () {
      var inp = document.querySelector("[data-attn-ack-inp]");
      if (inp) inp.focus({preventScroll: true});
    }, 0);
  }
  function attnRowCard(c) {
    var formKey = "row:" + c.key;
    var anchorKey = "cause|" + c.key;
    var strip = attnActionStrip([c], formKey, c.title, anchorKey);
    var sevCls = sevOf(c.sev).cls;
    var aggrVols = groupedAggregateVolumes(c);
    var agOpenKey = "aggr:" + c.key;
    var agOpen = !!(aggrVols.length && ATTN.openGrps[agOpenKey]);
    var row = causeRow(c, {tab: "overview", compact: true, hideVolChip: aggrVols.length > 0});
    if (!strip && !c.ack_ended && !aggrVols.length) return row;
    var agToggle = aggrVols.length ? el("button", "gl-btn sm ghost attn-gtoggle attn-vchip-btn", [
      el("span", null, agOpen ? "Close" : plural(aggrVols.length, "volume")),
      el("span", "hx-car", agOpen ? "\u25B4" : "\u25BE", {"aria-hidden": "true"})
    ], {
      type: "button", "data-attn-grp": agOpenKey, "aria-expanded": agOpen ? "true" : "false",
      title: agOpen ? "Hide member volumes" : "Show " + plural(aggrVols.length, "volume") + " on this aggregate"
    }) : null;
    var agPanel = agOpen ? el("div", "attn-grp-open", [
      el("table", "attn-tbl attn-aggr-tbl", [
        el("colgroup", null, [
          el("col", "attn-ac-name"),
          el("col", "attn-ac-state"),
          el("col", "attn-ac-used"),
          el("col", "attn-ac-days")
        ]),
        el("thead", null, [el("tr", null, [
          el("th", "attn-ac-name", "Volume"),
          el("th", "attn-ac-state", "State"),
          el("th", "attn-ac-used num", "Used"),
          el("th", "attn-ac-days num", "To full")
        ])]),
        el("tbody", null, aggrVols.map(function (v) {
          var vSt = objState(v);
          return el("tr", "s-" + sevOf(vSt).cls, [
            el("td", "attn-ac-name", [
              el("a", "attn-mlink", [el("span", null, null, {text: v.name, title: v.name}), el("span", "gl-chev", "\u203A", {"aria-hidden": "true"})], {
                href: "#netapp/vol/" + encodeURIComponent(v.id), title: "Open volume " + v.name
              })
            ]),
            el("td", "attn-ac-state", [sevChip(vSt, null, {cls: "xs"})]),
            el("td", "attn-ac-used num", isNum(v.pct) ? pctTxt(v.pct) : "\u2014"),
            el("td", "attn-ac-days num", v.days_text || "\u2014")
          ], {"data-vn-key": "attn:av:" + v.id});
        }))
      ])
    ], {"data-vn-key": "attn:ago:" + c.key}) : null;
    return el("div", "attn-row s-" + sevCls + (strip ? " has-strip" : "") + (agOpen ? " open" : ""), [
      el("div", "attn-row-main", [row, agToggle, strip]),
      agPanel,
      c.ack_ended ? el("div", "attn-ended", null, {role: "status", text: c.ack_ended}) : null,
      attnAckFormNode(formKey)
    ], {"data-vn-key": "attn:r:" + c.key});
  }
  function attnGroupCard(g, ix) {
    var open = !!ATTN.openGrps[g.key];
    var formKey = "grp:" + g.key;
    var tickFormKey = "tick:" + g.key;
    var anchorKey = "grp|" + g.key;
    var sevCls = sevOf(g.worst.sev).cls;
    var names = g.members.map(function (c) { return attnMemberName(c, ix); });
    var chipKids = [];
    names.slice(0, 3).forEach(function (nm, i) {
      if (i) chipKids.push(el("span", "attn-dot", "\u00B7", {"aria-hidden": "true"}));
      chipKids.push(el("span", "attn-mchip", null, {text: nm, title: nm}));
    });
    if (names.length > 3) {
      chipKids.push(el("span", "attn-dot", "\u00B7", {"aria-hidden": "true"}));
      chipKids.push(el("span", "attn-mchip more num", "+" + (names.length - 3) + " more"));
    }
    var toggle = el("button", "gl-btn sm ghost attn-gtoggle", [
      el("span", null, open ? "Close" : "Show " + g.members.length),
      el("span", "hx-car", open ? "\u25B4" : "\u25BE", {"aria-hidden": "true"})
    ], {
      type: "button", "data-attn-grp": g.key, "aria-expanded": open ? "true" : "false",
      title: open ? "Collapse group" : "Show all " + g.members.length + " problems in a table"
    });
    var endedList = !open ? g.members.filter(function (c) { return !!c.ack_ended; }) : [];
    var kids = [
      el("div", "attn-grp-head", [
        el("div", "attn-grp-info", [
          el("div", "gl-cause-sev", [sevChip(g.worst.sev, sevOf(g.worst.sev).word)]),
          el("div", "attn-grp-body", [
            el("div", "attn-grp-title-row", [
              el("span", "attn-grp-title", null, {text: g.title, title: g.title}),
              el("span", "attn-cnt num", String(g.members.length)),
              g.worstDetail ? el("span", "attn-worst num", null, {text: g.worstDetail, title: "Worst: " + g.worstDetail}) : null
            ]),
            el("div", "attn-grp-sub", [
              g.siteSummary ? el("span", "gl-muted num", null, {text: g.siteSummary}) : siteMark(g.worst.site),
              el("span", "attn-grp-chips", chipKids),
              toggle
            ])
          ])
        ]),
        attnActionStrip(g.members, formKey, g.title, anchorKey)
      ]),
      endedList.length ? el("div", "attn-ended", null, {role: "status", text: endedList[0].ack_ended + (endedList.length > 1 ? " (+" + (endedList.length - 1) + " more)" : "")}) : null,
      attnAckFormNode(formKey)
    ];
    if (open) {
      var gTicks = ATTN.ticks[g.key] || Object.create(null);
      var ticked = g.members.filter(function (c) { return !!gTicks[c.key]; });
      var overLimit = ticked.length > HX_MAX_BATCH;
      var showLimit = g.members.length > HX_MAX_BATCH || overLimit;
      var hidePay = attnHidePayload(ticked, "tick|" + g.key, g.key);
      var like = attnLikeThis(g.members);
      var ce = canHide();
      var tbody = el("tbody", null, g.members.map(function (c) {
        var m = (ix && ix.memberByKey && ix.memberByKey[c.key]) || {};
        var nm = attnMemberName(c, ix);
        var isNever = !!(c.hide_policy && c.hide_policy.hide === "never");
        var detailTxt = m.detail || ((c.kind === "capacity" && c.obj_kind === "vol" && volPct(c)) ? pctTxt(volPct(c)) : c.title);
        var sinceVal = isNum(m.since) ? m.since : c.since;
        return el("tr", c.ack_ended ? "attn-tr-ended" : "", [
          ce ? el("td", "attn-c-tick", [
            el("input", "attn-tick", null, {
              type: "checkbox", checked: !!gTicks[c.key],
              "data-attn-tick": JSON.stringify([g.key, c.key]),
              "aria-label": "Tick " + nm
            })
          ]) : null,
          el("td", "attn-c-name", [
            el("a", "attn-mlink", [el("span", null, null, {text: nm, title: c.title}), el("span", "gl-chev", "\u203A", {"aria-hidden": "true"})], {
              href: "#overview/cause/" + encodeURIComponent(c.id), title: "Details: " + c.title
            }),
            isNever ? el("span", "attn-always sm", "Always shown", {title: c.hide_policy.why || ""}) : null,
            c.ack_ended ? el("div", "attn-ended-sm", null, {text: c.ack_ended}) : null
          ]),
          el("td", "attn-c-det num", null, {text: detailTxt, title: detailTxt}),
          el("td", "attn-c-since num", null, {text: attnSinceText(sinceVal), title: isNum(sinceVal) ? attnSinceText(sinceVal) : "Start time unknown"})
        ], {"data-vn-key": "attn:m:" + c.key});
      }));
      var tbl = el("table", "attn-tbl", [
        el("colgroup", null, [
          ce ? el("col", "attn-c-tick") : null,
          el("col", "attn-c-name"),
          el("col", "attn-c-det"),
          el("col", "attn-c-since")
        ]),
        el("thead", null, [el("tr", null, [
          ce ? el("th", "attn-c-tick", [el("span", "sr-only", "Tick")]) : null,
          el("th", "attn-c-name", "Name"),
          el("th", "attn-c-det", "Detail"),
          el("th", "attn-c-since", "Since")
        ])]),
        tbody
      ]);
      var openKids = [tbl];
      if (ce) {
        var tickKeysStr = attnEncodeKeys(ticked.map(function (c) { return c.key; }));
        var statusTxt = overLimit
          ? (ticked.length + " ticked \u2014 " + HX_MAX_BATCH + " at most at once")
          : (ticked.length && !hidePay.targets.length)
            ? (ticked.length + " ticked \u00B7 always shown (acknowledge only)" + (showLimit ? " \u00B7 " + HX_MAX_BATCH + " at most at once" : ""))
            : ticked.length
              ? (ticked.length + " ticked" + (showLimit ? " \u00B7 " + HX_MAX_BATCH + " at most at once" : ""))
              : ("Tick members to act" + (showLimit ? " \u00B7 " + HX_MAX_BATCH + " at most at once" : ""));
        var barKids = [
          el("span", "attn-bar-st num" + (overLimit ? " over" : ""), statusTxt),
          el("button", "gl-btn sm attn-btn", "Acknowledge ticked", {
            type: "button", disabled: !ticked.length || overLimit,
            "data-attn-tick-ack": g.key, "data-attn-keys": tickKeysStr,
            "data-attn-lbl": plural(ticked.length, "problem"),
            title: overLimit ? (HX_MAX_BATCH + " at most at once") : (!ticked.length ? "Tick members to act" : "Acknowledge ticked members")
          }),
          el("button", "gl-btn sm attn-btn", "Hide ticked", {
            type: "button", disabled: !hidePay.targets.length || overLimit,
            "data-hxa-keep": "1", "data-hxa-open": "tick|" + g.key,
            "data-attn-tick-hide": g.key, "data-attn-keys": tickKeysStr,
            title: overLimit ? (HX_MAX_BATCH + " at most at once") : (ticked.length && !hidePay.targets.length ? "Ticked items are always shown" : "Hide or ignore ticked members")
          })
        ];
        if (like) {
          barKids.push(el("button", "gl-btn sm ghost attn-btn", "Hide all " + like.count + " like this", {
            type: "button", "data-attn-rule": JSON.stringify([like.scope, like.what, like.value]),
            title: like.label || ""
          }));
        }
        openKids.push(el("div", "attn-grp-bar", barKids));
        var tickAf = attnAckFormNode(tickFormKey);
        if (tickAf) openKids.push(tickAf);
      }
      kids.push(el("div", "attn-grp-open", openKids, {"data-vn-key": "attn:go:" + g.key}));
    }
    var grpAttrs = {"data-vn-key": "attn:g:" + g.key};
    if (g.dataGo) grpAttrs["data-go"] = g.dataGo;
    return el("div", "attn-grp s-" + sevCls + (g.extraCls ? " " + g.extraCls : "") + (open ? " open" : ""), kids, grpAttrs);
  }
  function attnRenderList(vnKey, items, extraCls) {
    var ix = attnIndex((ST.data && ST.data.causes) || []);
    return el("div", "gl-causes attn-list" + (extraCls ? " " + extraCls : ""), items.map(function (it) {
      return it.group ? attnGroupCard(it, ix) : attnRowCard(it.c);
    }), {"data-vn-key": vnKey});
  }
  function attnAckMetaText(a) {
    a = a || {};
    var whoParts = [];
    if (a.who) whoParts.push(a.who);
    if (a.when) whoParts.push(hxStampText(a.when));
    if (a.note) whoParts.push(a.note);
    return whoParts.join(" \u00B7 ");
  }
  function attnBeingWorkedSection(ackedCauses, ix) {
    if (!ackedCauses || !ackedCauses.length) return null;
    var items = attnGroupItems(ackedCauses, ix);
    var shown = ATTN.bwAll ? items : items.slice(0, 3);
    var rows = shown.map(function (it) {
      if (!it.group) {
        var c0 = it.c;
        var a0 = c0.ack || {};
        var who0 = attnAckMetaText(a0);
        var ks0 = attnEncodeKeys([c0.key]);
        var busy0 = !!ATTN.unackBusy[ks0];
        return el("div", "attn-bw-row", [
          el("span", "attn-bw-tag", "Being worked"),
          el("a", "attn-bw-name", null, {href: "#overview/cause/" + encodeURIComponent(c0.id), text: c0.title, title: c0.title + " \u2014 details"}),
          el("span", "attn-bw-who", null, {text: who0, title: who0}),
          canHide() ? el("button", "gl-btn sm ghost attn-undo", busy0 ? "Undoing\u2026" : "Undo", {
            type: "button", disabled: busy0, "data-attn-unack": ks0, "data-attn-lbl": c0.title,
            title: "Put back in active problems"
          }) : null
        ], {"data-vn-key": "attn:bw:s:" + c0.key});
      }
      var ms = it.members;
      var shownKeys = ms.map(function (c) { return c.key; });
      var allKs = attnEncodeKeys(shownKeys);
      var allOver = shownKeys.length > HX_MAX_BATCH;
      var allBusy = !!ATTN.unackBusy[allKs];
      var memberRows = ms.map(function (c) {
        var m = (ix && ix.memberByKey && ix.memberByKey[c.key]) || {};
        var a = m.ack || c.ack || {};
        var nm = attnMemberName(c, ix);
        var who = attnAckMetaText(a);
        var mKs = attnEncodeKeys([c.key]);
        var mBusy = !!ATTN.unackBusy[mKs];
        return el("div", "attn-bw-member", [
          el("a", "attn-bw-mname", null, {href: "#overview/cause/" + encodeURIComponent(c.id), text: nm, title: c.title + " \u2014 details"}),
          el("span", "attn-bw-who", null, {text: who, title: who}),
          canHide() ? el("button", "gl-btn sm ghost attn-undo", mBusy ? "Undoing\u2026" : "Undo", {
            type: "button", disabled: mBusy, "data-attn-unack": mKs, "data-attn-lbl": nm,
            title: "Put " + nm + " back in active problems"
          }) : null
        ], {"data-vn-key": "attn:bw:m:" + c.key});
      });
      return el("div", "attn-bw-grp", [
        el("div", "attn-bw-ghead", [
          el("span", "attn-bw-tag", "Being worked"),
          el("span", "attn-cnt num", String(ms.length)),
          el("span", "attn-bw-name", null, {text: it.title, title: it.title}),
          canHide() && allOver ? el("span", "attn-limit", HX_MAX_BATCH + " at most at once") : null,
          canHide() ? el("button", "gl-btn sm ghost attn-undo", allBusy ? "Undoing\u2026" : "Undo all", {
            type: "button", disabled: allBusy || allOver, "data-attn-unack": allKs, "data-attn-lbl": it.title,
            title: allOver ? (HX_MAX_BATCH + " at most at once") : ("Put these " + ms.length + " back in active problems")
          }) : null
        ]),
        el("div", "attn-bw-members", memberRows)
      ], {"data-vn-key": "attn:bw:g:" + it.key});
    });
    if (items.length > 3) {
      rows.push(el("button", "gl-fold attn-bw-more", [
        el("span", "gl-chev", ATTN.bwAll ? "\u25BE" : "\u25B8", {"aria-hidden": "true"}),
        el("span", null, ATTN.bwAll ? "Show fewer" : (items.length - 3) + " more being worked \u2014 show them")
      ], {type: "button", "data-attn-bwmore": "1", "aria-expanded": ATTN.bwAll ? "true" : "false"}));
    }
    return el("div", "attn-bw", [
      el("div", "attn-bw-head", [
        el("span", "attn-bw-title num", "Being worked (" + ackedCauses.length + ")")
      ]),
      el("div", "attn-bw-list", rows)
    ], {"data-vn-key": "attn:bwsec"});
  }

  /* ---------- delegated listeners for Needs attention ---------- */
  document.addEventListener("click", function (ev) {
    var t = ev.target && ev.target.closest ? ev.target.closest(
      "[data-attn-ackopen],[data-attn-ack-save],[data-attn-ack-cancel],[data-attn-unack]," +
      "[data-attn-grp],[data-attn-hidemenu],[data-attn-pop],[data-attn-rule]," +
      "[data-attn-tick-ack],[data-attn-tick-hide],[data-attn-bwmore]," +
      "[data-attn-refresh],[data-attn-notice-dismiss]"
    ) : null;
    if (ATTN.menu && (!ev.target || !ev.target.closest || (!ev.target.closest(".attn-menu") && !ev.target.closest("[data-attn-hidemenu]")))) {
      attnCloseMenu();
    }
    if (!t) return;
    function at(n) { return t.getAttribute("data-attn-" + n); }
    if (t.hasAttribute("data-attn-refresh")) {
      attnResetWork(true);
      renderPane("overview");
      ST.countdown = REFRESH_SEC;
      fetchData(true);
    } else if (t.hasAttribute("data-attn-notice-dismiss")) {
      ATTN.notice = null;
      renderPane("overview");
    } else if (t.hasAttribute("data-attn-ackopen")) {
      if (!attnCanStartHold()) return;
      ATTN.notice = null;
      attnCloseMenu(true);
      if (HX.pop) hxClosePop(false, true);
      var fk = at("ackopen");
      if (ATTN.ackForm && ATTN.ackForm.formKey === fk) {
        ATTN.ackForm = null;
        ATTN.ackFocus = false;
        if (!attnIsHeld()) ATTN.holdUntil = 0;
      } else {
        ATTN.ackForm = {formKey: fk, keys: attnDecodeKeys(at("keys")), label: at("lbl") || "", note: "", busy: false, err: "", openRev: ATTN.listRev};
        ATTN.ackFocus = true;
        attnTouchHold();
      }
      renderPane("overview");
    } else if (t.hasAttribute("data-attn-tick-ack")) {
      if (!attnCanStartHold()) return;
      ATTN.notice = null;
      attnCloseMenu(true);
      if (HX.pop) hxClosePop(false, true);
      var gkAck = at("tick-ack");
      var tKeys = attnDecodeKeys(at("keys"));
      if (!tKeys.length || tKeys.length > HX_MAX_BATCH) return;
      var tickFk = "tick:" + gkAck;
      var tickLbl = at("lbl") || plural(tKeys.length, "problem");
      if (ATTN.ackForm && ATTN.ackForm.formKey === tickFk) {
        ATTN.ackForm.keys = tKeys;
        ATTN.ackForm.label = tickLbl;
      } else {
        ATTN.ackForm = {formKey: tickFk, keys: tKeys, label: tickLbl, note: "", busy: false, err: "", openRev: ATTN.listRev};
      }
      ATTN.ackFocus = true;
      attnTouchHold();
      renderPane("overview");
    } else if (t.hasAttribute("data-attn-ack-save")) {
      attnCommitAck();
    } else if (t.hasAttribute("data-attn-ack-cancel")) {
      ATTN.ackForm = null;
      ATTN.ackFocus = false;
      if (!attnIsHeld()) ATTN.holdUntil = 0;
      renderPane("overview");
    } else if (t.hasAttribute("data-attn-unack")) {
      var uRaw = at("unack") || "";
      var uKeys = attnDecodeKeys(uRaw);
      var uLbl = at("lbl") || plural(uKeys.length, "problem");
      if (!uKeys.length || ATTN.unackBusy[uRaw] || uKeys.length > HX_MAX_BATCH) return;
      var unackRev = (typeof ATTN.listRev === "number") ? ATTN.listRev : HX.rev;
      ATTN.notice = null;
      ATTN.unackBusy[uRaw] = true;
      renderPane("overview");
      hxPost({op: "unack", revision: unackRev, keys: uKeys}, {
        quiet409: true,
        undoMsg: "Back in active problems: " + uLbl,
        onOk: function () { delete ATTN.unackBusy[uRaw]; attnResetWork(true); renderPane("overview"); },
        onErr: function (code, msg, status) {
          delete ATTN.unackBusy[uRaw];
          if (status === 409) {
            attnResetWork(false);
            ATTN.notice = {msg: ATTN_CONFLICT_MSG};
            renderPane("overview");
          } else {
            ATTN.notice = {msg: hxErrLine(code, msg)};
            renderPane("overview");
            ST.etag = "";
            fetchData(false);
          }
        }
      });
    } else if (t.hasAttribute("data-attn-grp")) {
      var gk = at("grp");
      ATTN.openGrps[gk] = !ATTN.openGrps[gk];
      if (!ATTN.openGrps[gk]) {
        if (ATTN.ticks[gk]) delete ATTN.ticks[gk];
        if (ATTN.ackForm && ATTN.ackForm.formKey === "tick:" + gk) ATTN.ackForm = null;
        if (!attnIsHeld()) ATTN.holdUntil = 0;
      }
      renderPane("overview");
    } else if (t.hasAttribute("data-attn-bwmore")) {
      ATTN.bwAll = !ATTN.bwAll;
      renderPane("overview");
    } else if (t.hasAttribute("data-attn-hidemenu")) {
      ev.preventDefault();
      ev.stopPropagation();
      if (!attnCanStartHold()) return;
      ATTN.notice = null;
      var mKey = at("menu-key") || "";
      var mAnchor = t;
      if (ATTN.ackForm) {
        ATTN.ackForm = null;
        ATTN.ackFocus = false;
        renderPane("overview");
        var reBtn = document.querySelector('[data-hxa-open="' + CSS.escape(mKey) + '"]');
        if (reBtn) mAnchor = reBtn;
      }
      var mCs = attnCausesByKeys(attnDecodeKeys(at("hidemenu")));
      attnOpenHideMenu(mAnchor, mCs, mKey);
    } else if (t.hasAttribute("data-attn-pop")) {
      ev.preventDefault();
      ev.stopPropagation();
      if (!attnCanStartHold()) return;
      ATTN.notice = null;
      var pKey = at("pop-key") || "";
      var anchor = (ATTN.menu && ATTN.menuAnchor && ATTN.menuAnchor.isConnected) ? ATTN.menuAnchor : t;
      attnCloseMenu(true);
      if (ATTN.ackForm) {
        ATTN.ackForm = null;
        ATTN.ackFocus = false;
        renderPane("overview");
        var reAnchor = document.querySelector('[data-hxa-open="' + CSS.escape(pKey) + '"]');
        if (reAnchor) anchor = reAnchor;
      }
      var pCs = attnCausesByKeys(attnDecodeKeys(at("pop")));
      var pay = attnHidePayload(pCs, pKey, "");
      if (pay.targets.length) hxOpenPop(anchor, pay.targets, pKey, pay.opts);
    } else if (t.hasAttribute("data-attn-tick-hide")) {
      ev.preventDefault();
      ev.stopPropagation();
      if (!attnCanStartHold()) return;
      ATTN.notice = null;
      var gkHide = at("tick-hide");
      var hAnchor = t;
      if (ATTN.ackForm) {
        ATTN.ackForm = null;
        ATTN.ackFocus = false;
        renderPane("overview");
        var reHide = document.querySelector('[data-hxa-open="' + CSS.escape("tick|" + gkHide) + '"]');
        if (reHide) hAnchor = reHide;
      }
      var hCs = attnCausesByKeys(attnDecodeKeys(at("keys")));
      if (hCs.length > HX_MAX_BATCH) return;
      var hPay = attnHidePayload(hCs, "tick|" + gkHide, gkHide);
      if (hPay.targets.length) hxOpenPop(hAnchor, hPay.targets, "tick|" + gkHide, hPay.opts);
    } else if (t.hasAttribute("data-attn-rule")) {
      ev.preventDefault();
      ev.stopPropagation();
      ATTN.notice = null;
      attnCloseMenu(true);
      if (ATTN.ackForm) { ATTN.ackForm = null; ATTN.ackFocus = false; }
      if (!attnIsHeld()) ATTN.holdUntil = 0;
      renderPane("overview");
      try {
        var rParts = JSON.parse(at("rule") || "[]");
        if (rParts.length === 3) hxOpenRulePrefill(rParts[0], rParts[1], rParts[2], "overview");
      } catch (e) {}
    }
  });
  document.addEventListener("change", function (ev) {
    var t = ev.target;
    if (!t || !t.hasAttribute || !t.hasAttribute("data-attn-tick")) return;
    var pair;
    try { pair = JSON.parse(t.getAttribute("data-attn-tick") || "[]"); } catch (e) { return; }
    if (!Array.isArray(pair) || pair.length !== 2) return;
    var gk = pair[0], ck = pair[1];
    if (t.checked && !attnCanStartHold()) {
      t.checked = false;
      return;
    }
    if (!ATTN.ticks[gk]) ATTN.ticks[gk] = Object.create(null);
    if (t.checked) ATTN.ticks[gk][ck] = true;
    else delete ATTN.ticks[gk][ck];
    if (ATTN.ackForm && ATTN.ackForm.formKey === "tick:" + gk) {
      var curKeys = attnTickedKeysForGroup(gk);
      if (!curKeys.length) {
        ATTN.ackForm = null;
        ATTN.ackFocus = false;
      } else {
        ATTN.ackForm.keys = curKeys;
        ATTN.ackForm.label = plural(curKeys.length, "problem");
      }
    }
    if (attnIsHeld()) attnTouchHold();
    else ATTN.holdUntil = 0;
    renderPane("overview");
  });
  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape") {
      if (ATTN.menu) {
        attnCloseMenu();
        ev.stopPropagation();
        return;
      }
      if (ATTN.ackForm) {
        ATTN.ackForm = null;
        ATTN.ackFocus = false;
        if (!attnIsHeld()) ATTN.holdUntil = 0;
        renderPane("overview");
        ev.stopPropagation();
      }
    } else if (ev.key === "Enter" && ev.target && ev.target.hasAttribute && ev.target.hasAttribute("data-attn-ack-inp")) {
      ev.preventDefault();
      attnCommitAck();
    }
  }, true);
  window.addEventListener("resize", function () { attnCloseMenu(); });
  window.addEventListener("hashchange", function () { attnCloseMenu(); });
  window.addEventListener("scroll", function (ev) {
    if (!ATTN.menu || (ev.target && ev.target.closest && ev.target.closest(".attn-menu"))) return;
    if (ATTN.menuAnchor && ATTN.menuAnchor.isConnected && ATTN.menuAnchor.getClientRects().length) {
      attnPlaceMenu(ATTN.menu, ATTN.menuAnchor);
    } else {
      attnCloseMenu();
    }
  }, true);

  /* ---------- delegated listeners for Hide / Ignore ---------- */
  document.addEventListener("click", function (ev) {
    var t = ev.target && ev.target.closest ? ev.target.closest("[data-hx-open],[data-hx-sheet],[data-hx-tab],[data-hx-filter],[data-hx-ticked],[data-hx-lunfold]") : null;
    if (HX.pop && ev.target && ev.target.isConnected && !ev.target.closest(".hx-pop") && !ev.target.closest("[data-hxa-keep]") && !(t && (t.hasAttribute("data-hx-open") || t.hasAttribute("data-hx-ticked")))) {
      hxClosePop(false);
    }
    if (!t) return;
    function at(n) { return t.getAttribute("data-" + n); }
    if (t.hasAttribute("data-hx-open")) {
      ev.preventDefault();
      ev.stopPropagation();
      var key = at("hx-open"), idx = key.indexOf("|");
      var kind = key.slice(0, idx), id = key.slice(idx + 1);
      var obj = hxFindObj(kind, id);
      if (kind === "copy" && obj && !obj.state && !obj.health_label && hasHide()) {
        var openRev = HX.rev;
        fetch(HIDE_SRC + "?kind=copy&id=" + encodeURIComponent(id), {credentials: "same-origin", cache: "no-store"})
          .then(function (r) {
            return readResponseJson(r).then(function (doc) { return {ok: r.ok, doc: doc || {}}; });
          })
          .then(function (res) {
            var enriched = obj;
            if (res.ok && res.doc.object) {
              HX.detailCache["copy|" + id] = {object: res.doc.object, state: res.doc.state || res.doc.object.hx || null, rev: res.doc.revision};
              enriched = Object.assign({}, res.doc.object, {hx: res.doc.state || res.doc.object.hx || obj.hx});
            }
            hxOpenPop(t, [{kind: kind, id: id, obj: enriched}], key, {openRev: openRev});
          })
          .catch(function () {
            hxOpenPop(t, [{kind: kind, id: id, obj: obj}], key, {openRev: openRev});
          });
      } else if (obj) {
        hxOpenPop(t, [{kind: kind, id: id, obj: obj}], key);
      }
    } else if (t.hasAttribute("data-hx-ticked")) {
      ev.preventDefault();
      var ts = tickedKeys().map(function (k) {
        var ref = pinRef(k), obj = hxFindObj(ref.kind, ref.id);
        return obj ? {kind: ref.kind, id: ref.id, obj: obj} : null;
      }).filter(Boolean);
      if (ts.length) hxOpenPop(t, ts, "ticked:" + ts.length);
    } else if (t.hasAttribute("data-hx-sheet")) {
      ev.preventDefault();
      HX.tab = at("hx-sheet") || HX.tab;
      hxFetchSheet(true);
      nav("#" + (ST.tab || "netapp") + "/hidden/" + HX.tab);
    } else if (t.hasAttribute("data-hx-tab")) {
      HX.tab = at("hx-tab");
      HX.ticksErr = "";
      nav("#" + (ST.tab || "netapp") + "/hidden/" + HX.tab, {replace: true});
    } else if (t.hasAttribute("data-hx-filter")) {
      HX.filter = at("hx-filter");
      HX.ticksErr = "";
      refreshOpenSheet();
    } else if (t.hasAttribute("data-hx-lunfold")) {
      var vid = at("hx-lunfold");
      HX.lunOpen[vid] = !HX.lunOpen[vid];
      refreshOpenSheet();
    }
  });
  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape" && HX.pop) {
      ev.stopPropagation();
      ev.preventDefault();
      hxClosePop(true);
    }
  }, true);
  window.addEventListener("resize", function () { if (HX.pop) hxClosePop(false); });
  window.addEventListener("hashchange", function () { if (HX.pop) hxClosePop(false); });
  window.addEventListener("popstate", function () { if (HX.pop) hxClosePop(false); });
  window.addEventListener("scroll", function (ev) {
    if (!HX.pop || (ev.target && ev.target.closest && ev.target.closest(".hx-pop"))) return;
    var a = HX.pop.anchor;
    if ((!a || !a.isConnected) && HX.pop.key) {
      a = document.querySelector('[data-hxa-open="' + CSS.escape(HX.pop.key) + '"], [data-hx-open="' + CSS.escape(HX.pop.key) + '"]');
      if (a) HX.pop.anchor = a;
    }
    hxPlacePop(HX.pop.el, a && a.isConnected ? a : null);
  }, true);

  /* ---------- 1.207.0: VM history (n6) ---------- */
  var VMH = null;
  function vmFind(idOrName) {
    var list = allHosts(ST.data);
    for (var i = 0; i < list.length; i++) {
      var vms = list[i].host.vms || [];
      for (var k = 0; k < vms.length; k++) {
        var v = vms[k];
        if (v.key === idOrName || v.id === idOrName || v.name === idOrName) {
          return {vm: v, host: list[i].host, cluster: list[i].cluster, vc: list[i].vc};
        }
      }
    }
    return null;
  }
  function vmNameNode(vm) {
    if (!VMH) return el("span", "gl-vmname", null, {text: vm.name, title: vm.name});
    return el("a", "gl-vmname vmh-link", [
      el("span", null, null, {text: vm.name}),
      el("span", "gl-chev", "\u203A", {"aria-hidden": "true"})
    ], {href: "#vmware/vm/" + encodeURIComponent(vm.key || vm.id || vm.name), title: "Open VM " + vm.name + " (history)"});
  }
  function vmFactsBlock(f, fallback) {
    var vm = (f && f.vm) || fallback || {};
    var unknown = "not known - not in the inventory now";
    if (!f && vm.in_inventory === false) {
      return kvList([
        kv("Where", (vm.site || "no center") + " \u00B7 not in the inventory now"),
        kv("Service", unknown),
        kv("Priority", vm.pri || unknown),
        kv("Power", vm.power || unknown),
        kv("Size now", unknown),
        kv("HA", unknown)
      ]);
    }
    var h = (f && f.host) || {};
    var cl = (f && f.cluster) || {};
    var hostName = h.short || h.name || vm.host_short || vm.host || "";
    var hostId = h.id || vm.host_id || hostName;
    var hostNode = hostName ? el("a", null, null, {href: "#vmware/host/" + encodeURIComponent(hostId), text: hostName}) : "\u2014";
    var whereBits = [(h.site || vm.site || "no center")];
    if (cl.name || vm.cluster) whereBits.push("cluster " + (cl.name || vm.cluster));
    return kvList([
      kv("Where", [whereBits.join(" \u00B7 ") + " \u00B7 host ", hostNode]),
      kv("Service", (vm.svc || "Other") + (vm.pri ? " (" + vm.pri + ")" : "")),
      kv("Power", vm.power || "\u2014"),
      kv("Size now", vm.sizing || "\u2014", {num: true}),
      kv("HA", vm.ha || "\u2014")
    ]);
  }
  function detailVm(id, tab, isRefresh) {
    var f = vmFind(id);
    var extra = VMH ? VMH.vmHistory(id, {tab: tab, isRefresh: !!isRefresh}) : null;
    var fb = VMH ? VMH.vmFacts(id) : null;
    if (!f && !fb && !extra) {
      return openSheet({title: id, sub: "Not in the last read", crumbs: crumbsFor(tab, id), body: el("p", null, "This VM is in no vCenter the portal read."), isRefresh: isRefresh});
    }
    var vmObj = (f && f.vm) || fb || {name: id};
    var hObj = (f && f.host) || {site: vmObj.site || "", short: vmObj.host_short || "", name: vmObj.host || "", id: vmObj.host_id || ""};
    var hostLbl = hObj.short || hObj.name || "";
    var body = [vmFactsBlock(f, fb)];
    if (extra) body.push(extra);
    var off = /off/i.test(String(vmObj.power || ""));
    var crumbs = [{label: "VI & NetApp", hash: "#overview"}, {label: "VMware", hash: "#vmware"}];
    if (hostLbl) crumbs.push({label: hostLbl, hash: "#vmware/host/" + encodeURIComponent(hObj.id || hostLbl)});
    var vmName = (fb && fb.name) || vmObj.name || id;
    crumbs.push({label: vmName});
    openSheet({
      eyebrow: "VM \u00B7 " + (hObj.site || "no center"),
      title: vmName,
      sev: off ? "notread" : null,
      sevText: off ? "Powered off" : null,
      sub: (vmObj.svc || "") + (hostLbl ? " \u00B7 on " + hostLbl : ""),
      crumbs: crumbs,
      body: body,
      isRefresh: isRefresh
    });
  }
  if (!WALL && !ONLY_TAB && VM_HIST_SRC && typeof window.VMHistory === "function") {
    VMH = window.VMHistory({
      src: VM_HIST_SRC,
      el: el,
      sevChip: sevChip,
      foldBtn: foldBtn,
      siteMark: siteMark,
      nav: nav,
      ST: ST,
      sheetOpen: sheetOpen,
      refreshOpenSheet: refreshOpenSheet,
      renderPane: renderPane
    });
  }

  /* ---------- boot ---------- */
  window.__viOps = {
    closeSheet: function () { closeSheet(false); },
    refresh: function () { fetchData(true); },
    token: csrfToken,
    getData: function () { return ST.data; }
  };
  mountShell();
  if (!WALL && !ONLY_TAB && RS_SRC) {
    document.addEventListener("vi-rightsize-updated", renderHeaderState);
    rightsize("init", RS_SRC, {site: ST.site, toast: toast, setSite: setSite});
  }
  if (!WALL) {
    if (!window.location.hash || window.location.hash === "#") {
      history.replaceState({gl: 1, depth: 0}, "", "#" + ST.tab);
    } else if (!history.state) {
      history.replaceState({gl: 1, depth: 0}, "", window.location.hash);
    }
    renderAll(false);
    onRoute(parseHash());
  } else {
    renderWall();
    window.addEventListener("resize", fitWall);
    if (document.fonts && document.fonts.ready) {
      document.fonts.ready.then(fitWall);
      document.fonts.addEventListener("loadingdone", fitWall);
    }
  }
  fetchData(false);

  if (!FREEZE && !TEST_MODE) {
    setInterval(function () {
      if (ST.paused) return;
      if (attnIsHeld()) {
        if (!ATTN.holdUntil) attnTouchHold();
        if (Date.now() >= ATTN.holdUntil) {
          attnResetWork(false);
          ATTN.notice = {msg: ATTN_HOLD_EXPIRED_MSG};
          ST.etag = "";
          ST.countdown = REFRESH_SEC;
          if (!WALL && ST.data) renderPane("overview");
          fetchData(false);
        }
        return;
      }
      if (ATTN.owed && !attnOpsSettling()) {
        ATTN.owed = false;
        ST.etag = "";
        ST.countdown = REFRESH_SEC;
        if (hasHide() && HX.owed) hxFetchSheet(true);
        fetchData(false, {fromTimer: true});
        return;
      }
      ST.countdown = ST.countdown <= 1 ? REFRESH_SEC : (ST.countdown - 1);
      if (ST.countdown === REFRESH_SEC) fetchData(false, {fromTimer: true});
    }, 1000);
  }
})();
