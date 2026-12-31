#!/usr/bin/env python3
"""Exercise page permissions through the portal's actual GET, POST and Admin handlers."""
import html
import io
import json
from pathlib import Path
import threading
import unittest
from unittest.mock import Mock, patch

import test_portal_admin as fixture
from test_ad_groups import opener

sp = fixture.sp
access = fixture.access
ADMIN = fixture.ADMIN
PERSON = "PAGE.READER"
STATIC = Path(sp.__file__).parent / "static"


class PageAccess(unittest.TestCase):
    http = fixture.Admin.http

    def setUp(self):
        fixture.Admin.setUp(self)
        self.portal.refresh_soon = lambda: None
        cfg = self.cfg
        cfg.page_access_enforce = True
        cfg.admin_groups = []
        cfg.ad_groups.want["admins"] = []
        cfg.wall = cfg.wall_health = cfg.site_map = cfg.ad = cfg.zero_trust = cfg.demands = True
        cfg.approvers.extend([ADMIN, PERSON])
        self.static = self.root / "static"
        self.static.mkdir()
        for name in STATIC.iterdir():
            if name.is_file():
                (self.static / name.name).symlink_to(name)
        (self.static / "world-land.js").write_text("// Geographic outline")
        feed = Mock()
        feed.initial_matrix.return_value = ""
        feed.answer.return_value = feed.answer_health.return_value = feed.answer_sitemap.return_value = (200, b"{}", "")
        wall = Mock(collector=None, fleet=Mock(cached={"hosts": []}), cached=None, health=feed, lock=threading.Lock())
        wall.answer.return_value = feed.answer.return_value
        wall.summary.return_value = {"areas": []}
        nal = Mock(model=None, lock=threading.Condition(), reading=False, stale="", read_at=0)
        nal.expand.return_value = {}
        nal.answer.return_value = feed.answer.return_value
        nal.db.snapmirror_days.return_value = nal.db.snapmirror_runs.return_value = []
        nal.db.snapmirror_run.return_value = {"read_at": "2026-01-02T00:00:00Z", "part": {"reads": []}, "opts": {}, "run_id": 1}
        zta, demands = Mock(), Mock(schema_error="")
        zta.snapshot.return_value = zta.get_item_detail.return_value = zta.list_audit.return_value = {}
        zta.export_data.return_value = (200, b"csv", "text/csv", "test.csv")
        demands.list_demands.return_value = demands.get_demand.return_value = {}
        demands.get_tap_revision_bytes.return_value = ("tap.docx", b"file")
        demands.get_attachment_bytes.return_value = ("example.txt", "text/plain", b"file")
        self.zta, self.demands = zta, demands
        self.portal.aap.inventory_items = Mock(return_value={"items": []})
        self.portal.snapshot_inventory = lambda: {"rows": []}
        import insights_page
        cfg.insights = True     # 1.181.0: the Ticket insights page, its report DB reader mocked
        reader = Mock()
        reader.available.return_value, reader.read.return_value = True, {}
        with patch.object(sp, "AdLive", return_value=feed), patch.object(insights_page, "Reader", return_value=reader):
            self.handler = sp.make_handler(cfg, self.portal, self.static, wall=wall, nal=nal, zta_store=zta, demands_db=demands)

    def save_pages(self, pages, **kwargs):
        form = {"op": "page-access", "pages": json.dumps(pages), "revision": self.cfg.access.revision(*self.cfg.access.read())}
        return self.http("/admin", form=form, **kwargs)

    def seed_pages(self, pages):
        # Pre-upgrade name lists cannot be added through the legacy form.
        store = self.cfg.access
        doc, warning = store.read()
        store.save(dict(doc, portal_page_access=pages), store.revision(doc, warning), ADMIN, sp.now_iso())

    def test_retired_page_does_not_invalidate_other_grants(self):
        grant = {"View": {"group": [], "person": [PERSON]}}
        self.seed_pages({"ad": grant})
        path = Path(self.cfg.access.path)
        saved = json.loads(path.read_text())
        saved["portal_page_access"]["netmap"] = grant
        saved["last_change"]["pages"]["netmap"] = {"before": {}, "after": grant}
        path.write_text(json.dumps(saved))
        doc, error = self.cfg.access.read()
        self.assertFalse(error)
        self.assertEqual(doc["portal_page_access"], {"ad": grant})

    def test_enforcement_settings_file(self):
        settings = self.root / "settings.json"
        for value, expected in ((None, False), (False, False), ("false", False), (True, True), (" True ", True)):
            with self.subTest(value=value):
                settings.write_text(json.dumps({} if value is None else {"PORTAL_PAGE_ACCESS_ENFORCE": value}))
                cfg = sp.Config({"PORTAL_SETTINGS": str(settings), "PORTAL_DATA": str(self.root)})
                self.assertIs(cfg.page_access_enforce, expected)

    def test_admin_outside_the_viewer_lists_keeps_the_open_pages(self):
        cfg = self.cfg
        cfg.page_access_enforce = False
        cfg.readers, cfg.approvers[:], cfg.requesters[:] = ["reader"], [], []
        for path in ("/ops", "/ops/snapshots", "/ad", "/sitemap", "/zta", "/containers", "/api/ops"):
            with self.subTest(path=path):
                self.assertEqual(self.http(path, "NOBODY.X")[0], 403)
                self.assertNotEqual(self.http(path, ADMIN)[0], 403)

    def test_snapshots_page_by_a_template_grant_alone(self):
        cfg = self.cfg
        cfg.page_access_enforce = False
        cfg.readers, cfg.approvers[:], cfg.requesters[:] = ["reader"], [], []
        name = next(iter(self.portal.actions))
        with patch.object(cfg, "template_member", side_effect=lambda cn, *a: cn == "GRANTED"), \
                patch.object(sp.snapshot_inventory, "ACTIONS", (name,)), \
                patch.object(self.portal, "may_use", side_effect=lambda cn: cn == "GRANTED"), \
                patch.object(sp, "template_allowed", side_effect=lambda c, cn, a: cn == "GRANTED"):
            self.assertEqual(self.http("/ops/snapshots", "GRANTED")[0], 200)
            for path, cn in (("/ops", "GRANTED"), ("/zta", "GRANTED"), ("/ad", "GRANTED"), ("/ops/snapshots", "OTHER")):
                with self.subTest(path=path, cn=cn):
                    self.assertEqual(self.http(path, cn)[0], 403)

    def test_a_template_grant_alone_launches_from_the_open_snapshots_page_only(self):
        cfg, name = self.cfg, next(iter(self.portal.actions))
        with patch.object(sp.snapshot_inventory, "ACTIONS", (name,)), \
                patch.object(sp, "template_allowed", side_effect=lambda c, cn, a: cn == "GRANTED"), \
                patch.object(sp.snapshot_inventory, "validate", return_value={"picked": 1}), \
                patch.object(cfg, "page_allowed", return_value=False):
            for locked, cn, ok in ((False, "GRANTED", True), (False, "OTHER", False), (True, "GRANTED", False)):
                with self.subTest(locked=locked, cn=cn), patch.object(cfg, "page_enforced", return_value=locked):
                    values, problem = self.portal.snapshot_selection(cn, {})
                    self.assertEqual((values, not problem), ({"picked": 1} if ok else {}, ok))

    def test_empty_grants_preserve_reader_writer_and_outsider_routes(self):
        from test_portal_readers import OUTSIDER
        cfg = self.cfg
        cfg.page_access_enforce = False
        cfg.wall_network_views = True
        cfg.readers = ["reader", "viewer"]
        cfg.requesters.append("writer")
        cfg.demands_read_groups = ["Readers"]
        cfg.demands_write_groups = ["Writers"]
        empty = {key: {"Edit": {"person": [], "group": []}} for key in ("zta", "demands")}
        self.seed_pages(empty)
        notice = "Legacy name lists. Use Admin &gt; Access for page modes and timed grants."
        self.assertEqual(self.http("/admin?tab=page-access")[1].count(notice), 1)
        self.assertFalse(cfg.page_enforced("zta"))
        self.assertTrue(cfg.page_enforced("demands"))
        self.zta.update_item.return_value = self.zta.validate_item.return_value = (200, {})
        self.demands.move_stage.return_value = self.demands.mark_read.return_value = (200, {})
        dm = "/api/demands/DMNDN0000001"

        def member(role, cn, names=None):
            return (role, cn, names) in (("demands_read", "reader", ["Readers"]), ("demands_write", "writer", ["Writers"]))

        with patch.object(cfg.ad_groups, "has", side_effect=member):
            for cn in ("reader", "writer", "viewer", OUTSIDER):
                for key, page in access.PAGES.items():
                    view = cn != OUTSIDER and key != "insights" and (key != "demands" or cn != "viewer")
                    routes = page["routes"]
                    api = next(route for route in routes if route.startswith("/api/"))
                    for path in (routes[0], api.replace("/*", "/view") if key == "insights" else api):
                        with self.subTest(cn=cn, path=path):
                            expected = (302 if path == "/wall" else 200) if view else 403
                            self.assertEqual(self.http(path, cn)[0], expected)
                for path in ("/api/zta/items/1", dm + "/stage", dm.upper() + "/STAGE", dm + "/read"):
                    with self.subTest(cn=cn, path=path):
                        allowed = cn == "writer" or (cn == "reader" and path.endswith("/read"))
                        self.assertEqual(self.http(path, cn, body={})[0], 200 if allowed else 403)
            self.assertEqual(self.http("/api/zta/items/1/validate", PERSON, body={})[0], 200)
            self.assertEqual(self.http("/api/zta/items/1", PERSON, body={})[0], 403)
            self.assertEqual(self.http("/api/zta/items/1/validate", "writer", body={})[0], 403)
            self.assertEqual(self.http("/api/zta/items/1", ADMIN, body={})[0], 200)
            self.assertEqual(self.http(dm + "/stage", ADMIN, body={})[0], 200)
            nav = self.http("/ops", "reader")[1]
            for href in ("ops", "ops/snapmirror", "ops/snapshots", "containers", "ad", "sitemap", "zta", "demands"):
                self.assertIn('href="/portal/%s"' % href, nav)
            self.assertNotIn('href="/portal/demands"', self.http("/ops", "viewer")[1])
            self.assertNotIn('data-ops-view="wall"', nav)       # 1.186.0: /wall only redirects while neither page is locked
            cfg.requesters.clear()
            self.assertTrue(self.portal.can_edit_zta("reader"))
            self.assertFalse(self.portal.can_edit_zta(OUTSIDER))

    def test_first_grant_applies_only_to_its_page(self):
        cfg = self.cfg
        cfg.page_access_enforce = False
        self.assertIn(access.denied_message(cfg, "demands"), html.unescape(self.http("/demands", PERSON)[1]))
        self.assertNotIn('href="/portal/insights"', self.http("/ad", PERSON)[1])
        pages = {key: {"Edit" if key in ("demands", "zta") else "View":
                       {"person": [PERSON], "group": [fixture.GROUP] if key == "demands" else []}}
                 for key in ("demands", "zta", "insights", "ops")}
        self.seed_pages(pages)
        cfg.ad_groups.refresh()
        self.assertEqual(json.loads(self.http("/api/admin/page-access?q=" + PERSON)[1])["zta"]["Edit"], "card name")
        self.demands.move_stage.return_value = self.zta.update_item.return_value = (200, {})
        for cn in (ADMIN, PERSON, fixture.RUN):
            self.assertEqual(self.http("/api/demands/DMNDN0000001/stage", cn, body={})[0], 200)
        for key in pages:
            api = next(r for r in access.PAGES[key]["routes"] if r.startswith("/api/")).replace("/*", "/view")
            for cn in (ADMIN, PERSON, fixture.APPROVE):
                with self.subTest(key=key, cn=cn):
                    allowed = cn != fixture.APPROVE
                    self.assertEqual(self.http("/ad", cn)[0], 200)
                    self.assertEqual('href="/portal/%s"' % key in self.http("/ad", cn)[1], allowed)
                    for path in ("/" + key, api):
                        code, body, _ = self.http(path, cn)
                        self.assertEqual(code, 200 if allowed else 403)
                        if not allowed:
                            self.assertIn(access.denied_message(cfg, key), html.unescape(body))
        self.assertEqual(json.loads(self.http("/api/demands", fixture.APPROVE)[1])["error"],
                         "You do not have access to Demands. Ask %s to add you in Admin > Access." % cfg.access_contact)
        self.assertEqual(self.http("/api/zta/items/1", PERSON, body={})[0], 200)
        self.assertEqual(self.http("/api/zta/items/1", fixture.APPROVE, body={})[0], 403)
        self.assertEqual(self.http("/operations", fixture.APPROVE)[0], 302)
        self.assertNotIn("Location: /portal/ops\r", self.http("/operations", fixture.APPROVE)[2])
        self.seed_pages({})
        self.assertEqual(self.http("/ops", fixture.APPROVE)[0], 200)
        self.assertIn(access.denied_message(cfg, "demands"), html.unescape(self.http("/demands", PERSON)[1]))

    def test_saved_groups_extend_configured_permissions(self):
        cfg = self.cfg
        cfg.page_access_enforce = False
        cfg.demands_write_groups = [fixture.APP_GROUP]
        cfg.page_seeds = {"demands": {"Edit": cfg.demands_write_groups}, "zta": {"Edit": [fixture.GROUP]}}
        self.seed_pages({"demands": {"Edit": {"group": [fixture.GROUP], "person": []}}})
        cfg.ad_groups.refresh()
        self.assertTrue(cfg.ad_groups.has("demands_write", fixture.RUN))
        self.assertTrue(self.portal.can_write_demands(fixture.APPROVE))
        self.assertTrue(self.portal.can_read_demands(fixture.RUN))
        self.assertFalse(self.portal.can_edit_zta(fixture.RUN))
        cfg.page_access_enforce = True
        self.assertTrue(self.portal.can_write_demands(fixture.RUN))
        self.assertTrue(self.portal.can_edit_zta(fixture.RUN))

    def test_wall_grant_adds_detail_only_to_permitted_picker(self):
        self.cfg.page_access_enforce = False
        self.cfg.readers = ["READ"]
        fixture.Admin.save(self, "jt_1", add_run_groups=fixture.GROUP)
        self.seed_pages({"wall": {"View": {"person": [fixture.RUN], "group": []}}})
        self.portal.actions["example"]["limit_inv"] = 42
        self.assertEqual(self.http("/api/wall", fixture.RUN)[0], 200)
        for path in ("/ops", "/api/hosts?q=sw", "/api/inventory"):
            self.assertEqual(self.http(path, fixture.RUN)[0], 403)
        self.portal.aap.inventory_items.return_value = {"items": [{"kind": "host", "name": "sw01"}]}
        node = {"nodes": [{"name": "sw01", "is_network": True, "network_class": "Switch", "network_summary": "LLDP evidence"}]}
        with patch.object(sp.wall_model, "classify_fleet_nodes", return_value=node):
            code, body, _ = self.http("/api/inventory?inv=42", fixture.RUN)
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(body)["items"][0], {"kind": "host", "name": "sw01", "network_equipment": True,
                                                      "network_class": "Switch", "network_summary": "LLDP evidence"})

    def test_seed_requires_portal_entry(self):
        self.cfg.readers.append("OTHER")
        self.cfg.page_seeds = {key: {"Edit": [fixture.GROUP]} for key in ("zta", "demands")}
        for key in self.cfg.page_seeds:
            self.cfg.ad_groups.want[access.page_role(key, "Edit")] = [fixture.GROUP]
        self.cfg.ad_groups.refresh()
        for key in self.cfg.page_seeds:
            with self.subTest(key=key):
                self.assertTrue(self.cfg.ad_groups.has(access.page_role(key, "Edit"), fixture.RUN))
                self.assertFalse(self.portal.may_use(fixture.RUN))
                self.assertEqual(self.http("/api/" + key, cn=fixture.RUN)[0], 403)
        # Template-only entry historically limited this card to its own templates.
        with patch.object(self.cfg, "reader_match", return_value="template run_groups"):
            self.assertTrue(self.portal.may_use(fixture.RUN))
            for key in self.cfg.page_seeds:
                self.assertEqual(self.http("/api/" + key, cn=fixture.RUN)[0], 403)
        self.cfg.readers.append(fixture.RUN)
        for key in self.cfg.page_seeds:
            self.assertEqual(self.http("/api/" + key, cn=fixture.RUN)[0], 200)

    def test_mixed_report_and_shared_asset_owners(self):
        self.cfg.page_access_enforce = False
        self.cfg.reports = str(self.root)
        for key in ("ops", "ad"):
            (self.root / key).mkdir()
            (self.root / key / "run.html").write_text("report")
        grant = {"View": {"group": [], "person": [PERSON]}}
        self.seed_pages({"ad": grant})
        self.assertEqual(self.http("/reports/ad/run.html", fixture.RUN)[0], 403)
        self.assertEqual(self.http("/reports/ad/run.html", PERSON)[0], 200)
        self.assertEqual(self.http("/reports/ops/run.html", fixture.RUN)[0], 200)
        self.assertEqual(self.http("/static/wall-land.js", fixture.RUN)[0], 200)
        self.seed_pages({"ad": grant, "sitemap": grant})
        self.assertEqual(self.http("/static/wall-land.js", fixture.RUN)[0], 403)

    def test_damaged_file_keeps_previous_restriction(self):
        self.cfg.page_access_enforce = False
        self.seed_pages({"ad": {"View": {"group": [], "person": [PERSON]}}})
        self.assertEqual(self.http("/ad", PERSON)[0], 200)
        Path(self.cfg.access.path).write_text("{")
        self.assertEqual(self.http("/ad", PERSON)[0], 403)
        self.assertEqual(self.http("/ad", ADMIN)[0], 200)
        self.assertEqual(self.http("/ops", PERSON)[0], 403)

    def test_damaged_file_at_startup(self):
        path = Path(self.cfg.access.path)
        path.write_text("{")
        cfg = sp.Config({"PORTAL_ACTIONS": str(self.root / "actions.json"), "PORTAL_DATA": str(self.root),
                         "PORTAL_ADMINS": [ADMIN], "PORTAL_READERS": [PERSON], "PORTAL_AD": "1"})
        portal = sp.Portal(cfg, sp.Aap(cfg, self.api), start_ad=False)
        with patch.object(sp, "AdLive") as feed:
            feed.return_value.answer.return_value = (200, b"{}", "")
            self.handler = sp.make_handler(cfg, portal, self.static)
        self.assertIn("Cannot read access.json", self.http("/admin")[1])
        for url in ("/ad", "/api/ad"):
            self.assertEqual(self.http(url, PERSON)[0], 403)
            self.assertEqual(self.http(url, ADMIN)[0], 200)
        path.unlink()
        for url in ("/ad", "/api/ad"):
            self.assertEqual(self.http(url, PERSON)[0], 200)
        path.write_text(json.dumps(access.empty()))
        self.assertEqual(self.http("/ad", PERSON)[0], 200)

    def test_insights_reports(self):
        self.cfg.page_access_enforce = False
        self.cfg.reports = str(self.root)
        for name in ("latest.html", "runs/run.html", "teams/sitea/index.html",
                     "about-to-breach/index.html", "run-files/tickets.xlsx"):
            rel = "servicenow-ticket-insights/" + name
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text("report")
            url = "/reports/" + rel
            for pages in ({}, {"insights": {"View": {"group": [], "person": [PERSON]}}}):
                self.seed_pages(pages)
                for cn in (PERSON, fixture.RUN, ADMIN):
                    with self.subTest(url=url, cn=cn, granted=bool(pages)):
                        expected = 200 if cn == ADMIN or (pages and cn == PERSON) else 403
                        self.assertEqual(self.http(url, cn)[0], expected)
                        self.assertEqual(self.head_status(url, cn), expected)

    def test_operations_trigger_uses_first_visible_route(self):
        self.cfg.page_access_enforce = False
        self.seed_pages({"ops": {"View": {"group": [], "person": [PERSON]}}})
        self.assertIn('<a href="/portal/ops/snapmirror">Operations</a>', sp._ops_nav(self.cfg, "", fixture.RUN))

    def test_report_run_files(self):
        self.cfg.reports = str(self.root)
        (self.root / "index.json").write_text(json.dumps({"reports": [
            {"live": "ad", "page": "custom/run.html", "latest": "custom/latest.html"}]}))
        for folder, key in (("custom", "ad"), ("netapp-refresh-volume-list", "ops")):
            directory = self.root / folder
            directory.mkdir()
            (directory / "run-files").mkdir()
            for filename in ("run.html", "run.json", "run.xlsx", "run-files/result.xlsx"):
                (directory / filename).write_text("report")
                url = "/reports/" + folder + "/" + filename
                with self.subTest(url=url):
                    self.seed_pages({})
                    self.assertEqual(self.http(url, cn=PERSON)[0], 403)
                    self.seed_pages({key: {"View": {"group": [], "person": [PERSON]}}})
                    self.assertEqual(self.http(url, cn=PERSON)[0], 200)

    def test_retained_custom_report_after_it_leaves_index(self):
        self.cfg.reports = str(self.root)
        (self.root / "archive.html").write_text("<html><head><title>Active Directory: 2 down</title></head></html>")
        (self.root / "archive-files").mkdir()
        (self.root / "archive-files/map.xlsx").write_bytes(b"report")
        self.assertEqual(self.http("/reports/archive-files/map.xlsx", cn=PERSON)[0], 403)
        self.seed_pages({"ad": {"View": {"group": [], "person": [PERSON]}}})
        self.assertEqual(self.http("/reports/archive-files/map.xlsx", cn=PERSON)[0], 200)

    def test_volume_choices_require_view(self):
        field = self.portal.actions["example"]["vars"]["choice"]
        value = "example volume [vol|cluster|svm|volume|lun|1]"
        field.update(values=[value], default=value)
        for embed in (True, False):
            with self.subTest(embed=embed):
                self.seed_pages({})
                form = sp.action_page(self.cfg, self.portal, PERSON, "example", {}, embed)
                self.assertIn('id="f-choice"', form)
                self.assertNotIn(value, form)
                self.seed_pages({"ops": {"View": {"group": [], "person": [PERSON]}}})
                self.assertIn(value, sp.action_page(self.cfg, self.portal, PERSON, "example", {}, embed))

    def test_wall_view_preserves_template_inventory_scope(self):
        self.cfg.readers = ["READ"]
        fixture.Admin.save(self, "jt_1", add_run_groups=fixture.GROUP)
        self.seed_pages({"wall": {"View": {"person": [fixture.RUN], "group": []}}})
        self.assertFalse(self.cfg.viewer_133(fixture.RUN))
        self.assertEqual(self.http("/api/wall", fixture.RUN)[0], 200)
        self.portal.actions["example"]["limit_inv"] = 42
        self.assertEqual(self.http("/api/inventory", fixture.RUN)[0], 403)
        self.assertEqual(self.http("/api/hosts?q=web", fixture.RUN)[0], 403)
        self.assertEqual(self.http("/api/inventory?inv=99", fixture.RUN)[0], 404)
        self.portal.aap.inventory_items.assert_not_called()
        self.assertEqual(self.http("/api/inventory?inv=42", fixture.RUN)[0], 200)
        self.assertEqual(self.portal.aap.inventory_items.call_args.kwargs["iid"], 42)

    def test_job_form_picker_open_without_wall_and_wall_detail_hidden(self):
        """gate: /api/inventory is the job form's host picker - open to anyone who may use the portal; the wall's
        network class and evidence only with Ops wall View"""
        self.portal.aap.host_search = Mock(return_value=["web01"])
        code, body, _ = self.http("/api/hosts?q=web", PERSON)
        self.assertEqual((code, json.loads(body)["hosts"]), (200, ["web01"]))
        self.portal.aap.inventory_items = Mock(side_effect=lambda *a, **k: {"items": [{"kind": "host", "name": "sw01"}]})
        node = {"nodes": [{"name": "sw01", "is_network": True, "network_class": "Switch", "network_summary": "LLDP evidence"}]}
        with patch.object(sp.wall_model, "classify_fleet_nodes", return_value=node):
            for granted in (False, True):
                if granted:
                    self.seed_pages({"wall": {"View": {"person": [PERSON], "group": []}}})
                code, body, _ = self.http("/api/inventory?q=sw", PERSON)
                item = json.loads(body)["items"][0]
                with self.subTest(granted=granted):
                    self.assertEqual(code, 200)
                    self.assertTrue(item["network_equipment"])
                    self.assertEqual("network_summary" in item, granted)
                    self.assertEqual("network_class" in item, granted)

    def test_wall_is_only_an_old_address_of_vi_netapp(self):
        """1.189.1: /wall names no page: the same 302 for everybody who may enter; /ops decides who may see it"""
        def check(who):
            for path, to in (("/wall", "/portal/ops"), ("/wall?tv=1", "/portal/ops?tv=1"), ("/wall?view=storage", "/portal/ops#netapp")):
                code, body, headers = self.http(path, who)
                self.assertEqual((code, body), (302, ""))
                self.assertIn("Location: %s\r\n" % to, headers + "\r\n")
        for grants in ({}, {"ops": {"View": {"person": [PERSON], "group": []}}}, {"wall": {"View": {"person": [PERSON], "group": []}}}):
            self.seed_pages(grants)
            for who in (PERSON, "OUTSIDER", ADMIN):
                with self.subTest(grants=list(grants), who=who):
                    check(who)
        self.assertEqual(self.http("/ops", PERSON)[0], 403)     # the last grants: monitoring data alone opens no page
        self.cfg.operations = False
        for who in (PERSON, ADMIN):
            check(who)
        code, body, _ = self.http("/ops", ADMIN)
        self.assertEqual(code, 404)
        self.assertIn("Operations off", body)

    def test_outside_dn_rejected_on_save_and_import(self):
        self.cfg.ldap_opts["group_base"] = ["OU=Portal,DC=example,DC=mil"]
        pages = {"ad": {"View": {"group": ["CN=Example,OU=Other,DC=example,DC=mil"], "person": []}}}
        with self.subTest(op="save"):
            self.assertEqual(self.save_pages(pages)[0], 400)
        rev = self.cfg.access.revision(*self.cfg.access.read())
        self.assertEqual(self.http("/admin", form={"op": "preview", "revision": rev,
                         "document": json.dumps(dict(access.empty(), portal_page_access=pages))})[0], 400)

        pages["ad"]["View"]["group"] = ["UID=Example,OU=Other,DC=example,DC=mil"]
        self.assertEqual(self.save_pages(pages)[0], 400)
        pages["ad"]["View"]["group"] = ["CN=Example,OU=Child,ou=portal,DC=example,DC=mil"]
        self.seed_pages(pages)
        self.assertEqual(self.save_pages(pages)[0], 303)

    def test_runtime_dn_scope_includes_legacy_settings(self):
        reader = self.cfg.ad_groups.reader
        reader.o["group_base"] = ["OU=Portal,DC=example,DC=mil"]
        dn = "CN=AAP-Operators,DC=example,DC=mil"
        with patch.object(reader, "group_lookup", return_value=(dn, "", "")) as lookup:
            result = reader.read({"demands_write": [dn], "page_ad_read": [dn]})
            lookup.assert_not_called()
        for role in ("demands_write", "page_ad_read"):
            self.assertFalse(result["groups"][role][0]["found"])

    def test_legacy_role_error_keeps_page_grants(self):
        self.seed_pages({"ops": {"View": {"person": [], "group": [fixture.GROUP]}}})
        class Partial(fixture.Directory):
            def search(self, base, flt, scope, attributes=None, **kw):
                if "Unreadable" in flt:
                    raise RuntimeError("Directory unavailable")
                return super().search(base, flt, scope, attributes, **kw)
        groups = self.cfg.ad_groups
        groups.want["templates"] = ["Unreadable"]
        groups.reader.opener = opener(Partial())
        groups.refresh()
        self.assertTrue(self.cfg.page_allowed(fixture.RUN, "ops"))
        self.assertFalse(groups.has("templates", fixture.RUN))

    def test_page_group_diagnostics_private(self):
        self.cfg.ad_groups.want["demands_read"] = ["Private page group"]
        self.cfg.ad_groups.refresh()
        self.cfg.my_access = True
        response = self.http("/api/access", cn=PERSON)[1]
        self.assertNotIn("Private page group", response)
        rows = json.loads(response)["ad"]["groups"]
        self.assertFalse(any(row["role"] == "demands_read" for row in rows))
        self.assertIn("Private page group", self.http("/api/access")[1])
        self.cfg.readers.append("OTHER")
        self.assertNotIn("Private page group", self.http("/api/me", cn="OUTSIDER")[1])

    def test_registered_routes(self):
        """Aliases retain redirects and feedback moderation retains its additional admin rule."""
        expansions = {
            "/api/zta/*": ["items/1", "audit", "export?format=csv"],
            "/api/ops/snapmirror/*": ["days", "runs?day=2026-01-02", "run?at=1"],
            "/api/ops/vm-history/*": ["vm?id=vm-1"],
            "/api/demands/*": ["DMNDN0000001", "DMNDN0000001/revisions/1/download", "DMNDN0000001/attachments/1/download"],
            "/api/insights/*": ["view"],
        }
        redirects = {"/operations", "/ancc", "/ancc-ops", "/vi-netapp", "/esxi", "/netapp"}
        moderation = {"/ops/feedback", "/ops/feedback.csv", "/api/ops/feedback"}
        no_run = {"/api/ops/sources/run"}          # 1.198.0: allowed, but a call without a run it started finds none
        not_set_up = {"/api/ops/resize"}           # 1.208.0: allowed, returns 503 when vm_resize action is not configured
        posts = {"/api/wall/feedback": {"area": sp.FEEDBACK_AREAS[0][0], "text": "Test feedback"}, "/api/ops/action": {}}
        self.cfg.ops_actions = True
        self.cfg.vm_resize_policy["enabled"] = True    # off by default: 403 for everyone, which says nothing about the page right
        self.portal.launch_ops_action = Mock(return_value=(200, {}))
        for key, page in access.PAGES.items():
            person = PERSON
            self.seed_pages({key: {"View": {"person": [person], "group": []}}})
            for route in page["routes"]:
                paths = [route[:-1] + x for x in expansions[route]] if route.endswith("*") else [route]
                for path in paths:
                    with self.subTest(path=path, grant=key):
                        kwargs = {"body": posts[path]} if path in posts else {}
                        code, text, _ = self.http(path, cn="OUTSIDER", **kwargs)
                        self.assertEqual(code, 403)
                        self.assertIn(self.cfg.access_contact, text)
                        if path in posts:
                            # The action and feedback handlers separately check their request and role.
                            for cn in (person, ADMIN):
                                self.assertEqual(self.http(path, cn=cn, **kwargs)[0], 201 if path.endswith("feedback") else 200)
                        else:
                            success = 302 if path in redirects else 404 if path in no_run else 503 if path in not_set_up else 200
                            for cn in (person, ADMIN):
                                expected = 403 if cn == person and path in moderation else success
                                if cn == person and key == "wall" and path == "/operations":
                                    expected = 404          # 1.189.1: the monitoring data right has no page to open
                                status, body, _ = self.http(path, cn=cn)
                                self.assertEqual(status, expected, body[:200])

    def test_nav_edit_and_check(self):
        pages = {"zta": {"Edit": {"group": [], "person": [PERSON]}}, "containers": {"View": {"group": [], "person": [PERSON]}}}
        self.assertEqual(self.save_pages(pages, cn=PERSON)[0], 403)
        self.assertEqual(self.save_pages(pages, csrf=False)[0], 403)
        self.seed_pages(pages)
        for cn, visible in ((PERSON, True), ("OUTSIDER", False)):
            html = sp.shell(self.cfg, "Example", "", cn)
            self.assertEqual('data-nav-dd="ops"' in html, visible)
            self.assertEqual('href="/portal/containers"' in html, visible)
            self.assertEqual('href="/portal/zta"' in html, visible)
            self.assertNotIn('href="/portal/demands"', html)
            self.assertNotIn('data-ops-view="snapmirror"', html)
        self.assertEqual(self.http("/api/admin/page-access?q=" + PERSON, cn=PERSON)[0], 403)
        result = json.loads(self.http("/api/admin/page-access?q=" + PERSON)[1])
        self.assertEqual(result["zta"], {"View": "card name via Edit", "Edit": "card name"})
        self.assertFalse(result["demands"]["View"])
        self.assertIn("Page permissions", self.http("/admin?tab=page-access")[1])

    def test_head_rechecks_grant_before_conditional_response(self):
        path = "/static/wall-land.js"
        self.seed_pages({"sitemap": {"View": {"group": [], "person": [PERSON]}}})
        code, _, headers = self.http(path, cn=PERSON)
        self.assertEqual(code, 200)
        tag = next(line[6:] for line in headers.splitlines() if line.startswith("ETag: "))
        old_revision = self.cfg.access.revision(*self.cfg.access.read())
        self.seed_pages({})
        status, _, _ = self.http("/admin", form={"op": "page-access", "pages": "{}", "revision": old_revision})
        self.assertEqual(status, 400)
        self.assertEqual(self.head_status(path, PERSON, tag), 403)

    def head_status(self, path, cn, tag=None):
        request = object.__new__(self.handler)
        request.headers = {sp.VERIFY_HEADER: "SUCCESS", sp.DN_HEADER: "CN=" + cn}
        if tag:
            request.headers["If-None-Match"] = tag
        request.command, request.path = "HEAD", path
        request.requestline, request.request_version = "HEAD " + path, "HTTP/1.1"
        request.client_address, request.wfile = ("192.0.2.1", 1), io.BytesIO()
        request.do_HEAD()
        headers, body = request.wfile.getvalue().split(b"\r\n\r\n")
        self.assertEqual(body, b"")
        return int(headers.split()[1])

    def test_config_seeds_and_preview(self):
        cfg = sp.Config({"PORTAL_ZTA_READ_GROUPS": '["Zero Trust readers"]', "PORTAL_ZTA_WRITE_GROUPS": ["Zero Trust editors"],
                         "PORTAL_DEMANDS_READ_GROUPS": ["Demand readers"], "PORTAL_DEMANDS_WRITE_GROUPS": ["Demand editors"]})
        self.assertEqual(cfg.page_seeds, {"zta": {"View": ["Zero Trust readers"], "Edit": ["Zero Trust editors"]},
                                         "demands": {"View": ["Demand readers"], "Edit": ["Demand editors"]}})
        preview = self.http("/admin?preview=denied")[1]
        self.assertIn(access.denied_message(self.cfg, "demands"), html.unescape(preview))
        self.assertNotIn('data-nav-dd="ops"', preview)
        self.assertNotIn('href="/portal/admin"', preview)

    def test_write_routes(self):
        dm = "/api/demands/DMNDN0000001"
        for key, requests in (
                ("zta", [("/api/zta/import/preview", "preview_import"), ("/api/zta/import/apply", "apply_import")]
                 + [("/api/zta/items/1" + suffix, method) for suffix, method in
                         (("", "update_item"), ("/notes", "add_note"), ("/validate", "validate_item"), ("/revoke", "revoke_validation"))]),
                ("demands", [(dm + suffix, method) for suffix, method in
                             (("", "update_demand"), ("/stage", "move_stage"), ("/messages", "add_message"), ("/decisions", "add_decision"),
                              ("/messages/1/edit", "edit_message"), ("/attachments/1/use-as-tap", "promote_attachment_to_tap"))]
                 + [("/api/demands", "create_demand"), (dm + "/tap", "upload_tap"), ("/api/demands/tap", "upload_tap"),
                    (dm.upper() + "/STAGE", "move_stage"),
                    (dm + "/attachments", "add_attachment")])):
            model = self.demands if key == "demands" else self.zta
            rows = {key: {"View": {"group": [], "person": [PERSON]}, "Edit": {"group": [], "person": ["EDITOR"]}}}
            self.seed_pages(rows)
            self.cfg.approvers.append("EDITOR")
            for path, method in requests:
                getattr(model, method).return_value = (200, {})
                for cn, expected in (("OUTSIDER", 403), (PERSON, 403), ("EDITOR", 200), (ADMIN, 200)):
                    with self.subTest(cn=cn, path=path):
                        self.assertEqual(self.http(path, cn=cn, body={"data_b64": "YQ==", "content_b64": "YQ=="})[0], expected)
        self.demands.mark_read.return_value = (200, {})
        self.assertEqual(self.http(dm + "/read", cn=PERSON, body={})[0], 200)

    def test_settings_isolation_and_backup(self):
        people = {"person": [PERSON], "group": []}
        group = {"person": [], "group": [fixture.GROUP]}
        pages = {"ops": {"View": group}, "ad": {"View": {"group": ["Unreadable"], "person": []}}, "zta": {"Edit": people}}
        self.cfg.page_seeds = {"demands": {"Edit": [fixture.GROUP]}, "zta": {"View": [fixture.GROUP]}}
        self.seed_pages(pages)
        class Partial(fixture.Directory):
            def search(self, base, flt, scope, attributes=None, **kw):
                if "Unreadable" in flt:
                    raise RuntimeError("Directory unavailable")
                return super().search(base, flt, scope, attributes, **kw)
        self.cfg.ad_groups.reader.opener = opener(Partial())
        result = self.cfg.ad_groups.refresh()
        self.assertIn("page_ad_read", result["role_errors"])
        for key in ("ops", "zta", "demands"):
            self.assertTrue(self.cfg.page_allowed(fixture.RUN, key), key)
        self.assertFalse(self.cfg.page_allowed(fixture.RUN, "ad"))
        self.assertTrue(self.cfg.page_allowed(fixture.RUN, "demands", "Edit"))
        code, backup, _ = self.http("/admin", form={"op": "export"})
        self.assertEqual(code, 200)
        self.assertEqual(access.portable_import(backup)["portal_page_access"], pages)
        rev = self.cfg.access.revision(*self.cfg.access.read())
        code, preview, _ = self.http("/admin", form={"op": "preview", "revision": rev, "document": backup})
        self.assertEqual(code, 200)
        self.assertEqual(self.http("/admin", form=dict(fixture.inputs(preview), op="apply"))[0], 303)
        doc, error = self.cfg.access.read()
        self.assertFalse(error)
        self.assertEqual(doc["portal_page_access"], pages)
        self.assertEqual(doc["page_audit"]["user"], ADMIN)
        self.assertIn("Edit person + " + PERSON, self.http("/admin?tab=activity")[1])


if __name__ == "__main__":
    unittest.main()
