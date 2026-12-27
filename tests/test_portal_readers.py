#!/usr/bin/env python3
"""Exercise the portal reader gate with the HTTP handler and the AD tests' directory."""
import ast
import inspect
import io
import json
from pathlib import Path
import re
import tempfile
import textwrap
import unittest
from unittest.mock import Mock, patch

from page_access_fixture import grant_pages
from test_ad_groups import FakeConn, dn, opener
import site_portal as sp

STATIC = Path(sp.__file__).parent / "static"
OUTSIDER = 'UNLISTED.<reader>&"'
MESSAGE = "You are not on the list of people who may view the portal."


def router_paths(dispatch):
    # The router uses literal paths, prefixes, and regexes in do_GET/do_POST.
    # Discover the literals and require concrete examples for every regex.
    examples = ("/actions/example", "/actions/example/details", "/jobs/1", "/api/jobs/1",
                "/api/jobs/1/progress", "/api/placement/1", "/api/actions/example",
                "/api/approvals/1/approve", "/api/approvals/1/deny", "/api/approvals/1/placement",
                "/api/zta/items/1", "/api/zta/items/1/notes", "/api/zta/items/1/validate", "/api/zta/items/1/revoke",
                "/api/zta/import/preview", "/api/zta/import/apply",
                "/api/demands/DMNDN0000001", "/api/demands/DMNDN0000001/revisions/1/download",
                "/api/demands/DMNDN0000001/attachments/1/download",
                "/api/demands/DMNDN0000001/stage", "/api/demands/DMNDN0000001/tap",
                "/api/demands/DMNDN0000001/messages", "/api/demands/DMNDN0000001/decisions",
                "/api/demands/DMNDN0000001/attachments", "/api/demands/DMNDN0000001/read",
                "/api/demands/DMNDN0000001/messages/1/edit", "/api/demands/DMNDN0000001/attachments/1/use-as-tap",
                "/api/demands/DMNDN0000001/act-review", "/api/demands/DMNDN0000001/act-review/stop",
                "/api/demands/DMNDN0000001/act-review/live", "/api/demands/DMNDN0000001/act-decide",
                "/api/demands/DMNDN0000001/attachments/1/label", "/api/demands/DMNDN0000001/ea-step")
    paths = set()
    for node in ast.walk(ast.parse(textwrap.dedent(inspect.getsource(dispatch)))):
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            continue
        path = node.value
        if path.startswith(("/", "^/")):
            if "(" in path or path.startswith("^"):
                matched = [p for p in examples if re.fullmatch(path, p)]
                if not matched:
                    raise AssertionError("Add a route example for " + path)
                paths.update(matched)
            else:
                paths.add(path)
    return paths


