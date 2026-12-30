# -*- coding: utf-8 -*-
"""Strict workflow input and the read-only policy shared by both resize jobs."""
import datetime as dt
import fnmatch
import json
import re
import uuid
from zoneinfo import ZoneInfo

ON, OFF = "poweredOn", "poweredOff"
UNKNOWN_PARTNERS = "Cluster partners are not known here. Check before approving."
BERLIN = ZoneInfo("Europe/Berlin")
REQUEST_KEYS = {"vc_uuid", "vm_uuid", "run_id", "new_cpu", "new_memory_mb"}


class Refused(Exception):
    def __init__(self, number, why):
        self.code = "SA-RESIZE-%02d" % number
        self.why = why
        super().__init__(self.code + ": " + why)


def require(ok, number, why):
    if not ok:
        raise Refused(number, why)


def strict_json(text):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), 1, "The request repeats a JSON key. Submit a fresh selection.")
        return obj
    try:
        return json.loads(text, object_pairs_hook=unique)
    except (ValueError, TypeError, RecursionError):
        raise Refused(1, "The JSON is invalid. Submit a fresh selection.")


def key(row):
    return row["vc_uuid"].lower(), row["vm_uuid"].lower()


def valid_id(value):
    return bool(re.fullmatch(r"[1-9][0-9]{0,17}", str(value)))


def plain(value):
    return (isinstance(value, str) and value.isprintable()
            and not re.search(r"{[{%#]|[}%#]}", value))


def request(text, cap):
    bad = "The request is invalid. Select VMs again in Right-sizing."
    require(isinstance(text, str) and len(text) <= 20000, 1, bad)
    data = strict_json(text)
    require(isinstance(data, dict) and set(data) == {"version", "reason", "restore_job", "vms"}
            and type(data["version"]) is int and data["version"] == 1
            and plain(data["reason"]) and len(data["reason"].strip()) >= 5 and len(data["reason"]) <= 200
            and (data["restore_job"] is None or valid_id(data["restore_job"])), 1, bad)
    rows = data["vms"]
    require(isinstance(rows, list) and 1 <= len(rows) <= min(10, cap), 2,
            "Select at least one VM and stay within the VM limit.")
    for row in rows:
        require(isinstance(row, dict) and set(row) == REQUEST_KEYS, 1, bad)
        for k in ("vc_uuid", "vm_uuid", "run_id"):
            value = row[k]
            require(isinstance(value, str) and re.fullmatch(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}", value)
                    and uuid.UUID(value).int, 1, bad)
        for k in ("new_cpu", "new_memory_mb"):
            require(type(row[k]) is int and 0 < row[k] < 2 ** 31, 1, bad)
    require(len({key(r) for r in rows}) == len(rows), 1, bad)
    return data


def stamp(utc):
    return utc.replace(tzinfo=dt.timezone.utc).astimezone(BERLIN).isoformat()


def now():
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


def targets(req, row, report, history, size, policy, windows):
    cpu, mem = size
    new = row["new_cpu"], row["new_memory_mb"]
    require(new[0] >= 1 and new[1] >= 2048 and new[1] % 4 == 0 and new != size, 7,
            "Choose a different size with at least 1 vCPU and 2 GB.")
    if req["restore_job"] is not None:
        previous = history.get(key(row))
        require(previous and previous["outcome"] == "changed"
                and size == (previous["final_cpu"], previous["final_memory_mb"])
                and new == (previous["old_cpu"], previous["old_memory_mb"]), 3,
                "The restore differs from the saved change. Check the apply job and current size.")
        return "restore", ""
    require(report and key(report) == key(row) and report["run_id"] == row["run_id"]
            and dt.timedelta() <= now() - report["run_at"] <= dt.timedelta(hours=36), 4,
            "The selected result is missing or out of date. Run a full right-sizing report.")
    require(report["next_step"] in ("add", "back") and not report["limited"] and not report["taken_back"], 5,
            "The recommendation is ineligible. Review the Right-sizing row.")
    require(cpu == report["cpus_now"] and mem == report["mem_gb_now"] * 1024, 6,
            "The size differs from the report. Run Right-sizing again.")
    suffix = "_windows" if windows or report["windows"] else ""
    require((new[0] == cpu or new[0] >= policy["min_vcpus" + suffix])
            and (new[1] == mem or new[1] >= 1024 * policy["min_mem_gb" + suffix])
            and (new[1] == mem or new[1] % 1024 == 0), 7,
            "Check the guest minimums and use whole GB for memory changes.")
    for old, wanted, suggested, held in (
            (cpu, new[0], report["cpus_suggested"], report["cpus_held"]),
            (mem, new[1], report["mem_gb_suggested"] * 1024, report["mem_gb_held"])):
        require(wanted == old or (held is None and (wanted - old) * (suggested - old) > 0
                                  and old <= 2 * wanted and wanted <= 2 * old), 8,
                "Follow the recommendation direction. Stay within half to double the current size.")
    return report["next_step"], stamp(report["run_at"])


