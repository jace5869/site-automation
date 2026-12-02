#!/usr/bin/env python3
"""Operations job contracts. Runs without vCenter, SWIS or a container engine."""
import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock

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


class SolarWinds(unittest.TestCase):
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
                ("solarwinds_node_manage", "sw_node", "SolarWinds - unmanage / re-manage hosts", "unmanage 1h", "SA-SWNODE-02"),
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
