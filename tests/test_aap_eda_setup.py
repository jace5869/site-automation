#!/usr/bin/env python3
"""Exercise both AAP bases in memory, including the existing-template survey writer."""
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import unittest
from urllib.parse import urlsplit

import yaml

ROOT = Path(__file__).resolve().parents[1]
for name in ("site_aap", "site_aap_workflows"):
    spec = importlib.util.spec_from_file_location("ansible.module_utils." + name, ROOT / "plugins/module_utils" / (name + ".py"))
    sys.modules[spec.name] = module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
for role in ("aap_eda", "aap_templates"):
    sys.path.insert(0, str(ROOT / "roles" / role / "library"))
from ansible.module_utils.site_aap import Api
from site_aap_eda import Setup, PICKUP
from site_aap_templates import Templates


class Fake(Api):
    def __init__(self):
        self.writes = []
        self.job = dict(id=3, name=PICKUP, allow_simultaneous=False, organization=1, project=4,
                        survey_enabled=True, playbook="playbooks/vm_deploy_poll.yml")
        self.survey = dict(spec=[dict(variable="vm_deploy_poll_ticket", type="text", required=False)])
        self.controller = {"organizations": [dict(id=1, name="SITEA")], "job_templates": [self.job],
                           "projects": [dict(id=4, scm_url="https://git.corp.example.mil/site.git", scm_type="git", scm_branch="main")]}
        self.objects = {"organizations": [dict(id=2, name="SITEA")],
                        "eda-credentials": [dict(id=5, name="VM pickup only", organization_id=7),
                                            dict(id=6, name="ServiceNow VM requests", organization_id=2,
                                                 credential_type=dict(kind="basic", namespace="event_stream")),
                                            dict(id=7, name="VM pickup only", organization_id=2,
                                                 credential_type=dict(name="Red Hat Ansible Automation Platform"))],
                        "rulebooks": [], "projects": [], "event-streams": [], "decision-environments": [], "activations": []}

    def call(self, method, path, body=None, base=None):
        assert base in (None, "api/eda/v1/")
        store = self.objects if base else self.controller
        kind, *parts = urlsplit(path).path.strip("/").split("/")
        if method != "GET":
            self.writes.append((method, path, body))
        if path.endswith("/survey_spec/"):
            if method == "POST":
                self.survey = body
            return 200, self.survey
        rows = store[kind]
        if method == "POST":
            assert base and kind in ("projects", "event-streams", "decision-environments", "activations")
            row = dict(body, id=10 + len(self.writes))
            rows.append(row)
            if kind == "projects":
                store["rulebooks"].append(dict(id=9, name="vm_deploy_servicenow.yml", project_id=row["id"],
                                               rulesets=(ROOT / "extensions/eda/rulebooks/vm_deploy_servicenow.yml").read_text()))
            if kind == "event-streams":
                row["url"] = "https://aap.corp.example.mil/api/eda/v1/external_event_stream/test/"
            return 201, row
        if not parts:
            return 200, dict(results=rows)
        row = next(r for r in rows if r["id"] == int(parts[0]))
        if method == "PATCH":
            row.update(body)
        return 200, row


