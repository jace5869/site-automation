#!/usr/bin/env python3
"""1.157.0: Operations > SnapMirror page - the filter's relationship rows (CLI + REST shapes, the schedule lag check,
fields not read stay unknown, the source side merged), the portal's model and routes. Placeholders only."""
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FILES = os.path.join(ROOT, "roles", "site_portal_stack", "files")
sys.path[:0] = [os.path.join(ROOT, "plugins", "module_utils"), os.path.join(ROOT, "plugins", "filter"), FILES]

import ontap_live_filters as L  # noqa: E402
import render_field_148 as rf  # noqa: E402
import site_portal as sp  # noqa: E402
import snapmirror_page as SM  # noqa: E402

NOW = 1764850000.0                       # 2025-12-04 12:46:40 UTC
ADMIN_CN = "SM.ADMIN.A.1000000001"
VIEWER_CN = "SM.VIEWER.C.1000000003"
STATIC = os.path.join(FILES, "static")

CL = {"_name": "cluster-b01", "address": "192.0.2.21"}
OPTS = {"lag_warn_hours": 24, "lag_crit_hours": 48}


def cli_rec(**kw):
    r = {"source_path": "svm01:vol_ds01", "destination_path": "svm_dr:vol_ds01_dr", "type": "XDP", "policy_type": "mirror-vault",
         "state": "snapmirrored", "status": "idle", "healthy": True, "lag_time": "0:12:03", "last_transfer_end_timestamp": "2026-12-04T08:00:00Z",
         "policy": "MirrorAndVault", "schedule": "hourly", "source_vserver": "svm01", "destination_vserver": "svm_dr",
         "last_transfer_size": "734003200", "last_transfer_duration": "0:0:42", "total_transfer_bytes": "98765432100",
         "total_transfer_time_secs": "86400", "last_transfer_type": "update"}
    r.update(kw)
    return r


def rest_rec(**kw):
    r = {"source": {"path": "svm01:vol_app02", "svm": {"name": "svm01"}, "cluster": {"name": "cluster-a01"}},
         "destination": {"path": "svm_dr:vol_app02_dr", "svm": {"name": "svm_dr"}},
         "state": "snapmirrored", "healthy": True, "lag_time": "PT2H", "transfer": {"state": "transferring", "bytes_transferred": 1048576,
                                                                                  "end_time": "2026-12-04T07:00:00Z", "total_duration": "PT1M5S"},
         "transfer_schedule": {"name": "hourly"}, "total_transfer_bytes": 5000, "total_transfer_duration": "PT10M", "last_transfer_type": "update",
         "policy": {"name": "MirrorAllSnapshots", "type": "async"}}
    r.update(kw)
    return r


def cluster(**data):
    c = dict(CL)
    c["data"] = dict((k, {"records": v}) for k, v in data.items())
    return c


