(() => {
  'use strict';
  const root = document.documentElement;
  const reduce = matchMedia('(prefers-reduced-motion: reduce)');
  const key = 'portal-depth-v2';
  const moving = () => root.hasAttribute('data-depth') && !reduce.matches && !root.classList.contains('motion-off');
  const picker = document.createElement('div');
  picker.id = 'depth-picker';
  picker.setAttribute('role','group');
  picker.setAttribute('aria-label','Depth');
  const caption = document.createElement('span');
  caption.textContent = 'Depth';
  picker.append(caption);
  ['Flat','Lifted','3D'].forEach((label,i) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = label;
    button.value = String(i+1);
    button.onclick = () => {
      try { localStorage.setItem(key,button.value); } catch {}
      select(button.value);
    };
    picker.append(button);
  });
  document.body.append(picker);
  // Metro assigns literal colors by position, with no palette tokens to reuse.
  const filters = document.querySelectorAll('.ftiles .ft');
  if (filters.length) {
    function syncFaces() {
      const metro = root.dataset.skin === 'metro' && root.dataset.depth === '3';
      for (const tile of filters) {
        if (metro) tile.style.setProperty('--d-face',getComputedStyle(tile).backgroundColor);
        else tile.style.removeProperty('--d-face');
      }
    }
    new MutationObserver(syncFaces).observe(root,{attributeFilter:['data-skin','data-depth']});
    syncFaces();
  }
  let lit, underline;
  function reset() {
    lit?.style.removeProperty('--d-x');
    lit?.style.removeProperty('--d-y');
    lit = null;
  }

  // Show the portal's own site nodes instead of the rotating canvas.
  // Leave the user's Globe/Tiles preference intact when returning to Flat.
  const historyPanel = document.getElementById('netmap-history');
  const map = document.getElementById('nm');
  const live = document.getElementById('nm-live');
  const intro = historyPanel && document.querySelector('.hero .lede');
  const originalIntro = intro?.textContent;
  let autoTiles = false;
  function mapView() {
    if (historyPanel && map && live) {
      if (root.dataset.depth) {
        map.after(historyPanel);
        if (intro) intro.textContent = 'Select a site to explore its devices. The last 7 days of network history follow below the map.';
      } else if (historyPanel.previousElementSibling === map) {
        live.before(historyPanel);
        if (intro) intro.textContent = originalIntro;
      }
    }
    const world = document.querySelector('.nm:is([data-view="world"],[data-view="tiles"])');
    if (!world) return;
    const raised = !!root.dataset.depth;
    if (raised ? world.dataset.view !== 'world' : !autoTiles) return;
    const pref = 'site-netmap-world';
    let previous;
    try { previous = localStorage.getItem(pref); } catch {}
    world.querySelector(raised ? '[data-w=tiles]' : '[data-w=globe]')?.click();
    autoTiles = raised;
    try {
      if (previous == null) localStorage.removeItem(pref);
      else localStorage.setItem(pref,previous);
    } catch {}
  }
  document.addEventListener('click',e => {
    if (e.isTrusted && e.target.closest('.nm-wv')) autoTiles = false;
  },true);
  function select(level) {
    reset();
    underline?.cancel();
    if (level === '1') delete root.dataset.depth;
    else root.dataset.depth = level === '2' ? '2' : '3';
    for (const b of picker.querySelectorAll('button'))
      b.setAttribute('aria-pressed',String(b.value === (root.dataset.depth || '1')));
    mapView();
    refresh();
  }
  function restore() {
    let level;
    try { level = localStorage.getItem(key); } catch {}
    const fallback = root.dataset.depthDefault;
    select(['1','2','3'].includes(level) ? level : fallback === 'flat' ? '1' : fallback === 'lifted' ? '2' : '3');
  }
  window.addEventListener('pageshow',e => { if (e.persisted) restore(); });
  window.addEventListener('storage',e => { if (e.key === key || e.key === null) restore(); });
  function motion() {
    if (!moving()) {
      reset();
      underline?.cancel();
    }
  }
  motion();
  reduce.addEventListener('change',motion);
  new MutationObserver(motion).observe(root,{attributeFilter:['class']});
  if (window.NM) {
    const still = NM.still;
    NM.still = () => !!root.dataset.depth || still();
    let first = true;
    NM.on(() => { if (first) requestAnimationFrame(mapView); first = false; });
  }

  // Move only the cast shadow or header highlight, never the glyphs.
  const blocks = '.ft,button.zta-kpi,.vn-tile,.ok-tile:not(.static),.nm-tile';
  document.addEventListener('pointermove',e => {
    if (root.dataset.depth !== '3' || !moving() || e.pointerType === 'touch') return;
    const block = e.target.closest(blocks);
    const target = block || e.target.closest('.hero,.dm-heading,.vn-cmdbar');
    if (lit !== target) reset();
    if (!target) return;
    const r = target.getBoundingClientRect();
    if (!r.width || !r.height) return;
    lit = target;
    const axis = v => Math.max(-1,Math.min(1,2*v-1));
    const x = axis((e.clientX-r.left)/r.width), y = axis((e.clientY-r.top)/r.height);
    lit.style.setProperty('--d-x',block ? Math.round(-3*x)+'px' : Math.round(76+x*5)+'%');
    lit.style.setProperty('--d-y',block ? Math.round(-2*y)+'px' : Math.round(35+y*7)+'%');
  });
  document.addEventListener('pointerleave',reset);
  window.addEventListener('blur',reset);

  // The Demands app replaces its tab bar, so measure before the click.
  const bars = '.dm-tabs,.vn-tabs-list,[role=tablist]';
  const selected = 'button.dm-active,[aria-selected=true]';
  document.addEventListener('click',e => {
    const bar = e.target.closest(bars);
    if (!bar || !moving()) return;
    const index = [...document.querySelectorAll(bars)].indexOf(bar);
    const from = bar.querySelector(selected)?.getBoundingClientRect();
    if (!from?.width) return;
    requestAnimationFrame(() => {
      const current = document.querySelectorAll(bars)[index]?.querySelector(selected);
      if (!current || !moving()) return;
      const to = current.getBoundingClientRect();
      if (!to.width || Math.abs(from.bottom-to.bottom)>8) return;
      const dx = Math.round(from.left-to.left+.05*(from.width-to.width));
      underline?.cancel();
      underline = current.animate([
        {left:Math.round(to.width*.05)+dx+'px', width:Math.round(from.width*.9)+'px'},
        {left:Math.round(to.width*.05)+'px', width:Math.round(to.width*.9)+'px'}
      ],{pseudoElement:'::after',duration:220,easing:'ease-out'});
    });
  },true);

  function severity(tile) {
    const value = tile.querySelector('.vn-tile-big');
    const n = parseFloat(totals.get(value) ?? value?.textContent);
    const sub = tile.querySelector('.vn-tile-sub')?.textContent || '';
    const limits = tile.textContent.match(/Lim (\d+)\/(\d+)/);
    switch (tile.dataset.tileId) {
      case 't-p1': return tile.matches('.t-red') ? 'crit' : tile.matches('.t-amber') ? 'warn' : 'base';
      case 't-vi': return /[1-9]\d* down/.test(sub) ? 'crit' : 'base';
      case 't-gov': return n || /[1-9]\d* (>|ESXi drift|orphan)/.test(sub) ? 'warn' : 'base';
      case 't-na':
        if (n >= (tile.dataset.aggrCrit ?? 97)) return 'crit';
        if (n >= (tile.dataset.aggrWarn ?? 85)) return 'warn';
        if (/[1-9]\d* (snap overflow|SM issue)/.test(sub)) return 'warn';
        break;
    }
    return !limits ? 'base' : n >= +limits[2] ? 'crit' : n >= +limits[1] ? 'warn' : 'base';
  }
  // Home and Jobs have native count-ups. Animate only extra headline values,
  // never table cells, limits or chart data. Stop if the portal updates a value.
  const seen = new Set(), totals = new WeakMap();
  function count(el,i) {
    const id = el.className + ':' + i;
    const node = el.firstChild;
    const original = node?.nodeValue;
    const match = original?.match(/^(\d+(?:\.\d+)?)(.*)$/);
    if (!match || !+match[1] || seen.has(id) || !moving() || !el.offsetWidth) return;
    const precision = match[1].split('.')[1]?.length || 0;
    seen.add(id);
    totals.set(el,original);
    let last = original;
    const start = performance.now();
    function frame(t) {
      if (!el.isConnected || node.nodeValue !== last) { totals.delete(el); return; }
      const p = moving() ? Math.min(1,Math.max(0,(t-start)/540)) : 1;
      const amount = +match[1]*(1-(1-p)**3);
      last = p === 1 ? original : amount.toFixed(precision)+match[2];
      node.nodeValue = last;
      if (p < 1) requestAnimationFrame(frame);
      else totals.delete(el);
    }
    requestAnimationFrame(frame);
  }
  const until = performance.now()+2000;
  function refresh() {
    document.querySelectorAll('.vn-tile').forEach(tile => {
      if (!root.dataset.depth) {
        delete tile.dataset.severity;
        if (tile.hasAttribute('data-depth-focus')) {
          tile.removeAttribute('tabindex');
          tile.removeAttribute('data-depth-focus');
        }
        return;
      }
      tile.dataset.severity = severity(tile);
      if (!tile.hasAttribute('tabindex')) {
        tile.dataset.depthFocus = '';
        tile.tabIndex = 0;
      }
    });
    if (performance.now() < until)
      document.querySelectorAll('.vn-tile-big,.ok-tile .v,.zta-kpi-num,.dm-count,.nm-tm,.dm-foot > span:first-child').forEach(count);
  }
  document.addEventListener('keydown',e => {
    if (root.dataset.depth && e.target.matches('.vn-tile') && ['Enter',' '].includes(e.key)) {
      e.preventDefault(); e.target.click();
    }
  });
  restore();
  const observer = new MutationObserver(refresh);
  observer.observe(document.body,{childList:true,subtree:true});
  if (!document.querySelector('.vn-root')) setTimeout(() => observer.disconnect(),2100);
})();
