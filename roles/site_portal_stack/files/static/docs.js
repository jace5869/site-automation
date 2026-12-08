/* Local documentation search and table layout. Navigation also works without script. */
(function () {
  'use strict';
  const form = document.getElementById('docs-search');
  if (!form) return;
  const query = document.getElementById('docs-query');
  const results = document.getElementById('docs-results');
  const groups = document.getElementById('docs-groups');
  const base = form.dataset.base;
  let index;

  function readIndex() {
    if (!index) {
      index = fetch(base + 'search.json').then(response => {
        if (!response.ok) throw new Error('Search index unavailable');
        return response.json();
      }).catch(error => {
        index = null;
        throw error;
      });
    }
    return index;
  }

  function resultLabel(element, value) {
    value.split(/(?<=[_./-])(?=\S)/).forEach((part, i) => {
      if (i) element.append(document.createElement('wbr'));
      element.append(part);
    });
  }

  async function search() {
    const term = query.value.trim().toLowerCase();
    groups.hidden = Boolean(term);
    results.hidden = !term;
    results.replaceChildren();
    if (!term) return;
    try {
      const library = await readIndex();
      if (term !== query.value.trim().toLowerCase()) return;
      const matches = [];
      for (const doc of library) {
        const heading = doc.sections.find(s => s.heading.toLowerCase().includes(term));
        const title = doc.title.toLowerCase().includes(term);
        const section = heading || doc.sections.find(s => s.text.toLowerCase().includes(term));
        if (title || section) matches.push({doc, section, rank:heading ? 0 : title ? 1 : 2});
      }
      matches.sort((a, b) => a.rank - b.rank);
      results.replaceChildren();
      for (const {doc, section} of matches) {
        const link = document.createElement('a');
        link.href = base + encodeURIComponent(doc.slug) +
          (section && section.id ? '#' + encodeURIComponent(section.id) : '');
        resultLabel(link, doc.title);
        if (section && section.heading) {
          const label = document.createElement('small');
          resultLabel(label, section.heading);
          link.append(label);
        }
        results.append(link);
      }
      if (!matches.length) results.textContent = 'No documents found.';
    } catch (error) {
      if (term === query.value.trim().toLowerCase()) results.textContent = 'Documentation search unavailable.';
    }
  }

  query.addEventListener('input', search);
  form.addEventListener('submit', async event => {
    event.preventDefault();
    await search();
    const first = results.querySelector('a');
    if (first) location.assign(first.href);
  });

  // Preserve natural column widths. When their combined minimum exceeds the panel,
  // keep every cell and its column label together in a vertically stacked row.
  const text = document.querySelector('.docs-text');
  const tables = Array.from(text.querySelectorAll('table'));
  function fitTables() {
    for (const table of tables) table.classList.remove('docs-stacked');
    const wide = tables.filter(table => {
      const parent = table.parentElement;
      const style = getComputedStyle(parent);
      const available = parent.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
      return table.offsetWidth > available + 1;
    });
    for (const table of wide) {
      if (!table.tHead) continue;
      if (!table.dataset.labelled) {
        const headers = Array.from(table.tHead.rows[0].cells, cell => cell.textContent);
        for (const body of table.tBodies) {
          for (const row of body.rows) {
            for (const cell of row.cells) cell.dataset.label = headers[cell.cellIndex] || '';
          }
        }
        table.dataset.labelled = 'true';
      }
      table.classList.add('docs-stacked');
    }
  }
  let frame;
  function scheduleFit() {
    cancelAnimationFrame(frame);
    frame = requestAnimationFrame(fitTables);
  }
  fitTables();
  let width = text.clientWidth;
  new ResizeObserver(() => {
    if (width !== text.clientWidth) {
      width = text.clientWidth;
      scheduleFit();
    }
  }).observe(text);
  new MutationObserver(scheduleFit).observe(document.documentElement, {attributes:true, attributeFilter:['data-skin']});
  document.fonts.addEventListener('loadingdone', scheduleFit);
})();
