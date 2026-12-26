#!/usr/bin/env python3
"""Unit and mock integration tests for targeted VMware/ESXi certificate request & install (1.148.5):
- SA-VMCERT-01..19 coded errors
- maintenance mode enter (vSAN-aware, DRS/capacity/standalone refusals, vCLS/powered-off ignored, never powers off VMs)
- maintenance mode exit (healthy only; refuses red/disconnected/quarantine)
- directory & SMB share layout (<host>/<host>.csr + request.json, check_pending, path safety, mocked smbclient)
- issued cert parsing (.cer/.crt/.pem/.p7b/.zip, DER & PEM) and verification (key match, SAN/CN, expiry, DoD CA chain)
- post-install real TLS handshake verification & email CSR relay via in-process mock SMTP
- playbook CLI guards & output toggles (ServiceNow, email, directory)
"""
import base64
import datetime
import email
import hashlib
import importlib.util
import ipaddress
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from types import SimpleNamespace as NS
from unittest.mock import patch

import yaml

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "plugins", "filter"))
sys.path.insert(0, os.path.join(REPO, "roles", "vmware_vm", "library"))
sys.path.insert(0, os.path.join(REPO, "roles", "site_email", "library"))

from cert_order_filters import cert_request_bundle  # noqa: E402
from vmware_cert_filters import (  # noqa: E402
    vmware_cert_csr_errors, vmware_cert_csr_result, vmware_cert_delivery_records, vmware_cert_email_deliveries, vmware_cert_release_records,
)

PEM = "-----BEGIN CERTIFICATE REQUEST-----\nZHVtbXk=\n-----END CERTIFICATE REQUEST-----\n"

def _load_mod(modname, path):
    spec = importlib.util.spec_from_file_location(modname, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[modname] = mod
    spec.loader.exec_module(mod)
    return mod

site_vcenters = _load_mod("ansible.module_utils.site_vcenters", os.path.join(REPO, "roles", "vmware_vm", "module_utils", "site_vcenters.py"))
vverify = _load_mod("ansible.module_utils.site_vmware_cert_verify", os.path.join(REPO, "plugins", "module_utils", "site_vmware_cert_verify.py"))

import ansible.module_utils
ansible.module_utils.__path__.append(os.path.join(os.path.dirname(__file__), "..", "roles", "vmware_vm", "module_utils"))
import site_vmware_certs as vcert  # noqa: E402
import site_vmware_cert_dir as vdir  # noqa: E402
import site_vmware_cert_install as vci  # noqa: E402
import site_mail  # noqa: E402

from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
from cryptography.hazmat.primitives.serialization import pkcs7  # noqa: E402
from cryptography.x509.oid import NameOID  # noqa: E402


class TestRequestSANs(unittest.TestCase):
    def setUp(self):
        self.module = NS(check_mode=False)
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.vcenter = "vc01.example.mil"

    def pem(self, cn, names):
        sans = []
        for name in names:
            address = vcert._ip(name)
            sans.append(x509.IPAddress(address) if address else x509.DNSName(name))
        builder = x509.CertificateSigningRequestBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)]))
        return builder.add_extension(x509.SubjectAlternativeName(sans), critical=False).sign(
            self.key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM).decode("ascii")

    def esxi(self, name, generate, ip, ipv6=None, tagged=True):
        def nic(device, address, ipv6=None):
            aliases = [NS(ipAddress=ipv6)] if ipv6 else []
            return NS(device=device, key="key-" + device,
                      spec=NS(ip=NS(ipAddress=address, ipV6Config=NS(ipV6Address=aliases))))

        mgmt = nic("vmk1" if tagged else "vmk0", ip, ipv6)
        adapters = [nic("vmk0", "192.0.2.99"), mgmt] if tagged else [mgmt]
        net = NS(dnsConfig=NS(hostName=name.split(".")[0], domainName="example.mil"), vnic=adapters)
        service = NS(selectedVnic=[mgmt.key] if tagged else [], candidateVnic=adapters)
        return NS(name=name, config=NS(network=net, product=NS(version="9.0.0" if tagged else "8.0.3")),
                  configManager=NS(certificateManager=NS(GenerateCertificateSigningRequest=generate),
                                   virtualNicManager=NS(QueryNetConfig=lambda nicType: service)))

    def make_esxi(self, *hosts, **kwargs):
        by_name = {host.name: host for host in hosts}
        items = [dict(vcenter=self.vcenter, kind="esxi", name=h.name, id=h.name, renew="csr", locked=True,
                      saved_csr=getattr(h, "saved_csr", "")) for h in hosts]
        with patch.object(vcert, "connect", return_value=NS(RetrieveContent=lambda: None)), \
                patch.object(vcert, "disconnect"), patch.object(vcert, "_host", side_effect=lambda content, name: by_name[name]):
            return items, vcert.make_csrs(self.module, items, {}, True, 30, **kwargs)

    def test_esxi_spec_uses_management_vmk_and_dns_config(self):
        expected = ["esx01.example.mil", "esx01", "192.0.2.10", "2001:db8::10"]
        calls = []

        def generate(useIpAddressAsCommonName, spec):
            self.assertFalse(useIpAddressAsCommonName)
            self.assertEqual(spec.kind, "Machine")
            calls.append(list(spec.subjectAlternativeNames))
            return self.pem("esx01.example.mil", [expected[0].upper(), *expected[1:]])

        host = self.esxi("esx01", generate, "192.0.2.10", "2001:0db8::10")
        _, [result] = self.make_esxi(host)
        self.assertEqual(calls, [expected])
        self.assertEqual(result["error"], "")
        self.assertEqual(result["csr_names"], [expected[0].upper(), *expected[1:]])

        self.module.check_mode = True
        due, [plan] = self.make_esxi(host)
        self.assertEqual(calls, [expected])
        self.assertEqual(plan["csr"], "")
        recap = vmware_cert_csr_result(due, [plan], {"check_mode": True, "connected": True})["certs"][0]
        self.assertEqual((recap["status"], recap["sans"]), ("would make", expected))

    def test_host_mode_asks_nothing_and_checks_nothing(self):
        calls = []

        def generate(useIpAddressAsCommonName, **kw):
            calls.append(sorted(kw))
            return self.pem("esx04", ["esx04"])

        host = self.esxi("esx04.example.mil", generate, "192.0.2.13")
        _, [result] = self.make_esxi(host, request_san=["host"])
        self.assertEqual(calls, [[]])
        self.assertEqual((result["error"], result["csr_names"]), ("", ["esx04"]))

    def test_cn_must_be_the_fqdn(self):
        # every name in the SAN, but the CN is the short name: not ordered (the primary name is the FQDN)
        def short_cn(useIpAddressAsCommonName, spec):
            builder = x509.CertificateSigningRequestBuilder().subject_name(
                x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "esx03")]))
            sans = [x509.DNSName("esx03.example.mil"), x509.DNSName("esx03"), x509.IPAddress(ipaddress.ip_address("192.0.2.12"))]
            return builder.add_extension(x509.SubjectAlternativeName(sans), critical=False).sign(
                self.key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM).decode("ascii")

        _, [result] = self.make_esxi(self.esxi("esx03.example.mil", short_cn, "192.0.2.12"))
        self.assertEqual(result["code"], "SA-VMCERT-23")
        self.assertIn("esx03.example.mil as its CN (primary name)", result["error"])
        self.assertNotIn("in its SAN", result["error"])
        self.assertIn("Actual CN: esx03. Actual SANs: dns:esx03.example.mil, dns:esx03, ip:192.0.2.12", result["error"])

    def test_pre9_summary_lists_only_affected_hosts_and_prints_fix_once(self):
        def wrong_names(**kwargs):
            return self.pem("localhost", ["LOCALHOST"])

        hosts = [self.esxi("esx0%d.example.mil" % i, wrong_names, "192.0.2.%d" % i, tagged=i == 3)
                 for i in (1, 2, 3)]
        due, results = self.make_esxi(*hosts)
        certs = vmware_cert_csr_result(due, results, {"connected": True})["certs"]
        summary = "\n".join(vmware_cert_csr_errors(certs))
        for cert in certs:
            self.assertIn("Actual CN: localhost. Actual SANs: dns:LOCALHOST", cert["reason"])
            self.assertNotIn("esxcli", cert["reason"])
        self.assertIn("ESXi below 9.0 ignores requested names and uses its own host name: set it with "
                      "esxcli system hostname set --fqdn=<FQDN> (or vSphere Client > Configure > TCP/IP configuration > DNS), "
                      "then re-run for these hosts: esx01.example.mil, esx02.example.mil", summary)
        self.assertEqual(summary.count("esxcli"), 1)
        self.assertIn(certs[2]["reason"], summary)

    def test_empty_san_config_uses_default(self):
        names = ["esx01.example.mil", "esx01", "192.0.2.10"]
        host = self.esxi(names[0], lambda **kw: self.pem(names[0], names[:2]), names[2])
        _, [failure] = self.make_esxi(host, request_san=[])
        self.assertEqual(failure["planned_sans"], names)
        self.assertEqual(failure["code"], "SA-VMCERT-23")

    def test_san_failure_discards_only_its_pending_record(self):
        name, short, ip = "esx01.example.mil", "esx01", "192.0.2.10"
        for address, expected_generated in ((None, False), (ip, True)):
            with self.subTest(address=address), tempfile.TemporaryDirectory() as dest:
                folder = vdir.LocalFolder(dest)
                host = self.esxi(name, lambda **kw: self.pem(name, [name, short]), address)
                target = dict(vcenter=self.vcenter, kind="esxi", name=name, id=name)
                other = dict(target, name="esx02.example.mil", id="esx02.example.mil")
                failed, valid = vdir.reserve_requests(folder, [target, other])
                vdir.begin_requests(folder, [failed, valid])
                _, [result] = self.make_esxi(host)
                self.assertEqual((result["code"], result["csr"], result["key_generated"]), ("SA-VMCERT-23", "", expected_generated))
                vdir.update_requests(folder, [dict(valid, csr=self.pem(other["name"], [other["name"]]))], "save")
                vdir.update_requests(folder, vmware_cert_release_records([failed, valid], [result]), "release")
                retry, replay = vdir.reserve_requests(folder, [target, other])
                self.assertTrue(retry["generate"])
                self.assertTrue(replay["pending"]["csr"])

    def test_replay_checks_live_sans_and_cn_without_generating_a_key(self):
        name, short, ip = "esx01.example.mil", "esx01", "192.0.2.10"
        host = self.esxi(name, lambda **kw: self.fail("replay attempted key generation"), ip)
        for cn, names, kinds, diagnostic in (
            (name, [name, short, ip], [], ""),
            (name, [name, short], [], ip + " in its SAN"),
            (short, [ip], ["ip"], name + " as its CN"),
        ):
            with self.subTest(cn=cn, names=names, kinds=kinds), tempfile.TemporaryDirectory() as dest:
                folder = vdir.LocalFolder(dest)
                host.saved_csr = self.pem(cn, names)
                due, [verified] = self.make_esxi(host, request_san=kinds)
                [first] = vdir.reserve_requests(folder, due)
                vdir.update_requests(folder, [dict(first, csr=host.saved_csr)], "save")
                vdir.update_requests(folder, [first], "release")
                [row] = vdir.reserve_requests(folder, due)
                opts = {"connected": True, "reserved_pending": {name: dict(row["pending"], locked=True)}}
                [unchecked] = vmware_cert_csr_result(due, [], opts)["certs"]
                self.assertEqual(unchecked["status"], "failed")
                [cert] = vmware_cert_csr_result(due, [verified], opts)["certs"]
                self.assertFalse(verified["key_generated"])
                if diagnostic:
                    self.assertEqual((cert["status"], cert["code"]), ("failed", "SA-VMCERT-23"))
                    self.assertIn(diagnostic, cert["reason"])
                    self.assertEqual(vmware_cert_email_deliveries([cert], ["pki@example.mil"]), [])
                    vdir.update_requests(folder, vmware_cert_release_records([row], [verified]), "release")
                    [retry] = vdir.reserve_requests(folder, due)
                    self.assertTrue(retry["generate"])
                else:
                    self.assertEqual((cert["status"], cert["csr"]), ("made", host.saved_csr))

    def test_esxi_fallback_missing_typed_ip_blocks_only_that_host(self):
        calls = []

        def reject_spec(useIpAddressAsCommonName, **kwargs):
            calls.append("spec" in kwargs)
            if kwargs:
                raise vcert.vmodl.fault.InvalidArgument(invalidProperty="spec")
            builder = x509.CertificateSigningRequestBuilder().subject_name(
                x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "esx01.example.mil")]))
            # A DNS SAN whose text is the configured IP still cannot satisfy the IP requirement.
            sans = [x509.DNSName(n) for n in ("esx01.example.mil", "esx01", "192.0.2.10")]
            return builder.add_extension(x509.SubjectAlternativeName(sans), critical=False).sign(
                self.key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM).decode("ascii")

        bad = self.esxi("esx01.example.mil", reject_spec, "192.0.2.10", tagged=False)
        good = self.esxi("esx02.example.mil",
                         lambda **kw: self.pem("esx02.example.mil", kw["spec"].subjectAlternativeNames), "192.0.2.11")
        due, [failure, success] = self.make_esxi(bad, good)
        self.assertEqual(calls, [True, False])
        self.assertEqual((failure["code"], failure["csr"]), ("SA-VMCERT-23", ""))
        self.assertIn("esx01.example.mil CSR lacks 192.0.2.10 in its SAN (ESXi 8.0.3 ignored the requested names)", failure["error"])
        self.assertEqual(success["error"], "")
        self.assertEqual([r["name"] for r in vmware_cert_delivery_records(due, [failure, success])], [good.name])
        recap = vmware_cert_csr_result(due, [failure, success], {"connected": True})["certs"]
        self.assertEqual([r["status"] for r in recap], ["failed", "made"])
        self.assertEqual(vmware_cert_csr_errors(recap), [failure["error"]])
        [email] = vmware_cert_email_deliveries(recap, ["pki@example.mil"])
        self.assertEqual([r["host"] for r in email["certs"]], [good.name])

        _, [result] = self.make_esxi(bad, request_san=["fqdn", "short"])
        self.assertEqual(result["error"], "")

        bad.configManager.certificateManager._stub = NS(version="vim.version.v8_0_3_0")
        calls.clear()
        _, [failure] = self.make_esxi(bad)
        self.assertEqual(calls, [False])
        self.assertEqual(failure["code"], "SA-VMCERT-23")

    def test_vcenter_rest_keeps_existing_names_and_adds_appliance_names(self):
        old = {"parts": [["commonName", "service.example.mil"]], "sans": ["other.example.mil", "VC01.EXAMPLE.MIL"]}
        expected = ["other.example.mil", "VC01.EXAMPLE.MIL", "service.example.mil", "vc01", "192.0.2.20", "2001:db8::20"]
        calls = []

        def call(method, path, body=None, auth=False):
            calls.append((method, path))
            if path == "/api/session":
                return (201, "session") if auth else (204, None)
            if path == "/api/appliance/networking/dns/hostname":
                return 200, self.vcenter
            if path == "/api/appliance/networking/interfaces/nic0":
                return 200, {"ipv4": {"address": "192.0.2.20"}, "ipv6": {"addresses": [{"address": "2001:db8::20"}]}}
            self.assertEqual((method, path), ("POST", "/api" + vcert.CSR_PATH))
            self.assertEqual(body["subject_alt_name"], expected)
            return 201, {"csr": self.pem(body["common_name"], body["subject_alt_name"])}

        items = [dict(vcenter=self.vcenter, kind="vcenter", name=self.vcenter)]
        with patch.object(vcert, "tls_der"), patch.object(vcert, "cert_record", return_value=old), \
                patch.object(vcert.Api, "call", side_effect=call):
            [result] = vcert.make_csrs(self.module, items, {}, True, 30)
            self.module.check_mode = True
            calls.clear()
            [plan] = vcert.make_csrs(self.module, items, {}, True, 30)
        self.assertEqual(result["error"], "")
        self.assertEqual(result["csr_names"], expected)
        self.assertEqual(plan["planned_sans"], expected)
        self.assertNotIn(("POST", "/api" + vcert.CSR_PATH), calls)


