"""Read-only AAP inventory and server-rendered portal administration forms."""
import collections
import copy
import datetime
import difflib
import html
import json
import threading
import time
from urllib.parse import quote, urlencode

import portal_access as access
import portal_grants as grants_mod
from site_portal_filters import DEFAULT_SKIN, SKINS, templating

# 1.140.0: short captions for the Admin Appearance look picker cards (matches mock/admin-default-look.html)
LOOK_SUBTITLES = {
    "atlas": "Rounded tiles",
    "contour-lite": "Fine contours",
    "metro-atlas": "Modular grid",
    "metro-calm": "Muted tiles",
    "metro-wall": "Large figures",
    "metro": "Color tiles",
    "atlas-clean": "Clean surfaces",
    "atlas-night": "Deep contrast",
    "strata": "Layered panels",
}
LOOK_NAMES = {k: title for k, title, _cue in SKINS}


def _grant_audit_pill(rec):
    act = rec.get("action") or rec.get("event") or ""
    if act == "granted":
        roles_txt = ", ".join(grants_mod.ROLE_LABELS.get(r, r) for r in (rec.get("roles") or ()))
        exp = ("until " + rec["until"]) if rec.get("until") else grants_mod.EXPIRY_LABELS.get(rec.get("expiry") or "none", rec.get("expiry") or "")
        where = " \u00b7 %d item%s" % (len(rec.get("templates") or ()), "" if len(rec.get("templates") or ()) == 1 else "s") if rec.get("scope") == "templates" else ""
        return "ok", "+ %s (%s)%s" % (roles_txt, exp, where)
    if act == "removed":
        roles_txt = ", ".join(grants_mod.ROLE_LABELS.get(r, r) for r in (rec.get("roles") or ()))
        return "warn", "\u2212 %s" % roles_txt
    if act == "expired":
        return "", "\u23f1 Expired"
    if act == "changed":
        return "warn", "\u270e Changed"
    return "", act


def _templates_text(templates, limit=6):
    """'A (Run), B (Run + Approve)' - a template grant's templates in words."""
    parts = []
    for t in templates or ():
        if not isinstance(t, dict):
            continue
        what = " + ".join(w for w, on in (("View", t.get("view")), ("Run", t.get("run")), ("Approve", t.get("approve")), ("Edit", t.get("edit")), ("Pin", t.get("pin")), ("Hide", t.get("hide")), ("Sources", t.get("sources"))) if on)
        parts.append("%s (%s)" % (t.get("name") or t.get("key") or "?", what or "nothing"))
    more = len(parts) - limit
    return ", ".join(parts[:limit]) + (" +%d more" % more if more > 0 else "")


def _grant_audit_detail(rec):
    act = rec.get("action") or ""
    scope = ""
    if rec.get("scope") == "templates":
        scope = " — only on: %s" % _templates_text(rec.get("templates"))
        if act == "changed" and isinstance(rec.get("dropped"), dict):
            d = rec["dropped"]
            return "%s — %s taken off %s (%s)%s" % (rec.get("display_name") or rec.get("subject") or "",
                                                        grants_mod.ROLE_LABELS.get(d.get("role"), d.get("role") or ""),
                                                        d.get("name") or d.get("key") or "", rec.get("reason") or "", scope)
    if rec.get("until"):
        scope += " — until %s" % rec["until"]
    if act == "expired":
        roles_txt = ", ".join(grants_mod.ROLE_LABELS.get(r, r) for r in (rec.get("roles") or ()))
        exp = grants_mod.EXPIRY_LABELS.get(rec.get("expiry") or "none", rec.get("expiry") or "")
        return "%s \u2014 %s (%s) grant ended (%s)%s" % (rec.get("display_name") or rec.get("subject") or "", roles_txt, exp, rec.get("reason") or "", scope)
    return "%s \u2014 %s%s" % (rec.get("display_name") or rec.get("subject") or "", rec.get("reason") or "", scope)


# ---- 1.159.0: per-template people (Access tab: "Only these templates", the person sheet; Template access: who can run it)
SRC_CLS = {"yml": "acc-src yml", "grp": "acc-src grp", "per": "acc-src per", "who": "acc-src who", "wide": "acc-src",
           "stale": "acc-src stale"}


def _area_of(cfg, row):
    """A template's area: its portal-area: label (as the Actions page groups it), else Other."""
    la = getattr(cfg, "label_area", "") or ""
    return next((v[len(la):].strip() for v in sorted(row.get("labels") or ()) if la and v.startswith(la) and v[len(la):].strip()), "Other")


def _until_text(g, now):
    if g.get("expires_at_ts") is None:
        return "none", ""
    rem, soon = grants_mod.format_remaining(g.get("expires_at_ts"), now)
    return (g.get("until") or grants_mod._human_utc(g.get("expires_at") or "")[:16]), ("soon" if soon else "") + "|" + rem


def _gives(t):
    return " + ".join(w for w, on in (("View", t.get("view")), ("Run", t.get("run")), ("Approve", t.get("approve")), ("Edit", t.get("edit")), ("Pin", t.get("pin")), ("Hide", t.get("hide")), ("Sources", t.get("sources"))) if on)


def _src(kind, text, title=""):
    return '<span class="%s"%s>%s</span>' % (SRC_CLS.get(kind, "acc-src"), (' title="%s"' % e(title)) if title else "", e(text))


def _named_list(seq):
    vals = seq.named() if hasattr(seq, "named") else (list(seq) if seq else [])
    return [v for v in vals if v and v != "__portal_nobody__"]


def who_can_run_rows(cfg, key, row, intent, tgrants, pgrants, actions, now):
    """Every source that lets someone run (or approve) this template: all.yml defaults, its own groups, template grants
    (people and groups), portal-wide grants and an actions.yml who list. Read-only (the template card, the sheet)."""
    out = []
    approval = bool(row.get("workflow") and row.get("approval"))
    kind = "workflow" if key.startswith("wf_") else "job"
    who_actions = [a for a in (actions or {}).values()
                   if (a.get("aap") or {}) == {"type": kind, "name": row["name"]} and isinstance(a.get("who"), list)]
    if who_actions:
        for a in who_actions:
            for p in a["who"]:
                out.append((p, "Card CN", _src("who", "actions.yml who list"), "-", "Run"))
    else:
        for g in getattr(cfg, "requester_groups", None) or ():
            out.append((g, "AD group", _src("yml", "all.yml default"), "-", "Run (every template)"))
        for p in _named_list(getattr(cfg, "requesters", None)):
            out.append((p, "Card CN", _src("yml", "all.yml portal_runners"), "-", "Run (every template)"))
        if not getattr(cfg, "requester_groups", None) and not _named_list(getattr(cfg, "requesters", None)):
            out.append(("Anyone who may view", "both run lists are empty", _src("yml", "all.yml open default"), "-", "Run (every template)"))
    if approval:
        for g in getattr(cfg, "approver_groups", None) or ():
            out.append((g, "AD group", _src("yml", "all.yml default"), "-", "Approve (every workflow)"))
        for p in _named_list(getattr(cfg, "approvers", None)):
            out.append((p, "Card CN", _src("yml", "all.yml portal_approvers"), "-", "Approve (every workflow)"))
    for field, what in (("run_groups", "Run"), ("approve_groups", "Approve")):
        for g in (intent or {}).get(field) or ():
            out.append((g, "AD group of this template", _src("grp", "template group"), "-", what))
    for g in tgrants or ():
        for t in g.get("templates") or ():
            if t.get("key") != key:
                continue
            stale = t.get("name") != row["name"]
            until, _ = _until_text(g, now)
            label = grants_mod.account_label_for(g["account_kind"], g.get("member_count"))
            src = (_src("stale", "stale - adds nobody", "Saved for %s; AAP now names it %s" % (t.get("name"), row["name"])) if stale
                   else _src("per", "group" if g["target_type"] == "group" else "person"))
            out.append((g["display_name"], "%s · by %s" % (label, g.get("granted_by") or "?"), src, until, _gives(t)))
    for g in pgrants or ():
        roles = [r for r in g.get("roles") or () if r in ("run", "approve") and (r == "run" or approval)]
        if not roles or (who_actions and roles == ["run"]):
            continue
        until, _ = _until_text(g, now)
        gives = " + ".join("%s (every %s)" % (grants_mod.ROLE_LABELS[r], "template" if r == "run" else "workflow") for r in roles)
        out.append((g["display_name"], grants_mod.account_label_for(g["account_kind"], g.get("member_count")), _src("wide", "portal-wide"),
                    until, gives))
    return out, bool(who_actions)


def who_can_run_table(rows, who_list, limit=40):
    body = "".join('<tr><td><span class="nm" title="%s">%s</span><span class="sb" title="%s">%s</span></td><td>%s</td>'
                   '<td class="mono acc-nowrap">%s</td><td class="acc-wr">%s</td></tr>' % (e(w), e(w), e(sub), e(sub), src, e(until), e(gives))
                   for w, sub, src, until, gives in rows[:limit])
    if len(rows) > limit:
        body += '<tr><td colspan="4" class="acc-muted">+%d more</td></tr>' % (len(rows) - limit)
    if not body:
        body = '<tr><td colspan="4" class="acc-muted">Nobody: no default, group or grant gives this template.</td></tr>'
    return ('<div class="acc-tw"><table class="acc-t acc-who-t"><colgroup><col class="c-who"><col class="c-src"><col class="c-until">'
            '<col class="c-gives"></colgroup><thead><tr><th>Who</th><th>Comes from</th><th>Until</th><th>Gives</th></tr></thead>'
            '<tbody>%s</tbody></table></div><p class="acc-cap">%s</p>' % (
                body, "This action has an actions.yml <span class=\"mono\">who</span> list: only that list, the template&rsquo;s groups "
                "and template grants count here - a portal-wide Run does not." if who_list else
                "Grants add to all.yml. Edit individual rights in Access."))


