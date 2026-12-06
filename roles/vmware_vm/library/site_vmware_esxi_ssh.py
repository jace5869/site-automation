#!/usr/bin/python
# -*- coding: utf-8 -*-
"""The vCenter side of the ESXi certificate over SSH (1.157.0): which hosts may be worked on (connected, lockdown
off - or, asked (1.159.3), normal lockdown turned off for the run and back on - the names their certificate must
carry), the SSH service turned on for the run and back off, the install
planned (vpxd.certmgmt.mode custom, the CA chain in vCenter's trusted roots), the result verified (port 443 serves
the new certificate; vCenter connected to the host and showing it). The SSH work itself is done by the playbook
with ansible.builtin.raw and the AAP Machine credential (plugins/filter/esxi_ssh_filters.py)."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

DOCUMENTATION = r'''
module: site_vmware_esxi_ssh
short_description: vCenter's part of the ESXi certificate made and installed over SSH
description:
  - C(prepare) - for each ESXi host named in items ({name}): found once in the job's vCenters and connected (SA-VMCERT-04,
    SA-VMCERT-20; a vCenter's own name is refused, SA-VMCERT-31), lockdown mode off (SA-VMCERT-25; lockdown_off_for_run: normal
    lockdown is let through, to be turned off by the lockdown action - strict never), the
    SSH service's state (recorded, so a host whose SSH was on stays on), the CN and SANs its certificate must carry
    (CN = its FQDN; vmware_cert_request_san kinds; fix_host_domain as the request job). Reads only (fix_host_domain
    may set a missing DNS domain, as the request job does; not in check mode).
  - C(ssh) - items ({vcenter, name, on}) - the SSH service (TSM-SSH) started or stopped through vCenter. Check mode changes nothing.
  - C(lockdown) - items ({name, off}) - 1.159.3: off true = a host in NORMAL lockdown turned out of it through vCenter for the run
    (HostAccessManager.ChangeLockdownMode, privilege Host.Config.Settings; strict or unknown refused SA-VMCERT-25, a host out
    of lockdown never touched); off false = put back to normal (only from disabled), read back. SA-VMCERT-34 when the change
    does not hold. Check mode changes nothing ("would turn lockdown off for the run").
  - C(plan) - items (the share module's matched certificates) - what installing each would do, or why not: the host's state
    as prepare reads it, vpxd.certmgmt.mode must be custom (SA-VMCERT-16), the certificate verified once more (key, names,
    validity, chain), the CA chain to add to vCenter's trusted roots when missing (SA-VMCERT-15). Reads only.
  - C(add_roots) - items ({vcenter, chain}) - the CA chain added to vCenter's trusted roots. Check mode changes nothing.
  - C(verify) - items ({name, sha256, sha1, vcenter}) - port 443 must serve the certificate sha256 (host_tls_map / host_port),
    the host reconnected in vCenter when it dropped (with the new thumbprint), and vCenter must show the certificate
    (vcenter_shows). Waits host_wait seconds at most. Changes nothing but the reconnect.
  - vCenter's address and account come from VMWARE_HOST, VMWARE_USER, VMWARE_PASSWORD (and VMWARE_PORT), as a
    "VMware vCenter" credential in AAP gives them.
options:
  action: {description: prepare, ssh, lockdown, plan, add_roots or verify., type: str, choices: [prepare, ssh, lockdown, plan, add_roots, verify], default: prepare}
  lockdown_off_for_run: {description: "prepare and plan: a host in normal lockdown is not refused - the job turns lockdown off for the run (vmware_esxi_lockdown_off_for_run)."., type: bool, default: false}
  items: {description: The hosts (one dict each, see the action)., type: list, elements: dict, default: []}
  vcenters: {description: More vCenters besides the credential's (same account; name or name:port)., type: list, elements: str, default: []}
  manage_ssh: {description: "prepare: the SSH service's state must be readable (false: SSH is managed elsewhere and assumed on)."., type: bool, default: true}
  request_san: {description: "SAN kinds the CSR must carry: fqdn, short, ip - or [host] alone (the names the host gives, unchecked).", type: list, elements: str, default: [fqdn, short, ip]}
  fix_host_domain: {description: Before the CSR, set a missing DNS domain from the host's vCenter FQDN (as the request job)., type: bool, default: true}
  vcenter_shows: {description: "verify: vCenter must show the new certificate (false: connected is enough; what it shows is reported)."., type: bool, default: true}
  host_wait: {description: "verify: seconds until port 443 serves the certificate and vCenter shows the host connected.", type: int, default: 300}
  host_port: {description: The TLS port verified on the hosts., type: int, default: 443}
  host_tls_map: {description: "Per host, where to read its TLS certificate instead (address or address:port) - a lab, a NAT.", type: dict, default: {}}
  trust_check: {description: "plan: verify the CA chain and plan adding it to vCenter's trusted roots when missing.", type: bool, default: true}
  ca_bundle: {description: A CA bundle (.p7b or .pem) the chain may come from (cert_install_ca_bundle)., type: str, default: ''}
  min_days: {description: The certificate must be valid this many days at least., type: int, default: 30}
  fewer_names: {description: Allow a certificate with fewer names than the CSR asked for., type: bool, default: false}
  verify_name: {description: The certificate's CN and SANs must name the host., type: bool, default: true}
  validate_certs: {description: Check vCenter's certificate for the API calls., type: bool, default: true}
  timeout: {description: Seconds for one connection., type: int, default: 30}
author: site automation
'''

RETURN = r'''
hosts:
  description: (prepare) One record per host - ready or refused, with its state and the names planned.
  type: list
  returned: success
plan:
  description: (plan) One record per certificate - ready, held or failed, with steps and notes.
  type: list
  returned: success
lockdown:
  description: (lockdown) One record per host - name, vcenter, off, before, after, changed, status, error.
  type: list
  returned: success
ssh:
  description: (ssh) One record per host - the service's state before and after.
  type: list
  returned: success
verified:
  description: (verify) One record per host - verified or failed, with what was seen.
  type: list
  returned: success
vcenters:
  description: One status per vCenter (name, ok, error, note; same_as - a second name of a vCenter already read).
  type: list
  returned: success
info:
  description: One line per vCenter given under a second name ("vc01 is the same vCenter as vc01.example.mil - read once").
  type: list
  returned: success
'''

import base64
import hashlib
import json
import os
import re
import socket
import ssl
import sys
import time

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.site_vcenters import ReadOnce, connect, disconnect, host_port, same_note, vcenter_list
from ansible.module_utils.six.moves.urllib import error as urlerror
from ansible.module_utils.six.moves.urllib import request as urlrequest

try:
    from ansible.module_utils.site_vmware_cert_verify import (
        HAS_CRYPTO, coded_error, describe_cert, load_ca_bundle, utcnow, verify_cert_for_host)
    from ansible.module_utils.site_esxi_names import _esxi_fix_host_domain, _esxi_required_sans, _ip
except ImportError:
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "plugins", "module_utils"))
    from site_vmware_cert_verify import (  # type: ignore
        HAS_CRYPTO, coded_error, describe_cert, load_ca_bundle, utcnow, verify_cert_for_host)
    from site_esxi_names import _esxi_fix_host_domain, _esxi_required_sans, _ip  # type: ignore

try:
    from ansible.module_utils.site_vmware_maint import _safe_attr, fault_text
except ImportError:                                      # the tests: the role's module_utils by path
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "module_utils"))
    from site_vmware_maint import _safe_attr, fault_text  # type: ignore

try:
    from pyVmomi import vim, vmodl
    HAS_PYVMOMI = True
except ImportError:
    HAS_PYVMOMI = False

try:
    from cryptography import x509
except ImportError:
    x509 = None

MODE_KEY = "vpxd.certmgmt.mode"
ROOTS_PATH = "/vcenter/certificate-management/vcenter/trusted-root-chains"
SSH_SERVICE = "TSM-SSH"
REQUEST_SAN = ("fqdn", "short", "ip")
LOCKDOWN = {"lockdownDisabled": "disabled", "lockdownNormal": "normal", "lockdownStrict": "strict"}
ZERO_UUID = "00000000-0000-0000-0000-000000000000"
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
POLL = 5
CODE_RE = re.compile(r"SA-VMCERT-\d\d")


def code_of(text, default="SA-VMCERT-08"):
    m = CODE_RE.search(str(text or ""))
    return m.group(0) if m else default


# ---- small helpers --------------------------------------------------------------------------------------------
def tls_der(host, port, timeout):
    """The DER certificate a TLS port serves, read without checking it."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with socket.create_connection((host, port), timeout=timeout) as raw:
        with ctx.wrap_socket(raw, server_hostname=None if _ip(host) else host) as s:
            return s.getpeercert(binary_form=True)


