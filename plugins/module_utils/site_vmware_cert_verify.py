# -*- coding: utf-8 -*-
"""Shared CSR/certificate parsing, verification, and coded error helpers (SA-VMCERT-xx)
for VMware certificate request and install modules."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

import base64
import datetime
import hashlib
import io
import ipaddress
import re
import warnings
import zipfile

try:
    from cryptography import x509
    from cryptography.hazmat.primitives.asymmetric import ec, rsa
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat, pkcs7
    from cryptography.x509.oid import NameOID
    HAS_CRYPTO = True
except ImportError:
    HAS_CRYPTO = False

ERROR_CODES = {
    "SA-VMCERT-01": "Set vmware_cert_request_for to exact vCenter/ESXi host names (no wildcards) and clear any Limit excluding localhost",
    "SA-VMCERT-02": "Enable at least one output: vmware_cert_request_servicenow: true, vmware_cert_request_email, or vmware_cert_request_dir",
    "SA-VMCERT-03": "Attach the 'ServiceNow API' credential and ensure cert_renew_servicenow is catalog",
    "SA-VMCERT-04": "Verify the exact host name in vCenter, check vmware_vcenters, and ensure the host is connected",
    "SA-VMCERT-05": "Enable fully automated DRS with capacity on another host or vMotion VMs off manually before retrying (never powers VMs off)",
    "SA-VMCERT-06": "Check running VMs, vSAN health, or raise vmware_cert_maintenance_timeout and retry entering maintenance mode",
    "SA-VMCERT-07": "Inspect the host in vCenter (connection, alarms, quarantine) and exit maintenance mode manually once healthy",
    "SA-VMCERT-08": "Verify vCenter credential privileges (Certificate Management / Host certificate) and host connectivity, then retry",
    "SA-VMCERT-09": "Check directory/SMB path, 'Windows file share' credential (user@YOURDOMAIN.MIL), smbprotocol, and Modify permissions",
    "SA-VMCERT-10": "Set report_email_smtp_host and report_email_from (and SMTP relay credential if needed) in group_vars/all.yml",
    "SA-VMCERT-11": "Place the PKI-issued certificate (.cer/.crt/.pem/.p7b) in <dir>/<host>/ and re-run the check",
    "SA-VMCERT-12": "Ensure the issued certificate matches this host's pending CSR; if the key was overwritten, re-request a new CSR",
    "SA-VMCERT-13": "Re-issue the certificate with the host's exact FQDN/IP in SAN and CN (or set cert_install_fewer_names: true if fewer SANs are intentional)",
    "SA-VMCERT-14": "Obtain a currently valid certificate with at least cert_install_min_days remaining from the PKI",
    "SA-VMCERT-15": "Provide the complete DoD PKI CA chain (.p7b or cert_install_ca_bundle) and ensure it chains to a trusted root",
    "SA-VMCERT-16": "Set vpxd.certmgmt.mode to custom in vCenter, ensure host connectivity, and re-run check if the host cert changed",
    "SA-VMCERT-17": "Verify hostd/rhttpproxy on the ESXi host, check firewall to port 443, or raise vmware_cert_install_host_wait",
    "SA-VMCERT-18": "Set vmware_cert_install_source (servicenow or directory) and provide RITM or directory/host targets",
    "SA-VMCERT-19": "Use the existing pending request/CSR to install, or set vmware_cert_request_replace_pending: true to replace the pending key",
    "SA-VMCERT-20": "Use an unambiguous FQDN or narrow vmware_vcenters",
    "SA-VMCERT-21": "Use an SMB share or expose the same persistent mount to the request, renewal and install execution nodes",
    "SA-VMCERT-23": "Upgrade to a vSphere version that honours the CSR spec, or set vmware_cert_request_san to the names the host gives",
    "SA-VMCERT-24": "Set the ESXi host name and DNS domain manually with esxcli system hostname set --host=<host> --domain=<domain> (or disable DHCP DNS first)",
    "SA-VMCERT-22": "Grant Host.Config.Maintenance on the target ESXi host to the vCenter credential",
    # 1.157.0: the ESXi certificate over SSH (the CSR made with the host's own openssl, the issued certificate written as rui.crt)
    "SA-VMCERT-25": "Lockdown mode is on (or could not be read): answer true to 'Turn lockdown off for the run?' (vmware_esxi_lockdown_off_for_run; normal lockdown only - no such question on the survey: run AAP - set up job templates for this template), or set Lockdown Mode to Disabled in vCenter for the run (strict lockdown: only that). The job refuses any host in lockdown, Exception Users or not",
    "SA-VMCERT-26": "The SSH step failed: attach a Machine credential with the host's local administrator (root), keep vmware_esxi_ssh_manage on (or SSH on), open TCP 22 from the execution node, set vmware_esxi_ssh_address_map when the host's vCenter name does not resolve",
    "SA-VMCERT-27": "The staged private key is gone from the host (removed, or lost at a reboot before /sbin/auto-backup.sh ran): run VMware - ESXi CSR over SSH again and have the PKI issue a new certificate",
    "SA-VMCERT-28": "The staged key does not match the certificate's public key: run VMware - ESXi CSR over SSH again (or install the certificate issued for this key)",
    "SA-VMCERT-29": "The install failed and the old certificate was PUT BACK (rui.crt/rui.key.<stamp>.bak): look at hostd and vpxa on the host (/var/log/hostd.log), then run the install workflow again",
    "SA-VMCERT-30": "The install failed and the put-back failed too: the host may serve no working certificate - restore /etc/vmware/ssl/rui.crt.<stamp>.bak and rui.key.<stamp>.bak over SSH or the DCUI, then /etc/init.d/hostd restart; /etc/init.d/vpxa restart",
    "SA-VMCERT-31": "Pick ESXi hosts only: a vCenter's own certificate is requested and installed with VMware - certificate request and its install workflow",
    "SA-VMCERT-32": "A certificate in the inbox matches no pending CSR key: it is listed, never installed - remove it from the inbox, or run the CSR job for its host first",
    "SA-VMCERT-33": "The host reached over SSH is not the host vCenter names (its UUID differs), or vCenter gave no UUID: check vmware_esxi_ssh_address_map and DNS; nothing was made or written",
    "SA-VMCERT-34": "Lockdown mode could not be turned off for the run, or NOT put back to normal: put it back by hand (vSphere Client > the host > Configure > System > Security Profile > Lockdown Mode > Normal); the vCenter account needs Host.Config.Settings",
    "SA-VMCERT-35": "A setting is not in the form the job needs (vmware_cert_csr_fields a mapping such as {organization: ..., country: US}; vmware_cert_install_host_tls_map entries address, address:port or {host, port} with a whole-number port): correct it in the survey or the Variables and run again - nothing was changed",
    "SA-VMCERT-36": "Lockdown left off by an earlier run (it died before its end put lockdown back) was put back to normal now from its record on the share (lockdown-restore/): nothing to do - look at why that run died (its AAP job number is on the line)",
    "SA-VMCERT-37": "vCenter would not reconnect the host with its new certificate (port 443 served it): the old certificate was put back over SSH, the services restarted and the host reconnected, then lockdown put back - check the issuer is in vCenter's trusted roots, then run the workflow again",
}

PEM_BLOCK = re.compile(
    r"-----BEGIN (CERTIFICATE|PKCS7|X509 CERTIFICATE|TRUSTED CERTIFICATE)-----\s+([A-Za-z0-9+/=\s]+?)-----END \1-----"
)
B64_ONLY = re.compile(r"^[A-Za-z0-9+/=\s]+$")


def coded_error(code, detail):
    """Format an operational error with its SA-VMCERT-xx code and one-line fix."""
    fix = ERROR_CODES.get(code, "see docs/VMWARE.md")
    msg = str(detail or "").strip().rstrip(".")
    return "%s: %s. Fix: %s" % (code, msg, fix) if msg else "%s: %s" % (code, fix)


def maintenance_privilege(content, host):
    """Check the active vCenter session's maintenance privilege on the host."""
    granted = content.authorizationManager.HasPrivilegeOnEntity(
        entity=host, sessionId=content.sessionManager.currentSession.key, privId=["Host.Config.Maintenance"]
    )
    return list(granted) == [True]


