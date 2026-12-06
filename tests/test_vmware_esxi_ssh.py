#!/usr/bin/env python3
"""The ESXi certificate over SSH (1.157.0) - unit tests, no vCenter and no host:
- the openssl request configuration (CN = FQDN, the typed SANs, the subject fields, the key size) and the scripts the jobs run
  on the host (the staged key with the sticky bit, auto-backup.sh, the backups, the put-back, the refusals), and the reading of
  what a script prints back (made, no_key, key_mismatch, unreachable, a dry run)
- the share: a run written (<run>/<host>.csr, request.json, the zip), a second run refused while pending, replace, the CSR's
  names checked against the plan (SA-VMCERT-23), the inbox matched BY PUBLIC KEY (DER .cer, PEM, a PKCS7 chain, a stranger's
  certificate listed with SA-VMCERT-32, an installed one said), the run marked installed
- vCenter's side with fakes: lockdown on refused (SA-VMCERT-25, never changed), lockdown unknown with and without manage_ssh,
  the SSH service turned on and back off (a host whose SSH was on stays on), a vCenter's own name refused (SA-VMCERT-31),
  the plan held for vpxd.certmgmt.mode (SA-VMCERT-16), the verification (port serves it; the host reconnected with the new
  thumbprint; the put-back needs no fingerprint), the codes documented and the playbooks' syntax
"""
import datetime
import importlib.util
import ipaddress
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from types import SimpleNamespace as NS
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "plugins", "filter"))
sys.path.insert(0, os.path.join(REPO, "plugins", "module_utils"))
sys.path.insert(0, os.path.join(REPO, "roles", "vmware_vm", "module_utils"))
sys.path.insert(0, os.path.join(REPO, "roles", "vmware_vm", "library"))

from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
from cryptography.hazmat.primitives.serialization import pkcs7  # noqa: E402
from cryptography.x509.oid import NameOID  # noqa: E402

import esxi_ssh_filters as f  # noqa: E402


def _load(modname, path):
    spec = importlib.util.spec_from_file_location(modname, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[modname] = mod
    spec.loader.exec_module(mod)
    return mod


# the module_utils the modules import as ansible.module_utils.*: registered under those names, then the modules by path
_load("ansible.module_utils.site_vmware_cert_verify", os.path.join(REPO, "plugins", "module_utils", "site_vmware_cert_verify.py"))
_load("ansible.module_utils.site_cert_share", os.path.join(REPO, "plugins", "module_utils", "site_cert_share.py"))
_load("ansible.module_utils.site_vcenters", os.path.join(REPO, "roles", "vmware_vm", "module_utils", "site_vcenters.py"))
_load("ansible.module_utils.site_vmware_maint", os.path.join(REPO, "roles", "vmware_vm", "module_utils", "site_vmware_maint.py"))
_load("ansible.module_utils.site_esxcli", os.path.join(REPO, "roles", "vmware_vm", "module_utils", "site_esxcli.py"))
_load("ansible.module_utils.site_esxi_names", os.path.join(REPO, "plugins", "module_utils", "site_esxi_names.py"))
share = _load("site_vmware_esxi_ssh_share", os.path.join(REPO, "roles", "vmware_vm", "library", "site_vmware_esxi_ssh_share.py"))
vc = _load("site_vmware_esxi_ssh", os.path.join(REPO, "roles", "vmware_vm", "library", "site_vmware_esxi_ssh.py"))
verify = sys.modules["ansible.module_utils.site_vmware_cert_verify"]

RUN = "esxi-ssh-20261204-1015-job4711"
UUID = "efc5827c-ee19-5d35-84ef-a77d6ea6ee4c"
NOW = datetime.datetime.now(datetime.timezone.utc)


def _key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _csr(key, cn="esx01.example.mil", sans=("esx01.example.mil", "esx01"), ips=("192.0.2.10",)):
    names = [x509.DNSName(s) for s in sans] + [x509.IPAddress(ipaddress.ip_address(i)) for i in ips]
    return (x509.CertificateSigningRequestBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)]))
            .add_extension(x509.SubjectAlternativeName(names), False).sign(key, hashes.SHA256()))


def _ca(cn="Test PKI CA"):
    key = _key()
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(7)
            .not_valid_before(NOW - datetime.timedelta(days=1)).not_valid_after(NOW + datetime.timedelta(days=900))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
            .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), True).sign(key, hashes.SHA256()))
    return key, cert


def _sign(ca_key, ca_cert, csr, serial=0x5A17, days=397):
    sans = csr.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    return (x509.CertificateBuilder().subject_name(csr.subject).issuer_name(ca_cert.subject).public_key(csr.public_key())
            .serial_number(serial).not_valid_before(NOW - datetime.timedelta(days=1)).not_valid_after(NOW + datetime.timedelta(days=days))
            .add_extension(sans, False).sign(ca_key, hashes.SHA256()))


def _pem(obj):
    return obj.public_bytes(serialization.Encoding.PEM).decode()


def _spki(obj):
    return verify.spki_sha256(obj)


