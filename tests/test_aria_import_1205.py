#!/usr/bin/env python3
"""Offline Aria import from the generated AAP survey to the packed report rows."""
from contextlib import redirect_stderr, redirect_stdout
import datetime as dt
import io
import json
import os
import ssl
import sys
import time
import unittest
from unittest.mock import Mock, patch

import yaml
from aria_fake import ENV, PASSWORD, TOKEN, Suite, resource
from test_vm_metrics import DAY, NOW, ROOT, Local, PARAMS, VMODL, VIM, center, db, setup, vc
from test_vm_rightsize_db import inventory, samples, PARAMS as READ
from ansible.module_utils import site_aria as api
from ansible.module_utils.site_aap import described_text
import site_vm_aria_import as aria
import site_vmware_rightsize as rs

sys.path.insert(0, str(ROOT / "plugins/filter"))
import vmware_rightsize_filters as sizing

CATALOG = yaml.safe_load((ROOT / "aap/job_templates.yml").read_text())["job_templates"]
ENTRY, = [e for e in CATALOG if e["name"] == "VM - import Aria history"]
MODE, DAYS = ENTRY["survey"]
CHECK, IMPORT = MODE["choices"]


class Database(Local):
    """Use the collector test's SQLite layout with a separate Aria table."""
    def __init__(self):
        super().__init__()
        self.conn.execute(db.CREATE.split(",\n  KEY")[0].replace(db.TABLE, db.ARIA_TABLE) + ")")
        self.busy = False
        self.close = Mock()

    def execute(self, sql, params=()):
        if "GET_LOCK" in sql:
            sql = "SELECT %d" % (not self.busy)
        if "information_schema" in sql:
            return super().execute("SELECT name FROM sqlite_master WHERE type='table' UNION SELECT 'schema_version'")
        if "FROM schema_version" in sql:
            return super().execute("SELECT 1")
        if " ORDER BY utc_day LIMIT " in sql and db.ARIA_TABLE in sql:
            sql = sql.replace(" WHERE ", " WHERE rowid IN (SELECT rowid FROM vm_metric_aria_day WHERE ") + ")"
            self.cur = self.conn.execute(sql.replace("%s", "?"), params)
            return self.cur.rowcount
        return super().execute(sql, params)

    def fetchone(self):
        return self.cur.fetchone()

    def executemany(self, sql, rows):
        if db.ARIA_TABLE not in sql:
            return super().executemany(sql, rows)
        self.conn.executemany(sql.split(" ON DUPLICATE")[0].replace("%s", "?").replace("INSERT INTO", "INSERT OR REPLACE INTO"), rows)

    def dump(self, table):
        return self.conn.execute("SELECT * FROM " + table + " ORDER BY utc_day").fetchall()


