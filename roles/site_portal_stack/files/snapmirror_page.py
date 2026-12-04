"""1.157.0: Operations > SnapMirror (/portal/ops/snapmirror, /portal/api/ops/snapmirror): every SnapMirror relationship the
portal's live ONTAP reads know (wall_live.OntapSource: the destination side, the best-effort source side
snapmirror_src and the cluster schedules), like ONTAP's "Volume Relationships" view - read-only, for information. ONE
source: the live read the VI & NetApp dashboard uses; a cluster not read live is said so (its relationships are not shown
as healthy from anywhere else). ONE health judge (judge) for this page and the dashboard's live rows. Standard library
only; no action here (no Expand, no Run)."""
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
        "last": str(m.get("last") or ""), "last_size": _f(m.get("prog")) if not src_side else None, "last_dur": _f(m.get("last_dur_s")),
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


def _row_db(r, scheds_unused, warn_s, crit_s):
    """a report-database row (plugins/filter/ontap_live_filters._sm_row, the newest NetApp - refresh volume list run) -> the
    page's row, judged AGAIN by the one judge with the portal's limits and the row's schedule period (the report's own
    limits may differ)"""
    src, dst = str(r.get("src") or ""), str(r.get("dst") or "")
    pc_s, ps, pv = split_path(src)
    pc_d, pd, pvd = split_path(dst)
    typ, ptype, cluster = str(r.get("type") or ""), str(r.get("ptype") or ""), str(r.get("dc") or "")
    seen = str(r.get("seen") or "destination")
    if seen == "source":
        st, word = "unknown", "Unknown"
    else:
        st, word = judge(r.get("state"), r.get("healthy"), r.get("lag"), r.get("status"), _f(r.get("per")), warn_s, crit_s)
    return {
        "st": st, "word": word, "kind": str(r.get("kind") or "") or kind_of(src, dst, typ, ptype), "type": typ, "src": src, "dst": dst,
        "src_cluster": str(r.get("src_cluster") or "") or pc_s, "src_svm": str(r.get("src_svm") or "") or ps, "src_vol": str(r.get("src_vol") or "") or pv,
        "dst_cluster": str(r.get("dst_cluster") or "") or pc_d or cluster, "dst_svm": str(r.get("dst_svm") or "") or pd, "dst_vol": str(r.get("dst_vol") or "") or pvd,
        "state": str(r.get("state") or ""), "status": str(r.get("status") or ""), "prog": _f(r.get("prog")),
        "lag": _f(r.get("lag")), "per": _f(r.get("per")), "sched": str(r.get("sched") or ""), "policy": str(r.get("policy") or ""), "ptype": ptype,
        "last": str(r.get("last") or ""), "last_size": _f(r.get("last_size")), "last_dur": _f(r.get("last_dur")),
        "total_bytes": _f(r.get("total_bytes")), "total_secs": _f(r.get("total_secs")), "last_type": str(r.get("last_type") or ""),
        "why": str(r.get("why") or "")[:300], "seen": seen, "from": "report_db", "reported_by": [cluster],
    }