def _make_pki(host="esx01.example.mil", sans=("esx01.example.mil", "192.0.2.10"), days=365, expired=False, int_expired=False, leaf_future=False, int_future=False):
    now = datetime.datetime.now(datetime.timezone.utc).replace(second=0, microsecond=0)
    root_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    root_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "DoD Root CA Test")])
    root = (
        x509.CertificateBuilder()
        .subject_name(root_name).issuer_name(root_name).public_key(root_key.public_key()).serial_number(100)
        .not_valid_before(now - datetime.timedelta(days=10))
        .not_valid_after(now + datetime.timedelta(days=1800))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), True)
        .sign(root_key, hashes.SHA256())
    )
    int_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    int_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "DoD ID CA-70 Test")])
    int_nb = now + datetime.timedelta(minutes=15) if int_future else now - datetime.timedelta(days=20)
    int_na = (now - datetime.timedelta(days=1)) if int_expired else (now + datetime.timedelta(days=900))
    inter = (
        x509.CertificateBuilder()
        .subject_name(int_name).issuer_name(root_name).public_key(int_key.public_key()).serial_number(200)
        .not_valid_before(int_nb).not_valid_after(int_na)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
        .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), True)
        .sign(root_key, hashes.SHA256())
    )
    leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subj = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host), x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Example")])
    san_items = []
    for s in sans:
        try:
            san_items.append(x509.IPAddress(ipaddress.ip_address(s)))
        except ValueError:
            san_items.append(x509.DNSName(s))
    csr_builder = x509.CertificateSigningRequestBuilder().subject_name(subj)
    if san_items:
        csr_builder = csr_builder.add_extension(x509.SubjectAlternativeName(san_items), False)
    csr = csr_builder.sign(leaf_key, hashes.SHA256())

    leaf_nb = now + datetime.timedelta(minutes=15) if leaf_future else now - datetime.timedelta(days=10)
    leaf_na = (now - datetime.timedelta(days=1)) if expired else (now + datetime.timedelta(days=days))
    cert_builder = (
        x509.CertificateBuilder()
        .subject_name(subj).issuer_name(int_name).public_key(leaf_key.public_key()).serial_number(0x4242)
        .not_valid_before(leaf_nb).not_valid_after(leaf_na)
    )
    if san_items:
        cert_builder = cert_builder.add_extension(x509.SubjectAlternativeName(san_items), False)
    leaf = cert_builder.sign(int_key, hashes.SHA256())
    return {
        "root": root, "inter": inter, "leaf": leaf,
        "root_key": root_key, "int_key": int_key, "leaf_key": leaf_key, "csr": csr,
        "csr_pem": csr.public_bytes(serialization.Encoding.PEM).decode("ascii"),
        "leaf_pem": leaf.public_bytes(serialization.Encoding.PEM).decode("ascii"),
        "leaf_der": leaf.public_bytes(serialization.Encoding.DER),
        "int_pem": inter.public_bytes(serialization.Encoding.PEM).decode("ascii"),
        "root_pem": root.public_bytes(serialization.Encoding.PEM).decode("ascii"),
    }


