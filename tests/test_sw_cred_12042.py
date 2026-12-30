#!/usr/bin/env python3
"""Tests for the SolarWinds manage-nodes missing-login message (SA-SWNODE-08).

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
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
for folder in ("plugins/module_utils",):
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


def run_sw_module(env_vars, hosts=("app01.corp.example.mil", "app02.corp.example.mil"), **options):
    """Execute the real site_sw_node_manage.py main() with controlled environment and stdin args."""
    payload = json.dumps({
        "ANSIBLE_MODULE_ARGS": {
            "hosts": list(hosts),
            "action": "unmanage",
            "duration": "1h",
            "check": True,
            **options,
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


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            for text in _strings(key):
                yield text
            for text in _strings(item):
                yield text
    elif isinstance(value, (list, tuple)):
        for item in value:
            for text in _strings(item):
                yield text


class W1MissingCredMessage(unittest.TestCase):
    def test_strings_helper_sees_a_backslash_value(self):
        found = list(_strings({"rows": [{"why": "x " + SENTINEL_USER}]}))
        self.assertTrue(any(SENTINEL_USER in text for text in found), found)
        self.assertNotIn(SENTINEL_USER, json.dumps({"why": SENTINEL_USER}))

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
        # decoded strings, not the JSON text: a backslash in a value is escaped there and would hide a leak
        for text in _strings(data):
            for secret in secrets:
                self.assertNotIn(secret, text)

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

    def test_username_blanks_only(self):
        self._assert_missing(
            {"SOLARWINDS_MANAGE_URL": SENTINEL_URL, "SOLARWINDS_MANAGE_USERNAME": " \t ",
             "SOLARWINDS_MANAGE_PASSWORD": SENTINEL_PASS},
            expected_names=("user name",),
            forbidden_names=("address", "password"),
            secrets=(SENTINEL_URL, SENTINEL_PASS),
        )

    def test_password_blanks_only(self):
        self._assert_missing(
            {"SOLARWINDS_MANAGE_URL": SENTINEL_URL, "SOLARWINDS_MANAGE_USERNAME": SENTINEL_USER,
             "SOLARWINDS_MANAGE_PASSWORD": "  \n"},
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

    def test_node_note_uses_login_and_job_id_without_login_secrets(self):
        env = dict(SOLARWINDS_MANAGE_URL=SENTINEL_URL, SOLARWINDS_MANAGE_USERNAME=SENTINEL_USER,
                   SOLARWINDS_MANAGE_PASSWORD=SENTINEL_PASS)
        client = nodes.Manager(SENTINEL_URL, SENTINEL_USER, SENTINEL_PASS, opener=Mock())
        token = client._auth.split()[-1]
        node = dict(NodeID=17, Caption="app01", UnManaged=False)
        client.query = Mock(return_value=[node])
        client.invoke = Mock(side_effect=lambda verb, args: node.update(UnManaged=True, UnManageUntil=args[2]))
        client.create = Mock(side_effect=site_swis.SwisError("private response", "note_refused"))
        pick = "app01 | 192.0.2.17 | N:17"
        with patch.object(nodes, "Manager", return_value=client):
            rc, data = run_sw_module(env, hosts=[pick], picked=[pick], check=False, job_id=42, reason_to="note",
                                     reason="planned %s %s %s" % (SENTINEL_URL, SENTINEL_PASS, token))
        self.assertEqual(rc, 0)
        self.assertTrue(data["changed"])
        self.assertEqual(data["rows"][0]["result"], "done")
        self.assertIn("not written 1", data["reason_notice"])
        client.create.assert_called_once()
        body = client.create.call_args.args[1]
        self.assertEqual(body["AccountID"], SENTINEL_USER)
        self.assertIn("by AAP job 42: planned", body["Note"])
        for secret in (SENTINEL_URL, SENTINEL_PASS, token, "private response"):
            self.assertNotIn(secret, body["Note"])
            self.assertNotIn(secret, json.dumps(data))

    def test_error_code_and_docs(self):
        self.assertIn("SA-SWNODE-08", nodes.ERROR_CODES)
        self.assertIn("solarwinds_manage.yml", nodes.ERROR_CODES["SA-SWNODE-08"])
        doc = (ROOT / "docs" / "OPS_ACTIONS.md").read_text(encoding="utf-8")
        self.assertIn("No SolarWinds login reached the job", doc)
        self.assertIn("| SA-SWNODE-08 |", doc)
        sw2_line = next(line for line in doc.splitlines() if line.startswith("| SA-SWNODE-02 |"))
        self.assertNotIn("missing", sw2_line.lower())
        self.assertNotIn("manage credential", sw2_line.lower())


if __name__ == "__main__":
    unittest.main()
