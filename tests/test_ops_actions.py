#!/usr/bin/env python3
"""Operations job contracts. Runs without vCenter, SWIS or a container engine."""
import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
for folder in ("plugins/filter", "plugins/module_utils", "roles/vmware_vm/library"):
    sys.path.insert(0, str(ROOT / folder))
import ops_action
import site_sw_node_manage as sw
import site_vmware_host_maint as vm


class Client:
    def __init__(self):
        self.nodes = [dict(NodeID=1, Caption="esx01", DNS="esx01.example.mil", IPAddress="192.0.2.1", UnManaged=False)]
        self.queries = []
        self.calls = []
        self.rename = self.deny = self.disagree = self.read_error = False

    def query(self, query, params):
        self.queries.append((query, params))
        if "id" in params:
            if self.rename:
                return [dict(self.nodes[0], Caption="other", DNS="")]
            if self.read_error and self.calls:
                raise sw.rs.sw.SwisError("read failed")
            return [n for n in self.nodes if n["NodeID"] == params["id"]]
        return self.nodes

    def invoke(self, verb, args):
        self.calls.append((verb, args))
        if self.deny:
            raise sw.rs.sw.SwisError("HTTP 403")
        if not self.disagree:
            if verb == "Unmanage":
                self.nodes[0].update(UnManaged=True, UnManageFrom=args[1], UnManageUntil=args[2])
            else:
                self.nodes[0].update(UnManaged=False, UnManageFrom="", UnManageUntil="")


PICK = "esx01 | 192.0.2.1 | N:1"


def trace_run(case, **options):
    events = []
    start = sw.rs.parse("2026-01-01T10:00:00Z")

    class Recorder(Client):
        timeout = 30

        def query(self, query, params):
            events.append(("query", query, params))
            return super().query(query, params)

        def invoke(self, verb, args):
            events.append(("invoke", verb, args))
            super().invoke(verb, args)

    client = Recorder()
    client.deny = case == "error"
    if case == "missing":
        client.nodes.clear()
    if case in ("already", "remanage"):
        client.nodes[0].update(UnManaged=True, UnManageUntil="2026-01-01T11:00:00Z")

    def clock():
        events.append("clock")
        if client.queries and case in ("near", "late"):
            return start + datetime.timedelta(seconds=59 if case == "near" else 61)
        return start

    action = "remanage" if case == "remanage" else "unmanage"
    rows = sw.run(client, [PICK], action, "1h", case == "check", picked=[PICK], budget=60, clock=clock, **options)
    return events, rows[0]


# Recorded on b50539fa before changing the module. Include clock reads and the full SWQL and verb bodies.
READ = ("query", "SELECT NodeID, Caption, DNS, IPAddress, UnManaged, UnManageFrom, UnManageUntil "
        "FROM Orion.Nodes WHERE NodeID = @id", {"id": 1})
LOOKUP = ["clock", "clock", READ]
BEFORE_WRITE = LOOKUP + ["clock"]
WRITE = ("invoke", "Unmanage", ["N:1", "2026-01-01T10:00:00Z", "2026-01-01T11:00:00Z", False])
NEAR = ("invoke", "Unmanage", ["N:1", "2026-01-01T10:00:59Z", "2026-01-01T11:00:59Z", False])
OFF = {
    "managed": (BEFORE_WRITE + [WRITE, READ], "done", "",
                "unmanaged until 2026-01-01T11:00:00Z (10:00-11:00 UTC) - to undo: run with action remanage"),
    "already": (BEFORE_WRITE, "unchanged", "", "already unmanaged until 2026-01-01T11:00:00Z - left as it is"),
    "missing": (LOOKUP, "failed", "SA-SWNODE-04",
                "SA-SWNODE-04: the picked node N:1 disappeared (run SolarWinds - refresh node pick list). "
                "Fix: Verify the node identity and run the job again."),
    "check": (BEFORE_WRITE, "would", "", "would unmanage until 2026-01-01T11:00:00Z (10:00-11:00 UTC)"),
    "near": (BEFORE_WRITE + [NEAR, READ], "done", "",
             "unmanaged until 2026-01-01T11:00:59Z (10:00-11:00 UTC) - to undo: run with action remanage"),
    "late": (BEFORE_WRITE, "failed", "SA-SWNODE-02",
             "SA-SWNODE-02: took too long - not changed. Fix: Check the SolarWinds (manage nodes) credential, "
             "connection and time budget."),
    "error": (BEFORE_WRITE + [WRITE], "failed", "SA-SWNODE-05",
              "SA-SWNODE-05: HTTP 403. Fix: Check the account's node management rights and the node state."),
    "remanage": (BEFORE_WRITE + [("invoke", "Remanage", ["N:1"]), READ], "done", "", "remanaged node"),
}


