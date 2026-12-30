#!/usr/bin/env python3
"""Tests for SolarWinds manage-nodes credential diagnostics (W1, W2, W3).

Runs without network or a real AAP / SWIS server.
    python3 tests/test_sw_cred_12042.py
"""
import importlib.util  # noqa: E402
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
for folder in ("plugins/module_utils", "roles/aap_templates/library"):
    sys.path.insert(0, str(ROOT / folder))

import ansible.module_utils  # noqa: E402
import site_aap  # noqa: E402
sys.modules.setdefault("ansible.module_utils.site_aap", site_aap)
ansible.module_utils.site_aap = site_aap
import site_aap_workflows  # noqa: E402
sys.modules.setdefault("ansible.module_utils.site_aap_workflows", site_aap_workflows)
ansible.module_utils.site_aap_workflows = site_aap_workflows
import site_swis  # noqa: E402
sys.modules.setdefault("ansible.module_utils.site_swis", site_swis)
ansible.module_utils.site_swis = site_swis
import site_sw_node_manage as nodes  # noqa: E402
sys.modules.setdefault("ansible.module_utils.site_sw_node_manage", nodes)
ansible.module_utils.site_sw_node_manage = nodes
import site_aap_templates as T  # noqa: E402

# Load the module file under a distinct name so it does not collide with plugins/module_utils/site_sw_node_manage.py.
_MOD_PATH = ROOT / "roles" / "sw_node_manage" / "library" / "site_sw_node_manage.py"
_SPEC = importlib.util.spec_from_file_location("site_sw_node_manage_lib", _MOD_PATH)
sw_lib = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(sw_lib)

SENTINEL_URL = "https://orion-secret.corp.example.mil:17774"
SENTINEL_USER = "CORP\\svc-sw-secret-user"
SENTINEL_PASS = "Sup3rS3cr3tPass!"


def _stdin_json(payload):
    return io.TextIOWrapper(io.BytesIO(payload.encode("utf-8")))


def run_sw_module(env_vars, hosts=("app01.corp.example.mil", "app02.corp.example.mil")):
    """Execute the real site_sw_node_manage.py main() with controlled environment and stdin args."""
    payload = json.dumps({
        "ANSIBLE_MODULE_ARGS": {
            "hosts": list(hosts),
            "action": "unmanage",
            "duration": "1h",
            "check": True,
        }
    })
    exited = {}

    def capture_exit(self, **kw):
        exited.update(kw)
        raise SystemExit(0)

    def capture_fail(self, **kw):
        exited.update(failed=True, **kw)
        raise SystemExit(1)

    with patch.dict(os.environ, env_vars, clear=True), \
            patch.object(sys, "argv", ["site_sw_node_manage"]), \
            patch.object(sys, "stdin", _stdin_json(payload)), \
            patch.object(sw_lib.AnsibleModule, "exit_json", capture_exit), \
            patch.object(sw_lib.AnsibleModule, "fail_json", capture_fail), \
            patch("ansible.module_utils.basic._ANSIBLE_ARGS", None):
        try:
            sw_lib.main()
            rc = 0
        except SystemExit as exc:
            rc = exc.code if isinstance(exc.code, int) else 1
    return rc, exited