class TestSetup(unittest.TestCase):
    def setUp(self):
        self.api = Fake()
        defaults = yaml.safe_load((ROOT / "roles/aap_eda/defaults/main.yml").read_text())
        self.p = {k[len("aap_eda_"):]: v for k, v in defaults.items()}
        self.p.update(organization="SITEA", de_image="registry.corp.example.mil/de:2.7")

    def apply(self, check=False):
        setup = Setup(self.api, self.p, check)
        setup.run()
        return "\n".join(setup.report)

    def tearDown(self):
        self.assertFalse(any(m == "DELETE" for m, _, _ in self.api.writes))

    def test_create_and_repeat(self):
        self.assertEqual(self.apply(True).count("Would create"), 4)
        self.assertFalse(self.api.writes)
        self.assertIn("https://aap.corp.example.mil/", self.apply())
        self.assertEqual(len(self.api.writes), 4)
        project = self.api.objects["projects"][0]
        self.assertEqual(project["scm_branch"], "main")
        self.assertEqual(project["url"], self.api.controller["projects"][0]["scm_url"])
        activation = self.api.objects["activations"][0]
        self.assertFalse(activation["is_enabled"])
        self.assertEqual(activation["eda_credentials"], [7])
        self.assertNotIn("event_streams", activation)
        stream = self.api.objects["event-streams"][0]
        content = self.api.objects["rulebooks"][0]["rulesets"]
        self.assertEqual(yaml.safe_load(activation["source_mappings"]), [
            dict(source_name=yaml.safe_load(content)[0]["sources"][0]["name"], event_stream_id=stream["id"],
                 event_stream_name=stream["name"], rulebook_hash=hashlib.sha256(content.encode()).hexdigest())])
        self.assertEqual(json.loads(activation["extra_var"]), dict(vm_deploy_eda_template="VM - pick up deploy tickets",
                         vm_deploy_eda_tables=["incident"], vm_deploy_eda_organization="SITEA"))
        self.assertEqual(self.apply().count("matches"), 4)
        self.assertEqual(len(self.api.writes), 4)

    def test_mapping_drift(self):
        self.apply()
        self.api.writes.clear()
        activation = self.api.objects["activations"][0]
        for value in ("", "[]", activation["source_mappings"].replace("ServiceNow", "Other")):
            activation["source_mappings"] = value
            self.assertIn("differs in source_mappings", self.apply(True))
        self.assertFalse(self.api.writes)

    def test_wrong_credential_types_before_writes(self):
        self.p.update(git_credential="Git", registry_credential="Registry")
        creds = self.api.objects["eda-credentials"]
        creds.extend([dict(id=8, name="Git", credential_type=dict(name="Source Control")),
                      dict(id=9, name="Registry", credential_type=dict(name="Container Registry"))])
        for cred in creds[1:]:
            expected = cred["credential_type"]
            want = expected.get("namespace") or expected["name"]
            cred["credential_type"] = dict(name="Wrong", kind="wrong", namespace="wrong")
            with self.assertRaisesRegex(RuntimeError, "SA-EDA-02.*" + cred["name"] + ".*" + want):
                self.apply()
            cred["credential_type"] = expected
            self.assertFalse(self.api.writes)
        # Positive check: valid git & registry creds use eda_credential_id
        self.apply()
        self.assertEqual(self.api.objects["projects"][0]["eda_credential_id"], 8)
        self.assertNotIn("credential_id", self.api.objects["projects"][0])
        self.assertEqual(self.api.objects["decision-environments"][0]["eda_credential_id"], 9)
        self.assertNotIn("credential_id", self.api.objects["decision-environments"][0])

    def test_drift(self):
        self.p["activation_enabled"] = True
        self.apply()
        self.assertTrue(self.api.objects["activations"][0]["is_enabled"])
        self.api.writes.clear()
        self.p.update(de_image="registry.corp.example.mil/de:3", tables=["sc_task"])
        self.assertIn("image_url", self.apply())
        self.p["overwrite"] = True
        self.assertIn("would update", self.apply(True))
        self.assertFalse(self.api.writes)
        self.assertIn("delete the activation manually", self.apply())
        self.assertEqual([m for m, _, _ in self.api.writes], ["PATCH"])

    def test_preflight(self):
        for key, value, code in (("allow_simultaneous", True, "05"), ("survey_enabled", False, "03")):
            old = self.api.job[key]
            self.api.job[key] = value
            with self.assertRaisesRegex(RuntimeError, "SA-EDA-" + code):
                self.apply()
            self.api.job[key] = old
        self.api.objects["eda-credentials"] = []
        with self.assertRaisesRegex(RuntimeError, "SA-EDA-02"):
            self.apply()
        self.assertFalse(self.api.writes)

    def test_reject_ignored_credential_and_suppress_api_errors(self):
        call = self.api.call

        def ignored(method, path, body=None, base=None):
            code, data = call(method, path, body, base)
            if path == "event-streams/" and method == "POST":
                data.pop("eda_credential_id")
            return code, data

        self.api.call = ignored
        with self.assertRaisesRegex(RuntimeError, "SA-EDA-01.*eda_credential_id"):
            self.apply()
        self.assertFalse(self.api.objects["activations"])
        self.api.call = lambda *a, **kw: (400, {"detail": "secret"})
        with self.assertRaisesRegex(RuntimeError, "SA-EDA-01") as err:
            self.apply()
        self.assertNotIn("secret", str(err.exception))

    def test_secret_url(self):
        self.api.controller["projects"][0]["scm_url"] = "https://secret@git.corp.example.mil/site"
        with self.assertRaisesRegex(RuntimeError, "SA-EDA-03") as err:
            self.apply()
        self.assertNotIn("secret", str(err.exception))
        self.assertFalse(self.api.writes)

    def test_existing_template_gets_enabled_survey(self):
        catalog = yaml.safe_load((ROOT / "aap/job_templates.yml").read_text())["job_templates"]
        job = next(j for j in catalog if j["name"] == PICKUP)
        self.api.job["survey_enabled"] = False
        self.api.survey = {}
        setup = Templates(self.api, dict(catalog=[job], only=[], overwrite=False), False)
        setup.project, setup.tid, setup.ours_row = 4, {PICKUP: 3}, {PICKUP: self.api.job}
        setup.surveys([])
        self.assertTrue(self.api.job["survey_enabled"])
        self.assertEqual(setup.survey_adds[PICKUP], ["vm_deploy_poll_ticket"])
        self.assertEqual(self.apply(True).count("Would create"), 4)


if __name__ == "__main__":
    unittest.main()
