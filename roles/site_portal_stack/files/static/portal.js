// The site portal's pages (roles/site_portal_stack/files/site_portal.py serves them). No inline script anywhere: the
// pages run under script-src 'self'. Everything from the service or AAP goes into the page as text (textContent),
// never as HTML. A POST carries the page's token (X-Portal-Token) and goes to this site only.
"use strict";

const $ = (id) => document.getElementById(id);
const meta = (n) => { const m = document.querySelector('meta[name="' + n + '"]'); return m ? m.content : ""; };
const BASE = meta("portal-base") || "/portal/";
const el = (tag, cls, text) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = String(text);
  return e;
};
// a status as a word and a drawn mark, never a colour alone (the same marks as site_portal.py ICONS)
const SVG = "http://www.w3.org/2000/svg";
const ICON = {
  ok: [["path", {d: "M3.2 8.4l3 3 6.6-7", "stroke-linejoin": "round"}]],
  bad: [["path", {d: "M4 4l8 8M12 4l-8 8"}]],
  run: [["circle", {cx: 8, cy: 8, r: 5.2, "stroke-dasharray": "20 12"}]],
  wait: [["circle", {cx: 8, cy: 8, r: 5.4}], ["path", {d: "M8 5v3.3l2 1.3"}]],
  skip: [["circle", {cx: 8, cy: 8, r: 5.4}], ["path", {d: "M5.6 8h4.8"}]],
  arrow: [["path", {d: "M6 3.5L10.5 8 6 12.5", "stroke-linejoin": "round"}]],                                     // 1.92.0: the report button
  lock: [["rect", {x: 3.4, y: 7, width: 9.2, height: 6.2, rx: 1.5}], ["path", {d: "M5.5 7V5.4a2.5 2.5 0 015 0V7"}]],   // 1.92.0: may not decide
};
function icon(kind) {
  const s = document.createElementNS(SVG, "svg");
  s.setAttribute("class", "ic");
  s.setAttribute("viewBox", "0 0 16 16");
  s.setAttribute("aria-hidden", "true");
  for (const [tag, at] of ICON[kind] || ICON.skip) {
    const n = document.createElementNS(SVG, tag);
    n.setAttribute("fill", "none");
    n.setAttribute("stroke", "currentColor");
    n.setAttribute("stroke-width", "1.7");
    n.setAttribute("stroke-linecap", "round");
    for (const [k, v] of Object.entries(at)) n.setAttribute(k, v);
    s.append(n);
  }
  return s;
}
// status -> [icon, colour class, word]
const STATUS = {
  successful: ["ok", "s-ok", "Succeeded"], failed: ["bad", "s-critical", "Failed"], error: ["bad", "s-critical", "Error"],
  canceled: ["skip", "s-info", "Canceled"], running: ["run", "s-run", "Running"], pending: ["wait", "s-warning", "Pending"],
  waiting: ["wait", "s-warning", "Waiting"], new: ["wait", "s-warning", "New"], "not run": ["skip", "s-info", "Not run"],
};
function chip(status, word) {
  const s = STATUS[status] || ["skip", "s-info", status || "unknown"];
  const c = el("span", "chip " + s[1]);
  c.append(icon(s[0]), el("span", "", word || s[2]));
  return c;
}
function mark(kind, cls, word) {      // a chip that is not a job's status (Fixed, Still there, Not checked)
  const c = el("span", "chip " + cls);
  c.append(icon(kind), el("span", "", word));
  return c;
}
// times come from the service as the report pages show them (report_time_zone, 24 h): "2026-11-15 20:06 CET"
function when(text) {
  return siteDate(text);
}
function took(sec) {
  if (sec === null || sec === undefined || sec === "") return "";
  const s = Math.round(Number(sec));
  if (!isFinite(s)) return "";
  return s < 60 ? s + " s" : s < 3600 ? Math.floor(s / 60) + " min " + (s % 60) + " s" : Math.floor(s / 3600) + " h " + Math.floor((s % 3600) / 60) + " min";
}
async function portalResponseJson(response) {
  // a reply that is not JSON: an empty success stays a success; a page on success (a sign-in page after a redirect) or any
  // refusal by the web server says what came back - never "Unexpected token <", never a false "saved"
  const fail = (extra) => {
    const e = new Error(("The web server refused it: HTTP " + response.status + " " + (response.statusText || "")).trimEnd() + extra);
    e.status = response.status;
    return e;
  };
  const hint = response.status === 413
    ? " - the upload is bigger than nginx allows (client_max_body_size in the /portal/ block; docs/PORTAL_ZERO_TRUST.md)"
    : "";
  const page = " - the portal answered with a page, not data: reload the page (the sign-in may have expired)";
  if (typeof response.text === "function") {
    const text = await response.text();
    if (!text.trim()) {
      if (response.ok) return {};
      throw fail(hint);
    }
    try {
      return JSON.parse(text);
    } catch (error) {
      throw fail(response.ok ? page : hint);
    }
  }
  try {
    return await response.json();
  } catch (error) {
    if (!(error instanceof SyntaxError)) throw error;
    if (response.ok) return {};
    throw fail(hint);
  }
}
async function call(path, opts) {
  const r = await fetch(BASE + path, Object.assign({credentials: "same-origin", cache: "no-store"}, opts || {}));
  const body = await portalResponseJson(r);
  if (!r.ok) { const e = new Error(body.error || ("HTTP " + r.status)); e.body = body; e.status = r.status; throw e; }
  return body;
}
function post(path, data, signal) {
  return call(path, {method: "POST", headers: {"Content-Type": "application/json", "X-Portal-Token": meta("portal-token")},
                     body: JSON.stringify(data || {}), signal});
}
async function confirmedPost(path, data) {
  try {
    return await post(path, data);
  } catch (error) {
    if (!error.body || !error.body.confirmation) throw error;
    if (!window.confirm(error.message)) throw new Error("Launch cancelled.");
    return post(path, {...data, confirmation: error.body.confirmation});
  }
}
function facts(dl, pairs) {
  dl.replaceChildren();
  for (const [k, v] of pairs) {
    if (v === "" || v === null || v === undefined) continue;
    const d = el("div");
    const dd = el("dd");
    if (v instanceof Node) dd.append(v); else dd.textContent = String(v);
    d.append(el("dt", "", k), dd);
    dl.append(d);
  }
}

// ---- the confirm page: Run sends the values; the service checks every one again
const qa = (node, sel) => Array.from(Element.prototype.querySelectorAll.call(node, sel));
function actionPage() {
  const f = $("run");
  if (f) initRun(f);
}
function initRun(f) {                  // the confirm page's form, or the Run dialog's (the same handler)
  // 1.133.0 (Codex #12): a form fetched now carries a fresh token - the page's own may be hours old: use the new one
  const fresh = f.querySelector('input[name="portal-token"]');
  const tm = document.querySelector('meta[name="portal-token"]');
  if (fresh && fresh.value && tm) tm.content = fresh.value;
  const go0 = $("go"), jts = qa(f, 'input[name="portal-job-type"]');
  const label = () => { const c = jts.filter((x) => x.checked)[0]; if (go0 && c) go0.textContent = c.value === "check" ? "Launch as Check" : "Launch job"; };
  jts.forEach((x) => x.addEventListener("change", label));
  label();
  EventTarget.prototype.addEventListener.call(f, "submit", async (ev) => {          // a survey variable can be named like a form property: the form is read with the prototypes
    ev.preventDefault();
    const go = $("go");
    if (go.disabled) return;
    const vars = Object.create(null);          // a survey variable can be called constructor or toString: it is data, never an inherited property
    for (const x of qa(f, "input[type=number]")) if (x.validity && x.validity.badInput) { $("state").textContent = "A number is not finished."; $("state").className = "state bad"; x.focus(); return; }
    for (const x of qa(f, "input, select, textarea")) {
      if (!x.name || x.name === "portal-token" || x.name === "portal-sig" || x.name === "portal-job-type" || x.name === "portal-expand" || x.disabled) continue;
      if (x.type === "checkbox") { if (!vars[x.name]) vars[x.name] = []; if (x.checked) vars[x.name].push(x.value); }
      else if (x.dataset.pick) { if (!vars[x.name]) vars[x.name] = []; vars[x.name].push(x.value); }
      else vars[x.name] = x.value;
    }
    for (const b of qa(f, ".picker[data-on]")) { const n = b.dataset.picker; if (!vars[n]) vars[n] = []; }
    for (const w of qa(f, ".field")) { w.classList.remove("bad"); const y = w.querySelector(".why"); if (y) y.textContent = ""; }
    go.disabled = true;
    $("state").textContent = "Starting…";
    try {
      const sg = qa(f, 'input[name="portal-sig"]')[0];
      // the Job type: the one picked (a template that asks it at launch), or the Check the address asked of one fixed to Check
      const jt = qa(f, 'input[name="portal-job-type"]:checked')[0] || qa(f, 'input[type="hidden"][name="portal-job-type"]')[0];
      const xp = qa(f, 'input[type="hidden"][name="portal-expand"]')[0];          // opened by Expand...: the server checks its choice
      const r = await confirmedPost("api/actions/" + encodeURIComponent(Element.prototype.getAttribute.call(f, "data-action")), {vars, sig: sg ? sg.value : undefined, job_type: jt ? jt.value : undefined, expand: xp ? xp.value : undefined});
      rememberRunning(r.job_id);
      $("state").textContent = "Started: job " + r.job_id + (r.warning ? ". " + r.warning : "") + ". Opening it…";
      location.assign(r.url);
    } catch (e) {
      const p = (e.body && e.body.problems) || {};
      for (const [k, why] of Object.entries(p)) {
        const x = qa(f, '[name="' + CSS.escape(k) + '"]')[0];
        if (x) { const w = x.closest(".field"); const y = w && w.querySelector(".why"); if (y) { w.classList.add("bad"); y.textContent = (w.querySelector("label").textContent + " " + why); } }
      }
      $("state").textContent = e.message;
      $("state").className = "state bad";
      go.disabled = false;
    }
  });
}

// ---- 1.87.0: motion (portal.css, html.moves - portal-theme.js sets it from portal_motion and the system's reduced-motion request). Counts go up on
// the first load and bump when they change later; a running row counts its run time; the job's ring moves on from its last fill; a skeleton shows the
// next page's shape while it loads. All of it is made of elements and attributes - no HTML from strings, no inline style.
const moves = () => document.documentElement.classList.contains("moves");
const TOAST_MS = 8000;                        // a toast that closes by itself (1.92.0: 8 s, was 12); portal.css draws its time left over the same 8 s
const TOAST_SHOWN = 2;                        // 1.92.0: toasts shown at once; the rest wait ("+N more")
function bump(node) {
  if (!moves()) return;
  node.classList.remove("mv-bump");
  void node.offsetWidth;                      // so the bump starts again
  node.classList.add("mv-bump");
}
function countUp(node) {                      // "All 12" -> All 0 ... All 12; what is not a number stays
  const tn = Array.from(node.childNodes).find((n) => n.nodeType === 3 && /\d/.test(n.nodeValue));
  const m = tn && /^(\D*)(\d+)(.*)$/.exec(tn.nodeValue);
  if (!m || !moves() || !Number(m[2])) return;
  const to = Number(m[2]), t0 = performance.now();
  tn.nodeValue = m[1] + "0" + m[3];
  const step = (t) => {
    if (!tn.isConnected) return;              // the page put a new count in meanwhile: that one is final
    if (!moves()) { tn.nodeValue = m[1] + to + m[3]; return; }       // the system asked for less motion meanwhile: the number, at once
    const p = Math.min(1, Math.max(0, (t - t0) / 700));
    tn.nodeValue = m[1] + Math.round(to * (1 - Math.pow(1 - p, 3))) + m[3];
    if (p < 1) requestAnimationFrame(step); else bump(node);
  };
  requestAnimationFrame(step);
}
function runTimes() {                         // the rows of running jobs: "running · 7 min 5 s", from their start (data-t0, UTC seconds) - read again each time, so rows swapped in count too
  const now = Date.now() / 1000;
  for (const li of document.querySelectorAll("#jrows li[data-t0]")) {
    const sm = li.querySelector(".r small");
    if (!sm || li.dataset.st !== "running") continue;
    sm.classList.add("mv-el");
    sm.textContent = "running \u00b7 " + took(Math.max(0, now - Number(li.dataset.t0)));
  }
}
let clockTimer = 0;
function clock() {                            // the 1 s clock: only while a row has a start to count from and the page is in view (again after each list swap)
  const want = !document.hidden && !!document.querySelector("#jrows li[data-t0]");
  if (want) runTimes();
  if (want && !clockTimer) clockTimer = setInterval(clock, 1000);
  else if (!want && clockTimer) { clearInterval(clockTimer); clockTimer = 0; }
}
function ringFrom(pane) {                     // the fill the ring shows now (its stroke-dashoffset), or null
  const a = pane && pane.querySelector(".ring .a");
  return a ? a.getAttribute("stroke-dashoffset") : null;
}
function ringIn(pane, from) {                 // the service drew the ring at its fill; with motion it moves there from "from" (empty on the first load)
  const r = pane && pane.querySelector(".ring");
  if (!r || !moves() || from === null) return;
  const a = r.querySelector(".a"), to = r.dataset.o;
  if (from === undefined) from = a.getAttribute("stroke-dasharray");
  if (String(from) === String(to)) return;
  a.classList.add("mv-hold");                 // jump to where it was, then move on
  a.setAttribute("stroke-dashoffset", from);
  void getComputedStyle(a).strokeDashoffset;
  a.classList.remove("mv-hold");
  requestAnimationFrame(() => requestAnimationFrame(() => a.setAttribute("stroke-dashoffset", to)));
}
const SKEL_MS = 8000;
function unskel(box) {                        // the content back, as it was
  if (!box.dataset.skel) return;
  clearTimeout(box._skelTimer);
  delete box._skelTimer;
  box.replaceChildren(...(box._kept || []));
  delete box.dataset.skel;
  if (box._back) { const f = box._back; box._back = null; f(); }
}
function skeleton(box, rows, back) {          // the shape of what comes, while the next page loads; it goes again (back() is called) when the page stays
  if (!box || box.dataset.skel) return;
  box._back = back || null;
  box._skelTimer = setTimeout(() => unskel(box), SKEL_MS);
  const k = el("div", "skel");
  k.setAttribute("aria-busy", "true");
  k.setAttribute("aria-label", "Loading");
  for (const c of rows) k.append(el("i", c));
  box._kept = Array.from(box.childNodes);
  box.dataset.skel = "1";
  box.replaceChildren(k);
}
window.addEventListener("pageshow", (ev) => {
  if (!ev.persisted) return;
  for (const b of document.querySelectorAll("[data-skel]")) unskel(b);
});