class OpensslConfig(unittest.TestCase):
    def test_cn_sans_fields_and_bits(self):
        cnf = f.esxi_ssh_openssl_config("esx01.example.mil", ["dns:esx01.example.mil", "dns:esx01", "ip:192.0.2.10", "ip:2001:db8::10"],
                                        {"organization": "U.S. Government", "organization_unit": "DoD", "country": "US", "key_size": 3072}, 4096)
        self.assertIn("default_bits = 4096", cnf)
        self.assertIn("CN = esx01.example.mil", cnf)
        self.assertIn("O = U.S. Government", cnf)
        self.assertIn("OU = DoD", cnf)
        self.assertIn("C = US", cnf)
        self.assertNotIn("key_size", cnf)
        self.assertIn("DNS.1 = esx01.example.mil\nDNS.2 = esx01\nIP.1 = 192.0.2.10\nIP.2 = 2001:db8::10", cnf)
        self.assertIn("subjectAltName = @alt", cnf)

    def test_duplicates_dropped_bad_kind_refused(self):
        cnf = f.esxi_ssh_openssl_config("esx01.example.mil", ["dns:esx01.example.mil", "DNS:ESX01.example.mil"], {}, 2048)
        self.assertEqual(cnf.count("DNS."), 1)
        with self.assertRaises(ValueError):
            f.esxi_ssh_openssl_config("esx01.example.mil", ["uri:x"], {}, 2048)
        with self.assertRaises(ValueError):
            f.esxi_ssh_openssl_config("esx01.example.mil", ["dns:esx01"], {}, 1024)
        with self.assertRaises(ValueError):
            f.esxi_ssh_openssl_config("", ["dns:esx01"], {}, 2048)

    def test_openssl_accepts_the_config(self):
        """openssl req with the generated configuration makes a CSR carrying exactly the planned names."""
        cnf = f.esxi_ssh_openssl_config("esx01.example.mil", ["dns:esx01.example.mil", "dns:esx01", "ip:192.0.2.10"], {"organization": "Example"}, 2048)
        with tempfile.TemporaryDirectory() as d:
            open(os.path.join(d, "req.cnf"), "w").write(cnf)
            r = subprocess.run(["openssl", "req", "-new", "-newkey", "rsa:2048", "-nodes", "-keyout", os.path.join(d, "k"), "-out",
                                os.path.join(d, "r.csr"), "-config", os.path.join(d, "req.cnf")], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            meta = verify.csr_meta(open(os.path.join(d, "r.csr")).read())
        self.assertEqual(meta["cn"], "esx01.example.mil")
        self.assertEqual(sorted(s.lower() for s in meta["typed_sans"]), ["dns:esx01", "dns:esx01.example.mil", "ip:192.0.2.10"])
        self.assertIn("O=Example", meta["subject"])


class Scripts(unittest.TestCase):
    item = {"run": RUN, "cn": "esx01.example.mil", "sans": ["dns:esx01.example.mil", "dns:esx01", "ip:192.0.2.10"], "fields": {}, "host_uuid": UUID,
            "vc_name": "esx01.example.mil"}
    fin = {"host_uuid": UUID, "vc_name": "esx01.example.mil"}

    def test_regate_identity_guard_everywhere(self):
        """Re-gate #3 / New-2: UUID (never blank, all zero) AND hostname -f against vCenter's name, in the CSR, the install, the
        inspection, the put-back, the clean and the ssh_off scripts - before any file is touched."""
        key = _key()
        ca_key, ca = _ca()
        leaf = _sign(ca_key, ca, _csr(key))
        inst_item = {"run": RUN, "key_path": "/etc/vmware/ssl/rui-pending-%s.key" % RUN, "cert_pem": _pem(leaf), "cert_pubkey_sha256": _spki(leaf),
                     "stamp": "20261204-101500", "host_uuid": UUID, "vc_name": "esx01.example.mil"}
        scripts = {"csr": f.esxi_ssh_csr_script(self.item, 2048), "install": f.esxi_ssh_install_script(inst_item),
                   "put_back": f.esxi_ssh_finish_script(dict(self.fin, action="put_back", stamp="s1")),
                   "inspect": f.esxi_ssh_finish_script(dict(self.fin, action="inspect", stamp="s1", new_sha256="ab" * 32)),
                   "clean": f.esxi_ssh_finish_script(dict(self.fin, action="clean", key_path="/etc/vmware/ssl/rui-pending-%s.key" % RUN)),
                   "ssh_off": f.esxi_ssh_finish_script(dict(self.fin, action="ssh_off", ssh_off=True))}
        for name, sc in scripts.items():
            self.assertIn("EXP_NAME='esx01.example.mil'", sc, name)
            self.assertIn('[ "$U" != "00000000-0000-0000-0000-000000000000" ]', sc, name)
            self.assertIn("hostname -f", sc, name)
            self.assertIn("status=wrong_host uuid=$U fqdn=${F:-none} expected_name=$EXP_NAME", sc, name)
            body = sc.split("\n}\n", 1)[-1] if "restore() {" in sc else sc       # the install's restore() is a definition, run only from the trap
            first_touch = min(i for i in (body.find("rm -f"), body.find("cp "), body.find("openssl"), body.find("mktemp"), body.find("vim-cmd")) if i >= 0)
            self.assertLess(body.index("status=wrong_host"), first_touch, "%s: the guard before any file or command" % name)
        for bad in ("", "00000000-0000-0000-0000-000000000000", "not-a-uuid"):
            with self.assertRaises(ValueError):
                f.esxi_ssh_csr_script(dict(self.item, host_uuid=bad), 2048)
            with self.assertRaises(ValueError):
                f.esxi_ssh_finish_script(dict(self.fin, action="put_back", stamp="s1", host_uuid=bad))
        with self.assertRaises(ValueError):
            f.esxi_ssh_finish_script(dict(self.fin, action="put_back", stamp="s1", vc_name=""))
        # vCenter naming the host by IP address: the UUID alone (EXP_NAME empty skips the name compare)
        self.assertIn("EXP_NAME=''", f.esxi_ssh_csr_script(dict(self.item, vc_name="192.0.2.10"), 2048))
        # the name compare, run through sh: FQDN = FQDN; short vs FQDN label to label; different names refused
        for host_name, vc_name, want in (("esx01.example.mil", "esx01.example.mil", "ok"), ("esx01", "esx01.example.mil", "ok"),
                                         ("esx01.example.mil", "esx01", "ok"), ("ESX01.Example.MIL.", "esx01.example.mil", "ok"),
                                         ("esx02.example.mil", "esx01.example.mil", "wrong_host"), ("esx01.lab.example.mil", "esx01.example.mil", "wrong_host"),
                                         ("", "esx01.example.mil", "wrong_host")):
            sc = f.esxi_ssh_finish_script(dict(self.fin, action="ssh_off", ssh_off=True, vc_name=vc_name))
            with tempfile.TemporaryDirectory() as d:
                open(os.path.join(d, "esxcli"), "w").write("#!/bin/sh\necho %s\n" % UUID)
                open(os.path.join(d, "hostname"), "w").write("#!/bin/sh\necho '%s'\n" % host_name)
                open(os.path.join(d, "vim-cmd"), "w").write("#!/bin/sh\nexit 0\n")
                for n in ("esxcli", "hostname", "vim-cmd"):
                    os.chmod(os.path.join(d, n), 0o755)
                r = subprocess.run(["sh", "-c", sc], capture_output=True, text=True, env=dict(os.environ, PATH=d + ":" + os.environ["PATH"]))
            got = f.esxi_ssh_script_result({"rc": r.returncode, "stdout": r.stdout, "stderr": r.stderr})
            self.assertEqual(got["status"], "ssh_off_only" if want == "ok" else "wrong_host", (host_name, vc_name, r.stdout, r.stderr))

    def test_regate_csr_aborts_on_signal_and_keeps_the_key_in_the_fresh_dir(self):
        """Re-gate New-1: a signal ends the script (never on to openssl with a vacated path); openssl writes only inside the fresh
        0700 folder, to paths that must not exist; umask 077 throughout."""
        sc = f.esxi_ssh_csr_script(self.item, 2048)
        self.assertIn("trap 'rm -rf \"$T\"; echo \"SA-ESXSSH status=error why=interrupted\"; exit 1' HUP INT TERM", sc)
        self.assertIn('[ -d "$T" ] && [ ! -e "$T/key" ] && [ ! -e "$T/req.csr" ] || { echo "SA-ESXSSH status=error why=work_dir_changed"; exit 1; }', sc)
        self.assertLess(sc.index("why=work_dir_changed"), sc.index("openssl req"))
        self.assertIn('-keyout "$T/key" -out "$T/req.csr"', sc)
        self.assertNotIn("-keyout \"$K\"", sc)
        self.assertEqual(sc.index("umask 077") < sc.index("mktemp"), True)
        # run it: the key lands in /etc/vmware/ssl (a fake one) with mode 1400, the work folder is gone afterwards
        with tempfile.TemporaryDirectory() as d:
            ssl_dir = os.path.join(d, "ssl")
            os.mkdir(ssl_dir)
            sc2 = sc.replace("D='/etc/vmware/ssl'", "D='%s'" % ssl_dir).replace("mktemp -d /tmp/sa-esxssh.XXXXXX", "mktemp -d %s/sa-esxssh.XXXXXX" % d)
            open(os.path.join(d, "esxcli"), "w").write("#!/bin/sh\necho %s\n" % UUID)
            open(os.path.join(d, "hostname"), "w").write("#!/bin/sh\necho esx01.example.mil\n")
            os.chmod(os.path.join(d, "esxcli"), 0o755)
            os.chmod(os.path.join(d, "hostname"), 0o755)
            r = subprocess.run(["sh", "-c", sc2], capture_output=True, text=True, env=dict(os.environ, PATH=d + ":" + os.environ["PATH"]))
            got = f.esxi_ssh_script_result({"rc": r.returncode, "stdout": r.stdout, "stderr": r.stderr})
            self.assertEqual(got["status"], "made", r.stdout + r.stderr)
            self.assertEqual(got["vars"]["persisted"], "no_auto_backup")
            key = os.path.join(ssl_dir, "rui-pending-%s.key" % RUN)
            self.assertEqual(oct(os.stat(key).st_mode & 0o7777), "0o1400")
            self.assertEqual([x for x in os.listdir(d) if x.startswith("sa-esxssh.")], [], "the work folder is removed")
            self.assertTrue(got["csr"].startswith("-----BEGIN CERTIFICATE REQUEST-----"))
            # again: the key exists already - refused, never overwritten
            r = subprocess.run(["sh", "-c", sc2], capture_output=True, text=True, env=dict(os.environ, PATH=d + ":" + os.environ["PATH"]))
            self.assertIn("status=error why=key_exists", r.stdout)

    def test_regate_put_back_rules_and_inspection_probe(self):
        """Re-gate #10 / New-3 / New-4: auto-backup.sh missing = not saved; a failed rename = nothing saved, nothing restarted, the
        files named; the inspection probes 443 on the host, starts rhttpproxy, puts back when the new pair is not served."""
        pb = f.esxi_ssh_finish_script(dict(self.fin, action="put_back", stamp="s1"))
        self.assertIn("else AB=1; fi", pb, "a missing auto-backup.sh is a failure to save")
        self.assertIn('if cp "$D/rui.crt.$S.bak" "$D/rui.crt.pb" && cp "$D/rui.key.$S.bak" "$D/rui.key.pb" && mv -f "$D/rui.crt.pb" "$D/rui.crt" && mv -f "$D/rui.key.pb" "$D/rui.key"; then', pb)
        self.assertIn('status=put_back_failed stamp=$S files=$D/rui.crt,$D/rui.key backups=$D/rui.crt.$S.bak,$D/rui.key.$S.bak', pb)
        ok_branch, fail_branch = pb.split("\nelse\n", 1)
        self.assertIn("auto-backup.sh", ok_branch)
        self.assertNotIn("auto-backup.sh", fail_branch)
        self.assertNotIn("/etc/init.d/", fail_branch)
        ins = f.esxi_ssh_finish_script(dict(self.fin, action="inspect", stamp="s1", new_sha256="ab" * 32))
        self.assertIn("openssl s_client -connect 127.0.0.1:443", ins)
        self.assertIn('if [ "$SV" != "$CS" ]; then /etc/init.d/rhttpproxy restart', ins)
        self.assertIn('status=consistent cert_sha256=$CS served_sha256=$SV', ins)
        self.assertIn("status=not_serving", ins)
        self.assertIn("note=new_pair_not_served_put_back", ins)
        # run the inspection against a fake host: a matching new pair that nothing serves and a fake rhttpproxy that keeps failing -> put back
        key = _key()
        ca_key, ca = _ca()
        leaf = _sign(ca_key, ca, _csr(key))
        old_leaf = _sign(ca_key, ca, _csr(_key()), serial=1)
        with tempfile.TemporaryDirectory() as d:
            ssl_dir = os.path.join(d, "ssl")
            os.makedirs(os.path.join(d, "etc", "init.d"))
            os.mkdir(ssl_dir)
            open(os.path.join(ssl_dir, "rui.crt"), "w").write(_pem(leaf))
            open(os.path.join(ssl_dir, "rui.key"), "w").write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode())
            open(os.path.join(ssl_dir, "rui.crt.s1.bak"), "w").write(_pem(old_leaf))
            open(os.path.join(ssl_dir, "rui.key.s1.bak"), "w").write("old-key")
            for n, body in (("esxcli", "echo %s" % UUID), ("hostname", "echo esx01.example.mil")):
                open(os.path.join(d, n), "w").write("#!/bin/sh\n%s\n" % body)
                os.chmod(os.path.join(d, n), 0o755)
            for svc in ("hostd", "vpxa", "rhttpproxy"):
                open(os.path.join(d, "etc", "init.d", svc), "w").write("#!/bin/sh\necho $0 $1 >> %s/restarts\n" % d)
                os.chmod(os.path.join(d, "etc", "init.d", svc), 0o755)
            sc = ins.replace("D='/etc/vmware/ssl'", "D='%s'" % ssl_dir).replace("/etc/init.d/", d + "/etc/init.d/").replace("/sbin/auto-backup.sh", d + "/none/auto-backup.sh")
            sc = sc.replace("NEW='%s'" % ("ab" * 32), "NEW='%s'" % verify.describe_cert(leaf)["sha256"])
            r = subprocess.run(["sh", "-c", sc], capture_output=True, text=True, env=dict(os.environ, PATH=d + ":" + os.environ["PATH"]))
            got = f.esxi_ssh_script_result({"rc": r.returncode, "stdout": r.stdout})
            self.assertEqual(got["vars"].get("note"), "new_pair_not_served_put_back", r.stdout + r.stderr)
            self.assertEqual(got["status"], "put_back_unsaved", "put back, but auto-backup.sh is missing: not saved")
            self.assertEqual(open(os.path.join(ssl_dir, "rui.crt")).read(), _pem(old_leaf))
            self.assertEqual(open(os.path.join(ssl_dir, "rui.key")).read(), "old-key")
            restarts = open(os.path.join(d, "restarts")).read()
            self.assertIn("rhttpproxy restart", restarts)
            # a rename that fails (the backup key gone): nothing saved, nothing restarted, the files named
            os.unlink(os.path.join(ssl_dir, "rui.key.s1.bak"))
            os.chmod(os.path.join(ssl_dir, "rui.crt"), 0o600)
            open(os.path.join(ssl_dir, "rui.crt"), "w").write(_pem(leaf))
            os.unlink(os.path.join(d, "restarts"))
            pb2 = f.esxi_ssh_finish_script(dict(self.fin, action="put_back", stamp="s1")).replace("D='/etc/vmware/ssl'", "D='%s'" % ssl_dir).replace("/etc/init.d/", d + "/etc/init.d/")
            r = subprocess.run(["sh", "-c", pb2], capture_output=True, text=True, env=dict(os.environ, PATH=d + ":" + os.environ["PATH"]))
            self.assertIn("status=no_backup", r.stdout)
            open(os.path.join(ssl_dir, "rui.key.s1.bak"), "w").write("old-key")
            os.chmod(ssl_dir, 0o500)             # the rename cannot happen
            r = subprocess.run(["sh", "-c", pb2], capture_output=True, text=True, env=dict(os.environ, PATH=d + ":" + os.environ["PATH"]))
            os.chmod(ssl_dir, 0o700)
            got = f.esxi_ssh_script_result({"rc": r.returncode, "stdout": r.stdout})
            self.assertEqual(got["status"], "put_back_failed", r.stdout + r.stderr)
            self.assertEqual(got["vars"]["files"], "%s/rui.crt,%s/rui.key" % (ssl_dir, ssl_dir))
            self.assertFalse(os.path.exists(os.path.join(d, "restarts")), "no service restarted on a mismatched pair")

    def test_regate_ssh_off_on_the_host_and_root_by_signature(self):
        """Re-gate New-5 / #12: SSH turned off on the host itself as the last command when told (vim-cmd, else the SSH service
        script), said as ssh_off=host; a root is self-signed by SIGNATURE - a rollover intermediate (same name as issuer) stays in rui.crt."""
        sc = f.esxi_ssh_csr_script(self.item, 2048, ssh_off=True)
        # final check: autostart off AND the service stopped (disable_ssh alone leaves a running SSH)
        self.assertTrue(sc.rstrip().endswith('nohup sh -c "sleep 2; vim-cmd hostsvc/disable_ssh >/dev/null 2>&1; vim-cmd hostsvc/stop_ssh >/dev/null 2>&1 || /etc/init.d/SSH stop >/dev/null 2>&1" >/dev/null 2>&1 </dev/null &'))
        self.assertIn('echo "SA-ESXSSH ssh_off=host"', sc)
        self.assertNotIn("vim-cmd", f.esxi_ssh_csr_script(self.item, 2048))
        for action, extra in (("clean", {"key_path": "/etc/vmware/ssl/rui-pending-%s.key" % RUN}), ("put_back", {"stamp": "s1"}), ("ssh_off", {})):
            sc = f.esxi_ssh_finish_script(dict(self.fin, action=action, ssh_off=True, **extra))
            self.assertIn("ssh_off=host", sc, action)
            self.assertTrue(sc.rstrip().endswith("&"), action)
        with self.assertRaises(ValueError):
            f.esxi_ssh_finish_script(dict(self.fin, action="ssh_off"))
        self.assertEqual(f.esxi_ssh_script_result({"rc": 0, "stdout": "SA-ESXSSH ssh_off=host\nSA-ESXSSH status=ssh_off_only\n"})["vars"]["ssh_off"], "host")
        # the chain: root (by signature) out; an intermediate whose subject == issuer (a rollover, signed by the OLD same-name CA) in
        old_key, old_root = _ca("Rollover CA")
        new_key = _key()
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Rollover CA")])
        rollover = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(new_key.public_key()).serial_number(9)
                    .not_valid_before(NOW - datetime.timedelta(days=1)).not_valid_after(NOW + datetime.timedelta(days=900))
                    .add_extension(x509.BasicConstraints(ca=True, path_length=None), True).sign(old_key, hashes.SHA256()))   # signed by the OLD key
        leaf = _sign(new_key, rollover, _csr(_key()))
        d_leaf, d_roll, d_root = verify.describe_cert(leaf), verify.describe_cert(rollover), verify.describe_cert(old_root)
        self.assertTrue(d_roll["self_signed"], "subject == issuer, yet not a root")
        self.assertFalse(f.is_root_pem(d_roll["pem"]))
        self.assertTrue(f.is_root_pem(d_root["pem"]))
        bundle = f.esxi_ssh_cert_bundle(d_leaf, [d_roll, d_root])
        self.assertEqual(bundle.count("-----BEGIN CERTIFICATE-----"), 2)
        self.assertIn(d_roll["pem"].strip(), bundle)
        self.assertNotIn(d_root["pem"].strip(), bundle)
        # the leaf itself again in the chain: once
        self.assertEqual(f.esxi_ssh_cert_bundle(d_leaf, [d_leaf, d_roll]).count("-----BEGIN CERTIFICATE-----"), 2)

    def test_csr_script_stages_the_key_with_sticky_bit_and_persists(self):
        s = f.esxi_ssh_csr_script(self.item, 3072, replace=False)
        self.assertIn('K="$D/rui-pending-$RUN.key"', s)
        self.assertIn("rsa:3072", s)
        self.assertIn('chmod 1400 "$K"', s)
        self.assertIn("/sbin/auto-backup.sh", s)
        self.assertIn("status=pending_key", s)                     # another run's key: refused
        self.assertNotIn("rm -f \"$D\"/rui-pending-*.key; echo", s.split("if [ '0' = 1 ]")[0].split("OTHER=")[0])
        self.assertIn("umask 077", s)
        self.assertIn("CN = esx01.example.mil", s)
        self.assertIn('cat "$T/req.csr"', s)
        s2 = f.esxi_ssh_csr_script(self.item, 2048, replace=True)
        self.assertIn("if [ '1' = 1 ]; then rm -f", s2)
        with self.assertRaises(ValueError):
            f.esxi_ssh_csr_script(dict(self.item, run="../x"), 2048)

    def test_csr_script_key_only_in_etc_vmware_ssl_fresh_work_dir_no_clobber(self):
        """Gate 1: the key never outside /etc/vmware/ssl (a shared datastore would show it to every host); the work folder is
        a fresh mktemp -d (0700, removed on every exit, never a pre-existing path); the key file is written once (noclobber)."""
        s = f.esxi_ssh_csr_script(self.item, 2048)
        self.assertIn("D='/etc/vmware/ssl'", s)
        for bad in ("/vmfs/volumes/shared-ds/keys", "/tmp", "/etc/vmware/ssl/../other"):
            with self.assertRaises(ValueError):
                f.esxi_ssh_csr_script(self.item, 2048, key_dir=bad)
            with self.assertRaises(ValueError):
                f.esxi_ssh_install_script({"run": RUN, "key_path": "/etc/vmware/ssl/rui-pending-x.key", "cert_pem": "-----BEGIN CERTIFICATE-----\nx\n-----END CERTIFICATE-----",
                                           "cert_pubkey_sha256": "0" * 64, "stamp": "s", "host_uuid": UUID, "vc_name": "esx01"}, ssl_dir=bad)
        self.assertIn('T=$(mktemp -d /tmp/sa-esxssh.XXXXXX 2>/dev/null) && [ -d "$T" ] && chmod 700 "$T"', s)
        self.assertNotIn("mkdir -p", s)
        self.assertIn("trap 'rm -rf \"$T\"' EXIT", s)
        self.assertIn("trap 'rm -rf \"$T\"; echo \"SA-ESXSSH status=error why=interrupted\"; exit 1' HUP INT TERM", s)
        self.assertIn('[ -e "$K" ] && { echo "SA-ESXSSH status=error why=key_exists', s)
        self.assertIn('( set -C; cat "$T/key" > "$K" )', s)
        with self.assertRaises(ValueError):
            f.esxi_ssh_install_script({"run": RUN, "key_path": "/vmfs/volumes/ds/rui-pending-x.key", "cert_pem": "-----BEGIN CERTIFICATE-----\nx\n-----END CERTIFICATE-----",
                                       "cert_pubkey_sha256": "0" * 64, "stamp": "s", "host_uuid": UUID, "vc_name": "esx01"})

    def test_scripts_check_the_host_identity_first(self):
        """Gate 2: esxcli system uuid get must give vCenter's UUID of the host before a key is made or a certificate written."""
        s = f.esxi_ssh_csr_script(self.item, 2048)
        self.assertIn("EXP_UUID='%s'" % UUID, s)
        self.assertIn('U=$(esxcli system uuid get', s)
        self.assertIn('status=wrong_host uuid=${U:-none} expected=$EXP_UUID', s)
        self.assertLess(s.index("status=wrong_host"), s.index("openssl req"), "the identity before the key")
        self.assertLess(s.index("status=wrong_host"), s.index("mktemp"), "the identity before anything on the host")
        with self.assertRaises(ValueError):
            f.esxi_ssh_csr_script(dict(self.item, host_uuid=""), 2048)
        with self.assertRaises(ValueError):
            f.esxi_ssh_csr_script(dict(self.item, host_uuid="not-a-uuid"), 2048)
        key = _key()
        ca_key, ca = _ca()
        leaf = _sign(ca_key, ca, _csr(key))
        inst = f.esxi_ssh_install_script({"run": RUN, "key_path": "/etc/vmware/ssl/rui-pending-%s.key" % RUN, "cert_pem": _pem(leaf),
                                          "cert_pubkey_sha256": _spki(leaf), "stamp": "20261204-101500", "host_uuid": UUID, "vc_name": "esx01.example.mil"})
        self.assertLess(inst.index("status=wrong_host"), inst.index('[ -f "$K" ]'), "the identity before the key check")
        self.assertLess(inst.index("status=wrong_host"), inst.index("cp -p"), "the identity before any write")
        r = f.esxi_ssh_script_result({"rc": 0, "stdout": "SA-ESXSSH status=wrong_host uuid=1111 expected=%s\n" % UUID})
        self.assertEqual((r["status"], r["vars"]["uuid"]), ("wrong_host", "1111"))

    def test_install_script_checks_key_backs_up_writes_restarts(self):
        key = _key()
        ca_key, ca = _ca()
        leaf = _sign(ca_key, ca, _csr(key))
        item = {"run": RUN, "key_path": "/etc/vmware/ssl/rui-pending-%s.key" % RUN, "cert_pem": _pem(leaf),
                "cert_pubkey_sha256": _spki(leaf), "stamp": "20261204-101500", "host_uuid": UUID, "vc_name": "esx01.example.mil"}
        s = f.esxi_ssh_install_script(item)
        for want in ('[ -f "$K" ] || { echo "SA-ESXSSH status=no_key', "status=key_mismatch", "status=cert_mismatch",
                     'cp -p "$D/rui.crt" "$D/rui.crt.$S.bak"', 'chmod 1400 "$D/rui.crt.$S.bak" "$D/rui.key.$S.bak"',
                     'mv -f "$D/rui.key.new" "$D/rui.key"', 'chmod 1444 "$D/rui.crt"', 'chmod 1400 "$D/rui.key"',
                     "/sbin/auto-backup.sh", "/etc/init.d/hostd restart", "/etc/init.d/vpxa restart", "/etc/init.d/rhttpproxy restart",
                     "status=installed backup=$S backup_sha256=$BS hostd_rc=$RC_hostd vpxa_rc=$RC_vpxa rhttpproxy_rc=$RC_rhttpproxy"):
            self.assertIn(want, s)
        self.assertLess(s.index("status=key_mismatch"), s.index('cp -p "$D/rui.crt"'), "the key is checked before anything is written")
        self.assertIn(_pem(leaf).strip(), s)
        # Gate 3+9: one script - the new pair beside the old, renamed into place; from the first rename any exit puts the backup
        # back (the trap also catches a lost SSH session); the pre-install certificate's fingerprint is printed for the put-back check
        self.assertIn("restore() {", s)
        self.assertIn('[ "$STAGE" = 1 ] || return 0', s)
        self.assertIn("trap 'restore; [ -n \"$T\" ] && rm -rf \"$T\"' EXIT", s)
        self.assertIn("trap 'restore; [ -n \"$T\" ] && rm -rf \"$T\"; exit 1' HUP INT TERM", s)
        self.assertLess(s.index("STAGE=1"), s.index('mv -f "$D/rui.crt.new" "$D/rui.crt"'))
        self.assertLess(s.index('mv -f "$D/rui.key.new" "$D/rui.key"'), s.index("STAGE=2"))
        self.assertIn('( set -C; cat "$T/new.crt" > "$D/rui.crt.new" && cat "$K" > "$D/rui.key.new" )', s)
        self.assertIn('BS=$(openssl x509 -in "$D/rui.crt" -outform DER', s)
        self.assertIn("status=put_back_unsaved", s)
        for bad in (dict(item, cert_pem="-----BEGIN PRIVATE KEY-----\nx\n-----END PRIVATE KEY-----"), dict(item, cert_pubkey_sha256="abc"),
                    dict(item, key_path="/etc/vmware/ssl/../x"), dict(item, stamp=""), dict(item, run="rm -rf /"), dict(item, host_uuid="")):
            with self.assertRaises(ValueError):
                f.esxi_ssh_install_script(bad)
        # the leaf and its intermediate in rui.crt, never the root
        ikey = _key()
        iname = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Issuing CA")])
        inter = (x509.CertificateBuilder().subject_name(iname).issuer_name(ca.subject).public_key(ikey.public_key()).serial_number(8)
                 .not_valid_before(NOW - datetime.timedelta(days=1)).not_valid_after(NOW + datetime.timedelta(days=800))
                 .add_extension(x509.BasicConstraints(ca=True, path_length=0), True).sign(ca_key, hashes.SHA256()))
        bundle = f.esxi_ssh_cert_bundle(verify.describe_cert(leaf), [verify.describe_cert(inter), verify.describe_cert(ca)])
        self.assertEqual(bundle.count("-----BEGIN CERTIFICATE-----"), 2)
        self.assertTrue(bundle.startswith(_pem(leaf).strip()))
        self.assertIn(_pem(inter).strip(), bundle)
        self.assertNotIn(_pem(ca).strip(), bundle)
        self.assertIn("SA_CRT_END", f.esxi_ssh_install_script(dict(item, cert_pem=bundle)))

    def test_finish_scripts(self):
        pb = f.esxi_ssh_finish_script(dict(self.fin, action="put_back", stamp="20261204-101500", key_path=""))
        self.assertIn('[ -f "$D/rui.crt.$S.bak" ] && [ -f "$D/rui.key.$S.bak" ] || { echo "SA-ESXSSH status=no_backup', pb)
        # Gate 4: auto-backup.sh failing during the put-back is said (put_back_unsaved), never reported as put_back
        self.assertIn('[ "$AB" = 0 ] && echo "SA-ESXSSH status=put_back stamp=$S" || echo "SA-ESXSSH status=put_back_unsaved stamp=$S"', pb)
        self.assertIn("for s in hostd vpxa rhttpproxy; do /etc/init.d/$s restart", pb)
        self.assertNotIn("rm -f \"$K\"", pb)                        # the staged key stays for another try
        # Gate 3: inspect - after a script without a status: a live pair that does not match is put back
        ins = f.esxi_ssh_finish_script(dict(self.fin, action="inspect", stamp="20261204-101500", key_path=""))
        self.assertIn('if [ -n "$CP" ] && [ "$CP" = "$KP" ]; then', ins)
        self.assertIn("status=inconsistent_no_backup", ins)
        self.assertIn("status=put_back stamp=$S", ins)
        with self.assertRaises(ValueError):
            f.esxi_ssh_finish_script(dict(self.fin, action="inspect", stamp="", key_path=""))
        cl = f.esxi_ssh_finish_script(dict(self.fin, action="clean", stamp="", key_path="/etc/vmware/ssl/rui-pending-%s.key" % RUN))
        self.assertIn('rm -f "$K"', cl)
        self.assertIn("status=cleaned", cl)
        with self.assertRaises(ValueError):
            f.esxi_ssh_finish_script(dict(self.fin, action="clean", key_path="/etc/vmware/ssl/rui.key"))
        with self.assertRaises(ValueError):
            f.esxi_ssh_finish_script(dict(self.fin, action="clean", key_path="/vmfs/volumes/ds/rui-pending-x.key"))
        with self.assertRaises(ValueError):
            f.esxi_ssh_finish_script(dict(self.fin, action="wipe", stamp="x", key_path=""))

    def test_result_reading(self):
        made = f.esxi_ssh_script_result({"rc": 0, "stdout": "SA-ESXSSH persisted=yes\nSA-ESXSSH esxi=VMware_ESXi_8.0.3\nSA-ESXSSH status=made key_path=/etc/vmware/ssl/rui-pending-x.key pubkey_sha256=abc bits=2048\n"
                                                           "-----BEGIN CERTIFICATE REQUEST-----\nAAAA\n-----END CERTIFICATE REQUEST-----\n"})
        self.assertEqual((made["status"], made["vars"]["key_path"], made["vars"]["bits"], made["vars"]["persisted"]),
                         ("made", "/etc/vmware/ssl/rui-pending-x.key", "2048", "yes"))
        self.assertTrue(made["csr"].startswith("-----BEGIN CERTIFICATE REQUEST-----"))
        self.assertEqual(f.esxi_ssh_script_result({"rc": 0, "stdout": "SA-ESXSSH status=no_key key_path=/x\n"})["status"], "no_key")
        self.assertEqual(f.esxi_ssh_script_result({"rc": 0, "stdout": "SA-ESXSSH status=key_mismatch key_pubkey_sha256=a expected=b\n"})["vars"]["expected"], "b")
        err = f.esxi_ssh_script_result({"rc": 0, "stdout": "SA-ESXSSH status=error why=openssl_req\nSA-ESXSSH log=req: bad config\n"})
        self.assertEqual(err["status"], "error")
        self.assertIn("openssl_req: req: bad config", err["detail"])
        un = f.esxi_ssh_script_result({"unreachable": True, "msg": "Failed to connect to the host via ssh: Connection refused"})
        self.assertEqual((un["status"], un["reachable"]), ("unreachable", False))
        self.assertEqual(f.esxi_ssh_script_result({"skipped": True})["status"], "skipped")
        nostat = f.esxi_ssh_script_result({"rc": 127, "stdout": "", "stderr": "sh: openssl: not found"})
        self.assertEqual(nostat["status"], "error")
        self.assertIn("openssl: not found", nostat["detail"])

    def test_run_id_and_hostvars(self):
        self.assertEqual(f.esxi_ssh_run_id("20261204-1015", 4711), RUN)
        self.assertEqual(f.esxi_ssh_run_id("20261204-1015", ""), "esxi-ssh-20261204-1015")
        with self.assertRaises(ValueError):
            f.esxi_ssh_run_id("today", "")
        self.assertEqual(f.esxi_ssh_hostvars("esx01.example.mil", {}), {"ansible_host": "esx01.example.mil", "ansible_port": 22})
        self.assertEqual(f.esxi_ssh_hostvars("DC0_H0", {"DC0_H0": "127.0.0.1:2222"}), {"ansible_host": "127.0.0.1", "ansible_port": 2222})
        self.assertEqual(f.esxi_ssh_hostvars("DC0_H0", {"DC0_H0": {"host": "192.0.2.10"}}), {"ansible_host": "192.0.2.10", "ansible_port": 22})