class SolarWinds(unittest.TestCase):
    def test_released_calls_and_rows(self):
        for case, (events, result, code, why) in OFF.items():
            with self.subTest(case=case):
                expected = events, dict(host=PICK, node="esx01", result=result, code=code, why=why)
                self.assertEqual(trace_run(case), expected)
                self.assertEqual(trace_run(case, send_reason=False, reason="planned"), expected)
                if case in ("check", "remanage"):
                    self.assertEqual(trace_run(case, send_reason=True, reason="planned"), expected)
                self.assertEqual(trace_run(case, send_reason=True, reason=" \x00\t"), expected)

    def setUp(self):
        self.c = Client()
        self.now = sw.rs.parse("2026-01-01T10:00:00Z")

    def act(self, hosts=("esx01",), action="unmanage", duration="1h", check=False, **kw):
        kw.setdefault("clock", lambda: self.now)
        return sw.run(self.c, hosts, action, duration, check, **kw)[0]

    def test_windows(self):
        self.assertEqual(self.act(duration="4h")["result"], "done")
        self.assertEqual(self.c.calls, [("Unmanage", ["N:1", "2026-01-01T10:00:00Z", "2026-01-01T14:00:00Z", False])])
        self.assertEqual(self.act()["result"], "unchanged")
        self.assertIn("was ", self.act(duration="8h")["why"])
        self.assertEqual(self.act(action="remanage")["result"], "done")
        self.assertEqual(self.c.calls[-1], ("Remanage", ["N:1"]))
        self.assertEqual(self.act(action="remanage")["why"], "not unmanaged")
        self.assertEqual(len(self.c.calls), 3)

    def test_later_start_and_unreadable_end(self):
        self.c.nodes[0].update(UnManageFrom="2026-01-02T00:00:00Z", UnManageUntil="2026-01-03T00:00:00Z")
        self.assertIn("was ", self.act()["why"])
        self.c.nodes[0].update(UnManageUntil="?")
        self.assertEqual(self.act()["result"], "unchanged")

    def test_dry_and_until_remanage(self):
        self.assertEqual(self.act(check=True)["result"], "would")
        self.assertFalse(self.c.calls)
        self.act(duration="until_remanage", forever_days=10)
        self.assertEqual(self.c.calls[0][1][2], "2026-01-11T10:00:00Z")

    def test_matching(self):
        for names in (["absent"], ["192.0.2.1"], ["esx01", "esx01.example.mil"]):
            self.assertEqual(self.act(hosts=names)["code"], "SA-SWNODE-03")
        self.c.nodes.append(dict(self.c.nodes[0], NodeID=2))
        self.assertEqual(self.act()["code"], "SA-SWNODE-03")
        self.assertFalse(self.c.calls)

    def test_verify_identity_write_and_readback(self):
        self.c.rename = True
        self.assertEqual(self.act()["code"], "SA-SWNODE-04")
        self.assertFalse(self.c.calls)
        self.c.rename, self.c.deny = False, True
        self.assertEqual(self.act()["code"], "SA-SWNODE-05")
        self.c.deny, self.c.disagree = False, True
        self.assertEqual(self.act()["code"], "SA-SWNODE-06")
        self.c.calls.clear()
        self.c.disagree, self.c.read_error = False, True
        row = self.act()
        self.assertEqual(row["result"], "done")
        self.assertIn("the read-back failed", row["why"])

    def test_readback_end_alone_can_verify(self):
        def write(verb, args):
            self.c.nodes[0].update(UnManaged=False, UnManageFrom="", UnManageUntil="2026-01-01T12:01:30")

        self.c.invoke = write
        row = self.act(tz=datetime.timezone(datetime.timedelta(hours=1)))
        self.assertEqual(row["result"], "done")
        self.c.nodes[0].update(UnManaged=True)
        self.c.invoke = lambda verb, args: None          # the Remanage changed nothing: still unmanaged
        self.assertEqual(self.act(action="remanage")["code"], "SA-SWNODE-06")

    def test_remanage_verified_by_unmanaged_even_when_orion_keeps_the_old_end(self):
        # review 1.150.0: Orion may keep UnManageFrom / Until after a Remanage - UnManaged false is the proof
        self.c.nodes[0].update(UnManaged=True, UnManageFrom="2026-01-01T09:00:00Z", UnManageUntil="2026-01-01T18:00:00Z")

        def remanage(verb, args):
            self.c.calls.append((verb, args))
            self.c.nodes[0].update(UnManaged=False)
        self.c.invoke = remanage
        row = self.act(action="remanage")
        self.assertEqual((row["result"], row["code"]), ("done", ""), row)
        self.c.invoke = Client.invoke.__get__(self.c)
        self.assertEqual(self.act(check=True)["result"], "would")
        self.assertEqual(self.act()["result"], "done")
        self.assertEqual([verb for verb, _ in self.c.calls], ["Remanage", "Unmanage"])

    def test_a_naive_end_is_read_in_the_site_zone(self):
        # review 1.150.0: 14:30 without a zone at UTC+1 is 13:30Z - before a 4 h window from 10:00Z ends (14:00Z)
        self.c.nodes[0].update(UnManaged=True, UnManageFrom="2026-01-01T10:30:00", UnManageUntil="2026-01-01T14:30:00")
        row = self.act(duration="4h", tz=datetime.timezone(datetime.timedelta(hours=1)))
        self.assertEqual(row["result"], "done", row)
        self.assertEqual(self.c.calls[0][1][2], "2026-01-01T14:00:00Z")

    def test_budget(self):
        late = self.now + datetime.timedelta(seconds=301)
        clock = Mock(side_effect=[self.now, self.now, self.now, late])
        self.assertIn("took too long", self.act(clock=clock)["why"])
        self.assertFalse(self.c.calls)

    def test_query_failure_applies_to_every_host(self):
        self.c.query = Mock(side_effect=sw.rs.sw.SwisError("login refused"))
        rows = sw.run(self.c, ["a", "b"], "unmanage", "1h", False)
        self.assertEqual([r["code"] for r in rows], ["SA-SWNODE-02"] * 2)


