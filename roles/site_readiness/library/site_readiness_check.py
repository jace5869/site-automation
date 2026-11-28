#!/usr/bin/python
# -*- coding: utf-8 -*-
"""1.143.0: Read-only air-gap site readiness checks (SA-READY-01..10).
Python 3.6+ safe; standard library + AnsibleModule only.
"""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

DOCUMENTATION = r'''
module: site_readiness_check
short_description: Read-only air-gap site readiness checks (images, collections, DNS, NTP, certs, AD)
options:
  required_images: {type: list, elements: str, default: []}
  required_collections: {type: list, elements: str, default: []}
  check_images: {type: bool, default: true}
  check_collections: {type: bool, default: true}
  check_dns: {type: bool, default: true}
  dns_names: {type: list, elements: str, default: []}
  check_ntp: {type: bool, default: true}
  ntp_max_offset_ms: {type: int, default: 5000}
  check_certs: {type: bool, default: true}
  cert_paths: {type: list, elements: str, default: []}
  cert_warn_days: {type: int, default: 30}
  check_ad: {type: bool, default: true}
  ad_domain: {type: str, default: ''}
  ad_servers: {type: list, elements: str, default: []}
  ad_timeout: {type: int, default: 5}
  offline_mode: {type: bool, default: true}
  pull_images_on: {type: bool, default: false}
author: site-automation (1.143.0)
'''

import datetime
import os
import re
import socket
import ssl
import subprocess
import sys
import traceback

from ansible.module_utils.basic import AnsibleModule


def _exc_cause(exc):
    tb = traceback.extract_tb(sys.exc_info()[2])
    loc = (" %s:%d" % (os.path.basename(tb[-1].filename), tb[-1].lineno)) if tb else ""
    msg = " ".join(str(exc).splitlines()).strip() or exc.__class__.__name__
    return "%s: %s%s" % (exc.__class__.__name__, msg[:160], loc)


def _run(cmd, timeout=15):
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        out, err = p.communicate(timeout=timeout)
        return p.returncode, out or "", err or ""
    except Exception as e:  # noqa: BLE001
        return 127, "", _exc_cause(e)


def _check_images(images, enabled):
    if not enabled or not images:
        return {"code": "SA-READY-01", "status": "skip", "what": "Container images", "fix": "", "cause": "", "observed": "skipped"}
    missing = []
    for img in images:
        rc, out, err = _run(["podman", "image", "exists", img])
        if rc != 0:
            missing.append("%s (%s)" % (img, (" ".join(err.splitlines()).strip() or "not known")[:80]))
    if missing:
        return {"code": "SA-READY-01", "status": "fail",
                "what": "Required container image(s) missing",
                "fix": "run scripts/airgap-kit-load.sh or podman load -i",
                "cause": "; ".join(missing),
                "observed": "missing %d image(s)" % len(missing)}
    return {"code": "SA-READY-01", "status": "pass", "what": "Container images", "fix": "", "cause": "",
            "observed": "%d image(s) present locally" % len(images)}


def _check_collections(collections, enabled):
    if not enabled or not collections:
        return {"code": "SA-READY-02", "status": "skip", "what": "Ansible collections", "fix": "", "cause": "", "observed": "skipped"}
    rc, out, err = _run(["ansible-galaxy", "collection", "list"])
    if rc != 0:
        return {"code": "SA-READY-02", "status": "fail",
                "what": "Could not list Ansible collections",
                "fix": "install ansible-galaxy collections into EE or ~/.ansible/collections",
                "cause": "ansible-galaxy collection list (rc=%d): %s" % (rc, " ".join(err.splitlines()).strip()[:140]),
                "observed": "collection list failed"}
    found = set(re.findall(r"^([a-z0-9_]+\.[a-z0-9_]+)\s+", out, re.M))
    missing = [c for c in collections if c not in found]
    if missing:
        return {"code": "SA-READY-02", "status": "fail",
                "what": "Ansible collection(s) missing",
                "fix": "upload collection tarballs to private Hub or rebuild EE",
                "cause": "missing collections: " + ", ".join(missing),
                "observed": "missing %s" % ", ".join(missing)}
    return {"code": "SA-READY-02", "status": "pass", "what": "Ansible collections", "fix": "", "cause": "",
            "observed": "%d/%d collections installed" % (len(collections), len(collections))}


