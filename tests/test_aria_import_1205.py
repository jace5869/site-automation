#!/usr/bin/env python3
"""Offline Aria import from the generated AAP survey to the packed report rows.
1.205.0 fix round: each review P1 has a test named test_p1_* that fails on the first build (f5f07817)."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import datetime as dt
import io
import json
import os
import re
import ssl
import sys
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import yaml
from aria_fake import ENV, PASSWORD, TOKEN, Suite, resource, rid
from test_vm_metrics import DAY, NOW, ROOT, Local, PARAMS, VMODL, VIM, center, db, setup, vc
from test_vm_rightsize_db import inventory, samples, PARAMS as READ
from ansible.module_utils import site_aria as api
from ansible.module_utils import site_report_db as rdb
from ansible.module_utils.site_aap import described_text
import site_vm_aria_import as aria
import site_vmware_rightsize as rs

sys.path.insert(0, str(ROOT / "plugins/filter"))
import vmware_rightsize_filters as sizing

CATALOG = yaml.safe_load((ROOT / "aap/job_templates.yml").read_text())["job_templates"]
ENTRY, = [e for e in CATALOG if e["name"] == "VM - import Aria history"]
MODE, DAYS = ENTRY["survey"]
CHECK, IMPORT = MODE["choices"]
YESTERDAY, BEFORE = DAY - dt.timedelta(days=1), DAY - dt.timedelta(days=2)
EARLY = int(dt.datetime(2026, 12, 28, 5, 0, tzinfo=dt.timezone.utc).timestamp())    # the schedule: 06:00 Berlin
FAULT = NS(InvalidLogin=type("InvalidLogin", (Exception,), {}), NoPermission=type("NoPermission", (Exception,), {}))
VIM_FAULT = NS(fault=FAULT, **vars(VIM))
NO_MATCH = "not imported: no instance UUID match"


def ms(day):
    return int(dt.datetime.combine(day, dt.time(), dt.timezone.utc).timestamp()) * 1000


def with_template(content, uuid="vm-0"):
    """A template sharing a live VM's instance UUID."""
    retrieve = content.propertyCollector.RetrieveContents
    extra = NS(obj=NS(_moId=99), propSet=[NS(name="name", val="tmpl"), NS(name="config.instanceUuid", val=uuid),
                                          NS(name="config.template", val=True)])
    content.propertyCollector = NS(RetrieveContents=lambda specs: retrieve(specs) + [extra])
    return content


class Database(Local):
    """SQLite running the module's own MySQL statements: schema_version, the lock, ON DUPLICATE KEY UPDATE."""
    def __init__(self, aria_table=False, aria_version=False):
        super().__init__()
        self.conn.execute(self.sqlite(rdb.SCHEMA_VERSION_TABLE))
        self.conn.execute("INSERT INTO schema_version VALUES ('vm_metrics', 1, '2026-01-01')")
        if aria_table:
            self.conn.execute(self.sqlite(db.CREATE.replace(db.TABLE, db.ARIA_TABLE)))
        if aria_version:
            self.conn.execute("INSERT INTO schema_version VALUES ('vm_metrics_aria', 1, '2026-01-01')")
        self.conn.commit()
        self.busy = False
        self.close = Mock()

    @staticmethod
    def sqlite(sql):
        if "KEY vm_metric_latest" in sql:
            sql = sql.split(",\n  KEY")[0] + ")"
        return sql.replace(" " + rdb.TABLE_OPTS, "")

    def execute(self, sql, params=()):
        if "GET_LOCK" in sql:
            sql, params = "SELECT %d" % (not self.busy), ()
        elif "information_schema.tables" in sql:
            sql = "SELECT name FROM sqlite_master WHERE type='table' AND name IN (%s)" % ",".join("?" * len(params))
        elif sql.startswith("CREATE TABLE"):
            sql = self.sqlite(sql)
        elif " ORDER BY utc_day LIMIT " in sql:
            table = sql.split()[2 if sql.startswith("DELETE") else 1]
            sql = sql.replace(" WHERE ", " WHERE rowid IN (SELECT rowid FROM %s WHERE " % table, 1) + ")"
        sql = sql.replace("INSERT IGNORE", "INSERT OR IGNORE").replace("UTC_TIMESTAMP()", "CURRENT_TIMESTAMP")
        self.cur = self.conn.execute(sql.replace("%s", "?").replace(" FOR UPDATE", ""), params)
        return self.cur.rowcount

    def fetchone(self):
        return self.cur.fetchone()

    def executemany(self, sql, rows):
        head, tail = sql.split(" ON DUPLICATE KEY UPDATE ")
        tail = re.sub(r"VALUES\((\w+)\)", r"excluded.\1", tail)
        self.conn.executemany(head.replace("%s", "?") + " ON CONFLICT DO UPDATE SET " + tail, rows)

    def dump(self, table=db.ARIA_TABLE):
        try:
            return self.conn.execute("SELECT * FROM " + table + " ORDER BY utc_day, vm_uuid").fetchall()
        except Exception:
            return []

    def column(self, name, table=db.ARIA_TABLE):
        return [(r[0], r[1], db.unpack(r[2], 300) if isinstance(r[2], bytes) else r[2]) for r in self.conn.execute(
            "SELECT vm_uuid, utc_day, %s FROM %s ORDER BY utc_day, vm_uuid" % (name, table)).fetchall()]


