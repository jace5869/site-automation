(() => {
  "use strict";
  const root = document.getElementById("snapshots");
  if (!root) return;
  const K = window.OpsKit, esc = K.esc;
  const el = id => document.getElementById("sn-" + id);
  const base = root.dataset.base;
  const remove = "netapp_snapshot_delete", estimate = "netapp_snapshot_estimate";
  const volumeKey = r => JSON.stringify([r.cluster, r.volume_uuid]);
  const key = r => JSON.stringify([r.cluster, r.volume_uuid, r.uuid, r.name]);
  const fmt = n => n.toLocaleString();
  function stamp(iso) {
    if (!iso) return "not read";
    const date = new Date(iso);
    if (!Number.isFinite(date.getTime())) return "not read";
    const zone = doc.zone || "UTC";
    return date.toLocaleString("sv-SE", {timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", hour12: false}) + " " + zone;
  }
  const unknownSize = "not read (ONTAP 9.9+)";
  let doc = {rows: [], reads: [], allowed: [], min_age_days: 30, max_picks: 50};
  let exact = null, busy = false, usable = false, bulk = [], shareLines = [];
  const picked = new Set(), confirmedDeletes = new Map();
  const clusterNames = new Map();
  const clusterLabel = address => clusterNames.get(address) || address;
  const selected = () => doc.rows.filter(r => picked.has(key(r)));
  const can = action => usable && doc.allowed.includes(action);
  const selectable = r => r.eligible && Number.isFinite(r.age_days) && r.age_days >= Math.max(30, doc.min_age_days)
    && !r.protected_reason && !r.deleted_job && (can(remove) || can(estimate));

  function byVolume(rows) {
    const groups = new Map();
    for (const r of rows) {
      const k = volumeKey(r);
      if (!groups.has(k)) groups.set(k, []);
      groups.get(k).push(r);
    }
    return [...groups.values()];
  }

  function total(rows) {
    if (rows.some(r => r.size_bytes == null)) return unknownSize;
    const bytes = rows.reduce((v, r) => v + r.size_bytes, 0);
    return (byVolume(rows).some(g => g.length > 1) ? "at least " : "") + K.fmt.bytes(bytes);
  }

  function overview() {
    const rows = doc.rows, old = rows.filter(r => r.age_days >= 30);
    const readCount = doc.reads.filter(r => !r.error).length;
    const safeOld = old.filter(r => r.eligible && !r.deleted_job);
    const metrics = [
      {label: "Snapshots total", value: fmt(rows.length), sub: fmt(byVolume(rows).length) + " volumes", tone: "blue"},
      {label: "30 days or older", value: fmt(old.length), sub: fmt(safeOld.length) + " eligible · " + total(safeOld), tone: "amber"},
      {label: "Protected", value: fmt(rows.filter(r => r.protected_reason).length), sub: "Ownership or retention", tone: "violet"},
      {label: "Clusters read", value: readCount + " / " + doc.reads.length,
        sub: fmt(doc.reads.length - readCount) + " unavailable", tone: "teal"}
    ];
    K.tiles(el("tiles"), metrics.map((m, i) => ({...m, key: String(i), static: true})));
    const bounds = [7, 29, 90, 365, Infinity], labels = ["0–7 d", "8–29 d", "30–90 d", "91–365 d", ">365 d"];
    const counts = bounds.map((end, i) => rows.filter(r => r.age_days != null && r.age_days <= end &&
      (!i || r.age_days > bounds[i-1])).length);
    const max = Math.max(1, ...counts);
    const bars = counts.map((n, i) => {
      const x = 25 + i * 87, h = 68 * n / max;
      return '<g><title>' + labels[i] + ' · ' + fmt(n) + '</title><rect class="' + (i < 2 ? "young" : "old") +
        '" x="' + x + '" y="' + (98-h) + '" width="54" height="' + h + '" rx="3"/><text class="count" x="' +
        (x+27) + '" y="' + (92-h) + '">' + fmt(n) + '</text><text class="axis" x="' + (x+27) + '" y="116">' + labels[i] + '</text></g>';
    });
    el("chart").innerHTML = '<svg role="img" aria-label="Snapshot counts by age in days. ' +
      labels.map((l,i) => l + ' ' + fmt(counts[i])).join(", ") +
      '" viewBox="0 0 450 124" text-anchor="middle"><path class="gridline" d="M12 55h426 M12 98h426"/>' +
      '<path class="limit" d="M181 18v82"/><text class="axis" x="181" y="13">30-day limit</text>' + bars.join("") + '</svg>';
    const lastRead = (Date.now() - Date.parse(doc.read_at)) / 1000;
    const ago = Number.isFinite(lastRead) ? " · " + K.fmt.ago(Math.max(0,lastRead)) : "";
    el("reads").innerHTML = doc.reads.map(r => '<div class="sn-read"><strong>' + esc(clusterLabel(r.address || r.cluster)) +
      '</strong>' + K.chip(r.error ? "warning" : "ok", r.error ? "Not read" : fmt(r.count ?? 0) + " read" + ago) +
      (r.error ? '<small>' + esc(r.error) + '</small>' : '') + '</div>').join("") || "No cluster reads.";
    shareLines = metrics.map(m => m.label + " · " + m.value).concat("Inventory read · " + stamp(doc.read_at));
  }

  function shareSummary(rows) {
    const share = window.SAPortalCopy;
    const lines = rows.length ? shareLines.concat(rows.length + " selected · " + (exact ? K.fmt.bytes(exact.reclaimable_bytes) : total(rows))) : shareLines;
    if (share) el("share").replaceChildren(share.summaryButton("Operations", "NetApp snapshots",
      lines, share.shareUrl(location.pathname)));
  }

  function filterOptions(id, values, label, name = v => v) {
    const field = el(id);
    K.select(field, [...new Set(values.filter(Boolean))].sort().map(v => ({value:v,label:name(v)})), field.value || "all", label);
  }

  function inventory() {
    const query = el("volume").value.trim().toLowerCase();
    const rows = doc.rows.filter(r => (el("cluster").value === "all" || r.cluster === el("cluster").value) &&
      (el("svm").value === "all" || r.svm === el("svm").value) && (r.volume || "").toLowerCase().includes(query) &&
      (!el("old").checked || r.age_days >= 30));
    const remaining = Math.max(0, doc.max_picks - picked.size);
    bulk = rows.filter(r => selectable(r) && !picked.has(key(r))).slice(0, remaining);
    el("all").hidden = !bulk.length;
    el("all").disabled = busy;
    el("all").textContent = "Select " + fmt(bulk.length) + " eligible";
    el("count").textContent = fmt(rows.length) + " snapshots";
    if (!rows.length) {
      const read = doc.reads.find(r => (r.address || r.cluster) === el("cluster").value);
      el("register").innerHTML = '<p class="sn-empty">' + esc(read?.error || doc.message || "No snapshots match these filters.") + '</p>';
      return;
    }
    let divided = false;
    const body = rows.map(r => {
      const isYoung = r.age_days != null && r.age_days < doc.min_age_days;
      let divider = "";
      if (isYoung && !divided) {
        divided = true;
        divider = '<tr><td class="sn-divider" colspan="6">Under ' + doc.min_age_days + ' days · kept</td></tr>';
      }
      const k = key(r), isPicked = picked.has(k);
      const chips = [];
      if (r.deleted_job) chips.push(K.chip("info", "deleted - job " + r.deleted_job));
      if (r.protected_reason) chips.push(K.chip("warning", r.protected_reason));
      if (r.age_days == null) chips.push(K.chip("unknown", "Creation time not read"));
      else if (r.age_days < doc.min_age_days) chips.push(K.chip("unknown", "Kept · under " + doc.min_age_days + " days"));
      const disabled = busy || (!isPicked && picked.size >= doc.max_picks);
      const check = selectable(r) ? '<input type="checkbox" data-pick="' + esc(k) + '" aria-label="' +
        esc("Select " + r.cluster + " " + r.volume + " " + r.name) + '"' + (isPicked ? " checked" : "") +
        (disabled ? " disabled" : "") + '>' : "";
      return divider + '<tr' + (isPicked ? ' class="sn-picked"' : '') + '><td>' + check + '</td><td>' + esc(clusterLabel(r.cluster)) +
        '</td><td><strong>' + esc(r.volume) + '</strong><small>' + esc(r.svm) + '</small></td><td><span class="sn-name">' +
        esc(r.name) + '</span>' + chips.join(" ") + '</td><td>' + (r.size_bytes == null ? unknownSize : K.fmt.bytes(r.size_bytes)) +
        '</td><td><strong>' + (r.age_days == null ? "Unknown age" : fmt(r.age_days) + " d") + '</strong><small>' +
        esc(stamp(r.created)) + '</small></td></tr>';
    }).join("");
    el("register").innerHTML = '<table class="ok-t" aria-label="Snapshot inventory"><colgroup><col class="sn-check">' +
      '<col class="sn-cluster"><col class="sn-volume"><col><col class="sn-size"><col class="sn-age"></colgroup>' +
      '<thead><tr><th aria-label="Selection"></th><th>Cluster</th><th>Volume / SVM</th><th>Snapshot</th><th>Size</th>' +
      '<th>Age / created</th></tr></thead><tbody>' + body + '</tbody></table>';
  }

  function actionButton(id, label) {
    return '<button type="button" class="ok-btn' + (id === remove ? " sn-delete" : "") + '" data-action="' +
      id + '"' + (busy ? " disabled" : "") + '>' + esc(label) + '</button>';
  }
  function plan() {
    const rows = selected();
    shareSummary(rows);
    if (!rows.length) {
      el("selection").innerHTML = '<p>' + (can(remove) || can(estimate) ?
        'Select eligible snapshots to see their total.' : 'No snapshot actions available.') + '</p>';
      return;
    }
    const groups = byVolume(rows);
    const list = groups.map(group => '<div class="sn-group"><strong>' + esc(clusterLabel(group[0].cluster) + " / " + group[0].volume) +
      '</strong><ul>' + group.map(r => '<li>' + esc(r.name) + '</li>').join("") + '</ul><small>' +
      esc(total(group)) + '</small></div>').join("");
    const buttons = [];
    if (can(estimate) && groups.some(g => g.length > 1)) buttons.push(actionButton(estimate, "Exact total"));
    if (can(remove)) buttons.push(actionButton(remove, "Delete selected"));
    buttons.push(actionButton("clear", "Clear"));
    el("selection").innerHTML = '<p>' + rows.length + ' of ' + doc.max_picks + ' selected</p><div class="sn-list">' + list +
      '</div><strong class="sn-total">' + esc(exact ? K.fmt.bytes(exact.reclaimable_bytes) : total(rows)) + '</strong>' +
      (exact ? '<small>Exact total · ' + esc(stamp(exact.time)) + '</small>' : '') +
      '<div class="sn-buttons">' + buttons.join("") + '</div>';
  }
  const draw = () => { inventory(); plan(); };
  function resetResult() {
    exact = null;
    el("job").textContent = "";
    el("results").replaceChildren();
  }

  async function load() {
    try {
      const res = await fetch(base + "api/ops/snapshots", {cache:"no-store"});
      const next = await res.json();
      if (!res.ok) throw Error(next.error || "SA-SNAP-01: Inventory unavailable");
      if (next.run_id !== doc.run_id) {
        confirmedDeletes.clear();
        picked.clear();
        exact = null;
      }
      doc = next;
      for (const row of doc.rows) {
        const job = confirmedDeletes.get(key(row));
        if (job) { row.eligible = false; row.deleted_job = job; }
      }
      usable = true;
      const available = new Set(doc.rows.filter(selectable).map(key));
      for (const k of picked) if (!available.has(k)) { picked.delete(k); exact = null; }
      clusterNames.clear();
      for (const read of doc.reads) {
        const address = read.address || read.cluster;
        clusterNames.set(address, read.cluster && read.cluster !== address ? read.cluster + " (" + address + ")" : address);
      }
      filterOptions("cluster", [...doc.rows.map(r => r.cluster), ...clusterNames.keys()], "All clusters", clusterLabel);
      filterOptions("svm", doc.rows.map(r => r.svm), "All SVMs");
      el("read-at").textContent = doc.message || "Inventory read · " + stamp(doc.read_at);
      overview();
    } catch (e) {
      usable = false;
      picked.clear();
      exact = null;
      el("read-at").textContent = e.message;
    }
    draw();
  }

  async function poll(job, action, runId) {
    while (true) {
      const res = await fetch(base + "api/jobs/" + job, {cache:"no-store"});
      if (res.status !== 429) {
        const view = await res.json();
        if (!res.ok) throw Error(view.error || "Job unavailable");
        el("job").textContent = "Job " + job + " · " + view.status;
        if (["successful","failed","error","canceled"].includes(view.status)) {
          const result = view.artifacts?.snapshot_result;
          if (action === remove) {
            if (doc.run_id === runId) {
              for (const row of result?.rows || []) {
                if (row.status === "deleted") confirmedDeletes.set(key(row), job);
              }
            }
            await load();
          }
          if (!result) throw Error("Job " + job + " · " + view.status + " · no snapshot result");
          if (action === estimate && doc.run_id === runId && view.status === "successful" &&
              result.reclaimable_bytes != null) exact = result;
          if (result.error) el("job").textContent += " · " + result.error;
          if (action === remove) {
            const rows = result.rows || [];
            const summary = ["deleted","skipped","failed","planned"].map(status =>
              rows.filter(r => r.status === status).length + " " + status).join(" · ");
            const detail = rows.map(r => '<li>' + esc([r.cluster, r.name, r.status, r.reason].filter(Boolean).join(" · ")) + '</li>');
            el("results").innerHTML = '<details><summary>' + esc(summary) + '</summary><ul>' + detail.join("") +
              '</ul></details><p>Space freed · ' + (result.freed_bytes == null ? "not read" : K.fmt.bytes(result.freed_bytes)) + '</p>';
          }
          return;
        }
      }
      await new Promise(resolve => setTimeout(resolve, res.status === 429 ? 10000 : 4500));
    }
  }

  async function launch(action) {
    const rows = selected();
    if (busy || !can(action) || !rows.length || rows.length > doc.max_picks || !rows.every(selectable)) return;
    const picks = rows.map(({cluster,volume_uuid,uuid,name}) => ({cluster,volume_uuid,uuid,name}));
    const question = "Delete " + rows.length + " selected snapshot" + (rows.length === 1 ? "" : "s") +
      "?\nThe job checks the " + doc.min_age_days + "-day retention and current ownership on ONTAP.\n" +
      rows.map(r => r.cluster + " / " + r.volume + " / " + r.name + " · " +
        (r.size_bytes == null ? unknownSize : K.fmt.bytes(r.size_bytes)) + " · " + r.age_days + " d").join("\n");
    if (action === remove && !window.confirm(question)) return;
    const runId = doc.run_id;
    busy = true;
    resetResult();
    draw();
    el("job").textContent = "Submitting job…";
    const submit = async confirmation => {
      const res = await fetch(base + "api/actions/" + action, {method:"POST",
        headers:{"Content-Type":"application/json","X-Portal-Token":document.querySelector('meta[name="portal-token"]').content},
        body:JSON.stringify({vars:{netapp_snapshot_picks:picks},confirmation})});
      return res.json();
    };
    try {
      let response = await submit();
      if (response.confirmation) {
        if (!window.confirm(response.error)) { el("job").textContent = "Canceled."; return; }
        response = await submit(response.confirmation);
      }
      if (!Number.isInteger(Number(response.job_id)) || Number(response.job_id) <= 0) throw Error(response.error || "Launch failed");
      await poll(Number(response.job_id), action, runId);
    } catch (e) {
      el("job").textContent += " · " + e.message;
    } finally {
      busy = false;
      draw();
    }
  }

  el("register").addEventListener("change", e => {
    const input = e.target;
    if (input.dataset.pick === undefined || busy) return;
    if (input.checked && picked.size < doc.max_picks) picked.add(input.dataset.pick);
    else picked.delete(input.dataset.pick);
    resetResult();
    draw();
    [...el("register").querySelectorAll("[data-pick]")].find(b => b.dataset.pick === input.dataset.pick)?.focus({preventScroll:true});
  });
  el("all").addEventListener("click", () => {
    if (busy) return;
    for (const row of bulk) picked.add(key(row));
    resetResult();
    draw();
  });
  el("selection").addEventListener("click", e => {
    const button = e.target.closest("[data-action]");
    if (!button || busy) return;
    if (button.dataset.action === "clear") { picked.clear(); resetResult(); draw(); }
    else launch(button.dataset.action);
  });
  for (const filter of ["cluster","svm","old"]) el(filter).addEventListener("change", inventory);
  el("volume").addEventListener("input", inventory);
  async function refresh() {
    if (!busy && !document.hidden) await load();
    setTimeout(refresh, 60000);
  }
  load().then(() => setTimeout(refresh, 60000));
})();
