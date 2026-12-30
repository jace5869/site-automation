#!/usr/bin/env python3
"""Fake vCenter (vcsim) helper for tests/vmware/run_vmware_test.sh.

  vcsim.py setup   give the simulator's VMs what the tests need
  vcsim.py state   print every VM as JSON: power, snapshots (name, description), notes, adapters
  vcsim.py events  post the events the alarms report reads, and disconnect host DC0_C0_H2: 3 failed
                   logins of svc_scan from 192.0.2.99 on DC0_C0_H0, DC0_C0_H1 lost its connection, a
                   guest shutdown of DC0_H0_VM1, a host warning on DC0_H0, and the alarm "Host error"
                   on DC0_C0_H0 turned red and back to green (vcsim cannot trigger alarms:
                   tests/test_filters.py covers triggered ones)
  vcsim.py guest VM PROPERTY=VALUE...   set read-only properties of a VM (the pick lists: a hung VM is
                   guestHeartbeatStatus=red guest.toolsStatus=toolsNotRunning)
  vcsim.py folder VM FOLDER   move VM into the folder FOLDER of its datacenter's VMs (made if needed: the mail
                   relay format reads a VM's folder as its service)
  vcsim.py snap VM NAME   take a snapshot NAME (again: two of the same name - the collection takes a name once)
  vcsim.py watch   for the outage watch: HA restarted DC0_C0_RP0_VM0 on another host (a warning), all paths
                   down to a device on DC0_C0_H0 (not cleared: critical), a VMFS heartbeat that timed out on
                   DC0_C0_H1 and recovered (a warning)
  vcsim.py outage [SECONDS]   for the outage review's time line (1.66.0): DC0_C0_H1 loses its connection and the
                   alarm "Host connection and power state" turns red on it; SECONDS later (default 2) it is back
                   and the alarm is green. vcsim dates each event at the moment it is posted
  vcsim.py health  for the health report, on a simulator started with -dc 2 -cluster 2 -host 2
                   -standalone-host 1: vSphere HA on for DC0_C0 (admission control off), DC1_C0 in vCLS
                   retreat mode, host DC0_C1_H1 disconnected, with vCenter's event of it (vcsim posts none; it
                   dates a posted event now)

Setup (vcsim's default inventory: DC0_H0_VM0/1, DC0_C0_RP0_VM0/1; port groups DC0_DVPG0/1, VM Network):
  DC0_H0_VM0      the AAP server: guest host name aap01.example.mil, IP 192.0.2.5, Tools running, a
                  snapshot "aap-snap" (the snapshot cleanup must never delete it)
  DC0_H0_VM1      web01: Tools running, EFI, encrypted vMotion required, a second adapter (VM Network), a snapshot
                  "baseline" (vcsim leaves out the snapshot property of a VM with none, where vCenter
                  returns it empty - the snapshot module reads it); its host gets port group VLAN200
  DC0_C0_RP0_VM0  Tools NOT running, EFI without secure boot
  DC0_C0_RP0_VM1  BIOS, Tools running, a snapshot "baseline" taken by CORP\\jdoe (a posted task event)
  dup (x2)        two VMs with the same name in different folders
vcsim's special extraConfig keys "SET.<property>" set read-only properties (guest info). vcsim does not
keep secure boot (bootOptions.efiSecureBootEnabled is always unset): "EFI with secure boot on" is covered
by tests/test_filters.py instead. Nor VM Encryption (config.keyId) or a virtual TPM (summary.config.tpmPresent is not
given, a VirtualTPM added comes back as a plain device): every VM is unencrypted and without a vTPM - the VM inventory's
other answers are in tests/test_vm_inventory.py and tests/test_vmware_modules.py."""
import datetime
import json
import os
import sys
import time

from pyVim.connect import SmartConnect
from pyVmomi import vim

port = int(os.environ.get("VMWARE_PORT", "18989"))
for _ in range(60):
    try:
        si = SmartConnect(host=os.environ.get("VMWARE_HOST", "127.0.0.1"), port=port, user="user", pwd="pass",
                          disableSslCertValidation=True)
        break
    except Exception:
        time.sleep(0.5)