def _check_dns(names, enabled):
    if not enabled or not names:
        return {"code": "SA-READY-03", "status": "skip", "what": "DNS resolution", "fix": "", "cause": "", "observed": "no readiness_dns_names configured"}
    bad = []
    for n in names:
        try:
            socket.getaddrinfo(n, None)
        except Exception as e:  # noqa: BLE001
            bad.append("%s (%s)" % (n, _exc_cause(e)))
    if bad:
        return {"code": "SA-READY-03", "status": "fail",
                "what": "DNS lookup failed",
                "fix": "check /etc/resolv.conf and enclave DNS zones",
                "cause": "; ".join(bad),
                "observed": "failed %d name(s)" % len(bad)}
    return {"code": "SA-READY-03", "status": "pass", "what": "DNS resolution", "fix": "", "cause": "",
            "observed": "%d/%d name(s) resolved" % (len(names), len(names))}


def _check_ntp(enabled, max_offset_ms):
    if not enabled:
        return {"code": "SA-READY-04", "status": "skip", "what": "NTP / time sync", "fix": "", "cause": "", "observed": "skipped"}
    rc, out, err = _run(["chronyc", "tracking"])
    if rc == 0:
        m_leap = re.search(r"Leap status\s*:\s*(.+)", out)
        m_sys = re.search(r"System time\s*:\s*([0-9.]+)\s+seconds", out)
        leap = m_leap.group(1).strip() if m_leap else ""
        offset_ms = float(m_sys.group(1)) * 1000.0 if m_sys else 0.0
        if "not synchronised" in leap.lower() or offset_ms > float(max_offset_ms):
            return {"code": "SA-READY-04", "status": "fail",
                    "what": "NTP not synced or offset too large",
                    "fix": "point /etc/chrony.conf at enclave NTP and restart chronyd",
                    "cause": "chronyc leap=%r offset=%.1fms (max %dms)" % (leap, offset_ms, int(max_offset_ms)),
                    "observed": "unsynced or offset %.1fms" % offset_ms}
        return {"code": "SA-READY-04", "status": "pass", "what": "NTP / time sync", "fix": "", "cause": "",
                "observed": "chrony synced (offset %.1fms)" % offset_ms}
    rc_t, out_t, err_t = _run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"])
    if rc_t == 0 and out_t.strip().lower() == "yes":
        return {"code": "SA-READY-04", "status": "pass", "what": "NTP / time sync", "fix": "", "cause": "",
                "observed": "timedatectl NTPSynchronized=yes"}
    return {"code": "SA-READY-04", "status": "fail",
            "what": "Time synchronization not active",
            "fix": "enable chronyd pointing at enclave NTP servers",
            "cause": "chronyc (rc=%d): %s" % (rc, " ".join(err.splitlines()).strip()[:120]),
            "observed": "NTP not synced"}


