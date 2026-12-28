# -*- coding: utf-8 -*-
"""1.138.0: Read-only "My access" model for the site portal (/portal/access, /portal/api/access).

Security invariants:
- Strictly read-only: never writes files, never mutates access.json, never calls LDAP/AAP write APIs.
- Shows NOTHING the signed-in user may not see:
  * Never reveals other users' CNs or names (never dumps portal_viewers, portal_runners, portal_approvers,
    portal_admins, or any action's 'who' list).
  * Never reveals LDAP bind credentials, AAP token, raw DC hostnames/IPs, or raw exception traces.
  * Never reveals admin group names or member counts to non-admins.
  * For limited-access users (in only via admin or saved template group), never lists templates they do
    not have access to.
  * When AD is unread, failed, or expired and a role has AD groups configured (and user is not in a
    named list), reports that role honestly as 'unk' (Not known) — never guessing green/granted.
Standard library only."""
import re
import time

try:
    import site_ad_groups
except ImportError:
    site_ad_groups = None

VERSION = "1.138.0"

ROLE_ORDER = ("viewer", "runner", "approver", "admin")
ROLE_META = {
    "viewer": {
        "title": "Viewer",
        "short": "Read portal and reports",
        "named": "portal_viewers",
        "groups": "portal_view_groups",
    },
    "runner": {
        "title": "Runner",
        "short": "Launch actions you are permitted to run",
        "named": "portal_runners",
        "groups": "portal_run_groups",
    },
    "approver": {
        "title": "Approver",
        "short": "Approve or deny pending workflows (two-person)",
        "named": "portal_approvers",
        "groups": "portal_approve_groups",
    },
    "admin": {
        "title": "Admin",
        "short": "Manage per-template access on /portal/admin",
        "named": "portal_admins",
        "groups": "portal_admin_groups",
    },
}


def short_cn(cn):
    """Display-friendly short name from a card CN like DOE.JANE.Q.1234567890 -> DOE, JANE."""
    s = str(cn or "").strip()
    if not s:
        return ""
    parts = [p for p in s.split(".") if p and not p.isdigit()]
    if len(parts) >= 2:
        return "%s, %s" % (parts[0], parts[1])
    return s


def _rule_value(cn, rule):
    """1.145.0: value tried for one card rule for `cn` (e.g. '1234567890.ctr'), or '' when no EDIPI."""
    if site_ad_groups is not None and hasattr(site_ad_groups, "rule_value"):
        return site_ad_groups.rule_value(cn, rule)
    m = re.search(r"(?:^|\.)([0-9]{10})$", str(cn or "").strip(), re.ASCII)
    e = m.group(1) if m else ""
    pat = str((rule or {}).get("match") or "").strip()
    return pat.replace("{edipi}", e) if (e and "{edipi}" in pat) else ""


def _short_group(name):
    """Short display name for an AD group setting (strips DOMAIN\\ or extracts CN from a DN)."""
    if site_ad_groups is not None and hasattr(site_ad_groups, "short_name"):
        return site_ad_groups.short_name(name)
    s = str(name or "").strip()
    m = re.match(r"(?i)^\s*cn=((?:\\,|[^,])+)", s)
    if m:
        return m.group(1).replace("\\,", ",")
    return s.split("\\", 1)[1].strip() if "\\" in s else s


def _card_rules_info(cfg):
    """1.145.0: read the real configured card rules from cfg.ldap_opts['matches'] (or ad_groups.reader.matches).
    Never iterates string cfg.card_match. Returns (rules, status, why)."""
    ldap_opts = getattr(cfg, "ldap_opts", None)
    raw = ldap_opts.get("matches") if isinstance(ldap_opts, dict) else None
    g = getattr(cfg, "ad_groups", None)
    reader_matches = getattr(getattr(g, "reader", None), "matches", None)

    if raw == "conflict":
        return ([], "conflict",
                "Conflict: portal_ad_card_matches and portal_ad_card_attribute / portal_ad_card_match are both set.")
    if raw == "unreadable":
        return ([], "unreadable",
                "Unreadable: portal_ad_card_matches could not be read from portal settings.")
    if isinstance(reader_matches, list):
        rules = [{"attribute": str(r["attribute"]), "match": str(r["match"])}
                 for r in reader_matches if isinstance(r, dict) and r.get("attribute") and r.get("match")]
        if rules:
            return rules, "ok", ""
        return [], "empty", "None configured (portal_ad_card_matches is empty)."
    if isinstance(raw, list):
        if not raw:
            return [], "empty", "None configured (portal_ad_card_matches is empty)."
        if site_ad_groups is not None and hasattr(site_ad_groups, "card_matches"):
            try:
                validated = site_ad_groups.card_matches(raw)
                if validated:
                    return validated, "ok", ""
                return [], "empty", "None configured (portal_ad_card_matches is empty)."
            except ValueError as ex:
                return [], "invalid", "Invalid card rules: %s" % ex
        rules = [{"attribute": str(r["attribute"]), "match": str(r["match"])}
                 for r in raw if isinstance(r, dict) and r.get("attribute") and r.get("match")]
        if rules:
            return rules, "ok", ""
        return [], "unreadable", "Unreadable: portal_ad_card_matches entries are missing attribute or match."
    # Fallback only if a custom test stub supplies a list of rule dicts (never iterate a str)
    cm = getattr(cfg, "card_match", None)
    if isinstance(cm, (list, tuple)):
        rules = [{"attribute": str(r["attribute"]), "match": str(r["match"])}
                 for r in cm if isinstance(r, dict) and r.get("attribute") and r.get("match")]
        if rules:
            return rules, "ok", ""
    return [], "empty", "None configured."


