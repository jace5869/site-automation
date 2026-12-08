#!/usr/bin/python
import datetime
import os
import pwd
import subprocess

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.site_podman import collect, runtime


def main():
    m = AnsibleModule(argument_spec=dict(owner=dict(default=""), hours=dict(type="int", default=24), since=dict(default=""),
                                         limit=dict(type="int", default=500), timeout=dict(type="int", default=30),
                                         cursor_failed=dict(type="bool", default=False), discover=dict(type="bool", default=False)), supports_check_mode=True)
    if m.params["discover"]:
        owners = set()
        for pid in os.listdir("/proc"):
            if pid.isdigit():
                try:
                    with open("/proc/%s/comm" % pid) as f:
                        if f.read().strip() in ("conmon", "podman"):
                            owners.add(pwd.getpwuid(os.stat("/proc/" + pid).st_uid).pw_name)
                except (FileNotFoundError, ProcessLookupError):
                    continue
        m.exit_json(changed=False, owners=sorted(owners))
    try:
        runtime(m.params["owner"])
    except (OSError, subprocess.SubprocessError) as exc:
        m.fail_json(msg="SA-PODINV-02: check become and the owner runtime directory. Cause: " + type(exc).__name__)
    now = datetime.datetime.now(datetime.timezone.utc)
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    since = max((now - datetime.timedelta(hours=max(1, m.params["hours"]))).strftime(fmt), m.params["since"])
    if m.params["cursor_failed"]:
        since = (now - datetime.timedelta(minutes=15)).strftime(fmt)
    snapshot = collect(since, now.strftime(fmt), max(1, m.params["limit"]), m.params["timeout"])
    if m.params["cursor_failed"]:
        snapshot["errors"].append("SA-PODINV-08: events gap - check event cursor database access.")
    try:
        with open("/proc/meminfo") as info:
            snapshot["memory_bytes"] = next(int(line.split()[1]) * 1024 for line in info if line.startswith("MemTotal:"))
    except (OSError, StopIteration, ValueError):
        pass
    snapshot["read_at"] = now.strftime(fmt)
    m.exit_json(changed=False, snapshot=snapshot)


if __name__ == "__main__":
    main()
