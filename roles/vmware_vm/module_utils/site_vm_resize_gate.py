# -*- coding: utf-8 -*-
"""Bind the running apply job to the successful check and approval in AAP."""
import json
import os

from ansible.module_utils.site_aap import Api, connection
from ansible.module_utils.site_vm_resize import (
    REQUEST_KEYS, Refused, key, request, require, strict_json, summary, valid_id,
)

GATE = "Start VM - resize (approved) and approve the checked plan."
EVIDENCE = "AAP evidence is missing or inconsistent. Check the workflow and credential."


def read(api, path):
    status, data = api.call("GET", path)
    require(status == 200 and isinstance(data, dict), 18, "The AAP read failed (HTTP %s). Check job access." % status)
    return data


def controller(p):
    api = Api(connection(), ca_path=p["ca_path"], ca_setting="vm_resize_aap_ca_path")
    require(not api.probe(), 18, "The AAP connection failed. Check the AAP credential and CA.")
    return api


def equal(left, right):
    # bool and int compare equal in Python. Require the exact JSON types.
    return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


def current_job(job):
    require("JOB_ID" not in os.environ or os.environ["JOB_ID"] == str(job), 17, GATE)


def variables(job):
    values = job.get("extra_vars")
    if isinstance(values, str):
        # A template without prompts keeps its Variables box as typed: JSON, YAML or only comments.
        if values.lstrip().startswith("{"):
            values = strict_json(values)
        else:
            try:
                import yaml
                values = yaml.safe_load(values) or {}
            except Exception:
                values = None
    require(isinstance(values, dict) and not any(str(k).startswith(("_resize", "_vm_prot")) for k in values),
            20, "Remove reserved resize variables and start a new workflow.")
    return values


def verify(api, workflow_id, apply_id, workflow_name, cap, supplied=None, historical=False):
    require(valid_id(workflow_id) and valid_id(apply_id) and isinstance(workflow_name, str)
            and workflow_name.strip(), 17, GATE)
    if not historical:
        current_job(apply_id)
    wf, job = int(workflow_id), int(apply_id)
    root = "workflow_jobs/%d/" % wf
    run = read(api, root)
    template_id = run.get("workflow_job_template")
    require(run["id"] == wf and valid_id(template_id) and (historical or run["status"] == "running"), 17, GATE)
    template = (run.get("summary_fields") or {}).get("workflow_job_template") or {}
    if not template.get("name"):
        template = read(api, "workflow_job_templates/%s/" % template_id)
    require(template.get("id", template_id) == template_id and template.get("name") == workflow_name, 17, GATE)
    page = read(api, root + "workflow_nodes/?page_size=200")
    nodes = page["results"]
    require(not page.get("next") and len(nodes) == 3 and {n["identifier"] for n in nodes} == {"check", "approve", "apply"}
            and len({n["id"] for n in nodes}) == len({n["job"] for n in nodes}) == 3, 17, GATE)
    by_name = {n["identifier"]: n for n in nodes}
    check, approve, apply = (by_name[k] for k in ("check", "approve", "apply"))
    for n, successors in ((check, [approve["id"]]), (approve, [apply["id"]]), (apply, [])):
        require(n["workflow_job"] == wf and n["success_nodes"] == successors and valid_id(n["job"])
                and not (n.get("failure_nodes") or n.get("always_nodes")), 17, GATE)
    require(apply["job"] == job, 17, GATE)
    decision = read(api, "workflow_approvals/%d/" % approve["job"])
    require(decision["id"] == approve["job"] and decision["type"] == "workflow_approval"
            and decision["status"] == "successful" and decision["timed_out"] is False
            and not decision.get("failed"), 19, "Approval is missing, denied or expired. Request approval again.")
    jobs = {}
    for node in (check, apply):
        name = node["identifier"]
        detail = read(api, "jobs/%d/" % node["job"])
        require(detail["id"] == node["job"] and detail["job_template"] == node["unified_job_template"]
                and detail["launch_type"] == "workflow" and detail["job_type"] == "run"
                and detail["playbook"] == "playbooks/vm_resize_%s.yml" % name, 17, GATE)
        jobs[name] = detail
    variables(jobs["apply"])
    require(run.get("organization") is not None
            and run["organization"] == jobs["check"].get("organization") == jobs["apply"].get("organization")
            and jobs["check"]["status"] == "successful" and jobs["check"]["project"] == jobs["apply"]["project"]
            and jobs["apply"]["status"] in (("successful", "failed", "canceled", "error") if historical else ("running",)),
            17, GATE)
    artifacts = jobs["check"]["artifacts"]
    plan = artifacts["vm_resize_plan"]
    bad = "The plan differs from the request or artifacts. Start a new workflow."
    require(artifacts["vm_resize_plan_workflow"] == str(wf) and plan["workflow_job"] == str(wf)
            and plan["check_job"] == str(check["job"]) and equal(plan["version"], 1)
            and plan["when"] == "now_after_approval" and plan["vms"]
            and (historical or equal(plan, supplied))
            and equal(artifacts["site_approval_summary"], summary(plan)), 20, bad)
    inputs = variables(run)
    require(set(inputs) <= {"vm_resize_request", "portal_requested_by"}, 20,
            "The workflow has extra variables. Remove them from the workflow template in AAP.")
    req = request(inputs["vm_resize_request"], 10 if historical else cap)
    require(req["reason"] == plan["reason"] and equal(req["restore_job"], plan["restore_job"])
            and (not inputs.get("portal_requested_by") or inputs["portal_requested_by"] == plan["requested_by"]), 20, bad)
    offered = {key(r): r for r in req["vms"]}
    all_rows = plan["vms"] + plan["refused"]
    require(len(all_rows) == len(offered) and {key(r) for r in all_rows} == set(offered), 20, bad)
    for row in plan["vms"]:
        require(equal(offered[key(row)], {k: row[k] for k in REQUEST_KEYS}), 20, bad)
    return req, jobs["apply"].get("artifacts"), plan


