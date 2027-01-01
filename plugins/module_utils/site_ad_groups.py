# -*- coding: utf-8 -*-
"""The site portal's readers, approvers and requesters from AD groups:
each group's members - nested groups too (LDAP_MATCHING_RULE_IN_CHAIN), never a disabled account - read over LDAP,
read-only, with the "LDAP Bind Account" login, in ONE shared read every few minutes and kept. A person's card CN
(LAST.FIRST.MI.1234567890) is matched against the account attributes in portal_ad_card_matches.
When AD cannot be read - or has not been yet - nobody is a member: the portal falls back to the named lists only for group-based access. The connection is
the AD report's (site_ldap). Standard library and ldap3 (dnspython for the DCs of a domain, when it is here)."""
from __future__ import absolute_import, division, print_function
__metaclass__ = type

import contextlib
import hashlib
import ipaddress
import json
import os
import re
import tempfile
import threading
from threading import local as _thread_local
from urllib.parse import unquote, urlsplit
import uuid
import time

try:
    from ansible.module_utils import site_ldap as sl
except ImportError:                                      # the portal and the tests: plugins/module_utils on sys.path
    import site_ldap as sl

try:
    import ldap3
    from ldap3.utils.conv import escape_filter_chars
except ImportError:
    ldap3 = None

    def escape_filter_chars(s):
        return re.sub(r"[\\*()\x00]", lambda m: "\\%02x" % ord(m.group(0)), s)

IN_CHAIN = "1.2.840.113556.1.4.1941"               # LDAP_MATCHING_RULE_IN_CHAIN: a member of a member ... counts
BIT_AND = "1.2.840.113556.1.4.803"                 # LDAP_MATCHING_RULE_BIT_AND
DISABLED = 0x2                                     # userAccountControl ACCOUNTDISABLE
ROLES = ("approvers", "requesters", "readers", "admins", "templates", "grants", "wall_feedback", "wall_readers", "demands_read", "demands_write")   # 1.130.0: portal readers; wall feedback; 1.167.0: demands read/write
ISOLATED_ROLES = ("demands_read", "demands_write")   # 1.167.0 r2: an LDAP error on Demands groups never clears or denies other roles
# 1.134.0: admins (portal_admins / portal_admin_groups) and templates (the groups the Admin page saved on templates); 1.154.0: grants (Access tab AD group grants)
SECONDS, RETRY = 300, 60                           # read every 5 minutes; 60 s after a failure
# 1.133.0: a card is matched only by exact forms of two attributes (the director's cut: altSecurityIdentities and any
# other attribute are gone). No * or ? anywhere; {digits6} (six ASCII digits) is the only variable part.
CARD_ATTRIBUTES = {"userprincipalname": "userPrincipalName", "samaccountname": "sAMAccountName"}
# 1.133.0 (director): a CLOSED list - exactly these five forms, a site picks a subset; nothing user-defined. Each form names
# the EDIPI it carries (group 1); values are ASCII only (any other character: no match), compared in ASCII lower case.
CARD_FORMS = {
    ("userPrincipalName", "{edipi}@mil"): re.compile(r"([0-9]{10})@mil", re.ASCII),
    ("userPrincipalName", "{edipi}{digits6}@mil"): re.compile(r"([0-9]{10})[0-9]{6}@mil", re.ASCII),
    ("sAMAccountName", "{edipi}.ctr"): re.compile(r"([0-9]{10})\.ctr", re.ASCII),
    ("sAMAccountName", "{edipi}.civ"): re.compile(r"([0-9]{10})\.civ", re.ASCII),
    ("sAMAccountName", "{edipi}.mil"): re.compile(r"([0-9]{10})\.mil", re.ASCII),
}
ALL_FORMS = [{"attribute": a, "match": m} for a, m in CARD_FORMS]      # every form: what an account's values name
# 1.133.0 (release gate R1): nothing written = exactly 1.132.0's rule; the other four forms only when listed
DEFAULT_CARD_MATCHES = [{"attribute": "userPrincipalName", "match": "{edipi}@mil"}]
WILD_AFTER = re.compile(r"[*?]")
WILD_WHY = "would match other accounts of the same person or other people - list the exact suffixes"
FORMS_WHY = ("a card is matched by these forms only: userPrincipalName {edipi}@mil or {edipi}{digits6}@mil, sAMAccountName "
             "{edipi}.ctr, {edipi}.civ or {edipi}.mil")


def _form(attribute, pattern):
    """(canonical attribute, canonical match) of one of the five forms, or None"""
    a = CARD_ATTRIBUTES.get(str(attribute or "").strip().lower())
    key = (a, str(pattern or "").strip().lower())
    return key if key in CARD_FORMS else None


def card_rule_problem(attribute, pattern):
    """'' when a card rule is one of the five forms, else why not (the deploy and the portal refuse it alike)"""
    if WILD_AFTER.search(str(pattern or "")):
        return "a * or ? in a card rule " + WILD_WHY
    if _form(attribute, pattern) is None:
        return "%s / %s: %s" % (str(attribute or "")[:40], str(pattern or "")[:40], FORMS_WHY)
    return ""


def card_matches(entries, attribute="userPrincipalName", match="{edipi}@mil"):
    """Resolve the deployed list or the settings file from an older deployment -> [{attribute, match}] of the five forms."""
    if attribute != "userPrincipalName" or match != "{edipi}@mil":
        if entries is not None:
            raise ValueError("portal_ad_card_matches conflicts with portal_ad_card_attribute or portal_ad_card_match")
        entries = [{"attribute": attribute, "match": match}]
    if entries is None:
        entries = DEFAULT_CARD_MATCHES
    if not isinstance(entries, list):
        raise ValueError("portal_ad_card_matches must be a list")
    result = []
    for i, entry in enumerate(entries, 1):
        if not isinstance(entry, dict) or not isinstance(entry.get("attribute"), str) or not entry["attribute"].strip():
            raise ValueError("portal_ad_card_matches entry %d needs an attribute name" % i)
        pattern = entry.get("match")
        if not isinstance(pattern, str) or ("{edipi}" not in pattern and "{cn}" not in pattern):
            raise ValueError("portal_ad_card_matches entry %d needs {edipi} or {cn} to identify the person" % i)
        why = card_rule_problem(entry["attribute"], pattern)
        if why:
            raise ValueError("portal_ad_card_matches entry %d: %s" % (i, why))
        a, m = _form(entry["attribute"], pattern)
        result.append({"attribute": a, "match": m})
    return result


def edipi(cn):
    """The EDIPI at the end of a card's CN (LAST.FIRST.MI.1234567890) -> '1234567890', or '' when it has none (ASCII digits only)."""
    m = re.search(r"(?:^|\.)([0-9]{10})$", str(cn or "").strip(), re.ASCII)
    return m.group(1) if m else ""


# 1.133.0: LAST.FIRST then up to three more name parts (middle, a generation such as JR or III) and the 10-digit EDIPI
CARD_CN = re.compile(r"[A-Za-z][A-Za-z' -]*\.[A-Za-z][A-Za-z' -]*(?:\.[A-Za-z][A-Za-z' -]*){0,3}\.[0-9]{10}", re.ASCII)
BAD_CARD = "the card's name is not LAST.FIRST[.MIDDLE].EDIPI - no AD lookup"


def card_cn(cn):
    """Codex 1.133.0 #9: a card's CN has the shape LAST.FIRST[.MIDDLE].EDIPI - anything else (a bare number, another
    shape) gets no AD lookup"""
    return bool(CARD_CN.fullmatch(str(cn or "")))


def value_edipi(rule, value):
    """the EDIPI a value carries under one card rule, or '' (not that form, or not ASCII)"""
    v = str(value if value is not None else "")
    rx = CARD_FORMS.get(_form(rule["attribute"], rule["match"]) or ("", ""))
    if rx is None or not v.isascii():
        return ""
    m = rx.fullmatch(v.lower())
    return m.group(1) if m else ""


def entry_edipis(rules, attrs):
    """every EDIPI the account's values carry under the site's rules (an account with two is refused for both cards)"""
    out = set()
    for r in rules:
        v = attrs.get(r["attribute"])
        for x in (v if isinstance(v, list) else [v]):
            e = value_edipi(r, x)
            if e:
                out.add(e)
    return out


def _values(v):
    """an attribute's values as a list, without the empty ones"""
    return [x for x in (v if isinstance(v, list) else [v]) if x not in (None, "", b"")]


class _CardForm(object):
    def __init__(self, rule, e):
        self.rule, self.e = rule, e

    def fullmatch(self, value):
        return value_edipi(self.rule, value) == self.e or None


def card_key(cn, match="{edipi}@mil"):
    """the value a card's account holds under one form (lower case), '' when the card has no EDIPI or the form is unknown"""
    e = edipi(cn)
    if not e or not any(m == str(match or "").strip().lower() for _a, m in CARD_FORMS):
        return ""
    return str(match).strip().lower().replace("{edipi}", e)


def rule_value(cn, rule):
    """1.145.0: the value tried for one card rule for `cn` (e.g. '1234567890.ctr'), or '' when the card has no EDIPI."""
    e = edipi(cn)
    m = str((rule or {}).get("match") or "").strip()
    return m.replace("{edipi}", e) if (e and "{edipi}" in m) else ""


def card_pattern(cn, match="{edipi}@mil", attribute=None):
    """an object whose fullmatch(value) is true for exactly this card's value under that form (ASCII only); None when the
    card has no EDIPI or the form is not one of the five"""
    e = edipi(cn)
    forms = [k for k in CARD_FORMS if k[1] == str(match or "").strip().lower() and (attribute is None or k == _form(attribute, match))]
    if not e or not forms:
        return None
    return _CardForm({"attribute": forms[0][0], "match": forms[0][1]}, e)


def _guid(v):
    """objectGUID as compared: its GUID text form in lower-case hex, whatever form the library gave - the 16 bytes as AD
    stores them (the first three fields little-endian, Codex r4 new #5) or '{...}' text"""
    v = v[0] if isinstance(v, list) and v else v
    if isinstance(v, (bytes, bytearray)):
        return uuid.UUID(bytes_le=bytes(v)).hex if len(v) == 16 else ""
    t = str(v or "").strip().strip("{}").replace("-", "").lower()
    return t if re.fullmatch(r"[0-9a-f]{32}", t, re.ASCII) else ""


def _entry_guid(e):
    """objectGUID from a searchResEntry: prefer attributes (fakes and schema-aware ldap3), fall back to raw_attributes
    (schema-less ldap3 when 16 raw bytes happen to be valid UTF-8 and format_unicode decoded them to str)."""
    a = e.get("attributes") or {}
    g = _guid(a.get("objectGUID"))
    if g:
        return g
    raw = e.get("raw_attributes") or {}
    return _guid(raw.get("objectGUID"))


def _guid_filter(v):
    """Format a normalized objectGUID hex string as an RFC 4515 binary LDAP filter value (16 little-endian bytes)."""
    h = _guid(v)
    if not h:
        return ""
    return "".join("\\%02x" % b for b in uuid.UUID(hex=h).bytes_le)


_DN_ATTR = re.compile(r"^(?:[a-z][a-z0-9-]*|[0-9]+(?:\.[0-9]+)*)$", re.ASCII)
_DN_ESC = set(' "#+,;<=>\\')
_DN_HEX = re.compile(r"^[0-9a-fA-F]{2}$", re.ASCII)