class ReasonTests(unittest.TestCase):
    # Synthetic names exercise the dormant positive path without asserting a real SWIS signature.
    names = ("object", "start", "end", "relative")
    second = "esx02 | 192.0.2.2 | N:2"

    def setUp(self):
        self.now = sw.rs.parse("2026-01-01T10:00:00Z")
        self.nodes = {i: dict(NodeID=i, Caption="esx%02d" % i, UnManaged=False) for i in (1, 2)}
        self.events = []
        self.writes = []
        self.summary = {}
        self.metadata = self.signature()
        self.delay = self.read_time = self.write_time = 0
        self.error = None
        self.apply = True
        self.client = sw.Manager("https://sw.example.mil", "user", "test", timeout=30, retries=2,
                                 opener=NS(open=self.open))

    def signature(self, names=None, start=1):
        return [dict(Name=n, Position=p) for p, n in enumerate(names or self.names + ("ChangeReason",), start)]

    def advance(self, seconds):
        self.now += datetime.timedelta(seconds=seconds)

    def clock(self):
        self.events.append("clock")
        return self.now

    def open(self, request, timeout):
        data = json.loads(request.data)
        if isinstance(data, list):
            self.events.append(("write", timeout))
            self.writes.append(data)
            self.advance(self.write_time)
            if self.apply:
                self.nodes[int(data[0][2:])].update(UnManaged=True, UnManageFrom=data[1], UnManageUntil=data[2])
            if self.error:
                if isinstance(self.error, int):
                    raise sw.rs.HTTPError(request.full_url, self.error, "error", {}, None)
                raise self.error
            return NS(read=lambda size: b"")
        if "Metadata.VerbArgument" in data["query"]:
            self.events.append(("metadata", timeout, data["query"]))
            self.advance(self.delay)
            if isinstance(self.metadata, Exception):
                raise self.metadata
            rows = self.metadata
        else:
            self.events.append(("read", timeout))
            self.advance(self.read_time)
            rows = [self.nodes[data["parameters"].get("id", 1)]]
        return NS(read=lambda size: json.dumps({"results": rows}).encode())

    def act(self, hosts=(PICK,), reason="planned", **kwargs):
        return sw.run(self.client, hosts, "unmanage", "1h", False, clock=self.clock, send_reason=True,
                      picked=[h for h in hosts if " | " in h], reason=reason, summary=self.summary, **kwargs)

    def test_unproven_names_never_enable_and_notice_once(self):
        rows = self.act([PICK, self.second])
        self.assertEqual([r["result"] for r in rows], ["done", "done"])
        self.assertEqual([len(w) for w in self.writes], [4, 4])
        self.assertFalse(any("reason" in r["why"] for r in rows))
        self.assertEqual(self.summary, {"reason_notice": "This SolarWinds takes no reason through its API. "
                                                       "The reason stays in the AAP job."})
        self.assertEqual(sum(e[0] == "metadata" for e in self.events), 1)
        self.assertEqual(self.events[0][:2], ("metadata", 10))
        self.assertIn("EntityName = 'Orion.Nodes'", self.events[0][2])
        self.assertIn("VerbName = 'Unmanage'", self.events[0][2])
        self.assertEqual(self.events[1], "clock")
        self.assertTrue(all(e[1] == 30 for e in self.events if e[0] in ("read", "write")))

    def test_reject_bad_signatures_and_failed_reads(self):
        good = self.signature()
        cases = [good[:4], good + [dict(Name="extra", Position=6)], good[:4] + [dict(good[4], Position=6)],
                 self.signature(("object", "end", "start", "relative", "Reason")),
                 self.signature(("object", "start", "Start", "relative", "Reason")),
                 self.signature(self.names + ("Comment",)), good[:4] + [dict(good[4], Position=4)],
                 good[:4] + [None], [dict(good[0], Position=True)] + good[1:], None,
                 TimeoutError("timed out"), sw.rs.HTTPError("https://sw.example.mil", 500, "error", {}, None)]
        for index, answer in enumerate(cases):
            with self.subTest(case=index), patch.object(sw, "UNMANAGE_ARGUMENT_NAMES", self.names):
                self.metadata = answer
                self.client.timeout = 3
                self.nodes[1] = dict(NodeID=1, Caption="esx01", UnManaged=False)
                self.events.clear()
                self.writes.clear()
                self.summary.clear()
                row = self.act()[0]
                self.assertEqual(row["why"], OFF["managed"][3])
                self.assertEqual([e[:2] for e in self.events if e[0] == "metadata"], [("metadata", 3)])
                self.assertEqual(self.summary, {"reason_notice": sw.NO_REASON})
                self.assertEqual(self.writes, [WRITE[2]])
                self.assertEqual((self.client.timeout, self.client.retries), (3, 2))

    def test_probe_precedes_window_and_entire_host_budget(self):
        # Even a probe longer than the host budget leaves the full five seconds from the first clock read.
        self.delay = 8
        self.metadata = TimeoutError("timed out")
        self.read_time = 1
        self.nodes[1].update(UnManaged=True, UnManageUntil="2026-01-01T11:00:09Z")
        initial = {i: dict(n) for i, n in self.nodes.items()}
        host_start = self.now + datetime.timedelta(seconds=self.delay)
        rows = self.act([PICK, self.second], budget=5)
        self.assertEqual([r["result"] for r in rows], ["unchanged", "done"])
        self.assertEqual(self.writes, [["N:2", "2026-01-01T10:00:10Z", "2026-01-01T11:00:10Z", False]])
        self.assertEqual(self.events[1], "clock")
        self.read_time = 6
        self.assertEqual(self.act(budget=5)[0]["code"], "SA-SWNODE-02")
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(sum(e[0] == "metadata" for e in self.events), 2)

        self.now, self.nodes, self.read_time = host_start, initial, 1
        hosts = [PICK, self.second]
        baseline = sw.run(self.client, hosts, "unmanage", "1h", False, clock=self.clock, picked=hosts, budget=5)
        self.assertEqual(rows, baseline)
        self.assertEqual(self.writes, [self.writes[0]] * 2)

    def test_slow_reader_cannot_change_a_later_decision(self):
        release = threading.Event()
        finished = threading.Event()

        def slow_query(query, params):
            release.wait(2)
            finished.set()
            return self.signature()

        self.client.timeout = 0.05
        self.client.query = slow_query
        with patch.object(sw, "UNMANAGE_ARGUMENT_NAMES", self.names):
            try:
                self.assertFalse(sw._accepts_reason(self.client))
                self.assertFalse(finished.is_set())
            finally:
                release.set()
            self.assertTrue(finished.wait(2))
            del self.client.query
            self.metadata = []
            self.assertFalse(sw._accepts_reason(self.client))

    def test_clean_and_no_cache(self):
        self.metadata = self.signature(("OBJECT", "Start", "END", "relative", "myREASON"), start=0)[::-1]
        with patch.object(sw, "UNMANAGE_ARGUMENT_NAMES", self.names):
            row = self.act(["esx01"], reason="  a\x00b\n\x7f\x85" + "é" * 201 + "  ")[0]
            self.assertIn("reason sent", row["why"])
            self.assertEqual(self.writes, [WRITE[2] + ["ab" + "é" * 198]])
            self.assertEqual(self.summary, {})
            self.metadata = self.signature()[:4]
            self.act([self.second])
            self.assertEqual(len(self.writes[1]), 4)
            self.assertEqual(self.summary, {"reason_notice": sw.NO_REASON})

    def test_write_errors_never_retry_even_for_aliases(self):
        for error, applied in [(400, False), (500, True), (500, False), (TimeoutError(), True), (TimeoutError(), False)]:
            with self.subTest(error=error, applied=applied), patch.object(sw, "UNMANAGE_ARGUMENT_NAMES", self.names):
                self.nodes[1] = dict(NodeID=1, Caption="esx01", UnManaged=False)
                self.error, self.apply = error, applied
                self.writes.clear()
                row, alias = self.act([PICK, "esx01"])
                self.assertEqual(self.writes, [WRITE[2] + ["planned"]])
                self.assertEqual(alias["result"], "unchanged")
                self.assertNotIn("reason sent", row["why"])
                if applied:
                    self.assertEqual(row["result"], "done")
                    self.assertEqual(row["why"], "unmanaged; SolarWinds answered with an error - reason may not be kept")
                else:
                    self.assertEqual(row["code"], "SA-SWNODE-09")
                    self.assertIn("Set solarwinds_manage_send_reason: false and run again.", row["why"])

    def test_no_read_after_deadline_or_retry_without_reason(self):
        self.error, self.apply = 400, False
        self.read_time, self.write_time = 59, 2
        with patch.object(sw, "UNMANAGE_ARGUMENT_NAMES", self.names):
            self.assertEqual(self.act(budget=60)[0]["code"], "SA-SWNODE-09")
        self.assertEqual(self.events.count(("read", 30)), 1)
        self.assertEqual(self.writes, [NEAR[2] + ["planned"]])
        self.assertEqual(self.act([PICK, "esx01"])[0]["code"], "SA-SWNODE-05")
        self.assertEqual([len(w) for w in self.writes], [5, 4])

    def test_error_readback_must_confirm_the_window(self):
        self.error, self.apply = 500, False
        self.nodes[1].update(UnManageFrom="2026-01-01T10:30:00Z", UnManageUntil=WRITE[2][2])
        with patch.object(sw, "UNMANAGE_ARGUMENT_NAMES", self.names):
            self.assertEqual(self.act()[0]["code"], "SA-SWNODE-09")
            self.assertEqual(self.writes, [WRITE[2] + ["planned"]])

    def test_clean_write_unconfirmed(self):
        self.apply = False
        for names in ((), self.names):
            with patch.object(sw, "UNMANAGE_ARGUMENT_NAMES", names):
                self.assertEqual(self.act()[0]["code"], "SA-SWNODE-06")
        self.assertEqual([len(w) for w in self.writes], [4, 5])


