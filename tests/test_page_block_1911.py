"""One person's effective page rights, from the Access editor through the live handlers."""
import html
import json
from pathlib import Path
import re
import subprocess
import threading
import unittest
from unittest.mock import Mock, patch

import test_admin_access_1850 as editor
from test_portal_template_grants_1590 import ADMIN, ADMIN_GUID, ALICE, BOB, BOB_GUID, base, sp
import portal_access as access
import portal_grants


class PageBlock(unittest.TestCase):
    http = editor.Access.http

    def setUp(self):
        editor.Access.setUp(self)
        self.cfg.demands = self.cfg.my_access = self.cfg.zero_trust = True
        self.cfg.readers.extend([ALICE, ADMIN])
        self.cfg.access_contact = "help@corp.example.mil"
        self.cfg.reports = str(self.root)
        (self.root / "index.json").write_text(json.dumps({"reports": [{"name": "Demands", "page": "custom.html"}]}))
        (self.root / "custom.html").write_text("<title>Demands</title>")
        (self.root / "custom-files").mkdir()
        (self.root / "custom-files/data.csv").write_text("data")
        demands = Mock(schema_error="")
        demands.list_demands.return_value = {}
        self.portal.refresh_soon = lambda: None
        wall = Mock(collector=None, fleet=Mock(cached={"hosts": []}), cached=None, lock=threading.Lock())
        self.handler = sp.make_handler(self.cfg, self.portal, editor.STATIC, demands_db=demands, wall=wall)

    def change(self, role="block", value=True, page="demands", **fields):
        change = dict(key="page_" + page, role=role, value=value)
        if role == "view":
            change["effective"] = True
        target = {} if role == "mode" else dict(subject=BOB, object_guid=BOB_GUID, target_type="person")
        form = dict(op="access-save", changes=json.dumps([change]), reason="SITEA private reason",
                    revision=self.cfg.access.revision(*self.cfg.access.read()), revision_grants=self.cfg.grant_store.revision(),
                    **target)
        form.update(fields)
        return self.http("/admin", form=form)

    def save(self, *args, **kwargs):
        status, body, _ = self.change(*args, **kwargs)
        self.assertEqual(status, 303, body[-1400:])

    def pages(self):
        doc, error = self.cfg.access.read()
        self.assertFalse(error)
        return doc.get("portal_page_access", {})

    def check(self, cn, allowed):
        for path in ("/demands", "/api/demands", "/reports/custom.html", "/reports/custom-files/data.csv"):
            self.assertEqual(self.http(path, cn)[0], 200 if allowed else 403, (path, cn))
        self.assertEqual('href="/portal/demands"' in self.http("/", cn)[1], allowed)

    def test_open_block_and_unblock(self):
        self.assertEqual(self.change("mode", "open", reason=" ")[0], 400)
        self.save("mode", "open")
        self.check(BOB, True)
        scope = self.portal.fix_scope(BOB)
        self.portal.fix_cache.get(BOB, lambda: (scope, ({"n": 7, "by": {}}, {}, {}), {}))
        self.assertEqual(self.portal.summary(BOB)["tofix"], 7)
        self.save("view", False)
        self.assertNotEqual(scope, self.portal.fix_scope(BOB))
        self.assertIsNone(self.portal.summary(BOB)["tofix"])
        self.assertFalse(self.cfg.page_enforced("demands"))
        self.check(BOB, False)
        self.check(ALICE, True)
        self.check(ADMIN, True)
        self.assertEqual(self.http("/api/demands/DMNDN0000001/read", BOB, body={})[0], 403)
        self.assertEqual(self.http("/api/demands/DMNDN0000001/stage", BOB, body={})[0], 403)
        self.cfg.act_enabled = True
        self.assertEqual(self.http("/api/ask-act/history?kind=report&key=old/custom.html", BOB)[0], 403)
        self.cfg.act_enabled = False
        for path in ("/api/access", "/api/admin/page-access?q=" + BOB, "/api/admin/effective-access?q=" + BOB):
            reply = self.http(path, BOB if path == "/api/access" else ADMIN)[1]
            self.assertIn("Blocked for you by an admin", reply)
            self.assertIn(self.cfg.access_contact, reply)
            self.assertNotIn("SITEA private reason", reply)
            self.assertNotIn(ADMIN, reply)
        self.assertIn("Blocked for you by an admin", self.http("/admin?tab=grants&eff=" + BOB)[1])
        self.save("view", True)
        self.check(BOB, True)
        self.assertFalse(self.cfg.grant_store.active_template_grants())
        activity = self.http("/admin?tab=activity")[1]
        for verb in ("Blocked", "Unblocked"):
            self.assertIn(verb + " Reid, Marcus T. from Demands", activity)

    def test_card_identity_without_ad_and_admin_priority(self):
        self.save("mode", "open")
        self.save()
        self.cfg.ad_groups = None
        other = BOB[:-10] + "9876543210"
        self.cfg.readers.extend([other, "LAST.FIRST.M." + BOB[-10:]])
        self.check(other, True)
        self.check(BOB, False)
        self.check("LAST.FIRST.M." + BOB[-10:], False)
        self.cfg.admins.append(BOB)
        self.check(BOB, True)
        self.assertTrue(self.cfg.page_allowed(BOB, "demands", "Edit"))

    def test_locked_sources(self):
        for source in ("group", "tick", "demands", "legacy", "seed"):
            with self.subTest(source=source):
                store = self.cfg.access
                grant = {"person": [ALICE], "group": []}
                if source == "legacy":
                    grant["person"].append(BOB)
                store.save(dict(access.empty(), portal_page_access={"demands": {"Edit": grant}}),
                           store.revision(*store.read()), ADMIN, sp.now_iso())
                if source in ("tick", "group"):
                    target = (dict(subject=base.ONCALL_DN, object_guid=base.ONCALL_GUID, target_type="group")
                              if source == "group" else dict(subject=BOB, object_guid=BOB_GUID))
                    status, body, _ = editor.Access.change(self, [dict(key="page_demands", role="edit", value=True)], **target)
                    self.assertEqual(status, 303, body[-1000:])
                if source == "demands":
                    self.cfg.demands_write_groups = [base.ONCALL_GROUP]
                if source == "seed":
                    self.cfg.page_seeds = {"demands": {"Edit": [base.ONCALL_GROUP]}}
                with patch.object(self.cfg.ad_groups, "has", wraps=self.cfg.ad_groups.has) as member, \
                        patch.object(self.cfg.ad_groups, "group_matches", wraps=self.cfg.ad_groups.group_matches) as matches:
                    if source == "demands":
                        member.side_effect = lambda role, cn, *args: role == "demands_write" and cn == BOB
                    if source == "seed":
                        matches.side_effect = lambda role, cn, *args: iter([(base.ONCALL_GROUP, "cn")] if role == "demands_write" and cn == BOB else [])
                    self.assertTrue(self.cfg.demands_write_allowed(BOB))
                    self.save()
                    self.check(BOB, False)
                    self.check(ALICE, True)
                    self.check(ADMIN, True)
                    self.assertFalse(self.cfg.demands_write_allowed(BOB))
                    self.save(value=False)
                    self.check(BOB, True)
                    self.assertTrue(self.cfg.demands_write_allowed(BOB))
                self.cfg.demands_write_groups = []
                self.cfg.page_seeds = {}
                self.now += 9 * 3600

    def test_effective_tick_drops_only_direct_rights(self):
        self.save("view", True)
        self.check(BOB, True)
        self.save("view", False)
        self.assertFalse(self.cfg.grant_store.active_template_grants())
        self.assertNotIn("blocked", self.pages().get("demands", {}))
        self.save("edit", True)
        self.save("mode", "open")
        self.save("view", False)
        self.check(BOB, False)
        self.assertFalse(self.cfg.grant_store.active_template_grants())
        self.save("mode", "locked")
        self.save("view", True)
        self.check(BOB, True)
        self.assertFalse(self.cfg.demands_write_allowed(BOB))

    def test_edit_down_to_view_in_one_save(self):
        self.save("edit", True)
        grant = self.cfg.grant_store.active_template_grants()[0]["id"]
        change = [dict(key="page_demands", role="view", value=True, effective=True),
                  dict(key="page_demands", role="edit", value=False, ids=[grant])]
        for changes in (change, change[::-1]):
            self.save(changes=json.dumps(changes))
            self.check(BOB, True)
            self.assertFalse(self.cfg.demands_write_allowed(BOB))
            self.save("edit", True)
            grants = [g["id"] for g in self.cfg.grant_store.active_template_grants()
                      for tick in g["templates"] if tick.get("edit")]
            change[1]["ids"] = grants

    def test_edit_tick_counts_on_an_open_page(self):
        self.cfg.requesters = [ADMIN]
        self.save("mode", "open", "zta")
        self.assertTrue(self.cfg.page_allowed(BOB, "zta"))
        self.assertFalse(self.cfg.page_allowed(BOB, "zta", "Edit"))
        self.save("edit", True, "zta")
        self.assertTrue(self.cfg.page_allowed(BOB, "zta", "Edit"))
        self.assertFalse(self.cfg.page_allowed(ALICE, "zta", "Edit"))
        self.save("view", False, "zta")
        self.assertFalse(self.cfg.page_allowed(BOB, "zta", "Edit"))
        self.assertFalse(self.cfg.page_allowed(BOB, "zta"))

    def test_edit_down_to_view_with_a_template_change(self):
        self.save("edit", True)
        grant = self.cfg.grant_store.active_template_grants()[0]["id"]
        browser = editor.rf.find_browser()
        if not browser:
            self.skipTest("Chromium required")
        page = self.http("/admin?tab=grants")[1].replace("/portal/static/banner.css", "data:text/css,")
        page = page.replace("/portal/static/", editor.STATIC.as_uri() + "/")
        reply = self.http("/api/admin/ad-search?q=reid")[1]
        saved = json.dumps(dict(revision="r2", revision_grants=2, blocked={}, direct={"page_demands/view": ["g2"]}))
        page = page.replace("<head>", """<head><script>window.sent=[];window.fetch=async(u,o)=>{
            if (!o?.body) return new Response(%s); sent.push(JSON.parse(o.body.get('changes'))); return new Response(%s)}</script>"""
                            % (json.dumps(reply), json.dumps(saved)))
        source = self.root / "split.html"
        source.write_text(page.replace("</body>", "<script>" + SPLIT_DRIVER + "</script></body>"))
        run = subprocess.run([browser, "--headless", "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage",
                              "--disable-background-networking", "--dump-dom", "--virtual-time-budget=4000",
                              "--user-data-dir=" + str(self.root / "profile"), "--window-size=1280,900", source.as_uri()],
                             capture_output=True, timeout=30)
        if not run.stdout and b"socket.cc" in run.stderr and b"Operation not permitted" in run.stderr:
            self.skipTest("Chromium socket creation blocked by sandbox")
        result = json.loads(html.unescape(re.search(r'<pre id="result">([^<]+)</pre>', run.stdout.decode())[1]))
        self.assertNotIn("error", result)
        first = result["sent"][0]
        self.assertEqual(sorted((c["key"], c["role"], c["value"]) for c in first),
                         [("page_demands", "edit", False), ("page_demands", "view", True)])
        self.assertEqual([c["ids"] for c in first if c["role"] == "edit"], [[grant]])
        self.assertEqual([(c["key"].startswith("page_"), c["role"]) for c in json.loads(result["form"]["changes"])], [(False, "run")])
        status, body, _ = self.change(changes=json.dumps(first), split_save="1")
        self.assertEqual(status, 200, body)
        self.assertEqual(set(json.loads(body)["direct"]), {"page_demands/view"})
        self.check(BOB, True)
        self.assertFalse(self.cfg.demands_write_allowed(BOB))

    def test_blocks_outlive_a_new_controller_and_a_missing_file(self):
        self.save("mode", "open")
        self.save()
        store = self.cfg.access
        again = access.Store(str(self.root), Mock(), lambda *a: None)
        again.path, again.controller, again.log = store.path, "https://new.corp.example.mil", store.log
        self.cfg.access = again
        self.check(BOB, False)
        Path(store.path).rename(store.path + ".away")
        self.check(BOB, False)
        self.assertNotEqual(self.change("mode", "locked", "ops")[0], 303)

    def test_import_restores_page_modes_of_a_damaged_file(self):
        self.save("mode", "open")
        self.save("mode", "locked", "ops")
        store = self.cfg.access
        backup = self.http("/admin", form={"op": "export"})[1]
        form = dict(op="preview", document=backup.replace("open", "locked"), revision=store.revision(*store.read()))
        self.assertEqual(self.http("/admin", form=form)[0], 400)               # a good file: never by import
        Path(store.path).write_text("{")
        form = dict(op="preview", document=backup, revision=store.revision(*store.read()))
        status, body, _ = self.http("/admin", form=form)
        self.assertEqual(status, 200, body[-600:])
        form.update({k: html.unescape(v) for k, v in re.findall(r'name="(proof|document|portal-token)" value="([^"]*)"', body)})
        self.assertEqual(self.http("/admin", form=dict(form, op="apply"))[0], 303)
        self.assertEqual((self.pages()["demands"]["mode"], self.pages()["ops"]["mode"]), ("open", "locked"))

    def test_inherited_group_and_split_save(self):
        group = dict(subject=base.ONCALL_DN, object_guid=base.ONCALL_GUID, target_type="group")
        status, _, _ = editor.Access.change(self, [dict(key="page_demands", role="edit", value=True)], **group)
        self.assertEqual(status, 303)
        self.save("edit", True)
        status, body, _ = self.change("view", False, split_save="1")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["blocked"]["page_demands"], {BOB[-10:]: BOB_GUID})
        self.check(BOB, False)
        self.save("view", True)
        self.assertTrue(self.cfg.demands_write_allowed(BOB))
        self.assertEqual([g["target_type"] for g in self.cfg.grant_store.active_template_grants()], ["group"])

    def test_named_card_and_default_open_page(self):
        self.save("view", False, "ops", object_guid="", expected_name=BOB)
        self.assertEqual(set(self.pages()["ops"]), {"blocked"})
        self.assertFalse(self.cfg.page_enforced("ops"))
        self.assertEqual(self.http("/ops", ALICE)[0], 200)
        self.assertEqual(self.http("/ops", BOB)[0], 403)
        self.save("block", False, "ops")
        self.assertEqual(self.http("/ops", BOB)[0], 200)
        self.assertFalse(self.cfg.grant_store.active_template_grants())

    def test_bad_targets_do_not_write(self):
        self.save("mode", "open")
        path = Path(self.cfg.access.path)
        before = path.read_bytes()
        self.assertIn("A portal admin cannot be blocked", self.change(subject="jane.doe", object_guid=ADMIN_GUID)[1])
        for fields in (dict(subject=ALICE), dict(expected_name="Wrong"), dict(edipi=ALICE[-10:]),
                       dict(target_type="group", subject=base.ONCALL_DN, object_guid=base.ONCALL_GUID),
                       dict(subject="jane.doe", object_guid=ADMIN_GUID),
                       dict(changes=json.dumps([dict(key="page_demands", role="block", value=True, cn=ALICE)]))):
            self.assertEqual(self.change(**fields)[0], 400, fields)
            self.assertEqual(path.read_bytes(), before)
        with patch.object(portal_grants, "_resolve_grant_target", return_value=(
                dict(target_type="person", object_guid=BOB_GUID, cn="Last First", sam="first", upn="", display_name="Last First"),
                None, None)):
            status, body, _ = self.change()
            self.assertEqual(status, 400)
            self.assertIn("SA-PORTAL-51", body)
            self.assertEqual(path.read_bytes(), before)

    def test_preservation_and_validation(self):
        self.save("mode", "open")
        self.save()
        saved = self.pages()["demands"]["blocked"]
        self.assertEqual(saved[0]["edipi"], BOB[-10:])
        for blocks in (saved * 2, saved * 65, {}, [dict(saved[0], extra=True)], [dict(saved[0], edipi=ALICE[-10:])]):
            with self.assertRaises(ValueError):
                access.validate_pages({"demands": {"blocked": blocks}})
        store = self.cfg.access
        exported = self.http("/admin", form={"op": "export"})[1]
        self.assertEqual(access.parse_import(exported, {})["portal_page_access"]["demands"]["blocked"], saved)
        self.save(value=False)
        for document in (exported, access.yaml_text(access.empty())):
            form = dict(op="preview", document=document, revision=store.revision(*store.read()))
            status, body, _ = self.http("/admin", form=form)
            self.assertEqual(status, 200)
            form.update({k: html.unescape(v) for k, v in re.findall(r'name="(proof|document|portal-token)" value="([^"]*)"', body)})
            self.assertEqual(self.http("/admin", form=dict(form, op="apply"))[0], 303)
            self.assertEqual(self.pages()["demands"]["blocked"], saved)
        self.save("mode", "locked")
        self.assertEqual(self.change(changes=json.dumps([dict(key="page_demands", role="mode", value="open"),
                                                        dict(key="page_demands", role="block", value=False)]))[0], 400)
        for form in (dict(op="page-access", pages="{}"), dict(op="save", id="jt_1", template=base.JOB)):
            self.assertEqual(self.http("/admin", form=dict(form, revision=store.revision(*store.read())))[0], 303)
            self.assertEqual(self.pages()["demands"]["blocked"], saved)
        store.controller = "https://aap.corp.example.mil"
        self.assertEqual(self.pages()["demands"]["blocked"], saved)
        self.save("edit", True)
        Path(store.path).write_text("{")
        self.check(BOB, False)
        self.check(ADMIN, True)

    def test_open_shortcuts(self):
        self.cfg.readers = []
        self.cfg.reader_groups = []
        for key in ("ops", "snapshots", "zta", "wall", "ad"):
            self.save(page=key)
            self.assertFalse(self.cfg.page_enforced(key))
        self.cfg.approvers.append(BOB)
        self.assertFalse(self.portal.can_validate_zta(BOB))
        self.cfg.act_enabled = True
        with patch.object(sp.snapshot_inventory, "ACTIONS", ("health",)), patch.object(sp, "template_allowed", return_value=True):
            self.assertFalse(self.portal.snapshots_by_template(BOB))
            self.assertTrue(self.portal.snapshots_by_template(ALICE))
            self.assertTrue(self.portal.snapshot_selection(BOB, {})[1])
            pages = json.loads(self.http("/api/ask-act/vmware/meta", BOB)[1])["allowed_pages"]
            self.assertFalse({"snapshots", "ops"}.intersection(pages))
        for path in ("/ops", "/wall", "/ops/snapshots", "/api/ops/snapshots", "/zta", "/api/wall/summary", "/static/world-land.js"):
            self.assertEqual(self.http(path, BOB)[0], 403, path)
        self.assertNotIn('href="/portal/ops"', self.http("/", BOB)[1])
        self.portal.aap.inventory_items = Mock(return_value={"items": [{"kind": "host", "name": "sw01"}]})
        node = {"nodes": [{"name": "sw01", "is_network": True, "network_class": "Switch", "network_summary": "LLDP evidence"}]}
        with patch.object(sp.wall_model, "classify_fleet_nodes", return_value=node):
            for cn in (ALICE, BOB):
                item = json.loads(self.http("/api/inventory?q=sw", cn)[1])["items"][0]
                self.assertEqual("network_summary" in item, cn == ALICE)

    def test_browser_person_and_site_saves(self):
        browser = editor.rf.find_browser()
        if not browser:
            self.skipTest("Chromium required")
        self.save("mode", "open")
        page = self.http("/admin?tab=grants")[1].replace("/portal/static/banner.css", "data:text/css,")
        page = page.replace("/portal/static/", editor.STATIC.as_uri() + "/")
        reply = self.http("/api/admin/ad-search?q=reid")[1]
        page = page.replace("<head>", "<head><script>window.fetch=async()=>new Response(%s)</script>" % json.dumps(reply))
        source = self.root / "editor.html"
        for theme in ("light", "dark"):
            source.write_text(page.replace("</body>", "<script>" + DRIVER.replace("THEME", theme) + "</script></body>"))
            for width in (1280, 800):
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
                self.assertEqual(result["width"], width)
                form = result["form"]
                self.assertEqual([c["role"] for c in json.loads(form["changes"])], ["view"])
                self.assertEqual(json.loads(result["site"]["changes"])[0]["role"], "mode")
                self.assertNotIn("target_type", result["site"])
        self.assertEqual(self.http("/admin", form=form, csrf=False)[0], 303)
        self.check(BOB, False)
        self.check(ALICE, True)