class Readers(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "index.html").write_text("example report")
        (self.root / "actions.json").write_text(json.dumps({"actions": {
            "example": {"title": "Example", "aap": {"type": "job", "name": "Example"},
                        "who": ["action-only"], "vars": {}}}}))

    def configure(self, **settings):
        self.cfg = sp.Config(dict(PORTAL_DATA=str(self.root), PORTAL_REPORTS=str(self.root),
                                  PORTAL_ACTIONS=str(self.root / "actions.json"), PORTAL_NETAPP="0",
                                  PORTAL_LDAP_BASE="DC=corp,DC=example,DC=mil", **settings))
        self.portal = sp.Portal(self.cfg, start_ad=False)
        self.handler = sp.make_handler(self.cfg, self.portal, STATIC)

    def request(self, path="/reports/", cn=OUTSIDER, method="GET", proxied=True):
        # nginx strips the configured /portal/ prefix and supplies the certificate headers.
        req = object.__new__(self.handler)
        req.path, req.command = path, method
        req.headers = {"X-Forwarded-Proto": "https"} if proxied else {}
        if cn:
            req.headers.update({sp.VERIFY_HEADER: "SUCCESS", sp.DN_HEADER: "CN=" + cn})
        req.client_address = ("192.0.2.1" if proxied else "127.0.0.1", 1234)
        req.request_version, req.requestline = "HTTP/1.0", method + " " + path
        req.wfile = io.BytesIO()
        getattr(req, "do_" + method)()
        headers, body = req.wfile.getvalue().split(b"\r\n\r\n", 1)
        return int(headers.split()[1]), body.decode()

    def test_old_wall_address_needs_the_readers_list_only(self):
        """1.189.1: the deploy check SA-PORTAL-48 opens /wall as a listed reader; a locked VI & NetApp must not fail it"""
        self.configure(PORTAL_PAGE_ACCESS_ENFORCE=True, PORTAL_READERS=["TEST.CHECK.0000000001"])
        self.assertEqual(self.request("/ops", cn="TEST.CHECK.0000000001")[0], 403)
        self.assertEqual(self.request("/wall", cn="TEST.CHECK.0000000001")[0], 302)
        self.assertEqual(self.request("/wall", cn=OUTSIDER)[0], 403)

    def test_open_default_and_independent_action_rules(self):
        self.configure(PORTAL_REQUESTERS=["admin"])
        self.assertEqual(self.request(), (200, "example report"))
        self.assertEqual(self.request(cn=None)[0], 403)
        self.assertEqual(self.cfg.reader_match(OUTSIDER), "any verified card")
        self.assertEqual(self.portal.mine(OUTSIDER), [])
        self.assertIn("<b>Access</b> &mdash; view (any verified card)", self.request("/approvals")[1])

    def test_a_viewer_sees_actions_but_never_runs_them(self):
        """1.130.0: run groups set, no reader list - a viewer opens an action: 200, no Run button; a launch POST is refused"""
        with patch.object(sp, "site_ad_groups", None):
            self.configure(PORTAL_REQUESTER_GROUPS=["Example-Runners"], PORTAL_REQUESTERS=["admin"])
        code, page = self.request("/actions/example")
        self.assertEqual(code, 200)
        self.assertNotIn('id="go"', page)
        self.assertIn("Not for you", page)
        tok = self.portal.token(OUTSIDER)
        req_body = "portal-token=%s&portal-sig=x" % tok
        req = object.__new__(self.handler)
        req.path, req.command = "/actions/example", "POST"
        req.headers = {"X-Forwarded-Proto": "https", sp.VERIFY_HEADER: "SUCCESS", sp.DN_HEADER: "CN=" + OUTSIDER,
                       "Content-Type": "application/x-www-form-urlencoded", "Content-Length": str(len(req_body)),
                       "Origin": "https://portal.corp.example.mil", "Host": "portal.corp.example.mil"}
        req.client_address = ("192.0.2.1", 1234)
        req.request_version, req.requestline = "HTTP/1.0", "POST /actions/example"
        req.rfile, req.wfile = io.BytesIO(req_body.encode()), io.BytesIO()
        sent = []
        real_launch = self.portal.launch

        def spy(*a, **k):
            code, out = real_launch(*a, **k)
            sent.append((code, out))
            return code, out
        with patch.object(self.portal, "launch", spy):
            req.do_POST()
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], 403, sent[0])               # refused by the run list, before AAP
        self.assertIn("not", json.dumps(sent[0][1]).lower())
        self.assertEqual(self.request("/api/actions/example", method="POST")[0], 403)
        code, page = self.request("/actions/example", cn="action-only")   # the action's own runner still sees Run
        self.assertIn('id="go"', page)

    def test_ad_diagnostic_on_the_refusal(self):
        """1.130.0: the refused person sees what the portal knows of AD - read yes / no (why), each group found and how many,
        the card matched yes / no - never member names, accounts or DCs; the /api answer carries the same as JSON"""
        import test_ad_groups as TA

        class Directory(FakeConn):
            def search(self, base, flt, scope, attributes=None, **kw):
                ups = re.findall(r"\(userPrincipalName=([^)]+)\)", flt) if "objectCategory=person" in flt and "memberOf" not in flt else []
                if ups:
                    self.searches.append((base, flt))
                    import fnmatch
                    hits = [u for u, a in TA.USERS.items() if any(fnmatch.fnmatchcase(a["upn"], x) for x in ups)]   # the LDAP filter's * as AD reads it
                    return self._set([{"dn": u, "attributes": {"userPrincipalName": TA.USERS[u]["upn"], "userAccountControl": TA.USERS[u]["uac"],
                                                                       "objectGUID": TA.guid(u), "sAMAccountName": "acct%d" % i}}
                                      for i, u in enumerate(hits) if not TA.USERS[u]["uac"] & 2])
                return FakeConn.search(self, base, flt, scope, attributes, **kw)
        self.configure(PORTAL_READERS=["reader"], PORTAL_READER_GROUPS=["Platform-Leads", "No-Such-Group"], PORTAL_ACCESS_CONTACT="<Desk>")
        groups = self.cfg.ad_groups
        # AD down
        groups.reader.opener = opener(down=True)
        groups.refresh()
        code, page = self.request(cn="OPERATOR.SAM.2345678901")
        self.assertEqual(code, 403)
        self.assertIn("AD read: <b>no</b> (no DC answered)", page)
        self.assertNotIn("dc01", page)
        # AD read: a group found with its count, one not found; a card with an account but in no reader group: matched yes
        conn = Directory(disabled_filter=False)
        groups.reader.opener = opener(conn)
        groups.refresh()
        code, page = self.request(cn="OPERATOR.SAM.2345678901")
        self.assertEqual(code, 403)
        self.assertIn("AD read: <b>yes</b>", page)
        self.assertRegex(page, r"readers group <b>Platform-Leads</b>: found yes, \d+ members")
        self.assertIn("readers group <b>No-Such-Group</b>: found no", page)
        self.assertIn("Your card matched an AD account: <b>yes</b>", page)
        for u in TA.USERS:                                       # never a member's name or account
            self.assertNotIn(u.split(",")[0][3:], page)
            self.assertNotIn(TA.USERS[u]["upn"], page)
        n = len(conn.searches)
        self.request(cn="OPERATOR.SAM.2345678901")              # cached: no second lookup within 5 minutes
        self.assertEqual(len(conn.searches), n)
        # a card with no AD account
        code, page = self.request(cn="NOBODY.1111111111")
        self.assertIn("Your card matched an AD account: <b>no</b>", page)
        # the /api answer: the same, as JSON, escaped by JSON
        code, body = self.request("/api/me", cn="NOBODY.1111111111")
        self.assertEqual(code, 403)
        d = json.loads(body)
        self.assertEqual((d["ad"]["read"], d["ad"]["card"]), (True, False))
        self.assertEqual(sorted((g["name"], g["found"]) for g in d["ad"]["groups"]), [("No-Such-Group", False), ("Platform-Leads", True)])
        # escaped: a hostile CN never lands raw
        code, page = self.request(cn='X<script>.1111111111')
        self.assertNotIn("<script>", page)

    def test_named_access_and_implied_roles(self):
        self.configure(PORTAL_READERS=["reader"], PORTAL_REQUESTERS=["admin"], PORTAL_APPROVERS=["approver"])
        for cn, grant in [("reader", "view (portal_viewers)"), ("admin", "run (portal_runners)"), ("approver", "approve (portal_approvers)")]:
            self.assertEqual(self.request(cn=cn)[0], 200)
            code, page = self.request("/approvals", cn)
            self.assertEqual(code, 200)
            self.assertIn("<b>Access</b> &mdash; " + grant, page)
        self.assertEqual(self.portal.mine("reader"), [])
        self.assertNotIn("reader", self.cfg.approvers)
        self.assertEqual(self.request(cn="action-only")[0], 403)
        self.assertEqual(self.request()[0], 403)

    def test_kept_groups_and_names_only_during_outages(self):
        self.configure(PORTAL_READERS=["reader"], PORTAL_REQUESTERS=["admin"], PORTAL_APPROVERS=["approver"],
                       PORTAL_READER_GROUPS=[dn("Platform-Leads")], PORTAL_REQUESTER_GROUPS=["AAP-Operators"],
                       PORTAL_APPROVER_GROUPS=["AAP-Approvers"])
        groups = self.cfg.ad_groups
        roles = {"EXAMPLE.PERSON.6789012345": "portal_view_groups", "EXAMPLE.PERSON.2345678901": "portal_run_groups"}
        for state in ("startup", "fresh", "failed", "expired"):
            with self.subTest(state=state):
                if state == "fresh":
                    groups.reader.opener = opener(FakeConn(disabled_filter=False))
                    groups.refresh()
                elif state == "expired":
                    groups.reader.opener = opener()
                    groups.refresh()
                    groups.last["at"] -= groups.seconds + 121
                elif state == "failed":
                    groups.reader.opener = opener(down=True)
                    groups.refresh()
                for cn in ("reader", "admin", "approver"):
                    self.assertEqual(self.request(cn=cn)[0], 200)
                for cn, setting in roles.items():
                    self.assertEqual(self.request(cn=cn)[0], 200 if state == "fresh" else 403)
                    self.assertEqual(self.cfg.reader_match(cn), setting if state == "fresh" else "")
                code, page = self.request(cn="EXAMPLE.PERSON.5678901234")  # disabled even if returned by the DC
                self.assertEqual(code, 403)
                self.assertIn("<b>Access</b> &mdash; checked", page)
                ad = {"startup": "AD not read.", "fresh": "AD read.", "expired": "The last AD read expired.",
                      "failed": "The last AD read failed."}
                self.assertIn(ad[state], page)
                self.assertEqual("Only card names" in page, state != "fresh")
                if state == "fresh":
                    own = self.request("/approvals", "EXAMPLE.PERSON.6789012345")[1]
                    self.assertIn("view (portal_view_groups / %s)" % dn("Platform-Leads"), own)
                    self.assertIn("approve (portal_approve_groups / AAP-Approvers)", own)
                    self.assertNotIn("run (portal_run_groups / AAP-Operators)", own)

    def test_group_only_and_implied_approver_group(self):
        self.configure(PORTAL_READER_GROUPS=["AAP-Operators"], PORTAL_APPROVER_GROUPS=["AAP-Approvers"])
        self.assertEqual(self.request()[0], 403)
        self.cfg.ad_groups.reader.opener = opener()
        self.cfg.ad_groups.refresh()
        for cn, setting in [("EXAMPLE.PERSON.2345678901", "portal_view_groups"), ("EXAMPLE.PERSON.6789012345", "portal_approve_groups")]:
            self.assertEqual(self.cfg.reader_match(cn), setting)
            self.assertEqual(self.request(cn=cn)[0], 200)
        self.assertEqual(self.request()[0], 403)
        with patch.object(sp, "site_ad_groups", None):
            self.configure(PORTAL_READER_GROUPS=["Example-Readers"])
        code, page = self.request()
        self.assertEqual(code, 403)
        self.assertIn("Only card names", page)

    def test_all_routes_and_kiosk(self):
        for banner in (False, True):
            self.configure(PORTAL_PAGE_ACCESS_ENFORCE=True, PORTAL_READERS=["reader"], PORTAL_BANNER={"on": banner, "text": "Example"})
            code, page = self.request()
            self.assertEqual(code, 403)
            assets = set(re.findall(r'(?:src|href)="/portal([^"]+)"', page))
            expected = {"/static/portal.css"}
            if banner:
                expected.add("/static/banner.css")
            self.assertEqual(assets, expected)
            gets = router_paths(self.handler.do_GET)
            gets.update("/static/" + p.name for p in STATIC.iterdir() if p.is_file())
            gets.update(("/wall?kiosk=1", "/api/wall", "/reports/wall/?kiosk=1", "/new-route"))
            for method, paths in [("GET", gets), ("HEAD", gets), ("POST", router_paths(self.handler.do_POST) | assets | {"/new-route"})]:
                for path in sorted(paths):
                    with self.subTest(method=method, path=path, banner=banner):
                        allowed = method != "POST" and path in assets
                        code, body = self.request(path, method=method)
                        self.assertEqual(code, 200 if allowed else 403)
                        if method == "HEAD":
                            self.assertEqual(body, "")
                        elif not allowed:
                            self.assertIn(MESSAGE, body)
            self.assertEqual(self.request("/healthz", cn=None)[0], 403)
            self.assertEqual(self.request("/healthz", cn=None, proxied=False)[0], 200)

    def test_disabled_ops_action_before_page_enforcement(self):
        self.configure(PORTAL_OPS_ACTIONS="0", PORTAL_READERS=["reader"])
        for cn in (None, OUTSIDER, "reader"):
            self.assertEqual(self.request("/api/ops/action", cn=cn, method="POST")[0], 404)

    def test_ops_action_off_for_all_readers(self):
        self.configure(PORTAL_PAGE_ACCESS_ENFORCE=True, PORTAL_OPS_ACTIONS="0", PORTAL_READERS=["reader"],
                       PORTAL_REQUESTERS=["runner"], PORTAL_ADMINS=["admin"])
        # Entry and page-access checks run before feature-flag 404s.
        for cn, expected in ((None, 403), (OUTSIDER, 403), ("reader", 403), ("runner", 403), ("admin", 404)):
            with self.subTest(phase="before_grant", cn=cn):
                code, body = self.request("/api/ops/action", cn=cn, method="POST")
                self.assertEqual(code, expected)
                if expected == 404:
                    self.assertEqual(json.loads(body)["error"], "Actions off (portal_ops_actions)")
        grant_pages(self.cfg, ["ops"], ["reader", "runner"])
        for cn, expected in ((None, 403), (OUTSIDER, 403), ("reader", 404), ("runner", 404), ("admin", 404)):
            with self.subTest(phase="after_grant", cn=cn):
                code, body = self.request("/api/ops/action", cn=cn, method="POST")
                self.assertEqual(code, expected)
                if expected == 404:
                    self.assertEqual(json.loads(body)["error"], "Actions off (portal_ops_actions)")

    def test_refusal_escapes_identity_and_contact_and_logs_hourly(self):
        self.configure(PORTAL_READERS=["reader"], PORTAL_ACCESS_CONTACT="<Example Desk>")
        self.portal.log.add = Mock()
        with patch.object(sp.time, "monotonic", return_value=100) as clock:
            code, page = self.request()
            self.assertEqual(code, 403)
            self.assertIn(MESSAGE + " Ask &lt;Example Desk&gt; to add you.", page)
            self.assertIn("UNLISTED.&lt;reader&gt;&amp;&quot;", page)
            self.assertNotIn(OUTSIDER, page)
            for lists in ("view (portal_viewers, portal_view_groups)", "run (portal_runners, portal_run_groups)",
                          "approve (portal_approvers, portal_approve_groups)", "admin (portal_admins, portal_admin_groups)",
                          "template run and approve groups", "AD not read."):
                self.assertIn(lists, page)
            self.request("/api/me")
            self.request(cn="OTHER.1111111111")
            self.request(cn="RENAMED.1111111111")
            clock.return_value += 3599
            self.request("/wall?kiosk=1")
            clock.return_value += 1
            self.request("/jobs")
        self.assertEqual([call.args[0]["user"] for call in self.portal.log.add.call_args_list], [OUTSIDER, "OTHER.1111111111", OUTSIDER])



