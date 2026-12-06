#!/usr/bin/python
# -*- coding: utf-8 -*-
"""Deploy one VM from a vCenter template: clone, set CPU and memory, guest customization (host
name, DHCP), power on, and wait for the customization result and an IP address. pyVmomi only (the
vmware.vmware collection needs it anyway), in steps, so each one can be checked and reported."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

DOCUMENTATION = r'''
module: site_vmware_deploy
short_description: Deploy a VM from a template (clone, size, customize, power on)
description:
  - Finds the template in the credential's vCenter and the ones in vcenters (one match, or name the
    vCenter), refuses when a VM with the name already exists in any of them, then clones it powered
    off, sets CPU, memory and notes, applies guest customization (Linux - host name, DNS domain,
    every network adapter on DHCP - or a customization specification from vCenter, with its
    computer name set to the host name), powers it on, and waits for vCenter's customization result
    and for an IPv4 address from VMware Tools.
  - Check mode resolves everything (template, cluster, datastore, folder) and builds nothing.
  - The VM carries its ticket on the first line of its notes from the clone on (NUMBER - building
    DATE; built once it is up and its customization result is in, failed when that failed), the
    annotation under it. Run again for the same ticket, a VM it built is left as it is, one it started
    and did not finish (cloned, not yet powered on) is finished where it is, one whose customization
    failed is refused - the job picks up where it stopped. The mark of older releases
    ([site-automation ticket=NUMBER state=built]) is read the same way. A VM whose notes are an older
    release's without a mark (Deployed from ... for NUMBER) is left as it is when it is powered on (or
    existing_ok), and refused when it is off (whether it was finished cannot be told).
  - The new VM's name is free in every vCenter of the job, compared in any case.
  - vCenter's address and account come from VMWARE_HOST, VMWARE_USER, VMWARE_PASSWORD (and
    VMWARE_PORT), as a "VMware vCenter" credential in AAP gives them.
options:
  name: {description: The new VM's name (also its host name unless hostname is set)., type: str, required: true}
  template: {description: The template's name in vCenter., type: str, required: true}
  vcenter: {description: The vCenter to deploy in (when the template is in several)., type: str, default: ''}
  vcenters: {description: More vCenters besides the credential's (same account)., type: list, elements: str, default: []}
  datacenter: {description: The datacenter; empty = the template's., type: str, default: ''}
  cluster: {description: The cluster (or a standalone host); empty = the template's., type: str, default: ''}
  datastore: {description: A datastore or datastore cluster (the datastore with the most free space); empty = the template's., type: str, default: ''}
  folder: {description: The VM folder, a path below the datacenter's VM folder (Linux/App); empty = the template's., type: str, default: ''}
  pinned: {description: Recheck the exact placement recorded before approval., type: bool, default: false}
  shortlist: {description: Read alternative placements in check mode., type: bool, default: false}
  clusters_allowed: {description: Allowed cluster names or patterns for the shortlist., type: list, elements: str, default: []}
  datastores_allowed: {description: Allowed datastore names or patterns for the shortlist., type: list, elements: str, default: []}
  datastore_rule: {description: Datastore patterns of the rule matching this VM., type: list, elements: str, default: []}
  require_fit: {description: Require a pinned placement to meet both capacity targets., type: bool, default: false}
  pinned_pct: {description: Approved capacity warning percentages by placement field., type: dict, default: {}}
  datastore_pod: {description: Datastore cluster of the pinned datastore., type: str, default: ""}
  checked_spec: {description: "Template, networks and size recorded by the check.", type: dict, default: {}}
  pinned_ok: {description: Capacity warnings recorded for this VM before approval (unshared - its datastore approved as not shared)., type: list, elements: str, choices: [cluster, datastore, unshared], default: []}
  cluster_candidates: {description: With no cluster - choose among these (names; * and ?) the one with the most memory left with failover_hosts host(s) down, staying under mem_target_pct. Empty = the template's cluster., type: list, elements: str, default: []}
  datastore_candidates: {description: With no datastore - choose among these (names; * and ?) a shared, accessible datastore of the chosen cluster that stays under datastore_max_used_pct with the VM's full size. Empty = the template's datastore., type: list, elements: str, default: []}
  mem_target_pct: {description: Automatic placement - a cluster's memory used with failover_hosts host(s) down stays under this., type: float, default: 80}
  failover_hosts: {description: Automatic placement - hosts to plan as failed in a cluster., type: int, default: 1}
  datastore_max_used_pct: {description: Automatic placement - a datastore stays under this used % with the VM., type: float, default: 85}
  disks_gb: {description: "Disk sizes in GB: the first grows the template's first disk (never shrinks it), the others are added (thin). Empty = the template's disks.", type: list, elements: int, default: []}
  cpu: {description: vCPUs; 0 = as the template., type: int, default: 0}
  memory_mb: {description: Memory in MB; 0 = as the template., type: int, default: 0}
  annotation: {description: "The VM's notes (with a ticket, under its line: CTASK0010009 - built 2026-10-20).", type: str, default: ''}
  existing_ok: {description: "An earlier run built this VM for the ticket (the ticket's own note says so): when a VM with the name exists and its notes name the ticket, it is reported as it is and nothing is built (a ticket of several VMs run again after one failed). Off = an existing name is refused.", type: bool, default: false}
  ticket: {description: "The ticket's number: written in the new VM's notes (the mark a run of the same ticket finds again); with existing_ok, the existing VM's notes must name it.", type: str, default: ''}
  resume: {description: "A VM with the name whose notes carry this ticket's mark: built - reported as it is; started by an earlier run and not finished (building) - finished where it is; its customization failed (failed) - refused. false = only existing_ok (the ticket's note) leaves one as it is.", type: bool, default: true}
  folders_allowed: {description: "The folders a VM may go in (vm_deploy_folders; * and ?): the folder found is checked against them - a path below the VM folder, or a name for a pattern without /.", type: list, elements: str, default: []}
  template_folders: {description: "The folders a template may be taken from (vm_deploy_template_folders; * and ?, as folders_allowed): a template of that name elsewhere is not used - only elsewhere, refused. Empty = anywhere.", type: list, elements: str, default: []}
  datastore_exclude: {description: "Datastores never chosen for this VM (names; * and ?) - e.g. the ones kept for SQL servers.", type: list, elements: str, default: []}
  datastore_planned: {description: "GB reserved for earlier VMs by vCenter|datacenter|datastore. A bare datastore name also works.", type: dict, default: {}}
  hostname: {description: The guest's host name; empty = name., type: str, default: ''}
  domain: {description: The DNS domain for Linux customization., type: str, default: localdomain}
  customization_spec: {description: A customization specification in vCenter (needed for Windows templates)., type: str, default: ''}
  customize: {description: Apply guest customization at all., type: bool, default: true}
  boot_from_network: {description: The template has no operating system yet and installs it itself - it boots from the network (PXE, e.g. an MECM task sequence) or from its CD / ISO (e.g. a kickstart) - no guest customization, no waiting for an IP address; the network adapters' MAC addresses are returned (to import the computer in MECM)., type: bool, default: false}
  guestinfo: {description: "Values for the guest to read, set as the VM's guestinfo.<key> settings (e.g. {hostname: app01}: a kickstart or a task sequence reads it with VMware Tools - vmtoolsd --cmd 'info-get guestinfo.hostname').", type: dict, default: {}}
  power_on: {description: Power the VM on., type: bool, default: true}
  wait_customization: {description: Seconds to wait for the customization result., type: int, default: 900}
  wait_ip: {description: Seconds to wait for an IPv4 address (0 = do not wait)., type: int, default: 600}
  task_timeout: {description: Seconds for the clone itself., type: int, default: 3600}
  validate_certs: {description: Check vCenter's certificate., type: bool, default: true}
author: site automation
'''

RETURN = r'''
vm:
  description: What was deployed (or, in check mode, would be).
  type: dict
  returned: always
  sample: {name: app01, moid: vm-1042, vcenter: vc01.example.mil, datacenter: DC1, cluster: CL1, host: esx03.example.mil,
           datastore: ds01, folder: /DC1/vm/Linux, template: rhel9-gold, cpu: 4, memory_gb: 16, power: poweredOn,
           customization: succeeded, hostname: app01, ip: 203.0.113.15, created: true}
notes:
  description: Things to know (a network adapter not connected at power on, no IP yet ...).
  type: list
  returned: always
issues:
  description: The notes that mean something did not finish though the VM is built (no IP in time, no customization
    result, the guest's name not applied, no network at power on, guestinfo not set).
  type: list
  returned: success
'''

from contextlib import contextmanager
import fnmatch
import re
import time

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.site_vcenters import ReadOnce, connect, disconnect, vcenter_list, vm_properties

try:
    from pyVmomi import vim, vmodl
    HAS_PYVMOMI = True
except ImportError:
    HAS_PYVMOMI = False


# the privileges a deploy uses, as the vSphere Client shows them in a role (Administration > Roles)
PRIVILEGES = {
    "VirtualMachine.Provisioning.DeployTemplate": "Virtual machine > Provisioning > Deploy template",
    "VirtualMachine.Provisioning.Customize": "Virtual machine > Provisioning > Customize guest",
    "VirtualMachine.Provisioning.ReadCustSpecs": "Virtual machine > Provisioning > Read customization specifications",
    "VirtualMachine.Inventory.CreateFromExisting": "Virtual machine > Inventory > Create from existing",
    "VirtualMachine.Config.CPUCount": "Virtual machine > Change configuration > Change CPU count",
    "VirtualMachine.Config.Memory": "Virtual machine > Change configuration > Change memory",
    "VirtualMachine.Config.Annotation": "Virtual machine > Change configuration > Set annotation",
    "VirtualMachine.Config.AddNewDisk": "Virtual machine > Change configuration > Add new disk",
    "VirtualMachine.Config.DiskExtend": "Virtual machine > Change configuration > Extend virtual disk",
    "VirtualMachine.Config.AdvancedConfig": "Virtual machine > Change configuration > Advanced configuration",
    "VirtualMachine.Interact.PowerOn": "Virtual machine > Interaction > Power on",
    "Resource.AssignVMToPool": "Resource > Assign virtual machine to resource pool",
    "Datastore.AllocateSpace": "Datastore > Allocate space",
    "Network.Assign": "Network > Assign network",
    "Cryptographer.Clone": "Cryptographic operations > Clone",
    "Cryptographer.EncryptNew": "Cryptographic operations > Encrypt new",
    "Cryptographer.RegisterVM": "Cryptographic operations > Register VM",
    "Cryptographer.RegisterHost": "Cryptographic operations > Register host",
    "Cryptographer.AddDisk": "Cryptographic operations > Add disk",
}


def fault_text(e):
    """A vSphere fault (or any error) as one line. A missing privilege is named: that is what to grant -
    as the role editor shows it, on which object (by name), and for an encrypted template why."""
    pid = getattr(e, "privilegeId", None)
    if pid:
        obj = getattr(e, "object", None)
        where = ""
        if obj is not None:
            moid = getattr(obj, "_moId", "")
            try:
                name = obj.name
            except Exception:  # the fault's object may not be readable
                name = ""
            where = " on %s" % (("%s (%s)" % (name, moid)) if name and name != moid else moid)
        ui = PRIVILEGES.get(pid, "")
        moid = getattr(obj, "_moId", "") if obj is not None else ""
        why = (" - the template is encrypted (it has a vTPM, or encrypted disks): its deploy needs the Cryptographic operations "
               "privileges in docs/VM_DEPLOY_GUIDE.md" if pid.startswith("Cryptographer.") else
               # every role has System.View: lacking it means no permission on that object at all
               (" - the account has no role on that object at all (every role, Read-only too, includes this one): its permission "
                "is set on a parent without Propagate to children, or the object has its own (e.g. No access)"
                + ("; it is an ESXi host - the deploy reads the hosts of the cluster it builds in, and the host the template is "
                   "registered on: give the role on those clusters with Propagate to children ticked" if moid.startswith("host-") else ""))
               if pid in ("System.View", "System.Read") else "")
        return "the vCenter account lacks the privilege %s%s%s%s" % (pid, (" (%s)" % ui) if ui else "", where, why)
    msg = getattr(e, "msg", None) or str(e)
    msg = " ".join(str(msg).split())
    name = type(e).__name__.split(".")[-1]
    return "%s: %s" % (name, msg) if msg and name not in msg else (msg or name)


def pick_ipv4(addresses):
    """The address to report: the first IPv4 that is not link-local or loopback ('' when none)."""
    for a in addresses or []:
        a = str(a)
        if a.count(".") == 3 and not a.startswith(("169.254.", "127.")):
            return a
    return ""


def _tnorm(name):
    """A template name as people type it: case, spaces and the spaces around a dash do not count."""
    return re.sub(r"\s*-\s*", "-", re.sub(r"\s+", " ", str(name or "").strip().lower()))


def _match(name, patterns):
    return any(fnmatch.fnmatchcase(str(name).lower(), str(p).strip().lower()) for p in patterns or [] if str(p).strip())


def find_cluster(want, clusters, hosts=(), vcenters=(), datacenter=""):
    """The cluster named `want` among the datacenter's, pure: clusters [names], hosts [(host name, its
    cluster's name)], vcenters [names] -> (the cluster's name or None, a note or the error). The exact
    name first; else the one written in other case (when only one is). Not found: what the name is
    instead (a vCenter, an ESXi host, the datacenter) and the clusters there are."""
    w = str(want or "").strip()
    if w in clusters:
        return w, ""
    same = sorted({c for c in clusters if c.lower() == w.lower()})
    if len(same) == 1:
        return same[0], "cluster %s is written %r in vCenter" % (w, same[0])
    def same_host(a, b):                       # a name, with or without its domain (and a vCenter's :port)
        a, b = str(a or "").strip().lower(), str(b or "").strip().lower()
        b = b.split(":")[0] if b.count(":") == 1 else b
        if not a or not b:
            return False
        named = not re.match(r"^[\d.:]+$", b)   # an IP address only as it is
        return a == b or (named and a.split(".")[0] == b.split(".")[0])
    lw = w.lower()
    why = ""
    if any(same_host(lw, v) for v in vcenters or []):
        why = "%s is a vCenter, not a cluster" % w
    elif lw == str(datacenter or "").lower():
        why = "%s is the datacenter, not a cluster" % w
    else:
        on = [c for h, c in hosts or [] if same_host(lw, h)]
        if on:
            why = "%s is an ESXi host%s, not a cluster" % (w, (" in cluster %s" % on[0]) if on[0] else "")
    there = ("the clusters there: %s" % ", ".join(sorted(clusters, key=str.lower))) if clusters else "it has no cluster"
    msg = "no cluster named %s in datacenter %s%s - %s. The job's output shows where the cluster came from: " \
          "'cluster: ...   (from ...)' (a ticket line, vm_deploy_defaults, vm_deploy_sites or vm_deploy_name_rules)" \
          % (w, datacenter, (": " + why) if why else "", there)
    return None, msg


def rank_clusters(clusters, need_mem, target_pct=80.0, failover=1):
    """Automatic placement, pure: clusters [{name, hosts: [{mem, used, ok}]}] (bytes; ok = connected and
    not in maintenance) -> ranked [{name, pct_after, fits, why}], the most room first. A cluster's
    memory is its usable hosts' memory minus the biggest `failover` of them (a host down must not
    leave the cluster without room); pct_after = (used + need) / that."""
    out = []
    for c in clusters:
        hs = [h for h in c.get("hosts") or [] if h.get("ok")]
        fail = 0 if len(hs) <= 1 else max(0, int(failover))
        cap = sum(h["mem"] for h in hs) - sum(sorted((h["mem"] for h in hs), reverse=True)[:fail])
        used = sum(h["used"] for h in hs)
        details = {"name": c["name"], "target": target_pct, "hosts": len(hs), "down": min(fail, len(hs))}
        if cap <= 0:
            out.append({**details, "pct_after": None, "fits": False, "why": "no usable host (connected, out of maintenance)"})
            continue
        pct = round(100.0 * (used + need_mem) / cap, 1)
        out.append({**details, "pct_after": pct, "fits": pct <= float(target_pct),
                    "why": "memory %s%% used with this VM%s (target %s%%)" % (pct, (" and %d host down" % fail) if fail else "", target_pct)})
    return sorted(out, key=lambda x: (not x["fits"], x["pct_after"] if x["pct_after"] is not None else 1e9))


def rank_datastores(datastores, need_bytes, max_pct=85.0):
    """Automatic placement, pure: datastores [{name, capacity, free, ok, shared}] -> ranked [{name,
    pct_after, fits, why}], the most room first. Only accessible, not in maintenance (ok), shared ones
    fit; pct_after counts the VM's full provisioned size (thin disks at their full size)."""
    out = []
    for d in datastores:
        cap, free = float(d.get("capacity") or 0), float(d.get("free") or 0)
        details = {"name": d["name"], "shared": bool(d.get("shared")), "max": max_pct, "free_gb": free / 1073741824, "capacity_gb": cap / 1073741824}
        if not d.get("ok") or cap <= 0:
            out.append({**details, "pct_after": None, "fits": False, "why": "not accessible, or in maintenance"})
            continue
        pct = round(100.0 * (cap - free + need_bytes) / cap, 1)
        fits = pct <= float(max_pct) and bool(d.get("shared"))
        out.append({**details, "pct_after": pct, "fits": fits,
                    "why": "%s%% used with this VM (at most %s%%)%s" % (pct, max_pct, "" if d.get("shared") else ", not shared")})
    return sorted(out, key=lambda x: (not x["fits"], x["pct_after"] if x["pct_after"] is not None else 1e9))