def der_sha256(der):
    return hashlib.sha256(der).hexdigest()


def pem_to_der(pem):
    body = "".join(line for line in str(pem).splitlines() if line and not line.startswith("-----"))
    return base64.b64decode(body)


def thumbprint_sha1(der):
    """The host's SSL thumbprint as vCenter writes it (AA:BB:...)."""
    h = hashlib.sha1(der).hexdigest().upper()
    return ":".join(h[i:i + 2] for i in range(0, len(h), 2))


def tls_endpoint(name, default_port, host_tls_map):
    entry = (host_tls_map or {}).get(name)
    if isinstance(entry, dict):
        return str(entry.get("host") or name), int(entry.get("port") or default_port or 443)
    if entry:
        text = str(entry)
        if text.count(":") == 1 and text.rsplit(":", 1)[1].isdigit():
            return text.rsplit(":", 1)[0], int(text.rsplit(":", 1)[1])
        return text, int(default_port or 443)
    return name, int(default_port or 443)


def tls_map_problems(host_tls_map):
    """1.159.3: vmware_cert_install_host_tls_map checked BEFORE anything is changed (a port 'https' stopped the install's
    verification after the certificate was written - lockdown and SSH were left as the run had set them). An entry is an
    address, address:port, or {host, port}; a port is a whole number 1-65535. -> list of problems ('' when fine)."""
    out = []
    if host_tls_map in (None, ""):
        return out
    if not isinstance(host_tls_map, dict):
        return ["it is not a mapping of host name to address (%r)" % (host_tls_map,)]
    for name, entry in host_tls_map.items():
        port = None
        if isinstance(entry, dict):
            port = entry.get("port")
            if port in (None, ""):
                continue
        elif isinstance(entry, str):
            text = entry.strip()
            if text.count(":") != 1:
                continue                                # a name, or an IPv6 address: the default port
            port = text.rsplit(":", 1)[1]
        elif entry in (None, ""):
            continue
        else:
            out.append("%s: %r is not an address, address:port or {host, port}" % (name, entry))
            continue
        try:
            ok = not isinstance(port, bool) and str(port).strip().isdigit() and 1 <= int(str(port).strip()) <= 65535
        except ValueError:
            ok = False
        if not ok:
            out.append("%s: port %r is not a whole number 1-65535" % (name, port))
    return out


def error_text(d):
    if isinstance(d, dict):
        for k in ("messages", "error_message", "message"):
            v = d.get(k)
            if isinstance(v, list) and v and isinstance(v[0], dict):
                return str(v[0].get("default_message") or v[0])
            if v:
                return str(v)
    return str(d)[:300]


