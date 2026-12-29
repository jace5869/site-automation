#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""1.204.0 Part B · Real-server Chrome browser test for VI & NetApp Needs attention actions.

Serves the real site_portal.make_handler with real HideStore on a temp dir, fed by
test_ops_glance_1890.fixture.make_rich_fixture() augmented with sister groups and new
hide kinds. Skips cleanly without headless Chrome or when DevTools sockets are blocked.
Placeholders only: SITEA, SITEB, corp.example.mil, 192.0.2.x, OPERATOR1, OPERATOR2, READER1.
"""
import base64
import datetime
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
    '.attn-bw', '.attn-bw-row', '.attn-ackform',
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


def _bind_local(handler_cls, start=19920, end=19985):
    last = None
    for port in range(start, end + 1):
        try:
            return ThreadingHTTPServer(("127.0.0.1", port), handler_cls)
        except OSError as exc:
            last = exc
    raise RuntimeError("No free port in %d..%d: %s" % (start, end, last))


def _make_augmented_view():
    view, fleet, db = glance.fixture.make_rich_fixture()
    vc = view["sources"]["vc:vc01.sitea.corp.example.mil"]["snap"]
    na = view["sources"]["ontap:na-sitea-01"]["snap"]
    # 2 busy hosts in SITEA-CL01 -> load group + hostcl rule scope
    vc["hosts"][0].update(cpu_pct=96.0, mem_pct=90.0)
    vc["hosts"][1].update(cpu_pct=94.0, mem_pct=89.0)
    # 2 snapshot-overflow volumes on svm_sitea_san -> snap group + snapsvm rule scope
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
    return view, fleet, db


class ViAttnBrowserTests(unittest.TestCase):
    def _start(self):
        tmp = tempfile.mkdtemp(prefix="vi-attn-1204-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, tmp, True)
        act_path = os.path.join(tmp, "actions.json")
        with open(act_path, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
        view, fleet, db = _make_augmented_view()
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
        state = {"user": OPERATOR1, "view": view, "fleet": fleet, "db": db}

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
                req = urllib.request.Request(
                    "http://127.0.0.1:%d%s" % (app_port, upstream),
                    data=body if self.command == "POST" else None,
                    headers=hdrs,
                    method=self.command,
                )
                try:
                    with urllib.request.urlopen(req, timeout=15) as resp:
                        raw = resp.read()
                        self.send_response(resp.status)
                        for k, v in resp.headers.items():
                            if k.lower() not in ("transfer-encoding", "connection", "content-length"):
                                self.send_header(k, v)
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                except urllib.error.HTTPError as exc:
                    raw = exc.read()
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

    def test_needs_attention_actions_and_fit(self):
        if not BROWSER:
            self.skipTest("no headless Chrome found")
        try:
            socket.socket().close()
        except PermissionError:
            self.skipTest("DevTools sockets blocked by sandbox")

        base_url, state, api_req = self._start()
        url = base_url + "/portal/ops"
        cdp = rf.CdpClient(BROWSER, width=1280, height=900)
        self.addCleanup(cdp.close)
        cdp.call("Runtime.enable")
        cdp.call("Log.enable")

        def wait_rev(expected):
            self.assertTrue(
                cdp.wait_js("window.__viOps && window.__viOps.getData() && window.__viOps.getData().hx && window.__viOps.getData().hx.revision === %d" % expected, timeout=10),
                "page did not reach rev %d" % expected,
            )
            time.sleep(0.15)

        def open_hide_pop_from_row(title_substr):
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
            # If floating menu opened, click "Hide or ignore this one"
            time.sleep(0.1)
            cdp.js("""(() => {
              const mi = [...document.querySelectorAll('.attn-menu .attn-mi')].find(b => b.textContent.includes('Hide or ignore'));
              if (mi) mi.click();
            })()""")
            self.assertTrue(cdp.wait_js("!!document.querySelector('.hx-pop')", timeout=10), "Hide pop-up did not open for %r" % title_substr)

        # Boot at 1280 light
        cdp.set_viewport(1280, 900)
        cdp.go(url + "#overview")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.attn-row').length >= 2 && document.querySelectorAll('.attn-grp').length >= 2", timeout=15))
        cdp.js("document.documentElement.setAttribute('data-theme', 'light')")
        time.sleep(0.15)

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

        # 2. Group opens and closes (member chips, worst value, member table, ticks, action bar)
        grp_info = cdp.js("""(() => {
          const g = [...document.querySelectorAll('.attn-grp')].find(x => x.innerText.includes('snapshot'));
          if (!g) return null;
          return {
            cnt: g.querySelector('.attn-cnt')?.textContent || '',
            chips: [...g.querySelectorAll('.attn-mchip')].map(c => c.textContent),
            hasWorst: !!g.querySelector('.attn-worst'),
            openBtn: g.querySelector('.attn-gtoggle')?.textContent || ''
          };
        })()""")
        self.assertIsNotNone(grp_info)
        self.assertEqual(grp_info["cnt"], "2")
        self.assertGreaterEqual(len(grp_info["chips"]), 2)
        self.assertTrue(grp_info["openBtn"])
        cdp.js("[...document.querySelectorAll('.attn-grp')].find(x => x.innerText.includes('snapshot')).querySelector('.attn-gtoggle').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-grp.open .attn-tbl')", timeout=10))
        open_txt = cdp.js("document.querySelector('.attn-grp.open').innerText")
        for want in ("NAME", "DETAIL", "SINCE", "Acknowledge ticked", "Hide ticked", "Hide all 2 like this"):
            self.assertIn(want, open_txt)
        self._assert_fit(cdp, "group-open-1280", 1280)

        # 7a. Pop-up stays open on scroll when opened from a group member bar ("Hide ticked")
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

        # 3. Acknowledge with a note -> row calm, red count & verdict change, screenshots at 1280 + 800, then Undo
        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('aggr1_ssd_a01')).querySelector('.attn-ack').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))
        cdp.js("""(() => {
          const inp = document.querySelector('[data-attn-ack-inp]');
          inp.value = 'SITEA ticket CHG-0000101';
          inp.dispatchEvent(new Event('input', {bubbles: true}));
          document.querySelector('[data-attn-ack-save]').click();
        })()""")
        wait_rev(1)
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-bw-row')", timeout=5))
        bw_txt = cdp.js("document.querySelector('.attn-bw').innerText")
        self.assertIn("aggr1_ssd_a01", bw_txt)
        self.assertIn(OPERATOR1, bw_txt)
        self.assertIn("SITEA ticket CHG-0000101", bw_txt)
        self.assertIn("Undo", bw_txt)
        self.assertIn("1 being worked", cdp.js("document.querySelector('.gl-verdict-sub').innerText"))
        st1, ops1 = api_req("/portal/api/ops", OPERATOR1)
        self.assertEqual(ops1["counts"]["p1"], p1_start - 1)
        # Save requested light screenshots at 1280 and 800 (active rows + Always shown + folded group + calm Being worked)
        self._assert_fit(cdp, "acked-1280-light", 1280)
        cdp.js("""(() => {
          const u = document.querySelector('.vp-undo');
          if (u) u.hidden = true;
          const a = document.querySelector('.a-attn');
          if (a) a.scrollIntoView({block: 'start'});
        })()""")
        cdp.set_viewport(1280, 1050)
        time.sleep(0.15)
        self._save_shot(cdp, "attn-1280-light.png")
        cdp.set_viewport(800, 1050)
        cdp.js("document.querySelector('.a-attn')?.scrollIntoView({block: 'start'})")
        time.sleep(0.2)
        self._assert_fit(cdp, "acked-800-light", 800)
        self._save_shot(cdp, "attn-800-light.png")
        # Also verify dark theme fit at 800
        cdp.set_viewport(800, 900)
        cdp.js("window.scrollTo(0, 0); document.documentElement.setAttribute('data-theme', 'dark')")
        time.sleep(0.15)
        self._assert_fit(cdp, "acked-800-dark", 800)
        cdp.js("document.documentElement.setAttribute('data-theme', 'light')")
        cdp.set_viewport(1280, 900)
        time.sleep(0.15)

        # TV view drops acknowledged P1 and has zero action buttons
        cdp.go(url + "?wall=1")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.a-wall')", timeout=10))
        self.assertEqual(cdp.js("document.querySelectorAll('.a-wall .attn-ack, .a-wall .attn-hide, .a-wall .attn-undo').length"), 0)
        self.assertNotIn("aggr1_ssd_a01", cdp.js("document.querySelector('.a-wall-list').innerText"))
        self._assert_fit(cdp, "wall-1280", 1280)
        cdp.go(url + "#overview")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-bw-row')", timeout=10))

        # 8. Reader without Hide right sees who/when/note and zero buttons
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
        wait_rev(2)
        self.assertFalse(cdp.js("!!document.querySelector('.attn-bw-row')"))
        self.assertEqual(api_req("/portal/api/ops", OPERATOR1)[1]["counts"]["p1"], p1_start)

        # 4. Ended acknowledgement line on red row (97% -> 99%)
        st_ag, ops_ag = api_req("/portal/api/ops", OPERATOR1)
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
        open_hide_pop_from_row("broken off")
        pop_txt = cdp.js("document.querySelector('.hx-pop').innerText")
        self.assertIn("30 days", pop_txt)
        self.assertNotIn("No end date", pop_txt)
        self.assertIn("Bring it back if it gets worse", pop_txt)
        # Scroll keeps normal-row pop-up open too
        cdp.js("window.scrollTo(0, 220)")
        time.sleep(0.12)
        self.assertTrue(cdp.js("!!document.querySelector('.hx-pop')"), "pop-up closed on scroll (normal row)")
        cdp.js("window.scrollTo(0, 0)")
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

        # 6. Hide a snapshot finding (only that finding goes; volume stays in NetApp), a copy, and a host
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
        time.sleep(0.25)
        self.assertEqual(api_req("/portal/api/ops", OPERATOR1)[1]["summary"]["volumes"], vols_before)

        # Hide one host (from P2 hosts busy group) -> stays on VMware tab; Not read unmanaged shows Always shown
        cdp.js("""(() => {
          const b = [...document.querySelectorAll('.a-foldbtn')].find(x => x.textContent.includes('other warning'));
          if (b && b.getAttribute('aria-expanded') === 'false') b.click();
        })()""")
        self.assertTrue(cdp.wait_js("!![...document.querySelectorAll('.attn-grp')].find(g => g.innerText.includes('hosts busy'))", timeout=10))
        # Not read SolarWinds row is correctly Always shown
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
        time.sleep(0.25)
        self.assertEqual(api_req("/portal/api/ops", OPERATOR1)[1]["summary"]["hosts_total"], hosts_before)

        # Shared list shows new groups and Rules tab shows new scopes with counts + preview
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
        cdp.js("location.hash='#overview'")
        time.sleep(0.15)

        # 9. Conflict 409 reloads list and says SA-HIDE-04
        st_b, ops_b = api_req("/portal/api/ops", OPERATOR2)
        cdp.js("[...document.querySelectorAll('.attn-row')].find(r => r.innerText.includes('aggr1_ssd_a01')).querySelector('.attn-ack').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-attn-ack-inp]')", timeout=5))
        other_row = next(c for c in ops_b["causes"] if c["obj_name"] == "esx03")
        st_w2, _ = api_req("/portal/api/ops/hide", OPERATOR2, {"op": "ack", "revision": ops_b["hx"]["revision"], "keys": [other_row["key"]], "note": "w2"})
        self.assertEqual(st_w2, 200)
        cdp.console_errors.clear()
        cdp.js("document.querySelector('[data-attn-ack-save]').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.attn-ack-err') && document.querySelector('.attn-ack-err').textContent.includes('SA-HIDE-04')", timeout=10))
        self._assert_fit(cdp, "conflict-409-1280", 1280, allow_409=True)


if __name__ == "__main__":
    unittest.main(verbosity=1)
