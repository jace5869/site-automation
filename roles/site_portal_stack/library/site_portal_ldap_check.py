#!/usr/bin/python
# -*- coding: utf-8 -*-
"""1.144.1: Lockout-safe single-attempt LDAPS/StartTLS bind and unique AD group probe (SA-PORTAL-28).
Tests inside running portal container when available, else uses site_ldap or pure-stdlib
RFC 4511 LDAPv3 over TLS/StartTLS (zero ldap3 requirement). Python 3.6+ safe.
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
  base: {type: raw, default: ''}
  user_base: {type: raw, default: ''}
  group_base: {type: raw, default: ''}
  card_test_cn: {type: str, default: ''}
  card_matches: {type: list, elements: dict, default: []}
  user: {type: str, default: ''}
  password: {type: str, default: '', no_log: true}
  starttls: {type: bool, default: false}
  global_catalog: {type: bool, default: false}
  validate_certs: {type: bool, default: true}
  ca_file: {type: str, default: ''}
  ports: {type: dict, default: {ldaps: 636, ldap: 389}}
  timeout: {type: int, default: 5}
  live_probe: {type: bool, default: true}
  app_container: {type: str, default: site-portal-app}
  config_dir: {type: str, default: /etc/site-portal}
author: site-automation (1.144.1)
'''

import json
import os
import re
import socket
import ssl
import subprocess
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


def _run_cmd(cmd, timeout=10, stdin_text=None):
    try:
        p = subprocess.Popen(
            cmd,
            stdin=(subprocess.PIPE if stdin_text is not None else None),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
        )
        out, err = p.communicate(input=stdin_text, timeout=timeout)
        return p.returncode, out or "", err or ""
    except Exception as e:  # noqa: BLE001
        return 127, "", str(e)


def _resolve_srv_cli(domain, timeout=5):
    """Fallback DNS SRV lookup via dig/host when dnspython is absent."""
    dom = str(domain or "").strip().strip(".")
    if not dom:
        return []
    qname = "_ldap._tcp.dc._msdcs." + dom
    rc, out, _ = _run_cmd(["dig", "+short", "+time=" + str(max(1, int(timeout))), "SRV", qname], timeout=int(timeout) + 2)
    rows = []
    if rc == 0 and out.strip():
        for ln in out.splitlines():
            parts = ln.strip().split()
            if len(parts) >= 4:
                try:
                    prio, wt = int(parts[0]), int(parts[1])
                except ValueError:
                    continue
                tgt = parts[3].rstrip(".")
                if tgt:
                    rows.append((prio, -wt, tgt))
    else:
        rc2, out2, _ = _run_cmd(["host", "-t", "SRV", qname], timeout=int(timeout) + 2)
        if rc2 == 0 and out2.strip():
            for ln in out2.splitlines():
                m = re.search(r"has SRV record\s+(\d+)\s+(\d+)\s+\d+\s+([^\s]+)", ln)
                if m:
                    tgt = m.group(3).rstrip(".")
                    if tgt:
                        rows.append((int(m.group(1)), -int(m.group(2)), tgt))
    rows.sort()
    return [{"fqdn": r[2], "address": r[2]} for r in rows]


# --- Pure-stdlib RFC 4511 ASN.1 BER LDAPv3 over LDAPS / StartTLS (zero ldap3 dependency) ---

def _ber_len(n):
    if n < 0x80:
        return bytes([n])
    raw = []
    v = n
    while v:
        raw.append(v & 0xFF)
        v >>= 8
    raw.reverse()
    return bytes([0x80 | len(raw)] + raw)


def _ber_tlv(tag, val):
    return bytes([tag]) + _ber_len(len(val)) + val


def _ber_int(n, tag=0x02):
    if n == 0:
        b = b"\x00"
    else:
        raw = []
        v = n
        while v:
            raw.append(v & 0xFF)
            v >>= 8
        raw.reverse()
        if raw[0] & 0x80:
            raw.insert(0, 0)
        b = bytes(raw)
    return _ber_tlv(tag, b)


def _ber_bool(flag, tag=0x01):
    return _ber_tlv(tag, b"\xff" if flag else b"\x00")


def _ber_str(s, tag=0x04):
    if isinstance(s, bytes):
        b = s
    else:
        b = str(s or "").encode("utf-8")
    return _ber_tlv(tag, b)


def _ber_seq(parts, tag=0x30):
    return _ber_tlv(tag, b"".join(parts))


def _ber_read_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("unexpected EOF from LDAP server")
        buf.extend(chunk)
    return bytes(buf)


def _ber_read_msg(sock):
    tag_b = _ber_read_exact(sock, 1)
    len_b = _ber_read_exact(sock, 1)
    first = len_b[0]
    if first < 0x80:
        length = first
        hdr = tag_b + len_b
    else:
        nbytes = first & 0x7F
        if nbytes == 0:
            raise ValueError("indefinite BER length not supported")
        rest = _ber_read_exact(sock, nbytes)
        length = 0
        for b in rest:
            length = (length << 8) | b
        hdr = tag_b + len_b + rest
    body = _ber_read_exact(sock, length) if length else b""
    return hdr + body


def _ber_decode_children(data):
    out = []
    pos = 0
    end = len(data)
    while pos < end:
        tag = data[pos]
        pos += 1
        if pos >= end:
            break
        lb = data[pos]
        pos += 1
        if lb < 0x80:
            length = lb
        else:
            nb = lb & 0x7F
            length = 0
            for i in range(nb):
                length = (length << 8) | data[pos + i]
            pos += nb
        val = data[pos:pos + length]
        pos += length
        out.append((tag, val))
    return out


def _ber_decode_int(val):
    res = 0
    for b in val:
        res = (res << 8) | b
    return res


def _unescape_ldap_assert(s):
    return re.sub(r"\\([0-9a-fA-F]{2})", lambda m: bytes([int(m.group(1), 16)]).decode("utf-8", "replace"), str(s or ""))


def _split_filter_children(inner):
    items = []
    depth = 0
    start = -1
    for i, ch in enumerate(inner):
        if ch == "(":
            if depth == 0:
                start = i
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0 and start >= 0:
                items.append(inner[start:i + 1])
                start = -1
    return items


def _ber_encode_filter(flt):
    s = str(flt or "(objectClass=*)").strip()
    if s.startswith("(") and s.endswith(")"):
        s = s[1:-1].strip()
    if s.startswith("&"):
        children = [_ber_encode_filter(c) for c in _split_filter_children(s[1:])]
        return _ber_tlv(0xA0, b"".join(children))
    if s.startswith("|"):
        children = [_ber_encode_filter(c) for c in _split_filter_children(s[1:])]
        return _ber_tlv(0xA1, b"".join(children))
    if s.startswith("!"):
        children = _split_filter_children(s[1:])
        return _ber_tlv(0xA2, _ber_encode_filter(children[0] if children else "(objectClass=*)"))
    if ":=" in s:
        lhs, rhs = s.split(":=", 1)
        attr = lhs
        oid = ""
        dn_attrs = False
        if ":" in lhs:
            parts = [p for p in lhs.split(":") if p != ""]
            if parts:
                attr = parts[0]
                for p in parts[1:]:
                    if p.lower() == "dn":
                        dn_attrs = True
                    elif re.match(r"^[0-9.]+$", p):
                        oid = p
        parts_ber = []
        if oid:
            parts_ber.append(_ber_str(oid, tag=0x81))
        if attr:
            parts_ber.append(_ber_str(attr, tag=0x82))
        parts_ber.append(_ber_str(_unescape_ldap_assert(rhs), tag=0x83))
        if dn_attrs:
            parts_ber.append(_ber_bool(True, tag=0x84))
        return _ber_tlv(0xA9, b"".join(parts_ber))
    if "=" in s:
        attr, val = s.split("=", 1)
        if val == "*":
            return _ber_str(attr.strip(), tag=0x87)
        if "*" in val:
            parts = val.split("*")
            subs = []
            if parts[0]:
                subs.append(_ber_str(_unescape_ldap_assert(parts[0]), tag=0x80))
            for mid in parts[1:-1]:
                if mid:
                    subs.append(_ber_str(_unescape_ldap_assert(mid), tag=0x81))
            if parts[-1]:
                subs.append(_ber_str(_unescape_ldap_assert(parts[-1]), tag=0x82))
            return _ber_tlv(0xA4, _ber_str(attr.strip()) + _ber_seq(subs))
        return _ber_tlv(0xA3, _ber_str(attr.strip()) + _ber_str(_unescape_ldap_assert(val)))
    return _ber_str("objectClass", tag=0x87)


def _parse_ldap_result(val):
    items = _ber_decode_children(val)
    code = _ber_decode_int(items[0][1]) if len(items) > 0 else 1
    matched = items[1][1].decode("utf-8", "replace") if len(items) > 1 else ""
    diag = items[2][1].decode("utf-8", "replace") if len(items) > 2 else ""
    return code, matched, diag


class _StdlibEntry(object):
    def __init__(self, dn, attrs):
        self.entry_dn = dn
        self.distinguishedName = dn
        self._attrs = attrs
        for k, vals in attrs.items():
            val = vals[0] if len(vals) == 1 else (vals if vals else "")
            setattr(self, k, val)
            setattr(self, k.lower(), val)
        if not getattr(self, "distinguishedName", ""):
            self.distinguishedName = dn


class _StdlibLdapConn(object):
    def __init__(self, sock):
        self._sock = sock
        self._msg_id = 1
        self.entries = []
        self.response = []
        self.result = {}

    def _next_id(self):
        mid = self._msg_id
        self._msg_id += 1
        return mid

    def _send_and_recv(self, op_bytes):
        mid = self._next_id()
        pkt = _ber_seq([_ber_int(mid), op_bytes])
        self._sock.sendall(pkt)
        replies = []
        while True:
            raw = _ber_read_msg(self._sock)
            top = _ber_decode_children(raw)
            if not top:
                break
            seq_items = _ber_decode_children(top[0][1])
            if len(seq_items) < 2:
                continue
            rmid = _ber_decode_int(seq_items[0][1])
            if rmid != mid:
                continue
            op_tag, op_val = seq_items[1]
            replies.append((op_tag, op_val))
            # Stop on BindResponse (0x61), SearchResultDone (0x65), ExtendedResponse (0x78)
            if op_tag in (0x61, 0x65, 0x78):
                break
        return replies

    def search(self, search_base, search_filter, search_scope="SUBTREE", attributes=None):
        self.entries = []
        self.response = []
        sc_map = {"BASE": 0, "SINGLE": 1, "LEVEL": 1, "ONELEVEL": 1, "SUBTREE": 2, "SUB": 2}
        sc = sc_map.get(str(search_scope or "SUBTREE").upper(), 2)
        attr_list = _ber_seq([_ber_str(a) for a in (attributes or [])])
        req = _ber_tlv(0x63, b"".join([
            _ber_str(search_base or ""),
            _ber_int(sc, tag=0x0A),
            _ber_int(0, tag=0x0A),  # neverDerefAliases
            _ber_int(0),            # sizeLimit
            _ber_int(5),            # timeLimit
            _ber_bool(False),       # typesOnly
            _ber_encode_filter(search_filter),
            attr_list,
        ]))
        replies = self._send_and_recv(req)
        done_code = 1
        done_diag = ""
        for op_tag, op_val in replies:
            if op_tag == 0x64:  # SearchResultEntry
                items = _ber_decode_children(op_val)
                dn = items[0][1].decode("utf-8", "replace") if items else ""
                attrs = {}
                if len(items) > 1:
                    for _ptag, pval in _ber_decode_children(items[1][1]):
                        pair = _ber_decode_children(pval)
                        if len(pair) >= 2:
                            aname = pair[0][1].decode("utf-8", "replace")
                            avals = [v.decode("utf-8", "replace") for _t, v in _ber_decode_children(pair[1][1])]
                            attrs[aname] = avals
                self.entries.append(_StdlibEntry(dn, attrs))
                self.response.append({"type": "searchResEntry", "dn": dn, "attributes": attrs})
            elif op_tag == 0x73:  # SearchResultReference
                uris = [v.decode("utf-8", "replace") for _t, v in _ber_decode_children(op_val)]
                self.response.append({"type": "searchResRef", "uri": uris})
            elif op_tag == 0x65:  # SearchResultDone
                done_code, _, done_diag = _parse_ldap_result(op_val)
        self.result = {"result": done_code, "message": done_diag}
        return done_code == 0 and bool(self.entries)

    def unbind(self):
        try:
            pkt = _ber_seq([_ber_int(self._next_id()), b"\x42\x00"])
            self._sock.sendall(pkt)
        except Exception:  # noqa: BLE001
            pass
        try:
            self._sock.close()
        except Exception:  # noqa: BLE001
            pass


def _stdlib_connect(fqdn, address, port, how, user="", password="", timeout=5, validate=True, ca_file=None):
    """Pure-stdlib LDAPS/StartTLS connector when ldap3 is absent from the EE."""
    if "://" in str(address) or "/" in str(address):
        return None, None, "a host name or address, not a URI (%s)" % str(address)[:80]
    chosen_ca = ca_file if (ca_file and os.path.isfile(ca_file)) else None
    if validate:
        if not chosen_ca:
            for cand in ("/etc/site-portal/trust.pem", "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem"):
                if os.path.isfile(cand):
                    chosen_ca = cand
                    break
        ctx = ssl.create_default_context(cafile=chosen_ca)
    else:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

    sock = None
    conn = None
    try:
        raw_sock = socket.create_connection((str(address), int(port)), timeout=float(timeout))
        raw_sock.settimeout(float(timeout) * 2.0)
        if how == "starttls":
            tmp_conn = _StdlibLdapConn(raw_sock)
            ext_req = _ber_tlv(0x77, _ber_str("1.3.6.1.4.1.1466.20037", tag=0x80))
            replies = tmp_conn._send_and_recv(ext_req)
            ext_code = 1
            ext_diag = ""
            for op_tag, op_val in replies:
                if op_tag == 0x78:
                    ext_code, _, ext_diag = _parse_ldap_result(op_val)
            if ext_code != 0:
                raw_sock.close()
                return None, None, "StartTLS refused: %s" % (ext_diag or ext_code)
            sock = ctx.wrap_socket(raw_sock, server_hostname=str(fqdn or address))
        else:
            sock = ctx.wrap_socket(raw_sock, server_hostname=str(fqdn or address))

        conn = _StdlibLdapConn(sock)
        bind_req = _ber_tlv(0x60, b"".join([
            _ber_int(3),
            _ber_str(user),
            _ber_str(password, tag=0x80),
        ]))
        replies = conn._send_and_recv(bind_req)
        b_code = 1
        b_diag = ""
        for op_tag, op_val in replies:
            if op_tag == 0x61:
                b_code, _, b_diag = _parse_ldap_result(op_val)
        if b_code != 0:
            conn.unbind()
            reason = ("invalidCredentials: " + b_diag) if b_code == 49 else ("code %d: %s" % (b_code, b_diag))
            return None, None, "the bind was refused - " + reason.strip(": ")
        return conn, 0, ""
    except Exception as e:  # noqa: BLE001
        if conn is not None:
            conn.unbind()
        elif sock is not None:
            try:
                sock.close()
            except Exception:  # noqa: BLE001
                pass
        return None, None, " ".join(str(e).splitlines()).strip()[:200] or e.__class__.__name__


def _entry_attr_values(e, attr):
    """Extract non-empty attribute values from an ldap3 Entry, _StdlibEntry, dict, or mock object."""
    def _norm(v):
        vals = v if isinstance(v, (list, tuple)) else [v]
        return [x for x in vals if x not in (None, "", b"")]

    if isinstance(e, dict):
        src = e.get("attributes") if isinstance(e.get("attributes"), dict) else e
        for k, v in src.items():
            if str(k).lower() == attr.lower():
                return _norm(v)
        return []
    as_dict = getattr(e, "entry_attributes_as_dict", None)
    if isinstance(as_dict, dict):
        for k, v in as_dict.items():
            if str(k).lower() == attr.lower():
                return _norm(v)
        return []
    raw_attrs = getattr(e, "_attrs", None)
    if isinstance(raw_attrs, dict):
        for k, v in raw_attrs.items():
            if str(k).lower() == attr.lower():
                return _norm(v)
        return []
    for name in (attr, attr.lower()):
        if hasattr(e, name):
            v = getattr(e, name)
            if hasattr(v, "values") and not isinstance(v, dict):
                v = v.values
            return _norm(v)
    return []


def _search_error(conn, ok, base, partitions=None):
    """Return a non-empty cause string when a subtree/base LDAP search failed or returned unfollowed referrals.
    ldap3 returns False with LDAP result code 0 (success) for a valid search matching zero entries;
    only a non-zero result code (or ok=False with no result dict) is a failure."""
    res = getattr(conn, "result", None)
    code = res.get("result") if isinstance(res, dict) else None
    if (code is not None and code != 0) or (code is None and ok is False):
        parts = []
        if isinstance(res, dict):
            desc = str(res.get("description") or "").strip()
            msg = str(res.get("message") or "").strip()
            if desc and code not in (None, 0):
                parts.append(desc)
            if msg:
                parts.append(msg)
            if not parts and code not in (None, 0):
                parts.append("LDAP result %s" % code)
        detail = " ".join(parts).strip() or "search failed"
        return "subtree search failed under %s: %s" % (base or "<root>", detail)
    resp = getattr(conn, "response", None)
    if partitions is not None and isinstance(resp, list) and hasattr(sag, "_unfollowed_referrals"):
        bad_refs = sag._unfollowed_referrals(resp, partitions)
        if bad_refs:
            shown = ", ".join(bad_refs[:5])
            return "subtree search incomplete under %s: unfollowed referral (%s)" % (base or "<root>", shown)
    return ""


def _build_container_probe_script():
    """Return the multi-line Python script run inside site-portal-app for SA-PORTAL-28."""
    lines = [
        "import json",
        "import os",
        "import sys",
        "if '/app' not in sys.path:",
        "    sys.path.insert(0, '/app')",
        "import site_ldap as sl",
        "import site_ad_groups as sag",
        "",
        "p = json.loads(sys.stdin.read())",
        "groups = [str(g).strip() for g in (p.get('groups') or []) if str(g or '').strip()]",
        "stripped = [sag.account_name(g) for g in groups]",
        "gc = bool(p.get('global_catalog'))",
        "reader = sag.Reader({",
        "    'servers': p.get('servers') or [],",
        "    'domain': p.get('domain') or '',",
        "    'base': p.get('base') or '',",
        "    'user_base': p.get('user_base') or '',",
        "    'group_base': p.get('group_base') or '',",
        "    'user': p.get('user') or '',",
        "    'password': p.get('password') or '',",
        "    'ports': p.get('ports') or {'ldaps': 636, 'ldap': 389},",
        "    'starttls': bool(p.get('starttls')),",
        "    'global_catalog': gc,",
        "    'validate': bool(p.get('validate_certs', True)),",
        "    'ca_file': p.get('ca_file') or '',",
        "    'timeout': int(p.get('timeout') or 5),",
        "})",
        "srvs = reader.servers()",
        "out = {'available': bool(sl.ldap3), 'servers': srvs, 'stripped': stripped}",
        "if not sl.ldap3 or not srvs:",
        "    print(json.dumps(out))",
        "    sys.exit(0)",
        "",
        "pts = p.get('ports') or {}",
        "lp_tls = int(pts.get('gc_ldaps') or 3269) if gc else int(pts.get('ldaps') or 636)",
        "lp_st = int(pts.get('gc_ldap') or 3268) if gc else int(pts.get('ldap') or 389)",
        "modes = [('ldaps', lp_tls)] + ([('starttls', lp_st)] if p.get('starttls') else [])",
        "conn = None",
        "used = ''",
        "errs = []",
        "refused = False",
        "pw = str(p.get('password') or '')",
        "def _red(s):",
        "    t = str(s or '')",
        "    return t.replace(pw, '<REDACTED>') if len(pw) >= 2 else t",
        "ca = p.get('ca_file') or '/etc/site-portal/trust.pem'",
        "ca = ca if (ca and os.path.isfile(ca)) else None",
        "for s in srvs[:5]:",
        "    fq = s.get('fqdn') or s.get('address')",
        "    ad = s.get('address') or fq",
        "    for how, pt in modes:",
        "        c, _ms, err = sl.connect(fq, ad, pt, how, p['user'], pw, int(p.get('timeout') or 5), bool(p.get('validate_certs', True)), ca)",
        "        if c is not None:",
        "            conn = c",
        "            used = '%s:%s (%s)' % (fq, pt, how)",
        "            break",
        "        ce = _red(err)",
        "        errs.append('%s:%s %s' % (fq, pt, ce))",
        "        if 'bind was refused' in ce.lower() or 'invalidcredentials' in ce.lower():",
        "            refused = True",
        "            break",
        "    if conn is not None or refused:",
        "        break",
        "if conn is None:",
        "    out['bind_refused'] = refused",
        "    out['errors'] = errs",
        "    print(json.dumps(out))",
        "    sys.exit(0)",
        "",
        "def _nb(v):",
        "    if hasattr(sag, 'normalize_bases'):",
        "        return sag.normalize_bases(v)",
        "    if isinstance(v, list):",
        "        return [str(x or '').strip() for x in v if str(x or '').strip()]",
        "    s = str(v or '').strip()",
        "    return [s] if s else []",
        "",
        "def _ev(e, attr):",
        "    def _norm(v):",
        "        vals = v if isinstance(v, (list, tuple)) else [v]",
        "        return [x for x in vals if x not in (None, '', b'')]",
        "    if isinstance(e, dict):",
        "        src = e.get('attributes') if isinstance(e.get('attributes'), dict) else e",
        "        for k, v in src.items():",
        "            if str(k).lower() == attr.lower():",
        "                return _norm(v)",
        "        return []",
        "    as_d = getattr(e, 'entry_attributes_as_dict', None)",
        "    if isinstance(as_d, dict):",
        "        for k, v in as_d.items():",
        "            if str(k).lower() == attr.lower():",
        "                return _norm(v)",
        "        return []",
        "    raw_a = getattr(e, '_attrs', None)",
        "    if isinstance(raw_a, dict):",
        "        for k, v in raw_a.items():",
        "            if str(k).lower() == attr.lower():",
        "                return _norm(v)",
        "        return []",
        "    for nm in (attr, attr.lower()):",
        "        if hasattr(e, nm):",
        "            v = getattr(e, nm)",
        "            if hasattr(v, 'values') and not isinstance(v, dict):",
        "                v = v.values",
        "            return _norm(v)",
        "    return []",
        "",
        "def _serr(c, ok, sb, parts=None):",
        "    r = getattr(c, 'result', None)",
        "    code = r.get('result') if isinstance(r, dict) else None",
        "    if (code is not None and code != 0) or (code is None and ok is False):",
        "        pts_e = []",
        "        if isinstance(r, dict):",
        "            desc = str(r.get('description') or '').strip()",
        "            msg = str(r.get('message') or '').strip()",
        "            if desc and code not in (None, 0):",
        "                pts_e.append(desc)",
        "            if msg:",
        "                pts_e.append(msg)",
        "            if not pts_e and code not in (None, 0):",
        "                pts_e.append('LDAP result %s' % code)",
        "        detail = ' '.join(pts_e).strip() or 'search failed'",
        "        return 'subtree search failed under %s: %s' % (sb or '<root>', detail)",
        "    resp = getattr(c, 'response', None)",
        "    if parts is not None and isinstance(resp, list) and hasattr(sag, '_unfollowed_referrals'):",
        "        bad_refs = sag._unfollowed_referrals(resp, parts)",
        "        if bad_refs:",
        "            return 'subtree search incomplete under %s: unfollowed referral (%s)' % (sb or '<root>', ', '.join(bad_refs[:5]))",
        "    return ''",
        "",
        "legacy_bases = _nb(p.get('base'))",
        "exp_grp_bases = _nb(p.get('group_base'))",
        "grp_bases = exp_grp_bases or legacy_bases",
        "exp_usr_bases = _nb(p.get('user_base'))",
        "usr_bases = list(exp_usr_bases)",
        "legacy_only = bool(legacy_bases) and not exp_usr_bases and not exp_grp_bases",
        "db = sag.base_of(p.get('domain') or '')",
        "def_bases = [db] if db else []",
        "probs = []",
        "warns = []",
        "res = {}",
        "card_res = {}",
        "mbr_bases = []",
        "try:",
        "    if (not grp_bases or not usr_bases) and not def_bases:",
        "        conn.search('', '(objectClass=*)', search_scope='BASE', attributes=['defaultNamingContext'])",
        "        if conn.entries:",
        "            dnc = str(getattr(conn.entries[0], 'defaultNamingContext', '') or '').strip()",
        "            if dnc:",
        "                def_bases = [dnc]",
        "    if not grp_bases:",
        "        grp_bases = list(def_bases)",
        "    if not usr_bases:",
        "        usr_bases = list(def_bases)",
        "    mbr_bases = list(legacy_bases) if legacy_only else (usr_bases or grp_bases)",
        "    for orig, grp in zip(groups, stripped):",
        "        grp_failed = False",
        "        if sag.is_dn(orig):",
        "            ok = conn.search(orig, '(objectClass=group)', search_scope='BASE', attributes=['distinguishedName', 'cn'])",
        "            res_d = getattr(conn, 'result', None)",
        "            code_d = res_d.get('result') if isinstance(res_d, dict) else None",
        "            if code_d not in (None, 0, 32):",
        "                grp_failed = True",
        "                probs.append(_red('group %r %s' % (orig, _serr(conn, False, orig))))",
        "                dns = []",
        "            else:",
        "                ents = list(getattr(conn, 'entries', []) or []) if ok else []",
        "                dns = [str(getattr(e, 'distinguishedName', '') or getattr(e, 'entry_dn', '')) for e in ents]",
        "            sb_lbl = orig",
        "        else:",
        "            esc = sag.escape_filter_chars(grp)",
        "            flt = '(&(objectClass=group)(|(cn=%s)(sAMAccountName=%s)))' % (esc, esc)",
        "            dns_s = []",
        "            for sb in (grp_bases or ['']):",
        "                ok = conn.search(sb, flt, search_scope='SUBTREE', attributes=['distinguishedName', 'cn'])",
        "                se = _serr(conn, ok, sb)",
        "                if se:",
        "                    grp_failed = True",
        "                    probs.append(_red('group %r %s' % (orig, se)))",
        "                    continue",
        "                for e in list(getattr(conn, 'entries', []) or []):",
        "                    d = str(getattr(e, 'distinguishedName', '') or getattr(e, 'entry_dn', ''))",
        "                    if d and d.casefold() not in {x.casefold() for x in dns_s}:",
        "                        dns_s.append(d)",
        "            dns = dns_s",
        "            sb_lbl = '; '.join(grp_bases)",
        "        if len(dns) > 1:",
        "            probs.append('group %r matched %d OUs (%s) - use exact DN' % (orig, len(dns), ', '.join(dns[:3])))",
        "        elif len(dns) == 0:",
        "            if not grp_failed:",
        "                probs.append('group %r not found under %s' % (orig, sb_lbl))",
        "        elif not grp_failed:",
        "            dn = dns[0]",
        "            mf = '(&(objectCategory=person)(objectClass=user)(memberOf:%s:=%s)(!(userAccountControl:%s:=2)))' % (sag.IN_CHAIN, sag.escape_filter_chars(dn), sag.BIT_AND)",
        "            seen_m = set()",
        "            mbr_failed = False",
        "            for sb in (mbr_bases or [dn]):",
        "                ok_m = conn.search(sb, mf, search_scope='SUBTREE', attributes=['sAMAccountName'])",
        "                se_m = _serr(conn, ok_m, sb)",
        "                if se_m:",
        "                    mbr_failed = True",
        "                    probs.append(_red('group %r member %s' % (orig, se_m)))",
        "                    continue",
        "                for e in list(getattr(conn, 'entries', []) or []):",
        "                    seen_m.add(str(getattr(e, 'entry_dn', '') or getattr(e, 'sAMAccountName', '')).casefold())",
        "            if not mbr_failed:",
        "                cnt = len(seen_m)",
        "                res[orig] = {'dn': dn, 'enabled_members': cnt}",
        "                if cnt == 0:",
        "                    warns.append('group %r has 0 enabled members' % orig)",
        "    for ub in exp_usr_bases:",
        "        ok_u = conn.search(ub, '(objectClass=*)', search_scope='BASE', attributes=['distinguishedName'])",
        "        se_u = _serr(conn, ok_u, ub)",
        "        if se_u or ok_u is False:",
        "            msg_u = 'user base %r not found or unreadable (%s)' % (ub, se_u) if se_u else 'user base %r not found or unreadable' % ub",
        "            probs.append(_red(msg_u))",
        "    tcn = str(p.get('card_test_cn') or '').strip()",
        "    if tcn:",
        "        e_ = sag.edipi(tcn)",
        "        rules = sag.card_matches(p.get('card_matches') or None)",
        "        if not e_ or not rules:",
        "            probs.append('card test CN or rules invalid')",
        "        else:",
        "            forest = ''",
        "            if any(b.casefold().startswith('dc=') for b in usr_bases):",
        "                try:",
        "                    if conn.search('', '(objectClass=*)', search_scope='BASE', attributes=['rootDomainNamingContext']):",
        "                        ents_r = list(getattr(conn, 'entries', []) or [])",
        "                        if ents_r:",
        "                            vf = _ev(ents_r[0], 'rootDomainNamingContext')",
        "                            forest = str(vf[0]).strip() if vf else ''",
        "                except Exception:",
        "                    forest = ''",
        "            terms = ['(%s=%s)' % (r['attribute'], '*'.join(sag.escape_filter_chars(pt) for pt in r['match'].replace('{edipi}', e_).replace('{digits6}', '*').split('*'))) for r in rules]",
        "            cflt = '(&(objectCategory=person)(objectClass=user)(!(userAccountControl:%s:=2))(|%s))' % (sag.BIT_AND, ''.join(terms))",
        "            cdns = []",
        "            seen_c = set()",
        "            card_failed = False",
        "            disabled_bit = getattr(sag, 'DISABLED', 2)",
        "            for ub in (usr_bases or ['']):",
        "                ok = conn.search(ub, cflt, search_scope='SUBTREE', attributes=['distinguishedName', 'userPrincipalName', 'sAMAccountName', 'userAccountControl'])",
        "                parts_ub = sag._base_partitions(ub, forest) if hasattr(sag, '_base_partitions') else set()",
        "                se_c = _serr(conn, ok, ub, parts=parts_ub)",
        "                if se_c:",
        "                    card_failed = True",
        "                    probs.append(_red('card %r %s' % (tcn, se_c)))",
        "                    continue",
        "                for e in list(getattr(conn, 'entries', []) or []):",
        "                    uac_v = _ev(e, 'userAccountControl')",
        "                    if uac_v:",
        "                        try:",
        "                            if int(uac_v[0]) & disabled_bit:",
        "                                continue",
        "                        except (TypeError, ValueError):",
        "                            pass",
        "                    amap = {'userPrincipalName': _ev(e, 'userPrincipalName'), 'sAMAccountName': _ev(e, 'sAMAccountName')}",
        "                    matched = any(sag.value_edipi(r, v) == e_ for r in rules for v in amap.get(r['attribute'], ()))",
        "                    dn_v = _ev(e, 'distinguishedName')",
        "                    d = str((dn_v[0] if dn_v else '') or getattr(e, 'entry_dn', '')).strip()",
        "                    if not matched:",
        "                        miss_a = [r['attribute'] for r in rules if not amap.get(r['attribute'])]",
        "                        if miss_a:",
        "                            card_failed = True",
        "                            probs.append('card %r returned account %s without readable %s - cannot verify exact match' % (tcn, d or '<unknown DN>', ', '.join(dict.fromkeys(miss_a))))",
        "                        continue",
        "                    other_e = sag.entry_edipis(sag.ALL_FORMS, amap) - {e_}",
        "                    if other_e:",
        "                        card_failed = True",
        "                        probs.append('card %r matched account %s which also carries another EDIPI' % (tcn, d or '<unknown DN>'))",
        "                        continue",
        "                    if not d:",
        "                        card_failed = True",
        "                        probs.append('card %r matched an account with missing distinguishedName under %s' % (tcn, ub))",
        "                        continue",
        "                    if d.casefold() not in seen_c:",
        "                        seen_c.add(d.casefold())",
        "                        cdns.append(d)",
        "            card_res = {'cn': tcn, 'bases': usr_bases, 'dns': cdns}",
        "            if len(cdns) > 1:",
        "                probs.append('card %r matched %d accounts under %s' % (tcn, len(cdns), '; '.join(usr_bases)))",
        "            elif len(cdns) == 0 and not card_failed:",
        "                probs.append('card %r not found under %s' % (tcn, '; '.join(usr_bases)))",
        "except Exception as ex:",
        "    probs.append(_red(str(ex)))",
        "finally:",
        "    try:",
        "        conn.unbind()",
        "    except Exception:",
        "        pass",
        "out.update({'connected': True, 'used_srv': used, 'problems': probs, 'warnings': warns, 'resolved': res, 'group_bases': grp_bases, 'user_bases': usr_bases, 'member_bases': mbr_bases, 'card_tested': card_res})",
        "print(json.dumps(out))",
    ]
    return "\n".join(lines) + "\n"


def _probe_via_container(params):
    """Run SA-PORTAL-28 inside running portal container using its own Python/site_ldap (credentials via stdin only)."""
    app = str(params.get("app_container") or "site-portal-app").strip()
    if not app:
        return None
    rc_i, out_i, _ = _run_cmd(["podman", "inspect", "-f", "{{.State.Running}}", app], timeout=5)
    if rc_i != 0 or out_i.strip().lower() != "true":
        return None

    payload = json.dumps({
        "groups": params.get("groups") or [],
        "servers": params.get("servers") or [],
        "domain": params.get("domain") or "",
        "base": params.get("base") or "",
        "user_base": params.get("user_base") or "",
        "group_base": params.get("group_base") or "",
        "card_test_cn": params.get("card_test_cn") or "",
        "card_matches": params.get("card_matches") or [],
        "user": params.get("user") or "",
        "password": params.get("password") or "",
        "starttls": bool(params.get("starttls", False)),
        "global_catalog": bool(params.get("global_catalog", False)),
        "validate_certs": bool(params.get("validate_certs", True)),
        "ca_file": params.get("ca_file") or "",
        "ports": params.get("ports") or {"ldaps": 636, "ldap": 389},
        "timeout": int(params.get("timeout") or 5),
        "live_probe": True,
    })

    py_script = _build_container_probe_script()
    sh_cmd = "for py in python3.13 python3.12 python3.11 python3.10 python3.9 python3.8 python3; do command -v $py >/dev/null 2>&1 && exec $py -c \"$1\"; done; exit 1"
    rc_p, out_p, _ = _run_cmd(
        ["podman", "exec", "-i", app, "/bin/sh", "-c", sh_cmd, "_", py_script],
        timeout=max(10, int(params.get("timeout") or 5) * 3),
        stdin_text=payload,
    )
    if rc_p != 0 or not out_p.strip():
        return None
    try:
        data = json.loads(out_p.strip())
    except Exception:  # noqa: BLE001
        return None
    if not data.get("available"):
        return None

    stripped = data.get("stripped") or []
    if data.get("connected"):
        probs = data.get("problems") or []
        if probs:
            return {"code": "SA-PORTAL-28", "phase": "before", "status": "fail", "blocking": True,
                    "what": "AD group lookup failed or ambiguous",
                    "fix": "fix group name, portal_ldap_group_base, or use DN",
                    "cause": "; ".join(probs),
                    "observed": "; ".join(probs),
                    "stripped_groups": stripped, "resolved": data.get("resolved") or {},
                    "group_bases": data.get("group_bases") or [], "user_bases": data.get("user_bases") or [],
                    "member_bases": data.get("member_bases") or [], "card_tested": data.get("card_tested") or {}}
        warns = data.get("warnings") or []
        obs = "bound %s via %s; %d/%d groups unique" % (
            data.get("used_srv") or "DC", app, len(data.get("resolved") or {}), len(params.get("groups") or [])
        )
        if warns:
            obs += " (WARN: " + "; ".join(warns) + ")"
        return {"code": "SA-PORTAL-28", "phase": "before", "status": "pass", "blocking": True,
                "observed": obs, "warnings": warns, "stripped_groups": stripped, "resolved": data.get("resolved") or {},
                "group_bases": data.get("group_bases") or [], "user_bases": data.get("user_bases") or [],
                "member_bases": data.get("member_bases") or [], "card_tested": data.get("card_tested") or {}}

    if data.get("bind_refused"):
        errs = data.get("errors") or []
        return {"code": "SA-PORTAL-28", "phase": "before", "status": "fail", "blocking": True,
                "what": "LDAPS bind failed (lockout-safe stop)",
                "fix": "fix LDAP Bind Account credential before deploy",
                "cause": "%s (bind_pw=<REDACTED>)" % ("; ".join(errs) or "bind refused"),
                "observed": "bind refused",
                "bind_refused": True,
                "stripped_groups": stripped, "resolved": {}}
    return None


def probe_ldap(params, connect_fn=None, container_probe_fn=None):
    """Run lockout-safe LDAP/AD preflight; connect_fn and container_probe_fn are injectable for unit tests."""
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

    # When running live without a test connect_fn, prefer testing inside the running portal container
    if connect_fn is None and bool(params.get("live_probe", True)):
        c_probe = container_probe_fn or _probe_via_container
        cres = c_probe(params)
        if isinstance(cres, dict) and cres.get("status") in ("pass", "fail"):
            return cres

    ca_file = params.get("ca_file") or ""
    if not ca_file:
        cfg_trust = os.path.join(str(params.get("config_dir") or "/etc/site-portal"), "trust.pem")
        if os.path.isfile(cfg_trust):
            ca_file = cfg_trust

    gc = bool(params.get("global_catalog", False))
    reader = sag.Reader({
        "servers": params.get("servers") or [],
        "domain": params.get("domain") or "",
        "base": params.get("base") or "",
        "user_base": params.get("user_base") or "",
        "group_base": params.get("group_base") or "",
        "user": user,
        "password": password,
        "ports": params.get("ports") or {"ldaps": 636, "ldap": 389},
        "starttls": bool(params.get("starttls", False)),
        "global_catalog": gc,
        "validate": bool(params.get("validate_certs", True)),
        "ca_file": ca_file,
        "timeout": int(params.get("timeout") or 5),
    })
    servers = reader.servers()
    if not servers and params.get("domain"):
        servers = _resolve_srv_cli(params.get("domain"), timeout=int(params.get("timeout") or 5))
    if not servers:
        if params.get("domain"):
            return {"code": "SA-PORTAL-28", "phase": "before", "status": "warn", "blocking": False,
                    "what": "LDAPS could not be tested from here",
                    "fix": "set portal_ldap_server or check SA-PORTAL-47 after deploy",
                    "cause": "no DCs in portal_ldap_server/inventory and DNS SRV unavailable from host for %s" % params.get("domain"),
                    "observed": "DNS SRV unavailable; deferred to SA-PORTAL-47",
                    "stripped_groups": stripped, "resolved": {}}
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

    if connect_fn is not None:
        conn_impl = connect_fn
    elif getattr(sl, "ldap3", None) is not None:
        conn_impl = sl.connect
    else:
        conn_impl = _stdlib_connect
    ports = params.get("ports") or {"ldaps": 636, "ldap": 389}
    starttls = bool(params.get("starttls", False))
    validate = bool(params.get("validate_certs", True))
    ca_arg = ca_file or None
    timeout = int(params.get("timeout") or 5)

    # Cleartext LDAP (389 / 3268 without StartTLS) is NEVER allowed
    ldaps_port = int(ports.get("gc_ldaps") or 3269) if gc else int(ports.get("ldaps") or 636)
    ldap_port = int(ports.get("gc_ldap") or 3268) if gc else int(ports.get("ldap") or 389)
    modes = [("ldaps", ldaps_port)]
    if starttls:
        modes.append(("starttls", ldap_port))

    conn = None
    used_srv = ""
    errors = []
    bind_refused = False
    for srv in servers[:5]:
        fqdn = srv.get("fqdn") or srv.get("address")
        addr = srv.get("address") or fqdn
        for how, port in modes:
            c, _ms, err = conn_impl(fqdn, addr, port, how, user, password, timeout, validate, ca_arg)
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
        if bind_refused:
            return {"code": "SA-PORTAL-28", "phase": "before", "status": "fail", "blocking": True,
                    "what": "LDAPS bind failed (lockout-safe stop)",
                    "fix": "fix LDAP Bind Account cred before deploy",
                    "cause": "%s (bind_pw=<REDACTED>)" % ("; ".join(errors) or "bind refused"),
                    "observed": "bind failed",
                    "bind_refused": True,
                    "stripped_groups": stripped, "resolved": {}}
        return {"code": "SA-PORTAL-28", "phase": "before", "status": "warn", "blocking": False,
                "what": "LDAPS could not be tested from here",
                "fix": "verify DC reachability/CA or check SA-PORTAL-47 after deploy",
                "cause": "%s (bind_pw=<REDACTED>)" % ("; ".join(errors) or "connect failed"),
                "observed": "LDAPS untestable from preflight host",
                "bind_refused": False,
                "stripped_groups": stripped, "resolved": {}}

    # Query group base(s) for groups, effective member base(s) for members (legacy base stays scoped when split
    # settings are unset), and effective user base(s) for card uniqueness checks
    resolved = {}
    card_tested = {}
    problems = []
    warnings = []
    legacy_bases = sag.normalize_bases(params.get("base")) if hasattr(sag, "normalize_bases") else []
    exp_grp_bases = sag.normalize_bases(params.get("group_base")) if hasattr(sag, "normalize_bases") else []
    grp_bases = exp_grp_bases or legacy_bases
    exp_usr_bases = sag.normalize_bases(params.get("user_base")) if hasattr(sag, "normalize_bases") else []
    usr_bases = list(exp_usr_bases)
    legacy_only = bool(legacy_bases) and not exp_usr_bases and not exp_grp_bases
    mbr_bases = []
    db = sag.base_of(params.get("domain") or "")
    def_bases = [db] if db else []
    try:
        if (not grp_bases or not usr_bases) and not def_bases:
            conn.search("", "(objectClass=*)", search_scope="BASE", attributes=["defaultNamingContext"])
            if conn.entries:
                dnc = str(getattr(conn.entries[0], "defaultNamingContext", "") or "").strip()
                if dnc:
                    def_bases = [dnc]
        if not grp_bases:
            grp_bases = list(def_bases)
        if not usr_bases:
            usr_bases = list(def_bases)
        mbr_bases = list(legacy_bases) if legacy_only else (usr_bases or grp_bases)
        for orig, grp in zip(groups, stripped):
            grp_failed = False
            if sag.is_dn(orig):
                ok = conn.search(orig, "(objectClass=group)", search_scope="BASE", attributes=["distinguishedName", "cn"])
                res_d = getattr(conn, "result", None)
                code_d = res_d.get("result") if isinstance(res_d, dict) else None
                if code_d not in (None, 0, 32):
                    grp_failed = True
                    problems.append(_redact_pw("group %r %s" % (orig, _search_error(conn, False, orig)), password))
                    dns = []
                else:
                    entries = list(getattr(conn, "entries", []) or []) if ok else []
                    dns = [str(getattr(e, "distinguishedName", "") or getattr(e, "entry_dn", "")) for e in entries]
                s_base_lbl = orig
            else:
                esc = sag.escape_filter_chars(grp)
                flt = "(&(objectClass=group)(|(cn=%s)(sAMAccountName=%s)))" % (esc, esc)
                dns, seen_g = [], set()
                for sb in (grp_bases or [""]):
                    ok = conn.search(sb, flt, search_scope="SUBTREE", attributes=["distinguishedName", "cn"])
                    serr_g = _search_error(conn, ok, sb)
                    if serr_g:
                        grp_failed = True
                        problems.append(_redact_pw("group %r %s" % (orig, serr_g), password))
                        continue
                    for e in list(getattr(conn, "entries", []) or []):
                        d = str(getattr(e, "distinguishedName", "") or getattr(e, "entry_dn", ""))
                        if d and d.casefold() not in seen_g:
                            seen_g.add(d.casefold())
                            dns.append(d)
                s_base_lbl = "; ".join(grp_bases)
            if len(dns) > 1:
                problems.append("group %r matched %d OUs (%s) - use exact DN" % (orig, len(dns), ", ".join(dns[:3])))
            elif len(dns) == 0:
                if not grp_failed:
                    problems.append("group %r not found under %s" % (orig, s_base_lbl))
            elif not grp_failed:
                dn = dns[0]
                # Count enabled member users (nested) across effective member base(s)
                m_flt = "(&(objectCategory=person)(objectClass=user)(memberOf:%s:=%s)(!(userAccountControl:%s:=2)))" % (
                    sag.IN_CHAIN, sag.escape_filter_chars(dn), sag.BIT_AND
                )
                seen_m = set()
                mbr_failed = False
                for idx_b, sb in enumerate(mbr_bases or [dn]):
                    ok_m = conn.search(sb, m_flt, search_scope="SUBTREE", attributes=["sAMAccountName"])
                    serr_m = _search_error(conn, ok_m, sb)
                    if serr_m:
                        mbr_failed = True
                        problems.append(_redact_pw("group %r member %s" % (orig, serr_m), password))
                        continue
                    for idx_e, e in enumerate(list(getattr(conn, "entries", []) or [])):
                        key = str(getattr(e, "entry_dn", "") or getattr(e, "sAMAccountName", "") or ("%d:%d" % (idx_b, idx_e))).casefold()
                        seen_m.add(key)
                if not mbr_failed:
                    cnt = len(seen_m)
                    resolved[orig] = {"dn": dn, "enabled_members": cnt}
                    if cnt == 0:
                        warnings.append("group %r has 0 enabled members" % orig)
        for ub in exp_usr_bases:
            ok_u = conn.search(ub, "(objectClass=*)", search_scope="BASE", attributes=["distinguishedName"])
            se_u = _search_error(conn, ok_u, ub)
            if se_u or ok_u is False:
                msg_u = "user base %r not found or unreadable (%s)" % (ub, se_u) if se_u else "user base %r not found or unreadable" % ub
                problems.append(_redact_pw(msg_u, password))
        tcn = str(params.get("card_test_cn") or "").strip()
        if tcn:
            e_ = sag.edipi(tcn)
            rules = sag.card_matches(params.get("card_matches") or None)
            if not e_ or not rules:
                problems.append("card test CN or rules invalid")
            else:
                forest = ""
                if any(b.casefold().startswith("dc=") for b in usr_bases):
                    try:
                        if conn.search("", "(objectClass=*)", search_scope="BASE", attributes=["rootDomainNamingContext"]):
                            ents_r = list(getattr(conn, "entries", []) or [])
                            if ents_r:
                                vals_f = _entry_attr_values(ents_r[0], "rootDomainNamingContext")
                                forest = str(vals_f[0]).strip() if vals_f else ""
                    except Exception:  # noqa: BLE001
                        forest = ""
                terms = [
                    "(%s=%s)" % (
                        r["attribute"],
                        "*".join(sag.escape_filter_chars(pt) for pt in r["match"].replace("{edipi}", e_).replace("{digits6}", "*").split("*")),
                    )
                    for r in rules
                ]
                c_flt = "(&(objectCategory=person)(objectClass=user)(!(userAccountControl:%s:=2))(|%s))" % (sag.BIT_AND, "".join(terms))
                cdns, seen_c = [], set()
                card_failed = False
                disabled_bit = getattr(sag, "DISABLED", 2)
                for ub in (usr_bases or [""]):
                    ok = conn.search(
                        ub,
                        c_flt,
                        search_scope="SUBTREE",
                        attributes=["distinguishedName", "userPrincipalName", "sAMAccountName", "userAccountControl"],
                    )
                    parts_ub = sag._base_partitions(ub, forest) if hasattr(sag, "_base_partitions") else set()
                    serr_c = _search_error(conn, ok, ub, partitions=parts_ub)
                    if serr_c:
                        card_failed = True
                        problems.append(_redact_pw("card %r %s" % (tcn, serr_c), password))
                        continue
                    for e in list(getattr(conn, "entries", []) or []):
                        uac_vals = _entry_attr_values(e, "userAccountControl")
                        if uac_vals:
                            try:
                                if int(uac_vals[0]) & disabled_bit:
                                    continue
                            except (TypeError, ValueError):
                                pass
                        attrs_map = {
                            "userPrincipalName": _entry_attr_values(e, "userPrincipalName"),
                            "sAMAccountName": _entry_attr_values(e, "sAMAccountName"),
                        }
                        matched = any(
                            sag.value_edipi(r, v) == e_
                            for r in rules
                            for v in attrs_map.get(r["attribute"], ())
                        )
                        dn_vals = _entry_attr_values(e, "distinguishedName")
                        d = str((dn_vals[0] if dn_vals else "") or getattr(e, "entry_dn", "")).strip()
                        if not matched:
                            missing_rule_attrs = [r["attribute"] for r in rules if not attrs_map.get(r["attribute"])]
                            if missing_rule_attrs:
                                card_failed = True
                                problems.append(
                                    "card %r returned account %s without readable %s - cannot verify exact match"
                                    % (tcn, d or "<unknown DN>", ", ".join(dict.fromkeys(missing_rule_attrs)))
                                )
                            continue
                        other_edipis = sag.entry_edipis(sag.ALL_FORMS, attrs_map) - {e_}
                        if other_edipis:
                            card_failed = True
                            problems.append("card %r matched account %s which also carries another EDIPI" % (tcn, d or "<unknown DN>"))
                            continue
                        if not d:
                            card_failed = True
                            problems.append("card %r matched an account with missing distinguishedName under %s" % (tcn, ub))
                            continue
                        if d.casefold() not in seen_c:
                            seen_c.add(d.casefold())
                            cdns.append(d)
                card_tested = {"cn": tcn, "bases": usr_bases, "dns": cdns}
                if len(cdns) > 1:
                    problems.append("card %r matched %d accounts under %s" % (tcn, len(cdns), "; ".join(usr_bases)))
                elif len(cdns) == 0 and not card_failed:
                    problems.append("card %r not found under %s" % (tcn, "; ".join(usr_bases)))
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
                "fix": "fix group name, portal_ldap_group_base, or use DN",
                "cause": "; ".join(problems),
                "observed": "; ".join(problems),
                "stripped_groups": stripped, "resolved": resolved,
                "group_bases": grp_bases, "user_bases": usr_bases, "member_bases": mbr_bases, "card_tested": card_tested}

    obs = "bound %s; %d/%d groups unique" % (used_srv, len(resolved), len(groups))
    if warnings:
        obs += " (WARN: " + "; ".join(warnings) + ")"
    return {"code": "SA-PORTAL-28", "phase": "before", "status": "pass", "blocking": True,
            "observed": obs, "warnings": warnings, "stripped_groups": stripped, "resolved": resolved,
            "group_bases": grp_bases, "user_bases": usr_bases, "member_bases": mbr_bases, "card_tested": card_tested}


def main():
    spec = dict(
        groups=dict(type="list", elements="str", default=[]),
        servers=dict(type="list", elements="dict", default=[]),
        domain=dict(type="str", default=""),
        base=dict(type="raw", default=""),
        user_base=dict(type="raw", default=""),
        group_base=dict(type="raw", default=""),
        card_test_cn=dict(type="str", default=""),
        card_matches=dict(type="list", elements="dict", default=[]),
        user=dict(type="str", default=""),
        password=dict(type="str", default="", no_log=True),
        starttls=dict(type="bool", default=False),
        global_catalog=dict(type="bool", default=False),
        validate_certs=dict(type="bool", default=True),
        ca_file=dict(type="str", default=""),
        ports=dict(type="dict", default={"ldaps": 636, "ldap": 389}),
        timeout=dict(type="int", default=5),
        live_probe=dict(type="bool", default=True),
        app_container=dict(type="str", default="site-portal-app"),
        config_dir=dict(type="str", default="/etc/site-portal"),
    )
    module = AnsibleModule(argument_spec=spec, supports_check_mode=True)
    res = probe_ldap(module.params)
    module.exit_json(changed=False, check=res, checks=[res], resolved=res.get("resolved", {}),
                     stripped_groups=res.get("stripped_groups", []))


if __name__ == "__main__":
    main()
