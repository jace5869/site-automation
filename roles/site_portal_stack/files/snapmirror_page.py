"""SnapMirror relationships for Operations. The live view shares ONTAP reads with the VI & NetApp dashboard.
It includes destination and best-effort source records, cluster schedules and retained snapshots marked stale.
Saved views read the refresh job's archived SnapMirror part using its read time and lag limits. Both views
use the same table, cluster map, capacity calculation and counts."""
import datetime
import re
import time

REFRESH_S = 45                                   # the page asks again this often (the dashboard's pace)
LATE_S, STALE_S = 180, 600                       # a live read older than this is late / stale (ops_model's _fresh_state)
WARN_H, CRIT_H = 24.0, 72.0                      # lag limits when the wall's options do not say (portal_wall_snapmirror_lag_*)
MAX_ROWS = 20000                                 # a sane safety maximum; the page says when it is hit
RANK = {"critical": 0, "warning": 1, "unknown": 2, "ok": 3}
LIMITS_SOURCE = "portal_wall_snapmirror_lag_warn_hours / portal_wall_snapmirror_lag_crit_hours - the VI & NetApp dashboard's"


def _f(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _iso(ts):
    return datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if ts is not None else ""


def split_path(path):
    """'svm1:vol1', 'svm1:' (SVM-DR), 'cluster-a://svm1/vol1', 'cluster-a:svm1:vol1' -> (cluster, svm, volume)"""
    p = str(path or "").strip()
    cl = ""
    if "://" in p:
        cl, p = p.split("://", 1)
        p = p.replace("/", ":", 1)
    parts = p.split(":")
    if len(parts) > 2:                                         # a cluster name in front: the last two parts are the path
        cl, parts = cl or parts[0], parts[-2:]
    svm, vol = parts[0], parts[1] if len(parts) > 1 else ""
    return cl, svm, vol


def norm_path(path):
    """the dedupe form of a path: svm:volume, no cluster, case folded (one relationship, however each side wrote it)"""
    _, svm, vol = split_path(path)
    return "%s:%s" % (svm.casefold(), vol.casefold())


def kind_of(src, dst, typ, ptype):
    """ONTAP's relationship kinds: SVM-DR (a path ending in ':'), Consistency group ('/cg/'), Load-sharing, Synchronous,
    Vault, Mirror-vault, else Mirror (the filter's sm_kind, kept in step)."""
    t, pt = str(typ or "").strip().lower(), str(ptype or "").strip().lower()
    for p in (src, dst):
        p = str(p or "")
        if p.endswith(":"):
            return "SVM-DR"
        if "/cg/" in p:
            return "Consistency group"
    if t == "ls":
        return "Load-sharing"
    if pt in ("sync", "sync-mirror", "strict-sync-mirror", "automated-failover", "sync_mirror", "strict_sync_mirror") or t == "sync":
        return "Synchronous"
    if pt == "vault":
        return "Vault"
    if pt in ("mirror-vault", "mirror_vault"):
        return "Mirror-vault"
    return "Mirror"


def site_of(name, pattern):
    """the site of a cluster's name by the wall's site pattern (first group), '' when none"""
    s = str(name or "")
    if not s or not pattern:
        return ""
    try:
        m = re.search(pattern, s)
    except re.error:
        return ""
    return (m.group(1) if m and m.groups() and m.group(1) else (m.group(0) if m else "")).upper()


def judge(state, healthy, lag_s, status, per_s, warn_s, crit_s):
    """THE SnapMirror health rule (this page, the VI & NetApp dashboard's live rows; plugins/filter/ontap_live_filters._sm_row
    keeps the same text for the report rows) -> (st, word):
    broken off, healthy false, or lag >= the critical limit = critical; lag >= the warning limit or over twice the schedule
    period, paused, quiesced, uninitialized, out of sync = warning; health and lag both not read = unknown (grey, never green -
    a running transfer alone is "Transferring" but still unknown); a running transfer = ok "Transferring"; else ok "Healthy"."""
    st_l = str(state or "").lower().replace("-", "_")
    status_l = str(status or "").lower()
    transferring = "transferring" in status_l or status_l in ("finalizing", "preparing")
    lag = _f(lag_s)
    behind = lag is not None and (lag >= warn_s or (per_s and lag > 2 * per_s))
    if healthy is False or st_l == "broken_off" or (lag is not None and lag >= crit_s):
        return "critical", "Broken off" if st_l == "broken_off" else ("Unhealthy" if healthy is False else "Lagging")
    if behind or st_l in ("paused", "quiesced", "uninitialized", "out_of_sync"):
        return "warning", "Lagging" if behind else st_l.replace("_", " ").capitalize()
    if healthy is None and lag is None:
        return "unknown", "Transferring" if transferring else "Unknown"
    if transferring:
        return "ok", "Transferring"
    return "ok", "Healthy"


def _running_no_end(m, word):
    """live REST row: a transfer running with no end time - its bytes are the running transfer's progress, not a last
    size (1.160.1). Saved rows keep the size they were saved with."""
    st_l = str(m.get("status") or "").lower()
    return not m.get("last") and (word == "Transferring" or "transferring" in st_l or st_l in ("finalizing", "preparing"))


def _row_live(m, cluster, scheds, warn_s, crit_s, src_side=False):
    """a wall_live OntapSource snapshot row (snap["snapmirror"] or snap["snapmirror_src"]) -> the page's row"""
    src, dst = str(m.get("src") or ""), str(m.get("dst") or "")
    pc_s, ps, pv = split_path(src)
    pc_d, pd, pvd = split_path(dst)
    ptype = str(m.get("ptype") or "")
    typ = str(m.get("type") or "") or ptype
    sched = str(m.get("sched") or "")
    per = (scheds or {}).get(sched) if sched else None
    if src_side:
        st, word = "unknown", "Unknown"
        why = "seen from the source only (destination cluster not read)"
    else:
        st, word = judge(m.get("state"), m.get("healthy"), m.get("lag_s"), m.get("status"), per, warn_s, crit_s)
        why = str(m.get("why") or "")
    return {
        "st": st, "word": word, "kind": kind_of(src, dst, typ, ptype), "type": typ.upper() if len(typ) <= 4 else typ,
        "src": src, "dst": dst,
        "src_cluster": str(m.get("src_cluster") or "") or pc_s or cluster, "src_svm": str(m.get("src_svm") or "") or ps, "src_vol": pv,   # REST leaves the local side's cluster out: the reader
        "dst_cluster": str(m.get("dst_cluster") or "") or pc_d or ("" if src_side else cluster), "dst_svm": str(m.get("dst_svm") or "") or pd, "dst_vol": pvd,
        "state": str(m.get("state") or ""), "status": str(m.get("status") or ""), "prog": _f(m.get("prog")),
        "lag": _f(m.get("lag_s")), "per": _f(per), "sched": sched, "policy": str(m.get("policy") or ""), "ptype": ptype,
        "last": str(m.get("last") or ""), "last_size": _f(m.get("prog")) if not (src_side or _running_no_end(m, word)) else None, "last_dur": _f(m.get("last_dur_s")),
        "total_bytes": _f(m.get("total_bytes")), "total_secs": _f(m.get("total_secs")), "last_type": str(m.get("last_type") or ""),
        "why": why[:300], "seen": "source" if src_side else "destination", "from": "live", "reported_by": [cluster],
    }


def _merge(keep, new):
    """two reports of one relationship: a destination's view (it has the health) over a source's listing (it has none), then
    the WORST state, then a fresh read over a stale one; the row says it was reported by both"""
    better = (0 if new["seen"] == "destination" else 1, RANK.get(new["st"], 3), 1 if new.get("stale") else 0) < \
             (0 if keep["seen"] == "destination" else 1, RANK.get(keep["st"], 3), 1 if keep.get("stale") else 0)
    win, other = (new, keep) if better else (keep, new)
    win["reported_by"] = sorted(set(win.get("reported_by", []) + other.get("reported_by", [])))
    if len(win["reported_by"]) > 1 or win["seen"] != other["seen"]:
        note = "reported by both %s" % " and ".join(win["reported_by"]) if len(win["reported_by"]) > 1 else "reported by the source and the destination"
        if other["st"] != win["st"] and other["st"] != "unknown":
            note += " (the other says %s)" % other["word"]
        win["both"] = note
        if win["seen"] == "source" and other["seen"] == "destination":
            win["seen"] = "destination"
    return win


def _limits(o):
    warn_h = float(o.get("snapmirror_lag_warn_hours", WARN_H) or WARN_H)
    crit_h = float(o.get("snapmirror_lag_crit_hours", CRIT_H) or CRIT_H)
    return warn_h, crit_h


def summary_worst(summary, opts):
    facts = summary.get("day_facts")
    if facts is None:
        return summary.get("worst", "unknown")
    states = facts["states"]
    warn_h, crit_h = _limits(opts or {})
    lag_state, _ = judge("", True, facts["max_lag"], "", None, warn_h * 3600, crit_h * 3600)
    if states["critical"] or lag_state == "critical":
        return "critical"
    if states["warning"] or lag_state == "warning":
        return "warning"
    if states["unknown"] or summary["counts"]["incomplete"] or not summary["counts"]["all"]:
        return "unknown"
    return "ok"


def build_doc(view=None, opts=None, now=None, zone="UTC", base="/portal/", **_ignored):
    """-> the page's JSON: rows (every relationship of the live reads, problems first), clusters (name, site), edges
    (source cluster -> destination cluster: count, worst state, transferring), counts, capacity (sum + which field),
    reads (each cluster's time, age, state), errors (a cluster not read, a list not read whole), limits, refresh_s.
    A cluster whose live poll failed keeps showing its retained last snapshot, every row stale-marked with that read's
    time and age (never dropped, never replaced); a cluster with no snapshot at all is "not read (last live read … or never)"
    and counted as such, never as healthy."""
    now = time.time() if now is None else float(now)
    o = opts if isinstance(opts, dict) else {}
    warn_h, crit_h = _limits(o)
    warn_s, crit_s = warn_h * 3600.0, crit_h * 3600.0
    site_pat = str(o.get("site_pattern") or "")
    rows, seen, reads, errors, not_read, incomplete = [], {}, [], [], [], 0
    sources = (view or {}).get("sources") if isinstance(view, dict) else {}
    ontap = sorted([(k, s) for k, s in (sources or {}).items() if isinstance(s, dict) and s.get("kind") == "ontap"],
                   key=lambda x: str(x[1].get("name") or x[0]))
    live_ok = 0
    for key, src in ontap:
        name = str(src.get("name") or key)
        state = str(src.get("state") or "never")
        at = _f(src.get("at"))
        age = max(0.0, now - at) if at is not None else None
        fresh = ("ok" if age < LATE_S else "late" if age < STALE_S else "stale") if (state == "ok" and age is not None) else "stale"
        snap = src.get("snap") if isinstance(src.get("snap"), dict) else {}
        cluster = str(snap.get("cluster") or name)
        retained = bool(snap) and state != "ok"
        reads.append({"source": "live", "name": "ONTAP " + name, "cluster": cluster, "state": state, "fresh": fresh, "retained": retained,
                      "at": _iso(at), "age_s": round(age, 1) if age is not None else None, "why": str(src.get("why") or "")})
        if not snap:
            not_read.append(cluster)
            errors.append("cluster %s not read (%s): last live read %s" % (cluster, str(src.get("why") or "no read yet"), _iso(at) if at is not None else "never"))
            continue
        if retained:
            errors.append("cluster %s: the live read failed (%s) - its last snapshot is shown, read %s, every row marked stale" % (cluster, str(src.get("why") or "not read"), _iso(at) or "?"))
        else:
            live_ok += 1
        stale = fresh == "stale" or retained
        failed = snap.get("failed") if isinstance(snap.get("failed"), dict) else {}
        scheds = snap.get("schedules") if isinstance(snap.get("schedules"), dict) else {}
        if snap.get("snapmirror") is None:
            not_read.append(cluster)
            errors.append("cluster %s: SnapMirror list not read whole (%s): list incomplete" % (cluster, failed.get("snapmirror") or "not read"))
            incomplete += 1
        if snap.get("snapmirror_src") is None and "snapmirror_src" in snap:
            errors.append("source side not read on %s (%s): a relationship whose destination cluster is not configured is not listed from here"
                          % (cluster, failed.get("snapmirror_src") or "not read"))
        if snap.get("schedules") is None and "schedules" in snap:
            errors.append("schedules not read on %s (%s): lag judged by the hour limits only" % (cluster, failed.get("schedules") or "not read"))
        for side, lst in (("snapmirror", snap.get("snapmirror")), ("snapmirror_src", snap.get("snapmirror_src"))):
            for m in lst or []:
                if not isinstance(m, dict):
                    continue
                r = _row_live(m, cluster, scheds, warn_s, crit_s, src_side=(side == "snapmirror_src"))
                if not r["src"] and not r["dst"]:
                    continue
                r["stale"] = stale
                r["retained"] = retained
                r["read_at"] = _iso(at)
                r["age_s"] = round(age, 1) if age is not None else None
                _add_row(rows, seen, r)
    source = "live" if live_ok else ("retained" if any(r["retained"] for r in reads) else "none")
    return _document(rows, reads, errors, not_read, incomplete, source, now, zone, base, site_pat, warn_h, crit_h, LIMITS_SOURCE)


def _add_row(rows, seen, row):
    key = (norm_path(row["src"]), norm_path(row["dst"]), row["dst_cluster"].casefold())
    if key in seen:
        index = seen[key]
        rows[index] = _merge(rows[index], row)
    else:
        seen[key] = len(rows)
        rows.append(row)


def _saved_clusters(run, part, stored):
    if "reads" in part:
        return {r.get("cluster") or r["address"]: r.get("error") or "" for r in part["reads"]
                if r.get("cluster") or r.get("address")}

    # Legacy snapshots recorded inventory and health separately. Match the health collector's
    # address-prefixed connection errors and name-prefixed endpoint errors to their clusters.
    clusters, aliases = {}, {}
    for c in run["clusters"]:
        name = c.get("name") or c.get("address")
        if name:
            clusters[name] = str(c.get("error") or "")
            aliases[name.casefold()] = name
            if c.get("address"):
                aliases[c["address"].casefold()] = name
    for message in part.get("errors") or []:
        prefix, _, why = message.partition(": ")
        name = aliases.get(prefix.casefold())
        if name and why:
            clusters[name] = why
    for row in stored:
        if isinstance(row, dict) and row.get("dc"):
            # A row from this reader confirms a health read even if the inventory query failed.
            clusters[row["dc"]] = ""
    return clusters


def build_saved_doc(run, opts=None, zone="UTC", base="/portal/"):
    """Read the fields recorded by ontap_live_filters._snapmirror, including runs saved before detailed rows existed."""
    at = run["read_at"]
    now = datetime.datetime.strptime(at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc).timestamp()
    part, settings = run["part"], run["opts"]
    warn_h, crit_h = _limits(opts or {})
    counts = part.get("counts") or {}
    stored = part.get("rows") or []
    clusters = _saved_clusters(run, part, stored)
    errors = list(dict.fromkeys(([] if "reads" in part else run["not_read"]) + (part.get("errors") or [])))
    incomplete = bool(counts.get("incomplete") or errors or any(clusters.values()))
    if counts.get("all", 0) > len(stored):
        errors.append("Saved run contains %d of %d relationships." % (len(stored), counts["all"]))
        incomplete = True
    rows, seen = [], {}
    for m in stored:
        if not isinstance(m, dict) or not (m.get("src") or m.get("dst")):
            continue
        cluster = str(m.get("dc") or "")
        source_side = m.get("seen") == "source"
        fields = dict(m, lag_s=m.get("lag"), last_dur_s=m.get("last_dur"))
        if "healthy" not in m and m.get("word") == "Unhealthy":
            fields["healthy"] = False
        r = _row_live(fields, cluster, {m.get("sched"): m.get("per")}, warn_h * 3600, crit_h * 3600, src_side=source_side)
        # Older parts with no health inputs carry only the writer's judgement.
        if source_side or ("healthy" not in m and m.get("lag") is None):
            r.update(st=m.get("st") or r["st"], word=m.get("word") or r["word"])
        r.update(last_size=_f(m.get("last_size")),
                 stale=False, retained=False, read_at=at, age_s=0)
        r["from"] = "history"
        if "src_cluster" in m:
            r["src_cluster"] = m["src_cluster"] or ""
        _add_row(rows, seen, r)
    reads = [{"source": "history", "name": "ONTAP " + name, "cluster": name, "state": "error" if why else "ok",
              "fresh": "stale" if why else "ok", "retained": False, "at": "" if why else at,
              "age_s": None if why else 0, "why": why} for name, why in sorted(clusters.items())]
    doc = _document(rows, reads, errors, [c for c in clusters if clusters[c]], int(incomplete), "history", now, zone, base,
                    (opts or {}).get("site_pattern") or settings.get("site_pattern"), warn_h, crit_h,
                    LIMITS_SOURCE)
    doc.update(at=at, run_id=run["run_id"])
    return doc


def _document(rows, reads, errors, not_read, incomplete, source, now, zone, base, site_pat, warn_h, crit_h, limits_source):
    capped = len(rows) > MAX_ROWS
    if capped:
        errors.append("more than %d relationships: the page shows the first %d (problems first)" % (MAX_ROWS, MAX_ROWS))
    rows.sort(key=lambda x: (RANK.get(x["st"], 3), 0 if x["word"] == "Transferring" else 1, -(x["lag"] or 0), x["dst_cluster"], x["dst"]))
    rows = rows[:MAX_ROWS]
    clusters = {}

    retained_cl = set(x["cluster"] for x in reads if x.get("retained"))

    def add_cluster(c):
        if c and c not in clusters:
            clusters[c] = {"name": c, "site": site_of(c, site_pat), "read": c not in not_read, "retained": c in retained_cl}
    for r in rows:
        add_cluster(r["src_cluster"])
        add_cluster(r["dst_cluster"])
    for read in reads:
        add_cluster(read["cluster"])
    edges = {}
    for i, r in enumerate(rows):
        r["id"] = "sm%d" % i
        r["src_site"] = clusters.get(r["src_cluster"], {}).get("site", "") if r["src_cluster"] else ""
        r["dst_site"] = clusters.get(r["dst_cluster"], {}).get("site", "") if r["dst_cluster"] else ""
        r["lag_text"] = dur_text(r["lag"])
        # a running transfer shows (bar, moving line) also on a lagging or unhealthy row - the word keeps the worse state
        st_l = str(r.get("status") or "").lower()
        r["transferring"] = r["word"] == "Transferring" or "transferring" in st_l or st_l in ("finalizing", "preparing")
        ek = (r["src_cluster"] or "?", r["dst_cluster"] or "?")
        e = edges.setdefault(ek, {"src": ek[0], "dst": ek[1], "n": 0, "worst": "ok", "transferring": 0, "critical": 0, "warning": 0, "unknown": 0})
        e["n"] += 1
        if r["transferring"]:
            e["transferring"] += 1
        if r["st"] in ("critical", "warning", "unknown"):
            e[r["st"]] += 1
        if RANK.get(r["st"], 3) < RANK.get(e["worst"], 3):
            e["worst"] = r["st"]
        r["edge"] = "%s>%s" % ek
    for e in edges.values():
        e["id"] = "%s>%s" % (e["src"], e["dst"])
    counts = {"all": len(rows), "critical": sum(1 for r in rows if r["st"] == "critical"), "warning": sum(1 for r in rows if r["st"] == "warning"),
              "unknown": sum(1 for r in rows if r["st"] == "unknown"), "healthy": sum(1 for r in rows if r["st"] == "ok" and not r["transferring"]),
              "transferring": sum(1 for r in rows if r["transferring"]), "lagging": sum(1 for r in rows if r["word"] == "Lagging"),
              "source_only": sum(1 for r in rows if r["seen"] == "source"), "stale": sum(1 for r in rows if r.get("stale")),
              "both": sum(1 for r in rows if r.get("both")), "clusters_not_read": len(set(not_read)), "clusters_retained": len(retained_cl), "incomplete": incomplete}
    return {"rows": rows, "clusters": sorted(clusters.values(), key=lambda c: (c["site"], c["name"])), "edges": sorted(edges.values(), key=lambda e: e["id"]),
            "counts": counts, "capacity": capacity(rows), "reads": reads, "errors": errors, "not_read": sorted(set(not_read)), "capped": capped, "max_rows": MAX_ROWS,
            "source": source, "incomplete": bool(incomplete), "limits": {"warn_h": warn_h, "crit_h": crit_h, "source": limits_source}, "refresh_s": REFRESH_S,
            "now": _iso(now), "zone": zone, "links": {"ops": base + "ops"}}


def capacity(rows):
    """replicated capacity over rows: ONTAP's total transferred bytes when any row has them, else the last transfer sizes -
    summed over the rows that have a value; the count without one is said; nothing read -> None (never 0)"""
    basis = "total_bytes" if any(r.get("total_bytes") is not None for r in rows) else ("last_size" if any(r.get("last_size") is not None for r in rows) else "none")
    have = [r[basis] for r in rows if basis != "none" and r.get(basis) is not None]
    return {"bytes": sum(have) if have else None, "basis": basis, "with": len(have), "without": len(rows) - len(have),
            "label": {"total_bytes": "total bytes transferred (ONTAP total-transfer-bytes)", "last_size": "sum of the last transfer sizes (total bytes not read)",
                      "none": "not read (an older ONTAP)"}[basis]}


def dur_text(seconds):
    if seconds is None:
        return "?"
    s = int(seconds)
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m = s // 60
    if d:
        return "%dd %dh" % (d, h)
    if h:
        return "%dh %02dm" % (h, m)
    return "%dm" % m if m else "%ds" % s


STATIC = ("snapmirror.js", "snapmirror.css")


def page_body(base, statics, test=False, show_ops=True):
    """the page's body (the shell is site_portal.shell): the script draws it from /api/ops/snapmirror"""
    v = lambda n: statics.get(n, "")   # noqa: E731
    return ('<div id="snapmirror" class="sm-root" data-src="%sapi/ops/snapmirror" data-base="%s" data-ops="%s" data-refresh="%d"%s>'
            '<p class="note" id="sm-wait">Reading SnapMirror relationships from the live ONTAP reads\u2026</p></div>'
            '<noscript><p class="note warn">The SnapMirror page draws with a script: turn scripts on for this site.</p></noscript>'
            '<script src="%sstatic/ops-kit.js?v=%s" defer></script><script src="%sstatic/snapmirror.js?v=%s" defer></script>'
            % (base, base, base + "ops" if show_ops else "", REFRESH_S, ' data-test="1"' if test else "", base, v("ops-kit.js"), base, v("snapmirror.js")))


def page_head(base, statics):
    return ('<link rel="stylesheet" href="%sstatic/ops-kit.css?v=%s"><link rel="stylesheet" href="%sstatic/snapmirror.css?v=%s">'
            % (base, statics.get("ops-kit.css", ""), base, statics.get("snapmirror.css", "")))
