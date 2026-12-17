"""Write the seeded report through the production SQL, then read the live portal model offline."""
import datetime
import json
import re
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import test_portal_ad as portal
import test_servicenow_insights as fixture
import insights_page as live
import site_insights_db as db


class Cursor:
    """Only SQL dialect differences. The real INSERT column lists and values must match."""
    def __init__(self, conn):
        self.cursor = conn.cursor()
        self.sql = []

    def translate(self, sql):
        self.sql.append(sql)
        return sql.replace(" FOR UPDATE", "").replace("%s", "?").replace("UTC_TIMESTAMP()", "CURRENT_TIMESTAMP").split(" ON DUPLICATE KEY")[0]

    def execute(self, sql, args=()):
        self.cursor.execute(self.translate(sql), [str(v) if isinstance(v, datetime.datetime) else v for v in args])

    def executemany(self, sql, rows):
        self.cursor.executemany(self.translate(sql), rows)

    def fetchall(self):
        return self.cursor.fetchall()

    def fetchone(self):
        return self.cursor.fetchone()

    @property
    def lastrowid(self):
        return self.cursor.lastrowid


class Insights(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        seed = fixture.site(True)
        cls.r, cls.mask = seed["r"], seed["mask"]
        cls.options = dict(fixture.HIER_OPTS, _portal=True, excerpt_mask=True)
        cls.model = fixture.F.servicenow_insights_model(cls.r, None, cls.mask, cls.options)
        cls.data = cls.model["_portal"]

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "reports.db"
        self.conn = sqlite3.connect(path)
        self.addCleanup(self.conn.close)
        for sql in db.CREATE:
            sql = re.sub(r", KEY \w+ \([^)]*\)", "", sql.split(" ENGINE=")[0])
            sql = sql.replace("BIGINT UNSIGNED NOT NULL AUTO_INCREMENT", "INTEGER").replace("UNIQUE KEY run_key", "UNIQUE")
            self.conn.execute(sql)
        self.conn.execute(db.VIEWS[0])
        self.reader = live.Reader(lambda: sqlite3.connect(path), mark="?")
        self.cur = Cursor(self.conn)
        self.source = fixture.H.db_source(self.r)
        self.end = self.r["window"]["until"]

    def write(self):
        self.conn.execute("INSERT INTO insights_run (run_id,source,period,window_start,window_end,month,written_at) "
                          "VALUES (1,?,'6m',?,?,'2026-10',CURRENT_TIMESTAMP)", (self.source, self.r["window"]["since"], self.end))
        db.write_portal(self.cur, self.source, 1, self.data)
        self.conn.commit()

    def test_scopes_and_report(self):
        self.assertEqual(self.reader.read({}), live.EMPTY)
        self.write()
        seen = set()
        for node, _, _, depth, _, _, key in self.data["org"]:
            if key not in self.model["scopes"] or depth in seen:
                continue
            seen.add(depth)
            answer = self.reader.read({"scope": [node]})
            f, s = answer["figures"], self.model["scopes"][key]
            self.assertEqual(answer["scope"], node)
            for k in ("incidents", "requests", "resolved"):
                self.assertEqual(f[k], s["counts"][k])
            self.assertEqual((f["response"], f["resolution"], f["open"], f["repeat"]),
                             (s["resp"][0], s["sla"][0], s["backlog"][0], s["came_back"][0]))
            self.assertEqual(len(answer["history"]), 12)
            self.assertEqual(f["outcomes"], s["outcomes"]["now"])
            self.assertEqual([x[1:] for x in answer["trend"]],
                             [[w["opened"], w["resolved"], w["backlog"]] for w in s["weeks"]])
            self.assertTrue(answer["full"]["stale"])
            self.assertIs(answer, self.reader.read({"scope": [node]}))
            json.dumps(answer)
        self.assertGreaterEqual(len(seen), 3)

    def test_filters_and_parameters(self):
        self.write()
        for key, column, value in (("type", "table", "incident"), ("priority", "priority_value", "2")):
            r = dict(self.r, items=[x for x in self.r["items"] if x.get(column) == value])
            s = fixture.F.servicenow_insights_model(r, None, self.mask, fixture.HIER_OPTS)["scopes"]["all"]
            f = self.reader.read({key: [value]})["figures"]
            self.assertEqual((f["incidents"], f["resolution"], f["response"]),
                             (s["counts"]["incidents"], s["sla"][0], s["resp"][0]))
        bad = "x' OR 1=1 --"
        sql, params = live.conditions({"category": [bad]})
        self.assertNotIn(bad, sql)
        self.assertEqual(params, [bad])
        self.assertEqual(self.reader.read({"category": [bad]})["figures"]["opened"], 0)

    def test_queue_replacement_and_privacy(self):
        self.write()
        self.assertTrue(self.data["queue"])
        self.assertTrue(all(row[-1] is None for row in self.data["queue"]))
        self.assertNotRegex(db.CREATE[4], "assignee|caller|description|notes|cmdb_ci|excerpt")
        self.assertNotIn("short_description", json.dumps(self.data["rows"]))
        answer = self.reader.read({})
        self.assertLessEqual(len(answer["rows"]), 25)
        self.assertTrue(answer["total"])
        run = fixture.H.queue_run(dict(self.r, items=[], sla={"open_read": False}), self.options)
        run["run"]["window_end"] = "2026-11-01 01:00:00"
        self.cur.sql.clear()
        self.save(run)
        self.assertFalse(any(re.search("insights_(ticket|org|node|figure)", sql) for sql in self.cur.sql))
        refreshed = self.reader.read({})
        self.assertFalse(refreshed["risk"])
        self.assertEqual(refreshed["total"], 0)
        self.assertEqual(answer["figures"], refreshed["figures"])

    def test_mask_and_reasons(self):
        ticket = {"table": "incident", "sys_id": "test1", "number": "INC0000001", "group": "SITEA",
                  "opened_at": "2026-10-01 10:00:00", "last_update": "2026-10-24 10:00:00",
                  "short_description": "Contact pat@corp.example.mil", "assigned_to": "Pat Example",
                  "priority_value": "1", "reassignment_count": 6, "state": "On hold"}
        sla = {"open_read": True, "open": {"test1": [{"name": "Response", "running": True, "percent": 80,
                                                     "left_s": 1800}]}, "paused": {"test1": "2026-10-01 11:00:00"}}
        facts = dict(self.r, items=[ticket], sla=sla, states={})
        row = fixture.H.queue_run(facts, self.options)["portal"]["queue"][0]
        self.assertEqual(set(row[6].split(",")), {"due", "idle5", "hops", "long"})
        self.assertEqual(row[9], .5)
        self.assertIsNone(row[-1])
        self.assertNotIn("pat@", row[-2])
        opts = dict(self.options, excerpt_mask=False, portal_queue_assignee=True)
        self.assertEqual(fixture.H.queue_run(facts, opts)["portal"]["queue"][0][-2:], [None, "Pat Example"])

    def save(self, run):
        conn = mock.Mock(cursor=lambda: self.cur, commit=self.conn.commit, rollback=self.conn.rollback)
        with mock.patch.object(db, "upgrade_portal"), mock.patch.object(db, "held", return_value=[]):
            return db.write(conn, {"rows": run, "job": "test", "create": False})

    def test_portal_failure_keeps_figures(self):
        self.conn.execute("DROP TABLE insights_queue")
        run = {"run": {"source": self.source, "period": "6m", "window_end": self.end},
               "figures": [["all", "", "incidents", "", 42]], "portal": self.data}
        result = self.save(run)
        self.assertIn("insights_queue", result["portal_error"])
        self.assertEqual(self.conn.execute("SELECT value FROM insights_figure").fetchall(), [(42,)])
        self.assertEqual(self.conn.execute("SELECT portal_meta FROM insights_run").fetchall(), [(None,)])
        self.assertFalse(self.conn.execute("SELECT * FROM insights_org").fetchall())

    def test_missing_schema(self):
        conn = mock.MagicMock()
        conn.cursor.return_value.execute.side_effect = Exception(1054, "unknown column")
        self.assertIn("SA-PINS-05", live.Reader(lambda: conn).read({})["empty"])
        cur = mock.Mock()
        cur.fetchall.return_value = [(x,) for x in db.PORTAL_TABLES]
        cur.fetchone.return_value = None
        with self.assertRaisesRegex(RuntimeError, "portal_meta"):
            db.upgrade_portal(cur, False)
        self.assertFalse(any(c.args[0].startswith("ALTER") for c in cur.execute.call_args_list))

    def test_migration(self):
        cur = mock.Mock()
        cur.fetchall.return_value = [(x,) for x in db.PORTAL_TABLES]
        cur.fetchone.side_effect = [None, None, (1,), (1,)]
        db.upgrade_portal(cur)
        db.upgrade_portal(cur)
        changes = [c.args[0] for c in cur.execute.call_args_list if c.args[0].startswith("ALTER TABLE")]
        self.assertEqual(len(changes), 2)
        self.assertIn("ADD KEY by_filter", changes[1])
        self.assertIn("ADD KEY by_sla", changes[1])

    @unittest.skipUnless(shutil.which("node"), "Node unavailable")
    def test_dom(self):
        self.write()
        script = Path(portal.FILES) / "static/insights.js"
        data = self.reader.read({})
        # Exercise the actual JS with the reader result. No browser, sockets or assets needed.
        probe = r"""
const assert = require('node:assert/strict');
const model = JSON.parse(require('fs').readFileSync(0,'utf8'));
class Element {
  constructor(tag) { this.tag=tag; this.children=[]; this.dataset={}; }
  append(...args) { this.children.push(...args); }
  setAttribute(k,v) { this[k]=v; }
  removeAttribute(k) { delete this[k]; }
  replaceChildren(...args) { this.children=args; }
  addEventListener(k,v) { this[k]=v; }
  focus() {}
  showModal() { this.open=true; }
  get text() { return this.children.map(x=>x.text??x).join(' '); }
  find(cls) { return this.className===cls ? this : this.children.map(x=>x.find?.(cls)).find(Boolean); }
}
const app=new Element('div');
global.document={createElement:t=>new Element(t), createElementNS:(_,t)=>new Element(t),
  getElementById:()=>app,addEventListener(){}};
global.window={addEventListener(k,v){this[k]=v;}};
global.location={search:''};
global.fetch=async()=>({json:async()=>model});
require(process.argv[1]);
setImmediate(async()=>{
  assert.match(app.text,/At a glance/);
  assert.match(app.text,/Teams side by side/);
  app.find('ibox ikpi').click();
  assert.match(app.text,/Next level/);
  location.search='?view=queue';
  await window.popstate();
  assert.match(app.text,/CSV of rows shown/);
  assert(app.text.includes(model.rows[0][1]));
  location.search='?view=teams';
  await window.popstate();
  assert.match(app.text,/Coming in 1.182.0/);
});
"""
        subprocess.run(["node", "-e", probe, str(script)], input=json.dumps(data), text=True, check=True)

    def test_time_and_shell(self):
        now = datetime.datetime(2026, 12, 17, 7, tzinfo=datetime.timezone.utc)
        self.assertFalse(live.freshness("2026-12-17 05:00:00", "Europe/Berlin", 2, now)["stale"])
        cfg = portal.Site(self).cfg(PORTAL_REPORT_DB='{"host":"db.corp.example.mil","user":"report_reader"}')
        page = portal.sp.insights_shell(SimpleNamespace(cfg=cfg, found={}), "Pat", {})
        self.assertTrue(cfg.insights)
        self.assertFalse(portal.Site(self).cfg().insights)
        self.assertIn("Ticket insights", page)
        self.assertIn("api/insights/view", page)
        self.assertIn("insights.js", page)
        self.assertNotIn("<script>", page)
        self.assertNotIn("unsafe-inline", portal.sp.PAGE_CSP)
        self.assertEqual(portal.sp.portal_access.page_routes("/insights", "GET"), [("insights", "View")])
        self.assertEqual(portal.sp.portal_access.page_routes("/api/insights/view", "GET"),
                         portal.sp.portal_access.page_routes("/insights", "GET"))
        css = (Path(portal.FILES) / "static/insights.css").read_text()
        self.assertIn("table-layout:fixed", css)
        self.assertIn("overflow-wrap:anywhere", css)
        self.assertNotRegex(css, r"overflow-x:\s*(auto|scroll)")


if __name__ == "__main__":
    unittest.main()
