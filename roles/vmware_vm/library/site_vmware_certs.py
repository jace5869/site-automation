#!/usr/bin/python
# -*- coding: utf-8 -*-
"""The certificates of vCenter (its Machine SSL certificate - what a browser sees on port 443) and of
its ESXi hosts, and certificate signing requests (CSRs) for them, made where the key stays: vCenter
(its REST API, the same call as the vSphere Client's "Generate Certificate Signing Request") and the
host (vSphere API GenerateCertificateSigningRequest, the vSphere Client's "Generate CSR using FQDN")."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

DOCUMENTATION = r'''
module: site_vmware_certs
short_description: Read vCenter's and its ESXi hosts' certificates; make CSRs for them where their keys stay
description:
  - C(read) - every vCenter of the job (VMWARE_HOST and vcenters) - its Machine SSL certificate, read on its
    HTTPS port without checking it (an expired certificate is read all the same) - and, with esxi, every
    connected ESXi host's certificate (its certificate manager, through vCenter). A host that is not
    connected, or whose certificate cannot be read, is listed in not_checked. Changes nothing.
  - C(csr) - a CSR for each of items. vCenter makes the CSR for its Machine SSL certificate with the
    current certificate's subject and names (fields win where set); the host makes its own. The new
    private key stays on vCenter or the host, waiting for the issued certificate - a CSR made later
    replaces it, so a CSR is made once per renewal. Check mode makes nothing.
  - vCenter's address and account come from VMWARE_HOST, VMWARE_USER, VMWARE_PASSWORD (and VMWARE_PORT),
    as a "VMware vCenter" credential in AAP gives them.
options:
  action: {description: read or csr., type: str, choices: [read, csr], default: read}
  vcenters: {description: More vCenters besides the credential's (same account; name or name:port)., type: list, elements: str, default: []}
  esxi: {description: Read the ESXi hosts' certificates too (read)., type: bool, default: true}
  items: {description: "CSR targets: [{vcenter, kind: vcenter or esxi, name}]. Pass saved_csr to verify an existing PEM without generating a new key.", type: list, elements: dict, default: []}
  fields: {description: "Subject fields for vCenter's CSR, over the current certificate's: organization, organization_unit, locality, state_or_province, country, email_address, key_size.", type: dict, default: {}}
  request_san: {description: "Required CSR SAN types: fqdn, short and/or ip. An empty list uses the default.", type: list, elements: str, default: [fqdn, short, ip]}
  validate_certs: {description: Check vCenter's certificate for the API calls (never for reading the certificate itself)., type: bool, default: true}
  timeout: {description: Seconds for one connection., type: int, default: 30}
author: site automation
'''

RETURN = r'''
certs:
  description: (read) One record per certificate.
  type: list
  returned: success
  sample: [{vcenter: vc01.example.mil, kind: esxi, name: esx01.example.mil, cluster: CL1, datacenter: DC1,
            subject: "CN=esx01.example.mil,O=Example", issuer: "CN=CA,DC=vsphere,DC=local", sans: [],
            not_after: "2026-11-30 12:00 UTC", expires: "2026-11-30", days: 42, self_signed: false, status: expiring}]
not_checked:
  description: (read) The hosts whose certificate could not be read, with why.
  type: list
  returned: success
  sample: [{vcenter: vc01.example.mil, kind: esxi, name: esx02.example.mil, why: "not connected (notResponding)"}]
made:
  description: (csr) One record per item - the CSR, its subject and names, or the error.
  type: list
  returned: success
  sample: [{vcenter: vc01.example.mil, kind: vcenter, name: vc01.example.mil, csr: "-----BEGIN CERTIFICATE REQUEST-----...",
            csr_subject: "CN=vc01.example.mil,O=Example", csr_names: [vc01.example.mil], error: ""}]
'''

import base64
import datetime
import hashlib
import ipaddress
import json
import os
import socket
import ssl
import time

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.site_vcenters import connect, disconnect, each_vcenter, host_port
from ansible.module_utils.six.moves.urllib import error as urlerror
from ansible.module_utils.six.moves.urllib import request as urlrequest

try:
    from ansible.module_utils.site_vmware_cert_verify import coded_error, csr_meta, host_healthy_for_exit, maintenance_privilege, spki_sha256
except ImportError:
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "plugins", "module_utils"))
    from site_vmware_cert_verify import coded_error, csr_meta, host_healthy_for_exit, maintenance_privilege, spki_sha256  # type: ignore

try:
    from pyVmomi import VmomiSupport, vim, vmodl
    HAS_PYVMOMI = True
except ImportError:
    HAS_PYVMOMI = False

try:
    from cryptography import x509
    from cryptography.x509.oid import NameOID
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, rsa
    HAS_CRYPTO = True
    # subject parts by their OID: what vCenter's tls-csr call takes
    PART = dict((o.dotted_string, n) for o, n in (
        (NameOID.COMMON_NAME, "commonName"), (NameOID.ORGANIZATION_NAME, "organizationName"),
        (NameOID.ORGANIZATIONAL_UNIT_NAME, "organizationalUnitName"), (NameOID.LOCALITY_NAME, "localityName"),
        (NameOID.STATE_OR_PROVINCE_NAME, "stateOrProvinceName"), (NameOID.COUNTRY_NAME, "countryName"),
        (NameOID.EMAIL_ADDRESS, "emailAddress")))
except ImportError:
    HAS_CRYPTO = False
    PART = {}

CSR_PATH = "/vcenter/certificate-management/vcenter/tls-csr"
CSR_FIELDS = ("organization", "organization_unit", "locality", "state_or_province", "country", "email_address")
REQUEST_SAN = ("fqdn", "short", "ip")


def fault_text(e):
    """A vSphere fault (or any error) as one line. A missing privilege is named: that is what to grant."""
    pid = getattr(e, "privilegeId", None)
    if pid:
        return "the vCenter account lacks the privilege %s" % pid
    msg = getattr(e, "msg", None) or str(e)
    msg = " ".join(str(msg).split())
    name = type(e).__name__.split(".")[-1]
    return "%s: %s" % (name, msg) if msg and name not in msg else (msg or name)


def utc(d):
    """A datetime in UTC (one without a zone is taken as UTC)."""
    return d.replace(tzinfo=datetime.timezone.utc) if d.tzinfo is None else d.astimezone(datetime.timezone.utc)


def days_left(not_after, now=None):
    """Whole days until not_after (a datetime): 0 = today or within 24 hours, -1 = expired within the last day."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    return int((utc(not_after) - now).total_seconds() // 86400)


