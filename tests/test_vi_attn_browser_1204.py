#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""1.204.0 Part B · Real-server Chrome browser tests for VI & NetApp Needs attention actions.

Serves the real site_portal.make_handler with real HideStore on a temp dir, fed by
test_ops_glance_1890.fixture.make_rich_fixture() augmented with sister groups and new
hide kinds. Fails unless ALLOW_SKIP_BROWSER=1 when Chrome or DevTools sockets are unavailable.
Placeholders only: SITEA, SITEB, corp.example.mil, 192.0.2.x, OPERATOR1, OPERATOR2, READER1.
"""
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
import urllib.error
import urllib.request
from urllib.parse import quote
from zoneinfo import ZoneInfo

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = os.path.join(REPO, "roles", "site_portal_stack", "files")
if FILES not in sys.path:
    sys.path.insert(0, FILES)
if os.path.join(REPO, "tests") not in sys.path:
    sys.path.insert(0, os.path.join(REPO, "tests"))

import render_field_148 as rf  # noqa: E402
import site_portal as sp  # noqa: E402
import test_ops_glance_1890 as glance  # noqa: E402

BERLIN = ZoneInfo("Europe/Berlin")
BROWSER = rf.find_browser()
ALLOW_SKIP = os.environ.get("ALLOW_SKIP_BROWSER") == "1"
OPERATOR1 = "OPERATOR1"
OPERATOR2 = "OPERATOR2"
READER1 = "READER1"
SHOT_DIR = os.environ.get("VI_ATTN_SHOT_DIR", "").strip()

FIT_JS = r"""((vw) => {
  const de = document.documentElement;
  const badInner = [];
  const sels = [
    '.gl-verdict', '.gl-verdict-text', '.gl-verdict-sub',
    '.a-attn', '.attn-row', '.attn-grp', '.attn-grp-open', '.attn-tbl', '.attn-aggr-tbl',
    '.attn-held', '.attn-notice',
    '.attn-bw', '.attn-bw-row', '.attn-bw-grp', '.attn-bw-member', '.attn-ackform',
    '.gl-sheet', '.gl-sheet-body', '.hx-pop', '.hx-list', '.a-wall',
    '.pc-table', '.gl-tbl'
  ];
  for (const sel of sels) {
    for (const el of document.querySelectorAll(sel)) {
      const st = getComputedStyle(el);
      if (el.hidden || st.display === 'none' || st.visibility === 'hidden' || el.offsetParent === null) continue;
      if (el.scrollWidth > el.clientWidth + 2) {
        badInner.push({sel, sw: el.scrollWidth, cw: el.clientWidth});
      }
    }
  }
  const badWrap = [];
  for (const sel of ['.attn-btn', '.attn-always', '.attn-undo', '.attn-gtoggle', '.attn-tbl th', '.attn-bw-tag', '.attn-held-btn']) {
    for (const el of document.querySelectorAll(sel)) {
      const st = getComputedStyle(el);
      if (el.hidden || st.display === 'none' || st.visibility === 'hidden' || el.offsetParent === null) continue;
      const r = el.getBoundingClientRect();
      if (r.height > 44) badWrap.push({sel, txt: (el.textContent || '').trim().slice(0, 24), h: Math.round(r.height)});
    }
  }
  const badClip = [];
  for (const el of document.querySelectorAll('.attn-grp-title, .attn-bw-name, .attn-ended, .hx-pop-h b')) {
    const st = getComputedStyle(el);
    if (el.hidden || st.display === 'none' || st.visibility === 'hidden' || el.offsetParent === null) continue;
    if (el.scrollWidth > el.clientWidth + 2 && (st.overflowX === 'hidden' || st.overflowX === 'clip')) {
      badClip.push({cls: el.className, txt: (el.textContent || '').trim().slice(0, 32), sw: el.scrollWidth, cw: el.clientWidth});
    }
  }
  return {
    deSW: de.scrollWidth,
    vw,
    pageOverflow: de.scrollWidth > vw + 1,
    badInner: badInner.slice(0, 8),
    badWrap: badWrap.slice(0, 6),
    badClip: badClip.slice(0, 6)
  };
})"""


def _bind_local(handler_cls, start=19920, end=19995):
    last = None
    for port in range(start, end + 1):
        try:
            return ThreadingHTTPServer(("127.0.0.1", port), handler_cls)
        except OSError as exc:
            last = exc
    raise RuntimeError("No free port in %d..%d: %s" % (start, end, last))


def _make_augmented_view(extra_fn=None):
    view, fleet, db = glance.fixture.make_rich_fixture()
    vc = view["sources"]["vc:vc01.sitea.corp.example.mil"]["snap"]
    na = view["sources"]["ontap:na-sitea-01"]["snap"]
    # 2 busy hosts in SITEA-CL01 -> load group + hostcl rule scope
    vc["hosts"][0].update(cpu_pct=96.0, mem_pct=90.0)
    vc["hosts"][1].update(cpu_pct=94.0, mem_pct=89.0)
    # 2 snapshot-overflow volumes on svm_sitea_san -> 4 total with fixture's 2 -> snap group + snapsvm rule scope
    for n in (1, 2):
        na["volumes"].append({
            "name": "vol_sitea_snap_%d" % n, "svm": "svm_sitea_san", "aggr": "aggr2_ssd_a02",
            "state": "online", "size": 100 * 1024 ** 3, "used": 10 * 1024 ** 3,
            "snap_reserve": 10 * 1024 ** 3, "snap_used": 12 * 1024 ** 3,
        })
        vc["vms"].append({
            "id": "vm-snap-%d" % n, "name": "app%d" % n, "host": vc["hosts"][0]["name"],
            "power": "poweredOn", "heartbeat": "red",
            "snapshots": {"count": 1, "oldest_days": 20 * n, "size_gb": 40},
        })
    # 2 load-sharing copies on na-sitea-01 -> ls group + ls rule scope
    na["snapmirror"].extend([
        dict(na["snapmirror"][1], src="svm_sitea_san:root", dst="svm_sitea_san:ls1",
             type="LS", state="snapmirrored", healthy=False, lag_s=10800),
        dict(na["snapmirror"][1], src="svm_sitea_san:root", dst="svm_sitea_san:ls2",
             type="LS", state="snapmirrored", healthy=False, lag_s=10800),
    ])
    if extra_fn:
        extra_fn(view, fleet, db)
    return view, fleet, db


class ViAttnBrowserTests(unittest.TestCase):
    def _require_browser(self):
        if not BROWSER:
            if ALLOW_SKIP:
                self.skipTest("no headless Chrome found")
            self.fail("no headless Chrome found (set ALLOW_SKIP_BROWSER=1 to skip)")
        try:
            socket.socket().close()
        except PermissionError:
            if ALLOW_SKIP:
                self.skipTest("DevTools sockets blocked by sandbox")
            self.fail("DevTools sockets blocked by sandbox (set ALLOW_SKIP_BROWSER=1 to skip)")

    def _start(self, extra_fn=None, extra_admins=None):
        tmp = tempfile.mkdtemp(prefix="vi-attn-1204-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, tmp, True)
        act_path = os.path.join(tmp, "actions.json")
        with open(act_path, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
        view, fleet, db = _make_augmented_view(extra_fn=extra_fn)
        admins = [OPERATOR1, OPERATOR2] + list(extra_admins or [])
        readers = [OPERATOR1, OPERATOR2, READER1] + list(extra_admins or [])
        env = {
            "PORTAL_DATA": tmp,
            "PORTAL_REPORTS": tmp,
            "PORTAL_ACTIONS": act_path,
            "PORTAL_AAP_URL": "http://127.0.0.1:9",
            "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_PATH": "/portal/",
            "PORTAL_WALL": "1",
            "PORTAL_OPERATIONS": "1",
            "PORTAL_NETAPP": "1",
            "PORTAL_AD": "1",
            "PORTAL_SITE_MAP": "1",
            "PORTAL_WALL_TEST": "0",
            "PORTAL_TIME_ZONE": "Europe/Berlin",
            "PORTAL_ACCESS_CONTACT": "Team Ops",
            "PORTAL_ADMINS": json.dumps(admins),
            "PORTAL_READERS": json.dumps(readers),
            "PORTAL_OPS_GROUPS": "{}",
            "PORTAL_ACT_ENABLED": "0",
            "PORTAL_WALL_OPTS": json.dumps({"site_pattern": "(?i)(SITE[ABC])"}),
        }
        cfg = sp.Config(env)
        portal = sp.Portal(cfg, log=sp.Log(os.path.join(tmp, "log.jsonl")), cache_catalog=False, start_ad=False)
        state = {
            "user": OPERATOR1, "view": view, "fleet": fleet, "db": db,
            "posts": [], "ops_gets": 0, "stamp_live_rev": False,
            "ops_gate": None, "ops_gate_hit": None, "ops_fail_once": 0,
            "hide_gets": 0, "hide_gate": None, "hide_gate_hit": None, "hide_fail_once": 0,
        }

        class FakeCollector:
            def view(self):
                fresh = time.time()
                for s in state["view"]["sources"].values():
                    if s.get("state") == "ok":
                        s["at"] = fresh
                return state["view"]

        fleet_stub = SimpleNamespace(model=lambda v, n: state["fleet"], viewed=lambda: None)
        nal_stub = SimpleNamespace(
            lock=threading.Condition(), reading=False, model=state["db"], stale="",
            read_at=time.time(), shown_model=lambda m, u, view=None: state["db"],
            tab_soon=lambda: None, viewed=lambda: None,
        )
        wall = SimpleNamespace(collector=FakeCollector(), lock=threading.Lock(), viewed=lambda: None, fleet=fleet_stub)
        handler = sp.make_handler(cfg, portal, os.path.join(FILES, "static"), wall=wall, nal=nal_stub)
        app_srv = _bind_local(handler)
        app_port = app_srv.server_address[1]
        threading.Thread(target=app_srv.serve_forever, daemon=True).start()
        self.addCleanup(app_srv.server_close)
        self.addCleanup(app_srv.shutdown)

        class Front(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _proxy(self, body):
                front_port = self.server.server_address[1]
                hdrs = {
                    "X-SSL-Client-Verify": "SUCCESS",
                    "X-SSL-Client-S-DN": "CN=" + state["user"],
                    "Host": "127.0.0.1:%d" % app_port,
                }
                for k in ("Content-Type", "X-Portal-Token", "If-None-Match"):
                    if self.headers.get(k):
                        hdrs[k] = self.headers[k]
                for k in ("Origin", "Referer"):
                    val = self.headers.get(k)
                    if val:
                        hdrs[k] = val.replace("http://127.0.0.1:%d" % front_port, "https://127.0.0.1:%d" % app_port)
                upstream = self.path[7:] if self.path.startswith("/portal/") else ("" if self.path == "/portal" else self.path)
                if not upstream.startswith("/"):
                    upstream = "/" + upstream
                if self.command == "GET" and upstream.split("?")[0] == "/api/ops":
                    state["ops_gets"] += 1
                    if state.get("ops_fail_once"):
                        code = int(state["ops_fail_once"])
                        state["ops_fail_once"] = 0
                        raw = json.dumps({"error": "Simulated ops read failure"}).encode("utf-8")
                        self.send_response(code)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                        return
                    if state.get("ops_gate"):
                        gate = state["ops_gate"]
                        hit = state.get("ops_gate_hit")
                        state["ops_gate"] = None
                        state["ops_gate_hit"] = None
                        if hit:
                            hit.set()
                        gate.wait(10)
                if self.command == "GET" and upstream == "/api/ops/hide":
                    state["hide_gets"] += 1
                    if state.get("hide_gate"):
                        gate = state["hide_gate"]
                        hit = state.get("hide_gate_hit")
                        state["hide_gate"] = None
                        state["hide_gate_hit"] = None
                        if hit:
                            hit.set()
                        gate.wait(10)
                    if state.get("hide_fail_once"):
                        code = int(state["hide_fail_once"])
                        state["hide_fail_once"] = 0
                        raw = json.dumps({"error": "SA-HIDE-07: Simulated hide list failure"}).encode("utf-8")
                        self.send_response(code)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                        return
                parsed_body = None
                if self.command == "POST" and upstream == "/api/ops/hide":
                    try:
                        parsed_body = json.loads(body.decode("utf-8"))
                    except Exception:
                        parsed_body = None
                    if parsed_body is not None and state.get("stamp_live_rev") is not False and state.get("stamp_live_rev") is not None:
                        stamp = state["stamp_live_rev"]
                        state["stamp_live_rev"] = False
                        if isinstance(stamp, bool):
                            req_rev = urllib.request.Request(
                                "http://127.0.0.1:%d/api/ops" % app_port,
                                headers={"X-SSL-Client-Verify": "SUCCESS", "X-SSL-Client-S-DN": "CN=" + state["user"], "Host": "127.0.0.1:%d" % app_port},
                            )
                            with urllib.request.urlopen(req_rev, timeout=15) as r_rev:
                                stamp = json.loads(r_rev.read().decode("utf-8"))["hx"]["revision"]
                        parsed_body["revision"] = int(stamp)
                        body = json.dumps(parsed_body).encode("utf-8")
                req = urllib.request.Request(
                    "http://127.0.0.1:%d%s" % (app_port, upstream),
                    data=body if self.command == "POST" else None,
                    headers=hdrs,
                    method=self.command,
                )
                try:
                    with urllib.request.urlopen(req, timeout=15) as resp:
                        raw = resp.read()
                        if parsed_body is not None:
                            state["posts"].append({"status": resp.status, "body": parsed_body})
                        self.send_response(resp.status)
                        for k, v in resp.headers.items():
                            if k.lower() not in ("transfer-encoding", "connection", "content-length"):
                                self.send_header(k, v)
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                except urllib.error.HTTPError as exc:
                    raw = exc.read()
                    if parsed_body is not None:
                        state["posts"].append({"status": exc.code, "body": parsed_body})
                    self.send_response(exc.code)
                    for k, v in exc.headers.items():
                        if k.lower() not in ("transfer-encoding", "connection", "content-length"):
                            self.send_header(k, v)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)

            def do_GET(self):
                self._proxy(b"")

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                self._proxy(self.rfile.read(n))

        front_srv = _bind_local(Front)
        front_port = front_srv.server_address[1]
        threading.Thread(target=front_srv.serve_forever, daemon=True).start()
        self.addCleanup(front_srv.server_close)
        self.addCleanup(front_srv.shutdown)

        def api_req(path, user=OPERATOR1, body=None, method=None):
            upstream = path[7:] if path.startswith("/portal/") else path
            hdrs = {
                "X-SSL-Client-Verify": "SUCCESS",
                "X-SSL-Client-S-DN": "CN=" + user,
                "Host": "127.0.0.1:%d" % app_port,
            }
            data = None
            if body is not None:
                data = json.dumps(body).encode("utf-8")
                hdrs["Content-Type"] = "application/json"
                hdrs["Origin"] = "https://127.0.0.1:%d" % app_port
                hdrs["X-Portal-Token"] = portal.token(user)
            req = urllib.request.Request(
                "http://127.0.0.1:%d%s" % (app_port, upstream),
                data=data,
                headers=hdrs,
                method=method or ("POST" if body is not None else "GET"),
            )
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read().decode("utf-8"))

        return "http://127.0.0.1:%d" % front_port, state, api_req

    def _open_cdp(self, width=1280, height=900):
        self._require_browser()
        cdp = rf.CdpClient(BROWSER, width=width, height=height)
        self.addCleanup(cdp.close)
        cdp.call("Runtime.enable")
        cdp.call("Log.enable")
        cdp.call("Page.addScriptToEvaluateOnNewDocument", source="""
          (() => {
            const _origDateNow = Date.now.bind(Date);
            let _clockOffset = 0;
            Date.now = () => _origDateNow() + _clockOffset;
            const _intervals = new Map();
            const _origSetInterval = window.setInterval.bind(window);
            const _origClearInterval = window.clearInterval.bind(window);
            let _seq = -1;
            window.setInterval = (fn, delay, ...args) => {
              if (delay !== 1000) return _origSetInterval(fn, delay, ...args);
              _intervals.set(--_seq, () => fn(...args));
              return _seq;
            };
            window.clearInterval = id => {
              if (!_intervals.delete(id)) _origClearInterval(id);
            };
            window.__testClock = {
              count() { return _intervals.size; },
              tick(n = 1) {
                for (let i = 0; i < n; i++) _intervals.forEach(fn => fn());
              },
              advanceMs(ms) {
                _clockOffset += ms;
              }
            };
          })();
        """)
        return cdp

    def _boot_overview(self, cdp, base_url, width=1280, height=900):
        cdp.set_viewport(width, height)
        cdp.go(base_url + "/portal/ops#overview")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.attn-row').length >= 2 && document.querySelectorAll('.attn-grp').length >= 1", timeout=15))
        self.assertGreaterEqual(cdp.js("window.__testClock.count()"), 1, "page did not register its 1s refresh timer")
        cdp.js("document.documentElement.setAttribute('data-theme', 'light')")
        time.sleep(0.15)

    def _wait_rev(self, cdp, expected):
        self.assertTrue(
            cdp.wait_js("window.__viOps && window.__viOps.getData() && window.__viOps.getData().hx && window.__viOps.getData().hx.revision === %d" % expected, timeout=10),
            "page did not reach rev %d" % expected,
        )
        time.sleep(0.15)

    def _open_hide_pop_from_row(self, cdp, title_substr):
        ok = cdp.js("""((sub) => {
          const rows = [...document.querySelectorAll('.attn-row')];
          const row = rows.find(r => (r.innerText || '').includes(sub));
          if (!row) return false;
          const btn = row.querySelector('.attn-hide');
          if (!btn) return false;
          btn.click();
          return true;
        })(%s)""" % json.dumps(title_substr))
        self.assertTrue(ok, "no Hide button on row containing %r" % title_substr)
        time.sleep(0.1)
        cdp.js("""(() => {
          const mi = [...document.querySelectorAll('.attn-menu .attn-mi')].find(b => b.textContent.includes('Hide or ignore'));
          if (mi) mi.click();
        })()""")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.hx-pop')", timeout=10), "Hide pop-up did not open for %r" % title_substr)

    def _save_shot(self, cdp, filename):
        if not SHOT_DIR:
            return
        os.makedirs(SHOT_DIR, exist_ok=True)
        res = cdp.call("Page.captureScreenshot", format="png", captureBeyondViewport=False)
        data = base64.b64decode(res["data"])
        with open(os.path.join(SHOT_DIR, filename), "wb") as fh:
            fh.write(data)

    def _assert_fit(self, cdp, label, vw, allow_409=False, allow_404=False):
        self._save_shot(cdp, "fit-%s.png" % label)
        fit = cdp.js("%s(%d)" % (FIT_JS, vw))
        self.assertFalse(fit["pageOverflow"], "%s %dpx page overflow: %s" % (label, vw, fit))
        self.assertEqual(fit["badInner"], [], "%s %dpx inner overflow: %s" % (label, vw, fit))
        self.assertEqual(fit["badWrap"], [], "%s %dpx bad wrap: %s" % (label, vw, fit))
        self.assertEqual(fit["badClip"], [], "%s %dpx clipped text: %s" % (label, vw, fit))
        errs = [
            e for e in cdp.console_errors
            if not (allow_409 and "409" in e) and not (allow_404 and "404" in e)
        ]
        self.assertEqual(errs, [], "%s %dpx console errors: %s" % (label, vw, errs))

    # P1 + core existing workflow (Always shown, scroll, ack/undo, reader, TV, ended ack, dated copy, hide kinds, sheet/rules, 409)
    def test_p1_core_needs_attention_flow(self):
        base_url, state, api_req = self._start()
        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)
        url = base_url + "/portal/ops"

        st0, ops0 = api_req("/portal/api/ops", OPERATOR1)
        self.assertEqual(st0, 200)
        p1_start = ops0["counts"]["p1"]

        # 1. Row buttons + Always shown (host_down, disk) has no Hide button
        always_info = cdp.js("""(() => {
          const rows = [...document.querySelectorAll('.attn-row')];
          const down = rows.find(r => r.innerText.includes('esx03 is down'));
          const disk = rows.find(r => r.innerText.includes('failed disk'));
          return {
            downAlways: !!down?.querySelector('.attn-always'),
            downTitle: down?.querySelector('.attn-always')?.getAttribute('title') || '',
            downHide: !!down?.querySelector('.attn-hide'),
            downAck: !!down?.querySelector('.attn-ack'),
            diskAlways: !!disk?.querySelector('.attn-always'),
            diskHide: !!disk?.querySelector('.attn-hide')
          };
        })()""")
        self.assertTrue(always_info["downAlways"] and always_info["downAck"] and always_info["diskAlways"])
        self.assertFalse(always_info["downHide"] or always_info["diskHide"])
        self.assertIn("down", always_info["downTitle"].lower())
        self._assert_fit(cdp, "boot-1280-light", 1280)

        # 2. P1: Snapshot group now has 4 members
        grp_info = cdp.js("""(() => {
          const g = [...document.querySelectorAll('.attn-grp')].find(x => x.innerText.includes('snapshot'));
          if (!g) return null;
          return {
            cnt: g.querySelector('.attn-cnt')?.textContent || '',
            chips: [...g.querySelectorAll('.attn-mchip')].map(c => c.textContent),
            openBtn: g.querySelector('.attn-gtoggle')?.textContent || ''
          };
        })()""")
        self.assertIsNotNone(grp_info)
        self.assertEqual(grp_info["cnt"], "4")
        self.assertGreaterEqual(len(grp_info["chips"]), 2)
        self.assertTrue(grp_info["openBtn"])
        cdp.js("[...document.querySelectorAll('.attn-grp')].find(x => x.innerText.includes('snapshot')).querySelector('.attn-gtoggle').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-grp.open .attn-tbl')", timeout=10))
        open_txt = cdp.js("document.querySelector('.attn-grp.open').innerText")
        for want in ("NAME", "DETAIL", "SINCE", "Acknowledge ticked", "Hide ticked", "Hide all 2 like this"):
            self.assertIn(want, open_txt)
        self._assert_fit(cdp, "group-open-1280", 1280)

        # Pop-up stays open on scroll when opened from a group member bar ("Hide ticked")
        cdp.js("document.querySelector('.attn-grp.open .attn-tick').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.attn-grp.open .attn-bar-st').textContent.includes('1 ticked')", timeout=5))
        cdp.js("document.querySelector('[data-attn-tick-hide]').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.hx-pop')", timeout=5))
        pop_meta = cdp.js("document.querySelector('.hx-pop').innerText")
        self.assertIn("Snapshot finding: hide or ignore", pop_meta)
        self.assertIn("Only the snapshot finding: the volume stays on the page and in the counts.", pop_meta)
        self.assertIn("Bring it back if it gets worse", pop_meta)
        self._assert_fit(cdp, "pop-from-group-1280", 1280)
        cdp.js("window.scrollTo(0, 260)")
        time.sleep(0.15)
        self.assertTrue(cdp.js("!!document.querySelector('.hx-pop')"), "pop-up closed on scroll (group member)")
        cdp.js("document.querySelector('.hx-pop .hx-x').click()")
        cdp.js("window.scrollTo(0, 0)")

        # Close group
        cdp.js("document.querySelector('.attn-grp.open .attn-gtoggle').click()")
        self.assertTrue(cdp.wait_js("!document.querySelector('.attn-grp.open')", timeout=5))

        # 3. Acknowledge with a note -> row calm, red count & verdict change, TV drops it, Reader read-only, Undo restores
        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('aggr1_ssd_a01')).querySelector('.attn-ack').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))
        cdp.js("""(() => {
          const inp = document.querySelector('[data-attn-ack-inp]');
          inp.value = 'SITEA ticket CHG-0000101';
          inp.dispatchEvent(new Event('input', {bubbles: true}));
          document.querySelector('[data-attn-ack-save]').click();
        })()""")
        self._wait_rev(cdp, 1)
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-bw-row')", timeout=5))
        bw_txt = cdp.js("document.querySelector('.attn-bw').innerText")
        self.assertIn("aggr1_ssd_a01", bw_txt)
        self.assertIn(OPERATOR1, bw_txt)
        self.assertIn("SITEA ticket CHG-0000101", bw_txt)
        self.assertIn("Undo", bw_txt)
        self.assertIn("1 being worked", cdp.js("document.querySelector('.gl-verdict-sub').innerText"))
        self.assertEqual(api_req("/portal/api/ops", OPERATOR1)[1]["counts"]["p1"], p1_start - 1)
        self._assert_fit(cdp, "acked-1280-light", 1280)
        cdp.set_viewport(800, 900)
        time.sleep(0.15)
        self._assert_fit(cdp, "acked-800-light", 800)
        cdp.js("document.documentElement.setAttribute('data-theme', 'dark')")
        time.sleep(0.15)
        self._assert_fit(cdp, "acked-800-dark", 800)
        cdp.js("document.documentElement.setAttribute('data-theme', 'light')")
        cdp.set_viewport(1280, 900)

        # TV view drops acknowledged P1 and has zero action buttons
        cdp.go(url + "?wall=1")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.a-wall')", timeout=10))
        self.assertEqual(cdp.js("document.querySelectorAll('.a-wall .attn-ack, .a-wall .attn-hide, .a-wall .attn-undo').length"), 0)
        self.assertNotIn("aggr1_ssd_a01", cdp.js("document.querySelector('.a-wall-list').innerText"))
        self._assert_fit(cdp, "wall-1280", 1280)

        # Reader without Hide right sees who/when/note and zero buttons
        state["user"] = READER1
        cdp.go("about:blank")
        cdp.go(url + "#overview")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-bw-row')", timeout=10))
        ro_info = cdp.js("""(() => ({
          bw: document.querySelector('.attn-bw').innerText,
          btns: document.querySelectorAll('.attn-ack, .attn-hide, .attn-undo, .attn-tick, [data-attn-tick-ack], [data-attn-tick-hide]').length,
          roMsg: document.querySelector('.attn-ro')?.textContent || ''
        }))()""")
        self.assertIn(OPERATOR1, ro_info["bw"])
        self.assertIn("SITEA ticket CHG-0000101", ro_info["bw"])
        self.assertEqual(ro_info["btns"], 0)
        self.assertIn("Team Ops", ro_info["roMsg"])
        state["user"] = OPERATOR1

        # Back to writer -> Undo restores P1 count
        cdp.go("about:blank")
        cdp.go(url + "#overview")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-bw-row .attn-undo')", timeout=10))
        cdp.js("document.querySelector('.attn-bw-row .attn-undo').click()")
        self._wait_rev(cdp, 2)
        self.assertFalse(cdp.js("!!document.querySelector('.attn-bw-row')"))
        self.assertEqual(api_req("/portal/api/ops", OPERATOR1)[1]["counts"]["p1"], p1_start)

        # 4. Ended acknowledgement line on red row (97% -> 99.5%)
        st_ag, ops_ag = api_req("/portal/api/ops", OPERATOR1)
        self.assertEqual(st_ag, 200)
        ag_row = next(c for c in ops_ag["causes"] if c["obj_name"] == "aggr1_ssd_a01")
        st_ack, _ = api_req("/portal/api/ops/hide", OPERATOR1, {"op": "ack", "revision": ops_ag["hx"]["revision"], "keys": [ag_row["key"]], "note": "watch"})
        self.assertEqual(st_ack, 200)
        na_ag = state["view"]["sources"]["ontap:na-sitea-01"]["snap"]["aggrs"][0]
        na_ag["used"] = int(na_ag["size"] * 0.995)
        # 1.205.1: the Right-sizing read sees the fuller aggregate first and must leave the line for the page
        self.assertEqual(api_req("/portal/api/ops/rightsize", OPERATOR1)[0], 200)
        cdp.js("window.__viOps.refresh()")
        self.assertTrue(cdp.wait_js("document.body.innerText.includes('Acknowledgement by OPERATOR1 ended: it got fuller')", timeout=10))
        na_ag["used"] = int(na_ag["size"] * 0.97)
        cdp.js("window.__viOps.refresh()")
        time.sleep(0.15)

        # 5. Dated row (broken copy): refuses no date, accepts date within 30 days
        self._open_hide_pop_from_row(cdp, "broken off")
        pop_txt = cdp.js("document.querySelector('.hx-pop').innerText")
        self.assertIn("30 days", pop_txt)
        self.assertNotIn("No end date", pop_txt)
        self.assertIn("Bring it back if it gets worse", pop_txt)
        cdp.js("""(() => {
          const p = document.querySelector('.hx-pop');
          const r = p.querySelector('select[aria-label="Why"]');
          r.value = 'test'; r.dispatchEvent(new Event('change', {bubbles: true}));
          [...p.querySelectorAll('button')].find(b => b.textContent.includes('Save for the team')).click();
        })()""")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.hx-pop .hx-pop-err')", timeout=5))
        self.assertIn("30 days", cdp.js("document.querySelector('.hx-pop .hx-pop-err').textContent"))
        cdp.js("""(() => {
          const p = document.querySelector('.hx-pop');
          const u = p.querySelector('select[aria-label="Until"]');
          u.value = '7'; u.dispatchEvent(new Event('change', {bubbles: true}));
          [...p.querySelectorAll('button')].find(b => b.textContent.includes('Save for the team')).click();
        })()""")
        self.assertTrue(cdp.wait_js("!document.querySelector('.hx-pop') && !document.body.innerText.includes('vol_prod_sql01 to SITEA is broken off')", timeout=10))

        # 6. Hide snapshot finding (volume stays) and host (hosts stay)
        vols_before = api_req("/portal/api/ops", OPERATOR1)[1]["summary"]["volumes"]
        cdp.js("[...document.querySelectorAll('.attn-grp')].find(x => x.innerText.includes('snapshot')).querySelector('.attn-gtoggle').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-grp.open .attn-tick')", timeout=5))
        cdp.js("document.querySelector('.attn-grp.open .attn-tick').click()")
        cdp.js("document.querySelector('[data-attn-tick-hide]').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.hx-pop')", timeout=5))
        cdp.js("""(() => {
          const p = document.querySelector('.hx-pop');
          const r = p.querySelector('select[aria-label="Why"]');
          r.value = 'test'; r.dispatchEvent(new Event('change', {bubbles: true}));
          [...p.querySelectorAll('button')].find(b => b.textContent.includes('Save for the team')).click();
        })()""")
        self.assertTrue(cdp.wait_js("!document.querySelector('.hx-pop')", timeout=10))
        time.sleep(0.2)
        self.assertEqual(api_req("/portal/api/ops", OPERATOR1)[1]["summary"]["volumes"], vols_before)

        cdp.js("""(() => {
          const b = [...document.querySelectorAll('.a-foldbtn')].find(x => x.textContent.includes('other warning'));
          if (b && b.getAttribute('aria-expanded') === 'false') b.click();
        })()""")
        self.assertTrue(cdp.wait_js("!![...document.querySelectorAll('.attn-grp')].find(g => g.innerText.includes('hosts busy'))", timeout=10))
        self.assertTrue(cdp.js("!![...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('esx02 is unmanaged'))?.querySelector('.attn-always')"))
        hosts_before = api_req("/portal/api/ops", OPERATOR1)[1]["summary"]["hosts_total"]
        cdp.js("[...document.querySelectorAll('.attn-grp')].find(g => g.innerText.includes('hosts busy')).querySelector('.attn-gtoggle').click()")
        self.assertTrue(cdp.wait_js("!![...document.querySelectorAll('.attn-grp.open')].find(g => g.innerText.includes('hosts busy'))?.querySelector('.attn-tick')", timeout=5))
        cdp.js("[...document.querySelectorAll('.attn-grp.open')].find(g => g.innerText.includes('hosts busy')).querySelector('.attn-tick').click()")
        cdp.js("[...document.querySelectorAll('.attn-grp.open')].find(g => g.innerText.includes('hosts busy')).querySelector('[data-attn-tick-hide]').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.hx-pop')", timeout=5))
        self.assertIn("Host down", cdp.js("document.querySelector('.hx-pop').innerText"))
        cdp.js("""(() => {
          const p = document.querySelector('.hx-pop');
          const r = p.querySelector('select[aria-label="Why"]');
          r.value = 'test'; r.dispatchEvent(new Event('change', {bubbles: true}));
          [...p.querySelectorAll('button')].find(b => b.textContent.includes('Save for the team')).click();
        })()""")
        self.assertTrue(cdp.wait_js("!document.querySelector('.hx-pop')", timeout=10))
        time.sleep(0.2)
        self.assertEqual(api_req("/portal/api/ops", OPERATOR1)[1]["summary"]["hosts_total"], hosts_before)

        # Shared list shows new groups and Rules tab shows new scopes with preview
        cdp.js("document.querySelector('.hx-chip').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.hx-ghead')", timeout=10))
        sheet_txt = cdp.js("document.querySelector('.gl-sheet').innerText")
        for gname in ("COPIES (SNAPMIRROR)", "SNAPSHOT FINDINGS", "HOSTS"):
            self.assertIn(gname, sheet_txt.upper(), "missing group %s in %r" % (gname, sheet_txt[:400]))
        self._assert_fit(cdp, "sheet-objects-1280", 1280)
        cdp.js("document.querySelector('[data-hx-tab=\"rules\"]').click()")
        self.assertTrue(cdp.wait_js("!![...document.querySelectorAll('.gl-sheet button')].find(b => b.textContent.includes('Add a rule'))", timeout=10))
        cdp.js("[...document.querySelectorAll('.gl-sheet button')].find(b => b.textContent.includes('Add a rule')).click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('#hx-rule-form-wrap select[aria-label=\"Kind of group\"]')", timeout=5))
        scopes = cdp.js("[...document.querySelector('#hx-rule-form-wrap select[aria-label=\"Kind of group\"]').options].map(o => o.value)")
        for s in ("ls", "route", "snapsvm", "hostcl", "prefix:vm"):
            self.assertIn(s, scopes)
        cdp.js("""(() => {
          const sc = document.querySelector('#hx-rule-form-wrap select[aria-label="Kind of group"]');
          sc.value = 'hostcl'; sc.dispatchEvent(new Event('change', {bubbles: true}));
        })()""")
        self.assertTrue(cdp.wait_js("!!document.querySelector('#hx-rule-form-wrap select[aria-label=\"Which group\"]')", timeout=5))
        cdp.js("""(() => {
          const v = document.querySelector('#hx-rule-form-wrap select[aria-label="Which group"]');
          v.selectedIndex = 1; v.dispatchEvent(new Event('change', {bubbles: true}));
        })()""")
        self.assertTrue(cdp.wait_js("document.querySelector('#hx-rule-preview-box') && document.querySelector('#hx-rule-preview-box').innerText.includes('Covers ')", timeout=10))
        self._assert_fit(cdp, "sheet-rules-1280", 1280)

    # P2: stale revision after a timed refresh advances HX.rev (full-page hold on Needs attention forms)
    def test_p2_stale_revision_after_timed_refresh(self):
        base_url, state, api_req = self._start()
        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)

        def bump_rev(expect_held=False):
            st, ops = api_req("/portal/api/ops", OPERATOR2)
            self.assertEqual(st, 200)
            target = next(c for c in ops["causes"] if c["obj_name"] == "esx03")
            cur_rev = ops["hx"]["revision"]
            if target.get("ack"):
                st_w, res_w = api_req("/portal/api/ops/hide", OPERATOR2, {
                    "op": "unack", "revision": cur_rev, "keys": [target["key"]],
                })
            else:
                st_w, res_w = api_req("/portal/api/ops/hide", OPERATOR2, {
                    "op": "ack", "revision": cur_rev, "keys": [target["key"]], "note": "w2-" + str(cur_rev),
                })
            self.assertEqual(st_w, 200)
            state["ops_gets"] = 0
            cdp.js("window.__testClock.tick(50)")
            if expect_held:
                time.sleep(0.25)
                self.assertEqual(state["ops_gets"], 0, "timer fetched /api/ops while Needs attention form was open")
                self.assertEqual(cdp.js("window.__viOps.getData().hx.revision"), cur_rev)
            else:
                self._wait_rev(cdp, res_w["revision"])
            return cur_rev, res_w["revision"]

        # 2a. Row Acknowledge form sends opening rev, gets 409, closes form, loads newest data, shows notice, no retry
        open_rev = api_req("/portal/api/ops", OPERATOR1)[1]["hx"]["revision"]
        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('aggr1_ssd_a01')).querySelector('.attn-ack').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))
        cdp.js("""(() => {
          const inp = document.querySelector('[data-attn-ack-inp]');
          inp.value = 'draft note p2';
          inp.dispatchEvent(new Event('input', {bubbles: true}));
        })()""")
        _, new_rev = bump_rev(expect_held=True)
        state["posts"].clear()
        cdp.console_errors.clear()
        cdp.js("document.querySelector('[data-attn-ack-save]').click()")
        self.assertTrue(cdp.wait_js("!document.querySelector('.attn-ackform') && !!document.querySelector('.attn-head .attn-notice')", timeout=10))
        self._wait_rev(cdp, new_rev)
        time.sleep(0.2)
        self.assertEqual(len(state["posts"]), 1, "expected exactly 1 POST (no retry loop): %r" % state["posts"])
        self.assertEqual(state["posts"][0]["status"], 409)
        self.assertEqual(state["posts"][0]["body"]["revision"], open_rev)
        self.assertIn("The list changed. Check it and try again.", cdp.js("document.querySelector('.attn-head .attn-notice').innerText"))

        # 2b. Hide pop-up from Needs attention sends opening rev, gets 409, closes form, shows notice, no retry
        open_rev = new_rev
        self._open_hide_pop_from_row(cdp, "aggr1_ssd_a01")
        cdp.js("""(() => {
          const p = document.querySelector('.hx-pop');
          const r = p.querySelector('select[aria-label="Why"]');
          r.value = 'other'; r.dispatchEvent(new Event('change', {bubbles: true}));
          const n = p.querySelector('input.hx-note');
          n.value = 'hide draft p2'; n.dispatchEvent(new Event('input', {bubbles: true}));
        })()""")
        _, new_rev = bump_rev(expect_held=True)
        state["posts"].clear()
        cdp.console_errors.clear()
        cdp.js("[...document.querySelectorAll('.hx-pop button')].find(b => b.textContent.includes('Save for the team')).click()")
        self.assertTrue(cdp.wait_js("!document.querySelector('.hx-pop') && !!document.querySelector('.attn-head .attn-notice')", timeout=10))
        self._wait_rev(cdp, new_rev)
        time.sleep(0.2)
        self.assertEqual(len(state["posts"]), 1)
        self.assertEqual(state["posts"][0]["status"], 409)
        self.assertEqual(state["posts"][0]["body"]["revision"], open_rev)
        self.assertIn("The list changed. Check it and try again.", cdp.js("document.querySelector('.attn-head .attn-notice').innerText"))

        # 2c. Ticked bulk Acknowledge sends opening rev, gets 409, closes form, clears ticks, shows notice
        cdp.js("[...document.querySelectorAll('.attn-grp')].find(x => x.innerText.includes('snapshot')).querySelector('.attn-gtoggle').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-grp.open .attn-tick')", timeout=5))
        cdp.js("document.querySelector('.attn-grp.open .attn-tick').click()")
        cdp.js("document.querySelector('[data-attn-tick-ack]').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))
        cdp.js("""(() => {
          const inp = document.querySelector('[data-attn-ack-inp]');
          inp.value = 'tick draft p2';
          inp.dispatchEvent(new Event('input', {bubbles: true}));
        })()""")
        open_rev = new_rev
        _, new_rev = bump_rev(expect_held=True)
        state["posts"].clear()
        cdp.console_errors.clear()
        cdp.js("document.querySelector('[data-attn-ack-save]').click()")
        self.assertTrue(cdp.wait_js("!document.querySelector('.attn-ackform') && !!document.querySelector('.attn-head .attn-notice')", timeout=10))
        self._wait_rev(cdp, new_rev)
        time.sleep(0.2)
        self.assertEqual(len(state["posts"]), 1)
        self.assertEqual(state["posts"][0]["status"], 409)
        self.assertEqual(state["posts"][0]["body"]["revision"], open_rev)
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-grp.open .attn-tick:checked').length"), 0)
        self.assertIn("The list changed. Check it and try again.", cdp.js("document.querySelector('.attn-head .attn-notice').innerText"))

        # 2d. Change in "Hidden and ignored" (not fromAttn) lets timed refresh advance HX.rev, gets 409, keeps typed note
        st_s, res_s = api_req("/portal/api/ops/hide", OPERATOR1, {
            "op": "set", "revision": new_rev,
            "items": [{"kind": "vol", "id": next(c["hide_target"]["id"] for c in api_req("/portal/api/ops", OPERATOR1)[1]["causes"] if c["obj_name"] == "vol_app_lun02")}],
            "mode": "ignore", "reason": "other", "note": "orig note", "until": "", "crit": "back",
        })
        self.assertEqual(st_s, 200)
        new_rev = res_s["revision"]
        cdp.js("window.__viOps.refresh()")
        self._wait_rev(cdp, new_rev)
        cdp.js("document.querySelector('.hx-chip').click()")
        self.assertTrue(cdp.wait_js("!![...document.querySelectorAll('.gl-sheet button')].find(b => b.textContent.includes('Change'))", timeout=10))
        cdp.js("[...document.querySelectorAll('.gl-sheet .hx-row')].find(r => r.innerText.includes('vol_app_lun02')).querySelector('button[data-hx-open]').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.hx-pop')", timeout=5))
        cdp.js("""(() => {
          const n = document.querySelector('.hx-pop input.hx-note');
          n.value = 'changed note p2'; n.dispatchEvent(new Event('input', {bubbles: true}));
        })()""")
        open_rev = new_rev
        bump_rev(expect_held=False)
        state["posts"].clear()
        cdp.console_errors.clear()
        cdp.js("[...document.querySelectorAll('.hx-pop button')].find(b => b.textContent.includes('Save changes')).click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.hx-pop .hx-pop-err') && document.querySelector('.hx-pop .hx-pop-err').textContent.includes('SA-HIDE-04')", timeout=10))
        time.sleep(0.25)
        self.assertEqual(len(state["posts"]), 1)
        self.assertEqual(state["posts"][0]["status"], 409)
        self.assertEqual(state["posts"][0]["body"]["revision"], open_rev)
        self.assertEqual(cdp.js("document.querySelector('.hx-pop input.hx-note').value"), "changed note p2")

    # P3: timed refresh pauses whole page while held (preserves open group, ticks, form, draft, focus); ticking syncs label
    def test_p3_refresh_preserves_state_and_tick_sync(self):
        base_url, state, api_req = self._start()
        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)

        cdp.js("[...document.querySelectorAll('.attn-grp')].find(x => x.innerText.includes('snapshot')).querySelector('.attn-gtoggle').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-grp.open .attn-tbl')", timeout=5))
        cdp.js("""(() => {
          const cbs = [...document.querySelectorAll('.attn-grp.open .attn-tick')];
          cbs[0].click();
          cbs[1].click();
        })()""")
        self.assertTrue(cdp.wait_js("document.querySelector('.attn-grp.open .attn-bar-st').textContent.includes('2 ticked')", timeout=5))
        cdp.js("document.querySelector('[data-attn-tick-ack]').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))
        cdp.js("""(() => {
          const inp = document.querySelector('[data-attn-ack-inp]');
          inp.focus();
          inp.value = 'working on ticks';
          inp.dispatchEvent(new Event('input', {bubbles: true}));
        })()""")

        # Mutate unrelated metric and advance timer -> whole page is held (no fetch, cue visible, open group, ticks, draft, focus preserved)
        verdict_before = cdp.js("document.querySelector('.gl-verdict').innerText")
        na_ag = state["view"]["sources"]["ontap:na-sitea-01"]["snap"]["aggrs"][0]
        na_ag["used"] = int(na_ag["size"] * 0.996)
        state["ops_gets"] = 0
        cdp.js("window.__testClock.tick(50)")
        time.sleep(0.35)
        self.assertEqual(state["ops_gets"], 0, "timer fetched /api/ops while Ack form was open")
        self.assertEqual(cdp.js("document.querySelector('.gl-verdict').innerText"), verdict_before)
        held_txt = cdp.js("document.querySelector('.attn-head .attn-held')?.innerText || ''")
        self.assertIn("Page held while the form is open. Refreshes by itself at ", held_txt)
        self.assertTrue(cdp.js("!!document.querySelector('.attn-grp.open .attn-tbl')"), "open group closed while held")
        self.assertEqual(cdp.js("[...document.querySelectorAll('.attn-grp.open .attn-tick')].filter(c => c.checked).length"), 2)
        self.assertEqual(cdp.js("document.querySelector('[data-attn-ack-inp]')?.value"), "working on ticks")
        self.assertTrue(cdp.js("document.activeElement && document.activeElement.hasAttribute('data-attn-ack-inp')"), "input lost focus while held")

        # Untick member 0 while Ack form open -> label updates to 1; tick member 2 -> label updates to 2
        cdp.js("document.querySelectorAll('.attn-grp.open .attn-tick')[0].click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.attn-ack-lbl')?.textContent.includes('1')", timeout=5))
        cdp.js("document.querySelectorAll('.attn-grp.open .attn-tick')[2].click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.attn-ack-lbl')?.textContent.includes('2')", timeout=5))
        names_expected = cdp.js("[...document.querySelectorAll('.attn-grp.open .attn-tbl tbody tr')].filter(r => r.querySelector('.attn-tick').checked).map(r => r.querySelector('.attn-mlink > span:first-child').textContent)")
        self.assertEqual(len(names_expected), 2)

        cdp.js("document.querySelector('[data-attn-ack-save]').click()")
        self._wait_rev(cdp, 1)
        self.assertFalse(cdp.js("!!document.querySelector('.attn-head .attn-held')"), "held cue stayed after Save")
        ops1 = api_req("/portal/api/ops", OPERATOR1)[1]
        acked_names = sorted(c["obj_name"] for c in ops1["causes"] if c.get("ack"))
        self.assertEqual(acked_names, sorted(names_expected))

        # Open Acknowledge ticked on 1 member, then untick last -> form closes
        cdp.js("document.querySelectorAll('.attn-grp.open .attn-tick')[0].click()")
        cdp.js("document.querySelector('[data-attn-tick-ack]').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))
        cdp.js("document.querySelectorAll('.attn-grp.open .attn-tick')[0].click()")
        self.assertTrue(cdp.wait_js("!document.querySelector('[data-attn-ack-inp]')", timeout=5))

    # P4: Being worked shows each acknowledged member with its own person, time, note, Undo + Undo all for shown members
    def test_p4_being_worked_group_per_member_undo(self):
        base_url, state, api_req = self._start()
        st0, ops0 = api_req("/portal/api/ops", OPERATOR1)
        self.assertEqual(st0, 200)
        snaps = [c for c in ops0["causes"] if c.get("group", {}).get("key", "").startswith("snap|")]
        self.assertEqual(len(snaps), 4)
        s1 = next(c for c in snaps if c["obj_name"] == "vol_sitea_snap_1")
        s2 = next(c for c in snaps if c["obj_name"] == "vol_sitea_snap_2")
        st1, r1 = api_req("/portal/api/ops/hide", OPERATOR1, {"op": "ack", "revision": ops0["hx"]["revision"], "keys": [s1["key"]], "note": "op1 note"})
        self.assertEqual(st1, 200)
        st2, r2 = api_req("/portal/api/ops/hide", OPERATOR2, {"op": "ack", "revision": r1["revision"], "keys": [s2["key"]], "note": "op2 note"})
        self.assertEqual(st2, 200)

        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)
        bw_txt = cdp.js("document.querySelector('.attn-bw').innerText")
        for want in ("vol_sitea_snap_1", OPERATOR1, "op1 note", "vol_sitea_snap_2", OPERATOR2, "op2 note", "Undo all"):
            self.assertIn(want, bw_txt)
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-bw-member').length"), 2)
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-bw-member .attn-undo').length"), 2)
        self._assert_fit(cdp, "bw-1280-light", 1280)
        cdp.js("document.querySelector('.attn-bw')?.scrollIntoView({block: 'center'})")
        time.sleep(0.15)
        self._save_shot(cdp, "being-worked-1280-light.png")
        cdp.set_viewport(800, 900)
        cdp.js("document.querySelector('.attn-bw')?.scrollIntoView({block: 'center'})")
        time.sleep(0.15)
        self._assert_fit(cdp, "bw-800-light", 800)
        self._save_shot(cdp, "being-worked-800-light.png")
        cdp.set_viewport(1280, 900)

        # Undo only s1 -> only s1 returns to active; s2 remains with OPERATOR2 and op2 note
        state["posts"].clear()
        cdp.js("[...document.querySelectorAll('.attn-bw-member')].find(r => r.innerText.includes('vol_sitea_snap_1')).querySelector('.attn-undo').click()")
        self._wait_rev(cdp, r2["revision"] + 1)
        self.assertEqual(state["posts"][0]["body"]["keys"], [s1["key"]])
        bw_after = cdp.js("document.querySelector('.attn-bw').innerText")
        self.assertNotIn("vol_sitea_snap_1", bw_after)
        self.assertIn("vol_sitea_snap_2", bw_after)
        self.assertIn(OPERATOR2, bw_after)
        self.assertIn("op2 note", bw_after)

        # Re-ack s1 and click Undo all -> sends only the 2 shown keys
        st3, r3 = api_req("/portal/api/ops/hide", OPERATOR1, {"op": "ack", "revision": r2["revision"] + 1, "keys": [s1["key"]], "note": "op1 again"})
        self.assertEqual(st3, 200)
        cdp.js("window.__viOps.refresh()")
        self._wait_rev(cdp, r3["revision"])
        self.assertTrue(cdp.wait_js("!![...document.querySelectorAll('.attn-bw button')].find(b => b.textContent.trim() === 'Undo all')", timeout=5))
        state["posts"].clear()
        cdp.js("[...document.querySelectorAll('.attn-bw button')].find(b => b.textContent.trim() === 'Undo all').click()")
        self._wait_rev(cdp, r3["revision"] + 1)
        self.assertEqual(sorted(state["posts"][0]["body"]["keys"]), sorted([s1["key"], s2["key"]]))
        self.assertFalse(cdp.js("!!document.querySelector('.attn-bw')"))

    # P5: volume warn roll-up uses the group component; no volume shown twice in same group
    def test_p5_vol_warn_group_and_no_duplicate(self):
        def add_snap_warn(view, fleet, db):
            na = view["sources"]["ontap:na-sitea-01"]["snap"]
            for v in na["volumes"]:
                if v["name"] == "vol_app_lun02":
                    v.update(snap_reserve=10 * 1024 ** 3, snap_used=9 * 1024 ** 3)  # 90% snap warn (P2)
        base_url, state, api_req = self._start(extra_fn=add_snap_warn)
        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)

        # Expand P2 warnings if collapsed
        cdp.js("""(() => {
          const b = [...document.querySelectorAll('.a-foldbtn')].find(x => x.textContent.includes('other warning'));
          if (b && b.getAttribute('aria-expanded') === 'false') b.click();
        })()""")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-grp.vp-roll')", timeout=5))
        info = cdp.js("""(() => {
          const g = document.querySelector('.attn-grp.vp-roll');
          return {
            title: g.querySelector('.attn-grp-title')?.textContent || '',
            cnt: g.querySelector('.attn-cnt')?.textContent || '',
            chips: g.querySelectorAll('.attn-mchip').length,
            hasToggle: !!g.querySelector('.attn-gtoggle'),
            hasAck: !!g.querySelector('.attn-ack'),
            hasHide: !!g.querySelector('.attn-hide'),
          };
        })()""")
        self.assertIn("volumes at or over their warn limit", info["title"])
        self.assertGreaterEqual(info["chips"], 2)
        self.assertTrue(info["hasToggle"] and info["hasAck"] and info["hasHide"])

        # Open the volume warn group
        cdp.js("document.querySelector('.attn-grp.vp-roll .attn-gtoggle').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-grp.vp-roll.open .attn-tbl')", timeout=5))
        open_info = cdp.js("""(() => {
          const g = document.querySelector('.attn-grp.vp-roll.open');
          const names = [...g.querySelectorAll('.attn-mlink > span:first-child')].map(s => s.textContent);
          return {
            names,
            unique: new Set(names).size,
            hasTickAck: !!g.querySelector('[data-attn-tick-ack]'),
            hasTickHide: !!g.querySelector('[data-attn-tick-hide]')
          };
        })()""")
        self.assertEqual(len(open_info["names"]), open_info["unique"], "duplicate volume in warn group: %r" % open_info["names"])
        self.assertIn("vol_app_lun02", open_info["names"])
        self.assertTrue(open_info["hasTickAck"] and open_info["hasTickHide"])
        # vol_app_lun02 snap warn is separate in P2 list, NOT duplicated in vp-roll
        self.assertTrue(cdp.js("[...document.querySelectorAll('.attn-row')].some(r => r.innerText.includes('vol_app_lun02') && r.innerText.toLowerCase().includes('snapshot'))"))
        self._assert_fit(cdp, "volwarn-1280-light", 1280)
        cdp.js("document.querySelector('.attn-grp.vp-roll')?.scrollIntoView({block: 'center'})")
        time.sleep(0.15)
        self._save_shot(cdp, "vol-warn-1280-light.png")
        cdp.set_viewport(800, 900)
        cdp.js("document.querySelector('.attn-grp.vp-roll')?.scrollIntoView({block: 'center'})")
        time.sleep(0.15)
        self._assert_fit(cdp, "volwarn-800-light", 800)
        self._save_shot(cdp, "vol-warn-800-light.png")

        # Acknowledging vol_app_lun02 capacity removes it from vp-roll while leaving snapshot warning open
        cdp.js("""(() => {
          const tr = [...document.querySelectorAll('.attn-grp.vp-roll.open .attn-tbl tbody tr')].find(r => r.innerText.includes('vol_app_lun02'));
          tr.querySelector('.attn-tick').click();
        })()""")
        cdp.js("document.querySelector('.attn-grp.vp-roll.open [data-attn-tick-ack]').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-grp.vp-roll.open [data-attn-ack-save]')", timeout=5))
        cdp.js("document.querySelector('.attn-grp.vp-roll.open [data-attn-ack-save]').click()")
        self._wait_rev(cdp, 1)
        self.assertTrue(cdp.js("[...document.querySelectorAll('.attn-row')].some(r => r.innerText.includes('vol_app_lun02') && r.innerText.toLowerCase().includes('snapshot'))"))
        self.assertNotIn("vol_app_lun02", cdp.js("document.querySelector('.attn-grp.vp-roll')?.innerText || ''"))

    # P6: bulk actions never send more than 100 keys
    def test_p6_bulk_100_key_limit(self):
        def add_101(view, fleet, db):
            na = view["sources"]["ontap:na-sitea-01"]["snap"]
            for n in range(3, 102):  # fixture already has 2 + augmented 2 = 4 -> total 103
                na["volumes"].append({
                    "name": "vol_bulk_%03d" % n, "svm": "svm_sitea_san", "aggr": "aggr2_ssd_a02",
                    "state": "online", "size": 100 * 1024 ** 3, "used": 10 * 1024 ** 3,
                    "snap_reserve": 10 * 1024 ** 3, "snap_used": 12 * 1024 ** 3,
                })
        base_url, state, api_req = self._start(extra_fn=add_101)
        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)

        hdr = cdp.js("""(() => {
          const g = [...document.querySelectorAll('.attn-grp')].find(x => x.innerText.includes('snapshot'));
          return {
            cnt: g.querySelector('.attn-cnt')?.textContent || '',
            txt: g.querySelector('.attn-grp-head')?.innerText || '',
            hasAck: !!g.querySelector('.attn-grp-head .attn-ack'),
            hasHide: !!g.querySelector('.attn-grp-head .attn-hide')
          };
        })()""")
        self.assertGreater(int(hdr["cnt"]), 100)
        self.assertFalse(hdr["hasAck"] or hdr["hasHide"], "bulk buttons should not be offered for >100 members")
        self.assertIn("100 at most at once", hdr["txt"])

        cdp.js("[...document.querySelectorAll('.attn-grp')].find(x => x.innerText.includes('snapshot')).querySelector('.attn-gtoggle').click()")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.attn-grp.open .attn-tick').length > 100", timeout=10))
        cdp.js("""(() => {
          const cbs = [...document.querySelectorAll('.attn-grp.open .attn-tick')];
          for (let i = 0; i < 101; i++) {
            cbs[i].checked = true;
            cbs[i].dispatchEvent(new Event('change', {bubbles: true}));
          }
        })()""")
        bar101 = cdp.js("""(() => ({
          st: document.querySelector('.attn-grp.open .attn-bar-st')?.textContent || '',
          ackDis: !!document.querySelector('[data-attn-tick-ack]')?.disabled,
          hideDis: !!document.querySelector('[data-attn-tick-hide]')?.disabled
        }))()""")
        self.assertIn("100 at most at once", bar101["st"])
        self.assertTrue(bar101["ackDis"] and bar101["hideDis"])

        # Untick 1 -> 100 ticked -> enabled and succeeds
        cdp.js("document.querySelectorAll('.attn-grp.open .attn-tick')[0].click()")
        self.assertTrue(cdp.wait_js("!document.querySelector('[data-attn-tick-ack]').disabled", timeout=5))
        state["posts"].clear()
        cdp.js("document.querySelector('[data-attn-tick-ack]').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-save]')", timeout=5))
        cdp.js("document.querySelector('[data-attn-ack-save]').click()")
        self._wait_rev(cdp, 1)
        self.assertEqual(state["posts"][0]["status"], 200)
        self.assertEqual(len(state["posts"][0]["body"]["keys"]), 100)

    # P7: Hide on a returned (back=true) row sends op="set" with keys and hides it again
    def test_p7_rehide_after_back(self):
        base_url, state, api_req = self._start()
        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)

        self._open_hide_pop_from_row(cdp, "aggr1_ssd_a01")
        cdp.js("""(() => {
          const p = document.querySelector('.hx-pop');
          const r = p.querySelector('select[aria-label="Why"]');
          r.value = 'full'; r.dispatchEvent(new Event('change', {bubbles: true}));
          [...p.querySelectorAll('button')].find(b => b.textContent.includes('Save for the team')).click();
        })()""")
        self._wait_rev(cdp, 1)
        self.assertTrue(cdp.wait_js("!document.body.innerText.includes('aggr1_ssd_a01')", timeout=10))

        # Worsen 97% -> 99.5% so it returns (back=true)
        na_ag = state["view"]["sources"]["ontap:na-sitea-01"]["snap"]["aggrs"][0]
        na_ag["used"] = int(na_ag["size"] * 0.995)
        cdp.js("window.__viOps.refresh()")
        self.assertTrue(cdp.wait_js("[...document.querySelectorAll('.attn-row')].some(r => r.innerText.includes('aggr1_ssd_a01'))", timeout=10))

        self._open_hide_pop_from_row(cdp, "aggr1_ssd_a01")
        self.assertIn("Bring it back if it gets worse", cdp.js("document.querySelector('.hx-pop').innerText"))
        state["posts"].clear()
        cdp.js("""(() => {
          const p = document.querySelector('.hx-pop');
          [...p.querySelectorAll('button')].find(b => b.textContent.includes('Save')).click();
        })()""")
        # the return itself already raised the revision: wait for the save, not for a number
        deadline = time.time() + 10
        while not state["posts"] and time.time() < deadline:
            time.sleep(0.05)
        self.assertTrue(state["posts"], "the second Save never reached the server")
        self.assertEqual(state["posts"][0]["body"]["op"], "set")
        self.assertTrue(state["posts"][0]["body"].get("keys"))
        self.assertTrue(cdp.wait_js("!document.querySelector('.hx-pop') && ![...document.querySelectorAll('.attn-row')].some(r => r.innerText.includes('aggr1_ssd_a01'))", timeout=10))

    # P8: "Change" in Hidden and ignored on copy/host + quiet copies left out of gauge & chain map
    def test_p8_change_copy_host_and_quiet_copies(self):
        base_url, state, api_req = self._start()
        ops0 = api_req("/portal/api/ops", OPERATOR1)[1]
        rev = ops0["hx"]["revision"]
        broken = next(c for c in ops0["causes"] if "broken off" in c["title"])
        lagging = next(c for c in ops0["causes"] if "behind" in c["title"])
        host_c = next(c for c in ops0["causes"] if c["kind"] == "host_load" and c["obj_name"] == "esx01")
        tot_copies_before = len(ops0["netapp"]["snapmirror"])

        # Hide broken-off copy (dated 7d), Ignore lagging copy, Hide busy host
        st1, r1 = api_req("/portal/api/ops/hide", OPERATOR1, {
            "op": "set", "revision": rev, "keys": [broken["key"]],
            "mode": "hide", "reason": "ticket", "note": "", "until": time.strftime("%Y-%m-%d", time.localtime(time.time() + 7 * 86400)), "crit": "stay",
        })
        self.assertEqual(st1, 200)
        st2, r2 = api_req("/portal/api/ops/hide", OPERATOR1, {
            "op": "set", "revision": r1["revision"], "keys": [lagging["key"]],
            "mode": "ignore", "reason": "copy", "note": "", "until": "", "crit": "back",
        })
        self.assertEqual(st2, 200)
        st3, r3 = api_req("/portal/api/ops/hide", OPERATOR1, {
            "op": "set", "revision": r2["revision"], "keys": [host_c["key"]],
            "mode": "hide", "reason": "test", "note": "", "until": "", "crit": "back",
        })
        self.assertEqual(st3, 200)

        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)
        gauge_txt = cdp.js("document.querySelector('[data-gauge=\"copies\"]')?.innerText || ''")
        cmap_txt = cdp.js("document.querySelector('.gl-cmap-copies')?.innerText || ''")
        want_total = tot_copies_before - 2
        self.assertIn("of %d" % want_total, gauge_txt)
        self.assertIn("of %d" % want_total, cmap_txt)
        self.assertNotIn("late", gauge_txt.lower())
        self.assertNotIn("late", cmap_txt.lower())
        self.assertIn("2 broken", cmap_txt.lower())

        # NetApp tab Replication table hides the hidden copy and greys the ignored copy
        cdp.js("document.querySelector('a.gl-tab[data-tab=\"netapp\"]').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-vn-key=\"na:rep\"]')", timeout=10))
        rep_txt = cdp.js("document.querySelector('[data-vn-key=\"na:rep\"]').innerText")
        self.assertNotIn("vol_dr_sql01", rep_txt)
        self.assertTrue(cdp.js("[...document.querySelectorAll('[data-vn-key=\"na:rep\"] tr')].some(tr => tr.innerText.includes('vol_dr_app02') && tr.classList.contains('hx-quiet'))"))

        # Open "Hidden and ignored" sheet and test "Change" on hidden broken copy, ignored copy, and hidden host
        cdp.js("document.querySelector('.hx-chip').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.hx-ghead')", timeout=10))

        for label, is_broken in (("vol_dr_sql01", True), ("vol_dr_app02", False), ("esx01", False)):
            ok = cdp.js("""((lbl) => {
              const row = [...document.querySelectorAll('.gl-sheet .hx-row')].find(r => r.innerText.includes(lbl));
              const btn = row && [...row.querySelectorAll('button')].find(b => b.textContent.includes('Change'));
              if (!btn) return false;
              btn.click();
              return true;
            })(%s)""" % json.dumps(label))
            self.assertTrue(ok, "no Change button for %s" % label)
            self.assertTrue(cdp.wait_js("!!document.querySelector('.hx-pop')", timeout=5))
            ptxt = cdp.js("document.querySelector('.hx-pop').innerText")
            self.assertIn("Bring back", ptxt, "missing Bring back for %s: %r" % (label, ptxt))
            if is_broken:
                self.assertIn("30 days", ptxt)
                self.assertNotIn("No end date", ptxt)
            state["posts"].clear()
            cdp.js("""(() => {
              const p = document.querySelector('.hx-pop');
              const r = p.querySelector('select[aria-label="Why"]');
              r.value = 'other'; r.dispatchEvent(new Event('change', {bubbles: true}));
              const n = p.querySelector('input.hx-note');
              n.value = 'edited'; n.dispatchEvent(new Event('input', {bubbles: true}));
              [...p.querySelectorAll('button')].find(b => b.textContent.includes('Save changes')).click();
            })()""")
            self.assertTrue(cdp.wait_js("!document.querySelector('.hx-pop')", timeout=10))
            self.assertEqual(state["posts"][0]["status"], 200)
            self.assertEqual(state["posts"][0]["body"]["op"], "edit")

    # P9: VM hide text covers locked-VM and old-snapshot problems
    def test_p9_vm_hide_text(self):
        def single_vm_snap(view, fleet, db):
            vc = view["sources"]["vc:vc01.sitea.corp.example.mil"]["snap"]
            # Keep only one VM with snapshots on esx01 so hide_target.kind === "vm"
            vc["vms"] = [v for v in vc["vms"] if v.get("id") != "vm-snap-2"]
            for v in vc["vms"]:
                if v.get("id") == "vm-snap-1":
                    v["snapshots"] = {"count": 1, "oldest_days": 25, "size_gb": 40}
        base_url, state, api_req = self._start(extra_fn=single_vm_snap)
        ops = api_req("/portal/api/ops", OPERATOR1)[1]
        vm_c = next(c for c in ops["causes"] if (c.get("hide_target") or {}).get("kind") == "vm")
        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)
        cdp.js("""(() => {
          const b = [...document.querySelectorAll('.a-foldbtn')].find(x => x.textContent.includes('other warning'));
          if (b && b.getAttribute('aria-expanded') === 'false') b.click();
        })()""")
        self.assertTrue(cdp.wait_js("!![...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes(%s))" % json.dumps(vm_c["title"]), timeout=5))
        self._open_hide_pop_from_row(cdp, vm_c["title"])
        ptxt = cdp.js("document.querySelector('.hx-pop').innerText")
        self.assertIn("locked-VM", ptxt)
        self.assertIn("old-snapshot", ptxt)

    # P10: 800px short row keeps Acknowledge/Hide on same line; long title wraps cleanly; no side scroll; shots
    def test_p10_layout_800px_and_button_states(self):
        def add_long_title(view, fleet, db):
            na = view["sources"]["ontap:na-sitea-01"]["snap"]
            na["volumes"].append({
                "name": "vol_with_an_extremely_long_identifier_for_wrapping_check_at_800px_viewport_width_in_sitea_cluster_zero_one",
                "svm": "svm_sitea_san", "aggr": "aggr2_ssd_a02",
                "state": "online", "size": 100 * 1024 ** 3, "used": 98 * 1024 ** 3,
            })
        base_url, state, api_req = self._start(extra_fn=add_long_title)
        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url, width=1280, height=900)

        # Open snapshot group with ticks for requested screenshots
        cdp.js("[...document.querySelectorAll('.attn-grp')].find(x => x.innerText.includes('snapshot')).querySelector('.attn-gtoggle').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-grp.open .attn-tbl')", timeout=5))
        cdp.js("document.querySelectorAll('.attn-grp.open .attn-tick')[0].click()")
        cdp.js("document.querySelectorAll('.attn-grp.open .attn-tick')[1].click()")
        self._assert_fit(cdp, "p10-1280-light", 1280)
        geom_1280 = cdp.js("""(() => {
          const rows = [...document.querySelectorAll('.attn-row')];
          const shortRow = rows.find(r => r.innerText.includes('esx03 is down'));
          const tr = shortRow.querySelector('.gl-cause-title').getBoundingClientRect();
          const br = shortRow.querySelector('.attn-ack').getBoundingClientRect();
          const rr = shortRow.getBoundingClientRect();
          return {titleTop: tr.top, btnTop: br.top, diff: Math.abs(br.top - tr.top), rowH: rr.height};
        })()""")
        self.assertLess(geom_1280["diff"], 20, "Ack/Hide dropped below short one-line title at 1280px: %r" % geom_1280)
        self.assertLessEqual(geom_1280["rowH"], 68, "short row too tall at 1280px: %r" % geom_1280)
        cdp.js("document.querySelector('.a-attn')?.scrollIntoView({block: 'start'})")
        time.sleep(0.15)
        self._save_shot(cdp, "group-ticks-1280-light.png")

        cdp.set_viewport(800, 950)
        time.sleep(0.2)
        self._assert_fit(cdp, "p10-800-light", 800)
        row_geom = cdp.js("""(() => {
          const rows = [...document.querySelectorAll('.attn-row')];
          const shortRow = rows.find(r => r.innerText.includes('esx03 is down'));
          const tr = shortRow.querySelector('.gl-cause-title').getBoundingClientRect();
          const br = shortRow.querySelector('.attn-ack').getBoundingClientRect();
          const rr = shortRow.getBoundingClientRect();
          return {titleTop: tr.top, btnTop: br.top, diff: Math.abs(br.top - tr.top), rowH: rr.height};
        })()""")
        self.assertLess(row_geom["diff"], 20, "Ack/Hide dropped below short one-line title at 800px: %r" % row_geom)
        self.assertLessEqual(row_geom["rowH"], 68, "short row too tall at 800px: %r" % row_geom)
        cdp.js("document.querySelector('.a-attn')?.scrollIntoView({block: 'start'})")
        time.sleep(0.15)
        self._save_shot(cdp, "group-ticks-800-light.png")

        # Verify disabled button reason is visible as text when nothing is ticked
        cdp.js("""(() => {
          const cbs = [...document.querySelectorAll('.attn-grp.open .attn-tick')];
          cbs.forEach(c => { if (c.checked) c.click(); });
        })()""")
        self.assertTrue(cdp.wait_js("document.querySelector('[data-attn-tick-ack]').disabled", timeout=5))
        self.assertIn("Tick members to act", cdp.js("document.querySelector('.attn-grp.open .attn-bar-st').textContent"))

    # P11: no HTML injection from volume name or ack note containing <b> and quotes
    def test_p11_no_html_injection_volume_and_note(self):
        evil_name = 'vol_sitea_<b>"q"</b>'
        evil_note = 'ticket <b>"CHG-9"</b>'

        def add_evil_vol(view, fleet, db):
            na = view["sources"]["ontap:na-sitea-01"]["snap"]
            na["volumes"].append({
                "name": evil_name, "svm": "svm_sitea_san", "aggr": "aggr2_ssd_a02",
                "state": "online", "size": 100 * 1024 ** 3, "used": 98 * 1024 ** 3,
            })

        base_url, state, api_req = self._start(extra_fn=add_evil_vol)
        ops = api_req("/portal/api/ops", OPERATOR1)[1]
        ec = next(c for c in ops["causes"] if evil_name in c["obj_name"])
        st, _ = api_req("/portal/api/ops/hide", OPERATOR1, {
            "op": "ack", "revision": ops["hx"]["revision"], "keys": [ec["key"]], "note": evil_note,
        })
        self.assertEqual(st, 200)

        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)
        bw_txt = cdp.js("document.querySelector('.attn-bw').innerText")
        self.assertIn(evil_name, bw_txt)
        self.assertIn(evil_note, bw_txt)
        injected = cdp.js("""(() => {
          return [...document.querySelectorAll('.a-attn b, .attn-bw b, .hx-pop b')]
            .map(el => el.textContent)
            .filter(t => t.includes('"q"') || t.includes('"CHG-9"'));
        })()""")
        self.assertEqual(injected, [], "HTML tag injected into DOM: %r" % injected)

    # Q1: one form at a time, held Needs attention list across refresh, cleared member returns server message
    def test_q1_single_form_held_list_and_cleared_member(self):
        base_url, state, api_req = self._start()
        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)

        # Open Ack on problem A (esx03), type draft, then open Ack on problem B (aggr1_ssd_a01) without cancelling A
        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('esx03 is down')).querySelector('.attn-ack').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))
        cdp.js("""(() => {
          const inp = document.querySelector('[data-attn-ack-inp]');
          inp.value = 'note for problem A';
          inp.dispatchEvent(new Event('input', {bubbles: true}));
        })()""")
        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('aggr1_ssd_a01')).querySelector('.attn-ack').click()")
        time.sleep(0.1)
        form_state = cdp.js("""(() => ({
          count: document.querySelectorAll('.attn-ackform').length,
          val: document.querySelector('[data-attn-ack-inp]')?.value ?? null,
          rowText: document.querySelector('.attn-ackform')?.closest('.attn-row')?.innerText || ''
        }))()""")
        self.assertEqual(form_state["count"], 1, "expected only one open Ack form: %r" % form_state)
        self.assertIn("aggr1_ssd_a01", form_state["rowText"])
        self.assertEqual(form_state["val"], "", "note from problem A leaked into problem B: %r" % form_state)

        # Opening Hide while Ack is open closes Ack form so only one form is open
        self._open_hide_pop_from_row(cdp, "aggr1_ssd_a01")
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-ackform').length"), 0, "Ack form stayed open while Hide pop-up opened")
        cdp.js("document.querySelector('.hx-pop .hx-x').click()")
        self.assertTrue(cdp.wait_js("!document.querySelector('.hx-pop')", timeout=5))

        # Open Ack on aggr1_ssd_a01, type draft -> hold cue visible -> timed refresh does NOT fetch (whole page held)
        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('aggr1_ssd_a01')).querySelector('.attn-ack').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))
        cdp.js("""(() => {
          const inp = document.querySelector('[data-attn-ack-inp]');
          inp.value = 'still typing';
          inp.dispatchEvent(new Event('input', {bubbles: true}));
        })()""")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-head .attn-held [data-attn-refresh]')", timeout=5), "missing held cue in Needs attention head")
        held_txt = cdp.js("document.querySelector('.attn-head .attn-held').innerText")
        self.assertRegex(held_txt, r"Page held while the form is open\. Refreshes by itself at \d{2}:\d{2}\.")
        cdp.js("window.scrollTo(0, document.querySelector('.attn-head').getBoundingClientRect().top + window.scrollY - 130)")
        self._assert_fit(cdp, "q1-held-1280", 1280)
        cdp.set_viewport(800, 900)
        time.sleep(0.1)
        cdp.js("window.scrollTo(0, document.querySelector('.attn-head').getBoundingClientRect().top + window.scrollY - 130)")
        self._assert_fit(cdp, "q1-held-800", 800)
        cdp.set_viewport(1280, 900)

        verdict_before = cdp.js("document.querySelector('.gl-verdict-sub').innerText")
        ops0 = api_req("/portal/api/ops", OPERATOR2)[1]
        esx = next(c for c in ops0["causes"] if c["obj_name"] == "esx03")
        st_w, res_w = api_req("/portal/api/ops/hide", OPERATOR2, {
            "op": "ack", "revision": ops0["hx"]["revision"], "keys": [esx["key"]], "note": "op2 took esx03",
        })
        self.assertEqual(st_w, 200)
        state["ops_gets"] = 0
        cdp.js("window.__testClock.tick(50)")
        time.sleep(0.25)
        self.assertEqual(state["ops_gets"], 0, "timer fetched /api/ops while form open")
        self.assertEqual(cdp.js("document.querySelector('.gl-verdict-sub').innerText"), verdict_before)
        self.assertTrue(cdp.js("[...document.querySelectorAll('.attn-row')].some(r => r.innerText.includes('esx03 is down'))"), "Needs attention re-rendered while held")
        self.assertEqual(cdp.js("document.querySelector('[data-attn-ack-inp]')?.value"), "still typing")
        self.assertTrue(cdp.js("!!document.querySelector('.attn-head .attn-held')"))

        # Cancel closes the form, clears hold cue, and the next timer tick fetches newest data
        cdp.js("document.querySelector('[data-attn-ack-cancel]').click()")
        self.assertTrue(cdp.wait_js("!document.querySelector('.attn-head .attn-held')", timeout=5))
        cdp.js("window.__testClock.tick(50)")
        self._wait_rev(cdp, res_w["revision"])
        self.assertIn("1 being worked", cdp.js("document.querySelector('.gl-verdict-sub').innerText"))
        self.assertFalse(cdp.js("[...document.querySelectorAll('.attn-row')].some(r => r.innerText.includes('esx03 is down'))"), "closing form and ticking timer did not show newest data")
        self.assertIn("esx03", cdp.js("document.querySelector('.attn-bw').innerText"))

        # Ticking a member holds the whole page; Refresh now clears hold/ticks and renders newest data
        cdp.js("[...document.querySelectorAll('.attn-grp')].find(x => x.innerText.includes('snapshot')).querySelector('.attn-gtoggle').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-grp.open .attn-tick')", timeout=5))
        cdp.js("document.querySelector('.attn-grp.open .attn-tick').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-head .attn-held [data-attn-refresh]')", timeout=5))
        tick_held_txt = cdp.js("document.querySelector('.attn-head .attn-held').innerText")
        self.assertRegex(tick_held_txt, r"Page held while members are ticked\. Refreshes by itself at \d{2}:\d{2}\.")
        na_ag = state["view"]["sources"]["ontap:na-sitea-01"]["snap"]["aggrs"][0]
        orig_used = na_ag["used"]
        na_ag["used"] = int(na_ag["size"] * 0.992)
        state["ops_gets"] = 0
        cdp.js("window.__testClock.tick(50)")
        time.sleep(0.25)
        self.assertEqual(state["ops_gets"], 0, "timer fetched /api/ops while member was ticked")
        self.assertTrue(cdp.js("document.querySelectorAll('.attn-grp.open .attn-tick:checked').length === 1"))
        cdp.js("document.querySelector('[data-attn-refresh]').click()")
        self.assertTrue(cdp.wait_js("!document.querySelector('.attn-head .attn-held') && document.querySelectorAll('.attn-grp.open .attn-tick:checked').length === 0", timeout=10))
        na_ag["used"] = orig_used
        cdp.js("window.__viOps.refresh()")
        time.sleep(0.2)

        # Member clears on server while Ack form is open -> timer does not fetch -> send shows server message (404 SA-HIDE-13), never silent success
        cdp.js("""(() => {
          const tr = [...document.querySelectorAll('.attn-grp.open .attn-tbl tbody tr')].find(r => r.innerText.includes('vol_sitea_snap_1'));
          tr.querySelector('.attn-tick').click();
        })()""")
        cdp.js("document.querySelector('[data-attn-tick-ack]').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))
        for v in state["view"]["sources"]["ontap:na-sitea-01"]["snap"]["volumes"]:
            if v["name"] == "vol_sitea_snap_1":
                v["snap_used"] = 1 * 1024 ** 3  # clears snapshot problem
        state["ops_gets"] = 0
        cdp.js("window.__testClock.tick(50)")
        time.sleep(0.25)
        self.assertEqual(state["ops_gets"], 0)
        state["posts"].clear()
        cdp.console_errors.clear()
        cdp.js("document.querySelector('[data-attn-ack-save]').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.attn-ack-err') && document.querySelector('.attn-ack-err').textContent.includes('SA-HIDE-13')", timeout=10))
        self.assertEqual(state["posts"][0]["status"], 404)
        self.assertFalse(cdp.js("!!document.querySelector('.vp-undo:not([hidden])')"), "must not show success/Undo on 404")
        self._assert_fit(cdp, "q1-404-1280", 1280, allow_404=True)
        cdp.set_viewport(800, 900)
        time.sleep(0.1)
        self._assert_fit(cdp, "q1-404-800", 800, allow_404=True)

    # Q2: 409 conflict on Ack, Hide, bulk Ack, and Undo closes form, loads newest data, shows one line notice, no retry
    def test_q2_conflict_409_closes_form_reloads_and_shows_notice(self):
        base_url, state, api_req = self._start()
        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)
        want_msg = "The list changed. Check it and try again."

        def bump_rev(use_timer_held=False):
            ops = api_req("/portal/api/ops", OPERATOR2)[1]
            target = next(c for c in ops["causes"] if c["obj_name"] == "esx03")
            cur_rev = ops["hx"]["revision"]
            if target.get("ack"):
                st_w, res_w = api_req("/portal/api/ops/hide", OPERATOR2, {
                    "op": "unack", "revision": cur_rev, "keys": [target["key"]],
                })
            else:
                st_w, res_w = api_req("/portal/api/ops/hide", OPERATOR2, {
                    "op": "ack", "revision": cur_rev, "keys": [target["key"]], "note": "op2-" + str(cur_rev),
                })
            self.assertEqual(st_w, 200)
            if use_timer_held:
                state["ops_gets"] = 0
                cdp.js("window.__testClock.tick(50)")
                time.sleep(0.25)
                self.assertEqual(state["ops_gets"], 0)
            return res_w["revision"]

        # (a) Row Ack
        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('aggr1_ssd_a01')).querySelector('.attn-ack').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))
        r1 = bump_rev(use_timer_held=True)
        state["posts"].clear()
        cdp.console_errors.clear()
        cdp.js("document.querySelector('[data-attn-ack-save]').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-head .attn-notice')", timeout=10))
        self._wait_rev(cdp, r1)
        time.sleep(0.15)
        self.assertEqual(len(state["posts"]), 1)
        self.assertEqual(state["posts"][0]["status"], 409)
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-ackform').length"), 0)
        self.assertIn(want_msg, cdp.js("document.querySelector('.attn-head .attn-notice').innerText"))
        self.assertFalse(cdp.js("[...document.querySelectorAll('.attn-row')].some(r => r.innerText.includes('esx03 is down'))"))
        self._assert_fit(cdp, "q2-row-1280", 1280, allow_409=True)
        cdp.set_viewport(800, 900)
        time.sleep(0.1)
        self._assert_fit(cdp, "q2-row-800", 800, allow_409=True)
        cdp.set_viewport(1280, 900)
        time.sleep(0.2)

        # (b) Hide pop-up from Needs attention
        self._open_hide_pop_from_row(cdp, "aggr1_ssd_a01")
        cdp.js("""(() => {
          const p = document.querySelector('.hx-pop');
          const r = p.querySelector('select[aria-label="Why"]');
          r.value = 'full'; r.dispatchEvent(new Event('change', {bubbles: true}));
        })()""")
        r2 = bump_rev(use_timer_held=True)
        state["posts"].clear()
        cdp.console_errors.clear()
        cdp.js("[...document.querySelectorAll('.hx-pop button')].find(b => b.textContent.includes('Save for the team')).click()")
        self.assertTrue(cdp.wait_js("!document.querySelector('.hx-pop') && !!document.querySelector('.attn-head .attn-notice')", timeout=10))
        self._wait_rev(cdp, r2)
        time.sleep(0.15)
        self.assertEqual(len(state["posts"]), 1)
        self.assertEqual(state["posts"][0]["status"], 409)
        self.assertIn(want_msg, cdp.js("document.querySelector('.attn-head .attn-notice').innerText"))

        # (c) Bulk Ack (2 ticked members in snapshot group)
        cdp.js("[...document.querySelectorAll('.attn-grp')].find(x => x.innerText.includes('snapshot')).querySelector('.attn-gtoggle').click()")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.attn-grp.open .attn-tick').length >= 2", timeout=5))
        cdp.js("document.querySelectorAll('.attn-grp.open .attn-tick')[0].click(); document.querySelectorAll('.attn-grp.open .attn-tick')[1].click();")
        cdp.js("document.querySelector('[data-attn-tick-ack]').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))
        r3 = bump_rev(use_timer_held=True)
        state["posts"].clear()
        cdp.console_errors.clear()
        cdp.js("document.querySelector('[data-attn-ack-save]').click()")
        self.assertTrue(cdp.wait_js("!document.querySelector('.attn-ackform') && !!document.querySelector('.attn-head .attn-notice')", timeout=10))
        self._wait_rev(cdp, r3)
        time.sleep(0.15)
        self.assertEqual(len(state["posts"]), 1)
        self.assertEqual(state["posts"][0]["status"], 409)
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-grp.open .attn-tick:checked').length"), 0)
        self.assertIn(want_msg, cdp.js("document.querySelector('.attn-head .attn-notice').innerText"))

        # (d) Undo in Being worked
        ops_u = api_req("/portal/api/ops", OPERATOR1)[1]
        ag = next(c for c in ops_u["causes"] if c["obj_name"] == "aggr1_ssd_a01")
        st_a, res_a = api_req("/portal/api/ops/hide", OPERATOR1, {
            "op": "ack", "revision": ops_u["hx"]["revision"], "keys": [ag["key"]], "note": "mine",
        })
        self.assertEqual(st_a, 200)
        cdp.js("window.__viOps.refresh()")
        self._wait_rev(cdp, res_a["revision"])
        bump_rev(use_timer_held=False)
        state["posts"].clear()
        cdp.console_errors.clear()
        cdp.js("document.querySelector('.attn-bw-row .attn-undo').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-head .attn-notice')", timeout=10))
        time.sleep(0.25)
        self.assertEqual(len(state["posts"]), 1)
        self.assertEqual(state["posts"][0]["status"], 409)
        self.assertIn(want_msg, cdp.js("document.querySelector('.attn-head .attn-notice').innerText"))
        self._assert_fit(cdp, "q2-undo-1280", 1280, allow_409=True)
        cdp.set_viewport(800, 900)
        time.sleep(0.1)
        self._assert_fit(cdp, "q2-undo-800", 800, allow_409=True)

    # Q3: Acknowledge reply with skipped > 0 reports holder names as text, never HTML
    def test_q3_ack_confirmation_reports_skipped_as_plain_text(self):
        evil_user = 'OP<b>"X"</b>'
        base_url, state, api_req = self._start(extra_admins=[evil_user])
        ops0 = api_req("/portal/api/ops", OPERATOR1)[1]
        snaps = [c for c in ops0["causes"] if c.get("group", {}).get("key", "").startswith("snap|")]
        self.assertGreaterEqual(len(snaps), 3)
        s1 = next(c for c in snaps if c["obj_name"] == "vol_sitea_snap_1")
        s2 = next(c for c in snaps if c["obj_name"] == "vol_sitea_snap_2")
        s3 = next(c for c in snaps if c["obj_name"] not in ("vol_sitea_snap_1", "vol_sitea_snap_2"))

        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)
        cdp.js("[...document.querySelectorAll('.attn-grp')].find(x => x.innerText.includes('snapshot')).querySelector('.attn-gtoggle').click()")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.attn-grp.open .attn-tick').length >= 3", timeout=5))
        for nm in (s1["obj_name"], s2["obj_name"], s3["obj_name"]):
            cdp.js("""((n) => {
              const tr = [...document.querySelectorAll('.attn-grp.open .attn-tbl tbody tr')].find(r => r.innerText.includes(n));
              tr.querySelector('.attn-tick').click();
            })(%s)""" % json.dumps(nm))
        cdp.js("document.querySelector('[data-attn-tick-ack]').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))

        # evil_user takes s1 while OPERATOR1's form is open
        st_e, res_e = api_req("/portal/api/ops/hide", evil_user, {
            "op": "ack", "revision": ops0["hx"]["revision"], "keys": [s1["key"]], "note": "first",
        })
        self.assertEqual(st_e, 200)
        # Stamp the live revision on OPERATOR1's POST so real ops_hide.py returns changed=2, skipped=1, skipped_by=[evil_user]
        state["stamp_live_rev"] = res_e["revision"]
        cdp.js("document.querySelector('[data-attn-ack-save]').click()")
        self._wait_rev(cdp, res_e["revision"] + 1)
        want = "2 acknowledged. 1 already being worked by " + evil_user + "."
        self.assertTrue(cdp.wait_js("!document.querySelector('.vp-undo').hidden && document.querySelector('.vp-undo').innerText.includes(%s)" % json.dumps(want), timeout=5),
                        "expected skipped confirmation %r, got %r" % (want, cdp.js("document.querySelector('.vp-undo')?.innerText || ''")))
        self.assertEqual(cdp.js("document.querySelectorAll('.vp-undo b').length"), 0, "skipped_by injected HTML into .vp-undo")
        self._assert_fit(cdp, "q3-partial-1280", 1280)

        # All skipped: changed=0, skipped=1, undo_id="" -> toast shows message as text, prior Undo remains
        ops_now = api_req("/portal/api/ops", evil_user)[1]
        ag = next(c for c in ops_now["causes"] if c["obj_name"] == "aggr1_ssd_a01")
        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('aggr1_ssd_a01')).querySelector('.attn-ack').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))
        st_e2, res_e2 = api_req("/portal/api/ops/hide", evil_user, {
            "op": "ack", "revision": ops_now["hx"]["revision"], "keys": [ag["key"]], "note": "held",
        })
        self.assertEqual(st_e2, 200)
        state["stamp_live_rev"] = res_e2["revision"]
        cdp.js("document.querySelector('[data-attn-ack-save]').click()")
        want_zero = "0 acknowledged. 1 already being worked by " + evil_user + "."
        self.assertTrue(cdp.wait_js("[...document.querySelectorAll('.gl-toast')].some(t => t.innerText.includes(%s))" % json.dumps(want_zero), timeout=5),
                        "expected all-skipped toast %r, got %r" % (want_zero, cdp.js("[...document.querySelectorAll('.gl-toast')].map(t => t.innerText)")))
        self.assertEqual(cdp.js("document.querySelectorAll('.gl-toast b').length"), 0, "skipped_by injected HTML into .gl-toast")
        self.assertFalse(cdp.js("document.querySelector('.vp-undo').hidden"), "prior Undo should stay visible when changed=0")
        cdp.set_viewport(800, 900)
        time.sleep(0.1)
        self._assert_fit(cdp, "q3-zero-800", 800)

    # Q4: full aggregate problem row (P1 and P2) lists all member volumes that are crit or at/over warn limit
    def test_q4_full_aggregate_lists_crit_and_warn_member_volumes(self):
        def add_warn_on_p1_and_p2_aggr(view, fleet, db):
            na = view["sources"]["ontap:na-sitea-01"]["snap"]
            # Add a warn volume under P1 aggr1_ssd_a01 (97.4%)
            na["volumes"].append({
                "name": "vol_sitea_warn_on_p1", "svm": "svm_sitea_san", "aggr": "aggr1_ssd_a01",
                "state": "online", "size": 100 * 1024 ** 3, "used": 87 * 1024 ** 3,
            })
            # Push aggr2_ssd_a02 into warn (87% -> P2 aggregate absorbing vol_app_lun02 at 88.3%)
            for a in na["aggrs"]:
                if a["name"] == "aggr2_ssd_a02":
                    a["used"] = int(a["size"] * 0.87)
        base_url, state, api_req = self._start(extra_fn=add_warn_on_p1_and_p2_aggr)
        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)

        # P1 aggregate closed row shows "3 volumes" (2 crit + 1 warn) and no member table yet
        p1_txt = cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('aggr1_ssd_a01')).innerText")
        self.assertIn("3 volumes", p1_txt)
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-aggr-tbl').length"), 0)

        # Open P1 aggregate member table -> lists both crit volumes and the warn volume
        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('aggr1_ssd_a01')).querySelector('.attn-vchip-btn').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-aggr-tbl')", timeout=5))
        p1_tbl = cdp.js("document.querySelector('.attn-aggr-tbl').innerText")
        for vn in ("vol_prod_sql01", "vol_file_shares", "vol_sitea_warn_on_p1"):
            self.assertIn(vn, p1_tbl)
        self._assert_fit(cdp, "q4-p1-1280", 1280)
        cdp.set_viewport(800, 900)
        time.sleep(0.1)
        self._assert_fit(cdp, "q4-p1-800", 800)
        cdp.set_viewport(1280, 900)

        # Expand P2 warnings -> P2 aggr2_ssd_a02 closed row shows "1 volume", opens table with vol_app_lun02
        cdp.js("""(() => {
          const b = [...document.querySelectorAll('.a-foldbtn')].find(x => x.textContent.includes('other warning'));
          if (b && b.getAttribute('aria-expanded') === 'false') b.click();
        })()""")
        self.assertTrue(cdp.wait_js("[...document.querySelectorAll('.attn-row')].some(r => r.innerText.includes('aggr2_ssd_a02'))", timeout=5))
        p2_txt = cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('aggr2_ssd_a02')).innerText")
        self.assertIn("1 volume", p2_txt)
        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('aggr2_ssd_a02')).querySelector('.attn-vchip-btn').click()")
        self.assertTrue(cdp.wait_js("!![...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('aggr2_ssd_a02'))?.querySelector('.attn-aggr-tbl')", timeout=5))
        p2_tbl = cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('aggr2_ssd_a02')).querySelector('.attn-aggr-tbl').innerText")
        self.assertIn("vol_app_lun02", p2_tbl)
        self._assert_fit(cdp, "q4-p2-1280", 1280)
        cdp.set_viewport(800, 900)
        time.sleep(0.1)
        self._assert_fit(cdp, "q4-p2-800", 800)
        cdp.set_viewport(1280, 900)

        # Detail sheet for P2 aggregate also lists vol_app_lun02
        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('aggr2_ssd_a02')).querySelector('.gl-cause').click()")
        self.assertTrue(cdp.wait_js("!document.querySelector('.gl-sheet').hidden && document.querySelector('.gl-sheet').innerText.includes('vol_app_lun02')", timeout=5))

    # Q5: "Bring back N" in Hidden and ignored > Objects uses live ticks at click time (not stale closure)
    def test_q5_hidden_objects_bring_back_uses_current_ticks(self):
        base_url, state, api_req = self._start()
        ops0 = api_req("/portal/api/ops", OPERATOR1)[1]
        rev = ops0["hx"]["revision"]
        snaps = [x for x in ops0["causes"] if (x.get("hide_target") or {}).get("kind") == "snap"]
        self.assertGreaterEqual(len(snaps), 3)
        nm_a, nm_b, nm_c = snaps[0]["obj_name"], snaps[1]["obj_name"], snaps[2]["obj_name"]
        st_s, res_s = api_req("/portal/api/ops/hide", OPERATOR1, {
            "op": "set", "revision": rev, "items": [snaps[0]["hide_target"], snaps[1]["hide_target"], snaps[2]["hide_target"]],
            "mode": "ignore", "reason": "test", "note": "", "until": "", "crit": "back",
        })
        self.assertEqual(st_s, 200)
        st_h, hdoc = api_req("/portal/api/ops/hide", OPERATOR1)
        self.assertEqual(st_h, 200)
        id_by_name = {e["name"]: e["id"] for e in hdoc["entries"]}

        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)
        cdp.js("document.querySelector('.hx-chip').click()")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.gl-sheet .hx-row').length === 3", timeout=10))

        def set_tick(name, checked):
            ok = cdp.js("""((nm, ch) => {
              const row = [...document.querySelectorAll('.gl-sheet .hx-row')].find(r => r.innerText.includes(nm));
              const cb = row && row.querySelector('input[type="checkbox"]');
              if (!cb) return false;
              if (cb.checked !== ch) cb.click();
              return true;
            })(%s, %s)""" % (json.dumps(name), "true" if checked else "false"))
            self.assertTrue(ok, "no checkbox for %s" % name)

        set_tick(nm_a, True)
        self.assertTrue(cdp.wait_js("document.querySelector('[data-vn-key=\"hx:otick\"]')?.innerText.includes('Bring back 1')", timeout=5))
        set_tick(nm_b, True)
        self.assertTrue(cdp.wait_js("document.querySelector('[data-vn-key=\"hx:otick\"]')?.innerText.includes('Bring back 2')", timeout=5))
        set_tick(nm_a, False)
        set_tick(nm_c, True)
        self.assertTrue(cdp.wait_js("document.querySelector('[data-vn-key=\"hx:otick\"]')?.innerText.includes('Bring back 2')", timeout=5))
        self._assert_fit(cdp, "q5-tickbar-1280", 1280)
        cdp.set_viewport(800, 900)
        time.sleep(0.1)
        self._assert_fit(cdp, "q5-tickbar-800", 800)
        cdp.set_viewport(1280, 900)

        state["posts"].clear()
        cdp.js("[...document.querySelectorAll('[data-vn-key=\"hx:otick\"] button')].find(b => b.textContent.includes('Bring back')).click()")
        self._wait_rev(cdp, res_s["revision"] + 1)
        self.assertEqual(state["posts"][0]["body"]["op"], "remove")
        sent_ids = sorted(state["posts"][0]["body"]["ids"])
        want_ids = sorted([id_by_name[nm_b], id_by_name[nm_c]])
        self.assertEqual(sent_ids, want_ids, "Bring back sent stale tick list: %r != %r" % (sent_ids, want_ids))
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.gl-sheet .hx-row').length === 1", timeout=10))
        self.assertIn(nm_a, cdp.js("document.querySelector('.gl-sheet').innerText"))

        # Verify Rules tab "Not this one (N)" / "Hide objects" toggle works repeatedly (fixed openCov closure)
        st_r, res_r = api_req("/portal/api/ops/hide", OPERATOR1, {
            "op": "add_rule", "revision": res_s["revision"] + 1,
            "scope": "svm", "what": "vol", "value": "svm_sitea_san",
            "mode": "ignore", "reason": "test", "note": "", "until": "", "crit": "back",
        })
        self.assertEqual(st_r, 200)
        cdp.js("window.__viOps.refresh()")
        self._wait_rev(cdp, res_r["revision"])
        cdp.js("document.querySelector('[data-hx-tab=\"rules\"]').click()")
        self.assertTrue(cdp.wait_js("!![...document.querySelectorAll('.hx-rule button')].find(b => b.textContent.includes('Not this one'))", timeout=10))
        cdp.js("[...document.querySelectorAll('.hx-rule button')].find(b => b.textContent.includes('Not this one')).click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.hx-rule-cov')", timeout=5))
        cdp.js("[...document.querySelectorAll('.hx-rule button')].find(b => b.textContent.includes('Hide objects')).click()")
        self.assertTrue(cdp.wait_js("!document.querySelector('.hx-rule-cov')", timeout=5))

    # Q6: Change/Edit on a returned (back=true) entry posts op="set" with current baseline & warning line
    def test_q6_returned_entry_change_sends_new_hide_not_stale_edit(self):
        base_url, state, api_req = self._start()
        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)

        # Hide aggr1_ssd_a01 (97.4%) with crit="back"
        self._open_hide_pop_from_row(cdp, "aggr1_ssd_a01")
        cdp.js("""(() => {
          const p = document.querySelector('.hx-pop');
          const r = p.querySelector('select[aria-label="Why"]');
          r.value = 'full'; r.dispatchEvent(new Event('change', {bubbles: true}));
          [...p.querySelectorAll('button')].find(b => b.textContent.includes('Save for the team')).click();
        })()""")
        self._wait_rev(cdp, 1)
        self.assertTrue(cdp.wait_js("!document.body.innerText.includes('aggr1_ssd_a01')", timeout=10))

        # Worsen 97.4% -> 99.5% so it returns (back=true)
        na_ag = state["view"]["sources"]["ontap:na-sitea-01"]["snap"]["aggrs"][0]
        na_ag["used"] = int(na_ag["size"] * 0.995)
        cdp.js("window.__viOps.refresh()")
        self.assertTrue(cdp.wait_js("[...document.querySelectorAll('.attn-row')].some(r => r.innerText.includes('aggr1_ssd_a01'))", timeout=10))

        # Open Change from Hidden and ignored > Objects
        cdp.js("document.querySelector('.hx-chip').click()")
        self.assertTrue(cdp.wait_js("!![...document.querySelectorAll('.gl-sheet .hx-row')].find(r => r.innerText.includes('aggr1_ssd_a01'))", timeout=10))
        cdp.js("[...document.querySelectorAll('.gl-sheet .hx-row')].find(r => r.innerText.includes('aggr1_ssd_a01')).querySelector('button[data-hx-open]').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.hx-pop')", timeout=5))
        pop_txt = cdp.js("document.querySelector('.hx-pop').innerText")
        self.assertIn("It turned critical, so it is back on the page and counted.", pop_txt)
        self.assertIn("Bring it back if it gets worse", pop_txt)
        self.assertIn("Back by itself if it gets worse.", pop_txt)
        self._assert_fit(cdp, "q6-sheet-pop-1280", 1280)
        state["posts"].clear()
        cdp.js("[...document.querySelectorAll('.hx-pop button')].find(b => b.textContent.includes('Save')).click()")
        # The return to the page was saved as revision 2 by the read above; this Save makes revision 3.
        self._wait_rev(cdp, 3)
        self.assertEqual(state["posts"][0]["status"], 200)
        self.assertEqual(state["posts"][0]["body"]["op"], "set", "returned entry Change posted edit instead of set: %r" % state["posts"][0]["body"])
        self.assertTrue(state["posts"][0]["body"].get("keys"))
        self.assertTrue(cdp.wait_js("!document.querySelector('.hx-pop') && ![...document.querySelectorAll('.attn-row')].some(r => r.innerText.includes('aggr1_ssd_a01'))", timeout=10))

        # Baseline moved to 99.5%, so +0.4% (99.9%) stays hidden (proves op="set" captured new baseline).
        cdp.js("history.back()")
        self.assertTrue(cdp.wait_js("document.querySelector('.gl-sheet').hidden", timeout=5))
        na_ag["used"] = int(na_ag["size"] * 0.999)
        cdp.js("window.__viOps.refresh()")
        time.sleep(0.3)
        self.assertFalse(cdp.js("[...document.querySelectorAll('.attn-row')].some(r => r.innerText.includes('aggr1_ssd_a01'))"), "99.9% should stay hidden under new 99.5% baseline")

        # Restore aggr1_ssd_a01, hide at 97.4%, worsen to 99.5% -> Back: critical in #netapp sends op="set"
        h_now = api_req("/portal/api/ops/hide", OPERATOR1)[1]
        ag_entry_id = next(e["id"] for e in h_now["entries"] if e["name"] == "aggr1_ssd_a01")
        st_rm, res_rm = api_req("/portal/api/ops/hide", OPERATOR1, {"op": "remove", "revision": h_now["revision"], "ids": [ag_entry_id]})
        self.assertEqual(st_rm, 200)
        na_ag["used"] = int(na_ag["size"] * 0.974)
        cdp.js("window.__viOps.refresh()")
        self._wait_rev(cdp, res_rm["revision"])
        ops_r = api_req("/portal/api/ops", OPERATOR1)[1]
        ag_c = next(c for c in ops_r["causes"] if c["obj_name"] == "aggr1_ssd_a01")
        st_h2, res_h2 = api_req("/portal/api/ops/hide", OPERATOR1, {
            "op": "set", "revision": ops_r["hx"]["revision"], "keys": [ag_c["key"]],
            "mode": "hide", "reason": "full", "note": "", "until": "", "crit": "back",
        })
        self.assertEqual(st_h2, 200)
        na_ag["used"] = int(na_ag["size"] * 0.995)
        cdp.js("window.__viOps.refresh()")
        self.assertTrue(cdp.wait_js("[...document.querySelectorAll('.attn-row')].some(r => r.innerText.includes('aggr1_ssd_a01'))", timeout=10))
        rev_before_na = api_req("/portal/api/ops", OPERATOR1)[1]["hx"]["revision"]
        cdp.js("window.__viOps.refresh()")
        self._wait_rev(cdp, rev_before_na)
        cdp.js("document.querySelector('a.gl-tab[data-tab=\"netapp\"]').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-hx-open^=\"aggr|\"].hx-state-btn')", timeout=10))
        cdp.js("document.querySelector('[data-hx-open^=\"aggr|\"].hx-state-btn').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.hx-pop')", timeout=5))
        self.assertIn("Bring it back if it gets worse", cdp.js("document.querySelector('.hx-pop').innerText"))
        state["posts"].clear()
        cdp.js("[...document.querySelectorAll('.hx-pop button')].find(b => b.textContent.includes('Save')).click()")
        self._wait_rev(cdp, rev_before_na + 1)
        self.assertEqual(state["posts"][0]["body"]["op"], "set", "NetApp table Back: critical posted edit instead of set: %r" % state["posts"][0]["body"])
        cdp.set_viewport(800, 900)
        time.sleep(0.1)
        self._assert_fit(cdp, "q6-netapp-800", 800)

    # H1 (1): Full page held while form open or member ticked; Refresh now drops work and fetches new data
    def test_h1_full_page_held_on_form_and_tick(self):
        base_url, state, api_req = self._start()
        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)

        # (a) Held while Ack form is open
        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('aggr1_ssd_a01')).querySelector('.attn-ack').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))
        cue_form = cdp.js("document.querySelector('.attn-head .attn-held-txt')?.textContent || ''")
        self.assertRegex(cue_form, r"^Page held while the form is open\. Refreshes by itself at \d{2}:\d{2}\.$")
        # the head says so too: the cue above the list is out of view on the other tabs
        self.assertEqual(cdp.js("document.querySelector('.gl-read-slot .gl-live').textContent.trim()"), "held")
        self.assertTrue(cdp.js("document.querySelector('.gl-read-slot .gl-live').classList.contains('paused')"))
        self.assertRegex(cdp.js("document.querySelector('.gl-read-slot .gl-live').title"), r"Refreshes by itself at \d{2}:\d{2}\.$")
        cdp.js("window.scrollTo(0, document.querySelector('.attn-head').getBoundingClientRect().top + window.scrollY - 130)")
        self._assert_fit(cdp, "h1-form-1280", 1280)
        cdp.set_viewport(800, 900)
        time.sleep(0.1)
        cdp.js("window.scrollTo(0, document.querySelector('.attn-head').getBoundingClientRect().top + window.scrollY - 130)")
        self._assert_fit(cdp, "h1-form-800", 800)
        cdp.set_viewport(1280, 900)

        verdict_before = cdp.js("document.querySelector('.gl-verdict-sub').innerText")
        centers_before = cdp.js("document.querySelector('.a-centers').innerText")
        ops0 = api_req("/portal/api/ops", OPERATOR2)[1]
        esx = next(c for c in ops0["causes"] if c["obj_name"] == "esx03")
        st_w, res_w = api_req("/portal/api/ops/hide", OPERATOR2, {
            "op": "ack", "revision": ops0["hx"]["revision"], "keys": [esx["key"]], "note": "op2",
        })
        self.assertEqual(st_w, 200)
        state["ops_gets"] = 0
        cdp.js("window.__testClock.tick(50)")
        time.sleep(0.25)
        self.assertEqual(state["ops_gets"], 0, "timer fetched /api/ops while Ack form was open")
        self.assertEqual(cdp.js("document.querySelector('.gl-verdict-sub').innerText"), verdict_before)
        self.assertEqual(cdp.js("document.querySelector('.a-centers').innerText"), centers_before)
        self.assertTrue(cdp.js("[...document.querySelectorAll('.attn-row')].some(r => r.innerText.includes('esx03 is down'))"))

        cdp.js("document.querySelector('[data-attn-refresh]').click()")
        self._wait_rev(cdp, res_w["revision"])
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-ackform').length"), 0)
        self.assertFalse(cdp.js("!!document.querySelector('.attn-head .attn-held')"))
        self.assertIn("1 being worked", cdp.js("document.querySelector('.gl-verdict-sub').innerText"))
        self.assertNotEqual(cdp.js("document.querySelector('.a-centers').innerText"), centers_before)
        self.assertRegex(cdp.js("document.querySelector('.gl-read-slot .gl-live').textContent.trim()"), r"^every \d+ s$")
        self.assertFalse(cdp.js("document.querySelector('.gl-read-slot .gl-live').classList.contains('paused')"))
        self.assertFalse(cdp.js("[...document.querySelectorAll('.attn-row')].some(r => r.innerText.includes('esx03 is down'))"))

        # (b) Held while one member is ticked
        cdp.js("[...document.querySelectorAll('.attn-grp')].find(x => x.innerText.includes('snapshot')).querySelector('.attn-gtoggle').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-grp.open .attn-tick')", timeout=5))
        cdp.js("document.querySelector('.attn-grp.open .attn-tick').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-head .attn-held')", timeout=5))
        cue_tick = cdp.js("document.querySelector('.attn-head .attn-held-txt')?.textContent || ''")
        self.assertRegex(cue_tick, r"^Page held while members are ticked\. Refreshes by itself at \d{2}:\d{2}\.$")
        self.assertEqual(cdp.js("document.querySelector('.gl-read-slot .gl-live').textContent.trim()"), "held")
        cdp.js("window.scrollTo(0, document.querySelector('.attn-head').getBoundingClientRect().top + window.scrollY - 130)")
        self._assert_fit(cdp, "h1-tick-1280", 1280)
        cdp.set_viewport(800, 900)
        time.sleep(0.1)
        cdp.js("window.scrollTo(0, document.querySelector('.attn-head').getBoundingClientRect().top + window.scrollY - 130)")
        self._assert_fit(cdp, "h1-tick-800", 800)
        cdp.set_viewport(1280, 900)

        verdict_before2 = cdp.js("document.querySelector('.gl-verdict-sub').innerText")
        centers_before2 = cdp.js("document.querySelector('.a-centers').innerText")
        ops1 = api_req("/portal/api/ops", OPERATOR2)[1]
        st_u, res_u = api_req("/portal/api/ops/hide", OPERATOR2, {
            "op": "unack", "revision": ops1["hx"]["revision"], "keys": [esx["key"]],
        })
        self.assertEqual(st_u, 200)
        state["ops_gets"] = 0
        cdp.js("window.__testClock.tick(50)")
        time.sleep(0.25)
        self.assertEqual(state["ops_gets"], 0, "timer fetched /api/ops while member was ticked")
        self.assertEqual(cdp.js("document.querySelector('.gl-verdict-sub').innerText"), verdict_before2)
        self.assertEqual(cdp.js("document.querySelector('.a-centers').innerText"), centers_before2)

        cdp.js("document.querySelector('[data-attn-refresh]').click()")
        self._wait_rev(cdp, res_u["revision"])
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-grp.open .attn-tick:checked').length"), 0)
        self.assertFalse(cdp.js("!!document.querySelector('.attn-head .attn-held')"))
        self.assertNotEqual(cdp.js("document.querySelector('.a-centers').innerText"), centers_before2)
        self.assertRegex(cdp.js("document.querySelector('.gl-read-slot .gl-live').textContent.trim()"), r"^every \d+ s$")
        self.assertTrue(cdp.js("[...document.querySelectorAll('.attn-row')].some(r => r.innerText.includes('esx03 is down'))"))

    # H2 (2): 5-minute hold limit resets on input, then drops form & ticks, fetches, and shows notice
    def test_h2_hold_limit_drops_work_fetches_and_shows_notice(self):
        base_url, state, api_req = self._start()
        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)

        cdp.js("[...document.querySelectorAll('.attn-grp')].find(x => x.innerText.includes('snapshot')).querySelector('.attn-gtoggle').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-grp.open .attn-tick')", timeout=5))
        cdp.js("document.querySelector('.attn-grp.open .attn-tick').click()")
        cdp.js("document.querySelector('[data-attn-tick-ack]').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))
        cdp.js("""(() => {
          const inp = document.querySelector('[data-attn-ack-inp]');
          inp.value = 'draft h2';
          inp.dispatchEvent(new Event('input', {bubbles: true}));
        })()""")

        ops0 = api_req("/portal/api/ops", OPERATOR2)[1]
        esx = next(c for c in ops0["causes"] if c["obj_name"] == "esx03")
        st_w, res_w = api_req("/portal/api/ops/hide", OPERATOR2, {
            "op": "ack", "revision": ops0["hx"]["revision"], "keys": [esx["key"]], "note": "op2",
        })
        self.assertEqual(st_w, 200)

        # +4 min: still held
        state["ops_gets"] = 0
        cdp.js("window.__testClock.advanceMs(4 * 60 * 1000); window.__testClock.tick(50);")
        time.sleep(0.2)
        self.assertEqual(state["ops_gets"], 0, "hold expired before 5 minutes")
        self.assertTrue(cdp.js("!!document.querySelector('.attn-ackform')"))

        # Input resets the 5-minute clock
        cdp.js("""(() => {
          const inp = document.querySelector('[data-attn-ack-inp]');
          inp.value = 'draft h2 extended';
          inp.dispatchEvent(new Event('input', {bubbles: true}));
        })()""")
        state["ops_gets"] = 0
        cdp.js("window.__testClock.advanceMs(4 * 60 * 1000); window.__testClock.tick(50);")
        time.sleep(0.2)
        self.assertEqual(state["ops_gets"], 0, "input did not reset 5-minute hold clock")
        self.assertTrue(cdp.js("!!document.querySelector('.attn-ackform')"))

        # +2 min (6 min since last input): drops form and ticks, fetches new data, shows H2 notice
        state["ops_gets"] = 0
        cdp.js("window.__testClock.advanceMs(2 * 60 * 1000); window.__testClock.tick(1);")
        self._wait_rev(cdp, res_w["revision"])
        self.assertGreaterEqual(state["ops_gets"], 1)
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-ackform').length"), 0)
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-grp.open .attn-tick:checked').length"), 0)
        self.assertFalse(cdp.js("!!document.querySelector('.attn-head .attn-held')"))
        want_h2 = "Refreshed after 5 minutes. The open form and the ticks were dropped."
        self.assertIn(want_h2, cdp.js("document.querySelector('.attn-head .attn-notice')?.innerText || ''"))
        self.assertFalse(cdp.js("[...document.querySelectorAll('.attn-row')].some(r => r.innerText.includes('esx03 is down'))"))
        cdp.js("window.scrollTo(0, document.querySelector('.attn-head').getBoundingClientRect().top + window.scrollY - 130)")
        self._assert_fit(cdp, "h2-expired-1280", 1280)
        cdp.set_viewport(800, 900)
        time.sleep(0.1)
        cdp.js("window.scrollTo(0, document.querySelector('.attn-head').getBoundingClientRect().top + window.scrollY - 130)")
        self._assert_fit(cdp, "h2-expired-800", 800)

    # H3 (3): Tick member in group A, Acknowledge group B from its head -> ALL ticks cleared, timer resumes
    def test_h3_ack_group_b_clears_tick_in_group_a_and_unholds(self):
        base_url, state, api_req = self._start()
        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)

        # Open group A (snapshot) and tick 1 member
        cdp.js("[...document.querySelectorAll('.attn-grp')].find(x => x.innerText.includes('snapshot')).querySelector('.attn-gtoggle').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-grp.open .attn-tick')", timeout=5))
        cdp.js("document.querySelector('.attn-grp.open .attn-tick').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-head .attn-held')", timeout=5))

        # Acknowledge group B (non-open group) from its head
        ok_b = cdp.js("""(() => {
          const grps = [...document.querySelectorAll('.attn-grp')].filter(g => !g.classList.contains('open') && g.querySelector('.attn-ack'));
          if (!grps.length) return false;
          grps[0].querySelector('.attn-ack').click();
          return true;
        })()""")
        self.assertTrue(ok_b, "expected a second group with Acknowledge button")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))
        cdp.js("document.querySelector('[data-attn-ack-save]').click()")
        self._wait_rev(cdp, 1)
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-tick:checked').length"), 0, "group A tick survived group B Acknowledge")
        self.assertFalse(cdp.js("!!document.querySelector('.attn-head .attn-held')"), "page remained held after group B Acknowledge")

        # Verify timer fetches again after unhold
        ops1 = api_req("/portal/api/ops", OPERATOR2)[1]
        esx = next(c for c in ops1["causes"] if c["obj_name"] == "esx03")
        st_w, res_w = api_req("/portal/api/ops/hide", OPERATOR2, {
            "op": "ack", "revision": ops1["hx"]["revision"], "keys": [esx["key"]], "note": "after-unhold",
        })
        self.assertEqual(st_w, 200)
        state["ops_gets"] = 0
        cdp.js("window.__testClock.tick(50)")
        self._wait_rev(cdp, res_w["revision"])
        self.assertGreaterEqual(state["ops_gets"], 1, "timer did not fetch after group B Acknowledge")

    # H1 (4): Undo in Being worked while Ack form open elsewhere sends the revision the page shows; 409 gives one line
    def test_h1_undo_in_being_worked_while_form_open_elsewhere(self):
        base_url, state, api_req = self._start()
        ops0 = api_req("/portal/api/ops", OPERATOR1)[1]
        esx = next(c for c in ops0["causes"] if c["obj_name"] == "esx03")
        st1, r1 = api_req("/portal/api/ops/hide", OPERATOR1, {
            "op": "ack", "revision": ops0["hx"]["revision"], "keys": [esx["key"]], "note": "orig",
        })
        self.assertEqual(st1, 200)

        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)
        page_rev = r1["revision"]
        self._wait_rev(cdp, page_rev)

        # Open Ack form on aggr1_ssd_a01 so the page is held at page_rev
        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('aggr1_ssd_a01')).querySelector('.attn-ack').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))

        # OPERATOR2 removes and replaces the acknowledgement on esx03
        st2, r2 = api_req("/portal/api/ops/hide", OPERATOR2, {
            "op": "unack", "revision": page_rev, "keys": [esx["key"]],
        })
        self.assertEqual(st2, 200)
        st3, r3 = api_req("/portal/api/ops/hide", OPERATOR2, {
            "op": "ack", "revision": r2["revision"], "keys": [esx["key"]], "note": "replaced by op2",
        })
        self.assertEqual(st3, 200)

        state["ops_gets"] = 0
        cdp.js("window.__testClock.tick(50)")
        time.sleep(0.25)
        self.assertEqual(state["ops_gets"], 0)

        state["posts"].clear()
        cdp.console_errors.clear()
        cdp.js("document.querySelector('.attn-bw-row .attn-undo').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-head .attn-notice')", timeout=10))
        self._wait_rev(cdp, r3["revision"])
        time.sleep(0.15)
        self.assertEqual(len(state["posts"]), 1)
        self.assertEqual(state["posts"][0]["status"], 409)
        self.assertEqual(state["posts"][0]["body"]["revision"], page_rev, "Undo sent newer revision instead of held page revision")
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-ackform').length"), 0)
        self.assertIn("The list changed. Check it and try again.", cdp.js("document.querySelector('.attn-head .attn-notice').innerText"))

    # H5 (6): All 3 Bring back buttons in a fromAttn pop-up handle 409 by closing, clearing ticks, showing notice, 1 POST
    def test_h5_from_attn_bring_back_409_closes_and_shows_notice(self):
        want_msg = "The list changed. Check it and try again."

        def extra_aggr_case(view, fleet, db):
            na = view["sources"]["ontap:na-sitea-01"]["snap"]
            ag = next(a for a in na["aggrs"] if a["name"] == "aggr2_ssd_a02")
            ag["used"] = int(ag["size"] * 0.50)  # aggregate OK so hide stays quiet until child vol goes crit
            na["volumes"].append({
                "name": "vol_h5_parent", "svm": "svm_sitea_san", "aggr": "aggr2_ssd_a02",
                "state": "online", "junction": "/vol_h5_parent", "is_svm_root": False,
                "size": 100 * 1024 ** 3, "used": 99 * 1024 ** 3,
                "snap_reserve": 5 * 1024 ** 3, "snap_used": 1 * 1024 ** 3,
            })

        def extra_vol_case(view, fleet, db):
            na = view["sources"]["ontap:na-sitea-01"]["snap"]
            ag = next(a for a in na["aggrs"] if a["name"] == "aggr2_ssd_a02")
            ag["used"] = int(ag["size"] * 0.50)
            na["volumes"].append({
                "name": "vol_h5_rule", "svm": "svm_sitea_san", "aggr": "aggr2_ssd_a02",
                "state": "online", "junction": "/vol_h5_rule", "is_svm_root": False,
                "size": 100 * 1024 ** 3, "used": 99 * 1024 ** 3,
                "snap_reserve": 5 * 1024 ** 3, "snap_used": 1 * 1024 ** 3,
            })

        def run_case(case_name, btn_label, setup_fn):
            with self.subTest(case=case_name):
                extra = extra_aggr_case if case_name == "via_aggr" else extra_vol_case
                base_url, state, api_req = self._start(extra_fn=extra)
                target_substr = setup_fn(api_req)
                cdp = self._open_cdp()
                self._boot_overview(cdp, base_url)
                # Tick one member in snapshot group to verify ticks are cleared on 409
                cdp.js("[...document.querySelectorAll('.attn-grp')].find(x => x.innerText.includes('snapshot')).querySelector('.attn-gtoggle').click()")
                self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-grp.open .attn-tick')", timeout=5))
                cdp.js("document.querySelector('.attn-grp.open .attn-tick').click()")
                self.assertTrue(cdp.wait_js("document.querySelectorAll('.attn-grp.open .attn-tick:checked').length === 1", timeout=5))

                self._open_hide_pop_from_row(cdp, target_substr)
                self.assertTrue(cdp.js("[...document.querySelectorAll('.hx-pop button')].some(b => b.textContent.includes(%s))" % json.dumps(btn_label)),
                                "button %r missing in %s pop-up: %r" % (btn_label, case_name, cdp.js("document.querySelector('.hx-pop').innerText")))

                # Bump revision as OPERATOR2
                ops2 = api_req("/portal/api/ops", OPERATOR2)[1]
                esx = next(c for c in ops2["causes"] if c["obj_name"] == "esx03")
                st_b, res_b = api_req("/portal/api/ops/hide", OPERATOR2, {
                    "op": "ack", "revision": ops2["hx"]["revision"], "keys": [esx["key"]], "note": "bump-" + case_name,
                })
                self.assertEqual(st_b, 200)

                state["posts"].clear()
                cdp.console_errors.clear()
                cdp.js("[...document.querySelectorAll('.hx-pop button')].find(b => b.textContent.includes(%s)).click()" % json.dumps(btn_label))
                self.assertTrue(cdp.wait_js("!document.querySelector('.hx-pop') && !!document.querySelector('.attn-head .attn-notice')", timeout=10),
                                "%s: pop-up did not close and show notice on 409" % case_name)
                self._wait_rev(cdp, res_b["revision"])
                time.sleep(0.15)
                self.assertEqual(len(state["posts"]), 1, "%s: expected exactly 1 POST: %r" % (case_name, state["posts"]))
                self.assertEqual(state["posts"][0]["status"], 409)
                self.assertEqual(cdp.js("document.querySelectorAll('.attn-grp.open .attn-tick:checked').length"), 0,
                                 "%s: ticks were not cleared on 409" % case_name)
                self.assertIn(want_msg, cdp.js("document.querySelector('.attn-head .attn-notice').innerText"))

        def setup_via_rule(api_req):
            ops = api_req("/portal/api/ops", OPERATOR1)[1]
            st_r, _ = api_req("/portal/api/ops/hide", OPERATOR1, {
                "op": "add_rule", "revision": ops["hx"]["revision"],
                "scope": "svm", "what": "vol", "value": "svm_sitea_san",
                "mode": "ignore", "reason": "test", "note": "", "until": "", "crit": "back",
            })
            self.assertEqual(st_r, 200)
            return "vol_h5_rule"

        def setup_via_aggr(api_req):
            ops = api_req("/portal/api/ops", OPERATOR1)[1]
            ag_id = next(a["id"] for a in ops["netapp"]["aggregates"] if a["name"] == "aggr2_ssd_a02")
            st_h, _ = api_req("/portal/api/ops/hide", OPERATOR1, {
                "op": "set", "revision": ops["hx"]["revision"],
                "items": [{"kind": "aggr", "id": ag_id}],
                "mode": "hide", "reason": "test", "note": "", "until": "", "crit": "back",
            })
            self.assertEqual(st_h, 200)
            return "vol_h5_parent"

        def setup_exception(api_req):
            ops = api_req("/portal/api/ops", OPERATOR1)[1]
            vobj = next(v for v in ops["netapp"]["volumes"] if v["name"] == "vol_h5_rule")
            st_r, res_r = api_req("/portal/api/ops/hide", OPERATOR1, {
                "op": "add_rule", "revision": ops["hx"]["revision"],
                "scope": "svm", "what": "vol", "value": "svm_sitea_san",
                "mode": "ignore", "reason": "test", "note": "", "until": "", "crit": "back",
            })
            self.assertEqual(st_r, 200)
            _, hdoc = api_req("/portal/api/ops/hide", OPERATOR1)
            rule_id = hdoc["rules"][0]["id"]
            st_e, _ = api_req("/portal/api/ops/hide", OPERATOR1, {
                "op": "except", "revision": res_r["revision"],
                "item": {"kind": "vol", "id": vobj["id"]}, "src": rule_id,
            })
            self.assertEqual(st_e, 200)
            return "vol_h5_rule"

        run_case("via_rule", "Bring back only this one", setup_via_rule)
        run_case("via_aggr", "Bring back only this one", setup_via_aggr)
        run_case("exception", "Bring back", setup_exception)

    # K1, K2, K3 (7): Keyed foldBtn, keyed .hx-rule-cov-row, live datastores in hxDsRuleBar
    def test_k1_k2_k3_keyed_controls_after_refresh(self):
        # K1: 0 P2 warnings + 1 P3 housekeeping item, then add a P2 warning -> each fold opens its own list
        def extra_no_p2_with_p3(view, fleet, db):
            for sk, src in view["sources"].items():
                snap = src.get("snap") or {}
                if sk.startswith("vc:"):
                    for cl in snap.get("clusters", []):
                        cl["ha"] = True
                    for h in snap.get("hosts", []):
                        h.update(state="connected", power="poweredOn", maint=False, triggered=[], cpu_pct=20.0, mem_pct=20.0)
                    for d in snap.get("datastores", []):
                        d["free"] = int(d["capacity"] * 0.60)
                        d["accessible"] = True
                    for v in snap.get("vms", []):
                        v["heartbeat"] = "green"
                        if "snapshots" in v:
                            v["snapshots"]["oldest_days"] = 1
                elif sk.startswith("ontap:"):
                    snap["version"] = "9.14.1P1"
                    for n in snap.get("nodes", []):
                        n.update(state="up", takeover=True)
                    for a in snap.get("aggrs", []):
                        a["used"] = int(a["size"] * 0.50)
                    for v in snap.get("volumes", []):
                        v["used"] = int(v["size"] * 0.40)
                        v["snap_used"] = int(v["snap_reserve"] * 0.20)
                    for s in snap.get("snapmirror", []):
                        s.update(healthy=True, lag_s=60, state="snapmirrored")
            vc1 = view["sources"]["vc:vc01.sitea.corp.example.mil"]["snap"]
            vc1["hosts"][2]["state"] = "notResponding"  # 1 P1 cause so P2 starts folded
            if isinstance(fleet, dict):
                fleet.clear()
            if isinstance(db, dict):
                db["aggrs"] = []
                db["volumes"] = []
                db["parts"] = {}

        with self.subTest("K1"):
            base_url, state, api_req = self._start(extra_fn=extra_no_p2_with_p3)
            cdp = self._open_cdp()
            cdp.set_viewport(1280, 900)
            cdp.go(base_url + "/portal/ops#overview")
            self.assertTrue(cdp.wait_js("!!document.querySelector('[data-fold-btn=\"ov:p3\"]') && !document.querySelector('[data-fold-btn=\"ov:p2\"]')", timeout=15),
                            "expected 0 P2 fold and >=1 P3 fold initially")
            # Now add a P2 warning (datastore at 88%) and refresh
            ds0 = state["view"]["sources"]["vc:vc01.sitea.corp.example.mil"]["snap"]["datastores"][0]
            ds0["free"] = int(ds0["capacity"] * 0.12)
            cdp.js("window.__viOps.refresh()")
            self.assertTrue(cdp.wait_js("!!document.querySelector('[data-fold-btn=\"ov:p2\"]') && !!document.querySelector('[data-fold-btn=\"ov:p3\"]')", timeout=10))
            cdp.js("document.querySelector('[data-fold-btn=\"ov:p2\"]').click()")
            time.sleep(0.15)
            self.assertFalse(cdp.js("document.querySelector('[data-fold-key=\"ov:p2\"]').hidden"), "P2 fold button did not open P2 list")
            self.assertTrue(cdp.js("document.querySelector('[data-fold-key=\"ov:p3\"]').hidden"), "P2 fold button opened P3 list instead")
            cdp.js("document.querySelector('[data-fold-btn=\"ov:p3\"]').click()")
            time.sleep(0.15)
            self.assertFalse(cdp.js("document.querySelector('[data-fold-key=\"ov:p3\"]').hidden"), "P3 fold button did not open P3 list")

        # K2 & K3 on full augmented fixture
        base_url2, state2, api_req2 = self._start()
        cdp2 = self._open_cdp()
        self._boot_overview(cdp2, base_url2)

        with self.subTest("K2"):
            # K2: rule with >=3 covered objects; click "Not this one" on first, then on last -> POST names last
            ops2 = api_req2("/portal/api/ops", OPERATOR1)[1]
            st_r, res_r = api_req2("/portal/api/ops/hide", OPERATOR1, {
                "op": "add_rule", "revision": ops2["hx"]["revision"],
                "scope": "svm", "what": "vol", "value": "svm_sitea_san",
                "mode": "ignore", "reason": "test", "note": "", "until": "", "crit": "back",
            })
            self.assertEqual(st_r, 200)
            cdp2.js("window.__viOps.refresh()")
            self._wait_rev(cdp2, res_r["revision"])
            cdp2.js("document.querySelector('.hx-chip').click()")
            self.assertTrue(cdp2.wait_js("!!document.querySelector('[data-hx-tab=\"rules\"]')", timeout=10))
            cdp2.js("document.querySelector('[data-hx-tab=\"rules\"]').click()")
            self.assertTrue(cdp2.wait_js("!![...document.querySelectorAll('.hx-rule button')].find(b => b.textContent.includes('Not this one'))", timeout=10))
            cdp2.js("[...document.querySelectorAll('.hx-rule button')].find(b => b.textContent.includes('Not this one')).click()")
            self.assertTrue(cdp2.wait_js("document.querySelectorAll('.hx-rule-cov-row').length >= 3", timeout=5))
            cdp2.js("document.querySelectorAll('.hx-rule-cov-row')[0].querySelector('button').click()")
            self._wait_rev(cdp2, res_r["revision"] + 1)
            time.sleep(0.2)
            last_name = cdp2.js("(() => { const rs = document.querySelectorAll('.hx-rule-cov-row'); return rs[rs.length - 1].querySelector('.hx-name').textContent.trim(); })()")
            last_vol_id = next(v["id"] for v in ops2["netapp"]["volumes"] if v["name"] == last_name)
            state2["posts"].clear()
            cdp2.js("(() => { const rs = document.querySelectorAll('.hx-rule-cov-row'); rs[rs.length - 1].querySelector('button').click(); })()")
            self._wait_rev(cdp2, res_r["revision"] + 2)
            self.assertEqual(state2["posts"][0]["body"]["op"], "except")
            self.assertEqual(state2["posts"][0]["body"]["item"]["id"], last_vol_id,
                             "K2: expected last object %s (%s), got %r" % (last_name, last_vol_id, state2["posts"][0]["body"]))

        with self.subTest("K3"):
            # K3: datastore with new prefix arrives; pick it -> Make a rule enabled and posts that prefix
            if not cdp2.js("document.querySelector('.gl-sheet').hidden"):
                cdp2.js("history.back()")
                self.assertTrue(cdp2.wait_js("document.querySelector('.gl-sheet').hidden", timeout=5))
            cdp2.js("document.querySelector('a.gl-tab[data-tab=\"vmware\"]').click()")
            self.assertTrue(cdp2.wait_js("!!document.querySelector('[data-vn-key=\"hx:dsrbar:SITEA\"]')", timeout=10))
            vc_snap = state2["view"]["sources"]["vc:vc01.sitea.corp.example.mil"]["snap"]
            for i in (1, 2):
                vc_snap["datastores"].append({
                    "name": "newpref_ds%02d" % i, "type": "VMFS",
                    "capacity": 1000 * 1024 ** 3, "free": 800 * 1024 ** 3,
                    "accessible": True, "shared": True,
                    "hosts": [vc_snap["hosts"][0]["name"]],
                    "vms": 0, "vm_names": [],
                })
            ops_k3 = api_req2("/portal/api/ops", OPERATOR2)[1]
            esx_k3 = next(c for c in ops_k3["causes"] if c["obj_name"] == "esx03")
            st_k3, _ = api_req2("/portal/api/ops/hide", OPERATOR2, {
                "op": "ack", "revision": ops_k3["hx"]["revision"], "keys": [esx_k3["key"]], "note": "k3-refresh",
            })
            self.assertEqual(st_k3, 200)
            cdp2.js("window.__viOps.refresh()")
            self.assertTrue(cdp2.wait_js("""(() => {
              const sel = document.querySelector('[data-vn-key="hx:dsrbar:SITEA"] .hx-ds-pref-sel');
              return sel && [...sel.options].some(o => o.value === 'newpref_');
            })()""", timeout=10))
            cdp2.js("""(() => {
              const sel = document.querySelector('[data-vn-key="hx:dsrbar:SITEA"] .hx-ds-pref-sel');
              sel.value = 'newpref_';
              sel.dispatchEvent(new Event('change', {bubbles: true}));
            })()""")
            time.sleep(0.1)
            self.assertFalse(cdp2.js("document.querySelector('[data-vn-key=\"hx:dsrbar:SITEA\"] .hx-rbar-btn').disabled"),
                             "K3: Make a rule stayed disabled after picking new datastore prefix")
            state2["posts"].clear()
            cdp2.js("document.querySelector('[data-vn-key=\"hx:dsrbar:SITEA\"] .hx-rbar-btn').click()")
            self.assertTrue(cdp2.wait_js("!document.querySelector('.gl-sheet').hidden && document.querySelector('.hx-ruleform') !== null", timeout=10))
            time.sleep(0.25)
            preview_posts = [p for p in state2["posts"] if p["body"].get("op") == "preview"]
            self.assertTrue(preview_posts and preview_posts[-1]["body"].get("value") == "newpref_",
                            "K3: expected preview POST for newpref_, got %r" % state2["posts"])
            cdp2.js("""(() => {
              const rf = document.querySelector('.hx-ruleform');
              const r = rf.querySelector('select[aria-label="Why"]');
              r.value = 'test'; r.dispatchEvent(new Event('change', {bubbles: true}));
              [...rf.querySelectorAll('button')].find(b => b.textContent.includes('Save the rule for the team')).click();
            })()""")
            self.assertTrue(cdp2.wait_js("(() => true)()", timeout=2))
            deadline = time.time() + 10
            while time.time() < deadline and not any(p["body"].get("op") == "add_rule" for p in state2["posts"]):
                time.sleep(0.1)
            add_posts = [p for p in state2["posts"] if p["body"].get("op") == "add_rule"]
            self.assertTrue(add_posts, "K3: expected add_rule POST, got %r" % state2["posts"])
            self.assertEqual(add_posts[-1]["status"], 200)
            self.assertEqual(add_posts[-1]["body"].get("value"), "newpref_")

    # F2: settle window blocks starting a hold while a non-timer read is in flight
    def test_f2_settle_blocks_starting_hold_until_followup_read_lands(self):
        base_url, state, api_req = self._start()
        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)

        cdp.js("[...document.querySelectorAll('.attn-grp')].find(x => x.innerText.includes('snapshot')).querySelector('.attn-gtoggle').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-grp.open .attn-tick')", timeout=5))

        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('aggr1_ssd_a01')).querySelector('.attn-ack').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))
        cdp.js("""(() => {
          const inp = document.querySelector('[data-attn-ack-inp]');
          inp.value = 'f2 note';
          inp.dispatchEvent(new Event('input', {bubbles: true}));
        })()""")

        gate = threading.Event()
        hit = threading.Event()
        self.addCleanup(gate.set)
        state["ops_gate"] = gate
        state["ops_gate_hit"] = hit

        cdp.js("document.querySelector('[data-attn-ack-save]').click()")
        self.assertTrue(hit.wait(10), "follow-up /api/ops read did not start after Acknowledge Save")
        time.sleep(0.1)

        # While follow-up read is in flight: Acknowledge on another row opens no form and shows toast
        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('esx03 is down')).querySelector('.attn-ack').click()")
        time.sleep(0.1)
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-ackform').length"), 0, "Acknowledge opened a form while follow-up read was in flight")
        want_toast = "Reading the list again. Try again in a moment."
        self.assertTrue(
            cdp.js("[...document.querySelectorAll('.gl-toast')].some(t => t.innerText.includes(%s))" % json.dumps(want_toast)),
            "expected settle toast %r, got %r" % (want_toast, cdp.js("[...document.querySelectorAll('.gl-toast')].map(t => t.innerText)")),
        )

        # Ticking a member leaves it unchecked and does not hold the page
        cdp.js("document.querySelector('.attn-grp.open .attn-tick').click()")
        time.sleep(0.1)
        self.assertFalse(cdp.js("document.querySelector('.attn-grp.open .attn-tick').checked"), "checkbox stayed checked while follow-up read was in flight")
        self.assertFalse(cdp.js("!!document.querySelector('.attn-head .attn-held')"), "held cue appeared while follow-up read was in flight")

        # After follow-up read finishes, both Acknowledge and ticking work
        gate.set()
        self._wait_rev(cdp, 1)

        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('esx03 is down')).querySelector('.attn-ack').click()")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.attn-ackform').length === 1", timeout=5))
        cdp.js("document.querySelector('[data-attn-ack-cancel]').click()")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.attn-ackform').length === 0", timeout=5))

        cdp.js("document.querySelector('.attn-grp.open .attn-tick').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.attn-grp.open .attn-tick').checked && !!document.querySelector('.attn-head .attn-held')", timeout=5))

    # F1: timer read in flight when hold starts is discarded; Cancel runs owed read within 1 timer second
    def test_f1_timer_read_during_hold_discards_then_owed_read_on_cancel(self):
        base_url, state, api_req = self._start()
        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)

        ops0 = api_req("/portal/api/ops", OPERATOR2)[1]
        esx = next(c for c in ops0["causes"] if c["obj_name"] == "esx03")
        st_w, res_w = api_req("/portal/api/ops/hide", OPERATOR2, {
            "op": "ack", "revision": ops0["hx"]["revision"], "keys": [esx["key"]], "note": "op2-timer",
        })
        self.assertEqual(st_w, 200)

        gate = threading.Event()
        hit = threading.Event()
        self.addCleanup(gate.set)
        state["ops_gate"] = gate
        state["ops_gate_hit"] = hit

        cdp.js("window.__testClock.tick(50)")
        self.assertTrue(hit.wait(10), "timer /api/ops read did not start")

        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('aggr1_ssd_a01')).querySelector('.attn-ack').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))
        cdp.js("""(() => {
          const inp = document.querySelector('[data-attn-ack-inp]');
          inp.value = 'keep while timer lands';
          inp.dispatchEvent(new Event('input', {bubbles: true}));
        })()""")

        gate.set()
        time.sleep(0.3)

        self.assertEqual(cdp.js("document.querySelectorAll('.attn-ackform').length"), 1)
        self.assertEqual(cdp.js("document.querySelector('[data-attn-ack-inp]')?.value"), "keep while timer lands")
        self.assertTrue(cdp.js("[...document.querySelectorAll('.attn-row')].some(r => r.innerText.includes('esx03 is down'))"))
        self.assertEqual(cdp.js("window.__viOps.getData().hx.revision"), 0)
        self.assertFalse(cdp.js("!!document.querySelector('.attn-head .attn-notice')"))

        # Cancel clears the hold; one 1s timer tick runs the owed read
        cdp.js("document.querySelector('[data-attn-ack-cancel]').click()")
        self.assertTrue(cdp.wait_js("!document.querySelector('.attn-head .attn-held')", timeout=5))
        state["ops_gets"] = 0
        cdp.js("window.__testClock.tick(1)")
        self._wait_rev(cdp, res_w["revision"])
        self.assertGreaterEqual(state["ops_gets"], 1, "owed read did not run within 1 timer second after Cancel")
        self.assertIn("esx03", cdp.js("document.querySelector('.attn-bw')?.innerText || ''"))
        self.assertFalse(cdp.js("[...document.querySelectorAll('.attn-row')].some(r => r.innerText.includes('esx03 is down'))"))

    # F1: non-timer answer arriving on a held page (settle limit over) changes nothing and shows no notice
    def test_f1_nontimer_read_during_hold_after_settle_changes_nothing(self):
        base_url, state, api_req = self._start()
        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)

        ops0 = api_req("/portal/api/ops", OPERATOR2)[1]
        esx = next(c for c in ops0["causes"] if c["obj_name"] == "esx03")
        st_w, res_w = api_req("/portal/api/ops/hide", OPERATOR2, {
            "op": "ack", "revision": ops0["hx"]["revision"], "keys": [esx["key"]], "note": "op2-nontimer",
        })
        self.assertEqual(st_w, 200)

        gate = threading.Event()
        hit = threading.Event()
        self.addCleanup(gate.set)
        state["ops_gate"] = gate
        state["ops_gate_hit"] = hit

        cdp.js("window.__viOps.refresh()")
        self.assertTrue(hit.wait(10), "manual /api/ops read did not start")

        # Move past the 10 s settle limit so a hold can start while the non-timer read is still in flight
        cdp.js("window.__testClock.advanceMs(11000)")
        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('aggr1_ssd_a01')).querySelector('.attn-ack').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))
        cdp.js("""(() => {
          const inp = document.querySelector('[data-attn-ack-inp]');
          inp.value = 'survives non-timer';
          inp.dispatchEvent(new Event('input', {bubbles: true}));
        })()""")

        gate.set()
        time.sleep(0.35)

        self.assertEqual(cdp.js("document.querySelectorAll('.attn-ackform').length"), 1, "non-timer read dropped the open Ack form")
        self.assertEqual(cdp.js("document.querySelector('[data-attn-ack-inp]')?.value"), "survives non-timer", "non-timer read dropped the note")
        self.assertEqual(cdp.js("window.__viOps.getData().hx.revision"), 0, "non-timer read replaced ST.data while held")
        self.assertTrue(cdp.js("[...document.querySelectorAll('.attn-row')].some(r => r.innerText.includes('esx03 is down'))"))
        self.assertFalse(cdp.js("!!document.querySelector('.attn-head .attn-notice')"), "non-timer read showed an unexpected notice")

        # After Cancel, one timer tick runs the owed read
        cdp.js("document.querySelector('[data-attn-ack-cancel]').click()")
        self.assertTrue(cdp.wait_js("!document.querySelector('.attn-head .attn-held')", timeout=5))
        cdp.js("window.__testClock.tick(1)")
        self._wait_rev(cdp, res_w["revision"])

    # F3: pressing "Acknowledge ticked" twice keeps note, moves 5-min limit on typing, survives tick change, saves note
    def test_f3_acknowledge_ticked_twice_keeps_note_moves_limit_and_survives_tick_change(self):
        base_url, state, api_req = self._start()
        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)

        cdp.js("[...document.querySelectorAll('.attn-grp')].find(x => x.innerText.includes('snapshot')).querySelector('.attn-gtoggle').click()")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.attn-grp.open .attn-tick').length >= 3", timeout=5))
        cdp.js("document.querySelectorAll('.attn-grp.open .attn-tick')[0].click()")
        cdp.js("document.querySelector('[data-attn-tick-ack]').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))
        cdp.js("""(() => {
          const inp = document.querySelector('[data-attn-ack-inp]');
          inp.value = 'ticket CHG-123';
          inp.dispatchEvent(new Event('input', {bubbles: true}));
        })()""")

        # Tick a second member and press "Acknowledge ticked" again
        cdp.js("document.querySelectorAll('.attn-grp.open .attn-tick')[1].click()")
        cdp.js("document.querySelector('[data-attn-tick-ack]').click()")
        time.sleep(0.1)

        self.assertEqual(cdp.js("document.querySelector('[data-attn-ack-inp]')?.value"), "ticket CHG-123", "second press wiped the note")
        self.assertIn("2", cdp.js("document.querySelector('.attn-ack-lbl')?.textContent || ''"))
        self.assertTrue(cdp.js("document.activeElement && document.activeElement.hasAttribute('data-attn-ack-inp')"), "second press did not focus the note field")

        txt_before = cdp.js("document.querySelector('.attn-held-txt')?.textContent || ''")
        cdp.js("window.__testClock.advanceMs(4 * 60 * 1000)")
        cdp.js("""(() => {
          const inp = document.querySelector('[data-attn-ack-inp]');
          inp.value = 'ticket CHG-123 updated';
          inp.dispatchEvent(new Event('input', {bubbles: true}));
        })()""")
        txt_after = cdp.js("document.querySelector('.attn-held-txt')?.textContent || ''")
        self.assertNotEqual(txt_after, txt_before, "typing after second press did not move holdUntil display: %r" % txt_after)

        cdp.js("window.__testClock.advanceMs(4 * 60 * 1000); window.__testClock.tick(50);")
        time.sleep(0.2)
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-ackform').length"), 1, "form expired because typing after second press did not re-arm the 5-min limit")

        # Tick and untick member 2: note must stay (Neon's case)
        cdp.js("document.querySelectorAll('.attn-grp.open .attn-tick')[2].click()")
        time.sleep(0.1)
        self.assertEqual(cdp.js("document.querySelector('[data-attn-ack-inp]')?.value"), "ticket CHG-123 updated", "ticking member 2 wiped the typed note")
        self.assertIn("3", cdp.js("document.querySelector('.attn-ack-lbl')?.textContent || ''"))
        cdp.js("document.querySelectorAll('.attn-grp.open .attn-tick')[2].click()")
        time.sleep(0.1)
        self.assertEqual(cdp.js("document.querySelector('[data-attn-ack-inp]')?.value"), "ticket CHG-123 updated", "unticking member 2 wiped the typed note")
        self.assertIn("2", cdp.js("document.querySelector('.attn-ack-lbl')?.textContent || ''"))

        state["posts"].clear()
        cdp.js("document.querySelector('[data-attn-ack-save]').click()")
        self._wait_rev(cdp, 1)
        self.assertEqual(state["posts"][0]["status"], 200)
        self.assertEqual(state["posts"][0]["body"]["note"], "ticket CHG-123 updated")
        self.assertEqual(len(state["posts"][0]["body"]["keys"]), 2)

    # F4 + F5: failed read + held shows "error, held"; Pause + held cue says "Auto-refresh is paused."
    def test_f4_f5_error_held_head_and_paused_cue(self):
        base_url, state, api_req = self._start()
        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)

        # F4: error + ticked member -> head says "error, held"
        state["ops_fail_once"] = 500
        cdp.console_errors.clear()
        cdp.js("window.__viOps.refresh()")
        self.assertTrue(cdp.wait_js("document.querySelector('.gl-read-slot .gl-live')?.textContent.trim() === 'error'", timeout=10))
        self.assertTrue(cdp.js("document.querySelector('.gl-read-slot .gl-live').classList.contains('bad')"))

        cdp.js("[...document.querySelectorAll('.attn-grp')].find(x => x.innerText.includes('snapshot')).querySelector('.attn-gtoggle').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-grp.open .attn-tick')", timeout=5))
        cdp.js("document.querySelector('.attn-grp.open .attn-tick').click()")
        time.sleep(0.1)
        self.assertEqual(cdp.js("document.querySelector('.gl-read-slot .gl-live').textContent.trim()"), "error, held")
        self.assertTrue(cdp.js("document.querySelector('.gl-read-slot .gl-live').classList.contains('bad')"))
        err_title = cdp.js("document.querySelector('.gl-read-slot .gl-live').title")
        self.assertIn("Refresh failed", err_title)
        self.assertIn("Held while a form is open or members are ticked in Needs attention.", err_title)

        cdp.js("document.querySelector('a.gl-tab[data-tab=\"vmware\"]').click()")
        time.sleep(0.1)
        self.assertEqual(cdp.js("document.querySelector('.gl-read-slot .gl-live').textContent.trim()"), "error, held")

        cdp.js("document.querySelector('a.gl-tab[data-tab=\"overview\"]').click()")
        time.sleep(0.1)
        cdp.js("document.querySelector('.attn-grp.open .attn-tick').click()")
        time.sleep(0.1)
        self.assertEqual(cdp.js("document.querySelector('.gl-read-slot .gl-live').textContent.trim()"), "error")

        cdp.js("window.__viOps.refresh()")
        self.assertTrue(cdp.wait_js("/^every \\d+ s$/.test(document.querySelector('.gl-read-slot .gl-live')?.textContent.trim() || '')", timeout=10))

        # F5 + F4: Pause on + open form -> cue says "Auto-refresh is paused." and head stays "paused" with both in title
        def click_more_item(label):
            cdp.js("document.querySelector('.gl-menu-wrap > button.gl-btn').click()")
            self.assertTrue(cdp.wait_js("!!document.querySelector('.gl-menu-wrap.open .gl-menu-item')", timeout=5))
            ok = cdp.js("""((lbl) => {
              const b = [...document.querySelectorAll('.gl-menu-wrap.open .gl-menu-item')].find(x => x.textContent.includes(lbl));
              if (!b) return false;
              b.click();
              return true;
            })(%s)""" % json.dumps(label))
            self.assertTrue(ok, "More menu item %r not found" % label)

        click_more_item("Pause auto-refresh")
        self.assertTrue(cdp.wait_js("document.querySelector('.gl-read-slot .gl-live')?.textContent.trim() === 'paused'", timeout=5))
        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('aggr1_ssd_a01')).querySelector('.attn-ack').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-head .attn-held-txt')", timeout=5))
        cue_paused = cdp.js("document.querySelector('.attn-head .attn-held-txt').textContent")
        self.assertIn("Auto-refresh is paused.", cue_paused)
        self.assertNotIn("Refreshes by itself", cue_paused)
        self.assertEqual(cdp.js("document.querySelector('.gl-read-slot .gl-live').textContent.trim()"), "paused")
        p_title = cdp.js("document.querySelector('.gl-read-slot .gl-live').title")
        self.assertIn("paused", p_title.lower())
        self.assertIn("Held while a form is open or members are ticked", p_title)
        self.assertNotIn("Refreshes by itself", p_title)

        # the 5-minute limit does not run while paused: six paused minutes later, Resume starts it again
        cdp.js("window.__testClock.advanceMs(6 * 60 * 1000)")
        cdp.js("window.__testClock.tick(3)")
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-ackform').length"), 1, "the limit ran while paused")
        click_more_item("Resume auto-refresh")
        self.assertTrue(cdp.wait_js("document.querySelector('.gl-read-slot .gl-live')?.textContent.trim() === 'held'", timeout=5))
        cdp.js("window.__testClock.tick(3)")
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-ackform').length"), 1, "Resume dropped the open form at once")
        self.assertFalse(cdp.js("!!document.querySelector('.attn-head .attn-notice')"), "Resume showed the 5-minute notice at once")
        self.assertIn("Refreshes by itself at ", cdp.js("document.querySelector('.attn-head .attn-held-txt').textContent"))
        cdp.js("window.__testClock.advanceMs(5 * 60 * 1000 + 2000)")
        cdp.js("window.__testClock.tick(1)")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.attn-ackform').length === 0", timeout=5), "the limit did not end the hold after Resume")

    # F6: Undo in Being worked with 404 shows the error and triggers a fresh read of page data
    def test_f6_undo_404_shows_error_and_refetches(self):
        base_url, state, api_req = self._start()
        ops0 = api_req("/portal/api/ops", OPERATOR1)[1]
        ag = next(c for c in ops0["causes"] if c["obj_name"] == "aggr1_ssd_a01")
        st1, r1 = api_req("/portal/api/ops/hide", OPERATOR1, {
            "op": "ack", "revision": ops0["hx"]["revision"], "keys": [ag["key"]], "note": "gone soon",
        })
        self.assertEqual(st1, 200)

        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)
        self._wait_rev(cdp, r1["revision"])
        self.assertTrue(cdp.js("document.querySelector('.attn-bw-row')?.innerText.includes('aggr1_ssd_a01')"))

        # Clear aggr1_ssd_a01 on the server without bumping revision -> real 404 SA-HIDE-13 on unack
        na_ag = state["view"]["sources"]["ontap:na-sitea-01"]["snap"]["aggrs"][0]
        na_ag["used"] = int(na_ag["size"] * 0.50)

        state["ops_gets"] = 0
        state["posts"].clear()
        cdp.console_errors.clear()
        cdp.js("document.querySelector('.attn-bw-row .attn-undo').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.attn-head .attn-notice')?.innerText.includes('SA-HIDE-13')", timeout=10))
        self.assertEqual(state["posts"][0]["status"], 404)
        self.assertTrue(cdp.wait_js("!document.querySelector('.attn-bw-row')", timeout=10), "Undo 404 did not re-read page data to clear stale row")
        self.assertGreaterEqual(state["ops_gets"], 1, "Undo 404 did not issue a follow-up GET /api/ops")
        self.assertIn("SA-HIDE-13", cdp.js("document.querySelector('.attn-head .attn-notice')?.innerText || ''"))

    # F7: resize event closes Hide menu and re-renders Overview so held cue and head badge clear
    def test_f7_hide_menu_resize_clears_hold_cue_and_head(self):
        base_url, state, api_req = self._start()
        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)

        self.assertTrue(cdp.js("!!document.querySelector('[data-attn-hidemenu]')"), "expected a row with Hide dropdown menu")
        cdp.js("document.querySelector('[data-attn-hidemenu]').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-menu')", timeout=5))
        self.assertTrue(cdp.js("!!document.querySelector('.attn-head .attn-held')"), "held cue did not appear when Hide menu opened")
        self.assertEqual(cdp.js("document.querySelector('.gl-read-slot .gl-live').textContent.trim()"), "held")

        cdp.js("window.dispatchEvent(new Event('resize'))")
        time.sleep(0.15)
        self.assertFalse(cdp.js("!!document.querySelector('.attn-menu')"), "Hide menu did not close on resize")
        self.assertFalse(cdp.js("!!document.querySelector('.attn-head .attn-held')"), "held cue stayed after resize closed Hide menu")
        self.assertRegex(cdp.js("document.querySelector('.gl-read-slot .gl-live').textContent.trim()"), r"^every \d+ s$")

    # G1 + G2: hide-list HTTP 500 arriving while held is discarded; after release both /api/ops and hide list are read
    def test_g1_hide_list_error_while_held_keeps_work_then_owed_reads(self):
        base_url, state, api_req = self._start()
        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)

        cdp.js("[...document.querySelectorAll('.attn-grp')].find(x => x.innerText.includes('snapshot')).querySelector('.attn-gtoggle').click()")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.attn-grp.open .attn-tick').length >= 2", timeout=5))

        gate = threading.Event()
        hit = threading.Event()
        self.addCleanup(gate.set)
        state["hide_gate"] = gate
        state["hide_gate_hit"] = hit
        state["hide_fail_once"] = 500

        cdp.js("document.querySelector('.hx-chip').click()")
        self.assertTrue(hit.wait(10), "GET /api/ops/hide did not start")
        self.assertTrue(cdp.wait_js("!document.querySelector('.gl-sheet').hidden", timeout=5))
        cdp.js("history.back()")
        self.assertTrue(cdp.wait_js("document.querySelector('.gl-sheet').hidden", timeout=5))

        cdp.js("window.__testClock.advanceMs(11000)")
        cdp.js("document.querySelectorAll('.attn-grp.open .attn-tick')[0].click()")
        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('aggr1_ssd_a01')).querySelector('.attn-ack').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))
        cdp.js("""(() => {
          const inp = document.querySelector('[data-attn-ack-inp]');
          inp.value = 'g1 error note';
          inp.dispatchEvent(new Event('input', {bubbles: true}));
        })()""")

        cdp.js("window.__g1ErrRenders = 0; document.addEventListener('vi-ops-rendered', () => { window.__g1ErrRenders += 1; });")
        cdp.console_errors.clear()
        gate.set()
        time.sleep(0.35)

        self.assertEqual(cdp.js("window.__g1ErrRenders"), 0, "hide-list error re-rendered header while held")
        self.assertFalse(cdp.js("!!document.querySelector('#vn-hide-err')"), "hide-list error banner appeared while held")
        self.assertFalse(cdp.js("!!document.querySelector('.attn-head .attn-notice')"), "hide-list error showed a notice while held")
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-ackform').length"), 1, "hide-list error dropped the open Ack form")
        self.assertEqual(cdp.js("document.querySelector('[data-attn-ack-inp]')?.value"), "g1 error note")
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-grp.open .attn-tick:checked').length"), 1)

        cdp.js("document.querySelectorAll('.attn-grp.open .attn-tick')[1].click()")
        cdp.js("""(() => {
          const inp = document.querySelector('[data-attn-ack-inp]');
          inp.value = 'g1 error note 2';
          inp.dispatchEvent(new Event('input', {bubbles: true}));
        })()""")
        time.sleep(0.1)
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-ackform').length"), 1, "form dropped after tick change following hide-list error")
        self.assertEqual(cdp.js("document.querySelector('[data-attn-ack-inp]')?.value"), "g1 error note 2")
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-grp.open .attn-tick:checked').length"), 2)
        self.assertFalse(cdp.js("!!document.querySelector('.attn-head .attn-notice')"))
        self.assertFalse(cdp.js("!!document.querySelector('#vn-hide-err')"))

        cdp.js("document.querySelector('[data-attn-ack-cancel]').click()")
        cdp.js("[...document.querySelectorAll('.attn-grp.open .attn-tick:checked')].forEach(cb => cb.click())")
        self.assertTrue(cdp.wait_js("!document.querySelector('.attn-head .attn-held')", timeout=5))

        state["ops_gets"] = 0
        state["hide_gets"] = 0
        cdp.js("window.__testClock.tick(1)")
        deadline = time.time() + 10
        while time.time() < deadline and not (state["ops_gets"] >= 1 and state["hide_gets"] >= 1):
            time.sleep(0.1)
        self.assertGreaterEqual(state["ops_gets"], 1, "owed /api/ops read did not run within 1 timer second after release")
        self.assertGreaterEqual(state["hide_gets"], 1, "owed hide-list read did not run within 1 timer second after release")

    # G1 + G2: hide-list HTTP 200 with a higher revision while held does not re-render; read again after release
    def test_g1_hide_list_changed_while_held_no_rerender_then_owed_reads(self):
        base_url, state, api_req = self._start()
        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)

        cdp.js("[...document.querySelectorAll('.attn-grp')].find(x => x.innerText.includes('snapshot')).querySelector('.attn-gtoggle').click()")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.attn-grp.open .attn-tick').length >= 2", timeout=5))

        gate = threading.Event()
        hit = threading.Event()
        self.addCleanup(gate.set)
        state["hide_gate"] = gate
        state["hide_gate_hit"] = hit

        cdp.js("document.querySelector('.hx-chip').click()")
        self.assertTrue(hit.wait(10), "GET /api/ops/hide did not start")
        self.assertTrue(cdp.wait_js("!document.querySelector('.gl-sheet').hidden", timeout=5))
        cdp.js("history.back()")
        self.assertTrue(cdp.wait_js("document.querySelector('.gl-sheet').hidden", timeout=5))

        ops0 = api_req("/portal/api/ops", OPERATOR2)[1]
        vol_id = next(c["hide_target"]["id"] for c in ops0["causes"] if c["obj_name"] == "vol_app_lun02")
        st_w, res_w = api_req("/portal/api/ops/hide", OPERATOR2, {
            "op": "set", "revision": ops0["hx"]["revision"],
            "items": [{"kind": "vol", "id": vol_id}],
            "mode": "hide", "reason": "test", "note": "", "until": "", "crit": "back",
        })
        self.assertEqual(st_w, 200)

        cdp.js("window.__testClock.advanceMs(11000)")
        cdp.js("document.querySelectorAll('.attn-grp.open .attn-tick')[0].click()")
        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('aggr1_ssd_a01')).querySelector('.attn-ack').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))
        cdp.js("""(() => {
          const inp = document.querySelector('[data-attn-ack-inp]');
          inp.value = 'g1 changed note';
          inp.dispatchEvent(new Event('input', {bubbles: true}));
          document.querySelector('.attn-ackform').__g1Mark = 'kept';
          window.__g1ChgRenders = 0;
          document.addEventListener('vi-ops-rendered', () => { window.__g1ChgRenders += 1; });
        })()""")

        gate.set()
        time.sleep(0.35)

        self.assertEqual(cdp.js("window.__g1ChgRenders"), 0, "hide-list HTTP 200 re-rendered while held")
        self.assertEqual(cdp.js("window.__viOps.getData().hx.revision"), 0, "revision changed while held")
        self.assertIn("Nothing hidden", cdp.js("document.querySelector('.hx-chip').innerText"))
        self.assertEqual(cdp.js("document.querySelector('.attn-ackform')?.__g1Mark"), "kept", "Ack form DOM was replaced while held")
        self.assertEqual(cdp.js("document.querySelector('[data-attn-ack-inp]')?.value"), "g1 changed note")
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-grp.open .attn-tick:checked').length"), 1)
        self.assertFalse(cdp.js("!!document.querySelector('.attn-head .attn-notice')"))

        cdp.js("document.querySelectorAll('.attn-grp.open .attn-tick')[1].click()")
        cdp.js("""(() => {
          const inp = document.querySelector('[data-attn-ack-inp]');
          inp.value = 'g1 changed note 2';
          inp.dispatchEvent(new Event('input', {bubbles: true}));
        })()""")
        time.sleep(0.1)
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-ackform').length"), 1)
        self.assertEqual(cdp.js("document.querySelector('[data-attn-ack-inp]')?.value"), "g1 changed note 2")
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-grp.open .attn-tick:checked').length"), 2)
        self.assertFalse(cdp.js("!!document.querySelector('.attn-head .attn-notice')"))

        cdp.js("document.querySelector('[data-attn-ack-cancel]').click()")
        cdp.js("[...document.querySelectorAll('.attn-grp.open .attn-tick:checked')].forEach(cb => cb.click())")
        self.assertTrue(cdp.wait_js("!document.querySelector('.attn-head .attn-held')", timeout=5))

        state["ops_gets"] = 0
        state["hide_gets"] = 0
        cdp.js("window.__testClock.tick(1)")
        self._wait_rev(cdp, res_w["revision"])
        deadline = time.time() + 10
        while time.time() < deadline and not (state["ops_gets"] >= 1 and state["hide_gets"] >= 1):
            time.sleep(0.1)
        self.assertGreaterEqual(state["ops_gets"], 1, "owed /api/ops read did not run within 1 timer second after release")
        self.assertGreaterEqual(state["hide_gets"], 1, "owed hide-list read did not run within 1 timer second after release")
        self.assertTrue(cdp.wait_js("document.querySelector('.hx-chip').innerText.includes('2 hidden')", timeout=10))

    # G3a: two manual refreshes, the second fails first -> ticking stays refused until the first lands
    def test_g3a_two_manual_refreshes_second_fails_keeps_settle_block(self):
        base_url, state, api_req = self._start()
        cdp = self._open_cdp()
        cdp.call("Network.enable")
        cdp.call("Network.setCacheDisabled", cacheDisabled=True)
        self._boot_overview(cdp, base_url)

        cdp.js("[...document.querySelectorAll('.attn-grp')].find(x => x.innerText.includes('snapshot')).querySelector('.attn-gtoggle').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-grp.open .attn-tick')", timeout=5))

        gate1 = threading.Event()
        hit1 = threading.Event()
        self.addCleanup(gate1.set)
        state["ops_gate"] = gate1
        state["ops_gate_hit"] = hit1

        cdp.js("window.__viOps.refresh()")
        self.assertTrue(hit1.wait(10), "first manual refresh did not start")

        state["ops_fail_once"] = 500
        cdp.console_errors.clear()
        cdp.js("window.__viOps.refresh()")
        self.assertTrue(cdp.wait_js("document.querySelector('.gl-read-slot .gl-live')?.textContent.trim() === 'error'", timeout=10),
                        "second manual refresh did not finish with error while first was still pending")

        cdp.js("document.querySelector('.attn-grp.open .attn-tick').click()")
        time.sleep(0.1)
        self.assertFalse(cdp.js("document.querySelector('.attn-grp.open .attn-tick').checked"),
                         "checkbox stayed checked after second refresh failed while first was still pending")
        want_toast = "Reading the list again. Try again in a moment."
        self.assertTrue(
            cdp.js("[...document.querySelectorAll('.gl-toast')].some(t => t.innerText.includes(%s))" % json.dumps(want_toast)),
            "expected settle toast %r, got %r" % (want_toast, cdp.js("[...document.querySelectorAll('.gl-toast')].map(t => t.innerText)")),
        )
        self.assertFalse(cdp.js("!!document.querySelector('.attn-head .attn-held')"))

        gate1.set()
        self.assertTrue(cdp.wait_js("/^every \\d+ s$/.test(document.querySelector('.gl-read-slot .gl-live')?.textContent.trim() || '')", timeout=10))
        time.sleep(0.15)

        cdp.js("document.querySelector('.attn-grp.open .attn-tick').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.attn-grp.open .attn-tick').checked && !!document.querySelector('.attn-head .attn-held')", timeout=5))

    # G3b + G1: hide-list read in flight blocks starting a hold until it lands or 10 s elapse; late answer changes nothing
    def test_g3b_hide_list_in_flight_settle_block_and_10s_expiry(self):
        base_url, state, api_req = self._start()
        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)

        cdp.js("[...document.querySelectorAll('.attn-grp')].find(x => x.innerText.includes('snapshot')).querySelector('.attn-gtoggle').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-grp.open .attn-tick')", timeout=5))

        gate1 = threading.Event()
        hit1 = threading.Event()
        self.addCleanup(gate1.set)
        state["hide_gate"] = gate1
        state["hide_gate_hit"] = hit1

        cdp.js("document.querySelector('.hx-chip').click()")
        self.assertTrue(hit1.wait(10), "GET /api/ops/hide did not start")
        self.assertTrue(cdp.wait_js("!document.querySelector('.gl-sheet').hidden", timeout=5))
        cdp.js("history.back()")
        self.assertTrue(cdp.wait_js("document.querySelector('.gl-sheet').hidden", timeout=5))

        cdp.js("document.querySelector('.attn-grp.open .attn-tick').click()")
        time.sleep(0.1)
        self.assertFalse(cdp.js("document.querySelector('.attn-grp.open .attn-tick').checked"), "member could be ticked while hide-list read was in flight")
        want_toast = "Reading the list again. Try again in a moment."
        self.assertTrue(
            cdp.js("[...document.querySelectorAll('.gl-toast')].some(t => t.innerText.includes(%s))" % json.dumps(want_toast)),
            "expected settle toast %r, got %r" % (want_toast, cdp.js("[...document.querySelectorAll('.gl-toast')].map(t => t.innerText)")),
        )
        self.assertFalse(cdp.js("!!document.querySelector('.attn-head .attn-held')"))

        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('aggr1_ssd_a01')).querySelector('.attn-ack').click()")
        time.sleep(0.1)
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-ackform').length"), 0, "Acknowledge opened while hide-list read was in flight")

        cdp.js("window.__g3bDone = 0; document.addEventListener('vi-ops-rendered', () => { window.__g3bDone += 1; });")
        gate1.set()
        self.assertTrue(cdp.wait_js("window.__g3bDone >= 1", timeout=10), "hide-list read did not finish")

        cdp.js("document.querySelector('.attn-grp.open .attn-tick').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.attn-grp.open .attn-tick').checked", timeout=5))
        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('aggr1_ssd_a01')).querySelector('.attn-ack').click()")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.attn-ackform').length === 1", timeout=5))
        cdp.js("document.querySelector('[data-attn-ack-cancel]').click()")
        cdp.js("document.querySelector('.attn-grp.open .attn-tick').click()")
        self.assertTrue(cdp.wait_js("!document.querySelector('.attn-head .attn-held')", timeout=5))

        gate2 = threading.Event()
        hit2 = threading.Event()
        self.addCleanup(gate2.set)
        state["hide_gate"] = gate2
        state["hide_gate_hit"] = hit2

        cdp.js("document.querySelector('.hx-chip').click()")
        self.assertTrue(hit2.wait(10), "second GET /api/ops/hide did not start")
        self.assertTrue(cdp.wait_js("!document.querySelector('.gl-sheet').hidden", timeout=5))
        cdp.js("history.back()")
        self.assertTrue(cdp.wait_js("document.querySelector('.gl-sheet').hidden", timeout=5))

        ops0 = api_req("/portal/api/ops", OPERATOR2)[1]
        vol_id = next(c["hide_target"]["id"] for c in ops0["causes"] if c["obj_name"] == "vol_app_lun02")
        st_w, _ = api_req("/portal/api/ops/hide", OPERATOR2, {
            "op": "set", "revision": ops0["hx"]["revision"],
            "items": [{"kind": "vol", "id": vol_id}],
            "mode": "hide", "reason": "test", "note": "", "until": "", "crit": "back",
        })
        self.assertEqual(st_w, 200)

        cdp.js("window.__testClock.advanceMs(10000)")
        cdp.js("document.querySelector('.attn-grp.open .attn-tick').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.attn-grp.open .attn-tick').checked", timeout=5))
        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('aggr1_ssd_a01')).querySelector('.attn-ack').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))
        cdp.js("""(() => {
          const inp = document.querySelector('[data-attn-ack-inp]');
          inp.value = 'g3b late note';
          inp.dispatchEvent(new Event('input', {bubbles: true}));
          window.__g3bLateRenders = 0;
          document.addEventListener('vi-ops-rendered', () => { window.__g3bLateRenders += 1; });
        })()""")

        gate2.set()
        time.sleep(0.35)

        self.assertEqual(cdp.js("window.__g3bLateRenders"), 0, "late hide-list answer re-rendered while held")
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-ackform').length"), 1)
        self.assertEqual(cdp.js("document.querySelector('[data-attn-ack-inp]')?.value"), "g3b late note")
        self.assertTrue(cdp.js("document.querySelector('.attn-grp.open .attn-tick').checked"))
        self.assertEqual(cdp.js("window.__viOps.getData().hx.revision"), 0)
        self.assertFalse(cdp.js("!!document.querySelector('.attn-head .attn-notice')"))

    # G4: Undo answered 404 while a form is open shows error, keeps form, and clears stale row after Cancel
    def test_g4_undo_404_while_held_keeps_form_then_clears_after_cancel(self):
        base_url, state, api_req = self._start()
        ops0 = api_req("/portal/api/ops", OPERATOR1)[1]
        ag = next(c for c in ops0["causes"] if c["obj_name"] == "aggr1_ssd_a01")
        st1, r1 = api_req("/portal/api/ops/hide", OPERATOR1, {
            "op": "ack", "revision": ops0["hx"]["revision"], "keys": [ag["key"]], "note": "g4 gone soon",
        })
        self.assertEqual(st1, 200)

        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)
        self._wait_rev(cdp, r1["revision"])
        self.assertTrue(cdp.js("document.querySelector('.attn-bw-row')?.innerText.includes('aggr1_ssd_a01')"))

        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('esx03 is down')).querySelector('.attn-ack').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))
        cdp.js("""(() => {
          const inp = document.querySelector('[data-attn-ack-inp]');
          inp.value = 'g4 keep me';
          inp.dispatchEvent(new Event('input', {bubbles: true}));
        })()""")

        na_ag = state["view"]["sources"]["ontap:na-sitea-01"]["snap"]["aggrs"][0]
        na_ag["used"] = int(na_ag["size"] * 0.50)

        state["ops_gets"] = 0
        state["posts"].clear()
        cdp.console_errors.clear()
        cdp.js("document.querySelector('.attn-bw-row .attn-undo').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.attn-head .attn-notice')?.innerText.includes('SA-HIDE-13')", timeout=10))
        time.sleep(0.25)

        self.assertEqual(state["posts"][0]["status"], 404)
        self.assertEqual(state["ops_gets"], 0, "Undo 404 fetched /api/ops while held")
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-ackform').length"), 1, "Undo 404 dropped the open Ack form")
        self.assertEqual(cdp.js("document.querySelector('[data-attn-ack-inp]')?.value"), "g4 keep me")
        self.assertTrue(cdp.js("document.querySelector('.attn-bw-row')?.innerText.includes('aggr1_ssd_a01')"))

        cdp.js("document.querySelector('[data-attn-ack-cancel]').click()")
        self.assertTrue(cdp.wait_js("!document.querySelector('.attn-head .attn-held')", timeout=5))
        cdp.js("window.__testClock.tick(1)")
        self.assertTrue(cdp.wait_js("!document.querySelector('.attn-bw-row')", timeout=10), "stale Being worked row did not clear within 1 timer second after Cancel")
        self.assertGreaterEqual(state["ops_gets"], 1, "owed /api/ops read did not run after Cancel")

    # H1: owed hide-list read runs within 1 timer second after Cancel even when the owed /api/ops read answers 500
    def test_h1_owed_hide_list_read_runs_although_ops_read_fails(self):
        base_url, state, api_req = self._start()
        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)

        gate = threading.Event()
        hit = threading.Event()
        self.addCleanup(gate.set)
        state["hide_gate"] = gate
        state["hide_gate_hit"] = hit
        state["hide_fail_once"] = 500

        cdp.js("document.querySelector('.hx-chip').click()")
        self.assertTrue(hit.wait(10), "GET /api/ops/hide did not start")
        self.assertTrue(cdp.wait_js("!document.querySelector('.gl-sheet').hidden", timeout=5))
        cdp.js("history.back()")
        self.assertTrue(cdp.wait_js("document.querySelector('.gl-sheet').hidden", timeout=5))

        cdp.js("window.__testClock.advanceMs(11000)")
        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('aggr1_ssd_a01')).querySelector('.attn-ack').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))
        cdp.js("""(() => {
          const inp = document.querySelector('[data-attn-ack-inp]');
          inp.value = 'h1 keep me';
          inp.dispatchEvent(new Event('input', {bubbles: true}));
        })()""")

        cdp.console_errors.clear()
        gate.set()
        time.sleep(0.35)

        self.assertEqual(cdp.js("document.querySelectorAll('.attn-ackform').length"), 1, "hide-list error dropped the open Ack form")
        self.assertEqual(cdp.js("document.querySelector('[data-attn-ack-inp]')?.value"), "h1 keep me")
        self.assertFalse(cdp.js("!!document.querySelector('#vn-hide-err')"), "hide-list error banner appeared while held")

        cdp.js("document.querySelector('[data-attn-ack-cancel]').click()")
        self.assertTrue(cdp.wait_js("!document.querySelector('.attn-head .attn-held') && document.querySelectorAll('.attn-ackform').length === 0", timeout=5))

        state["ops_gets"] = 0
        state["hide_gets"] = 0
        state["ops_fail_once"] = 500
        cdp.console_errors.clear()
        cdp.js("window.__testClock.tick(1)")

        self.assertTrue(
            cdp.wait_js("document.querySelector('.gl-read-slot .gl-live')?.textContent.trim() === 'error' && !!document.querySelector('#vn-refresh-err')", timeout=10),
            "normal /api/ops read error did not appear",
        )
        self.assertTrue(cdp.js("document.querySelector('.gl-read-slot .gl-live').classList.contains('bad')"))

        deadline = time.time() + 5
        while time.time() < deadline and not (state["ops_gets"] >= 1 and state["hide_gets"] >= 1):
            time.sleep(0.1)
        self.assertGreaterEqual(state["ops_gets"], 1, "owed /api/ops read did not run within 1 timer second after Cancel")
        self.assertGreaterEqual(state["hide_gets"], 1, "owed hide-list read did not run within 1 timer second when /api/ops answered 500")
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-ackform').length"), 0, "form reopened after Cancel")
        self.assertFalse(cdp.js("!!document.querySelector('.attn-head .attn-held')"), "held cue returned after Cancel")
        self.assertFalse(cdp.js("!!document.querySelector('#vn-hide-err')"), "unexpected hide-list error banner after owed hide-list GET")

    # H2: owed /api/ops read runs within 1 timer second after Cancel even while a hide-list GET is still held back
    def test_h2_owed_ops_read_does_not_wait_for_hide_list_read(self):
        base_url, state, api_req = self._start()
        ops0 = api_req("/portal/api/ops", OPERATOR1)[1]
        ag = next(c for c in ops0["causes"] if c["obj_name"] == "aggr1_ssd_a01")
        st1, r1 = api_req("/portal/api/ops/hide", OPERATOR1, {
            "op": "ack", "revision": ops0["hx"]["revision"], "keys": [ag["key"]], "note": "h2 gone soon",
        })
        self.assertEqual(st1, 200)

        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)
        self._wait_rev(cdp, r1["revision"])
        self.assertTrue(cdp.js("document.querySelector('.attn-bw-row')?.innerText.includes('aggr1_ssd_a01')"))

        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('esx03 is down')).querySelector('.attn-ack').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))
        cdp.js("""(() => {
          const inp = document.querySelector('[data-attn-ack-inp]');
          inp.value = 'h2 keep me';
          inp.dispatchEvent(new Event('input', {bubbles: true}));
        })()""")

        na_ag = state["view"]["sources"]["ontap:na-sitea-01"]["snap"]["aggrs"][0]
        na_ag["used"] = int(na_ag["size"] * 0.50)

        state["ops_gets"] = 0
        state["posts"].clear()
        cdp.console_errors.clear()
        cdp.js("document.querySelector('.attn-bw-row .attn-undo').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.attn-head .attn-notice')?.innerText.includes('SA-HIDE-13')", timeout=10))
        time.sleep(0.25)

        self.assertEqual(state["posts"][0]["status"], 404)
        self.assertEqual(state["ops_gets"], 0, "Undo 404 fetched /api/ops while held")
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-ackform').length"), 1, "Undo 404 dropped the open Ack form")
        self.assertEqual(cdp.js("document.querySelector('[data-attn-ack-inp]')?.value"), "h2 keep me")

        gate = threading.Event()
        hit = threading.Event()
        self.addCleanup(gate.set)
        state["hide_gate"] = gate
        state["hide_gate_hit"] = hit

        cdp.js("document.querySelector('.hx-chip').click()")
        self.assertTrue(hit.wait(10), "GET /api/ops/hide did not start")
        self.assertTrue(cdp.wait_js("!document.querySelector('.gl-sheet').hidden", timeout=5))
        cdp.js("history.back()")
        self.assertTrue(cdp.wait_js("document.querySelector('.gl-sheet').hidden", timeout=5))
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-ackform').length"), 1, "Ack form closed when hide sheet opened/closed")

        cdp.js("document.querySelector('[data-attn-ack-cancel]').click()")
        self.assertTrue(cdp.wait_js("!document.querySelector('.attn-head .attn-held') && document.querySelectorAll('.attn-ackform').length === 0", timeout=5))

        state["ops_gets"] = 0
        cdp.js("window.__testClock.tick(1)")
        cleared = cdp.wait_js("!document.querySelector('.attn-bw-row')", timeout=5)
        still_held = not gate.is_set()
        ops_gets = state["ops_gets"]
        gate.set()
        self.assertTrue(cleared, "owed /api/ops read waited for in-flight hide-list read")
        self.assertGreaterEqual(ops_gets, 1, "owed /api/ops read waited for in-flight hide-list read")
        self.assertTrue(still_held, "hide-list GET must still be held back")


    # Field issue 12/30: the panel of a host in maintenance mode (with a reason) threw in el(); on first load
    # with that host in the address the refresh was rolled back and every tab showed "Refresh failed".
    def _maint_host(self, api_req):
        d = api_req("/portal/api/ops")[1]
        hosts = [h for vc in d["vcenters"] for cl in vc["clusters"] for h in cl["hosts"]]
        mh = next(h for h in hosts if h.get("maint_reason"))
        return mh, "#vmware/host/" + quote(mh["id"], safe="")

    def _assert_maint_panel(self, cdp, reason, label):
        self.assertTrue(cdp.wait_js("!!(window.__viOps && window.__viOps.getData()) && !document.querySelector('.gl-sheet').hidden", timeout=15), label + ": host panel did not open")
        self.assertFalse(cdp.js("!!document.getElementById('vn-refresh-err')"), label + ": refresh-error bar shown")
        self.assertIn(reason, cdp.js("document.querySelector('.gl-sheet').innerText"), label + ": reason missing in panel")

    def test_v1_maintenance_host_panel_on_first_load_and_after_click(self):
        base_url, state, api_req = self._start()
        mh, hash_ = self._maint_host(api_req)
        cdp = self._open_cdp()
        cdp.set_viewport(1280, 900)
        cdp.go(base_url + "/portal/ops" + hash_)
        self._assert_maint_panel(cdp, mh["maint_reason"], "first load")
        self.assertEqual(cdp.js("document.querySelectorAll('.gl-toast').length"), 0, "no toast expected on a good panel")
        # from a loaded page: plain tab first, then the host, then one refresh
        cdp.go(base_url + "/portal/ops#vmware")
        self.assertTrue(cdp.wait_js("!!(window.__viOps && window.__viOps.getData())", timeout=15))
        cdp.js("location.hash = %s" % json.dumps(hash_))
        self._assert_maint_panel(cdp, mh["maint_reason"], "after click")
        cdp.js("window.__viOps.refresh()")
        time.sleep(0.8)
        self._assert_maint_panel(cdp, mh["maint_reason"], "after refresh")
        self.assertEqual(cdp.console_errors, [], "console errors: %s" % cdp.console_errors)


if __name__ == "__main__":
    unittest.main(verbosity=1)
