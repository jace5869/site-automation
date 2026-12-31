#!/usr/bin/env python3
"""The VM right-sizing report: the pure parts of roles/vmware_vm/library/site_vmware_rightsize.py (vCenter's samples
summed up) and the suggestions and report (plugins/filter/vmware_rightsize_filters.py). Needs ansible-core importable, not
pyVmomi.
    python tests/test_vm_rightsize.py"""
import datetime
import importlib.util
import os
import sys
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "roles", "vmware_vm", "library"))
sys.path.insert(0, os.path.join(REPO, "plugins", "filter"))
_spec = importlib.util.spec_from_file_location("ansible.module_utils.site_vcenters",
                                               os.path.join(REPO, "roles", "vmware_vm", "module_utils", "site_vcenters.py"))
_mod = importlib.util.module_from_spec(_spec)
sys.modules["ansible.module_utils.site_vcenters"] = _mod
_spec.loader.exec_module(_mod)

_spec = importlib.util.spec_from_file_location("ansible.module_utils.site_time", os.path.join(REPO, "plugins", "module_utils", "site_time.py"))
_mod = importlib.util.module_from_spec(_spec)
sys.modules["ansible.module_utils.site_time"] = _mod
_spec.loader.exec_module(_mod)

_spec = importlib.util.spec_from_file_location("ansible.module_utils.site_vm_perf",
                                               os.path.join(REPO, "roles", "vmware_vm", "module_utils", "site_vm_perf.py"))
perf = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = perf
_spec.loader.exec_module(perf)

import ansible.module_utils as mu
mu.__path__.extend([os.path.join(REPO, "plugins", "module_utils"), os.path.join(REPO, "roles", "vmware_vm", "module_utils")])

import site_vmware_rightsize as rs  # noqa: E402
import vmware_rightsize_filters as f  # noqa: E402


def _days(n, level, busy=None):
    """n days of busiest 2-hour averages: every one at level, or busy days at 100% and the rest at 50% (1.31.0)."""
    return [["2026-10-%02d" % (i + 1), (100.0 if i < busy else 50.0) if busy is not None else min(level, 100.0)] for i in range(int(n))]


def vm(name, cpus=4, mem_gb=16, cpu=20.0, mem=20.0, days=30.0, win=False, ready=0.2, balloon=None, swapped=None, limit=-1,
       year_cpu=None, year_mem=None, disks=None, hot=False, vc="vc01.example.mil", cluster="CL1", busy_cpu=None, busy_mem=None,
       year_cpu_top=None, year_mem_top=None):
    v = {"name": name, "vcenter": vc, "datacenter": "DC1", "cluster": cluster, "esxi_host": "esx01.example.mil",
            "guest_os": "Microsoft Windows Server 2022 (64-bit)" if win else "Red Hat Enterprise Linux 9 (64-bit)", "windows": win,
            "cpus": cpus, "memory_mb": int(mem_gb * 1024), "cpu_limit_mhz": -1, "mem_limit_mb": limit, "cpu_hot_add": hot,
            "mem_hot_add": hot, "disks": disks or [],
            "stats": {"interval": 7200, "samples": int(days * 12), "days": days, "cpu_avg": cpu / 2, "cpu_p95": cpu, "cpu_max": cpu * 1.5,
                      "ready_avg": ready / 2, "ready_p95": ready, "mem_avg": mem / 2, "mem_p95": mem, "mem_max": mem * 1.2,
                      "consumed_mb_avg": mem_gb * 900, "balloon_mb_max": balloon, "balloon_mb_avg": None, "swapped_mb_max": swapped,
                      "year_cpu_day": year_cpu, "year_cpu_date": "2026-03-31" if year_cpu is not None else "",
                      "year_mem_day": year_mem, "year_mem_date": "2026-03-31" if year_mem is not None else "",
                      "cpu_days": _days(days, cpu * 1.5, busy_cpu), "mem_days": _days(days, mem * 1.2, busy_mem)}}
    if year_cpu_top is not None:
        v["stats"]["year_cpu_top"] = year_cpu_top
    if year_mem_top is not None:
        v["stats"]["year_mem_top"] = year_mem_top
    return v


def size(v, **opts):
    return f.rightsize(v, opts)


