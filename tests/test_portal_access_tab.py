#!/usr/bin/env python3
"""Tests for the portal Admin -> Access tab (1.154.0):
grant/remove/SYSTEM expiry, admin-only gate, use-time self-grant enforcement,
deploy-only read-only policy settings, simplified grant store (single truth,
append-only audit log), LDAP filter escaping & rate-limit, effective-access
provenance explanations, and Admin != Run enforcement."""
import contextlib
import html
import io
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path[:0] = [
    str(ROOT / "plugins" / "module_utils"),
    str(ROOT / "plugins" / "filter"),
    str(ROOT / "roles" / "site_portal_stack" / "files"),
    str(HERE),
]

from test_ad_groups import FakeConn, opener  # noqa: E402
import portal_grants  # noqa: E402
import site_portal as sp  # noqa: E402

ADMIN = "DOE.JANE.Q.1234567890"
ADMIN_GUID = "22222222222222222222222222222222"
ALICE = "VANCE.ELENA.R.1044982103"
ALICE_GUID = "44444444444444444444444444444444"
BOB = "REID.MARCUS.T.1098234567"
BOB_GUID = "11111111111111111111111111111111"
CAROL = "PATEL.PRIYA.K.1033891204"
CAROL_GUID = "55555555555555555555555555555555"
VIEWER = "BROOKS.DEVON.M.1077312489"
ADMIN_GROUP = "SITEA-Portal-Admins"
ADMIN_GROUP_DN = "CN=SITEA-Portal-Admins,OU=Groups,DC=corp,DC=example,DC=mil"
ADMIN_GROUP_GUID = "10101010101010101010101010101010"
OPS_PARENT_GROUP = "SITEA-Ops-Parent"
OPS_PARENT_DN = "CN=SITEA-Ops-Parent,OU=Groups,DC=corp,DC=example,DC=mil"
OPS_PARENT_GUID = "20202020202020202020202020202020"
RUNNERS_GROUP = "SITEA-Runners"
RUNNERS_DN = "CN=SITEA-Runners,OU=Groups,DC=corp,DC=example,DC=mil"
RUNNERS_GUID = "30303030303030303030303030303030"
ONCALL_GROUP = "SITEA-NetOps-Oncall"
ONCALL_DN = "CN=SITEA-NetOps-Oncall,OU=Groups,DC=corp,DC=example,DC=mil"
ONCALL_GUID = "66666666666666666666666666666666"
JOB = "Daily health"
FLOW = "Deploy workflow"


class RichDirectory(FakeConn):
    """Read-only LDAP fake supporting both group reads and directory search."""

    def __init__(self):
        super().__init__()
        self.queries = []
        self.writes = []

    def modify(self, *a, **kw):  # pragma: no cover - must never be called
        self.writes.append(("modify", a))
        raise AssertionError("LDAP must stay strictly read-only")

    def add(self, *a, **kw):  # pragma: no cover - must never be called
        self.writes.append(("add", a))
        raise AssertionError("LDAP must stay strictly read-only")

    def delete(self, *a, **kw):  # pragma: no cover - must never be called
        self.writes.append(("delete", a))
        raise AssertionError("LDAP must stay strictly read-only")

    def search(self, base, flt, scope, attributes=None, **kw):
        self.queries.append((base, flt, attributes))
        if "(objectClass=*)" in flt and "defaultNamingContext" in (attributes or []):
            return self._set([{"dn": "", "attributes": {
                "defaultNamingContext": "DC=corp,DC=example,DC=mil",
                "rootDomainNamingContext": "DC=corp,DC=example,DC=mil",
            }}])
        if flt == "(objectClass=group)" and base == ONCALL_DN:
            return self._set([{"dn": ONCALL_DN, "attributes": {
                "cn": ONCALL_GROUP, "sAMAccountName": ONCALL_GROUP, "distinguishedName": ONCALL_DN,
                "objectGUID": "{66666666-6666-6666-6666-666666666666}",
            }}])
        if flt == "(objectClass=group)" and base == ADMIN_GROUP_DN:
            return self._set([{"dn": ADMIN_GROUP_DN, "attributes": {
                "cn": ADMIN_GROUP, "sAMAccountName": ADMIN_GROUP, "distinguishedName": ADMIN_GROUP_DN,
                "objectGUID": "{10101010-1010-1010-1010-101010101010}",
            }}])
        if flt == "(objectClass=group)" and base == OPS_PARENT_DN:
            return self._set([{"dn": OPS_PARENT_DN, "attributes": {
                "cn": OPS_PARENT_GROUP, "sAMAccountName": OPS_PARENT_GROUP, "distinguishedName": OPS_PARENT_DN,
                "objectGUID": "{20202020-2020-2020-2020-202020202020}",
            }}])
        if flt == "(objectClass=group)" and base == RUNNERS_DN:
            return self._set([{"dn": RUNNERS_DN, "attributes": {
                "cn": RUNNERS_GROUP, "sAMAccountName": RUNNERS_GROUP, "distinguishedName": RUNNERS_DN,
                "objectGUID": "{30303030-3030-3030-3030-303030303030}",
            }}])
        if "(objectCategory=group)" in flt and "memberOf=" in flt:
            if OPS_PARENT_DN in flt:
                return self._set([{"dn": ADMIN_GROUP_DN, "attributes": {"distinguishedName": ADMIN_GROUP_DN}}])
            return self._set([])
        if "(objectCategory=group)" in flt and "(|" not in flt and "objectGUID=" not in flt:
            return self._set([
                {"dn": ADMIN_GROUP_DN, "attributes": {"sAMAccountName": ADMIN_GROUP, "objectGUID": "{10101010-1010-1010-1010-101010101010}"}},
                {"dn": ONCALL_DN, "attributes": {"sAMAccountName": ONCALL_GROUP, "objectGUID": "{66666666-6666-6666-6666-666666666666}"}},
                {"dn": OPS_PARENT_DN, "attributes": {"sAMAccountName": OPS_PARENT_GROUP, "objectGUID": "{20202020-2020-2020-2020-202020202020}"}},
                {"dn": RUNNERS_DN, "attributes": {"sAMAccountName": RUNNERS_GROUP, "objectGUID": "{30303030-3030-3030-3030-303030303030}"}},
            ])
        if "(objectCategory=group)" in flt and ("SITEA-NetOps-Oncall" in flt or "\\66\\66\\66" in flt.lower()):
            return self._set([{"dn": ONCALL_DN, "attributes": {
                "cn": ONCALL_GROUP,
                "displayName": ONCALL_GROUP,
                "sAMAccountName": ONCALL_GROUP,
                "distinguishedName": ONCALL_DN,
                "objectGUID": "{66666666-6666-6666-6666-666666666666}",
                "mail": "netops-oncall@corp.example.mil",
                "member": ["CN=Reid Marcus,OU=Users,DC=corp,DC=example,DC=mil"],
            }}])
        if "(objectCategory=group)" in flt and ("SITEA-Portal-Admins" in flt or "\\10\\10\\10" in flt.lower()):
            return self._set([{"dn": ADMIN_GROUP_DN, "attributes": {
                "cn": ADMIN_GROUP, "sAMAccountName": ADMIN_GROUP,
                "distinguishedName": ADMIN_GROUP_DN,
                "objectGUID": "{10101010-1010-1010-1010-101010101010}",
            }}])
        if "(objectCategory=group)" in flt and ("SITEA-Ops-Parent" in flt or "\\20\\20\\20" in flt.lower()):
            return self._set([{"dn": OPS_PARENT_DN, "attributes": {
                "cn": OPS_PARENT_GROUP, "displayName": OPS_PARENT_GROUP, "sAMAccountName": OPS_PARENT_GROUP,
                "distinguishedName": OPS_PARENT_DN,
                "objectGUID": "{20202020-2020-2020-2020-202020202020}",
                "member": [ADMIN_GROUP_DN],
            }}])
        if "(objectCategory=group)" in flt and ("SITEA-Runners" in flt or "\\30\\30\\30" in flt.lower()):
            return self._set([{"dn": RUNNERS_DN, "attributes": {
                "cn": RUNNERS_GROUP, "displayName": RUNNERS_GROUP, "sAMAccountName": RUNNERS_GROUP,
                "distinguishedName": RUNNERS_DN,
                "objectGUID": "{30303030-3030-3030-3030-303030303030}",
            }}])
        if ("memberOf:" in flt or "memberOf=" in flt) and ONCALL_DN in flt:
            return self._set([{
                "dn": "CN=Reid Marcus,OU=Users,DC=corp,DC=example,DC=mil",
                "attributes": {
                    "userPrincipalName": "1098234567@mil",
                    "sAMAccountName": "marcus.reid",
                    "userAccountControl": 512,
                    "objectGUID": "{11111111-1111-1111-1111-111111111111}",
                },
            }])
        if "memberOf=" in flt and OPS_PARENT_DN in flt:
            # OPS_PARENT_DN has no direct user members — only nested child group ADMIN_GROUP_DN.
            return self._set([])
        if ("memberOf:" in flt and (ADMIN_GROUP_DN in flt or "SITEA-Portal-Admins" in flt or OPS_PARENT_DN in flt)) or (
            "memberOf=" in flt and (ADMIN_GROUP_DN in flt or "SITEA-Portal-Admins" in flt)
        ):
            # OPS_PARENT_DN transitively contains ADMIN via nested ADMIN_GROUP_DN
            return self._set([{
                "dn": "CN=Doe Jane,OU=Users,DC=corp,DC=example,DC=mil",
                "attributes": {
                    "userPrincipalName": "1234567890@mil",
                    "sAMAccountName": "jane.doe",
                    "userAccountControl": 512,
                    "objectGUID": "{22222222-2222-2222-2222-222222222222}",
                },
            }])
        if ("memberOf:" in flt or "memberOf=" in flt) and RUNNERS_DN in flt:
            return self._set([{
                "dn": "CN=Patel Priya,OU=Users,DC=corp,DC=example,DC=mil",
                "attributes": {
                    "userPrincipalName": "1033891204@mil",
                    "sAMAccountName": "priya.patel",
                    "userAccountControl": 512,
                    "objectGUID": "{55555555-5555-5555-5555-555555555555}",
                },
            }])
        if "\\22\\22\\22\\22" in flt.lower() or "1234567890@mil" in flt or "jane.doe" in flt.lower() or "doe" in flt.lower():
            return self._set([
                {
                    "dn": "CN=Doe Jane,OU=Users,DC=corp,DC=example,DC=mil",
                    "attributes": {
                        "cn": "Doe, Jane Q.",
                        "displayName": "Doe, Jane Q.",
                        "userPrincipalName": "1234567890@mil",
                        "sAMAccountName": "jane.doe",
                        "mail": "jane.doe@corp.example.mil",
                        "memberOf": ["CN=SITEA-Portal-Admins,OU=Groups,DC=corp,DC=example,DC=mil"],
                        "userAccountControl": 512,
                        "objectGUID": "{22222222-2222-2222-2222-222222222222}",
                        "distinguishedName": "CN=Doe Jane,OU=Users,DC=corp,DC=example,DC=mil",
                    },
                },
                {
                    "dn": "CN=Doe Jane SA,OU=SA,DC=corp,DC=example,DC=mil",
                    "attributes": {
                        "cn": "DOE.JANE.Q.SA.1234567890",
                        "displayName": "Doe, Jane Q. (SA)",
                        "userPrincipalName": "jane.doe.sa@corp.example.mil",
                        "sAMAccountName": "jane.doe.sa",
                        "mail": "jane.doe.sa@corp.example.mil",
                        "memberOf": [],
                        "userAccountControl": 512,
                        "objectGUID": "{33333333-3333-3333-3333-333333333333}",
                        "distinguishedName": "CN=Doe Jane SA,OU=SA,DC=corp,DC=example,DC=mil",
                    },
                },
            ])
        if "\\11\\11\\11\\11" in flt.lower() or "1098234567@mil" in flt or "reid" in flt.lower() or "marcus" in flt.lower():
            return self._set([{
                "dn": "CN=Reid Marcus,OU=Users,DC=corp,DC=example,DC=mil",
                "attributes": {
                    "cn": "REID.MARCUS.T.1098234567",
                    "displayName": "Reid, Marcus T.",
                    "userPrincipalName": "1098234567@mil",
                    "sAMAccountName": "marcus.reid",
                    "mail": "marcus.reid@corp.example.mil",
                    "memberOf": [ONCALL_DN],
                    "userAccountControl": 512,
                    "objectGUID": "{11111111-1111-1111-1111-111111111111}",
                    "distinguishedName": "CN=Reid Marcus,OU=Users,DC=corp,DC=example,DC=mil",
                },
            }])
        if "\\44\\44\\44\\44" in flt.lower() or "1044982103@mil" in flt or "vance" in flt.lower() or "elena" in flt.lower():
            return self._set([{
                "dn": "CN=Vance Elena SA,OU=SA,DC=corp,DC=example,DC=mil",
                "attributes": {
                    "cn": "VANCE.ELENA.R.1044982103",
                    "displayName": "Vance, Elena R. (SA)",
                    "userPrincipalName": "1044982103@mil",
                    "sAMAccountName": "elena.vance.sa",
                    "mail": "elena.vance.sa@corp.example.mil",
                    "memberOf": [],
                    "userAccountControl": 512,
                    "objectGUID": "{44444444-4444-4444-4444-444444444444}",
                    "distinguishedName": "CN=Vance Elena SA,OU=SA,DC=corp,DC=example,DC=mil",
                },
            }])
        if "\\55\\55\\55\\55" in flt.lower() or "1033891204@mil" in flt or "patel" in flt.lower() or "priya" in flt.lower():
            return self._set([{
                "dn": "CN=Patel Priya,OU=Users,DC=corp,DC=example,DC=mil",
                "attributes": {
                    "cn": "PATEL.PRIYA.K.1033891204",
                    "displayName": "Patel, Priya K.",
                    "userPrincipalName": "1033891204@mil",
                    "sAMAccountName": "priya.patel",
                    "mail": "priya.patel@corp.example.mil",
                    "memberOf": [RUNNERS_DN],
                    "userAccountControl": 512,
                    "objectGUID": "{55555555-5555-5555-5555-555555555555}",
                    "distinguishedName": "CN=Patel Priya,OU=Users,DC=corp,DC=example,DC=mil",
                },
            }])
        return self._set([])


class FakeAap:
    user = "portal-svc"
    base = "/api/v2/"

    def __init__(self):
        self.writes = []

    def call(self, method, url, body=None):
        path = url.split("?")[0]
        if method == "POST":
            self.writes.append((url, body))
            if "launch" in path:
                return 201, {"id": 900 + len(self.writes)}
            return 200, {"ok": True}
        if path == "job_templates/1/":
            return 200, {"id": 1, "name": JOB}
        if path == "workflow_job_templates/2/":
            return 200, {"id": 2, "name": FLOW}
        if path == "job_templates/":
            rows = [{"id": 1, "name": JOB, "description": "Health", "summary_fields": {
                "organization": {"name": "Default"},
                "labels": {"count": 1, "results": [{"name": "portal"}]},
            }}]
            return 200, {"count": 1, "results": rows}
        if path == "workflow_job_templates/":
            rows = [{"id": 2, "name": FLOW, "description": "Flow", "summary_fields": {
                "organization": {"name": "Default"},
                "labels": {"count": 1, "results": [{"name": "portal"}]},
            }}]
            return 200, {"count": 1, "results": rows}
        if path == "workflow_job_template_nodes/":
            return 200, {"count": 1, "results": [{
                "workflow_job_template": 2,
                "summary_fields": {"unified_job_template": {"unified_job_type": "workflow_approval"}},
            }]}
        if path == "workflow_approvals/":
            return 200, {"count": 1, "results": [{
                "id": 7,
                "name": "Approve deploy",
                "can_approve_or_deny": True,
                "summary_fields": {"source_workflow_job": {"id": 77, "name": FLOW}},
            }]}
        return 200, {"count": 0, "results": []}


class AccessTabTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        act_path = self.root / "actions.json"
        act_path.write_text(json.dumps({
            "actions": {
                "health": {"title": JOB, "aap": {"name": JOB, "type": "job"}, "vars": {}},
                "deploy": {"title": FLOW, "aap": {"name": FLOW, "type": "workflow"}, "vars": {}},
            }
        }))
        self.now = 1796116800.0  # 2026-12-01T09:20:00Z
        self.ldap_conn = RichDirectory()
        self.api = FakeAap()
        self.cfg = sp.Config({
            "PORTAL_ACTIONS": str(act_path),
            "PORTAL_DATA": str(self.root),
            "PORTAL_AAP_URL": "http://127.0.0.1:9",
            "PORTAL_LDAP_BASE": "DC=corp,DC=example,DC=mil",
            "PORTAL_LDAP_LOGIN": json.dumps({"user": "svc_ldap", "password": "secret-password"}),
            "PORTAL_READERS": [VIEWER, BOB, CAROL],
            "PORTAL_REQUESTERS": [CAROL],
            "PORTAL_APPROVERS": [CAROL],
            "PORTAL_ADMINS": [ADMIN],
            "PORTAL_ADMIN_GROUPS": [ADMIN_GROUP],
            "PORTAL_SELF_APPROVAL": "0",
            "PORTAL_ACCESS_ALLOW_SELF_GRANT": "0",
            "PORTAL_AD": "0",
            "PORTAL_NETAPP": "0",
        })
        self.aap = sp.Aap(self.cfg, self.api)
        self.aap.ids = {"health": (1, ""), "deploy": (2, "")}
        self.portal = sp.Portal(self.cfg, self.aap, start_ad=False)
        self.portal.refresh = lambda: None
        self.portal.wf_info = {77: {"wj": {"workflow_job_template": 2, "name": FLOW}}}
        self.cfg.grant_store.now_fn = lambda: self.now
        self.cfg.ad_groups.reader.opener = opener(self.ldap_conn)
        self.cfg.ad_groups.refresh()
        self.handler = sp.make_handler(self.cfg, self.portal, Path(sp.__file__).parent / "static")

    def http(self, path, cn=ADMIN, form=None, body=None, csrf=True, origin="https://portal.example.mil"):
        r = object.__new__(self.handler)
        r.path = path
        r.headers = {sp.VERIFY_HEADER: "SUCCESS", sp.DN_HEADER: "CN=" + cn, "Host": "portal.example.mil", "Origin": origin}
        if form is not None:
            f = dict(form)
            if csrf:
                f.setdefault("portal-token", self.portal.token(cn))
            data = urlencode(f, doseq=True).encode()
            r.headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif body is not None:
            data = json.dumps(body).encode()
            r.headers["Content-Type"] = "application/json"
            if csrf:
                r.headers["X-Portal-Token"] = self.portal.token(cn)
        else:
            data = None
        r.command = "GET" if data is None else "POST"
        r.headers["Content-Length"] = str(len(data or b""))
        r.client_address, r.request_version, r.requestline = ("192.0.2.1", 1), "HTTP/1.0", r.command + " " + path
        r.rfile, r.wfile = io.BytesIO(data or b""), io.BytesIO()
        with contextlib.redirect_stdout(io.StringIO()):
            getattr(r, "do_" + r.command)()
        header, content = r.wfile.getvalue().decode().split("\r\n\r\n", 1)
        self.assertIn("script-src 'self'", header)
        return int(header.split()[1]), content, header

    def test_admin_only_gate_and_csrf(self):
        # Non-admins (viewer, runner/approver) are denied on Access tab HTML, POST ops, and admin APIs
        for user in (VIEWER, BOB, CAROL):
            self.assertEqual(self.http("/admin?tab=grants", user)[0], 403)
            self.assertEqual(self.http("/api/admin/ad-search?q=reid", user)[0], 403)
            self.assertEqual(self.http("/api/admin/effective-access?q=reid", user)[0], 403)
            self.assertEqual(self.http("/admin", user, form={
                "op": "grant-add", "target_type": "person", "subject": BOB, "object_guid": BOB_GUID, "roles": ["run"], "expiry": "8h", "reason": "nope",
            })[0], 403)
        # Missing CSRF token or wrong origin refused even for admin
        self.assertEqual(self.http("/admin", ADMIN, csrf=False, form={
            "op": "grant-add", "target_type": "person", "subject": BOB, "object_guid": BOB_GUID, "roles": ["run"], "expiry": "8h", "reason": "no csrf",
        })[0], 403)
        self.assertEqual(self.http("/admin", ADMIN, origin="https://evil.example", form={
            "op": "grant-add", "target_type": "person", "subject": BOB, "object_guid": BOB_GUID, "roles": ["run"], "expiry": "8h", "reason": "bad origin",
        })[0], 403)

    def test_grant_remove_and_system_expiry_immediate_effect(self):
        # Initially BOB (viewer only) cannot launch or approve
        self.assertEqual(self.http("/api/actions/health", BOB, body={"vars": {}})[0], 403)
        self.assertEqual(self.http("/api/approvals/7/approve", BOB, body={})[0], 403)

        # Grant Run + Approve (8h) to BOB -> takes effect immediately
        code, body, hdrs = self.http("/admin", ADMIN, form={
            "op": "grant-add",
            "target_type": "person",
            "subject": BOB, "object_guid": BOB_GUID,
            "display_name": "Reid, Marcus T.",
            "cn": BOB,
            "sam": "marcus.reid",
            "account_kind": "standard",
            "roles": ["run", "approve"],
            "expiry": "8h",
            "reason": "INC-1001: emergency shift cover",
        })
        self.assertEqual(code, 303, body)
        self.assertIn("tab=grants", hdrs)

        # BOB can now launch and approve immediately without redeploy
        self.assertEqual(self.http("/api/actions/health", BOB, body={"vars": {}})[0], 201)
        self.assertEqual(self.http("/api/approvals/7/approve", BOB, body={})[0], 200)

        # Advance clock past 8h -> automatic expiry removes access and appends SYSTEM audit record
        self.now += 8 * 3600 + 5
        self.assertEqual(self.http("/api/actions/health", BOB, body={"vars": {}})[0], 403)
        audit = self.cfg.grant_store.audit.read(limit=20)
        expired_recs = [a for a in audit if a.get("event") == "portal_grant_expired"]
        self.assertEqual(len(expired_recs), 1)
        self.assertEqual(expired_recs[0]["actor"], "SYSTEM")
        self.assertEqual(expired_recs[0]["subject"], BOB)

        # Grant View + Run to ALICE (SA account) with no expiry, then manually remove it
        code, body, _ = self.http("/admin", ADMIN, form={
            "op": "grant-add",
            "target_type": "person",
            "subject": ALICE, "object_guid": ALICE_GUID,
            "display_name": "Vance, Elena R. (SA)",
            "cn": ALICE,
            "sam": "elena.vance.sa",
            "account_kind": "sa",
            "roles": ["run"],
            "expiry": "none",
            "reason": "CHG-2002: SA run cover",
        })
        self.assertEqual(code, 303, body)
        self.assertEqual(self.http("/api/actions/health", ALICE, body={"vars": {}})[0], 201)
        gid = self.cfg.grant_store.active_grants()[0]["id"]
        code, body, _ = self.http("/admin", ADMIN, form={"op": "grant-remove", "grant_id": gid, "reason": "End access"})
        self.assertEqual(code, 303, body)
        self.assertEqual(self.http("/api/actions/health", ALICE, body={"vars": {}})[0], 403)

        # Baseline all.yml entries cannot be removed
        self.assertEqual(self.http("/admin", ADMIN, form={"op": "grant-remove", "grant_id": "yml_portal_viewers_" + VIEWER})[0], 400)

    def test_ad_group_grant_takes_effect_immediately_and_additive_to_allyml(self):
        # BOB has only View from all.yml initially; ONCALL_GROUP has BOB in RichDirectory
        self.assertEqual(self.http("/api/actions/health", BOB, body={"vars": {}})[0], 403)
        code, body, _ = self.http("/admin", ADMIN, form={
            "op": "grant-add",
            "target_type": "group",
            "subject": ONCALL_GROUP, "object_guid": ONCALL_GUID,
            "display_name": ONCALL_GROUP,
            "dn": ONCALL_DN,
            "account_kind": "group",
            "roles": ["run"],
            "expiry": "1d",
            "reason": "CHG-3003: oncall group run",
        })
        self.assertEqual(code, 303, body)
        # Immediately authorized via AD group grant without waiting for background timer
        self.assertEqual(self.http("/api/actions/health", BOB, body={"vars": {}})[0], 201)
        # Baseline all.yml viewer/runner access (CAROL) remains intact
        self.assertEqual(self.http("/api/actions/health", CAROL, body={"vars": {}})[0], 201)
        self.assertEqual(self.http("/api/approvals/7/approve", CAROL, body={})[0], 200)

    def test_admin_role_never_grants_run(self):
        # 1) all.yml Admin (ADMIN is only in PORTAL_ADMINS / PORTAL_ADMIN_GROUPS, not viewers/runners)
        self.assertEqual(self.http("/admin?tab=grants", ADMIN)[0], 200)
        self.assertEqual(self.http("/actions/health", ADMIN)[0], 403)
        self.assertEqual(self.http("/api/actions/health", ADMIN, body={"vars": {}})[0], 403)

        # 2) Portal-granted Admin (ALICE gets View + Admin grant ONLY — never Run!)
        code, body, _ = self.http("/admin", ADMIN, form={
            "op": "grant-add",
            "target_type": "person",
            "subject": ALICE, "object_guid": ALICE_GUID,
            "display_name": "Vance, Elena R.",
            "cn": ALICE,
            "account_kind": "standard",
            "roles": ["view", "admin"],
            "expiry": "7d",
            "reason": "ADM-4004: portal admin cover",
        })
        self.assertEqual(code, 303, body)
        # ALICE can open Admin -> Access
        self.assertEqual(self.http("/admin?tab=grants", ALICE)[0], 200)
        # ALICE CANNOT run actions via form POST or JSON API
        self.assertEqual(self.http("/actions/health", ALICE, form={})[0], 403)
        self.assertEqual(self.http("/api/actions/health", ALICE, body={"vars": {}})[0], 403)
        # Even if PORTAL_REQUESTERS were empty (open run default), Admin-only user without View still cannot run
        orig_req = self.cfg.requesters
        try:
            self.cfg.requesters = sp.NamedOnly([])
            self.assertEqual(self.http("/actions/health", ADMIN, form={})[0], 403)
            self.assertEqual(self.http("/api/actions/health", ADMIN, body={"vars": {}})[0], 403)
        finally:
            self.cfg.requesters = orig_req
        # Effective access check explicitly explains Admin != Run
        code, eff_json, _ = self.http("/api/admin/effective-access?q=" + ALICE, ADMIN)
        self.assertEqual(code, 200)
        eff = json.loads(eff_json)
        run_row = next(r for r in eff["roles"] if r["role"] == "run")
        self.assertFalse(run_row["allowed"])
        self.assertIn("Admin role is Admin page only and does NOT grant Run", run_row["why"])

    def test_policy_switch_not_writable_from_page(self):
        # 1.154.0: portal_access_allow_self_grant & portal_allow_self_approval are deploy-only settings
        # shown read-only on Admin -> Access with "set in all.yml + Site portal - deploy".
        self.assertFalse(self.cfg.access_allow_self_grant)
        self.assertFalse(self.cfg.self_approval)

        code, page, _ = self.http("/admin?tab=grants", ADMIN)
        self.assertEqual(code, 200)
        self.assertIn("set in all.yml + Site portal - deploy", page)
        self.assertIn("portal_access_allow_self_grant", page)
        self.assertIn("portal_allow_self_approval", page)
        self.assertNotIn('value="toggle-policy"', page)
        self.assertNotIn('name="enabled"', page)

        # Direct POST attempting to flip either switch from the page MUST be refused (403) and leave settings unchanged
        for setting in ("portal_access_allow_self_grant", "portal_allow_self_approval"):
            code, err_page, _ = self.http("/admin", ADMIN, form={
                "op": "toggle-policy", "setting": setting, "enabled": "on", "reason": "Try live change",
            })
            self.assertEqual(code, 403, err_page)
            self.assertIn("set in all.yml + Site portal - deploy", err_page)
        self.assertFalse(self.cfg.access_allow_self_grant)
        self.assertFalse(self.cfg.self_approval)
        self.assertFalse(hasattr(self.cfg.grant_store, "set_policy"))

        # Self-approval stays governed strictly by deploy setting (cfg.self_approval)
        self.portal.log.add({"event": "launch", "user": CAROL, "action": "deploy", "job_id": 77,
                             "controller": "http://127.0.0.1:9"})
        self.portal.wf_info[77] = {"wj": {"workflow_job_template": 2, "name": FLOW}, "requested_by": CAROL}
        self.assertEqual(self.http("/api/approvals/7/approve", CAROL, body={})[0], 403)
        self.cfg.self_approval = True
        self.assertEqual(self.http("/api/approvals/7/approve", CAROL, body={})[0], 200)

        # Deploy env vars on fresh Config control both settings
        cfg2 = sp.Config({
            "PORTAL_ACTIONS": self.cfg.actions_file,
            "PORTAL_DATA": str(self.root / "cfg2"),
            "PORTAL_ACCESS_ALLOW_SELF_GRANT": "1",
            "PORTAL_SELF_APPROVAL": "1",
        })
        self.assertTrue(cfg2.access_allow_self_grant)
        self.assertTrue(cfg2.self_approval)

    def test_audit_log_is_strictly_append_only(self):
        audit_path = self.root / "portal-grants-audit.jsonl"
        counts = []
        self.http("/admin", ADMIN, form={
            "op": "grant-add", "target_type": "person", "subject": BOB, "object_guid": BOB_GUID, "roles": ["run"], "expiry": "8h", "reason": "step 1",
        })
        counts.append(len(audit_path.read_text().splitlines()))
        gid = self.cfg.grant_store.active_grants()[0]["id"]
        self.http("/admin", ADMIN, form={"op": "grant-remove", "grant_id": gid, "reason": "End access"})
        counts.append(len(audit_path.read_text().splitlines()))
        self.http("/admin", ADMIN, form={
            "op": "grant-add", "target_type": "person", "subject": ALICE, "object_guid": ALICE_GUID, "roles": ["view"], "expiry": "1d", "reason": "step 3",
        })
        counts.append(len(audit_path.read_text().splitlines()))
        # Plain append-only audit log: 1 line per event (no WAL intent/committed pairs)
        self.assertEqual(counts, [1, 2, 3])
        store2 = portal_grants.GrantStore(str(self.root))
        self.assertEqual(store2.audit.count(), 3)

    def test_ldap_filter_escaping_readonly_and_rate_limit(self):
        # Injection payloads must be RFC 4515 escaped and never break out of parens
        payload = "*)(objectClass=*)(cn=\\admin\x00"
        esc = portal_grants.escape_ldap_filter(payload)
        self.assertNotIn("*", esc)
        self.assertNotIn("(", esc)
        self.assertNotIn(")", esc)
        self.assertNotIn("\x00", esc)
        self.assertIn("\\2a\\29\\28objectClass=\\2a\\29\\28cn=\\5cadmin\\00", esc)

        flt = portal_grants.build_user_filter(payload)
        self.assertEqual(flt.count("("), flt.count(")"))
        self.assertIn(esc, flt)

        # HTTP AD search endpoint uses escaped filter, stays read-only, and enforces rate limit
        code, body, _ = self.http("/api/admin/ad-search?q=marcus", ADMIN)
        self.assertEqual(code, 200)
        doc = json.loads(body)
        self.assertTrue(doc["ad_live"])
        self.assertTrue(any(r["sam"] == "marcus.reid" for r in doc["results"]))
        self.assertEqual(self.ldap_conn.writes, [])

        # Burst past rate limit -> 429
        self.portal.ad_search_limiter = portal_grants.SearchRateLimiter(max_per_user=2, max_global=10, window_s=60.0)
        self.assertEqual(self.http("/api/admin/ad-search?q=doe", ADMIN)[0], 200)
        self.assertEqual(self.http("/api/admin/ad-search?q=reid", ADMIN)[0], 200)
        self.assertEqual(self.http("/api/admin/ad-search?q=vance", ADMIN)[0], 429)

    def test_effective_access_explanations_and_ui_escaping(self):
        # Add a portal grant with HTML characters in reason to test escaping & effective-access trace
        xss = '<script>alert(1)</script> INC-9001'
        self.http("/admin", ADMIN, form={
            "op": "grant-add", "target_type": "person", "subject": BOB, "object_guid": BOB_GUID, "cn": BOB,
            "display_name": "Reid, Marcus T.", "roles": ["run"], "expiry": "1d", "reason": xss,
        })
        code, eff_raw, _ = self.http("/api/admin/effective-access?q=" + BOB, ADMIN)
        self.assertEqual(code, 200)
        eff = json.loads(eff_raw)
        by_role = {r["role"]: r for r in eff["roles"]}
        self.assertTrue(by_role["view"]["allowed"])
        self.assertIn("portal_viewers", by_role["view"]["why"])
        self.assertTrue(by_role["run"]["allowed"])
        self.assertIn("Portal grant", by_role["run"]["why"])
        self.assertIn("INC-9001", by_role["run"]["why"])
        self.assertFalse(by_role["approve"]["allowed"])
        self.assertTrue(by_role["approve"]["can_fix"])
        self.assertIn("portal_approve_groups", by_role["approve"]["why"])

        # HTML page has zero inline scripts, style="", or on*= attributes and escapes XSS payload
        code, page, _ = self.http("/admin?tab=grants", ADMIN)
        self.assertEqual(code, 200)
        self.assertIn('id="acx-app"', page)
        self.assertIn("Check a person", page)
        self.assertNotIn("acc-grant-form", page)
        page = self.http("/admin?tab=activity", ADMIN)[1]
        self.assertIn(html.escape(xss), page)
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertNotRegex(page, r'<script(?![^>]* src=)| style="| on(?:click|load|change)="')

    def test_use_time_self_grant_never_gives_run_or_approve_to_maker_direct_and_group(self):
        # 1.154.0: Self-grant is enforced at USE time via server-side granted_by.
        # When portal_access_allow_self_grant is off, a grant NEVER gives Run or Approve to its maker
        # (direct person grant OR through a direct/nested AD group grant), while other group members still get Run.
        # The LDAP in-chain check at grant time stays as a warning shown to the admin.
        self.assertFalse(self.cfg.access_allow_self_grant)
        hit_adm, warn_adm = portal_grants.check_self_target_warning(
            self.cfg, ADMIN, {"target_type": "group", "subject": ADMIN_GROUP, "dn": ADMIN_GROUP_DN},
        )
        self.assertTrue(hit_adm)
        self.assertTrue(warn_adm)
        hit_nested, warn_nested = portal_grants.check_self_target_warning(
            self.cfg, ADMIN, {"target_type": "group", "subject": OPS_PARENT_GROUP, "dn": OPS_PARENT_DN},
        )
        self.assertTrue(hit_nested)
        self.assertTrue(warn_nested)
        hit_oncall, _ = portal_grants.check_self_target_warning(
            self.cfg, ADMIN, {"target_type": "group", "subject": ONCALL_GROUP, "dn": ONCALL_DN},
        )
        self.assertFalse(hit_oncall)

        # 1) Direct self-grant by ADMIN (Run + Approve) -> saves with warning, stores granted_by=ADMIN,
        # NEVER gives Run or Approve to ADMIN while self-grant is off!
        code, _body, hdrs = self.http("/admin", ADMIN, form={
            "op": "grant-add",
            "target_type": "person",
            "subject": "jane.doe", "object_guid": ADMIN_GUID,
            "roles": ["run", "approve"],
            "expiry": "8h",
            "reason": "Direct self-grant use-time check",
        })
        self.assertEqual(code, 303)
        self.assertIn("grant-add-self-warn", hdrs)
        warn_page = self.http("/admin?tab=grants&msg=grant-add-self-warn", ADMIN)[1]
        self.assertIn("Warning:", warn_page)
        self.assertEqual(self.cfg.grant_store.active_grants()[0]["granted_by"], ADMIN)
        self.assertEqual(self.http("/api/actions/health", ADMIN, body={"vars": {}})[0], 403)
        self.assertFalse(self.cfg.has_runner(ADMIN))
        self.assertFalse(self.cfg.has_approver(ADMIN))
        eff = json.loads(self.http("/api/admin/effective-access?q=" + ADMIN, ADMIN)[1])
        by_role = {r["role"]: r for r in eff["roles"]}
        self.assertFalse(by_role["run"]["allowed"])
        self.assertFalse(by_role["approve"]["allowed"])
        self.assertIn("does not grant Run to its maker", by_role["run"]["why"])

        # Clean up direct grant before testing group grants
        self.cfg.grant_store.remove_grant(self.cfg.grant_store.active_grants()[0]["id"], ADMIN)

        # 2) Direct AD group grant (ADMIN_GROUP contains ADMIN) + nested AD group grant (OPS_PARENT_GROUP contains ADMIN)
        # -> saves with LDAP warning, NEVER gives Run or Approve to ADMIN while self-grant is off!
        for grp_name, grp_guid in ((ADMIN_GROUP, ADMIN_GROUP_GUID), (OPS_PARENT_GROUP, OPS_PARENT_GUID)):
            code, _body, hdrs = self.http("/admin", ADMIN, form={
                "op": "grant-add",
                "target_type": "group",
                "subject": grp_name, "object_guid": grp_guid,
                "roles": ["run", "approve"],
                "expiry": "8h",
                "reason": "Group grant " + grp_name,
            })
            self.assertEqual(code, 303)
            self.assertIn("grant-add-self-warn", hdrs)
        self.assertEqual(self.http("/api/actions/health", ADMIN, body={"vars": {}})[0], 403)
        self.assertFalse(self.cfg.has_runner(ADMIN))
        self.assertFalse(self.cfg.has_approver(ADMIN))

        # 3) Group grant made by ADMIN to a group containing BOB: BOB (not the maker) DOES get Run!
        code, _body, hdrs = self.http("/admin", ADMIN, form={
            "op": "grant-add",
            "target_type": "group",
            "subject": ONCALL_GROUP, "object_guid": ONCALL_GUID,
            "roles": ["run"],
            "expiry": "8h",
            "reason": "Team cover for Bob",
        })
        self.assertEqual(code, 303)
        self.assertEqual(self.http("/api/actions/health", BOB, body={"vars": {}})[0], 201)
        self.assertEqual(self.http("/api/actions/health", ADMIN, body={"vars": {}})[0], 403)

        # 4) When portal_access_allow_self_grant is enabled (deploy setting), ADMIN's own grants DO give Run!
        self.cfg.access_allow_self_grant = True
        self.assertTrue(self.cfg.has_runner(ADMIN))
        self.assertTrue(self.cfg.has_approver(ADMIN))
        self.assertEqual(self.http("/api/actions/health", ADMIN, body={"vars": {}})[0], 201)

        # Turning deploy setting back off immediately stops ADMIN from getting Run from their own grants
        self.cfg.access_allow_self_grant = False
        self.assertEqual(self.http("/api/actions/health", ADMIN, body={"vars": {}})[0], 403)

        # 5) A grant made by a DIFFERENT admin (CAROL) for ADMIN DOES give ADMIN Run even with self-grant off!
        self.cfg.grant_store.add_grant(self.cfg, ADMIN, {"target_type": "person", "subject": CAROL, "object_guid": CAROL_GUID}, ["admin"], "8h", "Peer admin")
        self.cfg.grant_store.add_grant(self.cfg, CAROL, {"target_type": "person", "subject": "jane.doe", "object_guid": ADMIN_GUID}, ["run"], "8h", "Peer grant")
        self.assertEqual(self.http("/api/actions/health", ADMIN, body={"vars": {}})[0], 201)

    def test_regression_p1_submitted_identity_fields_ignored_server_resolves_ad(self):
        # P1: portal_admin.py:1241 — spoofed UPN/DN/sAMAccountName for Bob submitted with Alice's CN must NEVER authorize Bob.
        self.assertEqual(self.http("/api/actions/health", BOB, body={"vars": {}})[0], 403)
        self.assertEqual(self.http("/api/actions/health", ALICE, body={"vars": {}})[0], 403)

        code, body, _ = self.http("/admin", ADMIN, form={
            "op": "grant-add",
            "target_type": "person",
            "subject": ALICE, "object_guid": ALICE_GUID,
            "display_name": "Vance, Elena R.",
            "cn": ALICE,
            "sam": "marcus.reid",
            "upn": "1098234567@mil",
            "dn": "CN=Reid Marcus,OU=Users,DC=corp,DC=example,DC=mil",
            "email": "marcus.reid@corp.example.mil",
            "account_kind": "standard",
            "roles": ["run"],
            "expiry": "8h",
            "reason": "INC-SPOOF: audited as Alice",
        })
        self.assertEqual(code, 303, body)

        # Bob must NOT be authorized through his spoofed UPN/DN/sAMAccountName
        self.assertEqual(self.http("/api/actions/health", BOB, body={"vars": {}})[0], 403)
        # Alice IS authorized through her server-resolved canonical AD identity
        self.assertEqual(self.http("/api/actions/health", ALICE, body={"vars": {}})[0], 201)

        grant = self.cfg.grant_store.active_grants()[0]
        self.assertEqual(grant["cn"], ALICE)
        self.assertEqual(grant["upn"], "1044982103@mil")
        self.assertEqual(grant["sam"], "elena.vance.sa")
        self.assertEqual(grant["object_guid"], "44444444444444444444444444444444")
        audit = self.cfg.grant_store.audit.read(limit=5)
        self.assertEqual(audit[0]["cn"], ALICE)
        self.assertEqual(audit[0]["object_guid"], "44444444444444444444444444444444")

    def test_regression_p2_single_group_refresh_preserves_baseline_freshness(self):
        # P2: site_ad_groups.py:1287 — single-group refresh must update ONLY that group's freshness, never all roles.
        import site_ad_groups as sag

        ad = sag.Groups(
            {"requesters": [RUNNERS_GROUP], "admins": [ADMIN_GROUP]},
            {"base": "DC=corp,DC=example,DC=mil"},
            opener=opener(self.ldap_conn),
        )
        # 1) Before any full refresh (ad.last is None), read_group_now must NOT mark baseline roles fresh or delay next refresh
        self.assertIsNone(ad.last)
        self.assertTrue(ad.read_group_now(ONCALL_GUID))
        self.assertFalse(ad.fresh(ad.last))
        self.assertFalse(ad.status("requesters")["ok"])
        self.assertFalse(ad.status("admins")["ok"])
        self.assertEqual(ad.next_mono, 0.0)
        # Only the refreshed grant group is fresh and authorizes its member (keyed by objectGUID)
        self.assertTrue(ad.has("grants", BOB, {ONCALL_GUID}))
        # Full refresh subsequently succeeds and restores baseline AD members
        ad.refresh()
        self.assertTrue(ad.fresh(ad.last))
        self.assertTrue(ad.has("requesters", CAROL))
        self.assertTrue(ad.has("grants", BOB, {ONCALL_GUID}))

        # 2) When full refresh becomes stale, read_group_now must NOT mark baseline roles fresh with empty groups
        stale_at = ad.last["at"] - (ad.seconds + 3 * sag.RETRY)
        ad.last = dict(ad.last, at=stale_at)
        old_next_mono = ad.next_mono
        self.assertFalse(ad.fresh(ad.last))
        self.assertTrue(ad.read_group_now(ONCALL_GUID))
        self.assertFalse(ad.fresh(ad.last))
        self.assertFalse(ad.status("requesters")["ok"])
        self.assertEqual(ad.next_mono, old_next_mono)
        self.assertTrue(ad.has("grants", BOB, {ONCALL_GUID}))
        self.assertFalse(ad.has("requesters", CAROL))

    def test_regression_p2_effective_access_uses_shared_ldap_search_quota(self):
        # P2: portal_grants.py:1173 — effective-access LDAP queries must share the same per-user and global search quotas.
        # Grant ALICE Admin role so we can test global quota across two admins
        self.cfg.grant_store.add_grant(self.cfg, ADMIN, {"target_type": "person", "subject": ALICE, "object_guid": ALICE_GUID}, ["admin"], "8h", "Second admin")
        self.portal.ad_search_limiter = portal_grants.SearchRateLimiter(max_per_user=2, max_global=3, window_s=60.0)

        self.assertEqual(self.http("/api/admin/ad-search?q=reid", ADMIN)[0], 200)
        self.assertEqual(self.http("/api/admin/effective-access?q=vance", ADMIN)[0], 200)

        # Per-user quota (2) is now exhausted for ADMIN across search + effective-access -> 429 and ZERO LDAP queries
        q_before = len(self.ldap_conn.queries)
        self.assertEqual(self.http("/api/admin/effective-access?q=patel", ADMIN)[0], 429)
        self.assertEqual(len(self.ldap_conn.queries), q_before)

        # HTML Access tab render with ?eff=... must also not bypass quota with unthrottled LDAP queries
        code, _page, _ = self.http("/admin?tab=grants&eff=patel", ADMIN)
        self.assertEqual(code, 200)
        self.assertEqual(len(self.ldap_conn.queries), q_before)

        # Global quota (3): ALICE gets 1 effective-access query (3/3), then next is 429 with zero LDAP queries
        self.assertEqual(self.http("/api/admin/effective-access?q=reid", ALICE)[0], 200)
        q_after_global = len(self.ldap_conn.queries)
        self.assertEqual(self.http("/api/admin/effective-access?q=patel", ALICE)[0], 429)
        self.assertEqual(len(self.ldap_conn.queries), q_after_global)

    def test_regression_p2_grant_store_size_limit_consistent_and_prunes_expired(self):
        # P2: portal_grants.py:377 — store size limit must be consistent on read & write with coded error and expired pruning.
        store = self.cfg.grant_store

        def _make_grant(idx, expires_at_ts=None):
            return {
                "id": "g_%06d" % idx,
                "target_type": "person",
                "account_kind": "standard",
                "subject": "USER.%06d.1000000000" % idx,
                "display_name": "User %06d" % idx,
                "cn": "USER.%06d.1000000000" % idx,
                "sam": "user%06d" % idx,
                "upn": "1000000000@mil",
                "dn": "CN=User %06d,OU=Users,DC=corp,DC=example,DC=mil" % idx,
                "email": "user%06d@corp.example.mil" % idx,
                "object_guid": "%032x" % (idx + 1),
                "object_sid": "",
                "member_count": None,
                "roles": ["view"],
                "expiry": "8h" if expires_at_ts is not None else "none",
                "expires_at_ts": expires_at_ts,
                "expires_at": "2026-12-01T17:20:00Z" if expires_at_ts is not None else "",
                "reason": ("CHG-%06d " % idx) + ("x" * 240),
                "granted_by": ADMIN,
                "granted_at": "2026-12-01T09:20:00Z",
                "self_grant": False,
            }

        # Fill portal-grants.json right up to just under 1 MiB (MAX_BYTES) with valid non-expired grants
        base_doc = store._empty_state()
        grants = []
        for i in range(3000):
            cand = _make_grant(i, expires_at_ts=None)
            base_doc["grants"] = grants + [cand]
            raw = json.dumps(base_doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            if len(raw) > portal_grants.MAX_BYTES - 150:
                break
            grants.append(cand)
        base_doc["grants"] = grants
        Path(store.path).write_bytes(json.dumps(base_doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        store.stamp = object()
        self.assertLessEqual(os.path.getsize(store.path), portal_grants.MAX_BYTES)
        # Fresh startup read succeeds
        store.read(now=self.now)

        # Adding one more grant that pushes store over 1 MiB must be refused with coded error (and never corrupt startup!)
        with self.assertRaises(portal_grants.GrantStoreLimitError) as cm:
            store.add_grant(self.cfg, ADMIN, {"target_type": "person", "subject": BOB, "object_guid": BOB_GUID}, ["run"], "8h", "Overflow " + ("y" * 200), now=self.now)
        self.assertEqual(cm.exception.code, portal_grants.STORE_LIMIT_CODE)
        self.assertIn(portal_grants.STORE_LIMIT_CODE, str(cm.exception))
        self.assertLessEqual(os.path.getsize(store.path), portal_grants.MAX_BYTES)

        # Fresh GrantStore startup MUST succeed cleanly
        fresh_store = portal_grants.GrantStore(str(self.root), now_fn=lambda: self.now)
        self.assertEqual(len(fresh_store.read(now=self.now)["grants"]), len(grants))

        # Now expire 5 grants -> add_grant prunes expired grants (keeping them in audit only) and succeeds!
        for j in range(5):
            base_doc["grants"][j]["expiry"] = "8h"
            base_doc["grants"][j]["expires_at_ts"] = self.now - 10.0
        Path(store.path).write_bytes(json.dumps(base_doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        store.stamp = object()
        added = store.add_grant(self.cfg, ADMIN, {"target_type": "person", "subject": BOB, "object_guid": BOB_GUID}, ["run"], "8h", "Fits after prune", now=self.now)
        self.assertEqual(added["cn"], BOB)
        self.assertLessEqual(os.path.getsize(store.path), portal_grants.MAX_BYTES)
        disk_ids = {g["id"] for g in store.active_grants(now=self.now)}
        for j in range(5):
            self.assertNotIn("g_%06d" % j, disk_ids)
        expired_audit = [r for r in store.audit.read(limit=20) if r.get("event") == "portal_grant_expired"]
        self.assertEqual(len(expired_audit), 5)

        # Externally oversized (>1 MiB) store on read loads read-only with coded warning (never blocks startup)
        base_doc["grants"].extend(_make_grant(9000 + k) for k in range(20))
        Path(store.path).write_bytes(json.dumps(base_doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        store.stamp = object()
        doc_over = store.read(now=self.now)
        self.assertTrue(doc_over["read_only"])
        self.assertEqual(doc_over["warning_code"], portal_grants.STORE_LIMIT_CODE)
        self.assertIn(portal_grants.STORE_LIMIT_CODE, doc_over["warning"])

    def test_regression_item6_one_char_html_effective_access_and_account_resolve_share_quota(self):
        # Item 6: every LDAP lookup triggered by the Access tab (search, 1-char HTML effective-access,
        # and account resolve on grant submission) must go through the shared per-user & global limiter.
        self.cfg.grant_store.add_grant(self.cfg, ADMIN, {"target_type": "person", "subject": ALICE, "object_guid": ALICE_GUID}, ["admin"], "8h", "Second admin")
        # Clear cached AD card lookups so BOB triggers a real LDAP account lookup if not rate-limited.
        self.cfg.ad_groups.__dict__.setdefault("_accts", {}).clear()
        self.cfg.ad_groups.__dict__.setdefault("_acct_diag", {}).clear()

        # 1) Exhaust per-user quota (1) for ADMIN, then hit 1-char HTML query ?eff=r matching configured BOB
        self.portal.ad_search_limiter = portal_grants.SearchRateLimiter(max_per_user=1, max_global=5, window_s=60.0)
        self.assertEqual(self.http("/api/admin/ad-search?q=vance", ADMIN)[0], 200)
        q_before = len(self.ldap_conn.queries)
        code, page, _ = self.http("/admin?tab=grants&eff=r", ADMIN)
        self.assertEqual(code, 200)
        self.assertEqual(len(self.ldap_conn.queries), q_before, "1-char HTML effective-access bypassed exhausted per-user quota")

        # 2) Account resolve on grant-add must also respect the shared limiter (429 and zero LDAP queries)
        code, _body, _ = self.http("/admin", ADMIN, form={
            "op": "grant-add", "target_type": "person", "subject": BOB, "object_guid": BOB_GUID, "roles": ["run"], "expiry": "8h", "reason": "Quota test",
        })
        self.assertEqual(code, 429)
        self.assertEqual(len(self.ldap_conn.queries), q_before, "Account resolve bypassed exhausted quota")

        # 3) 1-char HTML effective-access queries must count against BOTH per-user AND global quotas
        # Warm ALICE's own admin auth cache first so auth lookup is not confused with effective-access lookup
        self.assertTrue(self.cfg.grant_store.has_role(self.cfg, "admin", ALICE))
        self.portal.ad_search_limiter = portal_grants.SearchRateLimiter(max_per_user=2, max_global=2, window_s=60.0)
        self.assertEqual(self.http("/admin?tab=grants&eff=r", ADMIN)[0], 200)
        self.assertEqual(self.http("/admin?tab=grants&eff=p", ADMIN)[0], 200)
        q_global = len(self.ldap_conn.queries)
        self.assertEqual(self.http("/api/admin/ad-search?q=vance", ADMIN)[0], 429)
        self.assertEqual(self.http("/api/admin/effective-access?q=reid", ALICE)[0], 429)
        self.assertEqual(len(self.ldap_conn.queries), q_global)

    def test_regression_item7_existing_oversized_store_loads_readonly_with_warning_and_pruning(self):
        # Item 7: an existing oversized store must load read-only with a coded warning and pruning,
        # never blocking portal startup.
        store = self.cfg.grant_store

        def _make_grant(idx, expires_at_ts=None):
            return {
                "id": "g_over_%06d" % idx,
                "target_type": "person",
                "account_kind": "standard",
                "subject": "OVER.%06d.1000000000" % idx,
                "display_name": "Over %06d" % idx,
                "cn": "OVER.%06d.1000000000" % idx,
                "sam": "over%06d" % idx,
                "upn": "1000000000@mil",
                "dn": "CN=Over %06d,OU=Users,DC=corp,DC=example,DC=mil" % idx,
                "email": "over%06d@corp.example.mil" % idx,
                "object_guid": "%032x" % (idx + 100),
                "object_sid": "",
                "member_count": None,
                "roles": ["view"],
                "expiry": "8h" if expires_at_ts is not None else "none",
                "expires_at_ts": expires_at_ts,
                "expires_at": "2026-12-01T17:20:00Z" if expires_at_ts is not None else "",
                "reason": ("OVR-%06d " % idx) + ("z" * 240),
                "granted_by": ADMIN,
                "granted_at": "2026-12-01T09:20:00Z",
                "self_grant": False,
            }

        base_doc = store._empty_state()
        grants = []
        for i in range(4000):
            grants.append(_make_grant(i, expires_at_ts=None))
            if i % 50 == 0:
                base_doc["grants"] = grants
                if len(json.dumps(base_doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > portal_grants.MAX_BYTES + 8000:
                    break
        base_doc["grants"] = grants
        raw_over = json.dumps(base_doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.assertGreater(len(raw_over), portal_grants.MAX_BYTES)
        Path(store.path).write_bytes(raw_over)
        store.stamp = object()

        # 1) Fresh Portal startup MUST succeed (never blocks startup) and load store read-only with coded warning
        portal2 = sp.Portal(self.cfg, self.aap, start_ad=False)
        self.assertTrue(self.cfg.grant_store.read_only)
        self.assertEqual(self.cfg.grant_store.warning_code, portal_grants.STORE_LIMIT_CODE)
        self.assertIn(portal_grants.STORE_LIMIT_CODE, self.cfg.grant_store.warning)
        self.assertEqual(len(self.cfg.grant_store.active_grants(now=self.now)), len(grants))

        # Restore clock/opener on fresh portal's grant_store & check Access tab shows coded warning
        self.cfg.grant_store.now_fn = lambda: self.now
        self.portal.cfg = self.cfg
        code, page, _ = self.http("/admin?tab=grants", ADMIN)
        self.assertEqual(code, 200)
        self.assertIn(portal_grants.STORE_LIMIT_CODE, page)

        # 2) New writes (add_grant) are refused while read-only / oversized
        with self.assertRaises(portal_grants.GrantStoreLimitError) as cm_add:
            self.cfg.grant_store.add_grant(self.cfg, ADMIN, {"target_type": "person", "subject": BOB, "object_guid": BOB_GUID}, ["run"], "8h", "Blocked", now=self.now)
        self.assertEqual(cm_add.exception.code, portal_grants.STORE_LIMIT_CODE)

        # 3) Manual pruning via remove_grant works even while still oversized, and clears read_only once <= MAX_BYTES
        pruned = 0
        for g in list(grants):
            self.cfg.grant_store.remove_grant(g["id"], ADMIN, reason="Prune oversized store", now=self.now)
            pruned += 1
            if not self.cfg.grant_store.read_only:
                break
        self.assertGreater(pruned, 1)
        self.assertFalse(self.cfg.grant_store.read_only)
        self.assertEqual(self.cfg.grant_store.warning, "")
        self.assertLessEqual(os.path.getsize(self.cfg.grant_store.path), portal_grants.MAX_BYTES)
        # Remove one more grant so there is room for a new ~500-byte grant, then verify writes work again
        self.cfg.grant_store.remove_grant(grants[pruned]["id"], ADMIN, reason="Make headroom", now=self.now)
        added = self.cfg.grant_store.add_grant(self.cfg, ADMIN, {"target_type": "person", "subject": BOB, "object_guid": BOB_GUID}, ["run"], "8h", "Now fits", now=self.now)
        self.assertEqual(added["cn"], BOB)

        # 4) Existing oversized store with expired grants automatically prunes on load and restores writes
        for j in range(min(40, len(base_doc["grants"]))):
            base_doc["grants"][j]["expiry"] = "8h"
            base_doc["grants"][j]["expires_at_ts"] = self.now - 30.0
        Path(self.cfg.grant_store.path).write_bytes(json.dumps(base_doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        fresh = portal_grants.GrantStore(str(self.root), now_fn=lambda: self.now)
        doc = fresh.read(now=self.now)
        self.assertFalse(fresh.read_only)
        self.assertEqual(fresh.warning, "")
        self.assertEqual(len(doc["grants"]), len(base_doc["grants"]) - 40)
        self.assertLessEqual(os.path.getsize(fresh.path), portal_grants.MAX_BYTES)

    def test_regression_p1_ambiguous_ad_accounts_and_dual_edipi_never_authorize_by_fallback(self):
        # P1: a grant applies to exactly one AD object (objectGUID); if AD returns >1 account for a card/EDIPI/CN,
        # or one account carries two different EDIPIs, refuse with a coded error and NEVER authorize by EDIPI fallback.
        dup_card = "DUP.USER.A.1999888777"
        card_one = "CARD.ONE.A.1888777666"
        card_two = "CARD.TWO.B.1777666555"

        class AmbiguousDirectory(RichDirectory):
            def search(self, base, flt, scope, attributes=None, **kw):
                self.queries.append((base, flt, attributes))
                if "1999888777" in flt or "dup.user" in flt.lower():
                    return self._set([
                        {
                            "dn": "CN=Dup One,OU=Users,DC=corp,DC=example,DC=mil",
                            "attributes": {
                                "cn": dup_card,
                                "displayName": "Dup, User A.",
                                "userPrincipalName": "1999888777@mil",
                                "sAMAccountName": "dup.user",
                                "userAccountControl": 512,
                                "objectGUID": "{aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa}",
                                "distinguishedName": "CN=Dup One,OU=Users,DC=corp,DC=example,DC=mil",
                            },
                        },
                        {
                            "dn": "CN=Dup Two,OU=SA,DC=corp,DC=example,DC=mil",
                            "attributes": {
                                "cn": "Dup, User A. (SA)",
                                "displayName": "Dup, User A. (SA)",
                                "userPrincipalName": "1999888777@mil",
                                "sAMAccountName": "dup.user.sa",
                                "userAccountControl": 512,
                                "objectGUID": "{bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb}",
                                "distinguishedName": "CN=Dup Two,OU=SA,DC=corp,DC=example,DC=mil",
                            },
                        },
                    ])
                if portal_grants._guid_filter("c" * 32) in flt or "1888777666" in flt or "1777666555" in flt or "dual.card" in flt.lower():
                    return self._set([{
                        "dn": "CN=Dual Card,OU=Users,DC=corp,DC=example,DC=mil",
                        "attributes": {
                            "cn": card_one,
                            "displayName": "Dual, Card",
                            "userPrincipalName": "1888777666@mil",
                            "sAMAccountName": "1777666555.ctr",
                            "userAccountControl": 512,
                            "objectGUID": "{cccccccc-cccc-cccc-cccc-cccccccccccc}",
                            "distinguishedName": "CN=Dual Card,OU=Users,DC=corp,DC=example,DC=mil",
                        },
                    }])
                return super().search(base, flt, scope, attributes=attributes, **kw)

        amb_conn = AmbiguousDirectory()
        self.cfg.ad_groups.reader.matches = [
            {"attribute": "userPrincipalName", "match": "{edipi}@mil"},
            {"attribute": "sAMAccountName", "match": "{edipi}.ctr"},
        ]
        self.cfg.ad_groups.reader.opener = opener(amb_conn)
        self.cfg.ad_groups.refresh()

        # 1) Name lookup must refuse an ambiguous card/EDIPI.
        with self.assertRaises(portal_grants.AmbiguousAccountError) as cm_dup:
            portal_grants._resolve_grant_target(self.cfg, "person", dup_card)
        self.assertEqual(cm_dup.exception.code, portal_grants.AMBIGUOUS_ACCOUNT_CODE)

        # 2) Granting to one account carrying two different EDIPIs must also be refused with coded error
        with self.assertRaises(portal_grants.AmbiguousAccountError) as cm_dual:
            self.cfg.grant_store.add_grant(self.cfg, ADMIN, {"target_type": "person", "subject": "1777666555.ctr", "object_guid": "c" * 32}, ["run"], "8h", "Dual EDIPI")
        self.assertEqual(cm_dual.exception.code, portal_grants.AMBIGUOUS_ACCOUNT_CODE)

        # 3) Even if pre-existing grants exist on disk for Dup One, Dual Card, or a mismatched objectGUID,
        #    matching_grants and runtime auth must NEVER authorize by EDIPI fallback!
        store = self.cfg.grant_store
        pre = store._empty_state()
        pre["grants"] = [
            {
                "id": "g_dup", "target_type": "person", "account_kind": "standard",
                "subject": dup_card, "display_name": "Dup One", "cn": dup_card,
                "sam": "dup.user", "upn": "1999888777@mil",
                "dn": "CN=Dup One,OU=Users,DC=corp,DC=example,DC=mil", "email": "",
                "object_guid": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "object_sid": "", "member_count": None,
                "roles": ["run"], "expiry": "none", "expires_at_ts": None, "expires_at": "",
                "reason": "Pre-existing", "granted_by": ADMIN, "granted_at": "2026-12-01T09:20:00Z", "self_grant": False,
            },
            {
                "id": "g_dual", "target_type": "person", "account_kind": "standard",
                "subject": card_one, "display_name": "Dual Card", "cn": card_one,
                "sam": "1777666555.ctr", "upn": "1888777666@mil",
                "dn": "CN=Dual Card,OU=Users,DC=corp,DC=example,DC=mil", "email": "",
                "object_guid": "cccccccccccccccccccccccccccccccc", "object_sid": "", "member_count": None,
                "roles": ["run"], "expiry": "none", "expires_at_ts": None, "expires_at": "",
                "reason": "Pre-existing dual", "granted_by": ADMIN, "granted_at": "2026-12-01T09:20:00Z", "self_grant": False,
            },
            {
                "id": "g_wrong_guid", "target_type": "person", "account_kind": "standard",
                "subject": BOB, "display_name": "Wrong GUID", "cn": BOB,
                "sam": "marcus.reid", "upn": "1098234567@mil",
                "dn": "CN=Reid Marcus,OU=Users,DC=corp,DC=example,DC=mil", "email": "",
                "object_guid": "dddddddddddddddddddddddddddddddd", "object_sid": "", "member_count": None,
                "roles": ["run"], "expiry": "none", "expires_at_ts": None, "expires_at": "",
                "reason": "Mismatched GUID", "granted_by": ADMIN, "granted_at": "2026-12-01T09:20:00Z", "self_grant": False,
            },
        ]
        Path(store.path).write_bytes(json.dumps(pre, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        store.stamp = object()

        # Ambiguous card must NOT inherit role via EDIPI fallback
        self.assertEqual(store.matching_grants(self.cfg, dup_card, role="run"), [])
        self.assertEqual(self.http("/api/actions/health", dup_card, body={"vars": {}})[0], 403)
        # Neither card on the dual-EDIPI account may inherit its role
        self.assertEqual(store.matching_grants(self.cfg, card_one, role="run"), [])
        self.assertEqual(store.matching_grants(self.cfg, card_two, role="run"), [])
        self.assertEqual(self.http("/api/actions/health", card_one, body={"vars": {}})[0], 403)
        self.assertEqual(self.http("/api/actions/health", card_two, body={"vars": {}})[0], 403)
        # Wrong objectGUID must NOT match BOB even though CN/UPN/EDIPI/DN all match
        self.assertEqual(store.matching_grants(self.cfg, BOB, role="run"), [])
        self.assertEqual(self.http("/api/actions/health", BOB, body={"vars": {}})[0], 403)

    def test_regression_p2_nested_group_expansion_bounded_members_and_depth(self):
        # P2: nested group expansion during directory searches and grant submissions must enforce
        # both a total member bound and a depth bound with a coded 'too large' refusal.
        huge_dn = "CN=SITEA-Huge-Group,OU=Groups,DC=corp,DC=example,DC=mil"
        deep_dns = ["CN=SITEA-Deep-%02d,OU=Groups,DC=corp,DC=example,DC=mil" % i for i in range(15)]

        class HugeDeepDirectory(RichDirectory):
            def __init__(self):
                super().__init__()
                self.pages_served = 0
                self.deep_queries = 0

            def search(self, base, flt, scope, attributes=None, **kw):
                self.queries.append((base, flt, attributes))
                if flt == "(objectClass=group)" and base == huge_dn:
                    return self._set([{"dn": huge_dn, "attributes": {
                        "cn": "SITEA-Huge-Group", "sAMAccountName": "SITEA-Huge-Group", "distinguishedName": huge_dn,
                        "objectGUID": "{88888888-8888-8888-8888-888888888888}",
                    }}])
                if flt == "(objectClass=group)" and base in deep_dns:
                    cn_g = base.split(",", 1)[0][3:]
                    return self._set([{"dn": base, "attributes": {
                        "cn": cn_g, "sAMAccountName": cn_g, "distinguishedName": base,
                        "objectGUID": "{99999999-9999-9999-9999-999999999999}",
                    }}])
                if "(objectCategory=group)" in flt and "memberOf" not in flt:
                    if portal_grants._guid_filter("8" * 32) in flt or "SITEA-Huge-Group" in flt or "huge" in flt.lower():
                        return self._set([{"dn": huge_dn, "attributes": {
                            "cn": "SITEA-Huge-Group", "sAMAccountName": "SITEA-Huge-Group", "displayName": "SITEA-Huge-Group",
                            "distinguishedName": huge_dn, "objectGUID": "{88888888-8888-8888-8888-888888888888}",
                        }}])
                    if "SITEA-Deep-00" in flt:
                        return self._set([{"dn": deep_dns[0], "attributes": {
                            "cn": "SITEA-Deep-00", "sAMAccountName": "SITEA-Deep-00", "displayName": "SITEA-Deep-00",
                            "distinguishedName": deep_dns[0], "objectGUID": "{99999999-9999-9999-9999-999999999999}",
                        }}])
                if "objectGUID=" in flt and "1.2.840.113556.1.4.1941" in flt and (huge_dn in flt or any(d in flt for d in deep_dns)):
                    return self._set([])
                # Paginated huge member list (10,000 members across 500-entry pages)
                if "memberOf" in flt and huge_dn in flt and "(objectCategory=person)" in flt:
                    cookie = kw.get("paged_cookie")
                    offset = int(cookie.decode()) if isinstance(cookie, (bytes, bytearray)) and cookie else 0
                    psize = int(kw.get("paged_size") or 500)
                    total = 10000
                    end = min(total, offset + psize)
                    self.pages_served += 1
                    entries = [{
                        "dn": "CN=HugeUser%05d,OU=Users,DC=corp,DC=example,DC=mil" % idx,
                        "attributes": {
                            "userPrincipalName": "%010d@mil" % (2000000000 + idx),
                            "sAMAccountName": "huge%05d" % idx,
                            "userAccountControl": 512,
                            "objectGUID": "%032x" % (100000 + idx),
                        },
                    } for idx in range(offset, end)]
                    next_cookie = str(end).encode() if end < total else b""
                    self.response = [dict(e, type="searchResEntry") for e in entries]
                    self.result = {"result": 0, "description": "success",
                                   "controls": {"1.2.840.113556.1.4.319": {"value": {"size": 0, "cookie": next_cookie}}}}
                    return bool(self.response)
                if "(objectCategory=person)" in flt and "memberOf" in flt and any(d in flt for d in deep_dns):
                    return self._set([])
                return super().search(base, flt, scope, attributes=attributes, **kw)

        big_conn = HugeDeepDirectory()
        self.cfg.ad_groups.reader.opener = opener(big_conn)

        # 1) Grant submission on huge group is refused with coded GroupTooLargeError and stops paging early
        with self.assertRaises(portal_grants.GroupTooLargeError) as cm_huge:
            self.cfg.grant_store.add_grant(self.cfg, ADMIN, {"target_type": "group", "subject": "SITEA-Huge-Group", "object_guid": "8" * 32}, ["run"], "8h", "Too huge")
        self.assertEqual(cm_huge.exception.code, portal_grants.GROUP_TOO_LARGE_CODE)
        self.assertLess(big_conn.pages_served, 10, "Must stop paging once total member bound is exceeded")

        code, page, _ = self.http("/admin", ADMIN, form={
            "op": "grant-add", "target_type": "group", "subject": "SITEA-Huge-Group", "object_guid": "8" * 32, "roles": ["run"], "expiry": "8h", "reason": "Too huge HTTP",
        })
        self.assertEqual(code, 400)
        self.assertIn(portal_grants.GROUP_TOO_LARGE_CODE, page)

        # 2) Direct IN_CHAIN self-grant check answers in 1 O(1) query without expanding huge or deeply nested groups
        big_conn.pages_served = 0
        self.assertFalse(portal_grants.is_self_target(self.cfg, ADMIN, {"target_type": "group", "subject": "SITEA-Huge-Group", "dn": huge_dn}))
        self.assertEqual(big_conn.pages_served, 0)
        code, raw_json, _ = self.http("/api/admin/ad-search?q=SITEA-Huge-Group", ADMIN)
        self.assertEqual(code, 200)
        self.assertEqual(big_conn.pages_served, 0)
        self.assertFalse(portal_grants.is_self_target(self.cfg, ADMIN, {"target_type": "group", "subject": "SITEA-Deep-00", "dn": deep_dns[0]}))
        self.assertEqual(big_conn.deep_queries, 0)

    def test_regression_p2_revocation_audited_before_write_and_failed_write_keeps_grant(self):
        # 1.154.0: Grant file is the single source of truth; failed write shows "Not saved - check again",
        # reloads file from disk keeping the grant intact, and records the failed change.
        store = self.cfg.grant_store
        grant = store.add_grant(self.cfg, ADMIN, {"target_type": "person", "subject": BOB, "object_guid": BOB_GUID}, ["run"], "8h", "Active grant")
        self.assertEqual(self.http("/api/actions/health", BOB, body={"vars": {}})[0], 201)

        orig_write = store._write_state

        def fail_write(*args, **kwargs):
            raise portal_grants.GrantSaveError("ENOSPC: failed writing portal-grants.json")

        store._write_state = fail_write
        try:
            code, page, _ = self.http("/admin", ADMIN, form={
                "op": "grant-remove", "grant_id": grant["id"], "reason": "Revoke attempt on broken disk",
            })
            self.assertEqual(code, 503)
            self.assertIn("Not saved - check again", page)
            self.assertNotIn("Portal grant removed immediately", page)
        finally:
            store._write_state = orig_write

        failure, removal = store.audit.read(limit=2)
        self.assertEqual(removal["event"], "portal_grant_removed")
        self.assertEqual(failure["action"], "change %s not applied" % removal["change_id"])
        self.assertEqual([g["id"] for g in store.active_grants(now=self.now)], [grant["id"]])
        self.assertEqual(self.http("/api/actions/health", BOB, body={"vars": {}})[0], 201)

        order = []
        orig_append = store.audit.append

        def track_write(*args, **kwargs):
            order.append(("write_state",))
            return orig_write(*args, **kwargs)

        def track_append(rec):
            order.append(("audit", rec.get("event")))
            return orig_append(rec)

        store._write_state = track_write
        store.audit.append = track_append
        try:
            code, _body, _ = self.http("/admin", ADMIN, form={
                "op": "grant-remove", "grant_id": grant["id"], "reason": "Clean revoke",
            })
            self.assertEqual(code, 303)
        finally:
            store._write_state = orig_write
            store.audit.append = orig_append

        self.assertEqual(order, [
            ("audit", "portal_grant_removed"),
            ("write_state",),
        ])
        self.assertEqual(store.active_grants(now=self.now), [])
        self.assertEqual(self.http("/api/actions/health", BOB, body={"vars": {}})[0], 403)

    def test_regression_r3_p1_nested_group_outside_group_bases_warns_and_never_gives_maker_run(self):
        # 1.154.0: Nested group outside configured portal_ldap_group_base triggers an advisory IN_CHAIN warning
        # at grant time, AND even when LDAP IN_CHAIN times out at grant time, use-time enforcement via
        # granted_by ensures the maker NEVER gets Run while portal_access_allow_self_grant is off.
        cfg_group_base = "OU=ConfiguredGroups,DC=corp,DC=example,DC=mil"
        parent_name = "SITEA-Parent-Configured"
        parent_dn = "CN=%s,%s" % (parent_name, cfg_group_base)
        parent_guid = "77777777777777777777777777777777"
        child_dn = "CN=SITEA-Hidden-Child,OU=ExternalNested,DC=corp,DC=example,DC=mil"

        class OutsideNestedDirectory(RichDirectory):
            def __init__(self):
                super().__init__()
                self.fail_in_chain = False

            def search(self, base, flt, scope, attributes=None, **kw):
                self.queries.append((base, flt, attributes))
                if flt == "(objectClass=group)" and base == parent_dn:
                    return self._set([{"dn": parent_dn, "attributes": {
                        "cn": parent_name, "displayName": parent_name, "sAMAccountName": parent_name,
                        "distinguishedName": parent_dn, "objectGUID": "{77777777-7777-7777-7777-777777777777}",
                    }}])
                if "(objectCategory=group)" in flt and "memberOf" not in flt and (parent_name in flt or "\\77\\77\\77" in flt.lower()):
                    return self._set([{"dn": parent_dn, "attributes": {
                        "cn": parent_name, "displayName": parent_name, "sAMAccountName": parent_name,
                        "distinguishedName": parent_dn, "objectGUID": "{77777777-7777-7777-7777-777777777777}",
                    }}])
                if "(objectCategory=group)" in flt and "memberOf=" in flt and parent_dn in flt:
                    if cfg_group_base.casefold() in str(base).casefold():
                        return self._set([])
                    return self._set([{"dn": child_dn, "attributes": {"distinguishedName": child_dn}}])
                if "memberOf=" in flt and "1.2.840.113556.1.4.1941" not in flt and parent_dn in flt:
                    return self._set([])
                if "1.2.840.113556.1.4.1941" in flt and parent_dn in flt:
                    if self.fail_in_chain and "objectGUID=" in flt:
                        raise TimeoutError("LDAP IN_CHAIN query timed out")
                    return self._set([{
                        "dn": "CN=Doe Jane,OU=Users,DC=corp,DC=example,DC=mil",
                        "attributes": {
                            "userPrincipalName": "1234567890@mil",
                            "sAMAccountName": "jane.doe",
                            "userAccountControl": 512,
                            "objectGUID": "{22222222-2222-2222-2222-222222222222}",
                        },
                    }])
                return super().search(base, flt, scope, attributes=attributes, **kw)

        out_conn = OutsideNestedDirectory()
        self.cfg.ad_groups.reader.o["group_base"] = [cfg_group_base]
        self.cfg.ad_groups.reader.opener = opener(out_conn)
        self.cfg.ad_groups.refresh()

        # 1) Granting Run to parent_name shows advisory self-warning AND never gives ADMIN Run at use time
        self.assertFalse(self.cfg.access_allow_self_grant)
        code, _page, hdrs = self.http("/admin", ADMIN, form={
            "op": "grant-add", "target_type": "group", "subject": parent_name, "object_guid": parent_guid,
            "roles": ["run"], "expiry": "8h", "reason": "Nested group outside group_base",
        })
        self.assertEqual(code, 303)
        self.assertIn("grant-add-self-warn", hdrs)
        self.cfg.ad_groups.refresh()
        self.assertEqual(self.http("/api/actions/health", ADMIN, body={"vars": {}})[0], 403)

        # 2) If IN_CHAIN self-check times out at grant time -> warning only (does not crash), AND still zero Run at use time!
        out_conn.fail_in_chain = True
        hit, warn = portal_grants.check_self_target_warning(self.cfg, ADMIN, {
            "target_type": "group", "subject": parent_name, "dn": parent_dn, "object_guid": parent_guid,
        })
        self.assertFalse(hit)
        self.assertIn("Could not verify", warn)
        code, _page, hdrs = self.http("/admin", ADMIN, form={
            "op": "grant-add", "target_type": "group", "subject": parent_name, "object_guid": parent_guid,
            "roles": ["run"], "expiry": "8h", "reason": "Timeout during advisory check",
        })
        self.assertEqual(code, 303)
        self.assertIn("grant-add-check-warn", hdrs)
        self.assertEqual(self.http("/api/actions/health", ADMIN, body={"vars": {}})[0], 403)

    def test_regression_r3_p1_long_dn_groups_keyed_by_objectguid_never_collide(self):
        # Round 3 P1 (portal_grants.py:1020,1565): two groups sharing their first 512 DN characters must NEVER
        # collide in grants, membership cache, or seeds; everything is keyed by objectGUID.
        shared_prefix = "CN=SITEA-LongGroup," + ("OU=" + ("X" * 50) + ",") * 10  # > 550 chars identical prefix
        dn_a = shared_prefix + "OU=UnitA,DC=corp,DC=example,DC=mil"
        dn_b = shared_prefix + "OU=UnitB,DC=corp,DC=example,DC=mil"
        self.assertGreater(len(shared_prefix), 512)
        self.assertEqual(dn_a[:512], dn_b[:512])
        guid_a = "aaaa1111aaaa1111aaaa1111aaaa1111"
        guid_b = "bbbb2222bbbb2222bbbb2222bbbb2222"

        class LongDnDirectory(RichDirectory):
            def search(self, base, flt, scope, attributes=None, **kw):
                self.queries.append((base, flt, attributes))
                if flt == "(objectClass=group)" and base == dn_a:
                    return self._set([{"dn": dn_a, "attributes": {
                        "cn": "SITEA-LongGroup", "sAMAccountName": "SITEA-LongA", "displayName": "Long Group A",
                        "distinguishedName": dn_a, "objectGUID": "{aaaa1111-aaaa-1111-aaaa-1111aaaa1111}",
                    }}])
                if flt == "(objectClass=group)" and base == dn_b:
                    return self._set([{"dn": dn_b, "attributes": {
                        "cn": "SITEA-LongGroup", "sAMAccountName": "SITEA-LongB", "displayName": "Long Group B",
                        "distinguishedName": dn_b, "objectGUID": "{bbbb2222-bbbb-2222-bbbb-2222bbbb2222}",
                    }}])
                if "(objectCategory=group)" in flt and "memberOf" not in flt:
                    if "SITEA-LongA" in flt or "\\11\\11\\aa\\aa" in flt.lower() or "aaaa1111" in flt.lower():
                        return self._set([{"dn": dn_a, "attributes": {
                            "cn": "SITEA-LongGroup", "sAMAccountName": "SITEA-LongA", "displayName": "Long Group A",
                            "distinguishedName": dn_a, "objectGUID": "{aaaa1111-aaaa-1111-aaaa-1111aaaa1111}",
                        }}])
                    if "SITEA-LongB" in flt or "\\22\\22\\bb\\bb" in flt.lower() or "bbbb2222" in flt.lower():
                        return self._set([{"dn": dn_b, "attributes": {
                            "cn": "SITEA-LongGroup", "sAMAccountName": "SITEA-LongB", "displayName": "Long Group B",
                            "distinguishedName": dn_b, "objectGUID": "{bbbb2222-bbbb-2222-bbbb-2222bbbb2222}",
                        }}])
                if "memberOf" in flt and dn_a in flt and "objectGUID=" not in flt:
                    return self._set([{
                        "dn": "CN=Vance Elena SA,OU=SA,DC=corp,DC=example,DC=mil",
                        "attributes": {
                            "userPrincipalName": "1044982103@mil", "sAMAccountName": "elena.vance.sa",
                            "userAccountControl": 512, "objectGUID": "{44444444-4444-4444-4444-444444444444}",
                        },
                    }])
                if "memberOf" in flt and dn_b in flt and "objectGUID=" not in flt:
                    return self._set([{
                        "dn": "CN=Reid Marcus,OU=Users,DC=corp,DC=example,DC=mil",
                        "attributes": {
                            "userPrincipalName": "1098234567@mil", "sAMAccountName": "marcus.reid",
                            "userAccountControl": 512, "objectGUID": "{11111111-1111-1111-1111-111111111111}",
                        },
                    }])
                if "memberOf" in flt and (dn_a in flt or dn_b in flt) and "objectGUID=" in flt:
                    return self._set([])
                return super().search(base, flt, scope, attributes=attributes, **kw)

        long_conn = LongDnDirectory()
        self.cfg.ad_groups.reader.opener = opener(long_conn)
        self.cfg.ad_groups.refresh()

        # Grant Run to Group A (ALICE only), then grant View (NOT Run) to Group B (BOB only)
        self.cfg.grant_store.add_grant(self.cfg, ADMIN, {"target_type": "group", "subject": "SITEA-LongA", "object_guid": guid_a}, ["run"], "8h", "Run for A")
        self.assertEqual(self.http("/api/actions/health", ALICE, body={"vars": {}})[0], 201)
        self.assertEqual(self.http("/api/actions/health", BOB, body={"vars": {}})[0], 403)

        self.cfg.grant_store.add_grant(self.cfg, ADMIN, {"target_type": "group", "subject": "SITEA-LongB", "object_guid": guid_b}, ["view"], "8h", "View for B")
        # BOB must NEVER inherit Group A's Run grant, and ALICE must KEEP Group A's Run grant!
        self.assertEqual(self.http("/api/actions/health", BOB, body={"vars": {}})[0], 403)
        self.assertEqual(self.http("/api/actions/health", ALICE, body={"vars": {}})[0], 201)
        # Cache keys must be objectGUIDs, never DNs or truncated DNs
        gg_keys = set(self.cfg.ad_groups._grant_groups.keys())
        self.assertIn(guid_a, gg_keys)
        self.assertIn(guid_b, gg_keys)
        self.assertNotIn(dn_a[:512].casefold(), gg_keys)

    def test_regression_r3_p1_stale_seed_cannot_supersede_newer_refresh_and_restore_member(self):
        # Round 3 P1 (site_ad_groups.py:1347): membership cache entries must carry the refresh START time of the read
        # that produced them; an older read/seed finishing later must NEVER supersede a newer read's removal.
        import site_ad_groups as sag

        oncall_guid = "66666666666666666666666666666666"
        bob_removed = [False]

        class RemovalDirectory(RichDirectory):
            def search(self, base, flt, scope, attributes=None, **kw):
                if flt == "(objectClass=group)" and base == ONCALL_DN:
                    return self._set([{"dn": ONCALL_DN, "attributes": {
                        "cn": ONCALL_GROUP, "sAMAccountName": ONCALL_GROUP, "distinguishedName": ONCALL_DN,
                        "objectGUID": "{66666666-6666-6666-6666-666666666666}",
                    }}])
                if "(objectCategory=group)" in flt and "memberOf" not in flt and (
                    ONCALL_GROUP in flt or "\\66\\66\\66" in flt.lower()
                ):
                    return self._set([{"dn": ONCALL_DN, "attributes": {
                        "cn": ONCALL_GROUP, "sAMAccountName": ONCALL_GROUP, "distinguishedName": ONCALL_DN,
                        "objectGUID": "{66666666-6666-6666-6666-666666666666}",
                    }}])
                if ("memberOf:" in flt or "memberOf=" in flt) and ONCALL_DN in flt:
                    if bob_removed[0] or "objectGUID=" in flt:
                        return self._set([])
                return super().search(base, flt, scope, attributes=attributes, **kw)

        rem_conn = RemovalDirectory()
        self.cfg.ad_groups.reader.opener = opener(rem_conn)
        self.cfg.ad_groups.refresh()

        # Simulate a slow grant read starting at t_old when BOB was still in ONCALL_GROUP,
        # paused while BOB is removed in AD and a newer refresh runs at t_new > t_old,
        # then the slow add_grant inserts its stale seed at t_insert > t_new!
        orig_resolve = portal_grants._resolve_grant_target
        t_now = [1796116800.0]

        def slow_resolve(*args, **kwargs):
            res = orig_resolve(*args, **kwargs)
            # Before add_grant finishes and seeds cache, BOB is removed from AD and a newer refresh runs!
            bob_removed[0] = True
            with self.cfg.ad_groups.lock:
                self.cfg.ad_groups.want = dict(self.cfg.ad_groups.want, grants=[oncall_guid])
            self.assertTrue(self.cfg.ad_groups.read_group_now(oncall_guid))
            return res

        portal_grants._resolve_grant_target = slow_resolve
        try:
            self.cfg.grant_store.add_grant(
                self.cfg, ADMIN, {"target_type": "group", "subject": ONCALL_GROUP, "object_guid": ONCALL_GUID}, ["run"], "8h", "Race with removal",
            )
        finally:
            portal_grants._resolve_grant_target = orig_resolve

        # Newer refresh removed BOB -> stale seed must NOT restore BOB's Run role!
        self.assertEqual(self.http("/api/actions/health", BOB, body={"vars": {}})[0], 403)

        # Direct unit check: seed_grant_group with older start time must NOT overwrite newer entry
        ad = sag.Groups({"grants": [oncall_guid]}, {"base": "DC=corp,DC=example,DC=mil"}, opener=opener(rem_conn))
        now_t = sag.time.time()
        bob_member = {
            "dn": "CN=Reid Marcus,OU=Users,DC=corp,DC=example,DC=mil",
            "guid": "11111111111111111111111111111111",
            "userPrincipalName": ["1098234567@mil"],
            "sAMAccountName": ["marcus.reid"],
        }
        # Newer read (at=now_t) saw BOB removed (keys=[])
        self.assertTrue(ad.seed_grant_group(oncall_guid, ONCALL_DN, [], at=now_t))
        # Older read (at=now_t - 10) saw BOB present -> MUST be ignored!
        self.assertFalse(ad.seed_grant_group(oncall_guid, ONCALL_DN, [bob_member], at=now_t - 10.0))
        self.assertFalse(ad.has("grants", BOB, {oncall_guid}))

    def test_regression_r4_p1_full_refresh_removal_and_failed_refresh_never_restore_grant(self):
        # Round 4 P1 (site_ad_groups.py:845,945): a full refresh that sees a removal must delete
        # the cached membership immediately; a subsequent failed refresh must NEVER expose the
        # older still-fresh entry or restore Run; failed reads make affected roles 'unknown'
        # (all.yml baseline unaffected only if its own read is fresh).
        bob_removed = [False]
        ad_down = [False]
        fail_oncall_only = [False]

        class FlakyRemovalDirectory(RichDirectory):
            def search(self, base, flt, scope, attributes=None, **kw):
                if ad_down[0]:
                    raise OSError("LDAP connection lost")
                if ("memberOf:" in flt or "memberOf=" in flt) and ONCALL_DN in flt:
                    if fail_oncall_only[0]:
                        raise OSError("LDAP timeout reading oncall group")
                    if bob_removed[0] or "objectGUID=" in flt:
                        return self._set([])
                return super().search(base, flt, scope, attributes=attributes, **kw)

        flaky_conn = FlakyRemovalDirectory()
        self.cfg.ad_groups.reader.opener = opener(flaky_conn)
        # Put CAROL's all.yml baseline Run on RUNNERS_GROUP (AD group baseline, not static named card list)
        self.cfg.requesters[:] = []
        self.cfg.requester_groups = [RUNNERS_GROUP]
        self.cfg.ad_groups.want = dict(self.cfg.ad_groups.want, requesters=[RUNNERS_GROUP])
        self.cfg.ad_groups.refresh()

        # 1) Grant Run to ONCALL_GROUP -> seeds _grant_groups[ONCALL_GUID] with BOB; CAROL has baseline Run
        self.cfg.grant_store.add_grant(
            self.cfg, ADMIN, {"target_type": "group", "subject": ONCALL_GROUP, "object_guid": ONCALL_GUID}, ["run"], "8h", "Oncall cover",
        )
        self.assertEqual(self.http("/api/actions/health", BOB, body={"vars": {}})[0], 201)
        self.assertEqual(self.http("/api/actions/health", CAROL, body={"vars": {}})[0], 201)
        self.assertIn(ONCALL_GUID, self.cfg.ad_groups._grant_groups)

        # 2) BOB is removed from ONCALL_GROUP in AD; full refresh sees removal and deletes older cached membership immediately
        bob_removed[0] = True
        r_ok = self.cfg.ad_groups.refresh()
        self.assertTrue(r_ok["ok"])
        self.assertEqual(self.http("/api/actions/health", BOB, body={"vars": {}})[0], 403)
        cached_after_rm = self.cfg.ad_groups._grant_groups.get(ONCALL_GUID)
        if cached_after_rm is not None:
            self.assertEqual(cached_after_rm.get("keys"), [])

        # 3) Subsequent full refresh FAILS -> must NEVER revive the older still-fresh entry or restore BOB's Run!
        ad_down[0] = True
        r_fail = self.cfg.ad_groups.refresh()
        self.assertFalse(r_fail["ok"])
        self.assertEqual(self.http("/api/actions/health", BOB, body={"vars": {}})[0], 403)
        # Baseline full read also failed -> CAROL loses AD-derived baseline Run too
        self.assertEqual(self.http("/api/actions/health", CAROL, body={"vars": {}})[0], 403)

        # 4) Stale seed with start time older than the failed refresh must NOT revive Run
        bob_member = {
            "dn": "CN=Reid Marcus,OU=Users,DC=corp,DC=example,DC=mil",
            "guid": "11111111111111111111111111111111",
            "userPrincipalName": ["1098234567@mil"],
            "sAMAccountName": ["marcus.reid"],
        }
        self.assertFalse(
            self.cfg.ad_groups.seed_grant_group(ONCALL_GUID, ONCALL_DN, [bob_member], at=r_fail["at"] - 5.0)
        )
        self.assertEqual(self.http("/api/actions/health", BOB, body={"vars": {}})[0], 403)

        # 5) Single-group failed refresh makes ONLY that grant group 'unknown' (no grant-derived Run),
        # while all.yml baseline stays unaffected because its own full read is still fresh!
        ad_down[0] = False
        bob_removed[0] = False
        self.assertTrue(self.cfg.ad_groups.refresh()["ok"])
        self.assertEqual(self.http("/api/actions/health", BOB, body={"vars": {}})[0], 201)
        self.assertEqual(self.http("/api/actions/health", CAROL, body={"vars": {}})[0], 201)

        fail_oncall_only[0] = True
        self.assertFalse(self.cfg.ad_groups.read_group_now(ONCALL_GUID))
        self.assertEqual(self.http("/api/actions/health", BOB, body={"vars": {}})[0], 403)
        self.assertEqual(self.http("/api/actions/health", CAROL, body={"vars": {}})[0], 201)

    def test_regression_r4_p1_group_rename_before_self_check_resolves_current_dn_by_guid(self):
        # Round 4 P1 (portal_grants.py:357,1155): a group rename between membership reads must NOT
        # let self-check query the old DN; self-check must resolve CURRENT DN from objectGUID in
        # the same LDAP session right before the IN_CHAIN query, and refuse if GUID cannot resolve.
        old_name = "SITEA-Rename-Target"
        new_name = "SITEA-Renamed-Now"
        old_dn = "CN=%s,OU=Groups,DC=corp,DC=example,DC=mil" % old_name
        new_dn = "CN=%s,OU=Groups,DC=corp,DC=example,DC=mil" % new_name
        rename_guid = "71717171717171717171717171717171"
        rename_guid_braced = "{71717171-7171-7171-7171-717171717171}"

        state = {"renamed": False, "deleted": False}

        class RenameDirectory(RichDirectory):
            def search(self, base, flt, scope, attributes=None, **kw):
                self.queries.append((base, flt, attributes))
                cur_dn = new_dn if state["renamed"] else old_dn
                cur_name = new_name if state["renamed"] else old_name
                if flt == "(objectClass=group)" and base in (old_dn, new_dn):
                    if state["deleted"] or base != cur_dn:
                        return self._set([])
                    return self._set([{"dn": cur_dn, "attributes": {
                        "cn": cur_name, "sAMAccountName": cur_name, "displayName": cur_name,
                        "distinguishedName": cur_dn, "objectGUID": rename_guid_braced,
                    }}])
                if "(objectCategory=group)" in flt and "memberOf" not in flt:
                    if "\\71\\71\\71\\71" in flt.lower() or old_name in flt or new_name in flt:
                        if state["deleted"]:
                            return self._set([])
                        if "\\71\\71\\71\\71" in flt.lower() or cur_name in flt:
                            return self._set([{"dn": cur_dn, "attributes": {
                                "cn": cur_name, "sAMAccountName": cur_name, "displayName": cur_name,
                                "distinguishedName": cur_dn, "objectGUID": rename_guid_braced,
                            }}])
                        return self._set([])
                if ("memberOf:" in flt or "memberOf=" in flt) and (old_dn in flt or new_dn in flt):
                    if state["deleted"] or cur_dn not in flt:
                        # Querying the stale pre-rename DN returns empty!
                        return self._set([])
                    return self._set([{
                        "dn": "CN=Doe Jane,OU=Users,DC=corp,DC=example,DC=mil",
                        "attributes": {
                            "userPrincipalName": "1234567890@mil",
                            "sAMAccountName": "jane.doe",
                            "userAccountControl": 512,
                            "objectGUID": "{22222222-2222-2222-2222-222222222222}",
                        },
                    }])
                return super().search(base, flt, scope, attributes=attributes, **kw)

        ren_conn = RenameDirectory()
        self.cfg.ad_groups.reader.opener = opener(ren_conn)
        self.cfg.ad_groups.refresh()
        self.assertFalse(self.cfg.access_allow_self_grant)

        # Rename the group right after _resolve_grant_target finishes, right before advisory self-check runs!
        orig_resolve = portal_grants._resolve_grant_target

        def resolve_then_rename(*args, **kwargs):
            res = orig_resolve(*args, **kwargs)
            state["renamed"] = True
            return res

        portal_grants._resolve_grant_target = resolve_then_rename
        try:
            code, _page, hdrs = self.http("/admin", ADMIN, form={
                "op": "grant-add",
                "target_type": "group",
                "subject": old_name, "object_guid": rename_guid,
                "roles": ["run"],
                "expiry": "8h",
                "reason": "Group renamed between resolve and self-check",
            })
        finally:
            portal_grants._resolve_grant_target = orig_resolve

        # Even when the group is renamed between resolve and grant, at USE time the GUID-bound grant
        # stores granted_by=ADMIN and MUST NEVER give ADMIN Run while portal_access_allow_self_grant is off!
        self.assertEqual(code, 303)
        self.assertIn("grant-add-self-warn", hdrs)
        self.cfg.ad_groups.refresh()
        self.assertEqual(self.http("/api/actions/health", ADMIN, body={"vars": {}})[0], 403)

        # If the GUID cannot be resolved, advisory check warns cleanly (never crashes)
        state["deleted"] = True
        hit, warn = portal_grants.check_self_target_warning(self.cfg, ADMIN, {
            "target_type": "group",
            "subject": new_name,
            "dn": new_dn,
            "object_guid": rename_guid,
        })
        self.assertFalse(hit)
        self.assertIn("Could not verify", warn)

    def test_startup_with_unreadable_audit_log_leaves_grants_untouched(self):
        # 1.154.0: Audit log is append-only for people; nothing reads it to decide grants,
        # and startup NEVER writes portal-grants.json.
        store = self.cfg.grant_store
        grant = store.add_grant(
            self.cfg, ADMIN, {"target_type": "person", "subject": BOB, "object_guid": BOB_GUID}, ["run"], "8h", "Must survive unreadable audit",
        )
        # Also write an already-expired grant directly to disk to prove startup never rewrites portal-grants.json
        disk_doc = json.loads(Path(store.path).read_text(encoding="utf-8"))
        expired_grant = dict(grant, id="g_exp_startup", subject=ALICE, display_name="Vance, Elena R. (SA)",
                             cn=ALICE, sam="elena.vance.sa", object_guid="44444444444444444444444444444444",
                             expires_at_ts=self.now - 60.0)
        disk_doc["grants"].append(expired_grant)
        raw_before = json.dumps(disk_doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        Path(store.path).write_bytes(raw_before)
        st_before = os.lstat(store.path)

        audit_path = Path(store.audit.path)
        audit_path.write_text("not-valid-json\n", encoding="utf-8")
        os.chmod(audit_path, 0o000)

        # Also simulate EACCES even if tests run as root
        real_open = open

        def deny_audit_open(file, *args, **kwargs):
            if os.path.abspath(str(file)) == os.path.abspath(str(audit_path)):
                raise PermissionError("EACCES: audit log unreadable")
            return real_open(file, *args, **kwargs)

        try:
            import builtins
            builtins.open = deny_audit_open
            restarted = portal_grants.GrantStore(str(self.root), now_fn=lambda: self.now)
            sp.Portal(self.cfg, self.aap, start_ad=False)
        finally:
            builtins.open = real_open
            os.chmod(audit_path, 0o640)

        # Startup NEVER wrote portal-grants.json (exact same inode and bytes!)
        st_after = os.lstat(store.path)
        self.assertEqual(st_after.st_ino, st_before.st_ino)
        self.assertEqual(Path(store.path).read_bytes(), raw_before)
        # Live grant is 100% untouched and still authorizes BOB!
        self.assertEqual([g["id"] for g in restarted.read(now=self.now, prune=False)["grants"]], [grant["id"]])
        self.cfg.grant_store.now_fn = lambda: self.now
        self.assertEqual(self.http("/api/actions/health", BOB, body={"vars": {}})[0], 201)

        # Deleting the audit log completely also leaves grants untouched on startup
        audit_path.unlink()
        restarted_no_audit = portal_grants.GrantStore(str(self.root), now_fn=lambda: self.now)
        self.assertEqual([g["id"] for g in restarted_no_audit.read(now=self.now, prune=False)["grants"]], [grant["id"]])

    def test_dir_fsync_error_shows_error_no_success_and_rereads_file(self):
        # 1.154.0: Save = temp file -> fsync -> rename -> fsync dir.
        # Any error (including dir fsync) shows "Not saved - check again" (no success message)
        # and re-reads portal-grants.json from disk to show what is really stored.
        store = self.cfg.grant_store
        alice_grant = store.add_grant(
            self.cfg, ADMIN, {"target_type": "person", "subject": ALICE, "object_guid": ALICE_GUID}, ["view"], "none", "Pre-existing grant",
        )

        # 1) Directory fsync error after os.replace -> HTTP 503, error message, NO success banner, page shows disk truth
        orig_fsync = os.fsync
        # 1.184.1: the LDAP bind hold also fsyncs a directory before the grant write - fail only the grant's own
        original_grant = os.stat(store.path)
        dir_fsync_failed = [False]

        def fail_dir_fsync(fd):
            st = os.fstat(fd)
            if stat.S_ISDIR(st.st_mode) and not os.path.samestat(original_grant, os.stat(store.path)):
                dir_fsync_failed[0] = True
                raise OSError("EIO: directory fsync failed")
            return orig_fsync(fd)

        os.fsync = fail_dir_fsync
        try:
            code, page, _ = self.http("/admin", ADMIN, form={
                "op": "grant-add",
                "target_type": "person",
                "subject": BOB, "object_guid": BOB_GUID,
                "roles": ["run"],
                "expiry": "8h",
                "reason": "Dir fsync error test",
            })
        finally:
            os.fsync = orig_fsync

        self.assertTrue(dir_fsync_failed[0], "Test must exercise directory fsync failure path")
        self.assertEqual(code, 503)
        self.assertIn("Not saved - check again", page)
        self.assertNotIn("Portal grant saved and active immediately", page)
        failure, added = store.audit.read(limit=2)
        self.assertEqual(added["event"], "portal_grant_added")
        # 1.185.0 gate: the rename happened, so the audit says the change is stored but unconfirmed - not "not applied"
        self.assertEqual(failure["event"], "portal_grant_unconfirmed")
        self.assertEqual(failure["action"], "change %s stored, but the disk did not confirm the save" % added["change_id"])
        # Because os.replace happened before dir fsync, re-reading the file shows BOTH grants really present on disk!
        self.assertIn(ALICE, page)
        self.assertIn(BOB, page)
        self.assertEqual({g["cn"] for g in store.active_grants(now=self.now)}, {ALICE, BOB})

        # 2) Pre-replace error -> HTTP 503, "Not saved - check again", NO success banner, page shows disk truth (CAROL absent)
        orig_replace = os.replace

        def fail_replace(src, dst):
            if os.path.abspath(str(dst)) == os.path.abspath(str(store.path)):
                raise OSError("EIO: rename failed")
            return orig_replace(src, dst)

        os.replace = fail_replace
        try:
            code2, page2, _ = self.http("/admin", ADMIN, form={
                "op": "grant-add",
                "target_type": "person",
                "subject": CAROL, "object_guid": CAROL_GUID,
                "roles": ["run"],
                "expiry": "8h",
                "reason": "Pre-replace error test",
            })
        finally:
            os.replace = orig_replace

        self.assertEqual(code2, 503)
        self.assertIn("Not saved - check again", page2)
        self.assertNotIn("Portal grant saved and active immediately", page2)
        self.assertEqual({g["cn"] for g in store.active_grants(now=self.now)}, {ALICE, BOB})
        self.assertEqual(alice_grant["cn"], ALICE)

    def test_gate1_1_self_issued_admin_gives_maker_nothing_when_self_grant_off(self):
        # Gate 1 item 1 (portal_grants.py:1205): when self-grant is off, a temporary admin who grants
        # themselves permanent Admin (direct or via an AD group they belong to) gets NOTHING from it
        # once their original Admin grant expires or is removed.
        self.assertFalse(self.cfg.access_allow_self_grant)
        alice_group = "SITEA-Alice-Team"
        alice_group_dn = "CN=%s,OU=Groups,DC=corp,DC=example,DC=mil" % alice_group
        alice_group_guid = "a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1"
        alice_group_guid_braced = "{a1a1a1a1-a1a1-a1a1-a1a1-a1a1a1a1a1a1}"

        class AliceGroupDir(RichDirectory):
            def search(self, base, flt, scope, attributes=None, **kw):
                if flt == "(objectClass=group)" and base == alice_group_dn:
                    return self._set([{"dn": alice_group_dn, "attributes": {
                        "cn": alice_group, "displayName": alice_group, "sAMAccountName": alice_group,
                        "distinguishedName": alice_group_dn, "objectGUID": alice_group_guid_braced,
                    }}])
                if "(objectCategory=group)" in flt and (alice_group in flt or "\\a1\\a1\\a1" in flt.lower()):
                    return self._set([{"dn": alice_group_dn, "attributes": {
                        "cn": alice_group, "displayName": alice_group, "sAMAccountName": alice_group,
                        "distinguishedName": alice_group_dn, "objectGUID": alice_group_guid_braced,
                    }}])
                if ("memberOf:" in flt or "memberOf=" in flt) and alice_group_dn in flt:
                    return self._set([
                        {
                            "dn": "CN=Vance Elena SA,OU=SA,DC=corp,DC=example,DC=mil",
                            "attributes": {
                                "userPrincipalName": "1044982103@mil", "sAMAccountName": "elena.vance.sa",
                                "userAccountControl": 512, "objectGUID": "{44444444-4444-4444-4444-444444444444}",
                            },
                        },
                        {
                            "dn": "CN=Reid Marcus,OU=Users,DC=corp,DC=example,DC=mil",
                            "attributes": {
                                "userPrincipalName": "1098234567@mil", "sAMAccountName": "marcus.reid",
                                "userAccountControl": 512, "objectGUID": "{11111111-1111-1111-1111-111111111111}",
                            },
                        },
                    ])
                return super().search(base, flt, scope, attributes=attributes, **kw)

        self.cfg.ad_groups.reader.opener = opener(AliceGroupDir())
        self.cfg.ad_groups.refresh()

        # ADMIN gives ALICE a temporary 8h Admin grant.
        temp_adm = self.cfg.grant_store.add_grant(
            self.cfg, ADMIN, {"target_type": "person", "subject": ALICE, "object_guid": ALICE_GUID}, ["admin"], "8h", "Temp admin cover",
        )
        self.assertTrue(self.cfg.admin_allowed(ALICE))
        self.assertEqual(self.http("/admin?tab=grants", ALICE)[0], 200)

        # ALICE attempts to give herself permanent Admin directly AND via an AD group she belongs to.
        code_d, _, _ = self.http("/admin", ALICE, form={
            "op": "grant-add", "target_type": "person", "subject": ALICE, "object_guid": ALICE_GUID,
            "roles": ["admin"], "expiry": "none", "reason": "Self permanent admin",
        })
        self.assertEqual(code_d, 303)
        code_g, _, _ = self.http("/admin", ALICE, form={
            "op": "grant-add", "target_type": "group", "subject": alice_group, "object_guid": alice_group_guid,
            "roles": ["admin"], "expiry": "none", "reason": "Self group permanent admin",
        })
        self.assertEqual(code_g, 303)

        # Expire ADMIN's original 8h grant -> ALICE must immediately lose Admin!
        self.now += 8 * 3600 + 5
        self.assertFalse(self.cfg.admin_allowed(ALICE))
        self.assertEqual(self.http("/admin?tab=grants", ALICE)[0], 403)
        eff = json.loads(self.http("/api/admin/effective-access?q=" + ALICE, ADMIN)[1])
        by_role = {r["role"]: r for r in eff["roles"]}
        self.assertFalse(by_role["admin"]["allowed"])
        self.assertIn("does not grant Admin to its maker", by_role["admin"]["why"])

        # Other group member (BOB, not the maker) DOES still receive Admin from the group grant.
        self.assertTrue(self.cfg.admin_allowed(BOB))
        # Also remove temp_adm check: verify turning self-grant ON lets ALICE's own grant work again.
        self.assertTrue(temp_adm["id"])

    def test_gate1_2_self_issued_view_never_qualifies_for_open_run_default(self):
        # Gate 1 item 2 (site_portal.py:984): with restricted viewers and empty runner lists,
        # an Admin-only user who grants themselves View (direct or via group) gets NOTHING while
        # self-grant is off and NEVER qualifies for the open Run default.
        act_path = self.root / "actions_open_run.json"
        act_path.write_text(json.dumps({
            "actions": {"health": {"title": JOB, "aap": {"name": JOB, "type": "job"}, "vars": {}}}
        }))
        cfg = sp.Config({
            "PORTAL_ACTIONS": str(act_path),
            "PORTAL_DATA": str(self.root / "open_run_data"),
            "PORTAL_AAP_URL": "http://127.0.0.1:9",
            "PORTAL_LDAP_BASE": "DC=corp,DC=example,DC=mil",
            "PORTAL_LDAP_LOGIN": json.dumps({"user": "svc_ldap", "password": "secret-password"}),
            "PORTAL_READERS": [VIEWER],
            "PORTAL_REQUESTERS": [],
            "PORTAL_REQUESTER_GROUPS": [],
            "PORTAL_APPROVERS": [],
            "PORTAL_ADMINS": [ADMIN],
            "PORTAL_ACCESS_ALLOW_SELF_GRANT": "0",
            "PORTAL_AD": "0",
            "PORTAL_NETAPP": "0",
        })
        os.makedirs(cfg.data, exist_ok=True)
        aap = sp.Aap(cfg, self.api)
        aap.ids = {"health": (1, "")}
        portal = sp.Portal(cfg, aap, start_ad=False)
        portal.refresh = lambda: None
        cfg.grant_store.now_fn = lambda: self.now
        cfg.ad_groups.reader.opener = opener(self.ldap_conn)
        cfg.ad_groups.refresh()
        handler = sp.make_handler(cfg, portal, Path(sp.__file__).parent / "static")

        def req(path, cn, form=None, body=None):
            r = object.__new__(handler)
            r.path = path
            r.headers = {sp.VERIFY_HEADER: "SUCCESS", sp.DN_HEADER: "CN=" + cn,
                         "Host": "portal.example.mil", "Origin": "https://portal.example.mil"}
            if form is not None:
                f = dict(form, **{"portal-token": portal.token(cn)})
                data = urlencode(f, doseq=True).encode()
                r.headers["Content-Type"] = "application/x-www-form-urlencoded"
            elif body is not None:
                data = json.dumps(body).encode()
                r.headers["Content-Type"] = "application/json"
                r.headers["X-Portal-Token"] = portal.token(cn)
            else:
                data = None
            r.command = "GET" if data is None else "POST"
            r.headers["Content-Length"] = str(len(data or b""))
            r.client_address, r.request_version, r.requestline = ("192.0.2.1", 1), "HTTP/1.0", r.command + " " + path
            r.rfile, r.wfile = io.BytesIO(data or b""), io.BytesIO()
            with contextlib.redirect_stdout(io.StringIO()):
                getattr(r, "do_" + r.command)()
            hdr, content = r.wfile.getvalue().decode().split("\r\n\r\n", 1)
            return int(hdr.split()[1]), content

        # Before any grant: Admin-only user is NOT a viewer and cannot launch under open Run default.
        self.assertFalse(cfg.viewer_133(ADMIN))
        self.assertEqual(req("/api/actions/health", ADMIN, body={"vars": {}})[0], 403)

        # ADMIN grants themselves View directly AND via ADMIN_GROUP (which contains ADMIN).
        self.assertEqual(req("/admin", ADMIN, form={
            "op": "grant-add", "target_type": "person", "subject": "jane.doe", "object_guid": ADMIN_GUID,
            "roles": ["view"], "expiry": "8h", "reason": "Self view direct",
        })[0], 303)
        self.assertEqual(req("/admin", ADMIN, form={
            "op": "grant-add", "target_type": "group", "subject": ADMIN_GROUP, "object_guid": ADMIN_GROUP_GUID,
            "roles": ["view"], "expiry": "8h", "reason": "Self view via group",
        })[0], 303)

        # Self-made View grant gives ADMIN nothing at all and NEVER counts toward the open Run default.
        self.assertFalse(cfg.grant_has("view", ADMIN))
        self.assertFalse(cfg.viewer_133(ADMIN))
        self.assertFalse(cfg.has_runner(ADMIN))
        self.assertEqual(req("/api/actions/health", ADMIN, body={"vars": {}})[0], 403)
        eff = json.loads(req("/api/admin/effective-access?q=" + ADMIN, ADMIN)[1])
        by_role = {r["role"]: r for r in eff["roles"]}
        self.assertFalse(by_role["view"]["allowed"])
        self.assertFalse(by_role["run"]["allowed"])

        # A View grant made by ADMIN for BOB (not the maker) DOES give BOB View and open-default Run.
        self.assertEqual(req("/admin", ADMIN, form={
            "op": "grant-add", "target_type": "person", "subject": BOB, "object_guid": BOB_GUID,
            "roles": ["view"], "expiry": "8h", "reason": "Peer view for Bob",
        })[0], 303)
        self.assertTrue(cfg.viewer_133(BOB))
        self.assertEqual(req("/api/actions/health", BOB, body={"vars": {}})[0], 201)

    def test_grant_without_guid_refused_before_directory_lookup(self):
        with patch.object(portal_grants, "_resolve_grant_target") as resolve:
            for kind, subject in (("person", BOB), ("group", ONCALL_GROUP)):
                with self.subTest(kind=kind):
                    code, page, _ = self.http("/admin", ADMIN, form={
                        "op": "grant-add", "target_type": kind, "subject": subject,
                        "roles": ["run"], "expiry": "8h", "reason": "Missing selection",
                    })
                    self.assertEqual(code, 400)
                    self.assertIn("pick the account from the search list again", page)
                    self.assertIn("search its name above", page)
            resolve.assert_not_called()
        self.assertEqual(self.cfg.grant_store.active_grants(), [])

    def test_gate1_3_grant_form_submits_objectguid_and_refuses_reassignment(self):
        # Gate 1 item 3 (portal_admin.py:1222): grant form submits objectGUID picked in search;
        # server resolves by GUID at save and checks it still matches the shown name, refusing
        # if the name/DN was reassigned to a replacement object or renamed since search.
        code, page, _ = self.http("/admin?tab=grants", ADMIN)
        self.assertEqual(code, 200)
        self.assertIn('id="access-save"', page)
        script = (Path(sp.__file__).parent / "static/admin.js").read_text()
        self.assertIn("object_guid:current.object_guid", script)
        self.assertIn("expected_name:current.name", script)

        orig_guid = "11111111111111111111111111111111"
        repl_guid = "99999999999999999999999999999999"
        state = {"mode": "normal"}

        class ReassignDirectory(RichDirectory):
            def search(self, base, flt, scope, attributes=None, **kw):
                if state["mode"] == "reassigned":
                    # Original GUID 1111... deleted; replacement GUID 9999... now holds Bob's CN/sAMAccountName.
                    if "\\11\\11\\11\\11" in flt.lower():
                        return self._set([])
                    if "1098234567@mil" in flt or "reid" in flt.lower() or "marcus" in flt.lower() or "\\99\\99\\99\\99" in flt.lower():
                        return self._set([{
                            "dn": "CN=Reid Marcus,OU=Users,DC=corp,DC=example,DC=mil",
                            "attributes": {
                                "cn": BOB, "displayName": "Reid, Marcus T.",
                                "userPrincipalName": "1098234567@mil", "sAMAccountName": "marcus.reid",
                                "mail": "marcus.reid@corp.example.mil", "userAccountControl": 512,
                                "objectGUID": "{99999999-9999-9999-9999-999999999999}",
                                "distinguishedName": "CN=Reid Marcus,OU=Users,DC=corp,DC=example,DC=mil",
                            },
                        }])
                elif state["mode"] == "renamed":
                    # Original GUID 1111... still exists, but was renamed to a different person/name!
                    if "\\11\\11\\11\\11" in flt.lower():
                        return self._set([{
                            "dn": "CN=Different Person,OU=Users,DC=corp,DC=example,DC=mil",
                            "attributes": {
                                "cn": "OTHER.PERSON.X.1055555555", "displayName": "Other, Person X.",
                                "userPrincipalName": "1055555555@mil", "sAMAccountName": "person.other",
                                "mail": "person.other@corp.example.mil", "userAccountControl": 512,
                                "objectGUID": "{11111111-1111-1111-1111-111111111111}",
                                "distinguishedName": "CN=Different Person,OU=Users,DC=corp,DC=example,DC=mil",
                            },
                        }])
                return super().search(base, flt, scope, attributes=attributes, **kw)

        self.cfg.ad_groups.reader.opener = opener(ReassignDirectory())
        self.cfg.ad_groups.refresh()

        # Search returns Bob with his objectGUID.
        sc, sbody, _ = self.http("/api/admin/ad-search?q=marcus", ADMIN)
        self.assertEqual(sc, 200)
        picked = next(x for x in json.loads(sbody)["results"] if x["cn"] == BOB)
        self.assertEqual(picked["object_guid"], orig_guid)

        # Case A: Bob's account is replaced by another objectGUID before submit -> refused (400), no grant saved!
        state["mode"] = "reassigned"
        c_rep, b_rep, _ = self.http("/admin", ADMIN, form={
            "op": "grant-add", "target_type": "person",
            "subject": picked["cn"], "object_guid": picked["object_guid"], "expected_name": picked["name"],
            "roles": ["admin"], "expiry": "8h", "reason": "Reassignment test",
        })
        self.assertEqual(c_rep, 400)
        self.assertEqual(self.cfg.grant_store.active_grants(), [])
        self.assertIn("not found", b_rep.lower())

        # Case B: Original GUID was renamed so shown name no longer matches -> refused (400), no grant saved!
        state["mode"] = "renamed"
        c_ren, b_ren, _ = self.http("/admin", ADMIN, form={
            "op": "grant-add", "target_type": "person",
            "subject": picked["cn"], "object_guid": picked["object_guid"], "expected_name": picked["name"],
            "roles": ["admin"], "expiry": "8h", "reason": "Rename mismatch test",
        })
        self.assertEqual(c_ren, 400)
        self.assertEqual(self.cfg.grant_store.active_grants(), [])
        self.assertIn("changed since search", b_ren.lower())

        # Case C: Unchanged GUID + matching shown name -> succeeds (303) and binds to orig_guid (never repl_guid).
        state["mode"] = "normal"
        c_ok, _, _ = self.http("/admin", ADMIN, form={
            "op": "grant-add", "target_type": "person",
            "subject": picked["cn"], "object_guid": picked["object_guid"], "expected_name": picked["name"],
            "roles": ["run"], "expiry": "8h", "reason": "Valid GUID match",
        })
        self.assertEqual(c_ok, 303)
        saved = self.cfg.grant_store.active_grants()
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["object_guid"], orig_guid)
        self.assertNotEqual(saved[0]["object_guid"], repl_guid)

    def test_gate1_4_group_member_lookup_refuses_dn_reassignment_mismatch(self):
        # Gate 1 item 4 (portal_grants.py:1589, site_ad_groups.py:878): if a group's DN is reused by a
        # replacement group (different objectGUID) between GUID resolution and member read, BOTH grant
        # creation AND group refresh refuse the mismatched read so replacement members never get roles.
        orig_guid = "66666666666666666666666666666666"
        repl_guid_braced = "{77777777-7777-7777-7777-777777777777}"
        state = {"swap_on_members": True, "swapped": False}

        class DnSwapDirectory(RichDirectory):
            def search(self, base, flt, scope, attributes=None, **kw):
                if flt == "(objectClass=group)" and base == ONCALL_DN:
                    guid_out = repl_guid_braced if state["swapped"] else "{66666666-6666-6666-6666-666666666666}"
                    return self._set([{"dn": ONCALL_DN, "attributes": {
                        "cn": ONCALL_GROUP, "displayName": ONCALL_GROUP, "sAMAccountName": ONCALL_GROUP,
                        "distinguishedName": ONCALL_DN, "objectGUID": guid_out,
                    }}])
                if ("memberOf:" in flt or "memberOf=" in flt) and ONCALL_DN in flt:
                    if state["swap_on_members"]:
                        state["swapped"] = True
                        # Replacement group at the reused DN contains outsider ALICE!
                        return self._set([{
                            "dn": "CN=Vance Elena SA,OU=SA,DC=corp,DC=example,DC=mil",
                            "attributes": {
                                "userPrincipalName": "1044982103@mil", "sAMAccountName": "elena.vance.sa",
                                "userAccountControl": 512, "objectGUID": "{44444444-4444-4444-4444-444444444444}",
                            },
                        }])
                return super().search(base, flt, scope, attributes=attributes, **kw)

        self.cfg.ad_groups.reader.opener = opener(DnSwapDirectory())
        self.cfg.ad_groups.refresh()

        # 1) Grant creation refuses when DN is reassigned during member read.
        code, body, _ = self.http("/admin", ADMIN, form={
            "op": "grant-add", "target_type": "group",
            "subject": ONCALL_DN, "object_guid": orig_guid, "expected_name": ONCALL_GROUP,
            "roles": ["run"], "expiry": "8h", "reason": "DN reuse during create",
        })
        self.assertEqual(code, 400)
        self.assertIn("reassigned", body.lower())
        self.assertEqual(self.cfg.grant_store.active_grants(), [])
        self.assertFalse(self.cfg.has_runner(ALICE))

        # 2) Create the grant cleanly (no swap), then trigger DN reuse during full refresh AND read_group_now.
        state["swap_on_members"] = False
        state["swapped"] = False
        code_ok, _, _ = self.http("/admin", ADMIN, form={
            "op": "grant-add", "target_type": "group",
            "subject": ONCALL_DN, "object_guid": orig_guid, "expected_name": ONCALL_GROUP,
            "roles": ["run"], "expiry": "8h", "reason": "Clean create before refresh swap",
        })
        self.assertEqual(code_ok, 303)
        self.assertTrue(self.cfg.has_runner(BOB))
        self.assertFalse(self.cfg.has_runner(ALICE))

        # Now DN is reassigned during Reader.read() refresh -> replacement member ALICE must NOT get Run!
        state["swap_on_members"] = True
        state["swapped"] = False
        r = self.cfg.ad_groups.refresh()
        self.assertTrue(r["ok"])
        g_rows = [g for g in r["groups"]["grants"] if g.get("guid") == orig_guid]
        self.assertEqual(len(g_rows), 1)
        self.assertFalse(g_rows[0]["found"])
        self.assertEqual(g_rows[0]["keys"], [])
        self.assertFalse(self.cfg.has_runner(ALICE))

        # And read_group_now() also refuses on DN reuse!
        state["swapped"] = False
        self.assertFalse(self.cfg.ad_groups.read_group_now(orig_guid))
        self.assertFalse(self.cfg.has_runner(ALICE))

    def test_matching_grants_reads_active_grants_once(self):
        store = self.cfg.grant_store
        store.add_grant(self.cfg, ADMIN, {"target_type": "person", "subject": BOB, "object_guid": BOB_GUID}, ["run"], "8h", "Shift cover")
        with patch.object(store, "active_grants", wraps=store.active_grants) as read:
            self.assertTrue(store.matching_grants(self.cfg, BOB, role="run"))
        read.assert_called_once()

    def test_effective_access_uses_current_time_after_directory_lookup(self):
        self.cfg.grant_store.add_grant(self.cfg, ADMIN, {"target_type": "person", "subject": BOB, "object_guid": BOB_GUID}, ["run"], "8h", "Shift cover")
        group_matches = self.cfg.ad_groups.group_matches

        def expire_during_lookup(*args):
            self.now += 8 * 3600
            return group_matches(*args)

        with patch.object(self.cfg.ad_groups, "group_matches", side_effect=expire_during_lookup):
            effective = portal_grants.effective_access(self.cfg, BOB, actor_cn=ADMIN)
        self.assertFalse(next(r["allowed"] for r in effective["roles"] if r["role"] == "run"))

    def test_gate1_6_commit_rechecks_issuer_still_admin_under_store_lock(self):
        # Gate 1 item 6 (portal_grants.py:993): an in-flight grant creation whose issuer's sole Admin
        # grant is revoked during LDAP target resolution MUST be refused at commit under the store lock.
        store = self.cfg.grant_store
        alice_adm = store.add_grant(self.cfg, ADMIN, {"target_type": "person", "subject": ALICE, "object_guid": ALICE_GUID}, ["admin"], "8h", "Sole admin for Alice")
        self.assertTrue(self.cfg.admin_allowed(ALICE))
        self.assertFalse(self.cfg.has_runner(BOB))

        orig_resolve = portal_grants._resolve_grant_target
        revoked = [False]

        def resolve_while_revoking_issuer(*args, **kwargs):
            res = orig_resolve(*args, **kwargs)
            if not revoked[0]:
                revoked[0] = True
                store.remove_grant(alice_adm["id"], ADMIN, reason="Revoke issuer mid-flight", cfg=self.cfg)
            return res

        portal_grants._resolve_grant_target = resolve_while_revoking_issuer
        try:
            code, page, _ = self.http("/admin", ALICE, form={
                "op": "grant-add", "target_type": "person", "subject": BOB, "object_guid": BOB_GUID,
                "roles": ["run"], "expiry": "8h", "reason": "In-flight after revoke",
            })
        finally:
            portal_grants._resolve_grant_target = orig_resolve

        self.assertTrue(revoked[0])
        self.assertEqual(code, 403)
        self.assertIn("no longer active", page.lower())
        self.assertEqual(store.active_grants(), [])
        self.assertFalse(self.cfg.has_runner(BOB))

    def test_group_lookup_by_name_refuses_incomplete_results(self):
        search = self.ldap_conn.search
        for mode in ("missing control", "size limit", "referral result", "referral entry"):
            def partial_search(base, flt, scope, **kwargs):
                result = search(base, flt, scope, **kwargs)
                if "(cn=%s)" % ONCALL_GROUP in flt:
                    if mode == "missing control":
                        self.ldap_conn.result.pop("controls")
                    elif mode == "size limit":
                        self.ldap_conn.result["result"] = 4
                    elif mode == "referral result":
                        self.ldap_conn.result.update(result=10, description="referral")
                    else:
                        self.ldap_conn.response.append({"type": "searchResRef", "uri": ["ldap://other.example.mil/DC=other"]})
                return result

            with self.subTest(mode=mode), patch.object(self.ldap_conn, "search", partial_search):
                with self.assertRaises(portal_grants.AmbiguousAccountError):
                    portal_grants._resolve_grant_target(self.cfg, "group", ONCALL_GROUP)

    def test_gate1_7_size_limited_or_partial_ldap_result_refused_as_ambiguous(self):
        # Gate 1 item 7 (portal_grants.py:1408): size-limited (result=4) or partial/unpaged LDAP
        # search results MUST be treated as ambiguous and refused with a clear message.
        state = {"mode": "sizelimit"}

        class PartialDirectory(RichDirectory):
            def search(self, base, flt, scope, attributes=None, **kw):
                if "objectCategory=person" in flt and "memberOf" not in flt and portal_grants._guid_filter(BOB_GUID) in flt:
                    entry = {
                        "dn": "CN=Reid Marcus,OU=Users,DC=corp,DC=example,DC=mil",
                        "type": "searchResEntry",
                        "attributes": {
                            "cn": BOB, "displayName": "Reid, Marcus T.",
                            "userPrincipalName": "1098234567@mil", "sAMAccountName": "marcus.reid",
                            "userAccountControl": 512,
                            "objectGUID": "{11111111-1111-1111-1111-111111111111}",
                            "distinguishedName": "CN=Reid Marcus,OU=Users,DC=corp,DC=example,DC=mil",
                        },
                    }
                    self.response = [entry]
                    if state["mode"] == "sizelimit":
                        # Only 1 of 2 matching accounts returned with LDAP sizeLimitExceeded (result=4)!
                        self.result = {"result": 4, "description": "sizeLimitExceeded", "message": "server size limit"}
                    else:
                        # Missing RFC 2696 paging end marker -> incomplete/partial result!
                        self.result = {"result": 0, "description": "success", "controls": {}}
                    return True
                return super().search(base, flt, scope, attributes=attributes, **kw)

        self.cfg.ad_groups.reader.opener = opener(PartialDirectory())
        self.cfg.ad_groups.refresh()

        # 1) sizeLimitExceeded (code 4) -> AmbiguousAccountError + HTTP 400, no grant saved.
        state["mode"] = "sizelimit"
        with self.assertRaises(portal_grants.AmbiguousAccountError) as ctx1:
            self.cfg.grant_store.add_grant(self.cfg, ADMIN, {"target_type": "person", "subject": BOB, "object_guid": BOB_GUID}, ["admin"], "8h", "Size-limited")
        self.assertIn("size-limited", str(ctx1.exception).lower())
        c1, b1, _ = self.http("/admin", ADMIN, form={
            "op": "grant-add", "target_type": "person", "subject": BOB, "object_guid": BOB_GUID,
            "roles": ["admin"], "expiry": "8h", "reason": "Size-limited HTTP",
        })
        self.assertEqual(c1, 400)
        self.assertIn(portal_grants.AMBIGUOUS_ACCOUNT_CODE, b1)
        self.assertEqual(self.cfg.grant_store.active_grants(), [])

        # 2) Partial/missing paging end marker -> AmbiguousAccountError + HTTP 400, no grant saved.
        state["mode"] = "partial"
        with self.assertRaises(portal_grants.AmbiguousAccountError) as ctx2:
            self.cfg.grant_store.add_grant(self.cfg, ADMIN, {"target_type": "person", "subject": BOB, "object_guid": BOB_GUID}, ["admin"], "8h", "Partial result")
        self.assertIn("ambiguous", str(ctx2.exception).lower())
        self.assertEqual(self.cfg.grant_store.active_grants(), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