def host_healthy_for_exit(host, timeout, sleep, clock):
    """Wait for affirmative vCenter health before returning a host to service."""
    deadline = clock() + max(0, timeout)
    while True:
        try:
            rt = host.runtime
            conn = str(rt.connectionState)
            power = str(rt.powerState)
            health = str(host.overallStatus)
            if conn != "connected":
                why = "connectionState is %s" % conn
            elif power != "poweredOn":
                why = "powerState is %s" % power
            elif health != "green":
                why = "overallStatus is %s" % health
            elif getattr(rt, "inQuarantineMode", None) not in (None, False):
                why = "host is quarantined"
            else:
                return True, ""
        except Exception as e:  # noqa: BLE001
            why = "health could not be read (%s)" % e
        remaining = deadline - clock()
        if remaining <= 0:
            return False, why
        sleep(min(2, remaining))


def utcnow():
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def _utc(cert, which):
    v = getattr(cert, which + "_utc", None)
    if v is None:
        v = getattr(cert, which).replace(tzinfo=None)
    return v.replace(tzinfo=None)


def norm_name(name):
    """Normalize a SAN or hostname into 'dns:...', 'ip:...', 'email:...', or 'uri:...'."""
    s = str(name or "").strip()
    m = re.match(r"^(DNS|IP Address|IP|ipaddress|email|URI|url|dns)\s*[:=]\s*(.*)$", s, re.I)
    if not m:
        try:
            return "ip:" + str(ipaddress.ip_address(s))
        except ValueError:
            pass
        if "://" in s:
            return "uri:" + s
        if "@" in s:
            return "email:" + s
        return "dns:" + s.lower().rstrip(".")
    kind, value = m.group(1).strip().lower(), m.group(2).strip()
    kind = {"ip address": "ip", "ipaddress": "ip", "url": "uri"}.get(kind, kind)
    if kind == "ip":
        try:
            value = str(ipaddress.ip_address(value))
        except ValueError:
            value = value.lower()
    elif kind == "dns":
        value = value.lower().rstrip(".")
    return "%s:%s" % (kind, value)


