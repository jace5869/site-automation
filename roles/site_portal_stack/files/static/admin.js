// All fields remain ordinary form controls when scripting is disabled.
"use strict";
const directory = document.querySelector("#directory");
const groupOptions = directory ? Array.from(directory.options, option => ({
  name: option.value, label: option.label || option.value, count: option.dataset.count
})) : [];

function groupPicker(input, dirty) {
  const box = input.parentElement;
  const menu = document.createElement("ul");
  menu.className = "glist";
  menu.id = input.id + "-options";
  menu.hidden = true;
  menu.setAttribute("role", "listbox");
  box.after(menu);
  input.removeAttribute("list");
  input.setAttribute("role", "combobox");
  input.setAttribute("aria-autocomplete", "list");
  input.setAttribute("aria-controls", menu.id);
  input.setAttribute("aria-expanded", "false");
  let matches = [], active = -1;

  function close() {
    active = -1;
    menu.hidden = true;
    input.removeAttribute("aria-activedescendant");
    input.setAttribute("aria-expanded", "false");
  }
  function add(value) {
    if (!value) return;
    const existing = Array.from(box.querySelectorAll("input[type=checkbox]")).find(x => x.value === value);
    if (existing) existing.checked = true;
    else {
      const chip = document.createElement("label"), check = document.createElement("input");
      chip.className = "gchip new";
      check.type = "checkbox";
      check.checked = true;
      check.name = input.name.slice(4);
      check.value = value;
      chip.append(check, document.createTextNode(value));
      input.before(chip);
    }
    input.value = "";
    close();
    dirty(true);
  }
  function highlight(index) {
    active = index;
    Array.from(menu.children).forEach((option, i) => {
      option.classList.toggle("on", i === index);
      option.setAttribute("aria-selected", String(i === index));
    });
    input.setAttribute("aria-activedescendant", menu.children[index].id);
  }
  function suggest() {
    close();
    menu.replaceChildren();
    const q = input.value.trim().toLowerCase();
    if (!q) return;
    matches = groupOptions.filter(o => o.name.toLowerCase().includes(q)).slice(0, 8);
    matches.forEach((o, i) => {
      const option = document.createElement("li"), count = document.createElement("span");
      option.id = menu.id + "-" + i;
      option.setAttribute("role", "option");
      option.title = o.name;
      count.className = "m";
      count.textContent = o.count ? o.count + " people" : "";
      option.append(document.createTextNode(o.label), count);
      option.addEventListener("pointerdown", event => event.preventDefault());
      option.addEventListener("click", () => add(o.name));
      menu.append(option);
    });
    menu.hidden = !matches.length;
    input.setAttribute("aria-expanded", String(matches.length > 0));
  }
  input.addEventListener("input", suggest);
  input.addEventListener("blur", close);
  input.form.addEventListener("reset", close);
  input.addEventListener("keydown", event => {
    if (event.key === "Escape") close();
    else if (!menu.hidden && ["ArrowDown", "ArrowUp"].includes(event.key)) {
      event.preventDefault();
      highlight(event.key === "ArrowDown" ? (active + 1) % matches.length : (active <= 0 ? matches.length - 1 : active - 1));
    } else if (event.key === "Enter" && input.value.trim()) {
      event.preventDefault();
      add(active < 0 ? input.value.trim() : matches[active].name);
    }
  });
}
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
  for (const box of form.querySelectorAll("input[list]")) groupPicker(box, changed);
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

