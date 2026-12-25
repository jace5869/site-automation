#!/usr/bin/python
# -*- coding: utf-8 -*-
"""Read SolarWinds Orion.Nodes (read-only) and format pick-list choices for surveys.

Uses the read-only "SolarWinds (read-only)" credential (SOLARWINDS_*), never SOLARWINDS_MANAGE_*.
Standard library only. Returns formatted choices '<Caption> | <IP> | N:<NodeID>', sorted stably,
filtered by where_names (* and ?, any case) and capped at max_choices. Works for servers and
network gear alike (no server-only filter). Never echoes credentials or SolarWinds error bodies."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

import os

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils import site_swis
from ansible.module_utils import site_sw_node_manage as nodes


def main():
    m = AnsibleModule(argument_spec=dict(
        where_names=dict(type="list", elements="str", default=[]),
        max_choices=dict(type="int", default=1000),
        timeout=dict(type="int", default=30),
        page_size=dict(type="int", default=1000),
        read_cap=dict(type="int", default=50000),
    ), supports_check_mode=True)
    p = m.params
    url, user, password, verify, ca = [
        os.environ.get("SOLARWINDS_" + key, "") for key in ("URL", "USERNAME", "PASSWORD", "VERIFY", "CA_PATH")]
    if not (url.strip() and user and password):
        m.exit_json(changed=False, ok=False, error="missing SolarWinds (read-only) credential",
                    choices=[], total=0, left_out=0, filtered_out=0, skipped_blank=0, truncated_read=False)
    try:
        client = site_swis.Client(
            url, user, password,
            verify=verify.strip().lower() not in ("0", "false", "no", "off"),
            ca_path=ca if ca and os.path.isfile(ca) else "",
            timeout=max(1, int(p["timeout"])), retries=0)
        rows, cut = client.paged(
            "SELECT NodeID, Caption, IPAddress, DNS FROM Orion.Nodes",
            "NodeID", page=max(1, int(p["page_size"])), cap=max(1, int(p["read_cap"])))
    except (ValueError, OSError, site_swis.SwisError) as exc:
        m.exit_json(changed=False, ok=False, error=str(exc),
                    choices=[], total=0, left_out=0, filtered_out=0, skipped_blank=0, truncated_read=False)
    res = nodes.filter_and_cap_picks(rows, where_names=p["where_names"], max_choices=p["max_choices"])
    res.update(changed=False, ok=True, error="", truncated_read=bool(cut))
    m.exit_json(**res)


if __name__ == "__main__":
    main()
