/* 1.144.0: Operations ESXi / VMware view (hosts -> datastores -> VMs + Backed by + Expand...).
   Strict CSP: DOM APIs only (no innerHTML, no eval, no inline style attributes). */
(() => {
  const root = document.getElementById("esxi");
  if (!root) return;
  const SRC = root.getAttribute("data-src") || "/portal/api/operations/esxi";
  const BASE = root.getAttribute("data-ops-base") || "/portal/";
  const HAS_NA = root.getAttribute("data-ops-netapp") === "1";
  const HAS_AD = root.getAttribute("data-ops-ad") === "1";
  const WORD = {critical: "Critical", warning: "Warning", ok: "OK", unknown: "Not read"};
  const GLYPH = {critical: "×", warning: "!", ok: "✓", unknown: "?"};
  const QS = new URLSearchParams(location.search);
  const FOCUS_DS = (QS.get("ds") || "").trim();

  let LAST = null;
  let QUERY = "";
  let FILTER = "all";
  const OPEN_HOSTS = new Set();
  const OPEN_DS = new Set();
  const SEL = new Set();

  function el(tag, cls, kids, attrs) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (attrs) {
      for (const k of Object.keys(attrs)) {
        if (attrs[k] != null) n.setAttribute(k, String(attrs[k]));
      }
    }
    const arr = Array.isArray(kids) ? kids : (kids == null ? [] : [kids]);
    for (const x of arr) {
      if (x == null || x === false) continue;
      n.appendChild(typeof x === "string" ? document.createTextNode(x) : x);
    }
    return n;
  }

  function chip(sev, label) {
    const s = WORD[sev] ? sev : "unknown";
    const map = {critical: "s-critical", warning: "s-warning", ok: "s-ok", unknown: "s-unknown"};
    return el("span", "chip " + map[s], [el("span", "ic-g", GLYPH[s], {"aria-hidden": "true"}), label || WORD[s]]);
  }

  function buildOpsBar(data) {
    const tabs = el("div", "ops-subtabs");
    if (HAS_NA) tabs.appendChild(el("a", "ops-subtab", "NetApp", {href: BASE + "netapp", "data-ops-view": "netapp"}));
    tabs.appendChild(el("a", "ops-subtab on", "ESXi / VMware", {href: BASE + "esxi", "aria-current": "page", "data-ops-view": "esxi"}));
    if (HAS_AD) tabs.appendChild(el("a", "ops-subtab", "Active Directory", {href: BASE + "ad", "data-ops-view": "ad"}));

    const feeds = data.feeds || [];
    const anyBad = !feeds.length || feeds.some((f) => f.fresh !== "ok" || f.state !== "ok");
    const freshText = !feeds.length ? "vCenter not read" : anyBad ? "Feeds stale / incomplete" : "Live · " + (feeds[0].age_text || "current");
    const freshCls = anyBad ? "ops-fresh stale" : "ops-fresh ok";
    const meta = el("div", "ops-meta", [
      el("span", freshCls, freshText),
      data.enclave ? el("span", "ops-grey", data.enclave) : null
    ]);
    return el("div", "ops-bar", [tabs, meta]);
  }

  async function openExpand(a, ctxTitle) {
    const dlg = document.getElementById("dlg");
    if (!dlg || !dlg.showModal) { location.assign(a.href); return; }
    try {
      const r = await fetch(a.href + "&embed=1", {credentials: "same-origin"});
      if (!r.ok) throw new Error("HTTP " + r.status);
      const html = await r.text();
      const doc = new DOMParser().parseFromString(html, "text/html");
      const f = doc.getElementById("f") || doc.querySelector("form");
      const h1 = doc.querySelector("h1");
      if (!f) throw new Error("confirm form missing");
      dlg.replaceChildren(
        el("div", "dlg-h", [
          el("h2", "", (h1 && h1.textContent) || "NetApp - expand a volume", {id: "dlg-t"}),
          el("button", "dlg-x", "×", {type: "button", "data-close": "1", "aria-label": "Close"})
        ]),
        f
      );
      if (ctxTitle) {
        const btns = f.querySelector(".btns");
        if (btns) btns.before(el("p", "muted-line", "Datastore backing target: " + ctxTitle));
      }
      dlg.showModal();
    } catch (e) {
      location.assign(a.href);
    }
  }

  function hostToServer(h) {
    const sev = WORD[h.sev] ? h.sev : "unknown";
    const findings = (h.alarms || []).map((a) => ({
      sev: a.sev || sev,
      title: a.title || h.worst,
      evidence: a.since || "",
      whatToDo: a.what_to_do || ""
    }));
    if (!findings.length && h.not_read_reason) {
      findings.push({sev: "unknown", title: h.not_read_reason, evidence: h.checked_utc || "", whatToDo: "Verify vCenter credentials and collector health."});
    }
    return {
      host: h.name, ip: h.ip || "", sev, statusLabel: WORD[sev],
      worst: h.worst || WORD[sev], summary: h.worst || WORD[sev],
      findings, totalFindings: findings.length, cappedCount: 0
    };
  }

  function copyCtx(data) {
    const f0 = (data.feeds || [])[0];
    return {site: data.enclave || "", report: "ESXi / VMware operations", itemWord: "host", dateTime: (f0 && f0.age_text) || "", url: location.href};
  }

  function renderVmTable(vms) {
    if (!vms || !vms.length) return el("p", "muted", "No VMs recorded on this datastore.");
    const rows = vms.map((vm) => el("tr", "", [
      el("td", "mono", vm.name || "-"),
      el("td", "", chip(vm.sev || "unknown", WORD[vm.sev] || WORD.unknown)),
      el("td", "mono", vm.state || "-"),
      el("td", "", vm.ha || "-"),
      el("td", "mono", vm.sizing || "-")
    ]));
    return el("table", "ex-subtbl", [
      el("thead", "", el("tr", "", [el("th", "", "VM"), el("th", "", "Health"), el("th", "", "Power / Conn"), el("th", "", "HA"), el("th", "", "CPU / Mem")])),
      el("tbody", "", rows)
    ]);
  }

  function renderDsTable(host, data) {
    const dss = host.datastores || [];
    if (!dss.length) {
      return el("p", "muted", host.not_read_reason || "No datastores attached to this host.");
    }
    const tbody = el("tbody");
    for (const ds of dss) {
      const dsKey = host.id + "::" + ds.name;
      const isFocus = FOCUS_DS && ds.name.toLowerCase() === FOCUS_DS.toLowerCase();
      if (isFocus && !OPEN_DS.has(dsKey)) OPEN_DS.add(dsKey);
      const openVm = OPEN_DS.has(dsKey);
      const bk = ds.backed_by || {};
      const ex = ds.expand || {};

      const bkNode = bk.matched
        ? el("div", "ex-back", [
            el("a", "ops-link-badge", [el("span", "ops-proto", bk.protocol || ds.protocol || "NFS"), (bk.svm || "") + " / " + (bk.volume || "") + (bk.lun ? " / " + bk.lun : "")], {href: BASE + "netapp"}),
            el("span", "ex-back-sub", [bk.cluster || "", bk.aggr ? " · aggr " + bk.aggr : "", bk.lif ? " · LIF " + bk.lif : ""].filter(Boolean).join(""))
          ])
        : el("div", "ops-unmatched", [
            el("span", "ops-grey", "not matched"),
            el("span", "ops-unmatched-why", bk.reason || "No matching ONTAP volume or LUN")
          ]);

      let expCell;
      if (ex.enabled && ex.href) {
        expCell = el("a", "btn pri nap-x sm", "Expand\u2026", {href: ex.href, "data-expand-ds": ds.name});
      } else {
        const db = el("button", "btn nap-x sm", "Expand\u2026", {type: "button", disabled: "disabled", title: ex.why || "Unavailable"});
        expCell = el("div", "", [db, ex.why ? el("span", "notoff", ex.why) : null]);
      }

      const vmBtn = el("button", "ops-disc", [
        el("span", "ops-arr", openVm ? "\u25be" : "\u25b8", {"aria-hidden": "true"}),
        String(ds.vm_count != null ? ds.vm_count : (ds.vms || []).length) + " VMs"
      ], {type: "button", "aria-expanded": openVm ? "true" : "false", "data-toggle-ds": dsKey});

      const pctText = ds.pct != null ? String(ds.pct) + " %" : "Not read";
      const trCls = (ds.sev === "critical" ? "r-critical " : ds.sev === "warning" ? "r-warning " : "") + (isFocus ? "ex-hl" : "");
      tbody.appendChild(el("tr", trCls, [
        el("td", "", chip(ds.sev || "unknown", ds.accessible === false ? "Inaccessible" : undefined)),
        el("td", "", [el("b", "mono", ds.name), el("span", "sub2", [ds.type || "unknown", ds.mount_or_extent].filter(Boolean).join(" · "))]),
        el("td", "num", [pctText, ds.free ? el("span", "sub2", String(ds.free) + " free") : null]),
        el("td", "", bkNode),
        el("td", "nw", vmBtn),
        el("td", "", expCell)
      ]));
      if (openVm) {
        tbody.appendChild(el("tr", "ex-vm-row", el("td", "", renderVmTable(ds.vms || []), {colSpan: "6"})));
      }
    }
    return el("div", "ex-subtbl-wrap", el("table", "ex-subtbl", [
      el("thead", "", el("tr", "", [
        el("th", "", "State"), el("th", "", "Datastore"), el("th", "num", "Used"),
        el("th", "", "Backed by (SVM / volume / LUN)"), el("th", "", "VMs"), el("th", "", "Expand")
      ])),
      tbody
    ]));
  }

  function render() {
    if (!LAST) return;
    const data = LAST;
    const hosts = data.hosts || [];
    const pc = window.SAPortalCopy && typeof window.SAPortalCopy.createSplitControl === "function" ? window.SAPortalCopy : null;
    const c = data.summary || {};
    const q = QUERY.trim().toLowerCase();

    const filtered = hosts.filter((h) => {
      if (FILTER !== "all" && h.sev !== FILTER) return false;
      if (!q) return true;
      const hay = [h.name, h.cluster, h.site, h.ip, h.worst].concat((h.datastores || []).flatMap((d) => {
        const bk = d.backed_by || {};
        return [d.name, d.type, bk.svm, bk.volume, bk.lun].concat((d.vms || []).map((v) => v.name));
      })).join(" ").toLowerCase();
      return hay.includes(q);
    });

    if (FOCUS_DS) {
      for (const h of hosts) {
        if ((h.datastores || []).some((d) => d.name.toLowerCase() === FOCUS_DS.toLowerCase())) OPEN_HOSTS.add(h.id);
      }
    }

    const out = [buildOpsBar(data)];

    if (data.errors && data.errors.length) {
      for (const er of data.errors) {
        const code = er.code || "SA-OPS-01";
        const doc = er.doc || ("docs/SITE_PORTAL.md#" + code.toLowerCase());
        out.push(el("div", "ops-err", [
          el("p", "ops-err-code", code + " · " + (er.title || "Telemetry issue")),
          el("p", "ops-err-cause", "Cause: " + (er.cause || "Data could not be read.") + " See " + doc)
        ]));
      }
    }

    const tiles = el("div", "tiles ex-tiles", [
      el("div", "tile", [el("div", "k", "ESXi hosts"), el("div", "v", String(c.hosts_total || 0)), el("div", "n", c.hosts_total ? (c.hosts_crit || 0) + " critical" : "Waiting for vCenter")]),
      el("div", "tile", [el("div", "k", "Datastores matched"), el("div", "v", String(c.ds_matched || 0)), el("div", "n", "NFS LIF+export or VMFS NAA")]),
      el("div", "tile", [el("div", "k", "Not matched"), el("div", "v", String(c.ds_unmatched || 0)), el("div", "n", "Grey reason shown")]),
      el("div", "tile", [el("div", "k", "Expandable"), el("div", "v", String(c.ds_expandable || 0)), el("div", "n", c.ds_total ? c.ds_total + " total datastores" : "")])
    ]);
    out.push(tiles);

    const copyBar = pc ? pc.createFeedbackBar() : null;
    const selCount = el("span", "srv-sel-count" + (SEL.size ? " has-sel" : ""), SEL.size + " selected");
    const clrBtn = el("button", "btn sm srv-sel-clear", "Clear", Object.assign({type: "button"}, SEL.size ? {} : {hidden: "hidden"}));
    clrBtn.addEventListener("click", () => { SEL.clear(); render(); });

    const copyAllBtn = pc ? (pc.createShareControl || pc.createSplitControl)({
      cls: "pri", scope: "all", withCount: true, count: SEL.size || filtered.length,
      title: "Share shown or selected ESXi hosts to Teams (picture card + text)",
      ariaLabel: "Share ESXi hosts to Teams",
      isEmpty: () => !(filtered.some((h) => SEL.has(h.id)) || filtered.length),
      onShare: (btn, finish) => {
        const picked = filtered.filter((h) => SEL.has(h.id));
        const list = (picked.length ? picked : filtered).map(hostToServer);
        if (!list.length) { finish(); return Promise.resolve(); }
        const cx = copyCtx(data), fmt = pc.formatAllShown(list, cx);
        const pic = pc.drawAllShownCard(list, cx);
        return pc.shareToTeams({
          plain: fmt.plain, html: fmt.html, canvas: pic.canvas, dataUrl: pic.dataUrl, width: 700,
          alt: "ESXi hosts summary card", filename: "esxi-teams-card.png",
          button: btn, focusEl: btn, bar: copyBar, onDone: finish
        });
      }
    }) : null;
    if (copyAllBtn && copyAllBtn.setSelection) copyAllBtn.setSelection(SEL.size, filtered.length, "host");

    const fBtns = [["all", "All (" + hosts.length + ")"], ["critical", "Critical"], ["warning", "Warning"], ["unknown", "Not read"], ["ok", "OK"]].map(([id, lbl]) => {
      return el("button", "ex-fbtn" + (FILTER === id ? " on" : ""), lbl, {type: "button", "data-filter": id});
    });
    const search = el("input", "ex-q", null, {type: "search", id: "esxi-q", value: QUERY, placeholder: "Host, datastore, SVM, volume, LUN or VM", "aria-label": "Filter ESXi hosts and datastores"});
    out.push(el("div", "ex-ctrl", [
      el("div", "ex-filters", fBtns),
      el("div", "ex-filters", [search, selCount, clrBtn, copyAllBtn].filter(Boolean))
    ]));
    if (copyBar) out.push(copyBar);

    const tbody = el("tbody");
    for (const h of filtered) {
      const openH = OPEN_HOSTS.has(h.id);
      const checked = SEL.has(h.id);
      const cb = pc && pc.createSelBox ? pc.createSelBox(h.name) : el("input", "srv-sel-cb", null, {type: "checkbox"});
      cb.checked = checked;
      cb.setAttribute("data-sel-host", h.id);

      const disc = el("button", "ops-disc", [
        el("span", "ops-arr", openH ? "\u25be" : "\u25b8", {"aria-hidden": "true"}),
        String((h.datastores || []).length) + " datastores"
      ], {type: "button", "aria-expanded": openH ? "true" : "false", "data-toggle-host": h.id});

      const actSplit = pc ? (pc.createShareControl || pc.createSplitControl)({
        cls: "sm", scope: "row",
        title: "Share " + h.name + " status and findings to Teams (picture card + text)",
        ariaLabel: "Share " + h.name + " to Teams",
        onShare: (btn, finish) => {
          const srv = hostToServer(h), cx = copyCtx(data);
          const fmt = pc.formatOneServer(srv, cx), pic = pc.drawOneServerCard(srv, cx);
          return pc.shareToTeams({
            plain: fmt.plain, html: fmt.html, canvas: pic.canvas, dataUrl: pic.dataUrl, width: 700,
            alt: srv.host + " status card", filename: (srv.host || "host") + ".png",
            button: btn, focusEl: btn, bar: copyBar, onDone: finish
          });
        }
      }) : null;

      const rowCls = (h.sev === "critical" ? "r-critical " : h.sev === "warning" ? "r-warning " : "") + (checked ? "srv-selected" : "");
      tbody.appendChild(el("tr", rowCls, [
        el("td", "dtab-sel", cb),
        el("td", "", chip(h.sev)),
        el("td", "", [el("b", "mono", h.name), el("span", "sub2", [h.cluster, h.site, h.ip, h.version].filter(Boolean).join(" · "))]),
        el("td", "nw mono", String(h.cpu) + " / " + String(h.mem)),
        el("td", "nw", disc),
        el("td", "", [h.worst || "-", h.not_read_reason ? el("span", "sub2", h.not_read_reason) : null]),
        el("td", "", actSplit)
      ]));

      if (openH) {
        tbody.appendChild(el("tr", "ex-sub-row", el("td", "", renderDsTable(h, data), {colSpan: "7"})));
      }
    }
    if (!filtered.length) {
      tbody.appendChild(el("tr", "", el("td", "muted", "No ESXi hosts match the current filter.", {colSpan: "7"})));
    }

    const tbl = el("table", "ex-tbl", [
      el("thead", "", el("tr", "", [
        el("th", "dtab-sel", ""), el("th", "", "State"), el("th", "", "ESXi host"),
        el("th", "", "CPU / Mem"), el("th", "", "Datastores"), el("th", "", "Summary"), el("th", "", "Share")
      ])),
      tbody
    ]);
    out.push(el("div", "tw", tbl));
    root.replaceChildren(...out);
  }

  root.addEventListener("click", (ev) => {
    const expLink = ev.target.closest && ev.target.closest("a[data-expand-ds]");
    if (expLink) { ev.preventDefault(); openExpand(expLink, expLink.getAttribute("data-expand-ds")); return; }
    const th = ev.target.closest && ev.target.closest("[data-toggle-host]");
    if (th) {
      const hid = th.getAttribute("data-toggle-host");
      if (OPEN_HOSTS.has(hid)) OPEN_HOSTS.delete(hid); else OPEN_HOSTS.add(hid);
      render(); return;
    }
    const td = ev.target.closest && ev.target.closest("[data-toggle-ds]");
    if (td) {
      const did = td.getAttribute("data-toggle-ds");
      if (OPEN_DS.has(did)) OPEN_DS.delete(did); else OPEN_DS.add(did);
      render(); return;
    }
    const fb = ev.target.closest && ev.target.closest("[data-filter]");
    if (fb) { FILTER = fb.getAttribute("data-filter"); render(); return; }
  });
  root.addEventListener("change", (ev) => {
    const cb = ev.target && ev.target.getAttribute && ev.target.getAttribute("data-sel-host");
    if (!cb) return;
    if (ev.target.checked) SEL.add(cb); else SEL.delete(cb);
    render();
  });
  root.addEventListener("input", (ev) => {
    if (ev.target.id !== "esxi-q") return;
    QUERY = ev.target.value;
    const at = ev.target.selectionStart;
    render();
    const n = document.getElementById("esxi-q");
    if (n) { n.focus(); try { n.setSelectionRange(at, at); } catch (e) {} }
  });
  document.addEventListener("click", (ev) => {
    const dlg = document.getElementById("dlg");
    if (!dlg) return;
    if (ev.target === dlg) { dlg.close(); return; }
    const c = ev.target.closest && ev.target.closest("[data-close]");
    if (c && c.closest("dialog") === dlg) { ev.preventDefault(); dlg.close(); }
  });

  async function load() {
    try {
      const r = await fetch(SRC, {credentials: "same-origin", cache: "no-store"});
      if (!r.ok) throw new Error("HTTP " + r.status);
      LAST = await r.json();
      render();
    } catch (e) {
      root.replaceChildren(
        buildOpsBar({feeds: []}),
        el("div", "ops-err", [
          el("p", "ops-err-code", "SA-OPS-01 · Could not read ESXi / VMware inventory"),
          el("p", "ops-err-cause", "Cause: " + (e && e.message ? e.message : "portal API unavailable") + " See docs/SITE_PORTAL.md#sa-ops-01")
        ])
      );
    }
  }
  load();
})();