def dn_pairs(dn):
    """'CN=a, OU=b\\, c, O=d' -> [('CN', 'a'), ('OU', 'b, c'), ('O', 'd')] (the key in upper case)."""
    out, cur, esc = [], "", False
    for ch in str(dn or ""):
        if esc:
            cur += ch
            esc = False
        elif ch == "\\":
            esc = True
        elif ch in ",+":
            out.append(cur)
            cur = ""
        else:
            cur += ch
    out.append(cur)
    pairs = []
    for part in out:
        if "=" in part:
            k, v = part.split("=", 1)
            pairs.append((k.strip().upper(), v.strip()))
    return pairs


def same_dn(a, b):
    """The same distinguished name, whatever the order and spacing (a self-signed certificate: subject = issuer)."""
    pa, pb = dn_pairs(a), dn_pairs(b)
    return bool(pa) and sorted((k, v.lower()) for k, v in pa) == sorted((k, v.lower()) for k, v in pb)


CURVES = {"secp256r1": "P-256", "secp384r1": "P-384", "secp521r1": "P-521"}


def cert_meta(c):
    """The rest of what a certificate says, for the inventory (the same fields as the Linux and Windows reports):
    {serial, sha1, sha256, key, sig_alg, ca, tier}."""
    pk = c.public_key()
    if isinstance(pk, rsa.RSAPublicKey):
        key = "RSA %d" % pk.key_size
    elif isinstance(pk, ec.EllipticCurvePublicKey):
        key = "EC " + CURVES.get(pk.curve.name, pk.curve.name)
    else:
        key = type(pk).__name__.replace("PublicKey", "").lstrip("_")
    try:
        ca = bool(c.extensions.get_extension_for_class(x509.BasicConstraints).value.ca)
    except x509.ExtensionNotFound:
        ca = False
    self_signed = c.subject == c.issuer
    try:
        signs = bool(c.extensions.get_extension_for_class(x509.KeyUsage).value.key_cert_sign)
    except x509.ExtensionNotFound:
        signs = False
    try:
        sig = c.signature_algorithm_oid._name
    except AttributeError:
        sig = c.signature_algorithm_oid.dotted_string
    serial = "%X" % c.serial_number
    return {"serial": ("0" if len(serial) % 2 else "") + serial, "sha1": c.fingerprint(hashes.SHA1()).hex().upper(),
            "sha256": c.fingerprint(hashes.SHA256()).hex().upper(), "key": key, "sig_alg": sig, "ca": ca,
            # root: a self-signed CA that signs certificates - not a server's own self-signed one (openssl req -x509 says CA:TRUE)
            "tier": "root" if ca and self_signed and signs else ("self-signed" if self_signed else ("intermediate" if ca else "ca-signed"))}


