"""1.157.0: Operations > SnapMirror (/portal/ops/snapmirror, /portal/api/ops/snapmirror): every SnapMirror relationship the
portal knows, like ONTAP's "Volume Relationships" view - read-only, for information. The rows come from the same sources
as the VI & NetApp dashboard: the live ONTAP reads of the wall collector (wall_live.OntapSource: snapmirror + the source
side snapmirror_src) first, then the report database's newest NetApp - refresh volume list run (part snapmirror, its
uncapped "all" list - older runs only have the capped rows) for whatever the live reads did not show. Each row says where
it came from and how old that read is. Standard library only; no action here (no Expand, no Run)."""
import datetime
import re
import time

REFRESH_S = 45                                   # the page asks again this often (the dashboard's pace)
LATE_S, STALE_S = 180, 600                       # a live read older than this is late / stale (ops_model's _fresh_state)
WARN_H, CRIT_H = 24.0, 48.0                      # lag limits when the wall's options do not say
MAX_ROWS = 20000                                 # a sane safety maximum; the page says when it is hit
RANK = {"critical": 0, "warning": 1, "unknown": 2, "ok": 3}


def _f(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _epoch(v):
    """an ISO time or seconds -> epoch seconds, else None"""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    s = str(v or "").strip()
    if not s:
        return None
    try:
        t = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=datetime.timezone.utc)
    return t.timestamp()


def _iso(ts):
    return datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if ts is not None else ""


def split_path(path):
    """'svm1:vol1', 'svm1:' (SVM-DR), 'cluster-a://svm1/vol1' -> (cluster, svm, volume)"""
    p = str(path or "").strip()
    cl = ""
    if "://" in p:
        cl, p = p.split("://", 1)
        p = p.replace("/", ":", 1)
    svm, _, vol = p.partition(":")
    return cl, svm, vol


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
    """-> (st, word): the dashboard's SnapMirror rule (plugins/filter/ontap_live_filters._sm_row): broken off / unhealthy /
    lag over the critical limit = critical; lag over the warning limit or twice the schedule, paused, quiesced,
    uninitialized, out of sync = warning; a transfer = ok "Transferring"; nothing read = unknown, never green."""
    st_l = str(state or "").lower().replace("-", "_")
    status_l = str(status or "").lower()
    transferring = "transferring" in status_l or status_l in ("finalizing", "preparing")
    behind = lag_s is not None and (lag_s >= warn_s or (per_s and lag_s > 2 * per_s))
    if healthy is False or st_l == "broken_off" or (lag_s is not None and lag_s >= crit_s):
        return "critical", "Broken off" if st_l == "broken_off" else ("Unhealthy" if healthy is False else "Lagging")
    if behind or st_l in ("paused", "quiesced", "uninitialized", "out_of_sync"):
        return "warning", "Lagging" if behind else st_l.replace("_", " ").capitalize()
    if transferring:
        return "ok", "Transferring"
    if healthy is None and lag_s is None and not st_l:
        return "unknown", "Not read"
    return "ok", "Healthy"


def _row_live(m, cluster, warn_s, crit_s, src_side=False):
    """a wall_live OntapSource snapshot row (snap["snapmirror"] or snap["snapmirror_src"]) -> the page's row"""
    src, dst = str(m.get("src") or ""), str(m.get("dst") or "")
    pc_s, ps, pv = split_path(src)
    pc_d, pd, pvd = split_path(dst)
    ptype = str(m.get("ptype") or "")
    typ = str(m.get("type") or "") or ptype
    if src_side:
        st, word = "unknown", "Not read"
        why = "seen from the source only (destination cluster not read)"
    else:
        st, word = judge(m.get("state"), m.get("healthy"), _f(m.get("lag_s")), m.get("status"), None, warn_s, crit_s)
        why = str(m.get("why") or "")
    return {
        "st": st, "word": word, "kind": kind_of(src, dst, typ, ptype), "type": typ.upper() if len(typ) <= 4 else typ,
        "src": src, "dst": dst,
        "src_cluster": str(m.get("src_cluster") or "") or pc_s or cluster, "src_svm": str(m.get("src_svm") or "") or ps, "src_vol": pv,
        "dst_cluster": str(m.get("dst_cluster") or "") or pc_d or ("" if src_side else cluster), "dst_svm": str(m.get("dst_svm") or "") or pd, "dst_vol": pvd,
        "state": str(m.get("state") or ""), "status": str(m.get("status") or ""), "prog": _f(m.get("prog")),
        "lag": _f(m.get("lag_s")), "per": None, "sched": str(m.get("sched") or ""), "policy": str(m.get("policy") or ""), "ptype": ptype,
        "last": str(m.get("last") or ""), "last_size": _f(m.get("prog")) if not src_side else None, "last_dur": _f(m.get("last_dur_s")),
        "total_bytes": _f(m.get("total_bytes")), "total_secs": _f(m.get("total_secs")), "last_type": str(m.get("last_type") or ""),
        "why": why[:300], "seen": "source" if src_side else "destination", "from": "live",
    }