// ---- the Jobs page (1.78.0): a list on the left (My jobs | All jobs, search, status chips), the job on the right. The server renders both
// (the page reads the same without scripts); while the job runs this swaps the server's pane in every 3 s - and stops when it says it is done.
function groupTag(group) {
  if (!group || !group.label) return document.createTextNode("");
  const names = {linux:"linux", windows:"windows", stig:"stig", storage:"storage", certs:"cert",
                 network:"network", tickets:"ticket", act:"ask", admin:"admin", other:"job"};
  const tag = el("span", "b-gtag"), svg = document.createElementNS(SVG, "svg"), use = document.createElementNS(SVG, "use");
  svg.setAttribute("class", "card-glyph");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  use.setAttribute("href", "#i-" + (names[group.key] || "job"));
  svg.append(use);
  tag.append(svg, group.label);
  return tag;
}
function siteLink(label, href, cls) {
  if (typeof href !== "string" || !href.startsWith(BASE)) return null;
  try {
    const url = new URL(href, location.href);
    if (url.origin !== location.origin || !url.pathname.startsWith(BASE)) return null;
  } catch { return null; }
  const link = el("a", cls, label);
  link.href = href;
  return link;
}
function siteDate(value) {
  return String(value || "").replace(/(\d)-(?=\d)/g, "$1‑");
}
async function scheduledJobs() {
  const box = $("scheduled"), note = $("schedule-note");
  try {
    const data = await call("api/jobs/scheduled");
    note.textContent = data.why || "";
    note.hidden = !data.why;
    for (const job of data.items) {
      const row = el("li", "card b-scard"), last = job.last, line = el("div", "b-where");
      line.append(groupTag(job.group), job.plan);
      if (job.late) line.append(mark("wait", "s-warning", "Late"));
      if (!job.enabled) line.append(mark("skip", "s-info", "schedule off"));
      row.append(el("b", "", job.template), line);
      const times = el("div", "b-where");
      if (last) times.append(el("span", "", "Last"), chip(last.status), el("span", "", siteDate(last.when)), el("span", "", last.took || ""));
      if (job.next) times.append(el("span", "", "Next " + siteDate(job.next)));
      row.append(times);
      for (const [label, href] of [["Open report", job.report], ["Open run", job.run]]) {
        const a = siteLink(label, href, "btn sm");
        if (a) times.append(a);
      }
      box.append(row);
    }
    if (!data.items.length) box.append(el("li", "empty", "No scheduled run that you may see."));
    if (data.at) box.after(el("p", "foot", "Updated " + siteDate(data.at) + " - " + data.tz));
  } catch (e) {
    note.hidden = false;
    note.textContent = "Could not read the schedule - " + e.message;
  }
}
function jobList() {
  const box = $("jl");
  if (!box) return () => {};
  const q = $("jq"), groups = $("jgroups"), key = "site-portal-jobs-group";
  let st = "", group = "";
  try { group = localStorage.getItem(key) || ""; } catch { /* browser storage off */ }
  const apply = () => {
    const t = (q.value || "").trim().toLowerCase();
    if (!Array.from(groups.children).some(b => b.dataset.grp === group)) group = "";
    for (const li of $("jrows").children) {
      li.hidden = !!((st && li.dataset.st !== st) || (group && li.dataset.grp !== group) || (t && !li.dataset.q.includes(t)));
    }
    for (const b of $("jchips").children) b.setAttribute("aria-pressed", String(b.dataset.st === st));
    for (const b of groups.children) b.setAttribute("aria-pressed", String(b.dataset.grp === group));
  };
  q.addEventListener("input", apply);
  $("jchips").addEventListener("click", ev => {
    const b = ev.target.closest("button");
    if (b) { st = b.dataset.st; apply(); }
  });
  groups.addEventListener("click", ev => {
    const b = ev.target.closest("button");
    if (!b) return;
    group = b.dataset.grp;
    try { localStorage.setItem(key, group); } catch { /* keep for this page */ }
    apply();
  });
  apply();
  return apply;
}
// 1.79.6: a job is over for the page when AAP says so - its running mark (.d.run, .ic-run) never stays after that
const LIVE = ["running", "pending", "waiting", "new"];
function jobsPage() {
  if ($("scheduled")) return scheduledJobs();
  const apply = jobList();
  document.addEventListener("click", (ev) => {
    const b = ev.target.closest && ev.target.closest("button");
    if (!b) return;
    if (b.dataset.copy && navigator.clipboard) navigator.clipboard.writeText(b.dataset.copy).then(() => { b.textContent = "Copied"; setTimeout(() => { b.textContent = "Copy"; }, 1500); }, () => {});
    if (b.hasAttribute("data-copylink") && navigator.clipboard) navigator.clipboard.writeText(location.href).then(() => { b.textContent = "Copied"; setTimeout(() => { b.textContent = "Copy link"; }, 1500); }, () => {});
    if (b.hasAttribute("data-print")) window.print();
  });
  // 1.79.6: one request a turn - while the open job runs, its pane and the list come in the same answer (?pane=1&list=); when only rows of the
  // list run, the list alone, every 6 s. So each row and the pane end in their final state while the page is open, within the same per-person
  // budget as before. Nothing is asked while the page is hidden; coming back asks at once, but never sooner than the wait in force.
  let pane = $("jd"), wait = 3000, timer = 0, busy = false, last = 0;
  if (!pane) return;
  function shareJob() {
    const foot = pane.querySelector(".pane-btns");
    if (foot) foot.prepend(window.SAPortalCopy.summaryButton("Jobs", pane.querySelector("h2").textContent,
      ["Job " + pane.dataset.job, pane.dataset.status, pane.querySelector(".res.one .chip")?.textContent], BASE + "jobs/" + pane.dataset.job +
      (pane.dataset.via ? "?via=" + pane.dataset.via : "")));
  }
  shareJob();
  ringIn(pane);
  // 1.92.0: the job page's Approve / Deny (the server drew them for an approver who may decide): the same question and call as Approvals
  const decideBox = () => {
    const row = pane.querySelector("#decide .dbtns[data-aid]");
    if (!row || row.dataset.wired) return;
    row.dataset.wired = "1";
    decider(row, +row.dataset.aid, () => { last = 0; tick(); });         // asked at once (last 0), the wait kept: a failed read never loops (1.110.0)
  };
  decideBox();
  if (+pane.dataset.wait) wait = +pane.dataset.wait;
  clock();
  document.addEventListener("visibilitychange", clock);
  $("jrows").addEventListener("click", (ev) => {              // 1.87.0: another job picked - its pane's shape while its page loads
    const a = ev.target.closest && ev.target.closest("a");
    if (!a || ev.defaultPrevented || ev.button || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
    if (pane.dataset.skel) { ev.preventDefault(); return; }
    if (a.getAttribute("href").split("?")[0].endsWith("/jobs/" + pane.dataset.job)) return;
    const li = a.parentNode;
    li.classList.add("picked");                                  // marked as coming; the open job keeps on and aria-current until the next page is there
    skeleton(pane, ["h", "s", "b", "", "", "s", "b"], () => { li.classList.remove("picked"); tick(); });
  });
  const paneLive = () => !!(pane && pane.dataset.done === "0" && pane.dataset.job);
  const listLive = () => !!document.querySelector("#jrows li[data-st=running]");
  function putList(fresh) {                    // the rows and the chips' counts; the search box stays (its focus, what is typed), the filter applies again
    const rows = $("jrows"), chips = $("jchips");
    const nr = fresh && fresh.querySelector("#jrows"), nc = fresh && fresh.querySelector("#jchips");
    if (!rows || !nr) return;
    const old = new Map(Array.from(rows.children).map((li) => [li.querySelector("a") ? li.querySelector("a").getAttribute("href").split("?")[0] : "", li]));
    const id = pane && pane.dataset.job;
    const out = [];
    for (const li of Array.from(nr.children)) {
      const href = li.querySelector("a") ? li.querySelector("a").getAttribute("href").split("?")[0] : "";
      const was = old.get(href);
      // AAP did not give this job's status just now: the row stays as it was (asked again next turn), never "over" by a failed read
      if (li.dataset.status === "unknown" && was && was.dataset.st === "running") { out.push(was); continue; }
      const n = document.importNode(li, true);
      const on = !!(id && href.endsWith("/jobs/" + id));
      n.classList.toggle("on", on);
      if (on) n.setAttribute("aria-current", "true"); else n.removeAttribute("aria-current");
      out.push(n);
    }
    rows.replaceChildren(...out);
    clock();
    if (chips && nc) {                          // the counts; the pressed chip is set again by apply
      const pressed = Array.from(chips.children).find((b) => b.getAttribute("aria-pressed") === "true");
      chips.replaceChildren(...Array.from(nc.children).map((b) => document.importNode(b, true)));
      for (const b of chips.children) b.setAttribute("aria-pressed", pressed && b.dataset.st === pressed.dataset.st ? "true" : "false");
    }
    const ng = fresh.querySelector("#jgroups");
    if (ng) $("jgroups").replaceChildren(...Array.from(ng.children).map(b => document.importNode(b, true)));
    apply();
  }
  function gone() {                            // no longer this person's to see (403/404): said in place, nothing of the old view left
    const p = el("section", "card jd");
    p.id = "jd"; p.dataset.done = "1";
    p.append(el("p", "empty", "This job is not available here any more."));
    pane.replaceWith(p);
    pane = p;
  }
  async function tick() {
    clearTimeout(timer);
    if (busy || document.hidden || pane.dataset.skel || !(paneLive() || listLive())) return;
    const early = wait - (Date.now() - last);
    if (early > 50) { timer = setTimeout(tick, early); return; }               // a resume never asks sooner than the wait in force
    busy = true;
    last = Date.now();
    const scope = ($("jl") && $("jl").dataset.scope) || "mine";
    try {
      const both = paneLive();
      const url = both ? "jobs/" + encodeURIComponent(pane.dataset.job) + "?pane=1&list=" + encodeURIComponent(scope) + (pane.querySelector("#job-output[data-raw]") ? "&output=raw" : "") + (pane.dataset.via ? "&via=" + encodeURIComponent(pane.dataset.via) : "")
                       : "jobs?list=1&scope=" + encodeURIComponent(scope);
      const r = await fetch(BASE + url, {credentials: "same-origin", headers: {"Accept": "text/html"}});
      if (r.status === 429) wait = 10000;
      else if (both && (r.status === 403 || r.status === 404)) { gone(); wait = 6000; }
      else if (!r.ok) throw new Error("HTTP " + r.status);
      else {
        const doc = new DOMParser().parseFromString(await r.text(), "text/html");
        const np = both && doc.querySelector("#jd");
        let stale = false;
        if (np && np.dataset.error) stale = true;                                // AAP could not say just now: the pane stays as it was
        else if (np && !pane.dataset.skel) {
          const same = np.dataset.job === pane.dataset.job;
          const was = same ? ringFrom(pane) : undefined;
          const fresh = document.importNode(np, true);
          // 1.92.0: the decision box stays as the person left it - a question being answered is not swapped away; an open panel stays open
          const oldBox = same && pane.querySelector("#decide"), newBox = fresh.querySelector("#decide");
          const previous = oldBox?.querySelector("[data-aid]")?.dataset, next = newBox?.querySelector("[data-aid]")?.dataset;
          if (oldBox?.dataset.hold && previous && next && previous.aid === next.aid && previous.approveBlocked === next.approveBlocked &&
              previous.savedJob === next.savedJob && previous.pendingJob === next.pendingJob) newBox.replaceWith(oldBox);
          else if (oldBox && newBox && oldBox.querySelector("details.wic[open]") && newBox.querySelector("details.wic")) newBox.querySelector("details.wic").open = true;
          if (same) {
            const open = new Set(Array.from(pane.querySelectorAll("details[data-output-fold][open]"), d => d.dataset.outputFold));
            for (const d of fresh.querySelectorAll("details[data-output-fold]")) d.open = open.has(d.dataset.outputFold);
          }
          pane.replaceWith(fresh); pane = $("jd");
          shareJob();
          ringIn(pane, was);
          decideBox();
        }
        putList(doc.querySelector("#jl"));
        wait = stale ? Math.min(Math.max(wait * 2, 6000), 30000) : (paneLive() ? (+pane.dataset.wait || 3000) : 6000);
      }
    } catch (e) { wait = Math.min(Math.max(wait * 2, 3000), 30000); }       // a failed answer: ask again later (3 s at least), never stop for good
    busy = false;
    if (paneLive() || listLive()) timer = setTimeout(tick, wait);
  }
  document.addEventListener("visibilitychange", () => { if (!document.hidden) tick(); });
  last = Date.now();
  timer = setTimeout(tick, wait);
}

// ---- the host picker (1.78.0): a searchable list of the inventory's hosts and groups, to tick one or many. The server renders a plain
// multi-select (it works without scripts); this puts the search box, the chips and the list in its place. Every pick is checked again by the service.
function hostPickers() {
  for (const box of document.querySelectorAll(".picker[data-picker]")) {
    const sel = box.querySelector("select");
    if (!sel || box.dataset.on) continue;
    box.dataset.on = "1";
    const field = box.dataset.picker, cap = parseInt(box.dataset.max, 10) || 50, src = box.dataset.src;
    // name -> {c: the hosts it stands for, m: its hosts when known (a host; a group opened in the Group drop-down)} - 1.129.0: the
    // count is the distinct union of the known ones (a host inside a picked group is not counted twice); the server counts again
    const single = box.dataset.action === "lvm_grow";
    const picked = new Map();
    for (const o of sel.selectedOptions) { const m = /\((\d+) hosts?\)$/.exec(o.textContent); picked.set(o.value, m ? {c: parseInt(m[1], 10), m: null} : {c: 1, m: [o.value]}); }
    sel.disabled = true;
    sel.hidden = true;
    for (const x of box.querySelectorAll(".help")) x.hidden = true;
    const chips = el("div", "pk-chips"), q = el("input", "pk-q"), list = el("ul", "pk-list"), foot = el("p", "pk-foot muted-line");
    const all = el("button", "btn pk-all", "Select all shown"), note = el("span", "muted-line pk-note"), hid = el("div", "pk-hidden");
    // 1.129.0: the group drop-down - all, or one group of the inventory: its hosts, to pick the whole group or some of them
    const gsel = el("select", "pk-group"), gwrap = el("div", "pk-gbar"), glab = el("label", "pk-glab", "Group");
    gsel.id = "pk-g-" + field; glab.htmlFor = gsel.id;
    gsel.append(new Option("All hosts and groups", ""));
    gwrap.append(glab, gsel);
    gwrap.hidden = true;
    let group = "", groupsAsked = false;
    q.type = "search"; q.placeholder = "Search hosts and groups"; q.autocomplete = "off"; q.spellcheck = false;
    q.setAttribute("role", "combobox"); q.setAttribute("aria-expanded", "true"); q.setAttribute("aria-controls", "pk-" + field);
    q.setAttribute("aria-label", "Search the inventory's hosts and groups");
    list.id = "pk-" + field; list.setAttribute("role", "listbox"); list.setAttribute("aria-multiselectable", String(!single));
    all.type = "button";
    const bar = el("div", "pk-bar"); bar.append(all, note);
    box.append(chips, gwrap, q, list, foot, bar, hid);
    let rows = [], on = 0, seq = 0, timer = 0, matches = 0, stale = "";
    function total(extra) {
      const seen = new Set(); let n = 0;
      for (const v of (extra ? [...picked.values(), extra] : picked.values())) { if (v.m) for (const h of v.m) seen.add(h); else n += v.c || 0; }
      return seen.size + n;
    }
    const entry = (r) => ({c: r.count, m: r.m || (r.kind === "group" ? null : [r.name])});
    function sync() {
      chips.replaceChildren();
      hid.replaceChildren();
      for (const [name, v] of picked) {
        const c = v.c;
        const chip = el("span", "chip s-info pk-chip");
        chip.append(el("span", "", c > 1 ? name + " (" + c + ")" : name));
        const x = el("button", "pk-x", "×");
        x.type = "button"; x.setAttribute("aria-label", "Remove " + name);
        x.addEventListener("click", () => { picked.delete(name); sync(); draw(); q.focus(); });
        chip.append(x);
        chips.append(chip);
        const h = document.createElement("input");
        h.type = "hidden"; h.name = field; h.value = name; h.dataset.pick = "1";
        hid.append(h);
      }
      if (!picked.size) chips.append(el("span", "muted-line", "Nothing picked yet."));
      note.textContent = "About " + total() + " of " + cap + " hosts";
    }
    // the server counts the distinct hosts of the groups and says when it is too many; a name that is a host's and a group's is never
    // picked (a Limit cannot tell them apart).
    function fits(r) { return picked.has(r.name) || (!r.ambiguous && r.count <= cap); }
    function why(r) { return r.ambiguous ? "Also a group's name in the inventory: a Limit cannot tell them apart" : "Too big: at most " + cap + " hosts"; }
    let gInfo = null, nHosts = 0, nGroups = 0, emptyText = "Nothing matches.";
    function head(text, extra) {
      const li = el("li", "pk-head"); li.setAttribute("role", "presentation");
      li.append(el("span", "pk-htext", text));
      if (extra) li.append(extra);
      list.append(li);
    }
    function draw() {
      list.replaceChildren();
      if (gInfo) {                                  // one group: the whole group as one pick, then its hosts
        const r = {name: gInfo.name, kind: "group", count: gInfo.count, ambiguous: gInfo.ambiguous,
                   m: (!q.value.trim() && rows.length === gInfo.count) ? rows.map((x) => x.name) : null}, on_ = picked.has(r.name);
        const b = el("button", "btn pk-whole", on_ ? "Whole group picked" : "Pick the whole group (" + r.count + ")");
        b.type = "button"; b.disabled = !on_ && !fits(r);
        if (!fits(r)) b.title = why(r);
        b.addEventListener("click", () => { toggle(r); });
        head(gInfo.name + " · " + gInfo.count + " host" + (gInfo.count === 1 ? "" : "s") + (matches < gInfo.count ? " · " + matches + " match" : ""), b);
      }
      rows.forEach((r, i) => {
        if (!gInfo && r.kind === "group" && (i === 0 || rows[i - 1].kind !== "group")) head("Groups (" + nGroups + ")");
        if (!gInfo && r.kind !== "group" && (i === 0 || rows[i - 1].kind === "group")) head("Hosts (" + nHosts + ")");
        const li = el("li", "pk-row" + (i === on ? " on" : "") + (picked.has(r.name) ? " sel" : "") + (fits(r) ? "" : " off"));
        li.setAttribute("role", "option"); li.setAttribute("aria-selected", picked.has(r.name) ? "true" : "false");
        if (!fits(r)) { li.setAttribute("aria-disabled", "true"); li.title = why(r); }
        const mark = el("span", "pk-box"); mark.setAttribute("aria-hidden", "true"); mark.textContent = picked.has(r.name) ? "✓" : "";
        const step = r.step ? " · " + r.step : "";
        const kind = r.ambiguous ? r.kind + " · also a " + (r.kind === "group" ? "host's" : "group's") + " name - cannot be picked"
          : r.kind !== "group" ? "host" + step
          : "group · " + r.count + " host" + (r.count === 1 ? "" : "s") + step + " · " + (fits(r) ? "fits" : "too big: at most " + cap);
        li.append(mark, el("span", "pk-name", r.name), el("span", "pk-kind", kind));
        li.addEventListener("mousedown", (ev) => { ev.preventDefault(); on = i; toggle(r); });
        list.append(li);
      });
      if (!rows.length) list.append(el("li", "pk-empty", emptyText));
      foot.textContent = (stale ? stale + " " : "") + (matches > rows.length ? (matches - rows.length) + " more - type to narrow." : "");
      const free = rows.filter((r) => !picked.has(r.name) && fits(r)).length;
      all.textContent = "Select all shown" + (free ? " (" + free + ")" : "");
      all.disabled = !rows.some((r) => !picked.has(r.name) && fits(r) && total(entry(r)) <= cap);
    }
    function toggle(r) {
      if (single && !picked.has(r.name) && fits(r)) picked.clear();
      if (picked.has(r.name)) picked.delete(r.name); else if (fits(r)) picked.set(r.name, entry(r));
      sync(); draw();
    }
    function clear(text) {                          // 1.129.0: nothing of the last answer stays pickable while the next one is asked
      rows = []; gInfo = null; matches = 0; on = 0; emptyText = text; stale = "";
      list.replaceChildren(el("li", "pk-empty", text));
      all.disabled = true;
    }
    const readingText = "Reading the inventory (the first time can take a minute)...";
    function failed() {
      clear("The inventory could not be read just now - pick the group again, or type to try again.");
      foot.textContent = "The inventory could not be read just now.";
    }
    async function ask(my = ++seq, deadline = Date.now() + 120000, failures = 0) {
      if (my !== seq || !box.isConnected) return;
      const left = deadline - Date.now();
      if (left <= 0) { failed(); return; }
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), Math.min(15000, left));
      function retry(errors) {
        clear(readingText);
        foot.textContent = "";
        timer = setTimeout(() => ask(my, deadline, errors), Math.min(3000, Math.max(0, deadline - Date.now())));
      }
      let r;
      const wantGroups = !groupsAsked;
      try {
        r = await call("api/inventory?q=" + encodeURIComponent(q.value.trim()) + (box.dataset.inv ? "&inv=" + encodeURIComponent(box.dataset.inv) : "")
          + (box.dataset.action ? "&action=" + encodeURIComponent(box.dataset.action) : "")
          + (box.dataset.os ? "&os=" + encodeURIComponent(box.dataset.os) : "") + (group ? "&group=" + encodeURIComponent(group) : "") + (wantGroups ? "&groups=1" : ""),
          {signal: controller.signal});
        if (!Array.isArray(r.items)) throw new Error("Incomplete inventory response");
      } catch (e) {
        if (my !== seq) return;
        if (failures < 2 && Date.now() < deadline) retry(failures + 1); else failed();
        return;
      } finally {
        clearTimeout(timeout);
      }
      if (my !== seq) return;
      if (r.reading) { retry(0); return; }
      emptyText = "Nothing matches.";
      const osNote = box.querySelector(".pk-os");
      if (osNote) osNote.textContent = (r.os_note || (r.os === "windows" ? "Windows hosts only." : "")).replace(/ \(portal_[^)]*\)/g, "");
      if (wantGroups && r.groups) {
        groupsAsked = true;
        for (const g of r.groups) gsel.append(new Option(g.name + " (" + g.count + ")", g.name));
        if (r.groups_more) { const o = new Option(r.groups_more + " more groups - type a group's name in the search", ""); o.disabled = true; gsel.append(o); }
        gwrap.hidden = !r.groups.length;
        if (single && r.groups.length && !r.groups_more && r.groups.length <= 8) {
          const filters = el("div", "lvg-filters");
          gwrap.hidden = true;
          for (const opt of gsel.options) {
            const filter = el("button", "btn sm2", opt.value || "All hosts");
            filter.type = "button";
            filter.setAttribute("aria-pressed", String(!opt.value));
            filter.onclick = () => {
              for (const b of filters.children) b.setAttribute("aria-pressed", String(b === filter));
              gsel.value = opt.value;
              gsel.dispatchEvent(new Event("change"));
            };
            filters.append(filter);
          }
          gwrap.after(filters);
        }
      }
      rows = r.items || []; matches = r.matches || rows.length; stale = r.stale || ""; on = 0;
      nHosts = r.hosts || 0; nGroups = r.groups_n || 0; gInfo = r.group || null;
      if (single) {
        rows = rows.filter(r => r.kind !== "group");
        gInfo = null;
        all.hidden = true;
        gsel.options[0].text = "All hosts";
      }
      draw();
      if (r.error && !rows.length) { foot.textContent = r.error.replace(/ \(portal_[^)]*\)/g, ""); all.disabled = true; }
    }
    all.addEventListener("click", () => {
      for (const r of rows) if (!picked.has(r.name) && fits(r) && total(entry(r)) <= cap) picked.set(r.name, entry(r));
      sync(); draw();
    });
    q.addEventListener("input", () => { seq++; clearTimeout(timer); timer = setTimeout(ask, 150); });
    gsel.addEventListener("change", () => {
      group = gsel.value; q.placeholder = group ? "Search the hosts of " + group : "Search hosts and groups";
      clearTimeout(timer); seq++; clear("Reading " + (group || "the inventory") + " …"); foot.textContent = ""; ask();
    });
    q.addEventListener("keydown", (ev) => {
      if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
        ev.preventDefault();
        if (rows.length) on = (on + (ev.key === "ArrowDown" ? 1 : -1) + rows.length) % rows.length;
        draw();
        const cur = list.querySelector(".pk-row.on"); if (cur && cur.scrollIntoView) cur.scrollIntoView({block: "nearest"});
      } else if ((ev.key === "Enter" || (ev.key === " " && !q.value)) && rows[on]) { ev.preventDefault(); toggle(rows[on]); }
      else if (ev.key === "Backspace" && !q.value && picked.size) { picked.delete(Array.from(picked.keys()).pop()); sync(); draw(); }
    });
    sync();
    ask();
  }
}

// ---- a long survey list (1.208.1): a search box, the picks as chips and a short list. The server's own checkboxes or drop-down stay
// the form's fields (the same names, the same checks), so it works without scripts too.
const LONG_LIST = 10;
function longLists() {
  const words = (q) => q.value.toLowerCase().split(/\s+/).filter(Boolean);
  const hit = (text, ws) => ws.every((w) => text.includes(w));
  const search = (label) => {
    const q = el("input", "pk-q");
    q.type = "search"; q.placeholder = "Type a name or address to search"; q.autocomplete = "off"; q.spellcheck = false;
    q.setAttribute("aria-label", "Search " + label);
    return q;
  };
  const labelOf = (field) => { const l = field.querySelector("label[id]"); return l ? l.textContent.replace(/ \*$/, "") : "the list"; };
  for (const box of document.querySelectorAll('.field > .multi[role="group"]')) {
    const opts = Array.from(box.querySelectorAll("label.opt"), (row) => ({row, tick: row.querySelector("input[type=checkbox]"), text: row.textContent.trim()}));
    if (box.dataset.on || opts.length <= LONG_LIST || opts.some((o) => !o.tick)) continue;
    box.dataset.on = "1";
    const q = search(labelOf(box.parentElement)), chips = el("div", "pk-chips"), foot = el("p", "pk-foot muted-line"), none = el("p", "pk-empty", "No name matches.");
    const clear = el("button", "btn", "Clear the picks");
    clear.type = "button";
    foot.setAttribute("role", "status");
    const bar = el("div", "pk-bar"); bar.append(foot, clear);
    box.classList.add("pk-long");
    box.before(chips, q);
    box.append(none);
    box.after(bar);
    const draw = () => {
      const ws = words(q);
      let shown = 0;
      for (const o of opts) { o.row.hidden = !hit(o.text.toLowerCase(), ws); if (!o.row.hidden) shown++; }
      none.hidden = shown > 0;
      const picked = opts.filter((o) => o.tick.checked);
      chips.replaceChildren(...picked.map((o) => {
        const chip = el("span", "chip s-info pk-chip"), x = el("button", "pk-x", "\u00d7");
        x.type = "button"; x.setAttribute("aria-label", "Remove " + o.text);
        x.addEventListener("click", () => { o.tick.checked = false; draw(); q.focus(); });
        chip.append(el("span", "", o.text), x);
        return chip;
      }));
      if (!picked.length) chips.append(el("span", "muted-line", "Nothing picked yet."));
      foot.textContent = (ws.length ? shown + " of " + opts.length + " match" : opts.length + " in the list") + ", " + picked.length + " picked";
      clear.hidden = !picked.length;
    };
    q.addEventListener("input", () => { box.scrollTop = 0; draw(); });
    q.addEventListener("keydown", (ev) => { if (ev.key === "Enter") ev.preventDefault(); });          // never launches the job
    box.addEventListener("change", draw);
    clear.addEventListener("click", () => { for (const o of opts) o.tick.checked = false; draw(); q.focus(); });
    draw();
  }
  for (const sel of document.querySelectorAll("#run .field > select:not([multiple])")) {
    const opts = Array.from(sel.options);
    if (sel.dataset.on || opts.filter((o) => o.value).length <= LONG_LIST) continue;
    sel.dataset.on = "1";
    const q = search(labelOf(sel.parentElement)), foot = el("p", "pk-foot muted-line");
    foot.setAttribute("role", "status");
    sel.before(q);
    sel.after(foot);
    const draw = () => {
      const ws = words(q);
      let shown = 0;
      for (const o of opts) {
        const yes = !!o.value && hit(o.textContent.toLowerCase(), ws);
        o.hidden = ws.length > 0 && !yes && !o.selected;          // what is picked stays in sight
        if (yes) shown++;
      }
      sel.size = ws.length ? Math.max(2, Math.min(8, shown + 1)) : 0;          // while searching the matches lie open below the box
      foot.textContent = ws.length ? (shown ? shown + " match - pick one" : "No name matches.") : "";
      foot.hidden = !ws.length;
    };
    q.addEventListener("input", draw);
    q.addEventListener("keydown", (ev) => { if (ev.key === "Enter") ev.preventDefault(); });
    const close = () => { q.value = ""; draw(); };
    let keys = false;          // arrow keys change the pick at every step: the matches stay open until Enter, Esc or leaving
    sel.addEventListener("pointerdown", () => { keys = false; });
    sel.addEventListener("keydown", (ev) => {
      keys = ev.key !== "Enter" && ev.key !== "Escape";
      if (!keys && q.value) { ev.preventDefault(); close(); }
    });
    sel.addEventListener("change", () => { if (keys) draw(); else close(); });
    sel.addEventListener("blur", (ev) => { keys = false; if (sel.value && ev.relatedTarget !== q) close(); });
    draw();
  }
}

// the finding list: "Skip this host" unticks the host's findings, and ticking one unticks Skip
function pickList() {
  for (const box of document.querySelectorAll(".group input[type=checkbox]")) {
    box.addEventListener("change", () => {
      const grp = box.closest(".group");
      const same = Array.from(grp.querySelectorAll("input[type=checkbox]"));
      if (!box.checked) return;
      for (const o of same) if (o !== box && ((box.value === "skip") || (o.value === "skip"))) o.checked = false;
    });
  }
}

