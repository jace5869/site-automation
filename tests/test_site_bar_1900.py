#!/usr/bin/env python3
"""Exercise the real shell with offline page-contract answers. SA_SHOTS=dir saves review views."""
import json
import os
from pathlib import Path
import threading
import time
from types import SimpleNamespace
import unittest
from urllib.parse import parse_qs, urlsplit

from test_no_side_scroll import CHECK_JS, rf, sp, start_full_portal

FIXTURES = Path(__file__).parent / "fixtures" / "site_bar_1900"
CN = "DOE.JANE.Q.1234567890"
HOST = "web01.corp.example.mil"


def fixture(name):
    return json.loads((FIXTURES / (name + ".json")).read_text())


def jobs(cfg, scope="mine", trouble="/portal/actions/troubleshoot?target=" + HOST):
    rows = fixture("jobs")
    job = dict(rows[0], type="workflow_job", limit=HOST, troubleshoot=trouble)
    stub = SimpleNamespace(GROUPS=sp.Portal.GROUPS, actions={}, token=lambda cn: "test",
                           job_list=lambda *args: rows, job=lambda *args: (200, job),
                           job_progress=lambda *args: {"done": True})
    return sp.jobs_page(cfg, stub, CN, scope=scope)


def catalogue(cfg):
    cards = []
    for key, label, sub, title in [("other", "Other", "", "Daily inventory"), ("linux", "Linux", "Disks", "Check disk"),
                                   ("linux", "Linux", "Services", "Check service"), ("storage", "VI & storage", "", "Expand volume")]:
        cards.append(dict(name=title.lower().replace(" ", "_"), title=title, icon="job", labels=[], line="SITEA",
                          last={}, wf=False, changes_servers=False, approval=False, off="", dialog=True,
                          grp={"key": key, "label": label, "sub": sub, "from": "none" if key == "other" else "label"}))
    stub = SimpleNamespace(catalog=lambda cn: cards, token=lambda cn: "fixture", found={}, aap=SimpleNamespace(ready=""),
                           whole_at=0, found_at=0, viewer_133=lambda cn: False)
    return sp.home_page(cfg, stub, CN)


class Pages(unittest.TestCase):
    def setUp(self):
        self.cfg = sp.Config({"PORTAL_TIME_ZONE": "Europe/Berlin", "PORTAL_MY_ACCESS": "1"})

    def test_start_and_actions(self):
        self.cfg.configured_start = True
        page = sp.home_page(self.cfg, SimpleNamespace(token=lambda cn: "test"), CN, start=True)
        self.assertIn('data-page="home" data-start="1"', page)
        self.assertIn('href="/portal/" aria-current="page">Start</a><a href="/portal/actions">Actions', page)
        self.assertNotIn("tofix-trigger", page)
        self.assertLess(page.index("tofix-start"), page.index("My last runs"))
        self.assertEqual(page.count('id="theme"'), 1)
        self.assertEqual(page.count('id="look"'), 1)
        self.assertLess(page.index("portal.js"), page.index("site-bar.js"))
        html = catalogue(self.cfg)
        self.assertIn('href="/portal/actions" aria-current="page">Actions', html)
        self.assertLess(html.index("Check disk"), html.index("Check service"))
        self.assertLess(html.index("Check service"), html.index("Expand volume"))
        self.assertLess(html.index("Expand volume"), html.index("Daily inventory"))
        self.assertIn('class="b-sub">Disks', html)
        self.assertIn("Group from: none", html)
        self.cfg.configured_start = False
        html = catalogue(self.cfg)
        self.assertIn('class="tofix-trigger"', html)
        self.assertNotIn(">Start</a>", html)

    def test_job_rows_and_links(self):
        page = jobs(self.cfg)
        self.assertIn('data-grp="linux" data-st="failed"', page)
        self.assertIn('data-grp="certs" data-st="running"', page)
        self.assertIn("Waiting for approval", page)
        self.assertIn("Troubleshoot " + HOST, page)
        self.assertNotIn("Troubleshoot " + HOST, jobs(self.cfg, trouble=""))
        self.assertNotIn("Troubleshoot " + HOST, jobs(self.cfg, trouble="https://example.com/"))
        self.assertIn(" - Europe/Berlin", page)
        self.assertNotIn(" UTC", page)
        self.assertIn('data-scope="scheduled"', jobs(self.cfg, "scheduled"))
        answers = sp.job_answers_html(SimpleNamespace(), {"values": {"portal_limit": HOST}})
        self.assertIn(">Limit</span>", answers)
        self.assertIn(HOST, answers)
        self.assertNotIn("portal_", answers)

    def test_contract(self):
        data = fixture("tofix")
        self.assertEqual((len(data["items"]), sum(i["quiet"] for i in data["items"])), (9, 4))
        self.assertEqual({i["kind"] for i in data["items"]}, {"ops", "report", "job", "ticket", "cert", "finding"})
        self.assertEqual(fixture("summary")["tofix"], data["n"])
        self.assertEqual(fixture("host_404")["code"], "SA-HOST-01")
        for file in ("site-bar.js", "portal.js"):
            script = (Path(sp.__file__).parent / "static" / file).read_text()
            for word in ("innerHTML", "outerHTML", "insertAdjacentHTML", ".style.", "eval("):
                self.assertNotIn(word, script)


