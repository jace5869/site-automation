"""Read-only Ticket insights. Each response sees one consistent report DB transaction."""
import bisect
import datetime as dt
import json
import math
import threading
import time
from collections import Counter, defaultdict, namedtuple
from contextlib import closing

import servicenow_insights_filters as report

Ticket = namedtuple("Ticket", "node kind priority opened done response resolution respond_h resolve_h came_back outcome")
FILTERS = {"type": "ticket_type", "priority": "priority", "state": "state_code", "category": "category"}
EMPTY = {"empty": "SA-PINS-01 · No full snapshot yet. Run ServiceNow - ticket insights in full mode with database reporting enabled."}


def freshness(end, zone, hours, now):
    when = report._t(end)
    return {"zone": zone, "read": when.astimezone(report._tz(zone)).strftime("%Y-%m-%d %H:%M") + " (" + zone + ")",
            "age": max(0, int((now - when).total_seconds() // 3600)),
            "stale": (now - when).total_seconds() > hours * 3600}


def figures(rows, a, b, now):
    flow = [t for t in rows if t.kind != "change"]
    done = [t for t in flow if report._in(t.done, a, b)]
    inc = [t for t in done if t.kind == "incident"]
    opened = Counter(t.kind for t in flow if report._in(t.opened, a, b))
    changes = Counter(t.outcome for t in rows if t.kind == "change" and report._in(t.done, a, b))

    def backlog(end):
        return sum(1 for t in flow if t.opened and t.opened <= end and (not t.done or t.done > end))

    def percentage(n, total):
        return report._r1(report._pct(n, total))

    out = {"incidents": opened["incident"], "requests": opened["request"], "opened": sum(opened.values()),
           "completed": len(done), "open": backlog(now), "backlog": backlog(b), "resolved": len(inc),
           "repeat": percentage(sum(t.came_back for t in inc), len(inc)),
           "outcomes": Counter(t.outcome or "Unclassified" for t in inc), "changes": changes,
           "success": percentage(changes["Successful"], sum(changes.values()))}
    for key in ("response", "resolution"):
        values = [getattr(t, key) for t in done if getattr(t, key) is not None]
        out[key] = percentage(sum(values), len(values))
        out[key + "_counts"] = [sum(values), len(values), len(done) - len(values)]
    for key in ("respond_h", "resolve_h"):
        values = sorted(getattr(t, key) for t in done if getattr(t, key) is not None)
        out[key] = report._r1(report._median(values))
        out[key + "_p90"] = report._r1(values[math.ceil(.9 * len(values)) - 1]) if values else None
    return out


def conditions(query, queue=False):
    clauses, args = [], []
    for key, column in FILTERS.items():
        values = query.get(key, [])
        if values:
            clauses.append(column + " IN (" + ",".join(["%s"] * len(values)) + ")")
            args.extend(values)
    sla = query.get("sla", [""])[0]
    if queue:
        clauses.append({"breached": "reasons LIKE %s", "due": "reasons LIKE %s",
                        "none": "sla_name=''"}.get(sla, "1=0" if sla else "1=1"))
        if sla in ("breached", "due"):
            args.append("%" + sla + "%")
    elif sla in ("due", "breached"):
        clauses.append("EXISTS (SELECT 1 FROM insights_queue q WHERE q.source=insights_ticket.source "
                       "AND q.number=insights_ticket.number AND q.reasons LIKE %s)")
        args.append("%" + sla + "%")
    elif sla:
        clauses.append({"met": "(response=1 OR resolution=1) AND COALESCE(response,1)=1 AND COALESCE(resolution,1)=1",
                        "missed": "(response=0 OR resolution=0)", "none": "response IS NULL AND resolution IS NULL"}.get(sla, "1=0"))
    return "".join(" AND " + c for c in clauses), args


def epoch(v):
    return int(report._t(v).timestamp()) if v else None


class Reader:
    def __init__(self, connect, hours=26, queue_hours=2, mark="%s"):
        self.connect, self.hours, self.queue_hours, self.mark = connect, hours, queue_hours, mark
        self.cache = {}
        self.lock = threading.Lock()

    def available(self):
        try:
            with closing(self.connect()) as conn:
                conn.cursor().execute("SELECT 1 FROM insights_org LIMIT 1")
            return True
        except Exception:
            return False

    def read(self, query):
        q = {k: [str(x)[:190] for x in v[:20]] for k, v in query.items()
             if k in (*FILTERS, "scope", "period", "sla", "cmp", "reason", "age", "left", "page", "group", "assignment", "hold", "sort") and v}
        try:
            with closing(self.connect()) as conn:
                return self.snapshot(conn.cursor(), q)
        except Exception as exc:
            if exc.args and exc.args[0] in (1054, 1146):
                return {"empty": "Ticket insights tables missing - see PORTAL_INSIGHTS.md SA-PINS-05"}
            raise

    def snapshot(self, cur, q):
        def fetch(sql, *args):
            cur.execute(sql.replace("%s", self.mark), args)
            return cur.fetchall()

        fields = "SELECT run_id,source,window_end,portal_meta,written_at FROM insights_run WHERE portal_meta IS NOT NULL "
        latest = fields + "AND period<>'queue' ORDER BY window_end DESC,run_id DESC LIMIT 1"
        full = fetch(latest)
        if not full:
            # Distinguish an empty deployment from a partially upgraded report database.
            fetch("SELECT t.portal_run FROM insights_ticket t, insights_org o, insights_queue q LIMIT 0")
            return EMPTY
        rid, source, end, raw, written = full[0]
        queue = fetch(fields + "AND source=%s ORDER BY window_end DESC,run_id DESC LIMIT 1", source)[0]
        key = (rid, written, queue[0], queue[4], json.dumps(q, sort_keys=True))
        with self.lock:
            hit = self.cache.get(key)
            if hit and hit[0] > time.monotonic():
                return hit[1]
        meta, qm = json.loads(raw), json.loads(queue[3])
        now = dt.datetime.now(report.UTC)
        result = {"full": freshness(end, meta["zone"], self.hours, now),
                  "queue": freshness(queue[2], qm["zone"], self.queue_hours, now), "risk": bool(qm["risk"]),
                  "hops": qm["hops"], "repeat": meta["repeat"], "periods": meta["periods"]}
        one = lambda k, default="": q.get(k, [default])[0]  # noqa: E731
        period = next((p for p in meta["periods"] if p["name"] == one("period", "all")), meta["periods"][0])
        a, b = period["a"], period["b"]
        end = epoch(end)
        org = fetch("SELECT node_id,label,parent,report_node FROM insights_org WHERE run_id=%s ORDER BY depth,label", rid)
        paths, counts, keys = {}, Counter(), {}
        for node, label, parent, report_node in org:
            paths[node] = paths.get(parent, []) + [node]
            keys[node] = report_node
        scope = one("scope") if one("scope") in paths else "all"
        result.update(scope=scope, period=period)
        choices = fetch("SELECT DISTINCT state_code,category FROM insights_ticket WHERE portal_run=%s", rid)
        result["states"], result["categories"] = [sorted({r[i] for r in choices if r[i]}) for i in range(2)]
        where, args = conditions(q)
        tickets = fetch("SELECT node_id,ticket_type,priority,snapshot_open,snapshot_done,response,resolution,"
                        "respond_h,resolve_h,came_back,outcome FROM insights_ticket WHERE portal_run=%s" + where, rid, *args)
        rows, teams, priorities = [], defaultdict(list), defaultdict(list)
        for node, kind, pri, op, done, *values in tickets:
            path = paths.get(node, ["all"])
            if kind != "change":
                counts.update(path)
            if scope in path:
                t = Ticket(node, kind, pri, epoch(op), epoch(done), *values)
                rows.append(t)
                priorities[str(pri or "?")].append(t)
                if path[-1] != scope:
                    teams[path[path.index(scope) + 1]].append(t)
        result["org"] = [[n, label, parent, counts[n]] for n, label, parent, _ in org]
        result["figures"] = figures(rows, a, b, end)
        result["teams"] = {k: figures(v, a, b, end) for k, v in teams.items()}
        result["priorities"] = {k: figures(v, a, b, end) for k, v in priorities.items()}
        if period["ca"] and one("cmp") != "none":
            result["prior"] = figures(rows, period["ca"], period["cb"], period["cb"])
        for node, team in result["teams"].items():
            flow = [t for t in teams[node] if t.kind != "change" and t.opened]
            team["over30"] = sum(t.opened < end - 30 * 86400 and (not t.done or t.done > end) for t in flow)
            if "prior" in result:
                team["delta"] = team["opened"] - sum(report._in(t.opened, period["ca"], period["cb"]) for t in flow)
        tz = report._tz(meta["zone"])
        stamp = lambda t: dt.datetime.fromtimestamp(t, tz)  # noqa: E731
        result["trend"] = []
        opened = sorted(t.opened for t in rows if t.kind != "change" and t.opened)
        done = sorted(t.done for t in rows if t.kind != "change" and t.done)
        for start in report._weeks(stamp(a), stamp(b), tz):
            stop = min(start + dt.timedelta(days=7), stamp(b))
            start = max(start.astimezone(tz), stamp(a))
            lo, hi = int(start.timestamp()), int(stop.timestamp())
            arrivals, completions = [bisect.bisect_left(series, hi) - bisect.bisect_left(series, lo) for series in (opened, done)]
            backlog = bisect.bisect_right(opened, hi) - bisect.bisect_right(done, hi)
            result["trend"].append([start.strftime("%d %b"), arrivals, completions, backlog])
        history = {}
        if not where:
            hist = fetch("SELECT r.month,f.metric,f.value FROM insights_v_month_run r JOIN insights_figure f ON f.run_id=r.run_id "
                         "WHERE r.source=%s AND r.period='month' AND f.node=%s AND f.variant='' AND f.label='' "
                         "AND f.metric IN ('response_met_pct','sla_met_pct') AND r.month<=%s ORDER BY r.month DESC LIMIT 24",
                         source, keys[scope], stamp(b - 1).strftime("%Y-%m"))
            history = {(mo, metric): value for mo, metric, value in hist}
        result["history"] = []
        for i in range(-11, 1):
            month = report._month(stamp(b - 1), i)
            lo, hi = [int(report._midnight(report._month(month, j), tz).timestamp()) for j in (0, 1)]
            name = month.strftime("%Y-%m")
            f = {}
            if lo >= min(p["ca"] or p["a"] for p in meta["periods"]) and not any(mo == name for mo, _ in history):
                month_rows = [t for t in rows if report._in(t.done, lo, min(b, hi))]
                f = figures(month_rows, lo, min(b, hi), end)
            result["history"].append([name, history.get((name, "response_met_pct"), f.get("response")),
                                      history.get((name, "sla_met_pct"), f.get("resolution"))])
        where, args = conditions(q, True)
        details = "last_update,hold_reason" if qm.get("queue_details") else "NULL,NULL"
        order = {"age": "age_days DESC", "priority": "priority IS NULL,priority", "updated": "last_update IS NULL,last_update",
                 "ticket": "number", "sla": "sla_name", "reason": "reasons"}
        if not qm.get("queue_details"):
            del order["updated"]
        sort = order.get(one("sort"), "left_h IS NULL,left_h")
        queue_rows = fetch("SELECT node_id,number,priority,reasons,sla_name,pct,left_h,age_days,link,excerpt,assignee," + details + " "
                           "FROM insights_queue WHERE source=%s AND run_id=%s" + where +
                           " ORDER BY " + sort + ",priority,age_days DESC,number", source, queue[0], *args)
        reasons, matches, holds = Counter(), [], set()
        ages = defaultdict(lambda: [0] * 6)
        zone = report._tz(qm["zone"])
        for row in queue_rows:
            if scope not in paths.get(row[0], ["all"]):
                continue
            why = row[3].split(",")
            reasons.update(why)
            for reason in why:
                ages[reason][min(5, row[7] // 7)] += 1
            if row[12]:
                holds.add(row[12])
            if one("hold") and row[12] != one("hold"):
                continue
            if one("assignment") and one("assignment") != ("unassigned" if "unassigned" in why else "assigned"):
                continue
            if one("reason") and one("reason") not in why:
                continue
            if one("group") and row[0] != one("group"):
                continue
            if one("age") in ("5", "10", "30") and row[7] < int(one("age")):
                continue
            if one("left") in ("1", "4", "24") and (row[6] is None or row[6] > int(one("left"))):
                continue
            matches.append(row)
        if one("sort") == "group":
            labels = {node: name.casefold() for node, name, _, _ in org}
            matches.sort(key=lambda row: [labels[k] for k in paths.get(row[0], [])])
        page = min((len(matches) - 1) // 25 + 1, int(one("page")) if one("page").isdecimal() else 1)
        page = max(1, page)
        page_rows = []
        for row in matches[(page - 1) * 25:page * 25]:
            updated = report._t(row[11])
            page_rows.append([*row[:11], updated.astimezone(zone).strftime("%Y-%m-%d %H:%M") if updated else None, row[12]])
        result.update(ages=ages, holds=sorted(holds), reasons=reasons, total=len(matches), page=page, rows=page_rows)
        with self.lock:
            if len(self.cache) >= 32:
                self.cache.pop(next(iter(self.cache)))
            self.cache[key] = (time.monotonic() + 60, result)
        return result