class FilterTests(unittest.TestCase):
    def test_cli_shape_carries_every_field(self):
        p = L._snapmirror([cluster(snapmirror_cli=[cli_rec()], schedules=[{"name": "hourly", "interval": "PT1H"}])], OPTS)
        r = p["all"][0]
        self.assertEqual((r["st"], r["word"], r["type"], r["kind"], r["policy"], r["sched"]), ("ok", "Healthy", "XDP", "Mirror-vault", "MirrorAndVault", "hourly"))
        self.assertEqual((r["src_svm"], r["src_vol"], r["dst_svm"], r["dst_vol"], r["dst_cluster"]), ("svm01", "vol_ds01", "svm_dr", "vol_ds01_dr", "cluster-b01"))
        self.assertEqual((r["last_size"], r["last_dur"], r["total_bytes"], r["total_secs"], r["last_type"]), (734003200, 42, 98765432100, 86400, "update"))
        self.assertEqual((r["lag"], r["per"], r["seen"]), (723, 3600, "destination"))
        self.assertEqual(p["counts"], {"all": 1, "broken": 0, "lagging": 0, "transferring": 0, "source_only": 0, "unknown": 0, "healthy": 1})
        # the rows the VI & NetApp dashboard uses keep their meaning
        for k in ("st", "word", "src", "dst", "dc", "addr", "state", "why", "lag", "sched", "per", "last"):
            self.assertIn(k, p["rows"][0])

    def test_rest_shape(self):
        p = L._snapmirror([cluster(snapmirror=[rest_rec()])], OPTS)
        r = p["all"][0]
        self.assertEqual((r["word"], r["kind"], r["src_cluster"], r["dst_cluster"], r["sched"], r["policy"]), ("Transferring", "Mirror", "cluster-a01", "cluster-b01", "hourly", "MirrorAllSnapshots"))
        self.assertEqual((r["prog"], r["last_size"], r["last_dur"], r["total_bytes"], r["total_secs"]), (1048576, 1048576, 65, 5000, 600))
        self.assertEqual(p["counts"]["transferring"], 1)

    def test_schedule_lag_check_uses_the_fetched_schedule(self):
        c = cluster(snapmirror_cli=[cli_rec(lag_time="3:00:00", schedule="hourly")], schedules=[{"name": "hourly", "interval": "PT1H"}])
        r = L._snapmirror([c], OPTS)["all"][0]
        self.assertEqual((r["st"], r["word"], r["per"]), ("warning", "Lagging", 3600))        # 3 h behind an hourly schedule: lagging under 24 h
        c = cluster(snapmirror_cli=[cli_rec(lag_time="3:00:00", schedule="daily")], schedules=[{"name": "daily", "cron": {"hours": [1], "minutes": [0]}}])
        self.assertEqual(L._snapmirror([c], OPTS)["all"][0]["st"], "ok")
        c = cluster(snapmirror_cli=[cli_rec(lag_time="3:00:00", schedule="hourly")])        # schedule named but not read: the hour limits only
        self.assertEqual(L._snapmirror([c], OPTS)["all"][0]["st"], "ok")

    def test_missing_fields_are_unknown_never_zero_or_green(self):
        p = L._snapmirror([cluster(snapmirror_cli=[{"source_path": "svm01:v1", "destination_path": "svm_dr:v1_dr"}])], OPTS)
        r = p["all"][0]
        self.assertEqual((r["st"], r["word"]), ("unknown", "Not read"))
        for k in ("lag", "last_size", "last_dur", "total_bytes", "total_secs", "prog", "per"):
            self.assertIsNone(r[k], k)
        self.assertEqual((r["sched"], r["policy"], r["last"]), ("", "", ""))
        self.assertEqual(p["counts"]["unknown"], 1)
        self.assertEqual(p["counts"]["healthy"], 0)
        p = L._snapmirror([cluster(snapmirror=[{"source": {"path": "a:b"}, "destination": {"path": "c:d"}, "state": "snapmirrored"}])], OPTS)
        self.assertEqual(p["all"][0]["st"], "ok")                     # a state read without health or lag stays as before (the dashboard's rule)
        self.assertIsNone(p["all"][0]["last_size"])

    def test_kinds_and_states(self):
        k = L.sm_kind
        self.assertEqual(k("svm01:", "svm01_dr:", "XDP", "async-mirror"), "SVM-DR")
        self.assertEqual(k("svm01:/cg/cg1", "svm_dr:/cg/cg1_dr", "XDP", "sync-mirror"), "Consistency group")
        self.assertEqual(k("a:b", "c:d", "LS", ""), "Load-sharing")
        self.assertEqual(k("a:b", "c:d", "XDP", "strict-sync-mirror"), "Synchronous")
        self.assertEqual(k("a:b", "c:d", "XDP", "vault"), "Vault")
        self.assertEqual(k("a:b", "c:d", "DP", ""), "Mirror")
        self.assertEqual(k("a:b", "c:d", "sync", "sync"), "Synchronous")
        p = L._snapmirror([cluster(snapmirror_cli=[cli_rec(state="broken-off", destination_path="svm_dr:v9"), cli_rec(healthy=False, unhealthy_reason="Transfer failed.", destination_path="svm_dr:v8"),
                                                   cli_rec(lag_time="2:01:00:00", destination_path="svm_dr:v7"), cli_rec(status="Transferring", total_progress="52428800", destination_path="svm_dr:v6")])], OPTS)
        words = dict((r["dst_vol"], (r["st"], r["word"])) for r in p["all"])
        self.assertEqual(words, {"v9": ("critical", "Broken off"), "v8": ("critical", "Unhealthy"), "v7": ("critical", "Lagging"), "v6": ("ok", "Transferring")})
        self.assertEqual([r["dst_vol"] for r in p["all"]], ["v7", "v8", "v9", "v6"])        # problems first, the biggest lag first
        self.assertEqual(p["all"][3]["why"], "50.0 MB moved so far")
        self.assertEqual(p["counts"], {"all": 4, "broken": 3, "lagging": 0, "transferring": 1, "source_only": 0, "unknown": 0, "healthy": 0})

    def test_source_side_merged_and_deduped(self):
        a = cluster(snapmirror_src_cli=[{"source_path": "svm01:vol_ds01", "destination_path": "svm_dr:vol_ds01_dr", "relationship_type": "XDP"},
                                        {"source_path": "svm01:vol_far", "destination_path": "svm_x:vol_far_dr", "relationship_type": "XDP", "policy_type": "vault",
                                         "relationship_status": "Transferring", "transfer_progress": "1024"}])
        a["_name"], a["address"] = "cluster-a01", "192.0.2.20"
        b = cluster(snapmirror_cli=[cli_rec()])
        p = L._snapmirror([a, b], OPTS)
        self.assertEqual(p["counts"]["all"], 2)
        self.assertEqual(p["counts"]["source_only"], 1)
        far = [r for r in p["all"] if r["dst_vol"] == "vol_far_dr"][0]
        self.assertEqual((far["seen"], far["st"], far["word"], far["kind"], far["src_cluster"], far["dst_cluster"]), ("source", "unknown", "Transferring", "Vault", "cluster-a01", ""))
        self.assertIn("seen from the source only", far["why"])
        self.assertIsNone(far["lag"])
        both = [r for r in p["all"] if r["dst_vol"] == "vol_ds01_dr"][0]
        self.assertEqual(both["seen"], "destination")
        # REST shape of the source side
        a2 = cluster(snapmirror_src=[{"source": {"path": "svm01:v", "cluster": {"name": "cluster-a01"}}, "destination": {"path": "svm_y:v_dr", "cluster": {"name": "cluster-y"}}, "policy": {"type": "sync"}}])
        r = L._snapmirror([a2], OPTS)["all"][0]
        self.assertEqual((r["seen"], r["kind"], r["src_cluster"], r["dst_cluster"]), ("source", "Synchronous", "cluster-a01", "cluster-y"))

    def test_all_list_beyond_rows_max(self):
        recs = [cli_rec(destination_path="svm_dr:vol_%04d" % i) for i in range(L.ROWS_MAX + 7)]
        p = L._snapmirror([cluster(snapmirror_cli=recs)], OPTS)
        self.assertEqual(len(p["rows"]), L.ROWS_MAX)
        self.assertEqual(len(p["all"]), L.ROWS_MAX + 7)
        self.assertFalse(p["all_capped"])
        self.assertEqual(p["counts"]["all"], L.ROWS_MAX + 7)

    def test_split_path(self):
        self.assertEqual(L._split_path("svm01:vol1"), ("", "svm01", "vol1"))
        self.assertEqual(L._split_path("svm01:"), ("", "svm01", ""))
        self.assertEqual(L._split_path("cluster-a01://svm01/vol1"), ("cluster-a01", "svm01", "vol1"))



