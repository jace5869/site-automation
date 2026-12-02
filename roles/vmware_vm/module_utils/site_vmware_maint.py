# -*- coding: utf-8 -*-
"""ESXi maintenance mode, shared by VMware - certificate request (site_vmware_certs: SA-VMCERT-04 to -07) and VMware - host
maintenance mode (site_vmware_host_maint: SA-HOSTMM-xx). Enter only when every running VM can move: a fully automated DRS
cluster with another healthy host and the memory for them (vCLS and powered-off VMs aside). vSAN-aware, never powers a VM
off, bounded by a timeout (the task is cancelled). Exit only a host that is connected and healthy. Each function takes the
job's own error codes (codes: host, evacuate, enter, exit) and its coded(code, detail) for the one-line message."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

import time

try:
    from pyVmomi import vim
    HAS_PYVMOMI = True
except ImportError:
    HAS_PYVMOMI = False

CERT_CODES = {"host": "SA-VMCERT-04", "evacuate": "SA-VMCERT-05", "enter": "SA-VMCERT-06", "exit": "SA-VMCERT-07"}


def _codes(codes):
    out = dict(CERT_CODES)
    out.update(codes or {})
    return out


def _coded():
    try:
        from ansible.module_utils.site_vmware_cert_verify import coded_error
    except ImportError:                                  # the tests: plugins/module_utils on sys.path
        from site_vmware_cert_verify import coded_error  # type: ignore
    return coded_error


def fault_text(e):
    """A vSphere fault (or any error) as one line. A missing privilege is named: that is what to grant."""
    pid = getattr(e, "privilegeId", None)
    if pid:
        return "the vCenter account lacks the privilege %s" % pid
    msg = getattr(e, "msg", None) or str(e)
    msg = " ".join(str(msg).split())
    name = type(e).__name__.split(".")[-1]
    return "%s: %s" % (name, msg) if msg and name not in msg else (msg or name)


def _safe_attr(obj, *names, **kw):
    """Safely traverse pyVmomi attributes, swallowing SOAP faults such as ManagedObjectNotFound."""
    default = kw.get("default")
    cur = obj
    for n in names:
        if cur is None:
            return default
        try:
            cur = getattr(cur, n)
        except Exception:                           # noqa: BLE001
            return default
    return default if cur is None else cur


def is_vcls_vm(vm):
    """True for vSphere Cluster Services (vCLS) agent VMs, which vCenter handles automatically."""
    name = str(_safe_attr(vm, "name", default="") or "")
    if name.startswith("vCLS-"):
        return True
    ext = str(_safe_attr(vm, "config", "managedBy", "extensionKey", default="") or "").lower()
    return "vcls" in ext or "vlcm" in ext


def host_running_vms(h):
    """Powered-on, non-template, non-vCLS VMs currently running on ESXi host h."""
    out = []
    for v in getattr(h, "vm", None) or []:
        if bool(getattr(getattr(v, "config", None), "template", False)):
            continue
        if str(getattr(getattr(v, "runtime", None), "powerState", "") or "") != "poweredOn":
            continue
        if is_vcls_vm(v):
            continue
        out.append(v)
    return out


def _vm_mem_mb(v):
    qs = getattr(getattr(v, "summary", None), "quickStats", None)
    used = int(getattr(qs, "hostMemoryUsage", 0) or 0)
    if used > 0:
        return used
    return int(getattr(getattr(getattr(v, "config", None), "hardware", None), "memoryMB", 0) or 0)


def check_evacuation_ready(h, codes=None, coded=None):
    """Verify whether host h can safely enter maintenance mode without powering off any VM.
    Returns (ok, code, reason_or_state). codes / coded: the job's own error codes and their one-line message
    (default: the certificate request's)."""
    codes, coded = _codes(codes), coded or _coded()
    rt = getattr(h, "runtime", None)
    conn = str(getattr(rt, "connectionState", "") or "")
    if conn != "connected":
        return False, codes["host"], coded(codes["host"], "host %s is %s in vCenter" % (h.name, conn or "unknown"))
    if bool(getattr(rt, "inMaintenanceMode", False)):
        return True, "", "already in"
    running = host_running_vms(h)
    if not running:
        return True, "", ""
    vm_names = ", ".join(str(getattr(v, "name", "?")) for v in running[:5])
    if len(running) > 5:
        vm_names += ", +%d more" % (len(running) - 5)
    parent = getattr(h, "parent", None)
    drs_cfg = getattr(getattr(parent, "configurationEx", None), "drsConfig", None)
    if drs_cfg is None:
        return False, codes["evacuate"], coded(
            codes["evacuate"],
            "host %s has %d running VM(s) (%s) and is not in a DRS cluster (never powers VMs off)" % (h.name, len(running), vm_names),
        )
    drs_on = bool(getattr(drs_cfg, "enabled", False))
    drs_mode = str(getattr(drs_cfg, "defaultVmBehavior", "") or "")
    if not drs_on or drs_mode != "fullyAutomated":
        return False, codes["evacuate"], coded(
            codes["evacuate"],
            "host %s has %d running VM(s) (%s) and cluster DRS is %s (must be enabled + fullyAutomated)"
            % (h.name, len(running), vm_names, drs_mode if drs_on else "disabled"),
        )
    others = [
        oh for oh in (getattr(parent, "host", None) or [])
        if getattr(oh, "name", "") != h.name
        and str(getattr(getattr(oh, "runtime", None), "connectionState", "") or "") == "connected"
        and not bool(getattr(getattr(oh, "runtime", None), "inMaintenanceMode", False))
        and not bool(getattr(getattr(oh, "runtime", None), "inQuarantineMode", False))
    ]
    if not others:
        return False, codes["evacuate"], coded(
            codes["evacuate"],
            "host %s has %d running VM(s) (%s) and no other healthy non-maintenance host in cluster %s"
            % (h.name, len(running), vm_names, getattr(parent, "name", "?")),
        )
    needed_mb = sum(_vm_mem_mb(v) for v in running)
    if needed_mb <= 0:
        needed_mb = int(getattr(getattr(getattr(h, "summary", None), "quickStats", None), "overallMemoryUsage", 0) or 0)
    total_other_hw = 0
    free_other_mb = 0
    for oh in others:
        hw_bytes = int(getattr(getattr(getattr(oh, "summary", None), "hardware", None), "memorySize", 0) or 0)
        if hw_bytes > 0:
            total_other_hw += hw_bytes
            used_mb = int(getattr(getattr(getattr(oh, "summary", None), "quickStats", None), "overallMemoryUsage", 0) or 0)
            free_other_mb += max(0, (hw_bytes // (1024 * 1024)) - used_mb)
    if total_other_hw > 0 and needed_mb > 0 and free_other_mb < needed_mb:
        return False, codes["evacuate"], coded(
            codes["evacuate"],
            "host %s needs %d MB to evacuate %d running VM(s) (%s), but cluster peers only have %d MB free"
            % (h.name, needed_mb, len(running), vm_names, free_other_mb),
        )
    return True, "", ""


def vsan_maintenance_spec(h, vsan_mode):
    """Build MaintenanceSpec with vSAN object evacuation mode when vSAN is enabled on the cluster/host."""
    cluster_vsan = bool(_safe_attr(h, "parent", "configurationEx", "vsanConfigInfo", "enabled", default=False))
    host_vsan = bool(_safe_attr(h, "configManager", "vsanSystem", "config", "enabled", default=False))
    cfg_vsan = bool(_safe_attr(h, "config", "vsanHostConfig", "enabled", default=False))
    if not (cluster_vsan or host_vsan or cfg_vsan):
        return None
    if HAS_PYVMOMI:
        return vim.host.MaintenanceSpec(vsanMode=vim.vsan.host.DecommissionMode(objectAction=vsan_mode))
    return {"vsanMode": {"objectAction": vsan_mode}}


def _wait_task(task, timeout, sleep=time.sleep, clock=time.time):
    deadline = clock() + max(1, int(timeout))
    while str(getattr(task.info, "state", "")) in ("queued", "running"):
        if clock() >= deadline:
            try:
                task.CancelTask()
            except Exception:                   # noqa: BLE001
                pass
            return False, "timed out after %d s" % int(timeout)
        sleep(2)
    if str(getattr(task.info, "state", "")) == "error":
        return False, fault_text(task.info.error)
    return True, ""


def enter_maintenance_one(h, vsan_mode="ensureObjectAccessibility", timeout=1800, check_mode=False, sleep=time.sleep, clock=time.time,
                          codes=None, coded=None):
    """Enter maintenance mode on one ESXi host (vSAN-aware, never powers off VMs)."""
    codes, coded = _codes(codes), coded or _coded()
    running_cnt = len(host_running_vms(h))
    ok, code, why = check_evacuation_ready(h, codes, coded)
    if why == "already in":
        return {
            "name": h.name, "status": "already in", "changed": False, "code": "",
            "detail": "already in maintenance mode", "vsan_enabled": False, "running_vms": running_cnt,
        }
    if not ok:
        return {
            "name": h.name, "status": "failed", "changed": False, "code": code,
            "detail": why, "vsan_enabled": False, "running_vms": running_cnt,
        }
    spec = vsan_maintenance_spec(h, vsan_mode)
    vsan_on = spec is not None
    if check_mode:
        return {
            "name": h.name, "status": "would enter", "changed": False, "code": "",
            "detail": "would enter maintenance mode%s" % (" (vSAN: %s)" % vsan_mode if vsan_on else ""),
            "vsan_enabled": vsan_on, "running_vms": running_cnt,
        }
    try:
        if spec is not None:
            task = h.EnterMaintenanceMode_Task(timeout=int(timeout), evacuatePoweredOffVms=False, maintenanceSpec=spec)
        else:
            task = h.EnterMaintenanceMode_Task(timeout=int(timeout), evacuatePoweredOffVms=False)
        done_ok, err = _wait_task(task, timeout, sleep=sleep, clock=clock)
        if not done_ok:
            return {
                "name": h.name, "status": "failed", "changed": False, "code": codes["enter"],
                "detail": coded(codes["enter"], "enter maintenance mode on %s failed: %s" % (h.name, err)),
                "vsan_enabled": vsan_on, "running_vms": running_cnt,
            }
    except Exception as e:                      # noqa: BLE001
        return {
            "name": h.name, "status": "failed", "changed": False, "code": codes["enter"],
            "detail": coded(codes["enter"], "enter maintenance mode on %s failed: %s" % (h.name, fault_text(e))),
            "vsan_enabled": vsan_on, "running_vms": running_cnt,
        }
    if not bool(getattr(h.runtime, "inMaintenanceMode", False)):
        return {
            "name": h.name, "status": "failed", "changed": False, "code": codes["enter"],
            "detail": coded(codes["enter"], "host %s did not report inMaintenanceMode=true after task completed" % h.name),
            "vsan_enabled": vsan_on, "running_vms": running_cnt,
        }
    return {
        "name": h.name, "status": "entered", "changed": True, "code": "",
        "detail": "entered maintenance mode%s" % (" (vSAN: %s)" % vsan_mode if vsan_on else ""),
        "vsan_enabled": vsan_on, "running_vms": running_cnt,
    }


def host_healthy_for_exit(h, timeout=0, sleep=time.sleep, clock=time.time):
    """Waits for vCenter to call host h connected, powered on and green (1.148.5's check, in site_vmware_cert_verify)."""
    try:
        from ansible.module_utils.site_vmware_cert_verify import host_healthy_for_exit as healthy
    except ImportError:                                  # the tests: plugins/module_utils on sys.path
        from site_vmware_cert_verify import host_healthy_for_exit as healthy  # type: ignore
    return healthy(h, timeout, sleep, clock)


def maintenance_privilege(content, h):
    """True when this vCenter session holds Host.Config.Maintenance on host h (1.148.5's check, in site_vmware_cert_verify)."""
    try:
        from ansible.module_utils.site_vmware_cert_verify import maintenance_privilege as granted
    except ImportError:                                  # the tests: plugins/module_utils on sys.path
        from site_vmware_cert_verify import maintenance_privilege as granted  # type: ignore
    return granted(content, h)


def exit_maintenance_one(h, timeout=1800, check_mode=False, sleep=time.sleep, clock=time.time, codes=None, coded=None):
    """Exit maintenance mode on one ESXi host only when connected and healthy."""
    codes, coded = _codes(codes), coded or _coded()
    if not bool(getattr(getattr(h, "runtime", None), "inMaintenanceMode", False)):
        return {
            "name": h.name, "status": "not in maintenance", "changed": False, "code": "",
            "detail": "host is not in maintenance mode",
        }
    ok, why = host_healthy_for_exit(h, 0 if check_mode else timeout, sleep, clock)
    if not ok:
        return {
            "name": h.name, "status": "failed", "changed": False, "code": codes["exit"],
            "detail": coded(codes["exit"], "refused to exit maintenance mode on %s: %s" % (h.name, why)),
        }
    if check_mode:
        return {
            "name": h.name, "status": "would exit", "changed": False, "code": "",
            "detail": "would exit maintenance mode",
        }
    try:
        task = h.ExitMaintenanceMode_Task(timeout=int(timeout))
        done_ok, err = _wait_task(task, timeout, sleep=sleep, clock=clock)
        if not done_ok:
            return {
                "name": h.name, "status": "failed", "changed": False, "code": codes["exit"],
                "detail": coded(codes["exit"], "exit maintenance mode on %s failed: %s" % (h.name, err)),
            }
    except Exception as e:                      # noqa: BLE001
        return {
            "name": h.name, "status": "failed", "changed": False, "code": codes["exit"],
            "detail": coded(codes["exit"], "exit maintenance mode on %s failed: %s" % (h.name, fault_text(e))),
        }
    if bool(getattr(h.runtime, "inMaintenanceMode", False)):
        return {
            "name": h.name, "status": "failed", "changed": False, "code": codes["exit"],
            "detail": coded(codes["exit"], "host %s remained inMaintenanceMode=true after exit task" % h.name),
        }
    return {
        "name": h.name, "status": "exited", "changed": True, "code": "",
        "detail": "exited maintenance mode",
    }