class Module(unittest.TestCase):
    def test_bad_host_and_cpu_limit_without_host_speed(self):
        hosts = {k: NS(_moId=k) for k in ("ok", "gone")}

        def retrieve(specs):
            if any(s.obj is hosts["gone"] for s in specs[0].objectSet):
                raise RuntimeError("gone")
            return [NS(obj=hosts["ok"], propSet=[NS(name="summary.hardware.cpuMhz", val=2500)])]

        pc = NS(FilterSpec=NS, ObjectSpec=NS, PropertySpec=NS)
        with patch.object(perf, "vmodl", NS(query=NS(PropertyCollector=pc))), patch.object(perf, "vim", NS(HostSystem=object)):
            self.assertEqual(perf._host_mhz(NS(propertyCollector=NS(RetrieveContents=retrieve)), hosts), {"ok": 2500})
        v = dict(vm("app01", cpu=20, mem=50), host_mhz=None, cpu_limit_mhz=2000)
        v["stats"].update(cpu_max=20, cpu_mhz_p95=2000)
        self.assertEqual(size(v)["verdict"], f.LIMITED)
        v["stats"]["cpu_mhz_p95"] = None
        self.assertEqual(size(v)["cpu"]["suggested"], 4)
        v["stats"]["cpu_mhz_p95"] = 1000
        self.assertEqual(size(v)["cpu"]["suggested"], 2)

    def test_wrong_interval_and_failed_second_batch(self):
        stamp = datetime.datetime(2026, 12, 28, tzinfo=datetime.timezone.utc)
        counters = [NS(groupInfo=NS(key=g), nameInfo=NS(key=k), rollupType=r, key=i) for i, (g, k, r) in enumerate(
                    (n.split(".") for n in rs.COUNTERS))]
        vms = [(NS(_moId=i), dict(cpus=4, memory_mb=16384)) for i in range(4)]

        def query(querySpec):
            spec, = querySpec
            step = spec.intervalId
            if (None, 86400, 300, 1800)[spec.entity._moId] == step:
                raise RuntimeError("read failed")
            n = 360 if step == 7200 else 1
            times = [NS(timestamp=stamp, interval=step)] * n
            times.append(NS(timestamp=stamp, interval=1800 if step == 300 else 86400 if step == 7200 else 7200))
            values = [NS(id=m, value=[v] * n + [bad]) for m in spec.metricId
                      for v, bad in [((2000, 10000), (-1, -1), (720000, 8640000), (2000, 10000),
                                      (0, 0), (0, 0), (0, 0))[m.counterId]]]
            return [NS(entity=spec.entity, sampleInfo=times, value=values)]

        pm = NS(QueryPerf=query, perfCounter=counters, historicalInterval=[NS(enabled=True, samplingPeriod=i)
                                                                         for i in (7200, 86400, 300, 1800)])
        with patch.object(rs, "_list", return_value=(vms, {})), patch.object(rs, "vim", NS(PerformanceManager=NS(MetricId=NS, QuerySpec=NS)), create=True):
            result = rs._read(NS(perfManager=pm), dict(days=30, year_days=365, workers=1, batch=1), stamp.timestamp(), "SITEA")
        st = result["vms"][0]["stats"]
        self.assertEqual((st["samples"], st["ready_avg"], st["cpu_max_5m"]), (360, 2.5, 20))
        for label in ("year", "5 min", "30 min"):
            self.assertIn(label, " ".join(result["notes"]))
        self.assertEqual([(size(v)["cpu"]["suggested"], size(v)["mem"]["suggested"]) for v in result["vms"]],
                         [(2, 8), (4, 16), (4, 8), (4, 8)])

    def test_percentile(self):
        self.assertEqual(rs.percentile(list(range(1, 101)), 95), 95)
        self.assertEqual(rs.percentile([5], 95), 5)
        self.assertIsNone(rs.percentile([], 95))

    def test_summarize_vcenter_units(self):
        # cpu.usage and mem.usage in hundredths of a percent; -1 = no sample; cpu.ready in ms per 2-hour sample, all vCPUs
        s = rs.summarize({"cpu": [1000, 2000, -1, 3000], "mem": [500, 700, 600], "ready": [144000, 0],
                          "consumed": [1048576], "balloon": [0, 204800]}, 7200, 2)
        self.assertEqual((s["cpu_avg"], s["cpu_p95"], s["cpu_max"]), (20.0, 30.0, 30.0))
        self.assertEqual((s["mem_p95"], s["mem_max"]), (7.0, 7.0))
        self.assertEqual(s["ready_p95"], 1.0)                   # 144 s of 7200 s = 2%, over 2 vCPUs = 1% each
        self.assertEqual((s["consumed_mb_avg"], s["balloon_mb_max"]), (1024, 200))
        self.assertIsNone(s["swapped_mb_max"])                  # level 2 only: not there
        self.assertEqual((s["samples"], s["days"]), (3, 0.2))

    def test_busiest_day(self):
        t = [datetime.datetime(2026, 3, d, tzinfo=datetime.timezone.utc) for d in (30, 31)]
        self.assertEqual(rs.busiest_day([4000, 7850], t), (78.5, "2026-03-31"))
        self.assertEqual(rs.busiest_day([], []), (None, ""))

    def test_consumed_average_used_to_hide_the_95th_percentile(self):
        st = rs.summarize({"consumed": [1024] * 18 + [-1, 8192, 16384]}, 7200, 8)
        self.assertEqual(st["consumed_mb_p95"], 8)
        self.assertNotEqual(st["consumed_mb_avg"], 8)

    def test_resize_used_to_read_10_percent_instead_of_80(self):
        samples = {"cpu": [1000, 2000], "mhz": [16000, -1]}
        st = rs.summarize(samples, 7200, 8, host_mhz=2500)
        self.assertEqual((st["cpu_p95"], st["cpu_avg"], st["cpu_mhz_p95"]), (80, 50, 16000))
        self.assertEqual(rs.summarize(samples, 7200, 8)["cpu_p95"], 20)
        self.assertEqual(rs.summarize({"cpu": [1000]}, 7200, 8, host_mhz=2500)["cpu_p95"], 10)

    def test_darwin_used_to_be_windows_and_host_mhz_was_missing(self):
        hosts = [NS(_moId=str(i), name="SITEA", parent=None) for i in range(2)]
        rows, calls = [], []
        for i, (guest, full) in enumerate((("darwin64Guest", "Darwin"), ("winNetGuest", ""), ("other", "Microsoft Windows"))):
            props = {"runtime.host": hosts[i % 2], "runtime.powerState": "poweredOn", "config.guestId": guest,
                     "config.guestFullName": full, "config.cpuAllocation.reservation": 4500, "config.memoryAllocation.reservation": 8192}
            rows.append(NS(obj=NS(_moId=str(i), parent=None), propSet=[NS(name=k, val=v) for k, v in props.items()]))

        def retrieve(specs):
            calls.append(specs[0])
            if len(calls) == 1:
                return rows
            return [NS(obj=h, propSet=[NS(name="summary.hardware.cpuMhz", val=2500)]) for h in hosts]

        pc = NS(FilterSpec=NS, ObjectSpec=NS, TraversalSpec=NS, PropertySpec=NS)
        content = NS(viewManager=NS(CreateContainerView=lambda *args: NS(Destroy=lambda: None)), rootFolder=None,
                     propertyCollector=NS(RetrieveContents=retrieve))
        vim = NS(VirtualMachine=object, HostSystem=object, view=NS(ContainerView=object), ClusterComputeResource=NS)
        with patch.object(perf, "vmodl", NS(query=NS(PropertyCollector=pc))), patch.object(perf, "vim", vim):
            entries, _ = rs._list(content, dict(datacenter="", clusters=[], vms=[], exclude=[]))
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(calls[1].objectSet), 2)
        self.assertEqual(calls[1].propSet[0].pathSet, ["summary.hardware.cpuMhz"])
        self.assertEqual([v["windows"] for _, v in entries], [False, True, True])
        self.assertEqual([(v["host_mhz"], v["cpu_reservation_mhz"], v["mem_reservation_mb"]) for _, v in entries],
                         [(2500, 4500, 8192)] * 3)

    def test_old_month_only_query_missed_the_night_and_used_the_utc_day(self):
        stamp = datetime.datetime(2026, 3, 30, 23, tzinfo=datetime.timezone.utc)
        now = stamp.timestamp()
        vms = [(NS(_moId=str(i)), dict(cpus=8, host_mhz=2500)) for i in range(3)]
        calls = []

        def query(querySpec):
            spec = querySpec[0]
            calls.append((spec.intervalId, len(querySpec), (now - spec.startTime.timestamp()) / 86400))
            mhz = {300: 13000, 1800: 20000, 7200: 1800, 86400: 22400}[spec.intervalId]
            return [NS(entity=q.entity, sampleInfo=[NS(timestamp=stamp)],
                       value=[NS(id=m, value=[mhz if m.counterId == 2 else 900]) for m in q.metricId]) for q in querySpec]

        counters = [NS(groupInfo=NS(key="cpu"), nameInfo=NS(key=k), rollupType="average", key=i)
                    for i, k in enumerate(("usage", "usagemhz"), 1)]
        pm = NS(QueryPerf=query, perfCounter=counters, historicalInterval=[NS(enabled=True, samplingPeriod=i)
                                                                        for i in (7200, 86400, 300, 1800)])
        opts = dict(days=30, year_days=365, workers=1, batch=2, time_zone="Europe/Berlin")
        vim = NS(PerformanceManager=NS(MetricId=NS, QuerySpec=NS))
        with patch.object(rs, "_list", return_value=(vms, {})), patch.object(rs, "vim", vim, create=True):
            result = rs._read(NS(perfManager=pm), opts, now, "SITEA")
            self.assertCountEqual(calls, [(iv, n, span) for iv, span in ((300, 1), (1800, 7), (7200, 30), (86400, 365)) for n in (2, 1)])
            st = result["vms"][0]["stats"]
            self.assertEqual((st["cpu_p95"], st["cpu_max_30m"], st["cpu_max_5m"]), (9, 100, 65))
            self.assertEqual(st["cpu_days"], [["2026-03-31", 9]])
            self.assertEqual(st["year_cpu_top"], [["2026-03-31", 112]])
            self.assertEqual(st["year_cpu_date"], "2026-03-31")
            seven = [NS(groupInfo=NS(key=g), nameInfo=NS(key=k), rollupType=r, key=i) for i, (g, k, r) in enumerate(
                (n.split(".") for n in rs.COUNTERS), 1)]
            many = [(NS(_moId=str(i)), dict(cpus=8, host_mhz=2500)) for i in range(25)]
            calls.clear()
            with patch.object(rs, "_list", return_value=(many, {})):
                rs._read(NS(perfManager=NS(QueryPerf=query, perfCounter=seven, historicalInterval=pm.historicalInterval)),
                         dict(opts, batch=10), now, "SITEA")
            self.assertEqual([n for iv, n, _ in calls if iv == 7200], [9, 9, 7])       # 9 x 7 counters: 64 or fewer
            self.assertEqual([n for iv, n, _ in calls if iv == 300], [10, 10, 5])
            pm.perfCounter = counters[:1]
            pm.historicalInterval = pm.historicalInterval[:2]
            opts.pop("time_zone")
            result = rs._read(NS(perfManager=pm), opts, now, "SITEA")
            st = result["vms"][0]["stats"]
            self.assertEqual(st["year_cpu_top"], [["2026-03-30", 9]])
            self.assertEqual(st["cpu_days"], [["2026-03-30", 9]])
            for window in ("5 min, 24 hours", "30 min, 7 days"):
                self.assertEqual(sum(window in line for line in result["info"]), 1)
            self.assertIsNone(st["cpu_max_30m"])
            self.assertNotIn("usagemhz", str(result["notes"]))


