#!/usr/bin/env python3
"""Real localhost playbooks, with only the external services replaced in the module process."""
from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_vm_resize import AT, Machine, OPTIONS, REQ, ROOT, ROW, VC, VM, live, policy, report
from ansible.module_utils import basic, site_vm_resize_gate as gate
import site_vmware_resize as module


WORKFLOW = "VM - resize (approved)"


def records(artifacts, req):
    nodes = [dict(id=i, identifier=k, workflow_job=8100, job=8100 + i, unified_job_template=i + 10,
                  success_nodes=[i + 1] if i < 3 else []) for i, k in enumerate(("check", "approve", "apply"), 1)]
    api = {"workflow_jobs/8100/": dict(id=8100, organization=1, workflow_job_template=55, status="running",
                                      summary_fields=dict(workflow_job_template=dict(id=55, name=WORKFLOW)),
                                      extra_vars=json.dumps(dict(vm_resize_request=json.dumps(req), portal_requested_by="operator"))),
           "workflow_jobs/8100/workflow_nodes/?page_size=200": dict(results=nodes, next=None),
           "workflow_approvals/8102/": dict(id=8102, type="workflow_approval", status="successful", timed_out=False)}
    for i, step in [(1, "check"), (3, "apply")]:
        api["jobs/%s/" % (8100 + i)] = dict(id=8100 + i, job_template=i + 10, job_type="run",
            project=9, organization=1, extra_vars="{}", launch_type="workflow", status="successful" if i == 1 else "running",
            playbook="playbooks/vm_resize_%s.yml" % step, artifacts=artifacts if i == 1 else {})
    return api


class Controller:
    def __init__(self, data):
        self.data = data

    def call(self, method, path):
        assert method == "GET"
        return (200, self.data[path]) if path in self.data else (404, {})


