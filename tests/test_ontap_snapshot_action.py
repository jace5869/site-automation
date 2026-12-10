#!/usr/bin/env python3
"""Snapshot job checks against a mocked ONTAP REST endpoint."""
import datetime
from email.utils import format_datetime
import importlib.util
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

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
        self.date = format_datetime(NOW, usegmt=True)
        self.volume = {"type": "rw", "name": "vol", "uuid": VOL, "svm": {"name": "svm"}}
        self.version = {"generation": 9, "major": 15}
        self.reclaim = {"reclaimable_space": 17, "records": [{"uuid": IDENT}]}

    def records(self, path, fields):
        return []

    def call(self, method, path, query=None, with_date=False):
        self.calls.append((method, path, query))
        if path == "/api/cluster":
            return {"version": self.version}
        if path.endswith("/snapshots"):
            return self.reclaim
        if "/snapshots/" not in path:
            return dict(self.volume, space={"available": self.space})
        ident = path.rsplit("/", 1)[-1]
        if ident not in self.docs:
            raise job.Failed("Snapshot not found", 404)
        if method == "DELETE":
            self.pending = True
            return {"job": {"uuid": "job1"}}
        return (self.docs[ident], self.date) if with_date else self.docs[ident]

    def wait(self, answer, seconds):
        self.waited.append(answer["job"]["uuid"])
        if not self.reason:
            self.space += 30
        return self.reason


