#!/usr/bin/env python3
"""1.145.0: Unified look across portal/ANCC/Operations/reports, Contour-then-Metro order & Relay removal,
report website <- Site portal link & look sync, Share to Teams on Operations pages, and hardened
copy/fallback UX in headless Chrome (granted, denied, HTTP insecure, large tables, saved double-run, no ClipboardItem)."""
import glob
import http.client
import http.server
import importlib.util
import json
import os
import re
import shutil
import subprocess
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

import site_portal as sp
import site_portal_filters as spf
import site_report_web as rw
import portal_access as pa
import test_portal_144 as t144
import test_report_hover as RH


class Cdp145(RH.Cdp):
    """Cdp client with extra Chromium flags, navigation wait, and polling helper."""

    def __init__(self, browser, width, height, extra_args=()):
        self.prof = tempfile.mkdtemp()
        args = [
            browser, "--headless=new", "--disable-gpu", "--no-sandbox", "--remote-debugging-port=0",
            "--user-data-dir=" + self.prof, "--window-size=%d,%d" % (width, height),
        ] + list(extra_args) + ["about:blank"]
        self.p = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        port_file, end, got = os.path.join(self.prof, "DevToolsActivePort"), time.time() + 30, ""
        while not got:
            if os.path.exists(port_file):
                with open(port_file) as f:
                    got = f.read().strip()
            if not got and time.time() > end:
                raise RuntimeError("Chrome gave no DevTools port")
            time.sleep(0.1)
        port = int(got.split()[0])
        import socket, base64
        page = [t for t in json.load(urllib.request.urlopen("http://127.0.0.1:%d/json/list" % port, timeout=10))
                if t["type"] == "page"][0]
        path = page["webSocketDebuggerUrl"].split(str(port), 1)[1]
        self.s = socket.create_connection(("127.0.0.1", port), timeout=30)
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall(("GET %s HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n" % (path, port, key)).encode())
        head = b""
        while b"\r\n\r\n" not in head:
            head += self.s.recv(1)
        assert b" 101 " in head.split(b"\r\n")[0], head
        self.n = 0

    def js(self, expr):
        r = self.call("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True, userGesture=True)
        return r.get("result", {}).get("value")

    def go(self, url, timeout=15):
        self.call("Page.navigate", url=url)
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.js("document.readyState === 'complete'"):
                time.sleep(0.15)
                return
            time.sleep(0.05)

    def wait_js(self, expr, timeout=15):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.js(expr):
                return True
            time.sleep(0.05)
        raise AssertionError("Timed out waiting for JS: " + expr)

def open_share(test, cdp, selector, title):
    button = "document.querySelector(%s)" % json.dumps(selector)
    test.assertTrue(cdp.wait_js(button + "?.getBoundingClientRect().width > 0"), selector)
    test.assertEqual(cdp.js(button + ".textContent.trim()"), "Share to Teams")
    cdp.js(button + ".click()")
    dialog = "document.querySelector('#sa-teams-modal[open]')"
    test.assertEqual(cdp.js(dialog + ".querySelector('h2').textContent"), "Share to Teams · " + title)
    test.assertTrue(cdp.js(dialog + ".querySelector('img').src.startsWith('data:image/png;')"))
    test.assertTrue(cdp.js("document.documentElement.scrollWidth <= innerWidth + 1 && " +
                           dialog + ".scrollWidth <= " + dialog + ".clientWidth + 1"))
    plain = cdp.js(dialog + ".querySelector('pre').textContent")
    cdp.js(dialog + ".querySelector('.sa-teams-close').click()")
    return plain


TEMPLATES = ROOT / "roles" / "site_email" / "templates"
PORTAL_FILES = ROOT / "roles" / "site_portal_stack" / "files"
PORTAL_STATIC = PORTAL_FILES / "static"

EXPECTED_LOOK_ORDER = [
    "atlas", "contour-lite",
    "metro-atlas", "metro-calm", "metro-wall", "metro",
    "atlas-clean", "atlas-night", "strata",
]


class LooksAndRelay145(unittest.TestCase):
    def test_fixed_look_order_and_relay_removed(self):
        self.assertEqual(list(spf.SKIN_KEYS), EXPECTED_LOOK_ORDER)
        self.assertEqual(list(sp.SKIN_KEYS), EXPECTED_LOOK_ORDER)
        self.assertNotIn("relay", spf.SKINS)
        self.assertNotIn("relay", sp.SKIN_KEYS)
        self.assertNotIn("relay", sp.WALL_STYLES)
        self.assertEqual(sp.WALL_STYLES, ("lights", "cockpit", "map"))                            # 1.148.4: Strata and Metro removed

        page = sp.shell(sp.Config({
            "PORTAL_DATA": "/tmp/sa-145-looks", "PORTAL_REPORTS": "/tmp", "PORTAL_ACTIONS": "/nonexistent",
            "PORTAL_AAP_URL": "http://127.0.0.1:9", "PORTAL_AAP_TOKEN": "x",
        }), "T", "<p>x</p>")
        opts = re.findall(r'<option value="([a-z-]+)"', page)
        self.assertEqual(opts, EXPECTED_LOOK_ORDER)
        self.assertNotIn("relay", opts)

    def test_relay_falls_back_with_one_warning(self):
        with self.assertLogs(sp.__name__, level="WARNING") as log:
            cfg = sp.Config({
                "PORTAL_DATA": "/tmp/sa-145-looks", "PORTAL_REPORTS": "/tmp", "PORTAL_ACTIONS": "/nonexistent",
                "PORTAL_AAP_URL": "http://127.0.0.1:9", "PORTAL_AAP_TOKEN": "x",
                "PORTAL_LOOK": "relay",
            })
        self.assertEqual(cfg.skin, sp.DEFAULT_SKIN)
        self.assertEqual(len(log.records), 1)
        with self.assertLogs(sp.__name__, level="WARNING") as wlog:
            cfg2 = sp.Config({
                "PORTAL_DATA": "/tmp/sa-145-looks", "PORTAL_REPORTS": "/tmp", "PORTAL_ACTIONS": "/nonexistent",
                "PORTAL_AAP_URL": "http://127.0.0.1:9", "PORTAL_AAP_TOKEN": "x",
                "PORTAL_WALL_STYLE": "relay",
            })
        self.assertEqual(cfg2.wall_style, "cockpit")
        self.assertEqual(len(wlog.records), 1)

        # portal-theme.js warns ONCE on saved 'relay' and clears localStorage
        script = r"""
        const vm = require("vm"), fs = require("fs"), assert = require("assert");
        const warns = [], store = new Map([["site-portal-look", "relay"]]);
        const attrs = {"data-skin": "metro-atlas", "data-skin-default": "metro-atlas"};
        const root = {
          getAttribute: k => attrs[k] ?? null,
          setAttribute: (k, v) => { attrs[k] = String(v); },
          classList: {toggle() {}, contains() { return false; }},
        };
        const ctx = {
          document: {documentElement: root, addEventListener() {}},
          window: {}, location: {search: ""},
          localStorage: {getItem: k => store.get(k) ?? null, removeItem: k => store.delete(k)},
          console: {warn: (...a) => warns.push(a)},
          URLSearchParams,
        };
        const src = fs.readFileSync(process.argv[1], "utf8");
        vm.runInNewContext(src, ctx);
        vm.runInNewContext(src, ctx);
        assert.strictEqual(attrs["data-skin"], "metro-atlas");
        assert.strictEqual(store.has("site-portal-look"), false);
        assert.strictEqual(warns.length, 1);
        """
        subprocess.run(["node", "-e", script, str(PORTAL_STATIC / "portal-theme.js")], check=True)

    def test_wall_css_inherits_portal_look_and_has_no_relay(self):
        for fname in ("vi-netapp.css", "site-map.css"):
            txt = (PORTAL_STATIC / fname).read_text(encoding="utf-8")
            self.assertNotIn('data-skin="relay"', txt, fname)
            for gone in ("style-relay", "style-strata", "style-metro"):
                self.assertNotIn(gone, txt, fname)
        # 1.153.0: the wall's own styles and page files are retired; VI & NetApp takes portal look tokens directly
        self.assertFalse((PORTAL_STATIC / "wall-styles.css").exists())
        self.assertFalse((PORTAL_STATIC / "wall-styles.js").exists())
        wcss = (PORTAL_STATIC / "vi-netapp.css").read_text(encoding="utf-8")
        for tok in ("var(--bg", "var(--card", "var(--accent"):
            self.assertIn(tok, wcss)


class ReportWebLookAndCopy145(unittest.TestCase):
    def test_report_templates_and_board_carry_portal_looks_and_left_portal_link(self):
        import yaml
        from jinja2 import Environment, FileSystemLoader
        sys.path.insert(0, str(ROOT / "plugins" / "filter"))
        import site_filters

        env = Environment(loader=FileSystemLoader(str(TEMPLATES)))
        env.filters.update({k: v for k, v in site_filters.FilterModule().filters().items()})
        base_vars = {
            "report_email_header_text": "SITEA operations",
            "report_web_theme": "atlas",
            "portal_look": "atlas",
            "report_portal_look": "auto",
            "report_portal_link": "auto",
            "report_portal_url": "/portal/",
            "_page_logo_cid": "",
            "_page_logo_size": [0, 0],
            "_page_runs": [],
            "_email_footer": "AAP job 10, started by SITEA, 2026-11-29 06:00 UTC.",
            "_page_template": "Daily Check",
            "_page_job": "10",
            "_report": {
                "title": "Daily Check",
                "subtitle": "All systems",
                "status": "ok",
                "summary": ["All systems healthy"],
                "sections": [{"id": "s1", "title": "Summary", "status": "ok",
                              "intro": "Checks", "bullets": ["All good"]}],
            },
        }
        for tpl_name in ("report_atlas.html.j2", "report_brief.html.j2", "report_ops.html.j2"):
            rendered = env.get_template(tpl_name).render(**base_vars)
            self.assertIn('data-skin="atlas" data-skin-default="atlas"', rendered, tpl_name)
            self.assertIn(':root[data-skin="metro"]', rendered, tpl_name)

        # Vars default resolution: portal_url and portal_look
        vdoc = yaml.safe_load((ROOT / "roles" / "site_email" / "vars" / "main.yml").read_text(encoding="utf-8"))
        jenv = Environment()
        self.assertEqual(jenv.from_string(vdoc["_web_portal_link"]).render(
            report_portal_link="auto", report_portal_url="", portal_url="https://stigman.corp.example.mil/portal/"),
            "https://stigman.corp.example.mil/portal/")
        self.assertEqual(jenv.from_string(vdoc["_web_portal_look"]).render(
            report_portal_look="auto", portal_look="contour-lite"),
            "contour-lite")

        board = rw.index_board([], "index.html", "SITEA Reports", None, "2026-11-29 06:00 UTC",
                               js="", portal="/portal/", portal_look="atlas")
        self.assertIn('data-skin="atlas" data-skin-default="atlas"', board)
        self.assertIn('&larr; Site portal</a>', board)
        self.assertIn(':root[data-skin="metro"]', board)

        standalone = rw.back_link("<html><head></head><body><div class=\"appbar-in\"><!--site-report-back--></div></body></html>",
                                  "latest.html", "", None, "/portal/")
        self.assertIn('<a class="sr-portal" href="/portal/"', standalone)
        self.assertIn('&larr; Site portal</a>', standalone)

    def test_site_report_js_ascii_and_no_forbidden_tokens(self):
        src = (TEMPLATES / "site_report.js").read_text(encoding="utf-8")
        src.encode("ascii")
        for bad in ("{{", "{%", "{#", "</script", ".innerHTML"):
            self.assertNotIn(bad, src)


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


class ChromeE2E145(unittest.TestCase):
    @unittest.skipUnless(_find_chrome(), "no headless chrome")
    def test_end_to_end_145_in_chrome(self):
        from jinja2 import Environment, FileSystemLoader
        import site_filters

        # Render two real report pages (normal + large 1100-row table + saved double-run page) into harness reports dir.
        tmp_dir = Path(tempfile.mkdtemp(prefix="sa145rep-"))
        self.addCleanup(shutil.rmtree, tmp_dir, ignore_errors=True)
        h = t144.PortalServerHarness(str(tmp_dir))
        rep_dir = Path(h.rep)
        env = Environment(loader=FileSystemLoader(str(TEMPLATES)))
        env.filters.update({k: v for k, v in site_filters.FilterModule().filters().items()})
        many_rows = [["web%04d.corp.example.mil" % i, "OK", "Passed baseline check %d" % i] for i in range(1100)]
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
                    {"id": "s1", "title": "Summary", "status": "warning", "intro": "Key notes",
                     "text": "web0001.corp.example.mil needs kernel reboot"},
                    {"id": "s2", "title": "Large table", "status": "ok", "intro": "All hosts",
                     "columns": ["Host", "Status", "Detail"], "rows": many_rows},
                ],
            },
        }
        raw_report = env.get_template("report_atlas.html.j2").render(**tpl_vars)
        # Convert to hosted web copy + extract site-report.<hash>.js as site_report_web publishes it
        web_html = rw.web_page(raw_report, [], "atlas")
        js_text = rw.page_script(raw_report)
        rep_sub = rep_dir / "linux"
        rep_sub.mkdir(parents=True)
        (rep_dir / "site-report.js").write_text(js_text, encoding="utf-8")
        page_html = rw.deferred_page(rw.back_link(web_html, "linux/latest.html", "index.html", None, "/portal/"),
                                     "linux/latest.html", js_text, "site-report.js")
        vtag = re.search(r'site-report\.[0-9a-f]+\.js', page_html)
        if vtag:
            (rep_dir / vtag.group(0)).write_text(js_text, encoding="utf-8")
        (rep_sub / "latest.html").write_text(page_html, encoding="utf-8")
        board_html = rw.index_board([
            {"key": "linux", "name": "Linux health", "status": "warning", "title": "1 warning",
             "when": "2026-11-29 06:00 UTC", "latest": "linux/latest.html", "page": "linux/latest.html",
             "counts": {"critical": 0, "warning": 1, "low": 0}},
        ], "index.html", "SITEA Reports", None, "2026-11-29 06:00 UTC", js=js_text, portal="/portal/", portal_look="metro-atlas")
        (rep_dir / "index.html").write_text(board_html, encoding="utf-8")

        h.cfg.wall_network_views = True
        inner_srv, inner_port = h.start()
        self.addCleanup(inner_srv.shutdown)
        self.addCleanup(inner_srv.server_close)

        class Proxy(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt, *a):
                pass
            def _handle(self, method):
                tp = self.path
                if tp.startswith("/portal/"):
                    tp = tp[7:]
                elif tp == "/portal":
                    tp = "/"
                hdrs = {"X-SSL-Client-Verify": "SUCCESS", "X-SSL-Client-S-DN": t144.DN,
                        "Host": self.headers.get("Host") or "127.0.0.1"}
                if self.headers.get("If-None-Match"):
                    hdrs["If-None-Match"] = self.headers["If-None-Match"]
                class _NoRedir(urllib.request.HTTPRedirectHandler):
                    def redirect_request(self_r, r, fp, c, m, hd, nu):
                        return None
                _op = urllib.request.build_opener(_NoRedir)
                req = urllib.request.Request("http://127.0.0.1:%d%s" % (inner_port, tp), method=method, headers=hdrs)
                try:
                    with _op.open(req, timeout=10) as r:
                        code = r.status
                        resp_hdrs = list(r.headers.items())
                        data = r.read()
                except urllib.error.HTTPError as e:
                    code = e.code
                    resp_hdrs = list(e.headers.items())
                    data = e.read()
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
        self.addCleanup(psrv.shutdown)
        self.addCleanup(psrv.server_close)

        # Also test /portal/reports/ ETag invalidation and server-side look injection directly over HTTP
        conn = http.client.HTTPConnection("127.0.0.1", px_port, timeout=10)
        conn.request("GET", "/portal/reports/linux/latest.html")
        r1 = conn.getresponse()
        body1 = r1.read().decode("utf-8")
        etag1 = r1.getheader("ETag")
        self.assertEqual(r1.status, 200)
        self.assertEqual(r1.getheader("Content-Security-Policy"), sp.REPORT_CSP)
        self.assertIn('data-skin="metro-atlas"', body1)
        self.assertIn('data-portal-url="/portal/"', body1)
        self.assertIn('id="sa-portal-fonts"', body1)
        self.assertIn('&larr; Site portal</a>', body1)
        conn.close()

        conn = http.client.HTTPConnection("127.0.0.1", px_port, timeout=10)
        conn.request("GET", "/portal/reports/linux/latest.html", headers={"If-None-Match": etag1})
        r304 = conn.getresponse()
        r304.read()
        self.assertEqual(r304.status, 304)
        conn.close()

        st, warn = h.cfg.look_store.read()
        h.cfg.look_store.set_look("atlas", h.cfg.look_store.revision(st, warn), "admin.corp.example.mil", "2026-11-29T06:00:00Z")
        conn = http.client.HTTPConnection("127.0.0.1", px_port, timeout=10)
        conn.request("GET", "/portal/reports/linux/latest.html", headers={"If-None-Match": etag1})
        r2 = conn.getresponse()
        body2 = r2.read().decode("utf-8")
        self.assertEqual(r2.status, 200)
        self.assertIn('data-skin="atlas"', body2)
        conn.close()

        chrome_bin = _find_chrome()
        cdp = Cdp145(chrome_bin, 1440, 900)
        self.addCleanup(cdp.close)
        base = "http://127.0.0.1:%d" % px_port

        cdp.call("Page.bringToFront")
        cdp.call("Browser.grantPermissions",
                 origin=base,
                 permissions=["clipboardReadWrite", "clipboardSanitizedWrite"])
        cdp.call("Browser.setPermission",
                 origin=base,
                 permission={"name": "clipboard-write"},
                 setting="granted")

        cdp.go(base + "/portal/reports/")
        for width in (1280, 800):
            cdp.call("Emulation.setDeviceMetricsOverride", width=width, height=800, deviceScaleFactor=1, mobile=False)
            for theme in ("light", "dark"):
                cdp.js("document.documentElement.dataset.theme=" + json.dumps(theme))
                plain = open_share(self, cdp, "details.rr .share-teams", "Linux health")
                self.assertIn("1 warning", plain)
                self.assertIn(base + "/portal/reports/linux/latest.html", plain)
        cdp.call("Emulation.clearDeviceMetricsOverride")

        # 1. Unified look (atlas vs metro) across ANCC wall, Operations, and Report website
        def open_with_look(path, look, theme="light"):
            cdp.go(base + path)
            cdp.js("""(() => {
              if (%s === 'NONE') localStorage.removeItem('site-portal-look');
              else localStorage.setItem('site-portal-look', %s);
              if (%s === 'auto') localStorage.removeItem('site-report-theme');
              else localStorage.setItem('site-report-theme', %s);
            })()""" % (json.dumps(look), json.dumps(look), json.dumps(theme), json.dumps(theme)))
            cdp.go(base + path)
            return cdp.js("""(() => ({
              skin: document.documentElement.getAttribute('data-skin'),
              theme: document.documentElement.getAttribute('data-theme'),
              bg: getComputedStyle(document.body).backgroundColor,
              accent: getComputedStyle(document.documentElement).getPropertyValue('--accent').trim(),
              portalLink: (document.querySelector('.sr-portal,.plink') || {}).textContent || '',
              portalHref: (document.querySelector('.sr-portal,.plink') || {}).getAttribute ? (document.querySelector('.sr-portal,.plink').getAttribute('href') || '') : ''
            }))()""")

        ops_atlas = open_with_look("/portal/ops", "atlas", "light")
        ops_metro = open_with_look("/portal/ops", "metro", "light")
        ad_atlas = open_with_look("/portal/ad", "atlas", "light")
        ad_metro = open_with_look("/portal/ad", "metro", "light")
        rep_atlas = open_with_look("/portal/reports/linux/latest.html", "atlas", "light")
        rep_metro = open_with_look("/portal/reports/linux/latest.html", "metro", "light")

        for tag, d in (("ops_atlas", ops_atlas), ("ad_atlas", ad_atlas), ("rep_atlas", rep_atlas)):
            self.assertEqual(d["skin"], "atlas", tag)
            self.assertEqual(d["accent"], "#6246a8", (tag, d))
        for tag, d in (("ops_metro", ops_metro), ("ad_metro", ad_metro), ("rep_metro", rep_metro)):
            self.assertEqual(d["skin"], "metro", tag)
            self.assertEqual(d["accent"], "#0b6ea0", (tag, d))
        self.assertIn("Site portal", rep_atlas["portalLink"])
        self.assertIn("\u2190", rep_atlas["portalLink"])
        self.assertEqual(rep_atlas["portalHref"], "/portal/")

        # Dark theme works across surfaces too
        ops_dark = open_with_look("/portal/ops", "metro", "dark")
        rep_dark = open_with_look("/portal/reports/linux/latest.html", "metro", "dark")
        self.assertEqual(ops_dark["theme"], "dark")
        self.assertEqual(rep_dark["theme"], "dark")
        self.assertEqual(ops_dark["bg"], "rgb(16, 17, 20)")
        self.assertEqual(rep_dark["bg"], "rgb(16, 17, 20)")

        # 1.153.0: old /portal/wall?style=metro redirects to /portal/ops and keeps the viewer's Look
        cdp.go(base + "/portal/ops")
        cdp.js("localStorage.setItem('site-portal-look', 'atlas'); localStorage.setItem('site-report-theme', 'light');")
        cdp.go(base + "/portal/wall?style=metro")
        cdp.wait_js("location.pathname.endsWith('/portal/ops') && !!document.getElementById('vi-netapp')")
        view_state = cdp.js("""(() => ({
            skin: document.documentElement.getAttribute('data-skin'),
            accent: getComputedStyle(document.documentElement).getPropertyValue('--accent').trim(),
            sideScroll: document.documentElement.scrollWidth > window.innerWidth
        }))()""")
        self.assertEqual(view_state["skin"], "atlas")
        self.assertEqual(view_state["accent"], "#6246a8")
        self.assertFalse(view_state["sideScroll"], view_state)

        # 2. Share to Teams modal on Active Directory Operations page + granted Copy
        for ops_path, title_part in (
            ("/portal/ad", "Active Directory"),
        ):
            cdp.go(base + ops_path)
            if ops_path == "/portal/ad":
                cdp.wait_js("!!(window.adPage && window.adPage.draw)")
                cdp.js("""(() => {
                  if (document.querySelector('.sa-teams-btn')) return;
                  window.adPage.draw({
                    db: {
                      on: true, age: 5, stale: '', refreshing: false, missing: false,
                      model: {
                        run: {
                          run_id: 'r1', status: 'warning', old: false, age_min: 2,
                          as_of: '2026-11-29 06:00', at_shown: '2026-11-29 06:00 UTC',
                          domain: 'corp.example.mil', dcs: 1, dcs_read: 1, repl_dcs: 1, repl_read: 1
                        },
                        dcs: [{
                          dc: 'sita01-dc01.corp.example.mil', site: 'SITEA', domain: 'corp.example.mil',
                          dns_host: 'sita01-dc01.corp.example.mil', dsa_guid: '0000-0001',
                          now: 'warning', since_shown: '05:50', runs_since: 2, longer: false,
                          read: true, repl_read: true, trend: ['ok', 'warning'],
                          worst: 'Sysvol check slow', problem_texts: ['Sysvol check slow']
                        }],
                        links: [], hist: [], times: ['05:50', '06:00'],
                        matrix_html: '<div><p>OK</p></div>', map: {sites: []}
                      }
                    },
                    sw: {on: false, why: 'off in harness', every: 600},
                    old_after: 90
                  });
                })()""")
            cdp.wait_js("!!document.querySelector('.share-teams[data-scope=\"all\"], .share-teams')")
            share_res = cdp.js("""(async () => {
              const btn = document.querySelector('.share-teams[data-scope="all"]') || document.querySelector('.share-teams');
              const txt = btn && btn.querySelector('.t') ? btn.querySelector('.t').textContent : (btn ? btn.textContent : '');
              btn.click();
              for (let i = 0; i < 40; i++) {
                const stEl = (btn.closest('.ops-card, .adp-card, section, main') || document).querySelector('.copy-bar .st');
                const cur = btn.querySelector('.t') ? btn.querySelector('.t').textContent : btn.textContent;
                if (cur === 'Copied' || cur === 'Text only' || cur === 'Copy failed' || (stEl && stEl.textContent && !stEl.textContent.includes('Writing'))) {
                  return {txt, cur, cls: btn.className, st: stEl ? stEl.textContent : cur};
                }
                await new Promise(r => setTimeout(r, 30));
              }
              return {txt, timeout: true};
            })()""")
            self.assertEqual(share_res.get("txt"), "Share to Teams", (ops_path, share_res))
            self.assertTrue("Copied" in share_res.get("cur", "") or "Copied" in share_res.get("st", ""), (ops_path, share_res))
            # Also verify single-action Share to Teams modal (SAPortalCopy.openTeamsShareModal) has only ['Share to Teams']
            modal_info = cdp.js("""(async () => {
              const btn = document.querySelector('.sa-teams-btn');
              if (btn) btn.click();
              else if (window.SAPortalCopy && window.SAPortalCopy.openTeamsShareModal) {
                await window.SAPortalCopy.openTeamsShareModal({title: document.title, lines: ['Line 1'], status: 'OK'});
              }
              const ov = document.getElementById('sa-teams-modal');
              const img = ov && ov.querySelector('.sa-teams-img');
              if (img && img.decode) { try { await img.decode(); } catch (_) {} }
              const msg = ov && ov.querySelector('.sa-teams-msg');
              const btns = ov ? [...ov.querySelectorAll('.sa-teams-btns button')].map(b => (b.querySelector('.t') ? b.querySelector('.t').textContent : b.textContent)) : [];
              const closeBtn = ov && ov.querySelector('.sa-teams-close');
              const ok = {
                open: !!(ov && !ov.hidden),
                h2: (ov && ov.querySelector('h2') && ov.querySelector('h2').textContent) || '',
                hasMsg: !!(msg && msg.textContent.trim().length > 5),
                imgOk: !!(img && img.src.startsWith('data:image/png;base64,') && img.naturalWidth > 100),
                btns
              };
              if (closeBtn) closeBtn.click();
              return ok;
            })()""")
            self.assertTrue(modal_info["open"], (ops_path, modal_info))
            self.assertTrue(modal_info["hasMsg"], ops_path)
            self.assertTrue(modal_info["imgOk"], ops_path)
            self.assertEqual(modal_info["btns"], ["Share to Teams"], (ops_path, modal_info))

        # 3. Large table copy (1,100 rows) + Saved page double-run + No ClipboardItem + Denied + HTTP
        cdp.go(base + "/portal/reports/linux/latest.html")
        cdp.wait_js("!!document.querySelector('#s2 .share-teams')")
        large_copy = cdp.js("""(async () => {
          try {
            const sec = document.getElementById('s2');
            sec.open = true;
            const sp = sec.querySelector('.share-teams');
            const captured = [];
            const origWrite = navigator.clipboard.write.bind(navigator.clipboard);
            navigator.clipboard.write = async (items) => {
              const it = items[0];
              captured.push({
                html: await (await it.getType('text/html')).text(),
                plain: await (await it.getType('text/plain')).text(),
              });
              return origWrite(items);
            };
            sp.click();
            for (let i = 0; i < 60; i++) {
              const st = sec.querySelector('.scopy-bar .st').textContent;
              if (st && !st.includes('Writing') && !st.includes('Copying')) break;
              await new Promise(r => setTimeout(r, 30));
            }
            return {
              st: sec.querySelector('.scopy-bar .st').textContent,
              plainLines: captured[0] ? captured[0].plain.split('\\n').length : 0,
              hasTruncNote: captured[0] ? captured[0].html.includes('more rows omitted for HTML clipboard size') : false
            };
          } catch (e) {
            return {st: 'ERR: ' + String(e)};
          }
        })()""")
        self.assertIn("Copied", large_copy.get("st", repr(large_copy)), large_copy)
        self.assertTrue(large_copy["hasTruncNote"], large_copy)
        self.assertGreater(large_copy["plainLines"], 1000)

        # Saved-page double-run test in Chrome: serialize live mutated DOM, write as saved.html, open -> script runs again!
        saved_dom = cdp.js("'<!DOCTYPE html>\\n' + document.documentElement.outerHTML")
        (rep_sub / "saved.html").write_text(saved_dom, encoding="utf-8")
        cdp.go(base + "/portal/reports/linux/saved.html")
        double_check = cdp.js("""(async () => {
          const s1 = document.getElementById('s1'), s2 = document.getElementById('s2');
          const res = {
            s1Shares: s1.querySelectorAll('.share-teams').length,
            s1Bars: s1.querySelectorAll('.scopy-bar').length,
            s2Caps: s2.querySelectorAll('.capbar').length,
          };
          s1.querySelector('.share-teams').click();
          for (let i = 0; i < 40; i++) {
            const st = s1.querySelector('.scopy-bar .st').textContent;
            if (st && !st.includes('Writing') && !st.includes('Copying')) { res.copySt = st; break; }
            await new Promise(r => setTimeout(r, 30));
          }
          return res;
        })()""")
        self.assertEqual(double_check["s1Shares"], 1, double_check)
        self.assertEqual(double_check["s1Bars"], 1, double_check)
        self.assertEqual(double_check["s2Caps"], 1, double_check)
        self.assertIn("Copied", double_check.get("copySt", ""), double_check)

        # Firefox-style no ClipboardItem
        cdp.go(base + "/portal/reports/linux/latest.html")
        no_ci = cdp.js("""(async () => {
          delete window.ClipboardItem;
          const s1 = document.getElementById('s1');
          s1.querySelector('.share-teams').click();
          for (let i = 0; i < 40; i++) {
            const st = s1.querySelector('.scopy-bar .st').textContent;
            if (st && !st.includes('Writing') && !st.includes('Copying')) break;
            await new Promise(r => setTimeout(r, 30));
          }
          const fb = s1.querySelector('.copy-fb');
          return {
            st: s1.querySelector('.scopy-bar .st').textContent,
            hasSaveBtn: !!(fb && [...fb.querySelectorAll('button')].some(b => b.textContent === 'Save picture')),
            hasSelBtn: !!(fb && [...fb.querySelectorAll('button')].some(b => b.textContent === 'Select text'))
          };
        })()""")
        self.assertIn("ClipboardItem", no_ci["st"], no_ci)
        self.assertTrue(no_ci["hasSaveBtn"], no_ci)
        self.assertTrue(no_ci["hasSelBtn"], no_ci)

        # Clipboard permission DENIED via CDP Browser.setPermission + NotAllowedError fallback check
        cdp.call("Browser.setPermission",
                 origin=base,
                 permission={"name": "clipboard-write"},
                 setting="denied")
        cdp.go(base + "/portal/reports/linux/latest.html")
        real_denied = cdp.js("""(async () => {
          const s1 = document.getElementById('s1');
          s1.querySelector('.share-teams').click();
          for (let i = 0; i < 40; i++) {
            const st = s1.querySelector('.scopy-bar .st').textContent;
            if (st && !st.includes('Writing') && !st.includes('Copying')) break;
            await new Promise(r => setTimeout(r, 30));
          }
          const fb = s1.querySelector('.copy-fb');
          return {
            st: s1.querySelector('.scopy-bar .st').textContent,
            hasFb: !!fb,
          };
        })()""")
        # Even if headless Chrome falls back cleanly or throws NotAllowedError on denied clipboard-write:
        if "denied" in real_denied["st"].lower():
            self.assertTrue(real_denied["hasFb"], real_denied)
        denied_res = cdp.js("""(async () => {
          navigator.clipboard.write = async () => { const e = new Error('Permission denied'); e.name = 'NotAllowedError'; throw e; };
          navigator.clipboard.writeText = async () => { const e = new Error('Permission denied'); e.name = 'NotAllowedError'; throw e; };
          document.execCommand = () => false;
          const s1 = document.getElementById('s1');
          s1.querySelector('.share-teams').click();
          for (let i = 0; i < 40; i++) {
            const st = s1.querySelector('.scopy-bar .st').textContent;
            if (st && !st.includes('Writing') && !st.includes('Copying')) break;
            await new Promise(r => setTimeout(r, 30));
          }
          const fb = s1.querySelector('.copy-fb');
          const selBtn = fb && [...fb.querySelectorAll('button')].find(b => b.textContent === 'Select text');
          if (selBtn) selBtn.click();
          const ta = fb && fb.querySelector('.copy-fb-text');
          return {
            st: s1.querySelector('.scopy-bar .st').textContent,
            hasFb: !!fb,
            hasSave: !!(fb && [...fb.querySelectorAll('button')].some(b => b.textContent === 'Save picture')),
            taVisible: !!(ta && !ta.hidden && ta.value.includes('web0001')),
            taVal: ta ? ta.value : ''
          };
        })()""")
        self.assertIn("denied", denied_res["st"].lower(), denied_res)
        self.assertTrue(denied_res["hasFb"] and denied_res["hasSave"] and denied_res["taVisible"], denied_res)

        # HTTP insecure context: real non-localhost HTTP origin via Chrome --host-resolver-rules
        cdp.close()
        http_cdp = Cdp145(chrome_bin, 1280, 860,
                          extra_args=["--host-resolver-rules=MAP insecure.example.test 127.0.0.1"])
        self.addCleanup(http_cdp.close)
        http_cdp.go("http://insecure.example.test:%d/portal/reports/linux/latest.html" % px_port)
        http_res = http_cdp.js("""(async () => {
          const isSec = window.isSecureContext;
          const s1 = document.getElementById('s1');
          s1.querySelector('.share-teams').click();
          for (let i = 0; i < 40; i++) {
            const st = s1.querySelector('.scopy-bar .st').textContent;
            if (st && !st.includes('Writing') && !st.includes('Copying')) break;
            await new Promise(r => setTimeout(r, 30));
          }
          const fb = s1.querySelector('.copy-fb');
          return {
            isSec,
            st: s1.querySelector('.scopy-bar .st').textContent,
            hasFb: !!fb,
            hasSave: !!(fb && [...fb.querySelectorAll('button')].some(b => b.textContent === 'Save picture')),
            hasSelect: !!(fb && [...fb.querySelectorAll('button')].some(b => b.textContent === 'Select text'))
          };
        })()""")
        self.assertFalse(http_res["isSec"], http_res)
        self.assertIn("HTTPS", http_res["st"], http_res)
        self.assertTrue(http_res["hasFb"] and http_res["hasSave"] and http_res["hasSelect"], http_res)


if __name__ == "__main__":
    unittest.main()