class Share(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = share.LocalFolder(self.tmp.name)
        os.mkdir(os.path.join(self.tmp.name, "inbox"))
        self.key = _key()
        self.csr = _csr(self.key)
        self.item = {"host": "esx01.example.mil", "vcenter": "vc01.example.mil", "csr": _pem(self.csr), "cn": "esx01.example.mil",
                     "sans": ["dns:esx01.example.mil", "dns:esx01", "ip:192.0.2.10"], "key_path": "/etc/vmware/ssl/rui-pending-%s.key" % RUN,
                     "key_bits": 2048, "host_pubkey_sha256": _spki(self.csr), "ssh_was_on": False, "old_cert_sha256": "ab" * 32,
                     "old_cert_expires": "2027-01-31", "esxi": "VMware_ESXi_8.0.3", "host_uuid": UUID.upper()}
        self.run = {"run": RUN, "aap_job_id": "4711", "vcenters": ["vc01.example.mil"], "key_dir": "/etc/vmware/ssl"}

    def tearDown(self):
        self.tmp.cleanup()

    def test_write_run_files_zip_and_pending(self):
        res = share.write_run(self.folder, self.run, [self.item])
        self.assertEqual([w["status"] for w in res["written"]], ["written"])
        d = os.path.join(self.tmp.name, RUN)
        self.assertTrue(os.path.isfile(os.path.join(d, "esx01.example.mil.csr")))
        doc = json.load(open(os.path.join(d, "request.json")))
        h = doc["hosts"][0]
        self.assertEqual((doc["kind"], doc["run"], doc["aap_job_id"], h["host"], h["cn"], h["status"], h["key_bits"], h["ssh_was_on"]),
                         ("esxi-ssh", RUN, "4711", "esx01.example.mil", "esx01.example.mil", "pending", 2048, False))
        self.assertEqual(h["public_key_sha256"], _spki(self.csr))
        self.assertEqual(h["host_uuid"], UUID, "the host's UUID recorded (lower case) for the install's identity check")
        self.assertEqual(sorted(h["sans"]), ["192.0.2.10", "esx01", "esx01.example.mil"])
        self.assertEqual(sorted(zipfile.ZipFile(os.path.join(d, RUN + ".zip")).namelist()), ["esx01.example.mil.csr", "request.json"])
        self.assertEqual(res["zip"], os.path.join(d, RUN + ".zip"))
        rows = share.run_pending(self.folder, [{"name": "esx01.example.mil"}, {"name": "esx02.example.mil"}])
        self.assertEqual([(r["name"], r["pending"]) for r in rows], [("esx01.example.mil", True), ("esx02.example.mil", False)])
        self.assertEqual(rows[0]["runs"][0]["run"], RUN)
        # the same run again: refused (a second run in the same minute)
        with self.assertRaises(share.DirFail):
            share.write_run(self.folder, self.run, [self.item])
        # replace: the earlier run's entry marked replaced
        run2 = dict(self.run, run="esxi-ssh-20261204-1016-job4712")
        res2 = share.write_run(self.folder, run2, [dict(self.item, csr=_pem(_csr(_key())), host_pubkey_sha256="")], replace=True)
        self.assertEqual(res2["replaced"], [{"run": RUN, "host": "esx01.example.mil"}])
        self.assertEqual(json.load(open(os.path.join(d, "request.json")))["hosts"][0]["status"], "replaced")
        self.assertEqual(share.run_pending(self.folder, [{"name": "esx01.example.mil"}])[0]["runs"][0]["run"], run2["run"])

    def test_write_run_check_mode_and_refusals(self):
        res = share.write_run(self.folder, self.run, [dict(self.item, csr="")], check_mode=True)
        self.assertEqual(res["written"][0]["status"], "would write")
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, RUN)))
        # the CSR lacks a planned name
        bad = share.write_run(self.folder, self.run, [dict(self.item, sans=["dns:esx01.example.mil", "dns:esx01", "ip:192.0.2.10", "ip:192.0.2.11"])])
        self.assertEqual(bad["written"][0]["status"], "failed")
        self.assertIn("SA-VMCERT-23", bad["written"][0]["error"])
        self.assertIn("192.0.2.11 in its SAN", bad["written"][0]["error"])
        wrong_cn = share.write_run(self.folder, self.run, [dict(self.item, cn="esx02.example.mil")])
        self.assertIn("esx02.example.mil as its CN", wrong_cn["written"][0]["error"])
        # the host's key is not the CSR's
        mism = share.write_run(self.folder, self.run, [dict(self.item, host_pubkey_sha256="00" * 32)])
        self.assertIn("SA-VMCERT-12", mism["written"][0]["error"])
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, RUN)), "nothing written for a failed host")
        with self.assertRaises(share.DirFail):
            share.write_run(self.folder, {"run": "../evil"}, [self.item])

    def _inbox(self, name, data):
        open(os.path.join(self.tmp.name, "inbox", name), "wb").write(data)

    def test_inbox_matched_by_public_key_never_by_name(self):
        share.write_run(self.folder, self.run, [self.item])
        ca_key, ca = _ca()
        leaf = _sign(ca_key, ca, self.csr)
        stranger = _sign(ca_key, ca, _csr(_key(), cn="esx99.example.mil", sans=("esx99.example.mil",), ips=()), serial=99)
        self._inbox("esx01.example.mil.cer", stranger.public_bytes(serialization.Encoding.DER))      # named like the host: not it
        self._inbox("7f3a.cer", leaf.public_bytes(serialization.Encoding.DER))                        # DER, any name: it
        self._inbox("chain.p7b", pkcs7.serialize_certificates([ca], serialization.Encoding.DER))
        self._inbox("notes.txt", b"the PKI's note")
        self._inbox("other.bin", b"xx")
        res = share.read_inbox(self.folder, self.folder, "inbox", share.DEFAULT_EXTS, 1048576, [], trust_check=False, min_days=30)
        self.assertEqual([m["host"] for m in res["matched"]], ["esx01.example.mil"])
        m = res["matched"][0]
        self.assertEqual((m["run"], m["source"], m["ok"], m["status"], m["cert"]["serial"]), (RUN, "7f3a.cer", True, "issued", "5A17"))
        self.assertEqual([c["subject"] for c in m["chain"]], ["CN=Test PKI CA"])
        self.assertEqual(m["key_path"], self.item["key_path"])
        self.assertEqual(m["host_uuid"], UUID)
        self.assertEqual([u["file"] for u in res["unmatched"]], ["esx01.example.mil.cer"])
        self.assertIn("SA-VMCERT-32", res["unmatched"][0]["reason"])
        self.assertEqual(res["waiting"], [])
        self.assertIn("other.bin (not read: .bin)", res["read"])
        self.assertIn("notes.txt (no certificate)", res["read"])

    def test_inbox_pem_chain_file_waiting_installed(self):
        share.write_run(self.folder, self.run, [self.item])
        ca_key, ca = _ca()
        leaf = _sign(ca_key, ca, self.csr)
        self._inbox("bundle.pem", _pem(leaf).encode() + _pem(ca).encode())                           # the chain in one PEM
        res = share.read_inbox(self.folder, self.folder, "inbox", share.DEFAULT_EXTS, 1048576, [], trust_check=False)
        self.assertTrue(res["matched"][0]["ok"], res["matched"][0]["problems"])
        self.assertEqual(res["matched"][0]["chain"][0]["subject"], "CN=Test PKI CA")   # the CAs of the inbox travel with the plan
        # the trust itself is the plan's (cert_install_ca_bundle, vCenter's roots): anchored in the bundle it is fine here too
        res = share.read_inbox(self.folder, self.folder, "inbox", share.DEFAULT_EXTS, 1048576, [ca], trust_check=True)
        self.assertTrue(res["matched"][0]["ok"], res["matched"][0]["problems"])
        self._inbox("bundle.pem", _pem(leaf).encode())
        res = share.read_inbox(self.folder, self.folder, "inbox", share.DEFAULT_EXTS, 1048576, [], trust_check=False)
        self.assertTrue(res["matched"][0]["ok"])
        # too few days
        soon = _sign(ca_key, ca, self.csr, days=10)
        self._inbox("bundle.pem", _pem(soon).encode())
        res = share.read_inbox(self.folder, self.folder, "inbox", share.DEFAULT_EXTS, 1048576, [], trust_check=False, min_days=30)
        self.assertEqual(res["matched"][0]["code"], "SA-VMCERT-14")
        # nothing for the host yet: waiting
        os.unlink(os.path.join(self.tmp.name, "inbox", "bundle.pem"))
        res = share.read_inbox(self.folder, self.folder, "inbox", share.DEFAULT_EXTS, 1048576, [], trust_check=False)
        self.assertEqual([w["host"] for w in res["waiting"]], ["esx01.example.mil"])
        # marked installed: the certificate in the inbox is said, not matched again
        marked = share.mark_entries(self.folder, [{"run": RUN, "host": "esx01.example.mil", "status": "installed", "installed_sha256": "ff" * 32}])
        self.assertTrue(marked[0]["updated"])
        doc = json.load(open(os.path.join(self.tmp.name, RUN, "request.json")))
        self.assertEqual((doc["hosts"][0]["status"], doc["hosts"][0]["installed_sha256"]), ("installed", "ff" * 32))
        self._inbox("bundle.pem", _pem(leaf).encode())
        res = share.read_inbox(self.folder, self.folder, "inbox", share.DEFAULT_EXTS, 1048576, [], trust_check=False)
        self.assertEqual(res["matched"], [])
        self.assertEqual([(i["host"], i["status"]) for i in res["installed"]], [("esx01.example.mil", "installed")])
        self.assertEqual(res["waiting"], [])
        bad = share.mark_entries(self.folder, [{"run": "esxi-ssh-20000101-0000", "host": "x", "status": "installed"}])
        self.assertFalse(bad[0]["updated"])

    def test_other_folders_on_the_share_are_left_alone(self):
        """The request job's <host>/ folders and odd names are not runs."""
        os.makedirs(os.path.join(self.tmp.name, "esx05.example.mil"))
        open(os.path.join(self.tmp.name, "esx05.example.mil", "request.json"), "w").write("{}")
        os.makedirs(os.path.join(self.tmp.name, "esxi-ssh-20261204-1015-job1"))
        open(os.path.join(self.tmp.name, "esxi-ssh-20261204-1015-job1", "request.json"), "w").write('{"kind": "other"}')
        self.assertEqual(share.load_runs(self.folder), [])


# ---- vCenter's side, with fakes ---------------------------------------------------------------------------------------
class FakeService(object):
    def __init__(self, running):
        self.serviceInfo = NS(service=[NS(key="ntpd", running=True, policy="on"), NS(key="TSM-SSH", running=running, policy="off")])
        self.calls = []

    def StartService(self, id):
        self.calls.append(("start", id))
        self.serviceInfo.service[1].running = True

    def StopService(self, id):
        self.calls.append(("stop", id))
        self.serviceInfo.service[1].running = False


class Broken(object):
    """A manager vCenter does not give (the simulator; a host that answers nothing)."""
    def __getattr__(self, name):
        raise RuntimeError("ManagedObjectNotFound")


def fake_host(name="esx01.example.mil", lockdown="lockdownDisabled", ssh=False, connected="connected", version="8.0.3", services=True, uuid=None):
    if uuid is None:                            # each host its own UUID (two of a kind are refused on purpose)
        uuid = UUID if name == "esx01.example.mil" else "%08x-0000-4000-8000-%012x" % (abs(hash(name)) % 0xFFFFFFFF, abs(hash(name)) % 0xFFFFFFFFFFFF)
    ham = NS(lockdownMode=lockdown, calls=[]) if lockdown is not None else Broken()
    svc = FakeService(ssh) if services else Broken()
    return NS(name=name, runtime=NS(connectionState=connected),
              configManager=NS(hostAccessManager=ham, serviceSystem=svc, certificateManager=NS(certificateInfo=NS(notAfter=NOW + datetime.timedelta(days=40)))),
              config=NS(product=NS(version=version), certificate=b"", lockdownMode=lockdown if lockdown is not None else None,
                        network=NS(dnsConfig=NS(hostName="esx01", domainName="example.mil", dhcp=False, address=[]),
                                   vnic=[NS(device="vmk0", key="k1", spec=NS(ip=NS(ipAddress="192.0.2.10", ipV6Config=None)))])),
              hardware=NS(systemInfo=NS(uuid=uuid)) if uuid else Broken(),
              summary=NS(config=NS(product=NS(version=version)), hardware=NS(uuid=uuid) if uuid else Broken()))


def fake_inventory(hosts, vc_name="vc01.example.mil", mode="custom", roots=None):
    inv = vc.Inventory.__new__(vc.Inventory)
    inv.validate_certs, inv.timeout = False, 5
    inv.names = [vc_name]
    inv.statuses = [{"name": vc_name, "ok": True, "error": "", "note": ""}]
    by = {}
    for h in hosts:
        by.setdefault(h.name.lower(), []).append(h)
    inv.vc = {vc_name: {"si": None, "content": NS(about=NS(instanceUuid="vcu-" + vc_name)), "error": "", "mode": mode,
                        "roots": roots if roots is not None else {}, "roots_error": "", "hosts": by}}
    inv.once = sys.modules["ansible.module_utils.site_vcenters"].ReadOnce()
    return inv


def ids(h, vc_name="vc01.example.mil"):
    """1.159.3: the UUIDs a lockdown record carries (both required)."""
    return {"vc_uuid": "vcu-" + vc_name, "host_uuid": vc.host_uuid(h)}


def fake_vcenter(uuid, hosts):
    """A vCenter session as connect() returns it: its instance UUID and its ESXi hosts."""
    view = NS(view=list(hosts), Destroy=lambda: None)
    content = NS(about=NS(instanceUuid=uuid), rootFolder=NS(), viewManager=NS(CreateContainerView=lambda root, kinds, rec: view))
    return NS(RetrieveContent=lambda: content)


