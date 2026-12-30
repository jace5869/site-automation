#!/usr/bin/env python3
"""Real localhost playbooks, with only the external services replaced in the module process."""
import base64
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
    api = {"workflow_jobs/8100/": dict(id=8100, workflow_job_template=55, status="running",
                                      summary_fields=dict(workflow_job_template=dict(id=55, name=WORKFLOW)),
                                      extra_vars=json.dumps(dict(vm_resize_request=json.dumps(req), portal_requested_by="operator"))),
           "workflow_jobs/8100/workflow_nodes/?page_size=200": dict(results=nodes, next=None),
           "workflow_approvals/8102/": dict(id=8102, type="workflow_approval", status="successful", timed_out=False)}
    for i, step in [(1, "check"), (3, "apply")]:
        api["jobs/%s/" % (8100 + i)] = dict(id=8100 + i, job_template=i + 10, job_type="run",
            project=9, launch_type="workflow", status="successful" if i == 1 else "running",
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

        data = base64.b64encode(json.dumps(REQ).encode()).decode()
        self.assertEqual(call("check", request_b64=data, actor="operator")["plan"], self.plan)
        db.side_effect = AssertionError
        opts["job_id"] = "8103"
        batch = call("preflight", plan=self.plan)["batch"]
        self.assertTrue(call("apply", plan=self.plan, batch=deepcopy(batch), _ansible_check_mode=True)["changed"])
        self.assertEqual(vm.calls, [])
        self.assertEqual(call("apply", plan=self.plan, batch=batch)["result"]["outcome"], "changed")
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
        self.assertEqual(gate.history(self.api, req, dict(workflow_name=WORKFLOW))[(VC, VM)]["old_cpu"], 8)
        row["old_cpu"] = 10
        with self.assertRaises(policy.Refused):
            gate.history(self.api, req, dict(workflow_name=WORKFLOW))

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
    def v2_runner_on_ok(self, result):
        stats = result._result.get("ansible_stats")
        if stats:
            with open(os.environ["RESIZE_STATS"], "a") as out:
                out.write(json.dumps(stats) + "\\n")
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
        live.admission = lambda content, vm, cfg, runtime, r, timeout: policy.mode(
            cfg, runtime.powerState, r["new_cpu"], r["new_memory_mb"], None)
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
        self.data = dict(req=self.req, api={}, fail=False)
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
        records = [json.loads(s) for s in stats.read_text().splitlines()]
        for record in records:
            self.assertFalse(record["aggregate"] or record["per_host"])
        return [r["data"] for r in records]

    def prepare(self):
        artifacts, = self.play("check")
        self.assertEqual(set(artifacts), {"vm_resize_plan_workflow", "vm_resize_plan", "site_approval_summary"})
        self.assertEqual(artifacts["vm_resize_plan_workflow"], "8100")
        self.vars.update(deepcopy(artifacts))
        self.data["api"] = records(artifacts, self.req)
        return artifacts

    def test_artifacts_after_each_vm(self):
        artifacts = self.prepare()
        self.assertEqual(artifacts["site_approval_summary"]["counts"]["changes"], 2)
        first, second = self.play("apply")
        self.assertEqual(len(first["vm_resize_result"]["results"]), 1)
        self.assertEqual([r["outcome"] for r in second["vm_resize_result"]["results"]], ["changed", "changed"])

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
        self.assertEqual([r["outcome"] for r in stats["vm_resize_result"]["results"]], ["failed", "not_attempted"])


if __name__ == "__main__":
    unittest.main()
