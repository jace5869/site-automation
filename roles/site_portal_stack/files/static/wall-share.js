// 1.135.0: Share to Teams - one wall condition as a message and as a picture, for any wall style (the detail card's "Share to Teams…").
// Copy text puts text/plain and text/html on the clipboard (the HTML built from escaped wall data only); Copy picture a PNG alert card
// drawn on a canvas from the condition's data (severity, object, value against its warn / crit limits, its trend when the wall has
// one, source and age, where to check) - never a screen grab; Copy both puts all three on at once; Save picture downloads the PNG when
// the browser keeps pictures off the clipboard. Each says in words what happened. No inline script or style; no HTML from strings in
// the page (the preview is built node by node).
(function () {
  "use strict";
  var SEV = {ok: {w: "OK", c: "#207548", ink: "#ffffff", mark: "✔"}, info: {w: "ADVISORY", c: "#285988", ink: "#ffffff", mark: "i"},
             crit: {w: "CRITICAL", c: "#e0454b", ink: "#ffffff", mark: "✖"}, warn: {w: "WARNING", c: "#e8a92c", ink: "#1a1200", mark: "▲"},
             stale: {w: "NOT CURRENT", c: "#8b95a3", ink: "#111418", mark: "?"}, cleared: {w: "CLEARED", c: "#8b95a3", ink: "#111418", mark: "✔"}};
  function esc(t) {
    return String(t == null ? "" : t).replace(/[&<>"']/g, function (ch) { return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[ch]; });
  }
  function n1(v) { return (Math.round(v * 10) / 10).toString(); }
  // 1.148.4: Berlin-time downtime / unmanage duration formatter shared by every Share to Teams path & wall tooltip/drawer.
  function toEpochMs(v) {
    if (v == null || v === "" || v === false) return null;
    if (typeof v === "number") {
      if (!Number.isFinite(v) || v <= 0) return null;
      var ms = v < 1e11 ? v * 1000 : v;
      if (ms < 31536000000 || ms >= 253370764800000) return null; // ignore SolarWinds sentinel dates (<1971 or >=9999)
      return ms;
    }
    var s = String(v).trim();
    if (!s) return null;
    if (/^\d+(?:\.\d+)?$/.test(s)) return toEpochMs(Number(s));
    var parsed = Date.parse(s);
    if (!Number.isFinite(parsed)) return null;
    return toEpochMs(parsed);
  }
  function fmtCompactDur(sec) {
    if (typeof sec !== "number" || !Number.isFinite(sec) || sec < 0) return "";
    var m = Math.max(0, Math.floor(sec / 60));
    if (m < 60) return m + "m";
    if (m < 1440) {
      var h = Math.floor(m / 60), rm = m % 60;
      return rm ? (h + "h " + rm + "m") : (h + "h");
    }
    var d = Math.floor(m / 1440), rh = Math.floor((m % 1440) / 60);
    return rh ? (d + "d " + rh + "h") : (d + "d");
  }
  function fmtBerlinTime(ts) {
    var ms = toEpochMs(ts);
    if (ms == null) return "";
    try {
      var parts = new Intl.DateTimeFormat("en-GB", {
        timeZone: "Europe/Berlin",
        day: "2-digit", month: "short",
        hour: "2-digit", minute: "2-digit",
        hour12: false, timeZoneName: "short"
      }).formatToParts(new Date(ms));
      var map = {};
      for (var i = 0; i < parts.length; i++) map[parts[i].type] = parts[i].value;
      var hh = map.hour === "24" ? "00" : (map.hour || "00");
      var mm = map.minute || "00";
      var tz = map.timeZoneName || "CET";
      if (tz === "GMT+1" || tz === "UTC+1") tz = "CET";
      else if (tz === "GMT+2" || tz === "UTC+2") tz = "CEST";
      return (map.day || "") + " " + (map.month || "") + " " + hh + ":" + mm + " " + tz;
    } catch (e) {
      return "";
    }
  }
  function nodeDowntime(node, nowTs) {
    if (!node || typeof node !== "object") return "";
    var nowMs = toEpochMs(nowTs);
    if (nowMs == null) nowMs = Date.now();
    var rawSt = String(node.status || node.effStatus || node.state || node.c || node.st || "").trim().toLowerCase();
    var isUnmgd = !!(node.unmanaged === true || node.unmanaged === 1 || rawSt === "unmgd" || rawSt === "unmanaged" || rawSt === "m");
    var isDown = !isUnmgd && (rawSt === "down" || rawSt === "lastdown" || rawSt === "d" || rawSt === "last known down" || (rawSt === "crit" && node.isDown !== false));
    if (isUnmgd) {
      var fromMs = toEpochMs(node.unmanage_from != null ? node.unmanage_from : (node.unmanageFrom != null ? node.unmanageFrom : node.UnManageFrom));
      var untilMs = toEpochMs(node.unmanage_until != null ? node.unmanage_until : (node.unmanageUntil != null ? node.unmanageUntil : node.UnManageUntil));
      var hasFrom = fromMs != null && fromMs <= nowMs + 60000;
      var dur = hasFrom ? fmtCompactDur(Math.max(0, (nowMs - fromMs) / 1000)) : "";
      var sinceStr = hasFrom ? fmtBerlinTime(fromMs) : "";
      if (untilMs != null && untilMs < nowMs) {
        var endedStr = fmtBerlinTime(untilMs);
        if (hasFrom) return "unmanaged " + dur + " (since " + sinceStr + ", unmanage window ended " + endedStr + ")";
        return "unmanaged (unmanage window ended " + endedStr + ")";
      }
      if (untilMs != null) {
        var untilStr = fmtBerlinTime(untilMs);
        if (hasFrom) return "unmanaged " + dur + " (since " + sinceStr + ", until " + untilStr + ")";
        return "unmanaged (until " + untilStr + ")";
      }
      if (hasFrom) return "unmanaged " + dur + " (since " + sinceStr + ", no end set)";
      return "unmanaged (no end set)";
    }
    if (isDown) {
      var explicitInexact = (node.exact === false || node.exact === 0 || node.since_exact === false || node.since_exact === 0);
      var sinceMs = explicitInexact ? null : toEpochMs(node.since != null ? node.since : node.downSinceTs);
      if (sinceMs != null && sinceMs <= nowMs + 60000) {
        var dDur = fmtCompactDur(Math.max(0, (nowMs - sinceMs) / 1000));
        var src = String(node.down_since_src || node.since_src || "").trim();
        if (src === "LastSystemUpTimePollUtc") {
          return "down about " + dDur + " (last answered " + fmtBerlinTime(sinceMs) + ")";
        }
        return "down " + dDur + " (since " + fmtBerlinTime(sinceMs) + ")";
      }
      return "down (start time not known)";
    }
    return "";
  }
  function words(a) {
    if (a.v == null || a.warn == null) return "";
    var u = a.unit === "%" ? "%" : a.unit, d = function (x) { x = Math.round(Math.abs(x) * 10) / 10; return x + (a.unit === "%" ? (x === 1 ? " pt" : " pts") : a.unit); };
    var lim = a.crit == null ? "high " + n1(a.warn) : "warn " + n1(a.warn);
    var over = function (v, lim) { return a.strict ? v > lim : v >= lim; };     // SnapMirror lag: over its limit, as the wall's rule
    if (a.crit != null && over(a.v, a.crit)) return n1(a.v) + u + " · " + d(a.v - a.crit) + " over crit " + n1(a.crit);
    if (over(a.v, a.warn)) return n1(a.v) + u + " · " + d(a.v - a.warn) + " over " + lim + (a.crit != null ? " · crit at " + n1(a.crit) : "");
    return n1(a.v) + u + " · " + d(a.warn - a.v) + " below " + lim;
  }
  function lines(a) {
    var s = SEV[a.sev] || SEV.stale;
    var nodeLines = [];
    if (Array.isArray(a.nodes) && a.nodes.length) {
      for (var i = 0; i < a.nodes.length; i++) {
        var n = a.nodes[i];
        var dt = nodeDowntime(n, a.now);
        if (dt) {
          nodeLines.push(["- " + (n.name || n.obj || "node") + (n.ip ? " (" + n.ip + ")" : "") + ": " + dt, false]);
        }
      }
    }
    var out = [
      ["[" + s.w + "] " + a.area + " - " + a.title, true],
      [(a.sev === "cleared" ? "Was open " + a.since + " to " + a.until + (a.age ? " (" + a.age + ")" : "") + " - cleared, not open now"
        : "Since " + a.since + (a.age ? " (" + a.age + ")" : "")) + (a.site ? " · " + a.site : ""), false],
      a.obj ? ["What: " + a.obj, false] : null,
      a.nodeDowntime ? ["Downtime: " + a.nodeDowntime, false] : null
    ];
    for (var j = 0; j < nodeLines.length; j++) out.push(nodeLines[j]);
    out.push(
      words(a) ? ["Value: " + words(a), false] : null,
      a.sev === "stale" ? [a.lastSeen ? "Last known: last seen " + a.lastSeen + "; not in the latest read and not seen OK since - recovery not observed"
        : "Not current: its source is late or failing - this is the last known state", false] : null,
      ["Source: " + a.src + " · as of " + a.asof + (a.asofAge ? " (" + a.asofAge + ")" : ""), false],
      ["Check: " + a.check, false]
    );
    return out.filter(Boolean);
  }
  function text(a) { return lines(a).map(function (l) { return l[0]; }).join("\n") + "\nWall: " + a.link; }
  function html(a) {
    var s = SEV[a.sev] || SEV.stale, L = lines(a);
    var head = '<b style="color:' + s.c + '">' + esc(s.w) + "</b> · " + esc(a.area) + " - <b>" + esc(a.title) + "</b>";
    return "<p>" + head + L.slice(1).map(function (l) { return "<br>" + esc(l[0]); }).join("") +
      '<br><a href="' + esc(a.link) + '">Open on the wall</a></p>';
  }
  // ---- the picture: 1000 x 520 (drawn at 2x), dark, the severity strip, the value against its limits, the trend when there is one
  function picture(a) {
    var cv = document.createElement("canvas"), W = 1000, H = 520, x = cv.getContext("2d"), s = SEV[a.sev] || SEV.stale;
    var sans = "Figtree, 'Segoe UI', Arial, sans-serif", mono = "'Fira Code', Consolas, monospace";
    cv.width = W * 2; cv.height = H * 2; x.scale(2, 2);
    x.fillStyle = "#15181d"; x.fillRect(0, 0, W, H);
    x.fillStyle = s.c; x.fillRect(0, 0, 14, H);
    x.font = "700 24px " + sans;
    var bw = x.measureText(s.mark + " " + s.w).width + 28;
    x.fillStyle = s.c; x.fillRect(40, 30, bw, 44);
    x.fillStyle = s.ink; x.fillText(s.mark + " " + s.w, 54, 60);
    x.fillStyle = "#9aa3ae"; x.font = "600 16px " + mono; x.textAlign = "right";
    x.fillText(fit(x, (a.site ? a.site + " · " : "") + a.stamp + " " + a.zone, W - 76 - bw), W - 36, 58);
    x.textAlign = "left";
    x.fillStyle = "#f3f5f7"; x.font = "700 36px " + sans; x.fillText(fit(x, a.title, W - 80), 40, 128);
    x.fillStyle = "#c9d0d8"; x.font = "500 21px " + sans;
    x.fillText(fit(x, a.area + (a.sev === "cleared" ? " · open " + a.since + " to " + a.until + " (" + a.age + ") · cleared" : " · since " + a.since + (a.age ? " (" + a.age + ")" : "")), W - 80), 40, 164);
    var top = 204, L = 40, R = W - 40;
    if (a.v != null && a.warn != null) {
      var max = a.max || 100, X = function (v) { return L + (R - L) * Math.max(0, Math.min(max, v)) / max; }, cr = a.crit != null ? a.crit : max;
      x.fillStyle = "#262b33"; x.fillRect(L, top, R - L, 30);
      x.fillStyle = "rgba(232,169,44,.27)"; x.fillRect(X(a.warn), top, X(cr) - X(a.warn), 30);
      if (a.crit != null) { x.fillStyle = "rgba(224,69,75,.33)"; x.fillRect(X(a.crit), top, R - X(a.crit), 30); }
      var grey = a.sev === "stale" || a.sev === "cleared";            // a last-known or cleared value: its whole bar grey
      x.fillStyle = grey ? "#6b7480" : "#aab3bd"; x.fillRect(L, top + 9, X(grey ? a.v : Math.min(a.v, a.warn)) - L, 12);
      if (!grey && a.v > a.warn) { x.fillStyle = "#e8a92c"; x.fillRect(X(a.warn), top + 9, X(Math.min(a.v, cr)) - X(a.warn), 12); }
      if (!grey && a.crit != null && a.v > a.crit) { x.fillStyle = "#e0454b"; x.fillRect(X(a.crit), top + 9, X(a.v) - X(a.crit), 12); }
      x.setLineDash([5, 4]); x.lineWidth = 2;
      x.strokeStyle = "#e8a92c"; x.beginPath(); x.moveTo(X(a.warn), top - 8); x.lineTo(X(a.warn), top + 38); x.stroke();
      if (a.crit != null) { x.strokeStyle = "#e0454b"; x.beginPath(); x.moveTo(X(a.crit), top - 8); x.lineTo(X(a.crit), top + 38); x.stroke(); }
      x.setLineDash([]);
      x.font = "600 15px " + mono; x.fillStyle = "#e8a92c"; x.textAlign = a.warn > max * 0.8 ? "right" : "left";
      x.fillText((a.crit == null ? "high " : "warn ") + n1(a.warn) + a.unit.trim(), X(a.warn) + (x.textAlign === "right" ? -6 : 6), top - 12);
      if (a.crit != null) { x.fillStyle = "#e0454b"; x.textAlign = a.crit > max * 0.8 ? "right" : "left"; x.fillText("crit " + n1(a.crit) + a.unit.trim(), X(a.crit) + (x.textAlign === "right" ? -6 : 6), top + 54); }
      x.textAlign = "left";
      x.fillStyle = "#f3f5f7"; x.font = "700 22px " + sans; x.fillText(fit(x, words(a) + (a.sev === "stale" ? " · not current" : a.sev === "cleared" ? " · when it was open" : ""), W - 80), L, top + 92);
      if (a.series && a.series.length > 1) {
        var vals = a.series.filter(function (v) { return typeof v === "number"; });
        if (vals.length > 1) {
          var gT = top + 116, gH = 100, lo = Math.max(0, Math.min.apply(0, vals.concat([a.warn])) - 5), hi = Math.min(max, Math.max(cr, Math.max.apply(0, vals)) + 3);
          var ys = function (v) { return gT + gH - gH * (Math.max(lo, Math.min(hi, v)) - lo) / ((hi - lo) || 1); };
          x.fillStyle = "rgba(232,169,44,.13)"; x.fillRect(L, ys(cr), R - L, ys(a.warn) - ys(cr));
          if (a.crit != null) { x.fillStyle = "rgba(224,69,75,.2)"; x.fillRect(L, gT, R - L, ys(a.crit) - gT); }
          x.lineWidth = 3;
          for (var i = 1; i < a.series.length; i++) {
            var p = a.series[i - 1], q = a.series[i];
            if (typeof p !== "number" || typeof q !== "number") continue;
            var v = Math.max(p, q);
            x.strokeStyle = grey ? "#6b7480" : a.crit != null && v >= a.crit ? "#e0454b" : v >= a.warn ? "#e8a92c" : "#aab3bd";
            x.beginPath(); x.moveTo(L + (i - 1) * (R - L) / (a.series.length - 1), ys(p)); x.lineTo(L + i * (R - L) / (a.series.length - 1), ys(q)); x.stroke();
          }
          x.fillStyle = "#9aa3ae"; x.font = "500 14px " + mono; x.fillText(a.seriesLab || "trend", L, gT + gH + 18);
        }
      }
    } else {
      // no value with a limit (a host down, a login failed): the state and how long, big, then what it touches
      x.fillStyle = s.c; x.fillRect(L, top - 6, 6, 92);
      x.fillStyle = "#f3f5f7"; x.font = "700 30px " + sans;
      x.fillText(fit(x, a.sev === "cleared" ? "Cleared · open " + a.since + " to " + a.until + " (" + a.age + ")" :
        (a.sev === "stale" ? "Last known · " : s.w.charAt(0) + s.w.slice(1).toLowerCase() + " · ") + (a.since ? "since " + a.since : "") + (a.age ? " · for " + a.age : ""), R - L - 24), L + 22, top + 26);
      x.fillStyle = "#c9d0d8"; x.font = "500 22px " + sans;
      wrap(x, a.obj || "", L + 22, top + 66, R - L - 24, 30, 4);
    }
    x.fillStyle = "#9aa3ae"; x.font = "500 14px " + mono;
    x.fillText(fit(x, "Source " + a.src + " · as of " + a.asof + (a.asofAge ? " (" + a.asofAge + ")" : ""), W - 80), L, H - 52);
    x.fillText(fit(x, "Check: " + a.check, W - 80), L, H - 28);
    return cv;
  }
  function fit(x, t, w) {
    t = String(t || "");
    if (x.measureText(t).width <= w) return t;
    while (t.length > 1 && x.measureText(t + "…").width > w) t = t.slice(0, -1);
    return t + "…";
  }
  function wrap(x, t, X0, Y0, w, lh, max) {
    var ws = String(t).split(" "), line = "", n = 0;
    for (var i = 0; i < ws.length && n < max; i++) {
      var tryL = line ? line + " " + ws[i] : ws[i];
      if (x.measureText(tryL).width > w && line) { x.fillText(line, X0, Y0 + n * lh); n++; line = ws[i]; } else line = tryL;
    }
    if (n < max && line) x.fillText(fit(x, line, w), X0, Y0 + n * lh);
  }

  function el(tag, cls, kids, at) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    for (var k in at || {}) if (at[k] != null) e.setAttribute(k, at[k]);
    (kids || []).forEach(function (c) { if (c != null) e.appendChild(typeof c === "string" ? document.createTextNode(c) : c); });
    return e;
  }
  function open(card, a, onClose) {
    var old = card.querySelector(".share");
    if (old) old.parentNode.removeChild(old);
    var say = el("p", "shd", [""], {role: "status", "aria-live": "polite"});
    var msg = el("div", "msg", lines(a).map(function (l, i) { return el(i ? "div" : "b", "", [l[0]]); }).concat([el("div", "", ["Wall: " + a.link])]));
    var img = el("img", "shi", null, {alt: "The alert card picture: " + a.title});
    // drawn at once (the system font if the bundled one is not loaded yet), drawn again when the fonts are there - Save and Copy
    // always have a picture inside the click
    var CV = picture(a);
    img.src = CV.toDataURL("image/png");
    if (document.fonts && document.fonts.load) {
      Promise.all([document.fonts.load("700 24px Figtree"), document.fonts.load("500 21px Figtree"), document.fonts.load("600 16px 'Fira Code'")])
        .then(function () { CV = picture(a); img.src = CV.toDataURL("image/png"); }, function () { /* the system font stays */ });
    }
    var dataUrl = function () {
      try { return CV.toDataURL("image/png"); } catch (e) { return ""; }
    };
    var blob = function () {
      var u = dataUrl();
      if (!u || u.indexOf("data:image/png;base64,") !== 0) return null;
      try {
        var raw = atob(u.slice(22)), arr = new Uint8Array(raw.length);
        for (var i = 0; i < raw.length; i++) arr[i] = raw.charCodeAt(i);
        return new Blob([arr], {type: "image/png"});
      } catch (e) { return null; }
    };
    var selectMsg = function () {
      try {
        if (window.getSelection && document.createRange) {
          var r = document.createRange();
          r.selectNodeContents(msg);
          var sel = window.getSelection();
          sel.removeAllRanges();
          sel.addRange(r);
        }
      } catch (e) {}
    };
    var whyNo = function (wantPic) {
      if (window.isSecureContext === false) return "Clipboard requires a secure context (HTTPS) — ";
      if (!window.ClipboardItem) return "This browser has no ClipboardItem support — ";
      if (!(navigator.clipboard && navigator.clipboard.write)) return "Clipboard API is unavailable — ";
      if (wantPic && window.ClipboardItem.supports && !window.ClipboardItem.supports("image/png")) return "This browser keeps PNG images off the clipboard — ";
      return "";
    };
    var can = function () {
      return !!(navigator.clipboard && navigator.clipboard.write && window.ClipboardItem && window.isSecureContext !== false
        && (!window.ClipboardItem.supports || window.ClipboardItem.supports("text/html")));
    };
    var canPic = function () {
      return !!(navigator.clipboard && navigator.clipboard.write && window.ClipboardItem && window.isSecureContext !== false
        && (!window.ClipboardItem.supports || window.ClipboardItem.supports("image/png")));
    };
    var blocked = function (e) { return e && (e.name === "NotAllowedError" || e.name === "SecurityError"); };
    var execPlain = function (t) {
      try {
        var ta = document.createElement("textarea");
        ta.value = t; ta.setAttribute("readonly", ""); ta.style.position = "fixed"; ta.style.opacity = "0";
        document.body.appendChild(ta); ta.select();
        var ok = typeof document.execCommand === "function" && document.execCommand("copy");
        document.body.removeChild(ta);
        return ok;
      } catch (e) { return false; }
    };
    var fname = String(a.area || "wall").toLowerCase().replace(/[^a-z0-9]+/g, "-") + "-" + String(a.stamp || "").replace(/[^0-9]/g, "") + ".png";
    var fbBar = el("div", "copy-bar", null, {role: "status", "aria-live": "polite", hidden: "hidden"});
    fbBar.appendChild(el("span", "sg", null, {"aria-hidden": "true"}));
    fbBar.appendChild(el("span", "st", null));
    var pc = window.SAPortalCopy;
    var shareBtn;
    var runStandaloneShare = function (btn, finish) {
      var pt = text(a), u = dataUrl(), bl = blob();
      var rich = html(a) + (u ? '<p><img width="680" style="max-width:100%;height:auto" alt="Alert card" src="' + u + '"></p>' : "");
      var setFb = function (st, lab, m) {
        ["st-info", "st-good", "st-warn", "st-bad", "done"].forEach(function (k) { btn.classList.remove(k); });
        if (st) btn.classList.add("st-" + st);
        if (st === "good") btn.classList.add("done");
        var sp = btn.querySelector(".t");
        if (sp) sp.textContent = lab; else btn.textContent = lab;
        say.textContent = m || "";
      };
      var showManual = function (state, m, openText) {
        var nx = say.nextElementSibling;
        if (nx && nx.classList && nx.classList.contains("copy-fb")) nx.parentNode.removeChild(nx);
        var box = el("div", "copy-fb" + (state === "warn" ? " is-warn" : state === "bad" ? " is-bad" : ""), null, {role: "region", "aria-label": "Manual copy and save options"});
        box.appendChild(el("p", "copy-fb-msg", [m]));
        var acts = el("div", "copy-fb-acts");
        if (u) {
          var sv = el("button", "btn sm pri", ["Save picture"], {type: "button"});
          sv.addEventListener("click", function () {
            try {
              var l = document.createElement("a"); l.download = fname; l.href = u;
              document.body.appendChild(l); l.click(); document.body.removeChild(l);
            } catch (e) {}
          });
          acts.appendChild(sv);
        }
        var area = el("textarea", "copy-fb-text", null, {readonly: "", "aria-label": "Copyable plain text"});
        area.value = pt; area.hidden = !openText;
        var selB = el("button", "btn sm", ["Select text"], {type: "button"});
        selB.addEventListener("click", function () { area.hidden = false; area.focus(); area.select(); });
        acts.appendChild(selB);
        var disB = el("button", "btn sm", ["Dismiss"], {type: "button"});
        disB.addEventListener("click", function () { if (box.parentNode) box.parentNode.removeChild(box); });
        acts.appendChild(disB);
        box.appendChild(acts); box.appendChild(area);
        say.parentNode.insertBefore(box, say.nextSibling);
      };
      if (!can() || !bl) {
        var w = !bl ? "Picture could not be drawn here. " : whyNo(true);
        setFb("info", "Copying\u2026", "Writing text\u2026");
        if (navigator.clipboard && navigator.clipboard.writeText && window.isSecureContext !== false) {
          return navigator.clipboard.writeText(pt).then(
            function () { var m = "Plain text copied. " + w + (u ? "Use Save picture below for the picture card." : ""); showManual("warn", m, false); setFb("warn", "Text only", m); finish(); },
            function (e) { selectMsg(); var m = w + (blocked(e) ? "Clipboard permission denied. " : "Clipboard copy failed. ") + "Use " + (u ? "Save picture and " : "") + "Select text below."; showManual("bad", m, true); setFb("bad", "Copy failed", m); finish(); }
          );
        }
        if (execPlain(pt)) {
          var wm = "Plain text copied. " + w + (u ? "Use Save picture below for the picture card." : "");
          showManual("warn", wm, false); setFb("warn", "Text only", wm); finish(); return Promise.resolve();
        }
        selectMsg();
        var bm = w + "Use " + (u ? "Save picture and " : "") + "Select text below.";
        showManual("bad", bm, true); setFb("bad", "Copy failed", bm); finish(); return Promise.resolve();
      }
      var items = {
        "text/html": Promise.resolve(new Blob([rich], {type: "text/html"})),
        "text/plain": Promise.resolve(new Blob([pt], {type: "text/plain"}))
      };
      if (canPic() && bl) items["image/png"] = Promise.resolve(bl);
      var wp;
      try { wp = navigator.clipboard.write([new ClipboardItem(items)]); }
      catch (e) { wp = Promise.reject(e); }
      setFb("info", "Copying\u2026", "Writing picture card and text\u2026");
      return wp.then(
        function () {
          showManual("good", "Copied picture card and text. Press Ctrl+V in Teams. If Teams pastes only one, use Save picture or Select text below.", false);
          setFb("good", "Copied", "Copied picture card and text. Press Ctrl+V in Teams.");
          finish();
        },
        function (e) {
          selectMsg();
          var rsn = blocked(e) ? "Clipboard access denied by the browser. Allow clipboard access and retry." : ((e && e.message) ? String(e.message) : "Clipboard write failed.");
          var m = rsn + " Use " + (u ? "Save picture and " : "") + "Select text below.";
          showManual("bad", m, true); setFb("bad", "Copy failed", m); finish();
        }
      );
    };
    if (pc && (pc.createShareControl || pc.createSplitControl) && pc.shareToTeams) {
      shareBtn = (pc.createShareControl || pc.createSplitControl)({
        cls: "pri", scope: "wall-share",
        title: "Share picture card and text to Teams",
        onShare: function (btn, finish) {
          return pc.shareToTeams({
            plain: text(a), html: html(a), canvas: CV, width: 680,
            alt: "Alert card", filename: fname, button: btn, focusEl: btn, bar: fbBar, onDone: finish
          });
        }
      });
    } else {
      shareBtn = el("button", "share-teams pri", [el("span", "t", ["Share to Teams"])], {type: "button", title: "Share picture card and text to Teams"});
      shareBtn.addEventListener("click", function (ev) {
        ev.preventDefault(); ev.stopPropagation();
        var done = false;
        var finish = function () { done = true; shareBtn.disabled = false; };
        runStandaloneShare(shareBtn, finish);
        if (!done) shareBtn.disabled = true;
      });
    }
    var close = el("button", "", ["Close"], {type: "button", title: "Back to the detail card (drawn again from the latest read)"});
    close.addEventListener("click", function () { if (panel.parentNode) panel.parentNode.removeChild(panel); if (onClose) onClose(); });
    var panel = el("section", "share", [
      el("h3", "", ["Share to Teams", el("small", "", [" " + a.title + " · " + a.area])]),
      el("div", "shg", [
        el("div", "", [el("p", "lab", ["Message - pastes formatted"]), msg, el("div", "btns", [shareBtn, close]), fbBar, say,
          el("p", "hint", ["Click Share to Teams, then press Ctrl+V in Teams."])]),
        el("div", "", [el("p", "lab", ["Picture - drawn from the wall's data, not a screen grab"]), img])])
    ], {"aria-label": "Share to Teams"});
    card.appendChild(panel);
    panel.scrollIntoView({block: "nearest"});
    shareBtn.focus();
    return panel;
  }
  window.SAWallShare = {
    open: open, text: text, html: html, esc: esc, words: words,
    toEpochMs: toEpochMs, fmtCompactDur: fmtCompactDur, fmtBerlinTime: fmtBerlinTime, nodeDowntime: nodeDowntime
  };
})();
