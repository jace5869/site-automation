#!/usr/bin/env python3
"""Exercise the shipped Docs library with the real portal handler and headless Chrome."""
import json
from pathlib import Path
import tempfile
import threading
import unittest

from test_snapmirror_page import ROOT, STATIC, VIEWER_CN, rf, sp


def make_docs_portal(tmp):
    """Match the deployed app/{docs,guides,static} layout using repository assets."""
    app = Path(tmp) / "app"
    app.mkdir()
    for name in ("docs", "guides"):
        (app / name).symlink_to(Path(ROOT) / name, target_is_directory=True)
    (app / "static").symlink_to(STATIC, target_is_directory=True)
    actions = Path(tmp) / "actions.json"
    actions.write_text('{"actions":{}}', encoding="utf-8")
    cfg = sp.Config({"PORTAL_DATA": str(tmp), "PORTAL_REPORTS": str(tmp),
                     "PORTAL_ACTIONS": str(actions), "PORTAL_PATH": "/portal/",
                     "PORTAL_AAP_URL": "https://aap.corp.example.mil", "PORTAL_AAP_TOKEN": "sample",
                     "PORTAL_READERS": json.dumps([VIEWER_CN])})
    portal = sp.Portal(cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
    return cfg, portal, sp.make_handler(cfg, portal, str(app / "static"))


class DocsBrowserTests(unittest.TestCase):
    def check_table_widths(self, chrome):
        self.assertTrue(chrome.js("document.documentElement.scrollWidth <= innerWidth+1"))
        self.assertTrue(chrome.js("""(() => {
          const panel = document.querySelector('.docs-text').getBoundingClientRect();
          const tables = Array.from(document.querySelectorAll('.docs-text table'));
          return tables.length > 0 && tables.every(t => {
            const r=t.getBoundingClientRect();
            return r.left >= panel.left-1 && r.right <= panel.right+1 &&
              Array.from(t.querySelectorAll('td')).every(c=>c.scrollWidth <= c.clientWidth+1);
          });
        })()"""))

    def test_docs_reader(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg, _, handler = make_docs_portal(tmp.name)

        class BrowserHandler(handler):
            # Supply the mounted path and viewer certificate as the portal proxy does.
            def do_GET(self):
                if not self.path.startswith(cfg.path):
                    return self.send_error(404)
                self.path = "/" + self.path[len(cfg.path):]
                self.headers["X-SSL-Client-Verify"] = "SUCCESS"
                self.headers["X-SSL-Client-S-DN"] = "CN=" + VIEWER_CN
                self.headers["X-Forwarded-Proto"] = "https"
                super().do_GET()

        server = sp.PortalServer(("127.0.0.1", 0), BrowserHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        host = "http://127.0.0.1:%d" % server.server_port
        chrome = rf.CdpClient(browser, width=1280, height=800)
        self.addCleanup(chrome.close)
        chrome.call("Runtime.enable")
        for width in (1280, 800):
            chrome.set_viewport(width, 800)
            for theme in ("light", "dark"):
                for skin in ("atlas", "metro", "strata"):
                    with self.subTest(width=width, theme=theme, skin=skin):
                        chrome.go(host + "/portal/docs/how-it-fits-together")
                        self.assertTrue(chrome.wait_js("!!document.querySelector('.doc-download')"))
                        chrome.js("document.querySelector('#look').value=%s;"
                                  "document.querySelector('#look').dispatchEvent(new Event('change', {bubbles:true}));"
                                  "document.querySelector('#theme-%s').click()" % (json.dumps(skin), theme))
                        self.assertTrue(chrome.wait_js(
                            "document.documentElement.dataset.skin=== %s && document.documentElement.dataset.theme=== %s" %
                            (json.dumps(skin), json.dumps(theme))))
                        chrome.js("document.fonts.ready.then(() => new Promise(resolve => "
                                  "requestAnimationFrame(() => requestAnimationFrame(resolve))))")
                        from test_portal_145 import open_share
                        title = chrome.js("document.querySelector('.docs-reader h2').textContent")
                        plain = open_share(self, chrome, ".docs-reader header .share-teams", title)
                        self.assertEqual(plain.splitlines(), [title, chrome.js("location.href")])
                        # 1.162.4 gate: a token in the address never reaches the card (only at/show/q and the fragment stay)
                        if width == 1280 and theme == "light" and skin == "atlas":
                            chrome.go(host + "/portal/docs/how-it-fits-together?access_token=SECRETVALUE123&q=pods#sec")
                            self.assertTrue(chrome.wait_js("!!document.querySelector('.docs-reader header .share-teams')"))
                            plain = open_share(self, chrome, ".docs-reader header .share-teams", title)
                            self.assertNotIn("SECRETVALUE123", plain)
                            self.assertNotIn("access_token", plain)
                            self.assertIn("/portal/docs/how-it-fits-together?q=pods#sec", plain)
                            for given, want in (("/x?code=abc&show=all#auth01", "/x?show=all#auth01"),
                                                ("/x?via=step3&site=SITEA&system=c1&api_key=k", "/x?via=step3&site=SITEA&system=c1"),
                                                ("/x?q=eyJhbGciOi.eyJzdWIi.sig#access_token=zz", "/x"),
                                                ("/x?state=unhealthy#host=auth01", "/x?state=unhealthy#host=auth01"),
                                                ("/x?session_id=SAMPLE#auth=SAMPLE", "/x"),
                                                ("/x?q=vmware-virtual-infrastructure-health-report&other=1",
                                                 "/x?q=vmware-virtual-infrastructure-health-report")):
                                self.assertEqual(chrome.js("window.SAPortalCopy.shareUrl(%s)" % json.dumps(given)), host + want)
                            chrome.go(host + "/portal/docs/how-it-fits-together")
                            self.assertTrue(chrome.wait_js("!!document.querySelector('.doc-download')"))
                        self.check_table_widths(chrome)
                        if width == 800:
                            self.assertTrue(chrome.js("""(() => {
                              const rect = s => document.querySelector(s).getBoundingClientRect();
                              return rect('.docs-menu').bottom <= rect('.docs-toc').top+1 &&
                                rect('.docs-toc').bottom <= rect('.docs-reader').top+1;
                            })()"""))
                        self.assertTrue(chrome.js("""(() => {
                          const group = document.querySelector('.docs-menu details:not([open])');
                          group.querySelector('summary').click();
                          return group.open && group.querySelector('a').offsetHeight > 0;
                        })()"""))
                        self.assertEqual(chrome.js("fetch(document.querySelector('.doc-download').href)"
                                                   ".then(response => response.status)"), 200)
                        chrome.js("""document.querySelectorAll('.docs-toc a')[2].click()""")
                        self.assertTrue(chrome.wait_js("""(() => {
                          const element = document.getElementById(decodeURIComponent(location.hash.slice(1)));
                          if (!element) return false;
                          const top = element.getBoundingClientRect().top;
                          return scrollY>0 && top>=0 && top<innerHeight;
                        })()"""))
                        term = "Reading YAML in two minutes"
                        chrome.js("var q=document.querySelector('#docs-query');q.value=%s;"
                                  "q.dispatchEvent(new Event('input'))" % json.dumps(term))
                        self.assertTrue(chrome.wait_js(
                            "document.querySelector('#docs-results a small')?.textContent === %s" % json.dumps(term)))
                        target = chrome.js("document.querySelector('#docs-results a').href")
                        chrome.js("document.querySelector('#docs-query').focus()")
                        chrome.call("Input.dispatchKeyEvent", type="keyDown", key="Enter", code="Enter",
                                    windowsVirtualKeyCode=13, text="\r")
                        chrome.call("Input.dispatchKeyEvent", type="keyUp", key="Enter", code="Enter",
                                    windowsVirtualKeyCode=13)
                        self.assertTrue(chrome.wait_js("location.href === %s" % json.dumps(target)))
                    # A 71-character RPM format and the full settings reference stress
                    # the intrinsic column widths in each skin and viewport.
                    for slug in ("linux-sw-inventory", "variables-reference"):
                        with self.subTest(width=width, theme=theme, skin=skin, doc=slug):
                            chrome.go(host + "/portal/docs/" + slug)
                            self.assertTrue(chrome.wait_js("!!document.querySelector('.docs-text table')"))
                            chrome.js("document.fonts.ready.then(() => new Promise(resolve => "
                                      "requestAnimationFrame(() => requestAnimationFrame(resolve))))")
                            self.check_table_widths(chrome)


if __name__ == "__main__":
    unittest.main()