class Import(unittest.TestCase):
    def setUp(self):
        self.conn = Database()
        self.addCleanup(self.conn.conn.close)
        self.api = Suite()
        self.env = ENV.copy()
        self.content = center(2)
        self.smart = None
        self.clock = None

    def launch(self, mode=CHECK, days=2, check=False, code=None, now=NOW, real_signal=False, vim=VIM):
        module = Mock(params=dict(PARAMS, connect_timeout=10, mode=mode, days=int(days), stat_keys={}),
                      check_mode=check, no_log_values=set())
        si = Mock()
        si.RetrieveContent.return_value = self.content
        console = io.StringIO()
        with ExitStack() as stack:
            for p in [redirect_stdout(console), redirect_stderr(console), patch.dict(os.environ, self.env, clear=True),
                      patch.object(aria, "AnsibleModule", return_value=module),
                      patch.object(api.http.client, "HTTPSConnection", self.api.connection),
                      patch.multiple(vc, SmartConnect=self.smart or Mock(return_value=si), Disconnect=Mock(), vim=vim,
                                     vmodl=VMODL, create=True),
                      patch.object(time, "time", return_value=now)]:
                stack.enter_context(p)
            connect = stack.enter_context(patch.object(aria.db, "connect", return_value=(self.conn, "")))
            if hasattr(aria.db, "HAS_PYMYSQL"):
                stack.enter_context(patch.object(aria.db, "HAS_PYMYSQL", True))
            if hasattr(vc, "HAS_PYVMOMI"):
                stack.enter_context(patch.object(vc, "HAS_PYVMOMI", True))
            if self.clock and hasattr(aria, "clock"):
                stack.enter_context(patch.object(aria, "clock", side_effect=self.clock))
            if not real_signal:
                stack.enter_context(patch.object(aria.signal, "signal"))
                stack.enter_context(patch.object(aria.signal, "setitimer"))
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
            self.assertNotIn(secret, repr(self.conn.dump()))
        self.module = module
        return output

    def stats_days(self):
        return sorted({q["begin"] for q in self.api.queries}, reverse=True)

    # ---- the review's P1s, one test each (named after the gate files' findings)

    def test_p1_moref_only_is_not_imported(self):
        """Codex P1-1, Neon P1-5b: a resource with only a MoRef (a deleted VM's, reused) never lends its history."""
        self.api.rows = [resource(uid=None, moid="0")]
        r = self.launch(IMPORT, code=6)["history"]
        self.assertEqual(r["not_imported"], {NO_MATCH: 1})
        self.assertEqual(self.conn.dump(), [])

    def test_p1_template_with_the_same_uuid_imports_neither(self):
        """Neon P1-5a: templates count when looking for duplicate instance UUIDs."""
        self.content = with_template(center(2))
        self.api.rows = [resource(), resource(rid(1), "vm-1", "1", name="app0001")]
        r = self.launch(IMPORT)["history"]
        self.assertEqual(r["matched"], 1)
        self.assertEqual(r["not_imported"], {"instance UUID seen twice": 1})
        self.assertEqual({row[1] for row in self.conn.dump()}, {"vm-1"})

    def test_p1_slots_rounded_and_two_samples_averaged(self):
        """Codex P1-2: a stamp one second before a five-minute mark is that mark's slot; two in one slot = their mean."""
        self.api.offset = -1000
        self.launch(IMPORT)
        (_, day, mhz), = [x for x in self.conn.column("mhz") if x[1] == YESTERDAY]
        self.assertEqual(mhz[0], db.MISSING)      # its sample lies in the day before
        self.assertEqual(mhz[1:], [2400] * 287)
        self.api.offset = 0
        self.api.twice = True
        self.conn = Database()
        self.launch(IMPORT)
        self.assertEqual(set(self.conn.column("mhz")[0][2]), {2405})

    def test_p1_single_sample_vm_does_not_stop_the_site(self):
        """Codex P1-3, Neon P1-3b: one VM with a single sample is left out and counted; the others are imported."""
        self.api.rows = [resource(), resource(rid(1), "vm-1", "1", name="app0001")]
        self.api.samples = {rid(1): 1}
        r = self.launch(IMPORT)["history"]
        self.assertEqual({row[1] for row in self.conn.dump()}, {"vm-0"})
        self.assertEqual(r["left_out"], {"too few samples": 2})

    def test_p1_batches_of_50_one_connection_no_discovery(self):
        """Codex P1-4, Neon P1-6: no per-VM key calls; 50 VMs per request; one kept-alive connection."""
        self.content = center(60)
        self.api.rows = [resource(rid(i), "vm-%d" % i, str(i), name="app%04d" % i) for i in range(60)]
        r = self.launch(IMPORT)["history"]
        self.assertEqual(r["matched"], 60)
        self.assertEqual(self.api.statkeys, 0)
        self.assertEqual(sorted(len(q["resourceId"]) for q in self.api.queries), [10, 10, 50, 50])
        self.assertEqual(self.api.connections, 1)
        self.assertEqual(len(self.conn.dump()), 120)

    def test_p1_reconnects_once_on_a_closed_connection(self):
        self.api.drop_next = True
        self.launch(IMPORT)
        self.assertEqual(self.api.connections, 2)
        self.assertEqual(len(self.conn.dump()), 2)

    def test_p1_half_made_aria_table_keeps_collector_history(self):
        """Codex P1-5: an Aria table without its version row is left out with one line; the collector's history is used."""
        conn = Database(aria_table=True)
        self.addCleanup(conn.conn.close)
        db.write(conn, {("vc", "vm-0", DAY - dt.timedelta(days=i), 300):
                        (dict(name="app0000", cpus=8, memory_mb=16384), dict(cpu=samples(800))) for i in range(3)})
        done, info = inventory(), []
        with patch.object(rs.db, "connect", return_value=(conn, "")):
            self.assertEqual(rs.use_history(done, dict(READ, min_days=1, db_days=2), NOW, ENV, info), "")
        self.assertEqual(done[0][1]["vms"][0]["stats"]["history_sources"], ["vCenter collector"])
        self.assertEqual(len(info), 1)
        self.assertIn("Aria history not used", info[0])

    def test_p1_percent_without_size_is_not_used(self):
        """Codex P1-6, Neon P1-1: 95% of a past 8 GB never reads as 95% of today's 16 GB; MHz and KB still count."""
        conn = Database(aria_table=True, aria_version=True)
        self.addCleanup(conn.conn.close)
        days = [DAY - dt.timedelta(days=i) for i in range(3)]
        db.write(conn, {("vc", "vm-0", d, 300): (dict(name="app0000"), dict(cpu=samples(9500), mem=samples(9500)))
                        for d in days}, table=db.ARIA_TABLE)
        done = inventory()
        p = dict(READ, min_days=1, db_days=2, history_tables=db.history_tables(conn))
        self.assertEqual(rs.read_history(conn, done, p, NOW), 0)
        # The same day with its size then (8 vCPUs, 8 GB) and absolute values: scaled to today's 16 GB.
        conn = Database(aria_table=True, aria_version=True)
        self.addCleanup(conn.conn.close)
        db.write(conn, {("vc", "vm-0", d, 300): (dict(name="app0000", cpus=8, memory_mb=8192),
                                                 dict(mem=samples(9500), mhz=samples(5000), active=samples(4194304)))
                        for d in days}, table=db.ARIA_TABLE)
        done = inventory()
        self.assertEqual(rs.read_history(conn, done, p, NOW), 1)
        st = done[0][1]["vms"][0]["stats"]
        self.assertEqual((st["cpu_p95"], st["mem_p95"]), (25.0, 25.0))     # 5000 MHz of 8 x 2500; 4 GB of 16 GB
        self.assertEqual(st["history_sources"], ["Aria Operations"])

    def test_p1_whole_utc_days_never_today(self):
        """Neon P1-2: at 05:00 UTC the windows are whole UTC days before today, newest first."""
        r = self.launch(IMPORT, now=EARLY)["history"]
        today = dt.datetime.fromtimestamp(EARLY, dt.timezone.utc).date()
        want = [ms(today - dt.timedelta(days=i)) for i in (1, 2)]
        self.assertEqual([q["begin"] for q in self.api.queries], want)
        self.assertEqual([q["end"] - q["begin"] for q in self.api.queries], [86400000 - 1] * 2)
        self.assertEqual([row[2] for row in self.conn.dump()], [today - dt.timedelta(days=2), today - dt.timedelta(days=1)])
        self.assertEqual(r["result"], "2 of 2 days imported")

    def test_p1_no_unit_field_and_turbo_cpu(self):
        """Neon P1-3a/c: answers without units import; 100.5% CPU is a real value."""
        self.api.values["cpu|usage_average"] = 100.5
        self.launch(IMPORT)
        self.assertEqual(set(self.conn.column("cpu")[0][2]), {10050})

    def test_p1_vm_missing_from_the_answer_is_no_data(self):
        """Neon P1-4: a VM the answer leaves out has no data that day, counted per key; never an error."""
        self.api.rows = [resource(), resource(rid(1), "vm-1", "1", name="app0001")]
        self.api.missing = {rid(1)}
        del self.api.values["mem|consumed_average"]
        r = self.launch(IMPORT)["history"]
        self.assertEqual({row[1] for row in self.conn.dump()}, {"vm-0"})
        self.assertEqual(r["no_data"]["cpu|usagemhz_average"], 2)
        self.assertEqual(r["no_data"]["mem|consumed_average"], 4)

    def test_p1_token_kept_secret_and_released_after_a_late_failure(self):
        """Neon P1-7a: a failure right after the login still releases the token; the alarm cannot cut the release."""
        login = api.Client.login

        def late(client, env):
            login(client, env)
            raise aria.Deadline()
        with patch.object(api.Client, "login", late):
            self.launch(code=9)
        self.assertEqual(self.api.calls[-1], "/auth/token/release")
        self.assertIn(TOKEN, self.module.no_log_values)
        # Real SIGALRM: the alarm falls inside the release of a failed run. The release ends and the cause stays.
        self.api = Suite()
        self.api.redirect = "https://other.corp.example.mil/x?token=1"
        self.api.read_delay, self.api.release_delay = 0.6, 0.7
        with patch.dict(api.API, limit=1.2, connect=0.1, release_limit=1):
            out = self.launch(code=5, real_signal=True)
        self.assertEqual(self.api.released, b"")
        self.assertIn("redirect to other.corp.example.mil - enter the Aria server's own name", out["msg"])
        self.assertNotIn("/x", out["msg"])
        self.assertNotIn("token=1", out["msg"])

    def test_p1_release_after_the_job_deadline(self):
        """Neon P1-7a: the release has its own short limit, also when the job's own has passed."""
        def slow(module):
            time.sleep(0.3)
            raise aria.Deadline()
        with patch.dict(api.API, limit=0.2, connect=0.05, release_limit=1), patch.object(aria, "inventory", slow):
            self.launch(code=9)
        self.assertEqual(self.api.calls[-1], "/auth/token/release")

    def test_p1_database_close_error_keeps_the_real_cause(self):
        """Neon P1-7b: a failing close never replaces the cause."""
        self.conn.close = Mock(side_effect=OSError("gone"))
        self.api.fail_day = "all"
        out = self.launch(IMPORT, code=5)
        self.assertIn("stats HTTP 503", out["cause"])

    # ---- decisions 4 to 13

    def test_resume_and_401_mid_run(self):
        """A day is stored whole or not at all; a rerun asks only for the missing days; a 401 mid-run never switches schemes."""
        self.api.fail_day = ms(BEFORE)
        r = self.launch(IMPORT, code=5)["history"]
        self.assertEqual([row[2] for row in self.conn.dump()], [YESTERDAY])
        self.assertFalse(r["complete"])
        self.api.fail_day, self.api.queries = None, []
        r = self.launch(IMPORT)["history"]
        self.assertEqual(self.stats_days(), [ms(BEFORE)])
        self.assertEqual((r["days_already"], r["result"]), (1, "2 of 2 days imported"))
        self.api = Suite()
        self.conn = Database()
        self.api.expire_after = 1
        self.launch(IMPORT, code=5)
        self.assertEqual([row[2] for row in self.conn.dump()], [YESTERDAY])
        self.assertEqual(self.api.calls.count("/resources/stats/query"), 2)

    def test_time_limit_keeps_finished_days(self):
        """Decision 5: out of time after the first day -> success with the rerun line; no day at all -> SA-ARIA-09."""
        self.clock = iter([0] + [10 ** 12] * 50)
        r = self.launch(IMPORT)["history"]
        self.assertEqual(r["result"], "1 of 2 days imported - run again to continue")
        self.assertEqual([row[2] for row in self.conn.dump()], [YESTERDAY])
        self.clock = iter([10 ** 12] * 50)
        self.conn = Database()
        self.launch(IMPORT, code=9)

    def test_value_out_of_range_skips_that_vm_day(self):
        self.api.rows = [resource(), resource(rid(1), "vm-1", "1", name="app0001")]
        self.api.per_vm = {rid(1): {"mem|usage_average": 140}}
        r = self.launch(IMPORT)["history"]
        self.assertEqual({row[1] for row in self.conn.dump()}, {"vm-0"})
        self.assertEqual(r["left_out"], {"value out of range: mem|usage_average": 2})

    def test_size_known_only_when_constant(self):
        self.launch(IMPORT)
        self.assertEqual(self.conn.conn.execute("SELECT DISTINCT cpus, memory_mb FROM vm_metric_aria_day").fetchall(),
                         [(4, 8192)])
        self.api.per_vm = {rid(): {"cpu|corecount_provisioned": 4.5}}
        self.conn = Database()
        r = self.launch(IMPORT)["history"]
        self.assertEqual(self.conn.conn.execute("SELECT DISTINCT cpus, memory_mb FROM vm_metric_aria_day").fetchall(),
                         [(None, 8192)])
        self.assertEqual(r["size_unknown"], 2)

    def test_check_only_sample_paging_and_resource_ids(self):
        """Decision 12: Check only reads one day for up to 3 VMs; paging without totals; ids must be UUIDs."""
        self.content = center(5)
        self.api.rows = [resource(rid(i), "vm-%d" % i, str(i), name="app%04d" % i) for i in range(5)]
        self.api.rows += [resource("../../admin", "vm-9", "9"), resource(rid(77), None, "3")]
        self.api.rows += [resource(rid(100 + i), None, None) for i in range(243)]
        self.api.page_rows = 100
        self.api.version += TOKEN + PASSWORD
        self.env.pop("REPORT_DB_HOST")
        r = self.launch()["history"]
        self.assertEqual(self.api.pages, [0, 1, 2, 3])
        self.assertEqual((r["mode"], r["matched"]), (CHECK, 5))
        self.assertEqual(r["not_imported"], {"resource id is not a UUID": 1, NO_MATCH: 244})
        self.assertEqual(len(self.api.queries), 1)
        self.assertEqual(self.api.queries[0]["begin"], ms(YESTERDAY))
        self.assertEqual(len(r["sample"]), 3)
        first = r["sample"][0]
        self.assertEqual((first["vm"], first["day"], first["size"]), ("app0000", str(YESTERDAY), "4 vCPUs, 8192 MB"))
        self.assertEqual(first["values"]["mhz"], "288 samples, 2400 to 2400 MHz, mean 2400")
        self.assertEqual(first["values"]["active"], "288 samples, 2048 to 2048 MB, mean 2048")
        self.assertIn("8.18", r["version"])
        self.assertEqual(self.api.calls[-1], "/auth/token/release")
        # The API ignores the page number: the second page brings nothing new.
        self.api = Suite()
        self.api.page_rows, self.api.rows = 1, [resource()]
        self.api.rows = self.api.rows * 3
        self.assertEqual(self.launch()["history"]["matched"], 1)
        self.assertEqual(self.api.pages, [0, 1])

    def test_vcenter_failures_have_their_own_code(self):
        """Decision 10: login, permission, TLS and an empty address say vCenter, not a time limit."""
        self.env["VMWARE_HOST"] = "https://"
        out = self.launch(code=10)
        self.assertEqual(out["cause"], "No vCenter address")
        self.assertFalse(self.api.calls)
        self.env = ENV.copy()
        for error, cause in ((FAULT.InvalidLogin(), "vCenter login refused"), (FAULT.NoPermission(), "no permission"),
                             (ssl.SSLError("CERTIFICATE_VERIFY_FAILED"), "TLS")):
            self.smart = Mock(side_effect=error)
            out = self.launch(code=10, vim=VIM_FAULT)
            self.assertIn(cause, out["cause"])
            self.assertEqual(self.api.calls[-1], "/auth/token/release")

    def test_tls_settings_and_address(self):
        for verify, mode in (("", ssl.CERT_REQUIRED), ("true", ssl.CERT_REQUIRED), ("False", ssl.CERT_NONE),
                             ("false", ssl.CERT_NONE), ("0", ssl.CERT_NONE), ("no", ssl.CERT_NONE), (" off ", ssl.CERT_NONE)):
            self.api = Suite()
            self.api.expect.update(verify=mode, check_hostname=mode == ssl.CERT_REQUIRED)
            self.env["ARIA_VERIFY"] = verify
            self.launch()
        self.env = ENV.copy()
        self.api = Suite()
        self.api.expect["port"] = 8443
        self.env["ARIA_ADDRESS"] = "https://aria.corp.example.mil:8443/"
        self.launch()
        self.api = Suite()               # 443 expected again: port 0 must never become 443
        for address in ("https://aria.corp.example.mil:0", "https://aria.corp.example.mil/suite-api", "http://aria.corp.example.mil",
                        "https://", "https://user@aria.corp.example.mil"):
            self.env["ARIA_ADDRESS"] = address
            self.launch(code=2)
        self.env = ENV.copy()
        self.env["ARIA_CA_PATH"] = "/nonexistent/ca.pem"
        self.launch(code=3)

    # ---- kept from the first build

    def test_survey_and_schedules(self):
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
        schedule = dict(name=ENTRY["name"], rrule="DTSTART;TZID=Europe/Berlin:20260101T060000 RRULE:FREQ=DAILY;INTERVAL=1",
                        enabled=False, extra_data={MODE["variable"]: IMPORT, DAYS["variable"]: DAYS["choices"][0]})

        def job(schedules, survey=None):
            j = setup.Templates(Mock(), dict(catalog=[ENTRY], only=[], overwrite=False), False)
            j.inventory = j.org_id = 1
            j.project = 5

            def call(method, path, body=None):
                if path.endswith("/schedules/?page_size=200"):
                    return schedules
                if path.endswith("survey_spec/"):
                    return 200, {"spec": survey or []}
                return 200, {"survey_enabled": bool(survey)}
            j.api.call.side_effect = call
            j.write = Mock(return_value={"id": 2})
            return j
        j = job((200, {"results": []}))
        j.tid = {}
        steps = [("create", ENTRY, {}, [], None, "")]
        j.steps(steps)
        j.tid = {ENTRY["name"]: 2}
        j.surveys(steps)
        self.assertEqual(j.problems, [])
        j.write.assert_called_with("POST", "job_templates/2/schedules/", schedule)
        # 1.205.0 (review): a template there without its schedule gets it on the next run; one with it is left alone.
        qs = [setup.survey_question(q) for q in ENTRY["survey"]]
        for have, posts in (({"results": []}, 1), ({"results": [{"name": ENTRY["name"]}]}, 0)):
            j = job((200, have), qs)
            j.tid, j.ours_row = {ENTRY["name"]: 7}, {ENTRY["name"]: dict(playbook=ENTRY["playbook"], project=5)}
            j.surveys([])
            self.assertEqual(j.problems, [])
            self.assertEqual([c for c in j.write.call_args_list if "schedules" in c.args[1]],
                             [unittest.mock.call("POST", "job_templates/7/schedules/", schedule)] * posts)
        j = job((503, {}), qs)
        j.tid, j.ours_row = {ENTRY["name"]: 7}, {ENTRY["name"]: dict(playbook=ENTRY["playbook"], project=5)}
        j.surveys([])
        self.assertIn("schedule", j.problems[0])
        self.assertIn("FAILED - its schedule", j.row_of(ENTRY["name"])["schedule"])

    def test_survey_through_role(self):
        from test_full_on_purpose import render, tasks
        args = tasks("roles/vmware_vm/tasks/aria_import.yml")[0]["site_vm_aria_import"]
        for mode in MODE["choices"]:
            for days in DAYS["choices"]:
                for check in (True, False):
                    data = {MODE["variable"]: mode, DAYS["variable"]: days, "ansible_check_mode": check}
                    self.assertEqual(render(args["mode"], data), CHECK if check else mode)
                    self.assertEqual(int(render(args["days"], data)), int(days))

    def test_source_only_for_days_that_count(self):
        self.launch(IMPORT)

        def stats():
            done = inventory()
            p = dict(READ, min_days=1, db_days=2, history_tables=db.history_tables(self.conn))
            self.assertEqual(rs.read_history(self.conn, done, p, NOW), 1)
            return done[0][1]["vms"][0]["stats"]
        st = stats()
        self.assertEqual(st["history_sources"], ["Aria Operations"])
        self.assertEqual(st["samples"], 288)         # yesterday, whole; never today
        db.write(self.conn, {("vc", "vm-0", DAY - dt.timedelta(days=i), 300):
                             (dict(name="app0000", cpus=8, memory_mb=16384), dict(cpu=samples(800))) for i in (0, 1, 2)})
        st = stats()
        self.assertEqual(st["history_sources"], ["vCenter collector"])
        self.assertFalse(st["aria"])
        self.assertEqual(st["cpu_p95"], 8)
        db.prune(self.conn, "vc", DAY + dt.timedelta(days=101), 100, 400)
        self.assertEqual(stats()["history_sources"], ["Aria Operations"])
        db.prune(self.conn, "vc", DAY + dt.timedelta(days=101), 100, 400, table=db.ARIA_TABLE)
        self.assertEqual(db.history(self.conn, db.history_tables(self.conn), "vc", ["vm-0"], DAY, DAY, ["cpu"]), {})

    def test_import_idempotent_priority_and_report(self):
        config = dict(name="app0000", cpus=8, memory_mb=16384)
        db.write(self.conn, {("vc", "vm-0", DAY, 300): (config, dict(cpu={0: 4200})),
                             ("vc", "vm-0", YESTERDAY, 1800): (config, dict(cpu={0: 8800}))})
        original = self.conn.dump(db.TABLE)
        self.api.rows = [resource(name="renamed")]
        self.assertTrue(self.launch(IMPORT)["changed"])
        saved = self.conn.dump()
        self.assertEqual(len(saved), 2)
        self.api.values["cpu|usagemhz_average"] = 99
        r = self.launch(IMPORT)
        self.assertFalse(r["changed"])
        self.assertEqual(r["history"]["days_already"], 2)
        self.assertEqual(self.conn.dump(), saved)
        self.assertEqual(self.conn.dump(db.TABLE), original)
        tables = db.history_tables(self.conn)
        rows = db.history(self.conn, tables, "vc", ["vm-0"], YESTERDAY, DAY, ["cpu", "mhz"])["vm-0"]
        self.assertEqual([r[1] for r in rows], [db.ARIA_TABLE, db.TABLE])
        self.assertEqual(db.unpack(rows[0][4], 300), [1234] * 288)
        self.assertEqual(db.unpack(rows[0][5], 300), [2400] * 288)
        done = inventory()
        with patch.object(rs.db, "connect", return_value=(self.conn, "")):
            self.assertEqual(rs.use_history(done, dict(READ, min_days=1, db_days=2), NOW, ENV), "")
        vm = done[0][1]["vms"][0]
        self.assertEqual(vm["stats"]["samples"], 289)
        vm["stats"]["failed_windows"] = []
        vm["stats"]["year_cpu_day"] = None
        result = sizing.rightsize(vm, dict(min_days=1))
        self.assertIn("History since %s - from vCenter collector / Aria Operations" % YESTERDAY, result["history"])
        self.assertEqual((result["cpu"]["change"], result["mem"]["change"]), ("", ""))
        self.assertEqual(db.prune(self.conn, "vc", DAY + dt.timedelta(days=101), 100, 400, table=db.ARIA_TABLE), [0, 2])
        self.assertEqual(self.conn.dump(db.TABLE), original)
        with self.assertRaises((ValueError, KeyError)):
            db.write(self.conn, {}, table="other")

    def test_no_name_or_ambiguous_match(self):
        for rows, reason in (([resource(uid=None, moid=None)], NO_MATCH),
                             ([resource(), resource(rid(1))], "instance UUID seen twice"),
                             ([resource(), resource(rid(), "vm-1", "1")], "resource id seen twice"),
                             ([resource(vc="other")], NO_MATCH)):
            self.api.rows = rows
            r = self.launch(IMPORT, code=6)["history"]
            self.assertEqual(r["not_imported"], {reason: len(rows)})
            self.assertEqual(r["inventory_not_matched"], 2)
            self.assertEqual(self.api.calls[-1], "/auth/token/release")
        self.assertFalse(self.conn.dump())

    def test_credentials_tls_login_auth_and_lock(self):
        self.env.pop("ARIA_PASSWORD")
        self.launch(code=1)
        self.assertFalse(self.api.calls)
        self.env = ENV.copy()
        self.env.pop("REPORT_DB_PASSWORD")
        self.launch(IMPORT, code=1)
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
        self.api.scheme = "vRealizeOpsToken"
        self.api.calls = []
        self.launch()
        self.assertEqual(self.api.calls.count("/versions/current"), 2)    # the second scheme is kept once it worked
        self.assertEqual(self.api.calls.count("/auth/token/release"), 1)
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
