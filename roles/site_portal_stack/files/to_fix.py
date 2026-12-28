"""Read-only portal lists. One build per person per 45 seconds. Warm calls
and summary counts cost zero data reads. Cold: one unified_jobs batch for
the person's launches (none without jobs), one shared Insights queue SELECT
per 45 seconds when allowed. Reports are local. Ops uses the scoped collector
snapshot, never a new vCenter or ONTAP read. Scheduled runs use two shared
paged AAP lists per five minutes (1-10 calls each, no per-template reads). Normal portal policy refreshes are unchanged.
"""
import json
import os
import re
import statistics
import threading
import time
from contextlib import closing
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import site_disks
from site_portal_filters import host_usable
from job_groups import for_action, local, timestamp

LABELS = dict(ops="VI & NetApp", reports="Reports", findings="Findings", tickets="Ticket insights", jobs="My jobs")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,252}")
RENEW = {"cert_linux": "Certificate renewal - CSRs", "cert_windows": "Windows certificate renewal - CSRs",
         "cert_vmware": "VMware - certificate renewal"}


class Cache:
    """One builder per key. A failed read also waits its turn before retrying."""
    def __init__(self, seconds):
        self.seconds = seconds
        self.condition = threading.Condition()
        self.busy = set()
        self.values = {}

    def peek(self, key, max_age=900):
        with self.condition:
            hit = self.values.get(key)
            return hit[1] if hit and time.monotonic() - hit[0] < max_age else None

    def drop(self, key, value):
        """Forget this answer, not a newer one another request has already built."""
        with self.condition:
            hit = self.values.get(key)
            if hit and hit[1] is value:
                del self.values[key]

    def get(self, key, build):
        with self.condition:
            self.condition.wait_for(lambda: key not in self.busy)
            hit = self.values.get(key)
            if hit and time.monotonic() - hit[0] < self.seconds:
                if hit[1] is None:
                    raise ValueError("Read unavailable")
                return hit[1]
            self.busy.add(key)
        value = None
        try:
            value = build()
            return value
        finally:
            with self.condition:
                self.values[key] = (time.monotonic(), value)
                if len(self.values) > 500:
                    cutoff = time.monotonic() - self.seconds
                    self.values = {k: v for k, v in self.values.items() if v[0] > cutoff}
                self.busy.remove(key)
                self.condition.notify_all()


def button(label, href, action=None):
    return dict(label=label, href=href, group=for_action(action) if action else None,
                approval=bool(action and action.get("approval")))


def form(base, action, label, values):
    return button(label, base + "actions/" + action["name"] + ("?" + urlencode(values) if values else ""), action)


def targeted(base, actions, template, host, area="overview"):
    """Never pass a pick's short display name as a survey answer."""
    if not host_usable(host):
        return []
    matches = [a for a in actions.values() if a["aap"]["name"] == template]
    if len(matches) != 1:
        return []
    a = matches[0]
    fields, limit = a.get("vars", {}), a.get("limit_from")
    label = "Renew"
    if template == RENEW["cert_vmware"]:
        q = "vmware_cert_request_for"
        if q not in fields:
            # Stock renewal has no Limit and processes every due certificate.
            return [form(base, a, "Renew all due VMware certificates", {})]
        choices = [s for s in fields[q].get("values", []) if s == host or
                   re.fullmatch(r".+ / .+ / " + re.escape(host) + r"(?: \(expires [^()]+\))?", s)]
        return [form(base, a, label, {q: choices[0]})] if len(choices) == 1 else []
    if not limit or fields.get(limit, {}).get("kind") not in ("hosts", "inventory_host"):
        return []
    values = {limit: host}
    if template.casefold().endswith("troubleshoot"):
        if template == "Windows troubleshoot" and "ts_area" not in fields:
            return [form(base, a, "Troubleshoot " + host, values)]
        choices = fields.get("ts_area", {}).get("values", [])
        if area not in choices:
            area = "overview"
        if area not in choices:
            return []
        values["ts_area"] = area
        label = "Troubleshoot " + host
    return [form(base, a, label, values)]


