#!/usr/bin/env python3
"""1.159.0: dashboard groups - word rules (portal_ops_groups), the shared page-group store (admins only, CSRF, Activity),
the page wiring (ops-kit.js loaded, no inline style), and the JS grouping rules (page group wins, first rule wins, Not
grouped last, planned never raises a group) run in node when node is there."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path[:0] = [str(ROOT / "plugins" / "module_utils"), str(ROOT / "plugins" / "filter"),
                str(ROOT / "roles" / "site_portal_stack" / "files"), str(HERE)]

import ops_groups  # noqa: E402
from page_access_fixture import grant_pages  # noqa: E402
import test_portal_template_grants_1590 as T  # noqa: E402

STATIC = ROOT / "roles" / "site_portal_stack" / "files" / "static"
H1 = "host:vc01:esx-sql02"


class RuleTests(unittest.TestCase):
    def test_parse_mapping_list_and_bad_values(self):
        rules, warn = ops_groups.parse_rules('{"Testing": ["test", "TST"], "Backup": "bkp"}')
        self.assertEqual(rules, [{"name": "Testing", "words": ["test", "tst"]}, {"name": "Backup", "words": ["bkp"]}])
        self.assertEqual(warn, [])
        rules, warn = ops_groups.parse_rules([{"name": "A", "words": ["ok", "bad word!"]}, "x", {"name": "", "words": ["a"]}])
        self.assertEqual(rules, [{"name": "A", "words": ["ok"]}])
        self.assertEqual(len(warn), 3)
        self.assertEqual(ops_groups.parse_rules("not json")[0], [])
        self.assertTrue(ops_groups.parse_rules("not json")[1])
        self.assertEqual(ops_groups.parse_rules(5)[0], [])

    def test_words_and_first_rule_wins(self):
        self.assertEqual(ops_groups.words_of("esx-Test-bkp01.corp"), ["esx", "test", "bkp01", "bkp", "corp"])
        rules = ops_groups.parse_rules({"Testing": ["test"], "Backup": ["bkp"]})[0]
        self.assertEqual(ops_groups.match_rule("esx-test-bkp01", rules), ("Testing", ["Backup"]))
        self.assertEqual(ops_groups.match_rule("esx01", rules), ("", []))
        self.assertEqual(ops_groups.match_rule("contest01", rules), ("", []))       # whole words only


class StoreTests(unittest.TestCase):
    setUp = T.TemplateGrantTests.setUp
    http = T.TemplateGrantTests.http

    def post(self, who, body, csrf=True):
        return self.http("/api/ops/groups", who, body=body, csrf=csrf)

    def test_shared_groups_admin_only_csrf_and_activity(self):
        self.cfg.admins.append(T.CAROL)
        code, body, _ = self.http("/api/ops/groups", T.CAROL)
        self.assertEqual(code, 200, body)
        doc = json.loads(body)
        self.assertTrue(doc["shared"])
        self.assertTrue(doc["can_edit"])
        self.cfg.page_access_enforce = True
        # a viewer needs an ops page grant first, then reads them (the wall TV) but never changes them
        self.assertEqual(self.http("/api/ops/groups", T.BOB)[0], 403)
        grant_pages(self.cfg, ["ops"], [T.BOB])
        code, body, _ = self.http("/api/ops/groups", T.BOB)
        self.assertEqual(code, 200)
        self.assertFalse(json.loads(body)["can_edit"])
        self.assertEqual(self.post(T.BOB, {"op": "create", "name": "Mine", "members": [H1], "revision": 0})[0], 403)
        self.assertEqual(self.post(T.CAROL, {"op": "create", "name": "SQL", "members": [H1], "revision": 0}, csrf=False)[0], 403)
        code, body, _ = self.post(T.CAROL, {"op": "create", "name": "SQL cluster", "members": [H1], "revision": 0})
        self.assertEqual(code, 200, body)
        gid = json.loads(body)["groups"][0]["id"]
        # an old revision is refused (another change came first)
        self.assertEqual(self.post(T.CAROL, {"op": "rename", "id": gid, "name": "X", "revision": 0})[0], 409)
        self.assertEqual(self.post(T.CAROL, {"op": "create", "name": "<b>", "members": [], "revision": 1})[0], 409)
        self.assertEqual(self.post(T.CAROL, {"op": "rename", "id": gid, "name": "SQL", "revision": 1})[0], 200)
        self.assertEqual(self.post(T.CAROL, {"op": "delete", "id": gid, "revision": 2})[0], 200)
        events = [r for r in self.portal.log.read() if r.get("event") == "ops_groups_changed"]
        self.assertEqual(len(events), 3)
        code, page, _ = self.http("/admin?tab=activity", T.ADMIN)
        self.assertIn("Groups changed", page)
        self.assertIn("New group SQL cluster", page)

    def test_default_mode_from_settings(self):
        self.cfg.admins.append(T.CAROL)
        code, body, _ = self.http("/api/ops/groups", T.CAROL)
        self.assertEqual(json.loads(body)["default_mode"], "cluster")
        self.cfg.ops_group_default = "name"
        code, body, _ = self.http("/api/ops/groups", T.CAROL)
        self.assertEqual(json.loads(body)["default_mode"], "name")

    def test_damaged_file_reads_as_no_page_groups(self):
        grant_pages(self.cfg, ["ops"], [T.BOB])
        (self.root / "ops-groups.json").write_text("{nope")
        code, body, _ = self.http("/api/ops/groups", T.BOB)
        self.assertEqual(code, 200)
        doc = json.loads(body)
        self.assertEqual(doc["groups"], [])
        self.assertTrue(any("could not be read" in w for w in doc["warnings"]))

    def test_page_loads_the_kit_and_has_no_inline_style(self):
        grant_pages(self.cfg, ["ops"], [T.BOB])
        code, page, _ = self.http("/ops", T.BOB)
        self.assertEqual(code, 200)
        self.assertLess(page.index("static/ops-kit.js"), page.index("static/vi-netapp.js"))
        self.assertIn('data-groups-src="/portal/api/ops/groups"', page)
        self.assertNotIn(" style=", page)


class JsTests(unittest.TestCase):
    def test_static_has_no_inline_style_markup(self):
        for name in ("ops-kit.js", "vi-netapp.js", "admin.js"):
            src = (STATIC / name).read_text(encoding="utf-8")
            self.assertNotIn("style=", src, name)
            self.assertNotIn(".style.", src.replace("el.style", ""), name) if name == "admin.js" else None

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_group_rules_in_the_kit(self):
        script = """