class Suggestions(unittest.TestCase):
    def test_taken_never_cuts_and_small_reclamation_keeps_consumed_floor(self):
        for amount in (0, 1, 100, 500):
            for key in ("balloon_mb_max", "swapped_mb_max"):
                with self.subTest(amount=amount, key=key):
                    v = vm("app01", mem_gb=32, mem=30, cpu=50, balloon=0, swapped=0)
                    v["stats"].update(consumed_mb_p95=30720, **{key: amount})
                    s = size(v)
                    self.assertEqual((s["verdict"], s["mem"]["suggested"], s["taken"]), (f.RIGHT, 32, amount >= 100))
                    if s["taken"]:
                        self.assertIn("Memory taken back", s["notes"][0])
                        v["stats"]["consumed_mb_p95"] = 0
                        self.assertEqual(size(v)["mem"]["suggested"], 32)

    def test_cpu_growth_keeps_busiest_average_and_reservation(self):
        v = dict(vm("app01", cpu=85, busy_cpu=5), host_mhz=2500)
        v["stats"].update(cpu_max=85, cpu_max_5m=175)
        self.assertEqual(size(v)["cpu"]["suggested"], 8)
        v["stats"]["cpu_max_5m"] = 85
        self.assertEqual(size(dict(v, cpu_reservation_mhz=16000))["cpu"]["suggested"], 8)
        v["stats"]["cpu_max_5m"] = 250
        s = size(v)
        self.assertEqual(s["cpu"]["suggested"], 8)
        self.assertIn("at least", " ".join(s["why"] + s["notes"]))

    def test_memory_growth_minimum_and_rounded_cap(self):
        v = vm("app01", mem_gb=2, win=True, mem=95, busy_mem=10)
        self.assertEqual(size(v)["mem"]["suggested"], 4)
        self.assertEqual(size(dict(v, windows=False), min_mem_gb=4)["mem"]["suggested"], 4)
        self.assertEqual(size(dict(v, memory_mb=400))["mem"]["suggested"], 0.8)

    def test_too_big_cpu_and_memory(self):
        s = size(vm("web01", cpus=8, mem_gb=32, cpu=10.0, mem=10.0))
        self.assertEqual(s["verdict"], f.TOO_BIG)
        self.assertEqual(s["cpu"], {"now": 8, "suggested": 4, "change": "down"})     # 0.8 used -> 2, but at most half at once
        self.assertEqual(s["mem"], {"now": 32, "suggested": 16, "change": "down"})   # 3.2 GB active x2, at most half at once
        self.assertEqual((s["freed_vcpus"], s["freed_gb"]), (4, 16))
        self.assertIn("at most 50% fewer at once", s["why"][0])

    def test_cpu_sized_to_target_and_even(self):
        s = size(vm("app01", cpus=16, cpu=40.0))             # 6.4 used / 70% = 9.1 -> 10
        self.assertEqual(s["cpu"]["suggested"], 10)
        self.assertEqual(size(vm("app02", cpus=8, cpu=20.0))["cpu"]["suggested"], 4)   # 1.6 / 0.7 = 2.3 -> 3 -> even 4

    def test_floors(self):
        self.assertEqual(size(vm("tiny", cpus=4, cpu=1.0))["cpu"]["suggested"], 2)            # min_vcpus 2
        self.assertEqual(size(vm("tiny", cpus=4, cpu=1.0), min_vcpus=1, cpu_max_cut_pct=100)["cpu"]["suggested"], 1)
        w = size(vm("win", cpus=2, mem_gb=8, cpu=1.0, mem=5.0, win=True))
        self.assertEqual(w["mem"]["change"], "down")
        self.assertEqual(w["mem"]["suggested"], 4)                                            # Windows at least 4 GB
        self.assertEqual(w["cpu"]["change"], "")                                              # Windows at least 2

    def test_too_small(self):
        s = size(vm("busy", cpus=8, cpu=90.0, ready=1.0))
        self.assertEqual(s["verdict"], f.TOO_SMALL)
        self.assertEqual(s["cpu"], {"now": 8, "suggested": 12, "change": "up"})     # 7.2 / 0.7 = 10.3 -> 11 -> 12
        self.assertIn("Adding vCPUs needs the VM shut down", " ".join(s["notes"]))
        m = size(vm("full", mem_gb=24, mem=95.0, hot=True))
        self.assertEqual(m["mem"], {"now": 24, "suggested": 32, "change": "up"})    # x1.25 = 30 -> 32
        self.assertEqual(len(m["notes"]), 1)                                        # hot add on: only the database hint

    def test_mixed_is_too_small(self):
        s = size(vm("java", cpus=4, cpu=10.0, mem=95.0))
        self.assertEqual((s["verdict"], s["cpu"]["change"], s["mem"]["change"]), (f.TOO_SMALL, "down", "up"))

    def test_small_memory_change_not_suggested(self):
        self.assertEqual(size(vm("m", mem_gb=8, mem=40.0))["mem"]["change"], "")        # 3.2 x2 = 6.4 -> 8: no change
        self.assertEqual(size(vm("m", mem_gb=4, mem=10.0))["mem"]["suggested"], 2)     # 4 -> 2: half, 2 GB, the floor
        self.assertEqual(size(vm("m", mem_gb=3, mem=10.0))["mem"]["change"], "")        # 3 -> 2: less than 2 GB
        self.assertEqual(size(vm("m", mem_gb=16, mem=30.0))["mem"]["suggested"], 10)    # 4.8 x2 = 9.6 -> 10: 37% less
        self.assertEqual(size(vm("m", mem_gb=16, mem=40.0))["mem"]["change"], "")       # 12.8 -> 14: only 12% less

    def test_busiest_day_of_the_year_keeps_the_size(self):
        s = size(vm("batch", cpus=8, cpu=18.0, mem=50.0, year_cpu=78.0))
        self.assertEqual(s["verdict"], f.RIGHT)
        self.assertIn("Kept for its busiest day of the year, 78% CPU on 2026-03-31 (a one-off).", s["notes"])

    def test_not_enough_history(self):
        s = size(vm("new", days=3.0, cpu=1.0))
        self.assertEqual(s["verdict"], f.UNKNOWN)
        self.assertEqual(s["cpu"]["change"], "")
        self.assertIn("3 day(s)", s["why"][0])
        self.assertEqual(size(vm("new", days=3.0), min_days=2)["verdict"], f.TOO_BIG)

    def test_memory_taken_back(self):
        self.assertFalse(size(vm("a", balloon=20))["taken"])                         # a few MB: not worth saying
        s = size(vm("b", balloon=2048))
        self.assertTrue(s["taken"])
        self.assertIn("2048 MB ballooned", s["notes"][0])
        s = size(vm("c", mem_gb=32, limit=16384))
        self.assertIn("a memory limit of 16 GB is set", s["notes"][0])

    def test_ready(self):
        s = size(vm("r", cpus=12, cpu=5.0, ready=9.2))
        self.assertEqual(s["verdict"], f.TOO_BIG)
        self.assertIn("fewer vCPUs usually wait less", " ".join(s["notes"]))

    def test_busiest_interval_used_to_warn_and_still_cut_16_to_8(self):
        v = vm("app01", cpus=16, mem_gb=64, cpu=10.0, mem=10.0)
        v["stats"].update(cpu_max=90.0, mem_max=70.0)
        s = size(v)
        self.assertEqual((s["cpu"]["suggested"], s["mem"]["suggested"]), (16, 32))
        self.assertIn("Busiest 2 h, 30 days averaged 90% CPU.", s["notes"])
        self.assertIn("Busiest 2 h, 30 days averaged 44.8 GB active. Check before cutting.", s["notes"])

    def test_limit_used_to_cut_8_to_4(self):
        v = dict(vm("app01", cpus=8, cpu=25, mem=50), host_mhz=2500, cpu_limit_mhz=5000)
        for high, verdict in ((25, f.LIMITED), (22.5, f.LIMITED), (22.4, f.TOO_BIG)):
            v["stats"].update(cpu_p95=min(high, 25), cpu_max=high)
            s = size(v)
            self.assertEqual(s["verdict"], verdict)
            if verdict == f.LIMITED:
                self.assertEqual(s["cpu"]["suggested"], 8)
                self.assertIn("5000 MHz limit", s["why"][0])
            d = f.vm_rightsize_doc({}, f.vm_rightsize([v]))
            self.assertEqual(f.LIMITED in [x["label"] for x in d["summary"]], verdict == f.LIMITED)
            self.assertEqual(f.LIMITED in [x["title"] for x in d["sections"]], verdict == f.LIMITED)
        v["stats"]["cpu_max_5m"] = 23
        self.assertEqual(size(v)["verdict"], f.LIMITED)

    def test_reservations_used_to_cut_below_12501_mhz_and_11000_mb(self):
        v = dict(vm("app01", cpus=8, mem_gb=16), host_mhz=2500, cpu_reservation_mhz=12501, mem_reservation_mb=11000)
        s = size(v)
        self.assertEqual((s["cpu"]["suggested"], s["mem"]["suggested"]), (6, 12))
        for value in ("12501 MHz", "11000 MB"):
            self.assertIn(value, " ".join(s["notes"]))
        self.assertEqual(size(dict(v, host_mhz=None))["cpu"]["suggested"], 8)

    def test_low_active_high_consumed_used_to_say_too_big(self):
        v = vm("app01", cpus=2, mem_gb=16, mem=25)
        v["stats"]["consumed_mb_p95"] = 0.85 * v["memory_mb"]
        s = size(v)
        self.assertEqual((s["verdict"], s["mem"]["suggested"]), (f.RIGHT, 16))
        self.assertIn("Check in the guest", s["why"][0])
        v["stats"]["consumed_mb_p95"] = 12 * 1024
        self.assertEqual(size(v, mem_held_pct=100)["mem"]["suggested"], 12)  # used to be 8
        self.assertEqual(size(v)["mem"]["suggested"], 16)  # at vm_rightsize_mem_held_pct or more: no cut
        v["stats"]["consumed_mb_p95"] = 11 * 1024
        self.assertEqual(size(v)["mem"]["suggested"], 10)
        for key in ("balloon_mb_max", "swapped_mb_max"):
            v["stats"][key] = 1
            self.assertEqual(size(v)["mem"]["suggested"], 10)
            v["stats"][key] = 0

    def test_sql_at_80_percent_used_to_be_cut_below_its_own_setting(self):
        """12/31: SQL Server set to 80% of the VM: 64 GB was suggested down to 48 with high confidence."""
        for active in (15, 25, 35):
            v = vm("app01", cpus=2, mem_gb=64, mem=active)
            v["stats"]["consumed_mb_p95"] = 0.8 * v["memory_mb"]
            self.assertEqual(size(v, mem_held_pct=100)["mem"]["change"], "down")
            s = size(v)
            self.assertEqual((s["verdict"], s["mem"]["suggested"], s["mem"]["change"], s["check_guest"]), (f.RIGHT, 64, "", True))
            self.assertIn("80% consumed", s["why"][0])
            v["stats"]["aria"] = True
            self.assertIsNone(size(v)["held_gb"])

    def test_a_database_keeps_its_memory_and_is_never_grown_from_active_memory(self):
        v = vm("app01", cpus=2, mem_gb=64, mem=97)
        s = size(v)
        self.assertEqual((s["mem"]["change"], s["mem"]["suggested"]), ("up", 80))
        self.assertIn("A database or Java?", " ".join(s["notes"]))
        named = size(v, app_mem_vms=["APP0?"])
        disk = size(dict(v, disks=[{"path": "T:\\", "label": "TempDB", "capacity_gb": 50, "free_gb": 40}]))
        mount = size(dict(v, disks=[{"path": "/var/opt/mssql", "capacity_gb": 50, "free_gb": 40}]))
        for s in (named, disk, mount):
            self.assertEqual((s["mem"]["change"], s["mem"]["suggested"], s["check_guest"]), ("", 64, True))
            self.assertIn("Check in the guest", s["why"][0])
        for text, change in (("db1, app01", ""), ("*sql*", "up"), (None, "up"), ([None], "up"), (123, "up")):          # one text is names, not letters
            self.assertEqual(size(v, app_mem_vms=text)["mem"]["change"], change, text)
        saved = {"app01": {"T:": "TempDB"}}
        now = dict(v, disks=[{"path": "D:\\", "capacity_gb": 50, "free_gb": 40}])
        self.assertEqual(size(now, disk_labels=saved)["mem"]["change"], "up")          # the TempDB disk is gone
        now["disks"][0]["path"] = "T:\\"
        self.assertEqual(size(now, disk_labels=saved)["mem"]["change"], "")
        other = size(dict(v, disks=[{"path": "D:\\", "label": "nosqlite", "capacity_gb": 50, "free_gb": 40}]), app_mem_vms=["db*"])
        self.assertEqual(other["mem"]["change"], "up")

    def test_nightly_half_hour_used_to_cut_8_to_4(self):
        v = vm("app01", cpus=8, cpu=9, mem=50)
        v["stats"].update(cpu_max_30m=100, cpu_max_5m=15)
        self.assertEqual(size(v)["cpu"]["suggested"], 8)
        self.assertIn("30 min, 7 days", size(v)["notes"][0])
        v["stats"].update(cpu_max_30m=75, cpu_max_5m=15)
        self.assertEqual(size(v)["cpu"]["suggested"], 6)
        v["stats"]["cpu_max_30m"] = 75.01  # rounding down first would still cut to 6
        self.assertEqual(size(v)["cpu"]["suggested"], 8)
        v["stats"]["cpu_max_30m"] = 75
        v["stats"]["cpu_max_5m"] = 100
        self.assertEqual(size(v)["cpu"]["suggested"], 8)

    def test_missing_samples_used_to_say_not_enough_history(self):
        self.assertEqual(size(vm("app01", days=6.3))["verdict"], f.TOO_BIG)
        self.assertEqual(size(vm("app01", days=6.2))["verdict"], f.UNKNOWN)

    def test_growth_used_to_exceed_twice_the_current_size(self):
        self.assertEqual(size(vm("app01", cpus=8, cpu=250))["cpu"]["suggested"], 16)
        self.assertEqual(size(vm("app01", mem_gb=0.25, mem=99))["mem"]["suggested"], 0.5)

    def test_disk(self):
        s = size(vm("d", disks=[{"path": "/", "capacity_gb": 40.0, "free_gb": 20.0}, {"path": "/var", "capacity_gb": 100.0, "free_gb": 5.0}]))
        self.assertEqual((s["disk"]["path"], s["disk"]["used_pct"], s["disk"]["full"]), ("/var", 95.0, True))

    def test_mem_size(self):
        self.assertEqual([f.mem_size(x) for x in (0.2, 2.1, 5, 9.6, 17, 30)], [1, 3, 6, 10, 20, 32])


