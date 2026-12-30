# -*- coding: utf-8 -*-
"""Read the selected report rows and the matching live vCenter objects."""
import os
import time
from contextlib import ExitStack, contextmanager

from ansible.module_utils import site_report_db, site_vcenters as vc, site_vm_rightsize_db
from ansible.module_utils.site_vm_resize import (
    UNKNOWN_PARTNERS, Refused, check_config, key, mode, partners, protected, require, size_of, targets,
)


@contextmanager
def centers(p):
    # All configured logins must succeed. Never treat a failed read as an empty inventory.
    with ExitStack() as stack:
        sessions = {}
        for name in vc.vcenter_list(p["vcenters"]):
            si = vc.connect(name, p["validate_certs"], timeout=30)
            stack.callback(vc.disconnect, si)
            content = si.RetrieveContent()
            uid = content.about.instanceUuid
            require(uid, 21, "The vCenter UUID is missing. Check the configured endpoints.")
            sessions.setdefault(uid.lower(), (name, content))
        require(sessions, 21, "No vCenter is configured. Attach the VMware credential.")
        yield sessions


def report_row(row, timeout):
    def env(name, default=""):
        return os.environ.get("REPORT_DB_" + name) or default
    require(all(env(k) for k in ("HOST", "USER", "PASSWORD")), 22,
            "The report database login is missing. Attach the reader credential.")
    try:
        conn, _ = site_report_db.connect(dict(
            host=env("HOST"), user=env("USER"), password=env("PASSWORD"), port=int(env("PORT", 3309)),
            database=env("NAME", "site_reports"), tls=env("TLS").lower() in ("true", "1", "yes", "on"),
            ca_file=env("CA_FILE"), connect_timeout=timeout, read_timeout=timeout))
        try:
            result = site_vm_rightsize_db.read_vm(conn, row["vc_uuid"], row["vm_uuid"])
            require(result["present"], 22, "The Right-sizing table is missing. Run a full report.")
            return result["row"]
        finally:
            conn.close()
    except Refused:
        raise
    except Exception as exc:
        raise Refused(22, "The report database read failed (%s). Check the reader login and table." % type(exc).__name__)


def locate(sessions, row):
    vc_id, vm_id = key(row)
    require(vc_id in sessions, 23, "The vCenter UUID is unknown. Check the configured vCenters.")
    name, content = sessions[vc_id]
    matches = content.searchIndex.FindAllByUuid(None, row["vm_uuid"], True, True)
    require(len(matches or []) == 1, 23, "The VM is missing or ambiguous. Verify both instance UUIDs.")
    return name, content, matches[0]


def wait_for(predicate, seconds, strict=False):
    end = time.monotonic() + seconds
    while True:
        if predicate():
            # A late observation must never authorize the resize.
            return not strict or time.monotonic() <= end
        left = end - time.monotonic()
        if left <= 0:
            return False
        time.sleep(min(2, left))


def spec(cfg, target, write=False):
    cpu, mem = size_of(cfg)
    fields = {}
    if write:
        require(cfg.changeVersion, 11, "vCenter did not return a configuration version. Check the VM.")
        fields["changeVersion"] = cfg.changeVersion
    if cpu != target[0]:
        fields["numCPUs"] = target[0]
    if mem != target[1]:
        fields["memoryMB"] = target[1]
    return vc.vim.vm.ConfigSpec(**fields)


