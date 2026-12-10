#!/usr/bin/env python3
"""Snapshot job checks against a mocked ONTAP REST endpoint."""
import datetime
import importlib.util
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
UTILS = ROOT / "plugins/module_utils"


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, file)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


import ansible.module_utils  # noqa: E402

for utility in ("site_ontap", "site_ontap_snapshots"):
    load("ansible.module_utils." + utility, UTILS / (utility + ".py"))
job = load("snapshot_action", ROOT / "roles/ontap_report/library/site_ontap_snapshot_action.py")
NOW = datetime.datetime(2026, 12, 10, tzinfo=datetime.timezone.utc)
VOL = "12345678-1000-1000-1000-000000000001"
IDENT = "12345678-1000-1000-1000-000000000002"
PICK = dict(cluster="cluster1", volume_uuid=VOL, uuid=IDENT, name="daily.1")


class ONTAP:
    def __init__(self):
        self.calls = []
        self.pending = False
        self.space = 100
        self.waited = []
        self.reason = ""
        self.docs = {IDENT: dict(uuid=IDENT, name="daily.1", owners=[], create_time="2026-09-10T01:00:00Z")}
        self.reclaim = {"reclaimable_space": 17}

    def call(self, method, path, query=None):
        self.calls.append((method, path, query))
        if path.endswith("/snapshots"):
            return self.reclaim
        if "/snapshots/" not in path:
            return {"space": {"available": self.space}}
        ident = path.rsplit("/", 1)[-1]
        if ident not in self.docs:
            raise job.Failed("Snapshot not found", 404)
        if method == "DELETE":
            self.pending = True
            return {"job": {"uuid": "job1"}}
        return self.docs[ident]

    def wait(self, answer, seconds):
        self.waited.append(answer["job"]["uuid"])
        if not self.reason:
            self.space += 30
        return self.reason


class Snapshots(unittest.TestCase):
    def setUp(self):
        self.api = ONTAP()

    def run_job(self, picks=None, floor=30, check=False, action="delete"):
        return job.run(action, picks or [PICK], {"cluster1": self.api}, floor, check, NOW)

    def test_floor(self):
        for floor, days, expected in ((10, 29, "skipped"), (10, 30, "planned"), (45, 44, "skipped"), (45, 45, "planned")):
            with self.subTest(floor=floor, days=days):
                self.api.docs[IDENT]["create_time"] = (NOW - datetime.timedelta(days=days)).isoformat()
                self.assertEqual(self.run_job(floor=floor, check=True)["rows"][0]["status"], expected)
                self.assertFalse(self.api.pending)

    def test_exact_utc_boundary(self):
        self.api.docs[IDENT]["create_time"] = "2026-11-10T05:30:01+05:30"
        self.assertEqual(self.run_job()["rows"][0]["status"], "skipped")
        self.assertFalse(self.api.pending)

    def test_protection(self):
        for data in ({"errors": [{"message": "protection read incomplete"}]}, {"owners": ["vault"]}, {"owners": ["clone"]}, {"name": "snapmirror.x"}, {"name": "vserverdr.x"},
                     {"snaplock": {"snaplock_expiry_time": "2027-01-01T10:00:00Z"}},
                     {"expiry_time": "2027-01-01T10:00:00Z"}, {"snaplock": {"expiry_time": "indefinite"}},
                     {"create_time": "unknown"}, {"create_time": "2026-12-01T01:00:00Z"}, {"owners": None}):
            with self.subTest(data=data):
                self.api = ONTAP()
                self.api.docs[IDENT].update(data)
                result = self.run_job([dict(PICK, name=self.api.docs[IDENT]["name"])])
                self.assertEqual(result["rows"][0]["status"], "skipped")
                self.assertTrue(result["rows"][0]["reason"])
                self.assertFalse(self.api.pending)

    def test_renamed_missing(self):
        for pick in (dict(PICK, name="renamed"), dict(PICK, uuid=VOL)):
            row = self.run_job([pick])["rows"][0]
            self.assertEqual(row["status"], "skipped")
            self.assertTrue(row["reason"])
            self.assertFalse(self.api.pending)

    def test_delete_wait_and_measure(self):
        self.api.docs[IDENT]["snaplock"] = {"expiry_time": "2026-04-04T10:00:00Z"}
        result = self.run_job()
        self.assertEqual(result["rows"][0]["status"], "deleted")
        self.assertEqual(result["freed_bytes"], 30)
        self.assertEqual(result["counts"], dict(deleted=1, skipped=0, failed=0, planned=0))
        self.assertEqual(self.api.waited, ["job1"])

    def test_async_failure(self):
        self.api.reason = "ONTAP rejected the deletion"
        result = self.run_job()
        self.assertEqual(result["rows"][0]["status"], "failed")
        self.assertEqual(result["freed_bytes"], 0)

    def test_selection(self):
        for entry in [json.dumps(PICK), PICK]:
            self.assertEqual(job.selection([entry], ["cluster1"], 1), [PICK])
        for raw, limit in [([PICK] * 51, 51), ([PICK, PICK], 50), ([dict(PICK, cluster="cluster2")], 50),
                           ([dict(PICK, uuid="../x")], 50), ([], 50), ([PICK], 0)]:
            with self.assertRaises(ValueError):
                job.selection(raw, ["cluster1"], limit)

    def test_stale_estimate(self):
        for pick in (dict(PICK, name="renamed"), dict(PICK, uuid=VOL)):
            result = self.run_job([pick], action="estimate")
            self.assertTrue(result["error"])
            self.assertIsNone(result["reclaimable_bytes"])
            self.assertFalse(any(path.endswith("/snapshots") for _, path, _ in self.api.calls))

    def test_ontap_name_filter(self):
        pick = dict(PICK, name="daily+01")
        rec = dict(self.api.docs[IDENT], name=pick["name"])
        self.api.docs[IDENT] = rec
        self.api.records = lambda path, fields, name: [rec]
        self.assertEqual(self.run_job([pick], action="estimate")["reclaimable_bytes"], 17)
        self.api.records = lambda path, fields, name: [rec, dict(rec, name="other", uuid=VOL)]
        result = self.run_job([pick], action="estimate")
        self.assertIsNone(result["reclaimable_bytes"])
        self.assertIn("exactly the selected snapshots", result["error"])

    def test_exact_per_volume(self):
        other = dict(PICK, uuid="12345678-1000-1000-1000-000000000003", name="daily.2")
        self.api.docs[other["uuid"]] = dict(self.api.docs[IDENT], uuid=other["uuid"], name=other["name"])
        result = self.run_job([PICK, other], action="estimate")
        self.assertEqual(result["reclaimable_bytes"], 17)
        self.assertTrue(all(method == "GET" for method, _, _ in self.api.calls))
        self.assertEqual(self.api.calls[-1][2], {"name": "daily.1|daily.2", "fields": "reclaimable_space"})
        self.api.reclaim = {}
        result = self.run_job(action="estimate")
        self.assertIn("exact total needs ONTAP 9.10.1", result["error"])
        self.assertIsNone(result["reclaimable_bytes"])


if __name__ == "__main__":
    unittest.main()
