#!/usr/bin/env python3
"""Exercise the inventory boundary and snapshot survey tasks without a controller."""
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import yaml
from ansible import constants as C
from ansible.inventory.manager import InventoryManager
from ansible.vars.hostvars import HostVars
from ansible.parsing.dataloader import DataLoader
from ansible.vars.manager import VariableManager
from jinja2.nativetypes import NativeEnvironment

from test_aap_survey import m as survey

ROOT = Path(__file__).resolve().parents[1]
TASKS = ROOT / "roles/ontap_report/tasks"
sys.path.insert(0, str(ROOT / "plugins/filter"))
from ontap_expand_filters import ontap_expand_list_doc
sys.path.insert(0, str(ROOT / "roles/ontap_report/lookup_plugins"))
from ontap_snapshot_clusters import LookupModule

refresh = yaml.safe_load((TASKS / "expand_list.yml").read_text())
write_snapshots = next(t for t in refresh if "write the snapshot choices" in t["name"])
jinja = NativeEnvironment()


class ClusterInventory(unittest.TestCase):
    def test_action_and_refresh_use_inventory_despite_extra_vars(self):
        loader = DataLoader()
        inventory = InventoryManager(loader=loader, sources=[], parse=False)
        inventory.add_group("ontap_snapshot_clusters")
        inventory.add_host("cluster1", group="ontap_snapshot_clusters")
        manager = VariableManager(loader=loader, inventory=inventory)
        HostVars(inventory, manager, loader)
        manager._extra_vars = {"ontap_clusters": ["cluster2"], "groups": {"ontap_snapshot_clusters": ["cluster2"]}}
        lookup = LookupModule(loader=loader)
        with patch.object(C, "DEFAULT_HASH_BEHAVIOUR", "merge"):
            variables = manager.get_vars()
            def query(name):
                self.assertEqual(name, "ontap_snapshot_clusters")
                return lookup.run([], variables)
            for filename in ("snapshot_delete.yml", "snapshot_estimate.yml"):
                task = yaml.safe_load((TASKS / filename).read_text())[0]["site_ontap_snapshot_action"]
                self.assertEqual(jinja.from_string(task["clusters"]).render(query=query), ["cluster1"])
            clusters = jinja.from_string(refresh[0]["site_ontap_volume"]["clusters"])
            # the read-only volume refresh reads ontap_clusters as before 1.164.0 (gate 2: the group must not narrow it)
            self.assertEqual(clusters.render(variables, query=query), ["cluster2"])

            empty = InventoryManager(loader=loader, sources=[], parse=False)
            manager = VariableManager(loader=loader, inventory=empty)
            HostVars(empty, manager, loader)
            manager._extra_vars = {"groups": {"ontap_snapshot_clusters": ["cluster2"]}}
            variables = manager.get_vars()
            self.assertEqual(variables["groups"]["ontap_snapshot_clusters"], ["cluster2"])
            self.assertEqual(query("ontap_snapshot_clusters"), [])
            self.assertEqual(clusters.render(query=query, ontap_clusters="legacy1,legacy2"), ["legacy1", "legacy2"])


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
