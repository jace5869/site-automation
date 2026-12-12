#!/usr/bin/env python3
"""1.138.0: Unit tests for read-only My access (/portal/access, /portal/api/access, my_access.py):
role ladder evaluation, AD degraded/stale honesty, strict zero-leakage guarantees, limited-user scope,
and HTTP 405 read-only enforcement. Placeholders only (SITEA, corp.example.mil, 192.0.2.x)."""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FILES = os.path.join(ROOT, "roles", "site_portal_stack", "files")
STATIC = os.path.join(FILES, "static")
for p in (HERE, FILES, os.path.join(ROOT, "plugins", "module_utils"), os.path.join(ROOT, "plugins", "filter")):
    if p not in sys.path:
        sys.path.insert(0, p)

import my_access  # noqa: E402
from page_access_fixture import grant_pages  # noqa: E402
import site_portal as sp  # noqa: E402

NOW = 1_800_000_000.0


class FakeAdGroups(object):
    RETRY = 60

    def __init__(self, memberships=None, ok=True, fresh=True, age=30, groups_diag=None, card=True, why=""):
        self.memberships = memberships or {}   # (role_key, cn) -> [(group, attr)]
        self.last = {"at": NOW - age, "ok": ok} if age is not None else None
        self._fresh = fresh
        self._diag = {"read": bool(ok and fresh), "why": why, "groups": list(groups_diag or []), "card": card}

    def fresh(self, last, now=None):
        return bool(self._fresh and last and last.get("ok"))

    def has(self, role, cn):
        return bool(self.group_matches(role, cn))

    def group_matches(self, role, cn, only=None):
        if not self._fresh or not self.last or not self.last.get("ok"):
            return []
        hits = self.memberships.get((role, cn), [])
        if only is not None:
            only_low = {x.casefold() for x in only}
            return [h for h in hits if h[0].casefold() in only_low]
        return list(hits)

    def diag(self, cn):
        return dict(self._diag)


def make_env(tmp, extra=None):
    actions_path = os.path.join(tmp, "actions.json")
    actions = {
        "actions": {
            "act_open": {"title": "Ping host", "summary": "Checks host reachability.", "area": "Network",
                         "aap": {"type": "job", "name": "Net - ping"}, "vars": {}},
            "act_who": {"title": "Restricted fix", "summary": "Runs restricted fix.", "area": "Linux",
                        "aap": {"type": "job", "name": "Linux - fix"},
                        "who": ["OTHER.SECRET.USER.9999999999"], "vars": {}},
            "act_tpl": {"title": "Scoped workflow", "summary": "Runs scoped VM workflow.", "area": "VMware",
                        "aap": {"type": "workflow", "name": "VM - patch"},
                        "approval": True, "vars": {}},
        }
    }
    with open(actions_path, "w", encoding="utf-8") as fh:
        json.dump(actions, fh)
    env = {
        "PORTAL_DATA": tmp,
        "PORTAL_REPORTS": tmp,
        "PORTAL_ACTIONS": actions_path,
        "PORTAL_AAP_URL": "https://aap.corp.example.mil",
        "PORTAL_AAP_TOKEN": "SUPER_SECRET_AAP_TOKEN_123",
        "PORTAL_TIME_ZONE": "UTC",
        "PORTAL_ACCESS_CONTACT": "Ops Desk (ops@corp.example.mil)",
    }
    if extra:
        env.update(extra)
    return env


class MyAccessModelTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name

    def _build(self, cfg, portal, cn):
        with sp.access_pinned(cfg):
            return my_access.build_my_access(
                cfg, portal, cn, sp.access_rows, sp.template_allowed, sp.run_refusal,
                sp.approve_refusal, sp.ad_diag,
                wall_fb_fn=sp.wall_may_feedback, wall_fb_read_fn=sp.wall_may_read_feedback, now=NOW,
            )

    def test_open_defaults_and_two_person_control(self):
        cfg = sp.Config(make_env(self.tmp))
        portal = sp.Portal(cfg, start_ad=False)
        doc = self._build(cfg, portal, "DOE.JANE.Q.1234567890")
        roles = {r["id"]: r for r in doc["roles"]}
        self.assertTrue(doc["read_only"])
        self.assertEqual(roles["viewer"]["status"], "yes")
        self.assertEqual(roles["viewer"]["kind"], "Open default")
        self.assertEqual(roles["runner"]["status"], "yes")
        self.assertEqual(roles["approver"]["status"], "no")
        self.assertEqual(roles["admin"]["status"], "no")
        self.assertEqual(doc["highest"]["id"], "runner")
        self.assertFalse(doc["self_approval"])
        self.assertTrue(any(c["id"] == "ctrl:self-approve" and c["state"] == "blocked" for c in doc["controls"]))

    def test_degraded_ad_shows_not_known_and_named_list_fallback(self):
        cfg = sp.Config(make_env(self.tmp, {
            "PORTAL_READERS": json.dumps(["DOE.JANE.Q.1234567890"]),
            "PORTAL_READER_GROUPS": json.dumps(["SITEA-Portal-View"]),
            "PORTAL_REQUESTER_GROUPS": json.dumps(["SITEA-Portal-Run"]),
            "PORTAL_APPROVER_GROUPS": json.dumps(["SITEA-Portal-Approve"]),
            "PORTAL_ADMIN_GROUPS": json.dumps(["SITEA-Portal-Admin"]),
        }))
        cfg.ad_groups = FakeAdGroups(ok=False, fresh=False, age=900, why="no DC answered")
        portal = sp.Portal(cfg, start_ad=False)
        doc = self._build(cfg, portal, "DOE.JANE.Q.1234567890")
        roles = {r["id"]: r for r in doc["roles"]}
        self.assertTrue(doc["ad"]["degraded"])
        self.assertEqual(roles["viewer"]["status"], "yes")         # named card fallback works offline
        self.assertEqual(roles["viewer"]["kind"], "Named list")
        self.assertEqual(roles["runner"]["status"], "unk")         # AD down -> Not known, never green
        self.assertEqual(roles["approver"]["status"], "unk")
        self.assertEqual(roles["admin"]["status"], "unk")

    def test_zero_leakage_of_other_users_secrets_and_admin_groups(self):
        cfg = sp.Config(make_env(self.tmp, {
            "PORTAL_READERS": json.dumps(["DOE.JANE.Q.1234567890", "SMITH.BOB.M.5555555555"]),
            "PORTAL_ADMINS": json.dumps(["ADMIN.ALICE.X.7777777777"]),
            "PORTAL_ADMIN_GROUPS": json.dumps(["SITEA-Secret-Admins"]),
            "PORTAL_LDAP_LOGIN": json.dumps({"user": "svc_ldap_bind@corp.example.mil", "password": "LDAP_BIND_SECRET_XYZ"}),
        }))
        cfg.ad_groups = FakeAdGroups(
            ok=True, fresh=True, age=20,
            groups_diag=[{"role": "admins", "name": "SITEA-Secret-Admins", "found": True, "members": 7}],
        )
        portal = sp.Portal(cfg, start_ad=False)
        doc = self._build(cfg, portal, "DOE.JANE.Q.1234567890")
        dumped = json.dumps(doc)
        # Never leak other users' CNs, secrets, bind account, or admin group names/counts to non-admin
        for forbidden in ("SMITH.BOB", "ADMIN.ALICE", "OTHER.SECRET.USER", "SUPER_SECRET_AAP_TOKEN_123",
                          "LDAP_BIND_SECRET_XYZ", "svc_ldap_bind", "SITEA-Secret-Admins"):
            self.assertNotIn(forbidden, dumped, forbidden)
        # 1.138.0: only admins receive rows revealing group count and lookup outcomes.
        self.assertFalse(any(g["role"] == "admins" for g in doc["ad"]["groups"]))
        admin = self._build(cfg, portal, "ADMIN.ALICE.X.7777777777")
        adm_diag, = [g for g in admin["ad"]["groups"] if g["role"] == "admins"]
        self.assertEqual((adm_diag["name"], adm_diag["found"], adm_diag["members"]),
                         ("SITEA-Secret-Admins", True, 7))

    def test_limited_user_sees_only_granted_templates(self):
        cfg = sp.Config(make_env(self.tmp, {
            "PORTAL_READERS": json.dumps(["VIEWER.ONLY.A.1111111111"]),
            "PORTAL_REQUESTERS": json.dumps(["VIEWER.ONLY.A.1111111111"]),
        }))
        cfg.ad_groups = FakeAdGroups(
            memberships={("templates", "SCOPED.USER.B.2222222222"): [("SITEA-VM-Patchers", "userPrincipalName")]},
            ok=True, fresh=True, age=15,
            groups_diag=[
                {"role": "templates", "name": "SITEA-VM-Patchers", "found": True, "members": 4},
                {"role": "templates", "name": "SITEA-Hidden-Group", "found": True, "members": 2},
            ],
        )
        portal = sp.Portal(cfg, start_ad=False)
        portal.actions["act_tpl"]["tid"] = 99
        portal.actions["act_open"]["tid"] = 10
        portal.actions["act_who"]["tid"] = 20
        # Write saved template grants into access.json via Store
        key_tpl = "wf_99"
        key_hidden = "jt_10"
        old_doc, old_err = cfg.access.read()
        rev = cfg.access.revision(old_doc, old_err)
        cfg.access.save({
            "schema_version": 1,
            "portal_template_access": {
                key_tpl: {"template": "VM - patch", "run_groups": ["SITEA-VM-Patchers"], "approve_groups": [],
                          "on_portal": True, "confirm_again": True},
                key_hidden: {"template": "Net - ping", "run_groups": ["SITEA-Hidden-Group"], "approve_groups": [],
                             "on_portal": True, "confirm_again": False},
            },
        }, rev, "ADMIN.ALICE.X.7777777777", "2026-11-27T12:00:00Z")
        # Populate catalog so access_rows considers both templates current
        portal.admin_catalog.rows = {
            key_tpl: {"key": key_tpl, "type": "workflow", "id": 99, "name": "VM - patch", "approval": True},
            key_hidden: {"key": key_hidden, "type": "job", "id": 10, "name": "Net - ping", "approval": False},
        }
        portal.admin_catalog.at = NOW
        portal.admin_catalog.mono = time.monotonic()
        portal.admin_catalog.error = ""

        doc = self._build(cfg, portal, "SCOPED.USER.B.2222222222")
        self.assertTrue(doc["identity"]["limited"])
        shown_names = [t["name"] for t in doc["templates"]]
        self.assertEqual(shown_names, ["act_tpl"])
        dumped = json.dumps(doc)
        self.assertNotIn("Ping host", dumped)
        self.assertNotIn("Restricted fix", dumped)
        self.assertNotIn("SITEA-Hidden-Group", dumped)

    def test_safe_groups_matches_domain_prefix_dn_templates_and_wall_readers(self):
        tpl_dn = "CN=SITEA-VM-Patchers,OU=Groups,DC=corp,DC=example,DC=mil"
        hidden_dn = "CN=SITEA-Hidden-Group,OU=Groups,DC=corp,DC=example,DC=mil"
        cfg = sp.Config(make_env(self.tmp, {
            "PORTAL_READERS": json.dumps(["VIEWER.ONLY.A.1111111111"]),
            "PORTAL_REQUESTER_GROUPS": json.dumps([r"CORP\SITEA-Portal-Run"]),
            "PORTAL_WALL_FEEDBACK_READERS": json.dumps(["SITEA-Wall-Readers"]),
        }))
        cn = "SCOPED.USER.B.2222222222"
        cfg.ad_groups = FakeAdGroups(
            memberships={
                ("requesters", cn): [(r"CORP\SITEA-Portal-Run", "sAMAccountName")],
                ("templates", cn): [(tpl_dn, "sAMAccountName")],
                ("wall_readers", cn): [("SITEA-Wall-Readers", "sAMAccountName")],
            },
            ok=True, fresh=True, age=15,
            groups_diag=[
                {"role": "requesters", "name": "SITEA-Portal-Run", "found": True, "members": 3},
                {"role": "templates", "name": "SITEA-VM-Patchers", "found": True, "members": 4},
                {"role": "templates", "name": "SITEA-Hidden-Group", "found": True, "members": 2},
                {"role": "wall_readers", "name": "SITEA-Wall-Readers", "found": True, "members": 5},
                {"role": "admins", "name": "SITEA-Secret-Admins", "found": True, "members": 1},
            ],
        )
        portal = sp.Portal(cfg, start_ad=False)
        portal.actions["act_tpl"]["tid"] = 99
        portal.actions["act_open"]["tid"] = 10
        old_doc, old_err = cfg.access.read()
        rev = cfg.access.revision(old_doc, old_err)
        cfg.access.save({
            "schema_version": 1,
            "portal_template_access": {
                "wf_99": {"template": "VM - patch", "run_groups": [tpl_dn], "approve_groups": [],
                          "on_portal": True, "confirm_again": False},
                "jt_10": {"template": "Net - ping", "run_groups": [hidden_dn], "approve_groups": [],
                          "on_portal": True, "confirm_again": False},
            },
        }, rev, "ADMIN.ALICE.X.7777777777", "2026-11-27T12:00:00Z")
        portal.admin_catalog.rows = {
            "wf_99": {"key": "wf_99", "type": "workflow", "id": 99, "name": "VM - patch", "approval": True},
            "jt_10": {"key": "jt_10", "type": "job", "id": 10, "name": "Net - ping", "approval": False},
        }
        portal.admin_catalog.at = NOW
        portal.admin_catalog.mono = time.monotonic()
        portal.admin_catalog.error = ""

        doc = self._build(cfg, portal, cn)
        by_key = {(g["role"], g["name"]): g for g in doc["ad"]["groups"]}
        self.assertTrue(by_key[("requesters", "SITEA-Portal-Run")]["matched"])
        self.assertTrue(by_key[("templates", "SITEA-VM-Patchers")]["matched"])
        self.assertTrue(by_key[("wall_readers", "SITEA-Wall-Readers")]["matched"])
        # Non-admin must STILL never see hidden template groups or admin groups
        self.assertNotIn(("templates", "SITEA-Hidden-Group"), by_key)
        self.assertNotIn(("admins", "SITEA-Secret-Admins"), by_key)


class MyAccessHttpTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name

    def _request(self, handler_cls, method, path, cn="DOE.JANE.Q.1234567890"):
        h = handler_cls.__new__(handler_cls)
        h.command, h.path, h.request_version = method, path, "HTTP/1.1"
        h.requestline = "%s %s HTTP/1.1" % (method, path)
        h.client_address = ("192.0.2.5", 12345)
        h.headers = {"X-SSL-Client-Verify": "SUCCESS", "X-SSL-Client-S-DN": "CN=" + cn, "Host": "portal.corp.example.mil"}
        h.rfile = io.BytesIO(b"")
        h.wfile = io.BytesIO()
        getattr(h, "do_" + method)()
        head, body = h.wfile.getvalue().split(b"\r\n\r\n", 1)
        lines = head.decode("utf-8", "replace").split("\r\n")
        return int(lines[0].split()[1]), dict(ln.split(": ", 1) for ln in lines[1:] if ": " in ln), body

    def test_routes_csp_readonly_405_and_unauthorized_403(self):
        cfg = sp.Config(make_env(self.tmp, {"PORTAL_READERS": json.dumps(["DOE.JANE.Q.1234567890"])}))
        portal = sp.Portal(cfg, start_ad=False)
        handler = sp.make_handler(cfg, portal, STATIC)

        # Authenticated viewer: GET /access & /api/access -> 200
        code, hdrs, body = self._request(handler, "GET", "/access")
        self.assertEqual(code, 200)
        html = body.decode("utf-8")
        self.assertIn("static/my-access.js", html)
        self.assertIn("static/my-access.css", html)
        self.assertNotIn("style=", html)
        self.assertNotRegex(html, r"<script>(?!</script>)")
        self.assertEqual(hdrs.get("Content-Security-Policy"), sp.PAGE_CSP)

        code, hdrs, body = self._request(handler, "GET", "/api/access")
        self.assertEqual(code, 200)
        self.assertEqual(hdrs.get("Cache-Control"), "no-store")
        doc = json.loads(body.decode("utf-8"))
        self.assertTrue(doc["read_only"])
        self.assertEqual(doc["identity"]["cn"], "DOE.JANE.Q.1234567890")

        # POST to /access and /api/access refused with 405 Method Not Allowed
        for p in ("/access", "/my-access", "/api/access"):
            code, hdrs, _ = self._request(handler, "POST", p)
            self.assertEqual(code, 405, p)
            self.assertEqual(hdrs.get("Allow"), "GET, HEAD")

        # Unauthorized user gets 403 on both GET and POST
        for meth in ("GET", "POST"):
            code, _, _ = self._request(handler, meth, "/api/access", cn="INTRUDER.NONE.Z.0000000000")
            self.assertEqual(code, 403, meth)

        cfg.page_access_enforce = True
        # Site map and Health wall endpoints require page grants, then answer 200 with grey 'not read' when SWIS/DB unconfigured
        for p in ("/sitemap", "/api/sitemap", "/api/wall/health"):
            self.assertEqual(self._request(handler, "GET", p)[0], 403, p)
        grant_pages(cfg, ["sitemap", "wall"], ["DOE.JANE.Q.1234567890"])
        code, _, body = self._request(handler, "GET", "/sitemap")
        self.assertEqual(code, 200)
        self.assertIn("static/wall-land.js", body.decode("utf-8"))
        code, _, body = self._request(handler, "GET", "/api/sitemap")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body.decode("utf-8"))["state"], "stale")
        code, _, body = self._request(handler, "GET", "/api/wall/health")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body.decode("utf-8"))["state"], "stale")


