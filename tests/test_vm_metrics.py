#!/usr/bin/env python3
"""Offline VM history, including a bounded 3,000-VM trial with --bench. MySQL uses tests/vmware/run_vm_metrics_mysql_test.sh."""
import datetime as dt
import os
from pathlib import Path
import random
import resource
import sqlite3
import sys
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import ansible.module_utils as mu
import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/vmware_vm"
mu.__path__.extend(map(str, [ROOT / "plugins/module_utils", ROLE / "module_utils"]))
sys.path.extend(map(str, [ROLE / "library", ROOT / "roles/aap_templates/library"]))
from ansible.module_utils import site_vcenters as vc, site_vm_metrics_db as db, site_vm_perf as perf
import site_vm_metrics_read as reader
import site_aap_templates as setup

NOW = int(dt.datetime(2026, 12, 27, 23, 55, tzinfo=dt.timezone.utc).timestamp())
DAY = reader.utc(NOW).date()
PARAMS = dict(workers=4, batch=8, create=True, point_days=100, summary_days=400, vcenters=[], validate_certs=True)
VIM = NS(PerformanceManager=NS(MetricId=NS, QuerySpec=NS), VirtualMachine=object, view=NS(ContainerView=object))
VMODL = NS(query=NS(PropertyCollector=NS(FilterSpec=NS, ObjectSpec=NS, TraversalSpec=NS, PropertySpec=NS)))
M = db.MISSING