class StoredPeaks(unittest.TestCase):
    def workload(self, bursts=(), days=30, base=1000):
        start = datetime.datetime(2026, 1, 5, tzinfo=datetime.timezone.utc)
        times = [start + datetime.timedelta(minutes=i * 5) for i in range(288 * days)]
        values = [base] * len(times)
        for day, slots in bursts:
            i = day * 288 + 24
            values[i:i + len(slots)] = slots
        v = vm("app01", cpus=8, mem=40)
        st = rs.summarize({"cpu": values}, 300, 8, times)
        st.update(rs.cpu_peaks(values, times, 85, times[-1].timestamp(), None))
        st.update(cpu_max_5m=100, cpu_max_30m=100)
        v["stats"] = st
        return v

    def test_nightly_and_weekly(self):
        for days, length, label in [(range(30), 4, "30 days"), (range(0, 30, 7), 24, "Mondays")]:
            v = self.workload((day, [10000] * length) for day in days)
            st = v["stats"]
            self.assertEqual((st["cpu_p95"], st["recurring"], st["recurring_days"]), (10, 100, len(days)))
            self.assertIn(label, st["pattern"])
            self.assertEqual(size(v)["cpu"]["suggested"], 10)
            self.assertEqual(size(v, grow_days=31)["cpu"]["suggested"], 8)

    def test_recurring_floor_and_unrelated_one_off(self):
        bursts = [(day, [8500] * 4) for day in range(3)]
        self.assertEqual(size(self.workload(bursts))["cpu"]["suggested"], 8)
        v = self.workload([(day, [9000] * 4) for day in range(3)])
        v["stats"]["sustained"] = 180
        self.assertEqual(size(v)["cpu"]["suggested"], 10)
        v["stats"]["recurring"] = 200
        self.assertEqual(size(v)["cpu"]["suggested"], 16)

    def test_below_threshold_runs_hold_cuts_even_when_repeated_only_long_ago(self):
        for days in (range(60), range(3)):
            v = self.workload([(day, [8000] * 6) for day in days], days=60)
            st = v["stats"]
            self.assertEqual((st["cpu_p95"], st["sustained"], st["busy_days"], st["recurring"]), (10, 80, 0, 0))
            self.assertEqual(size(v)["cpu"]["suggested"], 8)

    def test_growth_uses_level_reached_on_separate_days(self):
        for days in ((0, 1, 2), (26, 54)):
            v = self.workload([(d, [8500, 15000 if d == days[0] else 8500, 8500]) for d in days], days=60)
            self.assertEqual(v["stats"]["recurring"], 85)
            self.assertGreater(v["stats"]["peak"], 100)
            self.assertEqual(size(v, grow_days=len(days))["cpu"]["suggested"], 8)

    def test_limit_uses_observed_maximum(self):
        for bursts in ([(d, [2500] * 12) for d in range(30)], [(0, [2500])]):
            v = self.workload(bursts, base=500)
            v.update(host_mhz=2500, cpu_limit_mhz=5000)
            v["stats"].update(cpu_max_5m=None, cpu_max_30m=None)
            self.assertEqual(v["stats"]["cpu_p95"], 5)
            self.assertEqual(size(v)["verdict"], f.LIMITED)

    def test_daily_p95_counts_without_high_runs(self):
        v = self.workload([(d, [9500, 9500, 8000] * 80) for d in range(30)])
        st = v["stats"]
        self.assertEqual((st["cpu_p95"], st["busy_days"], st["recurring"]), (95, 30, 0))
        self.assertIn("CPU: busy on 30 of 30 days", size(v)["why"])

    def test_growth_compares_the_exact_p95(self):
        spikes = [8499, 9500, 8499] * 15
        for bursts in ([], [(day, spikes) for day in range(3)]):
            v = self.workload(bursts, base=8499)
            self.assertEqual(v["stats"]["cpu_p95"], 85)
            s = size(v)
            self.assertNotEqual(s["cpu"]["suggested"], 10)
            self.assertNotIn("CPU: busy", str(s["why"]))
        self.assertEqual(size(self.workload(base=8500))["cpu"]["suggested"], 10)

    def test_newer_lower_run_that_keeps_the_size_is_named(self):
        s = size(self.workload([(0, [10000] * 3), (31, [8000] * 6)], days=41))
        self.assertEqual(s["cpu"]["suggested"], 8)
        notes = " ".join(s["notes"])
        self.assertIn("averaged 100% CPU 40 days ago", notes)
        self.assertIn("Kept for another 15 min that averaged 80% CPU.", notes)

    def test_rows_read_well(self):
        row = f._size_row(f.vm_rightsize([self.workload(base=9200)])[0], False)
        self.assertEqual((row[2], row[6]), ("8\u00a0→\u00a012", "-"))              # one line; no memory readings: no window
        self.assertIn("Busy most of the day on 30 days", row[-1])            # no single hour to name
        nightly = f.vm_rightsize([self.workload((day, [9200] * 24) for day in range(30))])[0]
        self.assertGreater(nightly["stats"]["cpu_p95_exact"], 85)
        self.assertIn("Busy on 30 days 0", f._size_row(nightly, False)[-1])   # two hours a night: the hour stays
        mixed = [(day, [9200] * (216 if day < 3 else 24)) for day in range(30)]   # three long days do not hide the nightly hour
        self.assertIn("Busy on 30 days 0", f._size_row(f.vm_rightsize([self.workload(mixed)])[0], False)[-1])
        other = self.workload([(day, [8500] * 156) for day in (20, 22, 24)])   # long days below the level of the named hour
        start = datetime.datetime(2026, 1, 5, tzinfo=datetime.timezone.utc)
        values, times = [1000] * (288 * 30), [start + datetime.timedelta(minutes=i * 5) for i in range(288 * 30)]
        for day in range(30):
            n, level, at = (156, 8500, 0) if day in (20, 22, 24) else (12, 10000, 240) if day in (21, 23, 25) else (0, 0, 0)
            values[day * 288 + at:day * 288 + at + n] = [level] * n
        peaks = rs.cpu_peaks(values, times, 85, times[-1].timestamp(), None)
        self.assertEqual((peaks["pattern"], peaks["recurring"]), ("on 3 days 20:00-21:00", 100))
        self.assertEqual(other["stats"]["pattern"], "most of the day on 3 days")
        uneven = self.workload((day, [8600 + day % 7 * 150] * 156) for day in range(30))    # real load differs from day to day
        self.assertEqual(uneven["stats"]["pattern"], "most of the day on 30 days")
        self.assertIn("Busy most of the day on 30 days, 7.6 of 8 vCPUs on 4 of them", f._size_row(f.vm_rightsize([uneven])[0], False)[-1])
        self.assertNotIn("of them", row[-1])                                 # every counted day reached the level: nothing to add
        for day in (20, 22, 24):                                             # the named hour is busy on six days, at 100% on three
            values[day * 288 + 240:day * 288 + 252] = [8500] * 12
        peaks = rs.cpu_peaks(values, times, 85, times[-1].timestamp(), None)
        self.assertEqual((peaks["pattern"], peaks["recurring"], peaks["recurring_hits"]), ("on 6 days 20:00-21:00", 100, 3))
        self.assertEqual(f._history(dict(peaks, interval=300, days=30), 8)[-1], "Busy on 6 days 20:00-21:00, 8 of 8 vCPUs on 3 of them")
        stored = {k: v for k, v in peaks.items() if k != "recurring_levels"}     # figures kept without the day levels
        self.assertEqual(f._history(dict(stored, interval=300, days=30), 8)[-1], "Busy on 6 days 20:00-21:00, 8 of 8 vCPUs on 3 of them")
        values = [1000] * (288 * 30)                                         # a quarter of an hour in 13 hours is not a long day
        for day in range(6):
            for hour in range(13):
                values[day * 288 + hour * 12:day * 288 + hour * 12 + 3] = [8500] * 3
        for day in (0, 1, 2, 6, 7, 8):
            values[day * 288 + 240:day * 288 + 252] = [10000] * 12
        peaks = rs.cpu_peaks(values, times, 85, times[-1].timestamp(), None)
        self.assertEqual((peaks["pattern"], peaks["recurring_hits"]), ("on 6 days 20:00-21:00", 6))
        for hours, high, low, text in ((range(20, 21), 9990, 9980, "Busy on 30 days 20:00-21:00, 8 of 8 vCPUs"),
                                       (range(3, 18), 9240, 9200, "Busy most of the day on 30 days, 7.4 of 8 vCPUs")):
            values = [1000] * (288 * 30)                                     # a hair of difference is not "on 3 of them"
            for day in range(30):
                values[day * 288 + hours[0] * 12:day * 288 + (hours[-1] + 1) * 12] = [high if day < 3 else low] * (len(hours) * 12)
            peaks = rs.cpu_peaks(values, times, 85, times[-1].timestamp(), None)
            self.assertEqual(f._history(dict(peaks, interval=300, days=30), 8)[-1], text)
        self.assertIn("0% / 0%", f._size_row(f.vm_rightsize([self.workload(base=0)])[0], False)[3])
        d = f.vm_rightsize_doc(Report.RES, f.vm_rightsize([self.workload(base=9200)]))
        self.assertIn("Together: 4 vCPUs more.", str(d))
        self.assertIn(". Memory: about", f._size_row(f.vm_rightsize([vm("w", cpus=8, mem_gb=32, cpu=10.0, mem=10.0)])[0], False)[-1])

    def test_discount_note_and_email_sentences(self):
        v = self.workload([(0, [10000] * 3)], days=41)
        row = f._size_row(f.vm_rightsize([v])[0], False)
        self.assertIn("40 days ago", row[-1])
        self.assertIn("weight.\n5-minute values", row[-1])
        v = self.workload([(day, [9500] * 3) for day in range(3)])
        self.assertIn("30 days.\nBusy", f._size_row(f.vm_rightsize([v])[0], False)[-1])

    def test_flat_spike_gap_year_and_confidence(self):
        for slots, average in [([], 10), ([10000], 40), ([10000, 10000, None, 10000, 10000], 70)]:
            v = self.workload([(0, slots)])
            self.assertEqual(v["stats"]["sustained"], average)
            self.assertEqual(size(v)["cpu"]["suggested"], 6 if None in slots else 4)
            self.assertEqual(size(v, conf_days=30 if None not in slots else 29)["confidence"], "High")
            if None in slots:
                self.assertIn("history", size(v, conf_days=30)["doubts"][0])
            v["stats"]["year_cpu_day"] = 80
            self.assertEqual(size(v)["cpu"]["suggested"], 8)

    def test_run_level_and_age(self):
        v = self.workload([(2, [8500, 8500, 10000, 9000])])
        self.assertAlmostEqual(v["stats"]["sustained"], 275 / 3)
        self.assertEqual(size(v, grow_days=1)["cpu"]["suggested"], 8)
        start = datetime.datetime(2026, 1, 5, tzinfo=datetime.timezone.utc)
        times = [start + datetime.timedelta(minutes=i * 5) for i in range(3)]
        for age, expected in [(30, 100), (40, 100 * 5 / 12), (60, 25), (90, 0)]:
            peaks = rs.cpu_peaks([10000] * 3, times, 85, start.timestamp() + age * 86400, None)
            self.assertAlmostEqual(peaks["sustained"], expected)
            self.assertFalse(peaks["recurring"])
        old = self.workload([(0, [10000] * 3)], days=41)
        self.assertEqual(size(old)["cpu"]["suggested"], 4)
        times[-1] += datetime.timedelta(days=1)
        self.assertFalse(rs.cpu_peaks([10000] * 3, times, 85, start.timestamp(), None)["sustained"])

    def test_month_end_twice_only_holds(self):
        v = self.workload([(26, [9500] * 3), (54, [9500] * 3)], days=60)
        self.assertEqual(v["stats"]["recurring_days"], 2)
        self.assertIn("last day", v["stats"]["pattern"])
        self.assertEqual(size(v)["cpu"]["suggested"], 8)
        self.assertEqual(size(v, grow_days=2)["cpu"]["suggested"], 10)

    def test_local_days_and_dst(self):
        tz, note = rs.site_time.zone("Europe/Berlin")
        self.assertFalse(note)

        def peaks(starts):
            times = [datetime.datetime.fromisoformat(t + "+00:00") + datetime.timedelta(minutes=i * 5)
                     for t in starts for i in range(3)]
            return rs.cpu_peaks([9000] * len(times), times, 85, times[-1].timestamp(), tz)

        self.assertEqual(peaks(["2026-03-29T00:55"])["sustained"], 90)  # 01:55 -> 03:00
        self.assertEqual(peaks(["2026-10-25T00:55"])["sustained"], 90)  # 02:55 -> 02:00
        self.assertFalse(peaks(["2026-10-24T00:00", "2026-10-25T00:00", "2026-10-25T01:00"])["recurring"])
        self.assertIn("02:00-03:00", peaks(["2026-10-24T00:00", "2026-10-25T01:00", "2026-10-26T01:00"])["pattern"])
        self.assertIn("first day", peaks(["2026-03-31T22:00", "2026-04-30T22:00"])["pattern"])
        start = datetime.datetime(2026, 10, 10, 22, tzinfo=datetime.timezone.utc)   # the 25-hour day: 12 h 15 min is not most of it
        times = [start + datetime.timedelta(minutes=i * 5) for i in range(288 * 20)]
        local = [t.astimezone(tz) for t in times]
        values = [(8500 if t.day == 25 else 10000) if t.day in (22, 23, 24, 25) and (3, 0) <= (t.hour, t.minute) < (15, 15) else 1000
                  for t in local]
        long_days = rs.cpu_peaks(values, times, 85, times[-1].timestamp(), tz)
        self.assertEqual((long_days["pattern"], long_days["recurring_hits"]), ("most of the day on 3 days", 3))

    def test_outputs_share_history(self):
        from test_full_on_purpose import render, tasks
        v = self.workload([(day, [9250] * 4) for day in range(23)], days=23)
        other = vm("app02", cpus=8, cpu=10)
        other["stats"]["db_checked"] = True
        sized = f.vm_rightsize([v, other])
        doc = f.vm_rightsize_doc({}, sized)
        web = f.vm_rightsize_web(doc)
        self.assertEqual([x["title"] for x in web["sections"]], [x["title"] for x in doc["sections"]])
        rows = [s for s in web["sections"] if s.get("details")]
        self.assertEqual(sum(len(s["details"]) for s in rows), 2)
        sheet = f.vm_rightsize_xlsx(sized)[0]
        self.assertEqual(len(sheet["columns"]), len(sheet["rows"][0]))
        evidence = f.vm_rightsize_evidence(f.vm_rightsize_items(sized), sized)
        expr = next(t["ansible.builtin.set_stats"]["data"]["vm_rightsize"] for t in tasks("roles/vmware_vm/tasks/rightsize.yml")
                    if "ansible.builtin.set_stats" in t)
        variables = dict(_vm_rs=sized, _vm_rs_read=dict(vcenters=[], notes=[], info=[]), _vm_rs_doc=doc)
        artifact = render(expr, variables)
        report = next(t["vars"] for t in tasks("roles/vmware_vm/tasks/rightsize.yml")
                      if t.get("ansible.builtin.include_tasks") == "report.yml")
        self.assertEqual(render(report["_vm_report_web_doc"], variables), web)
        lines = render(report["_vm_report_lines"], variables)
        for output in (rows, sheet["rows"], lines, evidence, artifact):
            self.assertIn("5-minute values, 23 days", str(output))
            self.assertIn("Busy on 23 days 02:00-03:00, 7.4 of 8 vCPUs", str(output))
            self.assertIn("vCenter 2-hour averages, 30 days", str(output))
        for output in (doc["subtitle"], sheet["columns"], lines, evidence, artifact):
            self.assertIn("1 of 2 VMs on 5-minute values", str(output))

    def test_rendered_details(self):
        from test_report_fit import render, EmailTiles
        v = self.workload([(day, [9250] * 4) for day in range(23)], days=23)
        doc = f.vm_rightsize_doc({}, f.vm_rightsize([v]))
        web = f.vm_rightsize_web(doc)
        for look in ("ops", "atlas", "brief"):
            page = render(look, web)
            self.assertIn('class="xb"', page)
            self.assertIn("Busy on 23 days", page)
            self.assertIn("5-minute values, 23 days", page)
            self.assertEqual(page.count("<table"), render(look, doc).count("<table"))
        email = EmailTiles()
        self.assertIn("Busy on 23 days", email._render(email._env(), doc))