def _vm(name="app01", power="poweredOn", template=False, mem_mb=4096, ext_key=""):
    managed = NS(extensionKey=ext_key) if ext_key else None
    return NS(
        name=name,
        runtime=NS(powerState=power),
        config=NS(template=template, managedBy=managed, hardware=NS(memoryMB=mem_mb)),
        summary=NS(quickStats=NS(hostMemoryUsage=mem_mb)),
    )


class _Task(object):
    def __init__(self, state="success", err=None, on_poll=None):
        self.info = NS(state=state, error=err)
        self.cancelled = False
        self.on_poll = on_poll

    def CancelTask(self):
        self.cancelled = True


class _Host(object):
    def __init__(self, name="esx01.example.mil", conn="connected", maint=False, vms=None,
                 parent=None, vsan_host=False, power="poweredOn", overall="green", quarantine=False, mem_gb=64, used_mb=8192):
        self.name = name
        self.runtime = NS(connectionState=conn, inMaintenanceMode=maint, powerState=power, inQuarantineMode=quarantine)
        self.overallStatus = overall
        self.vm = list(vms or [])
        self.parent = parent
        self.summary = NS(hardware=NS(memorySize=mem_gb * 1024 * 1024 * 1024), quickStats=NS(overallMemoryUsage=used_mb))
        self.configManager = NS(
            vsanSystem=NS(config=NS(enabled=vsan_host)),
            certificateManager=NS(certificateInfo=NS(notAfter=None, issuer="", subject="", status="good")),
        )
        self.config = NS(vsanHostConfig=NS(enabled=vsan_host), certificate=None)
        self.enter_calls = []
        self.exit_calls = []
        self.powered_off = []
        self._enter_result = "success"
        self._exit_result = "success"
        self._enter_err = None
        self._exit_err = None

    def EnterMaintenanceMode_Task(self, **kw):
        self.enter_calls.append(kw)
        if self._enter_result == "success":
            self.runtime.inMaintenanceMode = True
            return _Task("success")
        if self._enter_result == "running":
            return _Task("running")
        return _Task("error", err=self._enter_err or RuntimeError("enter failed"))

    def ExitMaintenanceMode_Task(self, **kw):
        self.exit_calls.append(kw)
        if self._exit_result == "success":
            self.runtime.inMaintenanceMode = False
            return _Task("success")
        if self._exit_result == "running":
            return _Task("running")
        return _Task("error", err=self._exit_err or RuntimeError("exit failed"))


class CertificatePickLists(unittest.TestCase):
    def setUp(self):
        self.filters = _load_mod("vmware_cert_filters", os.path.join(REPO, "plugins", "filter", "vmware_cert_filters.py"))
        self.host = {"vcenter": "vc01", "cluster": "Cluster A", "name": "esx01.example.mil",
                     "kind": "esxi", "expires": "2027-01-31"}
        self.offline = {"vcenter": "vc02", "cluster": "Cluster B", "name": "esx02.example.mil",
                        "kind": "esxi", "why": "not connected", "connection": "disconnected"}

    def test_inventory_labels_expiry_cap_and_empty(self):
        choices = self.filters.vmware_cert_pick_choices([self.host], [self.offline])
        self.assertEqual(choices, {"choices": ["vc01 / Cluster A / esx01.example.mil (expires 2027-01-31)",
                                               "vc02 / Cluster B / esx02.example.mil"], "more": 0})
        self.assertEqual(self.filters.vmware_cert_pick_choices([self.host], [self.offline], 1),
                         {"choices": choices["choices"][:1], "more": 1})
        self.assertEqual(self.filters.vmware_cert_pick_choices([]), {"choices": [], "more": 0})

    def test_labels_and_typed_values_resolve_live(self):
        f = self.filters
        selection = f.vmware_cert_pick_choices([self.host])["choices"]
        duplicate = dict(self.host, vcenter="vc02")
        self.assertEqual(f.vmware_cert_targets([self.host], f.vmware_cert_target_inputs(selection)), [self.host])
        with self.assertRaisesRegex(Exception, "SA-VMCERT-20"):
            f.vmware_cert_targets([duplicate, self.host], selection)
        self.assertEqual(f.vmware_cert_target_inputs("vc01 / Cluster [A] / esx01.example.mil"),
                         ["vc01 / Cluster [A] / esx01.example.mil"])
        with self.assertRaisesRegex(Exception, "without wildcards"):
            f.vmware_cert_target_inputs("esx*")
        self.assertEqual(f.vmware_cert_target_inputs(selection[0] + "\nesx02; esx03, esx04"),
                         selection + ["esx02", "esx03", "esx04"])
        self.assertEqual(f.vmware_cert_targets([self.host], ["esx01"]), [self.host])
        self.assertEqual(f.vmware_cert_targets([], ["vc02 / Cluster B / esx02.example.mil"], [self.offline], True),
                         [self.offline])
        with self.assertRaisesRegex(Exception, "SA-VMCERT-04"):
            f.vmware_cert_targets([duplicate], selection)
        with self.assertRaisesRegex(Exception, "no VMware certificate targets available"):
            f.vmware_cert_target_inputs(f.CERT_PICK_EMPTY)
    def test_refresh_renders_request_check_and_workflow_targets(self):
        import yaml
        from ansible.parsing.dataloader import DataLoader
        from ansible.template import Templar
        try:
            from ansible.template import trust_as_template
        except ImportError:
            trust_as_template = str

        with open(os.path.join(REPO, "roles/vmware_vm/tasks/pick_refresh.yml")) as f:
            tasks = yaml.safe_load(f)
        names = next(t["ansible.builtin.set_fact"]["_vm_pr_targets"] for t in tasks
                     if "_vm_pr_targets" in t.get("ansible.builtin.set_fact", {}))
        spec = next(t["site_aap_survey"]["targets"] for t in tasks if "site_aap_survey" in t)
        with open(os.path.join(REPO, "roles/vmware_vm/defaults/main.yml")) as f:
            variables = yaml.safe_load(f)
        variables.update(vm_pick_cert_install_templates=["VMware - certificate install - check",
                                                        {"template": "Certificate install workflow", "kind": "workflow"}],
                         _vm_pr_when="2026-12-02 12:00", _vm_pr_clusters=["Cluster A 01", "Cluster B"])
        templar = Templar(loader=DataLoader(), variables=variables)
        variables["_vm_pr_targets"] = templar.template(trust_as_template(names))
        for certs in ([], [self.host]):
            variables["_vm_pr_certs"] = self.filters.vmware_cert_pick_choices(certs)
            surveys = Templar(loader=DataLoader(), variables=variables).template(trust_as_template(spec))
            # 1.157.0: the default vm_pick_cert_request_templates has the ESXi CSR over SSH template too (the same host question)
            self.assertEqual([t["template"] for t in surveys[:2]], ["VMware - certificate request", "VMware - ESXi CSR over SSH"])
            self.assertEqual([(t["question"], t["kind"], t["required"]) for t in surveys], [
                ("vmware_cert_request_for", "", False), ("vmware_cert_request_for", "", False), ("vmware_cert_install_for", "", False),
                ("vmware_cert_install_for", "workflow", False), ("vm_capacity_clusters", "", False)])
            clusters = surveys.pop()                                        # 1.188.0: the clusters of the capacity report
            self.assertEqual((clusters["template"], clusters["choices"]), ("VM - capacity planning", ["Cluster A 01", "Cluster B"]))
            self.assertTrue(clusters["empty_choice"].startswith("(no VMware clusters"))     # what capacity.yml leaves out
            for survey in surveys:
                self.assertEqual(survey["choices"], variables["_vm_pr_certs"]["choices"])
                self.assertEqual(survey["empty_choice"], self.filters.CERT_PICK_EMPTY)
                self.assertTrue(survey["multiselect"] and survey["replace_text"])


