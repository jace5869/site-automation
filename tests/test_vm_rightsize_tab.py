#!/usr/bin/env python3
"""Unit tests for the VI & NetApp Right-sizing tab backend, writer, reader, hide/never-hide, and schedule."""
import datetime as dt
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
for p in (
    ROOT / "plugins" / "module_utils",
    ROOT / "plugins" / "filter",
    ROOT / "roles" / "vmware_vm" / "module_utils",
    ROOT / "roles" / "vmware_vm" / "library",
    ROOT / "roles" / "aap_templates" / "library",
    ROOT / "roles" / "site_portal_stack" / "files",
    ROOT / "tests",
):
    sys.path.insert(0, str(p))

import importlib.util  # noqa: E402
import ansible.module_utils  # noqa: E402

def _load_mod(name, path):
    sp_ = importlib.util.spec_from_file_location(name, str(path))
    m_ = importlib.util.module_from_spec(sp_)
    sys.modules[name] = m_
    sp_.loader.exec_module(m_)
    return m_

def _reg_util(mod_name, path):
    m_ = _load_mod("ansible.module_utils." + mod_name, path)
    setattr(ansible.module_utils, mod_name, m_)
    sys.modules[mod_name] = m_
    return m_

report_db = _reg_util("site_report_db", ROOT / "plugins" / "module_utils" / "site_report_db.py")
metrics_db = _reg_util("site_vm_metrics_db", ROOT / "roles" / "vmware_vm" / "module_utils" / "site_vm_metrics_db.py")
rs_db = _reg_util("site_vm_rightsize_db", ROOT / "roles" / "vmware_vm" / "module_utils" / "site_vm_rightsize_db.py")
_reg_util("site_time", ROOT / "plugins" / "module_utils" / "site_time.py")
_reg_util("site_vcenters", ROOT / "roles" / "vmware_vm" / "module_utils" / "site_vcenters.py")
_reg_util("site_vm_perf", ROOT / "roles" / "vmware_vm" / "module_utils" / "site_vm_perf.py")
_reg_util("site_aap", ROOT / "plugins" / "module_utils" / "site_aap.py")
_reg_util("site_aap_workflows", ROOT / "plugins" / "module_utils" / "site_aap_workflows.py")

rs_mod = _load_mod("site_vm_rightsize_db_lib", ROOT / "roles" / "vmware_vm" / "library" / "site_vm_rightsize_db.py")
rs_collect = _load_mod("site_vmware_rightsize_lib", ROOT / "roles" / "vmware_vm" / "library" / "site_vmware_rightsize.py")
import vmware_rightsize_filters as rs_filters  # noqa: E402
import ops_rightsize  # noqa: E402
import ops_hide  # noqa: E402
setup = _load_mod("site_aap_templates_lib", ROOT / "roles" / "aap_templates" / "library" / "site_aap_templates.py")
import site_portal as sp  # noqa: E402


def _sqlite_ddl(mysql_sql):
    s = mysql_sql.replace("BIGINT", "INTEGER").replace("TINYINT", "INTEGER").replace("DOUBLE", "REAL")
    s = re.sub(r",?\s*KEY\s+\w+\s*\([^)]*\)", "", s)
    s = s.split("ENGINE=")[0]
    return s


