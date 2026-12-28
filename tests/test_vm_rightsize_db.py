#!/usr/bin/env python3
"""Offline right-sizing history reader. Reuse the collector's SQLite adapter and packed rows."""
import datetime as dt
import os
import unittest
import weakref
from unittest.mock import Mock, patch

from test_vm_metrics import DAY, NOW, Local, VIM, VMODL, center, db, perf
import site_vmware_rightsize as rs

PARAMS = dict(db=True, db_days=60, point_days=100, min_days=7, cpu_high_pct=85, batch=10,
              db_timeout=10, now=NOW, vcenters=[], validate_certs=True, time_zone="Europe/Berlin")
ENV = dict(REPORT_DB_HOST="192.0.2.1", REPORT_DB_USER="report_reader", REPORT_DB_PASSWORD="test-only",
           REPORT_DB_TLS="true", REPORT_DB_PORT="3309", REPORT_DB_NAME="site_reports")


def inventory(n=1, vc="vc"):
    return [("SITEA", dict(vc_uuid=vc, vms=[
        dict(name="app%04d" % i, vm_uuid="vm-%d" % i, cpus=8, host_mhz=2500, memory_mb=16384,
             stats=dict(interval=7200, days=30, cpu_p95=10, cpu_max_5m=100, year_cpu_day=91,
                        year_mem_top=[["2026-03-31", 45]], failed_windows=["year", "cpu_max_30m"]))
        for i in range(n)], skipped=dict(off=0, templates=0), notes=[], info=[], days=30, interval=7200))]


def samples(value, n=288):
    return dict.fromkeys(range(n), value)


