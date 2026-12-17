#!/usr/bin/env python3
"""The webhook may only ask the catalog pickup to consider one ticket."""
from pathlib import Path
import re
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
BOOK = (ROOT / "extensions/eda/rulebooks/vm_deploy_servicenow.yml").read_text()
RULE, OTHER = yaml.safe_load(BOOK)[0]["rules"]


class Rulebook(unittest.TestCase):
    def test_action(self):
        self.assertNotRegex(BOOK, "run_workflow_template|run_playbook")
        self.assertEqual(list(RULE["action"]), ["run_job_template"])
        action = RULE["action"]["run_job_template"]
        self.assertFalse(action["include_events"])
        self.assertEqual(action["job_args"], {"extra_vars": {"vm_deploy_poll_ticket": "{{ event.payload.number }}"}})
        self.assertEqual(action["name"], "{{ vm_deploy_eda_template }}")
        self.assertEqual(action["organization"], "{{ vm_deploy_eda_organization }}")
        self.assertEqual(RULE["throttle"], {"once_within": "2 minutes", "group_by_attributes": ["event.payload.number"]})
        self.assertIn("event.payload.table in vars.vm_deploy_eda_tables", RULE["condition"])
        self.assertIn("SA-EDA-08", OTHER["action"]["debug"]["msg"])
        catalog = yaml.safe_load((ROOT / "aap/job_templates.yml").read_text())["job_templates"]
        job, = [j for j in catalog if j["playbook"] == "playbooks/vm_deploy_poll.yml"]
        self.assertEqual(job["name"], "VM - pick up deploy tickets")
        self.assertFalse(next(q for q in job["survey"] if q["variable"] == "vm_deploy_poll_ticket")["required"])

    def test_number(self):
        task = (ROOT / "roles/vmware_vm/tasks/deploy_ticket.yml").read_text()
        pattern = re.search(r"_vd_number is match\('([^']+)'\)", task)[1]
        for rule in (RULE, OTHER):
            self.assertIn('match("' + pattern + '")', rule["condition"])
        for good in ("INC1234", "SCTASK0000123", "AB1234", "ABCDEFGH1234"):
            self.assertRegex(good, pattern)
        for bad in ("A1234", "ABCDEFGHI1234", "INC123", "inc1234", "", "INC1^NQactive=true", "INC1234^NQactive=true"):
            self.assertNotRegex(bad, pattern)


if __name__ == "__main__":
    unittest.main()