def identities(cfg, guest):
    ids = {cfg.name, cfg.instanceUuid, getattr(guest, "hostName", None), getattr(guest, "ipAddress", None)}
    for nic in getattr(guest, "net", None) or []:
        ids.update(getattr(nic, "ipAddress", None) or [])
    names = {s.strip().lower().rstrip(".") for s in ids if s}
    return names | {s.split(".")[0] for s in names if not re.fullmatch(r"[0-9.]+", s)}


def protected(cfg, guest, policy):
    ids = identities(cfg, guest)
    guard = policy["protected"]
    blocked = any(x == p.lower() or fnmatch.fnmatchcase(x, p.lower())
                  for x in ids for p in guard["names"] + policy["exclude"])
    products = getattr(cfg.vAppConfig, "product", None) or []
    appliance = " ".join(list(ids) + [cfg.guestFullName or ""] +
                         [prod.name or "" for prod in products]).lower()
    notes = cfg.annotation or ""
    require(not re.search(r"\b(?:VMware vCenter Server Appliance|vSphere Cluster Service)\b", notes, re.I)
            and guard.get("aap_known") and not blocked and not ids.intersection(guard["ids"])
            and not cfg.managedBy and not re.search(r"vcls-|vcenter|vcsa|vpxd|vmware.*appliance|eam-agent", appliance)
            and not any((o.key or "").lower() == "guestinfo.vmware.components" and "vpxd" in str(o.value).lower() for o in cfg.extraConfig or [])
            and not any(str(o.key).lower().startswith(("guestinfo.cis.", "guestinfo.vcls.")) for o in cfg.extraConfig or []),
            9, "Leave out protected VMs and management appliances.")
    return [i + 1 for i, group in enumerate(policy["groups"]) if ids.intersection(x.strip().lower() for x in group)]


def partners(rows, groups):
    require(isinstance(groups, list) and all(isinstance(g, list) and len(g) >= 2
            and all(isinstance(n, str) and n.strip() for n in g) for g in groups), 10,
            "The partner groups are invalid. List partner names or UUIDs together.")
    found = []
    for row in rows:
        name = row["name"].lower().rstrip(".")
        ids = {name, name.split(".")[0], key(row)[1]}
        found.extend(i for i, group in enumerate(groups) if ids.intersection(n.strip().lower() for n in group))
    require(len(set(found)) == len(found), 10, "Select only one partner per group.")


def size_of(cfg):
    return cfg.hardware.numCPU, cfg.hardware.memoryMB


