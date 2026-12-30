#!/usr/bin/python
# -*- coding: utf-8 -*-
"""Save VM right-sizing results into the report database (table vm_rightsize_result).

Runs at the end of VM - right-sizing report when vm_rightsize_db_write is true and a Report
database credential is attached. A database error warns (SA-RIGHT-02) and never fails the
email/xlsx report or leaks credentials.
"""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

DOCUMENTATION = r'''
module: site_vm_rightsize_db
short_description: Save per-VM right-sizing results in the report database (vm_rightsize_result)
description:
  - Writes the per-VM right-sizing answers produced by vm_rightsize into vm_rightsize_result
    so the VI & NetApp portal page's Right-sizing tab reads them live.
  - Uses REPORT_DB_HOST, REPORT_DB_USER, REPORT_DB_PASSWORD (and optional REPORT_DB_PORT,
    REPORT_DB_NAME, REPORT_DB_TLS, REPORT_DB_CA_FILE).
  - Never fails the report job when the credential is missing or the DB write fails; returns
    a redacted SA-RIGHT-02 warning instead.
options:
  vms: {description: Sized VM records from the vm_rightsize filter., type: list, elements: dict, default: []}
  vcenters: {description: vCenter status list from site_vmware_rightsize., type: list, elements: dict, default: []}
  vc_uuids: {description: Map of vCenter name to instance UUID., type: dict, default: {}}
  read_at: {description: UTC ISO timestamp when the report read vCenter., type: str, default: ''}
  opts: {description: Right-sizing options used for classification., type: dict, default: {}}
  create: {description: Create vm_rightsize_result and its schema_version row when missing., type: bool, default: true}
  replace_vcenters: {description: Replace all saved rows for each successfully read vCenter., type: bool, default: true}
  timeout: {description: Report database connect/read timeout in seconds., type: int, default: 10}
author: site automation
'''

RETURN = r'''
skipped: {description: True when no Report database credential was attached., type: bool, returned: always}
written: {description: Number of VM rows saved., type: int, returned: always}
warning: {description: Redacted SA-RIGHT-02 warning if saving failed, else empty., type: str, returned: always}
'''

import os

from ansible.module_utils import site_report_db as db
from ansible.module_utils import site_vm_rightsize_db as store
from ansible.module_utils.basic import AnsibleModule


def _db_params(env, timeout):
    host, user = (env.get("REPORT_DB_" + k, "").strip() for k in ("HOST", "USER"))
    password = env.get("REPORT_DB_PASSWORD") or ""
    if not (host and user and password):
        return None
    t = max(1, int(timeout or 10))
    return dict(
        host=host,
        user=user,
        password=password,
        port=int(env.get("REPORT_DB_PORT") or 3309),
        database=(env.get("REPORT_DB_NAME") or "site_reports").strip(),
        tls=env.get("REPORT_DB_TLS", "").strip().lower() in ("1", "true", "yes", "on"),
        ca_file=env.get("REPORT_DB_CA_FILE", "").strip(),
        connect_timeout=t,
        read_timeout=t,
    )


def _warn(reason):
    return (
        "SA-RIGHT-02: could not save right-sizing results to the report database (%s) - "
        "grant SELECT, INSERT, UPDATE, DELETE on vm_rightsize_result or set vm_rightsize_db_write: false. "
        "See docs/REPORT_DATABASE.md#vm-right-sizing-results" % reason
    )


def save_results(p, env, check_mode=False):
    params = _db_params(env, p.get("timeout"))
    if params is None:
        return dict(changed=False, skipped=True, written=0, warning="")
    if not any(v.get("ok") for v in (p.get("vcenters") or ())):
        return dict(changed=False, skipped=True, written=0, warning="")
    if check_mode:
        ok_names = {str(v.get("name") or "") for v in (p.get("vcenters") or ()) if v.get("ok")}
        count = sum(1 for vm in (p.get("vms") or ()) if str(vm.get("vcenter") or "") in ok_names)
        return dict(changed=False, skipped=False, written=count, warning="")
    if not db.HAS_PYMYSQL:
        return dict(changed=False, skipped=False, written=0, warning=_warn("PyMySQL unavailable"))
    conn = None
    try:
        conn, _ = db.connect(params)
        present, _ = store.schema(conn, create=bool(p.get("create", True)), require_version=not bool(p.get("create", True)))
        if not present:
            return dict(changed=False, skipped=False, written=0, warning=_warn("vm_rightsize_result missing"))
        written = store.write_results(
            conn,
            p.get("vms") or [],
            p.get("vcenters") or [],
            p.get("read_at") or "",
            opts=p.get("opts") or {},
            replace_vcenters=bool(p.get("replace_vcenters", True)),
            vc_uuids=p.get("vc_uuids") or {},
        )
        return dict(changed=True, skipped=False, written=written, warning="")
    except store.SchemaMismatch:
        return dict(changed=False, skipped=False, written=0, warning=_warn("missing or unsupported vm_rightsize schema version"))
    except Exception as exc:  # noqa: BLE001 - never fail the report or leak credentials
        reason = db.explain(exc, params) if conn is not None else "report database unavailable"
        if params.get("password"):
            reason = reason.replace(params["password"], "[redacted]")
        if any(tok in reason.lower() for tok in ("denied", "command", "privilege", "access")):
            reason = "write permission denied"
        elif conn is not None:
            reason = reason[:180]
        return dict(changed=False, skipped=False, written=0, warning=_warn(reason))
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def main():
    module = AnsibleModule(
        argument_spec=dict(
            vms=dict(type="list", elements="dict", default=[]),
            vcenters=dict(type="list", elements="dict", default=[]),
            vc_uuids=dict(type="dict", default={}),
            read_at=dict(type="str", default=""),
            opts=dict(type="dict", default={}),
            create=dict(type="bool", default=True),
            replace_vcenters=dict(type="bool", default=True),
            timeout=dict(type="int", default=10),
        ),
        supports_check_mode=True,
    )
    res = save_results(module.params, os.environ, check_mode=module.check_mode)
    if res["warning"]:
        module.warn(res["warning"])
    module.exit_json(**res)


if __name__ == "__main__":
    main()
