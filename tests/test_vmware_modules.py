#!/usr/bin/env python3
"""Unit tests for the pure parts of roles/vmware_vm/library (needs ansible-core importable, not
pyVmomi or a vCenter): python3 tests/test_vmware_modules.py"""
from copy import copy
import json
import os
import sys
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "roles", "vmware_vm", "library"))
# the modules import their shared vCenter code as Ansible does: from ansible.module_utils.site_vcenters
import importlib.util  # noqa: E402
_spec = importlib.util.spec_from_file_location("ansible.module_utils.site_vcenters", os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "roles", "vmware_vm", "module_utils", "site_vcenters.py"))
site_vcenters = importlib.util.module_from_spec(_spec)
sys.modules["ansible.module_utils.site_vcenters"] = site_vcenters
_spec.loader.exec_module(site_vcenters)
_vspec = importlib.util.spec_from_file_location("ansible.module_utils.site_vmware_cert_verify", os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "plugins", "module_utils", "site_vmware_cert_verify.py"))
site_vmware_cert_verify = importlib.util.module_from_spec(_vspec)
sys.modules["ansible.module_utils.site_vmware_cert_verify"] = site_vmware_cert_verify
_vspec.loader.exec_module(site_vmware_cert_verify)
import ansible.module_utils
ansible.module_utils.__path__.append(os.path.join(os.path.dirname(__file__), "..", "roles", "vmware_vm", "module_utils"))
import site_vmware_snapshots as m  # noqa: E402
import site_vmware_alarms as al  # noqa: E402
import site_vmware_esxi_security as es  # noqa: E402
import site_vmware_health as hl  # noqa: E402
import site_vmware_vm_created as vc  # noqa: E402
import site_vmware_certs as vcert  # noqa: E402
import site_vmware_watch as wt  # noqa: E402
import site_vcsa_access as va  # noqa: E402
import site_vmware_cert_install as vci  # noqa: E402
import site_vmware_deploy as deploy  # noqa: E402
import site_vmware_vms as vms  # noqa: E402
import site_vmware_outage_events as oev  # noqa: E402

G = 1024 ** 3


class DeployFit(unittest.TestCase):
    """Exercise the module entry point with a read-only inventory, including the concrete child of a pod."""
    def setUp(self):
        class Object:
            def __init__(self, **fields):
                self.__dict__.update(fields)

        self.vim = NS(**{k: type(k, (Object,), {}) for k in
                         ("Datacenter", "Folder", "ComputeResource", "ClusterComputeResource", "Datastore", "StoragePod")})
        self.vim.vm = NS(device=NS(VirtualDisk=type("Disk", (Object,), {}), VirtualEthernetCard=type("NIC", (Object,), {})))
        self.dc = self.vim.Datacenter(name="SITA0101-DC", hostFolder=Object(), datastoreFolder=Object())
        self.dc.vmFolder = self.vim.Folder(name="vm", parent=self.dc, childEntity=[])
        self.cr = self.vim.ComputeResource(name="SITA0101-CL01", resourcePool=Object(), host=[])
        for n in range(2):
            self.cr.host.append(Object(name=str(n), parent=self.cr, runtime=NS(connectionState="connected", inMaintenanceMode=False),
                                       summary=NS(hardware=NS(memorySize=100 * G), quickStats=NS(overallMemoryUsage=30 * 1024))))
        self.ds = self.vim.Datastore(name="SITA0101-DS02", summary=NS(capacity=100 * G, freeSpace=50 * G, accessible=True,
                                                                     maintenanceMode="normal", multipleHostAccess=True),
                                     host=[NS(key=h, mountInfo=NS(mounted=True, accessible=True)) for h in self.cr.host])
        self.pod = self.vim.StoragePod(name="SITA0101", childEntity=[self.ds])
        nic = self.vim.vm.device.VirtualEthernetCard
        disk = self.vim.vm.device.VirtualDisk(key=1, capacityInKB=10 * 1048576, controllerKey=1, unitNumber=0)
        devices = [disk, nic(backing=NS(deviceName="VM Network"), connectable=None), nic(backing=NS(port=NS(portgroupKey="1")), connectable=None),
                   nic(backing=None, connectable=NS(startConnected=False), deviceInfo=NS(label="Network adapter 3"))]
        self.tpl = Object(name="rhel9-gold", runtime=NS(host=self.cr.host[0]), parent=self.dc.vmFolder, datastore=[self.ds],
                          config=NS(guestId="linux", hardware=NS(device=devices, memoryMB=16 * 1024, numCPU=4)),
                          network=[NS(key="1", name="SITA0101")], CloneVM_Task=Mock(side_effect=AssertionError("unexpected clone")))
        self.cr.datastore = [self.ds]
        self.objects = {self.vim.ComputeResource: [self.cr], self.vim.Datastore: [self.ds], self.vim.StoragePod: [self.pod],
                        self.vim.Folder: []}
        self.vc = "vc01.corp.example.mil"
        self.params = dict(name="vm-app01", template=self.tpl.name, cluster=self.cr.name, datastore=self.ds.name, folder="/",
                           ticket="CHG0030001", vcenter=self.vc, datacenter=self.dc.name, customize=False)

    def run_module(self, check=True, expect_clone=False, **params):
        class Result(BaseException):
            pass

        def module(argument_spec, supports_check_mode):
            defaults = {k: v.get("default") for k, v in argument_spec.items()}
            return NS(params={**defaults, **self.params, **params}, check_mode=check,
                      exit_json=lambda **kw: self.finish(Result, False, kw), fail_json=lambda **kw: self.finish(Result, True, kw))

        if expect_clone:
            self.vim.vm.CloneSpec = self.vim.vm.RelocateSpec = self.vim.vm.ConfigSpec = NS
            self.vim.TaskInfo = NS(State=NS(success="success", error="error"))
            task = NS(info=NS(state="success", result=None))
            new = NS(_moId="1", runtime=NS(powerState="poweredOff", host=self.cr.host[0]),
                     config=NS(hardware=NS(device=[])), ReconfigVM_Task=Mock(return_value=task))
            self.tpl.CloneVM_Task.side_effect = None
            self.tpl.CloneVM_Task.return_value = NS(info=NS(state="success", result=new))
            params["power_on"] = False
        objects = {self.vc: self.objects, **getattr(self, "outside_objects", {})}
        props = [(self.tpl, {"name": self.tpl.name, "config.template": True})] + getattr(self, "others", [])
        with patch.object(deploy, "vim", self.vim, create=True), patch.multiple(
                deploy, AnsibleModule=module, HAS_PYVMOMI=True,
                connect=getattr(self, "connect", None) or (lambda name, certs: NS(RetrieveContent=lambda: name)),
                disconnect=lambda si: None, vm_properties=lambda vc, paths: props if vc == self.vc else self.copies,
                vcenter_list=lambda names: list(objects), _all=lambda content, kind, root: objects[content][kind]), self.assertRaises(Result) as result:
            deploy.main()
        if expect_clone:
            self.tpl.CloneVM_Task.assert_called_once()
            self.tpl.CloneVM_Task.reset_mock()
        else:
            self.tpl.CloneVM_Task.assert_not_called()
        return result.exception.args[0]

    @staticmethod
    def finish(exc, failed, result):
        raise exc(dict(result, failed=failed))

    def test_pinned_clone_checks_ordered_networks(self):
        spec = dict(template=self.tpl.name, cpu="4", memory_gb="16", disks_gb="10", networks="SITA0101, APP-TEAM-1")
        devices = self.tpl.config.hardware.device
        devices.pop()
        devices[1].backing.deviceName = "SITA0101"
        self.tpl.network[0].name = "APP-TEAM-1"
        self.assertTrue(self.run_module(check=False, expect_clone=True, pinned=True, checked_spec=spec)["vm"]["created"])
        devices[1].backing.deviceName = "DS01"
        for check in (True, False):
            refused = self.run_module(check=check, pinned=True, checked_spec=spec)
            self.assertIn("network", refused["msg"])

    def test_require_fit_refuses_a_clone_time_nic_issue(self):
        for check in (True, False):
            refused = self.run_module(check=check, pinned=True, require_fit=True)
            self.assertTrue(refused["failed"], refused)
            self.assertIn("not set to connect at power on", refused["msg"])
            if not check:
                self.assertIn(": no touch builds only a clean plan", refused["msg"])

    def test_shared_requires_two_accessible_cluster_mounts(self):
        mounts = self.ds.host

        def shared():
            return deploy.datastore_info(self.ds, self.cr, {})["shared"]
        self.assertTrue(shared())
        mounts[1].key = object()
        self.assertFalse(shared())
        mounts[1].key = self.cr.host[1]
        mounts[1].mountInfo.accessible = False
        self.assertFalse(shared())
        mounts[1].mountInfo = NS(mounted=False, accessible=True)
        self.assertFalse(shared())

    def test_pinned_clone_requires_pod_membership(self):
        self.pod.name = "ProdPod"
        self.ds.name = "DS01"
        pin = dict(pinned=True, datastore=self.ds.name, datastore_pod=self.pod.name)
        self.assertTrue(self.run_module(check=False, expect_clone=True, **pin)["vm"]["created"])
        self.pod.childEntity = []
        refused = self.run_module(check=False, **pin)
        self.assertIn("DS01", refused["msg"])
        self.assertIn("ProdPod", refused["msg"])

    def test_named_fit_counts_planned_disks_and_failover(self):
        result = self.run_module(datastore_planned={self.ds.name: 10})
        self.assertFalse(result["failed"], result)
        vm = result["vm"]
        self.assertEqual(vm["chosen"], dict(cluster="named", datastore="named", folder="named"))
        cluster, ds = vm["fit"]["cluster"], vm["fit"]["datastore"]
        self.assertEqual((cluster["pct_after"], cluster["fits"], cluster["hosts"], cluster["down"], cluster["target"]), (76, True, 2, 1, 80))
        self.assertEqual((ds["pct_after"], ds["fits"], ds["free_gb"], ds["capacity_gb"], ds["max"]), (86, False, 40, 100, 85))
        vm = self.run_module(mem_target_pct=70)["vm"]
        self.assertFalse(vm["fit"]["cluster"]["fits"])
        self.assertTrue(vm["fit"]["datastore"]["fits"])
        self.assertEqual(vm["networks"], ["VM Network", "SITA0101", ""])

    def test_shortlist_measures_each_allowed_destination(self):
        outside = "vc02.corp.example.mil"
        dc = self.vim.Datacenter(name="SITB0201-DC", hostFolder=NS())
        dc.vmFolder = self.vim.Folder(name="vm", parent=dc)
        tpl = copy(self.tpl)
        tpl.parent = dc.vmFolder
        other = copy(self.cr)
        other.name = "SITB0201-CL01"
        other.host = [self.cr.host[0]] * 3
        self.outside_objects = {outside: {self.vim.ComputeResource: [other], self.vim.Folder: []}}
        self.copies = [(tpl, {"name": tpl.name, "config.template": True})]
        app = self.vim.Folder(name="App", parent=self.vim.Folder(name="Servers", parent=self.dc.vmFolder))
        self.objects[self.vim.Folder] = [app.parent, app]
        busy = copy(self.cr)
        busy.name = "SITA0101-CL02"
        busy.host = [self.cr.host[0]] * 2
        busy.host[0] = copy(busy.host[0])
        busy.host[0].summary = NS(hardware=NS(memorySize=100 * G), quickStats=NS(overallMemoryUsage=60 * 1024))
        self.objects[self.vim.ComputeResource].append(busy)
        for i in range(3, 8):
            ds = copy(self.ds)
            ds.name = "SITA0101-DS0%d" % i
            ds.summary = copy(ds.summary)
            self.cr.datastore.append(ds)
        self.cr.datastore[1].summary.freeSpace = 30 * G
        self.cr.datastore[2].summary.accessible = False
        self.cr.datastore[3].summary.maintenanceMode = "inMaintenance"
        self.cr.datastore[4].summary.multipleHostAccess = False
        self.cr.datastore[4].host = self.ds.host[:1]
        args = dict(shortlist=True, datastores_allowed=["SITA0101-*"], datastore_rule=["*-DS0[2-6]"],
                    template_folders=["vm"], folders_allowed=["App"], folder="Servers/App")
        self.dc.vmFolder.childEntity = [app.parent]
        app.parent.childEntity = [app]
        result = self.run_module(**args)
        self.assertFalse(result["failed"], result)
        shortlist = result["vm"]["shortlist"]
        clusters = {c["name"]: c for c in shortlist["clusters"]}
        self.assertEqual((clusters[self.cr.name]["group"], clusters[self.cr.name]["fits"]), ("plan", True))
        self.assertEqual((clusters[other.name]["vcenter"], clusters[other.name]["group"]), (outside, "outside"))
        self.assertFalse(clusters[busy.name]["fits"])
        key = self.vc + "|" + self.dc.name
        self.assertEqual(shortlist["folders"][key], ["Servers/App"])
        stores = {d["name"]: d for d in shortlist["datastores"][key + "|" + self.cr.name]}
        self.assertEqual(set(stores), {ds.name for ds in self.cr.datastore[:-1]})
        self.assertTrue(stores[self.ds.name]["fits"])
        self.assertEqual(stores["SITA0101-DS03"]["pct_after"], 96)
        self.assertIn("not shared", stores["SITA0101-DS06"]["why"])
        self.assertFalse(any(stores["SITA0101-DS0%d" % i]["fits"] for i in range(3, 7)))
        reserved = {key + "|" + self.ds.name: 10}
        stores = self.run_module(**args, datastore_planned=reserved)["vm"]["shortlist"]["datastores"]
        outside_key = "|".join((outside, dc.name, other.name))
        self.assertEqual(next(d for d in stores[key + "|" + self.cr.name] if d["name"] == self.ds.name)["pct_after"], 86)
        self.assertEqual(next(d for d in stores[outside_key] if d["name"] == self.ds.name)["pct_after"], 76)
        allowed = self.run_module(**args, clusters_allowed=[self.cr.name])["vm"]["shortlist"]
        self.assertEqual([c["name"] for c in allowed["clusters"]], [self.cr.name])
        tpl.parent = self.vim.Folder(name="App", parent=dc.vmFolder)
        self.assertTrue(all(c["vcenter"] == self.vc for c in self.run_module(**args)["vm"]["shortlist"]["clusters"]))
        self.copies = []
        rows = self.run_module(**args)["vm"]["shortlist"]["clusters"]
        self.assertTrue(all(c["vcenter"] == self.vc for c in rows))

    def test_change_resolves_the_datacenter_from_the_selected_cluster(self):
        outside = "vc02.corp.example.mil"
        dc = self.vim.Datacenter(name="SITB0201-DC", hostFolder=NS(), datastoreFolder=NS())
        dc.vmFolder = self.vim.Folder(name="vm", parent=dc, childEntity=[])
        cr = copy(self.cr)
        cr.name = "SITB0201-CL01"
        ds = copy(self.ds)
        ds.name = "SITB0201-DS01"
        cr.datastore = [ds]
        tpl = copy(self.tpl)
        tpl.parent = dc.vmFolder
        self.outside_objects = {outside: {self.vim.ComputeResource: [cr], self.vim.Datastore: [ds], self.vim.StoragePod: []}}
        self.copies = [(tpl, {"name": tpl.name, "config.template": True})]
        request = dict(pinned=True, vcenter=outside, datacenter="", cluster=cr.name, datastore=ds.name, folder="/",
                       checked_spec=dict(template=self.tpl.name, cpu="4", memory_gb="16", disks_gb="10"))
        vm = self.run_module(**request)["vm"]
        self.assertEqual((vm["vcenter"], vm["datacenter"], vm["cluster"], vm["datastore"]), (outside, dc.name, cr.name, ds.name))
        self.copies *= 2
        self.assertIn("more than one matching destination", self.run_module(**request)["msg"])
        self.copies = []
        self.assertTrue(self.run_module(**request)["failed"])

    def test_shortlist_bounds_and_unreadable_object(self):
        for i in range(50):
            cr = copy(self.cr)
            cr.name = "SITA0101-CL%03d" % i
            self.objects[self.vim.ComputeResource].append(cr)
        for i in range(20):
            ds = copy(self.ds)
            ds.name = "SITA0101-DS%03d" % i
            self.cr.datastore.append(ds)
        self.objects[self.vim.Folder] = [self.vim.Folder(name="App%02d" % i, parent=self.dc.vmFolder) for i in range(65)]
        self.cr.datastore.append(NS(name="SITA0101-DS99"))
        result = self.run_module(shortlist=True, clusters_allowed=["*-CL0*"])
        self.assertFalse(result["failed"], result)
        self.assertEqual(len([n for n in result["notes"] if "omitted unreadable inventory" in n]), 1)
        short = result["vm"]["shortlist"]
        self.assertEqual(len(short["clusters"]), 40)
        self.assertEqual(len(short["datastores"]), 40)
        self.assertEqual({len(d) for d in short["datastores"].values()}, {15})
        self.assertEqual(len(next(iter(short["folders"].values()))), 60)

    def test_the_shortlist_never_skips_a_vcenter_it_cannot_read(self):
        # review 1.117 b1: the VM's name must be free in every vCenter. The propose step (shortlist on) skipped an
        # unreadable vCenter with a note and could show a ready plan the build then refuses
        outside = "vc02.corp.example.mil"
        self.outside_objects = {outside: {self.vim.ComputeResource: [], self.vim.Folder: []}}
        self.copies = []

        def connect(name, certs):
            if name == outside:
                raise RuntimeError("cannot log in to %s" % outside)
            return NS(RetrieveContent=lambda: name)
        self.connect = connect
        for vcenter in (self.vc, ""):
            result = self.run_module(shortlist=True, vcenter=vcenter)
            self.assertTrue(result["failed"], result)
            self.assertIn("could not be checked there", result["msg"])

    def test_a_single_hosts_own_datastore_counts_as_for_automatic_placement(self):
        # review 1.117 b1: one rule for "shared". A standalone host's local datastore is a place the job itself may
        # choose, so the shortlist and a changed placement measure it the same way
        self.cr.host = self.cr.host[:1]
        self.ds.summary.multipleHostAccess = False
        self.ds.host = self.ds.host[:1]
        self.ds.summary.freeSpace = 80 * G
        short = self.run_module(shortlist=True, mem_target_pct=100)["vm"]["shortlist"]
        stores = short["datastores"]["|".join((self.vc, self.dc.name, self.cr.name))]
        self.assertTrue(stores[0]["fits"], stores)
        args = dict(pinned=True, datacenter="", mem_target_pct=100,
                    checked_spec=dict(template=self.tpl.name, cpu="4", memory_gb="16", disks_gb="10"))
        result = self.run_module(**args)
        self.assertFalse(result["failed"], result)

    def test_an_approved_unshared_datastore_still_builds(self):
        # review 1.117 fix round: not shared and approved (a warning) builds; not approved, or require_fit, refuses
        self.ds.summary.multipleHostAccess = False
        self.ds.host = self.ds.host[:1]
        args = dict(pinned=True, mem_target_pct=100)
        self.assertFalse(self.run_module(pinned_ok=["datastore", "unshared"], pinned_pct={"datastore": 76}, **args)["failed"])
        self.assertIn("not shared", self.run_module(pinned_ok=["datastore"], pinned_pct={"datastore": 76}, **args)["msg"])
        self.assertIn("not shared", self.run_module(**args)["msg"])
        self.assertTrue(self.run_module(pinned_ok=["datastore", "unshared"], pinned_pct={"datastore": 76}, require_fit=True, **args)["failed"])

    def test_changed_placement_requires_fit_and_checked_size(self):
        args = dict(pinned=True, datacenter="", checked_spec=dict(template=self.tpl.name, cpu="4", memory_gb="16", disks_gb="10"))
        self.assertFalse(self.run_module(**args)["failed"])
        self.ds.summary.multipleHostAccess = False
        self.ds.host.pop()
        self.assertIn("not shared", self.run_module(**args)["msg"])
        self.assertIn("not shared", self.run_module(**dict(args, datacenter=self.dc.name), check=False)["msg"])
        self.ds.summary.multipleHostAccess = True
        self.assertIn("VM size differs", self.run_module(**args, memory_mb=1024)["msg"])

    def test_pinned_build_checks_cpu_and_allows_only_the_approved_warning(self):
        args = dict(pinned=True, mem_target_pct=70, pinned_ok=["cluster"], pinned_pct={"cluster": 76},
                    checked_spec=dict(template=self.tpl.name, cpu="4", memory_gb="16", disks_gb="10"))
        import jinja2.nativetypes
        import yaml
        with open(os.path.join(os.path.dirname(__file__), "..", "roles/vmware_vm/tasks/deploy_build_one.yml")) as f:
            expr = yaml.safe_load(f)[0]["site_vmware_deploy"]["checked_spec"]
        pin = {"checked_spec": args["checked_spec"]}
        args["checked_spec"] = jinja2.nativetypes.NativeEnvironment().from_string(expr).render(_vd_pin=pin)
        self.assertTrue(self.run_module(check=False, expect_clone=True, **args)["vm"]["created"])
        self.assertTrue(self.run_module(check=False, **args, require_fit=True)["failed"])
        self.tpl.config.hardware.numCPU = 8
        self.assertIn("VM size differs", self.run_module(check=False, **args)["msg"])

    def test_pinned_warning_limits_drift_and_requires_shared_accessible_storage(self):
        args = dict(pinned=True, pinned_ok=["datastore"], pinned_pct={"datastore": 86})
        self.ds.summary.freeSpace = 30 * G
        refused = self.run_module(**args)
        self.assertTrue(refused["failed"], refused)
        self.assertIn(self.ds.name + ": 96% now, 86% when approved", refused["msg"])
        self.ds.summary.freeSpace = 39.5 * G
        self.assertTrue(self.run_module(check=False, expect_clone=True, **args)["vm"]["created"])
        self.ds.summary.multipleHostAccess = False
        self.ds.host.pop()
        self.assertIn("not shared", self.run_module(**args)["msg"])
        self.ds.summary.accessible = False
        self.assertIn("not accessible", self.run_module(**args)["msg"])

    def test_pod_template_and_automatic_placement(self):
        vm = self.run_module(datastore=self.pod.name)["vm"]
        self.assertEqual((vm["chosen"]["datastore"], vm["fit"]["datastore"]["name"]), ("pod", self.ds.name))
        for choice, candidates in (("template", []), ("auto", ["*"])):
            vm = self.run_module(cluster="", datastore="", folder="", cluster_candidates=candidates, datastore_candidates=candidates)["vm"]
            self.assertEqual(vm["chosen"], dict(cluster=choice, datastore=choice, folder="template"))
            self.assertEqual(vm["fit"]["cluster"]["name"], self.cr.name)

    def test_pins_refuse_new_warnings_and_absolute_shortage(self):
        args = dict(pinned=True, mem_target_pct=70, datastore_max_used_pct=70)
        for warned, what in (([], "cluster"), (["cluster"], "datastore"), (["datastore"], "cluster")):
            result = self.run_module(check=False, pinned_ok=warned, **args)
            self.assertTrue(result["failed"])
            self.assertIn(what, result["msg"])
            self.assertIn("run the workflow again: it is checked and approved again", result["msg"])
        self.assertFalse(self.run_module(pinned_ok=["cluster", "datastore"], **args)["failed"])
        result = self.run_module(check=False, datastore_planned={self.ds.name: 25}, pinned_ok=["cluster", "datastore"], **args)
        self.assertIn("no longer has room", result["msg"])
        self.assertTrue(self.run_module(pinned=True, datastore=self.pod.name)["failed"])
        self.assertTrue(self.run_module(pinned=True, cluster="", cluster_candidates=["*"])["failed"])


    def test_a_pinned_build_counts_a_vm_already_cloned_once(self):
        # review 1.117 a1: two VMs approved onto one datastore of 200 GB, 100 GB free, each 26 GB at full size (10 GB disk +
        # 16 GB memory). The check before the first clone counts VM 1's planned space: VM 2 = (100 + 26 + 26) / 200 = 76 %.
        # VM 1 is cloned: 74 GB free. At VM 2's clone the datastore as it is now: (126 + 26) / 200 = 76 %, under 85 %.
        # VM 1 counted twice (its clone and its planned 26 GB) gives (152 + 26) / 200 = 89 %: VM 2 refused half way.
        self.ds.summary.capacity, self.ds.summary.freeSpace = 200 * G, 100 * G
        args = dict(pinned=True, pinned_ok=["cluster"], datastore_max_used_pct=85)
        before = self.run_module(datastore_planned={self.ds.name: 26}, **args)
        self.assertFalse(before["failed"], before)
        self.assertEqual(before["vm"]["fit"]["datastore"]["pct_after"], 76)
        self.ds.summary.freeSpace = 74 * G
        twice = self.run_module(datastore_planned={self.ds.name: 26}, **args)
        self.assertTrue(twice["failed"])
        self.assertIn("89", twice["msg"])
        # deploy_build_one.yml: in a pinned build, the module gets no planned space at the clone, only at the check before it
        import jinja2
        import yaml
        with open(os.path.join(os.path.dirname(__file__), "..", "roles", "vmware_vm", "tasks", "deploy_build_one.yml")) as f:
            task = next(t for t in yaml.safe_load(f) if "site_vmware_deploy" in t)
        expr = jinja2.Environment()
        expr.filters["bool"] = lambda v: v is True or str(v).lower() in ("true", "yes", "1")
        planned = {self.ds.name: 26}
        tpl = expr.from_string(task["site_vmware_deploy"]["datastore_planned"])
        render = lambda **kw: tpl.render(_vd_ds_planned=planned, **kw)      # noqa: E731
        self.assertEqual(render(_vd_pinned=True, _vd_pre=False), "{}")
        self.assertEqual(render(_vd_pinned=True, _vd_pre=True), str(planned))
        self.assertEqual(render(_vd_pinned=False, _vd_pre=False), str(planned))
        at_clone = self.run_module(datastore_planned={}, **args)
        self.assertFalse(at_clone["failed"], at_clone)
        self.assertEqual(at_clone["vm"]["fit"]["datastore"]["pct_after"], 76)

    def test_check_mode_keeps_the_template_network_notes(self):
        # review 1.117 a1: the propose step (check mode) reports a template adapter that does not connect at power on
        result = self.run_module()
        self.assertFalse(result["failed"], result)
        self.assertTrue(any("Network adapter 3 is not set to connect at power on" in n for n in result["notes"]), result["notes"])

    def test_a_pinned_build_leaves_a_vm_already_built_whatever_its_fit(self):
        # review 1.117 a1: a VM an earlier run built adds nothing to its cluster or datastore, so a relaunched
        # build is not refused because the cluster or datastore is fuller now
        built = NS(name="vm-app01", runtime=NS(host=self.cr.host[0], powerState="poweredOn"), parent=self.dc.vmFolder, datastore=[self.ds],
                   config=NS(hardware=NS(device=[], memoryMB=16 * 1024, numCPU=4)), guest=None)
        self.others = [(built, {"name": "vm-app01", "config.template": False, "runtime.powerState": "poweredOn",
                                "config.annotation": deploy.with_mark("Template: rhel9-gold", "CHG0030001", "built")})]
        result = self.run_module(check=False, pinned=True, mem_target_pct=10, datastore_max_used_pct=10)
        self.assertFalse(result["failed"], result)
        self.assertTrue(result["vm"]["existing"])
        result = self.run_module(check=False, pinned=True, cluster="SITA0101-CL09")
        self.assertIn("has moved", result["msg"])


