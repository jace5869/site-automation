/* Ticket insights. Keep record data in text nodes and selections in the address. */
(() => {
  'use strict';
  const app = document.getElementById('ins-app');
  const tabs = {overview:'Overview', queue:'Action queue', perf:'Performance', demand:'Demand & improvement', teams:'Teams'};
  const labels = {scope:'Scope', period:'Period', cmp:'Compare', type:'Ticket type', priority:'Priority',
    state:'State', category:'Category', sla:'SLA status', reason:'Reason', age:'Age', left:'Time left', group:'Group',
    assignment:'Assignment', hold:'Hold reason', sort:'Sort by'};
  const names = {response:'Response met', resolution:'Resolution met', respond_h:'Time to respond', resolve_h:'Time to resolve',
    incidents:'Incidents opened', requests:'Requests opened', open:'Open now', repeat:'Came back',
    outcomes:'Incident outcomes', success:'Changes successful', opened:'Opened', completed:'Completed', backlog:'Backlog'};
  const targets = {response:90, resolution:95};
  const fmt = n => n == null ? '—' : n.toLocaleString();
  const fixed = n => n.toLocaleString(undefined,{minimumFractionDigits:1,maximumFractionDigits:1});
  const stateName = v => ({1:'New',2:'In progress',3:'On hold',6:'Resolved',7:'Closed',8:'Canceled'})[v]
    || (/^-?\d+$/.test(v)?'Other state':v);
  const bar = document.querySelector?.('.appbar');
  const filterSize = bar && new ResizeObserver(([entry])=>{
    app.style.setProperty('--filter-height',entry.target.offsetHeight+'px');
  });
  if (bar) {
    const measure = () => app.style.setProperty('--header-height',Math.ceil(bar.getBoundingClientRect().height)+'px');
    measure();
    new ResizeObserver(measure).observe(bar);
  }
  const el = (tag, cls, ...children) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    n.append(...children);
    return n;
  };
  const div = (cls,...args) => el('div',cls,...args);
  const count = n => el('span','icount',fmt(n));
  const btn = (label, fn, cls='', ...more) => {
    const b = el('button',cls,label,...more);
    b.type = 'button';
    b.addEventListener('click',fn);
    return b;
  };
  function section(title, desc, content, action='', cls='ibox') {
    return el('section',cls,div('ihead',div('',el('h2','',title),el('p','',desc)),action),content);
  }
  function table(headers, rows, cls='') {
    return el('table',cls,el('thead','',el('tr','',...headers.map(h=>el('th','',h)))),
      el('tbody','',...rows.map(row=>el('tr','',...row.map(cell=>el('td','',cell))))));
  }
  function svg(tag, attrs, ...children) {
    const s = document.createElementNS('http://www.w3.org/2000/svg',tag);
    for (const [k,v] of Object.entries(attrs)) s.setAttribute(k,v);
    s.append(...children);
    return s;
  }
  let d, q, org, reasons, choices, view, request;
  const get = k => q.get(k) || '';
  const label = id => org.get(id)?.name || 'Unmapped';
  function pathLabel(id) {
    const path = org.get(id)?.line.slice(1).map(label) || [];
    return path.length>3?[path[0],'…',...path.slice(-2)].join(' › '):path.join(' › ')||label(id);
  }
  function groupName(id, drillable=false) {
    const name = el('span','igroupname',pathLabel(id)+(drillable?' ›':''));
    name.title = org.get(id)?.path || label(id);
    return name;
  }
  const level = id => id==='all'?'All':id.startsWith('g')?'Group':org.get(id).line.length===2?'Site':'Unit';
  function go(changes, reset=false) {
    const next = new URLSearchParams(reset ? '' : location.search);
    if (!('page' in changes)) next.delete('page');
    if ('scope' in changes) next.delete('star');
    if (!('part' in changes)) {
      next.delete('part');
      next.delete('list');
    }
    if (!('pg' in changes)) next.delete('pg');
    for (const [k,v] of Object.entries(changes)) {
      next.delete(k);
      for (const value of [].concat(v)) if (value) next.append(k,value);
    }
    history.pushState(null,'',location.pathname+'?'+next);
    load();
  }
  function dialog(title, cls='') {
    const box = el('dialog',cls);
    box.setAttribute('aria-label',title);
    box.append(div('ihead',el('h2','',title),btn('×',()=>box.close(),'itext')));
    box.onclose = () => box.remove();
    app.append(box);
    box.showModal();
    return box;
  }
  const memory = {};
  function saved(key, value) {
    const name = 'portal.insights.'+key;
    if (value) memory[key] = value;
    try {
      if (value) localStorage.setItem(name,JSON.stringify(value));
      else if (!memory[key]) memory[key] = JSON.parse(localStorage.getItem(name));
    } catch { /* Storage can be disabled. */ }
    return Array.isArray(memory[key]) ? memory[key].filter(id=>org.has(id)) : [];
  }
  function choose(id) {
    saved('recent',[id,...saved('recent').filter(x=>x!==id)].slice(0,5));
    go({scope:id==='all'?'':id,group:''});
  }
  function picker(sibling, anchor=app.querySelector('.ifield button')) {
    const box = dialog(sibling?'Switch '+level(sibling).toLowerCase():'Choose scope','ipicker istill');
    const input = el('input'), list = div('ipicklist');
    input.type = 'search';
    input.placeholder = 'Find a site, unit or group…';
    box.append(input,list);
    function position() {
      const rect = anchor.getBoundingClientRect();
      box.style.left = Math.max(8,Math.min(rect.left,innerWidth-box.offsetWidth-12))+'px';
      box.style.top = Math.max(8,Math.min(rect.bottom+5,innerHeight*.45))+'px';
    }
    position();
    window.addEventListener('resize',position);
    box.addEventListener('close',()=>window.removeEventListener('resize',position));
    const children = new Map(), expanded = new Set(org.get(d.scope).line);
    for (const [id,n] of org) {
      if (!children.has(n.parent)) children.set(n.parent,[]);
      children.get(n.parent).push(id);
    }
    const ids = sibling?children.get(org.get(sibling).parent):[...org.keys()];
    function draw() {
      list.replaceChildren();
      const pins = saved('pins'), terms = input.value.toLowerCase().trim().split(/\s+/).filter(Boolean);
      function highlight(text, tag, cls='') {
        const node = el(tag,cls);
        const lower = text.toLowerCase();
        for (let i=0;i<text.length;) {
          const term = terms.find(t=>lower.startsWith(t,i));
          if (term) {
            node.append(el('mark','',text.slice(i,i+term.length)));
            i += term.length;
          } else {
            const start = i++;
            while (i<text.length && !terms.some(t=>lower.startsWith(t,i))) i++;
            node.append(text.slice(start,i));
          }
        }
        return node;
      }
      function add(id, tree=false) {
        const n = org.get(id), pinned = pins.includes(id);
        const star = btn(pinned?'★':'☆',()=>{
          saved('pins',pinned?pins.filter(x=>x!==id):[...pins,id]);
          draw();
        },'itext');
        star.dataset.pin = id;
        star.title = (pinned?'Unpin ':'Pin ')+n.name;
        star.setAttribute('aria-pressed',String(pinned));
        const name = highlight(n.name,'span','ipickname');
        if (!tree && n.line.length>2) name.append(highlight(n.line.slice(1,-1).map(label).join(' › '),'small'));
        const pick = btn(name,()=>choose(id),'ipickitem'+(id===d.scope?' chosen':''),
          el('span','ilevel',level(id)),count(n.n));
        pick.title = n.path;
        const row = div('ipickrow',star,pick);
        list.append(row);
        if (!tree) return;
        row.style.setProperty('--depth',Math.min(7,n.line.length-1));
        if (!children.has(id)) return;
        const open = expanded.has(id);
        const toggle = btn(open?'⌄':'›',()=>{
          if (open) expanded.delete(id); else expanded.add(id);
          draw();
        },'itext');
        toggle.title = (open?'Collapse ':'Expand ')+n.name;
        toggle.setAttribute('aria-expanded',String(open));
        row.append(toggle);
        if (open) children.get(id).forEach(child=>add(child,true));
      }
      function group(title,values) {
        if (!values.length) return;
        list.append(el('h3','',title+' · '+values.length));
        values.forEach(id=>add(id));
      }
      if (!terms.length && !sibling) {
        group('Pinned',pins);
        group('Recent',saved('recent'));
        list.append(el('h3','','Browse by site'));
        add('all',true);
      } else group(sibling?'Siblings':'Matches',ids.filter(id=>terms.every(t=>org.get(id).path.toLowerCase().includes(t))));
      if (!list.childElementCount) list.append('No matching groups');
    }
    input.oninput = draw;
    box.onkeydown = e => {
      const items = [...list.querySelectorAll('.ipickitem')];
      const i = items.indexOf(document.activeElement);
      if (e.key==='Enter' && e.target===input) items[0]?.click();
      if (['ArrowDown','ArrowUp'].includes(e.key)) {
        e.preventDefault();
        items[Math.max(0,Math.min(items.length-1,i+(e.key==='ArrowDown'?1:-1)))]?.focus();
      }
    };
    draw();
    input.focus();
  }
  function field(key) {
    const wrap = el('label','ifield',labels[key]);
    if (key==='scope') {
      const button = btn(el('span','cut',label(d.scope)),()=>picker(),'','⌄');
      button.title = org.get(d.scope).path;
      wrap.append(button);
      return wrap;
    }
    const select = el('select');
    for (const [v,name] of choices[key]) {
      const option = el('option','',name);
      option.value = v;
      option.selected = v===get(key);
      select.append(option);
    }
    select.title = key==='group' && org.has(get(key))?org.get(get(key)).path:choices[key].find(([v])=>v===get(key))?.[1] || choices[key][0]?.[1] || '';
    select.onchange = () => go({[key]:select.value});
    wrap.append(select);
    return wrap;
  }
  function navigation() {
    const nav = el('nav','itabs');
    for (const [key,title] of Object.entries(tabs)) {
      const b = btn(title,()=>go({view:key,reason:'',age:'',group:'',left:'',hold:'',assignment:'',sort:''}));
      if (key===view) b.setAttribute('aria-current','page');
      if (key==='overview' && d.figures) b.append(count(d.figures.opened));
      if (key==='queue' && d.figures) b.append(count(d.total));
      nav.append(b);
    }
    return nav;
  }
  function launch(title) {
    if (!app.dataset.launch) return '';
    const link = el('a','btn',title+' ↗');
    link.href = app.dataset.launch;
    return link;
  }
  function pageFeedback() {
    if (window.SAOpsFeedback && typeof window.SAOpsFeedback.button === 'function') {
      return window.SAOpsFeedback.button(app, {btnClass:''});
    }
    if (typeof app.hasAttribute === 'function' && app.hasAttribute('data-ops-feedback')) {
      const slot = el('span','ops-fb-slot');
      slot.setAttribute('data-ops-fb-from','ins-app');
      slot.setAttribute('data-ops-feedback-btn','');
      return slot;
    }
    return '';
  }
  function header() {
    const crumbs = div('irow crumbs'), line = org.get(d.scope).line;
    const middle = div('imiddle');
    line.forEach((id,i)=>{
      const swap = btn('⌄',()=>picker(id,swap),'itext');
      swap.dataset.menu = id;
      swap.title = 'Switch '+label(id);
      const up = btn(el('span','cut',label(id)),()=>choose(id),'itext');
      up.title = org.get(id).path;
      const crumb = div('icrumb',i?'›':'',up,i?swap:'');
      if (line.length>4 && i===2) {
        const more = btn('› …',()=>crumbs.classList.add('ireveal'),'itext');
        more.dataset.middle = '';
        more.title = line.slice(2,-2).map(label).join(' › ');
        crumbs.append(more,middle);
      }
      (i>=2 && i<line.length-2?middle:crumbs).append(crumb);
    });
    const freshness = div('irow crumbs');
    const sources = view==='queue'?['queue']:['full','queue'];
    if (sources.some(k=>d[k].stale)) freshness.append(el('span','iwarn','SA-PINS-03 · Stale'));
    const zone = d[sources[0]].zone;
    const checked = new Date().toLocaleTimeString('en-GB',{timeZone:zone,hour:'2-digit',minute:'2-digit'});
    freshness.append(el('span','','Checked '+checked+' '+zone+' –'));
    for (const key of sources) {
      const f = d[key];
      const age = f.age>=24?Math.floor(f.age/24)+' d':f.age+' h';
      freshness.append(el('span','',(key==='queue'?'Queue':'Full')+' data from '+f.read+(f.stale?' (stale) · '+age+' old':'')));
    }
    freshness.append(el('span','','Checks every minute · Pauses during interaction'));
    const actions = div('irow',btn('⧉ Copy link',async e=>{
      const b = e.currentTarget;
      try { await navigator.clipboard.writeText(location.href); b.textContent='Copied'; }
      catch { b.textContent='Copy the address bar link'; }
    }));
    actions.append(launch('Refresh now'));
    const fb = pageFeedback();
    if (fb) actions.append(fb);
    const filters = div('ifields',...Object.keys(labels).slice(0,8).map(field));
    const results = div('irow iresults',el('strong','',fmt(d.figures.opened)+(d.figures.opened===1?' ticket':' tickets')+' in period · '+fmt(d.figures.open)+' open now'),
      el('span','',d.period.title));
    for (const [k,v] of q) {
      if (!Object.hasOwn(labels,k)) continue;
      const text = k==='scope'?label(d.scope):k==='state'?stateName(v):choices[k]?.find(x=>x[0]===v)?.[1] || v;
      const chip = btn(el('span','cut',labels[k]+' · '+text),()=>go({[k]:q.getAll(k).filter(x=>x!==v)}),'ipill chosen','×');
      chip.title = k==='scope'?org.get(d.scope).path:text;
      results.append(chip);
    }
    results.append(btn('Clear all',()=>go({view},true),'itext'));
    app.replaceChildren(navigation(),div('ihead',div('',el('h1','','Ticket insights'),crumbs),actions),freshness,div('ibar ibox',filters,results));
    if (filterSize) {
      filterSize.disconnect();
      filterSize.observe(app.querySelector('.ibar'));
    }
    if (!d.figures.opened && !d.figures.completed && !d.figures.open && !d.total && !Object.keys(d.figures.changes).length && view==='overview') {
      app.append(div('iempty','No matching tickets. Change a filter or ',btn('Clear all',()=>go({view},true))));
      return false;
    }
    if (!d.risk) app.append(div('iwarn','SA-PINS-06 · Running SLAs not measured · Breached and Due soon are unavailable.'));
    return true;
  }
  function value(f,k) {
    if (k==='outcomes') return f.resolved?fixed(100*(f.outcomes.Fixed||0)/f.resolved)+'% Fixed':'—';
    if (f[k]==null) return '—';
    if (targets[k] || ['success','repeat'].includes(k)) return fixed(f[k])+'%';
    return k.endsWith('_h')?fixed(f[k])+' h':fmt(f[k]);
  }
  const mix = counts => Object.entries(counts).map(([k,n])=>k+' '+fmt(n)).join(' · ');
  function note(f,k) {
    if (targets[k]) {
      const [met,n,left] = f[k+'_counts'];
      return 'Met '+fmt(met)+' of '+fmt(n)+' · '+fmt(left)+' left out';
    }
    if (k.endsWith('_h')) return 'Median · p90 '+(f[k+'_p90']==null?'—':fixed(f[k+'_p90'])+' h')+(k.indexOf('resolve')===0?' · elapsed hours, incidents':' · business hours');
    if (k==='outcomes') return fmt(f.resolved)+' resolved · '+fmt(f.outcomes.Unclassified||0)+' unclassified';
    if (k==='success') return mix(f.changes) || 'No completed changes';
    if (k==='open') return 'Now · full snapshot';
    if (k==='repeat') return 'Within '+d.repeat+' days of resolution';
    return '';
  }
  const teams = () => Object.entries(d.teams).sort((a,b)=>b[1].opened-a[1].opened);
  function drill(k) {
    const box = dialog(names[k]);
    box.append(div('isummary',el('strong','',value(d.figures,k)),note(d.figures,k)));
    if (k==='outcomes') box.append(el('p','',mix(d.figures.outcomes)));
    const children = teams();
    for (const [name,rows] of [[children.length?level(children[0][0]):'Group',children],['Priority',Object.entries(d.priorities)]]) {
      box.append(el('h3','',name),el('p','',name==='Priority'?'By ticket priority.':'Next level below this scope.'));
      box.append(rows.length?table([name,names[k],'Detail'],rows.map(([id,f])=>[
        name==='Priority'?(id==='?'?'Unknown':'P'+id):btn(groupName(id,true),()=>choose(id),'itext'),value(f,k),note(f,k)])):'No matching rows');
    }
  }
  function spark(k,history=d.history) {
    const target = targets[k], x = i=>5+30*i;
    const values = history.map(row=>row[k==='response'?1:2]).filter(n=>n!=null);
    if (!values.length) return el('small','','No measured months');
    const low = Math.min(target-1,...values), high = Math.max(target+1,...values);
    const y = n=>50-44*(n-low)/(high-low);
    const s = svg('svg',{class:'ispark',viewBox:'0 0 340 56',preserveAspectRatio:'none',role:'img','aria-label':'12 months · '+names[k]});
    s.append(svg('path',{d:'M0 '+y(target)+'h340',stroke:'var(--muted)','stroke-dasharray':'4 3'}));
    let last = null;
    history.forEach(([month,r,sla],i)=>{
      const n = k==='response'?r:sla;
      if (n!=null) {
        if (last!=null) s.append(svg('line',{x1:x(i-1),y1:y(last),x2:x(i),y2:y(n),stroke:'var(--accent)','stroke-width':2}));
        s.append(svg('circle',{cx:x(i),cy:y(n),r:2.5,fill:'var(--accent)'},svg('title',{},month+' · '+fixed(n)+'%')));
      }
      last = n;
    });
    return s;
  }
  function comparison(k) {
    if (!d.prior || d.prior[k]==null || d.figures[k]==null) return 'No comparison';
    const delta = Math.round(10*(d.figures[k]-d.prior[k]))/10;
    return (delta===0?'→ Unchanged':(delta>0?'↑ Up ':'↓ Down ')+fixed(Math.abs(delta))+' pts')+' vs previous period';
  }
  function ageSpark(k) {
    const bins = d.ages[k] || Array(6).fill(0);
    const max = Math.max(1,...bins);
    const chart = svg('svg',{class:'iages',viewBox:'0 0 120 30',role:'img','aria-label':'Tickets by age in weeks'});
    bins.forEach((v,i)=>{
      const h = 26*v/max;
      chart.append(svg('rect',{x:20*i+2,y:28-h,width:16,height:h,fill:'currentColor'},
        svg('title',{},(i===5?'35+':7*i+'–'+(7*i+6))+' days · '+fmt(v))));
    });
    return chart;
  }
  function overview() {
    const cards = div('ikpis'), attention = div('iattention');
    for (const [k,title] of Object.entries(names).slice(0,10)) {
      const f = d.figures;
      const card = btn(el('span','iktop',title,el('b','','↗')),()=>drill(k),'ibox ikpi',
        el('strong','',value(f,k)),el('span','',note(f,k)));
      if (targets[k]) {
        const met = f[k]>=targets[k];
        card.append(el('span',f[k]==null?'':met?'igood':'ibad',
          (f[k]==null?'Not measured · ':met?'At or above ':'Below ')+'target '+targets[k]+'%'),
          el('span','',comparison(k)),svg('svg',{class:'igauge',viewBox:'0 0 100 8',preserveAspectRatio:'none'},
          svg('rect',{width:100,height:5,y:2,fill:'var(--line)'}),
          svg('rect',{width:f[k]||0,height:5,y:2,fill:f[k]>=targets[k]?'var(--ok)':'var(--warning)'}),
          svg('path',{d:'M'+targets[k]+' 0v8',stroke:'var(--ink)'})),
          el('span','','12 months · ┄ target '+targets[k]+'%'),spark(k));
      }
      if (d.prior && !targets[k] && k!=='open') card.append(el('small','','Previous · '+value(d.prior,k)));
      cards.append(card);
    }
    for (const [k,title] of Object.entries(reasons)) {
      const missing = !d.risk && ['breached','due'].includes(k);
      const b = btn(el('span','',title,el('b','','›')),()=>go({view:'queue',reason:k,group:'',left:'',age:''}),
        k==='breached'?'icrit':k==='due'?'iwarn':'',el('strong','',missing?'—':fmt(d.reasons[k]||0)));
      b.disabled = missing;
      if (!missing) b.append(ageSpark(k));
      attention.append(b);
    }
    const f = d.figures, net = f.opened-f.completed;
    const summary = div('',
      el('p','',fmt(f.opened)+' opened and '+fmt(f.completed)+' completed. '+
        (net===0?'Volumes balanced.':fmt(Math.abs(net))+(net>0?' more opened than completed.':' more completed than opened.'))),
      ...Object.keys(targets).map(k=>el('p','',names[k]+' · '+value(f,k)+' · '+comparison(k))));
    const sections = [
      ['glance',section('At a glance','Selected period unless marked now. Open a card for its breakdown.',cards,'','iglance'),10],
      ['attention',section('Needs attention now','Current queue · reasons overlap. Bars show age by week, from under 7 days to 35+ days.',attention,
        btn('View queue ›',()=>go({view:'queue'}),'itext')),d.total],
      ['period',section('What the period says',d.period.title,summary)],
      ['trends',trend(),d.trend.length],
      ['teams',side(),teams().length],
      ['method',section('How this was made','Source and timing',div('',
        el('p','','Opened counts incidents and requests created in the period. SLA rates use measured completions, including earlier arrivals. Missing measurements are left out.'),
        el('p','','Time to respond uses business hours; time to resolve uses elapsed hours (incidents), as the report. Half finished within the median and 90% within p90. The full snapshot supplies Open now. The action queue may have a newer read time.')))]
    ];
    showSections(sections);
  }
  function showSections(sections) {
    const jump = el('nav','irow ijump',el('strong','','On this tab'));
    app.append(jump);
    for (const [id,node,n] of sections) {
      node.id = 'ins-'+id;
      const title = node.querySelector('h2');
      jump.append(btn(title.textContent,()=>node.scrollIntoView(),'ipill',n==null?'':count(n)));
      if (n!=null) title.append(count(n));
      app.append(node);
    }
  }
  const percent = n=>n==null?'—':fmt(n)+'%';
  const duration = n=>n==null?'—':fmt(n)+' h';
  const sub = (title,caption)=>div('',el('strong','',title),el('small','',caption));
  const empty = (what='matching tickets')=>div('iempty','No '+what+'. Check the filters or run ServiceNow - ticket insights in full mode.');
  const heading = title=>el('h3','',title);
  const medal = i=>el('span','imedal place'+i,['1st','2nd','3rd'][i]||fmt(i+1));
  function meter(n,max=100,target=null) {
    if (n==null) return '—';
    const bar = svg('svg',{class:'imini',viewBox:'0 0 100 8',preserveAspectRatio:'none','aria-hidden':'true'},
      svg('rect',{width:100,height:6,rx:2,fill:'var(--edge)'}),
      svg('rect',{width:100*n/(max||1),height:6,rx:2,fill:'var(--accent)'}));
    if (target!=null) bar.append(svg('path',{d:'M'+target+' 0v8',stroke:'var(--ink)','stroke-width':2}));
    return div('',max===100?percent(n):fmt(n),bar);
  }
  function listing(key,headers,rows,missing,cls='') {
    if (!rows.length) return empty(missing);
    const [page,total] = d.detail.pages[key]||[1,rows.length];
    const box = div('',table(headers,rows,cls));
    if (total>25 && d.detail.pages[key]) {
      const turn = step=>go({list:key,part:page+step});
      box.append(div('irow ipaging',page>1?btn('‹ Previous',()=>turn(-1)):'',
        'Page '+page+' of '+Math.ceil(total/25)+' · '+fmt(total),page*25<total?btn('Next ›',()=>turn(1)):''));
    }
    return box;
  }
  function leadership(s) {
    const headers = title=>[title,'Response · hours & met %','Resolution · hours & met %'];
    function row(id,f,title) {
      return [title,...Object.keys(targets).map(k=>{
        if (!f) return '—';
        const [met,n,left] = f[k+'_counts'];
        const h = k==='response'?'respond_h':'resolve_h';
        const before = s.prior[id]?.[k];
        const diff = before==null||f[k]==null?'':fixed(f[k]-before)+' pts';
        return div('isla',div('',meter(f[k],100,targets[k]),el('small','','Target '+targets[k]+'%'),el('small','',diff)),
          sub(fmt(met)+' / '+fmt(n-met),'Met / missed · '+fmt(left)+' left out'),
          sub(duration(f[h]),'P50 · P90 '+duration(f[h+'_p90'])),spark(k,s.history[id]||[]));
      })];
    }
    const priorities = [1,2,3,4,5].map(i=>{
      const p = s.prio.find(x=>String(x.value)===String(i));
      return row(i,d.priorities[i],sub('P'+i,p?.target_h!=null||p?.resp_target_h!=null?
        'Targets '+duration(p.resp_target_h)+' / '+duration(p.target_h):''));
    });
    const children = div(''), find = el('input');
    find.type = 'search';
    find.placeholder = 'Find a unit or group…';
    find.setAttribute('aria-label',find.placeholder);
    function draw(page=0) {
      const matches = teams().filter(([id])=>org.get(id).path.toLowerCase().includes(find.value.toLowerCase()));
      children.replaceChildren(matches.length?table(headers('Next level'),matches.slice(page*10,page*10+10)
        .map(([id,f])=>row(id,f,btn(groupName(id,true),()=>choose(id),'itext'))),'ileader'):empty('matching groups'),
        matches.length>10?div('irow ipaging',page?btn('‹ Previous',()=>draw(page-1)):'',
          'Page '+(page+1)+' of '+Math.ceil(matches.length/10),matches.length>(page+1)*10?btn('Next ›',()=>draw(page+1)):''):'');
    }
    find.oninput = ()=>draw();
    draw();
    const status = n=>n==null?'—':n?'Met':el('strong','icrit','Missed');
    const clocks = div('irow iclockswitch');
    const setClock = key=>{
      box.className = 'ileadership ion-'+key;
      clocks.replaceChildren(...['response','resolution'].map(k=>btn(k==='response'?'Response':'Resolution',
        ()=>setClock(k),k===key?'chosen':'')));
    };
    const box = div('',div('irow',...['','incident','request'].map((type,i)=>btn(['All','Incidents','Requests'][i],
      ()=>go({type}),get('type')===type?'chosen':'')),clocks),
      heading('By priority'),table(headers('Priority'),priorities,'ileader'),
      teams().length?div('',heading('By unit or group'),find,children):'',
      heading('Breached · completed tickets'),
      btn('Open breaches in Action queue ›',()=>go({view:'queue',reason:'breached',sla:''}),'itext'),
      listing('breaches',['Ticket','Priority','Group','Response','Resolution','Done (UTC)'],
        s.breaches.map(([number,p,id,r,f,date])=>[number,p?'P'+p:'—',btn(groupName(id,true),()=>choose(id),'itext'),status(r),status(f),date]),'missed SLAs'));
    setClock('response');
    return box;
  }
  function performance(s,add) {
    const {matrix:m,hold,hops,codes,lifecycle:l,aging:a,changes:c,ctasks:t} = s;
    add('response','Response and resolution',d.figures.completed,
      'Measured completions · response in business hours, resolution in elapsed hours for incidents. Lines show 12 months of available ticket data against the target.',leadership(s));
    add('severity','Severity',m.checked,'Incidents opened by priority. The matrix checks impact and urgency.',
      div('',el('p','',fmt(m.off)+' outside the matrix · '+m.higher+' higher · '+m.lower+' lower'),
        listing('', ['Priority','Opened','Median','Response','Resolution','No target'],s.prio.map(p=>
          [p.label,p.count,duration(p.median_h),percent(p.resp),percent(p.sla),p.no_slo])),
        heading('P1 and P2'),listing('majors',['Ticket','Priority','Opened','Group','Elapsed','Change or problem'],
          s.majors.map(x=>[x.number,x.priority,x.opened,x.group||'—',duration(x.hours),x.change||x.problem||'—']),'major incidents')));
    add('vip','VIP tickets',s.vip?.total,'Small tiers show counts only. Times and SLA results use completions.',
      div('',listing('', ['Tier','Incidents','Requests','Open','Response','Resolution','Median'],(s.vip?.rows||[]).map(x=>
        [x.label,x.incidents,x.requests,x.open,percent(x.resp),percent(x.resol),duration(x.median_h)]),'VIP data. Enable servicenow_insights_vip_fields'),
        ...(s.vip?.defs||[]).filter(tier=>tier.rows.length).map(tier=>el('details','',
          el('summary','',tier.label+' · SLA definitions ›'),listing('', ['Name','Kind','Tickets','Met','Missed','Rate','Median'],
            tier.rows.map(x=>[x.name,x.kind,x.tickets,x.met,x.missed,percent(x.pct),duration(x.median_h)]))))));
    add('process','Hops, on hold and codes',hold.open,'Hops exclude first assignment. Hold status comes from the full read, even for earlier periods. Codes use resolutions in the period.',
      div('',div('istats',sub(hops.open,'Open over '+hops.limit+' hops'),sub(hold.late_n,'Awaiting caller over '+hold.caller_days+' business days'),
        sub(hold.no_reason,'No hold reason · '+hold.unknown+' ages unknown'),sub(s.closure.count,'Resolved over '+s.closure.days+' days ago, still unclosed')),
        heading('On hold'),listing('hold', ['Ticket','Reason','Group','Since','Business days'],hold.rows.map(x=>
          [x.number,x.reason,x.group||'—',x.since||'—',x.late?el('strong','icrit',fmt(x.days)):fmt(x.days)]),'current holds'),
        heading('Over the hop limit'),listing('hops', ['Ticket','Group','Priority','Hops','Age (days)'],hops.rows.map(x=>
          [x.number,x.group||'—',x.priority,x.hops,x.age]),'excessive transfers'),heading('Resolution codes to review'),mix(codes.counts)));
    add('outcomes','How incidents ended',codes.resolved,'Close codes, reopen counts and repeat incidents among resolutions.',
      div('',div('istats',sub(percent(s.reopen[0]),fmt(codes.reopened)+' reopened'),sub(percent(s.reopen7.pct),'Reopened within 7 days'),
        sub(percent(s.came_back[0]),'Came back within '+d.repeat+' days'),sub(percent(s.outcomes.unable[0]),'Unable to resolve'),
        s.fcr?sub(percent(s.fcr.now),'First contact'):''),
        listing('', ['Code','Tickets','Outcome','Rule'],s.outcomes.codes,'resolution codes')));
    add('states','Time in each state',l.n,'Average elapsed hours for resolved incidents with state history. The last column runs from resolution to closure.',
      listing('', ['Group','Measured','New','In progress','On hold','Resolved'],l.by_group.map(x=>
        [x.group,x.n,...['new','progress','hold','resolved'].map(k=>duration(x[k]))]),'state history. Enable incident state metrics'));
    add('aging','Backlog age and flow',d.figures.backlog,'Open incidents and requests at period end by business days since opening. Groups with the oldest work appear first.',
      table(['Group','Open',...a.buckets],[['Total',d.figures.backlog,...a.total],...a.by_group.map(x=>[x.group,x.open,...x.counts])]));
    const pace = div('');
    function showPace(page=0) {
      const units = [['all',d.figures],...teams()];
      const rows = units.slice(10*page,10*(page+1)).map(([id,f])=>{
        const net = f.completed-f.opened;
        const weeks = Math.ceil(f.backlog*(d.period.b-d.period.a)/(604800*net));
        return [id==='all'?'Selection':btn(groupName(id,true),()=>choose(id),'itext'),
          net>=0?'Keeping up':'Falling behind',fmt(f.completed)+' / '+fmt(f.opened),
          fmt(s.initial[id]||0)+' → '+fmt(f.backlog),id==='all'?'See chart':backlogLine(id),
          !f.backlog?'Clear':net>0?'~'+fmt(weeks)+' weeks':'No net reduction'];
      });
      pace.replaceChildren(table(['Unit','Pace','Done / opened','Start → end','12 months','Clearance'],rows),
        units.length>10?div('irow ipaging',page?btn('‹ Previous',()=>showPace(page-1)):'',
          'Page '+(page+1)+' of '+Math.ceil(units.length/10),units.length>10*(page+1)?btn('Next ›',()=>showPace(page+1)):''):'');
    }
    showPace();
    add('flow','Keeping up',d.trend.length,'The dashed line marks average weekly arrivals. Clearance estimates use the period’s net completion rate.',
      div('',div('istats',...['opened','completed','backlog'].map(k=>sub(value(d.figures,k),names[k]))),trend(true),pace));
    add('changes','Changes and change tasks',c.count,'Changes closed in the period. Tasks use their own dates and stay outside the ticket backlog. Ticket type filters exclude changes.',
      div('',div('istats',sub(c.successful,'Successful'),sub(c.failed,'Failed'),sub(c.backed_out,'Backed out'),sub(c.unknown,'Unknown')),
        el('p','',c.emergency+' emergency · '+c.followed+' followed by incidents'),
        listing('changes', ['Change','Closed','Group','Outcome','Followed by'],c.rows.map(x=>
          [x.number,x.closed,x.group||'—',x.outcome,x.followed.map(f=>f[0]).join(', ')||'—']),'failed or backed out changes'),
        c.held_by?.length?div('',heading('Last task closed by'),listing('', ['Group','Changes','Median wait'],
          c.held_by.map(x=>[x.group,x.count,duration(x.median_h)]))):'',
        heading('Change tasks'),t?table(['Opened','Closed','On time','Late','Open','Open late','Median'],
          [[t.opened,t.closed,t.on_time,t.overdue,t.open,t.late_open,duration(t.median_h)]]):empty('change tasks. Include change_task')));
  }
  function demand(s,add) {
    const {quality_t:q,after,hotspots, survey} = s;
    const prev = x=>d.prior?fmt(x.prev):'—';
    add('categories','Categories',q.n,'Incidents opened by category. Median time and SLA rates use resolved incidents.',
      listing('categories',['Category','Opened','Previous','Share','Median','Response','Resolution'],s.categories.map(x=>
        [el('details','',el('summary','',x.name+' ›'),el('small','',x.official===false?'Off list':x.team),
          ...x.subcategories.map(([name,n])=>el('p','',name+' · '+fmt(n)))),x.count,prev(x),meter(x.share),duration(x.median_h),percent(x.resp),percent(x.resol)])));
    add('openers','Who opens what',s.pages.openers[1],s.member_totals?
      'Anonymous members with at least '+s.member_min+' openings across all groups during the full window.'+(s.openers_cut?' Read limit reached. Counts may be short.':''):
      'Anonymous openers of at least '+s.member_min+' tickets assigned here. Activity outside this scope is excluded.',
      listing('openers',['Opener','Opened','Incidents','Requests','Other','Leading categories and items'],s.openers.map(x=>
        [x.name,x.opened,x.inc,x.req,meter(x.other_pct),x.top.map(t=>t.name+' ('+t.n+')').join(' · ')]),'recorded openers'));
    add('issues','Top issues',s.pages.issues[1],'Incidents grouped by the report. ACT fixes use the full run. Ticket notes contribute counts only.',
      listing('issues',['Issue','Opened','Previous','Share','Median','Common fixes'],s.issues.map(x=>
        [sub(x.name,x.tags.map(t=>({pb:'Problem',kb:'Knowledge',ss:'Self-service'})[t]).join(' · ')),x.count,prev(x),meter(x.share),duration(x.median_h),
          x.steps.length?el('details','',el('summary','',(x.disagree?'Conflicting':'View')+' steps ›'),...x.steps.map(step=>el('p','',step))):
            x.support.length?'Matching notes · '+x.support.join(' / '):'No supported fix']),'issues. Include incidents and enable ACT for fixes'));
    add('problems','Problem candidates',s.problems.length,'Repeated issues on one anonymous configuration item. Site-wide clusters include groups involved in the selected scope.',
      listing('', ['Issue','Item','Incidents','Recent','Group','Problem'],s.problems.map(x=>
        [x.issue,x.ci,x.count,x.last,x.group,x.problem?x.problem+(x.continues?' · continuing':''):'None linked']),'clusters. Include incidents with configuration items'));
    add('quality','Quality and hot spots',q.n,'Missing fields and repeat incidents on the same item within '+hotspots.repeat_days+' days.',
      div('',div('istats',sub(percent(q.other),'Other or no category'),sub(percent(q.no_ci),'Missing item'),sub(percent(q.short),'Under '+q.short_chars+' characters')),
        listing('', ['Item','Incidents','Repeats','Linked problem','Leading group'],hotspots.cis.map(x=>
          [x.ci,x.count,x.repeats,x.problem,x.group]),'configuration items')));
    add('requests','Most requested items',s.pages.requests[1],'Ranked by requested items opened. Fulfilment time and resolution SLA use completed requests.',
      listing('requests',['Catalog item','Opened','Previous','Median days','Resolution met'],s.requests.map(x=>
        [div('irank',medal(x.rank-1),x.name),x.count,prev(x),fmt(x.median_days),meter(x.sla,100,95)]),'requests. Include sc_req_item'));
    add('routes','Passed between groups',s.handoffs.count,'Assignment paths roll up to the first level that separates stops. ↩ marks a return. Ping-pong counts tickets sent straight back to a group.',
      div('',el('p','',fmt(s.pingpong.count)+' ping-pong tickets · '+percent(s.pingpong.pct)+' of incidents'),
        listing('routes',['Assignment path','Tickets'],s.routes.map(([route,n])=>[div('irow',...route.map((g,i)=>
          div(route.slice(0,i).includes(g)?'ibounce':'',i?(route.slice(0,i).includes(g)?'↩ ':'→ '):'',
            org.has(g)?btn(label(g)+' ›',()=>choose(g),'itext'):g))),n]),'paths. Read assignment history','ipaths'),
        heading('Frequent hand-offs'),listing('', ['Route','Tickets','Leading issue','Extra days'],s.handoffs.paths.map(x=>
          [x.path.join(' → '),x.count,x.issue,fmt(x.added_days)]),'frequent transfers')));
    add('notes','Close notes',s.notes_graded,'Writing quality for resolved incidents and closed catalog tasks. Group comparisons include all groups in the filtered run.',
      listing('', ['Group','Graded','Good','Thin','Bare'],[['Selection',s.notes_graded,...s.quality.map(n=>meter(n))],
        ...s.notes_by_group.map(x=>[x.group,x.n,...x.quality.map(n=>meter(n))])]));
    add('automation','Automation backlog',s.pages.automation[1],'Ranked incident clusters. Estimated hours saved per year use the highest-scoring phase.',
      listing('automation',['Issue','Incidents','Per month','Transfers','Score','Priority','Hours saved'],s.automation.map(x=>
        [x.label,x.n,fixed(x.rate),x.hand,x.score,'P'+x.prio,fixed(x.saved)]),'eligible clusters. Run a longer incident window'));
    add('kb','Knowledge article drafts',s.pages.kb[1],'Review before publishing. Counts follow filters. Masked ACT drafts come from the full report.',
      listing('kb',['Issue','Tickets','Draft'],s.kb.map(x=>[x.issue,x.count,x.title?
        el('details','',el('summary','',x.title+' ›'),el('p','',x.symptoms),el('p','',x.cause),...x.steps.map(step=>el('p','',step))):'Excerpt masking disabled']),'drafts. Run with ACT fixes and knowledge drafts enabled'));
    add('survey','Satisfaction',survey.n,'Answers received in the period. Each question keeps its own scale and excludes out-of-range scores.',
      listing('', ['Survey','Question','Scale','Answers','Average','Previous','Grade'],survey.blocks.flatMap(b=>b.questions.map(x=>
        [b.survey,x.name,x.scale?.slice(0,2).join('–')||'—',x.n,fmt(x.avg),prev(x),x.grade||'—'])),'ratings. Include incident surveys'));
    const max = Math.max(1,...s.heat.flat());
    const grid = div('iheat','',...Array.from({length:24},(_,i)=>el('span','',fmt(i))));
    s.heat.forEach((row,i)=>{
      grid.append(el('strong','',['Mon','Tue','Wed','Thu','Fri','Sat','Sun'][i]));
      row.forEach((n,h)=>{
        const cell = el('span','',fmt(n));
        cell.title = h+':00 · '+fmt(n)+' opened';
        cell.style.setProperty('--intensity',Math.round(n/max*70)+'%');
        grid.append(cell);
      });
    });
    add('after','After hours',after.count,'Incident openings by weekday and hour · '+percent(after.pct)+' outside '+after.core,
      div('',grid,listing('', ['Group','Opened','After hours','Share'],after.by_group.map(x=>[x.group,x.n,x.after,meter(x.pct)]))));
  }
  function teamReport(s,add) {
    add('teams','Teams side by side',teams().length,'Next level down · select a unit or group to narrow the report.',side(true));
    add('workload','Workload',s.workload.rows.length,'Anonymous assignees ranked by open work at period end, then incidents resolved. '+s.workload.unassigned+' open tickets unassigned.',
      listing('', ['Assignee','Group','Open','Resolved',...(s.workload.person_metrics?['Median']:[])],s.workload.rows.map(x=>
        [x.person,x.group,x.open,x.resolved,...(s.workload.person_metrics?[duration(x.median_h)]:[])]),'assigned work'));
    const st = s.stars;
    const repeat = s.reopen_used?'Reopened':'Came back';
    const pick = el('select');
    pick.setAttribute('aria-label','All-stars team');
    for (const id of st?.teams||[]) {
      const o = el('option','',pathLabel(id));
      o.selected = st.team===id;
      o.value = id;
      pick.append(o);
    }
    pick.onchange = ()=>go({star:pick.value});
    const board = st && st.podium.some(p=>p.resolved)?div('',
      div('ipodium',...st.podium.map((x,i)=>div('iplace place'+i,el('b','',x.name),sub(fmt(x.score)+' points',fmt(x.resolved)+' closed'),medal(i)))),
      div('istats iawards',...st.awards.map(x=>div('',el('small','',x.what),sub(x.name,x.stat)))),
      st.outside?el('p','',fmt(st.outside)+' closures by non-members outside the ranking.'):'',
      heading('Leaderboard'),listing('stars',['Member','Closed','Change tasks','Points','Good notes','Median',repeat],
        st.people.map((x,i)=>[div('irank',medal(i+25*(s.pages.stars[0]-1)),x.name),x.resolved,x.ctask,x.score,meter(x.quality[0]),duration(x.median_h),percent(x.repeat)]))):
      empty(st?'completed work':s.people_enabled?'team reports. Enable team pages':'board. Enable servicenow_insights_portal_people');
    add('stars','All-stars',s.pages.stars?.[1],'Counts resolved incidents and closed catalog and change tasks. Each earns one point, bare notes earn '+
      (st?.weight??0.5)+'. Median excludes change tasks. '+repeat+' counts incidents only.',div('',st?el('label','ifield','Team',pick):'',board));
  }
  function reportTab() {
    const s = d.detail;
    if (!s) return app.append(empty('report detail after upgrade'));
    const sections = [];
    function add(id,title,n,desc,body) {
      sections.push([id,section(title,desc,body,'','ibox ireport'),n]);
    }
    ({perf:performance,demand,teams:teamReport})[view](s,add);
    showSections(sections);
    const target = {breaches:'response',majors:'severity',hold:'process',hops:'process',requests:'requests'}[get('list')]||get('list');
    if (target) sections.find(([id])=>id===target)?.[1].scrollIntoView();
  }
  function trend(inner=false) {
    const bins = d.trend;
    const limit = Math.ceil(bins.reduce((sum,row)=>sum+row[1],0)/Math.max(1,bins.length));
    const raw = Math.max(4,...bins.flatMap(row=>row.slice(1)))/4;
    const unit = 10**Math.floor(Math.log10(raw));
    const max = 4*unit*[1,2,2.5,5,10].find(v=>v*unit>=raw);
    const step = 710/bins.length, x = i=>50+step*(i+.5), y = v=>194-160*v/max;
    const chart = svg('svg',{class:'itrend',viewBox:'0 0 910 228',role:'img','aria-label':'Opened, completed and backlog'});
    for (let i=0;i<5;i++) {
      const n = i*max/4;
      chart.append(svg('path',{d:'M48 '+y(n)+'h724',stroke:'var(--line)'}),
        svg('text',{x:40,y:y(n)+4,'text-anchor':'end'},fmt(n)));
    }
    bins.forEach(([date,opened,done,backlog],i)=>{
      const w = Math.min(16,step*.36);
      for (const [j,v] of [opened,done].entries()) chart.append(svg('rect',{
        x:x(i)+(j?1:-w-1),y:y(v),width:w,height:194-y(v),rx:2,fill:j?'var(--muted)':'var(--accent)'},
      svg('title',{},date+' · Opened '+opened+' · Completed '+done+' · Backlog '+backlog)));
      if (i%Math.ceil(bins.length/10)===0) chart.append(svg('text',{x:x(i),y:215,'text-anchor':'middle'},date));
      chart.append(svg('circle',{cx:x(i),cy:y(backlog),r:3,fill:'var(--ink)'},svg('title',{},date+' · '+backlog)));
    });
    chart.append(svg('path',{d:'M48 '+y(limit)+'h724',stroke:'var(--muted)','stroke-dasharray':'5 4'}),
      svg('polyline',{points:bins.map((r,i)=>x(i)+','+y(r[3])).join(' '),fill:'none',stroke:'var(--ink)','stroke-width':2}));
    chart.append(svg('text',{x:780,y:y(limit)+4},'Break-even · '+fmt(limit)));
    const legend = div('irow ilegend',...['opened','completed','backlog'].map((k,i)=>
      btn(['▮ ','▮ ','─●─ '][i]+names[k]+' ↗',()=>drill(k),'itext')), '┄ Break-even · '+fmt(limit));
    const body = div('',legend,chart,el('details','',el('summary','','Table'),
      table(['Week','Opened','Completed','Backlog'],bins.map(row=>row.map(fmt)))));
    if (inner) return body;
    return section('Trends','Weekly intervals by start date. Break-even is the average number opened per week.',
      body);
  }
  function pager(key,page,total) {
    const pages = Math.ceil(total/25);
    if (pages<2) return '';
    const back = btn('‹ Previous',()=>go({[key]:page-1}));
    const more = btn('Next ›',()=>go({[key]:page+1}));
    back.disabled = page<=1;
    more.disabled = page>=pages;
    return div('irow ipaging',back,'Page '+page+' of '+pages,more);
  }
  function backlogLine(id) {
    const values = d.detail.backlog?.[id];
    if (!values) return '—';
    const max = Math.max(1,...values);
    const x = i=>3+10*i, y = n=>29-26*n/max;
    return svg('svg',{class:'ibacklog',viewBox:'0 0 116 32',role:'img','aria-label':'Monthly backlog '+values.join(', ')},
      svg('polyline',{points:values.map((n,i)=>x(i)+','+y(n)).join(' '),fill:'none',stroke:'var(--accent)','stroke-width':2}),
      ...values.map((n,i)=>svg('circle',{cx:x(i),cy:y(n),r:2,fill:'var(--accent)'},svg('title',{},d.detail.backlog_months[i]+' · '+fmt(n)))));
  }
  function side(inner=false) {
    const find = el('input');
    find.type = 'search';
    find.placeholder = 'Find a group…';
    find.value = get('find');
    find.setAttribute('aria-label','Find a group');
    const order = el('select');
    const cols = inner?{open:'Open now',over30:'Over 30 d',response:'Response met',resolution:'Resolution met',
      resolve_h:'Median resolution',delta:'Opened Δ'}:{opened:'Opened',delta:'Opened Δ',completed:'Completed',open:'Open now',over30:'Over 30 d',
      respond_h:'Median response',resolve_h:'Median resolution',response:'Response met',resolution:'Resolution met'};
    for (const [key,title] of Object.entries(cols)) {
      const o = el('option','',title);
      o.value = key;
      o.selected = get('order')===key;
      order.append(o);
    }
    const body = div('');
    function draw(page=1, expanded=false) {
      const key = order.value;
      const all = teams().filter(([id])=>org.get(id).path.toLowerCase().includes(find.value.trim().toLowerCase()))
        .sort((a,b)=>(b[1][key]??-Infinity)-(a[1][key]??-Infinity));
      page = Math.max(1,Math.min(Math.ceil(all.length/25),page));
      const visible = expanded||inner?all.slice(25*(page-1),25*page):all.slice(0,6);
      const rows = visible.map(([id,f])=>[btn(groupName(id,true),()=>choose(id),'itext'),
        ...Object.keys(cols).map(k=>targets[k]?div('',value(f,k),el('small','',f[k+'_counts'].slice(0,2).map(fmt).join('/'))):
          (k==='delta' && f[k]>0?'+':'')+value(f,k)),...(inner?[backlogLine(id)]:[])]);
      body.replaceChildren(rows.length?table(['Group',...Object.values(cols),...(inner?['Backlog · 12 months']:[])],rows,inner?'ihistory':'iteams'):
        div('iempty','No child groups with matching tickets.'),expanded||inner?pager('pg',page,all.length):'',
        !inner && all.length>6?btn(expanded?'Show top 6':'Show all '+fmt(all.length)+' ›',()=>go({pg:expanded?'':1}),'itext'):'');
    }
    function change() {
      const url = new URL(location.href);
      url.searchParams.delete('pg');
      for (const [k,v] of [['find',find.value],['order',order.value]]) {
        if (v) url.searchParams.set(k,v); else url.searchParams.delete(k);
      }
      history.replaceState(null,'',url);
      draw();
    }
    find.oninput = order.onchange = change;
    draw(parseInt(get('pg'),10)||1,!!get('pg'));
    const content = div('',div('iqueuefields',find,el('label','ifield','Sort by',order)),body);
    return inner?content:section('Teams side by side','Next level down · highest first. SLA counts show met / measured.',content);
  }
  function download() {
    const rows = [['Ticket','Priority','Group','Reasons','SLA','Percent','Hours left','Age (days)','URL','Excerpt','Assignee']];
    for (const [id,num,p,why,sla,pct,h,age,url,text,person] of d.rows)
      rows.push([num,p,org.get(id)?.path||label(id),why,sla,pct,h,age,url,text,person]);
    const quote = v => '"'+String(v??'').replace(/^(?=\s*[=+@-])/,"'").replaceAll('"','""')+'"';
    const csv = rows.map(r=>r.map(quote).join(',')).join('\r\n');
    const a = el('a');
    a.href = URL.createObjectURL(new Blob([csv],{type:'text/csv;charset=utf-8'}));
    a.download = 'ticket-queue.csv';
    a.click();
    setTimeout(()=>URL.revokeObjectURL(a.href),1000);
  }
  function timeLeft(h, breached) {
    if (h==null || (breached && h>=0)) return breached?'Breached':'—';
    if (h>=0) return h<1?fmt(Math.ceil(h*60))+' min (business)':fixed(h)+' business h';
    const hours = Math.abs(h);
    const duration = hours>=24?fmt(Math.floor(hours/24))+' d':hours<1?fmt(Math.ceil(hours*60))+' min':fixed(hours)+' h';
    return 'Breached '+duration+' ago';
  }
  function queue() {
    const chips = div('irow ireasons');
    for (const [key,title] of [['','All reasons'],...Object.entries(reasons)]) {
      const missing = !d.risk && ['breached','due'].includes(key);
      const b = btn(title,()=>go({reason:key===get('reason')?'':key}),
        'ipill'+(get('reason')===key?' chosen':''),key?count(missing?null:d.reasons[key]||0):'');
      b.disabled = missing;
      chips.append(b);
    }
    const rows = d.rows.map(([id,num,p,why,sla,pct,h,age,url,text,person,updated,hold])=>{
      const link = el('a','cut',num+' ↗');
      link.title = num;
      if (/^https?:\/\//i.test(url)) {
        link.href = url;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
      }
      const keys = why.split(',');
      const badges = keys.map(k=>el('span','ipill '+(k==='breached'?'icrit':k==='due'?'iwarn':''),reasons[k]));
      const clock = div(h<0||keys.includes('breached')?'icrit':keys.includes('due')?'iwarn':'',
        timeLeft(h,keys.includes('breached')),pct==null?'':el('small','','Used '+(pct>999?'>999':fixed(pct))+'%'));
      const details = el('details','',el('summary','','Details'),
        el('small','',num+' · '+(org.get(id)?.path||label(id))),
        el('small','','SLA · '+(sla||'—')+' · Last update · '+(updated||'—')),
        hold?el('small','','Hold · '+hold):'');
      return [div('',link,el('small','',text||''),details),div('',groupName(id),el('small','',person||'')),
        div('',p?'P'+p:'Unknown',el('small','',fmt(age)+' d')),div('ibadges',...badges),
        el('small','',sla||'—'),clock,updated||'—'];
    });
    const headings = [['Ticket','ticket'],['Group','group'],['Priority · Age','priority'],['Reason','reason'],
      ['SLA','sla'],['Time left',''],['Last update','updated']].map(([title,key])=>
        btn(title+(get('sort')===key?' ↓':''),()=>go({sort:key}),'itext'));
    app.append(section('Action queue · '+fmt(d.total),'Open tickets that need action now. The period applies to Overview.',
      div('',chips,div('iqueuefields',...['group','age','left','assignment','hold','sort'].map(field)),
        rows.length?table(headings,rows,'iqueue'):
        div('iempty','No matching tickets.'),pager('page',d.page,d.total)),btn('↓ CSV of rows shown',download)));
  }
  function render() {
    view = get('view')||'overview';
    org = new Map();
    for (const [id,name,parent,n] of d["org"]) {
      const line = [...(org.get(parent)?.line||[]),id];
      org.set(id,{name,parent,n,line,path:[...line.slice(0,-1).map(label),name].join(' › ')});
    }
    reasons = {breached:'Breached',due:'Due soon',unassigned:'Unassigned',idle5:'Untouched 5–9 days',
      idle10:'Untouched 10+ days',hops:'Over '+d.hops+' hops',long:'Long hold'};
    const all = rows=>[['','All'],...rows];
    choices = {
      period:d.periods.map(p=>[p.name,p.label]),cmp:[['','Previous period'],['none','None']],
      type:all([['incident','Incident'],['request','Request']]), priority:all([1,2,3,4,5].map(n=>[String(n),'P'+n])),
      state:all(d.states.map(v=>[v,stateName(v)])),category:all(d.categories.map(v=>[v,v])),
      sla:all([...(view==='queue'?[]:[['met','Met'],['missed','Missed']]),['none','None'],['breached','Breached'],['due','Due soon']]),
      group:all([...org].filter(([id,n])=>id.startsWith('g')&&n.line.includes(d.scope)).map(([id,n])=>[id,pathLabel(id)])),
      assignment:all([['assigned','Assigned'],['unassigned','Unassigned']]),hold:all(d.holds.map(v=>[v,v])),
      sort:[['','Worst first'],['age','Oldest first'],['priority','Priority'],['updated','Last update'],
        ['ticket','Ticket'],['group','Group'],['reason','Reason'],['sla','SLA']],
      reason:Object.entries(reasons),age:all(['5','10','30'].map(n=>[n,n+'+ days'])),
      left:all(['1','4','24'].map(n=>[n,'≤ '+n+' business h']))
    };
    if (!header()) return;
    if (view==='queue') queue();
    else if (['perf','teams','demand'].includes(view)) reportTab();
    else overview();
  }
  const interacting = () => document.hidden || app.querySelector('dialog,:focus,details[open]') || window.getSelection()?.toString();
  async function load(auto=false) {
    request?.abort();
    const controller = request = new AbortController();
    q = new URLSearchParams(location.search);
    if (get('view')==='queue' && ['met','missed'].includes(get('sla'))) q.delete('sla');
    app.setAttribute('aria-busy','true');
    try {
      const response = await fetch(app.dataset.src+'?'+q,{signal:request.signal,cache:'no-store'});
      const data = await response.json();
      if (controller!==request || (auto===true && interacting())) return;
      d = data;
      if (d.empty || d.error) {
        org = null;
        view = get('view')||'overview';
        const fb = pageFeedback();
        const act = div('irow', d.empty?launch('Run now'):btn('Retry',load));
        if (fb) act.append(fb);
        app.replaceChildren(navigation(),section('Ticket insights',d.error||d.empty,act));
      } else render();
    } catch (e) {
      if (e.name==='AbortError') return;
      if (auto===true) return;
      app.replaceChildren(div('iwarn','SA-PINS-02 · Could not load ticket insights. ',btn('Retry',load)));
    } finally {
      if (controller===request) app.removeAttribute('aria-busy');
    }
  }
  document.addEventListener('keydown',e=>{
    if (!org || app.querySelector('dialog') || e.target.matches('input,select,textarea')) return;
    if (e.key==='/' || (e.ctrlKey && e.key.toLowerCase()==='k')) {
      e.preventDefault();
      picker();
    }
  });
  window.addEventListener('popstate',load);
  // Leave the active picker, text selection and modal alone while a reader is working.
  window.setInterval?.(()=>{
    if (!interacting() && !app.hasAttribute('aria-busy')) load(true);
  },60000);
  load();
})();