// ---- several findings picked: Run starts each as its own job, one after the other (the same call as one Run)
function manyPage() {
  const t = $("many"), go = $("go-many");
  if (!t || !go) return;
  go.addEventListener("click", async () => {
    go.disabled = true;
    let ok = 0, bad = 0;
    for (const tr of t.querySelectorAll("tbody tr")) {
      const cell = tr.querySelector("[data-cell=state]");
      if (tr.dataset.bad) { bad++; continue; }
      cell.replaceChildren(chip("running", "Starting"));
      const vars = {report_job: tr.dataset.job, finding_id: tr.dataset.fid};
      vars[t.dataset.hv] = tr.dataset.host;
      try {
        const r = await confirmedPost("api/actions/" + encodeURIComponent(t.dataset.action), {vars});
        rememberRunning(r.job_id);
        const a = el("a", "", "job " + r.job_id);
        a.href = r.url;
        cell.replaceChildren(mark("ok", "s-ok", "Started"), document.createTextNode(" "), a);
        if (r.warning) cell.append(el("div", "sub", r.warning));
        ok++;
      } catch (e) {
        cell.replaceChildren(mark("bad", "s-critical", "Not started"), el("div", "sub", e.message));
        bad++;
      }
    }
    $("state").textContent = ok + " started" + (bad ? ", " + bad + " not started" : "") + ".";
    if (bad) { $("state").className = "state bad"; }
  });
}

// ---- the Actions page: the status of the jobs you started, live (the same call the job page makes)
// ---- the Actions page (1.78.0): the tiles and the search filter the cards (links and a form without scripts); Run opens a dialog with the form
// (fetched from the server, which renders it); Details is a panel. Without scripts: the confirm page and the details page.
async function fetchFrag(url) {
  const r = await fetch(url, {credentials: "same-origin", headers: {"Accept": "text/html"}});
  if (!r.ok) throw new Error("HTTP " + r.status);
  const doc = new DOMParser().parseFromString(await r.text(), "text/html");
  const n = doc.querySelector(".dbody");
  if (!n) throw new Error("no content");
  return document.importNode(n, true);
}
function homeActions() {
  const grid = $("agrid"), q = $("aq"), tiles = $("ftiles");
  if (!grid || !q || !tiles) return;
  const cards = Array.from(grid.querySelectorAll("li[data-wf]")), groups = Array.from(grid.querySelectorAll(".grp")), params = new URLSearchParams(location.search);
  // 1.78.4: pinned actions on top (a star on each card) and groups that fold - both kept in this browser, both only with scripts
  const mem = (k) => { try { return JSON.parse(localStorage.getItem(k) || "[]"); } catch (e) { return []; } };
  const keep = (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* no memory: it works for this page */ } };
  let pins = mem("site-portal-pins"), folded = mem("site-portal-folded");
  const pinGroup = el("section", "grp pinned");
  pinGroup.hidden = true;
  const ph = el("h2"); ph.append(el("span", "chev", "\u25be"), document.createTextNode("Pinned "), el("span", "count", "0"));
  const pul = el("ul", "acts cols3");
  pinGroup.append(ph, pul);
  grid.prepend(pinGroup);
  groups.unshift(pinGroup);
  for (const li of cards) {
    li._home = li.parentNode;
    // Pinned cards from different areas share a group. Carry their tile tint with them.
    const tint = Array.from(li.closest(".grp").classList).find(c => c.startsWith("tint-"));
    if (tint) li.classList.add(tint);
  }
  const home = (li) => {                                                     // back to its area, in its place (by title)
    const ul = li._home;
    const next = Array.from(ul.children).find((x) => (x.dataset.title || "") > (li.dataset.title || ""));
    ul.insertBefore(li, next || null);
  };
  const destinations = groups.filter(g => g.dataset.grp);
  function move(li, key) {
    const group = destinations.find(g => g.dataset.grp === key);
    if (!group) return;
    li._home = key === "other" ? li._original : group.lastElementChild;
    for (const c of Array.from(li.classList)) if (c.startsWith("tint-")) li.classList.remove(c);
    li.classList.add(Array.from(group.classList).find(c => c.startsWith("tint-")));
    if (li.parentNode !== pul) home(li);
  }
  for (const li of cards) {
    if (!destinations.length) break;
    li._original = li._home;
    const dest = mem("site-portal-move-" + li.dataset.name);
    if (typeof dest === "string" && dest !== "other") move(li, dest);
  }
  function movePicker(li, details) {
    if (!li || !li._original || (!li.querySelector(".b-gfrom") && li._original === li._home)) return;
    const select = el("select"), label = el("label", "b-move", "Move to group ");
    for (const g of destinations) select.add(new Option(g.dataset.area, g.dataset.grp));
    select.value = li._home.closest(".grp").dataset.grp;
    select.addEventListener("change", () => {
      keep("site-portal-move-" + li.dataset.name, select.value);
      move(li, select.value);
      apply();
    });
    label.append(select);
    details.querySelector(".meta").after(label, el("p", "muted-line", "Groups never change who may see or run a job."));
  }
  const place = () => {
    for (const li of cards) {
      const on = pins.indexOf(li.dataset.name) >= 0;
      const star = li.querySelector(".pin");
      if (star) { star.setAttribute("aria-pressed", on ? "true" : "false"); star.title = on ? "Unpin" : "Pin on top"; star.classList.toggle("on", on); }
      if (on && li.parentNode !== pul) pul.append(li);
      if (!on && li.parentNode === pul) home(li);
    }
    Array.from(pul.children).sort((a, b) => (a.dataset.title || "") < (b.dataset.title || "") ? -1 : 1).forEach((x) => pul.append(x));
  };
  for (const li of cards) {
    const top = li.querySelector(".top");
    if (!top) continue;
    const b = el("button", "pin", "\u2605");
    b.type = "button";
    b.setAttribute("aria-label", "Pin " + (li.dataset.title || ""));
    b.addEventListener("click", () => {
      const n = li.dataset.name, i = pins.indexOf(n);
      if (i >= 0) pins.splice(i, 1); else pins.push(n);
      keep("site-portal-pins", pins);
      place(); apply();
    });
    top.append(b);
  }
  for (const g of groups) {                                                  // a heading that folds its cards
    const h = g.querySelector("h2");
    if (!h) continue;
    const area = g.dataset.area || "Pinned";
    if (!h.querySelector(".chev")) h.prepend(el("span", "chev", "\u25be"));
    h.tabIndex = 0; h.setAttribute("role", "button");
    const fold = (on) => { g.classList.toggle("folded", on); h.setAttribute("aria-expanded", on ? "false" : "true"); const c = h.querySelector(".chev"); if (c) c.textContent = on ? "\u25b8" : "\u25be"; };
    fold(folded.indexOf(area) >= 0);
    const flip = () => {
      const on = !g.classList.contains("folded");
      fold(on);
      folded = folded.filter((x) => x !== area);
      if (on) folded.push(area);
      keep("site-portal-folded", folded);
    };
    h.addEventListener("click", flip);
    h.addEventListener("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); flip(); } });
  }
  let show = params.get("show") || "";
  q.value = params.get("q") || q.value;
  const apply = () => {
    const t = q.value.trim().toLowerCase();
    let n = 0;
    for (const li of cards) {
      const d = li.dataset;
      const ok = (!show || (show === "job" && d.wf === "0") || (show === "workflow" && d.wf === "1") || (show === "failed" && d.failed === "1")) && (!t || (d.q || "").indexOf(t) >= 0);
      li.hidden = !ok;
      if (ok) n++;
    }
    for (const g of groups) {                                                 // a group with nothing to show hides; its count follows
      const k = g.querySelectorAll("li[data-wf]:not([hidden])").length;
      g.hidden = k === 0;
      for (const list of g.querySelectorAll("ul.acts")) {
        list.hidden = !list.querySelector("li[data-wf]:not([hidden])");
        const h = list.previousElementSibling;
        if (h?.classList.contains("b-sub")) h.hidden = list.hidden;
      }
      const c = g.querySelector("h2 .count");
      if (c) c.textContent = String(k);
    }
    for (const g of groups) g.classList.toggle("peek", !!t || !!show);          // a search or a filter shows what matches, folded or not
    $("acount").textContent = n + " of " + cards.length;
    for (const a of tiles.children) a.setAttribute("aria-current", a.dataset.show === show ? "true" : "false");
  };
  tiles.addEventListener("click", (ev) => { const a = ev.target.closest && ev.target.closest("a[data-show]"); if (!a) return; ev.preventDefault(); show = a.dataset.show; apply(); });
  q.addEventListener("input", apply);
  q.form.addEventListener("submit", (ev) => { ev.preventDefault(); apply(); });
  document.addEventListener("keydown", (ev) => {
    const tag = (document.activeElement && document.activeElement.tagName) || "";
    if (ev.key === "/" && !ev.ctrlKey && !ev.metaKey && !ev.altKey && !/^(INPUT|TEXTAREA|SELECT)$/.test(tag)) { ev.preventDefault(); q.focus(); q.select(); }
  });
  place();
  apply();
  const dlg = $("dlg"), drawer = $("drawer");
  if (!dlg || !dlg.showModal) return apply;                               // an old browser: the links go to the pages
  const open = async (box, url, after) => {
    try {
      const n = await fetchFrag(url);
      box.replaceChildren(n);
      if (after) after(n);
      if (!box.open) box.showModal();
    } catch (e) { return false; }
    return true;
  };
  document.addEventListener("click", async (ev) => {
    const t = ev.target;
    if (t === dlg || t === drawer) { t.close(); return; }                 // a click on the dark around it
    const c = t.closest && t.closest("[data-close]");
    if (c) { const box = c.closest("dialog"); if (box) { ev.preventDefault(); box.close(); } return; }
    const run = t.closest && t.closest("a[data-run]");
    if (run && !run.hasAttribute("data-pick")) {
      ev.preventDefault();
      if (drawer.open) drawer.close();
      const ok = await open(dlg, run.getAttribute("href") + (run.getAttribute("href").indexOf("?") < 0 ? "?embed=1" : "&embed=1"), (n) => { const f = n.querySelector("#run"); if (f) { initRun(f); hostPickers(); longLists(); } });
      if (!ok) location.assign(run.getAttribute("href"));
      return;
    }
    const d = t.closest && t.closest("a[data-details]");
    if (d) {
      ev.preventDefault();
      const ok = await open(drawer, d.getAttribute("href") + "?embed=1", n => movePicker(d.closest("li"), n));
      if (!ok) location.assign(d.getAttribute("href"));
    }
  });
  return apply;
}

function homePage() {
  homeLive(homeActions() || (() => {}));
  const r = $("refresh");
  if (r && r.form) r.form.addEventListener("submit", () => {
    for (const c of Array.from(document.querySelectorAll("#agrid li:not([hidden]) > .tcard")).slice(0, 6)) skeleton(c, ["h", "s", "", "", "b"]);
  });
}

// ---- 1.79.5: a card's "Last run" while that run is not over: the page asks for itself again every 15 s (the service keeps AAP's answer a minute)
// and puts each card's new Last run in place - the running mark goes when the run ends. Nothing is asked while the page is hidden or nothing runs.
function homeLive(apply) {
  const grid = $("agrid");
  if (!grid || !window.DOMParser) return;
  let timer = 0, wait = 15000, busy = false;
  function shareLastRun(run) {
    if (!run.dataset.st) return;
    const card = run.closest(".tcard");
    run.append(window.SAPortalCopy.summaryButton("Actions", card.querySelector("h3").textContent,
      [run.textContent.trim()], card.querySelector("[data-details]").href));
  }
  grid.querySelectorAll(".meta.lastrun").forEach(shareLastRun);
  const live = () => Array.from(grid.querySelectorAll(".meta.lastrun")).some((m) => LIVE.indexOf(m.dataset.st) >= 0);
  async function tick() {
    clearTimeout(timer);
    if (busy || !live() || document.hidden) return;
    busy = true;
    try {
      const url = document.body.dataset.start === "1" ? BASE + "actions" : BASE;
      const r = await fetch(url, {credentials: "same-origin", headers: {"Accept": "text/html"}});
      if (!r.ok) throw new Error("HTTP " + r.status);
      const doc = new DOMParser().parseFromString(await r.text(), "text/html");
      for (const li of grid.querySelectorAll("li[data-name]")) {
        const old = li.querySelector(".meta.lastrun");
        if (!old) continue;
        const card = doc.querySelector('li[data-name="' + CSS.escape(li.dataset.name) + '"]');
        const fresh = card && card.querySelector(".meta.lastrun");
        if (fresh) {
          const run = document.importNode(fresh, true);
          old.replaceWith(run);
          shareLastRun(run);
        }
        else if (LIVE.indexOf(old.dataset.st) >= 0) {
          // 1.79.6 (Codex): the action is gone from the page or off now - its old run is not shown as running any more; a reload shows it as it is
          const m = el("div", "meta lastrun", "Last run: reload the page to see it");
          m.dataset.st = "";
          old.replaceWith(m);
        }
        if (card) li.dataset.failed = card.dataset.failed || "0";               // the "Last run failed" tile and filter follow
      }
      const nt = doc.querySelector('#ftiles a[data-show="failed"] .v'), ot = document.querySelector('#ftiles a[data-show="failed"] .v');
      if (nt && ot) ot.textContent = nt.textContent;
      apply();
      wait = 15000;
    } catch (e) { wait = Math.min(wait * 2, 120000); }
    busy = false;
    if (live()) timer = setTimeout(tick, wait);
  }
  document.addEventListener("visibilitychange", () => { if (!document.hidden) tick(); });
  timer = setTimeout(tick, wait);
}

// 1.79.5: a job started from this browser is known as running at once - its toast comes even when it ends before the next look (liveBadges)
function rememberRunning(id) {
  if (id === undefined || id === null) return;
  try {
    const seen = JSON.parse(localStorage.getItem("site-portal-jobs") || "{}");
    seen[id] = "running";
    localStorage.setItem("site-portal-jobs", JSON.stringify(seen));
  } catch (e) { /* no memory in this browser: the toast needs a look while it runs */ }
}

// Keep a draft per VM while the shortlist is open. Only a measured, complete destination can be saved.
function placementEditor(card, approval, viewer, save, undo) {
  const plan = approval.deploy_plan, shortlist = approval.deploy_shortlist;
  const panel = el("section", "placement-editor");
  const names = plan.vms.filter(vm => Object.hasOwn(shortlist.vms, vm.name));
  const choices = new Map(), tables = new Map();
  for (const group of card.querySelectorAll("[data-vm]")) tables.set(group.dataset.vm, group);
  const fields = ["vcenter", "cluster", "datastore", "folder"];
  const location = c => c.vcenter + ", datacenter " + c.datacenter;
  const dcKey = c => c.vcenter + "|" + c.datacenter;
  const stores = (lists, c) => c ? lists.datastores[dcKey(c) + "|" + c.name] || [] : [];
  const folders = (lists, c) => c ? lists.folders[dcKey(c)] || [] : [];
  const number = n => n == null ? "unknown" : String(Math.round(n * 10) / 10);
  const clusterFit = c => number(c.pct_after) + " % memory with this VM and " + number(c.down) +
    (c.down === 1 ? " host" : " hosts") + " down (target " + number(c.target) + " %)";
  const storeFit = d => number(d.pct_after) + " % used with the VM at full size (at most " + number(d.max) + " %)";
  const button = (label, cls) => {
    const b = el("button", cls, label);
    b.type = "button";
    return b;
  };
  const originals = new Map(names.map(vm => [vm.name, Object.fromEntries(vm.rows.map(r => [r.key, r.value]))]));
  let name = names[0].name;
  const clusterBox = el("fieldset"), storeBox = el("fieldset");
  const folderLabel = el("label", "placement-folder", "Folder"), folder = el("select");
  const note = el("pre"), saveButton = button("Save the new placement", "pri"), back = button("Undo");
  const message = el("p", "state");
  message.setAttribute("role", "status");
  const preview = el("div", "placement-note"), actions = el("div", "dbtns");
  panel.append(el("h3", "", "Change placement"));
  if (names.length > 1) {
    const label = el("label", "placement-folder", "VM"), select = el("select");
    for (const vm of names) select.append(el("option", "", vm.name));
    select.onchange = () => {
      if (choices.get(name)?.edited) {
        select.value = name;
        message.textContent = "Save one VM at a time.";
        return;
      }
      name = select.value;
      showVM();
    };
    label.append(select);
    panel.append(label);
  } else panel.append(el("b", "mono", name));
  const columns = el("div", "placement-lists");
  columns.append(clusterBox, storeBox);
  folderLabel.append(folder);
  preview.append(el("h4", "", "Work note preview for " + plan.ticket), note);
  actions.append(saveButton, back, message);
  panel.append(columns, folderLabel, preview, actions);

  function clearMarks() {
    for (const tr of card.querySelectorAll("tr.placement-draft")) {
      tr.classList.remove("placement-draft");
      for (const mark of tr.querySelectorAll(".draft")) mark.remove();
    }
  }
  let requested = [];
  function refreshDraft() {
    clearMarks();
    for (const chip of panel.querySelectorAll(".placement-pick")) chip.remove();
    const notes = [];
    requested = [];
    let valid = true;
    for (const [vm, pick] of choices) {
      if (vm !== name || !pick.cluster) continue;
      const c = pick.cluster, d = pick.store;
      const values = {vcenter: location(c), cluster: c.name, datastore: d?.name || "", folder: pick.folder};
      const old = originals.get(vm);
      const moved = old.vcenter !== values.vcenter;
      const changed = fields.filter(k => moved || old[k] !== values[k]);
      requested.push({vm_name: vm, vcenter: c.vcenter, cluster: c.name, datastore: values.datastore, folder: values.folder});
      valid = valid && Boolean(c.fits && d?.fits && pick.folder);
      for (const tr of tables.get(vm).querySelectorAll("[data-field]")) {
        const key = tr.dataset.field;
        if (!changed.includes(key)) continue;
        tr.classList.add("placement-draft");
        tr.cells[1].append(el("b", "draft", values[key] || "Choose a " + key), el("div", "sub draft", "Was " + old[key]));
        tr.cells[2].append(el("span", "chip s-plan draft", "Changed by you"));
      }
      if (vm === name) {
        for (const key of ["cluster", "datastore", "folder"]) {
          const selected = key === "folder" ? folderLabel : panel.querySelector('input[name="placement-' + key + '"]:checked')?.parentElement;
          if (changed.includes(key) && values[key] && selected) selected.append(el("span", "chip s-plan placement-pick", "Changed by you"));
        }
      }
      const reasons = {
        vcenter: "was " + (old.vcenter || "").split(", datacenter ")[0],
        cluster: number(c.pct_after) + "% memory used with this VM and " + c.down + (c.down === 1 ? " host" : " hosts") + " down (target " + c.target + "%)",
        datastore: d ? number(d.pct_after) + "% used with this VM at full size (at most " + d.max + "%)" : "not selected",
        folder: "vm_deploy_folders"
      };
      const labels = {vcenter: "vCenter", cluster: "Cluster", datastore: "Datastore", folder: "Folder"};
      const lines = fields.map(k => "- " + labels[k] + ": " + (values[k] || "not selected") + "   (changed by the approver: " + reasons[k] + ")");
      notes.push("[AAP] Placement changed - VM " + vm + " (AAP job pending, asked by " + viewer +
        ", for AAP job " + shortlist.job + ", ticket text " + plan.digest + "):\nIt would go to:\n" + lines.join("\n"));
    }
    message.textContent = "";
    preview.hidden = !notes.length;
    note.textContent = notes.join("\n\n");
    saveButton.disabled = !valid || !notes.length;
  }
  function option(box, group, choice, checked, detail, context, reason, select) {
    const label = el("label", "placement-option" + (reason ? " off" : ""));
    const radio = el("input"), title = el("span", "mono", choice.name);
    radio.type = "radio";
    radio.name = group;
    radio.checked = checked && !reason;
    radio.disabled = Boolean(reason);
    radio.onchange = select;
    if (context) title.append(el("small", "", context));
    label.append(radio, title);
    const fit = el("span", "placement-fit");
    if (choice.pct_after != null) {
      const bar = el("meter");
      bar.max = 100;
      bar.high = choice.target ?? choice.max ?? 100;
      bar.optimum = 0;
      bar.value = choice.pct_after;
      bar.setAttribute("aria-hidden", "true");
      fit.append(bar);
    }
    fit.append(el("span", "", detail));
    label.append(fit);
    if (reason) label.append(el("small", "placement-reason", reason));
    box.append(label);
  }
  function showStorage() {
    const pick = choices.get(name), c = pick.cluster, lists = shortlist.vms[name];
    storeBox.replaceChildren(el("legend", "", "Datastore"));
    for (const d of stores(lists, c)) {
      option(storeBox, "placement-datastore", d, pick.store === d, number(d.free_gb) + " GB free · " + storeFit(d),
        "", d.fits ? "" : d.why || "Does not fit", () => { pick.store = d; pick.edited = true; refreshDraft(); });
    }
    if (!stores(lists, c).length) storeBox.append(el("p", "sub", c ? "No datastores in this shortlist." : "Choose a fitting cluster."));
    folder.replaceChildren();
    if (!pick.folder && folders(lists, c).length) {
      const prompt = el("option", "", "Choose a folder");
      prompt.value = "";
      prompt.disabled = true;
      folder.append(prompt);
    }
    for (const f of folders(lists, c)) folder.append(el("option", "", f));
    folder.value = pick.folder;
    folder.disabled = !folder.options.length;
    folder.onchange = () => { pick.folder = folder.value; pick.edited = true; refreshDraft(); };
    refreshDraft();
  }
  function chooseCluster(c, initial) {
    const lists = shortlist.vms[name], old = originals.get(name);
    const fitting = stores(lists, c).filter(d => d.fits).sort((a, b) => a.pct_after - b.pct_after);
    const paths = folders(lists, c);
    const store = initial ? fitting.find(d => d.name === old.datastore) : fitting[0];
    choices.set(name, {cluster: c, store, folder: paths.includes(old.folder) ? old.folder : initial ? "" : paths[0] || "", edited: !initial});
  }
  function showVM() {
    const lists = shortlist.vms[name], old = originals.get(name);
    const ambiguous = c => lists.clusters.some(o => o !== c && o.vcenter === c.vcenter && o.name === c.name);
    if (!choices.has(name)) chooseCluster(lists.clusters.find(c => c.fits && !ambiguous(c) && location(c) === old.vcenter && c.name === old.cluster), true);
    clusterBox.replaceChildren(el("legend", "", "Cluster"));
    for (const [group, heading] of [["plan", "In the plan's vCenter"], ["outside", "Outside the plan's vCenter"]]) {
      const rows = lists.clusters.filter(c => c.group === group);
      if (rows.length) clusterBox.append(el("h4", "", heading));
      for (const c of rows) {
        const reason = !c.fits ? c.why || "Does not fit" : ambiguous(c) ? "This cluster name is ambiguous in its vCenter." : "";
        option(clusterBox, "placement-cluster", c, choices.get(name).cluster === c, clusterFit(c), c.vcenter + " · " + c.datacenter,
          reason, () => { chooseCluster(c, false); showStorage(); });
      }
    }
    showStorage();
  }
  back.onclick = () => { clearMarks(); panel.remove(); undo(); };
  saveButton.onclick = async () => {
    const controls = panel.querySelectorAll("button:enabled, input:enabled, select:enabled");
    controls.forEach(b => { b.disabled = true; });
    try {
      const result = await confirmedPost("api/approvals/" + approval.id + "/placement", {vms: requested});
      clearMarks();
      panel.remove();
      save(result.job);
    } catch (e) {
      message.textContent = e.message;
      controls.forEach(b => { b.disabled = false; });
    }
  };
  showVM();
  return panel;
}

