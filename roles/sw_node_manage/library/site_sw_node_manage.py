#!/usr/bin/python
"""Apply a SolarWinds node action with the manage-nodes credential."""
import os
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils import site_sw_node_manage as nodes
from ansible.module_utils import site_swis


def main():
    module = AnsibleModule(argument_spec=dict(
        hosts=dict(type="list", elements="str", required=True),
        picked=dict(type="list", elements="str", default=[]),
        action=dict(choices=["unmanage", "remanage"], required=True),
        send_reason=dict(type="bool", default=False), reason=dict(type="str", default=""),
        duration=dict(choices=list(nodes.DURATIONS), default="1h"),
        check=dict(type="bool", default=True), timeout=dict(type="int", default=30),
        zone=dict(default=""), budget=dict(type="int", default=300), forever_days=dict(type="int", default=3650),
    ), supports_check_mode=True)
    p = module.params
    summary = {}
    url, user, password, verify, ca = [
        os.environ.get("SOLARWINDS_MANAGE_" + key, "") for key in ("URL", "USERNAME", "PASSWORD", "VERIFY", "CA_PATH")]
    try:
        tz = ZoneInfo(p["zone"]) if p["zone"] else None
    except (ZoneInfoNotFoundError, ValueError):
        tz = None
    missing = [label for label, value in (
        ("address", url.strip()),
        ("user name", user.strip()),
        ("password", password.strip()),
    ) if not value]
    try:
        if missing:
            detail = "SolarWinds login did not reach the job (missing: %s)" % ", ".join(missing)
            rows = [nodes.failed(host, 8, detail) for host in p["hosts"]]
        else:
            client = nodes.Manager(url, user, password, verify=verify.strip().lower() not in ("0", "false", "no", "off"),
                                   ca_path=ca, timeout=p["timeout"], retries=0)
            options = dict(send_reason=True, reason=p["reason"], summary=summary) if p["send_reason"] else {}
            rows = nodes.run(client, p["hosts"], p["action"], p["duration"], p["check"] or module.check_mode,
                             p["forever_days"], p["budget"], tz=tz, picked=p["picked"], **options)
    except OverflowError:
        module.fail_json(msg=nodes.failed("", 1, "window or time budget exceeds the supported date range")["why"])
    except (ValueError, OSError, site_swis.SwisError) as exc:
        rows = [nodes.failed(host, 2, exc) for host in p["hosts"]]
    module.exit_json(changed=any(r["result"] == "done" or r["code"] == "SA-SWNODE-06" for r in rows),
                     rows=rows, **summary)


if __name__ == "__main__":
    main()
