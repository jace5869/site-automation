#!/usr/bin/env python3
"""Exercise the inventory boundary and snapshot survey tasks without a controller."""
import hashlib
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

import yaml
from ansible.plugins.filter.core import get_hash, to_json
from jinja2.nativetypes import NativeEnvironment

from test_aap_survey import m as survey

ROOT = Path(__file__).resolve().parents[1]
TASKS = ROOT / "roles/ontap_report/tasks"
sys.path.insert(0, str(ROOT / "plugins/filter"))
from ontap_expand_filters import ontap_expand_list_doc
refresh = yaml.safe_load((TASKS / "expand_list.yml").read_text())
write_snapshots = next(t for t in refresh if "write the snapshot choices" in t["name"])
jinja = NativeEnvironment()


class ClusterInventory(unittest.TestCase):
    def test_snapshot_actions_use_refresh_cluster_list_or_text(self):
        for filename in ("snapshot_delete.yml", "snapshot_estimate.yml"):
            settings = yaml.safe_load((TASKS / filename).read_text())[0]["site_ontap_snapshot_action"]
            clusters = jinja.from_string(settings["clusters"])
            for configured in (["cluster1", "cluster2"], "cluster1, cluster2"):
                self.assertEqual(clusters.render(ontap_clusters=configured), ["cluster1", "cluster2"])

    def test_playbook_confirmation_precedes_the_role(self):
        play, = yaml.safe_load((ROOT / "playbooks/ontap_snapshot_delete.yml").read_text())
        rule, = play["pre_tasks"][0]["ansible.builtin.assert"]["that"]
        env = NativeEnvironment()
        env.filters.update(hash=get_hash, to_json=to_json)
        accepts = env.compile_expression(rule)
        picks = ['{"name":"daily.1"}', '{"name":"daily.2"}']
        digest = hashlib.sha256(json.dumps(picks, separators=(",", ":")).encode()).hexdigest()
        context = dict(netapp_snapshot_picks=picks, awx_user_name="portal", portal_setup_portal_user="portal",
                       awx_job_launch_type="manual")
        self.assertTrue(accepts(**context, netapp_snapshot_confirm=digest))
        self.assertFalse(accepts(**dict(context, netapp_snapshot_picks=picks[::-1]), netapp_snapshot_confirm=digest))
        self.assertFalse(accepts(**context, netapp_snapshot_confirm=play["vars"]["netapp_snapshot_confirm"]))
        context["awx_user_name"] = "operator"
        self.assertTrue(accepts(**context, netapp_snapshot_confirm=None))
        self.assertFalse(accepts(**context, netapp_snapshot_confirm="wrong"))
        self.assertFalse(accepts(**dict(context, portal_setup_portal_user=""), netapp_snapshot_confirm=None))
        self.assertFalse(accepts(**dict(context, awx_job_launch_type="workflow"), netapp_snapshot_confirm=None))


class SurveyRefresh(unittest.TestCase):
    def test_partial_snapshot_read_preserves_surveys_and_reports_warning(self):
        errors = ["cluster1: SA-SNAP-01: page two timed out"]
        snapshot = {"part": {"errors": errors}}
        should_write = jinja.compile_expression(write_snapshots["when"])
        self.assertFalse(should_write(_ol_snapshots=snapshot))
        self.assertTrue(should_write(_ol_snapshots={"part": {"errors": []}}))

        task = next(t for t in refresh if "_ol_snapshot_problems" in t.get("ansible.builtin.set_fact", {}))
        problems = jinja.from_string(task["ansible.builtin.set_fact"]["_ol_snapshot_problems"]).render(_ol_snapshots=snapshot)
        doc = ontap_expand_list_doc({"clusters": [{"reachable": True, "address": "cluster1"}], "snapshot_problems": problems})
        self.assertEqual(doc["status"], "warning")
        self.assertIn(errors[0], next(s for s in doc["sections"] if s["title"] == "Problems")["lines"][0])
        ok = {"_ol_list": {"clusters": [{"error": ""}]}, "_ol_expand_survey": {"results": [{"ok": True}]}}
        for assertion in refresh[-1]["ansible.builtin.assert"]["that"]:
            self.assertTrue(jinja.compile_expression(assertion)(**ok))

    def test_failed_collector_or_filter_keeps_volume_refresh_running(self):
        block = next(t for t in refresh if "rescue" in t)
        self.assertIn("site_ontap_collect", block["block"][0])
        self.assertIn("ontap_snapshot_inventory", block["block"][1]["ansible.builtin.set_fact"]["_ol_snapshots"])
        fallback = block["rescue"][0]["ansible.builtin.set_fact"]["_ol_snapshots"]
        self.assertEqual(fallback["choices"], [])
        error = jinja.from_string(fallback["part"]["errors"][0]).render(ansible_failed_result={"msg": "read failed"})
        self.assertEqual(error, "SA-SNAP-01: read failed")
        self.assertFalse(jinja.compile_expression(write_snapshots["when"])(_ol_snapshots=fallback))

    def test_absent_optional_template_only_needs_one_read(self):
        targets = jinja.from_string(write_snapshots["vars"]["_vm_survey_targets"]).render(
            _ol_snapshots={"choices": ["snapshot"]}, _ol_when="now")
        self.assertEqual(len(targets), 2)
        for target in targets:
            api = Mock()
            api.call.return_value = (200, {"results": []})
            result = survey.one(api, target, False)
            self.assertTrue(result["ok"] and result["skipped"])
            self.assertFalse(result["changed"])
            self.assertEqual([c.args[0] for c in api.call.call_args_list], ["GET"])
            api.call.return_value = (503, {})
            self.assertIn("503", survey.one(api, target, False)["error"])

    def test_existing_optional_template_gets_new_choices(self):
        api = Mock()
        api.call.side_effect = [(200, {"results": [{"id": 4}]}),
                                (200, {"spec": [{"variable": "pick", "type": "multiselect", "choices": "old"}]}),
                                (200, {})]
        result = survey.one(api, dict(template="Snapshot estimate", kind="job", question="pick",
                                      choices=["new"], optional=True), False)
        self.assertTrue(result["ok"] and result["changed"])
        self.assertEqual(api.call.call_args.args[0], "POST")
        self.assertEqual(api.call.call_args.args[2]["spec"][0]["choices"], "new")


if __name__ == "__main__":
    unittest.main()