class SnapshotSizes(unittest.TestCase):
    # files: 1 base disk, 2 = delta after s1, 3 = delta after s2 (running state), 10/11 state files, 12 memory of s2
    FILES = {1: 100 * G, 2: 3 * G, 3: 5 * G, 10: 1024, 11: 2048, 12: 4 * G}

    def test_chain_of_two(self):
        layouts = {"s1": {"data": 10, "memory": -1, "disks": {2000: [[1]]}},
                   "s2": {"data": 11, "memory": 12, "disks": {2000: [[1], [2]]}}}
        running = {2000: [[1], [2], [3]]}
        sizes = m.snapshot_sizes(self.FILES, layouts, running, {None: ["s1"], "s1": ["s2"], "s2": []}, "s2")
        self.assertEqual(sizes["s1"], 1024 + 3 * G)          # its state file + the delta written after it (until s2)
        self.assertEqual(sizes["s2"], 2048 + 4 * G + 5 * G)  # state + memory + the delta of the running state

    def test_reverted_branch(self):
        # running on s1 again (reverted), s2 is a leaf off the path: it keeps only its own files
        layouts = {"s1": {"data": 10, "memory": -1, "disks": {2000: [[1]]}},
                   "s2": {"data": 11, "memory": -1, "disks": {2000: [[1], [2]]}}}
        running = {2000: [[1], [3]]}
        sizes = m.snapshot_sizes(self.FILES, layouts, running, {None: ["s1"], "s1": ["s2"], "s2": []}, "s1")
        self.assertEqual(sizes["s1"], 1024 + 5 * G)
        self.assertEqual(sizes["s2"], 2048)

    def test_two_disks_and_missing_files(self):
        layouts = {"s1": {"data": 99, "memory": None, "disks": {2000: [[1]], 2001: [[1]]}}}
        running = {2000: [[1], [2]], 2001: [[1], [3, 2]]}
        sizes = m.snapshot_sizes(self.FILES, layouts, running, {None: ["s1"], "s1": []}, "s1")
        self.assertEqual(sizes["s1"], 3 * G + 5 * G + 3 * G)   # unknown state file key counts 0

    def test_no_layout(self):
        self.assertEqual(m.snapshot_sizes({}, {}, {}, {}, None), {})


class SnapshotCreators(unittest.TestCase):
    def test_matching(self):
        snaps = [("s1", 10_000), ("s2", 10_030), ("s3", 50_000), ("s4", 90_000)]
        events = [(9_990, "CORP\\alice"), (10_025, "svc_aap"), (49_000, "CORP\\bob"), (95_000, "late")]
        self.assertEqual(m.snapshot_creators(snaps, events),
                         {"s1": "CORP\\alice", "s2": "svc_aap", "s3": "CORP\\bob", "s4": ""})

    def test_each_event_once_and_no_events(self):
        self.assertEqual(m.snapshot_creators([("a", 100), ("b", 101)], [(99, "u")]), {"a": "u", "b": ""})
        self.assertEqual(m.snapshot_creators([("a", 100)], []), {"a": ""})


class ProtectedCheck(unittest.TestCase):
    """site_vmware_protected_check.unmatched: which protected names and patterns match none of the VM names read."""
    def test_unmatched(self):
        import site_vmware_protected_check as pc
        names = ["AAP01", "VCSA01", "[Test] VM01", "web01", "web02"]
        got = pc.unmatched([{"setting": "vmware_protected_vms", "names": ["aap01", "VCSA1", "web*", "db*", "[Test] VM01", "AAP01"]},
                            {"setting": "vm_snapshot_cleanup_exclude_vms", "names": ["nope01", "web0?"]}], names)
        self.assertEqual(got, [{"setting": "vmware_protected_vms", "name": "VCSA1"}, {"setting": "vmware_protected_vms", "name": "db*"},
                               {"setting": "vm_snapshot_cleanup_exclude_vms", "name": "nope01"}])
        self.assertEqual(pc.unmatched([{"setting": "x", "names": []}], names), [])
        self.assertEqual(pc.unmatched([{"setting": "x", "names": ["a"]}], []), [{"setting": "x", "name": "a"}])


class SnapshotGuestIps(unittest.TestCase):
    """Every guest IP of the VM (the snapshot holds know the AAP server by any of them, not only the primary)."""
    def test_primary_and_every_nic(self):
        class Nic(object):
            def __init__(self, ips):
                self.ipAddress = ips
        pr = {"guest.ipAddress": "192.0.2.10", "guest.net": [Nic(["192.0.2.10", "192.0.2.11"]), Nic(None), Nic(["fe80::1"])]}
        self.assertEqual(m._ips(pr), ["192.0.2.10", "192.0.2.11", "fe80::1"])

    def test_no_guest_info(self):
        self.assertEqual(m._ips({}), [])


class VmCreated(unittest.TestCase):
    DAY = 86400.0
    NOW = 1760000000.0
    SINCE = NOW - 7 * 86400

    def ev(self, t, typ, moid, name, user="CORP\\jdoe", source=""):
        return {"type": typ, "time": self.NOW - t * self.DAY, "user": user, "moid": moid, "name": name, "source": source, "vcenter": "vc1"}

    def test_the_week_by_creation_date_and_events(self):
        vms = [{"moid": "vm-1", "name": "web01", "created": self.NOW - 2 * self.DAY, "template": False,
                "annotation": "Deployed from rhel9-gold for INC0012345 by AAP job 42 (operator1), 2026-10-09 UTC.", "vcenter": "vc1"},
               {"moid": "vm-2", "name": "old01", "created": self.NOW - 30 * self.DAY, "template": False, "annotation": "", "vcenter": "vc1"},
               {"moid": "vm-3", "name": "tpl", "created": self.NOW - 1 * self.DAY, "template": True, "annotation": "", "vcenter": "vc1"},
               {"moid": "vm-4", "name": "db01", "created": None, "template": False, "annotation": "", "vcenter": "vc1"}]
        events = [self.ev(2, "VmCreatedEvent", "vm-1", "web01", "VSPHERE.LOCAL\\svc_aap"),
                  self.ev(2, "VmDeployedEvent", "vm-1", "web01", "VSPHERE.LOCAL\\svc_aap", "rhel9-gold"),
                  self.ev(3, "VmClonedEvent", "vm-4", "db01", source="db00"),
                  self.ev(5, "VmCreatedEvent", "vm-9", "scratch01"), self.ev(4, "VmRemovedEvent", "vm-9", "scratch01"),
                  self.ev(9, "VmCreatedEvent", "vm-8", "gone-before")]
        rows = vc.created_rows(vms, events, self.SINCE, self.NOW)
        self.assertEqual([r["vm"] for r in rows], ["scratch01", "db01", "web01"])      # oldest first; not old01, the template, gone-before
        web = rows[2]
        self.assertEqual((web["how"], web["by"], web["ticket"], web["template"], web["aap"], web["deleted"]),
                         ("deployed from template rhel9-gold", "VSPHERE.LOCAL\\svc_aap", "INC0012345", "rhel9-gold", True, False))
        db = rows[1]   # no creation date (before vSphere 6.7): its event's time
        self.assertEqual((db["how"], db["by"], db["aap"]), ("cloned from db00", "CORP\\jdoe", False))
        self.assertTrue(db["created"].endswith("Z"))
        gone = rows[0]
        self.assertEqual((gone["deleted"], gone["how"], gone["removed"] != ""), (True, "created new", True))

    def test_the_ticket_and_template_from_the_notes(self):
        new = "CTASK0010009 - built 2026-10-20\nTemplate: Windows 2022 gold\nAAP job 42 (operator1)\nService: SQL Server"
        self.assertEqual(vc.aap_note(new), ("CTASK0010009", "Windows 2022 gold"))
        self.assertEqual(vc.aap_note("CTASK0010009 - building 2026-10-20"), ("CTASK0010009", ""))   # no Template line (edited)
        self.assertEqual(vc.aap_note("Patched 2026-10-20\n" + new), ("CTASK0010009", "Windows 2022 gold"))  # a line added on top
        old = "Deployed from rhel9-gold for INC0012345 by AAP job 42 (operator1), 2026-10-09 UTC.\n[site-automation ticket=INC0012345 state=built]"
        self.assertEqual(vc.aap_note(old), ("INC0012345", "rhel9-gold"))
        for other in ("", "Web server - built by hand", "db - built 2026-10-20 by Bob", "Template: x"):
            self.assertIsNone(vc.aap_note(other), other)
        rows = vc.created_rows([{"moid": "vm-1", "name": "sql01", "created": self.NOW - self.DAY, "template": False, "annotation": new}], [],
                               self.SINCE, self.NOW)
        self.assertEqual((rows[0]["ticket"], rows[0]["template"], rows[0]["aap"]), ("CTASK0010009", "Windows 2022 gold", True))

    def test_no_events_a_vm_still_counts_by_its_date(self):
        rows = vc.created_rows([{"moid": "vm-1", "name": "a", "created": self.NOW - self.DAY, "template": False, "annotation": ""}], [],
                               self.SINCE, self.NOW)
        self.assertEqual((len(rows), rows[0]["by"], rows[0]["how"]), (1, "", ""))
        self.assertEqual(vc.created_rows([], [], self.SINCE, self.NOW), [])


    def test_an_inaccessible_vm_keeps_its_row_and_the_others_are_read(self):
        import datetime
        from pyVmomi import vim

        class View(vim.view.ContainerView):
            def __init__(self, objs):
                vim.view.ContainerView.__init__(self, "session[1]view-1")
                self._objs = objs
            view = property(lambda s: s._objs)

            def Destroy(self):
                pass

        class VmCreatedEvent(object):           # as vCenter's event of the inaccessible VM (it has no creation date to read)
            def __init__(self, key, moid, name, t):
                self.key, self.createdTime, self.userName, self.datacenter = key, t, "CORP\\jdoe", None
                self.vm = _Obj(name=name, vm=_Obj(_moId=moid))
        t = datetime.datetime.fromtimestamp(self.NOW - self.DAY, tz=datetime.timezone.utc)
        ok = _Obj(_moId="vm-1", parent=None, guest=None, runtime=_Obj(powerState="poweredOn", host=None),
                  config=_Obj(template=False, createDate=t, annotation="", guestFullName="Red Hat Enterprise Linux 9",
                              hardware=_Obj(numCPU=2, memoryMB=4096, device=[])))
        lost = _Obj(_moId="vm-2", parent=None, guest=None, runtime=_Obj(powerState="poweredOff", host=None), config=None)
        names = {"vm-1": "web01", "vm-2": "web02"}

        def retrieve(specs):
            out = []
            for v in specs[0].objectSet[0].obj.view:
                props = [_Obj(name="name", val=names[v._moId])]
                if v.config is not None:
                    props += [_Obj(name="config." + k, val=getattr(v.config, k)) for k in ("template", "createDate", "annotation")]
                out.append(_Obj(obj=v, propSet=props))
            return out
        col = _Obj(SetCollectorPageSize=lambda n: None, latestPage=[VmCreatedEvent(1, "vm-2", "web02", t)],
                   ReadPreviousEvents=lambda n: [], DestroyCollector=lambda: None)
        content = _Obj(rootFolder=_Obj(), viewManager=_Obj(CreateContainerView=lambda root, kinds, rec: View([ok, lost])),
                       eventManager=_Obj(CreateCollectorForEvents=lambda spec: col), propertyCollector=_Obj(RetrieveContents=retrieve))
        rows = vc._read(content, {"datacenter": None}, self.SINCE, self.NOW, "vc01.example.mil")
        by = dict((r["vm"], r) for r in rows)
        self.assertEqual(sorted(by), ["web01", "web02"])
        self.assertEqual((by["web01"]["cpu"], by["web01"]["power"]), (2, "poweredOn"))
        self.assertEqual(by["web02"]["power"], "inaccessible")
        self.assertNotIn("cpu", by["web02"])
        self.assertFalse(by["web02"]["deleted"])