class Reader(unittest.TestCase):
    def test_collector_to_reader_resize_units_and_coverage(self):
        conn = Local()
        self.addCleanup(conn.conn.close)
        batch = {}
        for i in range(7):
            config = dict(name="app01", cpus=4 if i else 8, memory_mb=8192 if i else 16384, host_mhz=2000)
            for uid in ("vm-0", "vm-1"):
                n = 287 if uid == "vm-1" and i == 0 else 288
                data = dict(cpu=samples(10000, n), mhz=samples(8000, n), ready=samples(config["cpus"] * 3000),
                            mem=samples(5000 if i else 2500), consumed=samples(4096 * 1024))
                batch["vc", uid, DAY - dt.timedelta(days=i), 300] = config, data
        for step in (1800, 7200):
            batch["vc", "vm-1", DAY, step] = config, dict(cpu=samples(9500, 86400 // step))
        batch["vc", "vm-1", DAY - dt.timedelta(days=8), 300] = config, dict(cpu=samples(9500))
        batch["vc", "vm-1", DAY + dt.timedelta(days=1), 300] = config, dict(cpu=samples(9500))
        db.write(conn, batch)
        done = inventory(2) + inventory(1, "vc02")
        statements = []
        conn.conn.set_trace_callback(statements.append)
        self.assertEqual(rs.read_history(conn, done, dict(PARAMS, point_days=7), NOW), 1)
        self.assertTrue(all(s.startswith("SELECT ") for s in statements))
        a, b = done[0][1]["vms"]
        st = a["stats"]
        self.assertEqual((st["days"], st["samples"], st["interval"], st["window_days"]), (7, 2016, 300, 7))
        self.assertEqual((st["cpu_p95"], st["cpu_max"], st["ready_p95"], st["mem_p95"], st["consumed_mb_p95"]),
                         (40, 40, 1, 25, 4096))
        self.assertEqual((st["year_cpu_day"], st["year_mem_top"], st["failed_windows"]), (91, [["2026-03-31", 45]], ["year"]))
        self.assertEqual(b["stats"]["interval"], 7200)  # 2015 samples, backfill, expired and future rows
        self.assertEqual(done[1][1]["vms"][0]["stats"]["interval"], 7200)

    def test_partial_utc_days_and_missing_mhz(self):
        conn = Local()
        self.addCleanup(conn.conn.close)
        config = dict(name="app01", cpus=8, memory_mb=8192)
        db.write(conn, {("vc", "vm-0", DAY - dt.timedelta(days=i), 300):
                        (config, dict(cpu=samples(1000), mhz={0: 16000, 287: 16000})) for i in (0, 1)})
        done = inventory()
        self.assertEqual(rs.read_history(conn, done, dict(PARAMS, min_days=1, db_days=1, point_days=0), NOW - 43200), 1)
        st = done[0][1]["vms"][0]["stats"]
        self.assertEqual((st["samples"], st["cpu_p95"], st["cpu_max"]), (288, 10, 80))
        self.assertAlmostEqual(st["peak"], (80 + 80 + 10) / 3)

    def test_recent_half_window_required_per_vm(self):
        conn = Local()
        self.addCleanup(conn.conn.close)
        config = dict(name="app01", cpus=8, memory_mb=16384)
        batch = {}
        for uid, recent in (("vm-0", 0), ("vm-1", 431), ("vm-2", 432)):
            for i in range(53, 60):
                batch["vc", uid, DAY - dt.timedelta(days=i), 300] = config, dict(cpu=samples(1000))
            if recent:
                batch["vc", uid, DAY, 300] = config, dict(cpu=samples(1000))
                batch["vc", uid, DAY - dt.timedelta(days=2), 300] = config, dict(cpu=samples(1000, recent - 288))
        db.write(conn, batch)
        done = inventory(3)
        self.assertEqual(rs.read_history(conn, done, PARAMS, NOW), 1)
        self.assertEqual([v["stats"]["interval"] for v in done[0][1]["vms"]], [7200, 7200, 300])

    def test_percent_fallback_after_resize(self):
        conn = Local()
        self.addCleanup(conn.conn.close)
        config = dict(name="app01", cpus=4, memory_mb=16384)
        db.write(conn, {("vc", "vm-0", DAY - dt.timedelta(days=i), 300):
                        (config, dict(cpu=samples(8000), mhz={0: 16000})) for i in range(7)})
        done = inventory()
        self.assertEqual(rs.read_history(conn, done, PARAMS, NOW), 1)
        st = done[0][1]["vms"][0]["stats"]
        self.assertEqual((st["cpu_p95"], st["cpu_max"]), (40, 80))

    def test_inventory_identity(self):
        content = center(3)
        rows = content.propertyCollector.RetrieveContents
        def retrieve(specs):
            out = rows(specs)
            for prop in out[-1].propSet:
                if prop.name == "config.instanceUuid":
                    prop.val = "vm-0"
                if prop.name == "runtime.powerState":
                    prop.val = "poweredOff"
            return out
        content.propertyCollector.RetrieveContents = retrieve
        with patch.multiple(perf, vim=VIM, vmodl=VMODL):
            vms, _ = perf._list(content, dict(PARAMS, datacenter="", vms=[], clusters=[], exclude=[]))
        self.assertEqual([v.get("vm_uuid") for _, v in vms], [None, "vm-1"])

    def report(self, env, enabled=True, version=1, missing=False, down=False, broken=False, batches=None):
        conn, module = Mock(), Mock(params=dict(PARAMS, db=enabled))
        cur = conn.cursor.return_value
        cur.fetchall.side_effect = [[] if missing else [("vm_metric_day",), ("schema_version",)]] + (batches or [[], []])
        cur.fetchone.return_value = (version,) if version else None
        done = inventory() + inventory(vc="vc02")
        if broken:
            cur.fetchall.side_effect = [[("vm_metric_day",), ("schema_version",)], [], RuntimeError("test-only")]
        with patch.dict(os.environ, env, clear=True), patch.object(rs, "HAS_PYVMOMI", True), \
                patch.object(rs, "AnsibleModule", return_value=module), patch.object(rs, "each_vcenter", return_value=(done, [])), \
                patch.object(rs.db, "HAS_PYMYSQL", True), patch.object(rs.db, "connect", return_value=(conn, "")) as connect:
            if down:
                connect.side_effect = OSError("test-only")
            rs.main()
        if not env or not enabled:
            connect.assert_not_called()
        elif not down:
            self.assertTrue(connect.call_args.args[0]["tls"])
            conn.close.assert_called_once()
            self.assertTrue(all(call.args[0].startswith("SELECT ") for call in cur.execute.call_args_list))
            conn.commit.assert_not_called()
        return module.exit_json.call_args.kwargs

    def test_one_info_and_no_other_change(self):
        baseline = self.report(ENV, enabled=False)
        self.assertEqual(baseline["info"], [])
        for env, opts, why in [({}, {}, "credential"), (ENV, dict(down=True), "unavailable"),
                               (ENV, dict(missing=True), "vm_metric_day"), (ENV, dict(version=2), "version"),
                               (ENV, dict(version=None), "version"), (ENV, dict(broken=True), "read")]:
            with self.subTest(why=why):
                result = self.report(env, **opts)
                line, = result["info"]
                self.assertIn("SA-RIGHT-01", line)
                self.assertIn(why, line)
                self.assertNotIn("test-only", line)
                self.assertEqual(dict(result, info=[]), baseline)
        self.assertEqual(self.report(ENV)["info"], [])

    def test_empty_blob_rejects_whole_report(self):
        packed = db.merge(DAY, 300, {"cpu": samples(1000)}, {})[2::6]
        self.assertNotIn(b"", packed)
        self.assertIsNone(packed[1])
        rows = [("vm-0", DAY - dt.timedelta(days=i), 8, 16384, packed[0]) + (None,) * 6 for i in reversed(range(7))]
        broken = [("vm-0", DAY, 8, 16384, b"") + (None,) * 6]
        result = self.report(ENV, batches=[rows, broken])
        line, = result["info"]
        self.assertIn("SA-RIGHT-01", line)
        self.assertEqual(dict(result, info=[]), self.report(ENV, enabled=False))

    def test_lost_second_batch_keeps_vcenter(self):
        done = inventory(2)
        with patch.object(rs, "stored_batch", side_effect=[[(done[0][1]["vms"][0], dict(interval=300))], OSError()]):
            with self.assertRaises(OSError):
                rs.read_history(None, done, dict(PARAMS, batch=1), NOW)
        self.assertEqual(done, inventory(2))

    def test_3000_by_60_days_one_batch_live(self):
        # Generate all 180,000 packed rows. Run the full math for the first and last VM only.
        class Blob(bytearray):
            pass

        day = db.merge(DAY, 300, {"cpu": samples(1000)}, {})[2]
        live = weakref.WeakValueDictionary()
        class Source:
            count = 0

            def cursor(self):
                return self

            def execute(self, sql, args):
                self.ids = args[1:-2]
                assert len(self.ids) <= 10
                assert not live, "a previous batch of points is still in memory"

            def fetchall(self):
                rows = []
                for uid in self.ids:
                    for n in reversed(range(60)):
                        blob = Blob(day)
                        live[self.count] = blob
                        self.count += 1
                        rows.append((uid, DAY - dt.timedelta(days=n), 8, 16384, blob) + (None,) * 6)
                return rows

        original = rs.stored_stats
        def fast(rows, vm, *args):
            self.assertEqual(len(rows), 60)
            if vm["vm_uuid"] in ("vm-0", "vm-2999"):
                return original(rows, vm, *args)
            return dict(interval=300)

        done, conn = inventory(3000), Source()
        with patch.object(rs, "stored_stats", fast):
            self.assertEqual(rs.read_history(conn, done, PARAMS, NOW), 3000)
        self.assertEqual(conn.count, 180000)
        self.assertFalse(live)
        self.assertEqual(done[0][1]["vms"][-1]["stats"]["samples"], 60 * 288)


if __name__ == "__main__":
    unittest.main()
