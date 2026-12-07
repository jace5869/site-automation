# -*- coding: utf-8 -*-
"""The portal's NetApp page (/portal/netapp): what NetApp - refresh volume list keeps in the report database
(roles/ontap_report/tasks/live_db.yml). ontap_live_payload makes one run's rows - every volume the list read (the ones the
expand job offers with their survey choice, the others with their reason), every aggregate, and, when the health parts were
read (ontap_live_health, ontap_live_perf), SnapMirror, the nodes, the disks, the error events and the busiest volumes and
LUNs - each part with what could not be read. GET only; the growth and the days come later, from the database's points
(site_ontap_live_db)."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

import datetime
import importlib.util
import os
import re
import sys

try:
    from ansible.module_utils import site_ontap_expand as X
except ImportError:                     # the unit tests
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "module_utils"))
    import site_ontap_expand as X

# the health report's own readers of ONTAP's answers (times, lags, LDAP), loaded by its path (a filter is not a package)
_spec = importlib.util.spec_from_file_location("ontap_filters_for_live", os.path.join(os.path.dirname(os.path.abspath(__file__)), "ontap_filters.py"))
OF = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(OF)

ROWS_MAX = 50                           # rows of a health part kept (problems first); the counts are of all
SEV = {"emergency": ("critical", "Emergency"), "alert": ("critical", "Alert"), "error": ("warning", "Error")}



def _opt(v):
    """a size that may not have been read: None stays None (1.130.0: never 0 - "all of it free" or "0 % used")"""
    return None if v is None else int(v)

def _recs(c, key):
    return ((c.get("data") or {}).get(key) or {}).get("records") or []


def _err(c, keys):
    """what of keys could not be read on this cluster (one line each)"""
    out = []
    for k in keys:
        d = (c.get("data") or {}).get(k) or {}
        if d.get("error"):
            out.append("%s: %s not read - %s" % (c["_name"], k, str(d["error"])[:200]))
        elif d.get("truncated"):
            out.append("%s: %s - only the first %d records were read" % (c["_name"], k, len(d.get("records") or [])))
    return out


def _key(e):
    return (str(e.get("address") or "").lower(), e.get("svm") or "", e.get("volume") or "", e.get("lun") or "")


def _iso(t):
    return t.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if t else ""


def period_seconds(s):
    """A cluster schedule ({name, type, cron, interval}) -> about how often it runs (seconds), or None."""
    if not isinstance(s, dict):
        return None
    if s.get("interval"):
        return OF.duration_seconds(s["interval"])
    cron = s.get("cron")
    if not isinstance(cron, dict) or not cron:
        return None                 # Neon 1.127.x P2: no interval and no cron read (an older ONTAP's fallback fields) - not known, never "every minute"
    mins, hours = cron.get("minutes") or [], cron.get("hours") or []
    days, wdays, months = cron.get("days") or [], cron.get("weekdays") or [], cron.get("months") or []
    if months:
        return 365 * 86400 // max(1, len(months))
    if days:
        return 30 * 86400 // max(1, len(days))
    if wdays:
        return 7 * 86400 // max(1, len(wdays))
    if hours:
        return 86400 // max(1, len(hours))
    return 3600 // max(1, len(mins)) if mins else 60


def _split_path(path):
    """'svm1:vol1', 'svm1:' (SVM-DR), 'cluster-a://svm1/vol1', 'cluster-a:svm1:vol1' -> (cluster, svm, volume)"""
    p = str(path or "").strip()
    cl = ""
    if "://" in p:
        cl, p = p.split("://", 1)
        p = p.replace("/", ":", 1)
    parts = p.split(":")
    if len(parts) > 2:                                         # a cluster name in front: the last two parts are the path
        cl, parts = cl or parts[0], parts[-2:]
    return cl, parts[0], parts[1] if len(parts) > 1 else ""


def _norm_path(path):
    """the dedupe form: svm:volume, no cluster, case folded"""
    _, svm, vol = _split_path(path)
    return "%s:%s" % (svm.casefold(), vol.casefold())


def _num(v):
    """a byte count ONTAP gives as a number or a digit string -> int, else None (never 0 for "not read")"""
    if v in (None, "", "-"):
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(v)
    t = str(v).strip()
    return int(t) if t.isdigit() else None


def sm_kind(path_src, path_dst, typ, ptype):
    """What kind of relationship (ONTAP's "Volume Relationships" types): SVM-DR (a path ending in ':'), Consistency group
    ('/cg/' in the path), Load-sharing (LS), Synchronous (sync policies), Vault, Mirror-vault, else Mirror; typ: the CLI's
    type (DP, XDP, LS, TDP, RST) or the REST policy type, ptype: the policy type (async-mirror, vault, mirror-vault, sync-mirror,
    strict-sync-mirror, automated-failover, async, sync, continuous)."""
    t, pt = str(typ or "").strip().lower(), str(ptype or "").strip().lower()
    for p in (path_src, path_dst):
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
    if pt == "mirror-vault" or pt == "mirror_vault":
        return "Mirror-vault"
    return "Mirror"


def sm_judge(state, healthy, lag_s, status, per_s, warn_s, crit_s):
    """THE SnapMirror health rule - the same text as the portal's snapmirror_page.judge (the SnapMirror page and the VI & NetApp
    dashboard's live rows; the portal cannot import a filter plugin, tests/test_snapmirror_page.py keeps the two equal):
    broken off, healthy false, or lag >= the critical limit = critical; lag >= the warning limit or over twice the schedule
    period, paused, quiesced, uninitialized, out of sync = warning; health and lag both not read = unknown (grey, never green -
    a running transfer alone is "Transferring" but still unknown); a running transfer = ok "Transferring"; else ok "Healthy"."""
    st_l = str(state or "").lower().replace("-", "_")
    status_l = str(status or "").lower()
    transferring = "transferring" in status_l or status_l in ("finalizing", "preparing")
    lag = float(lag_s) if isinstance(lag_s, (int, float)) and not isinstance(lag_s, bool) else None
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


def _sm_row(r, cli, c, scheds, lw, lc):
    """one SnapMirror record (CLI or REST) read on its destination cluster c -> the page's row"""
    if cli:
        src, dst, state, status = r.get("source_path"), r.get("destination_path"), r.get("state", ""), r.get("status", "")
        healthy, lag = OF.as_bool(r.get("healthy")), OF.duration_seconds(r.get("lag_time"))
        last, why, sched = r.get("last_transfer_end_timestamp"), r.get("unhealthy_reason") or r.get("last_transfer_error") or "", r.get("schedule") or ""
        prog, policy, typ, ptype = r.get("total_progress"), r.get("policy") or "", r.get("type") or "", r.get("policy_type") or ""
        src_svm, dst_svm = r.get("source_vserver") or "", r.get("destination_vserver") or ""
        src_cl, dst_cl = "", ""
        last_size, last_dur = _num(r.get("last_transfer_size")), OF.duration_seconds(r.get("last_transfer_duration"))
        total_bytes, total_secs, last_type = _num(r.get("total_transfer_bytes")), OF.duration_seconds(r.get("total_transfer_time_secs")), r.get("last_transfer_type") or ""
    else:
        src, dst, state = OF.g(r, "source.path"), OF.g(r, "destination.path"), r.get("state", "")
        status = OF.g(r, "transfer.state", "") or ""
        healthy, lag = OF.as_bool(r.get("healthy")), OF.duration_seconds(r.get("lag_time"))
        last, prog, sched = OF.g(r, "transfer.end_time"), OF.g(r, "transfer.bytes_transferred"), OF.g(r, "transfer_schedule.name", "") or ""
        why = "; ".join(x.get("message", "") for x in (r.get("unhealthy_reason") or []) if isinstance(x, dict))
        policy, ptype, typ = OF.g(r, "policy.name", "") or "", OF.g(r, "policy.type", "") or "", OF.g(r, "policy.type", "") or ""
        src_svm, dst_svm = OF.g(r, "source.svm.name", "") or "", OF.g(r, "destination.svm.name", "") or ""
        src_cl, dst_cl = OF.g(r, "source.cluster.name", "") or "", OF.g(r, "destination.cluster.name", "") or ""
        last_size, last_dur = _num(OF.g(r, "transfer.bytes_transferred")), OF.duration_seconds(OF.g(r, "transfer.total_duration"))
        total_bytes, total_secs, last_type = _num(r.get("total_transfer_bytes")), OF.duration_seconds(r.get("total_transfer_duration")), r.get("last_transfer_type") or ""
    pc_s, ps, pv = _split_path(src)
    pc_d, pd, pvd = _split_path(dst)
    src_svm, dst_svm = src_svm or ps, dst_svm or pd
    src_cl = src_cl or pc_s or ("" if cli else c["_name"])     # REST leaves the local side's cluster out: it is the reader; the CLI never says
    dst_cl = dst_cl or pc_d or c["_name"]                      # read on the destination cluster
    per = scheds.get(sched) if sched else None
    st, word = sm_judge(state, healthy, lag, status, per, lw, lc)
    transferring = word == "Transferring"
    ptxt = ""
    if transferring and prog not in (None, ""):
        ptxt = "%s moved so far" % OF.human_bytes(prog) if str(prog).isdigit() else str(prog)
    return {"st": st, "word": word, "src": src or "", "dst": dst or "", "dc": c["_name"], "addr": c.get("address") or "", "state": str(state), "why": str(why)[:300] or ptxt,
            "lag": lag, "sched": sched, "per": per, "last": _iso(OF.parse_time(last)),
            # 1.157.0: the SnapMirror page's fields
            "healthy": healthy, "policy": str(policy), "ptype": str(ptype), "type": str(typ).upper() if cli else str(typ), "kind": sm_kind(src, dst, typ, ptype),
            "src_cluster": src_cl, "src_svm": src_svm, "src_vol": pv, "dst_cluster": dst_cl, "dst_svm": dst_svm, "dst_vol": pvd,
            "status": str(status), "prog": _num(prog), "last_size": last_size, "last_dur": last_dur,
            "total_bytes": total_bytes, "total_secs": total_secs, "last_type": str(last_type), "seen": "destination"}


def _sm_src_row(r, cli, c):
    """a relationship listed on its SOURCE cluster (snapmirror list-destinations): what the source knows - no health or lag"""
    if cli:
        src, dst = r.get("source_path"), r.get("destination_path")
        typ, ptype, status = r.get("relationship_type") or "", r.get("policy_type") or "", r.get("relationship_status") or ""
        src_svm, dst_svm, prog = r.get("source_vserver") or "", r.get("destination_vserver") or "", r.get("transfer_progress")
        src_cl = dst_cl = ""
    else:
        src, dst = OF.g(r, "source.path"), OF.g(r, "destination.path")
        typ = ptype = OF.g(r, "policy.type", "") or ""
        status, prog = "", None
        src_svm, dst_svm = OF.g(r, "source.svm.name", "") or "", OF.g(r, "destination.svm.name", "") or ""
        src_cl, dst_cl = OF.g(r, "source.cluster.name", "") or "", OF.g(r, "destination.cluster.name", "") or ""
    pc_s, ps, pv = _split_path(src)
    pc_d, pd, pvd = _split_path(dst)
    transferring = "transferring" in str(status).lower()
    return {"st": "unknown", "word": "Transferring" if transferring else "Unknown", "src": src or "", "dst": dst or "", "dc": c["_name"], "addr": c.get("address") or "",
            "state": "", "why": "seen from the source only (destination cluster not read)", "lag": None, "sched": "", "per": None, "last": "",
            "policy": "", "ptype": str(ptype), "type": str(typ).upper() if cli else str(typ), "kind": sm_kind(src, dst, typ, ptype),
            "src_cluster": src_cl or pc_s or c["_name"], "src_svm": src_svm or ps, "src_vol": pv, "dst_cluster": dst_cl or pc_d, "dst_svm": dst_svm or pd, "dst_vol": pvd,
            "status": str(status), "prog": _num(prog), "last_size": None, "last_dur": None, "total_bytes": None, "total_secs": None, "last_type": "",
            "seen": "source"}


SM_RANK = {"critical": 0, "warning": 1, "unknown": 2}


def _sm_worse(x):
    return SM_RANK.get(x["st"], 3), x.get("healthy") is not False


def _sm_answer(cluster, rest):
    data = cluster.get("data") or {}
    keys = (rest + "_cli", rest)
    # Keep known records, prefer a complete list, and break ties in favor of the CLI fields.
    available = [k for k in keys if data.get(k) is not None and (not data[k].get("error") or _recs(cluster, k))]
    if not available:
        return [], _err(cluster, keys) or ["%s: %s not read" % (cluster["_name"], rest)]
    # A later page can fail after earlier pages returned valid records.
    key = min(available, key=lambda k: (not bool(_recs(cluster, k)), bool(data[k].get("error") or data[k].get("truncated"))))
    partial = [k for k in available if _recs(cluster, k) and (data[k].get("error") or data[k].get("truncated"))]
    # Both lists partial: keep both (each with its own fields); the caller keeps the worse row of a relationship.
    picked = partial if len(partial) > 1 and key in partial else [key]
    issues = _err(cluster, picked)
    for k in picked:
        if data[k].get("truncated"):
            issues.append("%s: %s list incomplete: %d+ relationships" % (cluster["_name"], k, len(_recs(cluster, k))))
    return [(r, k == keys[0]) for k in picked for r in _recs(cluster, k)], issues


def _snapmirror_read(cluster):
    error = cluster.get("error") or ""
    if not error:
        answers = [(cluster.get("data") or {}).get(k) for k in ("snapmirror_cli", "snapmirror")]
        if not cluster.get("reachable", True):
            error = "cluster not reached"
        elif not any(answer is not None and not answer.get("error") for answer in answers):
            error = "; ".join(_err(cluster, ("snapmirror_cli", "snapmirror"))) or "SnapMirror list not read"
    return {"cluster": cluster["_name"], "address": cluster.get("address") or "", "error": error}


def _snapmirror(up, o):
    lw, lc = float(o.get("lag_warn_hours", 24)) * 3600, float(o.get("lag_crit_hours", 48)) * 3600
    rows, errs, src_rows = [], [], []
    for c in up:
        recs, issues = _sm_answer(c, "snapmirror")
        errs.extend(issues)
        scheds = dict((s.get("name"), period_seconds(s)) for s in _recs(c, "schedules"))
        mine, both = {}, len(set(cli for _, cli in recs)) > 1
        for i, (r, cli) in enumerate(recs):
            x = _sm_row(r, bool(cli), c, scheds, lw, lc)
            k = (_norm_path(x["src"]), _norm_path(x["dst"])) if both else i
            # the worse row wins; on a tie an explicit "unhealthy" beats a lag (the portal judges lag with its own limits)
            if k not in mine or _sm_worse(x) < _sm_worse(mine[k]):
                mine[k] = x
        rows.extend(mine.values())
        # 1.157.0: the source side (list-destinations) - only what no destination cluster showed
        sources, issues = _sm_answer(c, "snapmirror_src")
        if issues:
            errs.append("%s: source-only relationships may be missing" % c["_name"])
            errs.extend(issues)
        theirs, sboth = {}, len(set(scli for _, scli in sources)) > 1
        for i, (r, scli) in enumerate(sources):
            x = _sm_src_row(r, bool(scli), c)
            k = (_norm_path(x["src"]), _norm_path(x["dst"])) if sboth else i
            if k not in theirs or (x["dst_cluster"] and not theirs[k]["dst_cluster"]):   # one row, the one naming its destination
                theirs[k] = x
        src_rows.extend(theirs.values())
    destinations = {}
    seen = set()
    for x in rows:
        paths = (_norm_path(x["src"]), _norm_path(x["dst"]))
        dest = x["dst_cluster"].casefold()
        destinations.setdefault(paths, {})[dest] = x
        seen.add((paths, dest))
    source_candidates = {}
    src_only = 0
    for x in src_rows:
        paths = (_norm_path(x["src"]), _norm_path(x["dst"]))
        dest = x["dst_cluster"].casefold()
        # A CLI source listing may omit the destination cluster. Match it only if the destination is unambiguous.
        matches = destinations.get(paths, {})
        if not dest and len(matches) == 1:
            dest = next(iter(matches))
        if dest in matches and not matches[dest]["src_cluster"]:
            source_candidates.setdefault((paths, dest), set()).add(x["src_cluster"])
        if (paths, dest) in seen:
            continue
        seen.add((paths, dest))
        rows.append(x)
        src_only += 1
    for (paths, dest), candidates in source_candidates.items():
        if len(candidates) == 1:
            destinations[paths][dest]["src_cluster"] = next(iter(candidates))
    rank = {"critical": 0, "warning": 1, "unknown": 2}
    rows.sort(key=lambda x: (rank.get(x["st"], 3), 0 if x["word"] == "Transferring" else 1, -(x["lag"] or 0), x["dst"]))
    counts = {"all": len(rows), "broken": sum(1 for x in rows if x["st"] == "critical"), "lagging": sum(1 for x in rows if x["st"] == "warning"),
              "transferring": sum(1 for x in rows if x["word"] == "Transferring"), "source_only": src_only,
              "unknown": sum(1 for x in rows if x["st"] == "unknown"), "healthy": sum(1 for x in rows if x["st"] == "ok" and x["word"] != "Transferring")}
    counts["incomplete"] = bool(errs)
    # Keep schedule/state warnings even when the portal uses different absolute lag limits.
    non_lag = dict.fromkeys(("critical", "warning", "unknown", "ok"), 0)
    max_lag = None
    for row in rows:
        if "healthy" not in row:                     # seen from the source only: keep its own state
            non_lag[row["st"]] = non_lag.get(row["st"], 0) + 1
            continue
        st, _ = sm_judge(row["state"], row["healthy"], row["lag"], row["status"], row["per"], float("inf"), float("inf"))
        non_lag[st] += 1
        if st != "critical" and row["lag"] is not None:
            max_lag = row["lag"] if max_lag is None else max(max_lag, row["lag"])
    return {"rows": rows, "counts": counts, "errors": errs, "day_facts": {"states": non_lag, "max_lag": max_lag}}


def _nodes(up, o):
    rows, errs = [], []
    for c in up:
        errs += _err(c, ["nodes", "failover"])
        fo = dict((r.get("node"), r) for r in _recs(c, "failover"))
        for n in _recs(c, "nodes"):
            stt = str(n.get("state") or "?")
            f = fo.get(n.get("name"), {})
            poss = OF.as_bool(f.get("possible")) if f else None
            tko = OF.g(n, "ha.takeover.state")
            if poss is None and tko in ("not_possible", "failed"):
                poss = False
            partner = f.get("partner_name") or OF.g(n, "ha.partners.name", "") or ""
            st = "critical" if stt != "up" else ("warning" if poss is False else "ok")
            rows.append({"st": st, "node": n.get("name") or "", "cluster": c["_name"], "addr": c.get("address") or "", "state": stt, "partner": partner,
                         "takeover": "Yes" if poss else ("No" + (" - " + f["state_description"] if f.get("state_description") else "") if poss is False else "?"),
                         "up_s": int(n["uptime"]) if str(n.get("uptime") or "").isdigit() else None, "model": n.get("model") or ""})
    rows.sort(key=lambda x: ({"critical": 0, "warning": 1}.get(x["st"], 2), x["cluster"], x["node"]))
    return {"rows": rows[:ROWS_MAX * 4], "counts": {"all": len(rows), "down": sum(1 for x in rows if x["state"] != "up")}, "errors": errs}


def _disks(up, o):
    mn = int(o.get("min_spares", 1))
    rows, errs = [], []
    for c in up:
        errs += _err(c, ["disks"])
        per = {}
        for d in _recs(c, "disks"):
            node = OF.g(d, "home_node.name") or OF.g(d, "node.name") or "?"
            p = per.setdefault(node, {"failed": 0, "rebuild": 0, "spares": 0, "shared": 0, "total": 0, "broken": []})
            ct, stt = str(d.get("container_type") or ""), str(d.get("state") or "")
            p["total"] += 1
            p["spares"] += ct == "spare"
            p["shared"] += ct == "shared"
            if stt == "broken" or ct == "broken":
                p["failed"] += 1
                p["broken"].append(str(d.get("name") or "?"))
            elif stt in ("reconstructing", "copy"):
                p["rebuild"] += 1
        for node, p in sorted(per.items()):
            why = []
            if p["broken"]:
                why.append("%s broken" % ", ".join(p["broken"][:3]))
            if p["shared"]:
                # Neon 1.127.x P2: a rebuild on partitioned disks is said too (only the spare count is not judged)
                st = "critical" if p["failed"] else ("warning" if p["rebuild"] else "ok")
                if p["rebuild"]:
                    why.append("rebuilding")
                why.append("partitioned disks (ADP): spare partitions not counted")
            elif p["failed"] or (p["spares"] == 0 and mn > 0):
                st = "critical"
                if p["spares"] == 0 and mn > 0:
                    why.append("no spare disk left")
            elif p["spares"] < mn or p["rebuild"]:
                st = "warning"
                why.append("rebuilding" if p["rebuild"] else "fewer spares than ontap_min_spares (%d)" % mn)
            else:
                st = "ok"
            rows.append({"st": st, "node": node, "cluster": c["_name"], "failed": p["failed"], "rebuild": p["rebuild"],
                         "spares": p["spares"], "shared": p["shared"], "why": "; ".join(why)})
    rows.sort(key=lambda x: ({"critical": 0, "warning": 1}.get(x["st"], 2), x["cluster"], x["node"]))
    return {"rows": rows[:ROWS_MAX * 4], "counts": {"failed": sum(x["failed"] for x in rows), "spares": sum(x["spares"] for x in rows),
                                                    "nodes": len(rows)}, "errors": errs}


def _ems(up, o, now):
    since = now - datetime.timedelta(hours=float(o.get("ems_hours", 24)))
    ignore = [re.compile(x, re.I) for x in o.get("ems_ignore") or []]
    groups, errs, left = {}, [], 0
    for c in up:
        errs += _err(c, ["ems"])
        no_ldap = OF._ldap_unused(c, o.get("ems_ignore_ldap", "auto"))     # pylint: disable=protected-access
        for e in _recs(c, "ems"):
            t = OF.parse_time(e.get("time"))
            sev = str(OF.g(e, "message.severity", "")).lower()
            name = str(OF.g(e, "message.name", ""))
            if (t and t < since) or sev not in SEV:
                continue
            if (no_ldap and "ldap" in name.lower()) or any(x.search(name) for x in ignore):
                left += 1
                continue
            k = (c["_name"], OF.g(e, "node.name", "") or "", name)
            x = groups.setdefault(k, {"n": 0, "t": None, "msg": "", "sev": sev})
            x["n"] += 1
            if t and (x["t"] is None or t >= x["t"]):
                x["t"], x["msg"] = t, str(e.get("log_message") or "")
            if SEV[sev][0] == "critical":
                x["sev"] = sev if x["sev"] == "error" or sev == "emergency" else x["sev"]
    rows = [{"t": _iso(x["t"]), "cluster": k[0], "node": k[1], "ev": k[2], "n": x["n"], "st": SEV[x["sev"]][0], "sev": SEV[x["sev"]][1],
             "msg": x["msg"][:400]} for k, x in groups.items()]
    sev_ord = {"Emergency": 0, "Alert": 1, "Error": 2}
    rows.sort(key=lambda r: r["t"], reverse=True)
    rows.sort(key=lambda r: (0 if r["st"] == "critical" else 1, sev_ord.get(r["sev"], 9)))
    return {"rows": rows[:ROWS_MAX], "counts": {"events": sum(x["n"] for x in groups.values()), "kinds": len(groups), "left_out": left,
                                                 "hours": float(o.get("ems_hours", 24))}, "errors": errs}


def _clusters(cs, nodes, disks):
    out = []
    for c in cs:
        if not c.get("reachable", True) or c.get("error"):
            out.append({"name": c.get("_name") or c.get("address"), "addr": c.get("address") or "", "st": "critical", "why": "not read: %s" % str(c.get("error") or "")[:200]})
            continue
        why, st = [], "ok"
        ns = [n for n in nodes["rows"] if n["cluster"] == c["_name"]]
        if not ns:                                   # its nodes not read: not "healthy", unknown (said)
            st = "unknown"
            why.append("its nodes were not read")
        down = [n["node"] for n in ns if n["state"] != "up"]
        if down:
            st, _ = "critical", why.append("%s down" % ", ".join(down))
        noto = [n["node"] for n in ns if n["st"] == "warning"]
        if noto:
            st = OF.worst([st, "warning"])
            why.append("takeover not possible on %s" % ", ".join(noto))
        for d in [d for d in disks["rows"] if d["cluster"] == c["_name"] and d["st"] != "ok"]:
            st = OF.worst([st, d["st"]])
            why.append("%s: %s" % (d["node"], d["why"] or "disks"))
        for s in _recs(c, "subsystems"):
            if str(s.get("health") or "ok").lower() != "ok":
                st = OF.worst([st, "warning"])
                why.append("subsystem %s: %s" % (s.get("subsystem"), s.get("health")))
        info = (_recs(c, "cluster") or [{}])[0]
        out.append({"name": c["_name"], "addr": c.get("address") or "", "st": st, "why": "; ".join(why)[:300], "ontap": OF.short_version(OF.g(info, "version.full"))
                    if OF.g(info, "version.full") else "", "nodes": len(ns), "up": len(ns) - len(down)})
    return out


def _perf(up, o, ds_of):
    rows, errs, n, dur = [], [], 0, ""
    for c in up:
        errs += _err(c, ["perf_volumes", "perf_luns"])
        lun_vols = set()
        for r in _recs(c, "perf_luns"):
            m = r.get("metric") or {}
            if not m:
                continue
            n += 1
            vol = OF.g(r, "location.volume.name", "") or ""
            lun_vols.add(((r.get("svm") or {}).get("name"), vol))
            rows.append(_perf_row(c, r, m, vol, str(r.get("name") or "").rsplit("/", 1)[-1], ds_of, str(r.get("name") or "")))
            dur = dur or str(m.get("duration") or "")
        for r in _recs(c, "perf_volumes"):
            m = r.get("metric") or {}
            if not m or ((r.get("svm") or {}).get("name"), r.get("name")) in lun_vols:
                continue                    # a volume of LUNs: its LUNs are the rows (a datastore is a LUN)
            n += 1
            rows.append(_perf_row(c, r, m, r.get("name") or "", "", ds_of))
            dur = dur or str(m.get("duration") or "")
    top = int(o.get("perf_top", 10))
    keep = sorted(rows, key=lambda x: -(x["lat"] or 0))[:top] + sorted(rows, key=lambda x: -(x["iops"] or 0))[:top]
    seen, out = set(), []
    for x in keep:
        k = (x["cluster"], x["svm"], x["vol"], x["lun"])
        if k not in seen:
            seen.add(k)
            lw, lc = float(o.get("lat_warn_ms", 10)), float(o.get("lat_crit_ms", 20))
            x["st"] = "critical" if (x["lat"] or 0) >= lc else ("warning" if (x["lat"] or 0) >= lw else "ok")
            out.append(x)
    return {"rows": out, "counts": {"all": n, "sample": dur}, "errors": errs}


def _perf_row(c, r, m, vol, lun, ds_of, lun_path=""):
    lat = OF.g(m, "latency.total")
    iops = OF.g(m, "iops.total")
    thr = OF.g(m, "throughput.total")
    svm = (r.get("svm") or {}).get("name") or ""
    # Neon 1.127.x P2: a LUN's own datastore (two LUNs of one volume can be two datastores); a volume row: its volume's
    a = c["address"].lower()
    ds = ds_of.get((a, svm, vol, lun_path), "") if lun_path else ds_of.get((a, svm, vol, ""), "")
    return {"cluster": c["_name"], "svm": svm, "vol": vol, "lun": lun, "ds": ds,
            "lat": round(float(lat) / 1000.0, 2) if lat is not None else None, "iops": int(float(iops)) if iops is not None else None,
            "mbs": round(float(thr) / 1048576.0, 1) if thr is not None else None, "at": _iso(OF.parse_time(m.get("timestamp")))}


def ontap_live_payload(r):
    """r: {list (site_ontap_volume action=list), choices (the survey's texts, ontap_expand_choices), found (one datastore per
    entry of list.choices, as they came), collected (site_ontap_collect of _ontap_live_queries, or {}), health, perf, opts}
    -> {clusters, volumes, aggrs, parts, not_read}"""
    lst = r.get("list") or {}
    o = r.get("opts") or {}
    ents = lst.get("choices") or []
    found = r.get("found") or []
    texts = dict(((p["address"].lower(), p["svm"], p["volume"], p["lun"]), t) for t, p in
                 ((t, X.parse_choice(t)) for t in r.get("choices") or []) if p)
    vols, ds_of = [], {}
    for i, e in enumerate(ents):
        f = found[i] if i < len(found) and isinstance(found[i], dict) else {}
        k = _key(e)
        t = texts.get(k, "")
        ds = f.get("datastore") or ""
        if ds:
            ds_of.setdefault((k[0], k[1], k[2], k[3]), ds)          # by the LUN's path ('' for an NFS volume)
        # a LUN volume is judged by its LUN (its datastore's used space, else the LUN's blocks written) - X.lun_fullness
        fsize, fused, src = X.lun_fullness(dict(e, ds_capacity=f.get("capacity"), ds_free=f.get("free")))
        vols.append({"address": e.get("address") or "", "cluster": e.get("cluster") or "", "svm": e.get("svm") or "", "volume": e.get("volume") or "",
                     "lun": e.get("lun") or "", "luns": int(e.get("luns") or 0), "size": int(e.get("size") or 0), "used": _opt(e.get("used")),
                     "aggr": e.get("aggr") or "", "aggr_free": _opt(e.get("aggr_free")), "datastore": ds, "ds_kind": f.get("kind") or "",
                     "full_size": int(fsize or 0), "full_used": None if fused is None else int(fused), "full_src": src if fused is not None else "unknown",
                     "thick": bool(e.get("lun_thick")),
                     "uid": e.get("lun_uuid") or e.get("uuid") or "",
                     "offered": bool(t), "why": "" if t else "not in the survey's list (ontap_expand_max_choices)", "choice": t, "root": False})
    for x in lst.get("excluded") or []:
        vols.append({"address": x.get("address") or "", "cluster": x.get("cluster") or "", "svm": "" if x.get("svm") == "(node)" else x.get("svm") or "",
                     "volume": x.get("volume") or "", "lun": "", "luns": 0, "size": int(x.get("size") or 0), "used": _opt(x.get("used")),
                     "aggr": x.get("aggr") or "", "aggr_free": _opt(x.get("aggr_free")), "datastore": "", "ds_kind": "", "offered": False,
                     "full_size": int(x.get("size") or 0), "full_used": _opt(x.get("used")),
                     "full_src": "volume" if x.get("used") is not None else "unknown", "thick": False,
                     "uid": x.get("uuid") or "",
                     "why": x.get("why") or "", "choice": "", "root": bool(x.get("root"))})
    aggrs = [{"address": a.get("address") or "", "cluster": a.get("cluster") or "", "name": a.get("name") or "", "node": a.get("node") or "",
              "size": int(a.get("size") or 0), "used": None if a.get("used") is None else int(a["used"])}       # 1.130.0: not read = unknown, never 0
             for a in lst.get("aggregates") or []]
    clusters = [{"address": c.get("address"), "name": c.get("name"), "error": c.get("error") or ""} for c in lst.get("clusters") or []]
    not_read = ["%s: %s" % (c["address"], c["error"]) for c in clusters if c["error"]]
    parts = {}
    col = r.get("collected") or {}
    if r.get("health") or r.get("perf"):
        cs = []
        # Neon 1.127.x P2: the cluster's name from the list too (ontap_live_health off: /api/cluster is not read)
        names = dict((str(x.get("address") or "").lower(), x.get("name")) for x in clusters if x.get("name") and x.get("name") != x.get("address"))
        for c in col.get("clusters") or []:
            c = dict(c)
            c["_name"] = OF.g((_recs(c, "cluster") or [{}])[0], "name") or names.get(str(c.get("address") or "").lower()) or c.get("address")
            cs.append(c)
        up = [c for c in cs if c.get("reachable", True) and not c.get("error")]
        down = ["%s: %s" % (c.get("address"), c.get("error") or "not reached") for c in cs if c not in up]
        now = OF.parse_time(col.get("read_at")) or datetime.datetime.now(datetime.timezone.utc)
        if not cs:
            down = [str(col.get("msg") or "the health parts were not read")]
        if r.get("health"):
            nodes, disks = _nodes(up, o), _disks(up, o)
            sm = _snapmirror(up, o)
            sm["reads"] = [_snapmirror_read(c) for c in cs]
            if not cs:
                sm["reads"] = [{"cluster": c["name"] or c["address"], "address": c["address"], "error": down[0]} for c in clusters]
            if any(read["error"] for read in sm["reads"]):
                sm["counts"]["incomplete"] = True
            parts["snapmirror"] = sm
            parts["nodes"] = nodes
            parts["disks"] = disks
            parts["ems"] = _ems(up, o, now)
            parts["clusters"] = {"rows": _clusters(cs, nodes, disks), "counts": {}, "errors": []}
        if r.get("perf"):
            parts["perf"] = _perf(up, o, ds_of)
        for p in parts.values():
            p["errors"] = down + p["errors"]
    return {"clusters": clusters, "volumes": vols, "aggrs": aggrs, "parts": parts, "not_read": not_read}


class FilterModule(object):
    def filters(self):
        return {"ontap_live_payload": ontap_live_payload}
