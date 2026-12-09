(() => {
  "use strict";
  const root = document.getElementById("containers");
  if (!root) return;
  const base = root.dataset.base;
  const escape = value => String(value ?? "not read").replace(/[&<>"']/g, ch =>
    ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"})[ch]);
  const button = (label, attr, value, disabled = false) => '<button type="button" data-' + attr + '="' +
    escape(value) + '"' + (disabled ? ' disabled' : '') + '>' + escape(label) + '</button>';
  const badge = (s, title) => '<span class="pc-chip" data-state="' + escape(s) + '"' + (title ? ' title="' + escape(title) + '"' : '') + '>' + escape(s) + '</span>';
  const empty = text => '<p class="pc-note">' + escape(text) + '</p>';
  const table = (heads, rows) => '<table><thead><tr>' + heads.map(h => '<th>' + h + '</th>').join("") +
    '</tr></thead><tbody>' + rows.map(row => '<tr>' + row.map(cell => '<td>' + cell + '</td>').join("") + '</tr>').join("") + '</tbody></table>';
  const options = (label, values) => '<option value="">All ' + label + '</option>' +
    [...new Set(values.filter(Boolean))].sort().map(v => '<option>' + escape(v) + '</option>').join("");
  let doc = {hosts: [], allowed: []}, selected = "", tab = "Containers", pane = "Overview", opener;
  let focusKey = "", previous = "";
  const jobs = new Map(), logLines = new Map();
  root.innerHTML = '<header><small>Operations</small><h1>Containers</h1><p id="pc-fresh" role="status">Reading fleet inventory…</p></header>' +
    '<div class="pc-tiles"></div><div class="pc-filters"><label>Search<input type="search" id="pc-search" placeholder="Host, container or image"></label>' +
    ["host","user","state"].map(k => '<label>' + k + '<select id="pc-' + k + '"></select></label>').join("") +
    '</div><section class="pc-panel"><h2>Fleet inventory</h2><div id="pc-fleet"></div></section><section class="pc-panel" id="pc-host-detail"></section>' +
    '<dialog aria-labelledby="pc-title"><header><button type="button" data-close>Close ×</button><small>Container</small><h2 id="pc-title"></h2></header>' +
    '<div id="pc-fly"></div></dialog>';
  const el = id => document.getElementById("pc-" + id);
  const dlg = root.querySelector("dialog");
  const containers = () => doc.hosts.flatMap(h => h.containers);
  const key = (host, c) => JSON.stringify([host, c.owner, c.id]);
  const current = () => {
    const h = doc.hosts.find(h => h.name === selected);
    return [h, h?.containers.find(c => key(h.name, c) === focusKey)];
  };
  function filterOptions() {
    for (const [k, label, vals] of [["host","hosts",doc.hosts.map(h => h.name)], ["user","users",doc.hosts.flatMap(h => h.owners.map(o => o.owner))],
      ["state","states",containers().flatMap(c => [c.health, c.state])]]) {
      const field = el(k), val = field.value;
      field.innerHTML = options(label, vals);
      if (vals.includes(val)) field.value = val;
    }
  }
  function matches(h, r) {
    const q = el("search").value.trim().toLowerCase();
    return (!el("user").value || r.owner === el("user").value) &&
      (!el("state").value || [r.health, r.state].includes(el("state").value)) &&
      [h.name,r.owner,r.name,r.image].some(s => (s || "").toLowerCase().includes(q));
  }
  const fmt = window.OpsKit.fmt;
  function age(date, elapsed = false) {
    const seconds = Math.max(0, (Date.now() - Date.parse(date)) / 1000);
    if (!Number.isFinite(seconds)) return "not read";
    const formatted = elapsed ? fmt.dur(seconds) : fmt.ago(seconds);
    return formatted.replace(/^(\d+)d \d+h/, "$1 d");
  }
  function nextRead(date) {
    const time = Date.parse(date) + doc.settings?.interval * 60000;
    return Number.isFinite(time) ? fmt.time(new Date(time).toISOString(), "Europe/Berlin") : "not read";
  }
  function bar(label, value, max, marked = false) {
    if (!Number.isFinite(value) || !max) return "";
    return '<span class="pc-bar' + (marked ? ' pc-limit' : '') + '"><meter aria-label="' + label +
      '" min="0" max="' + (marked ? max * 1.25 : max) + '" value="' + value + '"></meter></span>';
  }
  function usage(label, bytes, limit) {
    if (bytes == null || !limit) return '<small>' + label + ' · not read</small>';
    const gib = bytes / 1073741824;
    return '<small>' + label + ' · ' + gib.toFixed(1) + ' / ' + Number(limit) + ' GiB</small>' + bar(label,gib,limit,true);
  }
  function counts(h) {
    const states = ["running","stopped","unhealthy","restarting"];
    const totals = new Map(states.map(s => [s,0]));
    for (const c of h.containers) {
      const state = c.state === "exited" ? "stopped" : c.state || "not read";
      totals.set(state,(totals.get(state) || 0) + 1);
      if (c.health === "unhealthy") totals.set("unhealthy",totals.get("unhealthy") + 1);
    }
    return [...totals].map(([s,n]) => '<small>' + n + ' ' + escape(s) + '</small>').join("");
  }
  let span = "1h";
  const historyCache = new Map();
  const colors = ["var(--accent)", "var(--ok)", "var(--warning)", "var(--ink)"];
  const stampText = stamp => new Date(stamp * 1000).toLocaleString("en-GB", {timeZone:"Europe/Berlin"});
  const latest = rows => rows?.length ? rows[rows.length-1][1] : null;
  const number = n => Number(n.toFixed(2)).toLocaleString("en-GB");

  function reading(h, stamp) {
    const interval = Number(doc.settings?.interval) || 5;
    const mins = Math.max(0, Math.floor((Date.now() - (h.pcp?.read_at ? h.pcp.read_at*1000 : Date.parse(doc.read_at))) / 60000));
    const elapsed = mins >= 1440 ? Math.floor(mins/1440) + ' d ago' : mins + ' min ago';
    return '<small>Read by AAP ' + (Number.isFinite(mins) ? elapsed : 'time unknown') +
      ' (every ' + interval + ' min) · Next read ' + escape(nextRead(doc.read_at)) + ' Berlin' +
      (stamp ? ' · Sample ' + escape(stampText(stamp)) + ' Berlin' : '') + '</small>';
  }
  function chart(h, label, series, limit, unit, step, compact=false, windowEnd=null, duration=3600, lastSample=null) {
    const available = series.filter(([,rows]) => rows?.length);
    if (!available.length) return '<article class="pc-chart"><b>' + escape(label) + '</b>' + '<small>'+(limit?'Limit '+number(limit)+' '+unit:'Limit unavailable')+'</small>' + empty("Not available") + reading(h) + '</article>';
    const times = available.flatMap(([,rows]) => rows.map(p => p[0]));
    const sample = lastSample || Math.max(...times);
    const end = windowEnd || sample, start = end-duration;
    const stale = Date.now()/1000-sample > 2*(doc.settings?.interval || 5)*60;
    const max = Math.max(1, limit || 0, ...available.flatMap(([,rows]) => rows.map(p => p[1])));
    const y = v => (52-48*v/max).toFixed(2);
    const x = t => Math.max(0,300*(t-start)/duration).toFixed(2);
    const samples = new Map();
    const lines = available.map(([name,rows],j) => {
      let prev = null;
      const d = rows.map(([t,v]) => {
        if (!samples.has(t)) samples.set(t,[]);
        samples.get(t).push(name + ' ' + number(v) + ' ' + unit);
        const move = prev === null || t-prev > step;
        prev = t;
        return (move?'M':'L') + x(t) + ' ' + y(v) + (move?'h0.1':'');
      }).join(' ');
      return '<path d="' + d + '" fill="none" stroke="' + colors[j] + '" vector-effect="non-scaling-stroke"/>';
    }).join('');
    const limits = limit ? [limit] : [];
    const limitLines = limits.map(v => '<path d="M0 ' + y(v) + 'h300" class="pc-threshold"/>').join('');
    const points = [...samples].sort((a,b)=>a[0]-b[0]);
    const hover = points.map(([t,vals],i) => {
      const left = i ? (Number(x(points[i-1][0]))+Number(x(t)))/2 : 0;
      const right = i+1<points.length ? (Number(x(points[i+1][0]))+Number(x(t)))/2 : 300;
      return '<rect x="'+left+'" width="'+(right-left)+'" height="56" fill="transparent"><title>'+
        escape(stampText(t)+' Berlin · '+vals.join(' · '))+'</title></rect>';
    }).join('');
    const axis = compact ? '' : '<small class="pc-axis"><span>'+stampText(start)+'</span><span>'+stampText(end)+' Berlin</span></small>';
    return '<article class="pc-chart' + (compact?' pc-spark':'') + (stale?' pc-stale':'') + '"><b>' + escape(label) +
      '</b><small>' + (limit?'Limit '+number(limit)+' '+unit:'Limit unavailable') +
      '</small><svg viewBox="0 0 300 56" preserveAspectRatio="none" role="img" aria-label="'+escape(label)+'">'+
      limitLines + lines + hover + '</svg>' + axis + '<small>' + available.map(([name,rows],j)=>'<i class="pc-key pc-key-'+j+'"></i>'+escape(name)+' '+number(latest(rows))+' '+unit).join(' · ') +
      '</small>' + (stale?'<small>Stale</small>':'') + reading(h,sample) + '</article>';
  }
  function missingPCP(h) {
    const note = h.pcp?.note;
    if (note !== "PCP not on this host") return empty(note || "Waiting for a PCP archive read.");
    return empty(note) + (doc.pcp_template_url ?
      '<a class="btn" target="_blank" rel="noopener" href="'+escape(doc.pcp_template_url)+
      '">Open &#39;Linux - PCP enable&#39; in AAP (opens AAP)</a>' : empty("Linux - PCP enable template unavailable in AAP."));
  }
  function historyFor(h, range, instance) {
    const k = JSON.stringify([h.name,range,instance]);
    if (historyCache.has(k)) return historyCache.get(k);
    const entry = {message:"Reading archive…"};
    historyCache.set(k,entry);
    fetch(base+'api/containers?'+new URLSearchParams({host:h.name,range,instance})).then(async r=>{
      const data = await r.json();
      if (!r.ok || !data.series) throw Error(data.error || "PCP history unavailable.");
      Object.assign(entry,data);
    }).catch(e=>{entry.message=e.message;}).finally(()=>{if(historyCache.get(k)===entry) draw();});
    return entry;
  }
  function performance(h,c) {
    if (c && c.owner !== "root") return empty("Performance not available for rootless containers.");
    if (!h.pcp || (h.pcp.note && !h.sparks)) return missingPCP(h);
    const nav = c ? '' : '<nav aria-label="Performance range">'+["1h","24h","7d"].map(r=>
      button((span===r?'● ':'')+r,'range',r)).join('')+'</nav>';
    const data = historyFor(h,c?'1h':span,c?.id || '');
    if (!data.series) return nav+empty(data.message);
    const s = data.series;
    const duration = c ? 3600 : { "1h":3600, "24h":86400, "7d":604800 }[span];
    function graph(label, fields, limit, unit) {
      const series = fields.map(([name,metric])=>[name,s[metric]]);
      const sample = Math.max(0,...fields.map(([,metric])=>data.last_sample?.[metric] || 0));
      return chart(h,label,series,limit,unit,data.step,!!c,data.end,duration,sample);
    }
    const mounts = h.pcp.mounts;
    const filesystems = Object.entries(mounts?.filesystems || {}).map(([mount,fs])=>{
      const used = 100*fs.used_kib/fs.capacity_kib;
      const stale = Date.now()/1000 - mounts.time > 120*(doc.settings?.interval || 5);
      const detail = escape(fs.mount || mount) + ' · ' + number(used) + '% used · ' + number(fs.used_kib/1048576) + ' / ' +
        number(fs.capacity_kib/1048576) + ' GiB';
      return '<div class="pc-chart pc-fs'+(stale?' pc-stale':'')+'"><b>'+detail+'</b><small>Warn 80% · Critical 90%</small>'+
        '<svg viewBox="0 0 100 8" preserveAspectRatio="none" role="img"><title>'+detail+' · '+stampText(mounts.time)+
        ' Berlin</title><rect width="'+Math.min(100,used)+'" height="8" fill="var(--'+
        (used>=90?'critical':used>=80?'warning':'accent')+')"/><path d="M80 0v8 M90 0v8" stroke="var(--ink)"/></svg>'+
        (stale?'<small>Stale</small>':'')+reading(h,mounts.time)+'</div>';
    }).join('');
    const cards = c ? graph('Container CPU · 1 h',[['CPU','cpu']],c.cpu_quota_percent || 100*latest(h.sparks?.cores),'%')+
      graph('Container memory · 1 h',[['Used','mem_usage']],latest(s.mem_limit),'MiB') :
      graph('CPU utilization',[['Total','cpu_total'],['User','user'],['System','sys'],['I/O wait','wait']],100,'%')+
      graph('Memory',[['Used','used'],['Cached','cached'],['Available','available']],latest(s.physmem),'GiB')+
      graph('Load average',[['1 minute','load']],latest(s.cores),'cores')+
      graph('Disk I/O',[['Read','read_bytes'],['Write','write_bytes']],doc.settings.disk_mbps,'MB/s')+
      graph('Network',[['In','in.bytes'],['Out','out.bytes']],doc.settings.network_mbps,'MB/s')+
      '<section><h3>Filesystems</h3>'+(filesystems || empty("Not available"))+'</section>';
    return (h.pcp.note ? missingPCP(h) : '') + nav+'<div class="pc-charts">'+cards+'</div>';
  }
  function fleetShare(lines) {
    const header = root.querySelector("header");
    const button = window.SAPortalCopy.summaryButton("Containers", "Fleet inventory", lines, location.pathname);
    const previous = header.querySelector(".share-teams");
    if (previous) previous.replaceWith(button); else header.append(button);
  }
  function draw() {
    const all = containers(), settings = doc.settings || {};
    const totals = [["Hosts",doc.hosts.length],["Containers",all.length],
      ["Unhealthy",all.filter(c => c.health === "unhealthy").length],["Restarting",all.filter(c => c.state === "restarting").length]];
    el("fresh").textContent = doc.message || ('Read ' + age(doc.read_at) + ' · Next scheduled read ' + nextRead(doc.read_at) + ' (Berlin)');
    fleetShare(totals.map(([k,v]) => k + ": " + v).concat(el("fresh").textContent));
    root.querySelector(".pc-tiles").innerHTML = totals.map(([k,v]) => '<div><small>' + k + '</small><strong>' + v + '</strong></div>').join("");
    const filtered = el("user").value || el("state").value || el("search").value;
    const hosts = doc.hosts.filter(h => (!el("host").value || h.name === el("host").value) &&
      (!filtered || h.containers.some(c => matches(h,c)) || (!el("user").value && !el("state").value &&
      h.name.toLowerCase().includes(el("search").value.toLowerCase()))));
    if (!hosts.some(h => h.name === selected) && !dlg.open) selected = hosts[0]?.name || "";
    el("fleet").innerHTML = hosts.length ? table(["Host / health","CPU · 1 h","Memory · 1 h","Storage","Collection"], hosts.map(h => {
      const sparks = h.sparks || {};
      return [button(h.name + " ›","host",h.name) + '<small>' + badge(h.health) +
        (h.partial ? badge('partial', h.partial_reason) : '') + '</small>' + counts(h),
        (h.sparks ? chart(h,"Host CPU",[["CPU",sparks.cpu_total]],100,"%",60,true) : '') +
          '<small>Containers · ' + escape(h.cpu) + '</small>' + bar("CPU",parseFloat(h.cpu),100),
        (h.sparks ? chart(h,"Host memory",[["Used",sparks.used]],latest(sparks.physmem),"GiB",60,true) : '') +
          '<small>Containers · ' + escape(h.memory) + '</small>' + bar("Memory",parseFloat(h.memory),h.memory_bytes / 1073741824),
        usage("Images",h.image_bytes,settings.images) + usage("Volumes",h.volume_bytes,settings.volumes),
        'Read ' + age(h.read_at) + '<small>Next · ' + escape(nextRead(h.read_at)) + ' (Berlin)</small>' +
          (h.pcp?.note ? missingPCP(h) : '')];
    })) : empty("No matching hosts.");
    const h = doc.hosts.find(h => h.name === selected);
    if (!h) { el("host-detail").innerHTML = ""; if (dlg.open) fly(); return; }
    const rows = h.containers.filter(c => matches(h,c));
    const ownerRows = (h[tab.toLowerCase()] || []).filter(r => !el("user").value || r.owner === el("user").value);
    let list;
    if (tab === "Containers") list = rows.length ? table(["Container","Owner","State","CPU / memory","Image"], rows.map(c =>
      [button(c.name + " ›","open",key(h.name,c)), escape(c.owner), badge(c.health || c.state),escape(c.cpu) + '<small>' + escape(c.memory) + '</small>', escape(c.image)])) : empty("No matching containers.");
    else if (tab === "Performance") list = performance(h);
    else if (tab === "Images") list = table(["Image","Owner","Size"],ownerRows.map(i => [escape((Array.isArray(i.names) ? i.names.join(", ") : i.names) || i.id),escape(i.owner),escape(i.size)]));
    else list = table(["Volume","Owner","Driver","Mount"],ownerRows.map(v => [escape(v.name),escape(v.owner),escape(v.driver),escape(v.mount)]));
    const errors = h.owners.flatMap(o => (o.errors || []).map(e => empty(o.owner + " · " + e))).join("");
    const notes = h.owners.flatMap(o => (o.notes || []).map(n => '<p class="pc-muted">' + escape(o.owner + " · " + n) + '</p>')).join("");
    el("host-detail").innerHTML = '<small>Selected host</small><h2>' + escape(h.name) + '</h2>' + errors + notes +
      '<nav>' + ["Containers","Performance","Images","Volumes"].map(t => button((t === tab ? "● " : "") + t,"tab",t)).join("") + '</nav>' + list;
    el("host-detail").querySelector("h2").after(window.SAPortalCopy.summaryButton("Containers", h.name,
      ["Health: " + h.health, h.containers.length + " containers", "Read " + (h.read_at || "time unknown")],
      location.pathname));
    if (dlg.open) fly();
  }
  const actionKey = a => a === "Ask ACT" ? "act_triage" : "podman_action";
  const templates = {act_triage:"ACT - triage finding",podman_action:"Podman - container action"};
  function available(action, state) {
    if (action === "start") return ["exited","stopped","created"].includes(state);
    return true;
  }
  const actionButton = (a, label) => button(label || a[0].toUpperCase() + a.slice(1), "action", a,
    !doc.allowed.includes(actionKey(a)) || !available(a, current()[1]?.state));
  const lines = items => items.length ? items.map(s => '<div>' + escape(s) + '</div>').join("") : "none";
  function field(name, value) {
    if (value == null || value === "not read") return "not read";
    if (name === "Command") return '<code>' + escape((Array.isArray(value) ? value.join(" ") : value).replace(/[\r\n]+/g," ").trim() || "none") + '</code>';
    if (name === "Mounts" && Array.isArray(value)) return lines(value.map(m =>
      (m.Source ?? "not read") + " -> " + (m.Destination ?? "not read") + (m.RW == null ? "" : m.RW ? " (rw)" : " (ro)")));
    if (name === "Environment names" && Array.isArray(value)) return value.map(v => badge(v)).join(" ") || "none";
    if (name === "Labels" && typeof value === "object") return lines(Object.entries(value).map(([k,v]) => k + "=" + v));
    if (name === "Ports" && typeof value === "object") return lines(Object.entries(value).flatMap(([port,bindings]) =>
      bindings?.length ? bindings.map(b => (b.HostIp || "*") + ":" + b.HostPort + " -> " + port) : [port]));
    return escape(value === "" ? "none" : value);
  }
  const details = fields => '<dl>' + Object.entries(fields).map(([k,v]) =>
    '<dt>' + k + '</dt><dd>' + field(k,v) + '</dd>').join("") + '</dl>';
  const inspectFields = c => ({"Container":c.name,"Image":c.image,"Image digest":c.digest,"Command":c.command,
    "Ports":c.ports,"Mounts":c.mounts,"Environment names":c.env_names,"Labels":c.labels,"Systemd / Quadlet unit":c.unit});
  function status(k, action) {
    const j = jobs.get(action ? k + "/" + action : k);
    if (!j) return "";
    let output = j.output ? '<pre>' + escape(j.output) + '</pre>' : "";
    if (j.action === "inspect" && j.output) {
      try {
        const c = typeof j.output === "string" ? JSON.parse(j.output) : j.output;
        output = details({...inspectFields(c),"State":c.state,"Health":c.health,"Health exit code":c.health_exit_code,
          "Restarts":c.restarts,"Started":c.started});
      } catch { /* Older jobs can return plain text. */ }
    }
    return '<section role="status">' + badge(j.status) + (j.id ? ' <a href="' + base + 'jobs/' + Number(j.id) + '">Job ' + Number(j.id) + ' ›</a>' : "") +
      output + '</section>';
  }
  const historyReads = new Map();
  async function loadEvents(h, c) {
    const k = key(h.name,c), run = doc.read_at;
    if (historyReads.get(k)?.run === run) return;
    const history = {run, message:"Reading events…"};
    historyReads.set(k,history);
    try {
      const query = new URLSearchParams({host:h.name,owner:c.owner,events:c.id});
      const res = await fetch(base + "api/containers?" + query);
      const data = await res.json();
      if (!res.ok || !Array.isArray(data.events)) throw Error(data.error || data.message || "Events unavailable.");
      history.events = data.events;
      history.message = data.limited ? "Showing the latest 500 events." : "";
    } catch (e) { history.message = e.message; }
    if (dlg.open && focusKey === k && pane === "Events") fly();
  }
  function containerShareLines(host, container, events) {
    const lines = [host + " / " + container.owner, "State: " + (container.state || "not read"),
      "Health: " + (container.health || "not read")];
    if (events) lines.push(events.length + " retained events", ...events.map(e => [e.Time, e.Status].join(" · ")));
    return lines;
  }
  function fly() {
    const [h,c] = current();
    el("title").textContent = c?.name || "Container unavailable";
    if (!c) {
      const message = empty("Container absent from the latest read.");
      if (el("lines") && document.activeElement === el("lines")) {
        el("status").innerHTML = message;
        el("fly").querySelectorAll("[data-action]").forEach(b => { b.disabled = true; });
      } else el("fly").innerHTML = message;
      return;
    }
    const tabs = ["Overview","Logs","Inspect","Events"];
    const actions = '<nav>' + ["start","logs","inspect","Ask ACT"]
      .filter(a => a !== pane.toLowerCase()).map(a => actionButton(a)).join("") + '</nav>';
    const jobStatus = status(focusKey, ["Logs","Inspect"].includes(pane) ? pane.toLowerCase() : null);
    if (pane === "Logs" && el("lines") && document.activeElement === el("lines")) {
      el("actions").innerHTML = actions;
      el("status").innerHTML = jobStatus;
      el("fly").querySelector('[data-action="logs"]').disabled = !doc.allowed.includes("podman_action");
      return;
    }
    let content = "";
    if (pane === "Overview") {
      content = details({"State":c.state,"Health":c.health,"Health exit code":c.health_exit_code,
        "Uptime":c.state === "running" ? age(c.started,true) : "—","Restarts":c.restarts,"CPU":c.cpu,"Memory":c.memory}) +
        performance(h,c) + '<h3>Container actions</h3>' + actions +
        '<p>Logs: run Logs to read them</p>' + details({...inspectFields(c),"fapolicyd / SELinux denials":"not read"});
    } else if (pane === "Events") {
      loadEvents(h,c);
      const history = historyReads.get(focusKey);
      content = history.message ? empty(history.message) : "";
      if (history.events) content += history.events.length ? table(["Time","Event","Detail"],history.events.slice()
        .sort((a,b) => Date.parse(b.Time) - Date.parse(a.Time)).map(e =>
        [escape(e.Time),escape(e.Status),escape(e.Detail || e.HealthStatus || (e.ContainerExitCode != null ? "Exit code " + e.ContainerExitCode : e.Name))])) : empty("No retained events for this container.");
    } else if (pane === "Logs") {
      content = '<label>Last lines<input id="pc-lines" type="number" min="1" max="1000" value="' + escape(logLines.get(focusKey) || "100") + '"></label>' + actionButton("logs");
    } else content = details(inspectFields(c)) + actionButton("inspect");
    el("fly").innerHTML = '<p>' + escape(h.name) + ' / ' + escape(c.owner) + '</p><nav>' +
      tabs.map(t => button((pane === t ? "● " : "") + t,"pane",t)).join("") + '</nav>' + content +
      '<div id="pc-actions">' + (pane === "Overview" ? "" : actions) + '</div><div id="pc-status">' + jobStatus + "</div>";
    if (pane !== "Logs") {
      const events = pane === "Events" ? historyReads.get(focusKey)?.events : null;
      el("fly").prepend(window.SAPortalCopy.summaryButton("Containers", c.name, containerShareLines(h.name, c, events),
        location.pathname + "#container=" + encodeURIComponent(focusKey)));
    }
  }
  function reopen() {
    if (!location.hash.startsWith("#container=")) { if (dlg.open) dlg.close(); return; }
    let parts;
    try {
      const hashKey = decodeURIComponent(location.hash.slice(11));
      parts = JSON.parse(hashKey);
      if (!Array.isArray(parts) || parts.length !== 3 || !parts.every(p => typeof p === "string")) return;
      focusKey = hashKey;
    } catch { return; }
    if (!dlg.open) dlg.showModal();
    if (selected !== parts[0]) { selected = parts[0]; draw(); }
    else fly();
  }
  dlg.addEventListener("close", () => {
    history.replaceState(null,"",location.pathname + location.search);
    opener = [...root.querySelectorAll("[data-open]")].find(b => b.dataset.open === focusKey) || opener;
    opener?.focus();
    focusKey = "";
  });
  async function launch(action) {
    const [h,c] = current(), id = actionKey(action);
    const user = c.owner, k = focusKey;
    if (!doc.allowed.includes(id) || !available(action,c?.state)) return;
    const vars = id === "act_triage" ? {target:h.name, report_job:String(doc.job), finding_id:"container:" + user + ":" + c.id} :
      {target:h.name, podman_user:user, podman_container:c.id, podman_action:action};
    if (id === "podman_action") {
      vars.podman_lines = el("lines")?.value || "100";
      if (!/^(?:[1-9][0-9]{0,2}|1000)$/.test(vars.podman_lines)) { el("lines")?.reportValidity(); return; }
    }
    const question = "Runs AAP job '" + (doc.templates?.[id] || templates[id]) + "' on " + h.name + " as " + user +
      "\n" + action + " · " + c.name;
    if (!window.confirm(question)) return;
    const request = async confirmation => {
      const res = await fetch(base + "api/actions/" + id,{method:"POST",headers:{"Content-Type":"application/json",
        "X-Portal-Token":document.querySelector('meta[name="portal-token"]').content},body:JSON.stringify({vars,confirmation})});
      return res.json();
    };
    try {
      let result = await request();
      if (result.confirmation && window.confirm(question + "\n" + result.error)) result = await request(result.confirmation);
      if (!result.job_id) throw Error(result.error || "Launch failed");
      const job = {id:result.job_id,status:"Submitted",action};
      jobs.set(k,job);
      jobs.set(k + "/" + action, job);
      const poll = async () => {
        if (jobs.get(k + "/" + action) !== job) return;
        try {
          const res = await fetch(base + "api/jobs/" + job.id);
          if (res.status === 429) { setTimeout(poll,10000); return; }
          const view = await res.json();
          if (!res.ok) throw Error(view.error || "Job unavailable");
          job.status = view.status;
          job.output = view.artifacts?.podman_result;
          if (!["successful","failed","error","canceled"].includes(view.status)) setTimeout(poll,5000);
        } catch (e) { job.status = e.message; }
        draw();
      };
      setTimeout(poll,1200);
    } catch (e) {
      const job = {status:e.message};
      jobs.set(k, job);
      jobs.set(k + "/" + action, job);
    }
    draw();
  }
  root.addEventListener("click", e => {
    const b = e.target.closest("button"); if (!b) return;
    const d = b.dataset;
    if ("close" in d) dlg.close();
    if (d.host) { selected = d.host; tab = "Containers"; draw(); }
    if (d.range) { span = d.range; draw(); }
    if (d.tab) { tab = d.tab; draw(); }
    if (d.open) { opener = b; pane = "Overview"; location.hash = "container=" + encodeURIComponent(d.open); reopen(); }
    if (d.pane) {
      pane = d.pane; fly();
      if (pane === "Logs" && !jobs.has(focusKey + "/logs") && doc.allowed.includes("podman_action")) launch("logs");
    }
    if (d.action) {
      if (d.action === "logs" && pane !== "Logs") {
        logLines.set(focusKey,"100");
        pane = "Logs";
        fly();
      } else if (d.action === "inspect") { pane = "Inspect"; fly(); }
      launch(d.action);
    }
  });
  dlg.addEventListener("input", e => {
    if (e.target.id === "pc-lines") logLines.set(focusKey,e.target.value);
  });
  dlg.addEventListener("click", e => {
    if (e.target === dlg && e.clientX < dlg.getBoundingClientRect().left) dlg.close();
  });
  root.querySelector(".pc-filters").addEventListener("input", draw);
  addEventListener("hashchange", reopen);
  async function refresh() {
    try {
      const res = await fetch(base + "api/containers"), data = await res.json();
      if (!res.ok) throw Error(data.error || "Inventory unavailable");
      const signature = JSON.stringify(data);
      if (signature !== previous) { historyCache.clear(); doc = data; previous = signature; filterOptions(); draw(); reopen(); }
      else if (doc.read_at && !dlg.open) draw();
    } catch (e) {
      previous = "";
      el("fresh").textContent = "Inventory refresh failed · " + e.message;
      fleetShare(["Inventory refresh failed"]);
    }
    setTimeout(refresh,45000);
  }
  refresh();
})();
