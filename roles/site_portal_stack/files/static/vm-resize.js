/* VM resize request and restore page (/ops/resize, 1.208.0).
   Layout A (Values table + What happens card). Strict CSP: pure DOM APIs, zero innerHTML. */
(function () {
  "use strict";

  var ROOT = document.getElementById("vm-resize");
  if (!ROOT) return;
  var API_URL = ROOT.getAttribute("data-api") || "/portal/api/ops/resize";
  var TAB_URL = ROOT.getAttribute("data-tab") || "/portal/ops#rightsize";
  var USER_CN = ROOT.getAttribute("data-user") || "";
  var TOKEN = (document.querySelector('meta[name="portal-token"]') || {}).content || "";

  function el(tag, cls, text, attrs) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) {
        var v = attrs[k];
        if (v !== undefined && v !== null && v !== false) n.setAttribute(k, v === true ? "" : String(v));
      });
    }
    return n;
  }

  function fmtGb(mb) {
    var gb = Number(mb) / 1024;
    return (gb === Math.floor(gb) ? String(Math.floor(gb)) : gb.toFixed(1)) + " GB";
  }

  function modeChipClass(kind) {
    if (kind === "live") return "gl-chip xs s-ok";
    if (kind === "shutdown") return "gl-chip xs s-warn";
    if (kind === "offline") return "gl-chip xs s-maint";
    return "gl-chip xs s-info";
  }

  function modePreview(entry, cpuNew, memNew, isRestore) {
    if (isRestore) {
      return {kind: "check", label: "Checked by the job", why: "The check job reads power and hot-add live from vCenter."};
    }
    var p = String(entry.power || "").trim().toLowerCase();
    var pNorm = "unknown";
    if (p === "poweredoff" || p === "powered off" || p === "off") pNorm = "off";
    else if (p === "poweredon" || p === "powered on" || p === "on" || p === "tools degraded" ||
             p === "tools not responding" || p === "heartbeat lost" || p.indexOf("cpu stuck") === 0) {
      pNorm = "on";
    }
    if (pNorm === "off") {
      return {kind: "offline", label: "Off now", why: "VM is off; it will be resized while off and left off."};
    }
    if (pNorm === "unknown") {
      return {kind: "check", label: "Checked by the job", why: "Power state is not known here; the check job reads it live."};
    }
    if (cpuNew < entry.old_cpu || memNew < entry.old_mem_mb) {
      return {kind: "shutdown", label: "Needs a shutdown", why: "Decreasing CPU or memory needs a clean guest shutdown."};
    }
    var growCpu = cpuNew > entry.old_cpu;
    var growMem = memNew > entry.old_mem_mb;
    if (!growCpu && !growMem) {
      return {kind: "check", label: "Checked by the job", why: "Pick a different CPU or memory size."};
    }
    if ((growCpu && entry.cpu_hot_add === null) || (growMem && entry.mem_hot_add === null)) {
      return {kind: "check", label: "Checked by the job", why: "Hot-add switch is not known here; the check job reads it live."};
    }
    if (growCpu && entry.cpu_hot_add === false) {
      return {kind: "shutdown", label: "Needs a shutdown", why: "CPU hot-add is off; needs a clean guest shutdown."};
    }
    if (growMem && entry.mem_hot_add === false) {
      return {kind: "shutdown", label: "Needs a shutdown", why: "Memory hot-add is off; needs a clean guest shutdown."};
    }
    return {kind: "live", label: "Live", why: "Hot-add appears on and the VM is running; the check job confirms OS support."};
  }

  function hasBraces(text) {
    return /\{[\s]*[\{%#]|[%#\}][\s]*\}/.test(String(text || ""));
  }

  function readJson(r) {
    if (typeof window.portalResponseJson === "function") return window.portalResponseJson(r);
    return r.text().then(function (t) { return t && t.trim() ? JSON.parse(t) : {}; });
  }

  function renderError(code, msg) {
    ROOT.replaceChildren();
    var hero = el("div", "hero");
    var crumb = el("p", "crumb");
    var a1 = el("a", "", "VI & NetApp");
    a1.href = TAB_URL;
    crumb.appendChild(a1);
    crumb.appendChild(el("span", "", "/"));
    crumb.appendChild(el("span", "eyebrow", "Request resize"));
    hero.appendChild(crumb);
    hero.appendChild(el("h1", "", "Cannot load resize request"));
    ROOT.appendChild(hero);
    var card = el("section", "card panel");
    var text = (code && msg.indexOf(code + ":") !== 0) ? (code + ": " + msg) : msg;
    var note = el("p", "note bad", text, {role: "alert"});
    card.appendChild(note);
    var btns = el("div", "btns");
    var back = el("a", "gl-btn sm", "Back to Right-sizing");
    back.href = TAB_URL;
    btns.appendChild(back);
    card.appendChild(btns);
    ROOT.appendChild(card);
  }

  function renderPage(model, filterVmId) {
    var isRestore = model.mode === "restore";
    var maxVms = model.max_vms || 10;
    var entries = (model.vms || []).map(function (vm) {
      return {
        vm: vm,
        cpuNew: vm.default_cpu,
        memNew: vm.default_mem_mb,
        excluded: !!(filterVmId && isRestore && vm.id.toLowerCase() !== filterVmId.toLowerCase())
      };
    });
    // If ?vm= didn't match any row, show all rows instead of an empty list.
    if (isRestore && filterVmId && entries.every(function (e) { return e.excluded; })) {
      entries.forEach(function (e) { e.excluded = false; });
    }
    var refused = model.refused || [];

    ROOT.replaceChildren();

    // Hero
    var hero = el("div", "hero");
    var crumb = el("p", "crumb");
    [["Operations", TAB_URL], ["VI & NetApp", TAB_URL], ["Right-sizing", TAB_URL]].forEach(function (p) {
      var a = el("a", "", p[0]);
      a.href = p[1];
      crumb.appendChild(a);
      crumb.appendChild(el("span", "", "/"));
    });
    crumb.appendChild(el("span", "eyebrow", isRestore ? "Put the old size back" : "Request resize"));
    hero.appendChild(crumb);
    var titleEl = el("h1", "", isRestore ? "Put the old size back" : "Resize VMs");
    hero.appendChild(titleEl);
    hero.appendChild(el("p", "lede", isRestore
      ? "Old and new sizes are swapped back to restore the previous size. The check job reads each VM live first; nothing changes before an approver says yes."
      : "Review the sizes and give a reason. The check job reads every VM live first; nothing changes before an approver says yes."));
    ROOT.appendChild(hero);

    var grid = el("div", "rz-two");
    var left = el("section", "card panel rz-panel", null, {"aria-labelledby": "rz-values-h"});
    var head = el("div", "rz-card-head");
    head.appendChild(el("h2", "", "Values", {id: "rz-values-h"}));
    var countChip = el("span", "gl-chip s-info", "0 VMs", {id: "rz-count-chip"});
    head.appendChild(countChip);
    left.appendChild(head);

    if (isRestore) {
      left.appendChild(el("p", "note warn",
        "Needs its own approval. Sizes are locked to the old values from apply job " + model.restore_job + "; you can only leave a VM off.",
        {id: "rz-restore-note"}));
    }
    if (model.partner_warning) {
      left.appendChild(el("p", "note warn", model.partner_warning, {id: "rz-partner-note"}));
    }
    var capNote = el("p", "note warn", "", {id: "rz-cap-note", role: "alert", hidden: true});
    left.appendChild(capNote);

    var form = el("form", "", null, {id: "rz-form", novalidate: true});
    var totalsEl = el("p", "rz-totals-bar", "", {id: "rz-totals", "aria-live": "polite"});
    form.appendChild(totalsEl);

    var tw = el("div", "rz-tw");
    var table = el("table", "rz-table");
    var thead = document.createElement("thead");
    var hr = document.createElement("tr");
    [
      ["rz-col-vm", "VM"],
      ["rz-col-now", "Size now"],
      ["rz-col-new", "New size"],
      ["rz-col-mode", "Mode"],
      ["rz-col-notes", "Notes"]
    ].forEach(function (h) { hr.appendChild(el("th", h[0], h[1])); });
    thead.appendChild(hr);
    table.appendChild(thead);
    var tbody = document.createElement("tbody");
    tbody.id = "rz-rows";
    table.appendChild(tbody);
    tw.appendChild(table);
    form.appendChild(tw);

    var localOffWrap = el("div", "rz-local-off", null, {id: "rz-local-off", hidden: true});
    form.appendChild(localOffWrap);

    if (refused.length) {
      var det = el("details", "rz-refused", null, {id: "rz-refused"});
      var sum = document.createElement("summary");
      sum.appendChild(el("span", "rz-refused-chev", "\u203A"));
      sum.appendChild(el("span", "", "Not in this request (" + refused.length + ")"));
      det.appendChild(sum);
      var rbody = el("div", "rz-refused-body");
      var ul = el("ul", "rz-refused-list");
      refused.forEach(function (item) {
        var li = el("li", "rz-refused-item");
        li.appendChild(el("span", "rz-vm-name", item.name || item.id));
        li.appendChild(el("span", "gl-chip xs rz-code-chip s-critical", item.code || "SA-RESIZE-47"));
        li.appendChild(el("span", "rz-refused-why", (item.size ? item.size + " \u00B7 " : "") + (item.why || "")));
        ul.appendChild(li);
      });
      rbody.appendChild(ul);
      var foot = el("div", "rz-refused-foot");
      var back = el("a", "", "Back to Right-sizing \u203A");
      back.href = TAB_URL;
      foot.appendChild(back);
      rbody.appendChild(foot);
      det.appendChild(rbody);
      form.appendChild(det);
    }

    // When (plain single line, NO pick list) + Reason
    var fields = el("div", "rz-form-fields");
    var whenBox = el("div", "field");
    whenBox.appendChild(el("label", "", "When"));
    whenBox.appendChild(el("p", "rz-when-line", model.when_text || "Starts right after the approval. Approval expires after 24 hours."));
    fields.appendChild(whenBox);

    var reasonBox = el("div", "field");
    reasonBox.appendChild(el("label", "", "Reason (5 to 200 characters)", {"for": "rz-reason"}));
    var reasonInput = el("input", "", null, {
      id: "rz-reason", name: "reason", type: "text", maxlength: "200", autocomplete: "off"
    });
    reasonInput.value = isRestore ? (model.default_reason || ("Put the old size back (apply job " + model.restore_job + ")")) : "";
    reasonInput.placeholder = isRestore ? "Why put the old size back?" : "Why change these VMs?";
    reasonBox.appendChild(reasonInput);
    fields.appendChild(reasonBox);
    form.appendChild(fields);

    var errBanner = el("p", "note bad", "", {id: "rz-error", role: "alert", hidden: true});
    form.appendChild(errBanner);

    var submitRow = el("div", "btns rz-submit-row");
    var submitBtn = el("button", "gl-btn primary", "Check and request approval \u203A", {type: "submit", id: "rz-submit"});
    var cancelBtn = el("a", "gl-btn", "Cancel", {id: "rz-cancel"});
    cancelBtn.href = TAB_URL;
    var submitHint = el("span", "rz-submit-hint", "", {id: "rz-submit-hint", "aria-live": "polite"});
    submitRow.appendChild(submitBtn);
    submitRow.appendChild(cancelBtn);
    submitRow.appendChild(submitHint);
    form.appendChild(submitRow);

    left.appendChild(form);
    grid.appendChild(left);

    // Right card: What happens (accurate to CONTRACT.md)
    var aside = el("aside", "card panel rz-panel", null, {"aria-labelledby": "rz-what-h"});
    aside.appendChild(el("h2", "", "What happens", {id: "rz-what-h"}));
    var ol = el("ol", "rz-steps-prose");
    [
      "Check (read only): reads each live VM from vCenter and writes the plan. Nothing changes yet.",
      "Approval (24 h): an approver sees old and new size per VM. Changes start right after approval.",
      "Resize, one VM at a time: clean guest shutdown through VMware Tools only where needed, never a hard power off. VMs already off stay off.",
      "Result: if a VM cannot start back with the new size while confirmed off, its old size is put back once and the run stops. If Tools does not answer while the VM is on, the VM stays on and the run stops."
    ].forEach(function (text) { ol.appendChild(el("li", "", text)); });
    aside.appendChild(ol);
    aside.appendChild(el("p", "rz-limits", "Limits: at most " + maxVms + " VMs per run \u00B7 one apply run at a time \u00B7 results older than 36 h are refused."));
    var dl = el("dl", "def", null, {id: "rz-summary-dl"});
    aside.appendChild(dl);
    grid.appendChild(aside);
    ROOT.appendChild(grid);

    function activeEntries() { return entries.filter(function (e) { return !e.excluded; }); }
    function excludedEntries() { return entries.filter(function (e) { return e.excluded; }); }

    function updateSummary() {
      var active = activeEntries();
      var excl = excludedEntries();
      var live = 0, shutdown = 0, off = 0, check = 0;
      var backCpu = 0, backMb = 0, addCpu = 0, addMb = 0;
      var unchangedBad = false;
      active.forEach(function (e) {
        var m = modePreview(e.vm, e.cpuNew, e.memNew, isRestore);
        if (m.kind === "live") live++;
        else if (m.kind === "shutdown") shutdown++;
        else if (m.kind === "offline") off++;
        else check++;
        var dc = e.cpuNew - e.vm.old_cpu;
        var dm = e.memNew - e.vm.old_mem_mb;
        if (dc === 0 && dm === 0) unchangedBad = true;
        if (dc < 0) backCpu += -dc; else if (dc > 0) addCpu += dc;
        if (dm < 0) backMb += -dm; else if (dm > 0) addMb += dm;
      });
      var over = active.length > maxVms;
      var rval = reasonInput.value;
      var reasonBad = rval.trim().length < 5 || rval.length > 200 || hasBraces(rval);

      if (!isRestore) {
        titleEl.textContent = "Resize " + active.length + " VM" + (active.length === 1 ? "" : "s");
      }
      countChip.textContent = active.length + " VM" + (active.length === 1 ? "" : "s");
      countChip.className = "gl-chip " + (over ? "s-critical" : active.length === 0 ? "s-maint" : "s-info");

      var tParts = [active.length + " VM" + (active.length === 1 ? "" : "s")];
      if (live) tParts.push(live + " live");
      if (shutdown) tParts.push(shutdown + " need a shutdown");
      if (off) tParts.push(off + " off");
      if (check) tParts.push(check + " checked by the job");
      if (backCpu || backMb) tParts.push("gives back " + backCpu + " vCPU, " + fmtGb(backMb));
      if (addCpu || addMb) tParts.push("adds " + addCpu + " vCPU, " + fmtGb(addMb));
      totalsEl.textContent = tParts.join(" \u00B7 ");

      if (over) {
        capNote.textContent = "At most " + maxVms + " VMs per run. Leave off " + (active.length - maxVms) + " below.";
        capNote.hidden = false;
      } else {
        capNote.hidden = true;
      }

      if (active.length === 0) {
        submitBtn.disabled = true;
        submitHint.textContent = "Keep at least 1 VM to continue.";
        submitHint.className = "rz-submit-hint bad";
      } else if (over) {
        submitBtn.disabled = true;
        submitHint.textContent = "Leave off " + (active.length - maxVms) + " VM(s) to stay within " + maxVms + ".";
        submitHint.className = "rz-submit-hint bad";
      } else if (unchangedBad) {
        submitBtn.disabled = true;
        submitHint.textContent = "Pick a changed CPU or memory size for every VM, or leave it off.";
        submitHint.className = "rz-submit-hint bad";
      } else if (reasonBad) {
        submitBtn.disabled = true;
        submitHint.textContent = hasBraces(rval)
          ? "Template braces are not allowed in the reason."
          : "Enter a reason (5 to 200 characters).";
        submitHint.className = "rz-submit-hint bad";
      } else {
        submitBtn.disabled = false;
        submitHint.textContent = "";
        submitHint.className = "rz-submit-hint";
      }

      localOffWrap.replaceChildren();
      if (excl.length) {
        localOffWrap.hidden = false;
        localOffWrap.appendChild(el("div", "rz-local-off-head", "Left off here (" + excl.length + ")"));
        var list = el("div", "rz-local-off-list");
        excl.forEach(function (entry) {
          var pill = el("span", "rz-local-off-pill");
          pill.appendChild(document.createTextNode(entry.vm.name + " "));
          var back = el("button", "rz-link-btn", "Put back", {type: "button"});
          back.addEventListener("click", function () {
            entry.excluded = false;
            renderRows();
            updateSummary();
          });
          pill.appendChild(back);
          list.appendChild(pill);
        });
        localOffWrap.appendChild(list);
      } else {
        localOffWrap.hidden = true;
      }

      dl.replaceChildren();
      [
        ["VMs", active.length + " of " + maxVms + " max"],
        ["Live", String(live)],
        ["Need a shutdown", String(shutdown)],
        ["Off now", String(off)],
        ["Checked by job", String(check)],
        ["When", "Starts right after the approval"],
        ["Approval", "24 hours"],
        ["Started as", USER_CN || "signed-in card"]
      ].forEach(function (pair) {
        dl.appendChild(el("dt", "", pair[0]));
        dl.appendChild(el("dd", "", pair[1]));
      });
    }

    function renderRows() {
      var active = activeEntries();
      tbody.replaceChildren();
      if (!active.length) {
        var trE = document.createElement("tr");
        var tdE = el("td", "rz-muted", "No VMs in this request. Put a VM back below or return to Right-sizing.");
        tdE.colSpan = 5;
        trE.appendChild(tdE);
        tbody.appendChild(trE);
        return;
      }
      active.forEach(function (entry) {
        var vm = entry.vm;
        var m = modePreview(vm, entry.cpuNew, entry.memNew, isRestore);
        var warns = vm.notes || [];
        var tr = document.createElement("tr");
        tr.setAttribute("data-rz-row", vm.id);

        // Col 1: VM
        var tdVm = document.createElement("td");
        tdVm.appendChild(el("span", "rz-vm-name", vm.name));
        var subParts = [vm.cluster, vm.vcenter, vm.svc].filter(Boolean);
        if (subParts.length) tdVm.appendChild(el("span", "rz-vm-sub", subParts.join(" \u00B7 ")));
        var mob = el("div", "rz-mob-meta");
        var mobWhy = el("span", "", m.why);
        mob.appendChild(mobWhy);
        warns.forEach(function (w) { mob.appendChild(el("span", "rz-mob-warn", w)); });
        tdVm.appendChild(mob);
        tr.appendChild(tdVm);

        // Col 2: Size now
        var tdNow = document.createElement("td");
        var stack = el("div", "rz-size-stack");
        stack.appendChild(el("span", "rz-num", vm.old_cpu + " vCPU"));
        stack.appendChild(el("span", "rz-num", fmtGb(vm.old_mem_mb)));
        tdNow.appendChild(stack);
        tr.appendChild(tdNow);

        // Col 3: New size (native selects only)
        var tdNew = document.createElement("td");
        var selWrap = el("div", "rz-selects");

        var cpuSel = document.createElement("select");
        cpuSel.setAttribute("aria-label", vm.name + " new CPU");
        cpuSel.setAttribute("data-rz-cpu", vm.id);
        (vm.cpu_options || [entry.cpuNew]).forEach(function (v) {
          var opt = document.createElement("option");
          opt.value = String(v);
          opt.textContent = v + " vCPU";
          if (v === entry.cpuNew) opt.selected = true;
          cpuSel.appendChild(opt);
        });
        if (vm.locked || isRestore) {
          cpuSel.disabled = true;
          cpuSel.title = "Locked: the old size";
        }

        var memSel = document.createElement("select");
        memSel.setAttribute("aria-label", vm.name + " new memory");
        memSel.setAttribute("data-rz-mem", vm.id);
        (vm.mem_options_mb || [entry.memNew]).forEach(function (v) {
          var opt = document.createElement("option");
          opt.value = String(v);
          opt.textContent = fmtGb(v);
          if (v === entry.memNew) opt.selected = true;
          memSel.appendChild(opt);
        });
        if (vm.locked || isRestore) {
          memSel.disabled = true;
          memSel.title = "Locked: the old size";
        }

        selWrap.appendChild(cpuSel);
        selWrap.appendChild(memSel);
        tdNew.appendChild(selWrap);

        var hintRow = el("div", "rz-sug-hint");
        var hintTxt = el("span", "", "");
        function refreshHint() {
          if (vm.locked || isRestore) {
            hintTxt.textContent = "locked: the old size";
            hintTxt.className = "";
          } else if (entry.cpuNew === vm.default_cpu && entry.memNew === vm.default_mem_mb) {
            hintTxt.textContent = "suggested";
            hintTxt.className = "";
          } else {
            hintTxt.textContent = "edited (suggested " + vm.default_cpu + " vCPU, " + fmtGb(vm.default_mem_mb) + ")";
            hintTxt.className = "rz-edited";
          }
        }
        refreshHint();
        hintRow.appendChild(hintTxt);
        var leaveBtn = el("button", "rz-link-btn", "Leave off", {type: "button", "data-rz-leave": vm.id});
        leaveBtn.addEventListener("click", function () {
          entry.excluded = true;
          renderRows();
          updateSummary();
        });
        hintRow.appendChild(leaveBtn);
        tdNew.appendChild(hintRow);
        tr.appendChild(tdNew);

        // Col 4: Mode chip
        var tdMode = el("td", "rz-mode-cell");
        var chip = el("span", modeChipClass(m.kind), m.label);
        var whyEl = el("div", "rz-mode-why", m.why);
        tdMode.appendChild(chip);
        tdMode.appendChild(whyEl);
        tr.appendChild(tdMode);

        // Col 5: Notes (wrapping)
        var tdNotes = el("td", "rz-col-notes");
        if (warns.length) {
          warns.forEach(function (w) { tdNotes.appendChild(el("span", "rz-note-line", w)); });
        } else {
          tdNotes.appendChild(el("span", "rz-note-empty", isRestore ? "Restore run" : "\u2014"));
        }
        tr.appendChild(tdNotes);

        function onChange() {
          entry.cpuNew = Number(cpuSel.value);
          entry.memNew = Number(memSel.value);
          var nm = modePreview(vm, entry.cpuNew, entry.memNew, isRestore);
          chip.className = modeChipClass(nm.kind);
          chip.textContent = nm.label;
          whyEl.textContent = nm.why;
          mobWhy.textContent = nm.why;
          refreshHint();
          updateSummary();
        }
        cpuSel.addEventListener("change", onChange);
        memSel.addEventListener("change", onChange);
        tbody.appendChild(tr);
      });
    }

    function sendRequest(payload) {
      return fetch(API_URL, {
        method: "POST",
        credentials: "same-origin",
        headers: {"Content-Type": "application/json", "X-Portal-Token": TOKEN},
        body: JSON.stringify(payload)
      }).then(function (r) {
        return readJson(r).then(function (d) { return {ok: r.ok, status: r.status, data: d}; });
      });
    }

    reasonInput.addEventListener("input", updateSummary);

    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      errBanner.hidden = true;
      var active = activeEntries();
      if (!active.length || active.length > maxVms) return;
      var payload = isRestore
        ? {reason: reasonInput.value.trim(), restore_job: model.restore_job, vms: active.map(function (e) { return {id: e.vm.id}; })}
        : {reason: reasonInput.value.trim(), vms: active.map(function (e) { return {id: e.vm.id, new_cpu: e.cpuNew, new_memory_mb: e.memNew}; })};
      submitBtn.disabled = true;
      submitHint.textContent = "Starting check workflow\u2026";
      submitHint.className = "rz-submit-hint";

      sendRequest(payload).then(function (res) {
        if (!res.ok && res.data && res.data.confirmation) {
          if (!window.confirm(res.data.error || "Confirm launch?")) {
            submitHint.textContent = "Launch cancelled.";
            updateSummary();
            return null;
          }
          payload.confirmation = res.data.confirmation;
          return sendRequest(payload);
        }
        return res;
      }).then(function (res) {
        if (!res) return;
        if (!res.ok) {
          errBanner.textContent = (res.data && res.data.error) || ("Request refused (HTTP " + res.status + ").");
          errBanner.hidden = false;
          submitHint.textContent = "";
          updateSummary();
          return;
        }
        if (res.data && res.data.url) {
          window.location.href = res.data.url;
        }
      }).catch(function () {
        errBanner.textContent = "Could not reach the portal server. Try again.";
        errBanner.hidden = false;
        updateSummary();
      });
    });

    renderRows();
    updateSummary();
  }

  function init() {
    var params = new URLSearchParams(window.location.search);
    var restore = params.get("restore");
    var ids = params.get("ids");
    var filterVm = params.get("vm") || "";
    var query = "";
    if (restore) query = "?restore=" + encodeURIComponent(restore);
    else if (ids) query = "?ids=" + encodeURIComponent(ids);
    else {
      renderError("SA-RESIZE-45", "No VMs were selected. Go back to Right-sizing and tick at least one VM.");
      return;
    }
    fetch(API_URL + query, {credentials: "same-origin", cache: "no-store"})
      .then(function (r) {
        return readJson(r).then(function (d) { return {ok: r.ok, status: r.status, data: d}; });
      })
      .then(function (res) {
        if (!res.ok) {
          renderError((res.data && res.data.code) || "", (res.data && res.data.error) || ("HTTP " + res.status));
          return;
        }
        renderPage(res.data, filterVm);
      })
      .catch(function () {
        renderError("SA-RESIZE-42", "Could not load the resize request from the portal server.");
      });
  }

  init();
})();
