# -*- coding: utf-8 -*-
"""VMware - certificate mode history (playbooks/vmware_cert_mode_history.yml):
analyze vpxd.certmgmt.mode options, OptionManager.updateValues tasks, certmgmt events,
vpxd DiagnosticManager logs, and ESXi host certificates; build optional per-vCenter ACT
opinion cards, site_email _report doc, and the report website HTML."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

import datetime
import html as _html
import importlib.util
import json
import os
import re

try:
    from zoneinfo import ZoneInfo
except ImportError:                             # Python < 3.9 fallback
    ZoneInfo = None

_here = os.path.dirname(os.path.abspath(__file__))


def _load_sibling(name, rel_path):
    sp = importlib.util.spec_from_file_location(name, os.path.join(_here, rel_path))
    mod = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(mod)
    return mod


_vcf = _load_sibling("vmware_cert_filters_for_mode", "vmware_cert_filters.py")
_act_causes = _load_sibling("act_causes_for_cert_mode", os.path.join("..", "module_utils", "act_causes.py"))
_site_redact = _load_sibling("site_redact_for_cert_mode", os.path.join("..", "module_utils", "site_redact.py"))

MARK_BEGIN = _act_causes.MARK_BEGIN
MARK_END = _act_causes.MARK_END

# Nearby activity window for UNCONFIRMED candidates ONLY (listed as "active around then", never as changer).
NEARBY_ACTIVITY_WINDOW_SEC = 900
ACT_OPINION_LABEL = "ACT opinion - not evidence"
MODE_KEY = "vpxd.certmgmt.mode"
RETENTION_KEYS = ("event.maxAge", "event.maxAgeEnabled", "task.maxAge", "task.maxAgeEnabled")

# Option allow-list: only vpxd.certmgmt.mode and vpxd.certmgmt.certs.* numeric/text thresholds.
_CERT_THRESHOLD_KEYS = frozenset({
    "vpxd.certmgmt.certs.daysbefore",
    "vpxd.certmgmt.certs.daysvalid",
    "vpxd.certmgmt.certs.maxdays",
    "vpxd.certmgmt.certs.minutesbefore",
    "vpxd.certmgmt.certs.pollperiodsecs",
    "vpxd.certmgmt.certs.refreshinterval",
    "vpxd.certmgmt.certs.checkinterval",
    "vpxd.certmgmt.certs.warnthreshold",
    "vpxd.certmgmt.certs.warningthreshold",
    "vpxd.certmgmt.certs.alarmthreshold",
    "vpxd.certmgmt.certs.expirythreshold",
    "vpxd.certmgmt.certs.renewalperiod",
    "vpxd.certmgmt.certs.renewthreshold",
})
_CERT_THRESHOLD_SUFFIX_RE = re.compile(
    r"^(?:days|maxdays|minutes|secs|seconds|hours|poll|refresh|check|renew|expiry|warn|alarm|threshold|interval|period|count|limit)[a-z0-9_]*$"
    r"|^[a-z0-9_]*(?:days|before|valid|secs|seconds|minutes|hours|interval|period|threshold|limit|count)$",
    re.I,
)
_OPTION_SECRET_WORD_RE = re.compile(r"(?:pass|pwd|secret|token|key|cred|auth|priv|cert|pem|cookie|hash)", re.I)
_SAFE_OPTION_VAL_RE = re.compile(r"^[A-Za-z0-9_.\s-]{1,40}$")
_SAFE_RETENTION_VAL_RE = re.compile(r"^(?:-?\d+|true|false)$", re.I)

# Strict matchers for ONE attribution rule (no cross-record guessing; reads/queries never count).
_CERTMGMT_RE = re.compile(r"certmgmt", re.I)
_CERTMGMT_MODE_RE = re.compile(r"\b(?:vpxd\.)?certmgmt\.mode\b", re.I)
_OPT_UPDATE_RE = re.compile(r"(optionmanager\.updatevalues|updatevalues|update\s+option\s+values)", re.I)
_READ_QUERY_RE = re.compile(
    r"\b(?:query\w*|getoption\w*|readoption\w*|read(?:ing)?|fetch(?:ed|ing)?|check(?:ed|ing)?|inspect(?:ed|ing)?|lookup|retrieved?)\b",
    re.I,
)
_CHANGE_FAIL_RE = re.compile(
    r"\b(?:failed|failure|denied|rejected|forbidden|unauthorized|nopermission|invalid\s+value|error\s+(?:setting|updating|changing)|unable\s+to|cannot)\b",
    re.I,
)
_CHANGE_VERB_RE = re.compile(
    r"\b(?:optionmanager\.updatevalues|updatevalues|updateoptions|updat(?:e|ed|ing)|chang(?:e|ed|ing)|set(?:ting)?|"
    r"modif(?:y|ied|ying)|switch(?:ed|ing)|reconfigur(?:e|ed|ing)|revers(?:e|ed|ing)|revert(?:ed|ing)|wrote|writing)\b",
    re.I,
)
_TRANSITION_PATTERNS = (
    re.compile(r"certmgmt\.mode[^\n]{0,40}?\b(custom|vmca|vcenter|thumbprint)\s*(?:->|→|=>|\bto\b)\s*(custom|vmca|vcenter|thumbprint)\b", re.I),
    re.compile(r"\bfrom\s+(custom|vmca|vcenter|thumbprint)\s+to\s+(custom|vmca|vcenter|thumbprint)\b", re.I),
    re.compile(r"\b(custom|vmca|vcenter|thumbprint)\s*(?:->|→|=>)\s*(custom|vmca|vcenter|thumbprint)\b", re.I),
)
_SET_MODE_VAL_RE = re.compile(
    r"certmgmt\.mode\s*(?:=|:|\b(?:set|changed|updated|switched|reverted|modified)\s+to\b|\bto\b)\s*['\"]?(custom|vmca|vcenter|thumbprint)['\"]?",
    re.I,
)

# Full account name parsing (DOMAIN\user, user@domain, svc$@domain, or full plain token - NEVER partial).
_UPN_FULL_RE = re.compile(r"^[A-Za-z0-9._$!+#~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?$")
_DOMAIN_USER_FULL_RE = re.compile(r"^[A-Za-z0-9._-]+\\[A-Za-z0-9._$!+#~-]+$")
_PLAIN_USER_FULL_RE = re.compile(r"^[A-Za-z0-9._$-]+$")
_USER_KV_TOKEN_RE = re.compile(
    r"\b(?:userName|username|user)\s*[=:]\s*(?:'([^'\r\n]+)'|\"([^\"\r\n]+)\"|([^\s,;\"'()\[\]{}<>]+))",
    re.I,
)
_USER_BY_TOKEN_RE = re.compile(
    r"\bby\s+(?:user\s+)?(?:'([^'\r\n]+)'|\"([^\"\r\n]+)\"|([^\s,;\"'()\[\]{}<>]+))",
    re.I,
)
_USER_STOPWORDS = frozenset({
    "none", "null", "unknown", "n/a", "mode", "custom", "vmca", "vcenter", "thumbprint", "option", "true", "false",
})

# Patterns for scrubbing unsupported actor claims from ACT text when a vCenter is NOT confirmed.
_ACT_ACTOR_LINE_RE = re.compile(r"(?im)^\s*(?:actor|changed\s+by|changer|user|attributed\s+to)\s*:[^\n]*\n?")
_ACT_UPN_OR_DOM_RE = re.compile(
    r"(?:\bby\s+(?:user\s+)?)?(?:[A-Za-z0-9._$!+#~-]+@[A-Za-z0-9.-]*[A-Za-z][A-Za-z0-9.-]*|[A-Za-z0-9._-]+\\[A-Za-z0-9._$!+#~-]+)",
    re.I,
)
_ACT_BY_ACTOR_RE = re.compile(
    r"\b(changed|switched|updated|modified|set|reverted|made|performed)\s+by\s+(?:user\s+|account\s+|admin(?:istrator)?\s+)?([A-Za-z0-9._$@\\-]+)",
    re.I,
)

CODES = {
    "SA-VMCMODE-01": ("No vCenter reachable", "Verify the VMware vCenter credential, vmware_vcenters, and network/TLS reachability."),
    "SA-VMCMODE-02": ("vpxd logs could not be read via DiagnosticManager", "Grant Global > Diagnostics on the vCenter root inventory (or check rotated/syslog archives)."),
    "SA-VMCMODE-03": ("vCenter task or event history unavailable or empty in window", "Verify Read-only access on the vCenter root and check event.maxAge / task.maxAge (default 30 days)."),
    "SA-VMCMODE-04": ("vpxd.certmgmt.* options unreadable or mode unset", "Check OptionManager read access in vCenter > Configure > Advanced Settings."),
    "SA-VMCMODE-05": ("One or more ESXi host certificates or vCenters could not be read", "Check host connection state in vCenter and vmware_vcenters reachability."),
    "SA-VMCMODE-06": ("ACT review enabled but no answer was returned", "Attach an ACT model key credential, confirm site_act_enabled: true, and check model URL reachability."),
    "SA-VMCMODE-07": ("Task or event history hit the per-vCenter scan cap", "Narrow vmware_cert_mode_hours or raise vmware_cert_mode_max_events / vmware_cert_mode_max_tasks."),
    "SA-VMCMODE-08": ("Requested vCenter name matched none of the read vCenters", "Check the spelling in vmware_cert_mode_vcenters and vmware_vcenters."),
}


def _redact(text):
    if text is None:
        return ""
    return _site_redact.redact(str(text))


def is_allowed_certmgmt_option(key, value=""):
    """Allow only vpxd.certmgmt.mode and vpxd.certmgmt.certs.* numeric/text thresholds."""
    kl = str(key or "").strip().lower()
    val = str(value if value is not None else "").strip()
    if val and (not _SAFE_OPTION_VAL_RE.fullmatch(val) or _redact(val) != val):
        return False
    if kl == MODE_KEY:
        return True
    if not kl.startswith("vpxd.certmgmt.certs."):
        return False
    suffix = kl[len("vpxd.certmgmt.certs."):]
    if not suffix or "." in suffix or _OPTION_SECRET_WORD_RE.search(suffix):
        return False
    return kl in _CERT_THRESHOLD_KEYS or bool(_CERT_THRESHOLD_SUFFIX_RE.fullmatch(suffix))


def coded_line(code, detail):
    """Format a one-line coded note: CODE: what - fix. See docs/VMWARE.md#code."""
    title, fix = CODES.get(code, ("Notice", "Check vCenter settings."))
    what = _redact(str(detail or title)).strip().rstrip(".")
    return "%s: %s - Fix: %s See docs/VMWARE.md#%s" % (code, what, fix, code.lower())


def _split_names(val):
    if not val:
        return []
    if isinstance(val, str):
        parts = re.split(r"[\s,;]+", val.strip())
    elif isinstance(val, (list, tuple, set)):
        parts = [str(x or "").strip() for x in val]
    else:
        parts = [str(val).strip()]
    out, seen = [], set()
    for p in parts:
        p = p.strip()
        if p and p.lower() not in seen:
            seen.add(p.lower())
            out.append(p)
    return out