class MaintenanceModeTests(unittest.TestCase):
    def test_enter_refuses_running_vms_never_powers_off(self):
        # 1. Standalone host with running VM -> SA-VMCERT-05
        standalone = NS(name="esx01.example.mil", configurationEx=NS())
        h = _Host(parent=standalone, vms=[_vm("vm1")])
        res = vcert.enter_maintenance_one(h, check_mode=False)
        self.assertEqual((res["status"], res["code"]), ("failed", "SA-VMCERT-05"))
        self.assertEqual(h.enter_calls, [])
        self.assertEqual(h.powered_off, [])

        # 2. Cluster with DRS disabled or partiallyAutomated -> SA-VMCERT-05
        for enabled, mode in ((False, "fullyAutomated"), (True, "manual"), (True, "partiallyAutomated")):
            cl = NS(name="CL1", configurationEx=NS(drsConfig=NS(enabled=enabled, defaultVmBehavior=mode)), host=[])
            h1 = _Host(name="esx01", parent=cl, vms=[_vm("vm1")])
            h2 = _Host(name="esx02", parent=cl)
            cl.host = [h1, h2]
            res = vcert.enter_maintenance_one(h1, check_mode=False)
            self.assertEqual((res["status"], res["code"]), ("failed", "SA-VMCERT-05"))
            self.assertEqual(h1.enter_calls, [])

        # 3. Cluster with fullyAutomated DRS but no other available host -> SA-VMCERT-05
        cl = NS(name="CL1", configurationEx=NS(drsConfig=NS(enabled=True, defaultVmBehavior="fullyAutomated")), host=[])
        h1 = _Host(name="esx01", parent=cl, vms=[_vm("vm1")])
        h2 = _Host(name="esx02", parent=cl, maint=True)
        cl.host = [h1, h2]
        res = vcert.enter_maintenance_one(h1, check_mode=False)
        self.assertEqual((res["status"], res["code"]), ("failed", "SA-VMCERT-05"))

        # 4. Cluster with insufficient free memory on peer -> SA-VMCERT-05
        cl = NS(name="CL1", configurationEx=NS(drsConfig=NS(enabled=True, defaultVmBehavior="fullyAutomated")), host=[])
        h1 = _Host(name="esx01", parent=cl, vms=[_vm("vm1", mem_mb=32768)], mem_gb=64, used_mb=32768)
        h2 = _Host(name="esx02", parent=cl, mem_gb=32, used_mb=24576)  # only 8192 MB free
        cl.host = [h1, h2]
        res = vcert.enter_maintenance_one(h1, check_mode=False)
        self.assertEqual((res["status"], res["code"]), ("failed", "SA-VMCERT-05"))

    def test_enter_vsan_and_vcls_and_check_mode_and_timeout(self):
        # Ignores powered-off VMs and vCLS agent VMs, passes vSAN mode when vSAN enabled
        cl = NS(
            name="CL-VSAN",
            configurationEx=NS(
                drsConfig=NS(enabled=True, defaultVmBehavior="fullyAutomated"),
                vsanConfigInfo=NS(enabled=True),
            ),
            host=[],
        )
        h1 = _Host(name="esx01", parent=cl, vms=[_vm("vCLS-1", ext_key="com.vmware.vcls"), _vm("off1", power="poweredOff")])
        h2 = _Host(name="esx02", parent=cl)
        cl.host = [h1, h2]

        dry = vcert.enter_maintenance_one(h1, vsan_mode="ensureObjectAccessibility", timeout=1800, check_mode=True)
        self.assertEqual((dry["status"], dry["vsan_enabled"]), ("would enter", True))
        self.assertEqual(h1.enter_calls, [])

        ok = vcert.enter_maintenance_one(h1, vsan_mode="ensureObjectAccessibility", timeout=1800, check_mode=False)
        self.assertEqual((ok["status"], ok["changed"], ok["vsan_enabled"]), ("entered", True, True))
        self.assertTrue(h1.runtime.inMaintenanceMode)
        self.assertIn("maintenanceSpec", h1.enter_calls[0])
        self.assertEqual(h1.enter_calls[0]["maintenanceSpec"].vsanMode.objectAction, "ensureObjectAccessibility")
        self.assertFalse(h1.enter_calls[0]["evacuatePoweredOffVms"])

        # Already in maintenance mode
        again = vcert.enter_maintenance_one(h1)
        self.assertEqual((again["status"], again["changed"]), ("already in", False))

        # Timeout -> SA-VMCERT-06
        h3 = _Host(name="esx03", parent=cl)
        h3._enter_result = "running"
        t = [0]
        res = vcert.enter_maintenance_one(h3, timeout=10, sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0])
        self.assertEqual((res["status"], res["code"]), ("failed", "SA-VMCERT-06"))

    def test_exit_maintenance_only_when_healthy(self):
        for bad_kw in ({"conn": "disconnected"}, {"overall": "red"}, {"quarantine": True}, {"power": "poweredOff"}):
            h = _Host(maint=True, **bad_kw)
            res = vcert.exit_maintenance_one(h, timeout=0)
            self.assertEqual((res["status"], res["code"]), ("failed", "SA-VMCERT-07"))
            self.assertTrue(h.runtime.inMaintenanceMode)
            self.assertEqual(h.exit_calls, [])

        h_ok = _Host(maint=True)
        dry = vcert.exit_maintenance_one(h_ok, check_mode=True)
        self.assertEqual(dry["status"], "would exit")
        self.assertTrue(h_ok.runtime.inMaintenanceMode)

        res = vcert.exit_maintenance_one(h_ok, check_mode=False)
        self.assertEqual((res["status"], res["changed"]), ("exited", True))
        self.assertFalse(h_ok.runtime.inMaintenanceMode)

        not_in = vcert.exit_maintenance_one(h_ok)
        self.assertEqual(not_in["status"], "not in maintenance")


class DirectoryAndVerifyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sa-vmcert-test-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_bulk_zip_is_written_at_the_share_root(self):
        rows = [{"host": host, "csr": PEM} for host in ("esx01", "esx02")]
        bundle = cert_request_bundle(rows, "vmware", "20261202-0830")
        folder = vdir.open_folder(self.tmp)
        try:
            path = vdir.write_bundle(folder, bundle)
            self.assertEqual(path, os.path.join(self.tmp, bundle["filename"]))
            with zipfile.ZipFile(path) as archive:
                self.assertEqual(archive.namelist(), ["esx01.csr", "esx02.csr", "manifest.txt"])
                self.assertEqual(archive.read("esx02.csr"), PEM.encode())
            with patch.object(folder, "read", side_effect=AssertionError("bulk ZIP read as certificate input")):
                self.assertEqual(vdir.read_issued(folder, [], ["zip"], 1048576, []), [])
        finally:
            folder.close()

    def test_stage_bulk_zip_for_email_uses_temporary_directory(self):
        rows = [{"host": host, "csr": PEM} for host in ("esx01", "esx02")]
        bundle = cert_request_bundle(rows, "vmware", "20261202-0830")
        module = NS(params={"action": "stage_bundle", "dest": self.tmp, "bundle": bundle, "ca_bundle": ""},
                    check_mode=False)
        with patch.object(vdir, "AnsibleModule", return_value=module), patch.object(vdir, "require_persistent") as check:
            with patch.object(module, "exit_json", side_effect=SystemExit, create=True) as result:
                with self.assertRaises(SystemExit):
                    vdir.main()
                result.assert_called_once_with(changed=True, bundle_path=os.path.join(self.tmp, bundle["filename"]),
                                               bundle_info="")
            check.assert_not_called()

    def test_refused_zip_keeps_individual_csrs_and_reports_info(self):
        rows = [{"host": host, "csr": _make_pki(host)["csr_pem"]} for host in ("esx01.example.mil", "esx02.example.mil")]
        bundle = cert_request_bundle(rows, "vmware", "20261202-0830")
        folder = vdir.open_folder(self.tmp)
        write = folder.write

        def refuse_zip(name, content):
            if name.endswith(".zip"):
                raise PermissionError("fixture ZIP refused")
            return write(name, content)

        module = NS(params={"action": "write", "dest": self.tmp, "bundle": bundle, "ca_bundle": "",
                            "auth": "negotiate", "encrypt": False, "port": 445, "timeout": 30,
                            "items": rows, "replace": False}, check_mode=False)
        with patch.object(vdir, "AnsibleModule", return_value=module), patch.object(vdir, "open_folder", return_value=folder), \
                patch.object(vdir, "require_persistent"), patch.object(folder, "write", side_effect=refuse_zip), \
                patch.object(module, "exit_json", side_effect=SystemExit, create=True) as result:
            with self.assertRaises(SystemExit):
                vdir.main()
        self.assertTrue(result.call_args.kwargs["changed"])
        self.assertEqual(result.call_args.kwargs["bundle_path"], "")
        self.assertIn("INFO SA-CERTREQ-04", result.call_args.kwargs["bundle_info"])
        for row in rows:
            self.assertEqual(Path(self.tmp, row["host"], row["host"] + ".csr").read_text(), row["csr"])

    def test_directory_layout_pending_and_path_traversal(self):
        pki = _make_pki("esx01.example.mil")
        folder = vdir.open_folder(self.tmp)
        try:
            # Check mode writes nothing
            dry = vdir.write_requests(
                folder,
                [{"host": "esx01.example.mil", "vcenter": "vc01.example.mil", "csr": pki["csr_pem"],
                  "old_expires": "2027-01-01", "old_sha256": "aa" * 32}],
                check_mode=True,
            )
            self.assertEqual(dry[0]["status"], "would write")
            self.assertFalse(os.path.exists(os.path.join(self.tmp, "esx01.example.mil")))

            # Live write creates <host>/<host>.csr + request.json
            res = vdir.write_requests(
                folder,
                [{"host": "esx01.example.mil", "vcenter": "vc01.example.mil", "kind": "esxi", "csr": pki["csr_pem"],
                  "old_expires": "2027-01-01", "old_sha256": "aa" * 32, "ritm": "RITM0012345", "aap_job_id": "42"}],
                check_mode=False,
            )
            self.assertEqual(res[0]["status"], "written")
            req_path = os.path.join(self.tmp, "esx01.example.mil", "request.json")
            csr_path = os.path.join(self.tmp, "esx01.example.mil", "esx01.example.mil.csr")
            self.assertTrue(os.path.isfile(req_path))
            self.assertTrue(os.path.isfile(csr_path))
            req = json.loads(open(req_path).read()) if False else None
            with open(req_path) as rf:
                req = json.load(rf)
            self.assertEqual(req["host"], "esx01.example.mil")
            self.assertEqual(req["vcenter"], "vc01.example.mil")
            self.assertEqual(req["ritm"], "RITM0012345")
            self.assertEqual(req["sans"], ["esx01.example.mil", "192.0.2.10"])
            self.assertEqual(len(req["csr_sha256"]), 64)
            self.assertEqual(len(req["public_key_sha256"]), 64)
            self.assertTrue(req["date"].endswith("Z"))

            # check_pending finds matching old cert, ignores replaced cert
            pend, by_id = vdir.check_pending(folder, [{"host": "esx01.example.mil", "id": "id1", "old_sha256": "aa" * 32}])
            self.assertIn("esx01.example.mil", pend)
            self.assertIn("id1", by_id)
            pend2, _ = vdir.check_pending(folder, [{"host": "esx01.example.mil", "id": "id1", "old_sha256": "bb" * 32}])
            self.assertEqual(pend2, {})

            # Path traversal refused
            for bad in ("../evil", "a/b", r"a\b", "..", ""):
                with self.assertRaises(vdir.DirFail) as ctx:
                    vdir.validate_host_segment(bad)
                self.assertEqual(ctx.exception.code, "SA-VMCERT-09")
        finally:
            folder.close()

    def test_verify_decisions_and_file_formats(self):
        pki = _make_pki("esx01.example.mil", sans=("esx01.example.mil", "192.0.2.10"))
        bundle_cas = [pki["root"]]
        folder = vdir.open_folder(self.tmp)
        try:
            vdir.write_requests(folder, [{"host": "esx01.example.mil", "vcenter": "vc01.example.mil", "csr": pki["csr_pem"]}])
            hdir = os.path.join(self.tmp, "esx01.example.mil")

            # 1. Missing issued cert -> SA-VMCERT-11
            r0 = vdir.read_issued(folder, [{"host": "esx01.example.mil"}], ["cer", "crt", "pem", "p7b", "zip"], 1048576, bundle_cas)[0]
            self.assertEqual((r0["status"], r0["code"]), ("waiting", "SA-VMCERT-11"))

            # 2. Wrong key -> SA-VMCERT-12
            wrong_pki = _make_pki("esx01.example.mil")
            with open(os.path.join(hdir, "wrong.cer"), "wb") as f:
                f.write(wrong_pki["leaf_der"])
            r_key = vdir.read_issued(folder, [{"host": "esx01.example.mil"}], ["cer", "crt", "pem", "p7b"], 1048576, bundle_cas)[0]
            self.assertEqual((r_key["status"], r_key["code"]), ("held", "SA-VMCERT-12"))
            os.unlink(os.path.join(hdir, "wrong.cer"))

            # 3. Valid DER .cer + separate PEM intermediate -> READY (no problems)
            with open(os.path.join(hdir, "issued.cer"), "wb") as f:
                f.write(pki["leaf_der"])
            with open(os.path.join(hdir, "ca.pem"), "w") as f:
                f.write(pki["int_pem"])
            r_der = vdir.read_issued(folder, [{"host": "esx01.example.mil"}], ["cer", "crt", "pem", "p7b"], 1048576, bundle_cas)[0]
            self.assertEqual((r_der["status"], r_der["problems"]), ("issued", []))
            self.assertEqual(len(r_der["chain"]), 2)
            self.assertTrue(r_der["chain"][1]["from_bundle"])
            os.unlink(os.path.join(hdir, "issued.cer"))
            os.unlink(os.path.join(hdir, "ca.pem"))

            # 4. DER .p7b bundle (leaf + inter) -> READY
            p7_der = pkcs7.serialize_certificates([pki["leaf"], pki["inter"]], serialization.Encoding.DER)
            with open(os.path.join(hdir, "bundle.p7b"), "wb") as f:
                f.write(p7_der)
            r_p7b = vdir.read_issued(folder, [{"host": "esx01.example.mil"}], ["cer", "crt", "pem", "p7b"], 1048576, bundle_cas)[0]
            self.assertEqual((r_p7b["status"], r_p7b["problems"]), ("issued", []))
            os.unlink(os.path.join(hdir, "bundle.p7b"))

            # 5. PEM .p7b -> READY
            p7_pem = pkcs7.serialize_certificates([pki["leaf"], pki["inter"]], serialization.Encoding.PEM)
            with open(os.path.join(hdir, "bundle_pem.p7b"), "wb") as f:
                f.write(p7_pem)
            r_p7p = vdir.read_issued(folder, [{"host": "esx01.example.mil"}], ["cer", "crt", "pem", "p7b"], 1048576, bundle_cas)[0]
            self.assertEqual((r_p7p["status"], r_p7p["problems"]), ("issued", []))
            os.unlink(os.path.join(hdir, "bundle_pem.p7b"))

            # 6. Zip containing PEM cert + chain -> READY
            with zipfile.ZipFile(os.path.join(hdir, "cert.zip"), "w") as z:
                z.writestr("esx01.crt", pki["leaf_pem"] + pki["int_pem"])
            r_zip = vdir.read_issued(folder, [{"host": "esx01.example.mil"}], ["cer", "crt", "pem", "p7b", "zip"], 1048576, bundle_cas)[0]
            self.assertEqual((r_zip["status"], r_zip["problems"]), ("issued", []))
        finally:
            folder.close()

        # Direct verify_cert_for_host failure modes:
        # SAN mismatch -> SA-VMCERT-13
        san_bad = vverify.verify_cert_for_host(pki["leaf"], "other.example.mil", extra_cas=[pki["inter"]], bundle_cas=bundle_cas)
        self.assertFalse(san_bad["ok"])
        self.assertEqual(san_bad["code"], "SA-VMCERT-13")

        # Expired cert -> SA-VMCERT-14
        exp_pki = _make_pki("esx01.example.mil", expired=True)
        exp_res = vverify.verify_cert_for_host(exp_pki["leaf"], "esx01.example.mil", extra_cas=[exp_pki["inter"]], bundle_cas=[exp_pki["root"]])
        self.assertEqual((exp_res["ok"], exp_res["code"]), (False, "SA-VMCERT-14"))

        # Short validity (< min_days) -> SA-VMCERT-14
        short_pki = _make_pki("esx01.example.mil", days=10)
        short_res = vverify.verify_cert_for_host(short_pki["leaf"], "esx01.example.mil", extra_cas=[short_pki["inter"]], bundle_cas=[short_pki["root"]], min_days=30)
        self.assertEqual((short_res["ok"], short_res["code"]), (False, "SA-VMCERT-14"))

        # Chain fail: missing chain -> SA-VMCERT-15
        miss_res = vverify.verify_cert_for_host(pki["leaf"], "esx01.example.mil", extra_cas=[], bundle_cas=bundle_cas)
        self.assertEqual((miss_res["ok"], miss_res["code"]), (False, "SA-VMCERT-15"))

        # Untrusted root -> SA-VMCERT-15
        rogue = _make_pki("esx01.example.mil")
        rogue_res = vverify.verify_cert_for_host(rogue["leaf"], "esx01.example.mil", extra_cas=[rogue["inter"], rogue["root"]], bundle_cas=bundle_cas)
        self.assertEqual((rogue_res["ok"], rogue_res["code"]), (False, "SA-VMCERT-15"))

        # Expired intermediate -> SA-VMCERT-15
        int_exp = _make_pki("esx01.example.mil", int_expired=True)
        ie_res = vverify.verify_cert_for_host(int_exp["leaf"], "esx01.example.mil", extra_cas=[int_exp["inter"]], bundle_cas=[int_exp["root"]])
        self.assertEqual((ie_res["ok"], ie_res["code"]), (False, "SA-VMCERT-15"))

    def test_smb_validation_and_mocked_smbclient(self):
        # Invalid UNC / URL parts / embedded credentials -> SA-VMCERT-09
        for bad in ("smb://fileserver.example.mil/share?q=1", "\\\\user@fileserver.example.mil\\share", "\\\\onlyserver", "\\\\fs\\sh\\bad*char"):
            with self.assertRaises(vdir.DirFail) as ctx:
                vdir.smb_path(bad)
            self.assertEqual(ctx.exception.code, "SA-VMCERT-09")
        self.assertEqual(vdir.smb_path("//fs.example.mil/pki/esxi"), ("fs.example.mil", "\\\\fs.example.mil\\pki\\esxi"))

        # Mock smbclient module
        store = {}
        dirs = {"\\\\fs.example.mil\\pki\\esxi"}

        class _File(object):
            def __init__(self, path, mode):
                self.path, self.mode, self.buf = path, mode, bytearray()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                if "w" in self.mode or "x" in self.mode:
                    store[self.path] = bytes(self.buf)

            def write(self, b):
                self.buf.extend(b)

            def read(self):
                if self.path not in store:
                    raise FileNotFoundError(2, "No such file", self.path)
                return store[self.path]

        def _makedirs(p, exist_ok=True, **kw):
            dirs.add(p)

        def _replace(src, dst, **kw):
            store[dst] = store.pop(src)

        def _listdir(p, **kw):
            prefix = p.rstrip("\\") + "\\"
            names = set()
            for k in list(store.keys()) + list(dirs):
                if k.startswith(prefix):
                    rest = k[len(prefix):]
                    if rest:
                        names.add(rest.split("\\", 1)[0])
            return sorted(names)

        fake_smb = NS(
            register_session=lambda *a, **kw: None,
            path=NS(isdir=lambda p, **kw: p in dirs),
            makedirs=_makedirs,
            open_file=lambda p, mode="rb", **kw: _File(p, mode),
            replace=_replace,
            remove=lambda p, **kw: store.pop(p, None),
            listdir=_listdir,
        )
        old_smb = sys.modules.get("smbclient")
        sys.modules["smbclient"] = fake_smb
        os.environ["SMB_SHARE_USERNAME"] = "svc@EXAMPLE.MIL"
        os.environ["SMB_SHARE_PASSWORD"] = "secret"
        try:
            pki = _make_pki("esx01.example.mil")
            f = vdir.open_folder("\\\\fs.example.mil\\pki\\esxi")
            try:
                res = vdir.write_requests(f, [{"host": "esx01.example.mil", "vcenter": "vc01.example.mil", "csr": pki["csr_pem"]}])
                self.assertEqual(res[0]["status"], "written")
                self.assertIn("\\\\fs.example.mil\\pki\\esxi\\esx01.example.mil\\esx01.example.mil.csr", store)
                self.assertIn("\\\\fs.example.mil\\pki\\esxi\\esx01.example.mil\\request.json", store)
                pend, _ = vdir.check_pending(f, [{"host": "esx01.example.mil"}])
                self.assertIn("esx01.example.mil", pend)
            finally:
                f.close()
        finally:
            os.environ.pop("SMB_SHARE_USERNAME", None)
            os.environ.pop("SMB_SHARE_PASSWORD", None)
            if old_smb is not None:
                sys.modules["smbclient"] = old_smb
            else:
                sys.modules.pop("smbclient", None)

    def test_check_access_local_and_smb(self):
        # Writable existing local dir -> ok, leaves no probe files
        f = vdir.open_folder(self.tmp)
        f.check_access(check_mode=False)
        self.assertEqual(os.listdir(self.tmp), [])

        # Missing leaf dir under writable parent -> ok, does NOT create the leaf dir
        leaf = os.path.join(self.tmp, "sub", "new-leaf")
        f2 = vdir.open_folder(leaf)
        f2.check_access(check_mode=False)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "sub")))

        # Path pointing to a regular file -> SA-VMCERT-09
        reg = os.path.join(self.tmp, "notadir")
        with open(reg, "w") as fh:
            fh.write("x")
        with self.assertRaises(vdir.DirFail) as ctx:
            vdir.open_folder(reg)
        self.assertEqual(ctx.exception.code, "SA-VMCERT-09")
        with self.assertRaises(vdir.DirFail) as ctx2:
            vdir.open_folder(os.path.join(reg, "child")).check_access(check_mode=False)
        self.assertEqual(ctx2.exception.code, "SA-VMCERT-09")

        # Read-only local directory -> SA-VMCERT-09
        ro = os.path.join(self.tmp, "readonly")
        os.makedirs(ro)
        os.chmod(ro, 0o555)
        try:
            with self.assertRaises(vdir.DirFail) as ctx3:
                vdir.open_folder(ro).check_access(check_mode=True)
            self.assertEqual(ctx3.exception.code, "SA-VMCERT-09")
            with self.assertRaises(vdir.DirFail) as ctx4:
                vdir.open_folder(ro).check_access(check_mode=False)
            self.assertEqual(ctx4.exception.code, "SA-VMCERT-09")
        finally:
            os.chmod(ro, 0o755)

        # Mocked SMB share: writable passes and cleans probe; read-only refuses with SA-VMCERT-09
        store = {}
        dirs = {"\\\\fs.example.mil\\pki\\esxi"}
        deny_write = [False]

        class _SmbF(object):
            def __init__(self, p, mode):
                if ("x" in mode or "w" in mode) and deny_write[0]:
                    raise PermissionError("STATUS_ACCESS_DENIED (0xc0000022)")
                self.p, self.mode, self.buf = p, mode, bytearray()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                if "x" in self.mode or "w" in self.mode:
                    store[self.p] = bytes(self.buf)

            def write(self, b):
                self.buf.extend(b)

        fake_smb = NS(
            register_session=lambda *a, **kw: None,
            path=NS(isdir=lambda p, **kw: p in dirs),
            open_file=lambda p, mode="rb", **kw: _SmbF(p, mode),
            remove=lambda p, **kw: store.pop(p, None),
            listdir=lambda p, **kw: [],
            mkdir=lambda p, **kw: dirs.add(p),
            rmdir=lambda p, **kw: dirs.remove(p),
            makedirs=lambda p, **kw: dirs.add(p),
            replace=lambda src, dest, **kw: store.update({dest: store.pop(src)}),
        )
        old_smb = sys.modules.get("smbclient")
        sys.modules["smbclient"] = fake_smb
        os.environ["SMB_SHARE_USERNAME"] = "svc@EXAMPLE.MIL"
        os.environ["SMB_SHARE_PASSWORD"] = "secret"
        try:
            sf = vdir.open_folder("\\\\fs.example.mil\\pki\\esxi")
            sf.check_access(check_mode=False)
            self.assertEqual(store, {})
            deny_write[0] = True
            with self.assertRaises(vdir.DirFail) as sctx:
                sf.check_access(check_mode=False)
            self.assertEqual(sctx.exception.code, "SA-VMCERT-09")
            sf.close()
        finally:
            os.environ.pop("SMB_SHARE_USERNAME", None)
            os.environ.pop("SMB_SHARE_PASSWORD", None)
            if old_smb is not None:
                sys.modules["smbclient"] = old_smb
            else:
                sys.modules.pop("smbclient", None)


class InstallTlsAndEmailTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sa-vmcert-tls-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _start_tls_server(self, cert_pem, key_obj):
        cert_file = os.path.join(self.tmp, "srv.crt")
        key_file = os.path.join(self.tmp, "srv.key")
        with open(cert_file, "w") as f:
            f.write(cert_pem)
        with open(key_file, "wb") as f:
            f.write(key_obj.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert_file, key_file)
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(5)
        port = srv.getsockname()[1]
        stop = threading.Event()

        def serve():
            srv.settimeout(0.2)
            while not stop.is_set():
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                try:
                    with ctx.wrap_socket(conn, server_side=True) as tls:
                        tls.recv(64)
                except Exception:
                    pass
                finally:
                    try:
                        conn.close()
                    except Exception:
                        pass

        t = threading.Thread(target=serve, daemon=True)
        t.start()
        return port, stop, srv

    def test_real_tls_handshake_and_conditional_maintenance_exit(self):
        pki = _make_pki("esx01.example.mil")
        bad_pki = _make_pki("esx01.example.mil")
        good_sha = hashlib.sha256(pki["leaf_der"]).hexdigest()

        class FakeInstallHost(object):
            def __init__(self, maint=True, overall="green"):
                self.name = "esx01.example.mil"
                self.runtime = NS(connectionState="connected", inMaintenanceMode=maint, powerState="poweredOn", inQuarantineMode=False)
                self.overallStatus = overall
                self.config = NS(certificate=None)
                self.exit_called = False
                self.cm = NS(
                    certificateInfo=NS(notAfter=None, issuer="", subject=""),
                    InstallServerCertificate=self._install,
                    NotifyAffectedServices=lambda: None,
                )
                self.configManager = NS(certificateManager=self.cm)

            def _install(self, cert):
                self.config.certificate = cert.encode("ascii")
                self.cm.certificateInfo = NS(notAfter=pki["leaf"].not_valid_after_utc.replace(tzinfo=None),
                                            issuer="CN=DoD ID CA-70 Test", subject="CN=esx01.example.mil")

            def ExitMaintenanceMode_Task(self, **kw):
                self.exit_called = True
                self.runtime.inMaintenanceMode = False
                return _Task("success")

        trusted = {
            hashlib.sha256(pki["root"].public_bytes(serialization.Encoding.DER)).hexdigest(),
            hashlib.sha256(pki["inter"].public_bytes(serialization.Encoding.DER)).hexdigest(),
        }
        # 1. Success: TLS matches + healthy -> exits maintenance mode
        port_ok, stop_ok, srv_ok = self._start_tls_server(pki["leaf_pem"], pki["leaf_key"])
        try:
            h = FakeInstallHost(maint=True)
            facts = NS(name="vc01.example.mil", error="", mode="custom", version="8.0.3", build="24322831",
                       hosts={"esx01.example.mil": h}, roots=trusted,
                       roots_error="", validate_certs=False, timeout=5,
                       si=NS(RetrieveContent=lambda: NS(
                           sessionManager=NS(currentSession=NS(key="session")),
                           authorizationManager=NS(HasPrivilegeOnEntity=lambda **kw: [True]))))
            item = {
                "key": "vc01|esxi|esx01.example.mil", "vcenter": "vc01.example.mil", "kind": "esxi", "name": "esx01.example.mil",
                "expected_pubkey_sha256": vverify.spki_sha256(pki["csr"]), "expected_sans": ["esx01.example.mil", "192.0.2.10"],
                "maintenance": "entered",
                "cert": vverify.describe_cert(pki["leaf"]),
                "chain": [vverify.describe_cert(pki["inter"]), vverify.describe_cert(pki["root"])],
            }
            p = vci.plan_one(item, facts, True, 5, verify_name=True, bundle_cas=[pki["root"]], tls_verify=True, host_port_num=port_ok, exit_maintenance=True)
            self.assertEqual(p["status"], "ready", p)
            out = vci.install_esxi(p, facts, 10, False, tls_verify=True, host_port_num=port_ok, exit_maintenance=True,
                                   host_tls_map={"esx01.example.mil": "127.0.0.1:%d" % port_ok})
            self.assertEqual(out["status"], "installed", out)
            self.assertTrue(h.exit_called)
            self.assertFalse(h.runtime.inMaintenanceMode)
            self.assertIn("TLS port %d (sha256 %s)" % (port_ok, good_sha), out["verified"])
        finally:
            stop_ok.set()
            srv_ok.close()

        # 2. Failure: TLS serves wrong cert -> SA-VMCERT-17 and does NOT exit maintenance mode
        port_bad, stop_bad, srv_bad = self._start_tls_server(bad_pki["leaf_pem"], bad_pki["leaf_key"])
        try:
            h = FakeInstallHost(maint=True)
            facts = NS(name="vc01.example.mil", error="", mode="custom", version="8.0.3", build="24322831",
                       hosts={"esx01.example.mil": h}, roots=trusted,
                       roots_error="", validate_certs=False, timeout=5,
                       si=NS(RetrieveContent=lambda: NS(
                           sessionManager=NS(currentSession=NS(key="session")),
                           authorizationManager=NS(HasPrivilegeOnEntity=lambda **kw: [True]))))
            item = {
                "key": "vc01|esxi|esx01.example.mil", "vcenter": "vc01.example.mil", "kind": "esxi", "name": "esx01.example.mil",
                "expected_pubkey_sha256": vverify.spki_sha256(pki["csr"]),
                "maintenance": "entered",
                "cert": vverify.describe_cert(pki["leaf"]),
                "chain": [vverify.describe_cert(pki["inter"]), vverify.describe_cert(pki["root"])],
            }
            p = vci.plan_one(item, facts, True, 5, verify_name=True, bundle_cas=[pki["root"]], tls_verify=True, host_port_num=port_bad, exit_maintenance=True)
            t = [0.0]
            out = vci.install_esxi(p, facts, 2, False, tls_verify=True, host_port_num=port_bad, exit_maintenance=True,
                                   sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0],
                                   host_tls_map={"esx01.example.mil": "127.0.0.1:%d" % port_bad})
            self.assertEqual((out["status"], out["code"]), ("failed", "SA-VMCERT-17"))
            self.assertFalse(h.exit_called)
            self.assertTrue(h.runtime.inMaintenanceMode)
        finally:
            stop_bad.set()
            srv_bad.close()

    def test_email_csr_via_mock_smtp(self):
        received = []
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(5)
        port = srv.getsockname()[1]
        stop = threading.Event()

        def smtp_loop():
            srv.settimeout(0.2)
            while not stop.is_set():
                try:
                    c, _ = srv.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                with c:
                    c.sendall(b"220 mock.example.mil ESMTP\r\n")
                    f = c.makefile("rwb", buffering=0)
                    in_data, buf = False, []
                    for raw in f:
                        if in_data:
                            if raw == b".\r\n":
                                received.append(b"".join(buf))
                                in_data = False
                                c.sendall(b"250 OK\r\n")
                            else:
                                buf.append(raw[1:] if raw.startswith(b"..") else raw)
                            continue
                        cmd = raw.decode("ascii", "replace").strip().upper()
                        if cmd.startswith(("EHLO", "HELO")):
                            c.sendall(b"250-mock\r\n250 OK\r\n")
                        elif cmd.startswith(("MAIL FROM:", "RCPT TO:")):
                            c.sendall(b"250 OK\r\n")
                        elif cmd in ("RSET", "NOOP"):                          # the probe resets after RCPT
                            c.sendall(b"250 OK\r\n")
                        elif cmd == "DATA":
                            in_data = True
                            buf = []
                            c.sendall(b"354 End with .\r\n")
                        elif cmd == "QUIT":
                            c.sendall(b"221 Bye\r\n")
                            break

        th = threading.Thread(target=smtp_loop, daemon=True)
        th.start()
        try:
            pki = _make_pki("esx01.example.mil")
            csr_file = os.path.join(self.tmp, "esx01.example.mil.csr")
            with open(csr_file, "w") as fh:
                fh.write(pki["csr_pem"])
            args = {
                "host": "127.0.0.1", "port": port, "security": "none",
                "sender": "aap-noreply@example.mil", "to": ["pki@example.mil"], "cc": [],
                "subject": "[AAP] VMware CSR request: 1 CSR(s)",
                "body": "Host: esx01.example.mil\nSubject: CN=esx01.example.mil\nSANs: esx01.example.mil, 192.0.2.10\n",
                "html": None, "images": [], "attachments": [{"path": csr_file, "filename": "esx01.example.mil.csr"}],
                "ca_path": None, "timeout": 5,
            }
            proc = subprocess.run(
                [sys.executable, os.path.join(REPO, "roles", "site_email", "library", "site_mail.py")],
                input=json.dumps({"ANSIBLE_MODULE_ARGS": args}),
                capture_output=True, text=True, check=True,
            )
            res = json.loads(proc.stdout)
            self.assertTrue(res["changed"])
            self.assertEqual(len(received), 1)
            msg = email.message_from_bytes(received[0])
            atts = [p.get_filename() for p in msg.walk() if p.get_filename()]
            self.assertEqual(atts, ["esx01.example.mil.csr"])

            # probe: true verifies relay without sending any email
            p_args = {
                "host": "127.0.0.1", "port": port, "security": "none",
                "sender": "aap-noreply@example.mil", "to": ["pki@example.mil"], "cc": [],
                "ca_path": None, "timeout": 5, "probe": True,
            }
            p_proc = subprocess.run(
                [sys.executable, os.path.join(REPO, "roles", "site_email", "library", "site_mail.py")],
                input=json.dumps({"ANSIBLE_MODULE_ARGS": p_args}),
                capture_output=True, text=True, check=True,
            )
            p_res = json.loads(p_proc.stdout)
            self.assertFalse(p_res["changed"])
            self.assertEqual(len(received), 1)  # no new email sent by probe

            # probe with starttls against plain relay fails cleanly
            p_tls = dict(p_args, security="starttls")
            p_proc2 = subprocess.run(
                [sys.executable, os.path.join(REPO, "roles", "site_email", "library", "site_mail.py")],
                input=json.dumps({"ANSIBLE_MODULE_ARGS": p_tls}),
                capture_output=True, text=True,
            )
            self.assertIn("does not offer STARTTLS", p_proc2.stdout)

            # probe with invalid recipient address fails cleanly
            p_bad = dict(p_args, to=["not-an-email"])
            p_proc3 = subprocess.run(
                [sys.executable, os.path.join(REPO, "roles", "site_email", "library", "site_mail.py")],
                input=json.dumps({"ANSIBLE_MODULE_ARGS": p_bad}),
                capture_output=True, text=True,
            )
            self.assertIn("invalid recipient address", p_proc3.stdout)
        finally:
            stop.set()
            srv.close()

        # probe against closed port fails cleanly
        p_closed = {
            "host": "127.0.0.1", "port": port, "security": "none",
            "sender": "aap-noreply@example.mil", "to": ["pki@example.mil"], "cc": [],
            "ca_path": None, "timeout": 2, "probe": True,
        }
        p_proc4 = subprocess.run(
            [sys.executable, os.path.join(REPO, "roles", "site_email", "library", "site_mail.py")],
            input=json.dumps({"ANSIBLE_MODULE_ARGS": p_closed}),
            capture_output=True, text=True,
        )
        self.assertIn("could not reach the mail relay", p_proc4.stdout)


class PlaybookValidationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sa-vmcert-pb-")
        self.inv = os.path.join(self.tmp, "inv.yml")
        with open(self.inv, "w") as f:
            f.write("all:\n  hosts:\n    localhost:\n      ansible_connection: local\n      ansible_python_interpreter: %s\n    otherhost:\n      ansible_connection: local\n" % sys.executable)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run_pb(self, pb, extra, limit=None, extra_env=None):
        cmd = ["ansible-playbook", "-i", self.inv, os.path.join(REPO, "playbooks", pb), "-e", json.dumps(extra)]
        if limit:
            cmd += ["--limit", limit]
        env = dict(os.environ, ANSIBLE_NOCOLOR="1", ANSIBLE_LOCALHOST_WARNING="False", ANSIBLE_DEPRECATION_WARNINGS="False")
        env.pop("SN_HOST", None)
        env.pop("VMWARE_HOST", None)
        if extra_env:
            env.update(extra_env)
        return subprocess.run(cmd, cwd=REPO, env=env, capture_output=True, text=True)

    def test_vmware_install_only_validates_exact_targets_for_directory(self):
        common = {"vmware_cert_install_search": True, "vmware_cert_only": "esx*"}
        snow = self._run_pb("vmware_cert_install_check.yml", dict(common, vmware_cert_install_source="servicenow"))
        output = snow.stdout + snow.stderr
        self.assertIn("read the certificates of vCenter and its ESXi hosts (ServiceNow)", output)
        self.assertNotIn("Use exact host names without wildcards", output)
        directory = self._run_pb("vmware_cert_install_check.yml", dict(common, vmware_cert_install_source="directory"))
        self.assertNotEqual(directory.returncode, 0)
        self.assertIn("Use exact host names without wildcards (esx*)", directory.stdout + directory.stderr)

    def test_mail_retries_once_with_only_individual_csrs_after_zip_refusal(self):
        root = Path(self.tmp)
        role = root / "roles/site_email/tasks"
        role.mkdir(parents=True)
        (role / "main.yml").write_text("""
- ansible.builtin.set_fact:
    attempts: "{{ attempts + [_report_attachments | map(attribute='filename') | list] }}"
- ansible.builtin.fail:
    msg: Relay refused the ZIP
  when: _report_attachments | selectattr('filename', 'match', '.*[.]zip$') | list | length > 0
- ansible.builtin.set_fact:
    _email_sent: {recipients: ["pki@example.mil"], refused: []}
""")
        for name in ("cert_request_email.yml", "cert_pending_update.yml"):
            (root / name).symlink_to(Path(REPO, "roles/vmware_vm/tasks", name))
        rows = [{"host": host, "status": "made", "csr": PEM} for host in ("esx01", "esx02")]
        bundle = cert_request_bundle(rows, "vmware", "20261202-0830")
        play = root / "mail.yml"
        play.write_text(yaml.safe_dump([{
            "hosts": "localhost", "gather_facts": False,
            "vars": {"attempts": [], "_cert_request_bundle": bundle, "_vcert_result": {"certs": rows},
                     "_vcr_email_group": {"certs": rows, "recipients": ["pki@example.mil"]},
                     "_vcr_email_errors": [], "_vcr_outputs_log": [], "_vcr_bundle_emailed": False,
                     "_vcr_force": False, "_vcr_maint_records": [], "_vcr_ritms": {}, "_vcr_dir_map": {}},
            "tasks": [{"ansible.builtin.include_tasks": "cert_request_email.yml"},
                      {"ansible.builtin.assert": {"that": [
                          "attempts == expected_attempts", "_vcr_email_errors == []", "not _vcr_bundle_emailed",
                          "_vcr_outputs_log[0].status == 'sent'"]}}],
        }]))
        csrs = ["esx01.csr", "esx02.csr"]
        proc = self._run_pb(str(play), {"expected_attempts": [csrs + [bundle["filename"]], csrs]}, extra_env={
            "ANSIBLE_ROLES_PATH": str(root / "roles"), "ANSIBLE_LIBRARY": str(Path(REPO, "roles/vmware_vm/library")),
            "ANSIBLE_LOCAL_TEMP": self.tmp, "ANSIBLE_REMOTE_TEMP": self.tmp,
        })
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("INFO SA-CERTREQ-06", proc.stdout)

    def test_request_and_install_coded_guards(self):
        # SA-VMCERT-01 / SA-LIMIT-01
        r0 = self._run_pb("vmware_cert_request.yml", {"vmware_cert_request_for": ["esx01.example.mil"]}, limit="otherhost")
        self.assertNotEqual(r0.returncode, 0)
        self.assertIn("SA-VMCERT-01", r0.stdout + r0.stderr)

        # SA-VMCERT-02: all outputs off
        r1 = self._run_pb("vmware_cert_request.yml", {
            "vmware_cert_request_for": ["esx01.example.mil"],
            "vmware_cert_request_servicenow": False,
            "vmware_cert_request_email": [],
            "vmware_cert_request_dir": "",
        })
        self.assertNotEqual(r1.returncode, 0)
        self.assertIn("SA-VMCERT-02", r1.stdout + r1.stderr)

        # SA-VMCERT-03: servicenow on, no SN_HOST
        r2 = self._run_pb("vmware_cert_request.yml", {"vmware_cert_request_for": ["esx01.example.mil"], "vmware_cert_request_servicenow": True})
        self.assertNotEqual(r2.returncode, 0)
        self.assertIn("SA-VMCERT-03", r2.stdout + r2.stderr)

        # SA-VMCERT-10: email on, no SMTP relay
        r3 = self._run_pb("vmware_cert_request.yml", {
            "vmware_cert_request_for": ["esx01.example.mil"],
            "vmware_cert_request_servicenow": False,
            "vmware_cert_request_email": ["pki@example.mil"],
            "report_email_smtp_host": "",
            "report_email_from": "",
        })
        self.assertNotEqual(r3.returncode, 0)
        self.assertIn("SA-VMCERT-10", r3.stdout + r3.stderr)

        # SA-VMCERT-18: invalid install source
        r4 = self._run_pb("vmware_cert_install_check.yml", {"vmware_cert_install_source": "bogus"})
        self.assertNotEqual(r4.returncode, 0)
        self.assertIn("SA-VMCERT-18", r4.stdout + r4.stderr)

    def test_preflight_outputs_fail_before_vcenter(self):
        # 1. Directory preflight: regular file instead of directory -> SA-VMCERT-09 before vCenter read
        bad_dir = os.path.join(self.tmp, "plainfile")
        with open(bad_dir, "w") as fh:
            fh.write("x")
        r_dir = self._run_pb("vmware_cert_request.yml", {
            "vmware_cert_request_for": ["esx01.example.mil"],
            "vmware_cert_request_servicenow": False,
            "vmware_cert_request_dir": bad_dir,
        })
        self.assertNotEqual(r_dir.returncode, 0)
        self.assertIn("SA-VMCERT-09", r_dir.stdout + r_dir.stderr)
        self.assertNotIn("read current certificates", r_dir.stdout)

        # 2. Email relay preflight: unreachable SMTP port -> SA-VMCERT-10 before vCenter read
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.bind(("127.0.0.1", 0))
        closed_port = s.getsockname()[1]
        s.close()
        r_mail = self._run_pb("vmware_cert_request.yml", {
            "vmware_cert_request_for": ["esx01.example.mil"],
            "vmware_cert_request_servicenow": False,
            "vmware_cert_request_email": ["pki@example.mil"],
            "report_email_smtp_host": "127.0.0.1",
            "report_email_smtp_port": closed_port,
            "report_email_security": "none",
            "report_email_from": "aap-noreply@example.mil",
        })
        self.assertNotEqual(r_mail.returncode, 0)
        self.assertIn("SA-VMCERT-10", r_mail.stdout + r_mail.stderr)
        self.assertNotIn("read current certificates", r_mail.stdout)

        # 3. ServiceNow catalog preflight: bad department suggests close name & fails before vCenter read;
        #    department by id (DIV_OPS1) passes preflight and moves on to vCenter read.
        s2 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s2.bind(("127.0.0.1", 0))
        sn_port = s2.getsockname()[1]
        s2.close()
        sn_log = os.path.join(self.tmp, "sn.jsonl")
        sn_env = dict(os.environ, SNMOCK_LOG=sn_log)
        sn_proc = subprocess.Popen(
            [sys.executable, os.path.join(REPO, "tests", "servicenow", "snmock.py"), str(sn_port)],
            env=sn_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            for _ in range(50):
                try:
                    with socket.create_connection(("127.0.0.1", sn_port), timeout=0.2):
                        break
                except OSError:
                    import time
                    time.sleep(0.1)
            sn_creds = {"SN_HOST": "http://127.0.0.1:%d" % sn_port, "SN_USERNAME": "api", "SN_PASSWORD": "goodpw"}
            r_bad = self._run_pb("vmware_cert_request.yml", {
                "vmware_cert_request_for": ["esx01.example.mil"],
                "cert_renew_catalog_item": "DoD PKI Certificate Request",
                "cert_renew_catalog_variables": {
                    "requested_for": "jdoe",
                    "contact_method": "email",
                    "department": "DIV_OPS",
                },
            }, extra_env=sn_creds)
            self.assertNotEqual(r_bad.returncode, 0)
            out_bad = r_bad.stdout + r_bad.stderr
            self.assertIn("SA-VMCERT-03", out_bad)
            self.assertIn("did you mean Cyber Operations Division (DIV_OPS1)", out_bad)
            self.assertNotIn("read current certificates", out_bad)

            # Now with exact cmn_department.id DIV_OPS1 -> preflight PASSES and proceeds to vCenter read
            r_ok = self._run_pb("vmware_cert_request.yml", {
                "vmware_cert_request_for": ["esx01.example.mil"],
                "cert_renew_catalog_item": "DoD PKI Certificate Request",
                "cert_renew_catalog_variables": {
                    "requested_for": "jdoe",
                    "contact_method": "email",
                    "department": "DIV_OPS1",
                },
            }, extra_env=sn_creds)
            out_ok = r_ok.stdout + r_ok.stderr
            self.assertNotIn("ServiceNow catalog preflight failed", out_ok)
            self.assertIn("read current certificates", out_ok)
        finally:
            sn_proc.terminate()
            sn_proc.wait(timeout=5)

    def test_no_limit_recap_has_only_localhost_and_limit_fails(self):
        """1.149.2: without a Limit, recap lists only localhost (no skipped inventory hosts); with a Limit excluding localhost, SA-VMCERT-01 / SA-LIMIT-01 fires."""
        r_nolim = self._run_pb("vmware_cert_request.yml", {
            "vmware_cert_request_for": ["esx01.example.mil"],
            "vmware_cert_request_servicenow": False,
            "vmware_cert_request_email": [],
            "vmware_cert_request_dir": "",
        })
        recap = r_nolim.stdout.split("PLAY RECAP", 1)[-1]
        self.assertIn("localhost", recap)
        self.assertNotIn("otherhost", recap)

        for pb in ("vmware_cert_request.yml", "vmware_cert_install_check.yml", "vmware_cert_install_approved.yml"):
            r_lim = self._run_pb(pb, {}, limit="otherhost")
            out = r_lim.stdout + r_lim.stderr
            self.assertNotEqual(r_lim.returncode, 0, out)
            self.assertIn("SA-VMCERT-01", out)
            self.assertIn("SA-LIMIT-01", out)

    def test_why_smb_fips_ntlm_hint_and_doc(self):
        """1.149.2: FIPS NTLM MD4 ('digital envelope routines' / 'unsupported') gives the exact Kerberos/FQDN hint in module and docs/VMWARE.md."""
        hint = (
            "FIPS blocked NTLM: use the server's FQDN in the path (not a short name) "
            "and user@REALM (capitals) in the Windows file share credential; keep auth negotiate"
        )
        for err in (
            ValueError("[digital envelope routines] unsupported"),
            ValueError("digital envelope routines: EVP_DigestInit_ex: unsupported"),
            ValueError("unsupported"),
            ValueError("unsupported hash type md4"),
        ):
            code, msg = vdir.why_smb("logging in to fs01", err, "negotiate", 445)
            self.assertEqual(code, "SA-VMCERT-09")
            self.assertIn(hint, msg, repr(err))

        # Unrelated 'unsupported' error must not claim FIPS blocked NTLM
        code2, msg2 = vdir.why_smb("logging in to fs01", ValueError("unsupported SMB dialect"), "negotiate", 445)
        self.assertEqual(code2, "SA-VMCERT-09")
        self.assertNotIn("FIPS blocked NTLM", msg2)

        with open(os.path.join(REPO, "docs", "VMWARE.md"), encoding="utf-8") as fh:
            doc = fh.read()
        row = next(line for line in doc.splitlines() if line.startswith("| `SA-VMCERT-09`"))
        self.assertIn(hint, row)


if __name__ == "__main__":
    unittest.main()
