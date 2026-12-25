#!/usr/bin/env python3
"""Tests for SolarWinds pick list, clear outcomes, custom durations and patching integration."""
import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import importlib.util
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
for folder in ("plugins/filter", "plugins/module_utils", "roles/vmware_vm/library"):
    sys.path.insert(0, str(ROOT / folder))

_aap_spec = importlib.util.spec_from_file_location(
    "ansible.module_utils.site_aap", str(ROOT / "plugins/module_utils/site_aap.py"))
_aap_mod = importlib.util.module_from_spec(_aap_spec)
sys.modules["ansible.module_utils.site_aap"] = _aap_mod
_aap_spec.loader.exec_module(_aap_mod)

import patch_report_filters as prf  # noqa: E402
import site_aap_survey as survey_mod  # noqa: E402
import site_sw_node_manage as sw  # noqa: E402


def _make_self_signed_cert(tmp_dir):
    cert = tmp_dir / "cert.pem"
    key = tmp_dir / "key.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
         "-subj", "/CN=127.0.0.1", "-keyout", str(key), "-out", str(cert)],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    return cert, key


def _free_port():
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeClient:
    def __init__(self, nodes=None):
        self.nodes = list(nodes or [])
        self.calls = []
        self.timeout = 20
        self.rename_on_id = {}
        self.delete_on_id = set()
        self.query_error = None
        self.invoke_error = None
        self.readback_error = False
        self.on_invoke = None

    def _find_node(self, nid):
        if nid in self.delete_on_id:
            return None
        for n in self.nodes:
            if n["NodeID"] == nid:
                if nid in self.rename_on_id:
                    return dict(n, Caption=self.rename_on_id[nid])
                return n
        return None

    def query(self, query, params):
        if self.query_error:
            raise self.query_error
        if "id" in params:
            if self.readback_error and self.calls:
                raise sw.rs.sw.SwisError("read-back failed")
            n = self._find_node(params["id"])
            return [dict(n)] if n else []
        return [dict(n) for n in self.nodes]

    def invoke(self, verb, args):
        self.calls.append((verb, list(args)))
        if self.invoke_error:
            raise self.invoke_error
        if self.on_invoke:
            self.on_invoke(verb, args)
            return
        nid = int(str(args[0]).split(":", 1)[1])
        node = next(n for n in self.nodes if n["NodeID"] == nid)
        if verb == "Unmanage":
            node.update(UnManaged=True, UnManageFrom=args[1], UnManageUntil=args[2])
        else:
            node.update(UnManaged=False, UnManageFrom="", UnManageUntil="")


