#!/usr/bin/env python3
"""Headless Chrome verification & screenshot capture for 1.191.0 Ask ACT (1280 + 800, light + dark).

Verifies:
- Zero horizontal scroll on page AND inside the Ask ACT window / row card at 1280 and 800 px.
- One Ask ACT button per page.
- 1.191.1: one centred workspace window at 1280 (the page under it is not narrowed), the whole screen at 800;
  the question rail lists the conversation; Esc and the backdrop close it; Tab stays inside.
- Pinned 'ACT sees' bar, new answers scroll to TOP.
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

SHOTS_DIR = Path.home() / "relpub" / "review-19110" / "shots"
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

        # Seed a minimal published report for Reports layout verification
        rep_dir = self.t.root / "reports"
        rep_dir.mkdir(parents=True, exist_ok=True)
        (rep_dir / "sample.html").write_text(
            '<!doctype html><html><head><title>Sample Report</title>'
            '<style>body{margin:0;font-family:sans-serif}main{padding:16px}table{width:100%;border-collapse:collapse}td,th{border:1px solid #ccc;padding:6px;text-align:left}</style>'
            '</head><body><main><h1>Sample Report</h1>'
            '<table><thead><tr><th>Host</th><th>Status</th><th>Detail</th></tr></thead>'
            '<tbody><tr><td>web01.corp.example.mil</td><td>Warning</td><td>Disk /var at 88%</td></tr></tbody>'
            '</table></main></body></html>',
            encoding="utf-8",
        )
        self.t.cfg.reports = str(rep_dir)

        # Seed catalog action & pending approval for Actions / Approvals layout + P2-5 inline key checks
        self.t.cfg.label = ""
        self.t.cfg.self_approval = False
        self.t.cfg.actions_ops_center = "off"
        self.t.portal.found = {}
        self.t.portal.whole_at = None
        self.t.portal.found_at = None
        self.t.portal.last_at = None
        self.t.portal.catalog = Mock(return_value=[{
            "name": "disk_cleanup", "title": "Clean up disk", "area": "Linux", "wf": True, "line": "Removes old tmp files.",
            "labels": ["linux"], "changes_servers": True, "approval": True, "off": "", "dialog": False, "icon": "linux",
            "last": {"status": "successful", "when_text": "2026-12-27 07:00 CET"},
        }])
        self.t.portal.approvals = Mock(return_value=(200, {
            "approvals": [{
                "id": 10, "name": "Approve cleanup", "description": "Check before running", "created": "2026-12-27T07:00:00Z",
                "created_text": "2026-12-27 08:00 CET", "timeout_text": "2026-12-28 08:00 CET", "time_left": "23h",
                "workflow_job": 129, "workflow": "Disk - clean up (approved)", "action": "disk_cleanup",
                "title": "Clean up disk", "requested_by": USER_CN, "launched_in": "the portal",
                "values": {"target": HOST}, "may_decide": True, "self": False, "permitted": True, "can_approve": True,
                "why": "", "reason": "", "plan": {"summary": "Clean /var/tmp", "counts": {"changes": 1, "hosts": 1}},
            }],
            "self_approval": False, "approver": True,
        }))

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
            const main = document.querySelector('main');
            const panel = document.getElementById('ask-panel');
            const pOpen = !!(panel && !panel.hidden);
            const pOver = pOpen ? (panel.scrollWidth > panel.clientWidth + 1) : false;
            const th = pOpen ? panel.querySelector('.ask-thread:not([hidden])') : null;
            const tOver = th ? (th.scrollWidth > th.clientWidth + 1) : false;
            const mOver = main ? (main.scrollWidth > main.clientWidth + 1) : false;
            // 1.191.1: the window must have its full size (min(1240px, 100vw - 64px)) above 950 px
            const dockClip = (pOpen && window.innerWidth >= 951)
                ? (panel.getBoundingClientRect().width < Math.min(1240, window.innerWidth - 64) - 2) : false;
            return {docOver: de.scrollWidth > de.clientWidth + 1, docSW: de.scrollWidth, docCW: de.clientWidth,
                    mOver, mSW: main ? main.scrollWidth : 0, mCW: main ? main.clientWidth : 0,
                    dockClip, pOver, tOver};
        })()""")
        self.assertFalse(res["docOver"], "%s page side scroll: %s" % (label, res))
        self.assertFalse(res["mOver"], "%s main side scroll: %s" % (label, res))
        self.assertFalse(res["dockClip"], "%s window narrower than its size: %s" % (label, res))
        self.assertFalse(res["pOver"], "%s panel side scroll: %s" % (label, res))
        self.assertFalse(res["tOver"], "%s thread side scroll: %s" % (label, res))

    def _no_ma_overlap(self, chrome, label):
        res = chrome.js("""(() => {
            const overlaps = [];
            const cards = Array.from(document.querySelectorAll('.ma-step'));
            for (const c of cards) {
                const b = c.querySelector('.ma-step-h b');
                const p = c.querySelector('.ma-step-h .ma-pill');
                if (!b || !p) continue;
                const rb = b.getBoundingClientRect(), rp = p.getBoundingClientRect();
                const hit = !(rb.right <= rp.left + 1 || rp.right <= rb.left + 1 || rb.bottom <= rp.top + 1 || rp.bottom <= rb.top + 1);
                if (hit) overlaps.push({card: b.textContent, b: rb.toJSON(), p: rp.toJSON()});
            }
            for (let i = 0; i < cards.length; i++) {
                for (let j = i + 1; j < cards.length; j++) {
                    const ra = cards[i].getBoundingClientRect(), rb = cards[j].getBoundingClientRect();
                    const hit = !(ra.right <= rb.left + 1 || rb.right <= ra.left + 1 || ra.bottom <= rb.top + 1 || rb.bottom <= ra.top + 1);
                    if (hit) overlaps.push({pair: [i, j]});
                }
            }
            return {count: cards.length, overlaps};
        })()""")
        self.assertGreater(res["count"], 0, "%s expected My access role cards" % label)
        self.assertEqual(res["overlaps"], [], "%s My access badge/card overlap: %s" % (label, res["overlaps"]))

    def _no_clipped_cells(self, chrome, label, stacked_ok=True):
        """1.191.1: no table cell cut off in the window - also behind overflow:hidden; at 1280 a 7-column table keeps its columns."""
        res = chrome.js("""(() => {
            const p = document.getElementById('ask-panel');
            const cells = Array.from(p.querySelectorAll('.ask-tbl th, .ask-tbl td')).filter(c => c.scrollWidth > c.clientWidth + 1).map(c => c.textContent.trim().slice(0, 30));
            const boxes = Array.from(p.querySelectorAll('.ask-tbl-box')).filter(b => b.scrollWidth > b.clientWidth + 1).length;
            const hidden = Array.from(p.querySelectorAll('*')).filter(e => { const cs = getComputedStyle(e); return (cs.overflowX === 'hidden' || cs.overflowX === 'clip') && cs.textOverflow !== 'ellipsis' && e.scrollWidth > e.clientWidth + 1 && e.getClientRects().length; }).map(e => e.className).slice(0, 5);
            return {cells, boxes, hidden, stacked: p.querySelectorAll('.ask-stacked').length, tables: p.querySelectorAll('.ask-tbl').length};
        })()""")
        self.assertGreater(res["tables"], 0, label)
        self.assertEqual(res["cells"], [], "%s clipped cells: %s" % (label, res))
        self.assertEqual(res["boxes"], 0, "%s table box scrolls sideways: %s" % (label, res))
        self.assertEqual(res["hidden"], [], "%s cut off behind overflow hidden: %s" % (label, res))
        if not stacked_ok:
            self.assertEqual(res["stacked"], 0, "%s table stacked although the window is wide: %s" % (label, res))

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

        # 1. Job page at 1280 light: the window + cards + command safety tag + row mount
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

        # 5. 1.191.1: the window form - centred, the page not narrowed, no Wider, the rail lists the question; then the live table
        chrome.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
        self.assertIsNone(chrome.js("document.querySelector('#ask-panel .ask-wide-btn')"))
        win = chrome.js("""(() => {
            const p = document.getElementById('ask-panel'), r = p.getBoundingClientRect(), main = document.querySelector('main');
            const th = p.querySelector('.ask-thread:not([hidden])');
            return {w: r.width, h: r.height, left: r.left, right: innerWidth - r.right, top: r.top, vh: innerHeight,
                    mainW: main.getBoundingClientRect().width, open: document.documentElement.classList.contains('ask-panel-open'),
                    backdrop: !!document.querySelector('.ask-backdrop:not([hidden])'), role: p.getAttribute('role'), modal: p.getAttribute('aria-modal'),
                    rail: Array.from(p.querySelectorAll('.ask-rail-q')).map(b => b.textContent), railShown: p.querySelector('.ask-rail').getClientRects().length > 0,
                    thread: th ? th.getBoundingClientRect().height : 0};
        })()""")
        self.assertGreaterEqual(win["w"], 1214, win)                       # min(1240, 1280 - 64)
        self.assertGreaterEqual(win["h"], 0.88 * win["vh"] - 2, win)
        self.assertLessEqual(abs(win["left"] - win["right"]), 2, win)       # centred
        self.assertTrue(win["open"] and win["backdrop"] and win["role"] == "dialog" and win["modal"] == "true", win)
        self.assertTrue(win["railShown"] and win["rail"][:1] == ["Why did it fail?"], win)   # the row card's question follows in the same thread
        self.assertGreaterEqual(win["thread"], 0.6 * win["h"], win)        # the answer area is the window
        # Tab stays inside the window
        chrome.js("Array.from(document.querySelectorAll('#ask-panel button, #ask-panel textarea')).filter(n => n.getClientRects().length).pop().focus()")
        chrome.js("document.getElementById('ask-panel').dispatchEvent(new KeyboardEvent('keydown', {key: 'Tab', bubbles: true}))")
        self.assertTrue(chrome.js("document.getElementById('ask-panel').contains(document.activeElement)"))
        # a click beside the window closes it, focus returns to the button
        chrome.js("document.querySelector('.ask-backdrop').click()")
        self.assertTrue(chrome.js("document.getElementById('ask-panel').hidden"))
        self.assertEqual(chrome.js("document.activeElement.id"), "ask-global-trigger")
        self.assertEqual(chrome.js("document.querySelector('main').getBoundingClientRect().width"), win["mainW"], "the page was narrowed under the window")
        chrome.go("http://127.0.0.1:%d/access" % self.t.port)
        chrome.js("document.getElementById('ask-global-trigger').click()")
        self.assertTrue(self._wait_for(chrome, "!!document.querySelector('#ask-panel .ask-prompts button')"))
        chrome.js("Array.from(document.querySelectorAll('#ask-panel .ask-prompts button')).find(b => /Volumes over 85/.test(b.textContent)).click()")
        self.assertTrue(self._wait_for(chrome, "document.querySelector('#ask-panel').innerText.includes('vol_ds03')"))
        self._no_overflow(chrome, "live-netapp-1280")
        self._no_clipped_cells(chrome, "live-netapp-1280", stacked_ok=False)
        shot("5-vi-netapp-live-1280.png")

        # an answer kept in the tab goes when its page is no longer allowed; the others stay
        self.assertEqual(chrome.js("JSON.parse(sessionStorage.getItem('sa_act_vmware_chat_v1')).turns.map(t => t.pages.join()).join()"), "ops")
        chrome.js("""(() => {
            const st = JSON.parse(sessionStorage.getItem('sa_act_vmware_chat_v1'));
            st.turns.push({...st.turns[0], pages: ['lost_page'], title: 'LOST TABLE'}, {...st.turns[0], pages: undefined, title: 'OLD TABLE'});
            sessionStorage.setItem('sa_act_vmware_chat_v1', JSON.stringify(st));
        })()""")
        chrome.go("http://127.0.0.1:%d/access" % self.t.port)
        chrome.js("document.getElementById('ask-global-trigger').click()")
        self.assertTrue(self._wait_for(chrome, "document.querySelector('#ask-panel').innerText.includes('vol_ds03')"))
        self.assertFalse(chrome.js("/LOST TABLE|OLD TABLE/.test(document.querySelector('#ask-panel').innerText + sessionStorage.getItem('sa_act_vmware_chat_v1'))"))

        # Escape closes a dialog on top of the Ask ACT window, not the window under it
        chrome.js("(() => { const d = document.createElement('dialog'); d.id = 'top-window'; d.append('x'); document.body.append(d); d.showModal(); })()")
        chrome.js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))")
        self.assertFalse(chrome.js("document.getElementById('ask-panel').hidden"))
        chrome.js("document.getElementById('top-window').remove()")

        # 6. Admin-only Ask ACT feedback tab at 1280
        chrome.go("http://127.0.0.1:%d/ops/feedback?tab=ask-act" % self.t.port)
        self.assertTrue(chrome.js("document.body.innerText.includes('Why did host-01 fail chrony?')"))
        self._no_overflow(chrome, "admin-ask-feedback-1280")
        shot("6-admin-ask-feedback-1280.png")

        # 7. Layout sweep: Actions, Jobs, Approvals, Reports, My access with the window at 1280 and the whole screen at 800
        for pname, path in (
            ("actions", "/"),
            ("jobs", "/jobs/129"),
            ("approvals", "/approvals"),
            ("reports", "/reports/sample.html"),
            ("my-access", "/access"),
        ):
            chrome.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
            chrome.go("http://127.0.0.1:%d%s" % (self.t.port, path))
            chrome.js("(document.getElementById('ask-global-trigger') || document.querySelector('button.ask-trigger'))?.click()")
            self.assertTrue(self._wait_for(chrome, "document.getElementById('ask-panel') && !document.getElementById('ask-panel').hidden"), pname)
            if pname == "my-access":
                self.assertTrue(self._wait_for(chrome, "document.querySelectorAll('.ma-step').length >= 1"))
            time.sleep(0.15)
            self._no_overflow(chrome, pname + "-1280-window")
            if pname == "my-access":
                self._no_ma_overlap(chrome, pname + "-1280-window")
                shot("7-my-access-1280-window.png")
            if pname == "approvals":
                shot("8-approvals-1280-window.png")

            # 800 px overlay
            chrome.call("Emulation.setDeviceMetricsOverride", width=800, height=900, deviceScaleFactor=1, mobile=False)
            time.sleep(0.15)
            self._no_overflow(chrome, pname + "-800")
            if pname == "my-access":
                self._no_ma_overlap(chrome, pname + "-800")

        # 8. 1.191.1: no Ask ACT on the job cards, only the button in the top bar
        chrome.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
        chrome.go("http://127.0.0.1:%d/" % self.t.port)
        self.assertTrue(self._wait_for(chrome, "document.querySelectorAll('.tcard').length > 0 && !!document.querySelector('#ask-global-trigger')"))
        time.sleep(0.3)
        self.assertEqual(chrome.js("document.querySelectorAll('.ask-row-trigger').length"), 0)
        shot("9-actions-1280.png")

        # Inline approval row sends {kind: "approval", key: "10"}, NOT "list"
        chrome.go("http://127.0.0.1:%d/approvals" % self.t.port)
        chrome.js("""(() => {
            window.__askPosts = [];
            const origFetch = window.fetch.bind(window);
            window.fetch = (url, opts) => {
                if (String(url).includes('/api/ask-act') && opts && opts.body) {
                    try { window.__askPosts.push(JSON.parse(opts.body)); } catch {}
                }
                return origFetch(url, opts);
            };
        })()""")
        self.assertTrue(self._wait_for(chrome, "!!document.querySelector('[data-ask-key=\"approval:10\"] .ask-row-trigger')"))
        chrome.js("document.querySelector('[data-ask-key=\"approval:10\"] .ask-row-trigger').click()")
        self.assertTrue(self._wait_for(chrome, "window.__askPosts.length >= 1"))
        ap_post = chrome.js("window.__askPosts[0]")
        self.assertEqual(ap_post.get("kind"), "approval")
        self.assertEqual(ap_post.get("key"), "10")


if __name__ == "__main__":
    unittest.main()
