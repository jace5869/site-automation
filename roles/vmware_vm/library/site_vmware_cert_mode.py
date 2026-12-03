#!/usr/bin/python
# -*- coding: utf-8 -*-
"""Read vCenter's vpxd.certmgmt.mode & threshold options, OptionManager.updateValues task history,
and certmgmt-related event history (read-only). pyVmomi only."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

DOCUMENTATION = r'''
module: site_vmware_cert_mode
short_description: Read vCenter certificate mode options, tasks, and events (read-only)
description:
  - Reads each vCenter's C(vpxd.certmgmt.mode) and allow-listed C(vpxd.certmgmt.certs.*) numeric/text
    threshold options via OptionManager, plus C(event.maxAge) and C(task.maxAge) retention settings.
  - Reads paged task history (TaskManager) for C(OptionManager.updateValues) and certmgmt tasks,
    and paged event history (EventManager) for events mentioning C(certmgmt) or option updates,
    returning only time, user, IP, agent, redacted description, and C(vpxd.certmgmt.mode) option key/new value.
  - Reports how far back retained history goes (oldest event/task read). Never fails because
    history or options are unreadable; fails with C(SA-VMCMODE-01) only when no vCenter is reachable.
  - Read-only: changes nothing on vCenter or ESXi hosts.
options:
  vcenters: {description: More vCenters besides the credential's (same account; name or name:port)., type: list, elements: str, default: []}
  validate_certs: {description: Check vCenter's certificate., type: bool, default: true}
  hours: {description: Lookback window in hours (default 720 = 30 days)., type: float, default: 720}
  max_events: {description: Maximum API events scanned per vCenter., type: int, default: 10000}
  max_tasks: {description: Maximum API tasks scanned per vCenter., type: int, default: 5000}
  page_size: {description: Collector page size., type: int, default: 500}
  now: {description: Current epoch timestamp in seconds (tests only)., type: float}
author: site automation
'''

RETURN = r'''
records:
  description: One record per reachable vCenter with allow-listed options, minimal tasks/events, and history span.
  type: list
  returned: success
vcenters:
  description: Each vCenter asked and whether it was read.
  type: list
  returned: success
read_at:
  description: UTC ISO timestamp of the read.
  type: str
  returned: success
'''

import datetime
import importlib.util
import os
import re
import time

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.site_vcenters import each_vcenter

try:
    from ansible.module_utils.site_redact import redact as _redact
except ImportError:
    _sr_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "plugins", "module_utils", "site_redact.py"))
    _sr_spec = importlib.util.spec_from_file_location("site_redact_for_vm_cert_mode", _sr_path)
    _sr_mod = importlib.util.module_from_spec(_sr_spec)
    _sr_spec.loader.exec_module(_sr_mod)
    _redact = _sr_mod.redact

try:
    from pyVmomi import vim, vmodl
    HAS_PYVMOMI = True
except ImportError:
    HAS_PYVMOMI = False

MODE_KEY = "vpxd.certmgmt.mode"
RETENTION_KEYS = ("event.maxAge", "event.maxAgeEnabled", "task.maxAge", "task.maxAgeEnabled")
_CERTMGMT_RE = re.compile(r"certmgmt", re.I)
_CERTMGMT_MODE_RE = re.compile(r"\b(?:vpxd\.)?certmgmt\.mode\b", re.I)
_OPT_UPDATE_RE = re.compile(r"(optionmanager\.updatevalues|updatevalues|update\s+option\s+values|advanced\s+option)", re.I)
_MODE_VAL_IN_TEXT_RE = re.compile(
    r"(?:vpxd\.)?certmgmt\.mode[^\n]{0,30}?(?:->|→|=>|=|:|\bto\b)\s*['\"]?(custom|vmca|vcenter|thumbprint)['\"]?",
    re.I,
)
_SESSION_TYPES = ("UserLoginSessionEvent", "SessionEvent")
_SESSION_LOOKBACK_SEC = 86400
_SESSION_LOOKAHEAD_SEC = 300
_NEARBY_SESSION_SEC = 900
_MAX_FALLBACK_SESSIONS = 50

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
_SAFE_MODE_VAL_RE = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")
_SAFE_RETENTION_VAL_RE = re.compile(r"^(?:-?\d+|true|false)$", re.I)
_ARG_KEY_NAMES = frozenset({"key", "name", "option", "optionname", "optionkey", "setting", "changedkey"})
_ARG_VAL_NAMES = frozenset({"value", "newvalue", "new_value", "val", "changedvalue"})


def _iso(t):
    if t is None:
        return ""
    if isinstance(t, str):
        return t
    if t.tzinfo is None:
        t = t.replace(tzinfo=datetime.timezone.utc)
    return t.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(s):
    if not s:
        return None
    try:
        return datetime.datetime.strptime(str(s), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return None


def _why(exc):
    if HAS_PYVMOMI and isinstance(exc, vim.fault.NoPermission):
        pid = getattr(exc, "privilegeId", "") or ""
        return "permission denied%s" % ((" (%s)" % pid) if pid else "")
    if HAS_PYVMOMI and isinstance(exc, vmodl.fault.MethodNotFound):
        return "not supported by this vCenter API"
    msg = getattr(exc, "msg", None) or str(exc)
    return " ".join(_redact(str(msg)).split())[:300]


def _val_str(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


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


def _safe_mode_value(val):
    s = str(val if val is not None else "").strip()
    if not s or not _SAFE_MODE_VAL_RE.fullmatch(s) or _redact(s) != s:
        return ""
    return s


def _valid_chain_id(cid):
    """Return a positive chain ID, or None for 0 / empty / invalid (never links)."""
    if cid is None or isinstance(cid, bool):
        return None
    if isinstance(cid, int):
        return cid if cid > 0 else None
    s = str(cid).strip()
    if not s or s == "0":
        return None
    try:
        n = int(s)
        return n if n > 0 else None
    except ValueError:
        return s


def _iter_kv_pairs(raw_args):
    """Yield (key, value) pairs from pyVmomi KeyAnyValue / OptionValue lists or dicts."""
    if not raw_args:
        return
    if isinstance(raw_args, dict):
        for k, v in raw_args.items():
            yield str(k or ""), _val_str(v)
        return
    for a in raw_args:
        if isinstance(a, dict):
            yield str(a.get("key", "") or ""), _val_str(a.get("value", ""))
        else:
            yield str(getattr(a, "key", "") or ""), _val_str(getattr(a, "value", ""))


def _extract_mode_option(obj, raw_text=""):
    """Extract (option_key, new_value) ONLY for vpxd.certmgmt.mode from obj's own arguments/entity/text."""
    option_key = ""
    new_value = ""

    arg_lists = []
    if getattr(obj, "arguments", None):
        arg_lists.append(getattr(obj, "arguments"))
    desc_obj = getattr(obj, "description", None)
    if desc_obj is not None and getattr(desc_obj, "arg", None):
        arg_lists.append(getattr(desc_obj, "arg"))

    for arg_list in arg_lists:
        pairs = list(_iter_kv_pairs(arg_list))
        named_mode = False
        pending_val = ""
        for k, v in pairs:
            kl = k.strip().lower()
            vs = v.strip()
            if kl == MODE_KEY:
                option_key = MODE_KEY
                sv = _safe_mode_value(vs)
                if sv:
                    new_value = sv
            elif kl in _ARG_KEY_NAMES and vs.lower() == MODE_KEY:
                named_mode = True
                option_key = MODE_KEY
            elif kl in _ARG_VAL_NAMES and vs:
                if _CERTMGMT_MODE_RE.search(vs):
                    option_key = MODE_KEY
                    m = _MODE_VAL_IN_TEXT_RE.search(vs)
                    if m:
                        new_value = m.group(1).lower()
                elif not pending_val:
                    pending_val = vs
            elif _CERTMGMT_MODE_RE.search(vs):
                option_key = MODE_KEY
                m = _MODE_VAL_IN_TEXT_RE.search(vs)
                if m and not new_value:
                    new_value = m.group(1).lower()
        if named_mode and not new_value and pending_val:
            new_value = _safe_mode_value(pending_val)

    # Check entity name on the record itself.
    entity_candidates = [
        getattr(obj, "entityName", "") or "",
        getattr(getattr(obj, "entity", None), "name", "") or "",
        getattr(getattr(obj, "info", None), "entityName", "") or "",
    ]
    for ent in entity_candidates:
        if _CERTMGMT_MODE_RE.search(str(ent)):
            option_key = MODE_KEY
            m = _MODE_VAL_IN_TEXT_RE.search(str(ent))
            if m and not new_value:
                new_value = m.group(1).lower()

    # Check own description/message text for vpxd.certmgmt.mode.
    if raw_text and _CERTMGMT_MODE_RE.search(raw_text):
        option_key = MODE_KEY
        if not new_value:
            m = _MODE_VAL_IN_TEXT_RE.search(raw_text)
            if m:
                new_value = m.group(1).lower()

    return option_key, (new_value if option_key == MODE_KEY else "")


