#!/usr/bin/env python3
"""1.157.0: Operations > SnapMirror page - the filter's relationship rows (CLI + REST shapes, the schedule lag check,
fields not read stay unknown, the source side merged), the portal's model and routes. Placeholders only."""
import datetime
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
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
    data.setdefault("snapmirror_src", [])
    c["data"] = dict((k, {"records": v}) for k, v in data.items())
    return c


class FilterTests(unittest.TestCase):
    def test_cli_shape_carries_every_field(self):
        p = L._snapmirror([cluster(snapmirror_cli=[cli_rec()], schedules=[{"name": "hourly", "interval": "PT1H"}])], OPTS)
        r = p["rows"][0]
        self.assertEqual((r["st"], r["word"], r["type"], r["kind"], r["policy"], r["sched"]), ("ok", "Healthy", "XDP", "Mirror-vault", "MirrorAndVault", "hourly"))
        self.assertEqual((r["src_svm"], r["src_vol"], r["dst_svm"], r["dst_vol"], r["dst_cluster"]), ("svm01", "vol_ds01", "svm_dr", "vol_ds01_dr", "cluster-b01"))
        self.assertEqual((r["last_size"], r["last_dur"], r["total_bytes"], r["total_secs"], r["last_type"]), (734003200, 42, 98765432100, 86400, "update"))
        self.assertEqual((r["lag"], r["per"], r["seen"]), (723, 3600, "destination"))
        self.assertEqual(p["counts"], {"all": 1, "broken": 0, "lagging": 0, "transferring": 0, "source_only": 0, "unknown": 0, "healthy": 1, "incomplete": False})
        # the rows the VI & NetApp dashboard uses keep their meaning
        for k in ("st", "word", "src", "dst", "dc", "addr", "state", "why", "lag", "sched", "per", "last"):
            self.assertIn(k, p["rows"][0])

    def test_denied_cli_with_complete_rest_and_failed_source_fallback(self):
        c = cluster(snapmirror=[rest_rec(transfer={})])
        c["data"]["snapmirror_cli"] = {"error": "denied"}
        c["data"]["snapmirror_src_cli"] = {"error": "denied"}
        part = L._snapmirror([c], OPTS)
        self.assertEqual((part["errors"], part["counts"]["incomplete"], part["counts"]["healthy"]), ([], False, 1))
        c["data"]["snapmirror_src"] = {"error": "unavailable"}
        partial = L._snapmirror([c], OPTS)
        self.assertTrue(partial["counts"]["incomplete"])
        self.assertTrue(any("snapmirror_src not read" in msg for msg in partial["errors"]))

    def test_rest_shape(self):
        p = L._snapmirror([cluster(snapmirror=[rest_rec()])], OPTS)
        r = p["rows"][0]
        self.assertEqual((r["word"], r["kind"], r["src_cluster"], r["dst_cluster"], r["sched"], r["policy"]), ("Transferring", "Mirror", "cluster-a01", "cluster-b01", "hourly", "MirrorAllSnapshots"))
        self.assertEqual((r["prog"], r["last_size"], r["last_dur"], r["total_bytes"], r["total_secs"]), (1048576, 1048576, 65, 5000, 600))
        self.assertEqual(p["counts"]["transferring"], 1)

    def test_schedule_lag_check_uses_the_fetched_schedule(self):
        c = cluster(snapmirror_cli=[cli_rec(lag_time="3:00:00", schedule="hourly")], schedules=[{"name": "hourly", "interval": "PT1H"}])
        r = L._snapmirror([c], OPTS)["rows"][0]
        self.assertEqual((r["st"], r["word"], r["per"]), ("warning", "Lagging", 3600))        # 3 h behind an hourly schedule: lagging under 24 h
        c = cluster(snapmirror_cli=[cli_rec(lag_time="3:00:00", schedule="daily")], schedules=[{"name": "daily", "cron": {"hours": [1], "minutes": [0]}}])
        self.assertEqual(L._snapmirror([c], OPTS)["rows"][0]["st"], "ok")
        c = cluster(snapmirror_cli=[cli_rec(lag_time="3:00:00", schedule="hourly")])        # schedule named but not read: the hour limits only
        self.assertEqual(L._snapmirror([c], OPTS)["rows"][0]["st"], "ok")

    def test_missing_fields_are_unknown_never_zero_or_green(self):
        p = L._snapmirror([cluster(snapmirror_cli=[{"source_path": "svm01:v1", "destination_path": "svm_dr:v1_dr"}])], OPTS)
        r = p["rows"][0]
        self.assertEqual((r["st"], r["word"]), ("unknown", "Unknown"))
        for k in ("lag", "last_size", "last_dur", "total_bytes", "total_secs", "prog", "per"):
            self.assertIsNone(r[k], k)
        self.assertEqual((r["sched"], r["policy"], r["last"]), ("", "", ""))
        self.assertEqual(p["counts"]["unknown"], 1)
        self.assertEqual(p["counts"]["healthy"], 0)
        p = L._snapmirror([cluster(snapmirror=[{"source": {"path": "a:b"}, "destination": {"path": "c:d"}, "state": "snapmirrored"}])], OPTS)
        self.assertEqual((p["rows"][0]["st"], p["rows"][0]["word"]), ("unknown", "Unknown"))       # a state alone, no health or lag: never green
        self.assertIsNone(p["rows"][0]["last_size"])
        p = L._snapmirror([cluster(snapmirror=[{"source": {"path": "a:b"}, "destination": {"path": "c:d"}, "state": "snapmirrored", "transfer": {"state": "transferring"}}])], OPTS)
        self.assertEqual((p["rows"][0]["st"], p["rows"][0]["word"]), ("unknown", "Transferring"))  # a transfer alone: not green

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
        words = dict((r["dst_vol"], (r["st"], r["word"])) for r in p["rows"])
        self.assertEqual(words, {"v9": ("critical", "Broken off"), "v8": ("critical", "Unhealthy"), "v7": ("critical", "Lagging"), "v6": ("ok", "Transferring")})
        self.assertEqual([r["dst_vol"] for r in p["rows"]], ["v7", "v8", "v9", "v6"])        # problems first, the biggest lag first
        self.assertEqual(p["rows"][3]["why"], "50.0 MB moved so far")
        self.assertEqual(p["counts"], {"all": 4, "broken": 3, "lagging": 0, "transferring": 1, "source_only": 0, "unknown": 0, "healthy": 0, "incomplete": False})

    def test_source_side_merged_and_deduped(self):
        a = cluster(snapmirror_src_cli=[{"source_path": "svm01:vol_ds01", "destination_path": "svm_dr:vol_ds01_dr", "relationship_type": "XDP"},
                                        {"source_path": "svm01:vol_far", "destination_path": "svm_x:vol_far_dr", "relationship_type": "XDP", "policy_type": "vault",
                                         "relationship_status": "Transferring", "transfer_progress": "1024"}])
        a["_name"], a["address"] = "cluster-a01", "192.0.2.20"
        b = cluster(snapmirror_cli=[cli_rec()])
        p = L._snapmirror([a, b], OPTS)
        self.assertEqual(p["counts"]["all"], 2)
        self.assertEqual(p["counts"]["source_only"], 1)
        far = [r for r in p["rows"] if r["dst_vol"] == "vol_far_dr"][0]
        self.assertEqual((far["seen"], far["st"], far["word"], far["kind"], far["src_cluster"], far["dst_cluster"]), ("source", "unknown", "Transferring", "Vault", "cluster-a01", ""))
        self.assertIn("seen from the source only", far["why"])
        self.assertIsNone(far["lag"])
        both = [r for r in p["rows"] if r["dst_vol"] == "vol_ds01_dr"][0]
        self.assertEqual((both["seen"], both["src_cluster"], both["dst_cluster"]), ("destination", "cluster-a01", "cluster-b01"))
        # REST shape of the source side
        a2 = cluster(snapmirror_src=[{"source": {"path": "svm01:v", "cluster": {"name": "cluster-a01"}}, "destination": {"path": "svm_y:v_dr", "cluster": {"name": "cluster-y"}}, "policy": {"type": "sync"}}])
        r = L._snapmirror([a2], OPTS)["rows"][0]
        self.assertEqual((r["seen"], r["kind"], r["src_cluster"], r["dst_cluster"]), ("source", "Synchronous", "cluster-a01", "cluster-y"))

    def test_source_listings_with_the_same_path_on_distinct_destinations(self):
        src = {"path": "svm:primary", "cluster": {"name": "SITEA-01"}}

        def dest(name):
            return {"source": src, "destination": {"path": "svm:backup", "cluster": {"name": name}}}

        p = L._snapmirror([cluster(snapmirror=[dest("SITEB-01")],
                                   snapmirror_src=[dest("SITEB-01"), dest("SITEB-02"), dest("SITEB-03")])], OPTS)
        self.assertEqual([(r["dst_cluster"], r["seen"]) for r in p["rows"]],
                         [("SITEB-01", "destination"), ("SITEB-02", "source"), ("SITEB-03", "source")])

    def test_saved_part_keeps_every_relationship_and_reports_incomplete_reads(self):
        recs = [cli_rec(destination_path="svm_dr:vol_%04d" % i) for i in range(L.ROWS_MAX + 7)]
        p = L._snapmirror([cluster(snapmirror_cli=recs)], OPTS)
        self.assertEqual(len(p["rows"]), len(recs))
        self.assertNotIn("all", p)
        self.assertEqual((p["counts"]["all"], p["counts"]["incomplete"]), (L.ROWS_MAX + 7, False))
        c = cluster(snapmirror_cli=recs[:3])
        c["data"]["snapmirror_cli"]["truncated"] = True
        p = L._snapmirror([c], OPTS)
        self.assertTrue(p["counts"]["incomplete"])
        self.assertTrue(any("list incomplete: 3+" in e for e in p["errors"]))
        self.assertTrue(any("only the first 3 records" in e for e in p["errors"]))

    def test_split_path(self):
        self.assertEqual(L._split_path("svm01:vol1"), ("", "svm01", "vol1"))
        self.assertEqual(L._split_path("svm01:"), ("", "svm01", ""))
        self.assertEqual(L._split_path("cluster-a01://svm01/vol1"), ("cluster-a01", "svm01", "vol1"))



