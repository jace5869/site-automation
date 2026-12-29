(() => {
  "use strict";
  const root = document.getElementById("snapshots");
  if (!root) return;
  const K = window.OpsKit, esc = K.esc;
  const el = id => document.getElementById("sn-" + id);
  const base = root.dataset.base;
  const query = new URLSearchParams(location.search);
  const cluster = query.get("cluster"), volume = query.get("volume");
  function resetLink(label) {
    const link = document.createElement("a");
    link.href = location.pathname;
    link.textContent = label;
    return link;
  }
  if (cluster || volume) {
    const chip = document.createElement("div");
    chip.className = "b-filterchip";
    chip.append("Filtered from VI & NetApp - ", resetLink("Clear filter"));
    root.querySelector(".sn-filters").before(chip);
    el("volume").value = volume || "";
  }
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
  let bands = [], band = null;
  const picked = new Set(), confirmedDeletes = new Map();
  const clusterNames = new Map();
  const clusterLabel = address => clusterNames.get(address) || address;
  const selected = () => doc.rows.filter(r => picked.has(key(r)));
  const can = action => usable && doc.allowed.includes(action);
  const deletable = r => r.eligible && Number.isFinite(r.age_days) && r.age_days >= Math.max(30, doc.min_age_days)
    && !r.protected_reason && !r.deleted_job;
  const selectable = r => deletable(r) && (can(remove) || can(estimate));

  function byVolume(rows) {
    const groups = new Map();
    for (const r of rows) {
      const k = volumeKey(r);
      if (!groups.has(k)) groups.set(k, []);
      groups.get(k).push(r);
    }
    return [...groups.values()];
  }

  function total(rows, sumOnly = false) {
    if (rows.some(r => r.size_bytes == null)) return unknownSize;
    const size = K.fmt.bytes(rows.reduce((v, r) => v + r.size_bytes, 0));
    if (rows.some(r => r.size_source !== "cli")) return "up to " + size + " (some sizes are maximums)";
    return (!sumOnly && byVolume(rows).some(g => g.length > 1) ? "at least " : "") + size;
  }

  function ageBands(minimum) {
    const ends = [7, minimum - 1, ...[90, 365].filter(n => n >= minimum), Infinity];
    return ends.map((end, i) => {
      const start = i ? ends[i - 1] + 1 : 0;
      const label = (end === Infinity ? ">" + (start - 1) : start + "–" + end) + " d";
      return {start, end, label};
    });
  }

  function inBand(row, index) {
    return Number.isFinite(row.age_days) && row.age_days >= bands[index].start && row.age_days <= bands[index].end;
  }

  function overview() {
    const rows = doc.rows, old = rows.filter(r => r.age_days >= doc.min_age_days);
    const readCount = doc.reads.filter(r => !r.error).length;
    const safeOld = old.filter(r => r.eligible && !r.deleted_job);
    const metrics = [
      {label: "Snapshots total", value: fmt(rows.length), sub: fmt(byVolume(rows).length) + " volumes", tone: "blue"},
      {label: doc.min_age_days + " days or older", value: fmt(old.length), sub: fmt(safeOld.length) + " eligible · " + total(safeOld), tone: "amber"},
      {label: "Protected", value: fmt(rows.filter(r => r.protected_reason).length), sub: "Ownership or retention", tone: "violet"},
      {label: "Clusters read", value: readCount + " / " + doc.reads.length,
        sub: fmt(doc.reads.length - readCount) + " unavailable", tone: "teal"}
    ];
    K.tiles(el("tiles"), metrics.map((m, i) => ({...m, key: String(i), static: true})));
    bands = ageBands(doc.min_age_days);
    const counts = bands.map((_, i) => rows.filter(r => inBand(r, i)).length);
    const max = Math.max(1, ...counts);
    const bars = counts.map((n, i) => {
      const x = 25 + i * 87, h = 68 * n / max, label = bands[i].label;
      return '<g data-band="' + i + '" tabindex="0" role="button" aria-pressed="' + (i === band) +
        '" aria-label="Show ' + label + ', ' + fmt(n) + ' snapshots"><title>' + label + ' · ' + fmt(n) +
        '</title><rect class="sn-hit" x="' + (x-8) + '" y="15" width="70" height="107" fill="transparent"/>' +
        '<rect class="' + (bands[i].start < doc.min_age_days ? "young" : "old") +
        '" x="' + x + '" y="' + (98-h) + '" width="54" height="' + h + '" rx="3"/><text class="count" x="' +
        (x+27) + '" y="' + (92-h) + '">' + fmt(n) + '</text><text class="axis" x="' + (x+27) + '" y="116">' + label + '</text></g>';
    });
    el("chart").innerHTML = '<svg role="group" aria-label="Snapshot counts by age in days" ' +
      'viewBox="0 0 450 124" text-anchor="middle"><path class="gridline" d="M12 55h426 M12 98h426"/>' +
      '<path class="limit" d="M181 18v82"/><text class="axis" x="181" y="13">' + doc.min_age_days + '-day limit</text>' +
      bars.join("") + '</svg>';
    el("floor").textContent = doc.min_age_days + " days or older";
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

  function bandSummary(rows, room) {
    const box = el("band");
    if (band === null) {
      box.hidden = true;
      box.replaceChildren();
      return;
    }
    box.hidden = false;
    const eligible = rows.filter(deletable);
    let summary = '<span>' + bands[band].label + ' · ' + fmt(rows.length) + ' snapshots';
    if (bands[band].start < doc.min_age_days) {
      summary += ' · ' + total(rows, true) + '</span>' +
        K.chip("unknown", "🔒 under " + doc.min_age_days + " days - kept, none can be deleted");
    } else {
      summary += ' · ' + fmt(eligible.length) + ' can be deleted · ' + fmt(rows.filter(r => r.protected_reason).length) +
        ' protected</span><strong>' + total(eligible) + '</strong><button type="button" id="sn-band-add" class="ok-btn"' +
        (busy || !bulk.length ? ' disabled' : '') + '>Add ' + fmt(bulk.length) + ' to plan</button>';
    }
    summary += '<button type="button" id="sn-band-clear" class="ok-btn">× Show all</button>';
    if (eligible.length > room) summary += '<small>A request holds ' + doc.max_picks + ': the oldest are added.</small>';
    box.innerHTML = summary;
  }

  function inventory() {
    const query = el("volume").value.trim().toLowerCase();
    const rows = doc.rows.filter(r => (el("cluster").value === "all" || r.cluster === el("cluster").value) &&
      (el("svm").value === "all" || r.svm === el("svm").value) &&
      // a volume linked from VI & NetApp matches exactly (vol01 is not vol010) until the box is edited; typed text matches as a part
      (volume && query === volume.toLowerCase() ? (r.volume || "").toLowerCase() === query : (r.volume || "").toLowerCase().includes(query)) &&
      (!el("old").checked || r.age_days >= doc.min_age_days) && (band === null || inBand(r, band)));
    const remaining = Math.max(0, doc.max_picks - picked.size);
    bulk = rows.filter(r => selectable(r) && !picked.has(key(r))).slice(0, remaining);
    bandSummary(rows, remaining);
    el("all").hidden = !bulk.length;
    el("all").disabled = busy;
    el("all").textContent = "Select " + fmt(bulk.length) + " eligible";
    el("count").textContent = fmt(rows.length) + " snapshots";
    if (!rows.length) {
      const read = doc.reads.find(r => (r.address || r.cluster) === el("cluster").value);
      const empty = document.createElement("p");
      empty.className = "sn-empty";
      empty.textContent = read?.error || doc.message || "No snapshots match these filters.";
      if (cluster || volume) empty.append(" ", resetLink("Show all"));
      el("register").replaceChildren(empty);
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
        (r.size_source !== "cli" && r.size_bytes != null ? ' <span class="ok-pill sn-max" title="ONTAP REST size: the most a delete could free; the CLI size could not be read">max</span>' : '') +
        '</td><td><strong>' + (r.age_days == null ? "Unknown age" : fmt(r.age_days) + " d") + '</strong><small>' +
        esc(stamp(r.created)) + '</small></td></tr>';
    }).join("");
    el("register").innerHTML = '<table class="ok-t" aria-label="Snapshot inventory"><colgroup><col class="sn-check">' +
      '<col class="sn-cluster"><col class="sn-volume"><col><col class="sn-size"><col class="sn-age"></colgroup>' +
      '<thead><tr><th aria-label="Selection"></th><th>Cluster</th><th>Volume / SVM</th><th>Snapshot</th><th title="This snapshot\'s own blocks (ONTAP volume snapshot show Size)">Size freed</th>' +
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
      if (next.min_age_days !== doc.min_age_days) band = null;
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
      // Resolve the display name to the inventory address. An absent cluster must never widen the filter.
      const addresses = doc.reads.filter(r => r.cluster === cluster);
      const initial = addresses.length === 1 ? addresses[0].address || cluster : cluster;
      const selectedCluster = el("cluster").value || initial;
      filterOptions("cluster", [...doc.rows.map(r => r.cluster), ...clusterNames.keys(),
        selectedCluster === "all" ? "" : selectedCluster], "All clusters", clusterLabel);
      if (selectedCluster) {
        el("cluster").value = selectedCluster;
        el("cluster").classList.toggle("on", selectedCluster !== "all");
      }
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
  function addBulk() {
    if (busy) return;
    for (const row of bulk) picked.add(key(row));
    resetResult();
    draw();
  }
  el("all").addEventListener("click", addBulk);
  function setBand(index) {
    band = index;
    el("chart").querySelectorAll("[data-band]").forEach(bar => bar.setAttribute("aria-pressed", Number(bar.dataset.band) === band));
    inventory();
  }
  function toggleBar(event) {
    const bar = event.target.closest("[data-band]");
    if (!bar) return;
    event.preventDefault();
    const index = Number(bar.dataset.band);
    setBand(band === index ? null : index);
  }
  el("chart").addEventListener("click", toggleBar);
  el("chart").addEventListener("keydown", event => {
    if (event.key === "Enter" || event.key === " ") toggleBar(event);
  });
  el("band").addEventListener("click", event => {
    if (event.target.id === "sn-band-add") {
      addBulk();
      (el("band-add")?.disabled ? el("band-clear") : el("band-add"))?.focus();
    }
    if (event.target.id === "sn-band-clear") {
      const previous = band;
      setBand(null);
      el("chart").querySelector('[data-band="' + previous + '"]').focus();
    }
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
  if (window.SAOpsFeedback && typeof window.SAOpsFeedback.mount === "function" && el("fb")) {
    window.SAOpsFeedback.mount(el("fb"), root, {btnClass: "ok-btn"});
  }
  load().then(() => setTimeout(refresh, 60000));
})();
