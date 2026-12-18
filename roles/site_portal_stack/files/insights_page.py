"""Read-only Ticket insights. Each response sees one consistent report DB transaction."""
import datetime as dt
import json
import threading
import time
from collections import Counter, defaultdict
from contextlib import closing

import servicenow_insights_filters as report
import site_report_db

DETAIL_ROWS = 50000
DETAIL_BYTES = 64 * 1024 * 1024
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


def read_detail(fetch, source, rid):
    # The writer packs 250 records per part after the metadata. Reject oversized runs whole.
    tail = " FROM insights_detail WHERE source=%s AND run_id=%s ORDER BY part LIMIT %s"
    args = (source, rid, DETAIL_ROWS // 250 + 2)
    sizes = fetch("SELECT LENGTH(payload)" + tail, *args)
    if not sizes or len(sizes) == args[-1] or sum(n for n, in sizes) > DETAIL_BYTES:
        return None
    parts = fetch("SELECT payload" + tail, *args)
    records = []
    for part, in parts[1:]:
        records.extend(json.loads(part))
        if len(records) > DETAIL_ROWS:
            return None
    return json.loads(parts[0][0]), records


def detail_model(fetch, rid, snapshot, paths, keys, scope, nodes, scoped, where, args, window, level, months, star):
    """Keep cross-group evidence for repeats, paths and problem candidates."""
    if not snapshot:
        return {}
    meta, records = snapshot
    meta = dict(meta)
    selected = {keys[n] for n in nodes if n.startswith("g")}
    if where:
        ids = fetch("SELECT sys_id FROM insights_ticket WHERE portal_run=%s" + where + " LIMIT %s",
                    rid, *args, DETAIL_ROWS + 1)
        if len(ids) > DETAIL_ROWS:
            return {}
        keep = {sid for sid, in ids}
        records = [x for x in records if x["sys_id"] in keep]
    if where or window["since"] != meta["full_since"] or window["until"] != meta["full_until"]:
        meta["opened"] = None
    eligible = {n: keys[n] for n in paths if n.startswith("g") and scope in paths[n] and keys[n] in meta["names"]}
    a, b, _ = report._window({"window": window})
    completions = Counter(x.get("group") for x in records if x["table"] in ("incident", "sc_task", "change_task")
                          and report._in(report._t(x.get("done_at")), a, b))
    if star not in eligible:
        star = max(eligible, key=lambda n: completions[eligible[n]], default=None)
    meta["star_team"] = eligible.get(star)
    s = report.portal_scope(meta, records, window, selected, level)
    # Explicit public fields. In particular, do not forward automation ticket IDs, note keys or member maps.
    out = {k: s[k] for k in ("matrix", "prio", "vip", "majors", "aging", "lifecycle", "reopen", "reopen7",
                              "came_back", "outcomes", "changes", "ctasks", "hold", "hops", "closure", "pingpong",
                              "hotspots", "quality_t", "after", "heat", "requests", "kb", "notes_by_group", "quality",
                              "notes_graded", "problems", "workload", "reopen_used", "survey")}
    out["closure"] = {"count": s["closure"]["count"], "days": s["closure"]["days"]}
    out["hold"] = {k: s["hold"][k] for k in ("open", "late_n", "caller_days", "no_reason", "rows", "unknown")}
    out["problems"] = [{k: row[k] for k in ("issue", "ci", "count", "last", "group", "problem", "continues")}
                       for row in s["problems"]]
    out["codes"] = {k: s["codes"][k] for k in ("counts", "reopened", "resolved", "review_n")}
    out["categories"] = s["categories"]["rows"]
    subcategories = defaultdict(Counter)
    for x in records:
        if (x.get("group") or "") in selected and x["table"] == "incident" and report._in(report._t(x.get("opened_at")), a, b):
            subcategories[report.category_name(x)][x.get("subcategory") or "(none)"] += 1
    for row in out["categories"]:
        row["subcategories"] = subcategories[row["name"]].most_common(10)
    openers = s["categories"]["opened_by"]
    out["openers"] = [{k: row[k] for k in ("name", "opened", "inc", "req", "other_pct", "top")} for row in openers["rows"]]
    out["member_totals"] = openers["source"] == "members"
    out["openers_cut"] = bool(out["member_totals"] and meta["opened"].get("cut"))
    out["people_enabled"] = meta["people"]
    out["member_min"] = openers["min"]
    out["automation"] = [{k: row[k] for k in ("label", "n", "rate", "score", "saved", "prio", "hand", "good")}
                         for row in s["autobl"]["rows"]]
    out["issues"] = []
    for row in s["issues"]:
        fix = row["fix"]
        steps = [] if fix.get("notes") else [v for v in fix["steps"] if v]
        out["issues"].append(dict(name=row["name"], count=row["count"], prev=row["prev"], share=row["share"],
                                  median_h=row["median_h"], tags=row["tags"], weekly=row["weekly"], steps=steps,
                                  support=fix.get("support", []), source=fix["source"], disagree=fix["disagree"]))
    if "stars" in s:
        stars = s["stars"]
        for row in stars["people"] + stars["awards"]:
            row["name"] = meta["names"][eligible[star]].get(row["name"], row["name"])
        out["stars"] = dict(team=star, teams=list(eligible), people=stars["people"], awards=stars["awards"], outside=stars["outside"]["count"],
                            weight=meta["opts"].get("bare_weight", .5))
    if meta["opts"].get("first_contact"):
        out["fcr"] = s["fcr"]

    groups = {keys[n]: n for n in paths if n.startswith("g")}

    def unit(g, depth):
        line = paths.get(groups.get(g), [])
        if not line:
            return g
        i = min(depth, len(line) - 1)
        return line[i]

    # Aggregate repeated routes at the first level that separates their stops.
    routes = Counter()
    for x in records:
        if (x.get("group") or "") not in selected or x["table"] != "incident" or not report._in(report._t(x.get("opened_at")), a, b):
            continue
        ev = meta["audit"].get(x["sys_id"])
        if not ev:
            continue
        seq = [g for g in [ev[0][1] or ev[0][2]] + [e[2] for e in ev] if g]
        for depth in range(len(paths[scope]), max([len(paths.get(groups.get(g), [])) for g in seq] + [len(paths[scope])]) + 1):
            route = [unit(g, depth) for g in seq]
            route = tuple(g for i, g in enumerate(route) if not i or g != route[i-1])
            if len(route) > 1:
                routes[route] += 1
                break
    out["routes"] = routes.most_common()
    out["handoffs"] = s["handoffs"]
    out["breaches"] = []
    hist = defaultdict(lambda: defaultdict(lambda: [0, 0, 0, 0]))
    prior = defaultdict(lambda: [0, 0, 0, 0])
    ca, cb = report._t(window["prev_since"]), report._t(window["prev_until"])
    tz = report._tz(window["time_zone"])
    # Reconstruct each next-level backlog at month end from openings and completions.
    ends = [min(b, report._midnight(report._month(dt.date.fromisoformat(m + "-01"), 1), tz)) for m in months]
    backlog = defaultdict(lambda: [0] * len(ends))
    initial = Counter()
    for x in records:
        node = groups.get(x.get("group") or "")
        if x["table"] not in ("incident", "sc_req_item") or node not in paths or scope not in paths[node] or node == scope:
            continue
        child = paths[node][len(paths[scope])]
        v = backlog[child]
        opened, done = report._t(x.get("opened_at")), report._t(x.get("done_at"))
        if opened and opened <= a and (not done or done > a):
            initial[child] += 1
        for i, stop in enumerate(ends):
            if opened and opened <= stop and (not done or done > stop):
                v[i] += 1
    out["initial"] = dict(initial, all=s["backlog"][1])
    out["backlog_months"] = months
    out["backlog"] = backlog
    start = min(a, ca, report._midnight(dt.date.fromisoformat(months[0] + "-01"), tz))
    rows = fetch("SELECT node_id,number,priority,snapshot_done,response,resolution FROM insights_ticket "
                 "WHERE portal_run=%s AND ticket_type<>'change' AND snapshot_done>=%s AND snapshot_done<%s" +
                 scoped + where + " LIMIT %s", rid, sql_time(start.timestamp()), sql_time(max(b, cb).timestamp()),
                 *nodes, *args, DETAIL_ROWS + 1)
    if len(rows) > DETAIL_ROWS:
        return {}
    for node, number, pri, done, response, resolution in rows:
        t = report._t(done)
        if a <= t < b and (response == 0 or resolution == 0):
            out["breaches"].append([number, pri, node, response, resolution, str(done)[:10]])
        month = t.astimezone(tz).strftime("%Y-%m")
        if (month in months and t < b) or ca <= t < cb:
            for k in [str(pri or "?")] + paths[node][len(paths[scope]):len(paths[scope])+1]:
                buckets = [hist[k][month]] if month in months and t < b else []
                if ca <= t < cb:
                    buckets.append(prior[k])
                for v in buckets:
                    for i, val in enumerate((response, resolution)):
                        if val is not None:
                            v[i*2] += int(val)
                            v[i*2+1] += 1
    out["prior"] = {k: dict(response=percentage(*v[:2]), resolution=percentage(*v[2:])) for k, v in prior.items()}
    out["breaches"].sort(key=lambda row: (row[-1], row[0]), reverse=True)
    out["history"] = {k: [[m, percentage(*v[m][:2]), percentage(*v[m][2:])] for m in months] for k, v in hist.items()}
    return out


def detail_page(data, listing, page, view):
    # Names are confined to the Teams response, including when a cached result is reused.
    out = dict(data)
    if view != "teams":
        out.pop("stars", None)
    if view == "demand":
        out.pop("backlog", None)
    if view != "perf":
        out.pop("history", None)
    out["pages"] = {}
    for key in ("majors", "openers", "categories", "automation", "breaches", "routes", "requests", "issues", "kb"):
        rows = data.get(key, [])
        p = min(page, max(1, (len(rows) + 24) // 25)) if key == listing else 1
        out[key] = rows[25*(p-1):25*p]
        out["pages"][key] = [p, len(rows)]
    for key in ("hold", "hops", "changes", "stars"):
        if key not in out:
            continue
        field = "people" if key == "stars" else "rows"
        rows = data[key][field]
        p = min(page, max(1, (len(rows) + 24) // 25)) if key == listing else 1
        out[key] = dict(data[key], **{field: rows[25*(p-1):25*p]})
        if key == "stars":
            out[key]["podium"] = rows[:3]
        out["pages"][key] = [p, len(rows)]
    return out


class Reader:
    def __init__(self, connect, hours=26, queue_hours=2, mark="%s"):
        self.connect, self.hours, self.queue_hours, self.mark = connect, hours, queue_hours, mark
        self.cache = {}
        self.details = {}
        self.detail_run = None
        self.detail_lock = threading.Lock()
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
             if k in (*FILTERS, "star", "view", "list", "part", "scope", "period", "sla", "cmp", "reason", "age", "left", "page", "group", "assignment", "hold", "sort") and v}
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
        show_detail = one("view") in ("perf", "demand", "teams")
        detail = {}
        if (show_detail or where) and meta.get("detail"):
            key = (rid, written, queue[0], queue[4], scope, a, b, compare, where, tuple(args), one("star"))
            with self.lock:
                hit = self.details.get(key)
            if hit and hit[0] > time.monotonic():
                detail = hit[1]
            else:
                level = ("all" if scope == "all" else "team" if scope.startswith("g") else
                         "site" if len(paths[scope]) == 2 else "dir")
                window = dict(since=sql_time(a), until=sql_time(b), time_zone=meta["zone"],
                              prev_since=sql_time(compare[0] if compare else a), prev_until=sql_time(compare[1] if compare else a))
                run = (source, rid, written)
                with self.detail_lock:
                    if self.detail_run != run:
                        self.decoded = read_detail(fetch, source, rid)
                        self.detail_run = run
                    snapshot = self.decoded
                detail = detail_model(fetch, rid, snapshot, paths, keys, scope, nodes, scoped, where, args,
                                      window, level, months, one("star"))
                with self.lock:
                    if len(self.details) >= 8:
                        self.details.pop(next(iter(self.details)))
                    self.details[key] = (time.monotonic() + 60, detail)
            if detail and show_detail:
                part = max(1, int(one("part"))) if one("part").isdecimal() else 1
                result["detail"] = detail_page(detail, one("list"), part, one("view"))
        # Stored flags include return visits that a ticket filter may exclude.
        if where:
            current, previous = detail.get("came_back", (None, None))
            result["figures"]["repeat"] = current
            if compare:
                result["prior"]["repeat"] = previous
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
