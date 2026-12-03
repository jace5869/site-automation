#!/usr/bin/python
# -*- coding: utf-8 -*-
"""Read vCenter's vpxd.certmgmt.* advanced options, OptionManager.updateValues task history,
and certmgmt-related event history (read-only). pyVmomi only."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

DOCUMENTATION = r'''
module: site_vmware_cert_mode
short_description: Read vCenter certificate mode options, tasks, and events (read-only)
description:
  - Reads each vCenter's C(vpxd.certmgmt.mode) and other C(vpxd.certmgmt.*) advanced options via
    OptionManager, plus C(event.maxAge) and C(task.maxAge) retention settings.
  - Reads paged task history (TaskManager) for C(OptionManager.updateValues) and certmgmt tasks,
    and paged event history (EventManager) for any event mentioning C(certmgmt) or option updates,
    enriching client IP and user agent from matching login session events when present.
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
  description: One record per reachable vCenter with options, tasks, events, and history span.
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
import re
import time

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.site_vcenters import each_vcenter

try:
    from pyVmomi import vim, vmodl
    HAS_PYVMOMI = True
except ImportError:
    HAS_PYVMOMI = False

MODE_KEY = "vpxd.certmgmt.mode"
RETENTION_KEYS = ("event.maxAge", "event.maxAgeEnabled", "task.maxAge", "task.maxAgeEnabled")
_CERTMGMT_RE = re.compile(r"certmgmt", re.I)
_OPT_UPDATE_RE = re.compile(r"(optionmanager\.updatevalues|updatevalues|update\s+option\s+values|advanced\s+option)", re.I)
_SESSION_TYPES = ("UserLoginSessionEvent", "SessionEvent")
_SESSION_LOOKBACK_SEC = 86400
_SESSION_LOOKAHEAD_SEC = 300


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
    return " ".join(str(msg).split())[:300]


def _val_str(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def read_options(content):
    """Read vpxd.certmgmt.* options and event/task retention settings from OptionManager."""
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
    # Try bulk listing via setting.setting first (single read of all options).
    try:
        items = getattr(setting, "setting", None) or []
        for opt in items:
            k = str(getattr(opt, "key", "") or "")
            if k.lower().startswith("vpxd.certmgmt.") or k in RETENTION_KEYS:
                found[k] = _val_str(getattr(opt, "value", ""))
    except Exception as exc:                    # noqa: BLE001
        err = _why(exc)

    # Also query vpxd.certmgmt prefix via QueryView when bulk list was empty or incomplete.
    if hasattr(setting, "QueryView"):
        for qname in ("vpxd.certmgmt", MODE_KEY) + RETENTION_KEYS:
            if qname in found or (qname == "vpxd.certmgmt" and any(k.startswith("vpxd.certmgmt.") for k in found)):
                continue
            try:
                res = setting.QueryView(name=qname) or []
                for opt in res:
                    k = str(getattr(opt, "key", "") or "")
                    if k.lower().startswith("vpxd.certmgmt.") or k in RETENTION_KEYS:
                        found[k] = _val_str(getattr(opt, "value", ""))
            except Exception as exc:            # noqa: BLE001
                if HAS_PYVMOMI and isinstance(exc, vim.fault.InvalidName):
                    continue
                if not err and qname == MODE_KEY:
                    err = _why(exc)

    cert_opts = dict(sorted((k, v) for k, v in found.items() if k.lower().startswith("vpxd.certmgmt.")))
    retention = dict((k, found[k]) for k in RETENTION_KEYS if k in found)
    mode = cert_opts.get(MODE_KEY, "").strip()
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


def task_record(task):
    """Convert one vim.TaskInfo into a plain dict."""
    reason = getattr(task, "reason", None)
    user = str(getattr(reason, "userName", "") or "") if reason is not None else ""
    reason_type = type(reason).__name__.split(".")[-1] if reason is not None else ""
    t_when = getattr(task, "startTime", None) or getattr(task, "queueTime", None) or getattr(task, "completeTime", None)
    t_done = getattr(task, "completeTime", None)
    err_obj = getattr(task, "error", None)
    err_txt = ""
    if err_obj is not None:
        err_txt = str(getattr(err_obj, "localizedMessage", "") or getattr(err_obj, "msg", "") or err_obj)
        err_txt = " ".join(err_txt.split())[:300]
    desc_id = str(getattr(task, "descriptionId", "") or "")
    name = str(getattr(task, "name", "") or "")
    return {
        "key": str(getattr(task, "key", "") or ""),
        "event_chain_id": getattr(task, "eventChainId", None),
        "time": _iso(t_when),
        "complete_time": _iso(t_done),
        "state": str(getattr(task, "state", "") or ""),
        "description_id": desc_id,
        "name": name,
        "entity": str(getattr(task, "entityName", "") or ""),
        "user": user,
        "reason_type": reason_type,
        "error": err_txt,
        "ip": "",
        "user_agent": "",
    }


def _task_matches(rec):
    blob = "%s %s %s" % (rec.get("description_id", ""), rec.get("name", ""), rec.get("error", ""))
    return bool(_OPT_UPDATE_RE.search(blob) or _CERTMGMT_RE.search(blob))


def read_tasks(content, begin, end, max_tasks=5000, page_size=500):
    """Read paged task history from TaskManager."""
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

    seen = set()
    kept = []
    oldest = ""
    try:
        if hasattr(col, "SetCollectorPageSize"):
            col.SetCollectorPageSize(int(page_size))
        batch = list(getattr(col, "latestPage", None) or [])
        while batch:
            new_in_batch = 0
            for t in batch:
                rec = task_record(t)
                k = rec["key"] or ("%s:%s:%s" % (rec["time"], rec["description_id"], rec["user"]))
                if k in seen:
                    continue
                seen.add(k)
                new_in_batch += 1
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
            nxt = list(col.ReadPreviousTasks(int(page_size)) or []) if hasattr(col, "ReadPreviousTasks") else []
            if not nxt or new_in_batch == 0:
                break
            batch = nxt
    except Exception as exc:                    # noqa: BLE001
        res["error"] = _why(exc)
    finally:
        try:
            col.DestroyCollector()
        except Exception:                       # noqa: BLE001
            pass

    kept.sort(key=lambda x: (x["time"], x["key"]), reverse=True)
    res["tasks"] = kept
    res["oldest_time"] = oldest
    return res


def event_record(ev):
    """Convert one vim.event.Event into a plain dict."""
    args = {}
    for a in getattr(ev, "arguments", None) or []:
        args[str(getattr(a, "key", ""))] = str(getattr(a, "value", ""))
    etype = str(getattr(ev, "eventTypeId", "") or type(ev).__name__.split(".")[-1])
    msg = " ".join(str(getattr(ev, "fullFormattedMessage", "") or getattr(ev, "message", "") or "").split())
    info = getattr(ev, "info", None)
    info_desc = str(getattr(info, "descriptionId", "") or "") if info is not None else ""
    info_name = str(getattr(info, "name", "") or "") if info is not None else ""
    host_arg = getattr(ev, "host", None)
    host_name = str(getattr(host_arg, "name", "") or "") if host_arg is not None else ""
    blob = " ".join([etype, msg, info_desc, info_name] + ["%s=%s" % (k, v) for k, v in args.items()])
    return {
        "key": int(getattr(ev, "key", 0) or 0),
        "chain_id": getattr(ev, "chainId", None),
        "time": _iso(getattr(ev, "createdTime", None)),
        "type": etype,
        "user": str(getattr(ev, "userName", "") or ""),
        "ip": str(getattr(ev, "ipAddress", "") or ""),
        "user_agent": str(getattr(ev, "userAgent", "") or ""),
        "host": host_name,
        "message": msg[:400],
        "args": args,
        "info_description_id": info_desc,
        "matches_certmgmt": bool(_CERTMGMT_RE.search(blob)),
        "matches_option_update": bool(_OPT_UPDATE_RE.search(blob)),
        "is_session": etype in _SESSION_TYPES or etype.endswith("LoginSessionEvent"),
    }


def _enrich_sessions(tasks, events, sessions):
    """Attach client IP and user agent from nearby login sessions and keep only relevant session events."""
    sessions_by_user = {}
    for s in sessions:
        u = (s.get("user") or "").strip().lower()
        dt = _parse_iso(s.get("time"))
        if u and dt is not None:
            sessions_by_user.setdefault(u, []).append((dt, s))
    for u in sessions_by_user:
        sessions_by_user[u].sort(key=lambda pair: pair[0])

    by_chain = {}
    for ev in events:
        cid = ev.get("chain_id")
        if cid is not None and (ev.get("ip") or ev.get("user_agent") or ev.get("user")):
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

    for item in list(tasks) + [e for e in events if e.get("matches_certmgmt") or e.get("matches_option_update")]:
        cid = item.get("event_chain_id") if "event_chain_id" in item else item.get("chain_id")
        if cid is not None and cid in by_chain:
            for cev in by_chain[cid]:
                if not item.get("user") and cev.get("user"):
                    item["user"] = cev["user"]
                if not item.get("ip") and cev.get("ip"):
                    item["ip"] = cev["ip"]
                if not item.get("user_agent") and cev.get("user_agent"):
                    item["user_agent"] = cev["user_agent"]
        sess = find_session(item.get("user"), item.get("time"))
        if sess is not None:
            if not item.get("ip") and sess.get("ip"):
                item["ip"] = sess["ip"]
            if not item.get("user_agent") and sess.get("user_agent"):
                item["user_agent"] = sess["user_agent"]
            kept_sessions[sess["key"]] = sess

    return sorted(kept_sessions.values(), key=lambda x: (x["time"], x["key"]), reverse=True)


def read_events(content, begin, end, tasks=(), max_events=10000, page_size=500):
    """Read paged event history from EventManager."""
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

    seen = set()
    kept = []
    sessions = []
    oldest = ""
    try:
        if hasattr(col, "SetCollectorPageSize"):
            col.SetCollectorPageSize(int(page_size))
        batch = list(getattr(col, "latestPage", None) or [])
        while batch:
            new_in_batch = 0
            for ev in batch:
                rec = event_record(ev)
                k = rec["key"] or ("%s:%s:%s" % (rec["time"], rec["type"], rec["message"][:40]))
                if k in seen:
                    continue
                seen.add(k)
                new_in_batch += 1
                res["scanned"] += 1
                ts = rec["time"]
                if ts and (not oldest or ts < oldest):
                    oldest = ts
                if ts and ((begin_iso and ts < begin_iso) or (end_iso and ts > end_iso)):
                    continue
                if rec["matches_certmgmt"] or rec["matches_option_update"]:
                    kept.append(rec)
                elif rec["is_session"]:
                    sessions.append(rec)
                if res["scanned"] >= max_events:
                    res["capped"] = True
                    break
            if res["capped"]:
                break
            nxt = list(col.ReadPreviousEvents(int(page_size)) or []) if hasattr(col, "ReadPreviousEvents") else []
            if not nxt or new_in_batch == 0:
                break
            batch = nxt

        # When capped, attempt a single-event read from the start of the collector to report true oldest event time.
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
    kept.sort(key=lambda x: (x["time"], x["key"]), reverse=True)
    res["events"] = kept
    res["sessions"] = kept_sessions
    res["oldest_time"] = oldest
    return res


def read_vcenter(content, name, hours, now, max_events=10000, max_tasks=5000, page_size=500):
    """Read options, tasks, and events for one vCenter."""
    end = datetime.datetime.fromtimestamp(float(now), tz=datetime.timezone.utc)
    begin = end - datetime.timedelta(hours=float(hours))
    about = getattr(content, "about", None)
    opts = read_options(content)
    tasks = read_tasks(content, begin, end, max_tasks=max_tasks, page_size=page_size)
    events = read_events(content, begin, end, tasks=tasks["tasks"], max_events=max_events, page_size=page_size)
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
        "tasks": tasks["tasks"],
        "tasks_scanned": tasks["scanned"],
        "tasks_capped": tasks["capped"],
        "oldest_task_time": tasks["oldest_time"],
        "tasks_error": tasks["error"],
        "events": events["events"],
        "sessions": events["sessions"],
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

    # Override fail_json temporarily to guarantee SA-VMCMODE-01 prefix when zero vCenters are reachable.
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
