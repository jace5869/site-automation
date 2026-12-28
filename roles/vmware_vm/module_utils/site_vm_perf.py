# -*- coding: utf-8 -*-
"""Read-only inventory and QueryPerf for VM history and right-sizing."""
from collections import Counter
import datetime
import fnmatch

try:
    from pyVmomi import vim, vmodl
except ImportError:
    vim = vmodl = None

PROPS = ["name", "config.template", "config.guestFullName", "config.guestId", "runtime.powerState", "runtime.host",
         "runtime.bootTime", "guest.hostName", "guest.ipAddress", "guest.disk", "config.hardware.numCPU",
         "config.hardware.numCoresPerSocket", "config.hardware.memoryMB", "config.cpuAllocation.limit",
         "config.memoryAllocation.limit", "config.cpuAllocation.reservation", "config.memoryAllocation.reservation",
         "config.cpuHotAddEnabled", "config.memoryHotAddEnabled"]
METRIC_PROPS = [k for k in PROPS if not k.startswith(("guest.", "config.guest")) and not k.endswith("HotAddEnabled")]
METRIC_PROPS.append("config.instanceUuid")
MAX_METRICS = 64            # VMs x counters per query: what vpxd.stats.maxQueryMetrics allows where it is lowest


def _r(x, n=1):
    return None if x is None else round(float(x), n)


def _match(name, patterns):
    return any(fnmatch.fnmatchcase(str(name).lower(), str(p).strip().lower()) for p in patterns or [] if str(p).strip())


def _folder(obj):
    names, x = [], getattr(obj, "parent", None)
    while x is not None and not isinstance(x, vim.Datacenter):
        names.append(x.name)
        x = getattr(x, "parent", None)
    dc = x.name if x is not None else ""
    return "/" + "/".join([dc] + list(reversed(names))) if dc else "/" + "/".join(reversed(names)), dc


def _host(host, seen):
    if host is None:
        return "", ""
    if host._moId not in seen:
        try:
            parent = host.parent
            seen[host._moId] = (host.name, parent.name if isinstance(parent, vim.ClusterComputeResource) else "")
        except Exception:                       # noqa: BLE001
            seen[host._moId] = ("", "")
    return seen[host._moId]


def _host_mhz(content, hosts):
    """Try one property read, then isolate a missing host."""
    if not hosts:
        return {}
    pc = vmodl.query.PropertyCollector
    spec = pc.FilterSpec(objectSet=[pc.ObjectSpec(obj=h) for h in hosts.values()],
                         propSet=[pc.PropertySpec(type=vim.HostSystem, pathSet=["summary.hardware.cpuMhz"])])
    try:
        return {o.obj._moId: int(x.val) for o in content.propertyCollector.RetrieveContents([spec]) or []
                for x in o.propSet or [] if x.name == "summary.hardware.cpuMhz" and x.val and int(x.val) > 0}
    except Exception:                       # noqa: BLE001 - a host may have gone away
        speeds = {}
        if len(hosts) > 1:
            for key, host in hosts.items():
                speeds.update(_host_mhz(content, {key: host}))
        return speeds