class Gate(unittest.TestCase):
    def setUp(self):
        vm = Machine()
        with patch.object(live, "report_row", return_value=report()), patch.object(policy, "now", return_value=AT):
            row = live.inspect(vm.sessions, OPTIONS, REQ, ROW, {})[1]
        self.plan = dict(version=1, workflow_job="8100", check_job="8101", requested_by="operator", reason=REQ["reason"],
                         when="now_after_approval", created_at=policy.stamp(AT), restore_job=None, vms=[row], refused=[])
        artifacts = dict(vm_resize_plan_workflow="8100", vm_resize_plan=deepcopy(self.plan),
                         site_approval_summary=policy.summary(self.plan))
        self.data = records(artifacts, REQ)
        self.api = Controller(self.data)
        self.nodes = self.data["workflow_jobs/8100/workflow_nodes/?page_size=200"]["results"]

    def verify(self, wf=8100, job=8103):
        return gate.verify(self.api, wf, job, WORKFLOW, 10, self.plan)

    def test_module_entry_points(self):
        opts = dict(OPTIONS, workflow_name=WORKFLOW, workflow_id="8100", job_id="8101", validate_certs="true",
                    shutdown_timeout="1", late_timeout="1", task_late_timeout="1", task_timeout="1", tools_timeout="1")
        vm = Machine()
        self.enterContext(patch.object(module, "centers")).return_value.__enter__.return_value = vm.sessions
        self.enterContext(patch.object(policy, "now", return_value=AT))
        self.enterContext(patch.object(module, "now", return_value=AT))
        db = self.enterContext(patch.object(live, "report_row", return_value=report()))
        self.enterContext(patch.object(gate, "controller", return_value=self.api))
        self.enterContext(patch.object(module.signal, "signal"))

        def call(phase, **args):
            payload = dict(ANSIBLE_MODULE_ARGS=dict(phase=phase, options=opts, **args))
            out = io.StringIO()
            with patch.object(basic, "_ANSIBLE_ARGS", json.dumps(payload).encode()), \
                    patch.object(basic, "_ANSIBLE_PROFILE", "legacy", create=True), redirect_stdout(out), \
                    self.assertRaises(SystemExit) as exc:
                module.main()
            self.assertEqual(exc.exception.code, 0, out.getvalue())
            return json.loads(out.getvalue())

        self.assertEqual(call("check")["plan"], self.plan)
        db.side_effect = AssertionError
        opts["job_id"] = "8103"
        batch = call("preflight", plan=self.plan)["batch"]
        self.assertTrue(call("apply", expected_key=VC + ":" + VM, plan=self.plan, batch=deepcopy(batch), _ansible_check_mode=True)["changed"])
        self.assertEqual(vm.calls, [])
        self.assertEqual(call("apply", expected_key=VC + ":" + VM, plan=self.plan, batch=batch)["result"]["outcome"], "changed")
        self.assertEqual(vm.calls, ["shutdown", "change", "start"])

    def test_exact_gate(self):
        self.assertEqual(self.verify()[0], REQ)

    def test_standalone_and_other_workflow(self):
        for wf, job in [("", 8103), (8100, 0), (8100, 9999)]:
            with self.assertRaises(policy.Refused):
                self.verify(wf, job)
        self.data["workflow_jobs/8100/"]["workflow_job_template"] = 56
        with self.assertRaises(policy.Refused):
            self.verify()

    def test_workflow_name_from_run_or_template(self):
        run = self.data["workflow_jobs/8100/"]
        run["workflow_job_template"] = 91
        run["summary_fields"] = dict(workflow_job_template=dict(name=WORKFLOW))
        self.assertEqual(self.verify()[0], REQ)
        run["summary_fields"]["workflow_job_template"]["name"] = "Other"
        with self.assertRaisesRegex(policy.Refused, "RESIZE-17"):
            self.verify()
        del run["summary_fields"]
        self.data["workflow_job_templates/91/"] = dict(id=91, name=WORKFLOW)
        self.assertEqual(self.verify()[0], REQ)
        self.data["workflow_job_templates/91/"]["name"] = "Other"
        with self.assertRaisesRegex(policy.Refused, "RESIZE-17"):
            self.verify()

    def test_denied_expired_and_disconnected(self):
        for diff in (dict(status="failed"), dict(timed_out=True), dict(status="pending")):
            with patch.dict(self.data["workflow_approvals/8102/"], diff), self.assertRaises(policy.Refused):
                self.verify()
        for node in self.nodes[:2]:
            with patch.dict(node, success_nodes=[]), self.assertRaises(policy.Refused):
                self.verify()

    def test_organization_and_execution_id(self):
        for path in ("workflow_jobs/8100/", "jobs/8101/", "jobs/8103/"):
            for value in (None, 2):
                with patch.dict(self.data[path], organization=value), self.assertRaisesRegex(policy.Refused, "RESIZE-17"):
                    self.verify()
        with patch.dict(os.environ, JOB_ID="8101"), self.assertRaisesRegex(policy.Refused, "RESIZE-17"):
            self.verify()
        with patch.dict(os.environ, JOB_ID="8103"):
            self.verify()

    def test_reserved_job_vars(self):
        for name in ("_resize_step", "_resize", "_vm_prot", "_vm_prot_refuse"):
            with patch.dict(self.data["jobs/8103/"], extra_vars=json.dumps({name: {}})), self.assertRaisesRegex(
                    policy.Refused, "RESIZE-20"):
                self.verify()

    def test_check_reads_raw_survey(self):
        p = dict(OPTIONS, workflow_id="8100", job_id="8101", workflow_name=WORKFLOW, cap=10)
        run = self.data["workflow_jobs/8100/"]
        with patch.object(gate, "controller", return_value=self.api):
            self.assertEqual(gate.evidence(p, survey=True), (REQ, {}, "operator"))
            for diff in (dict(portal_requested_by="{{ lookup('env', 'HOME') }}"), dict(vm_resize_request="{{ survey }}"),
                         dict(vm_resize_request=json.dumps(dict(REQ, reason="{{ lookup('env', 'HOME') }}")))):
                raw = dict(portal_requested_by="operator", vm_resize_request=json.dumps(REQ))
                raw.update(diff)
                with patch.dict(run, extra_vars=json.dumps(raw)), self.assertRaisesRegex(policy.Refused, "RESIZE-01"):
                    module.check(p, False)
        text = (ROOT / "roles/vmware_vm/tasks/resize_check.yml").read_text()
        self.assertNotIn("vm_resize_request", text)
        self.assertNotIn("portal_requested_by", text)

    def test_job_variables_as_typed(self):
        comments = (ROOT / "aap/extra_vars/vm_resize_apply.yml").read_text()
        for text in ("", "---", comments, "---\nvmware_validate_certs: true\n", "{}"):
            for job in ("jobs/8101/", "jobs/8103/"):
                with patch.dict(self.data[job], extra_vars=text):
                    self.assertEqual(self.verify()[0], REQ)
        for text in ("_resize_step: {}", "- a", "a: [", "a: 1\n_vm_prot: {}"):
            with patch.dict(self.data["jobs/8103/"], extra_vars=text), self.assertRaisesRegex(policy.Refused, "RESIZE-20"):
                self.verify()

    def test_restore_stays_in_organization_and_project(self):
        job = self.data["jobs/8103/"]
        row = dict(self.plan["vms"][0], final_cpu=4, final_memory_mb=8192, outcome="changed")
        job.update(status="successful", artifacts=dict(vm_resize_result=dict(
            version=1, workflow_job="8100", apply_job="8103", results=[row])))
        p = dict(workflow_name=WORKFLOW, job_id="8201")
        for diff in (dict(organization=2, project=9), dict(organization=1, project=8), dict(organization=None, project=9)):
            self.data["jobs/8201/"] = diff
            with self.assertRaisesRegex(policy.Refused, "RESIZE-03.*another"):
                gate.history(self.api, dict(REQ, restore_job=8103), p)

    def test_no_result_or_nested_restore(self):
        req = dict(REQ, restore_job=8103)
        with self.assertRaisesRegex(policy.Refused, "RESIZE-03.*no saved"):
            gate.history(self.api, req, dict(workflow_name=WORKFLOW, job_id="8101"))
        result = dict(version=1, workflow_job="8100", apply_job="8103", results=[])
        job = self.data["jobs/8103/"]
        job.update(status="successful", artifacts=dict(vm_resize_result=result))
        self.data["jobs/8101/"]["artifacts"]["vm_resize_plan"]["restore_job"] = 7003
        self.data["workflow_jobs/8100/"]["extra_vars"] = dict(vm_resize_request=json.dumps(dict(REQ, restore_job=7003)))
        with self.assertRaisesRegex(policy.Refused, "RESIZE-03"):
            gate.history(self.api, req, dict(workflow_name=WORKFLOW, job_id="8101"))

    def test_wrong_job_or_replay(self):
        for path, diff in [("jobs/8101/", dict(status="failed")), ("jobs/8101/", dict(id=8301)),
                           ("jobs/8103/", dict(status="successful")), ("jobs/8103/", dict(launch_type="manual")),
                           ("jobs/8103/", dict(playbook="playbooks/vm_resize_check.yml"))]:
            with patch.dict(self.data[path], diff), self.assertRaises(policy.Refused):
                self.verify()

    def test_altered_plan_and_original_input(self):
        self.plan["vms"][0]["new_cpu"] = 6
        with self.assertRaisesRegex(policy.Refused, "RESIZE-20"):
            self.verify()
        artifacts = self.data["jobs/8101/"]["artifacts"]
        artifacts.update(vm_resize_plan=self.plan, site_approval_summary=policy.summary(self.plan))
        with self.assertRaisesRegex(policy.Refused, "RESIZE-20"):
            self.verify()

    def test_restore_from_verified_apply(self):
        job = self.data["jobs/8103/"]
        row = dict(self.plan["vms"][0], final_cpu=4, final_memory_mb=8192, outcome="changed")
        job.update(status="failed", artifacts=dict(vm_resize_result=dict(
            version=1, workflow_job="8100", apply_job="8103", results=[row])))
        req = dict(REQ, restore_job=8103)
        self.assertEqual(gate.history(self.api, req, dict(workflow_name=WORKFLOW, job_id="8101"))[(VC, VM)]["old_cpu"], 8)
        del row["moid"]
        saved = gate.history(self.api, req, dict(workflow_name=WORKFLOW, job_id="8101"))
        self.assertEqual(saved[(VC, VM)]["moid"], "vm-42")
        vm = Machine()
        vm._moId = "vm-43"
        vm.config.hardware.numCPU, vm.config.hardware.memoryMB = 4, 8192
        with self.assertRaisesRegex(policy.Refused, "RESIZE-03.*inventory"):
            live.inspect(vm.sessions, OPTIONS, req, dict(ROW, new_cpu=8, new_memory_mb=16384), saved)
        row["old_cpu"] = 10
        with self.assertRaises(policy.Refused):
            gate.history(self.api, req, dict(workflow_name=WORKFLOW, job_id="8101"))

    def test_report_failure_is_fatal(self):
        with patch.object(live.site_report_db, "connect", side_effect=ConnectionError), self.assertRaisesRegex(
                policy.Refused, "RESIZE-22"):
            live.plan_rows(Machine().sessions, OPTIONS, REQ, {})