function diskDialog(aid, choices, done) {
  const dialog = el("dialog", "dlg disk-only");
  dialog.setAttribute("aria-label", "Approve only some");
  const hint = el("p", "state"), cancel = el("button", "", "Back"), send = el("button", "deny", "Deny and plan again");
  hint.setAttribute("aria-live", "polite");
  dialog.append(el("h2", "", "Approve only some"),
    el("p", "", "This plan will be denied, and a new plan with only the ticked kinds will come back here for approval."));
  const ticks = choices.map(c => {
    const label = el("label"), tick = el("input");
    tick.type = "checkbox";
    tick.value = c.kind;
    label.append(tick, el("span", "", c.label), el("b", "", c.size));
    dialog.append(label);
    return tick;
  });
  const selected = () => ticks.filter(t => t.checked).map(t => t.value);
  const update = () => {
    const n = selected().length;
    send.disabled = !n || n === ticks.length;
    hint.textContent = n === ticks.length ? "For all kinds, use Approve." : !n ? "Tick at least one kind." : "";
  };
  dialog.addEventListener("change", update);
  update();
  cancel.onclick = () => dialog.close();
  dialog.oncancel = e => { if (cancel.disabled) e.preventDefault(); };
  dialog.onclose = () => { dialog.remove(); done(); };
  send.onclick = async () => {
    const kinds = selected();
    send.disabled = cancel.disabled = true;
    ticks.forEach(t => { t.disabled = true; });
    hint.textContent = "Asking AAP for a new plan…";
    try {
      const result = await post("api/approvals/replan", {approval: aid, kinds}, AbortSignal.timeout(60000));
      if (!Number.isSafeInteger(result?.job_id) || result.job_id <= 0) throw new Error();
      location.assign(BASE + "jobs/" + result.job_id);
    } catch (e) {
      hint.className = "state bad";
      hint.textContent = e.body?.error || "SA-DISK-09: Could not confirm the approval in AAP - refresh Approvals.";
      cancel.disabled = false;
      cancel.textContent = "Close";
      cancel.focus();
    }
  };
  dialog.append(hint, cancel, send);
  document.body.append(dialog);
  dialog.showModal();
}

// ---- 1.92.0: Approve / Deny with one more question, in place (Sure? Yes, approve / Back) - the Approvals page's rows and the job page's box alike.
// row: where the buttons are drawn; after(d): what follows a decision AAP took (the list read again, the job's pane asked again).
function decider(row, aid, after) {
  const msg = el("span", "state");
  msg.setAttribute("aria-live", "polite");
  const box = row.closest(".decide");
  const keep = row.querySelector(".log"), rep = row.querySelector("a.btn");
  const approveButton = row.querySelector('[data-d="approve"]');
  const approveLabel = approveButton ? approveButton.textContent : row.dataset.approveLabel || "Approve";
  const change = row.querySelector("[data-change-placement]");
  const some = row.querySelector("[data-disk-choices]");
  if (some) some.onclick = () => {
    hold(true);
    diskDialog(aid, JSON.parse(some.dataset.diskChoices), () => { hold(false); after(null); });
  };
  let pendingJob = Number(row.dataset.pendingJob);
  const hold = (on) => { if (box) { if (on) box.dataset.hold = "1"; else delete box.dataset.hold; } };
  const draw = () => {
    hold(false);
    row.replaceChildren();
    for (const [d, label] of [["approve", approveLabel], ["deny", "Deny"]]) {
      if ((pendingJob || row.dataset.approveBlocked) && d === "approve") continue;
      const b = el("button", d === "deny" ? "deny" : "pri", label);
      b.type = "button";
      b.dataset.d = d;
      b.addEventListener("click", () => confirmIt(d));
      row.append(b);
    }
    if (some) row.append(some);
    if (change && !pendingJob) row.append(change);
    if (rep) row.append(el("span", "sp"), rep);
    row.append(msg);
    if (keep) row.append(keep);
  };
  const confirmIt = (d) => {
    hold(true);                                                   // the job page's pane is not swapped under a question
    row.replaceChildren();
    const yes = el("button", d === "deny" ? "deny" : "pri", d === "approve" ? "Yes, approve" : "Yes, deny");
    const back = el("button", "", "Back");
    yes.type = back.type = "button";
    row.append(el("span", "chip s-warning", "Sure?"), yes, back, msg);
    if (keep) row.append(keep);
    back.addEventListener("click", draw);
    yes.focus();
    yes.addEventListener("click", async () => {
      for (const x of row.querySelectorAll("button")) x.disabled = true;
      msg.className = "state";
      msg.textContent = (d === "approve" ? "Approving" : "Denying") + "…";
      try {
        await post("api/approvals/" + aid + "/" + d, d === "approve" ? {plan: row.dataset.savedJob || ""} : {});
        msg.textContent = (d === "approve" ? "Approved" : "Denied") + ". The workflow goes on in AAP.";
        row.replaceChildren(msg);                                 // the question is answered: no Sure? left to hold the list (1.92.0 review)
        hold(false);
        setTimeout(() => after(d), 1500);
      } catch (e) {
        // 1.110.0 (1.92.0 review): never a Sure? left behind - it would hold the list's 15 s read and the job page's pane.
        // Decided already, timed out or not allowed (404, 403): the message alone, then the list or the pane is read again;
        // anything else (AAP did not take it): Approve / Deny again, with the message, to try once more.
        if (e.status === 404 || e.status === 403 || e.status === 409) {
          row.replaceChildren(msg);
          hold(false);
          setTimeout(() => after(null), 3000);
        } else {
          draw();
        }
        msg.textContent = e.message;
        msg.className = "state bad";
      }
    });
  };
  function follow(job) {
    pendingJob = job;
    row.dataset.pendingJob = String(job);
    draw();
    msg.textContent = "Checking placement in AAP job " + job + ".";
    hold(true);
    async function poll() {
      if (!row.isConnected) return;
      try {
        const result = await call("api/placement/" + job);
        if (result.done) {
          msg.textContent = result.ok ? "Placement saved. Updating the plan…" : result.error + (result.launch_note === "not written" ? " Nothing was changed." : "");
          hold(false);
          after(null);
          return;
        }
      } catch (e) {
        msg.textContent = e.message;
        if (e.status === 403 || e.status === 404) { hold(false); after(null); return; }
      }
      setTimeout(poll, 3000);
    }
    setTimeout(poll, 3000);
  }
  if (change) change.onclick = async () => {
    hold(true);
    row.replaceChildren(msg);
    msg.textContent = "Loading the placement shortlist…";
    try {
      const listing = await call("api/approvals");
      const approval = listing.approvals.find(a => a.id === aid);
      if (!approval?.may_decide || !approval.deploy_shortlist) { hold(false); after(null); return; }
      if (approval.deploy_plan.placement?.done === false) { follow(approval.deploy_plan.placement.job); return; }
      msg.textContent = "";
      const editor = placementEditor(box, approval, row.dataset.viewer, follow, () => { draw(); change.focus(); });
      row.before(editor);
      editor.querySelector("select:enabled, input:enabled, button:enabled")?.focus();
    } catch (e) {
      draw();
      msg.textContent = e.message;
    }
  };
  if (pendingJob && box) follow(pendingJob);
  else draw();
}

// 1.92.0: "What it will change" - closed, one line of count chips; open, each host's items with their level (as the job page draws it: plan_html)
const LEVEL = {critical: ["bad", "s-critical", "Critical"], warning: ["wait", "s-warning", "Warning"], low: ["skip", "s-low", "Low"], info: ["skip", "s-info", "Info"]};
function chev() {
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("class", "ic chev"); s.setAttribute("viewBox", "0 0 16 16"); s.setAttribute("aria-hidden", "true");
  const p = document.createElementNS("http://www.w3.org/2000/svg", "path");
  p.setAttribute("d", "M6 4l4 4-4 4"); p.setAttribute("fill", "none"); p.setAttribute("stroke", "currentColor"); p.setAttribute("stroke-width", "1.8");
  p.setAttribute("stroke-linecap", "round"); p.setAttribute("stroke-linejoin", "round");
  s.append(p);
  return s;
}
function planEl(plan) {
  if (!plan) return null;
  const c = plan.counts || {};
  const d = el("details", "wic"), sm = el("summary"), cnt = el("span", "cnt");
  const words = [[c.changes + " change" + (c.changes === 1 ? "" : "s"), ""], [c.hosts + " host" + (c.hosts === 1 ? "" : "s"), ""]];
  for (const k of ["critical", "warning"]) if (c[k]) words.push([c[k] + " " + k, k]);
  for (const [w, k] of words) {
    const ch = el("span", "chip " + (k ? LEVEL[k][1] : "n"));
    if (k) ch.append(icon(LEVEL[k][0]));
    ch.append(document.createTextNode(w));
    cnt.append(ch);
  }
  sm.append(chev(), el("span", "t", "What it will change"), cnt);
  const body = el("div", "wicp");
  if (plan.title) body.append(el("p", "pt", plan.title));
  for (const h of plan.hosts || []) {
    const g = el("div", "hg"), ul = el("ul");
    g.append(el("div", "hn", h.host));
    for (const it of h.items || []) {
      const lv = LEVEL[it.level] || LEVEL.info, li = el("li"), ch = el("span", "chip " + lv[1]);
      ch.append(icon(lv[0]), document.createTextNode(lv[2]));
      li.append(ch, el("span", "", it.what));
      ul.append(li);
    }
    g.append(ul);
    if (h.more) g.append(el("p", "more", "and " + h.more + " more"));
    body.append(g);
  }
  if (plan.left_out) body.append(el("p", "more", "and " + plan.left_out + " more in the report (the check lists " + plan.shown + " here)"));
  d.append(sm, body);
  return d;
}
function deployPlanEl(plan) {
  const sources = {ticket: ["s-ok", "From the ticket", "ok"], default: ["s-info", "Default", "skip"],
                   job: ["s-low", "Chosen by the job", "wait"], approver: ["s-plan", "Changed during approval", "ok"], stop: ["s-critical", "Stop", "bad"]};
  const c = plan.counts;
  const details = el("details", "wic"), summary = el("summary"), counts = el("span", "cnt");
  counts.append(el("span", "chip n", c.vms + (c.vms === 1 ? " VM" : " VMs")));
  for (const key of ["ticket", "default", "job"]) {
    const [cls, label] = sources[key];
    counts.append(el("span", "chip " + cls, c[key] + " " + label.toLowerCase()));
  }
  if (c.approver) counts.append(el("span", "chip s-plan", c.approver + " changed during approval"));
  if (c.warnings) counts.append(el("span", "chip s-warning", c.warnings + (c.warnings === 1 ? " warning" : " warnings")));
  summary.append(chev(), el("span", "t", "What will be built"), counts);
  const body = el("div", "wicp deploy-list");
  body.append(el("p", "pt", [plan.ticket, ...plan.tasks, plan.digest].filter(Boolean).join(" · ")));
  if (plan.approve_error) body.append(el("p", "placement-status", plan.approve_error));
  for (const vm of plan.vms) {
    const group = el("div", "hg"), list = el("ul");
    group.append(el("div", "hn", vm.name));
    for (const row of vm.rows) {
      const [cls, source, mark] = sources[row.kind];
      const chip = el("span", "chip " + cls, source);
      chip.prepend(icon(mark));
      const level = row.kind === "stop" ? "stop" : row.level;
      const item = el("li", level ? "deploy-" + level : "");
      const value = el("div");
      value.append(el("b", "", row.value), el("div", "sub", row.where));
      if (row.why && level) value.append(el("div", "deploy-why", (level === "warning" ? "Warning: " : "Stop: ") + row.why));
      if (row.kind === "approver" && row.why) value.append(el("div", "deploy-why", row.why));
      item.append(el("span", "deploy-label", row.label), value, chip);
      list.append(item);
    }
    group.append(list);
    body.append(group);
  }
  details.append(summary, body);
  return details;
}