def history(api, req, p):
    job = req["restore_job"]
    if job is None:
        return {}
    result = (read(api, "jobs/%d/" % int(job)).get("artifacts") or {}).get("vm_resize_result")
    require(result, 3, "This job has no saved resize result. Choose a completed resize apply job.")
    require(result["version"] == 1 and str(result["apply_job"]) == str(job), 3,
            "The apply result does not match. Check the original job ID.")
    _, artifacts, original = verify(api, result["workflow_job"], job, p["workflow_name"], 10, historical=True)
    old, this = (read(api, "jobs/%d/" % int(i)) for i in (job, p["job_id"]))
    require(this.get("organization") and all(old.get(k) == this.get(k) for k in ("organization", "project")), 3,
            "The resize job belongs to another organization or project. Choose the original resize job.")
    require(original["restore_job"] is None, 3, "A restore cannot be restored. Choose the original resize job.")
    require(equal((artifacts or {}).get("vm_resize_result"), result), 3, "The result changed. Check the saved job.")
    saved = {key(r): r for r in original["vms"]}
    out = {}
    for r in result["results"]:
        if r["outcome"] == "changed":
            approved = saved[key(r)]
            require(key(r) not in out and all(approved[k] == r[k] for k in
                    ("old_cpu", "old_memory_mb", "new_cpu", "new_memory_mb"))
                    and (r["final_cpu"], r["final_memory_mb"]) == (r["new_cpu"], r["new_memory_mb"]),
                    3, "The previous change could not be verified. Check the saved job.")
            out[key(r)] = dict(r, moid=approved["moid"])
    return out


def evidence(p, survey=False):
    try:
        api = controller(p)
        if survey:
            # Read the answers in AAP. Templating them in the playbook could run a lookup.
            variables(read(api, "jobs/%s/" % p["job_id"]))
            inputs = variables(read(api, "workflow_jobs/%s/" % p["workflow_id"]))
            req = request(inputs.get("vm_resize_request"), p["cap"])
            return req, history(api, req, p), inputs.get("portal_requested_by")
        req, _, _ = verify(api, p["workflow_id"], p["job_id"], p["workflow_name"], p["cap"], p["plan"])
        return req, history(api, req, p)
    except Refused:
        raise
    except Exception:
        raise Refused(18, EVIDENCE)
