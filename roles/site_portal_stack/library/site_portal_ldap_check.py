#!/usr/bin/python
# -*- coding: utf-8 -*-
"""1.143.0: Lockout-safe single-attempt LDAPS/StartTLS bind and unique AD group probe (SA-PORTAL-28).
Reuses plugins/module_utils/site_ldap.py and site_ad_groups.py. Python 3.6+ safe.
"""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

DOCUMENTATION = r'''
module: site_portal_ldap_check
short_description: Lockout-safe single-attempt LDAPS/StartTLS bind and AD group resolution check
options:
  groups: {type: list, elements: str, default: []}
  servers: {type: list, elements: dict, default: []}
  domain: {type: str, default: ''}
  base: {type: str, default: ''}
  user: {type: str, default: ''}
  password: {type: str, default: '', no_log: true}
  starttls: {type: bool, default: false}
  validate_certs: {type: bool, default: true}
  ca_file: {type: str, default: ''}
  ports: {type: dict, default: {ldaps: 636, ldap: 389}}
  timeout: {type: int, default: 5}
  live_probe: {type: bool, default: true}
author: site-automation (1.143.0)
'''

import os
import re
import sys

from ansible.module_utils.basic import AnsibleModule

try:
    from ansible.module_utils import site_ldap as sl
    from ansible.module_utils import site_ad_groups as sag
except ImportError:  # pragma: no cover - local unit-test fallback
    _mu = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "plugins", "module_utils"))
    if _mu not in sys.path:
        sys.path.insert(0, _mu)
    import site_ldap as sl  # type: ignore
    import site_ad_groups as sag  # type: ignore


def _redact_pw(text, password):
    s = str(text or "")
    if password and len(password) >= 2:
        s = s.replace(password, "<REDACTED>")
    s = re.sub(r"(?i)\b(bind_pw|password|passwd|secret)\s*([=:])\s*([^\s,;\")'\]]+)", r"\1\2<REDACTED>", s)
    return " ".join(s.splitlines()).strip()


