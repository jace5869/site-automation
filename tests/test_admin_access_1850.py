"""Access editor, using the portal handler, a fake directory and the shipped browser assets."""
import html
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import unittest
from unittest.mock import patch

import test_portal_template_grants_1590 as fixture
import portal_access
import portal_grants
import render_field_148 as rf

STATIC = Path(fixture.sp.__file__).parent / "static"


class Access(unittest.TestCase):
    setUp = fixture.TemplateGrantTests.setUp
    http = fixture.TemplateGrantTests.http

    def change(self, changes, **fields):
        form = dict(op="access-save", changes=json.dumps(changes), object_guid=fixture.ALICE_GUID,
                    target_type="person", subject=fixture.ALICE, reason="SITEA test", expiry="8h",
                    revision=self.cfg.access.revision(*self.cfg.access.read()), revision_grants=self.cfg.grant_store.revision())
        form.update(fields)
        return self.http("/admin", form=form)

    def test_directory(self):
        for query in ("jane doe", "doe j"):
            self.assertTrue(portal_grants.local_match({"givenName": "Jane", "sn": "Doe"}, query))
            self.assertFalse(portal_grants.local_match({"givenName": "Jane"}, query))
            flt = portal_grants.build_user_filter(query)
            for word in query.split():
                for field in ("givenName", "sn", "cn", "displayName", "sAMAccountName", "mail", "userPrincipalName"):
                    self.assertIn("(%s=*%s*)" % (field, word), flt)
        results = json.loads(self.http("/api/admin/ad-search?q=1234567890")[1])["results"]
        self.assertEqual([r["sam"] for r in results], ["jane.doe"])
        self.assertTrue(results[0]["card_matched"])
        rules = [{"attribute": "sAMAccountName", "match": "{edipi}.ctr"}]
        self.assertIn("(sAMAccountName=1234567890.ctr)", portal_grants.build_user_filter("1234567890", rules))

    def test_view_and_report_only(self):
        change = dict(key="jt_1", name=fixture.JOB, role="view", value=True)
        self.assertEqual(self.change([change], reason=" ")[0], 400)
        status, body, _ = self.change([change])
        self.assertEqual(status, 303, body)
        self.cfg.grant_store.reload()
        cn = fixture.ALICE
        self.assertFalse(self.cfg.viewer_133(cn))
        self.assertEqual(self.cfg.template_grant_keys(cn, "view"), {"jt_1": fixture.JOB})
        self.assertEqual(self.http("/api/actions/health", cn, body={"vars": {}})[0], 403)
        self.assertFalse(self.portal.mine(cn))
        status, _, headers = self.http("/jobs", cn)             # 1.190.0: the Jobs link opens the scheduled list they may see
        self.assertEqual(status, 303)
        self.assertIn("jobs?scope=scheduled", str(headers))
        for path in ("/jobs?scope=all", "/approvals", "/api/inventory?inv=42", "/actions/health/details", "/ops"):
            self.assertEqual(self.http(path, cn)[0], 403, path)
        self.cfg.reports = str(self.root)
        (self.root / "index.json").write_text(json.dumps({"reports": [{"name": fixture.JOB, "page": "job.html"}]}))
        for file in ("job.html", "other.html"):
            (self.root / file).write_text("report")
            self.assertEqual(self.http("/reports/" + file, cn)[0], 200 if file == "job.html" else 403)
        self.assertEqual(self.http("/reports/index.json", cn)[0], 403)
        home = self.http("/", cn)[1]
        self.assertIn('data-name="health"', home)
        self.assertIn('href="/portal/reports/job.html"', home)
        self.assertNotIn('data-name="disk"', home)
        self.assertNotIn('data-run>', home)
        self.now += 8 * 3600
        self.assertFalse(self.cfg.template_grant_keys(cn, "view"))

    def test_upgrade_and_shared_page_rule(self):
        cfg = self.cfg
        self.assertEqual({k for k in portal_access.PAGES if cfg.page_enforced(k)}, {"insights", "demands"})
        for kind in ("person", "group"):
            legacy = {"person": [], "group": []}
            legacy[kind].append("SITEA")
            self.assertEqual(portal_access.page_mode(cfg, "ops", {"ops": {"View": legacy}}), "locked")
        cfg.page_access_enforce = True
        self.assertTrue(all(cfg.page_enforced(k) for k in portal_access.PAGES))
        with self.assertRaises(ValueError):
            portal_access.validate_pages({"ops": {"mode": "bad"}})
        self.assertEqual(self.change([dict(key="page_ops", role="mode", value="open")])[0], 303)
        self.assertFalse(cfg.page_enforced("ops"))
        self.assertTrue(cfg.page_allowed(fixture.BOB, "ops"))
        self.assertTrue(cfg.page_allowed(fixture.ADMIN, "demands", "Edit"))
        self.assertIn("ops", dict(fixture.sp.visible_operations(cfg, fixture.BOB)))
        self.assertEqual(self.change([dict(key="page_ops", role="mode", value="locked")])[0], 303)
        self.assertEqual(self.change([dict(key="page_ops", role="view", value=True),
                                      dict(key="page_demands", role="edit", value=True)],
                                     subject=fixture.BOB, object_guid=fixture.BOB_GUID)[0], 303)
        cfg.grant_store.reload()
        cfg.my_access = True
        def my_pages():
            return {p["label"]: p["levels"] for p in json.loads(self.http("/api/access", fixture.BOB)[1])["pages"]}
        self.assertEqual(my_pages()["Demands"], ["View", "Edit"])
        self.assertTrue(cfg.demands_write_allowed(fixture.BOB))
        self.assertTrue(cfg.demands_read_allowed(fixture.BOB))
        self.assertTrue(cfg.page_allowed(fixture.BOB, "ops"))
        self.now += 8 * 3600
        self.assertFalse(cfg.page_allowed(fixture.BOB, "ops"))
        self.assertNotIn("ops", dict(fixture.sp.visible_operations(cfg, fixture.BOB)))
        self.assertEqual(my_pages()["Demands"], [])

    def test_legacy_untick_preserves_locked_mode_and_audit(self):
        cfg = self.cfg
        pages = {"zta": {"View": {"person": [fixture.BOB], "group": []}}}
        doc, warning = cfg.access.read()
        cfg.access.save(dict(doc, portal_page_access=pages), cfg.access.revision(doc, warning), fixture.ADMIN, fixture.sp.now_iso())
        self.assertTrue(cfg.page_allowed(fixture.BOB, "zta"))
        revision = cfg.access.revision(*cfg.access.read())
        change = dict(key="page_zta", role="view", value=False, ids=["legacy:" + fixture.BOB])
        self.assertEqual(self.change([change], subject=fixture.BOB, object_guid="")[0], 303)
        self.assertTrue(cfg.page_enforced("zta"))
        self.assertFalse(cfg.page_allowed(fixture.BOB, "zta"))
        self.assertEqual(self.change([dict(key="page_zta", role="mode", value="open")], revision=revision)[0], 400)
        self.assertIn("SITEA test", self.http("/admin?tab=activity")[1])
        backup = portal_access.yaml_text(cfg.access.read()[0])
        self.assertEqual(portal_access.parse_import(backup, {})["portal_page_access"]["zta"]["mode"], "locked")

    def test_group_sheet(self):
        fields = dict(target_type="group", subject=fixture.base.ONCALL_DN, object_guid="66" * 16)
        tick = dict(key="wf_2", name=fixture.FLOW, role="approve", value=True)
        status, body, _ = self.change([tick, dict(key="page_insights", role="view", value=True)], **fields)
        self.assertEqual(status, 303, body)
        self.assertTrue(self.cfg.page_allowed(fixture.BOB, "insights"))
        for role in ("view", "approve"):
            self.assertEqual(self.cfg.template_grant_keys(fixture.BOB, role), {"wf_2": fixture.FLOW})
        gid = self.cfg.grant_store.active_template_grants()[0]["id"]
        self.assertEqual(self.change([dict(tick, value=False, ids=[gid])], **fields)[0], 303)
        self.assertFalse(self.cfg.template_grant_keys(fixture.BOB, "view"))
        self.assertTrue(self.cfg.page_allowed(fixture.BOB, "insights"))

    def test_mixed_save_requires_separate_requests(self):
        grant = dict(key="jt_1", name=fixture.JOB, role="run", value=True)
        mode = dict(key="page_demands", role="mode", value="open")
        status, body, _ = self.change([grant, mode])
        self.assertEqual(status, 400)
        self.assertIn("save pages and templates as separate changes", body)
        self.assertFalse(self.cfg.grant_store.active_template_grants())
        self.assertTrue(self.cfg.page_enforced("demands"))
        status, body, _ = self.change([mode], split_save="1")
        self.assertEqual(status, 200)
        self.assertEqual(self.change([grant], split_save="1", revision=json.loads(body)["revision"])[0], 200)
        # 1.185.0 re-gate: one Save writes once - the page sends the pages part and keeps grant changes pending
        js = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "roles", "site_portal_stack", "files",
                               "static", "admin.js")).read()
        self.assertNotIn("await send(grants)", js)
        self.assertIn("Template changes are still pending - press Save again", js)
        self.assertIn("carry = {who:current.object_guid || current.cn, reason:fields.reason, expiry:fields.expiry", js)
        self.assertIn("$('#acx-expiry').value = carry.expiry;", js)

    def test_import_refuses_legacy_additions(self):
        store = self.cfg.access
        pages = {"demands": {"Edit": {"person": [fixture.ADMIN], "group": []}}}
        row = dict(template=fixture.JOB, run_groups=["NewGroup"], approve_groups=[], on_portal=True, confirm_again=False)
        for doc, name in ((dict(portal_access.empty(), portal_page_access=pages), fixture.ADMIN),
                          (dict(portal_access.empty(), portal_template_access={"jt_1": row}), "NewGroup")):
            for op in ("preview", "apply"):
                form = dict(op=op, revision=store.revision(*store.read()), document=json.dumps(doc))
                status, body, _ = self.http("/admin", form=form)
                self.assertEqual(status, 400)
                self.assertIn("Use the Access tab", body)
                self.assertIn(name, body)

    def test_import_without_page_rights_removes_them_as_previewed(self):
        store = self.cfg.access
        doc, error = store.read()
        old = {"demands": {"mode": "open", "Edit": {"person": [fixture.ADMIN], "group": []}}}
        self._import_empty(store, dict(doc, portal_page_access=old))
        self.assertEqual(store.read()[0].get("portal_page_access"), {"demands": {"mode": "open"}})      # the page itself stays as it is
        doc, error = store.read()
        old = {"demands": {"Edit": {"person": [fixture.ADMIN], "group": []}}}
        self._import_empty(store, dict(doc, portal_page_access=old))
        self.assertNotIn("Edit", str(store.read()[0].get("portal_page_access")))

    def _import_empty(self, store, doc):
        store.save(doc, store.revision(*store.read()), fixture.ADMIN, "2026-12-28T08:00:00+00:00")
        form = dict(op="preview", revision=store.revision(*store.read()), document=json.dumps(portal_access.empty()))
        status, body, _ = self.http("/admin", form=form)
        self.assertEqual(status, 200, body)
        self.assertRegex(body, r"(?m)^-.*Edit")
        proof = re.search(r'name="proof" value="([^"]+)"', body).group(1)
        sent = html.unescape(re.search(r'name="document" value="([^"]+)"', body).group(1))
        status, body, _ = self.http("/admin", form=dict(form, op="apply", proof=proof, document=sent))
        self.assertEqual(status, 303, body)

    def test_legacy_additions_refused(self):
        store = self.cfg.access
        pages = {"demands": {"Edit": {"person": [fixture.ADMIN], "group": []}}}
        for form in (dict(op="page-access", pages=json.dumps(pages)),
                     dict(op="save", id="jt_1", template=fixture.JOB, add_run_groups="New"),
                     dict(op="save", id="jt_1", template=fixture.JOB, run_groups=["New"])):
            status, body, _ = self.http("/admin", form=dict(form, revision=store.revision(*store.read())))
            self.assertEqual(status, 400)
            self.assertIn("Use the Access tab", body)

    def test_audit_failure_prevents_grant(self):
        store = self.cfg.grant_store
        revision = store.revision()
        with patch.object(store.audit, "append_many", side_effect=OSError("disk full")):
            self.assertEqual(self.change([dict(key="page_ops", role="view", value=True)])[0], 503)
        store.reload()
        self.assertEqual(store.revision(), revision)
        self.assertFalse(store.active_template_grants())
        self.assertFalse(self.cfg.page_allowed(fixture.ALICE, "ops"))
        with patch.object(store.audit, "append", side_effect=OSError("disk full")):
            form = dict(op="grant-add", target_type="person", subject=fixture.ALICE, object_guid=fixture.ALICE_GUID,
                        roles=["run"], expiry="8h", reason="Temporary duties")
            self.assertEqual(self.http("/admin", form=form)[0], 503)
        store.reload()
        self.assertFalse(store.active_grants())

    def test_whole_portal_removal(self):
        store = self.cfg.grant_store
        target = dict(target_type="person", subject=fixture.ALICE, object_guid=fixture.ALICE_GUID)
        roles = ["admin", "run", "approve", "view"]
        grant = store.add_grant(self.cfg, fixture.ADMIN, target, roles, "none", "Temporary duties")
        page = self.http("/admin?tab=grants")[1]
        model = json.loads(html.unescape(re.search(r'id="acx-app" data-model="([^"]+)"', page)[1]))
        person = next(s for s in model["subjects"] if s["object_guid"] == fixture.ALICE_GUID)
        self.assertEqual(person["whole"][0]["id"], grant["id"])
        self.assertCountEqual(person["whole"][0]["roles"], roles)
        form = dict(op="grant-remove", grant_id=grant["id"])
        self.assertEqual(self.http("/admin", form=form)[0], 400)
        with patch.object(store.audit, "append", side_effect=OSError("disk full")):
            self.assertEqual(self.http("/admin", form=dict(form, reason="End duties"))[0], 503)
        self.assertEqual(store.active_grants()[0]["id"], grant["id"])
        self.assertEqual(self.http("/admin", form=dict(form, reason="End duties"))[0], 303)
        self.assertFalse(store.active_grants())
        self.assertEqual(store.audit.read(limit=1)[0]["reason"], "End duties")

    def test_page_only_routes_menu_and_my_access(self):
        self.cfg.my_access = True
        cn = fixture.ALICE
        self.assertEqual(self.change([dict(key="page_ops", role="view", value=True)])[0], 303)
        self.assertFalse(self.cfg.viewer_133(cn))
        self.assertEqual(self.http("/ops", cn)[0], 200)
        self.assertIn("Location: /portal/ops", self.http("/operations", cn)[2])
        self.assertIn("Location: /portal/ops", self.http("/wall", cn)[2])          # 1.189.1: the old address admits whom /ops admits
        for path in ("/", "/jobs", "/docs", "/containers", "/api/containers", "/admin"):
            self.assertEqual(self.http(path, cn)[0], 403, path)
        self.assertIn('href="/portal/ops"', self.http("/my-access", cn)[1])
        pages = json.loads(self.http("/api/access", cn)[1])["pages"]
        self.assertEqual([p["label"] for p in pages if p["levels"]], ["VI & NetApp"])
        self.now += 8 * 3600
        self.assertEqual(self.http("/ops", cn)[0], 403)
        self.assertEqual(self.http("/wall", cn)[0], 403)

    def test_monitoring_data_under_data_rights(self):
        note = "No page of its own: unlocks monitoring data, the network details in job forms, the wall feedback list and the ops-wall report."
        cats = list(dict.fromkeys(p["category"] for p in portal_access.PAGES.values()))
        self.assertEqual(cats, ["Operations", "Zero Trust & Demands", "Data rights"])
        self.assertEqual(portal_access.PAGES["wall"]["category"], "Data rights")
        self.assertEqual(portal_access.PAGES["wall"]["note"], note)
        self.assertEqual(portal_access.PAGES["wall"]["label"], "Monitoring data")
        self.assertEqual(portal_access.PAGES["wall"]["levels"], ("View",))
        self.assertEqual(portal_access.PAGES["wall"]["reports"], ("ops-wall",))
        self.assertNotIn("wall", [k for k, p in portal_access.PAGES.items() if p["category"] == "Operations"])

        html_grants = self.http("/admin?tab=grants")[1]
        model = json.loads(html.unescape(re.search(r'id="acx-app" data-model="([^"]+)"', html_grants)[1]))
        wall_rows = [p for p in model["pages"] if p["key"] == "page_wall"]
        self.assertEqual(len(wall_rows), 1)
        self.assertEqual(wall_rows[0]["menu"], "Data rights")
        self.assertEqual(wall_rows[0]["note"], note)
        self.assertEqual(list(dict.fromkeys(p["menu"] for p in model["pages"])), ["Operations", "Zero Trust & Demands", "Data rights"])
        self.assertEqual(model["pages"][-1]["key"], "page_wall")

        html_legacy = self.http("/admin?tab=page-access")[1]
        legacy_cfg = json.loads(html.unescape(re.search(r'id="page-access" data-config="([^"]+)"', html_legacy)[1]))
        legacy_wall = [p for p in legacy_cfg["pages"] if p["id"] == "wall"]
        self.assertEqual(len(legacy_wall), 1)
        self.assertEqual(legacy_wall[0]["category"], "Data rights")
        self.assertEqual(legacy_wall[0]["note"], note)
        self.assertEqual(legacy_cfg["pages"][-1]["id"], "wall")

        # Same access decisions with and without the right; no menu entry created.
        self.assertNotIn("wall", dict(fixture.sp.visible_operations(self.cfg, fixture.ADMIN)))
        self.assertEqual(self.change([dict(key="page_wall", role="mode", value="locked")])[0], 303)
        self.assertFalse(self.cfg.page_allowed(fixture.ALICE, "wall"))
        self.assertFalse(self.cfg.page_allowed(fixture.BOB, "wall"))
        self.assertEqual(self.change([dict(key="page_wall", role="view", value=True)],
                                     subject=fixture.ALICE, object_guid=fixture.ALICE_GUID)[0], 303)
        self.cfg.grant_store.reload()
        self.assertTrue(self.cfg.page_allowed(fixture.ALICE, "wall"))
        self.assertFalse(self.cfg.page_allowed(fixture.BOB, "wall"))
        self.assertNotIn("wall", dict(fixture.sp.visible_operations(self.cfg, fixture.ALICE)))
        self.assertEqual(self.http("/ops", fixture.ALICE)[0], 403)
        self.assertEqual(self.http("/operations", fixture.ALICE)[0], 404)

    def test_access_layout(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("Chromium required")
        try:
            socket.socket().close()
        except PermissionError:
            self.skipTest("DevTools sockets blocked by sandbox")
        from test_no_side_scroll import CHECK_JS
        page = self.http("/admin?tab=grants")[1].replace("/portal/static/banner.css", "data:text/css,")
        page = page.replace("/portal/static/", STATIC.as_uri() + "/")
        replies = [self.http("/api/admin/ad-search?q=" + q)[1] for q in ("reid", "doe+j")]
        source = self.root / "layout.html"
        source.write_text(page.replace(
            "<head>", "<head><script>window.fetch=async u=>new Response(%s[/reid/.test(u)?0:1])</script>" % json.dumps(replies)))
        cdp = rf.CdpClient(browser, width=1280, height=900)
        self.addCleanup(cdp.close)
        shots = os.environ.get("ACCESS_SHOTS")
        if shots:
            Path(shots).mkdir(parents=True, exist_ok=True)

        def check(stage):
            cdp.js("document.fonts.ready.then(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(true)))))")
            result = cdp.js("%s(%d)" % (CHECK_JS, width))
            if shots:
                cdp.screenshot(str(Path(shots) / f"{width}-{theme}-{stage}.png"))
            self.assertEqual(result["offenders"], [], stage)

        for width in (1280, 800):
            for theme in ("light", "dark"):
                with self.subTest(width=width, theme=theme):
                    cdp.set_viewport(width, 900)
                    cdp.go(source.as_uri() + f"?{width}-{theme}")
                    self.assertTrue(cdp.wait_js("!!document.querySelector('#acx-query')"))
                    cdp.js("document.querySelector('#theme-%s').click()" % theme)
                    self.assertEqual(cdp.js("document.documentElement.dataset.theme"), theme)
                    check("search")
                    cdp.js("const q=document.querySelector('#acx-query'); q.value='doe j'; q.dispatchEvent(new Event('input'))")
                    self.assertTrue(cdp.wait_js("!!document.querySelector('#acx-results .acx-match mark')"))
                    check("results")
                    cdp.js("document.querySelector('#acx-results .acx-match').click()")
                    self.assertTrue(cdp.js("!!document.querySelector('#acx-table table')?.offsetWidth"))
                    check("templates")
                    cdp.js("document.querySelector('#acx-table [data-right]:enabled:not(:checked)').click()")
                    self.assertEqual(cdp.js("document.querySelector('#acx-bar:not([hidden]) [data-action=save]')?.textContent"), "Save 1 change")
                    check("save")
                    cdp.js("document.querySelector('[data-tab=pages]').click()")
                    self.assertFalse(cdp.js("!!document.querySelector('[data-mode]')"))
                    self.assertTrue(cdp.js("document.querySelector('.acx-pages').textContent.includes('Only chosen people')"))
                    self.assertEqual(cdp.js("[...document.querySelectorAll('.acx-pages .acx-area td')].map(e=>e.textContent.trim())"),
                                     ["Operations", "Zero Trust & Demands", "Data rights"])
                    self.assertEqual(cdp.js("document.querySelectorAll('.acx-pages tr:last-child .acx-page-note').length"), 1)
                    self.assertEqual(cdp.js("document.querySelector('.acx-pages .acx-page-note').textContent.trim()"),
                                     portal_access.PAGES["wall"]["note"])
                    check("pages")
                    cdp.js("document.querySelector('[data-action=reset]').click()")
                    cdp.js("const p=document.querySelector('#acx-query'); p.value='reid'; p.dispatchEvent(new Event('input'))")
                    self.assertTrue(cdp.wait_js("/reid/i.test(document.querySelector('#acx-results .acx-match')?.textContent)"))
                    cdp.js("document.querySelector('#acx-results .acx-match').click()")
                    cdp.js("document.querySelector('[data-tab=pages]').click()")
                    cdp.js("document.querySelector('[data-right$=\"/view\"]:enabled:checked').click()")
                    self.assertTrue(cdp.js("document.querySelector('.acx-pages').textContent.includes('Blocked for this person')"))
                    check("blocked")
                    cdp.js("document.querySelector('[data-action=reset]').click()")
                    cdp.js("document.querySelector('[data-tab=who]').click()")
                    cdp.js("const s=document.querySelector('#acx-panel select'); s.value='page_wall'; s.dispatchEvent(new Event('change'))")
                    self.assertTrue(cdp.js("!!document.querySelector('#acx-panel optgroup[label=\"Data rights\"]')"))
                    labels = cdp.js("[...document.querySelectorAll('#acx-panel optgroup')].map(e=>e.label)")
                    self.assertEqual([x for x in labels if x != "Data rights" and not x.startswith(("Templates · ", "Pages · "))], [], labels)
                    self.assertEqual(cdp.js("document.querySelector('.acx-who-note')?.textContent.trim()"),
                                     portal_access.PAGES["wall"]["note"])
                    cdp.js("const s=document.querySelector('#acx-panel select'); s.value='page_demands'; s.dispatchEvent(new Event('change'))")
                    self.assertEqual(cdp.js("document.querySelectorAll('[data-mode]').length"), 2)
                    check("who")
                    cdp.js("document.querySelector('[data-mode][aria-pressed=false]').click()")
                    cdp.js("document.querySelector('[data-action=save]').click()")
                    self.assertTrue(cdp.js("document.querySelector('dialog[open]').textContent.includes('for everyone')"))
                    check("site-save")
                    cdp.js("document.querySelector('dialog[open] button[type=button]').click()")

    def test_browser_who_groups_keep_templates_and_pages_apart(self):
        """A template area with the name of a page group ("Operations") gets its own group: no page under Templates."""
        browser = rf.find_browser()
        if not browser:
            self.skipTest("Chromium required")
        try:
            socket.socket().close()
        except PermissionError:
            self.skipTest("DevTools sockets blocked by sandbox")
        import html as html_mod
        import re
        page = self.http("/admin?tab=grants")[1].replace("/portal/static/banner.css", "data:text/css,")
        page = page.replace("/portal/static/", STATIC.as_uri() + "/")
        found = re.search(r'data-model="([^"]*)"', page)
        model = json.loads(html_mod.unescape(found.group(1)))
        self.assertTrue(model["templates"])
        model["templates"][0]["area"] = "Operations"
        page = page[:found.start(1)] + html_mod.escape(json.dumps(model), quote=True) + page[found.end(1):]
        source = self.root / "same-name.html"
        source.write_text(page.replace("<head>", "<head><script>window.fetch=async u=>new Response('[]')</script>"))
        cdp = rf.CdpClient(browser, width=1280, height=900)
        self.addCleanup(cdp.close)
        cdp.go(source.as_uri())
        self.assertTrue(cdp.wait_js("!!document.querySelector('#acx-query')"))
        cdp.js("document.querySelector('[data-tab=who]').click()")
        groups = cdp.js("[...document.querySelectorAll('#acx-panel optgroup')].map(g=>[g.label,[...g.children].map(o=>o.value)])")
        labels = [g[0] for g in groups]
        self.assertEqual(len(labels), len(set(labels)), labels)
        self.assertIn("Templates · Operations", labels)
        self.assertIn("Pages · Operations", labels)
        for label, values in groups:
            is_page = [v.startswith("page_") for v in values]
            self.assertEqual(is_page, [not label.startswith("Templates · ")] * len(values), label)

    def test_browser_save_undo_and_fit(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("Chromium required")
        page = self.http("/admin?tab=grants")[1].replace("/portal/static/banner.css", "data:text/css,")
        page = page.replace("/portal/static/", STATIC.as_uri() + "/")
        reply = self.http("/api/admin/ad-search?q=" + fixture.ALICE)[1]
        page = page.replace("<head>", "<head><script>window.fetch=async()=>new Response(%s)</script>" % json.dumps(reply))
        for theme in ("light", "dark"):
            for width in (1280, 800):
                with self.subTest(theme=theme, width=width):
                    source = self.root / "editor.html"
                    source.write_text(page.replace("</body>", "<script>" + DRIVER.replace("THEME", theme).replace("QUERY", fixture.ALICE) + "</script></body>"))
                    run = subprocess.run([browser, "--headless", "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage",
                                          "--disable-background-networking", "--dump-dom", "--virtual-time-budget=3000",
                                          "--user-data-dir=" + str(self.root / "profile"), "--window-size=%d,900" % width,
                                          source.as_uri()], capture_output=True, timeout=30)
                    if not run.stdout and b"socket.cc" in run.stderr and b"Operation not permitted" in run.stderr:
                        self.skipTest("Chromium socket creation blocked by sandbox")
                    self.assertEqual(run.returncode, 0, run.stderr.decode(errors="replace")[-500:])
                    output = re.search(r'<pre id="result">([^<]+)</pre>', run.stdout.decode())
                    self.assertIsNotNone(output)
                    result = json.loads(html.unescape(output[1]))
                    self.assertNotIn("error", result)
                    self.assertEqual(result["overflow"], [])
                    self.assertEqual(result["width"], width)
                    self.assertEqual(len(json.loads(result["form"]["changes"])), 1)
                    if width == 800 and theme == "dark":
                        code, body, _ = self.http("/admin", form=result["form"], csrf=False)
                        self.assertEqual(code, 303, body)
                        self.assertTrue(self.cfg.template_grant_keys(fixture.ALICE, "view"))


DRIVER = """
addEventListener('load', async () => {
  const result = {overflow:[], width:innerWidth};
  const get = selector => document.querySelector(selector);
  const click = selector => get(selector).click();
  function check() {
    for (const e of [document.documentElement, ...document.querySelectorAll('#acx-app *')]) {
      if (e.clientWidth && e.scrollWidth > e.clientWidth+1 && getComputedStyle(e).textOverflow !== 'ellipsis')
        result.overflow.push([e.tagName,e.className,e.scrollWidth,e.clientWidth]);
    }
  }
  try {
    click('#theme-THEME');
    if (document.documentElement.dataset.theme !== 'THEME') throw Error('Theme not applied');
    check();
    const q = get('#acx-query');
    q.value = 'QUERY';
    q.dispatchEvent(new Event('input'));
    await new Promise(resolve => setTimeout(resolve, 600));
    check();
    if (!get('.acx-match mark')) throw Error('Missing highlight');
    click('.acx-match');
    check();
    click('[data-right="jt_1/view"]');
    click('[data-action=reset]');
    if (!get('#acx-bar').hidden || get('[data-right="jt_1/view"]').checked) throw Error('Undo failed');
    click('[data-tab=pages]');
    check();
    click('[data-right="page_ops/view"]');
    if (get('dialog[open]') || get('[data-mode]')) throw Error('Unexpected page switch');
    click('[data-action=reset]');
    click('[data-tab=who]');
    check();
    click('[data-tab=templates]');
    click('[data-right="jt_1/view"]');
    click('[data-action=save]');
    check();
    get('#access-save').submit = function () {result.form = Object.fromEntries(new FormData(this));};
    get('#acx-reason').value = 'SITEA';
    click('dialog [type=submit]');
  } catch (e) { result.error = String(e); }
  const out = document.createElement('pre');
  out.id = 'result';
  out.textContent = JSON.stringify(result);
  document.body.append(out);
});
"""


if __name__ == "__main__":
    unittest.main()