def cluster_info(cluster):
    return {"name": cluster.name, "hosts": [
        {"mem": h.summary.hardware.memorySize or 0, "used": (h.summary.quickStats.overallMemoryUsage or 0) * 1048576,
         "ok": str(h.runtime.connectionState) == "connected" and not h.runtime.inMaintenanceMode}
        for h in cluster.host or []]}


def datastore_info(ds, cluster, planned, vc="", dc="", require_shared=False):
    summary = ds.summary
    reserved = planned.get("|".join((vc, dc, ds.name)).lower(), planned.get(ds.name.lower(), 0))
    hosts = set(cluster.host or [])
    mounts = {m.key for m in ds.host or [] if m.key in hosts and m.mountInfo.mounted and m.mountInfo.accessible}
    return {"name": ds.name, "capacity": summary.capacity,
            "free": (summary.freeSpace or 0) - reserved,
            "ok": bool(summary.accessible) and str(summary.maintenanceMode or "normal") == "normal",
            "shared": len(mounts) >= 2 or (not require_shared and len(hosts) == 1)}


def pinned_problem(fit, need_disk, warned, pinned_pct):
    ds = fit["datastore"]
    if ds["pct_after"] is None or (not ds["shared"] and "unshared" not in warned):     # approved as not shared, or refused
        why = "%s: %s" % (ds["name"], ds["why"])
    elif ds["free_gb"] * 1073741824 < need_disk:
        why = "%s no longer has room for the full VM" % ds["name"]
    else:
        why = ""
        for key, limit in (("cluster", "target"), ("datastore", "max")):
            item = fit[key]
            if key in warned and key in pinned_pct and item["pct_after"] is not None and item["pct_after"] > pinned_pct[key] + 1:
                why = "%s: %g%% now, %g%% when approved" % (item["name"], item["pct_after"], pinned_pct[key])
                break
            if item["pct_after"] is None or (item["pct_after"] > item[limit] and key not in warned):
                why = "%s %s: %s" % (key, item["name"], item["why"])
                break
    return why + ": run the workflow again: it is checked and approved again" if why else ""


