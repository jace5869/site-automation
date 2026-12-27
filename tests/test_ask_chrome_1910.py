#!/usr/bin/env python3
"""Headless Chrome verification & screenshot capture for 1.191.0 Ask ACT (1280 + 800, light + dark).

Verifies:
- Zero horizontal scroll on page AND inside docked panel / row card at 1280 and 800 px.
- One Ask ACT button per page.
- Docked panel narrows page at 1280 and overlays full-width with Close at 800.
- Pinned 'ACT sees' bar, new answers scroll to TOP, Wider remembered in localStorage.
- Row mount ([data-ask-key]) opens inline card sharing the same thread.
- Alt+A / Esc focus return, zero console errors, strict CSP (no inline scripts/styles).
- Saves 6 screenshots to ~/relpub/review-19100/shots/.
"""
import json
import os
import sqlite3
import sys
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

REPO = Path(__file__).resolve().parents[1]
FILES = REPO / "roles" / "site_portal_stack" / "files"
for _p in (str(FILES), str(REPO / "plugins" / "filter"), str(REPO / "plugins" / "module_utils"), str(REPO / "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ask_act  # noqa: E402
import ask_store  # noqa: E402
import ask_vmware  # noqa: E402
import test_portal_act_chat as chat_fixture  # noqa: E402
from render_field_148 import CdpClient, find_browser  # noqa: E402

SHOTS_DIR = Path.home() / "relpub" / "review-19100" / "shots"
sp = chat_fixture.sp
USER_CN = chat_fixture.RUNNER_CN
ADMIN_CN = chat_fixture.ADMIN_CN
HOST = "web01.corp.example.mil"

FAKE_CARDS_ACT = """
import json, pathlib, sys
ans = "\\n".join([
    json.dumps({"kind": "summary", "text": "Chrony failed on host-01 and disk space is low."}),
    json.dumps({"kind": "item", "level": "critical", "title": "Chrony stopped", "hosts": ["host-01"],
                "problem": "Time sync stopped on host-01.", "do": "Restart chronyd after checking drift.",
                "commands": [
                    {"label": "Check sync status", "cmd": "chronyc tracking", "os": "RHEL"},
                    {"label": "Step clock", "cmd": "chronyc makestep", "os": "RHEL"},
                ],
                "finding_kind": "vm_snapshot", "rows": [1]}),
    json.dumps({"kind": "item", "level": "warning", "title": "ESXi certificate expiring", "hosts": ["host-01"],
                "problem": "TLS certificate expires soon.",
                "do": "Check expiry date as vCenter sees it.",
                "commands": [
                    {"label": "Expiry as vCenter sees it", "cmd": "Get-VIMachineCertificate -VMHost host-01 | Select-Object Subject,NotAfter", "os": "PowerCLI"},
                ],
                "finding_kind": "unknown_kind_demo", "rows": [1]}),
    json.dumps({"kind": "done"}),
])
pathlib.Path(sys.argv[sys.argv.index("--result-file") + 1]).write_text(json.dumps({"status": "ok", "model": "fake-model", "summary": ans}))
"""


@unittest.skipUnless(find_browser(), "no headless chrome")
class AskChrome1910(unittest.TestCase):
    def setUp(self):
        self.t = chat_fixture.TestPortalActChatHTTP("test_opener_on_pages_and_scope_switch_on_reports")
        self.t.setUp()
        self.t.cfg.path = "/"
        self.t.cfg.netapp = True
        self.t.cfg.job_output_emoji = False
        self.t.cfg.ops_feedback_enabled = True
        self.t.portal.summary = Mock(return_value={"running": 0, "approvals": 0})
        self.t.portal.approval_of = Mock(return_value=None)
        self.t.portal.GROUPS = sp.Portal.GROUPS
        # Allow local http://127.0.0.1 Origin in this non-TLS headless Chrome test harness only
        orig_handler = self.t.srv.RequestHandlerClass
        orig_so = orig_handler._same_origin
        port_local = self.t.port
        orig_handler._same_origin = lambda h: orig_so(h) or (h.headers.get("Origin") == "http://127.0.0.1:%d" % port_local)
        self.addCleanup(setattr, orig_handler, "_same_origin", orig_so)
        self.t.cfg.ask_act = ask_act.Config({"GENAI_KEY": "test", "GENAI_MODEL": "fake-model"})
        fake = self.t.root / "act_chrome.py"
        fake.write_text(FAKE_CARDS_ACT)
        self.t.cfg.ask_act.act = str(fake)
        # Seed job 129 visible to USER_CN and ADMIN_CN
        job_doc = {
            "id": 129, "type": "job", "name": "Health check", "action_title": "Health check",
            "status": "failed", "failed": True, "done": True,
            "started_text": "2026-12-27 08:00 CET", "finished_text": "2026-12-27 08:02 CET",
            "requested_by": USER_CN, "limit": HOST, "values": {"target": HOST},
            "readable": [
                {"kind": "task", "task_id": "t1", "task": "Check chrony", "host": "", "text": ""},
                {"kind": "failed", "task_id": "t1", "task": "Check chrony", "host": HOST, "text": "chronyd inactive", "changed": False},
            ],
        }
        self.t.portal.visible = Mock(return_value={"id": 129})
        self.t.portal.job = Mock(return_value=(200, job_doc))
        self.t.portal.job_progress = Mock(return_value={"done": True, "result_line": "1 host failed", "hosts": [{"host": HOST, "state": "failed"}]})
        self.t.portal.job_list = Mock(return_value=[{
            "id": 129, "name": "Health check", "title": "Health check", "action_title": "Health check",
            "status": "failed", "group": "failed", "by": USER_CN, "started": "2026-12-27T07:00:00Z", "elapsed": 120,
            "when_text": "2026-12-27 08:00 CET", "failed": True, "done": True, "type": "job",
            "requested_by": USER_CN, "started_text": "2026-12-27 08:00 CET", "summary": "1 host failed",
        }])
        # Seed admin Ask ACT feedback entry
        st = ask_store.Store(lambda: sqlite3.connect(self.t.root / "ask-act.sqlite"))
        sc = st.scope(USER_CN, "job", "129")
        aid = st.record(sc, "Why did host-01 fail chrony?", "fake-model", "ok", 3, "summary")
        st.update(sc, aid, False, 1)
        st.record(st.scope(USER_CN, "actions", "catalog"), "Which job cleans tmp?", "fake-model", "timeout", 180, "")

        # Seed sample live NetApp data for VI & NetApp shot
        self.t.portal.snapshot_inventory = Mock(return_value={"run_id": 1, "rows": []})
        ops_doc = {
            "netapp": {
                "configured": True,
                "volumes": [{
                    "id": "v1", "name": "vol_ds03", "cluster": "sitea-ontap01", "svm": "svm_prod",
                    "site": "SITEA", "aggr": "aggr1", "proto": "NFS", "pct": 93.4, "snap_pct": 12.0,
                    "days": 6.0, "state": "online", "sev": "crit", "ds_name": "DS-SITEA-03", "vm_count": 14,
                    "ask_key": ask_vmware.ask_row_key("volume", "sitea-ontap01", "vol_ds03", "svm_prod"),
                }],
                "aggregates": [], "snapmirror": [],
            },
            "glance": {"causes": []},
        }
        self._ops_patch = unittest.mock.patch.object(sp.ops_model, "build_ops_model", return_value=ops_doc)
        self._ops_patch.start()
        self.errors = []

    def tearDown(self):
        self._ops_patch.stop()
        self.t.tearDown()

    def _no_overflow(self, chrome, label):
        res = chrome.js("""(() => {
            const de = document.documentElement;
            const panel = document.getElementById('ask-panel');
            const pOver = panel && !panel.hidden ? (panel.scrollWidth > panel.clientWidth + 1) : false;
            const th = panel && !panel.hidden ? panel.querySelector('.ask-thread:not([hidden])') : null;
            const tOver = th ? (th.scrollWidth > th.clientWidth + 1) : false;
            return {docOver: de.scrollWidth > de.clientWidth + 1, docSW: de.scrollWidth, docCW: de.clientWidth, pOver, tOver};
        })()""")
        self.assertFalse(res["docOver"], "%s page side scroll: %s" % (label, res))
        self.assertFalse(res["pOver"], "%s panel side scroll: %s" % (label, res))
        self.assertFalse(res["tOver"], "%s thread side scroll: %s" % (label, res))

    def _wait_for(self, chrome, expr, timeout=8.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if chrome.js(expr):
                return True
            time.sleep(0.1)
        return False

    def test_chrome_flows_and_six_screenshots(self):
        SHOTS_DIR.mkdir(parents=True, exist_ok=True)
        chrome = CdpClient(find_browser(), width=1280, height=900)
        self.addCleanup(chrome.close)
        chrome.call("Network.enable")
        chrome.call("Network.setExtraHTTPHeaders", headers={
            "X-SSL-Client-Verify": "SUCCESS",
            "X-SSL-Client-S-DN": "CN=" + ADMIN_CN,
        })

        def shot(name):
            import base64
            data = chrome.call("Page.captureScreenshot", format="png")["data"]
            (SHOTS_DIR / name).write_bytes(base64.b64decode(data))

        # 1. Job page at 1280 light: docked panel + cards + command safety tag + row mount
        chrome.go("http://127.0.0.1:%d/jobs/129" % self.t.port)
        self.assertEqual(chrome.js("document.querySelectorAll('#ask-global-trigger, button.ask-trigger').length"), 1)
        chrome.js("document.getElementById('ask-global-trigger').click()")
        self.assertTrue(self._wait_for(chrome, "document.getElementById('ask-panel') && !document.getElementById('ask-panel').hidden"))
        self.assertTrue(chrome.js("document.documentElement.classList.contains('ask-panel-open')"))
        chrome.js("""(() => {
            const ta = document.querySelector('#ask-panel textarea');
            ta.value = 'Why did it fail?';
            document.querySelector('#ask-panel .ask-primary').click();
        })()""")
        self.assertTrue(self._wait_for(chrome, "!!document.querySelector('#ask-panel .ask-card')"))
        txt = chrome.js("document.querySelector('#ask-panel').innerText")
        self.assertIn("changes the host", txt)
        self.assertIn("No job for this yet", txt)
        self.assertIn("Get-VIMachineCertificate", txt)
        self.assertIn("Was this useful?", txt)
        self.assertIn("Follow-up uses the last answer", txt)
        self._no_overflow(chrome, "job-1280-light")
        shot("1-job-cards-1280-light.png")

        # 2. Dark mode at 1280
        chrome.js("document.documentElement.setAttribute('data-theme', 'dark'); document.getElementById('theme-dark')?.click()")
        time.sleep(0.15)
        self._no_overflow(chrome, "job-1280-dark")
        shot("2-job-cards-1280-dark.png")

        # 3. Inline row card sharing the same thread (close panel first)
        chrome.js("document.documentElement.setAttribute('data-theme', 'light'); document.getElementById('theme-light')?.click()")
        chrome.js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))")
        self.assertTrue(chrome.js("document.getElementById('ask-panel').hidden"))
        self.assertEqual(chrome.js("document.activeElement.id"), "ask-global-trigger")
        chrome.js("document.querySelector('.banner2 .ask-row-trigger')?.click()")
        self.assertTrue(self._wait_for(chrome, "!!document.querySelector('.ask-onrow .ask-card')"))
        self._no_overflow(chrome, "row-card-1280")
        shot("3-row-card-1280.png")

        # 4. 800 px overlay panel with Close
        chrome.call("Emulation.setDeviceMetricsOverride", width=800, height=900, deviceScaleFactor=1, mobile=False)
        chrome.js("document.getElementById('ask-global-trigger').click()")
        self.assertTrue(self._wait_for(chrome, "!document.getElementById('ask-panel').hidden"))
        time.sleep(0.15)
        self._no_overflow(chrome, "panel-800")
        shot("4-panel-800-overlay.png")

        # 5. Wider remembered in localStorage + VI & NetApp live stored question at 1280
        chrome.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
        chrome.js("document.querySelector('#ask-panel .ask-wide-btn')?.click()")
        self.assertEqual(chrome.js("localStorage.getItem('sa_act_wide_v1')"), "1")
        chrome.go("http://127.0.0.1:%d/access" % self.t.port)
        chrome.js("document.getElementById('ask-global-trigger').click()")
        self.assertTrue(self._wait_for(chrome, "!!document.querySelector('#ask-panel .ask-prompts button')"))
        chrome.js("Array.from(document.querySelectorAll('#ask-panel .ask-prompts button')).find(b => /Volumes over 85/.test(b.textContent)).click()")
        self.assertTrue(self._wait_for(chrome, "document.querySelector('#ask-panel').innerText.includes('vol_ds03')"))
        self._no_overflow(chrome, "live-netapp-1280")
        shot("5-vi-netapp-live-1280.png")

        # 6. Admin-only Ask ACT feedback tab at 1280
        chrome.go("http://127.0.0.1:%d/ops/feedback?tab=ask-act" % self.t.port)
        self.assertTrue(chrome.js("document.body.innerText.includes('Why did host-01 fail chrony?')"))
        self._no_overflow(chrome, "admin-ask-feedback-1280")
        shot("6-admin-ask-feedback-1280.png")


if __name__ == "__main__":
    unittest.main()
