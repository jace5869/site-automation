/* Offline Site map of configured site-code coordinates and WAN links (/portal/sitemap).
   Matches mock/site-map.html across all 10 portal looks, light & dark, 800 / 1280 / 1920 px board.
   Uses bundled Natural Earth 1:110m vector land polygons from static/wall-land.js (window.WALL_LAND) - zero internet.
   Strict CSP: pure DOM/SVG creation only (no HTML string injection or inline style attributes). */
(function () {
  "use strict";
  var SVG_NS = "http://www.w3.org/2000/svg";
  var MAX_LAT = 82;
  var ROOT = document.getElementById("site-map");
  if (!ROOT) return;

  var SRC = ROOT.getAttribute("data-src") || "/portal/api/sitemap";
  var _adAttr = ROOT.getAttribute("data-ad-url");
  var AD_URL = _adAttr === null ? "/portal/ad" : _adAttr;
  var _opsAttr = ROOT.getAttribute("data-ops-url");
  var OPS_URL = _opsAttr === null ? "/portal/ops" : _opsAttr;

  var S = {
    data: null, etag: "", failMsg: "", loading: false, anchor: null, lastSig: "",
    view: "wall", filter: "all", query: "", region: "all",
    cluster: false, wan: true, dimOk: false, board: false,
    tour: false, tourIdx: 0, tourTick: 0,
    zoom: 1.0, cx: 0.0, cy: 0.36, // Mercator normalized [0..1] x [0..1], cx in [-180..180] lon, cy in [0..1]
    selected: null, drawer: null, clusterPop: null,
    sortKey: "status", sortDir: 1, cursor: null, fitted: false, pollLeft: 60
  };
  var DRAG = {on: false, x0: 0, y0: 0, cx0: 0, cy0: 0};
  var MAP_W = 920, MAP_H = 540;

  // 1.162.4 gate: a shared link never carries a token from the address
  function smUrl() {
    return window.SAPortalCopy && window.SAPortalCopy.shareUrl ? window.SAPortalCopy.shareUrl(location.href) : location.origin + location.pathname;
  }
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

  // Mercator projection (normalized world x in [0..1], y in [0..1])
  function latToY(lat) {
    var cl = Math.max(-MAX_LAT, Math.min(MAX_LAT, lat)) * Math.PI / 180;
    return (1 - Math.log(Math.tan(cl) + 1 / Math.cos(cl)) / Math.PI) / 2;
  }
  function yToLat(ny) {
    var n = Math.PI * (1 - 2 * ny);
    return Math.atan(0.5 * (Math.exp(n) - Math.exp(-n))) * 180 / Math.PI;
  }
  function lonToX(lon) { return (lon + 180) / 360; }
  function xToLon(nx) { return nx * 360 - 180; }

  function worldScale() { return Math.min(MAP_W, MAP_H * 1.9) * S.zoom; }
  function toScreen(lat, lon) {
    var sc = worldScale();
    var wx = lonToX(lon), wy = latToY(lat);
    var cx = lonToX(S.cx);
    var dx = wx - cx;
    if (dx > 0.5) dx -= 1;
    if (dx < -0.5) dx += 1;
    return [MAP_W / 2 + dx * sc, MAP_H / 2 + (wy - S.cy) * sc];
  }
  function fromScreen(sx, sy) {
    var sc = worldScale();
    var nx = lonToX(S.cx) + (sx - MAP_W / 2) / sc;
    while (nx < 0) nx += 1;
    while (nx > 1) nx -= 1;
    var ny = Math.max(0.02, Math.min(0.98, S.cy + (sy - MAP_H / 2) / sc));
    return [yToLat(ny), xToLon(nx)];
  }

  function fitBounds(minLat, minLon, maxLat, maxLon) {
    var padLat = Math.max(3, (maxLat - minLat) * 0.25);
    var padLon = Math.max(5, (maxLon - minLon) * 0.25);
    var la1 = Math.max(-MAX_LAT, minLat - padLat), la2 = Math.min(MAX_LAT, maxLat + padLat);
    var lo1 = Math.max(-180, minLon - padLon), lo2 = Math.min(180, maxLon + padLon);
    S.cx = (lo1 + lo2) / 2;
    S.cy = (latToY(la1) + latToY(la2)) / 2;
    var spanX = Math.max(0.015, (lo2 - lo1) / 360);
    var spanY = Math.max(0.015, Math.abs(latToY(la1) - latToY(la2)));
    var base = Math.min(MAP_W, MAP_H * 1.9);
    var zx = (MAP_W * 0.84) / (spanX * base);
    var zy = (MAP_H * 0.80) / (spanY * base);
    S.zoom = Math.max(1.0, Math.min(18.0, Math.min(zx, zy)));
  }

  function fitAllPlaced() {
    var pts = ((S.data && S.data.sites) || []).filter(function (s) { return s.placed && s.lat !== null && s.lon !== null; });
    if (!pts.length) { S.cx = 0; S.cy = 0.38; S.zoom = 1.0; return; }
    var lats = pts.map(function (p) { return p.lat; }), lons = pts.map(function (p) { return p.lon; });
    fitBounds(Math.min.apply(null, lats), Math.min.apply(null, lons), Math.max.apply(null, lats), Math.max.apply(null, lons));
  }

  function fmtAge(sec) {
    if (sec === null || sec === undefined || isNaN(sec)) return "not read";
    sec = Math.max(0, Math.floor(sec));
    if (sec < 60) return sec + "s ago";
    if (sec < 3600) return Math.floor(sec / 60) + "m ago";
    return Math.floor(sec / 3600) + "h " + Math.floor((sec % 3600) / 60) + "m ago";
  }
  function statusWord(st, lastDown) {
    if (st === "crit") return "CRITICAL";
    if (st === "warn") return "WARNING";
    if (st === "ok") return "OK";
    return lastDown ? "STALE (LAST DOWN)" : "NOT CURRENT";
  }
  function statusRank(st) { return st === "crit" ? 0 : st === "warn" ? 1 : st === "stale" ? 2 : 3; }

  // 1.141.1: normalize coordinate source label to "settings", "SolarWinds", or "none"
  function coordSourceKind(s) {
    if (!s || !s.placed) return "none";
    if (s.coord_source_kind) return String(s.coord_source_kind);
    var src = String(s.coord_source || "").toLowerCase();
    if (!src) return "none";
    if (src.indexOf("portal_site_map_coords") >= 0 || src.indexOf("site_places") >= 0 || src === "settings") return "settings";
    return "SolarWinds";
  }
  function coordSourceDetail(s) {
    var kind = coordSourceKind(s);
    if (kind === "none") return "none";
    var raw = s && s.coord_source ? String(s.coord_source) : "";
    return raw && raw.toLowerCase() !== kind.toLowerCase() ? (kind + " (" + raw + ")") : kind;
  }

  function wallFresh() { return (typeof window !== "undefined" && window.SAWallFresh) || null; }
  function monoNow() {
    var wf = wallFresh();
    if (wf && typeof wf.monoNowMs === "function") return wf.monoNowMs();
    return (typeof performance !== "undefined" && performance && typeof performance.now === "function") ? performance.now() : Date.now();
  }
  function mapNowMs(doc) {
    if (S.anchor && typeof S.anchor.nowMs === "function") return S.anchor.nowMs();
    var wf = wallFresh();
    var sMs = wf && typeof wf.serverNowMs === "function" ? wf.serverNowMs(doc) : (doc && doc.now != null ? Number(doc.now) * 1000 : null);
    return (sMs != null && isFinite(sMs)) ? sMs : Date.now();
  }
  function evalMap(doc) {
    var wf = wallFresh();
    if (wf && typeof wf.evaluateSiteMap === "function") {
      return wf.evaluateSiteMap(doc, mapNowMs(doc), {failMsg: S.failMsg, anchor: S.anchor});
    }
    var rawSites = (doc && Array.isArray(doc.sites)) ? doc.sites : [];
    var rawLinks = (doc && Array.isArray(doc.links)) ? doc.links : [];
    var rawFeed = (doc && doc.feed) ? doc.feed : {};
    var isCut = !!(doc && (doc.cut || rawFeed.cut));
    var sites = rawSites.map(function (s) {
      var cp = {};
      if (s) Object.keys(s).forEach(function (k) { cp[k] = s[k]; });
      cp.status = "stale";
      return cp;
    });
    var links = rawLinks.map(function (lk) {
      var cp = {};
      if (lk) Object.keys(lk).forEach(function (k) { cp[k] = lk[k]; });
      cp.status = "stale";
      return cp;
    });
    var placed = sites.filter(function (s) { return s.placed; }).length;
    return {
      state: "stale",
      feed: S.failMsg ? {fresh: "stale", why: S.failMsg} : {fresh: "stale", why: rawFeed.why || "Freshness model unavailable"},
      counts: {all: sites.length, placed: placed, unplaced: sites.length - placed, crit: 0, warn: 0, stale: sites.length, ok: 0},
      sites: sites,
      allSites: sites,
      links: links,
      isCut: isCut,
      feedExpired: true,
      feedIncomplete: true,
      sig: "stale|" + sites.length + "|" + (S.failMsg ? 1 : 0)
    };
  }

  function filteredSites(allSites) {
    var list = Array.isArray(allSites) ? allSites : ((S.data && S.data.sites) || []);
    var q = (S.query || "").trim().toLowerCase();
    return list.filter(function (s) {
      if (S.filter === "unplaced" && s.placed) return false;
      if (S.filter === "crit" && s.status !== "crit" && !(s.last_down > 0)) return false;
      if (S.filter !== "all" && S.filter !== "unplaced" && S.filter !== "crit" && s.status !== S.filter) return false;
      if (q && ((s.name || "") + " " + (s.region || "") + " " + coordSourceKind(s) + " " + (s.coord_source || "") + " " + (s.unplaced_why || "")).toLowerCase().indexOf(q) < 0) return false;
      return true;
    });
  }

  function fetchMap(force) {
    if (S.loading) return;
    S.loading = true;
    var sentMono = monoNow();
    var url = SRC + (force ? "?poll=now" : "");
    var hd = {Accept: "application/json"};
    if (S.etag && !force) hd["If-None-Match"] = S.etag;
    fetch(url, {headers: hd, credentials: "same-origin", cache: "no-store"}).then(function (res) {
      if (res.status === 304) return null;
      if (!res.ok) throw new Error("HTTP " + res.status);
      S.etag = (res.headers && res.headers.get && res.headers.get("ETag")) || "";
      return res.json();
    }).then(function (doc) {
      S.loading = false;
      S.failMsg = "";
      if (doc) {
        S.data = doc;
        var wf = wallFresh();
        if (wf && typeof wf.monotonicAnchor === "function") {
          S.anchor = wf.monotonicAnchor(doc, sentMono, S.anchor);
        } else {
          var sMs = doc.now != null ? Number(doc.now) * 1000 : null;
          S.anchor = {
            sentMonoMs: sentMono,
            serverNowMs: isFinite(sMs) ? sMs : null,
            nowMs: function () { return (sMs != null && isFinite(sMs)) ? sMs + Math.max(0, monoNow() - sentMono) : Date.now(); }
          };
        }
        S.pollLeft = Math.max(15, Number(doc.poll) || 60);
        if (!S.fitted) { S.fitted = true; fitAllPlaced(); }
      }
      render();
    }).catch(function (err) {
      S.loading = false;
      // 1.138.0: keep the last map visible while the poll timer retries.
      S.etag = "";
      S.failMsg = "Site map feed unreachable: " + (err && err.message ? err.message : "network error");
      render();
    });
  }

  function copyText(txt, msgEl) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(txt).then(function () {
        if (msgEl) msgEl.textContent = "Copied to clipboard - press Ctrl+V in Teams.";
      }, function () {
        if (msgEl) msgEl.textContent = "Clipboard blocked - copy manually.";
      });
    } else if (msgEl) {
      msgEl.textContent = "Clipboard API unavailable.";
    }
  }

  function orderSiteObjects(list, siteOrder) {
    var order = Array.isArray(siteOrder) && siteOrder.length ? siteOrder.map(function (x) { return String(x || "").toLowerCase(); }) : ["xa01", "xb02", "xc", "xd"];
    var keyOf = function (s) {
      var low = String((s && (s.id || s.name)) || "").trim().toLowerCase();
      if (!low || low === "??") return [2, 0, "??"];
      for (var i = 0; i < order.length; i++) {
        if (low === order[i] || low.indexOf(order[i]) === 0) return [0, i, low];
      }
      return [1, 0, low];
    };
    return (list || []).slice().sort(function (a, b) {
      var ka = keyOf(a), kb = keyOf(b);
      if (ka[0] !== kb[0]) return ka[0] - kb[0];
      if (ka[1] !== kb[1]) return ka[1] - kb[1];
      return ka[2].localeCompare(kb[2]);
    });
  }

  // Distinct Neon F callout box + anchor pin (color + shape + glyph + dashed grey for stale/unknown/0-node)
  function pinGroup(site, x, y, boxRect) {
    var note = site.node_note || (site.up + " of " + site.nodes + " nodes up" + (site.last_down ? (", " + site.last_down + " last down") : ""));
    var isStaleOrEmpty = site.status === "stale" || !site.nodes;
    var effSt = isStaleOrEmpty && site.status !== "crit" && site.status !== "warn" ? "stale" : site.status;
    var g = sv("g", {class: "sm-pin sm-callout st-" + effSt + (S.dimOk && effSt === "ok" ? " dim" : "") + (S.selected === site.id ? " is-sel" : ""),
      tabindex: "0", role: "button",
      "aria-label": site.name + " " + statusWord(effSt, site.last_down) + ", " + note});
    g.appendChild(sv("title", {}, [site.name.toUpperCase() + " \u00b7 " + note]));

    if (boxRect) {
      var bx = boxRect.l, by = boxRect.t, bw = boxRect.r - boxRect.l, bh = boxRect.b - boxRect.t;
      var cxEdge = Math.max(bx, Math.min(bx + bw, x));
      var cyEdge = Math.max(by, Math.min(by + bh, y));
      g.appendChild(sv("line", {x1: x.toFixed(1), y1: y.toFixed(1), x2: cxEdge.toFixed(1), y2: cyEdge.toFixed(1), class: "sm-leader st-" + effSt}));
      var rectAttrs = {x: bx.toFixed(1), y: by.toFixed(1), width: bw.toFixed(1), height: bh.toFixed(1), rx: 5, class: "sm-callout-box st-" + effSt};
      if (isStaleOrEmpty && effSt === "stale") rectAttrs["stroke-dasharray"] = "3 2";
      g.appendChild(sv("rect", rectAttrs));
      var codeTxt = String(site.name || site.id || "").toUpperCase().slice(0, 6);
      var statGlyph = effSt === "crit" ? ("\u2715" + (site.down || "!")) : effSt === "warn" ? ("\u25b2" + (site.warn || "!")) : effSt === "ok" ? "\u2713" : (site.last_down ? ("?!" + site.last_down) : "?");
      g.appendChild(sv("text", {x: (bx + 7).toFixed(1), y: (by + bh / 2 + 0.5).toFixed(1), class: "sm-callout-code"}, [codeTxt]));
      g.appendChild(sv("text", {x: (bx + bw - 7).toFixed(1), y: (by + bh / 2 + 0.5).toFixed(1), class: "sm-callout-st st-" + effSt}, [statGlyph]));
    }

    if (effSt === "crit") {
      g.appendChild(sv("circle", {cx: x, cy: y, r: 9, fill: "none", stroke: "var(--critical)", "stroke-width": 1.8, class: "sm-pulse"}));
      g.appendChild(sv("circle", {cx: x, cy: y, r: 5.5, fill: "var(--critical)", stroke: "var(--card-solid,var(--card))", "stroke-width": 1.5}));
    } else if (effSt === "warn") {
      g.appendChild(sv("circle", {cx: x, cy: y, r: 5.2, fill: "var(--warning)", stroke: "var(--card-solid,var(--card))", "stroke-width": 1.5}));
    } else if (effSt === "stale") {
      g.appendChild(sv("circle", {cx: x, cy: y, r: 5, fill: "var(--card-solid,var(--card))", stroke: "var(--unknown)", "stroke-width": 1.8, "stroke-dasharray": "2.5 2"}));
    } else {
      g.appendChild(sv("circle", {cx: x, cy: y, r: 4.8, fill: "var(--ok)", stroke: "var(--card-solid,var(--card))", "stroke-width": 1.5}));
    }
    if (S.selected === site.id) {
      g.appendChild(sv("circle", {cx: x, cy: y, r: 10.5, fill: "none", stroke: "var(--accent)", "stroke-width": 2}));
    }
    g.addEventListener("click", function (ev) { ev.stopPropagation(); S.selected = site.id; S.drawer = {kind: "site", item: site}; S.clusterPop = null; S.tour = false; render(); });
    g.addEventListener("keydown", function (ev) { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); S.selected = site.id; S.drawer = {kind: "site", item: site}; render(); } });
    return g;
  }

  // Spatial clustering (22px merge radius so callouts fan out cleanly without losing coincidental sites)
  function buildClusters(placed) {
    var items = placed.map(function (s) { var p = toScreen(s.lat, s.lon); return {site: s, x: p[0], y: p[1]}; });
    if (!S.cluster) return items.map(function (it) { return {x: it.x, y: it.y, items: [it.site]}; });
    var R2 = 22 * 22;
    var clusters = [];
    items.forEach(function (it) {
      var hit = null;
      for (var i = 0; i < clusters.length; i++) {
        var dx = clusters[i].x - it.x, dy = clusters[i].y - it.y;
        if (dx * dx + dy * dy <= R2) { hit = clusters[i]; break; }
      }
      if (!hit) clusters.push({x: it.x, y: it.y, items: [it.site]});
      else {
        var n = hit.items.length;
        hit.x = (hit.x * n + it.x) / (n + 1);
        hit.y = (hit.y * n + it.y) / (n + 1);
        hit.items.push(it.site);
      }
    });
    return clusters;
  }

  function clusterGroup(cl) {
    var g = sv("g", {class: "sm-pin", tabindex: "0", role: "button", "aria-label": cl.items.length + " sites clustered"});
    var r = 14, cx = cl.x, cy = cl.y;
    g.appendChild(sv("circle", {cx: cx, cy: cy, r: r, fill: "var(--card-solid,var(--card))", stroke: "var(--edge)", "stroke-width": 1.5}));
    // Multi-segment status ring
    var cnt = {crit: 0, warn: 0, stale: 0, ok: 0};
    cl.items.forEach(function (s) { cnt[s.status] = (cnt[s.status] || 0) + 1; });
    var tot = cl.items.length, circ = 2 * Math.PI * r, off = 0;
    [["crit", "var(--critical)"], ["warn", "var(--warning)"], ["stale", "var(--unknown)"], ["ok", "var(--ok)"]].forEach(function (pair) {
      var k = pair[0], col = pair[1];
      if (!cnt[k]) return;
      var len = (cnt[k] / tot) * circ;
      g.appendChild(sv("circle", {
        cx: cx, cy: cy, r: r, fill: "none", stroke: col, "stroke-width": 3.5,
        "stroke-dasharray": len.toFixed(1) + " " + circ.toFixed(1),
        "stroke-dashoffset": (-off).toFixed(1),
        transform: "rotate(-90 " + cx.toFixed(1) + " " + cy.toFixed(1) + ")"
      }));
      off += len;
    });
    g.appendChild(sv("text", {x: cx, y: cy, class: "sm-cl-lbl"}, [String(tot)]));
    g.addEventListener("click", function (ev) {
      ev.stopPropagation();
      S.clusterPop = {x: Math.min(MAP_W - 230, Math.max(10, cx + 16)), y: Math.min(MAP_H - 180, Math.max(10, cy - 20)), items: cl.items};
      render();
    });
    return g;
  }

  function buildMapCanvas(sites, links, allEvaluatedSites) {
    var wrap = h("div", "sm-mapwrap" + (DRAG.on ? " drag" : ""));
    var svg = sv("svg", {class: "sm-svg", viewBox: "0 0 " + MAP_W + " " + MAP_H, role: "img", "aria-label": "Site map"});

    // 1. Graticule
    var step = S.zoom >= 5 ? 10 : S.zoom >= 2.2 ? 20 : 30;
    for (var lon = -180; lon <= 180; lon += step) {
      var p1 = toScreen(MAX_LAT, lon), p2 = toScreen(-MAX_LAT, lon);
      if (p1[0] >= -20 && p1[0] <= MAP_W + 20) {
        svg.appendChild(sv("line", {x1: p1[0].toFixed(1), y1: 0, x2: p2[0].toFixed(1), y2: MAP_H, class: "sm-grat"}));
        svg.appendChild(sv("text", {x: (p1[0] + 3).toFixed(1), y: 12, class: "sm-grat-lbl"}, [lon + "°"]));
      }
    }
    for (var lat = -60; lat <= 75; lat += step) {
      var pl = toScreen(lat, -180);
      if (pl[1] >= -10 && pl[1] <= MAP_H + 10) {
        svg.appendChild(sv("line", {x1: 0, y1: pl[1].toFixed(1), x2: MAP_W, y2: pl[1].toFixed(1), class: "sm-grat"}));
        svg.appendChild(sv("text", {x: 4, y: (pl[1] - 3).toFixed(1), class: "sm-grat-lbl"}, [lat + "°"]));
      }
    }

    // 2. Bundled offline Natural Earth land rings (window.WALL_LAND from static/wall-land.js)
    var land = window.WALL_LAND || [];
    var dParts = [];
    for (var i = 0; i < land.length; i++) {
      var ring = land[i];
      if (!ring || ring.length < 4) continue;
      var seg = "", prevX = null;
      for (var j = 0; j < ring.length; j += 2) {
        var pt = toScreen(ring[j + 1], ring[j]);
        var cmd = (j === 0 || (prevX !== null && Math.abs(pt[0] - prevX) > MAP_W * 0.45)) ? "M" : "L";
        seg += cmd + pt[0].toFixed(1) + "," + pt[1].toFixed(1);
        prevX = pt[0];
      }
      dParts.push(seg + "Z");
    }
    if (dParts.length) svg.appendChild(sv("path", {d: dParts.join(" "), class: "sm-land"}));

    // 3. Curved WAN links between placed sites
    var byId = {};
    sites.forEach(function (s) { if (s.placed) byId[s.id] = s; });
    if (S.wan) {
      (links || []).forEach(function (lk) {
        var sa = byId[lk.a], sb = byId[lk.b];
        if (!sa || !sb) return;
        var pa = toScreen(sa.lat, sa.lon), pb = toScreen(sb.lat, sb.lon);
        var mx = (pa[0] + pb[0]) / 2, my = (pa[1] + pb[1]) / 2 - Math.min(36, Math.hypot(pb[0] - pa[0], pb[1] - pa[1]) * 0.16);
        var path = sv("path", {
          d: "M" + pa[0].toFixed(1) + "," + pa[1].toFixed(1) + " Q" + mx.toFixed(1) + "," + my.toFixed(1) + " " + pb[0].toFixed(1) + "," + pb[1].toFixed(1),
          class: "sm-link " + (lk.status || "stale")
        });
        path.addEventListener("click", function (ev) { ev.stopPropagation(); S.drawer = {kind: "link", item: lk}; render(); });
        svg.appendChild(path);
        if (lk.status === "crit") {
          svg.appendChild(sv("text", {x: mx.toFixed(1), y: (my - 3).toFixed(1), class: "sm-wandown"}, ["DOWN"]));
        }
      });
    }

    // 4. Neon F Site Callouts & Clusters with collision-avoiding placement
    var calloutLayer = sv("g", {class: "sm-callout-layer"});
    var placed = sites.filter(function (s) { return s.placed && s.lat !== null && s.lon !== null; });
    var clusters = buildClusters(placed);
    var placedBoxes = [];
    var cw = 76, ch = 22;
    var offsets = [
      [14, -26], [14, 8], [-90, -26], [-90, 8],
      [14, -50], [-90, -50], [14, 32], [-90, 32],
      [42, -26], [-118, -26]
    ];
    clusters.forEach(function (cl) {
      if (cl.items.length > 1) {
        calloutLayer.appendChild(clusterGroup(cl));
      } else {
        var s = cl.items[0];
        var chosen = null;
        for (var oi = 0; oi < offsets.length; oi++) {
          var bx = Math.max(6, Math.min(MAP_W - cw - 6, cl.x + offsets[oi][0]));
          var by = Math.max(6, Math.min(MAP_H - ch - 6, cl.y + offsets[oi][1]));
          var cand = {l: bx, r: bx + cw, t: by, b: by + ch};
          var clash = placedBoxes.some(function (b) { return cand.l < b.r + 3 && b.l < cand.r + 3 && cand.t < b.b + 3 && b.t < cand.b + 3; });
          if (!clash) { chosen = cand; break; }
        }
        if (!chosen) {
          var fx = Math.max(6, Math.min(MAP_W - cw - 6, cl.x + 12));
          var fy = Math.max(6, Math.min(MAP_H - ch - 6, cl.y - 24));
          chosen = {l: fx, r: fx + cw, t: fy, b: fy + ch};
        }
        placedBoxes.push(chosen);
        calloutLayer.appendChild(pinGroup(s, cl.x, cl.y, chosen));
      }
    });
    svg.appendChild(calloutLayer);

    // Interactions: drag pan, wheel zoom, cursor lat/lon
    svg.addEventListener("mousedown", function (ev) {
      if (ev.button !== 0) return;
      DRAG = {on: true, x0: ev.clientX, y0: ev.clientY, cx0: S.cx, cy0: S.cy};
      S.clusterPop = null; S.tour = false;
      wrap.classList.add("drag");
    });
    svg.addEventListener("mousemove", function (ev) {
      var rect = svg.getBoundingClientRect();
      var sx = (ev.clientX - rect.left) * (MAP_W / Math.max(1, rect.width));
      var sy = (ev.clientY - rect.top) * (MAP_H / Math.max(1, rect.height));
      if (DRAG.on) {
        var sc = worldScale();
        var dx = (ev.clientX - DRAG.x0) * (MAP_W / Math.max(1, rect.width));
        var dy = (ev.clientY - DRAG.y0) * (MAP_H / Math.max(1, rect.height));
        S.cx = DRAG.cx0 - (dx / sc) * 360;
        while (S.cx > 180) S.cx -= 360;
        while (S.cx < -180) S.cx += 360;
        S.cy = Math.max(0.08, Math.min(0.92, DRAG.cy0 - dy / sc));
        render();
      } else {
        var ll = fromScreen(sx, sy);
        S.cursor = ll;
        var curEl = wrap.querySelector(".sm-cursor");
        if (curEl) curEl.textContent = ll[0].toFixed(2) + "°, " + ll[1].toFixed(2) + "° · " + S.zoom.toFixed(1) + "×";
      }
    });
    svg.addEventListener("wheel", function (ev) {
      ev.preventDefault();
      S.tour = false; S.clusterPop = null;
      var factor = ev.deltaY < 0 ? 1.25 : 0.8;
      S.zoom = Math.max(1.0, Math.min(20.0, S.zoom * factor));
      render();
    }, {passive: false});
    svg.addEventListener("click", function () { if (S.clusterPop) { S.clusterPop = null; render(); } });

    wrap.appendChild(svg);

    if (!placed.length) {
      var msg = (S.data && S.data.sites && S.data.sites.length)
        ? "No sites match this filter."
        : "Add coordinates in portal_site_map_coords.";
      wrap.appendChild(h("div", "sm-map-empty", [h("span", "", [msg])]));
    }

    // Zoom controls
    var zIn = h("button", "", ["+"], {type: "button", title: "Zoom in", "aria-label": "Zoom in"});
    zIn.addEventListener("click", function () { S.zoom = Math.min(20, S.zoom * 1.4); render(); });
    var zOut = h("button", "", ["−"], {type: "button", title: "Zoom out", "aria-label": "Zoom out"});
    zOut.addEventListener("click", function () { S.zoom = Math.max(1, S.zoom / 1.4); render(); });
    var zFit = h("button", "", ["⤢"], {type: "button", title: "Fit placed sites", "aria-label": "Fit all sites"});
    zFit.addEventListener("click", function () { S.region = "all"; fitAllPlaced(); render(); });
    wrap.appendChild(h("div", "sm-zoom", [zIn, zOut, zFit]));

    // Dynamic scale bar (km at center latitude)
    var latRad = Math.abs(yToLat(S.cy)) * Math.PI / 180;
    var kmPerPx = (40075 * Math.cos(latRad)) / Math.max(1, worldScale());
    var niceKm = [10, 25, 50, 100, 250, 500, 1000, 2500, 5000].filter(function (k) { return k / kmPerPx >= 48 && k / kmPerPx <= 150; })[0] || Math.round(80 * kmPerPx);
    var barPx = Math.max(36, Math.min(150, Math.round(niceKm / Math.max(0.01, kmPerPx))));
    var scBar = h("div", "sm-scale-bar");
    scBar.style.width = barPx + "px";
    wrap.appendChild(h("div", "sm-scale", [h("span", "", [niceKm + " km (" + Math.round(niceKm * 0.621) + " mi)"]), scBar]));

    // Cursor readout pill
    wrap.appendChild(h("div", "sm-cursor", [
      S.cursor ? (S.cursor[0].toFixed(2) + "°, " + S.cursor[1].toFixed(2) + "° · " + S.zoom.toFixed(1) + "×")
        : ("Center " + yToLat(S.cy).toFixed(1) + "°, " + S.cx.toFixed(1) + "° · " + S.zoom.toFixed(1) + "×")
    ]));

    // Minimap overview inset
    var mw = 140, mh = 74;
    var msvg = sv("svg", {viewBox: "0 0 " + mw + " " + mh, "aria-hidden": "true"});
    placed.forEach(function (s) {
      var mx = lonToX(s.lon) * mw, my = latToY(s.lat) * mh;
      var col = s.status === "crit" ? "var(--critical)" : s.status === "warn" ? "var(--warning)" : s.status === "ok" ? "var(--ok)" : "var(--unknown)";
      msvg.appendChild(sv("circle", {cx: mx.toFixed(1), cy: my.toFixed(1), r: 2, fill: col}));
    });
    var vw = Math.min(mw, (MAP_W / worldScale()) * mw);
    var vh = Math.min(mh, (MAP_H / worldScale()) * mh);
    var vx = Math.max(0, Math.min(mw - vw, lonToX(S.cx) * mw - vw / 2));
    var vy = Math.max(0, Math.min(mh - vh, S.cy * mh - vh / 2));
    msvg.appendChild(sv("rect", {x: vx.toFixed(1), y: vy.toFixed(1), width: vw.toFixed(1), height: vh.toFixed(1),
      fill: "none", stroke: "var(--accent)", "stroke-width": 1.3}));
    wrap.appendChild(h("div", "sm-mini", [msvg]));

    // Cluster popover (always resolve against freshly evaluated sites; drop disappeared sites)
    if (S.clusterPop) {
      var evalById = Object.create(null);
      (allEvaluatedSites || sites || []).forEach(function (es) {
        if (es && es.id != null) evalById[String(es.id)] = es;
      });
      var popItems = [];
      (S.clusterPop.items || []).forEach(function (oldSt) {
        if (!oldSt || oldSt.id == null) return;
        var cur = evalById[String(oldSt.id)];
        if (cur) popItems.push(cur);
      });
      if (!popItems.length) {
        S.clusterPop = null;
      } else {
        S.clusterPop.items = popItems;
        var pop = h("div", "sm-pop on");
        pop.style.left = S.clusterPop.x + "px";
        pop.style.top = S.clusterPop.y + "px";
        var zBtn = h("button", "sm-btn", ["Zoom in"], {type: "button"});
        zBtn.addEventListener("click", function () {
          var its = popItems;
          var lats = its.map(function (x) { return x.lat; }), lons = its.map(function (x) { return x.lon; });
          fitBounds(Math.min.apply(null, lats), Math.min.apply(null, lons), Math.max.apply(null, lats), Math.max.apply(null, lons));
          S.zoom = Math.min(20, Math.max(S.zoom, 4));
          S.clusterPop = null; render();
        });
        pop.appendChild(h("div", "sm-pop-h", [h("span", "", [popItems.length + " clustered sites"]), zBtn]));
        popItems.forEach(function (st) {
          var it = h("button", "sm-pop-item", [
            h("span", "", [st.name]),
            h("span", "sm-badge " + st.status, [statusWord(st.status, st.last_down)])
          ], {type: "button"});
          it.addEventListener("click", function () { S.selected = st.id; S.drawer = {kind: "site", item: st}; S.clusterPop = null; render(); });
          pop.appendChild(it);
        });
        wrap.appendChild(pop);
      }
    }
    return wrap;
  }

  function buildFallbackTable(sites) {
    var rows = sites.slice();
    var k = S.sortKey, dir = S.sortDir;
    rows.sort(function (a, b) {
      var av, bv;
      if (k === "status") { av = statusRank(a.status); bv = statusRank(b.status); }
      else if (k === "name") { av = a.name.toLowerCase(); bv = b.name.toLowerCase(); }
      else if (k === "source") { av = coordSourceKind(a).toLowerCase(); bv = coordSourceKind(b).toLowerCase(); }
      else if (k === "nodes") { av = a.down * 10000 - a.nodes; bv = b.down * 10000 - b.nodes; }
      else if (k === "rtt") { av = a.rtt === null ? -1 : a.rtt; bv = b.rtt === null ? -1 : b.rtt; }
      else if (k === "loss") { av = a.loss === null ? -1 : a.loss; bv = b.loss === null ? -1 : b.loss; }
      else { av = a.wan_util || 0; bv = b.wan_util || 0; }
      return av < bv ? -dir : av > bv ? dir : 0;
    });
    // 1.141.1: dedicated Source column (settings / SolarWinds / none) in list view
    var cols = [["name", "Site"], ["status", "Status"], ["coord", "Lat / Lon"], ["source", "Source"], ["nodes", "Nodes (Up/Down)"],
      ["util", "WAN Util"], ["rtt", "RTT"], ["loss", "Loss"], ["issues", "Active issues"]];
    var trH = h("tr");
    cols.forEach(function (c) {
      var th = h("th", "", [c[1] + (S.sortKey === c[0] ? (S.sortDir > 0 ? " ▲" : " ▼") : "")]);
      if (c[0] !== "coord" && c[0] !== "issues") {
        th.addEventListener("click", function () {
          if (S.sortKey === c[0]) S.sortDir = -S.sortDir;
          else { S.sortKey = c[0]; S.sortDir = 1; }
          render();
        });
      }
      trH.appendChild(th);
    });
    var tb = h("tbody");
    if (!rows.length) {
      tb.appendChild(h("tr", "", [h("td", "", ["No sites match the active filter."], {colspan: 9})]));
    } else {
      rows.forEach(function (s) {
        var srcKind = coordSourceKind(s);
        var tr = h("tr", "", [
          h("td", "", [h("b", "", [s.name])]),
          h("td", "", [h("span", "sm-badge " + s.status, [statusWord(s.status, s.last_down)])]),
          h("td", "mono", [s.placed ? (s.lat.toFixed(3) + ", " + s.lon.toFixed(3)) : ("Unplaced — " + (s.unplaced_why || "no coords"))]),
          h("td", "", [h("span", "sm-src " + srcKind.toLowerCase(), [srcKind], {title: coordSourceDetail(s)})]),
          h("td", "mono", [s.node_note || (s.up + "/" + s.nodes + (s.down ? " (" + s.down + " down)" : "") + (s.last_down ? " (" + s.last_down + " last down)" : ""))]),
          h("td", "mono", [s.wan_util == null ? "Not read" : s.wan_util + "%"]),
          h("td", "mono", [s.rtt != null ? (s.rtt + " ms") : "—"]),
          h("td", "mono", [s.loss != null ? (s.loss + "%") : "—"]),
          h("td", "", [(s.issues && s.issues.length) ? s.issues.slice(0, 2).map(function (i) { return i.obj + ": " + i.why; }).join("; ") : "—"])
        ]);
        tr.addEventListener("click", function () { S.selected = s.id; S.drawer = {kind: "site", item: s}; render(); });
        tb.appendChild(tr);
      });
    }
    return h("div", "sm-tbl-wrap", [h("table", "sm-tbl", [h("thead", "", [trH]), tb])]);
  }

  function renderDrawer(ev) {
    var back = document.getElementById("sm-back");
    if (!back) {
      back = h("div", "sm-back", [], {id: "sm-back", role: "dialog", "aria-modal": "true"});
      back.addEventListener("click", function (ev) { if (ev.target === back) { S.drawer = null; renderDrawer(); } });
      document.body.appendChild(back);
    }
    clear(back);
    if (!S.drawer) { back.classList.remove("on"); return; }
    back.classList.add("on");
    var k = S.drawer.kind, it = S.drawer.item, doc = S.data || {};
    var curEv = ev || (S.data ? evalMap(S.data) : null);
    var found = false;
    if (curEv && it && it.id != null) {
      var pool = k === "site"
        ? (curEv.sites || []).concat(curEv.allSites || [])
        : (curEv.links || []);
      for (var pi = 0; pi < pool.length; pi++) {
        if (pool[pi] && pool[pi].id === it.id) { it = pool[pi]; found = true; break; }
      }
    }
    if (!found) {
      if (k === "site" && it && S.selected === it.id) S.selected = null;
      S.drawer = null;
      back.classList.remove("on");
      return;
    }
    S.drawer.item = it;
    var drw = h("div", "sm-drw");
    var xBtn = h("button", "sm-drw-x", ["×"], {type: "button", "aria-label": "Close drawer"});
    xBtn.addEventListener("click", function () { S.drawer = null; renderDrawer(); });
    drw.appendChild(h("div", "sm-drw-h", [
      h("h3", "", [k === "site" ? it.name : ("WAN Link: " + it.a + " ↔ " + it.b)]),
      h("span", "sm-badge " + (it.status || "stale"), [statusWord(it.status, it.last_down)]),
      xBtn
    ]));

    var kv = h("dl", "sm-kv");
    function addKV(label, val) { kv.appendChild(h("dt", "", [label])); kv.appendChild(h("dd", "", [String(val)])); }
    var teams = "";

    if (k === "site") {
      addKV("Status", statusWord(it.status, it.last_down));
      addKV("Placement", it.placed ? (it.lat.toFixed(4) + "°, " + it.lon.toFixed(4) + "°") : ("Unplaced — " + (it.unplaced_why || "no coordinates")));
      // 1.141.1: explicit coordinate source (settings / SolarWinds / none) in site details
      addKV("Coordinate source", coordSourceDetail(it));
      addKV("Region", it.region || "—");
      addKV("Nodes", it.node_note || (it.up + " up / " + it.down + " down" + (it.last_down ? " (+" + it.last_down + " last down)" : "") + " / " + it.warn + " warn / " + it.stale + " stale (of " + it.nodes + ")"));
      if (typeof it.network_nodes === "number" && it.network_nodes > 0) {
        addKV("Network equipment", it.network_nodes + " (" + (it.network_up || 0) + " up" + (it.network_down ? ", " + it.network_down + " down" : "") + (it.network_warn ? ", " + it.network_warn + " warn" : "") + ") · " + (it.service_nodes != null ? it.service_nodes : Math.max(0, (it.nodes || 0) - it.network_nodes)) + " service nodes");
      }
      addKV("WAN", (it.wan_down ? (it.wan_down + " link down · ") : "") + "Max util " + (it.wan_util == null ? "not read" : it.wan_util + "%"));
      addKV("RTT / Loss", (it.rtt !== null ? (it.rtt + " ms") : "—") + " / " + (it.loss !== null ? (it.loss + "%") : "—"));
      drw.appendChild(kv);

      // WAN RTT 4h limit chart
      var hist = (it.rtt_hist || []).filter(function (p) { return p && typeof p[1] === "number"; });
      if (hist.length >= 2) {
        var rlim = (doc.limits && doc.limits.wan_rtt) || [80, 150];
        var W = 440, H = 110, pl = 34, pr = 10, pt = 10, pb = 16, cw = W - pl - pr, ch = H - pt - pb;
        var mx = Math.max(rlim[1] * 1.15, Math.max.apply(null, hist.map(function (p) { return p[1]; })) * 1.1, 1);
        var yOf = function (v) { return pt + ch - Math.min(1, v / mx) * ch; };
        var rsvg = sv("svg", {class: "sm-rtt-svg", viewBox: "0 0 " + W + " " + H});
        rsvg.appendChild(sv("line", {x1: pl, y1: yOf(rlim[1]), x2: W - pr, y2: yOf(rlim[1]), stroke: "var(--critical)", "stroke-dasharray": "4 3"}));
        rsvg.appendChild(sv("line", {x1: pl, y1: yOf(rlim[0]), x2: W - pr, y2: yOf(rlim[0]), stroke: "var(--warning)", "stroke-dasharray": "4 3"}));
        var d = hist.map(function (p, i) { return (i === 0 ? "M" : "L") + (pl + (i / (hist.length - 1)) * cw).toFixed(1) + " " + yOf(p[1]).toFixed(1); }).join(" ");
        rsvg.appendChild(sv("path", {d: d, fill: "none", stroke: "var(--accent)", "stroke-width": 2}));
        drw.appendChild(h("div", "", [h("b", "", ["WAN RTT trend (warn " + rlim[0] + " / crit " + rlim[1] + " ms)"]), rsvg]));
      }
      var issueDowntime = function (iss) {
        var sh = typeof window !== "undefined" ? window.SAWallShare : null;
        if (!sh || typeof sh.nodeDowntime !== "function" || !iss) return "";
        var st = String(iss.status || (iss.sev === "crit" ? "down" : iss.sev === "off" ? "unmgd" : "")).toLowerCase();
        var isUnmgd = !!(iss.unmanaged === true || st === "unmgd" || st === "unmanaged");
        var isDown = !isUnmgd && (st === "down" || iss.sev === "crit");
        if (!isDown && !isUnmgd) return "";
        return sh.nodeDowntime({
          status: isUnmgd ? "unmgd" : "down",
          unmanaged: isUnmgd,
          since: iss.since,
          since_exact: iss.since_exact,
          down_since_src: iss.down_since_src || "",
          unmanage_from: iss.unmanage_from,
          unmanage_until: iss.unmanage_until
        }, doc && doc.now);
      };
      var issueLines = [];
      if (it.issues && it.issues.length) {
        drw.appendChild(h("b", "", ["Active site issues (" + it.issues.length + ")"]));
        var ul = h("div", "sm-slist");
        it.issues.forEach(function (iss) {
          var dt = issueDowntime(iss);
          var detail = [iss.ip || "", dt, iss.why || ""].filter(Boolean).join(" · ");
          ul.appendChild(h("div", "sm-item " + iss.sev, [
            h("div", "sm-item-t", [h("b", "", [iss.obj]), h("span", "sm-badge " + iss.sev, [iss.unmanaged ? "UNMANAGED" : iss.sev.toUpperCase()])]),
            h("div", "sm-item-m", [detail])
          ]));
          if (dt) {
            issueLines.push("- " + iss.obj + (iss.ip ? " (" + iss.ip + ")" : "") + ": " + dt);
          }
        });
        drw.appendChild(ul);
      }
      teams = "[SITE " + statusWord(it.status, it.last_down) + "] " + it.name + " · " + it.up + "/" + it.nodes + " up (" + it.down + " down" + (it.last_down ? ", " + it.last_down + " last down" : "") + ")" +
        (it.placed ? (" · " + it.lat.toFixed(3) + ", " + it.lon.toFixed(3)) : " · unplaced") +
        (issueLines.length ? ("\n" + issueLines.join("\n")) : "") +
        "\nSite map: " + smUrl();
    } else {
      addKV("Sites", it.a + " ↔ " + it.b);
      addKV("Reason", it.why || "Operational");
      drw.appendChild(kv);
      teams = "[WAN " + statusWord(it.status, it.last_down) + "] " + it.a + " <-> " + it.b + " · " + (it.why || "OK");
    }

    var acts = h("div", "sm-drw-acts");
    var msg = h("span", "sm-msg");
    var pcSm = window.SAPortalCopy && (window.SAPortalCopy.createShareControl || window.SAPortalCopy.createSplitControl) ? window.SAPortalCopy : null;
    var smBar = pcSm && pcSm.createFeedbackBar ? pcSm.createFeedbackBar() : null;
    if (k === "site" && it.placed) {
      var z = h("button", "sm-btn", ["Center on map"], {type: "button"});
      z.addEventListener("click", function () { S.cx = it.lon; S.cy = latToY(it.lat); S.zoom = Math.max(S.zoom, 5); S.drawer = null; render(); });
      acts.appendChild(z);
    }
    if (pcSm && pcSm.shareToTeams) {
      var cp = (pcSm.createShareControl || pcSm.createSplitControl)({
        cls: "pri", scope: "drawer",
        title: "Share picture card and text to Teams",
        onShare: function (btn, finish) {
          var srv = k === "site" ? {
            host: it.name, ip: "", sev: it.status, statusLabel: statusWord(it.status),
            worst: it.up + "/" + it.nodes + " up (" + it.down + " down)",
            summary: it.up + "/" + it.nodes + " up (" + it.down + " down)" + (it.placed ? " · " + it.lat.toFixed(3) + ", " + it.lon.toFixed(3) : ""),
            findings: (it.issues || []).map(function (iss) {
              var dt = issueDowntime(iss);
              return {sev: iss.sev, title: iss.obj + (dt ? " — " + dt : ""), evidence: iss.why || "", whatToDo: "Inspect site on Site map"};
            }),
            totalFindings: (it.issues || []).length, cappedCount: 0
          } : {
            host: it.a + " <-> " + it.b, ip: "", sev: it.status, statusLabel: statusWord(it.status),
            worst: it.why || "OK",
            summary: teams, findings: [], totalFindings: 0, cappedCount: 0
          };
          var cx = {site: it.name || "Site map", report: "Site map", url: smUrl()};
          var pic = pcSm.drawOneServerCard(srv, cx);
          return pcSm.shareToTeams({
            plain: teams, html: "<p><b>" + esc(teams.split("\n")[0]) + "</b></p><p><a href=\"" + esc(smUrl()) + "\">" + esc(smUrl()) + "</a></p>",
            canvas: pic.canvas, dataUrl: pic.dataUrl, width: 700, alt: "Site map Teams card", filename: "site-map-card.png",
            button: btn, focusEl: btn, bar: smBar, onDone: finish
          });
        }
      });
      acts.appendChild(cp);
    } else {
      var cpFallback = h("button", "sm-btn pri share-teams", ["Share to Teams"], {type: "button"});
      cpFallback.addEventListener("click", function () { copyText(teams, msg); });
      acts.appendChild(cpFallback);
    }
    acts.appendChild(msg);
    drw.appendChild(acts);
    if (smBar) drw.appendChild(smBar);
    back.appendChild(drw);
  }

  function render() {
    document.documentElement.classList.toggle("sm-board", S.board);
    clear(ROOT);
    if (!S.data) {
      ROOT.appendChild(h("div", "sm-ban stale", [
        h("span", "tag", ["NOT READ"]),
        h("b", "", [S.failMsg || "Reading the Site map…"])
      ]));
      return;
    }
    var doc = S.data;
    var ev = evalMap(doc);
    S.lastSig = ev.sig;
    var feed = ev.feed;
    var cnt = ev.counts;
    var sites = filteredSites(ev.sites);

    // 1. HUD
    var hud = h("div", "sm-hud");
    hud.appendChild(h("div", "sm-ttl", [
      h("h1", "", ["Site map"]),
      doc.enclave ? h("span", "enc", [doc.enclave]) : null
    ]));
    var tallies = h("div", "sm-tallies");
    [["all", "All " + (cnt.all || 0), ""], ["crit", "Crit " + (cnt.crit || 0) + (cnt.last_down ? " (+" + cnt.last_down + " last down)" : ""), "crit"], ["warn", "Warn " + (cnt.warn || 0), "warn"],
      ["stale", "Stale " + (cnt.stale || 0), "stale"], ["ok", "OK " + (cnt.ok || 0), "ok"], ["unplaced", "Unplaced " + (cnt.unplaced || 0), "warn"]].forEach(function (t) {
      var b = h("button", "sm-tp " + t[2], [t[1]], {type: "button", "aria-pressed": S.filter === t[0] ? "true" : "false"});
      b.addEventListener("click", function () { S.filter = t[0]; render(); });
      tallies.appendChild(b);
    });
    hud.appendChild(tallies);

    var hudR = h("div", "sm-hud-r");
    hudR.appendChild(h("span", "sm-feed " + (feed.fresh || "not_read"), [
      h("i"),
      h("span", "", ["SolarWinds: " + (feed.fresh === "ok" ? fmtAge(feed.age_s) : feed.fresh === "late" ? ("LATE · " + fmtAge(feed.age_s)) : "not read")])
    ], {title: feed.why || "SolarWinds SWIS"}));
    if (AD_URL) hudR.appendChild(h("a", "sm-btn", ["Active Directory"], {href: AD_URL}));
    if (OPS_URL) hudR.appendChild(h("a", "sm-btn", ["VI & NetApp"], {href: OPS_URL}));
    var bBoard = h("button", "sm-btn", [S.board ? "Exit 1920 Board" : "1920 Board"], {type: "button", "aria-pressed": S.board ? "true" : "false"});
    bBoard.addEventListener("click", function () { S.board = !S.board; render(); });
    hudR.appendChild(bBoard);
    if (!S.board && window.SAOpsFeedback && typeof window.SAOpsFeedback.button === "function") {
      var smFb = window.SAOpsFeedback.button(ROOT, {btnClass: "sm-btn"});
      if (smFb) hudR.appendChild(smFb);
    }
    hud.appendChild(hudR);
    ROOT.appendChild(hud);

    // 2. Status banner (never green when stale/unread/truncated; fresh confirmed crit/warn always wins)
    var isCut = ev.isCut;
    var bSt = ev.state;
    var hasLastDown = (cnt.last_down || 0) > 0;
    var bTxt = S.failMsg ? S.failMsg + " — showing last known map"
      : bSt === "crit" ? ((cnt.crit || 0) + " site" + (cnt.crit === 1 ? "" : "s") + " critical" + (hasLastDown ? (" · " + cnt.last_down + " last down") : "") + (isCut ? " · inventory incomplete" : ""))
      : bSt === "warn" ? ((cnt.warn || 0) + " site" + (cnt.warn === 1 ? "" : "s") + " warning" + (hasLastDown ? (" · " + cnt.last_down + " last down") : "") + (isCut ? " · inventory incomplete" : ""))
      : bSt === "ok" ? ((cnt.placed || 0) + " placed sites current and OK")
      : hasLastDown ? ("Not current — " + cnt.last_down + " site" + (cnt.last_down === 1 ? "" : "s") + " last known down (" + (feed.why || "poll expired; shown stale, never cleared") + ")")
      : isCut ? ("Incomplete — " + (feed.why || "SolarWinds inventory truncated (shown grey, never green)"))
      : ("Not current — " + (feed.why || "SolarWinds feed not read yet (shown grey, never green)"));
    ROOT.appendChild(h("div", "sm-ban " + bSt, [
      h("span", "tag", [isCut && bSt === "stale" && !hasLastDown ? "INCOMPLETE" : statusWord(bSt, hasLastDown)]),
      h("b", "", [bTxt]),
      cnt.unplaced ? h("span", "sub", [cnt.unplaced + " unplaced site(s) kept in queue — never dropped"]) : null
    ]));

    // 2b. 1.141.1: Plain warning banner for ignored or unknown portal_site_map_coords entries
    var warns = Array.isArray(doc.warnings) ? doc.warnings.filter(Boolean) : [];
    if (warns.length) {
      var wList = h("ul", "sm-warn-list");
      warns.forEach(function (w) { wList.appendChild(h("li", "", [String(w)])); });
      ROOT.appendChild(h("div", "sm-ban warn sm-coord-warn", [
        h("span", "tag", ["SETTINGS WARNING"]),
        h("div", "sm-warn-body", [
          h("b", "", ["Site map settings"]),
          wList
        ])
      ], {role: "status"}));
    }

    // 3. Toolbar
    var bar = h("div", "sm-bar");
    var vSeg = h("div", "sm-seg", [], {role: "group", "aria-label": "View mode"});
    [["wall", "Callout map"], ["split", "Split"], ["list", "List"]].forEach(function (v) {
      var b = h("button", "", [v[1]], {type: "button", "aria-pressed": S.view === v[0] ? "true" : "false"});
      b.addEventListener("click", function () { S.view = v[0]; render(); });
      vSeg.appendChild(b);
    });
    bar.appendChild(vSeg);

    var regs = h("div", "sm-regs");
    (doc.regions || []).forEach(function (rg) {
      var b = h("button", "sm-btn", [rg.name + " (" + rg.count + ")"], {type: "button", "aria-pressed": S.region === rg.id ? "true" : "false"});
      b.addEventListener("click", function () {
        S.region = rg.id; S.clusterPop = null;
        if (rg.bounds) fitBounds(rg.bounds[0], rg.bounds[1], rg.bounds[2], rg.bounds[3]);
        else fitAllPlaced();
        render();
      });
      regs.appendChild(b);
    });
    bar.appendChild(regs);

    function mkChk(label, val, onChange) {
      var cb = h("input", "", [], {type: "checkbox"});
      cb.checked = !!val;
      cb.addEventListener("change", function () { onChange(cb.checked); render(); });
      return h("label", "sm-chk", [cb, label]);
    }
    bar.appendChild(mkChk("Cluster nearby", S.cluster, function (v) { S.cluster = v; S.clusterPop = null; }));
    bar.appendChild(mkChk("WAN links", S.wan, function (v) { S.wan = v; }));
    bar.appendChild(mkChk("Dim OK", S.dimOk, function (v) { S.dimOk = v; }));

    var barR = h("div", "sm-bar-r");
    var bTour = h("button", "sm-btn", [S.tour ? "Stop tour" : "Auto-tour"], {type: "button", "aria-pressed": S.tour ? "true" : "false"});
    bTour.addEventListener("click", function () { S.tour = !S.tour; S.tourTick = 0; render(); });
    barR.appendChild(bTour);
    if (S.tour) {
      var dw = h("span", "sm-dwell", [h("i")]);
      dw.firstChild.style.width = (S.tourTick * 10) + "%";
      barR.appendChild(dw);
    }
    var bPoll = h("button", "sm-btn", ["Poll now"], {type: "button"});
    bPoll.addEventListener("click", function () { fetchMap(true); });
    barR.appendChild(bPoll);
    bar.appendChild(barR);
    ROOT.appendChild(bar);

    // 4. Main stage (Callout map / Split / List)
    var stage = h("div", "sm-stage mode-" + S.view);
    if (S.view === "list") {
      stage.appendChild(buildFallbackTable(sites));
    } else {
      var mapLinks = ev.links || [];
      var mapBox = buildMapCanvas(sites, mapLinks, (ev.sites || []).concat(ev.allSites || []));
      if (S.view === "wall") {
        var placedCnt = sites.filter(function (s) { return s.placed && s.lat !== null && s.lon !== null; }).length;
        var allPool = orderSiteObjects(ev.allSites && ev.allSites.length ? ev.allSites : ev.sites, doc.site_order);
        var unplacedCnt = Math.max(0, allPool.length - placedCnt);
        var leg = h("div", "sm-map-legend", [
          h("div", "sm-map-leg-items", [
            h("span", "sm-leg-it", [h("i", "sm-leg-dot crit"), "Down"]),
            h("span", "sm-leg-it", [h("i", "sm-leg-dot warn"), "Warning"]),
            h("span", "sm-leg-it", [h("i", "sm-leg-dot stale"), "Unknown / Stale (never green)"]),
            h("span", "sm-leg-it", [h("i", "sm-leg-dot empty"), "No nodes"]),
            h("span", "sm-leg-it", [h("i", "sm-leg-dot ok"), "Up"])
          ]),
          h("span", "sm-map-leg-sum", [
            placedCnt + " mapped pins \u00b7 " + mapLinks.length + " plotted WAN arcs" + (unplacedCnt ? (" \u00b7 " + unplacedCnt + " unplaced sites listed below") : "")
          ])
        ]);
        stage.appendChild(h("div", "sm-map-card", [mapBox, leg]));
      } else {
        stage.appendChild(mapBox);
        // Side list (placed worst-first + unplaced queue)
        var side = h("aside", "sm-side");
        var qIn = h("input", "sm-q", [], {type: "search", placeholder: "Search sites or regions…", value: S.query, "aria-label": "Search sites"});
        qIn.addEventListener("input", function () { S.query = qIn.value; render(); });
        side.appendChild(h("div", "sm-side-h", [h("b", "", ["Sites · worst first (" + sites.length + ")"]), qIn]));
        var slist = h("div", "sm-slist");
        var placedS = sites.filter(function (s) { return s.placed; });
        var unplS = sites.filter(function (s) { return !s.placed; });
        function siteCard(s) {
          var srcKind = coordSourceKind(s);
          var it = h("button", "sm-item " + s.status + (S.selected === s.id ? " sel" : ""), [
            h("div", "sm-item-t", [h("b", "", [s.name]), h("span", "sm-badge " + s.status, [statusWord(s.status, s.last_down)])]),
            h("div", "sm-item-m", [(s.node_note || s.up + "/" + s.nodes + " up" + (s.down ? " · " + s.down + " down" : "") + (s.last_down ? " · " + s.last_down + " last down" : "")) +
              (s.rtt != null ? " · " + s.rtt + " ms" : "") + " · " + srcKind +
              (s.placed ? "" : " · " + (s.unplaced_why || "no coordinates"))])
          ], {type: "button"});
          it.addEventListener("click", function () {
            S.selected = s.id; S.drawer = {kind: "site", item: s}; S.tour = false;
            if (s.placed) { S.cx = s.lon; S.cy = latToY(s.lat); S.zoom = Math.max(S.zoom, 4); }
            render();
          });
          return it;
        }
        if (!placedS.length && !unplS.length) {
          slist.appendChild(h("div", "sm-item stale", [h("div", "sm-item-m", ["No sites match the filter."])]));
        }
        placedS.forEach(function (s) { slist.appendChild(siteCard(s)); });
        if (unplS.length) {
          slist.appendChild(h("div", "sm-unpl-h", ["Unplaced sites (" + unplS.length + ") — never dropped"]));
          unplS.forEach(function (s) { slist.appendChild(siteCard(s)); });
        }
        side.appendChild(slist);
        stage.appendChild(side);
      }
    }
    ROOT.appendChild(stage);

    if (S.view !== "list") {
      var allSites = orderSiteObjects(ev.allSites && ev.allSites.length ? ev.allSites : ev.sites, doc.site_order);
      var allCard = null;
      if (allSites.length) {
        var gridCards = allSites.map(function (st) {
          var tot = Math.max(1, st.nodes || 0);
          var hb = h("div", "sm-hbar", null, {"aria-hidden": "true"});
          var segs = (ev.feedExpired || ev.feedIncomplete || st.status === "stale")
            ? [["crit", st.down || 0], ["warn", st.warn || 0], ["stale", (st.stale || 0) + (st.up || 0)], ["off", st.unmanaged || 0]]
            : [["crit", st.down || 0], ["warn", st.warn || 0], ["stale", st.stale || 0], ["ok", st.up || 0], ["off", st.unmanaged || 0]];
          segs.forEach(function (seg) {
            if (!seg[1] || !st.nodes) return;
            var sp = h("span", "sm-hseg " + seg[0]);
            if (sp.style) sp.style.width = ((seg[1] / tot) * 100).toFixed(2) + "%";
            hb.appendChild(sp);
          });
          var upShown = (ev.feedExpired || st.status === "stale") ? 0 : (st.up || 0);
          var card = h("button", "sm-all-site " + (st.status || "stale") + (S.selected === st.id ? " sel" : ""), [
            h("div", "sm-all-top", [
              h("span", "sm-all-code", [String(st.name || st.id || "").toUpperCase()]),
              h("span", "sm-badge " + (st.status || "stale"), [statusWord(st.status || "stale", st.last_down)])
            ]),
            hb,
            h("div", "sm-all-meta", [
              st.nodes ? (upShown + "/" + st.nodes + " up" + (st.down ? (" \u00b7 " + st.down + " down") : st.warn ? (" \u00b7 " + st.warn + " warn") : "") + (st.last_down ? (" \u00b7 " + st.last_down + " last down") : "")) : "0 monitored nodes",
              st.placed && st.lat != null && st.lon != null ? (" \u00b7 " + st.lat.toFixed(1) + ", " + st.lon.toFixed(1)) : " \u00b7 Unplaced (no coords)"
            ])
          ], {type: "button", "data-site-card": st.id});
          card.addEventListener("click", function () {
            S.selected = st.id;
            S.drawer = {kind: "site", item: st};
            if (st.placed && st.lat !== null && st.lon !== null) {
              S.cx = st.lon; S.cy = latToY(st.lat); S.zoom = Math.max(S.zoom, 4);
            }
            render();
          });
          return card;
        });
        var ordTxt = Array.isArray(doc.site_order) && doc.site_order.length ? (doc.site_order.join(", ") + ", then A-Z") : "portal_wall_site_order";
        allCard = h("section", "sm-all-card", [
          h("div", "sm-sec-hd", [
            h("h2", "", ["All Sites (Strict Site Order) \u00b7 " + allSites.length]),
            h("span", "sm-sec-sub", [ordTxt])
          ]),
          h("div", "sm-all-grid", gridCards)
        ], {"aria-label": "All sites summary grid"});
      }

      var wanLinks = Array.isArray(ev.links) ? ev.links : [];
      var wanBody = wanLinks.length ? h("div", "sm-wan-grid", wanLinks.map(function (lk) {
        var card = h("button", "sm-wan-item " + (lk.status || "stale"), [
          h("div", "sm-wan-pair", [String(lk.a || "").toUpperCase() + " \u2194 " + String(lk.b || "").toUpperCase()]),
          h("span", "sm-badge " + (lk.status || "stale"), [statusWord(lk.status || "stale", lk.last_down)]),
          h("div", "sm-wan-why", [lk.why || "Operational"])
        ], {type: "button"});
        card.addEventListener("click", function () { S.drawer = {kind: "link", item: lk}; render(); });
        return card;
      })) : h("p", "sm-sec-sub", ["No WAN links configured (set portal_site_map_links in group_vars/all.yml)."]);
      var wanCard = h("section", "sm-wan-card", [
        h("div", "sm-sec-hd", [
          h("h2", "", ["WAN Pair Matrix (" + wanLinks.length + ")"]),
          h("span", "sm-sec-sub", ["Configured links from portal_site_map_links only"])
        ]),
        wanBody
      ], {"aria-label": "WAN pair matrix"});

      if (S.view === "wall") {
        ROOT.appendChild(h("div", "sm-bottom-grid", [allCard, wanCard].filter(Boolean)));
      } else {
        if (allCard) ROOT.appendChild(allCard);
        ROOT.appendChild(wanCard);
      }
    }

    renderDrawer(ev);
  }

  window.addEventListener("mouseup", function () {
    if (DRAG.on) { DRAG.on = false; var mw = ROOT.querySelector(".sm-mapwrap"); if (mw) mw.classList.remove("drag"); }
  });
  document.addEventListener("keydown", function (ev) {
    if (ev.target && (ev.target.tagName === "INPUT" || ev.target.tagName === "TEXTAREA")) return;
    if (ev.key === "Escape") { if (S.drawer) { S.drawer = null; renderDrawer(); } else if (S.board) { S.board = false; render(); } }
    else if (ev.key === "+" || ev.key === "=") { S.zoom = Math.min(20, S.zoom * 1.3); render(); }
    else if (ev.key === "-") { S.zoom = Math.max(1, S.zoom / 1.3); render(); }
    else if (ev.key === "0") { fitAllPlaced(); render(); }
  });
  document.addEventListener("portal-look", function () { if (S.data) render(); });

  var qs = new URLSearchParams(location.search);
  if (qs.get("board") === "1") S.board = true;
  if (qs.get("view") && ["split", "wall", "list"].indexOf(qs.get("view")) >= 0) S.view = qs.get("view");

  setInterval(function () {
    if (S.data) {
      var ev = evalMap(S.data);
      if (ev.sig && ev.sig !== S.lastSig) render();
    }
    S.pollLeft--;
    if (S.pollLeft <= 0) { S.pollLeft = Math.max(15, Number(S.data && S.data.poll) || 60); fetchMap(false); }
    if (S.tour && S.data) {
      var placed = (S.data.sites || []).filter(function (s) { return s.placed; });
      if (placed.length) {
        S.tourTick++;
        if (S.tourTick >= 10) {
          S.tourTick = 0;
          S.tourIdx = (S.tourIdx + 1) % placed.length;
          var target = placed[S.tourIdx];
          S.selected = target.id;
          S.cx = target.lon;
          S.cy = latToY(target.lat);
          S.zoom = Math.max(4, S.zoom);
          render();
        } else {
          var dw = ROOT.querySelector(".sm-dwell i");
          if (dw) dw.style.width = (S.tourTick * 10) + "%";
        }
      }
    }
  }, 1000);

  fetchMap(false);
})();
