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
    '.a-attn', '.attn-row', '.attn-grp', '.attn-grp-open', '.attn-tbl',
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
  for (const sel of ['.attn-btn', '.attn-always', '.attn-undo', '.attn-gtoggle', '.attn-tbl th', '.attn-bw-tag']) {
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

    def _start(self, extra_fn=None):
        tmp = tempfile.mkdtemp(prefix="vi-attn-1204-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, tmp, True)
        act_path = os.path.join(tmp, "actions.json")
        with open(act_path, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
        view, fleet, db = _make_augmented_view(extra_fn=extra_fn)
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
            "PORTAL_WALL_TEST": "1",
            "PORTAL_TIME_ZONE": "Europe/Berlin",
            "PORTAL_ACCESS_CONTACT": "Team Ops",
            "PORTAL_ADMINS": json.dumps([OPERATOR1, OPERATOR2]),
            "PORTAL_READERS": json.dumps([OPERATOR1, OPERATOR2, READER1]),
            "PORTAL_OPS_GROUPS": "{}",
            "PORTAL_ACT_ENABLED": "0",
            "PORTAL_WALL_OPTS": json.dumps({"site_pattern": "(?i)(SITE[ABC])"}),
        }
        cfg = sp.Config(env)
        portal = sp.Portal(cfg, log=sp.Log(os.path.join(tmp, "log.jsonl")), cache_catalog=False, start_ad=False)
        state = {"user": OPERATOR1, "view": view, "fleet": fleet, "db": db, "posts": []}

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
                parsed_body = None
                if self.command == "POST" and upstream == "/api/ops/hide":
                    try:
                        parsed_body = json.loads(body.decode("utf-8"))
                    except Exception:
                        parsed_body = None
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
        return cdp

    def _boot_overview(self, cdp, base_url, width=1280, height=900):
        cdp.set_viewport(width, height)
        cdp.go(base_url + "/portal/ops#overview")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.attn-row').length >= 2 && document.querySelectorAll('.attn-grp').length >= 1", timeout=15))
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

    def _assert_fit(self, cdp, label, vw, allow_409=False):
        fit = cdp.js("%s(%d)" % (FIT_JS, vw))
        self.assertFalse(fit["pageOverflow"], "%s %dpx page overflow: %s" % (label, vw, fit))
        self.assertEqual(fit["badInner"], [], "%s %dpx inner overflow: %s" % (label, vw, fit))
        self.assertEqual(fit["badWrap"], [], "%s %dpx bad wrap: %s" % (label, vw, fit))
        self.assertEqual(fit["badClip"], [], "%s %dpx clipped text: %s" % (label, vw, fit))
        errs = [e for e in cdp.console_errors if not (allow_409 and "409" in e)]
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

    # P2: stale revision after a timed refresh advances HX.rev
    def test_p2_stale_revision_after_timed_refresh(self):
        base_url, state, api_req = self._start()
        cdp = self._open_cdp()
        self._boot_overview(cdp, base_url)

        def bump_rev():
            st, ops = api_req("/portal/api/ops", OPERATOR2)
            self.assertEqual(st, 200)
            target = next(c for c in ops["causes"] if c["obj_name"] == "esx03")
            cur_rev = ops["hx"]["revision"]
            st_w, res_w = api_req("/portal/api/ops/hide", OPERATOR2, {
                "op": "ack", "revision": cur_rev, "keys": [target["key"]], "note": "w2-" + str(cur_rev),
            })
            self.assertEqual(st_w, 200)
            # Simulate timed refresh updating page data and HX.rev
            cdp.js("window.__viOps.refresh()")
            self._wait_rev(cdp, res_w["revision"])
            return cur_rev, res_w["revision"]

        # 2a. Row Acknowledge form sends opening rev, gets 409, keeps typed text, no retry loop
        open_rev = api_req("/portal/api/ops", OPERATOR1)[1]["hx"]["revision"]
        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('aggr1_ssd_a01')).querySelector('.attn-ack').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))
        cdp.js("""(() => {
          const inp = document.querySelector('[data-attn-ack-inp]');
          inp.value = 'draft note p2';
          inp.dispatchEvent(new Event('input', {bubbles: true}));
        })()""")
        _, new_rev = bump_rev()
        state["posts"].clear()
        cdp.console_errors.clear()
        cdp.js("document.querySelector('[data-attn-ack-save]').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.attn-ack-err') && document.querySelector('.attn-ack-err').textContent.includes('SA-HIDE-04')", timeout=10))
        time.sleep(0.25)
        self.assertEqual(len(state["posts"]), 1, "expected exactly 1 POST (no retry loop): %r" % state["posts"])
        self.assertEqual(state["posts"][0]["status"], 409)
        self.assertEqual(state["posts"][0]["body"]["revision"], open_rev)
        self.assertEqual(cdp.js("document.querySelector('[data-attn-ack-inp]').value"), "draft note p2")
        cdp.js("document.querySelector('[data-attn-ack-cancel]').click()")

        # 2b. Hide pop-up sends opening rev, gets 409, stays open with reason & note
        open_rev = new_rev
        self._open_hide_pop_from_row(cdp, "aggr1_ssd_a01")
        cdp.js("""(() => {
          const p = document.querySelector('.hx-pop');
          const r = p.querySelector('select[aria-label="Why"]');
          r.value = 'other'; r.dispatchEvent(new Event('change', {bubbles: true}));
          const n = p.querySelector('input.hx-note');
          n.value = 'hide draft p2'; n.dispatchEvent(new Event('input', {bubbles: true}));
        })()""")
        _, new_rev = bump_rev()
        state["posts"].clear()
        cdp.console_errors.clear()
        cdp.js("[...document.querySelectorAll('.hx-pop button')].find(b => b.textContent.includes('Save for the team')).click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.hx-pop .hx-pop-err') && document.querySelector('.hx-pop .hx-pop-err').textContent.includes('SA-HIDE-04')", timeout=10))
        time.sleep(0.25)
        self.assertEqual(len(state["posts"]), 1)
        self.assertEqual(state["posts"][0]["status"], 409)
        self.assertEqual(state["posts"][0]["body"]["revision"], open_rev)
        self.assertEqual(cdp.js("document.querySelector('.hx-pop input.hx-note').value"), "hide draft p2")
        cdp.js("document.querySelector('.hx-pop .hx-x').click()")

        # 2c. Ticked bulk Acknowledge sends opening rev, gets 409, keeps typed text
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
        _, new_rev = bump_rev()
        state["posts"].clear()
        cdp.console_errors.clear()
        cdp.js("document.querySelector('[data-attn-ack-save]').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.attn-ack-err') && document.querySelector('.attn-ack-err').textContent.includes('SA-HIDE-04')", timeout=10))
        time.sleep(0.25)
        self.assertEqual(len(state["posts"]), 1)
        self.assertEqual(state["posts"][0]["status"], 409)
        self.assertEqual(state["posts"][0]["body"]["revision"], open_rev)
        self.assertEqual(cdp.js("document.querySelector('[data-attn-ack-inp]').value"), "tick draft p2")
        cdp.js("document.querySelector('[data-attn-ack-cancel]').click()")

        # 2d. Change in "Hidden and ignored" sends opening rev, gets 409, keeps typed note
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
        bump_rev()
        state["posts"].clear()
        cdp.console_errors.clear()
        cdp.js("[...document.querySelectorAll('.hx-pop button')].find(b => b.textContent.includes('Save changes')).click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.hx-pop .hx-pop-err') && document.querySelector('.hx-pop .hx-pop-err').textContent.includes('SA-HIDE-04')", timeout=10))
        time.sleep(0.25)
        self.assertEqual(len(state["posts"]), 1)
        self.assertEqual(state["posts"][0]["status"], 409)
        self.assertEqual(state["posts"][0]["body"]["revision"], open_rev)
        self.assertEqual(cdp.js("document.querySelector('.hx-pop input.hx-note').value"), "changed note p2")

    # P3: timed refresh preserves open group, ticks, open form, typed text; ticking updates Acknowledge ticked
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

        # Mutate unrelated metric and trigger refresh
        na_ag = state["view"]["sources"]["ontap:na-sitea-01"]["snap"]["aggrs"][0]
        na_ag["used"] = int(na_ag["size"] * 0.96)
        cdp.js("window.__viOps.refresh()")
        time.sleep(0.35)
        self.assertTrue(cdp.js("!!document.querySelector('.attn-grp.open .attn-tbl')"), "open group closed on refresh")
        self.assertEqual(cdp.js("[...document.querySelectorAll('.attn-grp.open .attn-tick')].filter(c => c.checked).length"), 2)
        self.assertEqual(cdp.js("document.querySelector('[data-attn-ack-inp]')?.value"), "working on ticks")
        self.assertTrue(cdp.js("document.activeElement && document.activeElement.hasAttribute('data-attn-ack-inp')"), "input lost focus on refresh")

        # Untick member 0 while Ack form open -> label updates to 1; tick member 2 -> label updates to 2
        cdp.js("document.querySelectorAll('.attn-grp.open .attn-tick')[0].click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.attn-ack-lbl')?.textContent.includes('1')", timeout=5))
        cdp.js("document.querySelectorAll('.attn-grp.open .attn-tick')[2].click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.attn-ack-lbl')?.textContent.includes('2')", timeout=5))
        names_expected = cdp.js("[...document.querySelectorAll('.attn-grp.open .attn-tbl tbody tr')].filter(r => r.querySelector('.attn-tick').checked).map(r => r.querySelector('.attn-mlink > span:first-child').textContent)")
        self.assertEqual(len(names_expected), 2)

        cdp.js("document.querySelector('[data-attn-ack-save]').click()")
        self._wait_rev(cdp, 1)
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
        self._wait_rev(cdp, 2)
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


if __name__ == "__main__":
    unittest.main(verbosity=1)
