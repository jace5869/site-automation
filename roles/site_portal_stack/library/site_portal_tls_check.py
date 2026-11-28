#!/usr/bin/python
# -*- coding: utf-8 -*-
"""1.143.0: Read-only TLS cert/key/CA/CRL validator for Way B (portal_own_nginx, SA-PORTAL-20..23).
Python 3.6+ safe; uses openssl CLI + standard library only.
"""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

DOCUMENTATION = r'''
module: site_portal_tls_check
short_description: Validate Way B TLS cert, unencrypted key, modulus match, client CA, and CRL
options:
  cert_file: {type: str, default: ''}
  key_file: {type: str, default: ''}
  ca_file: {type: str, default: ''}
  crl_file: {type: str, default: ''}
  server_name: {type: str, default: ''}
  verify_depth: {type: int, default: 3}
  warn_days: {type: int, default: 30}
author: site-automation (1.143.0)
'''

import datetime
import os
import re
import stat
import subprocess
import sys
import traceback

from ansible.module_utils.basic import AnsibleModule


def _exc_cause(exc):
    tb = traceback.extract_tb(sys.exc_info()[2])
    loc = (" %s:%d" % (os.path.basename(tb[-1].filename), tb[-1].lineno)) if tb else ""
    return "%s: %s%s" % (exc.__class__.__name__, str(exc)[:160], loc)


def _run(cmd):
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        out, err = p.communicate(timeout=15)
        return p.returncode, out or "", err or ""
    except Exception as e:  # noqa: BLE001
        return 127, "", _exc_cause(e)


def _parse_openssl_date(s):
    # Example: "Nov 28 12:00:00 2027 GMT"
    s = re.sub(r"\s+", " ", str(s or "").strip())
    for fmt in ("%b %d %H:%M:%S %Y %Z", "%b %d %H:%M:%S %Y"):
        try:
            return datetime.datetime.strptime(s, fmt)
        except ValueError:
            pass
    return None


def _match_san(pattern, host):
    pat = str(pattern or "").strip().lower()
    h = str(host or "").strip().lower()
    if not pat or not h:
        return False
    if pat == h:
        return True
    if pat.startswith("*."):
        suffix = pat[1:]
        return h.endswith(suffix) and h.count(".") == pat.count(".")
    return False