// 1.154.0: Admin Access tab — AD lookup, grant editor, effective-access inspector, source filters.
const accApp = document.querySelector(".acc-app");
if (accApp) {
  const portalPath = accApp.dataset.portalPath || "/portal/";
  const allowSelfGrant = accApp.dataset.allowSelfGrant === "1";
  const grantForm = document.querySelector("#acc-grant-form");
  const adQuery = document.querySelector("#acc-ad-q");
  const adRows = document.querySelector("#acc-ad-rows");
  const adStatus = document.querySelector("#acc-ad-status");
  const edName = document.querySelector("#acc-ed-name");
  const edMeta = document.querySelector("#acc-ed-meta");
  const edChip = document.querySelector("#acc-ed-chip");
  const selfWarn = document.querySelector("#acc-self-warn");
  const selfWarnBody = document.querySelector("#acc-self-warn-body");
  const edNote = document.querySelector("#acc-ed-note");
  const effForm = document.querySelector("#acc-eff-form");
  const effInput = document.querySelector("#acc-eff-in");
  const effBanner = document.querySelector("#acc-eff-banner");
  const provTable = document.querySelector("#acc-prov-table");
  const toastEl = document.querySelector("#acc-toast");

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function showToast(msg) {
    if (!toastEl) return;
    toastEl.textContent = msg;
    toastEl.classList.add("show");
    clearTimeout(toastEl._tid);
    toastEl._tid = setTimeout(() => toastEl.classList.remove("show"), 2800);
  }

  function setFormField(name, value) {
    if (!grantForm) return;
    const inp = grantForm.querySelector('input[name="' + name + '"]');
    if (inp) inp.value = value || "";
  }

  function applyTarget(target) {
    if (!grantForm) return;
    const isSelf = Boolean(target.is_self);
    const selfWarning = String(target.self_check_warning || "");
    const showWarn = isSelf || Boolean(selfWarning);
    setFormField("target_type", target.target_type || "person");
    setFormField("subject", target.subject || target.cn || target.sam || target.name || "");
    setFormField("object_guid", target.object_guid || "");
    setFormField("expected_name", target.name || target.subject || "");

    if (edName) {
      edName.textContent = isSelf ? ((target.name || "") + " (You \u2014 signed in)") : (target.name || target.subject || "");
    }
    if (edMeta) {
      edMeta.textContent = [target.cn || target.subject, target.sam, target.account_label].filter(Boolean).join(" \u00b7 ");
    }
    if (edChip) {
      edChip.className = showWarn ? "chip warn" : "chip acc";
      edChip.textContent = isSelf
        ? (allowSelfGrant ? "\u26a0 Self-grant (flagged)" : "\u26a0 Self-grant off (warning)")
        : (selfWarning ? "\u26a0 Check warning" : "Ready to grant");
    }
    if (selfWarn) selfWarn.hidden = !showWarn;
    if (selfWarnBody && showWarn) {
      if (isSelf && allowSelfGrant) {
        selfWarnBody.textContent = "Self-granting is enabled in all.yml. Grants issued to your own identity are flagged self-grant.";
      } else if (isSelf) {
        selfWarnBody.textContent = "portal_access_allow_self_grant is off (set in all.yml + Site portal - deploy). Any grant you make gives you no roles at all (View, Run, Approve, or Admin) (other group members are unaffected).";
      } else {
        selfWarnBody.textContent = selfWarning + " While portal_access_allow_self_grant is off, any grant you make gives you no roles at all (View, Run, Approve, or Admin).";
      }
    }
    if (edNote) {
      edNote.textContent = "Applies immediately and writes an append-only audit log entry.";
    }
    accApp.dispatchEvent(new CustomEvent("acc-target", { detail: target }));   // 1.159.0: the preview and "Effective now"
    if (adRows) {
      for (const btn of adRows.querySelectorAll(".acc-ad-r")) {
        const active = btn.dataset.adId === String(target.id || "");
        btn.classList.toggle("sel", active);
        const pill = btn.querySelector(".btn");
        if (pill) {
          pill.classList.toggle("pri", active);
          pill.textContent = active ? "\u2713 Active" : "Select";
        }
      }
    }
  }

  function wireAdRow(btn) {
    btn.addEventListener("click", () => {
      // 1.156.1: a row from all.yml carries no AD objectGUID - look its name up in AD; the admin picks the AD result
      if (!btn.dataset.objectGuid && adQuery) {
        const dn = btn.dataset.dn || "";
        const cnFromDn = /^cn=([^,]+),/i.exec(dn);
        adQuery.value = (cnFromDn ? cnFromDn[1] : "") || btn.dataset.sam || btn.dataset.cn || btn.dataset.displayName || "";
        if (adStatus) adStatus.textContent = "From all.yml - looking it up in AD: pick the result below to grant.";
        runAdSearch();
        return;
      }
      applyTarget({
        id: btn.dataset.adId,
        target_type: btn.dataset.targetType,
        subject: btn.dataset.subject,
        name: btn.dataset.displayName,
        cn: btn.dataset.cn,
        sam: btn.dataset.sam,
        upn: btn.dataset.upn,
        dn: btn.dataset.dn,
        object_guid: btn.dataset.objectGuid || "",
        email: btn.dataset.email,
        account_kind: btn.dataset.kind,
        account_label: btn.dataset.kindLabel,
        is_self: btn.dataset.isSelf === "1",
        self_check_warning: btn.dataset.selfWarn || "",
      });
    });
  }

  if (adRows) {
    for (const btn of adRows.querySelectorAll(".acc-ad-r")) wireAdRow(btn);
  }

  function renderAdResults(results, statusText) {
    if (adStatus) adStatus.textContent = statusText || "";
    if (!adRows) return;
    adRows.replaceChildren();
    if (!results.length) {
      adRows.append(el("div", "acc-m-empty", "No matching AD users or groups."));
      return;
    }
    const curSubj = grantForm ? (grantForm.querySelector('input[name="subject"]') || {}).value : "";
    const curGuid = grantForm ? (grantForm.querySelector('input[name="object_guid"]') || {}).value : "";
    for (const x of results) {
      const isSelf = Boolean(x.is_self);
      const isSel = Boolean((curGuid && x.object_guid && curGuid === x.object_guid) || (!curGuid && curSubj && curSubj === (x.cn || x.sam || x.name)));
      const btn = el("button", "acc-ad-r" + (isSel ? " sel" : "") + (isSelf ? " is-self" : ""));
      btn.type = "button";
      btn.dataset.adId = x.id || "";
      btn.dataset.targetType = x.target_type || "person";
      btn.dataset.subject = x.cn || x.sam || x.name || "";
      btn.dataset.displayName = x.name || "";
      btn.dataset.cn = x.cn || "";
      btn.dataset.sam = x.sam || "";
      btn.dataset.upn = x.upn || "";
      btn.dataset.dn = x.dn || "";
      btn.dataset.objectGuid = x.object_guid || "";
      btn.dataset.email = x.email || "";
      btn.dataset.kind = x.account_kind || "standard";
      btn.dataset.kindLabel = x.account_label || "Standard";
      btn.dataset.isSelf = isSelf ? "1" : "0";
      btn.dataset.selfWarn = x.self_check_warning || "";

      const main = el("span", "acc-ad-r-main");
      const top = el("span", "acc-ad-r-top");
      top.append(el("b", "", x.name || x.cn || ""), document.createTextNode(" "));
      const tagCls = isSelf ? "acc-acct-tag you" : (x.account_kind === "sa" ? "acc-acct-tag sa" : (x.account_kind === "group" ? "acc-acct-tag grp" : "acc-acct-tag"));
      const tagTxt = isSelf ? (allowSelfGrant ? "You \u00b7 Self-grant on (flagged)" : "You \u00b7 Self-grant off") : (x.account_label || "Standard");
      top.append(el("span", tagCls, tagTxt));
      main.append(top);
      const subText = [x.cn, x.sam, x.email].filter(Boolean).join(" \u00b7 ");
      main.append(el("span", "acc-ad-r-sub", subText));
      if (x.groups && x.groups.length) {
        main.append(el("span", "acc-ad-r-grps", "Groups: " + x.groups.join(", ")));
      }
      const actionPill = el("span", "btn sm" + (isSel ? " pri" : ""), isSel ? "\u2713 Active" : "Select");
      btn.append(main, actionPill);
      wireAdRow(btn);
      adRows.append(btn);
    }
  }

  let adTimer = null;
  async function runAdSearch() {
    if (!adQuery) return;
    const q = adQuery.value.trim();
    if (adStatus) adStatus.textContent = "Searching directory\u2026";
    try {
      const resp = await fetch(portalPath + "api/admin/ad-search?q=" + encodeURIComponent(q), { credentials: "same-origin" });
      const data = await (window.portalResponseJson || function (x) { return x.json(); })(resp);
      if (!resp.ok) {
        if (adStatus) adStatus.textContent = data.error || "AD search failed.";
        return;
      }
      renderAdResults(data.results || [], data.status || "");
    } catch (err) {
      if (adStatus) adStatus.textContent = err.status ? err.message : "Could not reach AD search endpoint.";
    }
  }

  if (adQuery) {
    adQuery.addEventListener("input", () => {
      clearTimeout(adTimer);
      adTimer = setTimeout(runAdSearch, 240);
    });
    adQuery.addEventListener("keydown", ev => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        clearTimeout(adTimer);
        runAdSearch();
      }
    });
  }
  const adSearchBtn = document.querySelector("#acc-ad-search");
  if (adSearchBtn) adSearchBtn.addEventListener("click", runAdSearch);
  const adResetBtn = document.querySelector("#acc-ad-reset");
  if (adResetBtn && adQuery) {
    adResetBtn.addEventListener("click", () => {
      adQuery.value = "";
      runAdSearch();
    });
  }

  function wireFixButtons(scope) {
    const roleIds = { view: "acc-rv", run: "acc-rr", approve: "acc-rap", admin: "acc-rad" };
    for (const btn of scope.querySelectorAll(".acc-fix-btn")) {
      btn.addEventListener("click", () => {
        const role = btn.dataset.accFix || "";
        const cnVal = btn.dataset.accCn || "";
        const isSelf = cnVal && cnVal.toLowerCase() === (accApp.dataset.actorCn || "").toLowerCase();
        applyTarget({
          id: "fix_" + cnVal,
          target_type: "person",
          subject: cnVal,
          name: btn.dataset.accName || cnVal,
          cn: cnVal,
          sam: btn.dataset.accSam || "",
          dn: btn.dataset.accDn || "",
          object_guid: btn.dataset.accGuid || "",
          account_kind: btn.dataset.accKind || "standard",
          account_label: btn.dataset.accKind === "sa" ? "SA admin account" : "Standard",
          is_self: isSelf,
        });
        const cb = document.getElementById(roleIds[role]);
        if (cb && !cb.disabled) cb.checked = true;
        const consoleEl = document.querySelector("#acc-console");
        if (consoleEl) consoleEl.scrollIntoView({ behavior: "smooth", block: "start" });
        const reasonEl = document.querySelector("#acc-reason");
        if (reasonEl && !reasonEl.disabled) reasonEl.focus();
        showToast("Loaded " + (btn.dataset.accName || cnVal) + " with " + role.toUpperCase() + " ticked \u2014 enter a reason to grant.");
      });
    }
  }

  wireFixButtons(accApp);

  function renderEffective(doc) {
    if (!effBanner || !provTable || !doc || !doc.person) return;
    const p = doc.person;
    effBanner.replaceChildren();
    effBanner.append(el("b", "", p.name || p.cn || ""));
    effBanner.append(document.createTextNode(" ("));
    effBanner.append(el("span", "mono", p.cn || ""));
    if (p.sam) effBanner.append(document.createTextNode(" \u00b7 " + p.sam));
    effBanner.append(document.createTextNode(") \u2014 " + (doc.summary || "")));

    provTable.replaceChildren();
    const hdr = el("div", "acc-prov-hdr");
    for (const col of ["Role", "Effective", "Why (all.yml & portal grant trace)", "Quick action"]) {
      hdr.append(el("div", "", col));
    }
    provTable.append(hdr);

    const badgeCls = { view: "v", run: "r", approve: "ap", admin: "ad" };
    for (const r of doc.roles || []) {
      const row = el("div", "acc-prov-row" + (r.allowed ? "" : " is-no"));
      const colRole = el("div");
      colRole.append(el("span", "acc-rbadge " + (badgeCls[r.role] || ""), r.label + (r.role === "admin" ? " (page only)" : "")));
      const colEff = el("div");
      colEff.append(el("span", "chip " + (r.allowed ? "ok" : "crit"), r.allowed ? "\u2713 Allowed" : "\u2715 Denied"));
      const colWhy = el("div", "acc-pr-why", r.why || "");
      const colAct = el("div", "acc-pr-act");
      if (r.can_fix) {
        const fix = el("button", "sm acc-fix-btn", "+ Grant " + r.label + " \u2192");
        fix.type = "button";
        fix.dataset.accFix = r.role;
        fix.dataset.accCn = p.cn || "";
        fix.dataset.accName = p.name || "";
        fix.dataset.accSam = p.sam || "";
        fix.dataset.accDn = p.dn || "";
        fix.dataset.accGuid = p.object_guid || "";
        fix.dataset.accKind = p.account_kind || "standard";
        colAct.append(fix);
      } else if (r.fix_blocked_self) {
        colAct.append(el("span", "chip ro", "Self-grant off (all.yml)"));
      } else {
        colAct.append(el("span", "mono acc-muted", "\u2014"));
      }
      row.append(colRole, colEff, colWhy, colAct);
      provTable.append(row);
    }
    wireFixButtons(provTable);
  }

  async function runEffective(q) {
    try {
      const resp = await fetch(portalPath + "api/admin/effective-access?q=" + encodeURIComponent(q), { credentials: "same-origin" });
      if (!resp.ok) return;
      const doc = await resp.json();
      renderEffective(doc);
    } catch (_err) {
      // Fallback: normal form GET submission already works without JS
    }
  }

  if (effForm && effInput) {
    effForm.addEventListener("submit", ev => {
      ev.preventDefault();
      runEffective(effInput.value.trim());
    });
  }
  for (const qbtn of accApp.querySelectorAll(".acc-qchip")) {
    qbtn.addEventListener("click", () => {
      for (const x of accApp.querySelectorAll(".acc-qchip")) x.classList.remove("on");
      qbtn.classList.add("on");
      const val = qbtn.dataset.eff || "";
      if (effInput) effInput.value = val;
      runEffective(val);
    });
  }

  const stabs = Array.from(accApp.querySelectorAll(".acc-stab"));
  const mRows = Array.from(accApp.querySelectorAll(".acc-m-row"));
  for (const stab of stabs) {
    stab.addEventListener("click", ev => {
      ev.preventDefault();
      const src = stab.dataset.accSrc || "all";
      for (const s of stabs) {
        const on = (s.dataset.accSrc || "all") === src;
        s.classList.toggle("on", on);
        s.setAttribute("aria-pressed", String(on));
      }
      for (const row of mRows) {
        const rsrc = row.dataset.accRowSrc || "";
        row.hidden = src !== "all" && rsrc !== src;
      }
    });
  }
}