def check_config(cfg, runtime, row):
    cpu, mem = row["new_cpu"], row["new_memory_mb"]
    require(not cfg.template and runtime.connectionState == "connected" and runtime.powerState in (ON, OFF)
            and not (runtime.consolidationNeeded or runtime.question or runtime.vmFailoverInProgress
                     or runtime.paused or runtime.snapshotInBackground) and plain(cfg.name), 11,
            "This VM is busy, unavailable or a template. Check its state in vCenter.")
    require(not cfg.ftInfo and runtime.faultToleranceState == "notConfigured", 12,
            "The VM uses fault tolerance. Check it by hand.")
    cores = cfg.hardware.numCoresPerSocket
    auto = bool(getattr(cfg.hardware, "autoCoresPerSocket", False))
    require(auto or (cores and cores > 0 and cpu % cores == 0), 13,
            "Choose a CPU count that fills whole sockets.")
    cpu_alloc, mem_alloc = cfg.cpuAllocation, cfg.memoryAllocation
    require(cpu_alloc and cpu_alloc.reservation == 0 and cpu_alloc.limit == -1, 14,
            "The VM has a CPU reservation or limit in MHz. Check it by hand.")
    require(mem_alloc and mem_alloc.reservation is not None and 0 <= mem_alloc.reservation <= mem
            and mem_alloc.limit is not None and (mem_alloc.limit == -1 or mem_alloc.limit >= mem)
            and not cfg.memoryReservationLockedToMax, 15, "The memory reservation or limit conflicts with this change. Check it by hand.")
    numa = getattr(cfg, "numaInfo", None)
    require(not (numa and (numa.coresPerNumaNode or 0) > 0 and numa.autoCoresPerNumaNode is False)
            and not getattr(getattr(cfg, "memoryAffinity", None), "affinitySet", None)
            and not any((o.key or "").lower().startswith(("numa.", "sched.nodeaffinity", "sched.mem.affinity"))
                        and not (o.key or "").lower().startswith("numa.autosize.")
                        for o in cfg.extraConfig or []),
            16, "The VM has manual NUMA settings. Check them by hand.")


def mode(cfg, power, cpu, mem, os_info):
    old_cpu, old_mem = size_of(cfg)
    if power == OFF:
        return "offline", "The VM is already off."
    if cpu < old_cpu or mem < old_mem:
        return "shutdown", "The size will decrease."
    if cpu > old_cpu and not (cfg.cpuHotAddEnabled and os_info.supportsCpuHotAdd):
        return "shutdown", "CPU hot-add is unavailable."
    if mem > old_mem and not (cfg.memoryHotAddEnabled and os_info.supportsMemoryHotAdd
                              and cfg.hotPlugMemoryIncrementSize and cfg.hotPlugMemoryIncrementSize > 0
                              and (mem - old_mem) % cfg.hotPlugMemoryIncrementSize == 0
                              and mem <= (cfg.hotPlugMemoryLimit or 0)):
        return "shutdown", "Memory hot-add is unavailable."
    return "live", "The VM supports hot-add."


def summary(plan):
    items = []
    for r in plan["vms"]:
        action = {"live": "The VM stays on.", "offline": "The VM stays off.",
                  "shutdown": "The VM is shut down and started again."}[r["mode"]]
        old, new = r["old_cpu"], r["new_cpu"]
        cpu = "CPU stays at %d vCPU" % old if old == new else "%d → %d vCPU" % (old, new)
        old, new = (str(r[k] / 1024).removesuffix(".0") for k in ("old_memory_mb", "new_memory_mb"))
        mem = "memory stays %s GB" % old if old == new else "memory %s → %s GB" % (old, new)
        what = " ".join(["%s, %s." % (cpu, mem), action] + r["warnings"])
        items.append(dict(host="{name} [{vcenter} / {moid}]".format(**r), what=what,
                          level="warning" if r["warnings"] or r["mode"] == "shutdown" else "info"))
    for r in plan["refused"]:
        items.append(dict(host=r["name"] or r["vm_uuid"], what="The check refused this VM. {code} {why}".format(**r), level="warning"))
    n = len(plan["vms"])
    return dict(title="Resize %d VM(s) now after approval — %s" % (n, plan["reason"]),
                counts=dict(changes=n, hosts=n, critical=0, warning=sum(i["level"] == "warning" for i in items)),
                items=items)