def cert_names(cert, normalize=True):
    """Return typed SAN entries, normalizing DNS names for comparison by default."""
    try:
        ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return []
    out = []
    for g in ext:
        if isinstance(g, x509.DNSName):
            out.append("dns:" + (g.value.lower().rstrip(".") if normalize else g.value))
        elif isinstance(g, x509.IPAddress):
            out.append("ip:" + str(g.value))
        elif isinstance(g, x509.RFC822Name):
            out.append("email:" + g.value)
        elif isinstance(g, x509.UniformResourceIdentifier):
            out.append("uri:" + g.value)
    return out


def subject_cn(obj):
    """Return the first Common Name from a cryptography Certificate or CSR subject."""
    attrs = obj.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    return str(attrs[0].value) if attrs else ""


def is_ca(cert):
    try:
        return bool(cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca)
    except x509.ExtensionNotFound:
        return False


def spki_der(obj):
    return obj.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)


def spki_sha256(obj):
    return hashlib.sha256(spki_der(obj)).hexdigest()


def key_text(obj):
    k = obj.public_key()
    if isinstance(k, rsa.RSAPublicKey):
        return "RSA %d-bit" % k.key_size
    if isinstance(k, ec.EllipticCurvePublicKey):
        return "EC %s" % k.curve.name
    return type(k).__name__


def csr_meta(pem):
    """Parse a PEM CSR -> {subject, sans, raw_sans, csr_sha256, public_key_sha256, key}."""
    if isinstance(pem, bytes):
        text = pem.decode("ascii", "replace")
    else:
        text = str(pem or "")
    norm = text.replace("NEW CERTIFICATE REQUEST", "CERTIFICATE REQUEST")
    csr = x509.load_pem_x509_csr(norm.encode("ascii", "replace"))
    try:
        ext = csr.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        raw_sans = [str(n) for n in ext.get_values_for_type(x509.DNSName)] + [
            str(n) for n in ext.get_values_for_type(x509.IPAddress)
        ]
    except x509.ExtensionNotFound:
        raw_sans = []
    return {
        "subject": csr.subject.rfc4514_string(),
        "cn": subject_cn(csr),
        "sans": raw_sans,
        "norm_sans": cert_names(csr),
        "typed_sans": cert_names(csr, normalize=False),
        "csr_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "public_key_sha256": spki_sha256(csr),
        "key": key_text(csr),
    }


def _b64(body):
    try:
        return base64.b64decode(re.sub(r"\s+", "", body), validate=True)
    except (ValueError, TypeError):
        return None


def _tlv(data, i):
    tag, n = data[i], data[i + 1]
    i += 2
    if n & 0x80:
        k = n & 0x7F
        if not k or k > 4:
            raise ValueError("indefinite or too long a length")
        n = int.from_bytes(data[i:i + k], "big")
        i += k
    if i + n > len(data):
        raise ValueError("cut short")
    return tag, i, i + n


def p7_split(der):
    """Extract readable X.509 certs from a PKCS7 SignedData blob individually."""
    out = []
    try:
        _, i, _ = _tlv(der, 0)
        _, _, i = _tlv(der, i)
        _, i, _ = _tlv(der, i)
        _, i, end = _tlv(der, i)
        while i < end:
            tag, v, e = _tlv(der, i)
            if tag == 0xA0:
                while v < e:
                    _, _, ce = _tlv(der, v)
                    try:
                        with warnings.catch_warnings():
                            warnings.simplefilter("ignore")
                            out.append(x509.load_der_x509_certificate(der[v:ce]))
                    except Exception:
                        pass
                    v = ce
                break
            i = e
    except (ValueError, IndexError):
        raise ValueError("not a PKCS7 bundle")
    if not out:
        raise ValueError("no certificate in the PKCS7 bundle")
    return out