DRIVER = """
addEventListener('load', async () => {
  const result = {width:innerWidth};
  const get = selector => document.querySelector(selector);
  const click = selector => get(selector).click();
  const fit = () => {
    if (document.documentElement.scrollWidth > innerWidth) throw Error('Horizontal scroll');
  };
  try {
    click('#theme-THEME');
    const post = get('#access-save');
    const original = post.innerHTML;
    post.submit = function () {result.site = Object.fromEntries(new FormData(this));};
    click('[data-tab=who]');
    const picker = get('#acx-panel select');
    picker.value = 'page_demands';
    picker.dispatchEvent(new Event('change'));
    fit();
    click('[data-mode="page_demands/locked"]');
    click('[data-action=save]');
    if (!get('dialog').textContent.includes('This changes Demands for everyone.') ||
        !get('dialog').textContent.includes('people and groups keep it, everybody else loses it.')) throw Error('Impact');
    get('#acx-reason').value = 'SITEA';
    click('dialog [type=submit]');
    post.innerHTML = original;
    click('[data-action=reset]');
    const q = get('#acx-query');
    q.value = 'reid';
    q.dispatchEvent(new Event('input'));
    await new Promise(resolve => setTimeout(resolve, 600));
    click('#acx-results .acx-match');
    click('[data-tab=pages]');
    const view = '[data-right="page_demands/view"]';
    if (get('[data-mode]') || !get(view).checked || get(view).disabled) throw Error('Person view');
    fit();
    click(view);
    if (get(view).checked || !get('#acx-panel').textContent.includes('Blocked for this person')) throw Error('Block');
    fit();
    click('[data-action=save]');
    if (!get('dialog').textContent.includes('- Demands for Reid, Marcus T. only')) throw Error('Review');
    post.submit = function () {result.form = Object.fromEntries(new FormData(this));};
    get('#acx-reason').value = 'SITEA';
    click('dialog [type=submit]');
  } catch (e) { result.error = String(e); }
  const out = document.createElement('pre');
  out.id = 'result';
  out.textContent = JSON.stringify(result);
  document.body.append(out);
});
"""