def iso(ts):
    import datetime
    return datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def live_fixture(now=NOW):
    """three clusters read live (SITEA x2, SITEB), one source-only relationship to a cluster that is not read, long names"""
    a01 = {"cluster": "cluster-a01", "snapmirror": [
        {"src": "svm01:vol_ds01", "dst": "svm01_dr:vol_ds01_dr", "state": "snapmirrored", "healthy": True, "lag_s": 48 * 60, "why": "", "src_svm": "svm01", "dst_svm": "svm01_dr",
         "src_cluster": "", "dst_cluster": "cluster-b01", "policy": "MirrorAllSnapshots", "ptype": "async", "status": "idle", "prog": None, "last": iso(now - 2900),
         "last_dur_s": 360, "sched": "hourly", "total_bytes": 4 * 10 ** 12, "total_secs": 312 * 3600, "last_type": "update"},
        {"src": "svm01:vol_ds02", "dst": "svm01_dr:vol_ds02_dr", "state": "snapmirrored", "healthy": True, "lag_s": 72 * 60, "why": "", "src_svm": "svm01", "dst_svm": "svm01_dr",
         "src_cluster": "", "dst_cluster": "cluster-b01", "policy": "MirrorAllSnapshots", "ptype": "async", "status": "transferring", "prog": 4 * 10 ** 9, "last": iso(now - 4300),
         "last_dur_s": 300, "sched": "hourly", "total_bytes": 3 * 10 ** 12, "total_secs": 280 * 3600, "last_type": "update"},
        {"src": "svm02:vol_sql01", "dst": "svm02_dr:vol_sql01_dr", "state": "snapmirrored", "healthy": True, "lag_s": 30 * 3600, "why": "", "src_svm": "svm02", "dst_svm": "svm02_dr",
         "src_cluster": "", "dst_cluster": "cluster-b01", "policy": "MirrorAllSnapshots", "ptype": "async", "status": "idle", "prog": None, "last": iso(now - 30 * 3600),
         "last_dur_s": 74 * 60, "sched": "daily", "total_bytes": 2 * 10 ** 12, "total_secs": 190 * 3600, "last_type": "update"},
        {"src": "svm02:vol_app01", "dst": "svm02_dr:vol_app01_dr", "state": "broken_off", "healthy": False, "lag_s": 96 * 3600, "why": "Relationship broken-off - destination is writable",
         "src_svm": "svm02", "dst_svm": "svm02_dr", "src_cluster": "", "dst_cluster": "cluster-b01", "policy": "MirrorAllSnapshots", "ptype": "async", "status": "idle", "prog": None,
         "last": iso(now - 96 * 3600), "last_dur_s": 180, "sched": "hourly", "total_bytes": 9 * 10 ** 11, "total_secs": 77 * 3600, "last_type": "update"},
        {"src": "svm_very_long_name_for_wrapping_check_01:vol_extremely_long_volume_name_that_must_truncate_not_break_01", "dst": "svm_vault_very_long_name_02:vol_extremely_long_volume_name_that_must_truncate_not_break_01_vlt",
         "state": "snapmirrored", "healthy": True, "lag_s": 12 * 3600, "why": "", "src_svm": "svm_very_long_name_for_wrapping_check_01", "dst_svm": "svm_vault_very_long_name_02",
         "src_cluster": "", "dst_cluster": "cluster-c01", "policy": "XDPDefault", "ptype": "vault", "status": "idle", "prog": None, "last": iso(now - 12 * 3600),
         "last_dur_s": 41 * 60, "sched": "daily", "total_bytes": 4 * 10 ** 12, "total_secs": 610 * 3600, "last_type": "update"},
        {"src": "svm01:", "dst": "svm01_dr:", "state": "snapmirrored", "healthy": True, "lag_s": 600, "why": "", "src_svm": "svm01", "dst_svm": "svm01_dr", "src_cluster": "",
         "dst_cluster": "cluster-b01", "policy": "DPDefault", "ptype": "async", "status": "idle", "prog": None, "last": iso(now - 600), "last_dur_s": 20, "sched": "hourly",
         "total_bytes": 10 ** 9, "total_secs": 3600, "last_type": "update"},
    ], "snapmirror_src": [
        {"src": "svm01:vol_far", "dst": "svm_x:vol_far_dr", "src_svm": "svm01", "src_cluster": "", "dst_svm": "svm_x", "dst_cluster": "cluster-x99", "ptype": "async"},
        {"src": "svm01:vol_ds01", "dst": "svm01_dr:vol_ds01_dr", "src_svm": "svm01", "src_cluster": "", "dst_svm": "svm01_dr", "dst_cluster": "cluster-b01", "ptype": "async"},
    ]}
    a02 = {"cluster": "cluster-a02", "snapmirror": [
        {"src": "svm11:vol_ds11", "dst": "svm11_dr:vol_ds11_dr", "state": "snapmirrored", "healthy": True, "lag_s": 54 * 60, "why": "", "src_svm": "svm11", "dst_svm": "svm11_dr",
         "src_cluster": "", "dst_cluster": "cluster-b01", "policy": "MirrorAllSnapshots", "ptype": "async", "status": "idle", "prog": None, "last": iso(now - 3240),
         "last_dur_s": 400, "sched": "hourly", "total_bytes": 10 ** 12, "total_secs": 260 * 3600, "last_type": "update"},
        {"src": "svm11:vol_ds13", "dst": "svm11_dr:vol_ds13_dr", "state": "snapmirrored", "healthy": False, "lag_s": 52 * 3600, "why": "Last transfer failed: destination volume out of space",
         "src_svm": "svm11", "dst_svm": "svm11_dr", "src_cluster": "", "dst_cluster": "cluster-b01", "policy": "MirrorAllSnapshots", "ptype": "async", "status": "idle", "prog": None,
         "last": iso(now - 52 * 3600), "last_dur_s": None, "sched": "hourly", "total_bytes": None, "total_secs": None, "last_type": ""},
        {"src": "svm11:/cg/cg_sql", "dst": "svm11_dr:/cg/cg_sql_dr", "state": "in_sync", "healthy": True, "lag_s": 0, "why": "", "src_svm": "svm11", "dst_svm": "svm11_dr",
         "src_cluster": "", "dst_cluster": "cluster-b01", "policy": "Sync", "ptype": "sync", "status": "idle", "prog": None, "last": "", "last_dur_s": None, "sched": "",
         "total_bytes": None, "total_secs": None, "last_type": ""},
    ], "snapmirror_src": []}
    b01 = {"cluster": "cluster-b01", "snapmirror": [
        {"src": "svm21:vol_new23", "dst": "svm21_dr:vol_new23_dr", "state": "uninitialized", "healthy": True, "lag_s": None, "why": "", "src_svm": "svm21", "dst_svm": "svm21_dr",
         "src_cluster": "cluster-b01", "dst_cluster": "cluster-a01", "policy": "MirrorAllSnapshots", "ptype": "async", "status": "idle", "prog": None, "last": "",
         "last_dur_s": None, "sched": "hourly", "total_bytes": None, "total_secs": None, "last_type": ""},
        {"src": "svm21:vol_ds21", "dst": "svm21_dr:vol_ds21_dr", "state": "snapmirrored", "healthy": True, "lag_s": 40 * 60, "why": "", "src_svm": "svm21", "dst_svm": "svm21_dr",
         "src_cluster": "cluster-b01", "dst_cluster": "cluster-a01", "policy": "MirrorAllSnapshots", "ptype": "async", "status": "idle", "prog": None, "last": iso(now - 2400),
         "last_dur_s": 200, "sched": "hourly", "total_bytes": 10 ** 12, "total_secs": 150 * 3600, "last_type": "update"},
    ], "snapmirror_src": []}
    # the destination of the a01 rows reads them too (b01 is their destination cluster): same (src, dst) - deduped
    b01["snapmirror"] = b01["snapmirror"] + [dict(a01["snapmirror"][0], src_cluster="cluster-a01", dst_cluster="")]
    srcs = {}
    for k, snap in (("ontap:192.0.2.11", a01), ("ontap:192.0.2.12", a02), ("ontap:192.0.2.21", b01)):
        srcs[k] = {"kind": "ontap", "name": snap["cluster"], "state": "ok", "why": "", "at": now - 20, "tried": now - 20, "next_try": None, "snap": snap, "fail_since": None}
    srcs["ontap:192.0.2.31"] = {"kind": "ontap", "name": "cluster-c01", "state": "error", "why": "ONTAP cluster-c01: connection refused", "at": None, "snap": None, "fail_since": now - 900}
    return {"sources": srcs, "history": {}, "cap_history": {}}


