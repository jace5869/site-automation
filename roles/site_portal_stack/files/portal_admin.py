"""Read-only AAP inventory and server-rendered portal administration forms."""
import collections
import difflib
import html
import json
import threading
import time
from urllib.parse import urlencode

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


def _role_badge(role_key):
    short_cls = {"view": "v", "run": "r", "approve": "ap", "admin": "ad"}.get(role_key, "")
    label = grants_mod.ROLE_LABELS.get(role_key, role_key.title())
    suffix = " (page only)" if role_key == "admin" else ""
    return '<span class="acc-rbadge %s">%s%s</span>' % (e(short_cls), e(label), e(suffix))


def _acct_tag(kind, label="", is_self=False):
    if is_self:
        return '<span class="acc-acct-tag you">You</span>'
    cls = "sa" if kind == "sa" else "grp" if kind == "group" else ""
    return '<span class="acc-acct-tag %s">%s</span>' % (cls, e(label or ("SA admin account" if kind == "sa" else "AD Group" if kind == "group" else "Standard")))


def _grant_audit_pill(rec):
    act = rec.get("action") or rec.get("event") or ""
    if act == "granted":
        roles_txt = ", ".join(grants_mod.ROLE_LABELS.get(r, r) for r in (rec.get("roles") or ()))
        exp = ("until " + rec["until"]) if rec.get("until") else grants_mod.EXPIRY_LABELS.get(rec.get("expiry") or "none", rec.get("expiry") or "")
        where = " \u00b7 %d template%s" % (len(rec.get("templates") or ()), "" if len(rec.get("templates") or ()) == 1 else "s") if rec.get("scope") == "templates" else ""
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
        what = " + ".join(w for w, on in (("Run", t.get("run")), ("Approve", t.get("approve"))) if on)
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


def _by_area(cfg, rows):
    """[(area, [(key, row)])] - areas A-Z (Other last), templates by name."""
    areas = collections.defaultdict(list)
    for key, row in rows.items():
        areas[_area_of(cfg, row)].append((key, row))
    return [(a, sorted(areas[a], key=lambda kr: (kr[1]["name"].casefold(), kr[0])))
            for a in sorted(areas, key=lambda a: (a == "Other", a.casefold()))]


def _until_text(g, now):
    if g.get("expires_at_ts") is None:
        return "none", ""
    rem, soon = grants_mod.format_remaining(g.get("expires_at_ts"), now)
    return (g.get("until") or grants_mod._human_utc(g.get("expires_at") or "")[:16]), ("soon" if soon else "") + "|" + rem


def _gives(t):
    return " + ".join(w for w, on in (("Run", t.get("run")), ("Approve", t.get("approve"))) if on)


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
                "Grants only add to all.yml. Give a person this template: Access &rarr; Only these templates."))


def _picker_html(cfg, rows):
    """The A1 pick list: AAP's templates by area, Run and Approve ticks (Approve only on a workflow with an approval step)."""
    parts = []
    for area, items in _by_area(cfg, rows):
        parts.append('<div class="acc-pick-area" data-area="%s"><span>%s</span><span class="acc-pick-n" data-area-n="%s"></span></div>'
                     % (e(area), e(area), e(area)))
        for key, row in items:
            appr = bool(row.get("workflow") and row.get("approval"))
            kind = ("Workflow" if row.get("workflow") else "Job template") + (" · has approval" if appr else "")
            hay = " ".join([row["name"], area, row.get("description") or "", *(row.get("labels") or ())])
            ap = ('<label class="acc-ck"><input type="checkbox" name="t_approve" value="%s|%s" data-pick-role="approve"> Approve</label>' % (e(key), e(row["name"]))
                  if appr else '<span class="acc-ck dis" title="%s"><input type="checkbox" disabled aria-label="Approve not possible"> Approve</span>'
                  % ("No approval step in this workflow" if row.get("workflow") else "A job template has no approval step"))
            parts.append('<div class="acc-pick-row" data-pick-key="%s" data-pick-name="%s" data-pick-area="%s" data-published="%s" data-hay="%s">'
                         '<div class="t"><b title="%s">%s</b><small>%s</small></div>'
                         '<label class="acc-ck"><input type="checkbox" name="t_run" value="%s|%s" data-pick-role="run"> Run</label>%s</div>'
                         % (e(key), e(row["name"]), e(area), "1" if row.get("published") else "0", e(hay.casefold()),
                            e(row["name"]), e(row["name"]), e(kind), e(key), e(row["name"]), ap))
    if not parts:
        parts.append('<p class="acc-muted acc-pick-empty">AAP&rsquo;s template list is not read yet - Refresh from AAP.</p>')
    return ('<div class="acc-pick" id="acc-tpl-pick"><div class="acc-pick-hd"><input type="search" class="acc-in-txt" id="acc-pick-q" '
            'placeholder="Filter templates or areas" aria-label="Filter templates"><button type="button" class="sm" id="acc-pick-all" '
            'title="Tick Run on every template that carries the portal label (shown by the filter)">All on the portal</button>'
            '<button type="button" class="sm ghost" id="acc-pick-clear" title="Untick every template">Clear</button></div>'
            '<div class="acc-pick-list">%s</div><div class="acc-pick-foot" id="acc-pick-foot" aria-live="polite">No template picked '
            '&middot; <span class="acc-muted">Approve only where the workflow has an approval step</span></div></div>' % "".join(parts))


def _preview_html(person, cards, limited):
    """What that person sees: the bar (Reports / Operations struck when they get no portal View) + their template cards."""
    nav = ('<a class="cur">Actions</a><a>Jobs</a><a>Approvals</a><a>My access</a>'
           + ('<s title="Needs View on the whole portal">Reports</s><s title="Needs View on the whole portal">Operations</s>' if limited
              else '<a>Reports</a><a>Operations</a>'))
    cs = "".join('<div class="acc-pv-card"><b title="%s">%s</b><small>%s</small><div class="acc-pv-btns">%s%s</div></div>'
                 % (e(n), e(n), e(sub), '<span class="acc-pv-b pri">&#9654; Run</span>' if run else "",
                    '<span class="acc-pv-b">Approvals</span>' if appr else "") for n, sub, run, appr in cards[:8])
    if len(cards) > 8:
        cs += '<div class="acc-pv-card more">+%d more</div>' % (len(cards) - 8)
    if not cs:
        cs = '<p class="acc-muted acc-pv-none">No template card: nothing to run here yet.</p>'
    return ('<div class="acc-pv" aria-label="Preview of what this person sees"><div class="acc-pv-bar"><span class="mark">S</span><b>Site portal</b>%s'
            '<span class="mono acc-muted acc-nowrap acc-pv-who">%s</span></div><div class="acc-pv-body">%s</div>'
            '<div class="acc-pv-foot">Struck-through items are hidden for this person: a template grant gives that template only (its form, '
            'launch, jobs, approvals). AD down: a grant picked from AD (matched by objectGUID) and a group grant pause.</div></div>'
            % (nav, e(person), cs))


def _sheet_expiry_html(now, cfg):
    return ('<select name="expiry" class="acc-in-sel acc-sh-exp" aria-label="Expiry of the new ticks">'
            '<option value="8h">8 hours</option><option value="1d">1 day</option><option value="7d" selected>7 days</option>'
            '<option value="none">None</option><option value="date">Date&hellip;</option></select>'
            '<input type="date" name="until" class="acc-in-txt acc-until" aria-label="Expiry date (end of that day, %s)" min="%s" max="%s">'
            % (e(str(getattr(cfg, "tz", None) or "UTC")), e(grants_mod._iso_utc(now)[:10]),
               e(grants_mod._iso_utc(now + (grants_mod.MAX_UNTIL_DAYS - 1) * 86400)[:10])))


