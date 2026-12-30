/* 1.207.0: VM history on VI & NetApp (daily values only).
   Strict CSP: pure DOM/SVG APIs only, no HTML strings, no inline style attributes.
   Reuses OpsKit.chart for SVG helpers and gap-safe paths.
   - No auto-refresh of history: loads on view open, range/center change, and Refresh button.
   - Daily values only: list windows 7/30 days; VM sheet ranges 7d/30d/100d.
   - No 24h range, no 5-minute points, no day drill-down, no Same host view.
   - No portal-computed sizing verdict or window p95 summary numbers.
   - Limit-line label is always placed outside the plot area in the right margin.
   - Discarded requests leave no empty cache entry; idle empty entries are retried;
     responses render only when matching the current (vm, range, center) selection. */
(function () {
  "use strict";

  window.VMHistory = function (api) {
    var src = api.src || "";
    var KIT = window.OpsKit || null;
    var CH = (KIT && KIT.chart) ? KIT.chart : null;
    if (!src || !CH) return null;

    var el = api.el;
    var svgNode = CH.svg;
    var lineRuns = CH.lineRuns;
    var polyPts = CH.polyPts;
    var nearestPt = CH.nearest;
    var D = 86400e3;

    var state = {
      view: "hosts",
      tab: "overview",
      range: "30d",
      measure: "cpu",
      takenSub: "balloon",
      days: 7,
      lens: "all",
      query: "",
      sortCol: "cpu",
      sortDir: "desc",
      openGroups: {},
      groupLimit: {},
      daysExpanded: false,
      id: ""
    };

    window.VMH_STATE = function () {
      return {
        view: state.view,
        tab: state.tab,
        range: state.range,
        measure: state.measure,
        days: state.days,
        lens: state.lens,
        id: state.id,
        site: currentSite()
      };
    };

    var MEASURES = ["cpu", "mem", "ready", "taken"];
    var RANGES = [
      {key: "7d", label: "7 d"},
      {key: "30d", label: "30 d"},
      {key: "100d", label: "100 d"}
    ];
    var LIST_DAYS = [7, 30];
    var LENS_MEASURE = {
      cpu: "cpu",
      ready: "ready",
      mem: "mem",
      balloon: "taken",
      limit: "cpu",
      gaps: "cpu"
    };
    var LENSES = [
      {key: "cpu", short: "Busy CPU", top: "busy CPU", help: "Days where stored daily CPU p95 reached the limit"},
      {key: "ready", short: "Waiting for CPU", top: "waiting for CPU", help: "Days where stored daily CPU ready p95 reached the limit"},
      {key: "mem", short: "Memory high", top: "memory high", help: "Days where stored daily memory p95 reached the limit"},
      {key: "balloon", short: "Taken back", top: "taken back", help: "Days with ballooning, swap, or memory limit below size"},
      {key: "limit", short: "CPU limit", top: "at CPU limit", help: "Days held back by a CPU limit"},
      {key: "gaps", short: "Gaps", top: "gaps", help: "Days with fewer points than expected"}
    ];
    var MEASURE_META = {
      cpu: {label: "CPU", full: "CPU used", unit: "%", max: 100},
      mem: {label: "Memory", full: "Memory active", unit: "%", max: 100},
      ready: {label: "Ready", full: "CPU ready", unit: "%", max: 10},
      taken: {label: "Taken back", full: "Taken back", unit: "MB", max: null}
    };
    var EV_ICON = {resize: "\u2197", reboot: "\u21bb", off: "\u25a0", on: "\u25b6", rename: "\u270e", limit: "\u22a3", "new": "+"};
    var EV_WORD = {resize: "Resized", reboot: "Restarted", off: "Off", on: "On", rename: "Renamed", limit: "CPU limit", "new": "New VM"};

    var listCache = {};
    var vmCache = {};
    var listSeq = 0;
    var vmSeq = 0;
    var activePlot = null;
    var cursorT = null;
    var lastPlotW = 560;
    var resizeTimer = null;
    var bound = false;
    var fmtTz = "";
    var F = CH.fmt("UTC");

    function ensureFmt(meta) {
      var tz = (meta && meta.tz) || fmtTz || "UTC";
      if (tz !== fmtTz) {
        fmtTz = tz;
        F = CH.fmt(tz);
      }
    }
    function clamp(v, a, b) { return v < a ? a : v > b ? b : v; }
    function r1(v) { return v === null || v === undefined || isNaN(v) ? null : Math.round(v * 10) / 10; }
    function hs(s) {
      var h = 2166136261;
      s = String(s || "");
      for (var i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619); }
      return h >>> 0;
    }
    function readJson(r) {
      if (typeof window.portalResponseJson === "function") return window.portalResponseJson(r);
      return r.text().then(function (txt) {
        if (!txt || !txt.trim()) {
          if (r.ok) return {};
          throw new Error("HTTP " + r.status);
        }
        return JSON.parse(txt);
      });
    }
    function safeHref(raw) {
      var s = String(raw || "").trim();
      if (!s || s.indexOf("\\") >= 0) return "";
      if (s.indexOf("#rightsize") === 0) return s;
      if (s.charAt(0) === "/" && s.charAt(1) !== "/" && s.indexOf("/../") < 0 && s.indexOf("/./") < 0) return s;
      return "";
    }
    function currentSite() { return (api.ST && api.ST.site) || "ALL"; }
    function rangeLabel(r) {
      for (var i = 0; i < RANGES.length; i++) if (RANGES[i].key === r) return RANGES[i].label;
      return String(r).replace(/(\d)(d)$/, "$1 $2");
    }
    function metricOfMeasure(m) { return m === "taken" ? state.takenSub : m; }
    function isTakenMetric(metric) { return metric === "balloon" || metric === "swapped" || metric === "taken"; }
    function limitOf(doc, metric) {
      var lims = (doc && doc.limits) || {};
      if (isTakenMetric(metric)) return Number(lims.taken_mb) || 100;
      if (metric === "mem") return Number(lims.mem) || 90;
      if (metric === "ready") return Number(lims.ready) || 5;
      return Number(lims.cpu) || 85;
    }
    function limitParts(doc, metric) {
      var v = limitOf(doc, metric);
      if (metric === "cpu") return [v + " %", "grow line"];
      if (metric === "mem") return [v + " %", "grow line"];
      if (metric === "ready") return [v + " %", "check host"];
      return [v + " MB", "limit"];
    }
    function labelOfMetric(metric) {
      if (metric === "balloon") return "Taken back \u00b7 Ballooned";
      if (metric === "swapped") return "Taken back \u00b7 Swapped";
      return MEASURE_META[metric] ? MEASURE_META[metric].full : metric;
    }
    function valText(metric, v) {
      if (v === null || v === undefined || isNaN(v)) return "\u2014";
      var u = isTakenMetric(metric) ? "MB" : "%";
      return u === "%" ? r1(v) + " %" : F.num(v, u);
    }
    function setMeasure(m) {
      state.measure = m;
      state.sortCol = m === "taken" ? "balloon" : m;
      state.sortDir = "desc";
    }
    function dayKeyTz(ms) {
      if (F && typeof F.dayKey === "function") return F.dayKey(ms);
      var d = new Date(ms);
      return isNaN(d.getTime()) ? "" : d.toISOString().slice(0, 10);
    }
    function measureSheetWidth() {
      var host = document.querySelector(".vmh-sheet-body") || document.querySelector(".gl-sheet-body") || document.querySelector(".gl-sheet");
      if (host) {
        var w = Math.floor(host.getBoundingClientRect().width);
        if (w >= 260) return clamp(w - 22, 280, 600);
      }
      var vw = window.innerWidth || 1280;
      return clamp(Math.min(640, vw) - 64, 280, 560);
    }
    function metricClass(metric, prefix) {
      var m = (metric === "cpu" || metric === "mem" || metric === "ready" || metric === "balloon" || metric === "swapped") ? metric : "cpu";
      return prefix + m;
    }
    function updateLineText(doc) {
      var meta = (doc && doc.meta) || {};
      return meta.update_line || "History updates once a night";
    }

    /* ---------- cache & fetching (no auto-refresh, no dead pending entries) ---------- */
    function listKey(days, site) { return days + "|" + (site || "ALL"); }
    function vmKey(id, range, site) { return id + "|" + range + "|" + (site || "ALL"); }

    function prunePending(cache, keepSeq) {
      var ks = Object.keys(cache);
      for (var i = 0; i < ks.length; i++) {
        var ck = ks[i];
        var e = cache[ck];
        if (e && e.loading && e.seq !== keepSeq) {
          if (e.prevData || e.prevErr) {
            cache[ck] = {data: e.prevData || null, err: e.prevErr || "", loading: false, seq: e.prevSeq || 0};
          } else {
            delete cache[ck];
          }
        }
      }
    }

    function clearPendingEntry(cache, k, seq, prevData, prevErr, prevSeq) {
      var cur = cache[k];
      if (!cur || cur.seq !== seq) return;
      if (prevData || prevErr) {
        cache[k] = {data: prevData || null, err: prevErr || "", loading: false, seq: prevSeq || 0};
      } else {
        delete cache[k];
      }
    }

    function fetchList(days, site, force) {
      var reqSite = site || "ALL";
      var k = listKey(days, reqSite);
      var entry = listCache[k];
      var active = entry && entry.loading && entry.seq === listSeq;
      if (!force && entry && (active || entry.data || entry.err)) return;
      var seq = ++listSeq;
      prunePending(listCache, seq);
      var prevData = entry && entry.data ? entry.data : null;
      var prevErr = entry && entry.err ? entry.err : "";
      var prevSeq = entry && !entry.loading ? entry.seq : 0;
      listCache[k] = {data: prevData, err: prevErr, loading: true, seq: seq, prevData: prevData, prevErr: prevErr, prevSeq: prevSeq};
      var settled = false;
      var url = src + "?days=" + encodeURIComponent(days) + "&site=" + encodeURIComponent(reqSite);
      fetch(url, {credentials: "same-origin", cache: "no-store", headers: {Accept: "application/json"}})
        .then(function (r) {
          return readJson(r).then(function (doc) {
            return {ok: r.ok, status: r.status, doc: doc};
          });
        })
        .then(function (res) {
          if (seq !== listSeq) {
            clearPendingEntry(listCache, k, seq, prevData, prevErr, prevSeq);
            return;
          }
          settled = true;
          if (res.doc && res.doc.meta) ensureFmt(res.doc.meta);
          if (!res.ok) {
            listCache[k] = {
              data: (res.doc && res.doc.code) ? res.doc : prevData,
              err: (res.doc && res.doc.error) || ("HTTP " + res.status),
              loading: false,
              seq: seq
            };
          } else {
            listCache[k] = {data: res.doc, err: "", loading: false, seq: seq};
          }
          if (api.ST && api.ST.tab === "vmware" && state.days === days && currentSite() === reqSite) {
            api.renderPane("vmware");
          }
        })
        .catch(function (e) {
          if (seq !== listSeq) {
            clearPendingEntry(listCache, k, seq, prevData, prevErr, prevSeq);
            return;
          }
          settled = true;
          listCache[k] = {
            data: prevData,
            err: "SA-OPS-07: " + (e.message || "network error"),
            loading: false,
            seq: seq
          };
          if (api.ST && api.ST.tab === "vmware" && state.days === days && currentSite() === reqSite) {
            api.renderPane("vmware");
          }
        })
        .finally(function () {
          if (!settled) {
            clearPendingEntry(listCache, k, seq, prevData, prevErr, prevSeq);
          } else if (listCache[k] && listCache[k].seq === seq) {
            listCache[k].loading = false;
          }
        });
    }

    function fetchVm(id, range, force) {
      if (!id) return;
      var reqSite = currentSite();
      var k = vmKey(id, range, reqSite);
      var entry = vmCache[k];
      var active = entry && entry.loading && entry.seq === vmSeq;
      if (!force && entry && (active || entry.data || entry.err)) return;
      var seq = ++vmSeq;
      prunePending(vmCache, seq);
      var prevData = entry && entry.data ? entry.data : null;
      var prevErr = entry && entry.err ? entry.err : "";
      var prevSeq = entry && !entry.loading ? entry.seq : 0;
      vmCache[k] = {data: prevData, err: prevErr, loading: true, seq: seq, prevData: prevData, prevErr: prevErr, prevSeq: prevSeq};
      var settled = false;
      var url = src + "/vm?id=" + encodeURIComponent(id) + "&range=" + encodeURIComponent(range);
      fetch(url, {credentials: "same-origin", cache: "no-store", headers: {Accept: "application/json"}})
        .then(function (r) {
          return readJson(r).then(function (doc) { return {ok: r.ok, status: r.status, doc: doc}; });
        })
        .then(function (res) {
          if (seq !== vmSeq) {
            clearPendingEntry(vmCache, k, seq, prevData, prevErr, prevSeq);
            return;
          }
          settled = true;
          if (res.doc && res.doc.meta) ensureFmt(res.doc.meta);
          if (!res.ok) {
            vmCache[k] = {
              data: (res.doc && res.doc.code) ? res.doc : prevData,
              err: (res.doc && res.doc.error) || ("HTTP " + res.status),
              loading: false,
              seq: seq
            };
          } else {
            vmCache[k] = {data: res.doc, err: "", loading: false, seq: seq};
          }
          if (api.sheetOpen() && api.ST && api.ST.sheetRoute && api.ST.sheetRoute.kind === "vm" &&
              state.id === id && state.range === range && currentSite() === reqSite) {
            api.refreshOpenSheet();
          }
        })
        .catch(function (e) {
          if (seq !== vmSeq) {
            clearPendingEntry(vmCache, k, seq, prevData, prevErr, prevSeq);
            return;
          }
          settled = true;
          vmCache[k] = {
            data: prevData,
            err: "SA-OPS-07: " + (e.message || "network error"),
            loading: false,
            seq: seq
          };
          if (api.sheetOpen() && api.ST && api.ST.sheetRoute && api.ST.sheetRoute.kind === "vm" &&
              state.id === id && state.range === range && currentSite() === reqSite) {
            api.refreshOpenSheet();
          }
        })
        .finally(function () {
          if (!settled) {
            clearPendingEntry(vmCache, k, seq, prevData, prevErr, prevSeq);
          } else if (vmCache[k] && vmCache[k].seq === seq) {
            vmCache[k].loading = false;
          }
        });
    }

    function exactVmData(id, range, site) {
      var exact = vmCache[vmKey(id, range, site)];
      return (exact && exact.data) ? exact.data : null;
    }
    function exactListData(days, site) {
      var exact = listCache[listKey(days, site)];
      return (exact && exact.data) ? exact.data : null;
    }

    /* ---------- reusable controls ---------- */
    function rangeBar() {
      return el("div", "vmh-choices", RANGES.map(function (rg) {
        var on = state.range === rg.key;
        return el("button", "gl-btn sm vmh-choice", rg.label, {
          type: "button",
          "aria-pressed": on ? "true" : "false",
          "data-vmh-range": rg.key
        });
      }), {role: "group", "aria-label": "Range", "data-vn-key": "vmh:rng:" + state.tab + ":" + state.range});
    }
    function measureSwitch(compact) {
      return el("div", "vmh-mwrap", [
        el("div", "vmh-choices" + (compact ? " is-compact" : ""), MEASURES.map(function (m) {
          var on = state.measure === m;
          return el("button", "gl-btn sm vmh-choice", MEASURE_META[m].label, {
            type: "button",
            "aria-pressed": on ? "true" : "false",
            "data-vmh-measure": m
          });
        }), {role: "group", "aria-label": "Measure", "data-vn-key": "vmh:msw:" + state.tab + ":" + state.measure}),
        state.measure === "taken" ? el("div", "vmh-choices vmh-subsw", [
          ["balloon", "Ballooned"],
          ["swapped", "Swapped"]
        ].map(function (pair) {
          var on = state.takenSub === pair[0];
          return el("button", "gl-btn xs vmh-choice", pair[1], {
            type: "button",
            "aria-pressed": on ? "true" : "false",
            "data-vmh-sub": pair[0]
          });
        }), {role: "group", "aria-label": "Memory taken back type", "data-vn-key": "vmh:tsub:" + state.takenSub}) : null
      ]);
    }
    function refreshBtn(attr) {
      var attrs = {type: "button", title: "Read history from the database again"};
      attrs[attr] = "1";
      return el("button", "gl-btn sm vmh-refresh-btn", "Refresh", attrs);
    }
    function sourceFooter(scope, doc) {
      var meta = (doc && doc.meta) || {};
      var sources = (doc && doc.sources) || [];
      var gaps = meta.gaps || [];
      var lineText = updateLineText(doc);
      var cov = doc && doc.coverage;
      if (cov && cov.text && scope === "sheet") {
        lineText = cov.text + " \u00b7 " + lineText;
      }
      var foldKey = scope === "sheet" ? "vmh:howread:sheet" : "vmh:howread:list";
      var howBody = el("div", "vmh-howbody", [
        el("div", "vmh-howrow", [el("b", null, "Updates: "), meta.schedule || "History updates once a night"]),
        meta.keep_text ? el("div", "vmh-howrow", [el("b", null, "Retention: "), meta.keep_text]) : null,
        gaps.length ? el("div", "vmh-howrow", [el("b", null, "Detected gaps: "), gaps.map(function (g) { return g.day_text + " (" + g.why + ")"; }).join(" \u00b7 ")]) : null,
        sources.length ? el("div", "vmh-howrow", [
          el("b", null, "Statistics levels: "),
          sources.map(function (s) { return (s.short || s.name) + " (level " + (s.stats_level || 1) + ": " + (s.stats_note || "") + ")"; }).join(" \u00b7 ")
        ]) : null
      ]);
      var fold = api.foldBtn(foldKey, "How it is read", howBody, {open: false});
      return el("div", "vmh-src", [
        el("div", "vmh-src-bar", [
          el("span", "vmh-src-line", lineText, {title: lineText}),
          fold,
          howBody
        ])
      ], {"data-vn-key": "vmh:src:" + scope + ":" + ((doc && doc.vm && doc.vm.id) || currentSite()) + ":" + (meta.newest_day || "")});
    }
    function rightsizeCard(rs) {
      if (!rs || !rs.present || !rs.verdict) {
        return el("div", "vmh-sizing", [
          el("div", "vmh-srow", [api.sevChip("notread", "Right-sizing", {cls: "xs"})]),
          el("div", "vmh-swhy", "No right-sizing result yet")
        ]);
      }
      var v = rs.verdict;
      var sev = v === "Too small" ? "crit" : (v === "Limited" ? "warn" : (v === "Too big" ? "info" : (v === "About right" ? "ok" : "notread")));
      var suggest = "";
      if (rs.cpu && rs.cpu.change) suggest = rs.cpu.now + " \u2192 " + rs.cpu.sug + " vCPU";
      else if (rs.mem && rs.mem.change) suggest = rs.mem.now + " \u2192 " + rs.mem.sug + " GB";
      var href = safeHref(rs.href);
      return el("div", "vmh-sizing", [
        el("div", "vmh-srow", [
          api.sevChip(sev, v, {cls: "xs", title: rs.reason || ""}),
          rs.confidence ? el("span", "vmh-muted", rs.confidence + " confidence") : null,
          rs.stale ? api.sevChip("warn", "Stale", {cls: "xs"}) : null
        ]),
        rs.reason ? el("div", "vmh-swhy", rs.reason) : null,
        suggest ? el("b", "vmh-sadv", "Stored suggestion: " + suggest) : null,
        rs.run_text ? el("span", "vmh-muted", "Report run: " + rs.run_text) : null,
        href ? el("a", "gl-btn sm ghost vmh-report", "Open in Right-sizing tab \u203a", {href: href}) : null
      ]);
    }
    function honestBox(doc, errMsg) {
      if (errMsg || (doc && doc.code)) {
        var msg = (doc && doc.error) || errMsg;
        return el("div", "vmh-error", msg, {role: "alert"});
      }
      if (!doc) return el("div", "vmh-empty", [el("span", "vmh-muted", "Reading VM performance history\u2026")]);
      if (doc.configured === false || doc.empty_reason === "not_configured") {
        return el("div", "vmh-empty", [
          el("b", null, "No metrics database configured"),
          el("span", "vmh-muted", "Attach the Report database credential to Site portal - deploy to show VM history.")
        ]);
      }
      if (doc.empty_reason === "no_table" || doc.empty_reason === "no_data") {
        return el("div", "vmh-empty", [
          el("b", null, "No VM history collected yet"),
          el("span", "vmh-muted", "Run \"VM - collect performance\" to fill vm_metric_day.")
        ]);
      }
      return null;
    }

    /* ---------- TAB 1: Overview (stored right-sizing result + coverage/jumps + folded Daily numbers) ---------- */
    function renderDailyTable(doc) {
      var metric = metricOfMeasure(state.measure);
      var unit = isTakenMetric(metric) ? "MB" : "%";
      var lim = limitOf(doc, metric);
      var missingTxt = (doc.series && doc.series.missing && doc.series.missing[metric]) || "";
      var wrap = el("div", "vmh-daily-wrap", [
        el("div", "vmh-daily-hd", [measureSwitch(true), el("span", "vmh-muted vmh-nowrap", "Stored daily values \u00b7 Size in vCPU \u00b7 GB")])
      ], {"data-vn-key": "vmh:dailywrap:" + state.id + ":" + state.range + ":" + state.measure + ":" + state.takenSub + ":" + state.daysExpanded});

      if (missingTxt) {
        wrap.appendChild(el("div", "vmh-missing", missingTxt));
        return wrap;
      }
      var days = (doc.daily || []).slice().reverse();
      var shown = state.daysExpanded ? days : days.slice(0, 14);
      function numStr(n) {
        if (n === null || n === undefined) return "\u2014";
        return unit === "%" ? String(r1(n)) : String(Math.round(n));
      }
      var rows = shown.map(function (d) {
        var mv = d[metric] || {};
        var checkVal = unit === "MB" ? mv.max : mv.p95;
        var high = checkVal !== null && checkVal !== undefined && checkVal >= lim;
        var ptsTxt = !d.n ? "No pts" : (d.step !== "5m" ? d.step : d.n + "/" + d.expected);
        var szTxt = (d.cpus || "\u2014") + " \u00b7 " + (d.memory_mb ? Math.round(d.memory_mb / 1024) + " GB" : "\u2014");
        return el("tr", high ? "vmh-high" : "", [
          el("td", "vmh-dt-day", [high ? "\u25b2 " : "", d.day_short || d.day]),
          el("td", "num", numStr(mv.p50)),
          el("td", "num", numStr(mv.p95)),
          el("td", "num", numStr(mv.p99)),
          el("td", "num vmh-dt-max", el("b", null, numStr(mv.max))),
          el("td", "num vmh-dt-pts", ptsTxt),
          el("td", "num vmh-dt-sz", szTxt)
        ]);
      });
      var tbl = el("table", "gl-tbl vmh-dtbl", [
        el("colgroup", null, [
          el("col", "vmh-dc-day"), el("col", "vmh-dc-p"), el("col", "vmh-dc-p"),
          el("col", "vmh-dc-p"), el("col", "vmh-dc-max"), el("col", "vmh-dc-pts"), el("col", "vmh-dc-sz")
        ]),
        el("thead", null, el("tr", null, [
          el("th", null, "UTC day"), el("th", "num", "p50"), el("th", "num", "p95"),
          el("th", "num", "p99"), el("th", "num", "Busiest"),
          el("th", "num vmh-dt-pts", "Points"), el("th", "num vmh-dt-sz", "Size")
        ])),
        el("tbody", null, rows)
      ]);
      wrap.appendChild(tbl);
      if (days.length > 14) {
        wrap.appendChild(el("button", "gl-btn sm ghost vmh-dt-more",
          state.daysExpanded ? "Show newest 14 \u2039" : "Show all " + days.length,
          {type: "button", "aria-expanded": String(state.daysExpanded), "data-vmh-days-exp": "1"}));
      }
      return wrap;
    }

    function renderOverviewTab(doc, vmObj, errMsg) {
      var covTxt = (doc && doc.coverage && doc.coverage.text) || "";
      var out = el("div", "vmh-panel", [
        el("div", "vmh-bar", [
          rangeBar(),
          el("div", "vmh-bar-r", [
            covTxt ? el("span", "vmh-muted vmh-nowrap", covTxt) : null,
            refreshBtn("data-vmh-sheet-refresh")
          ])
        ])
      ], {"data-vn-key": "vmh:ov:" + state.id + ":" + state.range + ":" + state.measure + ":" + state.takenSub + ":" + state.daysExpanded + ":" + (errMsg ? "err" : (doc ? (doc.empty_reason || "ok") : "wait"))});

      var hb = honestBox(doc, errMsg);
      if (hb) { out.appendChild(hb); return out; }

      var none = !vmObj || vmObj.hist_state === "none" || vmObj.hist_state === "off" || doc.empty_reason === "no_history";
      var jumpCard = el("div", "vmh-jump-card", [
        el("b", null, none ? ((vmObj && vmObj.hist_state === "off") ? "Powered off in this range" : "No history in this range") : "Stored history \u00b7 " + rangeLabel(state.range)),
        el("span", "vmh-muted", covTxt || (vmObj && vmObj.hist_text) || ""),
        none ? null : el("div", "vmh-jump-grid", MEASURES.map(function (m) {
          var meta = MEASURE_META[m];
          return el("button", "gl-btn sm vmh-jump-btn", [
            el("i", "vmh-dot " + metricClass(m === "taken" ? "balloon" : m, "vmh-bg-")),
            el("span", null, "See " + meta.label + " over time \u203a")
          ], {type: "button", "data-vmh-goto-time": m, title: "Open Over time focused on " + meta.full});
        }))
      ]);
      out.appendChild(el("div", "vmh-ov-grid", [jumpCard, rightsizeCard(doc.sizing)]));

      if (!none) {
        var dailyCount = (doc.daily || []).length;
        if (dailyCount > 0) {
          var dailyWrap = renderDailyTable(doc);
          var fold = api.foldBtn("vmh:daily:" + state.id, "Daily numbers (" + dailyCount + ")", dailyWrap, {open: false});
          out.appendChild(el("div", "vmh-fold-sec", [fold, dailyWrap]));
        } else {
          out.appendChild(el("div", "vmh-muted", "No daily numbers in this window."));
        }
      }
      return out;
    }

    /* ---------- TAB 2: Over time (stored daily chart only + right-margin limit label) ---------- */
    function drawGapRects(kids, gaps, from, to, xOf, yTop, yH, patId, showText) {
      for (var i = 0; i < (gaps || []).length; i++) {
        var g = gaps[i];
        var a = xOf(Math.max(from, g.from));
        var b = xOf(Math.min(to, g.to));
        if (b <= a) continue;
        kids.push(svgNode("rect", {x: a.toFixed(1), y: yTop, width: Math.max(1.5, b - a).toFixed(1), height: yH, fill: "url(#" + patId + ")"}));
        if (showText && b - a > 92) {
          var txt = g.kind === "off" ? "Powered off" : "No readings";
          kids.push(svgNode("text", {x: ((a + b) / 2).toFixed(1), y: (yTop + yH / 2 + 4).toFixed(1), "text-anchor": "middle", "class": "vmh-caption"}, null, txt));
        }
      }
    }
    function maxOfPts(pts, metric, lim, extraPts) {
      if (metric === "cpu" || metric === "mem") return 100;
      var hi = lim * 1.25;
      for (var i = 0; i < (pts || []).length; i++) {
        var p = pts[i];
        var v = isTakenMetric(metric) ? (p && p[2]) : ((p && p[2] !== null && p[2] !== undefined) ? p[2] : (p && p[1]));
        if (v !== null && v !== undefined && v > hi) hi = v;
      }
      if (extraPts) {
        for (var j = 0; j < (pts || []).length; j++) {
          var bp = pts[j], sp = extraPts[j];
          var bv = bp && bp[2] !== null && bp[2] !== undefined ? bp[2] : 0;
          var sv = sp && sp[2] !== null && sp[2] !== undefined ? sp[2] : 0;
          if (bv + sv > hi) hi = bv + sv;
        }
      }
      return CH.niceMax(hi, metric === "ready" ? 10 : 150);
    }

    function buildFocusChart(doc, metric, geom) {
      var s = doc.series || {};
      var pts = (s.pts && s.pts[metric]) || [];
      var missing = s.missing && s.missing[metric];
      var taken = isTakenMetric(metric);
      var unit = taken ? "MB" : "%";
      var lim = limitOf(doc, metric);
      var span = Math.max(1, s.to - s.from);
      var W = geom.W, L = geom.L, R = geom.R, endX = W - R, PW = endX - L;
      var T = 14, B = 172, PH = B - T;
      var max = maxOfPts(pts, metric, lim);
      var xOf = function (t) { return L + clamp((t - s.from) / span, 0, 1) * PW; };
      var yOf = function (v) { return B - clamp(v / max, 0, 1) * PH; };
      var legendTxt = taken ? "Stored daily busiest (UTC day)" : (s.step_text || "Stored daily p50\u2013p95 (UTC day) \u00b7 dots show busiest reading");

      var head = el("div", "vmh-focus-hd", [
        el("div", "vmh-focus-title", [
          el("i", "vmh-swatch " + metricClass(metric, "vmh-bg-")),
          el("b", null, labelOfMetric(metric) + " \u00b7 " + unit),
          el("span", "vmh-muted", legendTxt)
        ])
      ]);
      if (missing) return el("div", "vmh-focus-card", [head, el("div", "vmh-missing", missing)]);

      var patId = "vmh-fhat-" + hs(state.id + metric + state.range).toString(36);
      var events = doc.events || [];
      var tickY = B + (events.length ? 33 : 18);
      var kids = [
        svgNode("defs", null, [
          svgNode("pattern", {id: patId, patternUnits: "userSpaceOnUse", width: 7, height: 7}, [
            svgNode("path", {d: "M0 7L7 0", "class": "vmh-hatch"})
          ])
        ])
      ];
      var limY = yOf(lim);
      for (var i = 0; i <= 4; i++) {
        var tv = max * i / 4;
        var ty = yOf(tv);
        kids.push(svgNode("line", {x1: L, y1: ty.toFixed(1), x2: endX, y2: ty.toFixed(1), "class": "vmh-grid"}));
        var tStr = tv >= 1000 ? (Math.round(tv / 100) / 10) + "k" : String(Math.round(tv * 10) / 10);
        kids.push(svgNode("text", {x: L - 6, y: (ty + 3.5).toFixed(1), "text-anchor": "end", "class": "vmh-axis"}, null, tStr));
      }
      drawGapRects(kids, doc.gaps, s.from, s.to, xOf, T, PH, patId, true);

      var strokeCls = metricClass(metric, "vmh-s-");
      var fillCls = metricClass(metric, "vmh-f-");
      if (taken) {
        var bw = Math.max(2, Math.min(12, PW / Math.max(pts.length, 1) * 0.72));
        for (var bi = 0; bi < pts.length; bi++) {
          var mv = pts[bi][2];
          if (mv !== null && mv !== undefined && mv > 0) {
            var bh = Math.max(1.5, Math.min(mv, max) / max * PH);
            kids.push(svgNode("rect", {
              x: (xOf(pts[bi][0]) - bw / 2).toFixed(1),
              y: (B - bh).toFixed(1),
              width: bw.toFixed(1),
              height: bh.toFixed(1),
              "class": fillCls + " vmh-bar-a"
            }));
          }
        }
      } else {
        lineRuns(pts, function (run) {
          var trace = polyPts(run, xOf, yOf, 1);
          var hasEdge = run.every(function (p) { return p[3] !== null && p[3] !== undefined; });
          if (hasEdge) {
            var edge = polyPts(run.slice().reverse(), xOf, yOf, 3);
            kids.push(svgNode("path", {d: "M" + trace + " L" + edge + " Z", "class": fillCls + " vmh-band-daily"}));
            kids.push(svgNode("path", {d: "M" + edge, fill: "none", "class": strokeCls + " vmh-p50"}));
          }
          kids.push(svgNode("path", {d: "M" + trace, fill: "none", "class": strokeCls + " vmh-line"}));
          if (run.length === 1) {
            kids.push(svgNode("circle", {cx: xOf(run[0][0]).toFixed(1), cy: yOf(run[0][1]).toFixed(1), r: "2.4", "class": fillCls}));
          }
          for (var k = 0; k < run.length; k++) {
            if (run[k][2] !== null && run[k][2] !== undefined) {
              kids.push(svgNode("circle", {cx: xOf(run[k][0]).toFixed(1), cy: yOf(run[k][2]).toFixed(1), r: "2.3", "class": fillCls}));
            }
          }
        });
      }

      // Limit line across plot area; label ALWAYS placed outside plot area in right margin.
      kids.push(svgNode("line", {x1: L, y1: limY.toFixed(1), x2: endX, y2: limY.toFixed(1), "class": "vmh-limit"}));
      var parts = limitParts(doc, metric);
      var lblY = clamp(limY, T + 10, B - 12);
      kids.push(svgNode("text", {
        x: (endX + 6).toFixed(1),
        y: (lblY - 2).toFixed(1),
        "text-anchor": "start",
        "class": "vmh-caption vmh-lim-lbl"
      }, [
        svgNode("tspan", {x: (endX + 6).toFixed(1), dy: "0"}, null, parts[0]),
        svgNode("tspan", {x: (endX + 6).toFixed(1), dy: "12"}, null, parts[1])
      ]));

      var ticks = [0, 0.25, 0.5, 0.75, 1].map(function (f) { return s.from + f * span; });
      ticks.forEach(function (t, idx) {
        var tx = xOf(t);
        kids.push(svgNode("line", {x1: tx.toFixed(1), y1: B, x2: tx.toFixed(1), y2: B + 4, "class": "vmh-grid"}));
        var anchor = idx === ticks.length - 1 ? "end" : idx === 0 ? "start" : "middle";
        kids.push(svgNode("text", {x: tx.toFixed(1), y: tickY, "text-anchor": anchor, "class": "vmh-axis"}, null, F.dayShort(t)));
      });

      events.forEach(function (e) {
        if (e.t < s.from || e.t > s.to + 300000) return;
        var ex = xOf(e.t);
        kids.push(svgNode("line", {x1: ex.toFixed(1), y1: T, x2: ex.toFixed(1), y2: B + 6, "class": "vmh-evline"}));
        kids.push(svgNode("g", {"class": "vmh-flag"}, [
          svgNode("title", null, null, F.time(e.t) + " \u00b7 " + e.text),
          svgNode("circle", {cx: ex.toFixed(1), cy: B + 10, r: "9", "class": "vmh-evcircle"}),
          svgNode("text", {x: ex.toFixed(1), y: B + 14, "text-anchor": "middle", "class": "vmh-evicon"}, null, EV_ICON[e.kind] || "\u2022")
        ]));
      });

      kids.push(svgNode("line", {"class": "vmh-xhair", x1: L, x2: L, y1: T, y2: B, visibility: "hidden"}));
      kids.push(svgNode("circle", {"class": "vmh-xdot " + fillCls, cx: L, cy: B, r: "3.5", visibility: "hidden"}));
      kids.push(svgNode("rect", {x: L, y: T, width: PW, height: PH, fill: "transparent", "class": "vmh-hit", "data-vmh-hit": "focus"}));

      var svg = svgNode("svg", {
        viewBox: "0 0 " + W + " " + (tickY + 6),
        "class": "vmh-svg",
        "data-vmh-sync": metric,
        "data-vmh-l": String(L), "data-vmh-pw": String(PW), "data-vmh-endx": String(endX),
        "data-vmh-t": String(T), "data-vmh-ph": String(PH), "data-vmh-ymax": String(max),
        role: "img",
        "aria-label": labelOfMetric(metric) + ", " + legendTxt + ", " + (fmtTz || "UTC")
      }, kids);
      return el("div", "vmh-focus-card", [head, svg]);
    }

    function buildStripButton(doc, measureKey, geom) {
      var s = doc.series || {};
      var isTaken = measureKey === "taken";
      var metric = isTaken ? "balloon" : measureKey;
      var pts = (s.pts && s.pts[metric]) || [];
      var swpPts = isTaken && s.pts ? (s.pts.swapped || []) : null;
      var swpMiss = isTaken && s.missing && s.missing.swapped;
      var meta = MEASURE_META[measureKey];
      var lim = limitOf(doc, metric);
      var span = Math.max(1, s.to - s.from);
      var W = geom.W, L = geom.L, R = geom.R, endX = W - R, PW = endX - L;
      var SH = 30, T = 2, B = T + SH;
      var max = maxOfPts(pts, metric, lim, swpMiss ? null : swpPts);
      var xOf = function (t) { return L + clamp((t - s.from) / span, 0, 1) * PW; };
      var yOf = function (v) { return B - clamp(v / max, 0, 1) * SH; };
      var limTxt = isTaken ? lim + " MB" : lim + " %";
      var statLbl = isTaken ? "Daily busiest \u00b7 Limit " + limTxt : "Daily p95 \u00b7 Limit " + limTxt;

      var patId = "vmh-shat-" + hs(state.id + measureKey + state.range).toString(36);
      var kids = [
        svgNode("defs", null, [
          svgNode("pattern", {id: patId, patternUnits: "userSpaceOnUse", width: 6, height: 6}, [
            svgNode("path", {d: "M0 6L6 0", "class": "vmh-hatch"})
          ])
        ]),
        svgNode("rect", {x: L, y: T, width: PW, height: SH, "class": "vmh-strip-bg"})
      ];
      drawGapRects(kids, doc.gaps, s.from, s.to, xOf, T, SH, patId, false);

      var ly = yOf(lim);
      kids.push(svgNode("line", {x1: L, y1: ly.toFixed(1), x2: endX, y2: ly.toFixed(1), "class": "vmh-limit-thin"}));
      kids.push(svgNode("line", {x1: L - 3, y1: ly.toFixed(1), x2: L, y2: ly.toFixed(1), "class": "vmh-limit-tick"}));
      kids.push(svgNode("text", {x: L - 6, y: (ly + 3).toFixed(1), "text-anchor": "end", "class": "vmh-strip-ax"}, null, String(lim)));

      if (isTaken) {
        var bw = Math.max(1.2, Math.min(5, PW / Math.max(pts.length, 1) * 0.78));
        for (var i = 0; i < pts.length; i++) {
          var bt = pts[i][0];
          var bv = pts[i][2];
          var sv = (!swpMiss && swpPts && swpPts[i]) ? swpPts[i][2] : 0;
          var bx = xOf(bt) - bw / 2;
          if (bv && bv > 0) {
            var bh = Math.max(1, Math.min(bv, max) / max * SH);
            kids.push(svgNode("rect", {x: bx.toFixed(1), y: (B - bh).toFixed(1), width: bw.toFixed(1), height: bh.toFixed(1), "class": "vmh-f-balloon vmh-bar-a"}));
          }
          if (sv && sv > 0) {
            var baseH = bv && bv > 0 ? Math.min(bv, max) / max * SH : 0;
            var sh = Math.max(1, Math.min(sv, max - (bv || 0)) / max * SH);
            kids.push(svgNode("rect", {x: bx.toFixed(1), y: (B - baseH - sh).toFixed(1), width: bw.toFixed(1), height: sh.toFixed(1), "class": "vmh-f-swapped vmh-bar-b"}));
          }
        }
      } else {
        var sCls = metricClass(measureKey, "vmh-s-");
        var fCls = metricClass(measureKey, "vmh-f-");
        lineRuns(pts, function (run) {
          var trace = polyPts(run, xOf, yOf, 1);
          if (run.every(function (p) { return p[3] !== null && p[3] !== undefined; })) {
            var edge = polyPts(run.slice().reverse(), xOf, yOf, 3);
            kids.push(svgNode("path", {d: "M" + trace + " L" + edge + " Z", "class": fCls + " vmh-band"}));
          }
          kids.push(svgNode("path", {d: "M" + trace, fill: "none", "class": sCls + " vmh-line-thin"}));
          if (run.length === 1) {
            kids.push(svgNode("circle", {cx: xOf(run[0][0]).toFixed(1), cy: yOf(run[0][1]).toFixed(1), r: "2.0", "class": fCls}));
          }
        });
      }
      (doc.events || []).forEach(function (e) {
        var ex = xOf(e.t);
        if (ex >= L && ex <= endX) kids.push(svgNode("line", {x1: ex.toFixed(1), y1: T, x2: ex.toFixed(1), y2: B, "class": "vmh-evline"}));
      });
      kids.push(svgNode("line", {"class": "vmh-xhair", x1: L, x2: L, y1: T, y2: B, visibility: "hidden"}));
      kids.push(svgNode("rect", {x: L, y: T, width: PW, height: SH, fill: "transparent", "data-vmh-hit": "strip"}));

      var svg = svgNode("svg", {
        viewBox: "0 0 " + W + " " + (SH + 4),
        "class": "vmh-svg vmh-strip-svg",
        "data-vmh-sync": measureKey, "data-vmh-l": String(L), "data-vmh-pw": String(PW),
        "aria-hidden": "true"
      }, kids);
      var dotCls = metricClass(metric, "vmh-bg-");
      var topRow = el("span", "vmh-strip-hd", [
        el("span", "vmh-strip-l", [
          el("i", "vmh-dot " + dotCls),
          el("b", null, meta.label)
        ]),
        el("span", "vmh-strip-r", [
          el("span", "vmh-muted num", statLbl),
          el("span", "vmh-focus-cue", "Focus \u203a")
        ])
      ]);
      return el("button", "vmh-strip", [topRow, svg], {
        type: "button", "data-vmh-focus": measureKey, title: "Focus on " + meta.full
      });
    }

    function buildConfigLane(doc, vmObj, geom) {
      var s = doc.series || {};
      var span = Math.max(1, s.to - s.from);
      var W = geom.W, L = geom.L, R = geom.R, endX = W - R, PW = endX - L;
      var xOf = function (t) { return L + clamp((t - s.from) / span, 0, 1) * PW; };
      var T_CPU = 6, H_CPU = 22, T_MEM = 34, H_MEM = 22, H_TOT = 74;
      var resizeEv = (doc.events || []).filter(function (e) { return e.kind === "resize"; })[0];
      var mR = resizeEv ? /(\d+)\s*(?:\u2192|->)\s*(\d+)\s*vCPU.*?(\d+)\s*(?:\u2192|->)\s*(\d+)\s*GB/.exec(resizeEv.text || "") : null;
      var oldC = mR ? Number(mR[1]) : (vmObj.cpus || 2);
      var oldM = mR ? Number(mR[3]) : (vmObj.mem_gb || 4);
      var newC = mR ? Number(mR[2]) : (vmObj.cpus || 2);
      var newM = mR ? Number(mR[4]) : (vmObj.mem_gb || 4);
      var rAt = resizeEv ? resizeEv.t : -1;
      var maxC = Math.max(oldC, newC, 2) * 1.25;
      var maxM = Math.max(oldM, newM, 4) * 1.25;
      var yCpu = function (v) { return T_CPU + H_CPU - (v / maxC) * (H_CPU - 5); };
      var yMem = function (v) { return T_MEM + H_MEM - (v / maxM) * (H_MEM - 5); };

      var kids = [
        svgNode("rect", {x: L, y: T_CPU, width: PW, height: H_CPU, "class": "vmh-cfg-box"}),
        svgNode("rect", {x: L, y: T_MEM, width: PW, height: H_MEM, "class": "vmh-cfg-box"}),
        svgNode("text", {x: L - 6, y: T_CPU + 15, "text-anchor": "end", "class": "vmh-strip-ax"}, null, "vCPU"),
        svgNode("text", {x: L - 6, y: T_MEM + 15, "text-anchor": "end", "class": "vmh-strip-ax"}, null, "GB")
      ];
      if (rAt > s.from && rAt < s.to) {
        var rx = xOf(rAt);
        kids.push(svgNode("path", {d: "M" + L + "," + yCpu(oldC).toFixed(1) + "H" + rx.toFixed(1) + "V" + yCpu(newC).toFixed(1) + "H" + endX, fill: "none", "class": "vmh-s-cpu vmh-line"}));
        kids.push(svgNode("path", {d: "M" + L + "," + yMem(oldM).toFixed(1) + "H" + rx.toFixed(1) + "V" + yMem(newM).toFixed(1) + "H" + endX, fill: "none", "class": "vmh-s-mem vmh-line"}));
        kids.push(svgNode("line", {x1: rx.toFixed(1), y1: T_CPU, x2: rx.toFixed(1), y2: T_MEM + H_MEM, "class": "vmh-evline"}));
        var align = rx > L + PW * 0.65 ? "end" : "start";
        var lx = rx + (align === "end" ? -4 : 4);
        kids.push(svgNode("text", {x: lx.toFixed(1), y: T_CPU + 11, "text-anchor": align, "class": "vmh-caption"}, null, oldC + "\u2192" + newC + " vCPU \u00b7 " + F.dayShort(rAt)));
        kids.push(svgNode("text", {x: lx.toFixed(1), y: T_MEM + 11, "text-anchor": align, "class": "vmh-caption"}, null, oldM + "\u2192" + newM + " GB"));
      } else {
        var cc = rAt > 0 && s.to < rAt ? oldC : newC;
        var cm = rAt > 0 && s.to < rAt ? oldM : newM;
        kids.push(svgNode("path", {d: "M" + L + "," + yCpu(cc).toFixed(1) + "H" + endX, fill: "none", "class": "vmh-s-cpu vmh-line"}));
        kids.push(svgNode("path", {d: "M" + L + "," + yMem(cm).toFixed(1) + "H" + endX, fill: "none", "class": "vmh-s-mem vmh-line"}));
        kids.push(svgNode("text", {x: L + 5, y: T_CPU + 11, "class": "vmh-strip-ax"}, null, cc + " vCPU"));
        kids.push(svgNode("text", {x: L + 5, y: T_MEM + 11, "class": "vmh-strip-ax"}, null, cm + " GB"));
      }
      (doc.events || []).forEach(function (e) {
        if (e.t < s.from || e.t > s.to || e.kind === "resize") return;
        var ex = xOf(e.t);
        kids.push(svgNode("line", {x1: ex.toFixed(1), y1: T_CPU - 2, x2: ex.toFixed(1), y2: T_MEM + H_MEM + 2, "class": e.kind === "reboot" ? "vmh-s-ready vmh-line-thin" : "vmh-evline"}));
        kids.push(svgNode("text", {x: clamp(ex, L + 28, endX - 28).toFixed(1), y: T_MEM + H_MEM + 12, "text-anchor": "middle", "class": "vmh-strip-ax"}, null, (EV_WORD[e.kind] || "Event") + " " + F.dayShort(e.t)));
      });
      kids.push(svgNode("line", {"class": "vmh-xhair", x1: L, x2: L, y1: T_CPU, y2: T_MEM + H_MEM, visibility: "hidden"}));
      kids.push(svgNode("rect", {x: L, y: T_CPU, width: PW, height: (T_MEM + H_MEM) - T_CPU, fill: "transparent", "data-vmh-hit": "cfg"}));
      var svg = svgNode("svg", {
        viewBox: "0 0 " + W + " " + H_TOT,
        "class": "vmh-svg vmh-cfg-svg",
        "data-vmh-sync": "cfg", "data-vmh-l": String(L), "data-vmh-pw": String(PW),
        role: "img", "aria-label": "Size and restarts lane"
      }, kids);
      return el("div", "vmh-cfg-card", [svg]);
    }

    function renderOvertimeTab(doc, vmObj, errMsg) {
      var W = measureSheetWidth();
      lastPlotW = W;
      // Right margin R=74 reserves space for the limit-line label strictly outside the plot area.
      var geom = {W: W, L: 42, R: 74};
      var out = el("div", "vmh-panel", [
        el("div", "vmh-bar", [rangeBar(), measureSwitch(false), refreshBtn("data-vmh-sheet-refresh")])
      ], {"data-vn-key": "vmh:ot:" + state.id + ":" + state.range + ":" + state.measure + ":" + state.takenSub + ":" + W + ":" + (errMsg ? "err" : (doc ? (doc.empty_reason || "ok") : "wait"))});

      var hb = honestBox(doc, errMsg);
      if (hb) { out.appendChild(hb); return out; }

      if (!vmObj || vmObj.hist_state === "none" || vmObj.hist_state === "off" || doc.empty_reason === "no_history") {
        out.appendChild(el("div", "vmh-empty", [
          el("b", null, (vmObj && vmObj.hist_state === "off") ? "Powered off in this range" : "No history in this range"),
          el("span", "vmh-muted", (vmObj && vmObj.hist_text) || ""),
          rightsizeCard(doc.sizing)
        ]));
        return out;
      }

      var s = doc.series || {};
      var focusMetric = metricOfMeasure(state.measure);
      activePlot = {
        vmId: state.id,
        from: s.from, to: s.to, step: s.step,
        W: W, L: geom.L, R: geom.R, PW: W - geom.L - geom.R,
        focusMetric: focusMetric,
        pts: s.pts || {}
      };

      var notes = [];
      (doc.gaps || []).forEach(function (g) {
        var fDay = dayKeyTz(g.from);
        var tDay = dayKeyTz(g.to);
        var rangeTxt = fDay === tDay ? F.dayShort(g.from) : (F.dayShort(g.from) + " \u2013 " + F.dayShort(g.to));
        notes.push(rangeTxt + " \u00b7 " + g.why);
      });
      if (notes.length) {
        out.appendChild(el("div", "vmh-issues", notes.map(function (t) { return el("div", "vmh-issue", "\u25b3 " + t); })));
      }

      var defRo = "Hover for stored daily values \u00b7 " + (fmtTz || "UTC");
      out.appendChild(el("div", "vmh-readout num", defRo, {"data-vmh-readout": "1", "data-vmh-default": defRo, "aria-live": "polite"}));
      out.appendChild(buildFocusChart(doc, focusMetric, geom));

      var strips = el("div", "vmh-strips");
      MEASURES.forEach(function (m) {
        if (m === state.measure) return;
        strips.appendChild(buildStripButton(doc, m, geom));
      });
      out.appendChild(strips);

      var events = doc.events || [];
      if (events.length) {
        out.appendChild(el("div", "vmh-evlist", events.map(function (e) {
          return el("div", "vmh-evrow", [
            el("b", "num", (EV_ICON[e.kind] || "\u2022") + " " + F.time(e.t)),
            el("span", null, e.text)
          ]);
        })));
      }

      var cfgWrap = buildConfigLane(doc, vmObj, geom);
      var cfgFold = api.foldBtn("vmh:cfg", "Size and restarts", cfgWrap, {open: false});
      out.appendChild(el("div", "vmh-fold-sec", [cfgFold, cfgWrap]));
      return out;
    }

    /* ---------- hook: vmHistory (inside VM sheet) ---------- */
    function vmHistory(vmId) {
      bindEvents();
      var id = String(vmId || "");
      if (state.id !== id) {
        state.id = id;
        state.daysExpanded = false;
      }
      var site = currentSite();
      var vk = vmKey(id, state.range, site);
      var vEntry = vmCache[vk];
      var vActive = vEntry && vEntry.loading && vEntry.seq === vmSeq;
      if (!vEntry || (!vEntry.data && !vEntry.err && !vActive)) {
        fetchVm(id, state.range, false);
        vEntry = vmCache[vk];
      }
      // Strictly render ONLY the exact (vm, range, center) response — never stale data from another range.
      var vDoc = (vEntry && vEntry.data) ? vEntry.data : null;
      var vErr = (vEntry && vEntry.err) || "";
      if (vDoc && vDoc.meta) ensureFmt(vDoc.meta);

      activePlot = null;
      cursorT = null;
      var vmObj = (vDoc && vDoc.vm) || null;
      var tabs = [
        {key: "overview", label: "Overview"},
        {key: "overtime", label: "Over time"}
      ];
      var tabBar = el("div", "vmh-tabs", tabs.map(function (t) {
        var active = state.tab === t.key;
        return el("button", "gl-tab vmh-tab" + (active ? " active" : ""), t.label, {
          type: "button", role: "tab",
          "aria-selected": active ? "true" : "false",
          tabindex: active ? "0" : "-1",
          "data-vmh-tab": t.key
        });
      }), {role: "tablist", "aria-label": "VM history views", "data-vn-key": "vmh:tabs:" + id + ":" + state.tab});

      var vDataTag = vErr ? "err" : (vDoc ? (vDoc.empty_reason || "ok") : "wait");
      var body = state.tab === "overtime" ? renderOvertimeTab(vDoc, vmObj, vErr) : renderOverviewTab(vDoc, vmObj, vErr);

      return el("section", "gl-sec vmh-history vmh-sheet-body", [
        tabBar,
        el("div", "vmh-daily-note vmh-muted", "Daily values."),
        body,
        vDoc ? sourceFooter("sheet", vDoc) : null
      ], {
        "data-vn-key": "vmh:sheet:" + id + ":" + site + ":" + state.tab + ":" + state.range + ":" + state.measure + ":" + state.takenSub + ":" + state.daysExpanded + ":" + state.days + ":" + state.lens + ":" + state.sortCol + ":" + state.sortDir + ":" + state.view + ":" + vDataTag
      });
    }

    /* ---------- VMware tab: calm top line + daily-table-only list view ---------- */
    function filterAndSortRows(rows) {
      var q = state.query.trim().toLowerCase();
      var lens = state.lens;
      var filtered = (rows || []).filter(function (r) {
        if (lens !== "all" && !(r.over && r.over[lens] > 0)) return false;
        if (q && String(r.name || "").toLowerCase().indexOf(q) < 0 &&
            String(r.host || "").toLowerCase().indexOf(q) < 0 &&
            String(r.svc || "").toLowerCase().indexOf(q) < 0) return false;
        return true;
      });
      var col = state.sortCol;
      var dir = state.sortDir === "asc" ? 1 : -1;
      filtered.sort(function (a, b) {
        if (col === "name") return String(a.name || "").localeCompare(String(b.name || "")) * dir;
        if (col === "hist") return String(a.hist_label || "").localeCompare(String(b.hist_label || "")) * dir;
        var av, bv;
        if (col === "daysOver") {
          av = (a.over && a.over[lens]) || 0;
          bv = (b.over && b.over[lens]) || 0;
        } else {
          av = (a.over && a.over[col]) || 0;
          bv = (b.over && b.over[col]) || 0;
        }
        if (av !== bv) return (av - bv) * dir;
        return String(a.name || "").localeCompare(String(b.name || ""));
      });
      return filtered;
    }

    function buildListTable(doc) {
      var rows = filterAndSortRows(doc ? doc.vms : []);
      var lens = state.lens;
      var activeCol = state.measure === "taken" ? "balloon" : state.measure;
      var topSet = {};
      rows.slice(0, 25).forEach(function (r) { topSet[r.id] = 1; });
      var byCenter = {}, order = [];
      rows.forEach(function (r) {
        var code = r.site || "No center";
        if (!byCenter[code]) { byCenter[code] = []; order.push(code); }
        byCenter[code].push(r);
      });
      var headers = [
        {key: "name", label: "VM", cls: "vmh-c-vm"},
        {key: null, label: "Host \u00b7 Service", cls: "vmh-c-host"},
        {key: "cpu", label: "Busy CPU", cls: "vmh-c-num", num: true, measure: "cpu"},
        {key: "mem", label: "Mem high", cls: "vmh-c-num", num: true, measure: "mem"},
        {key: "ready", label: "Waiting", cls: "vmh-c-num", num: true, measure: "ready"},
        {key: "balloon", label: "Taken back", cls: "vmh-c-tkn", num: true, measure: "taken"},
        {key: "daysOver", label: "Days over", cls: "vmh-c-days", num: true},
        {key: "hist", label: "History", cls: "vmh-c-hist"}
      ];
      var trHead = el("tr");
      headers.forEach(function (h) {
        var isActiveM = h.measure && h.key === activeCol;
        var cls = h.cls + (h.num ? " num" : "") + (isActiveM ? " vmh-col-active" : "");
        if (!h.key) { trHead.appendChild(el("th", cls, h.label, {scope: "col"})); return; }
        var sorted = state.sortCol === h.key;
        var cue = sorted ? (state.sortDir === "asc" ? " \u25b2" : " \u25bc") : " \u21c5";
        trHead.appendChild(el("th", cls, [
          el("button", "vmh-sort-btn" + (sorted ? " on" : ""), [
            h.label,
            el("span", "vmh-sort-ico" + (sorted ? " on" : ""), cue, {"aria-hidden": "true"})
          ], {type: "button", "data-vmh-sort": h.key})
        ], {scope: "col"}));
      });
      var tbody = el("tbody");
      if (!rows.length) {
        var hasLvl1 = doc && (doc.sources || []).some(function (s) { return s.stats_level === 1; });
        var eMsg = (lens === "limit" && hasLvl1) ? "No limit readings (some vCenters keep statistics level 1)." : "No VMs match this filter.";
        tbody.appendChild(el("tr", null, [el("td", "vmh-muted vmh-empty-row", eMsg, {colspan: "8"})]));
      } else {
        order.forEach(function (code) {
          var list = byCenter[code];
          var isOpen = !!state.openGroups[code];
          var topInGrp = list.filter(function (r) { return topSet[r.id]; });
          var canExpand = list.length > topInGrp.length;
          var visible = !canExpand ? list : (isOpen ? list.slice(0, state.groupLimit[code] || 50) : topInGrp);
          var countLabel = list.length + (list.length === 1 ? " VM" : " VMs");
          if (!canExpand) {
            tbody.appendChild(el("tr", "vmh-grp-row", [
              el("td", null, [
                el("div", "vmh-grp-hd", [
                  (api.siteMark && code !== "No center") ? api.siteMark(code) : el("b", null, code),
                  el("span", "vmh-grp-cnt num", countLabel)
                ])
              ], {colspan: "8"})
            ]));
          } else {
            var note = isOpen ? "Showing " + visible.length + " of " + list.length + " \u2014 fold" :
              (topInGrp.length ? "Showing " + topInGrp.length + " worst of " + list.length + " \u2014 show all " + list.length : "Folded \u00b7 " + countLabel + " \u2014 show all " + list.length);
            tbody.appendChild(el("tr", "vmh-grp-row", [
              el("td", null, [
                el("button", "vmh-grp-btn", [
                  el("span", "gl-chev", isOpen ? "\u25be" : "\u25b8", {"aria-hidden": "true"}),
                  (api.siteMark && code !== "No center") ? api.siteMark(code) : el("b", null, code),
                  el("span", "vmh-grp-cnt num", countLabel),
                  el("span", "vmh-muted vmh-grp-note", note)
                ], {type: "button", "aria-expanded": isOpen ? "true" : "false", "data-vmh-grp": code})
              ], {colspan: "8"})
            ]));
          }
          visible.forEach(function (r) {
            var href = "#vmware/vm/" + encodeURIComponent(r.id);
            var emptyHist = r.hist_state === "none" || r.hist_state === "off";
            function dayCell(key) {
              if (emptyHist) return "\u2014";
              var n = (r.over && r.over[key]) || 0;
              return n + " d";
            }
            tbody.appendChild(el("tr", "vmh-vm-row", [
              el("td", "name vmh-c-vm", [
                el("a", "gl-name", r.name, {href: href, title: r.name}),
                el("small", "vmh-muted vmh-mob-sub", (r.host || "") + (r.hist_label ? " \u00b7 " + r.hist_label : ""))
              ]),
              el("td", "vmh-c-host", [el("span", "vmh-ell", (r.host || "") + " \u00b7 " + (r.svc || ""), {title: (r.host || "") + " \u00b7 " + (r.svc || "")})]),
              el("td", "num vmh-c-num" + (activeCol === "cpu" ? " vmh-col-active" : ""), dayCell("cpu")),
              el("td", "num vmh-c-num" + (activeCol === "mem" ? " vmh-col-active" : ""), dayCell("mem")),
              el("td", "num vmh-c-num" + (activeCol === "ready" ? " vmh-col-active" : ""), dayCell("ready")),
              el("td", "num vmh-c-tkn" + (activeCol === "balloon" ? " vmh-col-active" : ""), dayCell("balloon")),
              el("td", "num vmh-c-days", ((r.over && r.over[lens]) || 0) + " of " + state.days),
              el("td", "vmh-c-hist", [el("span", "vmh-hist-tag", r.hist_label || "")])
            ], {"data-vmh-row-href": href}));
          });
          if (isOpen && list.length > visible.length) {
            var left = list.length - visible.length;
            tbody.appendChild(el("tr", "vmh-more-row", [
              el("td", null, [
                el("button", "gl-btn xs", "Show " + Math.min(50, left) + " more at " + code + " (" + left + " left)", {
                  type: "button", "data-vmh-gmore": code
                })
              ], {colspan: "8"})
            ]));
          }
        });
      }
      var gKey = Object.keys(state.openGroups).filter(function (k) { return state.openGroups[k]; }).sort().map(function (k) {
        return k + ":" + (state.groupLimit[k] || 50);
      }).join(",");
      return el("div", "vmh-tbl-wrap", [
        el("table", "gl-tbl compact vmh-tbl", [
          el("colgroup", null, headers.map(function (h) { return el("col", h.cls); })),
          el("thead", null, trHead),
          tbody
        ])
      ], {
        "data-vmh-results": "1",
        "data-vn-key": "vmh:res:" + currentSite() + ":" + state.days + ":" + state.lens + ":" + state.measure + ":" + state.sortCol + ":" + state.sortDir + ":" + gKey
      });
    }

    function vmwareTop(opts) {
      bindEvents();
      var site = (opts && opts.site) || currentSite();
      var k = listKey(state.days, site);
      var entry = listCache[k];
      var active = entry && entry.loading && entry.seq === listSeq;
      if (!entry || (!entry.data && !entry.err && !active)) {
        fetchList(state.days, site, false);
        entry = listCache[k];
      }
      var doc = (entry && entry.data) ? entry.data : null;
      var errMsg = (entry && entry.err) || "";
      if (doc && doc.meta) ensureFmt(doc.meta);
      var cnts = (doc && doc.counts) || {all: 0, cpu: 0, ready: 0, mem: 0, balloon: 0, limit: 0, gaps: 0};
      var totalVms = cnts.all || ((doc && doc.vms) ? doc.vms.length : 0);
      if (document.body) document.body.classList.toggle("vmh-vmview", state.view === "vms");

      var viewSwitch = el("div", "vmh-choices", [
        el("button", "gl-btn sm vmh-choice", "Hosts and datastores", {
          type: "button", "aria-pressed": state.view === "hosts" ? "true" : "false", "data-vmh-view": "hosts"
        }),
        el("button", "gl-btn sm vmh-choice", [
          el("span", null, "VMs from history "),
          el("span", "vmh-cnt num", String(totalVms))
        ], {
          type: "button", "aria-pressed": state.view === "vms" ? "true" : "false", "data-vmh-view": "vms"
        })
      ], {role: "group", "aria-label": "VMware view"});

      var daysSwitch = el("div", "vmh-choices", LIST_DAYS.map(function (d) {
        return el("button", "gl-btn xs vmh-choice", d + " d", {
          type: "button", "aria-pressed": state.days === d ? "true" : "false", "data-vmh-days": String(d)
        });
      }), {role: "group", "aria-label": "History window"});

      if (state.view !== "vms") {
        var topItems;
        if (errMsg || (doc && doc.code)) {
          topItems = [el("span", "vmh-err-inline", (doc && doc.error) || errMsg)];
        } else if (doc && doc.configured === false) {
          topItems = [el("span", "vmh-muted", "From history: no metrics database configured")];
        } else if (doc && (doc.empty_reason === "no_table" || doc.empty_reason === "no_data")) {
          topItems = [el("span", "vmh-muted", "From history: no VM history collected yet")];
        } else if (!doc) {
          topItems = [el("span", "vmh-muted", "From history (" + state.days + " d): reading\u2026")];
        } else {
          topItems = [el("span", "vmh-muted", "From history (" + state.days + " d):")];
          LENSES.forEach(function (l, i) {
            if (i) topItems.push(el("span", "vmh-sep", "\u00b7", {"aria-hidden": "true"}));
            topItems.push(el("button", "vmh-sumlink", (cnts[l.key] || 0) + " " + l.top, {
              type: "button", "data-vmh-jump-lens": l.key, title: l.help
            }));
          });
        }
        return el("div", "vmh-top", [
          viewSwitch,
          el("div", "vmh-top-sum", topItems),
          el("span", "vmh-update-line vmh-muted", updateLineText(doc)),
          daysSwitch,
          refreshBtn("data-vmh-refresh")
        ], {"data-vn-key": "vmh:top:" + site + ":" + state.view + ":" + state.days + ":" + state.range + ":" + state.measure + ":" + totalVms + ":" + ((doc && doc.meta && doc.meta.newest_day) || "") + ":" + (errMsg ? "err" : (doc ? (doc.empty_reason || "ok") : "wait"))});
      }

      var tools = el("div", "vmh-vtools", [
        el("div", "vmh-vrow", [
          viewSwitch,
          el("button", "gl-btn sm ghost", "\u2039 Back to hosts", {type: "button", "data-vmh-view": "hosts"}),
          daysSwitch,
          refreshBtn("data-vmh-refresh"),
          el("input", "gl-input vmh-search", null, {
            type: "search", value: state.query,
            placeholder: "Filter VM, host, or service\u2026",
            "aria-label": "Filter VMs",
            "data-vmh-search": "1",
            "data-vn-key": "vmh:search"
          }),
          el("a", "gl-link vmh-rs-link", "Right-sizing tab \u203a", {href: "#rightsize"})
        ]),
        el("div", "vmh-chips", [
          el("button", "vp-chip vmh-chip" + (state.lens === "all" ? " on" : ""), [
            el("span", null, "All VMs"),
            el("span", "vmh-cnt num", String(totalVms))
          ], {type: "button", "aria-pressed": state.lens === "all" ? "true" : "false", "data-vmh-lens": "all"})
        ].concat(LENSES.map(function (l) {
          var on = state.lens === l.key;
          return el("button", "vp-chip vmh-chip" + (on ? " on" : ""), [
            el("span", null, l.short),
            el("span", "vmh-cnt num", String(cnts[l.key] || 0))
          ], {type: "button", "aria-pressed": on ? "true" : "false", "data-vmh-lens": l.key, title: l.help});
        })))
      ], {"data-vn-key": "vmh:vtools:" + site + ":" + state.days + ":" + state.lens + ":" + state.measure + ":" + state.range + ":" + totalVms});

      var bodyNode = honestBox(doc, errMsg) || buildListTable(doc);
      return el("section", "vmh-vsec", [
        tools,
        doc ? sourceFooter("list", doc) : el("div", "vmh-src-line vmh-muted", "History updates once a night"),
        bodyNode
      ], {
        "data-vn-key": "vmh:vsec:" + site + ":" + state.view + ":" + state.days + ":" + state.lens + ":" + state.measure + ":" + state.range + ":" + state.sortCol + ":" + state.sortDir + ":" + state.tab + ":" + (errMsg ? "err" : (doc ? (doc.empty_reason || "ok") : "wait"))
      });
    }

    function vmFacts(id) {
      var d = exactVmData(id, state.range, currentSite());
      return d && d.vm ? d.vm : null;
    }

    function onRefresh(manual) {
      // Never auto-refresh history; only run on explicit manual Refresh.
      if (!manual) return;
      if (api.ST && api.ST.tab === "vmware") fetchList(state.days, currentSite(), true);
      if (api.sheetOpen() && api.ST && api.ST.sheetRoute && api.ST.sheetRoute.kind === "vm" && state.id) {
        fetchVm(state.id, state.range, true);
      }
    }

    function setVmViewClass(active) {
      if (document.body) document.body.classList.toggle("vmh-vmview", !!active && state.view === "vms");
    }

    /* ---------- synchronized hover crosshairs (stored daily values only) ---------- */
    function locateTime(svgTarget, clientX) {
      if (!activePlot) return null;
      var rect = svgTarget.getBoundingClientRect();
      if (!rect.width) return null;
      var vx = (clientX - rect.left) / rect.width * activePlot.W;
      var frac = clamp((vx - activePlot.L) / activePlot.PW, 0, 1);
      return activePlot.from + frac * (activePlot.to - activePlot.from);
    }
    function updateHover(t) {
      if (!activePlot || t === null) return;
      cursorT = t;
      var frac = clamp((t - activePlot.from) / Math.max(1, activePlot.to - activePlot.from), 0, 1);
      var svgs = document.querySelectorAll("svg[data-vmh-sync]");
      for (var i = 0; i < svgs.length; i++) {
        var s = svgs[i];
        var sl = Number(s.getAttribute("data-vmh-l")) || activePlot.L;
        var spw = Number(s.getAttribute("data-vmh-pw")) || activePlot.PW;
        var xp = sl + frac * spw;
        var xh = s.querySelector(".vmh-xhair");
        if (xh) { xh.setAttribute("x1", xp.toFixed(1)); xh.setAttribute("x2", xp.toFixed(1)); xh.setAttribute("visibility", "visible"); }
        var dot = s.querySelector(".vmh-xdot");
        if (dot) {
          var fMetric = activePlot.focusMetric;
          var valIdx = isTakenMetric(fMetric) ? 2 : 1;
          var fPts = activePlot.pts[fMetric] || [];
          var pt = nearestPt(fPts, t);
          if (pt && pt[valIdx] !== null && pt[valIdx] !== undefined) {
            var st = Number(s.getAttribute("data-vmh-t")) || 14;
            var sph = Number(s.getAttribute("data-vmh-ph")) || 158;
            var ym = Number(s.getAttribute("data-vmh-ymax")) || 100;
            var px = sl + clamp((pt[0] - activePlot.from) / Math.max(1, activePlot.to - activePlot.from), 0, 1) * spw;
            var py = st + sph - clamp(pt[valIdx] / ym, 0, 1) * sph;
            dot.setAttribute("cx", px.toFixed(1));
            dot.setAttribute("cy", py.toFixed(1));
            dot.setAttribute("visibility", "visible");
          } else {
            dot.setAttribute("visibility", "hidden");
          }
        }
      }
      var ro = document.querySelector("[data-vmh-readout]");
      if (ro) {
        var pCpu = nearestPt(activePlot.pts.cpu, t);
        var pMem = nearestPt(activePlot.pts.mem, t);
        var pRdy = nearestPt(activePlot.pts.ready, t);
        var pBal = nearestPt(activePlot.pts.balloon, t);
        var pSwp = nearestPt(activePlot.pts.swapped, t);
        var balMax = pBal ? pBal[2] : null;
        var swpMax = pSwp ? pSwp[2] : null;
        var lblT = F.day(pCpu ? pCpu[0] : t);
        var takenStr = (balMax === null || balMax === undefined) ? "\u2014" : F.num(balMax, "MB") + (swpMax ? " + " + F.num(swpMax, "MB") + " swp" : "");
        ro.textContent = lblT +
          " \u00b7 CPU p95 " + valText("cpu", pCpu && pCpu[1]) +
          " \u00b7 Mem p95 " + valText("mem", pMem && pMem[1]) +
          " \u00b7 Ready p95 " + valText("ready", pRdy && pRdy[1]) +
          " \u00b7 Taken max " + takenStr;
      }
    }
    function hideHover() {
      cursorT = null;
      var svgs = document.querySelectorAll("svg[data-vmh-sync]");
      for (var i = 0; i < svgs.length; i++) {
        var xh = svgs[i].querySelector(".vmh-xhair");
        var dot = svgs[i].querySelector(".vmh-xdot");
        if (xh) xh.setAttribute("visibility", "hidden");
        if (dot) dot.setAttribute("visibility", "hidden");
      }
      var ro = document.querySelector("[data-vmh-readout]");
      if (ro) ro.textContent = ro.getAttribute("data-vmh-default") || "";
    }

    /* ---------- ONE delegated set of listeners ---------- */
    function bindEvents() {
      if (bound) return;
      bound = true;
      document.addEventListener("click", function (ev) {
        var t = ev.target;
        if (!t || !t.closest) return;
        if (t.closest("[data-vmh-refresh]")) {
          fetchList(state.days, currentSite(), true);
          return;
        }
        if (t.closest("[data-vmh-sheet-refresh]")) {
          if (state.id) fetchVm(state.id, state.range, true);
          return;
        }
        var tabBtn = t.closest("[data-vmh-tab]");
        if (tabBtn) {
          state.tab = tabBtn.getAttribute("data-vmh-tab");
          cursorT = null; api.refreshOpenSheet(); return;
        }
        var goBtn = t.closest("[data-vmh-goto-time]");
        if (goBtn) { state.tab = "overtime"; setMeasure(goBtn.getAttribute("data-vmh-goto-time")); cursorT = null; api.refreshOpenSheet(); return; }
        var stripBtn = t.closest("[data-vmh-focus]");
        if (stripBtn) { setMeasure(stripBtn.getAttribute("data-vmh-focus")); cursorT = null; api.refreshOpenSheet(); return; }
        var rBtn = t.closest("[data-vmh-range]");
        if (rBtn) {
          var r = rBtn.getAttribute("data-vmh-range");
          state.range = r;
          if (r === "7d" || r === "30d") state.days = parseInt(r, 10);
          cursorT = null; api.refreshOpenSheet(); return;
        }
        var mBtn = t.closest("[data-vmh-measure]");
        if (mBtn) { setMeasure(mBtn.getAttribute("data-vmh-measure")); cursorT = null; api.refreshOpenSheet(); return; }
        var subBtn = t.closest("[data-vmh-sub]");
        if (subBtn) { state.takenSub = subBtn.getAttribute("data-vmh-sub"); cursorT = null; api.refreshOpenSheet(); return; }
        if (t.closest("[data-vmh-days-exp]")) { state.daysExpanded = !state.daysExpanded; api.refreshOpenSheet(); return; }
        var vBtn = t.closest("[data-vmh-view]");
        if (vBtn) {
          state.view = vBtn.getAttribute("data-vmh-view");
          setVmViewClass(true);
          api.renderPane("vmware"); return;
        }
        var jBtn = t.closest("[data-vmh-jump-lens]");
        if (jBtn) {
          var jl = jBtn.getAttribute("data-vmh-jump-lens");
          state.view = "vms"; state.lens = jl; state.range = state.days + "d"; state.openGroups = {};
          if (jl !== "all" && LENS_MEASURE[jl]) setMeasure(LENS_MEASURE[jl]);
          setVmViewClass(true);
          api.renderPane("vmware"); return;
        }
        var dBtn = t.closest("[data-vmh-days]");
        if (dBtn) {
          var d = Number(dBtn.getAttribute("data-vmh-days")) || 7;
          state.days = d; state.range = d + "d";
          fetchList(state.days, currentSite(), false);
          api.renderPane("vmware"); return;
        }
        var lBtn = t.closest("[data-vmh-lens]");
        if (lBtn) {
          var lk = lBtn.getAttribute("data-vmh-lens");
          state.lens = lk; state.openGroups = {};
          if (lk !== "all" && LENS_MEASURE[lk]) setMeasure(LENS_MEASURE[lk]);
          api.renderPane("vmware"); return;
        }
        var sBtn = t.closest("[data-vmh-sort]");
        if (sBtn) {
          var col = sBtn.getAttribute("data-vmh-sort");
          if (state.sortCol === col) state.sortDir = state.sortDir === "desc" ? "asc" : "desc";
          else { state.sortCol = col; state.sortDir = (col === "name" || col === "hist") ? "asc" : "desc"; }
          if (col === "cpu" || col === "mem" || col === "ready") state.measure = col;
          else if (col === "balloon") state.measure = "taken";
          api.renderPane("vmware"); return;
        }
        var gBtn = t.closest("[data-vmh-grp]");
        if (gBtn) { var gc = gBtn.getAttribute("data-vmh-grp"); state.openGroups[gc] = !state.openGroups[gc]; api.renderPane("vmware"); return; }
        var gmBtn = t.closest("[data-vmh-gmore]");
        if (gmBtn) { var gmc = gmBtn.getAttribute("data-vmh-gmore"); state.groupLimit[gmc] = (state.groupLimit[gmc] || 50) + 50; api.renderPane("vmware"); return; }
        var row = t.closest("[data-vmh-row-href]");
        if (row && !t.closest("a, button")) { api.nav(row.getAttribute("data-vmh-row-href")); }
      });

      document.addEventListener("input", function (ev) {
        if (!ev.target || !ev.target.matches || !ev.target.matches("[data-vmh-search]")) return;
        state.query = ev.target.value;
        var doc = exactListData(state.days, currentSite());
        var holder = document.querySelector("[data-vmh-results]");
        if (holder && holder.parentNode && doc) {
          holder.parentNode.replaceChild(buildListTable(doc), holder);
        }
      });

      document.addEventListener("keydown", function (ev) {
        var tab = ev.target && ev.target.closest ? ev.target.closest("[data-vmh-tab]") : null;
        if (!tab) return;
        var order = ["overview", "overtime"];
        var idx = order.indexOf(tab.getAttribute("data-vmh-tab"));
        if (idx < 0) return;
        var next = -1;
        if (ev.key === "ArrowRight") next = (idx + 1) % order.length;
        else if (ev.key === "ArrowLeft") next = (idx + order.length - 1) % order.length;
        else if (ev.key === "Home") next = 0;
        else if (ev.key === "End") next = order.length - 1;
        if (next < 0) return;
        ev.preventDefault();
        state.tab = order[next];
        cursorT = null;
        api.refreshOpenSheet();
        var activeEl = document.querySelector('[data-vmh-tab="' + state.tab + '"]');
        if (activeEl) activeEl.focus();
      });

      document.addEventListener("pointermove", function (ev) {
        if (!ev.target || !ev.target.closest) return;
        var hit = ev.target.closest("[data-vmh-hit]");
        if (hit && activePlot) {
          var svgTarget = hit.ownerSVGElement || hit.closest("svg");
          var ct = locateTime(svgTarget, ev.clientX);
          if (ct !== null) updateHover(ct);
        } else if (cursorT !== null && !ev.target.closest(".vmh-flag")) {
          hideHover();
        }
      });

      document.addEventListener("pointerout", function (ev) {
        if (!ev.target || !ev.target.closest) return;
        var hit = ev.target.closest("[data-vmh-hit]");
        if (hit && (!ev.relatedTarget || !ev.relatedTarget.closest || !ev.relatedTarget.closest("[data-vmh-hit]"))) {
          hideHover();
        }
      });

      window.addEventListener("resize", function () {
        clearTimeout(resizeTimer);
        resizeTimer = setTimeout(function () {
          if (!document.querySelector(".vmh-sheet-body")) return;
          var w = measureSheetWidth();
          if (Math.abs(w - lastPlotW) > 10) api.refreshOpenSheet();
        }, 120);
      });
    }

    return {
      vmwareTop: vmwareTop,
      vmHistory: vmHistory,
      vmFacts: vmFacts,
      onRefresh: onRefresh,
      setVmViewClass: setVmViewClass
    };
  };
})();
