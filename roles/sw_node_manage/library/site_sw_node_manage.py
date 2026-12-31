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
        reason_to=dict(type="raw", default="off"), reason_property=dict(type="raw", default=""),
        reason=dict(type="str", default=""), job_id=dict(default=""),
        duration=dict(choices=list(nodes.DURATIONS), default="1h"),
        check=dict(type="bool", default=True), timeout=dict(type="int", default=30),
        zone=dict(default=""), budget=dict(type="int", default=300), forever_days=dict(type="int", default=3650),
    ), supports_check_mode=True)
    p = module.params
    try:
        nodes.validate_reason(p["reason_to"], p["reason_property"])
    except ValueError as exc:
        module.fail_json(msg=str(exc))
    mode = p["reason_to"]
    if mode == "note":
        summary = {"reason_notice": nodes.note_summary({}, p["action"])}
    elif mode == "property":
        summary = {"reason_notice": nodes.property_summary(p["reason_property"], {}, p["action"])}
    else:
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
            options = dict(reason_to=mode, summary=summary) if mode in ("note", "property") else {}
            if mode == "property":
                options["reason_property"] = p["reason_property"]
            if mode in ("note", "property") and p["action"] == "unmanage":
                # Even if pasted into the survey, keep our own login details out of the node note or property.
                reason = nodes.clean_reason(p["reason"])
                for private in (client.url, url.strip(), client._auth.split()[-1], password):
                    reason = reason.replace(private, "[redacted]")
                options.update(reason=reason, job_id=p["job_id"])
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