def _ad_cache_info(cfg, cn, ad_diag_fn, now):
    """Build redacted AD freshness and diagnostics for THIS user (never bind account, DCs, or member names)."""
    g = getattr(cfg, "ad_groups", None)
    diag = ad_diag_fn(cfg, cn) if callable(ad_diag_fn) else {"read": False, "why": "AD reader unavailable", "groups": [], "card": None}
    seconds = int(getattr(cfg, "ad_groups_seconds", 300) or 300)
    stale_s = max(seconds * 2, seconds + 120)
    if g is not None:
        try:
            retry = int(getattr(g, "RETRY", 60) or 60)
            stale_s = max(seconds + 2 * retry, seconds * 2)
        except (TypeError, ValueError):
            pass

    last = getattr(g, "last", None) if g is not None else None
    at = None
    ok = False
    fresh = False
    age_s = None
    if isinstance(last, dict):
        at = last.get("at")
        ok = bool(last.get("ok"))
        if at is not None:
            age_s = max(0.0, float(now) - float(at))
        try:
            fresh = bool(g.fresh(last, now))
        except TypeError:
            fresh = bool(g.fresh(last)) if g is not None else False

    has_any_groups = bool(
        getattr(cfg, "reader_groups", None)
        or getattr(cfg, "requester_groups", None)
        or getattr(cfg, "approver_groups", None)
        or getattr(cfg, "admin_groups", None)
        or getattr(cfg, "wall_feedback_groups", None)
        or getattr(cfg, "wall_feedback_readers", None)
    )
    rules, rules_status, rules_why = _card_rules_info(cfg)

    if g is None and not has_any_groups:
        state = "off"
        why = "No AD groups configured; portal uses card lists / open defaults only."
    elif ok and fresh:
        state = "late" if (age_s is not None and age_s > seconds) else "ok"
        why = ""
    elif isinstance(last, dict) and last.get("at") is not None:
        state = "stale"
        why = "The last AD read expired." if ok else "The last AD read failed."
    elif g is None and rules_status in ("conflict", "unreadable", "invalid"):
        state = "not_read"
        why = rules_why
    else:
        state = "not_read"
        why = "AD has not been read yet."

    read_ok = bool(diag.get("read"))
    configured = bool(has_any_groups or g is not None)
    cd = diag.get("card_detail") if isinstance(diag.get("card_detail"), dict) else None
    ldap_opts = getattr(cfg, "ldap_opts", None)
    cfg_gc = bool(ldap_opts.get("global_catalog")) if isinstance(ldap_opts, dict) else False

    def _norm_bases(raw_b):
        if site_ad_groups is not None and hasattr(site_ad_groups, "normalize_bases"):
            return site_ad_groups.normalize_bases(raw_b)
        if isinstance(raw_b, (list, tuple)):
            return [str(x or "").strip() for x in raw_b if str(x or "").strip()]
        s_b = str(raw_b or "").strip()
        return [s_b] if s_b else []

    cfg_legacy_bases = _norm_bases(ldap_opts.get("base") if isinstance(ldap_opts, dict) else "")
    cfg_bases = _norm_bases(ldap_opts.get("user_base") if isinstance(ldap_opts, dict) else "")
    cfg_group_bases = _norm_bases(ldap_opts.get("group_base") if isinstance(ldap_opts, dict) else "") or cfg_legacy_bases
    live_group_bases = (
        [str(x) for x in (diag.get("group_bases") or []) if str(x or "").strip()]
        or [str(x) for x in ((last.get("group_bases") if isinstance(last, dict) else None) or []) if str(x or "").strip()]
        or cfg_group_bases
    )
    if not live_group_bases and isinstance(ldap_opts, dict) and ldap_opts.get("domain"):
        dom_b = site_ad_groups.base_of(ldap_opts.get("domain")) if (site_ad_groups is not None and hasattr(site_ad_groups, "base_of")) else ""
        if dom_b:
            live_group_bases = [dom_b]

    if rules_status in ("conflict", "unreadable", "invalid"):
        card_match = {
            "status": "error",
            "matched": False,
            "dn": "",
            "attribute": "",
            "reason": rules_why,
            "bases": cfg_bases,
            "failed_base": "",
            "referrals": [],
            "global_catalog": cfg_gc,
            "rules": [],
        }
    elif not configured:
        card_match = {
            "status": "off",
            "matched": None,
            "dn": "",
            "attribute": "",
            "reason": "No AD groups configured.",
            "bases": cfg_bases,
            "failed_base": "",
            "referrals": [],
            "global_catalog": cfg_gc,
            "rules": [{"attribute": r["attribute"], "match": r["match"], "value": _rule_value(cn, r),
                       "result": "not_tried", "dn": "", "cause": "No AD groups configured",
                       "base": "; ".join(cfg_bases)} for r in rules],
        }
    elif cd is not None:
        st = str(cd.get("status") or "")
        if read_ok and st == "not_read":
            st = "error"
        cd_bases = [str(x) for x in (cd.get("bases") or []) if str(x or "").strip()] or cfg_bases
        cd_failed_base = str(cd.get("failed_base") or "")
        cd_refs = [str(x) for x in (cd.get("referrals") or []) if str(x or "").strip()]
        cd_gc = bool(cd.get("global_catalog")) if "global_catalog" in cd else cfg_gc
        card_match = {
            "status": st or ("error" if read_ok else "not_read"),
            "matched": cd.get("matched"),
            "dn": str(cd.get("dn") or ""),
            "attribute": str(cd.get("attribute") or ""),
            "reason": str(cd.get("reason") or ("" if st == "matched" else (diag.get("why") or why or "Card lookup did not complete"))),
            "bases": cd_bases,
            "failed_base": cd_failed_base,
            "referrals": cd_refs,
            "global_catalog": cd_gc,
            "rules": [
                {
                    "attribute": str(x.get("attribute") or ""),
                    "match": str(x.get("match") or ""),
                    "value": str(x.get("value") or _rule_value(cn, x)),
                    "result": str(x.get("result") or "not_tried"),
                    "dn": str(x.get("dn") or ""),
                    "cause": str(x.get("cause") or ""),
                    "base": str(x.get("base") or cd_failed_base or "; ".join(cd_bases)),
                }
                for x in (cd.get("rules") or []) if isinstance(x, dict)
            ],
        }
    else:
        # Fallback when ad_diag comes from a lightweight fake without card_detail
        cm = diag.get("card")
        b_txt = "; ".join(cfg_bases)
        if not read_ok:
            r_why = str(diag.get("why") or why or "AD not read")
            card_match = {
                "status": "not_read",
                "matched": None,
                "dn": "",
                "attribute": "",
                "reason": r_why,
                "bases": cfg_bases,
                "failed_base": "",
                "referrals": [],
                "global_catalog": cfg_gc,
                "rules": [{"attribute": r["attribute"], "match": r["match"], "value": _rule_value(cn, r),
                           "result": "not_tried", "dn": "", "cause": r_why, "base": b_txt} for r in rules],
            }
        elif cm is True:
            card_match = {
                "status": "matched",
                "matched": True,
                "dn": "",
                "attribute": "",
                "reason": "Matched AD account",
                "bases": cfg_bases,
                "failed_base": "",
                "referrals": [],
                "global_catalog": cfg_gc,
                "rules": [{"attribute": r["attribute"], "match": r["match"], "value": _rule_value(cn, r),
                           "result": "not_tried", "dn": "", "cause": "", "base": b_txt} for r in rules],
            }
        elif cm is False:
            r_why = "no AD account matches this card"
            card_match = {
                "status": "not_matched",
                "matched": False,
                "dn": "",
                "attribute": "",
                "reason": r_why,
                "bases": cfg_bases,
                "failed_base": "",
                "referrals": [],
                "global_catalog": cfg_gc,
                "rules": [{"attribute": r["attribute"], "match": r["match"], "value": _rule_value(cn, r),
                           "result": "not_found", "dn": "", "cause": "", "base": b_txt} for r in rules],
            }
        else:
            r_why = "Card lookup did not confirm a single AD account"
            card_match = {
                "status": "error",
                "matched": False,
                "dn": "",
                "attribute": "",
                "reason": r_why,
                "bases": cfg_bases,
                "failed_base": "",
                "referrals": [],
                "global_catalog": cfg_gc,
                "rules": [{"attribute": r["attribute"], "match": r["match"], "value": _rule_value(cn, r),
                           "result": "error", "dn": "", "cause": r_why, "base": b_txt} for r in rules],
            }

    live_user_bases = list(card_match.get("bases") or [])
    if not live_user_bases and isinstance(ldap_opts, dict) and ldap_opts.get("domain"):
        dom_b = site_ad_groups.base_of(ldap_opts.get("domain")) if (site_ad_groups is not None and hasattr(site_ad_groups, "base_of")) else ""
        if dom_b:
            live_user_bases = [dom_b]
    card_match["user_bases"] = list(live_user_bases)
    card_match["group_bases"] = list(live_group_bases)

    return {
        "configured": configured,
        "read": read_ok,
        "ok": ok and fresh,
        "state": state,
        "degraded": bool(has_any_groups and not (ok and fresh)),
        "asof": at,
        "age_s": round(age_s, 1) if age_s is not None else None,
        "seconds": seconds,
        "late_s": seconds,
        "stale_s": stale_s,
        "why": why,
        "card_matched": diag.get("card"),
        "card_match": card_match,
        "user_bases": list(live_user_bases),
        "group_bases": list(live_group_bases),
        "global_catalog": bool(card_match.get("global_catalog")),
        "card_rules": rules,
        "card_rules_status": rules_status,
        "card_rules_why": rules_why,
        "raw_groups": list(diag.get("groups") or []),
    }