def cert_record(der, now=None):
    """A certificate (DER) -> {subject, issuer, sans, not_after, expires, days, self_signed}, and cert_meta's fields."""
    c = x509.load_der_x509_certificate(der)
    na = c.not_valid_after_utc if hasattr(c, "not_valid_after_utc") else utc(c.not_valid_after)
    try:
        ext = c.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        sans = [str(n) for n in ext.get_values_for_type(x509.DNSName)] + [str(n) for n in ext.get_values_for_type(x509.IPAddress)]
    except x509.ExtensionNotFound:
        sans = []
    subject, issuer = c.subject.rfc4514_string(), c.issuer.rfc4514_string()
    return {"subject": subject, "issuer": issuer, "sans": sans, "not_after": na.strftime("%Y-%m-%d %H:%M UTC"),
            "expires": na.strftime("%Y-%m-%d"), "public_key_sha256": spki_sha256(c), "days": days_left(na, now), "self_signed": c.subject == c.issuer,
            "parts": [[PART.get(a.oid.dotted_string, a.oid.dotted_string), a.value] for a in c.subject], **cert_meta(c)}


def tls_der(host, port, timeout):
    """The certificate a TLS server presents (DER), not checked: an expired or untrusted one is read all the same."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    sock = socket.create_connection((host, port), timeout=timeout)
    try:
        tls = ctx.wrap_socket(sock, server_hostname=host)
        try:
            return tls.getpeercert(binary_form=True)
        finally:
            tls.close()
    finally:
        sock.close()


def _first(parts, *names):
    for k, v in parts:
        if k in names:
            return v
    return ""


def csr_spec(cur, name, fields=None, required_names=()):
    """The body of vCenter's tls-csr call: the current certificate's subject and names (cur: a cert_record),
    a field set in fields over it. vCenter's API wants organization, organization_unit, locality,
    state_or_province and country; one the certificate does not have goes empty (the PKI sets the
    subject by its own rules)."""
    f = dict((k, v) for k, v in (fields or {}).items() if v not in (None, ""))
    parts = cur.get("parts") or []
    spec = {"common_name": _first(parts, "commonName") or name,
            "organization": _first(parts, "organizationName"),
            "organization_unit": _first(parts, "organizationalUnitName"),
            "locality": _first(parts, "localityName"),
            "state_or_province": _first(parts, "stateOrProvinceName"),
            "country": _first(parts, "countryName"),
            "email_address": _first(parts, "emailAddress")}
    for k in CSR_FIELDS:
        if k in f:
            spec[k] = str(f[k])
    if f.get("key_size"):
        spec["key_size"] = int(f["key_size"])
    names = list(cur.get("sans") or []) + [spec["common_name"]] + list(required_names)
    spec["subject_alt_name"] = []
    seen = set()
    for san in names:
        if san and san.lower() not in seen:
            spec["subject_alt_name"].append(san)
            seen.add(san.lower())
    return spec


def _ip(value):
    try:
        return ipaddress.ip_address((value or "").split("%", 1)[0])
    except ValueError:
        return None


def _required_sans(name, hostname, addresses, kinds):
    """Return typed SANs and the FQDN for the CN."""
    hostname = (hostname or "").strip().rstrip(".")
    if _ip(hostname):
        hostname = ""
    ips = [addr for addr in map(_ip, addresses) if addr is not None and not addr.is_unspecified]
    names = {"fqdn": ["dns:" + hostname] if "." in hostname else [],
             "short": ["dns:" + hostname.split(".")[0]] if hostname else [],
             "ip": ["ip:" + str(addr) for addr in ips] if any(addr.version == 4 for addr in ips) else []}
    unavailable = [kind for kind in kinds if not names[kind]]
    if unavailable:
        raise RuntimeError("SA-VMCERT-23: %s has no configured %s to request in its SAN. Fix: Check VMware DNS and "
                           "management network settings, or set vmware_cert_request_san to the names the host gives."
                           % (name, ", ".join(unavailable)))
    if not names["fqdn"]:
        raise RuntimeError("SA-VMCERT-23: %s has no configured FQDN to use as its CSR CN. Fix: Check VMware DNS settings." % name)
    return list(dict.fromkeys(san for kind in kinds for san in names[kind])), hostname


class Api(object):
    """vCenter's REST API with the credential's account: /api (vCenter 7 and later), else /rest (6.7)."""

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

    def appliance_network(self, path):
        path = ("/rest" if self.old else "/api") + "/appliance/networking/" + path
        code, data = self.call("GET", path)
        if code != 200:
            raise RuntimeError("vCenter could not read %s (HTTP %s: %s)" % (path, code, error_text(data)))
        return data.get("value") if self.old else data

    def tls_csr(self, name, spec):
        if self.old:
            code, d = self.call("POST", "/rest" + CSR_PATH, {"spec": spec})
            d = d.get("value") if isinstance(d, dict) and "value" in d else d
        else:
            code, d = self.call("POST", "/api" + CSR_PATH, spec)
        if code == 404:
            raise RuntimeError("vCenter %s has no certificate API (%s, HTTP 404): it comes with vCenter 6.7 Update 2 and later - "
                               "make the CSR in the vSphere Client (Administration > Certificate Management > Machine SSL "
                               "Certificate > Generate Certificate Signing Request)" % (name, CSR_PATH))
        if code in (401, 403):
            raise RuntimeError("vCenter %s refused to make the CSR (HTTP %d: %s): the account needs the privileges "
                               "CertificateManagement.Manage and CertificateManagement.Administer - administrator@vsphere.local, a member "
                               "of the single sign-on group CAAdmins, or a role with Certificate Management given as a Global Permission"
                               % (name, code, error_text(d)))
        if code not in (200, 201) or not isinstance(d, dict) or not d.get("csr"):
            raise RuntimeError("vCenter %s did not make the CSR (HTTP %s: %s) - if it names a subject field, set it in "
                               "vmware_cert_csr_fields (the PKI sets the subject by its own rules)" % (name, code, error_text(d)))
        return d["csr"]


def error_text(d):
    """vCenter's error body as one line: its messages, else the text."""
    if isinstance(d, dict):
        v = d.get("value") if isinstance(d.get("value"), dict) else d
        msgs = [m.get("default_message", "") for m in (v.get("messages") or []) if isinstance(m, dict)]
        if msgs:
            return "; ".join(x for x in msgs if x)
        return json.dumps(d)[:300]
    return str(d or "")[:300]