def _check_certs(enabled, cert_paths, warn_days):
    if not enabled:
        return (
            {"code": "SA-READY-05", "status": "skip", "what": "Host CA trust bundle", "fix": "", "cause": "", "observed": "skipped"},
            {"code": "SA-READY-06", "status": "skip", "what": "Configured certificates", "fix": "", "cause": "", "observed": "skipped"},
        )
    bundle = "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem"
    if not os.path.isfile(bundle) or os.path.getsize(bundle) == 0:
        c5 = {"code": "SA-READY-05", "status": "fail",
              "what": "Host CA trust bundle missing",
              "fix": "copy enclave CAs to /etc/pki/ca-trust/source/anchors and run update-ca-trust extract",
              "cause": "%s missing or empty" % bundle, "observed": "missing"}
    else:
        c5 = {"code": "SA-READY-05", "status": "pass", "what": "Host CA trust bundle", "fix": "", "cause": "",
              "observed": "bundle ok (%d bytes)" % os.path.getsize(bundle)}

    if not cert_paths:
        return c5, {"code": "SA-READY-06", "status": "skip", "what": "Configured certificates", "fix": "", "cause": "", "observed": "no readiness_cert_paths set"}
    bad = []
    warns = []
    now = datetime.datetime.utcnow()
    for cp in cert_paths:
        if not os.path.isfile(cp):
            bad.append("%s missing" % cp)
            continue
        rc, out, err = _run(["openssl", "x509", "-in", cp, "-noout", "-enddate"])
        if rc != 0:
            bad.append("%s invalid PEM" % cp)
            continue
        m = re.search(r"notAfter=(.+)", out)
        if m:
            s = re.sub(r"\s+", " ", m.group(1).strip())
            na = None
            for fmt in ("%b %d %H:%M:%S %Y %Z", "%b %d %H:%M:%S %Y"):
                try:
                    na = datetime.datetime.strptime(s, fmt)
                    break
                except ValueError:
                    pass
            if na and na <= now:
                bad.append("%s expired (%s)" % (cp, s))
            elif na and (na - now).days < int(warn_days):
                warns.append("%s expires in %dd" % (cp, (na - now).days))
    if bad:
        return c5, {"code": "SA-READY-06", "status": "fail",
                    "what": "Certificate missing, invalid, or expired",
                    "fix": "replace expired/missing certificate files",
                    "cause": "; ".join(bad), "observed": "; ".join(bad)}
    return c5, {"code": "SA-READY-06", "status": "pass", "what": "Configured certificates", "fix": "", "cause": "",
                "observed": "%d cert(s) valid%s" % (len(cert_paths), (" (WARN: %s)" % "; ".join(warns)) if warns else "")}


def _check_ad(enabled, domain, servers, timeout):
    if not enabled or (not domain and not servers):
        return (
            {"code": "SA-READY-07", "status": "skip", "what": "AD DC discovery", "fix": "", "cause": "", "observed": "no readiness_ad_domain/servers set"},
            {"code": "SA-READY-08", "status": "skip", "what": "AD LDAPS 636 TLS", "fix": "", "cause": "", "observed": "no readiness_ad_domain/servers set"},
        )
    dcs = list(servers)
    if not dcs and domain:
        try:
            import dns.resolver  # optional in EE
            ans = dns.resolver.resolve("_ldap._tcp.dc._msdcs." + domain.strip("."), "SRV", lifetime=float(timeout))
            dcs = [str(a.target).rstrip(".") for a in ans]
        except Exception as e:  # noqa: BLE001
            # fallback A lookup of domain
            try:
                socket.getaddrinfo(domain, None)
                dcs = [domain]
            except Exception:  # noqa: BLE001
                return (
                    {"code": "SA-READY-07", "status": "fail",
                     "what": "AD DC DNS SRV lookup failed",
                     "fix": "check enclave AD DNS and readiness_ad_domain",
                     "cause": _exc_cause(e), "observed": "DNS SRV failed"},
                    {"code": "SA-READY-08", "status": "skip", "what": "AD LDAPS 636 TLS", "fix": "", "cause": "", "observed": "skipped (no DC)"},
                )
    c7 = {"code": "SA-READY-07", "status": "pass", "what": "AD DC discovery", "fix": "", "cause": "",
          "observed": "%d DC(s): %s" % (len(dcs), ", ".join(dcs[:3]))}
    ctx = ssl.create_default_context()
    errs = []
    ok_dc = ""
    for dc in dcs[:3]:
        try:
            s = socket.create_connection((dc, 636), timeout=int(timeout))
            ss = ctx.wrap_socket(s, server_hostname=dc)
            ss.close()
            ok_dc = dc
            break
        except Exception as e:  # noqa: BLE001
            errs.append("%s:636 (%s)" % (dc, _exc_cause(e)))
    if not ok_dc:
        return c7, {"code": "SA-READY-08", "status": "fail",
                    "what": "AD LDAPS 636 TLS handshake failed",
                    "fix": "trust DC CA in host trust store and allow TCP 636",
                    "cause": "; ".join(errs), "observed": "LDAPS 636 failed"}
    return c7, {"code": "SA-READY-08", "status": "pass", "what": "AD LDAPS 636 TLS", "fix": "", "cause": "",
                "observed": "LDAPS 636 TLS trusted (%s)" % ok_dc}