def read_options(content):
    """Read allow-listed vpxd.certmgmt.mode / vpxd.certmgmt.certs.* threshold options and retention."""
    out = {
        "mode": "",
        "mode_defaulted": False,
        "certmgmt_options": {},
        "retention": {},
        "error": "",
    }
    setting = getattr(content, "setting", None)
    if setting is None:
        out["mode"] = "vmca"
        out["mode_defaulted"] = True
        out["error"] = "OptionManager not available on this vCenter"
        return out

    found = {}
    err = ""
    try:
        items = getattr(setting, "setting", None) or []
        for opt in items:
            k = str(getattr(opt, "key", "") or "")
            v = _val_str(getattr(opt, "value", ""))
            if is_allowed_certmgmt_option(k, v):
                found[k] = v
            elif k in RETENTION_KEYS and _SAFE_RETENTION_VAL_RE.fullmatch(v.strip()):
                found[k] = v.strip()
    except Exception as exc:                    # noqa: BLE001
        err = _why(exc)

    if hasattr(setting, "QueryView"):
        for qname in ("vpxd.certmgmt", MODE_KEY) + RETENTION_KEYS:
            if qname in found or (qname == "vpxd.certmgmt" and any(k.lower().startswith("vpxd.certmgmt.") for k in found)):
                continue
            try:
                res = setting.QueryView(name=qname) or []
                for opt in res:
                    k = str(getattr(opt, "key", "") or "")
                    v = _val_str(getattr(opt, "value", ""))
                    if is_allowed_certmgmt_option(k, v):
                        found[k] = v
                    elif k in RETENTION_KEYS and _SAFE_RETENTION_VAL_RE.fullmatch(v.strip()):
                        found[k] = v.strip()
            except Exception as exc:            # noqa: BLE001
                if HAS_PYVMOMI and isinstance(exc, vim.fault.InvalidName):
                    continue
                if not err and qname == MODE_KEY:
                    err = _why(exc)

    cert_opts = dict(sorted((k, v) for k, v in found.items() if is_allowed_certmgmt_option(k, v)))
    retention = dict((k, found[k]) for k in RETENTION_KEYS if k in found)
    mode = ""
    for k, v in cert_opts.items():
        if k.lower() == MODE_KEY:
            mode = v.strip()
            break
    if not mode:
        out["mode"] = "vmca"
        out["mode_defaulted"] = True
        if err:
            out["error"] = err
    else:
        out["mode"] = mode
        out["mode_defaulted"] = False
    out["certmgmt_options"] = cert_opts
    out["retention"] = retention
    return out


