#!/usr/bin/python
# -*- coding: utf-8 -*-
"""Workflow 55. Each apply invocation owns the whole power cycle of one VM."""

import base64
import signal
from contextlib import ExitStack

from ansible.module_utils import site_vcenters as vc
from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.site_vm_resize import (
    key, now, partners, plain, request, require, stamp, summary, valid_id,
)
from ansible.module_utils.site_vm_resize_change import Change, error, outcome
from ansible.module_utils.site_vm_resize_gate import current_job, equal, evidence
from ansible.module_utils.site_vm_resize_live import centers, inspect, locate, plan_rows


def check(p, preview):
    current_job(p["job_id"])
    text = base64.b64decode(p["request_b64"]).decode("utf-8")
    req = request(text, p["cap"])
    actor = p["actor"] or p.get("aap_user") or "AAP"
    require(plain(actor), 1, "The requester is invalid. Check the workflow survey.")
    require(preview or (valid_id(p["workflow_id"]) and valid_id(p["job_id"])), 17,
            "Launch VM - resize (approved) to create a plan.")
    history = evidence(p, req, text)[1] if p["workflow_id"] or req["restore_job"] is not None else {}
    with centers(p) as sessions:
        rows, refused = plan_rows(sessions, p, req, history)
    plan = dict(version=1, workflow_job=p["workflow_id"], check_job=p["job_id"], requested_by=actor,
                reason=req["reason"], when="now_after_approval", created_at=stamp(now()),
                restore_job=req["restore_job"], vms=rows, refused=refused)
    return dict(changed=preview and bool(rows), plan=plan, summary=summary(plan))


def fresh(sessions, p, approved):
    req, history = evidence(p)
    row = next(r for r in req["vms"] if key(r) == key(approved))
    snapshot, live = inspect(sessions, p, req, row, history, applying=True)
    fields = ("moid", "old_cpu", "old_memory_mb", "cores_per_socket", "auto_cores_per_socket",
              "cpu_hot_add", "memory_hot_add", "mode", "power", "cpu_reservation", "cpu_limit",
              "memory_reservation", "memory_limit")
    require(key(live) == key(approved) and all(equal(live[k], approved[k]) for k in fields), 26,
            "The VM settings or mode changed. Request a new plan.")
    return snapshot


def apply(p, preview, cancelled):
    plan = p["plan"]
    rows = plan["vms"]
    partners(rows, p["groups"])
    if p["phase"] == "preflight":
        req, history = evidence(p)
        with centers(p) as sessions:
            # Read every candidate before the first write. Per-VM policy refusals are
            # checked again and reported as skips at the individual step.
            selected = {key(r) for r in rows}
            plan_rows(sessions, p, dict(req, vms=[r for r in req["vms"] if key(r) in selected]), history,
                      applying=True)
        return dict(changed=False, batch=dict(version=1, workflow_job=p["workflow_id"], apply_job=p["job_id"],
                                              stopped=False, stop_reason="", results=[]))
    batch = p["batch"]
    index = len(batch["results"])
    require(not batch["stopped"] and index < len(rows) and p.get("expected_key", "").lower() == ":".join(key(rows[index])),
            20, "The step is out of sequence. Request a new plan.")
    approved = rows[index]
    try:
        # Even a direct module invocation must pass the gate before reaching a write.
        evidence(p)
        with centers(p) as sessions, ExitStack() as recovery:
            def reconnect():
                name = approved["vcenter"]
                si = vc.connect(name, p["validate_certs"], timeout=30, request_timeout=60)
                recovery.callback(vc.disconnect, si)
                content = si.RetrieveContent()
                return locate({content.about.instanceUuid.lower(): (name, content)}, approved)[2]

            change = Change(approved, p, lambda: fresh(sessions, p, approved), cancelled, reconnect)
            result = change.run(preview)
    except Exception as exc:
        fault = error(exc)
        result = outcome(approved, "failed", fault.code, fault.why)
    batch["results"].append(result)
    interrupted = cancelled()
    if interrupted or result["outcome"] in ("failed", "put_back") or result["code"] == "SA-RESIZE-37":
        reason = "SA-RESIZE-28: The job was interrupted. Verify the VM before retrying." if interrupted else (
            result["code"] + ": " + result["why"])
        batch.update(stopped=True, stop_reason=reason)
        batch["results"].extend(outcome(r, code="SA-RESIZE-38", why="The run stopped. Check the preceding VM.")
                                for r in rows[index + 1:])
    return dict(changed=result["outcome"] in ("changed", "put_back") or (preview and result["outcome"] == "unchanged"),
                batch=batch, result=result)


def main():
    module = AnsibleModule(argument_spec=dict(
        phase=dict(type="str", choices=["check", "preflight", "apply"], required=True),
        options=dict(type="dict", required=True), request_b64=dict(type="str", default=""),
        expected_key=dict(type="str", default=""), actor=dict(type="str", default=""),
        aap_user=dict(type="str", default=""), plan=dict(type="dict", default={}), batch=dict(type="dict", default={}),
    ), supports_check_mode=True)
    p = dict(module.params["options"], **module.params)
    # Let an in-flight SOAP operation finish and discharge a restart obligation
    # before returning the cancellation. No process can intercept SIGKILL.
    signals = []
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda signum, frame: signals.append(signum))
    try:
        # Core 2.16 may render nested mapping values as strings.
        waits = ("late_timeout", "task_timeout", "task_late_timeout", "tools_timeout", "shutdown_timeout")
        if p["phase"] == "check":
            waits += ("db_timeout",)
            for k in ("min_vcpus", "min_vcpus_windows"):
                p[k] = int(p[k])
            for k in ("min_mem_gb", "min_mem_gb_windows"):
                p[k] = float(p[k])
        for k in ("cap",) + waits:
            p[k] = int(p[k])
        for k in ("workflow_id", "job_id"):
            p[k] = str(p[k])
        p["validate_certs"] = module.boolean(p["validate_certs"])
        require(all(p[k] > 0 for k in waits), 1, "Set positive wait limits in seconds.")
        if p["phase"] == "check":
            response = check(p, module.check_mode)
        else:
            response = apply(p, module.check_mode, lambda: bool(signals))
    except Exception as exc:
        module.fail_json(changed=False, msg=str(error(exc)))
    module.exit_json(**response)


if __name__ == "__main__":
    main()