else:
    sys.exit("vcsim not reachable")
content = si.RetrieveContent()


def WaitForTask(task):
    """pyVim's WaitForTask trips over vcsim's task names; poll the state instead."""
    for _ in range(200):
        if task.info.state in ("success", "error"):
            if task.info.state == "error":
                raise RuntimeError(task.info.error.msg)
            return
        time.sleep(0.05)
    raise RuntimeError("task timed out")


def vms():
    return content.viewManager.CreateContainerView(content.rootFolder, [vim.VirtualMachine], True).view


def vm(name):
    return [v for v in vms() if v.name == name][0]


def setx(v, **kv):
    WaitForTask(v.ReconfigVM_Task(vim.vm.ConfigSpec(
        extraConfig=[vim.option.OptionValue(key="SET." + k.replace("__", "."), value=val) for k, val in kv.items()])))


def setup():
    aap = vm("DC0_H0_VM0")
    setx(aap, guest__hostName="aap01.example.mil", guest__ipAddress="192.0.2.5", guest__toolsRunningStatus="guestToolsRunning")
    WaitForTask(aap.CreateSnapshot_Task(name="aap-snap", description="", memory=False, quiesce=False))
    web = vm("DC0_H0_VM1")
    setx(web, guest__hostName="web01.example.mil", guest__ipAddress="192.0.2.20", guest__toolsRunningStatus="guestToolsRunning",
         config__migrateEncryption="required")
    net = [n for n in content.viewManager.CreateContainerView(content.rootFolder, [vim.Network], True).view if n.name == "VM Network"][0]
    nic = vim.vm.device.VirtualVmxnet3(key=-1, backing=vim.vm.device.VirtualEthernetCard.NetworkBackingInfo(network=net, deviceName=net.name))
    WaitForTask(web.ReconfigVM_Task(vim.vm.ConfigSpec(
        firmware="efi", deviceChange=[vim.vm.device.VirtualDeviceSpec(operation="add", device=nic)])))
    WaitForTask(web.CreateSnapshot_Task(name="baseline", description="test fixture", memory=False, quiesce=False))
    host = [h for h in content.viewManager.CreateContainerView(content.rootFolder, [vim.HostSystem], True).view if h.name == "DC0_H0"][0]
    host.configManager.networkSystem.AddPortGroup(vim.host.PortGroup.Specification(
        name="VLAN200", vlanId=200, vswitchName="vSwitch0", policy=vim.host.NetworkPolicy()))
    nt = vm("DC0_C0_RP0_VM0")
    setx(nt, guest__toolsRunningStatus="guestToolsNotRunning")
    WaitForTask(nt.ReconfigVM_Task(vim.vm.ConfigSpec(firmware="efi", bootOptions=vim.vm.BootOptions(efiSecureBootEnabled=False))))
    bios = vm("DC0_C0_RP0_VM1")
    setx(bios, guest__toolsRunningStatus="guestToolsRunning")
    WaitForTask(bios.ReconfigVM_Task(vim.vm.ConfigSpec(firmware="bios")))
    WaitForTask(bios.CreateSnapshot_Task(name="baseline", description="test fixture", memory=False, quiesce=False))
    # vcsim logs no task events: post the one vCenter writes for a snapshot, as the user who took it
    # (vcsim records the session's user, as vCenter does)
    as_jdoe = SmartConnect(host=os.environ.get("VMWARE_HOST", "127.0.0.1"), port=port, user="CORP\\jdoe", pwd="pass",
                           disableSslCertValidation=True).RetrieveContent()
    bios_j = [v for v in as_jdoe.viewManager.CreateContainerView(as_jdoe.rootFolder, [vim.VirtualMachine], True).view
              if v.name == "DC0_C0_RP0_VM1"][0]
    now = datetime.datetime.now(datetime.timezone.utc)
    info = vim.TaskInfo(key="task-fixture", task=vim.Task("task-fixture"), descriptionId="VirtualMachine.createSnapshot",
                        entityName=bios_j.name, state="success", cancelled=False, cancelable=False, queueTime=now,
                        reason=vim.TaskReasonUser(userName="CORP\\jdoe"))
    as_jdoe.eventManager.PostEvent(vim.event.TaskEvent(key=0, chainId=0, createdTime=now, userName="CORP\\jdoe", info=info,
                                                       vm=vim.event.VmEventArgument(name=bios_j.name, vm=bios_j)))
    dc = content.rootFolder.childEntity[0]
    sub = dc.vmFolder.CreateFolder("other")
    for folder in (dc.vmFolder, sub):
        WaitForTask(bios.CloneVM_Task(folder=folder, name="dup", spec=vim.vm.CloneSpec(location=vim.vm.RelocateSpec(), powerOn=False)))