class Api(object):
    """vCenter's REST API with the credential's account: the trusted root chains (as site_vmware_cert_install)."""

    def __init__(self, host, port, validate_certs, timeout):
        self.base = "https://%s:%d" % ("[%s]" % host if ":" in host else host, port)
        self.timeout = timeout
        self.ctx = ssl.create_default_context()
        if not validate_certs:
            self.ctx.check_hostname = False
            self.ctx.verify_mode = ssl.CERT_NONE
        self.token, self.old = "", False

    def call(self, method, path, body=None, auth=False):
        headers = {"Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if auth:
            pair = "%s:%s" % (os.environ.get("VMWARE_USER", ""), os.environ.get("VMWARE_PASSWORD", ""))
            headers["Authorization"] = "Basic " + base64.b64encode(pair.encode("utf-8")).decode("ascii")
        elif self.token:
            headers["vmware-api-session-id"] = self.token
        req = urlrequest.Request(self.base + path, data=data, headers=headers)
        req.get_method = lambda: method
        try:
            resp = urlrequest.urlopen(req, timeout=self.timeout, context=self.ctx)
            try:
                code, raw = resp.getcode(), resp.read()
            finally:
                resp.close()
        except urlerror.HTTPError as e:
            try:
                code, raw = e.code, e.read()
            finally:
                e.close()
        try:
            return code, json.loads(raw.decode("utf-8")) if raw else None
        except ValueError:
            return code, raw.decode("utf-8", "replace")[:300]

    def path(self, p):
        return ("/rest" if self.old else "/api") + p

    def value(self, d):
        return d.get("value") if self.old and isinstance(d, dict) and "value" in d else d

    def login(self, name):
        code, d = self.call("POST", "/api/session", auth=True)
        if code == 404:
            self.old = True
            code, d = self.call("POST", "/rest/com/vmware/cis/session", auth=True)
            d = d.get("value") if isinstance(d, dict) else d
        if code in (401, 403):
            raise RuntimeError("vCenter %s refused the login to its API (HTTP %d) - the VMware vCenter credential's user "
                               "name (name@domain) or password" % (name, code))
        if code not in (200, 201) or not isinstance(d, str) or not d:
            raise RuntimeError("vCenter %s: no API session (HTTP %s: %s)" % (name, code, error_text(d)))
        self.token = d

    def logout(self):
        if self.token:
            try:
                self.call("DELETE", "/rest/com/vmware/cis/session" if self.old else "/api/session")
            except Exception:                   # noqa: BLE001
                pass
            self.token = ""

    def trusted_roots(self, name):
        """The certificates in vCenter's trusted root chains keyed by SHA-256."""
        code, d = self.call("GET", self.path(ROOTS_PATH))
        if code == 404:
            raise RuntimeError("vCenter %s has no certificate API (%s, HTTP 404)" % (name, ROOTS_PATH))
        if code in (401, 403):
            raise RuntimeError("vCenter %s refused to list its trusted roots (HTTP %d): the account needs Certificate "
                               "Management (CAAdmins, or the privilege as a Global Permission)" % (name, code))
        if code != 200 or not isinstance(self.value(d), list):
            raise RuntimeError("vCenter %s: its trusted roots could not be read (HTTP %s: %s)" % (name, code, error_text(d)))
        out = {}
        for ch in self.value(d):
            cid = ch.get("chain") if isinstance(ch, dict) else ch
            code, one = self.call("GET", self.path(ROOTS_PATH + "/" + str(cid)))
            one = self.value(one)
            if code != 200 or not isinstance(one, dict):
                raise RuntimeError("vCenter %s: its trusted root chain %s could not be read (HTTP %s)" % (name, cid, code))
            for pem in ((one.get("cert_chain") or {}).get("cert_chain") or []):
                try:
                    out[der_sha256(pem_to_der(pem))] = pem
                except Exception:               # noqa: BLE001
                    pass
        return out

    def add_roots(self, name, pems):
        body = {"cert_chain": {"cert_chain": list(pems)}}
        code, d = self.call("POST", self.path(ROOTS_PATH), {"spec": body} if self.old else body)
        if code in (401, 403):
            raise RuntimeError("vCenter %s refused to add the CA chain to its trusted roots (HTTP %d): the account needs "
                               "Certificate Management (CAAdmins, or the privilege as a Global Permission)" % (name, code))
        if code not in (200, 201, 204):
            raise RuntimeError("vCenter %s did not add the CA chain to its trusted roots (HTTP %s: %s)" % (name, code, error_text(d)))


# ---- the hosts, through vCenter ---------------------------------------------------------------------------------
def prop(host, content, path):
    """One property of the host through the PropertyCollector (config.lockdownMode, hardware.systemInfo.uuid, ...), else
    by attribute; None when vCenter does not give it."""
    if content is not None and getattr(content, "propertyCollector", None) is not None:
        try:
            pc = vmodl.query.PropertyCollector
            spec = pc.FilterSpec(objectSet=[pc.ObjectSpec(obj=host)], propSet=[pc.PropertySpec(type=vim.HostSystem, pathSet=[path])])
            for o in content.propertyCollector.RetrieveContents([spec]):
                for pv in o.propSet:
                    if pv.name == path and pv.val is not None:
                        return pv.val
        except Exception:                       # noqa: BLE001
            pass
    return _safe_attr(host, *path.split("."), default=None)


def lockdown_mode(host, content=None):
    """disabled, normal, strict - or unknown (vCenter did not say: the job refuses the host, fail closed)."""
    for value in (_safe_attr(host, "configManager", "hostAccessManager", "lockdownMode"), prop(host, content, "config.lockdownMode")):
        if value:
            v = str(value)
            return LOCKDOWN.get(v, v)
    return "unknown"


def host_uuid(host, content=None):
    """The host's own UUID as vCenter has it (hardware.systemInfo.uuid) - what esxcli system uuid get prints on the host."""
    v = prop(host, content, "hardware.systemInfo.uuid") or prop(host, content, "summary.hardware.uuid")
    return str(v or "").strip().lower()


def ssh_state(host):
    """(running or None when vCenter did not say, policy) of the SSH service."""
    services = _safe_attr(host, "configManager", "serviceSystem", "serviceInfo", "service", default=None)
    if services is None:
        return None, ""
    for s in services:
        if str(_safe_attr(s, "key", default="")) == SSH_SERVICE:
            return bool(_safe_attr(s, "running", default=False)), str(_safe_attr(s, "policy", default="") or "")
    return None, ""


def set_ssh(host, on):
    ss = host.configManager.serviceSystem
    if on:
        ss.StartService(id=SSH_SERVICE)
    else:
        ss.StopService(id=SSH_SERVICE)


def vc_cert_sha256(host, content=None):
    """The SHA-256 of the host's certificate as vCenter shows it ('' when it does not say)."""
    raw = prop(host, content, "config.certificate")
    if not raw:
        return ""
    try:
        pem = raw if isinstance(raw, (bytes, bytearray)) else bytes(int(b) & 0xFF for b in raw)
        return der_sha256(pem_to_der(pem.decode("ascii", "replace")))
    except Exception:                           # noqa: BLE001
        return ""


def _vc_key(v):
    """A vCenter as (host, port) - the same vCenter however it is written; another port is another vCenter."""
    h, p = host_port(str(v or "").strip())
    return h.lower().rstrip("."), p


class Inventory(object):
    """Every vCenter of the job, logged in once; its hosts by name (several vCenters: a name must be unique)."""

    def __init__(self, extra, validate_certs, timeout):
        self.validate_certs, self.timeout = validate_certs, timeout
        self.vc = {}                                   # name -> {si, content, error, mode, roots, roots_error, hosts{}}
        self.statuses = []
        self.once = ReadOnce()                         # the same vCenter under two names: read once (SA-VMCERT-20 before)
        self.names = vcenter_list(extra)
        for name in self.names:
            st = {"name": name, "ok": False, "error": "", "note": ""}
            self.statuses.append(st)
            rec = {"si": None, "content": None, "error": "", "mode": "", "roots": None, "roots_error": "", "hosts": {}}
            self.vc[name] = rec
            try:
                rec["si"] = connect(name, validate_certs, timeout)
                rec["content"] = rec["si"].RetrieveContent()
                first = self.once.seen(name, rec["content"])
                if first:                              # the second name's session closed, its hosts not read again
                    disconnect(rec["si"])
                    del self.vc[name]
                    st.update(ok=True, note=same_note(first), same_as=first)
                    continue
                view = rec["content"].viewManager.CreateContainerView(rec["content"].rootFolder, [vim.HostSystem], True)
                try:
                    for h in view.view:
                        rec["hosts"].setdefault(str(h.name).lower(), []).append(h)
                finally:
                    view.Destroy()
                st["ok"] = True
            except Exception as e:                  # noqa: BLE001
                rec["error"] = str(e) if isinstance(e, RuntimeError) else fault_text(e)
                rec["hosts"] = {}                      # a read cut short: none of its hosts counted
                self.once.forget(name)                 # its hosts not read: a second name of it is read instead
                st["error"] = rec["error"]

    def all_failed(self):
        return bool(self.names) and all(r["error"] for r in self.vc.values())

    def find(self, name, vcenter=""):
        """-> (vcenter name, host). Raises RuntimeError with the code. vcenter (1.159.1: the vCenter a survey pick names):
        only that vCenter's host - never one of the same name under another vCenter."""
        key = str(name or "").strip().lower().rstrip(".")
        if not key:
            raise RuntimeError(coded_error("SA-VMCERT-01", "an empty host name"))
        want = str(vcenter or "").strip().lower().rstrip(".")
        if want:
            match = [v for v in self.names if _vc_key(v) == _vc_key(want)]     # host and port together: vc-a is not vc-a:8443
            once = getattr(self, "once", None)                                # a vCenter's second name -> the name it was read under
            match = list(dict.fromkeys(once.name(v) if once else v for v in match))
            if not match:
                raise RuntimeError(coded_error("SA-VMCERT-04", "%s was picked under vCenter %s, which is not one of the job's vCenters (%s)" % (
                    name, vcenter, ", ".join(self.names) or "none")))
            if all(self.vc.get(v, {}).get("error") for v in match):
                raise RuntimeError(coded_error("SA-VMCERT-04", "%s was picked under vCenter %s, which could not be read: %s" % (
                    name, vcenter, "; ".join(self.vc[v]["error"] for v in match if v in self.vc))))
            match = [v for v in match if v in self.vc and not self.vc[v]["error"]][:1]   # vc-a and vc-a:443 are one vCenter: read once
        for vc_name in self.names:
            vh, _ = host_port(vc_name)
            if vh.lower() == key:
                raise RuntimeError(coded_error("SA-VMCERT-31", "%s is a vCenter, not an ESXi host" % name))
        found = [(vc_name, h) for vc_name, rec in self.vc.items() for h in rec["hosts"].get(key, [])
                 if not want or vc_name in match]
        if not found:
            unread = [vc_name for vc_name, rec in self.vc.items() if rec["error"]]
            raise RuntimeError(coded_error("SA-VMCERT-04", "no vCenter of the job has an ESXi host named %s%s" % (
                name, (" (not read: %s)" % ", ".join(unread)) if unread else "")))
        if len(found) > 1:
            raise RuntimeError(coded_error("SA-VMCERT-20", "%d hosts named %s (%s)" % (
                len(found), name, ", ".join(sorted(set(v for v, _ in found))))))
        return found[0]

    def hosts_with_uuid(self, vc_name, uuid):
        """Every host of that vCenter with this UUID (read once per vCenter) - two means the identity cannot be told apart."""
        rec = self.vc[vc_name]
        if "uuids" not in rec:
            rec["uuids"] = {}
            for hosts in rec["hosts"].values():
                for h in hosts:
                    rec["uuids"].setdefault(host_uuid(h, rec["content"]), []).append(h)
        return rec["uuids"].get(uuid, [])

    def mode(self, vc_name):
        rec = self.vc[vc_name]
        if not rec["mode"]:
            try:
                rec["mode"] = str(rec["content"].setting.QueryView(name=MODE_KEY)[0].value or "")
            except vim.fault.InvalidName:
                rec["mode"] = "vmca"                # not set: vCenter's default
            except Exception as e:                  # noqa: BLE001
                rec["mode"] = "unreadable (%s)" % fault_text(e)
        return rec["mode"]

    def roots(self, vc_name):
        vc_name = self.once.name(vc_name)
        rec = self.vc[vc_name]
        if rec["roots"] is None and not rec["roots_error"]:
            host, port = host_port(vc_name)
            api = Api(host, port, self.validate_certs, self.timeout)
            try:
                api.login(vc_name)
                rec["roots"] = api.trusted_roots(vc_name)
            except Exception as e:                  # noqa: BLE001
                rec["roots_error"] = str(e)
            finally:
                api.logout()
        return rec["roots"], rec["roots_error"]

    def close(self):
        for rec in self.vc.values():
            if rec["si"] is not None:
                disconnect(rec["si"])
                rec["si"] = None


def host_names(inv, vc_name, host, request_san, fix_host_domain, check_mode):
    """(cn, typed sans, domain note, domain changed) the host's certificate must carry."""
    kinds = list(request_san or REQUEST_SAN)
    note, changed = "", False
    if kinds == ["host"]:                           # the names the host gives, unchecked (a lab, the simulator)
        name = str(host.name).rstrip(".")
        sans = ["dns:" + name]
        if "." in name and not _ip(name):
            sans.append("dns:" + name.split(".")[0])
        if _ip(name):
            sans = ["ip:" + name]
        return name, sans, note, changed
    if fix_host_domain:
        rec = inv.vc[vc_name]
        address, port = host_port(vc_name)
        host, changed, note = _esxi_fix_host_domain(rec["content"], host, check_mode, rec["si"], address, port,
                                                    inv.validate_certs, inv.timeout)
    sans, fqdn = _esxi_required_sans(host, kinds)        # raises SA-VMCERT-23
    return fqdn, sans, note, changed


def check_host(inv, vc_name, host, manage_ssh, lockdown_off=False):
    """The state every action needs: connected, lockdown off (unreadable = refused, whatever manage_ssh; lockdown_off: normal
    lockdown let through - the job turns it off for the run, strict never), the host's UUID, the SSH service's state. Raises
    with the code."""
    content = inv.vc[vc_name]["content"]
    state = str(_safe_attr(host, "runtime", "connectionState", default="unknown"))
    if state != "connected":
        raise RuntimeError(coded_error("SA-VMCERT-04", "%s is %s in vCenter %s" % (host.name, state, vc_name)))
    lock = lockdown_mode(host, content)
    if lock == "strict" and lockdown_off:
        raise RuntimeError(coded_error("SA-VMCERT-25", "%s is in strict lockdown mode: the job turns only normal lockdown off for the run, "
                                                       "strict never" % host.name))
    if lock in ("normal", "strict") and not (lock == "normal" and lockdown_off):
        raise RuntimeError(coded_error("SA-VMCERT-25", "%s is in lockdown mode (%s): SSH with the Machine credential's account "
                                                       "would be refused" % (host.name, lock)))
    if lock not in ("disabled", "normal"):
        raise RuntimeError(coded_error("SA-VMCERT-25", "vCenter %s did not say whether %s is in lockdown mode (%s): refused, nothing changed"
                                       % (vc_name, host.name, lock)))
    uuid = host_uuid(host, content)
    if not uuid or uuid == ZERO_UUID or not UUID_RE.match(uuid):
        raise RuntimeError(coded_error("SA-VMCERT-33", "vCenter %s gives %s for the UUID of %s (hardware.systemInfo.uuid): the host's identity "
                                                       "cannot be checked over SSH" % (vc_name, uuid or "nothing", host.name)))
    others = [h.name for h in inv.hosts_with_uuid(vc_name, uuid) if h is not host]
    if others:
        raise RuntimeError(coded_error("SA-VMCERT-33", "the UUID of %s (%s) is shared by %s in vCenter %s: the host's identity cannot be told apart "
                                                       "over SSH" % (host.name, uuid, ", ".join(sorted(others)), vc_name)))
    running, policy = ssh_state(host)
    if running is None and manage_ssh:
        raise RuntimeError(coded_error("SA-VMCERT-26", "vCenter %s did not give the SSH service's state on %s (vmware_esxi_ssh_manage: "
                                                       "false when SSH is managed elsewhere)" % (vc_name, host.name)))
    return {"lockdown": lock, "lockdown_off_for_run": lock == "normal", "ssh_running": running, "ssh_policy": policy, "connection": state, "host_uuid": uuid, "vc_name": str(host.name),
            "version": str(prop(host, content, "config.product.version") or _safe_attr(host, "summary", "config", "product", "version", default="") or "")}


def run_prepare(module, inv, items, p):
    out = []
    for it in items:
        name = str(it.get("name", "")).strip()
        r = {"name": name, "vcenter": str(it.get("vcenter", "") or "").strip(), "status": "ready", "code": "", "reason": "", "cn": "", "sans": [],
             "lockdown": "", "ssh_running": None, "ssh_policy": "", "version": "", "domain_note": "", "domain_changed": False,
             "old_cert_sha256": "", "old_cert_expires": "", "host_uuid": "", "vc_name": "", "vcenter_picked": str(it.get("vcenter", "") or "").strip()}
        out.append(r)
        try:
            vc_name, host = inv.find(name, it.get("vcenter", ""))
            r["vcenter"] = vc_name
            r["vcenter_picked"] = str(it.get("vcenter", "") or "").strip() or vc_name   # 1.159.3: SSH and lockdown under the picked name
            r["vc_uuid"], r["host_moid"] = vc_instance_uuid(inv, vc_name), str(getattr(host, "_moId", "") or "")
            r.update(check_host(inv, vc_name, host, p["manage_ssh"], bool(p.get("lockdown_off_for_run"))))
            cn, sans, note, changed = host_names(inv, vc_name, host, p["request_san"], p["fix_host_domain"], module.check_mode)
            r.update(cn=cn, sans=sans, domain_note=note, domain_changed=changed)
            info = _safe_attr(host, "configManager", "certificateManager", "certificateInfo", default=None)
            na = _safe_attr(info, "notAfter", default=None)
            r["old_cert_expires"] = na.strftime("%Y-%m-%d") if na is not None else ""
            r["old_cert_sha256"] = vc_cert_sha256(host, inv.vc[vc_name]["content"])
        except Exception as e:                      # noqa: BLE001
            text = str(e) if isinstance(e, RuntimeError) else fault_text(e)
            r.update(status="refused", reason=text, code=code_of(text))
    return out


def run_ssh(module, inv, items):
    out = []
    for it in items:
        name, want = str(it.get("name", "")).strip(), bool(it.get("on", True))
        r = {"name": name, "vcenter": str(it.get("vcenter", "") or "").strip(), "on": want, "running_before": None, "running_after": None, "changed": False,
             "status": "", "error": ""}
        out.append(r)
        try:
            vc_name, host = inv.find(name, it.get("vcenter", ""))
            r["vcenter"] = r["vcenter"] or vc_name     # the picked name kept: SSH off finds it under either name
            running, _ = ssh_state(host)
            r["running_before"] = running
            if running is None:
                raise RuntimeError(coded_error("SA-VMCERT-26", "vCenter %s did not give the SSH service's state on %s" % (vc_name, name)))
            if running == want:
                r.update(status="already %s" % ("on" if want else "off"), running_after=running)
                continue
            if module.check_mode:
                r.update(status="would turn %s" % ("on" if want else "off"), running_after=running)
                continue
            set_ssh(host, want)
            after, _ = ssh_state(host)
            r.update(running_after=after, changed=True, status="turned %s" % ("on" if want else "off"))
            if after is not None and after != want:
                raise RuntimeError(coded_error("SA-VMCERT-26", "vCenter %s %s the SSH service on %s, but it is still %s" % (
                    vc_name, "started" if want else "stopped", name, "running" if after else "stopped")))
        except Exception as e:                      # noqa: BLE001
            r.update(status="failed", error=str(e) if isinstance(e, RuntimeError) else fault_text(e))
    return out


LOCKDOWN_FIX = ("put it back by hand: vSphere Client > the host > Configure > System > Security Profile > Lockdown Mode > Edit > "
                "Normal (the account needs Host.Config.Settings)")


def set_lockdown(host, normal):
    """Lockdown mode normal or off through vCenter: HostAccessManager.ChangeLockdownMode (vSphere 6.0+), else the host's own
    EnterLockdownMode / ExitLockdownMode."""
    ham = _safe_attr(host, "configManager", "hostAccessManager", default=None)
    if ham is not None and hasattr(ham, "ChangeLockdownMode"):
        ham.ChangeLockdownMode(mode="lockdownNormal" if normal else "lockdownDisabled")
    elif normal:
        host.EnterLockdownMode()
    else:
        host.ExitLockdownMode()


def vc_instance_uuid(inv, vc_name):
    """vCenter's instance UUID (content.about.instanceUuid) as read in this run; '' when not given."""
    content = (inv.vc.get(vc_name) or {}).get("content")
    return str(_safe_attr(content, "about", "instanceUuid", default="") or "").strip().lower()


def find_recorded(inv, it):
    """1.159.3: the host a lockdown record names - by its name under the picked vCenter, and only when the run's recorded
    vCenter instance UUID and host UUID (both required) match (another vCenter behind the name, another host of the name: refused, never
    "already normal" for the wrong host). When the picked name cannot be read or is not that vCenter, any vCenter of the job
    with the recorded instance UUID is searched for the host with the recorded UUID. -> (vc_name, host)."""
    name = str(it.get("name", "")).strip()
    want_vc = str(it.get("vc_uuid", "") or "").strip().lower()
    want_host = str(it.get("host_uuid", "") or "").strip().lower()
    if not want_vc or not want_host:            # 1.159.3 gate 3: both UUIDs or nothing - never a wildcard
        raise RuntimeError(coded_error("SA-VMCERT-33", "%s: the lockdown record lacks the %s - the host cannot be told apart from another "
                                                       "of its name: refused, nothing changed (lockdown is never turned off without both)" % (
                                                           name, " and ".join(x for x, v in (("vCenter instance UUID", want_vc), ("host UUID", want_host)) if not v))))
    err = None
    try:
        vc_name, host = inv.find(name, it.get("vcenter", ""))
        got_vc, got_host = vc_instance_uuid(inv, vc_name), host_uuid(host, inv.vc[vc_name]["content"])
        if (not want_vc or got_vc == want_vc) and (not want_host or got_host == want_host):
            return vc_name, host
        err = RuntimeError(coded_error("SA-VMCERT-33", "%s under vCenter %s is not the host this run changed (vCenter UUID %s, host UUID %s; "
                                                       "recorded %s, %s) - refused, nothing changed" % (
                                                           name, vc_name, got_vc or "unknown", got_host or "unknown", want_vc or "-", want_host or "-")))
    except RuntimeError as e:
        err = e
    if want_vc and want_host:
        key = name.lower().rstrip(".")
        for vc_name, rec in inv.vc.items():
            if rec.get("error") or vc_instance_uuid(inv, vc_name) != want_vc:
                continue
            for host in rec.get("hosts", {}).get(key, []):
                if host_uuid(host, rec.get("content")) == want_host:
                    return vc_name, host
    raise err


def run_lockdown(module, inv, items):
    """off: normal -> disabled for the run (strict or unknown refused; a host out of lockdown never touched). back (off false):
    disabled -> normal, read back. Every change read back; SA-VMCERT-34 when it does not hold."""
    out = []
    for it in items:
        name, off = str(it.get("name", "")).strip(), bool(it.get("off", True))
        r = {"name": name, "vcenter": str(it.get("vcenter", "") or "").strip(), "off": off, "before": "", "after": "", "changed": False, "status": "", "error": ""}
        out.append(r)
        try:
            vc_name, host = find_recorded(inv, it)     # 1.159.3: the recorded host only (vCenter and host UUID)
            r["vcenter"] = r["vcenter"] or vc_name     # 1.159.3: the picked name kept (as run_ssh) - the restore finds it under either name
            r["vc_uuid"], r["host_uuid"] = vc_instance_uuid(inv, vc_name), host_uuid(host, inv.vc[vc_name]["content"])
            content = inv.vc[vc_name]["content"]
            before = lockdown_mode(host, content)
            r["before"] = r["after"] = before
            if off:
                if before == "disabled":
                    r["status"] = "already off"
                    continue
                if before != "normal":
                    raise RuntimeError(coded_error("SA-VMCERT-25", "%s is in %s lockdown mode: the job turns only normal lockdown off for "
                                                                   "the run, strict never" % (name, before)))
                if module.check_mode:
                    r["status"] = "would turn lockdown off for the run"
                    continue
                want, what = "disabled", "off"
            else:
                if before == "normal":
                    r["status"] = "already normal"
                    continue
                if before != "disabled":
                    raise RuntimeError(coded_error("SA-VMCERT-34", "lockdown NOT put back on %s: vCenter %s says it is %s, not off - nothing "
                                                                   "changed; %s" % (name, vc_name, before, LOCKDOWN_FIX)))
                if module.check_mode:
                    r["status"] = "would put lockdown back (normal)"
                    continue
                want, what = "normal", "back on (normal)"
            try:
                set_lockdown(host, want == "normal")
            except Exception as e:              # noqa: BLE001
                r["changed"] = True            # it may have changed: the end of the run puts it back (when off)
                raise RuntimeError(coded_error("SA-VMCERT-34", "vCenter %s could not turn lockdown %s on %s (%s)%s" % (
                    vc_name, what, name, fault_text(e), "; " + LOCKDOWN_FIX if want == "normal" else "")))
            r["changed"] = True
            r["after"] = lockdown_mode(host, content)
            if r["after"] != want:
                raise RuntimeError(coded_error("SA-VMCERT-34", "vCenter %s turned lockdown %s on %s, but it reads %s after%s" % (
                    vc_name, what, name, r["after"], "; " + LOCKDOWN_FIX if want == "normal" else "")))
            r["status"] = "turned off for the run" if off else "back on (normal)"
        except Exception as e:                      # noqa: BLE001
            r.update(status="failed", error=str(e) if isinstance(e, RuntimeError) else fault_text(e))
    return out


def _load_pem(pem):
    return x509.load_pem_x509_certificate(str(pem).encode("utf-8"))


def run_plan(inv, items, p, bundle_cas):
    now = utcnow()
    out = []
    for it in items:
        r = dict(it)
        r.update(status="ready", code="", reason="", steps=[], notes=[], add_chain=False)
        out.append(r)
        name = str(it.get("name", "")).strip()
        cert = it.get("cert") or {}
        try:
            if not cert.get("pem") or not cert.get("sha256"):
                raise RuntimeError(coded_error("SA-VMCERT-11", "no issued certificate for %s" % name))
            picked = str(it.get("vcenter_picked", "") or it.get("vcenter", "") or "").strip()   # 1.159.3: the check plan's pick kept
            vc_name, host = inv.find(name, picked)
            r["vcenter"] = vc_name
            r["vcenter_picked"] = picked or vc_name   # 1.159.3: SSH and lockdown under the picked name, never the read-once name
            r["vc_uuid"], r["host_moid"] = vc_instance_uuid(inv, vc_name), str(getattr(host, "_moId", "") or "")
            state = check_host(inv, vc_name, host, p["manage_ssh"], bool(p.get("lockdown_off_for_run")))
            recorded = str(it.get("host_uuid", "")).strip().lower()
            if not recorded or recorded != state["host_uuid"]:
                raise RuntimeError(coded_error("SA-VMCERT-33", "%s: the CSR was made on a host with UUID %s, vCenter's %s has UUID %s now - not the "
                                                               "same host (or the run's request.json lacks it): run VMware - ESXi CSR over SSH again"
                                               % (name, recorded or "unknown", name, state["host_uuid"])))
            r.update(state)
            r["vcenter_cert_sha256"] = vc_cert_sha256(host, inv.vc[vc_name]["content"])
            if r["vcenter_cert_sha256"] and r["vcenter_cert_sha256"] == str(cert["sha256"]).lower():
                r.update(status="installed already", reason="vCenter shows this certificate on the host already")
                continue
            mode = inv.mode(vc_name)
            if mode != "custom":
                raise RuntimeError(coded_error("SA-VMCERT-16", "vCenter %s's %s is %s, not custom: vCenter would put its own certificate "
                                                               "back on the host. Set it to custom (vCenter > Configure > Settings > Advanced "
                                                               "Settings - a person's change), then run the check again" % (vc_name, MODE_KEY, mode)))
            leaf = _load_pem(cert["pem"])
            chain_objs = [_load_pem(c["pem"]) for c in it.get("chain") or [] if c.get("pem")]
            roots, roots_err = (None, "")
            configured = list(bundle_cas)
            if p["trust_check"]:
                roots, roots_err = inv.roots(vc_name)
                if roots is None:
                    raise RuntimeError(coded_error("SA-VMCERT-15", "vCenter %s's trusted roots could not be read (%s)" % (vc_name, roots_err)))
                configured.extend(_load_pem(pem) for pem in roots.values())
            ver = verify_cert_for_host(leaf, it.get("fqdn") or name, expected_pubkey_sha256=str(it.get("expected_pubkey_sha256", "")).lower(),
                                       expected_sans=it.get("expected_sans") or (), extra_cas=chain_objs, bundle_cas=configured,
                                       trust_check=p["trust_check"], min_days=p["min_days"], fewer_names=p["fewer_names"],
                                       verify_name=p["verify_name"], now=now)
            if not ver["ok"]:
                raise RuntimeError("; ".join(ver["problems"]) or coded_error(ver["code"] or "SA-VMCERT-13", "the certificate failed its checks"))
            r["chain"] = ver["chain"] if p["trust_check"] else [dict(describe_cert(c, now), from_bundle=False) for c in chain_objs]
            if p["trust_check"]:
                missing = [c for c in r["chain"] if str(c.get("sha256", "")).lower() not in roots]
                if missing:
                    r["add_chain"] = True
                    r["steps"].append("add the CA chain to vCenter %s's trusted roots (%s)" % (vc_name, "; ".join(c.get("subject", "?") for c in missing)))
            if r.get("lockdown_off_for_run"):
                r["steps"].append("would turn lockdown off for the run through vCenter (normal -> off before SSH; back to normal at the end, "
                                  "after SSH off, read back)")
            if r.get("ssh_running") is False:
                r["steps"].append("turn the SSH service on through vCenter (off again when done)")
            r["steps"].append("over SSH: check the staged key %s matches the certificate; back up rui.crt and rui.key (.%s.bak); write the "
                              "certificate as rui.crt and the staged key as rui.key; /sbin/auto-backup.sh; restart hostd and vpxa"
                              % (it.get("key_path", "?"), "<stamp>"))
            r["steps"].append("verify port %d serves the certificate (sha256 %s), reconnect the host in vCenter if it dropped, vCenter shows it"
                              % (int(p["host_port"]), str(cert["sha256"])[:16] + "..."))
            r["steps"].append("on a failure: the backup put back, hostd and vpxa restarted again, the host reconnected (SA-VMCERT-29)")
            r["notes"].append("no maintenance mode: the host stays in use, its VMs keep running; hostd and vpxa restart (vCenter shows the host "
                              "disconnected for a moment)")
        except Exception as e:                      # noqa: BLE001
            text = str(e) if isinstance(e, RuntimeError) else fault_text(e)
            code = code_of(text)
            r.update(status="failed" if code in ("SA-VMCERT-04", "SA-VMCERT-08", "SA-VMCERT-20", "SA-VMCERT-31", "SA-VMCERT-33") else "held",
                     code=code, reason=text)
    return out


def run_add_roots(module, inv, items):
    out, added = [], {}
    for it in items:
        vc_name = inv.once.name(str(it.get("vcenter", "")))      # a second name of a vCenter: its first
        pems = [c["pem"] for c in it.get("chain") or [] if c.get("pem")]
        r = {"name": it.get("name", ""), "vcenter": vc_name, "status": "", "error": "", "added": []}
        out.append(r)
        try:
            have = added.setdefault(vc_name, set())
            roots, err = inv.roots(vc_name)
            if roots is None:
                raise RuntimeError(coded_error("SA-VMCERT-15", "vCenter %s's trusted roots could not be read (%s)" % (vc_name, err)))
            new = [pem for pem in pems if der_sha256(pem_to_der(pem)) not in roots and der_sha256(pem_to_der(pem)) not in have]
            if not new:
                r["status"] = "already trusted"
                continue
            if module.check_mode:
                r.update(status="would add", added=[der_sha256(pem_to_der(pem)) for pem in new])
                continue
            host, port = host_port(vc_name)
            api = Api(host, port, inv.validate_certs, inv.timeout)
            try:
                api.login(vc_name)
                api.add_roots(vc_name, new)
            finally:
                api.logout()
            have.update(der_sha256(pem_to_der(pem)) for pem in new)
            r.update(status="added", added=sorted(have))
        except Exception as e:                      # noqa: BLE001
            r.update(status="failed", error=str(e) if isinstance(e, RuntimeError) else fault_text(e))
    return out


def reconnect(host, thumbprint, wait, sleep, clock):
    """ReconnectHost_Task with the new thumbprint (vCenter must accept the certificate it did not issue); without it when
    the vCenter refuses the spec. -> (ok, text)."""
    task = None
    try:
        if thumbprint:
            try:
                task = host.ReconnectHost_Task(cnxSpec=vim.host.ConnectSpec(sslThumbprint=thumbprint))
            except Exception:                   # noqa: BLE001 - a vCenter (or simulator) that takes no spec
                task = host.ReconnectHost_Task()
        else:
            task = host.ReconnectHost_Task()
    except Exception as e:                      # noqa: BLE001
        return False, "the reconnect could not be started: %s" % fault_text(e)
    deadline = clock() + wait
    while str(_safe_attr(task, "info", "state", default="")) in ("queued", "running") and clock() < deadline:
        sleep(2)
    state = str(_safe_attr(task, "info", "state", default=""))
    if state == "success":
        return True, "reconnected"
    if state == "error":
        return False, "the reconnect failed: %s" % fault_text(_safe_attr(task, "info", "error", default=RuntimeError("?")))
    return False, "the reconnect did not finish in %d s" % wait


def verify_one(inv, it, p, tls=tls_der, sleep=time.sleep, clock=time.time, check_mode=False):
    """One host after the SSH install (or put-back). 1. port 443 must serve sha256 - on its own, vCenter or not (a put-back
    whose pre-install fingerprint is unknown: the port must answer). 2. vCenter must show the host connected - reconnected
    with the new thumbprint when it dropped (not in check mode: reported only). 3. vCenter must show the certificate
    (vcenter_shows; '' from vCenter counts as not shown). -> {status verified|failed, tls_ok, vcenter_ok, code, reason, done}."""
    name = str(it.get("name", "")).strip()
    want = str(it.get("sha256", "")).lower()
    thumb = colon_thumbprint(it.get("sha1", ""))
    r = {"name": name, "vcenter": "", "status": "", "code": "", "reason": "", "done": [], "tls_sha256": "", "vcenter_sha256": "",
         "connection": "", "tls_ok": False, "vcenter_ok": False}
    endpoint, port = tls_endpoint(name, p["host_port"], p["host_tls_map"])
    label = "port %d" % int(p["host_port"])
    if (endpoint, port) != (name, int(p["host_port"])):
        label += " (read at %s:%d)" % (endpoint, port)
    deadline = clock() + int(p["host_wait"])
    # 1. the port
    last = ""
    while True:
        try:
            got = der_sha256(tls(endpoint, port, inv.timeout))
            r["tls_sha256"] = got
            if got == want or not want:
                r["tls_ok"] = True
                r["done"].append("%s serves %s" % (label, "it" if want else ("a certificate (sha256 %s...)" % got[:16])))
                break
            last = "%s serves sha256 %s, not %s" % (label, got[:16] + "...", want[:16] + "...")
        except Exception as e:                  # noqa: BLE001
            last = "%s does not answer (%s)" % (label, e)
        if clock() >= deadline:
            r.update(status="failed", code="SA-VMCERT-17", reason="after %d s %s: the services did not come back with the certificate" % (
                int(p["host_wait"]), last))
            break
        sleep(POLL)
    # 2. vCenter's connection to the host
    try:
        vc_name, host = inv.find(name, it.get("vcenter", ""))
        r["vcenter"] = vc_name
    except Exception as e:                      # noqa: BLE001
        text = str(e) if isinstance(e, RuntimeError) else fault_text(e)
        r["done"].append("vCenter could not be asked: %s" % text)
        if r["status"] != "failed":
            r.update(status="failed", code="SA-VMCERT-17", reason="vCenter could not be asked about %s (%s): reconnect the host in the vSphere "
                                                                   "Client (Connection > Connect, accept the new thumbprint) once vCenter is back" % (name, text))
        return r
    if not r["tls_ok"]:
        r["connection"] = str(_safe_attr(host, "runtime", "connectionState", default="unknown"))
        return r
    reconnected = False
    while True:
        state = str(_safe_attr(host, "runtime", "connectionState", default="unknown"))
        r["connection"] = state
        if state == "connected":
            break
        if check_mode:
            r.update(status="failed", code="SA-VMCERT-17", reason="vCenter %s shows the host %s (a dry run reconnects nothing)" % (vc_name, state))
            return r
        if state in ("disconnected", "notResponding") and not reconnected:
            reconnected = True
            ok, text = reconnect(host, thumb, max(10, int(deadline - clock())), sleep, clock)
            r["done"].append("the host had dropped in vCenter %s: %s" % (vc_name, text))
            continue
        if clock() >= deadline or reconnected:
            r.update(status="failed", code="SA-VMCERT-17", reason="vCenter %s shows the host %s: reconnect it in the vSphere Client (Connection > "
                                                                   "Connect) and accept the new thumbprint; the certificate stays on the host, the staged key too"
                     % (vc_name, state))
            return r
        sleep(POLL)
    # 3. what vCenter shows of the certificate
    content = inv.vc[vc_name]["content"]
    forced = False
    while True:
        shown = vc_cert_sha256(host, content)
        r["vcenter_sha256"] = shown
        if shown == want and want:
            r["done"].append("vCenter %s shows it" % vc_name)
            r["vcenter_ok"] = True
            break
        if not p["vcenter_shows"]:
            r["done"].append("vCenter %s shows the host connected; its copy of the certificate is %s (vmware_esxi_ssh_vcenter_shows is off: "
                             "not required)" % (vc_name, ("another one (%s...)" % shown[:16]) if shown else "not given"))
            r["vcenter_ok"] = True
            break
        if check_mode:
            r.update(status="failed", code="SA-VMCERT-17", reason="vCenter %s shows %s (a dry run reconnects nothing)" % (
                vc_name, ("another certificate (%s...)" % shown[:16]) if shown else "no certificate"))
            return r
        if not forced and shown:
            forced = True
            try:
                task = host.DisconnectHost_Task()
                while str(_safe_attr(task, "info", "state", default="")) in ("queued", "running") and clock() < deadline:
                    sleep(2)
            except Exception as e:              # noqa: BLE001
                r["done"].append("the disconnect before a fresh reconnect failed: %s" % fault_text(e))
            ok, text = reconnect(host, thumb, max(10, int(deadline - clock())), sleep, clock)
            r["done"].append("vCenter %s still showed the old certificate: disconnected and %s" % (vc_name, text))
            if not ok:
                # 1.159.3: the state read fresh (it was "connected" before the disconnect): the task puts the old one back
                r["connection"] = str(_safe_attr(host, "runtime", "connectionState", default="unknown"))
                r["reconnect_refused"] = True
                r.update(status="failed", code="SA-VMCERT-17", reason="vCenter %s could not reconnect %s after the certificate change: %s - reconnect "
                                                                       "it in the vSphere Client (Connection > Connect) and accept the new thumbprint; the "
                                                                       "certificate stays on the host, the staged key too" % (vc_name, name, text))
                return r
            continue
        if clock() >= deadline or forced or not shown:
            r["connection"] = str(_safe_attr(host, "runtime", "connectionState", default="unknown"))   # 1.159.3: read fresh
            r.update(status="failed", code="SA-VMCERT-17", reason="vCenter %s shows %s on %s: reconnect the host in the vSphere Client (Connection > "
                                                                   "Connect) and accept the new thumbprint; the certificate stays on the host, the staged key too"
                     % (vc_name, ("another certificate (%s...)" % shown[:16]) if shown else "no certificate", name))
            return r
        sleep(POLL)
    return dict(r, status="verified")


def colon_thumbprint(sha1):
    """vSphere's SSL thumbprint: SHA-1 as colon-separated upper-case octets (AA:BB:...); 40 hex digits are converted."""
    t = re.sub(r"[^0-9A-Fa-f]", "", str(sha1 or "")).upper()
    if len(t) != 40:
        return ""
    return ":".join(t[i:i + 2] for i in range(0, 40, 2))


def main():
    module = AnsibleModule(
        argument_spec=dict(action=dict(type="str", choices=["prepare", "ssh", "lockdown", "plan", "add_roots", "verify"], default="prepare"),
                           lockdown_off_for_run=dict(type="bool", default=False),
                           items=dict(type="list", elements="dict", default=[]),
                           vcenters=dict(type="list", elements="str", default=[]),
                           manage_ssh=dict(type="bool", default=True),
                           request_san=dict(type="list", elements="str", default=list(REQUEST_SAN)),
                           fix_host_domain=dict(type="bool", default=True),
                           vcenter_shows=dict(type="bool", default=True),
                           host_wait=dict(type="int", default=300),
                           host_port=dict(type="int", default=443),
                           host_tls_map=dict(type="dict", default={}),
                           trust_check=dict(type="bool", default=True),
                           ca_bundle=dict(type="str", default=""),
                           min_days=dict(type="int", default=30),
                           fewer_names=dict(type="bool", default=False),
                           verify_name=dict(type="bool", default=True),
                           validate_certs=dict(type="bool", default=True),
                           timeout=dict(type="int", default=30)),
        supports_check_mode=True,
    )
    p = module.params
    if not HAS_PYVMOMI:
        module.fail_json(msg="pyVmomi is not installed in the execution environment (the vmware.vmware collection needs it too)")
    if not HAS_CRYPTO or x509 is None:
        module.fail_json(msg="the Python library cryptography is not in the execution environment (ansible-core needs it: an "
                             "execution environment without it is broken - see docs/EXECUTION_ENVIRONMENT.md)")
    if p["action"] == "prepare" and set(p["request_san"]).difference(REQUEST_SAN) and p["request_san"] != ["host"]:
        module.fail_json(msg="vmware_cert_request_san accepts fqdn, short and ip - or [host] alone (the names the host gives, unchecked)")
    if p["action"] in ("plan", "verify"):
        bad = tls_map_problems(p["host_tls_map"])
        if bad:
            module.fail_json(msg=coded_error("SA-VMCERT-35", "vmware_cert_install_host_tls_map: %s%s" % (
                "; ".join(bad), " - nothing was changed" if p["action"] == "plan" else "")))
    bundle_cas = []
    bpath = str(p["ca_bundle"] or "").strip()
    if bpath and p["action"] == "plan":
        try:
            bundle_cas = load_ca_bundle(bpath)
        except (IOError, OSError) as e:
            module.fail_json(msg=coded_error("SA-VMCERT-15", "cert_install_ca_bundle %s cannot be read (%s)" % (bpath, e)))
        if not bundle_cas:
            module.fail_json(msg=coded_error("SA-VMCERT-15", "cert_install_ca_bundle %s holds no CA certificates" % bpath))
    inv = Inventory(p["vcenters"], p["validate_certs"], p["timeout"])
    try:
        if inv.all_failed() and p["action"] != "verify":   # verify: the port is checked on its own, vCenter or not
            module.fail_json(msg="; ".join(s["error"] for s in inv.statuses if s["error"]), vcenters=inv.statuses, info=inv.once.info)
        if p["action"] == "prepare":
            hosts = run_prepare(module, inv, p["items"], p)
            module.exit_json(changed=any(h["domain_changed"] for h in hosts), hosts=hosts, vcenters=inv.statuses, info=inv.once.info)
        if p["action"] == "lockdown":
            res = run_lockdown(module, inv, p["items"])
            module.exit_json(changed=any(r["changed"] for r in res), lockdown=res, vcenters=inv.statuses, info=inv.once.info)
        if p["action"] == "ssh":
            res = run_ssh(module, inv, p["items"])
            module.exit_json(changed=any(r["changed"] for r in res), ssh=res, vcenters=inv.statuses, info=inv.once.info)
        if p["action"] == "plan":
            module.exit_json(changed=False, plan=run_plan(inv, p["items"], p, bundle_cas), vcenters=inv.statuses, info=inv.once.info)
        if p["action"] == "add_roots":
            res = run_add_roots(module, inv, p["items"])
            module.exit_json(changed=any(r["status"] == "added" for r in res), roots=res, vcenters=inv.statuses, info=inv.once.info)
        res = [verify_one(inv, it, p, check_mode=module.check_mode) for it in p["items"]]
        module.exit_json(changed=False, verified=res, vcenters=inv.statuses, info=inv.once.info)
    finally:
        inv.close()


if __name__ == "__main__":
    main()