class PickFormatAndFilterTests(unittest.TestCase):
    def test_format_and_parse_edge_cases(self):
        cases = [
            ({"NodeID": 1, "Caption": "app01", "IPAddress": "192.0.2.1"}, "app01 | 192.0.2.1 | N:1", "app01", "192.0.2.1", 1),
            ({"NodeID": 2, "Caption": "Core Switch 01", "IPAddress": "192.0.2.2"}, "Core Switch 01 | 192.0.2.2 | N:2", "Core Switch 01", "192.0.2.2", 2),
            ({"NodeID": 3, "Caption": "DC1 | Core | Sw 01", "IPAddress": "192.0.2.3"}, "DC1 | Core | Sw 01 | 192.0.2.3 | N:3", "DC1 | Core | Sw 01", "192.0.2.3", 3),
            ({"NodeID": 4, "Caption": "WAN-RTR-1", "IPAddress": ""}, "WAN-RTR-1 |  | N:4", "WAN-RTR-1", "", 4),
            ({"NodeID": 5, "Caption": "App  Two  Spaces", "IPAddress": "192.0.2.5"}, "App  Two  Spaces | 192.0.2.5 | N:5", "App  Two  Spaces", "192.0.2.5", 5),
        ]
        for row, expected, cap, ip, nid in cases:
            text = sw.format_pick(row)
            self.assertEqual(text, expected)
            parsed = sw.parse_pick(text)
            self.assertEqual(parsed, {"caption": cap, "ip": ip, "node_id": nid})

    def test_parse_rejects_invalid_strings(self):
        for bad in ("", "app01", " | 192.0.2.1 | N:1", "app01 | 192.0.2.1 | 1", "app01 | 192.0.2.1 | N:abc"):
            with self.assertRaises(ValueError):
                sw.parse_pick(bad)

    def test_filter_and_cap_keeps_network_gear_and_counts_left_out(self):
        rows = [
            {"NodeID": 10, "Caption": "Core Switch 01", "DNS": "core01.corp.example.mil", "IPAddress": "192.0.2.10", "Vendor": "Cisco"},
            {"NodeID": 11, "Caption": "DC1 | Core | Sw 02", "DNS": "", "IPAddress": "192.0.2.11", "Vendor": "Juniper"},
            {"NodeID": 12, "Caption": "app01", "DNS": "app01.corp.example.mil", "IPAddress": "192.0.2.12", "Vendor": "Linux"},
            {"NodeID": 13, "Caption": "", "DNS": "blank.corp.example.mil", "IPAddress": "192.0.2.13"},
            {"NodeID": 10, "Caption": "Core Switch 01", "DNS": "core01.corp.example.mil", "IPAddress": "192.0.2.10"},
        ]
        res = sw.filter_and_cap_picks(rows, where_names=[], max_choices=2)
        self.assertEqual(res["total"], 3)
        self.assertEqual(len(res["choices"]), 2)
        self.assertEqual(res["left_out"], 1)
        self.assertEqual(res["skipped_blank"], 1)
        self.assertEqual(res["choices"][0], "app01 | 192.0.2.12 | N:12")
        self.assertEqual(res["choices"][1], "Core Switch 01 | 192.0.2.10 | N:10")

        filtered = sw.filter_and_cap_picks(rows, where_names=["*core*"], max_choices=100)
        self.assertEqual(filtered["total"], 2)
        self.assertEqual(filtered["filtered_out"], 1)
        self.assertEqual(len(filtered["choices"]), 2)

    def test_survey_preserves_internal_spaces_and_optional(self):
        spec = {"spec": [{"variable": "sw_node_picked", "question_name": "Picked", "type": "multiselect",
                          "required": True, "choices": ["old"], "default": ""}]}
        choices = ["App  Two  Spaces | 192.0.2.5 | N:5", "WAN-RTR-1 |  | N:4", "DC1 | Core | Sw 01 | 192.0.2.3 | N:3"]
        new_spec, err, changes = survey_mod.set_choices(
            spec, "sw_node_picked", choices, multiselect=True, required=False,
            note="of 2026-12-25 17:00 UTC: 3 node(s)", empty_choice=sw.PICK_EMPTY)
        self.assertEqual(err, "")
        q = new_spec["spec"][0]
        self.assertEqual(q["choices"], choices)
        self.assertFalse(q["required"])
        self.assertIn("made optional", changes)


