#!/usr/bin/env python3
"""Snapshot GET projections, survey choices, per-cluster errors and database retention."""
import datetime
import json
from pathlib import Path
from unittest.mock import Mock
import unittest

import yaml
from test_netapp_live import Lite, ldb, lf
from test_ontap import FakeClient, oc
from ontap_snapshot_filters import ontap_snapshot_inventory


ROOT = Path(__file__).resolve().parents[1]
QUERY = yaml.safe_load((ROOT / "roles/ontap_report/vars/main.yml").read_text())["_ontap_snapshot_queries"][0]
VOLUME = {"name": "vol1", "uuid": "00000000-0000-0000-0000-000000000001"}


def snap(n, **overrides):
    record = dict(volume=VOLUME, svm={"name": "svm1"}, name="daily%d" % n,
                  uuid="00000000-0000-0000-0001-%012d" % n,
                  create_time="2020-06-02T03:04:05.123456+02:00", owners=[])
    return dict(record, **overrides)


def inventory(records, **kwargs):
    client = FakeClient(records, **kwargs)
    client.address = "cluster1"
    result = oc.collect(client, [QUERY])
    result2 = {"address": "cluster2", "error": "connection refused", "data": {}}
    clusters = [{"address": "cluster1", "name": "SITEA"}, {"address": "cluster2"}]
    return client, ontap_snapshot_inventory({"clusters": [result, result2]}, clusters, 10, 100)


class RefreshTest(unittest.TestCase):
    def test_paged_older_ontap_null_size_and_pick_list(self):
        client, inv = inventory([snap(1), snap(2, owners=["vault"]), snap(3, name="snapmirror.daily"),
                                 snap(4, snaplock={"expiry_time": "2200-01-02T00:00:00Z"}),
                                 snap(5, create_time=datetime.datetime.now(datetime.timezone.utc).isoformat())],
                                bad=["size"], ignore_ok=False)
        self.assertIn("/api/storage/volumes/*/snapshots?", client.urls[0])
        self.assertIn("max_records=1000", client.urls[0])
        self.assertTrue(any("start=4" in url for url in client.urls))
        self.assertEqual(len(inv["rows"]), 5)
        self.assertIsNone(inv["rows"][0]["size_bytes"])
        self.assertTrue(all(r["protected_reason"] for r in inv["rows"][1:4]))
        self.assertEqual(inv["choices"], [json.dumps({"cluster": "cluster1", "name": "daily1",
                         "uuid": snap(1)["uuid"], "volume_uuid": VOLUME["uuid"]}, sort_keys=True, separators=(",", ":"))])
        part = inv["part"]
        self.assertEqual([r["count"] for r in part["reads"]], [5, 0])
        self.assertEqual((part["min_age_days"], part["max_picks"]), (30, 50))
        self.assertIn("cluster2", part["errors"][0])
        self.assertEqual(part["reads"][0]["error"], "")

    def test_partial_cluster_answer_is_visible_with_its_read_rows(self):
        client = Mock(address="cluster1")
        client.get.return_value = (200, json.dumps({"records": [snap(1)], "errors": [{"message": "node unavailable"}]}))
        collection = oc.collect(client, [QUERY])
        report = ontap_snapshot_inventory({"clusters": [collection]}, [{"address": "cluster1"}])
        self.assertIn("node unavailable", report["part"]["reads"][0]["error"])
        self.assertEqual(len(report["rows"]), 1)

    def test_older_cluster_without_protection_fields_is_read_only(self):
        _, inv = inventory([snap(1)], bad=["size", "snaplock", "expiry_time"])
        self.assertEqual(len(inv["rows"]), 1)
        self.assertIn("not read", inv["rows"][0]["protected_reason"])
        self.assertEqual(inv["choices"], [])

    def test_choices_use_age_at_collection_with_configured_floor(self):
        collected = oc.collect(FakeClient([
            snap(1, create_time="2020-06-01T12:00:00Z"),
            snap(2, create_time="2020-06-01T12:00:00.001Z")
        ]), [QUERY])
        report = {"read_at": "2020-07-16T12:00:00Z", "clusters": [collected]}
        inv = ontap_snapshot_inventory(report, [{"address": collected["address"]}], 45, 50)
        self.assertEqual([json.loads(s)["name"] for s in inv["choices"]], ["daily1"])
        self.assertEqual(inv["part"]["min_age_days"], 45)

    def test_snapshot_rows_in_same_run_and_pruned_with_volume_rows(self):
        db = Lite()
        now = datetime.datetime(2026, 12, 10)
        _, inv = inventory([snap(1), snap(2, size=8192, owners=["clone"])])
        payload = lf.ontap_live_payload({"snapshots": inv})
        old, *_, parts = ldb.write(db, now - datetime.timedelta(days=3), 10, 1, payload)
        self.assertIn("snapshots", parts)
        new, *_ = ldb.write(db, now, 11, 1, payload)
        ldb.prune(db, now, new, 14, 48)
        rows = list(db.db.execute("SELECT run_id,cluster,volume,svm,size_bytes,created,owners FROM ontap_live_snapshot ORDER BY uuid"))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][:5], (new, "cluster1", "vol1", "svm1", None))
        self.assertTrue(rows[0][5].startswith("2020-06-02 01:04:05"))
        self.assertEqual((rows[1][4], json.loads(rows[1][6])), (8192, ["clone"]))
        self.assertNotEqual(new, old)
        saved, = db.db.execute("SELECT body FROM ontap_live_part WHERE run_id=? AND part='snapshots'", (new,)).fetchone()
        self.assertEqual(json.loads(saved), inv["part"])


if __name__ == "__main__":
    unittest.main()
