#!/usr/bin/env python3
"""1.145.0: End-to-end verification of:
(1) Field clipboard bug proof (await before write + focus shift leaves previous clipboard)
    and synchronous Promise-valued ClipboardItem fix with real clipboard readback;
(2) Unified 'Share to Teams' control across report sections, report server rows & bulk bar,
    Operations pages (AD, NetApp, ESXi, Health), ANCC monitor/cockpit/site-map, with
    command blocks preserving plain 'Copy';
(3) Doc/error-code/admin-access/removed-looks verification (task1/2/3).
"""
import glob
import http.server
import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "plugins" / "filter"))
sys.path.insert(0, str(ROOT / "plugins" / "module_utils"))
sys.path.insert(0, str(ROOT / "roles" / "site_portal_stack" / "files"))
sys.path.insert(0, str(ROOT / "roles" / "site_email" / "library"))

for _name in ("site_aap", "site_report_page", "site_banner", "site_time", "site_report_files", "site_festive", "site_portal_looks"):
    _p = ROOT / "plugins" / "module_utils" / (_name + ".py")
    if _p.exists():
        _spec = importlib.util.spec_from_file_location("ansible.module_utils." + _name, str(_p))
        _mod = importlib.util.module_from_spec(_spec)
        sys.modules["ansible.module_utils." + _name] = _mod
        _spec.loader.exec_module(_mod)

import ops_match
import site_portal as sp
import site_report_web as rw
import test_portal_144 as t144
import test_portal_145 as t145
import test_report_hover as RH


def _find_chrome():
    try:
        b = RH._browser()
        if b and os.path.exists(b):
            return b
    except Exception:
        pass
    for pat in (
        os.path.expanduser("~/.cache/ms-playwright/chromium-*/chrome-linux*/chrome"),
        os.path.expanduser("~/.cache/ms-playwright/chromium_headless_shell-*/chrome-linux*/chrome-headless-shell"),
    ):
        hits = sorted(glob.glob(pat))
        if hits:
            return hits[-1]
    return ""


def _read_clipboard_js():
    return """(async () => {
      const items = await navigator.clipboard.read();
      const out = [];
      for (const it of items) {
        const entry = {types: [...it.types]};
        if (it.types.includes('text/plain')) entry.plain = await (await it.getType('text/plain')).text();
        if (it.types.includes('text/html')) entry.html = await (await it.getType('text/html')).text();
        if (it.types.includes('image/png')) {
          const b = new Uint8Array(await (await it.getType('image/png')).arrayBuffer());
          entry.pngLen = b.length;
          entry.pngHeader = [...b.slice(0, 8)];
        }
        out.push(entry);
      }
      return out;
    })()"""


def _cdp_click(cdp, selector):
    box = cdp.js("""(() => {
      const el = document.querySelector(%s);
      if (!el) return null;
      el.scrollIntoView({block: 'center', inline: 'center'});
      const r = el.getBoundingClientRect();
      return {x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width, h: r.height};
    })()""" % json.dumps(selector))
    if not box or box["w"] <= 0 or box["h"] <= 0:
        raise AssertionError("Element not clickable: %s (%r)" % (selector, box))
    cdp.call("Input.dispatchMouseEvent", type="mousePressed", x=box["x"], y=box["y"], button="left", clickCount=1)
    cdp.call("Input.dispatchMouseEvent", type="mouseReleased", x=box["x"], y=box["y"], button="left", clickCount=1)