def _der_certs(der, p7_first=False):
    one = lambda b: [x509.load_der_x509_certificate(b)]  # noqa: E731
    loaders = (
        [pkcs7.load_der_pkcs7_certificates, p7_split, one]
        if p7_first
        else [one, pkcs7.load_der_pkcs7_certificates, p7_split]
    )
    for load in loaders:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                return list(load(der))
        except Exception:
            continue
    return []


def certs_in(data, depth=0):
    """Extract all X.509 certificates from PEM, DER, PKCS7 (.p7b), raw base64, or zip bytes."""
    if depth > 1:
        return []
    if data[:4] == b"PK\x03\x04":
        out = []
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                for info in z.infolist()[:50]:
                    if not info.is_dir() and info.file_size <= 1048576:
                        out.extend(certs_in(z.read(info), depth + 1))
        except (zipfile.BadZipfile, RuntimeError, ValueError):
            return []
        return out
    text = data.decode("utf-8", "replace")
    blocks = PEM_BLOCK.findall(text)
    if blocks:
        out = []
        for kind, body in blocks:
            der = _b64(body)
            if der is not None:
                out.extend(_der_certs(der, kind == "PKCS7"))
        return out
    stripped = text.strip()
    if stripped and B64_ONLY.match(stripped) and len(stripped) > 100:
        der = _b64(stripped)
        if der is not None:
            got = _der_certs(der)
            if got:
                return got
    return _der_certs(data)


def describe_cert(cert, now=None):
    """Describe a cryptography X509 Certificate in the site-automation install format."""
    now = now or utcnow()
    nb, na = _utc(cert, "not_valid_before"), _utc(cert, "not_valid_after")
    der = cert.public_bytes(Encoding.DER)
    return {
        "pem": cert.public_bytes(Encoding.PEM).decode("ascii"),
        "subject": cert.subject.rfc4514_string(),
        "cn": subject_cn(cert),
        "issuer": cert.issuer.rfc4514_string(),
        "serial": "%X" % cert.serial_number,
        "sha1": hashlib.sha1(der).hexdigest().upper(),
        "sha256": hashlib.sha256(der).hexdigest(),
        "public_key_sha256": spki_sha256(cert),
        "not_before": nb.strftime("%Y-%m-%d %H:%M UTC"),
        "not_after": na.strftime("%Y-%m-%d %H:%M UTC"),
        "not_before_epoch": int((nb - datetime.datetime(1970, 1, 1)).total_seconds()),
        "not_after_epoch": int((na - datetime.datetime(1970, 1, 1)).total_seconds()),
        "days": int((na - now).total_seconds() // 86400),
        "names": cert_names(cert),
        "key": key_text(cert),
        "ca": is_ca(cert),
        "self_signed": cert.subject == cert.issuer,
    }


def signed_by(cert, ca):
    """True when ca's key signed cert (and subject == issuer)."""
    try:
        cert.verify_directly_issued_by(ca)
        return True
    except AttributeError:
        try:
            aki = cert.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier).value.key_identifier
            ski = ca.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value.digest
            return cert.issuer == ca.subject and (aki is None or aki == ski)
        except x509.ExtensionNotFound:
            return cert.issuer == ca.subject
    except Exception:
        return False


def load_ca_bundle_bytes(data):
    out, seen = [], set()
    for c in certs_in(data):
        der = c.public_bytes(Encoding.DER)
        if is_ca(c) and der not in seen:
            seen.add(der)
            out.append(c)
    return out


def load_ca_bundle(path):
    with open(path, "rb") as fh:
        return load_ca_bundle_bytes(fh.read())


