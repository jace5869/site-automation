#!/usr/bin/env python3
"""1.200.0: the portal decorates published reports without changing the website files."""
import hashlib
import io
import re
import tempfile
import threading
import types
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from test_portal_145 import _find_chrome, rw, sp, t144
from render_field_148 import CdpClient
import test_report_web as web_tests

STATIC = Path(sp.__file__).parent / "static"
ADMIN = t144.CN
READER = "READER.TEST.Q.1234567891"
LIMITED = "LIMITED.TEST.Q.1234567892"
BAR = '<div class="rb-appbar">'


def publish(root):
    env = web_tests.Back1872().env()
    doc = dict(title="Linux health", subtitle="", status="ok", summary=[],
               sections=[dict(title="Servers", columns=["Host", "Status"],
                              rows=[["app%03d" % n, "OK"] for n in range(90)])])
    pages = {}
    for template in web_tests.Back1872.LOOKS:
        look = template.split(".")[0].partition("_")[2] or "standard"
        rel = look + ".html"
        raw = env.get_template(template).render(_report=doc, _email_footer="AAP job 7", _page_runs=[],
                                                _page_logo_cid="", _page_logo_size=[0, 0],
                                                report_email_header_text="SITEA", awx_job_id=7, awx_job_template_name="Linux")
        js = rw.page_script(raw)
        web = rw.back_link(rw.web_page(raw, [], look), rel, "index.html", portal="/portal/")
        # Keep the publisher's external script, dropping the standalone inline fallbacks blocked by REPORT_CSP.
        if js:
            web = re.sub(r"<script>.*?</script>", "", rw.INLINE_RE.sub("", web), flags=re.S)
        pages[rel] = rw.deferred_page(web, rel, js, rw.page_script_name(raw))
        if js:
            (root / rw.report_script_file(js)).write_text(js)
        if look in rw.WEB_LOOKS:
            rows = [dict(key="linux%d" % n, name="Linux %d" % n, status="ok", title="Checked",
                         when="2026-12-29 06:00 UTC", latest=rel, page=rel) for n in range(40)]
            index = "index.html" if look == "atlas" else look + "-index.html"
            pages[index] = rw.index_html(rows, index, "SITEA reports", None, rows[0]["when"], theme=look, js=js, portal="/portal/")
    pages["old-index.html"] = rw.index_html([], "old-index.html", "SITEA reports", None, "", portal="/portal/")
    for rel, page in pages.items():
        (root / rel).write_text(page)
    return pages


