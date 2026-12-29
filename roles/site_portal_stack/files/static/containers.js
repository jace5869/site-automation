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
  function diagram() {
    const stack = (x,y,n) => Array.from({length:n}, (_,i) =>
      '<g transform="translate('+x+' '+(y-i*11)+')"><path d="m0 0 38-18 38 18-38 19z" fill="#32605f"/>'+
      '<path d="m0 0 38 19v8L0 8z" fill="#1b4549"/><path d="m38 19 38-19v8L38 27z" fill="#24615f"/>'+
      '<path d="m57 13 9-5" stroke="#92e2b9"/></g>').join("");
    return '<div class="diagram" aria-hidden="true"><svg viewBox="0 0 360 112" stroke="#76aa9d" stroke-width=".8">'+
      '<path d="m-20 66 66 31 130-63 146 66 69-33 M64 16l242 114 M33 125l167-81" stroke-dasharray="4 4"/>'+
      stack(33,68,2)+stack(129,43,3)+stack(224,74,3)+'</svg></div>';
  }
  root.innerHTML = '<header>'+diagram()+'<div class="pc-head-top"><div><small>Operations</small><h1>Containers</h1></div><div class="pc-head-actions"></div></div><p id="pc-fresh" role="status">Reading container stacks…</p><div class="pc-tiles"></div></header>' +
    '<div class="pc-filters"><label>Search<input type="search" id="pc-search" placeholder="Host, container or image"></label>' +
    ["host","user","state"].map(k => '<label>' + k + '<select id="pc-' + k + '"></select></label>').join("") +
    '</div><nav class="pc-tools" aria-label="Container display"><button data-density="cards" aria-pressed="true">Cards</button><button data-density="compact" aria-pressed="false">Compact</button>' +
    '<button data-all="expand">Expand all</button><button data-all="collapse">Collapse all</button><button data-fleet hidden>← All container stacks</button></nav><section class="pc-panel"><h2>Container stacks</h2><div id="pc-fleet"></div></section><section class="pc-panel" id="pc-host-detail"></section>' +
    '<dialog aria-labelledby="pc-title"><header><button type="button" data-close>Close ×</button><small>Container</small><h2 id="pc-title"></h2></header>' +
    '<div id="pc-fly"></div></dialog>';
  if (window.SAOpsFeedback && typeof window.SAOpsFeedback.mount === "function") {
    window.SAOpsFeedback.mount(root.querySelector(".pc-head-actions"), root, {btnClass: ""});
  }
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
  const stateOf = c => c.health === "unhealthy" ? "unhealthy" : c.state || "not read";
  const priority = c => ({unhealthy:0, exited:1, restarting:2, stopped:2, running:4})[stateOf(c)] ?? 3;
  const tone = state => ({unhealthy:"critical", running:"ok", restarting:"warning"})[state] || "muted";
  const expandedLists = new Set(), groups = new Map(), foldedGroups = new Set();
  const ringFilters = new Map(), openHosts = new Map();
  let density = "cards", detail = false;
  function hostOpen(h) {
    if (!openHosts.has(h.name)) {
      let saved;
      try { saved = localStorage.getItem("containers:open:" + h.name); } catch {}
      if (saved === "true" || saved === "false") openHosts.set(h.name, saved === "true");
    }
    return openHosts.get(h.name) ?? (h.containers.length <= 12 || h.partial ||
      h.containers.some(c => priority(c) < 4));
  }
  function setOpen(name, open) {
    openHosts.set(name, open);
    try { localStorage.setItem("containers:open:" + name, String(open)); } catch {}
  }
  function memoryBytes(text) {
    const m = /^(\d+(?:\.\d+)?)\s*([kmgt]?)(i?)b$/i.exec((text || "").trim());
    if (!m) return null;
    const power = {"":0,k:1,m:2,g:3,t:4}[m[2].toLowerCase()];
    return Number(m[1]) * (m[3] ? 1024 : 1000) ** power;
  }
  function gauge(label, display, value, limit) {
    return '<span class="pc-gauge"><small>' + label + ' · ' + escape(display) + '</small>' + bar(label,value,limit) + '</span>';
  }
  function card(h,c) {
    const state = stateOf(c), cpu = parseFloat(c.cpu);
    const healthTone = ({healthy:"ok",unhealthy:"critical",starting:"warning"})[c.health] || "muted";
    const cpuLimit = c.cpu_quota_percent || latest(h.sparks?.cores) * 100;
    const [used, limit] = String(c.memory || "not read").split("/").map(s => s.trim());
    const uptime = c.state === "running" ? age(c.started,true) : "—";
    const count = v => v && typeof v === "object" ? Object.keys(v).length : "not read";
    return '<button type="button" class="pc-card" data-tone="' + tone(state) + '" data-open="' + escape(key(h.name,c)) + '">' +
      '<span class="pc-status" data-dot="'+healthTone+'" title="Health: ' + escape(c.health) + '">' + escape(state) + '</span><small class="pc-up">Up ' + escape(uptime) + '</small>' +
      '<b class="pc-name">' + escape(c.name) + '</b><small class="pc-image">' + escape(c.image) + '</small>' +
      '<span class="pc-gauges">' + gauge("CPU",(c.cpu || "not read") + " / " + (cpuLimit ? number(cpuLimit) + "%" : "not read"),cpu,cpuLimit) +
      gauge("MEM",used + " / " + (limit || "not read"),memoryBytes(used),memoryBytes(limit)) + '</span>' +
      '<span class="pc-chips">' + [count(c.ports) + " ports",count(c.mounts) + " mounts",c.owner].map(v=>'<span>'+escape(v)+'</span>').join("") +
      '</span><span class="pc-open">Open ↗</span></button>';
  }
  function hostTitle(name) {
    const n = String(name || ""), dot = n.indexOf(".");
    if (dot <= 0 || /^\d+\.\d+\.\d+\.\d+$/.test(n)) return '<span class="pc-hostname">'+escape(n)+'</span>';
    return '<span class="pc-hostname">'+escape(n.slice(0,dot))+'</span><span class="pc-hostdomain">'+escape(n.slice(dot))+'</span>';
  }
  function stateCounts(rows) {
    const counts = new Map();
    for (const c of rows) counts.set(stateOf(c), (counts.get(stateOf(c)) || 0) + 1);
    return counts;
  }
  function ring(rows, interactive, active) {
    let angle = 0;
    const point = a => [24 + 19*Math.sin(a),24 - 19*Math.cos(a)].join(" ");
    const arcs = [...stateCounts(rows)].map(([state,count]) => {
      const start = angle;
      angle += Math.PI * 2 * count / rows.length;
      const whole = count === rows.length, tag = whole ? "circle" : "path";
      const shape = whole ? 'cx="24" cy="24" r="19"' : 'd="M ' + point(start) + ' A19 19 0 ' +
        (count > rows.length/2 ? 1 : 0) + ' 1 ' + point(angle) + '"';
      const label = count + " " + state + (interactive ? " - click to " + (active===state ? "clear" : "show") : "");
      const control = interactive ? ' tabindex="0" role="button" data-ring="'+escape(state)+'" aria-pressed="'+(state===active)+'" aria-label="'+escape(label)+'"' : '';
      return '<'+tag+' '+shape+control+' stroke="var(--'+tone(state)+')" stroke-width="6"><title>'+escape(label)+'</title></'+tag+'>';
    }).join("");
    return '<span class="pc-ring"><svg viewBox="0 0 48 48" fill="none" '+(interactive?'role="group" aria-label="Filter host by status"':'aria-hidden="true"')+'>'+arcs+'</svg>'+
      (interactive?'<b>'+rows.length+'</b>':'')+'</span>';
  }
  function component(c) {
    const labels = c.labels || {};
    const project = ["com.docker.compose.project","io.podman.compose.project","io.containers.quadlet.project"]
      .map(k=>labels[k]).find(v=>v && v!=="[redacted]");
    return project || (c.name || "not read").split("-")[0];
  }
  function hostSection(h, single) {
    const all = h.containers, open = single || hostOpen(h), active = ringFilters.get(h.name);
    const grouped = groups.get(h.name) ?? all.length > 12;
    const rows = all.filter(c=>matches(h,c) && (!active || stateOf(c)===active)).sort((a,b)=>priority(a)-priority(b));
    const full = expandedLists.has(h.name), preview = full ? rows : rows.slice(0,8);
    const s = h.sparks || {}, cpu = latest(s.cpu_total), mem = latest(s.used), cap = latest(s.physmem);
    const cores = latest(s.cores);
    const wrap = items => '<div class="pc-list" data-density-mode="'+density+'">'+items.map(c=>card(h,c)).join("")+'</div>';
    let body = "";
    if (open) {
      if (!rows.length) body = empty("No matching containers.");
      else if (grouped) {
        const members = new Map();
        for (const c of rows) {
          const k = component(c);
          if (!members.has(k)) members.set(k,[]);
          members.get(k).push(c);
        }
        for (const [k,items] of members) {
          const visible = full ? items : preview.filter(c=>component(c)===k);
          if (!visible.length) continue;
          const folded = foldedGroups.has(JSON.stringify([h.name,k]));
          body += '<h4><button data-component="'+escape(k)+'" aria-expanded="'+!folded+'">'+
            (folded?'▸ ':'▾ ')+ring(items,false)+' '+escape(k)+' · '+items.length+'</button></h4>';
          if (!folded) body += wrap(visible);
        }
      } else body = wrap(preview);
      if (rows.length>8) body += '<div class="pc-show">'+preview.length+' of '+rows.length+' containers '+
        '<button data-more aria-expanded="'+full+'">'+(full?'Show less ▴':'Show all '+rows.length+' ▾')+'</button></div>';
    }
    const display = (value,unit) => value == null ? "not read" : number(value)+unit;
    const sample = Math.min(...[s.cpu_total,s.used].filter(series=>series?.length).map(series=>series[series.length-1][0]));
    const stale = Number.isFinite(sample) && Date.now()/1000-sample > 120*(doc.settings?.interval || 5);
    const charts = open && (s.cpu_total || s.used) ? chart(h,"Host CPU",[["CPU",s.cpu_total]],100,"%",60,true) +
      chart(h,"Host memory",[["Used",s.used]],cap,"GiB",60,true) : '';
    const counts = [...stateCounts(all)].map(([state,count]) => {
      const label = count + " " + state;
      return '<button class="pc-legend" data-ring="'+escape(state)+'" aria-pressed="'+(state===active)+
        '" title="'+escape(label)+' - click to '+(state===active?'clear':'show')+'">'+escape(label)+'</button>';
    }).join("");

    return '<article class="pc-host" data-section="'+escape(h.name)+'"><div class="pc-hosthead"><h3>'+
      // 1.167.0 field: short host name as the title, the domain small and quiet, the full name in the tooltip
      (single ? hostTitle(h.name) : '<button class="pc-hosttoggle" data-collapse aria-expanded="'+open+'" title="'+escape(h.name)+
        (open?' - click to fold':' - click to open')+'"><span class="pc-chev" aria-hidden="true"></span>'+hostTitle(h.name)+'</button>')+
      '</h3><div class="pc-gauges">'+gauge("CPU",cpu!=null && cores ? number(cpu*cores/100)+' / '+number(cores)+' cores' : display(cpu,"%")+' / 100%',cpu,100)+
      gauge("MEM",display(mem,"")+' / '+display(cap," GiB"),mem,cap)+'</div>'+
      (h.sparks ? '<div class="pc-hostcharts">'+chart(h,"Host CPU · 1 h",[["CPU",s.cpu_total]],100,"%",60,true)+   // 1.165.0 field: the 1-hour charts of the old fleet list
        chart(h,"Host memory · 1 h",[["Used",s.used]],cap,"GiB",60,true)+'</div>' : '')+
      (single?'':button("Open host ↗","host",h.name))+'</div><div class="pc-strip">'+ring(all,true,active)+
      '<span>'+escape(h.health)+(stale?' · Stale PCP sample':'')+(h.partial?' · '+badge("partial",h.partial_reason):'')+'</span>'+(counts || "0 containers")+
      (active?'<button data-clear-ring>Showing: '+escape(active)+' ×</button>':'')+
      (open?'<button data-group aria-pressed="'+grouped+'">Group by component</button>':'')+'</div>'+
      (open ? '<details class="pc-collection"><summary>Collection · Read '+escape(age(h.read_at))+'</summary><small>Next · '+escape(nextRead(h.read_at))+' Berlin</small>'+
        (h.partial?empty(h.partial_reason):'')+(h.pcp?.note?missingPCP(h):'')+
        '<div class="pc-charts">'+charts+'</div>'+empty("Containers · CPU "+(h.cpu || "not read")+" · MEM "+(h.memory || "not read"))+
        usage("Images",h.image_bytes,doc.settings?.images)+usage("Volumes",h.volume_bytes,doc.settings?.volumes)+'</details>'+body:'')+'</article>';
  }
  let span = "1h";
  const historyCache = new Map();
  const colors = ["var(--accent)", "var(--ok)", "var(--warning)", "var(--ink)"];
  const stampText = stamp => new Date(stamp * 1000).toLocaleString("en-GB", {timeZone:"Europe/Berlin"});
  const latest = rows => rows?.length ? rows[rows.length-1][1] : null;
  const number = n => Number(n.toFixed(2)).toLocaleString("en-GB");

  function reading(h, stamp, source) {
    const interval = Number(doc.settings?.interval) || 5;
    const inventory = source === "inventory";
    const readAt = !inventory && h.pcp?.read_at ? h.pcp.read_at*1000 : Date.parse(doc.read_at);
    const mins = Math.max(0, Math.floor((Date.now() - readAt) / 60000));
    const elapsed = mins >= 1440 ? Math.floor(mins/1440) + ' d ago' : mins + ' min ago';
    const origin = inventory ? '<small>From the container inventory, every 5 min</small>' :
      source === "pcp" ? '<small>From the PCP archive</small>' : '';
    return origin + '<small>Read by AAP ' + (Number.isFinite(mins) ? elapsed : 'time unknown') +
      ' (every ' + interval + ' min) · Next read ' + escape(nextRead(doc.read_at)) + ' Berlin' +
      (stamp ? ' · Sample ' + escape(stampText(stamp)) + ' Berlin' : '') + '</small>';
  }
  function chart(h, label, series, limit, unit, step, compact=false, windowEnd=null, duration=3600, lastSample=null, source=null) {
    const available = series.filter(([,rows]) => rows?.length);
    if (!available.length) return '<article class="pc-chart"><b>' + escape(label) + '</b>' + '<small>'+(limit?'Limit '+number(limit)+' '+unit:'Limit unavailable')+'</small>' + empty("Not available") + reading(h,null,source) + '</article>';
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
      '</small>' + (stale?'<small>Stale</small>':'') + reading(h,sample,source) + '</article>';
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
    const entry = {message:"Reading performance history…"};
    historyCache.set(k,entry);
    fetch(base+'api/containers?'+new URLSearchParams({host:h.name,range,instance})).then(async r=>{
      const data = await r.json();
      if (!r.ok || !data.series) throw Error(data.error || "Performance history unavailable.");
      Object.assign(entry,data);
    }).catch(e=>{entry.message=e.message;}).finally(()=>{if(historyCache.get(k)===entry) draw();});
    return entry;
  }
  function performance(h,c) {
    if (!c && (!h.pcp || (h.pcp.note && !h.sparks))) return missingPCP(h);
    const nav = c ? '' : '<nav aria-label="Performance range">'+["1h","24h","7d"].map(r=>
      button((span===r?'● ':'')+r,'range',r)).join('')+'</nav>';
    const data = historyFor(h,c?'1h':span,c?.id || '');
    if (!data.series) return nav+empty(data.message);
    const s = data.series;
    const duration = c ? 3600 : { "1h":3600, "24h":86400, "7d":604800 }[span];
    function graph(label, fields, limit, unit) {
      const series = fields.map(([name,metric])=>[name,s[metric]]);
      const sample = Math.max(0,...fields.map(([,metric])=>data.last_sample?.[metric] || 0));
      return chart(h,label,series,limit,unit,data.step,!!c,data.end,duration,sample,c ? data.source : null);
    }
    if (c) {
      const limit = latest(s.mem_limit) || memoryBytes(String(c.memory || "").split("/")[1]) / 1048576;
      const cpu = graph('Container CPU · 1 h',[['CPU','cpu']],c.cpu_quota_percent || 100*latest(h.sparks?.cores),'%');
      const memory = graph('Container memory · 1 h',[['Used','mem_usage']],limit,'MiB');
      return '<div class="pc-charts">'+cpu+memory+'</div>';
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
    const cards = graph('CPU utilization',[['Total','cpu_total'],['User','user'],['System','sys'],['I/O wait','wait']],100,'%')+
      graph('Memory',[['Used','used'],['Cached','cached'],['Available','available']],latest(s.physmem),'GiB')+
      graph('Load average',[['1 minute','load']],latest(s.cores),'cores')+
      graph('Disk I/O',[['Read','read_bytes'],['Write','write_bytes']],doc.settings.disk_mbps,'MB/s')+
      graph('Network',[['In','in.bytes'],['Out','out.bytes']],doc.settings.network_mbps,'MB/s')+
      '<section><h3>Filesystems</h3>'+(filesystems || empty("Not available"))+'</section>';
    return (h.pcp.note ? missingPCP(h) : '') + nav+'<div class="pc-charts">'+cards+'</div>';
  }
  function fleetShare(lines) {
    const header = root.querySelector("header");
    const button = window.SAPortalCopy.summaryButton("Containers", "Container stacks", lines, location.pathname);
    const previous = header.querySelector(".share-teams");
    if (previous) previous.replaceWith(button); else header.append(button);
  }
  function draw() {
    // Inventory refresh and PCP history can finish while a keyboard user is in a host.
    const focused = document.activeElement;
    const panel = focused?.closest("#pc-fleet,#pc-host-detail");
    const section = focused?.closest("[data-section]");
    const attribute = panel && focused.getAttributeNames().find(a=>a.startsWith("data-"));
    const openCollections = [...root.querySelectorAll(".pc-collection[open]")]
      .map(node=>node.closest("[data-section]").dataset.section);
    render();
    for (const name of openCollections) {
      const collection = root.querySelector('[data-section="'+CSS.escape(name)+'"] .pc-collection');
      if (collection) collection.open = true;
    }
    if (panel && !focused.isConnected) {
      const within = section ? panel.querySelector('[data-section="'+CSS.escape(section.dataset.section)+'"]') : panel;
      const target = attribute ? focused.tagName+'['+attribute+'="'+CSS.escape(focused.getAttribute(attribute))+'"]' :
        (focused.matches("summary") ? "summary" : "");
      if (target) within?.querySelector(target)?.focus({preventScroll:true});
    }
  }
  function render() {
    const all = containers();
    const totals = [["Hosts",doc.hosts.length],["Containers",all.length],
      ["Unhealthy",all.filter(c => c.health === "unhealthy").length],["Exited",all.filter(c => c.state === "exited").length]];
    el("fresh").textContent = doc.message || ('Read ' + age(doc.read_at) + ' · Next scheduled read ' + nextRead(doc.read_at) + ' (Berlin)');
    fleetShare(totals.map(([k,v]) => k + ": " + v).concat(el("fresh").textContent));
    root.querySelector(".pc-tiles").innerHTML = totals.map(([k,v]) => '<div><small>' + k + '</small><strong>' + v + '</strong></div>').join("");
    const filtered = el("user").value || el("state").value || el("search").value;
    const hosts = doc.hosts.filter(h => (!el("host").value || h.name === el("host").value) &&
      (!filtered || h.containers.some(c => matches(h,c)) || (!el("user").value && !el("state").value &&
      h.name.toLowerCase().includes(el("search").value.toLowerCase()))));
    hosts.sort((a,b) => Number(b.containers.some(c=>priority(c)<2)) - Number(a.containers.some(c=>priority(c)<2)));
    root.querySelectorAll("[data-density]").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.density===density)));
    root.querySelectorAll("[data-all]").forEach(b=>{b.hidden=detail;});
    root.querySelector("[data-fleet]").hidden = !detail;
    el("fleet").parentElement.hidden = detail;
    el("host-detail").hidden = !detail;
    el("fleet").innerHTML = detail ? "" : hosts.map(h=>hostSection(h,false)).join("") || empty("No matching hosts.");
    const h = doc.hosts.find(h => h.name === selected);
    if (!h || !detail) { el("host-detail").innerHTML = ""; if (dlg.open) fly(); return; }
    const ownerRows = (h[tab.toLowerCase()] || []).filter(r => !el("user").value || r.owner === el("user").value);
    let list;
    if (tab === "Containers") list = hostSection(h,true);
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
  // Send only row identities and a pane job reference. The portal resolves both.
  function attachAsk() {
    if (!window.askActContainer) return;
    const c = dlg.open && current()[1];
    const visible = () => [...root.querySelectorAll("[data-section], [data-open]")];
    function selection(ids) {
      const positions = new Map();
      for (const host of doc.hosts) {
        positions.set(host.name, positions.size + 1);
        for (const item of host.containers) positions.set(key(host.name, item), positions.size + 1);
      }
      return visible().map((node, i) => {
        const id = node.dataset.open || node.dataset.section;
        ids?.set("R" + (i + 1), id);
        return positions.get(id);
      });
    }
    const row = id => id && visible().find(node => (node.dataset.open || node.dataset.section) === id);
    window.askActContainer(dlg.open ? (c ? focusKey : null) : "fleet", c?.name || "Containers", {
      tools: dlg.open ? dlg.querySelector("header") : root.querySelector(".pc-tools"),
      dialog: dlg.open ? dlg : null, row,
      scope(ids) {
        if (!c) return {description:"visible hosts and containers", read_at:doc.read_at, selection:selection(ids)};
        const action = pane.toLowerCase(), job = jobs.get(focusKey + "/" + action);
        return {description:"this container" + (job?.output ? " and " + pane : ""),
          read_at:doc.read_at, pane:action, job_id:job?.output ? job.id : undefined};
      },
      source(ref, id) {
        if (!c) {
          const target = row(id);
          if (target || !id?.startsWith("[")) return target;
          const [host] = JSON.parse(id);
          const h = doc.hosts.find(h => h.name === host);
          if (h && row(host) && !hostOpen(h)) {
            setOpen(host, true);
            draw();
            return row(id);
          }
          return;
        }
        // Citation navigation must never auto-launch Logs.
        pane = ({"S:logs":"Logs","S:inspect":"Inspect"})[ref] || "Overview";
        fly();
        return pane === "Overview" ? el("title") : el("status");
      }
    });
  }
  attachAsk();
  function available(action, state) {
    if (action === "start") return ["exited","stopped","created"].includes(state);
    return true;
  }
  const actionButton = (a, label) => button(label || a[0].toUpperCase() + a.slice(1), "action", a,
    !doc.allowed.includes("podman_action") || !available(a, current()[1]?.state));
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
          "Restarts":c.restarts,"Created":c.created,"Started":c.started,"Pod":c.pod});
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
    attachAsk();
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
    const actions = '<nav>' + ["start","logs","inspect"]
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
        "Warnings":[h.partial_reason,c.reason,c.reasons,c.warnings].flat().filter(Boolean).join(" · ") || "none",
        "Created":c.created,"Started":c.started,"Stack":c.stack || component(c),"Pod":c.pod,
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
    attachAsk();
  });
  async function launch(action) {
    const [h,c] = current(), id = "podman_action";
    const user = c.owner, k = focusKey;
    if (!doc.allowed.includes(id) || !available(action,c?.state)) return;
    const vars = {target:h.name, podman_user:user, podman_container:c.id, podman_action:action,
      podman_lines:el("lines")?.value || "100"};
    if (!/^(?:[1-9][0-9]{0,2}|1000)$/.test(vars.podman_lines)) { el("lines")?.reportValidity(); return; }
    const question = "Runs AAP job '" + (doc.templates?.[id] || "Podman - container action") + "' on " + h.name + " as " + user +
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
    const b = e.target.closest("button,[data-ring]"); if (!b) return;
    const section = b.closest("[data-section]"), name = section?.dataset.section;
    const h = doc.hosts.find(h=>h.name===name);
    const control = ["density","all","collapse","more","group","component","ring","clearRing","fleet"].find(attr=>attr in b.dataset);
    if (control) {
      let selector = "[data-"+control+"]";
      if (control==="density") { density=b.dataset.density; selector='[data-density="'+density+'"]'; }
      if (control==="fleet") { detail=false; selector='[data-host="'+CSS.escape(selected)+'"]'; }
      if (control==="all") {
        for (const node of el("fleet").querySelectorAll("[data-section]")) setOpen(node.dataset.section,b.dataset.all==="expand");
        selector='[data-all="'+b.dataset.all+'"]';
      }
      if (control==="collapse") setOpen(name,!hostOpen(h));
      if (control==="more") {
        if (expandedLists.has(name)) expandedLists.delete(name);
        else expandedLists.add(name);
      }
      if (control==="component") {
        const k = JSON.stringify([name,b.dataset.component]);
        if (foldedGroups.has(k)) foldedGroups.delete(k);
        else foldedGroups.add(k);
        selector='[data-component="'+CSS.escape(b.dataset.component)+'"]';
      }
      if (control==="group") groups.set(name,!(groups.get(name) ?? h.containers.length>12));
      if (control==="ring" || control==="clearRing") {
        const state = b.dataset.ring || ringFilters.get(name);
        if (ringFilters.get(name)===state) ringFilters.delete(name); else ringFilters.set(name,state);
        setOpen(name,true);
        selector=(b.matches('button[data-ring]')?'button':'svg ')+'[data-ring="'+CSS.escape(state)+'"]';
      }
      draw();
      root.querySelector((section?'[data-section="'+CSS.escape(name)+'"] ':'')+selector)?.focus();
      return;
    }
    const d = b.dataset;
    if ("close" in d) dlg.close();
    if (d.host) { selected = d.host; detail = true; tab = "Containers"; draw(); root.querySelector("[data-fleet]").focus(); }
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
  root.addEventListener("keydown", e => {
    if (e.target.matches("svg [data-ring]") && ["Enter"," "].includes(e.key)) {
      e.preventDefault();
      e.target.dispatchEvent(new MouseEvent("click",{bubbles:true}));
    }
  });
  dlg.addEventListener("input", e => {
    if (e.target.id === "pc-lines") logLines.set(focusKey,e.target.value);
  });
  dlg.addEventListener("click", e => {
    if (e.target === dlg && e.clientX < dlg.getBoundingClientRect().left) dlg.close();
  });
  root.querySelector(".pc-filters").addEventListener("input", e => { if (e.target===el("host")) detail=false; draw(); });
  addEventListener("hashchange", reopen);
  function inventoryNote(message, code) {
    previous = "";
    if (dlg.open) dlg.close();
    root.classList.add("b-empty");
    const text = (code ? code + " - " : "") + message, shown = root.querySelector(".b-inventory .b-inventory-msg");
    if (shown) { shown.textContent = text; return; }   // same card on every refresh: an open Feedback form stays
    const card = document.createElement("section"), heading = document.createElement("h1");
    card.className = "card panel b-inventory";
    card.setAttribute("role", "status");
    heading.textContent = "Containers";
    const head = document.createElement("div"), feedback = document.createElement("div");
    head.className = "pc-head-top";
    feedback.className = "pc-head-actions";
    head.append(heading, feedback);
    if (window.SAOpsFeedback && typeof window.SAOpsFeedback.mount === "function") {
      window.SAOpsFeedback.mount(feedback, root, {btnClass: ""});
    }
    const next = document.createElement("p");
    next.textContent = "What to do - Check the report database reader and the last Podman inventory run.";
    const docs = document.createElement("a"), actions = document.createElement("a");
    docs.href = base + "docs";
    docs.textContent = "Docs";
    actions.href = base + (document.body.dataset.start === "1" ? "actions" : "") + "?q=container";
    actions.textContent = "Find container actions";
    const msg = document.createElement("span");
    msg.className = "b-inventory-msg";
    msg.textContent = text;
    card.append(head, msg, next, docs, " · ", actions);
    root.querySelector(".b-inventory")?.remove();
    root.append(card);
  }
  async function refresh() {
    try {
      const res = await fetch(base + "api/containers"), data = await res.json();
      if (!res.ok || !data.hosts?.length) {
        inventoryNote(data.error || data.message || "No container inventory yet.", data.code || "HTTP " + res.status);
        return;
      }
      root.classList.remove("b-empty");
      root.querySelector(".b-inventory")?.remove();
      const signature = JSON.stringify(data);
      if (signature !== previous) { historyCache.clear(); doc = data; previous = signature; filterOptions(); draw(); reopen(); }
      else if (doc.read_at && !dlg.open) draw();
    } catch (e) {
      inventoryNote(e.message, "Inventory refresh failed");
    } finally {
      setTimeout(refresh,45000);
    }
  }
  refresh();
})();