def _list(content, p, metrics=False):
    """Both the report and the collector check powered-on VMs only."""
    props = METRIC_PROPS if metrics else PROPS
    if not metrics and p.get("db"):
        props = PROPS + ["config.instanceUuid"]
    view = content.viewManager.CreateContainerView(content.rootFolder, [vim.VirtualMachine], True)
    try:
        spec = vmodl.query.PropertyCollector.FilterSpec(
            objectSet=[vmodl.query.PropertyCollector.ObjectSpec(
                obj=view, skip=True,
                selectSet=[vmodl.query.PropertyCollector.TraversalSpec(name="v", path="view", skip=False, type=vim.view.ContainerView)])],
            propSet=[vmodl.query.PropertyCollector.PropertySpec(type=vim.VirtualMachine, pathSet=props)])
        got = content.propertyCollector.RetrieveContents([spec]) or []
    finally:
        view.Destroy()
    # A powered-off or filtered copy also makes a history key ambiguous.
    uuids = Counter(str(x.val) for o in got for x in o.propSet or []
                    if x.name == "config.instanceUuid" and x.val) if not metrics and p.get("db") else {}
    mhz = _host_mhz(content, {x.val._moId: x.val for o in got for x in o.propSet or [] if x.name == "runtime.host" and x.val})
    out, hosts, folders, skipped = [], {}, {}, {"off": 0, "templates": 0}
    for o in got:
        pr = {x.name: x.val for x in o.propSet or []}
        vm, name = o.obj, pr.get("name", "")
        folder = dc = esxi = cluster = ""
        if not metrics:
            parent = getattr(vm, "parent", None)
            key = parent._moId if parent is not None else ""
            if key not in folders:
                folders[key] = _folder(vm)
            folder, dc = folders[key]
            if p["datacenter"] and dc != p["datacenter"]:
                continue
            if p["vms"] and not _match(name, p["vms"]) or _match(name, p["exclude"]):
                continue
            esxi, cluster = _host(pr.get("runtime.host"), hosts)
            if p["clusters"] and not _match(cluster, p["clusters"]):
                continue
        if pr.get("config.template"):
            skipped["templates"] += 1
            continue
        if str(pr.get("runtime.powerState") or "") != "poweredOn":
            skipped["off"] += 1
            # A powered-off copy still makes the running VM's history key ambiguous.
            if metrics and pr.get("config.instanceUuid"):
                skipped.setdefault("off_names", {}).setdefault(str(pr["config.instanceUuid"]), []).append(name)
            continue
        boot = pr.get("runtime.bootTime")
        if boot is not None and boot.tzinfo is None:
            boot = boot.replace(tzinfo=datetime.timezone.utc)
        config = {"name": name,
                  "host_mhz": mhz.get(getattr(pr.get("runtime.host"), "_moId", None)),
                  "cpu_reservation_mhz": int(pr.get("config.cpuAllocation.reservation") or 0),
                  "mem_reservation_mb": int(pr.get("config.memoryAllocation.reservation") or 0),
                  "cpus": int(pr.get("config.hardware.numCPU") or 0),
                  "cores_per_socket": int(pr.get("config.hardware.numCoresPerSocket") or 1),
                  "memory_mb": int(pr.get("config.hardware.memoryMB") or 0),
                  "cpu_limit_mhz": int(pr["config.cpuAllocation.limit"]) if pr.get("config.cpuAllocation.limit") is not None else -1,
                  "mem_limit_mb": int(pr["config.memoryAllocation.limit"]) if pr.get("config.memoryAllocation.limit") is not None else -1,
                  "boot_time": boot.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if boot else ""}
        if metrics:
            config["vm_uuid"] = str(pr.get("config.instanceUuid") or "")
            out.append((vm, config))
            continue
        uid = str(pr.get("config.instanceUuid") or "")
        if uuids.get(uid) == 1:
            config["vm_uuid"] = uid
        guest = pr.get("config.guestFullName") or ""
        windows = (pr.get("config.guestId") or "").lower().startswith("win") or "windows" in guest.lower()
        disks = [{"path": str(getattr(d, "diskPath", "") or ""), "capacity_gb": _r((getattr(d, "capacity", 0) or 0) / 1024.0 ** 3),
                  "free_gb": _r((getattr(d, "freeSpace", 0) or 0) / 1024.0 ** 3)}
                 for d in pr.get("guest.disk") or [] if (getattr(d, "capacity", 0) or 0) > 0]
        config.update({"moid": vm._moId, "datacenter": dc, "folder": folder, "cluster": cluster, "esxi_host": esxi,
                       "guest_os": guest, "windows": windows,
                       "hostname": pr.get("guest.hostName") or "", "ip": pr.get("guest.ipAddress") or "",
                       "cpu_hot_add": bool(pr.get("config.cpuHotAddEnabled")), "mem_hot_add": bool(pr.get("config.memoryHotAddEnabled")),
                       "disks": sorted(disks, key=lambda d: d["path"])})
        out.append((vm, config))
    return out, skipped


def _query(pm, specs, sent=None):
    """One QueryPerf; when vCenter refuses the batch, each VM on its own. -> (results, VMs that could not be read, error)."""
    if sent is not None:
        sent()
    try:
        return pm.QueryPerf(querySpec=specs) or [], 0, ""
    except Exception as e:                      # noqa: BLE001
        if len(specs) == 1:
            return [], 1, str(getattr(e, "msg", "") or e)
        res, bad, err = [], 0, str(getattr(e, "msg", "") or e)
        for s in specs:
            r, b, _ = _query(pm, [s], sent)
            res += r
            bad += b
        return res, bad, err if bad else ""


def _series(results, ids, step=None):
    """QueryPerf's results -> {moid: ({our name: [values]}, [sample times])}."""
    out = {}
    for r in results or []:
        # vCenter can return coarser history for the oldest part of a window.
        times = [s.timestamp if not step or getattr(s, "interval", step) == step else None for s in (r.sampleInfo or [])]
        vals = {}
        for s in r.value or []:
            k = ids.get(s.id.counterId)
            if k is not None and str(s.id.instance or "") == "":
                vals[k] = [v if t is not None else None for v, t in zip(s.value or [], times)]
        out[r.entity._moId] = (vals, times)
    return out
