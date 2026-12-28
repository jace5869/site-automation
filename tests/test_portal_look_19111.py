#!/usr/bin/env python3
"""1.191.1 look and format rules the user reported (server side, no browser):

- the top bar offers To fix / Find a host only on the pages they belong to
- a job's banner carries the Ask ACT mount point only when the run is over and went wrong
- a job card in an answer says Read-only only for a job whose name says it reads
- a To fix source that could not be read is named once
"""
import os
import sys
import time
import unittest
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in ("roles/site_portal_stack/files", "plugins/filter", "plugins/module_utils", "tests"):
    if os.path.join(ROOT, _p) not in sys.path:
        sys.path.insert(0, os.path.join(ROOT, _p))

import ask_vmware  # noqa: E402
import site_portal as sp  # noqa: E402
import to_fix  # noqa: E402

CN = "DOE.JANE.Q.1234567890"
HOST = "web01.corp.example.mil"

# page id -> (To fix shown, its data-only filter, Find a host shown)
BAR = {
    "home": (True, "", True), "actions": (True, "", True), "action": (False, None, True), "jobs": (True, "jobs", True),
    "insights": (True, "tickets", False), "snapshots": (True, "ops", False), "snapmirror": (True, "ops", False),
    "containers": (False, None, True),
    "ops": (False, None, False), "netapp": (False, None, False), "approvals": (False, None, False), "zta": (False, None, False),
    "demands": (False, None, False), "ad": (False, None, False), "access": (False, None, False), "admin": (False, None, False),
    "docs": (False, None, False), "sitemap": (False, None, False), "wall-feedback": (False, None, False),
    "ops-feedback": (False, None, False), "message": (False, None, False),
}


class BarTools(unittest.TestCase):
    def setUp(self):
        self.cfg = sp.Config({"PORTAL_TIME_ZONE": "Europe/Berlin"})

    def test_each_page_gets_only_its_tools(self):
        for page, (fix, only, find) in BAR.items():
            html = sp.shell(self.cfg, "T", "<main></main>", CN, page=page)
            self.assertEqual('class="tofix-trigger"' in html, fix, page)
            if fix:
                self.assertIn('class="tofix-trigger" data-only="%s"' % only, html, page)
            self.assertEqual('id="b-find"' in html, find, page)

    def test_start_page_has_no_separate_to_fix_button(self):
        self.cfg.configured_start = True
        for page in ("home", "actions", "jobs"):
            self.assertNotIn("tofix-trigger", sp.shell(self.cfg, "T", "<main></main>", CN, page=page), page)

    def test_lists_match_the_rules(self):
        self.assertNotIn("ops", sp.FIND_PAGES)          # VI & NetApp has its own finder under the title
        self.assertNotIn("ops", sp.FIX_PAGES)           # and its own first list
        self.assertEqual(sp.FIX_PAGES["jobs"], "jobs")
        self.assertEqual(sp.FIX_PAGES["insights"], "tickets")


def job_doc(status, wf=False):
    return {"id": 59, "type": "workflow_job" if wf else "job", "name": "Disk check", "action_title": "Disk check", "status": status,
            "requested_by": CN, "limit": HOST, "values": {"target": HOST}, "readable": [], "started_text": "2026-12-27 08:00 CET",
            "finished_text": "", "failed": status in ("failed", "error"), "done": status not in ("running", "pending", "waiting")}


def pane(status, progress, wf=False):
    cfg = sp.Config({"PORTAL_TIME_ZONE": "Europe/Berlin"})
    cfg.act_enabled = True
    stub = SimpleNamespace(GROUPS=sp.Portal.GROUPS, actions={}, token=lambda cn: "t", approval_of=lambda *a: None,
                           visible=lambda *a: {"id": 59}, job=lambda *a: (200, job_doc(status, wf)), job_progress=lambda *a: progress)
    return sp.job_pane_html(cfg, stub, CN, 59)