class Snapshots(unittest.TestCase):
    def setUp(self):
        self.api = ONTAP()

    def run_job(self, picks=None, floor=30, check=False, action="delete"):
        return job.run(action, picks or [PICK], {"cluster1": self.api}, floor, check)

    def test_cluster_names_are_trimmed_like_the_refresh(self):
        # gate 3: ontap_clusters [" cluster2"] - the refresh offers picks for "cluster2"; delete/estimate must accept them
        from unittest.mock import patch
        captured = {}
        class M(object):
            check_mode = True
            def __init__(self, **kw):
                self.params = dict(action="estimate", picks=[], clusters=[" cluster2 ", ""], min_age_days=30, max_picks=50,
                                   validate_certs=True, ca_path="", timeout=30, tls_legacy=False)
            def warn(self, msg): pass
            def fail_json(self, **kw): raise SystemExit(kw)
            def exit_json(self, **kw): raise SystemExit(kw)
        def selection(picks, clusters, cap):
            captured["clusters"] = clusters
            raise ValueError("stop")
        with patch.object(job, "AnsibleModule", M), patch.object(job, "selection", selection):
            with self.assertRaises(SystemExit):
                job.main()
        self.assertEqual(captured["clusters"], ["cluster2"])

    def test_missing_owners_field_means_no_owners_but_a_bad_value_never_deletes(self):
        # field 1.164.0: ONTAP leaves "owners" out when a snapshot has none
        self.api.docs[IDENT]["create_time"] = (NOW - datetime.timedelta(days=60)).isoformat()
        del self.api.docs[IDENT]["owners"]
        self.assertEqual(self.run_job(check=True)["rows"][0]["status"], "planned")
        for bad in ("busy", {"x": 1}, None):
            with self.subTest(bad=bad):
                self.api.docs[IDENT]["owners"] = bad
                self.assertEqual(self.run_job(check=True)["rows"][0]["status"], "skipped")
        self.api.docs[IDENT]["owners"] = ["snapmirror_dependent"]
        self.assertEqual(self.run_job(check=True)["rows"][0]["status"], "skipped")

    def test_floor(self):
        for floor, days, expected in ((10, 29, "skipped"), (10, 30, "skipped"), (10, 31, "planned"),
                                      (45, 45, "skipped"), (45, 46, "planned")):
            with self.subTest(floor=floor, days=days):
                self.api.docs[IDENT]["create_time"] = (NOW - datetime.timedelta(days=days)).isoformat()
                self.assertEqual(self.run_job(floor=floor, check=True)["rows"][0]["status"], expected)
                self.assertFalse(self.api.pending)

    def test_clock_and_hour_margin(self):
        for seconds, expected in ((3599, "skipped"), (3600, "planned")):
            self.api.docs[IDENT]["create_time"] = (NOW - datetime.timedelta(days=30, seconds=seconds)).isoformat()
            self.assertEqual(self.run_job(check=True)["rows"][0]["status"], expected)
        for missing in (None, "", "invalid", "Wed, 09 Dec 2026 23:00:00"):
            self.api.date = missing
            self.assertIn("clock", self.run_job()["rows"][0]["reason"])
            self.assertFalse(self.api.pending)

    def test_estimate_uses_cluster_time(self):
        self.assertEqual(self.run_job(action="estimate")["time"], NOW.isoformat())
        self.api.date = None
        result = self.run_job(action="estimate")
        self.assertIn("clock", result["error"])
        self.assertIsNone(result["time"])
        self.assertIsNone(result["reclaimable_bytes"])

    def test_oldest_first_and_live_recheck(self):
        older = dict(PICK, uuid=VOL, name="daily.0")
        self.api.docs[VOL] = dict(older, owners=[], create_time="2026-01-01T10:00:00Z")
        result = self.run_job([PICK, older])
        self.assertEqual([r["uuid"] for r in result["rows"]], [VOL, IDENT])
        calls = [(m, p.rsplit("/", 1)[-1]) for m, p, q in self.api.calls if "/snapshots/" in p]
        self.assertEqual(calls[-4:], [("GET", VOL), ("DELETE", VOL), ("GET", IDENT), ("DELETE", IDENT)])

    def test_global_order_interleaves_volumes_and_clusters(self):
        older = dict(PICK, uuid=VOL, name="daily.0")
        other = dict(PICK, cluster="cluster2", volume_uuid=IDENT)
        second = ONTAP()
        second.volume["uuid"] = IDENT
        second.docs[IDENT]["create_time"] = "2026-03-01T10:00:00Z"
        self.api.docs[VOL] = dict(older, owners=[], create_time="2026-01-01T10:00:00Z")
        calls = []
        self.api.calls = second.calls = calls
        result = job.run("delete", [PICK, older, other], {"cluster1": self.api, "cluster2": second}, 30)
        self.assertEqual([path for method, path, _ in calls if method == "DELETE"],
                         ["/api/storage/volumes/%s/snapshots/%s" % (p["volume_uuid"], p["uuid"])
                          for p in (older, other, PICK)])
        self.assertEqual([v["freed_bytes"] for v in result["volumes"]], [60, 30])

    def test_destination_volume(self):
        self.api.volume["type"] = "dp"
        row = self.run_job()["rows"][0]
        self.assertEqual(row["reason"], "vault/mirror destination")
        self.assertFalse(self.api.pending)

    def test_old_cluster_retention_fields(self):
        self.api.version["major"] = 14
        self.api.docs[IDENT]["snaplock_expiry_time"] = "2029-01-01T00:00:00Z"
        self.assertEqual(self.run_job()["rows"][0]["status"], "skipped")
        fields = next(q["fields"].split(",") for m, p, q in self.api.calls if p.endswith(IDENT))
        self.assertIn("snaplock_expiry_time", fields)
        self.assertNotIn("snaplock", fields)

    def test_cleartext_endpoint(self):
        address = "http://cluster1"
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            job.selection([dict(PICK, cluster=address)], [address], 1)

    def test_live_snapshot_get_returns_its_own_date(self):
        opener = Mock()
        response = opener.open.return_value
        response.read.return_value = b'{"name":"daily.1"}'
        response.getcode.return_value = 200
        client = job.Client("cluster1", "reader", "unused", None, 1, opener)
        for headers in ({"Date": self.api.date}, {}):
            response.headers = headers
            rec, date = client.call("GET", "/api/storage/volumes/" + VOL + "/snapshots/" + IDENT, with_date=True)
            self.assertEqual(date, headers.get("Date"))
            self.assertEqual(rec["name"], PICK["name"])

    def test_incomplete_policy_list_blocks_deletion(self):
        client = job.Client("cluster1", "reader", "unused", None, 1)
        client.call = Mock(return_value={"num_records": 1, "records": []})
        self.api.records = client.records
        row = self.run_job()["rows"][0]
        self.assertIn("incomplete", row["reason"])
        self.assertFalse(self.api.pending)

    def test_relationship_and_label_block_live_deletion(self):
        self.api.docs[IDENT]["snapmirror_label"] = "monthly"
        for resource, records in (("relationships", [{"destination": {"path": "svm:vol"}}]),
                                  ("policies", [{"type": "async", "retention": [{"label": "monthly", "count": 1}]}])):
            self.api.records = lambda path, fields: records if path.endswith(resource) else []
            row = self.run_job()["rows"][0]
            self.assertEqual(row["reason"], "vault/mirror destination")
            self.assertFalse(self.api.pending)

    def test_action_redirect_blocked(self):
        client = job.Client("cluster1", "reader", "unused", None, 1)
        redirect = next(h for h in client.opener.handlers if hasattr(h, "redirect_request"))
        with self.assertRaisesRegex(job.Failed, "redirect"):
            redirect.redirect_request(None, None, 302, "", {}, "https://cluster2/path")

    def test_estimate_response_must_identify_selection(self):
        for records in ([], [{"uuid": VOL}], None, [{"uuid": IDENT}, {"uuid": IDENT}]):
            self.api.reclaim["records"] = records
            result = self.run_job(action="estimate")
            self.assertIsNone(result["reclaimable_bytes"])
            self.assertIn("different snapshots", result["error"])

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
        self.api.reclaim["records"].append({"uuid": other["uuid"]})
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