def _check_disk_and_offline(offline_mode, pull_images_on):
    short = []
    for path in ("/var/lib/containers", "/tmp"):
        cur = path
        while cur and not os.path.exists(cur):
            cur = os.path.dirname(cur)
        if cur and os.path.exists(cur):
            st = os.statvfs(cur)
            free_mb = int((st.f_bavail * st.f_frsize) // (1024 * 1024))
            if free_mb < 512:
                short.append("%s:%dMiB" % (cur, free_mb))
    if short:
        c9 = {"code": "SA-READY-09", "status": "fail", "what": "Low container/temp disk space",
              "fix": "free space (>= 512 MiB) on /var/lib/containers and /tmp",
              "cause": "; ".join(short), "observed": "low disk"}
    else:
        c9 = {"code": "SA-READY-09", "status": "pass", "what": "Disk space", "fix": "", "cause": "", "observed": "sufficient >= 512 MiB"}

    if offline_mode and pull_images_on:
        c10 = {"code": "SA-READY-10", "status": "fail", "what": "Air-gap offline trap: pull_images is true",
               "fix": "set portal_pull_images: false and load images offline",
               "cause": "pull_images_on=True while readiness_offline_mode=True", "observed": "pull enabled in offline mode"}
    else:
        c10 = {"code": "SA-READY-10", "status": "pass", "what": "Offline air-gap settings", "fix": "", "cause": "",
               "observed": "offline trap guards clean"}
    return c9, c10


def main():
    spec = dict(
        required_images=dict(type="list", elements="str", default=[]),
        required_collections=dict(type="list", elements="str", default=[]),
        check_images=dict(type="bool", default=True),
        check_collections=dict(type="bool", default=True),
        check_dns=dict(type="bool", default=True),
        dns_names=dict(type="list", elements="str", default=[]),
        check_ntp=dict(type="bool", default=True),
        ntp_max_offset_ms=dict(type="int", default=5000),
        check_certs=dict(type="bool", default=True),
        cert_paths=dict(type="list", elements="str", default=[]),
        cert_warn_days=dict(type="int", default=30),
        check_ad=dict(type="bool", default=True),
        ad_domain=dict(type="str", default=""),
        ad_servers=dict(type="list", elements="str", default=[]),
        ad_timeout=dict(type="int", default=5),
        offline_mode=dict(type="bool", default=True),
        pull_images_on=dict(type="bool", default=False),
    )
    module = AnsibleModule(argument_spec=spec, supports_check_mode=True)
    p = module.params

    c5, c6 = _check_certs(p["check_certs"], p["cert_paths"], p["cert_warn_days"])
    c7, c8 = _check_ad(p["check_ad"], p["ad_domain"], p["ad_servers"], p["ad_timeout"])
    c9, c10 = _check_disk_and_offline(p["offline_mode"], p["pull_images_on"])

    checks = [
        _check_images(p["required_images"], p["check_images"]),
        _check_collections(p["required_collections"], p["check_collections"]),
        _check_dns(p["dns_names"], p["check_dns"]),
        _check_ntp(p["check_ntp"], p["ntp_max_offset_ms"]),
        c5, c6, c7, c8, c9, c10,
    ]
    failures = [c for c in checks if c["status"] == "fail"]
    module.exit_json(changed=False, checks=checks, failed_count=len(failures))


if __name__ == "__main__":
    main()