// The server decides who may approve. Say where to check the list.
function whyEl(a) {
  const box = el("div", "dwhy"), t = el("span");
  if (a.why === "approvers") t.append(el("b", "", "You are not on the approvers list"), " - Admin > Access says who decides.");
  else if (a.why === "self") t.append(el("b", "", "You started this run"), " - someone else decides.");
  else if (a.why === "role") t.append(el("b", "", "The portal's account has no Approve role on this workflow"), document.createTextNode(" - give it Approve in AAP, or decide there."));
  else t.textContent = a.reason || "Decide it in AAP.";
  if (a.why === "approvers" && a.ad_status) t.append(" " + a.ad_status);
  box.append(icon("lock"), t);
  return box;
}
function reportEl(rep, cls) {
  if (!rep || !/^https?:\/\//.test(rep.url)) return null;
  const a = el("a", cls || "btn sm2", "Open the full report ");
  a.href = rep.url; a.target = "_blank"; a.rel = "noopener";
  a.append(icon("arrow"));
  return a;
}

// ---- approvals: every workflow approval waiting in AAP that the portal's account can see; Approve / Deny (with one more question, in place) for the approvers
function approvalsPage() {
  const box = $("approvals");
  if (!box) return;
  let approver = box.dataset.approver === "1";            // 1.122.2: as the service says on each read (AD groups read since the page opened)
  const open = new Set();                                        // the panels open across the 15 s reads
  async function load() {
    let r;
    try {
      r = await call("api/approvals");
    } catch (e) {
      $("a-status").textContent = e.message;
      $("a-status").className = "status bad";
      return;
    }
    if (box.querySelector(".decs .chip.s-warning") || document.querySelector("dialog.disk-only[open]")) return;      // someone is answering Sure?: the list is read again after
    const list = r.approvals || [];
    if (typeof r.approver === "boolean") approver = r.approver;
    const mineN = list.filter((a) => a.may_decide).length;
    $("a-status").textContent = list.length ? list.length + " waiting" + (approver ? ", " + mineN + " for you to decide here." : ".") : "Nothing is waiting for a decision.";
    $("a-status").className = "status";
    box.replaceChildren();
    if (!list.length) return;
    const tb = el("tbody");
    for (const a of list) {
      const tr = el("tr", a.may_decide ? "hot-warning" : "locked");
      if (a.may_decide || (a.self && !a.unknown_starter)) tr.dataset.askKey = "approval:" + a.id;
      const wf = el("a", "", a.workflow + " (job " + a.workflow_job + ")");
      wf.href = BASE + "jobs/" + a.workflow_job;
      const vals = Object.entries(a.values || {}).map(([k, x]) => k + ": " + (String(x).length > 200 ? String(x).slice(0, 200) + "…" : x)).join("; ");
      const what = el("td");
      what.append(el("b", "", a.title), el("div", "sub", a.name), groupTag(a.grp || a.group));
      if (a.description) what.append(el("div", "sub", a.description));
      what.append(window.SAPortalCopy.summaryButton("Approvals", a.title, [a.workflow + " (job " + a.workflow_job + ")",
        "Requested by " + (a.requested_by || a.launched_in || "unknown"), "Waiting since " + when(a.created_text)], wf.href));
      const who = el("td", "nw");
      who.append(el("div", "mono", a.requested_by || a.launched_in || "not through the portal"), el("div", "sub", a.requested_by ? (a.launched_in || "") : ""));
      const run = el("td");
      run.append(wf, el("div", "sub", vals));
      const apw = el("div", "apw"), plan = a.deploy_plan ? deployPlanEl(a.deploy_plan) : planEl(a.plan), rep = reportEl(a.report);
      let wrow = null;
      if (plan) {
        apw.append(plan);
        // wide: the open panel is a row of its own under the approval (the whole width); narrow (cards): in place
        plan.addEventListener("toggle", () => {
          if (plan.open) {
            open.add(a.id);
            wrow = el("tr", "wicrow" + (a.may_decide ? " hot-warning" : ""));
            const td = el("td");
            td.colSpan = 5;
            td.append(plan.querySelector(".wicp").cloneNode(true));
            wrow.append(td);
            tr.after(wrow);
          } else {
            open.delete(a.id);
            if (wrow) wrow.remove();
            wrow = null;
          }
        });
      }
      if (rep) { const d = el("div"); d.append(rep); apw.append(d); }
      if (!plan && !rep) apw.append(el("div", "sub", "The check left no summary and no report."));
      else if (!plan) apw.append(el("div", "sub", "The check left no summary: the report has the plan."));
      run.append(apw);
      const since = el("td", "mono nw");
      since.append(el("div", "", when(a.created_text)), el("div", "sub", a.time_left ? a.time_left + " left" : (a.timeout_text ? "Times out " + when(a.timeout_text) : "")));
      const act = el("td", "nw decs");
      if (a.may_decide) {
        const row = el("div", "row-btns");
        if (a.deploy_plan?.approve_error) row.dataset.approveBlocked = "1";
        row.dataset.savedJob = a.deploy_plan?.saved_job || "";
        if (a.deploy_plan?.saved_job) row.dataset.approveLabel = "Approve with the new placement";
        if (a.deploy_plan?.placement?.done === false) row.dataset.pendingJob = a.deploy_plan.placement.job;
        if (a.workflow === "Disk - clean up (approved)" && a.action === "disk_cleanup" && a.plan?.disk_choices?.length) {
          const some = el("button", "", "Approve only some...");
          some.type = "button";
          some.dataset.diskChoices = JSON.stringify(a.plan.disk_choices);
          row.append(some);
        }
        decider(row, a.id, () => load());
        act.append(row);
      } else {
        act.append(whyEl(a));
      }
      tr.append(what, who, run, since, act);
      tb.append(tr);
      if (plan && open.has(a.id)) plan.open = true;
    }
    const th = (t) => el("th", "", t);
    const head = el("thead");
    const hr = el("tr");
    hr.append(th("Waiting for"), th("Started by"), th("Run"), th("Waiting since"), th("Decision"));
    head.append(hr);
    const t = el("table");
    t.append(head, tb);
    const w = el("div", "tw");
    w.append(t);
    box.append(w);
  }
  load();
  setInterval(load, 15000);
}

// ---- 1.78.4: on every page - a count on Jobs (running) and Approvals (waiting for this person), and a toast when a job they started ends. One small call every 10 s while the page
// is open and in view; what was seen is kept in this browser (localStorage) so a toast comes once. Without scripts: nothing, the pages work as before.
function liveBadges() {
  const nav = document.querySelector(".nav");
  if (!nav || !window.fetch) return;
  const badge = (href) => {
    const a = nav.querySelector('a[href$="' + href + '"]');
    if (!a) return null;
    const b = el("span", "bdg");
    b.hidden = true;
    a.append(b);
    return b;
  };
  const bJobs = badge("jobs"), bAppr = badge("approvals");
  let box = null, fails = 0, timer = 0;
  const key = "site-portal-jobs";
  // 1.92.0: at most TOAST_SHOWN at a time (the rest wait, "+N more"), bottom right in a gutter the page leaves free while one
  // shows (html.toasting; bottom centre at 900 px and narrower); one that closes by itself waits while the pointer or the
  // keyboard is on it
  const queue = [];
  let more = null;
  const tidy = () => {
    if (queue.length && box && box.children.length - (more ? 1 : 0) < TOAST_SHOWN) put(queue.shift());
    if (queue.length) {
      if (!more) { more = el("div", "tmore"); box.append(more); }
      more.textContent = "+" + queue.length + " more";
    } else if (more) { more.remove(); more = null; }
    place();
  };
  const put = (t) => {
    box.insertBefore(t, more);
    if (t.classList.contains("timed")) {
      let left = TOAST_MS, at = Date.now(), timer = setTimeout(() => close(t), left);
      const hold = () => { clearTimeout(timer); left -= Date.now() - at; t.classList.add("held"); };
      const go = () => { if (t.contains(document.activeElement) || t.matches(":hover")) return; at = Date.now(); t.classList.remove("held"); timer = setTimeout(() => close(t), Math.max(left, 1500)); };
      t.addEventListener("mouseenter", hold); t.addEventListener("focusin", hold);
      t.addEventListener("mouseleave", go); t.addEventListener("focusout", () => setTimeout(go, 0));
    }
  };
  const close = (t) => { t.remove(); tidy(); };
  // where the stack goes, so it never covers the page's main column: 1500 px and wider, a gutter on the right (html.toasting);
  // the Jobs page's two columns, over the job list (bottom left); any other page, in the page under its heading; 900 px and
  // narrower, bottom centre
  const place = () => {
    if (!box) return;
    const w = window.innerWidth, two = !!document.querySelector(".two-pane") && w > 1000;
    const at = w <= 900 ? "tb" : w >= 1500 ? "tr" : two ? "tl" : "ti";
    box.className = "toasts " + at;
    const main = document.querySelector("main"), hero = main && main.querySelector(".hero");
    if (at === "ti" && main) { if (box.parentNode !== main) (hero ? hero.after(box) : main.prepend(box)); }
    else if (box.parentNode !== document.body) document.body.append(box);
    document.documentElement.classList.toggle("toasting", at === "tr" && !!box.querySelector(".toast"));
  };
  let rz = 0;
  window.addEventListener("resize", () => { clearTimeout(rz); rz = setTimeout(place, 150); });
  const toast = (title, text, bad, id, label, kind, href) => {
    if (!box) { box = el("div", "toasts"); box.setAttribute("role", "status"); box.setAttribute("aria-live", "polite"); document.body.append(box); }
    const t = el("div", "toast" + (bad ? " bad" : " timed") + (kind ? " " + kind : ""));
    const x = el("button", "tx", "×");
    x.type = "button"; x.setAttribute("aria-label", "Dismiss");
    x.addEventListener("click", () => close(t));
    const a = el("a", "", label || "Open job " + id);
    a.href = BASE + (href || "jobs/" + id);
    t.append(x, el("b", "", title), el("p", "", text), a);
    if (box.querySelectorAll(".toast").length < TOAST_SHOWN) put(t); else queue.push(t);
    tidy();
  };
  const show = (b, n) => {
    if (!b) return;
    const t = n > 99 ? "99+" : String(n || "");
    b.hidden = !(n > 0);
    if (b.textContent !== t) { b.textContent = t; if (!b.hidden) bump(b); }
  };
  async function tick() {
    clearTimeout(timer);
    if (document.visibilityState === "hidden") { timer = setTimeout(tick, 10000); return; }
    try {
      const r = await call("api/summary");
      fails = 0;
      show(bJobs, r.running);
      show(bAppr, r.approvals);
      if ($("tofix-n")) {
        const only = $("tofix-n").parentElement.dataset.only;
        $("tofix-n").textContent = r.tofix == null ? "" : " (" + (only ? r.tofix_by?.[only] || 0 : r.tofix) + ")";
      }
      if ($("b-recent")) window.SiteToFix?.recent(r);
      let seen = {};
      try { seen = JSON.parse(localStorage.getItem(key) || "{}"); } catch (e) { seen = {}; }
      const now = {};
      // 1.79.5: a job this browser started and the summary does not list yet stays known as running (at most 50 kept)
      for (const k of Object.keys(seen).filter((k) => seen[k] === "running").slice(-50)) now[k] = "running";
      for (const j of r.recent || []) {
        // a status the portal could not read keeps what was known; 1.79.6 (Codex): canceled is over (its group is other, as an unread one)
        const over = j.group === "succeeded" || j.group === "failed" || j.status === "canceled";
        now[j.id] = over ? (j.status === "canceled" ? "canceled" : j.group) : (j.group === "other" && seen[j.id]) ? seen[j.id] : j.group;
        if (seen[j.id] === "running" && over) {
          const ok = j.group === "succeeded";
          toast((ok ? "Succeeded - " : j.group === "failed" ? "Failed - " : "Ended - ") + j.title, "Job " + j.id + " is over.", !ok, j.id);
        }
      }
      try { localStorage.setItem(key, JSON.stringify(now)); } catch (e) { /* private window: no memory, toasts still work for this page */ }
      // 1.92.0: an approval new for this person to decide - one toast for each, once in this browser session; none for the one
      // whose job page is open (its box is there)
      let shown = [];
      try { shown = JSON.parse(sessionStorage.getItem("site-portal-approvals") || "[]"); } catch (e) { shown = []; }
      for (const w of (r.waiting || []).filter((w) => shown.indexOf(w.id) < 0)) {
        shown.push(w.id);
        if (document.querySelector('#jd[data-job="' + w.workflow_job + '"]') || document.body.dataset.page === "approvals") continue;
        toast("Approval waiting: " + w.title, "Job " + w.workflow_job + " waits for your decision" + (w.left ? " - " + w.left + " left." : "."), false, w.workflow_job,
              "Open it and decide", "appr", w.portal ? "" : "approvals");          // not started here: its job page is not the portal's
      }
      try { sessionStorage.setItem("site-portal-approvals", JSON.stringify(shown.slice(-200))); } catch (e) { /* no memory: each page shows them again */ }
      timer = setTimeout(tick, 10000);
    } catch (e) {
      fails += 1;
      timer = setTimeout(tick, fails > 3 ? 60000 : 10000);
    }
  }
  document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") tick(); });
  tick();
}

// ---- 1.78.4: keyboard on every page: g a / g j / g p go to Actions, Jobs, Approvals; ? lists them (/ searches, on the Actions page)
function keyboard() {
  let g = 0, dlg = null;
  const go = { a: document.body.dataset.start === "1" ? "actions" : "", j: "jobs", p: "approvals", r: "reports/" };
  const help = () => {
    if (dlg) { dlg.remove(); dlg = null; return; }
    dlg = el("div", "keys"); dlg.setAttribute("role", "dialog"); dlg.setAttribute("aria-label", "Keyboard shortcuts");
    const rows = [["/", "Search the actions"], ["g a", "Go to Actions"], ["g j", "Go to Jobs"], ["g p", "Go to Approvals"], ["?", "This list (Esc closes it)"]];
    dlg.append(el("h3", "", "Keyboard"));
    const dl = el("dl");
    for (const [k, t] of rows) { const d = el("dt"); for (const x of k.split(" ")) d.append(el("kbd", "", x), document.createTextNode(" ")); dl.append(d, el("dd", "", t)); }
    dlg.append(dl);
    document.body.append(dlg);
  };
  document.addEventListener("keydown", (ev) => {
    const tag = (document.activeElement && document.activeElement.tagName) || "";
    if (/^(INPUT|TEXTAREA|SELECT)$/.test(tag) || ev.ctrlKey || ev.metaKey || ev.altKey || (document.activeElement && document.activeElement.isContentEditable)) return;
    if (ev.key === "Escape" && dlg) { help(); return; }
    if (ev.key === "?") { ev.preventDefault(); help(); return; }
    if (g && go[ev.key] !== undefined) { ev.preventDefault(); g = 0; location.assign(BASE + go[ev.key]); return; }
    g = ev.key === "g" ? Date.now() : 0;
    if (g) setTimeout(() => { g = 0; }, 1200);
  });
}

// ---- 1.140.0: shared Copy helper (text / picture / both) and server-list formatters/cards for portal pages
// Pure DOM nodes and CSS classes only (strict CSP-safe).
(function () {
  if (window.SAPortalCopy) return;
  const SEV_RANK = { critical: 0, unknown: 1, warning: 2, low: 3, info: 4, ok: 5 };
  const SEV_LABEL = { critical: "Critical", unknown: "Not reached", warning: "Warning", low: "Low", info: "Info", ok: "OK" };
  const SEV_GLYPH = { critical: "\u2715", unknown: "?", warning: "\u25b3", low: "-", info: "i", ok: "\u2713" };
  const SEV_COL = { critical: "#f397a4", unknown: "#f397a4", warning: "#e8bb65", low: "#c9b3f5", info: "#85d8df", ok: "#72d4a2" };
  const SEV_INK = { critical: "#3a0a13", unknown: "#3a0a13", warning: "#2d1a00", low: "#210c36", info: "#062630", ok: "#07281b" };
  const STATE_GLYPH = { info: "\u25f7", good: "\u2713", warn: "T", bad: "!" };
  const STATE_CLS = ["done", "st-info", "st-good", "st-warn", "st-bad"];
  const WARN_CAP = 10, CRIT_PIC_MAX = 40, ONE_PIC_MAX = 14;

  function escHtml(t) {
    return String(t == null ? "" : t).replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
  }
  function safeUrl(u) { return /^https?:\/\//i.test(String(u || "")) ? String(u) : ""; }
  function oneLine(s) { return String(s == null ? "" : s).replace(/\s+/g, " ").trim(); }
  function normSev(raw) {
    const s = String(raw || "").toLowerCase().trim();
    if (s === "crit" || s === "critical" || s === "down" || s === "failed" || s === "fail" || s === "error" || s === "breached" || s === "expired") return "critical";
    if (s === "unknown" || s === "not reached" || s === "not checked" || s === "unreachable" || s === "stale" || s === "not read" || s === "missing" || s === "lastdown" || s === "unk") return "unknown";
    if (s === "warn" || s === "warning" || s === "degraded" || s === "at risk" || s === "lastwarn" || s === "expiring") return "warning";
    if (s === "low") return "low";
    if (s === "info" || s === "off") return "info";
    if (s === "ok" || s === "up" || s === "pass" || s === "passed" || s === "healthy" || s === "compliant" || s === "valid") return "ok";
    return "unknown";
  }
  function sortFindings(list) {
    return (list || []).map((f, i) => [f, i]).sort((a, b) => {
      const ra = SEV_RANK[normSev(a[0].sev)] !== undefined ? SEV_RANK[normSev(a[0].sev)] : 3;
      const rb = SEV_RANK[normSev(b[0].sev)] !== undefined ? SEV_RANK[normSev(b[0].sev)] : 3;
      return ra - rb || a[1] - b[1];
    }).map((p) => p[0]);
  }
  function linkHtml(u) {
    const s = String(u || ""), su = safeUrl(s);
    return su ? '<a href="' + escHtml(su) + '">' + escHtml(s) + "</a>" : escHtml(s);
  }
  function picFit(ctx, s, maxW) {
    s = String(s || "");
    if (!s || ctx.measureText(s).width <= maxW) return s;
    let lo = 0, hi = s.length;
    while (lo < hi) {
      const m = (lo + hi + 1) >> 1;
      if (ctx.measureText(s.slice(0, m) + "\u2026").width <= maxW) lo = m; else hi = m - 1;
    }
    return lo > 0 ? s.slice(0, lo) + "\u2026" : "\u2026";
  }
  function dataUrlToBlob(dataUrl) {
    if (!dataUrl || dataUrl.indexOf("data:image/png;base64,") !== 0) return null;
    try {
      const raw = atob(dataUrl.slice(22)), arr = new Uint8Array(raw.length);
      for (let i = 0; i < raw.length; i++) arr[i] = raw.charCodeAt(i);
      return new Blob([arr], { type: "image/png" });
    } catch (e) { return null; }
  }
  function blobToDataUrl(blob) {
    if (!blob) return Promise.resolve("");
    if (typeof FileReader === "function") {
      return new Promise((res) => {
        try {
          const fr = new FileReader();
          fr.onload = () => res(typeof fr.result === "string" && fr.result.indexOf("data:image/png;base64,") === 0 ? fr.result : "");
          fr.onerror = () => res("");
          fr.readAsDataURL(blob);
        } catch (e) { res(""); }
      });
    }
    if (typeof blob.arrayBuffer === "function" && typeof btoa === "function") {
      return blob.arrayBuffer().then((buf) => {
        const bytes = new Uint8Array(buf);
        let bin = "";
        for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
        return "data:image/png;base64," + btoa(bin);
      }, () => "");
    }
    return Promise.resolve("");
  }
  function canvasToPngPromise(cv) {
    if (!cv) return null;
    return new Promise((res, rej) => {
      if (typeof cv.toBlob === "function") {
        try {
          cv.toBlob((blob) => {
            if (blob) return res(blob);
            const fb = dataUrlToBlob(copyHelp.pngDataUrl(cv));
            if (fb) res(fb); else rej(new Error("Picture could not be encoded."));
          }, "image/png");
          return;
        } catch (e) {}
      }
      const fb = dataUrlToBlob(copyHelp.pngDataUrl(cv));
      if (fb) res(fb); else rej(new Error("Picture could not be drawn here."));
    });
  }
  function serverWorstLine(s) {
    const fs = sortFindings(s.findings || []);
    const worst = oneLine((fs[0] && (fs[0].title || fs[0].summary)) || s.worst || s.summary || s.statusLabel || "Issue");
    const total = Math.max(fs.length, s.totalFindings || 0) + (s.cappedCount || 0);
    const more = total > 1 ? total - 1 : 0;
    return { worst, more, suffix: more > 0 ? " (+" + more + " more " + (more === 1 ? "finding" : "findings") + ")" : "" };
  }

  const copyHelp = {
    normSev,
    canRichHtml() {
      return !!(navigator.clipboard && navigator.clipboard.write && window.ClipboardItem && window.isSecureContext !== false
        && (!window.ClipboardItem.supports || window.ClipboardItem.supports("text/html")));
    },
    canPicture() {
      return !!(navigator.clipboard && navigator.clipboard.write && window.ClipboardItem && window.isSecureContext !== false
        && (!window.ClipboardItem.supports || window.ClipboardItem.supports("image/png")));
    },
    isBlocked(e) { return !!(e && (e.name === "NotAllowedError" || e.name === "SecurityError")); },
    isUnsupported(e) { return !!(e && (e.name === "NotSupportedError" || e.name === "DataError" || e.name === "TypeError")); },
    whyUnavailable(mode) {
      if (window.isSecureContext === false) return "Rich HTML and picture copying needs HTTPS (secure context); this browser does not support picture copying over HTTP.";
      if (!window.ClipboardItem) return "This browser does not support picture copying (no ClipboardItem support).";
      if (!(navigator.clipboard && navigator.clipboard.write)) return "This browser does not support picture copying (Clipboard API unavailable).";
      if (mode === "picture" && !copyHelp.canPicture()) return "This browser does not support picture copying.";
      if (!copyHelp.canRichHtml()) return "This browser does not support picture copying.";
      return "";
    },
    failReason(e) {
      if (copyHelp.isBlocked(e)) return "Clipboard access denied by the browser. Allow clipboard access and retry.";
      if (copyHelp.isUnsupported(e)) return "This browser rejected the requested clipboard format.";
      return (e && e.message) ? String(e.message) : "Clipboard write failed.";
    },
    savePicture(dataUrl, filename) {
      if (!dataUrl || dataUrl.indexOf("data:image/png;base64,") !== 0) return false;
      try {
        const a = document.createElement("a");
        a.download = filename || "snapshot.png";
        a.href = dataUrl;
        document.body.appendChild(a);
        a.click();
        if (a.parentNode) a.parentNode.removeChild(a);
        return true;
      } catch (e) { return false; }
    },
    savePictureBlob(blobOrUrl, filename) {
      if (typeof blobOrUrl === "string") return copyHelp.savePicture(blobOrUrl, filename);
      if (!blobOrUrl) return false;
      try {
        if (typeof URL !== "undefined" && typeof URL.createObjectURL === "function") {
          const u = URL.createObjectURL(blobOrUrl);
          const a = document.createElement("a");
          a.download = filename || "snapshot.png";
          a.href = u;
          document.body.appendChild(a);
          a.click();
          if (a.parentNode) a.parentNode.removeChild(a);
          setTimeout(() => { try { URL.revokeObjectURL(u); } catch (e) {} }, 4000);
          return true;
        }
      } catch (e) {}
      return false;
    },
    clearFallback(bar) {
      if (!bar || !bar.parentNode) return;
      const nx = bar.nextElementSibling;
      if (nx && nx.classList && nx.classList.contains("copy-fb")) nx.parentNode.removeChild(nx);
    },
    showFallback(bar, opts) {
      if (!bar || !bar.parentNode) return null;
      copyHelp.clearFallback(bar);
      opts = opts || {};
      const box = el("div", "copy-fb" + (opts.state === "warn" ? " is-warn" : opts.state === "bad" ? " is-bad" : ""));
      box.setAttribute("role", "region");
      box.setAttribute("aria-label", "Manual copy and save options");
      box.append(el("p", "copy-fb-msg", opts.msg || "Clipboard unavailable here. Use the options below."));
      const acts = el("div", "copy-fb-acts");
      if (opts.dataUrl || opts.pngPromise || opts.blob) {
        const sv = el("button", "btn sm pri", "Save picture");
        sv.type = "button";
        sv.addEventListener("click", () => {
          const fname = opts.filename || "snapshot.png";
          if (opts.dataUrl) { copyHelp.savePicture(opts.dataUrl, fname); return; }
          if (opts.blob) {
            if (!copyHelp.savePictureBlob(opts.blob, fname)) {
              blobToDataUrl(opts.blob).then((u) => { if (u) copyHelp.savePicture(u, fname); });
            }
            return;
          }
          if (opts.pngPromise) {
            Promise.resolve(opts.pngPromise).then((b) => {
              if (!b) return;
              if (!copyHelp.savePictureBlob(b, fname)) {
                blobToDataUrl(b).then((u) => { if (u) copyHelp.savePicture(u, fname); });
              }
            }, () => {});
          }
        });
        acts.append(sv);
      }
      const area = el("textarea", "copy-fb-text");
      area.value = String(opts.plain == null ? "" : opts.plain);
      area.setAttribute("readonly", "");
      area.setAttribute("aria-label", "Copyable plain text");
      area.hidden = !opts.openText;
      const selBtn = el("button", "btn sm", "Select text");
      selBtn.type = "button";
      selBtn.addEventListener("click", () => {
        area.hidden = false;
        area.focus();
        area.select();
        try { area.setSelectionRange(0, area.value.length); } catch (e) {}
      });
      acts.append(selBtn);
      const clsBtn = el("button", "btn sm", "Dismiss");
      clsBtn.type = "button";
      clsBtn.addEventListener("click", () => { if (box.parentNode) box.parentNode.removeChild(box); });
      acts.append(clsBtn);
      box.append(acts, area);
      bar.parentNode.insertBefore(box, bar.nextSibling);
      if (opts.openText) { try { area.select(); } catch (e) {} }
      return box;
    },
    pngDataUrl(cv) {
      if (!cv || typeof cv.toDataURL !== "function") return "";
      try {
        const u = cv.toDataURL("image/png");
        return typeof u === "string" && u.indexOf("data:image/png;base64,") === 0 ? u : "";
      } catch (e) { return ""; }
    },
    dataUrlToBlob,
    embedPictureHtml(html, dataUrl, alt, width) {
      const body = html || "", w = width || 640;
      if (!dataUrl || dataUrl.indexOf("data:image/png;base64,") !== 0) return body;
      return body + '<p><img width="' + w + '" style="max-width:100%;height:auto" alt="' + escHtml(alt || "Snapshot") + '" src="' + dataUrl + '"></p>';
    },
    _execCopy(text, focusEl) {
      return new Promise((res, rej) => {
        const area = document.createElement("textarea");
        area.value = text;
        area.className = "copy-sr";
        area.setAttribute("readonly", "");
        document.body.appendChild(area);
        area.select();
        try {
          if (typeof document.execCommand === "function" && document.execCommand("copy")) res();
          else rej(new Error("The browser blocked text copying."));
        } catch (e) { rej(e); } finally {
          if (area.parentNode) area.parentNode.removeChild(area);
          if (focusEl && typeof focusEl.focus === "function") focusEl.focus();
        }
      });
    },
    copyTextFallback(plain, focusEl) {
      const text = String(plain == null ? "" : plain);
      if (navigator.clipboard && navigator.clipboard.writeText && window.isSecureContext !== false) {
        return navigator.clipboard.writeText(text).catch((e) => {
          if (copyHelp.isBlocked(e)) throw e;
          return copyHelp._execCopy(text, focusEl);
        });
      }
      return copyHelp._execCopy(text, focusEl);
    },
    shareToTeams(opts) {
      opts = opts || {};
      const notify = opts.onState || ((st, lab, msg) => copyHelp.setFeedback(opts.button || opts.focusEl || null, opts.bar || null, st, st === "good" && opts.doneLabel ? opts.doneLabel : lab, msg));
      const done = opts.onDone || (() => {});
      const plain = String(opts.plain == null ? "" : opts.plain);
      const rawHtml = String(opts.html || "");
      const fname = opts.filename || "snapshot.png";
      let syncDataUrl = opts.dataUrl || "";
      let syncBlob = opts.blob || null;
      let pngPromise = null;
      if (opts.pngPromise) {
        pngPromise = Promise.resolve(opts.pngPromise);
      } else if (typeof opts.buildPicture === "function") {
        pngPromise = Promise.resolve().then(() => opts.buildPicture()).then((pic) => {
          if (!pic) return null;
          if (typeof pic === "string") { syncDataUrl = pic; return dataUrlToBlob(pic); }
          if (typeof Blob === "function" && pic instanceof Blob) return pic;
          if (pic.blob) return pic.blob;
          if (pic.dataUrl) { syncDataUrl = pic.dataUrl; return dataUrlToBlob(pic.dataUrl); }
          if (pic.canvas) return canvasToPngPromise(pic.canvas);
          if (typeof pic.toBlob === "function" || typeof pic.toDataURL === "function") return canvasToPngPromise(pic);
          return null;
        });
      } else if (syncBlob) {
        pngPromise = Promise.resolve(syncBlob);
      } else if (opts.canvas) {
        if (typeof opts.canvas.toBlob === "function") {
          pngPromise = canvasToPngPromise(opts.canvas);
        } else {
          if (!syncDataUrl) syncDataUrl = copyHelp.pngDataUrl(opts.canvas);
          const b = dataUrlToBlob(syncDataUrl);
          if (b) pngPromise = Promise.resolve(b);
        }
      } else if (syncDataUrl) {
        const b = dataUrlToBlob(syncDataUrl);
        if (b) pngPromise = Promise.resolve(b);
      }
      if (pngPromise && !syncBlob) {
        pngPromise = pngPromise.then((b) => {
          if (!b) throw new Error("Picture could not be encoded.");
          syncBlob = b;
          return b;
        });
      }
      if (pngPromise && !syncDataUrl) {
        pngPromise.then((b) => blobToDataUrl(b)).then((u) => { if (u) syncDataUrl = u; }, () => {});
      }
      const hasPic = !!(pngPromise || syncDataUrl);
      const canRich = copyHelp.canRichHtml();
      const canPic = copyHelp.canPicture();
      const showFb = (state, msg, openText) => {
        copyHelp.showFallback(opts.bar, {
          state, msg, plain, dataUrl: syncDataUrl, blob: syncBlob, pngPromise, filename: fname, openText: !!openText
        });
      };
      const fallbackText = (why, stateOnFail) => copyHelp.copyTextFallback(plain, opts.focusEl).then(
        () => {
          const msg = "Plain text copied. " + why + (hasPic ? " Use Save picture below for the picture card." : "");
          showFb("warn", msg, false);
          notify("warn", "Text only", msg);
        },
        (e) => {
          const rsn = copyHelp.failReason(e);
          const msg = why + " " + rsn + " Use " + (hasPic ? "Save picture and " : "") + "Select text below.";
          showFb(stateOnFail || "bad", msg, true);
          notify("bad", "Copy failed", msg);
        }
      ).then(done, done);

      // Start clipboard write synchronously inside the user click gesture before any await or DOM disable!
      if (!canRich || !pngPromise) {
        copyHelp.clearFallback(opts.bar);
        notify("info", "Copying\u2026", "Writing text\u2026");
        const why = !pngPromise ? "Picture could not be drawn here." : copyHelp.whyUnavailable("both");
        return fallbackText(why, "bad");
      }

      const plainPromise = Promise.resolve(new Blob([plain], { type: "text/plain" }));
      const htmlPromise = syncDataUrl
        ? Promise.resolve(new Blob([copyHelp.embedPictureHtml(rawHtml, syncDataUrl, opts.alt, opts.width)], { type: "text/html" }))
        : pngPromise.then((b) => {
          if (!b) throw new Error("Picture could not be drawn here.");
          return blobToDataUrl(b).then((u) => {
            if (u) syncDataUrl = u;
            return new Blob([copyHelp.embedPictureHtml(rawHtml, u, opts.alt, opts.width)], { type: "text/html" });
          });
        });

      const writeItems = (includePng) => {
        const items = { "text/html": htmlPromise, "text/plain": plainPromise };
        if (includePng && canPic) items["image/png"] = pngPromise;
        if (opts.extraItems) {
          for (const k of Object.keys(opts.extraItems)) items[k] = opts.extraItems[k];
        }
        return navigator.clipboard.write([new ClipboardItem(items)]);
      };

      let writePromise;
      let syncErr = null;
      let wrotePng = canPic;
      try {
        writePromise = writeItems(true);
      } catch (e) {
        syncErr = e;
      }
      copyHelp.clearFallback(opts.bar);
      notify("info", "Copying\u2026", wrotePng ? "Writing picture card and text\u2026" : "Writing text\u2026");

      if (syncErr) {
        if (copyHelp.isUnsupported(syncErr)) {
          wrotePng = false;
          try {
            writePromise = writeItems(false);
          } catch (e2) {
            return fallbackText(copyHelp.failReason(e2), "bad");
          }
        } else {
          const msg = copyHelp.failReason(syncErr) + " Use " + (hasPic ? "Save picture and " : "") + "Select text below.";
          showFb("bad", msg, true);
          notify("bad", "Copy failed", msg);
          done();
          return Promise.resolve();
        }
      }

      const warnTextOnly = (whyMsg) => {
        const msg = "Text copied. " + (whyMsg || "Picture copying is unsupported in this browser.") + " Use Save picture below for the picture card.";
        showFb("warn", msg, false);
        notify("warn", "Text only", msg);
      };

      return writePromise.then(
        () => {
          if (wrotePng) {
            showFb("good", "Copied picture card and text. Press Ctrl+V in Teams. If Teams pastes only one, use Save picture or Select text below.", false);
            notify("good", "Copied", "Copied picture card and text. Press Ctrl+V in Teams.");
          } else {
            warnTextOnly(copyHelp.whyUnavailable("picture"));
          }
          done();
        },
        (e) => {
          if (copyHelp.isUnsupported(e) && canPic && !copyHelp.isBlocked(e)) {
            wrotePng = false;
            return writeItems(false).then(
              () => {
                warnTextOnly(copyHelp.failReason(e));
                done();
              },
              (e2) => {
                if (copyHelp.isUnsupported(e2)) return fallbackText(copyHelp.failReason(e2), "bad");
                const msg = copyHelp.failReason(e2) + " Use " + (hasPic ? "Save picture and " : "") + "Select text below.";
                showFb("bad", msg, true);
                notify("bad", "Copy failed", msg);
                done();
              }
            );
          }
          const why = copyHelp.failReason(e);
          const msg = why + " Use " + (hasPic ? "Save picture and " : "") + "Select text below.";
          showFb("bad", msg, true);
          notify("bad", "Copy failed", msg);
          done();
        }
      );
    },
    copyBothRich(opts) {
      return copyHelp.shareToTeams(opts);
    },
    copyMode(mode, opts) {
      return copyHelp.shareToTeams(opts);
    },
    performCopy(opts) {
      opts = opts || {};
      const btn = opts.button || opts.focusEl || null;
      const bar = opts.bar || null;
      return copyHelp.shareToTeams({
        plain: opts.plain || "", html: opts.html || "", dataUrl: opts.dataUrl || "",
        canvas: opts.canvas || null, blob: opts.blob || null,
        pngPromise: opts.pngPromise || null, buildPicture: opts.buildPicture || null,
        width: opts.width || 700, alt: opts.alt || opts.itemName || "Snapshot",
        filename: opts.filename || "snapshot.png", button: btn, focusEl: btn, bar,
        doneLabel: opts.doneLabel, extraItems: opts.extraItems,
        onState: (st, lab, msg) => copyHelp.setFeedback(btn, bar, st, st === "good" && opts.doneLabel ? opts.doneLabel : lab, msg),
        onDone: opts.onDone || (() => {})
      });
    },
    copyOneServer(server, modeOrCtx, ctxOrBtn, btnOrBar, maybeBar) {
      let ctx, btn, bar;
      if (typeof modeOrCtx === "string") { ctx = ctxOrBtn || {}; btn = btnOrBar; bar = maybeBar; }
      else { ctx = modeOrCtx || {}; btn = ctxOrBtn; bar = btnOrBar; }
      const fmt = copyHelp.formatOneServer(server, ctx);
      const pic = copyHelp.drawOneServerCard(server, ctx);
      const slug = String((server && server.host) || "server").toLowerCase().replace(/[^a-z0-9]+/g, "-");
      return copyHelp.shareToTeams({
        plain: fmt.plain, html: fmt.html, canvas: pic.canvas, dataUrl: pic.dataUrl, width: 700,
        alt: ((server && server.host) || "Server") + " status card",
        filename: slug + ".png", button: btn, focusEl: btn, bar,
        onState: (st, lab, msg) => copyHelp.setFeedback(btn, bar, st, lab, msg)
      });
    },
    copyServers(servers, modeOrCtx, ctxOrBtn, btnOrBar, maybeBar) {
      let ctx, btn, bar;
      if (typeof modeOrCtx === "string") { ctx = ctxOrBtn || {}; btn = btnOrBar; bar = maybeBar; }
      else { ctx = modeOrCtx || {}; btn = ctxOrBtn; bar = btnOrBar; }
      const list = Array.isArray(servers) ? servers : [];
      if (!list.length) return Promise.resolve();
      const fmt = copyHelp.formatAllShown(list, ctx);
      const pic = copyHelp.drawAllShownCard(list, ctx);
      const slug = String((ctx && ctx.report) || "servers").toLowerCase().replace(/[^a-z0-9]+/g, "-");
      return copyHelp.shareToTeams({
        plain: fmt.plain, html: fmt.html, canvas: pic.canvas, dataUrl: pic.dataUrl, width: 700,
        alt: ((ctx && ctx.report) || "Servers") + " summary card",
        filename: slug + ".png", button: btn, focusEl: btn, bar,
        onState: (st, lab, msg) => copyHelp.setFeedback(btn, bar, st, lab, msg)
      });
    },
    formatOneServer(server, ctx) {
      ctx = ctx || {};
      const sev = normSev(server.sev), stWord = (server.statusLabel || SEV_LABEL[sev] || sev).toUpperCase();
      const sh = typeof window !== "undefined" ? window.SAWallShare : null;
      const serverDt = String(server.downtime || "").trim() || (
        sh && typeof sh.nodeDowntime === "function" && (server.unmanaged || server.unmanage_from != null || server.unmanage_until != null || (server.since != null && (sev === "critical" || stWord === "DOWN")))
          ? sh.nodeDowntime({
              status: server.unmanaged ? "unmgd" : (stWord === "DOWN" || sev === "critical" ? "down" : ""),
              unmanaged: !!server.unmanaged,
              since: server.since,
              since_exact: server.since_exact !== undefined ? server.since_exact : server.exact,
              down_since_src: server.down_since_src || "",
              unmanage_from: server.unmanage_from,
              unmanage_until: server.unmanage_until
            }, ctx.now)
          : ""
      );
      const titlePart = [ctx.site, ctx.report].filter(Boolean).join(" ");
      const headMeta = [titlePart, ctx.dateTime].filter(Boolean).join(" \u00b7 ");
      const hostBit = server.host + (server.ip ? " (" + server.ip + ")" : "");
      const dtHead = serverDt && !(server.findings || []).some(f => String(f.title || f.summary || "").includes(serverDt)) ? " \u2014 " + serverDt : "";
      const plain = ["[" + stWord + "] " + hostBit + dtHead + (headMeta ? " \u00b7 " + headMeta : "")];
      const html = ["<p><strong>[" + escHtml(stWord) + "] " + escHtml(server.host) + "</strong>" + (server.ip ? " (" + escHtml(server.ip) + ")" : "") + (dtHead ? " &mdash; " + escHtml(serverDt) : "") + (headMeta ? " &middot; " + escHtml(headMeta) : "") + "</p>"];
      const findings = sortFindings(server.findings || []);
      if (findings.length) {
        const lis = [];
        for (const f of findings) {
          const fs = normSev(f.sev), fl = (f.sevLabel || SEV_LABEL[fs] || fs).toUpperCase();
          const ttl = oneLine(f.title || f.summary || "Finding");
          const fix = oneLine(f.whatToDo || f.fix || "").replace(/^What to do:\s*/i, "");
          const ev = oneLine(f.evidence || "");
          plain.push("\u2022 [" + fl + "] " + ttl + (fix ? " \u2014 What to do: " + fix : (ev ? " \u2014 " + ev : "")));
          lis.push("<li><strong>[" + escHtml(fl) + "]</strong> " + escHtml(ttl) + (fix ? " &mdash; <strong>What to do:</strong> " + escHtml(fix) : (ev ? " &mdash; " + escHtml(ev) : "")) + "</li>");
        }
        if (server.cappedCount > 0) {
          plain.push("\u2022 ... " + server.cappedCount + " more findings in full report");
          lis.push("<li>... " + escHtml(server.cappedCount) + " more findings in full report</li>");
        }
        html.push("<ul>" + lis.join("") + "</ul>");
      } else {
        const msg = oneLine(server.summary || server.worst || (sev === "ok" ? "No findings recorded (all checks passed)" : "No detail recorded"));
        plain.push("\u2022 [" + stWord + "] " + msg);
        html.push("<ul><li><strong>[" + escHtml(stWord) + "]</strong> " + escHtml(msg) + "</li></ul>");
      }
      if (ctx.url) {
        plain.push("Full report: " + ctx.url);
        html.push("<p><strong>Full report:</strong> " + linkHtml(ctx.url) + "</p>");
      }
      return { plain: plain.join("\n"), html: html.join("") };
    },
    formatAllShown(servers, ctx) {
      ctx = ctx || {};
      const crit = [], unk = [], warn = [], low = [], info = [], ok = [];
      for (const s of servers || []) {
        const k = normSev(s.sev);
        if (k === "critical") crit.push(s);
        else if (k === "unknown") unk.push(s);
        else if (k === "warning") warn.push(s);
        else if (k === "low") low.push(s);
        else if (k === "info") info.push(s);
        else ok.push(s);
      }
      const titlePart = [ctx.site, ctx.report].filter(Boolean).join(" ") || "Operations report";
      const counts = crit.length + " critical, " + warn.length + " warning, " + ok.length + " OK"
        + (unk.length ? ", " + unk.length + " not reached" : "")
        + (low.length ? ", " + low.length + " low" : "")
        + (info.length ? ", " + info.length + " info" : "");
      const plain = [titlePart + (ctx.dateTime ? " \u00b7 " + ctx.dateTime : "") + " \u00b7 " + counts];
      const html = ["<p><strong>" + escHtml(titlePart) + "</strong>" + (ctx.dateTime ? " &middot; " + escHtml(ctx.dateTime) : "")
        + " &middot; <strong>" + crit.length + " critical</strong>, <strong>" + warn.length + " warning</strong>, " + ok.length + " OK"
        + (unk.length ? ", <strong>" + unk.length + " not reached</strong>" : "")
        + (low.length ? ", " + low.length + " low" : "")
        + (info.length ? ", " + info.length + " info" : "") + "</p>"];
      const addGroup = (heading, list, cap) => {
        if (!list.length) return;
        plain.push("", heading + " (" + list.length + ")");
        const shown = cap && list.length > cap ? list.slice(0, cap) : list;
        const lis = [];
        for (const s of shown) {
          const w = serverWorstLine(s);
          const sh = typeof window !== "undefined" ? window.SAWallShare : null;
          const sDt = String(s.downtime || "").trim() || (
            sh && typeof sh.nodeDowntime === "function" && (s.unmanaged || s.unmanage_from != null || s.unmanage_until != null || (s.since != null && (normSev(s.sev) === "critical" || String(s.statusLabel || "").toUpperCase() === "DOWN")))
              ? sh.nodeDowntime({
                  status: s.unmanaged ? "unmgd" : "down",
                  unmanaged: !!s.unmanaged,
                  since: s.since,
                  since_exact: s.since_exact !== undefined ? s.since_exact : s.exact,
                  down_since_src: s.down_since_src || "",
                  unmanage_from: s.unmanage_from,
                  unmanage_until: s.unmanage_until
                }, ctx.now)
              : ""
          );
          const worstTxt = (sDt && !String(w.worst || "").includes(sDt)) ? (w.worst ? w.worst + " (" + sDt + ")" : sDt) : w.worst;
          plain.push("\u2022 " + s.host + " - " + worstTxt + w.suffix);
          lis.push("<li><strong>" + escHtml(s.host) + "</strong> - " + escHtml(worstTxt) + (w.suffix ? " " + escHtml(w.suffix) : "") + "</li>");
        }
        if (cap && list.length > cap) {
          const extra = list.length - cap;
          plain.push("\u2022 ... " + extra + " more");
          lis.push("<li>... " + extra + " more</li>");
        }
        html.push("<p><strong>" + escHtml(heading + " (" + list.length + ")") + "</strong></p><ul>" + lis.join("") + "</ul>");
      };
      const itemWord = ctx.itemWord || "server";
      const plural = (n) => n + " " + itemWord + (n === 1 ? "" : "s");
      addGroup("Critical", crit, 0);
      addGroup("Not reached", unk, 0);
      addGroup("Warning", warn, WARN_CAP);
      if (low.length) { const lt = plural(low.length) + " low"; plain.push("", lt); html.push("<p>" + escHtml(lt) + "</p>"); }
      if (info.length) { const it = plural(info.length) + " info"; plain.push("", it); html.push("<p>" + escHtml(it) + "</p>"); }
      if (ok.length) { const ot = plural(ok.length) + " OK"; plain.push("", ot); html.push("<p><strong>" + escHtml(ot) + "</strong></p>"); }
      if (ctx.url) { plain.push("", "Full report: " + ctx.url); html.push("<p><strong>Full report:</strong> " + linkHtml(ctx.url) + "</p>"); }
      return { plain: plain.join("\n"), html: html.join(""), counts: { critical: crit.length, unknown: unk.length, warning: warn.length, low: low.length, info: info.length, ok: ok.length, total: (servers || []).length } };
    },
    drawOneServerCard(server, ctx) {
      ctx = ctx || {};
      try {
        const cv = document.createElement("canvas"), g = cv && cv.getContext ? cv.getContext("2d") : null;
        if (!g) return { dataUrl: "", width: 0, height: 0 };
        const sev = normSev(server.sev), findings = sortFindings(server.findings || []);
        const shown = findings.slice(0, ONE_PIC_MAX), extra = (findings.length - shown.length) + (server.cappedCount || 0);
        const W = 700, H = 134 + Math.max(1, shown.length) * 48 + (extra > 0 ? 24 : 0) + 26;
        cv.width = W * 2; cv.height = H * 2; g.scale(2, 2);
        const grad = g.createLinearGradient(0, 0, W, H); grad.addColorStop(0, "#14283e"); grad.addColorStop(1, "#1b3950");
        g.fillStyle = grad; g.fillRect(0, 0, W, H);
        const sc = SEV_COL[sev] || "#85d8df";
        g.fillStyle = sc; g.fillRect(0, 0, 7, H);
        const sans = 'Manrope,"Segoe UI",system-ui,Arial,sans-serif', mono = '"IBM Plex Mono",Consolas,monospace';
        const topL = [ctx.site, ctx.report].filter(Boolean).join(" / ").toUpperCase() || "SERVER REPORT";
        g.fillStyle = "#b3cce1"; g.font = "600 10.5px " + mono; g.fillText(picFit(g, topL, 430), 22, 24);
        if (ctx.dateTime) { g.textAlign = "right"; g.fillStyle = "#aec6d8"; g.fillText(picFit(g, ctx.dateTime, 220), W - 20, 24); g.textAlign = "left"; }
        g.fillStyle = "#ffffff"; g.font = "700 20px " + sans; g.fillText(picFit(g, server.host || "Server", 470), 22, 54);
        g.fillStyle = "#bad4e6"; g.font = "400 12px " + mono;
        const sub = (server.ip ? server.ip + "  \u00b7  " : "") + (findings.length ? findings.length + " finding" + (findings.length === 1 ? "" : "s") : (sev === "ok" ? "All checks passed" : (server.statusLabel || "Status")));
        g.fillText(picFit(g, sub, 470), 22, 74);
        const badge = (SEV_GLYPH[sev] || "?") + "  " + (server.statusLabel || SEV_LABEL[sev] || sev).toUpperCase();
        g.font = "700 11.5px " + mono;
        const bw = Math.min(176, g.measureText(badge).width + 18);
        g.fillStyle = sc; g.fillRect(W - 20 - bw, 34, bw, 26);
        g.fillStyle = SEV_INK[sev] || "#111827"; g.fillText(picFit(g, badge, bw - 12), W - 12 - bw, 51);
        g.fillStyle = "#3c5669"; g.fillRect(22, 88, W - 44, 1);
        let y = 100;
        if (shown.length) {
          for (const f of shown) {
            const fs = normSev(f.sev), fc = SEV_COL[fs] || "#85d8df";
            g.fillStyle = "rgba(255,255,255,0.06)"; g.fillRect(22, y, W - 44, 42);
            g.fillStyle = fc; g.fillRect(22, y, 4, 42);
            g.fillStyle = "#ffffff"; g.font = "700 12.5px " + sans;
            g.fillText(picFit(g, "[" + (f.sevLabel || SEV_LABEL[fs] || fs).toUpperCase() + "] " + oneLine(f.title || "Finding"), W - 70), 34, y + 17);
            const fix = oneLine(f.whatToDo || f.fix || "").replace(/^What to do:\s*/i, "");
            g.fillStyle = "#c4d4e0"; g.font = "400 11px " + mono;
            g.fillText(picFit(g, fix ? "What to do: " + fix : oneLine(f.evidence || ""), W - 70), 34, y + 34);
            y += 48;
          }
        } else {
          g.fillStyle = "rgba(255,255,255,0.06)"; g.fillRect(22, y, W - 44, 40);
          g.fillStyle = sc; g.fillRect(22, y, 4, 40);
          g.fillStyle = "#e5eff7"; g.font = "600 13px " + sans;
          g.fillText(picFit(g, oneLine(server.summary || server.worst || "No findings recorded"), W - 70), 34, y + 25);
          y += 48;
        }
        if (extra > 0) { g.fillStyle = "#e8bb65"; g.font = "600 11.5px " + mono; g.fillText("+" + extra + " more findings in full report", 22, y + 14); }
        g.fillStyle = "#3c5669"; g.fillRect(22, H - 34, W - 44, 1);
        g.fillStyle = "#aec6d8"; g.font = "400 10.5px " + mono;
        g.fillText(picFit(g, "Full report: " + (ctx.url || topL), W - 44), 22, H - 14);
        return { canvas: cv, dataUrl: typeof cv.toBlob === "function" ? "" : copyHelp.pngDataUrl(cv), width: W, height: H };
      } catch (e) { return { dataUrl: "", width: 0, height: 0 }; }
    },
    drawAllShownCard(servers, ctx) {
      ctx = ctx || {};
      try {
        const cv = document.createElement("canvas"), g = cv && cv.getContext ? cv.getContext("2d") : null;
        if (!g) return { dataUrl: "", width: 0, height: 0 };
        const crit = [], unk = [], warn = [], low = [], info = [], ok = [];
        for (const s of servers || []) {
          const k = normSev(s.sev);
          if (k === "critical") crit.push(s); else if (k === "unknown") unk.push(s); else if (k === "warning") warn.push(s);
          else if (k === "low") low.push(s); else if (k === "info") info.push(s); else ok.push(s);
        }
        const critDraw = crit.slice(0, CRIT_PIC_MAX), critMore = crit.length - critDraw.length;
        const unkDraw = unk.slice(0, CRIT_PIC_MAX), unkMore = unk.length - unkDraw.length;
        const warnDraw = warn.slice(0, WARN_CAP), warnMore = warn.length - warnDraw.length;
        const total = (servers || []).length;
        let W = 700, H = 124;
        if (critDraw.length) H += 22 + critDraw.length * 28 + (critMore > 0 ? 22 : 0) + 6;
        if (unkDraw.length) H += 22 + unkDraw.length * 26 + (unkMore > 0 ? 22 : 0) + 6;
        if (warnDraw.length) H += 22 + warnDraw.length * 26 + (warnMore > 0 ? 22 : 0) + 6;
        if (low.length || info.length) H += 22;
        if (ok.length) H += 26;
        if (!critDraw.length && !unkDraw.length && !warnDraw.length && !ok.length) H += 36;
        H = Math.min(4000, H + 38);
        cv.width = W * 2; cv.height = H * 2; g.scale(2, 2);
        const grad = g.createLinearGradient(0, 0, W, H); grad.addColorStop(0, "#14283e"); grad.addColorStop(1, "#1b3950");
        g.fillStyle = grad; g.fillRect(0, 0, W, H);
        const worstSev = crit.length ? "critical" : unk.length ? "unknown" : warn.length ? "warning" : ok.length ? "ok" : "info";
        g.fillStyle = SEV_COL[worstSev] || "#85d8df"; g.fillRect(0, 0, 7, H);
        const sans = 'Manrope,"Segoe UI",system-ui,Arial,sans-serif', mono = '"IBM Plex Mono",Consolas,monospace';
        const topL = [ctx.site, ctx.report].filter(Boolean).join(" / ").toUpperCase() || "SERVERS";
        g.fillStyle = "#b3cce1"; g.font = "600 10.5px " + mono; g.fillText(picFit(g, topL, 430), 22, 24);
        if (ctx.dateTime) { g.textAlign = "right"; g.fillStyle = "#aec6d8"; g.fillText(picFit(g, ctx.dateTime, 220), W - 20, 24); g.textAlign = "left"; }
        g.fillStyle = "#ffffff"; g.font = "700 19px " + sans;
        g.fillText(picFit(g, (ctx.report || "Servers") + " \u00b7 " + total + " server" + (total === 1 ? "" : "s"), W - 44), 22, 51);
        let px = 22, py = 62;
        const pills = [
          [crit.length + " critical", "#f397a4", "rgba(243,151,164,0.18)", true],
          [unk.length + " not reached", "#f397a4", "rgba(243,151,164,0.12)", unk.length > 0],
          [warn.length + " warning", "#e8bb65", "rgba(232,187,101,0.18)", true],
          [ok.length + " OK", "#72d4a2", "rgba(114,212,162,0.16)", true]
        ];
        g.font = "700 11px " + mono;
        for (const p of pills) {
          if (!p[3]) continue;
          const tw = g.measureText(p[0]).width + 16;
          g.fillStyle = p[2]; g.fillRect(px, py, tw, 22);
          g.strokeStyle = p[1]; g.lineWidth = 1; g.strokeRect(px + 0.5, py + 0.5, tw - 1, 21);
          g.fillStyle = p[1]; g.fillText(p[0], px + 8, py + 15);
          px += tw + 8;
        }
        const barW = W - 44, barY = 92; let bx = 22;
        g.fillStyle = "rgba(255,255,255,0.08)"; g.fillRect(bx, barY, barW, 6);
        if (total > 0) {
          for (const seg of [[crit.length, "#f397a4"], [unk.length, "#d19aa6"], [warn.length, "#e8bb65"], [low.length + info.length, "#85d8df"], [ok.length, "#72d4a2"]]) {
            if (!seg[0]) continue;
            let sw = Math.max(3, Math.round(barW * seg[0] / total));
            if (bx + sw > 22 + barW) sw = 22 + barW - bx;
            if (sw > 0) { g.fillStyle = seg[1]; g.fillRect(bx, barY, sw, 6); bx += sw; }
          }
        }
        g.fillStyle = "#3c5669"; g.fillRect(22, 108, W - 44, 1);
        let y = 120;
        const drawGroup = (label, color, rowFill, list, rowH, moreCount, moreWord) => {
          if (!list.length) return;
          g.fillStyle = color; g.font = "700 11px " + mono; g.fillText(label, 22, y + 12); y += 20;
          for (const s of list) {
            const w = serverWorstLine(s);
            g.fillStyle = rowFill; g.fillRect(22, y, W - 44, rowH - 4);
            g.fillStyle = color; g.fillRect(22, y, 3, rowH - 4);
            g.fillStyle = "#ffffff"; g.font = "700 12px " + mono; g.fillText(picFit(g, s.host, 215), 32, y + 16);
            let tagW = 0;
            if (w.more > 0) {
              const tg = "+" + w.more + " more";
              g.font = "700 10.5px " + mono; tagW = g.measureText(tg).width + 12;
              g.fillStyle = "rgba(255,255,255,0.09)"; g.fillRect(W - 26 - tagW, y + 3, tagW, rowH - 10);
              g.fillStyle = color; g.fillText(tg, W - 20 - tagW, y + 15);
            }
            g.fillStyle = "#dce8f2"; g.font = "400 12px " + sans; g.fillText(picFit(g, w.worst, W - 286 - tagW), 254, y + 16);
            y += rowH;
          }
          if (moreCount > 0) { g.fillStyle = color; g.font = "700 11.5px " + mono; g.fillText("+" + moreCount + " more " + (moreWord || "servers") + " in full report", 32, y + 14); y += 22; }
          y += 6;
        };
        drawGroup("CRITICAL (" + crit.length + ")", "#f397a4", "rgba(243,151,164,0.11)", critDraw, 28, critMore, "critical servers");
        drawGroup("NOT REACHED (" + unk.length + ")", "#f397a4", "rgba(243,151,164,0.08)", unkDraw, 26, unkMore, "not-reached servers");
        drawGroup("WARNING (" + warn.length + ")", "#e8bb65", "rgba(232,187,101,0.09)", warnDraw, 26, warnMore, "warning servers");
        if (low.length || info.length) {
          const lp = []; if (low.length) lp.push(low.length + " low"); if (info.length) lp.push(info.length + " info");
          g.fillStyle = "#b3cce1"; g.font = "600 11.5px " + mono; g.fillText(lp.join(" \u00b7 "), 22, y + 13); y += 22;
        }
        if (ok.length) { g.fillStyle = "#72d4a2"; g.font = "700 12px " + mono; g.fillText("\u2713  " + ok.length + " server" + (ok.length === 1 ? "" : "s") + " OK", 22, y + 15); y += 26; }
        g.fillStyle = "#3c5669"; g.fillRect(22, H - 34, W - 44, 1);
        g.fillStyle = "#aec6d8"; g.font = "400 10.5px " + mono; g.fillText(picFit(g, "Full report: " + (ctx.url || topL), W - 44), 22, H - 14);
        return { canvas: cv, dataUrl: typeof cv.toBlob === "function" ? "" : copyHelp.pngDataUrl(cv), width: W, height: H };
      } catch (e) { return { dataUrl: "", width: 0, height: 0 }; }
    },
    createFeedbackBar() {
      const bar = el("div", "copy-bar");
      bar.setAttribute("role", "status"); bar.setAttribute("aria-live", "polite"); bar.hidden = true;
      const sg = el("span", "sg"); sg.setAttribute("aria-hidden", "true");
      bar.append(sg, el("span", "st"));
      return bar;
    },
    setFeedback(btn, bar, state, label, msg) {
      const sp = btn && btn.closest ? btn.closest(".copy-split,.share-teams") : null;
      for (const k of STATE_CLS) { if (btn) btn.classList.remove(k); if (sp) sp.classList.remove(k); }
      if (state) { if (btn) btn.classList.add("st-" + state); if (sp) sp.classList.add("st-" + state); }
      if (state === "good") { if (btn) btn.classList.add("done"); if (sp) sp.classList.add("done"); }
      const t = btn && btn.querySelector ? btn.querySelector(".t,.lbl") : null;
      if (t && label !== undefined) t.textContent = label;
      else if (btn && label !== undefined) btn.textContent = label;
      if (btn && msg) btn.title = msg;
      if (bar) {
        for (const k of ["st-info", "st-good", "st-warn", "st-bad"]) bar.classList.remove(k);
        if (state) bar.classList.add("st-" + state);
        const g = bar.querySelector ? bar.querySelector(".sg") : null, tx = bar.querySelector ? bar.querySelector(".st") : null;
        if (g) g.textContent = STATE_GLYPH[state] || "";
        if (tx) tx.textContent = msg || "";
        else if (!g) bar.textContent = msg || "";
        bar.hidden = !msg;
      }
    },
    closeMenus() {},
    createSelCount() {
      const s = el("span", "srv-sel-count", "0 selected");
      s.setAttribute("aria-live", "polite");
      return s;
    },
    createSelClear(onClick) {
      const b = el("button", "btn sm srv-sel-clear", "Clear");
      b.type = "button";
      b.hidden = true;
      b.title = "Clear selected rows";
      if (onClick) b.addEventListener("click", onClick);
      return b;
    },
    createSelCue(text) {
      return el("span", "srv-sel-cue", text || "Tick rows or Space to select \u00b7 Shift+click range");
    },
    createSelBox(label) {
      const cb = el("input", "srv-sel-cb");
      cb.type = "checkbox";
      cb.setAttribute("aria-label", "Select " + (label || "server"));
      cb.title = "Select " + (label || "server") + " (Space to toggle, Shift+click for range)";
      return cb;
    },
    createShareControl(opts) {
      opts = opts || {};
      const baseLabel = "Share to Teams";
      const baseTitle = opts.title || "Share picture card and text to Teams";
      let curTitle = baseTitle;
      const btn = el("button", "share-teams" + (opts.cls ? " " + opts.cls : ""));
      btn.type = "button";
      btn.title = curTitle;
      if (opts.scope) btn.setAttribute("data-scope", opts.scope);
      btn.setAttribute("aria-label", opts.ariaLabel || baseLabel);
      const lbl = el("span", "t", baseLabel);
      btn.append(lbl);
      let cntEl = null;
      if (opts.withCount) { cntEl = el("span", "cnt", String(opts.count || 0)); btn.append(cntEl); }
      let resetTimer = null;
      const run = () => {
        if (resetTimer) { clearTimeout(resetTimer); resetTimer = null; }
        let finished = false;
        const finish = () => {
          finished = true;
          const empty = !!(opts.isEmpty && opts.isEmpty());
          btn.disabled = empty;
          if (btn.classList.contains("st-good")) {
            resetTimer = setTimeout(() => {
              if (btn.classList.contains("st-good")) {
                for (const k of STATE_CLS) btn.classList.remove(k);
                lbl.textContent = baseLabel;
                btn.title = curTitle;
              }
            }, 2200);
          }
        };
        const res = typeof opts.onShare === "function" ? opts.onShare(btn, finish) : opts.onCopy("both", btn, finish);
        if (!finished) btn.disabled = true;
        return res;
      };
      btn.addEventListener("click", (ev) => { ev.preventDefault(); ev.stopPropagation(); run(); });
      btn.setSelection = (selectedCount, shownCount, kindWord) => {
        const kw = kindWord || "row", nsel = Math.max(0, selectedCount || 0), nsh = Math.max(0, shownCount || 0);
        const copying = btn.classList.contains("st-info");
        const keepFeedback = copying || btn.classList.contains("st-good") || btn.classList.contains("st-warn") || btn.classList.contains("st-bad");
        if (nsel > 0) {
          curTitle = "Share " + nsel + " selected " + kw + (nsel === 1 ? "" : "s") + " to Teams (picture card + text)";
          if (!keepFeedback) { lbl.textContent = baseLabel; btn.title = curTitle; }
          btn.setAttribute("aria-label", "Share " + nsel + " selected " + kw + "s to Teams");
          if (cntEl) cntEl.textContent = String(nsel);
          if (!copying) btn.disabled = false;
        } else {
          curTitle = opts.title || ("Share all " + nsh + " shown " + kw + (nsh === 1 ? "" : "s") + " to Teams (picture card + text)");
          if (!keepFeedback) { lbl.textContent = baseLabel; btn.title = curTitle; }
          btn.setAttribute("aria-label", opts.ariaLabel || baseLabel);
          if (cntEl) cntEl.textContent = String(nsh);
          if (!copying) btn.disabled = nsh === 0;
        }
      };
      btn.setCount = (n) => { btn.setSelection(0, n); };
      if (opts.withCount) btn.setCount(opts.count || 0);
      return btn;
    },
    createSplitControl(opts) {
      return copyHelp.createShareControl(opts);
    },
    summaryButton(area, title, lines, url) {
      const button = copyHelp.createShareControl({
        cls: "sm", onShare: (btn, finish) => {
          // VI reconciles existing buttons in place when fresh telemetry arrives.
          const spec = JSON.parse(btn.dataset.teamsSummary);
          spec.url = copyHelp.shareUrl(spec.url || location.href);
          spec.plain = [spec.title, ...spec.summaryLines, spec.url].filter(Boolean).join("\n");
          copyHelp.openTeamsShareModal(spec);
          finish();
        }
      });
      button.dataset.teamsSummary = JSON.stringify({area, title, url, summaryLines: lines.filter(Boolean)});
      return button;
    },
    // 1.162.4 gate: a shared link = the page's address + only the portal's own filter keys (a fixed list) + a fragment that
    // is not "name=value" with a credential-like name. Nothing else from the address reaches Teams.
    shareUrl(u) {
      let x;
      try { x = new URL(u || location.href, location.href); } catch (e) { return location.origin + location.pathname; }
      const KEYS = ["via", "site", "system", "q", "at", "show", "state", "host", "tab", "range", "user", "owner", "view", "run"];
      const keep = new URLSearchParams();
      KEYS.forEach((k) => x.searchParams.getAll(k).forEach((v) => { if (!/^eyJ/.test(v)) keep.append(k, v); }));
      const qs = keep.toString();
      const hash = /(^#|[&;?])\s*[\w.-]*(token|code|session|sid|auth|secret|passw\w*|key|sig\w*|ticket|nonce|jwt|saml)[\w.-]*\s*=/i.test(x.hash) || /eyJ|=[^&;]{40,}/.test(x.hash) ? "" : x.hash;
      return x.origin + x.pathname + (qs ? "?" + qs : "") + hash;
    },
    openTeamsShareModal(spec) {
      spec = spec || {};
      const servers = Array.isArray(spec.servers) ? spec.servers : [];
      const ctx = spec.ctx || {};
      let fmt = { plain: spec.plain || "", html: spec.html || "" };
      if (!fmt.plain && servers.length) fmt = copyHelp.formatAllShown(servers, ctx);
      if (spec.url) spec.url = copyHelp.shareUrl(spec.url);
      if (!fmt.plain) fmt.plain = [spec.title || "Operations status", spec.subtitle || "", spec.url || ""].filter(Boolean).join("\n");
      if (!fmt.html) fmt.html = "<p><strong>" + escHtml(spec.title || "Operations status") + "</strong></p><pre>" + escHtml(fmt.plain) + "</pre>";
      let dataUrl = spec.dataUrl || "";
      if (!dataUrl && spec.canvas) dataUrl = copyHelp.pngDataUrl(spec.canvas);
      if (!dataUrl && servers.length) {
        const pic = copyHelp.drawAllShownCard(servers, ctx);
        dataUrl = pic.dataUrl || (pic.canvas ? copyHelp.pngDataUrl(pic.canvas) : "");
      }
      if (!dataUrl) {
        const cv = document.createElement("canvas");
        const g = cv.getContext("2d");
        const lines = Array.isArray(spec.summaryLines) && spec.summaryLines.length ? spec.summaryLines : fmt.plain.split(/\r?\n/).slice(0, 12);
        const W = 720, H = Math.min(4000, Math.max(220, 118 + Math.min(lines.length, 12) * 24));
        cv.width = W * 2; cv.height = H * 2; g.scale(2, 2);
        const grad = g.createLinearGradient(0, 0, W, H); grad.addColorStop(0, "#14283e"); grad.addColorStop(1, "#1b3950");
        g.fillStyle = grad; g.fillRect(0, 0, W, H);
        const col = SEV_COL[normSev(spec.sev || "info")] || "#85d8df";
        g.fillStyle = col; g.fillRect(0, 0, 7, H);
        const sans = 'Manrope,"Segoe UI",system-ui,Arial,sans-serif', mono = '"IBM Plex Mono",Consolas,monospace';
        g.fillStyle = "#b3cce1"; g.font = "600 10.5px " + mono;
        g.fillText(picFit(g, String(spec.area || "OPERATIONS").toUpperCase(), 450), 22, 26);
        if (spec.when) { g.textAlign = "right"; g.fillText(picFit(g, spec.when, 210), W - 22, 26); g.textAlign = "left"; }
        g.fillStyle = "#ffffff"; g.font = "700 20px " + sans;
        g.fillText(picFit(g, spec.title || "Operations summary", W - 44), 22, 54);
        g.fillStyle = "#3c5669"; g.fillRect(22, 68, W - 44, 1);
        g.font = "400 12.5px " + sans;
        lines.slice(0, 12).forEach((ln, idx) => {
          g.fillStyle = idx === 0 ? "#ffffff" : "#d0e1ec";
          g.fillText(picFit(g, ln, W - 44), 22, 94 + idx * 23);
        });
        g.fillStyle = "#3c5669"; g.fillRect(22, H - 32, W - 44, 1);
        g.fillStyle = "#aec6d8"; g.font = "400 10.5px " + mono;
        g.fillText(picFit(g, spec.url || "Site portal", W - 44), 22, H - 12);
        dataUrl = copyHelp.pngDataUrl(cv);
      }
      const filename = spec.filename || (String(spec.area || "ops").toLowerCase().replace(/[^a-z0-9]+/g, "-") + "-teams-card.png");
      let ov = document.getElementById("sa-teams-modal");
      if (!ov) {
        ov = document.createElement("dialog");
        ov.id = "sa-teams-modal";
        ov.className = "ancc-modal-ov";
        ov.setAttribute("role", "dialog");
        ov.setAttribute("aria-modal", "true");
        ov.setAttribute("aria-label", "Share to Teams");
        ov.addEventListener("click", (ev) => { if (ev.target === ov) ov.close(); });
        document.body.appendChild(ov);
      }
      if (!ov.open) ov.showModal();
      ov.textContent = "";
      const box = el("div", "ancc-modal");
      const head = el("div", "ancc-modal-h");
      const h2 = document.createElement("h2");
      h2.textContent = "Share to Teams \u00b7 " + (spec.title || "Operations");
      const closeBtn = el("button", "btn sm sa-teams-close", "Close");
      closeBtn.type = "button";
      closeBtn.addEventListener("click", () => ov.close());
      head.append(h2, closeBtn);
      const sub = el("p", "sub", [spec.area, spec.subtitle].filter(Boolean).join(" \u00b7 "));
      const bar = copyHelp.createFeedbackBar();
      const msgPre = el("pre", "sa-teams-msg", fmt.plain);
      const shareBtn = copyHelp.createShareControl({
        cls: "pri", scope: "modal",
        title: "Share picture card and text to Teams",
        onShare: (btn, finish) => copyHelp.shareToTeams({
          plain: fmt.plain, html: fmt.html, dataUrl, filename,
          width: 700, alt: (spec.title || "Operations") + " Teams card", button: btn, bar, onDone: finish
        })
      });
      const btns = el("div", "sa-teams-btns"); btns.append(shareBtn);
      const hint = el("p", "sa-teams-hint", "Click Share to Teams, then press Ctrl+V in Teams.");
      const left = el("div", ""); left.append(el("p", "sa-teams-lab", "Message - pastes formatted"), msgPre, btns, bar, hint);
      const right = el("div", ""); right.append(el("p", "sa-teams-lab", "Picture - drawn from page data"));
      if (dataUrl) {
        const img = document.createElement("img");
        img.className = "sa-teams-img";
        img.src = dataUrl;
        img.alt = (spec.title || "Operations") + " snapshot";
        right.append(img);
      }
      const grid = el("div", "sa-teams-grid"); grid.append(left, right);
      if (sub.textContent) box.append(head, sub, grid); else box.append(head, grid);
      ov.appendChild(box);
      shareBtn.focus();
      return ov;
    }
  };
  document.addEventListener("click", (ev) => { if (!ev.target || !ev.target.closest || !ev.target.closest(".copy-split")) copyHelp.closeMenus(); });
  document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") copyHelp.closeMenus(); });
  window.SAPortalCopy = copyHelp;
})();

function portalNavDropdowns() {
  const nav = document.querySelector(".nav");
  if (!nav) return;
  const dds = Array.from(nav.querySelectorAll(".nav-dd"));
  if (!dds.length) return;
  const KEY_OPS = "sa.ops.view";
  const closeAll = (except) => {
    for (const dd of dds) {
      if (dd === except) continue;
      dd.classList.remove("open");
      const btn = dd.querySelector(".nav-dd-btn");
      const menu = dd.querySelector(".nav-dd-menu");
      if (btn) btn.setAttribute("aria-expanded", "false");
      if (menu) menu.hidden = true;
    }
  };
  for (const dd of dds) {
    const btn = dd.querySelector(".nav-dd-btn");
    const menu = dd.querySelector(".nav-dd-menu");
    const trig = dd.querySelector(":scope > a");
    const kind = dd.getAttribute("data-nav-dd");
    if (btn && menu) {
      btn.addEventListener("click", (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        const willOpen = menu.hidden;
        closeAll(willOpen ? dd : null);
        menu.hidden = !willOpen;
        dd.classList.toggle("open", willOpen);
        btn.setAttribute("aria-expanded", willOpen ? "true" : "false");
        if (willOpen) {
          const first = menu.querySelector("a");
          if (first) first.focus();
        }
      });
      menu.addEventListener("click", (ev) => {
        const a = ev.target && ev.target.closest ? ev.target.closest("a") : null;
        if (!a) return;
        const ov = a.getAttribute("data-ops-view");
        try {
          if (ov && kind === "ops") localStorage.setItem(KEY_OPS, ov);
        } catch (e) {}
        closeAll();
      });
    }
    if (trig && menu) {
      const findByAttr = (attr, val) => {
        if (!val) return null;
        const items = menu.querySelectorAll("[" + attr + "]");
        for (let i = 0; i < items.length; i++) {
          if (items[i].getAttribute(attr) === val) return items[i];
        }
        return null;
      };
      let rem = "";
      try { rem = localStorage.getItem(KEY_OPS) || ""; } catch (e) {}
      if (rem) {
        const target = findByAttr("data-ops-view", rem);
        if (target && !dd.classList.contains("is-cur")) trig.setAttribute("href", target.getAttribute("href"));
      }
      if (kind === "ops") {
        const page = document.body.dataset.page || "";
        if (page === "ops" || page === "ad" || page === "sitemap") {
          try { localStorage.setItem(KEY_OPS, page); } catch (e) {}
        }
      }
    }
  }
  document.addEventListener("click", (ev) => {
    if (!ev.target || !ev.target.closest || !ev.target.closest(".nav-dd")) closeAll();
  });
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") {
      closeAll();
      const dm = document.getElementById("sa-down-modal");
      if (dm) dm.hidden = true;
    }
  });
}