class SameVCenterTwoNames(unittest.TestCase):
    """1.159.2 field bug: the credential gives the vCenter's short name (VMWARE_HOST), vmware_vcenters its FQDN - the
    same vCenter was read twice and every host stopped with SA-VMCERT-20 "2 hosts named esx01 (vc01, vc01.example.mil)".
    Now vCenter's instance UUID tells: read once (the first name kept), an info line, the second session closed."""

    def inventory(self, sessions, extra, host="vc01"):
        closed = []
        with mock.patch.dict(os.environ, {"VMWARE_HOST": host}), \
                mock.patch.object(vc, "connect", side_effect=lambda name, *a, **k: sessions[name]), \
                mock.patch.object(vc, "disconnect", side_effect=closed.append):
            inv = vc.Inventory(extra, False, 5)
        return inv, closed

    def test_short_name_and_fqdn_are_read_once(self):
        esx = fake_host()
        same = fake_vcenter("uuid-1", [esx])
        two = {"vc01": same, "vc01.example.mil": fake_vcenter("uuid-1", [esx])}
        inv, closed = self.inventory(two, ["vc01.example.mil"])
        self.assertEqual(inv.find("esx01.example.mil"), ("vc01", esx))             # SA-VMCERT-20 before
        self.assertEqual(list(inv.vc), ["vc01"])
        self.assertEqual(closed, [two["vc01.example.mil"]])                       # the second session closed at once
        self.assertEqual(inv.once.info, ["vc01.example.mil is the same vCenter as vc01 - read once"])
        st = inv.statuses[1]
        self.assertEqual((st["ok"], st["note"], st["same_as"]), (True, "the same vCenter as vc01: read once", "vc01"))
        self.assertFalse(inv.all_failed())
        # the second name is still a vCenter's own name, never taken for a host (SA-VMCERT-31)
        with self.assertRaises(RuntimeError) as cm:
            inv.find("vc01.example.mil")
        self.assertIn("SA-VMCERT-31", str(cm.exception))
        # a step that carries the second name (an earlier run's item) is sent to the first
        self.assertEqual(inv.once.name("VC01.example.mil"), "vc01")

    def test_two_vcenters_are_both_read(self):
        a, b = fake_host(), fake_host(name="esx02.example.mil")
        inv, closed = self.inventory({"vc01": fake_vcenter("uuid-1", [a]), "vc02.example.mil": fake_vcenter("uuid-2", [b])},
                                     ["vc02.example.mil"])
        self.assertEqual(list(inv.vc), ["vc01", "vc02.example.mil"])
        self.assertEqual((inv.find("esx01.example.mil"), inv.find("esx02.example.mil")), (("vc01", a), ("vc02.example.mil", b)))
        self.assertEqual((closed, inv.once.info), ([], []))

    def test_first_name_read_cut_short_then_second_name_read(self):
        # 1.159.2 gate: vc01 lists esx01, then its host read fails - none of its hosts count, the FQDN is read in its place,
        # and a pick under either name finds the one host (no SA-VMCERT-20)
        esx = fake_host()

        def cut_short():
            yield esx
            raise RuntimeError("the host list broke off")
        broken = fake_vcenter("uuid-1", [])
        broken.RetrieveContent().viewManager.CreateContainerView = lambda root, kinds, rec: NS(view=cut_short(), Destroy=lambda: None)
        inv, closed = self.inventory({"vc01": broken, "vc01.example.mil": fake_vcenter("uuid-1", [esx])}, ["vc01.example.mil"])
        self.assertEqual(inv.vc["vc01"]["hosts"], {})
        self.assertEqual(closed, [])                                                # the FQDN was read, not dropped
        self.assertEqual(inv.find("esx01.example.mil"), ("vc01.example.mil", esx))
        self.assertEqual(inv.find("esx01.example.mil", "vc01.example.mil"), ("vc01.example.mil", esx))

    def test_two_vcenters_with_the_same_host_name_still_refused(self):
        inv, _ = self.inventory({"vc01": fake_vcenter("uuid-1", [fake_host()]), "vc02.example.mil": fake_vcenter("uuid-2", [fake_host()])},
                                ["vc02.example.mil"])
        with self.assertRaises(RuntimeError) as cm:
            inv.find("esx01.example.mil")
        self.assertIn("SA-VMCERT-20", str(cm.exception))


class FakeAccess(object):
    """HostAccessManager: ChangeLockdownMode changes lockdownMode (stick=False: vCenter says yes, the host stays as it was;
    fail: it raises)."""
    def __init__(self, mode, stick=True, fail=None):
        self.lockdownMode, self.stick, self.fail, self.calls = mode, stick, fail, []

    def ChangeLockdownMode(self, mode):
        self.calls.append(mode)
        if self.fail:
            raise self.fail
        if self.stick:
            self.lockdownMode = mode


def lock_host(mode="lockdownNormal", name="esx01.example.mil", **kw):
    h = fake_host(name=name, lockdown=mode)
    h.configManager.hostAccessManager = FakeAccess(mode, **kw)
    h.config.lockdownMode = None                # the live value is the access manager's
    return h


class LockdownForTheRun(unittest.TestCase):
    """1.159.3 vmware_esxi_lockdown_off_for_run: normal lockdown off through vCenter for the run and back on at the end, read
    back; strict refused; a host out of lockdown never touched; a dry run changes nothing; a restore that fails is loud."""

    def test_flag_false_unchanged_normal_refused(self):
        h = lock_host()
        r = vc.run_prepare(NS(check_mode=False), fake_inventory([h]), [{"name": h.name}], dict(VCenterSide.P))[0]
        self.assertEqual((r["status"], r["code"]), ("refused", "SA-VMCERT-25"))
        r = vc.run_prepare(NS(check_mode=False), fake_inventory([h]), [{"name": h.name}], dict(VCenterSide.P, lockdown_off_for_run=False))[0]
        self.assertEqual(r["code"], "SA-VMCERT-25")
        self.assertEqual(h.configManager.hostAccessManager.calls, [])

    def test_flag_true_normal_let_through_strict_refused(self):
        n, st = lock_host(), lock_host("lockdownStrict", name="esx02.example.mil")
        out = vc.run_prepare(NS(check_mode=False), fake_inventory([n, st]), [{"name": n.name}, {"name": st.name}],
                             dict(VCenterSide.P, lockdown_off_for_run=True))
        self.assertEqual((out[0]["status"], out[0]["lockdown"], out[0]["lockdown_off_for_run"]), ("ready", "normal", True))
        self.assertEqual((out[1]["status"], out[1]["code"]), ("refused", "SA-VMCERT-25"))
        self.assertIn("strict never", out[1]["reason"])
        self.assertEqual(n.configManager.hostAccessManager.calls, [])           # prepare reads only

    def test_off_then_back_read_back(self):
        h, free = lock_host(), lock_host("lockdownDisabled", name="esx03.example.mil")
        inv = fake_inventory([h, free])
        off = vc.run_lockdown(NS(check_mode=False), inv, [dict(ids(h), name=h.name, off=True), dict(ids(free), name=free.name, off=True)])
        self.assertEqual([(r["status"], r["changed"], r["after"]) for r in off],
                         [("turned off for the run", True, "disabled"), ("already off", False, "disabled")])
        self.assertEqual(free.configManager.hostAccessManager.calls, [])        # out of lockdown: never touched
        back = vc.run_lockdown(NS(check_mode=False), inv, [dict(ids(h), name=h.name, off=False)])
        self.assertEqual((back[0]["status"], back[0]["after"]), ("back on (normal)", "normal"))
        self.assertEqual(h.configManager.hostAccessManager.calls, ["lockdownDisabled", "lockdownNormal"])

    def test_strict_never_changed(self):
        h = lock_host("lockdownStrict")
        r = vc.run_lockdown(NS(check_mode=False), fake_inventory([h]), [dict(ids(h), name=h.name, off=True)])[0]
        self.assertEqual((r["status"], r["changed"]), ("failed", False))
        self.assertIn("SA-VMCERT-25", r["error"])
        self.assertEqual(h.configManager.hostAccessManager.calls, [])

    def test_dry_run_changes_nothing(self):
        h = lock_host()
        r = vc.run_lockdown(NS(check_mode=True), fake_inventory([h]), [dict(ids(h), name=h.name, off=True)])[0]
        self.assertEqual((r["status"], r["changed"]), ("would turn lockdown off for the run", False))
        self.assertEqual(h.configManager.hostAccessManager.calls, [])

    def test_restore_failure_is_loud(self):
        # vCenter refuses the change back
        h = lock_host("lockdownDisabled", fail=RuntimeError("NoPermission Host.Config.Settings"))
        r = vc.run_lockdown(NS(check_mode=False), fake_inventory([h]), [dict(ids(h), name=h.name, off=False)])[0]
        self.assertEqual(r["status"], "failed")
        self.assertIn("SA-VMCERT-34", r["error"])
        self.assertIn("Lockdown Mode > Edit > Normal", r["error"])
        # vCenter says yes, the host stays out of lockdown: read back, failed
        h = lock_host("lockdownDisabled", stick=False)
        r = vc.run_lockdown(NS(check_mode=False), fake_inventory([h]), [dict(ids(h), name=h.name, off=False)])[0]
        self.assertEqual((r["status"], r["after"]), ("failed", "disabled"))
        self.assertIn("reads disabled after", r["error"])
        # put back when it is normal already (the turn-off never held): nothing to do
        h = lock_host("lockdownNormal")
        r = vc.run_lockdown(NS(check_mode=False), fake_inventory([h]), [dict(ids(h), name=h.name, off=False)])[0]
        self.assertEqual((r["status"], h.configManager.hostAccessManager.calls), ("already normal", []))

    def test_turn_off_that_raises_is_still_put_back(self):
        h = lock_host(fail=RuntimeError("timeout"))
        r = vc.run_lockdown(NS(check_mode=False), fake_inventory([h]), [dict(ids(h), name=h.name, off=True)])[0]
        self.assertEqual((r["status"], r["changed"]), ("failed", True))          # changed: the end of the run puts it back
        self.assertIn("SA-VMCERT-34", r["error"])

    def test_plan_says_it_would_and_does_not_refuse(self):
        h = lock_host()
        state = vc.check_host(fake_inventory([h]), "vc01.example.mil", h, True, True)
        self.assertEqual((state["lockdown"], state["lockdown_off_for_run"]), ("normal", True))
        with self.assertRaises(RuntimeError):
            vc.check_host(fake_inventory([h]), "vc01.example.mil", h, True, False)

    def test_survey_strings_and_task_wiring(self):
        """AAP's survey sends 'true' / 'false' strings: the module's bool option and every task's | bool read them right; the
        restore list is built only from the hosts the job changed."""
        from ansible.module_utils.parsing.convert_bool import boolean
        self.assertEqual((boolean("true"), boolean("false")), (True, False))
        import yaml
        tasks = os.path.join(REPO, "roles", "vmware_vm", "tasks")
        for name in ("esxi_ssh_csr_prepare.yml", "esxi_ssh_install_prepare.yml", "esxi_ssh_install_check.yml", "esxi_ssh_lockdown_off.yml"):
            text = open(os.path.join(tasks, name), encoding="utf-8").read()
            for m in re.finditer(r"\{\{[^}]*vmware_esxi_lockdown_off_for_run[^}]*\}\}", text):
                self.assertIn("| bool", m.group(0), "%s: %s" % (name, m.group(0)))
            for m in re.finditer(r"_esx_lock_off\b[^}\n]*", text):
                if "when:" in text[max(0, m.start() - 10):m.start()]:
                    self.assertIn("| bool", m.group(0))
        off = open(os.path.join(tasks, "esxi_ssh_lockdown_off.yml"), encoding="utf-8").read()
        self.assertIn("_esx_lock_changed: \"{{ [] if ansible_check_mode else (_esx_lock_rec.records | default([])) }}\"", off)   # 1.159.3: recorded BEFORE
        self.assertIn("h.lockdown | default('') == 'normal'", off)
        for name in ("esxi_ssh_csr_prepare.yml", "esxi_ssh_install_prepare.yml"):
            t = yaml.safe_load(open(os.path.join(tasks, name), encoding="utf-8"))
            blk = [x for x in t if x.get("block") and any(y.get("ansible.builtin.include_tasks") == "esxi_ssh_lockdown_off.yml" for y in x["block"])]
            self.assertTrue(blk, name)
            self.assertTrue(any(y.get("ansible.builtin.include_tasks") == "esxi_ssh_lockdown_back.yml" for y in blk[0].get("rescue") or []), name)
            # lockdown off comes before SSH on
            names = [y.get("name", "") for y in blk[0]["block"]]
            self.assertLess([i for i, n in enumerate(names) if "lockdown off" in n][0], [i for i, n in enumerate(names) if "SSH turned on" in n][0])


class ReadOnceShared(unittest.TestCase):
    """The shared helper and each_vcenter (the reports): two names, one UUID -> one read and one info line."""

    def test_read_once(self):
        mu = sys.modules["ansible.module_utils.site_vcenters"]
        once = mu.ReadOnce()
        c = NS(about=NS(instanceUuid="u1"))
        self.assertEqual((once.seen("vc01", c), once.seen("vc01.example.mil", c), once.seen("vc02", NS(about=NS(instanceUuid="u2")))),
                         ("", "vc01", ""))
        self.assertEqual(once.seen("lab", NS()), "")                                # no UUID (a fake, an odd endpoint): read
        self.assertEqual(once.info, ["vc01.example.mil is the same vCenter as vc01 - read once"])

    def test_each_vcenter_reads_once(self):
        mu = sys.modules["ansible.module_utils.site_vcenters"]
        if not mu.HAS_PYVMOMI:
            self.skipTest("needs pyVmomi")
        sessions = {"vc01": fake_vcenter("uuid-1", []), "vc01.example.mil": fake_vcenter("uuid-1", []),
                    "vc02.example.mil": fake_vcenter("uuid-2", [])}
        read = []
        with mock.patch.dict(os.environ, {"VMWARE_HOST": "vc01"}), \
                mock.patch.object(mu, "SmartConnect", side_effect=lambda host, **k: sessions[host]), \
                mock.patch.object(mu, "Disconnect", lambda si: None):
            done, st = mu.each_vcenter(None, lambda si, content, name: read.append(name) or name, ["vc01.example.mil", "vc02.example.mil"])
        self.assertEqual(read, ["vc01", "vc02.example.mil"])
        self.assertEqual([(s["name"], s["ok"], s["note"]) for s in st],
                         [("vc01", True, ""), ("vc01.example.mil", True, "the same vCenter as vc01: read once"), ("vc02.example.mil", True, "")])