def iso(ts):
    import datetime
    return datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def live_fixture(now=NOW):
    """three clusters read live (SITEA x2, SITEB), one not reached (SITEC, a last good read), one source-only relationship to a
    cluster that is not configured, the schedules, long names"""
    a01 = {"cluster": "cluster-a01", "failed": {}, "schedules": {"hourly": 3600, "daily": 86400, "5min": 300}, "snapmirror": [
        {"src": "svm01:vol_ds01", "dst": "svm01_dr:vol_ds01_dr", "state": "snapmirrored", "healthy": True, "lag_s": 48 * 60, "why": "", "src_svm": "svm01", "dst_svm": "svm01_dr",
         "src_cluster": "", "dst_cluster": "cluster-b01", "policy": "MirrorAllSnapshots", "ptype": "async", "status": "idle", "prog": None, "last": iso(now - 2900),
         "last_dur_s": 360, "sched": "hourly", "total_bytes": 4 * 10 ** 12, "total_secs": 312 * 3600, "last_type": "update"},
        {"src": "svm01:vol_ds02", "dst": "svm01_dr:vol_ds02_dr", "state": "snapmirrored", "healthy": True, "lag_s": 72 * 60, "why": "", "src_svm": "svm01", "dst_svm": "svm01_dr",
         "src_cluster": "", "dst_cluster": "cluster-b01", "policy": "MirrorAllSnapshots", "ptype": "async", "status": "transferring", "prog": 4 * 10 ** 9, "last": "",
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
    a02 = {"cluster": "cluster-a02", "failed": {"snapmirror_src": "HTTP 400 list_destinations_only", "schedules": "HTTP 404"}, "schedules": None, "snapmirror": [
        {"src": "svm11:vol_ds11", "dst": "svm11_dr:vol_ds11_dr", "state": "snapmirrored", "healthy": True, "lag_s": 54 * 60, "why": "", "src_svm": "svm11", "dst_svm": "svm11_dr",
         "src_cluster": "", "dst_cluster": "cluster-b01", "policy": "MirrorAllSnapshots", "ptype": "async", "status": "idle", "prog": None, "last": iso(now - 3240),
         "last_dur_s": 400, "sched": "hourly", "total_bytes": 10 ** 12, "total_secs": 260 * 3600, "last_type": "update"},
        {"src": "svm11:vol_ds13", "dst": "svm11_dr:vol_ds13_dr", "state": "snapmirrored", "healthy": False, "lag_s": 52 * 3600, "why": "Last transfer failed: destination volume out of space",
         "src_svm": "svm11", "dst_svm": "svm11_dr", "src_cluster": "", "dst_cluster": "cluster-b01", "policy": "MirrorAllSnapshots", "ptype": "async", "status": "idle", "prog": None,
         "last": iso(now - 52 * 3600), "last_dur_s": None, "sched": "hourly", "total_bytes": None, "total_secs": None, "last_type": ""},
        {"src": "svm11:/cg/cg_sql", "dst": "svm11_dr:/cg/cg_sql_dr", "state": "in_sync", "healthy": True, "lag_s": 0, "why": "", "src_svm": "svm11", "dst_svm": "svm11_dr",
         "src_cluster": "", "dst_cluster": "cluster-b01", "policy": "Sync", "ptype": "sync", "status": "idle", "prog": None, "last": "", "last_dur_s": None, "sched": "",
         "total_bytes": None, "total_secs": None, "last_type": ""},
    ], "snapmirror_src": None}
    b01 = {"cluster": "cluster-b01", "failed": {}, "schedules": {"hourly": 3600}, "snapmirror": [
        {"src": "svm21:vol_new23", "dst": "svm21_dr:vol_new23_dr", "state": "uninitialized", "healthy": True, "lag_s": None, "why": "", "src_svm": "svm21", "dst_svm": "svm21_dr",
         "src_cluster": "cluster-b01", "dst_cluster": "cluster-a01", "policy": "MirrorAllSnapshots", "ptype": "async", "status": "idle", "prog": None, "last": "",
         "last_dur_s": None, "sched": "hourly", "total_bytes": None, "total_secs": None, "last_type": ""},
        {"src": "svm21:vol_ds21", "dst": "svm21_dr:vol_ds21_dr", "state": "snapmirrored", "healthy": True, "lag_s": 40 * 60, "why": "", "src_svm": "svm21", "dst_svm": "svm21_dr",
         "src_cluster": "cluster-b01", "dst_cluster": "cluster-a01", "policy": "MirrorAllSnapshots", "ptype": "async", "status": "idle", "prog": None, "last": iso(now - 2400),
         "last_dur_s": 200, "sched": "hourly", "total_bytes": 10 ** 12, "total_secs": 150 * 3600, "last_type": "update"},
    ], "snapmirror_src": []}
    # the destination of the a01 rows reads them too (b01 is their destination cluster): one relationship, written both ways
    b01["snapmirror"] = b01["snapmirror"] + [dict(a01["snapmirror"][0], src="cluster-a01://svm01/vol_ds01", dst="SVM01_DR:vol_ds01_dr", src_cluster="cluster-a01", dst_cluster="")]
    srcs = {}
    for k, snap in (("ontap:192.0.2.11", a01), ("ontap:192.0.2.12", a02), ("ontap:192.0.2.21", b01)):
        srcs[k] = {"kind": "ontap", "name": snap["cluster"], "state": "ok", "why": "", "at": now - 20, "tried": now - 20, "next_try": None, "snap": snap, "fail_since": None}
    srcs["ontap:192.0.2.31"] = {"kind": "ontap", "name": "cluster-c01", "state": "error", "why": "ONTAP cluster-c01: connection refused", "at": now - 900, "snap": None, "fail_since": now - 600}
    return {"sources": srcs, "history": {}, "cap_history": {}}


def field_fixture(now=NOW):
    """shaped like the field: 3 sites, 7 clusters in one, 12 lines (ok, failed, warning, not read, transferring), 43 relationships,
    long cluster names; one destination cluster is never read (its lines come from the source side only)"""
    A = ["ntap-sitea-prod-cluster-%02d" % i for i in range(1, 8)]
    B = ["ntap-siteb-dr-cluster-%02d" % i for i in range(1, 4)]
    C = ["ntap-sitec-vault-cluster-%02d" % i for i in range(1, 3)]
    edges = [(A[0], B[0], 11, "ok"), (A[1], B[0], 8, "critical"), (A[2], B[1], 4, "ok"), (A[3], B[1], 3, "warning"), (A[4], B[2], 2, "ok"), (A[5], C[0], 5, "ok"),
             (A[6], C[0], 3, "critical"), (A[0], C[1], 2, "unread"), (B[0], A[0], 1, "ok"), (B[1], A[2], 2, "ok"), (A[1], C[1], 1, "unread"), (B[2], C[0], 1, "xfer")]
    snaps = dict((c, {"cluster": c, "failed": {}, "schedules": {"hourly": 3600}, "snapmirror": [], "snapmirror_src": []}) for c in A + B + C if c != C[1])
    k = 0
    for src, dst, n, kind in edges:
        for i in range(n):
            k += 1
            row = {"src": "svm_%s:vol_%03d" % (src[-2:], k), "dst": "svm_%s_dr:vol_%03d_dr" % (dst[-2:], k), "state": "snapmirrored", "healthy": True, "lag_s": 1800, "why": "",
                   "src_svm": "svm_" + src[-2:], "dst_svm": "svm_%s_dr" % dst[-2:], "src_cluster": src, "dst_cluster": "", "policy": "MirrorAllSnapshots", "ptype": "async",
                   "status": "idle", "prog": None, "last": iso(now - 1800), "last_dur_s": 120, "sched": "hourly", "total_bytes": 10 ** 11, "total_secs": 7200, "last_type": "update"}
            if kind == "critical" and i == 0:
                row.update(state="broken_off", healthy=False, lag_s=90 * 3600, why="destination is writable")
            if kind == "warning" and i == 0:
                row.update(lag_s=26 * 3600)
            if kind == "xfer":
                row.update(status="transferring", prog=10 ** 9)
            if kind == "unread":
                snaps[src]["snapmirror_src"].append({"src": row["src"], "dst": row["dst"], "src_svm": row["src_svm"], "src_cluster": "", "dst_svm": row["dst_svm"], "dst_cluster": dst, "ptype": "async"})
            else:
                snaps[dst]["snapmirror"].append(row)
    srcs = {}
    for i, c in enumerate(A + B + C):
        if c == C[1]:
            srcs["ontap:192.0.2.%d" % (100 + i)] = {"kind": "ontap", "name": c, "state": "error", "why": "ONTAP %s: connection refused" % c, "at": None, "snap": None, "fail_since": now - 600}
        else:
            srcs["ontap:192.0.2.%d" % (100 + i)] = {"kind": "ontap", "name": c, "state": "ok", "why": "", "at": now - 20, "tried": now - 20, "next_try": None, "snap": snaps[c], "fail_since": None}
    return {"sources": srcs, "history": {}, "cap_history": {}}


FIELD_ROWS = 43
N_ROWS = 12          # 6 + 3 + 2 read on their destination clusters, 1 seen from its source only; the duplicate (ds01 twice) folded
OPTS = {"site_pattern": r"cluster-([a-z])", "snapmirror_lag_warn_hours": 24, "snapmirror_lag_crit_hours": 72}


class BuildDocTests(unittest.TestCase):
    def test_live_only_dedupe_sites_edges_counts(self):
        d = SM.build_doc(view=live_fixture(), opts=OPTS, now=NOW, base="/portal/")
        by = dict(((r["src_vol"] or r["src_svm"], r["dst_vol"] or r["dst_svm"]), r) for r in d["rows"])
        by.update(dict(((r["src"], r["dst"]), r) for r in d["rows"]))
        self.assertEqual(len(d["rows"]), N_ROWS)
        self.assertTrue(all(r["from"] == "live" for r in d["rows"]))
        self.assertEqual(d["counts"]["source_only"], 1)
        far = by[("vol_far", "vol_far_dr")]
        self.assertEqual((far["seen"], far["st"], far["word"], far["dst_cluster"], far["src_cluster"]), ("source", "unknown", "Unknown", "cluster-x99", "cluster-a01"))
        ds01 = by[("vol_ds01", "vol_ds01_dr")]
        self.assertEqual((ds01["seen"], ds01["src_cluster"], ds01["dst_cluster"], ds01["reported_by"]), ("destination", "cluster-a01", "cluster-b01", ["cluster-a01", "cluster-b01"]))
        self.assertIn("reported by both cluster-a01 and cluster-b01", ds01["both"])
        self.assertEqual(by[("svm01", "svm01_dr")]["kind"], "SVM-DR")
        self.assertEqual(by[("svm11:/cg/cg_sql", "svm11_dr:/cg/cg_sql_dr")]["kind"], "Consistency group")
        self.assertEqual([c["name"] for c in d["clusters"]], ["cluster-a01", "cluster-a02", "cluster-b01", "cluster-c01", "cluster-x99"])
        self.assertEqual((d["clusters"][0]["site"], d["clusters"][3]["read"]), ("A", False))
        edges = dict((e["id"], e) for e in d["edges"])
        self.assertEqual((edges["cluster-a01>cluster-b01"]["n"], edges["cluster-a01>cluster-b01"]["worst"], edges["cluster-a01>cluster-b01"]["transferring"]), (5, "critical", 1))
        self.assertEqual(edges["cluster-a01>cluster-x99"]["worst"], "unknown")
        self.assertEqual((d["counts"]["critical"], d["counts"]["warning"], d["counts"]["transferring"], d["counts"]["unknown"], d["counts"]["healthy"]), (2, 2, 1, 1, 6))
        self.assertEqual((d["counts"]["clusters_not_read"], d["not_read"]), (1, ["cluster-c01"]))
        self.assertEqual(d["source"], "live")
        self.assertEqual(d["rows"][0]["st"], "critical")                      # problems first
        self.assertEqual(len(d["reads"]), 4)
        self.assertEqual((d["limits"]["warn_h"], d["limits"]["crit_h"]), (24.0, 72.0))
        self.assertIn("portal_wall_snapmirror_lag", d["limits"]["source"])
        for r in d["rows"]:
            for k in ("id", "edge", "lag_text", "transferring", "src_site", "dst_site", "read_at", "stale"):
                self.assertIn(k, r)

    def test_cluster_not_read_is_said_with_its_last_good_read(self):
        """gate item 1: ONE source - a cluster not read live: a line with its last good read, the count; nothing shown as healthy for it"""
        d = SM.build_doc(view=live_fixture(), opts=OPTS, now=NOW)
        line = [e for e in d["errors"] if e.startswith("cluster cluster-c01 not read")]
        self.assertEqual(len(line), 1)
        self.assertIn("connection refused", line[0])
        self.assertIn("last live read " + iso(NOW - 900), line[0])
        self.assertEqual(d["counts"]["clusters_not_read"], 1)
        v = live_fixture()
        v["sources"]["ontap:192.0.2.31"]["at"] = None
        self.assertTrue(any(e.endswith("last live read never") for e in SM.build_doc(view=v, opts=OPTS, now=NOW)["errors"]))
        self.assertFalse(any(r["st"] == "ok" and r["reported_by"] == ["cluster-c01"] for r in d["rows"]))
        d = SM.build_doc(view={"sources": {}}, opts=OPTS, now=NOW)
        self.assertEqual((d["source"], d["rows"], d["reads"]), ("none", [], []))

    def test_one_judge_everywhere(self):
        """gate item 2: the page, the VI dashboard's live rows (ops_model) and the report rows (the filter) judge the same"""
        import ops_model
        cases = [("snapmirrored", True, 3600, "idle", None), ("snapmirrored", None, None, "idle", None), ("snapmirrored", None, None, "transferring", None),
                 ("snapmirrored", True, 3 * 3600, "idle", 3600), ("snapmirrored", True, 3 * 3600, "idle", 86400), ("snapmirrored", True, 49 * 3600, "idle", None),
                 ("broken-off", True, 60, "idle", None), ("snapmirrored", False, 60, "idle", None), ("quiesced", True, 60, "idle", None), ("uninitialized", True, None, "idle", None),
                 ("snapmirrored", True, 60, "Transferring", None), ("", None, None, "", None), ("snapmirrored", True, 73 * 3600, "idle", None), ("snapmirrored", None, 100, "idle", None)]
        for c in cases:
            a = SM.judge(c[0], c[1], c[2], c[3], c[4], 86400, 172800)
            self.assertEqual(a, L.sm_judge(c[0], c[1], c[2], c[3], c[4], 86400, 172800), c)
            self.assertEqual(a, ops_model._sm_judge(c[0], c[1], c[2], c[3], c[4], 86400, 172800), c)
        self.assertEqual(SM.judge("snapmirrored", None, None, "idle", None, 86400, 172800), ("unknown", "Unknown"))              # health and lag absent: never green
        self.assertEqual(SM.judge("snapmirrored", None, None, "transferring", None, 86400, 172800), ("unknown", "Transferring"))  # a transfer alone: not green
        self.assertEqual(SM.judge("snapmirrored", True, 3 * 3600, "idle", 3600, 86400, 172800), ("warning", "Lagging"))           # 3 h behind an hourly schedule
        self.assertEqual(SM.judge("snapmirrored", True, 3 * 3600, "idle", None, 86400, 172800), ("ok", "Healthy"))
        self.assertEqual(SM.judge("snapmirrored", True, 49 * 3600, "idle", None, 86400, 72 * 3600), ("warning", "Lagging"))
        self.assertEqual(SM.judge("snapmirrored", True, 49 * 3600, "idle", None, 86400, 48 * 3600), ("critical", "Lagging"))
        self.assertEqual(SM.judge("broken-off", True, 60, "idle", None, 86400, 172800), ("critical", "Broken off"))
        self.assertEqual(SM.judge("quiesced", True, 60, "idle", None, 86400, 172800), ("warning", "Quiesced"))
        self.assertEqual(SM.judge("snapmirrored", True, 60, "Transferring", None, 86400, 172800), ("ok", "Transferring"))

    def test_live_rows_judged_with_schedule_and_portal_limits(self):
        """gate items 2/3: 3 h lag on an hourly schedule is lagging on the live row too; portal limits of 2 h / 4 h apply to live rows"""
        v = live_fixture()
        snap = v["sources"]["ontap:192.0.2.11"]["snap"]
        snap["snapmirror"] = [dict(snap["snapmirror"][0], lag_s=3 * 3600, sched="hourly"), dict(snap["snapmirror"][1], lag_s=5 * 3600, sched="", status="idle", dst="svm01_dr:v5h")]
        d = SM.build_doc(view={"sources": {"ontap:192.0.2.11": v["sources"]["ontap:192.0.2.11"]}}, opts=OPTS, now=NOW)
        by = dict((r["dst"], r) for r in d["rows"])
        self.assertEqual((by["svm01_dr:vol_ds01_dr"]["st"], by["svm01_dr:vol_ds01_dr"]["word"], by["svm01_dr:vol_ds01_dr"]["per"]), ("warning", "Lagging", 3600.0))
        self.assertEqual(by["svm01_dr:v5h"]["st"], "ok")
        d = SM.build_doc(view={"sources": {"ontap:192.0.2.11": v["sources"]["ontap:192.0.2.11"]}}, opts=dict(OPTS, snapmirror_lag_warn_hours=2, snapmirror_lag_crit_hours=4), now=NOW)
        by = dict((r["dst"], r) for r in d["rows"])
        self.assertEqual((by["svm01_dr:v5h"]["st"], by["svm01_dr:v5h"]["word"]), ("critical", "Lagging"))
        # a01 reads its schedules, a02 did not: the page says so, the lag is judged by the hour limits there
        d = SM.build_doc(view=live_fixture(), opts=OPTS, now=NOW)
        self.assertTrue(any(e.startswith("schedules not read on cluster-a02") for e in d["errors"]))
        self.assertTrue(any(e.startswith("source side not read on cluster-a02") for e in d["errors"]))

    def test_dedupe_normalized_worst_state_wins(self):
        """gate item 4: 'A://s/v' and 's:v' (any case) are one relationship; two reports that disagree keep the WORST and say both"""
        now = NOW
        def src(name, rows, src_rows=None):
            return {"kind": "ontap", "name": name, "state": "ok", "why": "", "at": now - 10, "snap": {"cluster": name, "failed": {}, "schedules": {}, "snapmirror": rows, "snapmirror_src": src_rows or []}}
        healthy = {"src": "cluster-a://s/v", "dst": "cluster-b://d/v", "state": "snapmirrored", "healthy": True, "lag_s": 60, "why": "", "src_cluster": "cluster-a", "dst_cluster": "cluster-b"}
        broken = {"src": "S:V", "dst": "D:V", "state": "broken_off", "healthy": False, "lag_s": 99999, "why": "writable", "src_cluster": "cluster-a", "dst_cluster": ""}
        d = SM.build_doc(view={"sources": {"ontap:1": src("cluster-a", [healthy]), "ontap:2": src("cluster-b", [broken])}}, opts=OPTS, now=now)
        self.assertEqual(len(d["rows"]), 1)
        r = d["rows"][0]
        self.assertEqual((r["st"], r["word"], r["reported_by"]), ("critical", "Broken off", ["cluster-a", "cluster-b"]))
        self.assertIn("reported by both cluster-a and cluster-b (the other says Healthy)", r["both"])
        self.assertEqual(d["counts"]["critical"], 1)
        # the other order: the healthy report second never replaces the broken one
        d = SM.build_doc(view={"sources": {"ontap:1": src("cluster-b", [broken]), "ontap:2": src("cluster-a", [healthy])}}, opts=OPTS, now=now)
        self.assertEqual((len(d["rows"]), d["rows"][0]["st"]), (1, "critical"))
        # a source-only listing and a destination's broken view: the destination's (worst) view, seen on the destination
        d = SM.build_doc(view={"sources": {"ontap:1": src("cluster-a", [], [{"src": "s:v", "dst": "d:v", "dst_cluster": "cluster-b"}]), "ontap:2": src("cluster-b", [broken])}}, opts=OPTS, now=now)
        self.assertEqual((len(d["rows"]), d["rows"][0]["st"], d["rows"][0]["seen"], d["counts"]["source_only"]), (1, "critical", "destination", 0))
        self.assertEqual(SM.norm_path("Cluster-A://SVM01/Vol1"), "svm01:vol1")
        self.assertEqual(SM.norm_path("cluster-a:svm01:vol1"), "svm01:vol1")
        self.assertEqual(SM.norm_path("svm01:"), "svm01:")

    def test_retained_snapshot_after_a_poll_error_is_shown_stale_never_dropped(self):
        """gate 2 'lost last-known failure': after a poll error the cluster's retained snapshot (a broken mirror) stays on the page,
        every row stale-marked with that read's time and age, judged by the one judge; the cluster is said to have failed"""
        now = NOW
        srcs = {"ontap:1": {"kind": "ontap", "name": "cluster-a", "state": "error", "why": "ONTAP cluster-a: connection timed out", "at": now - 1500, "fail_since": now - 300,
                            "snap": {"cluster": "cluster-a", "failed": {}, "schedules": {}, "snapmirror_src": [],
                                     "snapmirror": [{"src": "s:v", "dst": "d:v", "state": "broken_off", "healthy": False, "lag_s": 99999, "why": "writable"},
                                                    {"src": "s:v2", "dst": "d:v2", "state": "snapmirrored", "healthy": True, "lag_s": 60, "why": ""}]}}}
        d = SM.build_doc(view={"sources": srcs}, opts=OPTS, now=now)
        self.assertEqual(len(d["rows"]), 2)
        by = dict((r["dst"], r) for r in d["rows"])
        self.assertEqual((by["d:v"]["st"], by["d:v"]["stale"], by["d:v"]["retained"], by["d:v"]["read_at"], by["d:v"]["age_s"]), ("critical", True, True, iso(now - 1500), 1500.0))
        self.assertEqual((by["d:v2"]["st"], by["d:v2"]["stale"]), ("ok", True))
        self.assertEqual((d["counts"]["critical"], d["counts"]["stale"], d["counts"]["clusters_retained"], d["counts"]["clusters_not_read"]), (1, 2, 1, 0))
        self.assertEqual((d["source"], d["not_read"], d["reads"][0]["retained"], d["reads"][0]["state"]), ("retained", [], True, "error"))
        self.assertTrue(any(e.startswith("cluster cluster-a: the live read failed (ONTAP cluster-a: connection timed out) - its last snapshot is shown, read " + iso(now - 1500)) for e in d["errors"]))
        self.assertEqual([c for c in d["clusters"] if c["name"] == "cluster-a"][0]["retained"], True)

    def test_two_destinations_of_one_source_stay_two(self):
        """gate 2 item 5: 'B://d/v' and 'C://d/v' from one source are two relationships (two rows, two map lines)"""
        now = NOW
        src = {"kind": "ontap", "name": "cluster-a", "state": "ok", "why": "", "at": now - 10, "snap": {"cluster": "cluster-a", "failed": {}, "schedules": {}, "snapmirror": [], "snapmirror_src": [
            {"src": "s:v", "dst": "cluster-b://d/v", "dst_cluster": "cluster-b"}, {"src": "s:v", "dst": "cluster-c://d/v", "dst_cluster": "cluster-c"}]}}
        d = SM.build_doc(view={"sources": {"ontap:1": src}}, opts=OPTS, now=now)
        self.assertEqual(len(d["rows"]), 2)
        self.assertEqual(sorted(e["id"] for e in d["edges"]), ["cluster-a>cluster-b", "cluster-a>cluster-c"])

    def test_incomplete_list_reaches_the_page_json(self):
        """gate 2 item 11: a collection ONTAP did not give whole: the flag and its warning are in the JSON the page reads"""
        v = live_fixture()
        v["sources"]["ontap:192.0.2.12"]["snap"]["snapmirror"] = None
        v["sources"]["ontap:192.0.2.12"]["snap"]["failed"]["snapmirror"] = "/api/snapmirror/relationships: more pages than the reader takes"
        d = SM.build_doc(view=v, opts=OPTS, now=NOW)
        self.assertTrue(d["incomplete"])
        self.assertEqual(d["counts"]["incomplete"], 1)
        self.assertTrue(any("list incomplete" in e and "more pages" in e for e in d["errors"]))
        tmp = tempfile.mkdtemp(prefix="sm-inc-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, tmp, True)
        cfg, portal, handler = make_portal(tmp, view=v)
        code, body = request(portal, handler, "GET", "/api/ops/snapmirror")
        j = json.loads(body)
        self.assertEqual((code, j["incomplete"], j["counts"]["incomplete"]), (200, True, 1))
        self.assertTrue(any("list incomplete" in e for e in j["errors"]))

    def test_stale_destination_never_turns_a_source_listing_green_without_marks(self):
        now = NOW
        srcl = {"kind": "ontap", "name": "cluster-a", "state": "ok", "why": "", "at": now - 10,
                "snap": {"cluster": "cluster-a", "failed": {}, "schedules": {}, "snapmirror": [], "snapmirror_src": [{"src": "s:v", "dst": "d:v", "dst_cluster": "cluster-b"}]}}
        dst = {"kind": "ontap", "name": "cluster-b", "state": "ok", "why": "", "at": now - 3000,
               "snap": {"cluster": "cluster-b", "failed": {}, "schedules": {}, "snapmirror": [{"src": "s:v", "dst": "d:v", "state": "snapmirrored", "healthy": True, "lag_s": 60, "why": ""}], "snapmirror_src": []}}
        d = SM.build_doc(view={"sources": {"ontap:1": srcl, "ontap:2": dst}}, opts=OPTS, now=now)
        r = d["rows"][0]
        self.assertEqual((len(d["rows"]), r["st"], r["stale"], r["read_at"], r["seen"]), (1, "ok", True, iso(now - 3000), "destination"))
        self.assertEqual(d["counts"]["stale"], 1)

    def test_capacity_sum_with_and_without(self):
        """gate item 6: only rows with a byte value are summed; the rows without are counted; nothing read -> None, never 0"""
        c = SM.capacity([{"total_bytes": 10.0, "last_size": 1.0}, {"total_bytes": None, "last_size": 5.0}, {"total_bytes": None, "last_size": None}])
        self.assertEqual((c["bytes"], c["basis"], c["with"], c["without"]), (10.0, "total_bytes", 1, 2))
        c = SM.capacity([{"total_bytes": None, "last_size": 5.0}, {"total_bytes": None, "last_size": None}])
        self.assertEqual((c["bytes"], c["basis"], c["with"], c["without"]), (5.0, "last_size", 1, 1))
        c = SM.capacity([{"total_bytes": None, "last_size": None}])
        self.assertEqual((c["bytes"], c["basis"], c["without"]), (None, "none", 1))
        self.assertEqual(SM.capacity([])["bytes"], None)

    def test_list_not_read_whole_is_said(self):
        """gate item 5: a cluster whose SnapMirror collection was not read whole (more pages than taken): list incomplete, never silent"""
        v = live_fixture()
        v["sources"]["ontap:192.0.2.12"]["snap"]["snapmirror"] = None
        v["sources"]["ontap:192.0.2.12"]["snap"]["failed"]["snapmirror"] = "/api/snapmirror/relationships: more pages than the reader takes"
        d = SM.build_doc(view=v, opts=OPTS, now=NOW)
        self.assertEqual(d["counts"]["incomplete"], 1)
        self.assertIn("cluster-a02", d["not_read"])
        self.assertTrue(any("list incomplete" in e and "more pages" in e for e in d["errors"]))

    def test_capped(self):
        old = SM.MAX_ROWS
        SM.MAX_ROWS = 3
        try:
            d = SM.build_doc(view=live_fixture(), opts=OPTS, now=NOW)
            self.assertTrue(d["capped"])
            self.assertEqual(len(d["rows"]), 3)
            self.assertTrue(any("first 3" in e for e in d["errors"]))
        finally:
            SM.MAX_ROWS = old


class LiveCollectorTests(unittest.TestCase):
    """gate item 3: the source-side and schedule reads are best effort - a 400 there never discards the destination read or
    touches the login (an in-memory ONTAP: the destination read gives a broken mirror, list_destinations_only answers 400)"""

    def test_source_side_400_isolated(self):
        import test_wall_live as TW
        import wall_live as W
        o = TW.Ontap()
        base_h = TW.ontap_handler(o)

        class H(base_h):
            def go(self, verb):
                if "list_destinations_only" in self.path:
                    o.paths.append(self.path)
                    return self.out(400, {"error": {"message": "Unexpected argument \"list_destinations_only\"."}})
                return base_h.go(self, verb)
        srv, port = TW.serve(H)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        src = W.OntapSource("127.0.0.1:%d" % port, "wall-reader", "pw", verify=False)
        snap = src.poll()
        self.assertEqual(snap["snapmirror"][0]["state"], "broken_off")               # the destination read survives
        self.assertIsNone(snap["snapmirror_src"])
        self.assertIn("400", snap["failed"]["snapmirror_src"])
        self.assertIsNone(snap["schedules"])                                         # /api/cluster/schedules: 404 on this stub - isolated too
        self.assertIn("404", snap["failed"]["schedules"])
        self.assertTrue(src.login_ok)
        self.assertFalse(getattr(src.gate, "bad", False))
        self.assertTrue(any("list_destinations_only" in p for p in o.paths))
        d = SM.build_doc(view={"sources": {"ontap:x": {"kind": "ontap", "name": "cluster-sita01", "state": "ok", "why": "", "at": time.time(), "snap": snap}}}, opts=OPTS)
        self.assertEqual((len(d["rows"]), d["rows"][0]["st"]), (1, "critical"))
        self.assertTrue(any(e.startswith("source side not read on cluster-sita01") for e in d["errors"]))
        self.assertEqual(W.schedule_seconds({"name": "hourly", "interval": "PT1H"}), 3600)

    def test_source_side_401_fails_the_cluster_read(self):
        """gate 2: a 401/403 on the source-side (or schedule) read is the cluster's read failing - never published as ok"""
        import test_wall_live as TW
        import wall_live as W
        o = TW.Ontap()
        base_h = TW.ontap_handler(o)

        class H(base_h):
            def go(self, verb):
                if "list_destinations_only" in self.path:
                    return self.out(401, {"error": {"message": "not authorized"}})
                return base_h.go(self, verb)
        srv, port = TW.serve(H)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        src = W.OntapSource("127.0.0.1:%d" % port, "wall-reader", "pw", verify=False)
        with self.assertRaises(W.AuthError):
            src.poll()
        self.assertTrue(src.gate.bad)

    def test_source_side_timeout_isolated(self):
        """gate 2 item 1: a timeout on the source-side GET keeps the destination read and the login"""
        import test_wall_live as TW
        import wall_live as W
        o = TW.Ontap()
        base_h = TW.ontap_handler(o)

        class H(base_h):
            def go(self, verb):
                if "list_destinations_only" in self.path:
                    time.sleep(2.5)
                    return self.out(200, {"records": [], "num_records": 0})
                return base_h.go(self, verb)
        srv, port = TW.serve(H)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        src = W.OntapSource("127.0.0.1:%d" % port, "wall-reader", "pw", verify=False, timeout=1)
        snap = src.poll()
        self.assertEqual(snap["snapmirror"][0]["state"], "broken_off")
        self.assertIsNone(snap["snapmirror_src"])
        self.assertIn("timed out", snap["failed"]["snapmirror_src"].lower())
        self.assertTrue(src.login_ok)
        self.assertFalse(src.gate.bad)
        self.assertEqual(W.schedule_seconds({"name": "daily", "cron": {"hours": [1], "minutes": [0]}}), 86400)
        self.assertIsNone(W.schedule_seconds({"name": "odd"}))


def make_portal(tmp, operations="1", view=None, site_pattern=None, db=None, timers=False, grant=True):
    act_path = os.path.join(tmp, "actions.json")
    with open(act_path, "w", encoding="utf-8") as fh:
        json.dump({"actions": {}}, fh)
    env = {"PORTAL_DATA": tmp, "PORTAL_REPORTS": tmp, "PORTAL_ACTIONS": act_path, "PORTAL_AAP_URL": "https://aap.corp.example.mil", "PORTAL_AAP_TOKEN": "tok",
           "PORTAL_PATH": "/portal/", "PORTAL_WALL": "1", "PORTAL_OPERATIONS": operations, "PORTAL_NETAPP": "1", "PORTAL_WALL_TEST": "0" if timers else "1",
           "PORTAL_WALL_OPTS": json.dumps({"site_pattern": site_pattern or r"cluster-([a-z])"}),
           "PORTAL_ADMINS": json.dumps([ADMIN_CN]), "PORTAL_READERS": json.dumps([ADMIN_CN, VIEWER_CN])}
    cfg = sp.Config(env)
    portal = sp.Portal(cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
    if grant:
        from page_access_fixture import grant_pages
        grant_pages(cfg, ["snapmirror", "ops"], [VIEWER_CN])
    view = view if view is not None else live_fixture(now=time.time())        # the route judges freshness by the clock

    class _Col(object):
        def view(self_inner):
            return view

    class _FakeNal(object):
        def __init__(self_inner):
            self_inner.lock = threading.Condition()
            self_inner.db = db
            self_inner.reading = False
            self_inner.model = None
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
        self.cfg, self.portal, self.handler = make_portal(self.tmp, grant=False)

    def test_api_shape_auth_and_menu(self):
        from page_access_fixture import grant_pages
        code, body = request(self.portal, self.handler, "GET", "/api/ops/snapmirror", cn=None)
        self.assertIn(code, (401, 403, 302))
        self.cfg.page_access_enforce = True
        self.assertEqual(request(self.portal, self.handler, "GET", "/api/ops/snapmirror")[0], 403)
        self.assertEqual(request(self.portal, self.handler, "GET", "/ops/snapmirror")[0], 403)
        grant_pages(self.cfg, ["snapmirror", "ops"], [VIEWER_CN])
        code, body = request(self.portal, self.handler, "GET", "/api/ops/snapmirror")
        self.assertEqual(code, 200)
        d = json.loads(body)
        for k in ("rows", "clusters", "edges", "counts", "capacity", "reads", "errors", "limits", "refresh_s", "source", "capped", "max_rows"):
            self.assertIn(k, d)
        self.assertEqual(d["refresh_s"], 45)
        self.assertEqual(len(d["rows"]), N_ROWS)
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

    def _serve(self, view=None, site_pattern=None, db=None, timers=False):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import urllib.request
        tmp = tempfile.mkdtemp(prefix="sm-chrome-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, tmp, True)
        cfg, portal, h_cls = make_portal(tmp, view=view, site_pattern=site_pattern, db=db, timers=timers)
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
      var mapCard = svg.closest('.ok-card'), mcR = mapCard.getBoundingClientRect();
      lblR.forEach(function (l) { if (l.left < mcR.left - 1 || l.right > mcR.right + 1 || l.top < sb.top - 1 || l.bottom > sb.bottom + 1) { out.bad.push('map label outside the card'); } });
      Array.prototype.forEach.call(svg.querySelectorAll('.ok-site-l'), function (t) { var r = t.getBoundingClientRect(); nodeR.concat(lblR).forEach(function (n) { if (inter(r, n)) { out.bad.push('site title overdrawn'); } }); });
      Array.prototype.forEach.call(svg.querySelectorAll('.ok-ln'), function (path) {
        var L = path.getTotalLength(), n = 60;
        for (var i = 1; i < n; i++) {
          var pt = path.getPointAtLength(L * i / n), px = sb.left + pt.x, py = sb.top + pt.y;
          if (L * i / n < 10 || L * (1 - i / n) < 10) { continue; }
          nodeR.forEach(function (r) { if (px > r.left + 1 && px < r.right - 1 && py > r.top + 1 && py < r.bottom - 1) { out.bad.push('line through a node: ' + path.parentNode.getAttribute('data-edge')); } });
        }
      });
      out.hiddenLabels = svg.querySelectorAll('.ok-lgrp.nolabel').length;
      out.nodesN = nodeR.length; out.mapH = sb.height;
      out.mapText = Math.min.apply(null, Array.prototype.map.call(svg.querySelectorAll('text'), function (t) { return parseFloat(getComputedStyle(t).fontSize) * (sb.width / (svg.viewBox.baseVal.width || sb.width)); }));
      var acts = Array.prototype.filter.call(root.querySelectorAll('a, button'), function (el) {
        var t = (el.textContent + ' ' + (el.getAttribute('href') || '')).toLowerCase();
        if (el.matches('#sm-prev-run, #sm-next-run')) { return false; }
        return /expand|launch|\brun\b|actions[/]/.test(t);
      });
      out.actions = acts.length;
      out.hiddenType = document.querySelector('#sm-t th.ok-c-type').offsetParent === null;
      out.hiddenTime = document.querySelector('#sm-t th.ok-c-time').offsetParent === null;
      out.hiddenPol = document.querySelector('#sm-t th.ok-c-pol').offsetParent === null;
      var det = document.getElementById('sm-reads'); if (det) { det.open = true; }
      out.text = root.innerText;
      return JSON.stringify(out);
    } catch (e) { return JSON.stringify({bad: ["JS error: " + e.message + " " + String(e.stack).slice(0, 300)], rows: -1}); } })()"""

    def test_field_shaped_map_legible_and_pinnable(self):
        """the field's shape (3 sites, 7 clusters in one, 12 lines, 43 relationships, long names) at 1280 and 800, light and dark:
        no badge on a node, another badge or outside the card; no line through a node; site titles readable; the pinned map stays
        in view after a 2000 px scroll; no side scroll"""
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        base, tmp = self._serve(view=field_fixture(now=time.time()), site_pattern=r"ntap-site([a-z])")
        shots_dir = os.environ.get("SM_SHOTS2") or tmp
        os.makedirs(shots_dir, exist_ok=True)
        cdp = rf.CdpClient(browser, width=1280, height=800)
        self.addCleanup(cdp.close)
        cdp.call("Runtime.enable")
        shots = []
        for scheme in ("light", "dark"):
            cdp.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])
            for w in (1280, 800):
                cdp.set_viewport(w, 800)
                cdp.go(base + "/portal/ops/snapmirror")
                self.assertTrue(cdp.wait_js("document.querySelectorAll('#sm-t tbody[data-edge]').length === %d" % FIELD_ROWS, timeout=20), "%s %d" % (scheme, w))
                out = json.loads(cdp.js(self.CHECK_JS))
                self.assertEqual(out["bad"], [], "%s %d: %s" % (scheme, w, out["bad"][:12]))
                self.assertEqual((out["lines"], out["nodesN"]), (12, 10 + 7), "%s %d" % (scheme, w))     # 12 lines; 17 nodes: sources (A x7 + B x3) + destinations (B x3 + C x2 + A x2)
                self.assertLessEqual(out["pageScroll"], w + 1)
                self.assertGreaterEqual(out["mapText"], 9.4)
                self.assertEqual(out["hiddenLabels"], 0, "%s %d: every badge found room" % (scheme, w))
                self.assertGreater(out["mapH"], 400)                                                  # the card grew with the count
                png = os.path.join(shots_dir, "map2-%s-%d.png" % (scheme, w))
                cdp.screenshot(png)
                shots.append(png)
                if scheme == "light" and w == 1280:
                    # pin: the card sticks while the table scrolls, remembered; unpin frees it
                    self.assertEqual(cdp.js("document.querySelector('#sm-mapcard .ok-pin').getAttribute('aria-pressed')"), "false")
                    cdp.js("document.querySelector('#sm-mapcard .ok-pin').click()")
                    self.assertEqual(cdp.js("document.querySelector('#sm-mapcard .ok-pin').getAttribute('aria-pressed')"), "true")
                    self.assertIn("Pinned", cdp.js("document.querySelector('#sm-mapcard .ok-pin').textContent"))
                    cdp.js("window.scrollTo(0, 2000)")
                    top = cdp.js("document.getElementById('sm-mapcard').getBoundingClientRect().top")
                    self.assertTrue(0 <= top <= 60, "pinned card top %s" % top)
                    self.assertLessEqual(cdp.js("document.getElementById('sm-mapcard').getBoundingClientRect().height"), 800 * 0.45 + 2)
                    self.assertLessEqual(cdp.js("document.documentElement.scrollWidth"), w + 1)
                    cdp.screenshot(os.path.join(shots_dir, "map2-pinned-scrolled.png"))
                    cdp.go(base + "/portal/ops/snapmirror")
                    self.assertTrue(cdp.wait_js("document.querySelectorAll('#sm-t tbody[data-edge]').length === %d" % FIELD_ROWS, timeout=20))
                    self.assertEqual(cdp.js("document.querySelector('#sm-mapcard .ok-pin').getAttribute('aria-pressed')"), "true")     # remembered
                    cdp.js("document.querySelector('#sm-mapcard .ok-pin').click()")
                    cdp.js("window.scrollTo(0, 2000)")
                    self.assertLess(cdp.js("document.getElementById('sm-mapcard').getBoundingClientRect().top"), 0)
                    cdp.js("window.scrollTo(0, 0)")
        errs = [e for e in cdp.console_errors if "favicon" not in str(e).lower() and not str(e).startswith("eval-exc")]
        self.assertEqual(errs, [], errs)
        if shutil.which("magick"):
            import subprocess
            subprocess.run(["magick", "montage"] + shots + ["-tile", "2x2", "-geometry", "640x400+6+6", "-background", "#888", "-quality", "80", os.path.join(shots_dir, "montage.jpg")], check=False, timeout=120)

    FOCUS_JS = r"""(function () {
      var svg = document.getElementById('sm-map'), n = svg.querySelector('.ok-node.sel'), pick = n ? n.getAttribute('data-node') : null;
      var lines = Array.prototype.map.call(svg.querySelectorAll('.ok-lgrp'), function (g) {
        var lbl = g.getAttribute('aria-label') || ''; return {fade: g.classList.contains('fade'), op: +getComputedStyle(g).opacity, mine: lbl.indexOf(pick + ' to ') === 0 || lbl.indexOf(' to ' + pick + ':') > 0}; });
      var nodes = Array.prototype.map.call(svg.querySelectorAll('.ok-node'), function (g) { return {name: g.getAttribute('data-node'), fade: g.classList.contains('fade')}; });
      return JSON.stringify({pick: pick, focus: svg.classList.contains('focus'), lines: lines, nodes: nodes}); })()"""

    def test_picked_node_focuses_its_transfers(self):
        """1.159.2: a click on a node fades every node and line it has no transfer with; its own lines and partners stay
        bright; a second click shows all again. Field-shaped map, 1280 and 800, light and dark."""
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        base, tmp = self._serve(view=field_fixture(now=time.time()), site_pattern=r"ntap-site([a-z])")
        shots_dir = os.environ.get("SM_SHOTS3") or tmp
        os.makedirs(shots_dir, exist_ok=True)
        cdp = rf.CdpClient(browser, width=1280, height=800)
        self.addCleanup(cdp.close)
        cdp.call("Runtime.enable")
        for scheme in ("light", "dark"):
            cdp.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])
            for w in (1280, 800):
                cdp.set_viewport(w, 800)
                cdp.go(base + "/portal/ops/snapmirror")
                self.assertTrue(cdp.wait_js("document.querySelectorAll('#sm-t tbody[data-edge]').length === %d" % FIELD_ROWS, timeout=20))
                self.assertEqual(cdp.js("document.querySelectorAll('#sm-map .fade').length"), 0)          # nothing picked: nothing faded
                # 1.159.4: the count pills are in the legend under the map, one row per line, none on the lines
                leg = json.loads(cdp.js("JSON.stringify({rows: document.querySelectorAll('#sm-leg .ok-leg-row').length, lines: document.querySelectorAll('#sm-map .ok-lgrp').length, onLine: document.querySelectorAll('#sm-map .ok-lbl').length, pills: [].map.call(document.querySelectorAll('#sm-leg .ok-leg-row .ok-pill'), function (p) { return p.textContent; }), wide: document.documentElement.scrollWidth > window.innerWidth})"))
                self.assertEqual((leg["rows"], leg["onLine"], leg["wide"]), (leg["lines"], 0, False), leg)
                self.assertTrue(any("failed" in t for t in leg["pills"]) and all(" · " in t for t in leg["pills"]), leg["pills"])
                cdp.js("document.querySelector('#sm-leg .ok-leg-row').dispatchEvent(new MouseEvent('mouseenter'))")
                hl = json.loads(cdp.js("JSON.stringify({row: document.querySelector('#sm-leg .ok-leg-row').getAttribute('data-edge'), line: (document.querySelector('#sm-map .ok-lgrp.hl') || {getAttribute: function () { return null; }}).getAttribute('data-edge'), pop: !document.getElementById('sm-pop').hidden})"))
                self.assertEqual((hl["line"], hl["pop"]), (hl["row"], False), hl)        # hover: the line lit, no list
                rows2 = cdp.js("JSON.stringify([].map.call(document.querySelectorAll('#sm-leg .ok-leg-row'), function (r) { return r.getAttribute('data-edge'); }))")
                rows2 = json.loads(rows2)
                cdp.js("document.querySelector('#sm-leg .ok-leg-row').dispatchEvent(new MouseEvent('click', {bubbles: true}))")
                cdp.js("document.querySelectorAll('#sm-leg .ok-leg-row')[1].dispatchEvent(new MouseEvent('mouseenter'))")   # pinned: another row's hover changes nothing
                pin = json.loads(cdp.js("JSON.stringify({pop: !document.getElementById('sm-pop').hidden, line: document.querySelector('#sm-map .ok-lgrp.hl').getAttribute('data-edge'), ft: document.querySelector('#sm-pop .ft').textContent})"))
                self.assertEqual((pin["pop"], pin["line"]), (True, rows2[0]), pin)
                self.assertIn("Pinned", pin["ft"])
                cdp.js("document.querySelector('#sm-pop .x').dispatchEvent(new MouseEvent('click', {bubbles: true}))")
                self.assertTrue(cdp.js("document.getElementById('sm-pop').hidden"))
                cdp.js("document.querySelector('#sm-map .ok-node[data-node]:not([data-node=\"?\"])').dispatchEvent(new MouseEvent('click', {bubbles: true}))")
                self.assertTrue(cdp.wait_js("!!document.querySelector('#sm-map .ok-node.sel')", timeout=10))
                cdp.js("new Promise(function (r) { setTimeout(r, 400); })")
                time.sleep(0.5)
                f = json.loads(cdp.js(self.FOCUS_JS))
                self.assertTrue(f["focus"], f["pick"])
                mine = [l for l in f["lines"] if l["mine"]]
                other = [l for l in f["lines"] if not l["mine"]]
                self.assertTrue(mine and other, "the picked node has lines and others exist")
                self.assertTrue(all(not l["fade"] and l["op"] > 0.9 for l in mine), mine)
                self.assertTrue(all(l["fade"] and l["op"] < 0.3 for l in other), other)
                self.assertFalse(any(n["fade"] for n in f["nodes"] if n["name"] == f["pick"]))
                self.assertTrue(any(n["fade"] for n in f["nodes"]))
                cdp.screenshot(os.path.join(shots_dir, "focus-%s-%d.png" % (scheme, w)))
                cdp.js("document.querySelector('#sm-map .ok-node.sel').dispatchEvent(new MouseEvent('click', {bubbles: true}))")
                self.assertTrue(cdp.wait_js("!document.querySelector('#sm-map .ok-node.sel')", timeout=10))
                self.assertEqual(cdp.js("document.querySelectorAll('#sm-map .fade').length"), 0)          # second click: all back
                self.assertFalse(cdp.js("document.getElementById('sm-map').classList.contains('focus')"))
        errs = [e for e in cdp.console_errors if "favicon" not in str(e).lower() and not str(e).startswith("eval-exc")]
        self.assertEqual(errs, [], errs)

    def test_picked_site_keeps_its_transfers_bright(self):
        """1.159.2 gate: a site picked in the filter focuses the site's clusters - every transfer the table lists
        stays bright on the map (a site's name was taken for a cluster's, so all faded)."""
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        base, tmp = self._serve(view=field_fixture(now=time.time()), site_pattern=r"ntap-site([a-z])")
        cdp = rf.CdpClient(browser, width=1280, height=800)
        self.addCleanup(cdp.close)
        cdp.call("Runtime.enable")
        cdp.go(base + "/portal/ops/snapmirror")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('#sm-t tbody[data-edge]').length === %d" % FIELD_ROWS, timeout=20))
        site = cdp.js("(function (s) { var o = [].slice.call(s.options).filter(function (x) { return x.value !== 'all'; })[0];"
                      " s.value = o.value; s.dispatchEvent(new Event('change', {bubbles: true})); return o.value; })(document.getElementById('sm-sys'))")
        self.assertTrue(site)
        time.sleep(1)
        r = json.loads(cdp.js("JSON.stringify((function () { var ids = [].slice.call(document.querySelectorAll('#sm-t tbody[data-edge]'))"
                              ".map(function (t) { return t.getAttribute('data-edge'); }); var lines = [].slice.call(document.querySelectorAll('#sm-map .ok-lgrp'));"
                              " return {rows: ids.length, lines: lines.length, shown: lines.filter(function (l) { return !l.classList.contains('fade'); }).length,"
                              " bad: lines.filter(function (l) { return l.classList.contains('fade') && ids.indexOf(l.getAttribute('data-edge')) >= 0; }).length}; })())"))
        self.assertGreater(r["rows"], 0, r)
        self.assertGreater(r["shown"], 0, r)
        self.assertEqual(r["bad"], 0, r)

    def test_history_navigation_and_refresh(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR"))
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "history.sqlite")
        today = datetime.datetime.now(datetime.timezone.utc).date()
        previous = today - datetime.timedelta(days=2)
        site_pattern = r"ntap-(site[a-z])"
        saved = SM.build_doc(view=field_fixture(), opts={"site_pattern": site_pattern}, now=NOW)
        clusters = [{"name": r["cluster"], "error": r["why"]} for r in saved["reads"]]
        rows = [dict(r, dc=r["reported_by"][0]) for r in saved["rows"]]
        conn = sqlite3.connect(path)
        with conn:
            conn.execute("CREATE TABLE ontap_live_run (run_id INTEGER PRIMARY KEY, read_at TEXT, clusters TEXT, not_read TEXT, opts TEXT)")
            conn.execute("CREATE TABLE ontap_live_part (run_id INTEGER, part TEXT, body TEXT)")
            for rid, day, hour in ((1, previous, 4), (2, today, 0), (3, today, 1)):
                subset = rows if rid == 2 else rows[:rid]
                part = {"rows": subset, "errors": [], "counts": {"all": len(subset), "broken": 1}}
                if rid == 2:
                    part["errors"].append("SITEA: source-only relationships may be missing")
                conn.execute("INSERT INTO ontap_live_run VALUES (?, ?, ?, '[]', '{}')",
                             (rid, "%s %02d:00:00" % (day, hour), json.dumps(clusters)))
                conn.execute("INSERT INTO ontap_live_part VALUES (?, 'snapmirror', ?)", (rid, json.dumps(part)))
        conn.close()
        db = sp.netapp_live.Database(lambda: sqlite3.connect(path), mark="?")
        base, tmpdir = self._serve(db=db, site_pattern=site_pattern, timers=True)
        page = base + "/portal/ops/snapmirror"
        shots = os.environ.get("SM_HISTORY_SHOTS") or tmpdir
        os.makedirs(shots, exist_ok=True)
        cdp = rf.CdpClient(browser)
        self.addCleanup(cdp.close)
        # Drive one-second intervals explicitly, so the test covers a full refresh period in each mode.
        cdp.call("Page.addScriptToEvaluateOnNewDocument", source="""
            const intervals = new Map(), original = window.setInterval, clear = window.clearInterval;
            let seq = -1;
            window.setInterval = (fn, delay, ...args) => {
              if (delay !== 1000) return original(fn, delay, ...args);
              intervals.set(--seq, () => fn(...args)); return seq;
            };
            window.clearInterval = id => { if (!intervals.delete(id)) clear(id); };
            window.advanceRefresh = () => { for (let i=0; i<46; i++) intervals.forEach(fn => fn()); };
            const fetchPage = window.fetch;
            window.liveRequests = 0;
            window.fetch = (...args) => {
              const path = new URL(args[0], location.href).pathname;
              if (path.endsWith('/days') && location.search.includes('indexfail')) return Promise.reject(Error("index unavailable"));
              if (path.endsWith('/api/ops/snapmirror')) {
                window.liveRequests++;
                if (window.failLive) return Promise.reject(Error("refresh failed"));
              }
              if (path.endsWith('/snapmirror/run') || path.endsWith('/api/ops/snapmirror')) {
                return fetchPage(...args).then(async response => {
                  const doc = await response.json();
                  doc.zone = new URL(location).searchParams.get("zone") || "UTC";
                  return new Response(JSON.stringify(doc), {status: response.status});
                });
              }
              return fetchPage(...args);
            };
        """)

        def selected(rid):
            expr = ("window.__smState?.doc?.run_id == %d && new URL(location).searchParams.get('at') === '%d' "
                    "&& document.querySelector('#sm-run-time').value === '%d'" % (rid, rid, rid))
            self.assertTrue(cdp.wait_js(expr), rid)

        def click(selector):
            self.assertTrue(cdp.wait_js("document.querySelector(%s)?.matches(':not(:disabled)')" % json.dumps(selector)), selector)
            cdp.js("document.querySelector(%s).click()" % json.dumps(selector))

        for scheme in ("light", "dark"):
            cdp.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])
            for w in (1280, 800):
                with self.subTest(scheme=scheme, width=w):
                    cdp.set_viewport(w, 800)
                    cdp.go(page + "?at=2&zone=" + ("Z" if w == 800 else "UTC"))
                    selected(2)
                    self.assertIn("HISTORY", cdp.js("document.querySelector('#sm-live').textContent"))
                    banner = cdp.js("document.querySelector('#sm-history-banner').innerText")
                    self.assertIn("source-only relationships may be missing", banner)
                    self.assertIn("run 1 of 2", banner)
                    self.assertIn("auto-refresh paused", banner)
                    out = json.loads(cdp.js(self.CHECK_JS))
                    self.assertEqual(out["bad"], [])
                    self.assertLessEqual(out["pageScroll"], w)
                    self.assertEqual((out["rows"], out["tiles"], out["lines"]), (FIELD_ROWS, 6, 12))
                    self.assertEqual(cdp.js("document.querySelectorAll('#sm-days button').length"), 14)
                    self.assertTrue(cdp.js("Array.from(document.querySelectorAll('#sm-days button')).every(b => b.title)"))
                    cdp.screenshot(os.path.join(shots, "history-%s-%d.png" % (scheme, w)))
                    self.assertEqual(cdp.js("var before = liveRequests; advanceRefresh(); liveRequests - before"), 0)
                    click("#sm-next-run")
                    selected(3)
                    click("#sm-prev-run")
                    selected(2)
                    click('#sm-days button[data-day="%s"]' % previous)
                    selected(1)
                    self.assertEqual(cdp.js("document.querySelectorAll('#sm-t tbody[data-edge]').length"), 1)
                    self.assertTrue(cdp.js("document.querySelector('#sm-prev-run').disabled"))
                    click("#sm-now" if w == 1280 else "#sm-back")
                    self.assertTrue(cdp.wait_js("window.__smState?.doc?.source === 'live' && !new URL(location).searchParams.has('at')"))
                    self.assertTrue(cdp.wait_js("!document.querySelector('#sm-prev-run').disabled"))
                    self.assertTrue(cdp.js("before = liveRequests; advanceRefresh(); liveRequests > before"))
        self.assertTrue(cdp.wait_js("!document.querySelector('#sm-prev-run').disabled"))
        cdp.js("window.failLive = true; advanceRefresh()")
        self.assertTrue(cdp.wait_js("document.querySelector('#sm-live.stale')?.textContent.includes('STALE')"))
        cdp.js("Date.now = () => Math.max(...window.__smState.doc.reads.filter(r => r.state === 'ok').map(r => Date.parse(r.at))) + 3600000; advanceRefresh()")
        self.assertTrue(cdp.wait_js("document.querySelector('#sm-live').textContent.includes('1h 00m ago')"))
        cdp.go(page + "?at=2&indexfail")
        self.assertTrue(cdp.wait_js("window.__smState?.doc?.run_id === 2 && document.querySelector('#sm-history-banner').innerText.includes('index unavailable')"))
        cdp.go(page + "?at=missing")
        self.assertTrue(cdp.wait_js("document.querySelector('#sm-history-banner')?.innerText.includes('SA-PORTAL-50')"))
        click("#sm-back")
        self.assertTrue(cdp.wait_js("window.__smState?.doc?.source === 'live'"))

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
                self.assertTrue(cdp.wait_js("document.querySelectorAll('#sm-t tbody[data-edge]').length === %d" % N_ROWS + "", timeout=20), "%s %d: rows" % (scheme, w))
                from test_portal_145 import open_share
                open_share(self, cdp, ".sm-hd .share-teams", "SnapMirror relationships")
                row = "#sm-t tbody[data-id]"
                endpoints = cdp.js("[...document.querySelector(%s).querySelectorAll('.ok-c-src .ok-name, .ok-c-dst .ok-name')].map(e=>e.title)" % json.dumps(row))
                open_share(self, cdp, row + " .share-teams", " → ".join(endpoints))
                raw = cdp.js(self.CHECK_JS)
                self.assertIsNotNone(raw, cdp.console_errors[-3:])
                out = json.loads(raw)
                self.assertEqual(out["bad"], [], "%s %d: %s" % (scheme, w, out["bad"][:12]))
                self.assertEqual((out["rows"], out["tiles"], out["actions"]), (N_ROWS, 6, 0), "%s %d" % (scheme, w))
                self.assertEqual(out["lines"], 5, "%s %d: map lines" % (scheme, w))          # a01>b01, a01>c01, a01>x99, a02>b01, b01>a01
                self.assertGreaterEqual(out["flows"], 1)                                   # the transferring line has moving dashes
                self.assertGreaterEqual(out["mapText"], 9.4, "%s %d: map text too small" % (scheme, w))
                self.assertLessEqual(out["pageScroll"], w + 1, "%s %d: side scroll" % (scheme, w))
                self.assertTrue(out["live"].startswith("LIVE"), out["live"])
                self.assertIn("next 45 s", out["live"])
                self.assertTrue(cdp.wait_js("document.querySelector('#sm-days')?.innerText.includes('History: no saved runs yet')"))
                self.assertTrue(cdp.js("Array.from(document.querySelectorAll('.sm-timebar button, .sm-timebar input, .sm-timebar select')).every(e => e.disabled && e.title)"))
                low = out["text"].lower()
                for want in ("source only", "relationships", "replicated capacity", "total bytes transferred", "svm-dr", "consistency group", "transferring now", "lagging", "warn",
                             "cluster-c01 not read", "reported by both", "portal_wall_snapmirror_lag"):
                    self.assertIn(want, low, "%s %d" % (scheme, w))
                reads_txt = cdp.js("document.getElementById('sm-reads').querySelector('ul').textContent")
                self.assertIn("source side not read on cluster-a02", reads_txt)
                self.assertIn("cluster cluster-c01 not read", reads_txt)
                self.assertIn("last live read", reads_txt)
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
                    # cluster-a02 filtered: two of its three rows have no size - the capacity says ">=" and the count, never 0 B
                    cdp.js("var s=document.getElementById('sm-sys'); s.value='cluster-a02'; s.dispatchEvent(new Event('change'))")
                    cap_txt = cdp.js("document.querySelector('.ok-tile[data-f=\"cap\"]').innerText")
                    self.assertIn("\u2265 1.0 TB", cap_txt)
                    self.assertIn("2 without size", cap_txt)
                    self.assertNotIn("0 B", cap_txt)
                    # the collapsible map: fold, summary, remembered, unfold
                    self.assertEqual(cdp.js("document.querySelector('#sm-mapcard .ok-collapse').getAttribute('aria-expanded')"), "true")
                    cdp.js("document.querySelector('#sm-mapcard .ok-collapse').click()")
                    self.assertEqual(cdp.js("document.querySelector('#sm-mapcard .ok-collapse').getAttribute('aria-expanded')"), "false")
                    self.assertTrue(cdp.js("document.getElementById('sm-map').closest('[hidden]') !== null"))
                    self.assertIn("5 clusters", cdp.js("document.querySelector('#sm-mapcard .ok-collapse-sum').textContent"))
                    self.assertIn("2 failed", cdp.js("document.querySelector('#sm-mapcard .ok-collapse-sum').textContent"))
                    self.assertIn("Show map", cdp.js("document.querySelector('#sm-mapcard .ok-collapse').textContent"))
                    self.assertLessEqual(cdp.js("document.documentElement.scrollWidth"), w + 1)
                    self.assertLessEqual(cdp.js("document.getElementById('sm-mapcard').scrollWidth"), cdp.js("document.getElementById('sm-mapcard').clientWidth") + 1)
                    cdp.go(base + "/portal/ops/snapmirror")
                    self.assertTrue(cdp.wait_js("document.querySelectorAll('#sm-t tbody[data-edge]').length === %d" % N_ROWS, timeout=20))
                    self.assertEqual(cdp.js("document.querySelector('#sm-mapcard .ok-collapse').getAttribute('aria-expanded')"), "false")   # remembered
                    cdp.js("document.querySelector('#sm-mapcard .ok-collapse').click()")
                    self.assertEqual(cdp.js("document.querySelector('#sm-mapcard .ok-collapse').getAttribute('aria-expanded')"), "true")
                    self.assertEqual(cdp.js("document.querySelectorAll('#sm-map .ok-lgrp').length"), 5)
                    cdp.js("var s=document.getElementById('sm-sys'); s.value='all'; s.dispatchEvent(new Event('change'))")
                    # the type filter and the tiles
                    cdp.js("var s=document.getElementById('sm-kind'); s.value='Vault'; s.dispatchEvent(new Event('change'))")
                    self.assertEqual(cdp.js("document.querySelectorAll('#sm-t tbody[data-edge]').length"), 1)
                    cdp.js("var s=document.getElementById('sm-kind'); s.value='all'; s.dispatchEvent(new Event('change'))")
                    cdp.js("document.querySelector('.ok-tile[data-f=\"crit\"]').click()")
                    self.assertEqual(cdp.js("document.querySelectorAll('#sm-t tbody[data-edge]').length"), 2)
                    cdp.js("document.querySelector('.ok-tile[data-f=\"all\"]').click()")
                    self.assertEqual(cdp.js("document.querySelectorAll('#sm-t tbody[data-edge]').length"), N_ROWS)
                    # the search
                    cdp.js("var i=document.getElementById('sm-q'); i.value='vol_far'; i.dispatchEvent(new Event('input'))")
                    self.assertEqual(cdp.js("document.querySelectorAll('#sm-t tbody[data-edge]').length"), 1)
                    cdp.js("var i=document.getElementById('sm-q'); i.value=''; i.dispatchEvent(new Event('input'))")
                    # A running transfer sorts newest and shows its progress only under Status.
                    cdp.js("document.querySelector('#sm-t th[data-k=last]').click(); document.querySelector('#sm-t th[data-k=last]').click()")
                    cell = "#sm-t tbody[data-edge] td.ok-c-last"
                    self.assertEqual(cdp.js("document.querySelector('%s .ok-name').textContent" % cell), "running now")
                    self.assertEqual(cdp.js("document.querySelector('%s .ok-sub').textContent" % cell), "last done ~1h 12m ago")
                    self.assertIn("from lag", cdp.js("document.querySelector('%s .ok-sub').title" % cell))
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



class LaggingTransfer(unittest.TestCase):
    def test_running_progress_is_not_a_completed_transfer_size(self):
        doc = SM.build_doc(view=live_fixture(), opts=OPTS, now=NOW)
        row = next(r for r in doc["rows"] if r["src_vol"] == "vol_ds02")
        # Older archives can carry the progress in both size fields.
        run = {"read_at": iso(NOW), "run_id": 1, "opts": {}, "not_read": [], "clusters": [],
               "part": {"rows": [dict(row, dc="cluster-b01", last_size=row["prog"])]}}
        saved = SM.build_saved_doc(run)
        self.assertTrue(row["transferring"])
        self.assertEqual((row["last"], row["last_size"], row["prog"], row["lag"]), ("", None, 4 * 10 ** 9, 72 * 60))
        # a saved row keeps the size it was saved with: a CLI row's real last size can equal the progress (gate 1.160.1)
        r = saved["rows"][0]
        self.assertTrue(r["transferring"])
        self.assertEqual((r["last"], r["last_size"]), ("", 4 * 10 ** 9))

    def test_a_lagging_row_that_transfers_shows_its_transfer(self):
        v = live_fixture()
        d0 = SM.build_doc(view=v, opts=OPTS, now=NOW)
        row = [r for r in d0["rows"] if r["dst_vol"] == "vol_sql01_dr"][0]
        self.assertEqual((row["word"], row["transferring"]), ("Lagging", False))
        for r in _fixture_rows(v):
            if r["dst"] == "svm02_dr:vol_sql01_dr":
                r["status"], r["prog"] = "transferring", 10 ** 9
        d = SM.build_doc(view=v, opts=OPTS, now=NOW)
        row = [r for r in d["rows"] if r["dst_vol"] == "vol_sql01_dr"][0]
        self.assertEqual((row["word"], row["transferring"]), ("Lagging", True))       # still amber, and its bar shows
        self.assertGreaterEqual(d["counts"]["transferring"], 2)


def _fixture_rows(v):
    """the SnapMirror relationship dicts inside a live fixture, wherever the view keeps them"""
    out, stack = [], [v]
    while stack:
        x = stack.pop()
        if isinstance(x, dict):
            if "dst" in x and "status" in x and "lag_s" in x:
                out.append(x)
            stack.extend(x.values())
        elif isinstance(x, list):
            stack.extend(x)
    return out

if __name__ == "__main__":
    unittest.main()