def access_model(portal, cn, rows, doc, state):
    cfg = portal.cfg
    pages = doc.get("portal_page_access", {})
    subjects = {}

    def subject(kind, name, grant=None):
        g = grant or {}
        guid = g.get("object_guid", "")
        ident = (kind, guid or name.casefold())
        if ident not in subjects:
            subjects[ident] = dict(target_type=kind, name=g.get("display_name") or name, cn=g.get("cn") or name,
                                   sam=g.get("sam") or name, dn=g.get("dn", ""), object_guid=guid,
                                   edipi=access.account_card(g) if g else grants_mod.extract_edipi(name),
                                   member_count=g.get("member_count"), account_kind=g.get("account_kind"),
                                   is_self=(name.casefold() == cn.casefold() or bool(g and grants_mod.is_self_target(
                                       cfg, cn, g, check_ad=False))), direct={}, inherited=[], until="")
        result = subjects[ident]
        until = g.get("expires_at")
        if until and (not result["until"] or until < result["until"]):
            result["until"] = until
        return result

    for g in grants_mod.baseline_entries(cfg):
        subject(g["target_type"], g["subject"])["inherited"].append(["*", g["roles"], "all.yml (" + g["var_name"] + ")"])
    for g in state["grants"]:
        target = subject(g["target_type"], g["subject"], g)
        target["inherited"].append(["*", g["roles"], "whole portal"])
        target.setdefault("whole", []).append(dict(id=g["id"], roles=g["roles"]))
    for g in state["template_grants"]:
        for t in g["templates"]:
            key = t["key"]
            if not key.startswith("page_") and (g.get("controller") != grants_mod.controller_of(cfg)
                                                 or rows.get(key, {}).get("name") != t["name"]):
                continue
            target = subject(g["target_type"], g["subject"], g)
            for role in ("view", "run", "approve", "edit", "pin", "hide", "sources"):
                if t.get(role):
                    target["direct"].setdefault(key + "/" + role, []).append(g["id"])

    templates = []
    for key, row in sorted(rows.items(), key=lambda pair: pair[1]["name"].casefold()):
        who = [a["who"] for a in getattr(portal, "actions", {}).values() if isinstance(a.get("who"), list)
               and (a.get("aap") or {}).get("name") == row["name"]]
        templates.append(dict(key=key, name=row["name"], area=_area_of(cfg, row), approval=row["approval"], who=bool(who)))
        for people in who:
            for name in people:
                subject("person", name)["inherited"].append([key, ["run"], "actions.yml"])
        saved = doc["portal_template_access"].get(key, {})
        if saved.get("template") == row["name"]:
            for field in access.GROUP_FIELDS:
                for name in saved[field]:
                    subject("group", name)["direct"][key + "/" + field.split("_")[0]] = ["legacy:" + name]

    page_rows = []
    for key, page in access.PAGES.items():
        page_key = "page_" + key
        blocked = pages.get(key, {}).get("blocked", [])
        for b in blocked:
            subject("person", b["cn"], b)
        page_rows.append(dict(key=page_key, label=page["label"], menu=page["category"], note=page.get("note", ""),
                              edit="Edit" in page["levels"],
                              levels=[lvl.lower() for lvl in page["levels"]],
                              mode=access.page_mode(cfg, key, pages), blocked={b["edipi"]: b["object_guid"] for b in blocked}))
        for level in page["levels"]:
            for kind, names in pages.get(key, {}).get(level, {}).items():
                for name in names:
                    subject(kind, name)["direct"][page_key + "/" + level.lower()] = ["legacy:" + name]
            for name in cfg.page_seeds.get(key, {}).get(level, []):
                subject("group", name)["inherited"].append([page_key, [level.lower()], "all.yml"])
    grants_mod.cached_memberships(cfg, subjects.values())
    for s in subjects.values():
        s["until"] = _req_when(s["until"], cfg)                # shown as is: site time, not the stored stamp
    return dict(templates=templates, pages=page_rows, subjects=list(subjects.values()), path=cfg.path,
                self_grant=cfg.access_allow_self_grant, actor=cn, open_run=not cfg.requesters and not cfg.requester_groups,
                open_view=not cfg.readers_restricted)


def _req_when(iso, cfg):
    try:
        dt = datetime.datetime.fromisoformat(str(iso or "").replace("Z", "+00:00"))
        tz = getattr(cfg, "tz", None) or datetime.timezone.utc
        local = dt.astimezone(tz)
        return "%s %s" % (local.strftime("%Y-%m-%d %H:%M"), getattr(cfg, "tz_name", "") or local.tzname() or "UTC")
    except (TypeError, ValueError):
        return str(iso or "")


def _grant_screen_href(cfg, req):
    kind = req.get("item_kind") or ""
    key = str(req.get("item_key") or "")
    label = str(req.get("item_label") or "")
    if kind == "page":
        base_key = key.split(":", 1)[0]
        pkey = base_key if base_key.startswith("page_") else "page_" + base_key
        return "?tab=grants&tpl=" + quote(pkey, safe="")
    # Template request: match by action key or template name if known
    if key.startswith("tpl:"):
        return "?tab=grants"
    return "?tab=grants&tpl=" + quote(key or label, safe="")


def access_requests_section(portal, cn, fields):
    cfg = portal.cfg
    req_store = getattr(portal, "access_requests", None)
    if req_store is None:
        return ""
    try:
        all_reqs = req_store.list_all(limit=200)
    except Exception:
        return ('<section class="card panel acc-reqs" id="access-requests">'
                '<h2>Access requests</h2>'
                '<p class="note warn">Access request inbox is unavailable. Check database grants for portal_access_requests.</p>'
                '</section>')
    open_reqs = [r for r in all_reqs if r.get("status") == "open"]
    closed_reqs = [r for r in all_reqs if r.get("status") != "open"]

    def row_html(r, is_open):
        kind_lbl = "Page" if r.get("item_kind") == "page" else "Template"
        st_cls = "s-warning" if r.get("status") == "open" else ("s-ok" if r.get("status") == "done" else "s-critical")
        st_lbl = {"open": "Open", "done": "Done", "declined": "Declined"}.get(r.get("status"), r.get("status"))
        reason_html = e(r.get("reason") or "—")
        if is_open:
            acts = (
                '<div class="acc-req-acts">'
                '<a class="btn sm" href="%s">Open grant screen</a>'
                '<form method="post" class="acc-req-form">%s%s%s'
                '<input type="text" name="note" maxlength="300" placeholder="Optional note" aria-label="Decision note">'
                '<button class="btn sm" type="submit" name="decision" value="done">Mark done</button>'
                '<button class="btn sm" type="submit" name="decision" value="declined">Decline</button>'
                '</form></div>'
                % (e(_grant_screen_href(cfg, r)), fields, hidden("op", "access-req-decide"), hidden("req_id", r["id"]))
            )
        else:
            note = ('<div class="hint">%s</div>' % e(r["decision_note"])) if r.get("decision_note") else ""
            acts = '<span class="chip %s">%s</span> <span class="hint">%s · %s</span>%s' % (
                st_cls, e(st_lbl), e(r.get("decided_by") or ""), e(_req_when(r.get("decided_at"), cfg)), note)
        return ('<tr><td class="mono">%s</td><td><span class="chip">%s</span> %s</td>'
                '<td>%s</td><td class="acc-req-reason">%s</td><td>%s</td></tr>'
                % (e(r.get("requester_cn")), e(kind_lbl), e(r.get("item_label")),
                   e(_req_when(r.get("created_at"), cfg)), reason_html, acts))

    open_body = (
        '<div class="acc-req-tw"><table class="acc-req-tbl"><thead><tr>'
        '<th>Who</th><th>What</th><th>When</th><th>Reason</th><th>Actions</th>'
        '</tr></thead><tbody>%s</tbody></table></div>'
        % "".join(row_html(r, True) for r in open_reqs)
        if open_reqs else '<p class="hint">No open access requests.</p>'
    )
    closed_html = ""
    if closed_reqs:
        closed_html = (
            '<details class="acc-req-closed"><summary>Completed &amp; declined (%d)</summary>'
            '<div class="acc-req-tw"><table class="acc-req-tbl"><thead><tr>'
            '<th>Who</th><th>What</th><th>When</th><th>Reason</th><th>Decision</th>'
            '</tr></thead><tbody>%s</tbody></table></div></details>'
            % (len(closed_reqs), "".join(row_html(r, False) for r in closed_reqs[:50]))
        )
    return (
        '<section class="card panel acc-reqs" id="access-requests" aria-label="Access requests">'
        '<div class="acc-req-hd"><h2>Access requests <span class="chip%s">%d open</span></h2>'
        '<p class="hint">Requests never grant access themselves. Use Open grant screen to review and grant, then mark done or decline.</p></div>'
        '%s%s</section>'
        % (" s-warning" if open_reqs else "", len(open_reqs), open_body, closed_html)
    )


def grants_tab(portal, cn, query, rows, doc, fields):
    cfg = portal.cfg
    store = cfg.grant_store
    if not store:
        return '<p class="note bad">Portal grant storage is not available.</p>'
    state = store.read()
    data = access_model(portal, cn, rows, doc, state)
    banner = '<p class="note warn">%s</p>' % e(state["warning"]) if state["warning"] else ""
    if query.get("err") == "not-saved":
        banner += '<p class="note bad" role="alert">Not saved - check again. Reloaded grants from disk.</p>'
    if query.get("msg") == "req-done":
        banner += '<p class="note ok">Access request marked done (no grant was changed by this action).</p>'
    elif query.get("msg") == "req-declined":
        banner += '<p class="note ok">Access request declined.</p>'
    elif query.get("msg") == "req-missing":
        banner += '<p class="note warn">Access request was already handled or not found.</p>'
    if query.get("msg") in ("grant-add", "grant-add-self-warn", "grant-sheet", "grant-sheet-self-warn", "grant-remove"):
        banner += ('<p class="note warn">Warning: Self-grant is off. These rights do not apply to you.</p>'
                   if query["msg"].endswith("self-warn") else '<p class="note ok">Access saved. See Activity for details.</p>')
    policy = " · ".join("%s %s" % (key, "on" if value["effective"] else "off") for key, value in store.policy_state(cfg).items())
    check = ""
    if query.get("msg") == "grant-add-check-warn":
        banner += '<p class="note warn">Saved. AD group membership could not be verified.</p>'
    if query.get("eff"):
        eff = check_person(cfg, query["eff"], cn)
        check = "<p>%s</p>" % e(eff["summary"]) + "".join(
            "<p><b>%s · %s</b> %s</p>" % (e(r["label"]), "Allowed" if r["allowed"] else "Denied", e(r["why"])) for r in eff["roles"])
        check += "".join("<p><b>%s</b> · %s</p>" % (e(label), e(message)) for label, message in eff["blocked_pages"].items())
    reqs_html = access_requests_section(portal, cn, fields)
    return (banner + reqs_html + '<div class="acx-root" id="acx-app" data-model="%s"></div>'
            '<form hidden id="access-save" method="post">%s%s%s</form>'
            '<details class="card panel"%s><summary>Check a person · Why can’t X approve?</summary>'
            '<form method="get">%s<input type="search" name="eff" aria-label="Check effective access" value="%s" required>'
            '<button>Check access</button></form>%s</details>'
            '<p class="hint">Deploy policy · %s · read-only (set in all.yml + Site portal - deploy)</p>' %
            (e(json.dumps(data)), fields, hidden("op", "access-save"), hidden("revision_grants", state["saves"]),
             " open" if check else "", hidden("tab", "grants"), e(query.get("eff", "")), check, e(policy)))


def check_person(cfg, query, cn, skip_limiter=False):
    eff = grants_mod.effective_access(cfg, query, actor_cn=cn, skip_limiter=skip_limiter)
    person = eff["person"]
    card = query if grants_mod.extract_edipi(query) else person["cn"]
    if not grants_mod.extract_edipi(card) and person["object_guid"]:
        rows = cfg._page_policy()[0] or {}
        card = next((b["edipi"] for row in rows.values() for b in row.get("blocked", [])
                     if b["object_guid"] == person["object_guid"]), "")
    eff["blocked_pages"] = {}
    for key, page in access.PAGES.items():
        message = access.block_message(cfg, card, key)
        if message:
            eff["blocked_pages"][page["label"]] = message
    return eff


def grant_activity(store):
    if not store:
        return ""
    audit_rows = store.audit.read(limit=100)
    au_items = []
    for rec in audit_rows:
        p_cls, p_txt = _grant_audit_pill(rec)
        is_blk = rec.get("action") == "blocked"
        sg_chip = ' <span class="chip warn">self-grant</span>' if (rec.get("self_grant") and not is_blk) else ""
        au_items.append(
            '<div class="acc-au-item%s">'
            '<div class="mono acc-muted">%s</div>'
            '<div><span class="chip %s">%s</span>%s</div>'
            '<div class="mono acc-au-actor">%s</div>'
            '<div class="acc-au-detail">%s</div>'
            '</div>' % (
                " blk" if is_blk else "",
                e(grants_mod._human_utc(rec.get("at") or "")),
                e(p_cls),
                e(p_txt),
                sg_chip,
                e(rec.get("actor") or "SYSTEM"),
                e(_grant_audit_detail(rec)),
            )
        )
    if not au_items:
        au_items.append('<div class="acc-au-empty">No portal grant changes recorded yet.</div>')

    return (
        '<section class="card acc-audit-card" aria-label="Audit log of access changes">'
        '<div class="acc-sec-head">'
        '<h2>Audit Log of Access Changes <span class="chip" id="acc-au-cnt">%d %s</span></h2>'
        '<p>Append-only record of every grant, removal, and SYSTEM expiry (for human review only; portal-grants.json is the sole grant source).</p>'
        '</div>'
        '<div class="acc-au-grid">%s</div>'
        '</section>' % (
            len(audit_rows),
            "entry" if len(audit_rows) == 1 else "entries",
            "".join(au_items),
        )
    )


