(() => {
  'use strict';
  const root = document.documentElement;
  const reduce = matchMedia('(prefers-reduced-motion: reduce)');
  try { localStorage.removeItem('portal-depth-v2'); } catch {}
  const moving = () => !reduce.matches && !root.classList.contains('motion-off');
  let underline;
  function motion() {
    if (!moving()) underline?.cancel();
  }
  motion();
  reduce.addEventListener('change',motion);
  new MutationObserver(motion).observe(root,{attributeFilter:['class']});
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

  // Home and Jobs have native count-ups. Animate only extra headline values,
  // never table cells, limits or chart data. Stop if the portal updates a value.
  const seen = new Set();
  function count(el,i) {
    const id = el.className + ':' + i;
    const node = el.firstChild;
    const original = node?.nodeValue;
    const match = original?.match(/^(\d+(?:\.\d+)?)(.*)$/);
    if (!match || !+match[1] || seen.has(id) || !moving() || !el.offsetWidth) return;
    const precision = match[1].split('.')[1]?.length || 0;
    seen.add(id);
    let last = original;
    const start = performance.now();
    function frame(t) {
      if (!el.isConnected || node.nodeValue !== last) return;
      const p = moving() ? Math.min(1,Math.max(0,(t-start)/540)) : 1;
      const amount = +match[1]*(1-(1-p)**3);
      last = p === 1 ? original : amount.toFixed(precision)+match[2];
      node.nodeValue = last;
      if (p < 1) requestAnimationFrame(frame);
    }
    requestAnimationFrame(frame);
  }
  const until = performance.now()+2000;
  function refresh() {
    document.querySelectorAll('.vn-tile').forEach(tile => {
      if (!tile.hasAttribute('tabindex')) tile.tabIndex = 0;
    });
    if (performance.now() < until)
      document.querySelectorAll('.vn-tile-big,.ok-tile .v,.zta-kpi-num,.dm-count,.dm-foot > span:first-child').forEach(count);
  }
  document.addEventListener('keydown',e => {
    if (e.target.matches('.vn-tile') && ['Enter',' '].includes(e.key)) {
      e.preventDefault(); e.target.click();
    }
  });
  refresh();
  const observer = new MutationObserver(refresh);
  observer.observe(document.body,{childList:true,subtree:true});
  if (!document.querySelector('.vn-root')) setTimeout(() => observer.disconnect(),2100);
})();
