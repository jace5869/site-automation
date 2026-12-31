#!/usr/bin/env python3
"""Server-side unit and HTTP tests for 1.208.0 VM resize portal integration."""
import datetime as dt
import html
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
for p in (
    ROOT / "plugins" / "module_utils",
    ROOT / "plugins" / "filter",
    ROOT / "roles" / "vmware_vm" / "module_utils",
    ROOT / "roles" / "site_portal_stack" / "files",
    ROOT / "tests",
):
    sys.path.insert(0, str(p))

import ops_resize  # noqa: E402
import site_portal as sp  # noqa: E402
import site_vm_rightsize_db as rs_db  # noqa: E402
import site_vm_resize as job_resize  # noqa: E402
import vmware_rightsize_filters as rs_filters  # noqa: E402
from test_vm_rightsize_tab import SqliteRightsizeConn, _make_vm  # noqa: E402

VC_A = "11111111-1111-4111-8111-111111111111"
VC_B = "22222222-2222-4222-8222-222222222222"
RUN_ID = "33333333-3333-4333-8333-333333333333"
VM_1 = "aaaa1111-1111-4111-8111-111111111111"
VM_2 = "aaaa2222-2222-4222-8222-222222222222"
VM_3 = "aaaa3333-3333-4333-8333-333333333333"
VM_4 = "aaaa4444-4444-4444-8444-444444444444"
ADMIN_CN = "ADMIN.ALICE.A.9999000001"
RUNNER_CN = "RUNNER.BOB.B.9999000002"
VIEWER_CN = "VIEWER.CAROL.C.9999000003"
PROXY_SECRET = "test-secret"


def _policy(**over):
    pol = ops_resize.policy_from_env({})
    pol.update(over)
    return pol


def _rec(name="app01", vc_uuid=VC_A, vm_uuid=VM_1, run_id=RUN_ID, **over):
    now_utc = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - dt.timedelta(hours=2)
    base = {
        "vc_uuid": vc_uuid,
        "vm_key": vm_uuid,
        "vm_uuid": vm_uuid,
        "vm_moref": "vm-101",
        "vcenter": "sitea-vc01.corp.example.mil",
        "cluster": "cl-a",
        "name": name,
        "guest_os": "Red Hat Enterprise Linux 9 (64-bit)",
        "windows": 0,
        "next_step": "back",
        "limited": 0,
        "taken_back": 0,
        "cpus_now": 8,
        "cpus_suggested": 4,
        "cpus_held": None,
        "mem_gb_now": 32.0,
        "mem_gb_suggested": 16.0,
        "mem_gb_held": None,
        "cpu_limit_mhz": None,
        "cpu_hot_add": 1,
        "mem_hot_add": 1,
        "check_guest": 0,
        "run_id": run_id,
        "run_at": now_utc,
    }
    base.update(over)
    return base


