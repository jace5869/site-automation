#!/usr/bin/python
"""Read the local pmlogger archives. No connection to pmcd or pmproxy."""
import csv
import datetime
import io
import math
import re
import socket
import time
from collections import defaultdict
from pathlib import Path

from ansible.module_utils.basic import AnsibleModule


CPU = "kernel.all.cpu."
NET = "network.interface."
DISK = "disk.all."
POD = "podman.container.stats."
CPU_STATES = ("user", "nice", "sys", "idle", "wait.total", "irq.hard", "irq.soft", "steal")
METRICS = ([CPU + s for s in CPU_STATES] +  # "wait" itself is a parent node in the PCP namespace
           ["hinv.ncpu", "kernel.all.load", "mem.physmem", "mem.util.available", "mem.util.cached",
            DISK + "read_bytes", DISK + "write_bytes", NET + "in.bytes", NET + "out.bytes",
            "filesys.capacity", "filesys.used", "filesys.full", "filesys.mountdir",
            POD + "cpu", POD + "mem_usage", POD + "mem_limit"])
MISSING = "PCP not on this host"


def column(label):
    # CSV reporters can qualify the metric with the source hostname.
    label = label.strip().partition(":")[-1] if ":" in label.split("[")[0] else label.strip()
    for metric in METRICS:
        if label == metric:
            return metric, ""
        if label.startswith(metric + "[") and label.endswith("]"):
            return metric, label[len(metric)+1:-1].strip('"')
        if label.startswith(metric + "-"):
            return metric, label[len(metric)+1:]
    return "", ""