def admission(content, vm, cfg, runtime, row, timeout):
    host = runtime.host
    require(host and host.runtime.connectionState == "connected" and not host.runtime.inMaintenanceMode,
            24, "The host is unavailable. Check maintenance and placement.")
    options = host.parent.environmentBrowser.QueryConfigOption(cfg.version, host)
    guest = next((g for g in options.guestOSDescriptor if g.id == cfg.guestId), None)
    cpu, mem = row["new_cpu"], row["new_memory_mb"]
    cores = cfg.hardware.numCoresPerSocket
    require(guest and cpu <= guest.supportedMaxCPUs and guest.supportedMinMemMB <= mem <= guest.supportedMaxMemMB
            and (getattr(cfg.hardware, "autoCoresPerSocket", False) or
                 (cpu // cores <= guest.numSupportedPhysicalSockets and cores <= guest.numSupportedCoresPerSocket)),
            24, "The guest or host cannot take this size. Check CPU, sockets and memory.")
    method, reason = mode(cfg, runtime.powerState, cpu, mem, guest)
    rights = []
    if cpu != cfg.hardware.numCPU:
        rights.append("VirtualMachine.Config.CPUCount")
    if mem != cfg.hardware.memoryMB:
        rights.append("VirtualMachine.Config.Memory")
    if method == "shutdown":
        rights.extend(["VirtualMachine.Interact.PowerOff", "VirtualMachine.Interact.PowerOn"])
    allowed = content.authorizationManager.HasPrivilegeOnEntity(vm, content.sessionManager.currentSession.key, rights)
    require(len(allowed) == len(rights) and all(allowed), 25, "The VM permissions are incomplete. Check the vCenter role.")
    task = content.vmCompatibilityChecker.CheckVmConfig(spec(cfg, (cpu, mem)), vm, host, vm.resourcePool, [])
    require(wait_for(lambda: task.info.state in ("success", "error"), timeout), 21,
            "The placement check timed out. Check vCenter tasks.")
    info = task.info
    require(info.state == "success" and info.result, 21, "The placement check returned no result. Check vCenter tasks.")
    require(not any(r.error for r in info.result), 24,
            "vCenter refused the configuration. Check capacity and placement.")
    return method, reason


def inspect(sessions, p, req, row, history, applying=False):
    report = None
    if not applying and req["restore_job"] is None:
        report = report_row(row, p["db_timeout"])
    name, content, vm = locate(sessions, row)
    cfg, guest, runtime = vm.config, vm.guest, vm.runtime
    require(cfg and (cfg.instanceUuid or "").lower() == key(row)[1]
            and (not report or not report["vm_moref"] or report["vm_moref"] == vm._moId),
            23, "The VM identity changed. Refresh Right-sizing.")
    groups = protected(cfg, guest, p)
    check_config(cfg, runtime, row)
    require(not any(t.info.state in ("queued", "running") for t in vm.recentTask), 11,
            "The VM has an active task. Wait until it finishes.")
    if not applying:
        windows = cfg.guestId.lower().startswith("win") or "windows" in cfg.guestFullName.lower()
        lane, run_at = targets(req, row, report, history, size_of(cfg), p, windows)
        row = dict(row, lane=lane, run_at=run_at)
    method, reason = admission(content, vm, cfg, runtime, row, p["task_timeout"])
    cpu, mem = size_of(cfg)
    facts = dict(row, moid=vm._moId, power=runtime.powerState, old_cpu=cpu, old_memory_mb=mem,
                 cores_per_socket=cfg.hardware.numCoresPerSocket, auto_cores_per_socket=bool(
                     getattr(cfg.hardware, "autoCoresPerSocket", False)), cpu_hot_add=bool(cfg.cpuHotAddEnabled),
                 memory_hot_add=bool(cfg.memoryHotAddEnabled), mode=method,
                 cpu_reservation=cfg.cpuAllocation.reservation, cpu_limit=cfg.cpuAllocation.limit,
                 memory_reservation=cfg.memoryAllocation.reservation, memory_limit=cfg.memoryAllocation.limit,
                 partner_groups=groups)
    if applying:
        return vm, facts
    warnings = [] if p["groups"] else [UNKNOWN_PARTNERS]
    if vm.snapshot:
        warnings.append("The VM has a snapshot.")
    if cfg.keyId or any(type(d).__name__.split(".")[-1] == "VirtualTPM" for d in cfg.hardware.device):
        warnings.append("The VM uses encryption or a vTPM.")
    return vm, dict(facts, vcenter=name, name=cfg.name, change_version=cfg.changeVersion,
                    mode_reason=reason, warnings=warnings)


def plan_rows(sessions, p, req, history, applying=False):
    rows, refused = [], []
    partners([], p["groups"])
    for row in req["vms"]:
        try:
            _, candidate = inspect(sessions, p, req, row, history, applying=applying)
            rows.append(candidate)
        except Refused as exc:
            if exc.code in ("SA-RESIZE-21", "SA-RESIZE-22"):
                raise
            name = "" if exc.code == "SA-RESIZE-23" else locate(sessions, row)[2].name
            refused.append(dict(vc_uuid=row["vc_uuid"], vm_uuid=row["vm_uuid"], name=name,
                                code=exc.code, why=exc.why))
    partners(rows, p["groups"])
    return rows, refused
