#!/usr/bin/env python3
"""1.120.0: the site portal's approvers and requesters from AD groups (plugins/module_utils/site_ad_groups.py, the portal's
use of it, the deploy's). A fake LDAP directory answers the reader's searches as a DC does - nested groups through
LDAP_MATCHING_RULE_IN_CHAIN, a disabled account, a DC that is down - so it runs anywhere.
    python3 tests/test_ad_groups.py"""
import errno
import json
import os
import re
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path[:0] = [os.path.join(REPO, "plugins", "module_utils"), os.path.join(REPO, "plugins", "filter"),
                os.path.join(REPO, "roles", "site_portal_stack", "files")]
import site_ad_groups as G  # noqa: E402

BASE = "DC=corp,DC=example,DC=mil"


def dn(cn, ou="Groups"):
    return "CN=%s,OU=%s,%s" % (cn, ou, BASE)


# the directory: groups (their direct members: user or group DNs) and users (upn, uac, altSecurityIdentities)
def guid(d):
    """the fake directory's objectGUID of an account: fixed per DN (any case)"""
    import hashlib
    return hashlib.md5(str(d).lower().encode()).hexdigest()


USERS = {dn("Alex Approver", "Users"): {"sam": "aapprover", "upn": "3456789012@mil", "uac": 512, "alt": ["X509:<I>CN=DOD ID CA-70<S>CN=APPROVER.ALEX.B.3456789012"]},
         dn("Jo Lead", "Users"): {"sam": "jlead", "upn": "4567890123@mil", "uac": 512, "alt": []},
         dn("Old Lead", "Users"): {"sam": "olead", "upn": "5678901234@mil", "uac": 514, "alt": []},                    # 512 + 2: disabled
         dn("Deep Member", "Users"): {"sam": "dmember", "upn": "6789012345@mil", "uac": 66048, "alt": []},              # 512 + 65536 (no expiry): enabled
         dn("Sam Operator", "Users"): {"sam": "soperator", "upn": "2345678901@mil", "uac": 512, "alt": []}}
GROUPS = {dn("AAP-Approvers"): [dn("Alex Approver", "Users"), dn("Platform-Leads")],
          dn("Platform-Leads"): [dn("Jo Lead", "Users"), dn("Old Lead", "Users"), dn("Deep-Team")],
          dn("Deep-Team"): [dn("Deep Member", "Users"), dn("AAP-Approvers")],                        # a loop back: counted once
          dn("AAP-Operators"): [dn("Sam Operator", "Users")]}
SAM = {"AAP-Approvers": "aap_approvers"}


def sam_of(u):
    """every AD account has a sAMAccountName: the fixture's, else one made from the DN; "sam": None = not returned"""
    a = USERS[u]
    return a["sam"] if "sam" in a else "u" + guid(u)[:8]


def chain(group, seen=None):
    """The users in a group, nested groups too (what IN_CHAIN does on a DC)."""
    seen = set() if seen is None else seen
    if group in seen:
        return set()
    seen.add(group)
    out = set()
    for m in GROUPS.get(group, []):
        out |= {m} if m in USERS else chain(m, seen)
    return out


