"""Read-only Ticket insights. Each response sees one consistent report DB transaction."""
import datetime as dt
import json
import threading
import time
from collections import Counter, defaultdict
from contextlib import closing

import servicenow_insights_filters as report
import site_report_db

FILTERS = {"type": "ticket_type", "priority": "priority", "state": "state_code", "category": "category"}
EMPTY = {"empty": "SA-PINS-01 · No full snapshot yet. Run ServiceNow - ticket insights in full mode with database reporting enabled."}


def freshness(end, zone, hours, now):
    when = report._t(end)
    return {"zone": zone, "read": when.astimezone(report._tz(zone)).strftime("%Y-%m-%d %H:%M") + " (" + zone + ")",
            "age": max(0, int((now - when).total_seconds() // 3600)),
            "stale": (now - when).total_seconds() > hours * 3600}


def sql_time(seconds):
    return dt.datetime.fromtimestamp(seconds, report.UTC).strftime("%Y-%m-%d %H:%M:%S")


def percentage(n, total):
    return report._r1(report._pct(int(n), int(total)))


def summaries(fetch, rid, scope, where, args, a, b, end, compare=None, breakdown=True):
    # Rank measured times within each drill-down. NULLs sort last and never enter
    # either percentile. Twice the rank avoids dialect-specific integer division.
    spans = [a, b, end, end - 30 * 86400, *(compare or (a, a))]
    params = [*map(sql_time, spans), rid, scope, rid, rid, *args]
    # Carry the first child of the selected scope down to each assignment group.
    slices = """WITH RECURSIVE bounds AS (SELECT %s lo, %s hi, %s asof_time, %s old_time, %s ca, %s cb),
    tree AS (
        SELECT node_id AS member_id, NULLIF(node_id,node_id) AS team
        FROM insights_org WHERE run_id=%s AND node_id=%s
        UNION ALL
        SELECT o.node_id, COALESCE(tree.team,o.node_id)
        FROM insights_org o JOIN tree ON o.parent=tree.member_id WHERE o.run_id=%s),
    events AS (
        SELECT team, priority, ticket_type, outcome, came_back,
               snapshot_open >= lo AND snapshot_open < hi AND ticket_type <> 'change' AS arrived,
               snapshot_open >= ca AND snapshot_open < cb AND ticket_type <> 'change' AS previous_open,
               snapshot_done >= lo AND snapshot_done < hi AS finished,
               snapshot_open <= hi AND (snapshot_done IS NULL OR snapshot_done > hi) AND ticket_type <> 'change' AS backlog,
               snapshot_open <= asof_time AND (snapshot_done IS NULL OR snapshot_done > asof_time)
                   AND ticket_type <> 'change' AS active_now,
               snapshot_open < old_time AS old_open,
               response, resolution, respond_h, resolve_h
        FROM insights_ticket JOIN tree ON node_id=member_id CROSS JOIN bounds
        WHERE portal_run=%s""" + where + """),
    measures AS (
        SELECT *, finished AND ticket_type <> 'change' AS completed,
               finished AND ticket_type = 'incident' AS resolved,
               CASE WHEN finished AND ticket_type <> 'change' THEN respond_h END AS reply,
               CASE WHEN finished AND ticket_type = 'incident' THEN resolve_h END AS fix
        FROM events),
    slices AS (SELECT 'all' AS bucket, measures.* FROM measures"""
    if breakdown:
        slices += """
        UNION ALL SELECT team, measures.* FROM measures WHERE team IS NOT NULL
        UNION ALL SELECT COALESCE(CAST(priority AS CHAR),'?'), measures.* FROM measures"""
    sql = slices + """), ranked AS (SELECT slices.*,
        ROW_NUMBER() OVER (PARTITION BY bucket ORDER BY reply IS NULL, reply) AS rn,
        COUNT(reply) OVER (PARTITION BY bucket) AS nr,
        ROW_NUMBER() OVER (PARTITION BY bucket ORDER BY fix IS NULL, fix) AS fn,
        COUNT(fix) OVER (PARTITION BY bucket) AS nf FROM slices)
    SELECT bucket, COUNT(CASE WHEN arrived AND ticket_type='incident' THEN 1 END),
        COUNT(CASE WHEN arrived AND ticket_type='request' THEN 1 END),
        COUNT(CASE WHEN completed THEN 1 END), COUNT(CASE WHEN active_now THEN 1 END),
        COUNT(CASE WHEN backlog THEN 1 END), COUNT(CASE WHEN resolved THEN 1 END),
        COUNT(CASE WHEN resolved AND came_back THEN 1 END),
        COUNT(CASE WHEN active_now AND old_open THEN 1 END), COUNT(CASE WHEN previous_open THEN 1 END),
        COUNT(CASE WHEN completed AND response THEN 1 END), COUNT(CASE WHEN completed THEN response END),
        COUNT(CASE WHEN completed AND resolution THEN 1 END), COUNT(CASE WHEN completed THEN resolution END),
        AVG(CASE WHEN 2*rn BETWEEN nr AND nr+2 THEN reply END),
        MAX(CASE WHEN 10*rn < 9*nr+10 THEN reply END),
        AVG(CASE WHEN 2*fn BETWEEN nf AND nf+2 THEN fix END),
        MAX(CASE WHEN 10*fn < 9*nf+10 THEN fix END)
    FROM ranked GROUP BY bucket"""
    rows = fetch(sql, *params)
    groups = {}
    for bucket, inc, req, done, active, backlog, resolved, repeat, old, prev, rm, rt, sm, st, *times in (
            rows or [("all", *([0] * 13), *([None] * 4))]):
        f = dict(incidents=inc, requests=req, opened=inc + req, completed=done, open=active, backlog=backlog,
                 resolved=resolved, repeat=percentage(repeat, resolved), over30=old, outcomes={}, changes={},
                 response=percentage(rm, rt), resolution=percentage(sm, st), success=None,
                 response_counts=[rm, rt, done - rt], resolution_counts=[sm, st, done - st])
        if compare:
            f["delta"] = inc + req - prev
        for key, value in zip(("respond_h", "respond_h_p90", "resolve_h", "resolve_h_p90"), times):
            f[key] = report._r1(float(value)) if value is not None else None
        groups[bucket] = f
    # Outcome labels are the report's fixed classifications.
    mix = slices + """)
        SELECT bucket,ticket_type,outcome,COUNT(*) FROM slices
        WHERE finished AND ticket_type IN ('incident','change') GROUP BY bucket,ticket_type,outcome"""
    for bucket, kind, label, count in fetch(mix, *params):
        f = groups[bucket]
        if kind == "incident":
            f["outcomes"][label or "Unclassified"] = count
        else:
            f["changes"][label] = count
    for f in groups.values():
        f["success"] = percentage(f["changes"].get("Successful", 0), sum(f["changes"].values()))
    return groups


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
                status = site_report_db.insights_status(conn.cursor())
        except Exception:
            status = site_report_db.INSIGHTS_UNREADABLE
        self.reason = "" if status == "on" else status
        return not self.reason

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
        cache_key = (rid, written, queue[0], queue[4], json.dumps(q, sort_keys=True))
        with self.lock:
            hit = self.cache.get(cache_key)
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
        org = fetch("SELECT node_id,label,parent,report_node FROM insights_org WHERE run_id=%s "
                    "ORDER BY depth,label,node_id LIMIT 5001", rid)
        if len(org) > 5000:
            return {"empty": "Ticket insights exceeds the 5,000 group and unit picker limit."}
        paths, counts, keys = {}, Counter(), {}
        for node, label, parent, report_node in org:
            paths[node] = paths.get(parent, []) + [node]
            keys[node] = report_node
        scope = one("scope", "all")
        if scope not in paths:
            return {"empty": "Unknown Ticket insights scope. Choose a current group or All assignment groups."}
        result.update(scope=scope, period=period)
        where, args = conditions(q)
        for node, count in fetch("SELECT node_id,COUNT(*) FROM insights_ticket WHERE portal_run=%s "
                                 "AND ticket_type<>'change'" + where + " GROUP BY node_id LIMIT 5000", rid, *args):
            for ancestor in paths.get(node, []):
                counts[ancestor] += count
        result["org"] = [[n, label, parent, counts[n]] for n, label, parent, _ in org]
        nodes = [n for n in paths if scope in paths[n]]
        scoped = " AND node_id IN (" + ",".join(["%s"] * len(nodes)) + ")"
        tickets = " FROM insights_ticket WHERE portal_run=%s" + scoped
        for key, col in (("states", "state_code"), ("categories", "category")):
            result[key] = [r[0] for r in fetch("SELECT DISTINCT " + col + tickets +
                                               " AND " + col + "<>'' ORDER BY 1 LIMIT 200", rid, *nodes)]
        compare = (period["ca"], period["cb"]) if period["ca"] and one("cmp") != "none" else None
        groups = summaries(fetch, rid, scope, where, args, a, b, end, compare)
        result["figures"] = groups.pop("all")
        result["teams"] = {k: v for k, v in groups.items() if k in paths}
        result["priorities"] = {k: v for k, v in groups.items() if k not in paths}
        if compare:
            result["prior"] = summaries(fetch, rid, scope, where, args, *compare, compare[1], breakdown=False)["all"]
        tz = report._tz(meta["zone"])
        stamp = lambda t: dt.datetime.fromtimestamp(t, tz)  # noqa: E731
        result["trend"] = []
        weeks = []
        for start in report._weeks(stamp(a), stamp(b), tz):
            stop = min(start + dt.timedelta(days=7), stamp(b))
            start = max(start.astimezone(tz), stamp(a))
            weeks.append((int(start.timestamp()), int(stop.timestamp())))

        def calendar(intervals, columns):
            if not intervals:
                return []
            ranges = " UNION ALL ".join(["SELECT %s lo, %s hi"] * len(intervals))
            return fetch("SELECT lo," + columns + " FROM (" + ranges + ") periods LEFT JOIN insights_ticket ON "
                         "portal_run=%s AND ticket_type<>'change'" + scoped + where + " GROUP BY lo ORDER BY lo",
                         *(sql_time(t) for pair in intervals for t in pair), rid, *nodes, *args)

        for lo, arrivals, completions, backlog in calendar(weeks, """
                COUNT(CASE WHEN snapshot_open>=lo AND snapshot_open<hi THEN 1 END),
                COUNT(CASE WHEN snapshot_done>=lo AND snapshot_done<hi THEN 1 END),
                COUNT(CASE WHEN snapshot_open<=hi AND (snapshot_done IS NULL OR snapshot_done>hi) THEN 1 END)"""):
            result["trend"].append([report._t(lo).astimezone(tz).strftime("%d %b"), arrivals, completions, backlog])
        history = {}
        if not where:
            hist = fetch("SELECT r.month,f.metric,f.value FROM insights_v_month_run r JOIN insights_figure f ON f.run_id=r.run_id "
                         "WHERE r.source=%s AND r.period='month' AND f.node=%s AND f.variant='' AND f.label='' "
                         "AND f.metric IN ('response_met_pct','sla_met_pct') AND r.month<=%s ORDER BY r.month DESC LIMIT 24",
                         source, keys[scope], stamp(b - 1).strftime("%Y-%m"))
            history = {(mo, metric): value for mo, metric, value in hist}
        months, intervals = [], []
        for i in range(-11, 1):
            month = report._month(stamp(b - 1), i)
            lo, hi = [int(report._midnight(report._month(month, j), tz).timestamp()) for j in (0, 1)]
            name = month.strftime("%Y-%m")
            months.append(name)
            if lo >= min(p["ca"] or p["a"] for p in meta["periods"]) and not all((name, m) in history and history[name, m] is not None
                                                                         for m in ("response_met_pct", "sla_met_pct")):
                intervals.append((lo, min(b, hi)))
        for lo, rm, rt, sm, st in calendar(intervals, """
                COUNT(CASE WHEN snapshot_done>=lo AND snapshot_done<hi AND response THEN 1 END),
                COUNT(CASE WHEN snapshot_done>=lo AND snapshot_done<hi THEN response END),
                COUNT(CASE WHEN snapshot_done>=lo AND snapshot_done<hi AND resolution THEN 1 END),
                COUNT(CASE WHEN snapshot_done>=lo AND snapshot_done<hi THEN resolution END)"""):
            name = report._t(lo).astimezone(tz).strftime("%Y-%m")
            # 1.183.1: a stored month that lacks one of the two figures takes it from the tickets (it kept the other)
            if history.get((name, "response_met_pct")) is None:
                history[name, "response_met_pct"] = percentage(rm, rt)
            if history.get((name, "sla_met_pct")) is None:
                history[name, "sla_met_pct"] = percentage(sm, st)
        result["history"] = [[name, history.get((name, "response_met_pct")), history.get((name, "sla_met_pct"))]
                             for name in months]
        where, args = conditions(q, True)
        details = "last_update,hold_reason" if qm.get("queue_details") else "NULL,NULL"
        order = {"age": "age_days DESC", "priority": "priority IS NULL,priority", "updated": "last_update IS NULL,last_update",
                 "ticket": "number", "sla": "sla_name", "reason": "reasons"}
        if not qm.get("queue_details"):
            del order["updated"]
        base = " FROM insights_queue WHERE source=%s AND run_id=%s" + where
        params = [source, queue[0], *args]
        if scope != "all":
            base += scoped
            params.extend(nodes)
        holds = []
        if qm.get("queue_details"):
            holds = [r[0] for r in fetch("SELECT DISTINCT hold_reason" + base +
                                         " AND hold_reason<>'' ORDER BY 1 LIMIT 200", *params)]
        reasons, ages = Counter(), defaultdict(lambda: [0] * 6)
        tags = ("breached", "due", "unassigned", "idle5", "idle10", "hops", "long")
        bucket = "CASE " + "".join("WHEN age_days < %d THEN %d " % (7 * (i + 1), i) for i in range(5)) + "ELSE 5 END"
        sums = ",".join(["COUNT(CASE WHEN reasons LIKE %s THEN 1 END)"] * len(tags))
        for index, *values in fetch("SELECT " + bucket + "," + sums + base + " GROUP BY 1",
                                    *("%" + tag + "%" for tag in tags), *params):
            for tag, count in zip(tags, values):
                if count:
                    reasons[tag] += count
                    ages[tag][index] = count
        if one("hold") and not qm.get("queue_details"):
            base += " AND 1=0"
        elif one("hold"):
            base += " AND hold_reason=%s"
            params.append(one("hold"))
        if one("assignment") and one("assignment") not in ("assigned", "unassigned"):
            base += " AND 1=0"
        elif one("assignment"):
            base += " AND reasons " + ("NOT " if one("assignment") == "assigned" else "") + "LIKE %s"
            params.append("%unassigned%")
        if one("reason"):
            if one("reason") in tags:
                base += " AND reasons LIKE %s"
                params.append("%" + one("reason") + "%")
            else:
                base += " AND 1=0"
        if one("group"):
            base += " AND node_id=%s"
            params.append(one("group"))
        if one("age") in ("5", "10", "30"):
            base += " AND age_days>=%s"
            params.append(int(one("age")))
        if one("left") in ("1", "4", "24"):
            base += " AND left_h<=%s"
            params.append(int(one("left")))
        total = fetch("SELECT COUNT(*)" + base, *params)[0][0]
        page = max(1, min((total + 24) // 25, int(one("page")) if one("page").isdecimal() else 1))
        sort = order.get(one("sort"), "left_h IS NULL,left_h")
        if one("sort") == "group":
            labels = {node: name.casefold() for node, name, _, _ in org}
            ordered = sorted(nodes, key=lambda n: [labels[k] for k in paths[n]])
            sort = "CASE node_id " + "".join("WHEN %s THEN " + str(i) + " " for i in range(len(ordered))) + "END"
            params.extend(ordered)
        rows = fetch("SELECT node_id,number,priority,reasons,sla_name,pct,left_h,age_days,link,excerpt,assignee," +
                     details + base + " ORDER BY " + sort + ",priority,age_days DESC,number LIMIT %s OFFSET %s",
                     *params, 25, (page - 1) * 25)
        zone = report._tz(qm["zone"])
        page_rows = []
        for row in rows:
            updated = report._t(row[11])
            page_rows.append([*row[:11], updated.astimezone(zone).strftime("%Y-%m-%d %H:%M") if updated else None, row[12]])
        result.update(ages=ages, holds=holds, reasons=reasons, total=total, page=page, rows=page_rows)
        with self.lock:
            if len(self.cache) >= 32:
                self.cache.pop(next(iter(self.cache)))
            self.cache[cache_key] = (time.monotonic() + 60, result)
        return result