def db_fixture(now=NOW):
    """the report database's run: one relationship the live reads do not show (the vault cluster c01 is not reachable live)"""
    rows = [{"st": "warning", "word": "Lagging", "src": "svm02:vol_sql01", "dst": "svm_vault:vol_sql01_vlt", "dc": "cluster-c01", "addr": "192.0.2.31", "state": "snapmirrored",
             "why": "", "lag": 40 * 3600, "sched": "daily", "per": 86400, "last": iso(now - 40 * 3600), "policy": "XDPDefault", "ptype": "vault", "type": "XDP", "kind": "Vault",
             "src_cluster": "cluster-a01", "src_svm": "svm02", "src_vol": "vol_sql01", "dst_cluster": "cluster-c01", "dst_svm": "svm_vault", "dst_vol": "vol_sql01_vlt",
             "status": "idle", "prog": None, "last_size": 90 * 10 ** 9, "last_dur": 95 * 60, "total_bytes": 2 * 10 ** 12, "total_secs": 402 * 3600, "last_type": "update", "seen": "destination"},
            {"st": "ok", "word": "Healthy", "src": "svm01:vol_ds01", "dst": "svm01_dr:vol_ds01_dr", "dc": "cluster-b01", "addr": "192.0.2.21", "state": "snapmirrored", "why": "",
             "lag": 3000, "sched": "hourly", "per": 3600, "last": iso(now - 3000), "policy": "MirrorAllSnapshots", "ptype": "async", "type": "XDP", "kind": "Mirror",
             "src_cluster": "cluster-a01", "src_svm": "svm01", "src_vol": "vol_ds01", "dst_cluster": "cluster-b01", "dst_svm": "svm01_dr", "dst_vol": "vol_ds01_dr",
             "status": "idle", "prog": None, "last_size": 10 ** 9, "last_dur": 300, "total_bytes": 4 * 10 ** 12, "total_secs": 312 * 3600, "last_type": "update", "seen": "destination"}]
    return {"run": {"run_id": 7, "read_at": iso(now - 1800), "opts": {"site_pattern": r"cluster-([a-z])"}, "clusters": [], "old": False},
            "volumes": [], "aggrs": [], "parts": {"snapmirror": {"rows": rows, "all": rows, "all_capped": False, "counts": {}, "errors": []}}, "sites": []}