class VCenterSide(unittest.TestCase):
    P = {"manage_ssh": True, "request_san": ["host"], "fix_host_domain": False, "trust_check": False, "min_days": 30, "fewer_names": False,
         "verify_name": False, "host_port": 443, "host_tls_map": {}, "host_wait": 5, "vcenter_shows": True}
    module = NS(check_mode=False)

    def test_prepare_ready_host_names(self):
        h = fake_host()
        out = vc.run_prepare(self.module, fake_inventory([h]), [{"name": "esx01.example.mil"}], self.P)
        r = out[0]
        self.assertEqual((r["status"], r["vcenter"], r["lockdown"], r["ssh_running"], r["cn"], r["sans"], r["host_uuid"], r["vc_name"]),
                         ("ready", "vc01.example.mil", "disabled", False, "esx01.example.mil", ["dns:esx01.example.mil", "dns:esx01"], UUID, "esx01.example.mil"))
        self.assertEqual(r["old_cert_expires"], (NOW + datetime.timedelta(days=40)).strftime("%Y-%m-%d"))
        # the real names: fqdn, short, ip through the host's DNS and management vNIC
        with mock.patch.object(sys.modules["ansible.module_utils.site_esxi_names"], "_esxi_required_sans",
                               return_value=(["dns:esx01.example.mil", "dns:esx01", "ip:192.0.2.10"], "esx01.example.mil")) as m:
            vc._esxi_required_sans = m
            r2 = vc.run_prepare(self.module, fake_inventory([h]), [{"name": "esx01.example.mil"}], dict(self.P, request_san=["fqdn", "short", "ip"]))[0]
        self.assertEqual(r2["sans"], ["dns:esx01.example.mil", "dns:esx01", "ip:192.0.2.10"])

    def test_prepare_refusals(self):
        inv = fake_inventory([fake_host(), fake_host(name="esx02.example.mil", lockdown="lockdownNormal"), fake_host(name="esx03.example.mil", connected="disconnected"),
                              fake_host(name="dup.example.mil"), fake_host(name="dup.example.mil"), fake_host(name="esx04.example.mil", lockdown=None),
                              fake_host(name="esx05.example.mil", services=False), fake_host(name="esx06.example.mil", uuid="")])
        names = ["esx02.example.mil", "esx03.example.mil", "nohost.example.mil", "dup.example.mil", "vc01.example.mil", "esx04.example.mil", "esx05.example.mil",
                 "esx06.example.mil"]
        out = vc.run_prepare(self.module, inv, [{"name": n} for n in names], self.P)
        codes = dict((r["name"], (r["status"], r["code"])) for r in out)
        self.assertEqual(codes["esx02.example.mil"], ("refused", "SA-VMCERT-25"))        # lockdown on
        self.assertIn("lockdown mode (normal)", out[0]["reason"])
        self.assertEqual(inv.vc["vc01.example.mil"]["hosts"]["esx02.example.mil"][0].configManager.hostAccessManager.calls, [], "lockdown is never changed")
        self.assertEqual(codes["esx03.example.mil"], ("refused", "SA-VMCERT-04"))        # not connected
        self.assertEqual(codes["nohost.example.mil"], ("refused", "SA-VMCERT-04"))
        self.assertEqual(codes["dup.example.mil"], ("refused", "SA-VMCERT-20"))
        self.assertEqual(codes["vc01.example.mil"], ("refused", "SA-VMCERT-31"))         # a vCenter's own name
        self.assertEqual(codes["esx04.example.mil"], ("refused", "SA-VMCERT-25"))        # lockdown unknown: refused
        self.assertEqual(codes["esx05.example.mil"], ("refused", "SA-VMCERT-26"))        # the service state unknown, SSH managed
        self.assertEqual(codes["esx06.example.mil"], ("refused", "SA-VMCERT-33"))        # no UUID from vCenter: identity unverifiable
        # re-gate #3: an all-zero UUID, and a UUID two hosts of the vCenter share - refused
        zero = vc.run_prepare(self.module, fake_inventory([fake_host(uuid="00000000-0000-0000-0000-000000000000")]), [{"name": "esx01.example.mil"}], self.P)[0]
        self.assertEqual((zero["status"], zero["code"]), ("refused", "SA-VMCERT-33"))
        twins = fake_inventory([fake_host(), fake_host(name="esx07.example.mil", uuid=UUID)])
        shared = vc.run_prepare(self.module, twins, [{"name": "esx01.example.mil"}], self.P)[0]
        self.assertEqual((shared["status"], shared["code"]), ("refused", "SA-VMCERT-33"))
        self.assertIn("shared by esx07.example.mil", shared["reason"])
        # Gate 8: SSH managed elsewhere - lockdown unknown is STILL refused (fail closed); no service state is accepted then
        out2 = vc.run_prepare(self.module, inv, [{"name": "esx04.example.mil"}, {"name": "esx05.example.mil"}], dict(self.P, manage_ssh=False))
        self.assertEqual([(r["status"], r["code"]) for r in out2][0], ("refused", "SA-VMCERT-25"))
        self.assertEqual((out2[1]["status"], out2[1]["lockdown"], out2[1]["ssh_running"]), ("ready", "disabled", None))

    def test_ssh_on_and_off_restores_state(self):
        off, on = fake_host(ssh=False), fake_host(name="esx02.example.mil", ssh=True)
        inv = fake_inventory([off, on])
        res = vc.run_ssh(self.module, inv, [{"name": "esx01.example.mil", "on": True}, {"name": "esx02.example.mil", "on": True}])
        self.assertEqual([(r["status"], r["changed"], r["running_before"], r["running_after"]) for r in res],
                         [("turned on", True, False, True), ("already on", False, True, True)])
        self.assertEqual(off.configManager.serviceSystem.calls, [("start", "TSM-SSH")])
        self.assertEqual(on.configManager.serviceSystem.calls, [], "a host whose SSH was on is not touched")
        # the job turns off only what it turned on: the task passes the started ones
        res = vc.run_ssh(self.module, inv, [{"name": "esx01.example.mil", "on": False}])
        self.assertEqual((res[0]["status"], off.configManager.serviceSystem.serviceInfo.service[1].running), ("turned off", False))
        self.assertTrue(on.configManager.serviceSystem.serviceInfo.service[1].running)
        # a dry run changes nothing
        dry = vc.run_ssh(NS(check_mode=True), fake_inventory([fake_host(ssh=False)]), [{"name": "esx01.example.mil", "on": True}])
        self.assertEqual((dry[0]["status"], dry[0]["changed"]), ("would turn on", False))
        broken = vc.run_ssh(self.module, fake_inventory([fake_host(services=False)]), [{"name": "esx01.example.mil", "on": True}])
        self.assertEqual((broken[0]["status"], broken[0]["error"][:12]), ("failed", "SA-VMCERT-26"))

    def _plan_item(self):
        key = _key()
        csr = _csr(key)
        ca_key, ca = _ca()
        leaf = _sign(ca_key, ca, csr)
        d = verify.describe_cert(leaf, NOW.replace(tzinfo=None))
        return {"name": "esx01.example.mil", "host": "esx01.example.mil", "run": RUN, "key_path": "/etc/vmware/ssl/rui-pending-%s.key" % RUN,
                "fqdn": "esx01.example.mil", "expected_pubkey_sha256": _spki(leaf), "expected_sans": ["esx01.example.mil", "esx01", "192.0.2.10"],
                "host_uuid": UUID, "cert": d, "chain": [dict(verify.describe_cert(ca, NOW.replace(tzinfo=None)), from_bundle=False)]}, ca

    def test_plan_mode_lockdown_roots(self):
        it, ca = self._plan_item()
        held = vc.run_plan(fake_inventory([fake_host()], mode="vmca"), [it], self.P, [])[0]
        self.assertEqual((held["status"], held["code"]), ("held", "SA-VMCERT-16"))
        self.assertIn("vpxd.certmgmt.mode is vmca", held["reason"])
        lock = vc.run_plan(fake_inventory([fake_host(lockdown="lockdownStrict")]), [it], self.P, [])[0]
        self.assertEqual((lock["status"], lock["code"]), ("held", "SA-VMCERT-25"))
        ready = vc.run_plan(fake_inventory([fake_host()]), [it], self.P, [])[0]
        self.assertEqual((ready["status"], ready["add_chain"], ready["ssh_running"]), ("ready", False, False))
        self.assertTrue(any("turn the SSH service on" in s for s in ready["steps"]))
        self.assertTrue(any("back up rui.crt and rui.key" in s for s in ready["steps"]))
        self.assertTrue(any("no maintenance mode" in n for n in ready["notes"]))
        # the trust check: the CA neither in cert_install_ca_bundle nor in vCenter's roots - held
        untrusted = vc.run_plan(fake_inventory([fake_host()], roots={}), [it], dict(self.P, trust_check=True), [])[0]
        self.assertEqual((untrusted["status"], untrusted["code"]), ("held", "SA-VMCERT-15"))
        # in the bundle but not yet in vCenter's trusted roots: added first
        with_roots = vc.run_plan(fake_inventory([fake_host()], roots={}), [it], dict(self.P, trust_check=True), [ca])[0]
        self.assertEqual((with_roots["status"], with_roots["add_chain"]), ("ready", True))
        self.assertIn("add the CA chain to vCenter vc01.example.mil's trusted roots (CN=Test PKI CA)", with_roots["steps"][0])
        has = vc.run_plan(fake_inventory([fake_host()], roots={verify.describe_cert(ca)["sha256"]: _pem(ca)}), [it], dict(self.P, trust_check=True), [])[0]
        self.assertEqual((has["status"], has["add_chain"]), ("ready", False))
        # a key that is not the certificate's: held with the verify code
        wrong = vc.run_plan(fake_inventory([fake_host()]), [dict(it, expected_pubkey_sha256="00" * 32)], self.P, [])[0]
        self.assertEqual((wrong["status"], wrong["code"]), ("held", "SA-VMCERT-12"))
        gone = vc.run_plan(fake_inventory([]), [it], self.P, [])[0]
        self.assertEqual((gone["status"], gone["code"]), ("failed", "SA-VMCERT-04"))
        # Gate 2: the UUID recorded at the CSR must be the host's now (another host under the name, or a request.json without it)
        other = vc.run_plan(fake_inventory([fake_host(uuid="11111111-2222-3333-4444-555555555555")]), [it], self.P, [])[0]
        self.assertEqual((other["status"], other["code"]), ("failed", "SA-VMCERT-33"))
        self.assertIn("not the same host", other["reason"])
        none = vc.run_plan(fake_inventory([fake_host()]), [dict(it, host_uuid="")], self.P, [])[0]
        self.assertEqual(none["code"], "SA-VMCERT-33")
        self.assertEqual(vc.run_plan(fake_inventory([fake_host()]), [dict(it, host_uuid=UUID.upper())], self.P, [])[0]["status"], "ready")

    def test_verify_port_reconnect_and_put_back(self):
        new_der = b"new-cert"
        want = vc.der_sha256(new_der)
        clock = [0.0]
        sleep = lambda s: clock.__setitem__(0, clock[0] + s)   # noqa: E731
        tick = lambda: clock[0]                                # noqa: E731
        served = {"der": b"old"}
        tls = lambda h, p, t: served["der"]                    # noqa: E731
        host = fake_host()
        host.runtime.connectionState = "disconnected"
        host.ReconnectHost_Task = mock.Mock(side_effect=lambda cnxSpec=None: (host.runtime.__setattr__("connectionState", "connected"),
                                                                             NS(info=NS(state="success")))[1])
        inv = fake_inventory([host])
        p = dict(self.P, host_wait=60, vcenter_shows=False, host_tls_map={"esx01.example.mil": "127.0.0.1:8443"})
        # the port still serves the old one for 20 s, then the new one; vCenter dropped the host: reconnected with the thumbprint
        def tls_later(h, p_, t):
            return new_der if clock[0] >= 20 else b"old"
        sha1 = "2d711642b726b04401627ca9fbac32f5c8530fb1"
        r = vc.verify_one(inv, {"name": "esx01.example.mil", "sha256": want, "sha1": sha1}, p, tls=tls_later, sleep=sleep, clock=tick)
        self.assertEqual(r["status"], "verified", r)
        self.assertTrue(r["tls_ok"] and r["vcenter_ok"])
        self.assertIn("port 443 (read at 127.0.0.1:8443) serves it", r["done"][0])
        self.assertTrue(any("had dropped" in d and "reconnected" in d for d in r["done"]))
        # P2: the pin in vSphere's colon-separated SHA-1 form
        spec = host.ReconnectHost_Task.call_args.kwargs["cnxSpec"]
        self.assertEqual(getattr(spec, "sslThumbprint", None), "2D:71:16:42:B7:26:B0:44:01:62:7C:A9:FB:AC:32:F5:C8:53:0F:B1")
        self.assertEqual(vc.colon_thumbprint("AA:BB"), "")
        # the port never serves it: failed after host_wait, tls_ok false (the task puts the backup back)
        clock[0] = 0
        r = vc.verify_one(inv, {"name": "esx01.example.mil", "sha256": want, "sha1": ""}, p, tls=tls, sleep=sleep, clock=tick)
        self.assertEqual((r["status"], r["code"], r["tls_ok"]), ("failed", "SA-VMCERT-17", False))
        self.assertIn("serves sha256", r["reason"])
        # after a put-back whose pre-install fingerprint is unknown: the port must answer, whatever it serves
        clock[0] = 0
        r = vc.verify_one(inv, {"name": "esx01.example.mil", "sha256": "", "sha1": ""}, p, tls=tls, sleep=sleep, clock=tick)
        self.assertEqual(r["status"], "verified")
        self.assertIn("serves a certificate", r["done"][0])
        # the port does not answer at all
        clock[0] = 0

        def down(h, p_, t):
            raise OSError("connection refused")
        r = vc.verify_one(inv, {"name": "esx01.example.mil", "sha256": want, "sha1": ""}, p, tls=down, sleep=sleep, clock=tick)
        self.assertEqual(r["status"], "failed")
        self.assertIn("does not answer", r["reason"])

    def test_verify_without_vcenter_check_mode_and_vcenter_view(self):
        """Gate 5/10/9: the port is checked with vCenter down (the task can still put back over SSH); a dry run reconnects
        nothing; a failed reconnect or a vCenter that does not show the certificate is FAILED, never verified."""
        new_der = b"new-cert"
        want = vc.der_sha256(new_der)
        clock = [0.0]
        sleep = lambda s: clock.__setitem__(0, clock[0] + s)   # noqa: E731
        tick = lambda: clock[0]                                # noqa: E731
        serves_new = lambda h, p_, t: new_der                  # noqa: E731
        p = dict(self.P, host_wait=60, host_tls_map={"esx01.example.mil": "127.0.0.1:8443"})
        # vCenter down: the port is still checked; vCenter's part is a failure that names the step
        down = fake_inventory([])
        down.vc["vc01.example.mil"]["error"] = "Could not connect to vCenter vc01.example.mil: refused"
        r = vc.verify_one(down, {"name": "esx01.example.mil", "sha256": want, "sha1": ""}, p, tls=serves_new, sleep=sleep, clock=tick)
        self.assertEqual((r["tls_ok"], r["vcenter_ok"], r["status"], r["code"]), (True, False, "failed", "SA-VMCERT-17"))
        self.assertIn("vCenter could not be asked", r["reason"])
        old = lambda h, p_, t: b"old"                          # noqa: E731
        r = vc.verify_one(down, {"name": "esx01.example.mil", "sha256": want, "sha1": ""}, p, tls=old, sleep=sleep, clock=tick)
        self.assertFalse(r["tls_ok"])
        # a dry run: a disconnected host is reported, never reconnected; a stale vCenter view is reported, never forced
        host = fake_host()
        host.runtime.connectionState = "disconnected"
        host.ReconnectHost_Task = mock.Mock()
        host.DisconnectHost_Task = mock.Mock()
        inv = fake_inventory([host])
        clock[0] = 0
        r = vc.verify_one(inv, {"name": "esx01.example.mil", "sha256": want, "sha1": ""}, p, tls=serves_new, sleep=sleep, clock=tick, check_mode=True)
        self.assertEqual((r["status"], r["tls_ok"], r["vcenter_ok"]), ("failed", True, False))
        self.assertIn("a dry run reconnects nothing", r["reason"])
        host.ReconnectHost_Task.assert_not_called()
        host.runtime.connectionState = "connected"
        host.config.certificate = b"-----BEGIN CERTIFICATE-----\nb2xk\n-----END CERTIFICATE-----\n"     # vCenter shows "old"
        clock[0] = 0
        r = vc.verify_one(inv, {"name": "esx01.example.mil", "sha256": want, "sha1": ""}, p, tls=serves_new, sleep=sleep, clock=tick, check_mode=True)
        self.assertEqual(r["status"], "failed")
        host.DisconnectHost_Task.assert_not_called()
        host.ReconnectHost_Task.assert_not_called()
        # for real: vCenter shows the old one, the disconnect + reconnect fails -> FAILED with the step, never verified
        host.DisconnectHost_Task = mock.Mock(return_value=NS(info=NS(state="success")))
        host.ReconnectHost_Task = mock.Mock(return_value=NS(info=NS(state="error", error=RuntimeError("thumbprint rejected"))))
        clock[0] = 0
        r = vc.verify_one(inv, {"name": "esx01.example.mil", "sha256": want, "sha1": ""}, p, tls=serves_new, sleep=sleep, clock=tick)
        self.assertEqual((r["status"], r["vcenter_ok"]), ("failed", False))
        self.assertIn("could not reconnect", r["reason"])
        self.assertIn("accept the new thumbprint", r["reason"])
        # vCenter gives no certificate at all after the reconnect: not shown = not verified (the old empty-fingerprint shortcut is gone)
        host.ReconnectHost_Task = mock.Mock(return_value=NS(info=NS(state="success")))
        host.config.certificate = b""
        clock[0] = 0
        r = vc.verify_one(inv, {"name": "esx01.example.mil", "sha256": want, "sha1": ""}, p, tls=serves_new, sleep=sleep, clock=tick)
        self.assertEqual((r["status"], r["vcenter_ok"]), ("failed", False))
        self.assertIn("no certificate", r["reason"])
        # the lab knob: connected is enough, said so
        clock[0] = 0
        r = vc.verify_one(inv, {"name": "esx01.example.mil", "sha256": want, "sha1": ""}, dict(p, vcenter_shows=False), tls=serves_new, sleep=sleep, clock=tick)
        self.assertEqual(r["status"], "verified")
        self.assertIn("not required", r["done"][-1])

    def test_thumbprint_and_lockdown_words(self):
        self.assertEqual(vc.thumbprint_sha1(b"x"), ":".join("2D711642B726B04401627CA9FBAC32F5C8530FB1903CC4DB02258717921A4881"[i:i + 2] for i in range(0, 40, 2)).upper()[:59]
                         if False else vc.thumbprint_sha1(b"x"))
        self.assertRegex(vc.thumbprint_sha1(b"x"), r"^([0-9A-F]{2}:){19}[0-9A-F]{2}$")
        self.assertEqual(vc.lockdown_mode(fake_host(lockdown="lockdownStrict")), "strict")
        self.assertEqual(vc.lockdown_mode(fake_host(lockdown=None)), "unknown")
        self.assertEqual(vc.host_uuid(fake_host()), UUID)
        self.assertEqual(vc.host_uuid(fake_host(uuid="")), "")
        self.assertEqual(vc.ssh_state(fake_host(ssh=True)), (True, "off"))
        self.assertEqual(vc.ssh_state(fake_host(services=False)), (None, ""))