class AlarmEvents(unittest.TestCase):
    def test_category(self):
        self.assertEqual(al.category_of("X", "warning"), "warning")
        self.assertEqual(al.category_of("com.vmware.x", "", "error"), "error")       # an extended event's severity
        self.assertEqual(al.category_of("GeneralHostErrorEvent"), "error")            # vCenter did not say: from the name
        self.assertEqual(al.category_of("GeneralHostWarningEvent"), "warning")
        self.assertEqual(al.category_of("HostConnectionLostEvent"), "error")
        self.assertEqual(al.category_of("VmPoweredOnEvent"), "info")

    def test_classify(self):
        self.assertEqual(al.classify("BadUsernameSessionEvent", "info"), ("login", "warning"))
        self.assertEqual(al.classify("HostNotRespondingEvent", "error"), ("connection", "critical"))
        self.assertEqual(al.classify("HostShutdownEvent", "info"), ("connection", "info"))
        self.assertEqual(al.classify("VmGuestShutdownEvent", "info", "CORP\\admin"), ("vm", "info"))
        self.assertEqual(al.classify("VmPoweredOffEvent", "info", ""), ("vm", "warning"))      # nobody asked
        self.assertEqual(al.classify("VmPoweredOffEvent", "info", "CORP\\admin"), ("vm", "info"))
        self.assertEqual(al.classify("VmFailoverFailed", "error"), ("vm", "critical"))
        self.assertEqual(al.classify("com.vmware.vc.ha.VmRestartedByHAEvent", "warning"), ("vm", "warning"))
        self.assertEqual(al.classify("SomethingErrorEvent", "error"), ("other", "critical"))
        self.assertEqual(al.classify("SomethingEvent", "warning"), ("other", "warning"))
        self.assertEqual(al.classify("VmPoweredOnEvent", "info"), (None, None))                # not wanted
        self.assertEqual(al.classify("BadUsernameSessionEvent", "info", login_types=[]), (None, None))   # list emptied

    def test_login_parts(self):
        self.assertEqual(al.login_parts("Cannot login svc_scan@192.0.2.3"), ("svc_scan", "192.0.2.3"))
        self.assertEqual(al.login_parts("", "u1", "192.0.2.1"), ("u1", "192.0.2.1"))
        self.assertEqual(al.login_parts("Login failed", args={"userName": "a@vsphere.local", "client": "192.0.2.9"}),
                         ("a@vsphere.local", "192.0.2.9"))
        self.assertEqual(al.login_parts("no address here"), ("", ""))

    def test_event_record(self):
        r = al.event_record({"key": 1, "type": "BadUsernameSessionEvent", "message": "", "login_user": "svc", "ip": "192.0.2.99",
                             "host": "esx01", "time": "2026-10-05T03:52:47Z"})
        self.assertEqual((r["group"], r["severity"], r["message"], r["login_user"], r["ip"]),
                         ("login", "warning", "Cannot login svc@192.0.2.99", "svc", "192.0.2.99"))
        r = al.event_record({"key": 2, "type": "HostConnectionLostEvent", "host": "esx02", "message": None})
        self.assertEqual((r["group"], r["severity"], r["message"]), ("connection", "critical", "Host esx02 lost its connection to vCenter"))
        self.assertIsNone(al.event_record({"key": 3, "type": "VmPoweredOnEvent", "category": "info"}))
        r = al.event_record({"key": 4, "type": "esx.problem.storage.connectivity.lost", "severity": "error", "message": "Lost  connectivity\n to x"})
        self.assertEqual((r["group"], r["severity"], r["message"]), ("other", "critical", "Lost connectivity to x"))

    def test_alarm_records(self):
        names = {"host-1": {"name": "esx01", "cluster": "CL1", "datacenter": "DC1"}, "group-d1": {"name": "vc", "cluster": "", "datacenter": ""}}
        defs = {"alarm-1": {"name": "Host connection and power state", "description": "d"}, "alarm-2": {"name": "vSphere Health", "description": ""}}
        states = [{"key": "k1", "kind": "host", "moid": "host-1", "alarm": "alarm-1", "status": "yellow", "time": "2026-10-05T01:00:00Z"},
                  {"key": "k1", "kind": "host", "moid": "host-1", "alarm": "alarm-1", "status": "yellow", "time": "2026-10-05T01:00:00Z"},
                  {"key": "k2", "kind": "vcenter", "moid": "group-d1", "alarm": "alarm-2", "status": "red", "time": "2026-10-04T01:00:00Z",
                   "acknowledged": True, "acknowledged_by": "CORP\\op"},
                  {"key": "k3", "kind": "vm", "moid": "vm-9", "alarm": "alarm-1", "status": "red", "time": "2026-10-05T02:00:00Z"},
                  {"key": "k4", "kind": "host", "moid": "host-1", "alarm": "alarm-1", "status": "green", "time": ""}]
        out = al.alarm_records(states, names, defs, ["vcenter", "datacenter", "cluster", "host"])
        self.assertEqual([(a["entity"], a["severity"], a["alarm"]) for a in out],       # deduplicated, no VM, no green, red first
                         [("vc", "critical", "vSphere Health"), ("esx01", "warning", "Host connection and power state")])
        self.assertEqual((out[1]["cluster"], out[1]["datacenter"], out[0]["acknowledged"], out[0]["acknowledged_by"]),
                         ("CL1", "DC1", True, "CORP\\op"))
        self.assertEqual(len(al.alarm_records(states, names, defs, ["vm"])), 1)


class AlarmDefaultsMatchModule(unittest.TestCase):
    def test_event_type_lists(self):
        import yaml
        with open(os.path.join(os.path.dirname(__file__), "..", "roles", "vmware_vm", "defaults", "main.yml")) as fh:
            d = yaml.safe_load(fh)
        self.assertEqual(d["vm_alarm_login_event_types"], al.LOGIN_EVENTS)
        self.assertEqual(d["vm_alarm_connection_event_types"], al.CONNECTION_EVENTS)
        self.assertEqual(d["vm_alarm_vm_event_types"], al.VM_EVENTS)


class FakeHost(object):
    """An ESXi host for secure_host(): its state, and every call that would change it."""
    MUTATING = ("stop_service", "start_service", "set_policy", "set_option", "set_lockdown", "set_exceptions")

    def __init__(self, ssh=(True, "on"), opts=None, lockdown="disabled", exceptions=None, fail=None):
        self.svc = {"TSM-SSH": ssh, "TSM": (False, "off")}
        self.opts = dict(opts if opts is not None else {"UserVars.ESXiShellTimeOut": 0, "UserVars.ESXiShellInteractiveTimeOut": 0})
        self.mode, self.exc, self.calls, self.fail = lockdown, list(exceptions or []), [], fail or {}

    def _call(self, name, *a):
        self.calls.append((name,) + a)
        if name in self.fail:
            raise self.fail[name]

    def services(self):
        return dict(self.svc)

    def stop_service(self, k):
        self._call("stop_service", k)
        self.svc[k] = (False, self.svc[k][1])

    def start_service(self, k):
        self._call("start_service", k)
        self.svc[k] = (True, self.svc[k][1])

    def set_policy(self, k, p):
        self._call("set_policy", k, p)
        self.svc[k] = (self.svc[k][0], p)

    def option(self, k):
        if k not in self.opts:
            raise KeyError(k)
        return self.opts[k]

    def set_option(self, k, v):
        self._call("set_option", k, v)
        self.opts[k] = int(v)

    def lockdown(self):
        return self.mode

    def set_lockdown(self, m):
        self._call("set_lockdown", m)
        self.mode = m

    def exceptions(self):
        return list(self.exc)

    def set_exceptions(self, users):
        self._call("set_exceptions", list(users))
        self.exc = list(users)


class NoPermission(Exception):
    privilegeId = "Host.Config.Settings"


WANT = {"services": {"TSM-SSH": "disabled"}, "labels": {"TSM-SSH": "SSH", "TSM": "ESXi Shell"},
        "settings": {"UserVars.ESXiShellTimeOut": 600, "UserVars.ESXiShellInteractiveTimeOut": "600"},
        "lockdown": "normal", "exception_users": ["svc_scan", "svc_mon"]}


class EsxiSecurity(unittest.TestCase):
    def test_dry_run_changes_nothing(self):
        h = FakeHost(exceptions=["svc_mon"])
        r = es.secure_host(h, WANT, check_mode=True)
        self.assertEqual(h.calls, [])                                    # not one change
        self.assertEqual(r["changes"], ["SSH stopped and set to start manually", "UserVars.ESXiShellInteractiveTimeOut 0 -> 600",
                                        "UserVars.ESXiShellTimeOut 0 -> 600", "lockdown exception users added: svc_scan",
                                        "lockdown disabled -> normal"])
        self.assertEqual(r["before"]["SSH"], "running, starts with the host")

    def test_apply_in_order_then_nothing_to_do(self):
        h = FakeHost(exceptions=["SVC_MON"])
        r = es.secure_host(h, WANT)
        self.assertEqual(r["errors"], [])
        names = [c[0] for c in h.calls]
        self.assertEqual(names[:2], ["stop_service", "set_policy"])
        self.assertLess(names.index("set_exceptions"), names.index("set_lockdown"))        # exceptions BEFORE lockdown
        self.assertIn(("set_exceptions", ["SVC_MON", "svc_scan"]), h.calls)                  # added, never removed (any case)
        self.assertEqual((h.svc["TSM-SSH"], h.mode, h.opts["UserVars.ESXiShellTimeOut"]), ((False, "off"), "normal", 600))
        h.calls = []
        again = es.secure_host(h, WANT)
        self.assertEqual((h.calls, again["changes"], again["errors"]), ([], [], []))         # a second run: nothing

    def test_strict_is_left_alone(self):
        h = FakeHost(ssh=(False, "off"), opts={"UserVars.ESXiShellTimeOut": 600, "UserVars.ESXiShellInteractiveTimeOut": 600},
                     lockdown="strict", exceptions=["svc_scan", "svc_mon"])
        r = es.secure_host(h, WANT)
        self.assertEqual((h.calls, r["changes"]), ([], []))
        self.assertEqual(r["notes"], ["lockdown is strict: left as it is (stricter than normal)"])

    def test_missing_privilege_is_named_and_the_rest_still_runs(self):
        h = FakeHost(fail={"set_option": NoPermission()})
        r = es.secure_host(h, dict(WANT, exception_users=[]))
        self.assertEqual(r["errors"][0], "UserVars.ESXiShellInteractiveTimeOut: the vCenter account lacks the privilege "
                                         "Host.Config.Settings on this host")
        self.assertEqual(h.mode, "normal")                                                 # lockdown still set
        self.assertEqual(h.svc["TSM-SSH"], (False, "off"))

    def test_unknown_setting_and_failed_exceptions(self):
        h = FakeHost(fail={"set_exceptions": RuntimeError("boom")})
        r = es.secure_host(h, dict(WANT, settings={"UserVars.NoSuch": 1}))
        self.assertIn("UserVars.NoSuch: the host has no such setting", r["errors"])
        self.assertTrue(any(e.startswith("lockdown exception users: RuntimeError: boom - lockdown left disabled") for e in r["errors"]))
        self.assertEqual(h.mode, "disabled")                       # not locked: the exception users could not be added first

    def test_enable_and_disable_lockdown(self):
        h = FakeHost(ssh=(False, "off"), lockdown="normal")
        r = es.secure_host(h, {"services": {"TSM-SSH": "enabled"}, "labels": {"TSM-SSH": "SSH"}, "lockdown": "disabled"})
        self.assertEqual([c[0] for c in h.calls], ["set_policy", "start_service", "set_lockdown"])
        self.assertEqual(r["changes"], ["SSH started and set to start with the host", "lockdown normal -> disabled"])

    def test_ssh_and_shell_both_off(self):
        h = FakeHost()
        h.svc["TSM"] = (True, "on")
        r = es.secure_host(h, {"services": {"TSM-SSH": "disabled", "TSM": "disabled"}, "labels": {"TSM-SSH": "SSH", "TSM": "ESXi Shell"}})
        self.assertEqual((h.svc["TSM-SSH"], h.svc["TSM"]), ((False, "off"), (False, "off")))
        self.assertEqual(sorted(r["changes"]), ["ESXi Shell stopped and set to start manually", "SSH stopped and set to start manually"])
        self.assertEqual(r["before"]["ESXi Shell"], "running, starts with the host")

    def test_same_value_and_faults(self):
        self.assertTrue(es.same_value(600, "600"))
        self.assertFalse(es.same_value(0, 600))
        self.assertTrue(es.same_value(True, "true"))
        self.assertFalse(es.same_value(600, "ten"))
        self.assertTrue(es.same_value("info", "info"))
        self.assertEqual(es.fault_text(RuntimeError("x  y")), "RuntimeError: x y")

    def test_pick_hosts(self):
        hs = [{"name": "esx01.corp.example.mil", "cluster": "PROD", "datacenter": "DC1"}, {"name": "esx02.corp.example.mil", "cluster": "LAB", "datacenter": "DC1"},
              {"name": "esx03.corp.example.mil", "cluster": "PROD", "datacenter": "DC2"}]
        self.assertEqual([h["name"] for h in es.pick_hosts(hs)[0]], ["esx01.corp.example.mil", "esx02.corp.example.mil", "esx03.corp.example.mil"])
        self.assertEqual([h["name"] for h in es.pick_hosts(hs, names=["ESX0[12]"])[0]], ["esx01.corp.example.mil", "esx02.corp.example.mil"])
        self.assertEqual([h["name"] for h in es.pick_hosts(hs, clusters=["prod"], datacenter="DC1")[0]], ["esx01.corp.example.mil"])
        picked, excluded = es.pick_hosts(hs, exclude=["esx02"])
        self.assertEqual(([h["name"] for h in picked], [h["name"] for h in excluded]),
                         (["esx01.corp.example.mil", "esx03.corp.example.mil"], ["esx02.corp.example.mil"]))


class _NS(object):
    def __init__(self, **kw):
        self.__dict__.update(kw)


class FailoverLevelAdmissionControlPolicy(_NS):
    pass


class FailoverResourcesAdmissionControlPolicy(_NS):
    pass