def _row_db(r):
    """a report-database part row (the filter's _sm_row / _sm_src_row, or an older run's shorter row) -> the page's row"""
    src, dst = str(r.get("src") or ""), str(r.get("dst") or "")
    pc_s, ps, pv = split_path(src)
    pc_d, pd, pvd = split_path(dst)
    st = str(r.get("st") or "unknown")
    word = str(r.get("word") or "") or ("Not read" if st == "unknown" else st.capitalize())
    typ, ptype = str(r.get("type") or ""), str(r.get("ptype") or "")
    return {
        "st": st if st in RANK else "unknown", "word": word, "kind": str(r.get("kind") or "") or kind_of(src, dst, typ, ptype), "type": typ,
        "src": src, "dst": dst,
        "src_cluster": str(r.get("src_cluster") or "") or pc_s, "src_svm": str(r.get("src_svm") or "") or ps, "src_vol": str(r.get("src_vol") or "") or pv,
        "dst_cluster": str(r.get("dst_cluster") or "") or pc_d or str(r.get("dc") or ""), "dst_svm": str(r.get("dst_svm") or "") or pd, "dst_vol": str(r.get("dst_vol") or "") or pvd,
        "state": str(r.get("state") or ""), "status": str(r.get("status") or ""), "prog": _f(r.get("prog")),
        "lag": _f(r.get("lag")), "per": _f(r.get("per")), "sched": str(r.get("sched") or ""), "policy": str(r.get("policy") or ""), "ptype": ptype,
        "last": str(r.get("last") or ""), "last_size": _f(r.get("last_size")), "last_dur": _f(r.get("last_dur")),
        "total_bytes": _f(r.get("total_bytes")), "total_secs": _f(r.get("total_secs")), "last_type": str(r.get("last_type") or ""),
        "why": str(r.get("why") or "")[:300], "seen": str(r.get("seen") or "destination"), "from": "report_db",
    }