def person_sheet_html(portal, cn, query, store, now, cat_rows, tok_field, revision_grants):
    """A3: one person, every template - Run / Approve ticks (their own template grants, editable), locked sources (AD
    groups, actions.yml who lists, portal-wide roles) shown with where they come from, what they see, their log. By
    template: the same sources for one template."""
    cfg = portal.cfg
    view = "tpl" if query.get("sheetv") == "tpl" else "person"
    seg = ('<div class="acc-seg-tabs" role="group" aria-label="Sheet view">'
           '<a class="acc-stab%s" href="?tab=grants&amp;sheetv=person#acc-sheet" aria-pressed="%s">By person</a>'
           '<a class="acc-stab%s" href="?tab=grants&amp;sheetv=tpl#acc-sheet" aria-pressed="%s">By template</a></div>' % (
               " on" if view == "person" else "", "true" if view == "person" else "false",
               " on" if view == "tpl" else "", "true" if view == "tpl" else "false"))
    head = ('<div class="acc-sec-head acc-sheet-head"><h2>Person access sheet <span class="chip acc">Run &middot; Approve per template</span></h2>%s</div>'
            '<p class="acc-muted acc-sheet-lede">Ticks are this person&rsquo;s own template grants (saved in one go, each change in the audit log). '
            '&#128274; = comes from an AD group, actions.yml or a whole-portal role: shown, changed elsewhere.</p>' % seg)
    try:
        entries = cfg.access.read()[0]["portal_template_access"] if getattr(cfg, "access", None) is not None else {}
    except Exception:  # pylint: disable=broad-except
        entries = {}
    actions = getattr(portal, "actions", {}) or {}
    tgrants = store.active_template_grants(now=now)
    pgrants = store.active_grants(now=now)
    if view == "tpl":
        keys = list(cat_rows or {})
        key = query.get("tpl") if query.get("tpl") in (cat_rows or {}) else (keys[0] if keys else "")
        opts = "".join('<option value="%s"%s>%s</option>' % (e(k), " selected" if k == key else "", e(r["name"]))
                       for k, r in sorted((cat_rows or {}).items(), key=lambda kr: kr[1]["name"].casefold()))
        pick = ('<form method="get" class="acc-sheet-find">%s%s<select name="tpl" class="acc-in-sel" aria-label="Template">%s</select>'
                '<button type="submit">Show</button></form>' % (hidden("tab", "grants"), hidden("sheetv", "tpl"), opts))
        if not key:
            return ('<section class="card acc-sec-card" id="acc-sheet">%s%s<p class="acc-muted">AAP&rsquo;s template list is not read yet.</p></section>'
                    % (head, pick))
        rows, who_l = who_can_run_rows(cfg, key, cat_rows[key], entries.get(key) or {}, tgrants, pgrants, actions, now)
        return ('<section class="card acc-sec-card" id="acc-sheet">%s%s<h3 class="acc-sheet-h3">Who can run %s <span class="acc-src">all sources</span></h3>%s'
                '</section>'
                % (head, pick, e(cat_rows[key]["name"]), who_can_run_table(rows, who_l)))

    q = (query.get("sheet") or "").strip()[:200]
    find = ('<form method="get" class="acc-sheet-find">%s<input type="search" name="sheet" class="acc-in-txt" value="%s" '
            'placeholder="Person: name, card CN or sAMAccountName (AD lookup)" aria-label="Person (AD lookup)">'
            '<button type="submit">Open sheet</button></form>' % (hidden("tab", "grants"), e(q)))
    people = []
    for g in tgrants:
        if g["target_type"] == "person" and (g.get("cn") or g["subject"]) not in people:
            people.append(g.get("cn") or g["subject"])
    chips = "".join('<a class="acc-qchip" href="?%s#acc-sheet">%s</a>' % (e(urlencode({"tab": "grants", "sheet": p})), e(p)) for p in people[:8])
    if not q:
        return ('<section class="card acc-sec-card" id="acc-sheet">%s%s%s</section>' % (
            head, find, ('<div class="acc-sheet-quick"><span class="acc-lbl">People with template grants</span>%s</div>' % chips) if chips else
            '<p class="acc-muted">Open a person to see every template they may run or approve, and where it comes from.</p>'))
    eff = grants_mod.effective_access(cfg, q, actor_cn=cn, now=now)
    person = eff["person"]
    pcn = person["cn"]
    guid = grants_mod._guid_str(person.get("object_guid"))
    roles_ok = {r["role"]: r["allowed"] for r in eff["roles"]}
    here = grants_mod.controller_of(cfg)            # re-gate 1590 #3: only this controller's grants are shown and changed
    mine = [g for g in tgrants if g["target_type"] == "person" and guid and grants_mod._guid_str(g.get("object_guid")) == guid
            and here and g.get("controller") == here]
    via_groups = [g for g in eff.get("template_grants") or () if g.get("target_type") == "group"]
    ad = getattr(cfg, "ad_groups", None)
    editable = bool(guid)
    body, had, n_with = [], [], 0
    for area, items in _by_area(cfg, cat_rows or {}):
        area_rows = []
        for key, row in items:
            appr = bool(row.get("workflow") and row.get("approval"))
            kind = "workflow" if key.startswith("wf_") else "job"
            intent = entries.get(key) or {}
            who_a = [a for a in actions.values() if (a.get("aap") or {}) == {"type": kind, "name": row["name"]} and isinstance(a.get("who"), list)]
            src, lock = [], {"run": "", "approve": ""}
            own = {"run": [], "approve": []}           # gate 1590 #4: every direct grant that gives it - unticking drops all
            for g in mine:
                for t in g.get("templates") or ():
                    if t["key"] == key and t["name"] == row["name"]:
                        for r in ("run", "approve"):
                            if t.get(r):
                                own[r].append(g)
            if own["run"] or own["approve"]:
                src.append(_src("per", "person"))
            for g in via_groups:
                for t in g.get("templates") or ():
                    if t["key"] == key and t["name"] == row["name"]:
                        for r in ("run", "approve"):
                            if t.get(r):
                                lock[r] = lock[r] or "group"
                        src.append(_src("grp", g["display_name"], "Template grant on the AD group %s" % g["display_name"]))
            for field, r in (("run_groups", "run"), ("approve_groups", "approve")):
                groups = intent.get(field) or []
                if groups and ad is not None:
                    try:
                        hit = [grp for grp, _a in ad.group_matches("templates", pcn, groups)]
                    except Exception:  # pylint: disable=broad-except
                        hit = []
                    for grp in hit[:2]:
                        lock[r] = lock[r] or "group"
                        src.append(_src("grp", grp, "Template group (Template access tab)"))
            if who_a:
                if any(p.casefold() == pcn.casefold() for a in who_a for p in a["who"]):
                    lock["run"] = lock["run"] or "who"
                    src.append(_src("who", "actions.yml who list"))
            elif roles_ok.get("run"):
                lock["run"] = lock["run"] or "portal"
                src.append(_src("yml", "whole portal", "A whole-portal Run (all.yml or a portal grant)"))
            if appr and roles_ok.get("approve"):
                lock["approve"] = lock["approve"] or "portal"
                if not roles_ok.get("run") or who_a:
                    src.append(_src("yml", "whole portal", "A whole-portal Approve (all.yml or a portal grant)"))

            def cell(r):
                if r == "approve" and not appr:
                    return '<span class="acc-muted" title="%s">&ndash;</span>' % ("No approval step in this workflow" if kind == "workflow" else "A job template has no approval step")
                if own[r]:
                    for g in own[r]:
                        had.append("%s|%s|%s" % (g["id"], key, r))
                    return '<label class="acc-ck"><input type="checkbox" name="tick" value="%s|%s" checked%s aria-label="%s on %s"></label>' % (
                        e(key), r, "" if editable else " disabled", grants_mod.ROLE_LABELS[r], e(row["name"]))
                if lock[r]:
                    label = {"group": "&#128274; group", "who": "&#128274; who", "portal": "&#128274; portal"}[lock[r]]
                    title = {"group": "Through an AD group - change it in AD or on the template",
                             "who": "Named in an actions.yml who list - change it in actions.yml",
                             "portal": "A whole-portal role (all.yml or a portal grant) - change it there"}[lock[r]]
                    return '<span class="acc-lock" title="%s">%s</span>' % (title, label)
                return '<label class="acc-ck"><input type="checkbox" name="tick" value="%s|%s|%s"%s aria-label="%s on %s"></label>' % (
                    e(key), r, e(row["name"]), "" if editable else " disabled", grants_mod.ROLE_LABELS[r], e(row["name"]))
            run_c, app_c = cell("run"), cell("approve")
            ug = (own["run"] or own["approve"] or [None])[0]
            until = _until_text(ug, now)[0] if ug is not None else ""
            has = bool(src)
            n_with += has
            area_rows.append('<tr data-has="%s" data-key="%s"><td><span class="nm" title="%s">%s</span><span class="sb">%s</span>%s</td>'
                             '<td class="ctr">%s</td><td class="ctr">%s</td><td class="mono acc-nowrap" title="%s">%s</td><td><div class="acc-chips">%s</div></td></tr>'
                             % ("1" if has else "0", e(key), e(row["name"]), e(row["name"]),
                                ("Workflow" if kind == "workflow" else "Job template") + (" · approval" if appr else ""),
                                "", run_c, app_c, e(until), e(until[:10]), "".join(src)))
        body.append('<tbody class="acc-sh-area" data-area="%s"><tr class="area"><td colspan="5"><button type="button" class="acc-area-t" '
                    'aria-expanded="true" title="Fold or open this area">&#9662; %s</button></td></tr>%s</tbody>' % (e(area), e(area), "".join(area_rows)))
    if not body:
        body.append('<tbody><tr><td colspan="5" class="acc-muted">AAP&rsquo;s template list is not read yet - Refresh from AAP.</td></tr></tbody>')
    whole = ", ".join(r["label"] for r in eff["roles"] if r["allowed"]) or "none"
    info = ('<div class="acc-sheet-who"><b class="mono">%s</b> %s <span class="acc-muted acc-small">%s &middot; whole-portal roles: %s</span></div>' % (
        e(pcn), _acct_tag(person.get("account_kind") or "standard", person.get("account_label") or ""),
        e(("AD: " + ", ".join(person.get("groups") or [])) if person.get("groups") else (person.get("name") or "")), e(whole)))
    note = "" if editable else ('<p class="note warn">This person was not found in AD with an objectGUID (AD down, or not picked from AD): '
                                'the sheet is read-only. Open it again when AD answers.</p>')
    tools = ('<div class="acc-sheet-tools"><button type="button" class="sm" id="acc-sh-expand" title="Open every area">Expand all</button>'
             '<button type="button" class="sm" id="acc-sh-only" aria-pressed="false" title="Show only templates this person may run or approve">'
             'Only with access (%d)</button></div>' % n_with)
    form = ('<form method="post" class="acc-sheet-form" id="acc-sheet-form">%s%s%s%s%s%s%s'
            '<div class="acc-tw"><table class="acc-t acc-sheet-t"><colgroup><col class="c-tpl"><col class="c-tick"><col class="c-tick">'
            '<col class="c-until"><col class="c-from"></colgroup><thead><tr><th>Template</th><th class="ctr">Run</th><th class="ctr">Approve</th>'
            '<th>Until</th><th>Comes from</th></tr></thead>%s</table></div>'
            '<div class="acc-sheet-bar" id="acc-sheet-bar"><span class="acc-pend" id="acc-sh-n">No changes</span>'
            '<span class="acc-sh-sum acc-muted" id="acc-sh-sum">Tick or untick, then save</span>%s'
            '<input type="text" name="reason" class="acc-in-txt acc-sh-reason" required placeholder="Reason (required)" aria-label="Reason (required)">'
            '<button type="submit" class="pri" name="op" value="grant-sheet" id="acc-sh-save"%s>Save changes</button>'
            '<button type="reset" class="ghost" id="acc-sh-undo">Undo</button></div>'
            '<p class="acc-cap">&#128274; = comes from AD groups, actions.yml or a whole-portal role: shown, never changed here. '
            'Approve only where the workflow has an approval step. New ticks get the expiry above; existing ones keep theirs.</p></form>' % (
                tok_field, hidden("revision_grants", str(revision_grants)), hidden("target_type", "person"), hidden("subject", pcn),
                hidden("object_guid", guid), hidden("expected_name", person.get("name") or pcn),
                "".join(hidden("had", h) for h in had), "".join(body), _sheet_expiry_html(now, cfg), "" if editable else " disabled"))
    # what they see: the actions they may run / approve now (the real checks), the bar trimmed when they get no portal View
    may = getattr(cfg, "may_run_action", None)
    cards = []
    if callable(may):
        for a in sorted(actions.values(), key=lambda a: str(a.get("title") or "").casefold()):
            try:
                run_ok = may(pcn, a, "run")
                app_ok = (a.get("aap") or {}).get("type") == "workflow" and may(pcn, a, "approve")
            except Exception:  # pylint: disable=broad-except
                run_ok = app_ok = False
            if run_ok or app_ok:
                cards.append((a.get("title") or a.get("name") or "", " + ".join(w for w, ok in (("Run", run_ok), ("Approve", app_ok)) if ok),
                              run_ok, app_ok))
    viewer = getattr(cfg, "viewer_133", None)
    limited = not (viewer(pcn) if callable(viewer) else True)
    log = []
    for rec in store.audit.read(limit=500):
        if (guid and grants_mod._guid_str(rec.get("object_guid")) == guid) or str(rec.get("cn") or rec.get("subject") or "").casefold() == pcn.casefold():
            p_cls, p_txt = _grant_audit_pill(rec)
            log.append('<li><time>%s</time><span class="acc-ev"><span class="chip %s">%s</span> %s <span class="acc-muted">by %s</span></span></li>' % (
                e(grants_mod._human_utc(rec.get("at") or "")), e(p_cls), e(p_txt), e(_grant_audit_detail(rec)), e(rec.get("actor") or "SYSTEM")))
        if len(log) >= 8:
            break
    side = ('<div class="acc-sheet-side"><section class="acc-side-card"><h3>What %s sees</h3>%s</section>'
            '<section class="acc-side-card"><h3>This person&rsquo;s log</h3>%s</section></div>' % (
                e(person.get("name") or pcn), _preview_html(pcn, cards, limited),
                ('<ul class="acc-log">%s</ul>' % "".join(log)) if log else '<p class="acc-muted">No access changes recorded for this person.</p>'))
    return ('<section class="card acc-sec-card" id="acc-sheet">%s%s%s<div class="acc-sheet-grid"><div class="acc-sheet-main">%s%s</div>%s</div></section>'
            % (head, find, info + note, tools, form, side))