def look_time_utc(iso):
    if not iso:
        return ""
    try:
        t = time.strptime(str(iso)[:19], "%Y-%m-%dT%H:%M:%S")
        return time.strftime("%d %b %Y, %H:%M UTC", t)
    except ValueError:
        return str(iso)


def appearance_tab(cfg, token, query):
    """1.140.0: Admin section to set the site's default portal look live without redeploy."""
    store = getattr(cfg, "look_store", None)
    if store is not None:
        state, warning = store.read()
        rev = store.revision(state, warning)
    else:
        cur = getattr(cfg, "skin", DEFAULT_SKIN)
        state = {"look": cur, "previous": None, "changed_by": "", "changed_at": "", "saves": 0}
        warning = ""
        rev = access.LookStore.revision(state, warning)
    current = state["look"] if state.get("look") in LOOK_NAMES else DEFAULT_SKIN
    previous = state.get("previous") if state.get("previous") in LOOK_NAMES else None
    cur_name = LOOK_NAMES[current]
    prev_name = LOOK_NAMES[previous] if previous else ""
    portal_title = getattr(cfg, "title", "Site Portal") or "Site Portal"
    wall_title = getattr(cfg, "wall_title", "Ops center") or "Ops center"
    who, at = state.get("changed_by") or "", state.get("changed_at") or ""
    audit_text = ("%s \u00b7 %s" % (who, look_time_utc(at))) if (who and at) else "From deploy (portal_look)"
    saved = query.get("look_saved", "")
    if saved == "applied":
        msg = "%s applied as the site default." % cur_name
    elif saved == "restored":
        msg = "%s restored as the site default." % cur_name
    else:
        msg = "This is the current site default."
    cards = []
    options = []
    for key, title, _cue in SKINS:
        detail = LOOK_SUBTITLES.get(key, "")
        sub = "\u2713 Current default" if key == current else detail
        pressed = "true" if key == current else "false"
        cards.append(
            '<button type="button" class="look-card" data-look-key="%s" data-look-name="%s" data-look-detail="%s" aria-pressed="%s">'
            '<span aria-hidden="true" class="look-mini" data-preview-skin="%s"><i></i><i></i><i></i></span>'
            '<span><strong>%s</strong><small>%s</small></span></button>'
            % (e(key), e(title), e(detail), pressed, e(key), e(title), e(sub)))
        options.append('<option value="%s"%s>%s</option>' % (e(key), " selected" if key == current else "", e(title)))
    form_fields = hidden("portal-token", token) + hidden("look_revision", rev)
    undo_attrs = (' title="Restore %s"' % e(prev_name)) if previous else ' disabled title="Apply a change to enable undo"'
    warn_html = '<p class="note warn" role="alert">%s</p>' % e(warning) if warning else ""
    start = ('<form method="post" class="card panel">%s<label>First page <select name="first">'
             '<option value="actions">Actions</option><option value="start"%s>Start (To fix)</option></select></label> '
             '<button name="op" value="start-page">Save first page</button></form>'
             % (form_fields, " selected" if state.get("start_page") else ""))
    return start + (
        '<div class="look-app" data-current-look="%s" data-portal-name="%s">%s'
        '<div class="look-intro"><p class="look-kicker">Admin / Appearance</p>'
        '<h2>Default portal look</h2>'
        '<p class="look-desc">Choose the look visitors see when they open the %s portal.</p></div>'
        '<section class="card look-current" aria-label="Current site default">'
        '<span class="look-symbol" aria-hidden="true">&#9638;</span>'
        '<div class="look-cur-body"><div class="look-micro">Current site default</div><strong id="look-current">%s</strong></div>'
        '<span class="look-badge">&#10003; Live</span>'
        '<div class="look-stamp"><div class="look-micro">Last changed</div><span id="look-audit" class="look-sub">%s</span></div>'
        '</section>'
        '<div class="look-workspace">'
        '<section class="look-col"><h3>Portal looks</h3>'
        '<div class="look-picker" id="look-picker" role="group" aria-label="Choose a look to preview">%s</div></section>'
        '<section class="look-preview"><h3>Live preview</h3>'
        '<div class="card look-preview-card">'
        '<div class="look-preview-head"><strong id="look-preview-name">%s</strong><span class="look-micro">Portal home</span></div>'
        '<div id="look-stage" class="look-stage" data-preview-skin="%s">'
        '<div class="look-screen"><div class="look-screenbar"><span>&#9638; &nbsp; %s</span><span>%s</span></div>'
        '<div class="look-screenbody"><h4>%s</h4><div class="look-tiles">'
        '<div class="look-tile"><span>Network</span><b>18 ms</b><small>&#10003; Within limit</small></div>'
        '<div class="look-tile"><span>Storage</span><b>82%%</b><small>&#9651; Warning</small></div>'
        '</div></div></div></div>'
        '<div class="look-apply"><p id="look-message" role="status" aria-live="polite">%s</p>'
        '<form method="post" class="look-form" id="look-form">%s'
        '<input type="hidden" name="look" id="look-value" value="%s">'
        '<div class="look-buttons">'
        '<button class="pri" type="submit" id="look-apply" name="op" value="default-look" disabled>Apply default</button>'
        '<button type="submit" id="look-undo" name="op" value="undo-default-look"%s>Undo</button>'
        '</div>'
        '<noscript><div class="look-noscript"><label>Default look <select name="look">%s</select></label>'
        '<button class="pri" type="submit" name="op" value="default-look">Save default</button></div></noscript>'
        '</form></div></div>'
        '<p class="look-notice"><strong>Browser preference wins.</strong> A visitor&#8217;s saved look takes priority over the site default. '
        'Applying a new default takes effect immediately, without a redeploy.</p>'
        '</section></div></div>'
        % (e(current), e(portal_title), warn_html, e(portal_title), e(cur_name), e(audit_text),
           "".join(cards), e(cur_name), e(current), e(portal_title), e(portal_title), e(wall_title),
           e(msg), form_fields, e(current), undo_attrs, "".join(options)))


def e(value):
    return html.escape(str(value).encode("utf-8", "replace").decode(), quote=True)


def hidden(name, value):
    return '<input type="hidden" name="%s" value="%s">' % (e(name), e(value))


def glyph(name):
    return '<svg class="card-glyph" aria-hidden="true"><use href="#i-%s"/></svg>' % e(name)


def when(stamp):
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(stamp)) if stamp else "Awaiting first read"