def center(n=1, steps=(300,), optional=False):
    """Fixed-seed workload. Active CPU, MHz, ready, memory and consumed fluctuate. Balloon and swaps are idle."""
    counters = []
    for i, name in enumerate(db.COUNTERS if optional else db.BASE):
        group, key, rollup = name.split(".")
        counters.append(NS(groupInfo=NS(key=group), nameInfo=NS(key=key), rollupType=rollup, key=i, level=2 if i >= 8 else 1))
    pm = NS(perfCounter=counters, historicalInterval=[NS(enabled=True, level=1, samplingPeriod=s) for s in steps])

    def retrieve(specs):
        assert "config.instanceUuid" in specs[0].propSet[0].pathSet
        return [NS(obj=NS(_moId=i), propSet=[NS(name=k, val=v) for k, v in
                   {"name": "app%04d" % i, "config.instanceUuid": "vm-%d" % i, "config.hardware.numCPU": 4,
                    "config.hardware.memoryMB": 8192, "config.hardware.numCoresPerSocket": 2,
                    "runtime.bootTime": reader.utc(NOW - 86400)}.items()]) for i in range(n)]

    def query(querySpec):
        assert 0 < sum(len(s.metricId) for s in querySpec) <= 64
        result = []
        for s in querySpec:
            step = s.intervalId
            times = [NS(timestamp=reader.utc(i * step), interval=step)
                     for i in range(int(s.startTime.timestamp()) // step + 1, int(s.endTime.timestamp()) // step + 1)]
            rng = random.Random(s.entity._moId)
            values = []
            for mid in s.metricId:
                lo, hi = [(500, 9300), (500, 9300), (0, 1000), (2000, 8000), (4000000, 8000000)][mid.counterId] if mid.counterId < 5 else (0, 0)
                data = [rng.randrange(lo, hi) for _ in times] if hi else [0] * len(times)
                values.append(NS(id=mid, value=data))
            result.append(NS(entity=s.entity, sampleInfo=times, value=values))
        return result

    pm.QueryPerf = query
    return NS(about=NS(instanceUuid="vc"), perfManager=pm, rootFolder=None,
              viewManager=NS(CreateContainerView=lambda *a: NS(Destroy=lambda: None)), propertyCollector=NS(RetrieveContents=retrieve))


def read(content, last=None, save=None, now=NOW):
    with patch.object(reader, "vim", VIM), patch.multiple(perf, vim=VIM, vmodl=VMODL):
        return reader.collect(content, PARAMS, now, lambda _: last or {}, save or len)


class Local:
    """SQLite test adapter for the row operations. The container runs the original MySQL statements."""
    def __init__(self):
        sqlite3.register_adapter(dt.date, dt.date.isoformat)
        sqlite3.register_adapter(dt.datetime, dt.datetime.isoformat)
        sqlite3.register_converter("DATE", lambda x: dt.date.fromisoformat(x.decode()))
        self.conn = sqlite3.connect(":memory:", detect_types=sqlite3.PARSE_DECLTYPES)
        self.conn.execute(db.CREATE.split(",\n  KEY")[0] + ")")
        self.commit, self.rollback = self.conn.commit, self.conn.rollback

    def cursor(self):
        return self

    def execute(self, sql, params=()):
        if " ORDER BY utc_day LIMIT " in sql:
            sql = sql.replace(" WHERE ", " WHERE rowid IN (SELECT rowid FROM vm_metric_day WHERE ") + ")"
        self.cur = self.conn.execute(sql.replace("%s", "?").replace(" FOR UPDATE", ""), params)
        return self.cur.rowcount

    def fetchall(self):
        return self.cur.fetchall()

    def executemany(self, sql, rows):
        assert sql == db.INSERT
        sql = sql.split(" ON DUPLICATE")[0].replace("%s", "?") + " ON CONFLICT DO UPDATE SET " + ",".join(
            k + "=excluded." + k for k in db.DATA)
        self.conn.executemany(sql, rows)


def exercise_rows(conn):
    """Same cases on both SQL engines, including multiple prune batches."""
    cur = conn.cursor()
    def rows(fields):
        cur.execute("SELECT " + fields + " FROM vm_metric_day ORDER BY utc_day, vm_uuid")
        return list(cur.fetchall())

    config = dict(name="app'01", cpus=4, memory_mb=8192, boot_time="2026-03-01T04:05:00Z")
    key = ("vc", "vm-0", DAY, 300)
    assert db.write(conn, {key: (config, {"cpu": {0: 8500, 2: 10500}, "mem": {1: 0}})}) == 1
    assert rows("cpu_n,cpu_run_85,mem_n,mem_max,mhz_n,mhz_max") == [(2, 1, 1, 0, 0, None)]
    renamed = dict(config, name="app02", cpus=8, memory_mb=16384)
    patch_row = {key: (renamed, {"cpu": {0: 1, 1: 9500}})}
    assert db.write(conn, patch_row) == 1
    assert db.write(conn, patch_row) == 0
    assert rows("cpu_n,cpu_p50,cpu_p95,cpu_p99,cpu_max,cpu_run_85") == [(3, 9500, 10500, 10500, 10500, 3)]
    assert db.unpack(rows("cpu")[0][0], 300)[:4] == [8500, 9500, 10500, M]
    assert db.latest(conn, "vc") == {"vm-0": NOW - 285 * 300}
    tomorrow = DAY + dt.timedelta(days=1)
    assert db.write(conn, {("vc", uid, tomorrow, 300): (renamed, {"cpu": {0: 0}})
                           for uid in ("vm-0", "clone")}) == 2
    assert rows("name,cpus,memory_mb") == [("app'01", 4, 8192), ("app02", 8, 16384), ("app02", 8, 16384)]
    assert db.prune(conn, DAY + dt.timedelta(days=500), 0, 0) == [0, 0]
    assert db.prune(conn, DAY + dt.timedelta(days=101), 100, 400, 1) == [0, 1]
    assert rows("cpu,cpu_n,cpu_run_85")[0] == (None, 3, 3)
    assert db.write(conn, patch_row) == 0
    assert db.prune(conn, DAY + dt.timedelta(days=402), 100, 400, 1) == [3, 0]
    assert not rows("name")


class History(unittest.TestCase):
    def test_storage(self):
        local = Local()
        try:
            exercise_rows(local)
        finally:
            local.conn.close()

    def test_dst_midnight_and_missing(self):
        berlin = ZoneInfo("Europe/Berlin")
        for day in (dt.date(2026, 3, 29), dt.date(2026, 10, 25)):
            midnight = int(dt.datetime.combine(day, dt.time(), dt.timezone.utc).timestamp())
            times = [reader.utc(midnight + i * 300).astimezone(berlin) for i in range(-1, 289)]
            values = [1, 0, -1, None, M] + [9000] * 285
            days = db.days(({"cpu": values}, times), 300, midnight - 600, midnight + 86400)
            self.assertEqual(days[day - dt.timedelta(days=1)]["cpu"], {287: 1})
            self.assertEqual(days[day + dt.timedelta(days=1)]["cpu"], {0: 9000})
            self.assertEqual(len(days[day]["cpu"]), 285)
            data = db.merge(day, 300, days[day], {})
            self.assertEqual(data[1], 284)
            self.assertEqual(db.unpack(data[2], 300)[:5], [0, M, M, M, 9000])
            self.assertEqual(db.zlib.decompress(data[2])[:8], b"\0" * 4 + b"\xff" * 4)

    def test_steps_first_run_per_uuid_and_late(self):
        content = center(3, (300, 1800, 7200), True)
        seen = {}
        def keep(batch):
            seen.update(batch)
            return len(batch)
        result = read(content, {"vm-1": NOW - 600, "vm-2": NOW - 90000}, keep)
        self.assertEqual((result["read"], result["with_gaps"], result["queries"]), (3, 1, 3))
        sizes = {}
        for (_, vm, _, step), (_, data) in seen.items():
            sizes[vm, step] = sizes.get((vm, step), 0) + len(data["cpu"])
        self.assertEqual(sizes, {("vm-0", 300): 288, ("vm-0", 1800): 336, ("vm-0", 7200): 360,
                                 ("vm-1", 300): 2, ("vm-2", 300): 288})
        self.assertEqual(len(reader.windows(content.perfManager)[300]), 8)
        content.perfManager.historicalInterval[0].level = 2
        self.assertEqual(len(reader.windows(content.perfManager)[300]), 13)
        self.assertEqual(read(center(10))["queries"], 2)
        with self.assertRaisesRegex(RuntimeError, "300-second"):
            read(center(1, (1800,)))

    def test_refused_batch_missing_and_coarser_rollup(self):
        content = center(4)
        original = content.perfManager.QueryPerf
        def query(querySpec):
            if len(querySpec) > 1 or querySpec[0].entity._moId == 1:
                raise RuntimeError("refused")
            records = original(querySpec)
            if querySpec[0].entity._moId == 2:
                records[0].value[1].value[0] = -1
            if querySpec[0].entity._moId == 3:
                records[0].sampleInfo[0].interval = 1800
            return records
        content.perfManager.QueryPerf = query
        self.assertEqual(read(content), dict(read=3, with_gaps=2, unreadable=1, queries=5, written=3))

    def test_partial_outage_check_mode(self):
        module = NS(params=dict(PARAMS, vcenters=["vc02"]), check_mode=True, fail_json=Mock(side_effect=RuntimeError))
        si = NS(RetrieveContent=center)
        with patch.dict(os.environ, VMWARE_HOST="vc01"), patch.multiple(vc, create=True, SmartConnect=Mock(side_effect=[OSError(), si, OSError(), OSError()]),
                Disconnect=Mock(), vim=NS(fault=NS(InvalidLogin=ValueError, NoPermission=KeyError))), patch.object(reader, "vim", VIM), \
                patch.multiple(perf, vim=VIM, vmodl=VMODL), patch.object(db, "schema", return_value=(False, False)) as schema, \
                patch.object(db, "write") as write, patch.object(db, "prune") as prune:
            changed, result = reader.run(module, None, NOW)
            self.assertFalse(changed)
            schema.assert_called_with(None, False)
            self.assertEqual(result["read"], 1)
            self.assertIn("vc01", result["vcenters"][0]["error"])
            write.assert_not_called()
            prune.assert_not_called()
            with self.assertRaises(RuntimeError):
                reader.run(module, None, NOW)
            self.assertIn("vc02", module.fail_json.call_args.kwargs["msg"])

    def test_schema_version_and_documentation(self):
        manual = (ROOT / "docs/REPORT_DATABASE.md").read_text()
        self.assertIn(db.CREATE + ";", manual)
        self.assertIn("VALUES ('vm_metrics', 1, UTC_TIMESTAMP())", manual)
        conn = Mock()
        cur = conn.cursor.return_value
        cur.fetchall.return_value = []
        cur.fetchone.return_value = None
        self.assertEqual(db.schema(conn, False), (False, False))
        conn.commit.assert_not_called()
        self.assertEqual(db.schema(conn, True), (True, True))
        cur.execute.assert_any_call(db.CREATE)
        self.assertEqual(cur.execute.call_args.args[1], ("vm_metrics", 1))
        cur.fetchall.return_value = [("vm_metric_day",), ("schema_version",)]
        cur.fetchone.return_value = (2,)
        with self.assertRaisesRegex(RuntimeError, "version 2"):
            db.schema(conn, True)

    def test_batch_transaction_and_same_name_on_another_vcenter(self):
        conn = Local()
        self.addCleanup(conn.conn.close)
        entries = {(site, "vm-0", DAY, 300): ({"name": "app01"}, {"cpu": {0: x}})
                   for x, site in enumerate(("vc01", "vc02"))}
        with patch.object(conn, "commit", side_effect=RuntimeError("failed commit")):
            with self.assertRaisesRegex(RuntimeError, "failed commit"):
                db.write(conn, entries)
        self.assertEqual(db.latest(conn, "vc01"), {})
        self.assertEqual(db.write(conn, entries), 2)
        conn.execute("SELECT vc_uuid,cpu_max FROM vm_metric_day ORDER BY vc_uuid")
        self.assertEqual(conn.fetchall(), [("vc01", 0), ("vc02", 1)])

    def test_statistics_and_optional_counters(self):
        self.assertEqual(db.summary(list(range(1, 101)) + [M]), (50, 95, 99, 100, 100))
        content = center(9, optional=True)
        content.perfManager.historicalInterval[0].level = 2
        result = read(content)
        self.assertEqual((result["read"], result["queries"]), (9, 3))
        self.assertEqual(read(content, {"vm-%d" % i: NOW for i in range(9)})["queries"], 0)

    def test_catalog_and_initial_schedule(self):
        entries = yaml.safe_load((ROOT / "aap/job_templates.yml").read_text())["job_templates"]
        entry = next(e for e in entries if e["playbook"] == "playbooks/vm_metrics_collect.yml")
        self.assertEqual(entry["credentials"], ["vmware", "report_db"])
        self.assertEqual(entry["area"], "VMware")
        self.assertFalse(entry.get("survey"))
        job = setup.Templates(None, {}, False)
        job.inventory = job.org_id = 1
        job.tid = {}
        job.write = Mock(return_value={"id": 2})
        job.steps([("create", entry, {}, [(1, "vmware"), (2, "report_db")], None, "")])
        job.write.assert_called_with("POST", "job_templates/2/schedules/", dict(name=entry["name"], enabled=True, extra_data={},
                                     rrule="DTSTART;TZID=Europe/Berlin:20260101T040000 RRULE:FREQ=HOURLY;INTERVAL=12"))


def bench(conn):
    start = time.monotonic()
    result = read(center(3000), db.latest(conn, "vc"), lambda rows: db.write(conn, rows))
    elapsed = time.monotonic() - start
    assert result == dict(read=3000, unreadable=0, with_gaps=0, queries=375, written=3000), result
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*), SUM(" + "+".join("LENGTH(" + k + ")" for k in db.BASE.values()) + ") FROM vm_metric_day")
    n, size = cur.fetchall()[0]
    assert n == 3000
    print("PASS - 3000 x 288 x 8, %.2f seconds, %.1f MiB peak RSS, %.1f bytes packed per VM-day" %
          (elapsed, resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, size / n))


if __name__ == "__main__":
    if "--bench" in sys.argv:
        bench(Local())
    else:
        unittest.main()