def build_doc(view=None, opts=None, now=None, zone="UTC", base="/portal/", db=None, **_ignored):
    """-> the page's JSON: rows (every relationship of the live reads, problems first), clusters (name, site), edges
    (source cluster -> destination cluster: count, worst state, transferring), counts, capacity (sum + which field),
    reads (each cluster's time, age, state), errors (a cluster not read, a list not read whole), limits, refresh_s.
    db (optional): {rows: the newest report run's SnapMirror rows (the filter's), read_at: when it was read (epoch or ISO),
    old_minutes: a run older than this is stale, setting: that setting's name, why: the DB's error} - used, at CLUSTER level
    only, for a cluster that has NO live read at all (never both sources for one cluster)."""
    now = time.time() if now is None else float(now)
    o = opts if isinstance(opts, dict) else {}
    warn_h = float(o.get("snapmirror_lag_warn_hours", WARN_H) or WARN_H)
    crit_h = float(o.get("snapmirror_lag_crit_hours", CRIT_H) or CRIT_H)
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
        reads.append({"source": "live", "name": "ONTAP " + name, "cluster": cluster, "state": state, "fresh": fresh,
                      "at": _iso(at), "age_s": round(age, 1) if age is not None else None, "why": str(src.get("why") or "")})
        if state != "ok" or not snap:
            not_read.append(cluster)
            errors.append("cluster %s not read (%s): its relationships are not shown%s" % (
                cluster, str(src.get("why") or "no read yet"), (" - last good read %s" % _iso(at)) if at is not None else ""))
            continue
        live_ok += 1
        stale = fresh == "stale"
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
                r["read_at"] = _iso(at)
                k = (norm_path(r["src"]), norm_path(r["dst"]))
                if k in seen:
                    win = _merge(seen[k], r)
                    if win is not seen[k]:
                        rows[rows.index(seen[k])] = win
                        seen[k] = win
                    continue
                seen[k] = r
                rows.append(r)
    # the report database for the clusters without any live read (cluster level: a cluster read live never mixes DB rows in)
    db = db if isinstance(db, dict) else {}
    db_at = db.get("read_at")
    if isinstance(db_at, str):
        try:
            db_at = datetime.datetime.fromisoformat(db_at.replace("Z", "+00:00")).timestamp()
        except ValueError:
            db_at = None
    db_at = _f(db_at)
    db_age = max(0.0, now - db_at) if db_at is not None else None
    old_min = int(db.get("old_minutes") or 60)
    db_stale = db_age is None or db_age > old_min * 60
    live_clusters = set(str((s.get("snap") or {}).get("cluster") or s.get("name") or k) for k, s in ontap if isinstance(s.get("snap"), dict) and s.get("snap"))
    db_clusters, db_rows_n = {}, 0
    for r in db.get("rows") or []:
        if not isinstance(r, dict):
            continue
        cluster = str(r.get("dc") or "")
        if not cluster or cluster in live_clusters:
            continue
        x = _row_db(r, None, warn_s, crit_s)
        if not x["src"] and not x["dst"]:
            continue
        x["stale"], x["read_at"], x["age_s"] = db_stale, _iso(db_at), round(db_age, 1) if db_age is not None else None
        db_clusters[cluster] = db_clusters.get(cluster, 0) + 1
        db_rows_n += 1
        k = (norm_path(x["src"]), norm_path(x["dst"]))
        if k in seen:
            win = _merge(seen[k], x)
            if win is not seen[k]:
                rows[rows.index(seen[k])] = win
                seen[k] = win
            continue
        seen[k] = x
        rows.append(x)
    if db.get("rows") is not None or db.get("why"):
        reads.append({"source": "report_db", "name": "Report database (NetApp - refresh volume list)", "cluster": "", "state": "error" if db.get("why") else ("ok" if db_at is not None else "never"),
                      "fresh": "stale" if db_stale else "ok", "at": _iso(db_at), "age_s": round(db_age, 1) if db_age is not None else None,
                      "why": str(db.get("why") or ""), "clusters": sorted(db_clusters), "rows_added": db_rows_n, "old_minutes": old_min, "setting": str(db.get("setting") or "portal_netapp_old_minutes")})
    for c in db_clusters:
        if c in not_read:
            not_read.remove(c)
        errors.append("cluster %s: no live read - %d relationship(s) from the report database, read %s%s" % (
            c, db_clusters[c], _iso(db_at) or "never", " (stale: older than %d min, %s)" % (old_min, db.get("setting") or "portal_netapp_old_minutes") if db_stale else ""))
    capped = len(rows) > MAX_ROWS
    if capped:
        errors.append("more than %d relationships: the page shows the first %d (problems first)" % (MAX_ROWS, MAX_ROWS))
    rows.sort(key=lambda x: (RANK.get(x["st"], 3), 0 if x["word"] == "Transferring" else 1, -(x["lag"] or 0), x["dst_cluster"], x["dst"]))
    rows = rows[:MAX_ROWS]
    clusters = {}

    def add_cluster(c):
        if c and c not in clusters:
            clusters[c] = {"name": c, "site": site_of(c, site_pat), "read": c not in not_read, "from": "report_db" if c in db_clusters else "live",
                           "read_at": _iso(db_at) if c in db_clusters else "", "age_s": (round(db_age, 1) if db_age is not None else None) if c in db_clusters else None,
                           "stale": db_stale if c in db_clusters else False}
    for r in rows:
        add_cluster(r["src_cluster"])
        add_cluster(r["dst_cluster"])
    for key, src in ontap:
        snap = src.get("snap") if isinstance(src.get("snap"), dict) else {}
        add_cluster(str(snap.get("cluster") or src.get("name") or key))
    edges = {}
    for i, r in enumerate(rows):
        r["id"] = "sm%d" % i
        r["src_site"] = clusters.get(r["src_cluster"], {}).get("site", "") if r["src_cluster"] else ""
        r["dst_site"] = clusters.get(r["dst_cluster"], {}).get("site", "") if r["dst_cluster"] else ""
        r["lag_text"] = dur_text(r["lag"])
        r["transferring"] = r["word"] == "Transferring"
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
              "both": sum(1 for r in rows if r.get("both")), "clusters_not_read": len(set(not_read)), "incomplete": incomplete,
              "db_rows": db_rows_n, "db_clusters": len(db_clusters)}
    return {"rows": rows, "clusters": sorted(clusters.values(), key=lambda c: (c["site"], c["name"])), "edges": sorted(edges.values(), key=lambda e: e["id"]),
            "counts": counts, "capacity": capacity(rows), "reads": reads, "errors": errors, "not_read": sorted(set(not_read)), "capped": capped, "max_rows": MAX_ROWS,
            "source": "live" if live_ok else ("report_db" if db_rows_n else "none"), "limits": {"warn_h": warn_h, "crit_h": crit_h, "source": LIMITS_SOURCE}, "refresh_s": REFRESH_S,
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


def page_body(base, statics, test=False):
    """the page's body (the shell is site_portal.shell): the script draws it from /api/ops/snapmirror"""
    v = lambda n: statics.get(n, "")   # noqa: E731
    return ('<div id="snapmirror" class="sm-root" data-src="%sapi/ops/snapmirror" data-base="%s" data-ops="%sops" data-refresh="%d"%s>'
            '<p class="note" id="sm-wait">Reading SnapMirror relationships from the live ONTAP reads\u2026</p></div>'
            '<noscript><p class="note warn">The SnapMirror page draws with a script: turn scripts on for this site.</p></noscript>'
            '<script src="%sstatic/ops-kit.js?v=%s" defer></script><script src="%sstatic/snapmirror.js?v=%s" defer></script>'
            % (base, base, base, REFRESH_S, ' data-test="1"' if test else "", base, v("ops-kit.js"), base, v("snapmirror.js")))


def page_head(base, statics):
    return ('<link rel="stylesheet" href="%sstatic/ops-kit.css?v=%s"><link rel="stylesheet" href="%sstatic/snapmirror.css?v=%s">'
            % (base, statics.get("ops-kit.css", ""), base, statics.get("snapmirror.css", "")))