class HealthFacts(unittest.TestCase):
    def test_ha(self):
        off = _NS(dasConfig=_NS(enabled=False))
        self.assertEqual(hl.ha_facts(off, None)["enabled"], False)
        self.assertEqual(hl.ha_facts(None, None)["enabled"], False)
        lvl = _NS(dasConfig=_NS(enabled=True, hostMonitoring="enabled", admissionControlEnabled=True,
                                admissionControlPolicy=FailoverLevelAdmissionControlPolicy(failoverLevel=1)))
        f = hl.ha_facts(lvl, _NS(admissionControlInfo=_NS(currentFailoverLevel=0)))
        self.assertEqual((f["admission"], f["admission_hosts"], f["failover_level_now"], f["host_monitoring"]), ("hosts", 1, 0, "enabled"))
        # older servers: the level from the summary
        self.assertEqual(hl.ha_facts(lvl, _NS(admissionControlInfo=None, currentFailoverLevel=2))["failover_level_now"], 2)
        pct = _NS(dasConfig=_NS(enabled=True, hostMonitoring="disabled", admissionControlEnabled=True,
                                admissionControlPolicy=FailoverResourcesAdmissionControlPolicy(cpuFailoverResourcesPercent=25,
                                                                                               memoryFailoverResourcesPercent=30)))
        f = hl.ha_facts(pct, _NS(admissionControlInfo=_NS(currentCpuFailoverResourcesPercent=60, currentMemoryFailoverResourcesPercent=20)))
        self.assertEqual((f["admission"], f["admission_cpu_pct"], f["admission_mem_pct"], f["cpu_left_pct"], f["mem_left_pct"]),
                         ("percent", 25, 30, 60, 20))
        noadm = _NS(dasConfig=_NS(enabled=True, admissionControlEnabled=False, admissionControlPolicy=None))
        self.assertEqual(hl.ha_facts(noadm, None)["admission"], "off")

    def test_drs(self):
        f = hl.drs_facts(_NS(drsConfig=_NS(enabled=True, defaultVmBehavior="manual")), _NS(drsScore=88), [1, 2], [_NS(faultsByVm=[1, 2, 3])])
        self.assertEqual(f, {"enabled": True, "behavior": "manual", "recommendations": 2, "faults": 3, "score": 88})
        self.assertEqual(hl.drs_facts(_NS(drsConfig=None), None, None, None),
                         {"enabled": False, "behavior": "", "recommendations": 0, "faults": 0, "score": None})

    def test_sensors(self):
        st = lambda k: _NS(key=k)
        rt = _NS(systemHealthInfo=_NS(numericSensorInfo=[
                     _NS(name="VMware Rollup Health State", healthState=st("red"), sensorType="system"),
                     _NS(name="Power  Supply 2", healthState=st("red"), sensorType="power"),
                     _NS(name="Fan 1", healthState=st("unknown"), sensorType="fan"),
                     _NS(name="Fan 3", healthState=st("Yellow"), sensorType="fan")]),
                 hardwareStatusInfo=_NS(memoryStatusInfo=[_NS(name="DIMM A1", status=st("Red"))], cpuStatusInfo=[_NS(name="CPU 0", status=st("Green"))],
                                        storageStatusInfo=None))
        self.assertEqual(hl.bad_sensors(rt), [{"name": "Power Supply 2", "state": "red", "type": "power"},
                                              {"name": "Fan 3", "state": "yellow", "type": "fan"},
                                              {"name": "DIMM A1", "state": "red", "type": "memory"}])
        # only the rollup is red: it is kept, so the fault is not lost
        only = _NS(systemHealthInfo=_NS(numericSensorInfo=[_NS(name="VMware Rollup Health State", healthState=st("red"), sensorType="system")]),
                   hardwareStatusInfo=None)
        self.assertEqual([x["name"] for x in hl.bad_sensors(only)], ["VMware Rollup Health State"])
        self.assertEqual(hl.bad_sensors(None), [])

    def test_sensor_red_rollup_and_yellow_temperature(self):
        probes = [NS(name=name, healthState=NS(key=state), sensorType=kind) for name, state, kind in
                  (("Hardware Rollup", "red", "system"), ("CPU Temp", "yellow", "temperature"))]
        faults = hl.bad_sensors(NS(systemHealthInfo=NS(numericSensorInfo=probes)))
        self.assertEqual({(s["name"], s["state"]) for s in faults}, {("Hardware Rollup", "red"), ("CPU Temp", "yellow")})

    def read_sensor_inventory(self, reject_property=False):
        sensor = "runtime.healthSystemRuntime"
        class InvalidProperty(Exception):
            name = sensor

        host_type = type("HostSystem", (), {})
        vim = NS(Datacenter=type("DC", (), {}), ClusterComputeResource=type("Cluster", (), {}), HostSystem=host_type,
                 view=NS(ContainerView=object))
        specs = NS(FilterSpec=NS, ObjectSpec=NS, TraversalSpec=NS, PropertySpec=NS)
        model = NS(query=NS(PropertyCollector=specs, InvalidProperty=InvalidProperty))
        def retrieve(filters):
            spec = filters[0].propSet[0]
            if spec.type != host_type:
                return []
            if reject_property and sensor in spec.pathSet:
                raise InvalidProperty()
            missing = [NS(path=sensor, fault=NS(localizedMessage="permission denied"))] if sensor in spec.pathSet else []
            return [NS(obj=NS(_moId="host-1"), propSet=[NS(name="name", val="esx01")], missingSet=missing)]

        content = NS(rootFolder=NS(triggeredAlarmState=[], _moId="root"), about=NS(), viewManager=Mock(),
                     propertyCollector=NS(RetrieveContents=retrieve), setting=Mock(QueryOptions=lambda prefix: []))
        params = dict(datacenter="", sensors=True, host_timeout=2, events_days=0, clock=False, workers=1)
        with patch.object(hl, "vim", vim, create=True), patch.object(hl, "vmodl", model, create=True):
            return hl._read(None, content, params, 0, "vc01")

    def test_sensor_missing_property_note(self):
        result = self.read_sensor_inventory()
        self.assertIn("hardware sensors not read on esx01: permission denied", result["notes"])

    def test_sensor_invalid_property_retry(self):
        result = self.read_sensor_inventory(reject_property=True)
        self.assertEqual(result["hosts"][0]["name"], "esx01")
        self.assertTrue(any("hardware sensors not read" in line for line in result["notes"]))

    def test_temperature_scale_and_hottest_healthy_sensor(self):
        def probe(name, state, value, modifier, units):
            return _NS(name=name, healthState=_NS(key=state), sensorType="temperature",
                       currentReading=value, unitModifier=modifier, baseUnits=units)
        sensors = [probe("CPU1 Temp", "red", 9200, -2, "degrees C"),
                   probe("inlet", "yellow", 140, 0, "Fahrenheit"), probe("CPU2 Temp", "green", 935, -1, "Celsius")]
        sensors.append(probe("Unknown", "gray", None, 0, "C"))
        temperatures = []
        faults, hottest = hl.sensor_facts(_NS(systemHealthInfo=_NS(numericSensorInfo=sensors)), temperatures)
        self.assertEqual(len(temperatures), 4)
        self.assertEqual(temperatures[1], dict(name="inlet", state="yellow", celsius=60.0, reading="140 F"))
        self.assertEqual(temperatures[-1], dict(name="Unknown", state="unknown", celsius=None, reading=""))
        self.assertEqual([s["reading"] for s in faults], ["92 C", "140 F"])
        self.assertEqual((hottest["name"], hottest["reading"]), ("CPU2 Temp", "93.5 C"))

    def test_ntp(self):
        svc = _NS(service=[_NS(key="TSM-SSH", running=True), _NS(key="ntpd", running=False)])
        dti = _NS(ntpConfig=_NS(server=["ntp1.example.mil", " ", "ntp2.example.mil"]), systemClockProtocol="ntp")
        self.assertEqual(hl.ntp_facts(dti, svc), (["ntp1.example.mil", "ntp2.example.mil"], "ntp", False))
        self.assertEqual(hl.ntp_facts(_NS(ntpConfig=_NS(server=None)), None), ([], "", None))     # none set; services not said
        self.assertEqual(hl.ntp_facts(None, _NS(service=[])), (None, "", None))                   # vCenter would not say (vcsim)

    def test_clock_offset(self):
        import datetime as dt
        ticks = iter([1000.0, 1000.4])                  # the call took 0.4 s: the host read at 1000.2
        at = dt.datetime.fromtimestamp(1090.2, tz=dt.timezone.utc)
        self.assertEqual(hl.clock_offset(lambda: at, 0.0, clock=lambda: next(ticks)), 90.0)
        ticks = iter([1000.0, 1000.0])                  # vCenter itself 30 s ahead of this machine: 60 s against vCenter
        self.assertEqual(hl.clock_offset(lambda: at.replace(tzinfo=None) - dt.timedelta(seconds=0.2), 30.0,
                                         clock=lambda: next(ticks)), 60.0)

        def refused():
            raise RuntimeError("managed object not found: HostDateTimeSystem")
        self.assertIsNone(hl.clock_offset(refused))
        self.assertIsNone(hl.clock_offset(lambda: None))

    def test_down_since(self):
        """The newest event of the host losing vCenter; none or an error: no time."""
        import datetime as dt
        saved = getattr(hl, "vim", None)
        spec = lambda **kw: kw                          # noqa: E731
        spec.ByEntity = lambda **kw: kw
        hl.vim = _NS(event=_NS(EventFilterSpec=spec))
        try:
            t = lambda h: dt.datetime(2026, 10, 25, h, 3, 12, tzinfo=dt.timezone.utc)     # noqa: E731
            asked = []
            em = _NS(QueryEvents=lambda s: asked.append(s) or [_NS(createdTime=t(9), fullFormattedMessage="Host esx01 lost  its connection"),
                                                               _NS(createdTime=t(14), fullFormattedMessage="Host esx01 is not responding")])
            self.assertEqual(hl.down_since(_NS(eventManager=em), "HOST"), ("2026-10-25T14:03:12Z", "Host esx01 is not responding"))
            self.assertEqual((asked[0]["entity"], asked[0]["eventTypeId"]), ({"entity": "HOST", "recursion": "self"}, hl.DOWN_EVENTS))
            self.assertEqual(hl.down_since(_NS(eventManager=_NS(QueryEvents=lambda s: [])), "HOST"), ("", ""))

            def boom(s):
                raise RuntimeError("no permission")
            self.assertEqual(hl.down_since(_NS(eventManager=_NS(QueryEvents=boom)), "HOST"), ("", ""))
        finally:
            if saved is None:
                del hl.vim
            else:
                hl.vim = saved


class HealthReadSpeed(unittest.TestCase):
    """1.33.0: the hosts' clocks and events asked a few at a time, each waited for at most host_timeout; the event of a
    host losing vCenter read within a window and capped; how long each stage took."""

    def test_in_parallel_with_a_limit(self):
        import time as t
        slow = lambda s, v: (lambda: (t.sleep(s), v)[1])                       # noqa: E731
        t0 = t.monotonic()
        got = hl.each_host([("h%d" % i, slow(0.3, i)) for i in range(8)], 8, 5)
        self.assertLess(t.monotonic() - t0, 1.5)                                 # 8 x 0.3 s at once, not 2.4 s
        self.assertEqual(got, dict(("h%d" % i, ("ok", i)) for i in range(8)))
        t0 = t.monotonic()
        got = hl.each_host([("stuck", slow(30, 0))] + [("h%d" % i, slow(0.2, i)) for i in range(6)], 2, 1.0)
        took = t.monotonic() - t0
        self.assertEqual(got["stuck"], ("late", None))                          # given up on after 1 s, not 30
        self.assertEqual([got["h%d" % i] for i in range(6)], [("ok", i) for i in range(6)])   # the others still read
        self.assertLess(took, 3.0)

        def boom():
            raise RuntimeError("no permission")
        self.assertEqual(hl.each_host([("x", boom)], 4, 5), {"x": ("error", "no permission")})
        self.assertEqual(hl.each_host([], 4, 5), {})

    def test_down_events_window_and_cap(self):
        import datetime as dt
        saved = getattr(hl, "vim", None)
        spec = lambda **kw: kw                          # noqa: E731
        spec.ByEntity = lambda **kw: kw
        spec.ByTime = lambda **kw: kw
        hl.vim = _NS(event=_NS(EventFilterSpec=spec))
        try:
            made, sized, destroyed = [], [], []
            ev = _NS(createdTime=dt.datetime(2026, 10, 25, 14, 3, 12, tzinfo=dt.timezone.utc), fullFormattedMessage="Host esx01 is not responding")
            col = _NS(SetCollectorPageSize=sized.append, latestPage=[ev], DestroyCollector=lambda: destroyed.append(1))
            em = _NS(CreateCollectorForEvents=lambda filter: made.append(filter) or col)
            since = dt.datetime(2026, 10, 1, tzinfo=dt.timezone.utc)
            self.assertEqual(hl.down_since(_NS(eventManager=em), "HOST", since, 50), ("2026-10-25T14:03:12Z", "Host esx01 is not responding"))
            self.assertEqual((made[0]["time"], made[0]["eventTypeId"], sized, destroyed), ({"beginTime": since}, hl.DOWN_EVENTS, [50], [1]))
            hl.down_since(_NS(eventManager=em), "HOST")                          # no window: no time in the filter
            self.assertNotIn("time", made[1])
        finally:
            if saved is None:
                del hl.vim
            else:
                hl.vim = saved

    def test_timing_line(self):
        t = {"vcenter": "vc01", "total_s": 41.0, "hosts_s": 3.2, "clocks_s": 22.0, "events_s": 15.0, "alarms_s": 0.8}
        self.assertEqual(hl.timing_line([t]), "read in 41 s: hosts 3.2 s, clocks 22 s, events 15 s, alarms 0.8 s")
        self.assertEqual(hl.timing_line([t, dict(t, vcenter="vc02")]).count("read in 41 s"), 2)

    def test_temperature_groups(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "plugins", "filter"))
        import vmware_health_filters as hf
        def section(hosts):
            report = hf.vm_health_report({"hosts": hosts})
            return next(s for s in report["sections"] if s["title"] == "Temperature")
        self.assertEqual(section([])["text"], "No temperature sensors read")
        host = dict(name="esx01.corp.example.mil", cluster="cluster1", connection="connected",
                    temp_sensors=[dict(name="CPU", celsius=88, state="green")])
        bad = dict(host, name="esx02.corp.example.mil", temp_sensors=host["temp_sensors"] + [
            dict(name="Air", celsius=33, state="yellow")])
        table = section([host, bad, dict(host, name="esx03.corp.example.mil", cluster="")])
        self.assertEqual(table["rows"][0][3:], ["Air", "33"])
        self.assertEqual(len(table["details"][0]["rows"]), 2)
        first, second, last = table["row_tags"]
        self.assertEqual(first["head"]["counts"], {"warning": 1, "ok": 1})
        self.assertEqual(second["fold"], "1 more host all OK, hottest 88 C")
        self.assertEqual(last["head"]["name"], "No cluster")
        self.assertFalse(last["head"]["open"])

    def test_the_report_says_what_was_not_read(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "plugins", "filter"))
        import vmware_health_filters as hf
        host = {"vcenter": "vc01.example.mil", "datacenter": "DC1", "cluster": "", "standalone": True, "name": "esx07.example.mil",
                "connection": "connected", "power": "poweredOn", "status": "green", "clock_offset_s": None,
                "clock_note": "clock not read (no answer in 20 s)", "ntp_servers": None}
        down = dict(host, name="esx09.example.mil", connection="notResponding", clock_note="", down_since="",
                    down_note="down time not read (no answer in 20 s)")
        data = {"vcenter": "vc01.example.mil", "read_at": "2026-11-12T06:00:00Z", "datacenters": [{"vcenter": "vc01.example.mil", "name": "DC1"}],
                "clusters": [], "hosts": [host, down], "vcenter_info": [],
                "timing_line": "read in 41 s: hosts 3 s, clocks 22 s, events 15 s, alarms 1 s",
                "notes": ["clocks: 1 host(s) gave no answer in 20 s, not read: esx07.example.mil"]}
        d = hf.vm_health_report(data)
        last = d["sections"][-1]
        self.assertEqual((last["title"], last["status"]), ("How it was read", "warning"))
        self.assertEqual(last["lines"], [data["timing_line"]] + data["notes"])
        self.assertIn("not everything was read in time", d["subtitle"])
        hosts = [x for x in d["sections"] if x["title"] == "Hosts"][0]
        row = [r for r in hosts["rows"] if r[1] == "esx07.example.mil"][0]
        self.assertEqual(row[hosts["columns"].index("Clock")], "not read")
        self.assertFalse([p for p in hf.vm_health_problems(data) if "lock" in p["problem"] and p["object"] == "esx07.example.mil"])
        self.assertIn("Not responding to vCenter (down time not read (no answer in 20 s))",
                      [p["problem"] for p in hf.vm_health_problems(data)])
        ok = hf.vm_health_report(dict(data, notes=[]))
        self.assertNotIn("status", ok["sections"][-1])                           # only the times: no warning


def _self_signed(cn, days=30, sans=(), extra=()):
    """A key and a self-signed certificate (PEM) for the tests."""
    import datetime as dt
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)] + [x509.NameAttribute(o, v) for o, v in extra])
    now = dt.datetime.now(dt.timezone.utc)
    b = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1)
         .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=days, hours=1)))
    if sans:
        b = b.add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in sans]), critical=False)
    cert = b.sign(key, hashes.SHA256())
    return (key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()),
            cert.public_bytes(serialization.Encoding.PEM), cert.public_bytes(serialization.Encoding.DER))