def main():
    spec = dict(
        cert_file=dict(type="str", default=""),
        key_file=dict(type="str", default=""),
        ca_file=dict(type="str", default=""),
        crl_file=dict(type="str", default=""),
        server_name=dict(type="str", default=""),
        verify_depth=dict(type="int", default=3),
        warn_days=dict(type="int", default=30),
    )
    module = AnsibleModule(argument_spec=spec, supports_check_mode=True)
    p = module.params
    checks = []

    req = [("portal_cert_file", p["cert_file"]), ("portal_key_file", p["key_file"]), ("portal_ca_file", p["ca_file"])]
    if p["crl_file"]:
        req.append(("portal_crl_file", p["crl_file"]))

    missing = [("%s=%s" % (n, path or "<empty>")) for n, path in req if not path or not os.path.isfile(path) or not os.access(path, os.R_OK)]
    if missing:
        checks.append({"code": "SA-PORTAL-20", "phase": "before", "status": "fail", "blocking": False,
                       "what": "Way B TLS files missing or unreadable",
                       "fix": "stage cert, key, and CA files on host",
                       "cause": "missing/unreadable: " + ", ".join(missing),
                       "observed": ", ".join(missing)})
        for c in ("SA-PORTAL-21", "SA-PORTAL-22", "SA-PORTAL-23"):
            checks.append({"code": c, "phase": "before", "status": "skip", "blocking": False, "observed": "skipped (TLS files missing)"})
        module.exit_json(changed=False, checks=checks, way_b_ok=False)

    checks.append({"code": "SA-PORTAL-20", "phase": "before", "status": "pass", "blocking": False,
                   "observed": "cert, key, CA%s readable" % (", CRL" if p["crl_file"] else "")})

    # SA-PORTAL-21: key mode <= 0640, unencrypted, pubkey matches cert
    key_mode = stat.S_IMODE(os.stat(p["key_file"]).st_mode)
    if key_mode & 0o137:
        checks.append({"code": "SA-PORTAL-21", "phase": "before", "status": "fail", "blocking": False,
                       "what": "Private key mode %04o too open" % key_mode,
                       "fix": "chmod 0640 %s" % p["key_file"],
                       "cause": "%s permissions %04o (expected <= 0640)" % (p["key_file"], key_mode),
                       "observed": "mode %04o" % key_mode})
    else:
        rc_k, out_k, err_k = _run(["openssl", "pkey", "-in", p["key_file"], "-passin", "pass:", "-pubout"])
        if rc_k != 0:
            checks.append({"code": "SA-PORTAL-21", "phase": "before", "status": "fail", "blocking": False,
                           "what": "Private key encrypted or invalid PEM",
                           "fix": "remove passphrase from %s and chmod 0640" % p["key_file"],
                           "cause": "openssl pkey (rc=%d): %s" % (rc_k, " ".join(err_k.splitlines()).strip()[:160]),
                           "observed": "encrypted/invalid key"})
        else:
            rc_c, out_c, err_c = _run(["openssl", "x509", "-in", p["cert_file"], "-pubkey", "-noout"])
            if rc_c != 0 or out_c.strip() != out_k.strip():
                checks.append({"code": "SA-PORTAL-21", "phase": "before", "status": "fail", "blocking": False,
                               "what": "Server cert and key do not match",
                               "fix": "pair matching cert and unencrypted key",
                               "cause": "public key mismatch between %s and %s" % (p["cert_file"], p["key_file"]),
                               "observed": "pubkey mismatch"})
            else:
                checks.append({"code": "SA-PORTAL-21", "phase": "before", "status": "pass", "blocking": False,
                               "observed": "unencrypted key mode %04o matches cert" % key_mode})

    # SA-PORTAL-22: server cert validity, expiry, SAN covers server_name
    rc_x, out_x, err_x = _run(["openssl", "x509", "-in", p["cert_file"], "-noout", "-dates", "-subject", "-ext", "subjectAltName"])
    if rc_x != 0:
        checks.append({"code": "SA-PORTAL-22", "phase": "before", "status": "fail", "blocking": False,
                       "what": "Server certificate invalid PEM",
                       "fix": "replace %s with valid X.509 PEM chain" % p["cert_file"],
                       "cause": "openssl x509 (rc=%d): %s" % (rc_x, " ".join(err_x.splitlines()).strip()[:160]),
                       "observed": "invalid PEM"})
    else:
        now = datetime.datetime.utcnow()
        m_before = re.search(r"notBefore=(.+)", out_x)
        m_after = re.search(r"notAfter=(.+)", out_x)
        nb = _parse_openssl_date(m_before.group(1)) if m_before else None
        na = _parse_openssl_date(m_after.group(1)) if m_after else None
        if not na or na <= now or (nb and nb > now):
            checks.append({"code": "SA-PORTAL-22", "phase": "before", "status": "fail", "blocking": False,
                           "what": "Server certificate expired or not yet valid",
                           "fix": "replace server certificate chain",
                           "cause": "notAfter=%s (now=%s UTC)" % (m_after.group(1).strip() if m_after else "?", now.strftime("%Y-%m-%d")),
                           "observed": "expired/not-yet-valid"})
        else:
            days_left = (na - now).days
            sans = re.findall(r"DNS:([^,\s]+)", out_x)
            ip_sans = re.findall(r"IP Address:([^,\s]+)", out_x)
            cn_m = re.search(r"CN\s*=\s*([^,\n/]+)", out_x)
            candidates = sans + ip_sans + ([cn_m.group(1).strip()] if cn_m and not sans else [])
            sname = str(p["server_name"] or "").strip()
            san_ok = (not sname) or any(_match_san(c, sname) for c in candidates)
            if not san_ok:
                checks.append({"code": "SA-PORTAL-22", "phase": "before", "status": "fail", "blocking": False,
                               "what": "Server cert SAN does not match %s" % sname,
                               "fix": "issue cert covering %s" % sname,
                               "cause": "SAN/CN %s does not match portal_server_name=%s" % (candidates, sname),
                               "observed": "SAN mismatch"})
            else:
                warn = (" (WARN: expires in %dd)" % days_left) if days_left < int(p["warn_days"]) else ""
                checks.append({"code": "SA-PORTAL-22", "phase": "before", "status": "pass", "blocking": False,
                               "observed": "cert valid (%dd left; SAN=%s)%s" % (days_left, ",".join(candidates[:3]), warn)})

    # SA-PORTAL-23: client CA PEM + depth 1..10 + optional CRL unexpired
    depth = int(p["verify_depth"])
    if depth < 1 or depth > 10:
        checks.append({"code": "SA-PORTAL-23", "phase": "before", "status": "fail", "blocking": False,
                       "what": "portal_verify_depth out of range (1..10)",
                       "fix": "set portal_verify_depth between 1 and 10",
                       "cause": "portal_verify_depth=%d" % depth,
                       "observed": "depth=%d" % depth})
    else:
        rc_ca, _, err_ca = _run(["openssl", "x509", "-in", p["ca_file"], "-noout", "-subject"])
        if rc_ca != 0:
            checks.append({"code": "SA-PORTAL-23", "phase": "before", "status": "fail", "blocking": False,
                           "what": "Client CA bundle invalid PEM",
                           "fix": "supply valid PEM client CA bundle",
                           "cause": "openssl x509 CA (rc=%d): %s" % (rc_ca, " ".join(err_ca.splitlines()).strip()[:160]),
                           "observed": "invalid CA PEM"})
        elif p["crl_file"]:
            rc_crl, out_crl, err_crl = _run(["openssl", "crl", "-in", p["crl_file"], "-noout", "-nextupdate"])
            if rc_crl != 0:
                checks.append({"code": "SA-PORTAL-23", "phase": "before", "status": "fail", "blocking": False,
                               "what": "Client CRL invalid PEM",
                               "fix": "supply valid PEM CRL or clear portal_crl_file",
                               "cause": "openssl crl (rc=%d): %s" % (rc_crl, " ".join(err_crl.splitlines()).strip()[:160]),
                               "observed": "invalid CRL"})
            else:
                m_nu = re.search(r"nextUpdate=(.+)", out_crl)
                nu = _parse_openssl_date(m_nu.group(1)) if m_nu else None
                if nu and nu <= datetime.datetime.utcnow():
                    checks.append({"code": "SA-PORTAL-23", "phase": "before", "status": "fail", "blocking": False,
                                   "what": "Client CRL expired",
                                   "fix": "refresh portal_crl_file or clear it",
                                   "cause": "CRL nextUpdate=%s is in the past" % m_nu.group(1).strip(),
                                   "observed": "CRL expired"})
                else:
                    checks.append({"code": "SA-PORTAL-23", "phase": "before", "status": "pass", "blocking": False,
                                   "observed": "client CA + CRL valid (depth=%d)" % depth})
        else:
            checks.append({"code": "SA-PORTAL-23", "phase": "before", "status": "pass", "blocking": False,
                           "observed": "client CA valid (depth=%d, no CRL)" % depth})

    way_b_ok = all(c["status"] == "pass" for c in checks)
    module.exit_json(changed=False, checks=checks, way_b_ok=way_b_ok)


if __name__ == "__main__":
    main()