class Report(unittest.TestCase):
    def test_limited_with_and_without_memory_growth(self):
        from test_full_on_purpose import render, tasks
        limited = dict(vm("app01", mem=50), host_mhz=2500, cpu_limit_mhz=2000)
        grow = dict(vm("app02", mem=95, busy_mem=10), host_mhz=2500, cpu_limit_mhz=2000)
        sized = f.vm_rightsize([limited, grow])
        self.assertEqual([v["size"]["verdict"] for v in sized], [f.TOO_SMALL, f.LIMITED])
        self.assertIn("4 GB more", str(f.vm_rightsize_doc({}, sized)["sections"]))
        self.assertIn("Limited", " ".join(f.vm_rightsize_lines(sized)))
        self.assertEqual(f.vm_rightsize_items(sized)[1]["verdict"], f.LIMITED)
        expr = next(t["ansible.builtin.set_stats"]["data"]["vm_rightsize"] for t in tasks("roles/vmware_vm/tasks/rightsize.yml")
                    if "ansible.builtin.set_stats" in t)
        artifact = render(expr, dict(_vm_rs=sized, _vm_rs_read=dict(vcenters=[]), _vm_rs_doc=dict(summary=[])))
        self.assertEqual([v["verdict"] for v in artifact["changes"]], [f.TOO_SMALL, f.LIMITED])

    VMS = [vm("web01", cpus=8, mem_gb=32, cpu=10.0, mem=10.0), vm("busy", cpus=8, cpu=90.0, mem=50.0), vm("ok01", cpus=2, mem_gb=8, cpu=40.0, mem=40.0),
           vm("new", days=2.0), vm("bal", cpus=2, mem_gb=8, cpu=40.0, mem=40.0, balloon=1024, vc="vc02.example.mil"),
           vm("disk", cpus=2, mem_gb=8, cpu=40.0, mem=40.0, disks=[{"path": "C:\\", "capacity_gb": 100.0, "free_gb": 3.0}])]
    RES = {"vcenters": [{"name": "vc01.example.mil", "ok": True, "error": ""}, {"name": "vc02.example.mil", "ok": True, "error": ""}],
           "not_checked": {"off": 3, "templates": 1}, "notes": [], "days": 30, "interval": 7200}

    def test_doc(self):
        sized = f.vm_rightsize(self.VMS)
        self.assertEqual([v["name"] for v in sized][:2], ["busy", "web01"])           # too small first, then too big
        d = f.vm_rightsize_doc(self.RES, sized)
        self.assertEqual(d["title"], "VM right-sizing: 1 too big, 1 too small of 6 VMs")
        self.assertEqual(d["status"], "warning")
        self.assertIn("3 powered off and 1 templates not checked", d["subtitle"])
        self.assertIn("suggestions only, nothing was changed", d["subtitle"])
        summary = {s["label"]: s["value"] for s in d["summary"]}
        self.assertEqual(summary, {"VMs checked": 6, "Too big": 1, "Too small": 1, "About right": 3, "vCPUs to free": 4,
                                   "Memory to free (GB)": 16, "Not enough history": 1, "Memory taken back": 1, "Disks nearly full": 1})
        titles = [s["title"] for s in d["sections"]]
        self.assertEqual(titles, ["Before you resize", "Too small", "Memory taken back by the host", "Too big", "Guest disks nearly full",
                                  "Not enough history", "About right", "How the suggestions are worked out"])
        d["sections"] = d["sections"][1:]                                              # CPU ready low everywhere: said first (1.31.0)
        big = d["sections"][2]
        self.assertEqual(big["columns"], f.SIZE_COLS)
        self.assertEqual(big["rows"][0][:3], ["web01", "vc01 / CL1", "8\u00a0→\u00a04"])          # two vCenters: the vCenter with the cluster
        self.assertEqual(big["cell_status"][0][2], "ok")
        self.assertEqual(d["sections"][0]["row_status"], ["warning"])
        self.assertEqual(d["sections"][0]["cell_status"][0][2], "warning")
        self.assertNotIn("Memory taken back", " ".join(r[-1] for r in d["sections"][5]["rows"]))   # said in its own table

    def test_cut_and_ok(self):
        sized = f.vm_rightsize([vm("w%02d" % i, cpus=8, mem_gb=32, cpu=10.0, mem=10.0) for i in range(5)])
        d = f.vm_rightsize_doc({"vcenters": [{"name": "vc01.example.mil", "ok": True}], "days": 30}, sized, {"max_rows": 2})
        big = [s for s in d["sections"] if s["title"] == "Too big"][0]
        self.assertEqual(len(big["rows"]), 2)
        self.assertIn("3 more not listed (vm_rightsize_max_rows: 2)", big["text"])
        self.assertEqual(big["rows"][0][1], "CL1")                                    # one vCenter: the cluster alone
        self.assertEqual(d["status"], "ok")
        d = f.vm_rightsize_doc({"vcenters": [], "notes": ["vCenter keeps no past-year statistics"], "days": 30}, sized)
        self.assertEqual((d["sections"][0]["title"], d["status"]), ("What vCenter's statistics could not give", "warning"))

    def test_expected_gaps_stay_green(self):
        sized = f.vm_rightsize([vm("ok01", cpus=2, mem_gb=8, cpu=40.0, mem=40.0)])
        res = {"vcenters": [{"name": "vc01.example.mil", "ok": True}], "days": 30, "notes": [],
               "info": ["swapped memory is kept at statistics level 2 only: not in this vCenter's history"]}
        d = f.vm_rightsize_doc(res, sized)
        self.assertEqual(d["status"], "ok")                                          # a level-2 counter at level 1: expected
        self.assertNotIn("What vCenter's statistics could not give", [x["title"] for x in d["sections"]])
        self.assertIn(res["info"][0], d["sections"][-1]["lines"])                   # said in how it is worked out

    def test_xlsx(self):
        sheets = f.vm_rightsize_xlsx(f.vm_rightsize(self.VMS))
        self.assertEqual([s["name"] for s in sheets], ["Right-sizing", "Guest disks"])
        cols = sheets[0]["columns"]
        row = [r for r in sheets[0]["rows"] if r[4] == "web01"][0]
        self.assertEqual((row[cols.index("Verdict")], row[cols.index("vCPUs")], row[cols.index("Suggested vCPUs")],
                          row[cols.index("Suggested memory (GB)")]), (f.TOO_BIG, 8, 4, 16))
        self.assertEqual(len(row), len(cols))
        self.assertEqual(sheets[1]["rows"], [["vc01.example.mil", "disk", "C:\\", 100.0, 3.0, 97.0]])

    def test_old_peak_label_and_missing_safety_advice(self):
        d = f.vm_rightsize_doc(self.RES, f.vm_rightsize(self.VMS))
        method = " ".join(d["sections"][-1]["lines"]).lower()
        with open(os.path.join(REPO, "docs", "VMWARE.md")) as fh:
            docs = " ".join(fh.read().split("### The VM right-sizing report")[1].lower().split())
        for text in (method, docs):
            for warning in ("memory is the less certain part", "never resize databases or java on this report alone",
                            "bursts under 5 minutes are not seen"):
                self.assertIn(warning, text)
        self.assertNotIn("peak", str(d).lower())
        self.assertIn("2 h, 30 days", str(d))

    def test_old_workbook_and_act_omitted_limits_reservations_and_short_windows(self):
        v = dict(vm("app01", cpus=8, cpu=25), host_mhz=2500, cpu_limit_mhz=5000, cpu_reservation_mhz=1000, mem_reservation_mb=4096)
        v["stats"].update(cpu_max_30m=23, cpu_max_5m=24, consumed_mb_p95=8192, cpu_mhz_p95=5000)
        sized = f.vm_rightsize([v])
        sheet = f.vm_rightsize_xlsx(sized)[0]
        row = dict(zip(sheet["columns"], sheet["rows"][0]))
        self.assertEqual(row["Verdict"], f.LIMITED)
        self.assertEqual(row["Suggested vCPUs"], 8)
        self.assertEqual(row["Suggested memory (GB)"], 8)
        for key, value in (("CPU 95th (MHz)", 5000), ("Host MHz per core", 2500), ("CPU limit (MHz)", 5000), ("CPU reservation (MHz)", 1000),
                           ("Memory reservation (MB)", 4096), ("Consumed memory 95th (MB)", 8192),
                           ("CPU busiest 5 min, 24 hours %", 24), ("CPU busiest 30 min, 7 days %", 23),
                           ("CPU busiest 2 h, 30 days %", 37.5)):
            self.assertEqual(row[key], value)
        ev = f.vm_rightsize_evidence(f.vm_rightsize_items(sized), sized)
        for t in ("95th 25% (5000 MHz)", "2500 MHz/core", "5000 MHz", "1000 MHz", "4096 MB", "p95 8192 MB", "busiest 5 min, 24 hours 24%",
                  "busiest 30 min, 7 days 23%", "busiest 2 h, 30 days 37.5%"):
            self.assertIn(t, ev)

    def test_change_artifact(self):
        v = f.vm_rightsize([vm("web01", cpus=8, mem_gb=32, cpu=10.0, mem=10.0)])[0]
        self.assertEqual(f.vm_rightsize_change(v), {"vcenter": "vc01.example.mil", "name": "web01", "verdict": f.TOO_BIG,
                                                    "confidence": "Medium", "vcpus": [8, 4], "memory_gb": [32, 16]})