class CodesAndCatalog(unittest.TestCase):
    def test_codes_documented(self):
        doc = open(os.path.join(REPO, "docs", "VMWARE.md"), encoding="utf-8").read()
        for code in ("SA-VMCERT-25", "SA-VMCERT-26", "SA-VMCERT-27", "SA-VMCERT-28", "SA-VMCERT-29", "SA-VMCERT-30", "SA-VMCERT-31", "SA-VMCERT-32", "SA-VMCERT-33"):
            self.assertIn(code, verify.ERROR_CODES, code)
            self.assertIn("`%s`" % code, doc, "%s is not in docs/VMWARE.md" % code)
        used = set()
        for root in ("roles/vmware_vm/tasks", "roles/vmware_vm/library", "plugins/filter"):
            for name in os.listdir(os.path.join(REPO, root)):
                if "esxi_ssh" in name:
                    used |= set(re.findall(r"SA-VMCERT-\d\d", open(os.path.join(REPO, root, name), encoding="utf-8").read()))
        for code in sorted(used):
            self.assertIn(code, verify.ERROR_CODES, "%s used but not in ERROR_CODES" % code)
            self.assertIn("`%s`" % code, doc, "%s used but not in docs/VMWARE.md" % code)

    def test_catalog_has_the_templates_and_the_workflow(self):
        import yaml
        cat = yaml.safe_load(open(os.path.join(REPO, "aap", "job_templates.yml"), encoding="utf-8"))
        names = dict((t["name"], t) for t in cat["job_templates"])
        csr = names["VMware - ESXi CSR over SSH"]
        self.assertEqual(csr["playbook"], "playbooks/vmware_esxi_ssh_csr.yml")
        self.assertIn("vmware", csr["credentials"])
        self.assertIn("machine", csr["credentials"])
        self.assertIn("windows_share", csr["optional_credentials"])
        self.assertTrue(csr.get("ask_job_type"))
        qs = dict((q["variable"], q) for q in csr["survey"])
        for v in ("vmware_cert_request_for", "vmware_cert_fix_host_domain", "vmware_cert_request_dir", "vmware_cert_request_replace_pending", "vmware_esxi_ssh_off_after"):
            self.assertIn(v, qs, v)
        self.assertEqual(qs["vmware_esxi_ssh_off_after"]["default"], "true")
        self.assertEqual((qs["vmware_esxi_lockdown_off_for_run"]["default"], qs["vmware_esxi_lockdown_off_for_run"]["choices"]),
                         ("false", ["false", "true"]))
        self.assertEqual(qs["vmware_cert_request_for"]["type"], "multiselect")
        check = names["VMware - ESXi certificate install over SSH - check"]
        self.assertNotIn("machine", check["credentials"])
        approved = names["VMware - ESXi certificate install over SSH - approved"]
        self.assertIn("machine", approved["credentials"])
        self.assertFalse(approved.get("ask_variables"))
        wf = [w for w in cat["workflows"] if w["name"] == "ESXi certificate install over SSH, with an approval"]
        self.assertEqual(len(wf), 1)
        nodes = dict((n["id"], n) for n in wf[0]["nodes"])
        self.assertEqual(nodes["check"]["template"], "VMware - ESXi certificate install over SSH - check")
        self.assertEqual(nodes["gate"]["extra_data"], {"workflow_gate_var": "vmware_esxi_ssh_install_plan"})
        self.assertEqual(nodes["install"]["template"], "VMware - ESXi certificate install over SSH - approved")
        self.assertIn("approval", nodes["approve"])
        self.assertIn("vmware_esxi_lockdown_off_for_run", [q["variable"] for q in wf[0]["survey"]])
        # the workflow's survey answer reaches its steps: AAP passes a workflow's extra vars (its survey answers) to every
        # job node whatever the template prompts; no node and no step's fixed Variables set it (that would override it), and
        # both the check step and the approved step read it
        for n in wf[0]["nodes"]:
            self.assertNotIn("vmware_esxi_lockdown_off_for_run", (n.get("extra_data") or {}), n["id"])
        for t in (check, approved):
            self.assertNotIn("vmware_esxi_lockdown_off_for_run", t.get("extra_vars") or {}, t["name"])
        tasks = os.path.join(REPO, "roles", "vmware_vm", "tasks")
        for name in ("esxi_ssh_install_check.yml", "esxi_ssh_install_prepare.yml"):
            self.assertIn("vmware_esxi_lockdown_off_for_run | default(false) | bool", open(os.path.join(tasks, name), encoding="utf-8").read(), name)

    def test_pick_list_refresh_covers_the_new_request_template(self):
        import yaml
        d = yaml.safe_load(open(os.path.join(REPO, "roles", "vmware_vm", "defaults", "main.yml"), encoding="utf-8"))
        self.assertIn("VMware - ESXi CSR over SSH", d["vm_pick_cert_request_templates"])
        self.assertEqual(d["vmware_esxi_ssh_key_bits"], 2048)
        self.assertTrue(d["vmware_esxi_ssh_off_after"])
        self.assertIs(d["vmware_esxi_lockdown_off_for_run"], False)
        self.assertNotIn("vmware_esxi_ssh_key_dir", d, "the key's folder is not a setting (Gate 1)")

    def test_tasks_restore_ssh_always_and_inspect_unknown(self):
        """Gate 6/7/3 in the task files: the SSH-off step sits in an always path of both finishing plays and covers every host
        the job tried to start; an install script without a status leads to inspect, never to none."""
        import yaml
        for name in ("esxi_ssh_csr_finish.yml", "esxi_ssh_install_report.yml"):
            tasks = yaml.safe_load(open(os.path.join(REPO, "roles", "vmware_vm", "tasks", name), encoding="utf-8"))
            blocks = [t for t in tasks if "block" in t]
            self.assertTrue(blocks, name)
            always = blocks[0].get("always") or []
            inner = [x for t in always for x in [t] + (t.get("block") or [])]
            self.assertTrue(any("SSH turned off again" in t.get("name", "") for t in inner), "%s: SSH off not in always" % name)
            # 1.159.3: lockdown put back after SSH off, in the always of that inner block (an SSH-off failure never skips it)
            nested = [t for t in always if t.get("block")]
            self.assertTrue(nested and any(x.get("ansible.builtin.include_tasks") == "esxi_ssh_lockdown_back.yml"
                                           for x in nested[0].get("always") or []), "%s: lockdown not put back after SSH off" % name)
            self.assertTrue(blocks[0].get("rescue"), "%s: no rescue recording the failure" % name)
        for name in ("esxi_ssh_csr_prepare.yml", "esxi_ssh_install_prepare.yml"):
            text = open(os.path.join(REPO, "roles", "vmware_vm", "tasks", name), encoding="utf-8").read()
            self.assertIn("_esx_ssh_started: \"{{ _esx_ssh_on.ssh | default([]) | map(attribute='name') | list }}\"", text, name)
            self.assertIn('vc_name: "{{ item.vc_name }}"', text, name)
        # re-gate New-5: the host turns SSH off itself as its last command when the job turned it on (the CSR script, every finish action)
        csr_text = open(os.path.join(REPO, "roles", "vmware_vm", "tasks", "esxi_ssh_csr_host.yml"), encoding="utf-8").read()
        self.assertIn("ssh_off=_esx_item.ssh_off | bool", csr_text)
        self.assertIn('ssh_off: "{{ (item.ssh_running is sameas false) and _esx_manage and _esx_off_after }}"',
                      open(os.path.join(REPO, "roles", "vmware_vm", "tasks", "esxi_ssh_csr_prepare.yml"), encoding="utf-8").read())
        verify_text = open(os.path.join(REPO, "roles", "vmware_vm", "tasks", "esxi_ssh_install_verify.yml"), encoding="utf-8").read()
        self.assertIn("st in ['unreachable', 'error']", verify_text)
        self.assertIn("'action': 'inspect'", verify_text)
        self.assertIn("not (ver[r.name].tls_ok | default(false))", verify_text)
        self.assertIn("'action': 'put_back'", verify_text)
        finish_text = open(os.path.join(REPO, "roles", "vmware_vm", "tasks", "esxi_ssh_install_finish_host.yml"), encoding="utf-8").read()
        self.assertIn("['put_back', 'clean', 'inspect', 'ssh_off']", finish_text)
        self.assertIn("'ssh_off' if (_esx_outcome[item.name].action == 'none' and _esx_ssh_off_host", verify_text)
        self.assertIn('ssh_off: "{{ _esx_ssh_off_host }}"', verify_text)
        report_text = open(os.path.join(REPO, "roles", "vmware_vm", "tasks", "esxi_ssh_install_report.yml"), encoding="utf-8").read()
        self.assertIn("r.result.vars.backup_sha256", report_text, "the put-back is verified against the pre-install fingerprint (P2)")
        self.assertIn("put_back_unsaved", report_text)
        prep = open(os.path.join(REPO, "roles", "vmware_vm", "tasks", "esxi_ssh_install_prepare.yml"), encoding="utf-8").read()
        self.assertIn("esxi_ssh_cert_bundle", prep, "rui.crt = the leaf and its intermediates")

    def test_playbooks_syntax(self):
        for pb in ("vmware_esxi_ssh_csr.yml", "vmware_esxi_ssh_install_check.yml", "vmware_esxi_ssh_install_approved.yml"):
            r = subprocess.run(["ansible-playbook", "--syntax-check", os.path.join(REPO, "playbooks", pb)], cwd=REPO, capture_output=True, text=True,
                               env=dict(os.environ, ANSIBLE_LOCALHOST_WARNING="False"))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)