class _FakeVcenterApi(object):
    """vCenter's REST API, just the session and tls-csr, over HTTPS in this process. mode: api (vCenter 7+),
    rest (6.7: /api is 404), forbidden (tls-csr 403), none (no certificate API: 404)."""

    def __init__(self, mode="api"):
        import http.server
        import ssl
        import tempfile
        import threading
        self.mode, self.calls = mode, []
        key, pem, _ = _self_signed("localhost", 5, ["localhost"])
        d = tempfile.mkdtemp()
        for f, data in (("k.pem", key), ("c.pem", pem)):
            with open(os.path.join(d, f), "wb") as fh:
                fh.write(data)
        api = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body):
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n)) if n else None
                api.calls.append(("POST", self.path, body, self.headers.get("vmware-api-session-id")))
                old = api.mode == "rest"
                if self.path == ("/rest/com/vmware/cis/session" if old else "/api/session"):
                    ok = self.headers.get("Authorization") == "Basic " + __import__("base64").b64encode(b"user:pass").decode()
                    return self._send(200, {"value": "tok1"} if old else "tok1") if ok else self._send(401, {})
                if self.path == ("/rest" if old else "/api") + vcert.CSR_PATH and api.mode != "none":
                    if self.headers.get("vmware-api-session-id") != "tok1":
                        return self._send(401, {})
                    if api.mode == "forbidden":
                        return self._send(403, {"error_type": "UNAUTHORIZED", "messages": [{"default_message": "Permission denied."}]})
                    spec = body["spec"] if old else body
                    _, _, _ = spec["common_name"], spec["organization"], spec["subject_alt_name"]
                    csr = "-----BEGIN CERTIFICATE REQUEST-----\nfor %s\n-----END CERTIFICATE REQUEST-----\n" % spec["common_name"]
                    return self._send(200, {"value": {"csr": csr}} if old else {"csr": csr})
                self._send(404, {})

            def do_DELETE(self):
                api.calls.append(("DELETE", self.path, None, self.headers.get("vmware-api-session-id")))
                self._send(200, {})

        self.httpd = http.server.HTTPServer(("127.0.0.1", 0), H)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(os.path.join(d, "c.pem"), os.path.join(d, "k.pem"))
        self.httpd.socket = ctx.wrap_socket(self.httpd.socket, server_side=True)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class VmwareCerts(unittest.TestCase):
    """site_vmware_certs: the certificate read from the TLS handshake, vCenter's CSR call."""

    def setUp(self):
        os.environ.update(VMWARE_USER="user", VMWARE_PASSWORD="pass")

    def test_esxcli_session_refuses_redirect(self):
        from io import BytesIO
        from urllib.error import HTTPError
        from urllib.request import Request

        cli = vcert.Esxcli(NS(_stub=NS(cookie="session=test")), "vc.example.mil", 443, True, 10)
        req = Request(cli.url, data=b"request", headers={"Cookie": cli.cookie})
        with patch.object(cli.opener, "open") as follow, self.assertRaises(HTTPError) as refused:
            cli.opener.error("http", req, BytesIO(), 302, "Found", {"location": "https://other.example.mil/sdk"})
        refused.exception.close()
        follow.assert_not_called()

    def test_cert_record(self):
        from cryptography.x509.oid import NameOID
        _, _, der = _self_signed("vc01.example.mil", 12, ["vc01.example.mil", "vc01"],
                                 [(NameOID.ORGANIZATIONAL_UNIT_NAME, "PKI"), (NameOID.ORGANIZATION_NAME, "Example"), (NameOID.COUNTRY_NAME, "US")])
        r = vcert.cert_record(der)
        self.assertEqual(r["days"], 12)
        self.assertEqual(r["sans"], ["vc01.example.mil", "vc01"])
        self.assertTrue(r["self_signed"])
        self.assertTrue(r["subject"].startswith("C=US,O=Example,OU=PKI,CN=vc01.example.mil") or "CN=vc01.example.mil" in r["subject"])
        spec = vcert.csr_spec(r, "vc01.example.mil", {"locality": "Norfolk", "key_size": "3072", "country": ""})
        self.assertEqual((spec["common_name"], spec["organization"], spec["organization_unit"], spec["country"], spec["locality"],
                          spec["state_or_province"], spec["key_size"]), ("vc01.example.mil", "Example", "PKI", "US", "Norfolk", "", 3072))
        self.assertEqual(spec["subject_alt_name"], ["vc01.example.mil", "vc01"])
        self.assertEqual(vcert.csr_spec({"parts": [], "sans": []}, "vc02")["subject_alt_name"], ["vc02"])


    def test_cert_record_inventory_fields(self):
        """The same fields as the Linux and Windows reports (tests/fixtures/pki): fingerprints, serial, key, tier."""
        import base64 as b64
        pki = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "pki")
        want = {"root": ("root", "RSA 3072", "07D72068104FB45E5366A7556CDE5CF5F171342F", "0F965ECAB20EF6EA9F895AA1C292DCD86E14B1D3"),
                "int": ("intermediate", "EC P-256", "176D43333E4A3290F6E056CBD9DD0C96FB182F6F", "1001"),
                "web": ("ca-signed", "RSA 2048", "487B8E272CBC7625EE18207F58559BD961FD0561", "2002"),
                "self": ("self-signed", "EC P-384", "938C3203826F24460951E54C049918E8A6CF5FAF", "293F2F1A9421CDD6DDD13E31C835E8A6D3371238")}
        for name, (tier, key, sha1, serial) in want.items():
            with open(os.path.join(pki, name + ".pem")) as f:
                der = b64.b64decode("".join(x for x in f.read().splitlines() if not x.startswith("-----")))
            r = vcert.cert_record(der)
            self.assertEqual((r["tier"], r["key"], r["sha1"], r["serial"]), (tier, key, sha1, serial), name)
            self.assertEqual(len(r["sha256"]), 64)
            self.assertTrue(r["sig_alg"], name)
        r = vcert.cert_record(der)
        self.assertEqual(r["sha256"], "EEA658E2F979C700DA680A77500100D5CDAF0184EB1CCE7416A3E45645D08833")
    def test_dn(self):
        self.assertEqual(vcert.dn_pairs("CN=a, OU=b\\, c, O=d"), [("CN", "a"), ("OU", "b, c"), ("O", "d")])
        self.assertTrue(vcert.same_dn("CN=esx01, O=Example", "o=Example,CN=ESX01"))
        self.assertFalse(vcert.same_dn("CN=esx01", "CN=CA, DC=vsphere"))
        self.assertFalse(vcert.same_dn("", ""))

    def test_tls_der_reads_any_certificate(self):
        api = _FakeVcenterApi()
        try:
            r = vcert.cert_record(vcert.tls_der("127.0.0.1", api.port, 5))
            self.assertEqual((r["subject"], r["days"]), ("CN=localhost", 5))
        finally:
            api.close()

    def _csr(self, mode):
        api = _FakeVcenterApi(mode)
        try:
            a = vcert.Api("127.0.0.1", api.port, False, 5)
            a.login("vc01")
            try:
                return a.tls_csr("vc01", {"common_name": "vc01.example.mil", "organization": "", "subject_alt_name": ["vc01.example.mil"]}), api.calls
            finally:
                a.logout()
        finally:
            api.close()

    def test_vcenter_csr_api(self):
        csr, calls = self._csr("api")
        self.assertIn("for vc01.example.mil", csr)
        self.assertEqual([c[:2] for c in calls], [("POST", "/api/session"), ("POST", "/api" + vcert.CSR_PATH), ("DELETE", "/api/session")])
        self.assertEqual(calls[1][2]["common_name"], "vc01.example.mil")      # /api: the body is the spec itself

    def test_vcenter_csr_rest_67(self):
        csr, calls = self._csr("rest")
        self.assertIn("for vc01.example.mil", csr)
        self.assertEqual(calls[-2][1], "/rest" + vcert.CSR_PATH)
        self.assertEqual(calls[-2][2]["spec"]["common_name"], "vc01.example.mil")   # /rest: {"spec": ...}
        self.assertEqual(calls[-1][:2], ("DELETE", "/rest/com/vmware/cis/session"))

    def test_vcenter_csr_refused_and_missing(self):
        with self.assertRaisesRegex(RuntimeError, r"refused to make the CSR \(HTTP 403: Permission denied\.\).*CAAdmins"):
            self._csr("forbidden")
        with self.assertRaisesRegex(RuntimeError, r"has no certificate API .*HTTP 404.*6\.7 Update 2"):
            self._csr("none")
        os.environ["VMWARE_PASSWORD"] = "wrong"
        with self.assertRaisesRegex(RuntimeError, r"refused the login to its API \(HTTP 401\)"):
            self._csr("api")


class EsxiFixHostDomain(unittest.TestCase):
    """1.153.0: vmware_cert_fix_host_domain sets a missing ESXi DNS domain (or lower-case hostName) via
    HostNetworkSystem.UpdateDnsConfig before the CSR, re-reads, and logs INFO SA-VMCERT-24 on DHCP or mismatch."""

    def setUp(self):
        from cryptography.hazmat.primitives.asymmetric import rsa
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def _csr_pem(self, cn, dns_names, ips=()):
        import ipaddress
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.x509.oid import NameOID
        sans = [x509.DNSName(n) for n in dns_names] + [x509.IPAddress(ipaddress.ip_address(a)) for a in ips]
        return (x509.CertificateSigningRequestBuilder()
                .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)]))
                .add_extension(x509.SubjectAlternativeName(sans), critical=False)
                .sign(self.key, hashes.SHA256())
                .public_bytes(serialization.Encoding.PEM).decode("ascii"))

    def _fake_esxi(self, vc_name, host_name, domain_name, dhcp=False, ip="192.0.2.10",
                   dns_servers=("192.0.2.53",), search=("example.mil",)):
        from types import SimpleNamespace as NS
        state = {"dns": NS(dhcp=dhcp, hostName=host_name, domainName=domain_name,
                           address=list(dns_servers), searchDomain=list(search)),
                 "updates": [], "reads": 0}
        nic = NS(device="vmk0", key="key-vmk0",
                 spec=NS(ip=NS(ipAddress=ip, ipV6Config=NS(ipV6Address=[]))))
        svc = NS(selectedVnic=["key-vmk0"], candidateVnic=[nic])

        def update_dns(config):
            state["updates"].append(config)
            state["dns"] = NS(dhcp=config.dhcp, hostName=config.hostName, domainName=config.domainName,
                              address=list(config.address), searchDomain=list(config.searchDomain))

        def generate(useIpAddressAsCommonName, **kwargs):
            d = state["dns"]
            fqdn = "%s.%s" % (d.hostName, d.domainName) if d.domainName else d.hostName
            names = [fqdn, d.hostName] if d.domainName else [d.hostName]
            return self._csr_pem(fqdn, names, [ip])

        def build():
            state["reads"] += 1
            return NS(
                name=vc_name, _moId="host-7",
                config=NS(network=NS(dnsConfig=state["dns"], vnic=[nic]), product=NS(version="8.0.3")),
                configManager=NS(
                    networkSystem=NS(UpdateDnsConfig=update_dns),
                    certificateManager=NS(GenerateCertificateSigningRequest=generate, _stub=NS(version="vim.version.v8_0_3_0")),
                    virtualNicManager=NS(QueryNetConfig=lambda nicType: svc),
                ),
            )

        return build, state

    def _run(self, build, check_mode=False, fix_host_domain=True, request_san=("fqdn", "short", "ip"), saved_csr=""):
        from types import SimpleNamespace as NS
        from unittest.mock import patch
        first = build()
        items = [{"vcenter": "vc01.example.mil", "kind": "esxi", "name": first.name, "id": first.name, "saved_csr": saved_csr}]
        mod = NS(check_mode=check_mode)
        with patch.object(vcert, "connect", return_value=NS(RetrieveContent=lambda: NS())), \
                patch.object(vcert, "disconnect"), \
                patch.object(vcert, "_host", side_effect=lambda content, name: build()):
            return vcert.make_csrs(mod, items, {}, True, 30, request_san=list(request_san),
                                   fix_host_domain=fix_host_domain)[0]

    def test_empty_domain_sets_re_reads_and_check_mode(self):
        build, state = self._fake_esxi("esx01.example.mil", "esx01", "")
        plan = self._run(build, check_mode=True)
        self.assertEqual(state["updates"], [])
        self.assertFalse(plan["domain_changed"])
        self.assertEqual(plan["domain_note"], "would set DNS domain on esx01.example.mil: example.mil")
        self.assertEqual(plan["error"], "")

        build, state = self._fake_esxi("esx01.example.mil", "esx01", "")
        res = self._run(build, check_mode=False)
        self.assertEqual(res["error"], "")
        self.assertTrue(res["domain_changed"])
        self.assertEqual(res["domain_note"], "set DNS domain on esx01.example.mil: example.mil")
        self.assertEqual(len(state["updates"]), 1)
        spec = state["updates"][0]
        self.assertEqual((spec.dhcp, spec.hostName, spec.domainName), (False, "esx01", "example.mil"))
        self.assertEqual(list(spec.address), ["192.0.2.53"])
        self.assertEqual(list(spec.searchDomain), ["example.mil"])
        self.assertEqual(state["reads"], 3)                                     # initial build + _host + re-read _host
        self.assertIn("esx01.example.mil", res["csr_names"])

        build, state = self._fake_esxi("esx01.example.mil", "esx01", "")
        off = self._run(build, fix_host_domain=False)
        self.assertEqual(state["updates"], [])
        self.assertFalse(off["domain_changed"])
        self.assertEqual(off["domain_note"], "")
        self.assertEqual(off["code"], "SA-VMCERT-23")

    def test_domain_joined_host_uses_esxcli_then_reads_dns_for_csr(self):
        build, state = self._fake_esxi("ESX01.example.mil", "ESX01", "")

        def joined():
            host = build()
            host.configManager.networkSystem.UpdateDnsConfig = Mock(side_effect=vcert.vim.fault.HostInDomain())
            return host

        def hostname_set(moid, method, args):
            self.assertEqual((moid, method, args), ("host-7", "system.hostname.set", [("fqdn", "esx01.example.mil")]))
            state["dns"].hostName, state["dns"].domainName = "esx01", "example.mil"

        with patch.object(vcert.Esxcli, "__init__", return_value=None), patch.object(vcert.Esxcli, "run", side_effect=hostname_set):
            result = self._run(joined)
        self.assertTrue(result["domain_changed"])
        self.assertEqual(result["error"], "")
        self.assertIn("esx01.example.mil", result["csr_names"])

        state["dns"].domainName = ""
        with patch.object(vcert, "Esxcli", side_effect=RuntimeError("unavailable")):
            result = self._run(joined)
        self.assertIn("INFO SA-VMCERT-24", result["domain_note"])
        self.assertIn("--fqdn=esx01.example.mil", result["domain_note"])

    def test_upper_case_host_sets_lowercase_label_and_domain(self):
        for cur_domain in ("example.mil", ""):
            with self.subTest(cur_domain=cur_domain):
                build, state = self._fake_esxi("esx01.example.mil", "ESX01", cur_domain)
                res = self._run(build)
                self.assertEqual(res["error"], "")
                self.assertTrue(res["domain_changed"])
                self.assertEqual(res["domain_note"], "set DNS domain on esx01.example.mil: example.mil")
                self.assertEqual(len(state["updates"]), 1)
                self.assertEqual((state["updates"][0].hostName, state["updates"][0].domainName), ("esx01", "example.mil"))

    def test_dhcp_dns_no_change_coded_info_with_esxcli(self):
        build, state = self._fake_esxi("esx01.example.mil", "esx01", "", dhcp=True)
        res = self._run(build)
        self.assertEqual(state["updates"], [])
        self.assertFalse(res["domain_changed"])
        self.assertIn("INFO SA-VMCERT-24:", res["domain_note"])
        self.assertIn("DHCP", res["domain_note"])
        self.assertIn("esxcli system hostname set --fqdn=esx01.example.mil", res["domain_note"])
        self.assertEqual(res["code"], "SA-VMCERT-23")

    def test_mismatch_no_change_coded_info_with_esxcli(self):
        cases = [
            ("esx01.example.mil", "esx99", "", "esxcli system hostname set --fqdn=esx01.example.mil"),
            ("esx01", "esx01", "", "esxcli system hostname set --host=esx01 --domain=<domain>"),
            ("esx01.example.mil", "ESX01", "other.example.mil", "esxcli system hostname set --fqdn=esx01.example.mil"),
        ]
        for vc_name, host_name, domain_name, want_cmd in cases:
            with self.subTest(vc_name=vc_name, host_name=host_name, domain_name=domain_name):
                build, state = self._fake_esxi(vc_name, host_name, domain_name)
                res = self._run(build)
                self.assertEqual(state["updates"], [])
                self.assertFalse(res["domain_changed"])
                self.assertIn("INFO SA-VMCERT-24:", res["domain_note"])
                self.assertIn(want_cmd, res["domain_note"])

    def test_empty_dns_label_is_not_an_fqdn(self):
        for vc_name in ("esx01..example.mil", "esx01.example..mil", "esx01.example.mil.", "esx01. example.mil"):
            with self.subTest(vc_name=vc_name):
                build, state = self._fake_esxi(vc_name, "esx01", "")
                res = self._run(build)
                if vc_name.endswith(".") and ".." not in vc_name:
                    self.assertEqual(len(state["updates"]), 1)     # a trailing root dot is still a valid FQDN
                    continue
                self.assertEqual(state["updates"], [])
                self.assertFalse(res["domain_changed"])
                self.assertIn("INFO SA-VMCERT-24:", res["domain_note"])
                self.assertIn("not an FQDN", res["domain_note"])

    def test_already_set_and_saved_csr_make_no_change(self):
        build, state = self._fake_esxi("esx01.example.mil", "esx01", "example.mil")
        res = self._run(build)
        self.assertEqual(res["error"], "")
        self.assertEqual(state["updates"], [])
        self.assertFalse(res["domain_changed"])
        self.assertEqual(res["domain_note"], "")

        saved = self._csr_pem("esx01.example.mil", ["esx01.example.mil", "esx01"], ["192.0.2.10"])
        build, state = self._fake_esxi("esx01.example.mil", "esx01", "")
        res = self._run(build, saved_csr=saved)
        self.assertEqual(res["error"], "")
        self.assertEqual(state["updates"], [])
        self.assertFalse(res["domain_changed"])
        self.assertEqual(res["domain_note"], "")

    def test_surveys_and_tasks_wire_fix_host_domain(self):
        import yaml
        repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(repo, "aap", "job_templates.yml"), encoding="utf-8") as fh:
            templates = {t["name"]: t for t in yaml.safe_load(fh)["job_templates"]}
        for name in ("VMware - certificate request", "VMware - certificate renewal"):
            q = next(q for q in templates[name]["survey"] if q["variable"] == "vmware_cert_fix_host_domain")
            self.assertEqual(q["question_name"], "Fix a missing ESXi DNS domain before the CSR?")
            self.assertEqual((q["default"], q["choices"]), ("yes", ["yes", "no"]))
        for rel in ("cert_pending_csr.yml", "cert_renew.yml"):
            with open(os.path.join(repo, "roles", "vmware_vm", "tasks", rel), encoding="utf-8") as fh:
                self.assertIn("fix_host_domain:", fh.read(), rel)
        for rel in ("cert_request.yml", "cert_renew.yml"):
            with open(os.path.join(repo, "roles", "vmware_vm", "tasks", rel), encoding="utf-8") as fh:
                self.assertIn("domain_note", fh.read(), rel)