SPLIT_DRIVER = """
addEventListener('load', async () => {
  const result = {};
  const get = selector => document.querySelector(selector);
  const click = selector => {
    if (!get(selector)) throw Error('No ' + selector + ' in ' + get('#acx-app').innerText.slice(0,900));
    get(selector).click();
  };
  const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
  try {
    const q = get('#acx-query');
    q.value = 'reid';
    q.dispatchEvent(new Event('input'));
    await wait(600);
    click('#acx-results .acx-match');
    click('#acx-table [data-right$="/run"]:enabled:not(:checked)');
    click('[data-tab=pages]');
    click('[data-right="page_demands/edit"]');
    click('[data-right="page_demands/view"]');
    click('[data-action=save]');
    get('#acx-reason').value = 'SITEA';
    click('dialog [type=submit]');
    await wait(300);
    result.sent = sent;
    get('#access-save').submit = function () {result.form = Object.fromEntries(new FormData(this));};
    document.querySelectorAll('dialog[open]').forEach(d => d.close());
    click('[data-action=save]');
    if (!get('#acx-reason').value) get('#acx-reason').value = 'SITEA';
    click('dialog [type=submit]');
    await wait(300);
  } catch (e) { result.error = String(e); }
  const out = document.createElement('pre');
  out.id = 'result';
  out.textContent = JSON.stringify(result);
  document.body.append(out);
});
"""

if __name__ == "__main__":
    unittest.main()