def parse(output, interfaces, since, until, cpu_seconds=None):
    """pmrep CSV, native units, raw counters. Drop reset intervals and incomplete series."""
    rows = csv.reader(io.StringIO(output))
    columns = []
    previous = {}
    bins = defaultdict(list)
    mounts = {}
    for row in rows:
        try:
            stamp = int(row[0])
        except (ValueError, IndexError):
            header = [column(c) for c in row[1:]]
            if any(k for k, _ in header):
                columns = header
            continue
        if stamp >= until or not columns:
            continue
        raw = {(key, inst.strip('"')): v for (key, inst), v in zip(columns, row[1:])}
        values = {}
        for key, value in raw.items():
            try:
                value = float(value)
                if math.isfinite(value) and value >= 0:
                    values[key] = value
            except ValueError:
                pass
        def rate(key):
            old = previous.get(key)
            if old and 0 < stamp - old[0] <= 60 and values[key] >= old[1]:
                return (values[key] - old[1]) / (stamp - old[0])
        point = {}
        nets = defaultdict(list)
        fs = {}
        for (metric, inst), value in values.items():
            k = (metric, inst)
            if metric == "hinv.ncpu":
                point["cores", ""] = value
            elif metric.startswith("mem."):
                point[metric.split(".")[-1], ""] = value / 1048576  # KiB -> GiB
            elif metric == "kernel.all.load" and inst in ("1 minute", "1"):
                point["load", ""] = value
            elif metric.startswith(DISK):
                r = rate(k)
                if r is not None:
                    point[metric[len(DISK):], ""] = r * 1024 / 1e6  # PCP disk *_bytes uses KiB
            elif metric.startswith(NET) and inst in interfaces:
                nets[metric[len(NET):]].append(rate(k))
            elif metric in ("filesys.used", "filesys.full"):
                # the default pmlogger config logs filesys.full (percent) and capacity, not filesys.used
                cap = values.get(("filesys.capacity", inst))
                if cap and (metric == "filesys.used" or ("filesys.used", inst) not in values):
                    used = value if metric == "filesys.used" else cap * min(value, 100) / 100
                    mount = raw.get(("filesys.mountdir", inst), "").strip()
                    fs[inst] = {"used_kib": used, "capacity_kib": cap,
                                "mount": inst if mount in ("", "?", "N/A") else mount}
            elif metric.startswith(POD):
                if not re.fullmatch(r"[a-f0-9]{12,64}", inst):
                    continue
                # Namespace IDs apart from legacy rows keyed by display name.
                instance = "id:" + inst[:12]          # 1.163.0 gate: the short ID on both sides (the PMDA may give 12 or 64)
                if metric.endswith(".cpu") and cpu_seconds:
                    r = rate(k)
                    if r is not None:
                        point["cpu", instance] = 100 * r * cpu_seconds
                elif metric.endswith(".cpu"):
                    if cpu_seconds == 0:  # PMDA exports a percentage gauge
                        point["cpu", instance] = value
                else:
                    point[metric[len(POD):], instance] = value / 1048576
        for direction, rates in nets.items():
            if len(rates) == len(interfaces) and None not in rates:
                point[direction, ""] = sum(rates) / 1e6
        if ("physmem", "") in point and ("available", "") in point:
            point["used", ""] = max(0, point["physmem", ""] - point["available", ""])
        core_key = ("hinv.ncpu", "")
        if values.get(core_key) and previous.get(core_key, (None, None))[1] == values[core_key]:
            rates = {state: rate((CPU + state, "")) for state in CPU_STATES if (CPU + state, "") in values}
            if len(rates) == len(CPU_STATES) and None not in rates.values():
                total = sum(rates.values())
                if total > 0:
                    percentages = {"cpu_total": 100 * (1 - rates["idle"] / total)}
                    for metric, state in (("user", "user"), ("sys", "sys"), ("wait", "wait.total")):
                        percentages[metric] = 100 * (rates[state] / total)
                    for metric, pct in percentages.items():
                        if 0 <= pct <= 100:
                            point[metric, ""] = pct
        if fs:
            mounts = {"time": stamp, "filesystems": fs}
        if stamp >= since:
            for (metric, inst), val in point.items():
                bins[stamp // 60 * 60, metric, inst].append(val)
        previous = {k: (stamp, v) for k, v in values.items()}
    return [list(k) + [sum(v) / len(v)] for k, v in bins.items()], mounts


def podman_cpu_scale(module, archive):
    # Read the descriptor with the host's PCP tools. Ansible may use a different Python.
    info = module.get_bin_path("pminfo")
    if info:
        rc, output, _ = module.run_command([info, "-a", archive, "-d", POD + "cpu"],
                                           environ_update={"LC_ALL": "C"})
        if not rc:
            if re.search(r"Semantics:\s*(instant|discrete)", output, re.I):
                return 0
            units = re.search(r"Units:\s*(\w+)", output, re.I)
            if units and re.search(r"Semantics:\s*counter", output, re.I):
                return {"nanosec": 1e-9, "nsec": 1e-9, "microsec": 1e-6, "usec": 1e-6,
                        "millisec": .001, "msec": .001, "sec": 1}.get(units[1].lower())


def collect(module):
    pmrep = module.get_bin_path("pmrep")
    host = socket.gethostname()
    root = Path(module.params["archive_dir"])
    folders = [root / name for name in dict.fromkeys((host, host.split(".")[0], "localhost"))]
    for folder in folders:
        archives = sorted(folder.glob("*.index"))
        if archives:
            break
    if not pmrep or not archives:
        return dict(points=[], note=MISSING)
    until = int(time.time()) // 60 * 60
    since = max(until - 3600 * max(1, module.params["hours"]), module.params["cursor"] + 60)
    if since >= until:
        return dict(points=[])
    archives = [p for p in archives if p.stat().st_mtime >= since - 120 or p == archives[-1]]
    def boundary(ts):
        return "@" + datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    cmd = [pmrep, "-a", ",".join(str(p.with_suffix("")) for p in archives), "-o", "csv",
           "--raw", "--ignore-unknown", "--delimiter", ",", "-f", "%s", "-t", "10sec", "-S", boundary(since - 60),
           "-T", boundary(until - 1)] + METRICS
    rc, out, _ = module.run_command(cmd, environ_update={"TZ": "UTC", "LC_ALL": "C"})
    if rc:
        return dict(points=[], note="PCP archive could not be read")
    interfaces = {p.name for p in Path("/sys/class/net").iterdir() if (p / "device").exists()}
    cpu_scale = None
    if POD + "cpu" in out:
        cpu_scale = podman_cpu_scale(module, str(archives[-1].with_suffix("")))
    points, mounts = parse(out, interfaces, since, until, cpu_scale)
    return dict(points=points, mounts=mounts)


def main():
    m = AnsibleModule(argument_spec=dict(hours=dict(type="int", default=24), cursor=dict(type="int", default=0),
                                         archive_dir=dict(type="path", default="/var/log/pcp/pmlogger")),
                      supports_check_mode=True)
    m.exit_json(changed=False, **collect(m))


if __name__ == "__main__":
    main()
