#!/usr/bin/python
import json
import re
import subprocess

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.site_podman import call, env_values, records, scrub, summary, runtime


def main():
    m = AnsibleModule(argument_spec=dict(owner=dict(required=True), action=dict(required=True, choices=["start", "logs", "inspect"]),
                                         lines=dict(type="int", default=100), container=dict(default="")), supports_check_mode=True)
    act, name, lines = (m.params[k] for k in ("action", "container", "lines"))
    if not 1 <= lines <= 1000 or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", name):
        m.fail_json(msg="SA-PODINV-04: invalid container or line limit.")
    args = {"logs": ["logs", "--tail", str(lines), name],
            "inspect": ["container", "inspect", name]}.get(act, [act, name])
    change = act not in ("logs", "inspect")
    if m.check_mode:
        m.exit_json(changed=change, output="Would run podman " + " ".join(args))
    try:
        runtime(m.params["owner"])
        values = ()
        if act in ("logs", "start"):
            raw = records(call(["container", "inspect", name], 120))[0]
            if act == "start" and (raw.get("State") or {}).get("Status") == "running":
                m.exit_json(changed=False, output="already running")
            if act == "start" and (raw.get("State") or {}).get("Status") not in ("created", "exited", "stopped"):
                m.fail_json(msg="SA-PODINV-05: start requires a created, exited or stopped container.")
            args[-1] = raw.get("Id") or raw.get("ID") or name
            values = env_values(raw)
        result = subprocess.run(["podman", "--remote=false"] + args, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, timeout=120, check=True)
        output = result.stdout.decode("utf-8", "replace")
        if act == "inspect":
            output = json.dumps(summary(records(output)[0]))
        elif act == "logs":
            output = scrub(output, values)
        m.exit_json(changed=change, output=output[-120000:])
    except (OSError, ValueError, IndexError, subprocess.SubprocessError) as exc:
        m.fail_json(msg="SA-PODINV-05: check the owner and container state. Cause: " + type(exc).__name__)


if __name__ == "__main__":
    main()