class PureOpsResizeTests(unittest.TestCase):
    def test_codes_40_to_59_all_defined(self):
        for n in range(40, 60):
            code = "SA-RESIZE-%02d" % n
            self.assertIn(code, ops_resize.CODE_TEXT, code)
            self.assertTrue(ops_resize.CODE_TEXT[code].strip())
        for n in range(1, 40):
            code = "SA-RESIZE-%02d" % n
            self.assertIn(code, ops_resize.JOB_CODE_FIX, code)

    def test_resize_enabled_flag_defaults_off(self):
        self.assertFalse(ops_resize.policy_from_env({})["enabled"])
        self.assertFalse(ops_resize.policy_from_env({"PORTAL_VM_RESIZE_ENABLED": "0"})["enabled"])
        self.assertFalse(ops_resize.policy_from_env({"PORTAL_VM_RESIZE_ENABLED": "False"})["enabled"])
        self.assertTrue(ops_resize.policy_from_env({"PORTAL_VM_RESIZE_ENABLED": "True"})["enabled"])
        self.assertTrue(ops_resize.policy_from_env({"PORTAL_VM_RESIZE_ENABLED": "1"})["enabled"])

    def test_reason_validation(self):
        ok, err = ops_resize.check_reason("Give back unused capacity")
        self.assertEqual((ok, err), ("Give back unused capacity", None))
        for bad in ("", "abcd", "x" * 201, "hi\nthere", "hi\x00there", "bad {{ x }}", "bad {% if 1 %}", "bad {# c #}",
                    "bad \uff5b\uff5b x", "bad \u200b{\u200b{ x", "end }}", 123, None):
            val, err = ops_resize.check_reason(bad)
            self.assertIsNone(val, repr(bad))
            self.assertEqual(err[0], "SA-RESIZE-44", repr(bad))

    def test_parse_query_strict(self):
        kind, val, err = ops_resize.parse_query("ids=%s:%s,%s:%s" % (VC_A, VM_1, VC_A, VM_2))
        self.assertEqual((kind, err, len(val)), ("ids", None, 2))
        kind, val, err = ops_resize.parse_query("restore=142")
        self.assertEqual((kind, val, err), ("restore", 142, None))
        for bad in ("", "ids=", "ids=a&ids=b", "restore=0", "restore=abc", "restore=12&ids=a",
                    "foo=bar", "ids=a\x00b", "ids=" + ",".join("id%d" % i for i in range(51))):
            k, v, e = ops_resize.parse_query(bad)
            self.assertIsNotNone(e, bad)
            self.assertIn(e[1]["code"], ("SA-RESIZE-43", "SA-RESIZE-45"), bad)

    def test_options_and_rule_h(self):
        # Cut 8 -> 4 vCPU, floor 2
        opts = ops_resize.cpu_options(8, 4, None, 2)
        self.assertEqual(opts, [4, 6, 8])
        # Large cut 64 -> 32 capped at 12 options and keeps now + sug
        opts64 = ops_resize.cpu_options(64, 32, None, 2)
        self.assertLessEqual(len(opts64), 12)
        self.assertIn(32, opts64)
        self.assertIn(64, opts64)
        # Grow 4 -> 8
        self.assertEqual(ops_resize.cpu_options(4, 8, None, 2), [4, 6, 8])
        self.assertEqual(ops_resize.cpu_options(9, 5), [5, 6, 8, 9])
        self.assertEqual(ops_resize.cpu_options(5, 7), [5, 6, 7, 8, 10])
        self.assertFalse(ops_resize.validate_target_size(_rec(), 5, 32768, _policy())[0])
        self.assertTrue(ops_resize.validate_target_size(_rec(cpus_suggested=5), 5, 32768, _policy())[0])
        # Held locks to [now]
        self.assertEqual(ops_resize.cpu_options(8, 4, 4, 2), [8])
        # Memory cut 32 GB -> 16 GB, floor 4 GB (Windows)
        mopts = ops_resize.mem_options_mb(32768, 16384, None, 4.0)
        self.assertLessEqual(len(mopts), 12)
        self.assertIn(16384, mopts)
        self.assertIn(32768, mopts)
        self.assertTrue(all(x % 1024 == 0 for x in mopts))
        # Windows floor blocks 2 GB cut
        mwin = ops_resize.mem_options_mb(6144, 4096, None, 4.0)
        self.assertNotIn(2048, mwin)
        self.assertIn(4096, mwin)
        self.assertIn(6144, mwin)
        # Validate target sizes
        pol = _policy()
        r = _rec()
        self.assertTrue(ops_resize.validate_target_size(r, 4, 16384, pol)[0])
        self.assertTrue(ops_resize.validate_target_size(r, 8, 16384, pol)[0])  # one resource unchanged OK
        self.assertFalse(ops_resize.validate_target_size(r, 8, 32768, pol)[0])  # both unchanged
        self.assertFalse(ops_resize.validate_target_size(r, True, 16384, pol)[0])  # bool != int
        self.assertFalse(ops_resize.validate_target_size(r, 12, 32768, pol)[0])  # wrong direction
        self.assertFalse(ops_resize.validate_target_size(r, 2, 32768, pol)[0])  # cut > half
        self.assertFalse(ops_resize.validate_target_size(r, 8, 16896, pol)[0])  # not whole GB
        self.assertFalse(ops_resize.validate_target_size(_rec(cpus_held=4), 4, 32768, pol)[0])  # held
        # Windows mem floor
        rw = _rec(windows=1, cpus_now=4, cpus_suggested=4, mem_gb_now=6.0, mem_gb_suggested=4.0)
        self.assertFalse(ops_resize.validate_target_size(rw, 4, 3072, pol)[0])
        self.assertTrue(ops_resize.validate_target_size(rw, 4, 4096, pol)[0])

    def test_size_floors_and_limits(self):
        def eligible(row, **policy):
            return ops_resize.check_row_eligibility(row, now_ts=time.time(), hide_mode="",
                                                    policy=_policy(**policy), allowed_vcs_cf={VC_A})

        for row, reason in ((_rec(mem_gb_now=1, mem_gb_suggested=2, next_step="add"), "2 GB"),
                            (_rec(cpu_limit_mhz=10000), "CPU limit"), (_rec(cpu_limit_mhz=0), "CPU limit")):
            with self.subTest(reason=reason):
                ok, code, why, _, options = eligible(row)
                self.assertEqual((ok, code, options), (False, "SA-RESIZE-50", {}))
                self.assertIn(reason, why)
        self.assertTrue(eligible(_rec(cpu_limit_mhz=-1))[0])
        self.assertEqual(ops_resize.mem_options_mb(1024, 2048), [])
        row = _rec(mem_gb_now=4, mem_gb_suggested=2)
        self.assertFalse(ops_resize.validate_target_size(row, 4, 2048, _policy(min_mem_gb=2.0004))[0])
        self.assertNotIn(2048, eligible(row, min_mem_gb=2.0004)[4]["mem_options_mb"])
        row["guest_os"] = "Win2019srv64Guest"
        self.assertEqual(eligible(row)[4]["mem_options_mb"], [4096])
        self.assertFalse(ops_resize.validate_target_size(row, 4, 3072, _policy())[0])

    def test_resize_playbooks_and_requester_documentation(self):
        for playbook in (ops_resize.CHECK_PLAYBOOK, ops_resize.APPLY_PLAYBOOK):
            with self.subTest(playbook=playbook):
                self.assertIn(playbook, sp.LOCAL_ONLY_PLAYBOOKS)
        self.assertIn("vm_resize_plan.requested_by", (ROOT / "docs/SITE_PORTAL.md").read_text())

    def test_mode_preview(self):
        self.assertEqual(ops_resize.mode_preview(4, 16384, 8, 16384, "Powered On", True, False)["kind"], "live")
        self.assertEqual(ops_resize.mode_preview(4, 16384, 8, 16384, "poweredOn", False, True)["kind"], "shutdown")
        self.assertEqual(ops_resize.mode_preview(8, 32768, 4, 32768, "Powered On", True, True)["kind"], "shutdown")
        self.assertEqual(ops_resize.mode_preview(8, 32768, 4, 32768, "Powered Off", False, False)["kind"], "offline")
        self.assertEqual(ops_resize.mode_preview(4, 16384, 8, 16384, "poweredOn", None, True)["kind"], "check")
        self.assertEqual(ops_resize.mode_preview(4, 16384, 8, 16384, "", True, True)["kind"], "check")
        self.assertEqual(ops_resize.mode_preview(4, 16384, 8, 16384, "Unknown", True, True)["kind"], "check")

    def test_eligibility_refusals(self):
        now_ts = time.time()
        pol = _policy(protected=["guard*"], exclude=["excl-*"], partner_groups=[["app01", "app02"]])
        # Valid
        ok, code, _, _, opts = ops_resize.check_row_eligibility(_rec(), now_ts=now_ts, hide_mode="", policy=pol, allowed_vcs_cf={VC_A})
        self.assertTrue(ok)
        self.assertEqual(code, "")
        self.assertEqual(opts["default_cpu"], 4)
        # 47: bad UUID / run_id
        self.assertEqual(ops_resize.check_row_eligibility(_rec(run_id="bad"), now_ts=now_ts, hide_mode="", policy=pol, allowed_vcs_cf={VC_A})[1], "SA-RESIZE-47")
        # 52: vCenter not allowed
        self.assertEqual(ops_resize.check_row_eligibility(_rec(vc_uuid=VC_B), now_ts=now_ts, hide_mode="", policy=pol, allowed_vcs_cf={VC_A})[1], "SA-RESIZE-52")
        # 48: hidden / ignored
        self.assertEqual(ops_resize.check_row_eligibility(_rec(), now_ts=now_ts, hide_mode="hide", policy=pol, allowed_vcs_cf={VC_A})[1], "SA-RESIZE-48")
        self.assertEqual(ops_resize.check_row_eligibility(_rec(), now_ts=now_ts, hide_mode="ignore", policy=pol, allowed_vcs_cf={VC_A})[1], "SA-RESIZE-48")
        # 49: protected / excluded / appliance
        self.assertEqual(ops_resize.check_row_eligibility(_rec(name="guard01"), now_ts=now_ts, hide_mode="", policy=pol, allowed_vcs_cf={VC_A})[1], "SA-RESIZE-49")
        self.assertEqual(ops_resize.check_row_eligibility(_rec(name="excl-01"), now_ts=now_ts, hide_mode="", policy=pol, allowed_vcs_cf={VC_A})[1], "SA-RESIZE-49")
        self.assertEqual(ops_resize.check_row_eligibility(_rec(name="vcsa01.corp.example.mil"), now_ts=now_ts, hide_mode="", policy=pol, allowed_vcs_cf={VC_A})[1], "SA-RESIZE-49")
        # 50: bad lane / limited / taken_back
        for bad_kw in ({"next_step": "check"}, {"next_step": "held"}, {"next_step": "wait"}, {"next_step": "none"},
                       {"limited": 1}, {"taken_back": 1}):
            self.assertEqual(ops_resize.check_row_eligibility(_rec(**bad_kw), now_ts=now_ts, hide_mode="", policy=pol, allowed_vcs_cf={VC_A})[1], "SA-RESIZE-50", bad_kw)
        # 51: older than 36h or future
        old = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - dt.timedelta(hours=37)
        fut = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) + dt.timedelta(hours=2)
        self.assertEqual(ops_resize.check_row_eligibility(_rec(run_at=old), now_ts=now_ts, hide_mode="", policy=pol, allowed_vcs_cf={VC_A})[1], "SA-RESIZE-51")
        self.assertEqual(ops_resize.check_row_eligibility(_rec(run_at=fut), now_ts=now_ts, hide_mode="", policy=pol, allowed_vcs_cf={VC_A})[1], "SA-RESIZE-51")

    def test_partner_conflict_in_form_and_payload(self):
        r1 = _rec("app01", vm_uuid=VM_1)
        r2 = _rec("app02", vm_uuid=VM_2)
        rows = {VM_1: r1, VM_2: r2}
        pol = _policy(partner_groups=[["app01", "app02"]])
        model = ops_resize.build_form_model(
            ["%s:%s" % (VC_A, VM_1), "%s:%s" % (VC_A, VM_2)],
            read_raw_vm_fn=lambda vc, k: rows.get(k),
            now_ts=time.time(), hide_choices={}, live_doc={}, policy=pol, allowed_vcs_cf={VC_A},
        )
        self.assertEqual(len(model["vms"]), 1)
        self.assertEqual(len(model["refused"]), 1)
        self.assertEqual(model["refused"][0]["code"], "SA-RESIZE-53")
        self.assertFalse(model["partner_warning"])

        code, req_json, err = ops_resize.build_launch_payload(
            {"reason": "Partner test run", "vms": [
                {"id": "%s:%s" % (VC_A, VM_1), "new_cpu": 4, "new_memory_mb": 16384},
                {"id": "%s:%s" % (VC_A, VM_2), "new_cpu": 4, "new_memory_mb": 16384},
            ]},
            read_raw_vm_fn=lambda vc, k: rows.get(k),
            restore_model_fn=lambda _: (404, {}),
            now_ts=time.time(), hide_choices={}, live_doc={}, policy=pol, allowed_vcs_cf={VC_A},
        )
        self.assertEqual((code, req_json, err["code"]), (409, None, "SA-RESIZE-53"))

    def test_log_line_parser_skips_junk_and_caps(self):
        good = {
            "vc_uuid": VC_A, "vm_uuid": VM_1, "name": "app01<script>", "vcenter": "vc-a",
            "old_cpu": 8, "old_memory_mb": 32768, "new_cpu": 4, "new_memory_mb": 16384,
            "final_cpu": 4, "final_memory_mb": 16384, "mode": "shutdown",
            "outcome": "changed", "code": "", "why": "ok\nline2", "minutes": 2.5,
        }
        dup = '{"vc_uuid":"%s","vm_uuid":"%s","outcome":"changed","outcome":"failed"}' % (VC_A, VM_2)
        lines = [
            "TASK [something]",
            "SA-RESIZE-RESULT not-json",
            "SA-RESIZE-RESULT " + dup,
            "SA-RESIZE-RESULT " + json.dumps(dict(good, vc_uuid="bad")),
            "SA-RESIZE-RESULT " + json.dumps(dict(good, old_cpu=True)),
            "SA-RESIZE-RESULT " + json.dumps(dict(good, outcome="bogus")),
            "SA-RESIZE-RESULT " + json.dumps(good),
            "SA-RESIZE-RESULT " + ("x" * 5000),
            "prefix SA-RESIZE-RESULT " + json.dumps(dict(good, vm_uuid=VM_2, outcome="skipped", code="SA-RESIZE-26", why="drifted")),
        ]
        parsed = ops_resize.parse_result_log_lines(lines)
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]["outcome"], "changed")
        self.assertEqual(parsed[0]["why"], "ok line2")
        self.assertEqual(parsed[1]["code"], "SA-RESIZE-26")
        self.assertIn("fresh plan", parsed[1]["fix"])
        huge = dict(good, minutes=10 ** 400)
        self.assertIsNone(ops_resize.parse_result_log_lines(["SA-RESIZE-RESULT " + json.dumps(huge)])[0]["minutes"])
        artifact = {"version": 1, "stopped": False, "results": [huge]}
        self.assertIsNone(ops_resize.parse_result_artifact(artifact)["results"][0]["minutes"])