class _StubLdapConn(object):
    """Minimal read-only ldap3 Connection stub for real site_ad_groups card-lookup diagnostics."""

    def __init__(self, users=None, card_exc=None, card_refs=None, group_dn="CN=SITEA-Portal-View,OU=Groups,DC=corp,DC=example,DC=mil"):
        self.users = list(users or [])
        self.card_exc = card_exc
        self.card_refs = list(card_refs or [])
        self.group_dn = group_dn
        self.response = []
        self.result = {}

    def _ok(self, entries):
        self.response = [dict(e, type="searchResEntry") for e in entries]
        self.result = {"result": 0, "description": "success",
                       "controls": {"1.2.840.113556.1.4.319": {"value": {"size": 0, "cookie": b""}}}}
        return bool(self.response)

    def search(self, base, flt, scope, attributes=None, **kw):
        if base == "" and "objectClass=*" in flt:
            return self._ok([{"dn": "", "attributes": {
                "defaultNamingContext": "DC=corp,DC=example,DC=mil",
                "rootDomainNamingContext": "DC=corp,DC=example,DC=mil",
            }}])
        if "objectCategory=group" in flt:
            return self._ok([{"dn": self.group_dn, "attributes": {"distinguishedName": self.group_dn}}])
        if "memberOf:" in flt:
            return self._ok(self.users)
        if "objectCategory=person" in flt:
            if self.card_exc is not None:
                raise self.card_exc
            ok = self._ok([u for u in self.users if str(u.get("dn") or "").lower().endswith(base.lower())])
            for uris in self.card_refs:
                self.response.append({"type": "searchResRef", "uri": list(uris)})
            return ok
        return self._ok([])

    def unbind(self):
        return True