class FakeConn(object):
    """An ldap3 Connection's search, answered from the directory above; disabled_filter False: a DC that ignores the
    ACCOUNTDISABLE part of the filter (the reader checks userAccountControl itself too)."""

    def __init__(self, disabled_filter=True, fail_on=None):
        self.disabled_filter, self.fail_on = disabled_filter, fail_on
        self.response, self.result, self.searches, self.unbound = [], {}, [], False
        self.member_attributes = []

    def _set(self, entries):
        self.response = [dict(e, type="searchResEntry") for e in entries]
        # the paging control with its empty cookie: the search is complete (a card lookup checks it)
        self.result = {"result": 0, "description": "success", "controls": {"1.2.840.113556.1.4.319": {"value": {"size": 0, "cookie": b""}}}}
        # Real ldap3 returns False with result=0 (success) when zero entries matched.
        return bool(self.response)

    def search(self, base, flt, scope, attributes=None, **kw):
        self.searches.append((base, flt))
        if self.fail_on and self.fail_on in flt:
            self.response, self.result = [], {"result": 1, "description": "operationsError", "message": "000020D6: SvcErr"}
            return False
        if base == "" and flt == "(objectClass=*)":
            return self._set([{"dn": "", "attributes": {"defaultNamingContext": BASE}}])
        m = re.search(r"memberOf:1\.2\.840\.113556\.1\.4\.1941:=([^)]+)\)", flt)
        if m:
            self.member_attributes.append(attributes)
            g = m.group(1)
            users = chain(g)
            out = []
            for u in sorted(users):
                if self.disabled_filter and "userAccountControl:1.2.840.113556.1.4.803:=2" in flt and USERS[u]["uac"] & 2:
                    continue
                a = {"userAccountControl": USERS[u]["uac"]}
                if "userPrincipalName" in (attributes or []):
                    a["userPrincipalName"] = USERS[u]["upn"]
                if "altSecurityIdentities" in (attributes or []):
                    a["altSecurityIdentities"] = USERS[u]["alt"]
                if "sAMAccountName" in (attributes or []) and sam_of(u):
                    a["sAMAccountName"] = sam_of(u)
                if "objectGUID" in (attributes or []):
                    a["objectGUID"] = USERS[u].get("guid", guid(u))
                out.append({"dn": u, "attributes": a})
            return self._set(out)
        if flt.startswith("(&(objectCategory=person)(objectClass=user)(!(userAccountControl") and "(|" in flt:
            # 1.133.0: a card's accounts over the whole directory - each (attribute=value) term as AD reads it (* any, any case)
            import fnmatch
            self.searches.append((base, flt))
            terms = re.findall(r"\((\w+)=([^()]*)\)", flt.split("(|", 1)[1])
            unesc = lambda v: re.sub(r"\\([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), v)    # noqa: E731
            out = []
            for u in sorted(USERS):
                a = USERS[u]
                if not u.lower().endswith(base.lower()) or (a["uac"] is not None and a["uac"] & 2):
                    continue                              # the search's base (a subtree), and the DC's disabled filter
                vals = {"userPrincipalName": [a["upn"]], "altSecurityIdentities": list(a.get("alt") or []),
                        "employeeID": [a.get("employeeID")], "sAMAccountName": [sam_of(u)]}
                if any(fnmatch.fnmatchcase(str(v).lower(), unesc(val).lower()) for attr, val in terms for v in vals.get(attr, []) if v):
                    out.append({"dn": u, "attributes": dict(dict({"userAccountControl": a["uac"]} if a["uac"] is not None else {},
                                                                  objectGUID=a.get("guid", guid(u))),
                                                            **{k: (v if k == "altSecurityIdentities" else v[0]) for k, v in vals.items()
                                                               if k in (attributes or []) and v and v[0] is not None})})
            return self._set(out)
        if flt == "(objectClass=group)":                  # a DN given: is it a group?
            return self._set([{"dn": base, "attributes": {}}] if base in GROUPS else [])
        m = re.search(r"\(cn=([^)]+)\)\(sAMAccountName=", flt)
        if m:
            name = m.group(1).lower()
            hits = [g for g in GROUPS if g.split(",")[0][3:].lower() == name or SAM.get(g.split(",")[0][3:], "").lower() == name]
            return self._set([{"dn": g, "attributes": {}} for g in hits])
        return self._set([])

    def unbind(self):
        self.unbound = True


def opener(conn=None, down=False):
    def o(_opts):
        if down:
            return None, "", "dc01.corp.example.mil:636 no answer"
        return conn or FakeConn(), "dc01.corp.example.mil:636", ""
    return o


WANT = {"approvers": ["AAP-Approvers"], "requesters": ["AAP-Operators"]}


class Card(unittest.TestCase):
    def test_edipi_and_the_key(self):
        self.assertEqual(G.edipi("APPROVER.ALEX.B.3456789012"), "3456789012")
        self.assertEqual(G.edipi("APPROVER.ALEX.3456789012"), "3456789012")            # no middle initial
        self.assertEqual(G.edipi("NOT.A.CARD"), "")
        self.assertEqual(G.edipi("X.Y.12345678901"), "")                               # 11 digits: not an EDIPI
        self.assertEqual(G.card_key("APPROVER.ALEX.B.3456789012"), "3456789012@mil")
        self.assertEqual(G.card_key("NOT.A.CARD"), "")                                 # never matches anything
        self.assertEqual(G.base_of("corp.example.mil"), BASE)
        self.assertEqual(G.short_name(dn("AAP-Approvers")), "AAP-Approvers")
        self.assertTrue(G.is_dn(dn("AAP-Approvers")))
        self.assertFalse(G.is_dn("AAP-Approvers"))


class CardLookup1353(unittest.TestCase):
    def test_domain_reference_still_counts_in_all_three_groups(self):
        names = ["Grp Portal Approver", "Grp Portal User", "Grp Service Administrators"]
        settings = ["DOMAIN\\" + name for name in names]
        user = dn("Last First", "Users")
        others = [dn("Member %d" % i, "Users") for i in range(10)]
        groups = {dn(name): [user] + others[:n - 1] for name, n in zip(names, [5, 4, 11])}
        users = {u: {"upn": "member%d@corp.example.mil" % i, "uac": 512} for i, u in enumerate(others)}
        users[user] = {"sam": "1234567890.ctr", "upn": "1234567890123456@mil", "uac": 512}

        class Ref(FakeConn):
            def search(self, base, flt, scope, attributes=None, **kw):
                ok = super().search(base, flt, scope, attributes, **kw)
                if base == BASE and "(sAMAccountName=1234567890.ctr)" in flt:
                    self.response.append({"type": "searchResRef", "uri": ["ldap://dc.corp.example.mil/DC=DomainDnsZones," + BASE]})
                return ok

        rules = [r for r in G.ALL_FORMS if r["attribute"] == "sAMAccountName"]
        ad = G.Groups({"requesters": settings}, {"base": BASE, "matches": rules}, opener=opener(Ref()))
        with patch.dict(USERS, users, clear=True), patch.dict(GROUPS, groups, clear=True):
            read = ad.refresh()
            self.assertEqual([g["count"] for g in read["groups"]["requesters"]], [5, 4, 11])
            self.assertEqual(list(ad.group_matches("requesters", "LAST.FIRST.M.1234567890")),
                             [(name, "sAMAccountName") for name in settings])

    def test_hidden_continuation_must_reach_the_card_search(self):
        class Ref(FakeConn):
            def search(self, base, flt, scope, attributes=None, **kw):
                ok = super().search(base, flt, scope, attributes, **kw)
                if "(userPrincipalName=2345678901@mil)" in flt:
                    # AD suppresses subordinate continuations when domain scope is requested.
                    if all(oid != "1.2.840.113556.1.4.1339" for oid, _, _ in kw.get("controls", [])):
                        self.response.append({"type": "searchResRef", "uri": ["ldap://dc.corp.example.mil/OU=Hidden," + BASE]})
                return ok

        ad = G.Groups(WANT, {"base": BASE}, opener=opener(Ref()))
        self.assertTrue(ad.refresh()["ok"])
        self.assertFalse(ad.has("requesters", "OPERATOR.SAM.2345678901"))

    def test_only_exact_partition_references_are_ignored(self):
        forest = "DC=example,DC=mil"
        url = "ldap://dc.corp.example.mil/"
        cn = "OPERATOR.SAM.2345678901"

        class Ref(FakeConn):
            def search(self, base, flt, scope, attributes=None, **kw):
                ok = super().search(base, flt, scope, attributes, **kw)
                if base == "" and "rootDomainNamingContext" in attributes:
                    self.response[0]["attributes"]["rootDomainNamingContext"] = [forest]
                if "(userPrincipalName=2345678901@mil)" in flt:
                    self.response.append({"type": "searchResRef", "uri": urls})
                return ok

        for urls, counts in (([url + "OU=Hidden," + BASE], False),
                             ([url + "dc%3DdomainDnsZones%2C" + BASE.lower() + "??base"], True),
                             ([url + "DC=ForestDnsZones," + forest, url + "CN=Configuration," + forest], True),
                             # asked over LDAPS, a DC (Samba does) names them ldaps://
                             (["ldaps://corp.example.mil/DC=DomainDnsZones," + BASE], True),
                             (["ldaps://corp.example.mil/OU=Hidden," + BASE], False),
                             (["ldapss://corp.example.mil/DC=DomainDnsZones," + BASE], False),
                             (["http://corp.example.mil/DC=DomainDnsZones," + BASE], False),
                             ([url + "CN=Configuration," + BASE], False),
                             ([url + "DC=DomainDnsZones," + BASE + "??invalid"], False),
                             ([url + "DC=DomainDnsZones," + BASE, url + "OU=Hidden," + BASE], False),
                             ([], False)):
            with self.subTest(urls=urls):
                ad = G.Groups(WANT, {"base": BASE}, opener=opener(Ref()))
                self.assertTrue(ad.refresh()["ok"])
                self.assertEqual(ad.has("requesters", cn), counts)

    def test_partition_url_must_parse_completely(self):
        partition = "DC=DomainDnsZones," + BASE
        allowed = {partition.casefold()}
        url = "ldap://dc.corp.example.mil/" + partition
        for good in (url, url + "??base", url + "??SUB", url + "??one"):
            with self.subTest(url=good):
                self.assertTrue(G._partition_reference({"uri": [good]}, allowed))
        for bad in (url + "?", url + "??", url + "???", url + "????", url + "??base??", url + "??base?", url + "?cn", url + "???(cn=*)", url + "????x",
                    url + "?????", url + "#", url + "%", url + "%FF",
                    "ldap://dc.corp.example.mil:bad/" + partition, "ldap://[::1]junk/" + partition):
            with self.subTest(url=bad):
                self.assertFalse(G._partition_reference({"uri": [bad]}, allowed))

    def test_replacement_at_same_dn_without_usable_guid_is_refused(self):
        cn = "LAST.FIRST.M.1234567890"
        user = dn("Sam Operator", "Users")
        for value in (None, b"short", "malformed"):
            with self.subTest(value=value), patch.dict(USERS[user], sam="1234567890.ctr", upn="1234567890123456@mil", guid=value):
                ad = G.Groups(WANT, {"base": BASE, "matches": [{"attribute": "sAMAccountName", "match": "{edipi}.ctr"}]}, opener=opener())
                self.assertTrue(ad.refresh()["ok"])
                replacement = dict(USERS[user])
                with patch.dict(USERS, {user: replacement}), patch.dict(GROUPS, {dn("AAP-Operators"): []}):
                    self.assertFalse(ad.has("requesters", cn))
                    self.assertEqual(ad.account(cn), (None, "the card's AD account state is not known"))

    def test_same_dn_with_unusable_guids_across_pages_is_ambiguous(self):
        class TwoPages(FakeConn):
            def search(self, base, flt, scope, attributes=None, **kw):
                ok = super().search(base, flt, scope, attributes, **kw)
                if "(sAMAccountName=1234567890.ctr)" in flt:
                    attrs = self.response[0]["attributes"]
                    if kw["paged_cookie"]:
                        attrs["objectGUID"] = b"short"
                    else:
                        del attrs["objectGUID"]
                        self.result["controls"]["1.2.840.113556.1.4.319"]["value"]["cookie"] = b"next"
                return ok

        ad = G.Groups(WANT, {"base": BASE, "matches": [{"attribute": "sAMAccountName", "match": "{edipi}.ctr"}]}, opener=opener(TwoPages()))
        with patch.dict(USERS[dn("Sam Operator", "Users")], sam="1234567890.ctr", upn="1234567890123456@mil"):
            self.assertEqual(ad.account("LAST.FIRST.M.1234567890"),
                             (None, "more than one AD account matches this card (2) - none counts"))

    def test_log_write_failure_preserves_refusal(self):
        class Limited(FakeConn):
            def search(self, base, flt, scope, attributes=None, **kw):
                ok = super().search(base, flt, scope, attributes, **kw)
                if "(userPrincipalName=2345678901@mil)" in flt:
                    self.result.update(result=4, description="sizeLimitExceeded")
                return ok

        ad = G.Groups(WANT, {"base": BASE}, opener=opener(Limited()))
        with patch.object(ad, "on_card_refused", side_effect=OSError(errno.ENOSPC, "No space left on device")) as log:
            self.assertEqual(ad.account("OPERATOR.SAM.2345678901"), (None, "the card's AD account could not be looked up"))
            self.assertIn("sizeLimitExceeded", log.call_args.args[1])

    def test_non_string_cn_is_refused_before_cache_access(self):
        ad = G.Groups(WANT, {"base": BASE}, opener=opener())
        self.assertTrue(ad.refresh()["ok"])
        ad.__dict__.pop("_accts", None)
        for cn in ([], 123, None):
            with self.subTest(cn=cn):
                self.assertEqual(ad.account(cn), (None, "the card's name is not LAST.FIRST[.MIDDLE].EDIPI - no AD lookup"))
                self.assertFalse(ad.has("requesters", cn))
                self.assertNotIn("_accts", ad.__dict__)


class Read(unittest.TestCase):
    def test_1_nested_groups_count_a_disabled_account_never(self):
        g = G.Groups(WANT, {"base": BASE}, opener=opener())
        r = g.refresh()
        self.assertTrue(r["ok"], r)
        st = g.status("approvers")
        self.assertEqual(st["groups"], [{"name": "AAP-Approvers", "count": 3, "found": True, "why": ""}])   # Alex, Jo, Deep (not Old: disabled)
        self.assertTrue(g.has("approvers", "APPROVER.ALEX.B.3456789012"))                         # direct
        self.assertTrue(g.has("approvers", "LEAD.JO.K.4567890123"))                               # through Platform-Leads
        self.assertTrue(g.has("approvers", "MEMBER.DEEP.Q.6789012345"))                           # two levels down
        self.assertFalse(g.has("approvers", "LEAD.OLD.P.5678901234"))                             # disabled
        self.assertFalse(g.has("approvers", "OPERATOR.SAM.J.2345678901"))                         # a requester, not an approver
        self.assertTrue(g.has("requesters", "OPERATOR.SAM.J.2345678901"))
        self.assertFalse(g.has("approvers", "NOT.A.CARD"))

    def test_2_a_dc_that_ignores_the_disabled_filter(self):
        g = G.Groups(WANT, {"base": BASE}, opener=opener(FakeConn(disabled_filter=False)))
        g.refresh()
        self.assertFalse(g.has("approvers", "LEAD.OLD.P.5678901234"))                             # userAccountControl checked here too
        self.assertEqual(g.status("approvers")["groups"][0]["count"], 3)

    def test_3_one_shared_read_the_filter_and_the_base(self):
        conn = FakeConn()
        g = G.Groups({"approvers": ["AAP-Approvers"], "requesters": ["aap_approvers"]}, {}, opener=opener(conn))   # same group twice; base from the DC
        g.refresh()
        member_reads = [f for _b, f in conn.searches if "memberOf:" in f]
        self.assertEqual(len(member_reads), 2)                                                     # two names, one read each (one connection)
        self.assertIn("(memberOf:1.2.840.113556.1.4.1941:=%s)" % dn("AAP-Approvers"), member_reads[0])
        self.assertIn("(!(userAccountControl:1.2.840.113556.1.4.803:=2))", member_reads[0])
        self.assertEqual(conn.searches[0], ("", "(objectClass=*)"))                                # defaultNamingContext
        self.assertTrue(conn.unbound)
        self.assertTrue(g.has("requesters", "LEAD.JO.K.4567890123"))                               # by its sAMAccountName

    def test_4_a_dn_a_name_not_found_and_a_name_that_needs_escaping(self):
        conn = FakeConn()
        g = G.Groups({"approvers": [dn("Platform-Leads"), "No-Such-Group", "a*)(cn=*"]}, {"base": BASE}, opener=opener(conn))
        g.refresh()
        st = g.status("approvers")
        self.assertEqual([(x["name"], x["count"], x["found"]) for x in st["groups"]],
                         [("Platform-Leads", 3, True), ("No-Such-Group", 0, False), ("a*)(cn=*", 0, False)])   # Jo, Deep and - round the loop - Alex
        self.assertIn("(cn=a\\2a\\29\\28cn=\\2a)", " ".join(f for _b, f in conn.searches))         # never a filter injection

    def test_4b_domain_backslash_group_is_its_name(self):
        """1.129.1: DOMAIN\\Group (as Windows writes it) is looked up as Group; a DN is kept as it is."""
        self.assertEqual(G.account_name("CORP\\AAP-Approvers"), "AAP-Approvers")
        self.assertEqual(G.account_name(" AAP-Approvers "), "AAP-Approvers")
        self.assertEqual(G.short_name("CORP\\AAP-Approvers"), "AAP-Approvers")
        self.assertEqual(G.account_name(dn("AAP-Approvers")), dn("AAP-Approvers").strip())
        conn = FakeConn()
        g = G.Groups({"approvers": ["CORP\\AAP-Approvers"]}, {"base": BASE}, opener=opener(conn))
        g.refresh()
        st = g.status("approvers")
        self.assertEqual([(x["name"], x["found"]) for x in st["groups"]], [("AAP-Approvers", True)])
        self.assertTrue(g.has("approvers", "APPROVER.ALEX.B.3456789012"))
        self.assertNotIn("CORP", " ".join(f for _b, f in conn.searches))                          # the domain part is never searched

    def test_5_ad_down_fails_closed_and_comes_back(self):
        said = []
        g = G.Groups(WANT, {"base": BASE}, opener=opener(down=True), on_change=said.append)
        self.assertFalse(g.has("approvers", "APPROVER.ALEX.B.3456789012"))                        # not read yet: nobody
        r = g.refresh()
        self.assertFalse(r["ok"])
        self.assertIn("no answer", g.status("approvers")["error"])
        self.assertFalse(g.has("approvers", "APPROVER.ALEX.B.3456789012"))
        self.assertGreater(g.next_at, r["at"])                                                     # again in a minute
        self.assertLessEqual(g.next_at - r["at"], G.RETRY)
        g.reader.opener = opener()
        g.refresh()
        self.assertTrue(g.has("approvers", "APPROVER.ALEX.B.3456789012"))
        self.assertEqual([x["ok"] for x in said], [False, True])                                  # said when it changed
        g.reader.opener = opener(down=True)
        g.refresh()
        self.assertFalse(g.has("approvers", "APPROVER.ALEX.B.3456789012"))                        # down again: the last good read is NOT kept
        conn = FakeConn(fail_on="memberOf:")                                                       # a search that fails half-way
        g.reader.opener = opener(conn)
        r = g.refresh()
        self.assertFalse(r["ok"])
        self.assertTrue(r["error"].startswith("LDAP: operationsError"), r["error"])
        self.assertFalse(g.has("approvers", "APPROVER.ALEX.B.3456789012"))

    def test_6_no_login_is_said(self):
        r = G.Reader({"servers": [{"name": "dc01.corp.example.mil", "address": ""}]}).read(WANT)
        self.assertFalse(r["ok"])
        self.assertIn("no LDAP login", r["error"])
        self.assertEqual(G.Reader({"servers": [{"name": "dc01.corp.example.mil", "address": ""}]}).servers(),
                         [{"fqdn": "dc01.corp.example.mil", "address": "dc01.corp.example.mil"}])   # the inventory's DC, its name as address

class NeonR132(unittest.TestCase):
    """1.133.0 (Neon #2, #3): a card matches only its own account - the subject's whole CN, exact UPN suffixes"""

    def test_3_exact_forms(self):
        rules = G.card_matches(G.ALL_FORMS)
        cn = "DOE.JANE.Q.1234567890"
        pats = [(r["attribute"], G.card_pattern(cn, r["match"])) for r in rules]
        for attr, value, ok in (("userPrincipalName", "1234567890@mil", True), ("userPrincipalName", "1234567890197005@MIL", True),
                                ("sAMAccountName", "1234567890.CTR", True), ("sAMAccountName", "1234567890.civ", True),
                                ("sAMAccountName", "1234567890.%s" % "mil", True), ("userPrincipalName", "1234567890.ctr@mil", False),
                                ("userPrincipalName", "12345678901@mil", False), ("userPrincipalName", "1234567890.adm@mil", False),
                                ("sAMAccountName", "1234567890.adm", False), ("sAMAccountName", "1234567890.ctr.adm", False),
                                ("userPrincipalName", "91234567890@mil", False), ("sAMAccountName", "1234567890@mil", False)):
            self.assertEqual(any(a == attr and p.fullmatch(value) for a, p in pats), ok, (attr, value))
        for bad in ("{edipi}*@mil", "{edipi}?@mil", "{cn}*", "{cn}?x", "*{edipi}@mil", "?{edipi}@mil", "*{cn}"):
            with self.assertRaisesRegex(ValueError, "list the exact suffixes"):
                G.card_matches([{"attribute": "userPrincipalName", "match": bad}])
            self.assertIsNone(G.card_pattern(cn, bad))
        for attr in ("altSecurityIdentities", "employeeID", "employee ID", "mail"):
            with self.assertRaisesRegex(ValueError, "these forms only"):
                G.card_matches([{"attribute": attr, "match": "{edipi}"}])
        self.assertEqual(G.card_matches([{"attribute": "samaccountname", "match": "{edipi}.ctr"}])[0]["attribute"], "sAMAccountName")

class Piv16(unittest.TestCase):
    """1.133.0 (field): the 16-digit PIV form - {edipi}{digits6}@mil matches exactly six ASCII digits after the EDIPI"""

    def test_sixteen_digits_only(self):
        p = G.card_pattern("DOE.JANE.Q.1234567890", "{edipi}{digits6}@mil")
        self.assertTrue(p.fullmatch("1234567890197005@mil"))
        self.assertTrue(p.fullmatch("1234567890000001@MIL"))
        for bad in ("1234567890.admin@mil", "123456789019700@mil", "12345678901970051@mil", "1234567890abcdef@mil",
                    "9234567890197005@mil", "1234567890@mil", "1234567890\u0661\u0662\u0663\u0664\u0665\u0666@mil",
                    "x1234567890197005@mil"):
            self.assertFalse(p.fullmatch(bad), bad)
        self.assertEqual(G.card_matches([{"attribute": "userPrincipalName", "match": "{edipi}{digits6}@mil"}])[0]["match"],
                         "{edipi}{digits6}@mil")
        for loose in ("{edipi}{digits6}*@mil", "{edipi}*{digits6}@mil"):
            with self.assertRaisesRegex(ValueError, "list the exact suffixes"):
                G.card_matches([{"attribute": "userPrincipalName", "match": loose}])


class FieldRules1133(unittest.TestCase):
    """1.133.0: the field's card rules together - sAMAccountName {edipi}.ctr and the 16-digit UPN - on a group read"""

    def test_members_by_samaccountname_and_piv16(self):
        import time as _t
        rules = [{"attribute": "userPrincipalName", "match": "{edipi}@mil"}, {"attribute": "sAMAccountName", "match": "{edipi}.ctr"},
                 {"attribute": "userPrincipalName", "match": "{edipi}{digits6}@mil"}]
        extra = {dn("Doe Jane", "Users"): {"upn": "jane@example.invalid", "sam": "1111111111.CTR", "uac": 512, "alt": []},
                 dn("Roe Rich", "Users"): {"upn": "2222222222197005@mil", "uac": 512, "alt": []},
                 dn("Poe Edgar", "Users"): {"upn": "3333333333.admin@mil", "sam": "3333333333.ctr.adm", "uac": 512, "alt": []}}
        g = G.Groups({"requesters": ["Ops"]}, {"base": BASE, "matches": rules}, opener=opener())
        g.last = {"ok": True, "at": _t.time(), "error": "", "groups": {"requesters": [{"setting": "Ops", "name": "Ops", "found": True, "count": 3, "keys": [
            {"dn": d, "guid": guid(d), "sAMAccountName": [u["sam"]] if u.get("sam") else [], "userPrincipalName": [u["upn"]]} for d, u in extra.items()]}]}}
        with patch.dict(USERS, extra):
            self.assertTrue(g.has("requesters", "DOE.JANE.Q.1111111111"))         # sAMAccountName, any case
            self.assertTrue(g.has("requesters", "ROE.RICH.A.2222222222"))         # the 16-digit UPN
            self.assertFalse(g.has("requesters", "POE.EDGAR.A.3333333333"))       # .ctr.adm and .admin: never
            self.assertTrue(g.card_found("DOE.JANE.Q.1111111111"))


class CodexR2(unittest.TestCase):
    """1.133.0: Codex's second review of the Admin release - card matching (each fails before its fix)"""

    def test_02_a_card_with_two_accounts_gets_no_group(self):
        import time as _t
        reg, adm = dn("Doe Regular", "Users"), dn("Doe Contractor", "Users")
        extra = {reg: {"upn": "1234567890@mil", "uac": 512, "alt": []},
                 adm: {"upn": "doe.adm@example.invalid", "sam": "1234567890.ctr", "uac": 512, "alt": []}}
        g = G.Groups({"approvers": ["Portal-Admins"]}, {"base": BASE, "matches": G.ALL_FORMS}, opener=opener())
        g.last = {"ok": True, "at": _t.time(), "error": "", "groups": {"approvers": [{"name": "Portal-Admins", "found": True,
                  "count": 1, "keys": [{"dn": adm, "guid": guid(adm), "sAMAccountName": ["1234567890.ctr"], "userPrincipalName": [extra[adm]["upn"]]}]}]}}
        with patch.dict(USERS, extra):
            self.assertFalse(g.has("approvers", "DOE.JANE.Q.1234567890"))
            self.assertIn("more than one AD account", g.account("DOE.JANE.Q.1234567890")[1])
        g2 = G.Groups({"approvers": ["Portal-Admins"]}, {"base": BASE, "matches": G.ALL_FORMS}, opener=opener())
        g2.last = g.last
        with patch.dict(USERS, {adm: extra[adm]}):                     # only the one account: its membership counts
            self.assertTrue(g2.has("approvers", "DOE.JANE.Q.1234567890"))
        rules = [{"attribute": "userPrincipalName", "match": "{edipi}{digits6}@mil"}]
        g3 = G.Groups({"approvers": ["Portal-Admins"]}, {"base": BASE, "matches": rules}, opener=opener())
        a, b = dn("Piv One", "Users"), dn("Piv Two", "Users")
        g3.last = {"ok": True, "at": _t.time(), "error": "", "groups": {"approvers": [{"name": "Portal-Admins", "found": True,
                   "count": 1, "keys": [{"dn": a, "guid": guid(a), "userPrincipalName": ["1234567890197005@mil"]}]}]}}
        with patch.dict(USERS, {a: {"upn": "1234567890197005@mil", "uac": 512, "alt": []}, b: {"upn": "1234567890000001@mil", "uac": 512, "alt": []}}):
            self.assertFalse(g3.has("approvers", "DOE.JANE.Q.1234567890"))     # two 16-digit forms of one EDIPI: none counts

    def test_03_04_no_wildcard_anywhere(self):
        for bad in ("{edipi}.*@mil", "svc?.{edipi}@mil", "*.{edipi}@mil", "{edipi}@mil*"):
            with self.assertRaisesRegex(ValueError, "list the exact suffixes"):
                G.card_matches([{"attribute": "userPrincipalName", "match": bad}])
            self.assertIsNone(G.card_pattern("DOE.JANE.Q.1234567890", bad))

    def test_16_odd_suggestions_never_cost_the_membership_read(self):
        class Odd(FakeConn):
            def search(self, base, flt, scope, attributes=None, **kw):
                if flt == "(objectCategory=group)":
                    return self._set([{"dn": 17, "attributes": {}}, {"dn": "CN=Ok,DC=x", "attributes": {}}])
                return FakeConn.search(self, base, flt, scope, attributes, **kw)
        r = G.Reader({"base": BASE, "suggest_groups": True}, opener(Odd()))
        res = r.read(WANT)
        self.assertTrue(res["ok"], res.get("error"))
        self.assertTrue(res["groups"]["approvers"][0]["found"])


class DirectorC(unittest.TestCase):
    """1.133.0 / 1.145.0: the card lookup - domain root unless portal_ldap_user_base is explicitly set
    (never narrowed by legacy portal_ldap_base), enabled only when known, one DN, a guarded and ordered cache"""

    def group(self, member_dn, attrs, base="", user_base=""):
        import time as _t
        g = G.Groups({"approvers": ["Portal-Admins"]}, {"base": base, "user_base": user_base, "matches": G.ALL_FORMS}, opener=opener())     # the five listed
        g.last = {"ok": True, "at": _t.time(), "error": "", "groups": {"approvers": [{"name": "Portal-Admins",
                  "found": True, "count": 1, "keys": [dict({"dn": member_dn, "guid": guid(member_dn)}, **attrs)]}]}}
        return g

    def test_from_the_domain_root_not_legacy_base_unless_user_base_set(self):
        import site_portal as sp
        staff, admins = dn("Doe", "Staff"), dn("Doe Adm", "Admins")
        with patch.dict(USERS, {staff: {"upn": "1234567890@mil", "uac": 512, "alt": []},
                                admins: {"upn": "x@example.invalid", "sam": "1234567890.ctr", "uac": 512, "alt": []}}):
            # Default (empty bases): domain root searched, second account in OU=Admins is caught -> approval refused
            g_root = self.group(staff, {"userPrincipalName": ["1234567890@mil"]}, base="")
            self.assertFalse(g_root.has("approvers", "DOE.JANE.Q.1234567890"))
            # Legacy OU base ONLY (no portal_ldap_user_base): MUST STILL check domain root and block approval access!
            g_legacy = self.group(staff, {"userPrincipalName": ["1234567890@mil"]}, base="OU=Staff," + BASE)
            self.assertFalse(g_legacy.has("approvers", "DOE.JANE.Q.1234567890"))
            self.assertIn("more than one AD account matches this card (2)", g_legacy.account("DOE.JANE.Q.1234567890")[1])
            # Same via site_portal.Config: PORTAL_LDAP_BASE must NOT populate ldap_opts['user_base'] or ldap_opts['group_base']
            cfg_leg = sp.Config({"PORTAL_DATA": tempfile.mkdtemp(), "PORTAL_LDAP_BASE": "OU=Staff," + BASE,
                                 "PORTAL_LDAP_DOMAIN": "corp.example.mil", "PORTAL_AD_CARD_MATCHES": json.dumps(G.ALL_FORMS)})
            self.assertEqual(cfg_leg.ldap_opts["base"], "OU=Staff," + BASE)
            self.assertEqual(cfg_leg.ldap_opts["user_base"], "")
            self.assertEqual(cfg_leg.ldap_opts["group_base"], "")
            self.assertEqual(G.Reader(cfg_leg.ldap_opts).configured_group_bases(), ["OU=Staff," + BASE])
            self.assertTrue(G.Reader(cfg_leg.ldap_opts).legacy_base_only())
            g_cfg = G.Groups({"approvers": ["Portal-Admins"]}, cfg_leg.ldap_opts, opener=opener())
            g_cfg.last = g_legacy.last
            self.assertFalse(g_cfg.has("approvers", "DOE.JANE.Q.1234567890"))
            # Explicit portal_ldap_user_base list (OU=Staff + OU=Admins): both searched & merged, duplicate refused
            g_list = self.group(staff, {"userPrincipalName": ["1234567890@mil"]}, user_base=["OU=Staff," + BASE, "OU=Admins," + BASE])
            self.assertFalse(g_list.has("approvers", "DOE.JANE.Q.1234567890"))
            # Explicit single portal_ldap_user_base: searches only that configured user subtree
            g_one = self.group(staff, {"userPrincipalName": ["1234567890@mil"]}, user_base="OU=Staff," + BASE)
            self.assertTrue(g_one.has("approvers", "DOE.JANE.Q.1234567890"))

    def test_an_account_whose_state_is_not_known_counts_and_grants_nothing(self):
        a, b = dn("Doe", "Staff"), dn("Doe Two", "Staff")
        g = self.group(a, {"userPrincipalName": ["1234567890@mil"]})
        with patch.dict(USERS, {a: {"upn": "1234567890@mil", "uac": 512, "alt": []}, b: {"upn": "y@example.invalid", "sam": "1234567890.civ", "uac": None, "alt": []}}):
            self.assertFalse(g.has("approvers", "DOE.JANE.Q.1234567890"))
        g2 = self.group(a, {"userPrincipalName": ["1234567890@mil"]})
        with patch.dict(USERS, {a: {"upn": "1234567890@mil", "uac": None, "alt": []}}):
            self.assertFalse(g2.has("approvers", "DOE.JANE.Q.1234567890"))
            self.assertIn("state is not known", g2.account("DOE.JANE.Q.1234567890")[1])

    def test_a_reused_dn_never_passes_on_a_membership(self):
        d = dn("Duty", "Staff")
        g = self.group(d, {"userPrincipalName": ["1111111111@mil"]})                  # Alice was at that DN at the group read
        with patch.dict(USERS, {d: {"upn": "2222222222@mil", "uac": 512, "alt": []}}):  # now Bob is
            self.assertFalse(g.has("approvers", "BOB.B.B.2222222222"))

    def test_lookups_of_one_card_never_overlap_and_a_group_read_drops_the_cache(self):
        # Codex 1.133.0 r2: a card's lookups run one at a time (no older answer can land after a newer one)
        import threading
        d = dn("Doe", "Staff")
        g = self.group(d, {"userPrincipalName": ["1234567890@mil"]})
        cn = "DOE.JANE.Q.1234567890"
        real = g.reader.accounts
        inside, most, go = [0], [0], threading.Event()

        def slow(c, base, card, forest):
            inside[0] += 1
            most[0] = max(most[0], inside[0])
            go.wait(2)
            try:
                return real(c, base, card, forest)
            finally:
                inside[0] -= 1
        g.reader.accounts = slow
        g.__dict__["_accts"] = {}
        with patch.dict(USERS, {d: {"upn": "1234567890@mil", "uac": 512, "alt": []}}):
            ts = [threading.Thread(target=lambda: g.account(cn, now=0)) for _ in range(2)]
            for t in ts:
                t.start()
            _t = __import__("time")
            _t.sleep(0.2)
            go.set()
            for t in ts:
                t.join(5)
        self.assertEqual(most[0], 1)
        g.reader.accounts = real
        g.reader.opener = opener()
        g.refresh()                                               # a group read: the cache is dropped
        self.assertEqual(g.__dict__.get("_accts"), {})

    def test_dn_case_and_a_cache_that_never_steps_back(self):
        d = dn("Doe", "Staff")
        g = self.group(d.upper(), {"userPrincipalName": ["1234567890@mil"]})        # Neon #2: the group read spells the DN in capitals
        with patch.dict(USERS, {d: {"upn": "1234567890@mil", "uac": 512, "alt": []}}):
            self.assertTrue(g.has("approvers", "DOE.JANE.Q.1234567890"))
            self.assertIsNotNone(g.account("DOE.JANE.Q.1234567890", now=10 ** 6)[0])
        with patch.dict(USERS, {d: {"upn": "1234567890@mil", "uac": 512, "alt": []},
                                dn("Dup", "Admins"): {"upn": "q@example.invalid", "sam": "1234567890.ctr", "uac": 512, "alt": []}}):
            # Neon #3: an answer stored "in the future" (a clock that stepped back) is never used - looked up again: two, no
            self.assertIsNone(g.account("DOE.JANE.Q.1234567890", now=10 ** 6 - 1000)[0])

    def test_a_refused_login_holds_the_lookups(self):
        d = dn("Doe", "Staff")
        g = self.group(d, {"userPrincipalName": ["1234567890@mil"]})
        tries = []

        def refused(_o):
            tries.append(1)
            return None, "", "dc01.corp.example.mil:636 the bind was refused (invalidCredentials)"
        g.reader.opener = refused
        self.assertIsNone(g.account("DOE.JANE.Q.1234567890")[0])
        self.assertIsNone(g.account("ROE.RICH.A.2222222222")[0])
        self.assertEqual(len(tries), 1)                             # the second card never binds with the refused login
        self.assertFalse(g.fresh(g.last))


class CodexR3Cards(DirectorC):
    """1.133.0: Codex's final review - the closed card forms (each fails before its fix)"""

    def test_01_only_the_five_forms(self):
        for attr, match in (("sAMAccountName", "{edipi}.adm"), ("userPrincipalName", "{edipi}.ctr@mil"), ("sAMAccountName", "{edipi}"),
                            ("userPrincipalName", "{cn}@mil")):
            with self.assertRaisesRegex(ValueError, "these forms only"):
                G.card_matches([{"attribute": attr, "match": match}])
        self.assertEqual(len(G.card_matches(G.ALL_FORMS)), 5)
        self.assertEqual(G.card_matches(None), [{"attribute": "userPrincipalName", "match": "{edipi}@mil"}])   # R1: 1.132.0's rule

    def test_02_an_account_naming_two_edipis_is_nobodys(self):
        d = dn("Shared", "Staff")
        attrs = {"userPrincipalName": ["1111111111@mil"], "sAMAccountName": ["2222222222.civ"]}
        for card in ("ONE.A.A.1111111111", "TWO.B.B.2222222222"):
            g = self.group(d, attrs)
            with patch.dict(USERS, {d: {"upn": "1111111111@mil", "sam": "2222222222.civ", "uac": 512, "alt": []}}):
                self.assertFalse(g.has("approvers", card), card)

    def test_03_ascii_only(self):
        p = G.card_pattern("DOE.JANE.Q.1234567890", "{edipi}.mil")
        self.assertFalse(p.fullmatch("1234567890.m\u0131l"))                 # dotless i
        self.assertFalse(p.fullmatch("1234567890.%s\u200b" % "MIL"))
        self.assertTrue(p.fullmatch("1234567890.%s" % "MIL"))
        self.assertFalse(G.card_pattern("X.1234567890", "{edipi}{digits6}@mil").fullmatch("1234567890\u0661\u0662\u0663\u0664\u0665\u0666@mil"))
        d = dn("Doe", "Staff")
        g = self.group(d, {"userPrincipalName": ["1234567890X@mil"], "sAMAccountName": ["1234567890.m\u0131l"]})
        with patch.dict(USERS, {d: {"upn": "1234567890X@mil", "sam": "1234567890.m\u0131l", "uac": 512, "alt": []}}):
            self.assertFalse(g.has("approvers", "DOE.JANE.Q.1234567890"))

    def test_04_a_candidate_without_its_value_makes_the_card_ambiguous(self):
        d, d2 = dn("Doe", "Staff"), dn("Doe Two", "Staff")

        class Bare(FakeConn):                         # the DC returns a second entry without the value it matched on
            def search(self, base, flt, scope, attributes=None, **kw):
                ok = FakeConn.search(self, base, flt, scope, attributes, **kw)
                if flt.startswith("(&(objectCategory=person)(objectClass=user)(!(userAccountControl") and "(|" in flt:
                    self.response.append({"type": "searchResEntry", "dn": d2, "attributes": {"userAccountControl": 512, "objectGUID": guid(d2)}})
                return ok
        g = self.group(d, {"userPrincipalName": ["1234567890@mil"]})
        g.reader.opener = opener(Bare())
        with patch.dict(USERS, {d: {"upn": "1234567890@mil", "uac": 512, "alt": []}}):
            self.assertFalse(g.has("approvers", "DOE.JANE.Q.1234567890"))
            self.assertIn("more than one", g.account("DOE.JANE.Q.1234567890")[1])

    def test_05_a_new_account_at_an_old_dn_gets_nothing(self):
        d = dn("Duty", "Staff")
        g = self.group(d, {"userPrincipalName": ["1234567890@mil"]})                    # the old account at the group read
        with patch.dict(USERS, {d: {"upn": "x@example.invalid", "sam": "1234567890.civ", "uac": 512, "alt": [], "guid": "f" * 32}}):
            self.assertFalse(g.has("approvers", "DOE.JANE.Q.1234567890"))                 # same DN, another objectGUID


for _n in [n for n in vars(DirectorC) if n.startswith("test_")]:
    setattr(CodexR3Cards, _n, None)


class CodexR4(DirectorC):
    """1.133.0: Codex review round 4 - both attributes always read, a partly read candidate, the bind hold (each fails before its fix)"""

    def rules_group(self, member_dn, attrs, rules):
        g = self.group(member_dn, attrs)
        g2 = G.Groups({"approvers": ["Portal-Admins"]}, {"base": BASE, "matches": rules}, opener=opener())
        g2.last = g.last
        return g2

    def test_02_both_attributes_whatever_forms_the_site_enabled(self):
        d = dn("Shared", "Staff")
        attrs = {"userPrincipalName": ["1111111111@mil"], "sAMAccountName": ["2222222222.civ"]}
        g = self.rules_group(d, attrs, [{"attribute": "userPrincipalName", "match": "{edipi}@mil"}])     # only the plain UPN form
        conn = FakeConn()
        g.reader.opener = opener(conn)
        with patch.dict(USERS, {d: {"upn": "1111111111@mil", "sam": "2222222222.civ", "uac": 512, "alt": []}}):
            self.assertFalse(g.has("approvers", "ONE.A.A.1111111111"))
            self.assertIn("another EDIPI", g.account("ONE.A.A.1111111111")[1])
        self.assertEqual(g.reader.attributes, ["userPrincipalName", "sAMAccountName"])       # the group read takes both too
        # the group read's own entry: its values name another EDIPI under a form the site did not enable - no group counts
        d2 = dn("Doe", "Staff")
        g3 = self.rules_group(d2, {"userPrincipalName": ["1234567890@mil"], "sAMAccountName": ["2222222222.ctr"]},
                              [{"attribute": "userPrincipalName", "match": "{edipi}@mil"}])
        with patch.dict(USERS, {d2: {"upn": "1234567890@mil", "sam": "jdoe", "uac": 512, "alt": []}}):
            self.assertFalse(g3.has("approvers", "DOE.JANE.Q.1234567890"))

    def test_04_a_partly_read_candidate_counts(self):
        d, d2 = dn("Doe", "Staff"), dn("Doe Two", "Staff")

        class Partly(FakeConn):                       # the second entry matched on its sAMAccountName, which is not returned
            def search(self, base, flt, scope, attributes=None, **kw):
                ok = FakeConn.search(self, base, flt, scope, attributes, **kw)
                if flt.startswith("(&(objectCategory=person)(objectClass=user)(!(userAccountControl") and "(|" in flt:
                    self.response.append({"type": "searchResEntry", "dn": d2, "attributes": {
                        "userAccountControl": 512, "objectGUID": guid(d2), "userPrincipalName": "2222222222@mil"}})
                return ok
        rules = [{"attribute": "userPrincipalName", "match": "{edipi}@mil"}, {"attribute": "sAMAccountName", "match": "{edipi}.ctr"}]
        g = self.rules_group(d, {"userPrincipalName": ["1111111111@mil"], "sAMAccountName": ["jdoe"]}, rules)
        g.reader.opener = opener(Partly())
        with patch.dict(USERS, {d: {"upn": "1111111111@mil", "sam": "jdoe", "uac": 512, "alt": []}}):
            self.assertFalse(g.has("approvers", "DOE.JANE.Q.1111111111"))
            self.assertIn("more than one", g.account("DOE.JANE.Q.1111111111")[1])

    def test_new_04_a_fully_read_neighbour_is_not_a_candidate(self):
        d, adm = dn("Doe", "Staff"), dn("Doe Adm", "Staff")
        g = self.group(d, {"userPrincipalName": ["1234567890@mil"], "sAMAccountName": ["jdoe"]})
        with patch.dict(USERS, {d: {"upn": "1234567890@mil", "sam": "jdoe", "uac": 512, "alt": []},
                                adm: {"upn": "1234567890.adm@mil", "sam": "jdoe.adm", "uac": 512, "alt": []}}):
            self.assertTrue(g.has("approvers", "DOE.JANE.Q.1234567890"))          # the 16-digit filter's neighbour: not the card's

    def test_07_a_read_already_bound_never_lifts_the_hold(self):
        d = dn("Doe", "Staff")
        g = self.group(d, {"userPrincipalName": ["1234567890@mil"]})
        real_read = g.reader.read

        def read_while_a_card_is_refused(want):
            g.reader.opener = lambda _o: (None, "", "dc01.corp.example.mil:636 the bind was refused (invalidCredentials)")
            self.assertIsNone(g.account("ROE.RICH.A.2222222222")[0])          # a card lookup's bind is refused meanwhile
            g.reader.opener = opener()
            return real_read(want)                                            # the group read (bound before) succeeds
        g.reader.read = read_while_a_card_is_refused
        g.refresh()
        self.assertFalse(g.last["ok"])
        self.assertIn("invalidCredentials", g.last["error"])
        self.assertGreater(g.next_at, time.time() + 10 ** 8)                  # held until the LDAP login is refreshed
        tries = []
        g.reader.opener = lambda _o: (tries.append(1), (FakeConn(), "dc01", ""))[1]
        g.reader.read = real_read
        self.assertIsNone(g.account("DOE.JANE.Q.1234567890")[0])
        g.refresh()                                                           # a refresh called while held
        self.assertEqual(tries, [])                                           # no further bind
        self.assertFalse(g.last["ok"])

    def test_neon_r4_2_escaped_bytes_in_a_cn_stay_as_they_are(self):
        import site_portal as sp
        h = lambda d: {"X-SSL-Client-Verify": "SUCCESS", "X-SSL-Client-S-DN": d}      # noqa: E731
        self.assertNotEqual(sp.who(h(r"CN=EXAMPLE.ADMIN\20,O=Example"))[0], "EXAMPLE.ADMIN")
        self.assertNotEqual(sp.who(h(r"CN=TEST.1111111111\C2\A0,O=Example"))[0], "TEST.1111111111")
        self.assertNotIn("\x00", sp.who(h(r"CN=\00a blank entry,O=Example"))[0] or "")

    def test_new_05_one_objectguid_in_binary_and_text(self):
        import uuid
        u = uuid.UUID("00112233-4455-4677-8899-aabbccddeeff")
        self.assertEqual(G._guid(u.bytes_le), G._guid("{00112233-4455-4677-8899-aabbccddeeff}"))
        self.assertEqual(G._guid([u.bytes_le]), "00112233445546778899aabbccddeeff")
        self.assertEqual(G._guid(b"short"), "")


    def test_neon_r4_1_an_incomplete_candidate_naming_another_edipi_still_counts(self):
        one, two = dn("One", "Staff"), dn("Two", "Staff")

        class Omits(FakeConn):                        # Two matched on sAMAccountName=1111111111.ctr; the DC leaves it out
            def search(self, base, flt, scope, attributes=None, **kw):
                ok = FakeConn.search(self, base, flt, scope, attributes, **kw)
                if flt.startswith("(&(objectCategory=person)(objectClass=user)(!(userAccountControl") and "(|" in flt:
                    self.response.append({"type": "searchResEntry", "dn": two, "attributes": {
                        "userAccountControl": 512, "objectGUID": guid(two), "userPrincipalName": "2222222222@mil"}})
                return ok
        for rules in (None, [{"attribute": "userPrincipalName", "match": "{edipi}@mil"}, {"attribute": "sAMAccountName", "match": "{edipi}.ctr"}]):
            with self.subTest(rules=rules):
                g = self.rules_group(one, {"userPrincipalName": ["1111111111@mil"], "sAMAccountName": ["one"]}, rules)
                g.reader.opener = opener(Omits())
                with patch.dict(USERS, {one: {"upn": "1111111111@mil", "sam": "one", "uac": 512, "alt": []}}):
                    self.assertFalse(g.has("approvers", "ONE.A.A.1111111111"))
                    self.assertIn("more than one", g.account("ONE.A.A.1111111111")[1])

    def test_neon_r4_5_wildcard_neighbours_fully_read_never_lock_the_card_out(self):
        d = dn("Doe Jane", "Users")
        for upn in ("1234567890.adm@mil", "12345678901@mil", "123456789012345@mil"):
            with self.subTest(neighbour=upn):
                other = dn("Neighbour", "Admins")
                g = self.group(d, {"userPrincipalName": ["1234567890@mil"], "sAMAccountName": ["jane"]})
                with patch.dict(USERS, {d: {"upn": "1234567890@mil", "sam": "jane", "uac": 512, "alt": []},
                                        other: {"upn": upn, "sam": "jane.adm", "uac": 512, "alt": []}}):
                    self.assertTrue(g.has("approvers", "DOE.JANE.Q.1234567890"))


for _n in [n for n in vars(DirectorC) if n.startswith("test_")]:
    setattr(CodexR4, _n, None)


class Codex1330s(DirectorC):
    """1.133.0: Codex's review of the split release (rel-1330s 6ab8f57a) - each fails before its fix"""

    LOOKUP = "(&(objectCategory=person)(objectClass=user)(!(userAccountControl"

    def test_01_a_sole_partly_read_account_grants_nothing(self):
        d = dn("Doe", "Staff")
        g = self.group(d, {"userPrincipalName": ["1111111111@mil"]})
        with patch.dict(USERS, {d: {"upn": "1111111111@mil", "sam": None, "uac": 512, "alt": []}}):     # its SAM is not returned
            self.assertFalse(g.has("approvers", "DOE.JANE.Q.1111111111"))
            self.assertIn("state is not known", g.account("DOE.JANE.Q.1111111111")[1])

    def test_02_10_the_rules_as_set(self):
        import site_portal as sp
        one = [{"attribute": "userPrincipalName", "match": "{edipi}@mil"}]
        self.assertEqual(sp.card_rules_of({"PORTAL_AD_CARD_ATTRIBUTE": "userPrincipalName", "PORTAL_AD_CARD_MATCH": "{edipi}@mil"}), one)
        self.assertEqual(sp.card_rules_of({"PORTAL_AD_CARD_MATCH": "{edipi}@mil"}), one)
        self.assertEqual(sp.card_rules_of({"PORTAL_AD_CARD_ATTRIBUTE": "sAMAccountName", "PORTAL_AD_CARD_MATCH": "{edipi}.ctr"}),
                         [{"attribute": "sAMAccountName", "match": "{edipi}.ctr"}])
        self.assertEqual(sp.card_rules_of({}), one)                                 # R1: nothing set - 1.132.0's rule only
        self.assertEqual(sp.card_rules_of({"PORTAL_AD_CARD_ATTRIBUTE": "userPrincipalName"}), one)       # R2: exactly {edipi}@mil
        for bad in ("", "  ", [], {}, None, 7, ["userPrincipalName"]):                                # R5/R6: AD off, never a default
            for key in ("PORTAL_AD_CARD_ATTRIBUTE", "PORTAL_AD_CARD_MATCH"):
                self.assertEqual(sp.card_rules_of({key: bad}), "unreadable", (key, bad))
        c = sp.Config({"PORTAL_DATA": tempfile.mkdtemp(), "PORTAL_APPROVER_GROUPS": '["AAP-Approvers"]', "PORTAL_LDAP_BASE": BASE,
                       "PORTAL_AD_CARD_MATCH": ""})
        self.assertIsNone(c.ad_groups)
        self.assertIn("card rules are not usable", c.ad_groups_why)
        c = sp.Config({"PORTAL_DATA": tempfile.mkdtemp(), "PORTAL_APPROVER_GROUPS": '["AAP-Approvers"]', "PORTAL_LDAP_BASE": BASE})
        self.assertEqual(c.ad_groups.reader.matches, one)
        self.assertEqual(sp.card_rules_of({"PORTAL_AD_CARD_ATTRIBUTE": "sAMAccountName", "PORTAL_AD_CARD_MATCH": "{edipi}.civ",
                                           "PORTAL_AD_CARD_MATCHES": '[{"attribute": "sAMAccountName", "match": "{edipi}.ctr"}]'}), "conflict")
        c = sp.Config({"PORTAL_DATA": tempfile.mkdtemp(), "PORTAL_APPROVER_GROUPS": '["AAP-Approvers"]', "PORTAL_LDAP_BASE": BASE,
                       "PORTAL_AD_CARD_MATCH": "{edipi}.civ", "PORTAL_AD_CARD_MATCHES": '[{"attribute": "sAMAccountName", "match": "{edipi}.ctr"}]'})
        self.assertIsNone(c.ad_groups)
        self.assertIn("both in the settings", c.ad_groups_why)
        for bad in ("null", "", "[", None, "{}", {"a": 1}, 7):
            self.assertEqual(sp.card_rules_of({"PORTAL_AD_CARD_MATCHES": bad}), "unreadable", bad)
        self.assertEqual(sp.card_rules_of({"PORTAL_AD_CARD_MATCHES": "[]"}), [])
        # a 1.132.0 settings file (the default pair): the plain UPN only - a .ctr-only account is no match
        c = sp.Config({"PORTAL_DATA": tempfile.mkdtemp(), "PORTAL_APPROVER_GROUPS": '["AAP-Approvers"]', "PORTAL_LDAP_BASE": BASE,
                       "PORTAL_AD_CARD_ATTRIBUTE": "userPrincipalName", "PORTAL_AD_CARD_MATCH": "{edipi}@mil"})
        self.assertEqual(c.ad_groups.reader.matches, one)
        # null at runtime: no card is matched in AD (named lists only), said - never the five
        c = sp.Config({"PORTAL_DATA": tempfile.mkdtemp(), "PORTAL_APPROVER_GROUPS": '["AAP-Approvers"]', "PORTAL_LDAP_BASE": BASE,
                       "PORTAL_AD_CARD_MATCHES": "null"})
        self.assertIsNone(c.ad_groups)
        self.assertIn("card rules are not usable", c.ad_groups_why)

    def test_r2_1_a_partial_row_stays_partial(self):
        d = dn("Doe", "Staff")
        test = self

        class Twice(FakeConn):                        # the same account on two pages: first without its SAM, then whole
            def search(self, base, flt, scope, attributes=None, **kw):
                ok = FakeConn.search(self, base, flt, scope, attributes, **kw)
                if flt.startswith(test.LOOKUP) and "(|" in flt and self.response:
                    whole = self.response[0]
                    part = dict(whole, attributes={k: v for k, v in whole["attributes"].items() if k != "sAMAccountName"})
                    self.response = [part, whole]
                return ok
        g = self.group(d, {"userPrincipalName": ["1234567890@mil"], "sAMAccountName": ["jdoe"]})
        g.reader.opener = opener(Twice())
        with patch.dict(USERS, {d: {"upn": "1234567890@mil", "sam": "jdoe", "uac": 512, "alt": []}}):
            self.assertFalse(g.has("approvers", "DOE.JANE.Q.1234567890"))
            self.assertIn("state is not known", g.account("DOE.JANE.Q.1234567890")[1])

    def test_r2_old_match_never_joins_a_new_membership(self):
        import time as _t
        d = dn("Doe", "Staff")
        rules = [{"attribute": "userPrincipalName", "match": "{edipi}@mil"}]
        # the member entry names the card only through a .ctr SAM - not a form this site uses
        g = G.Groups({"approvers": ["Portal-Admins"]}, {"base": BASE, "matches": rules}, opener=opener())
        g.last = {"ok": True, "at": _t.time(), "error": "", "groups": {"approvers": [{"name": "Portal-Admins", "found": True, "count": 1,
                  "keys": [{"dn": d, "guid": guid(d), "userPrincipalName": ["x@example.invalid"], "sAMAccountName": ["1234567890.ctr"]}]}]}}
        with patch.dict(USERS, {d: {"upn": "1234567890@mil", "sam": "jdoe", "uac": 512, "alt": []}}):
            self.assertIsNotNone(g.account("DOE.JANE.Q.1234567890")[0])      # the lookup: the plain UPN, one account
            self.assertFalse(g.has("approvers", "DOE.JANE.Q.1234567890"))

    def test_r2_a_group_read_begun_after_the_answer_decides_nothing(self):
        d = dn("Doe", "Staff")
        g = self.group(d, {"userPrincipalName": ["1234567890@mil"]})
        real = g._account

        def then_a_read(cn, now=None):
            res = real(cn, now)
            g.last = dict(g.last, at=res[1] + 1)                              # a group read began after the answer
            return res
        g._account = then_a_read
        with patch.dict(USERS, {d: {"upn": "1234567890@mil", "uac": 512, "alt": []}}):
            self.assertFalse(g.has("approvers", "DOE.JANE.Q.1234567890"))

    def test_r2_no_bind_before_a_good_group_read(self):
        g = G.Groups({"approvers": ["Portal-Admins"]}, {"base": BASE}, opener=opener())
        tries = []
        g.reader.opener = lambda _o: (tries.append(1), (FakeConn(), "dc01", ""))[1]
        self.assertFalse(g.has("approvers", "DOE.JANE.Q.1234567890"))        # never read yet
        g.last = {"ok": False, "at": 0, "error": "x", "groups": {}}
        self.assertFalse(g.has("approvers", "DOE.JANE.Q.1234567890"))        # a failed read
        self.assertEqual(tries, [])

    def test_04_a_group_read_during_the_lookup_decides(self):
        import time as _t
        d = dn("Doe", "Staff")
        g = self.group(d, {"userPrincipalName": ["1234567890@mil"]})
        real = g.reader.accounts

        def read_lands(c, base, card, forest):
            out = real(c, base, card, forest)
            g.reader.read = lambda want: {"ok": True, "at": _t.time(), "error": "", "server": "", "groups": {"approvers": [
                {"name": "Portal-Admins", "found": True, "count": 0, "keys": []}]}}          # Jane is no longer a member
            g.refresh()
            return out
        g.reader.accounts = read_lands
        with patch.dict(USERS, {d: {"upn": "1234567890@mil", "uac": 512, "alt": []}}):
            self.assertFalse(g.has("approvers", "DOE.JANE.Q.1234567890"))

    def test_05_one_dn_two_guids_is_two_accounts(self):
        d = dn("Doe", "Staff")
        test = self

        class TwoGuids(FakeConn):
            def search(self, base, flt, scope, attributes=None, **kw):
                ok = FakeConn.search(self, base, flt, scope, attributes, **kw)
                if flt.startswith(test.LOOKUP) and "(|" in flt:
                    self.response.append(dict(self.response[0], attributes=dict(self.response[0]["attributes"], objectGUID="e" * 32)))
                return ok
        g = self.group(d, {"userPrincipalName": ["1234567890@mil"]})
        g.reader.opener = opener(TwoGuids())
        with patch.dict(USERS, {d: {"upn": "1234567890@mil", "uac": 512, "alt": []}}):
            self.assertFalse(g.has("approvers", "DOE.JANE.Q.1234567890"))
            self.assertIn("more than one", g.account("DOE.JANE.Q.1234567890")[1])

    def test_06_a_paged_search_without_its_end_marker_fails(self):
        d = dn("Doe", "Staff")
        test = self

        class NoEnd(FakeConn):
            def search(self, base, flt, scope, attributes=None, **kw):
                ok = FakeConn.search(self, base, flt, scope, attributes, **kw)
                if flt.startswith(test.LOOKUP) and "(|" in flt:
                    self.result = dict(self.result, controls={})
                return ok
        g = self.group(d, {"userPrincipalName": ["1234567890@mil"]})
        g.reader.opener = opener(NoEnd())
        with patch.dict(USERS, {d: {"upn": "1234567890@mil", "uac": 512, "alt": []}}):
            self.assertFalse(g.has("approvers", "DOE.JANE.Q.1234567890"))
            self.assertIn("could not be looked up", g.account("DOE.JANE.Q.1234567890")[1])

    def test_08_no_base_guessed_from_a_dc_name(self):
        r = G.Reader({"servers": [{"fqdn": "dc01.child.corp.example.mil"}]}, opener())

        class NoRoot(FakeConn):
            def search(self, base, flt, scope, attributes=None, **kw):
                self.response, self.result = [], {"result": 1, "description": "operationsError"}
                return False
        self.assertEqual(r.roots(NoRoot())[0], "")
        self.assertEqual(G.Reader({"domain": "corp.example.mil"}, opener()).roots(NoRoot())[0], BASE)

    def test_09_only_a_card_shaped_cn_is_looked_up(self):
        import site_portal as sp
        for ok in ("DOE.JANE.Q.1234567890", "DOE.JANE.1234567890", "O'NEIL-SMITH.ANN MARIE.Q.1234567890"):
            self.assertTrue(G.card_cn(ok), ok)
        for bad in ("1234567890", "EXAMPLE.1234567890", "A.B.C.D.E.F.1234567890", "DOE.JANE.Q.12345678901", "DOE..Q.1234567890"):
            self.assertFalse(G.card_cn(bad), bad)
        d = dn("Doe", "Staff")
        g = self.group(d, {"userPrincipalName": ["1234567890@mil"]})
        tries = []
        g.reader.opener = lambda _o: (tries.append(1), (FakeConn(), "dc01", ""))[1]
        self.assertIsNone(g.account("1234567890")[0])
        self.assertEqual(tries, [])                                            # no lookup at all
        h = {"X-SSL-Client-Verify": "SUCCESS", "X-SSL-Client-S-DN": "CN=DOE.JANE.Q.1234567890,CN=ROE.RICH.A.2222222222,O=Example"}
        self.assertIsNone(sp.who(h)[0])

    def test_12_a_refusal_holds_even_when_the_marker_is_scrubbed(self):
        calls = []

        def refused(*a, **kw):
            calls.append(1)
            return None, None, "the bind was refused: invalidCredentials"
        r = G.Reader({"servers": [{"fqdn": "dc01.corp.example.mil"}, {"fqdn": "dc02.corp.example.mil"}], "user": "u",
                      "password": "Credentials"})
        with patch.object(G.sl, "connect", refused):
            self.assertIsNone(r.open()[0])
            self.assertIsNone(r.open()[0])
        self.assertEqual(calls, [1])                                           # one bind, never the next DC, never again
        self.assertTrue(r.refused)


    def test_neon_1_the_matched_account_without_its_sam_grants_nothing(self):
        d = dn("Shared", "Staff")
        g = self.group(d, {"userPrincipalName": ["1111111111@mil"]})
        for rules in (None, [{"attribute": "userPrincipalName", "match": "{edipi}@mil"}]):
            with self.subTest(rules=rules):
                g2 = G.Groups({"approvers": ["Portal-Admins"]}, {"base": BASE, "matches": rules}, opener=opener())
                g2.last = g.last
                # the real sAMAccountName (2222222222.ctr) is hidden from the bind account
                with patch.dict(USERS, {d: {"upn": "1111111111@mil", "sam": None, "uac": 512, "alt": []}}):
                    self.assertFalse(g2.has("approvers", "ONE.A.A.1111111111"))

    def test_neon_2_odd_root_values_fall_back_to_the_domain(self):
        for v in ([None], [b"DC=corp,DC=example,DC=mil"], [7]):
            class Odd(FakeConn):
                def search(self, base, flt, scope, attributes=None, **kw):
                    return self._set([{"dn": "", "attributes": {"defaultNamingContext": v}}])
            self.assertEqual(G.Reader({"domain": "corp.example.mil"}, opener()).roots(Odd())[0], BASE, v)

    def test_neon_3_a_refusal_drops_cached_answers_and_is_said(self):
        d = dn("Doe", "Staff")
        said = []
        g = self.group(d, {"userPrincipalName": ["1234567890@mil"]})
        g.on_change = said.append
        with patch.dict(USERS, {d: {"upn": "1234567890@mil", "uac": 512, "alt": []}}):
            self.assertIsNotNone(g.account("DOE.JANE.Q.1234567890")[0])       # cached yes
            g.reader.opener = lambda _o: (None, "", "dc01.corp.example.mil:636 the bind was refused (invalidCredentials)")
            self.assertIn("held until the LDAP login is refreshed", g.account("ROE.RICH.A.2222222222")[1])
            self.assertIsNone(g.account("DOE.JANE.Q.1234567890")[0])          # the cached yes no longer counts
        self.assertTrue(said and not said[-1]["ok"])

    def test_neon_6_nothing_to_look_up_binds_nothing(self):
        d = dn("Doe", "Staff")
        tries = []
        g = self.group(d, {"userPrincipalName": ["1234567890@mil"]})
        g2 = G.Groups({"approvers": ["Portal-Admins"]}, {"base": BASE, "matches": []}, opener=opener())
        g2.last = g.last
        for gg, cn in ((g, "NOT.A.CARD"), (g2, "DOE.JANE.Q.1234567890")):
            gg.reader.opener = lambda _o: (tries.append(1), (FakeConn(), "dc01", ""))[1]
            self.assertFalse(gg.has("approvers", cn))
        self.assertEqual(tries, [])


    def test_gate_r10_reads_are_timed_by_the_monotonic_clock(self):
        import threading
        g = G.Groups({"approvers": ["Portal-Admins"]}, {"base": BASE}, opener=opener())
        ran = threading.Event()
        g.refresh = lambda: (ran.set(), g.stop.set())
        g.next_at, g.next_mono = time.time() + 10 ** 6, 0.0          # the wall clock says later, the monotonic one: now
        g.start()
        self.assertTrue(ran.wait(3))
        g2 = self.group(dn("Doe", "Staff"), {})
        g2.reader.opener = opener()
        g2.refresh()
        self.assertAlmostEqual(g2.next_mono, time.monotonic() + g2.seconds, delta=5)

    def test_card_and_group_share_bind_guard_after_password_expires(self):
        import threading
        entered, release = threading.Event(), threading.Event()
        calls = []

        def expired(opts):
            calls.append(1)
            entered.set()
            release.wait(3)
            return None, "", "the bind was refused (invalidCredentials)"

        reader = G.Reader({}, opener())
        self.assertIsNotNone(reader.open()[0])
        reader.opener = expired
        group = threading.Thread(target=reader.open)
        card = threading.Thread(target=reader.open, kwargs={"card": True})
        group.start()
        self.assertTrue(entered.wait(3))
        card.start()
        card.join(0.1)  # give a second, unguarded opener time to enter
        release.set()
        group.join(3)
        card.join(3)
        self.assertFalse(group.is_alive() or card.is_alive())
        self.assertEqual(calls, [1])
        self.assertTrue(reader.refused)

    def test_card_bind_does_not_wait_for_group_search(self):
        import threading
        entered, release = threading.Event(), threading.Event()
        reader = G.Reader({"base": BASE}, opener())
        search = reader.search

        def slow(*args, **kwargs):
            entered.set()
            release.wait(5)
            return search(*args, **kwargs)

        reader.search = slow
        group = threading.Thread(target=reader.read, args=(WANT,))
        group.start()
        try:
            self.assertTrue(entered.wait(3))
            card = threading.Thread(target=reader.open, kwargs={"card": True})
            card.start()
            card.join(2)
            self.assertFalse(card.is_alive())
        finally:
            release.set()
            group.join(3)


for _n in [n for n in vars(DirectorC) if n.startswith("test_")]:
    setattr(Codex1330s, _n, None)


class Review1120(unittest.TestCase):
    """The review's findings (Codex): an ambiguous name, a match that names nobody, a partial read, a stale read, a member
    without userAccountControl, a URI as server, a wrong password on every DC, a new card of the same person."""

    def test_1_two_groups_of_one_name_count_for_nobody(self):
        GROUPS[dn("AAP-Approvers", "Other")] = [dn("Sam Operator", "Users")]
        try:
            g = G.Groups({"approvers": ["AAP-Approvers"]}, {"base": BASE}, opener=opener())
            g.refresh()
            st = g.status("approvers")
            self.assertEqual((st["groups"][0]["found"], st["groups"][0]["why"]), (False, "2 groups have this name - give its DN"))
            self.assertFalse(g.has("approvers", "APPROVER.ALEX.B.3456789012"))
            self.assertFalse(g.has("approvers", "OPERATOR.SAM.J.2345678901"))
        finally:
            del GROUPS[dn("AAP-Approvers", "Other")]

    def test_2_the_match_names_the_person(self):
        self.assertEqual(G.card_key("APPROVER.ALEX.B.3456789012", "*@mil"), "")                   # no placeholder: matches nobody
        self.assertIsNone(G.card_pattern("APPROVER.ALEX.B.3456789012", "*@mil"))
        self.assertFalse(G.card_pattern("APPROVER.ALEX.B.3456789012").fullmatch("13456789012@mil"))   # a whole value, not a part
        with self.assertRaisesRegex(ValueError, r"needs \{edipi\} or \{cn\}"):
            G.Groups(WANT, {"base": BASE}, match="*@mil", opener=opener())

    def test_3_a_partial_read_is_no_read(self):
        class Partial(FakeConn):
            def search(self, base, flt, scope, attributes=None, **kw):
                ok = FakeConn.search(self, base, flt, scope, attributes, **kw)
                if "memberOf:" in flt:
                    self.result = {"result": 3, "description": "timeLimitExceeded"}                  # entries, then the limit
                    return False
                return ok
        g = G.Groups(WANT, {"base": BASE}, opener=opener(Partial()))
        r = g.refresh()
        self.assertFalse(r["ok"])
        self.assertIn("timeLimitExceeded", r["error"])
        self.assertFalse(g.has("approvers", "APPROVER.ALEX.B.3456789012"))

    def test_4_a_read_too_old_counts_for_nobody(self):
        g = G.Groups(WANT, {"base": BASE}, opener=opener())
        g.refresh()
        self.assertTrue(g.has("approvers", "APPROVER.ALEX.B.3456789012"))
        g.last["at"] -= g.seconds + 2 * G.RETRY + 1                                                  # the next read hangs
        self.assertFalse(g.has("approvers", "APPROVER.ALEX.B.3456789012"))
        self.assertFalse(g.status("approvers")["ok"])
        self.assertEqual(g.status("approvers")["error"], "the last read is too old")                 # said ...
        self.assertEqual(g.status("approvers")["groups"][0]["count"], None)                          # ... but it is not counted

    def test_5_no_user_account_control_is_not_counted(self):
        class NoUac(FakeConn):
            def search(self, base, flt, scope, attributes=None, **kw):
                ok = FakeConn.search(self, base, flt, scope, attributes, **kw)
                for e in self.response:
                    (e.get("attributes") or {}).pop("userAccountControl", None)
                return ok
        g = G.Groups(WANT, {"base": BASE}, opener=opener(NoUac()))
        g.refresh()
        self.assertFalse(g.has("approvers", "APPROVER.ALEX.B.3456789012"))

    def test_6_a_uri_is_no_server_and_a_wrong_password_is_tried_once(self):
        calls = []

        def fake_connect(fqdn, address, port, how, *a, **k):
            calls.append((fqdn, port, how))
            return None, 3, "the bind was refused - invalidCredentials: 80090308: LdapErr ... password Pw-Secret-1 rejected"
        real = G.sl.connect
        G.sl.connect = fake_connect
        try:
            r = G.Reader({"user": "svc", "password": "Pw-Secret-1", "starttls": True,
                          "servers": [{"name": "ldap://dc00.corp.example.mil"}, {"name": "dc01.corp.example.mil"}, {"name": "dc02.corp.example.mil"}]})
            conn, _server, err = r.open()
        finally:
            G.sl.connect = real
        self.assertEqual(calls, [("dc01.corp.example.mil", 636, "ldaps")])                         # the URI left out; one bind, no more
        self.assertIsNone(conn)
        self.assertNotIn("Pw-Secret-1", err)
        self.assertIn("***", err)
        import site_ldap
        self.assertIn("not a URI", site_ldap.connect("x", "ldap://x", 389, "ldaps")[2] if site_ldap.ldap3 else "not a URI")


class Review1120b(unittest.TestCase):
    """The second pass: a value with a trailing newline, a short DC name, a busy DC, a wrong password held, one base
    whichever DC answers, a clock set back, a short password in an error, a bad port."""

    def test_1_the_whole_value(self):
        self.assertIsNone(G.card_pattern("APPROVER.ALEX.B.3456789012").fullmatch("3456789012@mil\n"))
        self.assertIsNotNone(G.card_pattern("APPROVER.ALEX.B.3456789012").fullmatch("3456789012@mil"))

    def test_2_a_short_name_gets_the_domain_and_one_base(self):
        r = G.Reader({"domain": "corp.example.mil", "servers": [{"name": "dc01", "address": "192.0.2.11"}, {"name": "192.0.2.12"}]})
        self.assertEqual(r.servers(), [{"fqdn": "dc01.corp.example.mil", "address": "192.0.2.11"}, {"fqdn": "192.0.2.12", "address": "192.0.2.12"}])
        r2 = G.Reader({"servers": [{"name": "dc01.corp.example.mil"}, {"name": "dc07.other.example.mil"}]})
        self.assertEqual(r2.base(FakeConn()), BASE)                                                   # the first DC's domain, never the one that answered

    def test_3_busy_fails_over_a_wrong_password_is_held(self):
        calls = []

        def fake(fqdn, address, port, how, *a, **k):
            calls.append(fqdn)
            return None, 3, ("the bind was refused - busy" if fqdn.startswith("dc01") else "the bind was refused - invalidCredentials: 80090308")
        real, had = G.sl.connect, G.ldap3
        G.sl.connect, G.ldap3 = fake, G.ldap3 or object()          # no ldap3 needed: the connection is the fake
        try:
            g = G.Groups(WANT, {"user": "svc", "password": "Pw", "servers": [{"name": "dc01.corp.example.mil"}, {"name": "dc02.corp.example.mil"},
                                                                            {"name": "dc03.corp.example.mil"}]})
            r = g.refresh()
        finally:
            G.sl.connect, G.ldap3 = real, had
        self.assertEqual(calls, ["dc01.corp.example.mil", "dc02.corp.example.mil"])                  # busy: the next; wrong password: no more
        self.assertIn("not tried again until the LDAP login is refreshed", r["error"])
        self.assertGreater(g.next_at - r["at"], 10 ** 8)

    def test_4_a_clock_set_back_and_a_short_password(self):
        g = G.Groups(WANT, {"base": BASE}, opener=opener())
        g.refresh()
        g.last["at"] += G.RETRY + 5                                                                    # the clock went back
        self.assertFalse(g.has("approvers", "APPROVER.ALEX.B.3456789012"))
        self.assertEqual(G.Reader({"password": "pw"}).scrub("bind for pw refused"), "bind for *** refused")

    def test_5_a_bad_port_is_an_answer(self):
        import site_ldap
        if site_ldap.ldap3 is None:
            self.skipTest("no ldap3 here")
        c, _ms, err = site_ldap.connect("dc01.corp.example.mil", "127.0.0.1", "notaport", "ldaps")
        self.assertIsNone(c)
        self.assertTrue(err)


class People(unittest.TestCase):
    def test_the_named_and_the_groups(self):
        g = G.Groups(WANT, {"base": BASE}, opener=opener())
        approvers = G.People(["NAMED.ONE.A.1111111111"], "approvers", g)
        requesters = G.People([], "requesters", g)
        self.assertIn("NAMED.ONE.A.1111111111", approvers)
        self.assertNotIn("APPROVER.ALEX.B.3456789012", approvers)                                  # not read yet
        self.assertTrue(requesters)                                                                # groups set: not "anyone", even before a read
        g.refresh()
        self.assertIn("APPROVER.ALEX.B.3456789012", approvers)
        self.assertEqual(json.dumps(approvers), '["NAMED.ONE.A.1111111111"]')                     # written as the named list it was
        self.assertEqual(approvers.named(), ["NAMED.ONE.A.1111111111"])
        self.assertFalse(G.People([], "approvers", G.Groups({}, {})))                              # nothing set: empty, as before
        self.assertFalse(G.People([], "requesters", None))


class Portal(unittest.TestCase):
    """The portal with the groups: who may decide and run, the Approvals page's line, AD down."""

    def cfg(self, **kw):
        import site_portal as sp
        env = {"PORTAL_DATA": tempfile.mkdtemp(), "PORTAL_APPROVERS": '["NAMED.ONE.A.1111111111"]', "PORTAL_REQUESTERS": "[]",
               "PORTAL_APPROVER_GROUPS": '["AAP-Approvers"]', "PORTAL_REQUESTER_GROUPS": '["AAP-Operators"]',
               "PORTAL_LDAP_LOGIN": '{"user": "svc_aap_adreader@corp.example.mil", "password": "x"}', "PORTAL_LDAP_BASE": BASE,
               "PORTAL_TIME_ZONE": "Europe/Berlin", "PORTAL_AD_CARD_MATCHES": json.dumps(G.ALL_FORMS)}      # the five listed
        env.update(kw)
        c = sp.Config(env)
        return sp, c

    def test_bind_requires_persisted_pending_fingerprint(self):
        with tempfile.TemporaryDirectory() as data:
            opts = {"hold_file": os.path.join(data, "hold"), "password": "test-password"}

            def bind(login):
                self.assertTrue(G.Reader(login).refused)
                return object(), "dc", ""

            reader = G.Reader(opts, opener=bind)
            with patch.object(reader, "_save_hold", side_effect=OSError("full")):
                self.assertEqual(reader.open(), (None, "", "cannot record the bind attempt (data volume full or read-only) - no bind sent"))
            self.assertIsNotNone(reader.open()[0])
            self.assertFalse(G.Reader(opts).refused)

    def test_bind_requires_file_and_directory_sync(self):
        with tempfile.TemporaryDirectory() as data:
            calls = []
            reader = G.Reader({"hold_file": os.path.join(data, "hold"), "password": "test"},
                              opener=lambda opts: calls.append(opts))
            for effects in ([OSError("file")], [None, OSError("directory")]):
                with patch.object(os, "fsync", side_effect=effects):
                    self.assertIn("no bind sent", reader.open()[2])
            self.assertEqual(calls, [])

    def test_success_replaces_pending_with_same_fingerprint(self):
        with tempfile.TemporaryDirectory() as data:
            opts = {"hold_file": os.path.join(data, "hold"), "password": "test"}
            pending = []

            def bind(login):
                with open(login["hold_file"]) as f:
                    pending.append(f.read())
                return object(), "dc", ""

            with patch.object(os, "unlink", side_effect=OSError("busy")):
                self.assertIsNotNone(G.Reader(opts, opener=bind).open()[0])
                with open(opts["hold_file"]) as f:
                    self.assertEqual(f.read(), "ok " + pending[0])
                self.assertFalse(G.Reader(opts).refused)

    def test_refusal_survives_restart_until_password_changes(self):
        with tempfile.TemporaryDirectory() as data:
            calls = []
            for password, held in (("expired-test", False), ("expired-test", True), ("replacement", False)):
                _, cfg = self.cfg(PORTAL_DATA=data, PORTAL_LDAP_LOGIN=json.dumps({"user": "reader", "password": password}))
                reader = cfg.ad_groups.reader
                self.assertEqual(cfg.ad_groups.held(), held)
                reader.opener = lambda opts: (calls.append(opts["password"]), "", "invalidCredentials")
                if password == "replacement":
                    self.assertFalse(os.path.exists(reader.hold_file))
                    reader.opener = opener()
                    self.assertIsNotNone(reader.open()[0])
                else:
                    reader.open(card=True)
                    self.assertEqual(os.stat(reader.hold_file).st_mode & 0o777, 0o600)
                    with open(reader.hold_file) as f:
                        self.assertNotIn(password, f.read())
            self.assertEqual(calls, ["expired-test"])

    def test_refused_environment_login_needs_restart(self):
        import portal_grants
        calls = []

        def refused(opts):
            calls.append(opts["password"])
            return None, "", "the bind was refused (invalidCredentials)"

        for password in ("old", "rotated"):
            _, cfg = self.cfg(PORTAL_LDAP_LOGIN=json.dumps({"user": "reader", "password": password}))
            ad = cfg.ad_groups
            ad.reader.opener = refused
            self.assertFalse(ad.held())
            ad.refresh()
            self.assertTrue(ad.held())
            ad.refresh()
            ad.reader.open(card=True)
            self.assertEqual(portal_grants._actor_ad_identity_strict(cfg, "admin")[-1],
                             "LDAP bind refused - the LDAP Bind Account password may have been rotated: "
                             "run Site portal - refresh LDAP login")
        self.assertEqual(calls, ["old", "rotated"])

    def test_1_ad_read(self):
        sp, c = self.cfg()
        c.ad_groups.reader.opener = opener()
        c.ad_groups.refresh()
        self.assertIn("APPROVER.ALEX.B.3456789012", c.approvers)
        self.assertIn("NAMED.ONE.A.1111111111", c.approvers)
        self.assertNotIn("OPERATOR.SAM.J.2345678901", c.approvers)
        import site_portal_filters as rules
        act = {"who": None}
        self.assertTrue(rules.may_run(act, "OPERATOR.SAM.J.2345678901", c.requesters))
        self.assertFalse(rules.may_run(act, "SOMEONE.ELSE.X.9999999999", c.requesters))           # groups set: not anyone
        h = sp.deciders_html(c)
        self.assertIn("<b>Who can approve:</b> AAP-Approvers (AD), 3 people &middot; 1 named on the approvers list (Admin &gt; Access).", h)
        self.assertIn("disabled accounts never", h)
        self.assertIn("by its number (sAMAccountName, userPrincipalName)", h)
        self.assertNotIn("AD not read", h)

    def test_default_card_formats_and_diagnostics(self):
        cn = "EXAMPLE.PERSON.A.1234567890"
        for upn, sam, matched in [
            ("1234567890@mil", "aperson", "userPrincipalName"),
            ("1234567890197005@MIL", "aperson", "userPrincipalName"),
            ("person@example.invalid", "1234567890.CTR", "sAMAccountName"),
            ("1234567890.ctr@mil", "aperson", None),                  # the UPN .ctr form is not a default any more
            ("1234567890.ctr@mil.example", "1234567890.adm", None),
            ("1234567891@mil", "1234567891.ctr", None),
        ]:
            with self.subTest(upn=upn, sam=sam):
                sp, cfg = self.cfg(PORTAL_REQUESTER_GROUPS='["AAP-Approvers"]')
                conn = FakeConn()
                cfg.ad_groups.reader.opener = opener(conn)
                with patch.dict(USERS[dn("Alex Approver", "Users")], upn=upn, sam=sam):     # the directory as it is at the check too
                    cfg.ad_groups.refresh()
                    self.assertEqual(cn in cfg.approvers, matched is not None)
                    self.assertEqual(cfg.ad_groups.card_found(cn), matched is not None)
                    self.assertEqual(cfg.ad_groups.account(cn)[1] if matched else None, matched)
                self.assertEqual(conn.member_attributes, [["userPrincipalName", "sAMAccountName", "userAccountControl", "objectGUID"]])

    def test_2_ad_down_only_the_named(self):
        sp, c = self.cfg()
        c.ad_groups.reader.opener = opener(down=True)
        c.ad_groups.refresh()
        self.assertNotIn("APPROVER.ALEX.B.3456789012", c.approvers)
        self.assertIn("NAMED.ONE.A.1111111111", c.approvers)
        import site_portal_filters as rules
        self.assertFalse(rules.may_run({"who": None}, "OPERATOR.SAM.J.2345678901", c.requesters))   # never open: nobody but the named
        h = sp.deciders_html(c)
        self.assertIn('<span class="chip s-warning">AD not read</span><b>Only people on the named list can approve</b>: 1 on the approvers list (Admin &gt; Access).', h)
        self.assertIn("AAP-Approvers (AD) is not counted until AD answers.", h)
        self.assertIn("dc01.corp.example.mil:636 no answer - tried ", h)
        sp2, none = self.cfg(PORTAL_APPROVERS="[]")
        none.ad_groups.reader.opener = opener(down=True)
        none.ad_groups.refresh()
        self.assertIn("nobody (the list in Admin &gt; Access is empty)", sp2.deciders_html(none))
        sp3, first = self.cfg()
        self.assertIn("not read yet - the first read is under way", sp3.deciders_html(first))

    def test_3_no_groups_as_before(self):
        sp, c = self.cfg(PORTAL_APPROVER_GROUPS="[]", PORTAL_REQUESTER_GROUPS="[]")
        self.assertIsNone(c.ad_groups)
        import site_portal_filters as rules
        self.assertTrue(rules.may_run({"who": None}, "ANYONE.A.B.1212121212", c.requesters))       # [] = any person with a card, as before
        self.assertEqual(sp.deciders_html(c), '<div class="note deciders"><b>Who can approve:</b> 1 named on the approvers list (Admin &gt; Access).</div>')
        self.assertNotIn("ANYONE.A.B.1212121212", c.approvers)

    def test_5_without_the_reader_closed_and_a_new_card_is_the_same_person(self):
        import site_portal as sp
        import site_portal_filters as rules
        had = sp.site_ad_groups
        sp.site_ad_groups = None                                                                      # an older deploy's files
        try:
            c = sp.Config({"PORTAL_DATA": tempfile.mkdtemp(), "PORTAL_REQUESTERS": "[]", "PORTAL_REQUESTER_GROUPS": '["AAP-Operators"]',
                           "PORTAL_APPROVERS": '["NAMED.ONE.A.1111111111"]', "PORTAL_APPROVER_GROUPS": '["AAP-Approvers"]'})
        finally:
            sp.site_ad_groups = had
        self.assertFalse(rules.may_run({"who": None}, "ANYONE.A.B.1212121212", c.requesters))       # never open
        self.assertIn("NAMED.ONE.A.1111111111", c.approvers)
        self.assertIn("The portal&#x27;s AD groups reader (site_ad_groups.py) is not in the service", sp.deciders_html(c))
        self.assertTrue(sp.same_person("DOE.JANE.Q.1234567890", "SMITH.JANE.Q.1234567890"))        # a new card after a name change
        self.assertTrue(sp.same_person("A.B", "A.B"))
        self.assertFalse(sp.same_person("DOE.JANE.Q.1234567890", "DOE.JANE.Q.1234567891"))
        self.assertFalse(sp.same_person("", ""))

    def test_4_the_approvals_page_and_the_log(self):
        sp, c = self.cfg()
        c.ad_groups.reader.opener = opener(down=True)
        portal = type("P", (), {"token": lambda self, cn: "t"})()
        h = sp.approvals_page(c, portal, "NAMED.ONE.A.1111111111")
        self.assertEqual(h.count('class="note warn deciders"'), 1)
        self.assertLess(h.index("deciders"), h.index("AAP records each decision"))
        log = []
        p = sp.Portal.__new__(sp.Portal)
        p.log = type("L", (), {"add": lambda self, rec: log.append(rec)})()
        c.ad_groups.on_change = p._ad_groups_changed
        c.ad_groups.refresh()
        self.assertEqual(log[-1]["event"], "ad-groups")
        self.assertIn("AD not read - only the named lists", log[-1]["why"])
        self.assertNotIn('"password"', json.dumps(log))


class Deploy(unittest.TestCase):
    def read(self, *p):
        with open(os.path.join(REPO, *p)) as fh:
            return fh.read()

    def test_the_login_is_a_podman_secret_never_a_setting(self):
        t = self.read("roles", "site_portal_stack", "tasks", "main.yml")
        self.assertIn("Secret=site-portal-ldap,type=env,target=PORTAL_LDAP_LOGIN", self.read("roles", "site_portal_stack", "templates", "site-portal-app.container.j2"))
        settings = t[t.index("PORTAL_APPROVERS:"):t.index("PORTAL_LAUNCHES_PER_HOUR")]
        self.assertNotIn("PORTAL_LDAP_LOGIN", settings)
        self.assertNotIn("password", settings)
        self.assertIn("import_tasks: ldap_login.yml", t)
        login = self.read("roles", "site_portal_stack", "tasks", "ldap_login.yml")
        for name in ("Secret | the AD groups' LDAP login - the value", "Secret | the AD groups' LDAP login - create or replace"):
            task = login[login.index(name):login.index("- name:", login.index(name) + 10)]
            self.assertIn("no_log: true", task, name)
        self.assertIn("site_ldap.py", t)
        self.assertIn("site_ad_groups.py", t)
        d = self.read("roles", "site_portal_stack", "defaults", "main.yml")
        self.assertIn("portal_ldap_vars: {user: MICROSOFT_AD_LDAP_USERNAME, password: MICROSOFT_AD_LDAP_PASSWORD}", d)
        ct = self.read("aap", "credential_types", "ldap_bind_account.yml")
        self.assertIn('MICROSOFT_AD_LDAP_USERNAME: "{{ ldap_username }}"', ct)
        self.assertIn("secret: true", ct)

    def test_the_ad_report_connects_the_same_way(self):
        r = self.read("roles", "ad_report", "library", "site_ad_reader.py")
        self.assertIn("return site_ldap.connect(", r)
        self.assertNotIn("ldap3.Connection(", r)


class Review1122(unittest.TestCase):
    """1.122.2 (the review after the release): a short DC name dialed by its full name, a wrong password's read never
    "again at" a time decades away, aap-check never binds, a group of two names logged as such, the socket closed when
    StartTLS fails, the {cn} match with no CN, the approver as the service says on each read."""

    def test_1_a_short_name_is_dialed_by_its_full_name(self):
        r = G.Reader({"domain": "corp.example.mil", "servers": [{"name": "dc01", "address": ""}]})
        self.assertEqual(r.servers(), [{"fqdn": "dc01.corp.example.mil", "address": "dc01.corp.example.mil"}])
        r2 = G.Reader({"servers": [{"name": "dc01", "address": "dc01.corp.example.mil"}, {"name": "dc02", "address": "192.0.2.12"}]})
        self.assertEqual(r2.servers(), [{"fqdn": "dc01.corp.example.mil", "address": "dc01.corp.example.mil"},
                                        {"fqdn": "dc02", "address": "192.0.2.12"}])
        self.assertEqual(r2.base(FakeConn()), BASE)                                                   # the first DC's domain

    def test_2_a_wrong_password_is_never_again_at(self):
        g = G.Groups(WANT, {"base": BASE}, opener=lambda o: (None, "", "dc01.corp.example.mil:636 the bind was refused - invalidCredentials: 80090308"))
        r = g.refresh()
        self.assertGreater(g.next_at - r["at"], 10 ** 8)                                             # still held: no second bind
        self.assertIsNone(g.status("approvers")["next"])
        import site_portal as sp
        c = sp.Config({"PORTAL_DATA": tempfile.mkdtemp(), "PORTAL_APPROVERS": "[]", "PORTAL_APPROVER_GROUPS": '["AAP-Approvers"]',
                       "PORTAL_LDAP_LOGIN": '{"user": "svc", "password": "x"}', "PORTAL_LDAP_BASE": BASE, "PORTAL_TIME_ZONE": "Europe/Berlin"})
        c.ad_groups.reader.opener = g.reader.opener
        c.ad_groups.refresh()
        h = sp.deciders_html(c)
        self.assertIn("not tried again until the LDAP login is refreshed", h)
        self.assertIn(" - tried ", h)
        self.assertNotIn("again at", h)
        c.ad_groups.reader.opener = opener(down=True)                                                 # a read that is late: no time in the past
        c.ad_groups.refresh()
        c.ad_groups.next_at = time.time() - 30
        self.assertIsNone(c.ad_groups.status("approvers")["next"])
        self.assertNotIn("again at", sp.deciders_html(c))
        c.ad_groups.next_at = time.time() + 60
        self.assertIn(", again at ", sp.deciders_html(c))

    def test_3_aap_check_never_starts_the_reader_and_two_names_are_said(self):
        import site_portal as sp
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "a.json"), "w") as fh:
            json.dump({"actions": {}}, fh)
        c = sp.Config({"PORTAL_DATA": d, "PORTAL_ACTIONS": os.path.join(d, "a.json"), "PORTAL_APPROVERS": "[]",
                       "PORTAL_APPROVER_GROUPS": '["AAP-Approvers"]', "PORTAL_LDAP_LOGIN": '{"user": "svc", "password": "x"}',
                       "PORTAL_LDAP_BASE": BASE, "PORTAL_AAP_URL": "http://127.0.0.1:9", "PORTAL_AAP_TOKEN": "x"})
        started = []
        c.ad_groups.start = lambda: started.append(1)
        sp.Portal(c, log=sp.Log(""), cache_catalog=False, start_ad=False)
        self.assertEqual(started, [])
        sp.Portal(c, log=sp.Log(""), cache_catalog=False)
        self.assertEqual(started, [1])
        with open(sp.__file__) as fh:
            self.assertIn("Portal(cfg, log=Log(\"\"), cache_catalog=False, start_ad=False)", fh.read())    # --aap-check
        log = []
        p = sp.Portal.__new__(sp.Portal)
        p.log = type("L", (), {"add": lambda self, rec: log.append(rec)})()
        p._ad_groups_changed({"ok": True, "server": "dc01", "groups": {"approvers": [
            {"name": "Ops", "found": False, "count": 0, "why": "2 groups have this name - give its DN"},
            {"name": "Gone", "found": False, "count": 0, "why": ""}]}})
        self.assertEqual(log[-1]["groups"]["approvers"], ["Ops: 2 groups have this name - give its DN", "Gone: not found"])

    def test_4_starttls_refused_or_a_failed_handshake_closes_the_socket(self):
        import site_ldap
        made = []

        class Conn(object):
            def __init__(self, *a, **k):
                self.closed, self.result, self.unbound = False, {"description": "unavailable"}, 0
                made.append(self)

            def open(self):
                pass

            def start_tls(self):
                if mode[0] == "raise":
                    raise OSError("handshake failed")
                return False

            def unbind(self):
                self.unbound += 1

        fake = type("L", (), {"Server": staticmethod(lambda *a, **k: None), "Connection": Conn, "Tls": staticmethod(lambda **k: None),
                              "SIMPLE": "SIMPLE", "NONE": "NONE"})
        real = site_ldap.ldap3
        site_ldap.ldap3 = fake
        try:
            mode = ["false"]
            c, _ms, err = site_ldap.connect("dc01.corp.example.mil", "dc01.corp.example.mil", 389, "starttls", "u", "p")
            self.assertIsNone(c)
            self.assertIn("StartTLS refused", err)
            mode = ["raise"]
            c, _ms, err = site_ldap.connect("dc01.corp.example.mil", "dc01.corp.example.mil", 389, "starttls", "u", "p")
            self.assertIsNone(c)
            self.assertIn("handshake failed", err)
        finally:
            site_ldap.ldap3 = real
        self.assertEqual([m.unbound for m in made], [1, 1])

    def test_5_a_cn_match_with_no_cn(self):
        self.assertEqual(G.card_key("", "{cn}"), "")
        self.assertIsNone(G.card_pattern("", "{cn}"))
        self.assertIsNone(G.card_pattern("  ", "{cn}"))
        self.assertIsNone(G.card_pattern("DOE.JANE.Q.1234567890", "{cn}"))      # 1.133.0: not one of the five forms

    def test_6_the_approver_as_the_service_says(self):
        import site_portal as sp
        with open(sp.__file__) as fh:
            src = fh.read()
        self.assertIn('"approver": bool(cn) and (self.cfg.has_approver(cn) or self.cfg.template_member(cn, "approve_groups"))}', src)
        with open(os.path.join(REPO, "roles", "site_portal_stack", "files", "static", "portal.js")) as fh:
            js = fh.read()
        self.assertIn('if (typeof r.approver === "boolean") approver = r.approver;', js)
        self.assertIn("Admin > Access says who decides.", js)
        with open(os.path.join(REPO, "roles", "site_portal_stack", "tasks", "main.yml")) as fh:
            t = fh.read()
        self.assertIn("'win_dc' if (groups.get('win_dc') or []) | length > 0 else 'domain_controllers'", t)   # an empty win_dc: the other