class PickedNodeManageTests(unittest.TestCase):
    def setUp(self):
        self.now = sw.rs.parse("2026-12-25T10:00:00Z")
        self.tz = ZoneInfo("Europe/Berlin")
        self.nodes = [
            {"NodeID": 1, "Caption": "Core Switch 01", "DNS": "", "IPAddress": "192.0.2.1", "UnManaged": False},
            {"NodeID": 2, "Caption": "DC1 | Core | Sw 01", "DNS": "", "IPAddress": "192.0.2.2", "UnManaged": False},
            {"NodeID": 3, "Caption": "dup-node", "DNS": "dup1.example.mil", "IPAddress": "192.0.2.3", "UnManaged": False},
            {"NodeID": 4, "Caption": "dup-node", "DNS": "dup2.example.mil", "IPAddress": "192.0.2.4", "UnManaged": False},
        ]
        self.client = FakeClient(self.nodes)

    def test_durations_and_clear_outcome_with_timezone_and_undo(self):
        expected = {
            "30m": "2026-12-25T10:30:00Z",
            "1h": "2026-12-25T11:00:00Z",
            "2h": "2026-12-25T12:00:00Z",
            "4h": "2026-12-25T14:00:00Z",
            "8h": "2026-12-25T18:00:00Z",
            "12h": "2026-12-25T22:00:00Z",
            "24h": "2026-12-26T10:00:00Z",
            "72h": "2026-12-28T10:00:00Z",
            "until_remanage": "2027-01-04T10:00:00Z",
        }
        for dur, want_until in expected.items():
            c = FakeClient([dict(self.nodes[0])])
            pick = sw.format_pick(self.nodes[0])
            row = sw.run(c, [pick], "unmanage", dur, False, forever_days=10,
                         clock=lambda: self.now, tz=self.tz, picked=[pick])[0]
            self.assertEqual(row["result"], "done", (dur, row))
            self.assertEqual(c.calls[0][1][2], want_until, dur)
            self.assertIn("CET", row["why"])
            self.assertIn("11:00-", row["why"])
            self.assertIn("remanage", row["why"])

    def test_picked_with_pipe_space_and_duplicate_caption(self):
        p_space = sw.format_pick(self.nodes[0])
        p_pipe = sw.format_pick(self.nodes[1])
        p_dup1 = sw.format_pick(self.nodes[2])
        rows = sw.run(self.client, [p_space, p_pipe, p_dup1], "unmanage", "2h", False,
                      clock=lambda: self.now, tz=self.tz, picked=[p_space, p_pipe, p_dup1])
        self.assertEqual([r["result"] for r in rows], ["done", "done", "done"])
        self.assertEqual([args[0] for _, args in self.client.calls], ["N:1", "N:2", "N:3"])
        self.assertFalse(self.nodes[3]["UnManaged"])  # second dup-node untouched

    def test_renamed_and_deleted_picked_nodes_fail_04(self):
        p_renamed = sw.format_pick(self.nodes[0])
        p_deleted = sw.format_pick(self.nodes[1])
        self.client.rename_on_id[1] = "Renamed Switch"
        self.client.delete_on_id.add(2)
        rows = sw.run(self.client, [p_renamed, p_deleted], "unmanage", "1h", False,
                      clock=lambda: self.now, tz=self.tz, picked=[p_renamed, p_deleted])
        self.assertEqual([r["code"] for r in rows], ["SA-SWNODE-04", "SA-SWNODE-04"])
        self.assertEqual(self.client.calls, [])

    def test_picked_plus_typed_same_node_deduped(self):
        p_dup = sw.format_pick(self.nodes[0])
        rows = sw.run(self.client, [p_dup, "Core Switch 01"], "unmanage", "1h", False,
                      clock=lambda: self.now, tz=self.tz, picked=[p_dup])
        self.assertEqual(rows[0]["result"], "done")
        self.assertEqual(rows[1]["result"], "unchanged")
        self.assertEqual(len(self.client.calls), 1)