def snaps(tree):
    out = []
    for s in tree or []:
        out.append({"name": s.name, "description": s.description, "id": s.id})
        out += snaps(s.childSnapshotList)
    return out


def _snapshot_tree(v):
    try:
        return v.snapshot.rootSnapshotList if v.snapshot else []
    except AttributeError:      # no snapshot at all
        return []


def state():
    out = {}
    for v in vms():
        nics = []
        for d in v.config.hardware.device:
            if isinstance(d, vim.vm.device.VirtualEthernetCard):
                b = d.backing
                net = b.port.portgroupKey if isinstance(b, vim.vm.device.VirtualEthernetCard.DistributedVirtualPortBackingInfo) else b.deviceName
                nics.append({"label": d.deviceInfo.label, "network": net, "type": type(d).__name__})
        pgs = {p.key: p.name for p in content.viewManager.CreateContainerView(content.rootFolder, [vim.dvs.DistributedVirtualPortgroup], True).view}
        for n in nics:
            n["network"] = pgs.get(n["network"], n["network"])
        out.setdefault(v.name, []).append({"moid": v._moId, "power": v.runtime.powerState, "annotation": v.config.annotation or "",
                                           "devices": len(v.config.hardware.device), "nics": nics,
                                           "snapshots": snaps(_snapshot_tree(v))})
    print(json.dumps(out, sort_keys=True))


def events():
    # vcsim records the session's user as each event's user, and leaves the message of some event
    # types empty (the module then writes one, as vCenter would)
    now = datetime.datetime.now(datetime.timezone.utc)
    em = content.eventManager
    hosts = {h.name: h for h in content.viewManager.CreateContainerView(content.rootFolder, [vim.HostSystem], True).view}
    dc = content.rootFolder.childEntity[0]

    def where(h):
        return dict(host=vim.event.HostEventArgument(name=h.name, host=h), datacenter=vim.event.DatacenterEventArgument(name=dc.name, datacenter=dc),
                    computeResource=vim.event.ComputeResourceEventArgument(name=h.parent.name, computeResource=h.parent))
    for i in range(3):
        em.PostEvent(vim.event.BadUsernameSessionEvent(key=0, chainId=0, createdTime=now - datetime.timedelta(minutes=10 - i),
                                                       userName="svc_scan", ipAddress="192.0.2.99", **where(hosts["DC0_C0_H0"])))
    em.PostEvent(vim.event.HostConnectionLostEvent(key=0, chainId=0, createdTime=now, userName="", **where(hosts["DC0_C0_H1"])))
    web = vm("DC0_H0_VM1")
    em.PostEvent(vim.event.VmGuestShutdownEvent(key=0, chainId=0, createdTime=now, userName="VSPHERE.LOCAL\\admin",
                                                vm=vim.event.VmEventArgument(name=web.name, vm=web), **where(hosts["DC0_H0"])))
    em.PostEvent(vim.event.GeneralHostWarningEvent(key=0, chainId=0, createdTime=now, userName="",
                                                   message="Datastore LocalDS_0 latency is high", **where(hosts["DC0_H0"])))
    alarms = content.alarmManager.GetAlarm(content.rootFolder) or []
    alarm = next((a for a in alarms if a.info.name == "Host error"), alarms[0])
    h = hosts["DC0_C0_H0"]
    for minutes, old, new in ((30, "green", "red"), (20, "red", "green")):
        ev = vim.event.AlarmStatusChangedEvent(key=0, chainId=0, createdTime=now - datetime.timedelta(minutes=minutes), userName="",
                                               alarm=vim.event.AlarmEventArgument(alarm=alarm, name=alarm.info.name),
                                               source=vim.event.ManagedEntityEventArgument(entity=content.rootFolder, name="Datacenters"),
                                               entity=vim.event.ManagedEntityEventArgument(entity=h, name=h.name), to=new, **where(h))
        setattr(ev, "from", old)
        em.PostEvent(ev)
    WaitForTask(hosts["DC0_C0_H2"].DisconnectHost_Task())