def grants_tab(portal, cn, query):
    """1.154.0: Admin Access tab — AD lookup + quick role grant, read-only deploy policy status,
    effective access check, unified grants & all.yml baseline matrix, and append-only audit log."""
    cfg = portal.cfg
    store = getattr(cfg, "grant_store", None)
    if store is None:
        return '<p class="note bad">Portal grant storage is not available.</p>'
    now = store.now_fn()
    active_grants = store.active_grants(now=now)
    active_tgrants = store.active_template_grants(now=now)
    revision_grants = store.revision(now=now)
    cat_rows = portal.admin_catalog.state()[0] if getattr(portal, "admin_catalog", None) is not None else {}
    baseline = grants_mod.baseline_entries(cfg)
    audit_rows = store.audit.read(limit=100)
    policy = store.policy_state(cfg)
    allow_self_grant = policy["portal_access_allow_self_grant"]["effective"]
    token = portal.token(cn)
    tok_field = hidden("portal-token", token)

    err_key = query.get("err", "")
    msg_key = query.get("msg", "")
    msg_map = {
        "grant-add": ("ok", "Portal grant saved and active immediately."),
        "grant-add-self-warn": (
            "warn",
            "Portal grant saved. Warning: you are this target or a member of this AD group \u2014 while "
            "portal_access_allow_self_grant is off, this grant gives you no roles at all (View, Run, Approve, or Admin) "
            "(other group members are unaffected).",
        ),
        "grant-add-check-warn": (
            "warn",
            "Portal grant saved. Warning: could not verify your AD group membership \u2014 while "
            "portal_access_allow_self_grant is off, any grant you created gives you no roles at all (View, Run, Approve, or Admin).",
        ),
        "grant-remove": ("ok", "Portal grant removed immediately."),
        "grant-sheet": ("ok", "Person sheet saved: the changes apply immediately and are in the audit log."),
        "grant-sheet-self-warn": ("warn", "Saved. Warning: this is you - while portal_access_allow_self_grant is off, these ticks give you nothing."),
    }
    banner_html = ""
    if err_key == "not-saved":
        banner_html = (
            '<p class="note bad" role="alert">Not saved - check again. '
            'The grants below were reloaded from the grant file to show what is currently stored.</p>'
        )
    elif msg_key in msg_map:
        b_cls, b_txt = msg_map[msg_key]
        banner_html = '<p class="note %s" role="status" aria-live="polite">%s</p>' % (b_cls, e(b_txt))
    if getattr(store, "warning", ""):
        banner_html = '<p class="note warn" role="alert">%s</p>' % e(store.warning) + banner_html

    # AD search initial list (always include signed-in admin at top so self-grant status is immediately inspectable)
    dir_res = grants_mod.search_directory(cfg, "", limit=12)
    initial_ad = list(dir_res.get("results") or [])
    if not any(grants_mod.is_self_target(cfg, cn, x, check_ad=False) for x in initial_ad):
        initial_ad.insert(0, {
            "id": "self_admin",
            "target_type": "person",
            "account_kind": grants_mod.classify_account(cn, cn, "", "person"),
            "account_label": "Standard",
            "name": cn,
            "cn": cn,
            "sam": "",
            "upn": "",
            "dn": "",
            "email": "",
            "groups": list(cfg.admin_groups or ()),
            "member_count": None,
        })
    for x in initial_ad:
        x["is_self"] = grants_mod.is_self_target(cfg, cn, x, check_ad=False)
    selected = next((x for x in initial_ad if not x["is_self"]), initial_ad[0])
    sel_is_self = bool(selected.get("is_self"))

    ad_rows_html = []
    for idx, x in enumerate(initial_ad):
        is_sel_row = (x is selected) or (x["id"] == selected["id"])
        is_s = bool(x.get("is_self"))
        tag_lbl = ("You \u00b7 Self-grant on (flagged)" if allow_self_grant else "You \u00b7 Self-grant off") if is_s else x["account_label"]
        meta_parts = [p for p in (x.get("cn") or x.get("subject"), x.get("sam"), x.get("email")) if p]
        grp_line = ", ".join(x.get("groups") or ())
        ad_rows_html.append(
            '<button type="button" class="acc-ad-r%s%s" data-ad-id="%s" data-target-type="%s" data-subject="%s" '
            'data-display-name="%s" data-cn="%s" data-sam="%s" data-upn="%s" data-dn="%s" data-object-guid="%s" data-email="%s" '
            'data-kind="%s" data-kind-label="%s" data-is-self="%s" data-self-warn="">'
            '<span class="acc-ad-r-main">'
            '<span class="acc-ad-r-top"><b>%s</b> %s</span>'
            '<span class="acc-ad-r-sub">%s</span>'
            '%s'
            '</span>'
            '<span class="btn sm%s">%s</span>'
            '</button>' % (
                " sel" if is_sel_row else "",
                " is-self" if is_s else "",
                e(x["id"]),
                e(x["target_type"]),
                e(x.get("cn") or x.get("sam") or x["name"]),
                e(x["name"]),
                e(x.get("cn") or ""),
                e(x.get("sam") or ""),
                e(x.get("upn") or ""),
                e(x.get("dn") or ""),
                e(x.get("object_guid") or ""),
                e(x.get("email") or ""),
                e(x["account_kind"]),
                e(x["account_label"]),
                "1" if is_s else "0",
                e(x["name"]),
                _acct_tag(x["account_kind"], tag_lbl, is_self=is_s),
                e(" \u00b7 ".join(meta_parts)),
                '<span class="acc-ad-r-grps">Groups: %s</span>' % e(grp_line) if grp_line else "",
                " pri" if is_sel_row else "",
                "\u2713 Active" if is_sel_row else "Select",
            )
        )

    # Policy settings HTML (Zone 0 — read-only deploy settings)
    def _policy_card(pol_key, title, desc, on_text, off_text):
        p = policy[pol_key]
        eff = bool(p["effective"])
        meta = "%s: %s \u00b7 %s" % (pol_key, "true" if eff else "false", p["source"])
        return (
            '<div class="acc-policy-item" data-policy-setting="%s">'
            '<div class="acc-pol-head">'
            '<div class="acc-pol-title"><strong>%s</strong><small>%s</small></div>'
            '<span class="chip %s">%s</span>'
            '</div>'
            '<div class="acc-pol-meta">%s</div>'
            '</div>' % (
                e(pol_key),
                e(title), e(desc),
                "warn" if (pol_key == "portal_access_allow_self_grant" and eff) else ("ok" if eff else "ro"),
                e(on_text if eff else off_text),
                e(meta),
            )
        )

    policy_html = (
        '<section class="card acc-policy-card" aria-label="Access policy settings">'
        '<div class="acc-sec-head">'
        '<h2>Access Policy <span class="chip ro">Read-only &middot; deploy settings</span></h2>'
        '<p>Set in <span class="mono">all.yml</span> + <b>Site portal - deploy</b> (not changeable live from this page).</p>'
        '</div>'
        '<div class="acc-policy-grid">%s%s</div>'
        '</section>' % (
            _policy_card(
                "portal_access_allow_self_grant",
                "Allow admins to grant roles to themselves",
                "When OFF, a grant gives nothing at all (View, Run, Approve, or Admin) to the admin who made it (direct or through a group grant).",
                "On \u2014 self-grants active (flagged)",
                "Off \u2014 enforced at use time",
            ),
            _policy_card(
                "portal_allow_self_approval",
                "Allow approvers to approve their own runs",
                "When OFF, another approver must decide workflows you started (two-person control).",
                "On \u2014 self-approval allowed",
                "Off \u2014 two-person control",
            ),
        )
    )

    # 1.159.0: what the picked target holds now - asked when one is picked (the shared AD search quota), never on page load
    eff_now_text = "Pick a person in the list: what they hold now shows here."

    # Zone 1: Master-Detail AD Lookup & Quick Role Grant
    ad_live_chip = ('<span class="chip ok">&#10003; AD live</span>'
                    if dir_res.get("ad_live") else '<span class="chip ro">AD offline &middot; manual CN/group entry</span>')
    ed_chip_cls = "warn" if sel_is_self else "acc"
    ed_chip_txt = ("\u26a0 Self-grant (flagged)" if (sel_is_self and allow_self_grant)
                   else ("\u26a0 Self-grant off (warning)" if sel_is_self else "Ready to grant"))

    self_warn_text = (
        'Self-granting is enabled in <span class="mono">all.yml</span>. Grants issued to your own identity '
        '(<span class="mono">%s</span>) are flagged <span class="chip warn">self-grant</span>.'
        if allow_self_grant else
        'You are signed in as <span class="mono">%s</span> and <span class="mono">portal_access_allow_self_grant</span> is off '
        '(set in all.yml + Site portal - deploy). Any grant you make gives you no roles at all (View, Run, Approve, or Admin) '
        '(other members of an AD group still receive the grant).'
    ) % e(cn)

    zone1_html = (
        '<section class="card acc-console" id="acc-console" aria-label="AD search and role grant console">'
        '<div class="acc-console-bar">'
        '<h2>AD Lookup &amp; Quick Role Grant <span class="chip acc">Immediate &middot; no redeploy</span></h2>'
        '<div class="acc-console-meta">'
        '<span class="mono acc-muted">Signed in: <b>%s</b> &middot; %s</span>%s'
        '</div>'
        '</div>'
        '<div class="acc-console-split">'
        '<div class="acc-console-left">'
        '<div class="acc-search-row">'
        '<input type="search" id="acc-ad-q" class="acc-in-txt" value="" placeholder="Search AD: name, card CN, sAMAccountName, email, or AD group..." aria-label="Search Active Directory">'
        '<button type="button" id="acc-ad-search">Search</button>'
        '<button type="button" id="acc-ad-reset">All</button>'
        '</div>'
        '<div class="acc-ad-status" id="acc-ad-status" aria-live="polite">%s</div>'
        '<div class="acc-ad-rows" id="acc-ad-rows">%s</div>'
        '<div class="acc-lbl">Effective now (before this grant)</div><p class="acc-eff-now" id="acc-eff-now" aria-live="polite">%s</p>'
        '<div class="acc-lbl">What <span id="acc-pv-name">%s</span> will see</div><div id="acc-pv-host">%s</div>'
        '<details class="acc-manual">'
        '<summary>Enter CN, sAMAccountName, or AD group manually</summary>'
        '<div class="acc-manual-body">'
        '<form method="post" class="acc-manual-form">%s'
        '<div class="acc-manual-grid">'
        '<label><span class="acc-lbl">Target type</span><select name="target_type" class="acc-in-sel">'
        '<option value="person">AD Person (Standard / SA)</option><option value="group">AD Group</option></select></label>'
        '<label><span class="acc-lbl">Account kind</span><select name="account_kind" class="acc-in-sel">'
        '<option value="standard">Standard</option><option value="sa">SA admin account</option><option value="group">AD Group</option></select></label>'
        '</div>'
        '<label><span class="acc-lbl">Card CN / sAMAccountName / Group</span>'
        '<input type="text" name="subject" class="acc-in-txt" required placeholder="e.g. REID.MARCUS.T.1098234567, elena.vance.sa, or SITEA-NetOps"></label>'
        '<label><span class="acc-lbl">Display name (optional)</span>'
        '<input type="text" name="display_name" class="acc-in-txt" placeholder="e.g. Reid, Marcus T."></label>'
        '<div class="acc-manual-roles">'
        '<label><input type="checkbox" name="roles" value="view"> View</label>'
        '<label><input type="checkbox" name="roles" value="run"> Run</label>'
        '<label><input type="checkbox" name="roles" value="approve"> Approve</label>'
        '<label><input type="checkbox" name="roles" value="admin"> Admin (page only)</label>'
        '</div>'
        '<div class="acc-form-split">'
        '<label><span class="acc-lbl">Expiry</span><select name="expiry" class="acc-in-sel">'
        '<option value="8h">8 hours</option><option value="1d">1 day</option><option value="7d">7 days</option><option value="none">None</option></select></label>'
        '<label><span class="acc-lbl">Reason *</span><input type="text" name="reason" class="acc-in-txt" required placeholder="Ticket or note..."></label>'
        '</div>'
        '<button type="submit" class="pri sm" name="op" value="grant-add">Grant manual target</button>'
        '</form>'
        '</div>'
        '</details>'
        '</div>'
        '<form method="post" class="acc-console-right" id="acc-grant-form">%s'
        '%s%s%s%s'
        '<div class="acc-ed-head">'
        '<div>'
        '<div class="acc-lbl">Selected AD target</div>'
        '<strong id="acc-ed-name" class="acc-ed-name">%s</strong>'
        '<div class="mono acc-ed-meta" id="acc-ed-meta">%s</div>'
        '</div>'
        '<span class="chip %s" id="acc-ed-chip">%s</span>'
        '</div>'
        '<div class="acc-self-warn" id="acc-self-warn" role="status"%s>'
        '<b>&#9888; Self-grant notice</b>'
        '<span id="acc-self-warn-body">%s</span>'
        '</div>'
        '<div class="acc-lbl">Where</div>'
        '<div class="acc-where" role="radiogroup" aria-label="Where the grant applies">'
        '<label class="acc-wopt"><input type="radio" name="where" value="portal" checked><span>Whole portal</span></label>'
        '<label class="acc-wopt"><input type="radio" name="where" value="templates"><span>Only these templates</span></label>'
        '</div>'
        '<div class="acc-where-tpl" id="acc-where-tpl"><div class="acc-lbl">Templates <span class="acc-muted">(pick list from AAP - never typed)</span></div>%s</div>'
        '<div class="acc-toggle-bar" id="acc-roles">'
        '<label class="acc-rtgl"><input type="checkbox" name="roles" value="view" id="acc-rv"><span><strong>View</strong><small>Read portal &amp; reports</small></span></label>'
        '<label class="acc-rtgl"><input type="checkbox" name="roles" value="run" id="acc-rr"><span><strong>Run</strong><small>Launch AAP actions</small></span></label>'
        '<label class="acc-rtgl"><input type="checkbox" name="roles" value="approve" id="acc-rap"><span><strong>Approve</strong><small>Approve workflows</small></span></label>'
        '<label class="acc-rtgl adm"><input type="checkbox" name="roles" value="admin" id="acc-rad"><span><strong>Admin</strong><small>Admin page only &mdash; never grants Run</small></span></label>'
        '</div>'
        '<div class="acc-form-split">'
        '<div><label class="acc-lbl" for="acc-exp">Optional expiry</label>'
        '<select id="acc-exp" name="expiry" class="acc-in-sel">'
        '<option value="8h" selected>8 hours</option><option value="1d">1 day</option><option value="7d">7 days</option><option value="none">None (until removed)</option>'
        '<option value="date">Date&hellip;</option></select>'
        '<input type="date" name="until" id="acc-until" class="acc-in-txt acc-until" aria-label="Expiry date (end of that day)" min="%s" max="%s">'
        '<span class="acc-until-note acc-muted" id="acc-until-note">Date: until the end of that day (%s)</span></div>'
        '<div><label class="acc-lbl" for="acc-reason">Reason <span class="acc-req">* required</span></label>'
        '<input type="text" id="acc-reason" name="reason" class="acc-in-txt" required placeholder="Ticket or troubleshooting note..."></div>'
        '</div>'
        '<div class="acc-ed-foot">'
        '<span class="acc-ed-note" id="acc-ed-note">Applies immediately and writes an append-only audit log entry.</span>'
        '<button type="submit" class="pri" id="acc-grant-btn" name="op" value="grant-add">Grant portal access &#8594;</button>'
        '</div>'
        '</form>'
        '</div>'
        '</section>' % (
            e(cn),
            "Self-grant on (all.yml)" if allow_self_grant else "Self-grant off (all.yml)",
            ad_live_chip,
            e(dir_res.get("status") or ""),
            "".join(ad_rows_html),
            e(eff_now_text),
            e(selected["name"]),
            _preview_html(selected["name"], [], True),
            tok_field,
            tok_field,
            hidden("target_type", selected["target_type"]),
            hidden("subject", selected.get("cn") or selected.get("sam") or selected["name"]),
            hidden("object_guid", selected.get("object_guid") or ""),
            hidden("expected_name", selected.get("name") or ""),
            e(selected["name"] + (" (You \u2014 signed in)" if sel_is_self else "")),
            e(" \u00b7 ".join(p for p in (selected.get("cn") or selected.get("sam"), selected.get("sam"), selected["account_label"]) if p)),
            ed_chip_cls,
            e(ed_chip_txt),
            "" if sel_is_self else " hidden",
            self_warn_text,
            _picker_html(cfg, cat_rows),
            e(grants_mod._iso_utc(now)[:10]),
            e(grants_mod._iso_utc(now + (grants_mod.MAX_UNTIL_DAYS - 1) * 86400)[:10]),
            e(str(getattr(cfg, "tz", None) or "UTC")),
        )
    )

    # Zone 2: Effective Access Check ("Why can't X approve?")
    eff_query = (query.get("eff") or "").strip() or cn
    eff = grants_mod.effective_access(cfg, eff_query, actor_cn=cn, now=now)
    quick_people = []
    seen_qp = set()
    for p_cand in ([{"name": "%s (you)" % cn, "q": cn}]
                   + [{"name": x["name"], "q": x.get("cn") or x.get("sam") or x["name"]}
                      for x in initial_ad if x["target_type"] == "person"]):
        qk = p_cand["q"].casefold()
        if qk and qk not in seen_qp:
            seen_qp.add(qk)
            quick_people.append(p_cand)
        if len(quick_people) >= 5:
            break

    qchips_html = "".join(
        '<button type="button" class="acc-qchip%s" data-eff="%s">%s</button>' % (
            " on" if qp["q"].casefold() == eff_query.casefold() else "",
            e(qp["q"]),
            e(qp["name"]),
        ) for qp in quick_people
    )
    eff_p = eff["person"]
    eff_banner_html = (
        '<b>%s</b> (<span class="mono">%s</span>%s) &mdash; %s' % (
            e(eff_p["name"]),
            e(eff_p["cn"] or eff_query),
            (" \u00b7 " + e(eff_p["sam"])) if eff_p.get("sam") else "",
            e(eff["summary"]),
        )
    )
    prov_rows_html = []
    for r in eff["roles"]:
        if r["can_fix"]:
            act_html = (
                '<button type="button" class="sm acc-fix-btn" data-acc-fix="%s" data-acc-cn="%s" '
                'data-acc-name="%s" data-acc-sam="%s" data-acc-dn="%s" data-acc-guid="%s" data-acc-kind="%s">+ Grant %s &#8594;</button>' % (
                    e(r["role"]),
                    e(eff_p["cn"]),
                    e(eff_p["name"]),
                    e(eff_p.get("sam") or ""),
                    e(eff_p.get("dn") or ""),
                    e(eff_p.get("object_guid") or ""),
                    e(eff_p.get("account_kind") or "standard"),
                    e(r["label"]),
                )
            )
        elif r["fix_blocked_self"]:
            act_html = '<span class="chip ro">Self-grant off (all.yml)</span>'
        else:
            act_html = '<span class="mono acc-muted">&mdash;</span>'
        prov_rows_html.append(
            '<div class="acc-prov-row%s">'
            '<div>%s</div>'
            '<div><span class="chip %s">%s</span></div>'
            '<div class="acc-pr-why">%s</div>'
            '<div class="acc-pr-act">%s</div>'
            '</div>' % (
                "" if r["allowed"] else " is-no",
                _role_badge(r["role"]),
                "ok" if r["allowed"] else "crit",
                "\u2713 Allowed" if r["allowed"] else "\u2715 Denied",
                e(r["why"]),
                act_html,
            )
        )

    zone2_html = (
        '<section class="card acc-prov-card" aria-label="Effective access provenance check">'
        '<div class="acc-prov-top">'
        '<h2>Effective Access Check &mdash; &ldquo;Why can&rsquo;t X approve?&rdquo;</h2>'
        '<span class="chip info">Shows exact all.yml + portal grant provenance</span>'
        '</div>'
        '<form method="get" class="acc-prov-controls" id="acc-eff-form">'
        '%s'
        '<input type="search" id="acc-eff-in" name="eff" class="acc-in-txt acc-eff-in" value="%s" placeholder="Type person name, CN, or sAMAccountName..." aria-label="Check effective access">'
        '<button type="submit" id="acc-eff-btn">Check access</button>'
        '%s'
        '</form>'
        '<div id="acc-eff-banner" class="acc-eff-banner">%s</div>'
        '<div class="acc-prov-table" id="acc-prov-table">'
        '<div class="acc-prov-hdr"><div>Role</div><div>Effective</div><div>Why (all.yml &amp; portal grant trace)</div><div>Quick action</div></div>'
        '%s'
        '</div>'
        '</section>' % (
            hidden("tab", "grants"),
            e(eff_query),
            qchips_html,
            eff_banner_html,
            "".join(prov_rows_html),
        )
    )

    # Zone 3 (Mockup B): Unified Current Portal Grants & all.yml Baseline Matrix
    src_filter = query.get("src", "all")
    if src_filter not in ("all", "portal", "templates", "allyml"):
        src_filter = "all"

    def _role_cells(role_list):
        rset = set(role_list or ())
        specs = (("view", "on-v", "View"), ("run", "on-r", "Run"), ("approve", "on-ap", "Appr"), ("admin", "on-ad", "Adm*"))
        return "".join(
            '<span class="acc-mr-cell %s">%s</span>' % (cls, lbl) if rk in rset else '<span class="acc-mr-cell">&mdash;</span>'
            for rk, cls, lbl in specs
        )

    matrix_rows = []
    for g in active_grants:
        rem_txt, soon = grants_mod.format_remaining(g.get("expires_at_ts"), now)
        hide_attr = " hidden" if src_filter in ("allyml", "templates") else ""
        self_chip = ' <span class="chip warn">self-grant</span>' if g.get("self_grant") else ""
        sub_line = " \u00b7 ".join(p for p in (g.get("cn") or g["subject"], g.get("sam")) if p)
        matrix_rows.append(
            '<div class="acc-m-row src-portal%s" data-acc-row-src="portal"%s>'
            '<div>'
            '<div class="acc-m-name"><b>%s</b> %s%s</div>'
            '<div class="mono acc-muted">%s</div>'
            '</div>'
            '<div><span class="chip acc">Portal grant</span></div>'
            '<div class="acc-m-roles">%s</div>'
            '<div>'
            '<div class="acc-m-reason">&ldquo;%s&rdquo;</div>'
            '<div class="mono acc-m-meta">By %s &middot; %s &middot; <b class="%s">%s</b></div>'
            '</div>'
            '<div class="acc-m-act">'
            '<form method="post" class="acc-rm-form">%s%s'
            '<button type="submit" class="sm deny" name="op" value="grant-remove">&#10005; Remove</button>'
            '</form>'
            '</div>'
            '</div>' % (
                " exp-soon" if soon else "",
                hide_attr,
                e(g["display_name"]),
                _acct_tag(g["account_kind"], grants_mod.account_label_for(g["account_kind"], g.get("member_count"))),
                self_chip,
                e(sub_line),
                _role_cells(g["roles"]),
                e(g["reason"]),
                e(g["granted_by"]),
                e(grants_mod._human_utc(g["granted_at"])),
                "acc-exp-soon" if soon else "acc-exp-ok",
                e(rem_txt),
                tok_field,
                hidden("grant_id", g["id"]),
            )
        )

    # 1.159.0: template-scoped grants - Where = the templates, each with what it gives; a renamed / gone template: stale
    for g in active_tgrants:
        rem_txt, soon = grants_mod.format_remaining(g.get("expires_at_ts"), now)
        hide_attr = "" if src_filter in ("all", "templates") else " hidden"
        lines = []
        for t in g.get("templates") or ():
            row_now = (cat_rows or {}).get(t["key"])
            stale = row_now is None or row_now.get("name") != t["name"]
            lines.append('<span class="acc-m-tpl%s" title="%s">%s: %s%s</span>' % (
                " stale" if stale else "", e(t["key"]), e(t["name"]), e(_gives(t)),
                " · stale - adds nobody" if stale else ""))
        n_t = len(g.get("templates") or ())
        sub_line = " · ".join(p for p in (g.get("cn") or g["subject"], g.get("sam")) if p)
        matrix_rows.append(
            '<div class="acc-m-row src-portal src-tpl%s" data-acc-row-src="templates"%s>'
            '<div><div class="acc-m-name"><b>%s</b> %s%s</div><div class="mono acc-muted">%s</div></div>'
            '<div><span class="chip acc">%d template%s</span></div>'
            '<div class="acc-m-tpls">%s</div>'
            '<div><div class="acc-m-reason">&ldquo;%s&rdquo;</div>'
            '<div class="mono acc-m-meta">By %s &middot; %s &middot; <b class="%s">%s</b></div></div>'
            '<div class="acc-m-act"><a class="btn sm" href="?%s#acc-sheet" title="Open this person&rsquo;s sheet to change single ticks">Edit</a>'
            '<form method="post" class="acc-rm-form">%s%s<button type="submit" class="sm deny" name="op" value="grant-remove">&#10005; Remove</button></form>'
            '</div></div>' % (
                " exp-soon" if soon else "", hide_attr, e(g["display_name"]),
                _acct_tag(g["account_kind"], grants_mod.account_label_for(g["account_kind"], g.get("member_count"))),
                ' <span class="chip warn">self-grant</span>' if g.get("self_grant") else "",
                e(sub_line), n_t, "" if n_t == 1 else "s", "".join(lines), e(g["reason"]), e(g["granted_by"]),
                e(grants_mod._human_utc(g["granted_at"])), "acc-exp-soon" if soon else "acc-exp-ok",
                e(("until " + g["until"] + " · " + rem_txt) if g.get("until") else rem_txt),
                e(urlencode({"tab": "grants", "sheet": g.get("cn") or g["subject"]})) if g["target_type"] == "person" else "tab=grants",
                tok_field, hidden("grant_id", g["id"])))

    for b in baseline:
        hide_attr = " hidden" if src_filter in ("portal", "templates") else ""
        is_adm = "admin" in b["roles"]
        matrix_rows.append(
            '<div class="acc-m-row src-allyml" data-acc-row-src="allyml"%s>'
            '<div>'
            '<div class="acc-m-name"><b>%s</b> %s</div>'
            '<div class="mono acc-muted">%s</div>'
            '</div>'
            '<div><span class="chip ro">&#128274; from all.yml</span><div class="mono acc-yml-var">%s</div></div>'
            '<div class="acc-m-roles">%s</div>'
            '<div><span class="acc-muted">Read-only Ansible baseline%s</span></div>'
            '<div class="acc-m-act"><span class="mono acc-muted">Read-only</span></div>'
            '</div>' % (
                hide_attr,
                e(b["name"]),
                _acct_tag(b["account_kind"], b["account_label"]),
                e(b["subject"]),
                e(b["var_name"]),
                _role_cells(b["roles"]),
                " (Admin = Admin page only)" if is_adm else "",
            )
        )

    total_rules = len(active_grants) + len(active_tgrants) + len(baseline)
    empty_matrix = "" if matrix_rows else '<div class="acc-m-empty">No portal grants or baseline rules configured yet.</div>'

    zone3_html = (
        '<section class="card acc-sec-card" aria-label="Current Portal Grants and all.yml Baseline">'
        '<div class="acc-sec-head">'
        '<h2>Current Portal Grants &amp; <span class="mono">all.yml</span> Baseline '
        '<span class="chip acc" id="acc-m-total">%d total (%d portal &middot; %d all.yml)</span></h2>'
        '<p>Live portal grants can be removed immediately. Entries marked <span class="chip ro">&#128274; from all.yml</span> are read-only baseline config. '
        'Grants only <b>add</b> access, never remove <span class="mono">all.yml</span> access. <b>Adm*</b> = Admin page only (no Run).</p>'
        '</div>'
        '<div class="acc-filter-bar">'
        '<div class="acc-seg-tabs" role="group" aria-label="Filter by source">'
        '<a class="acc-stab%s" href="?tab=grants&amp;src=all" data-acc-src="all" aria-pressed="%s">All sources (%d)</a>'
        '<a class="acc-stab%s" href="?tab=grants&amp;src=portal" data-acc-src="portal" aria-pressed="%s">Whole portal (%d)</a>'
        '<a class="acc-stab%s" href="?tab=grants&amp;src=templates" data-acc-src="templates" aria-pressed="%s">Templates only (%d)</a>'
        '<a class="acc-stab%s" href="?tab=grants&amp;src=allyml" data-acc-src="allyml" aria-pressed="%s">from all.yml (%d)</a>'
        '</div>'
        '<a class="btn pri sm" href="#acc-console">+ Grant new portal role &#8595;</a>'
        '</div>'
        '<div class="acc-matrix-wrap" id="acc-matrix-wrap">'
        '<div class="acc-m-hdr">'
        '<div>Person or AD Group</div><div>Source</div><div>Roles (View / Run / Approve / Admin)</div><div>Who / When / Expiry / Reason</div><div>Action</div>'
        '</div>'
        '%s%s'
        '</div>'
        '</section>' % (
            total_rules, len(active_grants) + len(active_tgrants), len(baseline),
            " on" if src_filter == "all" else "", "true" if src_filter == "all" else "false", total_rules,
            " on" if src_filter == "portal" else "", "true" if src_filter == "portal" else "false", len(active_grants),
            " on" if src_filter == "templates" else "", "true" if src_filter == "templates" else "false", len(active_tgrants),
            " on" if src_filter == "allyml" else "", "true" if src_filter == "allyml" else "false", len(baseline),
            "".join(matrix_rows),
            empty_matrix,
        )
    )

    # Zone 4: Append-Only Audit Log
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

    zone4_html = (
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

    return (
        '<div class="acc-app" data-portal-path="%s" data-allow-self-grant="%s" data-actor-cn="%s">'
        '%s%s%s%s%s%s'
        '<div class="acc-toast" id="acc-toast" role="status" aria-live="polite"></div>'
        '</div>' % (
            e(cfg.path),
            "1" if allow_self_grant else "0",
            e(cn),
            banner_html,
            policy_html,
            zone1_html,
            zone2_html,
            zone3_html + person_sheet_html(portal, cn, query, store, now, cat_rows, tok_field, revision_grants),
            zone4_html,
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
    return (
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


def group_box(field, label, own, defaults, groups, key):
    # Checked chips are submitted. Unchecking one removes it even with scripting disabled.
    chips = "".join('<label class="gchip"><input type="checkbox" checked name="%s" value="%s">%s%s</label>' %
                    (field, e(n), e(n), ' <span class="n">%d</span>' % groups[n]["count"] if groups.get(n, {}).get("found") else "") for n in own)
    ident = key + "-" + field
    return ('<div><label class="lbl" for="%s">%s</label><div class="gwrap"><div class="gbox">%s'
            '<input id="%s" name="add_%s" list="directory" placeholder="Add an AD group" autocomplete="off"></div></div>'
            '<p class="hint">+ the defaults in all.yml%s</p></div>' %
            (ident, label, chips, ident, field, ": " + e(", ".join(defaults)) if defaults else ""))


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
    boxes = group_box("run_groups", "Who can run it", intent["run_groups"], cfg.requester_groups, groups, key)
    if row["approval"]:
        boxes += group_box("approve_groups", "Who can approve it", intent["approve_groups"], cfg.approver_groups, groups, key)
    return ('<li id="%s"><form method="post" class="card arow %s tint-%s">%s%s<div class="what">'
            '<div class="top"><span class="ico">%s</span><h3>%s</h3></div><div class="chips2">%s</div>'
            '<dl class="described">%s</dl><div class="lab">%s</div><div class="facts2"><span>AAP <b>%s</b></span>'
            '<span>ID <b>%s</b></span><span>%s</span></div><div class="opts">%s</div><div class="aline %s"><span>%s</span></div>%s'
            '</div><div class="who2">%s<div class="savebar"><button class="pri" name="op" value="save">Save access</button>'
            '<button type="reset" hidden>Cancel</button><span class="state" aria-live="polite">%s</span></div></div></form></li>' %
            (key, style, e(tint), form_fields, hidden("id", key) + hidden("template", row["name"]), glyph(icon), e(title), badges,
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
              "access_changed": "Access changed", "look_changed": "Look changed", "export": "Exported",
              "portal_grant_added": "Access changed", "portal_grant_removed": "Access changed",
              "portal_grant_expired": "Access changed", "portal_grant_changed": "Access changed",
              "ops_groups_changed": "Groups changed"}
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
        if event == "look_changed":
            target = "Default portal look"
            before = LOOK_NAMES.get(rec.get("before"), rec.get("before") or "")
            after = LOOK_NAMES.get(rec.get("after"), rec.get("after") or "")
            detail = ("Restored %s (was %s)" % (after, before)) if rec.get("undo") else ("%s -> %s" % (before, after))
        if event == "ops_groups_changed":
            target = "Operations groups (%s)" % (rec.get("page") or "VI & NetApp")
            detail = rec.get("detail") or ""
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
                                         for v in ("Launched", "Approved", "Denied", "Refused", "Access changed", "Groups changed", "Look changed", "Exported")))
    return filters + '<input type="search" name="q" aria-label="Search activity" value="%s"><button>Search</button></form>' % e(term) + table(
        ["Time (UTC)", "Who", "Event", "Template", "Detail"], "".join(rows)) + ("" if rows else '<p class="empty">No matching activity.</p>')


def button(fields, op, title):
    return '<form method="post">%s<button name="op" value="%s">%s</button></form>' % (fields, op, title)


def page_access_tab(cfg, cn, nav, doc, fields, groups):
    notice = ("Every page follows its grants. Portal admins always have access." if cfg.page_access_enforce else
              "A page follows its grants as soon as it has one. Pages with none keep today's access.")
    legacy = {"demands": "Portal admins and configured groups" if any(cfg.page_seeds.get("demands", {}).values())
              else "Portal admins only",
              "zta": "Portal readers can view. " + ("Runners can edit." if cfg.requesters or cfg.requester_groups
                                                   else "Readers can edit.")}
    audit = doc.get("page_audit", {})
    data = {"pages": [{"id": key, "label": page["label"], "levels": page["levels"], "category": page["category"],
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
              notice, "<small>Portal admins always have access. Edit includes View.</small>", e(cn), e(cfg.path), e(access.denied_message(cfg, "demands")), fields))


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
            ("page-access", "admin", "Page access"), ("groups", "users", "Groups"), ("appearance", "setup", "Appearance"), ("activity", "report", "Activity"))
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
              '<h1>Who may run what</h1><p class="lede">Every template the portal’s AAP account can see. Give each one the AD groups that may run it '
              'and approve its steps. The portal checks these groups before it launches.</p><p><b>Access</b> &mdash; %s</p></div>'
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
                   'templates again (or import a backup) to give access here.</div>' %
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
        body = grants_tab(portal, cn, query)
    elif tab == "appearance":
        body = appearance_tab(cfg, portal.token(cn), query)
    elif tab == "activity":
        body = activity_tab(portal.log, query)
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
                    '<a class="btn sm" href="?tab=grants&amp;sheetv=tpl&amp;tpl=%s#acc-sheet">Open on Access &rarr;</a></details>'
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
    dns = [name for levels in pages.values() for row in levels.values() for name in row["group"]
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


def _posted_templates(rows, form, run_keys, approve_keys):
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
    run, app = _split(run_keys), _split(approve_keys)
    out = []
    for key in sorted(run | app):
        if not grants_mod.TEMPLATE_KEY_RE.match(str(key)):
            raise ValueError("Invalid template.")
        row = rows.get(key)
        if row is None:
            raise ValueError("A picked template is no longer in AAP. Reload the page and pick again.")
        if names.get(key, (form.get("tn_" + key) or [""])[-1]) != row["name"]:
            raise ValueError("This template is now named %s in AAP. Reload the page and review it before saving." % row["name"])
        if key in app and not (row.get("workflow") and row.get("approval")):
            raise ValueError("Approve is only for a workflow with an approval step (%s)." % row["name"])
        out.append({"key": key, "name": row["name"], "run": key in run, "approve": key in app})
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


def submit(portal, cn, form, now):
    """Return (status, body, attachment name). Apply only the exact, reviewed replacement."""
    def get(name):
        return (form.get(name) or [""])[-1]

    cfg, op = portal.cfg, get("op")
    # 1.154.0: Live portal access grants work independently of AAP availability; policy switches are deploy-only.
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
            add_run, add_app = [], []
            for raw in ticked:
                key, _sep, role = str(raw).partition("|")
                if (key, role) in had_pairs:
                    continue
                tagged = key + ("|" + add_names[key] if key in add_names else "")
                if role == "run":
                    add_run.append(tagged)
                elif role == "approve":
                    add_app.append(tagged)
                else:
                    raise ValueError("Invalid change list.")
            adds = _posted_templates(rows, form, add_run, add_app) if (add_run or add_app) else []
            res = grant_store.save_sheet(cfg, cn, dict(target, target_type="person"), adds, drops, expiry, get("reason"),
                                         get("revision_grants"), until_ts=until_ts)
            return 303, "grant-sheet-self-warn" if (res.get("self_grant") and not getattr(cfg, "access_allow_self_grant", False)) else "grant-sheet", ""
        if op == "grant-add":
            # Submit selector + search-picked objectGUID & shown name; canonical identity is resolved server-side from AD.
            if get("where") == "templates":
                rows = _current_catalog(portal)
                templates = _posted_templates(rows, form, form.get("t_run") or [], form.get("t_approve") or [])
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
        grant_store.remove_grant(get("grant_id"), cn, reason=get("reason"), cfg=cfg)
        return 303, "grant-remove", ""
    # 1.140.0: live site default portal look works independently of AAP availability.
    if op in ("default-look", "undo-default-look"):
        look_store = getattr(cfg, "look_store", None)
        if look_store is None:
            raise ValueError("Default look storage is not available.")
        rev = get("look_revision")
        if op == "default-look":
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
            add = get("add_" + field).strip()
            row[field] = list(form.get(field, []))
            if add and add not in row[field]:
                row[field].append(add)
        for field in ("on_portal", "confirm_again"):
            row[field] = field in form
        access.validate(dict(doc, portal_template_access={key: row}), rows)
        new = dict(doc, portal_template_access={**old, key: row})
    elif op in ("preview", "apply"):
        new = access.parse_import(get("document"), rows)
        validate_page_groups(cfg, new.get("portal_page_access", {}))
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
