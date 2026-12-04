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
