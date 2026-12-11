#!/usr/bin/env python3
"""Exercise the actual snapshot page, selection, job polling, Teams share and responsive layout."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import threading
import unittest

from render_field_148 import CdpClient, find_browser
from test_portal_145 import open_share

FILES = Path(__file__).resolve().parents[1] / "roles/site_portal_stack/files"
sys.path.insert(0, str(FILES))
import site_portal as sp
import snapshots_page


class SnapshotsBrowser(unittest.TestCase):
    def setUp(self):
        browser = find_browser()
        if not browser:
            self.skipTest("Chrome unavailable")
        base = "/portal/"
        html = sp.shell(sp.Config({"PORTAL_PATH": base}), "NetApp snapshots", snapshots_page.page_body(base, {}),
                        "Reader", token="fixture-token", page="snapshots", head=snapshots_page.page_head(base, {}))
        delete, estimate = "netapp_snapshot_delete", "netapp_snapshot_estimate"
        read_at = "2026-12-10T09:00:00Z"
        rows = [dict(cluster="cluster1", volume_uuid=str(i // 2), volume="volume" + str(i // 2), svm="svm1",
                     uuid=str(i), name=name, created="2026-09-10T09:00:00Z", age_days=age, eligible=i < 3,
                     protected_reason="SnapMirror" if i == 3 else "", size_bytes=None if i == 3 else 1000,
                     size_source="rest" if i == 2 else "cli")
                for i, (name, age) in enumerate([("weekly-" + "a" * 100, 91), ("weekly-b", 80), ("weekly-c", 45),
                                                 ("snapmirror.protected", 45), ("daily-b", 40)])]
        reads = [dict(cluster="SITEA", address="cluster1", error="", count=5), dict(cluster="cluster2", error="SA-SNAP-01: read timed out", count=0)]
        doc = dict(read_at=read_at, run_id=1, rows=rows, min_age_days=45, max_picks=2, reads=reads, allowed=[delete, estimate])
        launches = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send(self, data, kind="application/json"):
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.end_headers()
                self.wfile.write(json.dumps(data).encode() if kind == "application/json" else data)

            def do_GET(self):
                path = self.path.partition("?")[0]
                if path == base + "ops/snapshots":
                    self.send(html.encode(), "text/html")
                elif path == base + "api/ops/snapshots":
                    self.send(doc)
                elif path in [base + "api/jobs/21", base + "api/jobs/22"]:
                    if path.endswith("21"):
                        result = dict(reclaimable_bytes=3500, time=read_at)
                    else:
                        deleted = [dict(row, status="deleted") for row in rows[:2]]
                        for row in rows[:2]:
                            row.update(eligible=False, deleted_job=22)
                        result = dict(rows=deleted, freed_bytes=3500)
                    self.send(dict(status="successful", artifacts=dict(snapshot_result=result)))
                elif path.startswith(base + "static/"):
                    file = FILES / "static" / Path(path).name
                    if file.is_file() and file.suffix in (".css", ".js"):
                        self.send(file.read_bytes(), "text/css" if file.suffix == ".css" else "application/javascript")
                    else:
                        self.send_error(404)
                else:
                    self.send_error(404)

            def do_POST(self):
                if self.path not in [base + "api/actions/" + delete, base + "api/actions/" + estimate]:
                    self.send_error(404)
                    return
                launches.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"]))),
                                 self.headers.get("X-Portal-Token")))
                self.send(dict(job_id=21 if self.path.endswith(estimate) else 22))

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        cdp = CdpClient(browser)
        self.addCleanup(cdp.close)
        cdp.go("http://127.0.0.1:%s/portal/ops/snapshots" % server.server_port)
        self.assertTrue(cdp.wait_js("document.querySelectorAll('[data-pick]').length === 3"))
        self.cdp, self.doc, self.launches = cdp, doc, launches

    def test_inventory_and_jobs(self):
        cdp, doc, launches = self.cdp, self.doc, self.launches
        rows = doc["rows"]
        delete, estimate = doc["allowed"]
        self.assertIn("not read (ONTAP 9.9+)", cdp.js("document.querySelector('#sn-register').innerText"))
        self.assertTrue(cdp.js("""[...document.querySelectorAll('#sn-register tr')].filter(r =>
            /snapmirror.protected|daily-b/.test(r.innerText)).every(r => !r.querySelector('input,button'))"""))
        self.assertIn("SITEA (cluster1)", cdp.js("document.querySelector('#sn-register').innerText"))
        self.assertEqual(cdp.js("document.querySelector('#sn-cluster').options.length"), 3)
        plain = open_share(self, cdp, "#sn-share .share-teams", "NetApp snapshots")
        self.assertIn("Clusters read · 1 / 2", plain)
        self.assertNotIn("snapmirror.protected", plain)

        def click_pick(index):
            cdp.js("document.querySelectorAll('[data-pick]')[%d].click()" % index)

        click_pick(0)
        click_pick(2)
        self.assertEqual(cdp.js("document.querySelector('.sn-total').textContent"), "up to 2.0 KB (some sizes are maximums)")
        self.assertFalse(cdp.js("!!document.querySelector('[data-action=netapp_snapshot_estimate]')"))
        cdp.js("document.querySelector('[data-action=clear]').click(); document.querySelector('#sn-all').click()")
        self.assertEqual(cdp.js("document.querySelectorAll('[data-pick]:checked').length"), 2)
        self.assertTrue(cdp.js("document.querySelectorAll('[data-pick]')[2].disabled"))
        self.assertEqual(cdp.js("document.querySelector('.sn-total').textContent"), "at least 2.0 KB")
        self.check_layout()
        cdp.js("document.querySelector('[data-action=netapp_snapshot_estimate]').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.sn-total')?.textContent === '3.5 KB'"))
        self.assertIn("2026-12-10", cdp.js("document.querySelector('#sn-selection').innerText"))
        cdp.js("window.confirm = () => false; document.querySelector('[data-action=netapp_snapshot_delete]').click()")
        self.assertEqual(len(launches), 1)
        cdp.js("window.confirm = () => true; document.querySelector('[data-action=netapp_snapshot_delete]').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('#sn-register').innerText.includes('deleted - job 22')"))
        self.assertEqual(len(launches), 2)
        for (_, body, token), action in zip(launches, (estimate, delete)):
            picks = body["vars"]["netapp_snapshot_picks"]
            self.assertEqual(picks, [{k: row[k] for k in ("cluster", "volume_uuid", "uuid", "name")} for row in rows[:2]], action)
            self.assertEqual(token, "fixture-token")
        cdp.js("document.querySelector('#sn-cluster').value = 'cluster2'; document.querySelector('#sn-cluster').dispatchEvent(new Event('change'))")
        self.assertIn("read timed out", cdp.js("document.querySelector('#sn-register').textContent"))
        doc["allowed"] = []
        cdp.call("Page.reload", ignoreCache=True)
        self.assertTrue(cdp.wait_js("document.querySelector('#sn-selection')?.textContent.includes('No snapshot actions available')"))
        self.assertFalse(cdp.js("!!document.querySelector('[data-pick],#sn-selection button')"))

    def check_layout(self):
        cdp = self.cdp
        for width in (1280, 800):
            cdp.set_viewport(width, 900)
            for theme in ("light", "dark"):
                cdp.js("document.documentElement.dataset.theme = " + json.dumps(theme))
                self.assertEqual(cdp.js("""[...document.querySelectorAll('html,#snapshots,#snapshots *')]
                    .filter(e=>e.clientWidth && e.scrollWidth > e.clientWidth+1).map(e => e.id || e.className || e.tagName)"""), [])
                position = cdp.js("getComputedStyle(document.getElementById('sn-plan')).position")
                self.assertEqual(position, "sticky" if width == 1280 else "static")
                if os.environ.get("SNAPSHOTS_SHOTS"):
                    out = Path(os.environ["SNAPSHOTS_SHOTS"])
                    out.mkdir(parents=True, exist_ok=True)
                    cdp.screenshot(str(out / ("snapshots-%d-%s.png" % (width, theme))))
            if width == 800:
                self.assertTrue(cdp.js("""document.querySelector('#sn-plan').getBoundingClientRect().top >=
                                       document.querySelector('#sn-register').getBoundingClientRect().bottom"""))

    def test_age_bands(self):
        cdp = self.cdp
        bars = "document.querySelectorAll('#sn-chart g[role=button]')"
        band = "document.querySelector('#sn-band')"
        register = "document.querySelector('#sn-register')"
        names = "[...document.querySelectorAll('#sn-register .sn-name')].map(e => e.textContent)"
        self.assertTrue(cdp.js("%s.length === 5 && [...%s].every(b => b.tabIndex === 0)" % (bars, bars)))
        self.assertIn("Click a bar to show those snapshots and their total", cdp.js("document.body.innerText"))
        self.assertTrue(cdp.js("""[...document.querySelectorAll('th')].some(th => th.textContent === 'Size freed'
            && th.title === "This snapshot's own blocks (ONTAP volume snapshot show Size)")"""))
        self.assertTrue(cdp.js("""[...document.querySelectorAll('#sn-register tr')].find(r => r.innerText.includes('weekly-c'))
            .querySelector('[title="ONTAP REST size: the most a delete could free; the CLI size could not be read"]').textContent.trim() === 'max'"""))
        cdp.js("document.querySelector('#sn-old').click()")
        self.assertNotIn("daily-b", cdp.js(names))
        cdp.js("document.querySelector('#sn-old').click(); document.querySelector('[data-pick]').click()")

        def click_bar(i):
            cdp.js("%s[%d].dispatchEvent(new MouseEvent('click', {bubbles:true}))" % (bars, i))

        click_bar(2)
        self.assertEqual(cdp.js(names), ["weekly-b", "weekly-c", "snapmirror.protected"])
        self.assertEqual(cdp.js(bars + "[2].getAttribute('aria-pressed')"), "true")
        summary = cdp.js(band + ".innerText")
        for value in ("45–90 d", "3 snapshots", "2 can be deleted", "1 protected",
                      "up to 2.0 KB (some sizes are maximums)", "Add 1 to plan",
                      "A request holds 2: the oldest are added."):
            self.assertIn(value, summary)
        self.assertEqual(cdp.js("document.querySelector('#sn-all').textContent"), "Select 1 eligible")
        cdp.js("document.querySelector('#sn-band-add').click()")
        self.assertEqual(cdp.js(register + ".querySelector('input:checked').getAttribute('aria-label')"),
                         "Select cluster1 volume0 weekly-b")
        self.assertTrue(cdp.js("document.querySelector('#sn-band-add').disabled"))
        self.assertEqual(cdp.js("document.querySelector('.sn-total').textContent"), "at least 2.0 KB")
        self.check_layout()

        click_bar(2)
        self.assertEqual(len(cdp.js(names)), 5)
        cdp.js("document.querySelector('[data-action=clear]').click()")
        cdp.js(bars + "[1].focus()")
        for key_name, code, count in (("Enter", "Enter", 1), (" ", "Space", 5)):
            cdp.call("Input.dispatchKeyEvent", type="keyDown", key=key_name, code=code)
            cdp.call("Input.dispatchKeyEvent", type="keyUp", key=key_name, code=code)
            self.assertEqual(len(cdp.js(names)), count)
            if count == 1:
                self.assertEqual(cdp.js(names), ["daily-b"])
                summary = cdp.js(band + ".innerText")
                for value in ("8–44 d", "1.0 KB", "under 45 days - kept, none can be deleted"):
                    self.assertIn(value, summary)
                self.assertFalse(cdp.js("!!document.querySelector('#sn-band-add')"))

        click_bar(2)
        cdp.js("document.querySelector('#sn-all').click()")
        cdp.js("document.querySelector('#sn-band-clear').click()")
        self.assertEqual(cdp.js("""[...document.querySelectorAll('#sn-register input:checked')].map(e =>
            e.closest('tr').querySelector('.sn-name').textContent)"""), ["weekly-b", "weekly-c"])


if __name__ == "__main__":
    unittest.main()
