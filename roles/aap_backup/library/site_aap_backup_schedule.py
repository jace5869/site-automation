#!/usr/bin/python
# -*- coding: utf-8 -*-
"""AAP backup Phase 1 (1.142.0; 1.148.3: AAP schedule removed in favour of host-side systemd --user timer):
Optional AAP controller API helper (runs on localhost with optional Red Hat Ansible Automation Platform credential):
  - pre_check: read-only snapshot of active/pending AAP jobs before backup (skipped cleanly when no AAP credential is attached).
Standard library + ansible.module_utils.site_aap only; Python 3.6+ compatible.
"""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

DOCUMENTATION = r'''
module: site_aap_backup_schedule
short_description: Optional AAP API pre-backup active-job snapshot for AAP - backup
description:
  - pre_check records active/pending AAP jobs (excluding self_job_id) when an AAP credential is attached; skips cleanly otherwise.
  - Note: in-AAP backup schedules were removed in 1.148.3 because self-hosted AAP backups stop with SA-AAPBK-17; use playbooks/aap_backup_timer.yml instead.
options:
  action:
    description: Operation (pre_check).
    type: str
    required: true
    choices: [pre_check]
  self_job_id:
    description: Current AAP job ID (awx_job_id) excluded from pre_check active jobs list.
    type: str
    default: ''
  ca_path:
    description: Optional CA bundle path for AAP HTTPS verification.
    type: str
    default: ''
  timeout:
    description: Timeout in seconds per AAP API request.
    type: int
    default: 30
author: site-automation (1.142.0)
'''

try:
    from ansible.module_utils.basic import AnsibleModule
    from ansible.module_utils import site_aap
except ImportError:
    AnsibleModule = None
    site_aap = None


def _api_all(api, path):
    rows = []
    next_path = path
    for _ in range(50):
        code, data = api.call("GET", next_path)
        if code != 200:
            raise RuntimeError("AAP GET %s returned HTTP %d: %s" % (next_path, code, site_aap.error_text(data)))
        rows.extend(data.get("results") or [])
        nxt = data.get("next")
        if not nxt:
            break
        if api.base and ("/" + api.base) in nxt:
            next_path = nxt.split("/" + api.base, 1)[1]
        elif nxt.startswith("/"):
            next_path = nxt.lstrip("/")
        else:
            break
    return rows


def run_pre_check(api, self_job_id=""):
    err = api.probe()
    if err:
        return {"changed": False, "skipped": True, "reason": err, "running_jobs": []}
    rows = _api_all(api, "jobs/?status__in=pending,waiting,running&page_size=100")
    self_id = str(self_job_id or "").strip()
    jobs = []
    for r in rows:
        jid = str(r.get("id") or "")
        if self_id and jid == self_id:
            continue
        jobs.append({
            "id": r.get("id"),
            "name": str(r.get("name") or ""),
            "status": str(r.get("status") or ""),
            "started": str(r.get("started") or ""),
        })
    return {
        "changed": False,
        "skipped": False,
        "running_jobs": jobs,
        "msg": "Recorded %d other active/pending AAP job(s) before backup." % len(jobs),
    }


def main():
    module = AnsibleModule(
        argument_spec=dict(
            action=dict(type="str", required=True, choices=["pre_check"]),
            self_job_id=dict(type="str", default=""),
            ca_path=dict(type="str", default=""),
            timeout=dict(type="int", default=30),
        ),
        supports_check_mode=True,
    )
    conn = site_aap.connection()
    api = site_aap.Api(
        conn,
        ca_path=module.params["ca_path"],
        timeout=module.params["timeout"],
        ca_setting="aap_backup_ca_path",
    )
    res = run_pre_check(api, self_job_id=module.params["self_job_id"])
    if res.get("failed"):
        module.fail_json(**res)
    module.exit_json(**res)


if __name__ == "__main__":
    main()
