#!/usr/bin/python
# -*- coding: utf-8 -*-
"""Manage a host's SolarWinds node window during patching (roles/patch).

Uses the "SolarWinds (manage nodes)" credential (SOLARWINDS_MANAGE_*) from the environment;
never reads the read-only SOLARWINDS_* credential, never prints or returns credential values,
and never fails the patching job (errors are returned as warnings in state.warning)."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

import os
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils import site_sw_node_manage as nodes
from ansible.module_utils import site_swis


def _zone(name):
    if not name or str(name).strip().upper() in ("UTC", "Z", "GMT", "ETC/UTC"):
        return None
    try:
        return ZoneInfo(str(name).strip())
    except (ZoneInfoNotFoundError, ValueError):
        return None


def main():
    m = AnsibleModule(argument_spec=dict(
        action=dict(choices=["unmanage", "remanage"], required=True),
        host=dict(type="str", required=True),
        fqdn=dict(type="str", default=""),
        ip=dict(type="str", default=""),
        minutes=dict(type="int", default=120),
        timeout=dict(type="int", default=20),
        zone=dict(type="str", default=""),
        reason=dict(type="str", default=""),
        state=dict(type="dict", default={}),
    ), supports_check_mode=True)
    p = m.params
    if m.check_mode:
        m.exit_json(changed=False, state=dict(p["state"] or {}, status="check_mode", owner=False, warning="",
                                               text="Check mode: SolarWinds node window not changed."))
    url, user, password, verify, ca = [
        os.environ.get("SOLARWINDS_MANAGE_" + key, "") for key in ("URL", "USERNAME", "PASSWORD", "VERIFY", "CA_PATH")]
    if not (url.strip() and user and password):
        m.exit_json(changed=False, state=dict(p["state"] or {}, status="no_credential", owner=False, warning="",
                                               text="no SolarWinds (manage nodes) credential attached"))
    tz = _zone(p["zone"])
    try:
        client = nodes.Manager(
            url, user, password,
            verify=verify.strip().lower() not in ("0", "false", "no", "off"),
            ca_path=ca if ca and os.path.isfile(ca) else "",
            timeout=max(1, int(p["timeout"])), retries=0)
        if p["action"] == "unmanage":
            state = nodes.patch_unmanage(client, p["host"], fqdn=p["fqdn"], ip=p["ip"],
                                         minutes=p["minutes"], timeout=p["timeout"], tz=tz)
            changed = bool(state.get("owner"))
        else:
            state = nodes.patch_remanage(client, p["state"], timeout=p["timeout"], tz=tz, reason=p["reason"])
            changed = state.get("status") == "remanaged"
    except (ValueError, OSError, site_swis.SwisError) as exc:
        st = dict(p["state"] or {})
        st.update(status="error" if p["action"] == "unmanage" else "remanage_error",
                  warning="SolarWinds: %s (%s) - patching continues" % (p["action"], exc))
        m.exit_json(changed=False, state=st)
    m.exit_json(changed=changed, state=state)


if __name__ == "__main__":
    main()