class _FakeAppliance(object):
    """vCenter's appliance access API over HTTPS in this process: /api (mode api) or /rest (6.7: /api 404), forbidden
    (the account logs in, every access call is 403), stuck (a PUT is taken, nothing changes)."""

    def __init__(self, mode="api", state=None):
        import http.server
        import ssl
        import tempfile
        import threading
        self.mode, self.calls = mode, []
        self.state = state or {"ssh": True, "dcui": False, "consolecli": True, "shell": {"enabled": False, "timeout": 0}}
        key, pem, _ = _self_signed("localhost", 5, ["localhost"])
        d = tempfile.mkdtemp()
        for f, data in (("k.pem", key), ("c.pem", pem)):
            with open(os.path.join(d, f), "wb") as fh:
                fh.write(data)
        app = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body=None):
                raw = json.dumps(body).encode() if body is not None else b""
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _what(self):
                base = "/rest/appliance/access/" if app.mode == "rest" else "/api/appliance/access/"
                return self.path[len(base):] if self.path.startswith(base) and self.path[len(base):] in app.state else None

            def _ok(self):
                return self.headers.get("vmware-api-session-id") == "tok1"

            def do_POST(self):
                app.calls.append(("POST", self.path, None))
                old = app.mode == "rest"
                if self.path == ("/rest/com/vmware/cis/session" if old else "/api/session"):
                    ok = self.headers.get("Authorization") == "Basic " + __import__("base64").b64encode(b"user:pass").decode()
                    return self._send(200, {"value": "tok1"} if old else "tok1") if ok else self._send(401, {})
                self._send(404, {})

            def do_GET(self):
                app.calls.append(("GET", self.path, None))
                w = self._what()
                if not w or not self._ok():
                    return self._send(404 if not w else 401, {})
                if app.mode == "forbidden":
                    return self._send(403, {"error_type": "UNAUTHORIZED", "messages": [{"default_message": "Permission denied."}]})
                return self._send(200, {"value": app.state[w]} if app.mode == "rest" else app.state[w])

            def do_PUT(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n)) if n else None
                app.calls.append(("PUT", self.path, body))
                w = self._what()
                if not w or not self._ok():
                    return self._send(404 if not w else 401, {})
                if app.mode == "forbidden":
                    return self._send(403, {"error_type": "UNAUTHORIZED", "messages": [{"default_message": "Permission denied."}]})
                spec = body["config"] if app.mode == "rest" and w == "shell" else body
                if app.mode != "stuck":
                    app.state[w] = {"enabled": spec["enabled"], "timeout": spec["timeout"]} if w == "shell" else spec["enabled"]
                self._send(204 if app.mode != "rest" else 200)

            def do_DELETE(self):
                app.calls.append(("DELETE", self.path, None))
                self._send(200, {})

        self.httpd = http.server.HTTPServer(("127.0.0.1", 0), H)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(os.path.join(d, "c.pem"), os.path.join(d, "k.pem"))
        self.httpd.socket = ctx.wrap_socket(self.httpd.socket, server_side=True)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class VcsaAccess(unittest.TestCase):
    """0.68.0 site_vcsa_access: the vCenter appliance's SSH Login, DCUI, Console CLI and Bash Shell (its VAMI's Access page)."""
    WANT = {"ssh": "disabled", "dcui": "", "consolecli": "", "shell": "enabled"}

    def setUp(self):
        os.environ.update(VMWARE_USER="user", VMWARE_PASSWORD="pass")

    def run_one(self, mode="api", want=None, check=False, state=None):
        app = _FakeAppliance(mode, state)
        try:
            rec = va.appliance(va.Api("127.0.0.1", app.port, False, 5), "vc01", want or self.WANT, 900, check)
            return rec, app
        finally:
            app.close()

    def test_sets_what_differs_and_reads_back(self):
        rec, app = self.run_one()
        self.assertEqual(rec["status"], "changed")
        self.assertEqual(rec["before"], {"SSH Login": "Activated", "DCUI": "Deactivated", "Console CLI": "Activated", "Bash Shell": "Deactivated"})
        self.assertEqual(rec["changes"], ["SSH Login: Activated -> Deactivated", "Bash Shell: Deactivated -> Activated (turns off in 900 s)"])
        self.assertEqual([c for c in app.calls if c[0] == "PUT"], [("PUT", "/api/appliance/access/ssh", {"enabled": False}),
                                                                   ("PUT", "/api/appliance/access/shell", {"enabled": True, "timeout": 900})])
        self.assertEqual((app.state["ssh"], app.state["dcui"], app.state["consolecli"]), (False, False, True), "DCUI and Console CLI left")
        self.assertEqual(app.calls[-1][:2], ("DELETE", "/api/session"))
        again, app = self.run_one(state={"ssh": False, "dcui": False, "consolecli": True, "shell": {"enabled": True, "timeout": 120}})
        self.assertEqual((again["status"], again["changes"]), ("ok", []), "already so; a shell already on keeps its own countdown")
        self.assertEqual(again["before"]["Bash Shell"], "Activated (turns off in 120 s)")
        self.assertFalse([c for c in app.calls if c[0] == "PUT"])

    def test_check_mode_changes_nothing(self):
        rec, app = self.run_one(check=True)
        self.assertEqual((rec["status"], len(rec["changes"])), ("changed", 2))
        self.assertFalse([c for c in app.calls if c[0] == "PUT"])
        self.assertTrue(app.state["ssh"])

    def test_rest_67(self):
        rec, app = self.run_one("rest")
        self.assertEqual(rec["status"], "changed")
        self.assertIn(("PUT", "/rest/appliance/access/shell", {"config": {"enabled": True, "timeout": 900}}), app.calls)
        self.assertEqual(app.calls[-1][:2], ("DELETE", "/rest/com/vmware/cis/session"))

    def test_refused_and_stuck(self):
        rec, _ = self.run_one("forbidden")
        self.assertEqual(rec["status"], "failed")
        self.assertEqual(len(rec["errors"]), 4)
        self.assertIn("SystemConfiguration.Administrators", rec["errors"][0])
        rec, _ = self.run_one("stuck")
        self.assertEqual(rec["errors"], ["SSH Login: set, but it reads Activated after", "Bash Shell: set, but it reads Deactivated after"])
        os.environ["VMWARE_PASSWORD"] = "wrong"
        with self.assertRaisesRegex(RuntimeError, r"refused the login to its API \(HTTP 401\)"):
            self.run_one()


class Unread1184(unittest.TestCase):
    """1.118.4: a VM whose power / connection (first read) or power / heartbeat (the confirmation read) vCenter does not give
    (a property fault: left out of the answer) is never taken as powered off, dropped or "recovered": it is listed as not read,
    its vCenter is incomplete, and no open ticket of that vCenter is cleared. Before: a hung VM whose power was not given on
    the second read was judged recovered, its ticket cleared and a recovered email sent."""

    def fake(self):
        import types
        T = lambda n: type(n, (), {"__init__": lambda self, moid=None, stub=None: setattr(self, "_moId", moid)})   # noqa: E731
        return types.SimpleNamespace(Datacenter=T("Datacenter"), ClusterComputeResource=T("Cluster"), HostSystem=T("Host"),
                                     Datastore=T("Datastore"), VirtualMachine=T("VM"), Task=T("Task"))

    def test_1_first_read_without_power_is_not_read(self):
        import types
        fake = self.fake()
        h1 = fake.HostSystem("host-1")
        hung = {"guestHeartbeatStatus": "red", "guest.toolsStatus": "toolsOk", "guest.toolsRunningStatus": "guestToolsRunning"}
        table = {fake.Datacenter: {"dc-1": (fake.Datacenter("dc-1"), {"name": "DC1"})},
                 fake.ClusterComputeResource: {},
                 fake.HostSystem: {"host-1": (h1, {"name": "esx01.example.mil", "runtime.connectionState": "connected"})},
                 fake.Datastore: {},
                 fake.VirtualMachine: {
                     "vm-1": (fake.VirtualMachine("vm-1"), dict({"name": "app01", "runtime.host": h1, "runtime.connectionState": "connected"}, **hung)),
                     "vm-2": (fake.VirtualMachine("vm-2"), dict({"name": "app02", "runtime.host": h1, "runtime.powerState": "poweredOn"}, **hung))}}
        saved = (getattr(wt, "vim", None), wt._props, wt._folder, wt._datacenter_of, wt._objs_props)
        try:
            wt.vim, wt._props = fake, (lambda content, root, objtype, paths: table[objtype])
            wt._folder, wt._datacenter_of = (lambda o, cache: "/DC1/vm"), (lambda o, cache: "DC1")
            wt._objs_props = lambda content, objs, objtype, paths: {}
            p = {"datacenter": "", "skip_vms": [], "skip_folders": [], "min_up_minutes": 15, "window_minutes": 0, "event_types": []}
            r = wt._read(types.SimpleNamespace(rootFolder=None), p, 1763900000.0, "vc01.example.mil")
        finally:
            wt.vim, wt._props, wt._folder, wt._datacenter_of, wt._objs_props = saved
        self.assertEqual(sorted((v["name"], v["why"]) for v in r["vms_unread"]),
                         [("app01", "runtime.powerState not read"), ("app02", "runtime.connectionState not read")])
        self.assertEqual(r["suspects"], [])
        res = wt.mark_incomplete(dict(r, vcenters=[{"name": "vc01.example.mil", "ok": True, "error": "", "note": ""}]))
        self.assertIn("app01 (runtime.powerState not read)", res["vcenters"][0]["incomplete"])

    def test_2_second_read_without_power_is_not_recovered(self):
        import types
        fake = self.fake()
        v = {"name": "db01", "moid": "vm-5", "vcenter": "vc01.example.mil",
             "checks": [{"reason": "no guest heartbeat (red)", "busy": "", "probe": "no answer"}]}
        saved = (getattr(wt, "vim", None), wt._objs_props)
        try:
            wt.vim = fake
            wt._objs_props = lambda content, objs, objtype, paths: {"vm-5": {"guest.toolsStatus": "toolsOk"}}   # no power, no heartbeat
            got = wt._recheck(types.SimpleNamespace(rootFolder=types.SimpleNamespace(_stub=None)), "vc01.example.mil", [v],
                              {"min_up_minutes": 15}, 1763900100.0)
        finally:
            wt.vim, wt._objs_props = saved
        c = got["vm-5"]
        self.assertTrue(c["unread"])
        self.assertEqual(c["reason"], "no guest heartbeat (red)")               # never "" (= recovered)
        v["checks"].append(c)
        self.assertNotEqual(wt.verdict(v["checks"]), "recovered")
        res = wt.mark_incomplete({"vcenters": [{"name": "vc01.example.mil", "ok": True}], "suspects": [v], "vms_unread": []})
        self.assertIn("db01", res["vcenters"][0]["incomplete"])

    def test_4_an_optional_property_never_hides_a_hung_vm(self):
        # pinned (1.116.0 must keep it): config.guestFullName / guest.hostName left out still judge the VM by its heartbeat
        import types
        fake = self.fake()
        h1 = fake.HostSystem("host-1")
        pr = {"name": "app07", "runtime.host": h1, "runtime.powerState": "poweredOn", "runtime.connectionState": "connected",
              "guestHeartbeatStatus": "red", "guest.toolsStatus": "toolsOk", "guest.toolsRunningStatus": "guestToolsRunning"}
        table = {fake.Datacenter: {"dc-1": (fake.Datacenter("dc-1"), {"name": "DC1"})}, fake.ClusterComputeResource: {},
                 fake.HostSystem: {"host-1": (h1, {"name": "esx01.example.mil", "runtime.connectionState": "connected"})},
                 fake.Datastore: {}, fake.VirtualMachine: {"vm-7": (fake.VirtualMachine("vm-7"), pr)}}
        saved = (getattr(wt, "vim", None), wt._props, wt._folder, wt._datacenter_of, wt._objs_props)
        try:
            wt.vim, wt._props = fake, (lambda content, root, objtype, paths: table[objtype])
            wt._folder, wt._datacenter_of = (lambda o, cache: "/DC1/vm"), (lambda o, cache: "DC1")
            wt._objs_props = lambda content, objs, objtype, paths: {}
            p = {"datacenter": "", "skip_vms": [], "skip_folders": [], "min_up_minutes": 15, "window_minutes": 0, "event_types": []}
            r = wt._read(types.SimpleNamespace(rootFolder=None), p, 1763900000.0, "vc01.example.mil")
        finally:
            wt.vim, wt._props, wt._folder, wt._datacenter_of, wt._objs_props = saved
        self.assertEqual([v["name"] for v in r["suspects"]], ["app07"])
        self.assertEqual(r["vms_unread"], [])

    def test_5_a_vm_deleted_between_the_reads_is_gone(self):
        # pinned (290e4fa7 and 1.118.4): an object vCenter no longer has is gone (recovered), never "incomplete"
        import types
        v = {"name": "tmp01", "moid": "vm-9", "vcenter": "vc01.example.mil",
             "checks": [{"reason": "no guest heartbeat (red)", "busy": "", "probe": "no answer"}]}
        saved = (getattr(wt, "vim", None), wt._objs_props)
        try:
            wt.vim = self.fake()
            wt._objs_props = lambda content, objs, objtype, paths: {}
            got = wt._recheck(types.SimpleNamespace(rootFolder=types.SimpleNamespace(_stub=None)), "vc01.example.mil", [v],
                              {"min_up_minutes": 15}, 1763900100.0)
        finally:
            wt.vim, wt._objs_props = saved
        self.assertTrue(got["vm-9"]["gone"])
        self.assertFalse(got["vm-9"].get("unread"))
        v["checks"].append(got["vm-9"])
        self.assertEqual(wt.verdict(v["checks"]), "recovered")
        res = wt.mark_incomplete({"vcenters": [{"name": "vc01.example.mil", "ok": True}], "suspects": [v], "vms_unread": []})
        self.assertNotIn("incomplete", res["vcenters"][0])

    def test_3_no_ticket_cleared_and_no_recovered_email(self):
        here = os.path.dirname(os.path.abspath(__file__))
        sys.path.insert(0, os.path.join(here, "..", "plugins", "filter"))
        import vmware_watch_filters as w
        d = {"vcenters": [{"name": "vc01.example.mil", "ok": True, "error": "", "note": "", "incomplete": "db01 (...)"}],
             "read_at": "2026-11-23T10:00:00Z"}
        h = w.vm_watch_health(d, [])["vc01.example.mil"]
        self.assertEqual(h["checks_failed"], ["vm_watch"])                     # tickets.yml clears nothing of a failed check
        rep = w.vm_watch_report(dict(d, hosts=[], datastores=[], vms_checked=0), [], {})
        how = next(s for s in rep["sections"] if s["title"] == "How it judged")
        self.assertTrue(any(l.startswith("Not read completely on vc01.example.mil this run") for l in how["lines"]))
        with open(os.path.join(here, "..", "roles", "vmware_vm", "tasks", "watch_email.yml")) as fh:
            self.assertIn("selectattr('incomplete', 'defined')", fh.read())   # the email: nothing missing counts as cleared