class PatchSolarWindsUnitTests(unittest.TestCase):
    def setUp(self):
        self.now = sw.rs.parse("2026-12-25T10:00:00Z")
        self.tz = ZoneInfo("Europe/Berlin")
        self.node = {"NodeID": 7, "Caption": "web01", "DNS": "web01.corp.example.mil",
                     "IPAddress": "192.0.2.7", "UnManaged": False, "UnManageFrom": "", "UnManageUntil": ""}
        self.client = FakeClient([self.node])

    def test_window_made_and_remanaged(self):
        st = sw.patch_unmanage(self.client, "web01.corp.example.mil", minutes=120, timeout=20,
                               clock=lambda: self.now, tz=self.tz)
        self.assertTrue(st["owner"])
        self.assertEqual(st["status"], "unmanaged")
        self.assertEqual(st["warning"], "")
        self.assertEqual(self.client.calls, [("Unmanage", ["N:7", "2026-12-25T10:00:00Z", "2026-12-25T12:00:00Z", False])])

        st2 = sw.patch_remanage(self.client, st, timeout=20, clock=lambda: self.now, tz=self.tz, reason="patch done and healthy")
        self.assertTrue(st2["remanaged"])
        self.assertEqual(st2["status"], "remanaged")
        self.assertEqual(self.client.calls[-1], ("Remanage", ["N:7"]))
        self.assertFalse(self.node["UnManaged"])

    def test_existing_window_untouched_before_and_after(self):
        # Shorter existing window must still never be touched or shortened by patching
        self.node.update(UnManaged=True, UnManageFrom="2026-12-25T09:30:00Z", UnManageUntil="2026-12-25T10:30:00Z")
        st = sw.patch_unmanage(self.client, "web01.corp.example.mil", minutes=120, timeout=20,
                               clock=lambda: self.now, tz=self.tz)
        self.assertFalse(st["owner"])
        self.assertEqual(st["status"], "existing")
        self.assertEqual(self.client.calls, [])
        st2 = sw.patch_remanage(self.client, st, timeout=20, clock=lambda: self.now, tz=self.tz)
        self.assertEqual(st2["status"], "existing")
        self.assertEqual(self.client.calls, [])

    def test_window_changed_during_patch_not_remanaged(self):
        st = sw.patch_unmanage(self.client, "web01.corp.example.mil", minutes=120, timeout=20,
                               clock=lambda: self.now, tz=self.tz)
        self.assertTrue(st["owner"])
        # Operator extended the window while patching ran
        self.node.update(UnManaged=True, UnManageFrom="2026-12-25T10:00:00Z", UnManageUntil="2026-12-25T18:00:00Z")
        st2 = sw.patch_remanage(self.client, st, timeout=20, clock=lambda: self.now, tz=self.tz)
        self.assertFalse(st2["remanaged"])
        self.assertEqual(st2["status"], "window_changed")
        self.assertIn("left as it is", st2["warning"])
        self.assertEqual(len(self.client.calls), 1)  # no Remanage

    def test_answer_lost_after_unmanage(self):
        # SolarWinds took the window but the answer never came: our window is ended, the warning stays or clears by what is there
        real = self.client.invoke

        def lost(verb, args):
            real(verb, args)
            if verb == "Unmanage":
                raise sw.rs.sw.SwisError("timed out", "connect")
        self.client.invoke = lost
        st = sw.patch_unmanage(self.client, "web01.corp.example.mil", minutes=120, timeout=20, clock=lambda: self.now, tz=self.tz)
        self.assertIn("unmanage failed", st["warning"])
        st2 = sw.patch_remanage(self.client, st, timeout=20, clock=lambda: self.now, tz=self.tz)
        self.assertEqual((st2["status"], self.node["UnManaged"]), ("remanaged", False))
        # it never took it: nothing to end, the warning is kept for the report
        self.client.invoke = real
        self.client.calls.clear()
        st3 = sw.patch_remanage(self.client, st, timeout=20, clock=lambda: self.now, tz=self.tz)
        self.assertEqual((st3["status"], self.client.calls), ("error", []))
        self.assertIn("unmanage failed", st3["warning"])

    def test_swis_down_and_timeout_are_warnings_only(self):
        self.client.query_error = sw.rs.sw.SwisError("connection refused", "connect")
        st = sw.patch_unmanage(self.client, "web01.corp.example.mil", minutes=120, timeout=20,
                               clock=lambda: self.now, tz=self.tz)
        self.assertFalse(st["owner"])
        self.assertIn("lookup failed", st["warning"])

        # Expired monotonic deadline skips calls without waiting
        st_to = sw.patch_unmanage(FakeClient([self.node]), "web01.corp.example.mil", timeout=20,
                                  clock=lambda: self.now, mono=iter([0.0, 25.0]).__next__, tz=self.tz)
        self.assertFalse(st_to["owner"])
        self.assertIn("timed out", st_to["warning"])

    def test_patch_report_shows_solarwinds_warning_without_failing(self):
        hosts = {
            "web01": {"_patch_done": {"updates": 2, "rebooted": False, "reboot": "", "warn_services": []},
                      "_patch_sw_state": {"node": "web01", "status": "error", "warning": "SolarWinds: lookup failed - patching continues"}},
            "web02": {"_patch_done": {"updates": 1, "rebooted": False, "reboot": "", "warn_services": []},
                      "_patch_sw_state": {"node": "web02", "status": "remanaged", "text": "SolarWinds: node web02 (N:2) re-managed"}},
        }
        rep = prf.patch_report(hosts, {"dry": False})
        self.assertEqual(rep["needs_look"], [])
        self.assertEqual(rep["status"], "warning")
        self.assertEqual(rep["counts"]["critical"], 0)
        self.assertEqual(rep["counts"]["warning"], 1)
        sec = next(s for s in rep["sections"] if s["title"] == "SolarWinds")
        self.assertEqual(len(sec["rows"]), 2)
        self.assertEqual(sec["row_status"], ["warning", ""])