def _place(h):
    """(cluster, datacenter) of a host: its cluster ('' for a host on its own) and datacenter."""
    cluster, p = "", h.parent
    if isinstance(p, vim.ClusterComputeResource):
        cluster = p.name
    while p is not None and not isinstance(p, vim.Datacenter):
        p = getattr(p, "parent", None)
    return cluster, (p.name if p is not None else "")


def _host_pems(content, hosts):
    """{host name: its certificate (PEM)} - config.certificate of every host in one call (not each host's whole
    configuration). {} when vCenter does not give it: the hosts are still listed, without fingerprints."""
    try:
        pc = vmodl.query.PropertyCollector
        spec = pc.FilterSpec(objectSet=[pc.ObjectSpec(obj=h) for h in hosts],
                             propSet=[pc.PropertySpec(type=vim.HostSystem, pathSet=["name", "config.certificate"])])
        out = {}
        for o in content.propertyCollector.RetrieveContents([spec]):
            v = dict((p.name, p.val) for p in o.propSet)
            raw = v.get("config.certificate")
            if v.get("name") and raw:
                out[v["name"]] = raw if isinstance(raw, (bytes, bytearray)) else bytes(int(b) & 0xFF for b in raw)
        return out
    except Exception:                           # noqa: BLE001
        return {}


def _pem_meta(pem):
    """A host's PEM certificate -> cert_meta's fields and its names (the inventory); {} when it cannot be read."""
    try:
        c = x509.load_pem_x509_certificate(bytes(pem))
    except Exception:                           # noqa: BLE001
        return {}
    m = dict(cert_meta(c), public_key_sha256=spki_sha256(c))
    try:
        ext = c.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        m["sans"] = [str(n) for n in ext.get_values_for_type(x509.DNSName)] + [str(n) for n in ext.get_values_for_type(x509.IPAddress)]
    except x509.ExtensionNotFound:
        pass
    return m