class LdapAssert(unittest.TestCase):
    """1.130.0 (field finding): AD groups with no domain controller to ask fail the deploy (Check and Run)"""

    def test_the_condition(self):
        import yaml
        import jinja2
        tasks = yaml.safe_load(open(Path(sp.__file__).parent.parent / "tasks" / "main.yml", encoding="utf-8"))
        t = [x for x in tasks if x.get("name") == "Settings | AD groups need a domain controller to ask"][0]
        self.assertNotIn("when", t)                                   # Check and Run alike
        self.assertIn("no domain controller to ask", t["ansible.builtin.assert"]["fail_msg"])
        cond = jinja2.Environment().compile_expression(t["ansible.builtin.assert"]["that"].strip())
        # 1.133.0: the new names (the old ones are mapped to them before this check), and the admin groups too
        base = {"portal_view_groups": [], "portal_approve_groups": [], "portal_run_groups": [], "portal_admin_groups": [],
                "_portal_ldap_servers": [], "portal_ldap_domain": ""}
        cases = [({}, True), ({"portal_run_groups": ["Ops"]}, False), ({"portal_view_groups": ["R"]}, False), ({"portal_admin_groups": ["Adm"]}, False),
                 ({"portal_approve_groups": ["A"], "portal_ldap_domain": "corp.example.mil"}, True),
                 ({"portal_approve_groups": ["A"], "_portal_ldap_servers": [{"name": "dc01.corp.example.mil"}]}, True),
                 ({"portal_approve_groups": ["A"], "portal_ldap_domain": "  "}, False)]
        for change, ok in cases:
            with self.subTest(change=change):
                self.assertEqual(bool(cond(**dict(base, **change))), ok)

if __name__ == "__main__":
    unittest.main()