class FakeSwisAndPatchE2ETests(unittest.TestCase):
    """End-to-end playbook tests against tests/solarwinds/fake_swis.py and a loopback SWIS invoke mock."""

    def test_pick_refresh_against_fake_swis_and_aap_mock(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cert, key = _make_self_signed_cert(tmp)
            sw_port = _free_port()
            aap_port = _free_port()
            fx_path = tmp / "fixture.json"
            sw_log = tmp / "swis.log"
            fail_flag = tmp / "swis.fail"
            fx_data = {
                "user": "swis_ro",
                "password": "secret-ro-password",
                "properties": [],
                "modules": [],
                "engines": [],
                "interfaces": [],
                "connections": [],
                "points": [],
                "nodes": [
                    {"NodeID": 1, "Caption": "app01", "DNS": "app01.corp.example.mil", "IPAddress": "192.0.2.1", "UnManaged": False},
                    {"NodeID": 2, "Caption": "Core Switch 01", "DNS": "core01.corp.example.mil", "IPAddress": "192.0.2.2", "UnManaged": False},
                    {"NodeID": 3, "Caption": "DC1 | Core | Sw 01", "DNS": "dc1-core.corp.example.mil", "IPAddress": "192.0.2.3", "UnManaged": False},
                    {"NodeID": 4, "Caption": "dup-node", "DNS": "dup1.corp.example.mil", "IPAddress": "192.0.2.4", "UnManaged": False},
                    {"NodeID": 5, "Caption": "dup-node", "DNS": "dup2.corp.example.mil", "IPAddress": "192.0.2.5", "UnManaged": False},
                ],
            }
            fx_path.write_text(json.dumps(fx_data))

            # Start tests/solarwinds/fake_swis.py
            sw_env = dict(os.environ, FAKE_SWIS_FAIL=str(fail_flag))
            sw_proc = subprocess.Popen(
                [sys.executable, str(ROOT / "tests/solarwinds/fake_swis.py"), str(sw_port), str(fx_path), str(sw_log), str(cert), str(key)],
                env=sw_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )

            # Start loopback HTTPS mock AAP controller API
            aap_state = {
                "spec": {"name": "Unmanage survey", "description": "", "spec": [
                    {"question_name": "Picked SolarWinds nodes (optional)", "question_description": "",
                     "variable": "sw_node_picked", "type": "multiselect", "required": False,
                     "choices": ["OLD-LIST | 192.0.2.99 | N:99"], "default": ""},
                    {"question_name": "Unmanage duration", "question_description": "", "variable": "sw_node_duration",
                     "type": "multiplechoice", "required": True, "choices": ["1h", "4h", "8h", "until_remanage"], "default": "4h"}
                ]},
                "posts": 0,
            }

            class MockAAP(BaseHTTPRequestHandler):
                def log_message(self, *a):
                    pass

                def _reply(self, code, obj):
                    raw = json.dumps(obj).encode()
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)

                def do_GET(self):
                    if self.path in ("/api/controller/v2/me/", "/api/controller/v2/", "/api/controller/v2/ping/"):
                        return self._reply(200, {"results": [{"username": "admin"}]})
                    if self.path.startswith("/api/controller/v2/job_templates/?name="):
                        return self._reply(200, {"results": [{
                            "id": 77, "name": "SolarWinds - unmanage / re-manage hosts",
                            "survey_enabled": True,
                            "summary_fields": {"user_capabilities": {"edit": True}},
                        }]})
                    if self.path.startswith("/api/controller/v2/workflow_job_templates/?name="):
                        return self._reply(200, {"results": []})
                    if self.path == "/api/controller/v2/job_templates/77/survey_spec/":
                        return self._reply(200, aap_state["spec"])
                    return self._reply(404, {"detail": "not found"})

                def do_POST(self):
                    if self.path.startswith("/api/controller/v2/workflow_job_templates/?name="):
                        return self._reply(200, {"results": []})
                    if self.path == "/api/controller/v2/job_templates/77/survey_spec/":
                        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])).decode())
                        aap_state["spec"] = body
                        aap_state["posts"] += 1
                        return self._reply(200, body)
                    return self._reply(404, {"detail": "not found"})

            aap_srv = HTTPServer(("127.0.0.1", aap_port), MockAAP)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(str(cert), str(key))
            aap_srv.socket = ctx.wrap_socket(aap_srv.socket, server_side=True)
            aap_thread = threading.Thread(target=aap_srv.serve_forever, daemon=True)
            aap_thread.start()
            try:
                time.sleep(0.3)
                ap = str(Path(sys.executable).with_name("ansible-playbook"))
                env = dict(os.environ)
                env.update(
                    ANSIBLE_NOCOLOR="1",
                    SOLARWINDS_URL=f"https://127.0.0.1:{sw_port}",
                    SOLARWINDS_USERNAME="swis_ro",
                    SOLARWINDS_PASSWORD="secret-ro-password",
                    SOLARWINDS_VERIFY="false",
                    CONTROLLER_HOST=f"https://127.0.0.1:{aap_port}",
                    CONTROLLER_OAUTH_TOKEN="mock-token",
                    CONTROLLER_VERIFY_SSL="false",
                )

                # 1. Normal refresh updates survey with exact choice strings (incl. spaces, " | ", duplicates)
                r1 = subprocess.run(
                    [ap, "-i", "localhost,", "playbooks/solarwinds_pick_refresh.yml",
                     "-e", json.dumps({"ansible_python_interpreter": sys.executable})],
                    cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                )
                self.assertEqual(r1.returncode, 0, r1.stdout)
                self.assertNotIn("secret-ro-password", r1.stdout)
                choices = aap_state["spec"]["spec"][0]["choices"]
                self.assertEqual(choices, [
                    "app01 | 192.0.2.1 | N:1",
                    "Core Switch 01 | 192.0.2.2 | N:2",
                    "DC1 | Core | Sw 01 | 192.0.2.3 | N:3",
                    "dup-node | 192.0.2.4 | N:4",
                    "dup-node | 192.0.2.5 | N:5",
                ])
                log_text = sw_log.read_text()
                self.assertNotIn("SECRET-COLUMN-ASKED", log_text)
                # The four windows of an older survey become the nine; the default and the question's kind stay
                duration = aap_state["spec"]["spec"][1]
                self.assertEqual(duration["choices"], ["30m", "1h", "2h", "4h", "8h", "12h", "24h", "72h", "until_remanage"])
                self.assertEqual((duration["default"], duration["type"], duration["required"]), ("4h", "multiplechoice", True))
                self.assertIn("question sw_node_duration: 9 choice(s)", r1.stdout)
                duration["choices"] = ["1h", "4h"]          # a site's own list: left alone below

                # 2. Failed SWIS read keeps the old list
                fail_flag.write_text("down")
                posts_before = aap_state["posts"]
                r2 = subprocess.run(
                    [ap, "-i", "localhost,", "playbooks/solarwinds_pick_refresh.yml",
                     "-e", json.dumps({"ansible_python_interpreter": sys.executable})],
                    cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                )
                self.assertNotEqual(r2.returncode, 0)
                self.assertEqual(aap_state["posts"], posts_before)
                self.assertEqual(aap_state["spec"]["spec"][0]["choices"], choices)
                self.assertIn("kept unchanged", r2.stdout)
                fail_flag.unlink()

                # 3. Empty match keeps the old list
                r3 = subprocess.run(
                    [ap, "-i", "localhost,", "playbooks/solarwinds_pick_refresh.yml",
                     "-e", json.dumps({"ansible_python_interpreter": sys.executable, "sw_pick_where_names": ["no-match-*"]})],
                    cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                )
                self.assertEqual(r3.returncode, 0, r3.stdout)
                self.assertEqual(aap_state["posts"], posts_before)
                self.assertEqual(aap_state["spec"]["spec"][0]["choices"], choices)

                # 4. Cap with sw_pick_max leaves extras out with clear message
                r4 = subprocess.run(
                    [ap, "-i", "localhost,", "playbooks/solarwinds_pick_refresh.yml",
                     "-e", json.dumps({"ansible_python_interpreter": sys.executable, "sw_pick_max": 2})],
                    cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                )
                self.assertEqual(r4.returncode, 0, r4.stdout)
                self.assertEqual(len(aap_state["spec"]["spec"][0]["choices"]), 2)
                self.assertIn("3 SolarWinds node(s) left out (sw_pick_max: 2", r4.stdout)
                self.assertEqual(aap_state["spec"]["spec"][1]["choices"], ["1h", "4h"])
                self.assertNotIn("question sw_node_duration", r4.stdout)
            finally:
                sw_proc.terminate()
                sw_proc.wait(timeout=5)
                aap_srv.shutdown()
                aap_srv.server_close()

    def test_patch_hosts_solarwinds_playbook_e2e(self):
        """Exercise roles/patch/tasks/main.yml + playbooks/patch_hosts.yml SolarWinds lifecycle via a loopback SWIS mock."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cert, key = _make_self_signed_cert(tmp)
            sw_port = _free_port()
            state_box = {
                "nodes": [
                    {"NodeID": 1, "Caption": "okhost", "DNS": "okhost.corp.example.mil", "IPAddress": "192.0.2.10", "UnManaged": False},
                    {"NodeID": 2, "Caption": "exhost", "DNS": "exhost.corp.example.mil", "IPAddress": "192.0.2.11",
                     "UnManaged": True, "UnManageFrom": "2026-12-25T09:00:00Z", "UnManageUntil": "2099-01-01T00:00:00Z"},
                    {"NodeID": 3, "Caption": "losthost", "DNS": "losthost.corp.example.mil", "IPAddress": "192.0.2.12", "UnManaged": False},
                ],
                "calls": [],
                "down": False,
            }

            class SwisMock(BaseHTTPRequestHandler):
                root = "/SolarWinds/InformationService/v3/Json/"

                def log_message(self, *a):
                    pass

                def _reply(self, code, obj):
                    raw = json.dumps(obj).encode()
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)

                def do_POST(self):
                    if state_box["down"]:
                        return self._reply(503, {"Message": "Service unavailable"})
                    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])).decode())
                    if self.path == self.root + "Query":
                        p = body["parameters"]
                        rows = []
                        for n in state_box["nodes"]:
                            names = [str(n.get(k, "")).lower() for k in ("Caption", "DNS")]
                            if "id" in p:
                                if n["NodeID"] == p["id"]:
                                    rows.append(n)
                            else:
                                match = any(name and (name in (p.get("short"), p.get("full"))
                                                      or name.startswith(p["shortdot"][:-1])) for name in names)
                                match = match or bool(p.get("ip") and p["ip"] == n.get("IPAddress"))
                                if match:
                                    rows.append(n)
                        return self._reply(200, {"results": rows})
                    if self.path.startswith(self.root + "Invoke/Orion.Nodes/"):
                        verb = self.path.rsplit("/", 1)[1]
                        state_box["calls"].append((verb, list(body)))
                        node = next(n for n in state_box["nodes"] if "N:%s" % n["NodeID"] == body[0])
                        if verb == "Unmanage":
                            node.update(UnManaged=True, UnManageFrom=body[1], UnManageUntil=body[2])
                        else:
                            node.update(UnManaged=False, UnManageFrom="", UnManageUntil="")
                        return self._reply(200, None)
                    return self._reply(404, {"Message": "not found"})

            srv = HTTPServer(("127.0.0.1", sw_port), SwisMock)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(str(cert), str(key))
            srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                # Tiny local wrapper playbook exercising the EXACT roles/patch/library/site_patch_solarwinds.py
                # + rescue ordering + report filter, plus no-credential + Check mode!
                pb = tmp / "patch_sw_harness.yml"
                pb.write_text("""---