class Reports(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.pages = publish(cls.root)
        (cls.root / "index.json").write_text('{"reports":[{"name":"Linux","latest":"atlas.html"}]}')
        (cls.root / "actions.json").write_text('{"actions":{}}')
        cls.cfg = sp.Config(dict(PORTAL_DATA=tmp.name, PORTAL_REPORTS=tmp.name, PORTAL_PATH="/portal/",
                                 PORTAL_ACTIONS=str(cls.root / "actions.json"), PORTAL_ADMINS=[ADMIN],
                                 PORTAL_READERS=[ADMIN, READER], PORTAL_PAGE_ACCESS_ENFORCE=True,
                                 PORTAL_MY_ACCESS="1", PORTAL_OPERATIONS="1", PORTAL_WALL="0", PORTAL_TITLE="Site portal"))
        cls.handler = sp.make_handler(cls.cfg, sp.Portal(cls.cfg, start_ad=False), str(STATIC))

    def get(self, rel, cn=ADMIN, tag=""):
        req = object.__new__(self.handler)
        req.path, req.command = rel if rel.startswith("/") else "/reports/" + rel, "GET"
        req.headers = {sp.VERIFY_HEADER: "SUCCESS", sp.DN_HEADER: "CN=" + cn, "If-None-Match": tag}
        req.client_address = ("192.0.2.1", 1234)
        req.request_version, req.requestline = "HTTP/1.0", "GET " + req.path
        req.wfile = io.BytesIO()
        req.do_GET()
        head, body = req.wfile.getvalue().split(b"\r\n\r\n", 1)
        lines = head.decode().splitlines()
        return int(lines[0].split()[1]), dict(line.split(": ", 1) for line in lines[1:]), body.decode()

    def test_every_published_look(self):
        for rel, original in self.pages.items():
            for cn in (ADMIN, READER):
                with self.subTest(page=rel, user=cn):
                    code, headers, page = self.get("" if rel == "index.html" else rel, cn)
                    self.assertEqual(code, 200)
                    self.assertEqual(headers["Content-Security-Policy"], sp.REPORT_CSP)
                    self.assertEqual(page.count(BAR), 1)
                    self.assertTrue(re.search(r"<body\b[^>]*>" + BAR, page, re.I))
                    bar = page.split(BAR)[1].split('<link rel="stylesheet"')[0]
                    self.assertIn('href="/portal/reports/" aria-current="page">Reports</a>', bar)
                    self.assertEqual(bar.count('aria-current="page"'), 1)
                    self.assertIn('class="rb-home" href="/portal/"', bar)
                    for link in ("Jobs", "Approvals", "Actions", "Docs", "My access"):
                        self.assertIn(">" + link + "</a>", bar)
                    for link in ("Operations", "Admin"):
                        self.assertEqual(">" + link + "</a>" in bar, cn == ADMIN)
                    for item in ("tofix-trigger", "b-find", "ask-global-trigger", 'class="nav"', 'class="appbar"', 'id="theme"'):
                        self.assertNotIn(item, bar)
                    self.assertNotIn("static/portal.css", page)
                    self.assertEqual(page.count("static/report-bar.css"), 1)
                    self.assertEqual(page.count("static/report-bar.js"), 1)
                    self.assertEqual(page.count("static/portal.js"), int(rel == "index.html"))
                    if rel.split(".")[0] in rw.WEB_LOOKS or rel == "index.html":
                        self.assertRegex(page, r'<script src="site-report\.[a-f0-9]{64}\.js"></script>')
                        self.assertNotIn('<script id="site-report-js">', page)
                        self.assertNotIn("<script>", page)
                    self.assertTrue(page.endswith(re.split(r"<body\b[^>]*>", original, maxsplit=1, flags=re.I)[1]))
                    self.assertEqual(page.count('id="ask-act"'), int(rel != "index.html"))

    def test_assets_and_legacy_links(self):
        deploy = (STATIC.parents[1] / "tasks" / "main.yml").read_text()
        for name in ("report-bar.css", "report-bar.js"):
            code, _, data = self.get("/static/" + name, READER)
            self.assertEqual(code, 200)
            self.assertEqual(data, (STATIC / name).read_text())
            self.assertIn("dest: static/" + name, deploy)
        css = (STATIC / "report-bar.css").read_text()
        self.assertIn(".rb-appbar ~ * :is(.sr-portal,.plink){display:none!important}", css)
        self.assertIn("@media print{.rb-appbar{display:none!important}", css)
        self.assertNotIn("position:sticky", css)

    def test_standalone(self):
        for name, original in self.pages.items():
            self.assertNotIn("rb-appbar", original)
            self.assertNotIn("static/report-bar", original)
            self.get(name)
            self.assertEqual((self.root / name).read_text(), original)

    def test_cache_and_lost_access(self):
        with patch.object(self.cfg, "act_enabled", False):
            self.check_cache("brief.html")
            self.check_cache("")

    def check_cache(self, rel):
        _, headers, _ = self.get(rel)
        tag = headers["ETag"]
        self.assertEqual(self.get(rel, ADMIN, tag)[::2], (304, ""))
        code, other, page = self.get(rel, READER, tag)
        self.assertEqual(code, 200)
        self.assertNotEqual(other["ETag"], tag)
        self.assertNotIn(">Admin</a>", page)
        self.assertEqual(self.get(rel, READER, other["ETag"])[0], 304)
        self.assertEqual(self.get(rel, READER, "*")[0], 200)
        with patch.object(self.cfg, "admin_allowed", return_value=False):
            code, changed, page = self.get(rel, ADMIN, tag)
            self.assertEqual(code, 200)
            self.assertNotEqual(changed["ETag"], tag)
            self.assertNotIn(">Admin</a>", page)

    def test_fragments_and_downloads(self):
        (self.root / "run-files/sub").mkdir(parents=True, exist_ok=True)
        for rel, data in (("snippet.htm", "<p>no body</p>"), ("export.csv", "<body>CSV"),
                          ("run-files/sub/saved.html", "<html><head></head><body>Nested</body></html>"),
                          ("run-files/saved.html", "<html><head></head><body>Saved</body></html>")):
            (self.root / rel).write_text(data)
            code, headers, body = self.get(rel)
            self.assertEqual((code, body), (200, data))
            if "-files/" in rel:
                self.assertIn("attachment", headers["Content-Disposition"])

    def test_reports_root_is_not_an_attachment_folder(self):
        root = self.root / "x-files"
        root.mkdir()
        (root / "index.html").write_text(self.pages["index.html"])
        with patch.object(self.cfg, "reports", str(root)):
            code, headers, page = self.get("")
            self.assertEqual(code, 200)
            self.assertNotIn("Content-Disposition", headers)
            self.assertIn(BAR, page)

    def test_body_boundaries(self):
        for tag in ("title", "textarea", "template", "noscript", "xmp", "iframe", "noembed", "noframes", "script"):
            with self.subTest(tag=tag):
                start = '<html><head><%s><body></%s></head><body>' % (tag, tag)
                self.assertEqual(sp._ReportBody().insert(start + "ok", BAR), start + BAR + "ok")
        start = ('<HTML><HEAD><!-- <body> --><TEMPLATE><template><BODY></template><body></TEMPLATE>\n'
                 '</HEAD><BODY title="1 > 0">')
        self.assertEqual(sp._ReportBody().insert(start + "ok", BAR), start + BAR + "ok")
        # A close tag with no open tag of its name does not end the open one; one that closes an outer tag ends the inner too.
        for head in ("<template><title></title></title><body></template>", "<noscript></title><body></noscript>",
                     "<template><noscript></noscript></noscript><body>x</body></template>", "<noscript><template>x</noscript>"):
            with self.subTest(head=head):
                start = "<html><head>%s</head><body>" % head
                self.assertEqual(sp._ReportBody().insert(start + "ok", BAR), start + BAR + "ok")
        frames = "<html><head></head>\n<frameset><frame></frameset></html>"
        self.assertEqual(sp._ReportBody().insert(frames, BAR), frames)

    def test_old_html_and_fallback(self):
        for start in ('<BODY title="1 > 0">', ''):
            rel = "legacy.htm"
            data = '<html><head><!-- <body> --><script src="old.js"></script></head>' + start + '<h1>Test</h1></html>'
            (self.root / rel).write_text(data)
            code, headers, page = self.get(rel)
            self.assertEqual(code, 200)
            self.assertTrue('</head>' + start + BAR in page)
            with patch.object(sp, "portal_bar", side_effect=ValueError):
                code, _, fallback = self.get(rel, tag=headers["ETag"])
                self.assertEqual(code, 200)
                self.assertNotIn(BAR, fallback)
                self.assertIn('data-portal-url="/portal/"', fallback)
                self.assertIn('<h1>Test</h1>', fallback)

    def test_only_one_template(self):
        self.assertTrue(self.cfg.readers_restricted)
        self.assertFalse(self.cfg.viewer_133(LIMITED))
        self.assertEqual(self.get("atlas.html", LIMITED)[0], 403)
        grant = dict(target_type="person", subject=LIMITED, roles=["view"], controller="https://aap.corp.example.mil",
                     templates=[dict(key="jt_7", name="Linux", view=True)])
        with patch.object(self.cfg, "aap_url", grant["controller"]), \
                patch.object(self.cfg.grant_store, "active_template_grants", return_value=[grant]), \
                patch.object(sp, "template_catalog", return_value={"jt_7": {"name": "Linux"}}):
            self.assertEqual(self.cfg.template_grant_keys(LIMITED, "view"), {"jt_7": "Linux"})
            self.assertFalse(self.cfg.viewer_133(LIMITED))
            self.assertEqual(self.get("", LIMITED)[0], 403)
            self.assertEqual(self.get("brief.html", LIMITED)[0], 403)
            code, _, page = self.get("atlas.html", LIMITED)
            self.assertEqual(code, 200)
            nav = re.search('<nav class="rb-nav".*?</nav>', page)[0]
            self.assertIn('<a aria-current="page">Reports</a>', nav)
            self.assertNotIn('href="/portal/reports/"', nav)
            self.assertNotIn('href="/portal/approvals"', nav)
            self.assertIn('href="/portal/jobs"', nav)

    def test_denial(self):
        with patch.object(sp.portal_access, "report_pages", return_value={"ops"}):
            code, _, page = self.get("atlas.html", READER)
            self.assertEqual(code, 403)
            self.assertEqual(page, sp.denied_page(self.cfg, READER, "ops", "/reports/atlas.html"))

    def test_shell_nav_1199(self):
        cfg = types.SimpleNamespace(banner={"on": False}, path="/portal/", ad=True, site_map=True, operations=True,
                                    logo=False, title="Site portal", look="atlas", motion="auto", page_allowed=lambda *_: True,
                                    admin_allowed=lambda _: True, my_access=True, season="none", season_style="16bit",
                                    season_parts={}, tz=None)
        # Exact nav bytes from v1.199.0, independent of static file versions.
        for key, digest in {"home": "1dd8f0edad2b417368fdd63c891975950ad39d5c18fa2adf4f20ef12a77b7208",
                            "jobs": "19e666592c1688712a2164dfe2f04ffea962a7ecf28b9e2c436e92e1e89074fa",
                            "ad": "404ea36e2e9ff2ebe1ca8a624c7404982592df803c9cca2267379150a4638ce2",
                            "message": "715ee32ba409e7182778110c0bc5e5e575b43be3ed972af14eda5337d83940ec"}.items():
            page = sp.shell(cfg, "Test", "Contents", ADMIN, page=key)
            nav = re.search('<nav class="nav".*?</nav>', page)[0]
            self.assertEqual(hashlib.sha256(nav.encode()).hexdigest(), digest, key)

    @unittest.skipUnless(_find_chrome(), "no headless Chrome")
    def test_browser(self):
        class Portal(self.handler):
            def do_GET(handler):
                # As at the reverse proxy, strip the portal prefix and supply a verified identity.
                if handler.path.startswith("/portal/"):
                    handler.path = handler.path[len("/portal"):]
                handler.headers[sp.VERIFY_HEADER] = "SUCCESS"
                handler.headers[sp.DN_HEADER] = t144.DN
                super().do_GET()

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Portal)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = "http://127.0.0.1:%s/portal/" % srv.server_port
        c = CdpClient(_find_chrome(), 1280, 720)
        self.addCleanup(c.close)
        c.call("Page.addScriptToEvaluateOnNewDocument", source="""
          window.violations = [];
          document.addEventListener('securitypolicyviolation', e => violations.push(e.violatedDirective));
        """)
        for width in (1280, 800):
            c.call("Emulation.setDeviceMetricsOverride", width=width, height=720, deviceScaleFactor=1, mobile=False)
            for theme in ("light", "dark"):
                for rel, skin in (("atlas.html", "atlas"), ("brief.html", "metro"), ("ops.html", "strata"), ("", "contour-lite")):
                    with self.subTest(width=width, theme=theme, page=rel):
                        c.console_errors.clear()
                        c.call("Emulation.setEmulatedMedia", media="screen")
                        c.go(base + "reports/" + rel + "?look=" + skin)
                        self.assertTrue(c.wait_js("!!document.querySelector('.rb-appbar .b-user')"))
                        self.assertTrue(c.js("!!window.siteReport"))
                        other = "dark" if theme == "light" else "light"
                        for prefix, value in (("rb-", theme), ("", other), ("rb-", theme)):
                            if prefix:
                                c.js("document.querySelector('.rb-appbar .b-user').click()")
                                self.assertTrue(c.wait_js("!document.querySelector('.b-usermenu').hidden"))
                            c.js("document.querySelector('#%stheme-%s').click()" % (prefix, value))
                            self.assertEqual(c.js("""[document.documentElement.dataset.theme,
                              document.querySelector('#theme input:checked').value,
                              document.querySelector('#rb-theme input:checked').value]"""), [value] * 3)
                        c.js("document.fonts.ready.then(() => true)")
                        self.assertEqual(c.js("document.documentElement.dataset.theme"), theme)
                        self.assertEqual(c.js("document.querySelector('.rb-appbar #look').value"), skin)
                        self.assertTrue(c.js("""(() => {
                          const root = document.documentElement, bar = document.body.firstElementChild;
                          const r = bar.getBoundingClientRect();
                          return bar.matches('.rb-appbar') && r.top === 0 && r.height > 0 &&
                            root.scrollWidth <= root.clientWidth &&
                            [...bar.querySelectorAll('a,button,.b-usermenu,.rb-nav')].every(e => {
                              const b = e.getBoundingClientRect();
                              return b.left >= 0 && b.right <= root.clientWidth && e.scrollWidth <= e.clientWidth + 1;
                            }) && [...document.querySelectorAll('.sr-portal,.plink,.sr-back + span[aria-hidden=true]')].every(e => !e.getClientRects().length);
                        })()"""))
                        c.js("document.querySelector('.nav-dd-btn').click()")
                        self.assertTrue(c.js("!!document.querySelector('.nav-dd-menu a').offsetWidth"))
                        c.js("document.querySelector('.nav-dd-btn').click()")
                        c.call("Emulation.setEmulatedMedia", media="print")
                        self.assertTrue(c.js("!document.querySelector('.rb-appbar').getClientRects().length"))
                        c.call("Emulation.setEmulatedMedia", media="screen")
                        c.js("""document.querySelectorAll('details.sec').forEach(e => e.open = true);
                                scrollTo({top:450,behavior:'instant'})""")
                        self.assertTrue(c.wait_js("document.querySelector('.rb-appbar').getBoundingClientRect().bottom < 0"))
                        self.assertTrue(c.js("""Math.abs(document.querySelector('.appbar,.top').getBoundingClientRect().top) < 1"""))
                        self.assertEqual(c.js("window.violations"), [])
                        self.assertEqual(c.console_errors, [])
                        c.js("""document.querySelector('.rb-nav a[href="/portal/jobs"]').click()""")
                        self.assertTrue(c.wait_js("location.pathname === '/portal/jobs' && document.body.dataset.page === 'jobs'"))


if __name__ == "__main__":
    unittest.main()