class W1MissingCredMessage(unittest.TestCase):
    def _assert_missing(self, env_vars, expected_names, forbidden_names, secrets):
        rc, data = run_sw_module(env_vars)
        self.assertEqual(rc, 0, data)
        self.assertFalse(data["changed"])
        rows = data["rows"]
        self.assertEqual(len(rows), 2)
        for row, host in zip(rows, ("app01.corp.example.mil", "app02.corp.example.mil")):
            self.assertEqual(set(row.keys()), {"host", "node", "result", "code", "why"})
            self.assertEqual(row["host"], host)
            self.assertEqual(row["node"], "")
            self.assertEqual(row["result"], "failed")
            self.assertEqual(row["code"], "SA-SWNODE-08")
            self.assertIn("aap/credential_types/solarwinds_manage.yml", row["why"])
            for name in expected_names:
                self.assertIn(name, row["why"])
            for name in forbidden_names:
                self.assertNotIn(name, row["why"])
        combined = json.dumps(data)
        for secret in secrets:
            self.assertNotIn(secret, combined)

    def test_url_empty_alone(self):
        self._assert_missing(
            {"SOLARWINDS_MANAGE_URL": "   ", "SOLARWINDS_MANAGE_USERNAME": SENTINEL_USER,
             "SOLARWINDS_MANAGE_PASSWORD": SENTINEL_PASS},
            expected_names=("address",),
            forbidden_names=("user name", "password"),
            secrets=(SENTINEL_USER, SENTINEL_PASS),
        )

    def test_username_empty_alone(self):
        self._assert_missing(
            {"SOLARWINDS_MANAGE_URL": SENTINEL_URL, "SOLARWINDS_MANAGE_USERNAME": "",
             "SOLARWINDS_MANAGE_PASSWORD": SENTINEL_PASS},
            expected_names=("user name",),
            forbidden_names=("address", "password"),
            secrets=(SENTINEL_URL, SENTINEL_PASS),
        )

    def test_password_empty_alone(self):
        self._assert_missing(
            {"SOLARWINDS_MANAGE_URL": SENTINEL_URL, "SOLARWINDS_MANAGE_USERNAME": SENTINEL_USER,
             "SOLARWINDS_MANAGE_PASSWORD": ""},
            expected_names=("password",),
            forbidden_names=("address", "user name"),
            secrets=(SENTINEL_URL, SENTINEL_USER),
        )

    def test_all_empty(self):
        self._assert_missing(
            {},
            expected_names=("address", "user name", "password"),
            forbidden_names=(),
            secrets=(),
        )

    def test_full_login_reaches_client(self):
        seen = {}

        class FakeManager:
            def __init__(self, url, user, password, verify=True, ca_path="", timeout=30, retries=0):
                seen.update(url=url, user=user, password=password, verify=verify, ca_path=ca_path, timeout=timeout)

        def fake_run(client, hosts, action, duration, check, forever_days, budget, tz=None, picked=None):
            return [dict(host=h, node="app01", code="", result="would", why="would unmanage") for h in hosts]

        payload = json.dumps({
            "ANSIBLE_MODULE_ARGS": {
                "hosts": ["app01.corp.example.mil"],
                "action": "unmanage",
                "duration": "1h",
                "check": True,
            }
        })
        env = {
            "SOLARWINDS_MANAGE_URL": SENTINEL_URL,
            "SOLARWINDS_MANAGE_USERNAME": SENTINEL_USER,
            "SOLARWINDS_MANAGE_PASSWORD": SENTINEL_PASS,
            "SOLARWINDS_MANAGE_VERIFY": "true",
        }
        exited = {}

        def capture_exit(self, **kw):
            exited.update(kw)
            raise SystemExit(0)

        with patch.dict(os.environ, env, clear=True), \
                patch.object(sys, "argv", ["site_sw_node_manage"]), \
                patch.object(sys, "stdin", _stdin_json(payload)), \
                patch.object(sw_lib.nodes, "Manager", FakeManager), \
                patch.object(sw_lib.nodes, "run", fake_run), \
                patch.object(sw_lib.AnsibleModule, "exit_json", capture_exit), \
                patch("ansible.module_utils.basic._ANSIBLE_ARGS", None):
            with self.assertRaises(SystemExit):
                sw_lib.main()

        self.assertEqual(seen["url"], SENTINEL_URL)
        self.assertEqual(seen["user"], SENTINEL_USER)
        self.assertEqual(seen["password"], SENTINEL_PASS)
        self.assertFalse(exited["changed"])
        self.assertEqual(exited["rows"][0]["result"], "would")

    def test_error_code_and_docs(self):
        self.assertIn("SA-SWNODE-08", nodes.ERROR_CODES)
        self.assertIn("solarwinds_manage.yml", nodes.ERROR_CODES["SA-SWNODE-08"])
        doc = (ROOT / "docs" / "OPS_ACTIONS.md").read_text(encoding="utf-8")
        self.assertIn("No SolarWinds login reached the job", doc)
        self.assertIn("| SA-SWNODE-08 |", doc)
        sw2_line = next(line for line in doc.splitlines() if line.startswith("| SA-SWNODE-02 |"))
        self.assertNotIn("missing", sw2_line.lower())
        self.assertNotIn("manage credential", sw2_line.lower())


