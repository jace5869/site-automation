/* Ticket insights. Keep record data in text nodes and selections in the address. */
(() => {
  'use strict';
  const app = document.getElementById('ins-app');
  const tabs = {overview:'Overview', queue:'Action queue', perf:'Performance', demand:'Demand & improvement', teams:'Teams'};
  const labels = {scope:'Scope', period:'Period', cmp:'Compare', type:'Ticket type', priority:'Priority',
    state:'State', category:'Category', sla:'SLA status', reason:'Reason', age:'Age', left:'Time left', group:'Group'};
  const names = {response:'Response met', resolution:'Resolution met', respond_h:'Time to respond', resolve_h:'Time to resolve',
    incidents:'Incidents opened', requests:'Requests opened', open:'Open now', repeat:'Came back',
    outcomes:'Incident outcomes', success:'Changes successful', opened:'Opened', completed:'Completed', backlog:'Backlog'};
  const targets = {response:90, resolution:95};
  const fmt = n => n == null ? '—' : n.toLocaleString();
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
  function go(changes, reset=false) {
    const next = new URLSearchParams(reset ? '' : location.search);
    if (!('page' in changes)) next.delete('page');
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
  function picker(sibling) {
    const box = dialog(sibling?'Switch group':'Choose scope','ipicker');
    const input = el('input'), list = div('ipicklist');
    input.type = 'search';
    input.placeholder = 'Find a site, unit or group…';
    box.append(input,list);
    const ids = [...org.keys()].filter(id=>!sibling || org.get(id).parent===org.get(sibling).parent);
    function draw() {
      list.replaceChildren();
      const pins = saved('pins'), terms = input.value.toLowerCase().trim().split(/\s+/);
      function add(title, values) {
        if (!values.length) return;
        list.append(el('h3','',title+' · '+values.length));
        for (const id of values) {
          const n = org.get(id), pinned = pins.includes(id);
          const star = btn(pinned?'★':'☆',()=>{
            saved('pins',pinned?pins.filter(x=>x!==id):[...pins,id]);
            draw();
          },'itext');
          star.title = (pinned?'Unpin ':'Pin ')+n.name;
          star.setAttribute('aria-pressed',String(pinned));
          const pick = btn(el('span','ipickname',n.name,el('small','',n.path)),()=>choose(id),
            'ipickitem'+(id===d.scope?' chosen':''),count(n.n));
          list.append(div('ipickrow',star,pick));
        }
      }
      if (!input.value && !sibling) {
        add('Pinned',pins);
        add('Recent',saved('recent'));
      }
      add(sibling?'Siblings':'Groups',ids.filter(id=>terms.every(t=>org.get(id).path.toLowerCase().includes(t))));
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
      wrap.append(btn(el('span','cut',label(d.scope)),()=>picker(),'','⌄'));
      return wrap;
    }
    const select = el('select');
    for (const [v,name] of choices[key]) {
      const option = el('option','',name);
      option.value = v;
      option.selected = v===get(key);
      select.append(option);
    }
    select.onchange = () => go({[key]:select.value});
    wrap.append(select);
    return wrap;
  }
  function header() {
    const nav = el('nav','itabs');
    for (const [key,title] of Object.entries(tabs)) {
      const b = btn(title,()=>go({view:key,reason:'',age:'',group:'',left:''}));
      if (key===view) b.setAttribute('aria-current','page');
      if (key==='overview') b.append(count(d.figures.opened));
      if (key==='queue') b.append(count(d.total));
      nav.append(b);
    }
    const crumbs = div('irow crumbs'), line = org.get(d.scope).line;
    for (const id of line) {
      if (id!=='all') crumbs.append(' › ');
      const swap = btn('⌄',()=>picker(id),'itext');
      swap.title = 'Switch '+label(id);
      crumbs.append(div('icrumb',btn(el('span','cut',label(id)),()=>choose(id),'itext'),id==='all'?'':swap));
    }
    for (const key of view==='queue'?['queue']:['full','queue']) {
      const f = d[key];
      crumbs.append(el('span',f.stale?'iwarn':'',(f.stale?'SA-PINS-03 · Stale · ':'')+
        (key==='queue'?'Queue · ':'')+'Read '+f.read));
    }
    const actions = div('irow',btn('⧉ Copy link',async e=>{
      const b = e.currentTarget;
      try { await navigator.clipboard.writeText(location.href); b.textContent='Copied'; }
      catch { b.textContent='Copy the address bar link'; }
    }));
    if (app.dataset.launch) {
      const link = el('a','btn','Refresh now ↗');
      link.href = app.dataset.launch;
      actions.append(link);
    }
    const filters = div('ifields',...Object.keys(labels).slice(0,8).map(field));
    const results = div('irow iresults',el('strong','',fmt(d.figures.opened)+' tickets in period · '+fmt(d.figures.open)+' open now'),
      el('span','',d.period.title));
    for (const [k,v] of q) {
      if (!Object.hasOwn(labels,k)) continue;
      const text = k==='scope'?label(d.scope):choices[k]?.find(x=>x[0]===v)?.[1] || v;
      results.append(btn(labels[k]+' · '+text+' ×',()=>go({[k]:q.getAll(k).filter(x=>x!==v)}),'ipill chosen'));
    }
    results.append(btn('Clear all',()=>go({view},true),'itext'));
    app.replaceChildren(nav,div('ihead',div('',el('h1','','Ticket insights'),crumbs),actions),div('ibar ibox',filters,results));
    if (!d.figures.opened && !d.figures.completed && !d.figures.open && !d.total && view==='overview')
      app.append(div('iempty','No matching tickets. Change a filter or clear all.'));
    if (!d.risk) app.append(div('iwarn','Running SLAs not measured · Breached and Due soon are unavailable.'));
  }
  function value(f,k) {
    if (k==='outcomes') return fmt(f.resolved);
    if (f[k]==null) return '—';
    return fmt(f[k])+(targets[k] || ['success','repeat'].includes(k)?'%':k.endsWith('_h')?' h':'');
  }
  const mix = counts => Object.entries(counts).map(([k,n])=>k+' '+fmt(n)).join(' · ');
  function note(f,k) {
    if (targets[k]) {
      const [met,n,left] = f[k+'_counts'];
      return 'Met '+fmt(met)+' of '+fmt(n)+' · '+fmt(left)+' left out';
    }
    if (k.endsWith('_h')) return 'Median · p90 '+(f[k+'_p90']==null?'—':fmt(f[k+'_p90'])+' h')+' · business hours';
    if (k==='outcomes') return mix(f.outcomes) || 'No resolved incidents';
    if (k==='success') return mix({Unknown:0,...f.changes});
    if (k==='repeat') return 'Within '+d.repeat+' days of resolution';
    return '';
  }
  const teams = () => Object.entries(d.teams).sort((a,b)=>b[1].opened-a[1].opened);
  function drill(k) {
    const box = dialog(names[k]);
    box.append(div('isummary',el('strong','',value(d.figures,k)),note(d.figures,k)));
    for (const [name,rows] of [['Next level',teams()],['Priority',Object.entries(d.priorities)]]) {
      box.append(el('h3','',name));
      box.append(rows.length?table([name,names[k],'Detail'],rows.map(([id,f])=>[
        name==='Priority'?'P'+id:btn(label(id)+' ›',()=>choose(id),'itext'),value(f,k),note(f,k)])):'No matching rows');
    }
  }
  function spark(k) {
    const target = targets[k], x = i=>3+10*i, y = n=>40-.36*n;
    const s = svg('svg',{class:'ispark',viewBox:'0 0 116 44',role:'img','aria-label':'12 months · '+names[k]});
    s.append(svg('path',{d:'M0 '+y(target)+'h116',stroke:'var(--muted)','stroke-dasharray':'3 2'}));
    let last = null;
    d.history.forEach(([month,r,sla],i)=>{
      const n = k==='response'?r:sla;
      if (n!=null) {
        if (last!=null) s.append(svg('line',{x1:x(i-1),y1:y(last),x2:x(i),y2:y(n),stroke:'var(--accent)'}));
        s.append(svg('circle',{cx:x(i),cy:y(n),r:1.8,fill:'var(--accent)'},svg('title',{},month+' · '+n+'%')));
      }
      last = n;
    });
    return s;
  }
  function overview() {
    const cards = div('ikpis'), attention = div('iattention');
    for (const [k,title] of Object.entries(names).slice(0,10)) {
      const f = d.figures;
      const card = btn(el('span','iktop',title,el('b','','↗')),()=>drill(k),'ibox ikpi',
        el('strong','',value(f,k)),el('span','',note(f,k)));
      if (targets[k]) {
        card.append(svg('svg',{class:'igauge',viewBox:'0 0 100 8',preserveAspectRatio:'none'},
          svg('rect',{width:100,height:5,y:2,fill:'var(--line)'}),
          svg('rect',{width:f[k]||0,height:5,y:2,fill:f[k]>=targets[k]?'var(--ok)':'var(--warning)'}),
          svg('path',{d:'M'+targets[k]+' 0v8',stroke:'var(--ink)'})),
          el('span','','12 months · ┄ target '+targets[k]+'%'),spark(k));
      }
      if (d.prior && k!=='open') card.append(el('small','','Previous · '+value(d.prior,k)));
      cards.append(card);
    }
    for (const [k,title] of Object.entries(reasons)) {
      const missing = !d.risk && ['breached','due'].includes(k);
      const b = btn(el('span','',title,el('b','','›')),()=>go({view:'queue',reason:k,group:'',left:'',age:''}),
        k==='breached'?'icrit':k==='due'?'iwarn':'',el('strong','',missing?'—':fmt(d.reasons[k]||0)));
      b.disabled = missing;
      attention.append(b);
    }
    app.append(section('At a glance','Selected period unless marked now. Open a card for its breakdown.',cards,'','iglance'),
      section('Needs attention now','Current queue · ignores period. Tickets can have several reasons.',attention,
        btn('View queue ›',()=>go({view:'queue'}),'itext')),trend(),side());
  }
  function trend() {
    const bins = d.trend;
    const limit = Math.ceil(bins.reduce((sum,row)=>sum+row[1],0)/Math.max(1,bins.length));
    const max = Math.ceil(Math.max(4,...bins.flatMap(row=>row.slice(1)))/4)*4;
    const step = 820/bins.length, x = i=>50+step*(i+.5), y = v=>194-160*v/max;
    const chart = svg('svg',{class:'itrend',viewBox:'0 0 910 228',role:'img','aria-label':'Opened, completed and backlog'});
    for (let i=0;i<5;i++) {
      const n = i*max/4;
      chart.append(svg('path',{d:'M48 '+y(n)+'h834',stroke:'var(--line)'}),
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
    chart.append(svg('path',{d:'M48 '+y(limit)+'h834',stroke:'var(--muted)','stroke-dasharray':'5 4'}),
      svg('polyline',{points:bins.map((r,i)=>x(i)+','+y(r[3])).join(' '),fill:'none',stroke:'var(--ink)','stroke-width':2}));
    const legend = div('irow ilegend',...['opened','completed','backlog'].map((k,i)=>
      btn(['▮ ','▮ ','─●─ '][i]+names[k]+' ↗',()=>drill(k),'itext')), '┄ Break-even · '+fmt(limit));
    return section('Trends','Weekly intervals by start date. Break-even is the average number opened per week.',
      div('',legend,chart));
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
  function side() {
    const all = teams(), expanded = !!get('pg');
    const page = Math.max(1,Math.min(Math.ceil(all.length/25),parseInt(get('pg'),10)||1));
    const visible = expanded?all.slice(25*(page-1),25*page):all.slice(0,6);
    const metrics = ['opened','completed','open','response','resolution'];
    return section('Teams side by side','Next level down · largest opening volumes first.',
      all.length?div('',table(['Group',...metrics.map(k=>names[k])],visible.map(([id,f])=>[
        btn(label(id)+' ›',()=>choose(id),'itext'),...metrics.map(k=>value(f,k))]),'iteams'),
      expanded?pager('pg',page,all.length):''):div('iempty','No child groups with matching tickets.'),
      all.length>6?btn(expanded?'Show top 6':'Show all '+fmt(all.length)+' ›',()=>go({pg:expanded?'':1}),'itext'):'');
  }
  function download() {
    const rows = [['Ticket','Priority','Group','Reasons','SLA','Percent','Hours left','Age (days)','URL','Excerpt','Assignee']];
    for (const [id,num,p,why,sla,pct,h,age,url,text,person] of d.rows)
      rows.push([num,p,label(id),why,sla,pct,h,age,url,text,person]);
    const quote = v => '"'+String(v??'').replace(/^(?=\s*[=+@-])/,"'").replaceAll('"','""')+'"';
    const csv = rows.map(r=>r.map(quote).join(',')).join('\r\n');
    const a = el('a');
    a.href = URL.createObjectURL(new Blob([csv],{type:'text/csv;charset=utf-8'}));
    a.download = 'ticket-queue.csv';
    a.click();
    setTimeout(()=>URL.revokeObjectURL(a.href),1000);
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
    const rows = d.rows.map(([id,num,p,why,sla,pct,h,age,url,text,person])=>{
      const link = el('a','',num+' ↗');
      if (/^https?:\/\//i.test(url)) {
        link.href = url;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
      }
      return [div('',link,el('small','',text||'')),div('',label(id),el('small','',person||'')),
        'P'+(p||'?')+' · '+age+' d',why.split(',').map(k=>reasons[k]).join(' · '),
        div('',sla||'—',el('small','',pct==null?'':fmt(pct)+'%')),h==null?'—':fmt(Math.round(h*10)/10)+' h'];
    });
    app.append(section('Action queue · '+fmt(d.total),'Open tickets that need action now. The period applies to Overview.',
      div('',chips,div('iqueuefields',...['priority','group','age','left'].map(field)),
        rows.length?table(['Ticket','Group','Priority · Age','Reason','SLA','Time left'],rows,'iqueue'):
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
      state:all(d.states.map(v=>[v,v])),category:all(d.categories.map(v=>[v,v])),
      sla:all([['met','Met'],['missed','Missed'],['none','None'],['breached','Breached'],['due','Due soon']]),
      group:all([...org].filter(([id,n])=>id.startsWith('g')&&n.line.includes(d.scope)).map(([id,n])=>[id,n.path])),
      reason:Object.entries(reasons),age:all(['5','10','30'].map(n=>[n,n+'+ days'])),
      left:all(['1','4','24'].map(n=>[n,'≤ '+n+' h']))
    };
    header();
    if (view==='queue') queue();
    else if (['perf','teams','demand'].includes(view)) app.append(section(tabs[view],'Coming in 1.182.0',''));
    else overview();
  }
  async function load() {
    request?.abort();
    request = new AbortController();
    q = new URLSearchParams(location.search);
    app.setAttribute('aria-busy','true');
    try {
      const response = await fetch(app.dataset.src+location.search,{signal:request.signal,cache:'no-store'});
      d = await response.json();
      if (d.empty || d.error) app.replaceChildren(section('Ticket insights',d.error||d.empty,''));
      else render();
    } catch (e) {
      if (e.name==='AbortError') return;
      app.replaceChildren(div('iwarn','SA-PINS-02 · Could not load ticket insights. ',btn('Retry',load)));
    }
    app.removeAttribute('aria-busy');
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
    if (!document.hidden && !app.querySelector('dialog,:focus') && !window.getSelection()?.toString()
        && !app.hasAttribute('aria-busy')) load();
  },60000);
  load();
})();
