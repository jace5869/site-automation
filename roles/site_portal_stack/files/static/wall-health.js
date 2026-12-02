/* 1.138.0: Network & AD health area of the ops wall (/portal/wall?area=health) + 1920 Board mode.
   Matches mock/health-wall.html in all 10 portal looks, light & dark, 800 / 1280 / 1920 px.
   Live data only from /portal/api/wall/health; missing/stale feeds always grey 'not read', never green.
   Strict CSP: pure DOM/SVG creation only (no HTML string injection or inline style attributes). */
(function () {
  "use strict";
  var SVG_NS = "http://www.w3.org/2000/svg";
  var ICON = "M3 12h4l2.5-6 5 12 2.5-6H21";
  var ST = {
    data: null, etag: "", paused: false, board: false,
    viewMode: "net", bucket: "all", query: "", trend: "rtt",
    spotIdx: 0, spotPaused: false, spotTick: 0,
    pollLeft: 60, flipIdx: 0, timer: null, stage: null, api: null,
    src: "/portal/api/wall/health", loading: false, failMsg: "", drawer: null,
    receivedAt: 0, lastSig: "",
    sel: Object.create(null), lastSelKey: "",
    adRegion: "all", adShowLag: true, adIssuesOnly: false, adSelCell: null,
    adOpenPairs: Object.create(null)
  };

  function h(tag, cls, kids, attrs) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (attrs) Object.keys(attrs).forEach(function (k) { if (attrs[k] !== null && attrs[k] !== undefined) e.setAttribute(k, String(attrs[k])); });
    (kids || []).forEach(function (c) {
      if (c === null || c === undefined || c === false) return;
      e.appendChild(typeof c === "string" || typeof c === "number" ? document.createTextNode(String(c)) : c);
    });
    return e;
  }
  function sv(tag, attrs, kids) {
    var e = document.createElementNS(SVG_NS, tag);
    if (attrs) Object.keys(attrs).forEach(function (k) { e.setAttribute(k, String(attrs[k])); });
    (kids || []).forEach(function (c) { if (c) e.appendChild(typeof c === "string" ? document.createTextNode(c) : c); });
    return e;
  }
  function clear(el) { while (el && el.firstChild) el.removeChild(el.firstChild); }

  function fmtAge(sec) {
    if (sec === null || sec === undefined || isNaN(sec)) return "not read";
    sec = Math.max(0, Math.floor(sec));
    if (sec < 60) return sec + "s ago";
    if (sec < 3600) return Math.floor(sec / 60) + "m ago";
    if (sec < 86400) return Math.floor(sec / 3600) + "h " + Math.floor((sec % 3600) / 60) + "m ago";
    return Math.floor(sec / 86400) + "d ago";
  }
  function fmtDur(start, now) {
    if (!start) return "—";
    var s = Math.max(0, Math.floor((now || Date.now() / 1000) - start));
    if (s < 60) return s + "s";
    if (s < 3600) return Math.floor(s / 60) + "m";
    return Math.floor(s / 3600) + "h " + Math.floor((s % 3600) / 60) + "m";
  }
  function fmtTime(ts) {
    if (!ts) return "not read";
    try { return new Date(ts * 1000).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit", second: "2-digit"}); }
    catch (e) { return String(Math.round(ts)); }
  }
  function sevWord(s) { return s === "crit" ? "CRITICAL" : s === "warn" ? "WARNING" : s === "ok" ? "OK" : "NOT CURRENT"; }
  function bucketTitle(b) { return b === "down" ? "Down / unreachable" : b === "full" ? "Full / near capacity" : "Sustained errors"; }

  function copyText(txt, msgEl) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(txt).then(function () {
        if (msgEl) msgEl.textContent = "Copied to clipboard - press Ctrl+V in Teams.";
      }, function () {
        if (msgEl) msgEl.textContent = "Clipboard blocked by browser - select and copy manually.";
      });
    } else if (msgEl) {
      msgEl.textContent = "Clipboard API unavailable in this browser.";
    }
  }

  function wallFresh() { return (typeof window !== "undefined" && window.SAWallFresh) || null; }
  function healthNowMs(doc) {
    if (ST.api && typeof ST.api.NOW === "function") return ST.api.NOW();
    if (doc && doc.now) {
      var elapsed = ST.receivedAt ? Math.max(0, Date.now() - ST.receivedAt) : 0;
      return doc.now * 1000 + elapsed;
    }
    return Date.now();
  }
  function healthFrozen() {
    return !!(ST.api && typeof ST.api.frozen === "function" && ST.api.frozen());
  }
  function evalHealthDoc(doc) {
    var wf = wallFresh();
    var isAd = ST.viewMode === "ad";
    if (!wf) {
      var allF = (doc && doc.feeds) || [];
      var vF = allF.filter(function (f) { return isAd ? f.id === "adjob" : f.id !== "adjob"; });
      return {
        banState: "stale", conds: [], curConds: [], viewCrit: 0, viewWarn: 0,
        viewCut: false, viewCached: false, nodesStale: true, coreFreshOk: false, coreWholeOk: false,
        viewFeeds: vF, coreFeeds: vF.filter(function (f) { return !f.optional; }), feedFreshById: {}
      };
    }
    return wf.evaluateHealthBanner(doc, healthNowMs(doc), {
      isAd: isAd,
      failMsg: ST.failMsg,
      frozen: healthFrozen()
    });
  }
  function healthFreshSig(doc) {
    if (!doc) return "";
    var ev = evalHealthDoc(doc);
    var parts = [ev.banState, ev.viewCrit, ev.viewWarn, ev.viewCut ? 1 : 0, ev.coreWholeOk ? 1 : 0];
    (ev.viewFeeds || []).forEach(function (f) { parts.push(f.id + ":" + (ev.feedFreshById[f.id] || "not_read")); });
    return parts.join("|");
  }

  function fetchHealth(force) {
    if (ST.loading) return;
    // 1.138.0: exit invalidates this request, including across a quick re-entry.
    var request = {};
    ST.loading = request;
    var etag = "";
    var url = ST.src + (force ? "?poll=now" : "");
    var hd = {Accept: "application/json"};
    if (ST.etag && !force) hd["If-None-Match"] = ST.etag;
    fetch(url, {headers: hd, credentials: "same-origin", cache: "no-store"}).then(function (res) {
      if (res.status === 304) return null;
      if (!res.ok) throw new Error("HTTP " + res.status);
      etag = (res.headers && res.headers.get && res.headers.get("ETag")) || "";
      return res.json();
    }).then(function (doc) {
      if (ST.loading !== request) return;
      ST.loading = false;
      ST.failMsg = "";
      if (doc) {
        ST.etag = etag;
        ST.data = doc;
        ST.receivedAt = Date.now();
        ST.pollLeft = Math.max(15, Number(doc.poll) || 60);
      }
      draw();
    }).catch(function (err) {
      if (ST.loading !== request) return;
      ST.loading = false;
      ST.data = null;
      ST.etag = "";
      ST.receivedAt = 0;
      ST.failMsg = "Health wall feed unreachable: " + (err && err.message ? err.message : "network error");
      draw();
    });
  }

  function ensureTimer() {
    if (ST.timer) return;
    ST.timer = setInterval(function () {
      if (!ST.stage || !document.body.contains(ST.stage)) return;
      if (ST.data && !healthFrozen()) {
        var sig = healthFreshSig(ST.data);
        if (sig && sig !== ST.lastSig) { draw(); return; }
      }
      if (!ST.paused) {
        ST.pollLeft--;
        if (ST.pollLeft <= 0) {
          ST.pollLeft = Math.max(15, Number(ST.data && ST.data.poll) || 60);
          fetchHealth(false);
        }
        var cd = ST.stage.querySelector(".wh-cd");
        if (cd) cd.textContent = "Next poll in " + Math.max(0, ST.pollLeft) + "s";
      }
      // Spotlight dwell (10s) + Metro-Atlas / Metro subtle live motion
      if (!ST.spotPaused && ST.data && (ST.data.conds || []).length > 1) {
        ST.spotTick++;
        if (ST.spotTick >= 10) {
          ST.spotTick = 0;
          ST.spotIdx = (ST.spotIdx + 1) % ST.data.conds.length;
          ST.flipIdx = (ST.flipIdx + 1) % 4;
          draw();
        } else {
          var bar = ST.stage.querySelector(".wh-spot .dwell i");
          if (bar) bar.style.width = (ST.spotTick * 10) + "%";
        }
      }
    }, 1000);
  }

  function sparkSvg(vals, state) {
    var pts = (vals || []).filter(function (v) { return typeof v === "number" && isFinite(v); });
    var w = 180, hh = 30;
    var s = sv("svg", {class: "wh-kpi-svg spk", viewBox: "0 0 " + w + " " + hh, preserveAspectRatio: "none", "aria-hidden": "true"});
    if (pts.length < 2) {
      s.appendChild(sv("line", {x1: 0, y1: hh / 2, x2: w, y2: hh / 2, stroke: "var(--edge)", "stroke-dasharray": "4 4", "stroke-width": 1.2}));
      return s;
    }
    var mn = Math.min.apply(null, pts), mx = Math.max.apply(null, pts);
    if (mx === mn) { mx = mn + 1; }
    var d = pts.map(function (v, i) {
      var x = (i / (pts.length - 1)) * w;
      var y = hh - 3 - ((v - mn) / (mx - mn)) * (hh - 6);
      return (i === 0 ? "M" : "L") + x.toFixed(1) + " " + y.toFixed(1);
    }).join(" ");
    var col = state === "crit" ? "var(--critical)" : state === "warn" ? "var(--warning)" : state === "ok" ? "var(--ok)" : "var(--unknown)";
    s.appendChild(sv("path", {d: d, fill: "none", stroke: col, "stroke-width": 1.8, "stroke-linejoin": "round", "stroke-linecap": "round"}));
    return s;
  }

  var AD_MAP_W = 890, AD_MAP_H = 300, AD_MAX_LAT = 82;
  function fmtAdLag(m) {
    if (m === null || m === undefined || isNaN(m)) return "—";
    if (m >= 60) return (m / 60).toFixed(1) + "h";
    return Math.round(m) + "m";
  }
  function adSevIcon(st) {
    return st === "crit" ? "×" : st === "warn" ? "!" : st === "ok" ? "✓" : "?";
  }
  function effAdSt(st, adStale) {
    var wf = wallFresh();
    if (wf && typeof wf.evaluateMembers === "function") {
      var raw = wf.normStatus(st);
      var ev = wf.evaluateMembers([{name: "ad", status: raw}], Date.now(), {boardStale: !!adStale});
      if (ev.status === "down") return "crit";
      if (ev.status === "warn") return "warn";
      if (ev.status === "up") return "ok";
      if (adStale && ev.lastDown) return "crit";
      if (adStale && raw === "warn") return "warn";
      return "stale";
    }
    if (adStale) return (st === "ok" || !st) ? "stale" : st;
    return st || "stale";
  }
  function adRegionOf(lat, lon) {
    if (lon <= -25) return "conus";
    if (lat >= 34 && lon > -25 && lon <= 50) return "europe";
    if (lon > 50 && lat >= 10) return "pacific";
    return "afr";
  }
  function adLatY(lat) {
    var cl = Math.max(-AD_MAX_LAT, Math.min(AD_MAX_LAT, lat)) * Math.PI / 180;
    return (1 - Math.log(Math.tan(cl) + 1 / Math.cos(cl)) / Math.PI) / 2;
  }
  function adLonX(lon) { return (lon + 180) / 360; }
  function fitAdProj(pts) {
    if (!pts.length) pts = [{lat: 20, lon: -120}, {lat: 55, lon: 140}];
    var lats = pts.map(function (p) { return p.lat; }), lons = pts.map(function (p) { return p.lon; });
    var minLat = Math.min.apply(null, lats), maxLat = Math.max.apply(null, lats);
    var minLon = Math.min.apply(null, lons), maxLon = Math.max.apply(null, lons);
    var padLat = Math.max(8, (maxLat - minLat) * 0.30);
    var padLon = Math.max(14, (maxLon - minLon) * 0.25);
    var la1 = Math.max(-AD_MAX_LAT, minLat - padLat), la2 = Math.min(AD_MAX_LAT, maxLat + padLat);
    var lo1 = Math.max(-180, minLon - padLon), lo2 = Math.min(180, maxLon + padLon);
    var cx = (lo1 + lo2) / 2;
    var cy = (adLatY(la1) + adLatY(la2)) / 2;
    var spanX = Math.max(0.04, (lo2 - lo1) / 360);
    var spanY = Math.max(0.04, Math.abs(adLatY(la1) - adLatY(la2)));
    var base = Math.min(AD_MAP_W, AD_MAP_H * 1.9);
    var zoom = Math.max(0.95, Math.min(9.0, Math.min((AD_MAP_W * 0.84) / (spanX * base), (AD_MAP_H * 0.78) / (spanY * base))));
    return {cx: cx, cy: cy, sc: base * zoom};
  }
  function toAdScreen(proj, lat, lon) {
    var wx = adLonX(lon), wy = adLatY(lat), cx = adLonX(proj.cx);
    var dx = wx - cx;
    if (dx > 0.5) dx -= 1;
    if (dx < -0.5) dx += 1;
    return [AD_MAP_W / 2 + dx * proj.sc, AD_MAP_H / 2 + (wy - proj.cy) * proj.sc];
  }
  function adCellCmp(sp, a, b, adStale) {
    var rank = {crit: 3, warn: 2, unknown: 1, stale: 1, ok: 0};
    var pa = sp[a], pb = sp[b];
    var ea = effAdSt(pa && pa.status, adStale), eb = effAdSt(pb && pb.status, adStale);
    return ((rank[eb] || 0) - (rank[ea] || 0))
      || ((rank[pb && pb.status] || 0) - (rank[pa && pa.status] || 0))
      || ((Number(pb && pb.failures) || 0) - (Number(pa && pa.failures) || 0))
      || ((pb && pb.max_lag_min != null ? pb.max_lag_min : -1) - (pa && pa.max_lag_min != null ? pa.max_lag_min : -1));
  }
  function defaultAdCell(ad, adStale) {
    var sp = (ad && ad.site_pairs) || {};
    var keys = Object.keys(sp);
    if (!keys.length) return null;
    keys.sort(function (a, b) { return adCellCmp(sp, a, b, adStale); });
    return keys[0];
  }
  function pickSiteCell(ad, siteCode, adStale) {
    var sp = (ad && ad.site_pairs) || {};
    var keys = Object.keys(sp).filter(function (k) {
      return k.indexOf(siteCode + ">") === 0 || k.indexOf(">" + siteCode) > 0;
    });
    if (!keys.length) return null;
    keys.sort(function (a, b) { return adCellCmp(sp, a, b, adStale); });
    return keys[0];
  }
  function pickAdCorridorCell(ad, ca, cb, adStale) {
    var sp = (ad && ad.site_pairs) || {};
    var cands = [ca + ">" + cb, cb + ">" + ca].filter(function (k) { return !!sp[k]; });
    if (!cands.length) return null;
    cands.sort(function (a, b) { return adCellCmp(sp, a, b, adStale); });
    return cands[0];
  }

  function buildAdMapCard(doc, ad, adStale) {
    var sites = ad.sites || [];
    var placed = sites.filter(function (s) { return s.placed && s.lat !== null && s.lon !== null; });
    var unplaced = sites.filter(function (s) { return !s.placed || s.lat === null || s.lon === null; });
    var corridors = ad.corridors || [];
    var mappedLinks = corridors.filter(function (c) { return c.both_placed; });
    var regCounts = {conus: 0, europe: 0, pacific: 0, afr: 0};
    placed.forEach(function (s) { regCounts[adRegionOf(s.lat, s.lon)]++; });
    var regOpts = [["all", "All World"]];
    [["conus", "CONUS"], ["europe", "Europe"], ["pacific", "Pacific"], ["afr", "Africa/ME"]].forEach(function (r) {
      if (regCounts[r[0]]) regOpts.push(r);
    });
    if (!regOpts.some(function (r) { return r[0] === ST.adRegion; })) ST.adRegion = "all";

    var regSeg = h("div", "wh-seg", [], {role: "group", "aria-label": "Map region"});
    regOpts.forEach(function (r) {
      var rb = h("button", "", [r[1]], {type: "button", "aria-pressed": ST.adRegion === r[0] ? "true" : "false"});
      rb.addEventListener("click", function () { ST.adRegion = r[0]; draw(); });
      regSeg.appendChild(rb);
    });

    var lagCb = h("input", "", [], {type: "checkbox", "aria-label": "Show lag labels"});
    lagCb.checked = !!ST.adShowLag;
    lagCb.addEventListener("change", function () { ST.adShowLag = !!lagCb.checked; draw(); });
    var issCb = h("input", "", [], {type: "checkbox", "aria-label": "Show replication issues only"});
    issCb.checked = !!ST.adIssuesOnly;
    issCb.addEventListener("change", function () { ST.adIssuesOnly = !!issCb.checked; draw(); });

    var card = h("section", "wh-card ad-map-card");
    card.appendChild(h("div", "wh-ch", [
      h("h2", "", ["AD site & replication map"]),
      h("span", "cnt", [placed.length + " mapped sites · " + mappedLinks.length + " links · " + unplaced.length + " unplaced"]),
      h("div", "r", [
        regSeg,
        h("label", "ad-chk", [lagCb, h("span", "", ["Lag labels"])]),
        h("label", "ad-chk", [issCb, h("span", "", ["Issues only"])])
      ])
    ]));

    var frame = h("div", "ad-map-frame");
    var svg = sv("svg", {class: "ad-map-svg", viewBox: "0 0 " + AD_MAP_W + " " + AD_MAP_H, role: "img", "aria-label": "AD Site and Replication Topology Map"});
    var regPts = ST.adRegion === "all" ? placed : placed.filter(function (s) { return adRegionOf(s.lat, s.lon) === ST.adRegion; });
    var proj = fitAdProj(regPts.length ? regPts : placed);

    var gratG = sv("g", {class: "ad-grat-layer"});
    for (var lon = -150; lon <= 150; lon += 30) {
      var gp1 = toAdScreen(proj, AD_MAX_LAT, lon), gp2 = toAdScreen(proj, -AD_MAX_LAT, lon);
      if (gp1[0] >= -20 && gp1[0] <= AD_MAP_W + 20) {
        gratG.appendChild(sv("line", {class: "ad-grat", x1: gp1[0].toFixed(1), y1: 0, x2: gp2[0].toFixed(1), y2: AD_MAP_H}));
      }
    }
    for (var lat = -60; lat <= 75; lat += 15) {
      var gp = toAdScreen(proj, lat, 0);
      if (gp[1] >= -10 && gp[1] <= AD_MAP_H + 10) {
        gratG.appendChild(sv("line", {class: "ad-grat", x1: 0, y1: gp[1].toFixed(1), x2: AD_MAP_W, y2: gp[1].toFixed(1)}));
      }
    }
    svg.appendChild(gratG);

    var land = (typeof window !== "undefined" && window.WALL_LAND) || [];
    var dParts = [];
    for (var i = 0; i < land.length; i++) {
      var ring = land[i];
      if (!ring || ring.length < 4) continue;
      var seg = "", prevX = null;
      for (var j = 0; j < ring.length; j += 2) {
        var pt = toAdScreen(proj, ring[j + 1], ring[j]);
        var cmd = (j === 0 || (prevX !== null && Math.abs(pt[0] - prevX) > AD_MAP_W * 0.45)) ? "M" : "L";
        seg += cmd + pt[0].toFixed(1) + "," + pt[1].toFixed(1);
        prevX = pt[0];
      }
      dParts.push(seg + "Z");
    }
    if (dParts.length) svg.appendChild(sv("path", {class: "ad-land", d: dParts.join(" ")}));

    var byCode = {};
    placed.forEach(function (s) {
      var xy = toAdScreen(proj, s.lat, s.lon);
      byCode[s.code] = Object.assign({}, s, {x: xy[0], y: xy[1]});
    });

    var linksG = sv("g");
    var lagsG = sv("g");
    var pinsG = sv("g");
    var drawOrder = {ok: 0, unknown: 1, stale: 1, warn: 2, crit: 3};
    var visibleCor = mappedLinks.filter(function (c) {
      return byCode[c.a] && byCode[c.b] && (!ST.adIssuesOnly || effAdSt(c.status, adStale) !== "ok");
    }).slice().sort(function (a, b) {
      return (drawOrder[effAdSt(a.status, adStale)] || 0) - (drawOrder[effAdSt(b.status, adStale)] || 0);
    });

    visibleCor.forEach(function (c, idx) {
      var sa = byCode[c.a], sb = byCode[c.b];
      var st = effAdSt(c.status, adStale);
      var dx = sb.x - sa.x, dy = sb.y - sa.y, dist = Math.hypot(dx, dy) || 1;
      var bend = (idx % 2 === 0 ? -1 : 1) * Math.min(34, Math.max(12, dist * 0.14));
      var mx = (sa.x + sb.x) / 2 - (dy / dist) * bend;
      var my = (sa.y + sb.y) / 2 + (dx / dist) * bend;
      var qx = 0.25 * sa.x + 0.5 * mx + 0.25 * sb.x;
      var qy = 0.25 * sa.y + 0.5 * my + 0.25 * sb.y;
      var isHi = ST.adSelCell && (ST.adSelCell === (c.a + ">" + c.b) || ST.adSelCell === (c.b + ">" + c.a));
      var dStr = "M" + sa.x.toFixed(1) + "," + sa.y.toFixed(1) + " Q" + mx.toFixed(1) + "," + my.toFixed(1) + " " + sb.x.toFixed(1) + "," + sb.y.toFixed(1);
      var pathEl = sv("path", {class: "ad-rlink st-" + st + (isHi ? " hi" : ""), d: dStr});
      pathEl.appendChild(sv("title", {}, [c.a.toUpperCase() + " ↔ " + c.b.toUpperCase() + " · " + sevWord(st) + " · max lag " + fmtAdLag(c.max_lag_min) + (c.failures ? " · " + c.failures + " fails" : "")]));
      var hitEl = sv("path", {class: "ad-rlink-hit", d: dStr});
      var onPickCor = (function (ca, cb) {
        return function () {
          var chosen = pickAdCorridorCell(ad, ca, cb, adStale);
          if (chosen) ST.adSelCell = chosen;
          draw();
        };
      })(c.a, c.b);
      pathEl.addEventListener("click", onPickCor);
      hitEl.addEventListener("click", onPickCor);
      linksG.appendChild(pathEl);
      linksG.appendChild(hitEl);

      if (ST.adShowLag && (st !== "ok" || ST.adRegion !== "all" || (placed.length <= 8 && dist > 80))) {
        var txt = fmtAdLag(c.max_lag_min) + (st === "crit" ? " ×" : st === "warn" ? " !" : "");
        var pw = Math.max(28, txt.length * 5.8 + 8);
        var pg = sv("g", {class: "ad-lag-pill st-" + st, transform: "translate(" + qx.toFixed(1) + "," + qy.toFixed(1) + ")"});
        pg.appendChild(sv("rect", {x: (-pw / 2).toFixed(1), y: -7.5, width: pw.toFixed(1), height: 15}));
        pg.appendChild(sv("text", {x: 0, y: 0.5}, [txt]));
        pg.addEventListener("click", onPickCor);
        lagsG.appendChild(pg);
      }
    });

    var placedBoxes = [];
    var offsets = [[14, -22], [14, 8], [-82, -22], [-82, 8], [14, -44], [-82, -44], [14, 28], [-82, 28], [42, -22], [-110, -22]];
    placed.forEach(function (s) {
      var ps = byCode[s.code];
      var st = effAdSt(s.worst, adStale);
      var lbl = s.code.toUpperCase() + " · " + s.dc_count + "DC " + adSevIcon(st);
      var bw = Math.max(66, lbl.length * 5.9 + 12), bh = 19;
      var chosen = null;
      for (var oi = 0; oi < offsets.length; oi++) {
        var bx = Math.max(6, Math.min(AD_MAP_W - bw - 6, ps.x + offsets[oi][0]));
        var by = Math.max(6, Math.min(AD_MAP_H - bh - 6, ps.y + offsets[oi][1]));
        var cand = {l: bx, r: bx + bw, t: by, b: by + bh};
        if (!placedBoxes.some(function (b) { return cand.l < b.r + 3 && b.l < cand.r + 3 && cand.t < b.b + 3 && b.t < cand.b + 3; })) {
          chosen = cand;
          break;
        }
      }
      if (!chosen) {
        var fx = Math.max(6, Math.min(AD_MAP_W - bw - 6, ps.x + 12));
        var fy = Math.max(6, Math.min(AD_MAP_H - bh - 6, ps.y - 22));
        chosen = {l: fx, r: fx + bw, t: fy, b: fy + bh};
      }
      placedBoxes.push(chosen);
      var rx = chosen.l - ps.x, ry = chosen.t - ps.y;
      var ax = chosen.l > ps.x ? rx : chosen.r < ps.x ? (chosen.r - ps.x) : (rx + bw / 2);
      var ay = chosen.t > ps.y ? ry : chosen.b < ps.y ? (chosen.b - ps.y) : (ry + bh / 2);
      var isSel = ST.adSelCell && (ST.adSelCell.indexOf(s.code + ">") === 0 || ST.adSelCell.slice(-(s.code.length + 1)) === (">" + s.code));

      var cg = sv("g", {
        class: "ad-callout st-" + st + (isSel ? " sel" : ""),
        transform: "translate(" + ps.x.toFixed(1) + "," + ps.y.toFixed(1) + ")",
        role: "button", tabindex: "0",
        "data-site-callout": s.code,
        "aria-label": "Inspect DCs in site " + s.code.toUpperCase() + " (" + s.dc_count + " DCs, " + sevWord(st) + ")"
      });
      cg.appendChild(sv("line", {x1: 0, y1: 0, x2: ax.toFixed(1), y2: ay.toFixed(1)}));
      cg.appendChild(sv("circle", {cx: 0, cy: 0, r: isSel ? 5.2 : 4.2}));
      cg.appendChild(sv("rect", {x: rx.toFixed(1), y: ry.toFixed(1), width: bw.toFixed(1), height: bh, rx: 4, ry: 4}));
      cg.appendChild(sv("text", {x: (rx + 6).toFixed(1), y: (ry + bh / 2 + 0.5).toFixed(1)}, [lbl]));
      cg.appendChild(sv("title", {}, [s.code.toUpperCase() + " · " + s.read_count + "/" + s.dc_count + " DCs read · worst " + sevWord(st) + " · max lag " + fmtAdLag(s.max_lag_min) + " · click to inspect DCs"]));
      var openSiteFromMap = (function (siteObj, triggerEl) {
        return function () {
          var match = pickSiteCell(ad, siteObj.code);
          if (match) ST.adSelCell = match;
          openDrawer("ad_site", siteObj, triggerEl);
          draw();
        };
      })(s, cg);
      cg.addEventListener("click", openSiteFromMap);
      cg.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          openSiteFromMap();
        }
      });
      pinsG.appendChild(cg);
    });

    svg.appendChild(linksG);
    svg.appendChild(lagsG);
    svg.appendChild(pinsG);
    frame.appendChild(svg);

    var selAgg = ST.adSelCell && ad.site_pairs ? ad.site_pairs[ST.adSelCell] : null;
    var footTxt = selAgg
      ? (selAgg.src_site.toUpperCase() + " → " + selAgg.dst_site.toUpperCase() + " · " + fmtAdLag(selAgg.max_lag_min) + " max · " + selAgg.pair_count + " DC pair(s)")
      : "Click any site callout or replication link to inspect DC pairs below.";
    frame.appendChild(h("div", "ad-map-foot", [
      h("div", "ad-leg", [
        h("span", "ad-leg-item", [h("i", "ad-leg-dot l-crit"), "Critical / Error"]),
        h("span", "ad-leg-item", [h("i", "ad-leg-dot l-warn"), "Warning (lag)"]),
        h("span", "ad-leg-item", [h("i", "ad-leg-dot l-ok"), "OK"]),
        h("span", "ad-leg-item", [h("i", "ad-leg-dot l-unk"), "Not read / Stale"])
      ]),
      h("span", "ad-map-sel", [footTxt])
    ]));
    card.appendChild(frame);

    var uStrip = h("div", "ad-unplaced-strip");
    if (!unplaced.length) {
      uStrip.appendChild(h("span", "", ["All " + placed.length + " AD sites plotted with coordinates."]));
    } else {
      uStrip.appendChild(h("span", "", ["Unplaced sites (no map coords):"]));
      unplaced.forEach(function (s) {
        var st = effAdSt(s.worst, adStale);
        var chip = h("button", "ad-site-chip " + st, [
          s.code.toUpperCase() + " · " + s.read_count + "/" + s.dc_count + " DC · " + adSevIcon(st) + " " + (st === "unknown" || st === "stale" ? "unread" : fmtAdLag(s.max_lag_min))
        ], {type: "button", "data-site-chip": s.code, "aria-label": "Inspect DCs in site " + s.code.toUpperCase()});
        chip.addEventListener("click", (function (siteObj, btnEl) {
          return function () {
            var match = pickSiteCell(ad, siteObj.code);
            if (match) ST.adSelCell = match;
            openDrawer("ad_site", siteObj, btnEl);
            draw();
          };
        })(s, chip));
        uStrip.appendChild(chip);
      });
    }
    card.appendChild(uStrip);
    return card;
  }

  function buildAdReplCard(doc, ad, adStale) {
    var card = h("section", "wh-card ad-repl-card");
    var sites = ad.sites || [];
    var dcs = ad.dcs || [];
    var pairs = ad.pairs || [];
    var okCnt = pairs.filter(function (p) { return effAdSt(p.status, adStale) === "ok"; }).length;
    var hasPartialObserved = !ad.read && pairs.length > 0;
    card.appendChild(h("div", "wh-ch", [
      h("h2", "", ["AD replication — grouped by site"]),
      h("span", "cnt", [
        ad.read ? (sites.length + " sites · " + dcs.length + " DCs · " + okCnt + "/" + pairs.length + " pairs OK")
          : hasPartialObserved ? ("Partial read · " + sites.length + " sites · " + dcs.length + " DCs · " + pairs.length + " observed pair" + (pairs.length === 1 ? "" : "s"))
          : "Not read"
      ]),
      doc.links && doc.links.ad ? h("a", "wh-btn r", ["Full AD page"], {href: doc.links.ad}) : null
    ]));
    if ((!ad.read && !pairs.length) || (!dcs.length && !pairs.length)) {
      var adFeed = (doc.feeds || []).filter(function (f) { return f.id === "adjob"; })[0];
      card.appendChild(h("div", "wh-empty", ["AD replication not read: " + ((adFeed && adFeed.why) || "attach Report database credential and run AD health job.")]));
      return card;
    }
    if (hasPartialObserved) {
      card.appendChild(h("div", "wh-empty", ["Replication read was partial on all DCs — observed pairs are shown below; unread cells stay grey and are never green."]));
    }

    // 1. Failing / Late / Unknown pairs pinned first
    var badPairs = pairs.filter(function (p) { return p.status !== "ok"; });
    if (badPairs.length) {
      var strip = h("div", "ad-triage-strip");
      badPairs.forEach(function (p) {
        var st = effAdSt(p.status, adStale);
        var bTxt = st === "crit" ? ((p.failures || 0) + "f") : st === "warn" ? "LATE" : "UNREAD";
        var item = h("button", "ad-triage-item " + st, [
          h("span", "ad-sev-b " + st, [adSevIcon(st) + " " + bTxt]),
          h("div", "ad-triage-main", [
            h("div", "ad-triage-pair", [(p.src_site || "").toUpperCase() + ":" + (p.src_short || p.src) + " → " + (p.dst_site || "").toUpperCase() + ":" + (p.dst_short || p.dst)], {title: p.src + " → " + p.dst}),
            h("div", "ad-triage-err", [p.error || "Replication alert"])
          ]),
          h("div", "ad-triage-val", [fmtAdLag(p.lag_min)])
        ], {type: "button"});
        item.addEventListener("click", (function (cellKey) {
          return function () { ST.adSelCell = cellKey; draw(); };
        })((p.src_site || "") + ">" + (p.dst_site || "")));
        strip.appendChild(item);
      });
      card.appendChild(strip);
    }

    // 2. Site x Site fixed-layout matrix + Codex A DC-pair inspector
    var sp = ad.site_pairs || {};
    if (!ST.adSelCell || !sp[ST.adSelCell]) ST.adSelCell = defaultAdCell(ad);
    var dense = sites.length > 8;
    var tbl = h("table", "ad-mx-tbl" + (dense ? " dense" : ""), [], {"aria-label": "Site by site AD replication matrix"});
    var makeSiteHdrBtn = function (siteObj, isRow) {
      var b = h("button", "ad-mx-site-btn" + (isRow ? " is-row" : ""), [siteObj.code.toUpperCase()], {
        type: "button",
        "data-site-hdr": siteObj.code,
        title: siteObj.code.toUpperCase() + " (" + siteObj.dc_count + " DCs) — click to inspect DCs",
        "aria-label": "Inspect DCs in site " + siteObj.code.toUpperCase() + " (" + siteObj.dc_count + " DCs)"
      });
      b.addEventListener("click", function () {
        var match = pickSiteCell(ad, siteObj.code);
        if (match) ST.adSelCell = match;
        openDrawer("ad_site", siteObj, b);
        draw();
      });
      return b;
    };
    var thr = h("tr", "", [h("th", "corner", ["Src↓ Dst→"])]);
    sites.forEach(function (s) {
      thr.appendChild(h("th", "", [makeSiteHdrBtn(s, false)], {title: s.code.toUpperCase() + " (" + s.dc_count + " DCs) — click to inspect DCs"}));
    });
    tbl.appendChild(h("thead", "", [thr]));
    var tb = h("tbody");
    sites.forEach(function (sr) {
      var tr = h("tr", "", [h("th", "rh", [makeSiteHdrBtn(sr, true)], {title: sr.code.toUpperCase() + " (" + sr.dc_count + " DCs) — click to inspect DCs"})]);
      sites.forEach(function (ds) {
        var k = sr.code + ">" + ds.code;
        var agg = sp[k];
        var isIntra = sr.code === ds.code;
        var td = h("td");
        if (!agg) {
          var unreadSite = adStale || ds.repl_read_count < ds.dc_count;
          td.appendChild(h("span", "ad-mcell empty", [isIntra ? "—" : (unreadSite ? "?" : "·")], {
            title: unreadSite ? "Replication read unavailable" : "Not replication partners"
          }));
        } else {
          var st = effAdSt(agg.status, adStale);
          var lagTxt = fmtAdLag(agg.max_lag_min);
          var lbl = (st === "unknown" || st === "stale") ? "?"
            : st === "crit" ? (dense ? ((agg.failures || 0) + "f") : ("×" + lagTxt))
            : st === "warn" ? (dense ? lagTxt : ("!" + lagTxt))
            : (dense ? lagTxt : ("✓" + lagTxt));
          var isSel = ST.adSelCell === k;
          var btn = h("button", "ad-mcell " + st + (isIntra ? " intra" : "") + (isSel ? " sel" : ""), [lbl], {
            type: "button", "aria-pressed": isSel ? "true" : "false",
            title: sr.code.toUpperCase() + " → " + ds.code.toUpperCase() + " · " + agg.pair_count + " DC pair(s) · " + sevWord(st) + " · max lag " + lagTxt
          });
          btn.addEventListener("click", (function (cellKey) {
            return function () { ST.adSelCell = cellKey; draw(); };
          })(k));
          td.appendChild(btn);
        }
        tr.appendChild(td);
      });
      tb.appendChild(tr);
    });
    tbl.appendChild(tb);

    var insp = h("aside", "ad-insp", [], {"aria-label": "Selected site pair DC drill-down"});
    var agg = ST.adSelCell ? sp[ST.adSelCell] : null;
    if (!agg) {
      insp.appendChild(h("div", "wh-empty", ["Select any site cell or map link to inspect individual DC replication pairs."]));
    } else {
      var ast = effAdSt(agg.status, adStale);
      var routeLabel = agg.src_site === agg.dst_site
        ? (agg.src_site.toUpperCase() + " INTRA-SITE")
        : (agg.src_site.toUpperCase() + " → " + agg.dst_site.toUpperCase());
      var stCounts = {};
      (agg.pairs || []).forEach(function (p) {
        var pst = effAdSt(p.status, adStale);
        stCounts[pst] = (stCounts[pst] || 0) + 1;
      });
      var sumTxt = Object.keys(stCounts).map(function (k) { return stCounts[k] + " " + sevWord(k).toLowerCase(); }).join(" · ");
      insp.appendChild(h("div", "ad-route-hero " + ast, [
        h("span", "ad-sev-b " + ast, [adSevIcon(ast) + " " + sevWord(ast)]),
        h("span", "ad-route-big", [routeLabel]),
        h("div", "ad-facts", [
          h("span", "", [h("strong", "", [fmtAdLag(agg.max_lag_min)]), " " + (adStale ? "last-known max" : "max lag")]),
          h("span", "", [agg.pair_count + " DC pair" + (agg.pair_count === 1 ? "" : "s")]),
          sumTxt ? h("span", "", [sumTxt]) : null
        ])
      ]));
      var revKey = agg.dst_site + ">" + agg.src_site;
      if (agg.src_site !== agg.dst_site && sp[revKey]) {
        var revBtn = h("button", "wh-btn ad-rev-btn", ["Reverse direction ↔"], {type: "button"});
        revBtn.addEventListener("click", function () { ST.adSelCell = revKey; draw(); });
        insp.appendChild(revBtn);
      }
      insp.appendChild(h("div", "ad-list-top", [h("span", "", ["Source → destination"]), h("span", "", ["Lag / status"])]));
      var pList = h("div", "ad-pair-list");
      (agg.pairs || []).forEach(function (p, idx) {
        var pst = effAdSt(p.status, adStale);
        var pk = (p.src || "") + ">" + (p.dst || "");
        var isOpen = Object.prototype.hasOwnProperty.call(ST.adOpenPairs, pk)
          ? !!ST.adOpenPairs[pk]
          : (pst !== "ok" || idx === 0);
        var det = h("details", "ad-pair " + pst, [], isOpen ? {open: ""} : {});
        det.addEventListener("toggle", function () { ST.adOpenPairs[pk] = det.open; });
        var epTxt = (p.src_site || "").toUpperCase() + " " + (p.src_short || p.src) + " → " + (p.dst_site || "").toUpperCase() + " " + (p.dst_short || p.dst);
        var badgeTxt = pst === "crit" && p.failures ? (p.failures + "f · " + fmtAdLag(p.lag_min)) : fmtAdLag(p.lag_min);
        det.appendChild(h("summary", "", [
          h("span", "ad-endpoints", [epTxt], {title: (p.src || "") + " → " + (p.dst || "")}),
          h("span", "ad-pair-meta " + pst, [
            h("span", "ad-sev-b " + pst, [adSevIcon(pst) + " " + badgeTxt])
          ])
        ]));
        det.appendChild(h("div", "ad-fullhost", [
          h("span", "", ["Source: " + (p.src || "—")]),
          h("span", "", ["Destination: " + (p.dst || "—")])
        ]));
        var partsBox = h("div", "ad-partitions");
        (p.partitions || []).forEach(function (pt) {
          var ptSt = effAdSt(pt.st || pt.status, adStale);
          partsBox.appendChild(h("div", "ad-partition " + ptSt, [
            h("strong", "", [pt.nc || "Partition"]),
            h("span", "ad-part-lag", [fmtAdLag(pt.lag_min !== undefined ? pt.lag_min : pt.lag) + (pt.failures ? (" · " + pt.failures + " failures") : "")])
          ]));
        });
        if (p.error) {
          partsBox.appendChild(h("div", "ad-part-err", [p.error]));
        }
        det.appendChild(partsBox);
        var cmdText = "repadmin /showrepl " + (p.dst || "") + " /verbose";
        var cmdMsg = h("span", "ad-cmd-msg");
        var cmdCopy = h("button", "wh-btn", ["Copy"], {type: "button"});
        cmdCopy.addEventListener("click", function () { copyText(cmdText, cmdMsg); });
        var drwBtn = h("button", "wh-btn", ["Drawer"], {type: "button"});
        drwBtn.addEventListener("click", (function (pp) { return function () { openDrawer("pair", pp); }; })(p));
        det.appendChild(h("pre", "ad-cmd", [cmdText]));
        det.appendChild(h("div", "ad-pair-acts", [cmdCopy, drwBtn, cmdMsg]));
        pList.appendChild(det);
      });
      insp.appendChild(pList);
    }

    card.appendChild(h("div", "ad-mx-split", [h("div", "ad-mx-box", [tbl]), insp]));
    return card;
  }

  function trendChart(doc, isStale) {
    var metrics = {
      rtt: {label: "WAN RTT", key: "rtt", unit: "ms", lim: (doc.limits && doc.limits.wan_rtt) || [80, 150]},
      loss: {label: "WAN Loss", key: "loss", unit: "%", lim: (doc.limits && doc.limits.wan_loss) || [1, 3]},
      ad: {label: "AD Max Lag", key: "ad_lag_min", unit: "m", lim: [((doc.limits && doc.limits.ad_repl_hours) || [6, 24])[0] * 60, ((doc.limits && doc.limits.ad_repl_hours) || [6, 24])[1] * 60]},
      vol: {label: "Fullest Vol", key: "vol_pct", unit: "%", lim: (doc.limits && doc.limits.volume) || [85, 95]}
    };
    var cfg = metrics[ST.trend] || metrics.rtt;
    var rows = (doc.trends || []).map(function (p) { return {t: p.t, v: p[cfg.key]}; }).filter(function (p) { return typeof p.v === "number" && isFinite(p.v); });
    if (!rows.length && ST.trend === "ad" && doc.ad && doc.ad.read && doc.ad.max_lag_min !== null && doc.ad.max_lag_min !== undefined) {
      rows = [{t: doc.now || (Date.now() / 1000), v: doc.ad.max_lag_min}];
    }
    var box = h("div", "wh-chart-box");
    var tip = h("div", "wh-tip");
    if (!rows.length) {
      box.appendChild(h("div", "wh-empty", ["No live " + cfg.label + " samples yet (grey / not read until SolarWinds or AD DB answers)."]));
      return box;
    }
    var W = 520, H = 150, pl = 40, pr = 12, pt = 12, pb = 22;
    var cw = W - pl - pr, ch = H - pt - pb;
    var vals = rows.map(function (r) { return r.v; });
    var maxY = Math.max(cfg.lim[1] * 1.15, Math.max.apply(null, vals) * 1.1, 1);
    var yOf = function (v) { return pt + ch - Math.min(1, Math.max(0, v / maxY)) * ch; };
    var xOf = function (i) { return rows.length === 1 ? pl + cw / 2 : pl + (i / (rows.length - 1)) * cw; };

    var s = sv("svg", {class: "wh-chart-svg", viewBox: "0 0 " + W + " " + H, role: "img", "aria-label": cfg.label + " 4 hour trend"});
    // Warn & Crit bands
    var yCrit = yOf(cfg.lim[1]), yWarn = yOf(cfg.lim[0]);
    s.appendChild(sv("rect", {x: pl, y: pt, width: cw, height: Math.max(0, yCrit - pt), fill: "var(--critical-bg)"}));
    s.appendChild(sv("rect", {x: pl, y: yCrit, width: cw, height: Math.max(0, yWarn - yCrit), fill: "var(--warning-bg)"}));
    // Threshold dashed lines
    s.appendChild(sv("line", {x1: pl, y1: yCrit, x2: W - pr, y2: yCrit, stroke: "var(--critical)", "stroke-dasharray": "4 3", "stroke-width": 1}));
    s.appendChild(sv("line", {x1: pl, y1: yWarn, x2: W - pr, y2: yWarn, stroke: "var(--warning)", "stroke-dasharray": "4 3", "stroke-width": 1}));
    s.appendChild(sv("text", {x: pl - 4, y: yCrit + 3, "text-anchor": "end", fill: "var(--critical)", "font-size": 9.5, "font-family": "var(--mono)"}, [ST.trend === "ad" ? (Math.round(cfg.lim[1] / 60) + "h") : String(Math.round(cfg.lim[1]))]));
    s.appendChild(sv("text", {x: pl - 4, y: yWarn + 3, "text-anchor": "end", fill: "var(--warning)", "font-size": 9.5, "font-family": "var(--mono)"}, [ST.trend === "ad" ? (Math.round(cfg.lim[0] / 60) + "h") : String(Math.round(cfg.lim[0]))]));
    s.appendChild(sv("line", {x1: pl, y1: pt + ch, x2: W - pr, y2: pt + ch, stroke: "var(--edge)", "stroke-width": 1}));

    var lineCol = isStale ? "var(--unknown)" : "var(--accent)";
    var pathD = rows.map(function (r, i) { return (i === 0 ? "M" : "L") + xOf(i).toFixed(1) + " " + yOf(r.v).toFixed(1); }).join(" ");
    var lineAttrs = {d: pathD, fill: "none", stroke: lineCol, "stroke-width": 2, "stroke-linejoin": "round"};
    if (isStale) lineAttrs["stroke-dasharray"] = "4 3";
    s.appendChild(sv("path", lineAttrs));

    rows.forEach(function (r, i) {
      var cx = xOf(i), cy = yOf(r.v);
      var col = isStale ? "var(--unknown)" : (r.v >= cfg.lim[1] ? "var(--critical)" : r.v >= cfg.lim[0] ? "var(--warning)" : "var(--accent)");
      var dot = sv("circle", {cx: cx.toFixed(1), cy: cy.toFixed(1), r: rows.length < 20 ? 3.2 : 2.2, fill: col});
      dot.addEventListener("mouseenter", function () {
        tip.textContent = fmtTime(r.t) + " · " + r.v + " " + cfg.unit + " (warn " + cfg.lim[0] + " / crit " + cfg.lim[1] + ")" + (isStale ? " · STALE" : "");
        tip.classList.add("on");
        tip.style.left = Math.min(72, Math.max(4, (cx / W) * 100)) + "%";
        tip.style.top = Math.max(0, (cy / H) * 100 - 18) + "%";
      });
      dot.addEventListener("mouseleave", function () { tip.classList.remove("on"); });
      s.appendChild(dot);
    });
    // X-axis endpoints
    s.appendChild(sv("text", {x: pl, y: H - 5, fill: "var(--muted)", "font-size": 9.5, "font-family": "var(--mono)"}, [fmtTime(rows[0].t)]));
    s.appendChild(sv("text", {x: W - pr, y: H - 5, "text-anchor": "end", fill: "var(--muted)", "font-size": 9.5, "font-family": "var(--mono)"}, [fmtTime(rows[rows.length - 1].t)]));
    box.appendChild(s);
    box.appendChild(tip);
    return box;
  }

  function buildAdSiteDcRows(siteObj, doc, adStale) {
    var ad = (doc && doc.ad) || {};
    var code = String((siteObj && siteObj.code) || "").toLowerCase();
    var allDcs = Array.isArray(ad.dcs) ? ad.dcs : [];
    var allPairs = Array.isArray(ad.pairs) ? ad.pairs : [];
    var dcMap = Object.create(null);
    var dcList = [];
    allDcs.forEach(function (d) {
      if (!d || !d.name) return;
      if (String(d.site || "").toLowerCase() === code) {
        var k = String(d.name).toLowerCase();
        if (!dcMap[k]) { dcMap[k] = d; dcList.push(d); }
      }
    });
    (Array.isArray(siteObj && siteObj.dcs) ? siteObj.dcs : []).forEach(function (nm) {
      var k = String(nm || "").toLowerCase();
      if (k && !dcMap[k]) {
        var stub = {id: k, name: nm, short: nm.split(".")[0], site: code, read: true, repl_read: true, status: "unknown", worst: ""};
        dcMap[k] = stub;
        dcList.push(stub);
      }
    });
    var stRk = {crit: 0, warn: 1, stale: 2, unknown: 3, ok: 4};
    var rows = dcList.map(function (d) {
      var dk = String(d.name || "").toLowerCase();
      var inbound = allPairs.filter(function (p) { return String(p.dst || "").toLowerCase() === dk; });
      var outbound = allPairs.filter(function (p) { return String(p.src || "").toLowerCase() === dk; });
      var rel = inbound.length ? inbound : outbound;
      var allTouch = inbound.concat(outbound);
      var maxLag = null;
      var lastRepl = "";
      var lastReplMs = -1;
      var considerTs = function (ts) {
        if (!ts) return;
        var s = String(ts).trim();
        if (!s) return;
        var ms = Date.parse(s);
        if (isFinite(ms)) {
          if (ms > lastReplMs) { lastReplMs = ms; lastRepl = s; }
        } else if (!lastRepl || s > lastRepl) {
          lastRepl = s;
        }
      };
      rel.forEach(function (p) {
        if (typeof p.lag_min === "number" && isFinite(p.lag_min)) {
          if (maxLag === null || p.lag_min > maxLag) maxLag = p.lag_min;
        }
        considerTs(p.last_success);
        (p.partitions || []).forEach(function (pt) { considerTs(pt.last_success); });
      });
      var failMap = Object.create(null);
      var failList = [];
      allTouch.forEach(function (p) {
        var pst = effAdSt(p.status, adStale);
        var isBad = pst === "crit" || pst === "warn" || (p.failures || 0) > 0;
        if (!isBad) return;
        var isIn = String(p.dst || "").toLowerCase() === dk;
        var partner = isIn ? (p.src_short || p.src) : (p.dst_short || p.dst);
        var dir = isIn ? "← " : "→ ";
        var note = (p.failures > 0 ? (p.failures + "f") : fmtAdLag(p.lag_min)) + (p.error ? (" · " + p.error) : "");
        var fk = dir + partner;
        if (!failMap[fk]) {
          failMap[fk] = 1;
          failList.push(dir + partner + " (" + note + ")");
        }
      });
      var dcSt;
      if (adStale) {
        dcSt = "stale";
      } else if (!d.read) {
        dcSt = "crit";
      } else {
        var sts = [];
        if (d.status && d.status !== "ok") sts.push(effAdSt(d.status, false));
        allTouch.forEach(function (p) { sts.push(effAdSt(p.status, false)); });
        if (sts.indexOf("crit") >= 0) dcSt = "crit";
        else if (sts.indexOf("warn") >= 0) dcSt = "warn";
        else if (!d.repl_read || sts.indexOf("unknown") >= 0 || sts.indexOf("stale") >= 0) dcSt = "unknown";
        else dcSt = "ok";
      }
      var lastReplDisp = lastRepl ? (isFinite(Date.parse(lastRepl)) ? fmtTime(Date.parse(lastRepl) / 1000) : lastRepl)
        : ((!d.read || !d.repl_read || adStale) ? "Not read" : "—");
      var lagDisp = maxLag !== null ? fmtAdLag(maxLag) : ((!d.read || !d.repl_read || adStale) ? "Not read" : "—");
      var failDisp = failList.length ? failList.join("; ") : ((!d.read || !d.repl_read || adStale) ? "Not read" : "None");
      return {
        name: d.name,
        short: d.short || d.name.split(".")[0],
        state: dcSt,
        stateWord: !d.read ? "NOT REACHED" : (!d.repl_read && dcSt === "unknown" ? "REPL NOT READ" : sevWord(dcSt)),
        lastRepl: lastReplDisp,
        lag: lagDisp,
        maxLag: maxLag,
        failing: failDisp,
        failCount: failList.length,
        read: !!d.read,
        replRead: !!d.repl_read
      };
    });
    rows.sort(function (a, b) {
      var ra = stRk[a.state] !== undefined ? stRk[a.state] : 9;
      var rb = stRk[b.state] !== undefined ? stRk[b.state] : 9;
      if (ra !== rb) return ra - rb;
      if (b.failCount !== a.failCount) return b.failCount - a.failCount;
      var la = a.maxLag != null ? a.maxLag : -1, lb = b.maxLag != null ? b.maxLag : -1;
      if (lb !== la) return lb - la;
      return String(a.name || "").toLowerCase().localeCompare(String(b.name || "").toLowerCase());
    });
    return rows;
  }

  function resolveDrawerItem(k, prev, doc) {
    if (!prev || !doc) return {item: prev, missing: false};
    if (k === "pair") {
      var src = String(prev.src || "").toLowerCase();
      var dst = String(prev.dst || "").toLowerCase();
      var ad = doc.ad || {};
      var pairs = Array.isArray(ad.pairs) ? ad.pairs : [];
      for (var i = 0; i < pairs.length; i++) {
        var p = pairs[i];
        if (p && String(p.src || "").toLowerCase() === src && String(p.dst || "").toLowerCase() === dst) {
          return {item: p, missing: false};
        }
      }
      var sp = ad.site_pairs || {};
      var sks = Object.keys(sp);
      for (var j = 0; j < sks.length; j++) {
        var spPairs = (sp[sks[j]] && sp[sks[j]].pairs) || [];
        for (var m = 0; m < spPairs.length; m++) {
          var q = spPairs[m];
          if (q && String(q.src || "").toLowerCase() === src && String(q.dst || "").toLowerCase() === dst) {
            return {item: q, missing: false};
          }
        }
      }
      return {item: prev, missing: true};
    }
    if (k === "cond") {
      var conds = Array.isArray(doc.conds) ? doc.conds : [];
      var pid = prev.id != null ? String(prev.id) : "";
      for (var ci = 0; ci < conds.length; ci++) {
        var c = conds[ci];
        if (!c) continue;
        if (pid && c.id != null && String(c.id) === pid) return {item: c, missing: false};
        if (!pid && c.domain === prev.domain && c.obj === prev.obj && c.title === prev.title) return {item: c, missing: false};
      }
      return {item: prev, missing: true};
    }
    if (k === "feed") {
      var feeds = Array.isArray(doc.feeds) ? doc.feeds : [];
      for (var fi = 0; fi < feeds.length; fi++) {
        if (feeds[fi] && feeds[fi].id === prev.id) return {item: feeds[fi], missing: false};
      }
      return {item: prev, missing: true};
    }
    if (k === "node") {
      var groups = (doc.estate && Array.isArray(doc.estate.groups)) ? doc.estate.groups : [];
      var pId = prev.id != null ? String(prev.id) : "";
      var pNm = String(prev.name || "").toLowerCase();
      for (var gi = 0; gi < groups.length; gi++) {
        var nodes = (groups[gi] && Array.isArray(groups[gi].nodes)) ? groups[gi].nodes : [];
        for (var ni = 0; ni < nodes.length; ni++) {
          var nd = nodes[ni];
          if (!nd) continue;
          if (pId && nd.id != null && String(nd.id) === pId) return {item: nd, missing: false};
          if (pNm && String(nd.name || "").toLowerCase() === pNm) return {item: nd, missing: false};
        }
      }
      return {item: prev, missing: true};
    }
    return {item: prev, missing: false};
  }

  function openDrawer(kind, item, triggerEl) {
    ST.drawerFocus = triggerEl || (typeof document !== "undefined" ? document.activeElement : null);
    ST.drawer = {kind: kind, item: item};
    renderDrawer(true);
  }
  function closeDrawer() {
    var prevFocus = ST.drawerFocus;
    ST.drawer = null;
    ST.drawerFocus = null;
    var back = document.getElementById("wh-back");
    if (back) back.classList.remove("on");
    if (prevFocus && typeof prevFocus.focus === "function" && prevFocus.isConnected) {
      try { prevFocus.focus(); } catch (e) {}
    }
  }

  function renderDrawer(focusClose) {
    var back = document.getElementById("wh-back");
    if (!back) {
      back = h("div", "wh-back", [], {id: "wh-back", role: "dialog", "aria-modal": "true"});
      back.addEventListener("click", function (ev) { if (ev.target === back) closeDrawer(); });
      document.body.appendChild(back);
    }
    clear(back);
    if (!ST.drawer) { back.classList.remove("on"); return; }
    back.classList.add("on");
    var k = ST.drawer.kind, doc = ST.data || {};
    var resolved = ST.data ? resolveDrawerItem(k, ST.drawer.item, doc) : {item: ST.drawer.item, missing: false};
    var it = resolved.item || {};
    if (ST.data && !resolved.missing && resolved.item) ST.drawer.item = resolved.item;
    var drw = h("div", "wh-drw", [], {"data-drawer-kind": k});
    var closeBtn = h("button", "wh-drw-x", ["×"], {type: "button", "aria-label": "Close drawer", title: "Close (Esc)"});
    closeBtn.addEventListener("click", closeDrawer);
    var headTitle = k === "cond" ? (it.obj + " · " + it.title)
      : k === "pair" ? ("AD Replication: " + it.src + " → " + it.dst)
      : k === "ad_site" ? ("AD Site " + String(it.code || it.label || "").toUpperCase() + " · " + (it.dc_count || (it.dcs || []).length) + " DC" + ((it.dc_count || (it.dcs || []).length) === 1 ? "" : "s"))
      : k === "feed" ? ("Feed source: " + it.name)
      : k === "node" ? ("Node: " + it.name)
      : k === "sup" ? ("Suppressed conditions (" + (doc.suppressed || []).length + ")")
      : "Wall rules & limits in force";
    var head = h("div", "wh-drw-h", [h("h3", "", [headTitle]), closeBtn]);
    drw.appendChild(head);

    var kv = h("dl", "wh-kv");
    function addKV(label, val) { kv.appendChild(h("dt", "", [label])); kv.appendChild(h("dd", "", [String(val)])); }
    var teamsText = "";
    var evDrw = ST.data ? evalHealthDoc(doc) : null;
    var adFeedDrw = ((doc && doc.feeds) || []).filter(function (f) { return f.id === "adjob"; })[0] || null;
    var adFeedFreshDrw = (adFeedDrw && evDrw) ? (evDrw.feedFreshById[adFeedDrw.id] || adFeedDrw.fresh || "not_read") : "not_read";
    var pairStaleDrw = !!ST.failMsg || !ST.data || !adFeedDrw || adFeedFreshDrw !== "ok";
    var shareSev = String(it.status || it.sev || "stale");
    var shareStatusLabel = sevWord(shareSev);

    function nodeDowntimeOf(item, nowTs) {
      var sh = typeof window !== "undefined" ? window.SAWallShare : null;
      if (!sh || typeof sh.nodeDowntime !== "function" || !item) return "";
      var st = String(item.status || (item.bucket === "down" ? "down" : "")).toLowerCase();
      var isUnmgd = !!(item.unmanaged === true || st === "unmanaged" || st === "unmgd");
      var isDown = !isUnmgd && (st === "down" || item.bucket === "down");
      if (!isDown && !isUnmgd) return "";
      return sh.nodeDowntime({
        status: isUnmgd ? "unmgd" : "down",
        unmanaged: isUnmgd,
        since: item.since != null ? item.since : item.start,
        since_exact: item.since_exact !== undefined ? item.since_exact : (item.since != null),
        down_since_src: item.down_since_src || "",
        unmanage_from: item.unmanage_from,
        unmanage_until: item.unmanage_until
      }, nowTs != null ? nowTs : (doc && doc.now));
    }

    if (k === "cond") {
      var condStale = !!ST.failMsg || !ST.data || !evDrw || !evDrw.coreFreshOk || (it.domain === "ad" && pairStaleDrw);
      var condsArr = Array.isArray(doc.conds) ? doc.conds : [];
      var condsCut = !!(doc.conds_cut || (doc.counts && typeof doc.counts.open_total === "number" && doc.counts.open_total > condsArr.length));
      var adObj = doc.ad || {};
      var adDcsDrw = Array.isArray(adObj.dcs) ? adObj.dcs : [];
      var adReadComplete = !!adObj.read && adDcsDrw.length > 0 && adDcsDrw.every(function (d) { return !!d.read && !!d.repl_read; });
      var condSevTxt = it.last_known || condStale ? "LAST KNOWN (stale feed)"
        : resolved.missing ? (
            (condsCut || (it.domain !== "ad" && !!doc.cut)) ? "NOT CURRENT (response limit)"
            : (it.domain === "ad" && !adReadComplete) ? "NOT CURRENT (incomplete read)"
            : "CLEARED (no longer active)"
          )
        : sevWord(it.sev);
      addKV("Severity", condSevTxt);
      shareStatusLabel = condSevTxt;
      shareSev = it.last_known || condStale || resolved.missing ? "unknown" : it.sev;
      var condDt = nodeDowntimeOf(it, doc && doc.now);
      addKV("Bucket", bucketTitle(it.bucket));
      addKV("Domain", it.domain === "ad" ? "Active Directory" : "Network / SolarWinds");
      addKV("Site", it.site || "—");
      addKV("Value", it.val_text || (it.val !== null && it.val !== undefined ? (it.val + " " + (it.unit || "")) : "—"));
      addKV("Limits", "Warn " + it.warn + " / Crit " + it.crit + " " + (it.unit || ""));
      addKV("Open for", condDt || (fmtDur(it.start, doc.now) + " (since " + fmtTime(it.start) + ")"));
      addKV("Detail", it.detail || "—");
      addKV("Where to check", it.check || "—");
      drw.appendChild(kv);
      teamsText = "[" + condSevTxt + "] " + it.obj + " — " + it.title + (condDt ? " · " + condDt : "") + "\nSite: " + (it.site || "—") +
        " | Value: " + (it.val_text || it.val) + " | Open: " + (condDt || fmtDur(it.start, doc.now)) +
        "\nCheck: " + (it.check || "Ops wall") + "\nWall: " + location.href;
    } else if (k === "pair") {
      var pairMissing = !!(ST.data && resolved.missing);
      var effPairSt = pairMissing ? "stale" : effAdSt(it.status, pairStaleDrw);
      var pairStatusTxt = pairMissing
        ? "NOT CURRENT (not in latest poll)"
        : (pairStaleDrw && effPairSt !== "stale")
          ? (sevWord(effPairSt) + " (last known — stale feed)")
          : sevWord(effPairSt);
      shareSev = effPairSt;
      shareStatusLabel = pairStatusTxt;
      addKV("Status", pairStatusTxt);
      addKV("Sites", (it.src_site || "—") + " → " + (it.dst_site || "—"));
      addKV("Max lag", it.lag_min !== null && it.lag_min !== undefined ? (it.lag_min + " min") : "not read");
      addKV("Failures", String(it.failures || 0));
      addKV("Error", it.error || "—");
      drw.appendChild(kv);
      if (it.partitions && it.partitions.length) {
        var tbl = h("table", "wh-drw-tbl", [
          h("thead", "", [h("tr", "", [h("th", "", ["Partition"]), h("th", "", ["State"]), h("th", "", ["Lag"]), h("th", "", ["Fails"])])]),
          h("tbody", "", it.partitions.map(function (p) {
            var ptSt = pairMissing ? "stale" : effAdSt(p.st || p.status, pairStaleDrw);
            return h("tr", "", [h("td", "", [p.nc]), h("td", "", [sevWord(ptSt)]),
              h("td", "", [p.lag_min !== null ? (p.lag_min + "m") : "—"]), h("td", "", [String(p.failures || 0)])]);
          }))
        ]);
        drw.appendChild(tbl);
      }
      drw.appendChild(h("pre", "wh-cmd", ["repadmin /showrepl " + it.dst + " /verbose"]));
      teamsText = "[AD REPL " + pairStatusTxt + "] " + it.src + " -> " + it.dst + " | Lag: " +
        (it.lag_min !== null ? it.lag_min + "m" : "not read") + " | Failures: " + (it.failures || 0);
    } else if (k === "ad_site") {
      var siteCode = String(it.code || "").toLowerCase();
      var liveSite = ((doc.ad && doc.ad.sites) || []).filter(function (sx) { return String(sx.code || "").toLowerCase() === siteCode; })[0] || it;
      var siteSt = effAdSt(liveSite.worst, pairStaleDrw);
      var dcRows = buildAdSiteDcRows(liveSite, doc, pairStaleDrw);
      addKV("Site", String(liveSite.code || liveSite.label || "").toUpperCase());
      addKV("Status", pairStaleDrw ? (sevWord(siteSt) + " (not current)") : sevWord(siteSt));
      addKV("DCs read", (liveSite.read_count != null ? liveSite.read_count : dcRows.filter(function (d) { return d.read; }).length) + " / " + dcRows.length);
      addKV("Max lag", liveSite.max_lag_min != null ? fmtAdLag(liveSite.max_lag_min) : (pairStaleDrw ? "Not read" : "—"));
      drw.appendChild(kv);
      if (!dcRows.length) {
        drw.appendChild(h("div", "wh-empty", ["No domain controllers recorded for this site."]));
      } else {
        var dcListEl = h("div", "wh-site-dcs", dcRows.map(function (dc) {
          return h("article", "wh-site-dc st-" + dc.state, [
            h("div", "wh-site-dc-top", [
              h("strong", "wh-site-dc-nm", [dc.name]),
              h("span", "ad-sev-b " + dc.state, [adSevIcon(dc.state) + " " + dc.stateWord])
            ]),
            h("dl", "wh-site-dc-kv", [
              h("dt", "", ["Last replication"]), h("dd", "", [dc.lastRepl]),
              h("dt", "", ["Lag"]), h("dd", "", [dc.lag]),
              h("dt", "", ["Failing partners"]), h("dd", dc.failCount ? "is-bad" : "", [dc.failing])
            ])
          ]);
        }));
        drw.appendChild(dcListEl);
      }
    } else if (k === "feed") {
      var liveFeedFresh = (evDrw && evDrw.feedFreshById && it.id && evDrw.feedFreshById[it.id]) || it.fresh || "not_read";
      addKV("State", liveFeedFresh === "ok" ? "CURRENT" : liveFeedFresh === "late" ? "LATE" : "NOT CURRENT / NOT READ");
      addKV("Last read", it.asof ? (fmtTime(it.asof) + " (" + fmtAge(it.age_s) + ")") : "never");
      addKV("Late / Stale", Math.round((it.late || 180) / 60) + "m / " + Math.round((it.stale || 600) / 60) + "m");
      addKV("Reason", it.why || "Reading normally");
      drw.appendChild(kv);
    } else if (k === "node") {
      var nodeStale = !!ST.failMsg || !ST.data || resolved.missing || !!(evDrw && evDrw.nodesStale);
      var wfN = wallFresh();
      var nodeEff = (wfN && typeof wfN.memberStatus === "function")
        ? wfN.memberStatus({status: it.status}, healthNowMs(doc), {boardStale: nodeStale})
        : (nodeStale ? "stale" : String(it.status || "stale"));
      var nodeStTxt = nodeEff === "stale" ? "NOT CURRENT" : String(nodeEff).toUpperCase();
      shareSev = nodeEff;
      shareStatusLabel = nodeStTxt;
      var nodeDt = nodeDowntimeOf(it, doc && doc.now);
      addKV("Status", nodeStTxt + (nodeDt ? " · " + nodeDt : ""));
      addKV("IP", it.ip || "—");
      addKV("Site", it.site || "—");
      addKV("RTT / Loss", (it.rtt !== null && it.rtt !== undefined ? it.rtt + " ms" : "—") + " / " + (it.loss !== null && it.loss !== undefined ? it.loss + "%" : "—"));
      addKV("SolarWinds", it.why || "—");
      drw.appendChild(kv);
      teamsText = "[NODE " + nodeStTxt + "] " + it.name + " (" + (it.ip || "no IP") + ") · Site: " + (it.site || "—") + (nodeDt ? " · " + nodeDt : "");
    } else if (k === "sup") {
      var list = doc.suppressed || [];
      if (!list.length) {
        drw.appendChild(h("div", "wh-empty", ["No suppressed conditions on the last poll."]));
      } else {
        drw.appendChild(h("table", "wh-drw-tbl", [
          h("thead", "", [h("tr", "", [h("th", "", ["Domain"]), h("th", "", ["Object"]), h("th", "", ["Why kept off the wall"])])]),
          h("tbody", "", list.map(function (s) {
            return h("tr", "", [h("td", "", [s.domain === "ad" ? "AD" : "Net"]), h("td", "", [s.obj]), h("td", "", [s.why])]);
          }))
        ]));
      }
    } else {
      var lim = doc.limits || {};
      addKV("Down confirmation", (lim.down_polls || 2) + " consecutive polls (or 2 AD checks)");
      addKV("Sustained window", (lim.sustained_minutes || 15) + " min (blips suppressed)");
      addKV("Volume full", "Warn " + ((lim.volume || [85, 95])[0]) + "% · Crit " + ((lim.volume || [85, 95])[1]) + "%");
      addKV("WAN utilization", "Warn " + ((lim.wan_util || [75, 90])[0]) + "% · Crit " + ((lim.wan_util || [75, 90])[1]) + "%");
      addKV("WAN RTT / Loss", "RTT " + ((lim.wan_rtt || [80, 150]).join("/")) + " ms · Loss " + ((lim.wan_loss || [1, 3]).join("/")) + "%");
      addKV("Interface errors", "Warn " + ((lim.if_err || [1, 2.5])[0]) + "% · Crit " + ((lim.if_err || [1, 2.5])[1]) + "%");
      addKV("AD replication lag", "Warn " + ((lim.ad_repl_hours || [6, 24])[0]) + "h · Crit " + ((lim.ad_repl_hours || [6, 24])[1]) + "h");
      addKV("Freshness rule", "Missing, failed, or stale feeds always show grey 'not read' / 'Not current', never green.");
      drw.appendChild(kv);
    }

    var acts = h("div", "wh-drw-acts");
    var msg = h("span", "wh-msg");
    var drwBar = null;
    if (teamsText) {
      var pcDrw = portalCopy();
      if (pcDrw) {
        drwBar = pcDrw.createFeedbackBar ? pcDrw.createFeedbackBar() : h("div", "copy-bar", [], {hidden: true});
        var stBtn = (pcDrw.createShareControl || pcDrw.createSplitControl)({
          cls: "pri sa-teams-btn", scope: "drawer",
          title: "Share picture card and text to Teams",
          onShare: function (btn, finish) {
            var cx = healthCopyCtx(doc);
            var srvs = k === "cond" ? [condToServer(it, doc.now, shareStatusLabel, shareSev)] : [{
              host: it.name || it.dst || "Health check",
              ip: it.ip || "", sev: shareSev, statusLabel: shareStatusLabel,
              worst: teamsText.split("\n")[0], summary: teamsText, findings: [], totalFindings: 1, cappedCount: 0
            }];
            var fmt = pcDrw.formatAllShown(srvs, cx), pic = pcDrw.drawAllShownCard(srvs, cx);
            return (pcDrw.shareToTeams || pcDrw.copyBothRich)({
              plain: fmt.plain || teamsText, html: fmt.html, canvas: pic.canvas, dataUrl: pic.dataUrl, width: 700,
              alt: (it.obj || it.name || "Network & AD health") + " Teams card", filename: "health-teams-card.png",
              button: btn, focusEl: btn, bar: drwBar, onDone: finish
            });
          }
        });
        acts.appendChild(stBtn);
      }
    }
    var cl = h("button", "wh-btn", ["Close"], {type: "button"});
    cl.addEventListener("click", closeDrawer);
    acts.appendChild(cl);
    acts.appendChild(msg);
    drw.appendChild(acts);
    if (drwBar) drw.appendChild(drwBar);
    back.appendChild(drw);
    if (focusClose && typeof closeBtn.focus === "function") {
      try { closeBtn.focus(); } catch (e) {}
    }
  }

  // 1.140.0: shared Copy controls (per server/condition row + Copy all shown) reusing window.SAPortalCopy
  function portalCopy() {
    var c = window.SAPortalCopy || (window.SAWallFleet && window.SAWallFleet.copy);
    return c && typeof c.createSplitControl === "function" ? c : null;
  }
  function condToServer(c, nowTs, statusLabel, effectiveSev) {
    var st = effectiveSev || (c.last_known ? "unknown" : (c.sev || "unknown"));
    var sev = st === "crit" ? "critical" : st === "warn" ? "warning" : st;
    var stLab = statusLabel || (c.last_known ? "Not reached" : sevWord(c.sev));
    var sh = typeof window !== "undefined" ? window.SAWallShare : null;
    var dt = "";
    if (sh && typeof sh.nodeDowntime === "function" && (c.bucket === "down" || c.unmanaged)) {
      dt = sh.nodeDowntime({
        status: c.unmanaged ? "unmgd" : "down",
        unmanaged: !!c.unmanaged,
        since: c.since != null ? c.since : c.start,
        since_exact: c.since_exact !== undefined ? c.since_exact : (c.since != null),
        down_since_src: c.down_since_src || "",
        unmanage_from: c.unmanage_from,
        unmanage_until: c.unmanage_until
      }, nowTs != null ? nowTs : (ST.doc && ST.doc.now));
    }
    var ttl = (c.title || "Condition") + (c.val_text ? " (" + c.val_text + ")" : "") + (dt ? " · " + dt : "");
    var fix = c.check ? ("Check " + c.check) : "Inspect on Network & AD health wall";
    return {
      host: c.obj || "Host", ip: c.ip || "", sev: sev, statusLabel: stLab, worst: ttl, summary: ttl,
      downtime: dt,
      findings: [{sev: sev, sevLabel: stLab, title: ttl, evidence: c.detail || "", whatToDo: fix}],
      totalFindings: 1, cappedCount: 0
    };
  }
  function healthCopyCtx(doc) {
    var d = doc && doc.now ? new Date(doc.now * 1000).toISOString().slice(0, 16).replace("T", " ") + " UTC" : "";
    return {site: (doc && doc.enclave) || "", report: "Network & AD health", dateTime: d, url: typeof location !== "undefined" ? location.href : ""};
  }

  function condKey(c) {
    return String(c.id || ((c.domain || "") + "|" + (c.bucket || "") + "|" + (c.obj || "") + "|" + (c.title || "")));
  }
  function buildConditionRow(c, now, doc, bar, selCtx) {
    var cls = "wh-row " + (c.last_known ? "stale" : c.sev);
    var row = h("button", cls, [], {type: "button"});
    row.addEventListener("click", function () { openDrawer("cond", c); });
    row.appendChild(h("span", "wh-sev " + (c.last_known ? "stale" : c.sev), [c.last_known ? "LAST" : c.sev === "crit" ? "CRIT" : "WARN"]));
    row.appendChild(h("div", "wh-rmain", [
      h("div", "ob", [c.obj || ""]),
      h("div", "ti", [c.title || ""]),
      h("div", "mt", [(c.domain === "ad" ? "AD" : "NET") + (c.site ? " · " + c.site : "") + (c.detail ? " · " + c.detail : "")])
    ]));

    // Inline limit bar
    var olc = h("div", "wh-olc");
    olc.appendChild(h("div", "vt", [c.val_text || (c.val !== null && c.val !== undefined ? (c.val + (c.unit || "")) : "—")]));
    var tr = h("div", "tr");
    var maxV = Math.max(Number(c.crit) || 100, Number(c.val) || 0, 1) * 1.1;
    var fl = h("div", "fl");
    fl.style.width = Math.min(100, Math.max(4, ((Number(c.val) || 0) / maxV) * 100)).toFixed(1) + "%";
    tr.appendChild(fl);
    if (c.warn) {
      var mw = h("i", "mk"); mw.style.left = Math.min(98, (Number(c.warn) / maxV) * 100).toFixed(1) + "%";
      tr.appendChild(mw);
    }
    if (c.crit) {
      var mc = h("i", "mk"); mc.style.left = Math.min(98, (Number(c.crit) / maxV) * 100).toFixed(1) + "%";
      tr.appendChild(mc);
    }
    olc.appendChild(tr);
    row.appendChild(olc);
    row.appendChild(h("span", "wh-age", [fmtDur(c.start, now)]));
    var pc = portalCopy();
    if (!pc) return row;
    var key = condKey(c);
    var cb = pc.createSelBox ? pc.createSelBox(c.obj || "condition") : h("input", "srv-sel-cb", [], {type: "checkbox", "aria-label": "Select " + (c.obj || "condition")});
    cb.checked = !!ST.sel[key];
    cb.setAttribute("data-sel-key", key);
    var sp = (pc.createShareControl || pc.createSplitControl)({
      cls: "sm wh-row-copy", scope: "server",
      title: "Share " + (c.obj || "item") + " status and findings to Teams (picture card + text)",
      ariaLabel: "Share " + (c.obj || "item") + " to Teams",
      onShare: function (btn, finish) {
        var srv = condToServer(c, doc.now), cx = healthCopyCtx(doc);
        var fmt = pc.formatOneServer(srv, cx), pic = pc.drawOneServerCard(srv, cx);
        return (pc.shareToTeams || pc.copyBothRich)({
          plain: fmt.plain, html: fmt.html, canvas: pic.canvas, dataUrl: pic.dataUrl, width: 700,
          alt: srv.host + " status card", filename: (c.obj || "health") + ".png",
          button: btn, focusEl: btn, bar: bar, onDone: finish
        });
      }
    });
    var wrap = h("div", "wh-row-wrap" + (cb.checked ? " srv-selected" : ""), [cb, row, sp]);
    var syncOne = function (e) {
      if (e && e.stopPropagation) e.stopPropagation();
      if (e && e.shiftKey && selCtx && ST.lastSelKey && ST.lastSelKey !== key) {
        var ks = selCtx.shownKeys(), a = ks.indexOf(ST.lastSelKey), b = ks.indexOf(key);
        if (a >= 0 && b >= 0) {
          var lo = Math.min(a, b), hi = Math.max(a, b), on = !!cb.checked;
          for (var i = lo; i <= hi; i++) { if (on) ST.sel[ks[i]] = 1; else delete ST.sel[ks[i]]; }
          selCtx.syncDom();
        }
      }
      if (cb.checked) ST.sel[key] = 1; else delete ST.sel[key];
      ST.lastSelKey = key;
      wrap.classList.toggle("srv-selected", !!cb.checked);
      if (selCtx) selCtx.sync();
    };
    cb.addEventListener("click", syncOne);
    cb.addEventListener("change", function () {
      if (cb.checked) ST.sel[key] = 1; else delete ST.sel[key];
      wrap.classList.toggle("srv-selected", !!cb.checked);
      if (selCtx) selCtx.sync();
    });
    return wrap;
  }

  function draw() {
    if (!ST.stage) return;
    document.documentElement.classList.toggle("wh-board", ST.board);
    clear(ST.stage);
    var wrap = h("div", "wh-wrap");
    if (!ST.data) {
      wrap.appendChild(h("div", "wh-ban stale", [
        h("span", "tag", ["NOT READ"]),
        h("b", "", [ST.failMsg || "Reading live Network & AD health feeds…"])
      ]));
      ST.stage.appendChild(wrap);
      if (ST.drawer) renderDrawer();
      return;
    }
    var doc = ST.data;
    var nowMs = healthNowMs(doc);
    var now = nowMs / 1000;
    var isAd = ST.viewMode === "ad";
    var viewTitle = isAd ? "Active Directory" : "Network";
    if (isAd && ST.trend !== "ad") ST.trend = "ad";
    if (!isAd && ST.trend === "ad") ST.trend = "rtt";

    var ev = evalHealthDoc(doc);
    ST.lastSig = healthFreshSig(doc);
    var viewFeeds = ev.viewFeeds;
    var coreFeeds = ev.coreFeeds;
    var ffById = ev.feedFreshById;
    var optUnread = viewFeeds.filter(function (f) { return f.optional && (ffById[f.id] || f.fresh) !== "ok" && f.why; });

    var conds = ev.conds;
    var curConds = ev.curConds;
    var viewCrit = ev.viewCrit;
    var viewWarn = ev.viewWarn;
    var coreFreshOk = ev.coreFreshOk;
    var viewCut = ev.viewCut;
    var coreWholeOk = ev.coreWholeOk;

    // 1. Control & freshness strip
    var ctrl = h("div", "wh-ctrl");
    ctrl.appendChild(h("div", "wh-ttl", [
      h("h1", "", [viewTitle]),
      doc.enclave ? h("span", "enc", [doc.enclave]) : null
    ]));
    var feedsEl = h("div", "wh-feeds");
    viewFeeds.forEach(function (f) {
      var fFresh = ffById[f.id] || f.fresh || "not_read";
      var fpCls = "wh-fp " + fFresh + (f.optional ? " optional" : "");
      var fp = h("button", fpCls, [
        h("i"),
        h("span", "", [f.name + ": " + (fFresh === "ok" ? fmtAge(f.age_s) : fFresh === "late" ? ("LATE · " + fmtAge(f.age_s)) : "not read")])
      ], {type: "button", title: (f.optional ? "(Optional info) " : "") + (f.why || f.name)});
      fp.addEventListener("click", function () { openDrawer("feed", f); });
      feedsEl.appendChild(fp);
    });
    ctrl.appendChild(feedsEl);

    var acts = h("div", "wh-acts");
    acts.appendChild(h("span", "wh-cd", [ST.paused ? "Paused" : ("Next poll in " + Math.max(0, ST.pollLeft) + "s")]));
    var bPause = h("button", "wh-btn", [ST.paused ? "Resume" : "Pause"], {type: "button", "aria-pressed": ST.paused ? "true" : "false"});
    bPause.addEventListener("click", function () { ST.paused = !ST.paused; draw(); });
    var bPoll = h("button", "wh-btn", ["Poll now"], {type: "button"});
    bPoll.addEventListener("click", function () { fetchHealth(true); });
    var bRules = h("button", "wh-btn", ["Rules"], {type: "button"});
    bRules.addEventListener("click", function () { openDrawer("rules", {}); });
    var bBoard = h("button", "wh-btn", [ST.board ? "Exit 1920 Board" : "1920 Board"], {type: "button", "aria-pressed": ST.board ? "true" : "false"});
    bBoard.addEventListener("click", function () { ST.board = !ST.board; draw(); });
    acts.appendChild(bPause);
    acts.appendChild(bPoll);
    acts.appendChild(bRules);
    if (!isAd && doc.links && doc.links.sitemap) acts.appendChild(h("a", "wh-btn", ["Site map"], {href: doc.links.sitemap}));
    if (isAd && doc.links && doc.links.ad) acts.appendChild(h("a", "wh-btn", ["Full AD page"], {href: doc.links.ad}));
    acts.appendChild(bBoard);
    ctrl.appendChild(acts);
    wrap.appendChild(ctrl);

    // 2. Status banner (never green when core feeds missing/stale/truncated/cached; fresh confirmed down always wins)
    var banState = ev.banState;
    var banHead = ST.failMsg ? ST.failMsg
      : banState === "crit" ? (viewCrit + " critical " + viewTitle.toLowerCase() + " condition" + (viewCrit === 1 ? "" : "s") + " active")
      : banState === "warn" ? (viewWarn + " warning " + viewTitle.toLowerCase() + " condition" + (viewWarn === 1 ? "" : "s") + " active")
      : banState === "ok" ? ("All live " + viewTitle + " feeds current — no wall conditions open")
      : viewCut ? ("Incomplete — " + viewTitle + " inventory was truncated (shown grey, never green)")
      : ("Not current — " + viewTitle + " feed is missing, unread, or stale (shown grey, never green)");
    var banSub = coreFeeds.filter(function (f) { return ((ffById[f.id] || f.fresh) !== "ok" || f.cut || f.cached) && f.why; }).map(function (f) { return f.name + ": " + f.why; }).slice(0, 2).join(" · ");
    var ban = h("div", "wh-ban " + banState, [
      h("span", "tag", [viewCut && banState === "stale" ? "INCOMPLETE" : sevWord(banState)]),
      h("b", "", [banHead]),
      banSub ? h("span", "sub", [banSub]) : null
    ]);
    if (conds.length) {
      var ins = h("button", "wh-btn go", ["Inspect worst"], {type: "button"});
      ins.addEventListener("click", function () { openDrawer("cond", conds[0]); });
      ban.appendChild(ins);
    }
    wrap.appendChild(ban);

    if (optUnread.length) {
      wrap.appendChild(h("div", "wh-ban stale wh-opt-note", [
        h("span", "tag", ["NOT READ"]),
        h("span", "sub", [optUnread.map(function (f) { return f.name + ": " + f.why; }).join(" · ")])
      ]));
    }

    var ad = doc.ad || {};
    var adFeed = viewFeeds.filter(function (f) { return f.id === "adjob"; })[0] || null;
    var adFeedFresh = adFeed ? (ffById[adFeed.id] || adFeed.fresh || "not_read") : "not_read";
    var adStale = !coreFreshOk || !adFeed || adFeedFresh !== "ok";

    // 3. Domain-scoped KPI tiles (never mixing Network and AD in one card set)
    var kpiList;
    if (isAd) {
      var adDcs = ad.dcs || [];
      var adPairs = ad.pairs || [];
      var readDcs = adDcs.filter(function (d) { return !!d.read; }).length;
      var unkDcs = adDcs.filter(function (d) { return !d.read || !d.repl_read; }).length;
      var okPairs = adPairs.filter(function (p) { return p.status === "ok"; }).length;
      var totalPairs = adPairs.length || ad.total_pairs || 0;
      var limH = (doc.limits && doc.limits.ad_repl_hours) || [6, 24];
      var maxLagFailing = !!ad.max_lag_failing || adPairs.some(function (p) {
        return (p.lag_min == null && Number(p.failures || 0) > 0)
          || (p.partitions || []).some(function (pt) { return pt.lag_min == null && Number(pt.failures || 0) > 0; });
      });
      var maxLag = maxLagFailing ? null : ad.max_lag_min;
      var condKpi = (doc.kpis || []).filter(function (k) { return k.id === "conds"; })[0] || {};
      var adKpi = (doc.kpis || []).filter(function (k) { return k.id === "ad"; })[0] || {};
      var lagSpark = (doc.trends || []).map(function (t) { return t.ad_lag_min; }).filter(function (v) { return typeof v === "number" && isFinite(v); });
      var condSt = adStale ? (viewCrit ? "crit" : viewWarn ? "warn" : "stale") : (viewCrit ? "crit" : viewWarn ? "warn" : unkDcs ? "stale" : "ok");
      var replSt = adStale ? "stale"
        : adPairs.some(function (p) { return p.status === "crit"; }) ? "crit"
        : adPairs.some(function (p) { return p.status === "warn"; }) ? "warn"
        : (!ad.read || unkDcs || !adDcs.length || adPairs.some(function (p) { return p.status === "unknown" || p.status === "stale"; })) ? "stale"
        : "ok";
      var dcSt = adStale ? "stale" : (!adDcs.length || readDcs < adDcs.length) ? "stale" : "ok";
      var adIncomplete = !ad.read || unkDcs > 0 || !adDcs.length;
      var rawLagSt = maxLagFailing ? "down"
        : (maxLag === null || maxLag === undefined) ? "stale"
        : maxLag >= limH[1] * 60 ? "down"
        : maxLag >= limH[0] * 60 ? "warn"
        : "up";
      var wfAd = wallFresh();
      var lagEv = (wfAd && typeof wfAd.evaluateMembers === "function")
        ? wfAd.evaluateMembers([{name: "lag", status: rawLagSt}], nowMs, {boardStale: adStale, incomplete: adIncomplete})
        : null;
      var lagSt = lagEv
        ? (lagEv.status === "down" ? "crit" : lagEv.status === "warn" ? "warn" : lagEv.status === "up" ? "ok" : "stale")
        : (adStale || rawLagSt === "stale" ? "stale" : rawLagSt === "down" ? "crit" : rawLagSt === "warn" ? "warn" : adIncomplete ? "stale" : "ok");
      kpiList = [
        {
          id: "conds", label: "Active AD conditions", state: condSt,
          value: (coreFreshOk || curConds.length) ? String(curConds.length) : "Not read",
          sub: (coreFreshOk || curConds.length) ? (viewCrit + " crit · " + viewWarn + " warn" + (unkDcs ? " · " + unkDcs + " unread" : "")) : "No current feed",
          spark: condKpi.spark || []
        },
        {
          id: "ad", label: "AD replication", state: replSt,
          value: adDcs.length ? (adStale ? (okPairs + "/" + totalPairs + "?") : (okPairs + "/" + totalPairs)) : "Not read",
          sub: adDcs.length ? (adDcs.length + " DCs · " + (ad.sites || []).length + " sites (" + readDcs + "/" + adDcs.length + " read)") : "AD report not read",
          spark: adKpi.spark || []
        },
        {
          id: "dcs", label: "DCs read", state: dcSt,
          value: adDcs.length ? (readDcs + "/" + adDcs.length) : "Not read",
          sub: !adDcs.length ? "No AD report" : readDcs === adDcs.length ? "Every DC answered" : ((adDcs.length - readDcs) + " DC unread (grey)"),
          spark: []
        },
        {
          id: "lag", label: "Max replication lag", state: lagSt,
          value: adStale ? "Stale" : maxLagFailing ? "never replicated / failing" : fmtAdLag(maxLag),
          sub: "Limits: warn " + limH[0] + "h · crit " + limH[1] + "h",
          spark: lagSpark
        }
      ];
    } else {
      kpiList = (doc.kpis || []).filter(function (kp) {
        return kp.id === "conds" || kp.id === "nodes" || kp.id === "capacity";
      }).map(function (kp) {
        if (kp.id === "conds") {
          return Object.assign({}, kp, {
            label: "Active network conditions",
            value: coreFreshOk || curConds.length ? String(curConds.length) : "Not read",
            sub: coreFreshOk || curConds.length ? (viewCrit + " crit · " + viewWarn + " warn" + (viewCut ? " · inventory truncated" : "")) : "No current feed",
            state: viewCrit ? "crit" : viewWarn ? "warn" : (coreWholeOk ? "ok" : "stale")
          });
        }
        if (!coreFreshOk && kp.state === "ok") {
          return Object.assign({}, kp, {state: "stale"});
        }
        if (viewCut && kp.id === "nodes" && kp.state === "ok") {
          return Object.assign({}, kp, {state: "stale"});
        }
        return kp;
      });
    }
    var kpis = h("div", "wh-kpis k" + kpiList.length);
    var skin = document.documentElement.getAttribute("data-skin") || "";
    kpiList.forEach(function (kp, idx) {
      var flipped = skin === "metro" && (idx === ST.flipIdx) && conds.length > 0;
      var tile = h("div", "wh-kpi " + (kp.state || "stale") + (flipped ? " flipped" : ""));
      tile.appendChild(h("div", "k", [
        h("span", "", [kp.label || ""]),
        h("span", "st", [kp.state === "ok" ? "OK" : kp.state === "crit" ? "CRIT" : kp.state === "warn" ? "WARN" : "NOT READ"])
      ]));
      tile.appendChild(h("div", "val", [kp.value || "Not read"]));
      var subText = flipped && conds[0] ? ("Worst: " + conds[0].obj + " — " + conds[0].title) : (kp.sub || "");
      tile.appendChild(h("div", "sub", [subText], {title: subText}));
      tile.appendChild(sparkSvg(kp.spark, kp.state));
      kpis.appendChild(tile);
    });
    wrap.appendChild(kpis);

    // 4. Spotlight strip (when >= 1 active condition)
    if (conds.length) {
      if (ST.spotIdx >= conds.length) ST.spotIdx = 0;
      var sc = conds[ST.spotIdx];
      var spot = h("div", "wh-spot");
      spot.appendChild(h("span", "ey", ["Spotlight " + (ST.spotIdx + 1) + "/" + conds.length]));
      spot.appendChild(h("span", "wh-sev " + (sc.last_known ? "stale" : sc.sev), [sc.last_known ? "LAST" : sc.sev.toUpperCase()]));
      var stxt = h("span", "txt", [sc.obj + " — " + sc.title + (sc.val_text ? (" (" + sc.val_text + ")") : "")]);
      stxt.addEventListener("click", function () { openDrawer("cond", sc); });
      spot.appendChild(stxt);
      var sctl = h("div", "ctl");
      var spPrev = h("button", "wh-btn", ["‹"], {type: "button", "aria-label": "Previous spotlight"});
      spPrev.addEventListener("click", function () { ST.spotIdx = (ST.spotIdx - 1 + conds.length) % conds.length; ST.spotTick = 0; draw(); });
      var spNext = h("button", "wh-btn", ["›"], {type: "button", "aria-label": "Next spotlight"});
      spNext.addEventListener("click", function () { ST.spotIdx = (ST.spotIdx + 1) % conds.length; ST.spotTick = 0; draw(); });
      var spP = h("button", "wh-btn", [ST.spotPaused ? "Play" : "Hold"], {type: "button"});
      spP.addEventListener("click", function () { ST.spotPaused = !ST.spotPaused; draw(); });
      sctl.appendChild(spPrev); sctl.appendChild(spNext); sctl.appendChild(spP);
      spot.appendChild(sctl);
      var dw = h("div", "dwell", [h("i")]);
      dw.firstChild.style.width = (ST.spotTick * 10) + "%";
      spot.appendChild(dw);
      wrap.appendChild(spot);
    }

    if (isAd) {
      wrap.appendChild(buildAdMapCard(doc, ad, adStale));
      wrap.appendChild(buildAdReplCard(doc, ad, adStale));
    }

    // 5. Main 2-column grid
    var grid = h("div", "wh-grid");
    var left = h("div", "wh-col");
    var right = h("div", "wh-col");

    // Left: Active wall conditions (Down / Full / Sustained errors)
    var condCard = h("section", "wh-card");
    condCard.appendChild(h("div", "wh-ch", [
      h("h2", "", ["Active wall conditions"]),
      h("span", "cnt", [conds.length + " open · only down, full, and sustained errors"])
    ]));

    // Filter controls (scoped to active view: Network or AD)
    var flt = h("div", "wh-flt");
    var bktSeg = h("div", "wh-seg", [], {role: "group", "aria-label": "Bucket filter"});
    [["all", "All"], ["down", "Down"], ["full", "Full"], ["err", "Sustained"]].forEach(function (pair) {
      var b = h("button", "", [pair[1]], {type: "button", "aria-pressed": ST.bucket === pair[0] ? "true" : "false"});
      b.addEventListener("click", function () { ST.bucket = pair[0]; draw(); });
      bktSeg.appendChild(b);
    });
    var qIn = h("input", "wh-q", [], {type: "search", placeholder: isAd ? "Filter DC, site…" : "Filter host, link, site…", value: ST.query, "aria-label": "Filter conditions"});
    qIn.addEventListener("input", function () { ST.query = qIn.value; draw(); });
    flt.appendChild(bktSeg); flt.appendChild(qIn);
    condCard.appendChild(flt);

    var qLow = (ST.query || "").trim().toLowerCase();
    var shown = conds.filter(function (c) {
      if (ST.bucket !== "all" && c.bucket !== ST.bucket) return false;
      if (qLow && ((c.obj || "") + " " + (c.title || "") + " " + (c.site || "") + " " + (c.detail || "")).toLowerCase().indexOf(qLow) < 0) return false;
      return true;
    });

    var validKeys = Object.create(null);
    conds.forEach(function (c) { validKeys[condKey(c)] = 1; });
    Object.keys(ST.sel).forEach(function (k) { if (!validKeys[k]) delete ST.sel[k]; });

    var pc = portalCopy();
    var copyBar = pc ? pc.createFeedbackBar() : null;
    var selectedConds = function () { return conds.filter(function (c) { return !!ST.sel[condKey(c)]; }); };
    var selCnt = pc && pc.createSelCount ? pc.createSelCount() : null;
    var selClr = pc && pc.createSelClear ? pc.createSelClear() : null;
    var selCue = pc && pc.createSelCue ? pc.createSelCue() : null;
    var copyAllBtn = null;
    var selCtx = {
      shownKeys: function () { return shown.map(condKey); },
      syncDom: function () {
        condCard.querySelectorAll(".wh-row-wrap").forEach(function (w) {
          var cb = w.querySelector("input.srv-sel-cb");
          if (!cb) return;
          var on = !!ST.sel[cb.getAttribute("data-sel-key") || ""];
          cb.checked = on;
          w.classList.toggle("srv-selected", on);
        });
      },
      sync: function () {
        var nsel = selectedConds().length;
        if (selCnt) { selCnt.textContent = nsel + " selected"; selCnt.classList.toggle("has-sel", nsel > 0); }
        if (selClr) selClr.hidden = nsel === 0;
        if (copyAllBtn && copyAllBtn.setSelection) copyAllBtn.setSelection(nsel, shown.length, "condition");
      }
    };
    if (pc) {
      copyAllBtn = (pc.createShareControl || pc.createSplitControl)({
        cls: "pri wh-copy-all", scope: "all", withCount: true, count: shown.length,
        title: "Share shown or selected conditions to Teams (picture card + text)",
        ariaLabel: "Share Network & AD health to Teams",
        isEmpty: function () { return !(selectedConds().length || shown.length); },
        onShare: function (btn, finish) {
          var list = selectedConds();
          if (!list.length) list = shown;
          if (!list.length) { finish(); return Promise.resolve(); }
          var srvs = list.map(function (c) { return condToServer(c, doc.now); }), cx = healthCopyCtx(doc);
          var fmt = pc.formatAllShown(srvs, cx), pic = pc.drawAllShownCard(srvs, cx);
          return (pc.shareToTeams || pc.copyBothRich)({
            plain: fmt.plain, html: fmt.html, canvas: pic.canvas, dataUrl: pic.dataUrl, width: 700,
            alt: "Network & AD health summary card", filename: "health-summary.png",
            button: btn, focusEl: btn, bar: copyBar, onDone: finish
          });
        }
      });
      if (selClr) {
        selClr.addEventListener("click", function () {
          ST.sel = Object.create(null);
          ST.lastSelKey = "";
          selCtx.syncDom();
          selCtx.sync();
        });
      }
      var selBar = h("div", "wh-sel-bar", [copyAllBtn, selCnt, selClr, selCue].filter(Boolean));
      flt.appendChild(selBar);
      selCtx.sync();
    }

    if (!shown.length) {
      condCard.appendChild(h("div", "wh-empty", [
        conds.length ? "No open conditions match the active filter."
          : banState === "ok" ? "No active wall conditions — all watched network and AD checks are within limits."
          : "No active conditions reported because live feeds are not current or not configured yet (see feed pills above)."
      ]));
    } else {
      ["down", "full", "err"].forEach(function (bk) {
        var grp = shown.filter(function (c) { return c.bucket === bk; });
        if (!grp.length) return;
        var sec = h("div", "wh-bkt");
        sec.appendChild(h("div", "wh-bh", [h("b", "", [bucketTitle(bk)]), h("span", "", ["(" + grp.length + ")"])]));
        var lst = h("div", "wh-list");
        grp.forEach(function (c) { lst.appendChild(buildConditionRow(c, now, doc, copyBar, selCtx)); });
        sec.appendChild(lst);
        condCard.appendChild(sec);
      });
    }
    if (copyBar) condCard.appendChild(copyBar);

    var supCnt = (doc.counts && doc.counts.suppressed) || (doc.suppressed || []).length;
    var supBtn = h("button", "wh-btn", ["Inspect suppressed (" + supCnt + ")"], {type: "button"});
    supBtn.addEventListener("click", function () { openDrawer("sup", {}); });
    condCard.appendChild(h("div", "wh-sup", [
      h("span", "", ["Short blips, unmanaged nodes & dependent children behind a down parent stay off the wall."]),
      supBtn
    ]));
    left.appendChild(condCard);

    // Right 1: 4h Trends with limits (domain-scoped)
    var trCard = h("section", "wh-card");
    var trSeg = h("div", "wh-seg", [], {role: "group", "aria-label": "Trend metric"});
    var trOpts = isAd ? [["ad", "AD Lag"]] : [["rtt", "WAN RTT"], ["loss", "Loss"], ["vol", "Volume"]];
    trOpts.forEach(function (p) {
      var b = h("button", "", [p[1]], {type: "button", "aria-pressed": ST.trend === p[0] ? "true" : "false"});
      b.addEventListener("click", function () { ST.trend = p[0]; draw(); });
      trSeg.appendChild(b);
    });
    trCard.appendChild(h("div", "wh-ch", [h("h2", "", ["4h trends with limits"]), h("div", "r", [trSeg])]));
    trCard.appendChild(trendChart(doc, isAd ? adStale : !coreFreshOk));
    right.appendChild(trCard);

    if (!isAd) {
      // Right 2 (Network view only): Monitored estate node squares
      var estCard = h("section", "wh-card");
      var est = doc.estate || [];
      estCard.appendChild(h("div", "wh-ch", [
        h("h2", "", ["Monitored estate"]),
        h("span", "cnt", [est.length ? (est.length + " groups · click any square") : "Not read"])
      ]));
      if (!est.length) {
        var swFeed = (doc.feeds || []).filter(function (f) { return f.id === "swis"; })[0];
        estCard.appendChild(h("div", "wh-empty", ["SolarWinds nodes not read: " + ((swFeed && swFeed.why) || "attach SolarWinds read-only credential.")]));
      } else {
        var egBox = h("div", "wh-est");
        est.slice(0, 8).forEach(function (g) {
          var sqg = h("div", "wh-sqg");
          (g.nodes || []).forEach(function (nd) {
            var sq = h("button", "wh-sq " + (nd.status || "stale"), [], {
              type: "button", title: nd.name + " (" + (nd.status || "stale").toUpperCase() + ")" + (nd.why ? " · " + nd.why : ""),
              "aria-label": nd.name + " " + (nd.status || "stale")
            });
            sq.addEventListener("click", (function (nn) { return function () { openDrawer("node", nn); }; })(nd));
            sqg.appendChild(sq);
          });
          egBox.appendChild(h("div", "wh-eg", [
            h("div", "wh-egh", [
              h("b", "", [g.name]),
              h("span", "cnt", [g.up + "/" + g.total + " up" + (g.down ? " · " + g.down + " down" : "") + (g.warn ? " · " + g.warn + " warn" : "")])
            ]),
            sqg
          ]));
        });
        estCard.appendChild(egBox);
      }
      right.appendChild(estCard);
    }

    // Right 3: Last 4h timeline (domain-scoped)
    var tlCard = h("section", "wh-card");
    var tl = (doc.timeline || []).filter(function (ev) { return isAd ? ev.domain === "ad" : ev.domain !== "ad"; });
    tlCard.appendChild(h("div", "wh-ch", [h("h2", "", ["Last 4 hours timeline"]), h("span", "cnt", [tl.length + " events"])]));
    if (!tl.length) {
      tlCard.appendChild(h("div", "wh-empty", ["No wall conditions opened or cleared in the last 4 hours."]));
    } else {
      var tlBox = h("div", "wh-tl");
      var t0 = now - 4 * 3600;
      tl.slice(0, 10).forEach(function (ev) {
        var st = Math.max(t0, ev.start || t0), en = Math.min(now, ev.end || now);
        var leftPct = ((st - t0) / (4 * 3600)) * 100;
        var widPct = Math.max(2, ((en - st) / (4 * 3600)) * 100);
        var bar = h("div", "bar");
        bar.style.left = leftPct.toFixed(1) + "%";
        bar.style.width = Math.min(100 - leftPct, widPct).toFixed(1) + "%";
        tlBox.appendChild(h("div", "wh-tlr " + (ev.sev || "stale") + (ev.end ? " cleared" : ""), [
          h("span", "nm", [ev.obj || ""], {title: (ev.obj || "") + " — " + (ev.title || "")}),
          h("div", "trk", [bar]),
          h("span", "st", [ev.end ? "cleared" : "open"])
        ]));
      });
      tlCard.appendChild(tlBox);
    }
    right.appendChild(tlCard);

    grid.appendChild(left);
    grid.appendChild(right);
    wrap.appendChild(grid);
    ST.stage.appendChild(wrap);
    if (ST.drawer) renderDrawer();
  }

  document.addEventListener("keydown", function (ev) {
    if (ST.stage && ev.key === "Escape") {
      if (ST.drawer) closeDrawer();
      else if (ST.board) { ST.board = false; draw(); }
    }
  });
  document.addEventListener("portal-look", function () { if (ST.stage && ST.data) draw(); });

  window.SAWallHealth = {
    icon: ICON,
    leave: function () {
      if (!ST.stage) return;
      clearInterval(ST.timer);
      ST.timer = null;
      ST.stage = null;
      ST.loading = false;
      closeDrawer();
      document.documentElement.classList.remove("wh-board");
    },
    render: function (api, stage, mode) {
      var root = document.getElementById("wall");
      if (mode !== "ad" && root && root.getAttribute("data-network-disabled")) {
        this.leave();
        return;
      }
      var entering = !ST.stage;
      ST.api = api;
      ST.stage = stage;
      ST.viewMode = mode === "ad" ? "ad" : "net";
      ST.trend = ST.viewMode === "ad" ? "ad" : "rtt";
      if (root && root.getAttribute("data-health-src")) ST.src = root.getAttribute("data-health-src");
      var qs = new URLSearchParams(location.search);
      if (qs.get("board") === "1") ST.board = true;
      ensureTimer();
      draw();
      if (entering) fetchHealth(false);
    },
    tile: function (A, sevWordFn) {
      var W = A.W();
      var hm = W && W.health ? W.health : {};
      var st = A.areaState("health");
      var c = (hm.counts && hm.counts.crit) || 0, w = (hm.counts && hm.counts.warn) || 0;
      return {
        id: "health", name: "Network & AD health", team: "Network / AD", st: st,
        off: false, n: {crit: c, warn: w},
        big: st === "stale" ? "—" : String((hm.counts && hm.counts.open) || 0),
        unit: st === "stale" ? "not current" : "conditions",
        note: sevWordFn ? sevWordFn(st) : st
      };
    },
    _condToServer: condToServer
  };
})();