# The Ansible module payload is loaded by runpy on both cores. Install doubles
# there, so real argument conversion, includes, registered results and stats run.
HOOK = '''
import runpy
_original = runpy.run_module
def _run(mod_name, *args, **kwargs):
    if mod_name.endswith(".site_vmware_resize"):
        from test_vm_resize_role import install
        install()
    return _original(mod_name, *args, **kwargs)
runpy.run_module = _run
'''
CALLBACK = '''
import json, os
from ansible.plugins.callback import CallbackBase
class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "aggregate"
    CALLBACK_NAME = "resize_stats"
    def v2_playbook_on_stats(self, stats):
        with open(os.environ["RESIZE_STATS"], "w") as out:
            json.dump(stats.custom.get("_run", {}), out)
'''


def install():
    from ansible.module_utils import site_vcenters as vc
    fixture = json.loads(Path(os.environ["RESIZE_DATA"]).read_text())
    gate.controller = lambda p: Controller(fixture["api"])
    policy.now = lambda: AT
    if fixture.get("vcsim"):
        # vcsim has no guest compatibility or placement checker. Keep actual
        # inventory, versions, power reads, VM configuration and SDK writes.
        row = fixture["req"]["vms"][0]
        live.report_row = lambda r, t: dict(report(), vc_uuid=row["vc_uuid"], vm_uuid=row["vm_uuid"],
                                             vm_moref=fixture["vcsim"])
        live.admission = lambda *args: None
        return
    machines = {}
    for i, row in enumerate(fixture["req"]["vms"]):
        vm = Machine()
        vm.config.instanceUuid = row["vm_uuid"]
        vm.config.name = vm.name = "app%02d" % (i + 1)
        vm._moId = "vm-%d" % (42 + i)
        machines[row["vm_uuid"]] = vm
        if fixture["fail"]:
            vm.configs = ["error"]
    content = vm.content
    content.searchIndex.FindAllByUuid = lambda dc, uid, *rest: [machines[uid]]
    vc.connect = lambda *a, **kw: type("Session", (), {"RetrieveContent": lambda self: content})()
    vc.disconnect = lambda si: None
    live.report_row = lambda r, t: dict(report(), vm_uuid=r["vm_uuid"], vm_moref=machines[r["vm_uuid"]]._moId)