class FakeAap:
    base = "/api/controller/v2/"

    def __init__(self, cred_type_responses, inputs=None):
        self.inputs = inputs
        self.type_calls = []
        self.cred_type_responses = cred_type_responses
        self.templates = []
        self.attached = {}
        self.writes = []

    def call(self, method, path, body=None):
        clean = path.split("?")[0].strip("/")
        if clean.startswith("credential_types/"):
            tid = int(clean.split("/")[1])
            self.type_calls.append(tid)
            return self.cred_type_responses[tid]
        if method != "GET":
            self.writes.append((method, clean, body))
            if clean == "job_templates":
                row = dict(body, id=100 + len(self.templates))
                self.templates.append(row)
                return 201, row
            if clean.endswith("/credentials"):
                tid = int(clean.split("/")[1])
                self.attached.setdefault(tid, []).append(body["id"])
                return 204, {}
            return 204, {}
        if clean == "organizations":
            return 200, {"results": [{"id": 1, "name": "SITEA"}]}
        if clean == "projects":
            return 200, {"results": [{"id": 2, "name": "site-automation", "organization": 1}]}
        if clean == "inventories":
            return 200, {"results": [{"id": 3, "name": "SITEA hosts", "organization": 1}]}
        if clean == "projects/2/playbooks":
            return 200, {"results": ["playbooks/solarwinds_node_manage.yml"]}
        if clean == "credentials":
            return 200, {"results": [{
                "id": 50,
                "name": "SolarWinds (manage nodes)",
                "organization": 1,
                "credential_type": 77,
                "inputs": self.inputs,
                "summary_fields": {"credential_type": {"id": 77, "name": self._type_name()}},
            }]}
        if clean == "job_templates":
            return 200, {"results": self.templates}
        if clean.endswith("/credentials"):
            tid = int(clean.split("/")[1])
            return 200, {"results": [c for c in self.attached.get(tid, [])]}
        return 200, {"results": []}

    def _type_name(self):
        code, body = self.cred_type_responses[77]
        if code == 200 and isinstance(body, dict) and body.get("name"):
            return body["name"]
        return "Some Type"