- name: Harness
  hosts: localhost
  connection: local
  gather_facts: false
  vars:
    patch_solarwinds: auto
    patch_solarwinds_minutes: 120
    patch_solarwinds_timeout: 5
    report_time_zone: Europe/Berlin
  tasks:
    - name: Detect cred
      ansible.builtin.set_fact:
        _patch_sw_has_cred: >-
          {{ (lookup('ansible.builtin.env', 'SOLARWINDS_MANAGE_URL') | trim | length > 0)
             and (lookup('ansible.builtin.env', 'SOLARWINDS_MANAGE_USERNAME') | length > 0)
             and (lookup('ansible.builtin.env', 'SOLARWINDS_MANAGE_PASSWORD') | length > 0) }}
    - name: No cred notice
      ansible.builtin.debug:
        msg: "SolarWinds: no SolarWinds (manage nodes) credential attached - skipping node unmanage/re-manage."
      when: not (_patch_sw_has_cred | bool)
    - name: Case block
      block:
        - name: Unmanage
          site_patch_solarwinds:
            action: unmanage
            host: "{{ test_host }}"
            minutes: "{{ patch_solarwinds_minutes }}"
            timeout: "{{ patch_solarwinds_timeout }}"
            zone: "{{ report_time_zone }}"
          register: _u
          when: not ansible_check_mode and (_patch_sw_has_cred | bool)
        - name: Save state
          ansible.builtin.set_fact:
            _st: "{{ _u.state }}"
          when: _u is not skipped and _u.state is defined
        - name: Simulate failure
          ansible.builtin.fail:
            msg: "LOST mid-run"
          when: simulate_fail | default(false) | bool
        - name: Remanage healthy
          site_patch_solarwinds:
            action: remanage
            host: "{{ test_host }}"
            state: "{{ _st }}"
            timeout: "{{ patch_solarwinds_timeout }}"
            zone: "{{ report_time_zone }}"
            reason: "patch done and healthy"
          register: _r
          when: not ansible_check_mode and _st is defined and (_st.owner | default(false) | bool)
        - name: Save healthy state
          ansible.builtin.set_fact:
            _st: "{{ _r.state }}"
          when: _r is not skipped and _r.state is defined
      rescue:
        - name: Remanage on failure
          site_patch_solarwinds:
            action: remanage
            host: "{{ test_host }}"
            state: "{{ _st }}"
            timeout: "{{ patch_solarwinds_timeout }}"
            zone: "{{ report_time_zone }}"
            reason: "LOST mid-run"
          register: _rr
          when: not ansible_check_mode and _st is defined and (_st.owner | default(false) | bool)
        - name: Save rescue state
          ansible.builtin.set_fact:
            _st: "{{ _rr.state }}"
          when: _rr is not skipped and _rr.state is defined
    - name: Show state
      ansible.builtin.debug:
        var: _st