class BuildDocTests(unittest.TestCase):
    def test_merge_live_then_db_dedupe_sites_edges_counts(self):
        d = SM.build_doc(view=live_fixture(), nal_model=db_fixture(), opts={"site_pattern": r"cluster-([a-z])"}, now=NOW, base="/portal/")
        by = dict(((r["src"], r["dst"]), r) for r in d["rows"])
        self.assertEqual(len(d["rows"]), 13)                                  # 6 + 3 + 2 live, 1 source-only, 1 DB-only; the duplicates deduped
        self.assertEqual(d["counts"]["source_only"], 1)
        far = by[("svm01:vol_far", "svm_x:vol_far_dr")]
        self.assertEqual((far["seen"], far["st"], far["dst_cluster"], far["src_cluster"]), ("source", "unknown", "cluster-x99", "cluster-a01"))
        ds01 = by[("svm01:vol_ds01", "svm01_dr:vol_ds01_dr")]
        self.assertEqual((ds01["from"], ds01["seen"], ds01["src_cluster"], ds01["dst_cluster"]), ("live", "destination", "cluster-a01", "cluster-b01"))
        vlt = by[("svm02:vol_sql01", "svm_vault:vol_sql01_vlt")]
        self.assertEqual((vlt["from"], vlt["st"], vlt["kind"], vlt["dst_site"]), ("report_db", "warning", "Vault", "C"))
        self.assertEqual(by[("svm01:", "svm01_dr:")]["kind"], "SVM-DR")
        self.assertEqual(by[("svm11:/cg/cg_sql", "svm11_dr:/cg/cg_sql_dr")]["kind"], "Consistency group")
        self.assertEqual([c["name"] for c in d["clusters"]], ["cluster-a01", "cluster-a02", "cluster-b01", "cluster-c01", "cluster-x99"])
        self.assertEqual(d["clusters"][0]["site"], "A")
        edges = dict((e["id"], e) for e in d["edges"])
        self.assertEqual(edges["cluster-a01>cluster-b01"]["n"], 5)
        self.assertEqual(edges["cluster-a01>cluster-b01"]["worst"], "critical")
        self.assertEqual(edges["cluster-a01>cluster-b01"]["transferring"], 1)
        self.assertEqual(edges["cluster-a01>cluster-x99"]["worst"], "unknown")
        self.assertEqual(d["counts"]["critical"], 2)                         # broken off + unhealthy (out of space)
        self.assertEqual(d["counts"]["warning"], 3)                          # 30 h lag, uninitialized, the vault's 40 h lag
        self.assertEqual(d["counts"]["transferring"], 1)
        self.assertEqual(d["counts"]["unknown"], 1)
        self.assertEqual(d["capacity"]["basis"], "total_bytes")
        self.assertEqual(d["source"], "live")
        self.assertEqual(d["rows"][0]["st"], "critical")                      # problems first
        self.assertEqual(len([x for x in d["reads"] if x["source"] == "live"]), 4)
        self.assertTrue(any("cluster-c01" in e for e in d["errors"]))
        self.assertEqual((d["limits"]["warn_h"], d["limits"]["crit_h"]), (24.0, 48.0))
        self.assertIn("portal_wall_snapmirror_lag", d["limits"]["source"])
        for r in d["rows"]:
            for k in ("id", "edge", "lag_text", "transferring", "src_site", "dst_site", "read_at"):
                self.assertIn(k, r)

    def test_db_only_and_nothing(self):
        d = SM.build_doc(view={"sources": {}}, nal_model=db_fixture(), nal_stale="", now=NOW)
        self.assertEqual((d["source"], len(d["rows"]), d["rows"][0]["from"]), ("report_db", 2, "report_db"))
        self.assertEqual(d["reads"][0]["rows_added"], 2)
        d = SM.build_doc(view=None, nal_model={"empty": "no run"}, now=NOW)
        self.assertEqual((d["source"], d["rows"], d["reads"][0]["state"]), ("none", [], "never"))
        d = SM.build_doc(view=None, nal_model=None, nal_stale="DB down", now=NOW)
        self.assertEqual(d["reads"][0]["why"], "DB down")

    def test_old_db_run_without_all_list_says_so(self):
        m = db_fixture()
        del m["parts"]["snapmirror"]["all"]
        d = SM.build_doc(view=None, nal_model=m, now=NOW)
        self.assertEqual(len(d["rows"]), 2)
        self.assertTrue(any("first 2 rows only" in e for e in d["errors"]))

    def test_judge_never_green_without_data(self):
        self.assertEqual(SM.judge(None, None, None, None, None, 86400, 172800), ("unknown", "Not read"))
        self.assertEqual(SM.judge("snapmirrored", True, 3600, "idle", None, 86400, 172800), ("ok", "Healthy"))
        self.assertEqual(SM.judge("snapmirrored", True, 3 * 3600, "idle", 3600, 86400, 172800), ("warning", "Lagging"))
        self.assertEqual(SM.judge("snapmirrored", True, 49 * 3600, "idle", None, 86400, 172800), ("critical", "Lagging"))
        self.assertEqual(SM.judge("broken-off", True, 60, "idle", None, 86400, 172800), ("critical", "Broken off"))
        self.assertEqual(SM.judge("snapmirrored", True, 60, "Transferring", None, 86400, 172800), ("ok", "Transferring"))
        self.assertEqual(SM.judge("quiesced", True, 60, "idle", None, 86400, 172800), ("warning", "Quiesced"))

    def test_capped(self):
        old = SM.MAX_ROWS
        SM.MAX_ROWS = 3
        try:
            d = SM.build_doc(view=live_fixture(), nal_model=None, now=NOW)
            self.assertTrue(d["capped"])
            self.assertEqual(len(d["rows"]), 3)
            self.assertTrue(any("first 3" in e for e in d["errors"]))
        finally:
            SM.MAX_ROWS = old