class JobBannerAsk(unittest.TestCase):
    def banner(self, html):
        start = html.index('class="banner2')
        return html[html.rfind("<div", 0, start):html.index(">", start) + 1]

    def test_running_waiting_and_clean_runs_have_no_mount_point(self):
        for name, status, pg, wf in (("running", "running", {"done": False, "now": "Check chrony", "steps": []}, False),
                                     ("waiting", "running", {"done": False, "steps": [{"word": "Waiting for approval", "name": "Approve", "type": "approval",
                                                                                      "status": "pending", "note": "", "job": None}]}, True),
                                     ("success", "successful", {"done": True, "hosts_line": "1 host OK"}, False)):
            html = pane(status, pg, wf)
            self.assertNotIn("data-ask-key", self.banner(html), name)
            self.assertNotIn('data-ask-key="job:', html, name)

    def test_failed_run_has_one_mount_point_on_the_banner(self):
        for status in ("failed", "error", "canceled"):
            html = pane(status, {"done": True, "result_line": "1 host failed"})
            self.assertIn('data-ask-key="job:59"', self.banner(html), status)
            self.assertEqual(html.count('data-ask-key="job:59"'), 1, status)

    def test_without_ask_act_nothing_is_mounted(self):
        cfg = sp.Config({"PORTAL_TIME_ZONE": "Europe/Berlin"})
        cfg.act_enabled = False
        stub = SimpleNamespace(GROUPS=sp.Portal.GROUPS, actions={}, token=lambda cn: "t", approval_of=lambda *a: None,
                               visible=lambda *a: {"id": 59}, job=lambda *a: (200, job_doc("failed")), job_progress=lambda *a: {"done": True})
        self.assertNotIn("data-ask-key", sp.job_pane_html(cfg, stub, CN, 59))


class JobBadges(unittest.TestCase):
    def test_a_job_that_changes_things_is_never_read_only(self):
        for name in ("NetApp - delete snapshots", "NetApp - expand a volume", "VM - restart", "Linux - disk cleanup"):
            self.assertEqual(ask_vmware._job_badges(name), ["Changes things"], name)
        self.assertEqual(ask_vmware._job_badges("NetApp - expand a volume", {"approval": True}), ["Changes things", "Needs approval"])

    def test_a_job_that_reads_is_read_only(self):
        for name in ("VM - snapshot report", "Capacity planning - estimate", "Health check", "Daily inventory", "NetApp - capacity trends"):
            self.assertEqual(ask_vmware._job_badges(name), ["Read-only"], name)

    def test_approval_wins_over_a_reading_name(self):
        self.assertEqual(ask_vmware._job_badges("Health check", {"approval": True}), ["Changes things", "Needs approval"])


class ToFixSourceLine(unittest.TestCase):
    def test_a_source_that_fails_is_named_once(self):
        def boom():
            raise OSError("down")
        data, _hosts = to_fix.build({"jobs": boom}, 1766900000.0)
        src = [s for s in data["sources"] if s["key"] == "jobs"][0]
        self.assertFalse(src["ok"])
        self.assertEqual(src["why"], "Try again later.")
        line = src["label"] + " could not be read - " + src["why"]        # as site-bar.js prints it
        self.assertEqual(line.lower().count("could not"), 1)
        self.assertEqual(line.count(src["label"]), 1)


def _chrome_ready():
    try:
        import render_field_148 as rf
        return bool(rf.find_browser())
    except Exception:  # noqa: BLE001
        return False


