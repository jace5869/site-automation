#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""1.199.0 · Real-server Chrome seam test for Hide or ignore on VI & NetApp.

Starts the real site_portal.make_handler with real PinStore and real HideStore on a
temp folder, drives headless Chrome at 1280 and 800 against the real /api/ops,
/api/ops/hide, /api/ops/pins and /api/tofix endpoints (no mocked APIs).
Placeholders only: SITEA, corp.example.mil, 192.0.2.x, OPERATOR1, OPERATOR2, READER1.
"""
import datetime
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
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

import ops_hide as hx  # noqa: E402
import render_field_148 as rf  # noqa: E402
import site_portal as sp  # noqa: E402

BERLIN = ZoneInfo("Europe/Berlin")
BROWSER = rf.find_browser()
OPERATOR1 = "OPERATOR1"
OPERATOR2 = "OPERATOR2"
READER1 = "READER1"
BASE_NOW = time.time()

VC = "vc01.sitea.corp.example.mil"
CL = "na-sitea-01"
AGGR1_ID = CL + ":aggr1_sitea"
AGGR2_ID = CL + ":aggr2_sitea"
VOL_APP = CL + ":svm_app:vol_app_01"
VOL_LAB1 = CL + ":svm_lab:vol_lab_01"
VOL_LAB2 = CL + ":svm_lab:vol_lab_02"
VOL_PIN = CL + ":svm_app:vol_pin_01"
VOL_LUN = CL + ":svm_app:vol_lun_01"
LUN_OK = VOL_LUN + ":lun_ok"
LUN_BAD = VOL_LUN + ":lun_bad"
VOL_CRIT = CL + ":svm_app:vol_crit_01"
VOL_EXP = CL + ":svm_app:vol_exp_01"
VOL_TV = CL + ":svm_app:vol_tv_crit"
DS_PROD = VC + ":SITEA-DC:DS-SITEA-PROD01"

FIT_AND_CLIP_JS = r"""((w) => {
  const de = document.documentElement;
  const badInner = [];
  const sels = ['.gl-sheet', '.gl-sheet-body', '.hx-pop', '.hx-vs', '.hx-luns',
                '.pc-table', '.gl-tbl', '.hx-rulebar', '.hx-list', '.a-wall'];
  for (const sel of sels) {
    for (const el of document.querySelectorAll(sel)) {
      const st = getComputedStyle(el);
      if (el.hidden || st.display === 'none' || st.visibility === 'hidden' || el.offsetParent === null) continue;
      if (el.scrollWidth > el.clientWidth + 2) {
        badInner.push({sel, sw: el.scrollWidth, cw: el.clientWidth});
      }
    }
  }
  const clipped = [];
  for (const el of document.querySelectorAll('#vi-netapp td.num, #vi-netapp .pc-pct, #vi-netapp .gl-gauge-v, .gl-sheet td.num')) {
    if (!el.offsetWidth) continue;
    const cs = getComputedStyle(el);
    if (el.scrollWidth > el.clientWidth + 1 && cs.overflow !== 'visible') {
      clipped.push((el.className || el.tagName) + ':' + (el.textContent || '').trim().slice(0, 24));
    }
  }
  return {
    deSW: de.scrollWidth,
    vw: w,
    pageOverflow: de.scrollWidth > w + 1,
    badInner: badInner.slice(0, 8),
    clipped: clipped.slice(0, 6),
    chipCount: document.querySelectorAll('.hx-chip').length
  };
})"""


def _bind_local(handler_cls, start=19940, end=19985):
    last = None
    for port in range(start, end + 1):
        try:
            return ThreadingHTTPServer(("127.0.0.1", port), handler_cls)
        except OSError as exc:
            last = exc
    raise RuntimeError("No free port in %d..%d: %s" % (start, end, last))


def _make_view(now):
    gib = 1024 ** 3
    tib = 1024 ** 4
    vc_snap = {
        "version": "8.0.3",
        "build": "24022515",
        "cert_days": 120,
        "svc_health": "green",
        "clusters": [
            {"id": "cl1", "name": "SITEA-CL1", "datacenter": "SITEA-DC", "ha": True, "drs": True},
        ],
        "hosts": [
            {"name": "esx01.sitea.corp.example.mil", "cluster": "SITEA-CL1", "datacenter": "SITEA-DC",
             "state": "green", "power": "poweredOn", "conn": "connected", "maint": False,
             "cpu_pct": 32.0, "mem_pct": 48.0, "vms": ["app01"], "version": "8.0.3"},
            {"name": "esx02.sitea.corp.example.mil", "cluster": "SITEA-CL1", "datacenter": "SITEA-DC",
             "state": "green", "power": "poweredOn", "conn": "connected", "maint": False,
             "cpu_pct": 28.0, "mem_pct": 41.0, "vms": [], "version": "8.0.3"},
        ],
        "datastores": [
            {"name": "DS-SITEA-PROD01", "datacenter": "SITEA-DC", "type": "NFS", "accessible": True,
             "capacity": 5 * tib, "free": 1500 * gib, "hosts": ["esx01.sitea.corp.example.mil"],
             "mount_path": "/vol/vol_app_01", "nas_host": "192.0.2.10"},
            {"name": "DS-LAB-01", "datacenter": "SITEA-DC", "type": "NFS", "accessible": True,
             "capacity": 2 * tib, "free": 300 * gib, "hosts": ["esx01.sitea.corp.example.mil"],
             "mount_path": "/vol/vol_lab_01", "nas_host": "192.0.2.10"},
            {"name": "DS-LAB-02", "datacenter": "SITEA-DC", "type": "NFS", "accessible": True,
             "capacity": 2 * tib, "free": 1200 * gib, "hosts": ["esx02.sitea.corp.example.mil"],
             "mount_path": "/vol/vol_lab_02", "nas_host": "192.0.2.10"},
        ],
        "vms": [
            {"name": "app01", "power": "poweredOn", "host": "esx01.sitea.corp.example.mil",
             "cluster": "SITEA-CL1", "datastores": ["DS-SITEA-PROD01"]},
        ],
        "vc_alarms": [],
    }
    na_snap = {
        "cluster": CL,
        "version": "9.14.1",
        "nodes": [
            {"name": CL + "a", "state": "up", "partner": CL + "b", "takeover_ok": True, "failed_disks": 0, "spares": 4},
            {"name": CL + "b", "state": "up", "partner": CL + "a", "takeover_ok": True, "failed_disks": 0, "spares": 4},
        ],
        "aggrs": [
            {"name": "aggr1_sitea", "node": CL + "a", "size": 10 * tib, "used": 10000 * gib},
            {"name": "aggr2_sitea", "node": CL + "b", "size": 10 * tib, "used": 6000 * gib},
        ],
        "volumes": [
            {"name": "vol_app_01", "svm": "svm_app", "aggr": "aggr2_sitea", "size": 2 * tib, "used": 1740 * gib, "state": "online", "proto": "nfs"},
            {"name": "vol_lab_01", "svm": "svm_lab", "aggr": "aggr2_sitea", "size": 2 * tib, "used": 800 * gib, "state": "online", "proto": "nfs"},
            {"name": "vol_lab_02", "svm": "svm_lab", "aggr": "aggr2_sitea", "size": 2 * tib, "used": 1720 * gib, "state": "online", "proto": "nfs"},
            {"name": "vol_pin_01", "svm": "svm_app", "aggr": "aggr2_sitea", "size": 2 * tib, "used": 1300 * gib, "state": "online", "proto": "nfs"},
            {"name": "vol_lun_01", "svm": "svm_app", "aggr": "aggr2_sitea", "size": 4 * tib, "used": 2000 * gib, "state": "online", "proto": "iscsi"},
            {"name": "vol_crit_01", "svm": "svm_app", "aggr": "aggr2_sitea", "size": 2 * tib, "used": 1100 * gib, "state": "online", "proto": "nfs"},
            {"name": "vol_exp_01", "svm": "svm_app", "aggr": "aggr2_sitea", "size": 2 * tib, "used": 1700 * gib, "state": "online", "proto": "nfs"},
            {"name": "vol_tv_crit", "svm": "svm_app", "aggr": "aggr2_sitea", "size": 2 * tib, "used": 1960 * gib, "state": "online", "proto": "nfs"},
        ],
        "luns": [
            {"volume": "vol_lun_01", "svm": "svm_app", "path": "/vol/vol_lun_01/lun_ok", "state": "online", "size": 1 * tib, "used": 400 * gib},
            {"volume": "vol_lun_01", "svm": "svm_app", "path": "/vol/vol_lun_01/lun_bad", "state": "offline", "size": 1 * tib, "used": 600 * gib},
        ],
        "snapmirror": [],
    }
    return {
        "sources": {
            "vcenter:" + VC: {"kind": "vcenter", "name": VC, "at": now, "state": "ok", "snap": vc_snap},
            "ontap:" + CL: {"kind": "ontap", "name": CL, "at": now, "state": "ok", "snap": na_snap},
        }
    }


class ViHideSeamTests(unittest.TestCase):
    def _start(self):
        tmp = tempfile.mkdtemp(prefix="vi-hide-seam-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, tmp, True)
        act_path = os.path.join(tmp, "actions.json")
        with open(act_path, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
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
            "PORTAL_SITE_PATTERN": "(SITEA)",
        }
        cfg = sp.Config(env)
        portal = sp.Portal(cfg, log=sp.Log(os.path.join(tmp, "log.jsonl")), cache_catalog=False, start_ad=False)
        state = {"user": OPERATOR1, "now": BASE_NOW, "view": _make_view(BASE_NOW)}

        class FakeCollector:
            def view(self):
                fresh = time.time()
                for s in state["view"]["sources"].values():
                    s["at"] = fresh
                return state["view"]

        wall = SimpleNamespace(collector=FakeCollector(), lock=threading.Lock(), viewed=lambda: None, fleet=None)
        handler = sp.make_handler(cfg, portal, os.path.join(FILES, "static"), wall=wall)
        portal.ops_hide.now_fn = lambda: state["now"]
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

        return "http://127.0.0.1:%d" % front_port, portal, state, api_req

    def test_real_server_seam_flows(self):
        if not BROWSER:
            self.skipTest("no headless Chrome found")
        try:
            socket.socket().close()
        except PermissionError:
            self.skipTest("DevTools sockets blocked by sandbox")

        base_url, portal, state, api_req = self._start()
        url = base_url + "/portal/ops"
        cdp = rf.CdpClient(BROWSER, width=1280, height=900)
        self.addCleanup(cdp.close)
        cdp.call("Runtime.enable")
        cdp.call("Log.enable")
        cdp.console_errors.clear()

        def wait_api_sync(label, vw=1280, allow_409=False, check_gauges=True, check_wall=False):
            st, ops = api_req("/portal/api/ops", state["user"])
            self.assertEqual(st, 200)
            st2, tofix = api_req("/portal/api/tofix", state["user"])
            self.assertEqual(st2, 200)
            rev = ops["hx"]["revision"]
            n = ops["hx"]["n"]
            self.assertTrue(
                cdp.wait_js(
                    "window.__viOps && window.__viOps.getData() && window.__viOps.getData().hx && window.__viOps.getData().hx.revision === %d" % rev,
                    timeout=10,
                ),
                "%s: page did not sync to rev %d" % (label, rev),
            )
            time.sleep(0.15)
            dom = cdp.js("""(() => {
              const chip = document.querySelector('.hx-chip');
              const ov = document.querySelector('.gl-tab[data-tab="overview"]');
              const na = document.querySelector('.gl-tab[data-tab="netapp"]');
              const vm = document.querySelector('.gl-tab[data-tab="vmware"]');
              const gAg = document.querySelector('[data-gauge="aggr"]');
              const gDs = document.querySelector('[data-gauge="ds"]');
              const vd = document.querySelector('.gl-verdict-p');
              return {
                chip: chip ? chip.textContent : '',
                ov: ov ? ov.textContent : '',
                na: na ? na.textContent : '',
                vm: vm ? vm.textContent : '',
                gAg: gAg ? gAg.textContent : '',
                gDs: gDs ? gDs.textContent : '',
                verdict: vd ? vd.textContent : '',
              };
            })()""")
            if not check_wall:
                if n["hidden"] + n["ignored"] == 0:
                    self.assertIn("Nothing hidden", dom["chip"], "%s chip: %r" % (label, dom["chip"]))
                else:
                    self.assertIn("%d hidden" % n["hidden"], dom["chip"], "%s chip: %r" % (label, dom["chip"]))
                    if n["ignored"]:
                        self.assertIn("%d ignored" % n["ignored"], dom["chip"], "%s chip: %r" % (label, dom["chip"]))
                if n["critKept"]:
                    self.assertIn("%d critical kept out of sight" % n["critKept"], dom["chip"], "%s critKept: %r" % (label, dom["chip"]))
                self.assertIn("%d aggregate" % ops["summary"]["aggregates"], dom["na"], "%s na tab: %r" % (label, dom["na"]))
                self.assertIn("%d volume" % ops["summary"]["volumes"], dom["na"], "%s na tab: %r" % (label, dom["na"]))
                self.assertIn("%d datastore" % ops["summary"]["datastores"], dom["vm"], "%s vm tab: %r" % (label, dom["vm"]))
                if ops["counts"]["p1"]:
                    self.assertIn("%d critical" % ops["counts"]["p1"], dom["ov"], "%s ov p1: %r" % (label, dom["ov"]))
                if ops["counts"]["p2"]:
                    self.assertIn("%d warning" % ops["counts"]["p2"], dom["ov"], "%s ov p2: %r" % (label, dom["ov"]))
                if dom["verdict"]:
                    self.assertEqual(dom["verdict"].strip(), ops["verdict"]["text"].strip(), "%s verdict mismatch" % label)
            if check_gauges and dom["gAg"] and ops["fullest"]["aggr"]:
                win_ag = next(a for a in ops["netapp"]["aggregates"] if a["id"] == ops["fullest"]["aggr"])
                self.assertIn(win_ag["name"], dom["gAg"], "%s fullest aggr: %r" % (label, dom["gAg"]))
            if check_gauges and dom["gDs"] and ops["fullest"]["ds"]:
                win_ds = next(d for d in ops["datastores"] if d["id"] == ops["fullest"]["ds"])
                self.assertIn(win_ds["name"], dom["gDs"], "%s fullest ds: %r" % (label, dom["gDs"]))
            fit = cdp.js("%s(%d)" % (FIT_AND_CLIP_JS, vw))
            self.assertFalse(fit["pageOverflow"], "%s %dpx page overflow: %s" % (label, vw, fit))
            self.assertEqual(fit["badInner"], [], "%s %dpx inner overflow: %s" % (label, vw, fit))
            self.assertEqual(fit["clipped"], [], "%s %dpx clipped nums: %s" % (label, vw, fit))
            if not check_wall:
                self.assertEqual(fit["chipCount"], 1, "%s chip count: %s" % (label, fit))
            errs = [e for e in cdp.console_errors if not (allow_409 and "409" in e)]
            self.assertEqual(errs, [], "%s console errors: %s" % (label, errs))
            return ops, tofix

        def wait_rev(expected):
            self.assertTrue(
                cdp.wait_js("window.__viOps && window.__viOps.getData() && window.__viOps.getData().hx && window.__viOps.getData().hx.revision === %d" % expected, timeout=10),
                "expected rev %d" % expected,
            )

        def open_pop_save(kind, oid, mode="hide", reason="test", until="", crit="back"):
            sel = '[data-hx-open="%s|%s"]' % (kind, oid)
            self.assertTrue(cdp.wait_js("!!document.querySelector(%s)" % json.dumps(sel), timeout=10), "missing %s" % sel)
            cdp.js("document.querySelector(%s).click()" % json.dumps(sel))
            self.assertTrue(cdp.wait_js("!!document.querySelector('.hx-pop')", timeout=10))
            cdp.js("""(() => {
              const p = document.querySelector('.hx-pop');
              const m = p.querySelector('input[type="radio"][value=%s]');
              if (m && !m.disabled) { m.checked = true; m.dispatchEvent(new Event('change', {bubbles: true})); }
              const r = p.querySelector('select[aria-label="Why"]');
              r.value = %s; r.dispatchEvent(new Event('change', {bubbles: true}));
              const u = p.querySelector('select[aria-label="Until"]');
              u.value = %s; u.dispatchEvent(new Event('change', {bubbles: true}));
              const c = p.querySelector('.hx-switch input[type="checkbox"]');
              const want = %s;
              if (c.checked !== want) { c.checked = want; c.dispatchEvent(new Event('change', {bubbles: true})); }
            })()""" % (json.dumps(mode), json.dumps(reason), json.dumps(until), "true" if crit == "back" else "false"))
            fit = cdp.js("%s(%d)" % (FIT_AND_CLIP_JS, 1280))
            self.assertFalse(fit["pageOverflow"], "pop overflow: %s" % fit)
            self.assertEqual(fit["badInner"], [], "pop inner overflow: %s" % fit)
            cdp.js("[...document.querySelectorAll('.hx-pop button')].find(b => b.textContent.includes('Save for the team')).click()")

        # Boot at 1280
        cdp.set_viewport(1280, 900)
        cdp.go(url + "#overview")
        ops0, tf0 = wait_api_sync("boot-overview-1280")
        self.assertEqual(ops0["fullest"]["aggr"], AGGR1_ID)

        # 1. Hide a volume (vol_app_01), verify sync, click 6 s Undo toast
        cdp.js("location.hash='#netapp'")
        self.assertTrue(cdp.wait_js("!!document.querySelector('#vp-vols')", timeout=10))
        open_pop_save("vol", VOL_APP, mode="hide", reason="test", crit="stay")
        wait_rev(1)
        self.assertTrue(cdp.wait_js("!!document.querySelector('.vp-undo:not([hidden]) button')", timeout=5))
        ops1, tf1 = wait_api_sync("step1-hide-vol")
        self.assertEqual(ops1["hx"]["n"]["hidden"], 1)
        self.assertEqual(ops1["summary"]["volumes"], ops0["summary"]["volumes"] - 1)
        cdp.js("document.querySelector('.vp-undo button').click()")
        wait_rev(2)
        ops1u, _ = wait_api_sync("step1-undo-vol")
        self.assertEqual(ops1u["hx"]["n"]["hidden"], 0)
        self.assertEqual(ops1u["summary"]["volumes"], ops0["summary"]["volumes"])

        # 2. Ignore an aggregate (aggr1_sitea, 92% crit) -> verdict, tiles, gauges, To fix change & match API
        cdp.js("location.hash='#netapp'")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-hx-open=\"aggr|%s\"]')" % AGGR1_ID, timeout=10))
        open_pop_save("aggr", AGGR1_ID, mode="ignore", reason="retire", crit="stay")
        wait_rev(3)
        cdp.js("location.hash='#overview'")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-gauge=\"aggr\"]')", timeout=10))
        ops2, tf2 = wait_api_sync("step2-ignore-aggr")
        self.assertEqual(ops2["fullest"]["aggr"], AGGR2_ID)
        self.assertEqual(ops2["hx"]["n"]["ignored"], 1)
        self.assertEqual(ops2["hx"]["n"]["critKept"], 1)
        self.assertLess(tf2["n"], tf0["n"])
        # Verify Overview center tile matches API center_health
        ch_dom = cdp.js("""(() => {
          const card = document.querySelector('[data-center="SITEA"]') || document.querySelector('.gl-center');
          return card ? card.innerText : '';
        })()""")
        ch_api = ops2["center_health"][0]
        if ch_api["p1"]:
            self.assertIn("%d critical" % ch_api["p1"], ch_dom)
        if ch_api["p2"]:
            self.assertIn("%d warning" % ch_api["p2"], ch_dom)
        # Verify 800 px fit on Overview, NetApp, VMware
        cdp.set_viewport(800, 900)
        wait_api_sync("step2-overview-800", vw=800)
        cdp.js("location.hash='#vmware'")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.hx-ds-rulebar')", timeout=10))
        wait_api_sync("step2-vmware-800", vw=800, check_gauges=False)
        cdp.js("location.hash='#netapp'")
        self.assertTrue(cdp.wait_js("!!document.querySelector('#vp-vols')", timeout=10))
        wait_api_sync("step2-netapp-800", vw=800, check_gauges=False)
        cdp.set_viewport(1280, 900)

        # 3. Rule from "Make these N a rule" with real server preview
        cdp.js("location.hash='#netapp/list/svm%3Dsvm_lab'")
        self.assertTrue(cdp.wait_js("!!document.querySelector('#vp-vols .hx-rbar-btn')", timeout=10))
        self.assertIn("Make these 2 a rule", cdp.js("document.querySelector('#vp-vols .hx-rbar-btn').textContent"))
        cdp.js("document.querySelector('#vp-vols .hx-rbar-btn').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('#hx-rule-preview-box') && document.querySelector('#hx-rule-preview-box').textContent.includes('Covers 2 now')", timeout=10))
        pv_txt = cdp.js("document.querySelector('#hx-rule-preview-box').innerText")
        self.assertIn("vol_lab_01", pv_txt)
        self.assertIn("vol_lab_02", pv_txt)
        cdp.js("""(() => {
          const s = document.querySelector('#hx-rule-form-wrap select[aria-label="Why"]');
          s.value = 'test'; s.dispatchEvent(new Event('change', {bubbles: true}));
          [...document.querySelectorAll('#hx-rule-form-wrap button')].find(b => b.textContent.includes('Save the rule')).click();
        })()""")
        wait_rev(4)
        ops3, _ = wait_api_sync("step3-rule-svm")
        self.assertEqual(ops3["hx"]["n"]["rules"], 1)
        self.assertEqual(ops3["hx"]["n"]["ignored"], 3)

        # 4. "Not this one" on the rule for vol_lab_01
        self.assertTrue(cdp.wait_js("!!document.querySelector('.hx-rule button')", timeout=10))
        cdp.js("[...document.querySelectorAll('.hx-rule button')].find(b => b.textContent.includes('Not this one')).click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.hx-rule-cov-row button')", timeout=10))
        cdp.js("""(() => {
          const rows = [...document.querySelectorAll('.hx-rule-cov-row')];
          const hit = rows.find(r => r.textContent.includes('vol_lab_01'));
          hit.querySelector('button').click();
        })()""")
        wait_rev(5)
        ops4, _ = wait_api_sync("step4-not-this-one")
        self.assertEqual(ops4["hx"]["n"]["ignored"], 2)

        # 5. Pinned object: pin via real API -> Hide refused (409 SA-HIDE-05) -> Ignore works -> two-step Unpin and hide
        st_pin, pin_out = api_req("/portal/api/ops/pins", OPERATOR1, {"op": "add", "items": [{"kind": "vol", "id": VOL_PIN}]})
        self.assertEqual(st_pin, 200)
        st_ref, ref_out = api_req("/portal/api/ops/hide", OPERATOR1, {
            "op": "set", "revision": ops4["hx"]["revision"], "items": [{"kind": "vol", "id": VOL_PIN}],
            "mode": "hide", "reason": "test", "note": "", "until": "", "crit": "stay",
        })
        self.assertEqual(st_ref, 409)
        self.assertEqual(ref_out["code"], "SA-HIDE-05")
        cdp.js("window.__viOps.refresh()")
        cdp.js("location.hash='#netapp/vol/%s'" % VOL_PIN.replace(":", "%3A"))
        # the refresh is not awaited: open the pop only once the sheet shows the pin
        self.assertTrue(cdp.wait_js(
            "(() => { const b = document.querySelector('.gl-sheet [data-hx-open=\"vol|%s\"]');"
            " return !!b && b.title.indexOf('Pinned') === 0; })()" % VOL_PIN, timeout=10))
        cdp.js("document.querySelector('.gl-sheet [data-hx-open=\"vol|%s\"]').click()" % VOL_PIN)
        self.assertTrue(cdp.wait_js("!!document.querySelector('.hx-pop')", timeout=10))
        self.assertTrue(cdp.js("document.querySelector('.hx-pop input[value=\"hide\"]').disabled"))
        self.assertIn("Pinned: unpin first", cdp.js("document.querySelector('.hx-pop').innerText"))
        # Ignore works while pinned
        cdp.js("""(() => {
          const p = document.querySelector('.hx-pop');
          const r = p.querySelector('select[aria-label="Why"]');
          r.value = 'team'; r.dispatchEvent(new Event('change', {bubbles: true}));
          [...p.querySelectorAll('button')].find(b => b.textContent.includes('Save for the team')).click();
        })()""")
        wait_rev(6)
        ops5a, _ = wait_api_sync("step5-ignore-pinned")
        self.assertEqual(len(portal.ops_pins.read()["pins"]), 1)
        # Now reopen and do two-step Unpin and hide
        self.assertTrue(cdp.wait_js("!!document.querySelector('.gl-sheet [data-hx-open=\"vol|%s\"]')" % VOL_PIN, timeout=10))
        cdp.js("document.querySelector('.gl-sheet [data-hx-open=\"vol|%s\"]').click()" % VOL_PIN)
        self.assertTrue(cdp.wait_js("!!document.querySelector('.hx-pop')", timeout=10))
        cdp.js("[...document.querySelectorAll('.hx-pop button')].find(b => b.textContent.includes('Unpin and hide')).click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.hx-pop').innerText.includes('Step 1: Unpin')", timeout=10))
        cdp.js("[...document.querySelectorAll('.hx-pop button')].find(b => b.textContent.includes('Confirm: unpin then hide')).click()")
        wait_rev(7)
        self.assertEqual(portal.ops_pins.read()["pins"], [])
        ops5b, _ = wait_api_sync("step5-unpin-and-hide")
        self.assertEqual(ops5b["hx"]["n"]["hidden"], 1)

        # 6. LUN inside its volume panel (hide lun_bad, unfold hidden LUN, real detail loads cleanly)
        cdp.js("location.hash='#netapp/vol/%s'" % VOL_LUN.replace(":", "%3A"))
        self.assertTrue(cdp.wait_js("!!document.querySelector('.gl-sheet [data-hx-open=\"lun|%s\"]')" % LUN_BAD, timeout=10))
        open_pop_save("lun", LUN_BAD, mode="hide", reason="copy", crit="stay")
        wait_rev(8)
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-hx-lunfold=\"%s\"]')" % VOL_LUN, timeout=10))
        self.assertIn("1 hidden LUN", cdp.js("document.querySelector('[data-hx-lunfold=\"%s\"]').textContent" % VOL_LUN))
        cdp.js("document.querySelector('[data-hx-lunfold=\"%s\"]').click()" % VOL_LUN)
        self.assertTrue(cdp.wait_js("document.querySelector('.gl-sheet').innerText.includes('/vol/vol_lun_01/lun_bad')", timeout=10))
        ops6, _ = wait_api_sync("step6-lun-hide")
        self.assertEqual(ops6["hx"]["n"]["hidden"], 2)
        cdp.set_viewport(800, 900)
        wait_api_sync("step6-lun-hide-800", vw=800, check_gauges=False)
        cdp.set_viewport(1280, 900)

        # 7. Critical comes back (hide vol_crit_01 with crit=back, raise to 95%, refresh)
        st_c, _ = api_req("/portal/api/ops/hide", OPERATOR1, {
            "op": "set", "revision": ops6["hx"]["revision"], "items": [{"kind": "vol", "id": VOL_CRIT}],
            "mode": "hide", "reason": "test", "note": "", "until": "", "crit": "back",
        })
        self.assertEqual(st_c, 200)
        for v in state["view"]["sources"]["ontap:" + CL]["snap"]["volumes"]:
            if v["name"] == "vol_crit_01":
                v["used"] = 1950 * (1024 ** 3)  # 95% -> critical
        cdp.js("window.__viOps.refresh()")
        self.assertTrue(
            cdp.wait_js("window.__viOps.getData().hx.n.back >= 1", timeout=10),
            "critical volume did not come back",
        )
        ops7, _ = wait_api_sync("step7-crit-back")
        self.assertEqual(ops7["hx"]["n"]["back"], 1)
        cdp.js("location.hash='#netapp/hidden/objects'")
        self.assertTrue(cdp.wait_js("document.querySelector('.gl-sheet').innerText.includes('Back: critical')", timeout=10))
        # Reset vol_crit_01 back to 55% so TV cue stays isolated later
        for v in state["view"]["sources"]["ontap:" + CL]["snap"]["volumes"]:
            if v["name"] == "vol_crit_01":
                v["used"] = 1100 * (1024 ** 3)
        cdp.js("window.__viOps.refresh()")
        time.sleep(0.2)

        # 8. End date passes (hide vol_exp_01 until tomorrow, advance Berlin clock 2 days)
        st_cur, ops_cur = api_req("/portal/api/ops", OPERATOR1)
        tomorrow = (datetime.datetime.fromtimestamp(state["now"], BERLIN).date() + datetime.timedelta(days=1)).isoformat()
        st_e, _ = api_req("/portal/api/ops/hide", OPERATOR1, {
            "op": "set", "revision": ops_cur["hx"]["revision"], "items": [{"kind": "vol", "id": VOL_EXP}],
            "mode": "ignore", "reason": "test", "note": "", "until": tomorrow, "crit": "back",
        })
        self.assertEqual(st_e, 200)
        state["now"] += 2 * 86400
        cdp.js("window.__viOps.refresh()")
        cdp.js("location.hash='#netapp/hidden/history'")
        self.assertTrue(
            cdp.wait_js("document.querySelector('.gl-sheet') && document.querySelector('.gl-sheet').innerText.includes('End date passed')", timeout=10),
            "History did not show End date passed",
        )
        wait_api_sync("step8-expired")

        # 9. Reader without Hide right (no buttons, list + who/why shown)
        state["user"] = READER1
        cdp.go("about:blank")
        cdp.go(url + "#netapp/hidden/objects")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.hx-ro')", timeout=10))
        ro_txt = cdp.js("document.querySelector('.gl-sheet').innerText")
        self.assertIn("You can look, not change. Ask Team Ops for Hide in Admin > Access.", ro_txt)
        self.assertIn(OPERATOR1, ro_txt)
        self.assertFalse(cdp.js("[...document.querySelectorAll('.gl-sheet button')].some(b => /Bring back|Add a rule|Save|Change/.test(b.textContent))"))
        wait_api_sync("step9-reader")
        # Also verify 800 px fit on reader sheet
        cdp.set_viewport(800, 900)
        wait_api_sync("step9-reader-800", vw=800)
        cdp.set_viewport(1280, 900)

        # 10. 409 from a second writer (OPERATOR2 saves while OPERATOR1 pop-up is open)
        state["user"] = OPERATOR1
        cdp.go("about:blank")
        cdp.go(url + "#netapp")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-hx-open=\"vol|%s\"]')" % VOL_APP, timeout=10))
        cdp.js("document.querySelector('[data-hx-open=\"vol|%s\"]').click()" % VOL_APP)
        self.assertTrue(cdp.wait_js("!!document.querySelector('.hx-pop')", timeout=10))
        st_b, ops_b = api_req("/portal/api/ops", OPERATOR2)
        st_w2, _ = api_req("/portal/api/ops/hide", OPERATOR2, {
            "op": "set", "revision": ops_b["hx"]["revision"], "items": [{"kind": "vol", "id": VOL_TV}],
            "mode": "hide", "reason": "ticket", "note": "", "until": "", "crit": "stay",
        })
        self.assertEqual(st_w2, 200)
        cdp.console_errors.clear()
        cdp.js("""(() => {
          const p = document.querySelector('.hx-pop');
          const r = p.querySelector('select[aria-label="Why"]');
          r.value = 'copy'; r.dispatchEvent(new Event('change', {bubbles: true}));
          [...p.querySelectorAll('button')].find(b => b.textContent.includes('Save for the team')).click();
        })()""")
        self.assertTrue(
            cdp.wait_js("document.querySelector('.hx-pop .hx-pop-err') && document.querySelector('.hx-pop .hx-pop-err').textContent.includes('SA-HIDE-04')", timeout=10),
            "409 conflict banner missing",
        )
        err_txt = cdp.js("document.querySelector('.hx-pop .hx-pop-err').textContent")
        self.assertNotIn("SA-HIDE-04: SA-HIDE-04:", err_txt)
        wait_api_sync("step10-conflict-409", allow_409=True)
        cdp.console_errors.clear()

        # 11. TV view at 1280 and 800 with red "critical kept out of sight" cue
        for vw in (1280, 800):
            cdp.set_viewport(vw, 900)
            cdp.go(url + "?wall=1")
            self.assertTrue(cdp.wait_js("!!document.querySelector('.hx-wall-crit')", timeout=10))
            wall_txt = cdp.js("document.querySelector('.a-wall').innerText")
            self.assertIn("critical kept out of sight", wall_txt)
            wait_api_sync("step11-tv-%d" % vw, vw=vw, check_wall=True)


if __name__ == "__main__":
    unittest.main(verbosity=1)