def _clean_task(rec):
    return {
        "time": rec["time"],
        "user": rec["user"],
        "ip": rec["ip"],
        "user_agent": rec["user_agent"],
        "description": rec["description"],
        "state": rec["state"],
        "option_key": rec["option_key"],
        "new_value": rec["new_value"],
    }


def _clean_event(rec):
    return {
        "time": rec["time"],
        "user": rec["user"],
        "ip": rec["ip"],
        "user_agent": rec["user_agent"],
        "description": rec["description"],
        "option_key": rec["option_key"],
        "new_value": rec["new_value"],
    }


def _clean_session(rec):
    return {
        "time": rec["time"],
        "user": rec["user"],
        "ip": rec["ip"],
        "user_agent": rec["user_agent"],
    }


def task_record(task):
    """Convert one vim.TaskInfo into a minimal safe dict (no raw arguments)."""
    reason = getattr(task, "reason", None)
    user = str(getattr(reason, "userName", "") or "").strip() if reason is not None else ""
    t_when = getattr(task, "startTime", None) or getattr(task, "queueTime", None) or getattr(task, "completeTime", None)
    desc_id = str(getattr(task, "descriptionId", "") or "").strip()
    name = str(getattr(task, "name", "") or "").strip()
    desc_obj = getattr(task, "description", None)
    desc_msg = str(getattr(desc_obj, "message", "") or "").strip() if desc_obj is not None else ""
    raw_desc = desc_id or name or desc_msg
    if desc_msg and desc_msg.lower() not in raw_desc.lower():
        raw_desc = ("%s: %s" % (raw_desc, desc_msg)).strip(": ")
    option_key, new_value = _extract_mode_option(task, raw_desc)
    safe_desc = " ".join(_redact(raw_desc).split())[:300]
    return {
        "_key": str(getattr(task, "key", "") or ""),
        "_chain_id": _valid_chain_id(getattr(task, "eventChainId", None)),
        "time": _iso(t_when),
        "user": user,
        "ip": "",
        "user_agent": "",
        "description": safe_desc,
        "state": str(getattr(task, "state", "") or "").strip(),
        "option_key": option_key,
        "new_value": new_value,
    }


