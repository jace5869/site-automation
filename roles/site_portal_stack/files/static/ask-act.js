/* Ask ACT. Keep the current conversation in this tab only. */
(() => {
  "use strict";
  const config = document.getElementById("ask-act").dataset;
  const endpoint = config.base + "api/ask-act";
  const report = !!config.key;
  const $ = sel => document.querySelector(sel);
  const all = sel => Array.from(document.querySelectorAll(sel));
  const containers = !report && $("#containers");
  const paths = {
    ai: "M10 3Q10 11 2 12Q10 13 10 21Q11 13 19 12Q11 11 10 3Z M19 2v6 M16 5h6 M19 17v4 M17 19h4",
    clock: "M3 12a9 9 0 1 0 3-6L3 9m0-5v5h5m4-2v5l4 2", close: "M5 5l14 14M19 5 5 19",
    send: "M12 20V4m-7 7 7-7 7 7", lock: "M5 10h14v11H5z M8 10V7a4 4 0 0 1 8 0v3M12 14v3",
    copy: "M8 8h12v13H8z M15 5V3H4v13h1", save: "M6 3h12v18l-6-4-6 4z",
    up: "M6 10v11H2V10z M6 10l5-7q4-1 2 7h7q2 0 1 4l-2 7H6",
    down: "M6 14V3H2v11z M6 14l5 7q4 1 2-7h7q2 0 1-4l-2-7H6"
  };
  function icon(name) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    const path = document.createElementNS(svg.namespaceURI, "path");
    path.setAttribute("d", paths[name]);
    svg.append(path);
    return svg;
  }
  function el(tag, cls, text = "") {
    const node = document.createElement(tag);
    node.className = cls;
    node.textContent = text;
    return node;
  }
  function button(label, fn, cls = "", symbol = "", hide = false) {
    const b = el("button", cls, hide ? "" : label);
    b.type = "button";
    if (symbol) b.prepend(icon(symbol));
    if (hide) { b.title = label; b.setAttribute("aria-label", label); }
    b.onclick = fn;
    return b;
  }

  // Capture original order before any sort. Published reports defer rows past 100.
  const rows = [], numbers = new Map();
  if (report) {
    for (const tr of all("tr,script.defer-main,script.defer-mini")) {
      if (tr.parentElement.closest("tr") || tr.matches(".xr,.pt-fold")) continue;
      if (tr.tagName === "SCRIPT") {
        const table = tr.closest("table");
        for (const id of JSON.parse(tr.dataset.ids || "[]")) {
          numbers.set(id, rows.length + 1);
          rows.push(() => {
            if (tr.isConnected && table._expand) { table._expand(); table._capApply(); }
            return document.getElementById(id);
          });
        }
      } else if (Array.from(tr.cells).some(c => c.tagName === "TD")) {
        numbers.set(tr, rows.length + 1);
        rows.push(() => tr);
      }
    }
  }
  let current;
  // Only this page knows the original fleet selection for each answer.
  const fleetIds = new Map();
  const sections = {
    "S:tap": ["TAP", ".dm-tap"], "S:discussion": ["Discussion", "#discussion"],
    "S:review": ["ACT review", ".dm-records"], "S:fields": ["Fields", ".dm-cover"]
  };
  function citations(reply, context, files = [], ids) {
    const refs = el("div", "ask-refs"), seen = new Map();
    // History has no original payload. Only link targets still on this page.
    const sent = context && new Set(Array.from(context.matchAll(/^(R\d+|S:[a-z]+)(?= |$)/gm), m => m[1]));
    function source(ref) {
      if (!report && /^S:file-[1-9]\d*$/.test(ref)) {
        const id = ref.slice(7);
        if (!$('.dm-records[data-files~="' + id + '"]')) return;
        const file = files.find(f => f.id === ref);
        if (sent && !file?.state.match(/^(sent$|shortened )/)) return;
        const label = "File " + id;
        return {short: label, label, title: file?.name || label};
      }
      if (sent && !sent.has(ref)) return;
      if (/^R[1-9]\d*$/.test(ref) && !report && current?.container) {
        const id = ids?.get(ref);
        if (!id) return;
        const node = current.container.row(id);
        return {short: ref, label: "Row " + ref.slice(1), title: node?.textContent.trim().slice(0, 100) || ref};
      }
      if (report) {
        if (!/^R[1-9]\d*$/.test(ref)) return;
        const n = Number(ref.slice(1)), cell = rows[n - 1]?.()?.cells[0];
        if (!cell) return;
        const copy = cell.cloneNode(true);
        copy.querySelectorAll(".ask-row").forEach(node => node.remove());
        const title = copy.textContent.trim().replace(/\s+/g, " ");
        copy.querySelectorAll("details").forEach(node => node.remove());
        const name = copy.textContent.trim().replace(/\s+/g, " ") || title;
        return {short: ref, label: "Row " + n + " · " + Array.from(name).slice(0, 40).join(""), title};
      }
      const section = sections[ref];
      if (section && $(section[1])) return {short: section[0], label: section[0], title: section[0]};
    }
    function append(text) {
      let start = 0;
      for (const match of text.matchAll(/\[(R\d+|S:[\w.-]+)\]/gi)) {
        reply.append(text.slice(start, match.index));
        start = match.index + match[0].length;
        const id = match[1], ref = id[0].toUpperCase() + id.slice(1).toLowerCase();
        if (!seen.has(ref)) {
          const info = source(ref);
          seen.set(ref, info);
          if (info) {
            const chip = button(info.label, () => showSource(ref, ids?.get(ref)));
            chip.title = info.title;
            refs.append(chip);
          }
        }
        const info = seen.get(ref);
        if (!info) reply.append(id);
        else {
          const pill = button(info.short, () => showSource(ref, ids?.get(ref)), "ask-cite");
          pill.title = info.title;
          reply.append(pill);
        }
      }
      reply.append(text.slice(start));
    }
    return {refs, append};
  }
  function showSource(ref, id) {
    let source;
    if (current?.container) {
      source = current.container.source(ref, id);
    } else if (report) {
      source = rows[Number(ref.slice(1)) - 1]?.();
      if (!source) return;
      if (source._c) {
        const tb = source.closest("table");
        tb._open = true;
        tb._capApply();
      }
      source.hidden = false;
      source.classList.remove("hide");
      source.querySelector('.xb[aria-expanded="false"]')?.click();
      const evidence = source.querySelector("details");
      if (evidence) evidence.open = true;
    } else if (ref.startsWith("S:file-")) {
      $('[data-act="tab/Artifacts"]')?.click();
      $('[data-act="label-filter/All labels"]')?.click();
      source = $("#dm-file-" + ref.slice(7));
    } else {
      if (ref === "S:review") $('[data-act="tab/ACT review"]')?.click();
      source = $(sections[ref][1]);
    }
    if (!source) return;
    close();
    for (let p = source; p; p = p.parentElement) if (p.tagName === "DETAILS") {
      p.hidden = false;
      p.open = true;
    }
    source.classList.add("ask-highlight");
    source.scrollIntoView({block: "center"});
    setTimeout(() => source.classList.remove("ask-highlight"), 5500);
  }
  function scope() {
    if (!report) return {description: "this demand, TAP, review, discussion and attachments"};
    const visible = [], checked = [];
    let filtered = false;
    for (const tr of all("tr")) {
      const n = numbers.get(tr) || numbers.get(tr.id);
      if (!n) continue;
      if (tr.querySelector('input[type="checkbox"]:checked') || tr.matches('[aria-selected="true"],.selected')) checked.push(n);
      // A row folded by the publisher's display cap still matches the filter.
      if ((tr.hidden && !tr._c) || tr.matches(".hide") || tr.parentElement.closest("[hidden]")) filtered = true;
      else visible.push(n);
    }
    const filters = all('input[type="search"],.find input,.tw input[type="text"],select:not(#look),button[aria-pressed="true"]')
      .filter(e => !e.closest("#ask-panel"))
      .map(e => e.tagName === "BUTTON" ? e.textContent.trim() : e.value).filter(Boolean).join(" · ");
    const selected = current.row ? [current.row] : checked;
    const selection = selected.length ? selected : filtered ? visible : null;
    return {filters, selection, description: "this report (" + rows.length + " rows), " +
      (filtered ? "filters applied · " + visible.length + " shown" : "no filters") + ", " +
      (current.row ? "R" + current.row + " selected" : selected.length ? selected.length + " selected" : "no selection")};
  }
  function prompts(title) {
    if (containers) return ["What needs attention first?", "Explain the warnings", "What should I check next?"];
    if (!report) return ["What is missing from the TAP?", "Summarize the discussion"];
    if (/log analysis|logs/i.test(title)) return ["Summarize the errors", "Which hosts are related?", "Draft a ticket"];
    if (/vmware|storage|netapp/i.test(title)) return ["Where is capacity tight?", "Explain storage alarms", "Which cluster needs review?"];
    if (/AAP/i.test(title)) return ["What needs fixing first?", "Why did these jobs fail?", "Explain capacity"];
    return ["What needs fixing first?", "Summarize the findings", "Draft a ticket"];
  }
  function close() {
    if (!current) return;
    current.cancel();
    current.panel.hidden = true;
    current.trigger.setAttribute("aria-expanded", "false");
    current.trigger.focus({preventScroll: true});
  }
  document.addEventListener("keydown", e => {
    if (!current) return;
    if (e.altKey && e.code === "KeyA") {
      e.preventDefault();
      if (current.panel.hidden) current.open(); else close();
    } else if (e.key === "Escape" && !current.panel.hidden) { e.preventDefault(); close(); }
  });

  async function stream(response, onEvent) {
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let pending = "";
    while (true) {
      const part = await reader.read();
      if (part.done) break;
      pending += part.value;
      const records = pending.split(/\r?\n\r?\n/);
      pending = records.pop();
      for (const record of records) {
        const event = /^event: *(.*)$/m.exec(record), data = /^data: *(.*)$/m.exec(record);
        if (event && data) await onEvent(event[1], JSON.parse(data[1]));
      }
    }
  }

  function duration(seconds) {
    return Math.floor(seconds / 60) + ":" + String(Math.floor(seconds % 60)).padStart(2, "0");
  }

  function progress(turn, reply) {
    const line = el("div", "ask-progress"), glyph = el("span", "ask-spinner", "✻");
    const label = el("span", "ask-step"), timer = el("span", "ask-timer", "0:00");
    glyph.setAttribute("aria-hidden", "true");
    label.setAttribute("role", "status");
    line.append(glyph, label, timer);
    turn.insertBefore(line, reply);
    const reduced = matchMedia("(prefers-reduced-motion: reduce)");
    const start = performance.now(), steps = [];
    const elapsed = () => (performance.now() - start) / 1000;
    let current, caption, model, counts, frame = 0, waiting = false, finished = false;
    const frames = "✻✶✳✢·";
    const tick = setInterval(() => {
      const now = elapsed(), time = duration(now);
      if (timer.textContent !== time) timer.textContent = time;
      frame = reduced.matches ? 0 : (frame + 1) % frames.length;
      if (glyph.textContent !== frames[frame]) glyph.textContent = frames[frame];
      if (current?.step === "asking" && !waiting && now - current.since >= 30) {
        waiting = true;
        caption.append(" - still waiting on GenAI, Stop to cancel");
      }
    }, 120);

    function update(data) {
      if (finished || current?.step === data.step) return;
      current = {...data, since: elapsed()};
      steps.push(current);
      if (data.model) model = data.model;
      if (data.step === "masking") counts = data;
      const previous = caption;
      caption = el("span", "ask-caption", data.text);
      label.replaceChildren(caption);
      if (previous && !reduced.matches) {
        previous.className = "ask-previous";
        previous.setAttribute("aria-hidden", "true");
        label.append(previous);
        setTimeout(() => previous.remove(), 160);
      }
    }

    function finish(state, message) {
      if (finished) return;
      finished = true;
      clearInterval(tick);
      const total = elapsed();
      if (state !== "done") {
        line.className = "ask-" + state;
        line.setAttribute("role", state === "failed" ? "alert" : "status");
        line.textContent = state === "failed" ? "✗ " + message : "■ Stopped at " + duration(total);
        return;
      }
      const details = el("details", "ask-timing"), summary = el("summary", "");
      summary.append(el("span", "ask-check", "✓"), " " + duration(total) + " · " + model);
      if (counts) {
        const names = counts.masking ? counts.names + (counts.names === 1 ? " name masked" : " names masked") : "name masking off";
        summary.append(" · " + counts.rows + " " + counts.unit + ", " + names);
      }
      details.append(summary);
      steps.forEach((step, i) => {
        const next = steps[i + 1];
        const seconds = next ? next.elapsed - step.elapsed : total - step.since;
        const row = el("div", "ask-line");
        row.append(el("span", "ask-fill", step.text),
          el("span", "ask-timer", seconds < .1 ? "<0.1s" : seconds.toFixed(1) + "s"));
        details.append(row);
      });
      line.remove();
      reply.after(details);
    }
    function words(n) {
      if (!finished && current?.step === "writing") caption.textContent = current.text + " · " + n + (n === 1 ? " word" : " words");
    }
    return {update, finish, words};
  }

  function attach(key, title, quote, container) {
    if (current && current.key !== key) {
      current.cancel();
      current.panel.remove();
      current.trigger.remove();
      current = null;
    }
    if (!key) return;
    if (current) {
      if (!container) $(".dm-coverintro .dm-tools")?.prepend(current.trigger);
      return;
    }
    const page = {kind: container ? "container" : report ? "report" : "demand", key};
    const panel = el("aside", "ask-panel");
    panel.hidden = true;
    panel.id = "ask-panel";
    panel.setAttribute("aria-label", "Ask ACT");
    panel.innerHTML = `
      <div class="ask-head ask-line"><span class="ask-icon"></span><div class="ask-fill"><strong>Ask ACT</strong><div class="ask-about"></div></div></div>
      <div class="ask-context"><b>ACT sees </b><span></span><div class="ask-cut"></div>
        <details><summary> What is sent</summary><small></small><pre></pre></details>
      </div>
      <div class="ask-thread"><b>Suggested questions</b><div class="ask-prompts"></div></div>
      <div class="ask-history" hidden></div>
      <div class="ask-message" role="alert"></div>
      <div class="ask-compose">
        <div class="ask-write">
          <textarea aria-label="Ask ACT" rows="2" maxlength="2000"></textarea>
          <div class="ask-line"><small class="ask-fill">Enter to send · Shift + Enter for a new line</small></div>
        </div>
        <div class="ask-fine">ACT can be wrong - check the rows it cites</div>
      </div>`;
    const get = selector => panel.querySelector(selector);
    const thread = get(".ask-thread"), history = get(".ask-history"), composer = get(".ask-compose");
    const box = get("textarea"), error = get(".ask-message"), sent = get("details"), payload = get("pre");
    const trigger = button("Ask ACT", open, "ask-trigger", "ai");
    trigger.append(el("kbd", "", "Alt A"));
    const saved = button("", () => {
      open();
      if (history.hidden) toggleHistory();
    }, "ask-saved", "save");
    saved.hidden = true;
    trigger.setAttribute("aria-controls", panel.id);
    trigger.setAttribute("aria-expanded", "false");
    const chat = current = {key, open, panel, trigger, container, cancel() {
      clearTimeout(previewTimer);
      stopRequest();
    }};
    if (container) container.tools.append(trigger);
    else if (report) {
      const h1 = $("h1");
      if (h1) h1.after(trigger, saved);
      else ($("header") || document.body).prepend(trigger);
    } else $(".dm-coverintro .dm-tools").prepend(trigger);
    (container?.dialog || document.body).append(panel);
    get(".ask-icon").append(icon("ai"));
    get(".ask-about").textContent = "About " + title;
    get(".ask-head").append(button("Conversation history", toggleHistory, "", "clock", true),
      button("Close Ask ACT", close, "", "close", true));
    get("summary").prepend(icon("lock"));
    for (const prompt of prompts(title)) {
      get(".ask-prompts").append(button(prompt, () => send(prompt)));
    }
    box.placeholder = "Ask about this " + page.kind + "…";
    const submit = button("Send", () => send(box.value), "ask-primary", "send");
    const stop = button("■ Stop", stopRequest);
    stop.hidden = true;
    get(".ask-write .ask-line").append(stop, submit);
    box.onkeydown = e => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        send(box.value);
      }
    };
    let request, items = [], blocked = false, lastContext, previewTimer, generation = 0;
    const disconnected = "SA-ASK-05: Connection interrupted. Try again.";
    function post(path, values) {
      return fetch(endpoint + path, {
        method: "POST",
        headers: {"Content-Type": "application/json", "X-Portal-Token": config.token},
        body: JSON.stringify({...page, ...values})
      });
    }
    async function update(path, data) {
      try {
        const response = await post(path, data);
        if (response.ok) return true;
        error.textContent = (await response.json()).error;
      } catch { error.textContent = disconnected; }
      return false;
    }
    function displayContext(ids) {
      if (container) {
        const {description, ...selectors} = container.scope(ids);
        get(".ask-context span").textContent = description;
        return selectors;
      }
      const {description, filters, selection} = scope();
      get(".ask-context span").textContent = description;
      if (chat.row) {
        get(".ask-context span").append(button("Clear selection", () => {
          chat.row = null;
          displayContext();
          preview();
        }, "ask-link"));
      }
      return {filters, selection};
    }
    function evidence(data) {
      const files = (data.files || []).map(f => f.id + " · " + f.name + " · " + f.state);
      return (files.length ? files.join("\n") + "\n\n" : "") + (data.text || data.error);
    }
    function preview() {
      clearTimeout(previewTimer);
      const seq = ++generation;
      if (!sent.open || request || blocked || current !== chat) return;
      if (lastContext && !box.value) {
        payload.textContent = evidence(lastContext);
        sent.querySelector("small").textContent = "Last question sent to ACT";
        return;
      }
      payload.textContent = "";
      sent.querySelector("small").textContent = "Preview · Not yet sent to ACT";
      previewTimer = setTimeout(async () => {
        try {
          const res = await post("/preview", {...displayContext(), question: box.value});
          const data = await res.json();
          if (seq !== generation) return;
          payload.textContent = evidence(data);
          get(".ask-cut").textContent = data.notice || "";
        } catch { if (seq === generation) payload.textContent = disconnected; }
      }, 350);
    }
    sent.ontoggle = box.oninput = preview;
    function open() {
      panel.hidden = false;
      trigger.setAttribute("aria-expanded", "true");
      if (!request) { displayContext(); preview(); }
      if (!history.hidden) toggleHistory();
      box.focus();
      refresh();
    }
    async function refresh() {
      try {
        const res = await fetch(endpoint + "/history?" + new URLSearchParams(page));
        const data = await res.json();
        if (data.error || blocked) {
          error.textContent = data.error || "";
          blocked = !!data.error;
          busy(!!request);
        }
        items = data.history || [];
        if (report) {
          const count = items.filter(item => item.saved).length;
          saved.hidden = !count;
          saved.replaceChildren(icon("save"), count + " saved");
        }
        if (!history.hidden) showHistory();
      } catch { error.textContent = "SA-ASK-06: History unavailable."; }
    }
    function toggleHistory() {
      history.hidden = !history.hidden;
      thread.hidden = composer.hidden = !history.hidden;
      if (!history.hidden) { showHistory(); refresh(); }
      else box.focus();
    }
    function showHistory() {
      history.replaceChildren(el("strong", "", "Page history"), button("Back to chat", toggleHistory, "ask-link"),
        el("p", "", "Names hidden in history."));
      if (!items.length) history.append(el("p", "", "No questions on this page yet."));
      for (const item of items) {
        const entry = el("details", "ask-entry"), reply = el("div", "ask-reply");
        entry.append(el("summary", "", item.question), el("small", "", (item.saved ? "Saved to this run · " : "") + item.at),
          reply);
        const links = citations(reply, null, [], fleetIds.get(item.id));
        links.append(item.answer);
        actions(entry, item, links.refs);
        history.append(entry);
      }
    }
    function actions(parent, item, refs) {
      const bar = el("div", "ask-actions");
      const copy = button("Copy", async () => {
        try { await navigator.clipboard.writeText(item.answer); copy.textContent = "Copied"; }
        catch { copy.textContent = "Copy unavailable"; }
      }, "", "copy");
      bar.append(copy);
      if (quote) bar.append(button("Quote into Discussion", () => {
        if (current !== chat || !$("#dm-body")) return;
        close();
        quote("Ask ACT — " + item.question + "\n" + item.answer);
      }, "ask-link"));
      if (report && config.write === "1" && !item.shared) {
        const save = button(item.saved ? "Saved to this run" : "Save to this run", async () => {
          if (await update("/save", {id: item.id})) {
            save.disabled = true;
            save.textContent = "Saved to this run";
            refresh();
          }
        }, "ask-link", "save");
        save.disabled = item.saved;
        bar.append(save);
      }
      if (!item.shared) {
        for (const rating of [1, -1]) {
          const vote = button(rating === 1 ? "Helpful" : "Unhelpful", async () => {
            if (await update("/rate", {id: item.id, rating})) {
              bar.querySelectorAll("[aria-pressed]").forEach(b => b.setAttribute("aria-pressed", String(b === vote)));
            }
          }, "", rating === 1 ? "up" : "down", true);
          vote.setAttribute("aria-pressed", String(item.rating === rating));
          bar.append(vote);
        }
      }
      parent.append(refs, bar);
    }
    if (report) {
      refresh();
      for (const name of ["input", "change", "click"]) {
        document.addEventListener(name, e => {
          if (panel.hidden || request || panel.contains(e.target) || trigger.contains(e.target)) return;
          clearTimeout(chat.syncTimer);
          chat.syncTimer = setTimeout(() => { displayContext(); preview(); }, 180);
        });
      }
    }
    function busy(on) {
      panel.setAttribute("aria-busy", String(on));
      box.disabled = submit.disabled = on || blocked;
      get(".ask-prompts").querySelectorAll("button").forEach(b => b.disabled = on || blocked);
      submit.hidden = on;
      stop.hidden = !on;
    }
    async function stopRequest() {
      if (!request || request.stopped) return;
      const active = request;
      active.stopped = true;
      active.status.finish("stopped");
      if (!active.revealing) await update("/stop", {request_id: active.request_id});
    }
    async function send(question) {
      if (request || blocked || !question.trim()) return;
      const active = request = {request_id: Array.from(crypto.getRandomValues(new Uint32Array(4))).join("-")};
      ++generation;
      clearTimeout(previewTimer);
      busy(true);
      error.textContent = payload.textContent = get(".ask-cut").textContent = "";
      const turn = el("div", "ask-turn"), reply = el("div", "ask-reply");
      turn.append(el("div", "ask-query", question), reply);
      const status = active.status = progress(turn, reply);
      thread.append(turn);
      thread.scrollTop = thread.scrollHeight;
      box.value = "";
      let done = false, failure;
      try {
        const ids = container && key === "fleet" ? new Map() : undefined;
        const res = await post("", {...displayContext(ids), question, request_id: active.request_id});
        if (!res.ok) {
          failure = (await res.json()).error;
          return;
        }
        await stream(res, async (event, data) => {
          if (event === "status") {
            status.update(data);
            // A very fast Stop can arrive before the first POST reserves its slot.
            if (active.stopped && !active.retried) {
              active.retried = true;
              await update("/stop", {request_id: active.request_id});
            }
          }
          if (event === "context") {
            lastContext = data;
            payload.textContent = evidence(data);
            get(".ask-cut").textContent = data.notice || "";
            sent.querySelector("small").textContent = "Last question sent to ACT";
          }
          if (event === "error" && !active.stopped) failure = data.error;
          if (event !== "answer") return;
          active.revealing = true;
          if (ids && data.id) fleetIds.set(data.id, ids);
          const links = citations(reply, lastContext.text, lastContext.files, ids);
          const words = data.text.match(/\s+|\S+\s*/g) || [];
          const step = Math.max(3, Math.ceil(words.length / 80));
          for (let i = 0; i < words.length && !active.stopped; i += step) {
            links.append(words.slice(i, i + step).join(""));
            status.words(Math.min(i + step, words.length));
            thread.scrollTop = thread.scrollHeight;
            if (!matchMedia("(prefers-reduced-motion: reduce)").matches) await new Promise(resolve => setTimeout(resolve, 35));
          }
          if (active.stopped) return;
          done = true;
          status.finish("done");
          actions(turn, {id: data.id, answer: data.text, question: data.question}, links.refs);
          thread.scrollTop = thread.scrollHeight;
        });
      } catch { failure = disconnected; }
      finally {
        if (!done && !active.stopped) {
          status.finish("failed", failure || disconnected);
          thread.scrollTop = thread.scrollHeight;
          box.value = question;
        }
        request = null;
        busy(false);
        if (!panel.hidden && !history.hidden) refresh();
        if (!panel.hidden && history.hidden) box.focus();
      }
    }
  }

  if (containers) {
    Object.assign(sections, {
      "S:container": ["Container", "#pc-title"], "S:logs": ["Logs", "#pc-status"],
      "S:inspect": ["Inspect", "#pc-status"]
    });
    window.askActContainer = (key, title, view) => attach(key, title, null, view);
    return;
  }
  if (!report) {
    // 1.177.0: no Ask ACT panel on Demands (ACT review is the one ACT button there); Formalize keeps the stream
    window.askActStream = {stream, progress};
    return;
  }
  attach(config.key, $("h1")?.textContent.trim() || document.title);
  function addRowButton(target, tr) {
    if (!tr) return;
    const n = numbers.get(tr) || numbers.get(tr.id);
    if (!n || target.querySelector(".ask-row")) return;
    target.append(button("Ask about this row", e => {
      e.stopPropagation();
      if (current.panel.getAttribute("aria-busy") === "true") return current.open();
      current.row = n;
      current.panel.querySelector("textarea").value = "Explain row R" + n;
      current.open();
    }, "ask-row", "ai"));
  }
  // The report script creates the detail row on its first expansion.
  document.addEventListener("click", e => {
    const tr = e.target.closest(".xb")?.closest("tr");
    if (tr) queueMicrotask(() => {
      const cell = tr.nextElementSibling?.matches(".xr") && tr.nextElementSibling.cells[0];
      if (cell) addRowButton(cell, tr);
    });
  });
  document.addEventListener("toggle", e => {
    const tr = e.target.closest("tr");
    if (tr && e.target.open) addRowButton(e.target, tr.classList.contains("xr") ? tr.previousElementSibling : tr);
  }, true);
})();
