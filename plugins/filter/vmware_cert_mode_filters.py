# -*- coding: utf-8 -*-
"""VMware - certificate mode history (playbooks/vmware_cert_mode_history.yml):
analyze vpxd.certmgmt.mode options, OptionManager.updateValues tasks, certmgmt events,
vpxd DiagnosticManager logs, and ESXi host certificates; build optional ACT review,
site_email _report doc, and the chosen v1 (+ v2 Unconfirmed + v3 ACT card) web report HTML."""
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

MARK_BEGIN = _act_causes.MARK_BEGIN
MARK_END = _act_causes.MARK_END

CORRELATION_WINDOW_SEC = 120
ADJACENT_LOG_WINDOW_SEC = 15

# Loose matchers for vpxd log lines (no real vpxd sample exists; never guess)
_CERTMGMT_RE = re.compile(r"certmgmt", re.I)
_OPT_UPDATE_RE = re.compile(r"(optionmanager\.updatevalues|updatevalues|update\s+option\s+values)", re.I)
_TRANSITION_PATTERNS = (
    re.compile(r"certmgmt\.mode[^\n]{0,40}?\b(custom|vmca|vcenter|thumbprint)\s*(?:->|→|=>|\bto\b)\s*(custom|vmca|vcenter|thumbprint)\b", re.I),
    re.compile(r"\bfrom\s+(custom|vmca|vcenter|thumbprint)\s+to\s+(custom|vmca|vcenter|thumbprint)\b", re.I),
    re.compile(r"\b(custom|vmca|vcenter|thumbprint)\s*(?:->|→|=>)\s*(custom|vmca|vcenter|thumbprint)\b", re.I),
)
_SET_MODE_RE = re.compile(r"certmgmt\.mode\s*(?:=|:|\bset\s+to\b|\bis\b)\s*['\"]?(custom|vmca|vcenter|thumbprint)['\"]?", re.I)
_USER_PATTERNS = (
    re.compile(r"\b(?:userName|username|user)\s*[=:]\s*['\"]?([A-Za-z0-9_.@-]+(?:\\[A-Za-z0-9_.-]+)?)['\"]?", re.I),
    re.compile(r"\bby\s+(?:user\s+)?['\"]?([A-Za-z0-9_.-]+@[A-Za-z0-9_.-]+|[A-Za-z0-9_.-]+\\[A-Za-z0-9_.-]+)['\"]?", re.I),
)
_USER_STOPWORDS = frozenset({"none", "null", "unknown", "n/a", "mode", "custom", "vmca", "vcenter", "thumbprint", "option", "true", "false"})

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


def coded_line(code, detail):
    """Format a one-line coded note: CODE: what - fix. See docs/VMWARE.md#code."""
    title, fix = CODES.get(code, ("Notice", "Check vCenter settings."))
    what = str(detail or title).strip().rstrip(".")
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


def _extract_transition(text):
    s = str(text or "")
    for rx in _TRANSITION_PATTERNS:
        m = rx.search(s)
        if m:
            a, b = m.group(1).lower(), m.group(2).lower()
            if a != b:
                return "%s -> %s" % (a, b)
    m = _SET_MODE_RE.search(s)
    if m:
        return "mode = %s" % m.group(1).lower()
    return ""


def _extract_user(text):
    s = str(text or "")
    for rx in _USER_PATTERNS:
        m = rx.search(s)
        if m:
            cand = m.group(1).strip(".,;:'\"()[]{}")
            if cand and cand.lower() not in _USER_STOPWORDS and len(cand) >= 2:
                return cand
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


