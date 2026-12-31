#!/usr/bin/env python3
"""Headless Chrome e2e test for 1.208.0 VM resize flow (1280 and 800 px, light + dark)."""
import datetime as dt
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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
for p in (
    ROOT / "plugins" / "module_utils",
    ROOT / "plugins" / "filter",
    ROOT / "roles" / "vmware_vm" / "module_utils",
    ROOT / "roles" / "site_portal_stack" / "files",
    ROOT / "tests",
):
    sys.path.insert(0, str(p))

import render_field_148 as rf  # noqa: E402
import site_portal as sp  # noqa: E402
import site_vm_rightsize_db as rs_db  # noqa: E402
import site_vm_resize as job_resize  # noqa: E402
import vmware_rightsize_filters as rs_filters  # noqa: E402
from test_vi_glance_1890 import ADMIN_CN, check_no_overflow, load_base_sample  # noqa: E402
from test_vm_resize_portal import FakeAAP, RUN_ID, VC_A  # noqa: E402
from test_vm_rightsize_tab import SqliteRightsizeConn, _make_vm  # noqa: E402


class VmResizeBrowserTests(unittest.TestCase):
    def _setup(self, resize_enabled="1"):
        tmp = tempfile.mkdtemp(prefix="vmrz-browser-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, tmp, True)
        raw_db = sqlite3.connect(":memory:", check_same_thread=False)
        self.addCleanup(raw_db.close)
        c = SqliteRightsizeConn(raw_db)
        rs_db.schema(c, create=True)
        vms = []
        for i in range(1, 13):
            vm = _make_vm(
                "app%02d" % i,
                vc_uuid=VC_A,
                vm_uuid="aaaa%04d-1111-4111-8111-111111111111" % i,
                moid="vm-%d" % (100 + i),
                cpus=8, mem_mb=32768, cpu_p95=10, mem_p95=15, collector_days=45,
            )
            if i == 1:
                vm["windows"] = True
                vm["guest_os"] = "Microsoft Windows Server 2022 (64-bit)"
            vms.append(vm)
        vms.append(_make_vm(
            "lim01", vc_uuid=VC_A, vm_uuid="bbbb0001-1111-4111-8111-111111111111", moid="vm-201",
            cpus=4, mem_mb=16384, cpu_p95=45, mem_p95=50, cpu_limit_mhz=4000, collector_days=45,
        ))
        ts = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1)
        rs_db.write_results(c, rs_filters.vm_rightsize(vms),
                            [{"name": "sitea-vc01.corp.example.mil", "ok": True}],
                            ts, vc_uuids={"sitea-vc01.corp.example.mil": VC_A}, run_id=RUN_ID)

        import yaml
        act_path = os.path.join(tmp, "actions.json")
        with open(ROOT / "roles" / "site_portal_stack" / "files" / "actions.yml", encoding="utf-8") as fh:
            actions_doc = yaml.safe_load(fh)
        with open(act_path, "w", encoding="utf-8") as fh:
            json.dump(actions_doc, fh)
        aap = FakeAAP()
        env = {
            "PORTAL_DATA": tmp, "PORTAL_REPORTS": tmp, "PORTAL_ACTIONS": act_path,
            "PORTAL_AAP_URL": "http://127.0.0.1:9", "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_PATH": "/portal/", "PORTAL_WALL": "1", "PORTAL_OPERATIONS": "1",
            "PORTAL_NETAPP": "0", "PORTAL_AD": "0", "PORTAL_SITE_MAP": "0",
            "PORTAL_READERS": json.dumps([ADMIN_CN]),
            "PORTAL_REQUESTERS": json.dumps([ADMIN_CN]),
            "PORTAL_ADMINS": json.dumps([ADMIN_CN]),
            "PORTAL_PROXY_SECRET": "test-secret",
            "PORTAL_TIME_ZONE": "Europe/Berlin",
            "PORTAL_VM_RESIZE_PARTNER_GROUPS": json.dumps([["app01", "app02"]]),
            "PORTAL_VM_RESIZE_ENABLED": resize_enabled,   # 1.208.0: off by default; the full-flow test runs it on
        }
        cfg = sp.Config(env)
        portal = sp.Portal(cfg, aap=aap, log=sp.Log(os.path.join(tmp, "audit.jsonl")), cache_catalog=False, start_ad=False)
        wall = Mock(spec=["collector", "lock", "viewed"], lock=threading.Lock())
        wall.collector.view.return_value = {"sources": {"vcenter:sitea-vc01.corp.example.mil": {"vc_uuid": VC_A}}}
        ops_doc = load_base_sample()
        static_dir = str(ROOT / "roles" / "site_portal_stack" / "files" / "static")
        handler = sp.make_handler(cfg, portal, static_dir, wall=wall, rightsize_db=lambda: SqliteRightsizeConn(raw_db))
        srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        inner = "http://127.0.0.1:%d" % srv.server_address[1]

        class Front(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _proxy(self, method):
                if method == "GET" and (self.path.startswith("/portal/api/ops?") or self.path == "/portal/api/ops"):
                    raw = json.dumps(ops_doc).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                inner_path = self.path[len("/portal"):] if self.path.startswith("/portal/") else self.path
                hdrs = {
                    "Host": self.headers.get("Host") or "127.0.0.1",
                    "X-SSL-Client-Verify": "SUCCESS",
                    "X-SSL-Client-S-DN": "CN=" + ADMIN_CN,
                    "X-Portal-Proxy-Secret": "test-secret",
                }
                data = None
                if method == "POST":
                    n = int(self.headers.get("Content-Length") or 0)
                    data = self.rfile.read(n)
                    hdrs["Content-Type"] = self.headers.get("Content-Type") or "application/json"
                    hdrs["X-Portal-Token"] = self.headers.get("X-Portal-Token") or ""
                    hdrs["Origin"] = "https://" + (self.headers.get("Host") or "127.0.0.1")
                req = urllib.request.Request(inner + inner_path, data=data, headers=hdrs, method=method)
                try:
                    with urllib.request.urlopen(req, timeout=15) as f:
                        code, raw, hd = f.status, f.read(), f.headers
                except urllib.error.HTTPError as e:
                    code, raw, hd = e.code, e.read(), e.headers
                self.send_response(code)
                for k in ("Content-Type", "Content-Security-Policy", "Location", "ETag"):
                    if hd.get(k):
                        self.send_header(k, hd[k])
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                self._proxy("GET")

            def do_POST(self):
                self._proxy("POST")

        front = ThreadingHTTPServer(("127.0.0.1", 0), Front)
        threading.Thread(target=front.serve_forever, daemon=True).start()
        self.addCleanup(front.server_close)
        self.addCleanup(front.shutdown)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return "http://127.0.0.1:%d" % front.server_address[1], portal, aap

    def _check_all_themes_widths(self, cdp, label):
        for theme in ("light", "dark"):
            cdp.js("document.documentElement.dataset.theme='%s'" % theme)
            for w in (1280, 800):
                cdp.set_viewport(w, 900)
                time.sleep(0.15)
                self.assertEqual(check_no_overflow(cdp, w), [], "%s %s %d" % (label, theme, w))
                if label == "job-done":
                    self.assertTrue(cdp.js("""(() => {
                      const sizes = [...document.querySelectorAll('.rz-job-wrap table .rz-size')];
                      return sizes.length >= 9 && sizes.some(s => s.textContent === '16 GB') &&
                        sizes.some(s => s.textContent === '4 vCPU') &&
                        sizes.every(s => getComputedStyle(s).whiteSpace === 'nowrap' && s.getClientRects().length === 1) &&
                        [...document.querySelectorAll('.rz-job-wrap, .rz-tw, .rz-job-wrap table, .rz-job-wrap td')]
                          .every(el => el.scrollWidth <= el.clientWidth + 1);
                    })()"""), "Size wrapping or overflow at %s %d" % (theme, w))

    def test_off_shows_disabled_request_button_with_reason_in_chrome(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        base, portal, aap = self._setup(resize_enabled="0")
        cdp = rf.CdpClient(browser, width=1280, height=900)
        self.addCleanup(cdp.close)
        cdp.call("Runtime.enable")
        cdp.call("Page.addScriptToEvaluateOnNewDocument", source="""
          window.__errs = [];
          window.addEventListener('error', e => window.__errs.push(e.message || 'err'));
          window.addEventListener('unhandledrejection', e => window.__errs.push(String(e.reason)));
        """)
        cdp.go(base + "/portal/ops?freeze=1#rightsize")
        # Button is there, disabled, and the empty-tick state already says why
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-rs-resize]')", timeout=15))
        self.assertTrue(cdp.js("document.querySelector('[data-rs-resize]').disabled"))
        self.assertIn("portal_vm_resize_enabled", cdp.js("document.querySelector('[data-rs-resize]').title"))
        # Tick one row: the cue sits next to the button
        cdp.js("document.querySelector('[data-rs-tick]').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-rs-resize-reason]')", timeout=5))
        reason = cdp.js("document.querySelector('[data-rs-resize-reason]').textContent")
        self.assertIn("Not enabled", reason)
        self.assertIn("VM resize is not enabled on this portal", reason)
        self.assertTrue(cdp.js("document.querySelector('[data-rs-resize]').disabled"))
        self.assertEqual(cdp.js("window.__errs"), [])
        # One button, not a second copy of the cue
        self.assertEqual(cdp.js("document.querySelectorAll('[data-rs-resize]').length"), 1)
        for theme in ("light", "dark"):
            cdp.js("document.documentElement.dataset.theme='%s'" % theme)
            for w in (1280, 800):
                cdp.set_viewport(w, 900)
                time.sleep(0.15)
                self.assertEqual(check_no_overflow(cdp, w), [], "resize-off %s %d" % (theme, w))

    def test_full_resize_flow_in_chrome(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        base, portal, aap = self._setup()
        cdp = rf.CdpClient(browser, width=1280, height=900)
        self.addCleanup(cdp.close)
        cdp.call("Runtime.enable")
        cdp.call("Page.addScriptToEvaluateOnNewDocument", source="""
          window.__errs = [];
          window.addEventListener('error', e => window.__errs.push(e.message || 'err'));
          window.addEventListener('unhandledrejection', e => window.__errs.push(String(e.reason)));
        """)

        # 1. Right-sizing tab: tick app01 + app02 (partner conflict) + app03..app12 -> 11 usable > 10
        cdp.go(base + "/portal/ops?freeze=1#rightsize")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-rs-resize]')", timeout=15))
        self.assertTrue(cdp.js("document.querySelector('[data-rs-resize]').disabled"))
        # Tick all 12 rows in Give back
        cdp.js("document.querySelectorAll('[data-rs-tick]').forEach(c => { if (!c.checked) c.click(); })")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-rs-tick-why]')", timeout=5))
        self.assertIn("At most 10 VMs per request", cdp.js("document.querySelector('[data-rs-resize-reason]').textContent"))
        self.assertTrue(cdp.js("document.querySelector('[data-rs-resize]').disabled"))
        self._check_all_themes_widths(cdp, "rightsize-bar")

        # Leave only app01, app02 (partner refused), app03, app04 ticked -> 3 usable
        cdp.js("""(() => {
          document.querySelectorAll('[data-rs-tick]').forEach(c => {
            const id = c.getAttribute('data-rs-tick');
            const keep = /aaaa000[1234]-/.test(id);
            if (c.checked !== keep) c.click();
          });
        })()""")
        self.assertTrue(cdp.wait_js("!document.querySelector('[data-rs-resize]').disabled", timeout=5))
        bar_txt = cdp.js("document.querySelector('.rsb-bulk-t').textContent")
        self.assertIn("4 ticked", bar_txt)
        self.assertIn("3 can be requested", bar_txt)
        self.assertIn("gives back", bar_txt)

        # 2. Click Request resize -> Request page (Layout A)
        cdp.js("document.querySelector('[data-rs-resize]').click()")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('[data-rz-row]').length === 3", timeout=15))
        body_txt = cdp.js("document.getElementById('vm-resize').innerText")
        self.assertIn("Starts right after the approval", body_txt)
        self.assertIn("Not in this request (1)", body_txt)
        # Notes wrap (not nowrap + ellipsis)
        ws = cdp.js("getComputedStyle(document.querySelector('.rz-note-line')).whiteSpace")
        self.assertEqual(ws, "normal")
        self._check_all_themes_widths(cdp, "request-page")

        # Change a size, leave one VM off, enter reason, submit
        cdp.js("""(() => {
          const sel = document.querySelector('[data-rz-cpu]');
          sel.value = sel.options[sel.options.length - 2].value;
          sel.dispatchEvent(new Event('change'));
          document.querySelectorAll('[data-rz-leave]')[2].click();
          const r = document.getElementById('rz-reason');
          r.value = 'Reduce idle vCPU and memory';
          r.dispatchEvent(new Event('input'));
        })()""")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('[data-rz-row]').length === 2 && !document.getElementById('rz-submit').disabled", timeout=5))

        # Seed the workflow record so the redirect to /portal/jobs/501 renders full result!
        def seed_wf(wf_id, apply_status="successful", with_res=True, is_restore=False):
            portal.log.add({
                "event": "launch", "user": ADMIN_CN, "ip": "192.0.2.1", "action": "vm_resize",
                "aap": {"type": "workflow", "name": "VM - resize (approved)"}, "job_id": wf_id, "kind": "workflow",
                "template_key": "wf_55", "template_name": "VM - resize (approved)",
                "controller": sp.portal_access.controller_id(portal.cfg.aap_url),
                "values": {"mode": "Resize VMs", "reason": "Reduce idle vCPU and memory", "vms": "app01, app03", "count": 2},
            })
            vm1 = "aaaa0001-1111-4111-8111-111111111111"
            plan = {
                "version": 1, "workflow_job": str(wf_id), "check_job": str(wf_id + 1), "requested_by": ADMIN_CN,
                "reason": "Reduce idle vCPU and memory", "when": "now_after_approval",
                "restore_job": 400 if is_restore else None,
                "vms": [{
                    "vc_uuid": VC_A, "vm_uuid": vm1, "run_id": RUN_ID, "name": "app01", "vcenter": "sitea-vc01",
                    "moid": "vm-101", "old_cpu": 8, "new_cpu": 4, "old_memory_mb": 32768, "new_memory_mb": 16384,
                    "mode": "shutdown", "mode_reason": "Size decreases.", "warnings": ["The VM has a snapshot."],
                }],
                "refused": [{"vc_uuid": VC_A, "vm_uuid": "bbbb0001-1111-4111-8111-111111111111",
                             "name": "lim01", "code": "SA-RESIZE-14", "why": "CPU limit set."}],
            }
            res_art = {
                "version": 1, "workflow_job": str(wf_id), "apply_job": str(wf_id + 2),
                "stopped": False, "stop_reason": "",
                "results": [{
                    "vc_uuid": VC_A, "vm_uuid": vm1, "name": "app01", "vcenter": "sitea-vc01",
                    "old_cpu": 8, "old_memory_mb": 32768, "new_cpu": 4, "new_memory_mb": 16384,
                    "final_cpu": 4, "final_memory_mb": 16384, "mode": "shutdown", "outcome": "changed",
                    "code": "", "why": "", "minutes": 2.4,
                }],
            } if with_res else {}
            aap.wfs[wf_id] = {
                "id": wf_id, "type": "workflow_job", "name": "VM - resize (approved)", "status": apply_status,
                "failed": apply_status != "successful",
                "summary_fields": {"workflow_job_template": {"id": 55, "name": "VM - resize (approved)"}},
            }
            aap.nodes[wf_id] = {"next": None, "results": [
                {"id": 1, "identifier": "check", "job": wf_id + 1, "summary_fields": {
                    "unified_job_template": {"name": "VM - resize - check", "unified_job_type": "job"},
                    "job": {"id": wf_id + 1, "type": "job", "status": "successful", "failed": False}}},
                {"id": 2, "identifier": "approve", "job": wf_id + 100, "summary_fields": {
                    "unified_job_template": {"name": "Resize exactly these VMs now?", "unified_job_type": "workflow_approval"},
                    "job": {"id": wf_id + 100, "type": "workflow_approval", "status": "successful", "failed": False}}},
                {"id": 3, "identifier": "apply", "job": wf_id + 2, "summary_fields": {
                    "unified_job_template": {"name": "VM - resize - apply", "unified_job_type": "job"},
                    "job": {"id": wf_id + 2, "type": "job", "status": apply_status, "failed": apply_status != "successful"}}},
            ]}
            aap.jobs[wf_id + 1] = {
                "id": wf_id + 1, "type": "job", "status": "successful", "launch_type": "workflow",
                "playbook": "playbooks/vm_resize_check.yml",
                "artifacts": {"vm_resize_plan": plan, "site_approval_summary": job_resize.summary(plan)},
            }
            aap.jobs[wf_id + 2] = {
                "id": wf_id + 2, "type": "job", "status": apply_status, "launch_type": "workflow", "job_type": "run",
                "summary_fields": {"source_workflow_job": {"id": wf_id}},
                "playbook": "playbooks/vm_resize_apply.yml",
                "artifacts": {"vm_resize_result": res_art} if with_res else {},
            }

        seed_wf(501, apply_status="successful", with_res=True)
        cdp.js("document.getElementById('rz-submit').click()")
        self.assertTrue(cdp.wait_js("location.pathname.endsWith('/jobs/501') && !!document.querySelector('.rz-result-table')", timeout=15))
        self.assertIn("Put the old size back", cdp.js("document.getElementById('jd').innerText"))
        self._check_all_themes_widths(cdp, "job-done")

        # 3. Click Put the old size back -> locked restore page with Leave off
        cdp.js("document.querySelector('.rz-result-table a.gl-btn').click()")
        self.assertTrue(cdp.wait_js("!!document.getElementById('rz-restore-note')", timeout=15))
        self.assertTrue(cdp.js("document.querySelector('[data-rz-cpu]').disabled && document.querySelector('[data-rz-mem]').disabled"))
        self.assertTrue(cdp.js("!!document.querySelector('[data-rz-leave]')"))
        self._check_all_themes_widths(cdp, "restore-page")

        # 4. Cancelled job shows no restore button
        seed_wf(520, apply_status="canceled", with_res=False)
        cdp.go(base + "/portal/jobs/520")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.rz-cancel-note')", timeout=15))
        self.assertNotIn("Put the old size back \u203a", cdp.js("document.getElementById('jd').innerText"))

        # 5. Restore result offers no further restore
        seed_wf(530, apply_status="successful", with_res=True, is_restore=True)
        cdp.go(base + "/portal/jobs/530")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.rz-result-table')", timeout=15))
        self.assertIn("no further restore is offered", cdp.js("document.getElementById('jd').innerText"))

        # 6. Generic /actions/vm_resize shows link, no raw JSON
        cdp.go(base + "/portal/actions/vm_resize")
        self.assertTrue(cdp.wait_js("document.body.innerText.includes('Start this from VI & NetApp')", timeout=15))
        self.assertFalse(cdp.js("!!document.querySelector('main textarea, textarea[name=\"vm_resize_request\"]')"))
        self.assertNotIn("vm_resize_request", cdp.js("document.querySelector('main').innerHTML"))

        self.assertEqual(cdp.js("window.__errs"), [])


if __name__ == "__main__":
    unittest.main()