def _start_proxy_with_report():
    from jinja2 import Environment, FileSystemLoader
    import site_filters

    tmp_dir = Path(tempfile.mkdtemp(prefix="sa145share-"))
    h = t144.PortalServerHarness(str(tmp_dir))
    rep_dir = Path(h.rep)
    env = Environment(loader=FileSystemLoader(str(t145.TEMPLATES)))
    env.filters.update({k: v for k, v in site_filters.FilterModule().filters().items()})

    tpl_vars = {
        "report_email_header_text": "SITEA operations",
        "report_web_theme": "atlas",
        "portal_look": "metro-atlas",
        "report_portal_look": "auto",
        "report_portal_link": "auto",
        "report_portal_url": "/portal/",
        "_page_logo_cid": "",
        "_page_logo_size": [0, 0],
        "_page_runs": [],
        "_email_footer": "AAP job 42, started by SITEA, 2026-11-29 06:00 UTC.",
        "_page_template": "Linux health",
        "_page_job": "42",
        "_report": {
            "title": "Linux health",
            "subtitle": "All hosts checked",
            "status": "warning",
            "scope": "SITEA estate",
            "summary": ["1 host needs kernel reboot"],
            "sections": [
                {
                    "id": "s1",
                    "title": "Summary",
                    "status": "warning",
                    "intro": "Key notes",
                    "cards": [
                        {
                            "title": "Reboot required",
                            "status": "warning",
                            "text": "web01.corp.example.mil needs kernel reboot",
                            "code": "systemctl reboot --when=+2min",
                        }
                    ],
                },
                {
                    "id": "s2",
                    "title": "Servers checked",
                    "status": "warning",
                    "intro": "Checked hosts",
                    "columns": ["Open", "Server", "Status", "Finding"],
                    "column_kinds": ["x", "host", "mid", "wrap"],
                    "rows": [
                        ["", "web01.corp.example.mil", "Warning", "Kernel reboot needed"],
                        ["", "db01.corp.example.mil", "Critical", "Disk /var 96% used"],
                    ],
                    "row_status": ["warning", "critical"],
                    "details": [
                        {
                            "title": "web01 checks",
                            "columns": ["Check", "Status", "Finding", "What to do"],
                            "kinds": ["mid", "mid", "wrap", "wrap"],
                            "rows": [
                                ["Kernel", "Warning", "Kernel reboot needed", "Schedule reboot"],
                            ],
                        },
                        {
                            "title": "db01 checks",
                            "columns": ["Check", "Status", "Finding", "What to do"],
                            "kinds": ["mid", "mid", "wrap", "wrap"],
                            "rows": [
                                ["Disk /var", "Critical", "Disk /var 96% used", "Rotate logs"],
                            ],
                        },
                    ],
                },
            ],
        },
    }
    raw_report = env.get_template("report_atlas.html.j2").render(**tpl_vars)
    web_html = rw.web_page(raw_report, [], "atlas")
    js_text = rw.page_script(raw_report)
    rep_sub = rep_dir / "linux"
    rep_sub.mkdir(parents=True, exist_ok=True)
    (rep_dir / "site-report.js").write_text(js_text, encoding="utf-8")
    page_html = rw.deferred_page(
        rw.back_link(web_html, "linux/latest.html", "index.html", None, "/portal/"),
        "linux/latest.html",
        js_text,
        "site-report.js",
    )
    vtag = re.search(r"site-report\.[0-9a-f]+\.js", page_html)
    if vtag:
        (rep_dir / vtag.group(0)).write_text(js_text, encoding="utf-8")
    (rep_sub / "latest.html").write_text(page_html, encoding="utf-8")

    # Also render a server-view report (findings_report with servers) to test server rows + bulk Share to Teams
    sf = site_filters.FilterModule().filters()
    srv_rep = sf["findings_report"](
        {
            "srv01.corp.example.mil": [{
                "check": "disk", "id": "disk:var", "severity": "critical",
                "summary": "Disk /var 96% used", "fix": "Rotate logs in /var/log.",
                "hint": "df -h /var && systemctl status --failed",
            }],
            "srv02.corp.example.mil": [],
        },
        "SITEA server health",
        checks=["disk"],
        servers={
            "enabled": True,
            "health": {
                "srv01.corp.example.mil": {"time": "2026-11-29T06:00:00Z", "ip": "192.0.2.10", "checks": ["disk"]},
                "srv02.corp.example.mil": {"time": "2026-11-29T06:00:00Z", "ip": "192.0.2.11", "checks": ["disk"]},
            },
        },
    )
    srv_vars = dict(tpl_vars, _report=srv_rep, report_servers_view=True)
    srv_raw = env.get_template("report_atlas.html.j2").render(**srv_vars)
    srv_web = rw.web_page(srv_raw, [], "atlas")
    srv_js = rw.page_script(srv_raw)
    srv_html = rw.deferred_page(rw.back_link(srv_web, "linux/servers.html", "index.html", None, "/portal/"),
                                "linux/servers.html", srv_js, "site-report.js")
    svtag = re.search(r"site-report\.[0-9a-f]+\.js", srv_html)
    if svtag:
        (rep_dir / svtag.group(0)).write_text(srv_js, encoding="utf-8")
    (rep_sub / "servers.html").write_text(srv_html, encoding="utf-8")

    # Seed AD, NetApp, ESXi, Health files so all Operations/ANCC pages have live items
    data_dir = Path(h.data)
    ops_dir = data_dir / "ops"
    ops_dir.mkdir(parents=True, exist_ok=True)
    (ops_dir / "ad_latest.json").write_text(json.dumps({
        "run_id": "ad-r1", "status": "warning", "generated": "2026-11-29 06:00 UTC",
        "domain": "corp.example.mil", "dcs_checked": 1, "dcs_failed": 0, "dcs_warning": 1,
        "summary": "dc01.corp.example.mil SYSVOL replication lag 45s",
        "dcs": [{
            "host": "dc01.corp.example.mil", "ip": "192.0.2.20", "site": "SITEA", "status": "warning",
            "findings": [{"severity": "warning", "area": "Replication", "summary": "SYSVOL lag 45s", "fix": "Check dcdiag /e"}],
            "commands": [{"label": "Check replication", "cmd": "repadmin /replsummary"}],
        }],
    }), encoding="utf-8")

    h.cfg.wall_network_views = True
    inner_srv, inner_port = h.start()

    class Proxy(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *a):
            pass

        def _handle(self, method):
            tp = self.path
            if tp.startswith("/portal/"):
                tp = tp[7:]
            elif tp == "/portal":
                tp = "/"
            hdrs = {
                "X-SSL-Client-Verify": "SUCCESS",
                "X-SSL-Client-S-DN": t144.DN,
                "Host": self.headers.get("Host") or "127.0.0.1",
            }
            req = urllib.request.Request("http://127.0.0.1:%d%s" % (inner_port, tp), method=method, headers=hdrs)
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    code, resp_hdrs, data = r.status, list(r.headers.items()), r.read()
            except urllib.error.HTTPError as e:
                code, resp_hdrs, data = e.code, list(e.headers.items()), e.read()
            if tp.split("?", 1)[0] == "/api/wall/health" and code == 200:
                try:
                    hd = json.loads(data.decode("utf-8"))
                    if not hd.get("conds"):
                        hd["conds"] = [{
                            "id": "net:down:sw1", "domain": "net", "bucket": "down", "sev": "crit",
                            "obj": "sw1.corp.example.mil", "title": "Switch sw1 unreachable",
                            "site": "SITEA", "detail": "Packet loss 100%", "val_text": "down", "start": int(time.time()) - 120,
                        }]
                        hd["counts"] = {"crit": 1, "warn": 0, "open": 1}
                        data = json.dumps(hd).encode("utf-8")
                except Exception:
                    pass
            self.send_response(code)
            for k, v in resp_hdrs:
                if k.lower() not in ("transfer-encoding", "connection", "content-length"):
                    self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._handle("GET")

    psrv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
    px_port = psrv.server_address[1]
    threading.Thread(target=psrv.serve_forever, daemon=True).start()
    return tmp_dir, inner_srv, psrv, px_port