def _read(content, name, esxi, timeout, certs, not_checked):
    host, port = host_port(name)
    try:
        rec = cert_record(tls_der(host, port, timeout))
        rec.pop("parts", None)
        rec.update(vcenter=name, kind="vcenter", name=host, port=port, cluster="", datacenter="", status="",
                   product=getattr(content.about, "fullName", "") or "")
        certs.append(rec)
    except Exception as e:                      # noqa: BLE001
        not_checked.append({"vcenter": name, "kind": "vcenter", "name": host,
                            "why": "its certificate could not be read on port %d: %s" % (port, e)})
    if not esxi:
        return None
    view = content.viewManager.CreateContainerView(content.rootFolder, [vim.HostSystem], True)
    try:
        hosts = list(view.view)
    finally:
        view.Destroy()
    now = datetime.datetime.now(datetime.timezone.utc)
    pems = _host_pems(content, hosts)
    for h in sorted(hosts, key=lambda x: x.name):
        try:
            state = str(h.runtime.connectionState)
            if state != "connected":
                not_checked.append({"vcenter": name, "kind": "esxi", "name": h.name, "why": "not connected (%s)" % state, "connection": state})
                continue
            cm = h.configManager.certificateManager
            info = cm.certificateInfo if cm is not None else None
            if info is None or info.notAfter is None:
                not_checked.append({"vcenter": name, "kind": "esxi", "name": h.name, "why": "the host reports no certificate"})
                continue
            cluster, dc = _place(h)
            na = utc(info.notAfter)
            certs.append({"vcenter": name, "kind": "esxi", "name": h.name, "cluster": cluster, "datacenter": dc,
                          "subject": info.subject or "", "issuer": info.issuer or "", "sans": [],
                          "not_after": na.strftime("%Y-%m-%d %H:%M UTC"), "expires": na.strftime("%Y-%m-%d"),
                          "days": days_left(na, now), "self_signed": same_dn(info.subject, info.issuer),
                          "status": str(info.status or ""), "product": "",
                          "in_maintenance": bool(getattr(h.runtime, "inMaintenanceMode", False))})
            # the fingerprints, serial, key and names, from the certificate itself (the inventory)
            meta = _pem_meta(pems[h.name]) if h.name in pems else {}
            if meta:
                certs[-1].update(dict((k, v) for k, v in meta.items() if k != "sans" or not certs[-1]["sans"]))
        except Exception as e:                  # noqa: BLE001
            not_checked.append({"vcenter": name, "kind": "esxi", "name": getattr(h, "name", "?"),
                                "why": "its certificate could not be read: %s" % fault_text(e)})
    return None


def _host(content, name):
    view = content.viewManager.CreateContainerView(content.rootFolder, [vim.HostSystem], True)
    try:
        found = [h for h in view.view if h.name == name]
    finally:
        view.Destroy()
    if not found:
        raise RuntimeError("vCenter has no host %s (any more)" % name)
    if len(found) != 1:
        raise RuntimeError(coded_error("SA-VMCERT-20", "multiple hosts named %s in vCenter" % name))
    return found[0]


def _esxi_required_sans(host, kinds):
    network = host.config.network
    hostname = host.name.rstrip(".")
    if "." not in hostname or _ip(hostname):
        dns = _safe_attr(network, "dnsConfig")
        label = _safe_attr(dns, "hostName", default="").rstrip(".")
        domain = _safe_attr(dns, "domainName", default="").strip(".")
        if label:
            hostname = ".".join([label, domain]) if domain and "." not in label else label
    addresses = []
    if "ip" in kinds:
        manager = getattr(host.configManager, "virtualNicManager", None)
        mgmt = manager.QueryNetConfig(nicType="management") if manager else None
        selected = set(_safe_attr(mgmt, "selectedVnic", default=[]))
        vnics = _safe_attr(network, "vnic", default=[])
        if selected:
            vnics = [nic for nic in (_safe_attr(mgmt, "candidateVnic", default=[]) or vnics)
                     if nic.key in selected or nic.device in selected]
        else:
            vnics = [nic for nic in vnics if nic.device == "vmk0"]
        for nic in vnics:
            ip = _safe_attr(nic, "spec", "ip")
            addresses.append(_safe_attr(ip, "ipAddress"))
            addresses.extend(addr.ipAddress for addr in _safe_attr(ip, "ipV6Config", "ipV6Address", default=[]))
    return _required_sans(host.name, hostname, addresses, kinds)


def _vcenter_required_sans(api, name, kinds):
    hostname = api.appliance_network("dns/hostname")
    addresses = []
    if "ip" in kinds:
        nic = api.appliance_network("interfaces/nic0")
        addresses.append((nic.get("ipv4") or {}).get("address"))
        addresses.extend(addr.get("address") for addr in (nic.get("ipv6") or {}).get("addresses") or [])
    return _required_sans(name, hostname, addresses, kinds)


