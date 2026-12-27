"""Presentation groups and scheduled runs. No access decisions or controller reads here."""
import datetime as dt
import re
from site_time import zone

import site_portal_filters as rules

GROUPS = (("linux", "Linux"), ("windows", "Windows"), ("stig", "STIG"), ("storage", "VI & storage"),
          ("certs", "Certificates"), ("network", "Network"), ("tickets", "Tickets"), ("act", "ACT"),
          ("admin", "Admin"), ("other", "Other"))
LABELS = dict(GROUPS)
AREAS = {label.casefold(): key for key, label in GROUPS}
AREAS.update({"active directory": "windows", "vmware": "storage", "horizon": "storage",
              "netapp": "storage", "tickets & incidents": "tickets"})
LINUX = (("Patching", "patch|update|dnf|yum"), ("Disks", "disk|filesystem|mount|lvm|volume"),
         ("Services", "service|systemd|podman|container"), ("Checks", "health|check|report|audit|troubleshoot"))
ZONE = zone("Europe/Berlin")[0]


def credential_area(credentials):
    if isinstance(credentials, dict):
        credentials = credentials.get("results")
    for item in credentials or ():
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "").lower()
        text = " ".join(str(item.get(k, "")) for k in ("name", "credential_type_name")).lower()
        if kind == "vmware" or "vcenter" in text:
            return "VMware"
        if kind in ("ssh", "machine", "winrm") and re.search(r"windows|winrm|kerberos", text + " " + kind):
            return "Windows"
    return ""


def group(name, area="", origin="", credentials=()):
    if not area:
        area, origin = rules.area_for(name)
    if not area:
        area = credential_area(credentials)
        origin = "credential" if area else "none"
    key = AREAS.get(area.casefold(), "other")
    sub = ""
    if key == "linux":
        sub = next((s for s, pattern in LINUX if re.search(pattern, name, re.I)), "")
    elif key == "certs":
        sub = next((p for p in ("Windows", "VMware", "Horizon", "NetApp", "Linux", "Network", "PKI") if p.lower() in name.lower()), "")
        if not sub and name.startswith("Certificate "):
            sub = "Linux"
    elif area.casefold() in ("active directory", "vmware", "horizon", "netapp") or key == "other":
        sub = area
    return {"key": key, "label": LABELS[key], "sub": sub, "from": origin or "catalog"}


def for_action(action, fallback=""):
    a = action or {}
    name = (a.get("aap") or {}).get("name") or fallback or a.get("title", "")
    return group(name, a.get("area") or "", a.get("area_from") or "")


def timestamp(value):
    if isinstance(value, (int, float)):
        return value
    if value:
        try:
            d = dt.datetime.fromisoformat(str(value).replace(" UTC", "+00:00").replace("Z", "+00:00"))
            return (d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)).timestamp()
        except (ValueError, OverflowError, OSError):
            pass
    return None


def local(value, fmt="%Y-%m-%d %H:%M"):
    t = timestamp(value)
    if t is None:
        return ""
    if ZONE:
        return dt.datetime.fromtimestamp(t, ZONE).strftime(fmt)
    # Python 3.8 images lack zoneinfo. Modern Berlin changes at 01:00 UTC
    # on the last Sundays of March and October.
    utc = dt.datetime.fromtimestamp(t, dt.timezone.utc)
    def change(month):
        end = dt.datetime(utc.year, month, 31, 1, tzinfo=dt.timezone.utc)
        return end - dt.timedelta(days=(end.weekday() + 1) % 7)
    return (utc + dt.timedelta(hours=2 if change(3) <= utc < change(10) else 1)).strftime(fmt)


def schedule_plan(row, now):
    """AAP advances next_run even when a run is missed. Recover the previous slot
    for simple recurrences only, in the schedule's own timezone (including DST)."""
    rule = row.get("rrule") or ""
    parts = dict(re.findall(r"([A-Z]+)=([^;\s]+)", rule))
    freq = parts.get("FREQ", "")
    step = int(parts.get("INTERVAL", "1")) if parts.get("INTERVAL", "1").isdigit() else 0
    nxt = timestamp(row.get("next_run"))
    due = timestamp(row.get("expected_run"))
    plan = row.get("name") or "Scheduled run"
    if nxt and nxt <= now:
        due = nxt
    elif freq in ("DAILY", "WEEKLY", "HOURLY", "MINUTELY") and 0 < step <= 10000 and nxt:
        tz = zone(parts.get("TZID", "UTC").split(":")[0])[0] or dt.timezone.utc
        end = dt.datetime.fromtimestamp(nxt, tz)
        previous = end - dt.timedelta(**{dict(DAILY="days", WEEKLY="weeks", HOURLY="hours", MINUTELY="minutes")[freq]: step})
        days = parts.get("BYDAY", "").split(",")
        if freq == "WEEKLY" and len(days) > 1 and step == 1:
            previous = next((end - dt.timedelta(days=i) for i in range(1, 8)
                             if (end - dt.timedelta(days=i)).strftime("%a")[:2].upper() in days), previous)
        simple = "BYDAY" not in parts or freq == "WEEKLY" and (step == 1 or len(days) == 1)
        if simple and not due and not any(k.startswith("BY") and k != "BYDAY" for k in parts) and "EXDATE" not in rule:
            due = previous.timestamp()
            # Judge the last slot past the 30 minutes of grace, else a run every 15 minutes is never late.
            while freq in ("HOURLY", "MINUTELY") and now - due <= 1800:
                due -= step * dict(HOURLY=3600, MINUTELY=60)[freq]
        if freq == "DAILY" and step == 1 and "BYDAY" not in parts:
            plan = "daily at " + local(nxt, "%H:%M")
    if due and due < max(timestamp(row.get(k)) or 0 for k in ("created", "dtstart")):
        due = None
    return plan, due


def scheduled(schedules, runs, allowed, reports, now, duration, cutoff=None):
    """allowed is keyed by exact AAP id and name, after View/Run checks.
    Cached controller answers are never themselves returned to a caller."""
    latest = {}
    for run in runs:
        sid = run.get("schedule") or ((run.get("summary_fields") or {}).get("schedule") or {}).get("id")
        if sid and run.get("launch_type") == "scheduled":
            latest.setdefault((sid, run.get("name")), run)
    out = []
    incomplete = False
    for row in schedules:
        tid = row.get("unified_job_template")
        template = (row.get("summary_fields") or {}).get("unified_job_template") or {}
        name = template.get("name")
        card = allowed.get((tid, name))
        if not card or template.get("id", tid) != tid:
            continue
        run = latest.get((row["id"], name)) or {}
        if run.get("unified_job_template", tid) != tid:
            run = {}
        last = None
        started = run.get("started") or run.get("created")
        if run:
            last = dict(id=run["id"], status=run.get("status", ""), when=local(started), took=duration(run.get("elapsed")))
        report = reports.get(name) or {}
        enabled = row.get("enabled") is True
        plan, expected = schedule_plan(row, now)
        if cutoff and not run:
            incomplete = True
            if expected and expected < cutoff:
                expected = None
        late = (bool(expected and now - expected > 1800 and (timestamp(started) or 0) < expected)
                if enabled else bool(report.get("expected")))
        out.append(dict(template=name, group=card["group"], plan=plan, last=last, next=local(row.get("next_run")),
                        late=late, enabled=enabled, report=report.get("href", ""), run=card["run"]))
    return dict(at=local(now, "%H:%M"), tz="Europe/Berlin", items=out,
                why="Some schedules have no run in the most recent 2,000 scheduled jobs." if incomplete else "")