class Import(unittest.TestCase):
    def setUp(self):
        self.conn = Database()
        self.addCleanup(self.conn.conn.close)
        self.api = Suite()
        self.env = ENV.copy()
        self.content = center(2)

    def launch(self, mode=CHECK, days=DAYS["choices"][0], check=False, code=None, keys=None):
        module = Mock(params=dict(PARAMS, connect_timeout=10, mode=mode, days=int(days), stat_keys=keys or {}),
                      check_mode=check, no_log_values=set())
        si = Mock()
        si.RetrieveContent.return_value = self.content
        console = io.StringIO()
        with redirect_stdout(console), redirect_stderr(console), patch.dict(os.environ, self.env, clear=True), patch.object(aria, "AnsibleModule", return_value=module), \
                patch.object(api.http.client, "HTTPSConnection", self.api.connection), \
                patch.object(aria.db, "connect", return_value=(self.conn, "")) as connect, \
                patch.multiple(vc, SmartConnect=Mock(return_value=si), Disconnect=Mock(), vim=VIM, vmodl=VMODL), \
                patch.object(time, "time", return_value=NOW), patch.object(aria.signal, "signal"), patch.object(aria.signal, "setitimer"):
            aria.main()
        if mode == CHECK or check:
            connect.assert_not_called()
        result = (module.fail_json if code else module.exit_json)
        self.assertTrue(result.called, (module.fail_json.call_args, module.exit_json.call_args))
        output = result.call_args.kwargs
        if code:
            self.assertIn("SA-ARIA-%02d:" % code, output["msg"])
            self.assertIn("docs/VMWARE.md#aria-troubleshooting", output["msg"])
            self.assertEqual(len(output["msg"].splitlines()), 1)
        for secret in (PASSWORD, TOKEN, ENV["VMWARE_PASSWORD"], ENV["REPORT_DB_PASSWORD"]):
            self.assertNotIn(secret, console.getvalue())
            self.assertNotIn(secret, json.dumps(output))
            self.assertNotIn(secret, repr(self.conn.dump(db.ARIA_TABLE)))
        return output

    def test_survey_and_creation_only_schedule(self):
        self.assertEqual((MODE["question_name"], MODE["choices"], MODE["default"]),
                         ("What should this job do?", ["Check only", "Import"], CHECK))
        self.assertEqual((DAYS["question_name"], DAYS["choices"], DAYS["default"]),
                         ("How many days of history?", ["2", "7", "30", "60", "90"], "30"))
        text = described_text(ENTRY["description"], "SITEA", "SITEA")
        self.assertEqual([line.split(":")[0] for line in text.splitlines()],
                         ["** Does", "** Targets", "** Produces", "** Supports", "** Contact"])
        self.assertEqual(ENTRY["credentials"], ["aria_operations", "vmware", "report_db"])
        self.assertFalse(ENTRY["allow_simultaneous"])
        self.assertTrue(all(q["type"] == "multiplechoice" and q["required"] for q in ENTRY["survey"]))
        job = setup.Templates(Mock(), dict(catalog=[ENTRY], only=[], overwrite=False), False)
        job.inventory = job.org_id = 1
        job.tid = {}
        job.api.call.return_value = (200, {})
        job.write = Mock(return_value={"id": 2})
        steps = [("create", ENTRY, {}, [], None, "")]
        job.steps(steps)
        job.surveys(steps)
        self.assertEqual(job.problems, [])
        job.write.assert_called_with("POST", "job_templates/2/schedules/", dict(
            name=ENTRY["name"], rrule="DTSTART;TZID=Europe/Berlin:20260101T060000 RRULE:FREQ=DAILY;INTERVAL=1",
            enabled=False, extra_data={MODE["variable"]: IMPORT, DAYS["variable"]: DAYS["choices"][0]}))

    def test_survey_through_role(self):
        from test_full_on_purpose import render, tasks
        args = tasks("roles/vmware_vm/tasks/aria_import.yml")[0]["site_vm_aria_import"]
        for mode in MODE["choices"]:
            for days in DAYS["choices"]:
                for check in (True, False):
                    data = {MODE["variable"]: mode, DAYS["variable"]: days, "ansible_check_mode": check}
                    self.assertEqual(render(args["mode"], data), CHECK if check else mode)
                    self.assertEqual(int(render(args["days"], data)), int(days))

    def test_many_vms_and_duplicate_inventory(self):
        self.content = center(26)
        self.api.rows = [resource("r%d" % i, "vm-%d" % i, str(i)) for i in range(26)]
        self.assertEqual(self.launch()["history"]["matched"], 26)
        self.assertEqual(sorted(len(q["resourceId"]) for q in self.api.queries), [1, 1, 25, 25])
        vms = [dict(vcenter="vc", vm_uuid="vm-0", moid=str(i), name="app0000") for i in range(2)]
        report = {}
        self.assertEqual(aria.match([resource()], vms, report), {})
        self.assertEqual(report["unmatched_inventory_count"], 2)

    def test_source_only_for_days_that_count(self):
        self.launch(IMPORT)
        def stats():
            done = inventory()
            p = dict(READ, min_days=1, db_days=2, history_tables=db.history_tables(self.conn))
            self.assertEqual(rs.read_history(self.conn, done, p, NOW), 1)
            return done[0][1]["vms"][0]["stats"]
        st = stats()
        self.assertEqual(st["history_sources"], ["Aria Operations"])
        self.assertEqual(st["samples"], 576)
        db.write(self.conn, {("vc", "vm-0", DAY - dt.timedelta(days=i), 300):
                             (dict(name="app0000", cpus=8, memory_mb=16384), dict(cpu=samples(800))) for i in (0, 1)})
        st = stats()
        self.assertEqual(st["history_sources"], ["vCenter collector"])
        self.assertFalse(st["aria"])
        self.assertEqual(st["cpu_p95"], 8)
        db.prune(self.conn, "vc", DAY + dt.timedelta(days=101), 100, 400)
        self.assertEqual(stats()["history_sources"], ["Aria Operations"])
        db.prune(self.conn, "vc", DAY + dt.timedelta(days=101), 100, 400, table=db.ARIA_TABLE)
        self.assertEqual(db.history(self.conn, db.history_tables(self.conn), "vc", ["vm-0"], DAY, DAY, ["cpu"]), {})

    def test_deadline_and_release_on_inventory_failure(self):
        with patch.object(aria, "inventory", side_effect=aria.Deadline()):
            self.launch(code=9)
        self.assertEqual(self.api.calls[-1], "/auth/token/release")

    def test_check_paging_auth_and_complete_unmatched(self):
        self.api.scheme = "vRealizeOpsToken"
        self.api.rows += [resource("x%d" % i, None, None) for i in range(401)]
        self.api.rows += [resource("conflict", "vm-1", "0"), resource("wrong", "vm-1", "1", "other")]
        self.api.version += TOKEN + PASSWORD
        result = self.launch(IMPORT, check=True)
        self.assertFalse(result["changed"])
        self.assertEqual(self.api.pages, [0, 1, 2])
        self.assertEqual(self.api.calls.count("/versions/current"), 2)
        self.assertEqual(self.api.calls.count("/auth/token/acquire"), 1)
        self.assertEqual(self.api.calls[-1], "/auth/token/release")
        r = result["history"]
        self.assertEqual((r["mode"], r["matched"], r["unmatched_count"]), (CHECK, 1, 403))
        self.assertEqual({x["resource_id"] for x in r["unmatched"]}, {x["identifier"] for x in self.api.rows[1:]})
        self.assertEqual([x["vm_uuid"] for x in r["unmatched_inventory"]], ["vm-1"])
        self.assertEqual((r["first"], r["last"], r["spacing_seconds"]), (str(DAY - dt.timedelta(days=1)), str(DAY), [300]))
        self.assertIn("VMEntityInstanceUUID", r["identifier_names"])
        self.assertTrue(r["complete"])
        self.assertIn("cpu|other", r["alternatives"])
        self.assertEqual(len(r["found"]), 3)
        self.assertIn("8.18", r["version"])
        self.assertEqual(self.conn.dump(db.ARIA_TABLE), [])

    def test_import_idempotent_priority_and_report(self):
        config = dict(name="app0000", cpus=8, memory_mb=16384)
        yesterday = DAY - dt.timedelta(days=1)
        db.write(self.conn, {("vc", "vm-0", DAY, 300): (config, dict(cpu={0: 4200})),
                             ("vc", "vm-0", yesterday, 1800): (config, dict(cpu={0: 8800}))})
        original = self.conn.dump(db.TABLE)
        self.api.rows = [resource(uid=None, name="renamed")]
        self.assertTrue(self.launch(IMPORT)["changed"])
        saved = self.conn.dump(db.ARIA_TABLE)
        self.assertEqual(len(saved), 2)
        self.api.keys["cpu|usage_average"] = ("%", 99)
        self.assertFalse(self.launch(IMPORT)["changed"])
        self.assertEqual(self.conn.dump(db.ARIA_TABLE), saved)
        self.assertEqual(self.conn.dump(db.TABLE), original)
        tables = db.history_tables(self.conn)
        rows = db.history(self.conn, tables, "vc", ["vm-0"], yesterday, DAY, ["cpu", "mem"])["vm-0"]
        self.assertEqual([r[1] for r in rows], [db.ARIA_TABLE, db.TABLE])
        self.assertEqual(db.unpack(rows[0][4], 300), [1234] * 288)
        self.assertEqual(db.unpack(rows[0][5], 300), [2025] * 288)
        self.assertEqual(db.unpack(rows[1][4], 300), [4200] + [db.MISSING] * 287)
        self.assertIsNone(rows[1][5])
        done = inventory()
        with patch.object(rs.db, "connect", return_value=(self.conn, "")):
            self.assertEqual(rs.use_history(done, dict(READ, min_days=1, db_days=2), NOW, ENV), "")
        vm = done[0][1]["vms"][0]
        self.assertEqual(vm["stats"]["samples"], 289)
        vm["stats"]["failed_windows"] = []
        vm["stats"]["year_cpu_day"] = None
        result = sizing.rightsize(vm, dict(min_days=1))
        self.assertIn("History since %s - from vCenter collector / Aria Operations" % yesterday, result["history"])
        self.assertEqual((result["cpu"]["change"], result["mem"]["change"]), ("", ""))
        self.assertEqual(db.prune(self.conn, "vc", DAY + dt.timedelta(days=101), 100, 400, table=db.ARIA_TABLE), [0, 2])
        self.assertEqual(self.conn.dump(db.TABLE), original)
        with self.assertRaises((ValueError, KeyError)):
            db.write(self.conn, {}, table="other")

    def test_no_name_or_ambiguous_match(self):
        for rows in ([resource(uid=None, moid=None)], [resource(), resource("duplicate")],
                     [resource(), resource("r0", "vm-1", "1")], [resource(moid="1")]):
            self.api.rows = rows
            r = self.launch(IMPORT, code=6)["history"]
            self.assertEqual(len(r["unmatched"]), len(rows))
            self.assertEqual(len(r["unmatched_inventory"]), 2)
            self.assertEqual(self.api.calls[-1], "/auth/token/release")
        self.assertFalse(self.conn.dump(db.ARIA_TABLE))

    def test_missing_and_custom_keys(self):
        del self.api.keys["mem|usage_average"]
        r = self.launch()["history"]
        self.assertEqual(r["missing"], ["mem|usage_average"])
        self.assertFalse(self.conn.dump(db.ARIA_TABLE))
        r = self.launch(IMPORT, keys={"cpu": "cpu|other"})["history"]
        self.assertEqual(r["units"]["cpu|other"], ["%"])
        self.assertEqual(self.conn.conn.execute("SELECT cpu_max,mem,ready FROM vm_metric_aria_day").fetchone(), (1000, None, None))
        self.api.keys = {}
        self.launch(code=7)

    def test_bad_statistics_and_partial_read(self):
        self.api.step = 1800000
        self.assertEqual(self.launch(IMPORT, code=7)["history"]["spacing_seconds"], [1800])
        self.api.step = 300000
        self.api.keys["mem|usage_average"] = ("KB", 42)
        self.launch(code=7)
        self.assertFalse(self.conn.dump(db.ARIA_TABLE))
        self.api.partial = True
        self.launch(code=9)
        self.api.partial = False
        self.api.keys["mem|usage_average"] = ("%", 20)
        self.api.fail_batch = (NOW - 86400) * 1000
        r = self.launch(IMPORT, code=5)["history"]
        self.assertFalse(r["complete"])
        self.assertTrue(r["unfinished"])
        self.assertEqual(r["written"], 1)
        self.assertEqual(self.api.calls[-1], "/auth/token/release")
        self.api.fail_batch = None
        self.assertEqual(self.launch(IMPORT)["history"]["written"], 1)

    def test_credentials_tls_login_auth_and_lock(self):
        self.env.pop("ARIA_PASSWORD")
        self.launch(code=1)
        self.assertFalse(self.api.calls)
        self.env = ENV.copy()
        self.api.connect_error = ssl.SSLError(PASSWORD)
        self.launch(code=3)
        self.api.connect_error = None
        self.api.refuse = True
        self.launch(code=4)
        self.assertEqual(self.api.calls, ["/auth/token/acquire"])
        self.api.refuse = False
        self.api.scheme = "unsupported"
        self.launch(code=5)
        self.assertEqual(self.api.calls.count("/versions/current"), 2)
        self.assertEqual(self.api.calls[-1], "/auth/token/release")
        self.api.scheme = "OpsToken"
        self.conn.busy = True
        self.launch(IMPORT, code=8)
        self.assertEqual(self.api.calls[-1], "/auth/token/release")

    def test_deadlines(self):
        with patch.dict(api.API, connect=0.05, read=0.05):
            self.api.connect_delay = 1
            start = time.monotonic()
            self.launch(code=2)
            self.assertLess(time.monotonic() - start, 0.6)
            self.api.connect_delay = 0
            self.api.read_delay = 1
            self.launch(code=9)
            self.assertEqual(self.api.calls[-1], "/auth/token/release")


if __name__ == "__main__":
    unittest.main()