class SqliteRightsizeConn:
    """In-memory SQLite DB speaking site_vm_rightsize_db's %s DB-API contract."""

    def __init__(self, shared_conn=None):
        self.raw = shared_conn if shared_conn is not None else sqlite3.connect(":memory:", check_same_thread=False)
        self.closed = False

    def cursor(self):
        conn = self

        class Cur:
            def __init__(self):
                self._rows = []

            def execute(self, sql, args=()):
                q = sql
                if q.lstrip().upper().startswith("CREATE TABLE"):
                    q = _sqlite_ddl(q)
                elif "information_schema.tables" in q:
                    have = {r[0] for r in conn.raw.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                    want = [a for a in args if a in have]
                    self._rows = [(w,) for w in want]
                    return len(self._rows)
                if "UTC_TIMESTAMP()" in q:
                    q = q.replace("UTC_TIMESTAMP()", "'2026-12-30 06:30:00'")
                if q.lstrip().upper().startswith("INSERT IGNORE INTO"):
                    q = "INSERT OR IGNORE INTO" + q[len("INSERT IGNORE INTO"):]
                q = q.replace("%s", "?")
                norm = tuple(a.strftime("%Y-%m-%d %H:%M:%S") if isinstance(a, dt.datetime) else a for a in (args or ()))
                c = conn.raw.execute(q, norm)
                self._rows = c.fetchall()
                return c.rowcount

            def executemany(self, sql, rows):
                q = sql.replace("%s", "?")
                norm_rows = [
                    tuple(a.strftime("%Y-%m-%d %H:%M:%S") if isinstance(a, dt.datetime) else a for a in r)
                    for r in rows
                ]
                c = conn.raw.executemany(q, norm_rows)
                return c.rowcount

            def fetchall(self):
                return self._rows

            def fetchone(self):
                return self._rows[0] if self._rows else None

        return Cur()

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()

    def close(self):
        self.closed = True


def _make_vm(name, vcenter="sitea-vc01.corp.example.mil", vc_uuid="vc-a", vm_uuid=None, moid="vm-1",
             cluster="SITEA-PROD", host="esx01.corp.example.mil", cpus=8, mem_mb=32768,
             cpu_p95=12.0, mem_p95=20.0, interval=300, collector_days=60, aria_days=0,
             aria_left_out=0, days=60, samples=None, ready_p95=0.5, consumed_mb_p95=16384,
             balloon=0, swapped=0, cpu_limit_mhz=-1, year_cpu_day=None, year_mem_day=None,
             cpu_days=None, mem_days=None, peak=None, busy_days=0):
    st = {
        "interval": interval,
        "days": days,
        "window_days": 60,
        "samples": samples if samples is not None else int(days * 288 if interval == 300 else days * 12),
        "cpu_p95": cpu_p95,
        "cpu_p95_exact": cpu_p95,
        "cpu_max": peak if peak is not None else cpu_p95,
        "peak": peak if peak is not None else cpu_p95,
        "sustained": peak if peak is not None else cpu_p95,
        "recurring": 0,
        "busy_days": busy_days,
        "ready_p95": ready_p95,
        "mem_p95": mem_p95,
        "mem_max": mem_p95,
        "consumed_mb_p95": consumed_mb_p95,
        "balloon_mb_max": balloon,
        "swapped_mb_max": swapped,
        "aria": aria_days > 0,
        "collector_days": collector_days,
        "aria_days": aria_days,
        "aria_left_out": aria_left_out,
        "history_since": "2026-10-31" if days else "",
        "history_sources": (
            (["vCenter collector"] if collector_days > 0 else []) +
            (["Aria Operations"] if aria_days > 0 else [])
        ),
        "cpu_days": cpu_days if cpu_days is not None else [["2026-12-2%d" % i, cpu_p95] for i in range(5)],
        "mem_days": mem_days if mem_days is not None else [["2026-12-2%d" % i, mem_p95] for i in range(5)],
        "year_cpu_day": year_cpu_day,
        "year_cpu_date": "2026-06-01" if year_cpu_day is not None else "",
        "year_mem_day": year_mem_day,
        "year_mem_date": "2026-06-01" if year_mem_day is not None else "",
        "failed_windows": [],
    }
    vm = {
        "name": name,
        "vcenter": vcenter,
        "vc_uuid": vc_uuid,
        "vm_uuid": vm_uuid if vm_uuid is not None else ("uuid-" + name),
        "moid": moid,
        "datacenter": "DC1",
        "cluster": cluster,
        "esxi_host": host,
        "guest_os": "Red Hat Enterprise Linux 9 (64-bit)",
        "windows": False,
        "cpus": cpus,
        "host_mhz": 2500,
        "memory_mb": mem_mb,
        "cpu_limit_mhz": cpu_limit_mhz,
        "mem_limit_mb": -1,
        "cpu_reservation_mhz": 0,
        "mem_reservation_mb": 0,
        "cpu_hot_add": False,
        "mem_hot_add": False,
        "disks": [],
        "stats": st,
    }
    return vm


class RightsizeDbAndWriterTests(unittest.TestCase):
    def setUp(self):
        self.db = SqliteRightsizeConn()
        self.addCleanup(self.db.raw.close)

    def test_sql_is_mysql84_and_only_full_group_by_safe(self):
        # No deprecated VALUES() inside ON DUPLICATE KEY UPDATE.
        self.assertNotIn("ON DUPLICATE KEY UPDATE", rs_db.INSERT_SQL)
        self.assertIn("ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin", rs_db.CREATE)
        self.assertEqual(rs_db.COMPONENT, "vm_rightsize")
        self.assertEqual(rs_db.SCHEMA_VERSION, 1)

    def test_schema_creation_and_mismatch(self):
        present, created = rs_db.schema(self.db, create=True)
        self.assertTrue(present)
        self.assertTrue(created)
        # Re-run idempotent
        present2, created2 = rs_db.schema(self.db, create=True, require_version=True)
        self.assertTrue(present2)
        self.assertFalse(created2)
        # Wrong version raises SchemaMismatch
        self.db.raw.execute("UPDATE schema_version SET version=99 WHERE component='vm_rightsize'")
        self.db.commit()
        with self.assertRaises(rs_db.SchemaMismatch):
            rs_db.schema(self.db, create=False, require_version=True)

    def test_all_sources_and_all_six_lanes_roundtrip(self):
        rs_db.schema(self.db, create=True)
        vms = [
            # Give back (collector only)
            _make_vm("app-big", cpu_p95=10, mem_p95=15, collector_days=60, aria_days=0, consumed_mb_p95=10240),
            # Add (collector only, busy 4 days)
            _make_vm("app-small", cpus=4, mem_mb=16384, cpu_p95=88, mem_p95=60, collector_days=45, aria_days=0, busy_days=4, peak=92),
            # Check first (Limited)
            _make_vm("app-lim", cpus=4, mem_mb=16384, cpu_p95=50, mem_p95=50, cpu_limit_mhz=4000, peak=95, collector_days=30, aria_days=0),
            # Check first (memory taken back)
            _make_vm("app-taken", cpus=4, mem_mb=16384, cpu_p95=12, mem_p95=20, balloon=600, collector_days=30, aria_days=0),
            # Held by Aria (both collector + Aria)
            _make_vm("app-both", cpus=16, mem_mb=65536, cpu_p95=8, mem_p95=12, collector_days=16, aria_days=44, aria_left_out=2, consumed_mb_p95=16384),
            # Aria only (held)
            _make_vm("app-aria", cpus=8, mem_mb=32768, cpu_p95=6, mem_p95=10, collector_days=0, aria_days=30, consumed_mb_p95=8192),
            # Waiting for history (no history)
            _make_vm("app-new", cpus=4, mem_mb=8192, interval=7200, days=2, samples=24, collector_days=0, aria_days=0),
            # No action (about right, vCenter 2h averages)
            _make_vm("app-ok", cpus=4, mem_mb=16384, interval=7200, days=30, samples=360, cpu_p95=55, mem_p95=55, collector_days=0, aria_days=0, consumed_mb_p95=12000),
            # Check in the guest (no size change)
            _make_vm("app-guest", cpus=4, mem_mb=16384, cpu_p95=55, mem_p95=15, consumed_mb_p95=15000, collector_days=30, aria_days=0),
        ]
        sized = rs_filters.vm_rightsize(vms)
        by_name = {v["name"]: v for v in sized}
        # Ensure Aria hold does not change the report's own verdict or freed totals
        self.assertEqual(by_name["app-both"]["size"]["verdict"], "About right")
        self.assertEqual(by_name["app-both"]["size"]["freed_vcpus"], 0)
        self.assertIsNotNone(by_name["app-both"]["size"]["held_cpu"])
        self.assertIsNotNone(by_name["app-both"]["size"]["held_gb"])
        self.assertTrue(by_name["app-guest"]["size"]["check_guest"])

        vcenters = [{"name": "sitea-vc01.corp.example.mil", "ok": True}]
        run_at = "2026-12-30T05:30:00Z"
        n = rs_db.write_results(self.db, sized, vcenters, run_at, vc_uuids={"sitea-vc01.corp.example.mil": "vc-a"})
        self.assertEqual(n, len(vms))

        res = rs_db.read_results(self.db)
        self.assertTrue(res["present"])
        rows = {r["name"]: r for r in res["rows"]}
        self.assertEqual(rows["app-big"]["next_step"], "back")
        self.assertEqual(rows["app-big"]["history_source"], "collector")
        self.assertEqual(rows["app-small"]["next_step"], "add")
        self.assertEqual(rows["app-lim"]["next_step"], "check")
        self.assertEqual(rows["app-taken"]["next_step"], "check")
        self.assertEqual(rows["app-guest"]["next_step"], "check")
        self.assertEqual(rows["app-both"]["next_step"], "held")
        self.assertEqual(rows["app-both"]["history_source"], "both")
        self.assertEqual((rows["app-both"]["collector_days"], rows["app-both"]["aria_days"], rows["app-both"]["aria_left_out"]), (16, 44, 2))
        self.assertEqual(rows["app-aria"]["next_step"], "held")
        self.assertEqual(rows["app-aria"]["history_source"], "aria")
        self.assertEqual(rows["app-new"]["next_step"], "wait")
        self.assertEqual(rows["app-new"]["history_source"], "none")
        self.assertEqual(rows["app-ok"]["next_step"], "none")
        self.assertEqual(rows["app-ok"]["history_source"], "vcenter")

        # Plain-word source labels
        self.assertEqual(rs_db.source_words("collector", 60, 0, 60), ("vCenter collector", "vCenter collector (60 d)"))
        self.assertEqual(rs_db.source_words("aria", 0, 30, 30), ("Aria Operations", "Aria Operations (30 d)"))
        self.assertEqual(rs_db.source_words("both", 16, 44, 60, 2),
                         ("vCenter collector + Aria Operations", "vCenter collector (16 d) + Aria Operations (44 d), 2 Aria days left out"))
        self.assertEqual(rs_db.source_words("none", 0, 0, 2, 0, 7), ("No history", "No history (2 of 7 d)"))

    def test_replace_full_vs_filtered_and_rollback(self):
        rs_db.schema(self.db, create=True)
        v1 = rs_filters.vm_rightsize([_make_vm("vm-1"), _make_vm("vm-2")])
        vc = [{"name": "sitea-vc01.corp.example.mil", "ok": True}]
        rs_db.write_results(self.db, v1, vc, "2026-12-30T05:30:00Z", replace_vcenters=True, vc_uuids={"sitea-vc01.corp.example.mil": "vc-a"})
        # Filtered run updates vm-1 only and keeps vm-2
        v2 = rs_filters.vm_rightsize([_make_vm("vm-1", cpu_p95=92, busy_days=4, peak=95)])
        rs_db.write_results(self.db, v2, vc, "2026-12-30T06:00:00Z", replace_vcenters=False, vc_uuids={"sitea-vc01.corp.example.mil": "vc-a"})
        rows = {r["name"]: r for r in rs_db.read_results(self.db)["rows"]}
        self.assertEqual(set(rows), {"vm-1", "vm-2"})
        self.assertEqual(rows["vm-1"]["next_step"], "add")
        # Full run removes vm-2
        rs_db.write_results(self.db, v2, vc, "2026-12-30T07:00:00Z", replace_vcenters=True, vc_uuids={"sitea-vc01.corp.example.mil": "vc-a"})
        rows2 = {r["name"]: r for r in rs_db.read_results(self.db)["rows"]}
        self.assertEqual(set(rows2), {"vm-1"})

    def test_writer_module_check_skip_and_safe_warning(self):
        vms = rs_filters.vm_rightsize([_make_vm("vm-a")])
        vc = [{"name": "sitea-vc01.corp.example.mil", "ok": True}]
        params = dict(vms=vms, vcenters=vc, vc_uuids={"sitea-vc01.corp.example.mil": "vc-a"},
                      read_at="2026-12-30T05:30:00Z", opts={}, create=True, replace_vcenters=True, timeout=10)
        # Missing creds -> skipped cleanly
        r0 = rs_mod.save_results(params, {})
        self.assertTrue(r0["skipped"])
        self.assertEqual(r0["warning"], "")
        # Check mode -> no writes
        env = dict(REPORT_DB_HOST="192.0.2.1", REPORT_DB_USER="report_writer", REPORT_DB_PASSWORD="secret-value-99")
        r1 = rs_mod.save_results(params, env, check_mode=True)
        self.assertFalse(r1["changed"])
        self.assertEqual(r1["written"], 1)
        # Permission denied -> SA-RIGHT-02 warning without password leak
        bad_conn = Mock()
        bad_conn.cursor.return_value.execute.side_effect = RuntimeError("INSERT command denied for secret-value-99")
        with patch.object(report_db, "HAS_PYMYSQL", True), patch.object(report_db, "connect", return_value=(bad_conn, "none")):
            r2 = rs_mod.save_results(params, env)
        self.assertFalse(r2["changed"])
        self.assertIn("SA-RIGHT-02", r2["warning"])
        self.assertIn("permission denied", r2["warning"].lower())
        self.assertNotIn("secret-value-99", r2["warning"])

    def test_stored_stats_tracks_collector_and_aria_days(self):
        from test_aria_import_1205 import Database, samples, DAY, NOW
        conn = Database(aria_table=True, aria_version=True)
        self.addCleanup(conn.conn.close)
        cfg = dict(name="app01", cpus=8, memory_mb=16384, host_mhz=2000)
        # 5 collector days + 4 older Aria days + 1 overlapping Aria day (collector must win overlap)
        metrics_db.write(conn, {("vc", "vm-0", DAY - dt.timedelta(days=i), 300):
                                (cfg, dict(cpu=samples(1000), mem=samples(1500))) for i in range(5)})
        metrics_db.write(conn, {("vc", "vm-0", DAY - dt.timedelta(days=i), 300):
                                (cfg, dict(cpu=samples(1200), mem=samples(1500))) for i in range(4, 9)},
                         table=metrics_db.ARIA_TABLE)
        rows = metrics_db.history(conn, [metrics_db.TABLE, metrics_db.ARIA_TABLE], "vc", ["vm-0"],
                                  DAY - dt.timedelta(days=10), DAY, rs_collect.READ)["vm-0"]
        st = rs_collect.stored_stats(rows, dict(name="app01", cpus=8, memory_mb=16384, host_mhz=2000),
                                     dict(db_days=60, min_days=7, cpu_high_pct=85), NOW, dt.timezone.utc, {})
        self.assertEqual((st["collector_days"], st["aria_days"]), (5, 4))
        self.assertTrue(st["aria"])


class RightsizeReaderTests(unittest.TestCase):
    def setUp(self):
        self.raw = sqlite3.connect(":memory:", check_same_thread=False)
        self.addCleanup(self.raw.close)
        self.conn_fn = lambda: SqliteRightsizeConn(self.raw)
        self.now = dt.datetime(2026, 12, 30, 12, 0, tzinfo=dt.timezone.utc).timestamp()

    def _seed(self, vms, run_at="2026-12-30T05:30:00Z"):
        c = self.conn_fn()
        rs_db.schema(c, create=True)
        sized = rs_filters.vm_rightsize(vms)
        rs_db.write_results(c, sized, [{"name": "sitea-vc01.corp.example.mil", "ok": True}], run_at,
                            vc_uuids={"sitea-vc01.corp.example.mil": "vc-a"})

    def test_empty_unconfigured_and_error_states(self):
        unconf = ops_rightsize.RightsizeReader(connect=None).read(now=self.now)
        self.assertEqual(unconf["state"], "unconfigured")
        self.assertIn("VM - right-sizing report", unconf["message"])

        empty = ops_rightsize.RightsizeReader(connect=self.conn_fn).read(now=self.now)
        self.assertEqual(empty["state"], "empty")
        self.assertIn("VM - right-sizing report", empty["message"])

        def boom():
            raise RuntimeError("db down")
        err = ops_rightsize.RightsizeReader(connect=boom).read(now=self.now)
        self.assertEqual(err["state"], "error")
        self.assertNotIn("db down", err["message"])

    def test_fresh_vs_stale_36h(self):
        self._seed([_make_vm("app-big")], run_at="2026-12-30T05:30:00Z")
        fresh = ops_rightsize.RightsizeReader(connect=self.conn_fn, zone="Europe/Berlin").read(now=self.now)
        self.assertEqual(fresh["state"], "ok")
        self.assertFalse(fresh["stale"])
        self.assertIn("CET", fresh["run_text"])

        stale = ops_rightsize.RightsizeReader(connect=self.conn_fn, zone="Europe/Berlin").read(now=self.now + 40 * 3600)
        self.assertTrue(stale["stale"])
        self.assertGreater(stale["age_s"], 36 * 3600)

    def test_hide_never_hide_ignore_expired_and_exclude(self):
        self._seed([
            _make_vm("app-keep"),
            _make_vm("app-hid"),
            _make_vm("tmp-rule-hid"),
            _make_vm("tmp-never-hide"),
            _make_vm("app-ign"),
            _make_vm("app-expired"),
            _make_vm("excl-01"),
        ])
        hide_choices = {
            "entries": [
                {"kind": "vm", "ref": "vc-a:uuid-app-hid", "name": "app-hid", "where": "sitea-vc01", "mode": "hide", "reason": "retire", "until": ""},
                # Never-hide exception overrides prefix rule tmp-
                {"kind": "vm", "ref": "vc-a:uuid-tmp-never-hide", "name": "tmp-never-hide", "where": "sitea-vc01", "mode": "show", "reason": "Exception to rule", "until": ""},
                {"kind": "vm", "ref": "vc-a:uuid-app-ign", "name": "app-ign", "where": "sitea-vc01", "mode": "ignore", "reason": "test", "until": ""},
                {"kind": "vm", "ref": "vc-a:uuid-app-expired", "name": "app-expired", "where": "sitea-vc01", "mode": "hide", "reason": "test", "until": "2020-01-01"},
            ],
            "rules": [
                {"scope": "prefix", "what": "vm", "value": "tmp-", "mode": "hide", "reason": "test", "until": ""},
            ],
        }
        doc = ops_rightsize.RightsizeReader(connect=self.conn_fn).read(
            now=self.now, hide_choices=hide_choices, exclude_vms=["excl-*"]
        )
        names = {v["name"]: v for v in doc["vms"]}
        self.assertEqual(set(names), {"app-keep", "tmp-never-hide", "app-ign", "app-expired"})
        self.assertTrue(names["app-ign"]["ignored"])
        self.assertFalse(names["tmp-never-hide"]["ignored"])
        self.assertEqual(doc["hidden_count"], 2)
        self.assertEqual(doc["ignored_count"], 1)
        self.assertEqual(doc["excluded_count"], 1)
        self.assertEqual(doc["counts"]["checked"], 3)


class CatalogScheduleAndPortalRouteTests(unittest.TestCase):
    def test_catalog_daily_schedule_and_off_switch(self):
        entries = yaml.safe_load((ROOT / "aap/job_templates.yml").read_text())["job_templates"]
        entry = next(e for e in entries if e["playbook"] == "playbooks/vm_rightsizing_report.yml")
        self.assertEqual(entry["schedule"], "DTSTART;TZID=Europe/Berlin:20260101T063000 RRULE:FREQ=DAILY;INTERVAL=1")
        self.assertFalse(entry["schedule_enabled"])
        self.assertFalse(entry["allow_simultaneous"])
        self.assertIn("report_db", entry["optional_credentials"])

        # Off-switch prevents creating schedules
        job_off = setup.Templates(None, {"schedules": False}, False)
        job_off.inventory = job_off.org_id = 1
        job_off.tid = {}
        job_off.write = Mock(return_value={"id": 5})
        job_off.steps([("create", entry, {}, [(1, "vmware")], None, "")])
        self.assertFalse(any("schedules" in c.args[1] for c in job_off.write.call_args_list))

        # Default creates the schedule disabled
        job_on = setup.Templates(None, {"schedules": True}, False)
        job_on.inventory = job_on.org_id = 1
        job_on.tid = {}
        job_on.write = Mock(return_value={"id": 6})
        job_on.steps([("create", entry, {}, [(1, "vmware")], None, "")])
        job_on.write.assert_any_call(
            "POST", "job_templates/6/schedules/",
            {"name": entry["name"], "rrule": entry["schedule"], "enabled": False, "extra_data": {}},
        )

    def test_api_ops_rightsize_route(self):
        tmp = tempfile.mkdtemp(prefix="rs-route-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, tmp, True)
        act_path = os.path.join(tmp, "actions.json")
        with open(act_path, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
        env = {
            "PORTAL_DATA": tmp, "PORTAL_REPORTS": tmp, "PORTAL_ACTIONS": act_path,
            "PORTAL_AAP_URL": "http://127.0.0.1:9", "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_PATH": "/portal/", "PORTAL_WALL": "0", "PORTAL_OPERATIONS": "1",
            "PORTAL_NETAPP": "0", "PORTAL_AD": "0", "PORTAL_SITE_MAP": "0",
            "PORTAL_READERS": '["VIEWER.CAROL.C.9999000003"]', "PORTAL_ADMINS": '["ADMIN.ALICE.A.9999000001"]',
            "PORTAL_PROXY_SECRET": "test-secret",
        }
        cfg = sp.Config(env)
        portal = sp.Portal(cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
        raw = sqlite3.connect(":memory:", check_same_thread=False)
        self.addCleanup(raw.close)
        c = SqliteRightsizeConn(raw)
        rs_db.schema(c, create=True)
        rs_db.write_results(c, rs_filters.vm_rightsize([_make_vm("app-big")]),
                            [{"name": "sitea-vc01.corp.example.mil", "ok": True}],
                            "2026-12-30T05:30:00Z", vc_uuids={"sitea-vc01.corp.example.mil": "vc-a"})
        static_dir = str(ROOT / "roles" / "site_portal_stack" / "files" / "static")
        handler = sp.make_handler(cfg, portal, static_dir, rightsize_db=lambda: SqliteRightsizeConn(raw))
        srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        url = "http://127.0.0.1:%d/api/ops/rightsize" % srv.server_address[1]
        req = urllib.request.Request(url, headers={
            "X-SSL-Client-Verify": "SUCCESS",
            "X-SSL-Client-S-DN": "CN=VIEWER.CAROL.C.9999000003",
            "X-Portal-Proxy-Secret": "test-secret",
        })
        with urllib.request.urlopen(req, timeout=10) as resp:
            self.assertEqual(resp.status, 200)
            body = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(body["state"], "ok")
        self.assertEqual(body["vms"][0]["name"], "app-big")

        # Outsider is refused (403)
        req_bad = urllib.request.Request(url, headers={
            "X-SSL-Client-Verify": "SUCCESS",
            "X-SSL-Client-S-DN": "CN=OUTSIDER.DAN.D.9999000004",
            "X-Portal-Proxy-Secret": "test-secret",
        })
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req_bad, timeout=10)
        self.assertEqual(ctx.exception.code, 403)


if __name__ == "__main__":
    unittest.main()