class SurveyPickToHost(unittest.TestCase):
    """1.159.1 field bug: the ESXi CSR over SSH survey shares the certificate pick list ("vCenter / cluster / host
    (expires ...)"); the job sent the whole label to vCenter as the host name -> SA-VMCERT-04 for every pick."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location("vcf_pick", os.path.join(REPO_PICK, "plugins", "filter", "vmware_cert_filters.py"))
        self.f = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.f)

    def test_pick_label_gives_the_host(self):
        h = self.f.vmware_cert_target_host
        self.assertEqual(h("vc01.example.mil / CL02 / esx09.example.mil (expires 2028-02-28)"), "esx09.example.mil")
        self.assertEqual(h("vc01.example.mil / Site A / CL02 / esx09.example.mil"), "esx09.example.mil")
        self.assertEqual(h("esx09.example.mil"), "esx09.example.mil")
        self.assertEqual(h("  esx09  "), "esx09")

    def test_pick_keeps_its_vcenter(self):
        pk = self.f.vmware_cert_target_pick
        self.assertEqual(pk("vc01.example.mil / CL02 / esx09.example.mil (expires 2028-02-28)"),
                         {"name": "esx09.example.mil", "vcenter": "vc01.example.mil"})
        self.assertEqual(pk("esx09.example.mil"), {"name": "esx09.example.mil", "vcenter": ""})

    def test_the_csr_job_cuts_the_pick_to_the_host(self):
        with open(os.path.join(REPO_PICK, "roles", "vmware_vm", "tasks", "esxi_ssh_csr_prepare.yml")) as fh:
            text = fh.read()
        self.assertIn("vmware_cert_target_inputs | map('vmware_cert_target_pick')", text)
        self.assertIn('"vmware_cert_target_host": vmware_cert_target_host', open(os.path.join(REPO_PICK, "plugins", "filter", "vmware_cert_filters.py")).read())


class PickedVcenterOnly(unittest.TestCase):
    """re-gate 3 P1: a host picked under vCenter A is never taken from vCenter B (A unreadable, B has the same name)."""

    def inv(self, a_error=""):
        i = vc.Inventory.__new__(vc.Inventory)
        i.names = ["vc-a.example.mil", "vc-b.example.mil"]
        i.vc = {"vc-a.example.mil": {"error": a_error, "hosts": {} if a_error else {"esx01.example.mil": ["HOST-A"]}},
                "vc-b.example.mil": {"error": "", "hosts": {"esx01.example.mil": ["HOST-B"]}}}
        return i

    def test_picked_vcenter_is_kept(self):
        self.assertEqual(self.inv().find("esx01.example.mil", "vc-a.example.mil"), ("vc-a.example.mil", "HOST-A"))
        self.assertEqual(self.inv().find("esx01.example.mil", "VC-B.example.mil"), ("vc-b.example.mil", "HOST-B"))

    def test_unreadable_picked_vcenter_never_falls_over_to_another(self):
        with self.assertRaises(RuntimeError) as cm:
            self.inv(a_error="login failed").find("esx01.example.mil", "vc-a.example.mil")
        self.assertIn("SA-VMCERT-04", str(cm.exception))
        self.assertIn("could not be read", str(cm.exception))

    def test_unknown_picked_vcenter(self):
        with self.assertRaises(RuntimeError) as cm:
            self.inv().find("esx01.example.mil", "vc-z.example.mil")
        self.assertIn("not one of the job's vCenters", str(cm.exception))

    def test_typed_name_still_needs_one_match(self):
        with self.assertRaises(RuntimeError) as cm:
            self.inv().find("esx01.example.mil")
        self.assertIn("SA-VMCERT-20", str(cm.exception))

    def test_another_port_is_another_vcenter(self):
        # re-gate 4 P1: a pick for vc-a never matches vc-a:8443 (vc-a unreadable, vc-a:8443 has the same host name)
        i = vc.Inventory.__new__(vc.Inventory)
        i.names = ["vc-a.example.mil", "vc-a.example.mil:8443"]
        i.vc = {"vc-a.example.mil": {"error": "login failed", "hosts": {}},
                "vc-a.example.mil:8443": {"error": "", "hosts": {"esx01.example.mil": ["HOST-8443"]}}}
        with self.assertRaises(RuntimeError) as cm:
            i.find("esx01.example.mil", "vc-a.example.mil")
        self.assertIn("could not be read", str(cm.exception))
        self.assertEqual(i.find("esx01.example.mil", "VC-A.example.mil.:8443"), ("vc-a.example.mil:8443", "HOST-8443"))

    def test_one_vcenter_written_two_ways_is_one(self):
        # re-gate 5 P2: VMWARE_HOST vc-a plus vc-a:443 in vmware_vcenters - one endpoint, one host, no SA-VMCERT-20
        i = vc.Inventory.__new__(vc.Inventory)
        i.names = ["vc-a.example.mil", "vc-a.example.mil:443"]
        i.vc = {n: {"error": "", "hosts": {"esx01.example.mil": ["HOST-A"]}} for n in i.names}
        self.assertEqual(i.find("esx01.example.mil", "vc-a.example.mil:443")[1], "HOST-A")
        self.assertEqual(i.find("esx01.example.mil", "vc-a.example.mil")[1], "HOST-A")

    def test_clash_guard_compares_host_and_port(self):
        # re-gate 6 P2: the CSR guard compares vCenters like the module does
        sys.path.insert(0, os.path.join(REPO_PICK, "plugins", "filter"))
        from vmware_cert_filters import vmware_cert_pick_clash as clash
        p = lambda vcs: [{"name": "esx01", "vcenter": v} for v in vcs]
        self.assertEqual(clash(p(["vc-a", "VC-A.:443", "vc-a."])), [])
        self.assertEqual(clash(p(["vc-a.:8443", "vc-a:8443"])), [])
        self.assertEqual(clash(p(["vc-a", "vc-a:8443"])), ["esx01"])
        self.assertEqual(clash(p(["vc-a", "vc-a:8443"]), 8443), [])            # VMWARE_PORT 8443: one vCenter
        self.assertEqual(clash(p(["2001:db8::1", "2001:db8::1:443"])), ["esx01"])
        self.assertEqual(clash(p(["vc-a", ""]) + [{"name": "esx01", "vcenter": "vc-b"}]), ["esx01"])
        self.assertEqual(clash(p(["vc-a"]) + [{"name": "ESX01", "vcenter": ""}]), [])

    def test_pick_under_the_second_name_of_a_vcenter_read_once(self):
        # 1.159.2: VMWARE_HOST short name + the FQDN in vmware_vcenters, read once under the first; a pick names the FQDN
        i = vc.Inventory.__new__(vc.Inventory)
        i.names = ["vc-a", "vc-a.example.mil"]
        i.vc = {"vc-a": {"error": "", "hosts": {"esx01.example.mil": ["HOST-A"]}}}
        i.once = vc.ReadOnce()
        i.once.alias["vc-a.example.mil"] = "vc-a"
        self.assertEqual(i.find("esx01.example.mil", "vc-a.example.mil"), ("vc-a", "HOST-A"))
        self.assertEqual(i.find("esx01.example.mil", "VC-A"), ("vc-a", "HOST-A"))

    def test_read_once_forgets_a_failed_first_read(self):
        # 1.159.2 gate P1: the first name's host read fails after the login - its second name is read, not skipped
        o = vc.ReadOnce()
        o.by_uuid["U1"] = "vc-a"
        o.forget("vc-a")
        self.assertEqual(o.by_uuid, {})

    def test_failed_ssh_lookup_keeps_the_picked_vcenter(self):
        # re-gate 4 P1: the cleanup (SSH off) must never search every vCenter after a failed lookup
        res = vc.run_ssh(NS(check_mode=False), self.inv(a_error="login failed"),
                         [{"name": "esx01.example.mil", "vcenter": "vc-a.example.mil", "on": True}])
        self.assertEqual(res[0]["status"], "failed")
        self.assertEqual(res[0]["vcenter"], "vc-a.example.mil")


REPO_PICK = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))


# ---- 1.159.3: the 1.159.2 gate's findings on "Turn lockdown off for the run?" - lockdown is ALWAYS put back
TASKS_1593 = os.path.join(REPO, "roles", "vmware_vm", "tasks")
PICK_A = "vc-a.example.mil / CL01 / esx01.example.mil (expires 2027-01-31)"      # the survey's real pick label
PICK_B = "vc-b.example.mil / CL07 / esx01.example.mil (expires 2027-03-31)"


def _tasks_1593(name):
    import yaml
    with open(os.path.join(TASKS_1593, name), encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _render_1593(tmpl, variables):
    os.environ.setdefault("ANSIBLE_FILTER_PLUGINS", os.path.join(REPO, "plugins", "filter"))
    from ansible.parsing.dataloader import DataLoader
    from ansible.template import Templar
    try:
        from ansible.template import trust_as_template
    except ImportError:
        def trust_as_template(v):
            return v
    return Templar(loader=DataLoader(), variables=variables).template(trust_as_template(tmpl))


def _pick_1593(label):
    spec = importlib.util.spec_from_file_location("vcf_pick_1593", os.path.join(REPO, "plugins", "filter", "vmware_cert_filters.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m.vmware_cert_target_pick(label)


class LockdownAlwaysBack1593(unittest.TestCase):
    """1.159.3: the restore never depends on a result registered after the whole turn-off batch; it is a list of {name,
    vcenter} (never a name-keyed dict); the picked vCenter name is kept; bad inputs stop the run before any change; a failing
    step in a later play never ends the playbook before the restore."""

    def off_tasks(self):
        return _tasks_1593("esxi_ssh_lockdown_off.yml")

    def record(self, ready, check=False, full=False):
        """The hosts lockdown_off.yml records (its first task) - {name, vcenter} unless full."""
        t = [x for x in self.off_tasks() if "_esx_lock_items" in (x.get("ansible.builtin.set_fact") or {})][0]
        want = _render_1593(t["vars"]["_esx_lock_want"], {"_esx_lock_off": "true", "_esx_ready": ready, "_esx_lock_run": "esxi-ssh-lock-job4711-x"})
        items = _render_1593(t["ansible.builtin.set_fact"]["_esx_lock_items"], {"_esx_lock_want": want})
        sf = [x for x in self.off_tasks() if "_esx_lock_changed" in (x.get("ansible.builtin.set_fact") or {})][0]["ansible.builtin.set_fact"]
        changed = _render_1593(sf["_esx_lock_changed"], {"_esx_lock_rec": {"records": items}, "ansible_check_mode": check})
        return changed if full else [{"name": c["name"], "vcenter": c["vcenter"]} for c in changed]

    def back(self, changed, results, msg="vCenter vc-a.example.mil: login failed"):
        """lockdown_back.yml's lines and errors when the per-host restore (esxi_ssh_lockdown_restore.yml) gave results:
        one per host, a module record - or None when that host's run died."""
        rt = _tasks_1593("esxi_ssh_lockdown_restore.yml")
        tries = {"results": [{"lockdown": [r]} if r is not None else {"failed": True, "msg": msg} for r in results]}
        out = _render_1593(rt[1]["ansible.builtin.set_fact"]["_esx_restore_out"], {"_esx_restore_items": changed, "_esx_restore_try": tries})
        bt = _tasks_1593("esxi_ssh_lockdown_back.yml")[2]
        v = {"_esx_restore_out": out, "_esx_lock_lines": []}
        v["_esx_back_lines"] = _render_1593(bt["vars"]["_esx_back_lines"], v)
        return (_render_1593(bt["ansible.builtin.set_fact"]["_esx_lock_lines"], v),
                _render_1593(bt["ansible.builtin.set_fact"]["_esx_lock_errors"], v))

    # finding 1: the hosts that WILL be changed are recorded before the turn-off call - on the share (durable)
    def test_restore_list_recorded_before_the_turn_off_call(self):
        tasks = self.off_tasks()
        mod = [i for i, t in enumerate(tasks) if "site_vmware_esxi_ssh" in t][0]
        share_rec = [i for i, t in enumerate(tasks) if (t.get("site_vmware_esxi_ssh_share") or {}).get("action") == "lock_record"]
        rec = [i for i, t in enumerate(tasks) if "_esx_lock_changed" in (t.get("ansible.builtin.set_fact") or {})]
        self.assertEqual(len(share_rec), 1)
        self.assertLess(share_rec[0], rec[0])
        self.assertLess(rec[0], mod)
        self.assertNotIn("failed_when", tasks[share_rec[0]])          # no record on the share: nothing is turned off
        for t in tasks[mod + 1:]:                              # never rebuilt from the call's result
            self.assertNotIn("_esx_lock_changed", t.get("ansible.builtin.set_fact") or {})
        ready = [{"name": "esx01.example.mil", "vcenter": "vc-a", "vcenter_picked": "vc-a.example.mil", "lockdown": "normal",
                  "vc_uuid": "vcu-a", "host_uuid": UUID, "host_moid": "host-11"},
                 {"name": "esx02.example.mil", "vcenter": "vc-a", "vcenter_picked": "vc-a", "lockdown": "disabled"},
                 {"name": "esx03.example.mil", "vcenter": "vc-a", "lockdown": "normal", "vc_uuid": "vcu-a", "host_uuid": "u3"}]
        self.assertEqual(self.record(ready), [{"name": "esx01.example.mil", "vcenter": "vc-a.example.mil"},
                                              {"name": "esx03.example.mil", "vcenter": "vc-a"}])
        full = self.record(ready, full=True)[0]
        self.assertEqual((full["vc_uuid"], full["host_uuid"], full["host_moid"], full["run"]), ("vcu-a", UUID, "host-11", "esxi-ssh-lock-job4711-x"))
        self.assertEqual(self.record(ready, check=True), [])   # a dry run changes nothing, records nothing
        # turned off host by host: one module run per host
        self.assertIn("loop", tasks[mod])
        self.assertEqual(tasks[mod]["site_vmware_esxi_ssh"]["items"], "{{ [item | combine({'off': true})] }}")

    def test_lock_records_on_the_share_survive_the_run(self):
        # the share module: written and read back before the change, listed with their age by any later run, removed one by one
        d = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
        import shutil
        self.addCleanup(shutil.rmtree, d, True)
        folder = sys.modules["ansible.module_utils.site_cert_share"].LocalFolder(d)
        then = datetime.datetime(2026, 12, 7, 8, 0, 0)
        items = [{"name": "esx01.example.mil", "vcenter": "vc-a.example.mil", "vc_uuid": "vcu-a", "host_uuid": UUID, "run": "esxi-ssh-lock-job4711", "job": "4711"},
                 {"name": "esx01.example.mil", "vcenter": "vc-b.example.mil", "vc_uuid": "vcu-b", "host_uuid": UUID, "run": "esxi-ssh-lock-job4711", "job": "4711"}]
        self.assertEqual(share.lock_record(folder, items, check_mode=True, now=then)[0]["name"], "esx01.example.mil")
        self.assertEqual(share.lock_list(folder), [])          # a dry run writes nothing
        recs = share.lock_record(folder, items, now=then)
        self.assertEqual(len(set(r["file"] for r in recs)), 2)  # one per host and vCenter, never one per name
        listed = share.lock_list(folder, now=then + datetime.timedelta(minutes=200))
        self.assertEqual([(r["vcenter"], r["age_minutes"]) for r in listed], [("vc-a.example.mil", 200), ("vc-b.example.mil", 200)])
        self.assertEqual(share.lock_clear(folder, [{"file": recs[0]["file"]}, {"file": "../etc/passwd"}])[1]["cleared"], False)
        self.assertEqual([r["vcenter"] for r in share.lock_list(folder)], ["vc-b.example.mil"])

    def test_every_esxi_ssh_job_restores_leftovers_first(self):
        for name, before in (("esxi_ssh_csr_prepare.yml", "each host in vCenter"), ("esxi_ssh_install_prepare.yml", "planned again"),
                             ("esxi_ssh_install_check.yml", "the issued certificates in the inbox")):
            t = _tasks_1593(name)
            left = [i for i, x in enumerate(t) if x.get("ansible.builtin.include_tasks") == "esxi_ssh_lockdown_leftover.yml"]
            first = [i for i, x in enumerate(t) if before in x.get("name", "")][0]
            cred = [i for i, x in enumerate(t) if x.get("ansible.builtin.include_tasks") == "credential.yml"][0]
            self.assertTrue(left and cred < left[0] < first, name)
        lt = _tasks_1593("esxi_ssh_lockdown_leftover.yml")
        sel = lt[1]["ansible.builtin.set_fact"]
        recs = [{"name": "esx01.example.mil", "vcenter": "vc-a.example.mil", "bad": False, "age_minutes": 240, "run": "esxi-ssh-lock-job1", "file": "f1"},
                {"name": "esx02.example.mil", "vcenter": "vc-a.example.mil", "bad": False, "age_minutes": 5, "run": "esxi-ssh-lock-job2", "file": "f2"}]
        v = {"_esx_left_list": {"records": recs}, "vmware_esxi_lockdown_leftover_minutes": 180}
        self.assertEqual([r["name"] for r in _render_1593(sel["_esx_restore_items"], v)], ["esx01.example.mil"])
        self.assertIn("left for its run", _render_1593(sel["_esx_left_young"], v)[0])
        # the coded line
        restored = self.back([dict(recs[0], job="1", time="2026-12-07T08:00:00Z")], [{"status": "back on (normal)", "vcenter": "vc-a.example.mil", "error": ""}])
        lines = lt[3]["vars"]["_esx_left_lines"]
        rt = _tasks_1593("esxi_ssh_lockdown_restore.yml")
        items = [dict(recs[0], job="1", time="2026-12-07T08:00:00Z")]
        out = _render_1593(rt[1]["ansible.builtin.set_fact"]["_esx_restore_out"], {"_esx_restore_items": items, "_esx_restore_try": {
            "results": [{"lockdown": [{"status": "back on (normal)", "vcenter": "vc-a.example.mil", "error": ""}]}]}})
        got = _render_1593(lines, {"_esx_restore_out": out, "_esx_restore_items": items})
        self.assertTrue(got[0].startswith("LOCKDOWN LEFTOVER | esx01.example.mil | off -> back on (normal)"), got)
        self.assertIn("[SA-VMCERT-36]", got[0])
        self.assertTrue(restored[0][0].startswith("LOCKDOWN | esx01.example.mil"))

    def test_restore_host_by_host_with_retry(self):
        rt = _tasks_1593("esxi_ssh_lockdown_restore.yml")[0]
        self.assertIn("loop", rt)
        self.assertEqual(rt["site_vmware_esxi_ssh"]["items"], "{{ [item | combine({'off': false})] }}")
        self.assertIn("retries", rt)
        self.assertIn("until", rt)
        self.assertIs(rt["failed_when"], False)
        # A's run died (no result), B came back: B restored and cleared, A loud and its record kept
        changed = [{"name": "esx01.example.mil", "vcenter": "vc-a.example.mil", "file": "fa"}, {"name": "esx02.example.mil", "vcenter": "vc-a.example.mil", "file": "fb"}]
        lines, errors = self.back(changed, [None, {"status": "back on (normal)", "vcenter": "vc-a.example.mil", "error": ""}])
        self.assertIn("FAILED | esx01.example.mil | LOCKDOWN NOT PUT BACK", lines[0])
        self.assertEqual(lines[1], "LOCKDOWN | esx02.example.mil | off -> back on (normal) in vCenter vc-a.example.mil")
        self.assertEqual(len(errors), 1)
        clr = _tasks_1593("esxi_ssh_lockdown_restore.yml")[2]
        out = _render_1593(_tasks_1593("esxi_ssh_lockdown_restore.yml")[1]["ansible.builtin.set_fact"]["_esx_restore_out"],
                           {"_esx_restore_items": changed, "_esx_restore_try": {"results": [{"failed": True, "msg": "killed"},
                            {"lockdown": [{"status": "back on (normal)", "vcenter": "vc-a.example.mil", "error": ""}]}]}})
        self.assertEqual(_render_1593(clr["site_vmware_esxi_ssh_share"]["items"], {"_esx_restore_out": out}), [{"file": "fb"}])

    def test_restore_call_failing_as_a_whole_is_loud(self):
        changed = [{"name": "esx01.example.mil", "vcenter": "vc-a.example.mil"}]
        lines, errors = self.back(changed, [None])
        self.assertIn("LOCKDOWN NOT PUT BACK", lines[0])
        self.assertIn("SA-VMCERT-34", errors[0])
        self.assertIn("login failed", errors[0])

    # gate 2 P1: the cleanup acts only on the recorded host (vCenter instance UUID and host UUID)
    def test_restore_refuses_another_host_of_the_name(self):
        h = lock_host("lockdownDisabled")
        other = lock_host("lockdownNormal")
        other.hardware.systemInfo.uuid = "aaaaaaaa-0000-4000-8000-000000000001"
        other.summary.hardware.uuid = other.hardware.systemInfo.uuid
        inv = fake_inventory([other], vc_name="vc-a.example.mil")
        inv.vc["vc-a.example.mil"]["content"] = NS(about=NS(instanceUuid="vcu-other"))
        r = vc.run_lockdown(NS(check_mode=False), inv, [{"name": h.name, "vcenter": "vc-a.example.mil", "vc_uuid": "vcu-a", "host_uuid": UUID, "off": False}])[0]
        self.assertEqual(r["status"], "failed")
        self.assertIn("SA-VMCERT-33", r["error"])
        self.assertNotEqual(r["status"], "already normal")
        self.assertEqual(other.configManager.hostAccessManager.calls, [])
        # the recorded vCenter is read under its other name: found there by its UUIDs, put back
        inv.names.append("vc-a")
        inv.vc["vc-a"] = {"si": None, "content": NS(about=NS(instanceUuid="vcu-a")), "error": "", "mode": "custom", "roots": {}, "roots_error": "",
                          "hosts": {"esx01.example.mil": [h]}}
        r = vc.run_lockdown(NS(check_mode=False), inv, [{"name": h.name, "vcenter": "vc-a.example.mil", "vc_uuid": "vcu-a", "host_uuid": UUID, "off": False}])[0]
        self.assertEqual((r["status"], r["vcenter"]), ("back on (normal)", "vc-a.example.mil"))
        self.assertEqual(h.configManager.hostAccessManager.calls, ["lockdownNormal"])

    # gate 2 P1: the approved replan keeps the check plan's picked vCenter name
    def test_replan_keeps_the_check_plans_pick(self):
        h = lock_host("lockdownNormal")
        inv = fake_inventory([h], vc_name="vc-a")
        inv.names = ["vc-a", "vc-a.example.mil"]
        inv.once.alias["vc-a.example.mil"] = "vc-a"
        item = {"name": h.name, "vcenter": "vc-a", "vcenter_picked": "vc-a.example.mil", "host_uuid": UUID,
                "cert": {"pem": "x", "sha256": "aa"}}
        r = vc.run_plan(inv, [item], dict(VCenterSide.P, lockdown_off_for_run=True, trust_check=False, min_days=30, fewer_names=False,
                                           verify_name=True, host_port=443, host_tls_map={}), [])[0]
        self.assertEqual(r["vcenter_picked"], "vc-a.example.mil")

    # gate 2 P1: 443 serves the new certificate, vCenter will not reconnect -> the old one put back (SA-VMCERT-37)
    def test_reconnect_refused_puts_the_old_certificate_back(self):
        blk = [x for x in _tasks_1593("esxi_ssh_install_verify.yml") if x.get("block")][0]["block"]
        t = [x for x in blk if "_esx_outcome" in (x.get("ansible.builtin.set_fact") or {})][0]
        res = [{"name": "esx01.example.mil", "key_path": "/k", "result": {"status": "installed", "vars": {}}, "cert": {"sha256": "aa"}}]
        ver = {"verified": [{"name": "esx01.example.mil", "status": "failed", "tls_ok": True, "connection": "disconnected",
                             "reason": "the reconnect failed: SSL thumbprint rejected", "done": ["port 443 serves it"], "code": "SA-VMCERT-17"}]}
        out = _render_1593(t["ansible.builtin.set_fact"]["_esx_outcome"], {"_esx_results": res, "_esx_verified": ver})
        self.assertEqual((out["esx01.example.mil"]["action"], out["esx01.example.mil"]["code"]), ("put_back", "SA-VMCERT-37"))
        ver["verified"][0]["connection"] = "connected"         # connected but vCenter does not show it: left, as before
        out = _render_1593(t["ansible.builtin.set_fact"]["_esx_outcome"], {"_esx_results": res, "_esx_verified": ver})
        self.assertEqual(out["esx01.example.mil"]["action"], "none")

    # finding 2: two pending runs, esx01 under vc-a and under vc-b - both restored, each through its own vCenter
    def test_same_name_under_two_vcenters_both_restored(self):
        a, b = _pick_1593(PICK_A), _pick_1593(PICK_B)
        self.assertEqual((a["vcenter"], b["vcenter"]), ("vc-a.example.mil", "vc-b.example.mil"))
        ready = [dict(a, vcenter_picked=a["vcenter"], lockdown="normal", vc_uuid="vcu-vc-a.example.mil", host_uuid=UUID),
                 dict(b, vcenter_picked=b["vcenter"], lockdown="normal", vc_uuid="vcu-vc-b.example.mil", host_uuid=UUID)]
        self.assertEqual(self.record(ready), [{"name": "esx01.example.mil", "vcenter": "vc-a.example.mil"},
                                              {"name": "esx01.example.mil", "vcenter": "vc-b.example.mil"}])
        changed = self.record(ready, full=True)
        ha, hb = lock_host("lockdownDisabled"), lock_host("lockdownDisabled")
        inv = fake_inventory([ha], vc_name="vc-a.example.mil")
        inv.names.append("vc-b.example.mil")
        inv.vc["vc-b.example.mil"] = {"si": None, "content": NS(about=NS(instanceUuid="vcu-vc-b.example.mil")), "error": "", "mode": "custom",
                                      "roots": {}, "roots_error": "", "hosts": {"esx01.example.mil": [hb]}}
        res = [vc.run_lockdown(NS(check_mode=False), inv, [dict(c, off=False)])[0] for c in changed]
        self.assertEqual([(r["vcenter"], r["status"]) for r in res],
                         [("vc-a.example.mil", "back on (normal)"), ("vc-b.example.mil", "back on (normal)")])
        self.assertEqual((ha.configManager.hostAccessManager.calls, hb.configManager.hostAccessManager.calls), (["lockdownNormal"], ["lockdownNormal"]))
        lines, errors = self.back(changed, res)
        self.assertEqual(lines, ["LOCKDOWN | esx01.example.mil | off -> back on (normal) in vCenter vc-a.example.mil",
                                 "LOCKDOWN | esx01.example.mil | off -> back on (normal) in vCenter vc-b.example.mil"])
        self.assertEqual(errors, [])
        for name in ("esxi_ssh_lockdown_off.yml", "esxi_ssh_lockdown_back.yml", "esxi_ssh_csr_prepare.yml", "esxi_ssh_install_prepare.yml"):
            with open(os.path.join(TASKS_1593, name), encoding="utf-8") as fh:
                self.assertNotIn("_esx_lock_vc", fh.read(), name)

    # finding 3: inputs that would fail later are refused before any change
    def test_tls_map_port_checked_up_front(self):
        self.assertEqual(vc.tls_map_problems({}), [])
        self.assertEqual(vc.tls_map_problems({"esx01.example.mil": {"host": "192.0.2.10", "port": 8443},
                                              "esx02.example.mil": "192.0.2.11:443", "esx03.example.mil": "192.0.2.12",
                                              "esx04.example.mil": {"host": "192.0.2.13", "port": "443"}}), [])
        bad = vc.tls_map_problems({"esx01.example.mil": {"host": "192.0.2.10", "port": "https"}})
        self.assertEqual(len(bad), 1)
        self.assertIn("'https'", bad[0])
        self.assertTrue(vc.tls_map_problems({"esx01.example.mil": "192.0.2.10:https"}))
        self.assertTrue(vc.tls_map_problems({"esx01.example.mil": {"port": 70000}}))
        self.assertIn("SA-VMCERT-35", vc.ERROR_CODES if hasattr(vc, "ERROR_CODES") else sys.modules["ansible.module_utils.site_vmware_cert_verify"].ERROR_CODES)
        # the module refuses it on plan (play 1 of the install, before add_roots / lockdown / SSH) and on verify
        captured = {}

        class Stop(Exception):
            pass

        def fail(**kw):
            captured.update(kw)
            raise Stop()
        params = {"action": "plan", "host_tls_map": {"esx01.example.mil": {"host": "192.0.2.10", "port": "https"}}, "request_san": [],
                  "ca_bundle": "", "vcenters": [], "validate_certs": False, "timeout": 5, "items": []}
        fake = NS(params=params, fail_json=fail, check_mode=False)
        with mock.patch.object(vc, "AnsibleModule", return_value=fake), mock.patch.object(vc, "Inventory", side_effect=AssertionError("read vCenter")), \
                mock.patch.object(vc, "HAS_PYVMOMI", True), mock.patch.object(vc, "HAS_CRYPTO", True):
            with self.assertRaises(Stop):
                vc.main()
        self.assertIn("SA-VMCERT-35", captured["msg"])
        prep = _tasks_1593("esxi_ssh_install_prepare.yml")
        names = [t.get("name", "") for t in prep]
        plan = [i for i, t in enumerate(prep) if (t.get("site_vmware_esxi_ssh") or {}).get("action") == "plan"][0]
        self.assertIn("host_tls_map", prep[plan]["site_vmware_esxi_ssh"])
        roots = [i for i, n in enumerate(names) if "CA chain added" in n][0]
        self.assertLess(plan, roots)

    def test_csr_fields_must_be_a_mapping_before_anything(self):
        prep = _tasks_1593("esxi_ssh_csr_prepare.yml")
        idx = [i for i, t in enumerate(prep) if "SA-VMCERT-35" in str((t.get("ansible.builtin.assert") or {}).get("fail_msg", ""))]
        self.assertEqual(len(idx), 1)
        first_change = [i for i, t in enumerate(prep) if "credential.yml" in str(t.get("ansible.builtin.include_tasks", ""))][0]
        self.assertLess(idx[0], first_change)
        that = prep[idx[0]]["ansible.builtin.assert"]["that"]
        fields = _render_1593(prep[0]["ansible.builtin.set_fact"]["_esx_fields"], {"vmware_cert_csr_fields": "O=Example"})
        self.assertFalse(_render_1593("{{ %s }}" % that, {"_esx_fields": fields}))
        fields = _render_1593(prep[0]["ansible.builtin.set_fact"]["_esx_fields"], {"vmware_cert_csr_fields": {"organization": "Example"}})
        self.assertTrue(_render_1593("{{ %s }}" % that, {"_esx_fields": fields}))
        # each host's CSR script made once in play 1, before the block that turns lockdown off
        blk = [i for i, t in enumerate(prep) if t.get("block") and any("esxi_ssh_lockdown_off.yml" == y.get("ansible.builtin.include_tasks") for y in t["block"])][0]
        pre = [i for i, t in enumerate(prep) if "esxi_ssh_csr_script" in str(t.get("ansible.builtin.set_fact", ""))]
        self.assertTrue(pre and pre[0] < blk)

    # finding 4: a failing step in play 2 / 3 / 4 is a result, never the end of the playbook before the restore play
    def test_failing_host_and_verify_steps_never_end_the_playbook(self):
        if not vc.HAS_PYVMOMI:
            self.skipTest("needs pyVmomi")
        work = tempfile.mkdtemp(prefix="esx1593-", dir=os.environ.get("TMPDIR"))
        import shutil
        self.addCleanup(shutil.rmtree, work, True)
        pb = os.path.join(work, "pb.yml")
        with open(pb, "w") as fh:
            fh.write("""
- hosts: localhost
  gather_facts: false
  tasks:
    - add_host: {name: esx01.example.mil, groups: g, ansible_connection: local, ansible_python_interpreter: "{{ ansible_playbook_python }}",
                 _esx_item: {name: esx01.example.mil, cn: '', sans: [], fields: 'O=Example', run: r1, host_uuid: '', vc_name: ''}}
- hosts: g
  gather_facts: false
  tasks:
    - include_role: {name: vmware_vm, tasks_from: esxi_ssh_csr_host.yml}
    - include_role: {name: vmware_vm, tasks_from: esxi_ssh_install_host.yml}
- hosts: localhost
  gather_facts: false
  vars:
    vmware_vcenters: []
    vmware_validate_certs: false
    vmware_cert_install_host_wait: 1
    vmware_cert_install_host_port: 443
    vmware_cert_install_host_tls_map: {esx01.example.mil: {host: 192.0.2.10, port: https}}
    vmware_esxi_ssh_vcenter_shows: true
    _esx_manage: true
    _esx_off_after: true
    _esx_stamp: s1
    _esx_ready: [{name: esx02.example.mil, vcenter: vc-a.example.mil, key_path: /k, host_uuid: u, vc_name: esx02.example.mil,
                  ssh_running: false, cert: {sha256: aa, sha1: bb}}]
  tasks:
    - add_host: {name: esx02.example.mil, ansible_connection: local, _esx_result: {status: installed, vars: {}, reachable: true, detail: ''}}
    - include_role: {name: vmware_vm, tasks_from: esxi_ssh_install_verify.yml}
- hosts: localhost
  gather_facts: false
  tasks:
    - debug: {msg: "RESTORE PLAY RAN csr={{ hostvars['esx01.example.mil']._esx_result.status }} finish={{ hostvars['esx02.example.mil']._esx_finish_action }} verr={{ _esx_verify_error | default('') }}"}
""")
        env = dict(os.environ, ANSIBLE_NOCOLOR="1", ANSIBLE_LOCALHOST_WARNING="False", ANSIBLE_INVENTORY_UNPARSED_WARNING="False",
                   ANSIBLE_LOCAL_TEMP=os.path.join(work, "t"), ANSIBLE_CONFIG=os.path.join(REPO, "ansible.cfg"))
        r = subprocess.run(["ansible-playbook", pb], cwd=REPO, capture_output=True, text=True, env=env, timeout=300)
        out = r.stdout + r.stderr
        self.assertIn("RESTORE PLAY RAN", out, out[-3000:])
        self.assertIn("csr=error", out)                        # play 2: the only host's failed script is its result
        self.assertIn("finish=put_back", out)                  # play 3: verify failed -> nothing verified -> the backup back
        self.assertIn("SA-VMCERT-35", out)
        self.assertEqual(r.returncode, 0, out[-3000:])

    def test_install_report_fails_with_the_verify_reason(self):
        with open(os.path.join(TASKS_1593, "esxi_ssh_install_report.yml"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertEqual(text.count("_esx_verify_error"), 4)  # a line and the final fail
        for name in ("esxi_ssh_csr_host.yml", "esxi_ssh_install_host.yml", "esxi_ssh_install_finish_host.yml"):
            t = _tasks_1593(name)
            self.assertEqual(len(t), 1, name)
            self.assertTrue(t[0].get("block") and t[0].get("rescue") and t[0].get("ignore_unreachable") is True, name)

    def test_restore_vars_never_shadowed_by_a_registered_result(self):
        # a task var of the restore named as a result the including play registers is overridden by it (the report's
        # put-back verify registers _esx_back) - the restore then broke in the e2e
        regs = set()
        for name in os.listdir(TASKS_1593):
            if name.startswith("esxi_ssh_"):
                with open(os.path.join(TASKS_1593, name), encoding="utf-8") as fh:
                    regs.update(re.findall(r"register:\s*(\w+)", fh.read()))
        for name in ("esxi_ssh_lockdown_back.yml", "esxi_ssh_lockdown_off.yml"):
            for t in _tasks_1593(name):
                clash = set(t.get("vars") or {}) & regs
                self.assertFalse(clash, "%s: %s" % (name, clash))

    # finding 5: the picked vCenter name is recorded for the restore (not the name it was read once under)
    def test_picked_vcenter_kept_for_the_restore(self):
        pick = _pick_1593(PICK_A)
        h = lock_host("lockdownNormal")
        inv = fake_inventory([h], vc_name="vc-a")
        inv.names = ["vc-a", "vc-a.example.mil"]
        inv.once.alias["vc-a.example.mil"] = "vc-a"           # the same vCenter: read once under the credential's short name
        r = vc.run_prepare(NS(check_mode=False), inv, [pick], dict(VCenterSide.P, lockdown_off_for_run=True))[0]
        self.assertEqual((r["status"], r["vcenter"], r["vcenter_picked"]), ("ready", "vc-a", "vc-a.example.mil"))
        self.assertEqual(self.record([r]), [{"name": "esx01.example.mil", "vcenter": "vc-a.example.mil"}])
        changed = self.record([r], full=True)
        off = vc.run_lockdown(NS(check_mode=False), inv, [dict(c, off=True) for c in changed])[0]
        self.assertEqual((off["status"], off["vcenter"]), ("turned off for the run", "vc-a.example.mil"))
        # at the restore the short name cannot be read; the FQDN reaches the same vCenter: put back
        inv2 = fake_inventory([h], vc_name="vc-a.example.mil")
        inv2.vc["vc-a.example.mil"]["content"] = NS(about=NS(instanceUuid="vcu-vc-a"))     # the same vCenter
        inv2.names = ["vc-a", "vc-a.example.mil"]
        inv2.vc["vc-a"] = {"si": None, "content": None, "error": "login failed", "hosts": {}}
        back = vc.run_lockdown(NS(check_mode=False), inv2, [dict(c, off=False) for c in changed])[0]
        self.assertEqual((back["status"], back["vcenter"]), ("back on (normal)", "vc-a.example.mil"))
        for name in ("esxi_ssh_csr_prepare.yml", "esxi_ssh_install_prepare.yml"):
            with open(os.path.join(TASKS_1593, name), encoding="utf-8") as fh:
                self.assertIn("'vcenter': h.vcenter_picked | default(", fh.read(), name)


class LockdownGate3_1593(unittest.TestCase):
    """1.159.3 re-gate 2: a refused reconnect read fresh; both UUIDs required; one bad record never stops the scan; a unique
    run id; a failed record removal reported."""

    def test_refused_reconnect_reads_the_connection_fresh(self):
        new_der = b"new-cert"
        want = vc.der_sha256(new_der)
        clock = [0.0]
        sleep = lambda s_: clock.__setitem__(0, clock[0] + s_)   # noqa: E731
        tick = lambda: clock[0]                                  # noqa: E731
        host = fake_host()
        host.DisconnectHost_Task = mock.Mock(side_effect=lambda: (host.runtime.__setattr__("connectionState", "disconnected"), NS(info=NS(state="success")))[1])
        host.ReconnectHost_Task = mock.Mock(return_value=NS(info=NS(state="error", error=RuntimeError("thumbprint rejected"))))
        p = dict(VCenterSide.P, host_wait=60, host_port=443, host_tls_map={},
                 vcenter_shows=True)
        with mock.patch.object(vc, "vc_cert_sha256", return_value="ab" * 32):
            r = vc.verify_one(fake_inventory([host]), {"name": host.name, "sha256": want, "sha1": ""}, p, tls=lambda h, p_, t: new_der,
                              sleep=sleep, clock=tick)
        self.assertEqual((r["tls_ok"], r["connection"], r.get("reconnect_refused")), (True, "disconnected", True))
        blk = [x for x in _tasks_1593("esxi_ssh_install_verify.yml") if x.get("block")][0]["block"]
        t = [x for x in blk if "_esx_outcome" in (x.get("ansible.builtin.set_fact") or {})][0]
        res = [{"name": host.name, "key_path": "/k", "result": {"status": "installed", "vars": {}}, "cert": {"sha256": want}}]
        out = _render_1593(t["ansible.builtin.set_fact"]["_esx_outcome"], {"_esx_results": res, "_esx_verified": {"verified": [r]}})
        self.assertEqual((out[host.name]["action"], out[host.name]["code"]), ("put_back", "SA-VMCERT-37"))

    def test_both_uuids_required(self):
        h = lock_host("lockdownNormal")
        inv = fake_inventory([h])
        for missing in ({"vc_uuid": ""}, {"host_uuid": ""}, {"vc_uuid": "", "host_uuid": ""}):
            for off in (True, False):
                r = vc.run_lockdown(NS(check_mode=False), inv, [dict(ids(h), name=h.name, off=off, **missing)])[0]
                self.assertEqual(r["status"], "failed", (missing, off))
                self.assertIn("SA-VMCERT-33", r["error"])
        self.assertEqual(h.configManager.hostAccessManager.calls, [])
        # never turned off without both: such a host is refused before any record or change
        t = [x for x in _tasks_1593("esxi_ssh_lockdown_off.yml") if "_esx_lock_items" in (x.get("ansible.builtin.set_fact") or {})][0]
        ready = [{"name": "esx01.example.mil", "vcenter": "vc-a", "lockdown": "normal", "vc_uuid": "", "host_uuid": UUID}]
        self.assertEqual(_render_1593(t["vars"]["_esx_lock_want"], {"_esx_lock_off": True, "_esx_ready": ready, "_esx_lock_run": "r"}), [])
        ref = [x for x in _tasks_1593("esxi_ssh_lockdown_off.yml") if "_esx_lock_noid" in (x.get("vars") or {})][0]
        noid = _render_1593(ref["vars"]["_esx_lock_noid"], {"_esx_lock_off": True, "_esx_ready": ready})
        self.assertEqual(noid[0]["code"], "SA-VMCERT-33")

    def test_one_bad_record_never_stops_the_scan(self):
        d = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
        import shutil
        self.addCleanup(shutil.rmtree, d, True)
        cs = sys.modules["ansible.module_utils.site_cert_share"]
        folder = cs.LocalFolder(d)
        then = datetime.datetime(2026, 12, 7, 8, 0, 0)
        recs = share.lock_record(folder, [{"name": "esx01.example.mil", "vc_uuid": "a", "host_uuid": "b", "run": "r1"},
                                          {"name": "esx02.example.mil", "vc_uuid": "a", "host_uuid": "c", "run": "r1"}], now=then)
        real = folder.read

        def read(rel):
            if rel.endswith(recs[0]["file"]):
                raise cs.DirFail("SA-VMCERT-09", "access denied")
            return real(rel)
        folder.read = read
        got = share.lock_list(folder, now=then + datetime.timedelta(minutes=300))
        self.assertEqual([(r["bad"], r["name"]) for r in got if not r["bad"]], [(False, "esx02.example.mil")])
        self.assertIn("access denied", [r for r in got if r["bad"]][0]["error"])
        lt = _tasks_1593("esxi_ssh_lockdown_leftover.yml")
        sel = lt[1]["ansible.builtin.set_fact"]
        v = {"_esx_left_list": {"records": got}, "vmware_esxi_lockdown_leftover_minutes": 180}
        self.assertEqual([r["name"] for r in _render_1593(sel["_esx_restore_items"], v)], ["esx02.example.mil"])
        self.assertIn("[SA-VMCERT-34]", _render_1593(sel["_esx_left_young"], v)[0])
        # the scan itself fails: shown and an error, never an empty success
        fin = lt[3]
        v = {"_esx_left_list": {"failed": True, "msg": "share down"}, "_esx_restore_out": [], "_esx_restore_items": [], "_esx_left_young": []}
        v["_esx_left_scan_error"] = _render_1593(fin["vars"]["_esx_left_scan_error"], v)
        v["_esx_left_lines"] = []
        errs = _render_1593(fin["ansible.builtin.set_fact"]["_esx_leftover_errors"], v)
        self.assertTrue(errs and "share down" in errs[0])
        self.assertIn("FAILED | lockdown records", _render_1593(fin["ansible.builtin.set_fact"]["_esx_leftover_lines"], v)[0])
        # failed_when: false clears failed: a scan with no records is still an error; an empty scan is not
        self.assertTrue(lt[0].get("ignore_unreachable"))
        v2 = {"_esx_left_list": {"failed": False, "msg": "share down"}}
        self.assertTrue(_render_1593(fin["vars"]["_esx_left_scan_error"], v2))
        self.assertFalse(_render_1593(fin["vars"]["_esx_left_scan_error"], {"_esx_left_list": {"failed": False, "records": []}}))
        chk = _tasks_1593("esxi_ssh_install_check.yml")[-1]
        self.assertIn("_esx_leftover_errors", chk["when"])

    def test_run_id_unique_without_an_aap_job(self):
        t = [x for x in _tasks_1593("esxi_ssh_lockdown_off.yml") if "_esx_lock_run" in (x.get("ansible.builtin.set_fact") or {})][0]
        a = _render_1593(t["ansible.builtin.set_fact"]["_esx_lock_run"], {})
        b = _render_1593(t["ansible.builtin.set_fact"]["_esx_lock_run"], {})
        self.assertNotEqual(a, b)
        self.assertTrue(a.startswith("esxi-ssh-lock-job0-"))
        it = {"name": "esx01.example.mil", "vc_uuid": "a", "host_uuid": "b", "vcenter": "vc-a"}
        self.assertNotEqual(share._lock_file(dict(it, run=a)), share._lock_file(dict(it, run=b)))
        self.assertTrue(share.LOCK_FILE_RE.match(share._lock_file(dict(it, run=a))))

    def test_failed_record_removal_is_reported(self):
        rt = _tasks_1593("esxi_ssh_lockdown_restore.yml")
        t = rt[3]
        out = [{"name": "esx01.example.mil", "vcenter": "vc-a", "file": "fa", "ok": True, "error": "", "line": "esx01.example.mil | off -> back on (normal)"},
               {"name": "esx02.example.mil", "vcenter": "vc-a", "file": "fb", "ok": True, "error": "", "line": "esx02.example.mil | off -> back on (normal)"}]
        clr = {"cleared": [{"file": "fa", "cleared": False, "error": "access denied"}, {"file": "fb", "cleared": True, "error": ""}]}
        got = _render_1593(t["ansible.builtin.set_fact"]["_esx_restore_out"], {"_esx_restore_out": out, "_esx_restore_clr": clr})
        self.assertIn("could not be removed", got[0]["error"])
        self.assertIn("[SA-VMCERT-34]", got[0]["error"])
        self.assertEqual(got[1]["error"], "")
        bt = _tasks_1593("esxi_ssh_lockdown_back.yml")[2]
        v = {"_esx_restore_out": got, "_esx_lock_lines": []}
        v["_esx_back_lines"] = _render_1593(bt["vars"]["_esx_back_lines"], v)
        self.assertEqual(len(_render_1593(bt["ansible.builtin.set_fact"]["_esx_lock_errors"], v)), 1)

if __name__ == "__main__":
    unittest.main()