def health():
    view = content.viewManager.CreateContainerView(content.rootFolder, [vim.ClusterComputeResource], True)
    cls = {c.name: c for c in view.view}
    WaitForTask(cls["DC0_C0"].ReconfigureComputeResource_Task(
        spec=vim.cluster.ConfigSpecEx(dasConfig=vim.cluster.DasConfigInfo(enabled=True, admissionControlEnabled=False)), modify=True))
    content.setting.UpdateOptions(changedValue=[vim.option.OptionValue(key="config.vcls.clusters.%s.enabled" % cls["DC1_C0"]._moId,
                                                                       value="false")])
    hosts = {h.name: h for h in content.viewManager.CreateContainerView(content.rootFolder, [vim.HostSystem], True).view}
    h = hosts["DC0_C1_H1"]
    WaitForTask(h.DisconnectHost_Task())
    dc = h.parent.parent.parent
    content.eventManager.PostEvent(vim.event.HostDisconnectedEvent(
        key=0, chainId=0, createdTime=datetime.datetime.now(datetime.timezone.utc), userName="",
        host=vim.event.HostEventArgument(name=h.name, host=h), datacenter=vim.event.DatacenterEventArgument(name=dc.name, datacenter=dc),
        computeResource=vim.event.ComputeResourceEventArgument(name=h.parent.name, computeResource=h.parent)))


def watch():
    now = datetime.datetime.now(datetime.timezone.utc)
    em = content.eventManager
    hosts = {h.name: h for h in content.viewManager.CreateContainerView(content.rootFolder, [vim.HostSystem], True).view}
    dc = content.rootFolder.childEntity[0]

    def where(h):
        return dict(host=vim.event.HostEventArgument(name=h.name, host=h), datacenter=vim.event.DatacenterEventArgument(name=dc.name, datacenter=dc),
                    computeResource=vim.event.ComputeResourceEventArgument(name=h.parent.name, computeResource=h.parent))
    v = vm("DC0_C0_RP0_VM0")
    h0, h1 = hosts["DC0_C0_H0"], hosts["DC0_C0_H1"]
    em.PostEvent(vim.event.VmRestartedOnAlternateHostEvent(
        key=0, chainId=0, createdTime=now - datetime.timedelta(minutes=3), userName="", sourceHost=vim.event.HostEventArgument(name=h1.name, host=h1),
        vm=vim.event.VmEventArgument(name=v.name, vm=v), **where(h0)))
    # an EventEx needs its object (vcsim's alarm manager reads it)
    for minutes, type_id, msg in ((4, "esx.problem.storage.apd.start", "Device naa.600a098038303053 has entered the All Paths Down state."),
                                  (6, "esx.problem.vmfs.heartbeat.timedout", "Lost access to volume DS-TEST due to connectivity issues."),
                                  (5, "esx.problem.vmfs.heartbeat.recovered", "Successfully restored access to volume DS-TEST.")):
        em.PostEvent(vim.event.EventEx(key=0, chainId=0, createdTime=now - datetime.timedelta(minutes=minutes), userName="", eventTypeId=type_id,
                                       severity="error", message=msg, fullFormattedMessage=msg, objectType=vim.HostSystem,
                                       objectId=(h0 if type_id.startswith("esx.problem.storage") else h1)._moId,
                                       objectName=(h0 if type_id.startswith("esx.problem.storage") else h1).name,
                                       **where(h0 if type_id.startswith("esx.problem.storage") else h1)))