@unittest.skipUnless(_chrome_ready(), "no headless chrome")
class LookInChrome(unittest.TestCase):
    """On real renders at 800 and 1280: feedback tables keep words whole; a job page that refreshes from running into failed
    gets its one Ask ACT button on the banner and had no gap before."""
    STATE = {"status": "running"}

    @classmethod
    def setUpClass(cls):
        import test_no_side_scroll as ns
        from unittest.mock import Mock
        cls.ns, cls.rf = ns, ns.rf
        row = {"id": 59, "title": "Disk check", "status": "running", "group": "running", "status_group": "running", "grp": {"key": "linux", "label": "Linux"},
               "by": CN, "started": "2026-12-27T13:00:00Z", "elapsed": 42, "waiting": ""}

        def job(*a):
            st = cls.STATE["status"]
            return 200, dict(job_doc(st), readable=[{"kind": "task", "task_id": "t1", "task": "Check chrony", "host": "", "text": "", "counter": "1/1"}])

        def progress(*a):
            st = cls.STATE["status"]
            return {"done": st != "running", "result_line": "1 host failed", "now": "Check chrony" if st == "running" else "",
                    "hosts": [{"host": HOST, "state": "failed" if st == "failed" else "running"}]}

        def hook(path, cfg, portal):
            if not getattr(portal, "_look_stubbed", False):
                portal._look_stubbed = True
                portal.job_list = Mock(return_value=[row])
                portal.job = job
                portal.job_progress = progress
                portal.visible = Mock(return_value={"id": 59})
                portal.approval_of = Mock(return_value=None)
            return None
        cls.base, cls.stop = ns.start_full_portal(fixture=hook)
        cls.cdp = ns.rf.CdpClient(ns.rf.find_browser(), width=1280, height=800)

    @classmethod
    def tearDownClass(cls):
        cls.cdp.close()
        cls.stop()

    def open(self, path, width, wait="!!document.querySelector('main')"):
        self.cdp.set_viewport(width, 800)
        self.cdp.go(self.base + path)
        self.assertTrue(self.cdp.wait_js(wait, timeout=15), path)

    def test_feedback_tables_keep_words_whole_at_800(self):
        for path in ("/portal/wall/feedback", "/portal/ops/feedback"):
            for width in (800, 1280):
                self.open(path, width, "!!document.querySelector('table.fbtab tbody tr')")
                res = self.cdp.js("""(() => {
                    const broken = [];
                    for (const td of document.querySelectorAll('table.fbtab td')) {
                        if (td.querySelector('wbr')) continue;                                    // a break point was given on purpose
                        const walker = document.createTreeWalker(td, NodeFilter.SHOW_TEXT);
                        for (let node = walker.nextNode(); node; node = walker.nextNode()) {
                            const t = node.textContent.trim();
                            if (!t || /\\s/.test(t)) continue;                                   // one word
                            const range = document.createRange();
                            range.selectNodeContents(node);
                            if (range.getClientRects().length > 1) broken.push(t);               // one line box per line: a split word has two
                        }
                    }
                    const chk = %s(%d);
                    return {broken, offenders: chk.offenders, rows: document.querySelectorAll('table.fbtab tbody tr').length};
                })()""" % (self.ns.CHECK_JS, width))
                self.assertGreater(res["rows"], 0, path)
                self.assertEqual(res["broken"], [], "%s at %d: a word is broken over two lines: %s" % (path, width, res["broken"]))
                self.assertEqual(res["offenders"], [], "%s at %d: side scroll %s" % (path, width, res["offenders"]))

    def test_job_banner_button_appears_only_when_the_run_failed(self):
        type(self).STATE["status"] = "running"
        for width in (1280, 800):
            self.open("/portal/jobs/59", width, "!!document.querySelector('#jd .banner2')")
            time.sleep(0.4)
            before = self.cdp.js("""(() => { const b = document.querySelector('#jd .banner2'), cs = getComputedStyle(b);
                return {key: b.getAttribute('data-ask-key'), buttons: b.querySelectorAll('button').length, last: b.lastElementChild.tagName,
                        gap: parseFloat(cs.paddingRight) - parseFloat(cs.paddingLeft), text: b.textContent.trim().slice(0, 40), live: document.querySelector('#jd').dataset.done}; })()""")
            self.assertIsNone(before["key"], before)
            self.assertEqual(before["buttons"], 0, before)
            self.assertEqual(before["last"], "SPAN", before)                       # nothing after the text: no empty place for a button
            self.assertLessEqual(before["gap"], 2, "room kept for a button on the running banner: %s" % before)
            self.assertIn("Running", before["text"])
            self.assertEqual(before["live"], "0", before)
        # the job fails: the pane refreshes itself (portal.js polls while the job runs) and the banner gets its one button
        type(self).STATE["status"] = "failed"
        self.assertTrue(self.cdp.wait_js("!!document.querySelector('#jd .banner2[data-ask-key=\"job:59\"] .ask-row-trigger')", timeout=20),
                        "the failed banner got no Ask ACT button after the live refresh")
        time.sleep(0.5)
        after = self.cdp.js("""(() => { const b = document.querySelector('#jd .banner2'); return {buttons: b.querySelectorAll('.ask-row-trigger').length,
                all: document.querySelectorAll('.ask-row-trigger').length, text: b.textContent.trim().slice(0, 40)}; })()""")
        self.assertEqual(after["buttons"], 1, after)
        self.assertEqual(after["all"], 1, after)
        self.assertIn("Failed", after["text"])


if __name__ == "__main__":
    unittest.main()
