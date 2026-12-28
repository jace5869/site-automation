"use strict";
for (const form of document.querySelectorAll(".arow")) {
  const save = form.querySelector(".pri"), cancel = form.querySelector("[type=reset]");
  const state = form.querySelector(".state"), original = state.textContent;
  function changed(dirty) {
    save.disabled = !dirty;
    cancel.hidden = !dirty;
    form.classList.toggle("editing", dirty);
    state.classList.toggle("dirty", dirty);
    state.textContent = dirty ? "Changes not saved" : original;
  }
  changed(false);
  form.addEventListener("input", () => changed(true));
  form.addEventListener("reset", () => {
    form.querySelectorAll(".gchip.new").forEach(chip => chip.remove());
    changed(false);
  });
}

const file = document.querySelector("#import-file");
if (file) {
  document.querySelector("#import-picker").hidden = false;
  file.addEventListener("change", async () => {
    if (file.files.length) document.querySelector("textarea[name=document]").value = await file.files[0].text();
  });
}

// 1.140.0: Admin Appearance - live default portal look preview picker (progressive enhancement over the POST form).
const lookApp = document.querySelector(".look-app");
if (lookApp) {
  const current = lookApp.dataset.currentLook || "";
  const portalName = lookApp.dataset.portalName || "the portal";
  const cards = Array.from(lookApp.querySelectorAll(".look-card"));
  const stage = document.querySelector("#look-stage");
  const previewName = document.querySelector("#look-preview-name");
  const message = document.querySelector("#look-message");
  const lookValue = document.querySelector("#look-value");
  const applyBtn = document.querySelector("#look-apply");
  let selected = current;

  function selectLook(key) {
    const card = cards.find(b => b.dataset.lookKey === key);
    if (!card) return;
    selected = key;
    for (const b of cards) {
      b.setAttribute("aria-pressed", String(b.dataset.lookKey === selected));
    }
    if (stage) stage.setAttribute("data-preview-skin", selected);
    if (previewName) previewName.textContent = card.dataset.lookName || selected;
    if (lookValue) lookValue.value = selected;
    if (applyBtn) applyBtn.disabled = selected === current;
    if (message) {
      message.textContent = selected === current
        ? "This is the current site default."
        : "Apply " + (card.dataset.lookName || selected) + " as the default for " + portalName + ".";
    }
  }

  for (const card of cards) {
    card.addEventListener("click", () => selectLook(card.dataset.lookKey));
  }
  if (applyBtn) applyBtn.disabled = selected === current;
}

