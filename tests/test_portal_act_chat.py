#!/usr/bin/env python3
"""Tests for 1.188.0: Ask ACT on every portal page (Layout A fly-out, live VMware
query engine, row marking, access requests inbox, VM surveys).

Placeholders only (SITEA, SITEB, corp.example.mil, 192.0.2.x).
Zero real network, vCenter, or model calls.
"""
import datetime
import json
import os
import re
import sqlite3
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import yaml

REPO = Path(__file__).resolve().parents[1]
FILES = REPO / "roles" / "site_portal_stack" / "files"
for _p in (str(FILES), str(REPO / "plugins" / "filter"), str(REPO / "plugins" / "module_utils"), str(REPO / "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import access_requests  # noqa: E402
import ask_act  # noqa: E402
import ask_vmware  # noqa: E402
import my_access  # noqa: E402
import ops_model  # noqa: E402
import portal_access  # noqa: E402
import portal_admin  # noqa: E402
import site_portal as sp  # noqa: E402
import vmware_ask_filters as vaf  # noqa: E402
from page_access_fixture import grant_pages  # noqa: E402
from render_field_148 import CdpClient, find_browser  # noqa: E402

ADMIN_CN = "ADMIN.TEST.A.1000000001"
VIEWER_CN = "VIEWER.TEST.B.1000000002"
DENIED_CN = "LIMITED.TEST.C.1000000003"
RUNNER_CN = "RUNNER.TEST.D.1000000004"

NOW = 1798270800.0  # 2026-12-26T07:40:00Z = 08:40 CET (Europe/Berlin)
GB = 1024 ** 3
TB = 1024 ** 4


def _make_view(stale_siteb=False, missing_cpu_cores=False, missing_mem_used=False):
    h_a1 = {
        "name": "sitea-esx01.corp.example.mil",
        "cluster": "SITEA-PROD",
        "datacenter": "SITEA",
        "state": "connected",
        "power": "poweredOn",
        "maint": False,
        "overall": "green",
        "das_state": "connectedToMaster",
        "version": "VMware ESXi 8.0.3 build-24022510",
        "cert_not_after": "2027-01-15T08:00:00Z",
        "cpu_capacity": 64 * 2600,
        "cpu_cores": None if missing_cpu_cores else 64,
        "cpu_mhz": None if missing_cpu_cores else 2600,
        "cpu_used_mhz": int(64 * 2600 * 0.35),
        "cpu_pct": 35.0,
        "mem_capacity": 512 * GB,
        "mem_used_mb": None if missing_mem_used else int(512 * 1024 * 0.40),
        "mem_pct": None if missing_mem_used else 40.0,
        "boot_time": "2026-11-01T08:00:00Z",
        "triggered": [["Host memory usage", "yellow"]],
        "ref": "host-1",
    }
    h_a2 = dict(h_a1, name="sitea-esx02.corp.example.mil", ref="host-2", cpu_pct=45.0, mem_pct=None if missing_mem_used else 45.0,
                mem_used_mb=None if missing_mem_used else int(512 * 1024 * 0.45), triggered=[])
    h_a3 = dict(h_a1, name="sitea-esx03.corp.example.mil", ref="host-3", maint=True, cpu_pct=5.0, mem_pct=10.0,
                mem_used_mb=int(512 * 1024 * 0.10), triggered=[])
    h_b1 = dict(h_a1, name="siteb-esx01.corp.example.mil", cluster="SITEB-VDI", datacenter="SITEB", ref="host-10",
                cpu_pct=88.0, mem_pct=91.0, mem_used_mb=int(512 * 1024 * 0.91), cpu_used_mhz=int(64 * 2600 * 0.88),
                cert_not_after="2027-06-01T08:00:00Z", triggered=[["Host CPU usage", "red"]])
    h_b2 = dict(h_b1, name="siteb-esx02.corp.example.mil", ref="host-11", triggered=[])
    h_c_single = dict(h_a1, name="sitec-esx01.corp.example.mil", cluster="SITEC-EDGE", datacenter="SITEC", ref="host-20",
                      cpu_pct=20.0, mem_pct=20.0, mem_used_mb=int(512 * 1024 * 0.20), triggered=[])

    vc_a = {
        "kind": "vcenter",
        "name": "sitea-vc01.corp.example.mil",
        "state": "ok",
        "why": "",
        "at": NOW - 30,
        "snap": {
            "hosts": [h_a1, h_a2, h_a3],
            "clusters": [
                {"ref": "domain-c1", "name": "SITEA-PROD", "datacenter": "SITEA", "hosts": [h_a1["name"], h_a2["name"], h_a3["name"]], "ha": True, "drs": True},
                {"ref": "domain-c3", "name": "SITEC-EDGE", "datacenter": "SITEC", "hosts": [h_c_single["name"]], "ha": False, "drs": False},
            ],
            "datastores": [
                {"ref": "ds-1", "name": "DS-SITEA-SQL01", "datacenter": "SITEA", "type": "VMFS", "capacity": 10 * TB, "free": int(0.4 * TB),
                 "accessible": True, "hosts": [h_a1["name"], h_a2["name"]], "vms": 2, "vm_ids": ["vm-1", "vm-2"]},
                {"ref": "ds-2", "name": "DS-SITEA-APP01", "datacenter": "SITEA", "type": "NFS", "capacity": 10 * TB, "free": 6 * TB,
                 "accessible": True, "hosts": [h_a1["name"]], "vms": 1, "vm_ids": ["vm-3"]},
                {"ref": "ds-xss", "name": "<script>alert(1)</script>", "datacenter": "SITEA", "type": "VMFS", "capacity": 10 * TB, "free": int(0.5 * TB),
                 "accessible": True, "hosts": [h_a1["name"]], "vms": 0, "vm_ids": []},
            ],
            "vms": [
                {"id": "vm-1", "name": "SECRET-SQL-01", "host": h_a1["name"], "power": "poweredOn", "template": False, "vcls": False,
                 "vcpu": 8, "mem_mb": 32768, "ip": "192.0.2.51", "guest": "sql01.corp.example.mil", "guest_os": "Windows Server 2022",
                 "tools": "guestToolsRunning", "heartbeat": "green", "boot_time": "2026-12-01T00:00:00Z"},
                {"id": "vm-2", "name": "SECRET-APP-OFF", "host": h_a2["name"], "power": "poweredOff", "template": False, "vcls": False,
                 "vcpu": 4, "mem_mb": 16384, "ip": "", "guest": "", "guest_os": "Red Hat Enterprise Linux 9",
                 "tools": "guestToolsNotRunning", "heartbeat": "gray"},
                {"id": "vm-3", "name": "=cmd|' /C calc'!A0", "host": h_a1["name"], "power": "poweredOn", "template": False, "vcls": False,
                 "vcpu": 2, "mem_mb": 4096, "ip": "192.0.2.52", "guest": "formula.corp.example.mil", "guest_os": "Linux",
                 "tools": "guestToolsRunning", "heartbeat": "green"},
            ],
        },
    }
    vc_a["snap"]["hosts"].append(h_c_single)

    vc_b = {
        "kind": "vcenter",
        "name": "siteb-vc01.corp.example.mil",
        "state": "error" if stale_siteb else "ok",
        "why": "timeout" if stale_siteb else "",
        "at": NOW - (2700 if stale_siteb else 25),
        "snap": {
            "hosts": [h_b1, h_b2],
            "clusters": [{"ref": "domain-c2", "name": "SITEB-VDI", "datacenter": "SITEB", "hosts": [h_b1["name"], h_b2["name"]], "ha": True, "drs": True}],
            "datastores": [
                {"ref": "ds-10", "name": "DS-SITEB-VDI01", "datacenter": "SITEB", "type": "VMFS", "capacity": 10 * TB, "free": int(0.8 * TB),
                 "accessible": True, "hosts": [h_b1["name"], h_b2["name"]], "vms": 1, "vm_ids": ["vm-10"]},
            ],
            "vms": [
                {"id": "vm-10", "name": "SITEB-VDI-01", "host": h_b1["name"], "power": "poweredOn", "template": False, "vcls": False,
                 "vcpu": 4, "mem_mb": 8192, "ip": "192.0.2.91", "guest": "vdi01.corp.example.mil", "guest_os": "Windows 11",
                 "tools": "guestToolsRunning", "heartbeat": "green"},
            ],
        },
    }
    return {"sources": {"vc:sitea": vc_a, "vc:siteb": vc_b}}


class FakeCollector:
    def __init__(self, view):
        self._view = view

    def view(self):
        return self._view


class FakeWall:
    def __init__(self, view):
        self.lock = threading.Lock()
        self.collector = FakeCollector(view)
        self.cached = {}
        self.fleet = None

    def viewed(self):
        pass


class TestAskVmwareEngine(unittest.TestCase):
    def setUp(self):
        self.tz = datetime.timezone(datetime.timedelta(hours=1), "CET")

    def test_whitelist_refusals(self):
        bad_queries = [
            {"object": "container", "where": []},
            {"object": "vm", "where": [{"field": "no_such_field", "op": "eq", "value": "x"}]},
            {"object": "vm", "where": [{"field": "name", "op": "drop_table", "value": "x"}]},
            {"object": "vm", "action": "delete", "where": []},
            {"room": {"count": 0, "vcpus": 4, "memory_gb": 16}},
            {"room": {"count": 9999, "vcpus": 4, "memory_gb": 16}},
            {"room": {"count": 1, "vcpus": 4, "memory_gb": 16, "delete": True}},
            "not json",
        ]
        for q in bad_queries:
            res = ask_vmware.validate_query(q)
            self.assertTrue(res["problems"], "expected refusal for %r" % (q,))

    def test_change_guard_names_workflow_for_snapshot_cleanup(self):
        for q in (
            "Delete the old snapshots",
            "clean up snapshots older than 7 days",
            "remove snapshot before patching",
        ):
            msg, tpls = ask_vmware.guard_question(q)
            self.assertTrue(msg, q)
            self.assertIn("VM snapshot cleanup (with approval)", tpls)
            self.assertNotIn("VM - snapshot cleanup", tpls)
            self.assertIn("VM snapshot cleanup (with approval)", msg)
        msg, tpls = ask_vmware.guard_question("Put sitea-esx01 in maintenance mode")
        self.assertIn("VMware - host maintenance mode", tpls)
        self.assertEqual(ask_vmware.guard_question("Hosts in maintenance mode")[0], "")

    def test_prompt_has_no_vcenter_data(self):
        task, prompt = ask_vmware.build_model_prompt(
            "Only the ones in SITEA",
            last_reading={"object": "datastore", "where": [{"field": "free_pct", "op": "lt", "value": 10}]},
        )
        combined = task + "\n" + prompt
        for secret in ("SECRET-SQL-01", "SECRET-APP-OFF", "sitea-esx01", "siteb-esx01", "DS-SITEA-SQL01", "192.0.2.51", "192.0.2.91"):
            self.assertNotIn(secret, combined)
        self.assertIn("Previous reading:", prompt)
        self.assertIn("Only the ones in SITEA", prompt)

    def test_chip_removal_no_model_needed(self):
        q = {
            "object": "datastore",
            "where": [
                {"field": "free_pct", "op": "lt", "value": 10},
                {"field": "site", "op": "eq", "value": "SITEA"},
            ],
            "sort": [{"field": "free_pct", "desc": False}],
        }
        chips = ask_vmware.chips_for_query(q)
        site_chip = next(c for c in chips if "SITEA" in c["label"])
        self.assertTrue(site_chip["removable"])
        updated = ask_vmware.remove_chip(q, site_chip["id"])
        self.assertEqual(len(updated["where"]), 1)
        self.assertEqual(updated["where"][0]["field"], "free_pct")

    def test_room_rule_n_minus_1_and_missing_figures(self):
        # Healthy N-1: SITEA-PROD has 2 active hosts (64 cores, 512 GB each; 3rd is in maint).
        # With 1 down: 64 cores, 512 GB left. Used = 64*0.35 + 64*0.45 = 51.2 cores, 204.8+230.4 = 435.2 GB.
        # Adding 1 VM (4 CPU, 16 GB): 55.2/64 = 86.2% CPU (over 85%), 451.2/512 = 88.1% mem (under 90%).
        info = ask_vmware.records_from_view(_make_view(), now=NOW, tz=self.tz, tz_name="Europe/Berlin")
        res = ask_vmware.run_query(info["records"], {"room": {"count": 1, "vcpus": 4, "memory_gb": 16}, "where": []},
                                   room_mem_pct=90, room_cpu_pct=85)
        by_name = {r[0]: r for r in res["rows"]}
        self.assertIn("Does not fit", by_name["SITEC-EDGE"][2])  # 1 host -> cannot survive 1 down
        self.assertIn("Does not fit", by_name["SITEA-PROD"][2])  # CPU 86.3% > 85%
        # Raise CPU limit to 95% -> now SITEA-PROD fits!
        res2 = ask_vmware.run_query(info["records"], {"room": {"count": 1, "vcpus": 4, "memory_gb": 16}, "where": []},
                                    room_mem_pct=90, room_cpu_pct=95)
        by_name2 = {r[0]: r for r in res2["rows"]}
        self.assertEqual(by_name2["SITEA-PROD"][2], "Fits")

        # Missing CPU cores -> must NOT guess
        miss_cpu = ask_vmware.records_from_view(_make_view(missing_cpu_cores=True), now=NOW, tz=self.tz, tz_name="Europe/Berlin")
        res_m = ask_vmware.run_query(miss_cpu["records"], {"room": {"count": 1, "vcpus": 4, "memory_gb": 16}, "where": []})
        self.assertIn("Missing figures", {r[0]: r for r in res_m["rows"]}["SITEA-PROD"][2])
        self.assertIn("CPU cores", {r[0]: r for r in res_m["rows"]}["SITEA-PROD"][2])

        # Missing memory usage -> must NOT guess
        miss_mem = ask_vmware.records_from_view(_make_view(missing_mem_used=True), now=NOW, tz=self.tz, tz_name="Europe/Berlin")
        res_mm = ask_vmware.run_query(miss_mem["records"], {"room": {"count": 1, "vcpus": 4, "memory_gb": 16}, "where": []})
        self.assertIn("Missing figures", {r[0]: r for r in res_mm["rows"]}["SITEA-PROD"][2])
        self.assertIn("memory usage", {r[0]: r for r in res_mm["rows"]}["SITEA-PROD"][2])

    def test_stale_vcenter_sa_ask_13_and_berlin_time(self):
        info = ask_vmware.records_from_view(_make_view(stale_siteb=True), now=NOW, tz=self.tz, tz_name="Europe/Berlin")
        self.assertEqual(len(info["stale_vcenters"]), 1)
        self.assertTrue(any("SA-ASK-13" in w and "siteb-vc01" in w and "Europe/Berlin" in w for w in info["warnings"]))
        # NOW = 07:40Z -> 08:40 CET; NOW-2700 = 06:55Z -> 07:55 CET
        self.assertIn("07:55", info["warnings"][0])
        self.assertEqual(info["read_hhmm"], "08:39")
        res = ask_vmware.run_query(info["records"], {"object": "datastore", "where": [{"field": "free_pct", "op": "lt", "value": 10}]})
        meta_by_name = {r[0]: m for r, m in zip(res["rows"], res["row_meta"])}
        self.assertTrue(meta_by_name["DS-SITEB-VDI01"]["stale"])
        self.assertFalse(meta_by_name["DS-SITEA-SQL01"]["stale"])

    def test_live_coverage_never_guesses_power_off_age(self):
        ok, missing, msg, alt = ask_vmware.check_live_coverage(
            {"object": "vm", "where": [{"field": "power_off_days", "op": "gt", "value": 30}]}
        )
        self.assertFalse(ok)
        self.assertIn("power_off_days", missing)
        self.assertEqual(alt, "vms-off")
        self.assertIn("does not include", msg)

    def test_csv_formula_guard(self):
        for bad in ("=cmd|' /C calc'!A0", "+1+1", "-2+3", "@SUM(A1)", "\t=1", "  =2", "\r=3"):
            self.assertTrue(ask_vmware.guard_csv_cell(bad).startswith("'"), bad)
        self.assertEqual(ask_vmware.guard_csv_cell("SITEA-SQL01"), "SITEA-SQL01")
        out = ask_vmware.csv_bytes(["Name", "Note"], [["=EVIL()", "ok"], ["DS-1", "+SUM(1,2)"]]).decode("utf-8")
        self.assertIn("'=EVIL()", out)
        self.assertIn("'+SUM(1,2)", out)

    def test_safe_row_keys(self):
        k = ask_vmware.ask_row_key("datastore", "vc01", "<script>\"'&</script>", "SITEA")
        self.assertRegex(k, r"^[a-z0-9-]+$")
        self.assertNotIn("<", k)
        self.assertNotIn('"', k)
        self.assertNotIn("'", k)


    # ---- 1.188.0 review: an unread figure is never answered as "no", zero or free room ----
    def _info(self, view):
        return ask_vmware.records_from_view(view, now=NOW, tz=self.tz, tz_name="Europe/Berlin")

    def test_alarm_details_the_read_lacks_are_refused(self):
        for field, value in (("acknowledged", False), ("acknowledged_by", "x"), ("age_hours", 3)):
            chk = ask_vmware.validate_query({"object": "alarm", "where": [{"field": field, "op": "eq", "value": value}]})
            self.assertEqual(chk["problems"], [])
            ok, missing, _, _ = ask_vmware.check_live_coverage(chk["query"])
            self.assertFalse(ok)
            self.assertEqual(missing, [field])
        res = ask_vmware.run_query(self._info(_make_view())["records"], {"object": "alarm", "where": []})
        self.assertNotIn("acknowledged", [c["key"] for c in res["columns"]])
        self.assertTrue(res["rows"])

    def test_cluster_use_is_weighted_by_host_size(self):
        view = _make_view()
        big, small = view["sources"]["vc:siteb"]["snap"]["hosts"]
        big.update(mem_capacity=512 * GB, mem_pct=20.0, mem_used_mb=None, cpu_capacity=100000, cpu_pct=10.0)
        small.update(mem_capacity=64 * GB, mem_pct=100.0, mem_used_mb=None, cpu_capacity=10000, cpu_pct=100.0)
        cl = [c for c in self._info(view)["records"]["cluster"] if c["name"] == "SITEB-VDI"][0]
        self.assertEqual((cl["mem_used_pct"], cl["cpu_used_pct"]), (28.9, 18.2))
        small["mem_pct"] = None
        cl = [c for c in self._info(view)["records"]["cluster"] if c["name"] == "SITEB-VDI"][0]
        self.assertIsNone(cl["mem_used_pct"])

    def test_room_needs_the_maintenance_and_power_state(self):
        ask = {"room": {"count": 1, "vcpus": 1, "memory_gb": 1}, "where": []}
        for change, word in (({"maint": None}, "maintenance state"), ({"power": ""}, "power state"), ({"power": "unknown"}, "power state")):
            view = _make_view()
            for h in view["sources"]["vc:sitea"]["snap"]["hosts"]:
                h.update(cpu_pct=1.0, mem_pct=1.0, mem_used_mb=1000)
            fits = ask_vmware.run_query(self._info(view)["records"], ask)
            self.assertEqual({r[0]: r[2] for r in fits["rows"]}["SITEA-PROD"], "Fits")
            view["sources"]["vc:sitea"]["snap"]["hosts"][0].update(change)
            res = ask_vmware.run_query(self._info(view)["records"], ask)
            got = {r[0]: r[2] for r in res["rows"]}["SITEA-PROD"]
            self.assertIn("Missing figures", got)
            self.assertIn(word, got)

    def test_unread_state_is_named_not_answered(self):
        view = _make_view()
        snap = view["sources"]["vc:sitea"]["snap"]
        snap["hosts"][0]["maint"] = None
        snap["clusters"][0]["ha"] = None
        snap["datastores"][0]["accessible"] = None
        snap["datastores"][1]["free"] = None
        recs = self._info(view)["records"]
        for obj, field, value, name in (
                ("host", "maintenance", False, "sitea-esx01.corp.example.mil"), ("host", "maintenance", True, "sitea-esx01.corp.example.mil"),
                ("cluster", "ha", False, "SITEA-PROD"), ("datastore", "accessible", False, "DS-SITEA-SQL01"),
                ("datastore", "accessible", True, "DS-SITEA-SQL01"), ("datastore", "free_pct", 10, "DS-SITEA-APP01")):
            q = ask_vmware.validate_query({"object": obj, "where": [{"field": field, "op": "lt" if field == "free_pct" else "eq", "value": value}]})
            self.assertEqual(q["problems"], [])
            res = ask_vmware.run_query(recs, q["query"])
            self.assertNotIn(name, [r[0] for r in res["rows"]], (field, value))
            self.assertEqual(len(res["rows"]), len(res["row_meta"]))
            self.assertRegex(res["sentence"], r"1 [\w ]+ could not be checked \(")
        recs["host"][0]["cpu_used_pct"] = None
        for where in ([("eq", 85)], [("gt", 80), ("lt", 90)]):           # neither a very low nor a very high value would match
            q = {"object": "host", "where": [{"field": "cpu_used_pct", "op": op, "value": v} for op, v in where]}
            self.assertIn("1 ESXi host could not be checked (", ask_vmware.run_query(recs, q)["sentence"], where)
        # another condition already decides it: nothing to say
        res = ask_vmware.run_query(recs, ask_vmware.validate_query({"object": "host", "where": [
            {"field": "maintenance", "op": "eq", "value": False}, {"field": "site", "op": "eq", "value": "SITEB"}]})["query"])
        self.assertNotIn("could not be checked", res["sentence"])
        # a VM question about its host's state says it too
        res = ask_vmware.run_query(recs, ask_vmware.validate_query({"object": "vm", "where": [], "join": [
            {"object": "host", "where": [{"field": "maintenance", "op": "eq", "value": True}]}]})["query"])
        self.assertIn("could not be checked", res["sentence"])

    def _ask(self, recs, obj, where=(), join=()):
        q = ask_vmware.validate_query({"object": obj, "where": list(where), "join": list(join)})
        self.assertEqual(q["problems"], [])
        res = ask_vmware.run_query(recs, q["query"])
        self.assertEqual(len(res["rows"]), len(res["row_meta"]))
        return [r[0] for r in res["rows"]], res["sentence"]

    def test_a_row_that_hangs_on_an_unread_related_record_is_left_out(self):
        maint = {"field": "maintenance", "op": "eq", "value": True}
        no_maint = [{"object": "host", "has": False, "where": [maint]}]
        recs = self._info(_make_view())["records"]
        for h in recs["host"]:
            h["maintenance"] = False
        clusters, _ = self._ask(recs, "cluster", join=no_maint)
        self.assertIn("SITEC-EDGE", clusters)
        edge = [h for h in recs["host"] if h["cluster"] == "SITEC-EDGE"]
        prod = [h for h in recs["host"] if h["cluster"] == "SITEA-PROD"]
        edge[0]["maintenance"] = None                                   # its only host: with or without maintenance, nobody knows
        for has in (False, True):
            names, said = self._ask(recs, "cluster", join=[{"object": "host", "has": has, "where": [maint]}])
            self.assertNotIn("SITEC-EDGE", names)
            self.assertIn("1 ESXi host could not be checked (", said)
            self.assertIn("1 cluster left out because of that.", said)
        prod[0]["maintenance"], prod[1]["maintenance"] = True, None     # one host decides it, whatever the unread one is
        names, said = self._ask(recs, "cluster", join=[{"object": "host", "has": True, "where": [maint]}])
        self.assertEqual(names, ["SITEA-PROD"])
        self.assertIn("1 cluster left out", said)                       # SITEC-EDGE alone
        names, said = self._ask(recs, "cluster", join=no_maint)
        self.assertNotIn("SITEA-PROD", names)
        self.assertIn("1 cluster left out", said)
        # the unread host is not counted among a kept cluster's matches
        q = ask_vmware.validate_query({"object": "cluster", "columns": ["name", "host.count"], "join": [{"object": "host", "has": True, "where": [maint]}]})
        self.assertEqual(q["problems"], [])
        self.assertEqual([[str(c) for c in r] for r in ask_vmware.run_query(recs, q["query"])["rows"]], [["SITEA-PROD", "1"]])
        # two questions about the hosts of one cluster: the second still counts for the host the first cannot be answered for
        edge[0]["cpu_used_pct"] = 95
        names, said = self._ask(recs, "cluster", join=no_maint + [
            {"object": "host", "has": False, "where": [{"field": "cpu_used_pct", "op": "gt", "value": 90}]}])
        self.assertNotIn("SITEC-EDGE", names)

    def test_a_question_for_unread_figures_finds_them(self):
        recs = self._info(_make_view())["records"]
        recs["host"][0]["cpu_used_pct"] = None
        name = recs["host"][0]["name"]
        empty, high = {"field": "cpu_used_pct", "op": "empty"}, {"field": "cpu_used_pct", "op": "gt", "value": 90}
        for where in ([empty], [{"any": [empty, high]}]):
            names, said = self._ask(recs, "host", where)
            self.assertIn(name, names)
            self.assertNotIn("could not be checked", said)
        names, said = self._ask(recs, "host", [{"field": "cpu_used_pct", "op": "not_empty"}])
        self.assertNotIn(name, names)
        self.assertNotIn("could not be checked", said)
        # true for any number, and still not a figure anybody read
        names, said = self._ask(recs, "host", [{"any": [high, {"field": "cpu_used_pct", "op": "lte", "value": 90}]}])
        self.assertNotIn(name, names)
        self.assertIn("1 ESXi host could not be checked (", said)

    def test_room_counts_only_hosts_read_as_active(self):
        recs = self._info(_make_view())["records"]
        q = {"object": "cluster", "where": [], "room": {"count": 1, "vcpus": 2, "memory_gb": 4}}
        cell = lambda: {r[0]: r for r in ask_vmware.run_room_query(recs, q)["rows"]}["SITEA-PROD"]  # noqa: E731
        before = cell()[5]
        self.assertNotIn("not read", before)
        host = next(h for c in recs["cluster"] if c["name"] == "SITEA-PROD" for h in c["_hosts_raw"]
                    if h["power"] == "on" and h["connection"] == "connected" and h["maintenance"] is False)
        host["power"] = "unknown"
        n, total = before.split("/")
        self.assertEqual(cell()[5], "%d/%s (1 not read)" % (int(n) - 1, total))
        self.assertIn("Missing figures", cell()[2])
        recs["cluster"][0]["ha"] = None
        said = ask_vmware.run_room_query(recs, dict(q, where=[{"field": "ha", "op": "eq", "value": True}]))["sentence"]
        self.assertIn("1 cluster could not be checked (", said)

    def test_limits_are_the_pages_own(self):
        recs = self._info(_make_view())["records"]
        q = {"object": "datastore", "where": [], "columns": ["name", "used_pct"]}
        col = ask_vmware.run_query(recs, q, limits_override={"ds_warn": 70, "ds_crit": 90})["columns"][1]
        self.assertEqual((col["warn"], col["crit"]), (70, 90))
        q = {"object": "host", "where": [], "columns": ["name", "cpu_used_pct", "mem_used_pct"]}
        cols = ask_vmware.run_query(recs, q)["columns"]
        self.assertEqual([(c["warn"], c["crit"]) for c in cols[1:]], [(80, 92), (85, 95)])
        src = (FILES / "ops_model.py").read_text()
        for name, usual in [pair for spec in ask_vmware._BAR_SPECS.values() for pair in spec]:
            self.assertIn('opts.get("%s", %d)' % (name, usual), src)

    def test_only_vms_the_page_lists_can_be_marked(self):
        view = _make_view()
        recs = self._info(view)["records"]
        res = ask_vmware.run_query(recs, {"object": "vm", "where": []})
        self.assertTrue(res["rows"])
        self.assertEqual(res["mark_keys"], [])
        view["sources"]["vc:sitea"]["snap"]["vms"][0]["conn"] = "orphaned"
        self.assertEqual(len(ask_vmware.run_query(self._info(view)["records"], {"object": "vm", "where": []})["mark_keys"]), 1)
        self.assertTrue(ask_vmware.run_query(recs, {"object": "datastore", "where": []})["mark_keys"])


class TestAccessRequestsStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "req.sqlite"
        self.now = [1000.0]
        self.store = access_requests.Store(
            lambda: sqlite3.connect(self.db_path),
            clock=lambda: self.now[0],
            max_per_window=3,
            window_seconds=600,
        )

    def test_submit_scrub_dedupe_rate_limit_and_decide(self):
        r = self.store.submit(VIEWER_CN, "page", "page_ops", "VI & NetApp", reason="Need access, password: secretValue123")
        self.assertEqual(r["status"], "open")
        self.assertNotIn("secretValue123", r["reason"])
        self.assertIn("[removed]", r["reason"])

        # >300 chars rejected
        with self.assertRaises(ValueError):
            self.store.submit(VIEWER_CN, "page", "page_ad", "AD", reason="x" * 301)

        # Duplicate open request for same person + item rejected
        with self.assertRaises(access_requests.DuplicateRequestError):
            self.store.submit(VIEWER_CN, "page", "page_ops", "VI & NetApp", reason="again")

        # 3rd hit inside window succeeds on different item
        self.store.submit(VIEWER_CN, "template", "snap_wf", "VM snapshot cleanup (with approval)", reason="ops")

        # 4th hit inside window hits rate limit
        with self.assertRaises(access_requests.RateLimitError):
            self.store.submit(VIEWER_CN, "template", "ds_rep", "VM - datastore report", reason="more")

        # Admin marks done
        decided = self.store.decide(r["id"], "done", ADMIN_CN, note="Granted on Access screen")
        self.assertEqual(decided["status"], "done")
        self.assertEqual(decided["decided_by"], ADMIN_CN)
        # Cannot decide twice
        self.assertIsNone(self.store.decide(r["id"], "declined", ADMIN_CN))

        # Verify SQL compatibility: no GROUP BY violations, valid column names
        with closing(sqlite3.connect(self.db_path)) as conn:
            cols = [row[1] for row in conn.execute("PRAGMA table_info(portal_access_requests)")]
            self.assertIn("requester_hash", cols)
            self.assertIn("decision_note", cols)

    def test_a_double_click_stores_one_request(self):
        store = access_requests.Store(lambda: sqlite3.connect(self.db_path, timeout=20), max_per_window=50)
        store.list_all()
        got, start = [], threading.Barrier(8)

        def click():
            start.wait()
            try:
                got.append(store.submit(VIEWER_CN, "page", "page_ad", "AD")["status"])
            except access_requests.DuplicateRequestError:
                got.append("duplicate")

        clicks = [threading.Thread(target=click) for _ in range(8)]
        [t.start() for t in clicks]
        [t.join() for t in clicks]
        self.assertEqual(sorted(got), ["duplicate"] * 7 + ["open"])

    def test_mysql_ddl_has_no_only_full_group_by_issues(self):
        src = (FILES / "access_requests.py").read_text(encoding="utf-8")
        # Ensure no ungrouped SELECT ... GROUP BY exists in access_requests.py
        self.assertNotRegex(src.upper(), r"\bGROUP\s+BY\b")
        # Inline MySQL index syntax present
        self.assertIn("INDEX req_open", src)
        self.assertIn("INDEX req_status", src)


class TestPortalActChatHTTP(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "reports" / "vm-snapshot-report").mkdir(parents=True)
        (self.root / "reports" / "vm-snapshot-report" / "latest.html").write_text("<html><head><title>VM - snapshot report</title></head><body><h1>VM - snapshot report</h1></body></html>")
        (self.root / "reports" / "index.json").write_text(json.dumps({
            "reports": [{"name": "VM - snapshot report", "latest": "vm-snapshot-report/latest.html", "when": "2026-12-25 04:10"}]
        }))

        # Fake ACT script captures stdin prompt and emits a valid follow-up query JSON
        self.fake = self.root / "fake_act.py"
        self.captured = self.root / "captured.txt"
        self.fake.write_text(
            "import json, pathlib, sys\n"
            "data = sys.stdin.read()\n"
            f"pathlib.Path({str(self.captured)!r}).write_text(data)\n"
            "out = {\n"
            "  'status': 'ok',\n"
            "  'model': 'fake-model',\n"
            "  'summary': 'BEGIN_ACT_ANALYSIS\\n' + json.dumps({'object': 'datastore', 'where': [{'field': 'free_pct', 'op': 'lt', 'value': 10}, {'field': 'site', 'op': 'eq', 'value': 'SITEA'}]}) + '\\nEND_ACT_ANALYSIS'\n"
            "}\n"
            "res_path = sys.argv[sys.argv.index('--result-file') + 1]\n"
            "pathlib.Path(res_path).write_text(json.dumps(out))\n"
        )

        self.cfg = SimpleNamespace(
            path="/portal/", title="Site portal", logo="", logo_v=0, look="atlas", skin="metro-atlas",
            motion="auto", season="off", season_style="16bit", season_parts={},
            banner={"on": False, "text": "", "bg": "", "fg": ""},
            tz=datetime.timezone(datetime.timedelta(hours=1), "CET"), tz_name="Europe/Berlin",
            reports=str(self.root / "reports"), data=str(self.root), report_db=None,
            act_enabled=True, operations=True, start_page=False, netapp=False, netapp_tab=False, wall=True,
            wall_fleet=False, wall_health=False, site_map=False, my_access=True, zero_trust=False,
            demands=False, insights=False, ad=False, ops_actions=False, wall_feedback=True,
            wall_opts={"site_pattern": ""}, access_contact="portal-admin@corp.example.mil",
            wall_feedback_groups=[], wall_feedback_readers=[],
            has_approver=lambda cn: cn == ADMIN_CN,
            admins=[ADMIN_CN], admin_groups=[], readers_restricted=False, requesters=[], requester_groups=[],
            approvers=[], approver_groups=[], approve_groups=[], reader_groups=[], access_allow_self_grant=False, allow_self_approval=False,
            ops_groups=[],
            page_access_enforce=True, page_seeds={}, ad_groups=None, ad_groups_why="",
            aap_url="https://aap.corp.example.mil", discover_seconds=300, label_area="", label_title="",
            label_icon="", titles={}, ask_act=ask_act.Config({"GENAI_KEY": "fake-key", "GENAI_MODEL": "fake-model"}),
            demands_title="Demands", demands_read_allowed=lambda cn: False, demands_write_allowed=lambda cn: False,
            admin_allowed=lambda cn: cn == ADMIN_CN, has_runner=lambda cn: cn in (ADMIN_CN, RUNNER_CN),
            viewer_133=lambda cn: True, template_member=lambda cn, field="": False,
            template_grant_keys=lambda cn, perm="view": {},
            ad_read_status=lambda cn: "no AD", access_description=lambda cn: "test",
            access_lists=[],
        )
        self.cfg.ask_act.act = str(self.fake)
        self.cfg.access = portal_access.Store(str(self.root), mock.Mock(), lambda *a: None)
        self.cfg.grant_store = mock.Mock()
        self.cfg.grant_store.matching_template_grants.return_value = []
        self.cfg.grant_store.active_grants.return_value = []
        self.cfg.grant_store.active_template_grants.return_value = []
        self.cfg.grant_store.read.return_value = {"grants": [], "template_grants": [], "warning": "", "saves": 0}
        self.cfg.grant_store.policy_state.return_value = {}
        self.cfg.grant_store.audit.read.return_value = []
        self.cfg.access_rows = lambda: ({}, {}, "")
        self.cfg.page_enforced = lambda key: key == "ops"
        self.cfg.page_restricted = lambda cn, key: self.cfg.page_enforced(key)
        self.cfg.page_blocked = lambda cn, key: False
        self.cfg.has_blocks = lambda key: False
        self.cfg.page_allowed = lambda cn, key, level="View": (cn in (ADMIN_CN, RUNNER_CN, VIEWER_CN)) if key == "ops" else True

        self.portal = SimpleNamespace(
            cfg=self.cfg, log=mock.Mock(), aap=mock.Mock(user="svc", ready="ok", ids={}),
            actions={
                "vm_snap_wf": {
                    "name": "vm_snap_wf", "title": "VM snapshot cleanup (with approval)",
                    "aap": {"name": "VM snapshot cleanup (with approval)", "type": "workflow"},
                    "approval": True, "summary": "Deletes old snapshots after approval.",
                    "vars": {"vm_snapshot_max_age_days": {"kind": "integer", "default": 5}},
                },
                "vm_snap_bare": {
                    "name": "vm_snap_bare", "title": "VM - snapshot cleanup",
                    "aap": {"name": "VM - snapshot cleanup", "type": "job"},
                    "approval": False, "summary": "Bare cleanup.",
                    "vars": {"vm_snapshot_max_age_days": {"kind": "integer", "default": 5}},
                },
                "vm_snap_rep": {
                    "name": "vm_snap_rep", "title": "VM - snapshot report",
                    "aap": {"name": "VM - snapshot report", "type": "job"},
                    "approval": False, "summary": "Snapshot report.",
                    "vars": {"vm_snapshot_max_age_days": {"kind": "integer", "default": 5}},
                },
            },
            found={"actions": {}},
            mine=lambda cn: [],
            may_use=lambda cn: True,
            poll_ok=lambda cn: True,
            refresh=lambda: None,
            refresh_soon=lambda: None,
            token=lambda cn, *a: "tok-" + cn,
            token_ok=lambda cn, tok: tok == "tok-" + cn,
            admin_catalog=mock.Mock(read=lambda: None, state=lambda: ({}, "", 0, time.monotonic(), [])),
        )
        self.portal.log.read.return_value = []
        self.wall = FakeWall(_make_view(stale_siteb=True))

        # Patch template_allowed so VIEWER gets view-only, RUNNER gets run, DENIED gets none
        def _fake_tpl_allowed(cfg, cn, action, permission="run", **kw):
            if cn == DENIED_CN:
                return False
            if cn == VIEWER_CN:
                return permission == "view"
            return True

        self._patch_tpl = mock.patch.object(sp, "template_allowed", side_effect=_fake_tpl_allowed)
        self._patch_tpl.start()
        self.addCleanup(self._patch_tpl.stop)

        handler = sp.make_handler(self.cfg, self.portal, str(FILES / "static"), wall=self.wall)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self.srv.server_address[1]
        t = threading.Thread(target=self.srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(self.srv.shutdown)
        self.addCleanup(self.srv.server_close)

    def req(self, path, cn=RUNNER_CN, body=None, csrf=True, method=None, content_type="application/json"):
        url = "http://127.0.0.1:%d%s" % (self.port, path)
        headers = {"X-SSL-Client-Verify": "SUCCESS", "X-SSL-Client-S-DN": "CN=" + cn}
        data = None
        if body is not None:
            if content_type == "application/json":
                data = json.dumps(body).encode("utf-8")
            else:
                data = body.encode("utf-8")
            headers["Content-Type"] = content_type
            headers["Origin"] = "https://127.0.0.1:%d" % self.port
            if csrf:
                headers["X-Portal-Token"] = "tok-" + cn
        r = urllib.request.Request(url, data=data, headers=headers, method=method or ("POST" if body is not None else "GET"))
        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        opener = urllib.request.build_opener(_NoRedirect)
        try:
            with opener.open(r, timeout=10) as resp:
                return resp.status, resp.read().decode("utf-8"), dict(resp.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8"), dict(e.headers)

    def test_opener_on_pages_and_scope_switch_on_reports(self):
        code, html, _ = self.req("/access", cn=VIEWER_CN)
        self.assertEqual(code, 200)
        self.assertIn('id="ask-global-trigger"', html)
        self.assertIn("ask-act.js", html)
        code, rep, _ = self.req("/reports/vm-snapshot-report/latest.html", cn=RUNNER_CN)
        self.assertEqual(code, 200)
        self.assertIn('data-vmware="1"', rep)
        self.assertIn('data-key="', rep)

    def test_access_denied_for_rows_csv_and_cards(self):
        code, out, _ = self.req("/api/ask-act/vmware/meta", cn=DENIED_CN)
        self.assertEqual(code, 200)
        meta = json.loads(out)
        self.assertFalse(meta["allowed"])
        self.assertEqual(meta["suggestions"], [])
        self.assertEqual(meta["request_item"]["key"], "page_ops")

        code, out, _ = self.req("/api/ask-act/vmware", cn=DENIED_CN, body={"action": "suggestion", "suggestion_id": "ds-low-free"})
        self.assertEqual(code, 403)
        self.assertNotIn("DS-SITEA-SQL01", out)

        code, out, _ = self.req("/api/ask-act/vmware/csv", cn=DENIED_CN, body={"query": {"object": "datastore", "where": []}})
        self.assertEqual(code, 403)
        self.assertNotIn("DS-SITEA-SQL01", out)

        # History denied too
        code, out, _ = self.req("/api/ask-act/history?kind=vmware&key=live", cn=DENIED_CN)
        self.assertEqual(code, 403)

    def test_suggestion_works_with_no_key_and_csv_guarded(self):
        self.cfg.ask_act = ask_act.Config({})
        self.assertFalse(ask_act.has_key(self.cfg.ask_act))
        code, out, _ = self.req("/api/ask-act/vmware", cn=RUNNER_CN, body={"action": "suggestion", "suggestion_id": "ds-low-free"})
        self.assertEqual(code, 200, out)
        doc = json.loads(out)
        self.assertEqual(doc["model"], "stored")
        self.assertTrue(any("DS-SITEA-SQL01" in r[0] for r in doc["rows"]))
        self.assertTrue(doc["has_stale"])
        self.assertTrue(any("SA-ASK-13" in w for w in doc["stale_warnings"]))

        # CSV includes all rows + formula guard
        code, csv_text, hdrs = self.req("/api/ask-act/vmware/csv", cn=RUNNER_CN, body={"query": {"object": "vm", "where": []}})
        self.assertEqual(code, 200)
        self.assertIn("text/csv", hdrs.get("Content-Type", ""))
        self.assertIn("'=cmd|' /C calc'!A0", csv_text)

    def test_followup_model_prompt_has_zero_vcenter_rows(self):
        code, out, _ = self.req("/api/ask-act/vmware", cn=RUNNER_CN, body={
            "action": "ask", "stream": False,
            "question": "Only the ones in SITEA",
            "reading": {"object": "datastore", "where": [{"field": "free_pct", "op": "lt", "value": 10}]},
        })
        self.assertEqual(code, 200, out)
        doc = json.loads(out)
        self.assertEqual(doc["model"], "fake-model")
        # Captured prompt sent to fake ACT must contain ZERO vCenter rows/names/IPs
        prompt = self.captured.read_text(encoding="utf-8")
        for leak in ("SECRET-SQL-01", "SECRET-APP-OFF", "sitea-esx01", "DS-SITEA-SQL01", "192.0.2.51", "DS-SITEB-VDI01"):
            self.assertNotIn(leak, prompt)
        # All returned rows are SITEA
        self.assertTrue(all(r[1] == "SITEA" or "SITEA" in str(r) for r in doc["rows"]))

    def test_snapshot_cleanup_opens_workflow_never_bare(self):
        code, out, _ = self.req("/api/ask-act/vmware", cn=RUNNER_CN, body={
            "action": "ask", "stream": False, "question": "Delete snapshots older than 7 days",
        })
        self.assertEqual(code, 200, out)
        doc = json.loads(out)
        cards = doc["job_cards"]
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["template"], "VM snapshot cleanup (with approval)")
        self.assertTrue(cards[0]["workflow"])
        self.assertIn("vm_snapshot_max_age_days=7", cards[0]["run_url"])
        self.assertIn("/actions/vm_snap_wf", cards[0]["run_url"])
        self.assertNotIn("vm_snap_bare", cards[0]["run_url"])

        # VIEWER has view-only -> sees card, NO run_url, gets request_item
        code, out_v, _ = self.req("/api/ask-act/vmware", cn=VIEWER_CN, body={
            "action": "ask", "stream": False, "question": "Delete snapshots older than 7 days",
        })
        doc_v = json.loads(out_v)
        self.assertTrue(doc_v["job_cards"][0]["can_view"])
        self.assertFalse(doc_v["job_cards"][0]["can_run"])
        self.assertEqual(doc_v["job_cards"][0]["run_url"], "")
        self.assertIsNotNone(doc_v["job_cards"][0]["request_item"])

    def test_access_request_http_never_grants_and_admin_escapes_html(self):
        xss_reason = '<img src=x onerror="alert(1)"> need access'
        code, out, _ = self.req("/api/access-requests", cn=DENIED_CN, body={
            "item_kind": "page", "item_key": "page_ops", "reason": xss_reason,
        })
        self.assertEqual(code, 201, out)
        req_id = json.loads(out)["request"]["id"]
        # Grant store was NEVER modified
        self.cfg.grant_store.add_grant.assert_not_called()
        # Still denied after requesting
        code, _, _ = self.req("/api/ask-act/vmware", cn=DENIED_CN, body={"action": "suggestion", "suggestion_id": "ds-low-free"})
        self.assertEqual(code, 403)
        # Duplicate rejected
        code, _, _ = self.req("/api/access-requests", cn=DENIED_CN, body={
            "item_kind": "page", "item_key": "page_ops", "reason": "dup",
        })
        self.assertEqual(code, 409)
        # CSRF rejected
        code, _, _ = self.req("/api/access-requests", cn=DENIED_CN, csrf=False, body={
            "item_kind": "page", "item_key": "page_ad", "reason": "no csrf",
        })
        self.assertEqual(code, 403)
        # User sees request in My access
        code, ma_out, _ = self.req("/api/access", cn=DENIED_CN)
        self.assertEqual(code, 200)
        ma = json.loads(ma_out)
        self.assertEqual(len(ma["access_requests"]), 1)
        self.assertEqual(ma["access_requests"][0]["status"], "open")
        # Admin > Access escapes HTML in reason and shows Open grant screen link
        code, admin_html, _ = self.req("/admin?tab=grants", cn=ADMIN_CN)
        self.assertEqual(code, 200)
        self.assertIn("Access requests", admin_html)
        self.assertIn("Open grant screen", admin_html)
        self.assertNotIn('<img src=x onerror="alert(1)">', admin_html)
        self.assertIn("&lt;img src=x", admin_html)
        # Non-admin cannot decide
        code, _, _ = self.req("/admin", cn=VIEWER_CN, content_type="application/x-www-form-urlencoded",
                              body="portal-token=tok-" + VIEWER_CN + "&op=access-req-decide&req_id=" + req_id + "&decision=done")
        self.assertEqual(code, 403)
        # Admin marks done -> 303 redirect to Access tab, reflected in My access, grant_store.add_grant NEVER called
        code, _, hdrs = self.req("/admin", cn=ADMIN_CN, content_type="application/x-www-form-urlencoded",
                                 body="portal-token=tok-" + ADMIN_CN + "&op=access-req-decide&req_id=" + req_id + "&decision=done&note=reviewed")
        self.assertEqual(code, 303)
        self.assertIn("msg=req-done", hdrs.get("Location", ""))
        self.cfg.grant_store.add_grant.assert_not_called()
        code, ma_after, _ = self.req("/api/access", cn=DENIED_CN)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(ma_after)["access_requests"][0]["status"], "done")

    def test_chip_removal_http_skips_model_and_audit_logged(self):
        if self.captured.exists():
            self.captured.unlink()
        code, out, _ = self.req("/api/ask-act/vmware", cn=RUNNER_CN, body={
            "action": "rerun",
            "question": "Only the ones in SITEA",
            "reading": {
                "object": "datastore",
                "where": [
                    {"field": "free_pct", "op": "lt", "value": 10},
                    {"field": "site", "op": "eq", "value": "SITEA"},
                ],
            },
            "remove_chip": "w:1",
        })
        self.assertEqual(code, 200, out)
        doc = json.loads(out)
        self.assertEqual(doc["model"], "local")
        self.assertEqual(len(doc["reading"]["where"]), 1)
        self.assertFalse(self.captured.exists(), "chip removal must NOT call the model")
        with closing(sqlite3.connect(self.root / "ask-act.sqlite")) as db:
            rows = db.execute("SELECT page_kind, model, status FROM ask_act_log WHERE page_kind='vmware'").fetchall()
        self.assertTrue(rows, "expected audit row in ask_act_log for vmware question")

    def test_model_non_whitelisted_reply_refused_400(self):
        self.fake.write_text(
            "import json, pathlib, sys\n"
            "out = {'status': 'ok', 'model': 'fake-model', "
            "'summary': 'BEGIN_ACT_ANALYSIS\\n' + json.dumps({'object': 'vm', 'action': 'delete', 'where': []}) + '\\nEND_ACT_ANALYSIS'}\n"
            "res_path = sys.argv[sys.argv.index('--result-file') + 1]\n"
            "pathlib.Path(res_path).write_text(json.dumps(out))\n"
        )
        code, out, _ = self.req("/api/ask-act/vmware", cn=RUNNER_CN, body={
            "action": "ask", "stream": False, "question": "show something odd",
        })
        self.assertEqual(code, 400, out)
        self.assertIn("whitelist", out.lower())

    def test_nothing_read_is_never_zero(self):
        ask = {"action": "suggestion", "suggestion_id": "vms-off"}
        for view in ({"sources": {}}, {"sources": {"vc:sitea": {"kind": "vcenter", "name": "sitea-vc01.corp.example.mil", "state": "error", "why": "timeout"}}}):
            self.wall.collector = FakeCollector(view)
            for body in (ask, {"action": "suggestion", "suggestion_id": "cluster-room-4x8-64"}):
                code, out, _ = self.req("/api/ask-act/vmware", body=body)
                self.assertEqual(code, 200, out)
                self.assertIn("SA-ASK-14", json.loads(out)["sentence"])
                self.assertEqual(json.loads(out)["rows"], [])
            code, out, _ = self.req("/api/ask-act/vmware/csv", body={"query": {"object": "vm", "where": []}})
            self.assertEqual(code, 503)
            self.assertIn("SA-ASK-14", json.loads(self.req("/api/ask-act/vmware/meta")[1])["stale_warnings"][0])

    def test_generic_ask_never_reaches_a_demand_for_vmware(self):
        for path in ("/api/ask-act", "/api/ask-act/preview"):
            code, out, _ = self.req(path, body={"kind": "vmware", "key": "DMNDN0001234", "question": "x", "request_id": "r1"})
            self.assertEqual(code, 404, out)
            self.assertIn("/api/ask-act/vmware", out)
        code, out, _ = self.req("/api/ask-act/stop", body={"kind": "vmware", "key": "live", "request_id": "r1"})
        self.assertEqual(code, 200, out)

    def test_feedback_pages_carry_the_token_and_every_page_its_owner(self):
        cfg, cn = self.cfg, ADMIN_CN
        fb = sp.WallFeedback(str(self.root / "wf.jsonl"))
        ops_fb = ops_model.OpsFeedback(str(self.root / "of.jsonl"))
        for html in (sp.feedback_page(cfg, cn, fb, token="tok-1"), sp.ops_feedback_page(cfg, cn, ops_fb, token="tok-1")):
            self.assertIn('data-token="tok-1"', html)
        for path in ("/access", "/reports/vm-snapshot-report/latest.html"):
            mine, theirs = (re.search(r'id="ask-act"[^>]*data-user="([0-9a-f]{16})"', self.req(path, cn=c)[1]).group(1) for c in (RUNNER_CN, ADMIN_CN))
            self.assertNotEqual(mine, theirs)
            self.assertNotIn("RUNNER", mine)

    @unittest.skipUnless(find_browser(), "no headless chrome")
    def test_another_persons_chat_is_dropped_in_the_browser(self):
        self.cfg.path = "/"          # no nginx in front to take /portal/ off
        chrome = CdpClient(find_browser())
        self.addCleanup(chrome.close)
        chrome.call("Network.enable")
        kept = "[sessionStorage.getItem('sa_act_vmware_chat_v1'), sessionStorage.getItem('sa_ask_mark_v1')]"

        def as_user(cn):
            chrome.call("Network.setExtraHTTPHeaders", headers={"X-SSL-Client-Verify": "SUCCESS", "X-SSL-Client-S-DN": "CN=" + cn})
            chrome.go("http://127.0.0.1:%d/access" % self.port)
            self.assertRegex(chrome.js("document.getElementById('ask-act').dataset.user"), "^[0-9a-f]{16}$")
            return chrome.js(kept)

        as_user(RUNNER_CN)
        chrome.js("""(() => {
            const user = document.getElementById("ask-act").dataset.user;
            sessionStorage.setItem("sa_act_vmware_chat_v1", JSON.stringify({user, turns: [{question: "SECRET-QUESTION"}]}));
            sessionStorage.setItem("sa_ask_mark_v1", JSON.stringify({user, keys: ["h-1"], summary: "SECRET-SUMMARY"}));
        })()""")
        self.assertTrue(all("SECRET" in x for x in as_user(RUNNER_CN)))
        self.assertEqual(as_user(ADMIN_CN), [None, None])
        chrome.js("""sessionStorage.setItem("sa_act_vmware_chat_v1", '{"turns":[]}')""")      # kept before owners were stored
        self.assertIsNone(as_user(ADMIN_CN)[0])

    def test_vm_surveys_in_catalog(self):
        cat = yaml.safe_load((REPO / "aap" / "job_templates.yml").read_text(encoding="utf-8"))
        by_name = {t["name"]: t for t in cat["job_templates"]}
        for tname, var in (
            ("VM - snapshot report", "vm_snapshot_max_age_days"),
            ("VM - datastore report", "vm_datastore_warn_pct"),
            ("VM - capacity planning", "vm_capacity_clusters"),
        ):
            s = by_name[tname].get("survey") or []
            self.assertTrue(any(q["variable"] == var for q in s), (tname, var))
        cap_q = next(q for q in by_name["VM - capacity planning"]["survey"] if q["variable"] == "vm_capacity_clusters")
        self.assertEqual(cap_q["type"], "multiselect")


if __name__ == "__main__":
    unittest.main()
