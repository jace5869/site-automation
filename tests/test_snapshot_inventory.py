#!/usr/bin/env python3
"""Exercise the snapshots page, read-only database model, and the real portal launch entry point offline."""
from contextlib import closing
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import yaml
from test_snapmirror_page import make_portal, request, VIEWER_CN, sp, FILES
import snapshot_inventory as inv


class Snapshots(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg, self.portal, self.handler = make_portal(tmp.name)
        self.portal.refresh = Mock()
        self.portal.refresh_soon = Mock()
        self.portal.aap.call = Mock()
        raw = yaml.safe_load((Path(FILES) / "actions.yml").read_text())["actions"]
        self.name = "netapp_snapshot_delete"
        self.portal.actions, problems = sp.rules.check_actions({self.name: raw[self.name]})
        self.assertFalse(problems)
        self.portal.aap.ids[self.name] = (42, "")
        path = str(Path(tmp.name) / "snapshots.sqlite")
        with closing(sqlite3.connect(path)) as con, con:
            con.execute("CREATE TABLE ontap_live_run (run_id INTEGER, read_at TEXT)")
            con.execute("CREATE TABLE ontap_live_part (run_id INTEGER, part TEXT, body TEXT)")
            con.execute("CREATE TABLE ontap_live_snapshot (run_id INTEGER, " + ", ".join(inv.COLUMNS) + ")")
            con.execute("INSERT INTO ontap_live_run VALUES (1,'2025-03-03'),(2,'2025-03-04')")
            con.execute("INSERT INTO ontap_live_part VALUES (2,'snapshots',?)",
                        [json.dumps({"read_at": "2025-03-03T00:00:00Z", "reads": [{"cluster": "cluster1"}]})])
            for name, created, owners in [("older", "2024-12-01", "[]"), ("edge", "2025-02-01", "[]"),
                                          ("young", "2025-02-01 00:00:01", "[]"), ("owned", "2024-11-01", '["vault"]')]:
                con.execute("INSERT INTO ontap_live_snapshot VALUES (2," + ",".join("?" for _ in inv.COLUMNS) + ")",
                            ("cluster1", "vol-uuid", name, name, "svm1", "vol1", created, None, owners, "", ""))
        self.db = inv.Inventory(lambda: sqlite3.connect(path), "?")
        self.portal.snapshot_inventory = self.db.read
        self.doc = self.db.read()
        self.picks = {r["name"]: {k: r[k] for k in inv.PICK} for r in self.doc["rows"]}

    def test_age_order_floor_and_size(self):
        self.assertEqual([r["name"] for r in self.doc["rows"]], ["owned", "older", "edge", "young"])
        self.assertEqual([r["eligible"] for r in self.db.read(10)["rows"]], [False, True, True, False])
        self.assertEqual([r["eligible"] for r in self.db.read(45)["rows"]], [False, True, False, False])
        self.assertIsNone(self.doc["rows"][0]["size_bytes"])

    def test_crafted_picks_refused_before_any_aap_call(self):
        for pick in (self.picks["young"], self.picks["owned"], dict(self.picks["older"], uuid="missing"),
                     dict(self.picks["older"], name="renamed")):
            code, result = self.portal.launch(VIEWER_CN, "", self.name, {"netapp_snapshot_picks": [self.picks["edge"], pick]})
            self.assertEqual(code, 403)
            self.assertIn("SA-SNAP-02", result["error"])
        self.portal.refresh.assert_not_called()
        self.portal.aap.call.assert_not_called()

    def test_run_permission_and_survey_encoding(self):
        picks = {"netapp_snapshot_picks": [self.picks["edge"]]}
        with patch.object(sp, "template_allowed", return_value=False):
            self.assertEqual(self.portal.launch(VIEWER_CN, "", self.name, picks)[0], 403)
        self.portal.aap.call.side_effect = [(200, {"name": inv.ACTIONS[self.name][0], "playbook": "playbooks/ontap_snapshot_delete.yml"}),
                                            (201, {"job": 43})]
        code, result = self.portal.launch(VIEWER_CN, "", self.name, picks)
        self.assertEqual((code, result.get("job_id")), (201, 43), result)
        args = self.portal.aap.call.call_args.args
        self.assertEqual(args[:2], ("POST", "job_templates/42/launch/"))
        self.assertEqual(args[2], {"extra_vars": {"netapp_snapshot_picks": [json.dumps(self.picks["edge"], separators=(",", ":"), sort_keys=True)]}})

    def test_page_menu_static_and_deleted_result(self):
        self.portal.aap._paged = Mock(return_value=([{"id": 43, "artifacts": {"snapshot_result": {"action": "delete", "rows": [
            dict(self.picks["older"], status="deleted"), dict(self.picks["edge"], status="skipped")]}}}], ""))
        code, body = request(self.portal, self.handler, "GET", "/ops/snapshots")
        self.assertEqual(code, 200)
        for word in ('id="snapshots"', 'data-ops-view="snapshots" aria-current="page"', 'ops-kit.js', 'snapshots.css'):
            self.assertIn(word, body)
        self.assertNotIn("table-scroll", body)
        code, data = request(self.portal, self.handler, "GET", "/api/ops/snapshots")
        self.assertEqual(code, 200)
        doc = json.loads(data)
        self.assertIn(self.name, doc["allowed"])
        rows = {r["name"]: r for r in doc["rows"]}
        self.assertEqual((rows["older"]["deleted_job"], rows["older"]["eligible"]), (43, False))
        self.assertTrue(rows["edge"]["eligible"])
        self.cfg.operations = False
        self.assertEqual(request(self.portal, self.handler, "GET", "/api/ops/snapshots")[0], 404)

    def test_selection_bounds_and_no_policy_overrides(self):
        picks = [self.picks["older"]]
        for sent in ({"netapp_snapshot_picks": picks * 51}, {"netapp_snapshot_picks": picks * 2},
                     {"netapp_snapshot_picks": picks, "netapp_snapshot_min_age_days": 0}):
            with self.assertRaises(ValueError):
                inv.validate(self.doc, sent)


if __name__ == "__main__":
    unittest.main()
