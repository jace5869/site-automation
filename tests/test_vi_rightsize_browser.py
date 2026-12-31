#!/usr/bin/env python3
"""Headless Chrome test for the VI & NetApp Right-sizing tab at 1280 and 800 px (light + dark)."""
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
import vmware_rightsize_filters as rs_filters  # noqa: E402
from test_vi_glance_1890 import ADMIN_CN, check_no_overflow, load_base_sample  # noqa: E402
from test_vm_rightsize_tab import SqliteRightsizeConn, _make_vm  # noqa: E402


class ViRightsizeBrowserTests(unittest.TestCase):
    def _start_server(self, state, raw_db):
        tmp = tempfile.mkdtemp(prefix="virs-browser-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, tmp, True)
        act_path = os.path.join(tmp, "actions.json")
        with open(act_path, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
        with open(os.path.join(tmp, "ops-hide.json"), "w", encoding="utf-8") as fh:
            json.dump({
                "schema": 1, "revision": 1, "history": [], "acks": [],
                "entries": [
                    {"id": "h1", "kind": "vm", "ref": "vc-a:uuid-hid-vm", "name": "hid-vm", "site": "SITEA",
                     "where": "sitea-vc01", "mode": "hide", "reason": "retire", "note": "", "until": "",
                     "crit": "back", "by": ADMIN_CN, "at": "2026-12-30T08:00:00+01:00"},
                    {"id": "h2", "kind": "vm", "ref": "vc-a:uuid-tmp-keep", "name": "tmp-keep", "site": "SITEA",
                     "where": "sitea-vc01", "mode": "show", "src": "r1", "reason": "Exception to rule", "note": "", "until": "",
                     "crit": "back", "by": ADMIN_CN, "at": "2026-12-30T08:00:00+01:00"},
                ],
                "rules": [
                    {"id": "r1", "scope": "prefix", "what": "vm", "value": "tmp-", "label": "tmp-",
                     "mode": "hide", "reason": "test", "note": "", "until": "", "crit": "back",
                     "by": ADMIN_CN, "at": "2026-12-30T08:00:00+01:00"},
                ],
            }, fh)
        env = {
            "PORTAL_DATA": tmp, "PORTAL_REPORTS": tmp, "PORTAL_ACTIONS": act_path,
            "PORTAL_AAP_URL": "http://127.0.0.1:9", "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_PATH": "/portal/", "PORTAL_WALL": "0", "PORTAL_OPERATIONS": "1",
            "PORTAL_NETAPP": "0", "PORTAL_AD": "0", "PORTAL_SITE_MAP": "0",
            "PORTAL_ADMINS": ADMIN_CN, "PORTAL_VIEWERS": ADMIN_CN,
            "PORTAL_PROXY_SECRET": "test-secret",
            "PORTAL_TIME_ZONE": "Europe/Berlin",
        }
        cfg = sp.Config(env)
        portal = sp.Portal(cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
        static_dir = str(ROOT / "roles" / "site_portal_stack" / "files" / "static")
        handler = sp.make_handler(cfg, portal, static_dir, rightsize_db=lambda: SqliteRightsizeConn(raw_db))
        srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        inner = "http://127.0.0.1:%d" % srv.server_address[1]

        class Front(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path.startswith("/portal/api/ops?") or self.path == "/portal/api/ops":
                    raw = json.dumps(state["ops_doc"]).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                inner_path = self.path[len("/portal"):] if self.path.startswith("/portal/") else self.path
                req = urllib.request.Request(inner + inner_path, headers={
                    "Host": self.headers.get("Host") or "127.0.0.1",
                    "X-SSL-Client-Verify": "SUCCESS",
                    "X-SSL-Client-S-DN": "CN=" + ADMIN_CN,
                    "X-Portal-Proxy-Secret": "test-secret",
                })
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

        front = ThreadingHTTPServer(("127.0.0.1", 0), Front)
        threading.Thread(target=front.serve_forever, daemon=True).start()
        self.addCleanup(front.server_close)
        self.addCleanup(front.shutdown)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return "http://127.0.0.1:%d" % front.server_address[1]

    def _seed_db(self, raw_db, vms, run_at_iso):
        c = SqliteRightsizeConn(raw_db)
        rs_db.schema(c, create=True)
        sized = rs_filters.vm_rightsize(vms)
        rs_db.write_results(c, sized, [{"name": "sitea-vc01.corp.example.mil", "ok": True}],
                            run_at_iso, vc_uuids={"sitea-vc01.corp.example.mil": "vc-a"})

    def _assert_tabs_single_line(self, cdp):
        tops = cdp.js("""(() => Array.from(document.querySelectorAll('.gl-tab')).map(t => Math.round(t.getBoundingClientRect().top)))()""")
        self.assertEqual(len(tops), 4, tops)
        self.assertLessEqual(max(tops) - min(tops), 2, "tab row wrapped: %r" % (tops,))
        # an "overflow" on the row makes the browser add a scrollbar beside the last tab
        nav = cdp.js("""(() => { const n = document.querySelector('.gl-tabs'), s = getComputedStyle(n);
          return [s.overflowX, s.overflowY, n.offsetWidth - n.clientWidth]; })()""")
        self.assertEqual(nav, ["visible", "visible", 0])

    def _browser(self, raw_db, script):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        url = self._start_server({"ops_doc": load_base_sample()}, raw_db)
        cdp = rf.CdpClient(browser, width=1280, height=900)
        self.addCleanup(cdp.close)
        cdp.call("Page.addScriptToEvaluateOnNewDocument", source="""
          window.errors = [];
          window.addEventListener("error", e => errors.push(e.message));
          window.addEventListener("unhandledrejection", e => errors.push(String(e.reason)));
        """ + script)
        return cdp, url + "/portal/ops?freeze=1"

    def test_throwing_hooks_leave_other_tabs_working(self):
        raw = sqlite3.connect(":memory:", check_same_thread=False)
        self.addCleanup(raw.close)
        cdp, url = self._browser(raw, """
          window.calls = [];
          Object.defineProperty(window, 'SARightsize', {
            set() {},
            get() { return new Proxy({}, {get: (_, k) => () => { calls.push(k); throw Error('tab fault'); }}); }
          });
        """)
        cdp.go(url + "#rightsize/vm/a")
        self.assertTrue(cdp.wait_js("!!window.__viOps && !!__viOps.getData()"))
        cdp.js("""[...document.querySelectorAll('.gl-head-r button')].find(b => /More/.test(b.textContent)).click();
                  document.querySelector('.gl-menu:not([hidden]) button').click();
                  __viOps.refresh()""")
        self.assertTrue(cdp.wait_js("calls.includes('refresh')"))
        self.assertEqual(set(cdp.js("calls")), {"init", "tabCount", "render", "setSite", "route", "refresh"})
        self.assertEqual(cdp.js("document.querySelector('[data-pane=rightsize]').innerText"), "Could not display Right-sizing.")
        for tab in ("overview", "vmware", "netapp"):
            self.assertTrue(cdp.js("""(() => {
              document.querySelector('[data-tab=%s]').click();
              const pane = document.querySelector('[data-pane=%s]');
              return !pane.hidden && pane.innerText.length > 30 && !pane.innerText.includes('Could not display Right-sizing');
            })()""" % (tab, tab)))
        self.assertEqual(cdp.js("errors"), [])

    def test_loading_limits_map_route_and_refresh(self):
        raw = sqlite3.connect(":memory:", check_same_thread=False)
        self.addCleanup(raw.close)
        busy = [_make_vm("add%04d" % i, cluster="__proto__" if i % 2 else "constructor",
                         cpu_p95=91, busy_days=4) for i in range(rs_db.ROW_LIMIT)]
        self._seed_db(raw, [_make_vm("a-target", cluster="")] + busy, "2026-12-27T06:00:00Z")
        cdp, url = self._browser(raw, """
          localStorage.setItem('sa.virs.view', 'map');
          window.reads = 0;
          window.updates = 0;
          document.addEventListener('vi-rightsize-updated', () => updates++);
          const orig = window.fetch;
          window.fetch = (...args) => {
            if (String(args[0]).includes('/api/ops/rightsize') && ++reads === 1) {
              return new Promise(resolve => window.resumeRead = () => resolve(orig(...args)));
            }
            return orig(...args);
          };
        """)
        cdp.go(url + "#rightsize")
        self.assertTrue(cdp.wait_js("!!window.resumeRead && !!__viOps.getData()"))
        self.assertIn("Reading right-sizing", cdp.js("document.querySelector('[data-pane=rightsize]').innerText"))
        self.assertFalse(cdp.js("!!document.querySelector('[data-rs-empty]')"))
        cdp.js("resumeRead()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.rsc-map')"))
        txt = cdp.js("document.querySelector('[data-pane=rightsize]').innerText")
        self.assertIn("showing 1000 of 1001", txt)
        self.assertIn("showing 300 of 1000 dots", txt)
        self.assertEqual(cdp.js("document.querySelectorAll('.rsc-dot').length"), 300)
        cdp.js("""[...document.querySelectorAll('.gl-head-r button')].find(b => /More/.test(b.textContent)).click();
                  document.querySelectorAll('.gl-menu:not([hidden]) button')[1].click()""")
        self.assertFalse(cdp.js("document.querySelector('.gl-site-pill').hidden"))
        cdp.js("location.hash = 'rightsize/vm/vc-a%3Auuid-a-target'")
        self.assertTrue(cdp.wait_js("!!document.getElementById('rs-vm-vc-a:uuid-a-target')?.querySelector('.rs-detail')"))
        self.assertTrue(cdp.js("document.querySelector('.gl-site-pill').hidden"))
        cdp.js("window.kept = document.querySelector('.rs-detail'); window.prev = updates; __viOps.refresh()")
        self.assertTrue(cdp.wait_js("updates > prev && reads === 2"))
        self.assertTrue(cdp.js("kept.isConnected"))
        cdp.js("""document.querySelector('[data-rs-view=table]').click()""")
        self.assertEqual(cdp.js("document.querySelectorAll('.rsa-grp').length"), 3)
        cdp.js("""(() => {
          const s = document.querySelector('[data-pane=rightsize] select[aria-label=Cluster]');
          s.value = [...s.options].find(o => o.textContent.includes('(no cluster)')).value;
          s.dispatchEvent(new Event('change'));
        })()""")
        self.assertEqual(cdp.js("document.querySelectorAll('.rsa-row').length"), 1)
        self.assertEqual(cdp.js("errors"), [])
        cdp.go(url + "&wall=1")
        self.assertTrue(cdp.wait_js("!!window.__viOps && !!__viOps.getData()"))
        self.assertEqual(cdp.js("reads"), 0)

    def test_long_names_are_never_cut_and_history_says_what_to_pick(self):
        raw = sqlite3.connect(":memory:", check_same_thread=False)
        self.addCleanup(raw.close)
        tail = "-with-a-long-name-that-must-stay-readable-to-the-end"
        kw = dict(cluster="SITEA-CLUSTER" + tail, consumed_mb_p95=8192)
        self._seed_db(raw, [
            _make_vm("cut" + tail, cpu_p95=8, mem_p95=12, **kw),
            _make_vm("grow" + tail, cpus=4, cpu_p95=91, busy_days=4, peak=95, **kw),
            _make_vm("held" + tail, cpus=16, cpu_p95=7, mem_p95=12, collector_days=16, aria_days=44, **kw),
            _make_vm("aria" + tail, cpu_p95=7, mem_p95=12, collector_days=0, aria_days=30, **kw),
        ], dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        cdp, url = self._browser(raw, "")
        cdp.go(url + "#rightsize")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.rsb-lane').length === 6", timeout=15))
        opts = cdp.js("[...document.querySelector('[data-pane=rightsize] select[aria-label=History]').options].map(o => o.text)")
        self.assertEqual(opts, ["All sources (1)", "vCenter collector (1)", "Collector + Aria (0)", "Aria only (0)",
                                "vCenter averages (0)", "No history (0)"])
        self.assertFalse(cdp.js("document.querySelector('.rsb-help').open"))
        cdp.js("document.querySelector('.rsb-help summary').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.rsb-help').open"))
        self.assertTrue(cdp.wait_js("document.querySelector('.rsb-help dl').innerText.includes('Start here')"),
                        cdp.js("(() => { const d = document.querySelector('.rsb-help'); const l = d.querySelector('dl'); return [d.open, d.outerHTML.slice(0, 200), getComputedStyle(l).display, l.offsetHeight, document.querySelectorAll('.rsb-help').length]; })()"))
        cut = """(() => [...document.querySelectorAll('[data-pane=rightsize] *')].filter(e => {
          const s = getComputedStyle(e), r = e.getBoundingClientRect();
          return r.width > 2 && r.height > 2 && e.textContent.trim() && !e.matches('select,option')
            && s.overflowX !== 'visible' && e.scrollWidth > e.clientWidth + 1;
        }).map(e => e.className + ': ' + e.textContent.slice(0, 60)))()"""
        shots = os.environ.get("RS_SHOTS")
        for view in ("lanes", "table"):
            if view == "table":
                cdp.js("document.querySelector('[data-rs-view=table]').click()")
                self.assertTrue(cdp.wait_js("!!document.querySelector('.rsa-row')"))
            for w in (1280, 800):
                cdp.set_viewport(w, 900)
                time.sleep(0.15)
                cdp.wait_js(cut + ".length === 0", timeout=5)          # a loaded box needs longer to lay out the new width
                self.assertEqual(cdp.js(cut), [], "%s %d" % (view, w))
                self.assertEqual(check_no_overflow(cdp, w), [], "%s %d" % (view, w))
                if shots:
                    cdp.screenshot(os.path.join(shots, "rs-%s-%d.png" % (view, w)))
        self.assertEqual(cdp.js("errors"), [])

    def test_rightsize_tab_views_ticks_copy_map_stale_empty_and_overflow(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        raw_db = sqlite3.connect(":memory:", check_same_thread=False)
        self.addCleanup(raw_db.close)
        ops_doc = load_base_sample()
        url = self._start_server({"ops_doc": ops_doc}, raw_db)

        cdp = rf.CdpClient(browser, width=1280, height=900)
        self.addCleanup(cdp.close)
        cdp.call("Runtime.enable")
        cdp.call("Log.enable")
        cdp.call("Page.addScriptToEvaluateOnNewDocument", source="""
          window.__rsErrs = [];
          window.__copied = "";
          window.addEventListener('error', e => window.__rsErrs.push(e.message || 'err'));
          window.addEventListener('unhandledrejection', e => window.__rsErrs.push(String(e.reason)));
          try {
            Object.defineProperty(navigator, 'clipboard', {
              configurable: true,
              value: { writeText: (t) => { window.__copied = String(t); return Promise.resolve(); } }
            });
          } catch (e) {}
        """)

        # 1. Empty state names the job to run
        cdp.go(url + "/portal/ops?freeze=1#rightsize")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-rs-empty=\"1\"]')", timeout=15))
        self.assertIn("VM - right-sizing report", cdp.js("document.querySelector('[data-rs-empty=\"1\"]').innerText"))

        # 2. Seed stale (> 36h) rows covering collector, Aria, both, none, hidden, never-hide, and XSS name
        stale_iso = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=40)).strftime("%Y-%m-%dT%H:%M:%SZ")
        xss_name = "xss-<img src=x onerror=window.__xss=1>"
        self._seed_db(raw_db, [
            _make_vm("app-big01", cpu_p95=10, mem_p95=15, collector_days=60, aria_days=0, consumed_mb_p95=10240),
            _make_vm(xss_name, cpu_p95=8, mem_p95=12, collector_days=50, aria_days=0, consumed_mb_p95=8192),
            _make_vm("app-small01", cpus=4, mem_mb=16384, cpu_p95=88, mem_p95=62, collector_days=45, aria_days=0, busy_days=4, peak=93),
            _make_vm("app-lim01", cpus=4, mem_mb=16384, cpu_p95=45, mem_p95=50, cpu_limit_mhz=4000, peak=95, collector_days=30, aria_days=0),
            _make_vm("app-both01", cpus=16, mem_mb=65536, cpu_p95=7, mem_p95=12, collector_days=16, aria_days=44, aria_left_out=2, consumed_mb_p95=16384),
            _make_vm("app-aria01", cpus=8, mem_mb=32768, cpu_p95=6, mem_p95=10, collector_days=0, aria_days=30, consumed_mb_p95=8192),
            _make_vm("app-new01", interval=7200, days=2, samples=24, collector_days=0, aria_days=0),
            _make_vm("app-ok01", cpus=4, mem_mb=16384, interval=7200, days=30, samples=360, cpu_p95=55, mem_p95=55, consumed_mb_p95=12000),
            _make_vm("hid-vm", cpu_p95=9, mem_p95=11, collector_days=40),
            _make_vm("tmp-drop", cpu_p95=9, mem_p95=11, collector_days=40),
            _make_vm("tmp-keep", cpu_p95=9, mem_p95=11, collector_days=40),
        ], stale_iso)

        cdp.call("Page.reload", ignoreCache=True)
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.rsb-lane').length === 6", timeout=15))
        # Default view is Lanes with fleet map under it
        self.assertEqual(cdp.js("document.querySelector('[data-rs-view-cue]').textContent"), "View: Lanes")
        self.assertTrue(cdp.js("!!document.querySelector('.rsc-map')"))
        # Stale (>36h) cue shown
        self.assertEqual(cdp.js("document.querySelector('[data-rs-fresh]').getAttribute('data-rs-fresh')"), "stale")
        self.assertIn("from ", cdp.js("document.querySelector('[data-rs-fresh]').textContent"))
        # Hidden omitted, never-hide exception visible, XSS safe
        txt = cdp.js("document.querySelector('[data-pane=\"rightsize\"]').innerText")
        self.assertNotIn("hid-vm", txt)
        self.assertNotIn("tmp-drop", txt)
        self.assertIn("tmp-keep", txt)
        self.assertIn("vCenter collector (60 d)", txt)
        self.assertFalse(cdp.js("Boolean(window.__xss)"))
        # Map limit lines labelled
        map_txt = cdp.js("document.querySelector('.rsc-map').textContent")
        for lbl in ("CPU target 70 %", "85 % grow", "90 % mem grow", "25 % low active"):
            self.assertIn(lbl, map_txt)
        # Map keyboard focus shows tooltip (focus event fires when the browser window is focused via Tab or FocusEvent)
        cdp.js("(() => { const d = document.querySelector('.rsc-dot'); d.focus(); d.dispatchEvent(new FocusEvent('focus')); })()")
        self.assertTrue(cdp.wait_js("!document.querySelector('.rsc-tooltip').hidden", timeout=5))
        cdp.js("(() => { const d = document.querySelector('.rsc-dot'); d.dispatchEvent(new FocusEvent('blur')); d.blur(); })()")
        self.assertTrue(cdp.wait_js("document.querySelector('.rsc-tooltip').hidden", timeout=5))

        # Nothing ticked at start, Copy button disabled
        self.assertEqual(cdp.js("document.querySelectorAll('.rsb-tick:checked').length"), 0)
        self.assertTrue(cdp.js("document.querySelector('[data-rs-copy]').disabled"))
        # Tick two rows and copy ticket text
        cdp.js("document.querySelectorAll('.rsb-tick').forEach((c, i) => { if (i < 2) c.click(); })")
        self.assertTrue(cdp.wait_js("!document.querySelector('[data-rs-copy]').disabled", timeout=5))
        cdp.js("document.querySelector('[data-rs-copy]').click()")
        self.assertTrue(cdp.wait_js("window.__copied.length > 0", timeout=5))
        copied = cdp.js("window.__copied")
        self.assertIn("VM right-sizing (2 VMs)", copied)
        self.assertIn("vCenter collector", copied)
        self.assertEqual(copied.count("Stale · from "), 2)
        self.assertIn("Stale · from ", cdp.js("document.querySelector('.rsb-row').innerText"))

        # A newer vCenter must not remove the stale cue from these tickets.
        fresh = _make_vm("zz-fresh", vcenter="vc2.corp.example.mil", vc_uuid="vc-b")
        rs_db.write_results(SqliteRightsizeConn(raw_db), rs_filters.vm_rightsize([fresh]),
                            [dict(name=fresh["vcenter"], ok=True)], dt.datetime.now(dt.timezone.utc))
        cdp.js("window.__copied = ''; __viOps.refresh()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-rs-fresh=ok]')"))
        cdp.js("document.querySelector('[data-rs-copy]').click()")
        self.assertTrue(cdp.wait_js("window.__copied.length > 0"))
        self.assertEqual(cdp.js("window.__copied").count("Stale · from "), 2)

        # No side scroll on Lanes at 1280 + 800 light & dark, tab row single line at 800
        for theme in ("light", "dark"):
            cdp.js("document.documentElement.dataset.theme='%s'" % theme)
            for w in (1280, 800):
                cdp.set_viewport(w, 900)
                time.sleep(0.15)
                self.assertEqual(check_no_overflow(cdp, w), [], "lanes %s %d" % (theme, w))
                self._assert_tabs_single_line(cdp)

        # Switch to Map view, check overflow, switch to Table view, check persistence across reload
        cdp.set_viewport(1280, 900)
        cdp.js("document.querySelector('[data-rs-view=\"map\"]').click()")
        self.assertEqual(cdp.js("document.querySelector('[data-rs-view-cue]').textContent"), "View: Map")
        self.assertEqual(check_no_overflow(cdp, 1280), [])
        cdp.set_viewport(800, 900)
        time.sleep(0.15)
        self.assertEqual(check_no_overflow(cdp, 800), [])

        cdp.js("document.querySelector('[data-rs-view=\"table\"]').click()")
        self.assertEqual(cdp.js("document.querySelector('[data-rs-view-cue]').textContent"), "View: Table")
        self.assertEqual(check_no_overflow(cdp, 800), [])
        cdp.set_viewport(1280, 900)
        time.sleep(0.15)
        self.assertEqual(check_no_overflow(cdp, 1280), [])

        # Reload preserves Table view
        cdp.call("Page.reload", ignoreCache=True)
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-rs-view-cue]')", timeout=15))
        self.assertEqual(cdp.js("document.querySelector('[data-rs-view-cue]').textContent"), "View: Table")

        # Deep link #rightsize/vm/<id> opens that row's detail in place
        cdp.go(url + "/portal/ops?freeze=1#rightsize/vm/vc-a%3Auuid-app-both01")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.rs-detail')", timeout=15))
        detail_txt = cdp.js("document.querySelector('.rs-detail').innerText")
        self.assertIn("Aria Operations", detail_txt)
        self.assertIn("16 d", detail_txt)
        self.assertIn("44 d", detail_txt)
        self.assertEqual(cdp.js("window.__rsErrs"), [])


if __name__ == "__main__":
    unittest.main()
