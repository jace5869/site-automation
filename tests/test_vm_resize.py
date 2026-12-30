#!/usr/bin/env python3
"""Offline resize tests. Use the SDK's real ConfigSpec and deterministic VM/task doubles."""
import datetime as dt
import json
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import ansible.module_utils as utils
import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles/vmware_vm"
utils.__path__.extend([str(ROOT / "plugins/module_utils"), str(ROLE / "module_utils")])
sys.path.insert(0, str(ROLE / "library"))
from ansible.module_utils import site_vm_resize as policy, site_vm_resize_live as live
from ansible.module_utils.site_vm_resize_change import Change
import site_vmware_resize as module

VC, VM, RUN = ["%s%s" % (x * 8, ("-" + x * 4) * 3 + "-" + x * 12) for x in "123"]
ROW = dict(vc_uuid=VC, vm_uuid=VM, run_id=RUN, new_cpu=4, new_memory_mb=8192)
REQ = dict(version=1, reason="Reduce unused capacity", restore_job=None, vms=[ROW])
AT = dt.datetime(2026, 12, 30, 8)
OPTIONS = dict(groups=[], protected=dict(aap_known=True, ids=["aap01"], names=["dc*"]), exclude=["excluded"],
               min_vcpus=2, min_mem_gb=2, min_vcpus_windows=2, min_mem_gb_windows=4, cap=10, db_timeout=1,
               shutdown_timeout=1, task_timeout=0, task_late_timeout=0, late_timeout=0, tools_timeout=0)


def report():
    return dict(vc_uuid=VC, vm_uuid=VM, vm_moref="vm-42", run_id=RUN, run_at=AT, next_step="back", limited=0,
                taken_back=0, windows=0, cpus_now=8, cpus_suggested=4, cpus_held=None, mem_gb_now=16,
                mem_gb_suggested=8, mem_gb_held=None)


def task(state="success"):
    return NS(_moId="task-42", info=NS(state=state, error=None, result=[NS(error=[])]))


class Runtime(NS):
    def __setattr__(self, field, value):
        if field == "powerState" and value != self.powerState:
            self.cfg.changeVersion = str(int(self.cfg.changeVersion) + 1)
        super().__setattr__(field, value)


class Machine:
    def __init__(self):
        self._moId, self.name = "vm-42", "app01"
        self.calls, self.specs, self.starts, self.configs = [], [], [], []
        self.resourcePool, self.snapshot, self.recentTask = None, None, []
        self.config = NS(name=self.name, instanceUuid=VM, changeVersion="100", version="vmx-19", annotation="",
                         hardware=NS(numCPU=8, memoryMB=16384, numCoresPerSocket=2, autoCoresPerSocket=False, device=[]),
                         template=False, ftInfo=None, extraConfig=[], vAppConfig=None, managedBy=None,
                         guestFullName="Linux", guestId="linuxGuest", cpuAllocation=NS(reservation=0, limit=-1),
                         memoryAllocation=NS(reservation=0, limit=-1), memoryReservationLockedToMax=False,
                         cpuHotAddEnabled=True, memoryHotAddEnabled=True, keyId=None,
                         hotPlugMemoryLimit=65536, hotPlugMemoryIncrementSize=2048)
        self.guest = NS(hostName="app01.corp.example.mil", ipAddress="192.0.2.10", net=[],
                        toolsRunningStatus="guestToolsRunning")
        self.os = NS(id="linuxGuest", supportedMaxCPUs=64, supportedMinMemMB=512, supportedMaxMemMB=65536,
                     numSupportedPhysicalSockets=32, numSupportedCoresPerSocket=16, supportsCpuHotAdd=True,
                     supportsMemoryHotAdd=True)
        browser = NS(QueryConfigOption=lambda *a: NS(guestOSDescriptor=[self.os]))
        host = NS(runtime=NS(connectionState="connected", inMaintenanceMode=False), parent=NS(environmentBrowser=browser))
        self.runtime = Runtime(cfg=self.config, host=host, connectionState="connected", powerState=policy.ON, question=None,
                          faultToleranceState="notConfigured", vmFailoverInProgress=False, paused=False,
                          snapshotInBackground=False, consolidationNeeded=False)
        self.content = NS(about=NS(instanceUuid=VC), searchIndex=NS(FindAllByUuid=lambda *a: [self]),
                          sessionManager=NS(currentSession=NS(key="session")),
                          authorizationManager=NS(HasPrivilegeOnEntity=lambda vm, s, rights: [True] * len(rights)),
                          vmCompatibilityChecker=NS(CheckVmConfig=lambda *a: task()))
        self.sessions = {VC: ("vc01.corp.example.mil", self.content)}

    def ShutdownGuest(self):
        self.calls.append("shutdown")
        self.runtime.powerState = policy.OFF

    def ReconfigVM_Task(self, spec):
        self.calls.append("change")
        self.specs.append(spec)
        if spec.changeVersion != self.config.changeVersion:
            return task("error")
        state = self.configs.pop(0) if self.configs else "success"
        if state == "success":
            hw = self.config.hardware
            hw.numCPU = spec.numCPUs or hw.numCPU
            hw.memoryMB = spec.memoryMB or hw.memoryMB
            self.config.changeVersion = str(int(self.config.changeVersion) + 1)
        return task(state)

    def PowerOnVM_Task(self):
        self.calls.append("start")
        state = self.starts.pop(0) if self.starts else "success"
        if state == "success":
            self.runtime.powerState = policy.ON
        elif state == "error":
            self.config.changeVersion = str(int(self.config.changeVersion) + 1)
        return task(state)


