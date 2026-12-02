#!/usr/bin/env python3
"""1.148.4: stigman_health_api falls back to check_stig_stigman_api when set, so STIG Manager - availability
works without a second setting; the 'Nothing to check' message names both settings.

    export TMPDIR=$HOME/.cache/sa-test-tmp PATH=$HOME/.cache/sa-venv222/bin:$PATH
    python3 tests/test_stigman_health_fallback.py
"""
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
AP = os.environ.get("ANSIBLE_PLAYBOOK", "ansible-playbook")

ENV = dict(
    os.environ,
    ANSIBLE_NOCOLOR="1",
    ANSIBLE_LOCALHOST_WARNING="False",
    ANSIBLE_INVENTORY_UNPARSED_WARNING="False",
    ANSIBLE_HOST_KEY_CHECKING="False",
    ANSIBLE_TIMEOUT="5",
    ANSIBLE_ROLES_PATH=os.pathsep.join(
        os.path.join(REPO, d) for d in ("roles", "vendor/act/ansible/roles")
    ),
)


class _StubHandler(http.server.BaseHTTPRequestHandler):
    hits = []

    def do_GET(self):
        self.__class__.hits.append(self.path)
        body = json.dumps({"currentState": "available"}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        return


class StigmanHealthApiFallback(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.inv = os.path.join(cls.tmp.name, "inv.yml")
        with open(cls.inv, "w", encoding="utf-8") as fh:
            fh.write("all:\n  hosts:\n    localhost:\n      ansible_connection: local\n")
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
        cls.port = cls.srv.server_address[1]
        cls.thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.tmp.cleanup()

    def run_avail(self, extra_vars):
        return subprocess.run(
            [AP, "playbooks/stigman_availability.yml", "-i", self.inv, "-e", json.dumps(extra_vars)],
            cwd=REPO,
            env=ENV,
            capture_output=True,
            text=True,
            timeout=120,
        )

    def test_falls_back_to_check_stig_stigman_api(self):
        _StubHandler.hits.clear()
        res = self.run_avail({
            "check_stig_stigman_api": "http://127.0.0.1:%d/api" % self.port,
            "stigman_availability_nodes": False,
        })
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 0, out)
        self.assertIn("/api/op/state", _StubHandler.hits)

    def test_explicit_stigman_health_api_wins(self):
        _StubHandler.hits.clear()
        res = self.run_avail({
            "stigman_health_api": "http://127.0.0.1:%d/api" % self.port,
            "check_stig_stigman_api": "http://127.0.0.1:1/wrong",
            "stigman_availability_nodes": False,
        })
        out = res.stdout + res.stderr
        self.assertEqual(res.returncode, 0, out)
        self.assertIn("/api/op/state", _StubHandler.hits)

    def test_nothing_to_check_names_both_settings(self):
        for ev in (
            {"stigman_availability_nodes": False},
            {"check_stig_stigman_api": "http://127.0.0.1:%d/api" % self.port, "stigman_health_api": "", "stigman_availability_nodes": False},
        ):
            res = self.run_avail(ev)
            out = res.stdout + res.stderr
            self.assertNotEqual(res.returncode, 0, out)
            self.assertIn("Nothing to check", out)
            self.assertIn("stigman_health_api", out)
            self.assertIn("check_stig_stigman_api", out)

    def test_module_nothing_to_check_names_both_settings(self):
        argf = os.path.join(self.tmp.name, "args.json")
        with open(argf, "w", encoding="utf-8") as fh:
            json.dump({"ANSIBLE_MODULE_ARGS": {"api": "", "nodes": []}}, fh)
        boot = (
            "import runpy, sys\n"
            "args, mod = sys.argv[1:3]\n"
            "sys.argv = ['m', args]\n"
            "runpy.run_path(mod, run_name='__main__')\n"
        )
        res = subprocess.run(
            [sys.executable, "-c", boot, argf, os.path.join(REPO, "roles/stigman_health/library/site_stigman_health.py")],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        ans = json.loads(res.stdout)
        self.assertTrue(ans["failed"])
        self.assertIn("Nothing to check", ans["msg"])
        self.assertIn("stigman_health_api", ans["msg"])
        self.assertIn("check_stig_stigman_api", ans["msg"])

    def test_docs_mention_fallback(self):
        with open(os.path.join(REPO, "docs", "STIGMAN_HEALTH.md"), encoding="utf-8") as fh:
            doc = fh.read()
        self.assertIn("check_stig_stigman_api", doc)


if __name__ == "__main__":
    unittest.main(verbosity=1)