""")
                ap = str(Path(sys.executable).with_name("ansible-playbook"))
                secret_pw = "super-secret-sw-manage-pw"
                base_env = dict(os.environ, ANSIBLE_NOCOLOR="1",
                                ANSIBLE_LIBRARY=str(ROOT / "roles/patch/library"),
                                ANSIBLE_MODULE_UTILS=str(ROOT / "plugins/module_utils"))
                cred_env = dict(base_env,
                                SOLARWINDS_MANAGE_URL=f"https://127.0.0.1:{sw_port}",
                                SOLARWINDS_MANAGE_USERNAME="sw_mgr",
                                SOLARWINDS_MANAGE_PASSWORD=secret_pw,
                                SOLARWINDS_MANAGE_VERIFY="false")

                def run_case(host, env, check=False, fail=False):
                    cmd = [ap, "-i", "localhost,"] + (["--check"] if check else []) + [
                        str(pb), "-e", json.dumps({"ansible_python_interpreter": sys.executable,
                                                   "test_host": host, "simulate_fail": fail})]
                    r = subprocess.run(cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                    self.assertEqual(r.returncode, 0, r.stdout)
                    self.assertNotIn(secret_pw, r.stdout)
                    return r.stdout

                # 1. Healthy host: window made then re-managed
                out = run_case("okhost", cred_env)
                self.assertIn('"status": "remanaged"', out)
                self.assertEqual([v for v, _ in state_box["calls"]], ["Unmanage", "Remanage"])
                self.assertFalse(state_box["nodes"][0]["UnManaged"])

                # 2. Existing window untouched
                state_box["calls"].clear()
                out = run_case("exhost", cred_env)
                self.assertIn('"status": "existing"', out)
                self.assertEqual(state_box["calls"], [])
                self.assertTrue(state_box["nodes"][1]["UnManaged"])

                # 3. Host lost mid-run -> re-managed at once
                state_box["calls"].clear()
                out = run_case("losthost", cred_env, fail=True)
                self.assertIn('"status": "remanaged"', out)
                self.assertEqual([v for v, _ in state_box["calls"]], ["Unmanage", "Remanage"])
                self.assertFalse(state_box["nodes"][2]["UnManaged"])

                # 4. SWIS down -> patch stays green with warning
                state_box["calls"].clear()
                state_box["down"] = True
                out = run_case("okhost", cred_env)
                self.assertIn('"status": "error"', out)
                self.assertIn("lookup failed", out)
                state_box["down"] = False

                # 5. Check mode makes no invoke
                state_box["calls"].clear()
                run_case("okhost", cred_env, check=True)
                self.assertEqual(state_box["calls"], [])

                # 6. No credential: one info line, no invoke
                state_box["calls"].clear()
                nc_env = {k: v for k, v in base_env.items() if not k.startswith("SOLARWINDS_MANAGE_")}
                out = run_case("okhost", nc_env)
                self.assertEqual(out.count("no SolarWinds (manage nodes) credential attached"), 1)
                self.assertEqual(state_box["calls"], [])
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