window.SAOpenDownModal = function (wallData) {
  const ds = wallData && wallData.down_summary ? wallData.down_summary : {count: 0, vms_affected: 0, nodes: []};
  const _priRank = (n) => {
    const sv = String((n && n.svc) || "");
    if (sv === "Service Unknown") return 4;
    if (sv.startsWith("Unassigned (")) return 3;
    const p = n && n.pri;
    return p === 1 ? 0 : p === 2 ? 1 : p === 3 ? 2 : p === 0 ? 3 : 2;
  };
  const nodes = (Array.isArray(ds.nodes) ? ds.nodes : []).slice().sort((a, b) => (
    _priRank(a) - _priRank(b) ||
    String((a && a.svc) || "").toLowerCase().localeCompare(String((b && b.svc) || "").toLowerCase()) ||
    String((a && a.name) || "").toLowerCase().localeCompare(String((b && b.name) || "").toLowerCase())
  ));
  if (!nodes.length) return;
  let ov = document.getElementById("sa-down-modal");
  if (!ov) {
    ov = document.createElement("div");
    ov.id = "sa-down-modal";
    ov.className = "ancc-modal-ov";
    ov.setAttribute("role", "dialog");
    ov.setAttribute("aria-modal", "true");
    ov.setAttribute("aria-label", "Report nodes down to Teams");
    document.body.appendChild(ov);
  }
  const title = (wallData.title || "Operations") + (wallData.enclave ? " (" + wallData.enclave + ")" : "");
  const totalVms = ds.vms_affected || nodes.reduce((a, n) => a + ((n.affected_vms || []).length), 0);
  const plainLines = [title + " \u2014 " + nodes.length + " node" + (nodes.length === 1 ? "" : "s") + " down" + (totalVms ? " (" + totalVms + " VMs affected)" : "")];
  const htmlParts = ["<p><strong>" + escapeHtml(title) + " &mdash; " + nodes.length + " node" + (nodes.length === 1 ? "" : "s") + " down" + (totalVms ? " (" + totalVms + " VMs affected)" : "") + "</strong></p><ul>"];
  for (const n of nodes) {
    const meta = [n.ip, n.svc, n.site].filter(Boolean).join(" \u00b7 ");
    const vms = Array.isArray(n.affected_vms) ? n.affected_vms : [];
    plainLines.push("\u2022 [DOWN] " + n.name + (meta ? " (" + meta + ")" : "") + (vms.length ? " \u2014 " + vms.length + " VMs: " + vms.slice(0, 6).map((v) => v.name + (v.ha_restarted ? " (HA restarted)" : "")).join(", ") : ""));
    htmlParts.push("<li><strong>[DOWN] " + escapeHtml(n.name) + "</strong>" + (meta ? " (" + escapeHtml(meta) + ")" : "") + (vms.length ? " &mdash; <strong>" + vms.length + " VMs affected:</strong> " + escapeHtml(vms.slice(0, 6).map((v) => v.name + (v.ha_restarted ? " (HA restarted)" : "")).join(", ")) : "") + "</li>");
  }
  htmlParts.push("</ul>");
  const plain = plainLines.join("\n"), htmlStr = htmlParts.join("");
  const drawCanvas = () => {
    const cv = document.createElement("canvas");
    const ctx = cv.getContext("2d");
    const rowH = 54, shown = nodes.slice(0, 10), W = 720, H = 110 + shown.length * rowH + 34;
    cv.width = W * 2; cv.height = H * 2; ctx.scale(2, 2);
    ctx.fillStyle = "#111b2b"; ctx.fillRect(0, 0, W, H);
    ctx.fillStyle = "#dc2626"; ctx.fillRect(0, 0, 8, H);
    ctx.fillStyle = "#fca5a5"; ctx.font = "700 11px monospace"; ctx.fillText("NODES DOWN · TEAMS SUMMARY", 24, 28);
    ctx.fillStyle = "#ffffff"; ctx.font = "700 20px sans-serif";
    ctx.fillText(nodes.length + " node" + (nodes.length === 1 ? "" : "s") + " down" + (totalVms ? " · " + totalVms + " VMs affected" : ""), 24, 58);
    ctx.fillStyle = "#334155"; ctx.fillRect(24, 76, W - 48, 1);
    let y = 96;
    for (const n of shown) {
      ctx.fillStyle = "#f8fafc"; ctx.font = "700 14px sans-serif";
      ctx.fillText(n.name + (n.ip ? " (" + n.ip + ")" : ""), 24, y);
      ctx.fillStyle = "#94a3b8"; ctx.font = "400 12px monospace";
      const vms = n.affected_vms || [];
      const sub = [n.svc, n.site, vms.length ? vms.length + " VMs affected: " + vms.slice(0, 3).map((v) => v.name).join(", ") : ""].filter(Boolean).join(" · ");
      ctx.fillText(sub.slice(0, 92), 24, y + 18);
      y += rowH;
    }
    return cv;
  };
  ov.replaceChildren();
  const box = document.createElement("div");
  box.className = "ancc-modal";
  const head = document.createElement("div");
  head.className = "ancc-modal-h";
  const h2 = document.createElement("h2");
  h2.textContent = "Report nodes down (" + nodes.length + ")";
  const x = document.createElement("button");
  x.type = "button"; x.className = "btn"; x.textContent = "Close";
  x.addEventListener("click", () => { ov.hidden = true; });
  head.appendChild(h2); head.appendChild(x);
  const sub = document.createElement("p");
  sub.className = "sub";
  sub.textContent = nodes.length + " down · " + totalVms + " ESXi VMs affected";
  const cv = drawCanvas();
  cv.className = "ancc-modal-cv";
  const fb = window.SAPortalCopy && window.SAPortalCopy.createFeedbackBar ? window.SAPortalCopy.createFeedbackBar() : document.createElement("div");
  const actions = document.createElement("div");
  actions.className = "ancc-modal-a";
  if (window.SAPortalCopy && (window.SAPortalCopy.createShareControl || window.SAPortalCopy.createSplitControl)) {
    const mk = window.SAPortalCopy.createShareControl || window.SAPortalCopy.createSplitControl;
    const sp = mk({
      cls: "pri", scope: "all",
      title: "Share all-down summary to Teams (picture card + text)",
      onShare: (btn, finish) => window.SAPortalCopy.shareToTeams({
        plain, html: htmlStr, canvas: cv, filename: "ops-nodes-down.png",
        button: btn, bar: fb, itemName: nodes.length + " down nodes", onDone: finish
      })
    });
    actions.append(sp);
  }
  const ul = document.createElement("ul");
  ul.className = "ancc-down-list";
  for (const n of nodes) {
    const li = document.createElement("li");
    const st = document.createElement("strong");
    st.textContent = n.name + (n.ip ? " (" + n.ip + ")" : "");
    li.appendChild(st);
    const meta = [n.svc, n.site].filter(Boolean).join(" · ");
    if (meta) {
      const sp = document.createElement("span");
      sp.className = "muted";
      sp.textContent = " — " + meta;
      li.appendChild(sp);
    }
    if (n.affected_vms && n.affected_vms.length) {
      const vd = document.createElement("div");
      vd.className = "ancc-down-vms";
      vd.textContent = "Affected VMs (" + n.affected_vms.length + "): " + n.affected_vms.slice(0, 8).map((v) => v.name + (v.ha_restarted ? " [HA restarted]" : "")).join(", ");
      li.appendChild(vd);
    }
    ul.appendChild(li);
  }
  box.appendChild(head); box.appendChild(sub); box.appendChild(actions); box.appendChild(fb); box.appendChild(cv); box.appendChild(ul);
  ov.appendChild(box);
  ov.hidden = false;
  ov.onclick = (ev) => { if (ev.target === ov) ov.hidden = true; };
};