global.window = {addEventListener(){}, matchMedia(){return {matches:false}}}; global.localStorage = {getItem(){return null}, setItem(){}};
require(%s);
const K = window.OpsKit;
const items = [{id:'a', n:'esx-test01', s:'warning'}, {id:'b', n:'esx-test-bkp02', s:'ok'}, {id:'c', n:'esx-bkp03', s:'maint'},
               {id:'d', n:'esx-sql04', s:'critical'}, {id:'e', n:'esx05', s:'unknown'}];
const rules = [{name:'Testing', words:['test']}, {name:'Backup', words:['bkp']}];
const g = K.groupItems(items, {keyOf:x=>'host:'+x.id, nameOf:x=>x.n, stateOf:x=>x.s, rules, mode:'all', order:'worst',
  pageGroups:[{name:'SQL', members:['host:d', 'host:a']}]});
console.log(JSON.stringify(g.map(x=>[x.name, x.source, x.worst, x.items.map(i=>i.id), Object.keys(x.also)])));
const R = K.groupRotator({every: 5}); const open = R.state(g);
console.log(JSON.stringify([Object.keys(open), R.pinned, R.list]));
console.log(K.groupItems(items, {keyOf:x=>x.id, nameOf:x=>x.n, stateOf:x=>x.s, rules, mode:'none'}));
""" % json.dumps(str(STATIC / "ops-kit.js"))
        out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        lines = out.stdout.strip().splitlines()
        groups = json.loads(lines[0])
        # page group SQL wins over the word rule (esx-test01 is in SQL), worst first, Not grouped last
        self.assertEqual(groups[0], ["SQL", "page", "critical", ["a", "d"], []])
        self.assertEqual(groups[1], ["Testing", "rule", "ok", ["b"], ["host:b"]])          # also Backup
        self.assertEqual(groups[2], ["Backup", "rule", "maint", ["c"], []])                # planned never raises it
        self.assertEqual(groups[-1][0], "Not grouped")
        opened, pinned, rot = json.loads(lines[1])
        self.assertEqual(pinned, ["page:SQL"])                                             # critical: always open, never rotated
        self.assertNotIn("page:SQL", rot)
        self.assertEqual(len(opened), 2)
        self.assertEqual(lines[2], "null")


    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_automatic_cluster_and_name_bands(self):
        # 1.177.0: cluster / name bands need no settings; rules and page groups are ignored there; a name band of one joins Other
        script = """
global.window = {addEventListener(){}, matchMedia(){return {matches:false}}}; global.localStorage = {getItem(){return null}, setItem(){}};
require(%s);
const K = window.OpsKit;
const items = [{id:'a', n:'esx-prod01', c:'Prod', s:'ok'}, {id:'b', n:'esx-prod02', c:'Prod', s:'critical'},
               {id:'c', n:'esx-dev01', c:'Dev', s:'ok'}, {id:'d', n:'mgmt', c:'', s:'warning'}];
const stem = x => x.n.replace(/[-_ ]*\\d+$/, '') === x.n ? '' : x.n.replace(/[-_ ]*\\d+$/, '');
const o = {keyOf:x=>'host:'+x.id, nameOf:x=>x.n, stateOf:x=>x.s, rules:[{name:'Testing', words:['prod']}],
           pageGroups:[{name:'Mine', members:['host:a']}], order:'worst'};
for (const mode of ['cluster', 'name']) {
  const g = K.groupItems(o.items = items, Object.assign({}, o, {mode, autoOf: (x, m) => m === 'cluster' ? x.c : stem(x)}));
  console.log(JSON.stringify(g.map(x=>[x.name, x.source, x.by, x.worst, x.items.map(i=>i.id)])));
  console.log(JSON.stringify(K.groupHeader(g[0], (t, c, k) => typeof k === 'string' ? k : '', {open: true}).filter(Boolean)));
}
""" % json.dumps(str(STATIC / "ops-kit.js"))
        out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        lines = out.stdout.strip().splitlines()
        cluster = json.loads(lines[0])
        self.assertEqual(cluster, [["Prod", "auto", "cluster", "critical", ["a", "b"]], ["Dev", "auto", "cluster", "ok", ["c"]],
                                   ["Other", "none", "cluster", "warning", ["d"]]])
        self.assertIn("by cluster", json.loads(lines[1]))
        name = json.loads(lines[2])
        # esx-dev alone joins Other; mgmt has no number
        self.assertEqual(name, [["esx-prod", "auto", "name", "critical", ["a", "b"]], ["Other", "none", "name", "warning", ["d", "c"]]])
        self.assertIn("by name", json.loads(lines[3]))


if __name__ == "__main__":
    unittest.main(verbosity=1)