def _in_named(cfg, attr, cn):
    """Exact card-list membership without triggering AD lookup (People inherits list)."""
    seq = getattr(cfg, attr, None)
    if seq is None:
        return False
    if isinstance(seq, list):
        return list.__contains__(seq, cn)
    return cn in seq


def build_my_access(cfg, portal, cn, access_rows_fn, template_allowed_fn, run_refusal_fn,
                    approve_refusal_fn, ad_diag_fn, wall_fb_fn=None, wall_fb_read_fn=None, now=None):
    """1.138.0: Compute read-only access summary strictly for signed-in user `cn`.
    Must be called inside `with access_pinned(cfg):` (or on a consistent snapshot)."""
    now = time.time() if now is None else float(now)
    ad = _ad_cache_info(cfg, cn, ad_diag_fn, now)

    matches = list(cfg.access_matches(cn)) if hasattr(cfg, "access_matches") else []
    by_role_matches = {"view": [], "run": [], "approve": [], "admin": []}
    matched_attrs = []
    for role, setting, group, attr in matches:
        by_role_matches.setdefault(role, []).append({"setting": setting, "group": group, "attribute": attr})
        if attr and attr not in matched_attrs:
            matched_attrs.append(attr)

    rows, stale_map, access_err = access_rows_fn(cfg)
    rows = rows if isinstance(rows, dict) else {}
    stale_ids = set((stale_map or {}).keys()) if isinstance(stale_map, dict) else set(stale_map or ())

    # Evaluate each of the 4 roles accurately from live portal rules
    view_named = _in_named(cfg, "readers", cn)
    run_named = _in_named(cfg, "requesters", cn)
    app_named = _in_named(cfg, "approvers", cn)
    adm_named = _in_named(cfg, "admins", cn)

    view_ad = [m for m in by_role_matches["view"] if m["group"] and m["setting"] == "portal_view_groups"]
    run_ad = [m for m in by_role_matches["run"] if m["group"] and m["setting"] == "portal_run_groups"]
    app_ad = [m for m in by_role_matches["approve"] if m["group"] and m["setting"] == "portal_approve_groups"]
    adm_ad = [m for m in by_role_matches["admin"] if m["group"] and m["setting"] == "portal_admin_groups"]
    view_pg = [m for m in by_role_matches["view"] if m["setting"] == "portal grant"]
    run_pg = [m for m in by_role_matches["run"] if m["setting"] == "portal grant"]
    app_pg = [m for m in by_role_matches["approve"] if m["setting"] == "portal grant"]
    adm_pg = [m for m in by_role_matches["admin"] if m["setting"] == "portal grant"]
    tpl_view = [m for m in by_role_matches["view"] if m["setting"] == "template grant"]
    tpl_run = [m for m in by_role_matches["run"] if m["setting"].startswith("template ")]
    tpl_app = [m for m in by_role_matches["approve"] if m["setting"].startswith("template ")]

    full_viewer = bool(cfg.viewer_133(cn)) if hasattr(cfg, "viewer_133") else (not getattr(cfg, "readers_restricted", False) or view_named or bool(view_ad) or bool(view_pg))
    is_admin = bool(cfg.admin_allowed(cn)) if hasattr(cfg, "admin_allowed") else (adm_named or bool(adm_ad) or bool(adm_pg))
    is_limited = bool(getattr(cfg, "readers_restricted", False) and not full_viewer)

    # Role 1: Viewer
    if not getattr(cfg, "readers_restricted", False):
        v_status, v_kind, v_via, v_detail = "yes", "Open default", "portal_viewers / portal_view_groups empty", "Any verified card may view the portal."
    elif view_named:
        v_status, v_kind, v_via, v_detail = "yes", "Named list", "portal_viewers", "Your card CN is listed in portal_viewers (works offline if AD is down)."
    elif view_ad:
        v_status, v_kind, v_via, v_detail = "yes", "AD group", view_ad[0]["group"], "Matched via %s in portal_view_groups." % (view_ad[0]["attribute"] or "AD")
    elif view_pg:
        v_status, v_kind, v_via, v_detail = "yes", "Portal grant", view_pg[0]["group"] or "Direct grant", "Granted live via Admin Access (%s)." % (view_pg[0]["attribute"] or "no expiry")
    elif full_viewer:
        v_status, v_kind, v_via, v_detail = "yes", "Inherited", "Run / Approve access", "Run and approve lists also include portal view access."
    elif is_admin or tpl_view or tpl_run or tpl_app:
        v_status, v_kind, v_via, v_detail = "scoped", "Limited scope", "Admin / template grant only", "Entry is limited to Admin or your granted templates and their reports."
    elif getattr(cfg, "reader_groups", None) and ad["degraded"]:
        v_status, v_kind, v_via, v_detail = "unk", "AD required", "portal_view_groups", "AD is not current; group membership cannot be verified."
    else:
        v_status, v_kind, v_via, v_detail = "no", "Not granted", "portal_viewers / portal_view_groups", "Card is not on a view list."

    # Role 2: Runner
    run_restricted = bool(getattr(cfg, "requesters", None) or getattr(cfg, "requester_groups", None))
    if run_named:
        r_status, r_kind, r_via, r_detail = "yes", "Named list", "portal_runners", "Your card CN is listed in portal_runners (works offline if AD is down)."
    elif run_ad:
        r_status, r_kind, r_via, r_detail = "yes", "AD group", run_ad[0]["group"], "Matched via %s in portal_run_groups." % (run_ad[0]["attribute"] or "AD")
    elif run_pg:
        r_status, r_kind, r_via, r_detail = "yes", "Portal grant", run_pg[0]["group"] or "Direct grant", "Granted live via Admin Access (%s)." % (run_pg[0]["attribute"] or "no expiry")
    elif not run_restricted and full_viewer and not access_err:
        r_status, r_kind, r_via, r_detail = "yes", "Open default", "portal_runners / portal_run_groups empty", "Default run rule allows anyone with view access (unless an action sets its own who list)."
    elif tpl_run:
        r_status, r_kind, r_via, r_detail = "scoped", "Template override", tpl_run[0]["group"], "Run access is scoped to specific templates granted in Admin (access.json)."
    elif getattr(cfg, "requester_groups", None) and ad["degraded"]:
        r_status, r_kind, r_via, r_detail = "unk", "AD required", "portal_run_groups", "AD is not current; run group membership is not known."
    else:
        r_status, r_kind, r_via, r_detail = "no", "Not granted", "portal_runners / portal_run_groups", "You can view the portal but cannot launch general actions."

    # Role 3: Approver
    if app_named:
        ap_status, ap_kind, ap_via, ap_detail = "yes", "Named list", "portal_approvers", "Your card CN is listed in portal_approvers (works offline if AD is down)."
    elif app_ad:
        ap_status, ap_kind, ap_via, ap_detail = "yes", "AD group", app_ad[0]["group"], "Matched via %s in portal_approve_groups." % (app_ad[0]["attribute"] or "AD")
    elif app_pg:
        ap_status, ap_kind, ap_via, ap_detail = "yes", "Portal grant", app_pg[0]["group"] or "Direct grant", "Granted live via Admin Access (%s)." % (app_pg[0]["attribute"] or "no expiry")
    elif tpl_app:
        ap_status, ap_kind, ap_via, ap_detail = "scoped", "Template override", tpl_app[0]["group"], "Approval access is scoped to specific workflows granted in Admin (access.json)."
    elif getattr(cfg, "approver_groups", None) and ad["degraded"]:
        ap_status, ap_kind, ap_via, ap_detail = "unk", "AD required", "portal_approve_groups", "AD is not current; approver group membership is not known."
    else:
        ap_status, ap_kind, ap_via, ap_detail = "no", "Not granted", "portal_approvers / portal_approve_groups", "You are not on an approver list."

    # Role 4: Admin (never reveal admin group names or admin CNs to non-admins!)
    admins_configured = bool(getattr(cfg, "admins", None) or getattr(cfg, "admin_groups", None))
    if adm_named:
        ad_status, ad_kind, ad_via, ad_detail = "yes", "Named list", "portal_admins", "Your card CN is listed in portal_admins (works offline if AD is down)."
    elif adm_ad:
        ad_status, ad_kind, ad_via, ad_detail = "yes", "AD group", adm_ad[0]["group"], "Matched via %s in portal_admin_groups." % (adm_ad[0]["attribute"] or "AD")
    elif adm_pg:
        ad_status, ad_kind, ad_via, ad_detail = "yes", "Portal grant", adm_pg[0]["group"] or "Direct grant", "Granted live via Admin Access (%s). Admin page only." % (adm_pg[0]["attribute"] or "no expiry")
    elif not admins_configured:
        ad_status, ad_kind, ad_via, ad_detail = "no", "Not configured", "portal_admins / portal_admin_groups empty", "Admin page is closed to everyone until portal_admins or portal_admin_groups is configured."
    elif getattr(cfg, "admin_groups", None) and ad["degraded"]:
        ad_status, ad_kind, ad_via, ad_detail = "unk", "AD required", "portal_admin_groups", "AD is not current; admin group membership is not known."
    else:
        ad_status, ad_kind, ad_via, ad_detail = "no", "Not granted", "portal_admins / portal_admin_groups", "Admin page access requires portal_admins or portal_admin_groups."

    roles = [
        {"id": "viewer", "title": "Viewer", "status": v_status, "kind": v_kind, "via": v_via, "detail": v_detail,
         "settings": "portal_viewers, portal_view_groups"},
        {"id": "runner", "title": "Runner", "status": r_status, "kind": r_kind, "via": r_via, "detail": r_detail,
         "settings": "portal_runners, portal_run_groups"},
        {"id": "approver", "title": "Approver", "status": ap_status, "kind": ap_kind, "via": ap_via, "detail": ap_detail,
         "settings": "portal_approvers, portal_approve_groups"},
        {"id": "admin", "title": "Admin", "status": ad_status, "kind": ad_kind, "via": ad_via, "detail": ad_detail,
         "settings": "portal_admins, portal_admin_groups"},
    ]

    # Highest active role for Hero banner
    highest = roles[0]
    for r in roles:
        if r["status"] in ("yes", "scoped"):
            highest = r

    # Visible per-template overrides & action permissions (strictly filtered to what THIS user may see!)
    actions = getattr(portal, "actions", None) or {}
    aap_ids = getattr(getattr(portal, "aap", None), "ids", None) or {}
    cached_off = getattr(portal, "cached_off", None) or {}
    import portal_access
    pages = [{"label": page["label"], "blocked": portal_access.block_message(cfg, cn, key),
              "levels": [level for level in page["levels"] if cfg.page_allowed(cn, key, level)]}
             for key, page in portal_access.PAGES.items()] if hasattr(cfg, "page_allowed") else []
    templates = []
    controls = []
    visible_tpl_exact = set()
    visible_tpl_short = set()

    scoped = getattr(cfg, "template_grant_keys", lambda *_: {})
    viewed, approved = scoped(cn, "view"), scoped(cn, "approve")
    for name, a in sorted(actions.items(), key=lambda kv: (str(kv[1].get("title") or kv[0]).lower())):
        tid = a.get("tid")
        if tid is None and name in aap_ids:
            tid = aap_ids[name][0]
        aap_type = str((a.get("aap") or {}).get("type") or "")
        is_wf = aap_type in ("workflow", "workflow_job_template")
        key = (("wf_" if is_wf else "jt_") + str(tid)) if tid else None
        entry = rows.get(key) if key else None
        if entry and entry.get("template") != str((a.get("aap") or {}).get("name") or ""):
            entry = None
        can_run = bool(template_allowed_fn(cfg, cn, a))
        # Check whether user has template-level approval on this workflow
        can_app = (ap_status == "yes")
        app_hits = []
        if entry and entry.get("approve_groups") and getattr(cfg, "ad_groups", None):
            app_hits = list(cfg.ad_groups.group_matches("templates", cn, set(entry["approve_groups"])))
            if app_hits:
                can_app = True
        template = (a.get("aap") or {}).get("name")
        can_view = bool(template and viewed.get(key) == template)
        can_app |= bool(template and approved.get(key) == template)
        if is_limited and not (can_run or can_app or can_view):
            continue

        # Track matched groups on visible templates only (never expose hidden template groups)
        run_via_group = ""
        if entry and entry.get("run_groups") and getattr(cfg, "ad_groups", None):
            hit = list(cfg.ad_groups.group_matches("templates", cn, set(entry["run_groups"])))
            if hit:
                run_via_group = hit[0][0]
                for grp, _ in hit:
                    visible_tpl_exact.add(str(grp).casefold())
                    visible_tpl_short.add(_short_group(grp).casefold())
        for grp, _ in app_hits:
            visible_tpl_exact.add(str(grp).casefold())
            visible_tpl_short.add(_short_group(grp).casefold())

        off_why = ""
        if not a.get("discovered"):
            if name in aap_ids and aap_ids[name][1]:
                off_why = "Execute permission could not be confirmed."
            elif name in cached_off and cached_off[name]:
                off_why = "Execute permission could not be confirmed."

        refusal = "" if can_run else "Your card does not have run access to this action."
        has_override = bool(entry and (entry.get("run_groups") or entry.get("approve_groups") or entry.get("confirm_again")))
        has_who = bool(a.get("who"))
        if has_override or has_who or is_limited or can_view:
            if can_run:
                via_txt = ("Template group: %s" % run_via_group) if run_via_group else ("Action who list" if has_who else r_kind)
            else:
                via_txt = "Template View" if can_view else "Not granted"
            templates.append({
                "name": name,
                "title": str(a.get("title") or name),
                "area": str(a.get("area") or "Other"),
                "kind": "workflow" if is_wf else "job",
                "can_run": can_run,
                "can_approve": bool(can_app and a.get("approval")),
                "approval": bool(a.get("approval")),
                "confirm": bool(entry and entry.get("confirm_again")),
                "stale": bool(key and key in stale_ids),
                "via": via_txt,
                "why": refusal if not can_run else ("Ready" if not off_why else ("AAP unavailable: " + off_why)),
            })

        # Add greyed-out diagnostic items for actions this user sees that are blocked (by access OR by AAP)
        if not can_run:
            controls.append({
                "id": "run:" + name,
                "control": "Run · %s" % (a.get("title") or name),
                "page": "Actions",
                "state": "blocked",
                "reason": refusal,
                "fix": "Ask %s for Run access (portal_runners / portal_run_groups or this template's run group in Admin)." % cfg.access_contact,
            })
        elif off_why:
            controls.append({
                "id": "aap:" + name,
                "control": "Run · %s" % (a.get("title") or name),
                "page": "Actions",
                "state": "aap_off",
                "reason": "You have portal Run access, but the portal's AAP service account cannot launch it: %s" % off_why,
                "fix": "A portal/AAP administrator must grant the portal service account Execute on this template.",
            })

    # Standard portal control diagnostics (applicable to THIS user; never leaks other users)
    self_app = bool(getattr(cfg, "self_approval", False))
    controls.append({
        "id": "ctrl:self-approve",
        "control": "Approve your own launched workflow",
        "page": "Approvals",
        "state": "allowed" if (self_app and ap_status in ("yes", "scoped")) else "blocked",
        "reason": ("Allowed (portal_allow_self_approval is true)." if (self_app and ap_status in ("yes", "scoped"))
                   else "Blocked by two-person control: portal_allow_self_approval is false, so another approver must decide runs you started."
                   if not self_app else "You do not hold Approver access."),
        "fix": "Have another peer approver decide your pending workflow." if not self_app else "Ask %s for Approver access." % cfg.access_contact,
    })

    if ap_status not in ("yes", "scoped"):
        controls.append({
            "id": "ctrl:approve",
            "control": "Approve / Deny pending workflows",
            "page": "Approvals",
            "state": "unknown" if ap_status == "unk" else "blocked",
            "reason": ap_detail,
            "fix": "Ask %s to add you to portal_approvers, portal_approve_groups, or a workflow's approval group." % cfg.access_contact,
        })

    if ad_status != "yes":
        controls.append({
            "id": "ctrl:admin",
            "control": "Admin tab (/portal/admin)",
            "page": "Navigation",
            "state": "unknown" if ad_status == "unk" else "blocked",
            "reason": ad_detail,
            "fix": ("Set portal_admins or portal_admin_groups in inventory and redeploy." if not admins_configured
                    else "Ask %s to grant Admin access (portal_admins or portal_admin_groups)." % cfg.access_contact),
        })

    wall_on = bool(getattr(cfg, "wall", False))
    wall_fb_on = bool(wall_on and getattr(cfg, "wall_feedback", False))
    may_fb = bool(wall_fb_fn(cfg, cn)) if callable(wall_fb_fn) else False
    may_fb_read = bool(wall_fb_read_fn(cfg, cn)) if callable(wall_fb_read_fn) else False
    if wall_fb_on and not may_fb:
        controls.append({
            "id": "ctrl:wall-fb",
            "control": "Wall feedback button",
            "page": "Monitoring data",
            "state": "blocked",
            "reason": "Posting wall feedback requires membership in portal_wall_feedback_groups.",
            "fix": "Ask %s to add you to portal_wall_feedback_groups." % cfg.access_contact,
        })

    # Redacted AD group diagnostics: never reveal admin group names/counts to non-admins or hidden template groups
    safe_groups = []
    role_setting_map = {
        "portal_view_groups": "readers",
        "portal_run_groups": "requesters",
        "portal_approve_groups": "approvers",
        "portal_admin_groups": "admins",
    }
    role_fallback_map = {"view": "readers", "run": "requesters", "approve": "approvers", "admin": "admins"}
    matched_exact = {}   # ad_role -> set of raw setting (casefolded)
    matched_short = {}   # ad_role -> set of short_name (casefolded)

    def _rec_match(ad_role, grp):
        if not ad_role or not grp:
            return
        matched_exact.setdefault(ad_role, set()).add(str(grp).casefold())
        matched_short.setdefault(ad_role, set()).add(_short_group(grp).casefold())

    for role, setting, group, _ in matches:
        if not group:
            continue
        if setting.startswith("template "):
            ad_role = "templates"
        elif setting == "portal grant":
            ad_role = "grants"
        else:
            ad_role = role_setting_map.get(setting) or role_fallback_map.get(role)
        _rec_match(ad_role, group)

    ad_g = getattr(cfg, "ad_groups", None)
    if ad_g is not None and hasattr(ad_g, "group_matches"):
        extra_roles = ("wall_feedback", "wall_readers", "grants") + (("templates",) if is_admin else ())
        for extra_role in extra_roles:
            for grp, _ in ad_g.group_matches(extra_role, cn):
                _rec_match(extra_role, grp)

    want_map = getattr(ad_g, "want", None) if ad_g is not None else None
    role_idx = {}
    for gx in ad["raw_groups"]:
        grole = str(gx.get("role") or "")
        gname = str(gx.get("name") or "")
        idx = role_idx.get(grole, 0)
        role_idx[grole] = idx + 1
        gsetting = ""
        if isinstance(want_map, dict):
            wlist = want_map.get(grole) or []
            if idx < len(wlist) and _short_group(wlist[idx]).casefold() == gname.casefold():
                gsetting = str(wlist[idx])
        if gsetting:
            is_match = gsetting.casefold() in matched_exact.get(grole, ())
        else:
            gl = gname.casefold()
            is_match = gl in matched_exact.get(grole, ()) or gl in matched_short.get(grole, ())
        if grole == "templates" and not is_admin:
            if gsetting:
                if gsetting.casefold() not in visible_tpl_exact:
                    continue
            elif gname.casefold() not in visible_tpl_exact and gname.casefold() not in visible_tpl_short:
                continue
        if grole == "grants" and not is_admin and not is_match:
            continue
        if grole == "admins" and not is_admin:
            # 1.138.0: even anonymous rows disclose admin group counts and lookup results.
            continue
        safe_groups.append({
            "role": grole,
            "name": gname,
            "found": gx.get("found"),
            "matched": is_match,
            "members": gx.get("members") if (is_admin or is_match) else None,
        })

    # Capability matrix across the 4 roles
    capabilities = [
        {"cap": "Open portal and reports", "viewer": "yes", "runner": "yes", "approver": "yes", "admin": "no",
         "mine": "yes" if full_viewer else "no"},
        {"cap": "Inspect own access (My access, read-only)", "viewer": "yes", "runner": "yes", "approver": "yes", "admin": "yes",
         "mine": "yes"},
        {"cap": "Launch general actions (no action who list)", "viewer": "no", "runner": "yes", "approver": "no", "admin": "no",
         "mine": r_status if r_status in ("yes", "unk") else "no"},
        {"cap": "Launch template-scoped actions (access.json)", "viewer": "no", "runner": "yes", "approver": "no", "admin": "no",
         "mine": "yes" if (r_status == "yes" or tpl_run) else ("unk" if r_status == "unk" else "no")},
        {"cap": "View own launched jobs & output", "viewer": "yes", "runner": "yes", "approver": "yes", "admin": "no",
         "mine": "yes" if (full_viewer or tpl_run or tpl_app) else "no"},
        {"cap": "View all portal jobs (scope=all)", "viewer": "no", "runner": "no", "approver": "yes", "admin": "no",
         "mine": "yes" if ap_status == "yes" else ("unk" if ap_status == "unk" else "no")},
        {"cap": "Approve or deny peer pending workflows", "viewer": "no", "runner": "no", "approver": "yes", "admin": "no",
         "mine": ap_status},
        {"cap": "Approve own launched workflow (self-approval)", "viewer": "no", "runner": "no",
         "approver": "yes" if self_app else "no", "admin": "no",
         "mine": "yes" if (self_app and ap_status in ("yes", "scoped")) else "no"},
        {"cap": "Post wall feedback", "viewer": "yes" if not getattr(cfg, "wall_feedback_groups", None) else "scoped",
         "runner": "yes" if not getattr(cfg, "wall_feedback_groups", None) else "scoped",
         "approver": "yes" if not getattr(cfg, "wall_feedback_groups", None) else "scoped", "admin": "no",
         "mine": "yes" if may_fb else "no"},
        {"cap": "Read wall feedback & export CSV", "viewer": "no", "runner": "no", "approver": "yes", "admin": "no",
         "mine": "yes" if may_fb_read else "no"},
        {"cap": "Manage template access & export AAP setup (/admin)", "viewer": "no", "runner": "no", "approver": "no", "admin": "yes",
         "mine": ad_status},
    ]

    req_store = getattr(portal, "access_requests", None)
    my_requests = []
    if req_store is not None:
        try:
            my_requests = req_store.list_for_user(cn)
        except Exception:
            my_requests = []

    return {
        "version": VERSION,
        "read_only": True,
        "now": now,
        "zone": getattr(cfg, "tz_name", "") or "UTC",
        "identity": {
            "cn": cn,
            "short": short_cn(cn),
            "limited": is_limited,
            "matched_attributes": matched_attrs,
            "card_rules": ad["card_rules"],
            "card_rules_status": ad["card_rules_status"],
            "card_rules_why": ad["card_rules_why"],
        },
        "highest": highest,
        "roles": roles,
        "ad": {
            "configured": ad["configured"],
            "read": ad["read"],
            "ok": ad["ok"],
            "state": ad["state"],
            "degraded": ad["degraded"],
            "asof": ad["asof"],
            "age_s": ad["age_s"],
            "seconds": ad["seconds"],
            "late_s": ad["late_s"],
            "stale_s": ad["stale_s"],
            "why": ad["why"],
            "card_matched": ad["card_matched"],
            "card_match": ad["card_match"],
            "user_bases": ad["user_bases"],
            "group_bases": ad["group_bases"],
            "global_catalog": ad["global_catalog"],
            "groups": safe_groups,
        },
        "access_file_error": "Saved template access could not be read." if access_err else "",
        "self_approval": self_app,
        "pages": pages,
        "templates": templates,
        "capabilities": capabilities,
        "controls": controls[:40],
        "access_requests": my_requests,
        "contact": str(getattr(cfg, "access_contact", "") or "your portal administrator"),
    }
