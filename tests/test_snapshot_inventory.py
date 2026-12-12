#!/usr/bin/env python3
"""Exercise the snapshots page, read-only database model, and the real portal launch entry point offline."""
from contextlib import closing
import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import yaml
from test_snapmirror_page import make_portal, request, VIEWER_CN, sp, FILES
from page_access_fixture import grant_pages
import test_portal_admin as fixture
import snapshot_inventory as inv


class Snapshots(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg, self.portal, self.handler = make_portal(tmp.name)
        grant_pages(self.cfg, ["snapshots"], [VIEWER_CN])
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
                        [json.dumps({"read_at": "2025-03-03T00:00:00Z", "reads": [{"address": "cluster1", "clock": "2025-03-03T00:00:00Z"}]})])
            for name, created, owners in [("older", "2024-12-01", "[]"), ("edge", "2025-01-31 23:00:00", "[]"),
                                          ("young", "2025-01-31 23:00:01", "[]"), ("owned", "2024-11-01", '["vault"]')]:
                con.execute("INSERT INTO ontap_live_snapshot VALUES (2," + ",".join("?" for _ in inv.COLUMNS) + ")",
                            ("cluster1", "vol-uuid", name, name, "svm1", "vol1", created, None, owners, "", "",
                             "cli" if name == "older" else "rest"))
        self.db = inv.Inventory(lambda: sqlite3.connect(path), "?")
        self.portal.snapshot_inventory = self.db.read
        self.doc = self.db.read()
        self.picks = {r["name"]: {k: r[k] for k in inv.PICK} for r in self.doc["rows"]}

    def test_age_order_floor_and_size(self):
        self.assertEqual([r["name"] for r in self.doc["rows"]], ["owned", "older", "edge", "young"])
        self.assertEqual([r["eligible"] for r in self.db.read(10)["rows"]], [False, True, True, False])
        self.assertEqual([r["eligible"] for r in self.db.read(45)["rows"]], [False, True, False, False])
        self.assertIsNone(self.doc["rows"][0]["size_bytes"])

    def test_size_source_and_pre_migration_inventory(self):
        rows = {r["name"]: r for r in self.doc["rows"]}
        self.assertEqual(rows["older"]["size_source"], "cli")
        self.assertEqual(rows["edge"]["size_source"], "rest")
        with closing(self.db.connect()) as conn, conn:
            conn.execute("ALTER TABLE ontap_live_snapshot DROP COLUMN size_source")
        legacy = self.db.read()["rows"]
        self.assertEqual(len(legacy), len(rows))
        self.assertTrue(all(r["size_source"] == "rest" for r in legacy))

    def test_only_ontap_clock_sets_portal_eligibility(self):
        record = ("cluster1", "v", "s", "snapshot", "svm", "vol", "2025-02-01T00:00:00Z", 1, "[]", "", "")
        for clock, eligible in [(None, False), ("2025-03-03T00:59:59Z", False), ("2025-03-03T01:00:00Z", True)]:
            doc = inv.build((1, "2025-06-01"), {"reads": [{"address": "cluster1", "clock": clock}]}, [record])
            self.assertEqual(doc["rows"][0]["eligible"], eligible, clock)

    def test_crafted_picks_refused_before_any_aap_call(self):
        for pick in (self.picks["young"], self.picks["owned"], dict(self.picks["older"], uuid="missing"),
                     dict(self.picks["older"], name="renamed")):
            code, result = self.portal.launch(VIEWER_CN, "", self.name, {"netapp_snapshot_picks": [self.picks["edge"], pick]})
            self.assertEqual(code, 403)
            self.assertIn("SA-SNAP-02", result["error"])
        self.portal.refresh.assert_not_called()
        self.portal.aap.call.assert_not_called()

    def test_snapshot_action_requires_page_view(self):
        grant_pages(self.cfg, ["snapshots"], [])
        raw = yaml.safe_load((Path(FILES) / "actions.yml").read_text())["actions"]
        self.portal.actions, problems = sp.rules.check_actions({key: raw[key] for key in inv.ACTIONS})
        self.assertFalse(problems)
        self.portal._launch = Mock(return_value=(201, {"job_id": 43}))
        for name in inv.ACTIONS:
            with self.subTest(name=name):
                code, body, _ = fixture.Admin.http(self, "/api/actions/" + name, cn=VIEWER_CN,
                                           body={"vars": {"netapp_snapshot_picks": [self.picks["edge"]]}})
                self.assertEqual(code, 403)
                self.assertIn("NetApp snapshots", json.loads(body)["error"])
        self.portal.refresh.assert_not_called()

    def test_run_permission_and_survey_encoding(self):
        picks = {"netapp_snapshot_picks": [self.picks["edge"]]}
        with patch.object(sp, "template_allowed", return_value=False):
            self.assertEqual(self.portal.launch(VIEWER_CN, "", self.name, picks)[0], 403)
        choices = [json.dumps(self.picks["edge"], separators=(",", ":"), sort_keys=True)]
        expected = {"netapp_snapshot_picks": choices,
                    "netapp_snapshot_confirm": hashlib.sha256(json.dumps(choices).encode()).hexdigest()}
        self.portal.aap.call.side_effect = [(200, {"name": inv.ACTIONS[self.name][0], "playbook": "playbooks/ontap_snapshot_delete.yml",
                                                   "ask_variables_on_launch": False, "survey_enabled": True, "extra_vars": ""}),
                                            (200, {"spec": [{"variable": k} for k in expected]}),
                                            (201, {"job": 43, "extra_vars": json.dumps(expected)})]
        code, result = self.portal.launch(VIEWER_CN, "", self.name, picks)
        self.assertEqual((code, result.get("job_id")), (201, 43), result)
        args = self.portal.aap.call.call_args.args
        self.assertEqual(args[:2], ("POST", "job_templates/42/launch/"))
        self.assertEqual(args[2], {"extra_vars": expected})


    def test_estimate_action_cannot_launch_delete_by_title(self):
        estimate = "netapp_snapshot_estimate"
        a = dict(self.portal.actions[self.name], name=estimate)
        self.portal.actions[estimate] = a
        self.portal.aap.ids[estimate] = (42, "")
        self.portal.aap.call.return_value = (200, {"name": a["aap"]["name"], "playbook": "playbooks/ontap_snapshot_delete.yml"})
        code, result = self.portal.launch(VIEWER_CN, "", estimate, {"netapp_snapshot_picks": [self.picks["older"]]})
        self.assertEqual(code, 403, result)
        self.assertEqual(self.portal.aap.call.call_count, 1)
        self.assertEqual(self.portal.aap.call.call_args.args[0], "GET")
        self.assertFalse(inv.action_id({"aap": a["aap"]}))
        self.portal.aap.call.return_value = (200, {"results": [
            {"id": 42, "name": a["aap"]["name"], "playbook": "playbooks/ontap_snapshot_delete.yml"}]})
        self.assertIn("do not match", self.portal.aap.resolve({estimate: a})[estimate][1])

    def test_changed_discovered_playbook_caught_in_final_guard(self):
        action = dict(self.portal.actions[self.name], discovered=True, name="jt_42", playbook="playbooks/report.yml")
        self.portal.aap.call.return_value = (200, {"name": action["aap"]["name"], "playbook": "./playbooks/ontap_snapshot_delete.yml"})
        code, result = self.portal.launch_guard(VIEWER_CN, "", action, "jt_42", {"extra_vars": {}}, None)
        self.assertEqual(code, 403, result)
        self.assertIn("SA-SNAP-02", result["error"])

    def test_launch_refuses_dropped_variables_and_saved_fallbacks(self):
        base = {"name": inv.ACTIONS[self.name][0], "extra_vars": "", "playbook": "playbooks/ontap_snapshot_delete.yml"}
        saved = {"netapp_snapshot_picks": [self.picks["older"]]}
        for settings, survey in (
                ({"ask_variables_on_launch": False, "survey_enabled": False}, None),
                ({"ask_variables_on_launch": True, "extra_vars": json.dumps(saved)}, None),
                ({"survey_enabled": True}, [{"variable": "something_else"}]),
                ({"survey_enabled": True}, [{"variable": "netapp_snapshot_picks"}]),
                ({"ask_variables_on_launch": True, "extra_vars": {"netapp_snapshot_confirm": "stale"}}, None),
                ({"survey_enabled": True}, [{"variable": "netapp_snapshot_picks", "default": saved["netapp_snapshot_picks"]}])):
            with self.subTest(settings=settings, survey=survey):
                self.portal.aap.ids[self.name] = (42, "")
                self.portal.aap.call.reset_mock()
                self.portal.aap.call.side_effect = [(200, dict(base, **settings)), (200, {"spec": survey})]
                code, result = self.portal.launch(VIEWER_CN, "", self.name, {"netapp_snapshot_picks": [self.picks["edge"]]})
                self.assertEqual(code, 409, result)
                self.assertTrue(all(call.args[0] == "GET" for call in self.portal.aap.call.call_args_list))

    def test_snapshot_playbooks_mask_inventory_pick_defaults(self):
        for action in ("delete", "estimate"):
            path = Path(__file__).resolve().parents[1] / "playbooks" / ("ontap_snapshot_%s.yml" % action)
            play, = yaml.safe_load(path.read_text())
            self.assertEqual(play["vars"]["netapp_snapshot_picks"], [])

    def test_ignored_extra_vars_reported_as_failed_launch(self):
        self.portal.aap.call.side_effect = [
            (200, {"name": inv.ACTIONS[self.name][0], "playbook": "playbooks/ontap_snapshot_delete.yml", "extra_vars": "", "survey_enabled": True}),
            (200, {"spec": [{"variable": "netapp_snapshot_picks", "default": ""}, {"variable": "netapp_snapshot_confirm"}]}),
            (201, {"job": 43, "ignored_fields": {"extra_vars": {}}}),
            (202, {})]
        code, result = self.portal.launch(VIEWER_CN, "", self.name, {"netapp_snapshot_picks": [self.picks["older"]]})
        self.assertEqual(code, 409, result)
        self.assertIn("ignored", result["error"])
        self.assertEqual(self.portal.aap.call.call_args.args[:2], ("POST", "jobs/43/cancel/"))

    def test_job_with_substituted_picks_is_cancelled(self):
        self.portal.aap.call.side_effect = [
            (200, {"name": inv.ACTIONS[self.name][0], "playbook": "ontap_snapshot_delete.yml",
                   "extra_vars": "", "ask_variables_on_launch": True}),
            (201, {"job": 43}), (200, {"extra_vars": {"netapp_snapshot_picks": [self.picks["older"]]}}), (202, {})]
        code, result = self.portal.launch(VIEWER_CN, "", self.name, {"netapp_snapshot_picks": [self.picks["edge"]]})
        self.assertEqual((code, result["job_id"]), (409, 43))
        self.assertEqual(self.portal.aap.call.call_args.args[:2], ("POST", "jobs/43/cancel/"))

    def test_workflow_refused_for_nested_delete_or_unread_steps(self):
        wf = dict(self.portal.actions[self.name], name="site_workflow", aap={"type": "workflow", "name": "Site workflow"})
        self.portal.actions["site_workflow"] = wf
        self.portal.aap.ids["site_workflow"] = (11, "")
        def node(kind, tid):
            return {"unified_job_template": tid, "summary_fields": {"unified_job_template": {"unified_job_type": kind}}}

        for nodes in [([node("job", 42)], ""), ([], "page unavailable")]:
            self.portal.aap.call.reset_mock()
            self.portal.aap.call.side_effect = [(200, {"name": "Site workflow"}),
                                                (200, {"name": "Renamed", "playbook": "parent/project/module/playbooks/ontap_snapshot_delete.yml"})]
            self.portal.aap._paged = Mock(side_effect=[([node("workflow_job", 12)], ""), nodes])
            code, result = self.portal.launch(VIEWER_CN, "", "site_workflow", {})
            self.assertEqual(code, 403, result)
            self.assertTrue(all(call.args[0] == "GET" for call in self.portal.aap.call.call_args_list))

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