class FieldBugAndUnifiedShareChromeTests(unittest.TestCase):
    @unittest.skipUnless(_find_chrome(), "no headless chrome")
    def test_clipboard_field_bug_proof_slow_picture_and_unified_controls(self):
        tmp_dir, inner_srv, psrv, px_port = _start_proxy_with_report()
        self.addCleanup(shutil.rmtree, tmp_dir, ignore_errors=True)
        self.addCleanup(inner_srv.server_close)
        self.addCleanup(inner_srv.shutdown)
        self.addCleanup(psrv.server_close)
        self.addCleanup(psrv.shutdown)

        chrome_bin = _find_chrome()
        cdp = t145.Cdp145(chrome_bin, 1360, 900)
        self.addCleanup(cdp.close)
        base = "http://127.0.0.1:%d" % px_port
        cdp.call("Page.bringToFront")
        cdp.call("Browser.grantPermissions", origin=base, permissions=["clipboardReadWrite", "clipboardSanitizedWrite"])
        cdp.call("Browser.setPermission", origin=base, permission={"name": "clipboard-write"}, setting="granted")

        # ------------------------------------------------------------------
        # (1a) Prove field bug cause & fix on real headless Chrome clipboard
        # ------------------------------------------------------------------
        cdp.go(base + "/portal/reports/linux/latest.html")
        cdp.wait_js("!!document.querySelector('#s1 .share-teams')")

        # Seed previous clipboard sentinel via granted CDP clipboard API
        cdp.js("navigator.clipboard.writeText('PREVIOUS_CLIPBOARD_SENTINEL')")
        self.assertEqual(cdp.js("navigator.clipboard.readText()"), "PREVIOUS_CLIPBOARD_SENTINEL")

        # Mount two test buttons:
        # - broken: awaits 250ms BEFORE navigator.clipboard.write(...) (user Alt-Tabs away -> Document is not focused)
        # - fixed: starts navigator.clipboard.write([new ClipboardItem({image/png: slowPromise, text/html, text/plain})]) SYNC inside click
        cdp.js("""(() => {
          const box = document.createElement('div');
          box.id = 'probe-145';
          box.style.cssText = 'position:fixed;top:10px;left:10px;z-index:99999;background:#fff;padding:12px;';
          const b1 = document.createElement('button');
          b1.id = 'probe-broken'; b1.textContent = 'Broken await';
          const b2 = document.createElement('button');
          b2.id = 'probe-fixed'; b2.textContent = 'Fixed sync promise';
          window.__probeRes = {};
          const mkSlowPng = () => new Promise(res => setTimeout(() => {
            const c = document.createElement('canvas'); c.width = 12; c.height = 12;
            const ctx = c.getContext('2d'); ctx.fillStyle = '#0b6ea0'; ctx.fillRect(0, 0, 12, 12);
            c.toBlob(b => res(b), 'image/png');
          }, 250));
          b1.addEventListener('click', async () => {
            try {
              const png = await mkSlowPng();
              await navigator.clipboard.write([new ClipboardItem({
                'image/png': png,
                'text/plain': new Blob(['BROKEN_NEW_CLIPBOARD'], {type: 'text/plain'}),
              })]);
              window.__probeRes.broken = 'wrote';
            } catch (e) {
              window.__probeRes.broken = String(e.name || e) + ': ' + String(e.message || e);
            }
          });
          b2.addEventListener('click', () => {
            try {
              const p = navigator.clipboard.write([new ClipboardItem({
                'image/png': mkSlowPng(),
                'text/html': Promise.resolve(new Blob(['<b>FIXED_NEW_CLIPBOARD</b>'], {type: 'text/html'})),
                'text/plain': Promise.resolve(new Blob(['FIXED_NEW_CLIPBOARD'], {type: 'text/plain'})),
              })]);
              p.then(() => { window.__probeRes.fixed = 'wrote'; }, e => { window.__probeRes.fixed = 'err:' + e; });
            } catch (e) {
              window.__probeRes.fixed = 'sync-err:' + e;
            }
          });
          box.appendChild(b1); box.appendChild(b2); document.body.appendChild(box);
        })()""")

        targets = cdp.call("Target.getTargets").get("targetInfos", [])
        main_tid = [t["targetId"] for t in targets if t.get("type") == "page"][0]

        # Click BROKEN button, then immediately switch focus to another tab (simulating user Alt-Tab after clicking)
        _cdp_click(cdp, "#probe-broken")
        other_tid = cdp.call("Target.createTarget", url="about:blank")["targetId"]
        cdp.call("Target.activateTarget", targetId=other_tid)
        cdp.wait_js("!!window.__probeRes.broken")
        broken_res = cdp.js("window.__probeRes.broken")
        cdp.call("Target.activateTarget", targetId=main_tid)
        cdp.call("Page.bringToFront")
        time.sleep(0.05)
        self.assertIn("NotAllowedError", broken_res, broken_res)
        self.assertEqual(cdp.js("navigator.clipboard.readText()"), "PREVIOUS_CLIPBOARD_SENTINEL",
                         "Broken await-before-write must leave previous clipboard unchanged")

        # Click FIXED button with synchronous Promise-valued ClipboardItem, lose focus immediately, then restore focus and read clipboard
        _cdp_click(cdp, "#probe-fixed")
        cdp.call("Target.activateTarget", targetId=other_tid)
        cdp.wait_js("!!window.__probeRes.fixed")
        fixed_res = cdp.js("window.__probeRes.fixed")
        cdp.call("Target.activateTarget", targetId=main_tid)
        cdp.call("Target.closeTarget", targetId=other_tid)
        cdp.call("Page.bringToFront")
        self.assertEqual(fixed_res, "wrote", fixed_res)
        clip_after_fix = cdp.js(_read_clipboard_js())
        self.assertEqual(len(clip_after_fix), 1, clip_after_fix)
        self.assertEqual(clip_after_fix[0].get("plain"), "FIXED_NEW_CLIPBOARD")
        self.assertIn("FIXED_NEW_CLIPBOARD", clip_after_fix[0].get("html", ""))
        self.assertEqual(clip_after_fix[0].get("pngHeader"), [137, 80, 78, 71, 13, 10, 26, 10])

        # ------------------------------------------------------------------
        # (1b) Slow picture on report section + portal AD page: never 'Copied'
        #      until write resolves; clipboard updates after resolve!
        # ------------------------------------------------------------------
        cdp.go(base + "/portal/reports/linux/latest.html")
        cdp.wait_js("!!document.querySelector('#s1 .share-teams')")
        cdp.js("navigator.clipboard.writeText('PREVIOUS_CLIPBOARD_SENTINEL')")
        # Delay canvas.toBlob by 400ms to simulate slow picture card encoding
        cdp.js("""(() => {
          const orig = HTMLCanvasElement.prototype.toBlob;
          HTMLCanvasElement.prototype.toBlob = function(cb, type, q) {
            return orig.call(this, b => setTimeout(() => cb(b), 400), type, q);
          };
        })()""")
        _cdp_click(cdp, "#s1 .share-teams")
        time.sleep(0.08)
        mid_lbl = cdp.js("document.querySelector('#s1 .share-teams .t').textContent")
        self.assertNotEqual(mid_lbl, "Copied", "Button must NEVER say Copied before write resolves")
        self.assertIn(mid_lbl, ("Copying\u2026", "Copying..."), mid_lbl)
        self.assertEqual(cdp.js("navigator.clipboard.readText()"), "PREVIOUS_CLIPBOARD_SENTINEL",
                         "Previous clipboard must remain intact until promise resolves")

        cdp.wait_js("document.querySelector('#s1 .share-teams .t').textContent === 'Copied'")
        rep_clip = cdp.js(_read_clipboard_js())
        self.assertEqual(rep_clip[0].get("pngHeader"), [137, 80, 78, 71, 13, 10, 26, 10], rep_clip)
        self.assertIn("Reboot required", rep_clip[0].get("plain", ""), rep_clip)
        self.assertIn("<img", rep_clip[0].get("html", ""), rep_clip)
        ok_fb_btns = cdp.js("(() => { const fb = document.querySelector('#s1 .copy-fb'); return fb ? [...fb.querySelectorAll('button')].map(b => b.textContent) : []; })()")
        self.assertIn("Save picture", ok_fb_btns, ok_fb_btns)
        self.assertIn("Select text", ok_fb_btns, ok_fb_btns)

        # Rejected pngPromise -> button shows failure (NOT 'Copied') and offers Save picture + Select text
        cdp.js("""(() => {
          HTMLCanvasElement.prototype.toBlob = function(cb) { setTimeout(() => cb(null), 10); };
          HTMLCanvasElement.prototype.toDataURL = function() { throw new Error('tainted canvas'); };
        })()""")
        _cdp_click(cdp, "#s1 .share-teams")
        cdp.wait_js("(() => { const t = document.querySelector('#s1 .share-teams .t').textContent; return t !== 'Copying\\u2026' && t !== 'Share to Teams'; })()")
        fail_state = cdp.js("""(() => {
          const s1 = document.getElementById('s1');
          const fb = s1.querySelector('.copy-fb');
          return {
            btn: s1.querySelector('.share-teams .t').textContent,
            st: s1.querySelector('.scopy-bar .st').textContent,
            btns: fb ? [...fb.querySelectorAll('button')].map(b => b.textContent) : []
          };
        })()""")
        self.assertNotEqual(fail_state["btn"], "Copied", fail_state)
        self.assertIn("Copy failed", fail_state["btn"], fail_state)
        self.assertTrue(len(fail_state["st"]) > 5, fail_state)
        self.assertIn("Save picture", fail_state["btns"], fail_state)
        self.assertIn("Select text", fail_state["btns"], fail_state)

        # Test slow picture via SAPortalCopy.shareToTeams on /portal/ad too!
        const_ad_seed = """(() => {
          if (document.querySelector('.adp-copy-all')) return;
          window.adPage && window.adPage.draw && window.adPage.draw({
            db: {
              on: true, age: 5, stale: '', refreshing: false, missing: false,
              model: {
                run: {run_id: 'r1', status: 'warning', old: false, age_min: 2, as_of: '2026-11-29 06:00', at_shown: '2026-11-29 06:00 UTC', domain: 'corp.example.mil', dcs: 1, dcs_read: 1, repl_dcs: 1, repl_read: 1},
                dcs: [{dc: 'dc01.corp.example.mil', site: 'SITEA', domain: 'corp.example.mil', dns_host: 'dc01.corp.example.mil', dsa_guid: '0000-0001', now: 'warning', since_shown: '05:50', runs_since: 2, longer: false, read: true, repl_read: true, trend: ['ok', 'warning'], worst: 'Sysvol lag', problem_texts: ['Sysvol lag']}],
                links: [], hist: [], times: ['05:50', '06:00'], matrix_html: '<div><p>OK</p></div>', map: {sites: []}
              }
            },
            sw: {on: false, why: 'off in harness', every: 600}, old_after: 90
          });
        })()"""
        cdp.go(base + "/portal/ad")
        cdp.wait_js("!!(window.adPage && window.adPage.draw)")
        cdp.js(const_ad_seed)
        cdp.wait_js("!!document.querySelector('.adp-copy-all')")
        cdp.js("navigator.clipboard.writeText('PREVIOUS_CLIPBOARD_SENTINEL')")
        cdp.js("""(() => {
          const orig = HTMLCanvasElement.prototype.toBlob;
          HTMLCanvasElement.prototype.toBlob = function(cb, type, q) {
            return orig.call(this, b => setTimeout(() => cb(b), 400), type, q);
          };
        })()""")
        _cdp_click(cdp, ".adp-copy-all")
        time.sleep(0.08)
        ad_mid = cdp.js("document.querySelector('.adp-copy-all .t').textContent")
        self.assertNotEqual(ad_mid, "Copied", ad_mid)
        self.assertEqual(cdp.js("navigator.clipboard.readText()"), "PREVIOUS_CLIPBOARD_SENTINEL")
        cdp.wait_js("document.querySelector('.adp-copy-all .t').textContent === 'Copied'")
        ad_clip = cdp.js(_read_clipboard_js())
        self.assertEqual(ad_clip[0].get("pngHeader"), [137, 80, 78, 71, 13, 10, 26, 10], ad_clip)
        self.assertIn("dc01.corp.example.mil", ad_clip[0].get("plain", ""), ad_clip)
        ad_fb_btns = cdp.js("(() => { const fb = document.querySelector('.copy-fb'); return fb ? [...fb.querySelectorAll('button')].map(b => b.textContent) : []; })()")
        self.assertIn("Save picture", ad_fb_btns, ad_fb_btns)
        self.assertIn("Select text", ad_fb_btns, ad_fb_btns)

        # ------------------------------------------------------------------
        # (2) Unified 'Share to Teams' everywhere + raw 'Copy' on code blocks
        # ------------------------------------------------------------------
        # Check report page (section buttons + plain command Copy) and server-view page (bulk + row Share to Teams)
        for rep_path in ("/portal/reports/linux/latest.html", "/portal/reports/linux/servers.html"):
            cdp.go(base + rep_path)
            if "servers.html" in rep_path:
                cdp.wait_js("!!document.querySelector('.srv-copy-all')")
            else:
                cdp.wait_js("!!document.querySelector('#s1 .share-teams')")
            rep_audit = cdp.js("""(() => {
              const shareLabels = [...document.querySelectorAll('.share-teams .t')].map(x => x.textContent.trim());
              const badSelectors = document.querySelectorAll('.copy-toggle, .copy-menu, .copy-opt, .copy-split').length;
              const allBtns = [...document.querySelectorAll('button')].map(b => b.textContent.trim());
              const forbidden = allBtns.filter(t => ['Copy text', 'Copy picture', 'Copy both', 'Copy all shown', 'Copy selected', 'Save PNG'].includes(t));
              const codeBtns = [...document.querySelectorAll('.code .copy')].map(b => ({txt: b.textContent.trim(), hidden: b.hidden}));
              return {rep: location.pathname, shareLabels, badSelectors, forbidden, codeBtns, rowCount: document.querySelectorAll('td.srv-copy-td .share-teams').length};
            })()""")
            self.assertEqual(rep_audit["badSelectors"], 0, rep_audit)
            self.assertEqual(rep_audit["forbidden"], [], rep_audit)
            self.assertTrue(rep_audit["shareLabels"] and all(x == "Share to Teams" for x in rep_audit["shareLabels"]), rep_audit)
            if "servers.html" in rep_path:
                self.assertEqual(rep_audit["rowCount"], 2, rep_audit)
            else:
                self.assertTrue(rep_audit["codeBtns"] and rep_audit["codeBtns"][0]["txt"] == "Copy", rep_audit)

        # Clicking bulk Share to Teams on server-view page writes PNG + HTML + plain text to real Chrome clipboard
        cdp.js("navigator.clipboard.writeText('PREVIOUS_CLIPBOARD_SENTINEL')")
        _cdp_click(cdp, ".srv-copy-all")
        cdp.wait_js("document.querySelector('.srv-copy-all .t').textContent === 'Copied'")
        srv_clip = cdp.js(_read_clipboard_js())
        self.assertEqual(srv_clip[0].get("pngHeader"), [137, 80, 78, 71, 13, 10, 26, 10], srv_clip)
        self.assertIn("srv01.corp.example.mil", srv_clip[0].get("plain", ""), srv_clip)

        # Clicking raw command Copy copies ONLY raw command text (no Teams picture)
        cdp.go(base + "/portal/reports/linux/latest.html")
        cdp.wait_js("!!document.querySelector('#s1 .code .copy')")
        cdp.js("document.getElementById('s1').open = true; navigator.clipboard.writeText('PREVIOUS_CLIPBOARD_SENTINEL');")
        _cdp_click(cdp, "#s1 .code .copy")
        cdp.wait_js("document.querySelector('#s1 .code .copy').textContent === 'Copied'")
        self.assertEqual(cdp.js("navigator.clipboard.readText()"), "systemctl reboot --when=+2min")

        # Check Portal / Operations / ANCC wall pages in Chrome
        for path in (
            "/portal/ad",
            "/portal/netapp",
            "/portal/esxi",
            "/portal/wall?area=health",
            "/portal/wall?area=monitor",
            "/portal/wall?style=cockpit",
        ):
            cdp.go(base + path)
            if path == "/portal/ad":
                cdp.wait_js("!!(window.adPage && window.adPage.draw)")
                cdp.js(const_ad_seed)
            elif path == "/portal/wall?style=cockpit":
                cdp.wait_js("!!document.getElementById('report-down-btn')")
                cdp.js("document.getElementById('report-down-btn').click()")
            cdp.wait_js("!!document.querySelector('.share-teams')")
            audit = cdp.js("""(() => {
              const shareBtns = [...document.querySelectorAll('.share-teams')];
              const labels = shareBtns.map(b => (b.querySelector('.t') ? b.querySelector('.t').textContent : b.textContent).trim());
              const bad = document.querySelectorAll('.copy-toggle, .copy-menu, .copy-opt, .copy-split').length;
              const allBtns = [...document.querySelectorAll('button')].map(b => b.textContent.trim());
              const forbidden = allBtns.filter(t => ['Copy text', 'Copy picture', 'Copy both', 'Copy all shown', 'Copy selected', 'Save PNG'].includes(t));
              return {path: location.pathname + location.search, count: shareBtns.length, labels, bad, forbidden};
            })()""")
            self.assertGreater(audit["count"], 0, audit)
            self.assertEqual(audit["bad"], 0, audit)
            self.assertEqual(audit["forbidden"], [], audit)
            self.assertTrue(all(lbl == "Share to Teams" for lbl in audit["labels"]), audit)

    @unittest.skipUnless(_find_chrome(), "no headless chrome")
    def test_open_share_to_teams_zero_js_errors_all_surfaces(self):
        """1.145.0 gate #1: OPEN Share to Teams in headless Chrome on a wall detail card,
        an ANCC card, a report row, and an Operations page, asserting zero JS errors."""
        tmp_dir, inner_srv, psrv, px_port = _start_proxy_with_report()
        self.addCleanup(shutil.rmtree, tmp_dir, ignore_errors=True)
        self.addCleanup(inner_srv.server_close)
        self.addCleanup(inner_srv.shutdown)
        self.addCleanup(psrv.server_close)
        self.addCleanup(psrv.shutdown)

        chrome_bin = _find_chrome()
        cdp = t145.Cdp145(chrome_bin, 1440, 900)
        self.addCleanup(cdp.close)
        base = "http://127.0.0.1:%d" % px_port
        cdp.call("Emulation.setDeviceMetricsOverride", width=1440, height=900, deviceScaleFactor=1, mobile=False)
        cdp.call("Page.enable")
        cdp.call("Page.addScriptToEvaluateOnNewDocument", source="""
          window.__saJsErrors = [];
          window.addEventListener('error', (ev) => {
            window.__saJsErrors.push('error: ' + (ev.message || (ev.error && ev.error.stack) || String(ev)));
          });
          window.addEventListener('unhandledrejection', (ev) => {
            const r = ev.reason;
            window.__saJsErrors.push('rejection: ' + (r && r.stack ? r.stack : String(r)));
          });
        """)
        cdp.call("Page.bringToFront")
        cdp.call("Browser.grantPermissions", origin=base, permissions=["clipboardReadWrite", "clipboardSanitizedWrite"])
        cdp.call("Browser.setPermission", origin=base, permission={"name": "clipboard-write"}, setting="granted")

        # (1) Wall detail card (wall-share.js:299 SAWallShare.open -> Share to Teams + Close)
        cdp.go(base + "/portal/wall?style=cockpit")
        cdp.wait_js("!!document.querySelector('[data-d^=\"c:\"]')")
        _cdp_click(cdp, '[data-d^="c:"]')
        cdp.wait_js("!!document.querySelector('.dsc [data-share]')")
        _cdp_click(cdp, ".dsc [data-share]")
        cdp.wait_js("!!document.querySelector('.dsc .share .share-teams')")
        wall_panel = cdp.js("""(() => {
          const sh = document.querySelector('.dsc .share');
          const btns = sh ? [...sh.querySelectorAll('.btns button')].map(b => b.textContent.trim()) : [];
          return {
            errors: window.__saJsErrors,
            hasImg: !!(sh && sh.querySelector('img.shi') && sh.querySelector('img.shi').src.startsWith('data:image/png')),
            btns,
          };
        })()""")
        self.assertEqual(wall_panel["errors"], [], wall_panel)
        self.assertTrue(wall_panel["hasImg"], wall_panel)
        self.assertIn("Share to Teams", wall_panel["btns"], wall_panel)
        self.assertIn("Close", wall_panel["btns"], wall_panel)
        cdp.js("navigator.clipboard.writeText('PREVIOUS_CLIPBOARD_SENTINEL')")
        _cdp_click(cdp, ".dsc .share .share-teams")
        cdp.wait_js("document.querySelector('.dsc .share .share-teams .t').textContent === 'Copied'")
        wall_clip = cdp.js(_read_clipboard_js())
        self.assertEqual(wall_clip[0].get("pngHeader"), [137, 80, 78, 71, 13, 10, 26, 10], wall_clip)
        self.assertIn("Wall:", wall_clip[0].get("plain", ""), wall_clip)
        cdp.js("""(() => {
          const cb = [...document.querySelectorAll('.dsc .share .btns button')].find(b => b.textContent.trim() === 'Close');
          if (cb) cb.click();
        })()""")
        cdp.wait_js("!document.querySelector('.dsc .share')")
        self.assertEqual(cdp.js("window.__saJsErrors"), [])

        # (2) ANCC card: Report nodes down modal (wall-fleet.js nodesPanel -> actions) + Ops monitor card
        cdp.go(base + "/portal/wall?style=cockpit")
        cdp.wait_js("!!document.getElementById('report-down-btn')")
        _cdp_click(cdp, "#report-down-btn")
        cdp.wait_js("!!document.querySelector('.fl-share .share-teams, .ancc-modal .share-teams')")
        cdp.js("navigator.clipboard.writeText('PREVIOUS_CLIPBOARD_SENTINEL')")
        _cdp_click(cdp, ".fl-share .share-teams, .ancc-modal .share-teams")
        cdp.wait_js("(() => { const b = document.querySelector('.fl-share .share-teams .t, .ancc-modal .share-teams .t'); return b && b.textContent === 'Copied'; })()")
        ancc_clip = cdp.js(_read_clipboard_js())
        self.assertEqual(ancc_clip[0].get("pngHeader"), [137, 80, 78, 71, 13, 10, 26, 10], ancc_clip)
        self.assertEqual(cdp.js("window.__saJsErrors"), [])

        # Also open an ANCC Teams card modal (card:esxi via SAWallCards.renderModal) and share
        cdp.go(base + "/portal/wall?area=vmware&open=card%3Aesxi")
        cdp.wait_js("!!document.querySelector('.wc-modal .share-teams')")
        cdp.js("navigator.clipboard.writeText('PREVIOUS_CLIPBOARD_SENTINEL')")
        _cdp_click(cdp, ".wc-modal .share-teams")
        cdp.wait_js("document.querySelector('.wc-modal .share-teams .t').textContent === 'Copied'")
        card_clip = cdp.js(_read_clipboard_js())
        self.assertEqual(card_clip[0].get("pngHeader"), [137, 80, 78, 71, 13, 10, 26, 10], card_clip)
        self.assertIn("sita01-esx", card_clip[0].get("plain", ""), card_clip)
        self.assertEqual(cdp.js("window.__saJsErrors"), [])

        # (3) Report row (server-view report per-row Share to Teams)
        cdp.go(base + "/portal/reports/linux/servers.html")
        cdp.wait_js("!!document.querySelector('td.srv-copy-td .share-teams')")
        cdp.js("navigator.clipboard.writeText('PREVIOUS_CLIPBOARD_SENTINEL')")
        _cdp_click(cdp, "td.srv-copy-td .share-teams")
        cdp.wait_js("(() => { const t = document.querySelector('td.srv-copy-td .share-teams .t'); return (window.__saJsErrors && window.__saJsErrors.length) || (t && t.textContent !== 'Share to Teams' && t.textContent !== 'Copying\\u2026'); })()")
        row_st = cdp.js("""(() => ({
          errors: window.__saJsErrors,
          lbl: document.querySelector('td.srv-copy-td .share-teams .t')?.textContent,
          bar: document.querySelector('.scopy-bar .st')?.textContent
        }))()""")
        self.assertEqual(row_st["errors"], [], row_st)
        self.assertEqual(row_st["lbl"], "Copied", row_st)
        row_clip = cdp.js(_read_clipboard_js())
        self.assertEqual(row_clip[0].get("pngHeader"), [137, 80, 78, 71, 13, 10, 26, 10], row_clip)
        self.assertIn("srv01.corp.example.mil", row_clip[0].get("plain", ""), row_clip)
        self.assertEqual(cdp.js("window.__saJsErrors"), [])

        # (4) Operations page (/portal/esxi toolbar + row Share to Teams)
        cdp.go(base + "/portal/esxi")
        cdp.wait_js("!!document.querySelector('.share-teams[data-scope=\"all\"]')")
        cdp.js("navigator.clipboard.writeText('PREVIOUS_CLIPBOARD_SENTINEL')")
        _cdp_click(cdp, '.share-teams[data-scope="all"]')
        cdp.wait_js("document.querySelector('.share-teams[data-scope=\"all\"] .t').textContent === 'Copied'")
        ops_clip = cdp.js(_read_clipboard_js())
        self.assertEqual(ops_clip[0].get("pngHeader"), [137, 80, 78, 71, 13, 10, 26, 10], ops_clip)
        self.assertIn("sita01-esx", ops_clip[0].get("plain", ""), ops_clip)
        self.assertEqual(cdp.js("window.__saJsErrors"), [])