class CardMatchDefault(unittest.TestCase):
    """1.130.1: the deploy's default portal_ad_card_match is exact ({edipi}@mil) - no other account of the same person matches"""

    def test_suffixes_and_anchors(self):
        import os
        import re as _re
        d = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "roles", "site_portal_stack", "defaults", "main.yml"),
                 encoding="utf-8").read()
        self.assertRegex(d, r'(?m)^portal_ad_card_match: "\{\{ undef\(\) \}\}"')   # 1.133.0: unset - set, it is the ONE rule
        pat = G.card_pattern("DOE.JANE.Q.1234567890", "{edipi}@mil")      # the one rule's form when left out
        for ok in ("1234567890@mil",):
            self.assertTrue(pat.fullmatch(ok), ok)
        for bad in ("9876543210@mil", "1234567890.adm@mil", "12345678901@mil", "1234567890.ctr@mil", "1234567890.ctr@mil.example", "x1234567890@mil", "1234567890@mil\n"):
            self.assertFalse(pat.fullmatch(bad), bad)

class CardShapeSuffix1330(unittest.TestCase):
    def test_a_generation_part_keeps_the_lookup(self):
        for cn in ("DOE.JOHN.1234567890", "DOE.JOHN.ALLEN.1234567890", "DOE.JOHN.ALLEN.JR.1234567890", "DE LA CRUZ.ANA.III.1234567890"):
            self.assertTrue(G.CARD_CN.fullmatch(cn), cn)
        for cn in ("1234567890", "DOE.1234567890", "DOE.JOHN.1234567890X", "DOE.JOHN.A.B.C.D.1234567890", "DOE.JOHN.12345678901"):
            self.assertFalse(G.CARD_CN.fullmatch(cn), cn)