def _task_matches(rec):
    blob = "%s %s" % (rec.get("description", ""), rec.get("option_key", ""))
    return bool(_OPT_UPDATE_RE.search(blob) or _CERTMGMT_RE.search(blob))


def _read_tasks_raw(content, begin, end, max_tasks=5000, page_size=500, max_pages=None):
    """Read paged task history from TaskManager; never stops on duplicate pages."""
    res = {"tasks": [], "scanned": 0, "capped": False, "oldest_time": "", "error": ""}
    tm = getattr(content, "taskManager", None)
    if tm is None or not hasattr(tm, "CreateCollectorForTasks"):
        res["error"] = "TaskManager collector not available"
        return res
    begin_iso, end_iso = _iso(begin), _iso(end)
    try:
        if HAS_PYVMOMI:
            spec = vim.TaskFilterSpec(time=vim.TaskFilterSpec.ByTime(timeType="startedTime", beginTime=begin, endTime=end))
        else:
            spec = {"beginTime": begin, "endTime": end}
        col = tm.CreateCollectorForTasks(spec)
    except Exception as exc:                    # noqa: BLE001
        res["error"] = _why(exc)
        return res

    psize = max(1, int(page_size))
    page_limit = max(1, int(max_pages)) if max_pages is not None else max(50, (max_tasks // psize) * 4 + 20)
    seen = set()
    kept = []
    oldest = ""
    pages_read = 0
    try:
        if hasattr(col, "SetCollectorPageSize"):
            col.SetCollectorPageSize(psize)
        batch = list(getattr(col, "latestPage", None) or [])
        if not batch and hasattr(col, "ReadPreviousTasks"):
            batch = list(col.ReadPreviousTasks(psize) or [])
        while batch:
            pages_read += 1
            for t in batch:
                rec = task_record(t)
                k = rec["_key"] or ("%s:%s:%s" % (rec["time"], rec["description"], rec["user"]))
                if k in seen:
                    continue
                seen.add(k)
                res["scanned"] += 1
                ts = rec["time"]
                if ts and (not oldest or ts < oldest):
                    oldest = ts
                if ts and ((begin_iso and ts < begin_iso) or (end_iso and ts > end_iso)):
                    continue
                if _task_matches(rec):
                    kept.append(rec)
                if res["scanned"] >= max_tasks:
                    res["capped"] = True
                    break
            if res["capped"]:
                break
            if pages_read >= page_limit:
                res["capped"] = True
                break
            nxt = list(col.ReadPreviousTasks(psize) or []) if hasattr(col, "ReadPreviousTasks") else []
            if not nxt:
                break
            batch = nxt
    except Exception as exc:                    # noqa: BLE001
        res["error"] = _why(exc)
    finally:
        try:
            col.DestroyCollector()
        except Exception:                       # noqa: BLE001
            pass

    kept.sort(key=lambda x: (x["time"], x["_key"]), reverse=True)
    res["tasks"] = kept
    res["oldest_time"] = oldest
    return res


def read_tasks(content, begin, end, max_tasks=5000, page_size=500, max_pages=None):
    """Read paged task history from TaskManager (stripped to minimal safe fields)."""
    res = _read_tasks_raw(content, begin, end, max_tasks=max_tasks, page_size=page_size, max_pages=max_pages)
    res["tasks"] = [_clean_task(t) for t in res["tasks"]]
    return res


def event_record(ev):
    """Convert one vim.event.Event into a minimal safe dict (no raw arguments)."""
    etype = str(getattr(ev, "eventTypeId", "") or type(ev).__name__.split(".")[-1]).strip()
    raw_msg = " ".join(str(getattr(ev, "fullFormattedMessage", "") or getattr(ev, "message", "") or "").split())
    info = getattr(ev, "info", None)
    info_desc = str(getattr(info, "descriptionId", "") or "").strip() if info is not None else ""
    info_name = str(getattr(info, "name", "") or "").strip() if info is not None else ""

    option_key, new_value = _extract_mode_option(ev, raw_msg)
    redacted_msg = " ".join(_redact(raw_msg).split())[:400]
    if info_desc and info_desc.lower() not in redacted_msg.lower():
        desc = ("%s: %s" % (info_desc, redacted_msg)).strip(": ") if redacted_msg else info_desc
    else:
        desc = redacted_msg or info_desc or info_name or etype
    desc = desc[:400]

    blob = " ".join(p for p in (etype, info_desc, info_name, desc, option_key) if p)
    return {
        "_key": int(getattr(ev, "key", 0) or 0),
        "_chain_id": _valid_chain_id(getattr(ev, "chainId", None)),
        "time": _iso(getattr(ev, "createdTime", None)),
        "user": str(getattr(ev, "userName", "") or "").strip(),
        "ip": str(getattr(ev, "ipAddress", "") or "").strip(),
        "user_agent": str(getattr(ev, "userAgent", "") or "").strip(),
        "description": desc,
        "option_key": option_key,
        "new_value": new_value,
        "_matches_certmgmt": bool(_CERTMGMT_RE.search(blob) or option_key == MODE_KEY),
        "_matches_option_update": bool(_OPT_UPDATE_RE.search(blob)),
        "_is_session": etype in _SESSION_TYPES or etype.endswith("LoginSessionEvent"),
    }


def _enrich_sessions(tasks, events, sessions):
    """Attach client IP and user agent for the SAME user only; never borrow user across records.
    chainId 0 / empty never links."""
    sessions_by_user = {}
    all_sessions = []
    for s in sessions:
        dt = _parse_iso(s.get("time"))
        u = (s.get("user") or "").strip().lower()
        if dt is not None:
            all_sessions.append((dt, s))
            if u:
                sessions_by_user.setdefault(u, []).append((dt, s))
    for u in sessions_by_user:
        sessions_by_user[u].sort(key=lambda pair: pair[0])

    # Positive chain IDs only, and only for same-user IP/user_agent enrichment (NEVER user borrowing).
    by_chain = {}
    for ev in events:
        cid = _valid_chain_id(ev.get("_chain_id"))
        if cid is not None and ev.get("user") and (ev.get("ip") or ev.get("user_agent")):
            by_chain.setdefault(cid, []).append(ev)

    kept_sessions = {}

    def find_session(user, ts_str):
        u = (user or "").strip().lower()
        dt = _parse_iso(ts_str)
        if not u or dt is None or u not in sessions_by_user:
            return None
        best = None
        best_gap = None
        for sdt, srec in sessions_by_user[u]:
            gap = (dt - sdt).total_seconds()
            if -_SESSION_LOOKAHEAD_SEC <= gap <= _SESSION_LOOKBACK_SEC:
                score = abs(gap) if gap < 0 else gap
                if best is None or score < best_gap:
                    best = srec
                    best_gap = score
        return best

    tracked_items = list(tasks) + [e for e in events if e.get("_matches_certmgmt") or e.get("_matches_option_update")]
    tracked_dts = []
    for item in tracked_items:
        item_dt = _parse_iso(item.get("time"))
        if item_dt is not None:
            tracked_dts.append(item_dt)
        u_own = (item.get("user") or "").strip()
        if not u_own:
            # Never borrow a user from another record (neither via chainId nor via sessions).
            continue
        cid = _valid_chain_id(item.get("_chain_id"))
        if cid is not None and cid in by_chain:
            for cev in by_chain[cid]:
                if (cev.get("user") or "").strip().lower() != u_own.lower():
                    continue
                if not item.get("ip") and cev.get("ip"):
                    item["ip"] = cev["ip"]
                if not item.get("user_agent") and cev.get("user_agent"):
                    item["user_agent"] = cev["user_agent"]
        sess = find_session(u_own, item.get("time"))
        if sess is not None:
            if not item.get("ip") and sess.get("ip"):
                item["ip"] = sess["ip"]
            if not item.get("user_agent") and sess.get("user_agent"):
                item["user_agent"] = sess["user_agent"]
            kept_sessions[sess["_key"]] = sess

    # Also keep sessions active within +-15 min of any kept task/event for "active around then" context.
    if tracked_dts:
        for sdt, srec in all_sessions:
            if any(abs((sdt - tdt).total_seconds()) <= _NEARBY_SESSION_SEC for tdt in tracked_dts):
                kept_sessions[srec["_key"]] = srec
    elif all_sessions:
        # No kept tasks/events: keep recent sessions so a log-only unconfirmed change still has +-15 min activity.
        for _, srec in sorted(all_sessions, key=lambda pair: (pair[0], pair[1]["_key"]), reverse=True)[:_MAX_FALLBACK_SESSIONS]:
            kept_sessions[srec["_key"]] = srec

    return sorted(kept_sessions.values(), key=lambda x: (x["time"], x["_key"]), reverse=True)


def _read_events_raw(content, begin, end, tasks=(), max_events=10000, page_size=500, max_pages=None):
    """Read paged event history from EventManager; never stops on duplicate pages."""
    res = {"events": [], "sessions": [], "scanned": 0, "capped": False, "oldest_time": "", "error": ""}
    em = getattr(content, "eventManager", None)
    if em is None or not hasattr(em, "CreateCollectorForEvents"):
        res["error"] = "EventManager collector not available"
        return res
    begin_iso, end_iso = _iso(begin), _iso(end)
    try:
        if HAS_PYVMOMI:
            spec = vim.event.EventFilterSpec(time=vim.event.EventFilterSpec.ByTime(beginTime=begin, endTime=end))
        else:
            spec = {"beginTime": begin, "endTime": end}
        col = em.CreateCollectorForEvents(spec)
    except Exception as exc:                    # noqa: BLE001
        res["error"] = _why(exc)
        return res

    psize = max(1, int(page_size))
    page_limit = max(1, int(max_pages)) if max_pages is not None else max(50, (max_events // psize) * 4 + 20)
    seen = set()
    kept = []
    sessions = []
    oldest = ""
    pages_read = 0
    try:
        if hasattr(col, "SetCollectorPageSize"):
            col.SetCollectorPageSize(psize)
        batch = list(getattr(col, "latestPage", None) or [])
        if not batch and hasattr(col, "ReadPreviousEvents"):
            batch = list(col.ReadPreviousEvents(psize) or [])
        while batch:
            pages_read += 1
            for ev in batch:
                rec = event_record(ev)
                k = rec["_key"] or ("%s:%s:%s" % (rec["time"], rec["user"], rec["description"][:40]))
                if k in seen:
                    continue
                seen.add(k)
                res["scanned"] += 1
                ts = rec["time"]
                if ts and (not oldest or ts < oldest):
                    oldest = ts
                if ts and ((begin_iso and ts < begin_iso) or (end_iso and ts > end_iso)):
                    continue
                if rec["_matches_certmgmt"] or rec["_matches_option_update"]:
                    kept.append(rec)
                elif rec["_is_session"]:
                    sessions.append(rec)
                if res["scanned"] >= max_events:
                    res["capped"] = True
                    break
            if res["capped"]:
                break
            if pages_read >= page_limit:
                res["capped"] = True
                break
            nxt = list(col.ReadPreviousEvents(psize) or []) if hasattr(col, "ReadPreviousEvents") else []
            if not nxt:
                break
            batch = nxt

        if res["capped"] and hasattr(col, "ResetCollector") and hasattr(col, "ReadNextEvents"):
            try:
                col.ResetCollector()
                head = list(col.ReadNextEvents(1) or [])
                if head:
                    ht = _iso(getattr(head[0], "createdTime", None))
                    if ht and (not oldest or ht < oldest):
                        oldest = ht
            except Exception:                   # noqa: BLE001
                pass
    except Exception as exc:                    # noqa: BLE001
        res["error"] = _why(exc)
    finally:
        try:
            col.DestroyCollector()
        except Exception:                       # noqa: BLE001
            pass

    kept_sessions = _enrich_sessions(tasks, kept, sessions)
    kept.sort(key=lambda x: (x["time"], x["_key"]), reverse=True)
    res["events"] = kept
    res["sessions"] = kept_sessions
    res["oldest_time"] = oldest
    return res


def read_events(content, begin, end, tasks=(), max_events=10000, page_size=500, max_pages=None):
    """Read paged event history from EventManager (stripped to minimal safe fields)."""
    res = _read_events_raw(content, begin, end, tasks=tasks, max_events=max_events, page_size=page_size, max_pages=max_pages)
    res["events"] = [_clean_event(e) for e in res["events"]]
    res["sessions"] = [_clean_session(s) for s in res["sessions"]]
    return res


def read_vcenter(content, name, hours, now, max_events=10000, max_tasks=5000, page_size=500, max_pages=None):
    """Read allow-listed options, tasks, and events for one vCenter."""
    end = datetime.datetime.fromtimestamp(float(now), tz=datetime.timezone.utc)
    begin = end - datetime.timedelta(hours=float(hours))
    about = getattr(content, "about", None)
    opts = read_options(content)
    tasks = _read_tasks_raw(content, begin, end, max_tasks=max_tasks, page_size=page_size, max_pages=max_pages)
    events = _read_events_raw(content, begin, end, tasks=tasks["tasks"], max_events=max_events, page_size=page_size, max_pages=max_pages)
    return {
        "vcenter": name,
        "version": str(getattr(about, "version", "") or ""),
        "build": str(getattr(about, "build", "") or ""),
        "full_name": str(getattr(about, "fullName", "") or ""),
        "window_begin": _iso(begin),
        "window_end": _iso(end),
        "hours": float(hours),
        "mode": opts["mode"],
        "mode_defaulted": opts["mode_defaulted"],
        "certmgmt_options": opts["certmgmt_options"],
        "retention": opts["retention"],
        "options_error": opts["error"],
        "tasks": [_clean_task(t) for t in tasks["tasks"]],
        "tasks_scanned": tasks["scanned"],
        "tasks_capped": tasks["capped"],
        "oldest_task_time": tasks["oldest_time"],
        "tasks_error": tasks["error"],
        "events": [_clean_event(e) for e in events["events"]],
        "sessions": [_clean_session(s) for s in events["sessions"]],
        "events_scanned": events["scanned"],
        "events_capped": events["capped"],
        "oldest_event_time": events["oldest_time"],
        "events_error": events["error"],
    }


def main():
    module = AnsibleModule(
        argument_spec=dict(
            vcenters=dict(type="list", elements="str", default=[]),
            validate_certs=dict(type="bool", default=True),
            hours=dict(type="float", default=720),
            max_events=dict(type="int", default=10000),
            max_tasks=dict(type="int", default=5000),
            page_size=dict(type="int", default=500),
            now=dict(type="float"),
        ),
        supports_check_mode=True,
    )
    if not HAS_PYVMOMI:
        module.fail_json(msg="SA-VMCMODE-01: pyVmomi is not installed in the execution environment. Fix: Use an execution environment with pyVmomi and vmware.vmware installed. See docs/VMWARE.md#sa-vmcmode-01")
    p = module.params
    hours = float(p["hours"])
    if hours <= 0:
        module.fail_json(msg="SA-VMCMODE-01: vmware_cert_mode_hours must be greater than 0. Fix: Set vmware_cert_mode_hours to a positive number of hours (default 720). See docs/VMWARE.md#sa-vmcmode-01")
    now = p["now"] if p["now"] is not None else time.time()

    def _reader(si, content, name):
        return read_vcenter(
            content,
            name,
            hours=hours,
            now=now,
            max_events=max(1, int(p["max_events"])),
            max_tasks=max(1, int(p["max_tasks"])),
            page_size=max(1, min(1000, int(p["page_size"]))),
        )

    orig_fail = module.fail_json

    def _coded_fail(**kw):
        msg = str(kw.get("msg") or "No vCenter reachable.")
        if not msg.startswith("SA-VMCMODE-"):
            kw["msg"] = (
                "SA-VMCMODE-01: No vCenter reachable - %s. Fix: Verify the VMware vCenter credential, vmware_vcenters, and network/TLS reachability. See docs/VMWARE.md#sa-vmcmode-01"
                % msg
            )
        orig_fail(**kw)

    module.fail_json = _coded_fail
    try:
        done, statuses = each_vcenter(
            module,
            _reader,
            p["vcenters"],
            p["validate_certs"],
            "certificate mode history",
        )
    finally:
        module.fail_json = orig_fail

    module.exit_json(
        changed=False,
        records=[part for _, part in done],
        vcenters=statuses,
        read_at=datetime.datetime.fromtimestamp(float(now), tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )


if __name__ == "__main__":
    main()