class W2SetupCredentialTypeWarning(unittest.TestCase):
    def _run_setup(self, cred_type_resp, check, kind="solarwinds_manage", inputs=None):
        api = FakeAap({77: cred_type_resp}, inputs=inputs)
        params = dict(
            catalog=[{
                "name": "SolarWinds - unmanage / re-manage hosts",
                "playbook": "playbooks/solarwinds_node_manage.yml",
                "credentials": [kind],
            }],
            organization="SITEA",
            project="site-automation",
            inventory="SITEA hosts",
            ee={},
            credentials={kind: "SolarWinds (manage nodes)"},
            only=[],
            overwrite=False,
            create_alias=False,
            label_portal="none",
            variables_dir="",
        )
        t = T.Templates(api, params, check)
        t.run()
        return api, t

    def test_other_type_warns_without_failing_or_changing_attach(self):
        resp = (200, {
            "id": 77,
            "name": "SolarWinds (read-only)",
            "injectors": {"env": {"SOLARWINDS_URL": "{{ url }}", "SOLARWINDS_USERNAME": "{{ username }}"}},
        })
        for check in (True, False):
            api, t = self._run_setup(resp, check=check)
            self.assertEqual(t.problems, [])
            self.assertEqual(len(t.warnings), 1, t.warnings)
            w = t.warnings[0]
            self.assertIn("SolarWinds (manage nodes)", w)
            self.assertIn("solarwinds_manage", w)
            self.assertIn("SolarWinds (read-only)", w)
            for env_name in ("SOLARWINDS_MANAGE_PASSWORD", "SOLARWINDS_MANAGE_URL", "SOLARWINDS_MANAGE_USERNAME"):
                self.assertIn(env_name, w)
            self.assertIn("jobs that need it will stop; use a credential of the type in aap/credential_types/solarwinds_manage.yml", w)
            if check:
                self.assertEqual(api.writes, [])
            else:
                self.assertEqual(api.attached[100], [50])

    def test_partial_env_names_only_missing(self):
        resp = (200, {
            "id": 77,
            "name": "Partial Orion Type",
            "injectors": {"env": {
                "SOLARWINDS_MANAGE_URL": "{{ url }}",
                "SOLARWINDS_MANAGE_USERNAME": "{{ username }}",
            }},
        })
        _, t = self._run_setup(resp, check=True)
        self.assertEqual(t.problems, [])
        self.assertEqual(len(t.warnings), 1)
        self.assertIn("SOLARWINDS_MANAGE_PASSWORD", t.warnings[0])
        self.assertNotIn("SOLARWINDS_MANAGE_URL", t.warnings[0])
        self.assertNotIn("SOLARWINDS_MANAGE_USERNAME", t.warnings[0])

    def test_copied_type_same_env_names_no_warning(self):
        resp = (200, {
            "id": 77,
            "name": "Copied Manage Type (SITEA)",
            "injectors": {"env": {
                "SOLARWINDS_MANAGE_URL": "{{ url }}",
                "SOLARWINDS_MANAGE_USERNAME": "{{ username }}",
                "SOLARWINDS_MANAGE_PASSWORD": "{{ password }}",
            }},
        })
        api, t = self._run_setup(resp, check=False)
        self.assertEqual(t.problems, [])
        self.assertEqual(t.warnings, [])
        self.assertEqual(api.attached[100], [50])

    def test_unreadable_type_403_404_no_warning_no_failure(self):
        for code in (403, 404):
            api, t = self._run_setup((code, {"detail": "nope"}), check=False)
            self.assertEqual(t.problems, [])
            self.assertEqual(t.warnings, [])
            self.assertEqual(api.attached[100], [50])

    def test_module_main_emits_warnings_in_check_and_real_run(self):
        resp = (200, {
            "id": 77,
            "name": "SolarWinds (read-only)",
            "injectors": {"env": {"SOLARWINDS_USERNAME": "{{ username }}"}},
        })
        for check in (True, False):
            api = FakeAap({77: resp})
            warned = []
            exited = {}
            payload = json.dumps({
                "ANSIBLE_MODULE_ARGS": {
                    "_ansible_check_mode": check,
                    "catalog": [{
                        "name": "SolarWinds - unmanage / re-manage hosts",
                        "playbook": "playbooks/solarwinds_node_manage.yml",
                        "credentials": ["solarwinds_manage"],
                    }],
                    "organization": "SITEA",
                    "project": "site-automation",
                    "inventory": "SITEA hosts",
                    "credentials": {"solarwinds_manage": "SolarWinds (manage nodes)"},
                }
            })

            def fake_exit(self, **kw):
                exited.update(kw)
                raise SystemExit(0)

            with patch.object(sys, "argv", ["site_aap_templates"]), \
                    patch.object(sys, "stdin", _stdin_json(payload)), \
                    patch.object(T, "connection", return_value=("https://aap.example.mil", "t", "", "")), \
                    patch.object(T, "Api", return_value=api), \
                    patch.object(T.AnsibleModule, "warn", lambda self, msg: warned.append(msg)), \
                    patch.object(T.AnsibleModule, "exit_json", fake_exit), \
                    patch("ansible.module_utils.basic._ANSIBLE_ARGS", None):
                api.probe = lambda: ""
                with self.assertRaises(SystemExit):
                    T.main()

            self.assertEqual(exited["problems"], [])
            self.assertEqual(len(warned), 1)
            self.assertIn("SOLARWINDS_MANAGE_URL", warned[0])

    def test_only_manage_login_from_catalog_is_checked(self):
        catalog = yaml.safe_load((ROOT / "aap" / "job_templates.yml").read_text(encoding="utf-8"))
        template = next(t for t in catalog["job_templates"] if t["name"] == "SolarWinds - unmanage / re-manage hosts")
        self.assertEqual(template["credentials"], ["solarwinds_manage"])
        self.assertEqual(list(T.CRED_REQUIRED_ENV), template["credentials"])
        self.assertCountEqual(T.CRED_REQUIRED_ENV["solarwinds_manage"], (
            "SOLARWINDS_MANAGE_URL", "SOLARWINDS_MANAGE_USERNAME", "SOLARWINDS_MANAGE_PASSWORD",
        ))

    def test_other_kind_wrong_type_skips_lookup_and_warning(self):
        resp = (200, {"name": "Unrelated type", "injectors": {"env": {"OTHER": "{{ other }}"}}})
        api, t = self._run_setup(resp, check=False, kind="windows_share")
        self.assertEqual(api.type_calls, [])
        self.assertEqual(t.warnings, [])
        self.assertEqual(t.problems, [])
        self.assertEqual(api.attached[100], [50])

    def test_external_secret_store_empty_inputs_no_warning(self):
        manage = yaml.safe_load((ROOT / "aap" / "credential_types" / "solarwinds_manage.yml").read_text(encoding="utf-8"))
        api, t = self._run_setup((200, {"id": 77, "injectors": manage["injectors"]}), check=False, inputs={})
        self.assertEqual(api.type_calls, [77])
        self.assertEqual(t.warnings, [])
        self.assertEqual(t.problems, [])
        self.assertEqual(api.attached[100], [50])

    def _assert_unreadable_type(self, body):
        api, t = self._run_setup((200, body), check=False)
        self.assertEqual(api.type_calls, [77])
        self.assertEqual(t.warnings, [])
        self.assertEqual(t.problems, [])
        self.assertEqual(api.attached[100], [50])

    def test_non_dict_body(self):
        self._assert_unreadable_type(["unavailable"])

    def test_string_injectors(self):
        self._assert_unreadable_type({"injectors": "unavailable"})

    def test_list_injectors(self):
        self._assert_unreadable_type({"injectors": ["unavailable"]})

    def test_null_injectors(self):
        self._assert_unreadable_type({"injectors": None})

    def test_missing_injectors(self):
        self._assert_unreadable_type({})

    def test_string_env(self):
        self._assert_unreadable_type({"injectors": {"env": "unavailable"}})

    def test_list_env(self):
        self._assert_unreadable_type({"injectors": {"env": ["unavailable"]}})

    def test_null_env(self):
        self._assert_unreadable_type({"injectors": {"env": None}})

    def test_no_env_part_warns(self):
        # a type that injects only extra vars or files gives the job none of the three names
        for injectors in ({}, {"extra_vars": {"solarwinds_user": "{{ username }}"}}):
            _, t = self._run_setup((200, {"injectors": injectors}), check=True)
            self.assertEqual(len(t.warnings), 1, injectors)
            self.assertIn("SOLARWINDS_MANAGE_URL", t.warnings[0])

    def test_empty_env_dict_warns(self):
        _, t = self._run_setup((200, {"injectors": {"env": {}}}), check=True)
        self.assertEqual(len(t.warnings), 1)


if __name__ == "__main__":
    unittest.main()