class GateR10Start(unittest.TestCase):
    def test_the_next_read_counts_from_the_start_of_a_slow_read(self):
        clock = [1000.0]
        g = G.Groups({"approvers": ["Ops"]}, {"servers": ["dc1.corp.example.mil"], "domain": "corp.example.mil"}, seconds=60)

        def slow(want):
            clock[0] += 20.0                              # the read takes 20 s
            return {"ok": True, "at": 1000.0, "server": "dc1", "groups": dict((r, []) for r in G.ROLES)}
        g.reader.read = slow
        with patch.object(G.time, "monotonic", lambda: clock[0]):
            g.refresh()
        self.assertEqual(g.next_mono, 1060.0)


class MultiOuAndGlobalCatalog145(unittest.TestCase):
    """1.145.0 field bug: portal_ldap_base list, portal_ldap_global_catalog (3269/3268), named referrals, duplicate across bases."""

    def test_list_bases_merges_card_lookup_and_group_members(self):
        ou_users = "OU=Users," + BASE
        ou_sa = "OU=SA_Accounts," + BASE
        ou_groups = "OU=Groups," + BASE
        u_std = "CN=Standard User," + ou_users
        u_sa = "CN=Admin SA," + ou_sa
        grp_dn = "CN=SITEA-Runners," + ou_groups
        users = {
            u_std: {"upn": "1111111111@mil", "sam": "1111111111.civ", "uac": 512, "alt": []},
            u_sa: {"upn": "2222222222@mil", "sam": "2222222222.ctr", "uac": 512, "alt": []},
        }
        groups = {grp_dn: [u_std, u_sa]}

        class ScopedConn(FakeConn):
            def search(self, base, flt, scope, attributes=None, **kw):
                super().search(base, flt, scope, attributes, **kw)
                if "memberOf:" in flt or "(objectCategory=group)" in flt:
                    # Strictly filter entries by the requested subtree base
                    self.response = [e for e in self.response if str(e.get("dn") or "").lower().endswith(base.lower())]
                return bool(self.response)

        conn = ScopedConn()
        ad = G.Groups({"requesters": ["SITEA-Runners"]},
                      {"user_base": [ou_users, ou_sa], "group_base": ou_groups, "matches": G.ALL_FORMS},
                      opener=opener(conn))
        with patch.dict(USERS, users, clear=True), patch.dict(GROUPS, groups, clear=True):
            res = ad.refresh()
            self.assertTrue(res["ok"], res.get("error"))
            self.assertEqual(res["groups"]["requesters"][0]["dn"], grp_dn)
            self.assertEqual(res["groups"]["requesters"][0]["count"], 2)
            self.assertTrue(ad.has("requesters", "USER.STANDARD.A.1111111111"))
            self.assertTrue(ad.has("requesters", "ADMIN.SA.B.2222222222"))
            # Both user OUs were queried for card lookup and member search (never domain root, never group OU for members)
            card_bases = [b for b, f in conn.searches if "objectCategory=person" in f and "(|" in f]
            member_bases = [b for b, f in conn.searches if "memberOf:" in f]
            self.assertIn(ou_users, card_bases)
            self.assertIn(ou_sa, card_bases)
            self.assertNotIn(BASE, card_bases)
            self.assertEqual(member_bases, [ou_users, ou_sa])

    def test_duplicate_card_across_bases_is_refused(self):
        ou_users = "OU=Users," + BASE
        ou_sa = "OU=SA_Accounts," + BASE
        u_std = "CN=Doe Jane," + ou_users
        u_sa = "CN=Doe Jane SA," + ou_sa
        grp_dn = "CN=SITEA-Runners,OU=Groups," + BASE
        users = {
            u_std: {"upn": "1234567890@mil", "sam": "jdoe", "uac": 512, "alt": []},
            u_sa: {"upn": "jdoe.sa@corp.example.mil", "sam": "1234567890.ctr", "uac": 512, "alt": []},
        }
        groups = {grp_dn: [u_std, u_sa]}
        logged = []
        ad = G.Groups({"requesters": [grp_dn]}, {"user_base": [ou_users, ou_sa], "matches": G.ALL_FORMS}, opener=opener())
        ad.on_card_refused = lambda cn, why: logged.append((cn, why))
        with patch.dict(USERS, users, clear=True), patch.dict(GROUPS, groups, clear=True):
            self.assertTrue(ad.refresh()["ok"])
            self.assertFalse(ad.has("requesters", "DOE.JANE.Q.1234567890"))
            ans = ad.account("DOE.JANE.Q.1234567890")
            self.assertIsNone(ans[0])
            self.assertIn("more than one AD account matches this card (2)", ans[1])
            self.assertTrue(any("more than one" in w for _, w in logged))
            diag = ad.card_diag("DOE.JANE.Q.1234567890")
            self.assertEqual(diag["status"], "error")
            self.assertEqual(diag["bases"], [ou_users, ou_sa])

    def test_global_catalog_ports_ldaps_3269_else_starttls_3268_never_plain(self):
        calls = []

        def fake_connect(fqdn, address, port, how, *a, **k):
            calls.append((fqdn, port, how))
            return None, 1, "connection refused"

        with patch.object(G.sl, "connect", fake_connect):
            # GC without starttls -> only 3269 LDAPS (never 3268, never plain)
            r1 = G.Reader({"user": "svc", "password": "pw", "global_catalog": True, "starttls": False,
                           "servers": [{"fqdn": "dc01.corp.example.mil"}]})
            c1, _s1, _e1 = r1.open()
            self.assertIsNone(c1)
            self.assertEqual(calls, [("dc01.corp.example.mil", 3269, "ldaps")])

            # GC with starttls -> 3269 LDAPS, then 3268 StartTLS (never plain, never 636/389)
            calls.clear()
            r2 = G.Reader({"user": "svc", "password": "pw", "global_catalog": True, "starttls": True,
                           "servers": [{"fqdn": "dc01.corp.example.mil"}]})
            c2, _s2, _e2 = r2.open()
            self.assertIsNone(c2)
            self.assertEqual(calls, [("dc01.corp.example.mil", 3269, "ldaps"), ("dc01.corp.example.mil", 3268, "starttls")])

            # Non-GC with starttls -> still 636 LDAPS, then 389 StartTLS
            calls.clear()
            r3 = G.Reader({"user": "svc", "password": "pw", "global_catalog": False, "starttls": True,
                           "servers": [{"fqdn": "dc01.corp.example.mil"}]})
            r3.open()
            self.assertEqual(calls, [("dc01.corp.example.mil", 636, "ldaps"), ("dc01.corp.example.mil", 389, "starttls")])

    def test_referral_refusal_names_host_and_dn_without_secrets(self):
        class RefConn(FakeConn):
            def search(self, base, flt, scope, attributes=None, **kw):
                ok = super().search(base, flt, scope, attributes, **kw)
                if "(userPrincipalName=2345678901@mil)" in flt:
                    self.response.append({
                        "type": "searchResRef",
                        "uri": [
                            "ldap://svc:TopSecretPw99@child.corp.example.mil/DC=child,DC=corp,DC=example,DC=mil??sub",
                            "ldap://dc02.corp.example.mil:389/OU=Hidden,DC=corp,DC=example,DC=mil",
                        ],
                    })
                return ok

        logged = []
        ad = G.Groups(WANT, {"base": "", "domain": "corp.example.mil", "user": "svc_bind@corp.example.mil", "password": "BindSecret88"},
                      opener=opener(RefConn()))
        ad.on_card_refused = lambda cn, why: logged.append((cn, why))
        self.assertTrue(ad.refresh()["ok"])
        self.assertFalse(ad.has("requesters", "OPERATOR.SAM.2345678901"))
        self.assertTrue(logged)
        log_why = logged[-1][1]
        self.assertIn("the search returned a reference it does not follow - not complete", log_why)
        self.assertIn("child.corp.example.mil / DC=child,DC=corp,DC=example,DC=mil", log_why)
        self.assertIn("dc02.corp.example.mil:389 / OU=Hidden,DC=corp,DC=example,DC=mil", log_why)
        self.assertIn(BASE, log_why)
        self.assertNotIn("TopSecretPw99", log_why)
        self.assertNotIn("BindSecret88", log_why)

        diag = ad.card_diag("OPERATOR.SAM.2345678901")
        self.assertEqual(diag["status"], "error")
        self.assertEqual(diag["failed_base"], BASE)
        self.assertEqual(diag["referrals"], [
            "child.corp.example.mil / DC=child,DC=corp,DC=example,DC=mil",
            "dc02.corp.example.mil:389 / OU=Hidden,DC=corp,DC=example,DC=mil",
        ])
        self.assertIn("child.corp.example.mil / DC=child,DC=corp,DC=example,DC=mil", diag["reason"])
        self.assertNotIn("TopSecretPw99", json.dumps(diag))
        self.assertNotIn("BindSecret88", json.dumps(diag))

    def test_group_member_read_refuses_and_names_unfollowed_referral(self):
        class MemberRefConn(FakeConn):
            def search(self, base, flt, scope, attributes=None, **kw):
                ok = super().search(base, flt, scope, attributes, **kw)
                if "memberOf:" in flt:
                    self.response.append({
                        "type": "searchResRef",
                        "uri": ["ldap://child.corp.example.mil/DC=child,DC=corp,DC=example,DC=mil"],
                    })
                return ok

        r = G.Reader({"base": BASE}, opener=opener(MemberRefConn()))
        res = r.read(WANT)
        self.assertFalse(res["ok"])
        self.assertIn("reference it does not follow", res["error"])
        self.assertIn("child.corp.example.mil / DC=child,DC=corp,DC=example,DC=mil", res["error"])

    def test_config_and_ldap_check_support_list_bases_and_gc_and_docs_present(self):
        import importlib.util
        import site_portal as sp
        bases = ["OU=Users," + BASE, "OU=SA_Accounts," + BASE]
        c_list = sp.Config({"PORTAL_DATA": tempfile.mkdtemp(), "PORTAL_LDAP_BASE": bases, "PORTAL_LDAP_GLOBAL_CATALOG": "1"})
        self.assertEqual(c_list.ldap_opts["base"], bases)
        self.assertTrue(c_list.ldap_opts["global_catalog"])
        c_json = sp.Config({"PORTAL_DATA": tempfile.mkdtemp(), "PORTAL_LDAP_BASE": json.dumps(bases), "PORTAL_LDAP_GLOBAL_CATALOG": "0"})
        self.assertEqual(c_json.ldap_opts["base"], bases)
        self.assertFalse(c_json.ldap_opts["global_catalog"])
        c_str = sp.Config({"PORTAL_DATA": tempfile.mkdtemp(), "PORTAL_LDAP_BASE": "OU=Users," + BASE})
        self.assertEqual(c_str.ldap_opts["base"], "OU=Users," + BASE)

        # site_portal_ldap_check (SA-PORTAL-28): GC ports 3269/3268 and list base
        spec = importlib.util.spec_from_file_location(
            "site_portal_ldap_check_145",
            os.path.join(REPO, "roles", "site_portal_stack", "library", "site_portal_ldap_check.py"),
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        dialed = []
        searched = []

        class _CheckConn:
            def __init__(self):
                self.entries = []
                self.result = {"result": 0, "description": "success", "message": ""}
                self.response = []

            def search(self, sb, flt, search_scope="SUBTREE", attributes=None):
                searched.append((sb, flt))
                self.entries = []
                self.response = []
                self.result = {"result": 0, "description": "success", "message": ""}
                if search_scope == "BASE" and flt == "(objectClass=*)":
                    if sb in bases:
                        self.entries = [type("E", (), {"distinguishedName": sb, "entry_dn": sb})()]
                        return True
                    self.result = {"result": 32, "description": "noSuchObject", "message": "not found"}
                    return False
                if "(objectClass=group)" in flt and sb == bases[1]:
                    e = type("E", (), {"distinguishedName": "CN=Ops," + bases[1], "entry_dn": "CN=Ops," + bases[1]})()
                    self.entries = [e]
                elif "memberOf:" in flt:
                    u = "CN=User1," + sb
                    self.entries = [type("E", (), {"entry_dn": u, "sAMAccountName": "u1"})()]
                return bool(self.entries)

            def unbind(self):
                return True

        def fake_conn(fqdn, addr, port, how, *a):
            dialed.append((port, how))
            if how == "ldaps":
                return None, None, "refused"
            return _CheckConn(), 1, ""

        chk = mod.probe_ldap({
            "groups": ["Ops"], "servers": [{"fqdn": "dc01.corp.example.mil"}], "domain": "corp.example.mil",
            "user_base": bases, "group_base": bases, "user": "svc", "password": "pw", "starttls": True, "global_catalog": True,
            "live_probe": True,
        }, connect_fn=fake_conn)
        self.assertEqual(chk["status"], "pass", chk)
        self.assertEqual(dialed, [(3269, "ldaps"), (3268, "starttls")])
        self.assertEqual(chk["resolved"]["Ops"]["enabled_members"], 2)
        self.assertIn(bases[0], [b for b, _ in searched])
        self.assertIn(bases[1], [b for b, _ in searched])

        # Docs & defaults checks
        with open(os.path.join(REPO, "roles", "site_portal_stack", "defaults", "main.yml"), encoding="utf-8") as fh:
            defaults_txt = fh.read()
        self.assertRegex(defaults_txt, r"(?m)^portal_ldap_global_catalog:\s+false\b")
        self.assertRegex(defaults_txt, r'(?m)^portal_ldap_user_base:\s+""')
        self.assertRegex(defaults_txt, r'(?m)^portal_ldap_group_base:\s+""')
        with open(os.path.join(REPO, "docs", "SITE_PORTAL.md"), encoding="utf-8") as fh:
            doc_txt = fh.read()
        self.assertIn("Users in several OUs", doc_txt)
        self.assertIn("portal_ldap_global_catalog: true", doc_txt)
        self.assertIn("'OU=Users,OU=SITEA,DC=corp,DC=example,DC=mil'", doc_txt)
        self.assertIn("'OU=Standard,OU=Accounts,DC=corp,DC=example,DC=mil'", doc_txt)
        self.assertIn("'OU=Admins,OU=Privileged,DC=corp,DC=example,DC=mil'", doc_txt)
        self.assertIn("portal_ldap_group_base: ''", doc_txt)

    def test_split_user_and_group_bases_field_case(self):
        """1.145.0 field bug: portal_ldap_user_base set to user OUs while groups live elsewhere -> SA-PORTAL-28 & card lookup both pass."""
        import importlib.util
        import site_portal as sp

        ou_std = "OU=Standard,OU=Accounts," + BASE
        ou_adm = "OU=Admins,OU=Privileged," + BASE
        ou_grp = "OU=Groups," + BASE
        u_std = "CN=Standard User," + ou_std
        u_adm = "CN=Admin User," + ou_adm
        grp_dn = "CN=SITEA-Runners," + ou_grp
        users = {
            u_std: {"upn": "1111111111@mil", "sam": "1111111111.civ", "uac": 512, "alt": []},
            u_adm: {"upn": "2222222222@mil", "sam": "2222222222.ctr", "uac": 512, "alt": []},
        }
        groups = {grp_dn: [u_std, u_adm]}

        # 1. Runtime: user_base set to two user OUs, group_base empty (defaults to domain root).
        #    A subordinate referral on domain-root card searches never fires because card lookups only search user_bases!
        class FieldConn(FakeConn):
            def search(self, base, flt, scope, attributes=None, **kw):
                super().search(base, flt, scope, attributes, **kw)
                if "memberOf:" in flt or "(objectCategory=group)" in flt:
                    self.response = [e for e in self.response if str(e.get("dn") or "").lower().endswith(base.lower())]
                if "objectCategory=person" in flt and "(|" in flt and base.lower() == BASE.lower():
                    self.response.append({"type": "searchResRef", "uri": ["ldap://child.corp.example.mil/DC=child," + BASE]})
                return bool(self.response)

        cfg = sp.Config({
            "PORTAL_DATA": tempfile.mkdtemp(),
            "PORTAL_LDAP_DOMAIN": "corp.example.mil",
            "PORTAL_LDAP_BASE": "",
            "PORTAL_LDAP_USER_BASE": [ou_std, ou_adm],
            "PORTAL_LDAP_GROUP_BASE": "",
            "PORTAL_REQUESTER_GROUPS": json.dumps([r"CORP\SITEA-Runners"]),
            "PORTAL_AD_CARD_MATCHES": json.dumps(G.ALL_FORMS),
        })
        self.assertEqual(cfg.ldap_opts["user_base"], [ou_std, ou_adm])
        self.assertEqual(cfg.ldap_opts["group_base"], "")

        conn = FieldConn()
        ad = G.Groups({"requesters": [r"CORP\SITEA-Runners"]}, cfg.ldap_opts, opener=opener(conn))
        with patch.dict(USERS, users, clear=True), patch.dict(GROUPS, groups, clear=True):
            res = ad.refresh()
            self.assertTrue(res["ok"], res.get("error"))
            self.assertEqual(res["groups"]["requesters"][0]["dn"], grp_dn)
            self.assertEqual(res["groups"]["requesters"][0]["count"], 2)
            self.assertEqual(res["group_bases"], [BASE])
            self.assertTrue(ad.has("requesters", "USER.STANDARD.A.1111111111"))
            self.assertTrue(ad.has("requesters", "ADMIN.USER.B.2222222222"))
            # Card lookups searched ONLY the two user OUs, never domain root
            card_bases = [b for b, f in conn.searches if "objectCategory=person" in f and "(|" in f]
            self.assertIn(ou_std, card_bases)
            self.assertIn(ou_adm, card_bases)
            self.assertNotIn(BASE, card_bases)
            # Group lookups searched domain root, never narrowed to user OUs
            grp_bases = [b for b, f in conn.searches if "(objectCategory=group)" in f]
            self.assertEqual(grp_bases, [BASE])
            # diag reports both bases
            diag = ad.diag("USER.STANDARD.A.1111111111")
            self.assertEqual(diag["user_bases"], [ou_std, ou_adm])
            self.assertEqual(diag["group_bases"], [BASE])

        # 2. Legacy portal_ldap_base fallback: keeps base only (neither split base set); group reads use base, card uniqueness stays domain-wide
        cfg_leg = sp.Config({
            "PORTAL_DATA": tempfile.mkdtemp(),
            "PORTAL_LDAP_BASE": "OU=Legacy," + BASE,
        })
        self.assertEqual(cfg_leg.ldap_opts["base"], "OU=Legacy," + BASE)
        self.assertEqual(cfg_leg.ldap_opts["user_base"], "")
        self.assertEqual(cfg_leg.ldap_opts["group_base"], "")
        self.assertEqual(G.Reader(cfg_leg.ldap_opts).configured_group_bases(), ["OU=Legacy," + BASE])
        self.assertTrue(G.Reader(cfg_leg.ldap_opts).legacy_base_only())

        # 3. SA-PORTAL-28 preflight: reproduces exact field failure with legacy base=ou_std, and passes with split user_base
        spec = importlib.util.spec_from_file_location(
            "site_portal_ldap_check_split_145",
            os.path.join(REPO, "roles", "site_portal_stack", "library", "site_portal_ldap_check.py"),
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        searched = []

        class _SplitCheckConn:
            def __init__(self):
                self.entries = []
                self.result = {"result": 0, "description": "success", "message": ""}
                self.response = []

            def search(self, sb, flt, search_scope="SUBTREE", attributes=None):
                searched.append((sb, flt, search_scope))
                self.entries = []
                self.response = []
                self.result = {"result": 0, "description": "success", "message": ""}
                if search_scope == "BASE" and flt == "(objectClass=*)":
                    if sb in (ou_std, ou_adm, ou_grp, BASE):
                        self.entries = [type("E", (), {"distinguishedName": sb, "entry_dn": sb})()]
                        return True
                    self.result = {"result": 32, "description": "noSuchObject", "message": "not found"}
                    return False
                if "(objectClass=group)" in flt:
                    if grp_dn.lower().endswith(sb.lower()):
                        self.entries = [type("E", (), {"distinguishedName": grp_dn, "entry_dn": grp_dn})()]
                    return bool(self.entries)
                if "memberOf:" in flt:
                    self.entries = [
                        type("E", (), {"entry_dn": dn, "sAMAccountName": u["sam"]})()
                        for dn, u in users.items() if dn.lower().endswith(sb.lower())
                    ]
                    return bool(self.entries)
                if "objectCategory=person" in flt and "(|" in flt:
                    self.entries = [
                        type("E", (), {"distinguishedName": dn, "entry_dn": dn,
                                       "userPrincipalName": u["upn"], "sAMAccountName": u["sam"]})()
                        for dn, u in users.items()
                        if dn.lower().endswith(sb.lower()) and "1111111111" in flt and u["upn"].startswith("1111111111")
                    ]
                    return bool(self.entries)
                return bool(self.entries)

            def unbind(self):
                return True

        # Reproducing the old field failure: setting legacy `base` to user OU misses group in OU=Groups
        chk_old = mod.probe_ldap({
            "groups": [r"CORP\SITEA-Runners"],
            "servers": [{"fqdn": "dc01.corp.example.mil"}],
            "domain": "corp.example.mil",
            "base": ou_std,
            "user": "svc", "password": "pw", "live_probe": True,
        }, connect_fn=lambda *a: (_SplitCheckConn(), 1, ""))
        self.assertEqual(chk_old["status"], "fail")
        self.assertIn("not found under " + ou_std, chk_old["cause"])

        # Fixed field case: user_base set to [ou_std, ou_adm], group_base empty -> deploy preflight PASSES, card found
        searched.clear()
        chk_new = mod.probe_ldap({
            "groups": [r"CORP\SITEA-Runners"],
            "servers": [{"fqdn": "dc01.corp.example.mil"}],
            "domain": "corp.example.mil",
            "base": "",
            "user_base": [ou_std, ou_adm],
            "group_base": "",
            "card_test_cn": "USER.STANDARD.A.1111111111",
            "card_matches": G.ALL_FORMS,
            "user": "svc", "password": "pw", "live_probe": True,
        }, connect_fn=lambda *a: (_SplitCheckConn(), 1, ""))
        self.assertEqual(chk_new["status"], "pass", chk_new)
        self.assertEqual(chk_new["resolved"][r"CORP\SITEA-Runners"]["dn"], grp_dn)
        self.assertEqual(chk_new["resolved"][r"CORP\SITEA-Runners"]["enabled_members"], 2)
        self.assertEqual(chk_new["group_bases"], [BASE])
        self.assertEqual(chk_new["user_bases"], [ou_std, ou_adm])
        self.assertEqual(chk_new["card_tested"]["dns"], [u_std])
        grp_probe_bases = [b for b, f, _ in searched if "(objectClass=group)" in f]
        card_probe_bases = [b for b, f, _ in searched if "objectCategory=person" in f and "(|" in f]
        self.assertEqual(grp_probe_bases, [BASE])
        self.assertEqual(card_probe_bases, [ou_std, ou_adm])

        # 4. Separate group OU and user OUs: memberOf searches effective USER bases (never only group OU) in runtime & preflight
        conn_sep = FieldConn()
        ad_sep = G.Groups(
            {"approvers": [r"CORP\SITEA-Runners"]},
            {"domain": "corp.example.mil", "group_base": ou_grp, "user_base": [ou_std, ou_adm], "matches": G.ALL_FORMS},
            opener=opener(conn_sep),
        )
        with patch.dict(USERS, users, clear=True), patch.dict(GROUPS, groups, clear=True):
            res_sep = ad_sep.refresh()
            self.assertTrue(res_sep["ok"], res_sep.get("error"))
            self.assertEqual(res_sep["groups"]["approvers"][0]["dn"], grp_dn)
            self.assertEqual(res_sep["groups"]["approvers"][0]["count"], 2)
            self.assertTrue(ad_sep.has("approvers", "USER.STANDARD.A.1111111111"))
            self.assertTrue(ad_sep.has("approvers", "ADMIN.USER.B.2222222222"))
            rt_grp_bases = [b for b, f in conn_sep.searches if "(objectCategory=group)" in f]
            rt_mbr_bases = [b for b, f in conn_sep.searches if "memberOf:" in f]
            self.assertEqual(rt_grp_bases, [ou_grp])
            self.assertEqual(rt_mbr_bases, [ou_std, ou_adm])

        # Also when group_base=ou_grp and user_base='' -> runtime member search falls back to domain root (finds users outside ou_grp)
        conn_grp_only = FieldConn()
        ad_grp_only = G.Groups(
            {"approvers": [r"CORP\SITEA-Runners"]},
            {"domain": "corp.example.mil", "group_base": ou_grp, "user_base": "", "matches": G.ALL_FORMS},
            opener=opener(conn_grp_only),
        )
        with patch.dict(USERS, users, clear=True), patch.dict(GROUPS, groups, clear=True):
            res_go = ad_grp_only.refresh()
            self.assertTrue(res_go["ok"], res_go.get("error"))
            self.assertEqual(res_go["groups"]["approvers"][0]["count"], 2)
            self.assertEqual([b for b, f in conn_grp_only.searches if "(objectCategory=group)" in f], [ou_grp])
            self.assertEqual([b for b, f in conn_grp_only.searches if "memberOf:" in f], [BASE])

        # Preflight SA-PORTAL-28 with separate group_base=ou_grp and user_base=[ou_std, ou_adm] -> counts 2 members under user_bases
        searched.clear()
        chk_sep = mod.probe_ldap({
            "groups": [r"CORP\SITEA-Runners"],
            "servers": [{"fqdn": "dc01.corp.example.mil"}],
            "domain": "corp.example.mil",
            "group_base": ou_grp,
            "user_base": [ou_std, ou_adm],
            "card_test_cn": "USER.STANDARD.A.1111111111",
            "card_matches": G.ALL_FORMS,
            "user": "svc", "password": "pw", "live_probe": True,
        }, connect_fn=lambda *a: (_SplitCheckConn(), 1, ""))
        self.assertEqual(chk_sep["status"], "pass", chk_sep)
        self.assertEqual(chk_sep["resolved"][r"CORP\SITEA-Runners"]["enabled_members"], 2)
        self.assertEqual([b for b, f, _ in searched if "(objectClass=group)" in f], [ou_grp])
        self.assertEqual([b for b, f, _ in searched if "memberOf:" in f], [ou_std, ou_adm])

        # Preflight SA-PORTAL-28 with group_base=ou_grp and user_base='' -> member search uses domain root (not ou_grp)
        searched.clear()
        chk_go = mod.probe_ldap({
            "groups": [r"CORP\SITEA-Runners"],
            "servers": [{"fqdn": "dc01.corp.example.mil"}],
            "domain": "corp.example.mil",
            "group_base": ou_grp,
            "user_base": "",
            "user": "svc", "password": "pw", "live_probe": True,
        }, connect_fn=lambda *a: (_SplitCheckConn(), 1, ""))
        self.assertEqual(chk_go["status"], "pass", chk_go)
        self.assertEqual(chk_go["resolved"][r"CORP\SITEA-Runners"]["enabled_members"], 2)
        self.assertEqual([b for b, f, _ in searched if "memberOf:" in f], [BASE])

    def test_legacy_base_only_denies_approver_member_outside_legacy_ou(self):
        """1.145.0 P1 regression: when ONLY legacy portal_ldap_base is set (no user_base / group_base),
        membership searches stay strictly under that legacy OU in runtime AND preflight (no widening to domain root),
        so a group member outside the legacy OU is NOT granted approval, while card uniqueness stays domain-wide."""
        import importlib.util
        import site_portal as sp

        ou_leg = "OU=Legacy," + BASE
        ou_out = "OU=Outside," + BASE
        u_in = "CN=Inside Approver," + ou_leg
        u_out = "CN=Outside Member," + ou_out
        grp_dn = "CN=SITEA-Approvers," + ou_leg
        users = {
            u_in: {"upn": "1111111111@mil", "sam": "1111111111.civ", "uac": 512, "alt": []},
            u_out: {"upn": "2222222222@mil", "sam": "2222222222.civ", "uac": 512, "alt": []},
        }
        groups = {grp_dn: [u_in, u_out]}

        class ScopedConn(FakeConn):
            def search(self, base, flt, scope, attributes=None, **kw):
                super().search(base, flt, scope, attributes, **kw)
                if "memberOf:" in flt or "(objectCategory=group)" in flt:
                    self.response = [e for e in self.response if str(e.get("dn") or "").lower().endswith(base.lower())]
                return bool(self.response)

        # 1. Runtime via site_portal.Config (exact production upgrade path: only PORTAL_LDAP_BASE set)
        cfg = sp.Config({
            "PORTAL_DATA": tempfile.mkdtemp(),
            "PORTAL_LDAP_DOMAIN": "corp.example.mil",
            "PORTAL_LDAP_BASE": ou_leg,
            "PORTAL_LDAP_USER_BASE": "",
            "PORTAL_LDAP_GROUP_BASE": "",
            "PORTAL_APPROVER_GROUPS": json.dumps(["SITEA-Approvers"]),
            "PORTAL_AD_CARD_MATCHES": json.dumps(G.ALL_FORMS),
        })
        conn = ScopedConn()
        ad = G.Groups({"approvers": ["SITEA-Approvers"]}, cfg.ldap_opts, opener=opener(conn))
        with patch.dict(USERS, users, clear=True), patch.dict(GROUPS, groups, clear=True):
            res = ad.refresh()
            self.assertTrue(res["ok"], res.get("error"))
            self.assertEqual(res["groups"]["approvers"][0]["dn"], grp_dn)
            self.assertEqual(res["groups"]["approvers"][0]["count"], 1)
            self.assertEqual(res["member_bases"], [ou_leg])
            self.assertEqual(res["user_bases"], [BASE])
            # Inside member IS granted approval; outside member is NOT granted approval!
            self.assertTrue(ad.has("approvers", "APPROVER.INSIDE.A.1111111111"))
            self.assertFalse(ad.has("approvers", "MEMBER.OUTSIDE.B.2222222222"))
            # Membership search stayed strictly under legacy OU (never widened to domain root)
            mbr_searches = [b for b, f in conn.searches if "memberOf:" in f]
            self.assertEqual(mbr_searches, [ou_leg])
            # Card lookup still searched domain root (preserves duplicate-account protection)
            card_searches = [b for b, f in conn.searches if "objectCategory=person" in f and "(|" in f]
            self.assertTrue(card_searches)
            self.assertTrue(all(b == BASE for b in card_searches))

        # 2. Duplicate account outside legacy OU STILL blocks the inside approver (domain-wide card uniqueness)
        users_dup = dict(users)
        users_dup["CN=Inside Approver Dup," + ou_out] = {"upn": "dup@corp.example.mil", "sam": "1111111111.ctr", "uac": 512, "alt": []}
        conn_dup = ScopedConn()
        ad_dup = G.Groups({"approvers": ["SITEA-Approvers"]}, cfg.ldap_opts, opener=opener(conn_dup))
        with patch.dict(USERS, users_dup, clear=True), patch.dict(GROUPS, groups, clear=True):
            self.assertTrue(ad_dup.refresh()["ok"])
            self.assertFalse(ad_dup.has("approvers", "APPROVER.INSIDE.A.1111111111"))
            self.assertIn("more than one AD account matches this card (2)", ad_dup.account("APPROVER.INSIDE.A.1111111111")[1])

        # 3. Preflight (SA-PORTAL-28 probe_ldap): memberOf stays scoped strictly to legacy OU, card check stays domain-wide
        spec = importlib.util.spec_from_file_location(
            "site_portal_ldap_check_leg_145",
            os.path.join(REPO, "roles", "site_portal_stack", "library", "site_portal_ldap_check.py"),
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        searched = []

        class _LegCheckConn:
            def __init__(self):
                self.entries = []
                self.result = {"result": 0, "description": "success", "message": ""}
                self.response = []

            def search(self, sb, flt, search_scope="SUBTREE", attributes=None):
                searched.append((sb, flt))
                self.entries = []
                self.response = []
                self.result = {"result": 0, "description": "success", "message": ""}
                if "(objectClass=group)" in flt:
                    self.entries = [type("E", (), {"distinguishedName": grp_dn, "entry_dn": grp_dn})()] if grp_dn.lower().endswith(sb.lower()) else []
                elif "memberOf:" in flt:
                    self.entries = [
                        type("E", (), {"entry_dn": d, "sAMAccountName": u["sam"]})()
                        for d, u in users.items() if d.lower().endswith(sb.lower())
                    ]
                elif "objectCategory=person" in flt and "(|" in flt:
                    self.entries = [
                        type("E", (), {"distinguishedName": d, "entry_dn": d,
                                       "userPrincipalName": u["upn"], "sAMAccountName": u["sam"]})()
                        for d, u in users_dup.items()
                        if d.lower().endswith(sb.lower()) and "1111111111" in flt and "1111111111" in (u["upn"] + u["sam"])
                    ]
                return bool(self.entries)

            def unbind(self):
                return True

        chk = mod.probe_ldap({
            "groups": ["SITEA-Approvers"],
            "servers": [{"fqdn": "dc01.corp.example.mil"}],
            "domain": "corp.example.mil",
            "base": ou_leg,
            "user_base": "",
            "group_base": "",
            "card_test_cn": "APPROVER.INSIDE.A.1111111111",
            "card_matches": G.ALL_FORMS,
            "user": "svc", "password": "pw", "live_probe": True,
        }, connect_fn=lambda *a: (_LegCheckConn(), 1, ""))
        self.assertEqual(chk["status"], "fail", chk)
        self.assertIn("matched 2 accounts", chk["cause"])
        self.assertEqual(chk["member_bases"], [ou_leg])
        self.assertEqual(chk["user_bases"], [BASE])
        self.assertEqual(chk["resolved"]["SITEA-Approvers"]["enabled_members"], 1)
        self.assertEqual([b for b, f in searched if "memberOf:" in f], [ou_leg])
        self.assertEqual([b for b, f in searched if "objectCategory=person" in f and "(|" in f], [BASE])

    def test_card_wildcard_validation_and_failed_subtree_runtime_and_preflight(self):
        """1.145.0 P2 regressions (runtime + preflight direct):
        (1) Wildcard LDAP hits for {digits6} must be validated against exact {digits6}/EDIPI pattern:
            a near match neither blocks as a duplicate nor passes as the sole match.
        (2) A failed subtree search in any configured base is an error (refuses with cause),
            never treated as empty so a duplicate in another base cannot slip past uniqueness."""
        import fnmatch
        import importlib.util

        ou_a = "OU=UsersA," + BASE
        ou_b = "OU=UsersB," + BASE
        ou_grp = "OU=Groups," + BASE
        grp_dn = "CN=SITEA-Approvers," + ou_grp
        u_exact = "CN=Jane Doe," + ou_a
        u_near = "CN=Jane Doe Adm," + ou_b
        u_dup = "CN=Jane Doe Two," + ou_b
        digits6_rule = [{"attribute": "userPrincipalName", "match": "{edipi}{digits6}@mil"}]
        cn = "DOE.JANE.Q.1234567890"

        # --- Runtime (1): exact {digits6} validation ---
        # Near match alongside exact match -> does NOT block as duplicate
        for near_upn in ("1234567890.adm@mil", "1234567890123@mil", "1234567890abcdef@mil", "12345678901234567@mil"):
            with self.subTest(runtime_near_with_exact=near_upn):
                users_both = {
                    u_exact: {"upn": "1234567890123456@mil", "sam": "jdoe", "uac": 512, "alt": []},
                    u_near: {"upn": near_upn, "sam": "jdoe.adm", "uac": 512, "alt": []},
                }
                ad = G.Groups(
                    {"approvers": ["SITEA-Approvers"]},
                    {"domain": "corp.example.mil", "group_base": ou_grp, "user_base": [ou_a, ou_b], "matches": digits6_rule},
                    opener=opener(),
                )
                with patch.dict(USERS, users_both, clear=True), patch.dict(GROUPS, {grp_dn: [u_exact]}, clear=True):
                    self.assertTrue(ad.refresh()["ok"])
                    self.assertTrue(ad.has("approvers", cn))
                    self.assertEqual(ad.account(cn)[0], u_exact)

            # Near match as sole hit -> does NOT pass
            with self.subTest(runtime_near_sole=near_upn):
                users_sole = {u_near: {"upn": near_upn, "sam": "jdoe.adm", "uac": 512, "alt": []}}
                ad_s = G.Groups(
                    {"approvers": ["SITEA-Approvers"]},
                    {"domain": "corp.example.mil", "group_base": ou_grp, "user_base": [ou_a, ou_b], "matches": digits6_rule},
                    opener=opener(),
                )
                with patch.dict(USERS, users_sole, clear=True), patch.dict(GROUPS, {grp_dn: [u_near]}, clear=True):
                    self.assertTrue(ad_s.refresh()["ok"])
                    self.assertFalse(ad_s.has("approvers", cn))
                    self.assertIn("no AD account", ad_s.account(cn)[1])

        # --- Runtime (2): failed subtree search (non-zero LDAP code) refuses, while real ldap3 empty search (False + code 0) is accepted ---
        class SecondBaseConn(FakeConn):
            def __init__(self, mode="code50"):
                super().__init__()
                self.mode = mode
                self.second_base_outcomes = []

            def search(self, base, flt, scope, attributes=None, **kw):
                if base == ou_b and "objectCategory=person" in flt and "(|" in flt:
                    if self.mode == "code50":
                        self.response = []
                        self.result = {"result": 50, "description": "insufficientAccessRights", "message": "Access denied on UsersB"}
                        self.second_base_outcomes.append((False, 50))
                        return False
                    if self.mode == "code32":
                        self.response = []
                        self.result = {"result": 32, "description": "noSuchObject", "message": "OU missing"}
                        self.second_base_outcomes.append((False, 32))
                        return False
                    if self.mode == "empty_ldap3":
                        ok = self._set([])
                        self.second_base_outcomes.append((ok, self.result["result"]))
                        return ok
                return super().search(base, flt, scope, attributes, **kw)

        for mode in ("code50", "code32"):
            with self.subTest(runtime_failed_base_mode=mode):
                users_ok = {u_exact: {"upn": "1234567890123456@mil", "sam": "jdoe", "uac": 512, "alt": []}}
                ad_f = G.Groups(
                    {"approvers": ["SITEA-Approvers"]},
                    {"domain": "corp.example.mil", "group_base": ou_grp, "user_base": [ou_a, ou_b], "matches": digits6_rule},
                    opener=opener(SecondBaseConn(mode)),
                )
                with patch.dict(USERS, users_ok, clear=True), patch.dict(GROUPS, {grp_dn: [u_exact]}, clear=True):
                    self.assertTrue(ad_f.refresh()["ok"])
                    self.assertFalse(ad_f.has("approvers", cn))
                    acct = ad_f.account(cn)
                    self.assertIsNone(acct[0])
                    self.assertIn("could not be looked up", acct[1])
                    diag = ad_f.card_diag(cn)
                    self.assertEqual(diag["status"], "error")
                    self.assertEqual(diag["failed_base"], ou_b)

        # Regression: match in OU 1 with OU 2 empty (real ldap3 returns False with result code 0) = accepted!
        conn_empty = SecondBaseConn("empty_ldap3")
        users_ou1_only = {u_exact: {"upn": "1234567890123456@mil", "sam": "jdoe", "uac": 512, "alt": []}}
        ad_empty = G.Groups(
            {"approvers": ["SITEA-Approvers"]},
            {"domain": "corp.example.mil", "group_base": ou_grp, "user_base": [ou_a, ou_b], "matches": digits6_rule},
            opener=opener(conn_empty),
        )
        with patch.dict(USERS, users_ou1_only, clear=True), patch.dict(GROUPS, {grp_dn: [u_exact]}, clear=True):
            self.assertTrue(ad_empty.refresh()["ok"])
            self.assertTrue(ad_empty.has("approvers", cn))
            self.assertEqual(ad_empty.account(cn)[0], u_exact)
            self.assertEqual(ad_empty.card_diag(cn)["status"], "matched")
            self.assertIn((False, 0), conn_empty.second_base_outcomes)

        # --- Preflight direct path (site_portal_ldap_check.probe_ldap) ---
        spec = importlib.util.spec_from_file_location(
            "site_portal_ldap_check_p2_145",
            os.path.join(REPO, "roles", "site_portal_stack", "library", "site_portal_ldap_check.py"),
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        # Verify stdlib BER encoder encodes wildcard substring filters as RFC 4511 0xA4
        ber_sub = mod._ber_encode_filter("(userPrincipalName=1234567890*@mil)")
        self.assertEqual(ber_sub[0], 0xA4)
        self.assertIn(b"1234567890", ber_sub)
        self.assertIn(b"@mil", ber_sub)

        def _make_pre_conn(user_rows, fail_card_base=None, fail_mode="code50", outcomes=None):
            class _PreConn:
                def __init__(self):
                    self.entries = []
                    self.result = {"result": 0, "description": "success", "message": ""}
                    self.response = []

                def search(self, sb, flt, search_scope="SUBTREE", attributes=None):
                    self.entries = []
                    self.response = []
                    self.result = {"result": 0, "description": "success", "message": ""}
                    if search_scope == "BASE" and flt == "(objectClass=*)":
                        if sb in (ou_a, ou_b, ou_grp, BASE):
                            self.entries = [type("E", (), {"distinguishedName": sb, "entry_dn": sb})()]
                            return True
                        self.result = {"result": 32, "description": "noSuchObject", "message": "not found"}
                        return False
                    if "(objectClass=group)" in flt:
                        if grp_dn.lower().endswith(sb.lower()):
                            self.entries = [type("E", (), {"distinguishedName": grp_dn, "entry_dn": grp_dn})()]
                        return bool(self.entries)
                    if "memberOf:" in flt:
                        self.entries = [
                            type("E", (), {"entry_dn": d, "sAMAccountName": u["sam"]})()
                            for d, u in user_rows.items() if d.lower().endswith(sb.lower())
                        ]
                        return bool(self.entries)
                    if "objectCategory=person" in flt and "(|" in flt:
                        if fail_card_base and sb.lower() == fail_card_base.lower():
                            if fail_mode == "code50":
                                self.result = {"result": 50, "description": "insufficientAccessRights", "message": "Access denied on UsersB"}
                                return False
                            if fail_mode == "referral":
                                self.response = [{"type": "searchResRef", "uri": ["ldap://child.corp.example.mil/OU=Hidden," + BASE]}]
                                return True
                        terms = re.findall(r"\((\w+)=([^()]*)\)", flt.split("(|", 1)[1])
                        for d, u in user_rows.items():
                            if not d.lower().endswith(sb.lower()):
                                continue
                            vals = {"userPrincipalName": u["upn"], "sAMAccountName": u["sam"]}
                            if any(fnmatch.fnmatchcase(vals.get(attr, "").lower(), pat.lower()) for attr, pat in terms):
                                self.entries.append(type("E", (), {
                                    "distinguishedName": d, "entry_dn": d,
                                    "userPrincipalName": u["upn"], "sAMAccountName": u["sam"],
                                    "userAccountControl": u.get("uac", 512),
                                })())
                        # Real ldap3 returns False with result code 0 when zero entries matched.
                        ok = bool(self.entries)
                        if outcomes is not None:
                            outcomes.append((sb, ok, self.result["result"]))
                        return ok
                    return bool(self.entries)

                def unbind(self):
                    return True

            return _PreConn()

        base_params = {
            "groups": ["SITEA-Approvers"],
            "servers": [{"fqdn": "dc01.corp.example.mil"}],
            "domain": "corp.example.mil",
            "group_base": ou_grp,
            "user_base": [ou_a, ou_b],
            "card_test_cn": cn,
            "card_matches": digits6_rule,
            "user": "svc", "password": "pw", "live_probe": True,
        }

        # (1a) Near match alongside exact {digits6} -> PASS (does not block deploy as duplicate)
        for near_upn in ("1234567890.adm@mil", "1234567890123@mil", "1234567890abcdef@mil", "12345678901234567@mil"):
            with self.subTest(preflight_near_with_exact=near_upn):
                rows = {
                    u_exact: {"upn": "1234567890123456@mil", "sam": "jdoe"},
                    u_near: {"upn": near_upn, "sam": "jdoe.adm"},
                }
                chk = mod.probe_ldap(base_params, connect_fn=lambda *a, r=rows: (_make_pre_conn(r), 1, ""))
                self.assertEqual(chk["status"], "pass", chk)
                self.assertEqual(chk["card_tested"]["dns"], [u_exact])

            # (1b) Near match as SOLE hit -> FAIL (never passes as sole match)
            with self.subTest(preflight_near_sole=near_upn):
                rows = {u_near: {"upn": near_upn, "sam": "jdoe.adm"}}
                chk = mod.probe_ldap(base_params, connect_fn=lambda *a, r=rows: (_make_pre_conn(r), 1, ""))
                self.assertEqual(chk["status"], "fail", chk)
                self.assertIn("not found", chk["cause"])
                self.assertEqual(chk["card_tested"]["dns"], [])

        # (1c) Real second {digits6} match -> FAIL as duplicate
        rows_dup = {
            u_exact: {"upn": "1234567890123456@mil", "sam": "jdoe"},
            u_dup: {"upn": "1234567890654321@mil", "sam": "jdoe2"},
        }
        chk_dup = mod.probe_ldap(base_params, connect_fn=lambda *a: (_make_pre_conn(rows_dup), 1, ""))
        self.assertEqual(chk_dup["status"], "fail", chk_dup)
        self.assertIn("matched 2 accounts", chk_dup["cause"])

        # (2a) Match in OU 1 with OU 2 empty (real ldap3 returns False with result=0) -> PASS (accepted)
        rows_one = {u_exact: {"upn": "1234567890123456@mil", "sam": "jdoe"}}
        pre_outcomes = []
        chk_empty_ou2 = mod.probe_ldap(base_params, connect_fn=lambda *a: (_make_pre_conn(rows_one, outcomes=pre_outcomes), 1, ""))
        self.assertEqual(chk_empty_ou2["status"], "pass", chk_empty_ou2)
        self.assertEqual(chk_empty_ou2["card_tested"]["dns"], [u_exact])
        self.assertEqual(pre_outcomes, [(ou_a, True, 0), (ou_b, False, 0)])

        # (2b) Second configured base fails subtree search (non-zero code) -> FAIL with cause (never passes with uniqueness unverified)
        chk_err = mod.probe_ldap(base_params, connect_fn=lambda *a: (_make_pre_conn(rows_one, fail_card_base=ou_b, fail_mode="code50"), 1, ""))
        self.assertEqual(chk_err["status"], "fail", chk_err)
        self.assertTrue(chk_err["blocking"])
        self.assertIn("subtree search failed", chk_err["cause"])
        self.assertIn(ou_b, chk_err["cause"])
        self.assertIn("insufficientAccessRights", chk_err["cause"])

        # (2c) Second configured base returns unfollowed referral -> FAIL with referral cause
        chk_ref = mod.probe_ldap(base_params, connect_fn=lambda *a: (_make_pre_conn(rows_one, fail_card_base=ou_b, fail_mode="referral"), 1, ""))
        self.assertEqual(chk_ref["status"], "fail", chk_ref)
        self.assertIn("unfollowed referral", chk_ref["cause"])
        self.assertIn("child.corp.example.mil", chk_ref["cause"])


class Field1491MemberMatchTests(unittest.TestCase):
    """1.149.1 field regression: card account FOUND (escaped-comma DN, two OU user bases, domain-root group base)
    must match direct group membership across requesters/approvers/admins/templates/wall_readers, while keeping
    every security rule (one account per card, DN + objectGUID match, fail closed on absent UPN or OU referral)."""

    RULES = [
        {"attribute": "sAMAccountName", "match": "{edipi}.mil"},
        {"attribute": "sAMAccountName", "match": "{edipi}.ctr"},
        {"attribute": "sAMAccountName", "match": "{edipi}.civ"},
        {"attribute": "userPrincipalName", "match": "{edipi}@mil"},
    ]
    OU1 = "OU=Client Services," + BASE
    OU2 = "OU=Privileges,OU=Enterprise Management," + BASE
    GRP_OU = "OU=Groups,OU=Ansible,OU=Services,OU=Enterprise Management," + BASE
    USER_DN = r"CN=Doe\, John A CTR XYZ (US),OU=Site1,OU=Accounts," + OU1
    USER_DN_HEX = r"CN=Doe\2c John A CTR XYZ (US),OU=Site1,OU=Accounts,OU=Client Services,DC=CORP,DC=EXAMPLE,DC=MIL"
    CN = "DOE.JOHN.A.1234567890"

    def _make_conn(self, upn="john.a.doe.ctr@corp.example.mil", member_dn=None, guid_val=None,
                   raw_guid=None, extra_users=None, ou_referral=None):
        import uuid as _uuid
        g_bytes = _uuid.UUID("11223344-5566-7788-99aa-bbccddeeff00").bytes_le if guid_val is None else guid_val
        user_dn = self.USER_DN
        m_dn = member_dn or user_dn
        group_dns = {
            "CN=XYZ IT Ansible Portal User," + self.GRP_OU: [m_dn],
            "CN=XYZ IT Ansible Portal Approver," + self.GRP_OU: [m_dn],
            "CN=XYZ IT Ansible Portal Admin," + self.GRP_OU: [m_dn],
            "CN=XYZ IT Ansible Portal Template," + self.GRP_OU: [m_dn],
            "CN=XYZ IT Ansible Portal Wall," + self.GRP_OU: [m_dn],
        }
        all_users = [(user_dn, {"sAMAccountName": "1234567890.ctr", "userAccountControl": 512, "objectGUID": g_bytes,
                                **({"userPrincipalName": upn} if upn is not None else {})},
                      {"objectGUID": [raw_guid]} if raw_guid is not None else None)]
        for xdn, xattrs in (extra_users or []):
            all_users.append((xdn, xattrs, None))

        class _Conn(object):
            def __init__(self):
                self.response, self.result, self.searches = [], {}, []

            def _ok(self, entries, refs=()):
                self.response = [dict(e, type="searchResEntry") for e in entries]
                for ref in refs:
                    self.response.append({"type": "searchResRef", "uri": [ref]})
                self.result = {
                    "result": 0, "description": "success",
                    "controls": {"1.2.840.113556.1.4.319": {"value": {"size": 0, "cookie": b""}}},
                }
                return bool(self.response)

            def search(self, base, flt, scope, attributes=None, **kw):
                self.searches.append((base, flt))
                if base == "" and flt == "(objectClass=*)":
                    return self._ok([{"dn": "", "attributes": {
                        "defaultNamingContext": "DC=CORP,DC=EXAMPLE,DC=MIL",
                        "rootDomainNamingContext": "DC=EXAMPLE,DC=MIL",
                    }}])
                if flt == "(objectClass=group)":
                    hits = [{"dn": base, "attributes": {"distinguishedName": base}}] if base in group_dns else []
                    return self._ok(hits)
                if "(objectCategory=group)" in flt:
                    hits = []
                    for gdn in group_dns:
                        gcn = gdn.split(",")[0][3:]
                        if ("(cn=" + gcn + ")") in flt and gdn.lower().endswith(base.lower()):
                            hits.append({"dn": gdn, "attributes": {"distinguishedName": gdn}})
                    return self._ok(hits)
                if "memberOf:" in flt:
                    refs = [ou_referral] if (ou_referral and base.lower() == Field1491MemberMatchTests.OU1.lower()) else []
                    hits = []
                    for gdn, members in group_dns.items():
                        if gdn in flt:
                            for mdn in members:
                                if mdn.lower().endswith(base.lower()):
                                    attrs = {"sAMAccountName": "1234567890.ctr", "userAccountControl": 512, "objectGUID": g_bytes}
                                    if upn is not None:
                                        attrs["userPrincipalName"] = upn
                                    ent = {"dn": mdn, "attributes": attrs}
                                    if raw_guid is not None:
                                        ent["raw_attributes"] = {"objectGUID": [raw_guid]}
                                    hits.append(ent)
                    return self._ok(hits, refs=refs)
                if "objectCategory=person" in flt and "(|" in flt:
                    hits = []
                    for udn, uattrs, uraw in all_users:
                        if udn.lower().endswith(base.lower()) and "1234567890" in flt:
                            ent = {"dn": udn, "attributes": dict(uattrs)}
                            if uraw:
                                ent["raw_attributes"] = dict(uraw)
                            hits.append(ent)
                    return self._ok(hits)
                return self._ok([])

            def unbind(self):
                pass

        return _Conn()

    def test_escaped_comma_dn_escaping_and_upn_variants(self):
        want = {
            "requesters": ["XYZ IT Ansible Portal User"],
            "approvers": ["XYZ IT Ansible Portal Approver"],
            "admins": ["XYZ IT Ansible Portal Admin"],
            "templates": ["XYZ IT Ansible Portal Template"],
            "wall_readers": ["XYZ IT Ansible Portal Wall"],
        }
        opts = {"domain": "CORP.EXAMPLE.MIL", "user_base": [self.OU1, self.OU2], "group_base": "", "matches": self.RULES}

        # 1. Both UPN=1234567890@mil and UPN=other, with member DN using \2c hex escape + uppercase DC
        for upn in ("1234567890@mil", "john.a.doe.ctr@corp.example.mil"):
            with self.subTest(upn=upn):
                conn = self._make_conn(upn=upn, member_dn=self.USER_DN_HEX)
                ad = G.Groups(want, opts, opener=opener(conn))
                r = ad.refresh()
                self.assertTrue(r["ok"], r.get("error"))
                self.assertEqual(r["group_bases"], ["DC=CORP,DC=EXAMPLE,DC=MIL"])
                for role in want:
                    self.assertTrue(ad.has(role, self.CN), (upn, role))
                cd = ad.card_diag(self.CN)
                self.assertEqual(cd["status"], "matched")
                ctr_row = next(x for x in cd["rules"] if x["match"] == "{edipi}.ctr")
                self.assertEqual(ctr_row["result"], "found")
                self.assertEqual(ctr_row["base"], self.OU1)

        # 2. Absent UPN fails closed (missing userPrincipalName -> state is not known, no group counts)
        conn_no_upn = self._make_conn(upn=None)
        ad_no_upn = G.Groups(want, opts, opener=opener(conn_no_upn))
        self.assertTrue(ad_no_upn.refresh()["ok"])
        for role in want:
            self.assertFalse(ad_no_upn.has(role, self.CN), role)
        self.assertIn("state is not known", ad_no_upn.account(self.CN)[1])

        # 3. Valid-UTF-8 objectGUID bytes decoded to str by schema-less ldap3 -> falls back to raw_attributes
        import uuid as _uuid
        ascii_guid = _uuid.UUID("12345678-1234-5678-1234-567812345678").bytes_le
        conn_utf8_guid = self._make_conn(guid_val=ascii_guid.decode("utf-8"), raw_guid=ascii_guid)
        ad_utf8 = G.Groups(want, opts, opener=opener(conn_utf8_guid))
        self.assertTrue(ad_utf8.refresh()["ok"])
        self.assertTrue(ad_utf8.has("requesters", self.CN))

        # 4. Security invariants: different RDN (unescaped comma), mismatched GUID, duplicate account, OU referral -> fail closed
        bad_dn = "CN=Doe,CN=John A CTR XYZ (US),OU=Site1,OU=Accounts," + self.OU1
        ad_bad_dn = G.Groups(want, opts, opener=opener(self._make_conn(member_dn=bad_dn)))
        self.assertTrue(ad_bad_dn.refresh()["ok"])
        self.assertFalse(ad_bad_dn.has("requesters", self.CN))

        dup_dn = "CN=Doe Admin," + self.OU2
        conn_dup = self._make_conn(extra_users=[(dup_dn, {
            "sAMAccountName": "1234567890.civ", "userPrincipalName": "john.adm@corp.example.mil",
            "userAccountControl": 512, "objectGUID": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        })])
        ad_dup = G.Groups(want, opts, opener=opener(conn_dup))
        self.assertTrue(ad_dup.refresh()["ok"])
        self.assertFalse(ad_dup.has("requesters", self.CN))
        self.assertIn("more than one", ad_dup.account(self.CN)[1])

        # OU bases must NOT allow forest/domainDNS partition referrals
        self.assertEqual(G._base_partitions(self.OU1, "DC=EXAMPLE,DC=MIL"), set())
        conn_ref = self._make_conn(ou_referral="ldap://dc.corp.example.mil/CN=Configuration,DC=EXAMPLE,DC=MIL")
        ad_ref = G.Groups(want, opts, opener=opener(conn_ref))
        r_ref = ad_ref.refresh()
        self.assertFalse(r_ref["ok"])
        self.assertIn("reference it does not follow", r_ref["error"])

    def test_my_access_safe_groups_matches_domain_prefix_dn_and_wall_readers(self):
        import my_access
        import site_portal as sp
        tmp = tempfile.mkdtemp()
        actions_path = os.path.join(tmp, "actions.json")
        with open(actions_path, "w") as fh:
            json.dump({"actions": {}}, fh)
        tpl_dn = "CN=XYZ IT Ansible Portal Template," + self.GRP_OU
        cfg = sp.Config({
            "PORTAL_DATA": tmp,
            "PORTAL_ACTIONS": actions_path,
            "PORTAL_AAP_URL": "https://aap.corp.example.mil",
            "PORTAL_LDAP_DOMAIN": "CORP.EXAMPLE.MIL",
            "PORTAL_LDAP_USER_BASE": [self.OU1, self.OU2],
            "PORTAL_LDAP_GROUP_BASE": "",
            "PORTAL_AD_CARD_MATCHES": json.dumps(self.RULES),
            "PORTAL_REQUESTER_GROUPS": json.dumps([r"CORP\XYZ IT Ansible Portal User"]),
            "PORTAL_APPROVER_GROUPS": json.dumps([r"CORP\XYZ IT Ansible Portal Approver"]),
            "PORTAL_ADMIN_GROUPS": json.dumps([r"CORP\XYZ IT Ansible Portal Admin"]),
            "PORTAL_WALL_FEEDBACK_READERS": json.dumps(["XYZ IT Ansible Portal Wall"]),
        })
        conn = self._make_conn(member_dn=self.USER_DN_HEX)
        cfg.ad_groups.reader.opener = opener(conn)
        portal = sp.Portal(cfg, start_ad=False)
        cfg.ad_groups.want["templates"] = [tpl_dn]
        self.assertTrue(cfg.ad_groups.refresh()["ok"])
        with sp.access_pinned(cfg):
            doc = my_access.build_my_access(
                cfg, portal, self.CN, sp.access_rows, sp.template_allowed,
                sp.run_refusal, sp.approve_refusal, sp.ad_diag,
                wall_fb_fn=sp.wall_may_feedback, wall_fb_read_fn=sp.wall_may_read_feedback,
            )
        by_role = {g["role"]: g for g in doc["ad"]["groups"]}
        for role in ("requesters", "approvers", "admins", "templates", "wall_readers"):
            self.assertIn(role, by_role)
            self.assertTrue(by_role[role]["found"], role)
            self.assertTrue(by_role[role]["matched"], (role, by_role[role]))
        # Security: wall_readers alone must NEVER grant portal view entry via reader_match
        cfg_wall_only = sp.Config({
            "PORTAL_DATA": tempfile.mkdtemp(),
            "PORTAL_ACTIONS": actions_path,
            "PORTAL_READER_GROUPS": json.dumps(["XYZ IT Ansible Portal Approver"]),
            "PORTAL_WALL_FEEDBACK_READERS": json.dumps(["XYZ IT Ansible Portal Wall"]),
            "PORTAL_LDAP_DOMAIN": "CORP.EXAMPLE.MIL",
            "PORTAL_LDAP_USER_BASE": [self.OU1, self.OU2],
            "PORTAL_AD_CARD_MATCHES": json.dumps(self.RULES),
        })
        cfg_wall_only.ad_groups.reader.opener = opener(self._make_conn())
        # Remove user from Approver group only: wall_readers membership must not open portal entry
        cfg_wall_only.ad_groups.refresh()
        cfg_wall_only.ad_groups.last["groups"]["readers"][0]["keys"] = []
        self.assertEqual(cfg_wall_only.reader_match(self.CN), "")




class DnSemicolon1491(unittest.TestCase):
    def test_unescaped_semicolon_never_equals_escaped(self):
        self.assertNotEqual(G._dn_norm("CN=A;B,DC=x"), G._dn_norm("CN=A\\;B,DC=x"))
        self.assertEqual(G._dn_norm("CN=Doe\\, John,DC=x"), G._dn_norm("cn=doe\\2C john,dc=X"))


class DemandsRoleIsolation1670(unittest.TestCase):
    def test_demands_ldap_error_does_not_clear_other_roles(self):
        """1.167.0 r2: LDAP error reading Demands groups must not clear or deny any other role's result."""
        fail_demands = [False]

        class FailOnDemandsConn(FakeConn):
            def search(self, base, flt, scope, attributes=None, **kw):
                if fail_demands[0] and "EA-Demands-Read" in flt:
                    raise RuntimeError("LDAP operationsError on EA-Demands-Read")
                return super().search(base, flt, scope, attributes=attributes, **kw)

        app_dn = "CN=Portal-Approvers," + BASE
        dr_dn = "CN=EA-Demands-Read," + BASE
        dw_dn = "CN=EA-Demands-Write," + BASE
        u_dn = "CN=Alice," + BASE
        users = {u_dn: {"upn": "1111111111@mil", "sam": "1111111111.civ", "uac": 512, "alt": []}}
        groups = {app_dn: [u_dn], dr_dn: [u_dn], dw_dn: [u_dn]}
        cn = "ALICE.TEST.A.1111111111"
        logged = []

        conn = FailOnDemandsConn()
        ad = G.Groups(
            {"approvers": ["Portal-Approvers"], "demands_read": ["EA-Demands-Read"], "demands_write": ["EA-Demands-Write"]},
            {"domain": "corp.example.mil", "base": BASE},
            opener=opener(conn),
            on_change=logged.append,
        )
        with patch.dict(USERS, users, clear=True), patch.dict(GROUPS, groups, clear=True):
            # Initial healthy refresh
            r1 = ad.refresh()
            self.assertTrue(r1["ok"], r1.get("error"))
            self.assertTrue(ad.has("approvers", cn))
            self.assertTrue(ad.has("demands_read", cn))
            self.assertTrue(ad.has("demands_write", cn))
            self.assertEqual(len(logged), 1)

            # Now LDAP fails when reading demands_read
            fail_demands[0] = True
            r2 = ad.refresh()
            self.assertTrue(r2["ok"], "Other roles must stay healthy when demands_read errors: %r" % (r2,))
            self.assertTrue(ad.has("approvers", cn), "Approvers role must not be cleared or denied")
            self.assertTrue(ad.has("demands_write", cn), "Unaffected demands_write role must stay intact")
            self.assertFalse(ad.has("demands_read", cn), "Failed demands_read role must fall back to not a member")
            self.assertIn("demands_read", r2.get("role_errors") or {})
            self.assertEqual(len(logged), 2, "Role error transition must notify on_change for logging")
            self.assertTrue(ad.status("approvers")["ok"])
            self.assertFalse(ad.status("demands_read")["ok"])
            self.assertTrue(ad.status("demands_read")["error"])

if __name__ == "__main__":
    unittest.main()