class LostVMs1124(unittest.TestCase):
    """1.112.4: a VM vCenter shows as inaccessible, invalid or orphaned is listed whatever its power state (before, the power
    check skipped it without a word); a VM on a disconnected host is listed under it; a skipped one still listed, "not judged".
    _read on stand-ins for pyVmomi's objects."""

    def read(self):
        import types
        T = lambda n: type(n, (), {})                                        # noqa: E731
        fake = types.SimpleNamespace(Datacenter=T("Datacenter"), ClusterComputeResource=T("Cluster"), HostSystem=T("Host"),
                                     Datastore=T("Datastore"), VirtualMachine=T("VM"))

        def obj(kind, moid):
            o = getattr(fake, kind)()
            o._moId = moid
            return o
        cl, ds7, ds2 = obj("ClusterComputeResource", "domain-c1"), obj("Datastore", "ds-7"), obj("Datastore", "ds-2")
        h1, h2 = obj("HostSystem", "host-1"), obj("HostSystem", "host-2")
        ok = {"guestHeartbeatStatus": "green", "guest.toolsStatus": "toolsOk", "guest.toolsRunningStatus": "guestToolsRunning"}

        def vm(moid, name, power, conn, dss, host=h1, **kw):
            pr = dict({"name": name, "runtime.powerState": power, "runtime.connectionState": conn, "runtime.host": host,
                       "datastore": dss}, **kw)
            return moid, (obj("VirtualMachine", moid), pr)
        table = {
            fake.Datacenter: {"dc-1": (obj("Datacenter", "dc-1"), {"name": "DC1"})},
            fake.ClusterComputeResource: {"domain-c1": (cl, {"name": "CL1"})},
            fake.HostSystem: {"host-1": (h1, {"name": "esx01.example.mil", "parent": cl, "runtime.connectionState": "connected"}),
                              "host-2": (h2, {"name": "esx02.example.mil", "parent": cl, "runtime.connectionState": "disconnected"})},
            fake.Datastore: {"ds-7": (ds7, {"name": "ds-07", "summary.accessible": False}), "ds-2": (ds2, {"name": "ds-02", "summary.accessible": True})},
            fake.VirtualMachine: dict([
                vm("vm-1", "app01", "poweredOff", "inaccessible", [ds7]),
                vm("vm-2", "app02", None, "inaccessible", [ds7]),                   # power unknown once the files are gone
                vm("vm-3", "db01", "poweredOff", "inaccessible", [ds7, ds2]),
                vm("vm-4", "old01", "poweredOff", "orphaned", [ds7]),
                vm("vm-5", "test01", "poweredOff", "inaccessible", [ds7]),          # in vm_watch_skip_vms: still listed
                vm("vm-6", "web01", "poweredOn", "disconnected", [ds2], host=h2),   # its host is disconnected
                vm("vm-7", "web02", "poweredOn", "connected", [ds2], **ok),         # fine
                vm("vm-8", "web03", "poweredOff", "connected", [ds2]),              # off, its files fine: not listed
                vm("vm-10", "app03", "poweredOn", "connected", [ds2], host=h2, **ok),
                vm("vm-11", "quiet01", "poweredOn", "connected", [ds7]),           # 1.112.4c: no Tools, host up: no finding of its own
                vm("vm-9", "tpl01", "poweredOff", "inaccessible", [ds7], **{"config.template": True})])}
        saved = (getattr(wt, "vim", None), wt._props, wt._folder, wt._datacenter_of, wt._objs_props)
        try:
            wt.vim = fake
            wt._props = lambda content, root, objtype, paths: table[objtype]
            wt._folder = lambda o, cache: "/DC1/vm"
            wt._datacenter_of = lambda o, cache: "DC1"
            info = types.SimpleNamespace(vmfs=types.SimpleNamespace(extent=[types.SimpleNamespace(diskName="naa.600a07")]))
            wt._objs_props = lambda content, objs, objtype, paths: {"ds-7": {"info": info}} if paths == ["info"] else {}
            p = {"datacenter": "", "skip_vms": ["test*"], "skip_folders": [], "min_up_minutes": 15, "window_minutes": 0, "event_types": []}
            import types as _t
            return wt._read(_t.SimpleNamespace(rootFolder=None), p, 1763900000.0, "vc01.example.mil")
        finally:
            wt.vim, wt._props, wt._folder, wt._datacenter_of, wt._objs_props = saved

    def test_1_listed_whatever_the_power(self):
        r = self.read()
        lost = dict((v["name"], v) for v in r["vms_lost"])
        self.assertEqual(sorted(lost), ["app01", "app02", "db01", "old01", "test01"])    # not the template, not the fine ones
        self.assertEqual((lost["app01"]["connection"], lost["app01"]["power"]), ("inaccessible", "poweredOff"))
        self.assertEqual(lost["app02"]["power"], "")
        self.assertEqual(lost["old01"]["connection"], "orphaned")
        self.assertEqual(lost["db01"]["datastores"], ["ds-02", "ds-07"])
        self.assertEqual(lost["test01"]["not_judged"], "vm_watch_skip_vms")
        self.assertEqual([v["name"] for v in r["vms_disconnected"]], ["web01"])
        self.assertEqual(r["vms_disconnected"][0]["esxi_host"], "esx02.example.mil")
        self.assertEqual((r["vms_read"], r["vms_checked"], r["vms_skipped"]), (10, 2, 0))
        ds7 = next(x for x in r["datastores"] if x["name"] == "ds-07")              # 1.112.4c: every VM with files on it
        self.assertEqual(sorted(v["name"] for v in ds7["vms"]), ["app01", "app02", "db01", "old01", "quiet01", "test01"])
        self.assertEqual(r["suspects"], [])
        self.assertEqual(dict((x["name"], x["devices"]) for x in r["datastores"]), {"ds-07": ["naa.600a07"], "ds-02": []})   # its devices

    def test_down_host_lists_connected_vm(self):
        r = self.read()
        down = next(h for h in r["hosts"] if h["moid"] == "host-2")
        self.assertEqual(sorted(v["name"] for v in down["vms"]), ["app03", "web01"])
        self.assertFalse(any(v["name"] == "app03" for v in r["suspects"] + r["vms_lost"] + r["vms_disconnected"]))
        vm = next(v for v in r["vms_lost"] if v["moid"] == "vm-3")
        self.assertEqual((vm["host_moid"], vm["datastore_moids"]), ("host-1", ["ds-2", "ds-7"]))


class OutageWatch(unittest.TestCase):
    """site_vmware_watch: who is a suspect, a task that makes it busy, where it is probed, the verdict."""
    VM = {"name": "app01", "power": "poweredOn", "tools": "toolsOk", "tools_running": "guestToolsRunning", "heartbeat": "red",
          "up_minutes": 600, "ip": "192.0.2.20", "ips": ["192.0.2.20", "fe80::1"], "hostname": "app01.example.mil"}

    def test_suspect_reason(self):
        self.assertEqual(wt.suspect_reason(self.VM), "no guest heartbeat (red)")
        gray = dict(self.VM, heartbeat="gray", tools="toolsNotRunning", tools_running="guestToolsNotRunning")
        self.assertEqual(wt.suspect_reason(gray), "VMware Tools stopped answering (heartbeat gray)")
        self.assertEqual(wt.suspect_reason(dict(self.VM, heartbeat="green")), "")
        self.assertEqual(wt.suspect_reason(dict(self.VM, heartbeat="gray")), "")           # gray but Tools say running: not judged
        self.assertEqual(wt.suspect_reason(dict(self.VM, heartbeat="yellow")), "")
        self.assertEqual(wt.suspect_reason(dict(self.VM, tools="toolsNotInstalled")), "")  # no Tools: never judged
        self.assertEqual(wt.suspect_reason(dict(self.VM, tools="")), "")
        self.assertEqual(wt.suspect_reason(dict(self.VM, power="poweredOff")), "")
        self.assertEqual(wt.suspect_reason(dict(self.VM, up_minutes=5)), "")               # still starting
        self.assertEqual(wt.suspect_reason(dict(self.VM, up_minutes=5), min_up_minutes=0), "no guest heartbeat (red)")
        self.assertEqual(wt.suspect_reason(dict(self.VM, up_minutes=None)), "no guest heartbeat (red)")

    def test_busy_task(self):
        self.assertEqual(wt.busy_task([{"id": "VirtualMachine.createSnapshot", "state": "running"}]),
                         "snapshot (VirtualMachine.createSnapshot)")
        self.assertEqual(wt.busy_task([{"id": "Drm.ExecuteVMotionLRO", "state": "queued"}]), "vmotion (Drm.ExecuteVMotionLRO)")
        self.assertEqual(wt.busy_task([{"id": "VirtualMachine.createSnapshot", "state": "success"},
                                       {"id": "VirtualMachine.migrate", "state": "error"}]), "")
        self.assertEqual(wt.busy_task([{"id": "VirtualMachine.acquireTicket", "state": "running"}]), "")
        self.assertEqual(wt.busy_task(None), "")

    def test_probe_candidates(self):
        self.assertEqual(wt.probe_candidates(self.VM), ["192.0.2.20", "app01.example.mil", "app01"])
        # Tools that stopped often leave no IP: the guest host name and the VM name (DNS)
        self.assertEqual(wt.probe_candidates({"name": "app 01", "ip": "", "ips": []}), [])
        self.assertEqual(wt.probe_candidates({"name": "app01", "ip": "", "ips": [], "hostname": ""}), ["app01"])

    def test_verdict(self):
        hung = {"reason": "no guest heartbeat (red)", "busy": "", "probe": "no answer"}
        self.assertEqual(wt.verdict([hung, hung]), "hung")
        self.assertEqual(wt.verdict([hung, dict(hung, probe="answers")]), "one-signal")
        self.assertEqual(wt.verdict([hung, dict(hung, reason="")]), "recovered")         # heartbeat back in the 2nd check
        self.assertEqual(wt.verdict([hung, dict(hung, busy="snapshot (x)")]), "busy")
        self.assertEqual(wt.verdict([dict(hung, probe="no address")]), "unprobed")
        self.assertEqual(wt.verdict([hung, dict(hung, probe="unavailable")]), "unprobed")  # one check could not probe: not hung
        self.assertEqual(wt.verdict([]), "recovered")

    def test_name_skipped(self):
        v = {"name": "LAB-01", "folder": "/DC1/vm/Lab/web"}
        self.assertEqual(wt.name_skipped(v, ["lab-*"], []), "vm_watch_skip_vms")
        self.assertEqual(wt.name_skipped(v, [], ["/dc1/vm/lab*"]), "vm_watch_skip_folders")
        self.assertEqual(wt.name_skipped(v, ["web*"], ["/DC2/*"]), "")

    def test_probe_without_address(self):
        self.assertEqual(wt.probe({"name": "", "ip": "", "ips": []})["probe"], "no address")

    def test_port_by_guest_os(self):
        self.assertEqual(wt.port_for(dict(self.VM, guest_os="Red Hat Enterprise Linux 9 (64-bit)"), "auto"), 22)
        self.assertEqual(wt.port_for(dict(self.VM, guest_os="Microsoft Windows Server 2022 (64-bit)"), "auto"), 3389)
        self.assertEqual(wt.port_for(self.VM, ""), 22)
        self.assertEqual(wt.port_for(self.VM, "5985"), 5985)
        self.assertEqual((wt.port_for(self.VM, 0), wt.port_for(self.VM, "0"), wt.port_for(self.VM, "x")), (0, 0, 0))

    def test_tcp_refused_is_alive_a_timeout_is_not(self):
        import socket
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()                                          # nothing listens: refused - the guest's stack answered
        self.assertEqual(wt._tcp("127.0.0.1", port, 1), "answers")

    def test_alive_by_traffic(self):
        self.assertEqual(wt.alive_by_traffic({"packets": 0, "minutes": 5.0}), "")
        self.assertEqual(wt.alive_by_traffic({"packets": None, "note": "x"}), "")
        self.assertEqual(wt.alive_by_traffic(None), "")
        self.assertEqual(wt.alive_by_traffic({"packets": 1, "minutes": 5.0}),
                         "it sent 1 network packet in the last 5 minutes (vCenter's real-time statistics)")
        self.assertEqual(wt.alive_by_traffic({"packets": 412, "minutes": 7.3}),
                         "it sent 412 network packets in the last 7.3 minutes (vCenter's real-time statistics)")
        self.assertEqual(wt.alive_by_traffic({"packets": 5, "minutes": 5.0}, 10), "")


class _FakeCertApi(object):
    """vCenter's certificate-management API over HTTPS in this process - the Machine SSL replacement (tls) and the
    trusted root chains. mode: api (vCenter 7+), rest (6.7: /api is 404), mismatch (tls 400: the key is not the
    CSR's), forbidden (403)."""

    def __init__(self, mode="api", roots=()):
        import http.server
        import ssl
        import tempfile
        import threading
        self.mode, self.calls, self.roots = mode, [], {"chain-1": list(roots)}
        key, pem, _ = _self_signed("localhost", 5, ["localhost"])
        d = tempfile.mkdtemp()
        for f, data in (("k.pem", key), ("c.pem", pem)):
            with open(os.path.join(d, f), "wb") as fh:
                fh.write(data)
        app = self
        base = "/rest/vcenter/certificate-management/vcenter/" if mode == "rest" else "/api/vcenter/certificate-management/vcenter/"

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body=None):
                if body is not None and app.mode == "rest" and code == 200:
                    body = {"value": body}
                raw = json.dumps(body).encode() if body is not None else b""
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _body(self):
                n = int(self.headers.get("Content-Length") or 0)
                return json.loads(self.rfile.read(n)) if n else None

            def do_POST(self):
                body = self._body()
                app.calls.append(("POST", self.path, body))
                if self.path == ("/rest/com/vmware/cis/session" if app.mode == "rest" else "/api/session"):
                    return self._send(200, "tok1") if app.mode != "rest" else self._send(200, "tok1")
                if self.path == base + "trusted-root-chains":
                    if app.mode == "forbidden":
                        return self._send(403, {"messages": [{"default_message": "Permission denied."}]})
                    spec = body["spec"] if app.mode == "rest" else body
                    app.roots["chain-%d" % (len(app.roots) + 1)] = spec["cert_chain"]["cert_chain"]
                    return self._send(201 if app.mode != "rest" else 200, "chain-%d" % len(app.roots))
                self._send(404, {})

            def do_GET(self):
                app.calls.append(("GET", self.path, None))
                if self.path == base + "trusted-root-chains":
                    return self._send(200, [{"chain": k} for k in app.roots])
                if self.path.startswith(base + "trusted-root-chains/"):
                    k = self.path.rsplit("/", 1)[1]
                    return self._send(200, {"cert_chain": {"cert_chain": app.roots[k]}}) if k in app.roots else self._send(404, {})
                self._send(404, {})

            def do_PUT(self):
                body = self._body()
                app.calls.append(("PUT", self.path, body))
                if self.path != base + "tls":
                    return self._send(404, {})
                if app.mode == "forbidden":
                    return self._send(403, {"messages": [{"default_message": "Permission denied."}]})
                if app.mode == "mismatch":
                    return self._send(400, {"messages": [{"default_message": "The certificate does not match the private key."}]})
                self._send(204 if app.mode != "rest" else 200)

            def do_DELETE(self):
                app.calls.append(("DELETE", self.path, None))
                self._send(200, {})

        self.httpd = http.server.HTTPServer(("127.0.0.1", 0), H)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(os.path.join(d, "c.pem"), os.path.join(d, "k.pem"))
        self.httpd.socket = ctx.wrap_socket(self.httpd.socket, server_side=True)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class _Obj(object):
    def __init__(self, **kw):
        self.__dict__.update(kw)


class _FakeHost(object):
    """An ESXi host as vCenter shows it: its connection, its certificate (certificateInfo), InstallServerCertificate
    (refuse: a key mismatch), no NotifyAffectedServices (as an older vCenter), no config (as vcsim)."""

    def __init__(self, not_after, issuer, state="connected", refuse=False, drop=False, update_cert=True):
        import datetime as dt
        self.runtime = _Obj(connectionState=state)
        self.info = _Obj(notAfter=dt.datetime.strptime(not_after, "%Y-%m-%d %H:%M UTC").replace(tzinfo=dt.timezone.utc),
                         issuer=issuer, subject="CN=esx01.example.mil")
        self.config = _Obj(certificate=None)
        host = self

        class Cm(object):
            certificateInfo = property(lambda s: host.info)

            def InstallServerCertificate(s, cert):
                if refuse:
                    raise RuntimeError("the certificate does not match the host's key")
                host.installed = cert
                host.info = _Obj(notAfter=host.new_after, issuer=host.new_issuer, subject="CN=esx01.example.mil")
                if update_cert:
                    host.config = _Obj(certificate=cert.encode("ascii"))
                if drop:
                    host.runtime = _Obj(connectionState="disconnected")

        self.configManager = _Obj(certificateManager=Cm())
        self.installed, self.reconnected = None, False

    def ReconnectHost_Task(self):
        self.reconnected = True
        self.runtime = _Obj(connectionState="connected")
        return _Obj(info=_Obj(state="success", error=None))


