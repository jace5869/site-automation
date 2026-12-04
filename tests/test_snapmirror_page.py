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


if __name__ == "__main__":
    unittest.main()