def vmware_cert_mode_vcenter_list(picked, extra=None):
    """Combine optional survey vCenter selection with configured vmware_vcenters."""
    out, seen = [], set()
    for name in _split_names(extra) + _split_names(picked):
        if name.lower() not in seen:
            seen.add(name.lower())
            out.append(name)
    return out


def _zone(tz_name):
    name = str(tz_name or "").strip()
    if not name or name.upper() == "UTC" or ZoneInfo is None:
        return datetime.timezone.utc, "UTC"
    try:
        z = ZoneInfo(name)
        return z, name
    except Exception:                           # noqa: BLE001
        return datetime.timezone.utc, "UTC"


def _parse_iso(ts):
    s = str(ts or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M:%S UTC", "%Y-%m-%d %H:%M UTC", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(s, fmt).replace(tzinfo=datetime.timezone.utc)
        except ValueError:
            continue
    return None


def _fmt_dt(ts, tz_obj, style="full"):
    dt = _parse_iso(ts) if not isinstance(ts, datetime.datetime) else ts
    if dt is None:
        return ""
    loc = dt.astimezone(tz_obj)
    abbr = loc.tzname() or "UTC"
    if style == "day_time":
        return loc.strftime("%d %b · %H:%M:%S")
    if style == "date_only":
        return loc.strftime("%d %b %Y")
    if style == "short":
        return loc.strftime("%d %b %H:%M")
    if style == "split":
        return (loc.strftime("%d %b"), loc.strftime("%H:%M:%S"))
    if style == "tz":
        return abbr
    return "%s %s" % (loc.strftime("%d %b %Y · %H:%M"), abbr)


def _short_host(name):
    s = str(name or "").strip()
    if not s or re.match(r"^[0-9.]+$|:", s):
        return s
    return s.split(".")[0]


def _dn_cn(dn):
    for k, v in _vcf._pairs(dn):
        if k == "CN" and v:
            return v
    return str(dn or "").strip() or "-"


def _extract_mode_change(text):
    """Extract (new_value, transition_label) ONLY when text shows an actual certmgmt.mode CHANGE.
    Reads, queries, static value logs without a change verb, and failed operations return ('', '')."""
    s = str(text or "")
    if not _CERTMGMT_MODE_RE.search(s):
        return "", ""
    if _READ_QUERY_RE.search(s) or _CHANGE_FAIL_RE.search(s):
        return "", ""
    for rx in _TRANSITION_PATTERNS:
        m = rx.search(s)
        if m:
            a, b = m.group(1).lower(), m.group(2).lower()
            if a != b:
                return b, "%s -> %s" % (a, b)
    if _CHANGE_VERB_RE.search(s):
        m = _SET_MODE_VAL_RE.search(s)
        if m:
            val = m.group(1).lower()
            return val, "mode = %s" % val
    return "", ""


def _valid_account(token, allow_plain=False):
    """Validate that token is an ENTIRE account name (DOMAIN\\user, user@domain, svc$@domain, or plain)."""
    cand = str(token or "").strip().rstrip(".,;:")
    if len(cand) < 2 or cand.lower() in _USER_STOPWORDS:
        return ""
    if _UPN_FULL_RE.fullmatch(cand) or _DOMAIN_USER_FULL_RE.fullmatch(cand):
        return cand
    if allow_plain and _PLAIN_USER_FULL_RE.fullmatch(cand):
        return cand
    return ""


def _extract_user(text):
    """Extract a complete account name from one line; never returns a truncated/partial account."""
    s = str(text or "")
    for m in _USER_KV_TOKEN_RE.finditer(s):
        raw = m.group(1) or m.group(2) or m.group(3) or ""
        acc = _valid_account(raw, allow_plain=True)
        if acc:
            return acc
    for m in _USER_BY_TOKEN_RE.finditer(s):
        raw = m.group(1) or m.group(2) or m.group(3) or ""
        acc = _valid_account(raw, allow_plain=False)
        if acc:
            return acc
    return ""


def _matches_vc(vc_name, wanted):
    n = str(vc_name or "").strip().lower()
    n_host = n.split(":")[0]
    n_short = _short_host(n_host)
    for w in wanted:
        wl = w.lower()
        wh = wl.split(":")[0]
        if n == wl or n_host == wh or n_short == wh:
            return True
    return False


def _fmt_window(hours):
    h = float(hours or 720)
    if h >= 48 and abs(h % 24) < 0.01:
        days = int(round(h / 24.0))
        return "%d %s" % (days, "day" if days == 1 else "days")
    if h >= 48:
        return "%.1f days" % (h / 24.0)
    ih = int(round(h))
    return "%d %s" % (ih, "hour" if ih == 1 else "hours")


def _client_meta(user, ip, agent):
    parts = [p for p in (str(user or "").strip(), str(ip or "").strip(), str(agent or "").strip()) if p]
    return " · ".join(parts)


def _short_log_name(log_key, fallback="vpxd"):
    k = str(log_key or "").strip()
    if ":" in k:
        return k.split(":", 1)[1] or fallback
    return k or fallback


def _nearby_users(ref_dt, activity_points):
    """Return sorted unique accounts active within +-15 minutes of ref_dt (context only, never attribution)."""
    if ref_dt is None:
        return []
    found, seen = [], set()
    for dt, user in activity_points:
        u = str(user or "").strip()
        if not u or dt is None:
            continue
        if abs((dt - ref_dt).total_seconds()) <= NEARBY_ACTIVITY_WINDOW_SEC:
            if u.lower() not in seen:
                seen.add(u.lower())
                found.append(u)
    return sorted(found, key=lambda x: x.lower())


def _analyze_one_vcenter(rec, certs, not_checked, log_row, logs_global_err, certs_global_err, opts, tz_obj, tz_abbr):
    vc = rec.get("vcenter", "")
    notes = []

    def add_note(code, detail):
        notes.append({"code": code, "detail": _redact(detail), "line": coded_line(code, detail)})

    # 1. Options (strict allow-list: vpxd.certmgmt.mode + vpxd.certmgmt.certs.* thresholds only)
    mode = str(rec.get("mode") or "vmca").strip()
    if not is_allowed_certmgmt_option(MODE_KEY, mode):
        mode = "vmca"
    mode_defaulted = bool(rec.get("mode_defaulted"))
    raw_opts = rec.get("certmgmt_options") or {}
    cert_opts = dict(sorted(
        (str(k), str(v))
        for k, v in raw_opts.items()
        if is_allowed_certmgmt_option(k, v)
    ))
    raw_ret = rec.get("retention") or {}
    retention = dict(
        (k, str(raw_ret[k]).strip())
        for k in RETENTION_KEYS
        if k in raw_ret and _SAFE_RETENTION_VAL_RE.fullmatch(str(raw_ret[k]).strip())
    )
    if rec.get("options_error"):
        add_note("SA-VMCMODE-04", "%s options read error: %s" % (vc, rec["options_error"]))
    elif mode_defaulted:
        add_note("SA-VMCMODE-04", "%s has no explicit vpxd.certmgmt.mode setting (vCenter default is vmca)" % vc)

    # 2. Logs (DiagnosticManager)
    log_entries_raw = []
    logs_ok = False
    logs_read_lines = 0
    logs_error = ""
    if logs_global_err:
        logs_error = _redact(logs_global_err)
    elif log_row is None:
        logs_error = "no vpxd log response for %s" % vc
    else:
        sources = list(log_row.get("sources") or [])
        logs_read_lines = sum(int(s.get("read") or 0) for s in sources)
        if log_row.get("error"):
            logs_error = _redact(log_row["error"])
        elif sources and all(s.get("error") for s in sources) and logs_read_lines == 0:
            logs_error = "; ".join(sorted(set(_redact(s["error"]) for s in sources if s.get("error"))))
        else:
            logs_ok = True
            log_entries_raw = list(log_row.get("entries") or [])

    if logs_error:
        add_note("SA-VMCMODE-02", "%s vpxd logs unavailable (%s). Job stays green" % (vc, logs_error))

    # 3. API tasks & events errors / caps
    tasks = list(rec.get("tasks") or [])
    events = list(rec.get("events") or [])
    sessions = list(rec.get("sessions") or [])
    tasks_scanned = int(rec.get("tasks_scanned") or 0)
    events_scanned = int(rec.get("events_scanned") or 0)
    if rec.get("tasks_error"):
        add_note("SA-VMCMODE-03", "%s task history unreadable (%s)" % (vc, rec["tasks_error"]))
    if rec.get("events_error"):
        add_note("SA-VMCMODE-03", "%s event history unreadable (%s)" % (vc, rec["events_error"]))
    if not rec.get("tasks_error") and not rec.get("events_error") and tasks_scanned == 0 and events_scanned == 0:
        add_note("SA-VMCMODE-03", "%s returned no task or event history in the %s window" % (vc, _fmt_window(rec.get("hours"))))
    if rec.get("tasks_capped") or rec.get("events_capped"):
        which = " and ".join([w for w, c in (("tasks", rec.get("tasks_capped")), ("events", rec.get("events_capped"))) if c])
        add_note("SA-VMCMODE-07", "%s %s scan hit the cap; older items in the window were not read" % (vc, which))

    # 4. Parse vpxd log lines (redacted BEFORE parsing/display; NO adjacent-line or timestamp user borrowing)
    parsed_logs = []
    read_activity = []
    for entry in log_entries_raw:
        msg = _redact(entry.get("message") or "").strip()
        ts = str(entry.get("time") or "").strip()
        is_certmgmt = bool(_CERTMGMT_RE.search(msg))
        is_opt = bool(_OPT_UPDATE_RE.search(msg))
        if not is_certmgmt and not is_opt:
            continue
        names_mode = bool(_CERTMGMT_MODE_RE.search(msg))
        is_read_query = bool(_READ_QUERY_RE.search(msg))
        is_failed = bool(_CHANGE_FAIL_RE.search(msg))
        new_val, trans = _extract_mode_change(msg)
        user = _extract_user(msg)
        log_name = _short_log_name(entry.get("log_key") or entry.get("source") or "vpxd")
        dt = _parse_iso(ts)
        raw_line = ("%s %s" % (ts, msg)).strip() if ts else msg

        # ONE attribution rule for vpxd log line: certmgmt.mode + new value + user on THAT SAME line (reads never count).
        is_confirmed = bool(names_mode and new_val and user and not is_read_query and not is_failed)
        if is_read_query and not trans:
            read_activity.append({
                "time": ts,
                "dt": dt,
                "source": "vpxd log",
                "log_name": log_name,
                "headline": "Option read / query (not a change)",
                "user": user,
                "ip": "",
                "user_agent": "",
                "raw": raw_line,
            })
            continue
        headline = trans if trans else ("vpxd.certmgmt reference" if is_certmgmt else "Option update requested")
        parsed_logs.append({
            "time": ts,
            "dt": dt,
            "source": "vpxd log",
            "log_name": log_name,
            "headline": headline,
            "transition": trans,
            "new_value": new_val,
            "user": user,
            "ip": "",
            "user_agent": "",
            "raw": raw_line,
            "message": msg,
            "is_confirmed": is_confirmed,
            "is_candidate": True,
        })

    # 5. Parse API tasks & events (redacted; ONE rule: OptionManager.updateValues + own vpxd.certmgmt.mode + user)
    api_records = []
    for t in tasks:
        ts = str(t.get("time") or "").strip()
        desc = _redact(t.get("description") or t.get("description_id") or t.get("name") or "OptionManager.updateValues").strip()
        state = str(t.get("state") or "").strip()
        user = str(t.get("user") or "").strip()
        ip = str(t.get("ip") or "").strip()
        agent = str(t.get("user_agent") or "").strip()
        opt_key = str(t.get("option_key") or "").strip()
        new_val = str(t.get("new_value") or "").strip()
        entity = str(t.get("entity") or "").strip()
        if not opt_key and (_CERTMGMT_MODE_RE.search(entity) or _CERTMGMT_MODE_RE.search(desc)):
            opt_key = MODE_KEY
        if opt_key.lower() == MODE_KEY and not new_val:
            nv, _ = _extract_mode_change(desc)
            if nv:
                new_val = nv
        is_read_query = bool(_READ_QUERY_RE.search(desc))
        is_opt_update = bool(_OPT_UPDATE_RE.search(desc)) and not is_read_query
        is_failed = state.lower() in ("error", "failed", "cancelled") or bool(_CHANGE_FAIL_RE.search(desc))
        is_mode_key = opt_key.lower() == MODE_KEY
        is_confirmed = bool(is_opt_update and is_mode_key and user and not is_failed)
        trans = ("mode = %s" % new_val) if (is_mode_key and new_val) else ("vpxd.certmgmt.mode updated" if is_mode_key else "")
        headline = trans if trans else ("Update option values" if is_opt_update else desc)
        dt = _parse_iso(ts)
        if is_read_query and not is_mode_key:
            read_activity.append({
                "time": ts, "dt": dt, "source": "API task", "log_name": "",
                "headline": "Option read / query (not a change)", "user": user, "ip": ip, "user_agent": agent, "raw": "",
            })
            continue
        api_records.append({
            "time": ts,
            "dt": dt,
            "source": "API task",
            "log_name": "",
            "headline": headline,
            "transition": trans,
            "new_value": new_val if is_mode_key else "",
            "option_key": opt_key if is_mode_key else "",
            "detail": desc,
            "user": user,
            "ip": ip,
            "user_agent": agent,
            "state": state,
            "raw": "",
            "is_confirmed": is_confirmed,
            "is_candidate": True,
        })

    for ev in events:
        ts = str(ev.get("time") or "").strip()
        desc = _redact(ev.get("description") or ev.get("message") or ev.get("type") or "API event").strip()
        info_desc = _redact(ev.get("info_description_id") or "").strip()
        etype = str(ev.get("type") or "").strip()
        user = str(ev.get("user") or "").strip()
        ip = str(ev.get("ip") or "").strip()
        agent = str(ev.get("user_agent") or "").strip()
        opt_key = str(ev.get("option_key") or "").strip()
        new_val = str(ev.get("new_value") or "").strip()
        entity = str(ev.get("entity") or "").strip()
        ev_blob = " ".join(p for p in (etype, info_desc, desc) if p)

        is_read_query = bool(_READ_QUERY_RE.search(ev_blob))
        is_failed = bool(_CHANGE_FAIL_RE.search(ev_blob))
        is_opt_update = bool(_OPT_UPDATE_RE.search(ev_blob)) and not is_read_query
        if not opt_key and (_CERTMGMT_MODE_RE.search(entity) or _CERTMGMT_MODE_RE.search(desc)):
            opt_key = MODE_KEY
        nv_desc, trans_desc = _extract_mode_change(desc)
        if opt_key.lower() == MODE_KEY and not new_val and nv_desc:
            new_val = nv_desc
        is_mode_key = opt_key.lower() == MODE_KEY
        is_confirmed = bool(is_opt_update and is_mode_key and user and not is_failed and not is_read_query)
        trans = trans_desc or (("mode = %s" % new_val) if (is_mode_key and new_val) else ("vpxd.certmgmt.mode updated" if is_mode_key else ""))
        headline = trans if trans else (desc[:120] if desc else "API event")
        dt = _parse_iso(ts)
        if is_read_query and not trans_desc:
            read_activity.append({
                "time": ts, "dt": dt, "source": "API event", "log_name": "",
                "headline": "Option read / query (not a change)", "user": user, "ip": ip, "user_agent": agent, "raw": desc,
            })
            continue
        api_records.append({
            "time": ts,
            "dt": dt,
            "source": "API event",
            "log_name": "",
            "headline": headline,
            "transition": trans,
            "new_value": new_val if is_mode_key else "",
            "option_key": opt_key if is_mode_key else "",
            "detail": desc,
            "user": user,
            "ip": ip,
            "user_agent": agent,
            "state": "",
            "raw": desc if desc != headline else "",
            "is_confirmed": is_confirmed,
            "is_candidate": True,
        })

    # Activity points for +-15 min "active around then" context when UNCONFIRMED.
    activity_points = []
    for item in parsed_logs + api_records + read_activity:
        if item.get("dt") is not None and item.get("user"):
            activity_points.append((item["dt"], item["user"]))
    for s in sessions:
        sdt = _parse_iso(s.get("time"))
        su = str(s.get("user") or "").strip()
        if sdt is not None and su:
            activity_points.append((sdt, su))

    # 6. ESXi host certificates
    vmca_issuers = opts.get("vmca_issuers") or []
    vc_hosts = []
    vmca_count = 0
    custom_count = 0
    self_signed_count = 0
    for c in certs:
        if c.get("kind") != "esxi":
            continue
        issuer = str(c.get("issuer") or "")
        is_ss = bool(c.get("self_signed"))
        is_vmca = (_vcf.vmware_cert_vmca(issuer) and not is_ss) or _vcf._named(issuer, vmca_issuers)
        if is_vmca:
            ca_type = "VMCA"
            vmca_count += 1
        elif is_ss:
            ca_type = "Self-signed"
            self_signed_count += 1
        else:
            ca_type = "Custom CA"
            custom_count += 1
        nb = str(c.get("not_before") or "")
        sans = [str(s) for s in (c.get("sans") or []) if s]
        ips = [s for s in sans if re.match(r"^[0-9.]+$", s)]
        vc_hosts.append({
            "name": str(c.get("name") or ""),
            "short_name": _short_host(c.get("name")),
            "vcenter": vc,
            "cluster": str(c.get("cluster") or ""),
            "datacenter": str(c.get("datacenter") or ""),
            "subject": str(c.get("subject") or ""),
            "issuer": issuer,
            "issuer_short": _dn_cn(issuer),
            "not_before": nb,
            "not_before_short": _fmt_dt(nb, tz_obj, "short") or "unknown",
            "not_before_full": _fmt_dt(nb, tz_obj, "full") or "unknown",
            "not_after": str(c.get("not_after") or ""),
            "expires": str(c.get("expires") or ""),
            "ca_type": ca_type,
            "is_vmca": is_vmca,
            "sans": sans,
            "ipv4": ips[0] if ips else "",
            "status": str(c.get("status") or ""),
            "unread": False,
            "why": "",
        })

    unread_hosts = []
    for nc in not_checked:
        if nc.get("kind") != "esxi":
            continue
        unread_hosts.append({
            "name": str(nc.get("name") or ""),
            "short_name": _short_host(nc.get("name")),
            "vcenter": vc,
            "cluster": str(nc.get("cluster") or ""),
            "datacenter": "",
            "subject": "",
            "issuer": "",
            "issuer_short": "Not checked",
            "not_before": "",
            "not_before_short": "-",
            "not_before_full": "-",
            "not_after": "",
            "expires": "",
            "ca_type": "Not checked",
            "is_vmca": False,
            "sans": [],
            "ipv4": "",
            "status": "not_checked",
            "unread": True,
            "why": _redact(nc.get("why") or "certificate could not be read"),
        })

    if certs_global_err:
        add_note("SA-VMCMODE-05", "%s ESXi host certificates could not be read (%s)" % (vc, certs_global_err))
    elif unread_hosts:
        add_note("SA-VMCMODE-05", "%s: %d ESXi host certificate(s) could not be read (%s)" % (
            vc, len(unread_hosts), ", ".join(h["short_name"] for h in unread_hosts[:5])))

    vc_hosts.sort(key=lambda h: (h["not_before"] or "", h["name"]), reverse=True)
    all_hosts = unread_hosts + vc_hosts

    # 7. Attribution state — ONE rule across all sources, newest qualifying record wins.
    all_candidates = parsed_logs + api_records
    confirmed_records = sorted(
        [r for r in all_candidates if r["is_confirmed"]],
        key=lambda r: r["time"] or "",
        reverse=True,
    )
    unconf_candidates = sorted(
        [r for r in all_candidates if r["is_candidate"] and not r["is_confirmed"]],
        key=lambda r: r["time"] or "",
        reverse=True,
    )

    if confirmed_records:
        top = confirmed_records[0]
        last_change = {
            "status": "confirmed",
            "label": _fmt_dt(top["time"], tz_obj, "day_time") or top["time"],
            "time": top["time"],
            "time_full": _fmt_dt(top["time"], tz_obj, "full"),
            "user": top["user"],
            "ip": top["ip"],
            "user_agent": top["user_agent"],
            "transition": top["transition"],
            "new_value": top["new_value"],
            "source": top["source"],
            "sub_line": top["user"],
            "sub_meta": top["source"],
            "raw": top["raw"],
            "nearby_users": [],
        }
    elif unconf_candidates:
        top = unconf_candidates[0]
        nearby = _nearby_users(top["dt"], activity_points)
        nearby_txt = (
            "Active around then (±15 min): %s" % ", ".join(nearby)
            if nearby
            else "No users active within ±15 min (no confirming record)"
        )
        last_change = {
            "status": "unconfirmed",
            "label": "UNCONFIRMED",
            "time": top["time"],
            "time_full": _fmt_dt(top["time"], tz_obj, "full"),
            "user": "",
            "ip": "",
            "user_agent": "",
            "transition": top["transition"],
            "new_value": top["new_value"],
            "source": "%s · unconfirmed" % top["source"],
            "sub_line": "%s · %s (candidate)" % (_fmt_dt(top["time"], tz_obj, "day_time") or top["time"], top["source"]),
            "sub_meta": nearby_txt,
            "raw": top["raw"],
            "nearby_users": nearby,
        }
    else:
        win_begin = str(rec.get("window_begin") or "")
        recent_vmca = [h for h in vc_hosts if h["is_vmca"] and h["not_before"] and h["not_before"] >= win_begin]
        mixed_issuers = vmca_count > 0 and custom_count > 0
        if mixed_issuers or (recent_vmca and mode.lower() in ("vmca", "vcenter")):
            ref_host = recent_vmca[0] if recent_vmca else vc_hosts[0]
            nearby = _nearby_users(_parse_iso(ref_host["not_before"]), activity_points)
            nearby_txt = (
                "Active around then (±15 min): %s" % ", ".join(nearby)
                if nearby
                else "Host issuers suggest change; no confirming record"
            )
            last_change = {
                "status": "unconfirmed",
                "label": "UNCONFIRMED",
                "time": ref_host["not_before"],
                "time_full": ref_host["not_before_full"],
                "user": "",
                "ip": "",
                "user_agent": "",
                "transition": "",
                "new_value": "",
                "source": "host cert · unconfirmed",
                "sub_line": "%s · %s cert" % (ref_host["not_before_short"], ref_host["short_name"]),
                "sub_meta": nearby_txt,
                "raw": "",
                "nearby_users": nearby,
            }
        else:
            last_change = {
                "status": "none",
                "label": "None in window",
                "time": "",
                "time_full": "",
                "user": "",
                "ip": "",
                "user_agent": "",
                "transition": "",
                "new_value": "",
                "source": "",
                "sub_line": "No mode change seen",
                "sub_meta": "in last %s" % _fmt_window(rec.get("hours")),
                "raw": "",
                "nearby_users": [],
            }

    # 8. Build unified timeline: Mode-change candidates first (newest first), then Related activity (newest first)
    cand_rows = []
    for x in all_candidates:
        d_part, t_part = _fmt_dt(x["time"], tz_obj, "split") or ("-", "")
        if x["is_confirmed"]:
            meta = _client_meta(x["user"], x["ip"], x["user_agent"])
            row_user = x["user"]
        else:
            row_user = ""
            if x["user"]:
                base_meta = _client_meta(x["user"], x["ip"], x["user_agent"])
                meta = "Active around then: %s (unconfirmed)" % base_meta
            else:
                nb = _nearby_users(x["dt"], activity_points)
                meta = ("Active around then (±15 min): %s" % ", ".join(nb)) if nb else "Unconfirmed (no user on record)"
            if x.get("state") and x["state"].lower() not in ("success", ""):
                meta = ("%s · state %s" % (meta, x["state"])).strip(" ·")
        cand_rows.append({
            "group": "candidate",
            "time": x["time"],
            "time_day": d_part,
            "time_clock": t_part,
            "time_full": _fmt_dt(x["time"], tz_obj, "full"),
            "source": x["source"],
            "log_name": x.get("log_name", ""),
            "headline": x["headline"],
            "meta": meta,
            "user": row_user,
            "confirmed": x["is_confirmed"],
            "raw": x["raw"],
            "vcenter": vc,
        })
    cand_rows.sort(key=lambda r: (r["time"] or "", 1 if r["confirmed"] else 0), reverse=True)

    related_rows = []
    for ra in read_activity:
        d_part, t_part = _fmt_dt(ra["time"], tz_obj, "split") or ("-", "")
        related_rows.append({
            "group": "related",
            "time": ra["time"],
            "time_day": d_part,
            "time_clock": t_part,
            "time_full": _fmt_dt(ra["time"], tz_obj, "full"),
            "source": ra["source"],
            "log_name": ra.get("log_name", ""),
            "headline": ra["headline"],
            "meta": _client_meta(ra["user"], ra["ip"], ra["user_agent"]) or "read-only query",
            "user": ra["user"],
            "raw": ra["raw"],
            "vcenter": vc,
        })
    for h in vc_hosts:
        if not h["not_before"]:
            continue
        d_part, t_part = _fmt_dt(h["not_before"], tz_obj, "split") or ("-", "")
        related_rows.append({
            "group": "related",
            "time": h["not_before"],
            "time_day": d_part,
            "time_clock": t_part,
            "time_full": h["not_before_full"],
            "source": "host cert",
            "log_name": "",
            "headline": "%s · %s certificate valid from" % (h["short_name"], h["ca_type"]),
            "meta": "Issuer: %s" % h["issuer_short"],
            "user": "",
            "raw": "",
            "vcenter": vc,
        })
    for s in sessions:
        ts = str(s.get("time") or "")
        d_part, t_part = _fmt_dt(ts, tz_obj, "split") or ("-", "")
        related_rows.append({
            "group": "related",
            "time": ts,
            "time_day": d_part,
            "time_clock": t_part,
            "time_full": _fmt_dt(ts, tz_obj, "full"),
            "source": "API event",
            "log_name": "",
            "headline": "Active session",
            "meta": _client_meta(s.get("user"), s.get("ip"), s.get("user_agent")),
            "user": str(s.get("user") or ""),
            "raw": "",
            "vcenter": vc,
        })
    related_rows.sort(key=lambda r: r["time"] or "", reverse=True)

    # 9. History span / oldest event read
    oldest_candidates = [t for t in (rec.get("oldest_event_time"), rec.get("oldest_task_time")) if t]
    oldest_time = min(oldest_candidates) if oldest_candidates else ""
    oldest_event_fmt = _fmt_dt(oldest_time, tz_obj, "date_only") if oldest_time else ""
    end_fmt = _fmt_dt(rec.get("window_end"), tz_obj, "date_only")
    max_age = retention.get("event.maxAge") or retention.get("task.maxAge") or ""
    if oldest_time:
        history_span = "%s–%s (%d events, %d tasks scanned)" % (oldest_event_fmt, end_fmt, events_scanned, tasks_scanned)
    else:
        history_span = "No retained events/tasks read (%d events, %d tasks scanned)" % (events_scanned, tasks_scanned)

    issuer_parts = []
    if vmca_count:
        issuer_parts.append("%d VMCA" % vmca_count)
    if custom_count:
        issuer_parts.append("%d custom" % custom_count)
    if self_signed_count:
        issuer_parts.append("%d self-signed" % self_signed_count)
    if not issuer_parts:
        issuer_summary = "0 hosts" if not unread_hosts else "%d unread" % len(unread_hosts)
    else:
        issuer_summary = " · ".join(issuer_parts)
    host_count_sub = "%d ESXi host%s" % (len(vc_hosts), "" if len(vc_hosts) == 1 else "s")
    if unread_hosts:
        host_count_sub += " · %d unread" % len(unread_hosts)

    window_label = "%s days" % max_age if max_age.isdigit() else _fmt_window(rec.get("hours"))
    if oldest_event_fmt:
        window_sub = "Oldest event: %s · %s" % (oldest_event_fmt, tz_abbr)
    elif max_age.isdigit():
        window_sub = "event.maxAge · %s" % tz_abbr
    else:
        window_sub = "Lookback window · %s" % tz_abbr

    # Collect all seen account strings on this vCenter (for ACT masking & unconfirmed actor stripping).
    seen_users = sorted({u for _, u in activity_points if u}, key=lambda x: x.lower())

    return {
        "vcenter": vc,
        "version": rec.get("version") or "",
        "build": rec.get("build") or "",
        "mode": mode,
        "mode_defaulted": mode_defaulted,
        "certmgmt_options": cert_opts,
        "retention": retention,
        "last_change": last_change,
        "candidates": cand_rows,
        "related": related_rows,
        "hosts": all_hosts,
        "host_counts": {
            "total": len(vc_hosts),
            "vmca": vmca_count,
            "custom": custom_count,
            "self_signed": self_signed_count,
            "unread": len(unread_hosts),
        },
        "issuer_summary": issuer_summary,
        "host_count_sub": host_count_sub,
        "window_label": window_label,
        "window_sub": window_sub,
        "oldest_event_time": oldest_time,
        "oldest_event_fmt": oldest_event_fmt,
        "history_span": history_span,
        "logs_ok": logs_ok,
        "logs_error": logs_error,
        "logs_read_lines": logs_read_lines,
        "logs_matched": len(parsed_logs),
        "events_scanned": events_scanned,
        "tasks_scanned": tasks_scanned,
        "notes": notes,
        "seen_users": seen_users,
    }


def vmware_cert_mode_analyze(mode_read, certs_read=None, logs_read=None, opts=None):
    """Combine site_vmware_cert_mode, site_vmware_certs, and site_vmware_logs outputs."""
    o = opts or {}
    tz_obj, tz_name = _zone(o.get("time_zone", "Europe/Berlin"))
    mr = mode_read or {}
    cr = certs_read or {}
    lr = logs_read or {}

    read_at = str(mr.get("read_at") or "")
    tz_abbr = _fmt_dt(read_at or datetime.datetime.now(datetime.timezone.utc), tz_obj, "tz") or "UTC"
    read_at_fmt = _fmt_dt(read_at, tz_obj, "full") if read_at else ""

    only_vcs = _split_names(o.get("only_vcenters"))
    records = list(mr.get("records") or [])
    global_notes = []

    if only_vcs:
        filtered = [r for r in records if _matches_vc(r.get("vcenter"), only_vcs)]
        missing = [w for w in only_vcs if not any(_matches_vc(r.get("vcenter"), [w]) for r in records)]
        if missing:
            detail = "vCenter(s) not matched: %s" % ", ".join(missing)
            global_notes.append({"code": "SA-VMCMODE-08", "detail": detail, "line": coded_line("SA-VMCMODE-08", detail)})
        if filtered:
            records = filtered

    unread_vcs = [s for s in (mr.get("vcenters") or []) if s.get("error")]
    for u in unread_vcs:
        if only_vcs and not _matches_vc(u.get("name"), only_vcs):
            continue
        detail = "vCenter %s could not be read (%s)" % (u.get("name"), _redact(u.get("error")))
        global_notes.append({"code": "SA-VMCMODE-05", "detail": detail, "line": coded_line("SA-VMCMODE-05", detail)})

    certs_global_err = _redact(cr.get("msg") or "") if cr.get("failed") else ""
    logs_global_err = _redact(lr.get("msg") or "") if lr.get("failed") else ""

    certs_by_vc = {}
    for c in (cr.get("certs") or []):
        certs_by_vc.setdefault(str(c.get("vcenter") or "").lower(), []).append(c)
    nc_by_vc = {}
    for nc in (cr.get("not_checked") or []):
        nc_by_vc.setdefault(str(nc.get("vcenter") or "").lower(), []).append(nc)
    logs_by_vc = {}
    for row in (lr.get("hosts") or []):
        if row.get("source") == "vcenter":
            logs_by_vc[str(row.get("vcenter") or row.get("host") or "").lower()] = row

    analyzed = []
    for rec in records:
        vkey = str(rec.get("vcenter") or "").lower()
        analyzed.append(_analyze_one_vcenter(
            rec,
            certs_by_vc.get(vkey, []),
            nc_by_vc.get(vkey, []),
            logs_by_vc.get(vkey),
            logs_global_err,
            certs_global_err,
            o,
            tz_obj,
            tz_abbr,
        ))

    any_confirmed = any(v["last_change"]["status"] == "confirmed" for v in analyzed)
    any_unconfirmed = any(v["last_change"]["status"] == "unconfirmed" for v in analyzed)
    any_unread = bool(unread_vcs) or any(v["host_counts"]["unread"] > 0 for v in analyzed)
    status = "warning" if (any_unconfirmed or any_unread) else "ok"

    return {
        "vcenters": analyzed,
        "unread_vcenters": unread_vcs,
        "global_notes": global_notes,
        "read_at": read_at,
        "read_at_fmt": read_at_fmt,
        "time_zone": tz_name,
        "tz_abbr": tz_abbr,
        "hours": float(o.get("hours") or 720),
        "site_label": str(o.get("site_label") or "").strip(),
        "act_enabled": bool(o.get("act_enabled")),
        "status": status,
        "any_confirmed": any_confirmed,
        "any_unconfirmed": any_unconfirmed,
    }


def _act_question_for_vcenter(v, analysis, opts):
    """Build ONE standalone ACT question containing ONLY this vCenter's records."""
    o = opts or {}
    vc = v["vcenter"]
    lc = v["last_change"]
    vc_confirmed = lc["status"] == "confirmed"

    lines = [
        "VMWARE CERTIFICATE MODE HISTORY EVIDENCE FOR ONE VCENTER ONLY (read-only; window %s, timezone %s)." % (
            _fmt_window((analysis or {}).get("hours")), (analysis or {}).get("tz_abbr", "UTC")),
        "",
        "VCENTER %s: vpxd.certmgmt.mode=%s (defaulted=%s); hosts: %s (%s); status=%s (%s)" % (
            vc, v["mode"], v["mode_defaulted"], v["issuer_summary"], v["host_count_sub"],
            lc["status"], lc["sub_meta"]),
        "  History span: %s; vpxd logs ok=%s (matched=%d, err=%s)" % (
            v["history_span"], v["logs_ok"], v["logs_matched"], v["logs_error"] or "none"),
    ]
    names = {vc}
    items = []
    idx = 0
    if v["candidates"]:
        lines.append("  MODE-CHANGE CANDIDATES (newest first):")
        for c in v["candidates"][:25]:
            idx += 1
            if c.get("user"):
                names.add(c["user"])
            lines.append("    #%d | %s | %s | confirmed=%s | %s | %s | %s" % (
                idx, c["time_full"] or c["time"], c["source"], c.get("confirmed", False),
                c["headline"], c["meta"] or "-", c["raw"] or "-"))
            items.append({"id": "#%d" % idx, "level": "info", "title": c["headline"], "count": 1, "hosts": [vc]})
    else:
        lines.append("  MODE-CHANGE CANDIDATES: none")

    if v["hosts"]:
        lines.append("  ESXI HOST CERTIFICATES:")
        for h in v["hosts"][:30]:
            names.add(h["name"])
            lines.append("    %s | %s | issuer=%s | not_before=%s | unread=%s" % (
                h["name"], h["ca_type"], h["issuer_short"], h["not_before_full"], h["unread"]))

    if v["notes"]:
        lines.append("  COLLECTION NOTES:")
        for n in v["notes"]:
            lines.append("    %s" % n["line"])

    for u in v.get("seen_users") or []:
        names.add(u)

    if not items:
        items.append({"id": "#1", "level": "info", "title": "No mode-change candidates in window", "count": 1, "hosts": [vc]})

    if vc_confirmed:
        rule_line = (
            "A single confirming record exists for this vCenter. You may cite only the confirmed actor from that record "
            "and must still note that this card is an ACT opinion, not evidence."
        )
    else:
        rule_line = (
            "CRITICAL RULE: This vCenter is NOT CONFIRMED. You MUST set confirmed=false and actor=\"\", "
            "and you MUST NOT name any user or account as the changer anywhere in verdict or likely_cause."
        )

    task = [
        "Review this read-only VMware certificate mode history evidence for %s ONLY (vpxd.certmgmt.mode)." % vc,
        "You cannot run any commands; base every statement strictly on the evidence above.",
        rule_line,
        "Give a concise 2-3 sentence summary of what the evidence shows, plus up to 3 read-only checks an engineer can run next.",
        "",
        "End your answer with exactly one JSON object between %s and %s:" % (MARK_BEGIN, MARK_END),
        MARK_BEGIN,
        '{"verdict": "2-3 sentence plain summary", "actor": "", "likely_cause": "one short line", '
        '"confidence": 75, "confirmed": false, "checks": [{"do": "what to check", "cmd": "optional read-only command"}]}',
        MARK_END,
        "Plain text inside JSON strings (no markdown).",
    ]
    if o.get("extra"):
        task += ["", str(o["extra"])]

    mask_names = sorted(n for n in names if n and not re.match(r"^[\d.:]+$", n) and not re.search(r"\s", n))
    return {
        "key": vc,
        "vcenter": vc,
        "items": items,
        "evidence": _redact("\n".join(lines)),
        "task": "\n".join(task),
        "names": mask_names,
    }


def vmware_cert_mode_act_input(analysis, opts=None):
    """Build per-vCenter ACT evidence-mode questions (each vCenter gets ONLY its own records)."""
    o = opts or {}
    vcs = (analysis or {}).get("vcenters") or []
    questions = [_act_question_for_vcenter(v, analysis, o) for v in vcs]
    all_names = sorted({n for q in questions for n in q["names"]})
    return {
        "questions": questions,
        "names": all_names,
        "count": len(questions),
    }


def _extract_act_json(raw_or_parsed):
    if isinstance(raw_or_parsed, dict):
        if raw_or_parsed.get("verdict") or raw_or_parsed.get("likely_cause"):
            return raw_or_parsed
        raw = str(raw_or_parsed.get("raw") or raw_or_parsed.get("text") or raw_or_parsed.get("answer") or "")
    else:
        raw = str(raw_or_parsed or "")
    if MARK_BEGIN in raw and MARK_END in raw:
        body = raw.split(MARK_BEGIN, 1)[1].split(MARK_END, 1)[0].strip()
        try:
            obj = json.loads(body)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
    m = re.search(r"\{[^{}]*\"verdict\"[^{}]*\}", raw, re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except ValueError:
            pass
    return None


def _strip_unconfirmed_actors(text, known_users):
    """Strip any actor line or named account from ACT text for a vCenter that is NOT confirmed."""
    s = _redact(text or "")
    if not s:
        return ""
    s = _ACT_ACTOR_LINE_RE.sub("", s)
    # Remove any known account (full account and local part >= 3 chars) from this vCenter.
    tokens = []
    for u in known_users or []:
        us = str(u or "").strip()
        if not us:
            continue
        tokens.append(us)
        if "@" in us:
            local = us.split("@", 1)[0]
            if len(local) >= 3:
                tokens.append(local)
        elif "\\" in us:
            local = us.split("\\", 1)[1]
            if len(local) >= 3:
                tokens.append(local)
    for tok in sorted(set(tokens), key=len, reverse=True):
        pat = re.compile(r"(?:\bby\s+(?:user\s+|account\s+)?)?(?<![A-Za-z0-9_])" + re.escape(tok) + r"(?![A-Za-z0-9_])", re.I)
        s = pat.sub("(actor unconfirmed)", s)
    # Also scrub any UPN or DOMAIN\user pattern (even if hallucinated by the model).
    s = _ACT_UPN_OR_DOM_RE.sub("(actor unconfirmed)", s)
    # Scrub generic "changed/switched/updated by <name>" actor claims.
    s = _ACT_BY_ACTOR_RE.sub(r"\1 (actor unconfirmed)", s)
    s = re.sub(r"(?:\(actor unconfirmed\)\s*){2,}", "(actor unconfirmed) ", s)
    return " ".join(s.split()).strip()


def _parse_one_vc_act(v, ans, global_why_not):
    """Parse one vCenter's ACT answer, enforcing per-vCenter confirmation and stripping unconfirmed actors."""
    vc = v["vcenter"]
    vc_confirmed = v["last_change"]["status"] == "confirmed"
    base = {
        "vcenter": vc,
        "asked": True,
        "shown": False,
        "code": "",
        "note": "",
        "label": ACT_OPINION_LABEL,
        "verdict": "",
        "actor": "",
        "likely_cause": "",
        "confidence": 0,
        "confirmed": False,
        "checks": [],
        "model": "",
    }
    if not ans or not ans.get("ran"):
        why = str((ans or {}).get("reason") or global_why_not or "ACT did not run").strip()
        base["code"] = "SA-VMCMODE-06"
        base["note"] = coded_line("SA-VMCMODE-06", "%s: %s" % (vc, why))
        return base

    obj = _extract_act_json(ans)
    if not obj or not str(obj.get("verdict") or "").strip():
        why = str((ans or {}).get("error") or "ACT response did not contain a readable JSON review")
        base["code"] = "SA-VMCMODE-06"
        base["note"] = coded_line("SA-VMCMODE-06", "%s: %s" % (vc, why))
        return base

    try:
        conf = max(0, min(100, int(obj.get("confidence", 0))))
    except (TypeError, ValueError):
        conf = 0

    known_users = list(v.get("seen_users") or [])
    if v["last_change"].get("user"):
        known_users.append(v["last_change"]["user"])
    known_users.extend(v["last_change"].get("nearby_users") or [])

    confirmed = bool(obj.get("confirmed")) and vc_confirmed
    raw_verdict = str(obj.get("verdict") or "").strip()
    raw_cause = str(obj.get("likely_cause") or "").strip()
    raw_actor = str(obj.get("actor") or "").strip()

    if vc_confirmed and confirmed:
        verdict = _redact(raw_verdict)[:600]
        likely_cause = _redact(raw_cause)[:200]
        # Actor line only for CONFIRMED vCenter; keep ACT's actor only if it matches the confirmed user, else confirmed user.
        confirmed_user = str(v["last_change"].get("user") or "").strip()
        if raw_actor and confirmed_user and raw_actor.lower() == confirmed_user.lower():
            actor = confirmed_user
        else:
            actor = confirmed_user
    else:
        # Never show an actor for a vCenter that is not CONFIRMED; strip/blank the actor line and any actor mentions.
        confirmed = False
        actor = ""
        verdict = _strip_unconfirmed_actors(raw_verdict, known_users)[:600]
        likely_cause = _strip_unconfirmed_actors(raw_cause, known_users)[:200]

    checks = []
    for ch in (obj.get("checks") or [])[:4]:
        if isinstance(ch, dict) and str(ch.get("do") or "").strip():
            do_txt = _redact(ch["do"]).strip()[:200]
            cmd_txt = _redact(ch.get("cmd") or "").strip()[:300]
            if not vc_confirmed:
                do_txt = _strip_unconfirmed_actors(do_txt, known_users)[:200]
            checks.append({"do": do_txt, "cmd": cmd_txt})

    base.update({
        "shown": True,
        "verdict": verdict,
        "actor": actor,
        "likely_cause": likely_cause,
        "confidence": conf,
        "confirmed": confirmed,
        "checks": checks,
        "model": str(ans.get("model") or "").strip(),
    })
    return base


def vmware_cert_mode_act_section(analysis, answers, opts=None):
    """Turn per-vCenter ACT answers into per-vCenter review cards ('ACT opinion - not evidence')."""
    o = opts or {}
    if not o.get("asked"):
        return {"asked": False, "shown": False, "by_vcenter": {}, "notes": []}

    vcs = (analysis or {}).get("vcenters") or []
    ans_map = answers if isinstance(answers, dict) else {}
    global_why = str(o.get("why_not") or o.get("reason") or "").strip()

    by_vc = {}
    notes = []
    for v in vcs:
        vc = v["vcenter"]
        vc_ans = ans_map.get(vc)
        card = _parse_one_vc_act(v, vc_ans, global_why)
        by_vc[vc] = card
        if card.get("note"):
            notes.append(card["note"])

    return {
        "asked": True,
        "shown": any(c["shown"] for c in by_vc.values()),
        "by_vcenter": by_vc,
        "notes": notes,
    }


def vmware_cert_mode_report(analysis, act_section=None, opts=None):
    """Build standard site_email _report dict (email, plain text, .xlsx, JSON, report_web_copy fallback)."""
    a = analysis or {}
    act = act_section or {}
    act_by_vc = act.get("by_vcenter") or {}
    vcs = a.get("vcenters") or []
    tz_abbr = a.get("tz_abbr", "UTC")

    modes = sorted(set(v["mode"] for v in vcs)) or ["unknown"]
    mode_txt = ", ".join(modes)
    total_hosts = sum(v["host_counts"]["total"] for v in vcs)
    total_vmca = sum(v["host_counts"]["vmca"] for v in vcs)
    total_custom = sum(v["host_counts"]["custom"] for v in vcs)
    total_unread = sum(v["host_counts"]["unread"] for v in vcs)

    if any(v["last_change"]["status"] == "confirmed" for v in vcs):
        first_c = next(v for v in vcs if v["last_change"]["status"] == "confirmed")
        last_val = first_c["last_change"]["label"]
        last_status = "info"
    elif any(v["last_change"]["status"] == "unconfirmed" for v in vcs):
        last_val = "UNCONFIRMED"
        last_status = "warning"
    else:
        last_val = "None in window"
        last_status = "ok"

    summary = [
        {"label": "Current mode", "value": mode_txt, "status": "ok" if mode_txt == "custom" else "info"},
        {"label": "Last change seen", "value": last_val, "status": last_status},
        {"label": "Host issuers", "value": "%d VMCA / %d custom" % (total_vmca, total_custom),
         "status": "warning" if total_unread else "ok"},
        {"label": "Data window", "value": vcs[0]["window_label"] if len(vcs) == 1 else _fmt_window(a.get("hours"))},
    ]

    sections = []

    # Timeline table (mode-change candidates first, newest first)
    tl_rows, tl_rs = [], []
    for v in vcs:
        for r in v["candidates"]:
            ev_txt = r["headline"] + ((" — " + r["raw"]) if r["raw"] else "")
            tl_rows.append(["Candidate", r["time_full"] or r["time"], r["source"], v["vcenter"], r["meta"] or "-", ev_txt])
            tl_rs.append("info" if r.get("confirmed") else "warning")
        for r in v["related"]:
            tl_rows.append(["Related", r["time_full"] or r["time"], r["source"], v["vcenter"], r["meta"] or "-", r["headline"]])
            tl_rs.append("")
    if tl_rows:
        sections.append({
            "title": "Change timeline",
            "text": "Newest first within each group (mode-change candidates first). Times in %s." % tz_abbr,
            "columns": ["Group", "Time (%s)" % tz_abbr, "Source", "vCenter", "User / detail", "Evidence"],
            "rows": tl_rows,
            "row_status": tl_rs,
        })
    else:
        sections.append({
            "title": "Change timeline",
            "lines": ["No mode-change candidates or related certificate events found in the retained window."],
        })

    # Host certificates table (one row per host)
    host_rows, host_rs = [], []
    for v in vcs:
        for h in v["hosts"]:
            if h["unread"]:
                host_rows.append([h["name"], v["vcenter"], "Not checked", "-", "Not checked", h["why"]])
                host_rs.append("warning")
            else:
                detail = "Subject %s; expires %s" % (h["subject"] or h["name"], h["expires"] or "-")
                host_rows.append([h["name"], v["vcenter"], h["issuer_short"], h["not_before_full"], h["ca_type"], detail])
                host_rs.append("info" if h["is_vmca"] else "ok")
    if host_rows:
        sections.append({
            "title": "Host certificates",
            "text": "%d ESXi host(s) across %d vCenter(s). Not-before shows when each host certificate took effect." % (total_hosts + total_unread, len(vcs)),
            "columns": ["Host", "vCenter", "Issuer", "Not before (%s)" % tz_abbr, "CA type", "Details"],
            "rows": host_rows,
            "row_status": host_rs,
        })

    # Collection notes (coded SA-VMCMODE-nn lines + history coverage + allow-listed options only)
    note_lines = [n["line"] for n in (a.get("global_notes") or [])]
    for v in vcs:
        for n in v["notes"]:
            note_lines.append(n["line"])
        note_lines.append("%s: API history %s." % (v["vcenter"], v["history_span"]))
        opt_pairs = [
            "%s=%s" % (k, val)
            for k, val in sorted(v["certmgmt_options"].items())
            if is_allowed_certmgmt_option(k, val)
        ]
        if opt_pairs:
            note_lines.append("%s options: %s" % (v["vcenter"], ", ".join(opt_pairs)))
    for anote in act.get("notes") or []:
        note_lines.append(anote)
    if note_lines:
        if len(note_lines) <= 5:
            sections.append({"title": "Collection notes", "lines": note_lines})
        else:
            sections.append({"title": "Collection notes", "columns": ["Note"], "rows": [[ln] for ln in note_lines]})

    # Optional per-vCenter ACT review sections ("ACT opinion - not evidence")
    for v in vcs:
        vc_card = act_by_vc.get(v["vcenter"])
        if not vc_card or not vc_card.get("shown"):
            continue
        vc_confirmed = v["last_change"]["status"] == "confirmed" and bool(vc_card.get("confirmed"))
        act_lines = [
            "%s (%s)" % (ACT_OPINION_LABEL, v["vcenter"]),
            "Review (%d%% confidence%s): %s" % (
                vc_card["confidence"], ", UNCONFIRMED" if not vc_confirmed else "", vc_card["verdict"]),
        ]
        if vc_confirmed and vc_card.get("actor"):
            act_lines.append("Actor: %s" % vc_card["actor"])
        if vc_card.get("likely_cause"):
            act_lines.append("Likely cause: %s" % vc_card["likely_cause"])
        for ch in vc_card.get("checks") or []:
            act_lines.append("Check: %s%s" % (ch["do"], (" — " + ch["cmd"]) if ch.get("cmd") else ""))
        sections.append({"title": "ACT review — %s" % v["vcenter"], "status": "info", "lines": act_lines})

    vc_names = ", ".join(v["vcenter"] for v in vcs) or "vCenter"
    return {
        "title": "VMware - certificate mode history: %s (%s)" % (mode_txt, last_val),
        "subtitle": "Read-only certificate mode audit for %s (%s)" % (vc_names, tz_abbr),
        "status": a.get("status", "ok"),
        "summary": summary,
        "sections": sections,
    }


def _e(val):
    return _html.escape(str(val if val is not None else ""), quote=True)


_WEB_CSS = r"""
*{box-sizing:border-box}
:root{
  --bg:#f4f7fa;--surface:#ffffff;--surface-alt:#f6f7f8;--group-bg:#fafbfd;
  --ink:#173a60;--fg:#1b2c40;--accent:#265b96;--soft:#eef5ff;--line:#cbd6e1;--mute:#53667b;
  --ok:#196043;--ok-bg:#e7f6ee;--warn:#8a4b00;--warn-bg:#fdf2df;--warn-bd:#e5be7a;
  --custom-bg:#f5f2ee;--custom-fg:#5d4c38;--shadow:0 1px 2px rgba(23,58,96,.05);
  color-scheme:light;
}
@media (prefers-color-scheme:dark){
  :root:not([data-theme="light"]){
    --bg:#0e141b;--surface:#151d26;--surface-alt:#1a2430;--group-bg:#18222d;
    --ink:#dce9f8;--fg:#d5e0ec;--accent:#6ca8eb;--soft:#1a2b40;--line:#2b3a4b;--mute:#94a7bc;
    --ok:#52d198;--ok-bg:rgba(82,209,152,.14);--warn:#f2b857;--warn-bg:rgba(242,184,87,.14);--warn-bd:rgba(242,184,87,.42);
    --custom-bg:#2a251f;--custom-fg:#e3d4be;--shadow:0 1px 3px rgba(0,0,0,.35);
    color-scheme:dark;
  }
}
:root[data-theme="dark"],:root:has(#cm-theme-dark:checked){
  --bg:#0e141b;--surface:#151d26;--surface-alt:#1a2430;--group-bg:#18222d;
  --ink:#dce9f8;--fg:#d5e0ec;--accent:#6ca8eb;--soft:#1a2b40;--line:#2b3a4b;--mute:#94a7bc;
  --ok:#52d198;--ok-bg:rgba(82,209,152,.14);--warn:#f2b857;--warn-bg:rgba(242,184,87,.14);--warn-bd:rgba(242,184,87,.42);
  --custom-bg:#2a251f;--custom-fg:#e3d4be;--shadow:0 1px 3px rgba(0,0,0,.35);
  color-scheme:dark;
}
:root:has(#cm-theme-light:checked){
  --bg:#f4f7fa;--surface:#ffffff;--surface-alt:#f6f7f8;--group-bg:#fafbfd;
  --ink:#173a60;--fg:#1b2c40;--accent:#265b96;--soft:#eef5ff;--line:#cbd6e1;--mute:#53667b;
  --ok:#196043;--ok-bg:#e7f6ee;--warn:#8a4b00;--warn-bg:#fdf2df;--warn-bd:#e5be7a;
  --custom-bg:#f5f2ee;--custom-fg:#5d4c38;--shadow:0 1px 2px rgba(23,58,96,.05);
  color-scheme:light;
}
html{scroll-behavior:smooth;background:var(--bg)}
body{margin:0;color:var(--fg);background:var(--bg);font:15px/1.48 "Segoe UI",Arial,Helvetica,sans-serif;overflow-wrap:anywhere}
.top{border-bottom:1px solid var(--line);background:var(--surface)}
.bar,main{max-width:1220px;margin:auto;padding:0 36px}
.bar{min-height:48px;display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;font-size:13px;color:var(--mute);padding-block:6px}
.bar-left,.bar-right{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.logoimg{height:24px;width:auto;vertical-align:middle}
.brand{font-weight:700;color:var(--ink)}
.slash{padding:0 4px;color:var(--mute);opacity:.6}
.theme-sw{display:inline-flex;border:1px solid var(--line);border-radius:4px;overflow:hidden}
.theme-sw input{position:absolute;opacity:0;pointer-events:none}
.theme-sw label{padding:3px 9px;cursor:pointer;font-size:12px;color:var(--mute);background:var(--surface)}
.theme-sw input:checked+label{background:var(--soft);color:var(--ink);font-weight:600}
main{padding-bottom:36px}
.mast{display:flex;align-items:flex-end;justify-content:space-between;gap:12px;padding:28px 0 20px;flex-wrap:wrap}
.mast p,p{margin:0}
.k,th,.group{font-size:11px;font-weight:700;letter-spacing:.09em;text-transform:uppercase}
.k{color:var(--accent)}
h1,h2,h3{color:var(--ink);margin:0}
h1{font-size:clamp(27px,3vw,40px);line-height:1.14;letter-spacing:-.035em;margin:5px 0 0}
h2{font-size:21px;letter-spacing:-.025em}
.sub,small{font-size:13px;color:var(--mute)}
.status{color:var(--ok);font-weight:700}
.status.warn{color:var(--warn)}
.status:before{content:'\25CF';font-size:10px;margin-right:6px}
.scope{text-align:right}
.vc-block+.vc-block{margin-top:32px;padding-top:24px;border-top:2px solid var(--line)}
.summary,section.panel,.act{background:var(--surface);border:1px solid var(--line);border-radius:8px;box-shadow:var(--shadow)}
.summary{border-top:4px solid var(--accent);padding:17px 22px 19px}
.summaryhead,.sectionhead{display:flex;align-items:baseline;justify-content:space-between;gap:12px;flex-wrap:wrap}
.summaryhead{border-bottom:1px solid var(--line);padding-bottom:11px}
.facts{display:grid;grid-template-columns:1fr 1.65fr 1.1fr 1.05fr;padding-top:15px;gap:14px}
.fact{min-width:0}
.fact+.fact{border-left:1px solid var(--line);padding-left:16px}
.fact strong{display:block;color:var(--ink);font-size:20px;line-height:1.3;margin:5px 0 3px}
.fact strong.unconfirmed{color:var(--warn)}
.badge-unconf{display:inline-block;padding:2px 8px;border-radius:4px;font-size:14px;font-weight:700;letter-spacing:.04em;
  background:var(--warn-bg);color:var(--warn);border:1px solid var(--warn-bd)}
.fact small,td small{display:block}
section.panel{margin-top:20px;overflow:clip}
.sectionhead{padding:14px 20px}
.sectionhead span{font-size:13px;color:var(--mute)}
table{width:100%;border-collapse:collapse;table-layout:fixed}
td,th{padding:8px 16px;text-align:left;vertical-align:top;overflow-wrap:anywhere}
th{background:var(--surface-alt);color:var(--mute);border-block:1px solid var(--line)}
td{border-bottom:1px solid var(--line);font-size:14px}
tbody tr:last-child td{border-bottom:0}
.group{padding:6px 16px;color:var(--accent);background:var(--group-bg)}
.candidate td{background:var(--soft)}
.source,.chip{font-size:12px;border:1px solid var(--line);border-radius:4px;padding:2px 6px;display:inline-block;background:var(--surface);font-weight:600;color:var(--fg)}
.chip{background:var(--soft);color:var(--ink)}
.chip.custom{background:var(--custom-bg);color:var(--custom-fg)}
.chip.warn{background:var(--warn-bg);color:var(--warn);border-color:var(--warn-bd)}
.time,code,.mono{font-family:ui-monospace,Consolas,"Cascadia Mono",monospace;font-size:.9em}
.time{font-variant-numeric:tabular-nums}
.raw{display:block;color:var(--mute);margin-top:3px;font-size:12px;word-break:break-word}
.hostrow,.hostlabels{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.45fr) minmax(0,1.15fr) minmax(0,.8fr);align-items:center;gap:10px}
.hostlabels,.hostrow{padding:9px 20px}
.hostlabels{background:var(--surface-alt);border-block:1px solid var(--line)}
details{border-bottom:1px solid var(--line)}
details:last-child{border:0}
summary{cursor:pointer;list-style:none}
summary::-webkit-details-marker{display:none}
.hostrow b,.option{color:var(--accent);text-decoration:underline;text-underline-offset:3px}
.hostrow b:before,.option:before{content:'\25B8';display:inline-block;margin-right:7px}
details[open]>summary b:before,details[open]>.option:before{content:'\25BE'}
.inside{padding:10px 22px;background:var(--soft);font-size:13px;line-height:1.5}
.inside .why-fix{margin-top:4px;color:var(--warn)}
.notes{padding:18px 2px;color:var(--mute);font-size:13px}
.notes h2{font-size:18px;margin-bottom:8px}
.notes p+p,.notes details{margin-top:6px}
.notes .code-tag{color:var(--ink);font-weight:700}
.notes details{border:0}
.option{display:inline-block;font-weight:600}
.act{margin-top:16px;padding:15px 20px;border-left:4px solid var(--accent)}
.act-head{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:8px}
.act h2{font-size:18px}
.act-opinion{display:inline-block;margin-top:2px;font-size:12px;font-weight:600;color:var(--warn)}
.act-actor{margin:0 0 6px;font-size:13.5px}
.act-checks{margin:10px 0 0;padding-left:18px;font-size:13px}
.act-checks li+li{margin-top:5px}
.cmd-box{display:inline-flex;align-items:center;gap:6px;background:var(--surface-alt);border:1px solid var(--line);border-radius:4px;padding:2px 7px;margin-left:4px;max-width:100%}
button,.btn{background:var(--surface);border:1px solid var(--accent);color:var(--accent);border-radius:4px;padding:4px 11px;cursor:pointer;font:600 12.5px "Segoe UI",Arial,sans-serif}
button:hover,summary:hover{background:var(--soft)}
:focus-visible{outline:2px solid var(--accent);outline-offset:-2px}
.off{color:var(--mute);font-size:13px;border-top:1px solid var(--line);padding-top:11px;margin-top:12px}
.cm-toast{font-size:12px;color:var(--ok);margin-left:8px}
@media(max-width:900px){
  main,.bar{padding-inline:18px}
  .facts{grid-template-columns:1fr 1fr;gap:12px}
  .fact:nth-child(3){border-left:0;padding-left:0}
  .fact strong{font-size:18px}
  td,th{padding:7px 10px;font-size:13px}
  .hostlabels,.hostrow{padding:8px 12px;font-size:13px}
  .scope{font-size:12px}
}
@media(max-width:620px){
  main,.bar{padding-inline:12px}
  .mast{display:block}
  .scope{text-align:left;margin-top:8px}
  .facts{grid-template-columns:1fr}
  .fact+.fact{border-left:0;padding-left:0;border-top:1px solid var(--line);padding-top:10px}
}
@media print{
  body{background:#fff;color:#111}
  .theme-sw,button{display:none!important}
  tr,details,.act{break-inside:avoid}
}
""".strip()

_WEB_JS = r"""
(function(){
  'use strict';
  function setToast(btn, msg){
    var s = btn.nextElementSibling;
    if(!s || !s.classList.contains('cm-toast')){
      s = document.createElement('span');
      s.className = 'cm-toast';
      btn.parentNode.insertBefore(s, btn.nextSibling);
    }
    s.textContent = msg;
    setTimeout(function(){ if(s.textContent === msg) s.textContent = ''; }, 3500);
  }
  function copyText(txt, btn){
    if(navigator.clipboard && navigator.clipboard.writeText){
      navigator.clipboard.writeText(txt).then(function(){ setToast(btn, 'Copied'); }, function(){ setToast(btn, 'Select and copy'); });
    } else {
      setToast(btn, 'Select and copy');
    }
  }
  function shareSummaryText(){
    var lines = ['VMware - Certificate mode history'];
    var blocks = document.querySelectorAll('.vc-block');
    for(var i = 0; i < blocks.length; i++){
      var vc = blocks[i].getAttribute('data-vc') || '';
      var facts = blocks[i].querySelectorAll('.fact');
      var parts = [];
      for(var j = 0; j < facts.length; j++){
        var k = (facts[j].querySelector('.k') || {}).textContent || '';
        var v = (facts[j].querySelector('strong') || {}).textContent || '';
        parts.push(k.trim() + ': ' + v.trim());
      }
      lines.push((vc ? vc + ' — ' : '') + parts.join(' | '));
    }
    return lines.join('\n');
  }
  function makeCardBlob(text){
    return new Promise(function(resolve){
      try{
        var c = document.createElement('canvas');
        c.width = 920; c.height = 220;
        var ctx = c.getContext('2d');
        ctx.fillStyle = '#ffffff'; ctx.fillRect(0, 0, c.width, c.height);
        ctx.fillStyle = '#265b96'; ctx.fillRect(0, 0, c.width, 6);
        ctx.fillStyle = '#173a60'; ctx.font = 'bold 20px Arial, sans-serif';
        var lines = text.split('\n');
        ctx.fillText(lines[0] || 'Certificate mode history', 24, 42);
        ctx.fillStyle = '#1b2c40'; ctx.font = '14px Arial, sans-serif';
        for(var i = 1; i < Math.min(lines.length, 7); i++){
          ctx.fillText(lines[i].slice(0, 118), 24, 48 + i * 24);
        }
        c.toBlob(function(b){ resolve(b); }, 'image/png');
      } catch(e){ resolve(null); }
    });
  }
  document.addEventListener('click', function(ev){
    var btn = ev.target.closest ? ev.target.closest('button') : null;
    if(!btn) return;
    if(btn.hasAttribute('data-copy-cmd')){
      copyText(btn.getAttribute('data-copy-cmd') || '', btn);
    } else if(btn.hasAttribute('data-share-teams')){
      var txt = shareSummaryText();
      if(window.ClipboardItem && navigator.clipboard && navigator.clipboard.write){
        var item = new ClipboardItem({
          'text/plain': new Blob([txt], {type: 'text/plain'}),
          'image/png': makeCardBlob(txt).then(function(b){ return b || new Blob([], {type: 'image/png'}); })
        });
        navigator.clipboard.write([item]).then(function(){
          setToast(btn, 'Copied for Teams');
        }, function(){ copyText(txt, btn); });
      } else {
        copyText(txt, btn);
      }
    }
  });
})();
""".strip()


def _render_vc_act_card(v, vc_id, vc_card):
    if not vc_card:
        return ""
    if vc_card.get("shown"):
        vc_confirmed = v["last_change"]["status"] == "confirmed" and bool(vc_card.get("confirmed"))
        badge = '<span class="badge-unconf">UNCONFIRMED</span>' if not vc_confirmed else (
            '<span class="chip">%d%% confidence</span>' % int(vc_card.get("confidence") or 0)
        )
        actor_html = ""
        if vc_confirmed and vc_card.get("actor"):
            actor_html = '<p class="act-actor"><b>Actor:</b> %s</p>' % _e(vc_card["actor"])
        checks_html = ""
        if vc_card.get("checks"):
            lis = []
            for ch in vc_card["checks"]:
                cmd_part = ""
                if ch.get("cmd"):
                    cmd_part = (
                        '<span class="cmd-box"><code>%s</code>'
                        '<button type="button" data-copy-cmd="%s">Copy</button></span>'
                        % (_e(ch["cmd"]), _e(ch["cmd"]))
                    )
                lis.append("<li>%s%s</li>" % (_e(ch["do"]), cmd_part))
            checks_html = '<ul class="act-checks">%s</ul>' % "".join(lis)
        likely = ("<br><small>Likely cause: %s</small>" % _e(vc_card["likely_cause"])) if vc_card.get("likely_cause") else ""
        model_note = (" · %s" % _e(vc_card["model"])) if vc_card.get("model") else ""
        return (
            '<section class="act" id="act-review-%s" data-vc-act="%s">'
            '<div class="act-head">'
            '<div><h2>ACT review%s</h2><span class="act-opinion">%s</span></div>'
            '<div>%s <button type="button" data-share-teams="1">Share to Teams</button></div></div>'
            '%s<p class="review-text">%s%s</p>%s</section>'
            % (_e(vc_id), _e(v["vcenter"]), model_note, _e(ACT_OPINION_LABEL), badge,
               actor_html, _e(vc_card["verdict"]), likely, checks_html)
        )
    if vc_card.get("asked") and vc_card.get("note"):
        code = vc_card.get("code") or "SA-VMCMODE-06"
        body = vc_card["note"].split(": ", 1)[1] if ": " in vc_card["note"] else vc_card["note"]
        return '<p class="off"><span class="code-tag">%s</span> · %s</p>' % (_e(code), _e(body))
    return ""


def _render_vc_block(v, tz_abbr, vc_card=None):
    vc = v["vcenter"]
    lc = v["last_change"]
    if lc["status"] == "unconfirmed":
        lc_strong = '<strong class="unconfirmed"><span class="badge-unconf">UNCONFIRMED</span></strong>'
    else:
        lc_strong = '<strong>%s</strong>' % _e(lc["label"])

    sub_bits = [_e(lc["sub_line"])]
    if lc.get("sub_meta"):
        sub_bits.append(_e(lc["sub_meta"]))
    lc_small = "<small>%s</small>" % "<br>".join(b for b in sub_bits if b)

    # Timeline rows
    tl_rows = ['<tr><td class="group" colspan="3">Mode-change candidates</td></tr>']
    if v["candidates"]:
        for c in v["candidates"]:
            t_cell = "%s<br>%s" % (_e(c["time_day"]), _e(c["time_clock"])) if c["time_clock"] else _e(c["time_day"])
            src_label = c["source"]
            if c.get("log_name") and c["log_name"] != "vpxd":
                src_label = "%s (%s)" % (c["source"], c["log_name"])
            ev_parts = ["<b>%s</b>" % _e(c["headline"])]
            if c.get("meta"):
                ev_parts.append("<small>%s</small>" % _e(c["meta"]))
            if c.get("raw"):
                ev_parts.append('<code class="raw">%s</code>' % _e(c["raw"]))
            tl_rows.append(
                '<tr class="candidate"><td class="time">%s</td><td><span class="source">%s</span></td><td>%s</td></tr>'
                % (t_cell, _e(src_label), "".join(ev_parts))
            )
    else:
        tl_rows.append(
            '<tr><td colspan="3" class="sub">No mode-change candidates found in the retained window.</td></tr>'
        )

    if v["related"]:
        tl_rows.append('<tr><td class="group" colspan="3">Related activity</td></tr>')
        for r in v["related"]:
            t_cell = "%s<br>%s" % (_e(r["time_day"]), _e(r["time_clock"])) if r["time_clock"] else _e(r["time_day"])
            ev_parts = ["<b>%s</b>" % _e(r["headline"])]
            if r.get("meta"):
                ev_parts.append("<small>%s</small>" % _e(r["meta"]))
            if r.get("raw"):
                ev_parts.append('<code class="raw">%s</code>' % _e(r["raw"]))
            tl_rows.append(
                '<tr><td class="time">%s</td><td><span class="source">%s</span></td><td>%s</td></tr>'
                % (t_cell, _e(r["source"]), "".join(ev_parts))
            )

    # Host certificate rows
    host_rows = []
    for h in v["hosts"]:
        if h["unread"]:
            host_rows.append(
                '<details><summary class="hostrow"><b>%s</b><span>Not checked</span><span>-</span>'
                '<span><span class="chip warn">Not checked</span></span></summary>'
                '<div class="inside"><p><b>Why:</b> %s</p>'
                '<p class="why-fix"><b>Fix:</b> Check host connection state in vCenter (%s) and re-run.</p></div></details>'
                % (_e(h["short_name"]), _e(h["why"]), _e(vc))
            )
        else:
            chip_cls = "chip" if h["is_vmca"] else ("chip warn" if h["ca_type"] == "Self-signed" else "chip custom")
            detail_parts = ["Subject %s" % (h["subject"] or h["name"]), "Issuer %s" % (h["issuer"] or "-")]
            if h.get("expires"):
                detail_parts.append("Expires %s" % h["expires"])
            if h.get("cluster"):
                detail_parts.append("Cluster %s" % h["cluster"])
            if h.get("ipv4"):
                detail_parts.append("IPv4 %s" % h["ipv4"])
            host_rows.append(
                '<details><summary class="hostrow"><b>%s</b><span>%s</span><span class="time">%s</span>'
                '<span><span class="%s">%s</span></span></summary>'
                '<p class="inside">%s</p></details>'
                % (_e(h["short_name"]), _e(h["issuer_short"]), _e(h["not_before_short"]),
                   chip_cls, _e(h["ca_type"]), _e(" · ".join(detail_parts)))
            )
    if not host_rows:
        host_rows.append('<p class="inside">No ESXi hosts reported by %s.</p>' % _e(vc))

    # Collection notes & allow-listed vCenter settings only
    note_html = []
    for n in v["notes"]:
        body = n["line"].split(": ", 1)[1] if ": " in n["line"] else n["line"]
        note_html.append('<p><span class="code-tag">%s</span> · %s</p>' % (_e(n["code"]), _e(body)))
    if v["logs_ok"]:
        note_html.append('<p><code>vpxd</code> logs read via DiagnosticManager (%d lines scanned, %d matched <code>certmgmt</code>).</p>'
                         % (v["logs_read_lines"], v["logs_matched"]))
    note_html.append('<p>API history: %s. Host dates show certificate validity start (not-before).</p>' % _e(v["history_span"]))

    opt_lines = [
        "%s = %s" % (k, val)
        for k, val in sorted(v["certmgmt_options"].items())
        if is_allowed_certmgmt_option(k, val)
    ]
    if not opt_lines:
        opt_lines.append("vpxd.certmgmt.mode = %s (default)" % v["mode"])
    for k, val in sorted(v["retention"].items()):
        opt_lines.append("%s = %s" % (k, val))
    note_html.append(
        '<details><summary class="option">vCenter settings</summary>'
        '<p class="inside"><code>%s</code></p></details>' % "<br>".join(_e(ln) for ln in opt_lines)
    )

    vc_id = re.sub(r"[^a-z0-9]+", "-", vc.lower()).strip("-") or "vc"
    vc_act_html = _render_vc_act_card(v, vc_id, vc_card)
    return (
        '<div class="vc-block" data-vc="%s">'
        '<section class="summary" id="overview-%s">'
        '<div class="summaryhead"><h2>At a glance</h2><span class="mono">%s</span></div>'
        '<div class="facts">'
        '<div class="fact"><div class="k">Current mode</div><strong>%s</strong><small>vpxd.certmgmt.mode%s</small></div>'
        '<div class="fact"><div class="k">Last change seen</div>%s%s</div>'
        '<div class="fact"><div class="k">Host issuers</div><strong>%s</strong><small>%s</small></div>'
        '<div class="fact"><div class="k">Data window</div><strong>%s</strong><small>%s</small></div>'
        '</div></section>'
        '<section class="panel" id="timeline-%s">'
        '<div class="sectionhead"><h2>Change timeline</h2><span>Newest first within each group</span></div>'
        '<table><colgroup><col style="width:19%%"><col style="width:18%%"><col></colgroup>'
        '<thead><tr><th>Time · %s</th><th>Source</th><th>Evidence</th></tr></thead>'
        '<tbody>%s</tbody></table></section>'
        '<section class="panel" id="hosts-%s">'
        '<div class="sectionhead"><h2>Host certificates</h2><span>%s · %s</span></div>'
        '<div class="hostlabels k"><span>Host</span><span>Issuer</span><span>Not before · %s</span><span>CA type</span></div>'
        '%s</section>'
        '<section class="notes" id="notes-%s"><h2>Collection notes</h2>%s</section>'
        '%s'
        '</div>'
    ) % (
        _e(vc), _e(vc_id), _e(vc),
        _e(v["mode"]), " (default)" if v["mode_defaulted"] else "",
        lc_strong, lc_small,
        _e(v["issuer_summary"]), _e(v["host_count_sub"]),
        _e(v["window_label"]), _e(v["window_sub"]),
        _e(vc_id), _e(tz_abbr), "".join(tl_rows),
        _e(vc_id), _e(v["host_count_sub"]), _e(_short_host(vc)), _e(tz_abbr), "".join(host_rows),
        _e(vc_id), "".join(note_html),
        vc_act_html,
    )


def vmware_cert_mode_html(analysis, act_section=None, opts=None):
    """Render the standalone report website HTML with per-vCenter ACT opinion cards."""
    a = analysis or {}
    act = act_section or {}
    act_by_vc = act.get("by_vcenter") or {}
    o = opts or {}
    vcs = a.get("vcenters") or []
    tz_abbr = a.get("tz_abbr", "UTC")
    site_label = str(o.get("site_label") or a.get("site_label") or "VMware report").strip()
    read_at_fmt = a.get("read_at_fmt") or ""

    status_cls = "status warn" if a.get("status") == "warning" else "status"
    status_txt = "Job OK · attention" if a.get("status") == "warning" else "Job OK"

    global_notes_html = ""
    if a.get("global_notes"):
        items = "".join(
            '<p><span class="code-tag">%s</span> · %s</p>' % (
                _e(n["code"]), _e(n["line"].split(": ", 1)[1] if ": " in n["line"] else n["line"]))
            for n in a["global_notes"]
        )
        global_notes_html = '<section class="notes"><h2>Run notes</h2>%s</section>' % items

    vc_blocks = "".join(_render_vc_block(v, tz_abbr, act_by_vc.get(v["vcenter"])) for v in vcs)
    if not vc_blocks:
        vc_blocks = '<section class="summary"><p>No vCenter records available.</p></section>'

    act_off_html = ""
    if not act.get("asked"):
        act_off_html = '<p class="off">ACT review not run (<code>vmware_cert_mode_act: false</code>)</p>'

    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<title>VMware - certificate mode history</title>'
        '<style>%s</style></head><body>'
        '<header class="top"><div class="bar">'
        '<div class="bar-left"><!--site-report-logo--><span><span class="brand">Site automation</span>'
        '<span class="slash">/</span>VMware reports</span><!--site-report-back--></div>'
        '<div class="bar-right"><span>%s</span>'
        '<span class="theme-sw" role="radiogroup" aria-label="Color theme">'
        '<input type="radio" name="cm-theme" id="cm-theme-light"><label for="cm-theme-light">Light</label>'
        '<input type="radio" name="cm-theme" id="cm-theme-dark"><label for="cm-theme-dark">Dark</label>'
        '</span>'
        '<button type="button" data-share-teams="1">Share to Teams</button>'
        '</div></div></header>'
        '<main><div class="mast">'
        '<div><p class="k">VMware · Read-only report</p><h1>Certificate mode history</h1></div>'
        '<p class="scope sub"><span class="%s">%s</span><br>%s</p>'
        '</div><!--site-report-files-->%s%s%s</main>'
        '<script id="site-report-js" data-file="site-certmode.js">%s</script>'
        '</body></html>'
    ) % (
        _WEB_CSS,
        _e(site_label),
        status_cls, status_txt, _e(read_at_fmt),
        global_notes_html,
        vc_blocks,
        act_off_html,
        _WEB_JS,
    )


class FilterModule(object):
    def filters(self):
        return {
            "vmware_cert_mode_vcenter_list": vmware_cert_mode_vcenter_list,
            "vmware_cert_mode_analyze": vmware_cert_mode_analyze,
            "vmware_cert_mode_act_input": vmware_cert_mode_act_input,
            "vmware_cert_mode_act_section": vmware_cert_mode_act_section,
            "vmware_cert_mode_report": vmware_cert_mode_report,
            "vmware_cert_mode_html": vmware_cert_mode_html,
        }