def make_portal(tmp, operations="1", nal_model=None, view=None):
    act_path = os.path.join(tmp, "actions.json")
    with open(act_path, "w", encoding="utf-8") as fh:
        json.dump({"actions": {}}, fh)
    env = {"PORTAL_DATA": tmp, "PORTAL_REPORTS": tmp, "PORTAL_ACTIONS": act_path, "PORTAL_AAP_URL": "https://aap.corp.example.mil", "PORTAL_AAP_TOKEN": "tok",
           "PORTAL_PATH": "/portal/", "PORTAL_WALL": "1", "PORTAL_OPERATIONS": operations, "PORTAL_NETAPP": "1", "PORTAL_WALL_TEST": "1",
           "PORTAL_WALL_OPTS": json.dumps({"site_pattern": r"cluster-([a-z])"}),
           "PORTAL_ADMINS": json.dumps([ADMIN_CN]), "PORTAL_READERS": json.dumps([ADMIN_CN, VIEWER_CN])}
    cfg = sp.Config(env)
    portal = sp.Portal(cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
    import time
    view = view if view is not None else live_fixture(now=time.time())        # the route judges freshness by the clock
    nal_model = nal_model if nal_model is not None else db_fixture(now=time.time())

    class _Col(object):
        def view(self_inner):
            return view

    class _FakeNal(object):
        def __init__(self_inner):
            self_inner.lock = threading.Condition()
            self_inner.reading = False
            self_inner.model = nal_model
            self_inner.stale = ""
            self_inner.read_at = NOW - 1800
        def viewed(self_inner): pass
        def tab_soon(self_inner): pass
        def shown_model(self_inner, m, cn, view=None):
            return m

    wall = sp.WallLive(cfg, portal.log, collector=_Col())
    return cfg, portal, sp.make_handler(cfg, portal, STATIC, wall=wall, nal=_FakeNal())


def request(portal, h_cls, method, path, cn=VIEWER_CN):
    h = h_cls.__new__(h_cls)
    h.command, h.path, h.request_version, h.requestline = method, path, "HTTP/1.1", "%s %s HTTP/1.1" % (method, path)
    h.client_address = ("192.0.2.9", 4321)
    hdrs = {"Host": "portal.corp.example.mil"}
    if cn:
        hdrs["X-SSL-Client-Verify"] = "SUCCESS"
        hdrs["X-SSL-Client-S-DN"] = "CN=%s,O=Example,C=US" % cn
    h.headers = hdrs
    h.rfile, h.wfile = io.BytesIO(b""), io.BytesIO()
    getattr(h, "do_" + method)()
    head, body = h.wfile.getvalue().split(b"\r\n\r\n", 1)
    return int(head.decode("utf-8", "replace").split("\r\n", 1)[0].split()[1]), body.decode("utf-8", "replace")


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sm-route-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg, self.portal, self.handler = make_portal(self.tmp)

    def test_api_shape_auth_and_menu(self):
        code, body = request(self.portal, self.handler, "GET", "/api/ops/snapmirror", cn=None)
        self.assertIn(code, (401, 403, 302))
        code, body = request(self.portal, self.handler, "GET", "/api/ops/snapmirror")
        self.assertEqual(code, 200)
        d = json.loads(body)
        for k in ("rows", "clusters", "edges", "counts", "capacity", "reads", "errors", "limits", "refresh_s", "source", "capped", "max_rows"):
            self.assertIn(k, d)
        self.assertEqual(d["refresh_s"], 45)
        self.assertEqual(len(d["rows"]), 13)
        self.assertEqual(d["source"], "live")
        self.assertEqual(d["rows"][0]["src_site"], "A")
        code, body = request(self.portal, self.handler, "GET", "/ops/snapmirror")
        self.assertEqual(code, 200)
        self.assertIn('id="snapmirror"', body)
        self.assertIn("static/snapmirror.js", body)
        self.assertIn("static/snapmirror.css", body)
        self.assertIn("static/ops-kit.js", body)
        self.assertIn("static/ops-kit.css", body)
        self.assertIn('data-ops-view="snapmirror" aria-current="page"', body)
        # the Operations menu of the dashboard page names it too
        code, body = request(self.portal, self.handler, "GET", "/ops")
        self.assertIn('href="/portal/ops/snapmirror" role="menuitem" data-ops-view="snapmirror"', body)
        # the page's files are served
        for n in ("snapmirror.js", "snapmirror.css", "ops-kit.js", "ops-kit.css"):
            code, body = request(self.portal, self.handler, "GET", "/static/" + n)
            self.assertEqual(code, 200, n)
        # read-only: no action, no template link in the page or its script
        with open(os.path.join(STATIC, "snapmirror.js"), encoding="utf-8") as fh:
            js_text = fh.read()
        for text in (body, js_text):
            self.assertNotIn("expand a volume", text.lower())
            self.assertNotIn("actions/", text)
            self.assertNotIn("api/ops/action", text)

    def test_operations_off(self):
        tmp = tempfile.mkdtemp(prefix="sm-off-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, tmp, True)
        cfg, portal, handler = make_portal(tmp, operations="0")
        code, body = request(portal, handler, "GET", "/api/ops/snapmirror")
        self.assertEqual(code, 404)
        self.assertIn("portal_operations", body)
        code, body = request(portal, handler, "GET", "/ops/snapmirror")
        self.assertEqual(code, 404)


class ChromeTests(unittest.TestCase):
    """the real page at 1280 and 800, light and dark: rows, tiles, map lines, hover, no side scroll, no bad wrapping, no action"""

    def _serve(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import urllib.request
        tmp = tempfile.mkdtemp(prefix="sm-chrome-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, tmp, True)
        cfg, portal, h_cls = make_portal(tmp)
        srv = sp.PortalServer(("127.0.0.1", 0), h_cls)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        inner = "http://127.0.0.1:%d" % srv.server_address[1]

        class Front(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                path = self.path[len("/portal"):] if self.path.startswith("/portal/") else self.path
                hdrs = {"X-SSL-Client-Verify": "SUCCESS", "X-SSL-Client-S-DN": "CN=" + VIEWER_CN, "Host": self.headers.get("Host") or "127.0.0.1", "X-Forwarded-Proto": "https"}
                req = urllib.request.Request(inner + path, headers=hdrs, method="GET")
                try:
                    with urllib.request.urlopen(req, timeout=15) as f:
                        code, raw, hd = f.status, f.read(), f.headers
                except urllib.error.HTTPError as e:
                    code, raw, hd = e.code, e.read(), e.headers
                self.send_response(code)
                for k in ("Content-Type", "Content-Security-Policy", "Location"):
                    if hd.get(k):
                        self.send_header(k, hd[k])
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        front = ThreadingHTTPServer(("127.0.0.1", 0), Front)
        threading.Thread(target=front.serve_forever, daemon=True).start()
        for s in (front, srv):
            self.addCleanup(s.server_close)
            self.addCleanup(s.shutdown)
        return "http://127.0.0.1:%d" % front.server_address[1], tmp

    CHECK_JS = r"""(function () { try {
      var out = {bad: []}, W = document.documentElement.clientWidth, root = document.getElementById('snapmirror');
      out.rows = document.querySelectorAll('#sm-t tbody[data-edge]').length;
      out.tiles = document.querySelectorAll('.ok-tile').length;
      out.lines = document.querySelectorAll('#sm-map .ok-lgrp').length;
      out.flows = document.querySelectorAll('#sm-map .ok-flow').length;
      out.pageScroll = document.documentElement.scrollWidth;
      out.live = (document.getElementById('sm-live-t') || {}).textContent || '';
      Array.prototype.forEach.call(document.querySelectorAll('.ok-card, .ok-tw, #sm-t, .ok-tiles, .ok-bar, .sm-hd'), function (el) {
        if (el.scrollWidth > el.clientWidth + 1) { out.bad.push('panel side scroll: ' + el.className + ' ' + el.scrollWidth + '>' + el.clientWidth); }
      });
      Array.prototype.forEach.call(root.querySelectorAll('*'), function (el) {
        var r = el.getBoundingClientRect();
        if (r.width > 0 && r.right > W + 1 && !el.closest('#sm-pop') && !el.closest('.ok-cols-menu')) { out.bad.push('past the right edge: ' + (el.className || el.tagName)); }
      });
      Array.prototype.forEach.call(document.querySelectorAll('#sm-t th'), function (th) {
        if (th.offsetParent === null) { return; }
        var h = th.getBoundingClientRect().height;
        if (h > 54) { out.bad.push('header wraps into 3+ lines: ' + th.textContent.trim() + ' ' + h + 'px'); }
        if (th.scrollWidth > th.clientWidth + 1 && getComputedStyle(th).overflow !== 'hidden') { out.bad.push('header overflows: ' + th.textContent.trim()); }
      });
      Array.prototype.forEach.call(document.querySelectorAll('#sm-t td'), function (td) {
        if (td.offsetParent === null) { return; }
        if (td.scrollWidth > td.clientWidth + 1) { out.bad.push('cell overflows its column: ' + td.className + ' "' + td.textContent.trim().slice(0, 40) + '"'); }
        Array.prototype.forEach.call(td.querySelectorAll('*'), function (el) {
          var cs = getComputedStyle(el);
          if (el.scrollWidth > el.clientWidth + 1 && !(cs.textOverflow === 'ellipsis' && cs.overflow === 'hidden') && cs.display !== 'inline') {
            out.bad.push('cell text overlaps a neighbour: ' + el.className + ' "' + el.textContent.trim().slice(0, 40) + '"');
          }
          if (cs.overflowWrap === 'anywhere' || cs.wordBreak === 'break-all') { out.bad.push('mid-word break allowed: ' + el.className); }
        });
      });
      Array.prototype.forEach.call(document.querySelectorAll('.ok-num, .ok-lagv, .ok-pill, .ok-chip, .ok-hb, .ok-xs, .ok-tile .v, .ok-live, .ok-count'), function (el) {
        if (el.offsetParent === null) { return; }
        var cs = getComputedStyle(el);
        if (cs.whiteSpace !== 'nowrap') { out.bad.push('may wrap: ' + el.className); }
        var lh = parseFloat(cs.lineHeight) || parseFloat(cs.fontSize) * 1.5;
        if (el.getBoundingClientRect().height > lh * 1.9 + 8) { out.bad.push('two lines: ' + el.className + ' "' + el.textContent.trim().slice(0, 30) + '"'); }
      });
      Array.prototype.forEach.call(document.querySelectorAll('.ok-name, .ok-sub'), function (el) {
        var cs = getComputedStyle(el);
        if (el.offsetParent !== null && cs.whiteSpace !== 'nowrap') { out.bad.push('name may wrap: ' + el.textContent.trim().slice(0, 30)); }
        if (el.offsetParent !== null && el.scrollWidth > el.clientWidth + 1 && !el.getAttribute('title') && !el.querySelector('[title]')) { out.bad.push('truncated name without a tooltip: ' + el.textContent.trim().slice(0, 30)); }
      });
      Array.prototype.forEach.call(document.querySelectorAll('#sm-t th'), function (th) {
        if (th.offsetParent === null) { return; }
        if (th.scrollWidth > th.clientWidth + 1) { out.bad.push('header cut: ' + th.textContent.trim()); }
        var lim = th.querySelector('.lim');
        if (lim && lim.scrollWidth > lim.clientWidth + 1) { out.bad.push('header sub-line cut: ' + lim.textContent); }
      });
      Array.prototype.forEach.call(document.querySelectorAll('.ok-tile, .ok-tile span'), function (el) {
        if (el.scrollWidth > el.clientWidth + 1) { out.bad.push('tile text does not fit: "' + el.textContent.trim().slice(0, 40) + '"'); }
      });
      var svg = document.getElementById('sm-map'), sb = svg.getBoundingClientRect();
      if (sb.width > svg.parentNode.clientWidth + 1) { out.bad.push('map wider than its box'); }
      var nodeR = Array.prototype.map.call(svg.querySelectorAll('.ok-node rect'), function (r) { return r.getBoundingClientRect(); });
      var siteR = Array.prototype.map.call(svg.querySelectorAll('.ok-site'), function (r) { return r.getBoundingClientRect(); });
      var lblR = Array.prototype.map.call(svg.querySelectorAll('.ok-lbl rect'), function (r) { return r.getBoundingClientRect(); });
      var inter = function (a, b) { return a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 1 && b.top < a.bottom - 1; };
      nodeR.forEach(function (a, i) {
        nodeR.forEach(function (b, j) { if (j > i && inter(a, b)) { out.bad.push('map nodes overlap'); } });
        var inside = siteR.some(function (s) { return a.left >= s.left - 1 && a.right <= s.right + 1 && a.top >= s.top - 1 && a.bottom <= s.bottom + 1; });
        if (!inside) { out.bad.push('map node outside its site box'); }
        if (a.right > sb.right + 1 || a.bottom > sb.bottom + 1) { out.bad.push('map node clipped'); }
        lblR.forEach(function (l) { if (inter(a, l)) { out.bad.push('map label on a node'); } });
      });
      lblR.forEach(function (a, i) { lblR.forEach(function (b, j) { if (j > i && inter(a, b)) { out.bad.push('map labels overlap'); } }); });
      out.mapText = Math.min.apply(null, Array.prototype.map.call(svg.querySelectorAll('text'), function (t) { return parseFloat(getComputedStyle(t).fontSize) * (sb.width / (svg.viewBox.baseVal.width || sb.width)); }));
      var acts = Array.prototype.filter.call(root.querySelectorAll('a, button'), function (el) {
        var t = (el.textContent + ' ' + (el.getAttribute('href') || '')).toLowerCase();
        return /expand|launch|\brun\b|share|actions[/]/.test(t);
      });
      out.actions = acts.length;
      out.hiddenType = document.querySelector('#sm-t th.ok-c-type').offsetParent === null;
      out.hiddenTime = document.querySelector('#sm-t th.ok-c-time').offsetParent === null;
      out.hiddenPol = document.querySelector('#sm-t th.ok-c-pol').offsetParent === null;
      out.text = root.innerText;
      return JSON.stringify(out);
    } catch (e) { return JSON.stringify({bad: ["JS error: " + e.message + " " + String(e.stack).slice(0, 300)], rows: -1}); } })()"""

    def test_page_1280_800_light_dark(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        base, tmp = self._serve()
        shots_dir = os.environ.get("SM_SHOTS") or tmp
        os.makedirs(shots_dir, exist_ok=True)
        cdp = rf.CdpClient(browser, width=1280, height=800)
        self.addCleanup(cdp.close)
        cdp.call("Runtime.enable")
        cdp.call("Log.enable")
        shots = []
        for scheme in ("light", "dark"):
            cdp.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])
            for w in (1280, 800):
                cdp.set_viewport(w, 800)
                cdp.go(base + "/portal/ops/snapmirror")
                self.assertTrue(cdp.wait_js("document.querySelectorAll('#sm-t tbody[data-edge]').length === 13", timeout=20), "%s %d: rows" % (scheme, w))
                raw = cdp.js(self.CHECK_JS)
                self.assertIsNotNone(raw, cdp.console_errors[-3:])
                out = json.loads(raw)
                self.assertEqual(out["bad"], [], "%s %d: %s" % (scheme, w, out["bad"][:12]))
                self.assertEqual((out["rows"], out["tiles"], out["actions"]), (13, 6, 0), "%s %d" % (scheme, w))
                self.assertEqual(out["lines"], 5, "%s %d: map lines" % (scheme, w))          # a01>b01, a01>c01, a01>x99, a02>b01, b01>a01
                self.assertGreaterEqual(out["flows"], 1)                                   # the transferring line has moving dashes
                self.assertGreaterEqual(out["mapText"], 9.4, "%s %d: map text too small" % (scheme, w))
                self.assertLessEqual(out["pageScroll"], w + 1, "%s %d: side scroll" % (scheme, w))
                self.assertTrue(out["live"].startswith("LIVE"), out["live"])
                self.assertIn("next 45 s", out["live"])
                low = out["text"].lower()
                for want in ("source only", "relationships", "replicated capacity", "total bytes transferred", "svm-dr", "consistency group", "transferring now", "lagging", "warn"):
                    self.assertIn(want, low, "%s %d" % (scheme, w))
                self.assertNotIn("expand", low)
                self.assertEqual((out["hiddenType"], out["hiddenTime"], out["hiddenPol"]), (w == 800,) * 3, "%s %d: narrow columns" % (scheme, w))
                png = os.path.join(shots_dir, "sm-%s-%d.png" % (scheme, w))
                cdp.screenshot(png)
                shots.append(png)
                if scheme == "light" and w == 1280:
                    # hover a row: its line lights up; hover a line: the popup lists its relationships with the volume link only
                    cdp.js("document.querySelector('#sm-t tbody[data-edge=\"cluster-a01>cluster-b01\"]').dispatchEvent(new Event('mouseenter'))")
                    self.assertEqual(cdp.js("document.querySelectorAll('#sm-map .ok-lgrp.hl').length"), 1)
                    self.assertTrue(cdp.js("document.getElementById('sm-map').classList.contains('dim')"))
                    cdp.js("var g=document.querySelector('#sm-map .ok-lgrp[data-edge=\"cluster-a01>cluster-b01\"]'); g.dispatchEvent(new Event('mouseenter')); g.dispatchEvent(new Event('click'))")
                    self.assertFalse(cdp.js("document.getElementById('sm-pop').hidden"))
                    self.assertEqual(cdp.js("document.querySelectorAll('#sm-pop li').length"), 5)
                    self.assertEqual(cdp.js("document.querySelectorAll('#sm-pop a').length"), 4)      # the SVM-DR row has no volume to link
                    self.assertTrue(cdp.js("Array.from(document.querySelectorAll('#sm-pop a')).every(a => a.getAttribute('href').startsWith('/portal/ops?q='))"))
                    self.assertEqual(cdp.js("document.querySelectorAll('#sm-t tbody.hl').length"), 5)
                    # the system chip filters by source OR destination
                    cdp.js("var s=document.getElementById('sm-sys'); s.value='cluster-a02'; s.dispatchEvent(new Event('change'))")
                    self.assertEqual(cdp.js("document.querySelectorAll('#sm-t tbody[data-edge]').length"), 3)
                    cdp.js("var s=document.getElementById('sm-sys'); s.value='B'; s.dispatchEvent(new Event('change'))")
                    self.assertEqual(cdp.js("document.querySelectorAll('#sm-t tbody[data-edge]').length"), 10)
                    cdp.js("var s=document.getElementById('sm-sys'); s.value='all'; s.dispatchEvent(new Event('change'))")
                    # the type filter and the tiles
                    cdp.js("var s=document.getElementById('sm-kind'); s.value='Vault'; s.dispatchEvent(new Event('change'))")
                    self.assertEqual(cdp.js("document.querySelectorAll('#sm-t tbody[data-edge]').length"), 2)
                    cdp.js("var s=document.getElementById('sm-kind'); s.value='all'; s.dispatchEvent(new Event('change'))")
                    cdp.js("document.querySelector('.ok-tile[data-f=\"crit\"]').click()")
                    self.assertEqual(cdp.js("document.querySelectorAll('#sm-t tbody[data-edge]').length"), 2)
                    cdp.js("document.querySelector('.ok-tile[data-f=\"all\"]').click()")
                    self.assertEqual(cdp.js("document.querySelectorAll('#sm-t tbody[data-edge]').length"), 13)
                    # the search
                    cdp.js("var i=document.getElementById('sm-q'); i.value='vol_far'; i.dispatchEvent(new Event('input'))")
                    self.assertEqual(cdp.js("document.querySelectorAll('#sm-t tbody[data-edge]').length"), 1)
                    cdp.js("var i=document.getElementById('sm-q'); i.value=''; i.dispatchEvent(new Event('input'))")
                    # the sort: by lag descending
                    cdp.js("document.querySelector('#sm-t th[data-k=\"lag\"]').click(); document.querySelector('#sm-t th[data-k=\"lag\"]').click()")
                    self.assertIn("vol_app01", cdp.js("document.querySelector('#sm-t tbody[data-edge] .ok-c-src').textContent"))
                    cdp.js("document.querySelector('#sm-t th[data-k=\"health\"]').click()")
        errs = [e for e in cdp.console_errors if "favicon" not in str(e).lower() and not str(e).startswith("eval-exc")]   # the page's own errors (not the harness probes during navigation)
        self.assertEqual(errs, [], errs)
        montage = os.path.join(shots_dir, "montage.png")
        if shutil.which("magick"):
            import subprocess
            subprocess.run(["magick", "montage"] + shots + ["-tile", "2x2", "-geometry", "640x400+6+6", "-background", "#888", "-quality", "80", montage.replace(".png", ".jpg")], check=False, timeout=120)


if __name__ == "__main__":
    unittest.main()