def build_doc(view=None, nal_model=None, nal_stale="", nal_read_at=None, nal_reading=False, opts=None, now=None, zone="UTC", base="/portal/"):
    """-> the page's JSON: rows (every relationship, problems first), clusters (name, site), edges (source cluster ->
    destination cluster: count, worst state, transferring), counts, capacity (sum + which field), reads (each source's
    time and age), limits, refresh_s."""
    now = time.time() if now is None else float(now)
    o = opts if isinstance(opts, dict) else {}
    warn_h = float(o.get("snapmirror_lag_warn_hours", o.get("lag_warn_hours", WARN_H)) or WARN_H)
    crit_h = float(o.get("snapmirror_lag_crit_hours", o.get("lag_crit_hours", CRIT_H)) or CRIT_H)
    warn_s, crit_s = warn_h * 3600.0, crit_h * 3600.0
    site_pat = str(o.get("site_pattern") or "")
    rows, seen, reads, errors = [], {}, [], []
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
            errors.append("%s: %s" % (name, str(src.get("why") or "not read")))
            continue
        live_ok += 1
        stale = fresh == "stale"
        for side, lst in (("snapmirror", snap.get("snapmirror")), ("snapmirror_src", snap.get("snapmirror_src"))):
            if lst is None:
                if side == "snapmirror":
                    errors.append("%s: SnapMirror not read whole" % name)
                continue
            for m in lst:
                if not isinstance(m, dict):
                    continue
                r = _row_live(m, cluster, warn_s, crit_s, src_side=(side == "snapmirror_src"))
                k = (r["src"].lower(), r["dst"].lower())
                if not r["src"] and not r["dst"]:
                    continue
                if k in seen:
                    if seen[k]["seen"] == "source" and r["seen"] == "destination":
                        rows[rows.index(seen[k])] = r             # the destination's view wins over the source's listing
                        seen[k] = r
                    continue
                r["stale"] = stale
                r["read_at"] = _iso(at)
                seen[k] = r
                rows.append(r)
    # the report database's newest run: what the live reads did not show (and everything, when there is no live source)
    db_run = (nal_model or {}).get("run") if isinstance(nal_model, dict) else None
    db_at = _epoch((db_run or {}).get("read_at")) if db_run else None
    db_age = max(0.0, now - db_at) if db_at is not None else None
    db_added = 0
    if isinstance(nal_model, dict) and not nal_model.get("empty"):
        part = ((nal_model.get("parts") or {}).get("snapmirror")) if isinstance(nal_model.get("parts"), dict) else None
        part = part if isinstance(part, dict) else {}
        lst = part.get("all") if isinstance(part.get("all"), list) else (part.get("rows") or [])
        capped_note = ""
        if "all" not in part and lst:
            capped_note = "the report database's run keeps the first %d rows only (an older release wrote it): the next NetApp - refresh volume list run keeps every relationship" % len(lst)
        for r in lst:
            if not isinstance(r, dict):
                continue
            x = _row_db(r)
            k = (x["src"].lower(), x["dst"].lower())
            if k in seen or (not x["src"] and not x["dst"]):
                continue
            x["stale"] = bool(db_run and db_run.get("old")) or bool(nal_stale)
            x["read_at"] = _iso(db_at)
            seen[k] = x
            rows.append(x)
            db_added += 1
        reads.append({"source": "report_db", "name": "Report database (NetApp - refresh volume list)", "cluster": "",
                      "state": "error" if nal_stale else ("ok" if db_at is not None else "never"),
                      "fresh": "stale" if (nal_stale or (db_run and db_run.get("old"))) else ("ok" if db_at is not None else "stale"),
                      "at": _iso(db_at), "age_s": round(db_age, 1) if db_age is not None else None, "why": str(nal_stale or ""), "rows_added": db_added})
        if capped_note:
            errors.append(capped_note)
        if part.get("all_capped"):
            errors.append("more than %d relationships: the list was cut at %d" % (MAX_ROWS, MAX_ROWS))
        for e in part.get("errors") or []:
            errors.append(str(e))
    elif nal_model is not None or nal_stale or nal_reading:
        reads.append({"source": "report_db", "name": "Report database (NetApp - refresh volume list)", "cluster": "", "state": "never" if not nal_stale else "error",
                      "fresh": "stale", "at": "", "age_s": None,
                      "why": str(nal_stale or ("reading" if nal_reading else "no NetApp - refresh volume list run yet")), "rows_added": 0})
    capped = len(rows) > MAX_ROWS
    if capped:
        errors.append("more than %d relationships: the page shows the first %d (problems first)" % (MAX_ROWS, MAX_ROWS))
    rows.sort(key=lambda x: (RANK.get(x["st"], 3), 0 if x["word"] == "Transferring" else 1, -(x["lag"] or 0), x["dst_cluster"], x["dst"]))
    rows = rows[:MAX_ROWS]
    # clusters, sites and the map's edges
    clusters = {}
    for r in rows:
        for c in (r["src_cluster"], r["dst_cluster"]):
            if c and c not in clusters:
                clusters[c] = {"name": c, "site": site_of(c, site_pat)}
    for key, src in ontap:
        snap = src.get("snap") if isinstance(src.get("snap"), dict) else {}
        c = str(snap.get("cluster") or src.get("name") or key)
        if c and c not in clusters:
            clusters[c] = {"name": c, "site": site_of(c, site_pat)}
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
              "source_only": sum(1 for r in rows if r["seen"] == "source"), "stale": sum(1 for r in rows if r.get("stale"))}
    total = [r["total_bytes"] for r in rows if r["total_bytes"] is not None]
    last = [r["last_size"] for r in rows if r["last_size"] is not None]
    if total:
        cap = {"bytes": sum(total), "basis": "total_bytes", "label": "total bytes transferred (ONTAP total-transfer-bytes)", "rows": len(total), "of": len(rows)}
    elif last:
        cap = {"bytes": sum(last), "basis": "last_size", "label": "sum of the last transfer sizes (total bytes not read)", "rows": len(last), "of": len(rows)}
    else:
        cap = {"bytes": None, "basis": "none", "label": "not read (an older ONTAP or run)", "rows": 0, "of": len(rows)}
    src_kind = "live" if live_ok else ("report_db" if db_added else "none")
    return {"rows": rows, "clusters": sorted(clusters.values(), key=lambda c: (c["site"], c["name"])), "edges": sorted(edges.values(), key=lambda e: e["id"]),
            "counts": counts, "capacity": cap, "reads": reads, "errors": errors, "capped": capped, "max_rows": MAX_ROWS,
            "source": src_kind, "limits": {"warn_h": warn_h, "crit_h": crit_h, "source": "portal_wall_snapmirror_lag_warn_hours / portal_wall_snapmirror_lag_crit_hours - the VI & NetApp dashboard's"}, "refresh_s": REFRESH_S, "now": _iso(now), "zone": zone,
            "links": {"ops": base + "ops"}}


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
            '<p class="note" id="sm-wait">Reading SnapMirror relationships (live ONTAP, then the report database)\u2026</p></div>'
            '<noscript><p class="note warn">The SnapMirror page draws with a script: turn scripts on for this site.</p></noscript>'
            '<script src="%sstatic/ops-kit.js?v=%s" defer></script><script src="%sstatic/snapmirror.js?v=%s" defer></script>'
            % (base, base, base, REFRESH_S, ' data-test="1"' if test else "", base, v("ops-kit.js"), base, v("snapmirror.js")))


def page_head(base, statics):
    return ('<link rel="stylesheet" href="%sstatic/ops-kit.css?v=%s"><link rel="stylesheet" href="%sstatic/snapmirror.css?v=%s">'
            % (base, statics.get("ops-kit.css", ""), base, statics.get("snapmirror.css", "")))
