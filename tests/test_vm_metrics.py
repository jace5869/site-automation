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
                    "runtime.powerState": "poweredOn", "runtime.bootTime": reader.utc(NOW - 86400)}.items()]) for i in range(n)]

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
        sql = sql.split(" ON DUPLICATE")[0].replace("%s", "?") + " ON CONFLICT DO UPDATE SET " + \
            "host_mhz=COALESCE(vm_metric_day.host_mhz,excluded.host_mhz)," + ",".join(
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
    renamed = dict(config, name="app02", cpus=8, memory_mb=16384, host_mhz=2500)
    patch_row = {key: (renamed, {"cpu": {0: 1, 1: 9500}})}
    assert db.write(conn, patch_row) == 1
    assert db.write(conn, patch_row) == 0
    assert rows("cpu_n,cpu_p50,cpu_p95,cpu_p99,cpu_max,cpu_run_85") == [(3, 9500, 10500, 10500, 10500, 3)]
    assert db.unpack(rows("cpu")[0][0], 300)[:4] == [8500, 9500, 10500, M]
    assert rows("host_mhz") == [(2500,)]
    assert db.latest(conn, "vc") == {"vm-0": {300: NOW - 285 * 300}}
    tomorrow = DAY + dt.timedelta(days=1)
    assert db.write(conn, {("vc", uid, tomorrow, 300): (renamed, {"cpu": {0: 0}})
                           for uid in ("vm-0", "clone")}) == 2
    assert rows("name,cpus,memory_mb") == [("app'01", 4, 8192), ("app02", 8, 16384), ("app02", 8, 16384)]
    assert db.prune(conn, "vc", DAY + dt.timedelta(days=500), 0, 0) == [0, 0]
    assert db.prune(conn, "vc", DAY + dt.timedelta(days=101), 100, 400, 1) == [0, 1]
    assert rows("cpu,cpu_n,cpu_run_85")[0] == (None, 3, 3)
    assert db.write(conn, patch_row) == 0
    assert db.prune(conn, "vc", DAY + dt.timedelta(days=402), 100, 400, 1) == [3, 0]
    assert not rows("name")


class History(unittest.TestCase):
    def test_fill_missing_host_speed_without_new_samples(self):
        conn = Local()
        self.addCleanup(conn.conn.close)
        key = ("vc", "vm1", DAY, 300)
        for speed, written in ((None, 1), (2500, 1), (3000, 0)):
            self.assertEqual(db.write(conn, {key: (dict(name="app01", host_mhz=speed), {"cpu": {0: 2500}})}), written)
        conn.execute("SELECT host_mhz FROM vm_metric_day")
        self.assertEqual(conn.fetchall(), [(2500,)])

    def test_failed_vcenters_keep_other_results_and_skip_pruning(self):
        module = NS(params=dict(PARAMS, vcenters=["vc02", "vc03"]), check_mode=False)
        good, bad = center(2), center(500)
        bad.about.instanceUuid = "failed"
        bad.perfManager.QueryPerf = Mock(side_effect=RuntimeError("NoPermission"))
        original = good.perfManager.QueryPerf
        def partial(querySpec):
            if any(s.entity._moId == 1 for s in querySpec):
                raise RuntimeError("NoPermission")
            return original(querySpec)
        good.perfManager.QueryPerf = partial
        conn = Mock()
        conn.cursor.return_value.fetchone.return_value = (1,)
        sessions = [NS(RetrieveContent=lambda: good), OSError("down"), NS(RetrieveContent=lambda: bad)]
        with patch.dict(os.environ, VMWARE_HOST="vc01"), patch.multiple(vc, create=True, SmartConnect=Mock(side_effect=sessions),
                Disconnect=Mock(), vim=NS(fault=NS(InvalidLogin=ValueError, NoPermission=KeyError))), patch.object(reader, "vim", VIM), \
                patch.multiple(perf, vim=VIM, vmodl=VMODL), patch.multiple(db, schema=Mock(return_value=(True, False)),
                stats=Mock(return_value={}), latest=Mock(return_value={}), write=Mock(side_effect=lambda _, rows: len(rows))), \
                patch.object(db, "prune", return_value=(0, 0)) as prune:
            changed, result = reader.run(module, conn, NOW)
        self.assertTrue(changed)
        self.assertEqual([s["ok"] for s in result["vcenters"]], [True, False, False])
        self.assertIn("1 unreadable", result["vcenters"][0]["note"])
        self.assertEqual((result["read"], result["unreadable"], result["read_errors"], result["written"]), (1, 501, 501, 1))
        self.assertEqual(prune.call_count, 1)
        self.assertIn("vc", prune.call_args.args)
        from test_full_on_purpose import render, tasks
        stop = tasks("roles/vmware_vm/tasks/metrics_collect.yml")[-1]
        data = {"_vm_metrics": {"metrics": result}}
        self.assertTrue(render("{{ " + stop["when"] + " }}", data))
        lines = render(stop["ansible.builtin.fail"]["msg"], data).splitlines()
        self.assertEqual(len(lines), 2)
        for name, line in zip(("vc02", "vc03"), lines):
            self.assertIn(name, line)
            self.assertIn("SA-VMET-02", line)

    def test_reread_24_hours_and_retry_each_missing_step(self):
        conn = Local()
        self.addCleanup(conn.conn.close)
        content = center(1, (300, 1800, 7200))
        boundary = 1767240000
        original = content.perfManager.QueryPerf
        calls = []
        def query(querySpec):
            spec, = querySpec
            calls.append(spec.intervalId)
            if spec.intervalId == 1800 and len(calls) <= 3:
                raise RuntimeError("restart")
            if spec.intervalId != 300:
                return original(querySpec)
            first = spec.endTime.timestamp() == boundary + 300
            start = int(spec.startTime.timestamp())
            times = [NS(timestamp=reader.utc(boundary + (i - 48) * 300), interval=300)
                     for i in range(37 if first else 24, 49) if boundary + (i - 48) * 300 > start]
            return [NS(entity=spec.entity, sampleInfo=times,
                       value=[NS(id=spec.metricId[0], value=[2500 if first else 3000] * len(times)),
                              NS(id=spec.metricId[3], value=[-1 if first else 4200] * len(times))])]
        content.perfManager.QueryPerf = query
        for offset in (300, 43500, 43500):
            read(content, db.latest(conn, "vc"), lambda rows: db.write(conn, rows), boundary + offset)
        self.assertCountEqual(calls, [300, 1800, 7200, 300, 1800, 300])
        conn.execute("SELECT cpu,mem FROM vm_metric_day WHERE step_seconds=300")
        (cpu, mem), = conn.fetchall()
        self.assertEqual(db.unpack(cpu, 300)[24:49], [3000] * 13 + [2500] * 12)
        self.assertEqual(db.unpack(mem, 300)[48], 4200)

    def test_lock_before_schema_release_and_656_keys(self):
        conn = Mock()
        cur = conn.cursor.return_value
        cur.fetchone.return_value = (0,)
        module = NS(params=PARAMS, check_mode=False, fail_json=Mock(side_effect=RuntimeError))
        with patch.object(db, "schema", side_effect=ValueError("schema")) as schema:
            with self.assertRaises(RuntimeError):
                reader.run(module, conn, NOW)
            schema.assert_not_called()
            self.assertIn("GET_LOCK", cur.execute.call_args.args[0])
            self.assertIn("SA-VMET-03", module.fail_json.call_args.kwargs["msg"])
            cur.fetchone.return_value = (1,)
            with self.assertRaises(ValueError):
                reader.run(module, conn, NOW)
            self.assertIn("RELEASE_LOCK", cur.execute.call_args.args[0])
            cur.execute.side_effect = [None, OSError("server gone")]
            with self.assertRaisesRegex(ValueError, "schema"):          # the first error stays the one reported
                reader.run(module, conn, NOW)
            cur.execute.side_effect = None
        cur.fetchall.return_value = []
        cur.fetchone.return_value = None
        db.schema(conn, True)
        self.assertIn("INSERT IGNORE INTO schema_version", cur.execute.call_args.args[0])
        batch = {("vc", "vm%d" % i, dt.date(2026, 12, 28) - dt.timedelta(days=j), step):
                 (dict(name="app01"), {"cpu": {0: 2500}}) for i in range(16)
                 for step, days in ((300, 2), (1800, 8), (7200, 31)) for j in range(days)}
        self.assertEqual(db.write(conn, batch), 656)
        sizes = [len(c.args[1]) // 4 for c in cur.execute.call_args_list if "FOR UPDATE" in c.args[0]]
        self.assertEqual(sum(sizes), 656)
        self.assertLessEqual(max(sizes), 200)

    def test_insert_also_runs_on_mariadb(self):
        self.assertNotIn(" AS ", db.INSERT)              # MariaDB has no row alias in an INSERT
        self.assertIn("VALUES(host_mhz)", db.INSERT.split(" ON DUPLICATE")[1])

    def test_powered_off_never_queried(self):
        content = center(100, (300, 1800, 7200))
        original = content.propertyCollector.RetrieveContents
        def retrieve(specs):
            rows = original(specs)
            for row in rows:
                row.propSet.append(NS(name="runtime.powerState", val="poweredOff"))
            return rows
        content.propertyCollector.RetrieveContents = retrieve
        result = read(content)
        self.assertEqual((result["queries"], result["read"], result["unreadable"]), (0, 0, 0))

    def test_duplicate_uuid_across_batches(self):
        content = center(34)
        original = content.propertyCollector.RetrieveContents
        power = "poweredOn"
        def retrieve(specs):
            rows = original(specs)
            rows[-1].propSet.append(NS(name="config.instanceUuid", val="vm-0"))
            rows[-1].propSet.append(NS(name="runtime.powerState", val=power))
            return rows
        content.propertyCollector.RetrieveContents = retrieve
        seen = {}
        def save(rows):
            seen.update(rows)
            return len(rows)
        for power in ("poweredOn", "poweredOff"):
            result = read(content, save=save)
            self.assertEqual(result["read"], 32)
            self.assertFalse(any(k[1] == "vm-0" for k in seen))
            for name in ("app0000", "app0033"):
                self.assertIn(name, result["note"])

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
        result = read(content, {"vm-1": {300: NOW - 600, 1800: NOW, 7200: NOW},
                                "vm-2": {300: NOW - 90000, 1800: NOW, 7200: NOW}}, keep)
        self.assertEqual((result["read"], result["with_gaps"], result["queries"]), (3, 1, 3))
        sizes = {}
        for (_, vm, _, step), (_, data) in seen.items():
            sizes[vm, step] = sizes.get((vm, step), 0) + len(data["cpu"])
        self.assertEqual(sizes, {("vm-0", 300): 288, ("vm-0", 1800): 336, ("vm-0", 7200): 360,
                                 ("vm-1", 300): 288, ("vm-2", 300): 288})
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
        result = read(content)
        self.assertEqual([result[k] for k in ("read", "with_gaps", "unreadable", "queries", "written", "read_errors")], [3, 2, 1, 5, 3, 1])
        self.assertIn("refused", result["note"])

    def test_partial_outage_check_mode(self):
        module = NS(params=dict(PARAMS, vcenters=["vc02"]), check_mode=True, fail_json=Mock(side_effect=RuntimeError))
        si = NS(RetrieveContent=center)
        conn = Mock()
        conn.cursor.return_value.fetchone.return_value = (1,)
        with patch.dict(os.environ, VMWARE_HOST="vc01"), patch.multiple(vc, create=True, SmartConnect=Mock(side_effect=[OSError(), si, OSError(), OSError()]),
                Disconnect=Mock(), vim=NS(fault=NS(InvalidLogin=ValueError, NoPermission=KeyError))), patch.object(reader, "vim", VIM), \
                patch.multiple(perf, vim=VIM, vmodl=VMODL), patch.object(db, "schema", return_value=(False, False)) as schema, \
                patch.object(db, "write") as write, patch.object(db, "prune") as prune:
            changed, result = reader.run(module, conn, NOW)
            self.assertFalse(changed)
            schema.assert_called_with(conn, False)
            self.assertEqual(result["read"], 1)
            self.assertIn("vc01", result["vcenters"][0]["error"])
            write.assert_not_called()
            prune.assert_not_called()
            _, failed = reader.run(module, conn, NOW)
            self.assertEqual([s["ok"] for s in failed["vcenters"]], [False, False])
            self.assertIn("vc02", failed["vcenters"][1]["error"])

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
        self.assertEqual(db.prune(conn, "vc01", DAY + dt.timedelta(days=402), 100, 400), [1, 0])
        self.assertTrue(db.latest(conn, "vc02"))

    def test_statistics_and_optional_counters(self):
        self.assertEqual(db.summary(list(range(1, 101)) + [M]), (50, 95, 99, 100, 100))
        content = center(9, optional=True)
        content.perfManager.historicalInterval[0].level = 2
        result = read(content)
        self.assertEqual((result["read"], result["queries"]), (9, 3))
        self.assertEqual(read(content, {"vm-%d" % i: {300: NOW} for i in range(9)})["queries"], 3)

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
    assert result == dict(read=3000, unreadable=0, with_gaps=0, queries=375, written=3000, read_errors=0, note="", vc_uuid="vc"), result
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