(() => {
  'use strict';
  const root = document.getElementById('acx-app');
  if (!root) return;
  const data = JSON.parse(root.dataset.model);
  const {templates, pages} = data;
  const subjects = [];
  const norm = v => (v || '').toLowerCase();
  const aliases = s => [s.cn,s.sam,s.dn,s.name].filter(Boolean).map(norm);
  function register(row) {
    const match = subjects.find(s => s.target_type === row.target_type && (row.object_guid ?
      s.object_guid === row.object_guid : !s.object_guid && norm(s.cn) === norm(row.cn)));
    const s = match || {id:String(subjects.length), direct:{}, inherited:[]};
    Object.assign(s,row,{id:s.id});
    s.kind = s.account_kind;
    s.too_big = s.group_too_large || s.member_count > 2000;
    s.groups = s.target_type === 'person' ? s.groups || [] : null;
    if (!match) subjects.push(s);
    return s;
  }
  data.subjects.forEach(register);
  const holdersAtLoad = subjects.slice();
  const items = [...templates, ...pages];
  const item = key => items.find(x => x.key === key);
  const subject = id => subjects.find(x => x.id === id);
  const title = x => x.label || x.name;
  const roles = x => x.menu ? (x.levels || (x.edit ? ['view','edit'] : ['view'])) :
    (x.approval ? ['view','run','approve'] : ['view','run']);
  const columns = ['view','run','approve'];
  const cap = s => s[0].toUpperCase() + s.slice(1);
  const distinct = a => [...new Set(a)];
  const areas = distinct(templates.map(x => x.area));
  const menus = distinct(pages.map(x => x.menu));
  const esc = s => String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
  const clip = (s, html = esc(s)) => `<span class="acx-clip" title="${esc(s)}">${html}</span>`;
  const chip = (s, kind='n') => `<span class="chip ${kind}">${esc(s)}</span>`;
  const icon = path => `<svg class="acx-icon" viewBox="0 0 24 24" aria-hidden="true">${path}</svg>`;
  const lens = icon('<circle cx="10" cy="10" r="7"/><path d="m15 15 6 6"/>');
  const lock = icon('<rect x="5" y="10" width="14" height="11" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/>');
  const chevron = icon('<path d="m6 9 6 6 6-6"/>');
  const $ = sel => root.querySelector(sel);
  let current, tab = 'templates', filter = '', only = false, review = false;
  let picked = items[0], matches = [], index = -1, timer;
  const folded = new Set();
  const changes = new Map();
  const count = () => changes.size + (changes.size === 1 ? ' change' : ' changes');
  const direct = (s,x) => Object.fromEntries(roles(x).map(r => [r,s.direct[x.key+'/'+r]]));
  const mode = x => changes.get(x.key+'/mode')?.value ?? x.mode;
  const assigned = (s,x,r) => (s === current ? changes.get(x.key+'/'+r)?.value : undefined) ?? !!direct(s,x)[r];
  const personal = (s,x) => x.menu && s?.target_type === 'person';
  const blocked = (s,x) => personal(s,x) && !!x.blocked[s.edipi];
  const changingMode = () => [...changes.values()].some(c => c.r === 'mode');

  // Resolve sources separately for each role so a group Run never locks a direct Approve.
  function access(s,x,includeOpen=false) {
    const valid = roles(x);
    const result = {};
    function add(list, source) {
      for (const r of valid) {
        if (list.includes(r) || (r === 'view' && list.some(v => v !== 'pin' && v !== 'hide' && v !== 'sources' && valid.includes(v)))) {
          (result[r] ||= []).push(source);
        }
      }
    }
    if (!s.sources) {
      const names = aliases(s);
      s.sources = subjects.filter(g => {
        if (g === s) return true;
        if (s.target_type === g.target_type) return !g.object_guid &&
          (s.edipi && g.edipi ? s.edipi === g.edipi : names.includes(norm(g.cn)));
        return s.groups && (g.object_guid ? s.group_ids?.includes(g.object_guid) :
          s.groups.some(n => aliases(g).includes(norm(n))));
      });
    }
    for (const g of s.sources) {
      const member = g.target_type !== s.target_type;
      if (g !== s) add(valid.filter(r => assigned(g,x,r)), 'via '+g.name);
      for (const [key,list,source] of g.inherited) {
        if (key !== '*' && key !== x.key) continue;
        const rights = key !== '*' ? list : x.menu ? (list.includes('admin') ? valid : []) :
          list.filter(r => r !== 'admin' && !(x.who && r === 'run'));
        add(rights,'via '+source+(member ? ' · '+g.name : ''));
      }
    }
    const viewer = data.open_view || s.sources.some(g => g.inherited.some(([key,list]) =>
      key === '*' && list.some(r => r !== 'admin')));
    const admin = x.menu && s.sources.some(g => g.inherited.some(([key,list]) => key === '*' && list.includes('admin')));
    const pending = current === s && changes.get(x.key+'/view');
    if (personal(s,x) && !admin && (pending?.effective ? !pending.value :
        blocked(s,x) && !(current === s && changes.has(x.key+'/block')))) {
      return {blocked:['Blocked for this person']};
    }
    if (admin) result.admin = ['Portal admin'];
    if (!x.menu && !x.who && data.open_run && viewer) add(['run'],'via all.yml (open run)');
    add(valid.filter(r => assigned(s,x,r)), 'Direct');
    if (includeOpen && mode(x) === 'open') {
      if (!s.groups) result.view = ['Everyone has it'];
      else if (viewer && !admin) result.view = ['Everyone'];
      if (x.key === 'page_zta' && viewer && (data.open_run || s.sources.some(g =>
          g.inherited.some(([key,list]) => key === '*' && list.includes('run'))))) result.edit = ['via portal runner'];
    }
    return result;
  }
  const sources = a => distinct(Object.values(a).flat()).join(' · ');
  const inherited = (a,r) => (a[r] || []).filter(v => v !== 'Direct').join(' · ');
  function stage(x,r,value) {
    const id = x.key+'/'+r;
    const original = r === 'mode' ? x.mode : !!direct(current,x)[r];
    if (value === original) changes.delete(id);
    else changes.set(id,{x,r,value});
  }
  function tick(x,r,on) {
    if (personal(current,x) && r === 'view') {
      const id = x.key+'/view';
      changes.delete(id);
      changes.delete(x.key+'/block');
      if (!on) changes.delete(x.key+'/edit');
      if (!!access(current,x,true).view !== on) changes.set(id,{x,r,value:on,effective:true});
      return;
    }
    if (current.too_big || current.ambiguous || !roles(x).includes(r) ||
        (inherited(access(current,x),r) && !(personal(current,x) && direct(current,x)[r]))) return;
    if (on && r === 'edit' && direct(current,x).view) changes.delete(x.key+'/view');
    stage(x,r,on);
    if (r === 'view' && !on) roles(x).slice(1).forEach(v => stage(x,v,false));
  }
  function info(s) {
    return chip(s.groups ? 'Person' : 'Group · '+(s.member_count == null ? 'AD' : s.member_count.toLocaleString('en-US')+' members'),'s-info') +
      (s.is_self ? chip('You','s-ok') : '') + (s.kind === 'sa' ? chip('SA admin','s-warning') : '') +
      (s.kind === 'service' ? chip('Service account') : '') + (s.source ? chip(s.source) : '') +
      (s.too_big ? chip('over 2,000 members','s-warning') : '') + (s.ambiguous ? chip('2 EDIPIs','s-critical') : '');
  }

  root.innerHTML = `
    <section class="card acx-search">
      <div class="acx-line"><label for="acx-query">Find a person or AD group</label>
        <button class="acx-link acx-end" data-tab="who">Who has access?</button></div>
      <div class="acx-field">${lens}<input type="search" id="acx-query" autocomplete="off" placeholder="Person, AD account, EDIPI or group" role="combobox" aria-controls="acx-results" aria-expanded="false" aria-autocomplete="list"></div>
      <div id="acx-message" role="alert"></div><div id="acx-results" role="listbox" aria-label="AD results"></div>
      <div id="acx-recent" class="acx-line"></div>
    </section>
    <section id="acx-header" class="card" hidden></section>
    <section id="acx-panel" class="card" hidden></section>
    <div id="acx-bar" class="card" hidden></div>
    <dialog class="dlg" aria-labelledby="acx-question"></dialog>`;
  const query = $('#acx-query'), results = $('#acx-results'), header = $('#acx-header');
  const panel = $('#acx-panel'), bar = $('#acx-bar'), dialog = $('dialog');
  const appbar = document.querySelector('.appbar');
  new ResizeObserver(() => root.classList.toggle('acx-tall-nav', appbar.offsetHeight > 62)).observe(appbar);

  function highlight(s,tokens) {
    if (!tokens.length) return esc(s);
    return s.split(new RegExp('('+tokens.join('|')+')','ig')).map((v,i) =>
      i%2 ? '<mark>'+esc(v)+'</mark>' : esc(v)).join('');
  }
  const words = s => s.toLowerCase().match(/[\p{L}\p{N}]+/gu) || [];
  let listFilter = 'All', request, adding = false;
  function showHolders() {
    const host = $('#acx-recent');
    host.innerHTML = '';
    if (current || tab === 'who' || query.value.trim()) return;
    const holders = subjects.filter(s => s.inherited.length || Object.keys(s.direct).length);
    const list = holders.filter(s => listFilter === 'All' || (listFilter === 'Expiring' ? s.until :
      s.target_type === (listFilter === 'People' ? 'person' : 'group')));
    host.innerHTML = `<strong>With access now</strong><div class="acx-segments">${['All','People','Groups','Expiring'].map(v =>
      `<button data-list="${v}" aria-pressed="${v===listFilter}">${v}</button>`).join('')}</div>
      <div class="acx-holders">${list.map(s => `<button class="acx-match" data-select="${s.id}">
        <span class="acx-line">${clip(s.name)} ${info(s)} ${s.until ? chip('until '+s.until,'s-warning') : ''}
        <span class="acx-muted">${clip(s.sam)}</span></span>
        ${clip(distinct(s.inherited.map(v => v[2])).join(', ') || 'Direct')}</button>`).join('') || 'No matching grants'}</div>`;
  }
  function search() {
    clearTimeout(timer);
    request?.abort();
    const q = query.value.trim();
    matches = [];
    index = -1;
    query.removeAttribute('aria-activedescendant');
    query.setAttribute('aria-expanded',q.length >= 2);
    $('#acx-message').textContent = adding ? 'Pick someone for '+title(picked) : '';
    showHolders();
    results.textContent = q ? (q.length < 2 ? 'Type at least 2 characters' : 'Searching AD…') : '';
    if (q.length < 2) return;
    timer = setTimeout(async () => {
      request = new AbortController();
      try {
        const response = await fetch(data.path+'api/admin/ad-search?q='+encodeURIComponent(q), {signal:request.signal});
        const body = await response.json();
        if (q !== query.value.trim()) return;
        const tokens = words(q).sort((a,b) => b.length-a.length);
        matches = (body.results || []).map(register);
        for (const s of subjects) s.sources = null;
        if (!body.ok || !body.ad_live) $('#acx-message').textContent = body.error || body.status;
        results.innerHTML = matches.map((s,i) =>
          `<button role="option" aria-selected="false" id="acx-match-${i}" class="acx-match" data-select="${s.id}">
          <span><span class="acx-line"><strong>${clip(s.name,highlight(s.name,tokens))}</strong>${info(s)}
          ${s.card_matched ? chip('card matched','s-ok') : ''}</span>
          <span class="acx-line"><span class="mono">${highlight(s.sam,tokens)}</span>
          <span class="acx-muted">${clip(s.upn || s.dn || '',highlight(s.upn || s.dn || '',tokens))}</span></span></span>
          <span class="acx-action">Select ›</span></button>`).join('') || esc(body.status || 'No matches');
        results.scrollTop = 0;
      } catch (error) {
        if (error.name !== 'AbortError') results.textContent = 'AD search unavailable. Try again.';
      }
    },300);
  }
  query.oninput = search;
  query.onkeydown = e => {
    if (e.key === 'Escape') { adding = false; query.value = ''; search(); }
    if (!matches.length) return;
    if (e.key === 'Enter') { e.preventDefault(); select(matches[Math.max(0,index)]); return; }
    if (!['ArrowDown','ArrowUp'].includes(e.key)) return;
    e.preventDefault();
    index = e.key === 'ArrowDown' ? (index+1)%matches.length : (index <= 0 ? matches.length-1 : index-1);
    [...results.querySelectorAll('button')].forEach((b,i) => b.setAttribute('aria-selected',i === index));
    const active = results.children[index];
    query.setAttribute('aria-activedescendant',active.id);
    active.scrollIntoView({block:'nearest'});
  };
  function select(s) {
    if (s?.ambiguous) {
      $('#acx-message').textContent = 'Refused: 2 EDIPIs on this account';
      query.focus();
      return;
    }
    if (s !== current && changes.size) {
      ask('Discard '+count()+'?', 'Discard','Keep editing',() => { changes.clear(); select(s); });
      return;
    }
    current = s;
    tab = adding && s ? 'who' : 'templates';
    adding = false;
    folded.clear();
    filter = query.value = '';
    only = review = false;
    search();
    render();
    if (!s) query.focus();
    if (header.getBoundingClientRect().top < appbar.offsetHeight+1 || window.scrollY) root.scrollIntoView();
  }
  function identity() {
    header.hidden = !current && tab !== 'who';
    if (header.hidden) return;
    if (!current) {
      header.innerHTML = '<div class="acx-line"><strong>Who has access</strong><button class="btn sm acx-end" data-select="">Back to search</button></div>';
      return;
    }
    const s = current, until = s.until;
    const avatar = s.groups ? esc(s.name.split(/\s+/).slice(0,2).map(v => v[0]).join('')) : icon('<use href="#i-users"/>');
    const memberships = s.groups || [];
    const tabs = [['templates','Templates',templates],['pages','Pages',pages],['who','Who has access']];
    header.innerHTML = `<div class="acx-line">
      <span class="acx-avatar">${avatar}</span>
      <div class="acx-grow"><div class="acx-line"><strong>${clip(s.name)}</strong>${info(s)}${until ? chip('until '+until,'s-warning') : ''}</div>
      <div class="acx-line acx-meta"><span class="mono">${esc(s.sam)}</span>
      ${memberships.slice(0,4).map(n => chip(n)).join('')}
      ${memberships.length > 4 ? '<span title="'+esc(memberships.slice(4).join(', '))+'">'+chip('+'+(memberships.length-4))+'</span>' : ''}</div></div>
      <button class="btn sm" data-select="">Change</button></div>
      ${(s.whole || []).map(g => `<div class="acx-line">${chip('Whole portal · '+g.roles.map(cap).join(', '))}
        <button class="btn sm" data-remove="${esc(g.id)}" ${changes.size ? 'disabled' : ''}>Remove</button></div>`).join('')}
      ${s.is_self ? '<div class="c-warning">'+(data.self_grant ? 'Self-grant enabled · recorded in Activity' : 'Self-grant is off. Your grants give you nothing.')+'</div>' : ''}
      ${s.self_check_warning ? '<div class="c-warning">'+esc(s.self_check_warning)+'</div>' : ''}
      ${s.too_big ? '<p class="note bad">Group over 2,000 members. Choose a smaller group.</p>' : ''}
      ${!s.object_guid ? '<p class="hint">Search AD and select the account to add new rights.</p>' : ''}
      <div class="acx-segments">${tabs.map(([id,label,list]) =>
        `<button data-tab="${id}" aria-pressed="${tab===id}">${label} ${list ? '<span>'+list.filter(x => access(s,x,true).view).length+' of '+list.length+'</span>' : ''}</button>`).join('')}</div>`;
  }

  function box(x,r,a,s=current) {
    if (!roles(x).includes(r)) return r === 'approve' ?
      '<span class="acx-muted" aria-disabled="true" aria-label="no approval step" title="no approval step">–</span>' : '';
    const canChange = personal(s,x) && !a.admin && (r==='view' || direct(s,x)[r]);
    const via = canChange ? '' : inherited(a,r);
    const hint = via || (a.blocked || a[r] || []).join(' · ');
    const cardView = canChange && s.edipi && r==='view' && (a.view || a.blocked || changes.get(x.key+'/view')?.effective);
    const pickAD = (!s.object_guid && !direct(s,x)[r]) ? 'disabled' : '';
    const disabled = via || s.too_big || s.ambiguous || (a.blocked && r!=='view') || (!cardView && pickAD);
    return `<label class="acx-box" title="${esc(hint || cap(r))}">
      <input type="checkbox" data-owner="${s.id}" data-right="${x.key}/${r}" ${s === current && changes.has(x.key+'/'+r) ? 'class="acx-changed"' : ''} aria-label="${cap(r)} · ${esc(title(x)+' '+hint)}"
      ${a[r] ? 'checked' : ''} ${disabled ? 'disabled' : ''}>${via ? lock : ''}</label>`;
  }
  function sourceCell(a) {
    const s = sources(a);
    return `<td class="acx-source"><div>${s.includes('via ') ? lock : ''}${clip(s || '—')}</div></td>`;
  }
  function visible(area) {
    return templates.filter(x => (!area || area === x.area) && !folded.has(x.area) &&
      x.name.toLowerCase().includes(filter.toLowerCase().trim()) && (!only || access(current,x).view));
  }
  function bulk(r,area='') {
    const rows = visible(area).filter(x => roles(x).includes(r) && !inherited(access(current,x),r));
    const n = rows.filter(x => access(current,x)[r]).length;
    const hint = 'Toggle all visible '+(area || 'template')+' '+cap(r)+' rights';
    return `<input type="checkbox" data-bulk="${areas.indexOf(area)}/${r}" title="${esc(hint)}" aria-label="${esc(hint)}"
      ${!rows.length || current.too_big || !current.object_guid ? 'disabled' : ''} ${n && n===rows.length ? 'checked' : ''} ${n && n<rows.length ? 'data-mixed' : ''}>`;
  }
  function templateTable() {
    const rows = templates.filter(x => x.name.toLowerCase().includes(filter.toLowerCase().trim()) && (!only || access(current,x).view));
    $('#acx-table').innerHTML = `<table><thead><tr><th>Template</th>${columns.map(r =>
      `<th class="acx-role">${cap(r)}<br>${bulk(r)}</th>`).join('')}<th class="acx-source">Source</th></tr></thead><tbody>` +
      areas.map(area => {
        const list = rows.filter(x => x.area === area);
        if (!list.length) return '';
        const open = !folded.has(area);
        return `<tr class="acx-area"><td><button class="acx-fold" data-fold="${esc(area)}" aria-expanded="${open}">${chevron}
          ${esc(area)} <span>${list.length} · ${list.filter(x => access(current,x).view).length} with access</span></button></td>
          ${columns.map(r => '<td class="acx-role">'+bulk(r,area)+'</td>').join('')}<td class="acx-source">All in area</td></tr>` +
          (open ? list.map(x => {
            const a = access(current,x);
            return `<tr><td class="acx-name">${clip(x.name)}</td>${columns.map(r =>
              '<td class="acx-role">'+box(x,r,a)+'</td>').join('')}${sourceCell(a)}</tr>`;
          }).join('') : '');
      }).join('') + '</tbody></table>' + (rows.length ? '' : '<p class="acx-empty">No matching templates</p>');
    panel.querySelectorAll('[data-mixed]').forEach(b => b.indeterminate = true);
  }
  function templatePanel() {
    panel.innerHTML = `<div class="acx-tools acx-line">
      <div class="acx-field">${lens}<input type="search" aria-label="Filter templates" placeholder="Filter templates" value="${esc(filter)}"></div>
      <label><input type="checkbox" ${only ? 'checked' : ''}> Only with access</label>
      <button class="acx-link" data-action="expand">Expand all</button>
      <button class="acx-link" data-action="fold">Fold all</button>
      <span class="acx-end acx-muted">Run includes View · Approve also includes View</span></div><div id="acx-table"></div>`;
    panel.querySelector('input[type=search]').oninput = e => { filter = e.target.value; templateTable(); };
    panel.querySelector('input[type=checkbox]').onchange = e => { only = e.target.checked; templateTable(); };
    templateTable();
  }
  function pagePanel() {
    panel.innerHTML = `<div class="acx-tools acx-line acx-muted">
      <span>Only for ${esc(current.name)}</span>
      <span class="acx-end">Edit includes View · Pin, Hide and Sources need View</span></div>
      <p class="acx-page-note">Sources: may point any vCenter or NetApp login AAP holds at a new server in the allowed domains.</p>
      <table class="acx-pages"><thead><tr><th>Page</th><th class="acx-mode">Who can open</th><th class="acx-view">View</th>
      <th class="acx-role">Edit</th><th class="acx-role">Pin</th><th class="acx-role">Hide</th><th class="acx-role">Sources</th><th class="acx-source">Source</th></tr></thead><tbody>` +
      menus.map(menu => `<tr class="acx-area"><td colspan="8">${esc(menu)}</td></tr>` +
        pages.filter(x => x.menu===menu).map(x => {
          const open = mode(x)==='open', a = access(current,x,true);
          return `<tr><td>${clip(x.label)}${x.note ? '<small class="acx-page-note">'+esc(x.note)+'</small>' : ''}</td><td class="acx-mode">${open ? 'Everyone' : 'Only chosen people'}</td>
            <td class="acx-view">${box(x,'view',a)}</td>
            <td class="acx-role">${box(x,'edit',a)}</td>
            <td class="acx-role">${box(x,'pin',a)}</td>
            <td class="acx-role">${box(x,'hide',a)}</td>
            <td class="acx-role">${box(x,'sources',a)}</td>${sourceCell(a)}</tr>`;
        }).join('')).join('') + '</tbody></table>';
  }
  function whoPanel() {
    panel.innerHTML = `<div class="acx-tools acx-line"><div class="acx-field">${lens}<input type="search" placeholder="Find a template or page" aria-label="Find a template or page"></div>
      <select aria-label="Template or page" class="acx-grow"></select></div><div id="acx-who"></div>`;
    const picker = panel.querySelector('select');
    function options(q) {
      picker.innerHTML = [...areas.map(name => [name, templates]), ...menus.map(name => [name, pages])].map(([name, from]) => {
        const list = from.filter(x => (x.area || x.menu)===name && words(q).every(t => (name+' '+title(x)+' '+x.key).toLowerCase().includes(t)));
        return list.length ? `<optgroup label="${from === templates ? 'Templates · ' : (name === 'Data rights' ? '' : 'Pages · ')}${esc(name)}">${list.map(x =>
          `<option value="${x.key}" ${picked===x ? 'selected' : ''}>${esc(title(x))}</option>`).join('')}</optgroup>` : '';
      }).join('');
      picker.disabled = !picker.value;
      show();
    }
    function show() {
      const out = $('#acx-who');
      if (!picker.value) { out.innerHTML = '<p class="acx-empty">No matching templates or pages</p>'; return; }
      picked = item(picker.value);
      picker.title = title(picked);
      const rows = subjects.map(s => {
        const a = access(s,picked,true);
        if (!a.view && !a.pin && !a.hide && !a.sources && s !== current) return '';
        return `<tr><td><button class="acx-link" data-select="${s.id}">${clip(s.name)}</button> ${info(s)}</td>
          ${roles(picked).map(r => '<td class="acx-role">'+box(picked,r,a,s)+'</td>').join('')}${sourceCell(a)}</tr>`;
      }).join('');
      const policy = picked.menu ? `<div class="acx-line acx-tools"><strong>Changes ${esc(picked.label)} for everyone</strong>
        <div class="acx-segments acx-mode">${[['open','Everyone who can use the portal'],['locked','Only chosen people']].map(([m,label]) =>
          `<button data-mode="${picked.key}/${m}" aria-label="${label} · ${esc(picked.label)}" aria-pressed="${mode(picked)===m}">${label}</button>`).join('')}</div>
        ${picked.note ? '<small class="acx-page-note acx-who-note">'+esc(picked.note)+'</small>' : ''}
        ${picked.key === 'page_ops' ? '<small class="acx-page-note acx-who-note">Sources: may point any vCenter or NetApp login AAP holds at a new server in the allowed domains.</small>' : ''}</div>
        ${subjects.filter(s => s.object_guid && picked.blocked[s.edipi] === s.object_guid).map(s =>
          `<div class="acx-line acx-tools">Blocked · ${clip(s.name)} ${clip(s.sam)}
          <button class="btn sm" data-unblock="${s.id}" aria-label="Unblock ${esc(s.name)} · ${esc(picked.label)}">Unblock</button></div>`).join('')}` : '';
      out.innerHTML = policy + `<div class="acx-line acx-tools">
        <button class="btn" data-action="add">Add person or group</button></div>
        <table class="${picked.menu ? 'acx-pages' : ''}"><thead><tr><th>Name</th>${roles(picked).map(r => '<th class="acx-role">'+cap(r)+'</th>').join('')}
        <th class="acx-source">Source</th></tr></thead><tbody>${rows}</tbody></table>`;
    }
    picker.onchange = show;
    panel.querySelector('input').oninput = e => options(e.target.value);
    options('');
  }

  function changeList(undo) {
    return '<div class="acx-list">'+[...changes].map(([id,{x,r,value}]) => {
      const revert = undo ? '<button data-undo="'+id+'" class="acx-end acx-link">Undo</button>' : '';
      if (r==='mode') {
        const keep = distinct(holdersAtLoad.filter(s => access(s,x).view).map(s =>
          s.target_type+'/'+(s.edipi || s.object_guid || norm(s.cn)))).length;
        const impact = value==='locked' ? keep+' people and groups keep it, everybody else loses it.' :
          'Everyone who can use the portal gets it, except blocked people.';
        return `<div class="acx-line"><span>This changes ${esc(x.label)} for everyone. ${impact}</span>${revert}</div>`;
      }
      if (personal(current,x) && (r==='view' || r==='block')) {
        const prefix = r==='block' ? 'Unblock' : value ? '+' : '-';
        return `<div class="acx-line"><span>${prefix} ${esc(x.label)} for ${esc(current.name)} only</span>${revert}</div>`;
      }
      return `<div class="acx-line"><b class="${value ? 'c-ok' : 'c-critical'}">${value ? '+' : '−'} ${cap(r)}</b>
        ${clip(title(x))}${revert}</div>`;
    }).join('')+'</div>';
  }
  function drawBar() {
    bar.hidden = !changes.size;
    if (bar.hidden) review = false;
    bar.innerHTML = (review ? changeList(true) : '') + `<div class="acx-line">
      <button class="acx-link" data-action="review" aria-expanded="${review}">${count()} · Review ${chevron}</button>
      <button class="btn acx-end" data-action="reset">Undo all</button>
      <button class="btn pri" data-action="save" ${changes.size ? '' : 'disabled'}>Save ${count()}</button></div>`;
  }
  function render() {
    const focus = document.activeElement;
    const attr = focus.getAttributeNames().find(k => k.startsWith('data-'));
    identity();
    panel.hidden = !current && tab !== 'who';
    if (panel.hidden) panel.innerHTML = '';
    else if (tab==='who') whoPanel();
    else if (tab==='pages') pagePanel();
    else templatePanel();
    drawBar();
    if (focus.dataset.right && !focus.isConnected) {
      root.querySelector(`[data-right="${CSS.escape(focus.dataset.right)}"][data-owner="${focus.dataset.owner}"]`)?.focus({preventScroll:true});
    } else if (attr && !focus.isConnected) root.querySelector(`[${attr}="${CSS.escape(focus.getAttribute(attr))}"]`)?.focus({preventScroll:true});
  }
  function ask(question,yes,no,action,body='') {
    dialog.innerHTML = `<form><h2 id="acx-question">${esc(question)}</h2>${body}
      <div class="btns"><button type="button" class="btn acx-end">${no}</button><button class="btn pri" type="submit">${yes}</button></div></form>`;
    dialog.querySelector('button').onclick = () => dialog.close();
    dialog.querySelector('form').onsubmit = e => {
      e.preventDefault();
      dialog.close();
      action(new FormData(e.target));
    };
    dialog.showModal();
  }
  function localDate(d) {
    return new Date(d.getTime()-d.getTimezoneOffset()*60000).toISOString().slice(0,16).replace('T',' ');
  }
  const reasonField = `<div class="field"><label for="acx-reason">Reason (required)</label><input id="acx-reason" name="reason" maxlength="500" required pattern=".*\\S.*" autofocus placeholder="Ticket or reason for change"></div>`;
  function submitAccess(op, fields) {
    const post = document.getElementById('access-save');
    post.elements.op.value = op;
    for (const [name,value] of Object.entries(fields)) {
      post.append(Object.assign(document.createElement('input'),{type:'hidden',name,value}));
    }
    post.submit();
  }
  let carry = null;   // 1.185.0 re-gate: a split Save keeps its reason and expiry for the pending grant Save
  function save() {
    const stamp = count();
    const site = changingMode();
    const hasRights = [...changes.values()].some(c => c.value === true);
    ask('Save '+stamp+'?', 'Save '+stamp,'Cancel',async form => {
      const fields = {
        ...(!site && {subject:current.cn || current.sam, expected_name:current.name, object_guid:current.object_guid || '',
          target_type:current.target_type}), reason:form.get('reason'), expiry:form.get('expiry') || 'none',
        until:form.get('date') || ''
      };
      const pages = [], grants = [];
      for (const {x,r,value,effective} of changes.values()) {
        const change = {key:x.key,name:title(x),role:r,value};
        if (effective) pages.push({...change,effective:true});
        else if (r === 'mode' || r === 'block') pages.push(change);
        else if (value) grants.push(change);
        else {
          const ids = direct(current,x)[r];
          const legacy = ids.filter(id => id.startsWith('legacy:'));
          const live = ids.filter(id => !id.startsWith('legacy:'));
          if (legacy.length) pages.push({...change,ids:legacy});
          if (live.length) grants.push({...change,ids:live});
        }
      }
      if (!pages.length || !grants.length || (pages.some(c => c.effective) && grants.every(c => c.key.startsWith('page_'))))
        return submitAccess('access-save', {...fields,changes:JSON.stringify([...pages,...grants])});
      // Edit down to View is one step: the page's own ticks go with its View, never in the later Save
      const viewed = new Set(pages.filter(c => c.effective).map(c => c.key));
      for (const c of grants.filter(c => viewed.has(c.key))) pages.push(grants.splice(grants.indexOf(c),1)[0]);
      const post = document.getElementById('access-save');
      async function send(part) {
        const body = new URLSearchParams(new FormData(post));
        for (const [k,v] of Object.entries(fields)) body.set(k,v);
        body.set('split_save','1');
        body.set('changes',JSON.stringify(part));
        const response = await fetch(post.action,{method:'POST',body});
        if (!response.ok) throw Error();
        return response.json();
      }
      let saved = false;
      root.inert = true;
      try {
        const reply = await send(pages);
        post.elements.revision.value = reply.revision;
        if (reply.direct) post.elements.revision_grants.value = reply.revision_grants;
        saved = true;
        for (const {key,role,value,effective} of pages) {
          const id = key+'/'+role;
          if (effective || role === 'block' || viewed.has(key)) {
            const x = item(key);
            x.blocked = reply.blocked[key];
            for (const right of roles(x)) {
              const at = key+'/'+right;
              if (reply.direct[at]) current.direct[at] = reply.direct[at];
              else delete current.direct[at];
            }
          } else {
            const remaining = current.direct[id].filter(g => !g.startsWith('legacy:'));
            if (remaining.length) { current.direct[id] = remaining; continue; }
            delete current.direct[id];
          }
          changes.delete(id);
        }
        // 1.185.0 gate: never two writes in one Save - the grant changes stay pending for their own Save
        carry = {who:current.object_guid || current.cn, reason:fields.reason, expiry:fields.expiry, until:fields.until};
        root.inert = false;
        render();
        ask('Pages saved. Template changes are still pending - press Save again to save them.','OK','Back',()=>{});
      } catch {
        root.inert = false;
        render();
        ask(saved ? 'Pages saved; template/page grants not saved - try again' : 'Pages not saved - try again',
            'OK','Back',()=>{});
      }
    },`${site ? '' : '<p class="sub">'+esc(current.name)+' · '+esc(current.sam)+'</p>'}${changeList(false)}
      ${reasonField}
      <div class="field"><label for="acx-expiry">Expiry · new rights</label><select id="acx-expiry" name="expiry" ${hasRights ? '' : 'disabled'}>
      <option value="none">Never</option><option value="8h">8 hours</option><option value="1d">1 day</option><option value="7d">7 days</option><option value="date">Date</option></select></div>
      <div class="field" hidden><label for="acx-date">Until</label><input type="date" name="date" id="acx-date" min="${localDate(new Date()).slice(0,10)}"></div>`);
    $('#acx-expiry').onchange = e => {
      const date = $('#acx-date');
      date.required = e.target.value === 'date';
      date.parentElement.hidden = date.disabled = !date.required;
    };
    if (!site && carry && carry.who === (current.object_guid || current.cn)) {
      $('#acx-reason').value = carry.reason;
      if (hasRights) {
        $('#acx-expiry').value = carry.expiry;
        $('#acx-date').value = carry.until;
        $('#acx-expiry').dispatchEvent(new Event('change'));
      }
    }
    carry = null;
  }
  root.addEventListener('click', e => {
    const el = e.target.closest('button,input');
    if (!el || el.closest('dialog')) return;
    const d = el.dataset;
    if (d.remove) {
      const grant = current.whole.find(g => g.id === d.remove);
      return ask('Remove whole-portal '+grant.roles.map(cap).join(', ')+' for '+current.name+'?', 'Remove', 'Cancel', form => {
        submitAccess('grant-remove', {grant_id:grant.id, reason:form.get('reason')});
      },reasonField);
    }
    if ('select' in d) return select(subject(d.select));
    if (d.list) { listFilter = d.list; showHolders(); return; }
    if (d.tab) {
      query.value = '';
      tab = d.tab;
      adding = false;
      search();
      review = false;
    } else if (d.fold) {
      if (folded.has(d.fold)) folded.delete(d.fold);
      else folded.add(d.fold);
    } else if (d.bulk) {
      if (changingMode()) return ask('Save or undo page settings first','OK','Back',()=>{});
      const [i,r] = d.bulk.split('/');
      const area = areas[i];
      const list = visible(area).filter(x => roles(x).includes(r) && !inherited(access(current,x),r));
      const on = list.some(x => !access(current,x)[r]);
      list.forEach(x => tick(x,r,on));
    } else if (d.right) {
      const [key,r] = d.right.split('/');
      const owner = subject(d.owner), x = item(key), checked = el.checked;
      el.checked = !checked;
      if (changingMode()) return ask('Save or undo page settings first','OK','Back',()=>{});
      if (owner !== current && changes.size) {
        return ask('Save or undo changes for '+current.name+' first','OK','Back',()=>{});
      }
      current = owner;
      tick(x,r,checked);
    } else if (d.unblock) {
      if (changes.size) return ask('Save or undo your changes first','OK','Back',()=>{});
      current = subject(d.unblock);
      changes.set(picked.key+'/block',{x:picked,r:'block',value:false});
    } else if (d.mode) {
      if (changes.size && !changingMode()) return ask('Save or undo your changes first','OK','Back',()=>{});
      const [key,next] = d.mode.split('/');
      const x = item(key);
      if (mode(x)===next) return;
      stage(x,'mode',next);
    } else if (d.undo) {
      changes.delete(d.undo);
    } else {
      switch (d.action) {
        case 'add': adding = true; search(); query.focus(); return;
        case 'expand': folded.clear(); break;
        case 'fold': areas.forEach(a => folded.add(a)); break;
        case 'review': review = !review; break;
        case 'reset': changes.clear(); break;
        case 'save': return save();
        default: return;
      }
    }
    render();
  });
  const initial = item(new URLSearchParams(location.search).get('tpl'));
  if (initial) { picked = initial; tab = 'who'; }
  search();
  render();
})();