// 1.159.0: per-template people - Where switch, the template pick list, the live preview, the expiry date, the person sheet
if (accApp) {
  const form = document.querySelector("#acc-grant-form");
  const right = form;
  const pick = document.querySelector("#acc-tpl-pick");
  const foot = document.querySelector("#acc-pick-foot");
  const grantBtn = document.querySelector("#acc-grant-btn");
  const pvHost = document.querySelector("#acc-pv-host");
  const pvName = document.querySelector("#acc-pv-name");
  const effNow = document.querySelector("#acc-eff-now");
  const portalPath = accApp.dataset.portalPath || "/portal/";
  let person = (document.querySelector("#acc-ed-name") || {}).textContent || "";
  let targetType = (form && form.querySelector('input[name="target_type"]') || {}).value || "person";

  function mk(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }
  function where() {
    const r = form && form.querySelector('input[name="where"]:checked');
    return r ? r.value : "portal";
  }
  function picked() {
    const out = [];
    if (!pick) return out;
    for (const row of pick.querySelectorAll(".acc-pick-row")) {
      const run = row.querySelector('input[data-pick-role="run"]');
      const app = row.querySelector('input[data-pick-role="approve"]');
      const r = Boolean(run && run.checked), a = Boolean(app && app.checked);
      row.classList.toggle("on", r || a);
      if (r || a) out.push({ name: row.dataset.pickName, area: row.dataset.pickArea, run: r, approve: a });
    }
    return out;
  }
  function renderPreview(list) {
    if (!pvHost) return;
    const tpl = where() === "templates";
    const roles = Array.from(form ? form.querySelectorAll('input[name="roles"]:checked') : []).map(x => x.value);
    const limited = tpl || roles.indexOf("view") < 0;
    const box = mk("div", "acc-pv");
    const bar = mk("div", "acc-pv-bar");
    bar.append(mk("span", "mark", "S"), mk("b", "", "Site portal"));
    const cur = mk("a", "cur", "Actions");
    bar.append(cur, mk("a", "", "Jobs"), mk("a", "", "Approvals"), mk("a", "", "My access"));
    for (const nm of ["Reports", "Operations"]) {
      const node = mk(limited ? "s" : "a", "", nm);
      if (limited) node.title = "Needs View on the whole portal";
      bar.append(node);
    }
    bar.append(mk("span", "mono acc-muted acc-nowrap acc-pv-who", person));
    const body = mk("div", "acc-pv-body");
    if (tpl) {
      for (const t of list.slice(0, 8)) {
        const c = mk("div", "acc-pv-card");
        const b = mk("b", "", t.name);
        b.title = t.name;
        c.append(b, mk("small", "", t.area + " · " + [t.run ? "Run" : "", t.approve ? "Approve" : ""].filter(Boolean).join(" + ")));
        const btns = mk("div", "acc-pv-btns");
        if (t.run) btns.append(mk("span", "acc-pv-b pri", "▶ Run"));
        if (t.approve) btns.append(mk("span", "acc-pv-b", "Approvals"));
        c.append(btns);
        body.append(c);
      }
      if (list.length > 8) body.append(mk("div", "acc-pv-card more", "+" + (list.length - 8) + " more"));
      if (!list.length) body.append(mk("p", "acc-muted acc-pv-none", "Tick Run or Approve on a template: its card shows here."));
    } else {
      const what = roles.length ? roles.map(r => r[0].toUpperCase() + r.slice(1)).join(", ") : "nothing ticked yet";
      body.append(mk("p", "acc-muted acc-pv-none", "Whole portal: " + what + ". Run gives every template on the portal (actions.yml who lists excepted)."));
    }
    const ft = mk("div", "acc-pv-foot", "Struck-through items are hidden for this person: a template grant gives that template only (its form, launch, jobs, approvals). " +
      "AD down: a grant picked from AD (matched by objectGUID) and a group grant pause.");
    box.append(bar, body, ft);
    pvHost.replaceChildren(box);
  }
  function refresh() {
    const tpl = where() === "templates";
    if (form) form.classList.toggle("where-tpl", tpl);
    const list = picked();
    if (pick) {
      const counts = {};
      for (const t of list) counts[t.area] = (counts[t.area] || 0) + 1;
      for (const n of pick.querySelectorAll(".acc-pick-n")) {
        const c = counts[n.dataset.areaN] || 0;
        n.textContent = c ? c + " picked" : "";
      }
    }
    const nr = list.filter(t => t.run).length, na = list.filter(t => t.approve).length;
    if (foot) {
      foot.replaceChildren();
      if (list.length) {
        foot.append(mk("b", "", list.length + " template" + (list.length === 1 ? "" : "s")), document.createTextNode(" · Run " + nr + " · Approve " + na + " · "));
      } else {
        foot.append(document.createTextNode("No template picked · "));
      }
      foot.append(mk("span", "acc-muted", "Approve only where the workflow has an approval step"));
    }
    if (grantBtn) {
      grantBtn.textContent = tpl ? (list.length ? "Grant on " + list.length + " template" + (list.length === 1 ? "" : "s") + " →" : "Pick templates first")
        : "Grant portal access →";
      grantBtn.disabled = tpl && (!list.length || targetType !== "person" && targetType !== "group");
    }
    renderPreview(list);
  }
  if (form) {
    form.addEventListener("change", refresh);
    form.addEventListener("submit", ev => {
      if (where() === "templates" && !picked().length) { ev.preventDefault(); refresh(); }
    });
  }
  const pq = document.querySelector("#acc-pick-q");
  if (pq && pick) {
    pq.addEventListener("input", () => {
      const q = pq.value.trim().toLowerCase();
      for (const row of pick.querySelectorAll(".acc-pick-row")) row.hidden = Boolean(q) && (row.dataset.hay || "").indexOf(q) < 0;
      for (const ar of pick.querySelectorAll(".acc-pick-area")) {
        let n = ar.nextElementSibling, any = false;
        while (n && n.classList.contains("acc-pick-row")) { if (!n.hidden) any = true; n = n.nextElementSibling; }
        ar.hidden = !any;
      }
    });
  }
  const pAll = document.querySelector("#acc-pick-all");
  if (pAll && pick) pAll.addEventListener("click", () => {
    for (const row of pick.querySelectorAll('.acc-pick-row[data-published="1"]')) {
      if (row.hidden) continue;
      const run = row.querySelector('input[data-pick-role="run"]');
      if (run) run.checked = true;
    }
    refresh();
  });
  const pClr = document.querySelector("#acc-pick-clear");
  if (pClr && pick) pClr.addEventListener("click", () => {
    for (const x of pick.querySelectorAll("input[type=checkbox]")) x.checked = false;
    refresh();
  });
  // expiry date: shown only for "Date..."
  for (const sel of accApp.querySelectorAll('select[name="expiry"]')) {
    const scope = sel.closest("form") || accApp;
    const sync = () => {
      const on = sel.value === "date";
      for (const x of scope.querySelectorAll(".acc-until, .acc-until-note")) x.classList.toggle("on", on);
      const d = scope.querySelector('input[name="until"]');
      if (d) d.required = on;
    };
    sel.addEventListener("change", sync);
    sync();
  }
  accApp.addEventListener("acc-target", async ev => {
    const t = ev.detail || {};
    person = t.name || t.subject || "";
    targetType = t.target_type || "person";
    if (pvName) pvName.textContent = person;
    refresh();
    if (!effNow) return;
    if (targetType !== "person") { effNow.textContent = "An AD group: each member gets this grant (AD down: it pauses)."; return; }
    effNow.textContent = "Checking…";
    try {
      const q = t.cn || t.sam || t.subject || t.name || "";
      const resp = await fetch(portalPath + "api/admin/effective-access?q=" + encodeURIComponent(q), { credentials: "same-origin" });
      const data = await (window.portalResponseJson || function (x) { return x.json(); })(resp);
      if (!resp.ok) { effNow.textContent = data.error || "Could not check."; return; }
      const tg = (data.template_grants || []).length;
      effNow.textContent = (data.summary || "") + (tg ? " Template grants: " + tg + "." : "");
    } catch (err) {
      effNow.textContent = "Could not check (" + (err.message || "network") + ").";
    }
  });
  refresh();

  // the person sheet: count the changes, Undo, fold areas, only rows with access
  const sheet = document.querySelector("#acc-sheet-form");
  if (sheet) {
    const n = document.querySelector("#acc-sh-n");
    const sum = document.querySelector("#acc-sh-sum");
    const save = document.querySelector("#acc-sh-save");
    const bar = document.querySelector("#acc-sheet-bar");
    const count = () => {
      const changes = [];
      for (const box of sheet.querySelectorAll('input[name="tick"]')) {
        const tr = box.closest("tr");
        const changed = box.checked !== box.defaultChecked;
        if (tr) tr.classList.toggle("pend", Array.from(tr.querySelectorAll('input[name="tick"]')).some(b => b.checked !== b.defaultChecked));
        if (changed) {
          const nm = tr ? (tr.querySelector(".nm") || {}).textContent : "";
          const role = box.value.split("|")[1] === "approve" ? "Approve" : "Run";
          changes.push((box.checked ? "+ " : "− ") + role + " on " + nm);
        }
      }
      const k = changes.length;
      if (n) { n.textContent = k ? k + " change" + (k === 1 ? "" : "s") : "No changes"; n.classList.toggle("on", k > 0); }
      if (sum) { sum.textContent = k ? changes.slice(0, 3).join(" · ") + (k > 3 ? " · +" + (k - 3) + " more" : "") : "Tick or untick, then save"; sum.title = changes.join("\n"); }
      if (save && !save.hasAttribute("data-locked")) { save.textContent = k ? "Save " + k + " change" + (k === 1 ? "" : "s") : "Save changes"; save.disabled = !k || save.dataset.ro === "1"; }
      if (bar) bar.classList.toggle("dirty", k > 0);
    };
    if (save && save.disabled) save.dataset.ro = "1";
    sheet.addEventListener("change", count);
    sheet.addEventListener("reset", () => setTimeout(count, 0));
    for (const t of sheet.querySelectorAll(".acc-area-t")) {
      t.addEventListener("click", () => {
        const body = t.closest("tbody");
        const open = t.getAttribute("aria-expanded") !== "false";
        t.setAttribute("aria-expanded", open ? "false" : "true");
        t.textContent = (open ? "▸ " : "▾ ") + body.dataset.area;
        for (const tr of body.querySelectorAll("tr[data-key]")) tr.classList.toggle("acc-hide", open);
      });
    }
    const exp = document.querySelector("#acc-sh-expand");
    if (exp) exp.addEventListener("click", () => {
      for (const t of sheet.querySelectorAll(".acc-area-t")) {
        t.setAttribute("aria-expanded", "true");
        t.textContent = "▾ " + t.closest("tbody").dataset.area;
      }
      for (const tr of sheet.querySelectorAll("tr[data-key]")) tr.classList.remove("acc-hide");
    });
    const only = document.querySelector("#acc-sh-only");
    if (only) only.addEventListener("click", () => {
      const on = only.getAttribute("aria-pressed") !== "true";
      only.setAttribute("aria-pressed", on ? "true" : "false");
      for (const tr of sheet.querySelectorAll("tr[data-key]")) tr.hidden = on && tr.dataset.has !== "1" && !tr.classList.contains("pend");
    });
    count();
  }
}