def _analyze_one_vcenter(rec, certs, not_checked, log_row, logs_global_err, certs_global_err, opts, tz_obj, tz_abbr):
    vc = rec.get("vcenter", "")
    notes = []

    def add_note(code, detail):
        notes.append({"code": code, "detail": detail, "line": coded_line(code, detail)})

    # 1. Options
    mode = str(rec.get("mode") or "vmca").strip()
    mode_defaulted = bool(rec.get("mode_defaulted"))
    cert_opts = dict(rec.get("certmgmt_options") or {})
    retention = dict(rec.get("retention") or {})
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
        logs_error = logs_global_err
    elif log_row is None:
        logs_error = "no vpxd log response for %s" % vc
    else:
        sources = list(log_row.get("sources") or [])
        logs_read_lines = sum(int(s.get("read") or 0) for s in sources)
        if log_row.get("error"):
            logs_error = str(log_row["error"])
        elif sources and all(s.get("error") for s in sources) and logs_read_lines == 0:
            logs_error = "; ".join(sorted(set(str(s["error"]) for s in sources if s.get("error"))))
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

    # 4. Parse vpxd log matches
    parsed_logs = []
    for entry in log_entries_raw:
        msg = str(entry.get("message") or "").strip()
        ts = str(entry.get("time") or "").strip()
        is_certmgmt = bool(_CERTMGMT_RE.search(msg))
        is_opt = bool(_OPT_UPDATE_RE.search(msg))
        if not is_certmgmt and not is_opt:
            continue
        trans = _extract_transition(msg)
        user = _extract_user(msg)
        log_name = _short_log_name(entry.get("log_key") or entry.get("source") or "vpxd")
        headline = trans if trans else ("vpxd.certmgmt reference" if is_certmgmt else "Option update requested")
        parsed_logs.append({
            "time": ts,
            "dt": _parse_iso(ts),
            "source": "vpxd log",
            "log_name": log_name,
            "headline": headline,
            "transition": trans,
            "user": user,
            "ip": "",
            "user_agent": "",
            "raw": ("%s %s" % (ts, msg)).strip() if ts else msg,
            "message": msg,
            "is_certmgmt": is_certmgmt,
            "is_option_update": is_opt,
            "attr_source": "vpxd log" if user else "",
        })

    # If a certmgmt log line has no user, check adjacent matched log lines within +/- 15s for a user.
    for item in parsed_logs:
        if item["is_certmgmt"] and not item["user"] and item["dt"] is not None:
            for other in parsed_logs:
                if other is item or not other["user"] or other["dt"] is None:
                    continue
                if abs((item["dt"] - other["dt"]).total_seconds()) <= ADJACENT_LOG_WINDOW_SEC:
                    item["user"] = other["user"]
                    item["attr_source"] = "vpxd log (adjacent line)"
                    break

    # 5. Build API task & event candidates
    api_candidates = []
    for t in tasks:
        ts = str(t.get("time") or "")
        desc = t.get("description_id") or t.get("name") or "OptionManager.updateValues"
        headline = "Update option values" if "updatevalues" in desc.lower() else desc
        api_candidates.append({
            "time": ts,
            "dt": _parse_iso(ts),
            "source": "API task",
            "headline": headline,
            "detail": desc,
            "user": str(t.get("user") or ""),
            "ip": str(t.get("ip") or ""),
            "user_agent": str(t.get("user_agent") or ""),
            "state": str(t.get("state") or ""),
            "is_certmgmt": bool(_CERTMGMT_RE.search("%s %s" % (desc, t.get("error") or ""))),
            "raw": "",
        })
    for ev in events:
        ts = str(ev.get("time") or "")
        msg = str(ev.get("message") or "").strip()
        is_cm = bool(ev.get("matches_certmgmt"))
        headline = _extract_transition(msg) or (msg[:120] if msg else ev.get("type") or "API event")
        api_candidates.append({
            "time": ts,
            "dt": _parse_iso(ts),
            "source": "API event",
            "headline": headline,
            "detail": msg,
            "user": str(ev.get("user") or ""),
            "ip": str(ev.get("ip") or ""),
            "user_agent": str(ev.get("user_agent") or ""),
            "state": "",
            "is_certmgmt": is_cm,
            "raw": "",
        })

    # Correlate vpxd certmgmt log lines with nearest API task/event within +/-120s
    for log_item in parsed_logs:
        if not log_item["is_certmgmt"] or log_item["dt"] is None:
            continue
        best = None
        best_gap = None
        for cand in api_candidates:
            if cand["dt"] is None or not cand["user"]:
                continue
            gap = abs((log_item["dt"] - cand["dt"]).total_seconds())
            if gap <= CORRELATION_WINDOW_SEC:
                if best is None or gap < best_gap:
                    best = cand
                    best_gap = gap
        if best is not None:
            if not log_item["user"]:
                log_item["user"] = best["user"]
                log_item["attr_source"] = "vpxd log · %s attribution" % best["source"]
            elif best["user"].lower() == log_item["user"].lower():
                log_item["attr_source"] = "vpxd log · %s attribution" % best["source"]
            if not log_item["ip"] and best["ip"]:
                log_item["ip"] = best["ip"]
            if not log_item["user_agent"] and best["user_agent"]:
                log_item["user_agent"] = best["user_agent"]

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
            "why": str(nc.get("why") or "certificate could not be read"),
        })

    if certs_global_err:
        add_note("SA-VMCMODE-05", "%s ESXi host certificates could not be read (%s)" % (vc, certs_global_err))
    elif unread_hosts:
        add_note("SA-VMCMODE-05", "%s: %d ESXi host certificate(s) could not be read (%s)" % (
            vc, len(unread_hosts), ", ".join(h["short_name"] for h in unread_hosts[:5])))

    vc_hosts.sort(key=lambda h: (h["not_before"] or "", h["name"]), reverse=True)
    all_hosts = unread_hosts + vc_hosts

    # 7. Attribution state (strict v1 + v2 Unconfirmed rule: never guess without an attributing log line)
    certmgmt_logs = sorted([x for x in parsed_logs if x["is_certmgmt"]], key=lambda x: x["time"] or "", reverse=True)
    certmgmt_events = sorted([x for x in api_candidates if x["source"] == "API event" and x["is_certmgmt"]], key=lambda x: x["time"] or "", reverse=True)
    opt_tasks = sorted([x for x in api_candidates if x["source"] == "API task"], key=lambda x: x["time"] or "", reverse=True)

    if certmgmt_logs:
        top = certmgmt_logs[0]
        if top["user"]:
            last_change = {
                "status": "confirmed",
                "label": _fmt_dt(top["time"], tz_obj, "day_time") or top["time"],
                "time": top["time"],
                "time_full": _fmt_dt(top["time"], tz_obj, "full"),
                "user": top["user"],
                "ip": top["ip"],
                "user_agent": top["user_agent"],
                "transition": top["transition"],
                "source": top["attr_source"] or "vpxd log",
                "sub_line": top["user"],
                "sub_meta": top["attr_source"] or "vpxd log",
                "raw": top["raw"],
            }
        else:
            last_change = {
                "status": "unconfirmed",
                "label": "UNCONFIRMED",
                "time": top["time"],
                "time_full": _fmt_dt(top["time"], tz_obj, "full"),
                "user": "",
                "ip": "",
                "user_agent": "",
                "transition": top["transition"],
                "source": "vpxd log · user not recorded",
                "sub_line": "%s · vpxd log" % (_fmt_dt(top["time"], tz_obj, "day_time") or top["time"]),
                "sub_meta": "No attributing user in log or API tasks",
                "raw": top["raw"],
            }
    elif certmgmt_events:
        top = certmgmt_events[0]
        who = top["user"] or "user not recorded"
        last_change = {
            "status": "unconfirmed",
            "label": "UNCONFIRMED",
            "time": top["time"],
            "time_full": _fmt_dt(top["time"], tz_obj, "full"),
            "user": top["user"],
            "ip": top["ip"],
            "user_agent": top["user_agent"],
            "transition": _extract_transition(top["detail"]),
            "source": "API event · no vpxd log",
            "sub_line": "%s candidate" % (_fmt_dt(top["time"], tz_obj, "day_time") or top["time"]),
            "sub_meta": "%s · API event (no attributing vpxd log line)" % who,
            "raw": "",
        }
    elif opt_tasks:
        top = opt_tasks[0]
        who = top["user"] or "user not recorded"
        last_change = {
            "status": "unconfirmed",
            "label": "UNCONFIRMED",
            "time": top["time"],
            "time_full": _fmt_dt(top["time"], tz_obj, "full"),
            "user": top["user"],
            "ip": top["ip"],
            "user_agent": top["user_agent"],
            "transition": "",
            "source": "API task · no vpxd log",
            "sub_line": "%s candidate" % (_fmt_dt(top["time"], tz_obj, "day_time") or top["time"]),
            "sub_meta": "%s · API task (no attributing vpxd log line)" % who,
            "raw": "",
        }
    else:
        # Check if host certificates alone indicate a mixed/recent shift without any log/API evidence
        win_begin = str(rec.get("window_begin") or "")
        recent_vmca = [h for h in vc_hosts if h["is_vmca"] and h["not_before"] and h["not_before"] >= win_begin]
        mixed_issuers = vmca_count > 0 and custom_count > 0
        if mixed_issuers or (recent_vmca and mode.lower() in ("vmca", "vcenter")):
            ref_host = recent_vmca[0] if recent_vmca else vc_hosts[0]
            last_change = {
                "status": "unconfirmed",
                "label": "UNCONFIRMED",
                "time": ref_host["not_before"],
                "time_full": ref_host["not_before_full"],
                "user": "",
                "ip": "",
                "user_agent": "",
                "transition": "",
                "source": "host cert · no vpxd log",
                "sub_line": "%s · %s cert" % (ref_host["not_before_short"], ref_host["short_name"]),
                "sub_meta": "Host issuers suggest change; no attributing log line",
                "raw": "",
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
                "source": "",
                "sub_line": "No mode change seen",
                "sub_meta": "in last %s" % _fmt_window(rec.get("hours")),
                "raw": "",
            }

    # 8. Build unified timeline: Mode-change candidates first, then Related activity (newest first in each group)
    _SRC_PRIO = {"vpxd log": 0, "API event": 1, "API task": 2}
    cand_rows = []
    for x in parsed_logs:
        d_part, t_part = _fmt_dt(x["time"], tz_obj, "split") or ("-", "")
        cand_rows.append({
            "group": "candidate",
            "time": x["time"],
            "time_day": d_part,
            "time_clock": t_part,
            "time_full": _fmt_dt(x["time"], tz_obj, "full"),
            "source": "vpxd log",
            "log_name": x["log_name"],
            "headline": x["headline"],
            "meta": _client_meta(x["user"], x["ip"], x["user_agent"]),
            "user": x["user"],
            "raw": x["raw"],
            "vcenter": vc,
        })
    for x in api_candidates:
        d_part, t_part = _fmt_dt(x["time"], tz_obj, "split") or ("-", "")
        meta = _client_meta(x["user"], x["ip"], x["user_agent"])
        if x["state"] and x["state"].lower() not in ("success", ""):
            meta = ("%s · state %s" % (meta, x["state"])).strip(" ·")
        cand_rows.append({
            "group": "candidate",
            "time": x["time"],
            "time_day": d_part,
            "time_clock": t_part,
            "time_full": _fmt_dt(x["time"], tz_obj, "full"),
            "source": x["source"],
            "log_name": "",
            "headline": x["headline"],
            "meta": meta or ("user not recorded" if not x["user"] else ""),
            "user": x["user"],
            "raw": x["detail"] if (x["source"] == "API event" and x["detail"] and x["detail"] != x["headline"]) else "",
            "vcenter": vc,
        })
    cand_rows.sort(key=lambda r: (r["time"] or "", -_SRC_PRIO.get(r["source"], 9)), reverse=True)

    related_rows = []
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
            "headline": "Client session opened",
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

    # Record unread vCenters from mode_read.vcenters
    unread_vcs = [s for s in (mr.get("vcenters") or []) if s.get("error")]
    for u in unread_vcs:
        if only_vcs and not _matches_vc(u.get("name"), only_vcs):
            continue
        detail = "vCenter %s could not be read (%s)" % (u.get("name"), u.get("error"))
        global_notes.append({"code": "SA-VMCMODE-05", "detail": detail, "line": coded_line("SA-VMCMODE-05", detail)})

    certs_global_err = str(cr.get("msg") or "") if cr.get("failed") else ""
    logs_global_err = str(lr.get("msg") or "") if lr.get("failed") else ""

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


