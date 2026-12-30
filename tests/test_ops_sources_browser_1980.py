#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""1.198.0 Piece 1: Headless Chrome E2E test for the VI & NetApp Sources panel.

Covers 1280 and 800 px, light and dark themes, every state (normal, empty, stopped,
AAP down, PORTAL_SOURCES=0, reader), Add/Test/first-read/toast/Remove flows, zero
side scroll on page and sheet, zero console/JS errors, labelled buttons, and lock cue.
"""
import copy
import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = os.path.join(REPO, "roles", "site_portal_stack", "files")
if FILES not in sys.path:
    sys.path.insert(0, FILES)
if os.path.join(REPO, "tests") not in sys.path:
    sys.path.insert(0, os.path.join(REPO, "tests"))

import ops_model  # noqa: E402
import ops_sources  # noqa: E402
import render_field_148 as rf  # noqa: E402
import site_portal as sp  # noqa: E402
import ops_rightsize  # noqa: E402
import ops_vm_history  # noqa: E402

ADMIN = "CN=ALEX.RIVERA.1000000001"
VIEWER = "CN=SAM.OKAFOR.1000000002"
BROWSER = rf.find_browser()


def _make_empty_ops_doc():
    return ops_model.build_ops_model(None, now=time.time(), me={
        "links": [],
        "user": ADMIN,
        "can_run": False,
        "can_pin": False,
        "can_sources": True,
        "sources_enabled": True,
        "access_contact": "Team Ops",
        "actions_enabled": False,
        "is_admin": True,
        "can_feedback": True,
        "templates": {},
    })


def _make_sources_doc(mode="normal"):
    winter = int(datetime.datetime(2025, 12, 28, 19, 44, tzinfo=datetime.timezone.utc).timestamp())
    base_sources = [
        {
            "id": "vcenter:vc01.sitea.corp.example.mil",
            "kind": "vcenter",
            "name": "vc01.sitea.corp.example.mil",
            "origin": "settings",
            "lock": "From settings (group_vars/all.yml or deploy credential). Change there and run Site portal - deploy.",
            "state": "stopped" if mode == "stopped" else "read",
            "why": "Logins stopped at 15:53" if mode == "stopped" else "",
            "last": "15:52 CET",
            "version": "",
            "by": "",
            "at": None,
            "at_text": "",
            "live_only": False,
            "cred_id": 0,
            "cred_name": "",
            "user": "",
        },
        {
            "id": "ontap:na01.sitea.corp.example.mil",
            "kind": "ontap",
            "name": "na01.sitea.corp.example.mil",
            "origin": "portal",
            "lock": "",
            "state": "login" if mode == "stopped" else "read",
            "why": "Login refused" if mode == "stopped" else "",
            "last": "15:51 CET",
            "version": "9.14.1",
            "by": "Alex Rivera",
            "at": winter,
            "at_text": "2025-12-28 20:44 CET",
            "live_only": True,
            "cred_id": 52,
            "cred_name": "SITEA NetApp read",
            "user": "svc-na-read",
        },
    ]
    doc = {
        "can_edit": mode not in ("reader", "disabled"),
        "enabled": mode != "disabled",
        "damaged": False,
        "damaged_why": "",
        "stopped": {"on": mode == "stopped", "why": "Logins stopped at 15:53: na01 login refused" if mode == "stopped" else ""},
        "aap": {"ok": mode != "aap", "code": "SA-SRC-08" if mode == "aap" else ""},
        "domains": ["sitea.corp.example.mil", "corp.example.mil"],
        "zone": "Europe/Berlin",
        "contact": "Team Ops",
        "sources": [] if mode == "empty" else base_sources,
        "logins": {
            "at": winter,
            "at_text": "20:44 CET",
            "items": [] if mode == "empty" else [
                {"id": 41, "name": "SITEA vCenter read", "kind": "vcenter", "user": "svc-vc-read"},
                {"id": 52, "name": "SITEA NetApp read", "kind": "ontap", "user": "svc-na-read"},
            ],
        },
    }
    if mode == "reader":
        doc.pop("logins", None)
        for s in doc["sources"]:
            for k in ("cred_id", "cred_name", "user"):
                s.pop(k, None)
    return doc


@unittest.skipUnless(BROWSER, "no google-chrome or chromium")
class SourcesBrowserTests(unittest.TestCase):
    def _start_server(self, tmp, state):
        act_path = os.path.join(tmp, "actions.json")
        with open(act_path, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
        env = {
            "PORTAL_DATA": tmp, "PORTAL_REPORTS": tmp, "PORTAL_ACTIONS": act_path,
            "PORTAL_AAP_URL": "http://127.0.0.1:9", "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_PATH": "/portal/", "PORTAL_WALL": "1", "PORTAL_OPERATIONS": "1",
            "PORTAL_NETAPP": "1", "PORTAL_AD": "1", "PORTAL_SITE_MAP": "1",
            "PORTAL_WALL_TEST": "1", "PORTAL_TIME_ZONE": "Europe/Berlin",
            "PORTAL_ACCESS_CONTACT": "Team Ops",
            "PORTAL_ADMINS": json.dumps([ADMIN]),
            "PORTAL_READERS": json.dumps([ADMIN, VIEWER]),
            "PORTAL_ACT_ENABLED": "0",
        }
        cfg = sp.Config(env)
        portal = sp.Portal(cfg, log=sp.Log(os.path.join(tmp, "log.jsonl")), cache_catalog=False, start_ad=False)
        statics = {fn: "1" for fn in os.listdir(os.path.join(FILES, "static")) if os.path.isfile(os.path.join(FILES, "static", fn))}

        class Front(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, data, ctype="application/json"):
                raw = data.encode("utf-8") if isinstance(data, str) else json.dumps(data).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                path = self.path.split("?", 1)[0]
                if path in ("/portal/ops", "/portal/"):
                    html = sp.vi_netapp_page(cfg, VIEWER if state["mode"] == "reader" else ADMIN, statics, token="tok")
                    return self._send(200, html, "text/html; charset=utf-8")
                if path == "/portal/static/banner.css":
                    return self._send(200, "", "text/css")
                if path.startswith("/portal/static/"):
                    fn = path[len("/portal/static/"):]
                    fp = os.path.join(FILES, "static", fn)
                    if os.path.isfile(fp):
                        ct = "text/css" if fn.endswith(".css") else "application/javascript" if fn.endswith(".js") else "application/octet-stream"
                        with open(fp, "rb") as fh:
                            raw = fh.read()
                        self.send_response(200)
                        self.send_header("Content-Type", ct)
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                        return
                    return self._send(404, {"error": "not found"})
                if path == "/portal/api/ops":
                    return self._send(200, state["ops_doc"])
                if path == "/portal/api/ops/sources":
                    return self._send(200, state["sources_doc"])
                if path == "/portal/api/ops/sources/run":
                    q = self.path.split("run=", 1)[-1].split("&", 1)[0]
                    run = state["runs"].get(q)
                    if not run:
                        return self._send(404, {"error": "Run not found"})
                    run["polls"] += 1
                    if run["polls"] >= 2:
                        return self._send(200, {"state": "ok", "job": run["job"], "result": run["result"]})
                    return self._send(200, {"state": "running", "job": run["job"], "result": None})
                if path == "/portal/api/summary":
                    return self._send(200, {"approvals": 0, "running": 0})
                if path == "/portal/api/ops/groups":
                    return self._send(200, {"rules": [], "groups": [], "revision": 0, "shared": True, "default_mode": "cluster", "can_edit": False, "warnings": []})
                if path == "/portal/api/ops/pins":
                    return self._send(200, {"pins": [], "revision": 0, "can_pin": False, "error": ""})
                if path == "/portal/api/ops/rightsize":      # 1.205.1: the page reads the Right-sizing tab on load
                    return self._send(200, ops_rightsize.RightsizeReader().read())
                if path == "/portal/api/ops/vm-history":    # 1.207.0: the VMware tab reads the history line on load
                    return self._send(*ops_vm_history.list_history(None, "%s", None, cfg, ADMIN))
                return self._send(404, {"error": "not found"})

            def do_POST(self):
                path = self.path.split("?", 1)[0]
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
                if path == "/portal/api/ops/sources":
                    op = body.get("op")
                    rid = "r-%d" % (len(state["runs"]) + 1)
                    job = 4400 + len(state["runs"])
                    if op == "test" and str(body.get("name") or "").endswith(".other.example.net"):
                        return self._send(400, ops_sources.code_error("SA-SRC-13", domains="sitea.corp.example.mil, corp.example.mil"))
                    if op == "test":
                        res = {
                            "op": "test", "ok": True, "code": "", "text": "All checks passed",
                            "kind": body.get("kind"), "name": body.get("name"),
                            "cred_id": 41, "cred_name": "SITEA vCenter read", "user": "svc-vc-read",
                            "version": "8.0.3", "uuid": "u-vc02",
                            "checks": [
                                {"id": "dns", "ok": True, "code": "", "text": "Resolved"},
                                {"id": "port", "ok": True, "code": "", "text": "443 open"},
                                {"id": "cert", "ok": True, "code": "", "text": "Trusted"},
                                {"id": "login", "ok": True, "code": "", "text": "OK"},
                                {"id": "version", "ok": True, "code": "", "text": "8.0.3"},
                            ],
                        }
                    elif op == "add":
                        state["sources_doc"]["sources"].append({
                            "id": "vcenter:vc02.sitea.corp.example.mil",
                            "kind": "vcenter",
                            "name": "vc02.sitea.corp.example.mil",
                            "origin": "portal",
                            "lock": "",
                            "state": "first",
                            "why": "",
                            "last": "",
                            "version": "8.0.3",
                            "by": "Alex Rivera",
                            "at": time.time(),
                            "live_only": True,
                            "cred_id": 41,
                            "cred_name": "SITEA vCenter read",
                            "user": "svc-vc-read",
                        })
                        res = {"op": "add", "ok": True, "code": "", "text": "Added", "checks": []}
                    elif op == "remove":
                        state["sources_doc"]["sources"] = [s for s in state["sources_doc"]["sources"] if s["id"] != body.get("id")]
                        res = {"op": "remove", "ok": True, "code": "", "text": "Removed", "checks": []}
                    else:
                        res = {"op": op, "ok": True, "code": "", "text": "OK", "checks": []}
                    state["runs"][rid] = {"polls": 0, "job": job, "result": res}
                    return self._send(200, {"run": rid, "job": job})
                return self._send(404, {"error": "not found"})

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Front)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def _assert_fit_and_clean(self, cdp, label, width):
        res = cdp.js("""(() => {
          const de = document.documentElement;
          const sheet = document.querySelector('.sa-sheet');
          const sbody = sheet && !sheet.hidden ? sheet.querySelector('.sa-body') : null;
          const unlabelled = [...document.querySelectorAll('button')].filter(b => {
            const st = getComputedStyle(b);
            if (b.hidden || st.display === 'none' || st.visibility === 'hidden' || b.offsetParent === null) return false;
            return !((b.textContent || '').trim() || (b.getAttribute('aria-label') || '').trim() || (b.getAttribute('title') || '').trim());
          }).length;
          return {
            pageOverflow: de.scrollWidth > window.innerWidth + 1,
            pageSW: de.scrollWidth,
            vw: window.innerWidth,
            sheetOverflow: sheet && !sheet.hidden ? sheet.scrollWidth > sheet.clientWidth + 1 : false,
            bodyOverflow: sbody ? sbody.scrollWidth > sbody.clientWidth + 1 : false,
            unlabelled
          };
        })()""")
        self.assertFalse(res["pageOverflow"], "%s %dpx page overflow %s" % (label, width, res))
        self.assertFalse(res["sheetOverflow"], "%s %dpx sheet overflow %s" % (label, width, res))
        self.assertFalse(res["bodyOverflow"], "%s %dpx sheet body overflow %s" % (label, width, res))
        self.assertEqual(res["unlabelled"], 0, "%s %dpx unlabelled buttons" % (label, width))
        self.assertEqual(cdp.console_errors, [], "%s %dpx JS errors: %s" % (label, width, cdp.console_errors))

    def test_all_states_widths_themes_and_flows(self):
        tmp = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, tmp, True)
        state = {"mode": "normal", "ops_doc": _make_empty_ops_doc(), "sources_doc": _make_sources_doc("normal"), "runs": {}}
        port = self._start_server(tmp, state)
        cdp = rf.CdpClient(BROWSER, width=1280, height=900)
        self.addCleanup(cdp.close)
        cdp.call("Runtime.enable")
        cdp.call("Log.enable")
        base_url = "http://127.0.0.1:%d/portal/ops" % port

        for theme in ("light", "dark"):
            for width in (1280, 800):
                cdp.set_viewport(width, 900)
                for mode in ("normal", "empty", "stopped", "aap", "disabled", "reader"):
                    state["mode"] = mode
                    state["sources_doc"] = _make_sources_doc(mode)
                    cdp.console_errors.clear()
                    cdp.go(base_url)
                    cdp.js("document.documentElement.setAttribute('data-theme', %s)" % json.dumps(theme))
                    cdp.wait_js("!!document.querySelector('.sa-entry')", timeout=10)
                    if mode == "empty":
                        cdp.wait_js("!!document.querySelector('.sa-pagempty')", timeout=10)
                        self.assertIn("No feeds yet", cdp.js("document.querySelector('.gl-read').textContent"))
                    if mode == "stopped":
                        cdp.wait_js("!!document.querySelector('.sa-page-stopped')", timeout=10)
                    cdp.js("document.querySelector('.sa-entry').click()")
                    cdp.wait_js("!!document.querySelector('.sa-sheet') && !document.querySelector('.sa-sheet').hidden", timeout=10)
                    text = cdp.js("document.querySelector('.sa-sheet').innerText")
                    if mode == "normal":
                        self.assertIn("Not in e-mail reports", text)
                        self.assertIn("Settings", text)
                        self.assertTrue(cdp.js("!!document.querySelector('.sa-locked .sa-lock')"))
                    elif mode == "empty":
                        self.assertIn("No source yet", text)
                    elif mode == "stopped":
                        self.assertIn("SA-SRC-07", text)
                    elif mode == "aap":
                        self.assertIn("SA-SRC-08", text)
                    elif mode == "disabled":
                        self.assertIn("Adding from the portal is off on this server", text)
                    elif mode == "reader":
                        self.assertIn("Team Ops", text)
                        self.assertNotIn("svc-na-read", text)
                        self.assertNotIn("SITEA NetApp read", text)
                    self._assert_fit_and_clean(cdp, "%s-%s" % (mode, theme), width)

        # Interactive flow: Add form (C's What happens lines, New login notice, Read again when empty) + Test + Add + Remove dialog
        state["mode"] = "empty"
        state["sources_doc"] = _make_sources_doc("empty")
        cdp.set_viewport(1280, 900)
        cdp.console_errors.clear()
        cdp.go(base_url)
        cdp.wait_js("!!document.querySelector('.sa-pagempty button')", timeout=10)
        cdp.js("document.querySelector('.sa-pagempty button').click()")
        cdp.wait_js("!!document.querySelector('.sa-what')", timeout=10)
        add_txt = cdp.js("document.querySelector('.sa-sheet').innerText")
        self.assertIn("what happens", add_txt.lower())
        self.assertIn("Approval", add_txt)
        self.assertIn("Read again", add_txt)  # Offered even when login list is empty (7.9)
        # Click NetApp -> verify NetApp reach note
        cdp.js("document.querySelectorAll('.sa-seg button')[1].click()")
        self.assertIn("NetApp tables", cdp.js("document.querySelector('.sa-sheet').innerText"))
        # Switch back to vCenter, pick New login -> verify required text BEFORE Test (7.5)
        cdp.js("document.querySelectorAll('.sa-seg button')[0].click()")
        cdp.js("document.querySelector('input[type=\"radio\"][value=\"0\"]').click()")
        self.assertIn("The new login is stored in AAP and stays there.", cdp.js("document.querySelector('.sa-sheet').innerText"))
        pw_auto = cdp.js("document.querySelector('input[type=\"password\"]').getAttribute('autocomplete')")
        self.assertEqual(pw_auto, "new-password")
        # Type host name + creds + click Test -> Job N in AAP -> checks passed -> Add enabled
        cdp.js("""(() => {
          const nameIn = document.querySelector('input[aria-label="Host name"]');
          nameIn.value = 'vc02.sitea.corp.example.mil'; nameIn.dispatchEvent(new Event('input'));
          const uIn = document.querySelector('input[aria-label="Username"]');
          uIn.value = 'svc-new'; uIn.dispatchEvent(new Event('input'));
          const pIn = document.querySelector('input[aria-label="Password"]');
          pIn.value = 'TEST-PW-123'; pIn.dispatchEvent(new Event('input'));
        })()""")
        cdp.js("[...document.querySelectorAll('.sa-testbox button')].find(b => b.textContent.trim() === 'Test').click()")
        cdp.wait_js("document.querySelector('.sa-sheet').innerText.includes('8.0.3')", timeout=15)
        self.assertEqual(cdp.console_errors, [])
        # Click Add -> returns to list with First read running
        cdp.js("[...document.querySelectorAll('.sa-foot button')].find(b => b.textContent.trim().startsWith('Add ')).click()")
        cdp.wait_js("document.querySelector('.sa-sheet').innerText.includes('First read running')", timeout=15)
        # Open details -> Remove dialog shows exact copy
        cdp.js("document.querySelector('.sa-row-head').click()")
        cdp.wait_js("!!document.querySelector('.sa-det .danger')", timeout=10)
        cdp.js("document.querySelector('.sa-det .danger').click()")
        cdp.wait_js("!!document.querySelector('dialog.sa-dlg[open]')", timeout=10)
        dlg_txt = cdp.js("document.querySelector('dialog.sa-dlg').innerText")
        self.assertIn("Live reads stop. Pins show Not read. The AAP login stays in AAP.", dlg_txt)
        self.assertEqual(cdp.console_errors, [])

    def test_look_fixes_1_to_5(self):
        tmp = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, tmp, True)
        winter = int(datetime.datetime(2025, 12, 28, 19, 44, tzinfo=datetime.timezone.utc).timestamp())
        long_host = "vcenter-dr-recovery-very-long-cluster-name-01.sitea.corp.example.mil"
        job_cred = "Site portal source - vcenter vcenter-dr-recovery-cluster02.siteb.corp.example.mil - 4412"

        def make_doc():
            doc = _make_sources_doc("normal")
            doc["sources"] = [
                {
                    "id": "vcenter:" + long_host,
                    "kind": "vcenter",
                    "name": long_host,
                    "origin": "portal",
                    "lock": "",
                    "state": "read",
                    "why": "",
                    "last": "20:44 CET",
                    "version": "8.0.3",
                    "by": "Alex Rivera",
                    "at": winter,
                    "at_text": "2025-12-28 20:44 CET",
                    "live_only": True,
                    "cred_id": 44,
                    "cred_name": job_cred,
                    "user": "svc-vc-dr-read",
                },
                {
                    "id": "ontap:na01.sitea.corp.example.mil",
                    "kind": "ontap",
                    "name": "na01.sitea.corp.example.mil",
                    "origin": "portal",
                    "lock": "",
                    "state": "stale",
                    "why": "HTTP 503",
                    "last": "16:33 CET",
                    "version": "9.14.1",
                    "by": "Sam Okafor",
                    "at": winter,
                    "at_text": "2025-12-28 20:44 CET",
                    "live_only": True,
                    "cred_id": 52,
                    "cred_name": "SITEA NetApp read",
                    "user": "svc-na-read",
                },
            ]
            # Omit logins.at_text so JS fmtTs() is exercised using doc.zone.
            doc["logins"] = {
                "at": winter,
                "items": [
                    {"id": 41, "name": "SITEA vCenter read", "kind": "vcenter", "user": "svc-vc-read"},
                    {"id": 44, "name": job_cred, "kind": "vcenter", "user": "svc-vc-dr-read"},
                ],
            }
            return doc

        ops_notread = _make_empty_ops_doc()
        ops_notread["read"] = {
            "total": 2,
            "ok": 1,
            "not_read": [{"name": "na01.sitea.corp.example.mil", "age_text": "3h", "why": "HTTP 503"}],
            "oldest_text": "3h",
            "as_of": "2025-12-28 20:44 CET",
        }

        state = {"mode": "normal", "ops_doc": _make_empty_ops_doc(), "sources_doc": make_doc(), "runs": {}}
        port = self._start_server(tmp, state)
        cdp = rf.CdpClient(BROWSER, width=1280, height=900)
        self.addCleanup(cdp.close)
        cdp.call("Runtime.enable")
        cdp.call("Log.enable")
        base_url = "http://127.0.0.1:%d/portal/ops" % port

        # Item 4: chevron cue on "No feeds yet" chip
        cdp.console_errors.clear()
        cdp.go(base_url)
        cdp.wait_js("!!document.querySelector('.gl-read .gl-chip.s-notread.sa-click .gl-chev')", timeout=10)
        self.assertIn("No feeds yet", cdp.js("document.querySelector('.gl-read .gl-chip.s-notread').textContent"))
        self.assertEqual(cdp.js("document.querySelector('.gl-read .gl-chip.s-notread .gl-chev').textContent"), "\u203A")

        # Item 4: chevron cue on "1 of 2 feeds not read" chip
        state["ops_doc"] = ops_notread
        for width in (1280, 800):
            cdp.set_viewport(width, 900)
            state["sources_doc"] = make_doc()
            cdp.console_errors.clear()
            cdp.go(base_url)
            cdp.wait_js("!!document.querySelector('.gl-read .gl-chip.s-notread.sa-click .gl-chev')", timeout=10)
            chip_txt = cdp.js("document.querySelector('.gl-read .gl-chip.s-notread').textContent")
            self.assertIn("1 of 2 feeds not read", chip_txt)
            self.assertEqual(cdp.js("document.querySelector('.gl-read .gl-chip.s-notread .gl-chev').textContent"), "\u203A")

            # Open Sources list sheet
            cdp.js("document.querySelector('.sa-entry').click()")
            cdp.wait_js("!!document.querySelector('.sa-sheet') && !document.querySelector('.sa-sheet').hidden", timeout=10)

            # Item 1: Berlin times, no UTC
            sheet_txt = cdp.js("document.querySelector('.sa-sheet').innerText")
            self.assertIn("Not read since 16:33 CET", sheet_txt)
            self.assertIn("last read 20:44 CET", sheet_txt)
            self.assertIn("2025-12-28 20:44 CET", sheet_txt)
            self.assertNotIn("UTC", sheet_txt)

            # Item 3 (row): long hyphenated host name stays on 1 line with ellipsis + title
            row_check = cdp.js("""((full) => {
              const els = [...document.querySelectorAll('.sa-name')];
              const el = els.find(n => n.textContent === full);
              if (!el) return {found: false};
              const cs = getComputedStyle(el);
              const range = document.createRange();
              range.selectNodeContents(el);
              const rects = [...range.getClientRects()];
              const lineTops = new Set(rects.map(r => Math.round(r.top)));
              return {
                found: true,
                title: el.getAttribute('title'),
                whiteSpace: cs.whiteSpace,
                textOverflow: cs.textOverflow,
                lineCount: lineTops.size
              };
            })(%s)""" % json.dumps(long_host))
            self.assertTrue(row_check["found"], width)
            self.assertEqual(row_check["title"], long_host)
            self.assertEqual(row_check["whiteSpace"], "nowrap")
            self.assertEqual(row_check["textOverflow"], "ellipsis")
            self.assertEqual(row_check["lineCount"], 1, row_check)
            self._assert_fit_and_clean(cdp, "look-list", width)

            # Open Add form
            cdp.js("[...document.querySelectorAll('.sa-tools button')].find(b => b.textContent.includes('Add')).click()")
            cdp.wait_js("!!document.querySelector('.sa-what')", timeout=10)

            # Item 1 (Add form): JS fmtTs renders Berlin time, no UTC
            add_txt = cdp.js("document.querySelector('.sa-sheet').innerText")
            self.assertIn("List read 20:44 CET", add_txt)
            self.assertNotIn("UTC", add_txt)

            # Item 3 (pick list): job-made login name stays on 1 line, trailing " - 4412" visible, head ellipsized with title
            cred_check = cdp.js("""((full) => {
              const nameEl = [...document.querySelectorAll('.sa-cred-name')].find(n => n.getAttribute('title') === full);
              if (!nameEl) return {found: false};
              const head = nameEl.querySelector('.sa-cred-head');
              const tail = nameEl.querySelector('.sa-cred-tail');
              if (!head || !tail) return {found: false, split: false};
              const nr = nameEl.getBoundingClientRect();
              const tr = tail.getBoundingClientRect();
              const hcs = getComputedStyle(head);
              const range = document.createRange();
              range.selectNodeContents(head);
              const headLines = new Set([...range.getClientRects()].map(r => Math.round(r.top))).size;
              const trange = document.createRange();
              trange.selectNodeContents(tail);
              const tailLines = new Set([...trange.getClientRects()].map(r => Math.round(r.top))).size;
              return {
                found: true,
                split: true,
                title: nameEl.getAttribute('title'),
                headTitle: head.getAttribute('title'),
                headOverflow: hcs.textOverflow,
                headWhiteSpace: hcs.whiteSpace,
                headLines,
                tailText: tail.textContent,
                tailLines,
                tailWidth: tr.width,
                tailVisible: tr.right <= nr.right + 1 && tr.left >= nr.left - 1,
                sameLine: Math.abs(head.getBoundingClientRect().top - tr.top) < 4
              };
            })(%s)""" % json.dumps(job_cred))
            self.assertTrue(cred_check["found"] and cred_check.get("split"), cred_check)
            self.assertEqual(cred_check["title"], job_cred)
            self.assertEqual(cred_check["headTitle"], job_cred)
            self.assertEqual(cred_check["headOverflow"], "ellipsis")
            self.assertEqual(cred_check["headWhiteSpace"], "nowrap")
            self.assertEqual(cred_check["headLines"], 1, cred_check)
            self.assertEqual(cred_check["tailText"], " - 4412")
            self.assertEqual(cred_check["tailLines"], 1, cred_check)
            self.assertGreater(cred_check["tailWidth"], 0)
            self.assertTrue(cred_check["tailVisible"], cred_check)
            self.assertTrue(cred_check["sameLine"], cred_check)

            # Item 2: existing login wording vs New login wording
            stores_js = "(() => { const dts = [...document.querySelectorAll('.sa-what dt')]; const i = dts.findIndex(d => d.textContent.trim() === 'Stores'); return i >= 0 && dts[i].nextElementSibling ? dts[i].nextElementSibling.textContent : ''; })()"
            self.assertIn("Nothing is saved before you press Add.", add_txt)
            self.assertIn("Reads only, saves nothing until Add.", add_txt)
            self.assertNotIn("new AAP credential", cdp.js(stores_js))

            cdp.js("document.querySelector('input[type=\"radio\"][value=\"0\"]').click()")
            new_txt = cdp.js("document.querySelector('.sa-sheet').innerText")
            new_stores = cdp.js(stores_js)
            self.assertIn("Nothing is added to this page before you press Add.", new_txt)
            self.assertIn("Stores the new login in AAP; adds nothing to this page until Add.", new_txt)
            self.assertIn("new AAP credential", new_stores)
            self.assertIn("stays in AAP", new_stores)
            self.assertIn("The new login is stored in AAP and stays there.", new_txt)
            self._assert_fit_and_clean(cdp, "look-add-new", width)

            # Switch back to existing login -> wording restored + test Item 5 (SA-SRC-13 error format)
            cdp.js("document.querySelector('input[type=\"radio\"][value=\"41\"]').click()")
            back_txt = cdp.js("document.querySelector('.sa-sheet').innerText")
            self.assertIn("Nothing is saved before you press Add.", back_txt)
            self.assertIn("Reads only, saves nothing until Add.", back_txt)
            self.assertNotIn("new AAP credential", cdp.js(stores_js))

            cdp.js("""(() => {
              const nameIn = document.querySelector('input[aria-label="Host name"]');
              nameIn.value = 'vc99.other.example.net';
              nameIn.dispatchEvent(new Event('input'));
            })()""")
            cdp.js("[...document.querySelectorAll('.sa-testbox button')].find(b => b.textContent.trim() === 'Test').click()")
            cdp.wait_js("!!document.querySelector('.sa-testbox .sa-code.s-crit p.sa-fix')", timeout=10)
            err_info = cdp.js("""(() => {
              const box = document.querySelector('.sa-testbox .sa-code.s-crit');
              const b = box.querySelector('b');
              const p = box.querySelector('p.sa-fix');
              return {
                bold: b ? b.textContent : '',
                fix: p ? p.textContent : '',
                fixWeight: p ? parseInt(getComputedStyle(p).fontWeight, 10) : 999,
                below: b && p ? p.getBoundingClientRect().top >= b.getBoundingClientRect().bottom - 2 : false
              };
            })()""")
            self.assertTrue(err_info["bold"].startswith("SA-SRC-13: Name is outside the allowed domains"), err_info)
            self.assertNotIn(" - Use a name", err_info["bold"])
            self.assertTrue(err_info["fix"].startswith("Fix: Use a name in these domains"), err_info)
            self.assertLess(err_info["fixWeight"], 600, err_info)
            self.assertTrue(err_info["below"], err_info)

            # Filter only Chrome's expected HTTP 400 log entry for the deliberate SA-SRC-13 refusal.
            cdp.console_errors[:] = [
                e for e in cdp.console_errors
                if not (e.startswith("log.error: Failed to load resource") and "400" in e)
            ]
            self._assert_fit_and_clean(cdp, "look-add-err", width)


if __name__ == "__main__":
    unittest.main(verbosity=1)
