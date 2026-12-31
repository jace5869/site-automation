/* 1.167.0: Demands tracker (/portal/demands) - Register, Board, Detail sheet.
   Self-contained client matching the approved mock3 layout inside the portal shell.
   No inline scripts or inline styles (CSP safe). All user/docx/rich-text escaped first. */
(function () {
  "use strict";

  var app = document.getElementById("demands-app");
  if (!app) return;
  var dialog = document.getElementById("dm-dialog");
  var noticeEl = document.getElementById("dm-notice");
  var BASE = app.getAttribute("data-base") || "/portal/";
  var ME = app.getAttribute("data-user") || "";
  var PAGE_TITLE = app.getAttribute("data-title") || "Demands";
  var TOKEN = (document.querySelector('meta[name="portal-token"]') || {}).content || "";

  var ICONS = {
    search: "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0M15 15l6 6",
    link: "M10 13a5 5 0 0 0 7 0l3-3a5 5 0 0 0-7-7l-2 2M14 11a5 5 0 0 0-7 0l-3 3a5 5 0 0 0 7 7l2-2",
    chev: "m9 5 7 7-7 7",
    table: "M3 4h18v16H3z M3 9h18 M3 14h18 M9 9v11",
    board: "M3 4h18v16H3z M9 4v16 M15 4v16",
    chat: "M3 4h18v12H9l-5 5v-5H3z",
    upload: "M12 16V3m-5 5 5-5 5 5 M4 15v5h16v-5",
    plus: "M12 4v16M4 12h16",
    share: "M10 14 20 4 M13 4h7v7 M9 6H4v14h14v-5",
    grip: "M8 5h1m5 0h1M8 10h1m5 0h1M8 15h1m5 0h1M8 20h1m5 0h1",
    clip: "m8 13 7-7a3 3 0 0 1 4 4L9 20a5 5 0 0 1-7-7l10-10",
    doc: "M5 2h10l4 4v16H5z M14 2v5h5 M8 12h8 M8 16h6",
    ext: "M14 3h7v7 M10 14 21 3 M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"
  };

  var VIEWS = ["All", "Mine", "Needs first look", "Stale over 14 days"];
  var DEFAULT_LABELS = ["TAP", "Business case", "Quote", "Diagram", "Other"];  // 1.179.0: Business case replaces Email
  var FORMATS = [
    ["bold", "Bold", "B", "Ctrl+B", "dm-fmt-bold"],
    ["italic", "Italic", "I", "Ctrl+I", "dm-fmt-italic"],
    ["underline", "Underline", "U", "Ctrl+U", "dm-fmt-underline"],
    ["insertUnorderedList", "Bulleted list", "• ≡", "Ctrl+Shift+7", "dm-fmt-ul"],
    ["insertOrderedList", "Numbered list", "1. ≡", "Ctrl+Shift+8", "dm-fmt-ol"],
    ["link", "Link", "↗", "Ctrl+K", "dm-fmt-link"],
    ["code", "Code", "‹›", "Ctrl+Alt+C", "dm-fmt-code"],
    ["quote", "Quote", "“", "Ctrl+Alt+Q", "dm-fmt-quote"]
  ];

  var CARD_CN_RE = /^([A-Za-z][A-Za-z'-]*)\.([A-Za-z][A-Za-z'-]*)(?:\.[A-Za-z][A-Za-z'-]*)?\.([0-9]{6,20})$/;
  var CARD_CN_INLINE_RE = /\b([A-Za-z][A-Za-z'-]*)\.([A-Za-z][A-Za-z'-]*)(?:\.[A-Za-z][A-Za-z'-]*)?\.([0-9]{6,20})\b/g;

  var state = {
    view: "register",
    demandId: "",
    filter: "All",
    sort: "number",
    dir: 1,
    expanded: "",
    tab: "Artifacts",
    labelFilter: "All labels",
    fz: null,
    fzTone: "formal",
    fzView: "inline",
    allMessages: false,
    fullDescription: false,
    tapOpen: false,
    replyTo: null,
    editingId: null,
    dragged: "",
    stageView: "servicenow_with_ea_steps",
    snStates: ["Draft", "Submitted", "Screening", "Qualified", "Approved", "Completed"],
    snEaStates: ["Screening", "Qualified"],
    eaSteps: ["First look", "TAP drafting", "TAP review", "Presented"],
    stages: ["Intake", "First look", "TAP drafting", "TAP review", "Presented", "Funded", "Closed"],
    priorities: ["Low", "Medium", "High"],
    artifactLabels: DEFAULT_LABELS.slice(),
    allowedAttachments: [],
    canWrite: false,
    pageTitle: PAGE_TITLE,
    seenUsers: [],
    sync: { last_read_at: "", next_read_at: "", sn_url: "", interval_minutes: 15 },
    demands: [],
    total: 0,
    page: 1,
    pageSize: 25,
    laneCounts: {},
    localStage: "",
    detail: null,
    error: "",
    loading: true
  };

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function titleWord(w) {
    return w.split("'").map(function (seg) {
      return seg.split("-").map(function (sub) {
        return sub ? sub.charAt(0).toUpperCase() + sub.slice(1).toLowerCase() : sub;
      }).join("-");
    }).join("'");
  }

  function displayName(cn) {
    var s = String(cn == null ? "" : cn).trim();
    if (!s) return "";
    var m = s.match(CARD_CN_RE);
    if (!m) return s;
    return titleWord(m[2]) + " " + titleWord(m[1]);
  }

  function displayText(text) {
    var s = String(text == null ? "" : text);
    return s.replace(CARD_CN_INLINE_RE, function (full, last, first) {
      return titleWord(first) + " " + titleWord(last);
    });
  }

  function ic(k) {
    return '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="' + (ICONS[k] || "") + '"/></svg>';
  }

  function btn(label, act, icon, cls) {
    return '<button type="button" class="' + (cls || "") + '" data-act="' + esc(act) + '">' +
      (icon ? ic(icon) : "") + esc(label) + "</button>";
  }

  function notify(msg, ready) {
    if (!noticeEl) return;
    noticeEl.textContent = msg;
    if (ready) {
      var mark = document.createElement("span");
      mark.className = "chip s-ok";
      mark.textContent = "✓ ACT";
      noticeEl.prepend(mark, " ");
    }
    clearTimeout(notify._t);
    notify._t = setTimeout(function () { noticeEl.textContent = ""; }, 2800);
  }

  function fmtDate(iso) {
    if (!iso) return "";
    var m = String(iso).match(/^(\d{4})-(\d{2})-(\d{2})/);
    if (!m) return String(iso);
    var d = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 12, 0, 0));
    if (isNaN(d.getTime())) return String(iso);
    return d.toLocaleDateString("en-GB", { day: "numeric", month: "short", timeZone: "UTC" });
  }

  function fmtDateTime(iso) {
    if (!iso) return "";
    var d = new Date(iso);
    if (isNaN(d.getTime())) return String(iso);
    return d.toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hour12: false });
  }

  function fmtHHMM(iso) {
    if (!iso) return "";
    var d = new Date(iso);
    if (isNaN(d.getTime())) return String(iso);
    return d.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", hour12: false });
  }

  function fmtBytes(n) {
    var b = Number(n || 0);
    if (b >= 1048576) return (b / 1048576).toFixed(1) + " MB";
    return Math.max(1, Math.ceil(b / 1024)) + " KB";
  }

  function todayYMD() {
    return new Date().toISOString().slice(0, 10);
  }

  function extractYMD(val) {
    var m = String(val || "").trim().match(/^(\d{4}-\d{2}-\d{2})/);
    return m ? m[1] : "";
  }

  function isDueExtraLabel(label) {
    return /(?:^|\s)due(?:\s+date)?$/i.test(String(label || "").trim());
  }

  function optionsHtml(items, selected) {
    return items.map(function (v) {
      return "<option" + (v === selected ? " selected" : "") + ">" + esc(v) + "</option>";
    }).join("");
  }

  function syncLine() {
    var parts = [];
    if (state.sync && state.sync.last_read_at) {
      var line = "From ServiceNow, read " + fmtHHMM(state.sync.last_read_at);
      if (state.sync.next_read_at) line += " · next at " + fmtHHMM(state.sync.next_read_at);
      parts.push(line);
    } else {
      parts.push("ServiceNow not synced yet.");
    }
    if (state.sync && state.sync.import_label) {
      parts.push("Imported from ServiceNow: " + state.sync.import_label + ".");
    }
    return parts.join(" ");
  }

  function snReadNote(snReadAt) {
    var ts = snReadAt || (state.sync && state.sync.last_read_at) || "";
    return ts ? ("From ServiceNow, read " + fmtHHMM(ts)) : "ServiceNow not synced yet";
  }

  function snStateIndex(snState) {
    var s = String(snState || "").trim().toLowerCase();
    if (!s) return -1;
    for (var i = 0; i < state.snStates.length; i++) {
      if (String(state.snStates[i] || "").trim().toLowerCase() === s) return i;
    }
    return -1;
  }

  function isActiveEaSn(snState) {
    var s = String(snState || "").trim().toLowerCase();
    if (!s) return false;
    for (var i = 0; i < state.snEaStates.length; i++) {
      if (String(state.snEaStates[i] || "").trim().toLowerCase() === s) return true;
    }
    return false;
  }

  function snActiveRange() {
    var start = -1, end = -1;
    for (var i = 0; i < state.snStates.length; i++) {
      if (isActiveEaSn(state.snStates[i])) {
        if (start < 0) start = i;
        end = i;
      }
    }
    return [start, end];
  }

  function isCompletedRecord(r) {
    if (state.stageView === "both") {
      return r.stage_index === state.stages.length - 1;
    }
    var idx = snStateIndex(r.sn_state);
    return idx >= 0 && idx === state.snStates.length - 1;
  }

  function snColsClass() {
    var n = Math.max(4, Math.min(8, state.snStates.length || 6));
    return "dm-sncols-" + n;
  }

  var fields = {portfolio: "Portfolio", sn_state: "Stage", requested_by: "Requested by", ea_lead: "EA lead"};
  function isClosedStage(stage) {
    return ["completed", "canceled", "cancelled", "rejected"].includes(stage.trim().toLowerCase());
  }
  var presets = ["", "mine", "first_look", "stale"];
  var requestId = 0, typingTimer;
  var searchLabel = "Search number, title, portfolio, requested by";

  var sizes = [25, 50, 100];
  var sizeKey = "demands.pageSize";

  function queryParams(api) {
    var p = new URLSearchParams();
    if (api && state.view === "board") p.set("view", "board");
    else {
      p.set("page", state.page);
      p.set("size", state.pageSize);
    }
    if (state.localStage) p.set("local_stage", state.localStage);
    if (state.q) p.set("q", state.q);
    Object.keys(fields).forEach(function (key) {
      state.picks[key].forEach(function (value) { p.append(key, value); });
    });
    if (state.open || !api) p.set("open", state.open ? "1" : "0");
    if (state.filter !== "All") {
      if (!api) p.set("filter", state.filter);
      else if (state.filter === "Mine") p.set("mine", "1");
      else p.set("preset", presets[VIEWS.indexOf(state.filter)]);
    }
    p.set("sort", state.sort);
    p.set("dir", state.dir === 1 ? "asc" : "desc");
    return p;
  }

  function pageUrl(view, id) {
    var p = queryParams(false);
    p.set("view", view);
    if (id) {
      p.set("id", id);
      if (state.view === "board" || (state.view === "detail" && state.fromBoard)) p.set("from", "board");
    }
    return BASE + "demands" + "?" + p;
  }

  function updateList(typing, page) {
    clearTimeout(typingTimer);
    requestId++;
    state.page = page || 1;
    var pager = app.querySelector(".dm-pages");
    if (pager) pager.inert = true;
    history[typing ? "replaceState" : "pushState"]({view: state.view}, "", pageUrl(state.view));
    var count = app.querySelector(".dm-matches");
    if (count) count.textContent = "Searching…";
    if (typing) typingTimer = setTimeout(loadList, 250);
    else loadList(!!page);
  }

  function readRouteFromLocation() {
    var p = new URLSearchParams(location.search);
    var id = (p.get("id") || "").trim().toUpperCase();
    var v = (p.get("view") || (id ? "detail" : "register")).trim().toLowerCase();
    if (v !== "register" && v !== "board" && v !== "detail") v = id ? "detail" : "register";
    var f = p.get("filter") || "All";
    state.picks = {};
    Object.keys(fields).forEach(function (key) { state.picks[key] = Array.from(new Set(p.getAll(key))); });
    var size = Number(p.get("size"));
    if (!sizes.includes(size)) {
      try { size = Number(localStorage.getItem(sizeKey)); } catch (e) { /* storage disabled */ }
    }
    state.pageSize = sizes.includes(size) ? size : 25;
    var page = Number(p.get("page"));
    state.page = Number.isSafeInteger(page) && page > 0 ? page : 1;
    // Pin browser defaults in shared links and history before a later size change.
    if (v !== "detail" && (p.get("page") !== String(state.page) || p.get("size") !== String(state.pageSize))) {
      p.set("page", state.page);
      p.set("size", state.pageSize);
      history.replaceState(history.state, "", "?" + p + location.hash);
    }
    state.localStage = p.get("local_stage") || "";
    state.q = p.get("q") || "";
    state.open = p.get("open") !== "0" && !state.picks.sn_state.some(isClosedStage);
    state.fromBoard = p.get("from") === "board";
    state.sort = ["title", "portfolio", "stage", "ea_lead", "due_date"].includes(p.get("sort")) ? p.get("sort") : "number";
    state.dir = p.get("dir") === "desc" ? -1 : 1;
    if (presets.includes(f)) f = VIEWS[presets.indexOf(f)];
    if (VIEWS.indexOf(f) < 0) f = "All";
    state.view = v;
    state.demandId = id;
    state.filter = f;
  }

  function navigate(view, id) {
    if (view === "detail") state.fromBoard = state.view === "board";
    state.view = view;
    state.demandId = id || "";
    state.replyTo = null;
    state.editingId = null;
    state.allMessages = false;
    state.fullDescription = false;
    state.labelFilter = "All labels";
    var u = pageUrl(view, id);
    try { history.pushState({ view: view, id: id || "" }, "", u); } catch (e) { /* ignore */ }
    if (view === "detail" && id) {
      loadDetail(id);
    } else {
      loadList();
    }
  }

  function apiGet(path) {
    return fetch(BASE + path.replace(/^\//, ""), {
      credentials: "same-origin",
      headers: { "Accept": "application/json" }
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) {
        if (!r.ok) {
          var err = new Error(data.error || ("HTTP " + r.status));
          err.status = r.status;
          err.data = data;
          throw err;
        }
        return data;
      });
    });
  }

  function apiPost(path, payload) {
    return fetch(BASE + path.replace(/^\//, ""), {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-Portal-Token": TOKEN
      },
      body: JSON.stringify(payload || {})
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) {
        if (!r.ok) {
          var err = new Error(data.error || ("HTTP " + r.status));
          err.status = r.status;
          err.data = data;
          throw err;
        }
        return data;
      });
    });
  }

  function fileToBase64(file) {
    return new Promise(function (resolve, reject) {
      var reader = new FileReader();
      reader.onload = function () {
        var res = String(reader.result || "");
        var idx = res.indexOf(",");
        resolve(idx >= 0 ? res.slice(idx + 1) : res);
      };
      reader.onerror = function () { reject(new Error("Could not read file.")); };
      reader.readAsDataURL(file);
    });
  }

  function applyCommonMeta(doc) {
    state.stages = doc.stages || state.stages;
    state.eaSteps = doc.ea_steps || state.eaSteps;
    if (doc.stage_view) state.stageView = doc.stage_view;
    state.stageColors = doc.stage_colors === "servicenow" ? "servicenow" : "portal";
    if (Array.isArray(doc.sn_states) && doc.sn_states.length) state.snStates = doc.sn_states;
    if (Array.isArray(doc.sn_ea_states)) state.snEaStates = doc.sn_ea_states;
    state.priorities = doc.priorities || state.priorities;
    state.artifactLabels = doc.artifact_labels || state.artifactLabels;
    state.allowedAttachments = doc.allowed_attachments || state.allowedAttachments;
    state.canWrite = !!doc.can_write;
    state.actEnabled = doc.act_enabled !== false;
    if (!state.actEnabled && state.tab === "ACT review") state.tab = "Artifacts";
    state.seenUsers = doc.seen_users || [];
    state.sync = doc.sync || state.sync;
    if (doc.page_title) state.pageTitle = doc.page_title;
    if (doc.user) ME = doc.user;
  }

  function loadList(focusTable) {
    clearTimeout(typingTimer);
    var ticket = ++requestId;
    state.loading = !app.querySelector(".dm-filters");
    state.error = "";
    var params = queryParams(true);
    var count = app.querySelector(".dm-matches");
    if (count) count.textContent = "Searching…";

    apiGet("api/demands?" + params).then(function (doc) {
      if (ticket !== requestId) return;
      state.facets = doc.facets;
      state.lanes = doc.lanes;
      state.facets.sn_state = state.lanes;
      state.jump = doc.exact_number;
      state.matched = doc.matched;
      state.glance = doc.glance;
      state.quick = doc.quick_counts;
      applyCommonMeta(doc);
      var incoming = doc.demands || [];
      incoming.forEach(function (r) { trackReview(r.number, r); });
      state.demands = incoming;
      state.laneCounts = doc.lane_counts || {};
      if (doc.page && doc.page !== state.page) {
        state.page = doc.page;
        history.replaceState(history.state, "", pageUrl(state.view));
      }
      state.total = (doc.total != null) ? Number(doc.total) : state.demands.length;
      state.loading = false;
      render();
      var table = focusTable && app.querySelector(".dm-table");
      if (table) {
        table.tabIndex = -1;
        table.focus({preventScroll: true});
        table.scrollIntoView({block: "start"});
      }
    }).catch(function (err) {
      if (ticket !== requestId) return;
      state.loading = false;
      state.error = err.message || "Could not load " + state.pageTitle + ".";
      render();
    });
  }

  function loadDetail(num, allRevs) {
    clearTimeout(typingTimer);
    var ticket = ++requestId;
    state.loading = true;
    state.error = "";
    var url = "api/demands/" + encodeURIComponent(num) + (allRevs ? "?all_revisions=1" : "");
    apiGet(url).then(function (doc) {
      if (ticket !== requestId) return;
      applyCommonMeta(doc);
      if (state.view !== "detail" || state.demandId !== num) return;
      if (!state.detail || state.detail.demand.number !== num) {
        state.tab = state.actEnabled && history.state && history.state.actTab === num ? "ACT review" : "Artifacts";
      }
      state.detail = doc;
      trackReview(num, doc);
      state.loading = false;
      render();
    }).catch(function (err) {
      if (ticket !== requestId) return;
      state.loading = false;
      state.error = err.message || "Could not load demand.";
      render();
    });
  }

  /* ---- Safe rich-text rendering (escape EVERYTHING first, then apply ONLY allowed Markdown subset) ---- */
  function highlightMentions(escapedHtml, isUnread, allowHighlight) {
    if (!ME || !allowHighlight) return escapedHtml;
    var targets = [];
    var dn = displayName(ME);
    if (dn) targets.push(esc("@" + dn));
    if (ME && ME !== dn) targets.push(esc("@" + ME));
    var out = escapedHtml;
    targets.forEach(function (needle) {
      if (needle && out.indexOf(needle) >= 0) {
        out = out.split(needle).join(isUnread ? "<mark>" + needle + "</mark>" : "<strong>" + needle + "</strong>");
      }
    });
    return out;
  }

  function renderInlineSafe(escapedLine, isUnread, allowHighlight) {
    var codeSlots = [];
    var s = escapedLine.replace(/`([^`\n]+)`/g, function (_m, inner) {
      codeSlots.push("<code>" + inner + "</code>");
      return "\u0000CODE" + (codeSlots.length - 1) + "\u0000";
    });
    // Links: strictly http://, https://, or mailto: only (never javascript:, data:, etc.)
    s = s.replace(/\[([^\[\]\n]{1,200})\]\(([^()\s]{1,500})\)/g, function (full, lbl, href) {
      var trimmed = href.trim();
      if (/^(?:https?:\/\/|mailto:)/i.test(trimmed)) {
        return '<a href="' + trimmed + '" target="_blank" rel="noopener noreferrer">' + lbl + "</a>";
      }
      return full;
    });
    s = s.replace(/\*\*([^\n*][^\n]*?)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/__([^\n_][^\n]*?)__/g, "<u>$1</u>");
    s = s.replace(/(^|[^*])\*([^\n*]+?)\*(?!\*)/g, "$1<em>$2</em>");
    s = highlightMentions(s, isUnread, allowHighlight);
    for (var idx = 0; idx < codeSlots.length; idx++) {
      s = s.split("\u0000CODE" + idx + "\u0000").join(codeSlots[idx]);
    }
    return s;
  }

  function renderSafeMarkup(rawText, isUnread, allowHighlight) {
    var hl = allowHighlight !== false;
    var text = String(rawText == null ? "" : rawText).replace(/\r\n/g, "\n").replace(/\r/g, "\n");
    if (!text.trim()) return "";
    var lines = text.split("\n");
    var out = [];
    var i = 0;
    var n = lines.length;
    while (i < n) {
      var line = lines[i];
      if (/^\s*```/.test(line)) {
        var codeLines = [];
        i++;
        while (i < n && !/^\s*```/.test(lines[i])) {
          codeLines.push(esc(lines[i]));
          i++;
        }
        if (i < n) i++;
        out.push("<pre><code>" + codeLines.join("\n") + "</code></pre>");
        continue;
      }
      if (/^>\s?/.test(line)) {
        var qLines = [];
        while (i < n && /^>\s?/.test(lines[i])) {
          qLines.push(renderInlineSafe(esc(lines[i].replace(/^>\s?/, "")), isUnread, hl));
          i++;
        }
        out.push("<blockquote>" + qLines.join("<br>") + "</blockquote>");
        continue;
      }
      if (/^[-*]\s+/.test(line)) {
        var ulItems = [];
        while (i < n && /^[-*]\s+/.test(lines[i])) {
          ulItems.push("<li>" + renderInlineSafe(esc(lines[i].replace(/^[-*]\s+/, "")), isUnread, hl) + "</li>");
          i++;
        }
        out.push("<ul>" + ulItems.join("") + "</ul>");
        continue;
      }
      if (/^[0-9]+\.\s+/.test(line)) {
        var olItems = [];
        while (i < n && /^[0-9]+\.\s+/.test(lines[i])) {
          olItems.push("<li>" + renderInlineSafe(esc(lines[i].replace(/^[0-9]+\.\s+/, "")), isUnread, hl) + "</li>");
          i++;
        }
        out.push("<ol>" + olItems.join("") + "</ol>");
        continue;
      }
      if (!line.trim()) {
        i++;
        continue;
      }
      var pLines = [];
      while (
        i < n &&
        lines[i].trim() &&
        !/^\s*```/.test(lines[i]) &&
        !/^>\s?/.test(lines[i]) &&
        !/^[-*]\s+/.test(lines[i]) &&
        !/^[0-9]+\.\s+/.test(lines[i])
      ) {
        pLines.push(renderInlineSafe(esc(lines[i]), isUnread, hl));
        i++;
      }
      out.push("<p>" + pLines.join("<br>") + "</p>");
    }
    return out.join("");
  }

  /* Serialize contenteditable DOM strictly into safe Markdown subset (never stores raw HTML) */
  function serializeInline(node) {
    if (node.nodeType === 3) return node.nodeValue || "";
    if (node.nodeType !== 1) return "";
    var tag = node.tagName.toLowerCase();
    if (tag === "br") return "\n";
    var inner = Array.prototype.map.call(node.childNodes, serializeInline).join("");
    if (tag === "b" || tag === "strong") return inner.trim() ? "**" + inner + "**" : inner;
    if (tag === "i" || tag === "em") return inner.trim() ? "*" + inner + "*" : inner;
    if (tag === "u") return inner.trim() ? "__" + inner + "__" : inner;
    if (tag === "code") return inner.trim() ? "`" + inner.replace(/`/g, "") + "`" : inner;
    if (tag === "a") {
      var href = String(node.getAttribute("href") || "").trim();
      if (/^(?:https?:\/\/|mailto:)/i.test(href)) {
        return "[" + (inner.trim() || href) + "](" + href + ")";
      }
      return inner;
    }
    return inner;
  }

  function serializeEditor(root) {
    var blocks = [];
    function walk(container) {
      var inlineBuf = [];
      function flushInline() {
        var s = inlineBuf.join("").replace(/\u00a0/g, " ").trim();
        if (s) blocks.push(s);
        inlineBuf = [];
      }
      Array.prototype.forEach.call(container.childNodes, function (node) {
        if (node.nodeType === 3) {
          inlineBuf.push(node.nodeValue || "");
          return;
        }
        if (node.nodeType !== 1) return;
        var tag = node.tagName.toLowerCase();
        if (tag === "pre") {
          flushInline();
          var codeTxt = (node.textContent || "").replace(/\r\n/g, "\n").trim();
          if (codeTxt) blocks.push("```\n" + codeTxt + "\n```");
        } else if (tag === "blockquote") {
          flushInline();
          var qTxt = Array.prototype.map.call(node.childNodes, serializeInline).join("").replace(/\u00a0/g, " ").trim();
          if (qTxt) {
            blocks.push(qTxt.split("\n").map(function (l) { return "> " + l.trim(); }).join("\n"));
          }
        } else if (tag === "ul") {
          flushInline();
          var uLines = [];
          Array.prototype.forEach.call(node.children, function (li) {
            var t = serializeInline(li).replace(/\u00a0/g, " ").trim();
            if (t) uLines.push("- " + t);
          });
          if (uLines.length) blocks.push(uLines.join("\n"));
        } else if (tag === "ol") {
          flushInline();
          var oLines = [];
          Array.prototype.forEach.call(node.children, function (li, idx) {
            var t = serializeInline(li).replace(/\u00a0/g, " ").trim();
            if (t) oLines.push((idx + 1) + ". " + t);
          });
          if (oLines.length) blocks.push(oLines.join("\n"));
        } else if (tag === "div" || tag === "p") {
          flushInline();
          var pTxt = Array.prototype.map.call(node.childNodes, serializeInline).join("").replace(/\u00a0/g, " ").trim();
          if (pTxt) blocks.push(pTxt);
        } else {
          inlineBuf.push(serializeInline(node));
        }
      });
      flushInline();
    }
    walk(root);
    return blocks.join("\n").trim();
  }

  function applyFormat(cmd) {
    var editor = document.getElementById("dm-body");
    if (!editor) return;
    editor.focus();
    if (cmd === "link") {
      var sel = window.getSelection();
      var range = sel && sel.rangeCount ? sel.getRangeAt(0).cloneRange() : null;
      var selectedText = sel ? sel.toString() : "";
      openModal(
        "Insert link",
        '<label>Link address (http://, https://, or mailto:)<input type="url" name="href" required placeholder="https://..."></label>' +
        '<label>Link text<input type="text" name="caption" value="' + esc(selectedText) + '"></label>',
        "Insert link",
        function (fd, showErr) {
          var href = String(fd.get("href") || "").trim();
          if (!/^(?:https?:\/\/|mailto:)/i.test(href)) {
            showErr("Only http://, https://, and mailto: links are allowed.");
            return;
          }
          var caption = String(fd.get("caption") || "").trim() || href;
          dialog.close();
          editor.focus();
          if (range && sel) {
            sel.removeAllRanges();
            sel.addRange(range);
          }
          document.execCommand("insertHTML", false, '<a href="' + esc(href) + '">' + esc(caption) + "</a>");
        }
      );
      return;
    }
    if (cmd === "code") {
      var selC = window.getSelection();
      if (selC && selC.toString() && selC.toString().indexOf("\n") < 0) {
        document.execCommand("insertHTML", false, "<code>" + esc(selC.toString()) + "</code>");
      } else {
        document.execCommand("formatBlock", false, "pre");
      }
      return;
    }
    if (cmd === "quote") {
      document.execCommand("formatBlock", false, "blockquote");
      return;
    }
    document.execCommand(cmd, false, null);
  }

  function trackHtml(stageIdx) {
    var html = '<span class="dm-track" aria-hidden="true">';
    for (var i = 0; i < state.stages.length; i++) {
      var cls = i < stageIdx ? "dm-done dm-past" : (i === stageIdx ? "dm-done dm-current" : "");
      html += '<i class="' + cls + '"></i>';
    }
    return html + "</span>";
  }

  function trackSnHtml(snIdx) {
    var html = '<span class="dm-track-sn" aria-hidden="true">';
    for (var i = 0; i < state.snStates.length; i++) {
      var cls = i < snIdx ? "dm-done" : (i === snIdx ? "dm-done dm-current" : "");
      html += '<i class="' + cls + '"></i>';
    }
    return html + "</span>";
  }

  function exceptionChipHtml(label) {
    return '<span class="dm-exception">' + esc(label) + "</span>";
  }

  function compactRoutingHtml(r) {
    var idx = snStateIndex(r.sn_state);
    if (state.stageView === "both") {
      var snLine = "";
      if (r.sn_state) {
        snLine = idx < 0
          ? '<div class="dm-sn-state">' + exceptionChipHtml(r.sn_state) + "</div>"
          : '<small class="dm-sn-state">ServiceNow: ' + esc(r.sn_state) + "</small>";
      }
      return trackHtml(r.stage_index) + '<span class="dm-route-label">' + esc(r.stage) + "</span>" + snLine;
    }
    if (!r.sn_state) {
      return '<span class="dm-dim">Pending sync</span>';
    }
    if (idx < 0) {
      return exceptionChipHtml(r.sn_state);
    }
    var lbl = state.snStates[idx];
    if (state.stageView === "servicenow_with_ea_steps" && isActiveEaSn(r.sn_state) && r.ea_step) {
      lbl += " · " + r.ea_step;
    }
    return trackSnHtml(idx) + '<span class="dm-route-label">' + esc(lbl) + "</span>";
  }

  function dueHtml(dueDate, isCompleted) {
    if (!dueDate) return '<span class="dm-dim">—</span>';
    var ymd = extractYMD(dueDate);
    var overdue = ymd && ymd < todayYMD() && !isCompleted;
    return '<time class="' + (overdue ? "dm-red" : "") + '" datetime="' + esc(ymd || dueDate) + '">' + esc(fmtDate(dueDate)) + "</time>";
  }

  function chatHtml(r) {
    var lbl = r.message_count + " messages" + (r.unread_count ? ", " + r.unread_count + " unread" : "");
    return '<a class="dm-chat" data-nav="detail" data-id="' + esc(r.number) + '" aria-label="' + esc(lbl) +
      '" href="' + esc(pageUrl("detail", r.number)) + '#discussion">' +
      ic("chat") + r.message_count +
      (r.unread_mention ? '<span class="dm-marker" title="Unread mention">@</span>' : "") + "</a>";
  }

  function crumbsHtml(end) {
    var back = state.view === "detail" && state.fromBoard ? "board" : "register";
    return '<nav class="dm-crumb" aria-label="Breadcrumb">' +
      '<a href="' + esc(pageUrl("register")) + '" data-nav="register">Enterprise architecture</a>' + ic("chev") +
      '<a href="' + esc(pageUrl(back)) + '" data-nav="' + back + '">' + esc(state.pageTitle) + "</a>" + ic("chev") +
      "<span>" + esc(end) + "</span></nav>";
  }

  function visibleColumns() {
    if (window.matchMedia("(max-width:720px)").matches) return state.actEnabled ? 5 : 4;
    if (window.matchMedia("(max-width:1060px)").matches) return 6;
    return state.actEnabled ? 8 : 7;
  }

  function marked(text) {
    var words = state.q.trim().split(/\s+/).filter(Boolean);
    if (!words.length) return esc(text);
    var pattern = words.map(function (w) { return w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"); }).join("|");
    return String(text || "").split(new RegExp("(" + pattern + ")", "ig")).map(function (part, i) {
      return i % 2 ? "<mark>" + esc(part) + "</mark>" : esc(part);
    }).join("");
  }

  function reasons(r) {
    if (state.filter !== "Mine") return "";
    var labels = {ea_lead: "EA lead", requested_by: "Requested", commented: "Commented", uploaded: "Uploaded"};
    return '<div class="dm-why">' + r.mine_reasons.map(function (key) {
      return "<span>" + esc(labels[key]) + "</span>";
    }).join("") + "</div>";
  }

  function clipped(value) {
    return '<span class="dm-clip" title="' + esc(value) + '">' + esc(value) + "</span>";
  }

  function registerTableHtml(arr) {
    var headers = [
      ["Number", "number"],
      ["Title", "title"],
      ["Portfolio", "portfolio"],
      ["Routing", "stage"],
      ["EA lead", "ea_lead"],
      ["Next step", "due_date"],
      ["Discussion", ""]
    ];
    if (state.actEnabled) headers.push(["ACT", ""]);
    var thead = "<thead><tr>" + headers.map(function (h) {
      var lbl = h[0], key = h[1];
      var aria = key && key === state.sort ? ' aria-sort="' + (state.dir === 1 ? "ascending" : "descending") + '"' : "";
      var arrow = key && key === state.sort ? (state.dir === 1 ? " ↑" : " ↓") : "";
      return '<th scope="col"' + aria + ">" + (key ? btn(lbl + arrow, "sort/" + key, "", "dm-sort") : esc(lbl)) + "</th>";
    }).join("") + "</tr></thead>";

    var tbody = "<tbody>" + arr.map(function (r) {
      var open = state.expanded === r.number;
      var detailHref = esc(pageUrl("detail", r.number));
      var leadShown = leadName(r.ea_lead);
      var row = '<tr class="' + (r.sn_changed ? "dm-changed" : "") + '">' +
        '<td title="' + esc(r.sn_changed ? r.sn_last_diff : r.number) + '"><div class="dm-idline">' +
        '<button type="button" class="dm-exp" data-act="expand/' + esc(r.number) + '" aria-expanded="' + open + '" aria-label="Preview ' + esc(r.number) + '">' + ic("chev") + "</button>" +
        '<a href="' + detailHref + '" data-nav="detail" title="' + esc(r.title) + '" data-id="' + esc(r.number) + '">' + marked(r.number) + "</a></div></td>" +
        '<td><a class="dm-title" href="' + detailHref + '" data-nav="detail" title="' + esc(r.title) + '" data-id="' + esc(r.number) + '">' + marked(r.title) + "</a>" + reasons(r) +
        '<small class="dm-mobilemeta">' + esc(r.portfolio || "Pending sync") + " / " + esc(leadShown) + leadCue(r) + "</small>" +
        '<span class="dm-compactchat">' + chatHtml(r) +
        (state.actEnabled && r.act_status ? '<span class="dm-compactact">ACT ' + actChip(r) + "</span>" : "") + "</span></td>" +
        "<td>" + clipped(r.portfolio || "—") + "</td>" +
        "<td>" + compactRoutingHtml(r) + "</td>" +
        "<td>" + clipped(leadShown) + leadCue(r) + "</td>" +
        "<td>" + clipped(r.next_step || "—") + dueHtml(r.due_date, isCompletedRecord(r)) + "</td>" +
        "<td>" + chatHtml(r) + "</td>" + (state.actEnabled ? "<td>" + actChip(r) + "</td>" : "") + "</tr>";
      if (open) {
        row += '<tr class="dm-expanded"><td colspan="' + visibleColumns() + '">' +
          (r.sn_changed ? '<b class="dm-red">' + esc(r.sn_last_diff) + "</b><br>" : "") +
          esc(r.tap_summary || "No TAP summary uploaded yet.") + " " +
          '<a class="dm-textbtn" href="' + detailHref + '" data-nav="detail" title="' + esc(r.title) + '" data-id="' + esc(r.number) + '">Open demand sheet</a></td></tr>';
      }
      return row;
    }).join("") + "</tbody>";

    return '<table class="dm-table">' + thead + tbody + "</table>";
  }

  function snBoardCardHtml(r, allowEa) {
    var pri = (r.priority || "Medium").toLowerCase();
    var active = allowEa && isActiveEaSn(r.sn_state);
    var canDrag = active && state.canWrite;
    var snIdx = snStateIndex(r.sn_state);
    var chip = "";
    if (active && r.ea_step && r.ea_step_index >= 0) {
      chip = '<span class="dm-subchip dm-step' + r.ea_step_index + '">' + esc(r.ea_step) + "</span>";
    } else if (snIdx < 0) {
      chip = exceptionChipHtml(r.sn_state || "Pending sync");
    }
    return '<article draggable="' + (canDrag ? "true" : "false") + '" data-id="' + esc(r.number) + '" class="dm-card dm-pri-' + esc(pri) + '">' +
      '<div class="dm-topline"><small>' + marked(r.number) + "</small>" +
      (canDrag ? '<button type="button" class="dm-handle" data-act="move-ea/' + esc(r.number) + '" aria-label="Change EA sub-step for ' + esc(r.number) + '" title="Drag to an EA sub-step or choose one">' + ic("grip") + "</button>" : "") +
      "</div>" +
      '<a href="' + esc(pageUrl("detail", r.number)) + '" data-nav="detail" title="' + esc(r.title) + '" data-id="' + esc(r.number) + '">' + marked(r.title) + "</a>" + reasons(r) +
      chip + boardReview(r) +
      "<small>" + clipped(leadName(r.ea_lead)) + leadCue(r) + "</small>" +
      "<p>" + esc(r.next_step || "") + "</p>" +
      dueHtml(r.due_date, isCompletedRecord(r)) + "</article>";
  }

  function laneLink(index, remaining) {
    if (remaining <= 0) return "";
    var p = queryParams(false);
    p.set("view", "register");
    p.set("page", "1");
    if (state.stageView === "both") p.set("local_stage", state.stages[index]);
    else {
      p.delete("sn_state");
      state.facets.sn_state.forEach(function (f) {
        var selected = state.picks.sn_state;
        if (snStateIndex(f.value) === index && (!selected.length || selected.includes(f.value))) {
          p.append("sn_state", f.value);
        }
      });
    }
    return '<a class="dm-more" href="' + esc(BASE + "demands?" + p) + '">+ ' + remaining + " more</a>";
  }

  function boardHtml(arr) {
    if (state.stageView === "both") {
      var byStage = state.stages.map(function () { return []; });
      arr.forEach(function (r) {
        if (byStage[r.stage_index]) byStage[r.stage_index].push(r);
      });
      return '<div class="dm-board">' + state.stages.map(function (st, idx) {
        var items = byStage[idx], count = state.laneCounts[idx] || 0;
        return '<section class="dm-lane" data-stage="' + esc(st) + '">' +
          "<h2>" + esc(st) + ' <span class="dm-count">' + count + "</span></h2>" +
          trackHtml(idx) +
          (items.length ? items.map(function (r) {
            var pri = (r.priority || "Medium").toLowerCase();
            var snIdx = snStateIndex(r.sn_state);
            var snBadge = r.sn_state
              ? (snIdx < 0 ? exceptionChipHtml(r.sn_state) : '<small class="dm-sn-state">ServiceNow: ' + esc(r.sn_state) + "</small>")
              : "";
            return '<article draggable="' + (state.canWrite ? "true" : "false") + '" data-id="' + esc(r.number) + '" class="dm-card dm-pri-' + esc(pri) + '">' +
              '<div class="dm-topline"><small>' + marked(r.number) + "</small>" +
              (state.canWrite ? '<button type="button" class="dm-handle" data-act="move/' + esc(r.number) + '" aria-label="Move ' + esc(r.number) + '" title="Drag or choose a stage">' + ic("grip") + "</button>" : "") +
              "</div>" +
              '<a href="' + esc(pageUrl("detail", r.number)) + '" data-nav="detail" title="' + esc(r.title) + '" data-id="' + esc(r.number) + '">' + marked(r.title) + "</a>" + reasons(r) +
              snBadge + boardReview(r) +
              "<small>" + clipped(leadName(r.ea_lead)) + leadCue(r) + "</small>" +
              "<p>" + esc(r.next_step || "") + "</p>" +
              dueHtml(r.due_date, isCompletedRecord(r)) + "</article>";
          }).join("") : '<p class="dm-empty">Move a demand here.</p>') +
          laneLink(idx, count - items.length) + "</section>";
      }).join("") + "</div>";
    }

    var allowEa = state.stageView === "servicenow_with_ea_steps";
    var grouped = state.snStates.map(function () { return []; });
    var exceptions = [];
    arr.forEach(function (r) { (grouped[snStateIndex(r.sn_state)] || exceptions).push(r); });
    var lanes = state.snStates.map(function (snState, i) {
      var items = grouped[i];
      var selected = state.picks.sn_state;
      var count = state.lanes.reduce(function (sum, f) {
        return sum + (snStateIndex(f.value) === i && (!selected.length || selected.includes(f.value)) ? f.count : 0);
      }, 0);
      var heading = "<h2>" + esc(snState) + ' <span class="dm-count">' + count + "</span></h2>";
      if (state.open && isClosedStage(snState)) {
        return '<section class="dm-lane dm-fold">' + heading + btn("Show", "toggle-open", "", "dm-textbtn") + "</section>";
      }
      var isEaLane = allowEa && isActiveEaSn(snState);
      var zones = (isEaLane && state.canWrite)
        ? '<div class="dm-zones" aria-label="EA sub-step drop zones">' + state.eaSteps.map(function (step, j) {
            return '<div class="dm-zone dm-step' + j + '" data-step="' + esc(step) + '">' + esc(step) + "</div>";
          }).join("") + "</div>"
        : "";
      return '<section class="dm-lane" data-state="' + esc(snState) + '">' +
        heading +
        trackSnHtml(i) + zones +
        (items.length ? items.map(function (r) { return snBoardCardHtml(r, allowEa); }).join("") : '<p class="dm-empty">No demands.</p>') +
        laneLink(i, count - items.length) +
        "</section>";
    }).join("");


    var exHtml = exceptions.length
      ? '<section class="dm-exceptions"><h2>Other ServiceNow states</h2>' +
        exceptions.map(function (r) { return snBoardCardHtml(r, false); }).join("") +
        laneLink(-1, (state.laneCounts[-1] || 0) - exceptions.length) + "</section>"
      : "";
    return '<div class="dm-board dm-board-sn ' + (state.open ? "dm-folded " : "") + snColsClass() + '">' + lanes + "</div>" + exHtml;
  }

  function leadName(lead) {
    return lead ? displayName(lead) : "No EA lead";
  }

  function leadCue(d) {
    return d.ea_lead_from_sn ? ' <small class="dm-dim">from ServiceNow</small>' : "";
  }

  function facetName(key, value) {
    if (key !== "ea_lead") return value || "Unspecified";
    return leadName(value.replace(/^__none__/, ""));
  }

  function facetHtml(key) {
    var picks = state.picks[key];
    var options = state.facets[key].map(function (item, i) {
      var name = facetName(key, item.value);
      return '<div class="dm-option"><label><input type="checkbox" data-field="' + key + '" value="' +
        esc(item.value) + '"' + (picks.includes(item.value) ? " checked" : "") + '>' + clipped(name) +
        '</label>' + btn("Only", "only/" + key + "/" + i, "", "dm-only") + '<span>' + item.count + "</span></div>";
    }).join("");
    return '<div class="dm-picker"><button type="button" class="dm-pick" data-act="pick/' + key +
      '" aria-expanded="false" aria-controls="dm-options-' + key + '">' + fields[key] +
      (picks.length ? '<b>' + picks.length + "</b>" : "") + ic("chev") + '</button>' +
      '<div class="dm-menu" hidden id="dm-options-' + key + '"><input class="dm-find" placeholder="Find in ' +
      fields[key] + '" aria-label="Find in ' + fields[key] + '"><div class="dm-options">' + options +
      '<p class="dm-dim"' + (options ? " hidden" : "") + '>No matching values</p></div></div></div>';
  }

  function toolbarHtml() {
    return '<section class="dm-filters" aria-label="Search and filters"><div class="dm-search">' +
      ic("search") + '<input id="dm-q" autocomplete="off" aria-keyshortcuts="/" aria-label="' + searchLabel +
      '" placeholder="' + searchLabel + '" value="' + esc(state.q) + '">' +
      '<button data-act="clear-q" aria-label="Clear search"' + (state.q ? "" : " hidden") + '>×</button><kbd>/</kbd></div>' +
      Object.keys(fields).map(facetHtml).join("") +
      '<button type="button" role="switch" aria-checked="' + state.open + '" data-act="toggle-open"><i></i>Hide completed/canceled/rejected</button>' +
      btn("Copy link", "copy-link", "link") + "</section>";
  }

  function chipsHtml() {
    var chips = [];
    function chip(text, action) {
      chips.push('<button type="button" data-act="' + action + '" aria-label="Remove ' + esc(text) + '">' +
        clipped(text) + ' <b aria-hidden="true">×</b></button>');
    }
    if (state.localStage) chip("Local stage: " + state.localStage, "clear-stage");
    if (state.q) chip("Search: " + state.q, "clear-q");
    Object.keys(fields).forEach(function (key) {
      state.picks[key].forEach(function (value, i) {
        chip(fields[key] + ": " + facetName(key, value), "remove/" + key + "/" + i);
      });
    });
    if (state.open) chip("Hide completed/canceled/rejected", "toggle-open");
    if (state.filter !== "All") chip(state.filter, "filter/0");
    return chips.length ? '<div class="dm-chips">' + chips.join("") + btn("Clear all", "clear-all", "", "dm-textbtn") + "</div>" : "";
  }

  function quickHtml(chips) {
    var tabs = VIEWS.map(function (v, i) {
      var label = v + " (" + state.quick[presets[i] || "all"] + ")";
      var button = btn(label, "filter/" + i, "", state.filter === v ? "dm-active" : "");
      if (i !== 1) return button;
      return '<span class="dm-mine">' + button + '<button aria-label="What counts as Mine?" aria-describedby="dm-rule">i</button>' +
        '<span id="dm-rule" role="tooltip">You are the EA lead, Requested by matches your display name, ' +
        'you wrote a discussion message, or you uploaded an attachment.</span></span>';
    }).join("");
    var count = chips ? state.matched + " of " + state.total + " demands match" : state.total + " demands";
    var jump = state.jump ? '<a data-nav="detail" data-id="' + state.jump + '" href="' +
      esc(pageUrl("detail", state.jump)) + '">Open ' + state.jump + "</a>" : "";
    return '<div class="dm-controls"><div class="dm-tabs">' + tabs +
      '</div><div class="dm-matches" role="status">' + jump + '<span>' + count + "</span>" +
      "</div></div>" + chips;
  }

  function pagerHtml() {
    var page = state.page, size = state.pageSize;
    var last = Math.max(1, Math.ceil(state.matched / size));
    var offset = (page - 1) * size;
    function button(n, label, disabled) {
      return '<button type="button" class="dm-btn" data-act="page/' + label + '"' +
        (disabled ? " disabled" : "") + (n === page ? ' aria-current="page"' : "") + ">" + label + "</button>";
    }
    var numbers = "", previous = 0;
    var start = Math.max(1, Math.min(page - 1, last - 2));
    var visible = new Set([1, start, start + 1, start + 2, last]);
    visible.forEach(function (n) {
      if (n > last) return;
      if (n === previous + 2) numbers += button(n - 1, n - 1);
      else if (n > previous + 2) numbers += '<span aria-hidden="true">…</span>';
      numbers += button(n, n);
      previous = n;
    });
    return '<nav class="dm-pages" aria-label="Demands pages"><span aria-live="polite">' +
      (state.matched ? offset + 1 : 0) + "-" + Math.min(offset + size, state.matched) + " of " + state.matched +
      '</span><div>' + button(page - 1, "Prev", page === 1) + numbers + button(page + 1, "Next", page === last) +
      '</div><label>Rows <select id="dm-size" aria-label="Rows per page">' +
      sizes.map(function (n) { return "<option" + (n === size ? " selected" : "") + ">" + n + "</option>"; }).join("") +
      "</select></label></nav>";
  }

  function listViewHtml() {
    var isBoard = state.view === "board";
    var arr = state.demands;
    var glance = state.glance;
    var summaryStats = glance.matched + (glance.matched === 1 ? " demand." : " demands.");
    if (state.stageView !== "servicenow_only") {
      summaryStats += " " + glance.first_look + " wait for a first look, " + glance.drafting + " TAPs in drafting.";
    }
    var boardHint = state.stageView === "servicenow_only"
      ? "ServiceNow states are read-only."
      : (state.stageView === "both"
          ? "Drag a handle or select it to move a demand. Heavier rules indicate higher priority."
          : "Drag to an EA sub-step within the same ServiceNow column.");
    var tools = btn("Share to Teams", "share", "share") +
      (state.canWrite ? btn("Upload TAP", "upload", "upload") + btn("Add demand", "add", "plus", "dm-primary") : "");
    var sw = ["register", "board"].map(function (v) {
      return '<a class="' + (state.view === v ? "dm-active" : "") + '" href="' + esc(pageUrl(v)) + '" data-nav="' + v + '">' +
        ic(v === "register" ? "table" : "board") + (v === "register" ? "Register" : "Board") + "</a>";
    }).join("");
    return crumbsHtml(isBoard ? "Board" : "Register") +
      '<div class="dm-heading"><div><h1>' + esc(state.pageTitle) + " " + (isBoard ? "board" : "register") + "</h1>" +
      "<p>" + summaryStats + "<br>" +
      esc(syncLine()) + "</p></div>" +
      '<div class="dm-tools"><nav class="dm-switch" aria-label="View switch">' + sw + "</nav>" + tools + "</div></div>" +
      toolbarHtml() + '<section class="dm-sheet" id="dm-dropzone">' +
      quickHtml(chipsHtml()) +
      (arr.length ? "" : '<div class="dm-empty"><p>No demands match. Try a shorter search or clear the filters.</p>' +
        btn("Clear all", "clear-all", "", "dm-btn") + "</div>") +
      (isBoard ? boardHtml(arr) : (arr.length ? registerTableHtml(arr) : "")) +
      (isBoard ? "" : pagerHtml()) +
      '<footer class="dm-foot">' +
      (isBoard
        ? "<span>" + esc(boardHint) + "</span>"
        : '<div class="dm-tools"><span class="dm-legend"><i class="dm-redrule"></i>ServiceNow change</span></div>') +
      "</footer></section>";
  }

  function factsHtml(pairs) {
    return '<dl class="dm-facts">' + pairs.map(function (kv) {
      return "<div><dt>" + esc(kv[0]) + "</dt><dd>" + esc(kv[1] || "—") + "</dd></div>";
    }).join("") + "</dl>";
  }

  function tapPanelHtml(doc) {
    var d = doc.demand;
    var tap = doc.tap || { sections: [], summary: "" };
    var revs = doc.revisions || [];
    var latestRev = revs.length ? revs[0] : null;
    var body = "";
    if (!latestRev) {
      body = "<p>Upload a TAP .docx to extract the summary.</p>";
    } else if (!tap.sections || !tap.sections.length) {
      body = "<p>" + esc(tap.summary || "No text sections extracted from this TAP revision.") + "</p>";
    } else {
      body = tap.sections.map(function (sec) {
        var h = sec.heading ? "<h3>" + esc(sec.heading) + "</h3>" : "";
        var blocks = (sec.blocks || []).map(function (blk) {
          if (blk.type === "table" && Array.isArray(blk.rows) && blk.rows.length) {
            var rows = blk.rows.map(function (row, ri) {
              var tag = ri === 0 ? "th" : "td";
              return "<tr>" + row.map(function (cell) { return "<" + tag + ">" + esc(cell) + "</" + tag + ">"; }).join("") + "</tr>";
            }).join("");
            return '<table class="dm-taptbl">' + rows + "</table>";
          }
          return "<p>" + esc(blk.text || "") + "</p>";
        }).join("");
        return h + blocks;
      }).join("");
    }
    var dl = latestRev
      ? '<p><a class="dm-textbtn" href="' + esc(BASE + "api/demands/" + encodeURIComponent(d.number) + "/revisions/" + latestRev.rev + "/download") + '">Download .docx</a></p>'
      : "";

    var revRows = revs.length
      ? revs.map(function (v) {
        var revDl = BASE + "api/demands/" + encodeURIComponent(d.number) + "/revisions/" + v.rev + "/download";
        return '<tr><td><a href="' + esc(revDl) + '">v' + v.rev + "</a></td><td>" + esc(fmtDate(v.uploaded_at)) +
          "</td><td>" + esc(displayName(v.uploaded_by)) + "</td><td>" + esc(v.note || v.file_name) + "</td></tr>";
      }).join("")
      : '<tr><td colspan="4" class="dm-dim">No TAP revisions uploaded yet.</td></tr>';

    var revSection = '<section class="dm-revisions"><div class="dm-sectionhead"><h2>Revision record</h2>' +
      (state.canWrite ? btn("Upload new revision", "upload", "upload", "dm-textbtn") : "") +
      "</div><table><thead><tr><th>Rev</th><th>Date</th><th>By</th><th>Note</th></tr></thead><tbody>" +
      revRows + "</tbody></table>" +
      (doc.revisions_has_more
        ? '<div class="dm-foot"><span>Showing ' + revs.length + " of " + (doc.revisions_total || revs.length) + " revisions</span>" +
          btn("Show all revisions", "all-revisions", "", "dm-textbtn") + "</div>"
        : "") +
      "</section>";

    return '<details class="dm-sheet dm-tap"' + (state.tapOpen ? " open" : "") + ">" +
      "<summary>TAP summary <small>" + (latestRev ? "Revision " + latestRev.rev : "No TAP") + "</small></summary>" +
      '<article class="dm-doc">' + body + dl + "</article>" + revSection + "</details>";
  }

  function artifactRowHtml(num, a) {
    var isSn = (a.source || "portal") === "servicenow";
    var hasBytes = a.has_bytes !== false;
    var isDocx = /\.docx$/i.test(a.file_name || "");
    var dlHref = BASE + "api/demands/" + encodeURIComponent(num) + "/attachments/" + a.id + "/download";
    var tags = (isSn ? '<span class="dm-tag dm-tag-sn">From ServiceNow</span>' : "") +
      (a.sn_removed ? '<span class="dm-tag dm-tag-removed">removed in ServiceNow</span>' : "");
    var metaParts = [fmtBytes(a.size_bytes)];
    if (a.uploaded_by) metaParts.push(displayName(a.uploaded_by));
    if (a.uploaded_at) metaParts.push(fmtDateTime(a.uploaded_at));

    var labelControl = labelChipHtml(a, state.canWrite);

    var actions = "";
    if (hasBytes) {
      actions += '<a class="dm-btn dm-btn-sm" href="' + esc(dlHref) + '">Download</a>';
      if (state.canWrite && isSn && isDocx) {
        actions += btn("Use as TAP", "use-as-tap/" + a.id, "", "dm-btn dm-btn-sm");
      }
    }
    var noteHtml = (!hasBytes && a.sn_note) ? '<div class="dm-att-note">' + esc(a.sn_note) + "</div>" : "";
    return '<div class="dm-artifact" id="dm-file-' + a.id + '">' +
      '<div class="dm-artifact-main"><div class="dm-artifact-head"><strong>' + esc(a.file_name) + "</strong>" + tags + "</div>" +
      "<small>" + esc(metaParts.join(" · ")) + "</small>" + noteHtml + "</div>" +
      '<div class="dm-artifact-side">' + labelControl +
      (actions ? '<div class="dm-artifact-actions">' + actions + "</div>" : "") + "</div></div>";
  }

  /* 1.172.0 (round 2): coloured artifact labels. Each chip says its name, so no legend; an automatic label
     carries its rule in the tooltip and a small "auto" marker that goes away once someone changes it by hand. */
  function guessLabel(name) {
    var base = name.toLowerCase(), dot = base.lastIndexOf(".");
    var ext = dot > 0 ? base.slice(dot) : "";
    var words = base.slice(0, base.length - ext.length).split(/[^a-z0-9]+/);
    if (words.includes("tap")) return ["TAP", "file name has 'TAP'"];
    for (var i = 0; i < words.length; i++) {
      if (/^(bca|cba|justification|businesscase)$/.test(words[i])) return ["Business case", "file name has '" + words[i] + "'"];
      if (words[i] === "business" && words[i + 1] === "case") return ["Business case", "file name has 'business case'"];
    }
    var quote = words.find(function (w) { return /^(quote|quotation|pricing|price|estimate|bom|rom)$/.test(w); });
    if (quote) return ["Quote", "file name has '" + quote + "'"];
    if ([".vsd", ".vsdx", ".drawio"].includes(ext)) return ["Diagram", ext + " file"];
    var diagram = words.find(function (w) { return /^(diagram|topology|architecture|flow)$/.test(w); });
    if (diagram && /^\.(png|jpe?g|svg|pdf)$/.test(ext)) return ["Diagram", ext + " named '" + diagram + "'"];
    return ["Other", "no rule matched"];
  }
  function labelKey(lbl) {
    return DEFAULT_LABELS.indexOf(lbl) >= 0 ? lbl.toLowerCase().replace(/[^a-z0-9]+/g, "-") : "other";
  }
  function labelTip(a) {
    if (a.label_auto) return "auto: " + (a.label_rule || "rule matched") + " - pick another label to change it";
    return "Manual label - the auto rules leave it alone";
  }
  function labelChipHtml(a, editable) {
    var lbl = a.label || "Other", auto = a.label_auto, tip = labelTip(a);
    var mark = auto ? '<span class="dm-auto">auto</span>' : "";
    var cls = "chip dm-lbl dm-lbl-" + labelKey(lbl);
    if (!editable) return '<span class="' + cls + '" title="' + esc(tip) + '">' + esc(lbl) + mark + "</span>";
    return '<span class="' + cls + ' dm-lbl-edit" title="' + esc(tip) + '"><select aria-label="Label for ' + esc(a.file_name) +
      " - " + esc(tip) + '" data-label-id="' + a.id + '">' + optionsHtml(state.artifactLabels, lbl) + "</select>" + mark + "</span>";
  }
  function labelFilterHtml(atts) {
    var counts = {};
    atts.forEach(function (a) { var l = a.label || "Other"; counts[l] = (counts[l] || 0) + 1; });
    var autoN = atts.filter(function (a) { return a.label_auto; }).length;
    var items = [["All labels", atts.length]].concat(state.artifactLabels.map(function (l) { return [l, counts[l] || 0]; }));
    return '<div class="dm-lblfilter" role="group" aria-label="Filter artifacts by label">' + items.map(function (it) {
      var on = state.labelFilter === it[0], all = it[0] === "All labels";
      return '<button type="button" class="chip dm-lbl ' + (all ? "dm-lbl-all" : "dm-lbl-" + labelKey(it[0])) + (on ? " dm-on" : "") +
        '" data-act="label-filter/' + esc(it[0]) + '" aria-pressed="' + on + '"' + (it[1] || all ? "" : " disabled") +
        ' title="' + esc(all ? "Show every artifact" : (it[1] ? "Show only " + it[0] + " artifacts" : "No " + it[0] + " artifacts")) + '">' +
        esc(all ? "All" : it[0]) + " <b>" + it[1] + "</b></button>";
    }).join("") + (atts.length ? '<small class="dm-dim" title="Set on upload and on ServiceNow sync from the file name and type">' +
      autoN + " of " + atts.length + " labelled automatically</small>" : "") + "</div>";
  }
  function labelPreviewHtml(name) {
    if (!name) return '<span class="dm-dim">Choose a file - the label is picked from its name and type.</span>';
    var g = guessLabel(name);
    return 'Auto label: <span class="chip dm-lbl dm-lbl-' + labelKey(g[0]) + '" title="auto: ' + esc(g[1]) + '">' + esc(g[0]) +
      '<span class="dm-auto">auto</span></span> <span class="dm-dim">auto: ' + esc(g[1]) + "</span>";
  }

  /* 1.172.0 (round 2): Formalize with ACT - the draft goes scrubbed + masked (as Ask ACT), the answer comes back as a
     diff. Accept replaces the draft (still editable, never posted); Discard keeps the writer's words. */
  var TONES = [["formal", "Formal"], ["concise", "Concise"], ["executive", "Executive summary"]];
  function fzBarHtml() {
    return '<div class="dm-fzbar"><button type="button" class="dm-fzbtn" data-act="fz-run" aria-keyshortcuts="Alt+F" ' +
      'title="Formalize with ACT (Alt+F while writing): suggests a formal wording of your draft. The draft is scrubbed and names are masked before it leaves; nothing is posted.">' +
      '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="M10.5 3.5l1.7 4.8 4.8 1.7-4.8 1.7-1.7 4.8-1.7-4.8L4 10l4.8-1.7z"/><path d="M17.5 14l.9 2.6 2.6.9-2.6.9-.9 2.6-.9-2.6-2.6-.9 2.6-.9z"/></svg>' +
      "Formalize with ACT <kbd>Alt+F</kbd></button>" +
      '<span class="seg dm-tone" role="radiogroup" aria-label="Tone">' + TONES.map(function (t) {
        return '<input type="radio" name="dm-tone" id="dm-tone-' + t[0] + '" value="' + t[0] + '"' + (state.fzTone === t[0] ? " checked" : "") + ">" +
          '<label for="dm-tone-' + t[0] + '" title="Tone: ' + t[1] + '">' + t[1] + "</label>";
      }).join("") + "</span></div>" + '<div id="dm-fz" class="dm-fz" aria-live="polite">' + fzPanelHtml() + "</div>";
  }
  function diffTokens(a, b) {
    var A = a.split(/(\s+)/).filter(function (x) { return x !== ""; }), B = b.split(/(\s+)/).filter(function (x) { return x !== ""; });
    var n = A.length, m = B.length, L = [], i, j;
    // Bound the LCS matrix for long drafts and unusually large replies.
    if (n * m > 4000000) return [["~", a, b]];
    for (i = 0; i <= n; i++) L.push(new Uint16Array(m + 1));
    for (i = n - 1; i >= 0; i--) for (j = m - 1; j >= 0; j--) L[i][j] = A[i] === B[j] ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1]);
    var out = [];
    i = 0; j = 0;
    while (i < n && j < m) {
      if (A[i] === B[j]) { out.push(["=", A[i]]); i++; j++; } else if (L[i + 1][j] >= L[i][j + 1]) { out.push(["-", A[i]]); i++; } else { out.push(["+", B[j]]); j++; }
    }
    while (i < n) out.push(["-", A[i++]]);
    while (j < m) out.push(["+", B[j++]]);
    // a lone short word kept between two changes reads better inside the change
    var isWord = function (o) { return o && /\S/.test(o[1]); };
    for (i = 0; i < out.length; i++) {
      if (out[i][0] !== "=" || !isWord(out[i]) || out[i][1].length > 4) continue;
      var p = i - 1, q = i + 1;
      while (p >= 0 && !isWord(out[p])) p--;
      while (q < out.length && !isWord(out[q])) q++;
      if (p >= 0 && q < out.length && out[p][0] !== "=" && out[q][0] !== "=") out.splice(i, 1, ["-", out[i][1]], ["+", out[i][1]]);
    }
    // group each run of changes into one removed part and one added part
    var runs = [], cur = null;
    out.forEach(function (o) {
      if (o[0] === "=" && /\S/.test(o[1])) { cur = null; runs.push(o); return; }
      if (o[0] === "=" && !cur) { runs.push(o); return; }
      if (!cur) { cur = ["~", "", ""]; runs.push(cur); }
      if (o[0] !== "+") cur[1] += o[1];
      if (o[0] !== "-") cur[2] += o[1];
    });
    return runs;
  }
  function diffHtml(ops, side) {
    function part(txt, tag) {
      var lead = txt.match(/^\s*/)[0], trail = txt.match(/\s*$/)[0], core = txt.trim();
      var br = function (x) { return esc(x).replace(/\n/g, "<br>"); };
      return core ? br(lead) + "<" + tag + ">" + br(core) + "</" + tag + ">" + br(trail) : br(txt);
    }
    return ops.map(function (o) {
      if (o[0] === "=") return esc(o[1]).replace(/\n/g, "<br>");
      var del = side === "new" ? "" : part(o[1], "del"), ins = side === "old" ? "" : part(o[2], "ins");
      return del + (del && ins && !/\s$/.test(o[1]) ? " " : "") + ins;
    }).join("");
  }
  function fzPanelHtml() {
    var fz = state.fz;
    if (!fz || fz.num !== state.demandId) return "";
    if (fz.phase === "running") {
      return '<div class="dm-fzcard">' + btn("Stop", "fz-discard", "", "dm-textbtn") + "</div>";
    }
    if (fz.phase === "error") {
      return '<div class="dm-fzcard"><p class="dm-error" role="alert">✗ ' + esc(fz.error) + "</p>" + btn("Close", "fz-discard", "", "dm-textbtn") + "</div>";
    }
    var ops = diffTokens(fz.draft, fz.text), tone = (TONES.filter(function (t) { return t[0] === fz.tone; })[0] || TONES[0])[1];
    var changed = ops.filter(function (o) { return o[0] === "~"; }).length;
    var body = fz.view === "side"
      ? '<div class="dm-fzside"><div><small>Your draft</small><p class="dm-fzdiff">' + diffHtml(ops, "old") + "</p></div>" +
        '<div><small>ACT suggestion</small><p class="dm-fzdiff">' + diffHtml(ops, "new") + "</p></div></div>"
      : '<p class="dm-fzdiff">' + diffHtml(ops, "both") + "</p>";
    return '<div class="dm-fzcard"><div class="dm-sectionhead"><h3>ACT suggestion · ' + esc(tone) + ' <small class="dm-dim">not posted</small></h3>' +
      '<span class="seg" role="group" aria-label="Diff view">' +
      '<input type="radio" name="dm-fzview" id="dm-fzv-inline" value="inline"' + (fz.view !== "side" ? " checked" : "") + '><label for="dm-fzv-inline" title="One text: removed words struck, added words highlighted">Inline</label>' +
      '<input type="radio" name="dm-fzview" id="dm-fzv-side" value="side"' + (fz.view === "side" ? " checked" : "") + '><label for="dm-fzv-side" title="Your draft and the suggestion next to each other">Side by side</label></span></div>' +
      '<p class="dm-fzlegend"><del>removed</del> <ins>added</ins> <span class="dm-dim">' + changed + " changes · " +
      esc(fz.timing || "") + "</span></p>" + body +
      (fz.context ? '<details class="dm-fzsent"><summary>What was sent (scrubbed, names masked)</summary><pre>' + esc(fz.context) + "</pre></details>" : "") +
      '<div class="dm-tools">' + btn("Accept", "fz-accept", "", "pri dm-primary") + btn("Discard", "fz-discard", "", "") +
      '<small class="dm-dim">Accept replaces your draft - you can still edit it, and it is not posted until you press Post message.</small></div></div>';
  }
  function fzUpdate() {
    var box = document.getElementById("dm-fz");
    if (box) box.innerHTML = fzPanelHtml();
  }
  function clearFormalize() {
    var fz = state.fz;
    state.fz = null;
    if (fz && fz.phase === "running") {
      fz.status.finish("stopped");
      apiPost("api/ask-act/stop", fz.page).catch(function () {});
    }
  }
  async function runFormalize() {
    var editor = document.getElementById("dm-body"), d = state.detail && state.detail.demand;
    if (!editor || !d) return;
    var draft = serializeEditor(editor);
    if (!draft) { notify("Write a draft first - Formalize works on your own words."); editor.focus(); return; }
    if (state.fz && state.fz.phase === "running") return;
    var toneEl = document.querySelector('input[name="dm-tone"]:checked');
    state.fzTone = toneEl ? toneEl.value : state.fzTone;
    var page = { kind: "demand", key: d.number, request_id: Array.from(crypto.getRandomValues(new Uint32Array(4))).join("-") };
    var fz = state.fz = { num: d.number, phase: "running", page: page, draft: draft, tone: state.fzTone, view: state.fzView };
    fzUpdate();
    var card = document.querySelector("#dm-fz .dm-fzcard");
    fz.status = window.askActStream.progress(card, card.firstChild);
    try {
      var res = await fetch(BASE + "api/ask-act/formalize", {
        method: "POST", headers: { "Content-Type": "application/json", "X-Portal-Token": TOKEN },
        body: JSON.stringify(Object.assign({ draft: draft, tone: fz.tone }, page))
      });
      if (!res.ok) throw new Error((await res.json()).error || "HTTP " + res.status);
      await window.askActStream.stream(res, function (event, data) {
        if (state.fz !== fz) return;
        if (event === "status") fz.status.update(data);
        if (event === "context") fz.context = data.text;
        if (event === "error") throw new Error(data.error);
        if (event === "answer") fz.text = data.text;
      });
      if (state.fz !== fz) return;
      if (!fz.text) throw new Error("ACT connection interrupted. Try again.");
      fz.status.finish("done");
      fz.timing = card.querySelector("summary").textContent;
      fz.phase = "done";
    } catch (err) {
      if (state.fz !== fz) return;
      fz.status.finish("failed", err.message);
      fz.phase = "error";
      fz.error = err.message;
    }
    fzUpdate();
  }
  function fzAccept() {
    var fz = state.fz, editor = document.getElementById("dm-body");
    if (!fz || fz.phase !== "done" || !editor) return;
    if (serializeEditor(editor) !== fz.draft) {
      notify("Your draft changed. Run Formalize again to include your edits.");
      return;
    }
    editor.innerText = fz.text;
    state.fz = null;
    fzUpdate();
    editor.focus();
    var range = document.createRange();
    range.selectNodeContents(editor);
    range.collapse(false);
    window.getSelection().removeAllRanges();
    window.getSelection().addRange(range);
    notify("Draft replaced with the ACT wording - edit it if needed, then Post message.");
  }

  function fileLinkHtml(num, att) {
    var href = BASE + "api/demands/" + encodeURIComponent(num) + "/attachments/" + att.id + "/download";
    return '<a class="dm-file" href="' + esc(href) + '">' + ic("doc") + "<span>" + esc(att.file_name) + "</span><small>" + esc(fmtBytes(att.size_bytes)) + "</small></a>";
  }

  function runningChip(label) {
    return '<span class="chip s-run dm-running"><svg class="ic-run" viewBox="0 0 16 16" aria-hidden="true">' +
      '<circle cx="8" cy="8" r="5.2" stroke-dasharray="20 12"/></svg>' + esc(label) + "</span>";
  }

  function boardReview(r) {
    return state.actEnabled && (r.act_status === "Requested" || r.act_status === "Running") ?
      runningChip("ACT " + r.act_status) : "";
  }

  // 1.177.0: the ACT column - the ACT spark in a tile coloured by state, a corner badge for what happened (mockup A)
  var ACT_MARK = {
    spark: '<path fill="currentColor" d="M8 1.5l1.6 4.2 4.4 1.3-4.4 1.3L8 12.5 6.4 8.3 2 7l4.4-1.3z"/><circle cx="13" cy="12.5" r="1.4" fill="currentColor"/>',
    ok: '<path d="M1.5 4.2l1.7 1.7 3.3-3.6" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>',
    old: '<path d="M6.3 3.2A2.5 2.5 0 1 0 6.4 5" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/>' +
         '<path d="M6.6 1.4v2H4.6" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/>',
    bad: '<path d="M2.2 2.2l3.6 3.6M5.8 2.2L2.2 5.8" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>',
    run: '<circle cx="1.8" cy="4" r=".9" fill="currentColor"/><circle cx="4" cy="4" r=".9" fill="currentColor"/><circle cx="6.2" cy="4" r=".9" fill="currentColor"/>'
  };
  function actChip(r) {
    var st = r.act_status || "", when = r.act_ran_at ? fmtDateTime(r.act_ran_at) : "", day = r.act_ran_at ? fmtDate(r.act_ran_at) : "";
    var by = r.act_ran_by ? " by " + r.act_ran_by : "";
    var kind = {Ready: "ok", Outdated: "old", Failed: "bad", Stopped: "bad", Running: "run", Requested: "run"}[st] || "none";
    var text = {ok: day || "Reviewed", old: "Outdated" + (day ? " · " + day : ""), run: st, bad: st, none: st || "—"}[kind];
    var tip = {ok: "ACT review ran " + when + by, old: "ACT review ran " + when + by + " - the demand changed since: run it again",
               run: st === "Requested" ? "ACT review requested" : "ACT is writing the review", bad: "Last ACT review " + st.toLowerCase() + (when ? " " + when : "") + " - open the demand to run it again",
               none: "No ACT review yet"}[kind];
    var badge = kind === "none" ? "" : '<span class="dm-actb"><svg viewBox="0 0 8 8" aria-hidden="true">' + ACT_MARK[kind] + "</svg></span>";
    return '<span class="dm-act dm-act-' + kind + '" title="' + esc(tip) + '"><span class="dm-actm"><svg viewBox="0 0 16 16" aria-hidden="true"' +
      ">" + ACT_MARK.spark + "</svg>" + badge + '</span><span class="dm-actt">' + esc(text) + "</span></span>";
  }

  // Keep only notification subscriptions here. The server owns the state of the button.
  var reviewKey = "dm-reviews:" + BASE + ME;
  var subscriptions = {}, reviewTimer, tickTimer;
  try { subscriptions = JSON.parse(sessionStorage.getItem(reviewKey) || "{}"); } catch (e) { /* storage disabled */ }

  function trackReview(num, row) {
    if (!state.actEnabled) return;
    var job = subscriptions[num];
    if (job && row.act_ready_job === job) notify("Your draft is ready for " + num, true);
    if (row.act_mine) subscriptions[num] = row.act_job_id;
    else delete subscriptions[num];
    if (subscriptions[num] !== job) {
      try { sessionStorage.setItem(reviewKey, JSON.stringify(subscriptions)); } catch (e) { /* storage disabled */ }
    }
  }

  function actTab() {
    // Live reviews use the event stream. Keep legacy register subscriptions separate.
    var d = state.detail;
    return state.view === "detail" && state.tab === "ACT review" && d && d.demand.number === state.demandId &&
      d.act_live ? state.demandId : "";
  }

  function saveSubscriptions() {
    try { sessionStorage.setItem(reviewKey, JSON.stringify(subscriptions)); } catch (e) { /* storage disabled */ }
  }

  function watchReview() {
    clearTimeout(reviewTimer);
    if (state.actEnabled && (Object.keys(subscriptions).length || reviewWaiting())) reviewTimer = setTimeout(pollReviews, 5000);
  }

  function reviewWaiting() {
    return state.view === "detail" && state.tab === "ACT review" && state.detail?.demand.number === state.demandId &&
      !state.reviewRun && !state.detail.act_blocked && !state.loading && !state.error;
  }

  function pollReviews() {
    if (!state.actEnabled) return;
    var nums = Object.keys(subscriptions).slice(-50);
    if (reviewWaiting() && !nums.includes(state.demandId)) nums.push(state.demandId);
    if (!nums.length) return;
    var before = Object.assign({}, subscriptions);
    apiGet("api/demands?act_status=" + nums.join(",")).then(function (rows) {
      var redraw = false;
      nums.forEach(function (num) {
        var row = rows[num];
        if (!row) {                                   // gate 12/12: a demand gone from the register ends its subscription
          if (num in subscriptions) { delete subscriptions[num]; saveSubscriptions(); }
          return;
        }
        if (subscriptions[num] !== before[num]) return;
        trackReview(num, row);
        if (state.view !== "detail") {
          var item = state.demands.find(function (d) { return d.number === num; });
          if (item && item.act_status !== row.act_status) {
            Object.assign(item, row);
            redraw = true;
          }
        } else if (state.demandId === num && reviewWaiting() &&
                   ((row.act_status === "Running") !== (state.detail.act_status === "Running") ||
                    row.act_review_id !== state.detail.act_review_id ||
                    (["Ready", "Outdated"].includes(row.act_status) && !!row.act_outdated !== !!state.detail.act_outdated))) {
          loadDetail(num);
        }
      });
      if (redraw) render();
    }).catch(function (err) {
      if (err && err.status === 400) { subscriptions = {}; saveSubscriptions(); }   // a refused list is never retried
    }).then(watchReview);
  }

  /* 1.172.0 (round 2): Publish to ServiceNow - confirm panel, AAP job with live status, publish history. */
  var PUB = null;
  function publishInfo(doc) {
    return (doc && doc.publish) || { enabled: false, history: [], sn_attachment_names: [] };
  }
  function publishButtonHtml(doc) {
    var p = publishInfo(doc), ok = p.enabled && state.canWrite;
    var tip = !p.enabled
      ? p.error || "Publishing is turned off by the site (demands_sn_publish)"
      : (!state.canWrite ? "Write access is needed to publish." : "Review what goes to ServiceNow, then run it through AAP (ServiceNow - demand publish)");
    return '<span class="dm-pubwrap" title="' + esc(tip) + '" tabindex="' + (ok ? "-1" : "0") + '"><button type="button" data-act="publish" class="pri dm-primary"' +
      (ok ? "" : " disabled") + ' title="' + esc(tip) + '">' + ic("upload") + "Publish to ServiceNow</button></span>";
  }
  function acceptedDecisions(doc) {
    var r = doc.act_review;
    if (!r || r.status !== "ready" || !r.decisions) return [];
    return (r.fields || []).filter(function (f) {
      var dc = r.decisions[f.field];
      return dc && dc.decision === "accept";
    }).map(function (f) { return { field: f.field, text: f.suggest, by: r.decisions[f.field].by, at: r.decisions[f.field].at }; });
  }
  function discussionSummary(doc) {
    var msgs = doc.messages || [], decs = doc.decisions || [];
    if (!msgs.length && !decs.length) return "";
    var last = msgs.length ? msgs[msgs.length - 1] : null;
    var people = [];
    msgs.forEach(function (m) { var n = displayName(m.author); if (people.indexOf(n) < 0) people.push(n); });
    return "Discussion: " + msgs.length + (msgs.length === 1 ? " message" : " messages") +
      (people.length ? " from " + people.join(", ") : "") + "." +
      decs.map(function (dc) { return " Decision: " + dc.body; }).join("") +
      (last ? " Latest " + fmtDate(last.created_at) + "." : "");
  }
  function buildWorkNote(doc, picks, withDisc) {
    var d = doc.demand, lines = ["EA update from the site portal for " + d.number + " (portal stage: " + (d.ea_step || d.stage) + ")."];
    var chosen = acceptedDecisions(doc).filter(function (x, i) { return picks[i]; });
    if (chosen.length) {
      lines.push("ACT review - accepted by the EA team:");
      chosen.forEach(function (x) { lines.push("- " + x.field + ": " + x.text); });
    }
    var disc = withDisc ? discussionSummary(doc) : "";
    if (disc) lines.push(disc);
    return lines.join("\n");
  }
  function pubAttachments(doc) {
    var p = publishInfo(doc), names = p.sn_attachment_names || [];
    return (doc.attachments || []).filter(function (a) { return !a.sn_removed && (a.source === "servicenow" || a.has_bytes); }).map(function (a) {
      var fromSn = (a.source || "portal") === "servicenow";
      var same = names.indexOf(a.file_name) >= 0;
      return { a: a, fromSn: fromSn, old_id: (p.old_ids || {})[a.file_name], mode: fromSn ? "" : (same ? "replace" : "add") };
    });
  }
  function publishFormHtml(doc) {
    var d = doc.demand, p = publishInfo(doc), decs = acceptedDecisions(doc), atts = pubAttachments(doc);
    var stage = p.stage, target = p.target, now = p.state_from, behind = p.behind;
    var stateRow = behind
      ? '<p class="dm-pubstate"><span class="chip">' + esc(stage) + '</span><span aria-hidden="true">→</span><span class="chip n">' + esc(target) + "</span>" +
        '<small class="dm-dim">Left alone - ServiceNow is already further (' + esc(now) + ") according to the last sync.</small></p>"
      : target
      ? '<label class="dm-pubstate"><input type="checkbox" name="set_state"' + (target !== now ? " checked" : " disabled") + '> ' +
        '<span class="chip">' + esc(stage) + '</span><span aria-hidden="true">→</span><span class="chip s-plan">' + esc(target) + "</span>" +
        '<small class="dm-dim">' + (target === now ? "No change - ServiceNow is already " + esc(now) : "ServiceNow now: " + esc(now || "unknown")) + "</small></label>"
      : '<p class="dm-dim">State not sent (no mapping for ' + esc(stage) + ")</p>";
    var decHtml = decs.length
      ? decs.map(function (x, i) {
        return '<label class="dm-pubpick"><input type="checkbox" name="dec" value="' + i + '" checked> <b>' + esc(x.field) + "</b> " +
          esc(x.text) + ' <small class="dm-dim">accepted by ' + esc(displayName(x.by)) + " " + esc(fmtDate(x.at)) + "</small></label>";
      }).join("")
      : '<p class="dm-dim">No accepted ACT review decisions yet.</p>';
    var disc = discussionSummary(doc);
    var attHtml = atts.length ? atts.map(function (x, i) {
      var a = x.a, lab = labelChipHtml(a, false);
      var tag = x.fromSn ? '<span class="chip n" title="This file came from ServiceNow - it is not sent back">already in ServiceNow</span>'
        : (x.mode === "replace" ? '<span class="chip s-warning" title="A file with this name is already in ServiceNow - it will be replaced">replace ' + esc(a.file_name) + "</span>"
          : '<span class="chip s-ok" title="New in ServiceNow">add</span>');
      return '<label class="dm-pubatt' + (x.fromSn ? " dm-off" : "") + '"><input type="checkbox" name="att" value="' + i + '"' +
        (x.fromSn ? " disabled" : (x.mode === "add" ? " checked" : "")) + '><span class="dm-pubname">' + esc(a.file_name) +
        "</span>" + lab + tag + "</label>";
    }).join("") : '<p class="dm-dim">No artifacts.</p>';
    return '<form id="dm-pub-form" class="dm-pub"><div class="dm-sectionhead"><h2>Publish ' + esc(d.number) + " to ServiceNow</h2>" +
      btn("Close", "close", "", "dm-textbtn") + "</div>" +
      '<p class="sub">Exactly this goes to ServiceNow. Nothing is sent until you press Publish. ' +
      'Runs AAP job: <b>' + esc(p.template || "ServiceNow - demand publish") + "</b>.</p>" +
      '<fieldset><legend>1. Work note <small class="dm-dim">(editable)</small></legend>' +
      '<div class="dm-pubsrc"><small class="dm-dim">Built from:</small>' + decHtml +
      (disc ? '<label class="dm-pubpick"><input type="checkbox" name="disc" checked> <b>Discussion summary</b> ' + esc(disc) + "</label>" : "") + "</div>" +
      '<textarea name="work_note" id="dm-pub-note" rows="7" maxlength="4000" aria-label="Work note">' + esc(buildWorkNote(doc, decs.map(function () { return true; }), true)) + "</textarea>" +
      '<div id="dm-pub-repeat"></div>' +
      '<p class="dm-pubedited" id="dm-pub-edited" hidden>Edited by hand - ticking boxes no longer rewrites it. ' + btn("Rebuild from the ticks", "pub-rebuild", "", "dm-textbtn") + "</p></fieldset>" +
      "<fieldset><legend>2. State</legend>" + stateRow + "</fieldset>" +
      '<fieldset><legend>3. Attachments</legend><div class="dm-pubatts">' + attHtml + "</div></fieldset>" +
      '<p class="dm-pubsum" id="dm-pub-sum" role="status"></p>' +
      '<div class="dm-tools dm-pubbtns"><button type="submit" class="pri dm-primary" title="Starts the AAP job ServiceNow - demand publish">' + ic("upload") + "Publish</button>" +
      btn("Cancel", "close", "", "") + "</div></form>";
  }
  function publishPicks() {
    var f = document.getElementById("dm-pub-form");
    if (!f || !PUB) return null;
    var doc = PUB.doc, atts = pubAttachments(doc), p = publishInfo(doc);
    var decPicks = acceptedDecisions(doc).map(function (_x, i) { var el = f.querySelector('input[name="dec"][value="' + i + '"]'); return !!(el && el.checked); });
    var disc = f.querySelector('input[name="disc"]');
    var st = f.querySelector('input[name="set_state"]');
    var chosen = atts.filter(function (_x, i) { var el = f.querySelector('input[name="att"][value="' + i + '"]'); return el && el.checked && !el.disabled; });
    return {
      resend: PUB.repeatNote === f.work_note.value && !!(f.resend && f.resend.checked),
      decPicks: decPicks, disc: !!(disc && disc.checked), note: f.work_note.value,
      state: st && st.checked && !st.disabled ? p.state_to : "",
      atts: chosen.map(function (x) { return { id: x.a.id, mode: x.mode, old_id: x.old_id }; })
    };
  }
  function publishSummary() {
    var pk = publishPicks(), el = document.getElementById("dm-pub-sum");
    if (!pk || !el) return;
    if (PUB.repeatNote !== undefined && PUB.repeatNote !== pk.note) {
      document.getElementById("dm-pub-repeat").textContent = "";
      delete PUB.repeatNote;
    }
    var adds = pk.atts.filter(function (x) { return x.mode === "add"; }).length, reps = pk.atts.length - adds;
    var parts = [];
    if (pk.note.trim()) parts.push("work note (" + pk.note.length + " characters)");
    if (pk.state) parts.push("state → " + pk.state);
    if (pk.atts.length) parts.push(pk.atts.length + (pk.atts.length === 1 ? " attachment" : " attachments") + " (" + adds + " add, " + reps + " replace)");
    el.textContent = parts.length ? "Goes to ServiceNow: " + parts.join(" · ") : "Nothing selected - tick at least one item.";
    var sub = document.querySelector("#dm-pub-form button[type=submit]");
    var long = pk.note.length > 4000;
    if (long) el.textContent = "Shorten the work note to 4000 characters or fewer.";
    el.classList.toggle("dm-error", long);
    if (sub) sub.disabled = long || !parts.length || PUB.starting;
  }
  function openPublishModal() {
    var num = state.demandId;
    apiGet("api/demands/" + num + "/publish").then(function (doc) {
      if (state.demandId !== num || dialog.open || state.view !== "detail") return;
      PUB = { doc: doc, edited: false, starting: false, timer: null };
      dialog.classList.add("dm-wide");
      dialog.innerHTML = publishFormHtml(doc);
      dialog.querySelector("#dm-pub-form").onsubmit = function (ev) {
        ev.preventDefault();
        var pk = publishPicks();
        if (!pk || PUB.starting) return;
        startPublish(doc.demand.number, pk);
      };
      publishSummary();
      dialog.showModal();
    }).catch(function (err) { notify(err.message); });
  }

  function publishResult(r) {
    return (r.result || []).map(function (item) {
      return '<p class="' + (item.error ? "dm-error" : "dm-dim") + '">' +
        esc(item.item || "Publish") + " · " + esc(item.error || "✓ Sent") + "</p>";
    }).join("");
  }

  function startPublish(num, pk, confirmation) {
    var run = PUB, sub = dialog.querySelector("button[type=submit]");
    run.starting = true;
    publishSummary();
    var summary = dialog.querySelector("#dm-pub-sum").textContent;
    sub.disabled = true;
    sub.textContent = "Starting…";
    var fields = dialog.querySelectorAll("fieldset");
    fields.forEach(function (field) { field.disabled = true; });
    apiPost("api/demands/" + num + "/publish", {
      sys_id: publishInfo(run.doc).sn_sys_id, resend: pk.resend,
      note: pk.note, send_state: !!pk.state, expected_state: pk.state,
      state_from: publishInfo(run.doc).state_from, attachments: pk.atts, confirmation: confirmation
    }).then(function (job) {
      if (state.view === "detail" && state.demandId === num) loadDetail(num);
      if (PUB !== run) return;
      var started = Date.now();
      dialog.innerHTML = '<div class="dm-pub"><div class="dm-sectionhead"><h2>Publishing ' + esc(num) + "</h2>" +
        btn("Close", "close", "", "dm-textbtn") + "</div>" +
        '<p class="sub">Runs AAP job: <b>' + esc(job.template || "ServiceNow - demand publish") + "</b> · " + jobLink(job.job_id) +
        ' <span class="dm-dim">You can close this window. Follow the job in Publish history.</span></p>' +
        '<p class="dm-pubsum">' + esc(summary) + "</p>" +
        '<div id="dm-pub-live" role="status"></div><div class="dm-tools dm-pubbtns" id="dm-pub-done"></div></div>';
      var live = dialog.querySelector("#dm-pub-live");
      function progress(label) {
        var sec = Math.floor((Date.now() - started) / 1000);
        live.innerHTML = '<p class="dm-jobline"><span class="chip s-plan"><span class="dm-spin"></span>' +
          esc(label) + "</span> " + Math.floor(sec / 60) + ":" + String(sec % 60).padStart(2, "0") + "</p>";
      }
      function poll() {
        apiGet("api/jobs/" + job.job_id).then(function (st) {
          if (PUB !== run) return;
          if (!st.done && ["successful", "failed", "error", "canceled"].indexOf(st.status) < 0) {
            progress(st.status === "running" ? "Running" : "Pending");
            run.timer = setTimeout(poll, 2000);
            return;
          }
          return apiGet("api/demands/" + num).then(function (doc) {
            if (state.demandId === num && state.view === "detail") { state.detail = doc; render(); }
            if (PUB !== run) return;
            var row = doc.publish.history.find(function (r) { return r.job_id === job.job_id; });
            var tone = row && row.status === "ok" ? "s-ok" : "s-critical";
            live.innerHTML = '<p class="dm-jobline"><span class="chip ' + tone + '">' +
              esc(row && publishLabels[row.status] || "Check history") + "</span> AAP · " +
              esc(st.status) + " · " + Math.floor((Date.now() - started) / 1000) + "s</p>" +
              (row ? publishResult(row) : "");
            dialog.querySelector("#dm-pub-done").innerHTML = btn("Show publish history", "pub-history", "", "dm-primary") +
              btn("Close", "close", "", "");
          });
        }).catch(function (err) {
          if (PUB !== run) return;
          if (err.status === 429) run.timer = setTimeout(poll, 5000);
          else live.textContent = err.message + " Check the job link or Publish history.";
        });
      }
      progress("Pending");
      run.timer = setTimeout(poll, 1000);
    }).catch(function (err) {
      if (PUB !== run) return;
      if (err.data && err.data.confirmation && window.confirm(err.message)) return startPublish(num, pk, err.data.confirmation);
      fields.forEach(function (field) { field.disabled = false; });
      run.starting = false;
      if (err.status === 409 && err.data && err.data.duplicate_note) {
        run.repeatNote = pk.note;
        dialog.querySelector("#dm-pub-repeat").innerHTML =
          '<label class="dm-pubpick"><input type="checkbox" name="resend"> Send again</label>';
      }
      if (sub) { sub.disabled = false; sub.innerHTML = ic("upload") + "Publish"; }
      var sum = document.getElementById("dm-pub-sum");
      if (sum) {
        sum.textContent = err.message || "Publish could not start.";
        if (err.data && err.data.job_id) sum.insertAdjacentHTML("beforeend", " " + jobLink(err.data.job_id));
        sum.classList.add("dm-error");
      }
    });
  }

  var publishLabels = {queued: "Queued", running: "Running", ok: "Successful", partial: "Partial", failed: "Failed"};
  function publishHistoryHtml(doc) {
    var p = publishInfo(doc), rows = p.history || [];
    var head = '<div class="dm-sectionhead"><h3>Publish history</h3><small class="dm-dim">' +
      (p.enabled ? "Each publish runs AAP job " + esc(p.template || "ServiceNow - demand publish") : esc(p.error || "Publishing is off (demands_sn_publish)")) + "</small></div>";
    if (!rows.length) return head + '<p class="dm-dim">Nothing published from the portal yet.</p>';
    return head + '<ul class="dm-pubhist">' + rows.map(function (r) {
      var cls = r.status === "ok" ? "s-ok" : (r.status === "failed" ? "s-critical" : "s-plan");
      var what = r.note ? ["Work note"] : [];
      if (r.state_to) what.push((r.state_from || "State") + " → " + r.state_to);
      r.items.forEach(function (item) { what.push(item.mode + " " + item.name); });
      return '<li><div class="dm-pubhrow"><span class="chip ' + cls + '">' + esc(publishLabels[r.status]) +
        "</span><time>" + esc(fmtDateTime(r.at)) + "</time><b>" + esc(displayName(r.by)) + "</b>" +
        (r.job_id ? jobLink(r.job_id) : "") + "</div><p>" + esc(what.join(" · ")) + "</p>" +
        (r.note ? "<details><summary>Work note</summary><p>" + esc(r.note) + "</p></details>" : "") +
        publishResult(r) + "</li>";
    }).join("") + "</ul>";
  }

  function jobLink(job) {
    return '<a href="' + esc(BASE + "jobs/" + job) + '">Job #' + esc(job) + "</a>";
  }

  function elapsed(at) {
    var seconds = Math.max(0, Math.floor((Date.now() - Date.parse(at)) / 1000));
    return "(" + Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0") + ")";
  }

  function reviewState(doc) {
    if (doc.act_live) return "Running";
    if (doc.act_last_run && doc.act_last_run.status === "failed") return "Failed";
    if (doc.act_outdated) return "Outdated";
    return doc.act_review ? "Ready" : "";
  }

  function reviewTally(run) {
    return run && (run.read || run.skipped) ? "Read: " + run.read + " · Not read: " + run.skipped : "";
  }

  function progressHtml(run) {
    var status = run?.status || {step: "tap"}, sources = run?.sources || [];
    var steps = [{step: "tap", name: "TAP"}].concat((state.detail.attachments || []).map(function (a, i) {
      return {step: "files", name: a.file_name, i: i + 1};
    }), [{step: "servicenow", name: "ServiceNow fields"}, {step: "discussion", name: "Discussion"}]);
    var html = steps.map(function (step, i) {
      var item = sources[i];
      if (item && item.state === "read") return '<li class="ar-done">✓ ' + esc(item.name) + "</li>";
      if (item) return '<li class="ar-skip-step">– ' + esc(item.name) + ' <span class="ar-pill">' +
        esc(item.reason.replaceAll("_", " ")) + "</span></li>";
      if (step.step === status.step && step.i === status.i) return '<li aria-current="step">' +
        runningChip("Reading") + " " + esc(status.name || step.name) + "</li>";
      return "<li>○ " + esc(step.name) + "</li>";
    }).join("");
    return html + (status.step === "writing" ? '<li aria-current="step">' + runningChip(status.text) +
      "</li>" : "<li>○ Writing the review</li>");
  }

  function reviewTabLabel(doc) {
    var tag = reviewState(doc);
    if (!tag) return "ACT review";
    return "ACT review " + (tag === "Running" ? runningChip(tag) :
      '<span class="ar-pill ar-' + tag + '">' + tag + "</span>");
  }

  function reviewClock() {
    clearInterval(tickTimer);
    var clock = app.querySelector("[data-elapsed]");
    if (clock) tickTimer = setInterval(function () { clock.textContent = elapsed(clock.dataset.elapsed); }, 1000);
  }

  // Update just the tab and report, preserving selections and the Discussion editor.
  function refreshReview(fresh) {
    var tab = app.querySelector('[data-act="tab/ACT review"]');
    if (tab) tab.innerHTML = reviewTabLabel(state.detail);
    var panel = app.querySelector(".ar");
    if (!panel) return;
    var old = panel.querySelector(".ar-report");
    panel.outerHTML = reviewHtml(state.detail);
    var report = app.querySelector(".ar-report");
    if (fresh && report) report.parentElement.classList.add("ar-new");
    else if (old && report) report.replaceWith(old);
    reviewClock();
  }

  function finishReview(run, review, last, outdated, adminError) {
    if (state.reviewRun !== run) return;
    var doc = state.detail;
    doc.act_admin_error = adminError || null;
    state.reviewRun = null;
    doc.act_live = null;
    doc.act_last_run = last;
    if (review) {
      doc.act_review_id = review.id;
      doc.act_review = review;
      doc.act_outdated = outdated;
    }
    doc.act_status = reviewState(doc);
    refreshReview(!!review);
    watchReview();
    if (review && !outdated && state.tab !== "ACT review") notify("Review ready for " + run.num, true);
  }

  async function runReview(num, attach) {
    var doc = state.detail;
    if (state.reviewRun || (!attach && (!state.canWrite || doc.act_blocked))) return;
    var live = doc.act_live || {started_at: new Date().toISOString(), by: ME};
    var run = state.reviewRun = {num: num, live: live, read: 0, skipped: 0, sources: []};
    doc.act_live = live;
    doc.act_status = "Running";
    if (!attach) refreshReview();
    var url = BASE + "api/demands/" + num + "/act-review";
    try {
      var res = attach ? await fetch(url + "/live") : await fetch(url, {
        method: "POST", headers: {"Content-Type": "application/json", "X-Portal-Token": TOKEN}, body: "{}"
      });
      if (state.reviewRun !== run) return;
      if (!attach && res.status === 409) {
        var conflict = await res.json();
        if (conflict.code === "ACT-R09") {
          doc.act_blocked = {reason: conflict.error};
          return finishReview(run, null, doc.act_last_run);
        }
        res = await fetch(url + "/live");
      }
      if (res.status === 404 && (attach || res.url?.endsWith("/live"))) {
        // The worker can finish between fetching the demand and opening its stream.
        if (state.reviewRun === run) { state.reviewRun = null; loadDetail(num); }
        return;
      }
      if (!res.ok) {
        var refused = await res.json(), fault = new Error(refused.error || "HTTP " + res.status);
        fault.adminError = refused.admin_error;
        throw fault;
      }
      await window.askActStream.stream(res, function (event, data) {
        if (state.reviewRun !== run || run.stopping) return;
        if (event === "started") {
          Object.assign(live, data);
          refreshReview();
        } else if (event === "status") {
          run.status = data;
          var steps = app.querySelector(".ar .dm-review-steps");
          if (steps) steps.innerHTML = progressHtml(run);
        } else if (event === "source") {
          run.sources.push(data);
          var list = app.querySelector(".ar .dm-review-steps");
          if (list) list.innerHTML = progressHtml(run);
          if (data.state === "read") run.read++;
          else run.skipped++;
          var tally = app.querySelector(".ar-tally");
          if (tally) tally.textContent = reviewTally(run);
        } else if (event === "result") finishReview(run, data.review, null, data.act_outdated);
        else if (event === "error") finishReview(run, null, {status: data.stopped ? "stopped" : "failed",
          code: data.code, error: data.error, by: data.by, at: new Date().toISOString()}, null, data.admin_error);
      });
      if (state.reviewRun === run && !run.stopping) throw new Error("Review connection interrupted.");
    } catch (err) {
      if (!run.stopping) finishReview(run, null, {status: "failed", code: "ACT", error: err.message}, null, err.adminError);
    }
  }

  async function stopReview() {
    var run = state.reviewRun;
    if (!run || !run.live.run_id || !state.canWrite) return;
    run.stopping = true;
    try {
      await apiPost("api/demands/" + run.num + "/act-review/stop", {run_id: run.live.run_id});
      finishReview(run, null, {status: "stopped", by: ME, at: new Date().toISOString()});
    } catch (err) {
      if (state.reviewRun === run) { state.reviewRun = null; loadDetail(run.num); notify(err.message); }
    }
  }

  function reviewSources(doc) {
    var r = doc.act_review;
    if (!r) {
      var files = doc.attachments || [];
      return "ACT will check " + (doc.tap?.rev ? "TAP v" + esc(doc.tap.rev) + ", " : "") + files.length +
        " files, ServiceNow fields and Discussion (" + (doc.messages || []).length + " messages).";
    }
    if (!r.sources) return "Source list unavailable for this review.";
    var omitted = r.sources.left_out ? "<div>" + esc(r.sources.left_out) + "</div>" : "";
    if (!r.sources.not_read) return esc((r.sources.read || []).concat(r.sources.unread || []).join(" · ")) + omitted;
    var read = r.sources.read, skipped = r.sources.not_read;
    var count = read.filter(function (s) { return s.kind === "file"; }).length, listed = false;
    var names = read.map(function (s) {
      if (s.kind === "file") {
        if (listed) return "";
        listed = true;
        return count + (count === 1 ? " file" : " files");
      }
      if (s.kind === "tap") return "TAP v" + r.tap_rev;
      if (s.kind === "discussion") return s.name + " (" + parseInt(s.detail, 10) + ")";
      return s.name;
    }).filter(Boolean);
    if (!count) names.splice(names[0]?.startsWith("TAP") ? 1 : 0, 0, "0 files");
    var reasons = {withheld: "Withheld", no_text: "No text", not_read_yet: "Not read yet"};
    return '<span><b>Read in ' + esc(r.duration_s) + ' s:</b> ' + esc(names.join(", ")) + "</span>" +
      (skipped.length ? '<details class="ar-skip"><summary>Not read: ' + skipped.length + "</summary>" +
      skipped.map(function (s) {
        return '<div><span class="ar-file" title="' + esc(s.name) + '">' + esc(s.name) +
          '</span><span class="ar-pill">' + esc(reasons[s.reason]) + "</span><span>" +
          esc(s.detail.replace(/^.*? - /, "")) + "</span></div>";
      }).join("") + "</details>" : "") + omitted;
  }

  function citation(cite) {
    if (!cite) return "";
    return [cite.source, cite.where].filter(Boolean).join(" · ");
  }

  function reviewText(value) {
    return esc(value).replace(/\b\d{4}-\d{2}-\d{2}\b/g, "<time>$&</time>");
  }

  function evidenceHtml(quote, cite, conflict) {
    return '<div class="ar-proof">' + (quote ? "<blockquote>" +
      (conflict ? "<b>" + esc(cite?.source) + " says </b>" : "") + "“" + reviewText(quote) + "”</blockquote>" : "") +
      '<span class="ar-cite" title="' + esc(citation(cite)) + '">' + esc(citation(cite)) + "</span></div>";
  }

  function findingsHtml(items, risk) {
    return '<h3 data-group="' + (risk ? 'Risks' : 'Gaps') + '">' + (risk ? "Risks" : "Gaps <span>– What the documents do not answer</span>") + " (" + items.length + ")</h3>" +
      items.map(function (item, i) {
        var conflict = item.kind === "conflict";
        return '<article class="ar-item' + (risk ? " ar-risk ar-" + esc(item.severity) : "") + '"><div><h4>' +
          (risk ? '<span class="ar-pill">' + esc(item.severity) + "</span>" +
            (conflict ? '<span class="ar-pill ar-conflict">Conflict</span>' : "") :
            '<span class="ar-index">' + (i + 1) + "</span>") + esc(item.title) + "</h4><p>" + reviewText(item.detail) + "</p>" +
          evidenceHtml(item.quote, item.cite || {source: item.ref}, conflict) + (item.quote2 ? evidenceHtml(item.quote2, item.cite2, true) : "") +
          "</div>" + (state.canWrite ? btn("Ask in Discussion", (risk ? "act-risk/" : "act-ask/") + i, "chat") : "") + "</article>";
      }).join("");
  }

  function reviewFields(doc) {
    var r = doc.act_review, sn = doc.sn_snapshot || {}, writable = state.canWrite && !doc.act_blocked;
    var accepted = r.fields.filter(function (f) { return r.decisions[f.field]?.decision === "accept"; }).length;
    var html = '<details class="ar-fields"><summary>Suggested fields – Copy into fields <span>' +
      r.fields.length + ", " + accepted + " accepted</span></summary>" +
      "<p>Accepted values update PORTAL fields only - never ServiceNow</p>" +
      '<table class="dm-taptbl dm-act-table"><thead><tr><th>Field</th><th>Today (ServiceNow / portal)</th>' +
      '<th>ACT suggests (GenAI)</th><th>Evidence (quote + ref)</th><th>Accept / Dismiss</th></tr></thead><tbody>';
    html += r.fields.map(function (item, i) {
      var ea = (doc.ea_fields || {})[item.field], decision = r.decisions[item.field];
      var match = (sn.extra_fields || []).find(function (f) { return f.label.toLowerCase() === item.field.toLowerCase(); });
      var today = match ? match.value : (item.field === "Target date" ? sn.due_date : "");
      var controls = decision ? esc((decision.decision === "accept" ? "Accepted" : "Dismissed") + " by " + displayName(decision.by) + " ") + "<time>" + esc(fmtDate(decision.at)) + "</time>" :
        (writable ? '<span class="dm-act-choice">' + btn("Accept", "act-accept/" + i) + btn("Dismiss", "act-dismiss/" + i) + "</span>" : "Read only");
      var select = writable && !decision ? '<input type="checkbox" class="dm-act-pick" value="' + i + '"> ' : "";
      return "<tr><td><label>" + select + esc(item.field) + "</label></td><td>" + reviewText(today || "—") +
        (ea ? "<br>Portal " + reviewText(ea.value) : "") + "</td><td>" + reviewText(item.suggest) +
        '</td><td class="dm-rich"><blockquote>' + reviewText(item.evidence_quote) + '</blockquote><span class="ar-cite" title="' + esc(item.evidence_ref) + '">' +
        esc(item.evidence_ref) + "</span></td><td>" + controls + "</td></tr>";
    }).join("") + "</tbody></table>";
    if (writable && r.fields.some(function (f) { return !r.decisions[f.field]; })) html += btn("Accept selected", "act-selected");
    return html + "</details>";
  }

  function reviewError(last) {
    var text = last.error || "Review failed.";
    // Older rows have separate text, sometimes with an SA-ASK code of their own.
    return /^(ACT-R|SA-ASK-)\d+:/.test(text) ? text : (last.code || "ACT") + ": " + text;
  }

  function reviewHtml(doc) {
    var r = doc.act_review, live = doc.act_live, last = doc.act_last_run, stale = doc.act_outdated;
    var status = reviewState(doc), failed = status === "Failed";
    var scope = failed ? "Review failed" : "Never reviewed", action = "Read only", banner = "", counts = "";
    if (r) {
      scope = (last || live || stale ? "Last review" : "Ready") + " · <time>" + esc(fmtDateTime(r.created_at)) +
        "</time> by " + esc(displayName(r.by)) + (r.tap_rev ? " · from TAP v" + esc(r.tap_rev) : "");
      var pending = r.fields.filter(function (f) { return !r.decisions[f.field]; }).length;
      counts = '<div class="ar-counts"><span>Gaps ' + r.gaps.length + "</span><span>Risks " + r.risks.length +
        "</span><span>Fields " + pending + " to check</span></div>";
    }
    if (stale?.changed) banner = '<div class="ar-warning">Outdated · The demand changed after this review.</div>';
    else if (stale) banner = '<div class="ar-warning">Outdated · TAP changed after this review (v' + esc(stale.reviewed_rev) +
      " → v" + esc(stale.tap_rev_now) + ") · Uploaded by " + esc(displayName(stale.by)) +
      " <time>" + esc(fmtDateTime(stale.changed_at)) + "</time></div>";
    if (live) {
      scope = "Live · " + (live.trigger === "auto" || /^automatic/.test(live.by) ?
        "Started automatically after sync" :
        "Started by " + esc(displayName(live.by))) + ' <time data-elapsed="' + esc(live.started_at) + '">' + elapsed(live.started_at) + "</time>";
    } else if (failed) {
      banner += '<div class="ar-error" role="alert">' + esc(reviewError(last)) + "</div>";
    } else if (last) {
      banner += '<div role="status">Stopped by ' + (last.by === ME ? "you" : esc(displayName(last.by))) +
        " " + esc(fmtHHMM(last.at)) + (r ? " - last review kept" : "") + "</div>";
    }
    var cause = live ? null : doc.act_admin_error;     // the portal sends it to its admins only
    if (cause) banner += '<div class="ar-cause"><b>Only admins see this</b> · <time>' + esc(fmtDateTime(cause.at)) +
      "</time> · while " + esc(cause.step) + "<code>" + esc(cause.text) + "</code></div>";
    if (state.canWrite) {
      action = live ? btn("Stop", "act-stop") : btn(failed ? "Retry" : r ? "Run again" : "Run ACT review", "act-run", "", "dm-primary");
      if ((!live && doc.act_blocked) || (live && !live.run_id)) action = action.replace("<button ", "<button disabled ");
    }
    return '<div class="ar"><section class="ar-head ar-' + status + '"><div class="ar-top"><div><h3>ACT review</h3>' +
      '<div class="ar-scope">' + scope + "</div>" + banner + "</div>" + counts +
      '<div class="ar-action">' + (doc.act_blocked ? "<span>" + esc(doc.act_blocked.reason) + "</span>" : "") + action + "</div></div>" +
      (live ? '<ol class="dm-review-steps" aria-live="polite" aria-label="ACT review progress">' +
        progressHtml(state.reviewRun) + '</ol><div class="ar-tally">' + reviewTally(state.reviewRun) +
        '</div><div class="dm-review-bar" aria-hidden="true"></div>' :
        '<div class="ar-sources">' + reviewSources(doc) + "</div>") + "</section>" +
      (r ? (live ? '<p>Last review · ' + "<time>" + esc(fmtDateTime(r.created_at)) + "</time> · TAP v" + esc(r.tap_rev) + "</p>" : "") +
        '<div class="ar-report' + (stale ? " ar-stale" : "") + '"><div class="ar-note">ACT can be wrong - check the quote before acting.</div>' +
        '<div class="ar-filters" role="group" aria-label="Filter findings">' +
        ["All", "Gaps", "Risks", "High"].map(function (label, i) {
          var count = [r.gaps.length + r.risks.length, r.gaps.length, r.risks.length,
            r.risks.filter(function (risk) { return risk.severity === "high"; }).length][i];
          return btn(label + " (" + count + ")", "act-filter/" + label).replace("<button ", '<button aria-pressed="' + (!i) + '" ');
        }).join("") + "</div>" + findingsHtml(r.gaps, false) + findingsHtml(r.risks, true) + reviewFields(doc) +
        '<details><summary>Summary · ' + esc(r.model) + "</summary><p>" + esc(r.summary) + "</p>" + btn("Copy", "act-copy") + "</details>" + "</div>" : "") + "</div>";
  }

  function askGap(item) {
    function evidence(quote, cite) {
      return citation(cite) + (quote ? ': “' + quote + '”' : "");
    }
    quoteDiscussion("ACT review - " + item.title + ". " + item.detail + " " + evidence(item.quote, item.cite || {source: item.ref}) +
      (item.quote2 ? " / " + evidence(item.quote2, item.cite2) : ""));
    notify("Added to your message");
  }

  function quoteDiscussion(text) {
    var box = document.getElementById("dm-body");
    if (!box) return;
    var quote = document.createElement("blockquote"), line = document.createElement("div");
    quote.textContent = text;
    line.appendChild(document.createElement("br"));
    box.append(quote, line);
    box.focus();
    var range = document.createRange();
    range.setStart(line, 0);
    range.collapse(true);
    window.getSelection().removeAllRanges();
    window.getSelection().addRange(range);
    box.scrollIntoView({block: "center"});
  }

  function recordsTabHtml(doc) {
    var d = doc.demand;
    var sn = doc.sn_snapshot || {};
    var tabContent = "";

    if (state.tab === "ACT review") {
      tabContent = reviewHtml(doc);
    } else if (state.tab === "Artifacts") {
      var attsAll = doc.attachments || [];
      var shown = attsAll.filter(function (a) {
        return state.labelFilter === "All labels" || (a.label || "Other") === state.labelFilter;
      });
      tabContent = '<div class="dm-artifact-tools">' + labelFilterHtml(attsAll) +
        (state.canWrite ? btn("Upload", "upload-artifact", "upload") : "") + "</div>" +
        (shown.length
          ? shown.map(function (a) { return artifactRowHtml(d.number, a); }).join("")
          : '<p class="dm-dim">' + (attsAll.length ? "No matching artifacts." : "No artifacts yet.") + "</p>");
    } else if (state.tab === "Activity") {
      var acts = doc.activity || [];
      tabContent = acts.length
        ? acts.map(function (a) {
          return '<div class="dm-log ' + (a.kind === "sn_sync" && a.summary.indexOf("changed") >= 0 ? "dm-red" : "") + '">' +
            esc(displayText(a.summary)) + " <small>" + esc(fmtDateTime(a.created_at)) + "</small></div>";
        }).join("")
        : '<p class="dm-dim">No activity recorded yet.</p>';
    } else {
      var snPairs = [
        ["Number", d.number],
        ["State", sn.state || "Pending sync"],
        ["Short description", sn.short_description || d.title],
        ["Requested by", displayName(sn.requested_by) || "—"],
        ["Portfolio", sn.portfolio || "—"],
        ["Business unit", sn.business_unit || "—"],
        ["Opened", sn.opened_at || "—"],
        ["Due date", sn.due_date || "—"],
        ["Assignment group", sn.assignment_group || "—"]
      ];
      (sn.extra_fields || []).forEach(function (ef) {
        if (ef && ef.label) snPairs.push([ef.label, ef.value || "—"]);
      });
      snPairs.push(["Last sync", sn.read_at ? fmtDateTime(sn.read_at) : "Not synced yet"]);

      var descText = String(sn.description || "").trim();
      var descSection = "<h3>Description</h3>" + (
        descText
          ? '<p class="dm-pre">' + esc(descText) + "</p>"
          : '<p class="dm-dim">Description: not returned by ServiceNow (field access?)</p>'
      );

      var snLinkBtn = d.sn_link
        ? '<p><a class="dm-btn" target="_blank" rel="noopener noreferrer" href="' + esc(d.sn_link) + '">' + ic("ext") + "Open in ServiceNow</a></p>"
        : "";
      tabContent = factsHtml(snPairs) + descSection + snLinkBtn + publishHistoryHtml(doc);
    }

    var ids = (doc.attachments || []).map(function (a) { return a.id; }).join(" ");
    return '<section class="dm-sheet dm-records" data-files="' + esc(ids) + '"><nav class="dm-tabs" aria-label="Demand records">' +
      ["Artifacts", "Activity", "ACT review", "ServiceNow"].map(function (t) {
        if (t === "ACT review" && !state.actEnabled) return "";
        var button = btn(t, "tab/" + t, "", t === state.tab ? "dm-active" : "");
        return t === "ACT review" ? button.replace(">ACT review<", function () { return ">" + reviewTabLabel(doc) + "<"; }) : button;
      }).join("") + '</nav><div class="dm-tabcontent">' + tabContent + "</div></section>";
  }

  function detailViewHtml() {
    var doc = state.detail;
    if (!doc || !doc.demand) return '<p class="dm-empty">Demand not found.</p>';
    var d = doc.demand;
    var sn = doc.sn_snapshot || {};

    var overdue = d.due_date && extractYMD(d.due_date) && extractYMD(d.due_date) < todayYMD() && !isCompletedRecord(d);
    var extraDueHtml = (sn.extra_fields || []).filter(function (ef) {
      return ef && ef.value && isDueExtraLabel(ef.label);
    }).map(function (ef) {
      var ymd = extractYMD(ef.value);
      var efOverdue = ymd && ymd < todayYMD() && !isCompletedRecord(d);
      return '<div class="dm-next-due"><span class="dm-next-due-lbl">' + esc(ef.label) + ":</span> " +
        '<time class="' + (efOverdue ? "dm-red" : "") + '"' + (ymd ? ' datetime="' + esc(ymd) + '"' : "") + ">" +
        esc(fmtDate(ef.value)) + "</time></div>";
    }).join("");

    var fields = [
      ["EA lead", displayName(d.ea_lead) || "Unassigned", false, leadCue(d)],
      ["Requested by", displayName(d.requested_by) || "Pending sync", false],
      ["Next step", d.next_step || "—", true],
      ["Due", d.due_date ? fmtDate(d.due_date) : "—", false],
      ["Last sync", sn.read_at ? fmtDateTime(sn.read_at) : "Not synced", false]
    ];
    Object.keys(doc.ea_fields || {}).forEach(function (name) {
      var entry = doc.ea_fields[name];
      fields.push([name, entry.value + " (from ACT review, accepted by " + entry.by + " " + fmtDate(entry.at) + ")", false]);
    });
    var titleBlock = '<div class="dm-titleblock">' + fields.map(function (kv) {
      return '<div class="dm-field"><small>' + esc(kv[0]) +
        '</small><b class="' + (kv[0] === "Due" && overdue ? "dm-red" : "") + '">' + esc(kv[1]) + "</b>" +
        (kv[3] || "") + (kv[2] && extraDueHtml ? extraDueHtml : "") + "</div>";
    }).join("") + "</div>";

    var snIdx = snStateIndex(d.sn_state);
    var rng = snActiveRange();
    var readNote = snReadNote(sn.read_at);
    var snUnknown = !!(d.sn_state && snIdx < 0);
    var snBarHtml = snUnknown
      ? exceptionChipHtml(d.sn_state)
      : ('<ol class="dm-snbar ' + snColsClass() + (state.stageColors === "servicenow" ? " dm-sncolors" : "") + '" aria-label="ServiceNow states">' + state.snStates.map(function (st, i) {
          var cls = snIdx >= 0 ? (i < snIdx ? "dm-past" : (i === snIdx ? "dm-here" : "")) : "";
          var aria = (snIdx >= 0 && i === snIdx) ? ' aria-current="step"' : "";
          var prefix = (snIdx >= 0 && i < snIdx) ? "✓ " : "";
          return '<li class="' + cls + '"' + aria + ">" + prefix + esc(st) + "</li>";
        }).join("") + "</ol>");

    var routingBlock = "";
    if (state.stageView === "servicenow_only") {
      routingBlock = '<section class="dm-routehead"><b>Routing</b><small>' + esc(readNote) + "</small></section>" +
        '<section class="dm-workflow" aria-label="Demand routing">' + snBarHtml + "</section>";
    } else if (state.stageView === "both") {
      var routeHeadBoth = '<section class="dm-routehead"><b>Routing</b><strong>' + esc(d.stage) + "</strong>" +
        "<span>ServiceNow: " + esc(d.sn_state || "Pending sync") + "</span>" +
        "<small>" + esc(readNote) + "</small></section>";
      var portalTrack = '<section class="dm-routing" aria-label="Routing history"><ol>' + state.stages.map(function (st, i) {
        var h = (d.stage_history || {})[st];
        var cls = i < d.stage_index ? "dm-done dm-past" : (i === d.stage_index ? "dm-current" : "dm-future");
        var tag = i === d.stage_index ? "strong" : "span";
        return '<li class="' + cls + '"><' + tag + ">" + esc(st) + "</" + tag + ">" +
          (h ? "<small>" + esc(fmtDate(h.at)) + "</small><small>" + esc(displayName(h.by)) + "</small>" : "<small>Pending</small>") + "</li>";
      }).join("") + "</ol></section>";
      routingBlock = routeHeadBoth +
        '<section class="dm-workflow dm-workflow-both" aria-label="ServiceNow states">' + snBarHtml + "</section>" +
        portalTrack;
    } else {
      var eaBlock = "";
      if (!snUnknown) {
        if (snIdx >= 0 && rng[0] >= 0 && snIdx < rng[0]) {
          eaBlock = '<div class="dm-eagrid ' + snColsClass() + '"><div class="dm-eawork">EA work starts at ' + esc(state.snStates[rng[0]]) + "</div></div>";
        } else {
          var eaIdx = (d.ea_step_index != null) ? Number(d.ea_step_index) : -1;
          var activeEa = isActiveEaSn(d.sn_state);
          var allDone = (rng[1] >= 0 && snIdx > rng[1]) || !!d.ea_step_done;
          var nextEaBtn = (state.canWrite && activeEa && !allDone && eaIdx < state.eaSteps.length - 1)
            ? btn("Move to " + state.eaSteps[eaIdx + 1], "advance-ea", "", "dm-eanext")
            : (allDone ? "<span>✓ Done</span>" : "");
          var eaLis = state.eaSteps.map(function (step, i) {
            var current = activeEa && !allDone && i === eaIdx;
            var past = allDone || (eaIdx >= 0 && i < eaIdx);
            var h = (d.ea_step_history || {})[step];
            var meta = h
              ? (esc(displayName(h.by)) + "<br>" + esc(fmtDate(h.at)))
              : (past ? "Passed" : "Pending");
            return '<li class="dm-step' + i + " " + (current ? "dm-here" : (past ? "dm-past" : "")) + '"' +
              (current ? ' aria-current="step"' : "") + "><b>" + esc(step) + "</b><small>" + meta + "</small></li>";
          }).join("");
          var eaWrapCls = (state.snStates.length === 6) ? "dm-eawork" : "dm-eawork dm-eawork-full";
          eaBlock = '<div class="dm-eagrid ' + snColsClass() + '"><div class="' + eaWrapCls + '">' +
            '<div class="dm-eacaption"><b>EA sub-steps</b>' + nextEaBtn + "</div>" +
            '<ol class="dm-eatrack" aria-label="EA sub-steps">' + eaLis + "</ol></div></div>";
        }
      }
      routingBlock = '<section class="dm-routehead"><b>Routing</b><small>' + esc(readNote) + "</small></section>" +
        '<section class="dm-workflow" aria-label="Demand routing">' + snBarHtml + eaBlock + "</section>";
    }

    var msgs = doc.messages || [];
    var msgById = {};
    msgs.forEach(function (m) { msgById[m.id] = m; });
    var decs = doc.decisions || [];
    var decByMsg = {};
    decs.forEach(function (dc) { if (dc.source_message_id) decByMsg[dc.source_message_id] = true; });

    var decHtml = decs.map(function (dc) {
      return '<div class="dm-decision"><small>Pinned decision</small><p>' + esc(dc.body) + "</p><small>" +
        esc(displayName(dc.decided_by)) + " · " + esc(fmtDateTime(dc.decided_at)) +
        (dc.source_message_id ? ' · <a href="#msg-' + dc.source_message_id + '" data-source="' + dc.source_message_id + '">Message #' + dc.source_message_id + "</a>" : "") +
        "</small></div>";
    }).join("");

    var shownMsgs = state.allMessages ? msgs : msgs.slice(0, 3);
    var msgHtml = shownMsgs.map(function (m) {
      var parent = m.parent_id ? msgById[m.parent_id] : null;
      var isEditing = state.editingId === m.id;
      var mentionsMe = !!(ME && (m.mentions || []).some(function (u) {
        return String(u || "").toLowerCase() === ME.toLowerCase();
      }));
      var bodyPart = isEditing
        ? '<form class="dm-edit-form" data-msg-id="' + m.id + '"><textarea name="body" required>' + esc(m.body) + '</textarea>' +
          '<div class="dm-tools"><button type="submit" class="dm-primary">Save</button>' + btn("Cancel", "cancel-edit", "", "dm-textbtn") + "</div></form>"
        : '<div class="dm-rich">' + renderSafeMarkup(m.body, m.unread, mentionsMe) + "</div>";
      var atts = (m.attachments || []).map(function (a) { return fileLinkHtml(d.number, a); }).join(" ");
      var actions = "";
      if (state.canWrite && !isEditing) {
        actions += btn("Reply", "reply/" + m.id, "", "dm-textbtn");
        if (m.can_edit) actions += btn("Edit", "edit-msg/" + m.id, "", "dm-textbtn");
        actions += btn(decByMsg[m.id] ? "Decision recorded" : "Mark decision", "decision/" + m.id, "", "dm-textbtn");
      }
      if (m.unread) actions += btn("Mark read", "read/" + m.id, "", "dm-textbtn");
      return '<article id="msg-' + m.id + '" class="dm-message ' + (m.parent_id ? "dm-reply" : "") + '">' +
        '<div class="dm-row"><b>' + esc(displayName(m.author)) + "</b><time>" + esc(fmtDateTime(m.created_at)) +
        (m.edited_at ? " (edited)" : "") + "</time></div>" +
        (parent ? "<small>Reply to " + esc(displayName(parent.author)) + "</small>" : "") +
        bodyPart + (atts ? "<div>" + atts + "</div>" : "") +
        (actions ? "<div>" + actions + "</div>" : "") + "</article>";
    }).join("");

    var dnCounts = {};
    state.seenUsers.forEach(function (u) {
      var k = displayName(u).toLowerCase();
      dnCounts[k] = (dnCounts[k] || 0) + 1;
    });
    var chipUsers = doc.mention_users || [];
    var mentionChips = chipUsers.map(function (u) {
      var dn = displayName(u);
      var dup = (dnCounts[dn.toLowerCase()] || 0) > 1;
      var label = dup && u !== dn ? (dn + " (" + u.slice(-4) + ")") : dn;
      return '<button type="button" class="dm-mention-chip" data-act="mention" data-cn="' + esc(u) + '" title="' + esc(u) + '">@' + esc(label) + "</button>";
    }).join("");

    var formatBar = '<div class="dm-formatbar" role="toolbar" aria-label="Text formatting">' +
      FORMATS.map(function (f) {
        return '<button type="button" class="' + f[4] + '" data-act="format/' + f[0] + '" aria-label="' + esc(f[1]) + '" title="' + esc(f[1] + " (" + f[3] + ")") + '">' + esc(f[2]) + "</button>";
      }).join("") + "</div>";

    var composer = state.canWrite
      ? '<form class="dm-composer" id="dm-compose">' +
        '<label id="dm-editor-label" for="dm-body">' +
        (state.replyTo ? "Reply to " + esc(displayName(state.replyTo.author)) + " " + btn("Cancel reply", "cancel-reply", "", "dm-textbtn") : "Add a message") +
        "</label>" +
        (mentionChips ? '<div class="dm-mention-bar" aria-label="Mention a teammate">' + mentionChips + "</div>" : "") +
        '<div class="dm-editorbox">' + formatBar +
        '<div id="dm-body" class="dm-editor dm-rich" contenteditable="true" role="textbox" aria-multiline="true" aria-labelledby="dm-editor-label" data-placeholder="Write a message or @mention a teammate"></div></div>' +
        (window.askActStream ? fzBarHtml() : "") +
        '<div id="dm-mention-hint" class="dm-mention-hint" role="status" aria-live="polite"></div>' +
        '<div class="dm-row"><div>' + btn("Attach file", "attach", "clip", "dm-textbtn") + '<input type="file" hidden id="dm-attachment"></div>' +
        '<button type="submit" class="dm-primary">Post message</button></div>' +
        '<div class="dm-attach-opts" id="dm-attach-opts" hidden><small id="dm-att-name"></small>' +
        '<label>Artifact label <select id="dm-attach-label"><option value="auto" selected>Auto (from the rules)</option>' + optionsHtml(state.artifactLabels, "") + "</select></label></div>" +
        "<small>Posting as " + esc(displayName(ME) || "portal user") + " with card login</small></form>"
      : '<p class="dm-dim">Read-only access. Write access is required to post messages.</p>';

    var discussionHtml = '<section class="dm-sheet dm-side" id="discussion">' +
      '<div class="dm-sectionhead"><h2>Discussion <span class="dm-count">' + msgs.length + "</span></h2>" + ic("chat") + "</div>" +
      decHtml +
      (msgHtml || '<p class="dm-dim">No discussion messages yet.</p>') +
      (msgs.length > 3 ? btn(state.allMessages ? "Show first 3 messages" : "Show " + (msgs.length - 3) + " more messages", "more", "", "dm-textbtn dm-more") : "") +
      composer + "</section>";

    var topTools = (d.sn_link ? '<a class="dm-btn" target="_blank" rel="noopener noreferrer" href="' + esc(d.sn_link) + '">' + ic("ext") + "Open in ServiceNow</a>" : "") +
      btn("Share to Teams", "share", "share", "dm-textbtn");

    var publishBtn = publishButtonHtml(doc);

    var coverTools = (state.canWrite
      ? btn("Edit", "edit") + (state.stageView === "both" && d.stage_index < state.stages.length - 1 ? btn("Move to " + state.stages[d.stage_index + 1], "advance") : "")
      : "") + publishBtn;

    var tagsHtml = (d.tags && d.tags.length)
      ? '<div class="dm-tags">' + d.tags.map(function (t) { return '<span class="dm-tag">' + esc(t) + "</span>"; }).join("") + "</div>"
      : "";

    var descText = String(sn.description || "").trim();
    var descHtml = "";
    if (descText) {
      var descLong = descText.length > 400;
      var shownDesc = (descLong && !state.fullDescription) ? (descText.slice(0, 400).trimEnd() + "…") : descText;
      descHtml = '<div class="dm-desc">' + esc(shownDesc) + "</div>" +
        (descLong ? btn(state.fullDescription ? "Show less" : "Show full description", "toggle-desc", "", "dm-textbtn dm-desc-toggle") : "");
    }

    return '<div class="dm-row">' + crumbsHtml(d.number) + '<div class="dm-tools">' + topTools + "</div></div>" +
      '<header class="dm-cover"><div class="dm-coverintro"><div>' +
      '<p class="dm-folio"><b class="dm-folio-num">' + esc(d.number) + "</b> <span>/</span> " + esc(d.portfolio || "Pending sync") + "</p>" +
      "<h1>" + esc(d.title) + "</h1>" + descHtml + tagsHtml + "</div>" +
      '<div class="dm-tools">' + coverTools + "</div></div>" + titleBlock + "</header>" +
      routingBlock + (state.tab === "ACT review" ? recordsTabHtml(doc) : "") +
      '<div class="dm-bodygrid">' + discussionHtml +
      '<aside class="dm-rail">' + (state.tab === "ACT review" ? "" : recordsTabHtml(doc)) + tapPanelHtml(doc) + "</aside></div>";
  }

  function showMenu(button) {
    var menu = button.nextElementSibling;
    menu.hidden = false;
    button.setAttribute("aria-expanded", "true");
    menu.style.left = Math.max(0, Math.min(button.offsetLeft, button.offsetParent.clientWidth - menu.offsetWidth)) + "px";
  }

  function closeMenu() {
    var button = app.querySelector('.dm-pick[aria-expanded="true"]');
    if (!button) return;
    button.setAttribute("aria-expanded", "false");
    button.nextElementSibling.hidden = true;
    return button;
  }

  function narrowMenu(input) {
    var found = false;
    input.parentElement.querySelectorAll(".dm-option").forEach(function (row) {
      row.hidden = !row.querySelector("label").textContent.toLowerCase().includes(input.value.toLowerCase());
      if (!row.hidden) found = true;
    });
    input.parentElement.querySelector("p").hidden = found;
  }

  // Keep the search caret and the open checklist in place across async list renders.
  function renderList() {
    var active = document.activeElement;
    var menu = app.querySelector(".dm-menu:not([hidden])");
    var scroll = menu && menu.lastElementChild.scrollTop;
    var focus = active.id;
    var action = active.dataset.act;
    var caret = active.selectionStart;
    app.innerHTML = listViewHtml();
    var target = focus && document.getElementById(focus);
    if (menu) {
      var next = document.getElementById(menu.id);
      showMenu(next.previousElementSibling);
      next.firstElementChild.value = menu.firstElementChild.value;
      narrowMenu(next.firstElementChild);
      next.lastElementChild.scrollTop = scroll;
      if (active.classList.contains("dm-find")) target = next.firstElementChild;
      if (active.dataset.field) target = Array.from(next.querySelectorAll("input")).find(function (el) { return el.value === active.value && el.dataset.field; });
    }
    if (action) target = Array.from(app.querySelectorAll("[data-act]")).find(function (el) { return el.dataset.act === action; });
    if (target) {
      target.focus({preventScroll: true});
      if (caret != null && target.setSelectionRange) target.setSelectionRange(caret, active.selectionEnd);
    }
  }

  function render() {
    var panel = document.getElementById("dm-fz");
    if (state.fz && (state.view !== "detail" || state.demandId !== state.fz.num || state.loading || state.error)) clearFormalize();
    if (state.reviewRun && (state.view !== "detail" || state.demandId !== state.reviewRun.num ||
        state.detail?.act_live !== state.reviewRun.live)) state.reviewRun = null;
    watchReview();
    clearInterval(tickTimer);
    if (window.askActDemand && (state.view !== "detail" || state.error || state.loading)) window.askActDemand(null);
    var existingTap = app.querySelector(".dm-tap");
    if (existingTap) state.tapOpen = !!existingTap.open;
    if (state.loading) {
      app.innerHTML = '<p class="dm-empty">Loading ' + esc(state.pageTitle) + "…</p>";
      return;
    }
    if (state.error) {
      app.innerHTML = '<p class="dm-error" role="alert">' + esc(state.error) + "</p>";
      return;
    }
    var draft = document.getElementById("dm-body");
    if (state.view === "detail") app.innerHTML = detailViewHtml();
    else renderList();
    if (state.view === "detail" && window.askActDemand && state.detail) {
      window.askActDemand(state.detail.demand.number, state.detail.demand.title, state.canWrite ? quoteDiscussion : null);
    }
    if (actTab() && !state.reviewRun) runReview(state.demandId, true);
    reviewClock();
    var next = document.getElementById("dm-body");
    if (next && draft && draft.dataset.number === state.demandId && draft.dataset.edit === String(state.editingId)) {
      next.replaceWith(draft);
      if (panel && state.fz && state.fz.phase === "running") document.getElementById("dm-fz").replaceWith(panel);
    } else if (next) {
      next.dataset.number = state.demandId;
      next.dataset.edit = String(state.editingId);
    }
  }

  function openModal(title, bodyHtml, submitLabel, onSubmit) {
    if (!dialog) return;
    dialog.innerHTML = '<form id="dm-modal-form"><div class="dm-sectionhead"><h2>' + esc(title) + "</h2>" +
      btn("Close", "close", "", "dm-textbtn") + "</div>" + bodyHtml +
      '<p class="dm-error" id="dm-modal-err" role="alert"></p>' +
      '<button type="submit" class="dm-primary">' + esc(submitLabel) + "</button></form>";
    var form = dialog.querySelector("#dm-modal-form");
    form.onsubmit = function (ev) {
      ev.preventDefault();
      var errEl = dialog.querySelector("#dm-modal-err");
      if (errEl) errEl.textContent = "";
      onSubmit(new FormData(form), function (msg) {
        if (errEl) errEl.textContent = msg;
      });
    };
    dialog.showModal();
  }

  function openUploadTapModal(preselectedFile, fixedNum) {
    var numHint = fixedNum || (state.view === "detail" && state.detail ? state.detail.demand.number : "");
    var body = "<p>Choose a TAP summary .docx named with its demand number (DMNDN00012xx). If the filename does not start with a number, enter it below.</p>" +
      '<label>TAP document (.docx)<input type="file" name="doc" accept=".docx"' + (preselectedFile ? "" : " required") + "></label>" +
      (preselectedFile ? '<p class="dm-small">Selected: <b>' + esc(preselectedFile.name) + "</b></p>" : "") +
      '<label>Demand number (auto-detected from filename if blank)<input type="text" name="number" value="' + esc(numHint) + '" placeholder="DMNDN0001236" ' + (numHint ? "readonly" : "") + "></label>" +
      '<label>Revision note<input type="text" name="note" value="TAP revised"></label>';
    openModal(numHint ? "Upload new revision (" + numHint + ")" : "Upload TAP", body, "Upload TAP", function (fd, showErr) {
      var file = (fd.get("doc") && fd.get("doc").size) ? fd.get("doc") : preselectedFile;
      if (!file) { showErr("Choose a .docx file."); return; }
      var num = String(fd.get("number") || "").trim().toUpperCase();
      var note = String(fd.get("note") || "").trim();
      fileToBase64(file).then(function (b64) {
        var endpoint = num ? ("api/demands/" + encodeURIComponent(num) + "/tap") : "api/demands/tap";
        return apiPost(endpoint, { filename: file.name, data_b64: b64, number: num, note: note });
      }).then(function (res) {
        dialog.close();
        notify("Uploaded TAP v" + res.rev + " for " + res.number);
        if (state.view === "detail" && state.demandId === res.number) loadDetail(res.number);
        else navigate("detail", res.number);
      }).catch(function (err) {
        showErr(err.message || "Upload failed.");
        if (err.data && err.data.needs_number) {
          var inp = dialog.querySelector('input[name="number"]');
          if (inp) { inp.readOnly = false; inp.required = true; inp.focus(); }
        }
      });
    });
  }

  function openUploadArtifactModal(num) {
    var body = "<p>Allowed types: " + esc(state.allowedAttachments.join(", ")) + "</p>" +
      '<label>Artifact file<input type="file" name="file" required data-label-preview="1"></label>' +
      '<p class="dm-lblpreview" id="dm-lbl-preview">' + labelPreviewHtml("") + "</p>" +
      '<label>Label<select name="label"><option value="auto" selected>Auto (from the rules)</option>' + optionsHtml(state.artifactLabels, "") + "</select></label>";
    openModal("Upload artifact", body, "Upload artifact", function (fd, showErr) {
      var file = fd.get("file");
      if (!file || !file.size) { showErr("Choose a file."); return; }
      var lbl = String(fd.get("label") || "auto");
      fileToBase64(file).then(function (b64) {
        return apiPost("api/demands/" + encodeURIComponent(num) + "/attachments", {
          filename: file.name, content_type: file.type || "application/octet-stream", data_b64: b64, label: lbl
        });
      }).then(function () {
        dialog.close();
        state.labelFilter = "All labels";
        notify(lbl === "auto" ? "Artifact uploaded - label set automatically." : "Artifact uploaded with label " + lbl + ".");
        loadDetail(num);
      }).catch(function (err) { showErr(err.message || "Upload failed."); });
    });
  }

  function moveStage(num, stageName) {
    apiPost("api/demands/" + encodeURIComponent(num) + "/stage", { stage: stageName }).then(function () {
      notify("Moved " + num + " to " + stageName);
      if (state.view === "detail") loadDetail(num);
      else loadList();
    }).catch(function (err) { notify(err.message || "Move failed."); });
  }

  function moveEaStep(num, stepName) {
    apiPost("api/demands/" + encodeURIComponent(num) + "/ea-step", { ea_step: stepName }).then(function () {
      notify("Moved " + num + " to " + stepName);
      if (state.view === "detail") loadDetail(num);
      else loadList();
    }).catch(function (err) { notify(err.message || "Move failed."); });
  }

  function collectEditorMentions(root) {
    if (!root) return [];
    var out = [];
    var seen = {};
    root.querySelectorAll("[data-cn]").forEach(function (el) {
      var cn = String(el.getAttribute("data-cn") || "").trim();
      if (cn && !seen[cn.toLowerCase()]) {
        seen[cn.toLowerCase()] = true;
        out.push(cn);
      }
    });
    return out;
  }

  function updateMentionHint(editor) {
    var hintEl = document.getElementById("dm-mention-hint");
    if (!hintEl || !editor) return;
    var groups = {};
    state.seenUsers.forEach(function (u) {
      var dn = displayName(u);
      var k = dn.toLowerCase();
      if (!groups[k]) groups[k] = { dn: dn, cns: [] };
      groups[k].cns.push(u);
    });
    var covered = {};
    collectEditorMentions(editor).forEach(function (cn) {
      covered[displayName(cn).toLowerCase()] = true;
    });
    var text = editor.textContent || "";
    var hints = [];
    Object.keys(groups).forEach(function (k) {
      var g = groups[k];
      if (g.cns.length < 2 || covered[k]) return;
      var re = new RegExp("(^|[^A-Za-z0-9_])@" + g.dn.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "(?![A-Za-z0-9_])", "i");
      if (re.test(text)) {
        hints.push(g.cns.length + " people named " + g.dn + " - pick from the list");
      }
    });
    hintEl.textContent = hints.join(" · ");
    var sel = window.getSelection(), node = sel?.anchorNode;
    if (!sel?.isCollapsed || node?.nodeType !== 3 || !editor.contains(node) || node.parentElement.closest("[data-cn]")) return;
    var typed = /(?:^|\s)(@[^@\n]{0,80})$/.exec(node.data.slice(0, sel.anchorOffset));
    if (!typed) return;
    var query = typed[1].slice(1).toLowerCase();
    var range = sel.getRangeAt(0).cloneRange();
    range.setStart(node, sel.anchorOffset - typed[1].length);
    state.seenUsers.filter(function (cn) {
      return (displayName(cn) + " " + cn).toLowerCase().includes(query);
    }).slice(0, 12).forEach(function (cn) {
      var pick = document.createElement("button");
      pick.type = "button";
      pick.className = "dm-mention-chip";
      pick.dataset.act = "mention";
      pick.dataset.cn = cn;
      pick.title = cn;
      pick.textContent = "@" + displayName(cn) + (groups[displayName(cn).toLowerCase()].cns.length > 1 ? " (" + cn.slice(-4) + ")" : "");
      pick.mentionRange = range;
      hintEl.appendChild(pick);
    });
  }

  function handleAction(act, triggerEl) {
    var slash = act.indexOf("/");
    var key = slash >= 0 ? act.slice(0, slash) : act;
    var arg = slash >= 0 ? act.slice(slash + 1) : "";
    var d = state.detail ? state.detail.demand : null;

    if (key === "publish") { openPublishModal(); return; }
    if (key === "pub-rebuild") {
      var pkr = publishPicks(), note = document.getElementById("dm-pub-note");
      if (pkr && note && PUB) { note.value = buildWorkNote(PUB.doc, pkr.decPicks, pkr.disc); PUB.edited = false; document.getElementById("dm-pub-edited").hidden = true; publishSummary(); }
      return;
    }
    if (key === "pub-history") { if (dialog && dialog.open) dialog.close(); state.tab = "ServiceNow"; render(); var ph = app.querySelector(".dm-pubhist"); if (ph) ph.scrollIntoView({block: "center"}); return; }
    if (key === "act-stop") { triggerEl.disabled = true; stopReview(); return; }
    if (key === "act-run") { triggerEl.disabled = true; runReview(d.number); return; }
    if (key === "act-copy") {
      if (!navigator.clipboard) return notify("Clipboard unavailable.");
      navigator.clipboard.writeText(state.detail.act_review.summary).then(function () { notify("Summary copied."); })
        .catch(function () { notify("Clipboard unavailable."); });
      return;
    }
    if (key === "act-filter") {
      app.querySelectorAll(".ar-filters button").forEach(function (b) { b.setAttribute("aria-pressed", String(b === triggerEl)); });
      app.querySelectorAll(".ar-report [data-group], .ar-item").forEach(function (el) {
        var risk = el.dataset.group === "Risks" || el.classList.contains("ar-risk");
        if (el.dataset.group === "Risks") {
          var count = state.detail.act_review.risks.filter(function (r) { return arg !== "High" || r.severity === "high"; }).length;
          el.textContent = (arg === "High" ? "High risks" : "Risks") + " (" + count + ")";
        }
        el.hidden = arg === "High" ? !(el.dataset.group === "Risks" || el.classList.contains("ar-high")) :
          arg !== "All" && risk !== (arg === "Risks");
      });
      return;
    }
    if (key === "act-risk") { askGap(state.detail.act_review.risks[Number(arg)]); return; }
    if (key === "act-ask") { askGap(state.detail.act_review.gaps[Number(arg)]); return; }
    if (key === "act-accept" || key === "act-dismiss" || key === "act-selected") {
      var review = state.detail.act_review;
      var indices = key === "act-selected" ? Array.from(app.querySelectorAll(".dm-act-pick:checked"), function (el) { return el.value; }) : [arg];
      if (!indices.length) return notify("Select at least one field.");
      apiPost("api/demands/" + d.number + "/act-decide", {
        review_id: review.id, decision: key === "act-dismiss" ? "dismiss" : "accept",
        fields: indices.map(function (idx) { return review.fields[Number(idx)].field; })
      }).then(function () {
        if (state.detail?.act_review === review) loadDetail(d.number);
      }).catch(function (err) { notify(err.message); });
      return;
    }
    if (key === "close") { if (dialog && dialog.open) dialog.close(); return; }
    if (key === "label-filter") { state.labelFilter = arg || "All labels"; render(); return; }
    if (key === "fz-run") { runFormalize(); return; }
    if (key === "fz-accept") { fzAccept(); return; }
    if (key === "fz-discard") {
      var hadText = state.fz && state.fz.phase === "done";
      clearFormalize();
      fzUpdate();
      if (hadText) notify("Suggestion discarded - your own words are kept.");
      var ed = document.getElementById("dm-body"); if (ed) ed.focus();
      return;
    }
    if (key === "format") { applyFormat(arg); return; }
    if (key === "pick") {
      var previous = closeMenu();
      if (previous !== triggerEl) {
        showMenu(triggerEl);
        triggerEl.nextElementSibling.firstElementChild.focus();
      }
      return;
    }
    if (key === "copy-link") {
      var fallback = function () {
        var input = document.createElement("textarea");
        input.value = location.href;
        app.append(input);
        input.select();
        var copied = document.execCommand("copy");
        input.remove();
        triggerEl.focus();
        notify(copied ? "Link copied" : "Copy the link from the address bar.");
      };
      if (navigator.clipboard) navigator.clipboard.writeText(location.href).then(function () { notify("Link copied"); }, fallback);
      else fallback();
      return;
    }
    if (key === "only" || key === "remove") {
      var parts = arg.split("/"), field = parts[0], index = Number(parts[1]);
      if (key === "only") {
        state.picks[field] = [state.facets[field][index].value];
        if (field === "sn_state" && isClosedStage(state.picks[field][0])) state.open = false;
        closeMenu().focus();
      } else state.picks[field].splice(index, 1);
      updateList();
      return;
    }
    if (key === "clear-all" || key === "clear-q") {
      state.q = "";
      if (key === "clear-all") {
        state.localStage = "";
        Object.keys(fields).forEach(function (k) { state.picks[k] = []; });
        state.filter = "All";
        state.open = false;
      }
      app.querySelector("#dm-q").value = "";
      app.querySelector("#dm-q").focus();
      updateList();
      return;
    }
    if (key === "toggle-open") {
      state.open = !state.open;
      if (state.open) {
        state.picks.sn_state = state.picks.sn_state.filter(function (stage) { return !isClosedStage(stage); });
      }
      updateList();
      return;
    }
    if (key === "filter") { state.filter = VIEWS[Number(arg)] || "All"; updateList(); return; }
    if (key === "sort") {
      if (state.sort === arg) state.dir = -state.dir;
      else { state.sort = arg; state.dir = 1; }
      updateList();
      return;
    }
    if (key === "expand") { state.expanded = state.expanded === arg ? "" : arg; render(); return; }
    if (key === "tab") {
      state.tab = arg;
      var refreshPublish = arg === "ServiceNow" && d && publishInfo(state.detail).history.some(function (r) {
        return r.status === "queued" || r.status === "running";
      });
      history.replaceState(Object.assign({}, history.state, {actTab: arg === "ACT review" ? d.number : ""}), "");
      render();
      if (refreshPublish) loadDetail(d.number);

      return;
    }
    if (key === "more") { state.allMessages = !state.allMessages; render(); return; }
    if (key === "toggle-desc") { state.fullDescription = !state.fullDescription; render(); return; }
    if (key === "use-as-tap" && d && arg) {
      apiPost("api/demands/" + encodeURIComponent(d.number) + "/attachments/" + encodeURIComponent(arg) + "/use-as-tap", {}).then(function (res) {
        notify("Created TAP v" + res.rev + " from ServiceNow attachment.");
        loadDetail(d.number);
      }).catch(function (err) { notify(err.message || "Could not use attachment as TAP."); });
      return;
    }
    if (key === "upload") { openUploadTapModal(null, ""); return; }
    if (key === "upload-artifact" && d) { openUploadArtifactModal(d.number); return; }
    if (key === "add") {
      openModal("Add demand",
        '<label>Demand number<input type="text" name="number" required placeholder="DMNDN0001246" pattern="[Dd][Mm][Nn][Dd][Nn][0-9]{7}"></label>' +
        '<label>Working title (optional before sync)<input type="text" name="title" placeholder="Short description"></label>' +
        '<label>EA lead<input type="text" name="ea_lead" value="' + esc(ME) + '"></label>' +
        '<label>Priority<select name="priority">' + optionsHtml(state.priorities, "Medium") + "</select></label>",
        "Add demand",
        function (fd, showErr) {
          apiPost("api/demands", {
            number: fd.get("number"), title: fd.get("title"), ea_lead: fd.get("ea_lead"), priority: fd.get("priority")
          }).then(function (res) {
            dialog.close();
            notify("Added " + res.number);
            navigate("detail", res.number);
          }).catch(function (err) { showErr(err.message || "Could not add demand."); });
        });
      return;
    }
    if (key === "move") {
      var rec = state.demands.find(function (x) { return x.number === arg; });
      if (!rec) return;
      openModal("Move " + rec.number,
        '<label>Portal stage<select name="stage">' + optionsHtml(state.stages, rec.stage) + "</select></label>",
        "Move demand",
        function (fd) { dialog.close(); moveStage(rec.number, fd.get("stage")); });
      return;
    }
    if (key === "move-ea") {
      var recEa = state.demands.find(function (x) { return x.number === arg; });
      if (!recEa || !isActiveEaSn(recEa.sn_state)) return;
      openModal("Change EA sub-step",
        '<label>' + esc(recEa.number) + '<select name="ea_step">' + optionsHtml(state.eaSteps, recEa.ea_step || state.eaSteps[0]) + "</select></label>",
        "Save sub-step",
        function (fd) { dialog.close(); moveEaStep(recEa.number, fd.get("ea_step")); });
      return;
    }
    if (key === "advance" && d && d.stage_index < state.stages.length - 1) {
      moveStage(d.number, state.stages[d.stage_index + 1]);
      return;
    }
    if (key === "advance-ea" && d && isActiveEaSn(d.sn_state)) {
      var curEaIdx = (d.ea_step_index != null) ? Number(d.ea_step_index) : -1;
      if (curEaIdx < state.eaSteps.length - 1) {
        moveEaStep(d.number, state.eaSteps[curEaIdx + 1]);
      }
      return;
    }
    if (key === "edit" && d) {
      var portalLead = d.ea_lead_from_sn ? "" : d.ea_lead;
      openModal("Edit portal fields",
        '<label>EA lead<input type="text" name="ea_lead" value="' + esc(portalLead) + '"' +
        (d.ea_lead_from_sn ? ' placeholder="' + esc(displayName(d.ea_lead)) + ' (from ServiceNow)"' : "") + '></label>' +
        '<label>Next step<input type="text" name="next_step" value="' + esc(d.next_step) + '"></label>' +
        '<label>Next step date<input type="date" name="next_step_date" value="' + esc(d.next_step_date) + '"></label>' +
        '<label>Priority<select name="priority">' + optionsHtml(state.priorities, d.priority) + "</select></label>" +
        '<label>Tags (comma-separated)<input type="text" name="tags" value="' + esc((d.tags || []).join(", ")) + '"></label>',
        "Save changes",
        function (fd, showErr) {
          var patch = {};
          var vLead = String(fd.get("ea_lead") || "");
          var vNext = String(fd.get("next_step") || "");
          var vDate = String(fd.get("next_step_date") || "");
          var vPrio = String(fd.get("priority") || "");
          var vTags = String(fd.get("tags") || "");
          if (vLead !== String(portalLead || "")) patch.ea_lead = vLead;
          if (vNext !== String(d.next_step || "")) patch.next_step = vNext;
          if (vDate !== String(d.next_step_date || "")) patch.next_step_date = vDate;
          if (vPrio !== String(d.priority || "")) patch.priority = vPrio;
          if (vTags !== String((d.tags || []).join(", "))) patch.tags = vTags;
          if (d.version != null) patch.expected_version = d.version;
          if (d.updated_at) patch.expected_updated_at = d.updated_at;
          apiPost("api/demands/" + encodeURIComponent(d.number), patch).then(function () {
            dialog.close();
            notify("Saved changes.");
            loadDetail(d.number);
          }).catch(function (err) { showErr(err.message || "Save failed."); });
        });
      return;
    }
    if (key === "reply" && d) {
      var m = (state.detail.messages || []).find(function (x) { return String(x.id) === arg; });
      if (m) {
        state.replyTo = { id: m.id, author: m.author };
        render();
        var tb = document.getElementById("dm-body");
        if (tb) tb.focus();
      }
      return;
    }
    if (key === "cancel-reply") { state.replyTo = null; render(); return; }
    if (key === "edit-msg") { state.editingId = Number(arg); render(); return; }
    if (key === "cancel-edit") { state.editingId = null; render(); return; }
    if (key === "mention") {
      var box = document.getElementById("dm-body");
      var cn = (triggerEl && triggerEl.getAttribute("data-cn")) || arg;
      var dn = displayName(cn);
      if (box && cn) {
        box.focus();
        var curTxt = box.textContent || "";
        var prefix = curTxt && !/\s$/.test(curTxt) ? " " : "";
        var chip = document.createElement("span");
        chip.className = "dm-mention-handle";
        chip.setAttribute("contenteditable", "false");
        chip.setAttribute("data-cn", cn);
        chip.textContent = "@" + dn;
        var sel = window.getSelection();
        if (sel && (triggerEl.mentionRange || (sel.rangeCount && box.contains(sel.anchorNode)))) {
          var range = triggerEl.mentionRange || sel.getRangeAt(0);
          if (triggerEl.mentionRange) prefix = "";
          range.deleteContents();
          if (prefix) range.insertNode(document.createTextNode(prefix));
          range.collapse(false);
          range.insertNode(chip);
          var sp = document.createTextNode(" ");
          chip.parentNode.insertBefore(sp, chip.nextSibling);
          range.setStartAfter(sp);
          range.collapse(true);
          sel.removeAllRanges();
          sel.addRange(range);
        } else {
          if (prefix) box.appendChild(document.createTextNode(prefix));
          box.appendChild(chip);
          box.appendChild(document.createTextNode(" "));
        }
        updateMentionHint(box);
      }
      return;
    }
    if (key === "page") {
      var page = arg === "Prev" ? state.page - 1 : arg === "Next" ? state.page + 1 : Number(arg);
      if (page !== state.page) updateList(false, page);
      return;
    }
    if (key === "clear-stage") { state.localStage = ""; updateList(); return; }
    if (key === "all-revisions" && d) { loadDetail(d.number, true); return; }
    if (key === "attach") {
      var inp = document.getElementById("dm-attachment");
      if (inp) inp.click();
      return;
    }
    if (key === "read" && d) {
      apiPost("api/demands/" + encodeURIComponent(d.number) + "/read", { up_to_message_id: Number(arg) }).then(function () {
        loadDetail(d.number);
      }).catch(function (err) { notify(err.message || "Could not mark read."); });
      return;
    }
    if (key === "decision" && d) {
      apiPost("api/demands/" + encodeURIComponent(d.number) + "/decisions", { source_message_id: Number(arg) }).then(function () {
        notify("Decision recorded.");
        loadDetail(d.number);
      }).catch(function (err) { notify(err.message || "Could not record decision."); });
      return;
    }
    if (key === "share") {
      var title = state.view === "detail" && d ? (d.number + " / " + d.title) : (state.pageTitle + " " + state.view);
      var shareUrl = location.href;
      openModal("Share to Teams",
        '<label>Copy this reference into a Teams conversation.<textarea readonly name="ref">' + esc(title + "\n" + shareUrl) + "</textarea></label>",
        "Copy for Teams",
        function () {
          var ta = dialog.querySelector("textarea");
          if (ta) {
            ta.select();
            if (navigator.clipboard && navigator.clipboard.writeText) {
              navigator.clipboard.writeText(ta.value).catch(function () { document.execCommand("copy"); });
            } else {
              document.execCommand("copy");
            }
          }
          dialog.close();
          notify("Copied for Teams.");
        });
    }
  }

  document.addEventListener("keydown", function (ev) {
    if (state.view === "detail" || dialog && dialog.open) return;
    if (ev.key === "/" && !ev.ctrlKey && !ev.metaKey && !ev.altKey && !ev.target.closest("input,textarea,select,[contenteditable]")) {
      var search = app.querySelector("#dm-q");
      if (search) { ev.preventDefault(); search.focus(); }
    }
    if (ev.key === "Escape") {
      var button = closeMenu();
      if (button) button.focus();
    }
    if (ev.key === "Enter" && ev.target.closest(".dm-menu")) {
      if (ev.target.dataset.field) { ev.preventDefault(); ev.target.click(); }
      if (ev.target.classList.contains("dm-find")) {
        var first = ev.target.parentElement.querySelector(".dm-option:not([hidden]) input");
        if (first) first.click();
      }
    }
  });

  ["focusin", "pointerdown"].forEach(function (event) {
    document.addEventListener(event, function (ev) {
      if (!ev.target.closest(".dm-picker:has(.dm-menu:not([hidden]))")) closeMenu();
    });
  });
  app.addEventListener("change", function (ev) {
    var input = ev.target, key = input.dataset.field;
    if (input.id === "dm-size") {
      state.pageSize = Number(input.value);
      try { localStorage.setItem(sizeKey, input.value); } catch (e) { /* URL still works */ }
      updateList(false, 1);
      return;
    }
    if (!key) return;
    var picks = state.picks[key];
    if (input.checked) {
      picks.push(input.value);
      if (key === "sn_state" && isClosedStage(input.value)) state.open = false;
    } else picks.splice(picks.indexOf(input.value), 1);
    updateList();
  });

  app.addEventListener("mousedown", function (ev) {
    if (ev.target.closest(".dm-formatbar button")) ev.preventDefault();
  });

  app.addEventListener("keydown", function (ev) {
    // 1.172.0: Alt+F inside the composer = Formalize with ACT (elsewhere the browser keeps Alt+F)
    if (window.askActStream && ev.altKey && !ev.ctrlKey && !ev.metaKey && !ev.shiftKey && (ev.code === "KeyF" || String(ev.key).toLowerCase() === "f") &&
        ev.target && ev.target.closest && ev.target.closest("#dm-compose")) {
      ev.preventDefault();
      runFormalize();
      return;
    }
    if (!ev.target || ev.target.id !== "dm-body" || !(ev.ctrlKey || ev.metaKey)) return;
    var kPart = (ev.code && ev.code.indexOf("Digit") === 0) ? ev.code.slice(-1) : String(ev.key || "").toUpperCase();
    var combo = "Ctrl+" + (ev.altKey ? "Alt+" : "") + (ev.shiftKey ? "Shift+" : "") + kPart;
    for (var i = 0; i < FORMATS.length; i++) {
      if (FORMATS[i][3] === combo) {
        ev.preventDefault();
        applyFormat(FORMATS[i][0]);
        return;
      }
    }
  });

  app.addEventListener("toggle", function (ev) {
    if (ev.target && ev.target.classList && ev.target.classList.contains("dm-tap")) {
      state.tapOpen = !!ev.target.open;
    }
  }, true);

  app.addEventListener("click", function (ev) {
    var nav = ev.target.closest("a[data-nav]");
    if (nav && !ev.metaKey && !ev.ctrlKey && !ev.shiftKey) {
      ev.preventDefault();
      navigate(nav.getAttribute("data-nav"), nav.getAttribute("data-id") || "");
      return;
    }
    var srcLink = ev.target.closest("[data-source]");
    if (srcLink) {
      state.allMessages = true;
      render();
      return;
    }
    var b = ev.target.closest("[data-act]");
    if (b) {
      ev.preventDefault();
      handleAction(b.getAttribute("data-act"), b);
    }
  });

  app.addEventListener("input", function (ev) {
    if (ev.target.id === "dm-q") {
      state.q = ev.target.value;
      ev.target.nextElementSibling.hidden = !state.q;
      updateList(true);
    }
    if (ev.target.classList.contains("dm-find")) narrowMenu(ev.target);
    if (ev.target && ev.target.id === "dm-body") {
      updateMentionHint(ev.target);
    }
  });

  if (dialog) {
    dialog.classList.add("dlg");
    dialog.addEventListener("close", function () {
      dialog.classList.remove("dm-wide");
      if (PUB) {
        clearTimeout(PUB.timer);
        if (PUB.starting && state.view === "detail") loadDetail(state.demandId);
        PUB = null;
      }
    });
    dialog.addEventListener("input", function (ev) {
      if (ev.target && ev.target.id === "dm-pub-note" && PUB) { PUB.edited = true; document.getElementById("dm-pub-edited").hidden = false; }
      if (document.getElementById("dm-pub-form")) publishSummary();
    });
    dialog.addEventListener("change", function (ev) {
      var t = ev.target;
      if (t && t.getAttribute && t.getAttribute("data-label-preview")) {
        var pv = document.getElementById("dm-lbl-preview");
        if (pv) pv.innerHTML = labelPreviewHtml(t.files && t.files[0] ? t.files[0].name : "");
        return;
      }
      if (document.getElementById("dm-pub-form") && PUB) {
        if ((t.name === "dec" || t.name === "disc") && !PUB.edited) {
          var pk = publishPicks();
          document.getElementById("dm-pub-note").value = buildWorkNote(PUB.doc, pk.decPicks, pk.disc);
        }
        publishSummary();
      }
    });
    dialog.addEventListener("click", function (ev) {
      var b = ev.target.closest("[data-act]");
      if (b) {
        ev.preventDefault();
        handleAction(b.getAttribute("data-act"));
      }
    });
  }

  app.addEventListener("change", function (ev) {
    if (ev.target && ev.target.id === "dm-attachment") {
      var nameEl = document.getElementById("dm-att-name");
      var optsEl = document.getElementById("dm-attach-opts");
      var hasFile = !!(ev.target.files && ev.target.files[0]);
      if (nameEl) nameEl.textContent = hasFile ? ev.target.files[0].name : "";
      if (hasFile && nameEl) nameEl.insertAdjacentHTML("beforeend", " · " + labelPreviewHtml(ev.target.files[0].name));
      if (optsEl) optsEl.hidden = !hasFile;
      return;
    }
    if (ev.target && ev.target.name === "dm-tone") { state.fzTone = ev.target.value; return; }
    if (ev.target && ev.target.name === "dm-fzview") { state.fzView = ev.target.value; if (state.fz) { state.fz.view = ev.target.value; fzUpdate(); } return; }
    if (ev.target && ev.target.hasAttribute("data-label-id") && state.detail) {
      var attId = ev.target.getAttribute("data-label-id");
      var newLabel = ev.target.value;
      var num = state.detail.demand.number;
      apiPost("api/demands/" + encodeURIComponent(num) + "/attachments/" + encodeURIComponent(attId) + "/label", { label: newLabel })
        .then(function () {
          notify("Label updated to " + newLabel + ".");
          loadDetail(num);
        }).catch(function (err) {
          notify(err.message || "Could not update label.");
          loadDetail(num);
        });
    }
  });

  app.addEventListener("submit", function (ev) {
    if (ev.target && ev.target.id === "dm-compose" && state.detail) {
      ev.preventDefault();
      var editor = document.getElementById("dm-body");
      var body = editor ? serializeEditor(editor) : "";
      if (!body) return;
      var explicitMentions = editor ? collectEditorMentions(editor) : [];
      var num = state.detail.demand.number;
      var fileInp = document.getElementById("dm-attachment");
      var labelSel = document.getElementById("dm-attach-label");
      var f = fileInp && fileInp.files && fileInp.files[0] ? fileInp.files[0] : null;
      var p = f ? fileToBase64(f).then(function (b64) {
        return {
          filename: f.name,
          content_type: f.type || "application/octet-stream",
          data_b64: b64,
          label: labelSel ? labelSel.value : "Other"
        };
      }) : Promise.resolve(null);
      p.then(function (att) {
        return apiPost("api/demands/" + encodeURIComponent(num) + "/messages", {
          body: body,
          parent_id: state.replyTo ? state.replyTo.id : null,
          attachment: att,
          mentions: explicitMentions
        });
      }).then(function (res) {
        state.replyTo = null;
        state.allMessages = true;
        var hints = (res && res.mention_hints) || [];
        clearFormalize();
        fzUpdate();
        if (editor) editor.replaceChildren();
        notify(hints.length ? ("Message posted (" + hints.join("; ") + ").") : "Message posted.");
        loadDetail(num);
      }).catch(function (err) { notify(err.message || "Could not post message."); });
      return;
    }
    if (ev.target && ev.target.classList.contains("dm-edit-form") && state.detail) {
      ev.preventDefault();
      var mid = ev.target.getAttribute("data-msg-id");
      var txt = (ev.target.body.value || "").trim();
      if (!txt) return;
      var dnum = state.detail.demand.number;
      apiPost("api/demands/" + encodeURIComponent(dnum) + "/messages/" + encodeURIComponent(mid) + "/edit", { body: txt }).then(function () {
        state.editingId = null;
        notify("Message updated.");
        loadDetail(dnum);
      }).catch(function (err) { notify(err.message || "Could not edit message."); });
    }
  });

  function matchingEaZone(target) {
    if (state.stageView !== "servicenow_with_ea_steps" || !state.dragged) return null;
    var zone = target && target.closest ? target.closest(".dm-zone") : null;
    if (!zone) return null;
    var lane = zone.closest(".dm-lane");
    var rec = state.demands.find(function (x) { return x.number === state.dragged; });
    if (!lane || !rec) return null;
    var laneState = String(lane.getAttribute("data-state") || "").trim().toLowerCase();
    var recState = String(rec.sn_state || "").trim().toLowerCase();
    return (laneState && recState && laneState === recState && isActiveEaSn(rec.sn_state)) ? zone : null;
  }

  app.addEventListener("dragstart", function (ev) {
    var card = ev.target.closest('.dm-card[draggable="true"]');
    if (card && state.canWrite && state.stageView !== "servicenow_only") {
      state.dragged = card.getAttribute("data-id") || "";
      ev.dataTransfer.setData("text/plain", state.dragged);
      ev.dataTransfer.effectAllowed = "move";
    }
  });

  app.addEventListener("dragover", function (ev) {
    if (state.dragged) {
      var prev = app.querySelector(".dm-drop");
      if (state.stageView === "both") {
        var lane = ev.target.closest(".dm-lane[data-stage]");
        if (!lane) {
          if (prev) prev.classList.remove("dm-drop");
          return;
        }
        ev.preventDefault();
        if (prev && prev !== lane) prev.classList.remove("dm-drop");
        lane.classList.add("dm-drop");
        return;
      }
      var zone = matchingEaZone(ev.target);
      if (prev && prev !== zone) prev.classList.remove("dm-drop");
      if (zone) {
        ev.preventDefault();
        zone.classList.add("dm-drop");
      }
      return;
    }
    if (state.canWrite && ev.dataTransfer && ev.dataTransfer.types && Array.prototype.indexOf.call(ev.dataTransfer.types, "Files") >= 0) {
      var dz = document.getElementById("dm-dropzone");
      if (dz) {
        ev.preventDefault();
        dz.classList.add("dm-dropzone-active");
      }
    }
  });

  app.addEventListener("dragleave", function (ev) {
    var dz = document.getElementById("dm-dropzone");
    if (dz && ev.target === dz) dz.classList.remove("dm-dropzone-active");
  });

  app.addEventListener("drop", function (ev) {
    if (state.dragged) {
      if (state.stageView === "both") {
        var lane = ev.target.closest(".dm-lane[data-stage]");
        if (lane) {
          ev.preventDefault();
          lane.classList.remove("dm-drop");
          var numBoth = state.dragged;
          state.dragged = "";
          var targetStage = lane.getAttribute("data-stage");
          var recBoth = state.demands.find(function (x) { return x.number === numBoth; });
          var curIdx = recBoth ? Number(recBoth.stage_index) : -1;
          var tgtIdx = state.stages.indexOf(targetStage);
          if (recBoth && curIdx >= 0 && tgtIdx >= 0) {
            if (tgtIdx === curIdx) return;
            if (Math.abs(tgtIdx - curIdx) > 1) {
              openModal(
                "Move from " + recBoth.stage + " to " + targetStage + "?",
                "<p>Move " + esc(recBoth.number) + " from <strong>" + esc(recBoth.stage) + "</strong> to <strong>" + esc(targetStage) + "</strong>?</p>",
                "Move",
                function () { dialog.close(); moveStage(numBoth, targetStage); }
              );
              return;
            }
          }
          moveStage(numBoth, targetStage);
          return;
        }
      } else {
        var zone = matchingEaZone(ev.target);
        if (zone) {
          ev.preventDefault();
          zone.classList.remove("dm-drop");
          var numEa = state.dragged;
          state.dragged = "";
          moveEaStep(numEa, zone.getAttribute("data-step"));
          return;
        }
      }
      state.dragged = "";
      return;
    }
    var dz = document.getElementById("dm-dropzone");
    if (dz) dz.classList.remove("dm-dropzone-active");
    if (state.canWrite && ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files.length) {
      var file = ev.dataTransfer.files[0];
      if (file && /\.docx$/i.test(file.name)) {
        ev.preventDefault();
        openUploadTapModal(file, "");
      }
    }
  });

  app.addEventListener("dragend", function () {
    state.dragged = "";
    var prev = app.querySelector(".dm-drop");
    if (prev) prev.classList.remove("dm-drop");
  });

  window.addEventListener("resize", function () {
    var picker = app.querySelector('.dm-pick[aria-expanded="true"]');
    if (picker) showMenu(picker);
    var exp = app.querySelector(".dm-expanded td");
    if (exp) exp.colSpan = visibleColumns();
  });

  window.addEventListener("popstate", function () {
    closeMenu();
    readRouteFromLocation();
    if (state.view === "detail" && state.demandId) loadDetail(state.demandId);
    else loadList();
  });

  readRouteFromLocation();
  if (state.view === "detail" && state.demandId) loadDetail(state.demandId);
  else loadList();
})();
