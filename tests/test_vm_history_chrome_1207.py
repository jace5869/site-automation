#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""1.207.0 (daily-only): Real-server headless Chrome tests for VM history (K1-K3, F7-F10).

Covers:
- No auto-refresh of history; visible "History updates once a night" + Refresh button.
- List windows 7/30 d only (no 100 d); sheet ranges 7/30/100 d only (no 24 h).
- Only 2 tabs on VM sheet (Overview, Over time); no Same host; "Daily values." shown once;
  no "click a day" cue; no pointer cursor on daily chart, daily table rows, or event rows.
- F7: Discarded VM range / list center requests leave NO empty cache entry, are retried,
  and never render data for the wrong (vm, range, center).
- F8: Taken back focus chart, legend, and hover readout all use daily busiest (max).
- F9: Opening #rightsize/vm/<id> for a VM beyond ROW_LIMIT fetches that single row.
- F10: Long 41-char VM name wraps in host sheet grid cell (no ellipsis) at 1280 and 800 px.
- Zero horizontal scroll at 1280 and 800 px light + dark.
"""
import datetime as dt
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import shutil
import socket
import sqlite3
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = os.path.join(REPO, "roles", "site_portal_stack", "files")
STATIC = os.path.join(FILES, "static")
for _p in (FILES, os.path.join(REPO, "plugins", "module_utils"), os.path.join(REPO, "plugins", "filter"),
           os.path.join(REPO, "roles", "vmware_vm", "module_utils"),
           os.path.join(REPO, "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import render_field_148 as rf  # noqa: E402
import site_portal as sp  # noqa: E402
import site_vm_rightsize_db as rs_db  # noqa: E402
import test_vm_history_1207 as hunit  # noqa: E402
import test_vm_rightsize_tab as rs_test  # noqa: E402

BROWSER = rf.find_browser()
ALLOW_SKIP = os.environ.get("ALLOW_SKIP_BROWSER") == "1"
OPERATOR1 = "OPERATOR.ONE.C.1111111111"
VC_A_NAME = hunit.VC_A_NAME
VC_A_UUID = hunit.VC_A_UUID
VC_B_NAME = hunit.VC_B_NAME
VC_B_UUID = hunit.VC_B_UUID
LONG_VM_NAME = hunit.LONG_VM_NAME

FIT_JS = r"""((vw) => {
  const de = document.documentElement;
  const badInner = [];
  const sels = [
    '.vmh-top', '.vmh-top-sum', '.vmh-vsec', '.vmh-vtools', '.vmh-vrow',
    '.vmh-chips', '.vmh-tbl-wrap', '.vmh-src', '.vmh-src-bar',
    '.gl-sheet', '.gl-sheet-body', '.vmh-history', '.vmh-tabs', '.vmh-panel',
    '.vmh-ov-grid', '.vmh-jump-card', '.vmh-sizing', '.vmh-focus-card',
    '.vmh-strips', '.vmh-strip', '.vmh-readout',
    '.vmh-dtbl', 'td', 'th', '.gl-name', '.gl-vmname.vmh-link'
  ];
  for (const sel of sels) {
    for (const el of document.querySelectorAll(sel)) {
      const st = getComputedStyle(el);
      if (el.hidden || st.display === 'none' || st.visibility === 'hidden' || el.offsetParent === null) continue;
      if (el.scrollWidth > el.clientWidth + 2) {
        badInner.push({sel, sw: el.scrollWidth, cw: el.clientWidth, txt: (el.textContent || '').trim().slice(0, 48)});
      }
    }
  }
  return {deSW: de.scrollWidth, vw, pageOverflow: de.scrollWidth > vw + 1, badInner: badInner.slice(0, 12)};
})"""


def _make_rich_history():
    db = hunit.SqliteMetricsDb()
    now_dt = dt.datetime.now(dt.timezone.utc)
    today_utc = now_dt.date()
    today_slots = max(12, min(288, (now_dt.hour * 3600 + now_dt.minute * 60) // 300 + 1))
    batch = {}
    vms_a = []

    def slot_map(val, n=288, skip=()):
        return {i: val for i in range(n) if i not in skip}

    for i in range(10):
        d = today_utc - dt.timedelta(days=i)
        n = today_slots if i == 0 else 288
        old_c = 4 if i >= 3 else 8
        old_m = 32768
        skip = tuple(range(96, 136)) if i == 1 else ()
        batch[(VC_A_UUID, "vm-long", d, 300)] = (
            dict(name=LONG_VM_NAME, cpus=old_c, memory_mb=old_m, host_mhz=2500,
                 cpu_limit_mhz=4000, mem_limit_mb=-1,
                 boot_time=(dt.datetime.combine(d, dt.time(2, 15), tzinfo=dt.timezone.utc).isoformat().replace("+00:00", "Z") if i == 2 else "")),
            dict(cpu=slot_map(9200, n=n, skip=skip), mhz=slot_map(9200, n=n, skip=skip),
                 ready=slot_map(old_c * 2200, n=n, skip=skip), mem=slot_map(8400, n=n, skip=skip),
                 consumed=slot_map(14000 * 1024, n=n, skip=skip),
                 balloon=slot_map(256 * 1024, n=n, skip=skip),
                 swapped=slot_map(128 * 1024, n=n, skip=skip),
                 maxlimited=slot_map(15000, n=n, skip=skip)),
        )
    vms_a.append({
        "id": "vm-102", "name": LONG_VM_NAME, "vm_uuid": "vm-long",
        "host": "esx01.sitea.corp.example.mil", "power": "poweredOn",
        "vcpu": 8, "mem_mb": 32768, "cpu_limit_mhz": 4000, "mem_limit_mb": -1,
        "svc": "Enterprise Database", "pri": "P1", "das_protected": True,
    })

    for i in range(10):
        d = today_utc - dt.timedelta(days=i)
        n = today_slots if i == 0 else 288
        batch[(VC_A_UUID, "vm-peer", d, 300)] = (
            dict(name="sitea-peer01", cpus=4, memory_mb=16384, host_mhz=2500, cpu_limit_mhz=-1, mem_limit_mb=-1),
            dict(cpu={s: 3000 + (s % 24) * 150 for s in range(n)},
                 mhz={s: 3000 + (s % 24) * 150 for s in range(n)},
                 ready=slot_map(4 * 2500, n=n), mem=slot_map(4800, n=n),
                 consumed=slot_map(6000 * 1024, n=n), balloon=slot_map(0, n=n), swapped=slot_map(0, n=n)),
        )
    vms_a.append({
        "id": "vm-103", "name": "sitea-peer01", "vm_uuid": "vm-peer",
        "host": "esx01.sitea.corp.example.mil", "power": "poweredOn",
        "vcpu": 4, "mem_mb": 16384, "cpu_limit_mhz": -1, "mem_limit_mb": -1,
        "svc": "Portal API", "pri": "P2", "das_protected": True,
    })

    for n_vm in range(1, 28):
        uid = "vm-bulk-%02d" % n_vm
        nm = "sitea-app%02d" % n_vm
        for i in range(7):
            d = today_utc - dt.timedelta(days=i)
            n = today_slots if i == 0 else 288
            batch[(VC_A_UUID, uid, d, 300)] = (
                dict(name=nm, cpus=2, memory_mb=8192, host_mhz=2500, cpu_limit_mhz=-1, mem_limit_mb=-1),
                dict(cpu=slot_map(1800 + n_vm * 50, n=n), mhz=slot_map(1800 + n_vm * 50, n=n),
                     ready=slot_map(2 * 1000, n=n), mem=slot_map(3200 + n_vm * 40, n=n),
                     consumed=slot_map(3000 * 1024, n=n), balloon=slot_map(0, n=n)),
            )
        vms_a.append({
            "id": "vm-2%02d" % n_vm, "name": nm, "vm_uuid": uid,
            "host": "esx02.sitea.corp.example.mil", "power": "poweredOn",
            "vcpu": 2, "mem_mb": 8192, "cpu_limit_mhz": -1, "mem_limit_mb": -1,
            "svc": "Fleet App", "pri": "P3",
        })

    for i in range(10):
        d = today_utc - dt.timedelta(days=i)
        n = today_slots if i == 0 else 288
        batch[(VC_B_UUID, "vm-ready", d, 300)] = (
            dict(name="siteb-ready01", cpus=8, memory_mb=32768, host_mhz=2500, cpu_limit_mhz=-1, mem_limit_mb=-1),
            dict(cpu=slot_map(3600, n=n), mhz=slot_map(7200, n=n), ready=slot_map(8 * 19000, n=n),
                 mem=slot_map(4100, n=n), consumed=slot_map(9000 * 1024, n=n), balloon=slot_map(0, n=n)),
        )

    db.write(batch)
    now_ts = time.time()
    tb = 1024 ** 4
    view = {
        "sources": {
            "vcenter:" + VC_A_NAME: {
                "kind": "vcenter", "name": VC_A_NAME, "state": "ok", "at": now_ts, "vc_uuid": VC_A_UUID,
                "snap": {
                    "vc_uuid": VC_A_UUID,
                    "clusters": [{"name": "SITEA-PROD", "datacenter": "SITEA-DC1",
                                  "hosts": ["esx01.sitea.corp.example.mil", "esx02.sitea.corp.example.mil"]}],
                    "hosts": [
                        {"name": "esx01.sitea.corp.example.mil", "cluster": "SITEA-PROD", "datacenter": "SITEA-DC1",
                         "state": "connected", "maint": False, "cpu_mhz": 2500, "cpu_pct": 62, "mem_pct": 70,
                         "version": "ESXi 8.0.3 build-24022510", "datastores": ["ds-sitea-01"]},
                        {"name": "esx02.sitea.corp.example.mil", "cluster": "SITEA-PROD", "datacenter": "SITEA-DC1",
                         "state": "connected", "maint": False, "cpu_mhz": 2500, "cpu_pct": 38, "mem_pct": 54,
                         "version": "ESXi 8.0.3 build-24022510", "datastores": ["ds-sitea-01"]},
                    ],
                    "datastores": [{"name": "ds-sitea-01", "datacenter": "SITEA-DC1", "type": "VMFS",
                                    "capacity": 20 * tb, "free": 6 * tb, "accessible": True,
                                    "hosts": ["esx01.sitea.corp.example.mil", "esx02.sitea.corp.example.mil"],
                                    "vm_names": [LONG_VM_NAME, "sitea-peer01"]}],
                    "vms": vms_a,
                },
            },
            "vcenter:" + VC_B_NAME: {
                "kind": "vcenter", "name": VC_B_NAME, "state": "ok", "at": now_ts, "vc_uuid": VC_B_UUID,
                "snap": {
                    "vc_uuid": VC_B_UUID,
                    "clusters": [{"name": "SITEB-PROD", "datacenter": "SITEB-DC1",
                                  "hosts": ["esx01.siteb.corp.example.mil"]}],
                    "hosts": [{"name": "esx01.siteb.corp.example.mil", "cluster": "SITEB-PROD", "datacenter": "SITEB-DC1",
                               "state": "connected", "maint": False, "cpu_mhz": 2500, "cpu_pct": 74, "mem_pct": 61,
                               "version": "ESXi 8.0.3 build-24022510", "datastores": ["ds-siteb-01"]}],
                    "datastores": [{"name": "ds-siteb-01", "datacenter": "SITEB-DC1", "type": "VMFS",
                                    "capacity": 12 * tb, "free": 5 * tb, "accessible": True,
                                    "hosts": ["esx01.siteb.corp.example.mil"], "vm_names": ["siteb-ready01"]}],
                    "vms": [{"id": "vm-301", "name": "siteb-ready01", "vm_uuid": "vm-ready",
                             "host": "esx01.siteb.corp.example.mil", "power": "poweredOn",
                             "vcpu": 8, "mem_mb": 32768, "cpu_limit_mhz": -1, "mem_limit_mb": -1,
                             "svc": "Fleet App", "pri": "P2"}],
                },
            },
        }
    }
    return db, view


class VmHistoryChromeTests(unittest.TestCase):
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

    def _start(self, report_db_env=None, db_obj=None, delay_hook=None, rs_extra_vms=None):
        tmp = tempfile.mkdtemp(prefix="vmh-chrome-1207-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, tmp, True)
        act_path = os.path.join(tmp, "actions.json")
        with open(act_path, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
        if db_obj is None:
            db_obj, view = _make_rich_history()
            self.addCleanup(db_obj.close)
        else:
            _, view = _make_rich_history()
        rs_raw = sqlite3.connect(":memory:", check_same_thread=False)
        self.addCleanup(rs_raw.close)
        rs_conn = rs_test.SqliteRightsizeConn(rs_raw)
        rs_vms = [{
            "vc_uuid": VC_A_UUID, "vm_uuid": "vm-long", "moid": "vm-102",
            "vcenter": VC_A_NAME, "cluster": "SITEA-PROD", "esxi_host": "esx01.sitea.corp.example.mil",
            "name": LONG_VM_NAME, "cpus": 8, "memory_mb": 32768,
            "stats": {"interval": 300, "days": 30, "collector_days": 30, "cpu_p95": 92.0, "mem_p95": 84.0},
            "size": {
                "verdict": "Too small", "confidence": "High",
                "cpu": {"now": 8, "suggested": 12, "change": "up"},
                "mem": {"now": 32, "suggested": 32, "change": ""},
                "why": ["Stored Chrome verdict"],
            },
        }]
        if rs_extra_vms:
            rs_vms.extend(rs_extra_vms)
        rs_db.write_results(
            rs_conn, rs_vms,
            [{"name": VC_A_NAME, "ok": True}],
            dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            create=True,
        )
        env = {
            "PORTAL_DATA": tmp, "PORTAL_REPORTS": tmp, "PORTAL_ACTIONS": act_path,
            "PORTAL_AAP_URL": "http://127.0.0.1:9", "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_PATH": "/portal/", "PORTAL_WALL": "1", "PORTAL_OPERATIONS": "1",
            "PORTAL_NETAPP": "0", "PORTAL_AD": "0", "PORTAL_SITE_MAP": "0", "PORTAL_WALL_TEST": "0",
            "PORTAL_TIME_ZONE": "Europe/Berlin", "PORTAL_ACCESS_CONTACT": "Team Ops",
            "PORTAL_ADMINS": json.dumps([OPERATOR1]), "PORTAL_READERS": json.dumps([OPERATOR1]),
            "PORTAL_OPS_GROUPS": "{}", "PORTAL_ACT_ENABLED": "0",
            "PORTAL_WALL_OPTS": json.dumps({"site_pattern": "(?i)(SITE[ABC])"}),
            "PORTAL_VM_METRICS_SUMMARY_DAYS": "400",
        }
        if report_db_env is not None:
            env.update(report_db_env)
        else:
            env["PORTAL_REPORT_DB"] = json.dumps({"host": "192.0.2.10", "user": "report_reader"})
        cfg = sp.Config(env)
        portal = sp.Portal(cfg, log=sp.Log(os.path.join(tmp, "log.jsonl")), cache_catalog=False, start_ad=False)

        class FakeCollector:
            def view(self):
                fresh = time.time()
                for s in view["sources"].values():
                    s["at"] = fresh
                return view

        wall = SimpleNamespace(collector=FakeCollector(), lock=threading.Lock(), viewed=lambda: None)
        handler = sp.make_handler(
            cfg, portal, STATIC, wall=wall,
            vm_history_db=db_obj,
            rightsize_db=lambda: rs_test.SqliteRightsizeConn(rs_raw),
        )
        app_srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        app_port = app_srv.server_address[1]
        threading.Thread(target=app_srv.serve_forever, daemon=True).start()
        self.addCleanup(app_srv.server_close)
        self.addCleanup(app_srv.shutdown)
        req_log = []

        class Front(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                upstream = self.path[7:] if self.path.startswith("/portal/") else ("" if self.path == "/portal" else self.path)
                if not upstream.startswith("/"):
                    upstream = "/" + upstream
                if delay_hook is not None:
                    delay_hook(upstream)
                hdrs = {
                    "X-SSL-Client-Verify": "SUCCESS",
                    "X-SSL-Client-S-DN": "CN=" + OPERATOR1,
                    "Host": "127.0.0.1:%d" % app_port,
                }
                req = urllib.request.Request("http://127.0.0.1:%d%s" % (app_port, upstream), headers=hdrs)
                try:
                    with urllib.request.urlopen(req, timeout=15) as resp:
                        raw = resp.read()
                        req_log.append((upstream, resp.status))
                        self.send_response(resp.status)
                        for k, v in resp.headers.items():
                            if k.lower() not in ("transfer-encoding", "connection", "content-length"):
                                self.send_header(k, v)
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                except urllib.error.HTTPError as exc:
                    raw = exc.read()
                    req_log.append((upstream, exc.code))
                    self.send_response(exc.code)
                    for k, v in exc.headers.items():
                        if k.lower() not in ("transfer-encoding", "connection", "content-length"):
                            self.send_header(k, v)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)

        front_srv = ThreadingHTTPServer(("127.0.0.1", 0), Front)
        front_port = front_srv.server_address[1]
        threading.Thread(target=front_srv.serve_forever, daemon=True).start()
        self.addCleanup(front_srv.server_close)
        self.addCleanup(front_srv.shutdown)
        self._req_log = req_log
        return "http://127.0.0.1:%d" % front_port, db_obj

    def _open_cdp(self, width=1280, height=900):
        self._require_browser()
        cdp = rf.CdpClient(BROWSER, width=width, height=height)
        self.addCleanup(cdp.close)
        cdp.call("Runtime.enable")
        cdp.call("Log.enable")
        return cdp

    def _assert_fit(self, cdp, label, vw, allow_502=False):
        fit = cdp.js("%s(%d)" % (FIT_JS, vw))
        self.assertFalse(fit["pageOverflow"], "%s %dpx page overflow: %s" % (label, vw, fit))
        self.assertEqual(fit["badInner"], [], "%s %dpx inner overflow: %s" % (label, vw, fit))
        errs = [e for e in cdp.console_errors if not (allow_502 and ("502" in e or "503" in e))]
        self.assertEqual(errs, [], "%s %dpx console errors: %s" % (label, vw, errs))

    def test_daily_only_flow_no_click_day_rightsize_and_fit(self):
        base_url, _db = self._start()
        cdp = self._open_cdp(1280, 900)
        cdp.call("Page.addScriptToEvaluateOnNewDocument",
                 source="(() => { const orig = window.setInterval; window.setInterval = (fn, ms, ...args) => orig(fn, ms === 1000 ? 20 : ms, ...args); })();")
        cdp.go(base_url + "/portal/ops#vmware")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.vmh-top-sum .vmh-sumlink')", timeout=15))

        top_info = cdp.js("""(() => ({
          top: document.querySelector('.vmh-top').innerText,
          hasRefresh: !!document.querySelector('[data-vmh-refresh]'),
          daysBtns: [...document.querySelectorAll('[data-vmh-days]')].map(b => b.textContent.trim())
        }))()""")
        self.assertIn("History updates once a night", top_info["top"])
        self.assertTrue(top_info["hasRefresh"])
        self.assertEqual(top_info["daysBtns"], ["7 d", "30 d"])

        # Verify NO auto-refresh of /api/ops/vm-history
        before_n = len(self._req_log)
        time.sleep(1.5)
        auto_hits = [p for p, _ in self._req_log[before_n:] if p.startswith("/api/ops/vm-history")]
        self.assertEqual(auto_hits, [], "History must NOT auto-refresh: %s" % auto_hits)

        # Open VMs from history list; verify daily-table-only columns (no p95 headers)
        cdp.js("document.querySelector('[data-vmh-jump-lens=\"cpu\"]').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.vmh-vsec .vmh-tbl')", timeout=10))
        hdrs = cdp.js("[...document.querySelectorAll('.vmh-tbl thead th')].map(th => th.innerText.trim().toLowerCase())")
        self.assertFalse(any("p95" in h for h in hdrs), "List must not show p95 columns: %s" % hdrs)

        for vw in (1280, 800):
            cdp.set_viewport(vw, 900)
            for theme in ("light", "dark"):
                cdp.js("document.documentElement.setAttribute('data-theme', %s)" % json.dumps(theme))
                time.sleep(0.1)
                self._assert_fit(cdp, "list-%s" % theme, vw)
        cdp.set_viewport(1280, 900)
        cdp.js("document.documentElement.setAttribute('data-theme', 'light')")

        # Open LONG_VM_NAME -> 2 tabs only, "Daily values." once, no 24 h, no Same host
        cdp.js("document.querySelector('.vmh-vm-row a').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.vmh-history .vmh-sizing')", timeout=15))
        ov = cdp.js("""(() => {
          const a = document.querySelector('.vmh-sizing a.vmh-report');
          const tabs = [...document.querySelectorAll('.vmh-tab')].map(t => t.textContent.trim());
          const rngs = [...document.querySelectorAll('[data-vmh-range]')].map(b => b.textContent.trim());
          const noteCount = (document.querySelector('.vmh-history').innerText.match(/Daily values\\./g) || []).length;
          return {
            txt: document.querySelector('.vmh-sizing').innerText,
            href: a ? a.getAttribute('href') : '',
            tabs, rngs, noteCount,
            hasClickDay: /click a day/i.test(document.querySelector('.vmh-history').innerText),
            hasZoomAttr: document.querySelectorAll('[data-vmh-zoom]').length
          };
        })()""")
        self.assertEqual(ov["tabs"], ["Overview", "Over time"])
        self.assertEqual(ov["rngs"], ["7 d", "30 d", "100 d"])
        self.assertEqual(ov["noteCount"], 1)
        self.assertFalse(ov["hasClickDay"])
        self.assertEqual(ov["hasZoomAttr"], 0)
        self.assertIn("Too small", ov["txt"])
        self.assertTrue(ov["href"].startswith("#rightsize/vm/"), ov)

        for vw in (1280, 800):
            cdp.set_viewport(vw, 900)
            for theme in ("light", "dark"):
                cdp.js("document.documentElement.setAttribute('data-theme', %s)" % json.dumps(theme))
                time.sleep(0.1)
                self._assert_fit(cdp, "overview-%s" % theme, vw)
        cdp.set_viewport(1280, 900)
        cdp.js("document.documentElement.setAttribute('data-theme', 'light')")

        # Check Over time: non-clickable chart / events, no "click a day", Taken back uses daily busiest (F8)
        cdp.js("document.querySelector('[data-vmh-goto-time=\"mem\"]').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.vmh-focus-card svg.vmh-svg text.vmh-lim-lbl')", timeout=15))
        lbl_chk = cdp.js("""(() => {
          const svg = document.querySelector('.vmh-focus-card svg.vmh-svg');
          const lbl = svg.querySelector('text.vmh-lim-lbl');
          const endX = parseFloat(svg.getAttribute('data-vmh-endx'));
          const vb = svg.getAttribute('viewBox').split(/\\s+/).map(Number);
          const lb = lbl.getBBox();
          const hitCur = getComputedStyle(svg.querySelector('.vmh-hit')).cursor;
          const ev = document.querySelector('.vmh-evrow');
          const evCur = ev ? getComputedStyle(ev).cursor : '';
          return {outside: lb.x >= endX && (lb.x + lb.width) <= vb[2] + 1, hitCur, evCur,
                  ro: document.querySelector('[data-vmh-readout]').innerText};
        })()""")
        self.assertTrue(lbl_chk["outside"], lbl_chk)
        self.assertNotEqual(lbl_chk["hitCur"], "pointer")
        self.assertNotEqual(lbl_chk["evCur"], "pointer")
        self.assertNotIn("click a day", lbl_chk["ro"].lower())
        for vw in (1280, 800):
            cdp.set_viewport(vw, 900)
            self._assert_fit(cdp, "overtime-mem", vw)

        # F8: Taken back focus chart & legend say "Stored daily busiest (UTC day)"
        cdp.js("document.querySelector('[data-vmh-measure=\"taken\"]').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.vmh-focus-title').innerText.includes('busiest')", timeout=10))
        taken_chk = cdp.js("""(() => ({
          title: document.querySelector('.vmh-focus-title').innerText,
          bars: document.querySelectorAll('.vmh-focus-card svg rect.vmh-bar-a').length
        }))()""")
        self.assertIn("Stored daily busiest", taken_chk["title"])
        self.assertGreater(taken_chk["bars"], 0)

        # VM without stored right-sizing result shows plain line on Overview tab
        cdp.js("window.location.hash = '#vmware/vm/vm-103'")
        self.assertTrue(cdp.wait_js("window.VMH_STATE().id === 'vm-103' && !!document.querySelector('[data-vmh-tab=\"overview\"]')", timeout=15))
        cdp.js("document.querySelector('[data-vmh-tab=\"overview\"]').click()")
        self.assertTrue(cdp.wait_js("(document.querySelector('.vmh-sizing') || {}).innerText?.includes('No right-sizing result yet')", timeout=15))

    def test_f7_discarded_vm_range_and_list_center_requests_refetch(self):
        vm30_armed = [False]
        vm30_started = threading.Event()
        vm30_gate = threading.Event()
        seen_vm30 = [False]
        list_a_started = threading.Event()
        list_a_gate = threading.Event()
        seen_list_a = [False]

        def delay_hook(upstream):
            if vm30_armed[0] and upstream.startswith("/api/ops/vm-history/vm?id=vm-102&range=30d") and not seen_vm30[0]:
                seen_vm30[0] = True
                vm30_started.set()
                vm30_gate.wait(timeout=3.0)
            elif upstream.startswith("/api/ops/vm-history?days=30&site=SITEA") and not seen_list_a[0]:
                seen_list_a[0] = True
                list_a_started.set()
                list_a_gate.wait(timeout=3.0)

        base_url, _db = self._start(delay_hook=delay_hook)
        cdp = self._open_cdp(1280, 900)

        def pick_site(code):
            cdp.js("document.querySelector('button[title^=\"Center filter\"]').click()")
            self.assertTrue(cdp.wait_js(
                "[...document.querySelectorAll('.gl-menu button, .gl-menu [role=\"menuitem\"], .gl-menu [role=\"menuitemradio\"]')]"
                ".some(el => el.textContent.trim().startsWith(%s))" % json.dumps(code),
                timeout=5,
            ))
            cdp.js(
                "[...document.querySelectorAll('.gl-menu button, .gl-menu [role=\"menuitem\"], .gl-menu [role=\"menuitemradio\"]')]"
                ".find(el => el.textContent.trim().startsWith(%s)).click()" % json.dumps(code)
            )

        # (a) Open vm-102 on 7d, then trigger a fresh delayed 30d under SITEB.
        cdp.go(base_url + "/portal/ops#vmware/vm/vm-102")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-vmh-range=\"7d\"]')", timeout=15))
        cdp.js("document.querySelector('[data-vmh-range=\"7d\"]').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.vmh-history').innerText.includes('of 7 days')", timeout=10))
        pick_site("SITEB")
        self.assertTrue(cdp.wait_js("window.VMH_STATE().site === 'SITEB'", timeout=10))
        vm30_armed[0] = True
        cdp.js("document.querySelector('[data-vmh-range=\"30d\"]').click()")
        self.assertTrue(vm30_started.wait(timeout=5.0), "Delayed 30d request never started")
        cdp.js("document.querySelector('[data-vmh-range=\"100d\"]').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.vmh-history').innerText.includes('of 100 days')", timeout=10))
        vm30_gate.set()
        time.sleep(0.25)
        before_vm30 = len(self._req_log)
        cdp.js("document.querySelector('[data-vmh-range=\"30d\"]').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.vmh-history').innerText.includes('of 30 days')", timeout=10))
        hits_30 = [p for p, st in self._req_log[before_vm30:] if p.startswith("/api/ops/vm-history/vm?id=vm-102&range=30d") and st == 200]
        self.assertTrue(hits_30, "Discarded 30d request must be fetched again: %s" % self._req_log[before_vm30:])

        # (b) Switch center SITEA (delayed) -> SITEB -> release discarded SITEA -> return to SITEA.
        # Note: after clicking 30d on the sheet above, state.days is 30.
        pick_site("SITEA")
        self.assertTrue(list_a_started.wait(timeout=5.0), "Delayed SITEA list request never started")
        pick_site("SITEB")
        self.assertTrue(cdp.wait_js("window.VMH_STATE().site === 'SITEB' && !!document.querySelector('.vmh-top-sum .vmh-sumlink')", timeout=10))
        list_a_gate.set()
        time.sleep(0.25)
        before_a = len(self._req_log)
        pick_site("SITEA")
        self.assertTrue(cdp.wait_js("window.VMH_STATE().site === 'SITEA' && !!document.querySelector('.vmh-top-sum .vmh-sumlink')", timeout=10))
        hits_a = [p for p, st in self._req_log[before_a:] if p.startswith("/api/ops/vm-history?days=30&site=SITEA") and st == 200]
        self.assertTrue(hits_a, "Discarded SITEA list request must be fetched again: %s" % self._req_log[before_a:])

    def test_f9_rightsize_route_fetches_row_beyond_limit(self):
        extra = [{
            "vc_uuid": VC_A_UUID, "vm_uuid": "vm-peer", "moid": "vm-103",
            "vcenter": VC_A_NAME, "cluster": "SITEA-PROD", "esxi_host": "esx01.sitea.corp.example.mil",
            "name": "sitea-peer01", "cpus": 4, "memory_mb": 16384,
            "stats": {"interval": 300, "days": 30, "collector_days": 30, "cpu_p95": 10.0, "mem_p95": 20.0},
            "size": {"verdict": "Too big", "confidence": "High",
                     "cpu": {"now": 4, "suggested": 2, "change": "down"},
                     "mem": {"now": 16, "suggested": 16, "change": ""},
                     "why": ["Fetched single row"]},
        }]
        base_url, _db = self._start(rs_extra_vms=extra)
        with patch.object(rs_db, "ROW_LIMIT", 1):
            cdp = self._open_cdp(1280, 900)
            target_id = VC_A_UUID + ":vm-peer"
            cdp.go(base_url + "/portal/ops#rightsize/vm/" + target_id)
            self.assertTrue(cdp.wait_js("document.body.innerText.includes('sitea-peer01') && document.body.innerText.includes('Fetched single row')", timeout=15))

    def test_f10_long_vm_name_wraps_in_host_sheet_no_ellipsis(self):
        base_url, _db = self._start()
        cdp = self._open_cdp(1280, 900)
        cdp.go(base_url + "/portal/ops#vmware/host/vc01.sitea.corp.example.mil%3Aesx01.sitea.corp.example.mil")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.gl-vmname.vmh-link')", timeout=15))
        for vw in (1280, 800):
            cdp.set_viewport(vw, 900)
            time.sleep(0.1)
            info = cdp.js("""(() => {
              const a = document.querySelector('.gl-vmname.vmh-link');
              const sp = a ? a.querySelector('span') : null;
              const sa = a ? getComputedStyle(a) : {};
              const ss = sp ? getComputedStyle(sp) : {};
              return {aTO: sa.textOverflow, aWS: sa.whiteSpace, sTO: ss.textOverflow, sWS: ss.whiteSpace,
                      txt: a ? a.textContent : ''};
            })()""")
            self.assertIn(LONG_VM_NAME, info["txt"])
            self.assertNotEqual(info["aTO"], "ellipsis", info)
            self.assertNotEqual(info["sTO"], "ellipsis", info)
            self.assertNotEqual(info["sWS"], "nowrap", info)
            self._assert_fit(cdp, "host-sheet", vw)


if __name__ == "__main__":
    unittest.main()
