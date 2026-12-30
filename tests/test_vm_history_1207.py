#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""1.207.0 (daily-only): Unit, API, access-control, fixed-query, and gate-3 regression tests (K1-K3, F1-F9).

Placeholders only: SITEA, SITEB, SITEC, corp.example.mil, 192.0.2.x.
"""
import datetime as dt
from http.server import ThreadingHTTPServer
import inspect
import itertools
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.parse
import urllib.request
from types import SimpleNamespace
from zoneinfo import ZoneInfo

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = os.path.join(REPO, "roles", "site_portal_stack", "files")
STATIC = os.path.join(FILES, "static")
for _p in (FILES, os.path.join(REPO, "plugins", "module_utils"), os.path.join(REPO, "plugins", "filter"),
           os.path.join(REPO, "roles", "vmware_vm", "module_utils"),
           os.path.join(REPO, "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from test_vm_metrics import DAY, NOW  # noqa: E402
import ops_vm_history as vmh  # noqa: E402
import portal_access  # noqa: E402
import site_portal as sp  # noqa: E402
import site_vm_metrics_db as metrics_db  # noqa: E402
import site_vm_rightsize_db as rs_db  # noqa: E402
import test_vm_rightsize_tab as rs_test  # noqa: E402

VIEWER = "READER.ONE.C.1111111111"
OUTSIDER = "OTHER.ONE.C.2222222222"
VC_A_NAME = "vc01.sitea.corp.example.mil"
VC_A_UUID = "11111111-1111-1111-1111-111111111111"
VC_B_NAME = "vc01.siteb.corp.example.mil"
VC_B_UUID = "22222222-2222-2222-2222-222222222222"
VC_C_NAME = "vc01.sitec.corp.example.mil"
VC_C_UUID = "33333333-3333-3333-3333-333333333333"
LONG_VM_NAME = "sitea-verylongapplicationservername-0042x"


class SqliteMetricsDb:
    """Thread-safe SQLite adapter mirroring vm_metric_day + schema_version for portal tests."""

    mark = "?"

    def __init__(self, path=None):
        sqlite3.register_adapter(dt.date, dt.date.isoformat)
        sqlite3.register_adapter(dt.datetime, dt.datetime.isoformat)
        sqlite3.register_converter("DATE", lambda x: dt.date.fromisoformat(x.decode()))
        self.path = path or ":memory:"
        self.raw = sqlite3.connect(self.path, detect_types=sqlite3.PARSE_DECLTYPES, check_same_thread=False)
        self.raw.execute(metrics_db.CREATE.split(",\n  KEY")[0] + ")")
        self.raw.execute(
            "CREATE TABLE IF NOT EXISTS schema_version ("
            "component VARCHAR(64) NOT NULL PRIMARY KEY, version INT NOT NULL, applied_at DATETIME NOT NULL)"
        )
        self.raw.execute(
            "INSERT OR REPLACE INTO schema_version (component, version, applied_at) VALUES ('vm_metrics', 1, '2026-09-01 00:00:00')"
        )
        self.raw.commit()
        self.statements = []
        self.fail_next = False

    def enable_trace(self, on=True):
        if on:
            self.statements.clear()
            self.raw.set_trace_callback(self.statements.append)
        else:
            self.raw.set_trace_callback(None)

    def write(self, batch):
        class Wrap:
            def __init__(self, raw):
                self.conn = raw
                self.commit = raw.commit
                self.rollback = raw.rollback

            def cursor(self):
                return self

            def execute(self, sql, params=()):
                self.cur = self.conn.execute(sql.replace("%s", "?").replace(" FOR UPDATE", ""), params)
                return self.cur.rowcount

            def fetchall(self):
                return self.cur.fetchall()

            def executemany(self, sql, rows):
                sql = sql.split(" ON DUPLICATE")[0].replace("%s", "?") + " ON CONFLICT DO UPDATE SET " + \
                    "host_mhz=COALESCE(vm_metric_day.host_mhz,excluded.host_mhz)," + ",".join(
                        k + "=excluded." + k for k in metrics_db.DATA)
                self.conn.executemany(sql, rows)

        metrics_db.write(Wrap(self.raw), batch)

    def connect(self):
        if self.fail_next:
            raise OSError("connection refused password=supersecret")
        parent = self

        class Conn:
            def cursor(self):
                return self

            def execute(self, sql, params=()):
                self.cur = parent.raw.execute(sql, params)
                return self.cur.rowcount

            def fetchall(self):
                return self.cur.fetchall()

            def fetchone(self):
                return self.cur.fetchone()

            def close(self):
                pass

        return Conn()

    def close(self):
        self.raw.close()


def _slot_map(val, n=288, skip=()):
    return {i: val for i in range(n) if i not in skip}


def _make_rs_conn(vms, vcenters, run_at="2026-12-27T06:30:00Z"):
    raw = sqlite3.connect(":memory:", check_same_thread=False)
    conn = rs_test.SqliteRightsizeConn(raw)
    rs_db.write_results(conn, vms, vcenters, run_at, create=True)
    return raw, lambda: rs_test.SqliteRightsizeConn(raw)


def _has_key_recursive(obj, target):
    if isinstance(obj, dict):
        if target in obj:
            return True
        return any(_has_key_recursive(v, target) for v in obj.values())
    if isinstance(obj, list):
        return any(_has_key_recursive(v, target) for v in obj)
    return False


def make_fixture_db_and_view(today=None):
    base_day = today if today is not None else DAY
    db = SqliteMetricsDb()
    batch = {}
    # 7 days for vm-resized: 4 days at 90% on 4 vCPU (i=3..6), then resized to 8 vCPU at 45% (i=0..2).
    for i in range(10):
        d = base_day - dt.timedelta(days=i)
        old_cpus = 4 if i >= 3 else 8
        old_mb = 16384 if i >= 3 else 32768
        cpu_pct = 9000 if i >= 3 else 4500
        batch[(VC_A_UUID, "vm-resized", d, 300)] = (
            dict(name="app-resized", cpus=old_cpus, memory_mb=old_mb, host_mhz=2500,
                 cpu_limit_mhz=-1, mem_limit_mb=-1, boot_time="2026-12-20T01:15:00Z" if i == 2 else ""),
            dict(cpu=_slot_map(cpu_pct), mhz=_slot_map(9000), ready=_slot_map(old_cpus * 3000),
                 mem=_slot_map(6000 if i >= 3 else 3000), consumed=_slot_map(8192 * 1024),
                 balloon=_slot_map(0), swapped=_slot_map(0)),
        )
    for i in range(10):
        d = base_day - dt.timedelta(days=i)
        skip = tuple(range(100, 140)) if i == 1 else ()
        batch[(VC_A_UUID, "vm-long", d, 300)] = (
            dict(name=LONG_VM_NAME, cpus=4, memory_mb=16384, host_mhz=2500,
                 cpu_limit_mhz=4000, mem_limit_mb=-1),
            dict(cpu=_slot_map(9200, skip=skip), mhz=_slot_map(9200, skip=skip),
                 ready=_slot_map(4 * 2000, skip=skip), mem=_slot_map(9400, skip=skip),
                 consumed=_slot_map(14000 * 1024, skip=skip),
                 balloon=_slot_map(256 * 1024, skip=skip),
                 swapped=_slot_map(128 * 1024, skip=skip),
                 maxlimited=_slot_map(15000, skip=skip)),
        )
    for i in range(10):
        d = base_day - dt.timedelta(days=i)
        batch[(VC_B_UUID, "vm-ready", d, 300)] = (
            dict(name="siteb-ready01", cpus=8, memory_mb=32768, host_mhz=2500,
                 cpu_limit_mhz=-1, mem_limit_mb=-1),
            dict(cpu=_slot_map(3500), mhz=_slot_map(7000), ready=_slot_map(8 * 18000),
                 mem=_slot_map(4000), consumed=_slot_map(10000 * 1024),
                 balloon=_slot_map(0)),
        )
    db.write(batch)

    view = {
        "sources": {
            "vcenter:" + VC_A_NAME: {
                "state": "ok",
                "vc_uuid": VC_A_UUID,
                "snap": {
                    "vc_uuid": VC_A_UUID,
                    "hosts": [
                        {"name": "esx01.sitea.corp.example.mil", "cluster": "SITEA-PROD", "cpu_mhz": 2500},
                    ],
                    "vms": [
                        {"id": "vm-101", "name": "app-resized", "vm_uuid": "vm-resized",
                         "host": "esx01.sitea.corp.example.mil", "power": "poweredOn",
                         "vcpu": 8, "mem_mb": 32768, "cpu_limit_mhz": -1, "mem_limit_mb": -1,
                         "svc": "Portal API", "pri": "P2", "das_protected": True},
                        {"id": "vm-102", "name": LONG_VM_NAME, "vm_uuid": "vm-long",
                         "host": "esx01.sitea.corp.example.mil", "power": "poweredOn",
                         "vcpu": 4, "mem_mb": 16384, "cpu_limit_mhz": 4000, "mem_limit_mb": -1,
                         "svc": "Enterprise Database", "pri": "P1"},
                        {"id": "vm-103", "name": "sitea-newhist01", "vm_uuid": "vm-new",
                         "host": "esx01.sitea.corp.example.mil", "power": "poweredOn",
                         "vcpu": 2, "mem_mb": 8192, "cpu_limit_mhz": -1, "mem_limit_mb": -1,
                         "svc": "Supply Tracker", "pri": "P3"},
                        {"id": "vm-104", "name": "sitea-off01", "vm_uuid": "vm-off",
                         "host": "esx01.sitea.corp.example.mil", "power": "poweredOff",
                         "vcpu": 2, "mem_mb": 4096, "cpu_limit_mhz": -1, "mem_limit_mb": -1,
                         "svc": "Other", "pri": "P3"},
                    ],
                },
            },
            "vcenter:" + VC_B_NAME: {
                "state": "ok",
                "vc_uuid": VC_B_UUID,
                "snap": {
                    "vc_uuid": VC_B_UUID,
                    "hosts": [
                        {"name": "esx01.siteb.corp.example.mil", "cluster": "SITEB-PROD", "cpu_mhz": 2500},
                    ],
                    "vms": [
                        {"id": "vm-201", "name": "siteb-ready01", "vm_uuid": "vm-ready",
                         "host": "esx01.siteb.corp.example.mil", "power": "poweredOn",
                         "vcpu": 8, "mem_mb": 32768, "cpu_limit_mhz": -1, "mem_limit_mb": -1,
                         "svc": "Fleet App", "pri": "P2"},
                    ],
                },
            },
        }
    }
    return db, view


def make_cfg(report_db=None):
    return SimpleNamespace(
        report_db=report_db if report_db is not None else {"host": "192.0.2.10", "user": "report_reader"},
        tz=ZoneInfo("Europe/Berlin"),
        tz_name="Europe/Berlin",
        vm_metrics_summary_days=400,
        vm_rightsize_limits={"cpu": 85.0, "mem": 90.0, "ready": 5.0, "taken_mb": 100.0},
        wall_opts={},
    )


class VmHistoryDailyTests(unittest.TestCase):
    def setUp(self):
        self.db, self.view = make_fixture_db_and_view()
        self.cfg = make_cfg()
        self.addCleanup(self.db.close)

    def _start_http(self, db_obj=None, view_obj=None, rs_conn_fn=None, cfg_extra=None, hide_fn=None):
        tmp = tempfile.mkdtemp(prefix="vmh-1207-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, tmp, True)
        act_path = os.path.join(tmp, "actions.json")
        with open(act_path, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
        env = {
            "PORTAL_DATA": tmp, "PORTAL_REPORTS": tmp, "PORTAL_ACTIONS": act_path,
            "PORTAL_AAP_URL": "http://127.0.0.1:9", "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_PATH": "/portal/", "PORTAL_WALL": "1", "PORTAL_OPERATIONS": "1",
            "PORTAL_READERS": json.dumps([VIEWER, OUTSIDER]),
            "PORTAL_TIME_ZONE": "Europe/Berlin",
            "PORTAL_PAGE_ACCESS_ENFORCE": "1",
        }
        if cfg_extra:
            env.update(cfg_extra)
        cfg = sp.Config(env)
        cfg.report_db = {"host": "192.0.2.10", "user": "report_reader"}
        portal = sp.Portal(cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
        doc, err = cfg.access.read()
        rev = cfg.access.revision(doc, err)
        new_doc = dict(doc, portal_page_access={"ops": {"mode": "locked", "View": {"person": [VIEWER], "group": []}}})
        cfg.access.save(new_doc, rev, "ADMIN", "2026-12-30T09:00:00Z")
        use_view = self.view if view_obj is None else view_obj
        wall_stub = SimpleNamespace(collector=SimpleNamespace(view=lambda: use_view), lock=threading.Lock(), viewed=lambda: None)
        kw = {}
        if db_obj is not False:
            kw["vm_history_db"] = self.db if db_obj is None else db_obj
        if rs_conn_fn is not None:
            kw["rightsize_db"] = rs_conn_fn
        h_cls = sp.make_handler(cfg, portal, STATIC, wall=wall_stub, **kw)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), h_cls)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        base = "http://127.0.0.1:%d" % srv.server_address[1]

        def get(path, user=VIEWER, headers=None):
            hdrs = {
                "X-SSL-Client-Verify": "SUCCESS",
                "X-SSL-Client-S-DN": "CN=" + user,
                "Host": "127.0.0.1:%d" % srv.server_address[1],
            }
            if headers:
                hdrs.update(headers)
            req = urllib.request.Request(base + path, headers=hdrs)
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    raw = r.read()
                    text = raw.decode("utf-8") if raw else ""
                    return r.status, (json.loads(text) if text.strip().startswith("{") else text), dict(r.headers)
            except urllib.error.HTTPError as e:
                raw = e.read()
                text = raw.decode("utf-8") if raw else ""
                return e.code, (json.loads(text) if text.strip().startswith("{") else text), dict(e.headers)

        return get

    # ---------- K1-K3: Cut features stay gone ----------
    def test_cut_features_and_removed_machinery(self):
        for name in (
            "_CACHE", "_HistoryCache", "clear_cache", "CACHE_TTL_S", "CACHE_MAX_ENTRIES",
            "_vc_fingerprint", "_vc_metadata_one", "_sustained_run_busy_days",
            "_sizing_card", "_withheld_sizing", "_compute_vm_sizing", "_rs_params",
            "host_tiles", "_unpack_point_series", "_scale_daily_row",
            "_parse_measure", "_parse_day", "DAY_DRILL_COLS", "BLOB_COLS", "VALID_MEASURES",
        ):
            self.assertFalse(hasattr(vmh, name), "removed symbol returned: %s" % name)
        self.assertEqual(vmh.LIST_DAYS, (7, 30))
        self.assertEqual(vmh.VALID_RANGES, ("7d", "30d", "100d"))
        src = inspect.getsource(vmh)
        for bad in ("_CACHE", "vmware_rightsize_filters", "site_vm_metrics_rule", "cpu_run_85",
                    "site_vm_metrics_db", "has_points", "host_tiles"):
            self.assertNotIn(bad, src, bad)
        with open(os.path.join(STATIC, "vi-vm-history.js"), encoding="utf-8") as fh:
            js = fh.read()
        js_code = re.sub(r"/\*.*?\*/", "", js, flags=re.S)
        for bad in ("If-None-Match", "304", "vmh-bullets", "p95Obj", "Highest daily p95",
                    "fetchHost", "renderHostTab", "Same host", "click a day", "data-vmh-zoom", "24h", "24 h"):
            self.assertNotIn(bad, js_code, bad)
        self.assertIn("History updates once a night", js)
        self.assertIn("Daily values.", js)
        self.assertIn("Refresh", js)
        get = self._start_http()
        self.assertEqual(get("/api/ops/vm-history/host?id=vm-101")[0], 404)

    # ---------- F1: Duplicate vCenter instance UUID refused & site filter before DB ----------
    def test_f1_duplicate_vc_uuid_refused_and_site_filter_before_query(self):
        dup_view = {
            "sources": {
                "vcenter:" + VC_A_NAME: {
                    "state": "ok", "vc_uuid": VC_A_UUID,
                    "snap": {
                        "vc_uuid": VC_A_UUID,
                        "hosts": [{"name": "esx01.sitea.corp.example.mil", "cluster": "A", "cpu_mhz": 2500}],
                        "vms": [{"id": "vm-a1", "name": "sitea-only01", "vm_uuid": "vm-a1",
                                 "host": "esx01.sitea.corp.example.mil", "power": "poweredOn", "vcpu": 2, "mem_mb": 4096}],
                    },
                },
                "vcenter:" + VC_B_NAME: {
                    "state": "ok", "vc_uuid": VC_A_UUID,
                    "snap": {
                        "vc_uuid": VC_A_UUID,
                        "hosts": [{"name": "esx01.siteb.corp.example.mil", "cluster": "B", "cpu_mhz": 2500}],
                        "vms": [{"id": "vm-b1", "name": "siteb-only01", "vm_uuid": "vm-b1",
                                 "host": "esx01.siteb.corp.example.mil", "power": "poweredOn", "vcpu": 2, "mem_mb": 4096}],
                    },
                },
                "vcenter:" + VC_C_NAME: {
                    "state": "ok", "vc_uuid": VC_C_UUID,
                    "snap": {
                        "vc_uuid": VC_C_UUID,
                        "hosts": [{"name": "esx01.sitec.corp.example.mil", "cluster": "C", "cpu_mhz": 2500}],
                        "vms": [{"id": "vm-c1", "name": "sitec-ok01", "vm_uuid": "vm-c1",
                                 "host": "esx01.sitec.corp.example.mil", "power": "poweredOn", "vcpu": 2, "mem_mb": 4096}],
                    },
                },
            }
        }
        self.db.enable_trace(True)
        for site in ("SITEB", "SITEA", "ALL"):
            code, doc = vmh.list_history(self.db.connect, "?", dup_view, self.cfg, VIEWER, days=7, site=site, now=NOW)
            self.assertEqual(code, 409, (site, code, doc))
            self.assertEqual(doc["code"], "SA-OPS-07")
            self.assertIn("instance UUID", doc["error"])
        for vid in (f"{VC_A_UUID}:vm-a1", f"{VC_B_NAME.casefold()}:vm-b1", "sitea-only01"):
            code, doc = vmh.vm_detail(self.db.connect, "?", dup_view, self.cfg, VIEWER, vid, range_key="7d", now=NOW)
            self.assertEqual(code, 409, (vid, code, doc))
            self.assertEqual(doc["code"], "SA-OPS-07")
        self.assertEqual(self.db.statements, [], "No DB query may run for duplicate vCenter UUIDs")

        # SITEC has its own unique UUID -> succeeds and queries ONLY SITEC UUID.
        code, doc_c = vmh.list_history(self.db.connect, "?", dup_view, self.cfg, VIEWER, days=7, site="SITEC", now=NOW)
        self.db.enable_trace(False)
        self.assertEqual(code, 200)
        self.assertEqual([v["name"] for v in doc_c["vms"]], ["sitec-ok01"])
        for sql in self.db.statements:
            self.assertNotIn(VC_A_UUID, sql)

    # ---------- F2: List, chart and table all show stored day's configuration ----------
    def test_f2_stored_day_values_no_rescaling_and_resize_event(self):
        code_l, list_doc = vmh.list_history(self.db.connect, "?", self.view, self.cfg, VIEWER, days=7, now=NOW)
        self.assertEqual(code_l, 200)
        vm_row = next(v for v in list_doc["vms"] if v["name"] == "app-resized")
        self.assertEqual(vm_row["over"]["cpu"], 4)

        code_d, det = vmh.vm_detail(self.db.connect, "?", self.view, self.cfg, VIEWER, "vm-101", range_key="7d", now=NOW)
        self.assertEqual(code_d, 200)
        cpu_vals = [d["cpu"]["p95"] for d in det["daily"]]
        # 4 pre-resize days at 90.0%, 3 post-resize days at 45.0% (NOT rescaled to 45.0%!)
        self.assertEqual(cpu_vals, [90.0, 90.0, 90.0, 90.0, 45.0, 45.0, 45.0])
        chart_vals = [pt[1] for pt in det["series"]["pts"]["cpu"] if pt[1] is not None]
        self.assertEqual(chart_vals, cpu_vals)
        self.assertTrue(any(e["kind"] == "resize" for e in det["events"]))
        self.assertFalse(_has_key_recursive(det, "same_host_count"))

    # ---------- F3: "Days over" counts DISTINCT qualifying days in SQL ----------
    def test_f3_days_over_distinct_qualifying_days(self):
        db = SqliteMetricsDb()
        self.addCleanup(db.close)
        batch = {}
        # 7 days: days 0..3 high CPU (day 0 ALSO high mem), day 4 high mem ONLY, days 5..6 normal.
        # Expected: over.cpu = 4, over.mem = 2, over.all = 5 (NOT max(4, 2) = 4).
        for i in range(7):
            d = DAY - dt.timedelta(days=i)
            cpu_v = 9200 if i <= 3 else 3000
            mem_v = 9400 if i in (0, 4) else 4000
            batch[(VC_A_UUID, "vm-distinct", d, 300)] = (
                dict(name="vm-distinct", cpus=4, memory_mb=16384, host_mhz=2500,
                     cpu_limit_mhz=-1, mem_limit_mb=-1),
                dict(cpu=_slot_map(cpu_v), mhz=_slot_map(cpu_v), ready=_slot_map(4 * 500),
                     mem=_slot_map(mem_v), consumed=_slot_map(6000 * 1024), balloon=_slot_map(0)),
            )
        db.write(batch)
        view = {
            "sources": {
                "vcenter:" + VC_A_NAME: {
                    "state": "ok", "vc_uuid": VC_A_UUID,
                    "snap": {
                        "vc_uuid": VC_A_UUID,
                        "hosts": [{"name": "esx01.sitea.corp.example.mil", "cluster": "A", "cpu_mhz": 2500}],
                        "vms": [{"id": "vm-d1", "name": "vm-distinct", "vm_uuid": "vm-distinct",
                                 "host": "esx01.sitea.corp.example.mil", "power": "poweredOn", "vcpu": 4, "mem_mb": 16384}],
                    },
                }
            }
        }
        code, doc = vmh.list_history(db.connect, "?", view, self.cfg, VIEWER, days=7, now=NOW)
        self.assertEqual(code, 200)
        ov = doc["vms"][0]["over"]
        self.assertEqual(ov["cpu"], 4)
        self.assertEqual(ov["mem"], 2)
        self.assertEqual(ov["all"], 5)

    # ---------- F4: Historical-only VM, no metadata query, unknown live facts ----------
    def test_f4_historical_only_vm_bounded_query_no_metadata_and_unknown_facts(self):
        self.db.enable_trace(True)
        code, det = vmh.vm_detail(
            self.db.connect, "?", self.view, self.cfg, VIEWER,
            f"{VC_A_UUID}:vm-resized", range_key="7d", now=NOW,
        )
        stmts = list(self.db.statements)
        self.db.enable_trace(False)
        self.assertEqual(code, 200)
        self.assertTrue(det["vm"]["in_inventory"])

        # Remove vm-resized from live inventory to test historical-only resolution.
        hist_view = json.loads(json.dumps(self.view))
        hist_view["sources"]["vcenter:" + VC_A_NAME]["snap"]["vms"] = [
            v for v in hist_view["sources"]["vcenter:" + VC_A_NAME]["snap"]["vms"] if v["vm_uuid"] != "vm-resized"
        ]
        self.db.enable_trace(True)
        code2, det2 = vmh.vm_detail(
            self.db.connect, "?", hist_view, self.cfg, VIEWER,
            f"{VC_A_UUID}:vm-resized", range_key="7d", now=NOW,
        )
        stmts2 = list(self.db.statements)
        self.db.enable_trace(False)
        self.assertEqual(code2, 200)
        self.assertFalse(det2["vm"]["in_inventory"])
        self.assertEqual(det2["vm"]["power"], "not known - not in the inventory now")
        self.assertEqual(det2["vm"]["pri"], "not known - not in the inventory now")
        self.assertEqual(det2["vm"]["sizing"], "")
        self.assertEqual(len(stmts2), 1, "vm_detail must run ONE bounded query only: %s" % stmts2)
        for s in stmts + stmts2:
            self.assertNotIn("sqlite_master", s)
            self.assertNotIn("information_schema", s)
            self.assertNotIn("ORDER BY utc_day DESC LIMIT 1", s)
            self.assertIn("BETWEEN", s.upper())

    # ---------- F5: Coverage excuses ONLY yesterday; never hides earlier gaps ----------
    def test_f5_yesterday_unfinished_never_hides_earlier_gaps(self):
        # Test 1: yesterday unfinished (180 samples, last_sample 14:55 UTC) + Monday partial (100 samples)
        db = SqliteMetricsDb()
        self.addCleanup(db.close)
        today = dt.date(2026, 12, 30)
        now_s = int(dt.datetime(2026, 12, 30, 1, 0, tzinfo=dt.timezone.utc).timestamp())
        yest = dt.date(2026, 12, 29)
        mon = dt.date(2026, 12, 28)
        sun = dt.date(2026, 12, 27)
        sat = dt.date(2026, 12, 26)
        db.write({
            (VC_A_UUID, "vm-gap", sat, 300): (
                dict(name="vm-gap", cpus=4, memory_mb=16384, host_mhz=2500),
                dict(cpu=_slot_map(3000, n=288), mhz=_slot_map(3000, n=288)),
            ),
            (VC_A_UUID, "vm-gap", sun, 300): (
                dict(name="vm-gap", cpus=4, memory_mb=16384, host_mhz=2500),
                dict(cpu=_slot_map(3000, n=288), mhz=_slot_map(3000, n=288)),
            ),
            (VC_A_UUID, "vm-gap", mon, 300): (
                dict(name="vm-gap", cpus=4, memory_mb=16384, host_mhz=2500),
                dict(cpu=_slot_map(3000, n=100), mhz=_slot_map(3000, n=100)),
            ),
            (VC_A_UUID, "vm-gap", yest, 300): (
                dict(name="vm-gap", cpus=4, memory_mb=16384, host_mhz=2500),
                dict(cpu=_slot_map(3000, n=180), mhz=_slot_map(3000, n=180)),
            ),
        })
        view = {
            "sources": {
                "vcenter:" + VC_A_NAME: {
                    "state": "ok", "vc_uuid": VC_A_UUID,
                    "snap": {
                        "vc_uuid": VC_A_UUID,
                        "hosts": [{"name": "esx01.sitea.corp.example.mil", "cluster": "A", "cpu_mhz": 2500}],
                        "vms": [{"id": "vm-g1", "name": "vm-gap", "vm_uuid": "vm-gap",
                                 "host": "esx01.sitea.corp.example.mil", "power": "poweredOn", "vcpu": 4, "mem_mb": 16384}],
                    },
                }
            }
        }
        code, doc = vmh.list_history(db.connect, "?", view, self.cfg, VIEWER, days=7, now=now_s)
        self.assertEqual(code, 200)
        # Only Monday's 100-sample day is a gap (1), NOT cleared to 0 by unfinished yesterday.
        self.assertEqual(doc["vms"][0]["over"]["gaps"], 1)

        # Test 2: yesterday unfinished + Monday completely MISSING (Sun -> Yest) -> Monday missing day counts as 1 gap.
        db.raw.execute("DELETE FROM vm_metric_day WHERE utc_day = ?", (mon.isoformat(),))
        db.raw.commit()
        code2, doc2 = vmh.list_history(db.connect, "?", view, self.cfg, VIEWER, days=7, now=now_s)
        self.assertEqual(code2, 200)
        self.assertEqual(doc2["vms"][0]["over"]["gaps"], 1)

    # ---------- F6: Duplicate query parameters rejected on all endpoints ----------
    def test_f6_bad_input_and_duplicate_params_400(self):
        get = self._start_http()
        big = "9" * 4400
        bad_urls = [
            "/api/ops/vm-history?a=1&b=2&c=3&d=4&e=5&f=6&g=7&h=8&i=9&j=10&k=11",
            "/api/ops/vm-history?foo=bar",
            "/api/ops/vm-history?days=" + big,
            "/api/ops/vm-history?days=12345",
            "/api/ops/vm-history?days=%C2%B2",
            "/api/ops/vm-history?days=0",
            "/api/ops/vm-history?days=14",
            "/api/ops/vm-history?days=100",
            "/api/ops/vm-history?days=-1",
            "/api/ops/vm-history?days=abc",
            "/api/ops/vm-history?days=99999&days=7",
            "/api/ops/vm-history?days=7&days=7",
            "/api/ops/vm-history?site=SITEA&site=SITEB",
            "/api/ops/vm-history?center=SITEA&center=SITEA",
            "/api/ops/vm-history?site=bad%20x",
            "/api/ops/vm-history?center=" + ("A" * 40),
            "/api/ops/vm-history?site=SITEA&center=SITEB",
            "/api/ops/vm-history/vm?id=",
            "/api/ops/vm-history/vm?id=vm-101&id=vm-102",
            "/api/ops/vm-history/vm?id=vm-101&range=24h",
            "/api/ops/vm-history/vm?id=vm-101&range=99d",
            "/api/ops/vm-history/vm?id=vm-101&range=7d&range=30d",
            "/api/ops/vm-history/vm?id=vm-101&day=2026-12-25",
            "/api/ops/vm-history/vm?id=vm-101%0a",
        ]
        for url in bad_urls:
            st, body, _ = get(url)
            self.assertEqual(st, 400, (url[:60], st, body))
            self.assertIsInstance(body, dict, (url[:60], body))
            self.assertEqual(body.get("code"), "SA-OPS-08", (url[:60], body))

        # Right-sizing ?id= rejects duplicate / invalid keys with 400
        for url in ("/api/ops/rightsize?id=a:b&id=c:d", "/api/ops/rightsize?foo=bar", "/api/ops/rightsize?id="):
            st, _, _ = get(url)
            self.assertEqual(st, 400, (url, st))

    # ---------- F9: Right-sizing link gated by reader & single-row fetch beyond ROW_LIMIT ----------
    def test_f9_rightsize_single_vm_beyond_row_limit(self):
        today = dt.datetime.now(dt.timezone.utc).date()
        db, view = make_fixture_db_and_view(today=today)
        self.addCleanup(db.close)
        rs_raw, rs_conn_fn = _make_rs_conn(
            vms=[
                {
                    "vc_uuid": VC_A_UUID, "vm_uuid": "vm-long", "moid": "vm-102",
                    "vcenter": VC_A_NAME, "cluster": "SITEA-PROD", "esxi_host": "esx01.sitea.corp.example.mil",
                    "name": LONG_VM_NAME, "cpus": 4, "memory_mb": 16384,
                    "stats": {"interval": 300, "days": 30, "collector_days": 30, "cpu_p95": 90.0, "mem_p95": 90.0},
                    "size": {"verdict": "Too small", "confidence": "High",
                             "cpu": {"now": 4, "suggested": 8, "change": "up"},
                             "mem": {"now": 16, "suggested": 16, "change": ""},
                             "why": ["First VM"]},
                },
                {
                    "vc_uuid": VC_A_UUID, "vm_uuid": "vm-resized", "moid": "vm-101",
                    "vcenter": VC_A_NAME, "cluster": "SITEA-PROD", "esxi_host": "esx01.sitea.corp.example.mil",
                    "name": "app-resized", "cpus": 8, "memory_mb": 32768,
                    "stats": {"interval": 300, "days": 30, "collector_days": 30, "cpu_p95": 12.0, "mem_p95": 20.0},
                    "size": {"verdict": "Too big", "confidence": "High",
                             "cpu": {"now": 8, "suggested": 4, "change": "down"},
                             "mem": {"now": 32, "suggested": 32, "change": ""},
                             "why": ["Beyond ROW_LIMIT"]},
                },
            ],
            vcenters=[{"name": VC_A_NAME, "ok": True}],
            run_at=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        self.addCleanup(rs_raw.close)
        get = self._start_http(db_obj=db, view_obj=view, rs_conn_fn=rs_conn_fn)

        with patch.object(rs_db, "ROW_LIMIT", 1):
            st_list, list_doc, _ = get("/api/ops/rightsize")
            self.assertEqual(st_list, 200)
            self.assertEqual(len(list_doc["vms"]), 1)
            # The other VM is not in the 1-row list, yet vm_detail gives its link and ?id= returns that one row.
            st_det, det, _ = get("/api/ops/vm-history/vm?id=vm-101&range=30d")
            self.assertEqual(st_det, 200)
            self.assertTrue(det["sizing"]["present"])
            rs_id = det["sizing"]["id"]
            st_one, one_doc, _ = get("/api/ops/rightsize?id=" + urllib.parse.quote(rs_id, safe=""))
            self.assertEqual(st_one, 200, one_doc)
            self.assertEqual(one_doc["vm"]["name"], "app-resized")
            self.assertEqual(one_doc["vm"]["verdict"], "Too big")

        # Missing VM returns 404 from ?id= and present=False from vm_detail.
        st_miss, _, _ = get("/api/ops/rightsize?id=" + urllib.parse.quote(VC_A_UUID + ":no-such", safe=""))
        self.assertEqual(st_miss, 404)
        st_no, det_no, _ = get("/api/ops/vm-history/vm?id=vm-103&range=30d")
        self.assertEqual(st_no, 200)
        self.assertFalse(det_no["sizing"]["present"])

    # Gate 4. Exercise the actual render functions with a small DOM/SVG stand-in.
    def _render(self, check, doc=None):
        with open(os.path.join(STATIC, "vi-vm-history.js"), encoding="utf-8") as fh:
            js = fh.read().replace("vmwareTop: vmwareTop,", """
                state, buildConfigLane, buildListTable, renderDailyTable, renderOvertimeTab,
                renderOverviewTab, ensureFmt, buildStripButton, rightsizeCard,""")
        with open(os.path.join(STATIC, "ops-kit.js"), encoding="utf-8") as fh:
            kit = fh.read()
        subprocess.run(["node"], input="""
            const assert = require("node:assert/strict");
            const document = {querySelector: () => null};
            function el(tag, cls, kids, attrs) {
              return {tag, cls, attrs, kids: [].concat(kids || []), appendChild(c) {this.kids.push(c)}};
            }
            const svg = (tag, a, kids, text) => el(tag, a && a.class, kids || text, a);
            const window = {addEventListener() {}};
        """ + kit + """
            window.OpsKit.chart.svg = svg;
            function find(n, cls) {
              if (!n || !n.tag) return [];
              return ((" " + n.cls + " ").includes(" " + cls + " ") ? [n] : [])
                  .concat(n.kids.flatMap(c => find(c, cls)));
            }
        """ + js + """
            const h = window.VMHistory({src: "/history", el, sevChip: el,
                foldBtn: (key, label) => el("button", null, label)});
            const geom = {W: 540, L: 40, R: 80};
            const doc = """ + json.dumps(doc) + ";\n" + check, text=True, check=True)

    def test_g1_unconfigured_and_duplicate_vcenter_lookups(self):
        other = rs_test._make_vm("other", VC_C_NAME, VC_C_UUID, "vm-other")
        raw, connect = _make_rs_conn([other], [{"name": VC_C_NAME, "ok": True}])
        self.addCleanup(raw.close)
        self.assertIsNotNone(rs_db.read_vm(connect(), VC_C_UUID, "vm-other")["row"])
        get = self._start_http(rs_conn_fn=connect)
        url = "/api/ops/rightsize?id="
        unknown = get(url + VC_A_UUID + ":absent")[:2]
        self.assertEqual(unknown, (404, {"state": "not_found", "vm": None}))
        self.assertEqual(get("/api/ops/rightsize")[1]["vms"], [])
        with patch.object(sp.ops_rightsize.RightsizeReader, "read_vm") as read:
            self.assertEqual(get(url + VC_C_UUID + ":vm-other")[:2], unknown)
            self.view["sources"]["vcenter:" + VC_B_NAME]["vc_uuid"] = VC_A_UUID
            self.assertEqual(get(url + VC_A_UUID + ":vm-resized")[:2], unknown)
            read.assert_not_called()

    def test_g2_ignored_vm_absent_before_counts(self):
        db, view = make_fixture_db_and_view(dt.datetime.now(dt.timezone.utc).date())
        self.addCleanup(db.close)
        get = self._start_http(db, view)
        path = "/api/ops/vm-history?days=7"
        before = get(path)[1]
        vm = next(r for r in before["vms"] if r["name"] == "app-resized")
        self.assertEqual(vm["over"]["cpu"], 4)
        choices = {"entries": [{"kind": "vm", "ref": vm["id"], "mode": "ignore"}],
                   "rules": [{"scope": "prefix", "what": "vm", "value": "sitea-new", "mode": "hide"}]}
        with patch.object(sp.ops_hide.HideStore, "read", return_value=choices):
            after = get(path)[1]
        self.assertNotIn(vm["id"], [r["id"] for r in after["vms"]])
        self.assertEqual(after["counts"]["all"], before["counts"]["all"] - 2)
        self.assertEqual(after["counts"]["cpu"], before["counts"]["cpu"] - 1)
        self.assertTrue(before["meta"]["gaps"])
        self.assertFalse(after["meta"]["gaps"])
        _, filtered = vmh.list_history(self.db.connect, "?", self.view, self.cfg, VIEWER,
                                       now=NOW, exclude_vms=["APP-*"])
        self.assertNotIn("app-resized", [r["name"] for r in filtered["vms"]])

    def test_g3_stored_sizes_all_transitions_and_blank_days(self):
        self._render("""
            function lane(sizes) {
              const from = Date.UTC(2026, 11, 1), D = 86400000;
              const daily = sizes.map((n,i) => ({day: new Date(from+i*D).toISOString().slice(0,10),
                  cpus:n, memory_mb:n && n*4096}));
              return h.buildConfigLane({daily, series:{from, to:from+sizes.length*D}}, geom);
            }
            const labels = n => find(n,"vmh-strip-ax").map(t => t.kids[0]).slice(2);
            assert.deepEqual(labels(lane(Array(7).fill(8))), ["8 vCPU","32 GB"]);
            const changed = lane([2,4,8].flatMap(n => Array(10).fill(n)));
            assert.deepEqual(labels(changed), ["2 vCPU","4 vCPU","8 vCPU","8 GB","16 GB","32 GB"]);
            for (const cls of ["vmh-s-cpu","vmh-s-mem"]) {
              const bars = find(lane([8,null,8]),cls);
              assert.equal(bars.length,2);
              assert.ok(bars[0].attrs.x2 < bars[1].attrs.x1);
            }
        """)

    def test_g4_newest_daily_name_on_list_and_sheet(self):
        self.db.raw.execute("UPDATE vm_metric_day SET name=CASE WHEN utc_day>=? THEN 'a-new' ELSE 'z-old' END "
                            "WHERE vm_uuid='vm-resized'", (DAY - dt.timedelta(days=1),))
        for live in (True, False):
            if not live:
                self.view["sources"]["vcenter:" + VC_A_NAME]["snap"]["vms"].pop(0)
            _, listing = vmh.list_history(self.db.connect, "?", self.view, self.cfg, VIEWER, now=NOW)
            vm = next(r for r in listing["vms"] if r["vm_uuid"] == "vm-resized")
            _, sheet = vmh.vm_detail(self.db.connect, "?", self.view, self.cfg, VIEWER, vm["id"], now=NOW)
            self.assertEqual((vm["name"], sheet["vm"]["name"]), ("a-new", "a-new"))

    def test_g5_unrounded_memory_limit(self):
        self.db.raw.execute("UPDATE vm_metric_day SET mem_p95=8999 WHERE vm_uuid='vm-resized'")
        _, listing = vmh.list_history(self.db.connect, "?", self.view, self.cfg, VIEWER, now=NOW)
        vm = next(r for r in listing["vms"] if r["vm_uuid"] == "vm-resized")
        self.assertEqual(vm["over"]["mem"], 0)
        _, doc = vmh.vm_detail(self.db.connect, "?", self.view, self.cfg, VIEWER, "vm-101", now=NOW)
        self.assertEqual(doc["daily"][-1]["mem"]["p95"], 89.99)
        self._render("""
            h.state.measure = "mem";
            const table = h.renderDailyTable(doc);
            assert.equal(find(table,"vmh-high").length,0);
            assert.ok(find(table,"num").some(n => n.kids[0] === "<90.0"));
            doc.daily[0].mem.p95 = 90;
            assert.equal(find(h.renderDailyTable(doc),"vmh-high").length,1);
        """, doc)

    def test_g6_powered_off_six_short_days(self):
        self.db.raw.execute("UPDATE vm_metric_day SET cpu_n=100, vm_uuid='vm-off' "
                            "WHERE vm_uuid='vm-resized' AND utc_day<?", (DAY,))
        _, listing = vmh.list_history(self.db.connect, "?", self.view, self.cfg, VIEWER, now=NOW)
        vm = next(r for r in listing["vms"] if r["vm_uuid"] == "vm-off")
        self.assertEqual(vm["over"]["gaps"], 6)
        _, doc = vmh.vm_detail(self.db.connect, "?", self.view, self.cfg, VIEWER, "vm-104", "7d", now=NOW)
        self.assertTrue(doc["vm"]["powered_off"])
        self.assertEqual(len(doc["daily"]), 6)
        self._render("""
            assert.equal(find(h.renderOvertimeTab(doc,doc.vm),"vmh-focus-card").length,1);
        """, doc)

    def test_g7_days_over_total_under_cpu_lens(self):
        self._render("""
            h.state.lens = "cpu";
            h.state.sortCol = "daysOver";
            const t = h.buildListTable({vms:[
              {id:"a", name:"a", over:{cpu:4, mem:1, all:5}},
              {id:"b", name:"b", over:{cpu:3, mem:3, all:6}}]});
            assert.deepEqual(find(t,"vmh-vm-row").map(r => find(r,"vmh-c-days")[0].kids[0]),
                             ["6 of 7","5 of 7"]);
        """)

    def test_g8_independent_daily_maxima(self):
        self._render("""
            const pts = {balloon:[[1,0,60]],swapped:[[1,0,60]]};
            const strip = h.buildStripButton({series:{from:0,to:2,pts},limits:{taken_mb:100}}, "taken", geom);
            const a = find(strip,"vmh-bar-a")[0].attrs, b = find(strip,"vmh-bar-b")[0].attrs;
            assert.ok(+a.x + +a.width <= +b.x);
            assert.equal(a.y, b.y);
            assert.ok(+b.y > +find(strip,"vmh-limit-thin")[0].attrs.y1);
        """)

    def test_g9_late_lookup_after_cached_selection(self):
        with open(os.path.join(STATIC, "vi-rightsize.js"), encoding="utf-8") as fh:
            js = fh.read()
        subprocess.run(["node"], input="""
            const assert = require("node:assert/strict");
            const window = {addEventListener(){}, portalResponseJson: r => Promise.resolve(r)};
            const shown = [], document = {getElementById: id => shown.push(id), querySelector: () => null};
            let reply;
            const fetch = url => url.includes("?") ? new Promise(r => reply=r)
                : Promise.resolve({ok:true,state:"ok",vms:[{id:"2",lane:"back"}]});
        """ + js + """
            const rs = window.SARightsize;
            rs.init("/rightsize");
            setImmediate(async () => {
              rs.route("vm","1001");
              rs.route("vm","2");
              reply({ok:true,vm:{id:"1001",lane:"add"}});
              await new Promise(setImmediate);
              assert.deepEqual(shown,["rs-vm-2"]);
              rs.route("vm","1002");
              reply({ok:true,vm:{id:"1001",lane:"add"}});
              await new Promise(setImmediate);
              assert.deepEqual(shown,["rs-vm-2"]);
              rs.route("vm","1001");
              rs.route("","");
              reply({ok:true,vm:{id:"1001",lane:"add"}});
              await new Promise(setImmediate);
              assert.deepEqual(shown,["rs-vm-2"]);
              rs.route("vm","1001");
              reply({ok:true,vm:{id:"1001",lane:"add"}});
              await new Promise(setImmediate);
              assert.deepEqual(shown,["rs-vm-2","rs-vm-1001"]);
            });
        """, text=True, check=True)

    def test_g10_repeated_sheet_lookup_no_schema_or_metadata(self):
        vm = rs_test._make_vm("app-resized", VC_A_NAME, VC_A_UUID, "vm-resized", "vm-101")
        raw, connect = _make_rs_conn([vm], [{"name": VC_A_NAME, "ok": True}])
        self.addCleanup(raw.close)
        statements = []
        raw.set_trace_callback(statements.append)
        reader = sp.ops_rightsize.RightsizeReader(connect=connect)
        for _ in range(2):
            _, doc = vmh.vm_detail(self.db.connect, "?", self.view, self.cfg, VIEWER,
                                   "vm-101", now=NOW, rs_reader=reader)
            self.assertTrue(doc["sizing"]["present"])
        self.assertEqual(len(statements), 2)
        self.assertTrue(all("vm_rightsize_result" in sql for sql in statements))
        raw.execute("DROP TABLE vm_rightsize_result")
        self.assertFalse(rs_db.read_vm(connect(), VC_A_UUID, "vm-resized")["present"])

    def test_g11_both_stored_changes_in_overview(self):
        self._render("""
            const card = h.rightsizeCard({present:true,verdict:"Too big",
                cpu:{change:true,now:8,sug:4},mem:{change:true,now:32,sug:16}});
            const text = find(card,"vmh-sadv")[0].kids[0];
            assert.ok(text.includes("8 → 4 vCPU") && text.includes("32 → 16 GB"));
        """)

    def test_n1_off_now_five_busy_days_on_list_and_sheet(self):
        self.view["sources"]["vcenter:" + VC_A_NAME]["snap"]["vms"][3]["name"] = "app-off-hist"
        self.db.raw.execute("UPDATE vm_metric_day SET vm_uuid='vm-off', name='app-off-hist' "
                            "WHERE vm_uuid='vm-long' AND utc_day>=?", (DAY - dt.timedelta(days=4),))
        _, listing = vmh.list_history(self.db.connect, "?", self.view, self.cfg, VIEWER, now=NOW)
        row = next(r for r in listing["vms"] if r["name"] == "app-off-hist")
        _, doc = vmh.vm_detail(self.db.connect, "?", self.view, self.cfg, VIEWER, row["id"], "7d", now=NOW)
        self.assertTrue(doc["vm"]["powered_off"])
        self._render("""
            const row = find(h.buildListTable({vms:[doc.row]}),"vmh-vm-row")[0];
            assert.deepEqual(find(row,"vmh-c-num").map(c => c.kids[0]), ["5 d","5 d","0 d"]);
            assert.equal(find(row,"vmh-c-tkn")[0].kids[0],"5 d");
            assert.equal(find(row,"vmh-c-days")[0].kids[0],"5 of 7");
            const overview = h.renderOverviewTab(doc,doc.vm);
            assert.match(find(overview,"vmh-jump-card")[0].kids[0].kids[0],/^Stored history/);
            assert.equal(find(overview,"vmh-dt-day").length,5);
            assert.equal(find(h.renderOvertimeTab(doc,doc.vm),"vmh-focus-card").length,1);
        """, dict(doc, row=row))

    def test_n2_port_in_vcenter_filters_list_and_single_vm(self):
        vc, name = VC_A_NAME + ":443", "app-ignored01"
        source = self.view["sources"]["vcenter:" + VC_A_NAME]
        source["name"] = vc
        source["snap"]["vms"][1].update(id="vm-107", name=name)
        self.db.raw.execute("UPDATE vm_metric_day SET name=? WHERE vm_uuid='vm-long'", (name,))
        vm = rs_test._make_vm(name, vc, VC_A_UUID, "vm-long", "vm-107")
        raw, connect = _make_rs_conn([vm], [{"name": vc, "ok": True}])
        self.addCleanup(raw.close)
        reader = sp.ops_rightsize.RightsizeReader(connect=connect)
        args = self.db.connect, "?", self.view, self.cfg, VIEWER
        ref = vc + ":vm-107"
        _, before = vmh.list_history(*args, now=NOW)
        row = next(r for r in before["vms"] if r["id"] == ref)
        self.assertEqual((row["over"]["cpu"], row["over"]["mem"]), (7, 7))
        self.assertTrue(vmh.vm_detail(*args, ref, now=NOW, rs_reader=reader)[1]["sizing"]["present"])
        for mode in ("ignore", "hide", "exclude"):
            choices = {"entries": [{"kind": "vm", "ref": ref, "mode": mode}]}
            opts = {"exclude_vms": [name]} if mode == "exclude" else {"hide_choices": choices}
            _, after = vmh.list_history(*args, now=NOW, **opts)
            self.assertNotIn(ref, [r["id"] for r in after["vms"]])
            self.assertEqual(after["counts"]["cpu"], before["counts"]["cpu"] - 1)
            self.assertEqual(vmh.vm_detail(*args, ref, now=NOW, rs_reader=reader, **opts),
                             (404, vmh.NOT_FOUND_BODY))
            self.assertFalse(vmh._format_stored_sizing(reader, VC_A_UUID, "vm-long", NOW, **opts)["present"])

    def test_k1_vi_encoded_port_ref_hides_seven_busy_days(self):
        source = self.view["sources"]["vcenter:" + VC_A_NAME]
        source["name"] = VC_A_NAME + ":443"
        source["snap"]["vms"][1].update(id="vm-107", name="app-ignored01")
        self.db.raw.execute("UPDATE vm_metric_day SET name='app-ignored01' WHERE vm_uuid='vm-long'")
        args = self.db.connect, "?", self.view, self.cfg, VIEWER
        _, before = vmh.list_history(*args, now=NOW)
        row = next(r for r in before["vms"] if r["name"] == "app-ignored01")
        self.assertEqual(row["over"]["cpu"], 7)
        for mode, ref in itertools.product(("hide", "ignore"), (VC_A_NAME + "%3A443:vm-107", VC_A_UUID + ":vm-107")):
            choices = {"entries": [{"kind": "vm", "ref": ref, "mode": mode}]}
            _, after = vmh.list_history(*args, now=NOW, hide_choices=choices)
            self.assertNotIn(row["id"], [r["id"] for r in after["vms"]])
            self.assertEqual(after["counts"]["cpu"], before["counts"]["cpu"] - 1)
            self.assertEqual(vmh.vm_detail(*args, row["id"], now=NOW, hide_choices=choices),
                             (404, vmh.NOT_FOUND_BODY))

    def test_k2_retired_vm_hidden_by_stored_ref_in_one_batch(self):
        vm = rs_test._make_vm("app-resized", VC_A_NAME, VC_A_UUID, "vm-resized", "vm-101")
        raw, connect = _make_rs_conn([vm], [{"name": VC_A_NAME, "ok": True}])
        self.addCleanup(raw.close)
        reader = sp.ops_rightsize.RightsizeReader(connect=connect)
        args = self.db.connect, "?", self.view, self.cfg, VIEWER
        _, before = vmh.list_history(*args, now=NOW)
        row = next(r for r in before["vms"] if r["name"] == "app-resized")
        self.assertEqual(row["over"]["cpu"], 4)
        for source in self.view["sources"].values():
            source["snap"]["vms"].clear()
        statements = []
        raw.set_trace_callback(statements.append)
        for mode in ("hide", "ignore"):
            choices = {"entries": [{"kind": "vm", "ref": VC_A_NAME + ":vm-101", "mode": mode}]}   # the page's own ref form
            statements.clear()
            _, after = vmh.list_history(*args, now=NOW, rs_reader=reader, hide_choices=choices)
            self.assertNotIn("app-resized", [r["name"] for r in after["vms"]])
            self.assertEqual(after["counts"]["all"], 2)
            self.assertEqual(after["counts"]["cpu"], before["counts"]["cpu"] - 1)
            self.assertEqual(len(statements), 1)
            self.assertIn("vm_rightsize_result", statements[0])
            self.assertEqual(vmh.vm_detail(*args, VC_A_UUID + ":vm-resized", now=NOW,
                                           rs_reader=reader, hide_choices=choices), (404, vmh.NOT_FOUND_BODY))

    def test_k3_resize_requires_both_values_per_measure(self):
        for old, new, expected in (
            ((2, None), (4, 8192), ["Size changed: 2 → 4 vCPU"]),
            ((2, 8192), (4, None), ["Size changed: 2 → 4 vCPU"]),
            ((None, 4096), (4, 8192), ["Size changed: 4 → 8 GB"]),
            ((2, None), (None, 8192), []),
            ((2, 512), (2, 1024), ["Size changed: 0.5 → 1 GB"]),
            ((2, 8192), (2, 8200), []),
        ):
            rows = [dict(utc_day=DAY - dt.timedelta(days=1), cpus=old[0], memory_mb=old[1]),
                    dict(utc_day=DAY, cpus=new[0], memory_mb=new[1])]
            self.assertEqual([e["text"] for e in vmh._build_events(rows, ZoneInfo("Europe/Berlin"))], expected)

    def test_n3_retired_vm_uses_four_stored_sizes(self):
        self.db.raw.execute("UPDATE vm_metric_day SET vm_uuid='vm-ret16', cpus=16, memory_mb=65536 "
                            "WHERE vm_uuid='vm-resized' AND utc_day>=?", (DAY - dt.timedelta(days=3),))
        _, doc = vmh.vm_detail(self.db.connect, "?", self.view, self.cfg, VIEWER,
                               VC_A_UUID + ":vm-ret16", "7d", now=NOW)
        self.assertFalse(doc["vm"]["in_inventory"])
        self.assertEqual(len(doc["daily"]), 4)
        self._render("""
            const lane = h.buildConfigLane(doc,geom);
            assert.deepEqual(find(lane,"vmh-strip-ax").map(t => t.kids[0]).slice(2),["16 vCPU","64 GB"]);
        """, doc)

    def _gap_sheet(self):
        today = dt.date(2026, 12, 30)
        db, view = make_fixture_db_and_view(today)
        self.addCleanup(db.close)
        db.raw.execute("DELETE FROM vm_metric_day WHERE utc_day='2026-12-27'")
        db.raw.execute("UPDATE vm_metric_day SET name='app-gap1', cpu_limit_mhz=4000, "
                       "boot_time='2026-12-28 07:15:00' WHERE vm_uuid='vm-resized' AND utc_day>='2026-12-28'")
        now = dt.datetime(2026, 12, 30, 12, tzinfo=dt.timezone.utc).timestamp()
        return vmh.vm_detail(db.connect, "?", view, self.cfg, VIEWER, "vm-101", "7d", now=now)[1]

    def test_n4_berlin_gap_and_axis_use_utc_days(self):
        self._render("""
            h.ensureFmt(doc.meta);
            const chart = h.renderOvertimeTab(doc,doc.vm);
            assert.equal(find(chart,"vmh-issue")[0].kids[0],"△ 27 Dec · No readings (UTC day)");
            const ticks = find(chart,"vmh-axis").slice(-5);
            assert.equal(ticks[0].kids[0],"24 Dec");
            assert.equal(ticks[4].kids[0],"30 Dec");
            doc.gaps[0].from -= 86400000;
            doc.gaps[0].why = "No readings (2 UTC days)";
            const range = find(h.renderOvertimeTab(doc,doc.vm),"vmh-issue")[0];
            assert.equal(range.kids[0],"△ 26 Dec – 27 Dec · No readings (2 UTC days)");
        """, self._gap_sheet())

    def test_n5_berlin_only_restart_has_time_once(self):
        self._render(r"""
            h.ensureFmt(doc.meta);
            const chart = h.renderOvertimeTab(doc,doc.vm);
            const rows = find(chart,"vmh-evrow").map(r => r.kids.map(k => k.kids[0]).join(" "));
            const titles = find(chart,"vmh-flag").map(f => f.kids[0].kids[0]);
            for (const labels of [rows,titles]) {
              assert.equal(labels.length,4);
              assert.equal(labels.filter(label => label.includes("Restarted")).length,1);
              for (const label of labels) {
                assert.ok(label.includes("28 Dec"));
                assert.deepEqual(label.match(/\d\d:\d\d/g) || [], label.includes("Restarted") ? ["08:15"] : []);
              }
            }
        """, self._gap_sheet())

    # ---------- Constant SQL statement count ----------
    def test_list_statement_count_constant_10_vs_2000_vms_production_wiring(self):
        def run_for(n_vms):
            today = dt.datetime.now(dt.timezone.utc).date()
            raw = sqlite3.connect(":memory:", detect_types=sqlite3.PARSE_DECLTYPES, check_same_thread=False)
            self.addCleanup(raw.close)
            raw.execute(metrics_db.CREATE.split(",\n  KEY")[0] + ")")
            raw.execute(
                "CREATE TABLE IF NOT EXISTS schema_version ("
                "component VARCHAR(64) NOT NULL PRIMARY KEY, version INT NOT NULL, applied_at DATETIME NOT NULL)"
            )
            raw.execute("INSERT INTO schema_version (component, version, applied_at) VALUES ('vm_metrics', 1, '2026-09-01 00:00:00')")
            cols = ("vc_uuid", "vm_uuid", "utc_day", "step_seconds", "name", "cpus", "memory_mb", "host_mhz",
                    "cpu_limit_mhz", "mem_limit_mb", "last_sample", "cpu_run_85", "has_points",
                    "cpu_p95", "cpu_max", "cpu_n", "mhz_p95", "mhz_max", "mem_p95", "ready_p95",
                    "balloon_max", "swapped_max", "maxlimited_max", "maxlimited_n", "swapped_n")
            now_s = int(dt.datetime.now(dt.timezone.utc).timestamp())
            rows = []
            vms = []
            for i in range(n_vms):
                uid = "vm-%04d" % i
                nm = "sitea-app-%04d" % i
                rows.append((VC_A_UUID, uid, (today - dt.timedelta(days=2)).isoformat(), 300, nm, 4, 8192, 2500,
                             -1, -1, now_s, 1, 1, 2000, 9500, 288, 2000, 9500, 4000, 1000, 0, 0, 0, 0, 0))
                rows.append((VC_A_UUID, uid, (today - dt.timedelta(days=1)).isoformat(), 300, nm, 8, 16384, 2500,
                             -1, -1, now_s, 1, 1, 2000, 9500, 288, 2000, 9500, 4000, 1000, 0, 0, 0, 0, 0))
                vms.append({"id": uid, "name": nm, "vm_uuid": uid, "host": "esx01.sitea.corp.example.mil",
                            "power": "poweredOn", "vcpu": 8, "mem_mb": 16384, "svc": "App", "pri": "P3"})
            raw.executemany(
                "INSERT INTO vm_metric_day (" + ",".join(cols) + ") VALUES (" + ",".join(["?"] * len(cols)) + ")",
                rows,
            )
            raw.commit()
            view = {
                "sources": {
                    "vcenter:" + VC_A_NAME: {
                        "state": "ok", "vc_uuid": VC_A_UUID,
                        "snap": {
                            "vc_uuid": VC_A_UUID,
                            "hosts": [{"name": "esx01.sitea.corp.example.mil", "cluster": "PROD", "cpu_mhz": 2500}],
                            "vms": vms,
                        },
                    }
                }
            }
            stmts = []

            class FakeAdDb:
                def __init__(self, _cfg, **_kw):
                    pass

                def connect(self):
                    class Conn:
                        def cursor(self):
                            return self

                        def execute(self, sql, params=()):
                            stmts.append(sql)
                            q = sql.replace("%s", "?")
                            if "information_schema.tables" in q:
                                self.cur = raw.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN (?, ?)", params)
                            else:
                                self.cur = raw.execute(q, params)
                            return self.cur.rowcount

                        def fetchall(self):
                            return self.cur.fetchall()

                        def fetchone(self):
                            return self.cur.fetchone()

                        def close(self):
                            pass

                    return Conn()

            with patch.object(sp, "AdDb", FakeAdDb):
                get = self._start_http(db_obj=False, view_obj=view)
                stmts.clear()
                st1, body1, _ = get("/api/ops/vm-history?days=30")
                n_first = len(stmts)
                self.assertEqual(st1, 200, body1)
                self.assertEqual(body1["counts"]["all"], n_vms)
                self.assertFalse(_has_key_recursive(body1, "p95"))
                return n_first

        self.assertEqual(run_for(10), run_for(2000))

    # ---------- Float division parity ----------
    def test_float_division_parity(self):
        src = inspect.getsource(vmh)
        self.assertIn("100e0", src)
        self.assertIn("10e0", src)
        self.assertIn("1e0", src)
        row = vmh._format_daily_row(
            {"utc_day": "2026-12-25", "step_seconds": 7200, "cpus": 4, "memory_mb": 16384, "ready_p95": 1438559}
        )
        self.assertEqual(row["ready"]["p95"], 1438559 / (7200 * 10 * 4))

    # ---------- Scope, access control, error redaction, CSP ----------
    def test_scope_unconfigured_vcenter_and_site_gaps(self):
        vc_other = "44444444-4444-4444-4444-444444444444"
        batch = {}
        for i in range(5):
            d = DAY - dt.timedelta(days=i)
            batch[(vc_other, "vm-other", d, 300)] = (
                dict(name="other-db01", cpus=4, memory_mb=16384, host_mhz=2500, cpu_limit_mhz=-1, mem_limit_mb=-1),
                dict(cpu=_slot_map(5000), mhz=_slot_map(5000), ready=_slot_map(4 * 1000),
                     mem=_slot_map(5000), consumed=_slot_map(4000 * 1024), balloon=_slot_map(0)),
            )
        gap_d = DAY - dt.timedelta(days=2)
        self.db.raw.execute("DELETE FROM vm_metric_day WHERE vc_uuid = ? AND utc_day = ?", (VC_B_UUID, gap_d.isoformat()))
        self.db.raw.commit()
        self.db.write(batch)

        _, doc_all = vmh.list_history(self.db.connect, "?", self.view, self.cfg, VIEWER, days=7, site="ALL", now=NOW)
        self.assertNotIn("other-db01", [v["name"] for v in doc_all["vms"]])
        self.assertNotIn(vc_other, [s["vc_uuid"] for s in doc_all["sources"]])

        self.db.enable_trace(True)
        _, doc_a = vmh.list_history(self.db.connect, "?", self.view, self.cfg, VIEWER, days=7, site="SITEA", now=NOW)
        self.db.enable_trace(False)
        self.assertNotIn(VC_B_UUID, [s["vc_uuid"] for s in doc_a["sources"]])
        self.assertNotIn(VC_B_UUID, [g["vc_uuid"] for g in doc_a["meta"]["gaps"]])
        # Site filter applied BEFORE querying DB: zero statements mention SITEB UUID.
        for sql in self.db.statements:
            self.assertNotIn(VC_B_UUID, sql)

        missing_ans = vmh.vm_detail(self.db.connect, "?", self.view, self.cfg, VIEWER, "does-not-exist", now=NOW)
        for bad_id in (f"{vc_other}:vm-other", "other-db01"):
            self.assertEqual(vmh.vm_detail(self.db.connect, "?", self.view, self.cfg, VIEWER, bad_id, now=NOW), missing_ans)

    def test_no_new_right_and_http_access_check(self):
        self.assertEqual(portal_access.PAGES["ops"]["levels"], ("View", "Pin", "Hide", "Sources"))
        self.assertIn("/api/ops/vm-history", portal_access.PAGES["ops"]["routes"])
        self.assertIn("/api/ops/rightsize", portal_access.PAGES["ops"]["routes"])
        get = self._start_http()
        self.assertEqual(get("/api/ops/vm-history?days=7", VIEWER)[0], 200)
        self.assertEqual(get("/api/ops/vm-history?days=7", OUTSIDER)[0], 403)
        self.assertEqual(get("/api/ops/vm-history/vm?id=vm-101", OUTSIDER)[0], 403)

    def test_error_redacts_secrets_and_no_db(self):
        c0, d0 = vmh.list_history(None, "?", self.view, make_cfg(report_db={}), VIEWER, now=NOW)
        self.assertEqual(c0, 200)
        self.assertFalse(d0["configured"])
        self.db.fail_next = True
        c1, d1 = vmh.list_history(self.db.connect, "?", self.view, self.cfg, VIEWER, now=NOW)
        self.db.fail_next = False
        self.assertEqual(c1, 503)
        self.assertEqual(d1["code"], "SA-OPS-07")
        self.assertNotIn("supersecret", d1["error"])

    def test_static_csp_and_safety(self):
        with open(os.path.join(STATIC, "vi-vm-history.js"), encoding="utf-8") as fh:
            js = fh.read()
        for bad in (".innerHTML", ".outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function",
                    "DOMParser", 'setAttribute("style"', "cssText", "style:"):
            self.assertNotIn(bad, js, bad)
        self.assertEqual(len(re.findall(r"\.\s*json\s*\(", js)), 0)
        self.assertNotRegex(js, r"https?://(?!www\.w3\.org/2000/svg)")
        with open(os.path.join(STATIC, "vi-vm-history.css"), encoding="utf-8") as fh:
            css = re.sub(r"/\*.*?\*/", "", fh.read(), flags=re.S)
        for bad in ("http://", "https://", "@import", "url("):
            self.assertNotIn(bad, css, bad)


if __name__ == "__main__":
    unittest.main()