class FakeAAP:
    def __init__(self):
        self.ready = ""
        self.user = "portal-svc"
        self.api = Mock(base="api/controller/v2/")
        self.ids = {}
        self.launches = []
        self.jobs = {}
        self.wfs = {}
        self.nodes = {}
        self.events = {}
        self.wf_template_id = 55
        self.survey_enabled = True
        self.questions = ["vm_resize_request", "portal_requested_by"]
        self.ignored = {}
        self.cancel_status = 202
        self.cancelled = []

    def discover(self, builtins):
        return {"actions": {}, "error": "", "notes": []}

    def _relative(self, nxt):
        return nxt or ""

    def events_after(self, jid, counter):
        return [], ""

    def task_estimate(self, jid):
        return 0

    def call(self, method, path, body=None, **kw):
        if method == "GET" and path.startswith("workflow_job_templates/"):
            if "/workflow_nodes/" in path:
                return 200, {"results": [], "next": None}
            if path.endswith("/launch/"):
                return 200, {"ask_variables_on_launch": True, "survey_enabled": self.survey_enabled}
            if path.endswith("/survey_spec/"):
                return 200, {"spec": [{"variable": v} for v in self.questions]}
            if "name=" in path:
                return 200, {"results": [{"id": self.wf_template_id, "name": "VM - resize (approved)", "survey_enabled": True}]}
            if path == "workflow_job_templates/%d/" % self.wf_template_id:
                return 200, {"id": self.wf_template_id, "name": "VM - resize (approved)", "inventory": None, "survey_enabled": True}
        if method == "POST" and path == "workflow_job_templates/%d/launch/" % self.wf_template_id:
            self.launches.append(body)
            jid = 500 + len(self.launches)
            return 201, {"workflow_job": jid, "id": jid, "ignored_fields": self.ignored}
        if method == "POST" and path.endswith("/cancel/"):
            self.cancelled.append(path)
            return self.cancel_status, {}
        if method == "GET" and path.startswith("unified_jobs/?id="):
            jid = int(path.split("id=")[1])
            row = self.wfs.get(jid) or self.jobs.get(jid)
            return 200, {"results": [row] if row else []}
        if method == "GET" and path.startswith("workflow_jobs/") and "/workflow_nodes/" in path:
            wid = int(path.split("/")[1])
            return 200, self.nodes.get(wid, {"results": [], "next": None})
        if method == "GET" and path.startswith("workflow_jobs/"):
            wid = int(path.split("/")[1])
            return (200, self.wfs[wid]) if wid in self.wfs else (404, {})
        if method == "GET" and path.startswith("jobs/") and "/job_events/" in path:
            jid = int(path.split("/")[1])
            return 200, {"results": self.events.get(jid, []), "next": None, "count": len(self.events.get(jid, []))}
        if method == "GET" and path.startswith("jobs/") and "/job_host_summaries/" in path:
            return 200, {"results": [], "next": None, "count": 0}
        if method == "GET" and path.startswith("jobs/"):
            jid = int(path.split("/")[1])
            return (200, self.jobs[jid]) if jid in self.jobs else (404, {})
        return 404, {}

    def _paged(self, path, pages_max=None):
        code, data = self.call("GET", path)
        return (data.get("results") or [], "") if code == 200 else ([], "err")

    def resolve(self, actions):
        out = {}
        for k, a in actions.items():
            if k == "vm_resize":
                out[k] = (self.wf_template_id, "")
                self.ids[k] = (self.wf_template_id, "")
            else:
                out[k] = (None, "not mocked")
        return out


class PortalResizeHttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rz-http-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.raw = sqlite3.connect(":memory:", check_same_thread=False)
        self.addCleanup(self.raw.close)
        self._seed_vms([
            _make_vm("app01", vc_uuid=VC_A, vm_uuid=VM_1, cpu_p95=10, mem_p95=15, collector_days=40),
            _make_vm("app02", vc_uuid=VC_A, vm_uuid=VM_2, cpu_p95=10, mem_p95=15, collector_days=40),
            _make_vm("lim01", vc_uuid=VC_A, vm_uuid=VM_3, cpu_p95=45, mem_p95=50, cpu_limit_mhz=3000, collector_days=40),
        ], run_id=RUN_ID)
        self.aap = FakeAAP()
        self._build_server()

    def _seed_vms(self, vms, run_id=RUN_ID, age_hours=1):
        c = SqliteRightsizeConn(self.raw)
        rs_db.schema(c, create=True)
        ts = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=age_hours)
        rs_db.write_results(c, rs_filters.vm_rightsize(vms),
                            [{"name": "sitea-vc01.corp.example.mil", "ok": True}],
                            ts, vc_uuids={"sitea-vc01.corp.example.mil": VC_A}, run_id=run_id)

    def _build_server(self, env_extra=None, with_db=True):
        import yaml
        act_path = os.path.join(self.tmp, "actions.json")
        if not os.path.isfile(act_path):
            with open(ROOT / "roles" / "site_portal_stack" / "files" / "actions.yml", encoding="utf-8") as fh:
                actions_doc = yaml.safe_load(fh)
            with open(act_path, "w", encoding="utf-8") as fh:
                json.dump(actions_doc, fh)
        env = {
            "PORTAL_DATA": self.tmp, "PORTAL_REPORTS": self.tmp, "PORTAL_ACTIONS": act_path,
            "PORTAL_AAP_URL": "http://127.0.0.1:9", "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_PATH": "/portal/", "PORTAL_WALL": "1", "PORTAL_OPERATIONS": "1",
            "PORTAL_NETAPP": "0", "PORTAL_AD": "0", "PORTAL_SITE_MAP": "0",
            "PORTAL_READERS": json.dumps([ADMIN_CN, RUNNER_CN, VIEWER_CN]),
            "PORTAL_REQUESTERS": json.dumps([RUNNER_CN]),
            "PORTAL_ADMINS": json.dumps([ADMIN_CN]),
            "PORTAL_LAUNCHES_PER_HOUR": "2",
            "PORTAL_PROXY_SECRET": PROXY_SECRET,
            "PORTAL_TIME_ZONE": "Europe/Berlin",
            "PORTAL_VM_RESIZE_PARTNER_GROUPS": json.dumps([["app01", "app02"]]),
        }
        env["PORTAL_VM_RESIZE_ENABLED"] = "1"          # 1.208.0: off by default; these tests run with it on
        if env_extra:
            env.update(env_extra)
        for k in [k for k, v in env.items() if v is None]:   # None in env_extra = leave the setting unset
            del env[k]
        self.cfg = sp.Config(env)
        self.portal = sp.Portal(self.cfg, aap=self.aap, log=sp.Log(os.path.join(self.tmp, "audit.jsonl")), cache_catalog=False, start_ad=False)
        wall = Mock(spec=["collector", "lock"], lock=threading.Lock())
        wall.collector.view.return_value = {"sources": {"vcenter:sitea-vc01.corp.example.mil": {"vc_uuid": VC_A}}}
        static_dir = str(ROOT / "roles" / "site_portal_stack" / "files" / "static")
        self.handler = sp.make_handler(
            self.cfg, self.portal, static_dir, wall=wall,
            rightsize_db=(lambda: SqliteRightsizeConn(self.raw)) if with_db else None,
        )
        srv = ThreadingHTTPServer(("127.0.0.1", 0), self.handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.base = "http://127.0.0.1:%d" % srv.server_address[1]

    def _req(self, method, path, cn, body=None, raw_body=None, token=None):
        host = self.base.split("://", 1)[1]
        headers = {
            "Host": host,
            "Origin": "https://" + host,
            "X-SSL-Client-Verify": "SUCCESS",
            "X-SSL-Client-S-DN": "CN=" + cn,
            "X-Portal-Proxy-Secret": PROXY_SECRET,
        }
        data = None
        if method == "POST":
            headers["Content-Type"] = "application/json"
            headers["X-Portal-Token"] = self.portal.token(cn) if token is None else token
            data = raw_body if raw_body is not None else json.dumps(body or {}).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8")

    def test_rightsize_button_gating_and_ops_off(self):
        # Runner sees resize.enabled = True
        st, txt = self._req("GET", "/api/ops/rightsize", RUNNER_CN)
        self.assertEqual(st, 200)
        doc = json.loads(txt)
        self.assertTrue(doc["resize"]["enabled"])
        self.assertEqual(doc["resize"]["max"], 10)
        # Viewer does NOT see resize enabled
        st, txt = self._req("GET", "/api/ops/rightsize", VIEWER_CN)
        self.assertFalse(json.loads(txt)["resize"]["enabled"])
        # Viewer refused on GET /api/ops/resize
        st, txt = self._req("GET", "/api/ops/resize?ids=%s:%s" % (VC_A, VM_1), VIEWER_CN)
        self.assertEqual(st, 403)
        self.assertEqual(json.loads(txt)["code"], "SA-RESIZE-41")
        st, page = self._req("GET", "/ops/resize", VIEWER_CN)
        self.assertEqual(st, 403)
        self.assertIn("SA-RESIZE-41", page)
        # Generic /actions/vm_resize has NO raw JSON field, shows link to Right-sizing
        st, page = self._req("GET", "/actions/vm_resize", RUNNER_CN)
        self.assertEqual(st, 200)
        self.assertIn("Start this from VI &amp; NetApp", page)
        self.assertIn("/portal/ops#rightsize", page)
        self.assertNotIn("<textarea", page)
        self.assertNotIn('name="vm_resize_request"', page)
        # Direct portal.launch refused SA-RESIZE-40
        code, out = self.portal.launch(RUNNER_CN, "192.0.2.1", "vm_resize", {"vm_resize_request": "{}"})
        self.assertEqual((code, out["code"]), (403, "SA-RESIZE-40"))
        # No report DB -> resize disabled
        self._build_server(with_db=False)
        st, txt = self._req("GET", "/api/ops/rightsize", RUNNER_CN)
        self.assertFalse(json.loads(txt)["resize"]["enabled"])
        # portal_operations: false -> 404
        self._build_server(env_extra={"PORTAL_OPERATIONS": "0"})
        self.assertEqual(self._req("GET", "/api/ops/resize?ids=%s:%s" % (VC_A, VM_1), RUNNER_CN)[0], 404)
        self.assertEqual(self._req("GET", "/ops/resize", RUNNER_CN)[0], 404)
        self.assertEqual(self._req("POST", "/api/ops/resize", RUNNER_CN, body={})[0], 404)

    def test_resize_off_by_default_refuses_and_shows_disabled(self):
        self._build_server(env_extra={"PORTAL_VM_RESIZE_ENABLED": None})   # setting not given at all
        self.assertFalse(self.cfg.vm_resize_policy["enabled"])
        # POST refused with RESIZE-OFF; nothing launched in AAP
        payload = {"reason": "Give back unused capacity", "vms": [{"id": "%s:%s" % (VC_A, VM_1), "new_cpu": 4, "new_memory_mb": 16384}]}
        st, txt = self._req("POST", "/api/ops/resize", RUNNER_CN, body=payload)
        self.assertEqual(st, 403, txt)
        out = json.loads(txt)
        self.assertEqual(out["code"], "RESIZE-OFF")
        self.assertIn("RESIZE-OFF: VM resize is not enabled on this portal.", out["error"])
        self.assertIn("portal_vm_resize_enabled", out["error"])
        self.assertEqual(self.aap.launches, [])
        # Refused even with a bad body (gate runs before the body is read)
        st, txt = self._req("POST", "/api/ops/resize", RUNNER_CN, raw_body=b"not json")
        self.assertEqual((st, json.loads(txt)["code"]), (403, "RESIZE-OFF"))
        # Preview GET and the request page refused too
        st, txt = self._req("GET", "/api/ops/resize?ids=%s:%s" % (VC_A, VM_1), RUNNER_CN)
        self.assertEqual((st, json.loads(txt)["code"]), (403, "RESIZE-OFF"))
        st, page = self._req("GET", "/ops/resize", RUNNER_CN)
        self.assertEqual(st, 403)
        self.assertIn("portal_vm_resize_enabled", page)
        # Right-sizing: the button data stays, gated with the reason, not enabled
        st, txt = self._req("GET", "/api/ops/rightsize", RUNNER_CN)
        self.assertEqual(st, 200)
        rz = json.loads(txt)["resize"]
        self.assertFalse(rz["enabled"])
        self.assertTrue(rz["gated"])
        self.assertEqual(rz["reason"], sp.RESIZE_OFF_REASON)
        self.assertNotIn("url", rz)
        # A viewer without the Run right sees the same disabled button: people should know the feature exists
        st, txt = self._req("GET", "/api/ops/rightsize", VIEWER_CN)
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(txt)["resize"], {"enabled": False, "gated": True, "reason": sp.RESIZE_OFF_REASON})
        # The card on the Actions page says so too, without the way in
        st, page = self._req("GET", "/actions/vm_resize", RUNNER_CN)
        self.assertEqual(st, 200)
        self.assertIn("<b>Not enabled</b>", page)
        self.assertNotIn("ops#rightsize", page)
        # The button also shows before the resize job is set up in AAP
        keep = self.portal.actions.pop("vm_resize")
        st, txt = self._req("GET", "/api/ops/rightsize", VIEWER_CN)
        self.assertTrue(json.loads(txt)["resize"]["gated"])
        self.portal.actions["vm_resize"] = keep
        # Switched off while a request waits: it cannot be approved, only denied; other workflows are not touched
        self.assertFalse(self.portal._may_restore_resize(RUNNER_CN))
        posts = []
        with patch.object(sp, "template_allowed", return_value=True), \
                patch.object(self.portal.aap, "call", side_effect=lambda m, path, body=None, **kw: (posts.append(path), (204, {}))[1]):
            for action, workflow, decision, want in (
                    ("vm_resize", "renamed", "approve", 403), ("", "VM - resize (approved)", "approve", 403),
                    ("vm_resize", "VM - resize (approved)", "deny", 200), ("vm_deploy", "VM - deploy (approved)", "approve", 200)):
                n = len(posts)
                code, out = self.portal._post_decision(RUNNER_CN, "192.0.2.1", 5, decision, {
                    "action": action, "workflow": workflow, "workflow_job": 700, "requested_by": "x", "template_key": "wf:55"})
                self.assertEqual(code, want, (action, workflow, decision, out))
                self.assertEqual(len(posts) - n, 0 if want == 403 else 1)
                if want == 403:
                    self.assertEqual(out["code"], "RESIZE-OFF")
        # Enabled on: the same POST is not refused as RESIZE-OFF and the rightsize doc is live again
        self._build_server(env_extra={"PORTAL_VM_RESIZE_ENABLED": "1"})
        st, txt = self._req("GET", "/api/ops/rightsize", RUNNER_CN)
        rz = json.loads(txt)["resize"]
        self.assertTrue(rz["enabled"])
        self.assertNotIn("gated", rz)
        self.assertEqual(rz["max"], 10)

    def test_rightsize_js_shows_not_enabled_cue_and_disabled_button(self):
        js = (ROOT / "roles" / "site_portal_stack" / "files" / "static" / "vi-rightsize.js").read_text(encoding="utf-8")
        self.assertIn("rz.gated === true", js)
        self.assertIn('[E("b", null, "Not enabled")', js)
        self.assertGreaterEqual(js.count('disabled: true, "data-rs-resize": "1"'), 1)
        self.assertIn('disabled: rsState.disabled, "data-rs-resize"', js)

    def test_launch_contract_csrf_dup_keys_rate_limit_and_forged_inputs(self):
        # CSRF bad token
        self.assertEqual(self._req("POST", "/api/ops/resize", RUNNER_CN, body={}, token="wrong")[0], 403)
        # Duplicate JSON key rejected SA-RESIZE-43
        dup = b'{"reason":"Valid reason","reason":"Evil reason","vms":[]}'
        st, txt = self._req("POST", "/api/ops/resize", RUNNER_CN, raw_body=dup)
        self.assertEqual((st, json.loads(txt)["code"]), (400, "SA-RESIZE-43"))
        # Body too large -> 413
        big = b'{"reason":"' + (b"a" * (sp.BODY_MAX + 100)) + b'","vms":[]}'
        self.assertEqual(self._req("POST", "/api/ops/resize", RUNNER_CN, raw_body=big)[0], 413)
        # Forged boolean / extra key rejected SA-RESIZE-43
        st, txt = self._req("POST", "/api/ops/resize", RUNNER_CN, body={
            "reason": "Test resize", "vms": [{"id": "%s:%s" % (VC_A, VM_1), "new_cpu": True, "new_memory_mb": 16384}]
        })
        self.assertEqual((st, json.loads(txt)["code"]), (400, "SA-RESIZE-43"))
        st, txt = self._req("POST", "/api/ops/resize", RUNNER_CN, body={
            "reason": "Test resize", "vms": [{"id": "%s:%s" % (VC_A, VM_1), "new_cpu": 4, "new_memory_mb": 16384, "run_id": RUN_ID}]
        })
        self.assertEqual((st, json.loads(txt)["code"]), (400, "SA-RESIZE-43"))
        # Valid launch matches job-side site_vm_resize.request() contract!
        payload = {"reason": "Give back unused capacity", "vms": [{"id": "%s:%s" % (VC_A, VM_1), "new_cpu": 4, "new_memory_mb": 16384}]}
        st, txt = self._req("POST", "/api/ops/resize", RUNNER_CN, body=payload)
        self.assertEqual(st, 201, txt)
        out = json.loads(txt)
        self.assertEqual(out["job_id"], 501)
        sent_to_aap = self.aap.launches[0]["extra_vars"]
        self.assertEqual(sent_to_aap["portal_requested_by"], RUNNER_CN)
        parsed = job_resize.request(sent_to_aap["vm_resize_request"], 10)
        self.assertEqual(parsed, {
            "version": 1, "reason": "Give back unused capacity", "restore_job": None,
            "vms": [{"vc_uuid": VC_A, "vm_uuid": VM_1, "run_id": RUN_ID, "new_cpu": 4, "new_memory_mb": 16384}],
        })
        # Second launch OK, third hits hourly limit (PORTAL_LAUNCHES_PER_HOUR=2)
        self.assertEqual(self._req("POST", "/api/ops/resize", RUNNER_CN, body=payload)[0], 201)
        self.assertEqual(self._req("POST", "/api/ops/resize", RUNNER_CN, body=payload)[0], 429)

    def _submit_resize(self):
        payload = {"reason": "Test ignored check", "vms": [{"id": "%s:%s" % (VC_A, VM_1), "new_cpu": 4, "new_memory_mb": 16384}]}
        st, txt = self._req("POST", "/api/ops/resize", RUNNER_CN, body=payload)
        return st, json.loads(txt)

    def test_survey_rechecked_before_launch(self):
        for enabled, questions in ((False, self.aap.questions), (True, ["portal_requested_by"]), (True, ["vm_resize_request"])):
            with self.subTest(enabled=enabled, questions=questions):
                self.aap.survey_enabled, self.aap.questions = enabled, questions
                st, data = self._submit_resize()
                self.assertEqual((st, data.get("code")), (409, "SA-RESIZE-42"))
                self.assertEqual(self.aap.launches, [])

    def test_ignored_fields_cancel_workflow(self):
        for i, field in enumerate(("extra_vars", "vm_resize_request", "portal_requested_by"), 501):
            with self.subTest(field=field):
                self.aap.ignored = {field: "ignored"}
                st, data = self._submit_resize()
                self.assertEqual((st, data.get("code")), (409, "SA-RESIZE-42"))
                self.assertEqual(self.aap.cancelled[-1], "workflow_jobs/%d/cancel/" % i)
                self.assertNotIn("still running", data["error"])

    def test_failed_cancel_keeps_hourly_slot(self):
        self.aap.ignored = {"vm_resize_request": "ignored"}
        for jid, status in ((501, 403), (502, 500)):
            self.aap.cancel_status = status
            st, data = self._submit_resize()
            self.assertEqual((st, data["code"]), (409, "SA-RESIZE-42"))
            self.assertIn("workflow %d is still running" % jid, data["error"].lower())
            self.assertIn("must be cancelled in AAP by hand", data["error"])
            self.assertIn(str(status), data["error"])
        self.assertEqual(self._submit_resize()[0], 429)
        self.assertEqual(len(self.aap.launches), 2)

    def test_configured_resize_name(self):
        self._build_server({"PORTAL_VM_RESIZE_WORKFLOW": "SITEA approved resize"})
        self.assertEqual(self.portal.builtin["vm_resize"]["aap"]["name"], "SITEA approved resize")

    def _seed_resize_workflow(self, wf_id=700, check_id=701, apply_id=702, apply_status="successful",
                              with_result=True, is_restore=False, wf_name="VM - resize (approved)", outcome="changed"):
        self.portal.log.add({
            "event": "launch", "user": RUNNER_CN, "ip": "192.0.2.1", "action": "vm_resize",
            "aap": {"type": "workflow", "name": wf_name}, "job_id": wf_id, "kind": "workflow",
            "template_key": "wf_55", "template_name": wf_name,
            "controller": sp.portal_access.controller_id(self.cfg.aap_url),
            "values": {"mode": "Resize VMs", "reason": "Trim app01", "vms": "app01", "count": 1},
        })
        plan = {
            "version": 1, "workflow_job": str(wf_id), "check_job": str(check_id), "requested_by": RUNNER_CN,
            "reason": "Trim app01", "when": "now_after_approval", "restore_job": 600 if is_restore else None,
            "vms": [{
                "vc_uuid": VC_A, "vm_uuid": VM_1, "run_id": RUN_ID, "name": "app01", "vcenter": "sitea-vc01",
                "moid": "vm-101", "old_cpu": 8, "new_cpu": 4, "old_memory_mb": 32768, "new_memory_mb": 16384,
                "mode": "shutdown", "mode_reason": "Size decreases.", "warnings": ["Has snapshot."],
            }],
            "refused": [{"vc_uuid": VC_A, "vm_uuid": VM_2, "name": "app02", "code": "SA-RESIZE-12", "why": "Fault tolerance configured."}],
        }
        res_art = {
            "version": 1, "workflow_job": str(wf_id), "apply_job": str(apply_id),
            "stopped": False, "stop_reason": "",
            "results": [{
                "vc_uuid": VC_A, "vm_uuid": VM_1, "name": "app01", "vcenter": "sitea-vc01",
                "old_cpu": 8, "old_memory_mb": 32768, "new_cpu": 4, "new_memory_mb": 16384,
                "final_cpu": 4 if outcome == "changed" else 8,
                "final_memory_mb": 16384 if outcome == "changed" else 32768,
                "mode": "shutdown", "outcome": outcome, "code": "SA-RESIZE-26" if outcome == "skipped" else "",
                "why": "Drifted" if outcome == "skipped" else "", "minutes": 3.2,
            }],
        } if with_result else {}
        self.aap.wfs[wf_id] = {
            "id": wf_id, "type": "workflow_job", "name": wf_name, "status": apply_status, "failed": apply_status != "successful",
            "summary_fields": {"workflow_job_template": {"id": 55, "name": wf_name}},
        }
        self.aap.nodes[wf_id] = {"next": None, "results": [
            {"id": 1, "identifier": "check", "job": check_id, "summary_fields": {
                "unified_job_template": {"name": "VM - resize - check", "unified_job_type": "job"},
                "job": {"id": check_id, "type": "job", "status": "successful", "failed": False}}},
            {"id": 2, "identifier": "approve", "job": check_id + 100, "summary_fields": {
                "unified_job_template": {"name": "Resize exactly these VMs now?", "unified_job_type": "workflow_approval"},
                "job": {"id": check_id + 100, "type": "workflow_approval", "status": "successful", "failed": False}}},
            {"id": 3, "identifier": "apply", "job": apply_id, "summary_fields": {
                "unified_job_template": {"name": "VM - resize - apply", "unified_job_type": "job"},
                "job": {"id": apply_id, "type": "job", "status": apply_status, "failed": apply_status != "successful"}}},
        ]}
        self.aap.jobs[check_id] = {
            "id": check_id, "type": "job", "status": "successful", "launch_type": "workflow",
            "playbook": "playbooks/vm_resize_check.yml", "artifacts": {"vm_resize_plan": plan, "site_approval_summary": job_resize.summary(plan)},
        }
        self.aap.jobs[apply_id] = {
            "id": apply_id, "type": "job", "status": apply_status, "launch_type": "workflow", "job_type": "run",
            "summary_fields": {"source_workflow_job": {"id": wf_id}},
            "playbook": "playbooks/vm_resize_apply.yml", "artifacts": {"vm_resize_result": res_art} if with_result else {},
        }

    def test_ops_right_required_even_for_starter_to_restore(self):
        self._seed_resize_workflow()
        action = self.portal.actions["vm_resize"]
        self.assertTrue(sp.template_allowed(self.cfg, RUNNER_CN, action))
        with patch.object(self.cfg, "page_allowed", side_effect=lambda cn, key, *args: key != "ops"):
            self.assertFalse(sp.template_allowed(self.cfg, RUNNER_CN, action))
            self.assertFalse(self.portal.may_see(RUNNER_CN, dict(self.portal.launched()[700], user=VIEWER_CN)))
            for path in ("/jobs/700", "/jobs/702?via=700"):
                st, page = self._req("GET", path, RUNNER_CN)
                self.assertEqual(st, 200)
                self.assertIn("Resize result", page)
                self.assertNotIn("Put the old size back", page)
        with patch.object(sp, "template_allowed", return_value=False):
            self.assertFalse(self.portal.job(702, via=700, cn=RUNNER_CN)[1]["resize"]["can_restore_vms"])

    def test_restore_requires_visible_workflow_first(self):
        self._seed_resize_workflow()
        job = self.aap.jobs[702]
        with patch.object(self.portal, "visible", return_value=None):
            for changes in ({"playbook": "other.yml"}, {"artifacts": {}}, {"status": "running"}):
                with self.subTest(changes=changes):
                    self.aap.jobs[702] = dict(job, **changes)
                    st, txt = self._req("GET", "/api/ops/resize?restore=702", RUNNER_CN)
                    self.assertEqual((st, json.loads(txt)["code"]), (404, "SA-RESIZE-55"))
        self.aap.jobs[702] = dict(job, summary_fields={}, artifacts={})
        st, txt = self._req("GET", "/api/ops/resize?restore=702", RUNNER_CN)
        self.assertEqual((st, json.loads(txt)["code"]), (404, "SA-RESIZE-55"))
        self.aap.jobs[702] = job
        del self.aap.wfs[700]
        st, txt = self._req("GET", "/api/ops/resize?restore=702", RUNNER_CN)
        self.assertEqual((st, json.loads(txt)["code"]), (404, "SA-RESIZE-55"))

    def test_restore_checks_apply_status_type_and_duplicate_results(self):
        payload = {"reason": "Restore app01", "restore_job": 702, "vms": [{"id": "%s:%s" % (VC_A, VM_1)}]}
        for status, job_type, duplicate in (("running", "run", False), ("successful", "check", False),
                                            ("successful", "run", True)):
            with self.subTest(status=status, job_type=job_type, duplicate=duplicate):
                self._seed_resize_workflow(apply_status=status)
                self.aap.jobs[702]["job_type"] = job_type
                if duplicate:
                    rows = self.aap.jobs[702]["artifacts"]["vm_resize_result"]["results"]
                    rows.append(dict(rows[0], vm_uuid=VM_1.upper()))
                for method, path in (("GET", "/api/ops/resize?restore=702"), ("POST", "/api/ops/resize")):
                    st, txt = self._req(method, path, RUNNER_CN, body=payload)
                    self.assertEqual((st, json.loads(txt).get("code")), (409, "SA-RESIZE-57" if duplicate else "SA-RESIZE-56"))
                for jid, via in ((700, None), (702, 700)):
                    view = self.portal.job(jid, via=via, cn=RUNNER_CN)[1]
                    self.assertFalse(view["resize"]["can_restore_vms"])
        self.assertEqual(self.aap.launches, [])
        for status in sp.DONE:
            self._seed_resize_workflow(apply_status=status)
            self.assertEqual(self._req("GET", "/api/ops/resize?restore=702", RUNNER_CN)[0], 200)
        self.aap.jobs[702]["status"] = "running"  # Node summary is stale.
        self.assertFalse(self.portal.job(700, cn=RUNNER_CN)[1]["resize"]["can_restore_vms"])

    def test_restore_cannot_offer_a_subminimum_size(self):
        self._seed_resize_workflow()
        self.aap.jobs[702]["artifacts"]["vm_resize_result"]["results"][0]["old_memory_mb"] = 1024
        st, txt = self._req("GET", "/api/ops/resize?restore=702", RUNNER_CN)
        self.assertEqual((st, json.loads(txt)["code"]), (409, "SA-RESIZE-59"))

    def test_child_uses_parent_check_plan_for_restore(self):
        self._seed_resize_workflow()

        def child():
            return self.portal.job(702, via=700, cn=RUNNER_CN)[1]["resize"]

        self.assertTrue(child()["can_restore_vms"])
        self._seed_resize_workflow(is_restore=True)
        self.assertTrue(child()["is_restore"])
        self.assertFalse(child()["can_restore_vms"])
        self.aap.jobs[701]["artifacts"]["vm_resize_plan"]["restore_job"] = "broken"
        self.assertFalse(child()["can_restore_vms"])
        del self.aap.jobs[701]
        self.assertFalse(child()["can_restore_vms"])

    def test_resize_summary_is_optional_and_scoped(self):
        self._seed_resize_workflow()
        job = self.aap.jobs[702]
        row = job["artifacts"]["vm_resize_result"]["results"][0]
        self.aap.events[702] = [{"stdout": "SA-RESIZE-RESULT " + json.dumps(row)}]
        paths = ("/jobs/700", "/jobs/702?via=700")
        with patch.object(ops_resize, "summarize_job_resize", side_effect=ValueError("bad artifact")) as summary:
            for path in paths:
                st, page = self._req("GET", path, RUNNER_CN)
                self.assertEqual(st, 200)
                self.assertNotIn("rz-job-wrap", page)
            self.assertEqual(summary.call_count, 2)
            summary.reset_mock()
            self.aap.wfs[700]["name"] = "Other workflow"
            job["playbook"] = self.aap.jobs[701]["playbook"] = "playbooks/other.yml"
            with patch.object(self.portal, "launched", return_value={700: dict(self.portal.launched()[700], action="other")}):
                for path in paths:
                    self.assertEqual(self._req("GET", path, RUNNER_CN)[0], 200)
            summary.assert_not_called()

    def test_ended_without_saved_result(self):
        for status in sp.DONE:
            with self.subTest(status=status):
                self._seed_resize_workflow(apply_status=status)
                result = self.aap.jobs[702]["artifacts"].pop("vm_resize_result")
                self.aap.events[702] = [{"stdout": "SA-RESIZE-RESULT " + json.dumps(result["results"][0])}]
                for path in ("/jobs/700", "/jobs/702?via=700"):
                    st, page = self._req("GET", path, RUNNER_CN)
                    self.assertEqual(st, 200)
                    self.assertNotIn("so far", page)
                    self.assertIn("The job ended without a saved result. Check the last named VM in vCenter.", page)
                self.aap.events[702] = []
                self.assertIn("The job ended without a saved result.", self._req("GET", "/jobs/702?via=700", RUNNER_CN)[1])

    def test_restore_get_post_and_job_page_states(self):
        # 1. Valid completed resize workflow
        self._seed_resize_workflow(700, 701, 702, apply_status="successful", with_result=True)
        st, txt = self._req("GET", "/api/ops/resize?restore=702", RUNNER_CN)
        self.assertEqual(st, 200, txt)
        rm = json.loads(txt)
        self.assertEqual(rm["mode"], "restore")
        self.assertEqual(rm["vms"][0]["old_cpu"], 4)
        self.assertEqual(rm["vms"][0]["default_cpu"], 8)
        self.assertTrue(rm["vms"][0]["locked"])
        # Restore POST builds contract JSON with swapped old sizes and original run_id
        st, txt = self._req("POST", "/api/ops/resize", RUNNER_CN, body={
            "reason": "Restore app01 size", "restore_job": 702, "vms": [{"id": "%s:%s" % (VC_A, VM_1)}]
        })
        self.assertEqual(st, 201, txt)
        req_obj = job_resize.request(self.aap.launches[-1]["extra_vars"]["vm_resize_request"], 10)
        self.assertEqual(req_obj["restore_job"], 702)
        self.assertEqual(req_obj["vms"][0]["new_cpu"], 8)
        self.assertEqual(req_obj["vms"][0]["run_id"], RUN_ID)
        # Job page shows plan, refused, result table and restore button
        st, page = self._req("GET", "/jobs/700", RUNNER_CN)
        self.assertEqual(st, 200)
        self.assertIn("SA-RESIZE-12", page)
        self.assertIn("Put the old size back", page)
        self.assertIn('<span class="rz-size">16 GB</span>', page)
        self.assertIn('<span class="rz-size">4 vCPU</span>', page)
        self.assertNotIn("Run again with the same answers", page)

        # 2. Cancelled apply job -> no saved result, no restore
        self._seed_resize_workflow(710, 711, 712, apply_status="canceled", with_result=False)
        self.aap.events[712] = [{"stdout": "SA-RESIZE-RESULT " + json.dumps({
            "vc_uuid": VC_A, "vm_uuid": VM_1, "name": "app01", "vcenter": "vc-a",
            "old_cpu": 8, "old_memory_mb": 32768, "new_cpu": 4, "new_memory_mb": 16384,
            "final_cpu": 4, "final_memory_mb": 16384, "mode": "shutdown", "outcome": "changed",
            "code": "", "why": "", "minutes": 1.0,
        })}]
        st, txt = self._req("GET", "/api/ops/resize?restore=712", RUNNER_CN)
        self.assertEqual((st, json.loads(txt)["code"]), (409, "SA-RESIZE-57"))
        st, page = self._req("GET", "/jobs/710", RUNNER_CN)
        self.assertIn("without a saved result", page)
        self.assertNotIn("Put the old size back \u203a", page)

        # 3. Restore run cannot itself be restored
        self._seed_resize_workflow(720, 721, 722, apply_status="successful", with_result=True, is_restore=True)
        st, txt = self._req("GET", "/api/ops/resize?restore=722", RUNNER_CN)
        self.assertEqual((st, json.loads(txt)["code"]), (409, "SA-RESIZE-58"))
        st, page = self._req("GET", "/jobs/720", RUNNER_CN)
        self.assertIn("no further restore is offered", page)
        self.assertNotIn("Put the old size back \u203a", page)

        # 4. Wrong workflow name refused SA-RESIZE-56
        self._seed_resize_workflow(730, 731, 732, wf_name="Other workflow")
        st, txt = self._req("GET", "/api/ops/resize?restore=732", RUNNER_CN)
        self.assertEqual((st, json.loads(txt)["code"]), (409, "SA-RESIZE-56"))

        # 5. Only skipped VM -> SA-RESIZE-59
        self._seed_resize_workflow(740, 741, 742, outcome="skipped")
        st, txt = self._req("GET", "/api/ops/resize?restore=742", RUNNER_CN)
        self.assertEqual((st, json.loads(txt)["code"]), (409, "SA-RESIZE-59"))

        # 6. Running apply job renders live SA-RESIZE-RESULT log lines
        self._seed_resize_workflow(750, 751, 752, apply_status="running", with_result=False)
        self.aap.events[752] = [{"stdout": "SA-RESIZE-RESULT " + json.dumps({
            "vc_uuid": VC_A, "vm_uuid": VM_1, "name": "app01", "vcenter": "vc-a",
            "old_cpu": 8, "old_memory_mb": 32768, "new_cpu": 4, "new_memory_mb": 16384,
            "final_cpu": 4, "final_memory_mb": 16384, "mode": "shutdown", "outcome": "changed",
            "code": "", "why": "", "minutes": 1.1,
        })}]
        st, page = self._req("GET", "/jobs/750", RUNNER_CN)
        self.assertIn("Finished VMs so far (from the job log)", page)
        self.assertIn("app01", page)

        # 7. Approvals site_approval_summary renders cleanly
        plan_sum = self.aap.jobs[701]["artifacts"]["site_approval_summary"]
        parsed_sum = sp.approval_summary(plan_sum)
        self.assertIsNotNone(parsed_sum)
        self.assertIn("Resize 1 VM(s) now after approval", parsed_sum["title"])
        rendered = sp.plan_html(parsed_sum)
        self.assertIn("app01", html.unescape(rendered))
        self.assertIn("SA-RESIZE-12", html.unescape(rendered))


if __name__ == "__main__":
    unittest.main()