def vmware_cert_mode_act_input(analysis, opts=None):
    """Build ACT evidence-mode input (runs no command; masks vCenter/host/user names)."""
    o = opts or {}
    vcs = (analysis or {}).get("vcenters") or []
    lines = [
        "VMWARE CERTIFICATE MODE HISTORY EVIDENCE (read-only; window %s, timezone %s)." % (
            _fmt_window((analysis or {}).get("hours")), (analysis or {}).get("tz_abbr", "UTC")),
        "",
    ]
    names = set()
    items = []
    idx = 0
    for v in vcs:
        names.add(v["vcenter"])
        lc = v["last_change"]
        lines.append("VCENTER %s: vpxd.certmgmt.mode=%s (defaulted=%s); hosts: %s (%s); status=%s (%s)" % (
            v["vcenter"], v["mode"], v["mode_defaulted"], v["issuer_summary"], v["host_count_sub"],
            lc["status"], lc["sub_meta"]))
        lines.append("  History span: %s; vpxd logs ok=%s (matched=%d, err=%s)" % (
            v["history_span"], v["logs_ok"], v["logs_matched"], v["logs_error"] or "none"))
        if v["candidates"]:
            lines.append("  MODE-CHANGE CANDIDATES (newest first):")
            for c in v["candidates"][:25]:
                idx += 1
                if c.get("user"):
                    names.add(c["user"])
                lines.append("    #%d | %s | %s | %s | %s | %s" % (
                    idx, c["time_full"] or c["time"], c["source"], c["headline"], c["meta"] or "-", c["raw"] or "-"))
                items.append({"id": "#%d" % idx, "level": "info", "title": c["headline"], "count": 1, "hosts": [v["vcenter"]]})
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
        lines.append("")

    if not items:
        items.append({"id": "#1", "level": "info", "title": "No mode-change candidates in window", "count": 1,
                      "hosts": [v["vcenter"] for v in vcs[:1]]})

    task = [
        "Review this read-only VMware certificate mode history evidence (vpxd.certmgmt.mode).",
        "You cannot run any commands; base every statement strictly on the evidence above.",
        "CRITICAL RULE: If no vpxd log line confirms a certmgmt mode change with an attributing user, you MUST set "
        "confirmed=false and state plainly that attribution is UNCONFIRMED (never guess who made the change).",
        "Give a concise 2-3 sentence summary of what the evidence shows (time, user if confirmed, likely cause, confidence), "
        "plus up to 3 read-only checks an engineer can run next.",
        "",
        "End your answer with exactly one JSON object between %s and %s:" % (MARK_BEGIN, MARK_END),
        MARK_BEGIN,
        '{"verdict": "2-3 sentence plain summary", "likely_cause": "one short line", "confidence": 75, "confirmed": true, '
        '"checks": [{"do": "what to check", "cmd": "optional read-only command"}]}',
        MARK_END,
        "Plain text inside JSON strings (no markdown).",
    ]
    if o.get("extra"):
        task += ["", str(o["extra"])]

    mask_names = sorted(n for n in names if n and not re.match(r"^[\d.:]+$", n) and not re.search(r"\s", n))
    return {
        "items": items,
        "evidence": "\n".join(lines),
        "task": "\n".join(task),
        "names": mask_names,
        "count": len(items),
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
    # Fallback: last JSON object in text
    m = re.search(r"\{[^{}]*\"verdict\"[^{}]*\}", raw, re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except ValueError:
            pass
    return None


def vmware_cert_mode_act_section(analysis, parsed, opts=None):
    """Turn ACT's evidence-mode response into the review card data (never guesses if unconfirmed)."""
    o = opts or {}
    if not o.get("asked"):
        return {"asked": False, "shown": False, "code": "", "note": "", "verdict": "", "likely_cause": "",
                "confidence": 0, "confirmed": False, "checks": [], "model": ""}
    if not o.get("ran"):
        why = str(o.get("reason") or "ACT did not run").strip()
        return {"asked": True, "shown": False, "code": "SA-VMCMODE-06", "note": coded_line("SA-VMCMODE-06", why),
                "verdict": "", "likely_cause": "", "confidence": 0, "confirmed": False, "checks": [], "model": ""}

    obj = _extract_act_json(parsed)
    if not obj or not str(obj.get("verdict") or "").strip():
        why = str((parsed or {}).get("error") or "ACT response did not contain a readable JSON review")
        return {"asked": True, "shown": False, "code": "SA-VMCMODE-06", "note": coded_line("SA-VMCMODE-06", why),
                "verdict": "", "likely_cause": "", "confidence": 0, "confirmed": False, "checks": [], "model": ""}

    # Enforce hard safety: ACT may never override an unconfirmed analysis into confirmed.
    any_confirmed = bool((analysis or {}).get("any_confirmed"))
    confirmed = bool(obj.get("confirmed")) and any_confirmed
    try:
        conf = max(0, min(100, int(obj.get("confidence", 0))))
    except (TypeError, ValueError):
        conf = 0
    checks = []
    for ch in (obj.get("checks") or [])[:4]:
        if isinstance(ch, dict) and str(ch.get("do") or "").strip():
            checks.append({"do": str(ch["do"]).strip()[:200], "cmd": str(ch.get("cmd") or "").strip()[:300]})
    return {
        "asked": True,
        "shown": True,
        "code": "",
        "note": "",
        "verdict": str(obj.get("verdict") or "").strip()[:600],
        "likely_cause": str(obj.get("likely_cause") or "").strip()[:200],
        "confidence": conf,
        "confirmed": confirmed,
        "checks": checks,
        "model": str(o.get("model") or "").strip(),
    }


def vmware_cert_mode_report(analysis, act_section=None, opts=None):
    """Build standard site_email _report dict (email, plain text, .xlsx, JSON, report_web_copy fallback)."""
    a = analysis or {}
    act = act_section or {}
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
            tl_rs.append("warning" if v["last_change"]["status"] == "unconfirmed" else "info")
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

    # Collection notes (coded SA-VMCMODE-nn lines + history coverage + options)
    note_lines = [n["line"] for n in (a.get("global_notes") or [])]
    for v in vcs:
        for n in v["notes"]:
            note_lines.append(n["line"])
        note_lines.append("%s: API history %s." % (v["vcenter"], v["history_span"]))
        opt_pairs = ["%s=%s" % (k, val) for k, val in sorted(v["certmgmt_options"].items())]
        if opt_pairs:
            note_lines.append("%s options: %s" % (v["vcenter"], ", ".join(opt_pairs)))
    if act.get("note"):
        note_lines.append(act["note"])
    if note_lines:
        if len(note_lines) <= 5:
            sections.append({"title": "Collection notes", "lines": note_lines})
        else:
            sections.append({"title": "Collection notes", "columns": ["Note"], "rows": [[ln] for ln in note_lines]})

    # Optional ACT review card
    if act.get("shown"):
        act_lines = [
            "Review (%d%% confidence%s): %s" % (
                act["confidence"], ", UNCONFIRMED" if not act["confirmed"] else "", act["verdict"]),
        ]
        if act.get("likely_cause"):
            act_lines.append("Likely cause: %s" % act["likely_cause"])
        for ch in act.get("checks") or []:
            act_lines.append("Check: %s%s" % (ch["do"], (" — " + ch["cmd"]) if ch.get("cmd") else ""))
        sections.append({"title": "ACT review", "status": "info", "lines": act_lines})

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


def _render_vc_block(v, tz_abbr):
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
            tl_rows.append(
                '<tr><td class="time">%s</td><td><span class="source">%s</span></td><td>%s</td></tr>'
                % (t_cell, _e(r["source"]), "".join(ev_parts))
            )

    # Host certificate rows (one row per host, details inside the row)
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

    # Collection notes & vCenter settings
    note_html = []
    for n in v["notes"]:
        body = n["line"].split(": ", 1)[1] if ": " in n["line"] else n["line"]
        note_html.append('<p><span class="code-tag">%s</span> · %s</p>' % (_e(n["code"]), _e(body)))
    if v["logs_ok"]:
        note_html.append('<p><code>vpxd</code> logs read via DiagnosticManager (%d lines scanned, %d matched <code>certmgmt</code>).</p>'
                         % (v["logs_read_lines"], v["logs_matched"]))
    note_html.append('<p>API history: %s. Host dates show certificate validity start (not-before).</p>' % _e(v["history_span"]))

    opt_lines = []
    for k, val in sorted(v["certmgmt_options"].items()):
        opt_lines.append("%s = %s" % (k, val))
    if not opt_lines:
        opt_lines.append("vpxd.certmgmt.mode = %s (default)" % v["mode"])
    for k, val in sorted(v["retention"].items()):
        opt_lines.append("%s = %s" % (k, val))
    note_html.append(
        '<details><summary class="option">vCenter settings</summary>'
        '<p class="inside"><code>%s</code></p></details>' % "<br>".join(_e(ln) for ln in opt_lines)
    )

    vc_id = re.sub(r"[^a-z0-9]+", "-", vc.lower()).strip("-") or "vc"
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
    )


def vmware_cert_mode_html(analysis, act_section=None, opts=None):
    """Render the standalone report website HTML (chosen v1 look + v2 Unconfirmed + v3 ACT card)."""
    a = analysis or {}
    act = act_section or {}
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

    vc_blocks = "".join(_render_vc_block(v, tz_abbr) for v in vcs)
    if not vc_blocks:
        vc_blocks = '<section class="summary"><p>No vCenter records available.</p></section>'

    # ACT review card at the end (v3)
    if act.get("shown"):
        badge = '<span class="badge-unconf">UNCONFIRMED</span>' if not act.get("confirmed") else (
            '<span class="chip">%d%% confidence</span>' % int(act.get("confidence") or 0)
        )
        checks_html = ""
        if act.get("checks"):
            lis = []
            for ch in act["checks"]:
                cmd_part = ""
                if ch.get("cmd"):
                    cmd_part = (
                        '<span class="cmd-box"><code>%s</code>'
                        '<button type="button" data-copy-cmd="%s">Copy</button></span>'
                        % (_e(ch["cmd"]), _e(ch["cmd"]))
                    )
                lis.append("<li>%s%s</li>" % (_e(ch["do"]), cmd_part))
            checks_html = '<ul class="act-checks">%s</ul>' % "".join(lis)
        likely = ("<br><small>Likely cause: %s</small>" % _e(act["likely_cause"])) if act.get("likely_cause") else ""
        model_note = (" · %s" % _e(act["model"])) if act.get("model") else ""
        act_html = (
            '<section class="act" id="act-review">'
            '<div class="act-head"><h2>ACT review%s</h2>'
            '<div>%s <button type="button" data-share-teams="1">Share to Teams</button></div></div>'
            '<p id="review-text">%s%s</p>%s</section>'
            % (model_note, badge, _e(act["verdict"]), likely, checks_html)
        )
    elif act.get("asked") and act.get("note"):
        code = act.get("code") or "SA-VMCMODE-06"
        body = act["note"].split(": ", 1)[1] if ": " in act["note"] else act["note"]
        act_html = (
            '<p class="off"><span class="code-tag">%s</span> · %s</p>'
            % (_e(code), _e(body))
        )
    else:
        act_html = '<p class="off">ACT review not run (<code>vmware_cert_mode_act: false</code>)</p>'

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
        act_html,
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
