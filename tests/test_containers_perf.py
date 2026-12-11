#!/usr/bin/env python3
"""Collector units, restart boundaries and the real chart query at each resolution."""
from datetime import datetime, timedelta, timezone
import json
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch
from pathlib import Path

from test_containers import containers_page
import site_podman_perf as perf


class Performance(unittest.TestCase):
    def test_archive(self):
        csv = """Time,hinv.ncpu,kernel.all.cpu.user,mem.physmem,mem.util.available,kernel.all.load[1 minute],network.interface.in.bytes[eno1],network.interface.in.bytes[lo],filesys.used[/],filesys.capacity[/],podman.container.stats.cpu[aaaaaaaaaaaa]
60,2,100,4194304,1048576,2,1000,3,20,100,0
70,2,1100,4194304,1048576,NaN,201000,7,30,100,1000000000
80,2,0,4194304,1048576,4,301000,12,10,100,0
120,2,0,NaN,NaN,NaN,NaN,0,21,100,0
"""
        points, fs = perf.parse(csv, {"eno1"}, 60, 120, 1e-9)
        rows = {(m, i): v for t, m, i, v in points if t == 60}
        self.assertEqual(fs, {"time": 80, "filesystems": {"/": {"mount": "/", "used_kib": 10, "capacity_kib": 100}}})
        self.assertNotIn(("user", ""), rows)
        self.assertEqual(rows["used", ""], 3)
        self.assertEqual(rows["load", ""], 3)
        self.assertEqual(rows["in.bytes", ""], .015)
        self.assertEqual(rows["cpu", "id:aaaaaaaaaaaa"], 10)
        self.assertNotIn(("cpu_total", ""), rows)
        self.assertFalse(any(t >= 120 for t, *_ in points))

    def test_cpu_state_deltas_and_hotplug(self):
        states = ("user", "nice", "sys", "idle", "wait.total", "irq.hard", "irq.soft", "steal")
        header = "Time,hinv.ncpu," + ",".join(perf.CPU + state for state in states)
        csv = "\n".join([header, "50,4,0,0,0,0,0,0,0,0", "60,2,30000,0,0,0,0,0,0,0",
                         "120,2,30000,120000,0,0,0,0,0,0", "130,2,30000,120000,0,10000,5000,2000,2000,1000"])
        points, _ = perf.parse(csv, set(), 60, 180)
        rows = {(t, m): v for t, m, _, v in points}
        self.assertNotIn((60, "cpu_total"), rows)
        self.assertNotIn((60, "user"), rows)
        self.assertEqual(rows[120, "cpu_total"], 75)  # mean of 100% nice and 50% non-idle
        self.assertEqual(rows[120, "wait"], 12.5)
        self.assertTrue(all(perf.CPU + state in perf.METRICS for state in states))

    def test_missing_mount_labels(self):
        for missing in ("N/A", "", "?"):
            csv = ("Time,filesys.capacity[a],filesys.full[a],filesys.mountdir[a],"
                   "filesys.capacity[b],filesys.full[b],filesys.mountdir[b],"
                   "filesys.capacity[c],filesys.full[c],filesys.mountdir[c]\n"
                   f"60,100,95,{missing},100,20,{missing},200,50,/srv")
            _, mounts = perf.parse(csv, set(), 60, 120)
            rows = mounts["filesystems"]
            self.assertEqual([(k, v["mount"], v["used_kib"]) for k, v in rows.items()],
                             [("a", "a", 95), ("b", "b", 20), ("c", "/srv", 100)])

    def test_recreated_container(self):
        old, new = "a" * 64, "b" * 64
        csv = (f"Time,podman.container.stats.mem_usage[{old}],podman.container.name[{old}],"
               f"podman.container.stats.mem_usage[{new}],podman.container.name[{new}]\n"
               "60,104857600,web,N/A,N/A\n70,N/A,N/A,1048576,web")
        points, _ = perf.parse(csv, set(), 60, 120)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "reports"
            connect = lambda: sqlite3.connect(path)
            with connect() as db:
                db.execute("CREATE TABLE podman_perf(host,minute,metric,instance,value)")
                db.executemany("INSERT INTO podman_perf VALUES ('app01',?,?,?,?)", points)
            for cid, value in ((old, 100), (new, 1)):
                status, result = containers_page.performance(connect, "app01", "1h", cid, "?")
                self.assertEqual((status, result["series"]["mem_usage"]), (200, [[60, value]]))

    def test_inventory_fallback(self):
        cid = "a" * 64
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with tempfile.TemporaryDirectory() as tmp:
            def connect():
                db = sqlite3.connect(Path(tmp) / "reports")
                # SQLite's JSON_EXTRACT already returns unquoted strings.
                db.create_function("JSON_UNQUOTE", 1, lambda value: value)
                return db

            with connect() as db:
                db.execute("CREATE TABLE podman_perf(host,minute,metric,instance,value)")
                db.execute("CREATE TABLE podman_run(id,read_at)")
                db.execute("CREATE TABLE podman_container(run_id,host,payload)")
                for i, (age, host, instance, memory) in enumerate([
                    (3900, "app01", cid, "1MB / 2GB"),
                    (900, "app01", "b" * 64, "1MB / 2GB"),
                    (900, "app02", cid, "1MB / 2GB"),
                    (600, "app01", cid, "698.5MB / 33.38GB"),
                    (300, "app01", cid, "1MiB / invalid"),
                ]):
                    db.execute("INSERT INTO podman_run VALUES (?,?)",
                               (i, str((now - timedelta(seconds=age)).replace(tzinfo=None))))
                    payload = dict(id=instance, name="web", cpu="0.26%", memory=memory)
                    db.execute("INSERT INTO podman_container VALUES (?,?,?)", (i, host, json.dumps(payload)))
                db.execute("INSERT INTO podman_perf VALUES ('app01',?,'cpu_total','',10)", (int(now.timestamp()),))
            status, result = containers_page.performance(connect, "app01", "1h", cid, "?")
            first, second = int(now.timestamp()) - 600, int(now.timestamp()) - 300
            self.assertEqual((status, result["source"], result["step"]), (200, "inventory", 300))
            self.assertEqual(result["series"]["cpu"], [[first, 0.26], [second, 0.26]])
            self.assertEqual(result["series"]["mem_usage"], [[first, 698500000 / 2**20]])
            self.assertEqual([t for t, _ in result["series"]["mem_limit"]], [first])
            self.assertAlmostEqual(result["series"]["mem_limit"][0][1], 33380000000 / 2**20)
            self.assertEqual(result["last_sample"]["mem_usage"], first)
            with connect() as db:
                db.execute("INSERT INTO podman_perf VALUES ('app01',?,'cpu',?,79)", (second, "id:" + cid[:12]))
            _, result = containers_page.performance(connect, "app01", "1h", cid, "?")
            self.assertEqual(result["source"], "pcp")
            self.assertEqual(result["series"], {"cpu": [[second - second % 60, 79]]})

    def test_backfill_and_cursor(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "localhost"
            archive.mkdir()
            (archive / "sample.index").touch()
            module = Mock(params=dict(archive_dir=tmp, hours=2, cursor=0, names={}))
            module.get_bin_path.return_value = "/usr/bin/pmrep"
            module.run_command.return_value = (0, "Time,hinv.ncpu\n36000,2", "")
            with patch.object(perf.time, "time", return_value=36000):
                perf.collect(module)
                args = module.run_command.call_args.args[0]
                self.assertEqual(args[args.index("-S")+1], "@1970-01-01 07:59:00")
                module.params["cursor"] = 35400
                perf.collect(module)
                args = module.run_command.call_args.args[0]
                self.assertEqual(args[args.index("-S")+1], "@1970-01-01 09:50:00")
                module.params["cursor"] = 35940
                module.run_command.reset_mock()
                self.assertEqual(perf.collect(module)["points"], [])
                module.run_command.assert_not_called()
            module.get_bin_path.return_value = None
            self.assertEqual(perf.collect(module)["note"], "PCP not on this host")

    def test_chart_ranges(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "reports"
            connect = lambda: sqlite3.connect(path)
            db = connect()
            db.execute("CREATE TABLE podman_perf(host,minute,metric,instance,value)")
            db.executemany("INSERT INTO podman_perf VALUES ('app01',?,'cpu','',?)",
                           [(t,t/60) for t in (0,60,120,300,1800,3600)])
            db.execute("INSERT INTO podman_perf VALUES ('app01',3600,'cpu','id:aaaaaaaaaaaa',99)")
            db.commit()
            db.close()
            for span, length in (("1h",5), ("24h",4), ("7d",3)):
                status, result = containers_page.performance(connect, "app01", span, mark="?")
                self.assertEqual((status,len(result["series"]["cpu"])), (200,length))
                if span == "7d":
                    self.assertEqual(result["series"]["cpu"][0], [0,2])
            self.assertEqual(containers_page.performance(connect,"app01","1h","aaaaaaaaaaaa","?")[1]["series"]["cpu"], [[3600,99]])
            self.assertEqual(containers_page.performance(connect,"app01","12h",mark="?")[0],400)


    def test_enable_job_installs_the_reader_tools(self):
        # 1.163.1: pmrep and pminfo come from pcp-system-tools, not pcp - without it the charts stay empty
        root = Path(__file__).resolve().parents[1]
        job = (root / "playbooks" / "linux_pcp_enable.yml").read_text()
        reader = (root / "roles" / "podman_inventory" / "library" / "site_podman_perf.py").read_text()
        self.assertIn('get_bin_path("pmrep")', reader)
        line = next(l for l in job.splitlines() if l.strip().startswith("name:") and "if _pcp_agent else" in l)
        self.assertEqual(line.count("'pcp-system-tools'"), 2, line)

if __name__ == "__main__":
    unittest.main()