def build_chain(leaf, extra_cas=(), bundle_cas=(), now=None):
    """Build and verify the CA chain from leaf up to a root.
    Returns (links: [(cert, from_bundle)], reaches_root, anchored_in_bundle, chain_err)."""
    now = now or utcnow()
    trusted = {c.public_bytes(Encoding.DER) for c in bundle_cas}
    candidates = [(c, True) for c in bundle_cas] + [(c, False) for c in extra_cas]

    def walk(cur, seen):
        if cur.subject == cur.issuer:
            root_ok = signed_by(cur, cur)
            anchored = root_ok and cur.public_bytes(Encoding.DER) in trusted
            return [], root_ok, anchored, (
                "" if anchored else "CA '%s' is not a trusted root" % cur.subject.rfc4514_string()
            )
        best = ([], False, False, "no valid issuing CA found for '%s'" % cur.subject.rfc4514_string())
        for ca, from_bundle in candidates:
            der = ca.public_bytes(Encoding.DER)
            if der in seen or ca.subject != cur.issuer or not is_ca(ca) or not signed_by(cur, ca):
                continue
            if not _utc(ca, "not_valid_before") <= now < _utc(ca, "not_valid_after"):
                best = ([], False, False, "issuing CA '%s' is expired or not valid yet" % ca.subject.rfc4514_string())
                continue
            rest, root_ok, anchored, err = walk(ca, seen | {der})
            path = ([(ca, from_bundle)] + rest, root_ok, anchored, err)
            if anchored:
                return path
            if len(path[0]) > len(best[0]):
                best = path
        return best

    if leaf.subject == leaf.issuer:
        return [], False, False, "certificate is self-signed (%s), not issued by a CA" % leaf.subject.rfc4514_string()
    return walk(leaf, set())


def verify_cert_for_host(
    cert_obj,
    host_name,
    expected_pubkey_sha256="",
    expected_sans=(),
    extra_cas=(),
    bundle_cas=(),
    trust_check=True,
    min_days=30,
    fewer_names=False,
    verify_name=True,
    now=None,
):
    """Verify an issued X.509 certificate before installation.
    Returns {ok, code, problems, cert, chain}."""
    now = now or utcnow()
    desc = describe_cert(cert_obj, now)
    problems = []
    first_code = ""

    def add_prob(code, msg):
        nonlocal first_code
        if not first_code:
            first_code = code
        problems.append("[%s] %s" % (code, msg))

    # 1. Public key vs CSR
    if expected_pubkey_sha256:
        exp_pk = str(expected_pubkey_sha256).strip().lower()
        got_pk = desc["public_key_sha256"].lower()
        if got_pk != exp_pk:
            add_prob(
                "SA-VMCERT-12",
                "public key mismatch: certificate public-key sha256 %s != CSR public-key sha256 %s" % (got_pk, exp_pk),
            )

    # 2. Host identity & expected SANs
    if verify_name:
        want = norm_name(host_name)
        sans = desc["names"]
        cn_norm = norm_name(desc["cn"]) if desc["cn"] else ""
        if sans:
            if want not in sans:
                add_prob(
                    "SA-VMCERT-13",
                    "SAN mismatch for host '%s' (expected %s, certificate SANs: %s)"
                    % (host_name, want, ", ".join(sans)),
                )
        elif cn_norm:
            if cn_norm != want:
                add_prob(
                    "SA-VMCERT-13",
                    "CN mismatch for host '%s' (expected %s, certificate CN: %s)" % (host_name, want, desc["cn"]),
                )
        else:
            add_prob("SA-VMCERT-13", "certificate has no SANs and no CN matching host '%s'" % host_name)

        want_sans = [norm_name(n) for n in (expected_sans or ()) if str(n or "").strip()]
        lacks = [n for n in want_sans if n not in sans]
        if lacks and not fewer_names:
            add_prob(
                "SA-VMCERT-13",
                "certificate lacks expected SAN(s): %s (has: %s)" % (", ".join(lacks), ", ".join(sans) or "none"),
            )

    # 3. Validity window
    now_epoch = int((now - datetime.datetime(1970, 1, 1)).total_seconds())
    if desc["not_before_epoch"] > now_epoch:
        add_prob("SA-VMCERT-14", "certificate is not valid yet: valid from %s" % desc["not_before"])
    if desc["days"] < 0:
        add_prob("SA-VMCERT-14", "certificate expired on %s (%d days ago)" % (desc["not_after"], abs(desc["days"])))
    elif int(min_days) > 0 and desc["days"] < int(min_days):
        add_prob(
            "SA-VMCERT-14",
            "certificate valid for only %d day(s) until %s (below cert_install_min_days: %d)"
            % (desc["days"], desc["not_after"], int(min_days)),
        )

    # 4. CA chain & trust anchor
    links, reaches_root, anchored, chain_err = build_chain(cert_obj, extra_cas, bundle_cas, now)
    chain_desc = [dict(describe_cert(c, now), from_bundle=b) for c, b in links]
    if trust_check:
        if not reaches_root or not anchored:
            add_prob("SA-VMCERT-15", chain_err or "certificate chain could not be verified to a trusted root")

    return {
        "ok": not problems,
        "code": first_code,
        "problems": problems,
        "cert": desc,
        "chain": chain_desc,
    }