class VMware(unittest.TestCase):
    def setUp(self):
        self.cluster = NS(name="cluster1")
        self.hosts = []
        for short in ("esx01", "esx02", "esx03"):
            host = NS(name=short + ".example.mil", parent=self.cluster, vm=[], overallStatus="green",
                      runtime=NS(connectionState="connected", powerState="poweredOn", inMaintenanceMode=False))
            self.hosts.append(("vc01", host))
        self.cluster.host = [h for _, h in self.hosts]

    def act(self, names, action="enter", dry=False, cluster=""):
        return vm.perform(self.hosts, [("vc01", self.cluster)], names, cluster, action, "noAction", 30, dry)

    def test_resolution(self):
        self.assertIs(vm.resolve("ESX01", self.hosts)[1], self.cluster.host[0])
        self.assertIs(vm.resolve("ESX01.example.mil", self.hosts)[1], self.cluster.host[0])
        self.assertIsNone(vm.resolve("esx01", self.hosts * 2)[1])
        self.assertEqual(self.act(["missing"])[0]["code"], "SA-HOSTMM-02")

    def test_list_guard_and_dry_run(self):
        self.assertEqual(len(self.act([], "list", cluster="cluster1")), 3)
        with self.assertRaisesRegex(vm.Refused, "SA-HOSTMM-02"):
            self.act([], "list", cluster="missing")
        with self.assertRaisesRegex(vm.Refused, "SA-HOSTMM-06"):
            self.act([], cluster="cluster1")
        self.assertEqual(self.act(["esx01"], dry=True)[0]["result"], "would")
        self.assertFalse(any(h.runtime.inMaintenanceMode for h in self.cluster.host))

    def test_stop_and_continue(self):
        first, second = self.cluster.host[:2]
        first.runtime.connectionState = "disconnected"
        rows = self.act(["esx01", "esx02"])
        self.assertEqual([r["code"] for r in rows], ["SA-HOSTMM-03"] * 2)
        self.assertIn("stopped after esx01 failed", rows[1]["detail"])
        first.runtime.inMaintenanceMode = second.runtime.inMaintenanceMode = True
        rows = self.act(["esx01", "esx02"], "exit", True)
        self.assertEqual(rows[0]["code"], "SA-HOSTMM-07")
        self.assertEqual(rows[1]["result"], "would")

    def test_enter_preflight_needs_the_maintenance_privilege(self):
        """SA-HOSTMM-09: one host without Host.Config.Maintenance stops every entry, in the dry run as well."""
        esx02 = self.cluster.host[1]
        checked = []

        def privileged(center, h):
            checked.append(h.name)
            return h is not esx02
        for dry in (True, False):
            rows = vm.perform(self.hosts, [("vc01", self.cluster)], ["esx01", "esx02"], "", "enter", "noAction", 30, dry,
                              privileged=privileged)
            self.assertEqual([r["code"] for r in rows], ["SA-HOSTMM-09"] * 2)
            self.assertIn("not tried: the maintenance privilege is not verified on esx02", rows[0]["detail"])
            self.assertIn("maintenance privilege could not be verified on esx02.example.mil", rows[1]["detail"])
            self.assertFalse(any(h.runtime.inMaintenanceMode for h in self.cluster.host))
        self.assertIn("esx01.example.mil", checked)

    def test_exit_privilege_is_per_host_and_errors_count_as_missing(self):
        first, second, third = self.cluster.host
        first.runtime.inMaintenanceMode = second.runtime.inMaintenanceMode = True

        def privileged(center, h):
            if h is second:
                raise RuntimeError("NoPermission")
            if h is third:
                raise AssertionError("a host that would not change is not checked")
            return True
        rows = vm.perform(self.hosts, [("vc01", self.cluster)], ["esx01", "esx02", "esx03"], "", "exit", "noAction", 30, True,
                          privileged=privileged)
        self.assertEqual([r["result"] for r in rows], ["would", "failed", "unchanged"])
        self.assertEqual(rows[1]["code"], "SA-HOSTMM-09")

    def test_exit_needs_a_green_host(self):
        """1.148.5's health check: a host vCenter does not call green stays in maintenance (SA-HOSTMM-07)."""
        h = self.cluster.host[0]
        h.runtime.inMaintenanceMode, h.overallStatus = True, "yellow"
        row = self.act(["esx01"], "exit", True)[0]
        self.assertEqual(row["code"], "SA-HOSTMM-07")
        self.assertIn("overallStatus is yellow", row["detail"])
        h.overallStatus = "green"
        self.assertEqual(self.act(["esx01"], "exit", True)[0]["result"], "would")

    def test_entry_and_exit_tasks(self):
        h = self.cluster.host[0]
        task = NS(info=NS(state="success"))

        def enter(**kw):
            self.assertFalse(kw["evacuatePoweredOffVms"])
            h.runtime.inMaintenanceMode = True
            return task

        def leave(**kw):
            h.runtime.inMaintenanceMode = False
            return task

        h.EnterMaintenanceMode_Task = enter
        h.ExitMaintenanceMode_Task = leave
        self.assertEqual(self.act(["esx01"])[0]["result"], "done")
        self.assertEqual(self.act(["esx01"])[0]["result"], "unchanged")
        self.assertEqual(self.act(["esx01"], "exit")[0]["result"], "done")
        self.assertEqual(self.act(["esx01"], "exit")[0]["result"], "unchanged")
        h.EnterMaintenanceMode_Task = Mock(side_effect=RuntimeError("task fault"))
        self.assertEqual(self.act(["esx01"])[0]["code"], "SA-HOSTMM-05")

    def test_an_unknown_name_stops_every_enter(self):
        # review 1.150.0: a typo later in the list must not leave the hosts before it in maintenance mode
        h = self.cluster.host[0]
        h.EnterMaintenanceMode_Task = Mock(side_effect=AssertionError("entered"))
        rows = self.act(["esx01", "esx0x"])
        self.assertEqual([r["code"] for r in rows], ["SA-HOSTMM-02"] * 2)
        self.assertIn("esx0x is not a unique host", rows[0]["detail"])
        self.assertFalse(h.runtime.inMaintenanceMode)
        self.assertEqual(self.act(["esx0x", "esx01"], "exit", True)[1]["result"], "unchanged")   # exit goes on

    def test_running_vm_refused(self):
        self.cluster.host[0].vm = [NS(name="guest", runtime=NS(powerState="poweredOn"))]
        self.assertEqual(self.act(["esx01"])[0]["code"], "SA-HOSTMM-04")