def _esxi_csr(cm, names):
    generate = cm.GenerateCertificateSigningRequest
    if names:
        # A negotiated SOAP version below 9.0 drops the SAN field during serialization.
        try:
            spec_type = vim.host.CertificateManager.CertificateSpec
            san_version = spec_type._GetPropertyInfo("subjectAlternativeNames").version
        except AttributeError:
            spec_type = None
        peer = _safe_attr(cm, "_stub", "version")
        if spec_type and (not peer or VmomiSupport.IsChildVersion(peer, san_version)):
            spec = spec_type(kind="Machine", subjectAlternativeNames=names)
            try:
                return generate(useIpAddressAsCommonName=False, spec=spec)
            except (vmodl.fault.InvalidArgument, vmodl.fault.NotSupported, vmodl.fault.MethodNotFound,
                    vmodl.fault.InvalidRequest):
                pass
            except TypeError as e:
                if "unexpected keyword argument 'spec'" not in str(e):
                    raise
    return generate(useIpAddressAsCommonName=False)


def make_csrs(module, items, fields, validate_certs, timeout, request_san=REQUEST_SAN):
    request_san = request_san or REQUEST_SAN
    host_names = list(request_san) == ["host"]      # [host]: the names the host gives, unchecked (before 1.149.3; the e2e simulator)
    out = []
    for it in items:
        saved = it.get("saved_csr")
        r = {"vcenter": it.get("vcenter", ""), "kind": it.get("kind", ""), "name": it.get("name", ""), "id": it.get("id", ""),
             "csr": "", "csr_subject": "", "csr_names": [], "csr_sha256": "", "public_key_sha256": "",
             "csr_key": "", "planned_sans": [], "key_generated": False, "error": "", "code": ""}
        out.append(r)
        try:
            rejected_by = "vCenter ignored the requested names"
            host, port = host_port(r["vcenter"])
            if r["kind"] == "vcenter":
                if not saved:
                    cur = cert_record(tls_der(host, port, timeout))
                api = Api(host, port, validate_certs, timeout)
                api.login(r["vcenter"])
                try:
                    required, fqdn = _vcenter_required_sans(api, r["name"], request_san) if not host_names else ([], "")
                    if not saved:
                        spec = csr_spec(cur, host, fields, [san.split(":", 1)[1] for san in required])
                        if fqdn:
                            spec["common_name"] = fqdn      # the primary name (CN) is the FQDN, whatever the old certificate had
                        r["planned_sans"] = spec["subject_alt_name"]
                        if not module.check_mode:
                            r["csr"] = api.tls_csr(r["vcenter"], spec)
                finally:
                    api.logout()
            elif r["kind"] == "esxi":
                si = connect(r["vcenter"], validate_certs, timeout)
                try:
                    esxi = _host(si.RetrieveContent(), r["name"])
                    required, fqdn = _esxi_required_sans(esxi, request_san) if not host_names else ([], "")
                    r["planned_sans"] = [san.split(":", 1)[1] for san in required]
                    if not saved and not module.check_mode:
                        version = _safe_attr(esxi, "config", "product", "version", default="version unknown")
                        rejected_by = "ESXi %s ignored the requested names" % version
                        r["csr"] = _esxi_csr(esxi.configManager.certificateManager, r["planned_sans"])
                finally:
                    disconnect(si)
            else:
                raise RuntimeError("kind must be vcenter or esxi, not %s" % r["kind"])
            if saved:
                r["csr"] = saved
                rejected_by = "saved CSR"
            elif module.check_mode:
                continue
            else:
                r["key_generated"] = True
            meta = csr_meta(r["csr"])
            r["csr_subject"] = meta["subject"]
            r["csr_names"] = meta["sans"]
            missing = [san for san in required if san.lower() not in meta["norm_sans"]]
            what = []
            if missing:
                what.append("%s in its SAN" % ", ".join(san.split(":", 1)[1] for san in missing))
            if fqdn and meta["cn"].strip().lower() != fqdn.lower():
                what.append("%s as its CN (primary name)" % fqdn)
            if what:
                raise RuntimeError(coded_error("SA-VMCERT-23", "%s CSR lacks %s (%s)" % (r["name"], " and ".join(what), rejected_by)))
            r["csr_sha256"] = meta["csr_sha256"]
            r["public_key_sha256"] = meta["public_key_sha256"]
            r["csr_key"] = meta["key"]
        except Exception as e:                  # noqa: BLE001
            r["csr"] = ""
            r["error"] = fault_text(e) if not isinstance(e, RuntimeError) else str(e)
            r["code"] = "SA-VMCERT-23" if r["error"].startswith("SA-VMCERT-23:") else "SA-VMCERT-08"
    return out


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