# 1.135.2 (display only): describe the age of the last good AAP read.
def not_current(error, mono, at, every):
    age = time.monotonic() - mono if mono is not None else 0
    reason = error or ("read %d min ago" % (age // 60) if age > every else "")
    return "Not current - last read %s: %s" % (when(at) if at else "never", reason) if reason else ""


def workflow_warnings(templates, nodes):
    names = {r["id"]: r["name"] for r in templates if isinstance(r, dict) and type(r.get("id")) is int
             and isinstance(r.get("name"), str) and r["name"].strip()}
    known_types = {"job", "project_update", "inventory_update", "workflow_job", "workflow_approval", "system_job", "ad_hoc_command"}
    affected, warnings = set(), []
    unmatched = False
    count = 0
    for node in nodes:
        parent = None
        detail = "a node AAP sent without its workflow"
        if isinstance(node, dict):
            sf = node.get("summary_fields")
            ujt = sf.get("unified_job_template") if isinstance(sf, dict) else None
            kind = ujt.get("unified_job_type") if isinstance(ujt, dict) else None
            parent = node.get("workflow_job_template")
            if isinstance(kind, str) and kind in known_types:
                if kind != "workflow_approval" or (type(parent) is int and parent in names):
                    continue
            elif isinstance(parent, str) and len(parent) <= 18 and parent.isdecimal():
                parent = int(parent)
            node_id = node.get("id")
            if type(node_id) is not int:
                node_id = node.get("unified_job_template")
            detail = "node %d" % node_id if type(node_id) is int else "a node without an id"
            if type(parent) is int and parent not in names:
                detail += " (workflow %d not in the named workflow list)" % parent
            elif type(parent) is not int:
                detail += " (its workflow not identified)"
        matched = type(parent) is int and parent in names
        if matched:
            affected.add(parent)
        else:
            unmatched = True
        if count < 20:
            warnings.append("%s: %s" % (names[parent], detail) if matched else detail)
        count += 1
    if count > 20:
        warnings.append("+%d more" % (count - 20))
    return affected, unmatched, warnings


class Catalog:
    """All templates visible to the account, independently of the filtered launch catalog."""
    def __init__(self, aap, cfg):
        self.aap, self.cfg = aap, cfg
        self.lock = threading.Lock()
        self.rows, self.error, self.at, self.attempt = {}, "", 0, 0
        self.warnings = []
        self.mono = None                    # director B: when the last whole read was made, by the monotonic clock (its age)

    def list(self, path):
        rows, error = self.aap._paged(path + ("&" if "?" in path else "?") + "page_size=200")
        if error:
            raise ValueError(error)
        return rows

    def snapshot(self):
        """(rows, error, mono) as one consistent set (Neon r2 #13: never a torn read)"""
        with self.lock:
            return self.rows, self.error, self.mono

    def state(self):
        # 1.135.2 (display only): include both clocks in the page's snapshot.
        with self.lock:
            return self.rows, self.error, self.at, self.mono, self.warnings

    def read(self, force=False):
        with self.lock:
            if force or not self.attempt or time.monotonic() - self.attempt >= min(self.cfg.discover_seconds, 900):
                self.attempt = start = time.monotonic()
                try:
                    rows, warnings = self.inventory()
                except Exception as exc:  # pylint: disable=broad-except  - an odd AAP answer: said on the page, the last read kept
                    self.error = str(exc) or exc.__class__.__name__
                else:
                    self.warnings = warnings
                    self.rows, self.error, self.at, self.mono = rows, "", time.time(), start     # Codex r4 #10: its age from the read's START
            return self.rows, self.error, self.at

    def inventory(self):
        rows, warnings = {}, []
        for prefix, kind in (("jt", "job_templates"), ("wf", "workflow_job_templates")):
            templates = self.list(kind + "/?order_by=name")
            if not templates:
                continue
            ids = lambda rows_: {r["id"] for r in rows_ if isinstance(r, dict) and type(r.get("id")) is int}      # noqa: E731
            execute = ids(self.list(kind + "/?role_level=execute_role"))
            approve, approval = set(), set()
            affected, unmatched = set(), False
            if prefix == "wf":
                approve = ids(self.list(kind + "/?role_level=approval_role"))
                nodes = self.list("workflow_job_template_nodes/")
                for node in nodes:
                    # 1.133.0 (Codex r2 #15): one odd node (summary_fields null ...) is left out, never the whole list
                    if not isinstance(node, dict) or type(node.get("workflow_job_template")) is not int:
                        continue
                    sf = node.get("summary_fields") if isinstance(node.get("summary_fields"), dict) else {}
                    ujt = sf.get("unified_job_template") if isinstance(sf.get("unified_job_template"), dict) else {}
                    if ujt.get("unified_job_type") == "workflow_approval":
                        approval.add(node["workflow_job_template"])
                affected, unmatched, warnings = workflow_warnings(templates, nodes)
            for r in templates:
                # Codex #17: a row AAP sent without a usable id or name is left out (said), never a broken page
                if not isinstance(r, dict) or type(r.get("id")) is not int or not isinstance(r.get("name"), str) or not r["name"].strip():
                    continue
                tid = r["id"]
                key = "%s_%d" % (prefix, tid)
                labels = self.aap.labels_of(kind, r)
                if labels is None:
                    raise ValueError("Could not read every AAP label on " + r["name"])
                org = ((r.get("summary_fields") or {}).get("organization") or {}).get("name")
                desc = r.get("description")
                rows[key] = {"name": r["name"], "description": desc if isinstance(desc, str) else "", "labels": labels,
                             "organization": org if isinstance(org, str) else "",
                             "survey": bool(r.get("survey_enabled")), "execute": tid in execute, "approve": tid in approve,
                             "workflow": prefix == "wf", "approval": tid in approval, "published": self.cfg.label in labels,
                             "unknown_steps": unmatched or tid in affected}
        return dict(sorted(rows.items(), key=lambda item: (item[1]["name"].casefold(), item[0]))), warnings


def initial(row):
    return {"template": row["name"], "run_groups": [], "approve_groups": [], "on_portal": row["published"], "confirm_again": False}


def issues(row, intent):
    problems = []
    if not row["execute"]:
        problems.append(("No Execute", "The portal account cannot launch this template."))
    if row["approval"] and not row["approve"]:
        problems.append(("No Approve", "The portal account cannot decide this workflow’s approval steps."))
    if row["published"] != intent["on_portal"]:
        problems.append(("Label pending", "The saved visibility differs from the label in AAP."))
    # 1.135.2 (display only): list workflows with unrecognized steps under Needs AAP.
    if row["unknown_steps"]:
        problems.append(("Approval unknown", "Could not tell whether this workflow has an approval step - see the node warnings above."))
    return problems


def aap_export(rows, entries):
    publish, unpublish, orgs, ids = [], [], set(), {}
    counts = collections.Counter(row["name"].casefold() for row in rows.values())
    for key, row in rows.items():
        intent = entries.get(key, initial(row))
        if not (intent["on_portal"] or row["published"]):
            continue
        name = row["name"]
        if templating(name):
            raise ValueError("Cannot export an Ansible template expression as a name.")
        if intent["template"] != name or counts[name.casefold()] != 1 or any(c in name for c in "*?") or name != name.strip():
            raise ValueError("The setup job uses name patterns. Resolve the ambiguous template name before exporting: " + name)
        (publish if intent["on_portal"] else unpublish).append(name)
        orgs.add(row.get("organization") or "")
        ids[name] = {"kind": "workflow_job_templates" if key.startswith("wf_") else "job_templates", "id": int(key.split("_", 1)[1])}
    # 1.133.0 (Codex #14): the names are matched in ONE organization - the setup job's account may see a template of the
    # same name in another one, which the admin never reviewed
    if "" in orgs:
        raise ValueError("AAP did not say the organization of every exported template; export is not safe. Refresh from AAP and try again.")
    if len(orgs) > 1:
        raise ValueError("The exported templates are in more than one AAP organization (%s): the setup job matches names in one "
                         "organization at a time. Export cannot say which - set them up per organization." % ", ".join(sorted(orgs)))
    org = next(iter(orgs), None)
    # JSON flow lists quote backslashes, Unicode and YAML punctuation unambiguously.
    return ("# Extra variables for AAP - set up portal actions\nportal_publish_templates: " + json.dumps(publish)
            + "\nportal_unpublish_templates: " + json.dumps(unpublish)
            + ("\nportal_publish_organization: " + json.dumps(org) if org else "")
            + "\nportal_publish_exact: true"       # 1.133.0 (Codex #11): one exact name, one object each - or nothing changes
            + "\nportal_publish_ids: " + json.dumps(ids, sort_keys=True) + "\n")   # and the very object reviewed (kind, id)


def directory(cfg, entries):
    roles = collections.defaultdict(list)
    for scope, names, target in (("Run (default)", cfg.requester_groups, "Every portal template"),
                                 ("Approve (default)", cfg.approver_groups, "Every workflow with approval"),
                                 ("Admin", cfg.admin_groups, "This page"), ("View", cfg.reader_groups, "Portal pages")):
        for name in names:
            roles[name].append((scope, target))
    for row in entries.values():
        for field, role in (("run_groups", "Run"), ("approve_groups", "Approve")):
            for name in row[field]:
                roles[name].append((role, row["template"]))
    reader = cfg.ad_groups
    snap = reader.last if reader else None
    groups, suggestions = {}, set()
    if reader and reader.fresh(snap):
        for batch in snap["groups"].values():
            for g in batch:
                groups[g.get("setting", g["name"])] = g
        suggestions.update(snap.get("suggestions", []))
        suggestions.update(name for name, g in groups.items() if g["found"])
    return roles, groups, sorted(suggestions, key=str.casefold), (snap or {}).get("at")


def group_chip(name, groups):
    g = groups.get(name) or {}
    num = ' <span class="n">%d</span>' % g["count"] if g.get("found") else ""
    return '<span class="gchip ro">%s%s</span>' % (e(name), num)


def group_box(label, own, defaults, key):
    return ('<div><b>%s</b><p>%s</p><a href="?tab=grants&amp;tpl=%s">Edit in Access</a>'
            '<p class="hint">+ the defaults in all.yml%s</p></div>' %
            (label, e(", ".join(own) or "No additional groups"), e(key), " · " + e(", ".join(defaults)) if defaults else ""))


def template_card(cfg, key, row, intent, groups, form_fields, metadata, saved, stale="", doubt="", who=""):
    title, icon, desc, changing, tint = metadata
    checks = issues(row, intent)
    style = "bad" if not row["execute"] else "warn" if checks else "ok"
    # 1.135.2 (display only): warn when readiness cannot be confirmed.
    if checks:
        status = " ".join("<b>%s.</b> %s" % (e(label), e(detail)) for label, detail in checks)
        if any(label != "Approval unknown" for label, _ in checks):
            status += " Apply with AAP - set up portal actions."
    else:
        status = ("<b>Ready.</b> The portal account has the required permissions. "
                  + ("The portal label is present." if row["published"] else "Visibility is off."))
    if row["unknown_steps"] or stale:
        style = "warn"
    if stale:
        status = "<b>%s</b> What AAP said then: %s" % (e(stale), status.replace("<b>Ready.</b> ", ""))
    elif doubt and style == "ok":
        # 1.135.2 (display only): AAP did not describe every workflow step - no card is confirmed ready meanwhile
        style, status = "warn", "<b>%s</b> %s" % (e(doubt), status.replace("<b>Ready.</b> ", ""))
    own = bool(intent["run_groups"] or intent["approve_groups"])
    badges = ('<span class="ty">%s</span>' % ("Workflow" if row["workflow"] else "Job template")
              + ('<span class="badge">Approval</span>' if row["approval"] else "")
              + ('<span class="badge">Approval?</span>' if row["unknown_steps"] and not row["approval"] else "")
              + ('<span class="changes-servers">%s Changes servers</span>' % glyph("changes") if changing else "")
              + '<span class="chip %s">%s</span>' % ("s-ok" if own and style == "ok" else "s-info", "Own groups" if own else "Default only"))
    toggles = "".join('<label class="tgl"><input type="checkbox" name="%s"%s><span>%s<small>%s</small></span></label>' %
                      (field, " checked" if intent[field] else "", label, e(hint)) for field, label, hint in
                      (("on_portal", "Show on the portal", "The AAP label " + cfg.label),
                       ("confirm_again", "Ask once more before launch", "A second confirmation after the Run form")))
    boxes = group_box("Who can run it", intent["run_groups"], cfg.requester_groups, key)
    if row["approval"]:
        boxes += group_box("Who can approve it", intent["approve_groups"], cfg.approver_groups, key)
    return ('<li id="%s"><form method="post" class="card arow %s tint-%s">%s%s<div class="what">'
            '<div class="top"><span class="ico">%s</span><h3>%s</h3></div><div class="chips2">%s</div>'
            '<dl class="described">%s</dl><div class="lab">%s</div><div class="facts2"><span>AAP <b>%s</b></span>'
            '<span>ID <b>%s</b></span><span>%s</span></div><div class="opts">%s</div><div class="aline %s"><span>%s</span></div>%s'
            '</div><div class="who2">%s<div class="savebar"><button class="pri" name="op" value="save">Save access</button>'
            '<button type="reset" hidden>Cancel</button><span class="state" aria-live="polite">%s</span></div></div></form></li>' %
            (key, style, e(tint), form_fields, hidden("id", key) + hidden("template", row["name"]) + hidden("settings_only", "1"), glyph(icon), e(title), badges,
             "".join("<dt>%s</dt><dd>%s</dd>" % (e(k), e(v)) for k, v in desc.items()),
             "".join('<span class="tg%s">%s</span>' % (" portal" if tag == cfg.label else "", e(tag)) for tag in row["labels"]),
             e(row["name"]), key, "Survey form" if row["survey"] else "No survey form", toggles, style, status, who, boxes, "Saved" if saved else "Using defaults"))


FILTERS = (("all", "All", "templates the account can see"), ("default", "Default only", "no groups of their own"),
           ("portal", "On the portal", "carry the portal label"), ("approval", "Workflows with approval", "have an approval step"),
           ("needs", "Needs AAP", "Execute, Approve or label pending"))


def access_tab(cfg, rows, entries, groups, suggestions, query, fields, metadata, stale="", doubt="", whofn=None):
    defaults = ""
    for label, attr, setting in (("Run everything", "requester_groups", "portal_run_groups"),
                                 ("Approve everything", "approver_groups", "portal_approve_groups"),
                                 ("Admin", "admin_groups", "portal_admin_groups")):
        chips = "".join(group_chip(n, groups) for n in getattr(cfg, attr))
        fallback = "No groups configured"
        if attr == "requester_groups" and not cfg.requesters:
            fallback = "Anyone with view access under the default run rule"
        elif attr == "admin_groups" and not cfg.admins:
            fallback = "Nobody (set portal_admin_groups)"
        defaults += '<dt>%s</dt><dd>%s <span class="src">all.yml %s</span></dd>' % (label, chips or fallback, setting)
    choices = collections.defaultdict(list)
    for key, row in rows.items():
        intent = entries.get(key, initial(row))
        choices["all"].append(key)
        if not intent["run_groups"] and not intent["approve_groups"]:
            choices["default"].append(key)
        if row["published"]:
            choices["portal"].append(key)
        if row["approval"]:
            choices["approval"].append(key)
        if issues(row, intent):
            choices["needs"].append(key)
    show = query.get("show", "all")
    term = query.get("q", "")[:200]
    people = collections.defaultdict(list)          # 1.159.0: the template grants' people, so a search finds them
    gstore = getattr(cfg, "grant_store", None)
    if gstore is not None:
        for g in gstore.active_template_grants():
            for t in g.get("templates") or ():
                people[t["key"]].extend([g["display_name"], g.get("cn") or g["subject"]])
    tiles = "".join('<a class="ft" href="?%s" aria-current="%s"><span class="k">%s</span><span class="v">%d</span><span class="s">%s</span></a>' %
                    (e(urlencode({"show": k, "q": term})), str(k == show).lower(), label, len(choices[k]), hint) for k, label, hint in FILTERS)
    cards = []
    for key in choices.get(show, []):
        row = rows[key]
        intent = entries.get(key, initial(row))
        meta = metadata(row)
        hay = [row["name"], meta[0], row["description"], *row["labels"], *intent["run_groups"], *intent["approve_groups"],
               *people.get(key, ())]
        if term.casefold() in " ".join(hay).casefold():
            cards.append(template_card(cfg, key, row, intent, groups, fields, meta, key in entries, stale=stale, doubt=doubt,
                                       who=whofn(key, row, intent) if whofn else ""))
    return ('<div class="card dflt"><span class="ico">%s</span><div><h3>Default access from all.yml</h3>'
            '<dl class="rows">%s</dl><p class="muted-line">Each template’s groups add to these defaults. Edit the defaults in all.yml.</p>'
            '</div><a class="btn" href="?tab=groups">Groups</a></div><div class="ftiles five">%s</div>'
            '<form class="find" method="get">%s<input type="search" name="q" value="%s" placeholder="Search name, description, label or group" aria-label="Search templates">'
            '<button>Search</button><span class="cnt">%d of %d</span></form><datalist id="directory">%s</datalist><ul class="alist">%s</ul>' %
            (glyph("admin"), defaults, tiles, hidden("show", show), e(term), len(cards), len(rows),
             "".join('<option value="%s" data-count="%s"></option>' %
                     (e(n), groups[n]["count"] if groups.get(n, {}).get("found") else "") for n in suggestions), "".join(cards))) + (
                 "" if cards else '<p class="empty">No matching templates.</p>')


def table(headers, body):
    return '<div class="tw"><table><thead><tr>%s</tr></thead><tbody>%s</tbody></table></div>' % (
        "".join("<th>%s</th>" % e(h) for h in headers), body)


def groups_tab(roles, groups, at):
    body = []
    for name, grants in sorted(roles.items(), key=lambda x: x[0].casefold()):
        group = groups.get(name)
        why = "AD unreadable or awaiting a read" if group is None else group["why"] if not group["found"] else ""
        labels = sorted({r for r, _ in grants})
        body.append('<tr><td><b>%s</b><span class="td-sub">%s</span></td><td>%s</td><td>%s</td><td>%s</td><td><div class="unl">%s</div></td></tr>' %
                    (e(name), e(why), " ".join('<span class="role">%s</span>' % e(r) for r in labels),
                     group["count"] if group and group["found"] else "—", e(when(at)),
                     "".join('<span class="tg">%s</span>' % e(t) for t in sorted({t for _, t in grants}))))
    return '<p class="note">Enabled members of nested groups count. Last AD read: %s.</p>' % e(when(at)) + table(
        ["AD group", "What it gives", "Members", "Last AD read", "Templates it unlocks"], "".join(body))


def changed_templates(rec):
    if isinstance(rec.get("controller"), dict):         # 1.134.0: grants of another controller dropped (each row is listed too)
        yield "All saved grants", "Dropped: the portal reads %s (they were saved for %s)" % (
            rec["controller"].get("after") or "?", rec["controller"].get("before") or "a controller not recorded")
    for key, change in (rec.get("changes") or {}).items():
        before, after = change["before"] or {}, change["after"] or {}
        name = (after or before).get("template", key)
        if not after:
            yield name, "Dropped (saved for another AAP controller)" if rec.get("dropped") else "Returned to default access"
            continue
        detail = []
        for field, label in (("run_groups", "Run"), ("approve_groups", "Approve")):
            old, new = set(before.get(field, [])), set(after[field])
            for sign, groups in (("+", new - old), ("−", old - new)):
                detail.extend("%s %s %s" % (label, sign, n) for n in sorted(groups))
        for field, label in (("on_portal", "Show on the portal"), ("confirm_again", "Ask once more")):
            if before.get(field) != after[field]:
                detail.append("%s %s" % (label, "on" if after[field] else "off"))
        yield name, " · ".join(detail)
    for key, change in rec.get("pages", {}).items():
        if key not in access.PAGES:
            continue
        detail = []
        if change["before"].get("mode") != change["after"].get("mode"):
            detail.append("Mode " + change["after"].get("mode", "default"))
        for prev, curr, verb in (("before", "after", "Blocked"), ("after", "before", "Unblocked")):
            for b in change[curr].get("blocked", []):
                if b not in change[prev].get("blocked", []):
                    detail.append("%s %s from %s" % (verb, b["display_name"], access.PAGES[key]["label"]))
        if rec.get("reason"):
            detail.append(rec["reason"])
        for level in access.PAGES[key]["levels"]:
            for kind in ("group", "person"):
                old = set(change["before"].get(level, {}).get(kind, []))
                new = set(change["after"].get(level, {}).get(kind, []))
                for sign, values in (("+", new - old), ("−", old - new)):
                    detail.extend("%s %s %s %s" % (level, kind, sign, name) for name in sorted(values))
        yield access.PAGES[key]["label"], " · ".join(detail)
    if rec.get("recovered"):
        yield "access.json", "Recovered from an unreadable file"


def activity_tab(log, query):
    labels = {"launch": "Launched", "placement": "Launched", "placement_refused": "Refused", "refused": "Refused",
              "access_changed": "Access changed", "look_changed": "Look changed", "start_changed": "First page changed", "export": "Exported",
              "portal_grant_added": "Access changed", "portal_grant_removed": "Access changed",
              "portal_grant_expired": "Access changed", "portal_grant_changed": "Access changed",
              "ops_groups_changed": "Groups changed",
              "ops_pins_changed": "Pins changed",
              "ops_hide_changed": "Hidden and ignored changed",
              "ops_sources": "Sources changed",
              "ops_sources_failed": "Refused"}
    rows = []
    term = query.get("q", "")
    for rec in reversed(log.read(limit=5000)):
        event = rec.get("event")
        label = labels.get(event)
        if event == "ad" and rec.get("card_lookup") == "refused":
            label = "Refused"
        if event == "decision":
            label = {"approve": "Approved", "deny": "Denied"}.get(rec.get("decision"))
        if not label or query.get("event") not in (None, "", label):
            continue
        detail = rec.get("why") or rec.get("file") or ""
        target = rec.get("action") or rec.get("path") or rec.get("approval") or ""
        if event == "start_changed":
            target = "First page"
            detail = "Start" if rec.get("after") else "Actions"
        if event == "look_changed":
            target = "Default portal look"
            before = LOOK_NAMES.get(rec.get("before"), rec.get("before") or "")
            after = LOOK_NAMES.get(rec.get("after"), rec.get("after") or "")
            detail = ("Restored %s (was %s)" % (after, before)) if rec.get("undo") else ("%s -> %s" % (before, after))
        if event == "ops_groups_changed":
            target = "Operations groups (%s)" % (rec.get("page") or "VI & NetApp")
            detail = rec.get("detail") or ""
        if event == "ops_hide_changed":
            target = "VI & NetApp hidden and ignored"
            detail = rec.get("detail") or ""
        if event == "ops_pins_changed":
            target = "VI & NetApp pins"
            detail = rec.get("detail") or ""
        if event in ("ops_sources", "ops_sources_failed"):
            target = "VI & NetApp sources"
            parts = [str(rec.get(k) or "") for k in ("op", "kind", "name") if rec.get(k)]
            if rec.get("code"):
                parts.append(str(rec.get("code")))
            detail = " · ".join(parts)
        if event in ("portal_grant_added", "portal_grant_removed", "portal_grant_expired", "portal_grant_changed"):
            target = rec.get("display_name") or rec.get("subject") or "Portal access"
            detail = _grant_audit_detail(rec)
        if rec.get("job_id") or rec.get("workflow_job") or rec.get("job"):
            detail = "Job %s" % (rec.get("job_id") or rec.get("workflow_job") or rec["job"])
        items = changed_templates(rec) if event == "access_changed" else [(target, detail)]
        for target, detail in items:
            cells = [rec.get("at", ""), rec.get("actor") or rec.get("user") or rec.get("subject", ""), label, target, detail]
            if term.casefold() in " ".join(map(str, cells)).casefold():
                rows.append("<tr>%s</tr>" % "".join("<td>%s</td>" % e(c) for c in cells))
    filters = '<form class="filters2">%s<select name="event" aria-label="Event"><option value="">All events</option>%s</select>' % (
        hidden("tab", "activity"), "".join('<option%s>%s</option>' % (" selected" if query.get("event") == v else "", v)
                                         for v in ("Launched", "Approved", "Denied", "Refused", "Access changed", "Groups changed", "Pins changed", "Hidden and ignored changed", "Sources changed", "Look changed", "First page changed", "Exported")))
    return filters + '<input type="search" name="q" aria-label="Search activity" value="%s"><button>Search</button></form>' % e(term) + table(
        ["Time (UTC)", "Who", "Event", "Template", "Detail"], "".join(rows)) + ("" if rows else '<p class="empty">No matching activity.</p>')


def button(fields, op, title):
    return '<form method="post">%s<button name="op" value="%s">%s</button></form>' % (fields, op, title)


def page_access_tab(cfg, cn, nav, doc, fields, groups):
    notice = "Legacy name lists. Use Admin > Access for page modes and timed grants."
    legacy = {"demands": "Portal admins and configured groups" if any(cfg.page_seeds.get("demands", {}).values())
              else "Portal admins only",
              "ops": "Portal readers can view. Portal admins can pin, hide or ignore objects and manage sources.",
              "zta": "Portal readers can view. " + ("Runners can edit." if cfg.requesters or cfg.requester_groups
                                                   else "Readers can edit.")}
    audit = doc.get("page_audit", {})
    data = {"pages": [{"id": key, "label": page["label"], "levels": page["levels"], "category": page["category"],
                       "note": page.get("note", ""),
                       "applied": cfg.page_enforced(key), "legacy": legacy.get(key, "Portal readers")}
                      for key, page in access.PAGES.items()],
            "saved": doc.get("portal_page_access", {}), "seeds": cfg.page_seeds, "groups": groups,
            "people": sorted({n for n in [cn, *cfg.admins, *cfg.approvers, *cfg.requesters, *cfg.readers] if access.label(n)}),
            "audit": ("Changed by %(user)s, %(at)s" % audit) if audit else ""}
    return ('''<div id="page-access" data-config="%s"><nav class="atabs" aria-label="Admin"><b>Admin</b>%s</nav>
<div class="hero"><p class="crumb"><span class="eyebrow">Portal · Admin</span></p><h1>Page access</h1><p class="lede">%s</p></div>
<div class="layout"><section class="card editor" aria-label="Page permissions"><header class="panelhead"><h2>Page permissions</h2><span class="countlabel" id="pa-counts"></span></header>
<div id="pa-rows"></div><footer><div><b id="pa-status" role="status">Using defaults</b><small id="pa-audit">No saved changes</small></div><div><button id="pa-cancel" hidden>Cancel</button> <button class="pri" id="pa-save" disabled>Save access</button></div></footer></section>
<aside><section class="card side"><h2>Who can see what</h2>%s<label class="lbl" for="pa-check">Person · card name</label><input id="pa-check" list="pa-people" value="%s" maxlength="512" autocomplete="off"><small id="pa-checking"></small><div id="pa-results" aria-live="polite"></div></section>
<section class="card side"><h2>Without page access</h2><p>The page is hidden from navigation. Opening a direct link shows this message.</p><div class="inset"><span class="eyebrow">Direct link · %sdemands</span><p class="message">%s</p></div><a href="?preview=denied" id="pa-preview">Preview denied page ↗</a></section></aside></div><datalist id="pa-people"></datalist><datalist id="pa-groups"></datalist>
<dialog id="pa-picker" aria-labelledby="pa-picktitle"><form method="dialog" id="pa-pickform"><p class="eyebrow" id="pa-context"></p><h2 id="pa-picktitle"></h2><label id="pa-fieldlabel" for="pa-entry"></label><input id="pa-entry" maxlength="512" required autocomplete="off"><small id="pa-pickhint" role="status"></small><div class="tokens" id="pa-matches"></div><div class="actions"><button type="button" class="dismiss">Cancel</button><button class="pri" id="pa-add">Add</button></div></form></dialog>
<dialog id="pa-confirm" aria-labelledby="pa-confirm-title"><p class="eyebrow">Admin · Page access</p><h2 id="pa-confirm-title">Save page access?</h2><p id="pa-changes"></p><div class="actions"><button class="dismiss">Cancel</button><button class="pri" id="pa-commit">Confirm save</button></div></dialog>
<form method="post" id="pa-submit">%s<input type="hidden" name="op" value="page-access"><input type="hidden" name="pages"></form>
</div>''' % (e(json.dumps(data)), nav,
              e(notice), "<small>Portal admins always have access. Edit includes View.</small>", e(cn), e(cfg.path), e(access.denied_message(cfg, "demands")), fields))


def render(portal, cn, query, metadata):
    cfg = portal.cfg
    # 1.135.2 (display only): use one catalog snapshot across all tabs.
    if query.get("tab") != "page-access":
        portal.admin_catalog.read()
    rows, error, at, mono, warnings = portal.admin_catalog.state()
    stale_read = not_current(error, mono, at, min(int(cfg.discover_seconds or 300), 900))
    if error:
        status = '<span class="chip s-critical">Disconnected</span>'
    elif stale_read:
        status = '<span class="chip s-warning">Not current</span>'
    elif warnings:
        status = '<span class="chip s-warning">Approval unknown</span>'
    else:
        status = '<span class="chip s-ok">Connected</span>'
    doc, warning = cfg.access.read()
    entries = doc["portal_template_access"]
    roles, groups, suggestions, ad_at = directory(cfg, entries)
    fields = hidden("portal-token", portal.token(cn)) + hidden("revision", cfg.access.revision(doc, warning))
    tab = query.get("tab", "access")
    grant_store = getattr(cfg, "grant_store", None)
    active_grant_count = len(grant_store.active_grants()) if grant_store is not None else 0
    tabs = (("conn", "connect", "Ansible connection"), ("access", "admin", "Template access"), ("grants", "users", "Access"),
            ("groups", "users", "Groups"), ("appearance", "setup", "Appearance"), ("activity", "report", "Activity"))
    count = {"access": len(rows), "grants": active_grant_count + (len(grant_store.active_template_grants()) if grant_store is not None else 0),
             "groups": len(roles)}
    nav = "".join('<a href="?tab=%s"%s>%s%s%s</a>' % (k, ' aria-current="page"' if k == tab else "", glyph(icon), label,
                  ' <span class="count">%d</span>' % count[k] if k in count else "") for k, icon, label in tabs)
    if tab == "page-access":
        return page_access_tab(cfg, cn, nav, doc, fields, sorted(set(suggestions) | set(roles)))
    download = button(fields, "export", "Export as YAML (.txt)")
    setup = button(fields, "aap-export", "Export for AAP - set up portal actions")
    transfer = ('<div class="card store"><div class="l">Access settings are kept in the portal data volume. '
                'Each change appears in Activity.</div>%s%s<a class="btn" href="?tab=import">Import (.txt)</a></div>' % (download, setup))
    default_count = sum(not (entries.get(k, {}).get("run_groups") or entries.get(k, {}).get("approve_groups")) for k in rows)
    header = ('<div class="hero"><p class="crumb"><span class="eyebrow">Portal &middot; Admin</span> Only for portal admins</p>'
              '<h1>Who may run what</h1><p class="lede">Every template the portal’s AAP account can see. Use Access to choose who can run templates '
              'and approve workflow steps.</p><p><b>Access</b> &mdash; %s</p></div>'
              '<div class="card strip"><div class="l">%s <span><b>%d templates</b>, <b>%d</b> with default groups only. Last read: %s.</span></div>'
              '<div class="r hdr-btns">%s%s</div></div><nav class="atabs" aria-label="Admin">%s</nav>' %
              (e(cfg.access_description(cn)), status, len(rows), default_count, e(when(at)),
               button(fields, "refresh", "Refresh from AAP"), button(fields, "export", "Export (.txt)"), nav))
    if error:
        header += '<p class="note bad">AAP read failed. %s</p>' % e(error)
    elif stale_read:
        header += '<p class="note warn">%s</p>' % e(stale_read)
    if warnings:
        header += '<div class="note warn"><b>Approval unknown</b><ul>%s</ul></div>' % "".join(
            "<li>%s</li>" % e(detail) for detail in warnings)
    # 1.134.0: ONE controller - grants saved for another one were dropped when the portal read them (said, and in Activity)
    dropped = getattr(store_of(cfg), "dropped", None)
    if dropped:
        header += ('<div class="note warn"><b>Saved grants dropped</b> &mdash; %d grant%s saved for %s %s dropped at %s: this portal '
                   'reads %s, where template numbers and names mean other templates. They are listed in Activity; save the '
                   'templates again (or copy back both /data/access.json and /data/portal-grants.json) to give access here.</div>' %
                   (dropped["count"], "" if dropped["count"] == 1 else "s", e(dropped["controller"] or "a controller not recorded"),
                    "was" if dropped["count"] == 1 else "were", e(dropped["at"]), e(access.controller_id(cfg.aap_url) or "no controller")))
    # 1.133.0 (Codex #3, #4): a saved grant whose template is gone or renamed is shown - never applied
    stale = getattr(cfg, "access_rows", lambda: ({}, {}, ""))()[1]
    if stale:
        header += ('<div class="note bad"><b>Not applied (stale)</b> &mdash; %d saved grant%s no longer match%s a template in this AAP; '
                   'save the template again or remove the grant.<ul>%s</ul></div>' %
                   (len(stale), "" if len(stale) == 1 else "s", "es" if len(stale) == 1 else "",
                    "".join('<li><span class="mono">%s</span> %s: %s</li>' % (e(k), e(entries.get(k, {}).get("template", "")), e(why))
                            for k, why in sorted(stale.items())[:50])))
    if tab == "groups":
        body = groups_tab(roles, groups, ad_at)
    elif tab == "grants":
        body = grants_tab(portal, cn, query, rows, doc, fields)
    elif tab == "appearance":
        body = appearance_tab(cfg, portal.token(cn), query)
    elif tab == "activity":
        body = activity_tab(portal.log, query) + grant_activity(grant_store)
    elif tab == "conn":
        facts = [("Seen", len(rows)), ("Job templates", sum(not r["workflow"] for r in rows.values())),
                 ("Workflows", sum(r["workflow"] for r in rows.values())), ("With approval", sum(r["approval"] for r in rows.values())),
                 ("Approval unknown", sum(r["unknown_steps"] for r in rows.values())),
                 ("On the portal", sum(r["published"] for r in rows.values())), ("Execute", sum(r["execute"] for r in rows.values())),
                 ("Approve", sum(r["approval"] and r["approve"] for r in rows.values())),
                 ("Cards off", sum(r["published"] and not r["execute"] for r in rows.values()))]
        body = ('<div class="conn"><section class="card panel"><h2>AAP</h2><dl class="def"><dt>Address</dt><dd>%s</dd>'
                '<dt>The portal’s account</dt><dd>%s</dd><dt>Status</dt><dd>%s</dd><dt>Last read</dt><dd>%s</dd></dl>'
                '<div class="facts">%s</div><p>Apply the exported variables with AAP - set up portal actions.</p>%s</section>'
                '<section class="card panel"><h2>Who sees this page</h2><p>%s</p><h2>Where access is kept</h2><p>'
                'The portal data volume holds access.json across redeploys.</p><pre class="out">%s</pre>%s</section></div>' %
                (e(cfg.aap_url), e(portal.aap.user or getattr(portal.aap.api, "user", "") or "Unknown"), status, e(when(at)),
                 "".join('<div><div class="k">%s</div><div class="v">%d</div></div>' % x for x in facts), setup,
                 e(", ".join([*cfg.admin_groups, *cfg.admins]) or "Nobody (set portal_admin_groups)."),
                 e(access.yaml_text(doc)), download))
    elif tab == "import":
        body = ('<form class="card panel" method="post">%s<h2>Import access settings</h2>'
                '<label>Paste an exported YAML .txt file<textarea name="document" rows="12" required></textarea></label>'
                '<label hidden id="import-picker">Or load a .txt file <input type="file" accept=".txt" id="import-file"></label>'
                '<button name="op" value="preview">Preview changes</button></form>' % fields)
    else:
        gstore = getattr(cfg, "grant_store", None)
        g_now = gstore.now_fn() if gstore is not None else time.time()
        tg = gstore.active_template_grants(now=g_now) if gstore is not None else []
        pg = gstore.active_grants(now=g_now) if gstore is not None else []

        def whofn(key, row, intent):
            # 1.159.0 (A2, read-only): who can run it - every source; people are given on Access (Only these templates)
            who_rows, who_l = who_can_run_rows(cfg, key, row, intent, tg, pg, getattr(portal, "actions", {}) or {}, g_now)
            return ('<details class="acc-whocan"%s><summary>Who can run it &middot; all sources <span class="n">%d</span></summary>%s'
                    '<a class="btn sm" href="?tab=grants&amp;tpl=%s">Open on Access &rarr;</a></details>'
                    % (" open" if len(who_rows) <= 6 else "", len(who_rows), who_can_run_table(who_rows, who_l), e(key)))
        body = access_tab(cfg, rows, entries, groups, suggestions, query, fields, metadata, stale=stale_read,
                          doubt="Not confirmed - AAP did not describe every workflow step (Approval unknown, above)." if warnings else "",
                          whofn=whofn) + transfer
    return header + body


def store_of(cfg):
    return getattr(cfg, "access", None)


def _current_catalog(portal):
    """1.159.0: AAP's template list for a template grant - read now when due; refused (not saved) while it is not current."""
    try:
        portal.admin_catalog.read()
    except Exception:  # pylint: disable=broad-except
        pass
    rows, error, _at, mono, _warnings = portal.admin_catalog.state()
    if error or mono is None or time.monotonic() - mono > 900:
        raise ValueError("Not saved: AAP's template list is not current%s. Refresh from AAP and try again."
                         % ((" (%s)" % error) if error else ""))
    return rows


def validate_page_groups(cfg, pages):
    access.validate_pages(pages)
    ad = grants_mod.site_ad_groups
    dns = [name for levels in pages.values() for level, row in levels.items() if level not in ("mode", "blocked") for name in row["group"]
           if (ad.is_page_group_dn(name) if ad else "=" in name and "," in name)]
    if not dns:
        return
    if ad is None:
        raise ValueError("Cannot verify the AD group base.")
    reader = cfg.ad_groups.reader if cfg.ad_groups else ad.Reader(cfg.ldap_opts, None, cfg.card_match)
    bases = reader.configured_group_bases()
    if not bases:
        bases = (cfg.ad_groups.current() or {}).get("group_bases") if cfg.ad_groups else []
    if not bases:
        conn, _, _ = reader.open()
        if conn is None:
            raise ValueError("Cannot verify the AD group base.")
        try:
            bases = reader.group_bases(conn)
        finally:
            conn.unbind()
    if any(not ad.group_dn_in_bases(name, bases) for name in dns):
        raise ValueError("Page group DN is outside the AD group base.")


def _posted_templates(rows, form, run_keys, approve_keys, view_keys=()):
    """The ticked templates, each checked against AAP's list as read now: listed, under the name the page showed (tn_<key>),
    Approve only on a workflow with an approval step. Never a typed name."""
    names = {}

    def _split(vals):
        keys = set()
        for v in vals or ():
            key, sep, nm = str(v).partition("|")
            keys.add(key)
            if sep:
                if names.setdefault(key, nm) != nm:
                    raise ValueError("Invalid template entry.")
        return keys
    run, app, view = _split(run_keys), _split(approve_keys), _split(view_keys)
    out = []
    for key in sorted(run | app | view):
        if not grants_mod.TEMPLATE_KEY_RE.match(str(key)):
            raise ValueError("Invalid template.")
        row = rows.get(key)
        if row is None:
            raise ValueError("A picked template is no longer in AAP. Reload the page and pick again.")
        if names.get(key, (form.get("tn_" + key) or [""])[-1]) != row["name"]:
            raise ValueError("This template is now named %s in AAP. Reload the page and review it before saving." % row["name"])
        if key in app and not (row.get("workflow") and row.get("approval")):
            raise ValueError("Approve is only for a workflow with an approval step (%s)." % row["name"])
        out.append({"key": key, "name": row["name"], "view": key in view, "run": key in run, "approve": key in app})
    if not out:
        raise ValueError("Pick at least one template, with Run or Approve.")
    return out


def _posted_expiry(cfg, store, get):
    """(expiry key, until timestamp or None): 8h / 1d / 7d / none, or date + until (YYYY-MM-DD, end of that day in the
    portal's time zone)."""
    expiry = get("expiry") or "8h"
    if expiry == "date":
        return "none", grants_mod.until_ts_of(get("until"), getattr(cfg, "tz", None), store.now_fn())
    return expiry, None


def page_person(cfg, actor, target):
    """Bind the selection to a single AD object and a card we can recognize even during an AD outage."""
    if target["target_type"] != "person":
        raise ValueError("Only a person can be blocked from a page.")
    try:
        selected_card = grants_mod.extract_edipi(target["subject"])
        if not target["object_guid"] and (not selected_card or target["expected_name"] not in ("", target["subject"])):
            raise ValueError()
        person, _, _ = grants_mod._resolve_grant_target(
            cfg, "person", target["subject"], actor_cn=actor, object_guid=target["object_guid"],
            expected_name=target["expected_name"] if target["object_guid"] else "")
        block = {k: person[k] for k in ("object_guid", "cn", "sam", "upn", "display_name")}
        block["edipi"] = access.account_card(person)
        if person["target_type"] != "person" or (selected_card and selected_card != block["edipi"]):
            raise ValueError()
        access.validate_blocks([block])
    except (ValueError, KeyError) as exc:
        raise ValueError("SA-PORTAL-51: AD could not verify one card for this person. Search AD and pick the card account.") from exc
    return block


def page_identities(cfg, pages, page, person, deny):
    card = person["edipi"]
    identities = [person["cn"], card]
    for names in (cfg.admins, cfg.readers, cfg.requesters, cfg.approvers):
        identities.extend(n for n in names if grants_mod.extract_edipi(n) == card)
    for level in access.PAGES[page]["levels"]:
        identities.extend(n for n in pages.get(page, {}).get(level, {}).get("person", [])
                          if grants_mod.extract_edipi(n) == card)
    identities = list(dict.fromkeys(identities))
    if deny and (any(cfg.admin_allowed(cn) for cn in identities)
                 or cfg.grant_store.matching_grants(cfg, card, "admin", acct_guid_hint=person["object_guid"])):
        raise ValueError("A portal admin cannot be blocked.")
    return identities


def change_person_view(portal, pages, page, person, role, value, adds, drops):
    """Unblock alone leaves all rights intact. A View tick requests the effective result after direct ticks change."""
    cfg = portal.cfg
    key = "page_" + page
    guid = person["object_guid"]
    deny = value if role == "block" else not value
    identities = page_identities(cfg, pages, page, person, deny)
    previous = pages.get(page, {}).get("blocked", [])
    existing = access.block_for(person["edipi"], page, pages)
    if existing and existing["object_guid"] != guid:
        raise ValueError("This card is blocked under another account. Check Who has access.")
    if role == "view":
        direct = [dict(key=key, role=r, grant_id=g["id"]) for g in cfg.grant_store.active_template_grants()
                  if g["target_type"] == "person" and g["object_guid"] == guid
                  for tick in g["templates"] if tick["key"] == key for r in ("view", "edit", "pin", "hide", "sources") if tick.get(r)]
        inherited = any(access.page_source(cfg, cn, page, "View", pages, pages, omit_guid=guid) for cn in identities)
        if not inherited and page == "snapshots":
            inherited = any(portal.snapshots_by_template(cn, blocks=False) for cn in identities)
        dropped = {(d["key"], d["role"], d["grant_id"]) for d in drops}
        left = [d for d in direct if (d["key"], d["role"], d["grant_id"]) not in dropped]
        if deny:
            drops.extend(left)
            deny = inherited or not direct
        elif not inherited and not any(d["role"] in ("view", "edit") for d in left):
            adds.setdefault(key, dict(key=key, name=access.PAGES[page]["label"]))["view"] = True
    if deny and not existing:
        pages.setdefault(page, {})["blocked"] = previous + [person]
    elif not deny and existing:
        previous.remove(existing)
        if not previous:
            del pages[page]["blocked"]
            if not pages[page]:
                del pages[page]


def save_access(portal, cn, get, now):
    """Review one target at a time. Never trust a browser-supplied catalog or grant identity."""
    cfg = portal.cfg
    store = cfg.grant_store
    reason = get("reason").strip()
    if not reason or len(reason) > 500:
        raise ValueError("Enter a reason (up to 500 characters).")
    changes = json.loads(get("changes"), object_pairs_hook=access.unique)
    if not isinstance(changes, list) or not changes:
        raise ValueError("No changes to save.")
    target = {key: get(key) for key in ("subject", "object_guid", "target_type", "expected_name")}
    kind = target["target_type"]
    doc, warning = cfg.access.read()
    if warning or cfg.access.revision(doc, warning) != get("revision"):
        raise ValueError(warning or "Access settings changed. Reload and review your changes.")
    new = copy.deepcopy(doc)
    pages = new.get("portal_page_access", {})
    person, seen = None, set()
    mode_change = False
    adds, drops, catalog = {}, [], None
    # The effective View is worked out last: it must see the other ticks this save takes away.
    for change in sorted(changes, key=lambda c: isinstance(c, dict) and c.get("effective") is True):
        if not isinstance(change, dict) or set(change) - {"key", "role", "value", "name", "ids", "effective"}:
            raise ValueError("Invalid change.")
        key, role, value = str(change.get("key")), str(change.get("role")), change.get("value")
        if "effective" in change and (role != "view" or change["effective"] is not True):
            raise ValueError("Invalid change.")
        if (key, role) in seen:
            raise ValueError("Duplicate change.")
        seen.add((key, role))
        page = key[5:] if key.startswith("page_") else ""
        if page in access.PAGES and role == "mode" and value in ("open", "locked"):
            mode_change = True
            pages.setdefault(page, {})["mode"] = value
            continue
        if kind not in ("person", "group"):
            raise ValueError("Select a person or group.")
        if page in access.PAGES:
            if role == "block" or (role == "view" and change.get("effective") is True):
                if type(value) is not bool or "ids" in change or (key, "view" if role == "block" else "block") in seen:
                    raise ValueError("Invalid page change.")
                if person is None:
                    person = page_person(cfg, cn, target)
                    target.update(subject=person["cn"], object_guid=person["object_guid"], expected_name=person["display_name"])
                change_person_view(portal, pages, page, person, role, value, adds, drops)
                continue
            if role not in [level.lower() for level in access.PAGES[page]["levels"]]:
                raise ValueError("Invalid page right.")
            name = access.PAGES[page]["label"]
        else:
            if catalog is None:
                catalog = _current_catalog(portal)
            row = catalog.get(key)
            if not row or row["name"] != change.get("name") or role not in grants_mod.TEMPLATE_ROLES:
                raise ValueError("Template changed. Reload and review your changes.")
            if role == "approve" and not (row["workflow"] and row["approval"]):
                raise ValueError("Approve requires an approval step.")
            name = row["name"]
        if value is True:
            adds.setdefault(key, dict(key=key, name=name))[role] = True
        elif value is False and isinstance(change.get("ids"), list) and change["ids"]:
            for gid in change["ids"]:
                if not str(gid).startswith("legacy:"):
                    drops.append(dict(key=key, role=role, grant_id=gid))
                    continue
                if page:
                    levels = pages.get(page, {})
                    levels.setdefault("mode", access.page_mode(cfg, page, pages))
                    names = levels.get(role.title(), {}).get(kind, [])
                elif kind == "group" and role in ("run", "approve"):
                    names = new["portal_template_access"].get(key, {}).get(role + "_groups", [])
                else:
                    raise ValueError("Invalid stored grant.")
                if gid[7:] not in names or (page and gid[7:].casefold() != target["subject"].casefold()):
                    raise ValueError("This saved right has changed. Reload the page.")
                names.remove(gid[7:])
        else:
            raise ValueError("Invalid change.")
    if mode_change and any(role != "mode" for _, role in seen):
        raise ValueError("save pages and templates as separate changes")
    if pages:
        new["portal_page_access"] = pages
    access.validate(new)
    expiry, until = _posted_expiry(cfg, store, get)
    result = {}
    with cfg.access.lock:
        if cfg.access.revision(*cfg.access.read()) != get("revision"):
            raise ValueError("Access changed. Reload and review your changes.")
        if adds or drops:
            if new != doc and (not person or any(not key.startswith("page_") for key, _ in seen)):
                raise ValueError("save pages and templates as separate changes")
            result = store.save_sheet(cfg, cn, target, list(adds.values()), drops, expiry, reason, get("revision_grants"), until_ts=until)
        if new != doc:
            cfg.access.save(new, get("revision"), cn, now, reason=reason)
        message = "grant-sheet-self-warn" if result.get("self_grant") and not cfg.access_allow_self_grant else "grant-sheet"
        if get("split_save"):
            reply = dict(revision=cfg.access.revision(*cfg.access.read()), message=message)
            if person:
                state = store.read()
                model = access_model(portal, cn, {}, new, state)
                reply["blocked"] = {p["key"]: p["blocked"] for p in model["pages"]}
                reply["direct"] = next((s["direct"] for s in model["subjects"]
                                        if s["object_guid"] == person["object_guid"]), {})
                reply["revision_grants"] = state["saves"]
            return 200, json.dumps(reply), ""
    return 303, message, ""


def check_legacy_pages(cfg, doc, pages, import_actor="", recover=False):
    previous = doc.get("portal_page_access", {})
    for key, levels in pages.items():
        for level, row in levels.items():
            if level in ("mode", "blocked"):
                continue
            saved = previous.get(key, {}).get(level, {})
            for kind, names in row.items():
                for name in set(names) - set(saved.get(kind, [])):
                    raise ValueError("Use the Access tab to add page grants (%s %s %s %s)." % (key, level, kind, name))
    # Removing the last legacy name must not implicitly unlock a page.
    for key in previous.keys() | pages.keys():
        blocked = list(previous.get(key, {}).get("blocked", []))
        for b in pages.get(key, {}).get("blocked", []):
            if b in blocked:
                continue
            if not import_actor:
                raise ValueError("Use the Access tab to block a person.")
            # A backup can restore a block, but cannot supply the identity or clear a newer block.
            target = dict(target_type="person", subject=b["cn"], object_guid=b["object_guid"], expected_name=b["display_name"])
            person = page_person(cfg, import_actor, target)
            if person != b:
                raise ValueError("Card details changed. Check the person in Access.")
            page_identities(cfg, pages, key, person, deny=True)
            blocked.append(person)
        if blocked:
            pages.setdefault(key, {})["blocked"] = blocked
        before = access.page_mode(cfg, key, previous)
        if not recover and pages.get(key, {}).get("mode", before) != before:
            raise ValueError("Use Who has access? to change a page for everyone (%s)." % key)
        if "mode" in previous.get(key, {}) or before != access.page_mode(cfg, key, pages):
            pages.setdefault(key, {}).setdefault("mode", before)


def submit(portal, cn, form, now):
    """Return (status, body, attachment name). Apply only the exact, reviewed replacement."""
    def get(name):
        return (form.get(name) or [""])[-1]

    cfg, op = portal.cfg, get("op")
    # 1.154.0: Live portal access grants work independently of AAP availability; policy switches are deploy-only.
    if op == "access-save":
        if (any(len(v) != 1 for v in form.values()) or
                set(form) - {"op", "portal-token", "revision", "revision_grants", "subject", "object_guid", "target_type",
                             "expected_name", "changes", "reason", "expiry", "until", "split_save"}):
            raise ValueError("Invalid access fields.")
        return save_access(portal, cn, get, now)
    if op == "access-req-decide":
        req_store = getattr(portal, "access_requests", None)
        if req_store is None:
            raise ValueError("Access request storage is not available.")
        dec = get("decision").strip().lower()
        updated = req_store.decide(get("req_id"), dec, cn, note=get("note"))
        if updated is None:
            return 303, "req-missing", ""
        portal.log.add({
            "event": "access_request_decided",
            "user": cn,
            "req_id": updated["id"],
            "requester": updated["requester_cn"],
            "item_kind": updated["item_kind"],
            "item_key": updated["item_key"],
            "decision": dec,
        })
        return 303, "req-done" if dec == "done" else "req-declined", ""
    if op == "toggle-policy":
        raise PermissionError("Access policy switches are read-only here (set in all.yml + Site portal - deploy).")
    if op in ("grant-add", "grant-remove", "grant-sheet"):
        grant_store = getattr(cfg, "grant_store", None)
        if grant_store is None:
            raise ValueError("Portal grant storage is not available.")
        target = {
            "target_type": get("target_type") or "person",
            "subject": get("subject"),
            "object_guid": get("object_guid"),
            "expected_name": get("expected_name"),
        }
        expiry, until_ts = _posted_expiry(cfg, grant_store, get)
        if op == "grant-sheet":
            # 1.159.0: the person sheet - ticks against AAP's current list, one write, one audit line per change
            rows = _current_catalog(portal)
            ticked = set()
            add_names = {}
            for raw in form.get("tick") or []:       # key|role|name (the name the sheet showed)
                parts = str(raw).split("|", 2)
                if len(parts) < 2:
                    raise ValueError("Invalid change list.")
                ticked.add(parts[0] + "|" + parts[1])
                if len(parts) == 3:
                    add_names[parts[0]] = parts[2]
            had = []
            for raw in form.get("had") or []:
                parts = str(raw).split("|")
                if len(parts) != 3:
                    raise ValueError("Invalid change list.")
                had.append({"grant_id": parts[0], "key": parts[1], "role": parts[2]})
            had_pairs = {(h["key"], h["role"]) for h in had}
            drops = [h for h in had if "%s|%s" % (h["key"], h["role"]) not in ticked]
            add_run, add_app, add_view = [], [], []
            for raw in ticked:
                key, _sep, role = str(raw).partition("|")
                if (key, role) in had_pairs:
                    continue
                tagged = key + ("|" + add_names[key] if key in add_names else "")
                if role == "view":
                    add_view.append(tagged)
                elif role == "run":
                    add_run.append(tagged)
                elif role == "approve":
                    add_app.append(tagged)
                else:
                    raise ValueError("Invalid change list.")
            adds = _posted_templates(rows, form, add_run, add_app, add_view) if (add_run or add_app or add_view) else []
            res = grant_store.save_sheet(cfg, cn, dict(target, target_type="person"), adds, drops, expiry, get("reason"),
                                         get("revision_grants"), until_ts=until_ts)
            return 303, "grant-sheet-self-warn" if (res.get("self_grant") and not getattr(cfg, "access_allow_self_grant", False)) else "grant-sheet", ""
        if op == "grant-add":
            # Submit selector + search-picked objectGUID & shown name; canonical identity is resolved server-side from AD.
            if get("where") == "templates":
                rows = _current_catalog(portal)
                templates = _posted_templates(rows, form, form.get("t_run") or [], form.get("t_approve") or [], form.get("t_view") or [])
                grant = grant_store.add_grant(cfg, cn, target, [], expiry, get("reason"), templates=templates, until_ts=until_ts)
            else:
                grant = grant_store.add_grant(cfg, cn, target, form.get("roles") or [], expiry, get("reason"), until_ts=until_ts)
            if (grant.get("target_type") == "group" and getattr(cfg, "ad_groups", None) is not None
                    and not hasattr(cfg.ad_groups, "seed_grant_group") and hasattr(cfg.ad_groups, "read_group_now")):
                cfg.ad_groups.read_group_now(grant.get("object_guid") or grant.get("dn") or grant.get("subject"))
            msg = "grant-add"
            if not getattr(cfg, "access_allow_self_grant", False):
                if grant.get("self_grant"):
                    msg = "grant-add-self-warn"
                elif grant.get("self_grant_warning"):
                    msg = "grant-add-check-warn"
            return 303, msg, ""
        if not get("reason").strip() or len(get("reason").strip()) > 500:
            raise ValueError("Enter a reason (up to 500 characters).")
        grant_store.remove_grant(get("grant_id"), cn, reason=get("reason"), cfg=cfg)
        return 303, "grant-remove", ""
    # 1.140.0: live site default portal look works independently of AAP availability.
    if op in ("default-look", "undo-default-look", "start-page"):
        look_store = getattr(cfg, "look_store", None)
        if look_store is None:
            raise ValueError("Default look storage is not available.")
        rev = get("look_revision")
        if op == "start-page":
            if get("first") not in ("start", "actions"):
                raise ValueError("Choose Start or Actions.")
            look_store.set_start(get("first") == "start", rev, cn, now)
        elif op == "default-look":
            look_store.set_look(get("look").strip().lower(), rev, cn, now)
        else:
            look_store.undo(rev, cn, now)
        return 303, "", ""
    store = cfg.access
    doc, warning = store.read()
    old = doc["portal_template_access"]
    if op == "page-access":
        if warning:
            raise ValueError(warning)
        pages = json.loads(get("pages"), object_pairs_hook=access.unique)
        access.validate_pages(pages)
        check_legacy_pages(cfg, doc, pages)
        validate_page_groups(cfg, pages)
        store.save(dict(doc, portal_page_access=pages), get("revision"), cn, now)
        return 303, "", ""
    if op == "export":
        if warning:
            raise ValueError(warning)
        return 200, access.yaml_text(doc), "portal-access.txt"
    rows, error, _ = portal.admin_catalog.read(force=op == "refresh")
    if error:
        raise ValueError("AAP inventory unavailable: " + error)
    if op == "refresh":
        return 303, "", ""
    if op == "aap-export":
        if warning:
            raise ValueError(warning)
        # Codex r2 #6: only grants that apply here - a stale row never decides what is published
        return 200, aap_export(rows, getattr(cfg, "access_rows", lambda: (old, {}, ""))()[0]), "portal-publish-templates.txt"
    rev = store.revision(doc, warning)
    if get("revision") != rev:
        raise ValueError("Access changed. Reload and review the current settings.")
    if op == "save":
        key = get("id")
        if warning:
            raise ValueError("Recover access.json with a reviewed import.")
        if key not in rows:
            raise ValueError("Unknown AAP template.")
        if get("template") != rows[key]["name"]:
            # 1.133.0 (Codex r2 #7): the form was for the template as it was named then - AAP renamed it since: review again
            raise ValueError("This template is now named %s in AAP. Reload the page and review it before saving." % rows[key]["name"])
        row = initial(rows[key])
        for field in access.GROUP_FIELDS:
            if get("settings_only"):
                if old.get(key) and old[key]["template"] != row["template"]:
                    raise ValueError("A saved group belongs to an older template name. Review the saved settings first.")
                row[field] = old.get(key, {}).get(field, [])
            else:  # Previous clients explicitly submit their group list.
                add = get("add_" + field).strip()
                row[field] = list(form.get(field, []))
                if add and add not in row[field]:
                    row[field].append(add)
                saved = old.get(key, {})
                if row[field] and (saved.get("template") != row["template"] or set(row[field]) - set(saved.get(field, []))):
                    raise ValueError("Use the Access tab to add template groups.")
        for field in ("on_portal", "confirm_again"):
            row[field] = field in form
        access.validate(dict(doc, portal_template_access={key: row}), rows)
        new = dict(doc, portal_template_access={**old, key: row})
    elif op in ("preview", "apply"):
        new = access.parse_import(get("document"), rows)
        for key, row in new["portal_template_access"].items():
            saved = old.get(key, {})
            for field in access.GROUP_FIELDS:
                previous = saved.get(field, []) if saved.get("template") == row["template"] else []
                for name in set(row[field]) - set(previous):
                    raise ValueError("Use the Access tab to add template groups (%s %s %s)." % (key, field, name))
        pages = new.get("portal_page_access", {})
        check_legacy_pages(cfg, doc, pages, import_actor=cn, recover=bool(warning))   # a damaged file has no modes to compare with
        if pages or doc.get("portal_page_access"):      # none in the file = none after Apply, as the preview shows
            new["portal_page_access"] = pages
        validate_page_groups(cfg, pages)
        token = get("portal-token")
        # 1.134.0: the reviewed import is bound to the controller it was previewed for too (repointed meanwhile: review again)
        proof = portal.proof("import", cn, [rev, new, access.controller_id(cfg.aap_url)], token)
        if op == "preview":
            diff = "\n".join(difflib.unified_diff(access.yaml_text(doc).splitlines(), access.yaml_text(new).splitlines(),
                                                  "Current settings", "Imported settings", lineterm=""))
            fields = "".join(hidden(k, v) for k, v in (("portal-token", token), ("revision", rev), ("proof", proof),
                                                        ("document", access.canonical(new))))
            return 200, ('<div class="card panel"><h1>Review import</h1><pre class="out">%s</pre>'
                         '<form method="post">%s<button class="pri" name="op" value="apply">Apply import</button> '
                         '<a class="btn" href="?tab=import">Cancel</a></form></div>' % (e(diff or "No changes."), fields)), ""
        if get("proof") != proof:
            raise ValueError("Preview this import before applying it.")
    else:
        raise ValueError("Unknown admin operation.")
    store.save(new, rev, cn, now)
    return 303, "", ""