def probe_ldap(params, connect_fn=None):
    """Run lockout-safe LDAP/AD preflight; connect_fn is injectable for unit tests."""
    groups = [str(g).strip() for g in (params.get("groups") or []) if str(g or "").strip()]
    if not groups:
        return {"code": "SA-PORTAL-28", "phase": "before", "status": "skip", "blocking": False,
                "observed": "no AD *_groups configured", "stripped_groups": [], "resolved": {}}

    user = str(params.get("user") or "").strip()
    password = str(params.get("password") or "")
    if not user or not password:
        return {"code": "SA-PORTAL-28", "phase": "before", "status": "fail", "blocking": True,
                "what": "LDAP Bind Account credential missing",
                "fix": "attach LDAP Bind Account credential to template",
                "cause": "LDAP bind user or password is empty (bind_pw=<REDACTED>)",
                "observed": "missing LDAP bind credential",
                "stripped_groups": [], "resolved": {}}

    # Strip DOMAIN\Group safely and check for unescaped backslash corruption hints
    stripped = [sag.account_name(g) for g in groups]

    reader = sag.Reader({
        "servers": params.get("servers") or [],
        "domain": params.get("domain") or "",
        "base": params.get("base") or "",
        "user": user,
        "password": password,
        "ports": params.get("ports") or {"ldaps": 636, "ldap": 389},
        "starttls": bool(params.get("starttls", False)),
        "validate": bool(params.get("validate_certs", True)),
        "ca_file": params.get("ca_file") or "",
        "timeout": int(params.get("timeout") or 5),
    })
    servers = reader.servers()
    if not servers:
        return {"code": "SA-PORTAL-28", "phase": "before", "status": "fail", "blocking": True,
                "what": "No AD domain controller resolved",
                "fix": "set portal_ldap_server or portal_ldap_domain",
                "cause": "no DCs in portal_ldap_server, inventory, or DNS SRV",
                "observed": "no DCs found",
                "stripped_groups": stripped, "resolved": {}}

    if not bool(params.get("live_probe", True)):
        return {"code": "SA-PORTAL-28", "phase": "before", "status": "pass", "blocking": True,
                "observed": "live probe off; %d DC(s), %d group(s)" % (len(servers), len(groups)),
                "stripped_groups": stripped, "resolved": {}}

    conn_impl = connect_fn or sl.connect
    ports = params.get("ports") or {"ldaps": 636, "ldap": 389}
    starttls = bool(params.get("starttls", False))
    validate = bool(params.get("validate_certs", True))
    ca_file = params.get("ca_file") or None
    timeout = int(params.get("timeout") or 5)

    # Cleartext LDAP (389 without StartTLS) is NEVER allowed
    modes = [("ldaps", int(ports.get("ldaps") or 636))]
    if starttls:
        modes.append(("starttls", int(ports.get("ldap") or 389)))

    conn = None
    used_srv = ""
    errors = []
    bind_refused = False
    for srv in servers[:5]:
        fqdn = srv.get("fqdn") or srv.get("address")
        addr = srv.get("address") or fqdn
        for how, port in modes:
            c, _ms, err = conn_impl(fqdn, addr, port, how, user, password, timeout, validate, ca_file)
            if c is not None:
                conn = c
                used_srv = "%s:%s (%s)" % (fqdn, port, how)
                break
            clean_err = _redact_pw(err, password)
            errors.append("%s:%s %s" % (fqdn, port, clean_err))
            # Lockout protection: ANY bind refusal stops immediately after ONE attempt across all DCs
            if "bind was refused" in clean_err.lower() or "invalidcredentials" in clean_err.lower():
                bind_refused = True
                break
        if conn is not None or bind_refused:
            break

    if conn is None:
        return {"code": "SA-PORTAL-28", "phase": "before", "status": "fail", "blocking": True,
                "what": "LDAPS bind failed" + (" (lockout-safe stop)" if bind_refused else ""),
                "fix": "trust DC CA or fix LDAP Bind Account cred",
                "cause": "%s (bind_pw=<REDACTED>)" % ("; ".join(errors) or "connect failed"),
                "observed": "bind failed",
                "bind_refused": bind_refused,
                "stripped_groups": stripped, "resolved": {}}

    # Query base & verify each group resolves uniquely with >= 1 enabled member
    resolved = {}
    problems = []
    warnings = []
    base = str(params.get("base") or "").strip() or sag.base_of(params.get("domain") or "")
    try:
        if not base:
            conn.search("", "(objectClass=*)", search_scope="BASE", attributes=["defaultNamingContext"])
            if conn.entries:
                base = str(getattr(conn.entries[0], "defaultNamingContext", "") or "")
        for orig, grp in zip(groups, stripped):
            if sag.is_dn(orig):
                flt = "(objectClass=group)"
                s_base = orig
                scope = "BASE"
            else:
                esc = sag.escape_filter_chars(grp)
                flt = "(&(objectClass=group)(|(cn=%s)(sAMAccountName=%s)))" % (esc, esc)
                s_base = base
                scope = "SUBTREE"
            ok = conn.search(s_base, flt, search_scope=scope, attributes=["distinguishedName", "cn"])
            entries = list(getattr(conn, "entries", []) or []) if ok else []
            if len(entries) == 0:
                problems.append("group %r not found under %s" % (orig, s_base))
            elif len(entries) > 1:
                dns = [str(getattr(e, "distinguishedName", "") or getattr(e, "entry_dn", "")) for e in entries[:3]]
                problems.append("group %r matched %d OUs (%s) - use exact DN" % (orig, len(entries), ", ".join(dns)))
            else:
                dn = str(getattr(entries[0], "distinguishedName", "") or getattr(entries[0], "entry_dn", ""))
                # Count enabled member users (nested)
                m_flt = "(&(objectCategory=person)(objectClass=user)(memberOf:%s:=%s)(!(userAccountControl:%s:=2)))" % (
                    sag.IN_CHAIN, sag.escape_filter_chars(dn), sag.BIT_AND
                )
                conn.search(base or dn, m_flt, search_scope="SUBTREE", attributes=["sAMAccountName"])
                cnt = len(list(getattr(conn, "entries", []) or []))
                resolved[orig] = {"dn": dn, "enabled_members": cnt}
                if cnt == 0:
                    warnings.append("group %r has 0 enabled members" % orig)
    except Exception as e:  # noqa: BLE001
        problems.append(_redact_pw(str(e), password))
    finally:
        try:
            conn.unbind()
        except Exception:  # noqa: BLE001
            pass

    if problems:
        return {"code": "SA-PORTAL-28", "phase": "before", "status": "fail", "blocking": True,
                "what": "AD group lookup failed or ambiguous",
                "fix": "fix group name, single-quote DOMAIN\\\\Group, or use DN",
                "cause": "; ".join(problems),
                "observed": "; ".join(problems),
                "stripped_groups": stripped, "resolved": resolved}

    obs = "bound %s; %d/%d groups unique" % (used_srv, len(resolved), len(groups))
    if warnings:
        obs += " (WARN: " + "; ".join(warnings) + ")"
    return {"code": "SA-PORTAL-28", "phase": "before", "status": "pass", "blocking": True,
            "observed": obs, "warnings": warnings, "stripped_groups": stripped, "resolved": resolved}


def main():
    spec = dict(
        groups=dict(type="list", elements="str", default=[]),
        servers=dict(type="list", elements="dict", default=[]),
        domain=dict(type="str", default=""),
        base=dict(type="str", default=""),
        user=dict(type="str", default=""),
        password=dict(type="str", default="", no_log=True),
        starttls=dict(type="bool", default=False),
        validate_certs=dict(type="bool", default=True),
        ca_file=dict(type="str", default=""),
        ports=dict(type="dict", default={"ldaps": 636, "ldap": 389}),
        timeout=dict(type="int", default=5),
        live_probe=dict(type="bool", default=True),
    )
    module = AnsibleModule(argument_spec=spec, supports_check_mode=True)
    res = probe_ldap(module.params)
    module.exit_json(changed=False, check=res, checks=[res], resolved=res.get("resolved", {}),
                     stripped_groups=res.get("stripped_groups", []))


if __name__ == "__main__":
    main()