class Reliable(unittest.TestCase):
    """1.31.0: growth only from the last days and on several of them, implausible days left out, how often the year's
    busiest day came near, and a confidence for each suggestion."""

    def test_112_percent_cpu_day_used_to_cut_8_to_4(self):
        s = size(vm("app01", cpus=8, cpu=9, year_cpu=112))
        self.assertEqual(s["cpu"], {"now": 8, "suggested": 8, "change": ""})
        self.assertIn("Kept for its busiest day of the year, 112% CPU on 2026-03-31 (a one-off).", s["notes"])
        self.assertEqual((s["confidence"], s["doubts"]), ("High", []))

    def test_the_years_busiest_day_never_adds(self):
        for cpu, day in ((21.0, 88.0), (40.0, 95.0), (61.0, 98.0)):
            s = size(vm("batch", cpus=4, cpu=cpu, mem=30.0, year_cpu=day))
            self.assertEqual(s["cpu"]["change"], "", (cpu, day))                     # holds a cut back, adds nothing
            self.assertNotEqual(s["verdict"], f.TOO_SMALL)
        s = size(vm("m", mem_gb=16, mem=40.0, year_mem=96.0))
        self.assertNotEqual(s["mem"]["change"], "up")

    def test_growth_needs_several_busy_days(self):
        s = size(vm("busy", cpus=8, cpu=90.0, mem=60.0, busy_cpu=2))
        self.assertEqual((s["cpu"]["change"], s["verdict"], s["watch"]), ("", f.RIGHT, ["CPU"]))
        self.assertIn("CPU: busy on 2 day(s): watch, not enough to grow", s["why"])
        self.assertEqual(s["confidence"], "")                                        # no change: no confidence
        self.assertEqual(size(vm("busy", cpus=8, cpu=90.0, busy_cpu=3))["cpu"]["change"], "up")
        self.assertEqual(size(vm("busy", cpus=8, cpu=90.0, busy_cpu=2), grow_days=2)["cpu"]["change"], "up")
        self.assertIn("CPU: busy on 3 of 30 days", size(vm("busy", cpus=8, cpu=90.0, busy_cpu=3))["why"])
        m = size(vm("full", mem_gb=24, mem=95.0, busy_mem=1))
        self.assertEqual((m["mem"]["change"], m["watch"]), ("", ["memory"]))
        self.assertIn("memory: busy on 1 day(s): watch, not enough to grow", m["why"])
        self.assertEqual(size(vm("full", mem_gb=24, mem=95.0, busy_mem=5))["mem"]["change"], "up")
        b = vm("nodays", cpus=8, cpu=90.0)
        del b["stats"]["cpu_days"]                                                   # not read: no growth
        self.assertEqual(size(b)["cpu"]["change"], "")
        self.assertIn("CPU: busy, its busy days not read: watch", size(b)["why"])

    def test_cpu_over_100_used_to_take_the_next_day_and_cut_to_6(self):
        top = [["2026-02-28", 118.0], ["2026-03-31", 40.0], ["2026-03-30", 38.0], ["2026-01-31", 35.0]]
        s = size(vm("app01", cpus=8, cpu=9, year_cpu_top=top))
        self.assertEqual(s["cpu"]["suggested"], 8)
        self.assertEqual(s["doubts"], [])
        s = size(vm("app01", cpus=8, cpu=9, year_cpu_top=top[1:]))
        self.assertIn("sized for its busiest day, 40% on 2026-03-31 (3 days within 10 points)", s["why"])
        one = size(vm("rep", cpus=8, cpu=9.0, year_cpu_top=[["2026-03-31", 40.0], ["2026-01-31", 20.0]]))
        self.assertIn("sized for its busiest day, 40% on 2026-03-31 (a one-off)", one["why"])
        self.assertEqual((one["confidence"], one["doubts"]), ("Medium", ["held by its busiest day"]))
        full = [["2026-%02d-%02d" % (1 + i // 28, 1 + i % 28), 40.0 - i * 0.1] for i in range(31)]
        self.assertIn("(31+ days within 10 points)", "; ".join(size(vm("rep", cpus=8, cpu=9.0, year_cpu_top=full))["why"]))

    def test_over_100_used_to_cast_doubt_on_cpu_too(self):
        s = size(vm("app01", cpus=8, cpu=97, year_cpu=118))
        self.assertEqual((s["cpu"]["change"], s["confidence"], s["doubts"]), ("up", "High", []))
        m = size(vm("app01", cpus=2, mem_gb=16, cpu=40, mem=10, year_mem=130))
        self.assertEqual((m["mem"]["change"], m["doubts"]), ("down", ["a suspect memory day left out"]))
        self.assertIn("a 130% day (2026-03-31) left out: above 100%", m["why"])

    def test_confidence(self):
        self.assertEqual(size(vm("w", cpus=8, mem_gb=16, cpu=10.0, mem=10.0))["confidence"], "High")
        self.assertEqual(size(vm("w", cpus=8, mem_gb=16, cpu=10.0, mem=10.0, days=14.0))["doubts"], ["14 days of history"])
        v = vm("c", cpus=16, cpu=61.0, mem=60.0)
        v["stats"]["cpu_max"] = 75
        close = size(v)                            # 9.8 used -> 14: 9 points under the target
        self.assertEqual((close["cpu"]["suggested"], close["doubts"]), (14, ["CPU close to the target"]))
        self.assertEqual(size(vm("g", cpus=8, cpu=90.0, busy_cpu=5))["doubts"], ["CPU just over the line"])   # 5 of 30 days
        self.assertEqual(size(vm("g", cpus=8, cpu=90.0))["confidence"], "High")                          # busy on every day
        big = size(vm("db01", cpus=4, mem_gb=64, cpu=40.0, mem=5.0))
        self.assertEqual((big["mem"]["change"], big["confidence"]), ("down", "Medium"))
        self.assertIn("Check the application's own memory setting (database, Java) first: active memory understates those.", big["notes"])

    def test_most_certain_first_and_the_report(self):
        vms = [vm("low1", cpus=8, mem_gb=16, cpu=9.0, mem=10.0, year_mem=118.0, year_cpu_top=[["2026-03-31", 40.0]]),
               vm("high1", cpus=4, mem_gb=8, cpu=10.0, mem=10.0), vm("watch1", cpus=8, cpu=90.0, mem=60.0, busy_cpu=1)]
        sized = f.vm_rightsize(vms)
        self.assertEqual([v["name"] for v in sized if v["size"]["verdict"] == f.TOO_BIG], ["high1", "low1"])
        d = f.vm_rightsize_doc({"vcenters": [{"name": "vc01.example.mil", "ok": True}], "days": 30}, sized)
        big = [x for x in d["sections"] if x["title"] == "Too big"][0]
        self.assertEqual(big["columns"][-2:], ["Confidence", "Why"])
        self.assertEqual([r[-2] for r in big["rows"]], ["High", "Low"])
        self.assertEqual([c[-2] for c in big["cell_status"]], ["ok", "low"])          # 1.56.0: confidence Low is the Low level
        watch = [x for x in d["sections"] if x["title"] == "Watch: busy on a few days"][0]
        self.assertEqual([r[0] for r in watch["rows"]], ["watch1"])
        self.assertIn({"label": "Watch", "value": 1, "status": "low", "note": "Low: busy on a few days"}, d["summary"])   # 1.56.0
        self.assertNotIn("summary_per_row", d)                                    # the email puts 4 a row by itself (1.30.0)
        sheet = f.vm_rightsize_xlsx(sized)[0]
        row = [r for r in sheet["rows"] if r[4] == "low1"][0]
        self.assertEqual((row[sheet["columns"].index("Confidence")], row[sheet["columns"].index("Confidence because")]),
                         ("Low", "held by its busiest day; a suspect memory day left out"))
        self.assertEqual([r[sheet["columns"].index("Watch")] for r in sheet["rows"] if r[4] == "watch1"], ["Watch"])
        ev = f.vm_rightsize_evidence(f.vm_rightsize_items(sized), sized)
        self.assertIn("job says Too big, confidence High.", ev)
        self.assertIn("confidence Low (held by its busiest day; a suspect memory day left out)", ev)

    def test_cpu_ready_low_everywhere_said_first(self):
        sized = f.vm_rightsize([vm("w", cpus=8, cpu=10.0, ready=0.4), vm("o", cpus=2, mem_gb=8, cpu=40.0, mem=40.0, ready=0.1)])
        d = f.vm_rightsize_doc({"days": 30}, sized)
        self.assertEqual(d["sections"][0]["title"], "Before you resize")
        self.assertIn("CPU ready is low on every VM (at most 0.4%)", d["sections"][0]["lines"][0])
        self.assertIn("they do not make anything faster", d["sections"][0]["lines"][0])
        sized = f.vm_rightsize([vm("w", cpus=8, cpu=10.0, ready=0.4), vm("r", cpus=2, mem_gb=8, cpu=40.0, mem=40.0, ready=6.0)])
        self.assertNotIn("Before you resize", [x["title"] for x in f.vm_rightsize_doc({"days": 30}, sized)["sections"]])

    def test_report_fit_document(self):
        """Every kind of row and reason at once: the document tests/report_fit_docs.py keeps for test_report_fit (the
        biggest of vm_rightsize_doc) - the Why and Confidence columns must fit."""
        top = [["2026-02-28", 118.0], ["2026-03-31", 40.0], ["2026-03-30", 38.0], ["2026-01-31", 35.0]]
        mtop = [["2026-02-27", 104.0], ["2026-03-31", 45.0], ["2026-04-30", 41.0]]
        vms = [vm("app07-reporting-prod", cpus=8, cpu=9.0, year_cpu=118.0), vm("rep01", cpus=8, cpu=9.0, year_cpu=40.0, year_cpu_top=top[1:]),
               vm("db01-finance", cpus=4, mem_gb=64, cpu=40.0, mem=5.0, days=14.0), vm("w01", cpus=8, mem_gb=16, cpu=10.0, mem=10.0),
               vm("mem01", cpus=2, mem_gb=32, cpu=40.0, mem=8.0, year_mem=104.0, year_mem_top=mtop),
               vm("busy01", cpus=8, cpu=97.0, mem=60.0, year_cpu=118.0), vm("busy02", cpus=8, cpu=90.0, mem=95.0),
               vm("watch01", cpus=8, cpu=90.0, mem=60.0, busy_cpu=2), vm("watch02", mem_gb=24, mem=95.0, busy_mem=1),
               vm("batch01", cpus=4, cpu=40.0, mem=30.0, year_cpu=95.0), vm("c16", cpus=16, cpu=61.0, mem=60.0),
               vm("bal01", cpus=2, mem_gb=8, cpu=40.0, mem=40.0, balloon=1024),
               vm("disk01", cpus=2, mem_gb=8, cpu=40.0, mem=40.0, disks=[{"path": "/var/lib/pgsql", "capacity_gb": 100.0, "free_gb": 3.0}]),
               vm("new01", days=2.0)]
        vms.append(dict(vm("app01", cpus=8, cpu=25, mem=50), host_mhz=2500, cpu_limit_mhz=5000))
        d = f.vm_rightsize_doc({"vcenters": [{"name": "vc01.example.mil", "ok": True}], "days": 30, "interval": 7200}, f.vm_rightsize(vms))
        titles = [x["title"] for x in d["sections"]]
        for t in ("Before you resize", "Too small", "Limited", "Too big", "Watch: busy on a few days", "About right"):
            self.assertIn(t, titles)
        self.assertEqual(sorted(set(r[-2] for x in d["sections"] if x.get("columns") == f.SIZE_COLS for r in x["rows"])),
                         ["", "High", "Low", "Medium"])

    def test_module_days_and_top(self):
        t = [datetime.datetime(2026, 10, 1, h, tzinfo=datetime.timezone.utc) for h in (0, 2, 4)] + \
            [datetime.datetime(2026, 10, 2, 0, tzinfo=datetime.timezone.utc)]
        self.assertEqual(rs.daily_max([1000, 9000, -1, 4000], t), [["2026-10-01", 90.0], ["2026-10-02", 40.0]])
        s = rs.summarize({"cpu": [1000, 9000, -1, 4000], "mem": [500, 500, 500, 500]}, 7200, 2, t)
        self.assertEqual((s["cpu_days"], s["mem_days"]), ([["2026-10-01", 90.0], ["2026-10-02", 40.0]],
                                                         [["2026-10-01", 5.0], ["2026-10-02", 5.0]]))
        days = [datetime.datetime(2026, 3, d, tzinfo=datetime.timezone.utc) for d in (29, 30, 31)]
        self.assertEqual(rs.top_days([4000, 11800, 7850], days, 2), [["2026-03-30", 118.0], ["2026-03-31", 78.5]])


class Act(unittest.TestCase):
    def test_items_evidence_task_section(self):
        sized = f.vm_rightsize(Report.VMS)
        items = f.vm_rightsize_items(sized, {"max_items": 40})
        self.assertEqual([(i["id"], i["name"]) for i in items], [("P1", "busy"), ("P2", "web01")])
        ev = f.vm_rightsize_evidence(items, sized)
        self.assertIn("P2 VM web01", ev)
        self.assertIn("vCPUs 8 -> 4", ev)
        task = f.vm_rightsize_act_task(items, {"extra": "Site rule."})
        self.assertIn("For each item (P1, P2)", task)
        self.assertIn("BEGIN_ACT_ANALYSIS", task)
        self.assertTrue(task.endswith("Site rule."))
        parsed = {"parsed": True, "overall": "Shrink the web tier first.",
                  "by_id": {"P1": {"recommendation": "Agree: 12 vCPUs.", "reasoning": "90%.", "confidence": 85},
                            "P2": {"recommendation": "Adjust: keep 24 GB, it is a cache.", "reasoning": "x", "confidence": 55}}}
        secs = f.vm_rightsize_act_section(items, sized, parsed, {"ran": True})
        self.assertEqual([s["title"] for s in secs], ["ACT's review of each suggestion", "GenAI (ACT): what to change first"])
        self.assertIn("1 of 2 agreed", secs[0]["text"])
        self.assertEqual(secs[0]["rows"][1][3], "vCPUs 8 → 4; memory 32 → 16 GB; Medium")
        self.assertEqual([c[4] for c in secs[0]["cell_status"]], ["ok", "warning"])
        self.assertEqual(secs[1]["lines"], ["Shrink the web tier first."])
        # asked in batches: a line per batch, not one paragraph
        parsed["overall_lines"] = ["P1: Shrink the web tier first.", "P2: Then the cache."]
        self.assertEqual(f.vm_rightsize_act_section(items, sized, parsed, {"ran": True})[1]["lines"], parsed["overall_lines"])
        self.assertEqual(f.vm_rightsize_act_section(items, sized, {}, {"ran": False, "reason": "no key"})[0]["lines"],
                         ["ACT did not run: no key"])

    def test_names_masked(self):
        names = f.vm_rightsize_names([vm("web01")])
        for n in ("web01", "vc01.example.mil", "vc01", "esx01.example.mil", "esx01", "CL1", "DC1"):
            self.assertIn(n, names)


if __name__ == "__main__":
    unittest.main(verbosity=1)
