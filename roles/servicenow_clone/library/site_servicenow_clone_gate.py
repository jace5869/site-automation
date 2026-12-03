#!/usr/bin/python
# -*- coding: utf-8 -*-
"""Controller-side workflow approval gate for ServiceNow PROD -> DEV MariaDB clone-down.

Verifies via the AAP API (plugins/module_utils/site_aap.py) that every destructive or
service stage runs inside a workflow job (awx_workflow_job_id) AND that the required
approval node preceding it in THAT workflow job is approved (status == 'successful',
not timed out). Check mode is exempt (prints planned check only).
Standard library only.
"""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

DOCUMENTATION = r'''
---
module: site_servicenow_clone_gate
short_description: Verify AAP workflow approval node before destructive or service ServiceNow clone stages
description:
  - Runs on the AAP controller (localhost) using the attached "Red Hat Ansible Automation Platform" credential.
  - Refuses standalone execution (no awx_workflow_job_id) and refuses execution when the approval node
    preceding the requested stage in THAT workflow job is not approved.
  - Check mode is exempt and prints what approval node would be verified.
options:
  stage:
    type: str
    required: true
  workflow_job_id:
    type: str
    default: ''
  job_id:
    type: str
    default: ''
  workflow_template_id:
    type: int
    default: 0
  ca_path:
    type: str
    default: ''
  timeout:
    type: int
    default: 30
author: site automation
'''

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.site_aap import Api, connection, error_text
from ansible.module_utils.site_servicenow_clone_common import (
    STAGE_REQUIRED_APPROVAL,
    evaluate_workflow_approval,
    format_error,
)


def _fetch_workflow_job(api, wf_id):
    """Read the workflow_jobs/<wf_id>/ record so we confirm THIS workflow job and its workflow_job_template ID."""
    code, data = api.call("GET", "workflow_jobs/%d/" % int(wf_id))
    if code != 200 or not isinstance(data, dict):
        return None, "AAP API returned HTTP %d reading workflow_jobs/%d/: %s" % (
            code,
            int(wf_id),
            error_text(data),
        )
    return data, ""


def _fetch_workflow_nodes(api, wf_id, max_pages=20):
    """Read all workflow_nodes pages for a single workflow job."""
    nodes = []
    path = "workflow_jobs/%d/workflow_nodes/?page_size=200" % int(wf_id)
    for _ in range(max_pages):
        code, data = api.call("GET", path)
        if code != 200:
            return None, "AAP API returned HTTP %d reading workflow_jobs/%d/workflow_nodes: %s" % (
                code,
                int(wf_id),
                error_text(data),
            )
        results = data.get("results") if isinstance(data, dict) else None
        if isinstance(results, list):
            nodes.extend(results)
        nxt = data.get("next") if isinstance(data, dict) else None
        if not nxt:
            break
        nxt_s = str(nxt)
        marker = "/" + api.base
        if marker in nxt_s:
            path = nxt_s.split(marker, 1)[1].lstrip("/")
        else:
            path = nxt_s.lstrip("/")
    return nodes, ""


