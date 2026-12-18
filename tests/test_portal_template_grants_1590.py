#!/usr/bin/env python3
"""1.159.0: per-template people - a portal grant scoped to chosen AAP templates ("Only these templates").

Proves the access-control claims server-side: Run / Approve on the picked templates only (form, JSON API, approvals),
never View / Reports / portal-wide roles; a renamed template or a stale AAP list gives nothing; expiry stops it at once;
AD down pauses a GUID-picked person; the maker gets nothing (self-grant off); an actions.yml who list counts it; the
store keeps scoped grants scoped across a reload and drops anything odd; the person sheet saves in one write."""
import contextlib
import html
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import unittest
from urllib.parse import urlencode

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path[:0] = [
    str(ROOT / "plugins" / "module_utils"),
    str(ROOT / "plugins" / "filter"),
    str(ROOT / "roles" / "site_portal_stack" / "files"),
    str(HERE),
]

from test_ad_groups import opener  # noqa: E402
import test_portal_access_tab as base  # noqa: E402
import portal_grants  # noqa: E402
import site_portal as sp  # noqa: E402

ADMIN, ADMIN_GUID = base.ADMIN, base.ADMIN_GUID
ALICE, ALICE_GUID = base.ALICE, base.ALICE_GUID          # not a portal viewer: a template grant is all she has
BOB, BOB_GUID = base.BOB, base.BOB_GUID                  # a portal viewer only
CAROL = base.CAROL
JOB, FLOW = base.JOB, base.FLOW
DISK = "Disk - clean up"
FLOW2 = "Second workflow"
WHO_JOB = "Linux - patch servers"


class FakeAap(base.FakeAap):
    """Two job templates and two workflows (both with an approval step) + a who-list job."""

    def __init__(self):
        super().__init__()
        self.names = {"jt_1": JOB, "wf_2": FLOW, "jt_3": DISK, "wf_4": FLOW2, "jt_5": WHO_JOB}

    def call(self, method, url, body=None):
        path = url.split("?")[0]
        if method == "GET":
            for key, name in self.names.items():
                kind = "workflow_job_templates" if key.startswith("wf_") else "job_templates"
                if path == "%s/%s/" % (kind, key.split("_")[1]):
                    return 200, {"id": int(key.split("_")[1]), "name": name}
            if path in ("job_templates/", "workflow_job_templates/"):
                pref = "wf_" if path.startswith("workflow") else "jt_"
                rows = [{"id": int(k.split("_")[1]), "name": n, "description": "", "summary_fields": {
                    "organization": {"name": "Default"}, "labels": {"count": 1, "results": [{"name": "portal"}]}}}
                    for k, n in self.names.items() if k.startswith(pref)]
                return 200, {"count": len(rows), "results": rows}
            if path == "workflow_job_template_nodes/":
                return 200, {"count": 2, "results": [
                    {"workflow_job_template": 2, "summary_fields": {"unified_job_template": {"unified_job_type": "workflow_approval"}}},
                    {"workflow_job_template": 4, "summary_fields": {"unified_job_template": {"unified_job_type": "workflow_approval"}}}]}
        return super().call(method, url, body)


class TemplateGrantTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        act_path = self.root / "actions.json"
        act_path.write_text(json.dumps({"actions": {
            "health": {"title": JOB, "aap": {"name": JOB, "type": "job"}, "vars": {}},
            "deploy": {"title": FLOW, "aap": {"name": FLOW, "type": "workflow"}, "vars": {}},
            "disk": {"title": DISK, "aap": {"name": DISK, "type": "job"}, "vars": {}},
            "flow2": {"title": FLOW2, "aap": {"name": FLOW2, "type": "workflow"}, "vars": {}},
            "patch": {"title": WHO_JOB, "aap": {"name": WHO_JOB, "type": "job"}, "vars": {}, "who": [CAROL]},
        }}))
        self.now = 1796116800.0
        self.ldap_conn = base.RichDirectory()
        self.api = FakeAap()
        self.cfg = sp.Config({
            "PORTAL_ACTIONS": str(act_path),
            "PORTAL_DATA": str(self.root),
            "PORTAL_AAP_URL": "http://127.0.0.1:9",
            "PORTAL_LDAP_BASE": "DC=corp,DC=example,DC=mil",
            "PORTAL_LDAP_LOGIN": json.dumps({"user": "svc_ldap", "password": "secret-password"}),
            "PORTAL_READERS": [base.VIEWER, BOB, CAROL],
            "PORTAL_REQUESTERS": [CAROL],
            "PORTAL_APPROVERS": [CAROL],
            "PORTAL_ADMINS": [ADMIN],
            "PORTAL_ADMIN_GROUPS": [base.ADMIN_GROUP],
            "PORTAL_SELF_APPROVAL": "0",
            "PORTAL_ACCESS_ALLOW_SELF_GRANT": "0",
            "PORTAL_AD": "0",
            "PORTAL_NETAPP": "0",
        })
        self.aap = sp.Aap(self.cfg, self.api)
        self.aap.ids = {"health": (1, ""), "deploy": (2, ""), "disk": (3, ""), "flow2": (4, ""), "patch": (5, "")}
        self.portal = sp.Portal(self.cfg, self.aap, start_ad=False)
        self.portal.refresh = lambda: None
        self.portal.wf_info = {77: {"wj": {"workflow_job_template": 2, "name": FLOW}}}
        self.cfg.grant_store.now_fn = lambda: self.now
        self.cfg.ad_groups.reader.opener = opener(self.ldap_conn)
        self.cfg.ad_groups.refresh()
        self.portal.admin_catalog.read(force=True)
        self.handler = sp.make_handler(self.cfg, self.portal, Path(sp.__file__).parent / "static")

    http = base.AccessTabTests.http

    def grant(self, who, guid, run=(), approve=(), expiry="8h", until="", actor=ADMIN, names=None):
        form = {"op": "grant-add", "where": "templates", "target_type": "person", "subject": who, "object_guid": guid,
                "t_run": list(run), "t_approve": list(approve), "expiry": expiry, "reason": "CHG0012345 test"}
        if until:
            form["until"] = until
        for key in set(run) | set(approve):
            form["tn_" + key] = (names or self.api.names)[key]
        return self.http("/admin", actor, form=form)

    def launch(self, who, action):
        return self.http("/api/actions/" + action, who, body={"vars": {}})[0]

    # -- Run on the picked templates only -------------------------------------------------------------------------------
    def test_scoped_run_gives_that_template_only(self):
        self.assertEqual(self.launch(ALICE, "health"), 403)
        code, body, hdrs = self.grant(ALICE, ALICE_GUID, run=["jt_1"])
        self.assertEqual(code, 303, body)
        self.assertIn("tab=grants", hdrs)
        self.assertEqual(self.launch(ALICE, "health"), 201)
        self.assertEqual(self.launch(ALICE, "disk"), 403)
        self.assertEqual(self.launch(ALICE, "deploy"), 403)
        # the form POST path too
        self.assertEqual(self.http("/actions/disk", ALICE, form={})[0], 403)
        # never a portal-wide role, never View: Reports, Operations, the wall stay closed
        self.assertFalse(self.cfg.viewer_133(ALICE))
        self.assertFalse(self.cfg.has_runner(ALICE))
        self.assertFalse(self.cfg.has_approver(ALICE))
        self.assertFalse(self.cfg.admin_allowed(ALICE))
        self.assertEqual(self.cfg.grant_store.matching_grants(self.cfg, ALICE), [])
        self.assertTrue(self.cfg.template_member(ALICE, "run_groups"))
        self.assertFalse(self.cfg.template_member(ALICE, "approve_groups"))
        self.assertEqual(self.http("/actions/health", ALICE)[0], 200)
        self.assertEqual(self.http("/actions/disk", ALICE)[0], 403)
        for path in ("/reports/", "/ops/vi-netapp", "/admin", "/hosts"):
            self.assertIn(self.http(path, ALICE)[0], (403, 404), path)
        # the Actions page lists that template only
        self.assertEqual([a["name"] for a in self.portal.mine(ALICE)], ["health"])
        # the API launch of another template is refused too and logged
        refused = [r for r in self.portal.log.read() if r.get("event") == "refused" and r.get("user") == ALICE]
        self.assertTrue(refused)

    def test_who_list_action_counts_a_template_grant_not_a_portal_wide_run(self):
        self.assertEqual(self.launch(BOB, "patch"), 403)
        self.assertEqual(self.grant(BOB, BOB_GUID, run=["jt_5"])[0], 303)
        self.assertEqual(self.launch(BOB, "patch"), 201)
        self.assertEqual(self.launch(BOB, "health"), 403)

    # -- Approve ---------------------------------------------------------------------------------------------------------
    def test_scoped_approve_decides_that_workflow_only(self):
        self.assertEqual(self.http("/api/approvals/7/approve", BOB, body={})[0], 403)
        # Approve on a job template (no approval step) is refused when the grant is made
        code, body, _ = self.grant(BOB, BOB_GUID, approve=["jt_1"])
        self.assertEqual(code, 400, body)
        self.assertIn("approval step", body)
        # Approve on the OTHER workflow: approval 7 (workflow 2) stays refused
        self.assertEqual(self.grant(BOB, BOB_GUID, approve=["wf_4"])[0], 303)
        self.assertTrue(self.cfg.template_member(BOB, "approve_groups"))
        self.assertIn(self.http("/api/approvals/7/approve", BOB, body={})[0], (403, 404))   # not visible to him: refused
        self.assertEqual(self.grant(BOB, BOB_GUID, approve=["wf_2"])[0], 303)
        self.assertEqual(self.http("/api/approvals/7/approve", BOB, body={})[0], 200)
        # an Approve grant gives no Run on it
        self.assertEqual(self.launch(BOB, "deploy"), 403)

    def test_approve_on_a_workflow_without_an_approval_step_never_counts(self):
        self.assertEqual(self.grant(BOB, BOB_GUID, approve=["wf_2"])[0], 303)
        rows = dict(self.portal.admin_catalog.rows)
        rows["wf_2"] = dict(rows["wf_2"], approval=False)
        self.portal.admin_catalog.rows = rows
        self.assertEqual(self.cfg.template_grant_keys(BOB, "approve"), {})

    # -- stale: renamed, gone, AAP list not current --------------------------------------------------------------------
    def test_renamed_template_or_stale_list_gives_nothing(self):
        self.assertEqual(self.grant(ALICE, ALICE_GUID, run=["jt_1"])[0], 303)
        self.assertEqual(self.cfg.template_grant_keys(ALICE, "run"), {"jt_1": JOB})
        self.api.names["jt_1"] = "Daily health v2"
        self.portal.admin_catalog.read(force=True)
        self.assertEqual(self.cfg.template_grant_keys(ALICE, "run"), {})
        self.assertNotEqual(self.launch(ALICE, "health"), 201)
        self.api.names["jt_1"] = JOB
        self.portal.admin_catalog.read(force=True)
        self.assertEqual(self.cfg.template_grant_keys(ALICE, "run"), {"jt_1": JOB})
        # the list read more than 15 minutes ago (and no fresh read): nothing
        cat = self.portal.admin_catalog
        cat.mono = time.monotonic() - 2000
        cat.read = lambda force=False: (cat.rows, cat.error, cat.at)
        self.assertEqual(self.cfg.template_grant_keys(ALICE, "run"), {})
        self.assertEqual(self.launch(ALICE, "health"), 403)

    def test_grant_refused_when_list_not_current_or_name_changed(self):
        code, body, _ = self.grant(ALICE, ALICE_GUID, run=["jt_1"], names={"jt_1": "Something else"})
        self.assertEqual(code, 400)
        self.assertIn("now named", body)
        code, body, _ = self.grant(ALICE, ALICE_GUID, run=["jt_99"], names={"jt_99": "Nope"})
        self.assertEqual(code, 400)
        cat = self.portal.admin_catalog
        cat.error = "AAP did not answer"
        cat.read = lambda force=False: (cat.rows, cat.error, cat.at)
        code, body, _ = self.grant(ALICE, ALICE_GUID, run=["jt_1"])
        self.assertEqual(code, 400)
        self.assertIn("not current", body)
        self.assertEqual(self.cfg.grant_store.active_template_grants(), [])

    # -- expiry, AD down, self-grant -------------------------------------------------------------------------------------
    def test_expired_grant_stops_at_once(self):
        self.assertEqual(self.grant(ALICE, ALICE_GUID, run=["jt_1"], expiry="8h")[0], 303)
        self.assertEqual(self.launch(ALICE, "health"), 201)
        self.now += 8 * 3600 + 1
        self.assertEqual(self.launch(ALICE, "health"), 403)
        ev = [a for a in self.cfg.grant_store.audit.read() if a.get("event") == "portal_grant_expired"]
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0]["scope"], "templates")

    def test_date_expiry(self):
        code, body, _ = self.grant(ALICE, ALICE_GUID, run=["jt_1"], expiry="date", until="2026-12-03")
        self.assertEqual(code, 303, body)
        g = self.cfg.grant_store.active_template_grants()[0]
        self.assertEqual(g["until"], "2026-12-03")
        self.assertEqual(g["expiry"], "none")
        self.assertEqual(self.launch(ALICE, "health"), 201)
        self.now = g["expires_at_ts"] + 1
        self.assertEqual(self.launch(ALICE, "health"), 403)
        for bad in ("2026-11-01", "2026-13-40", "next week", "2030-01-01"):
            self.assertEqual(self.grant(ALICE, ALICE_GUID, run=["jt_1"], expiry="date", until=bad)[0], 400, bad)

    def test_ad_down_pauses_a_guid_picked_person(self):
        self.assertEqual(self.grant(ALICE, ALICE_GUID, run=["jt_1"])[0], 303)
        self.assertEqual(self.launch(ALICE, "health"), 201)

        def down(*_a, **_k):
            raise OSError("AD unreachable")
        self.cfg.ad_groups.reader.opener = down
        self.cfg.ad_groups.__dict__.get("_accts", {}).clear()
        self.assertEqual(self.cfg.template_grant_keys(ALICE, "run"), {})
        self.assertEqual(self.launch(ALICE, "health"), 403)

    def test_maker_gets_nothing_from_own_template_grant(self):
        self.assertEqual(self.launch(ADMIN, "health"), 403)
        self.assertEqual(self.grant("jane.doe", ADMIN_GUID, run=["jt_1"])[0], 303)
        self.assertTrue(self.cfg.grant_store.active_template_grants()[0]["self_grant"])
        self.assertEqual(self.cfg.template_grant_keys(ADMIN, "run"), {})
        # with self-grant on, the same grant counts (it is a real grant, not a dead record)
        self.cfg.access_allow_self_grant = True
        self.assertEqual(self.cfg.template_grant_keys(ADMIN, "run"), {"jt_1": JOB})
        self.cfg.access_allow_self_grant = False
        self.assertEqual(self.launch(ADMIN, "health"), 403)

    def test_non_admin_cannot_grant(self):
        code, _body, _ = self.grant(ALICE, ALICE_GUID, run=["jt_1"], actor=BOB)
        self.assertEqual(code, 403)
        self.assertEqual(self.cfg.grant_store.active_template_grants(), [])

    # -- the store ---------------------------------------------------------------------------------------------------
    def test_store_keeps_scoped_grants_scoped_and_drops_odd_ones(self):
        self.assertEqual(self.grant(ALICE, ALICE_GUID, run=["jt_1"], approve=["wf_2"])[0], 303)
        again = portal_grants.GrantStore(str(self.root), now_fn=lambda: self.now)
        tg = again.active_template_grants()
        self.assertEqual(len(tg), 1)
        self.assertEqual(again.active_grants(), [])
        self.assertEqual(tg[0]["scope"], "templates")
        self.assertEqual([(t["key"], t["run"], t["approve"]) for t in tg[0]["templates"]], [("jt_1", True, False), ("wf_2", False, True)])
        # a hand-edited file: inconsistent role summary / Admin on a template grant, Approve on a job template, a bad key - dropped, never widened
        path = self.root / "portal-grants.json"
        doc = json.loads(path.read_text())
        g = doc["template_grants"][0]
        doc["template_grants"] = [
            dict(g, id="g_admin", roles=["run", "admin"]),
            dict(g, id="g_view", roles=["view"]),
            dict(g, id="g_badkey", templates=[{"key": "all", "name": "x", "run": True}]),
            dict(g, id="g_jtappr", templates=[{"key": "jt_1", "name": JOB, "run": False, "approve": True}]),
            dict(g, id="g_ok"),
        ]
        path.write_text(json.dumps(doc))
        again = portal_grants.GrantStore(str(self.root), now_fn=lambda: self.now)
        self.assertEqual([x["id"] for x in again.active_template_grants()], ["g_ok"])
        self.assertEqual(again.active_grants(), [])
        # a 1.157.0 reader (only "grants") sees nothing of them: the file still loads, nothing widens
        self.assertEqual(json.loads(path.read_text())["grants"], [])

    def test_portal_wide_grant_and_remove_still_work_alongside(self):
        self.assertEqual(self.grant(ALICE, ALICE_GUID, run=["jt_1"])[0], 303)
        gid = self.cfg.grant_store.active_template_grants()[0]["id"]
        code, body, _ = self.http("/admin", ADMIN, form={"op": "grant-remove", "grant_id": gid, "reason": "End access"})
        self.assertEqual(code, 303, body)
        self.assertEqual(self.launch(ALICE, "health"), 403)
        ev = [a for a in self.cfg.grant_store.audit.read() if a.get("event") == "portal_grant_removed"]
        self.assertEqual(ev[0]["templates"][0]["key"], "jt_1")
        # Activity lists the grant lines
        code, page, _ = self.http("/admin?tab=activity", ADMIN)
        self.assertEqual(code, 200)
        self.assertIn("only on: Daily health (Run)", page)

    # -- the person sheet ---------------------------------------------------------------------------------------------
    def test_person_sheet_saves_adds_and_drops_in_one_write(self):
        self.assertEqual(self.grant(BOB, BOB_GUID, run=["jt_1", "jt_3"])[0], 303)
        g = self.cfg.grant_store.active_template_grants()[0]
        rev = str(self.cfg.grant_store.revision())
        form = {"op": "grant-sheet", "target_type": "person", "subject": BOB, "object_guid": BOB_GUID,
                "revision_grants": rev, "had": ["%s|jt_1|run" % g["id"], "%s|jt_3|run" % g["id"]],
                "tick": ["jt_1|run", "wf_2|approve"], "tn_wf_2": FLOW, "expiry": "1d", "reason": "CHG0099 sheet"}
        saves = self.cfg.grant_store.revision()
        code, body, hdrs = self.http("/admin", ADMIN, form=form)
        self.assertEqual(code, 303, body)
        self.assertIn("acc-sheet", hdrs)
        self.assertEqual(self.cfg.grant_store.revision(), saves + 1)          # one write
        self.assertEqual(self.launch(BOB, "health"), 201)
        self.assertEqual(self.launch(BOB, "disk"), 403)
        self.assertEqual(self.http("/api/approvals/7/approve", BOB, body={})[0], 200)
        events = [a.get("event") for a in self.cfg.grant_store.audit.read(limit=3)]
        self.assertIn("portal_grant_changed", events)
        # the same (old) sheet again: refused - another change came first
        code, body, _ = self.http("/admin", ADMIN, form=form)
        self.assertEqual(code, 400)
        self.assertIn("Access changed", body)
        # a drop of someone else's grant is refused
        self.assertEqual(self.grant(ALICE, ALICE_GUID, run=["jt_1"])[0], 303)
        other = next(x for x in self.cfg.grant_store.active_template_grants() if x["subject"] == ALICE)
        code, body, _ = self.http("/admin", ADMIN, form=dict(form, revision_grants=str(self.cfg.grant_store.revision()),
                                                           had=["%s|jt_1|run" % other["id"]], tick=[]))
        self.assertEqual(code, 400)
        self.assertIn("not this person", body)
        self.assertEqual(self.launch(ALICE, "health"), 201)

    # -- gate 1590 fixes ----------------------------------------------------------------------------------------------
    def test_gate_grant_is_bound_to_its_aap_controller(self):
        self.assertEqual(self.grant(ALICE, ALICE_GUID, run=["jt_1"])[0], 303)
        self.assertTrue(self.cfg.grant_store.active_template_grants()[0]["controller"])
        self.assertEqual(self.launch(ALICE, "health"), 201)
        self.cfg.aap_url = "https://aap2.corp.example.mil"
        self.assertEqual(self.cfg.template_grant_keys(ALICE, "run"), {})

    def test_gate_scoped_row_without_guid_or_controller_is_dropped(self):
        self.assertEqual(self.grant(ALICE, ALICE_GUID, run=["jt_1"])[0], 303)
        path = self.root / "portal-grants.json"
        doc = json.loads(path.read_text())
        g = doc["template_grants"][0]
        doc["template_grants"] = [dict(g, id="g_noguid", object_guid=""), dict(g, id="g_noctl", controller="")]
        path.write_text(json.dumps(doc))
        again = portal_grants.GrantStore(str(self.root), now_fn=lambda: self.now)
        self.assertEqual(again.active_template_grants(), [])

    def sheet_ticks(self, page):
        model = json.loads(html.unescape(re.search(r'data-model="([^"]+)"', page)[1]))
        return [gid + "|" + pair.replace("/", "|") for person in model["subjects"] if person["object_guid"] == BOB_GUID
                for pair, ids in person["direct"].items() for gid in ids]

    def test_gate_sheet_untick_drops_every_grant_that_gives_it(self):
        self.assertEqual(self.grant(BOB, BOB_GUID, approve=["wf_2"])[0], 303)
        self.assertEqual(self.grant(BOB, BOB_GUID, approve=["wf_2"], run=["jt_1"])[0], 303)
        code, page, _ = self.http("/admin?tab=grants&sheet=" + BOB, ADMIN)
        had = [h for h in self.sheet_ticks(page) if h.endswith("|wf_2|approve")]
        self.assertEqual(len(had), 2)
        form = {"op": "grant-sheet", "target_type": "person", "subject": BOB, "object_guid": BOB_GUID,
                "revision_grants": str(self.cfg.grant_store.revision()), "had": had, "tick": [], "expiry": "1d", "reason": "CHG drop"}
        self.assertEqual(self.http("/admin", ADMIN, form=form)[0], 303)
        self.assertEqual(self.cfg.template_grant_keys(BOB, "approve"), {})
        self.assertEqual(self.cfg.template_grant_keys(BOB, "run"), {"jt_1": JOB})

    def test_gate_scoped_check_needs_the_run_name(self):
        self.assertEqual(self.grant(BOB, BOB_GUID, approve=["wf_2"])[0], 303)
        self.assertFalse(sp.template_grant_allows(self.cfg, BOB, {}, "approve", "wf_2"))
        self.assertFalse(sp.template_grant_allows(self.cfg, BOB, {"aap": {"name": "Old name"}}, "approve", "wf_2"))
        self.assertTrue(sp.template_grant_allows(self.cfg, BOB, {"aap": {"name": FLOW}}, "approve", "wf_2"))

    # -- re-gate 1590 fixes -------------------------------------------------------------------------------------------
    def test_regate_long_controller_id_never_truncated(self):
        self.cfg.aap_url = "https://aap.corp.example.mil/" + "p/" * 300 + "prod"          # ~630 characters
        self.assertEqual(self.grant(ALICE, ALICE_GUID, run=["jt_1"])[0], 303)
        self.cfg.grant_store.reload()                                                     # what a restart reads
        self.assertEqual(self.cfg.template_grant_keys(ALICE, "run"), {"jt_1": JOB})
        self.cfg.aap_url = "https://aap.corp.example.mil/" + "p/" * 300                    # a shorter one: never matches
        self.assertEqual(self.cfg.template_grant_keys(ALICE, "run"), {})
        # longer than the limit: refused when saved, dropped (not cut) when read
        self.cfg.aap_url = "https://aap.corp.example.mil/" + "q/" * 1100
        code, body, _ = self.grant(BOB, BOB_GUID, run=["jt_1"])
        self.assertEqual(code, 400, body)
        path = self.root / "portal-grants.json"
        doc = json.loads(path.read_text())
        doc["template_grants"][0]["controller"] = "https://x/" + "z" * 3000
        path.write_text(json.dumps(doc))
        again = portal_grants.GrantStore(str(self.root), now_fn=lambda: self.now)
        self.assertEqual(again.active_template_grants(), [])

    def test_regate_placement_helper_run_check_uses_this_workflow_only(self):
        self.assertEqual(self.grant(BOB, BOB_GUID, approve=["wf_2"])[0], 303)
        # an unrelated legacy template group Approve (another workflow) must not skip the helper's Run check
        self.cfg.template_groups_for = lambda cn, field=None: iter([("approve_groups", "SITEA-Other-Approvers", "memberOf")])
        name = self.cfg.placement_template
        real = self.api.call

        def call(method, url, body=None):
            if method == "GET" and url.startswith("job_templates/?name="):
                return 200, {"results": [{"id": 9, "name": name, "ask_variables_on_launch": True}]}
            return real(method, url, body)
        self.api.call = call
        guards = []
        self.portal.launch_guard = lambda *a, **k: (guards.append(a) or (403, {"error": "no Run"}))
        guard, jid, _err = self.portal._launch_placement(BOB, "192.0.2.1", {"x": 1}, None,
                                                          {"template_key": "wf_2", "workflow": FLOW})
        self.assertTrue(guards)
        self.assertEqual(guard[0], 403)
        self.assertIsNone(jid)
        self.assertFalse(self.portal._legacy_approver(BOB, {"template_key": "wf_2", "workflow": FLOW}))
        self.assertTrue(self.portal._legacy_approver(CAROL, {"template_key": "wf_2", "workflow": FLOW}))   # all.yml approver

    def test_regate_sheet_changes_this_controllers_grants_only(self):
        self.assertEqual(self.grant(BOB, BOB_GUID, run=["jt_1"])[0], 303)             # controller A
        gid_a = self.cfg.grant_store.active_template_grants()[0]["id"]
        self.cfg.aap_url = "https://aap-b.corp.example.mil"
        self.portal.admin_catalog.read(force=True)
        self.assertEqual(self.grant(BOB, BOB_GUID, run=["jt_1"])[0], 303)             # controller B
        code, page, _ = self.http("/admin?tab=grants&sheet=" + BOB, ADMIN)
        had = self.sheet_ticks(page)
        self.assertEqual(len(had), 1)
        self.assertNotIn(gid_a, had[0])
        form = {"op": "grant-sheet", "target_type": "person", "subject": BOB, "object_guid": BOB_GUID,
                "revision_grants": str(self.cfg.grant_store.revision()), "had": ["%s|jt_1|run" % gid_a], "tick": [],
                "expiry": "1d", "reason": "CHG cross"}
        code, body, _ = self.http("/admin", ADMIN, form=form)
        self.assertEqual(code, 400, body)
        self.assertIn("another AAP controller", body)
        self.assertTrue(any(g["id"] == gid_a for g in self.cfg.grant_store.active_template_grants()))


if __name__ == "__main__":
    unittest.main(verbosity=1)