def outage():
    em = content.eventManager
    hosts = {h.name: h for h in content.viewManager.CreateContainerView(content.rootFolder, [vim.HostSystem], True).view}
    dc = content.rootFolder.childEntity[0]
    h = hosts["DC0_C0_H1"]
    alarms = content.alarmManager.GetAlarm(content.rootFolder) or []
    alarm = next((a for a in alarms if a.info.name == "Host connection and power state"), alarms[0])

    def about():
        return dict(key=0, chainId=0, createdTime=datetime.datetime.now(datetime.timezone.utc), userName="",
                    host=vim.event.HostEventArgument(name=h.name, host=h), datacenter=vim.event.DatacenterEventArgument(name=dc.name, datacenter=dc),
                    computeResource=vim.event.ComputeResourceEventArgument(name=h.parent.name, computeResource=h.parent))

    def turned(old, new):
        ev = vim.event.AlarmStatusChangedEvent(alarm=vim.event.AlarmEventArgument(alarm=alarm, name=alarm.info.name),
                                               source=vim.event.ManagedEntityEventArgument(entity=content.rootFolder, name="Datacenters"),
                                               entity=vim.event.ManagedEntityEventArgument(entity=h, name=h.name), to=new, **about())
        setattr(ev, "from", old)
        em.PostEvent(ev)
    em.PostEvent(vim.event.HostConnectionLostEvent(**about()))
    turned("green", "red")
    time.sleep(float(sys.argv[2]) if len(sys.argv) > 2 else 2)
    em.PostEvent(vim.event.HostConnectedEvent(**about()))
    turned("red", "green")


def usage():
    """1.79.12: a usage alarm on DC0_C0_RP0_VM0 - `usage raise` (red) or `usage clear` (back to green), posted now. The alarm's own name
    is what the event carries (the time line reads it), so the CPU usage alarm needs no definition in vcsim."""
    em = content.eventManager
    v = vm("DC0_C0_RP0_VM0")
    dc = content.rootFolder.childEntity[0]
    alarms = content.alarmManager.GetAlarm(content.rootFolder) or []
    alarm = alarms[0]
    old, new = ("green", "red") if sys.argv[2] == "raise" else ("red", "green")
    ev = vim.event.AlarmStatusChangedEvent(
        key=0, chainId=0, createdTime=datetime.datetime.now(datetime.timezone.utc), userName="",
        datacenter=vim.event.DatacenterEventArgument(name=dc.name, datacenter=dc),
        alarm=vim.event.AlarmEventArgument(alarm=alarm, name="Virtual machine CPU usage"),
        source=vim.event.ManagedEntityEventArgument(entity=content.rootFolder, name="Datacenters"),
        entity=vim.event.ManagedEntityEventArgument(entity=v, name=v.name), vm=vim.event.VmEventArgument(name=v.name, vm=v), to=new)
    setattr(ev, "from", old)
    em.PostEvent(ev)


def ask():
    """VM - ask a question: a restart inside DC0_H0_VM1, a vMotion of DC0_C0_RP0_VM0 from DC0_C0_H0, DC0_C0_RP0_VM1 powered off
    (an event only: it stays on). vcsim keeps its own time and user for a posted event: now, and the logged-in user."""
    now = datetime.datetime.now(datetime.timezone.utc)
    em = content.eventManager
    hosts = {h.name: h for h in content.viewManager.CreateContainerView(content.rootFolder, [vim.HostSystem], True).view}
    dc = content.rootFolder.childEntity[0]

    def about(v, minutes):
        h = v.runtime.host
        return dict(key=0, chainId=0, createdTime=now - datetime.timedelta(minutes=minutes), userName="VSPHERE.LOCAL\\admin",
                    vm=vim.event.VmEventArgument(name=v.name, vm=v), host=vim.event.HostEventArgument(name=h.name, host=h),
                    datacenter=vim.event.DatacenterEventArgument(name=dc.name, datacenter=dc))
    em.PostEvent(vim.event.VmGuestRebootEvent(**about(vm("DC0_H0_VM1"), 0)))
    h0 = hosts["DC0_C0_H0"]
    em.PostEvent(vim.event.VmMigratedEvent(sourceHost=vim.event.HostEventArgument(name=h0.name, host=h0), **about(vm("DC0_C0_RP0_VM0"), 30)))
    em.PostEvent(vim.event.VmPoweredOffEvent(**about(vm("DC0_C0_RP0_VM1"), 3 * 24 * 60)))