class VmwareCertInstall(unittest.TestCase):
    """0.71.0 site_vmware_cert_install: the plan (vpxd.certmgmt.mode, the trusted roots, a host not connected, a
    certificate changed since the order, vCenter's restart) and the install - a host's, and vCenter's own through its
    certificate API (/api and /rest, a key mismatch, port 443 serving the new one, or not in time)."""

    @classmethod
    def setUpClass(cls):
        import datetime as dt
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
        now = dt.datetime.now(dt.timezone.utc).replace(second=0, microsecond=0)
        cakey = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        caname = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "TEST ID CA-70")])
        ca = (x509.CertificateBuilder().subject_name(caname).issuer_name(caname).public_key(cakey.public_key()).serial_number(3)
              .not_valid_before(now).not_valid_after(now + dt.timedelta(days=900))
              .add_extension(x509.BasicConstraints(ca=True, path_length=None), True).sign(cakey, hashes.SHA256()))
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        leaf = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "esx01.example.mil")]))
                .issuer_name(caname).public_key(key.public_key()).serial_number(0x1234)
                .not_valid_before(now).not_valid_after(now + dt.timedelta(days=397)).sign(cakey, hashes.SHA256()))
        der = leaf.public_bytes(serialization.Encoding.DER)
        cls.new_der = der
        cls.ca = ca
        cls.ca_pem = ca.public_bytes(serialization.Encoding.PEM).decode()
        cls.ca_sha = __import__("hashlib").sha256(ca.public_bytes(serialization.Encoding.DER)).hexdigest()
        cls.new_after = now + dt.timedelta(days=397)
        cls.cert = {"pem": leaf.public_bytes(serialization.Encoding.PEM).decode(), "sha256": __import__("hashlib").sha256(der).hexdigest(),
                    "serial": "1234", "subject": "CN=esx01.example.mil", "issuer": "CN=TEST ID CA-70",
                    "not_after": cls.new_after.strftime("%Y-%m-%d %H:%M UTC")}
        cls.chain = [{"pem": cls.ca_pem, "sha256": cls.ca_sha, "subject": "CN=TEST ID CA-70", "self_signed": True}]
        _, _, cls.old_der = _self_signed("vc01.example.mil", 20)

    def setUp(self):
        os.environ.update(VMWARE_USER="user", VMWARE_PASSWORD="pass")

    def host(self, **kw):
        h = _FakeHost("2026-11-30 12:00 UTC", "CN=OLD CA", **kw)
        h.new_after, h.new_issuer = self.new_after, "CN=TEST ID CA-70"
        return h

    def facts(self, host=None, mode="custom", roots=None, roots_error="", name="vc01.example.mil", version="8.0.3"):
        return _Obj(name=name, error="", mode=mode, version=version, build="24322831", hosts={"esx01.example.mil": host or self.host()},
                    roots=roots, roots_error=roots_error, validate_certs=False, timeout=5)

    def item(self, kind="esxi", chain=True, **kw):
        it = {"key": "vc01|%s|esx01.example.mil" % kind, "vcenter": "vc01.example.mil", "kind": kind,
              "name": "esx01.example.mil" if kind == "esxi" else "vc01.example.mil", "ritm": "RITM0010001",
              "old": {"expires": "2026-11-30", "sha256": ""}, "cert": dict(self.cert), "chain": list(self.chain) if chain else []}
        it.update(kw)
        return it

    def test_plan_host_mode_roots_and_chain(self):
        p = vci.plan_one(self.item(), self.facts(mode="vmca", roots={}), True, 5, bundle_cas=[self.ca])
        self.assertEqual(p["status"], "held")
        self.assertIn("vpxd.certmgmt.mode is vmca, not custom", p["reason"])
        p = vci.plan_one(self.item(chain=False), self.facts(roots={}), True, 5)
        self.assertEqual(p["status"], "held")
        self.assertIn("no CA chain came with the certificate on RITM0010001", p["reason"])
        p = vci.plan_one(self.item(), self.facts(roots=None, roots_error="HTTP 404"), True, 5, bundle_cas=[self.ca])
        self.assertEqual(p["status"], "held")
        self.assertIn("trusted roots could not be read (HTTP 404)", p["reason"])
        p = vci.plan_one(self.item(), self.facts(roots={}), True, 5, bundle_cas=[self.ca])
        self.assertEqual((p["status"], p["add_chain"]), ("ready", True))
        self.assertTrue(p["steps"][0].startswith("add the CA chain to vCenter vc01.example.mil's trusted roots (CN=TEST ID CA-70)"))
        p = vci.plan_one(self.item(), self.facts(roots={self.ca_sha: self.ca_pem}), True, 5)
        self.assertEqual((p["status"], p["add_chain"]), ("ready", False), "trusted already: nothing to add")
        self.assertIn("no maintenance mode", p["notes"][0])
        p = vci.plan_one(self.item(chain=False), self.facts(roots=None), False, 5)
        self.assertEqual(p["status"], "ready", "trust_check false: neither chain nor roots needed")

    def test_plan_host_not_connected_changed_or_done(self):
        trusted = {self.ca_sha: self.ca_pem}
        p = vci.plan_one(self.item(), self.facts(host=self.host(state="notResponding"), roots=trusted), True, 5)
        self.assertEqual(p["status"], "ready", "notResponding is reconnectable during install")
        p = vci.plan_one(self.item(), self.facts(host=self.host(state="unknown"), roots=trusted), True, 5)
        self.assertEqual((p["status"], p["reason"]), ("not connected", "the host is unknown in vCenter vc01.example.mil"))
        p = vci.plan_one(self.item(old={"expires": "2025-01-01"}), self.facts(roots=trusted), True, 5)
        self.assertEqual(p["status"], "held")
        self.assertIn("changed since it was ordered", p["reason"])
        h = self.host()
        h.info = _Obj(notAfter=self.new_after, issuer="CN=TEST ID CA-70", subject="CN=esx01.example.mil")
        h.config = _Obj(certificate=self.cert["pem"].encode("ascii"))
        self.assertEqual(vci.plan_one(self.item(), self.facts(host=h, roots=trusted), True, 5, tls_verify=False)["status"], "installed already")
        p = vci.plan_one(self.item(name="esx99.example.mil"), self.facts(roots=trusted), True, 5)
        self.assertEqual(p["status"], "failed")

    def test_plan_vcenter_restart_and_served(self):
        old = lambda h, p, t: self.old_der                                    # noqa: E731
        trusted = {self.ca_sha: self.ca_pem}
        p = vci.plan_one(self.item("vcenter"), self.facts(version="7.0.3", roots=trusted), True, 5, tls=old)
        self.assertEqual((p["status"], p["restart"]), ("ready", True))
        self.assertIn("its services RESTART", p["notes"][0])
        p = vci.plan_one(self.item("vcenter"), self.facts(version="8.0.2", roots=trusted), True, 5, tls=old)
        self.assertEqual((p["status"], p["restart"]), ("ready", False))
        self.assertIn("no restart", p["notes"][0])
        p = vci.plan_one(self.item("vcenter"), self.facts(roots=trusted), True, 5, tls=lambda h, port, t: self.new_der)
        self.assertEqual(p["status"], "installed already")
        p = vci.plan_one(self.item("vcenter", chain=False), self.facts(), True, 5, tls=old)
        self.assertEqual(p["status"], "held")
        p = vci.plan_one(self.item("vcenter", old={"sha256": "ab" * 32}), self.facts(roots=trusted), True, 5, tls=old)
        self.assertEqual(p["status"], "held", "vCenter serves another certificate than the one ordered for")
        p = vci.plan_one(self.item("vcenter", old={"expires": "2026-11-30", "current": "2027-12-01"}), self.facts(roots=trusted), True, 5, tls=old)
        self.assertEqual(p["status"], "held", "the request named was for the certificate before the one in use")
        self.assertIn("changed since it was ordered (it expires 2027-12-01; the ordered one replaces one expiring 2026-11-30)", p["reason"])

    def test_install_host_adds_the_chain_and_reconnects(self):
        api = _FakeCertApi("api")
        try:
            h = self.host(drop=True)
            f = self.facts(host=h, roots={}, name="127.0.0.1:%d" % api.port)
            r = vci.plan_one(self.item(vcenter=f.name), f, True, 5, bundle_cas=[self.ca])
            self.assertEqual(r["status"], "ready")
            out = vci.install_esxi(r, f, 30, False, tls_verify=False)
        finally:
            api.close()
        self.assertEqual(out["status"], "installed", out)
        self.assertEqual(h.installed, self.cert["pem"])
        self.assertTrue(h.reconnected, "vCenter lost the host after the replacement: reconnected")
        self.assertEqual([c[2] for c in api.calls if c[0] == "POST" and c[1].endswith("trusted-root-chains")],
                         [{"cert_chain": {"cert_chain": [self.ca_pem]}}])
        self.assertIn("the CA chain added to vCenter 127.0.0.1:%d's trusted roots" % api.port, out["done"])
        self.assertTrue(any("could not be told" in d for d in out["done"]), "no NotifyAffectedServices: said")
        self.assertEqual(out["verified"], ["the host (vCenter 127.0.0.1:%d shows it)" % api.port])

    def test_two_hosts_of_one_ca_add_the_chain_once(self):
        import tempfile
        api = _FakeCertApi("api")
        hosts = {"esx01.example.mil": self.host(), "esx02.example.mil": self.host()}

        class Facts(vci.Facts):                 # vCenter's own facts without pyVmomi; its trusted roots from the fake API
            def read(self):
                self.mode, self.version, self.build, self.hosts = "custom", "8.0.3", "24322831", hosts
                self.read_roots()
                return self
        saved = vci.Facts
        vci.Facts = Facts
        with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False) as tf:
            tf.write(self.ca_pem)
            bundle_path = tf.name
        try:
            name = "127.0.0.1:%d" % api.port
            items = [self.item(vcenter=name), self.item(vcenter=name, key="vc01|esxi|esx02.example.mil", name="esx02.example.mil")]
            res = vci.run(_Obj(check_mode=False), {"items": items, "action": "install", "trust_check": True, "validate_certs": False,
                                                   "timeout": 5, "host_wait": 30, "vcenter_wait": 60, "ca_bundle": bundle_path})
        finally:
            vci.Facts = saved
            os.unlink(bundle_path)
            api.close()
        self.assertEqual([r["status"] for r in res["installed"]], ["installed", "installed"], res)
        posts = [c for c in api.calls if c[0] == "POST" and c[1].endswith("trusted-root-chains")]
        self.assertEqual(len(posts), 1, "the second host of the same CA does not add the chain again")
        self.assertFalse(any("CA chain" in d for d in res["installed"][1]["done"]))
        self.assertFalse(any(x.startswith("add the CA chain") for x in res["installed"][1]["steps"]))
        self.assertNotIn("chain_added", res["installed"][0])

    def test_install_host_refused_or_not_shown(self):
        trusted = {self.ca_sha: self.ca_pem}
        f = self.facts(host=self.host(refuse=True), roots=trusted)
        out = vci.install_esxi(vci.plan_one(self.item(), f, True, 5), f, 30, False, tls_verify=False)
        self.assertEqual(out["status"], "failed")
        self.assertIn("the host refused the certificate", out["reason"])
        h = self.host(update_cert=False)
        h.new_issuer = "CN=SOMETHING ELSE"
        f = self.facts(host=h, roots=trusted)
        out = vci.install_esxi(vci.plan_one(self.item(), f, True, 5), f, 0, False, tls_verify=False)
        self.assertEqual(out["status"], "failed")
        self.assertIn("installed, but after 0 s", out["reason"])
        f = self.facts(roots=trusted)
        self.assertEqual(vci.install_esxi(vci.plan_one(self.item(), f, True, 5), f, 30, True)["status"], "would install")
        self.assertIsNone(f.hosts["esx01.example.mil"].installed, "check mode changes nothing")

    def install_vc(self, mode, served, wait=60):
        api = _FakeCertApi(mode)
        try:
            f = self.facts(name="127.0.0.1:%d" % api.port, roots={self.ca_sha: self.ca_pem})
            r = vci.plan_one(self.item("vcenter", vcenter=f.name), f, True, 5, tls=lambda h, p, t: self.old_der)
            seq = list(served)
            t = [0.0]
            out = vci.install_vcenter(r, f, wait, False, 5, tls=lambda h, p, to: seq.pop(0) if len(seq) > 1 else seq[0],
                                      sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0])
            return out, api
        finally:
            api.close()

    def test_install_vcenter(self):
        out, api = self.install_vc("api", [self.old_der, self.old_der, self.new_der])
        self.assertEqual(out["status"], "installed", out)
        self.assertEqual(out["verified"], ["port %d" % api.port])
        put = [c for c in api.calls if c[0] == "PUT"]
        self.assertEqual(put[0][1], "/api/vcenter/certificate-management/vcenter/tls")
        self.assertEqual(sorted(put[0][2]), ["cert", "root_cert"], "no key: vCenter's own, made with its CSR")
        self.assertEqual(put[0][2]["root_cert"].strip(), self.ca_pem.strip())
        self.assertEqual(api.calls[-1][:2], ("DELETE", "/api/session"))
        out, api = self.install_vc("rest", [self.new_der])
        self.assertEqual(out["status"], "installed", out)
        self.assertEqual([sorted(c[2]["spec"]) for c in api.calls if c[0] == "PUT"], [["cert", "root_cert"]])

    def test_install_vcenter_refused_or_slow(self):
        out, _ = self.install_vc("mismatch", [self.old_der])
        self.assertEqual(out["status"], "failed")
        self.assertIn("did not take the certificate (HTTP 400: The certificate does not match the private key.) - nothing was changed", out["reason"])
        out, _ = self.install_vc("forbidden", [self.old_der])
        self.assertIn("CertificateManagement.Manage", out["reason"])
        out, api = self.install_vc("api", [self.old_der], wait=60)
        self.assertEqual(out["status"], "failed")
        self.assertIn("after 60 s port %d serves the old certificate" % api.port, out["reason"])

    def test_trusted_roots(self):
        api = _FakeCertApi("rest", roots=[self.ca_pem])
        try:
            a = vci.Api("127.0.0.1", api.port, False, 5)
            a.login("vc01")
            self.assertEqual(a.trusted_roots("vc01"), {self.ca_sha: self.ca_pem})
            a.add_roots("vc01", ["x"])
            a.logout()
        finally:
            api.close()
        self.assertIn(("POST", "/rest/vcenter/certificate-management/vcenter/trusted-root-chains",
                       {"spec": {"cert_chain": {"cert_chain": ["x"]}}}), api.calls)

    def test_version(self):
        self.assertLess(vci.version_tuple("8.0.1"), vci.NO_RESTART)
        self.assertGreaterEqual(vci.version_tuple("8.0.2"), vci.NO_RESTART)
        self.assertGreaterEqual(vci.version_tuple("9.0"), vci.NO_RESTART)



class _Obj(object):
    def __init__(self, **kw):
        self.__dict__.update(kw)


def _typed(name):
    """A stand-in of a pyVmomi device class whose type name is NAME (vim.vm.device.VirtualTPM)."""
    return type(name, (object,), {})()


class VmSecurity(unittest.TestCase):
    """site_vmware_vms with security (1.11.0, the VM inventory): encryption, Secure Boot, vTPM."""

    def test_encrypted_vm_with_tpm_present(self):
        pr = {"config.keyId": _Obj(keyId="k1", providerId=_Obj(id="provider-a")), "config.migrateEncryption": "required",
              "config.bootOptions": _Obj(efiSecureBootEnabled=True), "summary.config.tpmPresent": True}
        self.assertEqual(vms._security(pr), {"encrypted": True, "key_provider": "provider-a", "migrate_encryption": "required",
                                             "secure_boot": True, "vtpm": True})

    def test_nothing_set(self):
        # no keyId (not encrypted), no bootOptions (vcsim: Secure Boot unset = off), tpmPresent not given and no devices read
        self.assertEqual(vms._security({}), {"encrypted": False, "key_provider": "", "migrate_encryption": "",
                                             "secure_boot": False, "vtpm": None})

    def test_vtpm_from_the_devices_when_vcenter_has_no_tpm_present(self):
        disk, tpm = _typed("vim.vm.device.VirtualDisk"), _typed("vim.vm.device.VirtualTPM")
        self.assertTrue(vms._security({}, [disk, tpm])["vtpm"])
        self.assertFalse(vms._security({}, [disk])["vtpm"])
        self.assertFalse(vms._security({"summary.config.tpmPresent": False}, [tpm])["vtpm"])   # vCenter's own answer first
        self.assertFalse(vms._has_tpm(None))

    def test_api_version(self):
        self.assertEqual(vms._api(_Obj(about=_Obj(apiVersion="8.0.3"))), (8, 0, 3))
        self.assertLess(vms._api(_Obj(about=_Obj(apiVersion="6.5"))), (6, 7))           # tpmPresent not asked of 6.5
        self.assertEqual(vms._api(_Obj()), ())


class OutageEntityType(unittest.TestCase):
    """1.90.2: an alarm's entity says what it is (host, VM, cluster), from its managed object's type - no call to vCenter."""

    def test_review_storage_event_query_and_volume_name(self):
        from datetime import datetime, timezone
        from unittest.mock import Mock, patch
        import ansible.module_utils
        params = dict(datacenter="", begin=100, end=2400, event_types=[], max_events=99, lookback_hours=0)
        disconnect = "esx.problem.vmfs.nfs.server.disconnect"
        restored = "esx.clear.vmfs.nfs.server.restored"
        extras = {disconnect, restored, "esx.problem.vmfs.nfs.server.restored", "DatastoreInaccessibleEvent", "DatastoreAccessibleEvent"}
        message = 'Lost connection to the server nfs.example.mil mount point /export, mounted as example-uuid ("Example store")'
        event = _Obj(key=1, createdTime=datetime.fromtimestamp(700, timezone.utc), eventTypeId=disconnect, message=message)
        back = _Obj(key=2, createdTime=datetime.fromtimestamp(1200, timezone.utc), eventTypeId=restored,
                    arguments=[_Obj(key="4", value="Example store")])
        content = Mock()
        collector = content.eventManager.CreateCollectorForEvents.return_value
        collector.ReadPreviousEvents.return_value = []
        utils = os.path.join(os.path.dirname(__file__), "..", "plugins", "module_utils")
        with patch.object(ansible.module_utils, "__path__", [*ansible.module_utils.__path__, utils]), patch.object(oev, "vim", create=True) as vim:
            for options, expected in (({}, set(oev.EVENT_TYPES)), (dict(review=True), set(oev.EVENT_TYPES)),
                                      (dict(review=True, review_storage_events=True), set(oev.EVENT_TYPES) | extras),
                                      (dict(review=True, review_storage_events=True, event_types=[disconnect]), {disconnect})):
                collector.latestPage = [e for e in (event, back) if e.eventTypeId in expected]
                rows = oev._read(content, dict(params, **options), "vc.example.mil")["events"]
                self.assertEqual(set(vim.event.EventFilterSpec.call_args.kwargs["eventTypeId"]), expected)
                self.assertEqual([r["datastore"] for r in rows], ["Example store"] * len(collector.latestPage))
            event.computeResource = _Obj(name="example-cluster", computeResource=_Obj(_moId="domain-c7"))
            self.assertEqual(oev.record(event, review=True)["cluster_moid"], "domain-c7")
            self.assertNotIn("cluster_moid", oev.record(event))
            self.assertNotIn("datastore", oev.record(event))
            self.assertEqual(oev.record(event, review=True)["datastore"], "")

    def test_the_entity_type_of_an_alarm(self):
        try:
            from pyVmomi import vim
        except ImportError:
            self.skipTest("pyVmomi is not installed")
        A = vim.event.ManagedEntityEventArgument
        for obj, want in ((vim.HostSystem("host-12"), "host"), (vim.VirtualMachine("vm-40"), "vm"),
                          (vim.ClusterComputeResource("domain-c7"), "cluster"), (vim.Datastore("datastore-3"), "datastore"),
                          (vim.Datacenter("datacenter-1"), "datacenter")):
            self.assertEqual(oev._entity_type(A(name="x", entity=obj)), want)
        self.assertEqual(oev._entity_type(None), "")
        e = vim.event.AlarmStatusChangedEvent(key=1, chainId=1, createdTime=__import__("datetime").datetime(2026, 11, 12, 1, 0),
                                              userName="", fullFormattedMessage="Alarm changed", to="red",
                                              entity=A(name="db.prod", entity=vim.VirtualMachine("vm-40")))
        setattr(e, "from", "green")
        r = oev.record(e)
        self.assertEqual((r["entity"], r["entity_type"], r["to"]), ("db.prod", "vm", "red"))


if __name__ == "__main__":
    unittest.main()