def network_names(nics, template):
    names = []
    groups = None
    for nic in nics:
        try:
            backing = nic.backing
            name = getattr(backing, "deviceName", "")
            key = getattr(getattr(backing, "port", None), "portgroupKey", "")
            if not name and key:
                if groups is None:
                    groups = {net.key: net.name for net in template.network or [] if getattr(net, "key", None)}
                name = groups.get(key, "")
            if not name and not key:
                name = getattr(getattr(backing, "network", None), "name", "")
            names.append(name or "")
        except Exception:  # an unreadable backing never blocks the deploy
            names.append("")
    return names


def plan_disks(existing, wanted_gb):
    """existing [(key, kb, controller key, unit)] in order, wanted_gb [GB, ...] -> (grow (key, kb) or None,
    adds [(controller key, unit, kb)], problems). Disk 1 only grows; the added disks go on disk 1's
    controller, on free units (7 is the controller's own)."""
    problems, grow, adds = [], None, []
    if not wanted_gb:
        return None, [], []
    if not existing:
        return None, [], ["the template has no disk to grow"]
    key, kb, ctrl, _ = existing[0]
    want1 = int(wanted_gb[0]) * 1024 * 1024
    if want1 < kb:
        problems.append("disk 1 cannot shrink: the template's is %d GB, the request %d GB" % (kb // 1048576, int(wanted_gb[0])))
    elif want1 > kb:
        grow = (key, want1)
    used = {u for _, _, c, u in existing if c == ctrl}
    free = [u for u in range(16) if u != 7 and u not in used]
    for gb in wanted_gb[1:]:
        if not free:
            problems.append("no free unit on disk 1's controller for another disk")
            break
        adds.append((ctrl, free.pop(0), int(gb) * 1024 * 1024))
    return grow, adds, problems


def new_disks(adds):
    """The added disks, pure: adds [(controller key, unit, kb)] (plan_disks) -> [{key, controllerKey, unitNumber,
    capacityInKB}]. Each new device gets its own temporary key, negative (-101, -102 ...): vCenter refuses two
    new devices with the same key ('Cannot add multiple devices using the same device key') - left unset, every
    one is 0."""
    return [{"key": -101 - i, "controllerKey": ctrl, "unitNumber": unit, "capacityInKB": kb} for i, (ctrl, unit, kb) in enumerate(adds)]


# the ticket's mark in a VM's notes: their first line, "CTASK0010009 - built 2026-10-20" (the VMs created report,
# site_vmware_vm_created, reads it too); older releases wrote "[site-automation ticket=CTASK0010009 state=built]"
STATUS = re.compile(r"^(\S+) - (building|built|failed) (\d{4}-\d{2}-\d{2})[ \t]*$", re.M)
MARK = re.compile(r"\[site-automation ticket=(\S+) state=(building|built|failed)\]")


def with_mark(annotation, ticket, state, day=None):
    """The VM's notes: the ticket's line first (state, and the day - UTC - it was written), the annotation
    under it; any earlier mark taken out."""
    lines = [MARK.sub("", ln).rstrip() for ln in str(annotation or "").splitlines() if not STATUS.match(ln)]
    body = "\n".join(lines).strip("\n")
    head = "%s - %s %s" % (ticket, state, day or time.strftime("%Y-%m-%d", time.gmtime()))
    return head + ("\n" + body if body else "")


def read_mark(annotation, ticket):
    """What a VM's notes say about the ticket -> 'built' / 'building' / 'failed' (its mark, this release's or an older
    one's: built and checked; cloned, not finished; built, its customization failed), 'legacy' (the notes a release
    before the marks wrote: 'Deployed from TEMPLATE for NUMBER by ...' - never the number written anywhere else),
    '' (another ticket's, or none). The number exactly, never a longer one that starts with it."""
    t, a = str(ticket or "").strip().lower(), str(annotation or "")
    if not t:
        return ""
    marks = [(num, state) for num, state, _ in STATUS.findall(a)] + MARK.findall(a)
    for num, state in marks:
        if num.lower() == t:
            return state
    if marks:
        return ""
    return "legacy" if re.match(r"deployed from \S.* for %s by " % re.escape(t), a.strip().lower()) else ""


def plan_resume(template_disks, vm_disks, wanted_gb):
    """A VM an earlier run cloned and did not finish: the disks still to do -> plan_disks' (grow, adds, problems)
    against the VM's own disks. The disks it has beyond the template's are the ones added already."""
    if not wanted_gb:
        return None, [], []
    done = max(0, len(vm_disks) - len(template_disks))
    return plan_disks(vm_disks, [wanted_gb[0]] + list(wanted_gb[1 + done:]))


def folder_ok(path, name, patterns):
    """The folder found is one of patterns (vm_deploy_folders): its path below the VM folder ('Linux/App'), or its
    name for a pattern without '/'. No patterns: any."""
    pats = [str(x).strip().strip("/") for x in patterns or [] if str(x).strip()]
    if not pats:
        return True
    rel = str(path or "").strip("/")
    return any(fnmatch.fnmatchcase(rel.lower(), x.lower()) or ("/" not in x and fnmatch.fnmatchcase(str(name).lower(), x.lower()))
               for x in pats)


def is_windows(guest_id):
    return str(guest_id or "").lower().startswith("win")


def _all(content, objtype, root=None):
    v = content.viewManager.CreateContainerView(root or content.rootFolder, [objtype], True)
    try:
        return list(v.view)
    finally:
        v.Destroy()


def _datacenter(obj):
    x = obj
    while x is not None and not isinstance(x, vim.Datacenter):
        x = getattr(x, "parent", None)
    return x


def _folder_path(f):
    names = []
    while f is not None and not isinstance(f, vim.Datacenter):
        names.append(f.name)
        f = getattr(f, "parent", None)
    return "/" + "/".join(([f.name] if f is not None else []) + list(reversed(names)))


def placement_shortlist(copies, vm, p, need_mem, need_disk, planned, notes):
    """Measure candidates independently. A failed optional inventory read must not lose the plan."""
    out = {"clusters": [], "datastores": {}, "folders": {}}
    clusters, locations = [], {}
    failures = set()

    @contextmanager
    def reading(vc):
        try:
            yield
        except Exception as exc:
            failures.add("%s: %s" % (vc, fault_text(exc)))

    for vc, content, template, name in copies:
        if name != vm["template"]:
            continue
        with reading(vc):
            dc = _datacenter(template)
            key = (vc, dc.name)
            rel = _folder_path(template.parent)[len("/%s/vm" % dc.name):].strip("/")
            if key in locations or not folder_ok(rel, template.parent.name, p["template_folders"]):
                continue
            locations[key] = (content, dc)
            for cr in _all(content, vim.ComputeResource, dc.hostFolder):
                with reading(vc):
                    if p["clusters_allowed"] and not _match(cr.name, p["clusters_allowed"]):
                        continue
                    row = rank_clusters([cluster_info(cr)], need_mem, p["mem_target_pct"], p["failover_hosts"])[0]
                    row.update(vcenter=vc, datacenter=dc.name,
                               group="plan" if key == (vm["vcenter"], vm["datacenter"]) else "outside")
                    clusters.append((row, cr))

    def order(item):
        r = item[0]
        return (not r["fits"], r["pct_after"] if r["pct_after"] is not None else float("inf"),
                r["vcenter"], r["datacenter"], r["name"])

    for row, cr in sorted(clusters, key=order)[:40]:
        out["clusters"].append(row)
        vc, dc_name = row["vcenter"], row["datacenter"]
        content, dc = locations[(vc, dc_name)]
        key = "|".join((vc, dc_name))
        if key not in out["folders"]:
            folders = []
            with reading(vc):
                for folder in [dc.vmFolder] + _all(content, vim.Folder, dc.vmFolder):
                    with reading(vc):
                        rel = _folder_path(folder)[len("/%s/vm" % dc_name):].strip("/")
                        if folder_ok(rel, folder.name, p["folders_allowed"]):
                            folders.append(rel or "/")
            out["folders"][key] = sorted(set(folders))[:60]
        datastores = []
        with reading(vc):
            for ds in cr.datastore or []:
                with reading(vc):
                    if (all(not pats or _match(ds.name, pats) for pats in (p["datastores_allowed"], p["datastore_rule"]))
                            and not _match(ds.name, p["datastore_exclude"])):
                        datastores.append(datastore_info(ds, cr, planned, vc, dc_name))
        out["datastores"][key + "|" + row["name"]] = rank_datastores(datastores, need_disk, p["datastore_max_used_pct"])[:15]
    if failures:
        notes.append("Placement shortlist omitted unreadable inventory: " + ", ".join(sorted(failures)))
    return out


def _existing(vc, v, p):
    """What a VM built earlier is, read from vCenter (the result of a run that builds nothing)."""
    host = v.runtime.host
    hw = v.config.hardware
    nics = [d for d in hw.device if isinstance(d, vim.vm.device.VirtualEthernetCard)]
    # A previous build already occupies this space. Its measured fit adds no new VM.
    fit = {}
    if host is not None and host.parent is not None:
        cluster = host.parent
        fit["cluster"] = rank_clusters([cluster_info(cluster)], 0, p["mem_target_pct"], p["failover_hosts"])[0]
        if v.datastore:
            planned = {str(k).lower(): float(gb) * 1073741824 for k, gb in p["datastore_planned"].items()}
            fit["datastore"] = rank_datastores([datastore_info(v.datastore[0], cluster, planned, vc, _datacenter(v).name)], 0, p["datastore_max_used_pct"])[0]
    return {"name": v.name, "existing": True, "created": False, "template": p["template"], "fit": fit,
            "chosen": dict.fromkeys(("cluster", "datastore", "folder"), "named"), "networks": network_names(nics, v), "vcenter": vc, "datacenter": getattr(_datacenter(v), "name", ""),
            "cluster": host.parent.name if host is not None and host.parent is not None else "", "host": host.name if host is not None else "",
            "datastore": ", ".join(d.name for d in v.datastore or []), "folder": _folder_path(v.parent), "cpu": hw.numCPU,
            "memory_gb": round(hw.memoryMB / 1024.0, 1),
            "disks_gb": [d.capacityInKB // 1048576 for d in hw.device if isinstance(d, vim.vm.device.VirtualDisk)],
            "power": str(v.runtime.powerState), "mac": ", ".join(d.macAddress for d in nics if d.macAddress),
            "ip": pick_ipv4([a for n in (v.guest.net or []) for a in (n.ipAddress or [])] + [v.guest.ipAddress or ""]) if v.guest else "",
            "customization": "-"}


def customization_result(events):
    """vCenter's events of the new VM -> 'succeeded', 'FAILED (the event: its message)' or '' (no result yet). Every kind
    of failure is a CustomizationFailed event (CustomizationUnknownFailure too, whatever its name ends in)."""
    if any(isinstance(e, vim.event.CustomizationSucceeded) for e in events):
        return "succeeded"
    for e in events:
        if isinstance(e, vim.event.CustomizationFailed):
            msg = getattr(e, "fullFormattedMessage", "") or ""
            return "FAILED (%s%s)" % (type(e).__name__.split(".")[-1], (": " + msg) if msg else "")
    return ""


def _wait(task, timeout, what):
    end = time.time() + timeout
    while task.info.state not in (vim.TaskInfo.State.success, vim.TaskInfo.State.error):
        if time.time() > end:
            raise RuntimeError("%s did not finish within %d s (it may still be running in vCenter)" % (what, timeout))
        time.sleep(2)
    if task.info.state == vim.TaskInfo.State.error:
        raise task.info.error
    return task.info.result


def _find_folder(dc, path):
    """A VM folder by path below the datacenter's VM folder: 'Linux/App', '/DC1/vm/Linux/App' or 'App'
    (a unique name anywhere below it)."""
    parts = [p for p in str(path).strip("/").split("/") if p]
    if len(parts) >= 2 and parts[0] == dc.name and parts[1] == "vm":
        parts = parts[2:]
    f = dc.vmFolder
    for p in parts:
        nxt = [c for c in f.childEntity if isinstance(c, vim.Folder) and c.name == p]
        if not nxt:
            return None
        f = nxt[0]
    return f


def main():
    module = AnsibleModule(
        argument_spec=dict(name=dict(type="str", required=True), template=dict(type="str", required=True),
                           vcenter=dict(type="str", default=""), vcenters=dict(type="list", elements="str", default=[]),
                           datacenter=dict(type="str", default=""), cluster=dict(type="str", default=""),
                           datastore=dict(type="str", default=""), folder=dict(type="str", default=""),
                           cpu=dict(type="int", default=0), memory_mb=dict(type="int", default=0),
                           annotation=dict(type="str", default=""), hostname=dict(type="str", default=""),
                           existing_ok=dict(type="bool", default=False), ticket=dict(type="str", default=""),
                           resume=dict(type="bool", default=True), folders_allowed=dict(type="list", elements="str", default=[]),
                           template_folders=dict(type="list", elements="str", default=[]),
                           datastore_exclude=dict(type="list", elements="str", default=[]),
                           datastore_planned=dict(type="dict", default={}),
                           domain=dict(type="str", default="localdomain"), customization_spec=dict(type="str", default=""),
                           customize=dict(type="bool", default=True), power_on=dict(type="bool", default=True),
                           boot_from_network=dict(type="bool", default=False), guestinfo=dict(type="dict", default={}),
                           shortlist=dict(type="bool", default=False), checked_spec=dict(type="dict", default={}),
                           clusters_allowed=dict(type="list", elements="str", default=[]),
                           datastores_allowed=dict(type="list", elements="str", default=[]),
                           datastore_pod=dict(type="str", default=""),
                           datastore_rule=dict(type="list", elements="str", default=[]),
                           pinned=dict(type="bool", default=False), pinned_pct=dict(type="dict", default={}),
                           require_fit=dict(type="bool", default=False),
                           pinned_ok=dict(type="list", elements="str", choices=["cluster", "datastore", "unshared"], default=[]),
                           cluster_candidates=dict(type="list", elements="str", default=[]),
                           datastore_candidates=dict(type="list", elements="str", default=[]),
                           mem_target_pct=dict(type="float", default=80), failover_hosts=dict(type="int", default=1),
                           datastore_max_used_pct=dict(type="float", default=85),
                           disks_gb=dict(type="list", elements="int", default=[]),
                           wait_customization=dict(type="int", default=900), wait_ip=dict(type="int", default=600),
                           task_timeout=dict(type="int", default=3600), validate_certs=dict(type="bool", default=True)),
        supports_check_mode=True,
    )
    if not HAS_PYVMOMI:
        module.fail_json(msg="pyVmomi is not installed in the execution environment (the vmware.vmware collection needs it too)")
    p = module.params
    shortlist = module.check_mode and p["shortlist"]
    resolve_dc = module.check_mode and p["checked_spec"] and not p["datacenter"]
    if p["pinned"] and (not all(p[key] for key in ("vcenter", "cluster", "datastore", "folder"))
                        or not (p["datacenter"] or resolve_dc)):
        module.fail_json(msg="the approved placement is incomplete: run the workflow again: it is checked and approved again")
    names = vcenter_list(p["vcenters"])
    if not names:
        module.fail_json(msg='No vCenter to talk to: attach a credential of type "VMware vCenter" to this job template.')
    want_vc = str(p["vcenter"] or "").strip()
    if want_vc and want_vc.lower() not in [n.lower() for n in names]:
        module.fail_json(msg="vcenter %s is not one of the vCenters of this job (%s): add it to vmware_vcenters" % (want_vc, ", ".join(names)))
    if want_vc:                                 # the ticket's vCenter first: when it is also listed by another name, its name is kept
        names = sorted(names, key=lambda n: n.lower() != want_vc.lower())
    once = ReadOnce()                           # the same vCenter under two names: read once (its template found once)
    hostname = p["hostname"] or p["name"]
    vm = {"name": p["name"], "template": p["template"], "created": False}
    notes = []
    issues = []                                 # the notes that mean something did not finish (the VM is built)

    def issue(text):
        notes.append(text)
        issues.append(text)
        if p["require_fit"]:
            why = text if module.check_mode else text + ": no touch builds only a clean plan"
            module.fail_json(msg=why, changed=vm["created"], vm=vm, notes=notes, issues=issues)
    sessions = {}
    again, again_vc = None, ""                  # a VM an earlier run of this ticket started and did not finish
    try:
        # 1. the name is free in every vCenter - or it is this ticket's VM (its mark); the template is in exactly one
        templates, loose, outside, copies = [], [], [], []
        already_built = None
        for n in names:
            try:
                si = connect(n, p["validate_certs"])
                sessions[n] = si
                content = si.RetrieveContent()
                first = once.seen(n, content)
                props = [] if first else vm_properties(content, ["name", "config.template", "config.annotation", "runtime.powerState"])
            except Exception as e:             # the name is checked in every vCenter: the shortlist never skips one
                module.fail_json(msg="%s - the new VM's name could not be checked there, so nothing was built" % e, vm=vm, notes=notes)
            if first:                           # a second name of a vCenter already read: its session closed
                notes.append(once.info[-1])
                disconnect(sessions.pop(n))
                continue
            # every VM's name, notes and power state in one call; a VM itself is read further only when its name matches
            for v, pr in props:
                vname, is_t = str(pr.get("name") or ""), bool(pr.get("config.template"))
                if not vname:
                    continue
                same = vname.lower() == p["name"].lower()      # VM names, and the host names made of them, in any case
                st = read_mark(pr.get("config.annotation"), p["ticket"]) if same and not is_t else ""
                on = st and str(pr.get("runtime.powerState")) == "poweredOn"
                if not p["resume"]:                 # off: only the ticket's own note says it was built (as before)
                    st = "built" if st and p["existing_ok"] else ""
                if st == "failed":
                    module.fail_json(msg="a VM named %s is in vCenter %s: an earlier run of this ticket built it, and its guest "
                                         "customization failed - check it (vCenter > the VM > Monitor > Events), then delete it "
                                         "and run the job again" % (vname, n), vm=vm, notes=notes)
                if st == "built" or (st == "legacy" and (p["existing_ok"] or on)):
                    built = _existing(n, v, p)
                    if resolve_dc:
                        module.fail_json(msg="VM %s was already built and its placement cannot be changed" % vname)
                    if p["pinned"]:
                        folder = _find_folder(_datacenter(v), p["folder"])
                        if folder != v.parent or any(built[k] != p[k] for k in ("cluster", "datastore", "vcenter", "datacenter")):
                            module.fail_json(msg="the existing VM has moved: run the workflow again: it is checked and approved again")
                        # built already: it adds nothing to its cluster or datastore, so its fit is not checked again
                    note = ("built by an earlier run for this ticket (%s): left as it is"
                            % ("the VM's notes say so" if st == "built" else "the VM's notes name the ticket"))
                    if shortlist:
                        already_built = built, note, v
                        continue
                    module.exit_json(changed=False, vm=built, notes=[note], issues=[])
                if st == "legacy":
                    # an older release's notes (no mark) on a VM that is off: built and later powered off, or not finished -
                    # it cannot be told, so it is neither finished again (a built server customized again) nor taken as built
                    module.fail_json(msg="a VM named %s is in vCenter %s, powered off: its notes name this ticket (written by an older "
                                         "release), so whether it was finished cannot be told - nothing was done. Check it: if it is "
                                         "built, power it on and run the job again - it is then left as it is; "
                                         "if not, delete it and run the job again" % (vname, n), vm=vm, notes=notes)
                if st == "building" and p["resume"]:
                    again, again_vc = v, n
                    continue
                if same:
                    module.fail_json(msg="a VM named %s already exists in vCenter %s (%s): nothing was built"
                                         % (vname, n, "a template" if is_t else _folder_path(v.parent)), vm=vm, notes=notes)
                if shortlist and is_t and _tnorm(vname) == _tnorm(p["template"]):
                    copies.append((n, content, v, vname))
                if is_t and _tnorm(vname) == _tnorm(p["template"]) and (not want_vc or n.lower() == want_vc.lower()):
                    if not p["datacenter"] or _datacenter(v).name == p["datacenter"]:
                        # only from vm_deploy_template_folders (e.g. the staging folder): a copy elsewhere is not used
                        rel = _folder_path(v.parent)[len("/%s/vm" % getattr(_datacenter(v), "name", "")):].strip("/")
                        if not folder_ok(rel, getattr(v.parent, "name", ""), p["template_folders"]):
                            outside.append("%s / %s" % (n, _folder_path(v.parent)))
                            continue
                        if resolve_dc and not any(c.name == p["cluster"] for c in _all(content, vim.ComputeResource, _datacenter(v).hostFolder)):
                            continue
                        (templates if vname == p["template"] else loose).append((n, v))
        planned = {str(k).lower(): float(v or 0) * 1073741824 for k, v in p["datastore_planned"].items()}
        if already_built:
            built, note, v = already_built
            memory = v.config.hardware.memoryMB * 1048576
            disks = sum(d.capacityInKB * 1024 for d in v.config.hardware.device if isinstance(d, vim.vm.device.VirtualDisk))
            built["shortlist"] = placement_shortlist(copies, built, p, memory, disks + memory, planned, notes)
            module.exit_json(changed=False, vm=built, notes=[note] + notes, issues=[])
        # the exact name first; else the one written in other case or spacing (when only one is)
        if not templates and len({t.name for _, t in loose}) == 1:
            templates = loose
            notes.append("template %s is written %r in vCenter" % (p["template"], loose[0][1].name))
        if resolve_dc and not templates and not outside:
            module.fail_json(msg="no datacenter in %s has both cluster %s and template %s" % (want_vc, p["cluster"], p["template"]))
        if not templates and outside:
            module.fail_json(msg="template %s is not in vm_deploy_template_folders (%s) - only there: %s. Nothing was built: move the "
                                 "template into one of those folders (or add its folder to vm_deploy_template_folders)"
                                 % (p["template"], ", ".join(p["template_folders"]), "; ".join(outside)), vm=vm, notes=notes)
        if not templates:
            module.fail_json(msg="no template named %s%s in %s" % (p["template"], (" in datacenter %s" % p["datacenter"]) if p["datacenter"] else "",
                                                                    want_vc or ", ".join(names)), vm=vm, notes=notes)
        if outside:
            notes.append("template %s also in %s: not used (not in vm_deploy_template_folders)" % (p["template"], "; ".join(outside)))
        if len(templates) > 1:
            if resolve_dc:
                module.fail_json(msg="cluster %s and template %s have more than one matching destination in %s"
                                     % (p["cluster"], p["template"], want_vc))
            module.fail_json(msg="template %s is in %s: name the vCenter (vcenter: ...) or the datacenter in the ticket"
                                 % (p["template"], ", ".join("%s / %s" % (n, _datacenter(t).name) for n, t in templates)), vm=vm, notes=notes)
        vc, tpl = templates[0]
        if again is not None and again_vc.lower() != vc.lower():
            module.fail_json(msg="the VM %s an earlier run started for this ticket is in vCenter %s, its template in %s: nothing was done"
                                 % (p["name"], again_vc, vc), vm=vm, notes=notes)
        vm["template"] = tpl.name
        content = sessions[vc].RetrieveContent()
        dc = _datacenter(tpl)
        win = is_windows(tpl.config.guestId)
        nics = [d for d in tpl.config.hardware.device if isinstance(d, vim.vm.device.VirtualEthernetCard)]
        vm.update(vcenter=vc, datacenter=dc.name, networks=network_names(nics, tpl),
                  cpu=p["cpu"] or tpl.config.hardware.numCPU,
                  memory_gb=round((p["memory_mb"] or tpl.config.hardware.memoryMB) / 1024.0, 1), hostname=hostname)

        # 2. where it goes: cluster (resource pool), datastore, folder - the template's unless named
        # what the VM needs: memory, and on the datastore its full provisioned size (disks + swap)
        need_mem = (p["memory_mb"] or tpl.config.hardware.memoryMB) * 1048576
        tdisks = [d for d in tpl.config.hardware.device if isinstance(d, vim.vm.device.VirtualDisk)]
        existing = [(d.key, d.capacityInKB, d.controllerKey, d.unitNumber) for d in tdisks]
        if again is not None:
            vdisks = [(d.key, d.capacityInKB, d.controllerKey, d.unitNumber) for d in again.config.hardware.device
                      if isinstance(d, vim.vm.device.VirtualDisk)]
            grow, adds, dprob = plan_resume(existing, vdisks, p["disks_gb"])
            existing = vdisks
        else:
            grow, adds, dprob = plan_disks(existing, p["disks_gb"])
        if dprob:
            module.fail_json(msg="; ".join(dprob), vm=vm, notes=notes)
        disk_kb = sum(kb for _, kb, _, _ in existing) + ((grow[1] - existing[0][1]) if grow else 0) + sum(kb for _, _, kb in adds)
        need_disk = disk_kb * 1024 + need_mem
        vm["disks_gb"] = [(grow[1] if grow and i == 0 else kb) // 1048576 for i, (_, kb, _, _) in enumerate(existing)] + [kb // 1048576 for _, _, kb in adds]
        placement = {}
        fit = {}
        chosen = {key: "named" if p[key] else "template" for key in ("cluster", "datastore", "folder")}
        target = None
        if again is not None:                   # an earlier run's VM: finished where it is
            host = again.runtime.host
            cr = host.parent if host is not None else None
            if cr is None or not again.datastore:
                module.fail_json(msg="the VM %s an earlier run started has no host or datastore in vCenter: delete it and run the job again"
                                     % p["name"], vm=vm, notes=notes)
            pool, ds, folder = again.resourcePool or cr.resourcePool, again.datastore[0], again.parent
            notes.append("picked up %s where an earlier run of this ticket stopped (it was cloned, not finished): finishing it in "
                         "place - cluster %s, datastore %s" % (p["name"], cr.name, ds.name))
            vm["resumed"] = True
        else:
            if p["cluster"]:
                allcr = _all(content, vim.ComputeResource, dc.hostFolder)
                found, why = find_cluster(p["cluster"], [c.name for c in allcr],
                                          [(h.name, c.name if isinstance(c, vim.ClusterComputeResource) else "") for c in allcr for h in (c.host or [])],
                                          names, dc.name)
                if not found:
                    module.fail_json(msg=why, vm=vm, notes=notes)
                if why:
                    notes.append(why)
                cr = [c for c in allcr if c.name == found][0]
            elif p["cluster_candidates"]:
                cands = [c for c in _all(content, vim.ComputeResource, dc.hostFolder) if _match(c.name, p["cluster_candidates"])]
                info = [cluster_info(c) for c in cands]
                ranked = rank_clusters(info, need_mem, p["mem_target_pct"], p["failover_hosts"])
                placement["clusters"] = ["%s: %s%s" % (r["name"], r["why"], "" if r["fits"] else " - does not fit") for r in ranked[:5]]
                if not ranked or not ranked[0]["fits"]:
                    module.fail_json(msg="no cluster among %s has room for %d GB more memory: %s" % (", ".join(p["cluster_candidates"]), need_mem // 1073741824,
                                     "; ".join(placement.get("clusters") or ["none matches in datacenter " + dc.name])), vm=vm, notes=notes)
                fit["cluster"] = ranked[0]
                chosen["cluster"] = "auto"
                vm["cluster_candidates"] = p["cluster_candidates"]
                cr = next(c for c in cands if c.name == ranked[0]["name"])
                notes.append("cluster chosen: %s" % placement["clusters"][0])
            else:
                host = tpl.runtime.host
                cr = host.parent if host is not None else None
                if cr is None:
                    module.fail_json(msg="the template %s has no host: name a cluster" % p["template"], vm=vm, notes=notes)
            pool = cr.resourcePool
            if p["datastore"]:
                dss = [d for d in _all(content, vim.Datastore, dc.datastoreFolder) if d.name == p["datastore"]]
                pods = [d for d in _all(content, vim.StoragePod, dc.datastoreFolder) if d.name == p["datastore"]]
                if dss:
                    ds = dss[0]
                elif pods and not p["pinned"]:
                    chosen["datastore"] = "pod"
                    vm["datastore_pod"] = pods[0].name
                    kids = [d for d in pods[0].childEntity if isinstance(d, vim.Datastore) and d.summary.accessible]
                    if not kids:
                        module.fail_json(msg="datastore cluster %s has no accessible datastore" % p["datastore"], vm=vm, notes=notes)
                    ds = sorted(kids, key=lambda d: d.summary.freeSpace, reverse=True)[0]
                    notes.append("datastore cluster %s: put on %s (the most free space)" % (p["datastore"], ds.name))
                else:
                    module.fail_json(msg="no datastore or datastore cluster named %s in datacenter %s" % (p["datastore"], dc.name), vm=vm, notes=notes)
            else:
                ds = tpl.datastore[0] if tpl.datastore else None
            excl = p["datastore_exclude"]
            if p["datastore"] and ds is not None and _match(ds.name, excl):
                module.fail_json(msg="datastore %s is kept for other VMs (vm_deploy_datastore_rules): %s may not go on it"
                                     % (ds.name, p["name"]), vm=vm, notes=notes)
            ds_cands = p["datastore_candidates"]
            if not p["datastore"] and not ds_cands and ds is not None and _match(ds.name, excl):
                # the template's own datastore is kept for other VMs (e.g. SQL servers): choose among the cluster's others
                ds_cands = ["*"]
                notes.append("the template's datastore %s is kept for other VMs (vm_deploy_datastore_rules): chose among %s's others"
                             % (ds.name, cr.name))
            if not p["datastore"] and not ds_cands and ds is not None and cr.host and not any(m.key in set(cr.host) for m in (ds.host or [])):
                # the template's datastore is not on the chosen cluster (a name rule or a site picked
                # another one): choose among that cluster's own datastores, by the same rules
                ds_cands = ["*"]
                notes.append("the template's datastore %s is not on %s: chose among %s's own datastores" % (ds.name, cr.name, cr.name))
            if not p["datastore"] and ds_cands:
                mine = set(cr.host or [])
                cands = [d for d in _all(content, vim.Datastore, dc.datastoreFolder) if _match(d.name, ds_cands)
                         and not _match(d.name, excl) and any(m.key in mine for m in (d.host or []))]
                # the space the VMs before this one in the same run take there counts as used: they spread out
                info = [datastore_info(d, cr, planned, vc, dc.name) for d in cands]
                ranked = rank_datastores(info, need_disk, p["datastore_max_used_pct"])
                placement["datastores"] = ["%s: %s%s" % (r["name"], r["why"], "" if r["fits"] else " - does not fit") for r in ranked[:5]]
                if not ranked or not ranked[0]["fits"]:
                    module.fail_json(msg="no datastore among %s%s of %s has room for %d GB: %s" % (
                                     ", ".join(ds_cands), (" (not %s)" % ", ".join(excl)) if excl else "", cr.name,
                                     need_disk // 1073741824, "; ".join(placement.get("datastores") or ["none matches, mounted by " + cr.name])),
                                     vm=vm, notes=notes)
                fit["datastore"] = ranked[0]
                chosen["datastore"] = "auto"
                ds = next(d for d in cands if d.name == ranked[0]["name"])
                vm["datastore_candidates"] = ds_cands
                notes.append("datastore chosen: %s" % placement["datastores"][0])
            if ds is None:
                module.fail_json(msg="the template %s has no datastore: name one" % p["template"], vm=vm, notes=notes)
            mounted = [m.key for m in (ds.host or [])]
            hosts = list(cr.host or [])
            if hosts and not any(h in mounted for h in hosts):
                module.fail_json(msg="datastore %s is not mounted on any host of %s" % (ds.name, cr.name), vm=vm, notes=notes)
            # a standalone host, or a cluster without DRS, needs the host named: a connected one, not in
            # maintenance, that mounts the datastore, with the most free memory
            target = None
            drs = isinstance(cr, vim.ClusterComputeResource) and bool(getattr(getattr(cr.configurationEx, "drsConfig", None), "enabled", False))
            if not drs:
                ok = [h for h in hosts if h in mounted and str(h.runtime.connectionState) == "connected" and not h.runtime.inMaintenanceMode]
                if not ok:
                    module.fail_json(msg="no host of %s is connected, out of maintenance and mounts datastore %s" % (cr.name, ds.name), vm=vm, notes=notes)
                free = lambda h: (h.summary.hardware.memorySize or 0) - (h.summary.quickStats.overallMemoryUsage or 0) * 1024 * 1024
                target = sorted(ok, key=free, reverse=True)[0]
            if p["folder"]:
                folder = _find_folder(dc, p["folder"])
                bare = "/" not in str(p["folder"]).strip("/")
                if folder is None and bare and not p["pinned"]:             # a name alone: the one folder of that name anywhere below
                    cand = [f for f in _all(content, vim.Folder, dc.vmFolder) if f.name == str(p["folder"]).strip("/")]
                    if len(cand) == 1:
                        folder = cand[0]
                    else:
                        module.fail_json(msg="no VM folder %s in datacenter %s%s" % (p["folder"], dc.name,
                                         " (several have that name: give its path)" if cand else ""), vm=vm, notes=notes)
                elif folder is None:                    # a path is that path - never another folder of the same name
                    module.fail_json(msg="no VM folder %s in datacenter %s (a path is looked up as it is, from the VM folder down)"
                                         % (p["folder"], dc.name), vm=vm, notes=notes)
                rel = _folder_path(folder)[len("/%s/vm" % dc.name):].strip("/")
                if not folder_ok(rel, folder.name, p["folders_allowed"]):
                    module.fail_json(msg="VM folder %s (found for %s) is not one of vm_deploy_folders (%s): nothing was built"
                                         % (rel, p["folder"], ", ".join(p["folders_allowed"])), vm=vm, notes=notes)
            else:
                folder = tpl.parent
                rel = _folder_path(folder)[len("/%s/vm" % dc.name):].strip("/")
                if not folder_ok(rel, folder.name, p["folders_allowed"]):
                    module.fail_json(msg="no folder given, and the template's folder %s is not one of vm_deploy_folders (%s): give one - "
                                         "the ticket's folder: line, its site or vm_deploy_defaults" % (rel or "/", ", ".join(p["folders_allowed"])),
                                     vm=vm, notes=notes)
        if "cluster" not in fit:
            fit["cluster"] = rank_clusters([cluster_info(cr)], need_mem, p["mem_target_pct"], p["failover_hosts"])[0]
        if "datastore" not in fit:
            info = datastore_info(ds, cr, planned, vc, dc.name)
            fit["datastore"] = rank_datastores([info], need_disk, p["datastore_max_used_pct"])[0]
        vm.update(fit=fit, chosen=chosen)
        if p["checked_spec"]:
            actual = {"template": vm["template"], "cpu": str(vm["cpu"]), "memory_gb": "%g" % vm["memory_gb"],
                      "disks_gb": " + ".join(str(gb) for gb in vm["disks_gb"])}
            if "networks" in p["checked_spec"]:
                actual["networks"] = ", ".join(vm["networks"])
                if actual["networks"] != p["checked_spec"]["networks"]:
                    module.fail_json(msg="the template networks differ from the checked plan", vm=vm, notes=notes)
            if actual != p["checked_spec"]:
                module.fail_json(msg="the template or VM size differs from the checked plan", vm=vm, notes=notes)
        if p["pinned"]:
            if p["datastore_pod"]:
                pods = _all(content, vim.StoragePod, dc.datastoreFolder)
                if not any(pod.name == p["datastore_pod"] and ds in pod.childEntity for pod in pods):
                    module.fail_json(msg="datastore %s is no longer in datastore cluster %s" % (ds.name, p["datastore_pod"]), vm=vm, notes=notes)
                vm["datastore_pod"] = p["datastore_pod"]
            why = pinned_problem(fit, need_disk, [] if p["require_fit"] else p["pinned_ok"], p["pinned_pct"])
            if cr.name != p["cluster"] or ds.name != p["datastore"] or folder != _find_folder(dc, p["folder"]):
                why = "placement has changed: run the workflow again: it is checked and approved again"
            if why:
                module.fail_json(msg=why, vm=vm, notes=notes)
        if placement:
            vm["placement"] = placement
        vm["need_gb"] = 0 if again is not None else need_disk / 1073741824.0
        vm.update(cluster=cr.name, datastore=ds.name, folder=_folder_path(folder))

        # 3. the guest customization, checked before anything is built
        for d in nics:
            if d.connectable is not None and not d.connectable.startConnected:
                issue("the template's %s is not set to connect at power on: the VM will have no network until it is"
                      % d.deviceInfo.label)
        if not nics:
            issue("the template has no network adapter")
        cspec = None
        pxe = p["boot_from_network"]
        if pxe and win and len(hostname) > 15:
            module.fail_json(msg="Windows computer names (and MECM's) have 15 characters at most: %s is %d" % (hostname, len(hostname)),
                             vm=vm, notes=notes)
        if p["customize"] and not pxe:
            if p["customization_spec"]:
                try:
                    cspec = content.customizationSpecManager.GetCustomizationSpec(p["customization_spec"]).spec
                except vim.fault.NotFound:
                    module.fail_json(msg="no customization specification named %s in vCenter %s" % (p["customization_spec"], vc), vm=vm, notes=notes)
                ident = cspec.identity
                if isinstance(ident, vim.vm.customization.LinuxPrep):
                    ident.hostName = vim.vm.customization.FixedName(name=hostname)
                elif isinstance(ident, vim.vm.customization.Sysprep):
                    if len(hostname) > 15:
                        module.fail_json(msg="Windows computer names have 15 characters at most: %s is %d" % (hostname, len(hostname)), vm=vm, notes=notes)
                    ident.userData.computerName = vim.vm.customization.FixedName(name=hostname)
                vm["customization_spec"] = p["customization_spec"]
            elif win:
                # two different fixes: an empty template (MECM network boot) needs none, an installed Windows needs Sysprep
                empty = getattr(getattr(tpl.config, "tools", None), "toolsVersion", None) == 0
                try:
                    wspecs = sorted(i.name for i in (content.customizationSpecManager.info or []) if str(i.type).lower() == "windows")
                    have = ("Windows specifications in vCenter %s: %s" % (vc, ", ".join(wspecs))) if wspecs else \
                        ("vCenter %s has no Windows specification yet" % vc)
                except Exception:  # the account may not read them
                    have = "vCenter > Policies and Profiles > VM Customization Specifications"
                module.fail_json(msg="template %s is Windows and has no customization specification.%s If it is an empty template "
                                     "that installs Windows from the network (an MECM task sequence), list it in vm_deploy_pxe_templates "
                                     "on the deploy template: no customization then. If Windows is installed in it, it needs a Sysprep "
                                     "specification (administrator password, domain or workgroup): vm_deploy_template_specs on the deploy "
                                     "template, e.g. {\"%s\": SPEC-NAME}, or a ticket's customization_spec: line (%s)"
                                     % (p["template"], " VMware Tools never ran in it, so it looks empty." if empty else "",
                                        p["template"], have), vm=vm, notes=notes)
            else:
                cspec = vim.vm.customization.Specification(
                    identity=vim.vm.customization.LinuxPrep(hostName=vim.vm.customization.FixedName(name=hostname),
                                                            domain=p["domain"] or "localdomain", hwClockUTC=True),
                    globalIPSettings=vim.vm.customization.GlobalIPSettings(),
                    nicSettingMap=[vim.vm.customization.AdapterMapping(
                        adapter=vim.vm.customization.IPSettings(ip=vim.vm.customization.DhcpIpGenerator())) for _ in nics])
        vm["customization"] = "planned" if cspec is not None else ("none: the template installs its operating system (network boot or CD)" if pxe else "none")
        if shortlist:
            vm["shortlist"] = placement_shortlist(copies, vm, p, need_mem, need_disk, planned, notes)
        if module.check_mode:
            module.exit_json(changed=True, vm=vm, notes=notes, issues=issues)

        # 4. build: clone powered off (the ticket's mark in its notes from the start), size, customize, power on -
        # or finish the VM an earlier run of this ticket cloned and did not finish
        mark = (lambda state: with_mark(p["annotation"], p["ticket"], state)) if p["ticket"].strip() else (lambda state: p["annotation"])
        if again is None:
            spec = vim.vm.CloneSpec(location=vim.vm.RelocateSpec(pool=pool, datastore=ds, host=target), powerOn=False, template=False,
                                    config=vim.vm.ConfigSpec(annotation=mark("building")) if p["ticket"].strip() else None)
            new = _wait(tpl.CloneVM_Task(folder=folder, name=p["name"], spec=spec), p["task_timeout"], "the clone")
        else:
            new = again
        vm.update(created=True, moid=new._moId)
        info = {}
        if str(new.runtime.powerState) == "poweredOn":       # an earlier run got as far as the power on: its result is read
            notes.append("it was already powered on by the earlier run: its result is read as it is")
        else:
            cfg = vim.vm.ConfigSpec()
            if p["cpu"]:
                cfg.numCPUs = p["cpu"]
            if p["memory_mb"]:
                cfg.memoryMB = p["memory_mb"]
            if p["annotation"] or p["ticket"].strip():
                cfg.annotation = mark("building")
            changes = []
            if grow or adds:
                ndisks = {d.key: d for d in new.config.hardware.device if isinstance(d, vim.vm.device.VirtualDisk)}
                if grow:
                    d1 = ndisks.get(grow[0]) or sorted(ndisks.values(), key=lambda d: (d.controllerKey, d.unitNumber))[0]
                    d1.capacityInKB = grow[1]
                    d1.capacityInBytes = grow[1] * 1024
                    changes.append(vim.vm.device.VirtualDeviceSpec(operation="edit", device=d1))
                for nd in new_disks(adds):
                    changes.append(vim.vm.device.VirtualDeviceSpec(operation="add", fileOperation="create", device=vim.vm.device.VirtualDisk(
                        key=nd["key"], controllerKey=nd["controllerKey"], unitNumber=nd["unitNumber"], capacityInKB=nd["capacityInKB"],
                        backing=vim.vm.device.VirtualDisk.FlatVer2BackingInfo(diskMode="persistent", thinProvisioned=True, fileName=""))))
                cfg.deviceChange = changes
                if grow and not pxe:
                    notes.append("disk 1 was grown to %d GB: grow its partition and filesystem in the guest (Linux: growpart, then "
                                 "xfs_growfs / resize2fs; Windows: Disk Management > Extend Volume)" % (grow[1] // 1048576))
                if adds:
                    notes.append("%d disk(s) added (thin): %s GB - partition and format them in the guest" % (
                        len(adds), ", ".join(str(kb // 1048576) for _, _, kb in adds)))
            if p["cpu"] or p["memory_mb"] or p["annotation"] or p["ticket"].strip() or changes:
                _wait(new.ReconfigVM_Task(spec=cfg), 600, "setting CPU, memory and disks")
            # guestinfo on its own: a role without Advanced configuration loses only this, not the VM's size
            info = dict((str(k), str(v)) for k, v in (p["guestinfo"] or {}).items() if v not in (None, ""))
            if info:
                try:
                    _wait(new.ReconfigVM_Task(spec=vim.vm.ConfigSpec(extraConfig=[
                        vim.option.OptionValue(key="guestinfo." + k, value=v) for k, v in sorted(info.items())])), 600, "setting guestinfo")
                    vm["guestinfo"] = info
                except (vmodl.MethodFault, RuntimeError) as e:
                    info = {}
                    issue("guestinfo (the name for the installer) was not set: %s - grant the vCenter role Virtual machine > "
                          "Change configuration > Advanced configuration; the name is on the ticket" % fault_text(e))
            if cspec is not None:
                _wait(new.CustomizeVM_Task(spec=cspec), 600, "the guest customization")
                vm["customization"] = "applied (not yet run)"
        started = time.time()
        if p["power_on"] and str(new.runtime.powerState) != "poweredOn":
            _wait(new.PowerOnVM_Task(), 600, "power on")
        vm["host"] = new.runtime.host.name if new.runtime.host is not None else ""
        vm["power"] = str(new.runtime.powerState)
        vm["nics"] = [{"label": d.deviceInfo.label, "mac": d.macAddress or ""} for d in new.config.hardware.device
                      if isinstance(d, vim.vm.device.VirtualEthernetCard)]
        vm["mac"] = ", ".join(n["mac"] for n in vm["nics"] if n["mac"])
        if pxe:
            notes.append("no operating system yet: it installs from the network (e.g. an MECM task sequence) or its CD (e.g. a "
                         "kickstart) - MAC %s, computer name %s%s" % (vm["mac"] or "?", hostname,
                                                               " (in the VM's guestinfo.hostname)" if info.get("hostname") else ""))

        # 5. the result: vCenter's customization events, then an IPv4 address from VMware Tools
        if cspec is not None and p["power_on"]:
            vm["customization"] = "no result within %d s" % p["wait_customization"]
            end = started + p["wait_customization"]
            while time.time() < end:
                evs = content.eventManager.QueryEvents(vim.event.EventFilterSpec(
                    entity=vim.event.EventFilterSpec.ByEntity(entity=new, recursion="self"))) or []
                result = customization_result(evs)
                if result:
                    vm["customization"] = result
                    break
                time.sleep(5)
            if vm["customization"].startswith("no result"):
                issue("vCenter reported no customization result: VMware Tools (open-vm-tools) must run in the template, and a "
                      "cloud-init template must allow VMware customization")
        if p["power_on"] and p["wait_ip"] > 0 and not pxe:
            end = time.time() + p["wait_ip"]
            ip = ""
            while time.time() < end:
                g = new.guest
                ip = pick_ipv4([a for n in (g.net or []) for a in (n.ipAddress or [])] + [g.ipAddress or ""])
                if ip:
                    break
                time.sleep(5)
            vm["ip"] = ip
            vm["guest_hostname"] = new.guest.hostName or ""
            if not ip:
                issue("no IPv4 address within %d s: check DHCP on the network, and that VMware Tools runs" % p["wait_ip"])
            if vm["guest_hostname"] and vm["guest_hostname"].split(".")[0].lower() != hostname.lower():
                issue("the guest reports host name %s, not %s: the customization did not apply it" % (vm["guest_hostname"], hostname))
        vm["power"] = str(new.runtime.powerState)
        # the result is known: built (a run of this ticket again leaves it) - or its customization failed (refused then)
        if p["ticket"].strip():
            done = "failed" if vm["customization"].startswith("FAILED") else "built"
            try:
                _wait(new.ReconfigVM_Task(spec=vim.vm.ConfigSpec(annotation=mark(done))), 600, "marking the VM " + done)
            except (vmodl.MethodFault, RuntimeError) as e:
                issue("the VM's notes could not be marked %s (%s): a run of this ticket again would finish it again" % (done, fault_text(e)))
    except Exception as e:                      # noqa: BLE001
        module.fail_json(msg=("The VM %s was created, then: %s" % (p["name"], fault_text(e))) if vm.get("created")
                         else "Nothing was built: %s" % fault_text(e), vm=vm, notes=notes)
    finally:
        for si in sessions.values():
            disconnect(si)
    if vm["customization"].startswith("FAILED"):
        module.fail_json(msg="The VM %s was created and started, but its guest customization %s" % (p["name"], vm["customization"]),
                         changed=True, vm=vm, notes=notes)
    module.exit_json(changed=True, vm=vm, notes=notes, issues=issues)


if __name__ == "__main__":
    main()