class Survey(unittest.TestCase):
    def test_inputs(self):
        for hosts in ("a, B,,\n A\nb", ["a", " B ", "", "A"]):
            self.assertEqual(ops_action.host_names(hosts), ["a", "B"])

    def test_audit_line(self):
        record = dict(job="VMware - host maintenance mode", action="enter", duration="", dry_run=False,
                      by="operator1", job_id=42, reason="Planned maintenance")
        self.assertEqual(ops_action.audit(record, ["esx01", "esx02"]),
                         "AUDIT: VMware - host maintenance mode | by operator1 | AAP job 42 | enter | dry run: no"
                         " | hosts: esx01, esx02 | reason: Planned maintenance")

    def playbook(self, pb, extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("VMWARE_", "SOLARWINDS_MANAGE_"))}
        env.update(ANSIBLE_NOCOLOR="1", ANSIBLE_SHOW_CUSTOM_STATS="true")
        args = dict(extra, ansible_python_interpreter=sys.executable)
        command = [str(Path(sys.executable).with_name("ansible-playbook")), "-i", "localhost,", "--check",
                   "playbooks/" + pb + ".yml", "-e", json.dumps(args)]
        return subprocess.run(command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def test_refused_requests(self):
        for extra, code in (
                ({"sw_node_cluster": "cluster1"}, "SA-SWNODE-01"),
                ({"sw_node_hosts": "a,b", "sw_node_max_hosts": 1, "sw_node_reason": "planned"}, "SA-SWNODE-01"),
                ({"sw_node_cluster": "cluster1", "sw_node_reason": "planned"}, "SA-SWNODE-07")):
            run = self.playbook("solarwinds_node_manage", extra)
            self.assertNotEqual(run.returncode, 0)
            self.assertIn(code, run.stdout, run.stdout)
            self.assertNotIn("AUDIT:", run.stdout)

    def test_playbook_contract_without_credentials(self):
        # Exercise role discovery, module packaging, Check mode and artifact ordering on each core.
        for pb, prefix, title, action, code in (
                ("solarwinds_node_manage", "sw_node", "SolarWinds - unmanage / re-manage hosts", "unmanage 1h", "SA-SWNODE-08"),
                ("vmware_host_maintenance", "vmware_host_maint", "VMware - host maintenance mode", "enter", "SA-HOSTMM-08")):
            extra = {prefix + "_hosts": "a, B, A", prefix + "_reason": "planned", "awx_user_name": "operator1", "awx_job_id": 41}
            run = self.playbook(pb, extra)
            self.assertNotEqual(run.returncode, 0)
            audit = f"AUDIT: {title} | by operator1 | AAP job 41 | {action} | dry run: yes | hosts: a, B | reason: planned"
            self.assertGreaterEqual(run.stdout.count(audit), 2, run.stdout)
            self.assertIn(code, run.stdout)
            self.assertIn("host | node/state | result | why", run.stdout)
            self.assertIn("ops_action", run.stdout)


if __name__ == "__main__":
    unittest.main()
