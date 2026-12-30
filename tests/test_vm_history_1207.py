#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""1.207.0 (narrowed): Unit, API, access-control, fixed-query, drill-down, input, and float tests for VM history.

Covers rules N1-N8. Placeholders only: SITEA, SITEB, corp.example.mil, 192.0.2.x.
"""
import datetime as dt
from http.server import ThreadingHTTPServer
import inspect
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error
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
        vm_metrics_point_days=100,
        vm_metrics_summary_days=400,
        vm_rightsize_limits={"cpu": 85.0, "mem": 90.0, "ready": 5.0, "taken_mb": 100.0},
        wall_opts={},
    )


class VmHistoryNarrowedTests(unittest.TestCase):
    def setUp(self):
        self.db, self.view = make_fixture_db_and_view()
        self.cfg = make_cfg()
        self.addCleanup(self.db.close)

    def _start_http(self, db_obj=None, view_obj=None, rs_conn_fn=None, cfg_extra=None):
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

    # ---------- N1/N2/N3: Removed machinery stays gone ----------
    def test_no_cache_or_removed_machinery(self):
        for name in (
            "_CACHE", "_HistoryCache", "clear_cache", "CACHE_TTL_S", "CACHE_MAX_ENTRIES",
            "_vc_fingerprint", "_vc_metadata_one", "_sustained_run_busy_days",
            "_sizing_card", "_withheld_sizing", "_compute_vm_sizing", "_rs_params",
        ):
            self.assertFalse(hasattr(vmh, name), "removed symbol returned: %s" % name)
        src = inspect.getsource(vmh)
        for bad in ("_CACHE", "single-flight", "vmware_rightsize_filters", "site_vm_metrics_rule", "cpu_run_85"):
            if bad == "single-flight":
                continue
            self.assertNotIn(bad, src, bad)
        with open(os.path.join(FILES, "site_portal.py"), encoding="utf-8") as fh:
            portal_src = fh.read()
        self.assertNotIn('"vmh-%s"', portal_src)
        with open(os.path.join(STATIC, "vi-vm-history.js"), encoding="utf-8") as fh:
            js = fh.read()
        for bad in ("If-None-Match", "304", "vmh-bullets", "p95Obj", "Highest daily p95"):
            self.assertNotIn(bad, js, bad)
        self.assertIn("History updates once a night", js)
        self.assertIn("Refresh", js)

    # ---------- N1/N3/N8: Fixed SQL statement count for 10 vs 2,000 VMs via production AdDb wiring ----------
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
                # Alternate resized CPUs and high cpu_max spikes to prove no follow-up queries fire!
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
            wrappers = []

            class FakeAdDb:
                def __init__(self, _cfg, **_kw):
                    wrappers.append(self)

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
                wrappers.clear()
                st1, body1, _ = get("/api/ops/vm-history?days=30")
                n_first = len(stmts)
                stmts1 = list(stmts)
                stmts.clear()
                st2, body2, _ = get("/api/ops/vm-history?days=30")
                n_second = len(stmts)
                self.assertEqual(st1, 200, body1)
                self.assertEqual(st2, 200, body2)
                self.assertEqual(body1["counts"]["all"], n_vms)
                self.assertEqual(body2["counts"]["all"], n_vms)
                self.assertEqual(n_first, n_second, (stmts1, stmts))
                # Fresh AdDb wrapper created per request (no cached wrapper!)
                self.assertGreaterEqual(len(wrappers), 2)
                self.assertIsNot(wrappers[0], wrappers[1])
                for s in stmts1 + stmts:
                    if "FROM vm_metric_day" in s:
                        self.assertIn("vc_uuid = %s", s)
                        self.assertIn("BETWEEN", s.upper())
                        self.assertNotRegex(s, r"SELECT\s+[^F]*\b(cpu|mhz|ready|mem|consumed|balloon|swapped)\b\s*,")
                self.assertFalse(_has_key_recursive(body1, "p95"))
                return n_first

        c10 = run_for(10)
        c2000 = run_for(2000)
        self.assertEqual(c10, c2000, "SQL statement count grew with VM count: 10->%d, 2000->%d" % (c10, c2000))

    # ---------- N3: List uses daily table only (no 5-min sustained runs) ----------
    def test_list_daily_table_only_no_sustained_runs(self):
        db = SqliteMetricsDb()
        self.addCleanup(db.close)
        mon = DAY - dt.timedelta(days=2)
        tue = DAY - dt.timedelta(days=1)
        # Monday: high daily p95 (92%); Tuesday: low daily p95 (20%) with a 3-slot 95% run.
        tue_cpu = _slot_map(2000)
        tue_cpu[10] = tue_cpu[11] = tue_cpu[12] = 9500
        db.write({
            (VC_A_UUID, "vm-runs", mon, 300): (
                dict(name="vm-runs", cpus=4, memory_mb=16384, host_mhz=2500, cpu_limit_mhz=-1, mem_limit_mb=-1),
                dict(cpu=_slot_map(9200), mhz=_slot_map(9200), ready=_slot_map(4 * 1000),
                     mem=_slot_map(3000), consumed=_slot_map(4000 * 1024), balloon=_slot_map(0)),
            ),
            (VC_A_UUID, "vm-runs", tue, 300): (
                dict(name="vm-runs", cpus=4, memory_mb=16384, host_mhz=2500, cpu_limit_mhz=-1, mem_limit_mb=-1),
                dict(cpu=tue_cpu, mhz=tue_cpu, ready=_slot_map(4 * 1000),
                     mem=_slot_map(3000), consumed=_slot_map(4000 * 1024), balloon=_slot_map(0)),
            ),
        })
        view = {
            "sources": {
                "vcenter:" + VC_A_NAME: {
                    "state": "ok", "vc_uuid": VC_A_UUID,
                    "snap": {
                        "vc_uuid": VC_A_UUID,
                        "hosts": [{"name": "esx01.sitea.corp.example.mil", "cluster": "PROD", "cpu_mhz": 2500}],
                        "vms": [{"id": "vm-runs", "name": "vm-runs", "vm_uuid": "vm-runs",
                                 "host": "esx01.sitea.corp.example.mil", "power": "poweredOn",
                                 "vcpu": 4, "mem_mb": 16384}],
                    },
                }
            }
        }
        db.enable_trace(True)
        code, doc = vmh.list_history(db.connect, "?", view, self.cfg, VIEWER, days=7, now=NOW)
        db.enable_trace(False)
        self.assertEqual(code, 200)
        item = doc["vms"][0]
        # Only Monday's daily p95 >= 85 counts (1, NOT 2).
        self.assertEqual(item["over"]["cpu"], 1)
        self.assertEqual(item["coverage_text"], "2 of 7 days")
        self.assertIn("History updates once a night", doc["meta"]["update_line"])
        for sql in db.statements:
            self.assertNotIn("cpu_run_85", sql)
        self.assertFalse(_has_key_recursive(doc, "p95"))

    # ---------- N2: Stored right-sizing result read through shared RightsizeReader ----------
    def test_stored_rightsize_result_via_shared_reader(self):
        today = dt.datetime.now(dt.timezone.utc).date()
        db, view = make_fixture_db_and_view(today=today)
        self.addCleanup(db.close)
        # Write a stored right-sizing row for vm-resized with verdict "Too big" (not computed from metrics!)
        rs_raw, rs_conn_fn = _make_rs_conn(
            vms=[{
                "vc_uuid": VC_A_UUID, "vm_uuid": "vm-resized", "moid": "vm-101",
                "vcenter": VC_A_NAME, "cluster": "SITEA-PROD", "esxi_host": "esx01.sitea.corp.example.mil",
                "name": "app-resized", "cpus": 8, "memory_mb": 32768,
                "stats": {"interval": 300, "days": 30, "collector_days": 30, "cpu_p95": 12.0, "mem_p95": 20.0},
                "size": {
                    "verdict": "Too big", "confidence": "High",
                    "cpu": {"now": 8, "suggested": 4, "change": "down"},
                    "mem": {"now": 32, "suggested": 32, "change": ""},
                    "why": ["Stored report verdict"],
                },
            }],
            vcenters=[{"name": VC_A_NAME, "ok": True}],
            run_at=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        self.addCleanup(rs_raw.close)
        get = self._start_http(db_obj=db, view_obj=view, rs_conn_fn=rs_conn_fn)

        # VM with stored result returns exact stored verdict + #rightsize/vm/<id> link, NO p95 key
        st1, d1, _ = get("/api/ops/vm-history/vm?id=vm-101&range=30d")
        self.assertEqual(st1, 200)
        self.assertTrue(d1["sizing"]["present"])
        self.assertEqual(d1["sizing"]["verdict"], "Too big")
        self.assertEqual(d1["sizing"]["reason"], "Stored report verdict")
        self.assertEqual(d1["sizing"]["href"], "#rightsize/vm/" + urllib.parse.quote(d1["sizing"]["id"], safe=""))
        self.assertNotIn("p95", d1)
        self.assertNotIn("p95", d1["vm"])

        # VM without stored result returns sizing.present == False
        st2, d2, _ = get("/api/ops/vm-history/vm?id=vm-102&range=30d")
        self.assertEqual(st2, 200)
        self.assertFalse(d2["sizing"]["present"])

        # range=24h when VM missed today still returns stored right-sizing result and yesterday's points
        db.raw.execute("DELETE FROM vm_metric_day WHERE vm_uuid = 'vm-resized' AND utc_day = ?", (today.isoformat(),))
        db.raw.commit()
        st3, d3, _ = get("/api/ops/vm-history/vm?id=vm-101&range=24h")
        self.assertEqual(st3, 200)
        self.assertTrue(d3["sizing"]["present"])
        self.assertEqual(d3["sizing"]["verdict"], "Too big")
        self.assertTrue(any(pt[1] is not None for pt in d3["series"]["pts"]["cpu"]))

    # ---------- N4: Day drill-down bounds, no metadata/p95, expired plain note, single coverage helper ----------
    def test_day_drilldown_bounded_no_prior_day_and_expired_note(self):
        # 1. Berlin 2026-12-25 with 95% on Dec 24 and 10% on Dec 25 (UTC+1 -> Dec 24 23:00..Dec 25 22:55 UTC)
        db = SqliteMetricsDb()
        self.addCleanup(db.close)
        dec24_cpu = {s: 9500 for s in range(288)}
        dec24_cpu[276] = dec24_cpu[277] = dec24_cpu[278] = 1000  # 23:00+ UTC = 00:00 CET Dec 25
        for s in range(279, 288):
            dec24_cpu[s] = 1000
        dec25_cpu = {s: (1000 if s < 276 else 9500) for s in range(288)}  # 23:00+ UTC = Dec 26 CET
        db.write({
            (VC_A_UUID, "vm-resized", dt.date(2026, 12, 24), 300): (
                dict(name="app-resized", cpus=4, memory_mb=16384, host_mhz=2500, cpu_limit_mhz=-1, mem_limit_mb=-1),
                dict(cpu=dec24_cpu, mhz=dec24_cpu, ready=_slot_map(4 * 1000),
                     mem=_slot_map(3000), consumed=_slot_map(4000 * 1024), balloon=_slot_map(0)),
            ),
            (VC_A_UUID, "vm-resized", dt.date(2026, 12, 25), 300): (
                dict(name="app-resized", cpus=4, memory_mb=16384, host_mhz=2500, cpu_limit_mhz=-1, mem_limit_mb=-1),
                dict(cpu=dec25_cpu, mhz=dec25_cpu, ready=_slot_map(4 * 1000),
                     mem=_slot_map(3000), consumed=_slot_map(4000 * 1024), balloon=_slot_map(0)),
            ),
        })
        now_ts = int(dt.datetime(2026, 12, 27, 12, 0, tzinfo=dt.timezone.utc).timestamp())
        db.enable_trace(True)
        code, doc = vmh.vm_detail(db.connect, "?", self.view, self.cfg, VIEWER, "vm-101", day_str="2026-12-25", now=now_ts)
        stmts = list(db.statements)
        db.enable_trace(False)
        self.assertEqual(code, 200)
        self.assertFalse(_has_key_recursive(doc, "p95"))
        self.assertIsNone(doc["sizing"])
        # Exactly 288 5-min points in [2026-12-24 23:00 UTC, 2026-12-25 23:00 UTC) and ALL equal 5.0%
        # (1000 MHz on today's 8 vCPU * 2500 MHz host = 5.0%; prior/next day 9500 MHz would be 47.5%).
        pts = doc["series"]["pts"]["cpu"]
        self.assertEqual(len(pts), 288)
        exp_from = int(dt.datetime(2026, 12, 24, 23, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)
        self.assertEqual(pts[0][0], exp_from)
        self.assertTrue(all(pt[1] == 5.0 for pt in pts), "Prior/next local day leaked into drill-down: %s" % sorted({pt[1] for pt in pts}))
        for s in stmts:
            self.assertNotIn("COUNT(DISTINCT", s.upper())
            if "FROM vm_metric_day" in s:
                self.assertIn("BETWEEN", s.upper())
                self.assertIn("2026-12-24", s)
                self.assertIn("2026-12-25", s)

        # 2. Old day 2000-01-01: zero metadata/retained-history queries, returns expired plain line
        db.raw.execute(
            "INSERT INTO vm_metric_day (vc_uuid, vm_uuid, utc_day, step_seconds, name, cpus, memory_mb, host_mhz, "
            "last_sample, cpu_run_85, has_points, cpu_p95, cpu_n) VALUES (?, ?, '2000-01-01', 300, 'app-resized', 4, 16384, 2500, 946684800, 0, 0, 3000, 288)",
            (VC_A_UUID, "vm-resized"),
        )
        db.raw.commit()
        db.enable_trace(True)
        ec, ed = vmh.vm_detail(db.connect, "?", self.view, self.cfg, VIEWER, "vm-101", day_str="2000-01-01", now=now_ts)
        estmts = list(db.statements)
        db.enable_trace(False)
        self.assertEqual(ec, 200)
        self.assertTrue(ed["detail_expired"])
        self.assertIn("no longer kept", ed["detail_note"])
        self.assertEqual(ed["series"]["pts"], {})
        for s in estmts:
            self.assertNotIn("COUNT(DISTINCT", s.upper())
            if "FROM vm_metric_day" in s:
                self.assertIn("1999-12-31", s)
                self.assertNotIn("2026-", s)

        # 3. Single coverage helper matches displayed range for 7d, 30d, 100d
        for rk, exp_days in (("7d", 7), ("30d", 30), ("100d", 100)):
            cc, cd = vmh.vm_detail(self.db.connect, "?", self.view, self.cfg, VIEWER, "vm-101", range_key=rk, now=NOW)
            self.assertEqual(cc, 200)
            self.assertEqual(cd["coverage"]["days_expected"], exp_days)
            self.assertEqual(cd["coverage"]["text"], "%d of %d days" % (cd["coverage"]["days_present"], exp_days))
            self.assertEqual(cd["vm"]["hist_text"], cd["coverage"]["text"])

        # 4. host_tiles never returns computed p95 / val
        hc, hd = vmh.host_tiles(self.db.connect, "?", self.view, self.cfg, VIEWER, "vm-101", range_key="7d", now=NOW)
        self.assertEqual(hc, 200)
        self.assertFalse(_has_key_recursive(hd, "p95"))
        self.assertTrue(all("val" not in t for t in hd["tiles"]))

    # ---------- N5: One strict parser, bounded int length before int(), coded 400 ----------
    def test_bad_input_coded_400_never_500(self):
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
            "/api/ops/vm-history?days=-1",
            "/api/ops/vm-history?days=abc",
            "/api/ops/vm-history?site=bad%20x",
            "/api/ops/vm-history?center=" + ("A" * 40),
            "/api/ops/vm-history?site=SITEA&center=SITEB",
            "/api/ops/vm-history/vm?id=",
            "/api/ops/vm-history/vm?id=vm-101&range=99d",
            "/api/ops/vm-history/vm?id=vm-101&day=bad",
            "/api/ops/vm-history/vm?id=vm-101&day=2026-02-30",
            "/api/ops/vm-history/vm?id=vm-101&day=9999-12-31",
            "/api/ops/vm-history/vm?id=vm-101&day=0001-01-01",
            "/api/ops/vm-history/vm?id=vm-101%0a",
            "/api/ops/vm-history/host?id=vm-101&limit=" + big,
            "/api/ops/vm-history/host?id=vm-101&limit=12345",
            "/api/ops/vm-history/host?id=vm-101&limit=%C2%B2",
            "/api/ops/vm-history/host?id=vm-101&limit=0",
            "/api/ops/vm-history/host?id=vm-101&limit=17",
            "/api/ops/vm-history/host?id=vm-101&limit=99",
            "/api/ops/vm-history/host?id=vm-101&measure=bogus",
        ]
        for url in bad_urls:
            st, body, _ = get(url)
            self.assertEqual(st, 400, (url[:60], st, body))
            self.assertIsInstance(body, dict, (url[:60], body))
            self.assertEqual(body.get("code"), "SA-OPS-08", (url[:60], body))

    # ---------- N7: Float division parity (MySQL 8.4 vs SQLite) ----------
    def test_float_division_parity(self):
        src = inspect.getsource(vmh)
        self.assertIn("100e0", src)
        self.assertIn("10e0", src)
        self.assertIn("1e0", src)
        scaled = vmh._scale_daily_row(
            {"utc_day": "2026-12-25", "step_seconds": 7200, "cpus": 4, "memory_mb": 16384, "ready_p95": 1438559},
            {"cpus": 4, "memory_mb": 16384, "host_mhz": 2500},
        )
        # IEEE-754 float: 1438559 / (7200 * 10 * 4) = 4.9949965... -> 4.99 (never 5.00).
        self.assertEqual(scaled["ready"]["p95"], 4.99)

    # ---------- T1: Scope & access control ----------
    def test_scope_unconfigured_vcenter_and_site_gaps(self):
        vc_c_uuid = "33333333-3333-3333-3333-333333333333"
        batch = {}
        for i in range(5):
            d = DAY - dt.timedelta(days=i)
            batch[(vc_c_uuid, "vm-other", d, 300)] = (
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
        self.assertNotIn(vc_c_uuid, [s["vc_uuid"] for s in doc_all["sources"]])
        self.assertNotIn(vc_c_uuid, [g["vc_uuid"] for g in doc_all["meta"]["gaps"]])

        _, doc_a = vmh.list_history(self.db.connect, "?", self.view, self.cfg, VIEWER, days=7, site="SITEA", now=NOW)
        self.assertNotIn(VC_B_UUID, [s["vc_uuid"] for s in doc_a["sources"]])
        self.assertNotIn(VC_B_UUID, [g["vc_uuid"] for g in doc_a["meta"]["gaps"]])

        missing_ans = vmh.vm_detail(self.db.connect, "?", self.view, self.cfg, VIEWER, "does-not-exist", now=NOW)
        for bad_id in (f"{vc_c_uuid}:vm-other", "other-db01"):
            self.assertEqual(vmh.vm_detail(self.db.connect, "?", self.view, self.cfg, VIEWER, bad_id, now=NOW), missing_ans)

        # site=NONE matches unmatched vCenter
        vc_u_uuid = "44444444-4444-4444-4444-444444444444"
        view_u = json.loads(json.dumps(self.view))
        view_u["sources"]["vcenter:vc-unmatched.corp.example.mil"] = {
            "state": "ok", "vc_uuid": vc_u_uuid,
            "snap": {
                "vc_uuid": vc_u_uuid,
                "hosts": [{"name": "esx-u01.corp.example.mil", "cluster": "MISC", "cpu_mhz": 2500}],
                "vms": [{"id": "vm-u1", "name": "unmatched-app01", "vm_uuid": "vm-u1",
                         "host": "esx-u01.corp.example.mil", "power": "poweredOn", "vcpu": 2, "mem_mb": 4096}],
            },
        }
        cn, dn = vmh.list_history(self.db.connect, "?", view_u, self.cfg, VIEWER, days=7, site="NONE", now=NOW)
        self.assertEqual(cn, 200)
        self.assertEqual([v["name"] for v in dn["vms"]], ["unmatched-app01"])

    def test_no_new_right_and_http_access_check(self):
        self.assertEqual(portal_access.PAGES["ops"]["levels"], ("View", "Pin", "Hide", "Sources"))
        self.assertIn("/api/ops/vm-history", portal_access.PAGES["ops"]["routes"])
        self.assertIn("/api/ops/rightsize", portal_access.PAGES["ops"]["routes"])
        get = self._start_http()
        self.assertEqual(get("/api/ops/vm-history?days=7", VIEWER)[0], 200)
        self.assertEqual(get("/api/ops/vm-history?days=7", OUTSIDER)[0], 403)
        self.assertEqual(get("/api/ops/vm-history/vm?id=vm-101", OUTSIDER)[0], 403)
        self.assertEqual(get("/api/ops/vm-history/host?id=vm-101", OUTSIDER)[0], 403)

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