class Answers:
    def __init__(self):
        self.mode = "tofix"
        self.start = False
        self.delayed = threading.Event()
        self.release = threading.Event()

    def __call__(self, path, cfg, portal):
        url = urlsplit(path)
        query = parse_qs(url.query)
        if url.path == "/api/find":
            data = fixture("find")
            data["q"] = query["q"][0]
            if data["q"] == "old":
                self.delayed.set()
                self.release.wait(5)
                data["hosts"][0]["name"] = "stale.corp.example.mil"
            if data["q"] == "zz":
                data.update(hosts=[], jobs=[], tickets=[], reports=[], more={})
            return 200, data
        if url.path.startswith("/api/host/"):
            return (200, fixture("host_web01")) if url.path.endswith("/" + HOST) else (404, fixture("host_404"))
        if url.path in ("/api/tofix", "/api/summary", "/api/jobs/scheduled"):
            return 200, fixture(self.mode if url.path == "/api/tofix" else url.path.split("/")[-1])
        if url.path == "/api/approvals":
            return 200, {"approvals": [dict(id=1, title="Disk cleanup", name="Review cleanup", workflow="Clean disk",
                                            workflow_job=58, requested_by=CN, launched_in="the portal", values={"Host": HOST},
                                            may_decide=False, why="self", group=fixture("jobs")[0]["grp"])]}
        if url.path == "/api/ops/snapshots":
            return 200, dict(rows=[], reads=[], allowed=[], min_age_days=30, max_picks=50)
        if url.path == "/api/containers":
            return 200, dict(hosts=[], message="Waiting for inventory.")
        if url.path == "/jobs":
            return 200, jobs(cfg, query.get("scope", ["mine"])[0])
        if url.path == "/":
            cfg.look_store, cfg.configured_start = None, self.start
            if self.start:
                return 200, sp.home_page(cfg, portal, rf.CN, start=True)
            if "groups" in query:
                return 200, catalogue(cfg)
        if url.path == "/actions/daily_inventory/details":
            return 200, '<div class="dbody"><div class="meta">Daily inventory</div></div>'
        return None