def verify_workflow_approval_via_api(
    stage,
    workflow_job_id,
    env=None,
    current_job_id=None,
    ca_path="",
    timeout=30,
    expected_workflow_template_id=0,
):
    """Query AAP API for THIS workflow_job_id and its workflow_nodes and verify the stage's preceding approval node is approved
    within THIS exact workflow job and workflow_job_template ID (never matching by display name)."""
    st = str(stage or "").strip()
    req = STAGE_REQUIRED_APPROVAL.get(st)
    if not req:
        return {
            "ok": True,
            "code": "",
            "approval_name": "",
            "approval_job_id": 0,
            "workflow_job_id": 0,
            "workflow_template_id": 0,
            "reason": "stage '%s' does not require workflow approval" % st,
        }
    req_id, req_name = req

    try:
        wf_id = int(str(workflow_job_id or "").strip())
    except (TypeError, ValueError):
        wf_id = 0
    if wf_id <= 0:
        return {
            "ok": False,
            "code": "SA-SNCL-25",
            "approval_name": req_name,
            "approval_job_id": 0,
            "workflow_job_id": 0,
            "workflow_template_id": 0,
            "reason": "Stage '%s' refused outside workflow (awx_workflow_job_id is missing)" % st,
        }

    try:
        cur_jid = int(str(current_job_id or "").strip())
    except (TypeError, ValueError):
        cur_jid = 0
    if cur_jid <= 0:
        return {
            "ok": False,
            "code": "SA-SNCL-25",
            "approval_name": req_name,
            "approval_job_id": 0,
            "workflow_job_id": wf_id,
            "workflow_template_id": 0,
            "reason": "Stage '%s' refused without a valid awx_job_id belonging to workflow job %d" % (st, wf_id),
        }

    try:
        exp_tpl_id = int(str(expected_workflow_template_id or "").strip())
    except (TypeError, ValueError):
        exp_tpl_id = 0
    if exp_tpl_id <= 0:
        return {
            "ok": False,
            "code": "SA-SNCL-25",
            "approval_name": req_name,
            "approval_job_id": 0,
            "workflow_job_id": wf_id,
            "workflow_template_id": 0,
            "reason": "Stage '%s' refused: snclone_workflow_template_id must be set to the numeric AAP workflow_job_template ID (never matched by display name)" % st,
        }

    conn = connection(env=env)
    api = Api(
        conn,
        ca_path=str(ca_path or "").strip(),
        timeout=int(timeout or 30),
        ca_setting="snclone_aap_ca_path",
    )
    probe_err = api.probe()
    if probe_err:
        return {
            "ok": False,
            "code": "SA-SNCL-25",
            "approval_name": req_name,
            "approval_job_id": 0,
            "workflow_job_id": wf_id,
            "workflow_template_id": 0,
            "reason": "Cannot verify workflow approval '%s' in workflow job %d: %s" % (req_id, wf_id, probe_err),
        }

    wf_job, wf_err = _fetch_workflow_job(api, wf_id)
    if wf_err:
        return {
            "ok": False,
            "code": "SA-SNCL-25",
            "approval_name": req_name,
            "approval_job_id": 0,
            "workflow_job_id": wf_id,
            "workflow_template_id": 0,
            "reason": wf_err,
        }

    nodes, fetch_err = _fetch_workflow_nodes(api, wf_id)
    if fetch_err:
        return {
            "ok": False,
            "code": "SA-SNCL-25",
            "approval_name": req_name,
            "approval_job_id": 0,
            "workflow_job_id": wf_id,
            "workflow_template_id": 0,
            "reason": fetch_err,
        }

    ev = evaluate_workflow_approval(
        st,
        wf_id,
        nodes,
        current_job_id=cur_jid,
        workflow_job=wf_job,
        expected_workflow_template_id=exp_tpl_id,
    )
    ev["workflow_job_id"] = wf_id
    return ev


def main():
    module = AnsibleModule(
        argument_spec=dict(
            stage=dict(type="str", required=True),
            workflow_job_id=dict(type="str", default=""),
            job_id=dict(type="str", default=""),
            workflow_template_id=dict(type="int", default=0),
            ca_path=dict(type="str", default=""),
            timeout=dict(type="int", default=30),
        ),
        supports_check_mode=True,
    )
    p = module.params
    st = str(p["stage"] or "").strip()
    req = STAGE_REQUIRED_APPROVAL.get(st)

    if not req:
        module.exit_json(changed=False, ok=True, stage=st, msg="Stage '%s' does not require workflow approval" % st)

    if module.check_mode:
        module.exit_json(
            changed=False,
            check_mode=True,
            ok=True,
            stage=st,
            approval_name=req[1],
            msg="CHECK MODE: would verify workflow approval '%s' in workflow job (workflow_job_template ID %d) before running stage '%s'"
            % (req[0], int(p["workflow_template_id"] or 0), st),
        )

    res = verify_workflow_approval_via_api(
        stage=st,
        workflow_job_id=p["workflow_job_id"],
        current_job_id=p["job_id"],
        ca_path=p["ca_path"],
        timeout=p["timeout"],
        expected_workflow_template_id=p["workflow_template_id"],
    )
    if not res.get("ok"):
        msg = format_error(
            res.get("code") or "SA-SNCL-25",
            "Workflow approval required before stage '%s'" % st,
            "Set snclone_workflow_template_id to the numeric AAP workflow_job_template ID, launch the workflow, approve '%s', and attach the 'Red Hat Ansible Automation Platform' credential"
            % (res.get("approval_name") or req[1]),
            cause=res.get("reason") or "approval not verified",
        )
        module.fail_json(
            failed=True,
            ok=False,
            snclone_failed=True,
            changed=False,
            error_code=res.get("code") or "SA-SNCL-25",
            error_message=msg,
            cause=res.get("reason") or "",
            msg=msg,
        )

    module.exit_json(
        changed=False,
        ok=True,
        stage=st,
        workflow_job_id=res["workflow_job_id"],
        workflow_template_id=res.get("workflow_template_id", 0),
        approval_name=res["approval_name"],
        approval_job_id=res["approval_job_id"],
        msg=res["reason"],
    )


if __name__ == "__main__":
    main()