class Role(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.tmp = Path(work.name)
        (self.tmp / "sitecustomize.py").write_text(HOOK)
        (self.tmp / "callbacks").mkdir()
        (self.tmp / "callbacks/resize_stats.py").write_text(CALLBACK)
        (self.tmp / "inventory.yml").write_text("all:\n  hosts:\n    localhost: {}\n  children:\n    aap:\n      hosts:\n        aap01: {}\n")
        self.req = dict(REQ, vms=[ROW, dict(ROW, vm_uuid=VC)])
        self.data = dict(req=self.req, api=records({}, self.req), fail=False)
        self.vars = dict(awx_workflow_job_id=8100,
                         portal_requested_by="operator", ansible_python_interpreter=sys.executable)

    def play(self, phase, ok=True, preview=False):
        stats = self.tmp / "stats"
        stats.write_text("")
        data = self.tmp / "fixture"
        data.write_text(json.dumps(self.data))
        env = dict(os.environ, ANSIBLE_ROLES_PATH=str(ROOT / "roles"), ANSIBLE_LOCAL_TEMP=str(self.tmp / "local"),
                   ANSIBLE_REMOTE_TEMP=str(self.tmp / "remote"), VMWARE_HOST="127.0.0.1" if self.data.get("vcsim") else "vc01.corp.example.mil",
                   ANSIBLE_CALLBACK_PLUGINS=str(self.tmp / "callbacks"), ANSIBLE_CALLBACKS_ENABLED="resize_stats",
                   RESIZE_STATS=str(stats), RESIZE_DATA=str(data), ANSIBLE_NOCOLOR="1",
                   PYTHONPATH=os.pathsep.join([str(self.tmp), str(ROOT / "tests")]))
        values = dict(self.vars, awx_job_id=8101 if phase == "check" else 8103, vm_resize_request=json.dumps(self.req))
        cmd = [os.environ.get("ANSIBLE_PLAYBOOK", "ansible-playbook"), "-i", str(self.tmp / "inventory.yml"),
               "playbooks/vm_resize_%s.yml" % phase, "-e", json.dumps(values)]
        result = subprocess.run(cmd + (["--check"] if preview else []), cwd=ROOT, env=env, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
        self.assertEqual(result.returncode == 0, ok, result.stdout[-3000:])
        self.output = result.stdout
        saved = json.loads(stats.read_text() or "{}")
        return [saved] if saved else []

    def prepare(self):
        artifacts, = self.play("check")
        self.assertEqual(set(artifacts), {"vm_resize_plan_workflow", "vm_resize_plan", "site_approval_summary"})
        self.assertEqual(artifacts["vm_resize_plan_workflow"], "8100")
        self.vars.update(deepcopy(artifacts))
        self.data["api"] = records(artifacts, self.req)
        return artifacts

    def progress(self):
        prefix = "SA-RESIZE-RESULT "
        lines = [line[len(prefix):] for line in self.output.splitlines() if line.startswith(prefix)]
        rows = [json.loads(line) for line in lines]
        self.assertEqual(lines, [json.dumps(row, separators=(",", ":"), ensure_ascii=False) for row in rows])
        return rows

    def test_progress_and_one_final_batch(self):
        artifacts = self.prepare()
        self.assertEqual(artifacts["site_approval_summary"]["counts"]["changes"], 2)
        stats, = self.play("apply")
        rows = stats["vm_resize_result"]["results"]
        self.assertEqual(self.progress(), rows, self.output[-2000:])
        self.assertEqual([r["outcome"] for r in rows], ["changed", "changed"])

    def test_reserved_progress_is_rejected_before_first_step(self):
        self.prepare()
        self.vars["_resize_step"] = dict(batch=dict(stopped=False, results=[]))
        self.data["api"]["jobs/8103/"]["extra_vars"] = dict(_resize_step=self.vars["_resize_step"])
        self.play("apply", ok=False)
        self.assertIn("SA-RESIZE-20", self.output)
        self.assertNotIn("Guest shutdown planned", self.output)
        self.assertFalse(self.progress())

    def test_partial_and_zero(self):
        self.vars["vmware_protected_vms"] = ["app02"]
        plan = self.prepare()["vm_resize_plan"]
        self.assertEqual(plan["refused"][0]["name"], "app02")
        self.assertEqual(len(plan["vms"]), 1)
        self.vars["vmware_protected_vms"] = ["app*"]
        self.play("check", ok=False)
        self.assertIn("SA-RESIZE-39", self.output)

    def test_check_mode(self):
        self.assertFalse(self.play("check", preview=True))
        self.prepare()
        self.assertFalse(self.play("apply", preview=True))
        self.assertIn("Would resize", self.output)

    def test_standalone_and_altered(self):
        self.play("apply", ok=False)
        self.assertIn("SA-RESIZE-17", self.output)
        self.prepare()
        self.vars["vm_resize_plan"]["vms"][0]["new_cpu"] = 6
        self.play("apply", ok=False)
        self.assertIn("SA-RESIZE-20", self.output)

    def test_failure_published_before_red(self):
        self.prepare()
        self.data["fail"] = True
        stats, = self.play("apply", ok=False)
        self.assertEqual(self.progress(), stats["vm_resize_result"]["results"])
        self.assertEqual([r["outcome"] for r in stats["vm_resize_result"]["results"]], ["failed", "not_attempted"])


if __name__ == "__main__":
    unittest.main()