def guest():
    WaitForTask(vm(sys.argv[2]).ReconfigVM_Task(vim.vm.ConfigSpec(
        extraConfig=[vim.option.OptionValue(key="SET." + kv.split("=", 1)[0], value=kv.split("=", 1)[1]) for kv in sys.argv[3:]])))


def size():
    """size VM VCPUS MEMORY_MB [MEMORY_LIMIT_MB]: the VM's vCPUs and memory (the right-sizing report)."""
    spec = vim.vm.ConfigSpec(numCPUs=int(sys.argv[3]), memoryMB=int(sys.argv[4]))
    if len(sys.argv) > 5:
        spec.memoryAllocation = vim.ResourceAllocationInfo(limit=int(sys.argv[5]))
    WaitForTask(vm(sys.argv[2]).ReconfigVM_Task(spec))


def resize():
    """Workflow 55 on one VM: left off by the preceding shutdown test, then running (shut down, resized, started)."""
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from test_vm_resize_role import Role, REQ, ROW, records

    v = vm("DC0_C0_RP0_VM1")
    assert v.runtime.powerState == "poweredOff"
    original = v.config.hardware
    setx(v, runtime__faultToleranceState="notConfigured")      # vcsim leaves it out, a vCenter never does
    try:
        for mode, power in (("offline", "poweredOff"), ("shutdown", "poweredOn")):
            WaitForTask(v.ReconfigVM_Task(vim.vm.ConfigSpec(
                numCPUs=8, numCoresPerSocket=2, memoryMB=16384,
                cpuAllocation=vim.ResourceAllocationInfo(limit=-1, reservation=0),
                memoryAllocation=vim.ResourceAllocationInfo(limit=-1, reservation=0))))
            if power == "poweredOn":
                WaitForTask(v.PowerOnVM_Task())
                setx(v, guest__toolsRunningStatus="guestToolsRunning")
            case = Role()
            case.setUp()
            try:
                case.req = dict(REQ, vms=[dict(ROW, vc_uuid=content.about.instanceUuid, vm_uuid=v.config.instanceUuid)])
                case.data.update(req=case.req, api=records({}, case.req), vcsim=v._moId)
                case.vars.update(vmware_validate_certs=False, vm_resize_task_timeout=30, vm_resize_tools_timeout=30)
                case.prepare()
                case.play("apply", preview=True)
                assert v.config.hardware.numCPU == 8 and v.config.hardware.memoryMB == 16384
                assert v.runtime.powerState == power
                stats, = case.play("apply")
                result, = stats["vm_resize_result"]["results"]
                assert (result["mode"], result["outcome"], result["code"]) == (mode, "changed", ""), result
                assert v.config.hardware.numCPU == 4 and v.config.hardware.memoryMB == 8192
                assert v.runtime.powerState == power
            finally:
                case.doCleanups()
    finally:
        if v.runtime.powerState == "poweredOn":
            WaitForTask(v.PowerOffVM_Task())
        WaitForTask(v.ReconfigVM_Task(vim.vm.ConfigSpec(numCPUs=original.numCPU,
            numCoresPerSocket=original.numCoresPerSocket, memoryMB=original.memoryMB)))


def folder():
    v = vm(sys.argv[2])
    dc = v.parent
    while not isinstance(dc, vim.Datacenter):
        dc = dc.parent
    sub = [f for f in dc.vmFolder.childEntity if isinstance(f, vim.Folder) and f.name == sys.argv[3]]
    target = sub[0] if sub else dc.vmFolder.CreateFolder(sys.argv[3])
    WaitForTask(target.MoveIntoFolder_Task([v]))


def snap():
    WaitForTask(vm(sys.argv[2]).CreateSnapshot_Task(name=sys.argv[3], description="", memory=False, quiesce=False))


{"setup": setup, "state": state, "events": events, "health": health, "guest": guest, "snap": snap, "watch": watch, "size": size, "resize": resize,
 "ask": ask, "folder": folder, "outage": outage, "usage": usage}[sys.argv[1]]()