def _dn_unescape_val(raw_val):
    """Unescape an RFC 4514 attribute value -> canonical tuple, or None when malformed."""
    i, n = 0, len(raw_val)
    while i < n and raw_val[i] == " ":
        i += 1
    if i < n and raw_val[i] == "#":
        tail = raw_val[i + 1:].rstrip(" ")
        if tail and len(tail) % 2 == 0 and re.fullmatch(r"[0-9a-fA-F]+", tail, re.ASCII):
            return ("#", tail.lower())
        return None
    chars, last = [], 0
    while i < n:
        ch = raw_val[i]
        if ch == "\\":
            if i + 1 >= n:
                return None
            if i + 2 < n and _DN_HEX.match(raw_val[i + 1:i + 3]):
                buf = bytearray()
                while i + 2 < n and raw_val[i] == "\\" and _DN_HEX.match(raw_val[i + 1:i + 3]):
                    buf.append(int(raw_val[i + 1:i + 3], 16))
                    i += 3
                try:
                    chars.append(buf.decode("utf-8"))
                except UnicodeDecodeError:
                    return None
                last = len(chars)
                continue
            nxt = raw_val[i + 1]
            if nxt not in _DN_ESC:
                return None
            chars.append(nxt)
            last = len(chars)
            i += 2
            continue
        if ch in ';"<>=':
            return None                               # RFC 4514: these must be escaped - a malformed DN matches nothing
        chars.append(ch)
        if ch != " ":
            last = len(chars)
        i += 1
    return ("s", "".join(chars[:last]).casefold())


def _dn_key(dn):
    """Strict RFC 4514 canonical DN key -> hashable tuple, or None when empty/malformed.
    Equates differing RFC 4514 escapings (e.g. '\\,' vs '\\2c') and case without ever conflating distinct RDNs."""
    if not isinstance(dn, str) or not dn.strip():
        return None
    rdns, cur_rdn, cur, i, n = [], [], [], 0, len(dn)
    while i < n:
        ch = dn[i]
        if ch == "\\":
            if i + 1 >= n:
                return None
            cur.append(dn[i:i + 2])
            i += 2
            continue
        if ch == "+":
            cur_rdn.append("".join(cur))
            cur = []
        elif ch == ",":
            cur_rdn.append("".join(cur))
            rdns.append(cur_rdn)
            cur_rdn, cur = [], []
        else:
            cur.append(ch)
        i += 1
    cur_rdn.append("".join(cur))
    rdns.append(cur_rdn)
    out = []
    for rdn in rdns:
        avas = []
        for ava in rdn:
            if "=" not in ava:
                return None
            attr, val = ava.split("=", 1)
            attr = attr.strip().casefold()
            if not _DN_ATTR.match(attr):
                return None
            norm_val = _dn_unescape_val(val)
            if norm_val is None:
                return None
            avas.append((attr, norm_val))
        if not avas:
            return None
        out.append(tuple(sorted(avas)))
    return ("dn", tuple(out))


def _dn_norm(dn):
    k = _dn_key(dn)
    return k if k is not None else ("raw", str(dn or "").casefold())


# LDAP URL with an optional server, a DN, and only empty search fields or the default base scope.
# ldaps:// too: a DC asked over LDAPS may name its own partitions that way. The URL is only recognised, never followed.
_PARTITION_URL = re.compile(
    r"ldaps?://(?:(?:[a-z0-9._~-]+|\[(?P<ipv6>[0-9a-f:.]+)\])(?::(?P<port>[0-9]+))?)?/"
    r"(?P<dn>(?:[a-z0-9._~!$&'()*+,;=:@-]|%[0-9a-f]{2})+)"
    r"(?:\?{1,4}|\?\?base\?{0,2})?", re.IGNORECASE | re.ASCII)


def _partition_reference(entry, partitions):
    urls = entry.get("uri")
    if not isinstance(urls, (list, tuple)) or not urls:
        return False
    for url in urls:
        if not isinstance(url, str):
            return False
        url = re.sub(r"\?\?(?:base|one|sub)$", "", url, flags=re.IGNORECASE)   # a scope alone (DCs add it); nothing else
        if "?" in url:                                  # any other query part: attributes, filter, extensions - refused
            return False
        match = _PARTITION_URL.fullmatch(url)
        if not match:
            return False
        try:
            if match["ipv6"]:
                ipaddress.IPv6Address(match["ipv6"])
            if match["port"] and int(match["port"]) > 65535:
                return False
            dn = unquote(match["dn"], errors="strict")
        except ValueError:
            return False
        if dn.casefold() not in partitions:
            return False
    return True


def _format_referral_url(url):
    """1.145.0: format one LDAP referral URI as 'host / DN' (no credentials, query params, or secrets)."""
    if not isinstance(url, str) or not url.strip():
        return "<invalid referral>"
    s = url.strip()
    if not re.match(r"(?i)^ldaps?://", s):
        return "<unparsed referral>"
    try:
        p = urlsplit(s)
        host = p.hostname or ""
        if ":" in host and not host.startswith("["):
            host = "[%s]" % host
        try:
            port = p.port
        except ValueError:
            port = None
        if host and port:
            host = "%s:%d" % (host, port)
        raw_dn = (p.path or "").lstrip("/")
        dn = unquote(raw_dn) if raw_dn else ""
    except ValueError:
        return "<unparsed referral>"
    host = re.sub(r"[\r\n\t]+", " ", host).strip()[:120]
    dn = re.sub(r"[\r\n\t]+", " ", dn).strip()[:180]
    if host and dn:
        return "%s / %s" % (host, dn)
    if host:
        return "%s / <no DN>" % host
    if dn:
        return "<no host> / %s" % dn
    return "<unparsed referral>"


def _unfollowed_referrals(response, partitions):
    """1.145.0: formatted 'host / DN' list for every searchResRef not in known `partitions` (no secrets)."""
    refs, seen = [], set()
    for e in (response or []):
        if e.get("type") != "searchResRef" or _partition_reference(e, partitions):
            continue
        urls = e.get("uri")
        if not isinstance(urls, (list, tuple)) or not urls:
            tok = "<empty referral>"
            if tok not in seen:
                seen.add(tok)
                refs.append(tok)
            continue
        for url in urls:
            if isinstance(url, str) and _partition_reference({"uri": [url]}, partitions):
                continue
            tok = _format_referral_url(url)
            if tok.casefold() not in seen:
                seen.add(tok.casefold())
                refs.append(tok)
    return refs


class ReferralError(LookupError):
    """1.145.0: strict LDAP search returned one or more referrals it does not follow (host + DN, no secrets)."""

    def __init__(self, base, referrals):
        self.base = str(base or "")
        self.referrals = list(referrals or [])
        shown = ", ".join(self.referrals[:5])
        if len(self.referrals) > 5:
            shown += " (+%d more)" % (len(self.referrals) - 5)
        msg = "the search returned a reference it does not follow - not complete"
        if self.base and shown:
            msg += " (base: %s; referral: %s)" % (self.base, shown)
        elif self.base:
            msg += " (base: %s)" % self.base
        elif shown:
            msg += " (referral: %s)" % shown
        LookupError.__init__(self, msg)


def normalize_bases(raw):
    """1.145.0: portal_ldap_base as a list of unique non-empty base DNs (order kept; accepts string, list, or JSON list)."""
    if raw is None or raw is False:
        return []
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return []
        if s.startswith("["):
            try:
                parsed = json.loads(s)
            except ValueError:
                parsed = None
            if isinstance(parsed, list):
                raw = parsed
            else:
                return [s]
        else:
            return [s]
    if not isinstance(raw, (list, tuple)):
        s = str(raw).strip()
        return [s] if s else []
    out, seen = [], set()
    for item in raw:
        s = str(item or "").strip()
        if s and s.casefold() not in seen:
            seen.add(s.casefold())
            out.append(s)
    return out


def _base_partitions(base, forest=""):
    if not base or not str(base).strip().casefold().startswith("dc="):
        return set()
    parts = {"dc=domaindnszones," + base.casefold()}
    if forest:
        parts.update(prefix + forest.casefold() for prefix in ("dc=forestdnszones,", "cn=configuration,"))
    return parts


def is_dn(name):
    return bool(re.match(r"(?i)^\s*cn=.+,.*dc=", str(name or "")))


def is_page_group_dn(name):
    key = _dn_key(name)
    return is_dn(name) or bool(key and len(key[1]) > 1)


def group_dn_in_bases(name, bases):
    dn = _dn_key(name)
    for base in normalize_bases(bases):
        key = _dn_key(base)
        if dn and key and dn[1][-len(key[1]):] == key[1]:
            return True
    return False


def base_of(domain):
    """corp.example.mil -> DC=corp,DC=example,DC=mil ('' for none)."""
    return ",".join("DC=" + p for p in str(domain or "").strip().strip(".").split(".") if p)


def account_name(name):
    """1.129.1: DOMAIN\\Group (as Windows writes it) -> Group: one domain (the portal reads one), so the NetBIOS part is dropped."""
    s = str(name or "").strip()
    return s.split("\\", 1)[1].strip() if "\\" in s and not is_dn(s) else s


def short_name(name):
    """A group as said on the page: its CN when it is a DN, its name without DOMAIN\\ when written so."""
    m = re.match(r"(?i)^\s*cn=((?:\\,|[^,])+)", str(name or ""))
    return m.group(1).replace("\\,", ",") if m else account_name(name)


