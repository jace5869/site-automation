"""Write the seeded report through the production SQL, then read the live portal model offline."""
import datetime
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import jinja2
import yaml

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
            self.assertEqual(f["resolve_h"], s["median_h"][0])
            self.assertEqual(len(answer["history"]), 12)
            self.assertEqual(f["outcomes"], s["outcomes"]["now"])
            self.assertEqual([x[1:] for x in answer["trend"]],
                             [[w["opened"], w["resolved"], w["backlog"]] for w in s["weeks"]])
            self.assertTrue(answer["full"]["stale"])
            self.assertIs(answer, self.reader.read({"scope": [node]}))
            json.dumps(answer)
        self.assertGreaterEqual(len(seen), 3)

    def test_history_fills_only_missing_monthly_figure(self):
        self.write()
        month, _, sla = next(row for row in self.reader.read({})["history"] if row[2] is not None)
        self.save({"run": {"source": self.source, "period": "month", "month": month, "window_end": month + "-28"},
                   "figures": [["all", "", "response_met_pct", "", 12.5]]})
        self.reader.cache.clear()
        self.assertIn([month, 12.5, sla], self.reader.read({})["history"])

    def test_refresh_requires_view_and_run(self):
        sp, cn = portal.sp, portal.JDOE_CN
        cfg = portal.Site(self).cfg()
        app = sp.Portal(cfg, aap=mock.Mock())
        app.refresh = mock.Mock()
        action = {"aap": {"type": "job", "name": "ServiceNow - ticket insights"}, "vars": {}, "who": [cn]}
        app.actions["refresh_test"] = action
        handler = sp.make_handler(cfg, app, str(Path(portal.FILES) / "static"))
        portal.grant_pages(cfg, ["ops"], [cn])
        self.assertFalse(sp.template_allowed(cfg, cn, action))
        self.assertEqual(app.launch(cn, "", "refresh_test", {})[0], 403)
        token = app.token(cn)
        with mock.patch.object(app, "launch", wraps=app.launch) as launch:
            for path, mime, body in (("/actions/", "application/x-www-form-urlencoded", "portal-token=" + token),
                                     ("/api/actions/", "application/json", "{}")):
                req = object.__new__(handler)
                req.path = path + "refresh_test"
                req.client_address = ("127.0.0.1", 0)
                req.headers = {"X-SSL-Client-Verify": "SUCCESS", "X-SSL-Client-S-DN": portal.JDOE,
                               "Host": "portal.example.mil", "Origin": "https://portal.example.mil",
                               "X-Portal-Token": token, "Content-Type": mime, "Content-Length": str(len(body))}
                req.rfile = io.BytesIO(body.encode())
                req._send = lambda code, *args, **kw: code
                self.assertEqual(req.do_POST(), 403)
            self.assertEqual(launch.call_count, 2)
        portal.grant_pages(cfg, ["insights"], [cn])
        self.assertTrue(sp.template_allowed(cfg, cn, action))
        self.assertFalse(sp.template_allowed(cfg, cn, dict(action, who=[])))

    def test_cut_initializes_tables_without_snapshot(self):
        rows = fixture.H.servicenow_insights_db_runs(
            dict(self.r, tables=[dict(table="incident", window_cut=True, cut="2026-10-01 00:00:00")]), self.model, self.options, self.mask)
        conn = mock.MagicMock()
        cur = conn.cursor.return_value
        result = db.write(conn, dict(rows=rows, job="test", create=True))
        self.assertEqual(result["written"]["runs"], 0)
        sql = [c.args[0] for c in cur.execute.call_args_list]
        for table in db.PORTAL_TABLES:
            self.assertIn("CREATE TABLE IF NOT EXISTS " + table, " ".join(sql))
        self.assertFalse(any(q.startswith(("INSERT", "UPDATE", "DELETE")) for q in sql))
        cur.executemany.assert_not_called()
        tasks = yaml.safe_load((Path(portal.ROOT) / "roles/servicenow_insights/tasks/db_write.yml").read_text())
        msg = jinja2.Template(tasks[-1]["ansible.builtin.debug"]["msg"])
        self.assertEqual(msg.render(ansible_check_mode=False, _sni_db_runs=rows, servicenow_insights_max_records=20000,
                                    _sni_db_w=dict(result, ok=True)),
                         "WARNING - run cut at 20000 records - portal snapshot not written "
                         "(raise servicenow_insights_max_records or lower servicenow_insights_months)")

    def test_deploy_and_reader_status(self):
        tasks = yaml.safe_load((Path(portal.FILES).parent / "tasks/main.yml").read_text())
        env = jinja2.Environment()
        env.filters["bool"] = bool
        msg = env.from_string(next(t["ansible.builtin.debug"]["msg"] for t in tasks
                                   if t.get("name") == "Report database | Ticket insights"))
        self.assertEqual(msg.render(_portal_rdb=False), "Ticket insights: off - no Report database credential")
        for flags in [(True, False), (False, True)]:
            self.assertEqual(msg.render(_portal_rdb=True, portal_insights=flags[0], servicenow_insights_db=flags[1]),
                             "Ticket insights: off - portal_insights or servicenow_insights_db false")
        conn = mock.MagicMock()
        reader = live.Reader(lambda: conn)
        for error, status in [(Exception(1146), "waiting - insights_org missing: run ServiceNow - ticket insights (full)"),
                              (Exception(1142), "off - report_reader cannot read insights_org (SA-PINS-02)"), (None, "on")]:
            conn.cursor.return_value.execute.side_effect = error
            probe = portal.site_report_db.insights_status(conn.cursor.return_value)
            self.assertEqual(msg.render(_portal_rdb=True, portal_insights=True, _portal_rdb_check=dict(insights=probe)),
                             "Ticket insights: " + status)
            self.assertEqual(reader.available(), status == "on")
            self.assertEqual(reader.reason, "" if status == "on" else status)

    def test_admin_only_off_reason(self):
        sp = portal.sp
        cfg = portal.Site(self).cfg()
        cfg.insights = True
        cfg.admins = [portal.JDOE_CN]
        conn = mock.MagicMock()
        conn.cursor.return_value.execute.side_effect = Exception(1146, "private detail")
        reader = live.Reader(lambda: conn)
        with mock.patch.object(live, "Reader", return_value=reader):
            handler = sp.make_handler(cfg, sp.Portal(cfg, aap=mock.Mock()), str(Path(portal.FILES) / "static"))
        req = object.__new__(handler)
        cfg.readers = ["OTHER"]
        self.assertFalse(cfg.viewer_133(portal.JDOE_CN))
        req.headers = {"X-SSL-Client-Verify": "SUCCESS", "X-SSL-Client-S-DN": portal.JDOE, "X-Real-IP": "192.0.2.1"}
        req._send = lambda code, body, *args, **kw: (code, str(body))
        for req.path in ("/insights", "/api/insights/view"):
            code, body = req.do_GET()
            self.assertEqual(code, 404)
            self.assertIn("waiting - insights_org missing", body)
            self.assertNotIn("private detail", body)
        cfg.admins = []
        cfg.readers = [portal.JDOE_CN]
        portal.grant_pages(cfg, ["insights"], [portal.JDOE_CN])
        code, body = req.do_GET()
        self.assertEqual(code, 200)
        self.assertIn("SA-PINS-05", body)

    def test_disabled_admin_and_regular_reader(self):
        sp = portal.sp
        cfg = portal.Site(self).cfg()
        cfg.insights = False
        handler = sp.make_handler(cfg, sp.Portal(cfg, aap=mock.Mock()), str(Path(portal.FILES) / "static"))
        req = object.__new__(handler)
        req.path = "/api/insights/view"
        req._who = lambda api: portal.JDOE_CN
        req._send = lambda code, body: body["error"]
        for cfg.report_db, reason in [({}, "SA-PINS-07"), ({"host": "192.0.2.1"}, "SA-PINS-08")]:
            cfg.admins = [portal.JDOE_CN]
            self.assertIn(reason, req.do_GET())
            cfg.admins = []
            self.assertEqual(req.do_GET(), "Ticket insights is off.")

    def test_menu_appears_after_the_first_run_without_a_deploy(self):
        sp = portal.sp
        cfg = portal.Site(self).cfg()
        cfg.insights = True
        reader = mock.Mock()
        reader.available.side_effect = [False, True]
        clock = [1000.0]
        started = []
        thread = lambda target, daemon: started.append(target) or mock.Mock()
        with mock.patch.object(live, "Reader", return_value=reader), \
                mock.patch.object(sp.time, "monotonic", side_effect=lambda: clock[0]), \
                mock.patch.object(sp.threading, "Thread", side_effect=thread):
            handler = sp.make_handler(cfg, sp.Portal(cfg, aap=mock.Mock()), str(Path(portal.FILES) / "static"))
            self.assertFalse(cfg.insights)              # no tables at start: no menu entry
            req = object.__new__(handler)
            req.path, req.client_address, req.headers = "/healthz", ("192.0.2.1", 0), {}
            req._send = lambda code, *args, **kw: code
            req.do_GET()
            self.assertEqual(started, [])               # not again within 5 minutes
            clock[0] += 301
            req.do_GET()
            self.assertEqual(len(started), 1)
            started[0]()
            self.assertTrue(cfg.insights)               # the job made its tables: the menu entry shows

    def test_unknown_scope(self):
        self.write()
        answer = self.reader.read({"scope": ["unknown"]})
        self.assertIn("Unknown", answer["empty"])
        self.assertNotIn("rows", answer)
        self.assertNotIn("figures", answer)
        self.assertEqual(self.reader.read({})["scope"], "all")

    def test_bounded_reads(self):
        self.write()
        self.conn.execute("UPDATE insights_ticket SET category=sys_id")
        self.conn.execute("UPDATE insights_queue SET reasons='due,unassigned',age_days=12,left_h=2,hold_reason='Wait'")
        self.conn.commit()
        calls = []
        execute = self.cur.execute

        def record(sql, args):
            calls.append((sql, args))
            execute(sql, args)

        self.cur.execute = record
        query = dict(reason=["due"], age=["10"], left=["4"], assignment=["unassigned"], hold=["Wait"],
                     page=["2"], sort=["group"])
        reader = live.Reader(None)
        result = reader.snapshot(self.cur, query)
        self.assertEqual(len(result["categories"]), 200)
        self.assertEqual(result["page"], 2)
        details = [(sql, args) for sql, args in calls if "excerpt" in sql]
        self.assertEqual(len(details), 1)
        sql, args = details[0]
        self.assertTrue(sql.endswith("LIMIT %s OFFSET %s"))
        self.assertEqual(args[-2:], (25, 25))
        for test in ("reasons LIKE %s", "age_days>=%s", "left_h<=%s", "hold_reason=%s"):
            self.assertIn(test, sql)
        self.assertTrue(any("GROUP BY bucket" in sql for sql, _ in calls))
        group = result["rows"][0][0]
        subset = reader.snapshot(self.cur, dict(query, scope=[group], group=[group]))
        self.assertTrue(subset["rows"])
        self.assertEqual({r[0] for r in subset["rows"]}, {group})
        self.assertIn("node_id IN (%s)", calls[-1][0])
        self.assertIn("node_id=%s", calls[-1][0])

    def test_resolve_median_equals_the_report(self):
        items = [dict(next(x for x in self.r["items"] if x["table"] == kind),
                      opened_at="2026-10-02 16:00:00", done_at=done, active=False)
                 for kind, done in (("incident", "2026-10-05 09:00:00"), ("sc_req_item", "2026-10-02 16:30:00"))]
        opts = dict(self.options, business_hours={"start": "08:00", "end": "17:00"})
        model = fixture.F.servicenow_insights_model(dict(self.r, items=items), None, self.mask, opts)
        self.data = model["_portal"]
        self.write()
        # the report's own resolve time: elapsed hours, incidents only (Fri 16:00 -> Mon 09:00 = 65 h), whatever business_hours says
        self.assertEqual(model["scopes"]["all"]["median_h"][0], 65)
        self.assertEqual(self.reader.read({})["figures"]["resolve_h"], model["scopes"]["all"]["median_h"][0])
        self.assertIsNone(self.reader.read({"type": ["request"]})["figures"]["resolve_h"])

    def test_sensitive_tasks_and_errors(self):
        import yaml
        tasks = Path(db.__file__).parents[1] / "tasks"
        for path in tasks.glob("*.yml"):
            todo = yaml.safe_load(path.read_text())
            while todo:
                task = todo.pop()
                todo.extend(task.get("block", []))
                if "site_insights_db" in task or "site_servicenow_insights" in task or "_sni_db" in task.get("ansible.builtin.set_fact", {}):
                    self.assertTrue(task.get("no_log"), task["name"])
        breach = (tasks / "breach.yml").read_text()
        self.assertIn("_snb.error | default('ServiceNow was not read', true) | truncate(300)", breach)   # the reason, kept short
        self.assertNotIn("report_text", breach)
        self.assertEqual(db.short_error(Exception(1142, "private record")), "MySQL error 1142")
        self.assertNotIn("private", db.short_error(RuntimeError("private record")))

    def test_db_failure_status(self):
        for required in (True, False):
            module = mock.Mock(check_mode=False, params={"mode": "write", "required": required, "warn": True,
                                                         "host": "private", "rows": {"ticket": "private"}})
            module.fail_json.side_effect = module.exit_json.side_effect = SystemExit
            with mock.patch.object(db, "AnsibleModule", return_value=module) as constructor, \
                    mock.patch.object(db, "HAS_PYMYSQL", True), \
                    mock.patch.object(db, "connect", side_effect=Exception(1045, "private")), self.assertRaises(SystemExit):
                db.main()
            self.assertTrue(constructor.call_args.kwargs["no_log"])
            self.assertNotIn("private", str(module.mock_calls))
            result = module.fail_json if required else module.exit_json
            self.assertEqual(result.call_args.kwargs["error"], "MySQL error 1045")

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

    def test_full_finishing_after_hourly_preserves_queue(self):
        hourly = fixture.H.queue_run(dict(self.r, items=[], sla={"open_read": False}), self.options)
        hourly["run"]["window_end"] = "2026-11-01 01:00:00"
        self.assertNotIn("portal_error", self.save(hourly))
        full = {"run": {"source": self.source, "period": "6m", "window_end": self.end}, "portal": self.data}
        self.assertTrue(self.data["queue"])
        self.assertNotIn("portal_error", self.save(full))
        self.assertTrue(any("portal_meta IS NOT NULL" in sql and "FOR UPDATE" in sql for sql in self.cur.sql))
        self.assertEqual(self.conn.execute("SELECT period FROM insights_run ORDER BY run_id").fetchall(),
                         [("queue",), ("6m",)])
        self.assertEqual(self.reader.read({})["total"], 0)

    def test_hourly_report_folder(self):
        tasks = yaml.safe_load((Path(db.__file__).parents[1] / "tasks/breach.yml").read_text())
        name = jinja2.Template(next(t["vars"]["_report_name"] for t in tasks if "_snb_page" in t.get("vars", {})))
        full = "ServiceNow - ticket insights"
        self.assertEqual(name.render(awx_job_template_name=full + " (about to breach)"), full)
        self.assertEqual(name.render(awx_job_template_name=full), "")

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
        self.assertFalse(any(re.search("insights_(ticket|org|node|figure|detail)", sql) for sql in self.cur.sql))
        refreshed = self.reader.read({})
        self.assertFalse(refreshed["risk"])
        self.assertEqual(refreshed["total"], 0)
        self.assertEqual(answer["figures"], refreshed["figures"])

    def test_queue_details(self):
        self.write()
        self.conn.execute("UPDATE insights_queue SET last_update='2026-10-24 10:00:00', hold_reason='Awaiting caller', "
                          "reasons='unassigned', left_h=2")
        self.conn.commit()
        q = {"assignment": ["unassigned"], "hold": ["Awaiting caller"], "sort": ["updated"]}
        result = self.reader.read(q)
        self.assertEqual(result["rows"][0][-2:], ["2026-10-24 10:00", "Awaiting caller"])
        self.assertEqual(result["total"], sum(result["ages"]["unassigned"]))
        self.assertFalse(self.reader.read(dict(q, assignment=["assigned"]))["rows"])
        self.assertFalse(self.reader.read(dict(q, hold=["Other"]))["rows"])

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
        self.assertEqual(row[12], ticket["last_update"])
        running = sla["open"]["test1"][0]
        running.update(breached=True, planned_end="2026-10-15 01:00:00")
        late = fixture.H.queue_run(facts, self.options)["portal"]["queue"][0]
        self.assertIn("breached", late[6])
        self.assertLess(late[9], -24)
        self.assertIsNone(row[-1])
        self.assertNotIn("pat@", row[-2])
        opts = dict(self.options, excerpt_mask=False, portal_queue_assignee=True)
        self.assertEqual(fixture.H.queue_run(facts, opts)["portal"]["queue"][0][-2:], [None, "Pat Example"])

    def save(self, run):
        conn = mock.Mock(cursor=lambda: self.cur, commit=self.conn.commit, rollback=self.conn.rollback)
        with mock.patch.object(db, "upgrade_portal"), mock.patch.object(db, "held", return_value=[]):
            return db.write(conn, {"rows": run, "job": "test", "create": False})

    def test_deadlock_replays_report_and_portal(self):
        run = {"run": {"source": self.source, "period": "6m", "window_end": self.end},
               "figures": [["all", "", "incidents", "", 42]], "portal": self.data}
        execute = self.cur.execute
        scans = []

        def locked(sql, args=()):
            if sql.startswith("SELECT period FROM insights_run"):
                scans.append(args)
                if len(scans) == 1:
                    raise Exception(1213, "deadlock")
            execute(sql, args)

        with mock.patch.object(self.cur, "execute", locked), mock.patch.object(db.time, "sleep") as sleep:
            result = self.save(run)
        sleep.assert_called_once()
        self.assertNotIn("portal_error", result)
        self.assertEqual(len(scans), 2)
        self.assertEqual(sum(q.startswith("INSERT INTO insights_run") for q in self.cur.sql), 2)
        self.assertEqual(self.conn.execute("SELECT value FROM insights_figure").fetchall(), [(42,)])
        self.assertTrue(self.conn.execute("SELECT portal_meta FROM insights_run").fetchone()[0])

    def test_lock_timeout_falls_back_after_three_attempts(self):
        run = {"run": {"source": self.source, "period": "6m", "window_end": self.end}, "portal": self.data}
        with mock.patch.object(db, "write_portal", side_effect=Exception(1205, "timeout")) as write, \
                mock.patch.object(db.time, "sleep") as sleep:
            result = self.save(run)
        self.assertEqual((write.call_count, sleep.call_count), (3, 2))
        self.assertEqual(result["portal_error"], "MySQL error 1205")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM insights_run").fetchone()[0], 1)

    def test_portal_failure_keeps_figures(self):
        self.conn.execute("DROP TABLE insights_queue")
        run = {"run": {"source": self.source, "period": "6m", "window_end": self.end},
               "figures": [["all", "", "incidents", "", 42]], "portal": self.data}
        result = self.save(run)
        self.assertEqual(result["portal_error"], "Database operation failed")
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

    def test_check_counts_detail_table(self):
        conn = mock.Mock()
        cur = conn.cursor.return_value
        cur.fetchone.side_effect = [("8.4", "report_reader@%"), (1,)]
        cur.fetchall.side_effect = [[("GRANT SELECT",)], [(name,) for name in db.OBJECTS]]
        with mock.patch.object(db, "held", return_value=[]):
            result = db.check(conn)
        self.assertIn("insights_detail", result["portal_tables"]["present"])
        lines = fixture.H.servicenow_insights_db_check_lines(dict(result, ok=True))
        self.assertEqual(lines[1], "Tables and views: all 15 there, schema version 1; portal tables: 3 of 3")

    def test_queue_without_detail_table(self):
        cur = mock.Mock()
        cur.fetchall.return_value = [("insights_org",), ("insights_queue",)]
        conn = mock.Mock(cursor=lambda: cur)
        with mock.patch.object(db, "write_reports", return_value={}):
            for portal, missing in (({"queue": []}, False), (self.data, True)):
                result = db.write_transaction(conn, {"create": False}, [{"portal": portal}], False)
                self.assertEqual("portal_error" in result, missing)

    def test_migration(self):
        cur = mock.Mock()
        cur.fetchall.return_value = [(x,) for x in db.PORTAL_TABLES]
        cur.fetchone.side_effect = [None, None, None, (1,), (1,), (1,)]
        db.upgrade_portal(cur)
        db.upgrade_portal(cur)
        changes = [c.args[0] for c in cur.execute.call_args_list if c.args[0].startswith("ALTER TABLE")]
        self.assertEqual(len(changes), 3)
        self.assertIn("ADD KEY by_filter", changes[1])
        self.assertIn("ADD KEY by_sla", changes[1])
        self.assertIn("ADD last_update DATETIME, ADD hold_reason VARCHAR(190)", changes[2])

    @unittest.skipUnless(shutil.which("node"), "Node unavailable")
    def test_dom(self):
        self.write()
        script = Path(portal.FILES) / "static/insights.js"
        data = self.reader.read({"view": ["perf"]})
        data["detail"].update(self.reader.read({"view": ["teams"]})["detail"])
        self.assertEqual(data["full"]["zone"], self.r["window"]["time_zone"])
        now = datetime.datetime(2026, 12, 17, 7, 15, tzinfo=datetime.timezone.utc)
        data["queue"] = live.freshness("2026-12-17 02:15:00", "Asia/Tokyo", 2, now)
        # Exercise the actual JS with the reader result. No browser, sockets or assets needed.
        probe = r"""
const assert = require('node:assert/strict');
const model = JSON.parse(require('fs').readFileSync(0,'utf8'));
class Element {
  constructor(tag) { this.tag=tag; this.children=[]; this.dataset={}; this.style={setProperty(){}}; this.value=""; }
  append(...args) { this.children.push(...args); }
  setAttribute(k,v) { this[k==='class'?'className':k]=v; }
  removeAttribute(k) { delete this[k]; }
  replaceChildren(...args) { this.children=args; }
  addEventListener(k,v) { this[k]=v; }
  querySelector(tag) { return this.tag===tag ? this : this.children.map(x=>x.querySelector?.(tag)).find(Boolean); }
  get childElementCount() { return this.children.length; }
  get textContent() { return this.text; }
  getBoundingClientRect() { return {left:20,bottom:100}; }
  focus() {}
  showModal() { this.open=true; }
  get text() { return this.children.map(x=>x.text??x).join(' '); }
  find(cls) { return this.className===cls ? this : this.children.map(x=>x.find?.(cls)).find(Boolean); }
}
const app=new Element('div');
global.document={createElement:t=>new Element(t), createElementNS:(_,t)=>new Element(t),
  getElementById:()=>app,addEventListener(){}};
global.window={addEventListener(k,v){this[k]=v;}};
global.innerWidth=800;
global.innerHeight=900;
global.location={search:''};
global.Date=class extends Date { constructor(){ super('2026-12-17T07:15:00Z'); } };
global.fetch=async()=>({json:async()=>model});
require(process.argv[1]);
setImmediate(async()=>{
  assert.match(app.text,/At a glance/);
  assert.match(app.text,/Teams side by side/);
  const local = new Date().toLocaleTimeString('en-GB',{timeZone:model.full.zone,hour:'2-digit',minute:'2-digit'});
  assert(app.text.includes('Checked '+local+' '+model.full.zone));
  assert(app.text.includes('Queue data from '+model.queue.read+' (stale) · 5 h old'));
  assert(!app.text.includes('Updated '));
  assert.match(app.find('itrend').text,/Break-even · /);
  assert.match(app.find('iteams').find('igroupname').text,/ ›$/);
  assert.match(app.text,/target 90%/);
  assert.match(app.text,/target 95%/);
  app.find('ibox ikpi').click();
  assert.match(app.text,/Next level/);
  model["org"].push(['site','SITEA','all',1],['unit','Operations','site',1],['team','Hosting','unit',1],
    ['gleaf','Service Desk','team',1]);
  model.rows[0][0]='gleaf';
  model.rows[0][6]=-399.9;
  model.states=['1','2','3','6','7'];
  location.search='?view=queue&state=2';
  await window.popstate();
  assert.match(app.text,/CSV of rows shown/);
  assert.doesNotMatch(app.find('ifields').text,/\b(Met|Missed)\b/);
  assert.match(app.find('ifields').text,/Due soon/);
  assert(app.text.includes('Checked 16:15 Asia/Tokyo'));
  assert(app.text.includes(model.rows[0][1]));
  assert.match(app.text,/Breached 16 d ago/);
  assert(!app.text.includes('-399.9'));
  assert.match(app.text,/New In progress On hold Resolved Closed/);
  assert.match(app.text,/State · In progress/);
  const group=app.find('igroupname');
  assert.equal(group.text,'SITEA › … › Hosting › Service Desk');
  assert.equal(group.title,'All assignment groups › SITEA › Operations › Hosting › Service Desk');
  model.rows[0][6]=0.5;
  model.rows[0][3]='due';
  await window.popstate();
  assert(app.text.includes('30 min (business)'));
  model.rows[0][6]=410;
  await window.popstate();
  assert(app.find('iqueue').text.includes('410.0 business h'));
  model.risk=false;
  await window.popstate();
  assert.match(app.text,/SA-PINS-06 · Running SLAs not measured/);
  model.scope='gleaf';
  await window.popstate();
  assert(app.find('imiddle').text.includes('Operations'));
  const scope=app.find('ifield').querySelector('button');
  app.querySelector=tag=>tag==='.ifield button'?scope:Element.prototype.querySelector.call(app,tag);
  scope.click();
  const picker=app.find('ipicker istill');
  assert.match(picker.text,/Browse by site/);
  const input=picker.querySelector('input');
  input.value='SITEA Hosting Desk';
  input.oninput();
  assert(picker.querySelector('mark'));
  assert.match(picker.text,/Matches · 1/);
  location.search='?view=teams';
  await window.popstate();
  assert.match(app.text,/All-stars/);
  location.search="?view=perf";
  await window.popstate();
  assert.match(app.text,/Response and resolution/);
  location.search="?view=demand";
  await window.popstate();
  assert.match(app.text,/Most requested items/);
  app.dataset.launch='/run';
  model.empty='No full snapshot';
  await window.popstate();
  assert.match(app.text,/Run now/);
});
"""
        subprocess.run(["node", "-e", probe, str(script)], input=json.dumps(data), text=True, check=True)

    def test_detail_matches_report(self):
        self.write()
        seen = set()
        for node, _, _, depth, _, _, key in self.data["org"]:
            if key not in self.model["scopes"] or depth in seen:
                continue
            seen.add(depth)
            detail = self.reader.read({"view": ["perf"], "scope": [node]})["detail"]
            expected = self.model["scopes"][key]
            self.assertEqual(detail["changes"]["emergency"], expected["changes"]["emergency"])
            for k in ("aging", "reopen7", "matrix", "lifecycle", "quality", "requests", "pingpong", "heat", "ctasks"):
                self.assertEqual(detail[k], expected[k], (key, k))
            self.assertEqual([{k: v for k, v in row.items() if k != "subcategories"} for row in detail["categories"]],
                             expected["categories"]["rows"][:25])
            self.assertNotIn("stars", detail)
            self.assertEqual(detail["survey"]["avg"], expected["survey"]["avg"])
            self.assertEqual(detail["hold"]["open"], expected["hold"]["open"])
            if "stars" in expected:
                team = self.reader.read({"view": ["teams"], "scope": [node]})["detail"]
                self.assertEqual(team["stars"]["people"], expected["stars"]["people"])
        self.assertGreaterEqual(len(seen), 3)
        for priority in ("1", "3", "5"):
            subset = dict(self.r, items=[x for x in self.r["items"] if str(x.get("priority_value")) == priority
                                        and x["table"] in ("incident", "sc_req_item", "change_request")])
            expected = fixture.F.servicenow_insights_model(subset, None, self.mask, fixture.HIER_OPTS)["scopes"]["all"]
            overview = self.reader.read({"view": ["overview"], "priority": [priority]})
            self.assertNotIn("detail", overview)
            self.assertEqual(overview["figures"]["repeat"], expected["came_back"][0])
            demand = self.reader.read({"view": ["demand"], "priority": [priority]})
            detail = demand["detail"]
            if priority == "5":
                self.assertEqual((overview["figures"]["repeat"], demand["figures"]["repeat"], detail["came_back"][0]),
                                 (0, 0, 0))
            for k in ("came_back", "heat", "matrix", "aging", "requests", "quality", "reopen", "lifecycle"):
                self.assertEqual(detail[k], expected[k], (priority, k))
        full = self.reader.read({"view": ["perf"]})
        result = full["detail"]
        rate = self.model["scopes"]["all"]["came_back"][0]
        self.assertEqual((full["figures"]["repeat"], result["came_back"][0]), (rate, rate))
        self.assertEqual(len(result["breaches"]), 25)
        more = self.reader.read({"view": ["perf"], "list": ["breaches"], "part": ["2"]})["detail"]
        self.assertNotEqual(result["breaches"], more["breaches"])
        self.assertNotIn("sys_id", json.dumps(more))

    def test_detail_read_bounds_and_reuse(self):
        self.write()
        node = next(row[0] for row in self.data["org"] if row[0].startswith("g"))
        for priority in ("1", "5"):
            result = self.reader.snapshot(self.cur, {"view": ["perf"], "scope": [node], "priority": [priority]})
            self.assertIn("detail", result)
        self.assertEqual(sum("SELECT payload FROM insights_detail" in sql for sql in self.cur.sql), 1)
        for sql in self.cur.sql:
            if "SELECT node_id,number,priority,snapshot_done" in sql:
                self.assertIn("node_id IN", sql)
                self.assertIn("snapshot_done>=", sql)
                self.assertIn("LIMIT", sql)
        self.conn.execute("UPDATE insights_run SET written_at='2026-11-02 12:00:00'")
        with mock.patch.object(live, "DETAIL_BYTES", 1):
            self.assertNotIn("detail", self.reader.snapshot(self.cur, {"view": ["perf"]}))
        self.assertEqual(sum("SELECT payload FROM insights_detail" in sql for sql in self.cur.sql), 1)

    def test_detail_short_window_and_history(self):
        self.write()
        period = next(p for p in self.data["meta"]["periods"] if p["name"] == "1m")
        window = dict(self.r["window"], since=live.sql_time(period["a"]), until=live.sql_time(period["b"]),
                      prev_since=live.sql_time(period["ca"]))
        expected = fixture.F.servicenow_insights_model(dict(self.r, window=window), None, self.mask, fixture.HIER_OPTS)["scopes"]["all"]
        result = self.reader.read({"view": ["perf"], "period": ["1m"]})
        detail = result["detail"]
        self.assertEqual(detail["initial"]["all"], expected["backlog"][1])
        self.assertEqual(detail["requests"], expected["requests"])
        self.assertEqual(detail["survey"]["avg"], expected["survey"]["avg"])
        self.assertEqual(detail["aging"], expected["aging"])
        self.assertTrue(detail["history"])
        for node, months in detail["backlog"].items():
            self.assertEqual(len(months), 12)
            self.assertEqual(months[-1], result["teams"][node]["backlog"])
        self.assertTrue(all(len(v) == 12 for v in detail["history"].values()))
        self.assertTrue(all(a != b for route, n in detail["routes"] for a, b in zip(route, route[1:])))

    def test_detail_masked_fixes_and_drafts(self):
        issue = self.model["scopes"]["all"]["issues"][0]["name"]
        step = "Check 192.0.2.12 and send results to pat@corp.example.mil"
        state = {"fixes": {issue: {"source": "tix", "steps": [step], "kb": {"title": step, "steps": [step]}}}}
        for enabled in (True, False):
            opts = dict(self.options, excerpt_mask=enabled)
            model = fixture.F.servicenow_insights_model(self.r, state, self.mask, opts)
            fixes = model["_portal"]["detail"][0]["state"]["fixes"]
            self.assertEqual(len(fixes), 1)
            stored = json.dumps(fixes)
            self.assertNotIn("192.0.2.12", stored)
            self.assertNotIn("pat@", stored)
            self.assertEqual("Check" in stored, enabled)
            self.assertEqual("[ip]" in stored, enabled)

    def test_detail_privacy_and_replacement(self):
        self.write()
        self.assertTrue(self.data["detail"][0]["names"])
        hidden = fixture.F.servicenow_insights_model(self.r, None, self.mask,
                    dict(self.options, portal_people=False, excerpt_mask=False))["_portal"]
        self.assertFalse(hidden["detail"][0]["names"])
        raw = json.dumps(hidden["detail"])
        for mapping in self.data["detail"][0]["names"].values():
            for name in mapping.values():
                self.assertNotIn(name, raw)
        for key in ("short_description", "close_notes", "caller", "caller_id", "work_notes"):
            self.assertNotIn('"'+key+'":', raw)
        for key in ("short_description", "close_notes", "cmdb_ci"):
            self.assertNotIn(max((x.get(key) or "" for x in self.r["items"]), key=len), raw)
        self.conn.execute("DELETE FROM insights_ticket")
        db.write_portal(self.cur, self.source, 1, hidden)
        self.conn.commit()
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM insights_detail").fetchone()[0], len(hidden["detail"]))
        self.assertNotIn("stars", self.reader.read({"view": ["teams"]})["detail"])

    @unittest.skipUnless(shutil.which("google-chrome") or shutil.which("chromium"), "Chromium unavailable")
    def test_report_layout(self):
        self.write()
        model = {v: self.reader.read({"view": [v]}) for v in ("perf", "demand", "teams")}
        cfg = portal.Site(self).cfg(PORTAL_REPORT_DB='{"host":"db.corp.example.mil","user":"report_reader"}')
        page = portal.sp.insights_shell(SimpleNamespace(cfg=cfg, found={}, token=lambda cn: "t"), "Pat", {})
        static = (Path(portal.FILES) / "static").resolve().as_uri() + "/"
        page = page.replace('/portal/static/banner.css', 'data:text/css,').replace('/portal/static/', static)
        page = page.replace("<head>", "<head><script>window.fetch=async()=>({json:async()=>(" +
                            json.dumps(model).replace("<", "\\u003c") + ")[new URLSearchParams(location.search).get('view')]});</script>")
        driver = """
        addEventListener('load',async()=>{
          const bad=[];
          for (const theme of ['light','dark']) {
            document.documentElement.dataset.theme=theme;
            const view=new URLSearchParams(location.search).get('view');
            const title={perf:'Response and resolution',demand:'After hours',teams:'All-stars'}[view];
            await new Promise(resolve=>setTimeout(resolve,100));
            if (!document.body.innerText.includes(title)) bad.push('missing '+view);
            for(const e of [document.documentElement,...document.querySelectorAll('#ins-app,#ins-app *')]) {
              if(e.clientWidth && getComputedStyle(e).display!=='inline' && e.scrollWidth>e.clientWidth+1)
                bad.push([theme,view,e.tagName,e.className,e.clientWidth,e.scrollWidth]);
            }
          }
          document.body.textContent='LAYOUT'+JSON.stringify(bad);
        });
        """
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "layout.html"
            src.write_text(page.replace("</body>", "<script>"+driver+"</script></body>"))
            for width in (800, 1280):
                for view in ("perf", "demand", "teams"):
                    result = subprocess.run([shutil.which("google-chrome") or shutil.which("chromium"), "--headless",
                        "--no-sandbox", "--disable-gpu", "--disable-background-networking", "--dump-dom",
                        "--virtual-time-budget=3000", "--window-size=%d,900" % width, "--user-data-dir="+tmp+"/profile",
                        src.as_uri()+"?view="+view], capture_output=True, timeout=30, text=True)
                    if not result.stdout and "socket.cc" in result.stderr and "Operation not permitted" in result.stderr:
                        self.skipTest("Chromium socket creation blocked by sandbox")
                    self.assertTrue("LAYOUT[]" in result.stdout, result.stderr[-350:]+result.stdout[-700:])
            shots = os.environ.get("INSIGHTS_SHOTS")
            if shots:   # pictures for a look check (light and dark, both widths)
                for theme in ("light", "dark"):
                    pic = Path(tmp) / ("shot-%s.html" % theme)
                    pic.write_text(page.replace("<html", '<html data-theme="%s"' % theme, 1))
                    for width in (800, 1280):
                        for view in ("perf", "demand", "teams"):
                            subprocess.run([shutil.which("google-chrome") or shutil.which("chromium"), "--headless", "--no-sandbox",
                                "--disable-gpu", "--hide-scrollbars", "--virtual-time-budget=3000", "--window-size=%d,2600" % width,
                                "--user-data-dir="+tmp+"/profile", "--screenshot=%s/%s-%d-%s.png" % (shots, view, width, theme),
                                pic.as_uri()+"?view="+view], capture_output=True, timeout=30)

    def test_time_and_shell(self):
        now = datetime.datetime(2026, 12, 17, 7, tzinfo=datetime.timezone.utc)
        self.assertFalse(live.freshness("2026-12-17 05:00:00", "Europe/Berlin", 2, now)["stale"])
        cfg = portal.Site(self).cfg(PORTAL_REPORT_DB='{"host":"db.corp.example.mil","user":"report_reader"}')
        page = portal.sp.insights_shell(SimpleNamespace(cfg=cfg, found={}, token=lambda cn: "t"), "Pat", {})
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
