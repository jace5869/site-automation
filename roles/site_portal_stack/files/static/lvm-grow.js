// The portal supplies el, post and confirmedPost. Only the server reads AAP artifacts.
(() => {
  const root = $("lvg"), body = $("lvg-body"), error = $("lvg-error");
  if (!root) return;
  const unit = 1024 ** 3, api = "api/actions/lvm_grow";
  const gib = bytes => Number((bytes / unit).toFixed(3)) + " GiB";
  const quote = value => /^[a-zA-Z0-9_@%+=:,./-]+$/.test(value) ? value : "'" + value.replaceAll("'", `'"'"'`) + "'";
  const pct = (used, size) => Math.round(100 * used / size);
  const panel = title => {
    const box = el("div", "card panel");
    box.append(el("h2", "", title));
    return box;
  };
  function button(label, fn, cls = "btn") {
    const b = el("button", cls, label);
    b.type = "button";
    b.onclick = fn;
    return b;
  }
  function bar(value) {
    const track = el("span", "lvg-bar");
    track.title = value + "% used · warning 85% · critical 95%";
    const fill = el("progress", value >= 95 ? "lvg-critical" : value >= 85 ? "lvg-warning" : "");
    fill.max = 100;
    fill.value = value;
    fill.setAttribute("aria-label", track.title);
    track.append(fill);
    return track;
  }
  let request, layout, selected, amount, attempt = 0;
  function step(n) {
    ++attempt;
    body.replaceChildren();
    error.textContent = "";
    $("lvg-host").hidden = n !== 1;
    const back = [() => step(1), () => start({target: request.target}), cards];
    $("lvg-steps").replaceChildren(...["Host", "Check", "Volume", "Confirm"].map((label, i) => {
      const item = el("li", i + 1 === n ? "on" : i < n ? "done" : "");
      const link = i + 1 < n ? button(label, back[i], "lvg-back") : el("span", "", label);
      if (i === 1 && i + 1 < n) link.title = "Run a new read-only check";
      item.append(el("span", "n", i + 1 < n ? "✓" : i + 1), link);
      return item;
    }));
    root.scrollIntoView();
  }
  async function start(values) {
    step(2);
    const id = attempt, box = panel("Checking the volume layout"), cue = el("strong"), meter = el("progress", "lvg-meter");
    const ring = el("span", "lvg-ring");
    ring.setAttribute("aria-hidden", "true");
    meter.max = 20;
    meter.setAttribute("aria-label", "Estimated check time");
    box.append(ring, cue, meter, el("p", "mono", "lsblk · pvs · vgs · lvs · findmnt"),
      el("p", "muted-line", "Read only. Volume choices open automatically when the job finishes."));
    body.append(box);
    let elapsed = 0;
    function tick() {
      cue.textContent = elapsed < 20 ? "About " + (20 - elapsed) + " s left" : "Still checking · " + elapsed + " s elapsed";
      if (elapsed < 20) meter.value = elapsed; else meter.removeAttribute("value");
      elapsed++;
    }
    tick();
    const timer = setInterval(tick, 1000);
    try {
      const out = await confirmedPost(api, {vars: {...values, phase: "check"}});
      if (id !== attempt) return;
      request = {target: out.target, check_job: out.job_id, receipt: out.receipt};
      const link = el("a", "btn", "Open check job " + out.job_id + " ↗");
      link.href = out.url;
      link.target = "_blank";
      box.append(link);
      while (id === attempt) {
        const result = await post(api, {vars: {...request, phase: "poll"}});
        if (id !== attempt) return;
        if (result.layout) {
          layout = result.layout;
          selected = layout.lvs.find(v => v.offered && v.mount === layout.prefill);
          amount = "0";
          cards();
          return;
        }
        await new Promise(resolve => setTimeout(resolve, 2000));
      }
    } catch (e) {
      if (id === attempt) {
        error.textContent = e.message;
        cue.textContent = "Check stopped";
        meter.remove();
        ring.remove();
        box.append(button("Try again", () => start(values)));
      }
    } finally { clearInterval(timer); }
  }
  function overview() {
    const line = el("div", "lvg-line");
    const link = el("a", "", "Check job " + request.check_job + " ↗");
    link.href = BASE + "jobs/" + request.check_job;
    link.target = "_blank";
    line.append(el("b", "mono", layout.host), link);
    if (layout.prefill) line.append(el("span", "chip s-info", "From a finding · " + layout.prefill));
    body.append(line);
  }
  function cards() {
    step(3);
    overview();
    const box = panel("Pick the volume"), sizes = el("div", "two lvg-size"), foot = el("div", "card lvg-foot");
    box.append(el("span", "muted-line", "Use bars show limits at 85 % and 95 %. Click a card to select it."));
    body.append(box, sizes, foot);
    const choices = new Map();
    function pick(lv) {
      if (selected !== lv) amount = "0";
      selected = lv;
      for (const [v, b] of choices) b.setAttribute("aria-pressed", String(v === lv));
      sizes.replaceChildren();
      foot.replaceChildren();
      if (lv) sizePanel(sizes, foot);
      else foot.append("Pick a volume to continue", Object.assign(button("Next →", null), {disabled: true}));
    }
    for (const vg of layout.vgs) {
      const vols = layout.lvs.filter(l => l.vg === vg.name && l.offered);
      if (!vols.length) continue;
      const line = el("div", "lvg-line"), grid = el("div", "lvg-cards");
      line.append(el("b", "", vg.name), el("span", "mono", "on " + vg.pvs.map(pv => pv["dev"]).join(", ")), gib(vg.free_bytes) + " free");
      for (const pv of vg.pvs.filter(p => p.disk_grown_bytes)) {
        const chip = el("span", "chip s-info lvg-chip", "+" + gib(pv.disk_grown_bytes) + " added in vCenter · " +
          (pv.growpart ? "growpart + " : "") + "pvresize first");
        chip.title = pv["dev"] + " · needed only when group free space is insufficient";
        line.append(chip);
      }
      line.append(el("span", "", "= " + gib(vg.can_grow_bytes) + " can grow" +
        (vols.length > 1 ? ", shared by its " + vols.length + " volumes" : "")));
      box.append(line, grid);
      for (const v of vols.sort((a, b) => b.used / b.size - a.used / a.size)) {
        const card = button("", () => pick(v), "lvg-card"), use = pct(v.used, v.size);
        const top = el("span", "lvg-row"), usage = el("span", "lvg-row"), nums = el("span", "lvg-nums");
        top.append(el("span", "lvg-radio"), el("b", "mono", v.mount), el("span", "lvg-fs", v.fs));
        usage.append(bar(use), el("b", "", use + " %"));
        nums.append(gib(v.size) + " · " + gib(v.size - v.used) + " free", el("b", "", "up to +" + gib(vg.can_grow_bytes)));
        card.append(top, el("span", "mono muted-line", vg.name + "/" + v.lv), usage, nums);
        choices.set(v, card);
        grid.append(card);
      }
    }
    const off = layout.lvs.filter(v => !v.offered);
    if (off.length) {
      const details = el("details", "lvg-off"), list = el("ul");
      details.open = true;
      details.append(el("summary", "", "Not offered · " + off.length), list);
      for (const v of off) {
        const li = el("li");
        li.append("× ", el("b", "mono", v.mount), " · " + v.fs, el("div", "", v.reason));
        list.append(li);
      }
      box.append(details);
    }
    pick(selected);
  }
  const group = () => layout.vgs.find(vg => vg.name === selected.vg);
  function growth(vg) {
    const bytes = amount === "0" ? vg.can_grow_bytes : Number(amount) * unit;
    return bytes - bytes % vg.extent;
  }
  function preview(box) {
    const vg = group(), v = selected, gain = growth(vg);
    box.replaceChildren(el("h2", "", "Before and after"));
    for (const [word, size] of [["Now", v.size], ["After", v.size + gain]]) {
      const use = pct(v.used, size), row = el("div", "lvg-row");
      row.append(word, bar(use), el("span", "", gib(size) + " · " + use + " %"));
      box.append(row);
    }
    const plan = el("ol", "lvg-plan");
    function command(text, needed = true) {
      const li = el("li");
      li.append(el(needed ? "code" : "s", "", text));
      if (!needed) li.append(" · not needed");
      plan.append(li);
    }
    let available = vg.free_bytes;
    for (const p of vg.pvs) {
      const needed = p.disk_grown_bytes > 0 && gain > available;
      if (p.part_no) command("growpart " + p.disk + " " + p.part_no, needed && p.growpart);
      else if (p.disk) command("growpart · whole-disk PV", false);
      command("pvresize " + p["dev"], needed);
      available += p.disk_grown_bytes;
    }
    command("lvextend -r " + (amount === "0" ? "-l +100%FREE" : "-l +" + gain / vg.extent) + " /dev/" + vg.name + "/" + v.lv);
    command("df -h -- " + quote(v.mount));
    box.append(plan, el("p", "muted-line", "-r grows " + v.mount + " with " + (v.fs === "xfs" ? "xfs_growfs" : "resize2fs") + "."));
  }
  function sizePanel(sizes, foot) {
    const vg = group(), max = Math.floor(vg.can_grow_bytes / unit);
    const min = Math.ceil(vg.extent / unit);
    const opts = panel("How much for " + selected.mount + "?"), plan = panel("Before and after");
    const input = el("input"), warning = el("p", "lvg-error"), next = button("Next · Confirm →", confirmPlan, "btn pri");
    const summary = el("b");
    warning.setAttribute("role", "alert");
    function option(title, hint, checked) {
      const label = el("label", "lvg-opt"), radio = el("input"), words = el("span");
      Object.assign(radio, {type: "radio", name: "lvg-mode", checked, onchange: update});
      words.append(el("b", "", title), el("small", "", hint));
      label.append(radio, words);
      opts.append(label);
      return radio;
    }
    option("Max available", "+" + gib(vg.can_grow_bytes) + " · all of " + vg.name + "’s room", amount === "0");
    const less = option("Less", max ? "Whole GiB, " + min + " to " + max : "Less than one GiB available", amount !== "0");
    less.disabled = !max;
    Object.assign(input, {type: "number", min, step: 1, max, value: amount === "0" ? Math.min(Math.max(5, min), max) : amount, disabled: !max});
    input.setAttribute("aria-label", "GiB to add");
    input.oninput = input.onfocus = () => { less.checked = true; update(); };
    opts.append(input, " GiB", warning, el("p", "help", "Room used here will no longer be available to other volumes in " + vg.name + "."));
    sizes.append(opts, plan);
    foot.append(summary, next);
    function update() {
      amount = less.checked ? input.value : "0";
      const bad = less.checked && (!/^[1-9][0-9]*$/.test(amount) || Number(amount) < min || Number(amount) > max);
      warning.textContent = bad ? "Pick a whole number from " + min + " to " + max + " GiB." : "";
      input.setAttribute("aria-invalid", String(bad));
      next.disabled = bad;
      summary.textContent = selected.mount + (bad ? "" : " +" + gib(growth(vg)));
      plan.hidden = bad;
      if (!bad) preview(plan);
    }
    update();
  }
  function confirmPlan() {
    step(4);
    overview();
    const cols = el("div", "two"), values = panel("Values"), plan = panel("What happens");
    const dl = el("dl", "facts");
    facts(dl, [["Host", layout.host], ["Mount", selected.mount], ["Volume", selected.vg + "/" + selected.lv],
      ["Add", amount === "0" ? "Max available · " + gib(group().can_grow_bytes) : gib(growth(group()))]]);
    const previewBox = el("div");
    preview(previewBox);
    values.append(dl);
    plan.append(el("p", "", "Check → Approval (8 h) → Grow → Recheck. The job stops if the room changed."), previewBox);
    const run = button("Run · Request approval →", async () => {
      run.disabled = true;
      error.textContent = "Starting the workflow…";
      try {
        const result = await confirmedPost(api, {vars: {...request, lvm_mount: selected.mount, lvm_grow_gib: amount}});
        rememberRunning(result.job_id);
        location.assign(result.url);
      } catch (e) { error.textContent = e.message; run.disabled = false; }
    }, "btn pri");
    cols.append(values, plan);
    const foot = el("div", "card lvg-foot");
    foot.append(button("← Volume", cards), run);
    body.append(cols, foot);
  }
  $("lvg-start").onclick = () => {
    const host = root.querySelector(".pk-hidden input");
    if (host) start({target: host.value}); else error.textContent = "Pick a host first.";
  };
  step(1);
  if (root.dataset.finding && root.dataset.report) start({finding_id: root.dataset.finding, report_job: root.dataset.report});
})();
