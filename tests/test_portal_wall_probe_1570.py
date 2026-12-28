"""1.157.0 field fix: SA-PORTAL-48's in-app probe and the retired wall.

Since 1.150.0 /wall answers 302 to <portal_path>ops. The probe ran inside site-portal-app on the app's own port and
followed that redirect to /portal/ops - a path only the proxy maps (it strips the prefix), so the app answered its
"Not here" page (404, or a time-out where that page is slow) and every deploy with portal_wall: true ended red.
The probe now does not follow /wall's redirect: a 302 to .../ops is the route working.
"""
import http.server
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def _load(name, *parts):
    spec = importlib.util.spec_from_file_location(name, os.path.join(REPO, *parts))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ng = _load("site_portal_nginx_1570", "roles", "site_portal_stack", "library", "site_portal_nginx.py")


class WallProbe(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def _server(self, wall_location, slow_seconds=0.0, wall_code=302):
        seen = []

        class _H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.path)
                if self.path in ("/static/portal.css", "/reports/"):
                    code, hdrs = 200, []
                elif self.path == "/wall":
                    code, hdrs = wall_code, ([("Location", wall_location)] if wall_location else [])
                else:                                       # the app's own "Not here" page: unknown on the bare port
                    time.sleep(slow_seconds)
                    code, hdrs = 404, []
                self.send_response(code)
                for k, v in hdrs:
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(b"x")

            def log_message(self, *args):
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv.server_address[1], seen

    def _probe(self, port):
        settings = os.path.join(self.tmp, "settings.json")
        with open(settings, "w", encoding="utf-8") as fh:
            json.dump({"PORTAL_LISTEN": "127.0.0.1:%d" % port, "PORTAL_PATH": "/portal/"}, fh)
        env = dict(os.environ, PORTAL_SETTINGS=settings)
        env.pop("PORTAL_LISTEN", None)
        env.pop("PORTAL_PATH", None)
        orig = ng._run

        def fake_run(cmd, timeout=15):
            p = subprocess.run(cmd[3:], env=env, capture_output=True, text=True, timeout=timeout)
            return p.returncode, p.stdout, p.stderr

        ng._run = fake_run
        try:
            t0 = time.time()
            res = ng._do_probe_after({"public_url": "", "ca_file": "", "timeout": 5, "way_used": "A", "portal_path": "/portal/",
                                      "check_wall": True, "check_stigman": False, "baseline_url": "", "baseline_status": 0,
                                      "app_container": "site-portal-app"})
            took = time.time() - t0
        finally:
            ng._run = orig
        return next(c for c in res["checks"] if c["code"] == "SA-PORTAL-48"), took

    def test_redirect_to_ops_passes_without_following_it(self):
        # the field: the followed request hangs (a slow "Not here" page) - the probe must not make it
        port, seen = self._server("/portal/ops", slow_seconds=8)
        c48, took = self._probe(port)
        self.assertEqual(c48["status"], "pass", c48)
        self.assertEqual(c48["observed"], "/static/portal.css=200,/reports/=200,/wall=302")
        self.assertNotIn("/portal/ops", seen)
        self.assertLess(took, 5)

    def test_redirect_with_query_and_fragment_free_location(self):
        port, _ = self._server("/portal/ops?freeze=1")
        c48, _ = self._probe(port)
        self.assertEqual(c48["status"], "pass", c48)

    def test_redirect_elsewhere_fails(self):
        port, seen = self._server("/portal/login")
        c48, _ = self._probe(port)
        self.assertEqual(c48["status"], "fail", c48)
        self.assertIn("/wall=redirect:/portal/login", c48["observed"])
        self.assertNotIn("/portal/login", seen)

    def test_wall_200_still_passes(self):
        port, _ = self._server(None, wall_code=200)
        c48, _ = self._probe(port)
        self.assertEqual(c48["status"], "pass", c48)

    def test_wall_404_fails(self):
        port, _ = self._server(None, wall_code=404)
        c48, _ = self._probe(port)
        self.assertEqual(c48["status"], "fail", c48)

    def test_the_app_redirects_wall_to_ops(self):
        src = open(os.path.join(REPO, "roles", "site_portal_stack", "files", "site_portal.py"), encoding="utf-8").read()
        head, rest = src.split('if path == "/wall":', 1)
        entry = head.rsplit("if (cfg.readers_restricted or (path == \"/wall\" and cfg.has_blocks(\"ops\"))", 1)[1]
        self.assertIn("cn = self._who(api)", entry)                          # after the readers list (who may enter at all), ...
        wall, rest = rest.split('if path == "/healthz":', 1)                 # ... before any page right: a locked page must not
        self.assertNotIn("page_allowed", entry + wall)                       # fail the check's own test person
        self.assertNotIn('data-title="Ops wall"', rest)
        self.assertIn('return _ops_redirect("")', wall)                      # 1.189.1: no Ops wall page
        self.assertIn('if path in ("/ancc", "/ancc-ops", "/vi-netapp"):\n                return _ops_redirect("")', src)
        self.assertIn('[("Location", cfg.path + "ops" + qs_out + frag)]', src)


if __name__ == "__main__":
    unittest.main()