@unittest.skipUnless(rf.find_browser(), "no headless Chrome")
class Browser(unittest.TestCase):
    def test_pages(self):
        self.answers = Answers()
        self.base, stop = start_full_portal(fixture=self.answers)
        self.addCleanup(stop)
        self.c = rf.CdpClient(rf.find_browser(), 1280, 900)
        self.addCleanup(self.c.close)
        for width, theme in [(1280, "light"), (800, "dark"), (1280, "dark"), (800, "light")]:
            with self.subTest(width=width, theme=theme):
                self.width, self.theme = width, theme
                self.c.set_viewport(width, 900)
                self.c.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": theme},
                                                                     {"name": "prefers-reduced-motion", "value": "reduce"}])
                self.exercise()

    def wait(self, js):
        self.assertTrue(self.c.wait_js("Boolean(" + js + ")", timeout=6), (js, self.c.console_errors))

    def go(self, path, ready):
        self.c.go(self.base + "/portal/" + path)
        self.wait(ready)
        self.check()

    def check(self, shot=None):
        self.assertEqual(self.c.js("document.documentElement.scrollWidth <= innerWidth + 1"), True)
        self.assertEqual(self.c.js("%s(%d)" % (CHECK_JS, self.width))["offenders"], [])
        self.assertEqual(self.c.console_errors, [])
        out = os.environ.get("SA_SHOTS")
        if out and shot and ((self.width, self.theme) == (1280, "light") or
                             (self.width, self.theme, shot) == (800, "dark", "tofix")):
            Path(out).mkdir(parents=True, exist_ok=True)
            self.c.screenshot(str(Path(out) / ("%s-%d-%s.png" % (shot, self.width, self.theme))))

    def key(self, key):
        for kind in ("keyDown", "keyUp"):
            self.c.call("Input.dispatchKeyEvent", type=kind, key=key, code=key,
                        windowsVirtualKeyCode={"ArrowDown": 40, "Escape": 27, "Enter": 13}[key])

    def search(self, word):
        self.c.js("document.querySelector('#b-find').focus(); document.querySelector('#b-find').select()")
        self.c.call("Input.insertText", text=word)

    def exercise(self):
        js = self.c.js
        self.answers.start = False
        self.answers.mode = "tofix"
        self.go("", "document.querySelector('#tofix-n')?.textContent.includes('(5)')")
        self.assertEqual(js("document.querySelector('.nav>a').textContent"), "Actions")
        nav, tools = js("[document.querySelector('.nav'), document.querySelector('.tools')].map(e => e.getBoundingClientRect().toJSON())")
        if self.width == 1280:                   # one row: the nav ends before the tools start and both share the row's height
            self.assertLessEqual(nav["right"], tools["left"] + 0.5, (nav, tools))
            self.assertLess(max(nav["top"], tools["top"]), min(nav["bottom"], tools["bottom"]) - 20, (nav, tools))
        else:                                    # 800: the nav is the second row, under the tools
            self.assertGreaterEqual(nav["top"], tools["bottom"] - 0.5, (nav, tools))
        js("document.querySelector('.b-user').click()")
        self.assertTrue(js("!!document.querySelector('.b-usermenu:not([hidden]) #theme')"))
        self.check()
        self.key("Escape")
        self.wait("document.activeElement.matches('.b-user') && document.querySelector('.b-usermenu').hidden")
        self.search("we")
        self.wait("document.querySelectorAll('#b-findlist .b-results').length===4")
        self.assertIsNone(js("document.querySelector('img[src=x]')"))
        self.assertIn('"; rm -rf /', js("document.querySelector('#b-findlist').innerText"))
        self.assertIn("<img src=x onerror=alert(1)>", js("document.querySelector('#b-findlist').innerText"))
        self.assertIn("+3 more", js("document.querySelector('#b-findlist').innerText"))
        self.check("finder")
        self.key("ArrowDown")
        self.key("Enter")
        self.wait("document.querySelectorAll('#host-sheet .b-scard').length===6")
        self.assertIn("Next steps", js("document.querySelector('#host-sheet').innerText"))
        self.check("host")
        self.key("Escape")
        self.wait("document.activeElement.id==='b-find' && !document.querySelector('#host-sheet')")
        # Simulate HTTP refusals without Chrome logging a network error for a deliberately failed load.
        js("window.realFetch = window.fetch")
        for code, message in [(404, "No host named " + HOST + " in the inventory. (SA-HOST-01)"),
                              (403, "You may not look up hosts here (SA-HOST-02)")]:
            error = fixture("host_404") if code == 404 else {"code": "SA-HOST-02"}
            js("window.fetch = (u, o) => u.includes('/api/host/') ? Promise.resolve(new Response(%s, {status:%d})) : window.realFetch(u, o)"
               % (json.dumps(json.dumps(error)), code))
            self.search("we")
            self.wait("!document.querySelector('#b-findlist').hidden")
            self.key("Enter")
            self.wait("document.querySelector('#host-sheet')?.innerText.includes(" + json.dumps(message) + ")")
            self.check()
            self.key("Escape")
            self.wait("document.activeElement.id==='b-find' && !document.querySelector('#host-sheet')")
        js("window.fetch = window.realFetch")
        self.answers.release.clear()
        self.answers.delayed.clear()
        self.search("old")
        self.assertTrue(self.answers.delayed.wait(3))
        self.search("we")
        self.wait("!document.querySelector('#b-findlist').hidden && document.querySelector('#b-findlist').innerText.includes('web01')")
        self.answers.release.set()
        time.sleep(.25)
        self.assertNotIn("stale", js("document.querySelector('#b-findlist').innerText"))
        self.search("zz")
        self.wait("document.querySelector('#b-findlist').innerText.includes('No host named')")
        self.key("Escape")
        self.check()
        js("document.querySelector('.tofix-trigger').click()")
        self.wait("document.querySelectorAll('#tofix-panel .b-row').length===9")
        self.assertEqual(js("[...document.querySelectorAll('.b-row')].map(r=>r.dataset.id)"), [i["id"] for i in fixture("tofix")["items"]])
        self.assertFalse(js("document.querySelector('.b-quiet').open"))
        self.assertEqual(js("document.querySelectorAll('.b-row').length-document.querySelectorAll('.b-quiet .b-row').length"), 5)
        self.assertIn("VI & NetApp could not be read - vCenter did not answer", js("document.querySelector('#tofix-panel').innerText"))
        self.assertIsNone(js("document.querySelector('#tofix-panel form')"))
        js("document.querySelector('.b-fix summary').click()")
        self.assertEqual(js("[...document.querySelectorAll('.b-command')].map(c=>c.textContent.includes('changes the host'))"), [False, True])
        self.assertEqual(js("document.querySelector('.b-command button').textContent"), "Copy")
        self.check("tofix")
        js("window.oldFold=document.querySelector('.b-fix'); document.querySelector('.b-sbody .b-shd button').click()")
        self.wait("!window.oldFold.isConnected && document.querySelector('.b-fix').open")
        js("document.querySelector('[data-filter=report]').click()")
        self.assertEqual(js("document.querySelectorAll('.b-row:not([hidden])').length"), 3)
        self.check()
        for name, message in [("tofix_empty", "Nothing to fix right now."), ("tofix_failed", "vCenter did not answer")]:
            self.answers.mode = name
            js("document.querySelector('.b-sbody .b-shd button').click()")
            self.wait("document.querySelector('.b-sbody').innerText.includes(" + json.dumps(message) + ")")
            if name == "tofix_failed":
                self.assertNotIn("Nothing to fix", js("document.querySelector('.b-sbody').innerText"))
            self.check()
        js("window.fetch = (u, o) => u.endsWith('/api/tofix') ? Promise.resolve(new Response('{}', {status:503})) : window.realFetch(u, o)")
        js("document.querySelector('.b-sbody .b-shd button').click()")
        self.wait("document.querySelector('.b-sbody').innerText.includes('503')")
        self.assertEqual(js("document.querySelector('.b-sbody button').textContent"), "Try again")
        self.check()
        self.answers.mode = "tofix"
        js("window.fetch = window.realFetch; document.querySelector('.b-sbody button').click()")
        self.wait("document.querySelectorAll('#tofix-panel .b-row').length===9")
        self.key("Escape")
        self.wait("document.activeElement.matches('.tofix-trigger')")
        self.answers.mode, self.answers.start = "tofix", True
        self.go("", "document.querySelector('main #tofix-start .b-row') && document.querySelector('#b-recent .b-gtag')")
        self.assertEqual(js("document.querySelector('.nav>a').textContent"), "Start")
        self.assertIsNone(js("document.querySelector('.tofix-trigger')"))
        self.assertEqual(js("document.querySelectorAll('#b-recent li').length"), 5)
        self.assertEqual(js("document.querySelectorAll('#b-recent a[href*=disk_check]').length"), 1)
        self.check("start")
        self.answers.start = False
        self.go("?groups=1", "document.querySelector('.grp[data-grp=other] .pin')")
        js("document.querySelector('.grp[data-grp=other] [data-details]').click()")
        self.wait("document.querySelector('#drawer[open] .b-move select')")
        js("document.querySelector('.b-move select').value='windows'; document.querySelector('.b-move select').dispatchEvent(new Event('change')); document.querySelector('#drawer').close()")
        self.go("?groups=1", "document.querySelector('.grp[data-grp=windows]:not([hidden]) [data-name=daily_inventory]')")
        js("localStorage.removeItem('site-portal-move-daily_inventory'); document.querySelector('#aq').value='disk'; document.querySelector('#aq').dispatchEvent(new Event('input'))")
        self.assertEqual(js("document.querySelectorAll('#agrid .grp:not([hidden])').length"), 1)
        self.assertEqual(js("document.querySelectorAll('.b-sub:not([hidden])').length"), 1)
        self.go("jobs", "document.querySelector('#jgroups button')")
        self.assertNotIn("UTC", js("document.querySelector('#upd').innerText"))
        js("document.querySelector('#jgroups [data-grp=linux]').click(); document.querySelector('#jchips [data-st=failed]').click()")
        self.assertEqual(js("document.querySelectorAll('#jrows li:not([hidden])').length"), 1)
        self.assertIn("Disk check", js("document.querySelector('#jrows li:not([hidden])').innerText"))
        self.go("jobs", "document.querySelector('#jgroups [data-grp=linux][aria-pressed=true]')")
        self.assertEqual(js("document.querySelectorAll('#jrows li:not([hidden])').length"), 2)
        js("document.querySelector('#jgroups button').click(); document.querySelector('a[href$=\"scope=scheduled\"]').click()")
        self.wait("document.querySelectorAll('#scheduled li').length===3")
        self.assertIn("Late", js("document.querySelector('#scheduled').innerText"))
        self.assertIn("schedule off", js("document.querySelector('#scheduled').innerText"))
        self.check("scheduled")
        self.go("approvals", "document.querySelector('#approvals .b-gtag')")
        self.check("approvals")
        self.go("ops/snapshots?cluster=SITEA&volume=vol01", "document.querySelector('.b-filterchip a') && document.querySelector('.sn-empty a')")
        self.assertEqual(js("document.querySelector('#sn-cluster').value"), "SITEA")
        self.assertEqual(js("document.querySelector('#sn-volume').value"), "vol01")
        self.assertEqual(js("document.querySelector('.sn-empty a').textContent"), "Show all")
        js("document.querySelector('.b-filterchip a').click()")
        self.wait("!location.search && document.querySelector('#snapshots') && !document.querySelector('.b-filterchip')")
        self.go("containers", "document.querySelector('#containers.b-empty .b-inventory')")
        # Docs and the action finder; since 1.201.0 the card head also carries Feedback
        self.assertEqual(js("document.querySelectorAll('.b-inventory > a').length"), 2)
        self.assertIn("Feedback", js("document.querySelector('.b-inventory .pc-head-actions').textContent"))
        self.check()


if __name__ == "__main__":
    unittest.main()
