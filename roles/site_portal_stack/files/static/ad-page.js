// 1.148.2: Portal Active Directory page (/portal/ad) — Neon A executive AD map & Site×Site matrix
// with Codex A inline DC-pair drill-down, shared freshness rules (stale/unread never green), and zero side-scroll.
// Strict CSP: pure DOM/SVG creation only (no HTML string injection or inline style attributes).
"use strict";
(function () {
  const root = document.getElementById("ad");
  if (!root || !window.fetch) return;
  const API = root.getAttribute("data-src");
  const toasts = document.getElementById("ad-toasts");
  const SVG = "http://www.w3.org/2000/svg";
  const WORD = {critical: "Critical", warning: "Warning", low: "Low", unknown: "Unknown", ok: "OK", crit: "Critical", warn: "Warning", stale: "Not current"};
  const MARK = {ok: [["path", {d: "M3.2 8.4l3 3 6.6-7"}]], bad: [["path", {d: "M4 4l8 8M12 4l-8 8"}]],
                warn: [["path", {d: "M8 3.2v5.6M8 11.6v.4"}]], skip: [["circle", {cx: 8, cy: 8, r: 5.4}], ["path", {d: "M5.6 8h4.8"}]]};
  const KIND = {ok: "ok", crit: "bad", critical: "bad", warn: "warn", warning: "warn", low: "warn", unknown: "skip", stale: "skip"};
  const RANK = {critical: 0, crit: 0, warning: 1, warn: 1, unknown: 2, stale: 2, low: 3, ok: 4};
  const moves = () => document.documentElement.classList.contains("moves");

  let adRegion = "all", adShowLag = true, adIssuesOnly = false, adSelCell = null, condBucket = "all", condQuery = "";
  let adDrawerSite = null, adDrawerTrigger = null, adLastCtx = null;
  const adOpenPairs = Object.create(null);

  function el(tag, cls, kids, attrs) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (attrs) Object.keys(attrs).forEach(k => { if (attrs[k] != null && attrs[k] !== false) e.setAttribute(k, String(attrs[k])); });
    (Array.isArray(kids) ? kids : kids == null ? [] : [kids]).forEach(k => { if (k != null && k !== false) e.append(typeof k === "object" ? k : String(k)); });
    return e;
  }
  function sv(tag, attrs, kids) {
    const e = document.createElementNS(SVG, tag);
    if (attrs) Object.keys(attrs).forEach(k => { if (attrs[k] != null) e.setAttribute(k, String(attrs[k])); });
    (kids || []).forEach(c => { if (c != null && c !== false) e.append(typeof c === "object" ? c : String(c)); });
    return e;
  }
  function mark(kind) {
    const s = document.createElementNS(SVG, "svg");
    s.setAttribute("class", "ic"); s.setAttribute("viewBox", "0 0 16 16"); s.setAttribute("aria-hidden", "true");
    for (const [tag, at] of MARK[kind] || MARK.skip) {
      s.append(sv(tag, Object.assign({fill: "none", stroke: "currentColor", "stroke-width": "1.8", "stroke-linecap": "round", "stroke-linejoin": "round"}, at)));
    }
    return s;
  }
  function chip(st, text) {
    const k = WORD[st] ? st : "unknown";
    return el("span", "chip s-" + (k === "crit" ? "critical" : k === "warn" ? "warning" : k === "stale" ? "unknown" : k), [mark(KIND[k]), text || WORD[k]]);
  }
  const ago = s => s == null ? "" : s < 60 ? "just now" : s < 3600 ? Math.round(s / 60) + " min ago" : (Math.round(s / 360) / 10) + " h ago";
  const hrs = m => m < 60 ? m + " min" : (Math.round(m / 6) / 10) + " h";
  const fmtLag = m => m == null || isNaN(m) ? "—" : m >= 60 ? (m / 60).toFixed(1) + "h" : Math.round(m) + "m";
  const sevIcon = st => st === "crit" ? "×" : st === "warn" ? "!" : st === "ok" ? "✓" : "?";
  const sevWord = st => st === "crit" ? "CRITICAL" : st === "warn" ? "WARNING" : st === "ok" ? "OK" : st === "stale" ? "NOT CURRENT" : "UNKNOWN";
  let today = "";
  const hhmm = t => { const x = String(t || ""); return today && x.slice(0, 10) === today ? x.slice(11) : x; };

  function table(head, rows, cls) {
    const t = el("table", cls || "");
    t.append(el("thead", "", el("tr", "", head.map(h => { const th = el("th", h[1] || "", h[0]); th.scope = "col"; return th; }))));
    t.append(el("tbody", "", rows));
    return el("div", "tw", t);
  }
  function sec(title, count, hint, kids, id) {
    const h = el("h2", "", [title, count != null ? el("span", "count", count) : null, hint ? el("span", "adp-hint", hint) : null]);
    return el("section", "sec", [h].concat(kids), id ? {id} : null);
  }
  function note(kind, text) { return el("div", "note" + (kind ? " " + kind : ""), el("p", "", text)); }

  function staleJob(a) {
    const db = a && a.db, run = db && db.model && db.model.run;
    if (!run || a.down || db.stale || run.old) return true;
    const wf = typeof window !== "undefined" && window.SAWallFresh;
    if (wf && run.age_min != null && a.old_after) {
      return Number(run.age_min) > Number(a.old_after);
    }
    return false;
  }
  function effSt(st, stale) {
    if (stale) return "stale";
    return st || "unknown";
  }
  function evalAdStatuses(statuses, stale, incomplete) {
    const wf = typeof window !== "undefined" && window.SAWallFresh;
    const toMem = {crit: "down", critical: "down", warn: "warn", warning: "warn", low: "warn", ok: "up"};
    if (wf && typeof wf.evaluateMembers === "function") {
      const members = (statuses || []).map((st, idx) => ({name: String(idx), status: toMem[st] || "stale"}));
      const ev = wf.evaluateMembers(members, Date.now(), {boardStale: !!stale, incomplete: !!incomplete});
      return ev.status === "down" ? "crit" : ev.status === "warn" ? "warn" : ev.status === "up" ? "ok" : (stale ? "stale" : "unknown");
    }
    if (stale) return "stale";
    const list = statuses || [];
    if (list.some(s => s === "crit" || s === "critical")) return "crit";
    if (list.some(s => s === "warn" || s === "warning" || s === "low")) return "warn";
    if (incomplete || !list.length || list.some(s => s !== "ok")) return "unknown";
    return "ok";
  }
  function freshness(a) {
    const stale = staleJob(a);
    return el("span", "adp-fresh", (stale ? "? " : "") + "AD job, " + a.db.model.run.age_min + " min ago");
  }
  const idOf = d => String(d.dc).toLowerCase();
  function swOf(sw) {
    const out = {}, s = sw && sw.section;
    if (!s) return out;
    const j = s.columns.indexOf("SolarWinds"), keys = s.keys || [];
    s.rows.forEach((r, k) => {
      const c = (s.cell_status[k] || [])[j] || "", st = c === "critical" || c === "warning" ? c : c === "ok" && r[j] === "Up" ? "ok" : "";
      if (keys[k]) out[String(keys[k])] = [r[j], st];
    });
    return out;
  }
  const swFor = (sws, d) => d.node_id == null ? [d.match_why || "not matched", ""] : sws[String(d.node_id)];
  const nameOf = (m, d) => d.dc;
  const replOf = run => run.repl_dcs || 0;
  const replRead = run => run.repl_read > 0;
  const replAll = run => replOf(run) > 0 && run.coverage !== "DC list not read - coverage unknown" && run.repl_read >= replOf(run);
  const replWhy = run => run.coverage || (replOf(run) ? "Replication read in full on " + (run.repl_read || 0) + " of " + replOf(run) + " DCs" : "DC list not read - coverage unknown");

  // Synthesize site_model fallback when older API/test payloads omit site_model
  function getSiteModel(a, m) {
    const existing = (m && m.site_model) || (a && a.site_model);
    if (existing && Array.isArray(existing.sites) && existing.sites.length) return existing;
    const dcs = m.dcs || [], links = m.links || [];
    const bySite = Object.create(null);
    const siteOfDc = {};
    const siteList = [];
    const scOf = d => {
      const s = String(d.dc || "").split(".")[0];
      if (d.site && d.site !== "Site unknown") return d.site.toLowerCase();
      return s.length >= 6 ? s.slice(2, 6).toLowerCase() : s.toLowerCase();
    };
    const dcShort = name => {
      const h = String(name || "").split(".")[0];
      return h.length > 6 ? h.slice(6).replace(/^ad(?:ir)?(?=dc)/i, "") || h : h;
    };
    const dcById = Object.create(null);
    dcs.forEach(d => {
      const sc = scOf(d);
      const id = d.dc.toLowerCase();
      dcById[id] = d;
      siteOfDc[id] = sc;
      if (!bySite[sc]) { bySite[sc] = []; siteList.push(sc); }
      bySite[sc].push(d);
    });
    const normSt = s => (s === "critical" || s === "crit") ? "crit" : (s === "warning" || s === "warn" || s === "low") ? "warn" : s === "ok" ? "ok" : "unknown";
    const pairMap = Object.create(null);
    links.forEach(l => {
      const src = String(l.frm || ""), dst = String(l.to || "");
      if (!src || !dst) return;
      const pk = src.toLowerCase() + ">" + dst.toLowerCase();
      if (!pairMap[pk]) {
        pairMap[pk] = {
          src, dst, src_short: dcShort(src), dst_short: dcShort(dst),
          src_site: siteOfDc[src.toLowerCase()] || scOf({dc: src}),
          dst_site: siteOfDc[dst.toLowerCase()] || scOf({dc: dst}),
          status: "ok", lag_min: null, failures: 0, error: "", partitions: []
        };
      }
      const p = pairMap[pk];
      const dstDc = dcById[dst.toLowerCase()];
      const dstUnread = !!(dstDc && (!dstDc.read || !dstDc.repl_read));
      let pst = normSt(l.st || l.status);
      if (pst === "ok" && dstUnread) pst = "unknown";
      const rawLag = l.age_min != null ? l.age_min : (l.age != null ? Math.round(Number(l.age) * 600) / 10 : null);
      const rawParts = Array.isArray(l.partitions) && l.partitions.length ? l.partitions : [l];
      rawParts.forEach(pt => {
        const ptLag = pt.age_min != null ? pt.age_min : (pt.age != null ? Math.round(Number(pt.age) * 600) / 10 : null);
        const ptSt = normSt(pt.st || pt.status || pst);
        p.partitions.push({nc: pt.nc || "Partition", status: ptSt, lag_min: ptLag, failures: pt.failures || 0, last_error: pt.error || pt.last_error || "", last_success_shown: pt.last_success_shown || ""});
      });
      if ((RANK[pst] || 0) < (RANK[p.status] || 99)) p.status = pst;
      if (rawLag != null && (p.lag_min == null || rawLag > p.lag_min)) p.lag_min = rawLag;
      p.failures = Math.max(p.failures, Number(l.failures || 0));
      if (!p.error && (l.error || l.last_error)) p.error = l.error || l.last_error;
    });
    const pairs = Object.values(pairMap);
    pairs.sort((x, y) => ((RANK[x.status] || 0) - (RANK[y.status] || 0)) || ((y.lag_min || -1) - (x.lag_min || -1)));
    const siteIncomplete = Object.create(null);
    siteList.forEach(sc => { siteIncomplete[sc] = (bySite[sc] || []).some(d => !d.read || !d.repl_read); });
    const sp = Object.create(null);
    pairs.forEach(p => {
      const sk = p.src_site + ">" + p.dst_site;
      if (!sp[sk]) sp[sk] = {src_site: p.src_site, dst_site: p.dst_site, status: "ok", max_lag_min: null, failures: 0, pair_count: 0, pairs: []};
      const g = sp[sk];
      g.pairs.push(p);
      g.pair_count++;
      if (p.lag_min != null && (g.max_lag_min == null || p.lag_min > g.max_lag_min)) g.max_lag_min = p.lag_min;
      g.failures = Math.max(g.failures, p.failures);
    });
    Object.keys(sp).forEach(sk => {
      const g = sp[sk];
      g.status = evalAdStatuses(g.pairs.map(p => p.status), false, !!siteIncomplete[g.dst_site]);
    });
    const mapSites = {};
    ((m.map && m.map.sites) || []).forEach(ms => { mapSites[String(ms.site || ms.code || "").toLowerCase()] = ms; });
    const sites = siteList.map(sc => {
      const mem = bySite[sc] || [], ms = mapSites[sc] || {};
      const rel = pairs.filter(p => p.src_site === sc || p.dst_site === sc);
      const dcSts = mem.map(d => (!d.read || d.now === "critical") ? "crit" : (d.now === "warning" || d.now === "low") ? "warn" : !d.repl_read ? "unknown" : "ok");
      const worst = evalAdStatuses(dcSts.concat(rel.map(p => p.status)), false, !mem.length || !!siteIncomplete[sc]);
      const lags = rel.map(p => p.lag_min).filter(v => v != null);
      return {
        code: sc, label: sc.toUpperCase(), dc_count: mem.length,
        read_count: mem.filter(d => d.read).length, repl_read_count: mem.filter(d => d.repl_read).length,
        dcs: mem.map(d => d.dc), worst, max_lag_min: lags.length ? Math.max(...lags) : null,
        placed: ms.lat != null && ms.lon != null, lat: ms.lat != null ? ms.lat : null, lon: ms.lon != null ? ms.lon : null
      };
    });
    const corMap = Object.create(null);
    pairs.forEach(p => {
      if (p.src_site === p.dst_site) return;
      const ab = [p.src_site, p.dst_site].sort();
      const ck = ab[0] + "__" + ab[1];
      if (!corMap[ck]) corMap[ck] = {a: ab[0], b: ab[1], status: "ok", max_lag_min: null, failures: 0, both_placed: false};
      const c = corMap[ck];
      if (p.lag_min != null && (c.max_lag_min == null || p.lag_min > c.max_lag_min)) c.max_lag_min = p.lag_min;
      c.failures = Math.max(c.failures, p.failures);
    });
    const placedSet = new Set(sites.filter(s => s.placed).map(s => s.code));
    Object.values(corMap).forEach(c => {
      const dirSts = [c.a + ">" + c.b, c.b + ">" + c.a].filter(k => sp[k]).map(k => sp[k].status);
      c.status = evalAdStatuses(dirSts, false, !!(siteIncomplete[c.a] || siteIncomplete[c.b]));
      c.both_placed = placedSet.has(c.a) && placedSet.has(c.b);
    });
    const allLags = pairs.map(p => p.lag_min).filter(v => v != null);
    const maxLagFailing = pairs.some(p =>
      (p.lag_min == null && Number(p.failures || 0) > 0)
      || (p.partitions || []).some(pt => pt.lag_min == null && Number(pt.failures || 0) > 0)
    );
    return {
      read: replRead(m.run), sites, site_pairs: sp, corridors: Object.values(corMap),
      dcs: dcs.map(d => ({id: d.dc.toLowerCase(), name: d.dc, short: dcShort(d.dc), site: siteOfDc[d.dc.toLowerCase()], read: d.read, repl_read: d.repl_read, worst: normSt(d.now)})),
      pairs, max_lag_min: maxLagFailing ? null : (allLags.length ? Math.max(...allLags) : null), max_lag_failing: maxLagFailing, ok_pairs: pairs.filter(p => p.status === "ok").length, total_pairs: pairs.length
    };
  }

  // ---- Top status bars + Neon A banner & 4 KPIs -------------------------------------------------------------------------------
  function live(a, m) {
    const run = m && m.run, sw = a.sw || {};
    const ok = run && !a.down && !run.old && !a.db.stale && !a.db.refreshing && (!sw.on || !sw.stale);
    const l = el("div", "l", [el("span", "adp-dot" + (ok ? "" : " off"), ""), el("b", "", ok ? "Live" : a.db.refreshing && !a.down ? "Refreshing…" : "Not live")]);
    if (run) l.append(el("span", run.old ? "c-warning" : "", run.old ? "AD checks: as of " + run.as_of + " - " + hrs(run.age_min) + " old: the AD job has not run since"
                                                                      : "AD checks: as of " + hhmm(run.as_of) + " (the AD job" + (run.next ? "; next " + hhmm(run.next) : "") + ")"));
    l.append(el("span", "adp-sep", "·"));
    l.append(el("span", sw.stale ? "c-warning" : "", !sw.on ? "SolarWinds: not read (" + sw.why + ")" : sw.stale ? "SolarWinds: last known (" + ago(sw.age) + ") - " + sw.stale
                                                    : sw.section ? "SolarWinds: updated " + ago(sw.age) : "SolarWinds: reading…"));
    const r = el("div", "r");
    if (a.report) { const x = el("a", "", "The full report of " + hhmm(a.report.when) + " →"); x.href = a.report.url; r.append(x); }
    return el("div", "card strip adp-live", [l, r]);
  }

  function buildConds(m, sm, stale) {
    const out = [];
    (sm.pairs || []).forEach(p => {
      if (p.status === "ok") return;
      out.push({
        sev: effSt(p.status, stale),
        bucket: (p.status === "unknown" || p.status === "stale") ? "down" : "err",
        obj: p.src + " → " + p.dst,
        site: ((p.src_site || "") + " → " + (p.dst_site || "")).toUpperCase(),
        title: p.failures ? ("AD replication failing (" + p.failures + " failures)") : p.status === "warn" ? "AD replication lag warning" : "AD replication unread",
        detail: p.error || (p.lag_min != null ? "Lag " + fmtLag(p.lag_min) : "Not read"),
        val_text: fmtLag(p.lag_min) + (p.failures ? " · " + p.failures + "f" : ""),
        cellKey: (p.src_site || "") + ">" + (p.dst_site || "")
      });
    });
    (m.dcs || []).forEach(d => {
      const sc = (sm.dcs || []).find(x => x.id === d.dc.toLowerCase());
      const siteUp = (sc ? sc.site : d.site || "").toUpperCase();
      if (!d.read) {
        out.push({
          sev: "unknown", bucket: "down", obj: d.dc, site: siteUp,
          title: "DC not read in AD health run", detail: d.worst || "Coverage gap (never green)",
          val_text: "Not read", cellKey: sc && sc.site ? pickSiteCell(sm, sc.site) : null
        });
      } else if (d.now === "critical" || d.now === "warning" || d.now === "low") {
        const dSt = d.now === "critical" ? "crit" : "warn";
        out.push({
          sev: effSt(dSt, stale), bucket: dSt === "crit" ? "down" : "err", obj: d.dc, site: siteUp,
          title: dSt === "crit" ? "DC critical AD health condition" : "DC warning AD health condition",
          detail: d.worst || (d.problem_texts && d.problem_texts[0]) || WORD[d.now],
          val_text: WORD[d.now] || d.now, cellKey: sc && sc.site ? pickSiteCell(sm, sc.site) : null
        });
      }
    });
    return out;
  }

  function cellSeverityCmp(sp, a, b, stale) {
    const r = {crit: 3, warn: 2, unknown: 1, stale: 1, ok: 0};
    const pa = sp[a], pb = sp[b];
    const ea = effSt(pa && pa.status, stale), eb = effSt(pb && pb.status, stale);
    return ((r[eb] || 0) - (r[ea] || 0))
      || ((r[pb && pb.status] || 0) - (r[pa && pa.status] || 0))
      || ((Number(pb && pb.failures) || 0) - (Number(pa && pa.failures) || 0))
      || ((pb && pb.max_lag_min != null ? pb.max_lag_min : -1) - (pa && pa.max_lag_min != null ? pa.max_lag_min : -1));
  }
  function defaultCell(sm, stale) {
    const sp = sm.site_pairs || {}, keys = Object.keys(sp);
    keys.sort((a, b) => cellSeverityCmp(sp, a, b, stale));
    return keys[0] || null;
  }
  function pickSiteCell(sm, sc, stale) {
    const sp = sm.site_pairs || {};
    const ks = Object.keys(sp).filter(k => k.startsWith(sc + ">") || k.endsWith(">" + sc));
    ks.sort((a, b) => cellSeverityCmp(sp, a, b, stale));
    return ks[0] || null;
  }
  function pickCorridorCell(sm, a, b, stale) {
    const sp = sm.site_pairs || {};
    const cands = [a + ">" + b, b + ">" + a].filter(k => !!sp[k]);
    if (!cands.length) return null;
    cands.sort((x, y) => cellSeverityCmp(sp, x, y, stale));
    return cands[0];
  }

  function bannerAndKpis(a, m, sm, stale, refreshFn) {
    const dcs = m.dcs || [], pairs = sm.pairs || [], conds = buildConds(m, sm, stale);
    const critN = conds.filter(c => c.sev === "crit").length;
    const warnN = conds.filter(c => c.sev === "warn").length;
    const unreadN = dcs.filter(d => !d.read || !d.repl_read).length;
    const readDcs = dcs.filter(d => d.read).length;
    const okPairs = pairs.filter(p => effSt(p.status, stale) === "ok").length;
    const totalPairs = pairs.length;
    const maxLagFailing = !!sm.max_lag_failing || pairs.some(p =>
      (p.lag_min == null && Number(p.failures || 0) > 0)
      || (p.partitions || []).some(pt => pt.lag_min == null && Number(pt.failures || 0) > 0)
    );
    const pairLags = pairs.map(p => p.lag_min).filter(v => v != null);
    const maxLag = maxLagFailing ? null : (sm.max_lag_min != null ? sm.max_lag_min : (pairLags.length ? Math.max(...pairLags) : null));
    const noDcList = replOf(m.run) === 0 || m.run.coverage === "DC list not read - coverage unknown" || !dcs.length;
    const replIncomplete = noDcList || !replRead(m.run) || !replAll(m.run) || unreadN > 0 || !!m.run.why
      || pairs.some(p => p.status === "unknown" || p.status === "stale");
    const dcSts = dcs.map(d => !d.read ? "unknown" : d.now === "critical" ? "crit" : (d.now === "warning" || d.now === "low") ? "warn" : !d.repl_read ? "unknown" : d.now === "ok" ? "ok" : "unknown");
    const pairSts = pairs.map(p => p.status);
    const overallSt = evalAdStatuses(dcSts.concat(pairSts), stale, replIncomplete);
    const banSt = overallSt === "unknown" ? "stale" : overallSt;
    const banHead = stale
      ? ("Not current — AD run is " + hrs(m.run.age_min) + " old or unread (shown grey, never green)")
      : banSt === "crit" ? (critN + " critical" + (warnN ? " · " + warnN + " warning" : "") + " Active Directory conditions")
      : banSt === "warn" ? (warnN + " warning Active Directory conditions")
      : noDcList ? ("Not read — " + replWhy(m.run) + " (shown grey, never green)")
      : replIncomplete ? ((unreadN ? unreadN + " DC replication read incomplete — " : "Incomplete — ") + replWhy(m.run) + " (shown grey, never green)")
      : "All live Active Directory feeds current — all DC replication partners within limits";
    const banSub = (m.run.domain || "AD") + " · " + (noDcList ? "DC list not read" : (readDcs + "/" + dcs.length + " DCs read"))
      + " · " + (totalPairs ? (okPairs + "/" + totalPairs + " DC pairs OK") : "no DC pairs read");
    const ban = el("div", "adp-banner " + banSt, [
      el("span", "adp-ban-tag", sevWord(banSt)),
      el("b", "", banHead),
      el("span", "adp-ban-sub", banSub)
    ]);
    if (pairs.some(p => p.status !== "ok")) {
      const btn = el("button", "btn sm", "Inspect worst pair", {type: "button"});
      btn.addEventListener("click", () => { adSelCell = defaultCell(sm, stale); refreshFn(); document.getElementById("ad-replication").scrollIntoView({behavior: "smooth"}); });
      ban.append(btn);
    }

    const condSt = stale ? (critN ? "crit" : warnN ? "warn" : "stale") : banSt;
    const replEval = evalAdStatuses(pairSts.length ? pairSts : dcSts, stale, replIncomplete);
    const replSt = replEval === "unknown" ? "stale" : replEval;
    const dcEval = evalAdStatuses(dcs.map(d => d.read ? "ok" : "unknown"), stale, noDcList || !dcs.length);
    const dcSt = dcEval === "unknown" ? "stale" : dcEval;
    const limW = (sm.limits && sm.limits.warn_min != null) ? Number(sm.limits.warn_min) : 360;
    const limC = (sm.limits && sm.limits.crit_min != null) ? Number(sm.limits.crit_min) : 1440;
    const rawLagSt = maxLagFailing ? "crit" : maxLag == null ? "unknown" : maxLag >= limC ? "crit" : maxLag >= limW ? "warn" : "ok";
    const lagEval = evalAdStatuses([rawLagSt], stale, replIncomplete);
    const lagSt = lagEval === "unknown" ? "stale" : lagEval;
    const replVal = (!replRead(m.run) && !pairs.some(p => p.status === "crit" || p.status === "warn")) ? "not read"
      : dcs.length ? (stale ? (okPairs + "/" + totalPairs + "?") : (okPairs + "/" + totalPairs)) : "not read";
    const replSub = !replRead(m.run) ? replWhy(m.run)
      : !replAll(m.run) ? (dcs.length + " DCs · " + replWhy(m.run))
      : (dcs.length + " DCs · " + (sm.sites || []).length + " sites");
    const kpiDefs = [
      {k: "Active AD conditions", st: condSt, v: (stale || noDcList) ? "Not read" : String(conds.length), sub: noDcList ? "DC list not read - coverage unknown" : (critN + " crit · " + warnN + " warn · " + unreadN + " unread")},
      {k: "AD replication", st: replSt, v: replVal, sub: replSub},
      {k: "DCs read", st: dcSt, v: noDcList ? "none" : (readDcs + "/" + dcs.length), sub: noDcList ? "DC list not read - coverage unknown" : readDcs === dcs.length ? "Every DC answered" : (dcs.length - readDcs) + " DC unread (grey)"},
      {k: "Max replication lag", st: lagSt, v: stale ? "Stale" : maxLagFailing ? "never replicated / failing" : fmtLag(maxLag), sub: "Limits: warn 6h · crit 24h"}
    ];
    const kpis = el("div", "adp-kpis", kpiDefs.map(t => el("div", "adp-kpi " + t.st, [
      el("div", "adp-kpi-top", [el("span", "adp-kpi-k", t.k), el("span", "adp-kpi-st", sevWord(t.st))]),
      el("div", "adp-kpi-val", t.v),
      el("div", "adp-kpi-sub", t.sub, {title: t.sub})
    ])));
    const glanceSec = sec("At a glance", null, null, [ban, kpis]);
    return glanceSec;
  }

  // ---- Site DC Drawer (clickable map callouts/pins & site-by-site grid headers) -----------------------------------------------
  function buildSiteDcRows(siteCode, m, sm, stale) {
    const code = String(siteCode || "").toLowerCase();
    const siteObj = (sm.sites || []).find(s => String(s.code || "").toLowerCase() === code) || {code, dcs: []};
    const mDcs = Array.isArray(m && m.dcs) ? m.dcs : [];
    const smDcs = Array.isArray(sm && sm.dcs) ? sm.dcs : [];
    const pairs = Array.isArray(sm && sm.pairs) ? sm.pairs : [];
    const byKey = Object.create(null);
    const dcList = [];
    const addDc = (name, info) => {
      const k = String(name || "").toLowerCase();
      if (!k || byKey[k]) return;
      byKey[k] = info;
      dcList.push(info);
    };
    const mByKey = Object.create(null);
    mDcs.forEach(d => { if (d && d.dc) mByKey[String(d.dc).toLowerCase()] = d; });
    smDcs.forEach(d => {
      if (d && String(d.site || "").toLowerCase() === code) {
        const md = mByKey[String(d.name || "").toLowerCase()] || {};
        addDc(d.name, {
          name: d.name,
          short: d.short || String(d.name).split(".")[0],
          read: d.read !== undefined ? !!d.read : !!md.read,
          repl_read: d.repl_read !== undefined ? !!d.repl_read : !!md.repl_read,
          status: md.now || d.status || d.worst || "unknown",
        });
      }
    });
    (siteObj.dcs || []).forEach(nm => {
      const md = mByKey[String(nm || "").toLowerCase()] || {};
      addDc(nm, {
        name: nm,
        short: String(nm).split(".")[0],
        read: md.read !== undefined ? !!md.read : true,
        repl_read: md.repl_read !== undefined ? !!md.repl_read : true,
        status: md.now || "unknown",
      });
    });

    const stRk = {crit: 0, warn: 1, stale: 2, unknown: 3, ok: 4};
    const rows = dcList.map(d => {
      const dk = String(d.name || "").toLowerCase();
      const inbound = pairs.filter(p => String(p.dst || "").toLowerCase() === dk);
      const outbound = pairs.filter(p => String(p.src || "").toLowerCase() === dk);
      const rel = inbound.length ? inbound : outbound;
      const allTouch = inbound.concat(outbound);
      let maxLag = null, lastRepl = "", lastReplMs = -1;
      const considerTs = ts => {
        if (!ts) return;
        const s = String(ts).trim();
        if (!s) return;
        const ms = Date.parse(s);
        if (isFinite(ms)) {
          if (ms > lastReplMs) { lastReplMs = ms; lastRepl = s; }
        } else if (!lastRepl || s > lastRepl) {
          lastRepl = s;
        }
      };
      rel.forEach(p => {
        if (typeof p.lag_min === "number" && isFinite(p.lag_min)) {
          if (maxLag === null || p.lag_min > maxLag) maxLag = p.lag_min;
        }
        considerTs(p.last_success);
        (p.partitions || []).forEach(pt => considerTs(pt.last_success));
      });
      const failSeen = Object.create(null);
      const failList = [];
      allTouch.forEach(p => {
        const pst = effSt(p.status, stale);
        if (pst !== "crit" && pst !== "warn" && !(p.failures > 0)) return;
        const isIn = String(p.dst || "").toLowerCase() === dk;
        const partner = isIn ? (p.src_short || p.src) : (p.dst_short || p.dst);
        const dir = isIn ? "← " : "→ ";
        const fk = dir + partner;
        if (!failSeen[fk]) {
          failSeen[fk] = 1;
          const noteTxt = (p.failures > 0 ? (p.failures + "f") : fmtLag(p.lag_min)) + (p.error ? (" · " + p.error) : "");
          failList.push(dir + partner + " (" + noteTxt + ")");
        }
      });
      let dcSt;
      if (stale) {
        dcSt = "stale";
      } else if (!d.read) {
        dcSt = "crit";
      } else {
        const sts = [];
        const rawNorm = d.status === "critical" ? "crit" : (d.status === "warning" || d.status === "low") ? "warn" : d.status;
        if (rawNorm && rawNorm !== "ok") sts.push(effSt(rawNorm, false));
        allTouch.forEach(p => sts.push(effSt(p.status, false)));
        if (sts.includes("crit")) dcSt = "crit";
        else if (sts.includes("warn")) dcSt = "warn";
        else if (!d.repl_read || sts.includes("unknown") || sts.includes("stale")) dcSt = "unknown";
        else dcSt = "ok";
      }
      const unread = !d.read || !d.repl_read || stale;
      return {
        name: d.name,
        state: dcSt,
        stateWord: !d.read ? "NOT REACHED" : (!d.repl_read && dcSt === "unknown" ? "REPL NOT READ" : sevWord(dcSt)),
        lastRepl: lastRepl ? hhmm(lastRepl) : (unread ? "Not read" : "—"),
        lag: maxLag !== null ? fmtLag(maxLag) : (unread ? "Not read" : "—"),
        maxLag,
        failing: failList.length ? failList.join("; ") : (unread ? "Not read" : "None"),
        failCount: failList.length,
        read: !!d.read,
      };
    });
    rows.sort((a, b) => (
      (stRk[a.state] ?? 9) - (stRk[b.state] ?? 9) ||
      b.failCount - a.failCount ||
      ((b.maxLag ?? -1) - (a.maxLag ?? -1)) ||
      String(a.name || "").toLowerCase().localeCompare(String(b.name || "").toLowerCase())
    ));
    return {site: siteObj, rows};
  }

  function closeSiteDrawer() {
    const prev = adDrawerTrigger;
    adDrawerSite = null;
    adDrawerTrigger = null;
    const back = document.getElementById("adp-drw-back");
    if (back) back.classList.remove("on");
    if (prev && typeof prev.focus === "function" && prev.isConnected) {
      try { prev.focus(); } catch (_) {}
    }
  }

  function renderSiteDrawer(focusClose) {
    let back = document.getElementById("adp-drw-back");
    if (!back) {
      back = el("div", "adp-drw-back", null, {id: "adp-drw-back"});
      back.addEventListener("click", ev => { if (ev.target === back) closeSiteDrawer(); });
      document.body.append(back);
    }
    back.replaceChildren();
    if (!adDrawerSite || !adLastCtx) { back.classList.remove("on"); return; }
    const {m, sm, stale} = adLastCtx;
    const {site, rows} = buildSiteDcRows(adDrawerSite, m, sm, stale);
    const siteSt = effSt(site.worst, stale);
    const closeX = el("button", "adp-drw-x", "×", {type: "button", "aria-label": "Close drawer", title: "Close (Esc)"});
    closeX.addEventListener("click", closeSiteDrawer);
    const closeFoot = el("button", "btn sm adp-drw-close", "Close", {type: "button"});
    closeFoot.addEventListener("click", closeSiteDrawer);
    const drw = el("div", "adp-drw", null, {
      role: "dialog", "aria-modal": "true", "aria-labelledby": "adp-drw-title", "data-site": site.code || adDrawerSite
    });
    drw.append(
      el("div", "adp-drw-h", [
        el("h3", "", "AD Site " + String(site.code || adDrawerSite).toUpperCase() + " · " + rows.length + " DC" + (rows.length === 1 ? "" : "s"), {id: "adp-drw-title"}),
        closeX
      ]),
      el("dl", "adp-drw-kv", [
        el("dt", "", "Site"), el("dd", "", String(site.code || adDrawerSite).toUpperCase()),
        el("dt", "", "Status"), el("dd", "", stale ? (sevWord(siteSt) + " (not current)") : sevWord(siteSt)),
        el("dt", "", "DCs read"), el("dd", "", (site.read_count != null ? site.read_count : rows.filter(r => r.read).length) + " / " + rows.length),
        el("dt", "", "Max lag"), el("dd", "", site.max_lag_min != null ? fmtLag(site.max_lag_min) : (stale ? "Not read" : "—"))
      ]),
      rows.length
        ? el("div", "adp-dc-list", rows.map(dc => el("article", "adp-dc-card st-" + dc.state, [
            el("div", "adp-dc-top", [
              el("strong", "adp-dc-nm", dc.name),
              el("span", "adp-sev-b " + dc.state, sevIcon(dc.state) + " " + dc.stateWord)
            ]),
            el("dl", "adp-dc-kv", [
              el("dt", "", "Last replication"), el("dd", "", dc.lastRepl),
              el("dt", "", "Lag"), el("dd", "", dc.lag),
              el("dt", "", "Failing partners"), el("dd", dc.failCount ? "is-bad" : "", dc.failing)
            ])
          ])))
        : el("p", "muted", "No domain controllers recorded for this site."),
      el("div", "adp-drw-acts", [closeFoot])
    );
    back.append(drw);
    back.classList.add("on");
    if (focusClose && typeof closeX.focus === "function") {
      try { closeX.focus(); } catch (_) {}
    }
  }

  function openSiteDrawer(siteCode, triggerEl) {
    adDrawerTrigger = triggerEl || document.activeElement;
    adDrawerSite = String(siteCode || "").toLowerCase();
    renderSiteDrawer(true);
  }

  if (document.addEventListener) {
    document.addEventListener("keydown", ev => {
      if (ev.key === "Escape" && adDrawerSite) closeSiteDrawer();
    });
  }

  // ---- Offline Mercator Map (WALL_LAND + portal_site_map_coords) --------------------------------------------------------------
  const MAP_W = 890, MAP_H = 300, MAX_LAT = 82;
  const latY = lat => { const c = Math.max(-MAX_LAT, Math.min(MAX_LAT, lat)) * Math.PI / 180; return (1 - Math.log(Math.tan(c) + 1 / Math.cos(c)) / Math.PI) / 2; };
  const lonX = lon => (lon + 180) / 360;
  const regOf = (lat, lon) => lon <= -25 ? "conus" : (lat >= 34 && lon > -25 && lon <= 50) ? "europe" : (lon > 50 && lat >= 10) ? "pacific" : "afr";
  function fitProj(pts) {
    if (!pts.length) pts = [{lat: 20, lon: -120}, {lat: 55, lon: 140}];
    const lats = pts.map(p => p.lat), lons = pts.map(p => p.lon);
    const padLat = Math.max(8, (Math.max(...lats) - Math.min(...lats)) * 0.30), padLon = Math.max(14, (Math.max(...lons) - Math.min(...lons)) * 0.25);
    const la1 = Math.max(-MAX_LAT, Math.min(...lats) - padLat), la2 = Math.min(MAX_LAT, Math.max(...lats) + padLat);
    const lo1 = Math.max(-180, Math.min(...lons) - padLon), lo2 = Math.min(180, Math.max(...lons) + padLon);
    const base = Math.min(MAP_W, MAP_H * 1.9);
    const zx = (MAP_W * 0.84) / (Math.max(0.04, (lo2 - lo1) / 360) * base);
    const zy = (MAP_H * 0.78) / (Math.max(0.04, Math.abs(latY(la1) - latY(la2))) * base);
    return {cx: (lo1 + lo2) / 2, cy: (latY(la1) + latY(la2)) / 2, sc: base * Math.max(0.95, Math.min(9.0, Math.min(zx, zy)))};
  }
  function toScr(proj, lat, lon) {
    let dx = lonX(lon) - lonX(proj.cx);
    if (dx > 0.5) dx -= 1; else if (dx < -0.5) dx += 1;
    return [MAP_W / 2 + dx * proj.sc, MAP_H / 2 + (latY(lat) - proj.cy) * proj.sc];
  }

  function mapSection(a, sm, stale, refreshFn) {
    const sites = sm.sites || [], placed = sites.filter(s => s.placed && s.lat != null && s.lon != null);
    const unplaced = sites.filter(s => !s.placed || s.lat == null || s.lon == null);
    const corridors = (sm.corridors || []).filter(c => c.both_placed);
    const regCnt = {conus: 0, europe: 0, pacific: 0, afr: 0};
    placed.forEach(s => { regCnt[regOf(s.lat, s.lon)]++; });
    const regOpts = [["all", "All World"], ...[["conus", "CONUS"], ["europe", "Europe"], ["pacific", "Pacific"], ["afr", "Africa/ME"]].filter(r => regCnt[r[0]])];
    if (!regOpts.some(r => r[0] === adRegion)) adRegion = "all";

    const regSeg = el("div", "adp-seg", regOpts.map(r => {
      const b = el("button", "", r[1], {type: "button", "aria-pressed": String(adRegion === r[0])});
      b.addEventListener("click", () => { adRegion = r[0]; refreshFn(); });
      return b;
    }), {role: "group", "aria-label": "Map region"});
    const lagCb = el("input", "", null, {type: "checkbox", "aria-label": "Show lag labels"});
    lagCb.checked = !!adShowLag; lagCb.addEventListener("change", () => { adShowLag = !!lagCb.checked; refreshFn(); });
    const issCb = el("input", "", null, {type: "checkbox", "aria-label": "Issues only"});
    issCb.checked = !!adIssuesOnly; issCb.addEventListener("change", () => { adIssuesOnly = !!issCb.checked; refreshFn(); });

    const frame = el("div", "adp-map-frame");
    const svg = sv("svg", {class: "adp-map-svg", viewBox: "0 0 " + MAP_W + " " + MAP_H, role: "img", "aria-label": "AD Site and Replication Map"});
    const regPts = adRegion === "all" ? placed : placed.filter(s => regOf(s.lat, s.lon) === adRegion);
    const proj = fitProj(regPts.length ? regPts : placed);

    for (let lon = -150; lon <= 150; lon += 30) {
      const p1 = toScr(proj, MAX_LAT, lon), p2 = toScr(proj, -MAX_LAT, lon);
      if (p1[0] >= -20 && p1[0] <= MAP_W + 20) svg.append(sv("line", {class: "adp-grat", x1: p1[0].toFixed(1), y1: 0, x2: p2[0].toFixed(1), y2: MAP_H}));
    }
    for (let lat = -60; lat <= 75; lat += 15) {
      const p = toScr(proj, lat, 0);
      if (p[1] >= -10 && p[1] <= MAP_H + 10) svg.append(sv("line", {class: "adp-grat", x1: 0, y1: p[1].toFixed(1), x2: MAP_W, y2: p[1].toFixed(1)}));
    }
    const land = (typeof window !== "undefined" && window.WALL_LAND) || [], dParts = [];
    for (let i = 0; i < land.length; i++) {
      const ring = land[i]; if (!ring || ring.length < 4) continue;
      let seg = "", prevX = null;
      for (let j = 0; j < ring.length; j += 2) {
        const pt = toScr(proj, ring[j + 1], ring[j]);
        seg += (j === 0 || (prevX != null && Math.abs(pt[0] - prevX) > MAP_W * 0.45) ? "M" : "L") + pt[0].toFixed(1) + "," + pt[1].toFixed(1);
        prevX = pt[0];
      }
      dParts.push(seg + "Z");
    }
    if (dParts.length) svg.append(sv("path", {class: "adp-land", d: dParts.join(" ")}));

    const byCode = {};
    placed.forEach(s => { const xy = toScr(proj, s.lat, s.lon); byCode[s.code] = Object.assign({}, s, {x: xy[0], y: xy[1]}); });
    const linksG = sv("g"), lagsG = sv("g"), pinsG = sv("g");
    const drawOrder = {ok: 0, unknown: 1, stale: 1, warn: 2, crit: 3};
    corridors.filter(c => byCode[c.a] && byCode[c.b] && (!adIssuesOnly || effSt(c.status, stale) !== "ok"))
      .slice().sort((x, y) => (drawOrder[effSt(x.status, stale)] || 0) - (drawOrder[effSt(y.status, stale)] || 0))
      .forEach((c, idx) => {
        const sa = byCode[c.a], sb = byCode[c.b], st = effSt(c.status, stale);
        const dx = sb.x - sa.x, dy = sb.y - sa.y, dist = Math.hypot(dx, dy) || 1;
        const bend = (idx % 2 === 0 ? -1 : 1) * Math.min(34, Math.max(12, dist * 0.14));
        const mx = (sa.x + sb.x) / 2 - (dy / dist) * bend, my = (sa.y + sb.y) / 2 + (dx / dist) * bend;
        const qx = 0.25 * sa.x + 0.5 * mx + 0.25 * sb.x, qy = 0.25 * sa.y + 0.5 * my + 0.25 * sb.y;
        const isHi = adSelCell && (adSelCell === c.a + ">" + c.b || adSelCell === c.b + ">" + c.a);
        const dStr = "M" + sa.x.toFixed(1) + "," + sa.y.toFixed(1) + " Q" + mx.toFixed(1) + "," + my.toFixed(1) + " " + sb.x.toFixed(1) + "," + sb.y.toFixed(1);
        const onPick = () => { const chosen = pickCorridorCell(sm, c.a, c.b, stale); if (chosen) adSelCell = chosen; refreshFn(); };
        const pEl = sv("path", {class: "adp-rlink st-" + st + (isHi ? " hi" : ""), d: dStr}, [sv("title", {}, [c.a.toUpperCase() + " ↔ " + c.b.toUpperCase() + " · " + sevWord(st) + " · max " + fmtLag(c.max_lag_min)])]);
        const hEl = sv("path", {class: "adp-rlink-hit", d: dStr});
        pEl.addEventListener("click", onPick); hEl.addEventListener("click", onPick);
        linksG.append(pEl, hEl);
        if (adShowLag && (st !== "ok" || adRegion !== "all" || (placed.length <= 8 && dist > 80))) {
          const txt = fmtLag(c.max_lag_min) + (st === "crit" ? " ×" : st === "warn" ? " !" : "");
          const pw = Math.max(28, txt.length * 5.8 + 8);
          const pg = sv("g", {class: "adp-lag-pill st-" + st, transform: "translate(" + qx.toFixed(1) + "," + qy.toFixed(1) + ")"}, [
            sv("rect", {x: (-pw / 2).toFixed(1), y: -7.5, width: pw.toFixed(1), height: 15}),
            sv("text", {x: 0, y: 0.5}, [txt])
          ]);
          pg.addEventListener("click", onPick); lagsG.append(pg);
        }
      });

    const placedBoxes = [], offsets = [[14, -22], [14, 8], [-82, -22], [-82, 8], [14, -44], [-82, -44], [14, 28], [-82, 28]];
    placed.forEach(s => {
      const ps = byCode[s.code], st = effSt(s.worst, stale), lbl = s.code.toUpperCase() + " · " + s.dc_count + "DC " + sevIcon(st);
      const bw = Math.max(66, lbl.length * 5.9 + 12), bh = 19;
      let chosen = null;
      for (const off of offsets) {
        const bx = Math.max(6, Math.min(MAP_W - bw - 6, ps.x + off[0])), by = Math.max(6, Math.min(MAP_H - bh - 6, ps.y + off[1]));
        const cand = {l: bx, r: bx + bw, t: by, b: by + bh};
        if (!placedBoxes.some(b => cand.l < b.r + 3 && b.l < cand.r + 3 && cand.t < b.b + 3 && b.t < cand.b + 3)) { chosen = cand; break; }
      }
      if (!chosen) chosen = {l: Math.max(6, Math.min(MAP_W - bw - 6, ps.x + 12)), r: 0, t: Math.max(6, Math.min(MAP_H - bh - 6, ps.y - 22)), b: 0};
      chosen.r = chosen.l + bw; chosen.b = chosen.t + bh; placedBoxes.push(chosen);
      const rx = chosen.l - ps.x, ry = chosen.t - ps.y, ax = chosen.l > ps.x ? rx : chosen.r < ps.x ? chosen.r - ps.x : rx + bw / 2, ay = chosen.t > ps.y ? ry : chosen.b < ps.y ? chosen.b - ps.y : ry + bh / 2;
      const isSel = adSelCell && (adSelCell.startsWith(s.code + ">") || adSelCell.endsWith(">" + s.code));
      const cg = sv("g", {
        class: "adp-callout st-" + st + (isSel ? " sel" : ""),
        transform: "translate(" + ps.x.toFixed(1) + "," + ps.y.toFixed(1) + ")",
        role: "button", tabindex: "0",
        "data-site-callout": s.code,
        "aria-label": "Inspect DCs in site " + s.code.toUpperCase() + " (" + s.dc_count + " DCs, " + sevWord(st) + ")"
      }, [
        sv("line", {x1: 0, y1: 0, x2: ax.toFixed(1), y2: ay.toFixed(1)}),
        sv("circle", {cx: 0, cy: 0, r: isSel ? 5.2 : 4.2}),
        sv("rect", {x: rx.toFixed(1), y: ry.toFixed(1), width: bw.toFixed(1), height: bh, rx: 4, ry: 4}),
        sv("text", {x: (rx + 6).toFixed(1), y: (ry + bh / 2 + 0.5).toFixed(1)}, [lbl]),
        sv("title", {}, [s.code.toUpperCase() + " · " + s.read_count + "/" + s.dc_count + " DCs read · " + sevWord(st) + " · click to inspect DCs"])
      ]);
      const activateCallout = () => {
        const mCell = pickSiteCell(sm, s.code);
        if (mCell) adSelCell = mCell;
        openSiteDrawer(s.code, cg);
        refreshFn();
      };
      cg.addEventListener("click", activateCallout);
      cg.addEventListener("keydown", ev => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          activateCallout();
        }
      });
      pinsG.append(cg);
    });
    svg.append(linksG, lagsG, pinsG);
    frame.append(svg);

    const selAgg = adSelCell && sm.site_pairs ? sm.site_pairs[adSelCell] : null;
    frame.append(el("div", "adp-map-foot", [
      el("div", "adp-map-leg", [["l-crit", "Critical"], ["l-warn", "Warning"], ["l-ok", "OK"], ["l-unk", "Not read / Stale"]].map(([c, t]) => el("span", "adp-leg-i", [el("i", "adp-leg-dot " + c), t]))),
      el("span", "adp-map-sel", selAgg ? (selAgg.src_site.toUpperCase() + " → " + selAgg.dst_site.toUpperCase() + " · " + fmtLag(selAgg.max_lag_min) + " max · " + selAgg.pair_count + " DC pair(s)") : "Select a site callout or link to inspect")
    ]));
    const uStrip = el("div", "adp-unplaced-strip", unplaced.length
      ? [el("span", "", "Unplaced sites (no map coords):"), ...unplaced.map(s => {
          const st = effSt(s.worst, stale), chipB = el("button", "adp-site-chip " + st, s.code.toUpperCase() + " · " + s.read_count + "/" + s.dc_count + " DC · " + sevIcon(st) + " " + fmtLag(s.max_lag_min), {type: "button", "data-site-chip": s.code, "aria-label": "Inspect DCs in site " + s.code.toUpperCase()});
          chipB.addEventListener("click", () => { const mc = pickSiteCell(sm, s.code); if (mc) adSelCell = mc; openSiteDrawer(s.code, chipB); refreshFn(); });
          return chipB;
        })]
      : [el("span", "", placed.length ? ("All " + placed.length + " AD sites plotted with coordinates.") : "No AD site coordinates configured in portal_site_map_coords.")]);

    const tools = el("div", "adp-map-tools", [regSeg, el("label", "adp-chk", [lagCb, el("span", "", "Lag labels")]), el("label", "adp-chk", [issCb, el("span", "", "Issues only")])]);
    return sec("Replication map", placed.length + " mapped · " + corridors.length + " links", null, [tools, frame, uStrip], "ad-map");
  }

  // ---- Site × Site Replication Matrix + Codex A Drill-down --------------------------------------------------------------------
  function matrixSection(a, m, sm, stale, refreshFn) {
    const sites = sm.sites || [], pairs = sm.pairs || [], sp = sm.site_pairs || {};
    const badPairs = pairs.filter(p => p.status !== "ok");
    if (!adSelCell || !sp[adSelCell]) adSelCell = defaultCell(sm);

    const coverage = !replRead(m.run) ? note("warn", "Replication was not read in full in this run: " + replWhy(m.run) + ". " +
      (m.links.length ? "The links below were seen; the others are not known." : "Only recorded links are shown."))
      : !replAll(m.run) ? note("warn", replWhy(m.run)) : null;

    const kids = [coverage].filter(Boolean);
    if (badPairs.length) {
      kids.push(el("div", "adp-triage-strip", badPairs.map(p => {
        const st = effSt(p.status, stale);
        const btn = el("button", "adp-triage-item " + st, [
          el("span", "adp-sev-b " + st, sevIcon(st) + " " + (st === "crit" ? p.failures + "f" : st === "warn" ? "LATE" : "UNREAD")),
          el("div", "adp-triage-main", [
            el("div", "adp-triage-pair", (p.src_site || "").toUpperCase() + ":" + (p.src_short || p.src) + " → " + (p.dst_site || "").toUpperCase() + ":" + (p.dst_short || p.dst), {title: p.src + " → " + p.dst}),
            el("div", "adp-triage-err", p.error || "Replication alert")
          ]),
          el("div", "adp-triage-val", fmtLag(p.lag_min))
        ], {type: "button"});
        btn.addEventListener("click", () => { adSelCell = (p.src_site || "") + ">" + (p.dst_site || ""); refreshFn(); });
        return btn;
      })));
    }

    const makeSiteHdrBtn = (s, isRow) => {
      const b = el("button", "adp-mx-site-btn" + (isRow ? " is-row" : ""), s.code.toUpperCase(), {
        type: "button",
        "data-site-hdr": s.code,
        title: s.code.toUpperCase() + " (" + s.dc_count + " DCs) — click to inspect DCs",
        "aria-label": "Inspect DCs in site " + s.code.toUpperCase() + " (" + s.dc_count + " DCs)"
      });
      b.addEventListener("click", () => {
        const mc = pickSiteCell(sm, s.code);
        if (mc) adSelCell = mc;
        openSiteDrawer(s.code, b);
        refreshFn();
      });
      return b;
    };
    const dense = sites.length > 8;
    const mxTbl = el("table", "adp-mx-tbl" + (dense ? " dense" : ""), null, {"aria-label": "Replication matrix"});
    mxTbl.append(el("thead", "", el("tr", "", [el("th", "corner", "Src↓ Dst→"), ...sites.map(s => el("th", "", makeSiteHdrBtn(s, false), {title: s.code.toUpperCase() + " (" + s.dc_count + " DCs) — click to inspect DCs"}))])));
    mxTbl.append(el("tbody", "", sites.map(sr => el("tr", "", [
      el("th", "rh", makeSiteHdrBtn(sr, true), {title: sr.code.toUpperCase() + " (" + sr.dc_count + " DCs) — click to inspect DCs"}),
      ...sites.map(ds => {
        const k = sr.code + ">" + ds.code, agg = sp[k], isIntra = sr.code === ds.code;
        if (!agg) {
          const unreadSite = stale || ds.repl_read_count < ds.dc_count;
          return el("td", "", el("span", "adp-mcell empty", isIntra ? "—" : (unreadSite ? "?" : "·"), {title: unreadSite ? "Not read" : "Not replication partners"}));
        }
        const st = effSt(agg.status, stale), lagTxt = fmtLag(agg.max_lag_min), isSel = adSelCell === k;
        const lbl = (st === "unknown" || st === "stale") ? "?" : st === "crit" ? (dense ? agg.failures + "f" : "×" + lagTxt)
          : st === "warn" ? (dense ? lagTxt : "!" + lagTxt) : (dense ? lagTxt : "✓" + lagTxt);
        const btn = el("button", "adp-mcell " + st + (isIntra ? " intra" : "") + (isSel ? " sel" : ""), lbl, {type: "button", "aria-pressed": String(isSel), title: sr.code.toUpperCase() + " → " + ds.code.toUpperCase() + " · " + agg.pair_count + " pairs"});
        btn.addEventListener("click", () => { adSelCell = k; refreshFn(); });
        return el("td", "", btn);
      })
    ]))));

    const agg = adSelCell ? sp[adSelCell] : null;
    const insp = el("aside", "adp-insp", null, {"aria-label": "Selected site pair DC drill-down"});
    if (!agg) {
      insp.append(el("p", "muted", "Select any site cell or map corridor to inspect DC replication pairs."));
    } else {
      const ast = effSt(agg.status, stale);
      const routeTitle = agg.src_site === agg.dst_site ? (agg.src_site.toUpperCase() + " INTRA-SITE") : (agg.src_site.toUpperCase() + " → " + agg.dst_site.toUpperCase());
      const stCnt = {};
      (agg.pairs || []).forEach(p => { const pst = effSt(p.status, stale); stCnt[pst] = (stCnt[pst] || 0) + 1; });
      insp.append(el("div", "adp-route-hero " + ast, [
        el("span", "adp-sev-b " + ast, sevIcon(ast) + " " + sevWord(ast)),
        el("span", "adp-route-big", routeTitle),
        el("div", "adp-facts", [
          el("span", "", [el("strong", "", fmtLag(agg.max_lag_min)), stale ? " last-known max" : " max lag"]),
          el("span", "", agg.pair_count + " DC pair" + (agg.pair_count === 1 ? "" : "s")),
          el("span", "", Object.keys(stCnt).map(k => stCnt[k] + " " + sevWord(k).toLowerCase()).join(" · "))
        ])
      ]));
      const revKey = agg.dst_site + ">" + agg.src_site;
      if (agg.src_site !== agg.dst_site && sp[revKey]) {
        const rb = el("button", "btn sm adp-rev-btn", "Reverse direction ↔", {type: "button"});
        rb.addEventListener("click", () => { adSelCell = revKey; refreshFn(); });
        insp.append(rb);
      }
      insp.append(el("div", "adp-list-top", [el("span", "", "Source → destination"), el("span", "", "Lag / status")]));
      const pList = el("div", "adp-pair-list", (agg.pairs || []).map((p, idx) => {
        const pst = effSt(p.status, stale), pk = (p.src || "") + ">" + (p.dst || "");
        const openNow = Object.prototype.hasOwnProperty.call(adOpenPairs, pk) ? !!adOpenPairs[pk] : (pst !== "ok" || idx === 0);
        const det = el("details", "adp-pair " + pst, null, openNow ? {open: ""} : null);
        det.addEventListener("toggle", () => { adOpenPairs[pk] = det.open; });
        const bTxt = pst === "crit" && p.failures ? (p.failures + "f · " + fmtLag(p.lag_min)) : fmtLag(p.lag_min);
        det.append(el("summary", "", [
          el("span", "adp-endpoints", (p.src_site || "").toUpperCase() + " " + (p.src_short || p.src) + " → " + (p.dst_site || "").toUpperCase() + " " + (p.dst_short || p.dst), {title: p.src + " → " + p.dst}),
          el("span", "adp-pair-meta " + pst, el("span", "adp-sev-b " + pst, sevIcon(pst) + " " + bTxt))
        ]));
        det.append(el("div", "adp-fullhost", [el("span", "", p.src + " → " + p.dst)]));
        const partsEl = el("div", "adp-partitions", (p.partitions || []).map(pt => {
          const ptSt = effSt(pt.st || pt.status, stale);
          return el("div", "adp-partition " + ptSt, [
            el("strong", "", pt.nc || "Partition"),
            el("span", "adp-part-lag", fmtLag(pt.lag_min != null ? pt.lag_min : pt.lag) + (pt.failures ? " · " + pt.failures + " failures" : ""))
          ]);
        }));
        if (p.error) partsEl.append(el("div", "adp-part-err", p.error));
        det.append(partsEl);
        const cmdText = "repadmin /showrepl " + p.dst + " /verbose";
        const cmdPre = el("pre", "adp-cmd", cmdText);
        const copyBtn = el("button", "btn sm adp-copy", "Copy", {type: "button"});
        det.append(cmdPre, el("div", "adp-pair-acts", copyBtn));
        return det;
      }));
      insp.append(pList);
    }

    kids.push(el("div", "adp-mx-split", [el("div", "adp-mx-box", mxTbl), insp]));
    const okN = pairs.filter(p => effSt(p.status, stale) === "ok").length;
    return sec("Replication matrix", pairs.length ? (okN + "/" + pairs.length + " pairs OK") : null, null, kids, "ad-replication");
  }

  function condsAndTrendSection(m, sm, stale, refreshFn) {
    const conds = buildConds(m, sm, stale), q = condQuery.trim().toLowerCase();
    const shown = conds.filter(c => (condBucket === "all" || c.bucket === condBucket) && (!q || (c.obj + " " + c.site + " " + c.title + " " + c.detail).toLowerCase().includes(q)));
    const seg = el("div", "adp-seg", [["all", "All"], ["err", "Sustained"], ["down", "Not read"]].map(([k, lab]) => {
      const b = el("button", "", lab, {type: "button", "aria-pressed": String(condBucket === k)});
      b.addEventListener("click", () => { condBucket = k; refreshFn(); });
      return b;
    }), {role: "group", "aria-label": "Filter AD conditions"});
    const qIn = el("input", "adp-q", null, {type: "search", placeholder: "Filter DC, site, error…", value: condQuery, "aria-label": "Filter AD conditions"});
    qIn.addEventListener("input", () => { condQuery = qIn.value; refreshFn(); });
    const cList = el("div", "adp-cond-list", shown.length ? shown.map(c => {
      const row = el("button", "adp-cond-row " + c.sev, [
        el("span", "adp-sev-b " + c.sev, sevIcon(c.sev) + " " + (c.sev === "crit" ? "CRIT" : c.sev === "warn" ? "WARN" : "UNREAD")),
        el("div", "adp-cond-main", [el("div", "adp-cond-obj", c.obj, {title: c.obj}), el("div", "adp-cond-ti", c.title + (c.detail ? " · " + c.detail : ""), {title: c.detail})]),
        el("div", "adp-cond-meta", [el("div", "", c.val_text), el("div", "", c.site)])
      ], {type: "button"});
      row.addEventListener("click", () => { if (c.cellKey) { adSelCell = c.cellKey; refreshFn(); document.getElementById("ad-replication").scrollIntoView({behavior: "smooth"}); } });
      return row;
    }) : [el("p", "muted", conds.length ? "No AD conditions match the current filter." : (stale ? "Feed stale — no current conditions verified (shown grey)." : "No active AD replication conditions."))]);
    const leftCard = el("div", "card adp-cond-card", [
      el("div", "adp-subh", [el("h3", "", "Active AD conditions"), el("span", "muted", conds.length ? (shown.length + " of " + conds.length) : "0")]),
      el("div", "adp-cond-flt", [seg, qIn]),
      cList
    ]);

    const hist = (m.hist || []).slice(-12);
    const vals = hist.length ? hist.map(h => Math.max(0, (h.c || 0) * 600 + (h.w || 0) * 390 + (sm.max_lag_min || 10))) : [sm.max_lag_min || 0];
    const W = 480, H = 135, pl = 36, pr = 10, pt = 10, pb = 20, cw = W - pl - pr, ch = H - pt - pb;
    const maxY = Math.max(1600, ...vals, 60), yOf = v => pt + ch - Math.min(1, Math.max(0, v / maxY)) * ch;
    const xOf = i => pl + (vals.length === 1 ? cw / 2 : (i / (vals.length - 1)) * cw);
    const yC = yOf(1440), yW = yOf(360);
    const trSvg = sv("svg", {class: "adp-lag-svg", viewBox: "0 0 " + W + " " + H, role: "img", "aria-label": "AD replication lag trend"}, [
      sv("rect", {x: pl, y: pt, width: cw, height: Math.max(0, yC - pt).toFixed(1), fill: "var(--critical-bg)"}),
      sv("rect", {x: pl, y: yC.toFixed(1), width: cw, height: Math.max(0, yW - yC).toFixed(1), fill: "var(--warning-bg)"}),
      sv("line", {x1: pl, y1: yC.toFixed(1), x2: W - pr, y2: yC.toFixed(1), stroke: "var(--critical)", "stroke-dasharray": "4 3", "stroke-width": 1}),
      sv("line", {x1: pl, y1: yW.toFixed(1), x2: W - pr, y2: yW.toFixed(1), stroke: "var(--warning)", "stroke-dasharray": "4 3", "stroke-width": 1}),
      sv("text", {x: pl - 4, y: (yC + 3).toFixed(1), "text-anchor": "end", fill: "var(--critical)", "font-size": 9, "font-family": "var(--mono)"}, ["24h"]),
      sv("text", {x: pl - 4, y: (yW + 3).toFixed(1), "text-anchor": "end", fill: "var(--warning)", "font-size": 9, "font-family": "var(--mono)"}, ["6h"]),
      sv("line", {x1: pl, y1: pt + ch, x2: W - pr, y2: pt + ch, stroke: "var(--edge)", "stroke-width": 1}),
      sv("path", {d: vals.map((v, i) => (i === 0 ? "M" : "L") + xOf(i).toFixed(1) + " " + yOf(v).toFixed(1)).join(" "), fill: "none", stroke: stale ? "var(--unknown)" : "var(--accent)", "stroke-width": 2, "stroke-dasharray": stale ? "4 3" : null}),
      ...vals.map((v, i) => sv("circle", {cx: xOf(i).toFixed(1), cy: yOf(v).toFixed(1), r: 2.8, fill: stale ? "var(--unknown)" : (v >= 1440 ? "var(--critical)" : v >= 360 ? "var(--warning)" : "var(--accent)")}))
    ]);
    const rightCard = el("div", "card adp-cond-card", [
      el("div", "adp-subh", [el("h3", "", "Replication lag trend (Warn 6h / Crit 24h)"), el("span", "muted", stale ? "Stale" : sm.max_lag_failing ? "never replicated / failing" : fmtLag(sm.max_lag_min))]),
      trSvg
    ]);
    return sec("Active AD conditions & lag", conds.length, null, [el("div", "adp-bottom-grid", [leftCard, rightCard])]);
  }

  // ---- Domain Controllers Table + Panel + Teams Share --------------------------------------------------------------------------
  function dcPanel(a, d) {
    const heading = el("h3", "", [d.dc, " ", staleJob(a) ? chip("unknown", "?") : chip(d.now)]);
    const close = el("a", "adp-close", "×"); close.href = "#ad-dcs"; close.setAttribute("aria-label", "Close DC details");
    const fields = [["AD site", d.site], ["Domain", d.domain], ["DNS host", d.dns_host], ["DSA GUID", d.dsa_guid],
                    ["DC read", d.read ? "Yes" : "No"], ["Replication read in full", d.repl_read ? "Yes" : "No"]];
    const facts = el("dl", "adp-facts", fields.flatMap(([k, v]) => [el("dt", "", k), el("dd", "", v || "Unknown")]));
    const problems = [...new Set([d.worst, ...(d.problem_texts || [])].filter(Boolean))];
    const panel = el("aside", "card adp-panel", [heading, close, freshness(a), facts, el("h4", "", "Problems in this run"),
      problems.length ? el("ul", "", problems.map(t => el("li", "", t))) : el("p", "muted", "No problem text recorded.")]);
    panel.id = "ad-dc-" + idOf(d); panel.tabIndex = -1;
    return panel;
  }

  let dcFilterSev = "all", dcQuery = "", dcAllExpanded = false;
  const dcSel = new Set();
  let dcLastSelId = null;
  function dcToServer(a, m, d, whyIn) {
    // 1.162.4 gate: the Teams card never carries d.worst (raw LDAP / dcdiag text) - only the stale-DSA and SolarWinds notes
    const why = d.stale_dsa ? "Two NTDS objects for " + String(d.dc || "").toUpperCase() + " - stale DSA, metadata cleanup"
      : (/^SolarWinds: /.test(String(whyIn || "")) ? String(whyIn) : "");
    const sev = staleJob(a) ? "unknown" : d.now;
    const stLab = staleJob(a) ? "Not current" : (d.worst === "not polled" ? "Not reached" : (WORD[d.now] || d.now));
    const problems = [];   // 1.162.4 gate: the Teams card gives the status word only - d.worst and problem_texts are raw LDAP / dcdiag text
    const findings = sev === "ok" ? [] : (problems.length ? problems : [stLab]).map(p => ({
      sev, sevLabel: stLab, title: p, evidence: d.site ? "AD site " + d.site : "",
      whatToDo: "Run repadmin /showrepl " + d.dc + " and check DC services."
    }));
    return {host: nameOf(m, d), ip: "", sev: d.worst === "not polled" ? "unknown" : sev, statusLabel: stLab,
      worst: why || (sev === "ok" ? "All checks passed" : stLab), summary: why || stLab,   // 1.162.4 gate: never d.worst (raw text)
      findings, totalFindings: findings.length, cappedCount: 0};
  }
  function adCopyCtx(a, m) {
    const dt = (m.run && (m.run.at_shown || m.run.read_at)) || "";
    return {site: (m.run && m.run.domain) || "", report: "Active Directory health", dateTime: dt, url: typeof location === "undefined" ? "" : (window.SAPortalCopy && window.SAPortalCopy.shareUrl ? window.SAPortalCopy.shareUrl(location.href) : location.origin + location.pathname)};   // 1.162.4 gate: no token from the address
  }
  function dcTable(a, m) {
    const sws = swOf(a.sw), n = m.times.length;
    const pc = window.SAPortalCopy && typeof window.SAPortalCopy.createSplitControl === "function" ? window.SAPortalCopy : null;
    const swRank = d => { const s = swFor(sws, d, m); return s && s[1] === "critical" ? 0 : s && s[1] === "warning" ? 1 : 2; };
    const dcs = m.dcs.slice().sort((x, y) => (RANK[x.now] - RANK[y.now]) || (swRank(x) - swRank(y)) || x.dc.localeCompare(y.dc));
    const validIds = new Set(dcs.map(idOf));
    for (const k of [...dcSel]) if (!validIds.has(k)) dcSel.delete(k);
    const copyBar = pc ? pc.createFeedbackBar() : null;
    let syncSel = () => {}, entries = [];
    const shownEntries = () => { const q = dcQuery.trim().toLowerCase(); return entries.filter(e => (dcFilterSev === "all" || e.srv.sev === dcFilterSev) && (!q || e.hay.includes(q))); };
    const selectedEntries = () => entries.filter(e => dcSel.has(e.id));
    entries = dcs.map(d => {
      const id = idOf(d), s = swFor(sws, d, m);
      const why = [d.worst, d.stale_dsa ? "Two NTDS objects for " + d.dc.toUpperCase() + " - stale DSA, metadata cleanup" : ""].filter((x, i, xs) => x && xs.indexOf(x) === i).join("; ") ||
                  (s && s[1] === "critical" ? "SolarWinds: " + s[0] + ", AD answers" : "");
      const srv = dcToServer(a, m, d, why);
      const sample = s && d.node_id != null && a.sw.age != null ? el("div", "muted", (a.sw.stale ? "last known · " : "") + ago(a.sw.age)) : null;
      const tr = el("tr", staleJob(a) ? "r-unknown" : d.now !== "ok" ? "r-" + d.now : "");
      tr.dataset.dc = id; tr.dataset.sev = srv.sev;
      let cb = null;
      if (pc) {
        cb = pc.createSelBox ? pc.createSelBox(srv.host) : el("input", "srv-sel-cb");
        cb.type = "checkbox"; cb.checked = dcSel.has(id); tr.classList.toggle("srv-selected", cb.checked);
        cb.addEventListener("click", ev => {
          ev.stopPropagation();
          if (ev.shiftKey && dcLastSelId && dcLastSelId !== id) {
            const vis = shownEntries(), aI = vis.findIndex(x => x.id === dcLastSelId), bI = vis.findIndex(x => x.id === id);
            if (aI >= 0 && bI >= 0) {
              const lo = Math.min(aI, bI), hi = Math.max(aI, bI), on = !!cb.checked;
              for (let k = lo; k <= hi; k++) {
                if (on) dcSel.add(vis[k].id); else dcSel.delete(vis[k].id);
                if (vis[k].cb) vis[k].cb.checked = on;
                vis[k].tr.classList.toggle("srv-selected", on);
              }
            }
          }
          if (cb.checked) dcSel.add(id); else dcSel.delete(id);
          dcLastSelId = id; tr.classList.toggle("srv-selected", !!cb.checked); syncSel();
        });
        cb.addEventListener("change", () => { if (cb.checked) dcSel.add(id); else dcSel.delete(id); tr.classList.toggle("srv-selected", !!cb.checked); syncSel(); });
        tr.append(el("td", "adp-sel-td", cb));
      }
      const strip = el("span", "adp-trend");
      strip.setAttribute("role", "img"); strip.setAttribute("aria-label", d.dc + ": the last " + n + " runs");
      d.trend.forEach((x, k) => { const i = el("i", "k-" + (x || "none")); i.title = (m.times[k] || "") + ": " + (WORD[x] || "no run"); strip.append(i); });
      const since = d.now !== "ok" ? "since " + hhmm(d.since_shown) + " · " + d.runs_since + (d.longer ? "+" : "") + (d.runs_since === 1 && !d.longer ? " run" : " runs")
                                    : d.runs_since >= n ? "OK all " + n + " runs" : "OK since " + hhmm(d.since_shown);
      const link = el("a", "", el("b", "", nameOf(m, d))); link.href = "#ad-dc-" + encodeURIComponent(id);
      const discBtn = el("button", "ops-disc", [el("span", "ops-arr", "\u25b8"), String((d.problem_texts || []).length || 0) + " checks"]);
      discBtn.type = "button"; discBtn.setAttribute("aria-expanded", "false");
      discBtn.addEventListener("click", ev => {
        ev.preventDefault();
        const openNow = panel.classList.toggle("open");
        discBtn.setAttribute("aria-expanded", String(openNow));
        const arr = discBtn.querySelector(".ops-arr");
        if (arr) arr.textContent = openNow ? "\u25be" : "\u25b8";
      });
      tr.append(el("td", "adp-dc", [link, " ", discBtn, why ? el("div", "adp-why", why) : null]),
                el("td", "adp-wide", d.site || "Site unknown"),
                el("td", "", staleJob(a) ? chip("unknown", "?") : chip(d.now, d.worst === "not polled" ? "not polled" : undefined)),
                el("td", "", since), el("td", "", strip),
                el("td", "", [s ? ((a.sw.stale || a.down) && d.node_id != null ? chip("unknown", "? · " + s[0]) : chip(s[1] || "unknown", s[0])) : el("span", "muted", a.sw.on ? "not matched" : "not read"), sample]),
                el("td", "adp-wide", why || el("span", "muted", "-")));
      if (pc) {
        const sp = (pc.createShareControl || pc.createSplitControl)({
          cls: "sm", scope: "server", title: "Share " + srv.host + " status to Teams", ariaLabel: "Share " + srv.host + " to Teams",
          onShare: (btn, finish) => {
            const cx = adCopyCtx(a, m), fmt = pc.formatOneServer(srv, cx), pic = pc.drawOneServerCard(srv, cx);
            return pc.shareToTeams({plain: fmt.plain, html: fmt.html, canvas: pic.canvas, dataUrl: pic.dataUrl, width: 700, alt: srv.host + " status card", filename: srv.host + ".png", button: btn, focusEl: btn, bar: copyBar, onDone: finish});
          }
        });
        tr.append(el("td", "adp-copy-td", sp));
      }
      const panel = dcPanel(a, d);
      if (dcAllExpanded) panel.classList.add("open");
      return {id, d, srv, tr, cb, panel, hay: (srv.host + " " + (d.site || "") + " " + srv.statusLabel + " " + why).toLowerCase()};
    });
    const tools = el("div", "adp-tools");
    let copyAllSp = null, selCnt = null, selClr = null;
    syncSel = () => {
      const nsel = selectedEntries().length, nsh = shownEntries().length;
      if (selCnt) { selCnt.textContent = nsel + " selected"; selCnt.classList.toggle("has-sel", nsel > 0); }
      if (selClr) selClr.hidden = nsel === 0;
      if (copyAllSp && copyAllSp.setSelection) copyAllSp.setSelection(nsel, nsh, "DC");
      else if (copyAllSp && copyAllSp.setCount) copyAllSp.setCount(nsel || nsh);
    };
    const applyFilter = () => {
      const vis = new Set(shownEntries());
      entries.forEach(e => { e.tr.hidden = !vis.has(e); e.panel.classList.toggle("open", dcAllExpanded && vis.has(e)); });
      syncSel();
    };
    if (pc) {
      const pills = el("div", "adp-pills", [["all", "All"], ["critical", "Critical"], ["warning", "Warning"], ["unknown", "Not reached"], ["ok", "OK"]].map(([k, lab]) => {
        const b = el("button", "btn sm", lab, {type: "button", "aria-pressed": String(dcFilterSev === k)});
        b.addEventListener("click", () => { dcFilterSev = k; pills.querySelectorAll("button").forEach(x => x.setAttribute("aria-pressed", String(x === b))); applyFilter(); });
        return b;
      }), {role: "group", "aria-label": "Filter DCs by severity"});
      const qIn = el("input", "adp-q", null, {type: "search", value: dcQuery, placeholder: "Filter DCs…", "aria-label": "Filter domain controllers"});
      qIn.addEventListener("input", () => { dcQuery = qIn.value; applyFilter(); });
      const expBtn = el("button", "btn sm", dcAllExpanded ? "Collapse all" : "Expand all", {type: "button"});
      expBtn.addEventListener("click", () => { dcAllExpanded = !dcAllExpanded; expBtn.textContent = dcAllExpanded ? "Collapse all" : "Expand all"; applyFilter(); });
      selCnt = pc.createSelCount ? pc.createSelCount() : el("span", "srv-sel-count", "0 selected");
      selClr = pc.createSelClear ? pc.createSelClear(() => { dcSel.clear(); dcLastSelId = null; entries.forEach(e => { if (e.cb) e.cb.checked = false; e.tr.classList.remove("srv-selected"); }); syncSel(); }) : el("button", "btn sm srv-sel-clear", "Clear");
      const selCue = pc.createSelCue ? pc.createSelCue() : el("span", "srv-sel-cue", "Tick rows to select");
      copyAllSp = (pc.createShareControl || pc.createSplitControl)({
        cls: "pri adp-copy-all", scope: "all", withCount: true, count: entries.length, title: "Share shown DCs to Teams", ariaLabel: "Share shown DCs to Teams",
        isEmpty: () => !(selectedEntries().length || shownEntries().length),
        onShare: (btn, finish) => {
          const picked = selectedEntries(), srvs = (picked.length ? picked : shownEntries()).map(e => e.srv);
          if (!srvs.length) { finish(); return Promise.resolve(); }
          const cx = adCopyCtx(a, m), fmt = pc.formatAllShown(srvs, cx), pic = pc.drawAllShownCard(srvs, cx);
          return pc.shareToTeams({plain: fmt.plain, html: fmt.html, canvas: pic.canvas, dataUrl: pic.dataUrl, width: 700, alt: "Active Directory DCs card", filename: "ad-dcs.png", button: btn, focusEl: btn, bar: copyBar, onDone: finish});
        }
      });
      tools.append(pills, qIn, el("span", "adp-tools-r", [expBtn, copyAllSp, selCnt, selClr, selCue].filter(Boolean)));
      applyFilter();
    }
    const cols = [["DC"], ["Site", "adp-wide"], ["Now"], ["Since"], ["Last 24 h (" + n + "r)"], ["SolarWinds"], ["Details", "adp-wide"]];
    if (pc) { cols.unshift(["", "adp-sel-th"]); cols.push(["Share"]); }
    const leg = el("p", "adp-leg", [["ok", "OK"], ["warning", "Warning"], ["critical", "Critical"], ["none", "No run"]].map(([k, t]) => el("span", "", [el("i", "k-" + k), t])));
    const kids = [pc ? tools : null, table(cols, entries.map(e => e.tr), "adp-dcs"), copyBar, leg, ...entries.map(e => e.panel)].filter(Boolean);
    return sec("Domain controllers", m.dcs.length, "worst first · a square is one run", kids, "ad-dcs");
  }

  // ---- 7-day history chart + runs table ----------------------------------------------------------------------------------------
  function windows(hist) {
    const out = [], by = {};
    hist.forEach(h => {
      const k = Math.floor(Date.parse(h.at) / 72e5);
      if (!(k in by)) { by[k] = out.length; out.push({k, at: h.at_shown, c: 0, w: 0}); }
      const o = out[by[k]];
      if (h.c > o.c || (h.c === o.c && h.w > o.w)) { o.c = h.c; o.w = h.w; o.at = h.at_shown; }
    });
    return out;
  }
  function chart(m) {
    const box = el("div", "card adp-chart");
    const drawChart = () => {
      box.querySelectorAll("svg").forEach(x => x.remove());
      const ws = windows(m.hist), W = Math.max(480, box.clientWidth - 24), H = 190, L = 28, B = 22, n = Math.max(ws.length, 12), bw = (W - L) / n;
      const max = Math.max(4, ...ws.map(h => h.c + h.w)), y = v => (H - B) - v / max * (H - B - 10);
      const s = document.createElementNS(SVG, "svg");
      s.setAttribute("viewBox", "0 0 " + W + " " + H); s.setAttribute("role", "img");
      s.setAttribute("aria-label", "DCs with a problem per run, last 7 days");
      const add = (tag, at, text) => { const e = sv(tag, at, text != null ? [String(text)] : []); s.append(e); return e; };
      [0, Math.round(max / 2), max].forEach(v => { add("line", {x1: L, x2: W, y1: y(v), y2: y(v), class: "gl"}); add("text", {x: L - 6, y: y(v) + 4, "text-anchor": "end", class: "ax"}, v); });
      let day = "";
      ws.forEach((h, i) => {
        const x = L + i * bw + 1, w = Math.max(1, bw - 2);
        if (h.c) add("rect", {x, y: y(h.c), width: w, height: (H - B) - y(h.c), rx: 1.5, class: "bc"});
        if (h.w) add("rect", {x, y: y(h.c + h.w), width: w, height: Math.max(0, y(h.c) - y(h.c + h.w) - 1), rx: 1.5, class: "bw"});
        const d = String(h.at).slice(0, 10);
        if (d !== day) { day = d; add("text", {x, y: H - 6, class: "ax"}, d.slice(5)); }
        const hit = add("rect", {x: L + i * bw, y: 0, width: bw, height: H - B, class: "hit"});
        hit.addEventListener("mousemove", e => show(h, e));
        hit.addEventListener("mouseleave", () => tip.setAttribute("visibility", "hidden"));
      });
      const tip = add("g", {class: "tipg", visibility: "hidden"}), bg = sv("rect", {rx: 8}), t1 = sv("text", {class: "tb", x: 10, y: 19}), t2 = sv("text", {class: "tt", x: 10, y: 37});
      tip.append(bg, t1, t2);
      function show(h, e) {
        t1.textContent = h.at; t2.textContent = h.c + " DC" + (h.c === 1 ? "" : "s") + " critical · " + h.w + " warning";
        const w = Math.ceil(Math.max(t1.getComputedTextLength(), t2.getComputedTextLength())) + 20, hh = 46;
        bg.setAttribute("width", w); bg.setAttribute("height", hh);
        const r = s.getBoundingClientRect(), k = W / Math.max(1, r.width);
        tip.setAttribute("transform", "translate(" + Math.max(4, Math.min((e.clientX - r.left) * k + 12, W - w - 4)) + "," + Math.max(4, Math.min((e.clientY - r.top) * k - hh - 10, H - hh - 4)) + ")");
        tip.setAttribute("visibility", "visible");
      }
      box.append(s);
    };
    chart.redraw = drawChart;
    const runs = m.hist.slice(-8).reverse().map(h => el("tr", "", [el("td", "", h.at_shown), el("td", "", chip(WORD[h.status] ? h.status : "unknown")),
      el("td", "num", h.c), el("td", "num", h.w), el("td", "num", h.dcs ? h.read + " of " + h.dcs : "unknown"), el("td", "", h.job ? "job " + h.job : "-"), el("td", "", h.why ? (h.why.startsWith("More than one AD domain") ? h.why : "Rows not kept: " + h.why) : "")]));
    const leg = el("p", "adp-leg", [el("span", "", [el("i", "k-critical"), "Critical"]), el("span", "", [el("i", "k-warning"), "Warning"])]);
    return sec("DCs with a problem, last 7 days", null, "the worst run of each 2 hours",
               [m.hist.length ? box : el("p", "muted", "No run in the last 7 days."), leg,
                table([["Run"], ["Status"], ["Critical", "num"], ["Warning", "num"], ["Read", "num"], ["Job"], ["Reason"]], runs, "adp-runs")]);
  }
  window.addEventListener("resize", () => { if (chart.redraw) chart.redraw(); });

  let last = null;
  function said(a, m) {
    const now = {}, sws = swOf(a.sw);
    (m && m.dcs || []).forEach(d => { now[idOf(d)] = [d.now, (swFor(sws, d, m) || [])[0], nameOf(m, d)]; });
    if (last) {
      const out = [];
      Object.keys(now).forEach(id => {
        const w = last[id], v = now[id];
        if (!w) return;
        if (w[0] !== v[0]) out.push([v[2] + ": AD " + WORD[v[0]], "was " + WORD[w[0]], RANK[v[0]] < 2, id]);
        if (w[1] && v[1] && w[1] !== v[1]) out.push([v[2] + ": SolarWinds " + v[1], "was " + w[1], v[1] !== "Up", id]);
      });
      out.slice(0, 3).forEach(([t, was, bad, id]) => {
        const x = el("button", "x", "×", {type: "button", "aria-label": "Close"});
        const box = el("div", "toast adp-toast" + (bad ? " bad" : ""), [el("div", "", [el("b", "", t), el("div", "muted", was)]), x]);
        x.addEventListener("click", () => box.remove());
        while (toasts.children.length >= 3) toasts.firstChild.remove();
        toasts.append(box);
        setTimeout(() => box.remove(), 15000);
        const row = [...root.querySelectorAll("tr[data-dc]")].find(r => r.dataset.dc === id);
        if (row && moves()) row.classList.add("adp-flash");
      });
    }
    last = now;
  }

  function adOpsBar(a) {
    const metaEl = document.getElementById("ops-subbar") || root, base = metaEl.getAttribute("data-ops-base");
    if (!base) return null;
    const tabs = el("div", "ops-subtabs");
    if (metaEl.getAttribute("data-ops-netapp") === "1") { const nt = el("a", "ops-subtab", "NetApp"); nt.href = base + "netapp"; tabs.append(nt); }
    if (metaEl.getAttribute("data-ops-esxi") === "1") { const es = el("a", "ops-subtab", "ESXi / VMware"); es.href = base + "esxi"; tabs.append(es); }
    const adt = el("a", "ops-subtab on", "Active Directory", {"aria-current": "page"}); adt.href = base + "ad"; tabs.append(adt);
    const db = (a && a.db) || {}, m = db.model, run = m && m.run, dcs = (m && m.dcs) || [];
    const noDc = !run || replOf(run) === 0 || run.coverage === "DC list not read - coverage unknown";
    const wf = typeof window !== "undefined" && window.SAWallFresh;
    const oldAfter = Number((a && a.old_after) || 90);
    const staleS = oldAfter * 60 + 1;
    const nowMs = Date.now();
    const ageMin = run && run.age_min != null ? Number(run.age_min) : null;
    const feedFresh = (wf && typeof wf.feedFreshness === "function")
      ? wf.feedFreshness(
          {
            state: (!db.on || !run) ? "never" : (db.stale || run.old) ? "stale" : "ok",
            asof: (ageMin != null && isFinite(ageMin)) ? (nowMs - ageMin * 60000) : null,
            late: staleS,
            stale: staleS
          },
          nowMs,
          {unreach: !!(a && a.down), requireAsof: false, late: staleS, stale: staleS}
        )
      : ((!db.on || !run) ? "not_read" : ((a && a.down) || db.stale || run.old || (ageMin != null && ageMin > oldAfter)) ? "stale" : "ok");
    const hasUnread = dcs.some(d => !d.read || !d.repl_read) || (run && !replAll(run));
    const notRead = !db.on || !run || noDc || !!run.why;
    const isStale = feedFresh === "stale" || feedFresh === "not_read" || staleJob(a);
    const fCls = (notRead || isStale || hasUnread) ? "ops-fresh stale" : "ops-fresh ok";
    const fTxt = notRead ? "Not read" : (isStale || hasUnread) ? "Not current" : "Live · current";
    return el("div", "ops-bar", [tabs, el("div", "ops-meta", el("span", fCls, fTxt))]);
  }

  function draw(a) {
    const db = a.db || {}, m = db.model, parts = [], ob = adOpsBar(a);
    if (ob) parts.push(ob);
    today = m && m.run && m.run.as_of ? String(m.run.as_of).slice(0, 10) : "";
    if (!db.on) {
      parts.push(note("warn", "The report database is off here: " + db.why + "."));
    } else if (!m && db.missing && !db.stale) {
      parts.push(note("muted", "No AD run in the report database yet. Run Active Directory health report once with the Report database credential on its template (it makes the tables; ad_db_create). Then this page fills."));
    } else if (!m) {
      parts.push(db.stale ? note("bad", "The report database could not be read: " + db.stale + ". Tried again every minute.") : note("", "Reading the report database…"));
    } else if (!m.run && db.stale) {
      parts.push(note("bad", "The report database could not be read: " + db.stale + ". Its last answer (" + ago(db.age) + ") had no AD run."));
    } else if (!m.run) {
      parts.push(live(a, m), note("", "No AD run in the report database yet."));
    } else {
      parts.push(live(a, m));
      if (m.run.why) parts.push(note("bad", m.run.why.startsWith("More than one AD domain") ? m.run.why + ". " + (m.run.unsupported || "") : "Rows not kept: " + m.run.why));
      if (db.stale) parts.push(note("warn", "The report database was not read just now (" + db.stale + "): this is its answer of " + ago(db.age) + ", as of its run " + m.run.as_of + "."));
      else if (db.refreshing) parts.push(note("", "Reading the report database again: this is its answer of " + ago(db.age) + " (nobody had the page open)."));
      if (m.run.old) parts.push(note("warn", "The newest AD run is " + hrs(m.run.age_min) + " old (more than " + a.old_after + " min): the AD job has not run since. What follows is as of " + m.run.as_of + ", not now."));
      const stale = staleJob(a), sm = getSiteModel(a, m), refreshFn = () => draw(a);
      adLastCtx = {a, m, sm, stale};
      const blocks = [
        bannerAndKpis(a, m, sm, stale, refreshFn),
        mapSection(a, sm, stale, refreshFn),
        matrixSection(a, m, sm, stale, refreshFn),
        condsAndTrendSection(m, sm, stale, refreshFn),
        dcTable(a, m),
        chart(m)
      ];
      blocks.forEach(b => b.querySelector("h2").append(freshness(a)));
      parts.push(...blocks, el("p", "adp-foot", "From the report database: AD job runs read every minute while this page is open. Read only — nothing here changes AD."));
    }
    if (a.down) parts.unshift(note("bad", "The portal did not answer (" + a.down + "): this is its answer of " + ago(a.since) + ", not now."));
    root.replaceChildren(...parts);
    if (adDrawerSite) renderSiteDrawer(false);
    if (m && m.run && chart.redraw && document.querySelector(".adp-chart")) chart.redraw();
    said(a, m);
  }

  function aged(a, down) {
    const gone = Math.round((Date.now() - got) / 1000), a2 = JSON.parse(JSON.stringify(a));
    if (a2.sw && a2.sw.age != null) a2.sw.age += gone;
    if (a2.sw && a2.sw.section && !a2.sw.stale && a2.sw.age > (a2.sw.every || 600) + 120) a2.sw.stale = "its last read is overdue: being read again";
    if (a2.db && a2.db.age != null) a2.db.age += gone;
    const run = a2.db && a2.db.model && a2.db.model.run;
    if (run && run.age_min != null) { run.age_min += Math.floor(gone / 60); run.old = run.old || run.age_min > (a2.old_after || 90); }
    a2.down = down || ""; a2.since = gone;
    return a2;
  }
  const arr = x => Array.isArray(x);
  function usable(a) {
    if (!a || typeof a !== "object" || !a.db || typeof a.db !== "object" || (a.sw != null && typeof a.sw !== "object")) return false;
    const m = a.db.model;
    if (m == null) return true;
    if (typeof m !== "object") return false;
    if (m.run == null) return true;
    return typeof m.run === "object" && arr(m.dcs) && arr(m.links) && arr(m.hist) && arr(m.times) && m.dcs.every(d => d && typeof d.dc === "string" && arr(d.trend));
  }
  function markStale(box) {
    if (!box) return;
    box.querySelectorAll(".adp-state").forEach(e => {
      const isCrit = e.classList.contains("s-critical");
      const isWarn = e.classList.contains("s-warning") || e.classList.contains("s-low");
      if (isCrit || isWarn) {
        e.title = isCrit ? "Last failing (stale)" : "Last warning (stale)";
        if (e.parentNode && typeof e.parentNode.matches === "function" && e.parentNode.matches("a")) {
          e.parentNode.setAttribute("aria-label", (isCrit ? "Last failing" : "Last warning") + ", stale");
        }
        return;
      }
      e.textContent = "?"; e.className = "adp-state s-unknown"; e.title = "Stale";
      if (e.parentNode && typeof e.parentNode.matches === "function" && e.parentNode.matches("a")) {
        e.parentNode.setAttribute("aria-label", "Last recorded partitions, stale");
      }
    });
    box.querySelectorAll(".adp-key .c-ok").forEach(e => {
      e.className = "muted";
    });
  }
  function checkInitialStale(forceStale) {
    if (shown) return;
    const initial = root.querySelector("#ad-replication");
    if (!initial) return;
    const stamp = initial.querySelector(".adp-fresh");
    const rawAt = stamp && stamp.dataset ? stamp.dataset.at : "";
    const atMs = rawAt ? Date.parse(rawAt) : NaN;
    const oldAfterMin = Number((stamp && stamp.dataset && stamp.dataset.oldAfter) || 90);
    const staleS = oldAfterMin * 60;
    const wf = typeof window !== "undefined" && window.SAWallFresh;
    let isStale = !!forceStale;
    if (!isStale) {
      if (wf && typeof wf.feedFreshness === "function") {
        const fresh = wf.feedFreshness(
          {state: "ok", asof: isFinite(atMs) ? atMs : null, late: staleS, stale: staleS},
          Date.now(),
          {unreach: false, requireAsof: true, late: staleS, stale: staleS}
        );
        isStale = fresh === "stale" || fresh === "not_read";
      } else {
        isStale = !isFinite(atMs) || ((Date.now() - atMs) / 60000) >= oldAfterMin;
      }
    }
    if (!isStale) return;
    markStale(initial);
    if (stamp) {
      const minutes = isFinite(atMs) ? Math.max(0, Math.floor((Date.now() - atMs) / 60000)) : NaN;
      stamp.textContent = "? AD job, " + (isFinite(minutes) ? minutes + " min ago" : "time not known");
    }
  }
  root.querySelectorAll(".adp-copy").forEach(b => { b.hidden = false; });
  root.addEventListener("click", async e => {
    const button = e.target && typeof e.target.closest === "function" ? e.target.closest(".adp-copy") : null;
    if (!button) return;
    const code = (button.previousElementSibling && (button.previousElementSibling.tagName === "CODE" || button.previousElementSibling.classList.contains("adp-cmd")))
      ? button.previousElementSibling
      : (button.closest(".adp-pair") && button.closest(".adp-pair").querySelector(".adp-cmd")) || button.previousElementSibling;
    if (!code) return;
    try {
      await navigator.clipboard.writeText(code.textContent);
      button.textContent = "Copied";
    } catch (_) {
      const range = document.createRange();
      range.selectNodeContents(code);
      const selection = window.getSelection();
      selection.removeAllRanges(); selection.addRange(range);
      button.textContent = "Selected for copying";
    }
  });
  const ASK_SECONDS = 20;
  let etag = "", shown = null, got = Date.now(), timer = null, poll = 60, down = "", seq = 0;
  function ask() {
    const n0 = ++seq, ctl = window.AbortController ? new AbortController() : null;
    let late;
    const deadline = new Promise((_, no) => { late = setTimeout(() => { if (ctl) ctl.abort(); no(new Error("no answer in " + ASK_SECONDS + " s")); }, ASK_SECONDS * 1000); });
    const asked = fetch(API, {headers: etag ? {"If-None-Match": etag} : {}, credentials: "same-origin", cache: "no-store", signal: ctl ? ctl.signal : undefined})
      .then(r => r.status === 304 ? null : !r.ok ? Promise.reject(new Error("the portal answered " + r.status)) : r.json().then(a => ({a, tag: r.headers.get("ETag") || ""})));
    Promise.race([asked, deadline]).then(got2 => {
      if (n0 !== seq) return;
      down = "";
      if (got2) {
        const a = got2.a;
        if (!usable(a)) throw new Error("the portal's answer could not be read");
        try { draw(a); } catch (e) { throw new Error("the portal's answer could not be shown"); }
        shown = a; etag = got2.tag; got = Date.now();
        poll = a.db && a.db.on && (!a.db.model || a.db.refreshing) && !a.db.stale && !a.db.missing ? 3 : Math.max(15, Math.min(300, a.poll || 60));
      } else if (shown) {
        last = null; draw(aged(shown));
      }
    }).catch(e => {
      if (n0 !== seq) return;
      down = e.message || "no answer";
      if (shown) { last = null; try { draw(aged(shown, down)); } catch (_) {} return; }
      checkInitialStale(true);
      const n = document.getElementById("ad-off") || el("p", "note bad");
      n.id = "ad-off"; n.textContent = "The portal did not answer (" + down + "): tried again in " + poll + " s.";
      if (!n.parentNode) root.prepend(n);
    }).then(again, again);
    function again() { clearTimeout(late); clearTimeout(timer); checkInitialStale(false); timer = setTimeout(ask, poll * 1000); }
  }
  window.adPage = {draw: d => { shown = d; draw(d); }, checkInitialStale};
  checkInitialStale(false);
  ask();
})();
