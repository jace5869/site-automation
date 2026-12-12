# -*- coding: utf-8 -*-
"""Filters for the VMware alarms report and its ACT analysis (roles/vmware_vm: alarms.yml,
alarm_act.yml). Input: what roles/vmware_vm/library/site_vmware_alarms.py returns. Output: reports
in the layout roles/site_email renders (title, summary, sections with columns / rows, and per row
row_status and cell_status for the colours), the list of problems ACT analyzes, its evidence and
prompt, and ACT's answer read back into a table."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

import ast
import datetime
import json
import math
import re

try:
    import zoneinfo
except ImportError:                             # Python before 3.9: UTC only
    zoneinfo = None

# 1.56.0 low: worth knowing, nothing to do now (an alarm cleared since, a host in maintenance) - never the report's status
RANK = {"critical": 0, "warning": 1, "unknown": 2, "low": 3, "info": 4, "ok": 5, "": 6}
PLURAL = {"vcenter": "vCenter", "datacenter": "datacenters", "cluster": "clusters", "host": "hosts", "datastore": "datastores",
          "vm": "VMs", "network": "networks"}
TYPE_LABEL = {"vcenter": "vCenter", "datacenter": "Datacenter", "cluster": "Cluster", "host": "Host",
              "datastore": "Datastore", "vm": "VM", "network": "Network", "folder": "Folder"}
MARK_BEGIN, MARK_END = "BEGIN_ACT_ANALYSIS", "END_ACT_ANALYSIS"
# ACT's answer as causes (plugins/module_utils/act_causes.py), loaded as the filters load each other
import importlib.util as _ilu  # noqa: E402
import os as _os  # noqa: E402
_here = _os.path.dirname(_os.path.abspath(__file__))
_acs_path = _os.path.join(_os.path.dirname(_here), "module_utils", "act_causes.py")
if not _os.path.isfile(_acs_path):                              # the VMware ask service's app folder: module_utils/ beside this file
    _acs_path = _os.path.join(_here, "module_utils", "act_causes.py")
_acs = _ilu.spec_from_file_location("act_causes", _acs_path)
act_causes = _ilu.module_from_spec(_acs)
_acs.loader.exec_module(act_causes)


def _t(iso):
    """'2026-10-05T03:52:47Z' -> '2026-10-05 03:52:47'."""
    return str(iso or "").replace("T", " ").replace("Z", "")


def _zone(name):
    """report_time_zone -> (its tzinfo, or None for UTC only; a note when it is not a time zone known here)."""
    name = str(name or "").strip()
    if not name or name.upper() in ("UTC", "Z", "ETC/UTC", "GMT"):
        return None, ""
    try:
        return zoneinfo.ZoneInfo(name), ""
    except Exception:                           # noqa: BLE001 - unknown name, no time zone data in the EE
        return None, ("report_time_zone %s is not a time zone this execution environment knows "
                      "(a name as timedatectl list-timezones prints them, e.g. America/New_York): times are in UTC" % name)


def _tt(iso, tz=None):
    """A time in a table: '2026-10-05 03:52:47' (the column says UTC), or with a time zone (_zone) its time first,
    then UTC's: '2026-10-04 23:52:47 EDT (03:52 UTC on 10-05)'."""
    s = _t(iso)
    if tz is None or not s:
        return s
    try:
        u = datetime.datetime.strptime(str(iso).strip().rstrip("Z")[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return s
    lt = u.astimezone(tz)
    return "%s (%s UTC%s)" % (lt.strftime("%Y-%m-%d %H:%M:%S %Z"), u.strftime("%H:%M"), "" if lt.date() == u.date() else u.strftime(" on %m-%d"))


def _col(name, tz=None):
    """A time column's header: 'Since (UTC)', or 'Since' when each time says its zone."""
    return name if tz is not None else name + " (UTC)"


def _hours(h):
    try:
        h = float(h)
    except (TypeError, ValueError):
        return str(h)
    return str(int(h)) if h == int(h) else str(h)


def _sev(s):
    return str(s or "").upper()


def _worst(statuses):
    s = sorted((x for x in statuses if x), key=lambda x: RANK.get(x, 9))
    return s[0] if s else ""


def _where(e, vcenter):
    return e.get("host") or e.get("cluster") or e.get("datacenter") or vcenter or "vCenter"


def _vcs(d):
    """The vCenters the data comes from (several: one report for all)."""
    st = d.get("vcenters")
    if st:
        return [x.get("name") for x in st if x.get("ok") and not str(x.get("note", "")).startswith("the same vCenter")]
    return [d["vcenter"]] if d.get("vcenter") else []


def _short(vc):
    """'vc02.example.mil' -> 'vc02'; an IP address (or name:port) as it is."""
    vc = str(vc or "")
    host = vc.split(":")[0]
    return vc if host.replace(".", "").isdigit() else host.split(".")[0] + vc[len(host):]


def _dc(x, multi):
    """The Datacenter cell: 'DC1', or with several vCenters 'vc02 / DC1'."""
    dc = x.get("datacenter", "") or ""
    return ("%s / %s" % (_short(x.get("vcenter")), dc) if dc else _short(x.get("vcenter"))) if multi and x.get("vcenter") else dc


def vm_alarm_groups(data, opts=None):
    """The events, grouped the way the report shows them:
    logins      failed logins per user, source and server: count, first, last (critical from
                opts.login_critical failures on)
    connection  per host: not connected now, or connection events in the window
    vm          VM events one by one (newest first)
    other       other errors / warnings per event type and object: count, first, last, latest message"""
    d, o = data or {}, opts or {}
    vc = d.get("vcenter") or "vCenter"
    crit_n = int(o.get("login_critical") or 10)
    ev = d.get("events") or []
    logins = {}
    for e in (x for x in ev if x.get("group") == "login"):
        evc = e.get("vcenter") or vc
        k = (e.get("login_user") or "?", e.get("ip") or "?", _where(e, evc), evc)
        g = logins.setdefault(k, {"user": k[0], "ip": k[1], "where": k[2], "vcenter": evc, "on_vcenter": k[2] == evc,
                                  "cluster": e.get("cluster", ""),
                                  "datacenter": e.get("datacenter", ""), "count": 0, "first": e.get("time", ""),
                                  "last": e.get("time", ""), "message": e.get("message", "")})
        g["count"] += 1
        g["first"] = min(g["first"], e.get("time", "")) or e.get("time", "")
        if e.get("time", "") >= g["last"]:
            g["last"], g["message"] = e.get("time", ""), e.get("message", "")
    for g in logins.values():
        g["severity"] = "critical" if g["count"] >= crit_n else "warning"
    # a host by vCenter and name: two vCenters may each have an esx01
    hosts = {(h.get("vcenter", ""), h.get("name")): h for h in d.get("hosts") or []}
    conn = {}
    for h in hosts.values():
        if h.get("connection") not in ("connected", ""):
            conn[(h.get("vcenter", ""), h["name"])] = {
                               "host": h["name"], "vcenter": h.get("vcenter", ""), "cluster": h.get("cluster", ""), "datacenter": h.get("datacenter", ""),
                               "state": h.get("connection", ""), "maintenance": bool(h.get("maintenance")),
                               "events": 0, "last": "", "message": "", "worst": "critical"}
    for e in (x for x in ev if x.get("group") == "connection"):
        hn = e.get("host") or "?"
        h = hosts.get((e.get("vcenter", ""), hn), {})
        c = conn.setdefault((e.get("vcenter", ""), hn), {"host": hn, "vcenter": e.get("vcenter", ""), "cluster": e.get("cluster") or h.get("cluster", ""),
                                 "datacenter": e.get("datacenter") or h.get("datacenter", ""),
                                 "state": h.get("connection", "") or "?", "maintenance": bool(h.get("maintenance")),
                                 "events": 0, "last": "", "message": "", "worst": ""})
        c["events"] += 1
        if e.get("time", "") >= c["last"]:
            c["last"], c["message"] = e.get("time", ""), e.get("message", "")
        c["worst"] = _worst([c["worst"], "warning" if e.get("severity") == "critical" else e.get("severity")])
    for c in conn.values():
        # not connected now = critical; lost the connection in the window but back now = warning
        c["severity"] = "critical" if c["state"] not in ("connected", "") else (c["worst"] or "info")
    other = {}
    for e in (x for x in ev if x.get("group") == "other"):
        obj, kind = ((e["vm"], "vm") if e.get("vm") else (e["host"], "host") if e.get("host")
                     else (e["cluster"], "cluster") if e.get("cluster") else (e["datacenter"], "datacenter")
                     if e.get("datacenter") else (e.get("vcenter") or vc, "vcenter"))
        k = (e.get("type", ""), obj, e.get("vcenter", ""))
        g = other.setdefault(k, {"type": e.get("type", ""), "object": obj, "object_type": kind, "vcenter": e.get("vcenter", ""),
                                 "cluster": e.get("cluster", ""),
                                 "datacenter": e.get("datacenter", ""), "count": 0, "first": e.get("time", ""),
                                 "last": e.get("time", ""), "message": e.get("message", ""), "severity": ""})
        g["count"] += 1
        g["first"] = min(g["first"], e.get("time", "")) or e.get("time", "")
        if e.get("time", "") >= g["last"]:
            g["last"], g["message"] = e.get("time", ""), e.get("message", "")
        g["severity"] = _worst([g["severity"], e.get("severity")])
    by_sev = lambda x: (RANK.get(x.get("severity"), 9), "~" if not x.get("last") else "", x.get("last", ""))
    return {
        "logins": sorted(sorted(logins.values(), key=lambda x: x["last"], reverse=True), key=lambda x: (RANK[x["severity"]], -x["count"])),
        "connection": sorted(sorted(conn.values(), key=lambda x: x["last"], reverse=True), key=lambda x: RANK.get(x["severity"], 9)),
        "vm": sorted([x for x in ev if x.get("group") == "vm"], key=lambda x: x.get("time", ""), reverse=True),
        "other": sorted(sorted(other.values(), key=lambda x: x["last"], reverse=True), key=lambda x: (RANK.get(x["severity"], 9), -x["count"])),
    }


def vm_alarm_history(data, opts=None):
    """The alarms that fired in the window (alarm_changes), one row per alarm and object: how many
    times it turned red and yellow, when first and last, and how it is now - still on (its severity)
    or cleared since (low - 1.56.0, was info). Still-on ones first, then newest first."""
    d = data or {}
    now = {}
    for a in d.get("alarms") or []:
        now[(a.get("vcenter", ""), a.get("moid"), a.get("alarm"))] = a
    groups = {}
    for c in d.get("alarm_changes") or []:
        k = (c.get("vcenter", ""), c.get("moid"), c.get("alarm"))
        g = groups.setdefault(k, {"vcenter": c.get("vcenter", ""), "entity_type": c.get("entity_type", ""), "entity": c.get("entity", ""),
                                  "moid": c.get("moid", ""), "alarm": c.get("alarm", ""), "cluster": c.get("cluster", ""),
                                  "datacenter": c.get("datacenter", ""), "red": 0, "yellow": 0, "first": "", "last": "", "last_to": ""})
        to = str(c.get("to") or "").lower()
        if to in ("red", "yellow"):
            g[to] += 1
            g["first"] = min(g["first"], c.get("time", "")) if g["first"] else c.get("time", "")
        if c.get("time", "") >= g["last"]:
            g["last"], g["last_to"] = c.get("time", ""), to
    out = []
    for k, g in groups.items():
        if not (g["red"] or g["yellow"]):
            continue
        a = now.get(k)
        if a is not None:
            g["now"], g["severity"] = a.get("status", ""), a.get("severity", "")
        else:
            g["now"], g["severity"] = "cleared", "low"
        out.append(g)
    out.sort(key=lambda x: x["last"], reverse=True)
    out.sort(key=lambda x: RANK.get(x["severity"], 9))
    return out


def _table(rows, status_col=0):
    """rows of (status, [cells]) -> rows, row_status, cell_status (the status cell coloured)."""
    out, rs, cs = [], [], []
    for st, cells in rows:
        out.append(cells)
        rs.append(st if st in ("critical", "warning", "low", "info", "unknown") else "")
        c = [""] * len(cells)
        if status_col is not None and st:
            c[status_col] = st
        cs.append(c)
    return out, rs, cs


STATE = {"notResponding": "not responding", "disconnected": "disconnected", "connected": "connected"}


def _state(s):
    """vCenter's connection state in words: notResponding -> not responding."""
    s = str(s or "")
    return STATE.get(s) or re.sub(r"(?<=[a-z])(?=[A-Z])", " ", s).lower() or "?"


def _section(title, columns, rows, text="", status="", status_col=0, max_rows=0):
    rows = list(rows)
    more = len(rows) - max_rows if max_rows and len(rows) > max_rows else 0
    if more:
        rows = rows[:max_rows]
    r, rs, cs = _table(rows, status_col)
    if not r:                   # nothing: the text says so, no empty table
        return {"title": title, "text": text} if text else {"title": title, "lines": ["None."]}
    s = {"title": title, "columns": columns, "rows": r, "row_status": rs, "cell_status": cs}
    if more:
        text = (text + " " if text else "") + "Only the first %d are shown (%d more: see the job's artifacts or raise vm_alarm_max_rows)." % (max_rows, more)
    if text:
        s["text"] = text
    if status:
        s["status"] = status
    return s


def vm_alarm_report(data, opts=None):
    """The alarms report (roles/site_email layout)."""
    d, o = data or {}, opts or {}
    tz, tz_note = _zone(o.get("time_zone"))
    vcs = _vcs(d)
    multi = len(vcs) > 1
    vc = ("vCenters " + ", ".join(vcs)) if multi else ("vCenter " + (d.get("vcenter") or ""))
    hours = _hours(d.get("window_hours", o.get("hours", 24)))
    max_rows = int(o.get("max_rows") or 200)
    g = vm_alarm_groups(d, o)
    alarms = d.get("alarms") or []
    crit = [a for a in alarms if a.get("severity") == "critical"]
    warn = [a for a in alarms if a.get("severity") == "warning"]
    hosts = d.get("hosts") or []
    notconn = [h for h in hosts if h.get("connection") not in ("connected", "")]
    issues = d.get("config_issues") or []
    login_n = sum(x["count"] for x in g["logins"])
    vm_bad = [e for e in g["vm"] if e.get("severity") in ("critical", "warning")]
    other_n = sum(x["count"] for x in g["other"])
    events_on = float(d.get("window_hours") or 0) > 0
    fired = vm_alarm_history(d) if events_on else []
    cleared = [x for x in fired if x["severity"] == "low"]

    parts = ["%d critical, %d warning alarm(s)" % (len(crit), len(warn)) if alarms else "no triggered alarms"]
    if notconn:
        parts.append("%d host(s) not connected" % len(notconn))
    lost = [c for c in g["connection"] if c["severity"] == "warning"]
    if lost:
        parts.append("%d host(s) lost the connection" % len(lost))
    if login_n:
        parts.append("%d failed login(s)" % login_n)
    if vm_bad:
        parts.append("%d VM event(s) to check" % len(vm_bad))
    if cleared:
        parts.append("%d alarm(s) fired and cleared" % len(cleared))
    title = "VMware alarms report: " + ", ".join(parts) + (" (events: last %s h)" % hours if events_on else "")
    # 1.108.0: the report head's counts with each item's own table level, worst first (report_head's word guess
    # rated "host not connected" as a warning and sorted it behind "host lost the connection" and "failed logins")
    h_raw = []
    if crit:
        h_raw.append([len(crit), "critical alarm" if len(crit) == 1 else "critical alarms", "critical"])
    if notconn:
        h_raw.append([len(notconn), "host not connected" if len(notconn) == 1 else "hosts not connected", "critical"])
    if warn:
        h_raw.append([len(warn), "warning alarm" if len(warn) == 1 else "warning alarms", "warning"])
    if lost:
        h_raw.append([len(lost), "host lost the connection" if len(lost) == 1 else "hosts lost the connection", "warning"])
    if login_n:
        h_raw.append([login_n, "failed login" if login_n == 1 else "failed logins", _worst([x["severity"] for x in g["logins"]])])
    if vm_bad:
        h_raw.append([len(vm_bad), "VM event to check" if len(vm_bad) == 1 else "VM events to check", _worst([e.get("severity") for e in vm_bad])])
    if cleared:
        h_raw.append([len(cleared), "alarm fired and cleared" if len(cleared) == 1 else "alarms fired and cleared", "info"])
    h_raw.sort(key=lambda c: RANK.get(c[2], 9))
    head_counts = h_raw[:4] or [["no", "triggered alarms", "ok"]]
    head_scope = ((["events: last %s h" % hours] if events_on else [])
                  + ["%s %s" % (c[0], c[1]) for c in h_raw[4:]]
                  + ([vc.strip()] if vc.strip() else []))
    worst = _worst([a.get("severity") for a in alarms] + ["critical" if notconn else ""]
                   + [x["severity"] for x in g["logins"] + g["connection"] + g["other"]]
                   + [e.get("severity") for e in vm_bad] + ["warning" if issues else ""])
    status = worst if worst in ("critical", "warning") else "ok"
    types = o.get("types") or ["vcenter", "datacenter", "cluster", "host"]
    tl = [PLURAL.get(t, t) for t in types]
    subtitle = "%s - alarms now on %s%s - read %s%s%s" % (
        vc, ", ".join(tl[:-1]) + " and " + tl[-1] if len(tl) > 1 else tl[0],
        ("; events of the last %s hours" % hours) if events_on else "", _tt(d.get("read_at"), tz) + ("" if tz else " UTC"),
        (" - datacenter " + o["datacenter"]) if o.get("datacenter") else "", (" - " + tz_note) if tz_note else "")
    summary = [
        {"label": "Critical alarms", "value": len(crit), "status": "critical" if crit else "ok"},
        {"label": "Warning alarms", "value": len(warn), "status": "warning" if warn else "ok"},
        {"label": "Hosts not connected", "value": len(notconn), "status": "critical" if notconn else "ok"},
    ]
    if events_on:
        summary += [
            dict({"label": "Alarms fired (%s h)" % hours, "value": len(fired),
                  "status": _worst([x["severity"] for x in fired if x["severity"] not in ("info", "low")]) or ("low" if fired else "ok")},
                 **({"note": "Low: all cleared since"} if fired and len(cleared) == len(fired) else {})),
            {"label": "Failed logins", "value": login_n, "status": _worst([x["severity"] for x in g["logins"]]) or "ok"},
            {"label": "VM events to check", "value": len(vm_bad), "status": _worst([e.get("severity") for e in vm_bad]) or "ok"},
            {"label": "Other errors / warnings", "value": other_n, "status": _worst([x["severity"] for x in g["other"]]) or "ok"},
        ]
    summary.append({"label": "Configuration issues", "value": len(issues), "status": "warning" if issues else "ok"})

    def ack(a):
        if not a.get("acknowledged"):
            return "no"
        return "yes" + (" - " + a["acknowledged_by"] if a.get("acknowledged_by") else "") + (
            ", " + _tt(a["acknowledged_time"], tz) if a.get("acknowledged_time") else "")

    sections = [_section(
        "Triggered alarms", ["Severity", "Type", "Object", "Alarm", _col("Since", tz), "Acknowledged", "Cluster", "Datacenter"],
        [(a.get("severity"), [_sev(a.get("severity")), TYPE_LABEL.get(a.get("entity_type"), a.get("entity_type")), a.get("entity"),
                              a.get("alarm"), _tt(a.get("time"), tz), ack(a), a.get("cluster"), _dc(a, multi)]) for a in alarms],
        "As vCenter shows them now: red = critical, yellow = warning. Acknowledged = someone has seen it in vCenter; "
        "the alarm is still active until its cause is gone." if alarms else "No alarm is triggered.",
        _worst([a.get("severity") for a in alarms]), max_rows=max_rows)]
    if events_on:
        sections.append(_section(
            "Alarms that fired in the last %s h" % hours,
            ["Severity", "Type", "Object", "Alarm", "Went red", "Went yellow", _col("First fired", tz), _col("Last change", tz), "Now",
             "Cluster", "Datacenter"],
            [(x["severity"], [_sev(x["severity"]), TYPE_LABEL.get(x["entity_type"], x["entity_type"]), x["entity"], x["alarm"],
                              x["red"], x["yellow"], _tt(x["first"], tz), _tt(x["last"], tz),
                              "cleared" if x["now"] == "cleared" else "still %s" % x["now"], x["cluster"], _dc(x, multi)]) for x in fired],
            ("Every alarm that turned yellow or red in the last %s h: still on (red / amber, also in the table above), "
             "or cleared since (Low) - an alarm that comes and goes is worth a look too." % hours
             + (" Only the newest %s alarm changes were read (vm_alarm_max_alarm_changes)." % o.get("max_alarm_changes", "")
                if d.get("alarm_changes_capped") else ""))
            if fired else "No alarm fired in the last %s h." % hours,
            _worst([x["severity"] for x in fired if x["severity"] not in ("info", "low")]), max_rows=max_rows))
    # 1.97.0: State now says maintenance too (one column fewer), in words: the table fits at 800 px
    sections.append(_section(
        "Host connection", ["Severity", "Host", "State now", "Events", _col("Last event", tz), "Last message", "Cluster", "Datacenter"],
        [(c["severity"], [_sev(c["severity"]), c["host"], _state(c["state"]) + (", in maintenance" if c["maintenance"] else ""), c["events"],
                          _tt(c["last"], tz), c["message"], c["cluster"], _dc(c, multi)]) for c in g["connection"]],
        ("Hosts not connected to vCenter now (critical), and hosts that lost the connection in the last %s h but are back (warning)." % hours)
        if g["connection"] else "Every host is connected%s." % (", and none lost its connection in the last %s h" % hours if events_on else ""),
        _worst([c["severity"] for c in g["connection"]]), max_rows=max_rows))
    if events_on:
        sections.append(_section(
            "Failed logins", ["Severity", "User", "From", "Where", "Failures", _col("First", tz), _col("Last", tz)],
            [(x["severity"], [_sev(x["severity"]), x["user"], x["ip"], x["where"], x["count"], _tt(x["first"], tz), _tt(x["last"], tz)])
             for x in g["logins"]],
            ("Wrong user name or password, per user, source and server. %d or more = critical: an account being locked "
             "out, a service or scanner with an old password, or someone guessing." % int(o.get("login_critical") or 10))
            if g["logins"] else "No failed login in the last %s h." % hours,
            _worst([x["severity"] for x in g["logins"]]), max_rows=max_rows))
        sections.append(_section(
            "Virtual machine events", ["Severity", _col("Time", tz), "VM", "Event", "Host", "Cluster", "Datacenter", "By"],
            [(e.get("severity"), [_sev(e.get("severity")), _tt(e.get("time"), tz), e.get("vm"), e.get("message"), e.get("host"),
                                  e.get("cluster"), _dc(e, multi), e.get("user") or "-"]) for e in g["vm"]],
            "Guest shutdowns and restarts, power-offs, resets and HA restarts. Info = someone did it (By); warning = HA "
            "restarted or reset it, or it was powered off with no user; critical = a failover or power-on failed."
            if g["vm"] else "No VM was shut down, powered off, reset or restarted by HA in the last %s h." % hours,
            _worst([e.get("severity") for e in vm_bad]), max_rows=max_rows))
        sections.append(_section(
            "Other errors and warnings", ["Severity", "Object", "Event", "Count", _col("First", tz), _col("Last", tz), "Latest message"],
            [(x["severity"], [_sev(x["severity"]), "%s %s" % (TYPE_LABEL.get(x["object_type"], ""), x["object"]), x["type"], x["count"],
                              _tt(x["first"], tz), _tt(x["last"], tz), x["message"]]) for x in g["other"]],
            ("vCenter's error and warning events, the same event on the same object counted once."
             + (" Only the newest %s events were read (vm_alarm_max_events)." % o.get("max_events", "") if d.get("events_capped") else ""))
            if g["other"] else "No other error or warning event in the last %s h." % hours,
            _worst([x["severity"] for x in g["other"]]), max_rows=max_rows))
    sections.append(_section(
        "Configuration issues", ["Severity", "Type", "Object", "Issue", "Cluster", "Datacenter"],
        [("warning", ["WARNING", TYPE_LABEL.get(i.get("entity_type"), i.get("entity_type")), i.get("entity"), i.get("message"),
                      i.get("cluster"), _dc(i, multi)]) for i in issues],
        "What vCenter shows as configuration issues (e.g. SSH or the ESXi shell left on, HA problems)." if issues
        else "No configuration issue.", "warning" if issues else "", max_rows=max_rows))

    al_by = {}                  # by vCenter and moid: every vCenter has a host-10
    for a in alarms:
        if a.get("entity_type") == "host":
            al_by.setdefault((a.get("vcenter", ""), a.get("moid")), []).append(a.get("severity"))
    ev_by = {}
    for e in d.get("events") or []:
        if e.get("host") and e.get("severity") in ("critical", "warning"):
            k = (e.get("vcenter", ""), e["host"])
            ev_by[k] = ev_by.get(k, 0) + 1
    rows = []
    for h in hosts:
        sevs = al_by.get((h.get("vcenter", ""), h.get("moid")), [])
        st = ("critical" if h.get("connection") not in ("connected", "") or "critical" in sevs else
              "warning" if "warning" in sevs else "low" if h.get("maintenance") else "")
        cells = [h.get("name"), h.get("cluster"), _dc(h, multi), h.get("connection"), "yes - Low" if h.get("maintenance") else "no",
                 ("%s (%s)" % (h.get("version"), h.get("build"))) if h.get("version") else "", " ".join(x for x in (h.get("vendor"), h.get("model")) if x),
                 len(sevs), ev_by.get((h.get("vcenter", ""), h.get("name")), 0)]
        rows.append((st, cells))
    s = _section("All hosts", ["Host", "Cluster", "Datacenter", "Connection", "Maintenance", "ESXi", "Hardware", "Alarms",
                               "Errors / warnings (%s h)" % hours if events_on else "Errors / warnings"],
                 rows, "Red = not connected or a critical alarm, amber = a warning alarm, %s = in maintenance mode."
                 % ("Low" if any(h.get("maintenance") for h in hosts) else "blue"),
                 max_rows=0, status_col=None)
    for i, (st, _) in enumerate(rows):            # colour the Connection cell of a host that is not connected
        if "cell_status" in s and hosts[i].get("connection") not in ("connected", ""):
            s["cell_status"][i][3] = "critical"
    sections.append(s)
    return {"title": title, "head_counts": head_counts, "head_scope": head_scope, "status": status, "subtitle": subtitle,
            "summary": summary, "sections": sections, "footer": "Read-only."}


def vm_alarm_problems(data, opts=None):
    """What ACT analyzes, most severe first, numbered P1, P2, ...: the critical and warning alarms,
    hosts not connected (or that lost the connection), failed-login groups, VM events to check,
    other error / warning groups, and (opts.config_issues, default true) configuration issues.
    -> {'problems': first opts.max_items (40), 'not_analyzed': the rest}"""
    d, o = data or {}, opts or {}
    g = vm_alarm_groups(d, o)
    out = []
    for a in d.get("alarms") or []:
        if a.get("severity") in ("critical", "warning"):
            out.append({"kind": "alarm", "severity": a["severity"], "object_type": a.get("entity_type", ""), "object": a.get("entity", ""),
                        "cluster": a.get("cluster", ""), "datacenter": a.get("datacenter", ""),
                        "problem": 'alarm "%s"' % a.get("alarm", ""), "detail": a.get("alarm_description", ""),
                        "time": a.get("time", ""), "count": 1})
    for c in g["connection"]:
        if c["severity"] in ("critical", "warning"):
            out.append({"kind": "connection", "severity": c["severity"], "object_type": "host", "object": c["host"],
                        "cluster": c["cluster"], "datacenter": c["datacenter"],
                        "problem": ("host is %s (not connected to vCenter)" % c["state"]) if c["severity"] == "critical"
                        else "host lost its connection to vCenter %d time(s), connected again now" % c["events"],
                        "detail": c["message"], "time": c["last"], "count": c["events"]})
    for x in g["logins"]:
        out.append({"kind": "login", "severity": x["severity"], "object_type": "vcenter" if x.get("on_vcenter") else "host",
                    "object": x["where"], "cluster": x["cluster"], "datacenter": x["datacenter"],
                    "problem": "%d failed login(s) as %s from %s" % (x["count"], x["user"], x["ip"]),
                    "detail": "first %s, last %s: %s" % (_t(x["first"]), _t(x["last"]), x["message"]), "time": x["last"], "count": x["count"]})
    for e in g["vm"]:
        if e.get("severity") in ("critical", "warning"):
            out.append({"kind": "vm", "severity": e["severity"], "object_type": "vm", "object": e.get("vm", ""),
                        "cluster": e.get("cluster", ""), "datacenter": e.get("datacenter", ""),
                        "problem": "VM event %s" % e.get("type", ""), "detail": "%s (host %s, by %s)" % (e.get("message", ""), e.get("host") or "?", e.get("user") or "nobody"),
                        "time": e.get("time", ""), "count": 1})
    for x in g["other"]:
        out.append({"kind": "event", "severity": x["severity"], "object_type": x["object_type"], "object": x["object"],
                    "cluster": x["cluster"], "datacenter": x["datacenter"],
                    "problem": "%s event %s, %d time(s)" % ("error" if x["severity"] == "critical" else "warning", x["type"], x["count"]),
                    "detail": "first %s, last %s: %s" % (_t(x["first"]), _t(x["last"]), x["message"]), "time": x["last"], "count": x["count"]})
    if o.get("config_issues", True):
        for i in d.get("config_issues") or []:
            out.append({"kind": "config", "severity": "warning", "object_type": i.get("entity_type", ""), "object": i.get("entity", ""),
                        "cluster": i.get("cluster", ""), "datacenter": i.get("datacenter", ""),
                        "problem": "configuration issue", "detail": i.get("message", ""), "time": i.get("time", ""), "count": 1})
    if len(_vcs(d)) > 1:        # several vCenters: say which one, in the object's place (vc02 / DC1)
        vc_of = {}
        for x in (d.get("hosts") or []) + (d.get("alarms") or []) + (d.get("config_issues") or []) + (d.get("events") or []):
            for k in ("name", "entity", "host", "vm", "cluster"):
                if x.get(k) and x.get("vcenter"):
                    vc_of.setdefault(x[k], x["vcenter"])
        for p in out:
            v = vc_of.get(p["object"]) if p["object_type"] != "vcenter" else None
            if v:
                p["datacenter"] = _dc({"vcenter": v, "datacenter": p.get("datacenter", "")}, True)
    out.sort(key=lambda p: RANK.get(p["severity"], 9))       # stable: alarms first within a severity
    cap = int(o.get("max_items") or 40)
    for n, p in enumerate(out, 1):
        p["id"] = "P%d" % n
    return {"problems": out[:cap], "not_analyzed": out[cap:]}


def _obj(p):
    where = " / ".join(x for x in (p.get("cluster"), p.get("datacenter")) if x)
    return "%s %s%s" % (TYPE_LABEL.get(p.get("object_type"), p.get("object_type") or ""), p.get("object", ""),
                        " (%s)" % where if where else "")


def vm_alarm_evidence(data, problems, opts=None):
    """The evidence ACT reads: the problems, the hosts' state and versions, and each involved object's
    recent warning / error events (opts.events_per_object, default 15), within opts.max_chars."""
    d, o = data or {}, opts or {}
    nl = "\n"
    per = int(o.get("events_per_object") or 15)
    lines = ["vCenter %s, read %s UTC. Events: the last %s hours." % (d.get("vcenter", ""), _t(d.get("read_at")), _hours(d.get("window_hours"))),
             "", "PROBLEMS TO ANALYZE"]
    for p in problems or []:
        lines.append("%s [%s] %s - %s" % (p["id"], _sev(p["severity"]), _obj(p), p["problem"]) + (" (last %s UTC)" % _t(p["time"]) if p.get("time") else ""))
        if p.get("detail"):
            lines.append("    " + p["detail"])
    involved = {p.get("object") for p in problems or []}
    lines += ["", "HOSTS (state, ESXi version, hardware)"]
    for h in d.get("hosts") or []:
        lines.append("%s: cluster %s, datacenter %s, connection %s, power %s, maintenance %s, ESXi %s build %s, %s %s, status %s" % (
            h.get("name"), h.get("cluster") or "-", _dc(h, len(_vcs(d)) > 1) or "-", h.get("connection"), h.get("power"),
            "yes" if h.get("maintenance") else "no", h.get("version") or "?", h.get("build") or "?", h.get("vendor", ""), h.get("model", ""),
            h.get("status", "")))
    issues = d.get("config_issues") or []
    if issues:
        lines += ["", "CONFIGURATION ISSUES"]
        lines += ["%s %s: %s" % (TYPE_LABEL.get(i.get("entity_type"), ""), i.get("entity"), i.get("message")) for i in issues]
    lines += ["", "RECENT EVENTS of the objects above (newest first, up to %d each)" % per]
    by_obj = {}
    for e in d.get("events") or []:
        for k in (e.get("vm"), e.get("host"), e.get("cluster"), e.get("datacenter")):
            if k and k in involved:
                by_obj.setdefault(k, []).append(e)
                break
    for k in sorted(by_obj):
        lines.append("[%s]" % k)
        for e in by_obj[k][:per]:
            lines.append("  %s %s %s%s: %s" % (_t(e.get("time")), _sev(e.get("severity")), e.get("type"),
                                                " user=" + e["user"] if e.get("user") else "", e.get("message")))
    text = nl.join(lines)
    cap = int(o.get("max_chars") or 60000)
    return text if len(text) <= cap else text[:cap] + nl + "[... evidence cut at %d characters ...]" % cap


def vm_alarm_act_task(problems, opts=None):
    """The task (prompt) for ACT."""
    o = opts or {}
    ids = ", ".join(p["id"] for p in problems or [])
    return "\n".join([
        "VMware vCenter alarm analysis for an operations team.",
        "You cannot run any commands in this task, and none are needed: the evidence piped to you was read from vCenter "
        "(its triggered alarms, configuration issues, every host's state and version, and the warning and error events of the "
        "last %s hours). Base every conclusion on that evidence and quote the lines that support it." % _hours(o.get("hours", 24)),
        "",
        "Analyze each problem in the PROBLEMS TO ANALYZE list (%s). For each one give:" % ids,
        "- cause: the most likely cause, in one or two sentences;",
        "- evidence: the evidence lines that support it;",
        "- fix: what a VMware administrator should do - steps in the vSphere Client, or an esxcli / PowerCLI command - and what to "
        "check first. A person applies it; never claim you changed anything;",
        "- confidence: how sure you are that the cause is right, a whole number from 0 to 100: 80 or more = the evidence shows it; "
        "50-79 = likely, other causes possible; under 50 = a guess (then say in the fix what to check to be sure).",
        "Several problems may share one cause (e.g. a host that lost its network shows several alarms): say so in each of them.",
        "Failed logins from one address with one account usually mean a service or scanner with an old password: name the account and the source.",
    ] + ([
        "The evidence also has SolarWinds' view of the same hosts and VMs: its lines start with \"SolarWinds:\". In each evidence "
        "field, start each line you quote with the tool it came from: \"vCenter:\" or \"SolarWinds:\". When both tools see the same "
        "cause, say so in the cause."] if o.get("solarwinds") else []) + [
        "",
        "End your answer with exactly one JSON object between a line %s and a line %s, nothing else between them:" % (MARK_BEGIN, MARK_END),
        MARK_BEGIN,
        '{"overall": "two or three sentences: what to do first, and which problems share a cause",',
        ' "items": [{"id": "P1", "cause": "...", "evidence": "...", "fix": "...", "confidence": 85}]}',
        MARK_END,
        "Include every id. Use plain text inside the JSON strings (no markdown).",
    ] + (["", str(o["extra"])] if o.get("extra") else []))


def _conf(v):
    if isinstance(v, bool) or (isinstance(v, float) and not math.isfinite(v)):
        return None
    if isinstance(v, (int, float)):
        n = v * 100 if 0 < v <= 1 and isinstance(v, float) else v
        return max(0, min(100, int(round(n))))
    s = str(v or "").strip().lower()
    m = re.match(r"^(\d+(?:\.\d+)?)\s*%?$", s)
    if m:
        return _conf(float(m.group(1)) if "." in m.group(1) else int(m.group(1)))
    return {"high": 85, "medium": 60, "med": 60, "low": 30}.get(s)


def _strings(v):
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for x in v.values():
            for y in _strings(x):
                yield y
    elif isinstance(v, list):
        for x in v:
            for y in _strings(x):
                yield y


ANSWER_KEYS = ("message", "summary", "answer", "text", "content", "response")


def _answer_text(v, depth=0):
    """ACT's answer as text. A model that wraps its answer in a reply object ({"message": "BEGIN_ACT_ANALYSIS ..."}) makes
    ACT's summary a mapping, which reaches the filter (here, as in servicenow_war_filters.py) as a dict or as its Python repr ({'message': '...'}): its text is
    taken out. An action record ({'action': 'run', 'command': ...}) and the analysis itself are left for the reader."""
    if depth > 3:
        return v if isinstance(v, str) else json.dumps(v)
    if isinstance(v, str):
        if not re.match(r"""\s*\{\s*['"]\w+['"]\s*:""", v) or not re.search(r"""['"](?:%s)['"]\s*:""" % "|".join(ANSWER_KEYS), v):
            return v
        try:
            d = ast.literal_eval(v.strip())
        except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
            try:
                d = json.loads(v.strip(), strict=False)
            except ValueError:
                return v
        return _answer_text(d, depth + 1) if isinstance(d, dict) else v
    if isinstance(v, dict):
        if str(v.get("action") or "").lower() in ("run", "edit", "write", "plan", "ask", "wait_job") or any(
                k in v for k in ("items", "overall", "accomplishments", "in_progress")):
            return json.dumps(v)
        for k in ANSWER_KEYS:
            if isinstance(v.get(k), (str, dict)) and v.get(k):
                return _answer_text(v[k], depth + 1)
        return json.dumps(v)
    if isinstance(v, list):
        return json.dumps(v)
    return "" if v is None else str(v)


def act_answer_text(value):
    """ACT's answer as text (a filter): {'message': '...'} unwrapped - see _answer_text."""
    return _answer_text(value)


def act_analysis_parse(text, problems=None, depth=0):
    """ACT's answer -> {'parsed': bool, 'overall': str, 'by_id': {P1: {cause, evidence, fix, confidence} (and
    estimate, estimate_days, recommendation, reasoning when given)},
    'error': why it could not be read}. Reads the JSON between the markers, else a ```json block,
    else the outermost {...}; tolerates trailing commas and a confidence given as 85, "85%", 0.85 or
    high / medium / low. An answer wrapped in a reply object ({'message': '...'}) is unwrapped first."""
    t = _answer_text(text)
    cands = []
    m = re.search(MARK_BEGIN + r"\s*(.*?)\s*" + MARK_END, t, re.S)
    if m:
        cands.append(m.group(1))
    cands += re.findall(r"```(?:json)?\s*(.*?)```", t, re.S)
    i, j = t.find("{"), t.rfind("}")
    if 0 <= i < j:
        cands.append(t[i:j + 1])
    obj = None
    for c in cands:
        c = c.strip()
        for attempt in (c, re.sub(r",\s*([}\]])", r"\1", c)):
            try:
                v = json.loads(attempt)
            except ValueError:
                continue
            if isinstance(v, list):
                v = {"items": v}
            if isinstance(v, dict) and (isinstance(v.get("items"), list) or isinstance(v.get("causes"), list)):
                obj = v
                break
        if obj is not None:
            break
    if obj is None and depth < 2:
        # the analysis wrapped in another JSON reply (a model answering in an action format): look
        # inside its strings
        for c in reversed(cands):
            try:
                outer = json.loads(c.strip())
            except ValueError:
                continue
            for inner in _strings(outer):
                if MARK_BEGIN in inner or '"items"' in inner or '"causes"' in inner:
                    r = act_analysis_parse(inner, problems, depth + 1)
                    if r["parsed"]:
                        return r
    if obj is None:
        return {"parsed": False, "overall": "", "by_id": {},
                "error": "ACT's answer has no readable JSON block" if t.strip() else "ACT gave no answer"}
    known = {p["id"] for p in problems or []}
    if isinstance(obj.get("causes"), list):
        return _from_causes(obj, problems)
    by_id = {}
    for it in obj["items"]:
        if not isinstance(it, dict):
            continue
        pid = str(it.get("id") or it.get("problem") or "").strip().upper()
        if re.match(r"^\d+$", pid):
            pid = "P" + pid
        if known and pid not in known:
            continue
        by_id[pid] = {"cause": " ".join(str(it.get("cause") or it.get("likely_cause") or "").split()),
                      "evidence": " ".join(str(it.get("evidence") or "").split()),
                      "fix": " ".join(str(it.get("fix") or it.get("remediation") or "").split()),
                      "confidence": _conf(it.get("confidence"))}
        for k in ("estimate", "recommendation", "reasoning"):      # the capacity planning's answer
            if it.get(k) is not None:
                by_id[pid][k] = " ".join(str(it[k]).split())
        if "estimate_days" in it:
            try:
                by_id[pid]["estimate_days"] = None if it["estimate_days"] in (None, "", "null") else int(float(it["estimate_days"]))
            except (TypeError, ValueError, OverflowError):
                by_id[pid]["estimate_days"] = None
    return {"parsed": True, "overall": " ".join(str(obj.get("overall") or "").split()), "by_id": by_id, "error": ""}


def _from_causes(obj, problems=None):
    """An answer of causes (act_causes) -> act_analysis_parse's result: its causes, noise and errors as they are, and by_id
    for each pattern from the cause that explains it (the reports that read by_id stay as they were)."""
    ids = [p["id"] for p in problems or []] or None
    cz = act_causes.parse(obj, ids)
    by_id = _records(cz)
    return {"parsed": cz["parsed"], "overall": cz["overall"], "by_id": by_id, "error": "; ".join(cz["errors"][:3]) if not cz["parsed"] else "",
            "causes": cz["causes"], "noise": cz["noise"], "noise_why": cz["noise_why"], "cause_errors": cz["errors"]}


def _records(cz):
    """Causes (act_causes' shape) -> by_id: each pattern's record from the cause that explains it, noise as noise."""
    by_id = {}
    for c in cz["causes"]:
        # a one-line command in the text; a longer one never cut (Codex): whole in steps, the text says so
        fix = " ".join("%d. %s%s" % (i + 1, s["do"], ((" (" + s["cmd"] + ")") if "\n" not in s["cmd"] else
                                                      " (a command of %d lines: in steps)" % len(s["cmd"].splitlines()))
                                     if s["cmd"] else "") for i, s in enumerate(c["steps"]))
        for p in c["patterns"]:
            by_id[p] = {"cause": c["title"], "evidence": " | ".join(c["evidence"]), "fix": fix, "confidence": c["confidence"],
                        "cause_key": c["key"], "steps": [dict(s) for s in c["steps"]]}
    for p in cz["noise"]:
        by_id[p] = {"cause": "Noise" + ((": " + cz["noise_why"][p]) if cz["noise_why"].get(p) else ""), "evidence": "",
                    "fix": "", "confidence": None, "noise": True}
    return by_id


def _ids_text(ids):
    """P11, P12, P13 -> 'P11-P13' when they follow each other, else 'P2, P5'."""
    ids = list(ids or [])
    nums = [int(i[1:]) for i in ids if re.match(r"^P\d+$", str(i))]
    if len(nums) == len(ids) > 2 and nums == list(range(nums[0], nums[0] + len(nums))):
        return "%s-%s" % (ids[0], ids[-1])
    return ", ".join(str(i) for i in ids)


def act_batches_merge(batches):
    """The answers of an analysis asked in batches ([{ids, ran, parsed: act_analysis_parse, reason}]) -> one
    act_analysis_parse result: every batch's analyses and overall lines; parsed when any batch's answer was read.
    A batch that failed or whose answer could not be read is named in the overall lines (one batch: as it was).
    overall_lines: the same, a line per batch, for a report that lists them rather than one paragraph."""
    bs = batches or []
    if len(bs) == 1:
        return bs[0].get("parsed") or {"parsed": False, "overall": "", "by_id": {}, "error": "ACT gave no answer"}
    by_id, overall, errors, parsed = {}, [], [], False
    for b in bs:
        pa = b.get("parsed") or {}
        if b.get("ran") and pa.get("parsed"):
            parsed = True
            by_id.update(pa.get("by_id") or {})
            if pa.get("overall"):
                overall.append("%s: %s" % (_ids_text(b.get("ids")), pa["overall"]))
        elif b.get("ran"):
            errors.append("%s: ACT's answer could not be read (%s)." % (_ids_text(b.get("ids")), pa.get("error") or "no JSON"))
        else:
            errors.append("%s not analyzed: %s" % (_ids_text(b.get("ids")), b.get("reason") or "ACT gave no answer."))
    out = {"parsed": parsed, "overall": " ".join(overall + errors), "overall_lines": overall + errors, "by_id": by_id,
           "error": " ".join(errors)}
    good = [(b.get("parsed") or {}) for b in bs if b.get("ran") and (b.get("parsed") or {}).get("parsed")]
    if any("causes" in p for p in good):    # the answers of causes, joined across batches (act_causes.merge: any order)
        # Codex: a batch of the older shape is turned into causes too, so its patterns are not "not explained"
        m = act_causes.merge([{"parsed": p.get("parsed"), "overall": p.get("overall"), "causes": p.get("causes"),
                               "noise": p.get("noise"), "noise_why": p.get("noise_why"), "errors": p.get("cause_errors")}
                              if "causes" in p else act_causes.from_records(p.get("by_id") or {}) for p in good])
        out.update(causes=m["causes"], noise=m["noise"], noise_why=m["noise_why"], cause_errors=m["errors"])
        out["by_id"].update(_records(m))   # Codex: each pattern's record from the merged cause - as its card says
    return out


def act_tiers_overall(parsed, tiers=None):
    """1.137.0, model tiers (plugins/action/site_act_ask.py): the smart model's verdict, written from the workers' answers
    (tiers.synth), becomes the analysis' overall; the batches' failures (act_batches_merge's error lines) stay after it.
    No verdict: the analysis as it was (the batches' own overall lines)."""
    p = dict(parsed or {})
    s = (tiers or {}).get("synth") if isinstance(tiers, dict) else None
    verdict = " ".join(str((s or {}).get("overall") or "").split()) if isinstance(s, dict) and s.get("ran") else ""
    if not verdict:
        return p
    err = str(p.get("error") or "")
    lines = list(p.get("overall_lines") or [])
    tail = []
    if err:
        for k in range(len(lines) + 1):
            if " ".join(lines[k:]) == err:
                tail = lines[k:]
                break
        else:
            tail = [err]
    p["overall"] = " ".join([verdict] + tail)
    if "overall_lines" in p:
        p["overall_lines"] = [verdict] + tail
    return p


def act_batches_reason(batches):
    """'' when ACT answered every batch, else why not, by batch ('P11-P15 not analyzed: ACT failed: ...');
    one batch: its own reason, as it was."""
    bs = batches or []
    bad = [b for b in bs if not b.get("ran")]
    if not bad:
        return ""
    if len(bs) == 1 or (len(bad) == len(bs) and len({b.get("reason") for b in bad}) == 1):     # one reason for all: said once
        return bad[0].get("reason") or ""
    return " ".join("%s not analyzed: %s" % (_ids_text(b.get("ids")), b.get("reason") or "ACT gave no answer.") for b in bad)


def _conf_status(c):
    if c is None:
        return ""
    return "ok" if c >= 80 else "warning" if c >= 50 else "critical"


def _conf_text(c):
    if c is None:
        return ""
    return "%d%% %s" % (c, "high" if c >= 80 else "medium" if c >= 50 else "low")


def vm_alarm_act_report(problems, parsed=None, opts=None):
    """The ACT analysis report (roles/site_email layout). opts: vcenter, hours, provider, model,
    ran (bool), reason (why ACT did not run or failed), raw (ACT's answer), not_analyzed (list), max_items."""
    ps, pa, o = problems or [], parsed or {}, opts or {}
    by = pa.get("by_id") or {}
    ran = bool(o.get("ran"))
    crit = sum(1 for p in ps if p["severity"] == "critical")
    warn = sum(1 for p in ps if p["severity"] == "warning")
    confs = [by[p["id"]]["confidence"] for p in ps if p["id"] in by and by[p["id"]]["confidence"] is not None]
    if not ran:
        title = "VMware alarms ACT analysis: ACT did not run - %d problem(s) not analyzed" % len(ps)
    elif not pa.get("parsed"):
        title = "VMware alarms ACT analysis: %d problem(s) - ACT's answer is below as text" % len(ps)
    else:
        title = "VMware alarms ACT analysis: likely causes and fixes for %d problem(s)" % len(ps)
    worst = _worst([p["severity"] for p in ps])
    status = "critical" if not ran else (worst if worst in ("critical", "warning") else "info")
    model = " ".join(x for x in (o.get("provider"), o.get("model")) if x)
    subtitle = ("ACT%s read vCenter %s's alarms and the events of the last %s h. Likely causes, not certain ones: check before "
                "you change anything." % (" (" + model + ")" if model else "", o.get("vcenter", ""), _hours(o.get("hours", 24))))
    if o.get("cache_note"):
        subtitle += " " + str(o["cache_note"])              # 1.136.0: answers from the report database's cache, and when
    summary = [{"label": "Problems", "value": len(ps)},
               {"label": "Critical", "value": crit, "status": "critical" if crit else "ok"},
               {"label": "Warning", "value": warn, "status": "warning" if warn else "ok"}]
    if ran and pa.get("parsed"):
        summary += [{"label": "High confidence (80+)", "value": sum(1 for c in confs if c >= 80), "status": "ok"},
                    {"label": "Medium (50-79)", "value": sum(1 for c in confs if 50 <= c < 80), "status": "warning"},
                    {"label": "Low (under 50)", "value": sum(1 for c in confs if c < 50), "status": "critical"}]
    sections = []
    if not ran:
        sections.append({"title": "Why ACT did not run", "status": "critical",
                         "lines": [o.get("reason") or "unknown", "The problems are listed below without an analysis."]})
    elif pa.get("parsed") and pa.get("overall"):
        sections.append({"title": "What to do first", "status": worst if worst in ("critical", "warning") else "",
                         "lines": pa.get("overall_lines") or [pa["overall"]]})     # asked in batches: a line per batch
    rows, rs, cs = [], [], []
    for p in ps:
        a = by.get(p["id"]) or {}
        c = a.get("confidence")
        rows.append([p["id"], _sev(p["severity"]), _obj(p), p["problem"] + (" - " + p["detail"] if p.get("detail") else ""),
                     a.get("cause") or ("" if not ran or not pa.get("parsed") else "ACT gave no answer for this one"),
                     a.get("evidence", ""), a.get("fix", ""), _conf_text(c)])
        rs.append(p["severity"] if p["severity"] in ("critical", "warning") else "")
        cs.append(["", p["severity"] if p["severity"] in ("critical", "warning", "info") else "", "", "", "", "", "", _conf_status(c)])
    sections.append({"title": "Likely causes and fixes" if ran and pa.get("parsed") else "Problems",
                     "columns": ["#", "Severity", "Object", "Problem", "Likely cause", "Evidence", "Fix", "Confidence"],
                     "rows": rows, "row_status": rs, "cell_status": cs,
                     "text": "Confidence: ACT's own estimate that the cause is right - green 80+ (the evidence shows it), "
                             "amber 50-79 (likely), red under 50 (a guess: check first)." if ran and pa.get("parsed") else ""})
    if ran and not pa.get("parsed"):
        sections.append({"title": "ACT's answer", "text": pa.get("error", ""),
                         "lines": [x for x in str(o.get("raw") or "").splitlines() if x.strip()] or ["(empty)"]})
    na = o.get("not_analyzed") or []
    if na:
        sections.append({"title": "Not analyzed (over the limit of %s, vm_alarm_act_max_items)" % o.get("max_items", 40),
                         "columns": ["Severity", "Object", "Problem"],
                         "rows": [[_sev(p["severity"]), _obj(p), p["problem"]] for p in na],
                         "row_status": [p["severity"] if p["severity"] in ("critical", "warning") else "" for p in na],
                         "cell_status": [[p["severity"] if p["severity"] in ("critical", "warning") else "", "", ""] for p in na]})
    for s in sections:
        if not s.get("text"):
            s.pop("text", None)
    return {"title": title, "status": status, "subtitle": subtitle, "summary": summary, "sections": sections,
            "footer": "ACT is an AI assistant: it read the evidence only, ran nothing and changed nothing. "
                      "Confidence is its own estimate."}


def vm_alarm_names(data):
    """Every name the evidence may contain (vCenter, datacenters, clusters, hosts and their short
    names, VMs): ACT replaces them with placeholders before anything reaches the model."""
    d = data or {}
    out = {d.get("vcenter", "")}
    for v in _vcs(d):
        out.update([v, _short(v), v.split(":")[0]])
    for h in d.get("hosts") or []:
        for k in ("name", "cluster", "datacenter"):
            out.add(h.get(k, ""))
        out.add(str(h.get("name", "")).split(".")[0])
    for x in (d.get("alarms") or []) + (d.get("config_issues") or []):
        for k in ("entity", "cluster", "datacenter"):
            out.add(x.get(k, ""))
    for e in d.get("events") or []:
        for k in ("host", "vm", "cluster", "datacenter"):
            out.add(e.get(k, ""))
    return sorted(n for n in out if n and len(str(n)) > 2 and "," not in str(n))


class FilterModule(object):
    def filters(self):
        return {"vm_alarm_groups": vm_alarm_groups, "vm_alarm_report": vm_alarm_report, "vm_alarm_history": vm_alarm_history,
                "vm_alarm_problems": vm_alarm_problems, "vm_alarm_evidence": vm_alarm_evidence,
                "vm_alarm_act_task": vm_alarm_act_task, "act_analysis_parse": act_analysis_parse, "act_answer_text": act_answer_text,
                "vm_alarm_act_report": vm_alarm_act_report, "vm_alarm_names": vm_alarm_names,
                "act_batches_merge": act_batches_merge, "act_batches_reason": act_batches_reason,
                "act_tiers_overall": act_tiers_overall}