def check_evacuation_ready(h):
    """Verify whether host h can safely enter maintenance mode without powering off any VM.
    Returns (ok, code, reason_or_state)."""
    rt = getattr(h, "runtime", None)
    conn = str(getattr(rt, "connectionState", "") or "")
    if conn != "connected":
        return False, "SA-VMCERT-04", coded_error("SA-VMCERT-04", "host %s is %s in vCenter" % (h.name, conn or "unknown"))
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
        return False, "SA-VMCERT-05", coded_error(
            "SA-VMCERT-05",
            "host %s has %d running VM(s) (%s) and is not in a DRS cluster (never powers VMs off)" % (h.name, len(running), vm_names),
        )
    drs_on = bool(getattr(drs_cfg, "enabled", False))
    drs_mode = str(getattr(drs_cfg, "defaultVmBehavior", "") or "")
    if not drs_on or drs_mode != "fullyAutomated":
        return False, "SA-VMCERT-05", coded_error(
            "SA-VMCERT-05",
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
        return False, "SA-VMCERT-05", coded_error(
            "SA-VMCERT-05",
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
        return False, "SA-VMCERT-05", coded_error(
            "SA-VMCERT-05",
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


def enter_maintenance_one(h, vsan_mode="ensureObjectAccessibility", timeout=1800, check_mode=False, sleep=time.sleep, clock=time.time):
    """Enter maintenance mode on one ESXi host (vSAN-aware, never powers off VMs)."""
    running_cnt = len(host_running_vms(h))
    ok, code, why = check_evacuation_ready(h)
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
                "name": h.name, "status": "failed", "changed": False, "code": "SA-VMCERT-06",
                "detail": coded_error("SA-VMCERT-06", "enter maintenance mode on %s failed: %s" % (h.name, err)),
                "vsan_enabled": vsan_on, "running_vms": running_cnt,
            }
    except Exception as e:                      # noqa: BLE001
        return {
            "name": h.name, "status": "failed", "changed": False, "code": "SA-VMCERT-06",
            "detail": coded_error("SA-VMCERT-06", "enter maintenance mode on %s failed: %s" % (h.name, fault_text(e))),
            "vsan_enabled": vsan_on, "running_vms": running_cnt,
        }
    if not bool(getattr(h.runtime, "inMaintenanceMode", False)):
        return {
            "name": h.name, "status": "failed", "changed": False, "code": "SA-VMCERT-06",
            "detail": coded_error("SA-VMCERT-06", "host %s did not report inMaintenanceMode=true after task completed" % h.name),
            "vsan_enabled": vsan_on, "running_vms": running_cnt,
        }
    return {
        "name": h.name, "status": "entered", "changed": True, "code": "",
        "detail": "entered maintenance mode%s" % (" (vSAN: %s)" % vsan_mode if vsan_on else ""),
        "vsan_enabled": vsan_on, "running_vms": running_cnt,
    }


def exit_maintenance_one(h, timeout=1800, check_mode=False, sleep=time.sleep, clock=time.time):
    """Exit maintenance mode on one ESXi host only when connected and healthy."""
    if not bool(getattr(getattr(h, "runtime", None), "inMaintenanceMode", False)):
        return {
            "name": h.name, "status": "not in maintenance", "changed": False, "code": "",
            "detail": "host is not in maintenance mode",
        }
    ok, why = host_healthy_for_exit(h, 0 if check_mode else timeout, sleep, clock)
    if not ok:
        return {
            "name": h.name, "status": "failed", "changed": False, "code": "SA-VMCERT-07",
            "detail": coded_error("SA-VMCERT-07", "refused to exit maintenance mode on %s: %s" % (h.name, why)),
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
                "name": h.name, "status": "failed", "changed": False, "code": "SA-VMCERT-07",
                "detail": coded_error("SA-VMCERT-07", "exit maintenance mode on %s failed: %s" % (h.name, err)),
            }
    except Exception as e:                      # noqa: BLE001
        return {
            "name": h.name, "status": "failed", "changed": False, "code": "SA-VMCERT-07",
            "detail": coded_error("SA-VMCERT-07", "exit maintenance mode on %s failed: %s" % (h.name, fault_text(e))),
        }
    if bool(getattr(h.runtime, "inMaintenanceMode", False)):
        return {
            "name": h.name, "status": "failed", "changed": False, "code": "SA-VMCERT-07",
            "detail": coded_error("SA-VMCERT-07", "host %s remained inMaintenanceMode=true after exit task" % h.name),
        }
    return {
        "name": h.name, "status": "exited", "changed": True, "code": "",
        "detail": "exited maintenance mode",
    }


def run_maintenance(module, action, items, vsan_mode, timeout, validate_certs, conn_timeout):
    out = []
    by_vc = {}
    for it in items:
        if it.get("kind", "esxi") != "esxi":
            continue
        by_vc.setdefault(it.get("vcenter", ""), []).append(it)
    for vc_name, vc_items in by_vc.items():
        si = None
        try:
            si = connect(vc_name, validate_certs, conn_timeout)
            content = si.RetrieveContent()
            for it in vc_items:
                try:
                    h = _host(content, it.get("name", ""))
                    entering = action == "maintenance_enter"
                    if bool(h.runtime.inMaintenanceMode) != entering:
                        try:
                            granted = maintenance_privilege(content, h)
                        except Exception:  # noqa: BLE001
                            granted = False
                        if not granted:
                            code = "SA-VMCERT-22"
                            out.append(dict(vcenter=vc_name, name=h.name, status="failed", changed=False, code=code,
                                            detail=coded_error(code, "maintenance privilege could not be verified on %s" % h.name)))
                            continue
                    if action == "maintenance_enter":
                        res = enter_maintenance_one(h, vsan_mode=vsan_mode, timeout=timeout, check_mode=module.check_mode)
                    else:
                        res = exit_maintenance_one(h, timeout=timeout, check_mode=module.check_mode)
                    res["vcenter"] = vc_name
                    out.append(res)
                except Exception as e:          # noqa: BLE001
                    code = "SA-VMCERT-04" if "no host" in str(e).lower() else ("SA-VMCERT-06" if action == "maintenance_enter" else "SA-VMCERT-07")
                    out.append({
                        "vcenter": vc_name, "name": it.get("name", ""), "status": "failed", "changed": False,
                        "code": code, "detail": coded_error(code, str(e) if isinstance(e, RuntimeError) else fault_text(e)),
                    })
        except Exception as e:                  # noqa: BLE001
            code = "SA-VMCERT-06" if action == "maintenance_enter" else "SA-VMCERT-07"
            for it in vc_items:
                out.append({
                    "vcenter": vc_name, "name": it.get("name", ""), "status": "failed", "changed": False,
                    "code": code, "detail": coded_error(code, str(e) if isinstance(e, RuntimeError) else fault_text(e)),
                })
        finally:
            if si is not None:
                disconnect(si)
    return out


def main():
    module = AnsibleModule(
        argument_spec=dict(action=dict(type="str", choices=["read", "csr", "maintenance_enter", "maintenance_exit"], default="read"),
                           vcenters=dict(type="list", elements="str", default=[]),
                           esxi=dict(type="bool", default=True),
                           items=dict(type="list", elements="dict", default=[]),
                           fields=dict(type="dict", default={}),
                           request_san=dict(type="list", elements="str", default=list(REQUEST_SAN)),
                           vsan_mode=dict(type="str", choices=["ensureObjectAccessibility", "evacuateAllData", "noAction"],
                                          default="ensureObjectAccessibility"),
                           maintenance_timeout=dict(type="int", default=1800),
                           validate_certs=dict(type="bool", default=True),
                           timeout=dict(type="int", default=30)),
        supports_check_mode=True,
    )
    p = module.params
    if not HAS_PYVMOMI:
        module.fail_json(msg="pyVmomi is not installed in the execution environment (the vmware.vmware collection needs it too)")
    if not HAS_CRYPTO:
        module.fail_json(msg="the Python library cryptography is not in the execution environment (ansible-core needs it: an "
                             "execution environment without it is broken - see docs/EXECUTION_ENVIRONMENT.md)")
    if p["action"] == "csr":
        if set(p["request_san"]).difference(REQUEST_SAN) and p["request_san"] != ["host"]:
            module.fail_json(msg="vmware_cert_request_san accepts fqdn, short and ip - or [host] alone (the names the host gives, unchecked)")
        made = make_csrs(module, p["items"], p["fields"], p["validate_certs"], p["timeout"], p["request_san"])
        module.exit_json(changed=any(m["key_generated"] for m in made), made=made, check_mode=module.check_mode)
    if p["action"] in ("maintenance_enter", "maintenance_exit"):
        res = run_maintenance(module, p["action"], p["items"], p["vsan_mode"], p["maintenance_timeout"], p["validate_certs"], p["timeout"])
        module.exit_json(changed=any(r.get("changed") for r in res), maintenance=res, check_mode=module.check_mode)
    certs, not_checked = [], []
    _, statuses = each_vcenter(module, lambda si, content, name: _read(content, name, p["esxi"], p["timeout"], certs, not_checked),
                               p["vcenters"], p["validate_certs"], "the certificates", timeout=p["timeout"])
    module.exit_json(changed=False, certs=certs, not_checked=not_checked, vcenters=statuses)


if __name__ == "__main__":
    main()