def commands(kind, name):
    if not NAME.fullmatch(name):
        return []
    table = {"host_load": ("PowerCLI", "Get-VMHost -Name '%s' | Select-Object Name,CpuUsageMhz,MemoryUsageGB"),
             "host_down": ("PowerCLI", "Get-VMHost -Name '%s' | Select-Object Name,ConnectionState"),
             "disk_full": ("RHEL", "df -h"), "disk_inodes": ("RHEL", "df -i"),
             "cert": ("RHEL", "openssl s_client -connect '%s:443' -servername '%s' </dev/null | openssl x509 -noout -dates")}
    if kind not in table:
        return []
    system, pattern = table[kind]
    return [dict(label="Check " + name, os=system, text=pattern.replace("%s", name), changes=False)]


def item(key, ident, sev, title, where, href, since, problem, step, buttons=(), **extra):
    row = dict(id=key + ":" + str(ident), kind=key if key == "ops" else key[:-1], sev=sev, title=title, where=where,
               source=dict(label=LABELS[key], href=href), ticket="", problem=problem,
               next=[step] if step else [], commands=[], buttons=list(buttons), by_hand="", age="",
               quiet=sev == "info", _since=timestamp(since))
    row.update(extra)
    return row


def build(providers, now):
    """Only granted providers are passed. Never publish partial rows of a failed source."""
    sources, rows = [], []
    for key, read in providers.items():
        try:
            lines = list(read())
            if any(row["sev"] not in ("crit", "warn", "info") for row in lines):
                raise ValueError("Invalid severity")
            rows.extend(lines)
            why = ""
        except Exception:
            why = "Try again later."              # the panel line already names the source: "<label> could not be read - <why>"
        sources.append(dict(key=key, label=LABELS[key], ok=not why, why=why))
    linked = {x["ticket"] for x in rows if x["kind"] != "ticket" and x["ticket"]}
    seen, items, hosts = set(), [], {}
    for row in sorted(rows, key=lambda x: (("crit", "warn", "info").index(x["sev"]), x["_since"] or now, x["id"])):
        if row["id"] in seen or (row["kind"] == "ticket" and row["ticket"] in linked):
            continue
        seen.add(row["id"])
        r = row.copy()
        since = r.pop("_since")
        host = r.pop("_host", "")
        if host:
            hosts.setdefault(host, []).append(r)
        if since and not r["age"]:
            minutes = max(0, int((now - since) / 60))
            r["age"] = "%dd" % (minutes // 1440) if minutes >= 1440 else "%dh" % (minutes // 60) if minutes >= 60 else "%dm" % minutes
        items.append(r)
    quiet = sum(i["quiet"] for i in items)
    by = {}
    for i in items:
        if not i["quiet"]:
            key = i["id"].partition(":")[0]
            by[key] = by.get(key, 0) + 1
    return dict(at=local(now, "%H:%M"), n=len(items) - quiet, by=by, crit=sum(i["sev"] == "crit" and not i["quiet"] for i in items),
                items=items, quiet=quiet, sources=sources), hosts


def ops(doc, base, actions):
    for cause in doc["causes"]:
        name = cause["obj_name"]
        kind = cause["kind"]
        host = name if cause["obj_kind"] in ("host", "vcenter", "vm") else ""
        buttons = targeted(base, actions, RENEW["cert_vmware"], host) if kind == "cert" else []
        for field, label in (("expand_href", "Expand"), ("snapshots_href", "NetApp snapshots")):
            if cause.get(field):
                action = actions.get(urlsplit(cause[field]).path.rsplit("/", 1)[-1])
                buttons.append(button(label, cause[field], action))
        yield item("ops", cause["id"], cause["sev"], cause["title"], cause["where"], base + "ops?" + urlencode({"q": name}),
                   cause["since"], cause["impact"].get("text") or cause["title"], cause["next"], buttons,
                   _host=host, age=cause["age"], kind="cert" if kind == "cert" else "ops", commands=commands(kind, name))


def troubleshoot(base, actions, title, group, target):
    area = next((s for s in ("disk", "service", "network", "fapolicyd", "login", "selinux", "performance")
                 if s in title.casefold()), "overview")
    template = "Windows troubleshoot" if group["key"] == "windows" else "Troubleshoot"
    return targeted(base, actions, template, target, area)


def jobs(rows, base, actions, now):
    resolved = set()
    for row in rows:  # portal launch log, newest first
        since, target = timestamp(row["started"]), row["target"]
        key = (row["action"], target)
        if not since or not 0 <= now - since <= 3 * 86400 or key in resolved:
            continue
        if row["status"] == "successful":
            resolved.add(key)
        if row["status"] not in ("error", "failed"):
            continue
        resolved.add(key)
        buttons = troubleshoot(base, actions, row["title"], row["group"], target)
        yield item("jobs", row["id"], "warn", row["title"], target, base + "jobs/" + str(row["id"]), since,
                   "Run failed", "Read the failed step and its output.", buttons, _host=target)


def queue(connect):
    # Same source and latest published queue as insights_page.Reader.snapshot.
    with closing(connect()) as conn, closing(conn.cursor()) as cur:
        cur.execute("""SELECT q.number,q.priority,q.reasons,q.left_h,q.age_days,q.excerpt,q.assignee
            FROM insights_queue q JOIN (
                SELECT source,run_id FROM insights_run WHERE portal_meta IS NOT NULL AND source=(
                    SELECT source FROM insights_run WHERE portal_meta IS NOT NULL AND period<>'queue'
                    ORDER BY window_end DESC,run_id DESC LIMIT 1)
                ORDER BY window_end DESC,run_id DESC LIMIT 1
            ) r ON q.source=r.source AND q.run_id=r.run_id ORDER BY q.left_h,q.number""")
        return [dict(number=n, priority=p, reasons=r, left=h, age=d, title=t or n, assignee=a) for n, p, r, h, d, t, a in cur.fetchall()]


def tickets(rows, cn, base):
    for t in rows:
        if not cn or (t["assignee"] or "").casefold() != cn.casefold():
            continue
        breached = "breached" in t["reasons"]
        if not breached and "due" not in t["reasons"]:
            continue
        yield item("tickets", t["number"], "crit" if breached else "warn", t["title"], t["number"], base + "insights",
                   None, "Past due" if breached else "Due soon", "Check the deadline in Ticket insights.",
                   ticket=t["number"], age="%sd" % (t["age"] or 0))


def reports(root, base, allowed):
    """Read the publisher's newest pages. Match the trend and 26-hour floor
    in site_report_web.due_hours. Pass canonical paths through the page gate."""
    root = os.path.realpath(root)
    with open(os.path.join(root, "index.json"), encoding="utf-8") as f:
        index = json.load(f)
    for r in index["reports"]:
        rel = r.get("latest") or r.get("page") or ""
        if not rel.endswith((".html", ".htm")) or rel.startswith("/") or ".." in rel.split("/"):
            continue
        path = os.path.join(root, rel)
        if os.path.realpath(path) != path or not allowed(root, rel, index):
            continue
        trend = r.get("trend") or []
        dates = sorted(t for t in (timestamp(x.get("when")) for x in trend) if t)
        gaps = [b-a for a, b in zip(dates, dates[1:]) if b > a]
        mid = statistics.median(gaps) if gaps else 0
        expected = bool(trend and trend[0].get("launch") == "scheduled") or (
            len(gaps) >= 5 and all(abs(g-mid) <= mid * .25 for g in gaps))
        when = timestamp(r.get("when"))
        due = when + 3600 * round(max(26, mid/1800)) if when and mid and expected else None
        counts = [x.get("counts") for x in trend[:2]]
        worse = len(counts) == 2 and all(counts) and counts[0].get("critical", 0) > counts[1].get("critical", 0)
        yield dict(name=r["name"], title=r.get("title") or r["name"], href=base + "reports/" + quote(rel),
                   path=os.path.splitext(path)[0] + ".json", job=str(r.get("job") or ""), when=when,
                   expected=expected, due=due, worse=worse or r.get("status") == "unknown")


def changes(reports, now):
    for r in reports:
        late = r["due"] and r["due"] < now
        if late or r["worse"]:
            yield item("reports", r["href"], "warn", r["name"], r["title"], r["href"], r["when"],
                       "Report is late" if late else "More critical findings or a check missed",
                       "Open the latest report.", quiet=not late)


def filtered_server(server, policy, quiet_storage=()):
    """Only explicit full inventory keys can identify a suppressed finding.
    Finding text, host names and report-specific IDs are never storage keys.
    """
    keep = []
    host = server["host"]
    for f in server["findings"]:
        key = (f.get("storage_kind"), f.get("storage_id"))
        if key == (None, None):
            key = (f.get("obj_kind"), f.get("obj_id"))
        if all(isinstance(part, str) for part in key) and key in quiet_storage:
            continue
        if policy.finding(host, f):
            continue
        if not f.get("id"):
            ids = [fid for b in f.get("buttons") or [] for fid in
                   parse_qs(urlsplit(b.get("url", "")).query, max_num_fields=10).get("finding_id", [])]
            if any(policy.finding(host, dict(f, id=fid)) for fid in ids):
                continue
        keep.append(f)
    if len(keep) == len(server["findings"]):
        return server
    if server.get("status") in ("critical", "warning") and not server.get("capped_total"):
        worst = next((f for level in ("critical", "warning", "low", "info")
                      for f in keep if f.get("severity") == level), {})
        status = worst.get("severity", "ok")
        server = dict(server, status=status, status_label=status.upper(), worst=worst.get("title", ""))
    return dict(server, findings=keep)


def servers(reports, skipped=None, opts=None, quiet_storage=()):
    """skipped collects the reports whose data file is gone or belongs to another run: they were not checked."""
    policy = site_disks.Policy(opts)
    skipped = [] if skipped is None else skipped
    for r in sorted(reports, key=lambda r: r["when"] or 0, reverse=True):
        if not os.path.isfile(r["path"]) or os.path.realpath(r["path"]) != r["path"]:
            skipped.append(r["name"])
            continue
        with open(r["path"], encoding="utf-8") as f:
            data = json.load(f)
        if (r["job"] and str(data.get("job")) != r["job"]) or (data.get("template") and data["template"] != r["name"]):
            skipped.append(r["name"])
            continue
        for section in data["report"].get("sections", []):
            if section.get("server_view"):
                for s in section["servers"]:
                    yield r, filtered_server(s, policy, quiet_storage)
            elif section.get("buttons") and {"Host", "Finding", "Severity"}.issubset(section.get("columns", [])):
                # Compact action tables (including STIG drift) have one button list per row.
                for cells, buttons in zip(section["rows"], section["buttons"]):
                    if buttons:
                        row = dict(zip(section["columns"], cells))
                        finding = dict(title=row["Finding"], severity=row["Severity"].lower(), buttons=buttons)
                        yield r, filtered_server(dict(host=row["Host"], findings=[finding]), policy)


def findings(servers, base, actions, aliases, insights):
    for report, server in servers:
        host = server["host"]
        if not NAME.fullmatch(host):
            continue
        for f in server["findings"]:
            sev = {"critical": "crit", "warning": "warn", "info": "info", "low": "info"}.get(f["severity"])
            if not sev:
                continue
            cert = f.get("id", "").startswith(("cert:", "certs:"))
            manual = f.get("evidence", "") if cert and f.get("evidence", "").startswith("Renewed by hand") else ""
            buttons = []
            ident = f.get("id") or f["title"]
            for b in f.get("buttons") or ():
                # Never relay URLs or extra variables supplied by a report.
                key = b.get("action")
                q = parse_qs(urlsplit(b.get("url", "")).query, max_num_fields=10)
                fid = q.get("finding_id", [""])[0]
                kind = fid.partition(":")[0]
                if (q.get("target") != [host] or q.get("report_job") != [report["job"]] or not report["job"].isdigit()
                        or not re.fullmatch(r"[a-z0-9_]+:[A-Za-z0-9_.:/@-]{1,180}", fid)
                        or not fid.startswith(kind + ":" + host + ":")):
                    continue
                if key in aliases and kind == "cert" and not manual:
                    cert = True
                    buttons.extend(targeted(base, actions, aliases[key], host))
                    ident = fid
                    continue
                a = actions.get(key)
                if not a or not (kind in a.get("kinds", ()) or "any" in a.get("kinds", ())):
                    continue
                ident = fid
                buttons.append(form(base, a, a.get("button") or a["title"],
                                    dict(target=host, finding_id=fid, report_job=report["job"])))
            if buttons or manual:
                yield item("findings", host + ":" + ident, sev, f["title"], host, report["href"], report["when"],
                           f["title"], manual or f.get("fix") or "Open the finding and check its evidence.", buttons,
                           kind="cert" if cert else "finding", _host=host, by_hand=manual,
                           ticket=f.get("ticket", "") if insights else "", commands=commands(ident.partition(":")[0], host))


def snapshot(base, cn, actions, aliases, readers, now, opts=None):
    """Keep only headline data for the host sheet, never cache whole reports or ops documents."""
    data = {}
    incomplete, notes = set(), {}
    quiet_storage = set()
    providers = {}
    if "ops" in readers:
        def read_ops():
            doc = readers["ops"]()
            rows = list(ops(doc, base, actions))
            quiet_storage.update(doc.get("_quiet_storage", ()))
            kept = doc.get("hx", {}).get("n", {}).get("critKept", 0)
            if kept > 0:
                notes["ops"] = "%d critical storage %s hidden or ignored on VI & NetApp and not listed here." % (
                    kept, "object is" if kept == 1 else "objects are")
            if (doc.get("verdict") or {}).get("incomplete") or "read" in doc and (not doc["read"].get("total") or doc["read"].get("not_read")):
                incomplete.add("ops")
            data["ops"] = {h["name"]: (h.get("sev"), h.get("state")) for vc in doc.get("vcenters", []) for c in vc.get("clusters", [])
                           for h in c.get("hosts", [])}
            return rows
        providers["ops"] = read_ops
    if "reports" in readers:
        def read_reports():
            data["reports"] = list(readers["reports"]())
            return changes(data["reports"], now)

        def read_findings():
            if "reports" not in data:
                return []
            def capture():
                for r, server in servers(data["reports"], skipped, opts, quiet_storage):
                    data["published"] = True
                    if "status" in server and re.search("health|patch", r["name"], re.I):
                        headlines.append((r, {k: server.get(k) for k in ("host", "status", "worst", "status_label")}))
                    yield r, server
            headlines, skipped = [], []
            rows = list(findings(capture(), base, actions, aliases, "tickets" in readers))
            data["servers"] = headlines
            if skipped:
                incomplete.add("findings")
            return rows
        providers.update(reports=read_reports, findings=read_findings)
    if "tickets" in readers:
        def read_tickets():
            listed = readers["tickets"]()
            if listed and not any(t["assignee"] for t in listed):
                notes["tickets"] = "Your tickets are not listed: the queue carries no assignee names (servicenow_insights_portal_queue_assignee)."
            rows = list(tickets(listed, cn, base))
            data["tickets"] = True
            return rows
        providers["tickets"] = read_tickets
    if "jobs" in readers:
        def read_jobs():
            rows = readers["jobs"]()
            if any(j["status"] == "unknown" and now - (timestamp(j["started"]) or now) <= 3 * 86400 for j in rows):
                incomplete.add("jobs")
            data["jobs"] = rows
            return jobs(rows, base, actions, now)
        providers["jobs"] = read_jobs
    answer, hosts = build(providers, now)
    if not data.pop("published", False):
        answer["sources"] = [s for s in answer["sources"] if s["key"] != "findings" or not s["ok"] or "findings" in incomplete]
    for source in answer["sources"]:
        source["note"] = notes.get(source["key"], "") if source["ok"] else ""
        if source["ok"] and source["key"] in incomplete:
            source.update(ok=False, why="Some readings are missing. Try again later.")
    return answer, hosts, data
