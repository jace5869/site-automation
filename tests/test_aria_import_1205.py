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
import unicodedata
import unittest
import weakref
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
        self.console = console.getvalue()
        return output

    def stats_days(self):
        return sorted({q["begin"] for q in self.api.queries}, reverse=True)

    def test_server_text_stays_out_of_job_output(self):
        marker, uid = "ZZ-MARK-ZZ", rid(20).upper()
        name = "app-Zz-Ma\u0301rk-Zz"
        props = [(None, {"name": name, "config.instanceUuid": uid}),
                 (None, {"name": marker, "config.instanceUuid": rid(21)})]
        self.content.about.instanceUuid = marker.lower()
        self.api.version = "8.18 " + marker
        self.api.rows = [resource(uid=uid.lower(), vc=marker), resource(rid(2), rid(22), vc=marker, name=marker.lower())]
        key = self.api.rows[1]["resourceKey"]
        key.update(resourceKindKey=marker, adapterKindKey=marker.title())
        key["resourceIdentifiers"].append(dict(identifierType=dict(name=marker.swapcase()), value=marker))
        reply = self.api.reply

        def respond(method, path, *args):
            if path.endswith("/auth/token/release") or (fail and path.endswith("/resources/stats/query")):
                return 503, dict(message="Zz-mArK-zZ"), None
            return reply(method, path, *args)

        def run(mode, code=None):
            out = self.launch(mode, code=code)
            text = json.dumps([out, self.module.warn.call_args_list, self.console], ensure_ascii=False)
            letters = unicodedata.normalize("NFKD", text.casefold())
            self.assertNotIn(marker.casefold(), "".join(c for c in letters if not unicodedata.category(c).startswith("M")))
            self.assertIn("token not released", out["history"]["release"])
            return out

        with patch.object(vc, "vm_properties", return_value=props), patch.object(self.api, "reply", respond):
            for mode in (CHECK, IMPORT):
                fail = True
                self.assertEqual(run(mode, 5)["cause"], "stats HTTP 503")
                fail = False
                report = run(mode)["history"]
                self.assertEqual(report["version"], "[not shown]")
                self.assertEqual(report["identifier_names"], ["[name not shown]"])
                self.assertEqual(report["not_imported_resources"][0]["vm_uuid"], rid(22))
                self.assertEqual(report["inventory_not_matched_vms"][0]["vm_uuid"], rid(21))
                if mode == CHECK:
                    self.assertEqual(report["sample"][0]["vm_uuid"], uid)
                    self.api.missing.add(rid())
                    skipped, = run(mode)["history"]["sample"]
                    self.assertEqual(skipped["vm_uuid"], uid)
                    self.assertIn("nothing would be stored", skipped["values"])
                    self.api.missing.clear()
                else:
                    self.assertEqual([v for _, _, v in self.conn.column("name")], [name, name])
                self.api.redirect = "https://bad_" + marker + ".corp.example.mil/"
                self.assertIn("redirect to another server", run(mode, 5)["msg"])
                with patch.dict(self.env, VMWARE_PASSWORD=marker):
                    self.api.redirect = "https://Zz-mArK-zZ.corp.example.mil/"
                    self.assertIn("redirect to another server", run(mode, 5)["msg"])
                    self.api.redirect = None

    def test_t1_version_types(self):
        password = self.env["ARIA_PASSWORD"] = r"SiteA\Secret42"
        with patch("aria_fake.PASSWORD", password):
            for value in ([password], {"name": password}, 8.18, True, False, None, [], {}):
                with self.subTest(kind=type(value).__name__):
                    self.api.version = value
                    self.assertEqual(self.launch()["history"]["version"], "[not shown]")

    def test_t1_display_never_formats_rejected_values(self):
        class Invalid:
            def __str__(self):
                raise AssertionError("unexpected conversion")

            __repr__ = __str__

        for value in (b"8.18", Invalid(), [Invalid()]):
            with self.subTest(kind=type(value).__name__):
                self.assertEqual(aria.display(value, []), "[not shown]")
        self.assertEqual(aria.display(123, []), "123")

    def test_t2_dotless_i_in_version_and_sample(self):
        self.assertEqual(api.redact("SITEA-TEST123!", ["SıteA-Test123!"]), "[redacted]")
        password = self.env["ARIA_PASSWORD"] = "  SıteA-Test123  "
        reflected = password.strip().upper()
        self.api.version = "build " + reflected
        vm = dict(name=reflected, vcenter="vc", vm_uuid="vm-0", template=False)
        with patch("aria_fake.PASSWORD", password), patch.object(aria, "inventory", return_value=[vm]):
            report = self.launch()["history"]
            self.assertTrue(report["complete"])
            self.assertEqual(report["version"], "[not shown]")
            self.assertEqual(report["sample"][0]["vm"], "[name not shown]")
            self.assertEqual(self.launch(IMPORT, code=6)["cause"], "Unsafe inventory metadata")

    def test_t2_swapped_case_special_letters(self):
        password = "S\u0131teA-\u1e9e42"
        for form in (password.swapcase(), password.title(), password.lower().swapcase(), password.casefold().upper()):
            with self.subTest(form=form):
                self.assertEqual(api.redact("vm " + form + " x", [password]), "[redacted]")
        self.assertEqual(api.redact("SiteA-42", [password]), "SiteA-42")

    def test_t2_case_key_covers_every_letter(self):
        # Every code point: each letter-case form of it, and of that form, has the same key.
        forms = (str.upper, str.lower, str.casefold, str.swapcase, str.title)
        for point in range(sys.maxunicode + 1):
            if 0xD800 <= point <= 0xDFFF:
                continue
            char = chr(point)
            key = api.case_key(char)
            for first in forms:
                one = first(char)
                if one == char:
                    continue
                self.assertEqual(api.case_key(one), key, hex(point))
                for second in forms:
                    self.assertEqual(api.case_key(second(one)), key, hex(point))

    def test_t2_language_case_rules(self):
        # Turkish / Azeri and Lithuanian case rules add or drop the dot above; the base-letter compare ignores it.
        pairs = (("SI\u0307teA-42", "sitea-42"), ("SiteA-42", "S\u0130TEA-42"), ("SITEA-42", "s\u0131tea-42"),
                 ("S\u00ccteA-42", "si\u0307\u0300tea-42"), ("S\u012e\u0301teA-42", "s\u012f\u0307\u0301tea-42"),
                 ("Sj\u0307\u0301teA-42", "SJ\u0301TEA-42"), ("Site\u00c5-42", "sitea\u030a-42"))
        for password, form in pairs:
            with self.subTest(form=form):
                self.assertEqual(api.redact("vm " + form + " x", [password]), "[redacted]")
                self.assertEqual(api.redact("vm " + password + " x", [form]), "[redacted]")
        self.assertEqual(api.redact("vm-web-01", ["\u0307", "SiteA-42"]), "vm-web-01")

    def test_t2_base_key_covers_every_letter(self):
        forms = (str.upper, str.lower, str.casefold, str.swapcase, str.title)
        for point in range(sys.maxunicode + 1):
            if 0xD800 <= point <= 0xDFFF:
                continue
            char = chr(point)
            key = api.base_key(char)
            for first in forms:
                one = first(char)
                if one != char:
                    self.assertEqual(api.base_key(one), key, hex(point))

    def test_t3_raw_location_before_host(self):
        password = self.env["ARIA_PASSWORD"] = "SiteA-Secret#42"
        with patch("aria_fake.PASSWORD", password):
            for location in ("https://SiteA-Secret#42.corp.example.mil/",
                             "https://other.corp.example.mil/?key=" + TOKEN.upper(), "/go/" + password):
                with self.subTest(location=location):
                    self.api.redirect = location
                    self.assertIn("redirect to another server - enter", self.launch(code=5)["msg"])

    def test_t3_non_string_location(self):
        reply = self.api.reply

        def redirect(method, path, *args):
            if path.endswith("/versions/current"):
                return 302, None, None
            return reply(method, path, *args)

        with patch.object(self.api, "reply", redirect):
            self.assertIn("redirect to another server - enter", self.launch(code=5)["msg"])
        for value in ([], 123, b"//other", "https://[::1]/", "https://bad_host/", "//" + "a" * 254):
            self.assertIn("redirect to another server - enter", api.redirect(value, "aria.corp.example.mil", []))

    def test_t4_version_full_match(self):
        for value in ("8" * 65, "8.18\n", " 8", "-8", "8/18", "８", "", PASSWORD + "/", "Aria 8.18 (build_1-2)",
                      self.env["ARIA_USERNAME"], "8 build 1 build 2", "8.18 build abc", "8.18 build "):
            with self.subTest(value=value):
                self.api.version = value
                self.assertEqual(self.launch()["history"]["version"], "[not shown]")
        for value in (0, 818, "8" * 64, "8.18.2", "8.18 build 123"):
            self.api.version = value
            self.assertEqual(self.launch()["history"]["version"], str(value))

    def test_t4_release_name_only_when_missing(self):
        reply = self.api.reply

        def version(method, path, *args):
            if path.endswith("/versions/current"):
                return 200, body, None
            return reply(method, path, *args)

        with patch.object(self.api, "reply", version):
            for body, expected in (({}, "[not shown]"), (dict(releaseName="Aria 8"), "[not shown]"),
                                   (dict(releaseName="8.18"), "8.18"),
                                   (dict(releaseName=["8"]), "[not shown]"),
                                   (dict(version=False, releaseName="8"), "[not shown]")):
                with self.subTest(body=body):
                    self.assertEqual(self.launch()["history"]["version"], expected)

    def test_t5_resource_fields_before_conversion(self):
        bad = [r"SiteA\Secret42"]
        fallback = resource(rid(2), None, name=None)
        fallback["resourceKey"]["name"] = False
        self.api.rows += [resource(bad, None, vc=bad, name=bad), fallback]
        row, other = self.launch()["history"]["not_imported_resources"]
        self.assertEqual([row[k] for k in ("resource_id", "vm_uuid", "vcenter")], ["[not shown]"] * 3)
        self.assertEqual([row["name"], other["name"]], ["[name not shown]"] * 2)

    def test_t5_inventory_sample_and_unmatched(self):
        bad = [r"SiteA\Secret42"]
        props = [(None, {"name": bad, "config.instanceUuid": "vm-0"}),
                 (None, {"name": False, "config.instanceUuid": bad})]
        with patch.object(vc, "vm_properties", return_value=props):
            report = self.launch()["history"]
        vm, = report["inventory_not_matched_vms"]
        self.assertEqual([report["sample"][0]["vm"], vm["name"]], ["[name not shown]"] * 2)
        self.assertEqual(vm["vm_uuid"], "[not shown]")

        # Matching still trims whitespace. Display must validate the entire original value.
        props[0][1]["config.instanceUuid"] = rid(8) + "\n"
        self.api.rows = [resource(uid=rid(8)), resource(rid(2), " " + rid(9))]
        with patch.object(vc, "vm_properties", return_value=props):
            report = self.launch()["history"]
        self.assertEqual(report["sample"][0]["vm_uuid"], "[not shown]")
        self.assertEqual(report["not_imported_resources"][0]["vm_uuid"], "[not shown]")

    def test_t5_failure_and_release_fields(self):
        bad = [r"SiteA\Secret42"]
        with patch.object(api.Client, "resources", side_effect=api.Stop(5, bad)), \
                patch.object(api.Client, "release", side_effect=api.Stop(5, bad)):
            out = self.launch(code=5)
        self.assertEqual(out["cause"], "[not shown]")
        self.assertEqual(out["history"]["release"], "token not released - it expires on its own")
        self.assertIn("SA-ARIA-05: [not shown]. See", api.Stop(5, bad, text=bad).message([]))

    def test_t5_http_status_before_format(self):
        for status in (503.5, "503", "invalid", True):
            with patch.object(self.api, "reply", return_value=(status, None, None)):
                self.assertEqual(self.launch(code=5)["cause"], "acquire HTTP [not shown]")

    def test_t5_vcenter_cause_before_join(self):
        failed = [dict(name=[r"SiteA\Secret42"], ok=False, error="certificate")]
        with patch.object(vc, "each_vcenter", return_value=([], failed)):
            self.assertEqual(self.launch(code=10)["cause"], "vCenter TLS failed: [not shown]")

    def test_round6_casefold_padded_version(self):
        password = self.env["ARIA_PASSWORD"] = "  StraßeTest123!  "
        self.api.version = "STRASSETEST123!"
        with patch("aria_fake.PASSWORD", password):
            self.assertEqual(api.redact(self.api.version, api.redactions([password])), "[redacted]")
            self.assertEqual(self.launch()["history"]["version"], "[not shown]")

    def test_round6_check_matches_secret_vm_name(self):
        password = self.env["ARIA_PASSWORD"] = "SiTeA-App-2026"
        vm = dict(name="sitea-app-2026", vcenter="vc", vm_uuid="vm-0", template=False)
        with patch("aria_fake.PASSWORD", password), patch.object(aria, "inventory", return_value=[vm]):
            report = self.launch()["history"]
            self.assertTrue(report["complete"])
            self.assertEqual(report["matched"], 1)
            self.assertEqual(report["sample"][0]["vm"], "[name not shown]")
            self.assertEqual(self.launch(IMPORT, code=6)["cause"], "Unsafe inventory metadata")
        self.assertFalse(self.conn.dump())

    def test_round6_fixed_days_imported_key(self):
        password = self.env["ARIA_PASSWORD"] = "Days_Imported"
        with patch("aria_fake.PASSWORD", password):
            report = self.launch(IMPORT)["history"]
        self.assertEqual(report["days_imported"], 2)
        self.assertNotIn("[redacted]", report)

    def test_round6_mixed_case_redirect_host(self):
        self.api.redirect = "https://app-TeSt-OnLy-ArIa-PaSsWoRd.corp.example.mil/"
        self.assertIn("redirect to another server - enter", self.launch(code=5)["msg"])

    def test_round6_secret_inside_longer_value(self):
        self.api.version = "release " + PASSWORD + " build 123"
        self.assertEqual(self.launch()["history"]["version"], "[not shown]")

    # ---- second review

    def test_redirect_target_never_shown(self):
        # gate 10: a host name made of plain letters can still be a letter form of the password (Irish rules)
        for location in ("https://tUISCE42.corp.example.mil/", "https://vcenter.corp.example.mil/ui", "/login", "x"):
            with self.subTest(location=location):
                self.api.redirect = location
                msg = self.launch(code=5)["msg"]
                self.assertIn("redirect to another server - enter the Aria server's own name", msg)
                for part in ("uisce", "UISCE", "vcenter", "corp.example", "/login", "/ui"):
                    self.assertNotIn(part, msg)

    def test_f1_redirect_hides_secret_host(self):
        for secret in (TOKEN, PASSWORD.upper()):
            with self.subTest(secret=secret):
                self.api.redirect = "https://%s.corp.example.mil/" % secret
                out = self.launch(code=5)
                self.assertIn("redirect to another server", out["msg"])
                self.assertEqual(self.api.released, b"")

    def test_f1_final_message_and_release_warning(self):
        with patch.object(api.Client, "resources", side_effect=api.Stop(5, PASSWORD, text=TOKEN)), \
                patch.object(api.Client, "release", side_effect=api.Stop(5, TOKEN)):
            out = self.launch(code=5)
        self.assertIn("[redacted]", out["msg"])
        self.assertEqual(out["history"]["release"], "token not released - it expires on its own")

    def test_f1_token_with_password_prefix(self):
        self.env["REPORT_DB_PASSWORD"] = TOKEN[:9]
        self.env["VMWARE_PASSWORD"] = TOKEN[:14]
        self.env["ARIA_PASSWORD"] = TOKEN[:18]
        self.api.version = TOKEN
        with patch("aria_fake.PASSWORD", self.env["ARIA_PASSWORD"]), patch.object(aria, "public", wraps=aria.public) as redact:
            self.assertEqual(self.launch()["history"]["version"], "[not shown]")
        for call in redact.call_args_list:
            self.assertEqual(call.args[1], [TOKEN, TOKEN[:18], TOKEN[:14], TOKEN[:9]])

    def test_a1_reflected_password_with_spaces(self):
        password = self.env["ARIA_PASSWORD"] = "  fake-secret-pass  "
        self.env["VMWARE_PASSWORD"] = "  abc  "
        self.api.rows += [resource(rid(1), None, name=password), resource(rid(2), None, name="  abc  ")]
        self.api.version = "  " + "x" * 53 + password.strip()
        with patch("aria_fake.PASSWORD", password), patch.object(api.Client, "release", side_effect=api.Stop(5, password.strip())):
            out = self.launch()
        self.assertNotIn(password.strip(), json.dumps(out))
        self.assertEqual([r["name"] for r in out["history"]["not_imported_resources"]], ["[name not shown]"] * 2)
        self.assertEqual(out["history"]["version"], "[not shown]")

    def test_r1_padded_credentials_in_redirect_and_errors(self):
        password = self.env["ARIA_PASSWORD"] = "  Fake-Pass  "
        token = "  Fake-Token  "
        with patch("aria_fake.PASSWORD", password), patch("aria_fake.TOKEN", token):
            for case in (str.lower, str.upper):
                for secret in (password, token):
                    with self.subTest(case=case, secret=secret):
                        self.api.redirect = "https://%s.corp.example.mil/" % case(secret.strip())
                        self.assertIn("redirect to another server", self.launch(code=5)["msg"])
                self.api.redirect = None
                url = case("https://fake-pass.corp.example.mil/fake-token")
                reply = self.api.reply

                def error(method, path, *args):
                    if path.endswith("/versions/current"):
                        return 503, dict(message=url), None
                    return reply(method, path, *args)

                with patch.object(self.api, "reply", error):
                    self.assertNotIn("fake-", json.dumps(self.launch(code=5)).lower())
                with self.subTest(case=case), patch.object(api.Client, "resources", side_effect=api.Stop(5, url, text=url)), \
                        patch.object(api.Client, "release", side_effect=api.Stop(5, url)):
                    self.api.version = "x" * 60 + case(token.strip())
                    out = self.launch(code=5)
                    self.assertIn("SA-ARIA-05: [redacted]. See", out["msg"])
                    self.assertEqual(out["history"]["version"], "[not shown]")
                    self.assertEqual(out["cause"], "[redacted]")
                    self.assertEqual(out["history"]["release"], "token not released - it expires on its own")
                    self.assertNotIn("fake-", json.dumps(out).lower())

    def test_r1_short_padded_secret_in_inventory(self):
        self.env["VMWARE_PASSWORD"] = "  XyZ  "
        vm = dict(name="app-xyz", vcenter="vc", vm_uuid="vm-0", template=False)
        with patch.object(aria, "inventory", return_value=[vm]):
            self.assertEqual(self.launch(IMPORT, code=6)["cause"], "Unsafe inventory metadata")
        self.assertFalse(self.conn.dump())

    def test_f2_redact_before_cut(self):
        short, long = "x" * 55, "y" * 246
        self.api.version = short + PASSWORD
        self.api.rows += [resource(short + TOKEN, vc=short + ENV["VMWARE_PASSWORD"], name=long + PASSWORD)]
        left = dict(name=long + TOKEN, vcenter=short + PASSWORD, vm_uuid=short + TOKEN, template=False)
        with patch.object(aria, "inventory", return_value=[dict(name="app0000", vcenter="vc", vm_uuid="vm-0",
                                                               template=False), left]):
            report = self.launch()["history"]
        row, = report["not_imported_resources"]
        vm, = report["inventory_not_matched_vms"]
        self.assertEqual(report["version"], "[not shown]")
        for value in (row["resource_id"], row["vcenter"], vm["vcenter"], vm["vm_uuid"]):
            self.assertEqual(value, "[not shown]")
        self.assertEqual([row["name"], vm["name"]], ["[name not shown]"] * 2)

    def test_f3_full_page_without_progress_stops(self):
        self.api.rows = [resource(), resource(uid="vm-1"), resource(rid(2))]
        with patch.dict(api.API, page_size=1):
            out = self.launch(IMPORT, code=9)
        self.assertFalse(out["changed"])
        self.assertEqual(self.api.pages, [0, 1])
        self.assertFalse(self.api.queries)
        self.assertEqual(self.conn.dump(), [])
        self.assertEqual(self.api.released, b"")

    def test_f3_conflict_excludes_both_vms_and_other_ids(self):
        self.api.rows = [resource(), resource(rid(1), "vm-1"), resource(uid="vm-1"), resource(rid(2))]
        with patch.dict(api.API, page_size=2):
            r = self.launch(IMPORT, code=6)["history"]
        self.assertEqual(r["not_imported"], {"listed twice": 4})
        self.assertEqual(r["inventory_not_matched"], 2)
        self.assertEqual({vm["reason"] for vm in r["inventory_not_matched_vms"]}, {"listed twice"})
        self.assertEqual(self.conn.dump(), [])
        self.assertEqual(self.api.pages, [0, 1, 2])

    def test_f3_short_page_still_checks_repeated_id(self):
        self.api.rows = [resource(), resource(rid(1), None), resource(uid="vm-1")]
        with patch.dict(api.API, page_size=2):
            r = self.launch(IMPORT, code=6)["history"]
        self.assertEqual(r["not_imported"]["listed twice"], 2)
        self.assertEqual(self.api.pages, [0, 1, 2])   # only the empty page ends the list

    def test_f4_discard_unused_resource_fields(self):
        retained = []

        class Extra:
            pass

        def resources(client):
            extra = Extra()
            ref = weakref.ref(extra)
            yield dict(resource(), unused=extra)
            del extra
            yield resource(rid(1), "vm-1")
            retained.append(ref() is not None)

        with patch.object(api.Client, "resources", resources):
            self.launch()
        self.assertEqual(retained, [False])

    def test_f4_limits_release_token(self):
        for limits, code in ((dict(max_body=128), 5), (dict(page_size=2, max_resources=2), 9)):
            with self.subTest(limits=limits), patch.dict(api.API, limits):
                self.api = Suite()
                self.api.rows = [resource(rid(i), "vm-%d" % i) for i in range(3)]
                out = self.launch(IMPORT, code=code)
                self.assertFalse(out["changed"])
                self.assertEqual(self.api.released, b"")
                self.assertFalse(self.api.queries)
                self.assertEqual(self.conn.dump(), [])
        self.assertEqual(api.API.get("max_resources"), 200000)
        self.assertEqual(api.API["max_body"], 32 * 1024 * 1024)

    def test_a4_full_resource_pages(self):
        client = api.Client(self.env, time.monotonic() + 30, set())
        for total, totals in ((100000, False), (100000, True), (200000, True), (200001, False)):
            with self.subTest(total=total, totals=totals):
                def pages():
                    for start in range(0, total + 1, 200):
                        reply = dict(resourceList=[dict(identifier=rid(i)) for i in range(start, min(start + 200, total))])
                        if totals:
                            reply["pageInfo"] = dict(totalCount=total)
                        yield reply

                client.request = Mock(side_effect=pages())
                if total > 200000:
                    with self.assertRaisesRegex(api.Stop, "SA-ARIA-09") as stop:
                        sum(1 for _ in client.resources())
                    self.assertIn("200000 resources", stop.exception.cause)
                else:
                    self.assertEqual(sum(1 for _ in client.resources()), total)
                self.assertEqual(client.request.call_count, total // 200 + 1)

    def test_f5_no_percentage_after_midday_resize(self):
        del self.api.values["cpu|usagemhz_average"]
        self.api.values.update({"cpu|usage_average": 95, "cpu|corecount_provisioned": 8})
        self.api.slot_ranges = {"cpu|corecount_provisioned": slice(144), "cpu|usage_average": slice(144, None)}
        self.launch(IMPORT, days=7)
        p = dict(READ, min_days=1, db_days=7, history_tables=db.history_tables(self.conn))
        self.assertEqual(rs.read_history(self.conn, inventory(), p, NOW - 86400), 0)
        self.assertEqual(len(self.conn.dump()), 7)    # memory still usable
        self.assertTrue(all(cpu is None for _, _, cpu in self.conn.column("cpu")))

    def test_x1_stamps_between_marks_and_at_the_end_of_the_day_keep_their_slot(self):
        """Release check: half-way stamps do not share slots; interval-end stamps (…:59.999) lose none at midnight."""
        for offset in (150000, 299999):
            with self.subTest(offset=offset):
                self.conn = Database()
                self.addCleanup(self.conn.conn.close)
                self.api.offset = offset
                self.launch(IMPORT)
                rows = self.conn.column("mhz")
                self.assertEqual(len(rows), 2)
                for _, _, mhz in rows:
                    self.assertEqual(mhz, [2400] * 288)

    def test_x1_memory_percentage_only_where_the_memory_size_is_known(self):
        """Release check: as for CPU - no memory percentage in slots without the size, and none below 144 slots."""
        self.api.slot_ranges = {"mem|guest_provisioned": slice(216), "mem|usage_average": slice(72, None)}
        self.launch(IMPORT)
        for _, _, mem in self.conn.column("mem"):
            self.assertEqual(mem, [db.MISSING] * 72 + [2025] * 144 + [db.MISSING] * 72)
        self.conn = Database()
        self.addCleanup(self.conn.conn.close)
        self.api.slot_ranges = {"mem|guest_provisioned": slice(144), "mem|usage_average": slice(144, None)}
        report = self.launch(IMPORT)["history"]
        self.assertEqual(report["too_few"], {"mem|usage_average": 2})
        self.assertTrue(all(mem is None for _, _, mem in self.conn.column("mem")))
        self.assertEqual(len(self.conn.dump()), 2)    # the other counters of the day are kept

    def test_f5_only_covered_slots_survive(self):
        self.api.slot_ranges = {"cpu|corecount_provisioned": slice(144), "cpu|usagemhz_average": slice(72, 216)}
        self.launch(IMPORT)
        for _, _, cpu in self.conn.column("cpu"):
            self.assertEqual(cpu, [1234] * 144 + [db.MISSING] * 144)

    def test_a2_mhz_cannot_validate_percentages(self):
        for cores, mhz_start, current in ((8, 144, 8), (8, 0, 16), (4.5, 0, 8)):
            with self.subTest(cores=cores, mhz_start=mhz_start, current=current):
                self.conn = Database()
                self.addCleanup(self.conn.conn.close)
                self.api.values.update({"cpu|usage_average": 95, "cpu|corecount_provisioned": cores,
                                        "cpu|usagemhz_average": 2000})
                self.api.slot_ranges = {"cpu|usagemhz_average": slice(mhz_start, None)}
                if cores == 8:
                    self.api.slot_ranges.update({"cpu|corecount_provisioned": slice(144), "cpu|usage_average": slice(144, None)})
                self.launch(IMPORT, days=7)
                self.assertEqual([cpu for _, _, cpu in self.conn.column("cpu")], [None] * 7)
                for _, _, mhz in self.conn.column("mhz"):
                    self.assertEqual(mhz, [db.MISSING] * mhz_start + [2000] * (288 - mhz_start))
                self.assertNotIn("cpu", self.launch()["history"]["sample"][0]["values"])
                done = inventory()
                done[0][1]["vms"][0].update(host_mhz=None, cpus=current)
                p = dict(READ, min_days=1, db_days=7, history_tables=db.history_tables(self.conn))
                self.assertEqual(rs.read_history(self.conn, done, p, NOW - 86400), 0)

    def test_a5_refused_vm_day_does_not_count_short_cpu(self):
        del self.api.values["cpu|usagemhz_average"]
        self.api.values["mem|usage_average"] = 140
        report = self.launch(IMPORT)["history"]
        self.assertEqual(report["left_out"], {"value out of range: mem|usage_average": 2})
        self.assertEqual(report["too_few"], {})

    def test_r2_short_counters_before_invalid_memory(self):
        keys = ("cpu|usage_average", "cpu|usagemhz_average", "mem|active_average", "mem|consumed_average")
        self.api.slot_ranges = dict.fromkeys(keys, slice(143))
        self.api.values["mem|usage_average"] = 140
        report = self.launch(IMPORT)["history"]
        self.assertEqual(report["left_out"], {"value out of range: mem|usage_average": 2})
        self.assertEqual(report["too_few"], {})
        self.api.values["mem|usage_average"] = 20
        self.assertEqual(self.launch(IMPORT)["history"]["too_few"], dict.fromkeys(keys, 2))

    def test_f6_missing_values_rolls_back_first_batch_and_retries(self):
        self.content = center(51)
        self.api.rows = [resource(rid(i), "vm-%d" % i) for i in range(51)]
        self.api.bad_batch = 2
        r = self.launch(IMPORT, code=7)["history"]
        self.assertEqual([len(q["resourceId"]) for q in self.api.queries], [50, 1])
        self.assertEqual((r["written"], r["days_imported"]), (0, 0))
        self.assertEqual(self.conn.dump(), [])
        self.assertFalse(db.aria_days(self.conn, BEFORE, YESTERDAY))
        self.api.bad_batch, self.api.queries = None, []
        self.launch(IMPORT)
        self.assertEqual([q["begin"] for q in self.api.queries[:2]], [ms(YESTERDAY)] * 2)
        self.assertEqual(len(self.conn.dump()), 102)

    def test_f7_empty_days_are_asked_again(self):
        for reply in (dict(missing={rid()}), dict(values={}), dict(samples={rid(): 143})):
            with self.subTest(reply=reply):
                self.api = Suite()
                vars(self.api).update(reply)
                r = self.launch(IMPORT)["history"]
                self.assertEqual(r["result"], "0 of 2 days imported, 2 without data")
                self.assertEqual((r["days_imported"], r["written"]), (0, 0))
                self.assertFalse(r["complete"])
                self.assertFalse(db.aria_days(self.conn, BEFORE, YESTERDAY))
                self.assertEqual(self.stats_days(), [ms(YESTERDAY), ms(BEFORE)])
        self.api = Suite()
        self.launch(IMPORT)
        self.assertEqual(self.stats_days(), [ms(YESTERDAY), ms(BEFORE)])

    def test_a3_accepted_but_unwritten_days(self):
        with patch.object(db, "write", return_value=0):
            report = self.launch(IMPORT)["history"]
        self.assertEqual(report["result"], "0 of 2 days imported, 2 without data")
        self.assertFalse(report["complete"])

    def test_f8_plan_skips_survey_and_schedule_without_credential(self):
        for check in (False, True):
            with self.subTest(check=check):
                j = setup.Templates(Mock(), dict(catalog=[ENTRY], only=[], overwrite=False, label_portal="none"), check)
                j.resolve, j.org_id, j.project, j.creds = Mock(), 1, 5, dict(vmware=[], report_db=[])
                j.all = Mock(return_value=[])
                j.write = Mock()
                steps = j.plan()
                self.assertEqual(steps, [])
                self.assertIn("aria_operations", j.results[0]["why"])
                j.surveys(steps)
                self.assertFalse(j.problems)
                self.assertFalse(j.survey_adds)
                j.api.call.assert_not_called()
                j.write.assert_not_called()

    def test_a8_existing_template_reconciles_without_credential(self):
        entry, = [e for e in CATALOG if e["name"] == "Health check"]
        questions = [setup.survey_question(q) for q in entry["survey"]]
        j = setup.Templates(Mock(), dict(catalog=[entry], only=[], overwrite=False, label_portal="none"), False)
        j.resolve, j.org_id, j.project, j.creds = Mock(), 1, 5, {}
        j.all = Mock(return_value=[dict(id=7, name=entry["name"], organization=1, project=5, playbook=entry["playbook"])])
        j.api.call.side_effect = [(200, dict(spec=questions[:-1])), (200, dict(survey_enabled=True))]
        j.write = Mock()
        steps = j.plan()
        self.assertIn("machine", j.results[0]["why"])
        j.surveys(steps)
        self.assertFalse(j.problems)
        j.write.assert_called_once_with("POST", "job_templates/7/survey_spec/", dict(name="", description="", spec=questions))

    def test_a8_existing_aria_reconciles_without_credential(self):
        for spec in ([], [setup.survey_question(q) for q in ENTRY["survey"]]):
            with self.subTest(enabled=bool(spec)):
                j = setup.Templates(Mock(), dict(catalog=[ENTRY], only=[], overwrite=False, label_portal="none"), False)
                j.resolve, j.org_id, j.project, j.creds = Mock(), 1, 5, dict(vmware=[], report_db=[])
                j.all = Mock(return_value=[dict(id=7, name=ENTRY["name"], organization=1, project=5, playbook=ENTRY["playbook"])])
                j.api.call.side_effect = [(200, dict(spec=spec)), (200, dict(survey_enabled=bool(spec))), (200, dict(results=[]))]
                j.write = Mock()
                j.surveys(j.plan())
                self.assertFalse(j.problems)
                self.assertEqual([c.args[1] for c in j.write.call_args_list],
                                 ([] if spec else ["job_templates/7/survey_spec/", "job_templates/7/"]) + ["job_templates/7/schedules/"])

    def test_f9_valid_json_shorter_than_content_length(self):
        self.api.short_version = True
        out = self.launch(IMPORT, code=9)
        self.assertFalse(out["changed"])
        self.assertEqual(self.conn.dump(), [])
        self.assertEqual(self.api.released, b"")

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

    def test_p1_slot_is_the_interval_and_two_samples_averaged(self):
        """A stamp counts for the five-minute slot it falls in (one second before a mark = the slot ending there);
        two in one slot = their mean."""
        self.api.offset = -1000
        self.launch(IMPORT)
        (_, day, mhz), = [x for x in self.conn.column("mhz") if x[1] == YESTERDAY]
        self.assertEqual(mhz[:287], [2400] * 287)
        self.assertEqual(mhz[287], db.MISSING)    # the day's first sample lies in the day before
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
        self.assertEqual(r["result"], "2 of 2 days imported, 0 without data")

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
        self.assertIn("redirect to another server - enter the Aria server's own name", out["msg"])
        self.assertNotIn("other.corp", out["msg"])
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
        self.assertEqual((r["days_already"], r["result"]), (1, "2 of 2 days imported, 0 without data"))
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
        self.assertEqual(r["result"], "1 of 2 days imported, 0 without data - run again to continue")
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
        self.api.page_rows = 100                  # the server gives 100 a page although 200 are asked for
        self.api.version += TOKEN + PASSWORD
        self.env.pop("REPORT_DB_HOST")
        self.assertEqual(api.API["page_size"], 200)
        r = self.launch()["history"]
        self.assertEqual(self.api.pages, [0, 1, 2, 3])
        self.assertEqual((r["mode"], r["matched"]), (CHECK, 5))
        self.assertEqual(r["not_imported"], {"resource id is not a UUID": 1, NO_MATCH: 244})
        self.assertEqual(len(self.api.queries), 1)
        self.assertEqual(self.api.queries[0]["begin"], ms(YESTERDAY))
        self.assertEqual(len(r["sample"]), 3)
        first = r["sample"][0]
        self.assertEqual((first["vm"], first["vm_uuid"]), ("[name not shown]", "[not shown]"))
        self.assertEqual((first["day"], first["size"]), (str(YESTERDAY), "4 vCPUs, 8192 MB"))
        self.assertEqual(first["values"]["mhz"], "288 samples, 2400 to 2400 MHz, mean 2400")
        self.assertEqual(first["values"]["active"], "288 samples, 2048 to 2048 MB, mean 2048")
        self.assertEqual(r["version"], "[not shown]")
        self.assertEqual(self.api.calls[-1], "/auth/token/release")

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

    def test_a7_collector_ignores_active(self):
        config = dict(name="app0000", cpus=8, memory_mb=16384)
        db.write(self.conn, {("vc", "vm-0", DAY - dt.timedelta(days=i), 300):
                             (config, dict(cpu=samples(1000), mem=samples(2000))) for i in range(7)})
        self.conn.conn.execute("UPDATE vm_metric_day SET active=X'00'")
        done = inventory()
        self.assertEqual(rs.read_history(self.conn, done, READ, NOW), 1)
        st = done[0][1]["vms"][0]["stats"]
        self.assertEqual((st["cpu_p95"], st["mem_p95"]), (10, 20))

    def test_a7_discarded_memory_days_contribute_nothing(self):
        conn = Database(aria_table=True, aria_version=True)
        self.addCleanup(conn.conn.close)
        config = dict(name="app0000", cpus=8, memory_mb=16384)
        db.write(conn, {("vc", "vm-0", DAY - dt.timedelta(days=i), 300):
                        (config, dict(cpu=samples(1000), mhz=samples(2000), consumed=samples(15 * 1024 * 1024)))
                        for i in range(7)})
        done = inventory()
        vm = done[0][1]["vms"][0]
        vm["host_mhz"] = None
        p = dict(READ, history_tables=db.history_tables(conn))
        with patch.object(rs, "summarize", wraps=rs.summarize) as summarize:
            self.assertEqual(rs.read_history(conn, done, p, NOW), 1)
        collector = summarize.call_args.args
        baseline = vm["stats"]
        db.write(conn, {("vc", "vm-0", DAY - dt.timedelta(days=i), 300):
                        (dict(config, cpus=None), dict(mem=samples(1000), mhz=samples(9000), consumed=samples(1024 * 1024)))
                        for i in range(7, 10)}, table=db.ARIA_TABLE)
        with patch.object(rs, "summarize", wraps=rs.summarize) as summarize:
            self.assertEqual(rs.read_history(conn, done, p, NOW), 1)
        counters, _, _, times = summarize.call_args.args
        self.assertEqual(len(times), 2016)
        self.assertEqual(times, collector[3])
        self.assertEqual(counters, collector[0])
        st = vm["stats"]
        self.assertEqual(st["history_sources"], ["vCenter collector"])
        self.assertFalse(st["aria"])
        for key in ("cpu_mhz_max", "consumed_mb_p95", "consumed_mb_avg"):
            self.assertEqual(st[key], baseline[key], key)

    def test_f10_left_out_days_cannot_change_memory_cut_or_peak_mhz(self):
        conn = Database(aria_table=True, aria_version=True)
        self.addCleanup(conn.conn.close)
        config = dict(name="app0000", cpus=8, memory_mb=16384)
        db.write(conn, {("vc", "vm-0", DAY - dt.timedelta(days=i), 300):
                        (config, dict(cpu=samples(1000), mhz=samples(2000), mem=samples(1000),
                                      consumed=samples((2 if i else 15) * 1024 * 1024))) for i in range(7)})
        p = dict(READ, history_tables=db.history_tables(conn))
        done = inventory()
        vm = done[0][1]["vms"][0]
        vm["stats"] = {}  # A failed year read would independently block the cut.
        self.assertEqual(rs.read_history(conn, done, p, NOW), 1)
        baseline = vm["stats"]
        self.assertEqual(baseline["consumed_mb_p95"], 15360)
        self.assertEqual(sizing.rightsize(vm)["mem"]["change"], "")

        older = [DAY - dt.timedelta(days=i) for i in range(7, 37)]
        data = dict(cpu=samples(1000), mem=samples(1000), consumed=samples(1024 * 1024))
        db.write(conn, {("vc", "vm-0", d, 300): (dict(name="app0000"), data) for d in older}, table=db.ARIA_TABLE)
        with self.subTest(counter="consumed"):
            self.assertEqual(rs.read_history(conn, done, p, NOW), 1)
            st = vm["stats"]
            self.assertEqual(st["aria_left_out"], 30)
            self.assertEqual(st["history_sources"], ["vCenter collector"])
            mem = sizing.rightsize(vm)["mem"]
            self.assertEqual((mem["change"], mem["suggested"], st["consumed_mb_p95"]), ("", 16, 15360))

        with self.subTest(counter="mhz"):
            vm["host_mhz"] = None
            db.write(conn, {("vc", "vm-0", d, 300): (dict(name="app0000"), dict(mhz=samples(9000)))
                            for d in older}, table=db.ARIA_TABLE)
            self.assertEqual(rs.read_history(conn, done, p, NOW), 1)
            self.assertEqual(vm["stats"]["aria_left_out"], 30)
            self.assertEqual(vm["stats"]["cpu_mhz_max"], baseline["cpu_mhz_max"])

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

    def test_x1_aria_days_in_use_hold_back_cuts_the_collector_alone_would_make(self):
        """Release check: the same low use gives cuts from collector days alone and none once Aria days are used."""
        conn = Database(aria_table=True, aria_version=True)
        self.addCleanup(conn.conn.close)
        config = dict(name="app0000", cpus=8, memory_mb=16384)
        low = dict(cpu=samples(500), mhz=samples(500), mem=samples(500), consumed=samples(2 * 1024 * 1024))
        db.write(conn, {("vc", "vm-0", DAY - dt.timedelta(days=i), 300): (config, low) for i in range(7)})
        p = dict(READ, history_tables=db.history_tables(conn))
        done = inventory()
        vm = done[0][1]["vms"][0]
        vm["stats"] = {}
        self.assertEqual(rs.read_history(conn, done, p, NOW), 1)
        self.assertFalse(vm["stats"]["aria"])
        alone = sizing.rightsize(vm)
        self.assertEqual((alone["cpu"]["change"], alone["mem"]["change"]), ("down", "down"))
        db.write(conn, {("vc", "vm-0", DAY - dt.timedelta(days=i), 300): (config, low) for i in range(7, 37)},
                 table=db.ARIA_TABLE)
        self.assertEqual(rs.read_history(conn, done, p, NOW), 1)
        self.assertTrue(vm["stats"]["aria"])
        mixed = sizing.rightsize(vm)
        self.assertEqual((mixed["cpu"]["change"], mixed["mem"]["change"]), ("", ""))
        self.assertIn("No cuts suggested. Aria history has no ballooning, swap or ready counters.", mixed["notes"])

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
                             ([resource(), resource(rid(), "vm-1", "1")], "listed twice"),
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