class MyAccessCardRulesAndDiagTests(unittest.TestCase):
    """1.145.0: real cfg.ldap_opts['matches'] rules, conflict/unreadable states, per-rule AD lookup results
    (found DN / not found / error + cause), and honest AD CARD MATCH box."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name

    def _build(self, cfg, portal, cn, now=None):
        with sp.access_pinned(cfg):
            return my_access.build_my_access(
                cfg, portal, cn, sp.access_rows, sp.template_allowed, sp.run_refusal,
                sp.approve_refusal, sp.ad_diag,
                wall_fb_fn=sp.wall_may_feedback, wall_fb_read_fn=sp.wall_may_read_feedback,
                now=time.time() if now is None else now,
            )

    def _cfg_with_rules(self, extra):
        base = {
            "PORTAL_READERS": json.dumps(["DOE.JANE.Q.1234567890"]),
            "PORTAL_READER_GROUPS": json.dumps(["SITEA-Portal-View"]),
            "PORTAL_LDAP_DOMAIN": "corp.example.mil",
            "PORTAL_LDAP_SERVERS": json.dumps([{"fqdn": "dc01.corp.example.mil", "address": "192.0.2.50"}]),
            "PORTAL_LDAP_LOGIN": json.dumps({"user": "svc_bind@corp.example.mil", "password": "SECRET_BIND_PW_999"}),
        }
        base.update(extra)
        return sp.Config(make_env(self.tmp, base))

    def test_loaded_rules_and_per_rule_found_and_not_found(self):
        rules = [
            {"attribute": "userPrincipalName", "match": "{edipi}@mil"},
            {"attribute": "sAMAccountName", "match": "{edipi}.ctr"},
        ]
        cfg = self._cfg_with_rules({"PORTAL_AD_CARD_MATCHES": json.dumps(rules)})
        user_dn = "CN=Doe Jane,OU=Users,DC=corp,DC=example,DC=mil"
        conn = _StubLdapConn(users=[{
            "dn": user_dn,
            "attributes": {
                "userPrincipalName": "1234567890@corp.example.mil",
                "sAMAccountName": "1234567890.ctr",
                "userAccountControl": 512,
                "objectGUID": "11111111222222223333333344444444",
            },
        }])
        cfg.ad_groups.reader.opener = lambda _o: (conn, "dc01.corp.example.mil:636", "")
        cfg.ad_groups.refresh()
        portal = sp.Portal(cfg, start_ad=False)
        doc = self._build(cfg, portal, "DOE.JANE.Q.1234567890")

        # Real loaded rules come from cfg.ldap_opts['matches'], never empty from string cfg.card_match
        self.assertEqual(doc["identity"]["card_rules_status"], "ok")
        self.assertEqual(doc["identity"]["card_rules"], rules)
        cm = doc["ad"]["card_match"]
        self.assertTrue(doc["ad"]["read"])
        self.assertEqual(cm["status"], "matched")
        self.assertTrue(cm["matched"])
        self.assertEqual(cm["dn"], user_dn)
        self.assertEqual(cm["attribute"], "sAMAccountName")
        self.assertEqual(len(cm["rules"]), 2)
        self.assertEqual(cm["rules"][0]["attribute"], "userPrincipalName")
        self.assertEqual(cm["rules"][0]["value"], "1234567890@mil")
        self.assertEqual(cm["rules"][0]["result"], "not_found")
        self.assertEqual(cm["rules"][0]["dn"], "")
        self.assertEqual(cm["rules"][1]["attribute"], "sAMAccountName")
        self.assertEqual(cm["rules"][1]["value"], "1234567890.ctr")
        self.assertEqual(cm["rules"][1]["result"], "found")
        self.assertEqual(cm["rules"][1]["dn"], user_dn)

    def test_ad_read_ok_not_matched_never_says_ad_not_read(self):
        rules = [{"attribute": "sAMAccountName", "match": "{edipi}.ctr"}]
        cfg = self._cfg_with_rules({"PORTAL_AD_CARD_MATCHES": json.dumps(rules)})
        conn = _StubLdapConn(users=[])
        cfg.ad_groups.reader.opener = lambda _o: (conn, "dc01.corp.example.mil:636", "")
        cfg.ad_groups.refresh()
        portal = sp.Portal(cfg, start_ad=False)
        doc = self._build(cfg, portal, "DOE.JANE.Q.1234567890")

        self.assertTrue(doc["ad"]["read"])
        cm = doc["ad"]["card_match"]
        self.assertEqual(cm["status"], "not_matched")
        self.assertFalse(cm["matched"])
        self.assertIn("no AD account matches", cm["reason"])
        self.assertEqual(cm["rules"][0]["value"], "1234567890.ctr")
        self.assertEqual(cm["rules"][0]["result"], "not_found")

    def test_ad_read_ok_incomplete_account_and_lookup_error_redacted(self):
        rules = [{"attribute": "sAMAccountName", "match": "{edipi}.ctr"}]
        # Case A: account found by sAMAccountName but missing userPrincipalName -> state not known (error, not 'AD not read')
        cfg = self._cfg_with_rules({"PORTAL_AD_CARD_MATCHES": json.dumps(rules)})
        user_dn = "CN=Doe Jane,OU=Users,DC=corp,DC=example,DC=mil"
        conn_inc = _StubLdapConn(users=[{
            "dn": user_dn,
            "attributes": {
                "sAMAccountName": "1234567890.ctr",
                "userAccountControl": 512,
                "objectGUID": "11111111222222223333333344444444",
            },
        }])
        cfg.ad_groups.reader.opener = lambda _o: (conn_inc, "dc01.corp.example.mil:636", "")
        cfg.ad_groups.refresh()
        portal = sp.Portal(cfg, start_ad=False)
        doc_inc = self._build(cfg, portal, "DOE.JANE.Q.1234567890")
        self.assertTrue(doc_inc["ad"]["read"])
        self.assertEqual(doc_inc["ad"]["card_match"]["status"], "error")
        self.assertIn("missing userPrincipalName", doc_inc["ad"]["card_match"]["reason"])
        self.assertEqual(doc_inc["ad"]["card_match"]["rules"][0]["result"], "error")
        self.assertEqual(doc_inc["ad"]["card_match"]["rules"][0]["dn"], user_dn)

        # Case B: LDAP search raises error mentioning DC, IP, bind user, and bind password -> error + redacted cause
        cfg2 = self._cfg_with_rules({"PORTAL_AD_CARD_MATCHES": json.dumps(rules)})
        conn_err = _StubLdapConn(
            card_exc=LookupError("operationsError on dc01.corp.example.mil:636 (192.0.2.50) for svc_bind@corp.example.mil with SECRET_BIND_PW_999")
        )
        cfg2.ad_groups.reader.opener = lambda _o: (conn_err, "dc01.corp.example.mil:636", "")
        cfg2.ad_groups.refresh()
        portal2 = sp.Portal(cfg2, start_ad=False)
        doc_err = self._build(cfg2, portal2, "DOE.JANE.Q.1234567890")
        dumped = json.dumps(doc_err)
        self.assertTrue(doc_err["ad"]["read"])
        self.assertEqual(doc_err["ad"]["card_match"]["status"], "error")
        self.assertIn("operationsError", doc_err["ad"]["card_match"]["reason"])
        self.assertEqual(doc_err["ad"]["card_match"]["rules"][0]["result"], "error")
        for forbidden in ("dc01.corp.example.mil", "192.0.2.50", "svc_bind", "SECRET_BIND_PW_999"):
            self.assertNotIn(forbidden, dumped, forbidden)

    def test_conflict_and_unreadable_card_rules_reported(self):
        # Conflict: both PORTAL_AD_CARD_MATCHES and legacy PORTAL_AD_CARD_MATCH
        cfg_c = self._cfg_with_rules({
            "PORTAL_AD_CARD_MATCHES": json.dumps([{"attribute": "sAMAccountName", "match": "{edipi}.ctr"}]),
            "PORTAL_AD_CARD_MATCH": "{edipi}@mil",
        })
        portal_c = sp.Portal(cfg_c, start_ad=False)
        doc_c = self._build(cfg_c, portal_c, "DOE.JANE.Q.1234567890")
        self.assertEqual(doc_c["identity"]["card_rules"], [])
        self.assertEqual(doc_c["identity"]["card_rules_status"], "conflict")
        self.assertIn("Conflict", doc_c["identity"]["card_rules_why"])
        self.assertEqual(doc_c["ad"]["card_match"]["status"], "error")
        self.assertIn("Conflict", doc_c["ad"]["card_match"]["reason"])

        # Unreadable: malformed JSON in PORTAL_AD_CARD_MATCHES
        cfg_u = self._cfg_with_rules({"PORTAL_AD_CARD_MATCHES": "{not-valid-json"})
        portal_u = sp.Portal(cfg_u, start_ad=False)
        doc_u = self._build(cfg_u, portal_u, "DOE.JANE.Q.1234567890")
        self.assertEqual(doc_u["identity"]["card_rules"], [])
        self.assertEqual(doc_u["identity"]["card_rules_status"], "unreadable")
        self.assertIn("Unreadable", doc_u["identity"]["card_rules_why"])
        self.assertEqual(doc_u["ad"]["card_match"]["status"], "error")

    @unittest.skipUnless(shutil.which("node"), "UI DOM tests need Node")
    def test_my_access_js_renders_rules_results_and_honest_card_match_box(self):
        with open(os.path.join(STATIC, "my-access.js"), encoding="utf-8") as fh:
            js = fh.read()
        # Strict CSP guard
        for bad in ("innerHTML", "insertAdjacentHTML", "eval("):
            self.assertNotIn(bad, js)

        # Build 4 realistic payloads: matched, not_matched (AD OK), error (AD OK), conflict
        rules = [
            {"attribute": "userPrincipalName", "match": "{edipi}@mil"},
            {"attribute": "sAMAccountName", "match": "{edipi}.ctr"},
        ]
        user_dn = "CN=Doe Jane,OU=Users,DC=corp,DC=example,DC=mil"

        cfg1 = self._cfg_with_rules({"PORTAL_AD_CARD_MATCHES": json.dumps(rules)})
        conn1 = _StubLdapConn(users=[{"dn": user_dn, "attributes": {
            "userPrincipalName": "1234567890@corp.example.mil", "sAMAccountName": "1234567890.ctr",
            "userAccountControl": 512, "objectGUID": "11111111222222223333333344444444",
        }}])
        cfg1.ad_groups.reader.opener = lambda _o: (conn1, "dc01.corp.example.mil:636", "")
        cfg1.ad_groups.refresh()
        doc_matched = self._build(cfg1, sp.Portal(cfg1, start_ad=False), "DOE.JANE.Q.1234567890")

        cfg2 = self._cfg_with_rules({"PORTAL_AD_CARD_MATCHES": json.dumps(rules)})
        cfg2.ad_groups.reader.opener = lambda _o: (_StubLdapConn(users=[]), "dc01.corp.example.mil:636", "")
        cfg2.ad_groups.refresh()
        doc_not_matched = self._build(cfg2, sp.Portal(cfg2, start_ad=False), "DOE.JANE.Q.1234567890")

        cfg3 = self._cfg_with_rules({"PORTAL_AD_CARD_MATCHES": json.dumps(rules)})
        conn3 = _StubLdapConn(card_refs=[["ldap://svc:RefSecret99@child.corp.example.mil/DC=child,DC=corp,DC=example,DC=mil"]])
        cfg3.ad_groups.reader.opener = lambda _o: (conn3, "dc01.corp.example.mil:636", "")
        cfg3.ad_groups.refresh()
        doc_error = self._build(cfg3, sp.Portal(cfg3, start_ad=False), "DOE.JANE.Q.1234567890")
        self.assertEqual(doc_error["ad"]["card_match"]["failed_base"], "DC=corp,DC=example,DC=mil")
        self.assertEqual(doc_error["ad"]["card_match"]["referrals"], ["child.corp.example.mil / DC=child,DC=corp,DC=example,DC=mil"])
        self.assertNotIn("RefSecret99", json.dumps(doc_error))
        self.assertNotIn("SECRET_BIND_PW_999", json.dumps(doc_error))

        cfg4 = self._cfg_with_rules({"PORTAL_AD_CARD_MATCHES": json.dumps(rules), "PORTAL_AD_CARD_MATCH": "{edipi}@mil"})
        doc_conflict = self._build(cfg4, sp.Portal(cfg4, start_ad=False), "DOE.JANE.Q.1234567890")

        cfg5 = self._cfg_with_rules({
            "PORTAL_AD_CARD_MATCHES": json.dumps(rules),
            "PORTAL_LDAP_USER_BASE": json.dumps(["OU=Users,DC=corp,DC=example,DC=mil", "OU=SA,DC=corp,DC=example,DC=mil"]),
            "PORTAL_LDAP_GLOBAL_CATALOG": "1",
        })
        conn5 = _StubLdapConn(users=[
            {"dn": "CN=Doe Jane,OU=Users,DC=corp,DC=example,DC=mil", "attributes": {
                "userPrincipalName": "1234567890@mil", "sAMAccountName": "jdoe",
                "userAccountControl": 512, "objectGUID": "11111111222222223333333344444444",
            }},
            {"dn": "CN=Doe Jane SA,OU=SA,DC=corp,DC=example,DC=mil", "attributes": {
                "userPrincipalName": "jdoe.sa@corp.example.mil", "sAMAccountName": "1234567890.ctr",
                "userAccountControl": 512, "objectGUID": "55555555666666667777777788888888",
            }},
        ])
        cfg5.ad_groups.reader.opener = lambda _o: (conn5, "dc01.corp.example.mil:3269", "")
        cfg5.ad_groups.refresh()
        doc_dup = self._build(cfg5, sp.Portal(cfg5, start_ad=False), "DOE.JANE.Q.1234567890")
        self.assertEqual(doc_dup["ad"]["card_match"]["status"], "error")
        self.assertTrue(doc_dup["ad"]["card_match"]["global_catalog"])
        self.assertEqual(doc_dup["ad"]["card_match"]["bases"], ["OU=Users,DC=corp,DC=example,DC=mil", "OU=SA,DC=corp,DC=example,DC=mil"])

        cfg6 = self._cfg_with_rules({
            "PORTAL_AD_CARD_MATCHES": json.dumps(rules),
            "PORTAL_LDAP_BASE": "",
            "PORTAL_LDAP_USER_BASE": json.dumps([
                "OU=Standard,OU=Accounts,DC=corp,DC=example,DC=mil",
                "OU=Admins,OU=Privileged,DC=corp,DC=example,DC=mil",
            ]),
            "PORTAL_LDAP_GROUP_BASE": "",
        })
        conn6 = _StubLdapConn(users=[{
            "dn": "CN=Doe Jane,OU=Standard,OU=Accounts,DC=corp,DC=example,DC=mil",
            "attributes": {
                "userPrincipalName": "jdoe@corp.example.mil",
                "sAMAccountName": "1234567890.ctr",
                "userAccountControl": 512,
                "objectGUID": "11111111222222223333333344444444",
            },
        }])
        cfg6.ad_groups.reader.opener = lambda _o: (conn6, "dc01.corp.example.mil:636", "")
        cfg6.ad_groups.refresh()
        doc_split = self._build(cfg6, sp.Portal(cfg6, start_ad=False), "DOE.JANE.Q.1234567890")
        self.assertEqual(doc_split["ad"]["card_match"]["status"], "matched")
        self.assertEqual(doc_split["ad"]["user_bases"], [
            "OU=Standard,OU=Accounts,DC=corp,DC=example,DC=mil",
            "OU=Admins,OU=Privileged,DC=corp,DC=example,DC=mil",
        ])
        self.assertEqual(doc_split["ad"]["group_bases"], ["DC=corp,DC=example,DC=mil"])

        cases = json.dumps([
            ("matched", doc_matched),
            ("not_matched", doc_not_matched),
            ("error", doc_error),
            ("conflict", doc_conflict),
            ("dup_gc", doc_dup),
            ("split_bases", doc_split),
        ])
        harness = """
        const assert = require("node:assert/strict");
        class Element {
          constructor(tag) {
            this.tagName = String(tag || "div").toUpperCase();
            this.children = [];
            this.attrs = {};
            this.listeners = {};
            this.className = "";
            this.style = {};
          }
          addEventListener(ev, fn) { (this.listeners[ev] ||= []).push(fn); }
          querySelector(sel) {
            const cls = sel.startsWith(".") ? sel.slice(1) : "";
            return this.findAll(e => cls && e.className.split(/\\s+/).includes(cls))[0] || null;
          }
          getAttribute(k) { return this.attrs[k] ?? null; }
          setAttribute(k, v) { this.attrs[k] = String(v); }
          get firstChild() { return this.children[0]; }
          appendChild(c) { this.children.push(c); return c; }
          removeChild(c) { this.children.splice(this.children.indexOf(c), 1); }
          findAll(pred, out = []) {
            if (pred(this)) out.push(this);
            for (const c of this.children) if (c instanceof Element) c.findAll(pred, out);
            return out;
          }
          get textContent() { return this.children.map(c => c instanceof Element ? c.textContent : String(c)).join(" "); }
          set textContent(v) { this.children = [String(v)]; }
        }
        const CASES = """ + cases + """;
        const SRC_JS = """ + json.dumps(js) + """;
        const flush = () => new Promise(r => setImmediate(r));
        (async () => {
          for (const [name, doc] of CASES) {
            const root = new Element("div");
            root.setAttribute("data-src", "/portal/api/access");
            const document = {
              createElement: tag => new Element(tag),
              createTextNode: s => String(s),
              addEventListener() {},
              getElementById: id => id === "my-access" ? root : null,
            };
            const fetch = () => Promise.resolve({ok: true, status: 200, json: async () => doc});
            const fn = new Function("document", "fetch", "setInterval", "navigator", SRC_JS);
            fn(document, fetch, () => 1, {});
            await flush();
            await flush();
            const txt = root.textContent;
            const idCells = root.findAll(e => e.className === "ma-id-cell");
            assert.equal(idCells.length, 3, name);
            const cardBox = idCells[1].textContent;
            if (name === "matched") {
              assert.match(cardBox, /Matched AD account/);
              assert.doesNotMatch(cardBox, /AD not read/);
              assert.doesNotMatch(cardBox, /None configured/);
              assert.match(cardBox, /sAMAccountName = \\{edipi\\}\\.ctr/);
              assert.match(txt, /userPrincipalName = 1234567890@mil/);
              assert.match(txt, /sAMAccountName = 1234567890\\.ctr/);
              assert.match(txt, /CN=Doe Jane,OU=Users,DC=corp,DC=example,DC=mil/);
            } else if (name === "not_matched") {
              assert.match(cardBox, /Not matched/);
              assert.match(cardBox, /no AD account matches this card/);
              assert.doesNotMatch(cardBox, /AD not read/);
              assert.match(txt, /sAMAccountName = 1234567890\\.ctr/);
              assert.match(txt, /Not found/);
            } else if (name === "error") {
              assert.match(cardBox, /Not matched/);
              assert.match(cardBox, /reference it does not follow/);
              assert.match(cardBox, /child\\.corp\\.example\\.mil \\/ DC=child,DC=corp,DC=example,DC=mil/);
              assert.match(cardBox, /User base: DC=corp,DC=example,DC=mil/);
              assert.match(cardBox, /Group base: DC=corp,DC=example,DC=mil/);
              assert.match(cardBox, /Rules: /);
              assert.doesNotMatch(cardBox, /AD not read/);
              assert.doesNotMatch(txt, /RefSecret99/);
              assert.match(txt, /Error/);
            } else if (name === "conflict") {
              assert.match(cardBox, /Conflict/);
              assert.match(txt, /Conflict/);
            } else if (name === "dup_gc") {
              assert.match(cardBox, /more than one AD account/);
              assert.match(cardBox, /OU=Users,DC=corp,DC=example,DC=mil/);
              assert.match(cardBox, /OU=SA,DC=corp,DC=example,DC=mil/);
              assert.match(cardBox, /Global Catalog/);
            } else if (name === "split_bases") {
              assert.match(cardBox, /Matched AD account/);
              assert.match(cardBox, /User base: OU=Standard,OU=Accounts,DC=corp,DC=example,DC=mil; OU=Admins,OU=Privileged,DC=corp,DC=example,DC=mil/);
              assert.match(cardBox, /Group base: DC=corp,DC=example,DC=mil/);
              assert.match(txt, /Configured AD groups.*base: DC=corp,DC=example,DC=mil/);
            }
          }
        })();
        """
        subprocess.run(["node", "-"], text=True, timeout=15, check=True, input=harness)


if __name__ == "__main__":
    unittest.main(verbosity=1)