function escapeHtml(s) {
  return String(s || "").replace(/[&<>"]/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
}

function reportAreaSlug(s) {
  return String(s || "").trim().toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");
}

function requestedReportArea() {
  const hash = String(location.hash || "").replace(/^#/, "");
  if (hash) {
    const parts = hash.split("&");
    for (const part of parts) {
      const m = /^area=(.+)$/i.exec(part);
      if (m) {
        try { return reportAreaSlug(decodeURIComponent(m[1])); } catch { return reportAreaSlug(m[1]); }
      }
    }
  }
  try {
    const q = new URLSearchParams(location.search || "").get("area");
    if (q) return reportAreaSlug(q);
  } catch {}
  return "";
}

function reportDirectText(node) {
  if (!node) return "";
  let out = "";
  for (const child of node.childNodes) {
    if (child.nodeType === 3) out += child.textContent;
  }
  return out.trim();
}

function findReportArea(slug) {
  if (!slug) return null;
  const byId = $("area-" + slug);
  if (byId && (byId.classList.contains("area") || byId.hasAttribute("data-area"))) {
    const tab = byId.getAttribute("data-tab");
    return {target: byId, radioId: tab ? "t" + tab : ""};
  }
  if (typeof CSS !== "undefined" && CSS.escape) {
    const byAttr = document.querySelector('section.area[data-area="' + CSS.escape(slug) + '"]');
    if (byAttr) {
      const tab = byAttr.getAttribute("data-tab");
      return {target: byAttr, radioId: tab ? "t" + tab : ""};
    }
  }
  for (const sec of document.querySelectorAll("section.area")) {
    const heading = sec.querySelector("header h2, h2");
    if (heading && reportAreaSlug(reportDirectText(heading)) === slug) {
      const tab = sec.getAttribute("data-tab");
      return {target: sec, radioId: tab ? "t" + tab : ""};
    }
  }
  for (const lbl of document.querySelectorAll('.tabs label[for^="t"], .bar label[for^="t"]')) {
    const forId = lbl.getAttribute("for") || "";
    if (!forId || forId === "t0") continue;
    if (reportAreaSlug(reportDirectText(lbl)) === slug) {
      const num = forId.slice(1);
      const sec = document.querySelector('section.area.a' + num + ', section.area[data-tab="' + num + '"]');
      const row = sec || document.querySelector('.list .r.a' + num) || document.querySelector('.list');
      return row ? {target: row, radioId: forId} : null;
    }
  }
  return null;
}

let reportAreaMark = null;
let reportAreaTimer = 0;

function focusReportArea() {
  const slug = requestedReportArea();
  if (!slug) return;
  const hit = findReportArea(slug);
  if (!hit || !hit.target) return;
  if (hit.radioId) {
    const radio = $(hit.radioId);
    if (radio && radio.tagName === "INPUT" && radio.type === "radio") {
      radio.checked = true;
      radio.dispatchEvent(new Event("change", {bubbles: true}));
    }
  }
  if (hit.target.tagName === "DETAILS") hit.target.open = true;
  let anc = hit.target.parentElement;
  while (anc) {
    if (anc.tagName === "DETAILS") anc.open = true;
    anc = anc.parentElement;
  }
  const reduced = document.documentElement.classList.contains("motion-off") ||
    (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  if (typeof hit.target.scrollIntoView === "function") {
    hit.target.scrollIntoView({block: "start", behavior: reduced ? "auto" : "smooth"});
  }
  if (reportAreaMark && reportAreaMark !== hit.target) reportAreaMark.classList.remove("sa-area-target");
  if (reportAreaTimer) clearTimeout(reportAreaTimer);
  reportAreaMark = hit.target;
  hit.target.classList.add("sa-area-target");
  reportAreaTimer = setTimeout(() => {
    if (reportAreaMark) reportAreaMark.classList.remove("sa-area-target");
    reportAreaMark = null;
    reportAreaTimer = 0;
  }, 3500);
}

document.addEventListener("DOMContentLoaded", () => {
  if ($("portal-report-index")) {
    for (const summary of document.querySelectorAll("details.rr > summary, details.r > summary")) {
      const link = summary.querySelector("a[href]");
      if (!link) continue;
      const description = summary.querySelector(".rs") || link.parentElement.querySelector("div");
      // 1.162.4 gate: the subject up to its first ": " (a failed run's subject carries the raw error after it)
      const cut = (t) => String(t || "").split(/:\s/)[0].trim().slice(0, 120);
      link.after(window.SAPortalCopy.summaryButton("Reports", cut(link.textContent),
        description ? [cut(description.textContent)] : [], link.href));
    }
    focusReportArea();
    window.addEventListener("hashchange", focusReportArea);
    return;
  }
  const p = document.body.dataset.page;
  document.documentElement.classList.add("js-on");
  portalNavDropdowns();
  if (p === "admin") pageAccessEditor();
  if (p === "home" || p === "actions") homePage();
  if (p === "action") { actionPage(); hostPickers(); longLists(); pickList(); manyPage(); }
  if (p === "docs") {
    const heading = document.querySelector(".docs-reader header h2");
    if (heading) heading.after(window.SAPortalCopy.summaryButton("Docs", heading.textContent, []));
  }
  if (p === "jobs") jobsPage();
  if (p === "approvals") approvalsPage();
  liveBadges();
  keyboard();
  // 1.87.0: the first load's counts go up (after the page's own code put them in); then the page is settled - nothing comes in again
  for (const n of document.querySelectorAll("#ftiles .v, #agrid .grp > h2 .count, #jchips button")) countUp(n);
  setTimeout(() => document.documentElement.classList.add("settled"), 1200);
});

function pageAccessEditor() {
  const root = $("page-access");
  if (!root) return;
  const config = JSON.parse(root.dataset.config);
  const field = id => $("pa-" + id);
  const kinds = ["group", "person"];
  const saved = {};
  for (const page of config.pages) {
    saved[page.id] = {};
    for (const level of page.levels) {
      saved[page.id][level] = config.saved[page.id]?.[level] || {group: [], person: []};
    }
  }
  let rows = structuredClone(saved);
  let target;
  let checkTimer;
  let sequence = 0;

  function seeds(page, level) {
    return config.seeds[page.id]?.[level] || [];
  }

  function counts(page, level) {
    const groups = new Set(), people = new Set();
    for (const source of level === "View" ? page.levels.filter(l => l === "View" || l === "Edit") : [level]) {
      const row = rows[page.id][source];
      for (const name of [...row.group, ...seeds(page, source)]) groups.add(name.toUpperCase());
      for (const name of row.person) people.add(name.toUpperCase());
    }
    const parts = [];
    if (groups.size) parts.push(groups.size + (groups.size === 1 ? " group" : " groups"));
    if (people.size) parts.push(people.size + (people.size === 1 ? " person" : " people"));
    return parts.join(", ");
  }

  function openPicker(page, level, kind) {
    target = rows[page.id][level][kind];
    field("context").textContent = page.label + " · " + level;
    field("picktitle").textContent = "Add " + kind;
    field("fieldlabel").textContent = kind === "group" ? "AD group" : "Person’s card name";
    entry.dataset.kind = kind;
    if (kind === "group") entry.setAttribute("list", "pa-groups");
    else entry.removeAttribute("list");
    entry.value = "";
    entry.oninput();
    field("picker").showModal();
    entry.focus();
  }

  function levelRow(page, level) {
    const block = el("div", "levelblock"), line = el("div", "level"), state = el("div");
    const controls = el("div", "controls"), tokens = el("div", "tokens");
    const count = counts(page, level);
    block.dataset.level = level;
    state.append(el("span", "badgelevel", level), el("span", count ? "stateword on" : "stateword",
      count ? "On for " + count : "No grants"));
    line.append(state, controls);
    block.append(line, tokens);
    for (const kind of kinds) {
      const add = el("button", "", "+ Add " + kind);
      add.dataset.kind = kind;
      add.onclick = () => openPicker(page, level, kind);
      controls.append(add);
      const names = rows[page.id][level][kind];
      names.forEach((name, index) => {
        const remove = el("button", kind, name + " ×");
        remove.setAttribute("aria-label", "Remove " + kind + " " + name);
        remove.onclick = () => {
          names.splice(index, 1);
          render();
          root.querySelector('[data-page-id="' + page.id + '"] [data-level="' + level + '"] [data-kind="' + kind + '"]').focus();
        };
        tokens.append(remove);
      });
    }
    for (const group of seeds(page, level)) tokens.append(el("span", "seed", group + " · from settings"));
    if (level === "View" && page.levels.includes("Edit") && counts(page, "Edit")) {
      block.append(el("small", "inherit", "Includes grants from Edit"));
    } else if (level === "Hide") {
      block.append(el("small", "inherit", "Needs View. Changes the shared Hidden and ignored list."));
    }
    return block;
  }

  function check() {
    const cn = field("check").value.trim(), request = ++sequence;
    clearTimeout(checkTimer);
    field("results").replaceChildren();
    field("checking").textContent = cn ? "Checking saved settings…" : "Enter a card name to check access.";
    if (!cn) return;
    checkTimer = setTimeout(async () => {
      try {
        const response = await fetch(BASE + "api/admin/page-access?q=" + encodeURIComponent(cn), {cache: "no-store"});
        if (!response.ok) throw new Error();
        const grants = await response.json();
        if (sequence !== request) return;
        field("checking").textContent = "Saved grants";
        for (const page of config.pages) {
          const result = el("div", "result");
          result.append(el("strong", "", page.label));
          if (grants[page.id].blocked) {
            result.append(el("small", "", grants[page.id].blocked));
            field("results").append(result);
            continue;
          }
          if (!page.applied) result.append(el("small", "", page.legacy));
          for (const level of page.levels) {
            const reason = grants[page.id][level], verdict = el("div", "verdict");
            verdict.append(el("b", reason ? "yes" : "", level + (reason ? " · Yes" : page.applied ? " · No" : " · Default")),
              el("span", "", reason || "not granted"));
            result.append(verdict);
          }
          field("results").append(result);
        }
      } catch {
        if (sequence === request) field("checking").textContent = "Could not check access. Try again.";
      }
    }, 200);
  }

  function changed() {
    return config.pages.filter(page => JSON.stringify(rows[page.id]) !== JSON.stringify(saved[page.id]));
  }

  function render() {
    const groups = new Set(config.groups), people = new Set(config.people);
    const list = field("rows");
    list.replaceChildren();
    let category, on = 0;
    for (const page of config.pages) {
      if (page.category !== category) {
        category = page.category;
        const heading = el("h3", "category", category);
        const n = config.pages.filter(p => p.category === category).length;
        const unit = category === "Data rights" ? (n === 1 ? "right" : "rights") : (n === 1 ? "page" : "pages");
        heading.append(el("span", "", n + " " + unit));
        list.append(heading);
      }
      const article = el("article", "page");
      article.dataset.pageId = page.id;
      const heading = el("h3", "", page.label + " ");
      heading.append(el("span", page.applied ? "chip s-plan" : "chip n",
        page.applied ? "Applied" : "Not set - today's access"));
      article.append(heading);
      if (page.note) article.append(el("small", "page-note", page.note));
      if (!page.applied) article.append(el("small", "", page.legacy));
      for (const level of page.levels) {
        article.append(levelRow(page, level));
        for (const name of [...rows[page.id][level].group, ...seeds(page, level)]) groups.add(name);
        for (const name of rows[page.id][level].person) people.add(name);
      }
      list.append(article);
      if (page.applied) on++;
    }
    for (const [id, values] of [["groups", groups], ["people", people]]) {
      field(id).replaceChildren(...Array.from(values).sort().map(value => new Option(value, value)));
    }
    const dirty = changed().length > 0;
    field("counts").textContent = on + " applied · " + (config.pages.length - on) + " not set";
    field("save").disabled = !dirty;
    field("cancel").hidden = !dirty;
    field("status").textContent = dirty ? "Unsaved changes" : config.audit ? "Saved" : "Using defaults";
    field("audit").textContent = config.audit || "No saved changes";
  }

  const entry = field("entry");
  const matches = field("matches"), hint = field("pickhint");
  let searchTimer, searchId = 0;
  function resetSearch() {
    clearTimeout(searchTimer);
    searchId++;
    matches.replaceChildren();
  }
  field("picker").onclose = resetSearch;
  entry.oninput = () => {
    entry.setCustomValidity("");
    resetSearch();
    if (entry.dataset.kind === "group") {
      hint.textContent = "Choose a known Admin group or type its name.";
      return;
    }
    const q = entry.value.trim(), request = searchId;
    hint.textContent = "Search AD by name, account or email (2+ characters), or enter the exact card CN.";
    if (q.length < 2) return;
    searchTimer = setTimeout(async () => {
      hint.textContent = "Searching directory…";
      try {
        const response = await fetch(BASE + "api/admin/ad-search?q=" + encodeURIComponent(q), {cache: "no-store"});
        const data = await response.json();
        if (request !== searchId) return;
        if (!response.ok) {
          hint.textContent = data.error || "AD search failed. Enter the exact card CN.";
          return;
        }
        const people = (data.results || []).filter(x => x.target_type === "person" && x.cn);
        hint.textContent = people.length ? "Select a person, then Add." :
          (data.status || "No people found.") + " You can enter the exact card CN.";
        for (const person of people) {
          const pick = el("button", "person", [person.name, person.sam, person.cn].filter(Boolean).join(" · "));
          pick.type = "button";
          pick.onclick = () => {
            resetSearch();
            entry.value = person.cn;
            entry.dataset.picked = person.cn;   // gate 11: a CN picked from AD is kept exactly as AD has it
            entry.setCustomValidity("");
            hint.textContent = "Selected " + (person.name || person.cn);
            field("add").focus();
          };
          matches.append(pick);
        }
      } catch {
        if (request === searchId) hint.textContent = "AD search unavailable. Enter the exact card CN.";
      }
    }, 240);
  };
  field("pickform").onsubmit = event => {
    event.preventDefault();
    const name = entry.value.trim();
    if (!name || target.some(value => value.toUpperCase() === name.toUpperCase())) {
      entry.setCustomValidity(name ? "Already granted at this level." : "Enter a name.");
      entry.reportValidity();
      return;
    }
    const picked = entry.dataset.picked === name;
    delete entry.dataset.picked;
    target.push(entry.dataset.kind === "person" && !picked ? name.toUpperCase() : name);
    field("picker").close();
    render();
  };
  field("cancel").onclick = () => { rows = structuredClone(saved); render(); };
  field("save").onclick = () => {
    field("changes").textContent = "Apply the access changes for " + changed().map(page => page.label).join(", ") + "?";
    const first = changed().filter(page => !page.applied && page.levels.some(level =>
      (level === "View" || level === "Edit") && kinds.some(kind => rows[page.id][level][kind].length)));
    if (first.length) field("changes").textContent += " " + first.map(page => page.label).join(", ") +
      " — Applies now: only these people and portal admins.";
    field("confirm").showModal();
  };
  field("commit").onclick = () => {
    const grants = {};
    for (const page of config.pages) {
      const levels = Object.entries(rows[page.id]).filter(([, row]) => row.group.length || row.person.length);
      if (levels.length) grants[page.id] = Object.fromEntries(levels);
    }
    const form = field("submit");
    form.elements.pages.value = JSON.stringify(grants);
    form.requestSubmit();
  };
  for (const button of root.querySelectorAll(".dismiss")) button.onclick = () => button.closest("dialog").close();
  field("check").oninput = check;
  render();
  check();
}