class Reader(object):
    """One read of every group: read() -> {ok, error, at, server, groups: {role: [{name, dn, found, count, keys}]}}.
    opts: servers [{fqdn, address}], domain, base, user, password, ports {ldaps, ldap}, starttls, validate, ca_file,
    timeout, attribute or matches. opener (the tests): a callable (opts) -> (conn, server, error) in place of the real connection."""

    def __init__(self, opts, opener=None, match="{edipi}@mil"):
        self.o = opts
        self.opener = opener
        self.matches = card_matches(opts.get("matches"), opts.get("attribute", "userPrincipalName"), match)
        # 1.133.0 (Codex r4 #2): both attributes are always read, whatever subset of the forms the site enabled - an account
        # whose values name another EDIPI under ANY of the five forms is nobody's
        self.attributes = ["userPrincipalName", "sAMAccountName"]
        self.bind_lock = threading.Lock()
        self.hold_file = opts.get("hold_file")
        self.refused = self._load_hold()

    def _fingerprint(self, salt):
        return hashlib.pbkdf2_hmac("sha256", self.o["password"].encode("utf-8"), salt, 600000).hex()

    def _load_hold(self):
        if not self.hold_file or not self.o.get("password"):
            return False
        try:
            with open(self.hold_file, "r") as f:
                record = f.read().split()
            ok = record[:1] == ["ok"]
            salt, digest = record[1:] if ok else record
            if self._fingerprint(bytes.fromhex(salt)) == digest:
                return not ok
            os.unlink(self.hold_file)                       # a replacement password gets a new attempt
        except FileNotFoundError:
            pass
        except (ValueError, OSError):
            return True                                   # cannot verify a previous refusal
        return False

    def _save_hold(self, record):
        directory = os.path.dirname(self.hold_file) or "."
        f = tempfile.NamedTemporaryFile("w", dir=directory, delete=False)
        try:
            with f:
                f.write(record + "\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(f.name, self.hold_file)
        except OSError:
            with contextlib.suppress(OSError):
                os.unlink(f.name)
            raise
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def servers(self):
        """The DCs to ask: [{fqdn, address}] - the deploy's (portal_ldap_server, the inventory's DCs: {name, address}), else
        the domain's from DNS."""
        ip = re.compile(r"^[0-9.:]+$")
        s = []
        for x in self.o.get("servers") or []:
            if not isinstance(x, dict) or not (x.get("fqdn") or x.get("name") or x.get("address")):
                continue
            addr = str(x.get("address") or "").strip()       # the address given, if any (ansible_host)
            fqdn = str(x.get("fqdn") or x.get("name") or addr).strip()
            if "." not in fqdn and "." in addr and not ip.match(addr):
                fqdn = addr                                   # 1.122.2: dc01 at dc01.corp.example.mil - the full name is the address's
            s.append({"fqdn": fqdn, "address": addr})
        s = [x for x in s if "://" not in x["fqdn"] + x["address"]]        # ldap://host would be a bind in clear: a host only
        dom = str(self.o.get("domain") or "").strip().strip(".")
        for x in s:                                       # dc01 + corp.example.mil: the name its certificate carries
            if dom and "." not in x["fqdn"] and not ip.match(x["fqdn"]):
                x["fqdn"] = "%s.%s" % (x["fqdn"], dom)
            x["address"] = x["address"] or x["fqdn"]      # 1.122.2: no address given - the full name is dialed, never bare dc01
        if s or not self.o.get("domain"):
            return s
        try:                                              # the domain's DCs from DNS (the AD report's way too)
            import dns.resolver
            dom_name = self.o["domain"].strip(".")
            qnames = (("_gc._tcp." + dom_name, "_ldap._tcp.gc._msdcs." + dom_name, "_ldap._tcp.dc._msdcs." + dom_name)
                      if self.o.get("global_catalog") else ("_ldap._tcp.dc._msdcs." + dom_name,))
            for qn in qnames:
                try:
                    ans = dns.resolver.resolve(qn, "SRV", lifetime=float(self.o.get("timeout") or 5) * 2)
                    rows = [{"fqdn": str(a.target).rstrip("."), "address": str(a.target).rstrip(".")}
                            for a in sorted(ans, key=lambda a: (a.priority, -a.weight))]
                    if rows:
                        return rows
                except Exception:                         # noqa: BLE001
                    continue
            return []
        except Exception:                                 # noqa: BLE001 - no DC from DNS: said by read()
            return []

    def open(self, card=False):
        """Serialize every bind, including after a successful login. Searches use separate connections outside the lock."""
        with self.bind_lock:
            if self.refused:
                return None, "", "the bind was refused (invalidCredentials) - held until the LDAP login is refreshed"
            # A pending attempt uses the same fingerprint as a refusal, even across a restart.
            record = None
            try:
                if self.hold_file and self.o.get("password"):
                    salt = os.urandom(16)
                    record = "%s %s" % (salt.hex(), self._fingerprint(salt))
                    self._save_hold(record)
            except OSError:
                return None, "", "cannot record the bind attempt (data volume full or read-only) - no bind sent"
            c, server, err = self._open()
            if c is None and "invalidCredentials" in str(err):
                self.refused = True
            elif record:
                try:
                    if c is not None:
                        self._save_hold("ok " + record)
                    else:
                        os.unlink(self.hold_file)  # transient error, no refusal
                except OSError:
                    pass  # a restart will conservatively keep the hold
            return c, server, err

    def _open(self):
        if self.opener:
            return self.opener(self.o)
        if not self.o.get("user") or not self.o.get("password"):
            return None, "", "no LDAP login (the \"LDAP Bind Account\" credential on the portal deploy's template, portal_ldap_vars)"
        servers = self.servers()
        if not servers:
            return None, "", "no domain controller to ask (portal_ldap_server, the inventory's DCs or ad_reader_domain)"
        why = []
        ports = self.o.get("ports") or {}
        gc = bool(self.o.get("global_catalog"))
        ldaps_port = int(ports.get("gc_ldaps") or 3269) if gc else int(ports.get("ldaps") or 636)
        ldap_port = int(ports.get("gc_ldap") or 3268) if gc else int(ports.get("ldap") or 389)
        modes = (("ldaps", ldaps_port),) + ((("starttls", ldap_port),) if self.o.get("starttls") else ())
        for s in servers[:5]:
            fqdn = s.get("fqdn") or s.get("address")
            addr = s.get("address") or fqdn
            for how, port in modes:
                c, _ms, err = sl.connect(fqdn, addr, port, how, self.o["user"], self.o["password"], int(self.o.get("timeout") or 5),
                                         bool(self.o.get("validate", True)), self.o.get("ca_file") or None)
                if c is not None:
                    return c, "%s:%s" % (fqdn, port), ""
                why.append("%s:%s %s" % (fqdn, port, self.scrub(err)))
                if str(err).startswith("the bind was refused") and "invalidCredentials" in str(err):
                    return None, "", "; ".join(why) + " (invalidCredentials)"   # not tried on the next DC (the account would lock)
        return None, "", "; ".join(why)

    def scrub(self, text):
        """What a DC or a library said, without the password in it, should it ever echo it (any password of 2 or more)."""
        t = str(text or "")
        pw = str(self.o.get("password") or "")
        return t.replace(pw, "***") if len(pw) >= 2 else t

    def search(self, c, base, flt, attrs, scope="sub", missing_ok=False, strict=False, partitions=()):
        """Every page; any result but success (and noSuchObject where missing_ok: a group DN that is not there) fails the
        whole read - never a part of the members taken for all of them. strict (a card's lookup, Codex 1.133.0 #6): a page
        without the paging control fails too - only the last page's empty cookie says the search is complete."""
        sc = {"sub": ldap3.SUBTREE if ldap3 else "sub", "base": ldap3.BASE if ldap3 else "base"}[scope]
        out, cookie = [], None
        while True:
            kw = {} if scope == "base" else {"paged_size": 500, "paged_cookie": cookie}
            c.search(base, flt, sc, attributes=attrs, **kw)
            page = [e for e in (c.response or []) if e.get("type") == "searchResEntry"]
            if strict:
                bad_refs = _unfollowed_referrals(c.response, partitions)
                if bad_refs:
                    raise ReferralError(base, bad_refs)
            res = c.result or {}
            code = res.get("result")
            if code == 32 and missing_ok:
                return []
            if code != 0:
                err = LookupError(("%s %s" % (res.get("description") or "search failed (%s)" % code, res.get("message") or "")).strip())
                err.base = str(base or "")
                raise err
            out += page
            raw = (res.get("controls") or {}).get("1.2.840.113556.1.4.319")
            if strict and scope != "base" and not (isinstance(raw, dict) and isinstance(raw.get("value"), dict) and "cookie" in raw["value"]):
                err = LookupError("the paged search ended without its end marker - not complete")
                err.base = str(base or "")
                raise err
            ctl = (raw or {}).get("value") or {} if isinstance(raw, dict) else {}
            cookie = ctl.get("cookie") if isinstance(ctl, dict) else None
            if scope == "base" or not cookie:
                return out

    def _default_bases(self, c):
        b = base_of(self.o.get("domain"))
        if b:
            return [b]
        first = (self.servers() or [{}])[0].get("fqdn") or ""
        if "." in first and not re.match(r"^[0-9.:]+$", first):
            b = base_of(first.split(".", 1)[1])           # the first DC's domain: the same base whichever DC answers
            return [b] if b else []
        r = self.search(c, "", "(objectClass=*)", ["defaultNamingContext"], "base")
        v = ((r[0].get("attributes") or {}).get("defaultNamingContext") if r else "") or ""
        b = (v[0] if isinstance(v, list) and v else str(v or "")).strip()
        return [b] if b else []

    def configured_user_bases(self):
        """1.145.0: explicitly configured user/card-lookup base DNs (portal_ldap_user_base only; never narrowed by
        legacy portal_ldap_base so domain-wide duplicate-account checks stay intact on upgrade)."""
        return normalize_bases(self.o.get("user_base"))

    def configured_group_bases(self):
        """1.145.0: configured group-lookup base DNs (portal_ldap_group_base, falling back to legacy portal_ldap_base)."""
        return normalize_bases(self.o.get("group_base")) or normalize_bases(self.o.get("base"))

    def legacy_base_only(self):
        """1.145.0: True when only legacy portal_ldap_base is set (neither portal_ldap_user_base nor
        portal_ldap_group_base is set)."""
        return (bool(normalize_bases(self.o.get("base")))
                and not normalize_bases(self.o.get("user_base"))
                and not normalize_bases(self.o.get("group_base")))

    def user_bases(self, c):
        """1.145.0: effective base DNs for card lookups (portal_ldap_user_base -> domain root)."""
        cfg = self.configured_user_bases()
        return cfg if cfg else self._default_bases(c)

    def group_bases(self, c):
        """1.145.0: list of base DNs for group lookups (portal_ldap_group_base -> portal_ldap_base -> domain root)."""
        cfg = self.configured_group_bases()
        return cfg if cfg else self._default_bases(c)

    def member_bases(self, c):
        """1.145.0: effective base DNs for group membership searches.
        When only legacy portal_ldap_base is set (no portal_ldap_user_base / portal_ldap_group_base), keep membership
        scoped strictly to that legacy base (never widen to domain root on upgrade). Otherwise use user_bases(c)."""
        if self.legacy_base_only():
            return normalize_bases(self.o.get("base"))
        return self.user_bases(c) or self.group_bases(c)

    def bases(self, c):
        """1.145.0: list of base DNs for group reads (portal_ldap_group_base, else portal_ldap_base, else domain root)."""
        return self.group_bases(c)

    def base(self, c):
        bs = self.group_bases(c)
        return bs[0] if bs else ""

    def roots(self, c):
        """Read both naming contexts from the same DC. Only the account domain has a configured fallback."""
        attrs = ["defaultNamingContext", "rootDomainNamingContext"]
        try:
            rows = self.search(c, "", "(objectClass=*)", attrs, "base")
            values = (rows[0].get("attributes") or {}) if rows else {}
        except Exception:                                 # noqa: BLE001
            values = {}

        def context(name):
            v = values.get(name)
            v = v[0] if isinstance(v, list) and v else v
            if isinstance(v, (bytes, bytearray)):
                try:
                    v = v.decode("utf-8")
                except UnicodeDecodeError:
                    return ""
            return v.strip() if isinstance(v, str) else ""

        domain = context("defaultNamingContext") or base_of(str(self.o.get("domain") or "").strip())
        return domain, context("rootDomainNamingContext")

    def group_lookup(self, c, base, name, *, page=False):
        """-> (dn, guid, why): resolve one AD group by objectGUID, DN, or CN/sAMAccountName."""
        g_hex = _guid(name)
        if g_hex:
            flt = "(&(objectCategory=group)(objectGUID=%s))" % _guid_filter(g_hex)
            hits = {}
            for b in normalize_bases(base):
                r = self.search(c, b, flt, ["distinguishedName", "objectGUID"])
                for e in r:
                    dn = str(e.get("dn") or "").strip()
                    eg = _entry_guid(e)
                    if dn and eg == g_hex:
                        hits[dn.casefold()] = (dn, eg)
            if len(hits) > 1:
                return "", "", "%d groups matched this objectGUID" % len(hits)
            if hits:
                dn, eg = next(iter(hits.values()))
                return dn, eg, ""
            return "", "", "not found in AD"
        if is_dn(name) or (page and is_page_group_dn(name)):
            r = self.search(c, name.strip(), "(objectClass=group)", ["distinguishedName", "objectGUID"], "base", missing_ok=True)
            if not r:
                return "", "", "not found in AD"
            dn = str(r[0].get("dn") or name).strip()
            return dn, _entry_guid(r[0]), ""
        n = escape_filter_chars(account_name(name))
        flt = "(&(objectCategory=group)(|(cn=%s)(sAMAccountName=%s)))" % (n, n)
        hits = {}
        for b in normalize_bases(base):
            r = self.search(c, b, flt, ["distinguishedName", "objectGUID"])
            for e in r:
                dn = str(e.get("dn") or "").strip()
                if dn:
                    eg = _entry_guid(e)
                    hits[dn.casefold()] = (dn, eg)
        if len(hits) > 1:
            return "", "", "%d groups have this name - give its DN" % len(hits)       # never one of them by chance
        if hits:
            dn, eg = next(iter(hits.values()))
            return dn, eg, ""
        return "", "", "not found in AD"

    def group_dn(self, c, base, name):
        """-> (dn, why): the group's DN, or '' and why not (not found; two or more of that name: give its DN)."""
        dn, _g_guid, why = self.group_lookup(c, base, name)
        return dn, why

    def _verify_group_dn_guid(self, c, dn, expected_guid):
        """Re-read `dn` at base scope on the same LDAP connection and confirm it still has `expected_guid`."""
        g_hex = _guid(expected_guid)
        if not dn or not g_hex:
            return False
        rows = self.search(c, dn, "(objectClass=group)", ["distinguishedName", "objectGUID"], "base", missing_ok=True)
        if len(rows) != 1:
            return False
        row_dn = str(rows[0].get("dn") or "").strip()
        row_guid = _entry_guid(rows[0])
        return bool(row_guid and row_guid == g_hex and (not row_dn or _dn_norm(row_dn) == _dn_norm(dn)))

    def members(self, c, base, dn, forest=""):
        """The enabled users in the group, nested groups too with values kept under the attribute they came from.
        1.145.0: `base` may be a single DN or a list of base DNs; each base is searched strictly (referral-free subtree)
        and merged."""
        flt = "(&(objectCategory=person)(objectClass=user)(memberOf:%s:=%s)(!(userAccountControl:%s:=%d)))" % (
            IN_CHAIN, escape_filter_chars(dn), BIT_AND, DISABLED)
        out, seen = [], set()
        attrs = list(dict.fromkeys(self.attributes + ["userAccountControl", "objectGUID"]))
        bases = normalize_bases(base) or ([""] if isinstance(base, str) else [])
        for b in bases:
            partitions = _base_partitions(b, forest)
            if getattr(self.search, "__func__", None) is Reader.search:
                rows = self.search(c, b, flt, attrs, strict=True, partitions=partitions)
            else:
                try:
                    rows = self.search(c, b, flt, attrs, strict=True, partitions=partitions)
                except TypeError:
                    rows = self.search(c, b, flt, attrs)
            for e in rows:
                a = e.get("attributes") or {}
                uac = a.get("userAccountControl")
                uac = uac[0] if isinstance(uac, list) and uac else uac
                try:
                    if uac in (None, "") or int(uac) & DISABLED:
                        continue                              # disabled - or not said: never a member, whatever the DC's filter did
                except (TypeError, ValueError):
                    continue
                member = {"dn": str(e.get("dn") or ""), "guid": _entry_guid(e)}    # which account it is: DN and objectGUID
                for attr in self.attributes:
                    v = a.get(attr)
                    vals = [str(x) for x in (v if isinstance(v, list) else [v]) if x not in (None, "")]
                    if vals:
                        member[attr] = vals
                if len(bases) > 1 and member["dn"]:
                    mdn = _dn_norm(member["dn"])
                    mkey = (mdn, member["guid"]) if member["guid"] else (mdn,)
                    if mkey in seen:
                        continue
                    seen.add(mkey)
                out.append(member)              # Codex #21: every enabled member counts; one with no card value just matches no card
        return out

    def accounts(self, c, base, cn, forest=""):
        """1.133.0 / 1.145.0: the candidate accounts of a card, across one base DN or a list of base DNs ->
        {(dn, guid): {"dn", "attr", "enabled", "full", "edipis", "guid", "base"}}.
        The filter takes the site's forms; userPrincipalName AND sAMAccountName are read for every entry, whatever forms the
        site enabled (Codex r4 #2). edipis: every EDIPI its values name under ANY of the five forms (two: refused for both
        cards). attr: the site's form that matched this card, None when none did. A candidate is every entry whose values
        name this card under the site's forms, and every entry not fully read - an attribute the filter could have matched
        on, or its sAMAccountName (every AD account has one), missing: it may be this card's (Codex r4 #4). A fully read
        entry that does not name this card (the 16-digit filter's neighbour: 1234567890.adm@mil) is not one.
        enabled: True (userAccountControl read, ACCOUNTDISABLE not set), None (not known)."""
        e_ = edipi(cn)
        rules = [r for r in self.matches if _form(r["attribute"], r["match"])]
        bases = normalize_bases(base)
        if not rules or not bases or not e_:
            return {}
        terms = []
        for r in rules:
            key = r["match"].replace("{edipi}", e_).replace("{digits6}", "*")
            terms.append("(%s=%s)" % (r["attribute"], "*".join(escape_filter_chars(p) for p in key.split("*"))))
        attrs = ["userPrincipalName", "sAMAccountName", "userAccountControl", "objectGUID"]
        flt = "(&(objectCategory=person)(objectClass=user)(!(userAccountControl:%s:=%d))(|%s))" % (BIT_AND, DISABLED, "".join(terms))
        out = {}
        n = 0
        for b in bases:
            partitions = _base_partitions(b, forest)
            for e in self.search(c, b, flt, attrs, strict=True, partitions=partitions):
                a = e.get("attributes") or {}
                uac = a.get("userAccountControl")
                uac = uac[0] if isinstance(uac, list) and uac else uac
                try:
                    enabled = None if uac in (None, "") else not (int(uac) & DISABLED)
                except (TypeError, ValueError):
                    enabled = None
                if enabled is False:
                    continue                                  # disabled: not an account of the card (the DC's filter said so too)
                matched_rules = [(r["attribute"], r["match"]) for r in rules
                                 if any(value_edipi(r, x) == e_ for x in _values(a.get(r["attribute"])))]
                attr = matched_rules[0][0] if matched_rules else None
                # Codex 1.133.0 #1: fully read only with BOTH attributes returned (every AD account has a sAMAccountName); an
                # account not fully read is a candidate, and as the only one it grants nothing (its state is not known)
                missing_attrs = [x for x in ("userPrincipalName", "sAMAccountName") if not _values(a.get(x))]
                full = not missing_attrs
                if attr is None and full:
                    continue                                  # fully read and not this card's (the broad 16-digit filter's neighbour)
                dn = str(e.get("dn") or "") or "<no dn %d>" % n
                guid = _entry_guid(e)
                # Codex 1.133.0 #5: one entry per (DN, objectGUID) - the same DN seen with two GUIDs is two accounts (ambiguous)
                key = (_dn_norm(dn), guid or "<no guid %d>" % n)
                n += 1
                row = {"dn": dn, "attr": attr, "matched_rules": matched_rules, "missing_attrs": missing_attrs,
                       "enabled": enabled, "full": full, "edipis": entry_edipis(ALL_FORMS, a), "guid": guid, "base": b}
                old = out.get(key)
                if old is not None:                           # Codex r2: the same account twice - any doubt in either row stays
                    row = {"dn": old["dn"], "attr": old["attr"] if old["attr"] == attr else None,
                           "matched_rules": [m for m in old.get("matched_rules", ()) if m in matched_rules],
                           "missing_attrs": sorted(set(old.get("missing_attrs", ())) | set(missing_attrs)),
                           "enabled": True if (old["enabled"] is True and enabled is True) else (False if False in (old["enabled"], enabled) else None),
                           "full": bool(old["full"] and full), "edipis": old["edipis"] | row["edipis"], "guid": guid,
                           "base": old.get("base") or b}
                out[key] = row
        return out

    def read(self, groups):
        """groups: {role: [name or DN]} -> the read (see the class)."""
        at = time.time()
        roles = (*ROLES, *(r for r in groups if r.startswith("page_")))
        want = dict((r, [str(g).strip() for g in groups.get(r) or [] if str(g).strip()]) for r in roles)
        res = {"ok": False, "error": "", "at": at, "server": "", "groups": dict((r, []) for r in roles), "role_errors": {}}
        if not any(want.values()):
            res["ok"] = True
            return res
        if not self.opener and not (self.o.get("user") and self.o.get("password")):
            res["error"] = "no LDAP login (the \"LDAP Bind Account\" credential on the portal deploy's template, portal_ldap_vars)"
            return res
        if ldap3 is None and not self.opener:
            res["error"] = "the ldap3 Python library is not here"
            return res
        c, server, err = self.open()
        if c is None:
            res["error"] = err or "AD did not answer"
            return res
        res["server"] = server
        try:
            bases = self.group_bases(c)
            if not bases:
                raise LookupError("no base DN (portal_ldap_group_base, portal_ldap_base, or the domain's name)")
            member_bases = self.member_bases(c)
            user_bases = self.user_bases(c) or bases
            res["group_bases"] = list(bases)
            res["user_bases"] = list(user_bases)
            res["member_bases"] = list(member_bases)
            forest = self.roots(c)[1] if any(b.casefold().startswith("dc=") for b in bases + member_bases) else ""
            seen = {}
            legacy_error = ""
            for role in roles:
                page_role = role in ISOLATED_ROLES or role.startswith("page_")
                if legacy_error and not page_role:
                    continue
                try:
                    role_rows = []
                    for name in want[role]:
                        if page_role and is_page_group_dn(name) and not group_dn_in_bases(name, bases):
                            role_rows.append({"setting": name, "name": short_name(name), "dn": "", "guid": "",
                                              "found": False, "why": "outside AD group base", "at": at, "keys": [], "count": 0})
                            continue
                        if name not in seen:
                            dn, g_guid, why = self.group_lookup(c, bases, name, page=page_role)
                            req_guid = _guid(name)
                            eff_guid = g_guid or req_guid
                            if dn and req_guid and g_guid != req_guid:
                                dn, why = "", "group objectGUID mismatch"
                            keys = self.members(c, member_bases, dn, forest=forest) if dn else []
                            if dn and eff_guid and not self._verify_group_dn_guid(c, dn, eff_guid):
                                dn, keys, why = "", [], "group DN changed or reassigned during member lookup"
                            seen[name] = {"setting": name, "name": short_name(name), "dn": dn, "guid": eff_guid,
                                          "found": bool(dn), "why": why, "at": at, "keys": keys}
                            seen[name]["count"] = len(seen[name]["keys"])
                        found = seen[name]
                        if page_role and found["dn"] and not group_dn_in_bases(found["dn"], bases):
                            found = dict(found, dn="", found=False, why="outside AD group base", keys=[], count=0)
                        role_rows.append(found)
                    res["groups"][role] = role_rows
                except Exception as role_exc:  # noqa: BLE001
                    role_err = "LDAP: " + sl.short_err(self.scrub(getattr(role_exc, "message", "") or role_exc))
                    if not page_role:
                        if not any(want[r] for r in roles if r.startswith("page_") or r in ISOLATED_ROLES):
                            raise
                        legacy_error = role_err
                        for r in ROLES:
                            if r not in ISOLATED_ROLES:
                                res["groups"][r] = []
                                res["role_errors"][r] = role_err
                    res["role_errors"][role] = role_err
                    res["groups"][role] = [
                        {"setting": n, "name": short_name(n), "dn": "", "guid": _guid(n),
                         "found": False, "why": role_err, "at": at, "keys": [], "count": 0}
                        for n in want[role]
                    ]
            if self.o.get("suggest_groups"):
                # 1.134.0: the Admin page's group names to pick from - optional, never costs the membership read
                try:
                    sug = set()
                    for b in bases:
                        rows = self.search(c, b, "(objectCategory=group)", ["sAMAccountName"])
                        sug.update(e["dn"] for e in rows if isinstance(e, dict) and isinstance(e.get("dn"), str) and e["dn"])
                    res["suggestions"] = sorted(sug, key=str.casefold)
                except Exception:                 # noqa: BLE001
                    res["suggestions"] = []
            res["ok"] = True
        except Exception as e:                            # noqa: BLE001 - whatever it was: not read, said
            res["error"] = "LDAP: " + sl.short_err(self.scrub(getattr(e, "message", "") or e))
            res["groups"] = dict((r, []) for r in roles)
        finally:
            try:
                c.unbind()
            except Exception:                             # noqa: BLE001
                pass
        return res


class Groups(object):
    """The kept read and its thread. has(role, cn): the card's person is a member of one of the role's groups in the
    last good read - False when there is none (not read yet, AD down: the named lists only). status(): for the page."""

    def __init__(self, groups, opts, match="{edipi}@mil", seconds=SECONDS, opener=None, on_change=None):
        groups = groups or {}
        roles = (*ROLES, *(r for r in groups if r.startswith("page_")))
        self.want = {r: [str(g).strip() for g in groups.get(r) or [] if str(g).strip()] for r in roles}
        self.reader = Reader(opts, opener, match)
        self.seconds = max(60, int(seconds or SECONDS))
        self.on_card_refused = None
        self.on_change = on_change
        self.lock = threading.Lock()
        self.last = None                                  # the last read (good or not)
        self._grant_groups = {}                           # 1.154.0: per-group grant refreshes with their own freshness
        self._grant_floor = {}                            # 1.154.0: newest refresh START time seen per grant group GUID
        self._grant_failed_at = {}                        # 1.154.0: newest failed per-group read START time per GUID
        self._full_fail_at = 0.0                          # 1.154.0: newest failed full refresh START time
        self.next_at = 0.0                                # the next read, wall clock (said on the page)
        self.next_mono = 0.0                              # the same on the monotonic clock: what the reader waits by (R10)
        self.thread = None
        self.stop = threading.Event()
        # Codex 1.133.0 r2: one card's decision at a time - its lookup and the group read it is decided on, in one block
        self._cn_locks = [threading.RLock() for _ in range(64)]

    def configured(self, role=None):
        return bool(self.want.get(role)) if role else any(self.want.values())

    def held(self):
        return bool(self.__dict__.get("_held") or self.reader.refused)

    def refresh(self):
        with self.lock:
            if self.held():
                return self.last                          # a refused login: no bind at all until the LDAP login is refreshed
            want = dict((k, list(v)) for k, v in self.want.items())
        t0 = time.monotonic()                             # the gate on b22d1f77: the next read counts from this read's START
        r = self.reader.read(want)
        refused = not r["ok"] and ("invalidCredentials" in str(r.get("error")) or self.reader.refused)
        if refused:
            r["error"] += " - not tried again until the LDAP login is refreshed (the account would lock out)"
        with self.lock:
            before = self.last
            self.__dict__.setdefault("_accts", {}).clear()      # 1.133.0: every group read drops the card lookups
            self.__dict__.setdefault("_acct_diag", {}).clear()  # 1.145.0: drop cached per-card diagnostics too
            if self.__dict__.get("_held"):
                # Codex r4 #7: a refused login (a card lookup's, while this read was under way) holds until the
                # login is refreshed - a read that was already bound never lifts it, nor sets a next read
                return self.last
            r_at = float(r.get("at") or 0.0)
            gg = self.__dict__.setdefault("_grant_groups", {})
            gfloor = self.__dict__.setdefault("_grant_floor", {})
            if refused:
                self.last = r
                self._held = True
                gg.clear()
                self._full_fail_at = max(float(self.__dict__.get("_full_fail_at") or 0.0), r_at)
            else:
                if self.last is None or r_at >= float(self.last.get("at") or 0.0):
                    self.last = r
                if r["ok"]:
                    # Full refresh succeeded: immediately delete any older/equal per-group cached membership
                    # so removals cannot linger in _grant_groups and revive after a subsequent failed refresh.
                    seen_guids = set()
                    for g in (r.get("groups") or {}).get("grants") or []:
                        if isinstance(g, dict):
                            g_guid = _guid(g.get("guid"))
                            if g_guid:
                                seen_guids.add(g_guid)
                                gfloor[g_guid] = max(float(gfloor.get(g_guid) or 0.0), r_at)
                                prev = gg.get(g_guid)
                                if prev is not None and float(prev.get("at") or 0.0) <= r_at:
                                    gg.pop(g_guid, None)
                    want_guids = {_guid(x) for x in (want.get("grants") or ()) if _guid(x)} | seen_guids
                    for k in [k for k, v in gg.items() if k not in want_guids and float(v.get("at") or 0.0) <= r_at]:
                        gg.pop(k, None)
                        gfloor[k] = max(float(gfloor.get(k) or 0.0), r_at)
                else:
                    # Failed full refresh makes all affected roles 'unknown' (= no grant-derived access)
                    # and never revives or extends older cached memberships.
                    self._full_fail_at = max(float(self.__dict__.get("_full_fail_at") or 0.0), r_at)
                    for k in [k for k, v in gg.items() if float(v.get("at") or 0.0) <= r_at]:
                        gg.pop(k, None)
                    for g_ref in (want.get("grants") or ()):
                        g_guid = _guid(g_ref)
                        if g_guid:
                            gfloor[g_guid] = max(float(gfloor.get(g_guid) or 0.0), r_at)
            wait = self.seconds if r["ok"] else 10 ** 9 if self.__dict__.get("_held") else RETRY
            self.next_at = r["at"] + wait
            self.next_mono = t0 + wait                    # (as 1.132.0's r["at"] + wait): a slow read never delays the next one
        if self.on_change and (before is None or before["ok"] != r["ok"]
                               or (not r["ok"] and before.get("error") != r["error"])
                               or (before.get("role_errors") or {}) != (r.get("role_errors") or {})):
            self.on_change(r)
        return r

    @contextlib.contextmanager
    def pinned(self):
        """1.134.0: one decision, one group read - every has / group_matches in this thread inside the block uses the read
        taken at its start, even when a refresh lands meanwhile (a nested block keeps the outer one's)"""
        pin = self.__dict__.setdefault("_pin", _thread_local())
        if getattr(pin, "depth", 0):
            pin.depth += 1
            try:
                yield pin.r
            finally:
                pin.depth -= 1
            return
        with self.lock:
            pin.r = self.last
            pin.gg = dict(self.__dict__.get("_grant_groups") or {})
            pin.failed_at = dict(self.__dict__.get("_grant_failed_at") or {})
            pin.full_fail_at = float(self.__dict__.get("_full_fail_at") or 0.0)
        pin.depth = 1
        try:
            yield pin.r
        finally:
            pin.depth, pin.r, pin.gg, pin.failed_at, pin.full_fail_at = 0, None, None, None, 0.0

    def current(self):
        """the group read a check uses: the pinned one inside pinned(), else the last (caller holds self.lock)"""
        pin = self.__dict__.get("_pin")
        if pin is not None and getattr(pin, "depth", 0):
            return pin.r
        return self.last

    def current_grant_groups(self):
        """Per-group grant refreshes snapshot for the current decision (caller holds self.lock)."""
        pin = self.__dict__.get("_pin")
        if pin is not None and getattr(pin, "depth", 0):
            return dict(getattr(pin, "gg", None) or {})
        return dict(self.__dict__.get("_grant_groups") or {})

    def current_grant_failures(self):
        """Snapshot of (per_group_failed_at, full_fail_at) for the current decision (caller holds self.lock)."""
        pin = self.__dict__.get("_pin")
        if pin is not None and getattr(pin, "depth", 0):
            return dict(getattr(pin, "failed_at", None) or {}), float(getattr(pin, "full_fail_at", 0.0) or 0.0)
        return dict(self.__dict__.get("_grant_failed_at") or {}), float(self.__dict__.get("_full_fail_at") or 0.0)

    def start(self):
        if (not self.configured() and not self.reader.o.get("suggest_groups")) or self.thread is not None:
            return

        def run():
            while not self.stop.is_set():
                if time.monotonic() < self.next_mono:
                    # Codex r3 #7: a hold set meanwhile (a card lookup's refused login) is honoured - never a bind before it;
                    # R10: waited by the monotonic clock (a wall clock set back never delays the next read)
                    self.stop.wait(min(60.0, max(1.0, self.next_mono - time.monotonic())))
                    continue
                try:
                    self.refresh()
                except Exception as e:                    # noqa: BLE001 - never kills the thread: said as not read
                    with self.lock:
                        if self.__dict__.get("_held"):
                            continue                      # the hold stands (Codex r4 #7)
                        err_at = time.time()
                        self.last = {"ok": False, "error": "LDAP: " + sl.short_err(self.reader.scrub(getattr(e, "message", "") or e)), "at": err_at, "server": "",
                                     "groups": dict((r, []) for r in ROLES)}
                        self._full_fail_at = max(float(self.__dict__.get("_full_fail_at") or 0.0), err_at)
                        gg = self.__dict__.setdefault("_grant_groups", {})
                        for k in [k for k, v in gg.items() if float(v.get("at") or 0.0) <= err_at]:
                            gg.pop(k, None)
                        self.next_at = err_at + RETRY
                        self.next_mono = time.monotonic() + RETRY
                self.stop.wait(max(5.0, self.next_mono - time.monotonic()))
        self.thread = threading.Thread(target=run, name="ad-groups", daemon=True)
        self.thread.start()

    def fresh(self, r, now=None):
        """A good read still good: at most the interval and two retries old (a refresh that hangs keeps nobody in)."""
        age = (now or time.time()) - r["at"] if r else 0
        return bool(r and r.get("ok")) and -RETRY <= age <= self.seconds + 2 * RETRY    # the clock set back: no read either

    def _entry_fresh(self, entry, now=None):
        """A single-group grant refresh entry is fresh strictly on its own timestamp."""
        if not isinstance(entry, dict) or entry.get("at") is None:
            return False
        age = (time.time() if now is None else now) - entry["at"]
        return -RETRY <= age <= self.seconds + 2 * RETRY

    def _put_grant_group_locked(self, entry):
        """Store one grant-group membership entry keyed strictly by objectGUID.
        Only replaces an existing entry with a strictly older refresh START time;
        removal or failure by a newer read always wins. Caller holds self.lock."""
        if not isinstance(entry, dict):
            return False
        g_guid = _guid(entry.get("guid"))
        if not g_guid:
            return False
        start_at = entry.get("at")
        if start_at is None:
            return False
        start_at = float(start_at)
        if float(self.__dict__.get("_full_fail_at") or 0.0) >= start_at:
            return False
        gfloor = self.__dict__.setdefault("_grant_floor", {})
        if float(gfloor.get(g_guid) or 0.0) >= start_at:
            return False
        gg = self.__dict__.setdefault("_grant_groups", {})
        prev = gg.get(g_guid)
        if prev is not None and float(prev.get("at") or 0.0) >= start_at:
            return False
        if self.last and self.last.get("ok") and float(self.last.get("at") or 0.0) >= start_at:
            for lg in (self.last.get("groups") or {}).get("grants") or []:
                if isinstance(lg, dict) and _guid(lg.get("guid")) == g_guid:
                    return False
        clean_keys = []
        seen_m = set()
        for m in (entry.get("keys") or ()):
            if not isinstance(m, dict):
                continue
            mguid = _guid(m.get("guid") or m.get("objectGUID"))
            if not mguid or mguid in seen_m:
                continue
            seen_m.add(mguid)
            cm = dict(m)
            cm["guid"] = mguid
            clean_keys.append(cm)
        gfloor[g_guid] = start_at
        gg[g_guid] = {
            "setting": g_guid,
            "guid": g_guid,
            "name": str(entry.get("name") or short_name(entry.get("dn") or g_guid)),
            "dn": str(entry.get("dn") or ""),
            "found": bool(entry.get("found")),
            "why": str(entry.get("why") or ""),
            "keys": clean_keys,
            "count": len(clean_keys),
            "at": start_at,
        }
        return True

    def _fresh_grant_entries_locked(self, r, gg, names=None, now=None, failed_at=None, full_fail_at=None):
        """Merge fresh grant-group entries from the full read `r` and per-group refreshes `gg`,
        keyed strictly by objectGUID; strictly newer refresh START time wins.
        Entries older than or equal to any failed full or per-group read are treated as 'unknown' (excluded).
        Caller holds self.lock. Returns [(entry, entry_at), ...]."""
        if failed_at is None or full_fail_at is None:
            cur_failed, cur_full_fail = self.current_grant_failures()
            if failed_at is None:
                failed_at = cur_failed
            if full_fail_at is None:
                full_fail_at = cur_full_fail
        ffail = float(full_fail_at or 0.0)
        by_guid = {}
        if self.fresh(r, now=now):
            r_at = float(r["at"])
            for g in (r.get("groups") or {}).get("grants") or []:
                if not isinstance(g, dict):
                    continue
                g_guid = _guid(g.get("guid"))
                if not g_guid:
                    continue
                g_at = float(g["at"]) if g.get("at") is not None else r_at
                if g_at <= ffail or g_at <= float((failed_at or {}).get(g_guid) or 0.0):
                    continue
                prev = by_guid.get(g_guid)
                if prev is None or g_at > prev[1]:
                    by_guid[g_guid] = (g, g_at)
        for g in (gg or {}).values():
            if not self._entry_fresh(g, now=now):
                continue
            g_guid = _guid(g.get("guid"))
            if not g_guid:
                continue
            g_at = float(g["at"])
            if g_at <= ffail or g_at <= float((failed_at or {}).get(g_guid) or 0.0):
                continue
            prev = by_guid.get(g_guid)
            if prev is None or g_at > prev[1]:
                by_guid[g_guid] = (g, g_at)
        want_guids = {_guid(x) for x in names if _guid(x)} if names is not None else None
        out = []
        for g_guid, (g, g_at) in by_guid.items():
            if want_guids is not None and g_guid not in want_guids:
                continue
            out.append((g, g_at))
        return out

    def fresh_grant_groups(self, now=None):
        """Return currently fresh grant-group entries (never marking baseline roles fresh)."""
        with self.lock:
            if self.held():
                return []
            r = self.current()
            gg = self.current_grant_groups()
            return [g for g, _at in self._fresh_grant_entries_locked(r, gg, now=now)]

    def has(self, role, cn, names=None):
        return next(self.group_matches(role, cn, names), None) is not None

    def cn_lock(self, cn):
        return self._cn_locks[hash(str(cn)) % len(self._cn_locks)]

    def group_matches(self, role, cn, names=None):
        """Yield each of the role's groups the card's one AD account is a member of (its name) and the attribute that matched.
        Codex 1.133.0 r2: under the card's lock - the lookup (or a cached answer made after the current group read began),
        then the group read taken ONCE, after it; a group read that began after the answer was made: nothing counts."""
        if not isinstance(cn, str) or not self.want.get(role):
            return
        if role == "grants":
            with self.lock:
                if self.held():
                    return
                candidates = self._fresh_grant_entries_locked(self.current(), self.current_grant_groups(), names=names)
                if not candidates:
                    return
                req_at = max(g_at for _g, g_at in candidates)
            with self.cn_lock(cn):
                found, made = self._account(cn, min_at=req_at)
                with self.lock:
                    held = self.held()
                    candidates = self._fresh_grant_entries_locked(self.current(), self.current_grant_groups(), names=names)
                if held or not found[0]:
                    return
                _dn, attr, guid = found
                acct_guid = _guid(guid)
                if not acct_guid:
                    return
                e_ = edipi(cn)
                rules = [x for x in self.reader.matches if _form(x["attribute"], x["match"])]
                out = []
                for g, g_at in candidates:
                    if made < g_at:
                        continue
                    g_guid = _guid(g.get("guid"))
                    if not g_guid:
                        continue
                    if any(isinstance(m, dict) and _guid(m.get("guid")) == acct_guid
                           and entry_edipis(ALL_FORMS, m) == {e_} and e_ in entry_edipis(rules, m)
                           for m in g.get("keys") or []):
                        out.append((g_guid, attr))
            for x in out:
                yield x
            return
        with self.lock:
            ready = self.fresh(self.current()) and not self.held()
        if not ready:
            return                                  # no good group read: denied before any bind (Codex r2 MEDIUM)
        with self.cn_lock(cn):
            found, made = self._account(cn)
            with self.lock:
                r = self.current()                  # 1.134.0: the decision's pinned read, else the last
                held = self.held()
            if held or not self.fresh(r) or not found[0] or made < r["at"]:
                return                              # fail closed: the named lists only
            dn, attr, guid = found
            dn_k = _dn_norm(dn)
            e_ = edipi(cn)
            rules = [x for x in self.reader.matches if _form(x["attribute"], x["match"])]
            out = []
            for g in r["groups"].get(role) or []:
                if names is not None and g.get("setting") not in names:
                    continue                        # 1.134.0: only the groups asked for (a template's saved groups)
                # the member entry must be that account - its DN (canonical RFC 4514) and its objectGUID - its values must
                # name this card's EDIPI only under any of the five forms (Codex r4 #2), AND name it under one of the site's
                # forms in this same read (Codex r2: never an old match joined to a new membership)
                if any(isinstance(m, dict) and _dn_norm(m.get("dn")) == dn_k and m.get("guid") and m.get("guid") == guid
                       and entry_edipis(ALL_FORMS, m) == {e_} and e_ in entry_edipis(rules, m) for m in g.get("keys") or []):
                    out.append((g.get("setting") or g["name"], attr))     # 1.134.0: the group as the settings name it
        for x in out:
            yield x

    def account(self, cn, now=None):
        """-> (the card's one enabled AD account's DN, the attribute that matched, its objectGUID) or (None, why)."""
        if not isinstance(cn, str):
            return None, BAD_CARD
        with self.cn_lock(cn):
            return self._account(cn, now)[0]

    def _active_rules(self):
        return [{"attribute": r["attribute"], "match": r["match"]}
                for r in self.reader.matches if _form(r["attribute"], r["match"])]

    def _safe_lookup_cause(self, exc):
        """1.145.0: redact a card-lookup exception for read-only diagnostics (never secrets, bind login, DCs, or IPs).
        ReferralError keeps the unfollowed referral's host + DN (no credentials/secrets) and searched base."""
        if isinstance(exc, ReferralError):
            user = str(self.reader.o.get("user") or "").strip()

            def _clean(s):
                t = self.reader.scrub(s)
                return re.sub(re.escape(user), "<redacted>", t, flags=re.IGNORECASE) if len(user) >= 3 else t

            base_s = _clean(exc.base)
            refs = [_clean(r) for r in (exc.referrals or [])]
            shown = ", ".join(refs[:5]) + (" (+%d more)" % (len(refs) - 5) if len(refs) > 5 else "")
            msg = "the search returned a reference it does not follow - not complete"
            if base_s and shown:
                msg += " (base: %s; referral: %s)" % (base_s, shown)
            elif base_s:
                msg += " (base: %s)" % base_s
            elif shown:
                msg += " (referral: %s)" % shown
            return sl.short_err(msg)[:280]
        raw = self.reader.scrub(getattr(exc, "message", "") or str(exc) or type(exc).__name__)
        # Strip bind account and configured DC hostnames/addresses if present
        redacted = raw
        for secret in ([self.reader.o.get("user")] +
                       [s.get("fqdn") for s in (self.reader.o.get("servers") or []) if isinstance(s, dict)] +
                       [s.get("address") for s in (self.reader.o.get("servers") or []) if isinstance(s, dict)]):
            tok = str(secret or "").strip()
            if len(tok) >= 3:
                redacted = re.sub(re.escape(tok), "<redacted>", redacted, flags=re.IGNORECASE)
        redacted = re.sub(r"ldaps?://[^\s,;'\"]+", "<redacted>", redacted, flags=re.IGNORECASE)
        redacted = re.sub(r"\b(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?::[0-9]+)?\b", "<redacted>", redacted)
        redacted = re.sub(r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)+:[0-9]{2,5}\b", "<redacted>", redacted, flags=re.IGNORECASE)
        if not isinstance(exc, LookupError):
            sr = short_reason(raw)
            if sr and sr != "AD could not be read":
                return sr
        return sl.short_err(redacted)[:180] if redacted else "lookup error"

    def _rule_rows(self, cn, result, dn="", cause="", base=""):
        return [{"attribute": r["attribute"], "match": r["match"], "value": rule_value(cn, r),
                 "result": result, "dn": dn, "cause": cause, "base": base} for r in self._active_rules()]

    def _account(self, cn, now=None, min_at=None):
        """-> (answer, the wall-clock time it was made). Under the card's lock (one lookup per card at a time). Searches
        each configured portal_ldap_base (or the domain root when unset); kept per CN for CARD_CHECK_S (a failed lookup:
        RETRY), used only while no group read began after it was made, and dropped at every group read. The bind goes
        through the reader's guard: a refused login holds every lookup until the LDAP login is refreshed, as it holds the group reads."""
        now = time.monotonic() if now is None else now           # Neon r2 #3: the cache's clock never steps back
        with self.lock:
            cache = self.__dict__.setdefault("_accts", {})
            hit = cache.get(cn)
            at = max((self.last or {}).get("at") or 0, float(min_at or 0))
            held = self.held() or (self.last and "invalidCredentials" in str(self.last.get("error") or ""))
        skip = ""
        if not card_cn(cn):
            skip = BAD_CARD
        elif not self.reader.matches:
            skip = "no card form is set - no AD lookup"
        elif held:
            skip = "the LDAP login was refused - held until the LDAP login is refreshed"
        if hit and 0 <= now - hit[0] < hit[3] and hit[1] >= at and (not skip or hit[2] == (None, skip)):
            return hit[2], hit[1]
        if skip:
            res, ttl, detail = (None, skip), RETRY, ""
            st = "error" if held and skip.startswith("the LDAP login was refused") else "not_matched"
            r_res = "error" if st == "error" else "not_tried"
            cfg_bases = self.reader.configured_user_bases()
            trace = {"status": st, "matched": False, "dn": "", "attribute": "", "reason": skip,
                     "bases": cfg_bases, "failed_base": "", "referrals": [],
                     "global_catalog": bool(self.reader.o.get("global_catalog")),
                     "rules": self._rule_rows(cn, r_res, cause="bind refused - held until the LDAP login is refreshed" if st == "error" else skip,
                                              base="; ".join(cfg_bases))}
        else:
            res, ttl, detail, trace = self._lookup(cn, cache)
        made = time.time()
        with self.lock:
            cache[cn] = (now, made, res, ttl)
            dcache = self.__dict__.setdefault("_acct_diag", {})
            dcache[cn] = trace
            if len(cache) > 2000:
                for k in sorted(cache, key=lambda k: cache[k][0])[:1000]:
                    cache.pop(k, None)
                    dcache.pop(k, None)
        if res[0] is None and self.on_card_refused:
            with contextlib.suppress(Exception):           # a failed activity-log write must still return the refusal
                self.on_card_refused(cn, res[1] + (" - " + detail if detail else ""))
        return res, made

    def _lookup(self, cn, cache):
        ttl, detail = RETRY, ""
        rules = self._active_rules()
        trace = None
        gc = bool(self.reader.o.get("global_catalog"))
        cfg_bases = self.reader.configured_user_bases()
        search_bases = list(cfg_bases)
        try:
            c, _server, err = self.reader.open(card=True)
            if c is None:
                res = (None, "AD did not answer")
                detail = self.reader.scrub(err)
                if self.reader.refused or "invalidCredentials" in str(err):
                    last = None
                    with self.lock:                       # the same hold as a group read's (the account would lock)
                        if not self.__dict__.get("_held"):        # Codex r2 LOW: one refusal, said once
                            self._held = True
                            self.last = dict(self.last or {}, ok=False, error=err + " - not tried again until the portal is deployed "
                                             "again with the right login (the account would lock out)", at=time.time())
                            self.next_at = time.time() + 10 ** 9
                            self.next_mono = time.monotonic() + 10 ** 9
                            last = self.last
                        cache.clear()                     # Neon 1330s #3: no cached answer outlives the refusal
                        self.__dict__.setdefault("_acct_diag", {}).clear()
                        self.__dict__.setdefault("_grant_groups", {}).clear()
                        self._full_fail_at = max(float(self.__dict__.get("_full_fail_at") or 0.0), time.time())
                    if last is not None and self.on_change:
                        self.on_change(last)              # said in the portal's log, as a group read's refusal is
                    why = "the LDAP login was refused - held until the LDAP login is refreshed"
                    trace = {"status": "error", "matched": False, "dn": "", "attribute": "", "reason": why,
                             "bases": search_bases, "failed_base": "", "referrals": [], "global_catalog": gc,
                             "rules": self._rule_rows(cn, "error", cause="bind refused - held until the LDAP login is refreshed",
                                                      base="; ".join(search_bases))}
                    return (None, why), ttl, "", trace
                sr = short_reason(err) or "AD did not answer"
                why = "AD did not answer (%s)" % sr if sr and sr != "AD could not be read" else "AD did not answer"
                trace = {"status": "error", "matched": False, "dn": "", "attribute": "", "reason": why,
                         "bases": search_bases, "failed_base": "", "referrals": [], "global_catalog": gc,
                         "rules": self._rule_rows(cn, "error", cause=sr, base="; ".join(search_bases))}
            else:
                try:
                    need_roots = (not cfg_bases) or any(b.casefold().startswith("dc=") for b in cfg_bases)
                    root, forest = self.reader.roots(c) if need_roots else ("", "")
                    search_bases = cfg_bases if cfg_bases else ([root] if root else [])
                    if not search_bases:
                        found = None
                    else:
                        base_arg = search_bases[0] if len(search_bases) == 1 else search_bases
                        found = self.reader.accounts(c, base_arg, cn, forest)
                finally:
                    try:
                        c.unbind()
                    except Exception:                     # noqa: BLE001
                        pass
                bases_txt = "; ".join(search_bases)
                if found is None:
                    res = (None, "the domain root is not known")
                    trace = {"status": "error", "matched": False, "dn": "", "attribute": "", "reason": res[1],
                             "bases": search_bases, "failed_base": "", "referrals": [], "global_catalog": gc,
                             "rules": self._rule_rows(cn, "error", cause=res[1], base=bases_txt)}
                else:
                    ttl = CARD_CHECK_S
                    if len(found) == 1:
                        x = next(iter(found.values()))
                        dn = x["dn"]
                        safe_dn = "" if dn.startswith("<no dn") else dn
                        hit_base = x.get("base") or bases_txt
                        mset = set(x.get("matched_rules") or ())
                        if not mset and x.get("attr"):
                            mset = {(r["attribute"], r["match"]) for r in rules if r["attribute"] == x["attr"]}
                        if x["enabled"] is not True or dn.startswith("<no dn") or not x["guid"] or not x["attr"] or not x["full"]:
                            res = (None, "the card's AD account state is not known")
                            parts = []
                            if x.get("missing_attrs"):
                                parts.append("missing " + ", ".join(x["missing_attrs"]))
                            elif not x["full"]:
                                parts.append("missing userPrincipalName or sAMAccountName")
                            if x["enabled"] is not True:
                                parts.append("userAccountControl not read")
                            if not x["guid"]:
                                parts.append("objectGUID not read")
                            if dn.startswith("<no dn"):
                                parts.append("distinguishedName missing")
                            if not x["attr"]:
                                parts.append("matched attribute not read")
                            why = res[1] + (" (" + "; ".join(parts) + ")" if parts else "")
                            rrows = []
                            for r in rules:
                                hit = (r["attribute"], r["match"]) in mset or not mset
                                rrows.append({"attribute": r["attribute"], "match": r["match"], "value": rule_value(cn, r),
                                              "result": "error" if hit else "not_found",
                                              "dn": safe_dn if hit else "", "cause": why if hit else "",
                                              "base": hit_base if hit else bases_txt})
                            trace = {"status": "error", "matched": False, "dn": safe_dn, "attribute": x.get("attr") or "",
                                     "reason": why, "bases": search_bases, "failed_base": hit_base, "referrals": [],
                                     "global_catalog": gc, "rules": rrows}
                        elif x["edipis"] != {edipi(cn)}:
                            # Codex r3 #2: an account whose values name two EDIPIs is nobody's (refused for both cards)
                            res = (None, "the card's AD account also carries another EDIPI - none counts")
                            rrows = []
                            for r in rules:
                                hit = (r["attribute"], r["match"]) in mset
                                rrows.append({"attribute": r["attribute"], "match": r["match"], "value": rule_value(cn, r),
                                              "result": "error" if hit else "not_found",
                                              "dn": safe_dn if hit else "", "cause": res[1] if hit else "",
                                              "base": hit_base if hit else bases_txt})
                            trace = {"status": "error", "matched": False, "dn": safe_dn, "attribute": x.get("attr") or "",
                                     "reason": res[1], "bases": search_bases, "failed_base": hit_base, "referrals": [],
                                     "global_catalog": gc, "rules": rrows}
                        else:
                            res = (dn, x["attr"], x["guid"])
                            rrows = []
                            for r in rules:
                                hit = (r["attribute"], r["match"]) in mset
                                rrows.append({"attribute": r["attribute"], "match": r["match"], "value": rule_value(cn, r),
                                              "result": "found" if hit else "not_found",
                                              "dn": dn if hit else "", "cause": "",
                                              "base": hit_base if hit else bases_txt})
                            trace = {"status": "matched", "matched": True, "dn": dn, "attribute": x["attr"],
                                     "reason": "Matched AD account via %s" % x["attr"],
                                     "bases": search_bases, "failed_base": "", "referrals": [], "global_catalog": gc,
                                     "rules": rrows}
                    elif not found:
                        res = (None, "no AD account matches this card")
                        trace = {"status": "not_matched", "matched": False, "dn": "", "attribute": "", "reason": res[1],
                                 "bases": search_bases, "failed_base": "", "referrals": [], "global_catalog": gc,
                                 "rules": self._rule_rows(cn, "not_found", base=bases_txt)}
                    else:
                        res = (None, "more than one AD account matches this card (%d) - none counts" % len(found))
                        rrows = []
                        for r in rules:
                            rk = (r["attribute"], r["match"])
                            hits = [v for v in found.values() if rk in (v.get("matched_rules") or ()) and not v["dn"].startswith("<no dn")]
                            dns = [v["dn"] for v in hits]
                            hbases = "; ".join(dict.fromkeys(v.get("base") or "" for v in hits if v.get("base"))) or bases_txt
                            if len(dns) == 1:
                                rrows.append({"attribute": r["attribute"], "match": r["match"], "value": rule_value(cn, r),
                                              "result": "found", "dn": dns[0], "base": hbases,
                                              "cause": "ambiguous (%d AD accounts matched - none counts)" % len(found)})
                            elif len(dns) > 1:
                                rrows.append({"attribute": r["attribute"], "match": r["match"], "value": rule_value(cn, r),
                                              "result": "error", "dn": ", ".join(dns), "base": hbases,
                                              "cause": "more than one AD account matches (%d) - none counts" % len(dns)})
                            else:
                                rrows.append({"attribute": r["attribute"], "match": r["match"], "value": rule_value(cn, r),
                                              "result": "not_found", "dn": "", "cause": "", "base": bases_txt})
                        trace = {"status": "error", "matched": False, "dn": "", "attribute": "", "reason": res[1],
                                 "bases": search_bases, "failed_base": "", "referrals": [], "global_catalog": gc,
                                 "rules": rrows}
        except Exception as exc:                          # noqa: BLE001 - not known: no group counts
            res = (None, "the card's AD account could not be looked up")
            detail = self.reader.scrub(getattr(exc, "message", "") or str(exc) or type(exc).__name__)
            cause = self._safe_lookup_cause(exc)
            failed_base = str(getattr(exc, "base", "") or "")
            referrals = list(exc.referrals) if isinstance(exc, ReferralError) else []
            if referrals:
                user = str(self.reader.o.get("user") or "").strip()
                referrals = [re.sub(re.escape(user), "<redacted>", self.reader.scrub(rf), flags=re.IGNORECASE)
                             if len(user) >= 3 else self.reader.scrub(rf) for rf in referrals]
            base_label = failed_base or "; ".join(search_bases)
            why = "%s: %s" % (res[1], cause) if cause else res[1]
            trace = {"status": "error", "matched": False, "dn": "", "attribute": "", "reason": why,
                     "bases": search_bases, "failed_base": failed_base, "referrals": referrals, "global_catalog": gc,
                     "rules": self._rule_rows(cn, "error", cause=cause, base=base_label)}
        return res, ttl, sl.short_err(detail) if detail else "", trace

    def card_found(self, cn, now=None):
        """1.130.0: does the card's person have an AD account (any rule of portal_ad_card_matches)? -> True / False / None
        (not known). 1.133.0: the same lookup as the access check (Groups.account) - never while AD is not read."""
        with self.lock:
            r = self.last
        if not (r and r.get("ok")):
            return None                                   # AD not read: not known - and no lookup while it is down
        if not card_cn(cn) or not [e for e in self.reader.matches if card_pattern(cn, e["match"]) is not None]:
            return False                                  # no card-shaped name (Codex 1.133.0 #9) or no rule: no AD account
        dn, why = self.account(cn, now)[:2]
        if dn or why.startswith("more than one"):
            return True
        return False if why.startswith("no AD account") else None

    def card_diag(self, cn, now=None):
        """1.145.0: read-only per-rule AD card-match diagnostics for `cn` (reuses the cached lookup; no secrets/DCs)."""
        cfg_bases = self.reader.configured_user_bases()
        gc = bool(self.reader.o.get("global_catalog"))
        with self.lock:
            r = self.last
        ok = self.fresh(r)
        if not ok:
            why = short_reason((r or {}).get("error") or ("not read yet" if not r else "the last read is too old"))
            return {"status": "not_read", "matched": None, "dn": "", "attribute": "", "reason": why,
                    "bases": cfg_bases, "failed_base": "", "referrals": [], "global_catalog": gc,
                    "rules": self._rule_rows(cn, "not_tried", cause=why, base="; ".join(cfg_bases))}
        if not isinstance(cn, str) or not card_cn(cn):
            return {"status": "not_matched", "matched": False, "dn": "", "attribute": "", "reason": BAD_CARD,
                    "bases": cfg_bases, "failed_base": "", "referrals": [], "global_catalog": gc,
                    "rules": self._rule_rows(cn, "not_tried", cause=BAD_CARD, base="; ".join(cfg_bases))}
        rules = self._active_rules()
        if not rules:
            why = "no card form is set - no AD lookup"
            return {"status": "not_matched", "matched": False, "dn": "", "attribute": "", "reason": why,
                    "bases": cfg_bases, "failed_base": "", "referrals": [], "global_catalog": gc, "rules": []}
        with self.cn_lock(cn):
            res, _made = self._account(cn, now)
            with self.lock:
                trace = (self.__dict__.get("_acct_diag") or {}).get(cn)
        if isinstance(trace, dict):
            return dict(trace, bases=list(trace.get("bases") or []), referrals=list(trace.get("referrals") or []),
                        rules=[dict(x) for x in (trace.get("rules") or [])])
        # Fallback if a caller replaced _account without populating _acct_diag
        bases_txt = "; ".join(cfg_bases)
        if res[0]:
            dn, attr = res[0], res[1]
            rrows = [{"attribute": x["attribute"], "match": x["match"], "value": rule_value(cn, x),
                      "result": "found" if x["attribute"] == attr else "not_found",
                      "dn": dn if x["attribute"] == attr else "", "cause": "", "base": bases_txt} for x in rules]
            return {"status": "matched", "matched": True, "dn": dn, "attribute": attr,
                    "reason": "Matched AD account via %s" % attr,
                    "bases": cfg_bases, "failed_base": "", "referrals": [], "global_catalog": gc, "rules": rrows}
        why = str(res[1] or "no AD account matches this card")
        if why.startswith("no AD account"):
            return {"status": "not_matched", "matched": False, "dn": "", "attribute": "", "reason": why,
                    "bases": cfg_bases, "failed_base": "", "referrals": [], "global_catalog": gc,
                    "rules": self._rule_rows(cn, "not_found", base=bases_txt)}
        return {"status": "error", "matched": False, "dn": "", "attribute": "", "reason": why,
                "bases": cfg_bases, "failed_base": "", "referrals": [], "global_catalog": gc,
                "rules": self._rule_rows(cn, "error", cause=why, base=bases_txt)}

    def diag(self, cn):
        """1.130.0 / 1.145.0: for a refused or signed-in person - is AD read (and the short reason when not), each
        configured group (found, how many members), whether their card matched an AD account, and per-rule card match
        diagnostics (card_detail). Never names of other members, never the bind account or a DC."""
        with self.lock:
            r = self.last
        ok = self.fresh(r)
        groups = []
        for role in ROLES:
            role_rows = ((r or {}).get("groups") or {}).get(role) or [] if ok else []
            for name in self.want.get(role) or []:
                g = next((x for x in role_rows if x.get("setting") == name), None)
                if g is None:
                    g = next((x for x in role_rows if x.get("name") == short_name(name)), None)
                groups.append({"role": role, "name": short_name(name), "found": None if g is None else bool(g.get("found")),
                               "members": None if g is None else int(g.get("count") or 0)})
        cd = self.card_diag(cn)
        if not ok:
            card = None
        elif cd["status"] == "matched" or cd["reason"].startswith("more than one"):
            card = True
        elif cd["status"] == "not_matched":
            card = False
        else:
            card = None
        return {"read": ok, "why": "" if ok else short_reason((r or {}).get("error") or ("not read yet" if not r else "the last read is too old")),
                "groups": groups, "card": card, "card_detail": cd,
                "user_bases": list(cd.get("bases") or []) or list((r or {}).get("user_bases") or []) or self.reader.configured_user_bases(),
                "group_bases": list((r or {}).get("group_bases") or []) or self.reader.configured_group_bases()}

    def seed_grant_group(self, group_guid, dn, keys, at=None, name=""):
        """1.154.0: Seed one already-resolved AD grant group into the 'grants' cache keyed strictly by objectGUID.
        Requires `at` (the refresh START time of the read that produced `keys`).
        A write only replaces an entry with an older start time; removal by a newer read always wins."""
        g_guid = _guid(group_guid)
        if not g_guid or at is None or self.held():
            return False
        start_at = float(at)
        entry = {
            "setting": g_guid,
            "guid": g_guid,
            "name": short_name(name or dn or g_guid),
            "dn": str(dn or ""),
            "found": bool(dn),
            "why": "",
            "keys": list(keys or []),
            "at": start_at,
        }
        with self.lock:
            if self.held():
                return False
            want = list(self.want.get("grants") or [])
            if not any(_guid(x) == g_guid for x in want):
                want.append(g_guid)
            self.want = dict(self.want, grants=want)
            return self._put_grant_group_locked(entry)

    def _mark_grant_group_failed(self, group_guid, failed_at):
        """Record a failed per-group grant read at `failed_at`, making that group 'unknown'
        (no grant-derived access) without disturbing baseline all.yml reads if still fresh."""
        g_guid = _guid(group_guid)
        if not g_guid or failed_at is None:
            return
        t_fail = float(failed_at)
        with self.lock:
            gfloor = self.__dict__.setdefault("_grant_floor", {})
            gfail = self.__dict__.setdefault("_grant_failed_at", {})
            gg = self.__dict__.setdefault("_grant_groups", {})
            gfloor[g_guid] = max(float(gfloor.get(g_guid) or 0.0), t_fail)
            gfail[g_guid] = max(float(gfail.get(g_guid) or 0.0), t_fail)
            prev = gg.get(g_guid)
            if prev is not None and float(prev.get("at") or 0.0) <= t_fail:
                gg.pop(g_guid, None)

    def read_group_now(self, group_ref):
        """1.154.0: Immediately read one AD group into the 'grants' role cache keyed strictly by objectGUID.
        Carries the START time of this read; only replaces an older entry.
        A failed read invalidates cached membership for this group ('unknown' = no grant-derived access)
        while leaving baseline all.yml roles untouched if their own full read is still fresh."""
        ref = str(group_ref or "").strip()
        ref_guid = _guid(ref)
        if not ref or self.held():
            return False
        if not self.reader.opener and not (self.reader.o.get("user") and self.reader.o.get("password")):
            return False
        start_at = time.time()
        c, _server, _err = self.reader.open(card=True)
        if c is None:
            self._mark_grant_group_failed(ref_guid, start_at)
            return False
        eff_guid = ref_guid
        try:
            bases = self.reader.group_bases(c)
            if not bases:
                self._mark_grant_group_failed(ref_guid, start_at)
                return False
            member_bases = self.reader.member_bases(c)
            forest = self.reader.roots(c)[1] if any(b.casefold().startswith("dc=") for b in bases + member_bases) else ""
            dn, g_guid, why = self.reader.group_lookup(c, bases, ref)
            eff_guid = g_guid or ref_guid
            if not eff_guid:
                return False
            if dn and ref_guid and g_guid != ref_guid:
                self._mark_grant_group_failed(eff_guid, start_at)
                return False
            keys = self.reader.members(c, member_bases, dn, forest=forest) if dn else []
            if dn and not self.reader._verify_group_dn_guid(c, dn, eff_guid):
                self._mark_grant_group_failed(eff_guid, start_at)
                return False
            entry = {
                "setting": eff_guid,
                "guid": eff_guid,
                "name": short_name(dn or ref),
                "dn": dn,
                "found": bool(dn),
                "why": why,
                "keys": keys,
                "count": len(keys),
                "at": start_at,
            }
        except Exception:  # noqa: BLE001
            self._mark_grant_group_failed(eff_guid, start_at)
            return False
        finally:
            try:
                c.unbind()
            except Exception:  # noqa: BLE001
                pass
        with self.lock:
            if self.held():
                return False
            want = list(self.want.get("grants") or [])
            if not any(_guid(x) == eff_guid for x in want):
                want.append(eff_guid)
            self.want = dict(self.want, grants=want)
            self._put_grant_group_locked(entry)
        return bool(entry["found"])

    def status(self, role):
        """{configured, ok, read (a read was made), at, next, error, groups: [{name, count, found}]} for the role."""
        with self.lock:
            r, nxt = self.last, self.next_at
        ok = self.fresh(r)
        now = time.time()
        # 1.122.2: the next read only when there is one to come - none after a wrong password (held until the LDAP login is refreshed),
        # none when it is past (a read under way, or hung)
        nxt = nxt if nxt and now <= nxt <= now + self.seconds + 2 * RETRY else None
        role_err = ((r or {}).get("role_errors") or {}).get(role) or ""
        role_ok = ok and not role_err
        return {"configured": bool(self.want.get(role)), "read": r is not None, "ok": role_ok, "at": (r or {}).get("at"),
                "next": nxt, "error": role_err or (r or {}).get("error") or ("" if not r else "" if ok else "the last read is too old") or ("" if r else "not read yet"),
                "groups": [{"name": g["name"], "count": g["count"], "found": g["found"], "why": g.get("why") or ""} for g in ((r or {}).get("groups") or {}).get(role) or []]
                if ok else [{"name": short_name(n), "count": None, "found": None, "why": ""} for n in self.want.get(role) or []]}


def short_reason(error):
    """an AD read's error -> a short reason a refused person may see (never a DC name, an account or a DN)"""
    e = str(error or "").lower()
    if not e:
        return ""
    if "invalidcredentials" in e or "bind" in e and ("refus" in e or "fail" in e):
        return "bind refused"
    if "certificate" in e or "ssl" in e or "tls" in e:
        return "LDAPS certificate"
    if "no ldap login" in e:
        return "no LDAP login on the portal"
    if "ldap3" in e and "library" in e:
        return "LDAP library missing"
    if "not read yet" in e:
        return "not read yet"
    if "too old" in e:
        return "the last read is too old"
    if "did not answer" in e or "no answer" in e or "timed out" in e or "timeout" in e or "unreachable" in e or "connect" in e:
        return "no DC answered"
    return "AD could not be read"


CARD_CHECK_S = 300                      # a card's account looked up at most once per person per 5 minutes (cached)


class People(list):
    """A role's people (1.120.0): the named list (portal_approvers / portal_runners: card CNs) - a list as before, so
    it is written and compared as one - and the members of the role's AD groups. `cn in people`: named, or a member in
    the last good read. True when anyone or any group is set: an empty named list with groups set is not "anyone"."""

    def __init__(self, named, role="", groups=None):
        list.__init__(self, named or [])
        self.role = role
        self.groups = groups

    def __contains__(self, cn):
        return list.__contains__(self, cn) or bool(self.groups is not None and self.groups.has(self.role, cn))

    def __bool__(self):
        return len(self) > 0 or bool(self.groups is not None and self.groups.configured(self.role))

    __nonzero__ = __bool__

    def named(self):
        return list(self)