class Policy(unittest.TestCase):
    def setUp(self):
        self.vm = Machine()
        self.cfg = self.vm.config
        self.row = report()
        self.enterContext(patch.object(policy, "now", return_value=AT))
        self.enterContext(patch.object(live, "report_row", side_effect=lambda *a: self.row))

    def inspect(self, row=ROW, options=OPTIONS):
        return live.inspect(self.vm.sessions, options, REQ, row, {})[1]

    def test_strict_request(self):
        self.assertEqual(policy.request(json.dumps(REQ), 1), REQ)
        for obj in [dict(REQ, extra=True), dict(REQ, version=True), dict(REQ, reason="  x  "), dict(REQ, vms=[]),
                    dict(REQ, reason="a\nreason"), dict(REQ, reason="{{ edit }}"), dict(REQ, reason="a" * 201),
                    dict(REQ, restore_job=True), dict(REQ, vms=[ROW, ROW])]:
            with self.assertRaises(policy.Refused):
                policy.request(json.dumps(obj), 10)
        for bad in (dict(new_cpu=True), dict(new_memory_mb=2.2), dict(extra=1), dict(vc_uuid="vc:app01"),
                    dict(vm_uuid="app01"), dict(run_id=""), dict(new_cpu=0)):
            with self.assertRaises(policy.Refused):
                policy.request(json.dumps(dict(REQ, vms=[dict(ROW, **bad)])), 10)
        with self.assertRaises(policy.Refused):
            policy.request(json.dumps(REQ).replace('"new_cpu":', '"new_cpu": 1, "new_cpu":'), 1)
        with self.assertRaisesRegex(policy.Refused, "RESIZE-02"):
            policy.request(json.dumps(dict(REQ, vms=[ROW, dict(ROW, vm_uuid=VC)])), 1)

    def test_report_and_age(self):
        self.row["run_at"] = AT - dt.timedelta(hours=36)
        self.assertEqual(self.inspect()["run_at"], "2026-12-28T21:00:00+01:00")
        for diff in [dict(next_step=x) for x in ("held", "none", "check", "wait")] + [
                dict(run_at=AT + dt.timedelta(seconds=1)), dict(run_at=AT - dt.timedelta(hours=36, seconds=1)),
                dict(vm_uuid=VC), dict(vc_uuid=RUN), dict(run_id=VM), dict(vm_moref="vm-9"),
                dict(cpus_now=10), dict(mem_gb_now=15), dict(cpus_held=4), dict(limited=1), dict(taken_back=1)]:
            self.row = dict(report(), **diff)
            with self.assertRaises(policy.Refused, msg=diff):
                self.inspect()

    def test_direction_limits_and_windows(self):
        for diff in (dict(new_cpu=2), dict(new_cpu=6, new_memory_mb=7168), dict(new_cpu=10),
                     dict(new_memory_mb=32768), dict(new_cpu=5), dict(new_memory_mb=8196)):
            with self.assertRaises(policy.Refused, msg=diff):
                self.inspect(dict(ROW, **diff))
        self.assertEqual(self.inspect()["mode"], "shutdown")
        self.row.update(next_step="add", cpus_suggested=12, mem_gb_suggested=20)
        self.assertEqual(self.inspect(dict(ROW, new_cpu=16, new_memory_mb=32768))["mode"], "live")
        for cpu, mem in [(18, 16384), (8, 33792)]:
            with self.assertRaises(policy.Refused):
                self.inspect(dict(ROW, new_cpu=cpu, new_memory_mb=mem))
        self.row.update(next_step="back", windows=1, mem_gb_now=4, mem_gb_suggested=2)
        self.cfg.hardware.memoryMB = 4096
        with self.assertRaisesRegex(policy.Refused, "RESIZE-07"):
            self.inspect(dict(ROW, new_memory_mb=2048))

    def test_restore(self):
        saved = {policy.key(ROW): dict(outcome="changed", final_cpu=8, final_memory_mb=16384, old_cpu=1, old_memory_mb=2048)}
        args = (dict(REQ, restore_job=42), dict(ROW, new_cpu=1, new_memory_mb=2048), None, saved)
        self.assertEqual(policy.targets(*args, (8, 16384), OPTIONS, True)[0], "restore")
        with self.assertRaises(policy.Refused):
            policy.targets(*args, (7, 16384), OPTIONS, True)
        with self.assertRaisesRegex(policy.Refused, "RESIZE-07"):
            policy.targets(args[0], dict(ROW, new_memory_mb=1024), None, saved, (8, 16384), OPTIONS, True)

    def test_topology_limits_ft_and_protection(self):
        for attr, value in (("ftInfo", True), ("template", True), ("cpuAllocation", NS(reservation=1, limit=-1)),
                            ("cpuAllocation", NS(reservation=0, limit=4000)), ("memoryReservationLockedToMax", True),
                            ("memoryAllocation", NS(reservation=9000, limit=-1)), ("memoryAllocation", NS(reservation=0, limit=4000)),
                            ("extraConfig", [NS(key="numa.nodeAffinity")]), ("managedBy", True),
                            ("name", "DC01"), ("name", "vCLS-agent"), ("name", "VCSA01"), ("name", "excluded")):
            with patch.object(self.cfg, attr, value), self.assertRaises(policy.Refused, msg=attr):
                self.inspect()
        for attr, value in (("question", True), ("powerState", "suspended"), ("consolidationNeeded", True),
                            ("faultToleranceState", "running"), ("connectionState", "inaccessible")):
            with patch.object(self.vm.runtime, attr, value), self.assertRaises(policy.Refused, msg=attr):
                self.inspect()
        self.vm.guest.hostName = "aap01.corp.example.mil"
        with self.assertRaisesRegex(policy.Refused, "RESIZE-09"):
            self.inspect()

    def test_warnings_and_partners(self):
        self.cfg.keyId = self.vm.snapshot = True
        self.assertEqual(len(self.inspect()["warnings"]), 3)
        self.assertIn(policy.UNKNOWN_PARTNERS, self.inspect()["warnings"])
        groups = [["app01", "app02"], [VM, "app03"]]
        a = self.inspect(options=dict(OPTIONS, groups=groups))
        self.assertEqual(a["partner_groups"], [1, 2])
        with self.assertRaisesRegex(policy.Refused, "RESIZE-10"):
            policy.partners([a, dict(partner_groups=[2])], groups)

    def test_hot_add_and_offline(self):
        def mode(cpu, mem):
            return policy.mode(self.cfg, self.vm.runtime.powerState, cpu, mem, self.vm.os)[0]
        self.assertEqual(mode(10, 18432), "live")
        self.assertEqual(mode(10, 17408), "shutdown")
        self.assertEqual(mode(10, 67584), "shutdown")
        self.vm.os.supportsCpuHotAdd = False
        self.assertEqual(mode(10, 18432), "shutdown")
        self.vm.runtime.powerState = policy.OFF
        self.assertEqual(self.inspect()["mode"], "offline")

    def test_ambiguity_privileges_and_capacity(self):
        with patch.object(self.vm.content.searchIndex, "FindAllByUuid", return_value=[self.vm] * 2), self.assertRaises(policy.Refused):
            self.inspect()
        with patch.object(self.vm.content.authorizationManager, "HasPrivilegeOnEntity", return_value=[]), self.assertRaises(policy.Refused):
            self.inspect()
        self.vm.os.supportedMaxCPUs = 2
        with self.assertRaises(policy.Refused):
            self.inspect()

    def test_check_does_not_publish_partial_reads(self):
        with patch.object(self.vm.content.vmCompatibilityChecker, "CheckVmConfig", return_value=task("error")), \
                self.assertRaisesRegex(policy.Refused, "RESIZE-21"):
            live.plan_rows(self.vm.sessions, OPTIONS, REQ, {})
        with patch.object(live, "report_row", side_effect=[report(), policy.Refused(22, "Read failed")]), \
                self.assertRaisesRegex(policy.Refused, "RESIZE-22"):
            live.plan_rows(self.vm.sessions, OPTIONS, dict(REQ, vms=[ROW, dict(ROW, vm_uuid=VC)]), {})

    def test_numa_autosize(self):
        self.cfg.extraConfig = [NS(key="numa.autosize.vcpu.maxPerVirtualNode")]
        self.inspect()
        for key in ("numa.autosizeOverride", "numa.nodeAffinity", "sched.mem.affinity"):
            with patch.object(self.cfg, "extraConfig", self.cfg.extraConfig + [NS(key=key)]), self.assertRaisesRegex(
                    policy.Refused, "RESIZE-16"):
                self.inspect()

    def test_appliance_notes(self):
        self.cfg.annotation = "Backed up through vCenter. VMware tools for this appliance."
        self.inspect()
        for attr, value in (("annotation", "Runs VMware vCenter Server Appliance."),
                            ("annotation", "Managed by vSphere Cluster Service."),
                            ("guestFullName", "VMware vCenter"), ("vAppConfig", NS(product=[NS(name="VCSA")]))):
            with patch.object(self.cfg, attr, value), self.assertRaisesRegex(policy.Refused, "RESIZE-09"):
                self.inspect()

    def test_privilege_literals_and_no_hard_stop(self):
        src = "\n".join(f.read_text() for f in (ROLE / "module_utils").glob("site_vm_resize*.py"))
        src += (ROLE / "library/site_vmware_resize.py").read_text()
        for right in ("VirtualMachine.Interact.PowerOff", "VirtualMachine.Interact.PowerOn"):
            self.assertIn('"' + right + '"', src)
        self.assertNotRegex(src, "PowerOffVM|ResetVM")

    def test_approval_sentences(self):
        row = dict(self.inspect(), warnings=[], old_memory_mb=32768, new_memory_mb=32768)

        def text(**kwargs):
            plan = dict(reason="Capacity", vms=[dict(row, **kwargs)], refused=[])
            return policy.summary(plan)["items"][0]["what"]

        self.assertEqual(text(), "8 → 4 vCPU, memory stays 32 GB. The VM is shut down and started again.")
        self.assertEqual(text(new_cpu=8, new_memory_mb=16896, mode="offline"),
                         "CPU stays at 8 vCPU, memory 32 → 16.5 GB. The VM stays off.")
        self.assertEqual(text(new_cpu=10, new_memory_mb=40960, mode="live"),
                         "8 → 10 vCPU, memory 32 → 40 GB. The VM stays on.")

    def apply(self, approved, **options):
        p = dict(OPTIONS, plan=dict(vms=[approved]), batch=dict(results=[], stopped=False), phase="apply",
                 job_id="8103", workflow_id="8100")
        p.update(options)

        def evidence(_):
            self.assertNotIn("shutdown", self.vm.calls)
            return REQ, {}

        with patch.object(module, "evidence", side_effect=evidence), patch.object(module, "centers") as centers:
            centers.return_value.__enter__.return_value = self.vm.sessions
            return module.apply(p, False, lambda: False)

    def test_approved_plan_survives_replaced_report_and_new_floors(self):
        plan = self.inspect()
        with patch.object(live, "report_row", side_effect=AssertionError) as db, \
                patch.object(live, "targets", side_effect=AssertionError):
            self.apply(plan, phase="preflight", min_vcpus=8)
            self.assertEqual(self.apply(plan, min_vcpus=8)["result"]["outcome"], "changed")
            db.assert_not_called()

    def test_only_live_facts_before_shutdown(self):
        plan = self.inspect()
        self.cfg.changeVersion = "150"
        self.vm.snapshot = True
        self.cfg.name = "renamed"
        plan["run_at"] = "earlier"
        with patch.object(self.vm.content.vmCompatibilityChecker, "CheckVmConfig", return_value=task()) as place, \
                patch.object(self.vm.content.authorizationManager, "HasPrivilegeOnEntity", return_value=[True] * 4) as rights:
            result = self.apply(plan)["result"]
        self.assertEqual(result["outcome"], "changed")
        self.assertEqual(self.vm.specs[0].changeVersion, "151")
        self.assertEqual(place.call_count, 1)
        self.assertIsNone(place.call_args.args[0].changeVersion)
        self.assertEqual(rights.call_count, 1)

    def test_apply_rechecks_approved_facts_and_live_refusals(self):
        plan = self.inspect()
        for field in ("cpu_reservation", "cpu_limit", "memory_reservation", "memory_limit"):
            self.assertIn(field, plan)
        for obj, attr, value in [(self.cfg, "cpuHotAddEnabled", False), (self.cfg, "memoryHotAddEnabled", False),
                                 (self.cfg.memoryAllocation, "limit", 32768), (self.cfg.memoryAllocation, "reservation", 512),
                                 (self.cfg, "ftInfo", True), (self.cfg, "template", True), (self.cfg, "name", "dc01"),
                                 (self.vm, "_moId", "vm-43"), (self.cfg.hardware, "numCoresPerSocket", 1)]:
            with patch.object(obj, attr, value):
                self.assertEqual(self.apply(plan)["result"]["outcome"], "skipped", attr)
        self.assertFalse(self.vm.calls)

    def test_shutdown_failure_stops_batch(self):
        row = self.inspect()
        with patch.object(self.vm, "ShutdownGuest", side_effect=ConnectionError):
            batch = self.apply(row, plan=dict(vms=[row, dict(row, vm_uuid=VC)]))["batch"]
        self.assertTrue(batch["stopped"])
        self.assertEqual([r["outcome"] for r in batch["results"]], ["failed", "not_attempted"])


