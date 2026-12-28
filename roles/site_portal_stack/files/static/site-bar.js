// Shared by shell() pages. The portal.js helpers create text nodes and check portal paths.
(() => {
  "use strict";
  const user = document.querySelector(".b-user"), menu = $("b-usermenu");
  if (!user || !menu) return;
  const input = $("b-find"), list = $("b-findlist"), trigger = document.querySelector(".tofix-trigger");

  function button(label, action, cls = "btn sm") {
    const b = el("button", cls, label);
    b.type = "button";
    b.addEventListener("click", action);
    return b;
  }
  function toggleMenu(open) {
    menu.hidden = !open;
    user.setAttribute("aria-expanded", String(open));
  }
  user.addEventListener("click", () => toggleMenu(menu.hidden));
  document.addEventListener("keydown", e => {
    if (e.key === "Escape" && !menu.hidden) {
      toggleMenu(false);
      user.focus();
    }
  });
  function outside(e) {
    if (!user.contains(e.target) && !menu.contains(e.target)) toggleMenu(false);
    if (input && !input.parentNode.contains(e.target)) closeList();
  }
  document.addEventListener("click", outside);
  document.addEventListener("focusin", outside);

  function sheet(id, title, opener) {
    const panel = el("dialog", "b-sheet"), head = el("header", "b-shd"), body = el("div", "b-sbody");
    const heading = el("h2", "", title);
    heading.id = id + "-title";
    panel.id = id;
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-labelledby", heading.id);
    head.append(heading, button("Close", () => panel.close()));
    panel.append(head, body);
    panel.addEventListener("close", () => {
      if (opener === trigger) trigger.setAttribute("aria-expanded", "false");
      panel.remove();
      opener.focus({preventScroll:true});
    });
    document.body.append(panel);
    panel.showModal();
    return body;
  }
  function nextButtons(box, buttons) {
    for (const b of buttons || []) {
      const link = siteLink(b.label, b.href, "btn sm");
      if (!link) continue;
      const line = el("div", "b-where");
      line.append(link, groupTag(b.group));
      if (b.approval) line.append(mark("wait", "s-warning", "needs approval"));
      box.append(line);
    }
  }
  function failed(box, error, retry) {
    box.replaceChildren(el("p", "note bad", "Could not read this list (" + (error.status || error.message) + ")."),
                        button("Try again", retry));
  }
  function hostFacts(h) {
    return [h.os, h.site, h.group, h.ip].filter(Boolean).join(" - ");
  }
  function hostSheet(name) {
    const box = sheet("host-sheet", name, input);
    async function read() {
      box.textContent = "Reading ...";
      try {
        const h = await call("api/host/" + encodeURIComponent(name));
        box.replaceChildren(el("p", "muted-line", hostFacts(h)));
        for (const card of h.cards) {
          const row = el("section", "card b-scard"), title = el("div", "b-where");
          const [tone, word] = {ok:["ok","OK"], warn:["warning","Warning"], crit:["critical","Critical"],
                                none:["info","None"], notread:["info","Not read"]}[card.sev] || ["info","Not read"];
          title.append(el("b", "", card.label), el("span", "chip s-" + tone, word));
          row.append(title, el("div", "", card.headline));
          const link = siteLink(card.open_label || "Open", card.href, "btn sm");
          if (link) row.append(link);
          box.append(row);
        }
        box.append(el("h3", "", "Next steps"));
        nextButtons(box, h.next);
        if (!h.next.length) box.append(el("p", "muted-line", "No next steps for this host."));
      } catch (e) {
        const code = " (" + (e.body?.code || e.status) + ")";
        if (e.status === 404) box.textContent = "No host named " + name + " in the inventory." + code;
        else if (e.status === 403) box.textContent = "You may not look up hosts here" + code;
        else failed(box, e, read);
      }
    }
    read();
  }

  let serial = 0, timer, selected = -1, options = [];
  function closeList() {
    serial++;
    clearTimeout(timer);
    list.hidden = true;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
    options = [];
    selected = -1;
  }
  function showResults(data, query) {
    list.replaceChildren();
    for (const key of ["hosts", "jobs", "tickets", "reports"]) {
      if (!data[key]?.length) continue;
      const title = key[0].toUpperCase() + key.slice(1);
      const group = el("div", "b-results");
      group.setAttribute("role", "group");
      group.setAttribute("aria-label", title);
      group.append(el("b", "b-hint", title));
      for (const result of data[key]) {
        const host = key === "hosts";
        const text = host ? result.name : [result.number, result.title].filter(Boolean).join(" ");
        const row = host ? button("", () => { closeList(); hostSheet(result.name); }, "b-option")
                         : siteLink(text, result.href, "b-option");
        if (!row) continue;
        if (host) row.append(el("b", "", text), el("small", "", hostFacts(result) + " · " + result.open + " open"));
        row.setAttribute("role", "option");
        row.setAttribute("aria-selected", "false");
        row.id = "b-result-" + options.length;
        row.tabIndex = -1;
        row.addEventListener("mousedown", e => e.preventDefault());
        group.append(row);
        options.push(row);
      }
      if (data.more?.[key]) group.append(el("small", "b-hint", "+" + data.more[key] + " more"));
      if (group.querySelector(".b-option")) list.append(group);
    }
    if (!options.length) list.append(el("p", "b-hint", "No host named “" + query + "” - and no job, ticket or report with it. Try 2 letters or more."));
  }
  if (input && list) input.addEventListener("input", () => {
    closeList();
    const q = input.value.trim(), request = serial;
    if (q.length < 2 || q.length > 80) return;
    timer = setTimeout(async () => {
      try {
        const data = await call("api/find?q=" + encodeURIComponent(q));
        if (request !== serial) return;
        showResults(data, q);
      } catch (e) {
        if (request !== serial) return;
        list.textContent = "Search failed (" + (e.status || e.message) + "). Try again.";
      }
      list.hidden = false;
      input.setAttribute("aria-expanded", "true");
    }, 250);
  });
  if (input && list) input.addEventListener("keydown", e => {
    if (e.key === "Escape") {
      e.preventDefault();
      closeList();
      input.focus();
    } else if (options.length && e.key === "Enter") {
      e.preventDefault();
      options[Math.max(0, selected)].click();
    } else if (options.length && ["ArrowUp", "ArrowDown"].includes(e.key)) {
      e.preventDefault();
      if (selected >= 0) options[selected].setAttribute("aria-selected", "false");
      selected = e.key === "ArrowDown" ? (selected + 1) % options.length : (selected <= 0 ? options.length : selected) - 1;
      const row = options[selected];
      row.setAttribute("aria-selected", "true");
      input.setAttribute("aria-activedescendant", row.id);
      row.scrollIntoView({block:"nearest"});
    }
  });

  function command(cmd) {
    const box = el("div", "b-command"), head = el("div", "b-where");
    const pre = el("pre"), code = el("code", "", cmd.text);
    pre.append(code);
    const copy = button("Copy", async () => {
      try {
        await navigator.clipboard.writeText(code.textContent);
        copy.textContent = "Copied";
      } catch {
        const range = document.createRange(), selection = window.getSelection();
        range.selectNodeContents(code);
        selection.removeAllRanges();
        selection.addRange(range);
        copy.textContent = "Press Ctrl+C";
      }
    });
    head.append(el("span", "chip n", cmd.os), cmd.label);
    if (cmd.changes === true) head.append(mark("wait", "s-warning", "changes the host"));
    head.append(copy);
    box.append(head, pre);
    return box;
  }
  function itemRow(item, opened) {
    const row = el("li", "card b-row"), facts = el("div", "b-where");
    row.dataset.sev = item.sev;
    row.dataset.id = item.id;
    const severity = {crit:"Critical", warn:"Warning", info:"Info"}[item.sev];
    const dot = el("span", "b-dot");
    dot.title = severity;
    dot.setAttribute("role", "img");
    dot.setAttribute("aria-label", severity);
    const content = el("div", "b-main");
    facts.append(el("span", "", item.where), el("span", "", siteDate(item.age)));
    const source = siteLink(item.source.label, item.source.href);
    if (source) facts.append(source);
    if (item.ticket) facts.append(el("span", "chip n", item.ticket));
    const fix = el("details", "b-fix");
    fix.open = opened.has(String(item.id));
    fix.append(el("summary", "", "How to fix"), el("p", "", item.problem));
    if (item.next.length) {
      const steps = el("ol");
      for (const step of item.next) steps.append(el("li", "", step));
      fix.append(steps);
    }
    for (const cmd of item.commands) fix.append(command(cmd));
    nextButtons(fix, item.buttons);
    if (item.by_hand) fix.append(el("p", "muted-line", item.by_hand));
    content.append(el("b", "b-title", item.title), facts, fix);
    row.append(dot, content);
    return row;
  }

  function render(container, data, opts = {}) {
    const opened = new Set(Array.from(container.querySelectorAll(".b-row:has(.b-fix[open])"), r => r.dataset.id));
    const quiet = el("details", "b-quiet"), counts = el("div", "b-counts");
    quiet.open = !!container.querySelector(".b-quiet[open]");
    const head = el("div", "b-shd"), items = data.items;
    const errors = data.sources.filter(s => !s.ok);
    if (items.length || !errors.length) head.append(el("b", "", data.n + " to fix - " + data.crit + " critical - at " + data.at));
    if (opts.refresh) head.append(button("Refresh", opts.refresh));
    const main = el("ul", "b-work"), folded = el("ul", "b-work");
    const rows = items.map(item => {
      const row = itemRow(item, opened);
      (item.quiet ? folded : main).append(row);
      return row;
    });
    quiet.append(el("summary", "", "Show " + folded.children.length + " quiet lines"), folded);
    const matches = (item, key) => key === "all" || item.sev === key || item.kind === key;
    function select(key) {
      for (const b of counts.children) b.setAttribute("aria-pressed", String(b.dataset.filter === key));
      for (const [i, row] of rows.entries()) row.hidden = !matches(items[i], key);
      quiet.hidden = key !== "all" || !data.quiet;
      // A filter includes its quiet matches, in the order the server gave them.
      for (const [i, row] of rows.entries()) (key === "all" && items[i].quiet ? folded : main).append(row);
    }
    for (const [key, word] of [["all","All"], ["crit","Critical"], ["warn","Warnings"], ["report","Reports"],
                               ["ticket","Tickets"], ["cert","Certificates"]]) {
      const n = items.filter(item => matches(item, key)).length;
      if (!n) continue;
      const b = button(word + " " + n, () => select(key), "chip n");
      b.dataset.filter = key;
      counts.append(b);
    }
    const current = container.querySelector('.b-counts [aria-pressed="true"]')?.dataset.filter;
    select(Array.from(counts.children).some(b => b.dataset.filter === current) ? current : "all");
    container.replaceChildren(head);
    if (items.length) container.append(counts, main, quiet);
    else if (!errors.length) container.append(el("p", "empty", "Nothing to fix right now."));
    for (const s of errors) container.append(el("p", "note warn", s.label + " could not be read - " + s.why));
    for (const s of data.sources) if (s.note) container.append(el("p", "note", s.note));
  }

  // the lines of this page only, counted again
  function onlyFor(data, only) {
    if (!only) return data;
    const items = data.items.filter(i => i.id.startsWith(only + ":")), open = items.filter(i => !i.quiet);
    return {...data, items, n: open.length, crit: open.filter(i => i.sev === "crit").length, quiet: items.length - open.length,
            sources: data.sources.filter(s => s.key === only)};
  }

  function loadFix(box, only) {
    async function read() {
      if (box.getAttribute("aria-busy") === "true") return;
      box.setAttribute("aria-busy", "true");
      if (!box.childElementCount) box.textContent = "Reading ...";
      try {
        const all = await call("api/tofix"), data = onlyFor(all, only);
        render(box, data, {refresh:read});
        if (all.n > data.n) box.append(siteLink("See all " + all.n + " to fix on Actions", BASE + "actions", "btn sm"));
        if ($("tofix-n")) $("tofix-n").textContent = " (" + data.n + ")";
      } catch (e) {
        failed(box, e, read);
      } finally {
        box.removeAttribute("aria-busy");
      }
    }
    read();
  }

  let lastRuns;
  function recent(data) {
    const box = $("b-recent"), jobs = (data.recent || []).slice(0, 5);
    const off = document.querySelectorAll("#agrid .tcard.off").length || data.off;
    const signature = JSON.stringify([jobs, off]);
    if (signature === lastRuns) return;
    lastRuns = signature;
    const runs = el("ul", "b-work");
    for (const j of jobs) {
      const row = el("li", "card b-where");
      row.append(siteLink(j.title, BASE + "jobs/" + encodeURIComponent(j.id)), groupTag(j.grp),
                 j.waiting ? chip("waiting", "Waiting for approval") : chip(j.status || j.group));
      const again = j.again ? siteLink("Run again", j.again, "btn sm") : null;
      if (again) row.append(again);
      runs.append(row);
    }
    const fold = el("details", "card b-off");
    fold.open = !!box.querySelector(".b-off[open]");
    box.replaceChildren(el("h2", "", "My last runs"), runs);
    if (!jobs.length) box.append(el("p", "empty", "No runs yet."));
    if (off > 0) {
      fold.append(el("summary", "", off + " actions are off - why"),
                  "Open Details on the Actions page to see why each action is off.", siteLink("Actions", BASE + "actions", "btn sm"));
      box.append(fold);
    }
  }
  window.SiteToFix = {render, recent};
  if (trigger) trigger.addEventListener("click", () => {
    trigger.setAttribute("aria-expanded", "true");
    loadFix(sheet("tofix-panel", "To fix", trigger), trigger.dataset.only);
  });
  if ($("tofix-start")) loadFix($("tofix-start"));
})();
