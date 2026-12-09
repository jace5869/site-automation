#!/usr/bin/env python3
"""Collector units, restart boundaries and the real chart query at each resolution."""
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch
from pathlib import Path

from test_containers import containers_page
import site_podman_perf as perf


class Performance(unittest.TestCase):
    def test_archive(self):
        csv = """Time,hinv.ncpu,kernel.all.cpu.user,mem.physmem,mem.util.available,kernel.all.load[1 minute],network.interface.in.bytes[eno1],network.interface.in.bytes[lo],filesys.used[/],filesys.capacity[/],podman.container.stats.cpu[web]
60,2,100,4194304,1048576,2,1000,3,20,100,0
70,2,1100,4194304,1048576,NaN,201000,7,30,100,1000000000
80,2,0,4194304,1048576,4,301000,12,10,100,0
120,2,0,NaN,NaN,NaN,NaN,0,21,100,0
"""
        points, fs = perf.parse(csv, {"eno1"}, 60, 120, 1e-9)
        rows = {(m, i): v for t, m, i, v in points if t == 60}
        self.assertEqual(fs, {"time": 80, "filesystems": {"/": {"used_kib": 10, "capacity_kib": 100}}})
        self.assertEqual(rows["user", ""], 5)
        self.assertEqual(rows["used", ""], 3)
        self.assertEqual(rows["load", ""], 3)
        self.assertEqual(rows["in.bytes", ""], .015)
        self.assertEqual(rows["cpu", "web"], 10)
        self.assertNotIn(("cpu_total", ""), rows)
        self.assertFalse(any(t >= 120 for t, *_ in points))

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
            db.execute("INSERT INTO podman_perf VALUES ('app01',3600,'cpu','web',99)")
            db.commit()
            db.close()
            for span, length in (("1h",5), ("24h",4), ("7d",3)):
                status, result = containers_page.performance(connect, "app01", span, mark="?")
                self.assertEqual((status,len(result["series"]["cpu"])), (200,length))
                if span == "7d":
                    self.assertEqual(result["series"]["cpu"][0], [0,2])
            self.assertEqual(containers_page.performance(connect,"app01","1h","web","?")[1]["series"]["cpu"], [[3600,99]])
            self.assertEqual(containers_page.performance(connect,"app01","12h",mark="?")[0],400)


if __name__ == "__main__":
    unittest.main()