class Changes(unittest.TestCase):
    def setUp(self):
        self.vm = Machine()
        self.row = dict(ROW, name=self.vm.name, vcenter="vc01", moid=self.vm._moId, power=policy.ON, old_cpu=8,
                        old_memory_mb=16384, partner_groups=[], mode="shutdown", change_version="100",
                        auto_cores_per_socket=False, cores_per_socket=2)
        self.stopped = False

    def execute(self, preview=False):
        return Change(self.row, OPTIONS, lambda: self.vm, lambda: self.stopped).run(preview)

    def test_preview_and_drift(self):
        self.assertEqual(self.execute(True)["outcome"], "unchanged")
        self.vm.config.hardware.numCPU = 10
        self.assertEqual(self.execute()["outcome"], "skipped")
        self.assertFalse(self.vm.calls)

    def test_offline(self):
        self.row.update(mode="offline", power=policy.OFF)
        self.vm.runtime.powerState = policy.OFF
        self.assertEqual(self.execute()["outcome"], "changed")
        self.assertEqual(self.vm.calls, ["change"])
        self.assertEqual(self.vm.runtime.powerState, policy.OFF)

    def test_live(self):
        self.row.update(mode="live", new_cpu=10, new_memory_mb=16384)
        self.assertEqual(self.execute()["final_cpu"], 10)
        self.assertEqual(self.vm.calls, ["change"])
        self.assertIsNone(self.vm.specs[0].memoryMB)
        self.assertEqual(self.vm.specs[0].changeVersion, "100")

    def test_failed_live_never_escalates(self):
        self.row.update(mode="live", new_cpu=10, new_memory_mb=16384)
        self.vm.configs = ["error"]
        self.assertEqual(self.execute()["outcome"], "failed")
        self.assertEqual(self.vm.calls, ["change"])

    def test_shutdown_and_verify(self):
        r = self.execute()
        self.assertEqual((r["outcome"], r["final_cpu"], r["final_memory_mb"]), ("changed", 4, 8192))
        self.assertEqual(self.vm.calls, ["shutdown", "change", "start"])

    def test_tools_missing(self):
        self.vm.guest.toolsRunningStatus = "guestToolsNotRunning"
        self.assertEqual(self.execute()["outcome"], "skipped")
        self.assertFalse(self.vm.calls)

    def test_shutdown_refused(self):
        with patch.object(self.vm, "ShutdownGuest", side_effect=RuntimeError):
            self.assertEqual(self.execute()["code"], "SA-RESIZE-32")
        self.assertFalse(self.vm.calls)

    def test_shutdown_timeout(self):
        with patch.dict(OPTIONS, shutdown_timeout=0), patch.object(self.vm, "ShutdownGuest"):
            result = self.execute()
            self.assertEqual((result["code"], result["outcome"]), ("SA-RESIZE-33", "failed"))
            self.assertIn("may still switch off later", result["why"])
            self.assertIn("started by hand", result["why"])
        self.assertFalse(self.vm.calls)

    def test_late_shutdown(self):
        # The first poll reports off, but that SOAP read returned after the deadline.
        with patch.dict(OPTIONS, shutdown_timeout=0):
            result = self.execute()
        self.assertEqual(result["outcome"], "failed")
        self.assertIn("late", result["why"])
        self.assertEqual(self.vm.calls, ["shutdown", "start"])

    def test_drift_after_shutdown(self):
        shutdown = self.vm.ShutdownGuest
        def drift():
            shutdown()
            self.vm.config.hardware.numCoresPerSocket = 1
        with patch.object(self.vm, "ShutdownGuest", drift):
            self.assertEqual(self.execute()["outcome"], "failed")
        self.assertEqual(self.vm.calls, ["shutdown", "start"])

    def test_cancel_and_exception_after_shutdown(self):
        shutdown = self.vm.ShutdownGuest
        def cancel():
            shutdown()
            self.stopped = True
        with patch.object(self.vm, "ShutdownGuest", cancel):
            self.assertEqual(self.execute()["outcome"], "failed")
        self.assertEqual(self.vm.calls, ["shutdown", "start"])
        self.stopped = False
        with patch.object(self.vm, "ReconfigVM_Task", side_effect=RuntimeError):
            self.assertEqual(self.execute()["outcome"], "failed")
        self.assertEqual(self.vm.calls[-1], "start")

    def test_lost_session_reconnects_to_restart(self):
        class Lost(Machine):
            def ShutdownGuest(self):
                super().ShutdownGuest()
                self.runtime = None

            def __getattribute__(self, field):
                obj = super().__getattribute__(field)
                if field == "runtime" and obj is None:
                    raise ConnectionError
                return obj

        lost = Lost()
        self.vm.runtime.powerState = policy.OFF
        run = Change(self.row, OPTIONS, lambda: lost, lambda: False, lambda: self.vm)
        self.assertEqual(run.run()["outcome"], "changed")
        self.assertEqual(self.vm.calls, ["change", "start"])

    def test_retry_logins_and_reads_while_restart_owed(self):
        clock = [0]

        def sleep(seconds):
            clock[0] += seconds

        class Lost(Machine):
            @property
            def runtime(self):
                raise ConnectionError

            @runtime.setter
            def runtime(self, value):
                pass

        def disconnect():
            self.vm.calls.append("shutdown")
            self.vm.runtime.powerState = policy.OFF
            run.vm = Lost()

        reconnect = Mock(side_effect=[ConnectionError, Lost(), ConnectionError, self.vm])
        run = Change(self.row, dict(OPTIONS, shutdown_timeout=5, late_timeout=50), lambda: self.vm, lambda: False, reconnect)
        with patch.object(self.vm, "ShutdownGuest", disconnect), patch("time.monotonic", lambda: clock[0]), \
                patch("time.sleep", sleep):
            result = run.run()
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(reconnect.call_count, 4)
        self.assertEqual(clock[0], 30)
        self.assertEqual(self.vm.calls, ["shutdown", "start"])

    def test_follow_power_on_task_across_logins(self):
        class StartTask:
            def __init__(self, moid, stub):
                self._moId, self.stub = moid, stub

            @property
            def info(self):
                if self.stub == "expired":
                    raise ConnectionError
                return task().info if self._moId == "task-42" else task("error").info

        def start():
            self.vm.calls.append("start")
            return StartTask("task-42", "expired")

        resumed = Machine()
        resumed.config.hardware.numCPU, resumed.config.hardware.memoryMB = 4, 8192
        resumed._stub = "new session"
        reconnect = Mock(side_effect=[ConnectionError, resumed])
        run = Change(self.row, dict(OPTIONS, task_late_timeout=120), lambda: self.vm, lambda: False, reconnect)
        with patch.object(self.vm, "PowerOnVM_Task", start), patch("time.sleep") as sleep:
            self.assertEqual(run.run()["outcome"], "changed")
        sleep.assert_called_once_with(10)
        self.assertEqual(self.vm.calls + resumed.calls, ["shutdown", "change", "start"])

    def test_recheck_tasks_before_second_start(self):
        self.vm.starts = ["error"]
        reconfigure = self.vm.ReconfigVM_Task

        def change(spec):
            result = reconfigure(spec)
            if len(self.vm.specs) == 2:
                self.vm.recentTask = [task("queued")]
            return result

        with patch.object(self.vm, "ReconfigVM_Task", change):
            self.assertEqual(self.execute()["outcome"], "failed")
        self.assertEqual(self.vm.calls, ["shutdown", "change", "start", "change"])

    def test_no_second_start_with_active_task(self):
        def start():
            self.vm.calls.append("start")
            self.vm.recentTask = [task("running")]
            raise ConnectionError
        with patch.object(self.vm, "PowerOnVM_Task", start):
            self.assertEqual(self.execute()["outcome"], "failed")
        self.assertEqual(self.vm.calls, ["shutdown", "change", "start"])

    def test_drift_before_rollback(self):
        def blocked():
            self.vm.config.hardware.numCPU = 6
            return task("error")
        with patch.object(self.vm, "PowerOnVM_Task", side_effect=blocked):
            self.assertEqual(self.execute()["outcome"], "failed")
        self.assertEqual(len(self.vm.specs), 1)

    def test_reconfigure_fails(self):
        self.vm.configs = ["error"]
        result = self.execute()
        self.assertEqual((result["outcome"], result["final_cpu"]), ("failed", 8))
        self.assertEqual(self.vm.calls, ["shutdown", "change", "start"])

    def test_power_on_fails_once(self):
        self.vm.starts = ["error", "success"]
        result = self.execute()
        self.assertEqual((result["outcome"], result["final_cpu"]), ("put_back", 8))
        self.assertEqual(self.vm.calls, ["shutdown", "change", "start", "change", "start"])
        self.assertEqual(self.vm.specs[-1].changeVersion, "103")

    def test_failed_rollback_still_starts(self):
        self.vm.starts, self.vm.configs = ["error"], ["success", "error"]
        self.assertEqual(self.execute()["outcome"], "failed")
        self.assertEqual(self.vm.calls, ["shutdown", "change", "start", "change", "start"])

    def test_restart_fails_twice(self):
        self.vm.starts = ["error", "error"]
        self.assertEqual(self.execute()["outcome"], "failed")
        self.assertEqual(self.vm.calls.count("start"), 2)

    def test_tools_never_return(self):
        with patch.object(Change, "tools", side_effect=[True, False]):
            self.assertEqual(self.execute()["code"], "SA-RESIZE-37")
        self.assertEqual(self.vm.calls, ["shutdown", "change", "start"])
        self.assertEqual(self.vm.runtime.powerState, policy.ON)

    def test_timeout_defaults_and_separate_task_window(self):
        defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
        self.assertEqual([defaults["vm_resize_" + k + "_timeout"] for k in ("shutdown", "late", "task_late")],
                         [900, 1800, 120])
        change = Change(self.row, dict(OPTIONS, task_late_timeout=120, late_timeout=1800), None, None)
        self.enterContext(patch("time.monotonic", return_value=0))
        with patch("ansible.module_utils.site_vm_resize_change.wait_for", return_value=False) as wait, \
                self.assertRaisesRegex(policy.Refused, "RESIZE-29"):
            change.task(task("running"))
        self.assertEqual(wait.call_args.args[1], 120)

    def test_unresolved_task(self):
        self.vm.configs = ["running"]
        result = self.execute()
        self.assertEqual(result["code"], "SA-RESIZE-29")
        self.assertIsNone(result["final_cpu"])
        self.assertEqual(self.vm.calls, ["shutdown", "change"])

    def test_lost_session_and_remaining_vms(self):
        p = dict(OPTIONS, plan=dict(vms=[self.row, dict(self.row, vm_uuid=RUN)]),
                 batch=dict(results=[], stopped=False), phase="apply")
        with patch.object(module, "evidence", return_value=(REQ, {})), patch.object(module, "centers") as c:
            c.return_value.__enter__.side_effect = ConnectionError
            result = module.apply(p, False, lambda: False)["batch"]
        self.assertTrue(result["stopped"])
        self.assertEqual([r["outcome"] for r in result["results"]], ["failed", "not_attempted"])


if __name__ == "__main__":
    unittest.main()