class DocAndErrorCodeConsistencyTests(unittest.TestCase):
    def test_error_codes_and_troubleshooting_match_task1(self):
        doc = (ROOT / "docs" / "SITE_PORTAL.md").read_text(encoding="utf-8")
        airgap_doc = (ROOT / "docs" / "AIRGAP_READINESS.md").read_text(encoding="utf-8")
        ops_src = (ROOT / "roles" / "site_portal_stack" / "files" / "ops_match.py").read_text(encoding="utf-8")
        sp_src = (ROOT / "roles" / "site_portal_stack" / "files" / "site_portal.py").read_text(encoding="utf-8")
        kit_src = (ROOT / "scripts" / "airgap-kit-load.sh").read_text(encoding="utf-8")

        for code in ("SA-ANCC-01", "SA-ANCC-02", "SA-OPS-01", "SA-OPS-02"):
            self.assertIn("### " + code, doc)
        for dead in ("SA-OPS-03", "SA-OPS-04"):
            self.assertNotIn(dead, ops_match.ERRORS)
            self.assertNotIn(dead, doc)
        self.assertIn("### SA-KIT-04", airgap_doc)
        self.assertIn("SA-KIT-04", kit_src)
        self.assertIn("See docs/SITE_PORTAL.md#", ops_src)
        self.assertIn("See docs/SITE_PORTAL.md#sa-ops-01", sp_src)
        for js_name in ("esxi-page.js", "wall-page.js"):
            js_src = (t145.PORTAL_STATIC / js_name).read_text(encoding="utf-8")
            self.assertIn("docs/SITE_PORTAL.md#", js_src, js_name)

    def test_admin_run_permission_and_removed_looks_docs(self):
        doc = (ROOT / "docs" / "SITE_PORTAL.md").read_text(encoding="utf-8")
        defaults = (ROOT / "roles" / "site_portal_stack" / "defaults" / "main.yml").read_text(encoding="utf-8")
        # Admins open Admin page / view only; running needs portal_runners / portal_run_groups
        self.assertIn("does not grant run access", doc)
        self.assertIn("does NOT grant run access", defaults)
        # Removed looks not offered in docs/SITE_PORTAL.md
        for removed in ("`chroma`", "`press`", "`tower`"):
            self.assertNotIn(removed, doc)
        self.assertIsNone(re.search(r"(?:Looks|styles?)\s*:\s*[^\n]*\brelay\b", doc, re.I))
        self.assertNotIn("`atlas`, `atlas-clean`, `atlas-night`, `strata`, `relay`", doc)


if __name__ == "__main__":
    unittest.main()
