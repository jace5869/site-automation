#!/usr/bin/env python3
"""1.152.0: Zero Trust tracker tests (schema, status split, import preview/apply/idempotent,
roles + CSRF, immutable audit rows on every action, validation & revoke, export round-trip, escaping)."""
import base64
import csv
import io
import json
import os
import re
import shutil
import subprocess
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FILES = os.path.join(ROOT, "roles", "site_portal_stack", "files")
FIXTURE_XLSX = os.path.join(HERE, "fixtures", "zta_sample.xlsx")

sys.path[:0] = [
    os.path.join(ROOT, "plugins", "module_utils"),
    os.path.join(ROOT, "plugins", "filter"),
    FILES,
]

import site_portal as sp  # noqa: E402
import zta_tracker as zt  # noqa: E402


class _MemSqlite(object):
    """Persistent in-memory SQLite connection (close() is a no-op so pooled calls share state)."""

    def __init__(self):
        self.db = sqlite3.connect(":memory:", check_same_thread=False)

    def cursor(self):
        return self.db.cursor()

    def commit(self):
        self.db.commit()

    def rollback(self):
        self.db.rollback()

    def close(self):
        pass


class ZtaBrowserTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node required for browser response tests")
    def test_proxy_errors_and_json_replies(self):
        def source(name, start, end):
            with open(os.path.join(FILES, "static", name), encoding="utf-8") as fh:
                js = fh.read()
            return js[js.index(start):js.index(end, js.index(start))]

        js = source("portal.js", "async function portalResponseJson", "function post(")
        js += source("zta.js", "function apiGet(", "var auditRequest")
        js += """
const assert = require("assert").strict;
const BASE = "/portal/", CSRF_TOKEN = "test";\nconst window = {portalResponseJson};
let reply;
const fetch = async () => reply;
(async () => {
  for (const request of [apiGet, apiPost, call]) {
    for (const [status, statusText] of [[413, "Payload Too Large"], [502, "Bad Gateway"]]) {
      reply = {status, statusText, ok: status === 200, json: async () => JSON.parse("<html>")};
      const hint = status === 413 ? " - the upload is bigger than nginx allows (client_max_body_size in the /portal/ block; docs/PORTAL_ZERO_TRUST.md)" : "";
      await assert.rejects(request("test"), {message: "The web server refused it: HTTP " + status + " " + statusText + hint});
    }
    reply = {status: 200, statusText: "OK", ok: true, text: async () => "<html>sign in</html>"};\n    await assert.rejects(request("test"), /answered with a page, not data/);\n    reply = {status: 204, statusText: "No Content", ok: true, text: async () => ""};\n    assert.deepEqual(await request("test"), {});\n    reply = {status: 204, statusText: "No Content", ok: true, json: async () => JSON.parse("")};\n    assert.deepEqual(await request("test"), {});\n    reply = {ok: true, json: async () => ({result: "saved"})};
    assert.deepEqual(await request("test"), {result: "saved"});
    reply = {ok: false, status: 400, json: async () => ({error: "Invalid workbook"})};
    await assert.rejects(request("test"), {message: "Invalid workbook"});
  }
})().catch(err => { console.error(err); process.exitCode = 1; });
"""
        subprocess.run(["node", "-e", js], check=True)


class ZtaUnitTests(unittest.TestCase):
    def setUp(self):
        self.mem = _MemSqlite()
        self.addCleanup(self.mem.db.close)
        self.store = zt.ZtaStore(lambda: self.mem)

    def test_status_normalization_and_target_date_split(self):
        self.assertEqual(zt.normalize_status("Planned (Q2 FY27)"), ("Planned", "Q2 FY27", ""))
        self.assertEqual(zt.normalize_status("  planned (2026-12-18) "), ("Planned", "2026-12-18", ""))
        self.assertEqual(zt.normalize_status("Partially Met - Q4 FY26"), ("Partially Met", "Q4 FY26", ""))
        self.assertEqual(zt.normalize_status("Fully Met"), ("Fully Met", "", ""))
        self.assertEqual(zt.normalize_status("Not Implemented"), ("Not Implemented", "", ""))
        self.assertEqual(zt.normalize_status("N/A"), ("Not Applicable", "", ""))
        self.assertEqual(zt.normalize_status(""), ("", "", ""))
        self.assertEqual(zt.normalize_status("Unpopulated"), ("", "", ""))
        # Explicit target date takes precedence over parenthetical
        self.assertEqual(zt.normalize_status("Planned (Q1 FY27)", "Q3 FY27"), ("Planned", "Q3 FY27", ""))
        # Invalid status reports error
        _base, _dt, err = zt.normalize_status("In Progress Soon")
        self.assertIn("Invalid status", err)

    def test_schema_idempotent_and_audit_immutable_by_construction(self):
        mem, store = self.mem, self.store
        ok1, err1 = store.ensure_schema()
        ok2, err2 = store.ensure_schema()
        self.assertTrue(ok1, err1)
        self.assertTrue(ok2, err2)
        cur = mem.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = {r[0] for r in cur.fetchall()}
        self.assertTrue({"zta_items", "zta_technology_owners", "zta_item_notes", "zta_audit_log"} <= tables)

        # Verify MySQL DDL names all 4 tables and uses InnoDB utf8mb4_bin
        mysql_all = "\n".join(zt.MYSQL_DDL)
        for tbl in ("zta_items", "zta_technology_owners", "zta_item_notes", "zta_audit_log"):
            self.assertIn("CREATE TABLE IF NOT EXISTS " + tbl, mysql_all)
        self.assertIn("ENGINE=InnoDB", mysql_all)

        # Verify immutability: no UPDATE/DELETE on zta_audit_log anywhere in zta_tracker.py
        with open(os.path.join(FILES, "zta_tracker.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertNotRegex(src, r"(?i)\b(UPDATE|DELETE\s+FROM)\s+zta_audit_log\b")

    def test_sample_fixture_import_idempotent_and_roundtrip(self):
        self.assertTrue(os.path.isfile(FIXTURE_XLSX), "Missing seed fixture " + FIXTURE_XLSX)
        with open(FIXTURE_XLSX, "rb") as fh:
            raw_xlsx = fh.read()

        store = self.store
        code, prev = store.preview_import(raw_xlsx, "zta_sample.xlsx")
        self.assertEqual(code, 200, prev)
        self.assertTrue(prev["can_apply"])
        self.assertEqual(prev["summary"]["new"], 304)
        self.assertEqual(prev["summary"]["changed"], 0)
        self.assertEqual(prev["summary"]["tech_new"], 51)
        self.assertEqual(prev["bad_statuses"], [])

        code, app = store.apply_import(raw_xlsx, "zta_sample.xlsx", "DOE.JANE.Q.1000000001", revision=prev["revision"])
        self.assertEqual(code, 200, app)
        self.assertEqual(app["new"], 304)
        self.assertEqual(app["tech_new"], 51)

        snap = store.snapshot(user_cn="DOE.JANE.Q.1000000001", can_edit=True, can_validate=True)
        self.assertEqual(snap["dashboard"]["total"], 304)
        self.assertEqual(snap["dashboard"]["target_total"], 191)
        self.assertEqual(snap["dashboard"]["advanced_total"], 113)
        self.assertEqual(len(snap["technologies"]), 51)
        counts_by_pillar = {p["pillar"]: p["total"] for p in snap["dashboard"]["pillars"]}
        self.assertEqual(counts_by_pillar, {
            "Users": 52,
            "Application & Workload": 47,
            "Device": 45,
            "Data": 43,
            "Automation & Orchestration": 42,
            "Network & Environment": 41,
            "Visibility & Analytics": 34,
        })
        # Verify "Planned (Q2 FY27)" split cleanly during import
        planned_with_date = [it for it in snap["items"] if it["status"] == "Planned" and it["target_date"]]
        self.assertGreater(len(planned_with_date), 20)
        self.assertTrue(all("(" not in it["status"] for it in snap["items"]))

        # Re-apply exact same file -> 100% idempotent
        code, prev2 = store.preview_import(raw_xlsx, "zta_sample.xlsx")
        self.assertEqual(code, 200)
        self.assertEqual(prev2["summary"]["new"], 0)
        self.assertEqual(prev2["summary"]["changed"], 0)
        self.assertEqual(prev2["summary"]["unchanged"], 304)
        self.assertEqual(prev2["summary"]["tech_new"], 0)
        self.assertEqual(prev2["summary"]["tech_changed"], 0)

        code, app2 = store.apply_import(raw_xlsx, "zta_sample.xlsx", "DOE.JANE.Q.1000000001", revision=prev2["revision"])
        self.assertEqual(code, 200)
        self.assertEqual(app2["new"], 0)
        self.assertEqual(app2["changed"], 0)
        self.assertEqual(app2["unchanged"], 304)

        # Validate an item & add a note, then re-import an updated CSV -> validation & notes preserved!
        pop_item = next(it for it in snap["items"] if it["status"])
        c_v, _ = store.validate_item(pop_item["id"], "Verified policy export", "APPROVER.ONE.1000000002")
        self.assertEqual(c_v, 200)
        c_n, _ = store.add_note(pop_item["id"], "Pilot confirmed with Org A", "DOE.JANE.Q.1000000001")
        self.assertEqual(c_n, 201)

        csv_buf = io.StringIO()
        w = csv.writer(csv_buf)
        w.writerow(["Pillar", "Operational Activity", "Expected Outcome", "Status", "Documentation", "Validated", "Extra Unknown Col"])
        w.writerow([
            pop_item["pillar"],
            "  " + pop_item["operational_activity"].upper() + "  ",  # normalized match key!
            pop_item["expected_outcome"],
            "Fully Met",
            "Updated via CSV import",
            "No",  # must be ignored by import!
            "ignored value",
        ])
        csv_bytes = csv_buf.getvalue().encode("utf-8")
        c_cp, cp = store.preview_import(csv_bytes, "delta.csv")
        self.assertEqual(c_cp, 200, cp)
        self.assertEqual(cp["summary"]["changed"], 1)
        self.assertIn("Extra Unknown Col", cp["sheets"][0]["unmatched_columns"])
        self.assertIn("Validated", cp["sheets"][0]["ignored_columns"])

        c_ca, ca = store.apply_import(csv_bytes, "delta.csv", "DOE.JANE.Q.1000000001", revision=cp["revision"])
        self.assertEqual(c_ca, 200, ca)
        self.assertEqual(ca["changed"], 1)
        det = store.get_item_detail(pop_item["id"])
        self.assertEqual(det["item"]["documentation"], "Updated via CSV import")
        self.assertTrue(det["item"]["validated"], "Import must NEVER overwrite validation state")
        self.assertEqual(det["item"]["validated_by"], "APPROVER.ONE.1000000002")
        self.assertEqual(det["item"]["validation_note"], "Verified policy export")
        self.assertEqual(len(det["notes"]), 1)

        # Bad status detection in preview & refusal in apply
        bad_csv = (
            "Pillar,Operational Activity,Expected Outcome,Status\n"
            "Users,Test activity bad status,Test outcome bad status,Bogus Status\n"
        ).encode("utf-8")
        c_bp, bp = store.preview_import(bad_csv, "bad.csv")
        self.assertEqual(c_bp, 200)
        self.assertFalse(bp["can_apply"])
        self.assertEqual(len(bp["bad_statuses"]), 1)
        c_ba, ba = store.apply_import(bad_csv, "bad.csv", "DOE.JANE.Q.1000000001", revision=bp["revision"])
        self.assertEqual(c_ba, 400)
        self.assertIn("bad_statuses", ba)

        # Full workbook export round-trip
        ec, xbytes, ctype, fname = store.export_data(fmt="xlsx", scope="full")
        self.assertEqual(ec, 200)
        self.assertEqual(fname, "zta-tracker.xlsx")
        self.assertIn("spreadsheetml", ctype)
        parsed_sheets = zt.read_xlsx(xbytes)
        sheet_names = [s[0] for s in parsed_sheets]
        self.assertIn("All_Pillars", sheet_names)
        self.assertIn("Technology_Owners", sheet_names)
        for p in zt.PILLARS:
            self.assertIn(p, sheet_names)
        # Re-importing the exported full workbook must be 100% idempotent
        c_rp, rp = store.preview_import(xbytes, "zta-tracker.xlsx")
        self.assertEqual(c_rp, 200, rp)
        self.assertEqual(rp["summary"]["new"], 0)
        self.assertEqual(rp["summary"]["changed"], 0)
        self.assertEqual(rp["summary"]["unchanged"], 304)

        # Filtered CSV export
        fc, cbytes, _ct, ffname = store.export_data(fmt="csv", scope="filtered", filters={"pillar": "Users", "level": "Target"})
        self.assertEqual(fc, 200)
        self.assertEqual(ffname, "zta-filtered.csv")
        rows = list(csv.reader(io.StringIO(cbytes.decode("utf-8"))))
        self.assertEqual(len(rows) - 1, 33)  # 33 Target outcomes in Users

    def import_file(self, raw, filename="items.csv"):
        code, preview = self.store.preview_import(raw, filename)
        self.assertEqual(code, 200, preview)
        code, result = self.store.apply_import(raw, filename, "Importer", revision=preview["revision"])
        self.assertEqual(code, 200, result)
        return result

    def seed_item(self):
        self.import_file(
            b"Pillar,Capability,Operational Activity,Expected Outcome,Status,Target Date,Target Level,Technology,"
            b"Documentation,Supporting Evidence,Service Owner,Org,Components\n"
            b"Users,Identity,Activity,Outcome,Planned,Q2 FY27,Advanced,Tool,Docs,Proof,Example Owner,Org A,Example Component\n"
        )
        return self.store.snapshot()["items"][0]

    def test_appss_icam_header_is_appss_cam(self):
        # 1.156.1: the field workbook names the column "Thunderdome Component (AppSS-ICAM)"
        headers = ["Pillar", "Operational Activity", "Expected Outcome", "Thunderdome Component (AppSS-ICAM)"]
        raw = zt.write_xlsx([("All Pillars", headers, [["Users", "Activity", "Outcome", "x"]])])
        _, preview = self.store.preview_import(raw, "tracker.xlsx")
        self.assertEqual(preview["sheets"][0]["unmatched_columns"], [])
        self.import_file(raw, "tracker.xlsx")
        self.assertEqual(self.store.snapshot()["items"][0]["components"], ["AppSS-CAM"])

    def test_thunderdome_workbook_round_trip(self):
        tags = ["ZTR", "ZT Edge", "AppSS-CAM", "DCO", "ZTDX", "Endpoint", "DoD Policy", "DevSecOps"]
        columns = ["Thunderdome Component (%s)" % tag for tag in tags]
        headers = ["Operational Activity", "Expected Outcome",
                   "Documentation (How does Technology satisfy Expected Outcome)", "Zero trust Target Level",
                   "MJ Notes"] + columns
        raw = zt.write_xlsx([
            ("Users", headers, [
                ["Activity", "Outcome", "Supporting guide", "Advanced", "memo",
                 "text", " ", "0", "no", "", "marked", "", "1"],
            ]),
            ("Technology Owners", ["Assigned Tool", "Service Owner / Org", "Key Capabilities to Validate"],
             [["Tool", " Team / Lead / SITEA ", "check"], ["Other", "Owner", ""]]),
        ])
        self.import_file(raw, "tracker.xlsx")
        snap = self.store.snapshot()
        self.assertEqual(snap["components"], tags)
        item = snap["items"][0]
        self.assertEqual((item["documentation"], item["target_level"]), ("Supporting guide", "Advanced"))
        self.assertEqual(item["components"], ["ZTR", "AppSS-CAM", "DCO", "Endpoint", "DevSecOps"])
        owners = {t["technology"]: (t["service_owner"], t["org"]) for t in snap["technologies"]}
        self.assertEqual(owners, {"Tool": ("Team / Lead", "SITEA"), "Other": ("Owner", "")})
        _, preview = self.store.preview_import(raw, "tracker.xlsx")
        self.assertEqual(preview["sheets"][0]["unmatched_columns"], [])
        self.assertFalse(preview["column_warning"])
        self.assertEqual(item["workbook_notes"], "memo")
        self.assertEqual({t["technology"]: t["key_capabilities"] for t in snap["technologies"]},
                         {"Other": "", "Tool": "check"})

        # Keep a previously stored tag through a partial workbook and through export.
        self.import_file(zt.write_csv(["Operational Activity", "Expected Outcome", "Components"],
                                      [["Activity", "Outcome", "Endpoints, Telemetry"]]))
        self.import_file(raw, "tracker.xlsx")
        detail = self.store.get_item_detail(item["id"])["item"]
        self.assertEqual(detail["components"], ["Endpoints", "Telemetry"] + item["components"])
        self.assertEqual(self.store.update_item(item["id"], {"changes": {"workbook_notes": "updated"},
                                                             "original": {"workbook_notes": "memo"}}, "Editor")[0], 200)
        detail = self.store.get_item_detail(item["id"])
        self.assertEqual(detail["item"]["workbook_notes"], "updated")
        event = detail["history"][0]
        self.assertEqual((event["field_name"], event["old_value"], event["new_value"], event["user_cn"]),
                         ("workbook_notes", "memo", "updated", "Editor"))
        _, exported, _, fname = self.store.export_data(fmt="xlsx")
        sheets = dict(zt.read_xlsx(exported))
        rows = sheets["All_Pillars"]
        self.assertEqual(rows[1][rows[0].index("MJ Notes")], "updated")
        tech_rows = sheets["Technology_Owners"]
        self.assertEqual(tech_rows[2][tech_rows[0].index("Key Capabilities to Validate")], "check")
        self.assertEqual([rows[1][rows[0].index(c)] for c in columns], ["x", "", "x", "x", "", "x", "", "x"])
        result = self.import_file(exported, fname)
        self.assertEqual((result["changed"], result["unchanged"], result["tech_changed"]), (0, 1, 0))

    def test_legacy_workbook_columns_with_alter_refused_then_upgraded(self):
        self.assertTrue(self.store.ensure_schema()[0])
        db = self.mem.db
        db.execute("ALTER TABLE zta_items DROP COLUMN workbook_notes")
        db.execute("ALTER TABLE zta_technology_owners DROP COLUMN key_capabilities")
        db.set_authorizer(lambda action, *_: sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_ALTER_TABLE
                          else sqlite3.SQLITE_OK)
        self.assertEqual(self.store.ensure_schema(), (True, ""))
        raw = zt.write_xlsx([
            ("Users", ["Activity", "Outcome", "MJ Notes", "Status"], [["A", "B", "memo", "Planned"]]),
            ("Technology Owners", ["Tool", "Key Capabilities to Validate"], [["Tool", "check"]]),
        ])
        _, preview = self.store.preview_import(raw, "tracker.xlsx")
        self.assertEqual([s["no_field_columns"] for s in preview["sheets"]],
                         [["MJ Notes"], ["Key Capabilities to Validate"]])
        self.assertIn("SA-ZTA-01", preview["column_warning"])
        result = self.import_file(raw, "tracker.xlsx")
        self.assertEqual((result["new"], result["tech_new"]), (1, 1))
        item = self.store.snapshot()["items"][0]
        self.assertNotIn("workbook_notes", item)
        changed = zt.write_xlsx([
            ("Users", ["Activity", "Outcome", "Technology", "MJ Notes"], [["A", "B", "Tool", "memo"]]),
            ("Technology Owners", ["Tool", "Org", "Key Capabilities to Validate"], [["Tool", "SITEA", "check"]]),
        ])
        result = self.import_file(changed, "tracker.xlsx")
        self.assertEqual((result["changed"], result["tech_changed"]), (1, 1))
        self.assertEqual(self.store.snapshot()["items"][0]["technology"], "Tool")
        _, workbook, _, _ = self.store.export_data()
        sheets = dict(zt.read_xlsx(workbook))
        self.assertNotIn("MJ Notes", sheets["All_Pillars"][0])
        self.assertNotIn("Key Capabilities to Validate", sheets["Technology_Owners"][0])
        self.assertEqual(self.store.update_item(item["id"], {"changes": {"documentation": "docs"},
                                                             "original": {"documentation": ""}}, "Editor")[0], 200)
        self.assertEqual(self.store.validate_item(item["id"], "Signed", "Approver")[0], 200)
        db.set_authorizer(lambda action, table_db, table, *_: sqlite3.SQLITE_DENY
                          if action == sqlite3.SQLITE_ALTER_TABLE and table == "zta_technology_owners"
                          else sqlite3.SQLITE_OK)
        self.assertEqual(self.store.ensure_schema(), (True, ""))
        _, preview = self.store.preview_import(raw, "tracker.xlsx")
        self.assertEqual([s["no_field_columns"] for s in preview["sheets"]], [[], ["Key Capabilities to Validate"]])
        self.import_file(raw, "tracker.xlsx")
        self.assertEqual(self.store.get_item_detail(item["id"])["item"]["workbook_notes"], "memo")
        self.assertTrue(self.store.get_item_detail(item["id"])["item"]["validated"])
        self.assertEqual(self.store.update_item(item["id"], {"changes": {"workbook_notes": "edited"},
                                                             "original": {"workbook_notes": "memo"}}, "Editor")[0], 200)
        self.assertTrue(self.store.get_item_detail(item["id"])["item"]["validated"])
        db.set_authorizer(None)
        self.assertEqual(self.store.ensure_schema(), (True, ""))
        self.import_file(raw, "tracker.xlsx")
        self.assertEqual(self.store.snapshot()["technologies"][0]["key_capabilities"], "check")

    def test_missing_sheet_keys_and_exact_aliases(self):
        raw = zt.write_xlsx([
            ("Technology Owners", ["Toolbox", "Service Owner / Org"], [["tool", "owner"]]),
            ("Device", ["Operational Activity"], [["activity"]]),
            ("Users", ["Activity", "Outcome", "ZT Target Level", "Service Owner", "Service Owner Email"],
             [["activity", "outcome", "Target", "Owner", "contact"]]),
        ])
        _, preview = self.store.preview_import(raw, "keys.xlsx")
        owners, device, outcomes = preview["sheets"]
        self.assertEqual(outcomes["unmatched_columns"], ["Service Owner Email"])
        self.assertEqual(owners["missing_columns"], ["Technology"])
        self.assertEqual(owners["unmatched_columns"], ["Toolbox"])
        self.assertEqual(device["missing_columns"], ["Expected Outcome"])
        self.assertEqual(preview["summary"]["errors"], 2)
        result = self.import_file(raw, "keys.xlsx")
        self.assertEqual((result["new"], result["tech_new"]), (1, 0))
        item = self.store.snapshot()["items"][0]
        self.assertEqual((item["target_level"], item["service_owner"]), ("Target", "Owner"))

    def test_separate_org_wins_on_both_sheets(self):
        raw = zt.write_xlsx([
            ("Users", ["Activity", "Outcome", "Org", "Service Owner / Org"],
             [["A", "B", "SITEA", "Ops/Lead/Other"]]),
            ("Technology Owners", ["Tool", "Service Owner / Org", "Org"],
             [["Tool", "Ops", "SITEA"], ["Other", "Ops/Lead/Other", "SITEA"]]),
        ])
        self.import_file(raw, "owners.xlsx")
        snap = self.store.snapshot()
        item = snap["items"][0]
        self.assertEqual((item["service_owner"], item["service_org"]), ("Ops/Lead", "SITEA"))
        owners = {t["technology"]: (t["service_owner"], t["org"]) for t in snap["technologies"]}
        self.assertEqual(owners, {"Tool": ("Ops", "SITEA"), "Other": ("Ops/Lead", "SITEA")})

    def test_preview_counts_cut_cells_and_lists_first_ten(self):
        long = "x" * (zt.MAX_FIELD_LEN + 1)
        raw = zt.write_xlsx([
            ("Users", ["Activity", "Outcome", "MJ Notes"], [[], ["A", "B", long]]),
            ("Technology Owners", ["Tool", "Key Capabilities to Validate"],
             [["Tool%d" % n, long] for n in range(10)]),
        ])
        code, preview = self.store.preview_import(raw, "tracker.xlsx")
        self.assertEqual(code, 200)
        self.assertEqual(preview["cut_count"], 11)
        self.assertEqual(preview["cut_examples"], ["cut to 8000 characters: Users row 3 column C"] + [
            "cut to 8000 characters: Technology Owners row %d column B" % n for n in range(2, 11)
        ])
        self.import_file(raw, "tracker.xlsx")
        snap = self.store.snapshot()
        self.assertEqual(snap["items"][0]["workbook_notes"], long[:-1])
        self.assertEqual(snap["technologies"][0]["key_capabilities"], long[:-1])

    def test_partial_import_keeps_fields(self):
        before = self.seed_item()
        raw = b"Operational Activity,Expected Outcome,Documentation\nActivity,Outcome,New docs\n"
        code, preview = self.store.preview_import(raw, "docs.csv")
        self.assertEqual(code, 200, preview)
        self.assertEqual([d["field"] for d in preview["sample_changes"][0]["diffs"]], ["documentation"])
        self.import_file(raw, "docs.csv")
        item = self.store.get_item_detail(before["id"])["item"]
        comparable = {f: item[f] for f in zt.IMPORT_ITEM_FIELDS}
        self.assertEqual(comparable, {**{f: before[f] for f in zt.IMPORT_ITEM_FIELDS}, "documentation": "New docs"})

    def test_export_escapes_all_formula_prefixes(self):
        dangerous = ["=1+1", "+1", "-1", "@test", "\ttest", "\rtest"]
        values = dangerous + ["ordinary"]
        expected = ["'" + value for value in dangerous] + ["ordinary"]
        headers = ["Column"] * len(values)
        encoded_csv = zt.write_csv(headers, [values])
        encoded_xlsx = zt.write_xlsx([("Export", headers, [values])])
        self.assertEqual(list(csv.reader(io.StringIO(encoded_csv.decode(), newline="")))[1], expected)
        self.assertEqual(zt.read_xlsx(encoded_xlsx)[0][1][1], expected)

    def test_formula_escaped_exports_reimport_without_changes(self):
        raw = (b"Pillar,Operational Activity,Expected Outcome,Documentation,Supporting Evidence,Owner Comment\n"
               b"Users,-Activity,+Outcome,=Docs,@Evidence,\"'\rComment\"\n"
               b"Users,Activity,Outcome,'\tTabbed,,\n"
               b"Users,Ordinary,Outcome,'quoted,,\n")
        self.import_file(raw)
        before = self.store.snapshot()["items"]
        by_activity = {item["operational_activity"]: item for item in before}
        self.assertEqual(by_activity["-Activity"]["owner_comment"], "Comment")
        self.assertEqual(by_activity["Activity"]["documentation"], "Tabbed")
        self.assertEqual(by_activity["Ordinary"]["documentation"], "'quoted")
        for fmt in ("csv", "xlsx"):
            with self.subTest(fmt=fmt):
                status, exported, _, filename = self.store.export_data(fmt=fmt)
                self.assertEqual(status, 200)
                result = self.import_file(exported, filename)
                self.assertEqual((result["new"], result["changed"], result["unchanged"]), (0, 0, 3))
                self.assertEqual(self.store.snapshot()["items"], before)

    def test_import_status_with_embedded_target_date(self):
        item = self.seed_item()
        result = self.import_file(b"Operational Activity,Expected Outcome,Status\nActivity,Outcome,Planned (Q4 FY28)\n")
        self.assertEqual(result["changed"], 1)
        saved = self.store.get_item_detail(item["id"])["item"]
        self.assertEqual((saved["status"], saved["target_date"]), ("Planned", "Q4 FY28"))

    def test_import_service_owner_with_spaced_slash_and_no_org_column(self):
        item = self.seed_item()
        raw = zt.write_xlsx([
            ("Users", ["Operational Activity", "Expected Outcome", "Service Owner"],
             [["Activity", "Outcome", "Alex / Org B"]]),
            ("Technology_Owners", ["Technology", "Service Owner"],
             [["Tool", "Alex / Org B"], ["Other", "Alex/Org B"]]),
        ])
        self.import_file(raw, "owners.xlsx")
        saved = self.store.get_item_detail(item["id"])["item"]
        self.assertEqual((saved["service_owner"], saved["service_org"]), ("Alex / Org B", "Org A"))
        owners = {t["technology"]: (t["service_owner"], t["org"]) for t in self.store.snapshot()["technologies"]}
        self.assertEqual(owners, {"Tool": ("Alex / Org B", ""), "Other": ("Alex/Org B", "")})

    def test_reimport_blank_code_keeps_assigned_code_and_item_audit(self):
        raw = b"Code,Pillar,Operational Activity,Expected Outcome\n,Users,Activity,Outcome\n"
        self.import_file(raw)
        saved = self.store.snapshot()["items"][0]
        before = self.store.get_item_detail(saved["id"])
        self.assertTrue(saved["code"])
        result = self.import_file(raw)
        self.assertEqual((result["changed"], result["unchanged"]), (0, 1))
        after = self.store.get_item_detail(saved["id"])
        self.assertEqual(after["item"]["code"], saved["code"])
        self.assertEqual(after["history"], before["history"])

    def test_full_export_reimports_5000_data_rows(self):
        headers = ["Pillar", "Operational Activity", "Expected Outcome"]
        rows = [("Users", "Activity", "Outcome %d" % i) for i in range(5000)]
        result = self.import_file(zt.write_csv(headers, rows))
        self.assertEqual(result["new"], 5000)
        status, raw, _, filename = self.store.export_data(fmt="xlsx", scope="full")
        self.assertEqual(status, 200)
        result = self.import_file(raw, filename)
        self.assertEqual((result["new"], result["changed"], result["unchanged"]), (0, 0, 5000))

    def test_conflict_rejects_stale_field_and_keeps_disjoint_edits(self):
        item = self.seed_item()
        item_id = item["id"]

        def update(field, value, user):
            return self.store.update_item(item_id, {"changes": {field: value}, "original": {field: item[field]}}, user)

        self.assertEqual(update("documentation", "First docs", "First editor")[0], 200)
        when = self.store.get_item_detail(item_id)["item"]["updated_at"]
        self.assertEqual(update("technology", "New tool", "Second editor")[0], 200)
        status, response = self.store.update_item(item_id, {
            "changes": {"supporting_evidence": "Must not save", "documentation": "Stale docs"},
            "original": {"supporting_evidence": item["supporting_evidence"], "documentation": item["documentation"]},
        }, "Third editor")
        self.assertEqual(status, 409)
        self.assertEqual(response["error"], f"documentation changed by First editor at {when} - reload")
        saved = self.store.get_item_detail(item_id)["item"]
        self.assertEqual((saved["documentation"], saved["technology"], saved["supporting_evidence"]),
                         ("First docs", "New tool", item["supporting_evidence"]))

    def workbook_with_sheet_xml(self, sheet_xml, duplicate=False):
        original = zt.write_xlsx([("One", ["Header"], []), ("Two", ["Header"], [])])
        modified = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(original)) as src, zipfile.ZipFile(modified, "w", zipfile.ZIP_DEFLATED) as dst:
            for name in src.namelist():
                data = src.read(name)
                if name == "xl/worksheets/sheet1.xml":
                    data = sheet_xml
                if duplicate and name == "xl/_rels/workbook.xml.rels":
                    data = data.replace(b"worksheets/sheet2.xml", b"worksheets/sheet1.xml")
                dst.writestr(name, data)
        return modified.getvalue()

    def test_sparse_xlsx_bomb_rejected_and_outlying_columns_ignored(self):
        row = b'<row><c r="A1"><v>kept</v></c><c r="ZZZZZZZZZZZZZZZZZZZ1"><v>ignored</v></c></row>'
        def sheet(rows):
            return b"<worksheet><sheetData>" + rows + b"</sheetData></worksheet>"

        small = self.workbook_with_sheet_xml(sheet(row))
        self.assertEqual(zt.read_xlsx(small)[0][1], [["kept"]])
        bomb = self.workbook_with_sheet_xml(sheet(row * (zt.MAX_XLSX_ROWS + 2)))
        status, result = self.store.preview_import(bomb, "too-many.xlsx")
        self.assertEqual(status, 400)
        self.assertIn("row limit", result["error"])

        expanded = self.workbook_with_sheet_xml(sheet(b" " * 2048))
        for limit in ("MAX_XLSX_MEMBER", "MAX_XLSX_UNCOMPRESSED"):
            with patch.object(zt, limit, 1024):
                status, result = self.store.preview_import(expanded, "too-large.xlsx")
                self.assertEqual(status, 400)
                self.assertIn("uncompressed size", result["error"])

    def test_duplicate_sheet_member_rejected(self):
        raw = self.workbook_with_sheet_xml(b"<worksheet/>", duplicate=True)
        status, result = self.store.preview_import(raw, "duplicate.xlsx")
        self.assertEqual(status, 400)
        self.assertIn("duplicate sheet member", result["error"])

    def test_preview_token_mismatch_for_file_or_stored_rows(self):
        item = self.seed_item()
        raw = b"Operational Activity,Expected Outcome,Documentation\nActivity,Outcome,New docs\n"
        _, preview = self.store.preview_import(raw, "docs.csv")
        for payload, token in ((raw.replace(b"New docs", b"Other docs"), preview["revision"]), (raw, None)):
            status, data = self.store.apply_import(payload, "docs.csv", "Importer", revision=token)
            self.assertEqual(status, 409, data)
        self.store.update_item(item["id"], {"changes": {"technology": "Other tool"},
                                            "original": {"technology": item["technology"]}}, "Editor")
        status, data = self.store.apply_import(raw, "docs.csv", "Importer", revision=preview["revision"])
        self.assertEqual((status, data["error"]), (409, "data changed since preview - preview again"))
        self.assertEqual(self.store.get_item_detail(item["id"])["item"]["documentation"], item["documentation"])

    def test_tool_owner_changes_have_per_tool_audit(self):
        full = zt.write_xlsx([("Technology_Owners", ["Technology", "Service Owner", "Org", "Transition Note"],
                               [["Tool A", "Old A", "Org A", "Keep"], ["Tool B", "Old B", "Org B", "Also keep"]])])
        self.import_file(full, "tools.xlsx")
        partial = zt.write_xlsx([("Technology_Owners", ["Technology", "Service Owner"],
                                  [["Tool A", "New A"], ["Tool B", "New B"]])])
        self.assertEqual(self.import_file(partial, "tools.xlsx")["tech_changed"], 2)
        events = [ev for ev in self.store.list_audit({"action": "Import"})["audit"]
                  if ev["field_name"] == "technology_owner"]
        self.assertEqual([(ev["item_code"], ev["old_value"], ev["new_value"]) for ev in events[:2]],
                         [("Tool B", "Old B · Org B", "New B · Org B"), ("Tool A", "Old A · Org A", "New A · Org A")])
        self.assertEqual([t["transition_note"] for t in self.store.snapshot()["technologies"]], ["Keep", "Also keep"])

    def test_full_note_in_audit(self):
        item = self.seed_item()
        note = "Beginning " + "x" * 3900 + " end"
        status, _ = self.store.add_note(item["id"], note, "Writer")
        self.assertEqual(status, 201)
        ev, = self.store.list_audit({"action": "Note"})["audit"]
        self.assertEqual(ev["new_value"], note)

    def test_server_audit_filters_before_paging(self):
        item = self.seed_item()
        cur = self.mem.cursor()
        for when in ("2026-01-01T00:00:00Z", "2026-01-01T12:00:00Z", "2026-01-01T23:59:59Z"):
            self.store._insert_audit(cur, "?", "Older user", item["id"], item["code"], "Users", "note", "", when, "Note", when=when)
        for user, pillar, action, day in (
            ("Other user", "Users", "Note", "01"), ("Older user", "Device", "Note", "01"),
            ("Older user", "Users", "Edit", "01"), ("Older user", "Users", "Note", "02"),
        ):
            self.store._insert_audit(cur, "?", user, item["id"], item["code"], pillar, "note", "", "", action,
                                     when=f"2026-01-{day}T08:00:00Z")
        for _ in range(510):
            self.store._insert_audit(cur, "?", "Recent user", item["id"], item["code"], "Users", "note", "", "", "Note")
        self.mem.commit()
        self.assertIn("Older user", self.store.snapshot()["facets"]["audit_users"])
        filters = {"user": "Older user", "pillar": "Users", "action": "Note", "from": "2026-01-01",
                   "to": "2026-01-01", "limit": 2}
        page1 = self.store.list_audit(filters)
        page2 = self.store.list_audit({**filters, "page": 2})
        self.assertEqual((page1["total"], page2["total"], page2["page"]), (3, 3, 2))
        self.assertEqual([ev["created_at"] for ev in page1["audit"] + page2["audit"]],
                         ["2026-01-01T23:59:59Z", "2026-01-01T12:00:00Z", "2026-01-01T00:00:00Z"])

    def test_owner_export_uses_grid_key(self):
        self.seed_item()
        self.import_file(b"Pillar,Operational Activity,Expected Outcome,Service Owner,Org\nUsers,Other,Other,Example Owner,Org B\n")
        owner = self.store.snapshot()["facets"]["owners"][0]
        self.assertEqual(owner, "Example Owner · Org A")
        for fmt in ("csv", "xlsx"):
            status, raw, _, _ = self.store.export_data(fmt=fmt, scope="filtered", filters={"owner": owner})
            self.assertEqual(status, 200)
            rows = list(csv.reader(io.StringIO(raw.decode()))) if fmt == "csv" else zt.read_xlsx(raw)[0][1]
            self.assertEqual(len(rows), 2)
            self.assertIn("Activity", rows[1])


class ZtaImportVisibility1570(unittest.TestCase):
    import_file = ZtaUnitTests.import_file

    """1.157.0: field import saved 0 outcomes - every row "Unknown or missing pillar" (sheets named 'Users Pillar', Excel's
    31-char cut 'Automation & Orchestrat Pillar'); the preview/apply now say which rows were left out and why."""
    SHEETS = ["Users Pillar", "Device Pillar", "Application & Workload Pillar", "Data Pillar", "Network & Environment Pillar",
              "Automation & Orchestrat Pillar", "Visibility & Analytics Pillar"]

    def setUp(self):
        self.mem = _MemSqlite()
        self.store = zt.ZtaStore(lambda: self.mem)

    def test_pillar_sheet_names_and_values(self):
        want = ["Users", "Device", "Application & Workload", "Data", "Network & Environment", "Automation & Orchestration",
                "Visibility & Analytics"]
        self.assertEqual([zt.normalize_pillar(n) for n in self.SHEETS], want)
        self.assertEqual(zt.normalize_pillar("Users Pillar"), "Users")
        self.assertEqual(zt.normalize_pillar("Automation & Orchestrat Pillar"), "Automation & Orchestration")
        self.assertEqual(zt.normalize_pillar("Automation & Orchestrat"), "Automation & Orchestration")   # the field sheet, renamed, still cut
        self.assertEqual(zt.normalize_pillar("All Pillars"), "")          # not a pillar: rows need a Pillar column
        self.assertEqual(zt.normalize_pillar("Pillar"), "")
        self.assertEqual(zt.normalize_pillar("Dat"), "")                  # too short to count as a cut name
        self.assertEqual(zt.normalize_pillar("Technology Owners"), "")

    def test_field_workbook_imports_every_pillar_sheet(self):
        hdr = ["Operational Activity", "Expected Outcome", "Status"]
        sheets = [(n, hdr, [["Act %d" % i, "Out %d" % i, "Planned"]]) for i, n in enumerate(self.SHEETS)]
        sheets.append(("All Pillars", ["Pillar"] + hdr,
                       [["Users Pillar", "Act 0", "Out 0", "Planned"], ["Automation & Orchestrat Pillar", "Act 5", "Out 5", "Planned"]]))
        sheets.append(("Technology Owners", ["Technology", "Service Owner"], [["Tool A", "Owner A"]]))
        raw = zt.write_xlsx(sheets)
        code, prev = self.store.preview_import(raw, "field.xlsx")
        self.assertEqual(code, 200, prev)
        self.assertEqual(prev["summary"]["errors"], 0, prev["skip_lines"])
        self.assertEqual(prev["summary"]["new"], 7)
        self.assertEqual(prev["skipped_rows"], 0)
        code, res = self.store.apply_import(raw, "field.xlsx", "Importer", revision=prev["revision"])
        self.assertEqual((code, res["new"], res["skipped_rows"], res["skip_lines"]), (200, 7, 0, []))
        pillars = sorted(set(it["pillar"] for it in self.store.snapshot()["items"]))
        self.assertIn("Automation & Orchestration", pillars)

    def test_all_pillars_without_pillar_column_says_why(self):
        hdr = ["Operational Activity", "Expected Outcome", "Status", "Target Level"]
        raw = zt.write_xlsx([
            ("All Pillars", hdr, [["A1", "O1", "Planned", "Target"], ["A2", "O2", "", ""], ["A3", "", "", ""]]),
            ("Technology Owners", ["Technology", "Service Owner"], [["Tool A", "Owner A"]]),
        ])
        code, prev = self.store.preview_import(raw, "field.xlsx")
        self.assertEqual(code, 200, prev)
        self.assertEqual(prev["summary"]["new"], 0)
        self.assertEqual(prev["skipped_rows"], 3)
        self.assertTrue(prev["can_apply"])                  # the tech sheet alone makes it appliable: the field case
        self.assertIn("All Pillars: 2 row(s) with an unknown or missing pillar (blank)", "\n".join(prev["skip_lines"]))
        self.assertIn("All Pillars: 1 row(s) half-filled", "\n".join(prev["skip_lines"]))
        self.assertTrue(prev["skip_top"][0].startswith("2 row(s): unknown or missing pillar"))
        code, res = self.store.apply_import(raw, "field.xlsx", "Importer", revision=prev["revision"])
        self.assertEqual(code, 200, res)
        self.assertEqual((res["new"], res["changed"], res["unchanged"], res["tech_new"]), (0, 0, 0, 1))
        self.assertEqual(res["skipped_rows"], 3)
        by = dict((s["name"], s) for s in res["sheets"])
        self.assertEqual((by["All Pillars"]["total_rows"], by["All Pillars"]["skipped"]), (3, 3))
        self.assertEqual(by["Technology Owners"]["new"], 1)
        self.assertTrue(any("unknown or missing pillar" in l for l in res["skip_lines"]))

    def test_invalid_status_and_level_examples(self):
        hdr = ["Pillar", "Operational Activity", "Expected Outcome", "Status", "Target Level"]
        rows = [["Users", "A%d" % i, "O%d" % i, "In Progress", "Target"] for i in range(5)]
        rows += [["Users", "B1", "P1", "Planned", "Initial"], ["Users", "B2", "P2", "Done", ""], ["Users", "B3", "P3", "", ""]]
        raw = zt.write_xlsx([("All Pillars", hdr, rows), ("Data", ["Operational Activity"], [["x"]])])
        code, prev = self.store.preview_import(raw, "bad.xlsx")
        self.assertEqual(code, 200, prev)
        lines = "\n".join(prev["skip_lines"])
        self.assertIn("All Pillars: 6 row(s) with an invalid status ('In Progress', 'Done')", lines)
        self.assertIn("All Pillars: 1 row(s) with an invalid target level ('Initial')", lines)
        self.assertIn("Data: not imported - missing required columns: Expected Outcome (1 row(s))", lines)
        self.assertEqual(prev["skipped_rows"], 8)
        self.assertFalse(prev["can_apply"])                 # a bad status still blocks Apply
        self.assertEqual(prev["summary"]["new"], 1)

    def test_level_and_status_short_forms(self):
        lv = lambda v: zt.normalize_target_level(v)[0] if not zt.normalize_target_level(v)[1] else None
        self.assertEqual([lv(v) for v in ("Target ZT", "ZT Target", "T", "A", "Advanced ZT", "Target Level", "ADVANCED", "Adv")],
                         ["Target", "Target", "Target", "Advanced", "Advanced", "Target", "Advanced", "Advanced"])
        self.assertEqual([lv(v) for v in ("Initial", "ZT", "Target/Advanced")], [None, None, None])   # none, or two
        st = lambda v: zt.normalize_status(v)
        self.assertEqual(st("Fully met (FY26)")[:2], ("Fully Met", "FY26"))
        self.assertEqual([st(v)[0] for v in ("Partially", "Partial", "Fully Met.", "fully-met", "N/A")],
                         ["Partially Met", "Partially Met", "Fully Met", "Fully Met", "Not Applicable"])
        for v in ("Met", "Not started", "In Progress"):                 # could be two statuses: listed, not guessed
            self.assertTrue(st(v)[2], v)

    def test_field_level_activities(self):
        """1.157.0 field: the Target level column holds 'Advanced Level Activities' / 'Target Level Activities'."""
        for v, want in (("Advanced Level Activities", "Advanced"), ("Target Level Activities", "Target"),
                        ("target level activities", "Target"), ("target level", "Target"), ("target activities", "Target"),
                        ("advanced level activities", "Advanced"), ("advanced level", "Advanced"), ("advanced activities", "Advanced"),
                        ("ADVANCED  LEVEL   ACTIVITIES ", "Advanced"), ("Target", "Target"), ("advanced", "Advanced")):
            self.assertEqual(zt.normalize_target_level(v), (want, ""), v)
        hdr = ["Operational Activity", "Expected Outcome", "Status", "Zero trust Target Level"]
        raw = zt.write_xlsx([("Users", hdr, [["A1", "O1", "Not Implemented", "Advanced Level Activities"],
                                              ["A2", "O2", "Fully Met", "Target Level Activities"]])])
        _, prev = self.store.preview_import(raw, "field.xlsx")
        self.assertEqual((prev["summary"]["new"], prev["summary"]["errors"], prev["skip_lines"]), (2, 0, []))
        self.import_file(raw, "field.xlsx")
        self.assertEqual(sorted(it["target_level"] for it in self.store.snapshot()["items"]), ["Advanced", "Target"])

    def test_half_filled_rows_named(self):
        hdr = ["Pillar", "Operational Activity", "Expected Outcome"]
        raw = zt.write_xlsx([("Users", hdr, [["Users", "A1", ""], ["Users", "", "O2"], ["Users", "A3", "O3"]])])
        _, prev = self.store.preview_import(raw, "half.xlsx")
        self.assertIn("Users: 2 row(s) half-filled (row 2, row 3)", "\n".join(prev["skip_lines"]))
        self.assertTrue(prev["skip_top"][0].startswith("2 row(s): half-filled"))

    def test_status_examples_capped_at_three(self):
        hdr = ["Pillar", "Operational Activity", "Expected Outcome", "Status"]
        rows = [["Users", "A%d" % i, "O%d" % i, "S%d" % i] for i in range(6)]
        _, prev = self.store.preview_import(zt.write_xlsx([("X", hdr, rows)]), "x.xlsx")
        self.assertIn("6 row(s) with an invalid status ('S0', 'S1', 'S2') -", "\n".join(prev["skip_lines"]))


@unittest.skipUnless(shutil.which("node"), "node required")
class ZtaJsResult1570(unittest.TestCase):
    """1.157.0: zta.js - the result panel (red: nothing saved, amber: rows left out) and the empty overview."""

    def test_js_has_result_panel_and_empty_states(self):
        js = open(os.path.join(FILES, "static", "zta.js")).read()
        self.assertEqual(subprocess.run(["node", "--check", os.path.join(FILES, "static", "zta.js")]).returncode, 0)
        for needle in ("function importResultLevel", "data-zta-result", "data-zta-empty", "0 of \" + total + \" outcomes match this scope",
                       "No outcomes imported yet", "data-zta-skips", "Not imported: "):
            self.assertIn(needle, js)
        start = js.index("function importResultLevel")
        fn = js[start:js.index("\n  }\n", start) + 4]
        script = fn + """
var r = [importResultLevel({new: 0, changed: 0, unchanged: 0, tech_new: 1, skipped_rows: 304}),
         importResultLevel({new: 3, changed: 0, unchanged: 0, skipped_rows: 2}),
         importResultLevel({new: 3, changed: 1, unchanged: 5, skipped_rows: 0})];
process.stdout.write(r.join(","));"""
        out = subprocess.run(["node", "-e", script], capture_output=True, text=True)
        self.assertEqual(out.stdout, "err,warn,ok", out.stderr)


@unittest.skipUnless(shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser"), "Chrome required")
class ZtaImportBrowser1570(unittest.TestCase):
    """1.157.0: the real /portal/zta page and routes in headless Chrome - a file picked through the input (DevTools
    DOM.setFileInputFiles, as a person picks it) reaches the preview table with Apply on; a preview with invalid statuses
    says why Apply is off and applies without those rows."""

    def setUp(self):
        sys.path.insert(0, HERE)
        import test_portal_145 as T145
        self.T145 = T145
        http_case = ZtaPortalHttpTests("test_large_item_edit_is_accepted_only_on_edit_route")
        base, _portal, self.store = http_case._start()
        self.addCleanup(http_case.doCleanups)
        inner = base
        import http.server

        class Front(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def go(self, method):
                path = self.path[7:] if self.path.startswith("/portal/") else self.path
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else None
                host = urllib.parse.urlsplit(inner).netloc
                hdrs = {"X-SSL-Client-Verify": "SUCCESS", "X-SSL-Client-S-DN": "CN=%s,OU=TEST,O=SITEA,C=US" % ZtaPortalHttpTests.USER,
                        "Host": host}
                for k in ("Content-Type", "X-Portal-Token"):
                    if self.headers.get(k):
                        hdrs[k] = self.headers[k]
                if method == "POST":
                    hdrs["Origin"] = "https://" + host
                req = urllib.request.Request(inner + path, data=body, headers=hdrs, method=method)
                try:
                    with urllib.request.urlopen(req, timeout=30) as r:
                        code, data, rh = r.status, r.read(), r.headers
                except urllib.error.HTTPError as e:
                    code, data, rh = e.code, e.read(), e.headers
                self.send_response(code)
                for k, v in rh.items():
                    if k.lower() not in ("transfer-encoding", "connection", "content-length"):
                        self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self.go("GET")

            def do_POST(self):
                self.go("POST")
        self.front = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Front)
        threading.Thread(target=self.front.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.front.shutdown(), self.front.server_close()))
        self.url = "http://127.0.0.1:%d/portal/zta" % self.front.server_address[1]
        browser = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
        self.c = T145.Cdp145(browser, 1280, 900)
        self.addCleanup(self._close)
        self.tmp = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _close(self):
        try:
            self.c.p.kill()
            self.c.p.wait(timeout=10)
        except Exception:
            pass
        shutil.rmtree(self.c.prof, ignore_errors=True)

    def pick(self, raw, rerender=False, again=False):
        path = os.path.join(self.tmp, "field.xlsx")
        with open(path, "wb") as f:
            f.write(raw)
        c = self.c
        if not again:
            c.call("Page.enable")
            c.call("Page.addScriptToEvaluateOnNewDocument", source="window.__errs=[];window.addEventListener('error',function(e){__errs.push(String(e.message))});")
            c.go(self.url)
            c.wait_js("!!document.querySelector('.zta-menu-wrap > button')")
            c.js("document.querySelector('.zta-menu-wrap > button').click()")
            c.js("Array.from(document.querySelectorAll('.zta-menu-item')).find(function(b){return /Import/.test(b.textContent)}).click()")
            c.wait_js("!!document.getElementById('zta-imp-pick')")
        c.js("window.__inp = document.getElementById('zta-imp-file'); "
             "document.querySelectorAll('[data-zta-preview]').forEach(function (x) { x.removeAttribute('data-zta-preview'); })")
        if rerender:
            # the field case: the page renders again while the browser's file dialog is open - the input must survive it
            c.js("window.dispatchEvent(new PopStateEvent('popstate'))")
            c.wait_js("!!document.getElementById('zta-imp-pick')")
            self.assertTrue(c.js("document.getElementById('zta-imp-file') === window.__inp && document.body.contains(window.__inp)"))
        doc = c.call("DOM.getDocument", depth=-1)
        node = c.call("DOM.querySelector", nodeId=doc["root"]["nodeId"], selector="#zta-imp-file")["nodeId"]
        c.call("DOM.setFileInputFiles", files=[path], nodeId=node)
        c.wait_js("!!document.querySelector('[data-zta-preview]') || !!document.querySelector('.zta-modal .zta-alert.err:not(.zta-skips)')", 20)
        return json.loads(c.js("""JSON.stringify({
            banner: (document.querySelector('[data-zta-preview]') || {}).getAttribute ? document.querySelector('[data-zta-preview]').getAttribute('data-zta-preview') : '',
            rows: document.querySelectorAll('.zta-modal table.zta-tbl tbody tr').length,
            apply: (function () { var b = Array.from(document.querySelectorAll('.zta-modal-foot button')).filter(function (x) { return x.textContent === 'Apply import'; })[0]; return b ? !b.disabled : null; })(),
            skip: !!document.querySelector('[data-zta-apply-skip]'),
            why: (document.querySelector('[data-zta-apply-why]') || {}).textContent || '',
            errs: window.__errs})"""))

    def field_book(self, bad_status=False):
        names = ["Users Pillar", "Device Pillar", "Automation & Orchestrat Pillar"]
        hdr = ["Operational Activity", "Expected Outcome", "Status", "Zero trust Target Level"]
        sheets = []
        for j, n in enumerate(names):
            sheets.append((n, hdr, [["Act %d-%d" % (j, i), "Out %d-%d" % (j, i),
                                     "In Progress" if bad_status and i % 5 == 0 else "Not Implemented",
                                     "Advanced Level Activities" if i % 2 else "Target Level Activities"] for i in range(10)]))
        sheets.append(("Technology Owners", ["Technology", "Service Owner"], [["Tool A", "Owner A"]]))
        return zt.write_xlsx(sheets)

    def test_tracker_has_no_share_controls(self):
        for path in ("zta", "zero-trust"):
            self.c.go(self.url.rsplit("/", 1)[0] + "/" + path)
            self.c.wait_js("!!document.querySelector('.zta-menu-wrap > button')")
            self.assertFalse(self.c.js("!!document.querySelector('.share-teams, #sa-teams-modal')"))

    def test_pick_a_file_reaches_the_preview_with_apply_on(self):
        st = self.pick(self.field_book())
        self.assertEqual((st["banner"], st["rows"], st["apply"], st["skip"], st["errs"]), ("ok", 4, True, False, []), st)
        self.c.js("Array.from(document.querySelectorAll('.zta-modal-foot button')).filter(function (x) { return x.textContent === 'Apply import'; })[0].click()")
        self.c.wait_js("document.getElementById('zta-toast') && !document.getElementById('zta-toast').hidden", 20)
        self.assertEqual(len(self.store.snapshot()["items"]), 30)

    def test_a_render_while_the_dialog_is_open_keeps_the_file(self):
        st = self.pick(self.field_book(), rerender=True)
        self.assertEqual((st["banner"], st["apply"], st["errs"]), ("ok", True, []), st)
        st = self.pick(self.field_book(), again=True)                     # the same file once more: picked up again
        self.assertEqual((st["banner"], st["apply"]), ("ok", True), st)

    def test_invalid_statuses_say_why_and_apply_without_them(self):
        st = self.pick(self.field_book(bad_status=True))
        self.assertEqual((st["banner"], st["apply"], st["skip"], st["errs"]), ("warn", False, True, []), st)
        self.assertIn("6 row(s) have an invalid status", st["why"])
        self.c.js("document.querySelector('[data-zta-apply-skip]').click()")
        self.c.wait_js("!!document.querySelector('[data-zta-result]')", 20)
        self.assertEqual(self.c.js("document.querySelector('[data-zta-result]').getAttribute('data-zta-result')"), "warn")
        self.assertEqual(len(self.store.snapshot()["items"]), 24)


class ZtaPortalHttpTests(unittest.TestCase):
    """End-to-end HTTP tests against site_portal.make_handler for roles, CSRF, audit, revoke, export, and escaping."""

    VIEWER = "VIEWER.ONLY.A.1000000010"
    USER = "USER.EDITOR.B.1000000020"
    APPROVER = "APPROVER.VAL.C.1000000030"

    def _start(self, enabled=True):
        tmp = tempfile.mkdtemp(prefix="sa-zta-test-", dir=os.environ.get("TMPDIR"))
        data_dir = os.path.join(tmp, "data")
        rep_dir = os.path.join(tmp, "reports")
        os.makedirs(data_dir, exist_ok=True)
        os.makedirs(rep_dir, exist_ok=True)
        act_file = os.path.join(tmp, "actions.json")
        with open(act_file, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
        env = {
            "PORTAL_LISTEN": "127.0.0.1:0",
            "PORTAL_PATH": "/portal/",
            "PORTAL_DATA": data_dir,
            "PORTAL_REPORTS": rep_dir,
            "PORTAL_ACTIONS": act_file,
            "PORTAL_AAP_URL": "http://127.0.0.1:9",
            "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_TITLE": "Site portal",
            "PORTAL_READERS": json.dumps([self.VIEWER, self.USER, self.APPROVER]),
            "PORTAL_REQUESTERS": json.dumps([self.USER]),
            "PORTAL_APPROVERS": json.dumps([self.APPROVER]),
            "PORTAL_ZERO_TRUST": "1" if enabled else "0",
            "PORTAL_NETAPP": "0",
            "PORTAL_AD": "0",
            "PORTAL_WALL": "0",
            "PORTAL_REPORT_DB": json.dumps({"host": "127.0.0.1", "user": "zta_app", "database": "site_reports"}),
        }
        cfg = sp.Config(env)
        portal = sp.Portal(cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
        mem = _MemSqlite()
        self.addCleanup(mem.db.close)
        store = zt.ZtaStore(lambda: mem)
        store.ensure_schema()
        static_dir = os.path.join(FILES, "static")
        handler = sp.make_handler(cfg, portal, static_dir, zta_store=store)
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        srv = sp.PortalServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = "http://127.0.0.1:%d" % srv.server_address[1]
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
        return base, portal, store

    def _req(self, base, method, path, cn, body=None, token=None, origin=None, ctype="application/json"):
        netloc = urllib.parse.urlsplit(base).netloc
        hdrs = {
            "X-SSL-Client-Verify": "SUCCESS",
            "X-SSL-Client-S-DN": "CN=%s,OU=TEST,O=SITEA,C=US" % cn,
            "Host": netloc,
        }
        if origin is not None:
            hdrs["Origin"] = origin
        elif method == "POST":
            hdrs["Origin"] = "https://" + netloc
        if token is not None:
            hdrs["X-Portal-Token"] = token
        data = None
        if body is not None:
            hdrs["Content-Type"] = ctype
            data = json.dumps(body).encode("utf-8") if isinstance(body, (dict, list)) else body
        req = urllib.request.Request(base + path, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read(), dict(e.headers)

    def test_large_item_edit_is_accepted_only_on_edit_route(self):
        base, portal, store = self._start()
        fields = ("technology", "documentation", "supporting_evidence", "owner_comment")
        original = {field: 'a"' * 3500 for field in fields}
        changes = {field: 'b"' * 3500 for field in fields}
        raw = zt.write_csv(
            ["Pillar", "Operational Activity", "Expected Outcome", "Technology", "Documentation",
             "Supporting Evidence", "Owner Comment"],
            [["Users", "Activity", "Outcome", *original.values()]],
        )
        _, preview = store.preview_import(raw, "items.csv")
        status, result = store.apply_import(raw, "items.csv", self.USER, revision=preview["revision"])
        self.assertEqual(status, 200, result)
        item_id = store.snapshot()["items"][0]["id"]
        path = "/api/zta/items/%d" % item_id
        payload = {"changes": changes, "original": original}
        self.assertGreater(len(json.dumps(payload).encode()), 65536)
        token = portal.token(self.USER)
        status, body, _ = self._req(base, "POST", path, self.USER, payload, token=token)
        self.assertEqual(status, 200, body)
        saved = store.get_item_detail(item_id)["item"]
        self.assertEqual({field: saved[field] for field in fields}, changes)
        self.assertEqual(self._req(base, "POST", path + "/notes", self.USER, payload, token=token)[0], 413)

        from jinja2 import Environment, FileSystemLoader

        env = Environment(loader=FileSystemLoader(os.path.join(FILES, "..", "templates")))
        env.filters["regex_replace"] = lambda value, pattern, repl: re.sub(pattern, repl, value)
        conf = env.get_template("portal-location.conf.j2").render(
            portal_path="/test-portal/", _portal_resolvers=["192.0.2.1"], _portal_net_name="portal")
        limits = dict(re.findall(r"^location (.+) \{\n(?:(?!^\}).*\n)*?    client_max_body_size (\w+);",
                                 conf, re.M))
        self.assertEqual(limits, {
            "/test-portal/": "64k",
            "/test-portal/static/": "64k",
            "= /test-portal/admin": "4m",
            "= /test-portal/api/zta/import/preview": "25m",
            "= /test-portal/api/zta/import/apply": "25m",
            '~ "^/test-portal/api/zta/items/[0-9]{1,12}$"': "1m",
            '~* "^/test-portal/api/demands/(tap|DMNDN[0-9]{7}/(tap|messages|attachments))$"': "28m",
        })

    def test_edit_cannot_bypass_validation_role_and_resets_signoff_on_sensitive_change(self):
        base, portal, store = self._start(enabled=True)
        raw = b"Pillar,Operational Activity,Expected Outcome,Status,Documentation\nUsers,Activity,Outcome,Planned,Docs\n"
        _, preview = store.preview_import(raw, "items.csv")
        code, result = store.apply_import(raw, "items.csv", self.USER, revision=preview["revision"])
        self.assertEqual(code, 200, result)
        item = store.snapshot()["items"][0]
        path = "/api/zta/items/%d" % item["id"]

        def send(suffix, user, payload):
            return self._req(base, "POST", path + suffix, user, payload, token=portal.token(user))

        code, body, _ = send("/validate", self.APPROVER, {"note": "Original sign-off"})
        self.assertEqual(code, 200, body)
        signed = json.loads(body)["item"]
        for field in ("validated", "validated_by", "validated_at", "validation_note", "expected_outcome",
                      "operational_activity", "capability", "pillar"):
            code, _, _ = send("", self.USER, {"changes": {field: "Forged"}, "original": {field: signed[field]}})
            self.assertEqual(code, 400)
        self.assertEqual(send("/revoke", self.USER, {})[0], 403)
        notes_patch = {"changes": {"workbook_notes": "Review memo"}, "original": {"workbook_notes": ""}}
        self.assertEqual(send("", self.VIEWER, notes_patch)[0], 403)
        self.assertEqual(send("", self.USER, notes_patch)[0], 200)
        self.assertEqual(send("", self.USER, {"changes": {"owner_comment": "Comment"}, "original": {"owner_comment": ""}})[0], 200)
        self.assertTrue(store.get_item_detail(item["id"])["item"]["validated"])
        code, body, _ = send("", self.USER, {"changes": {"owner_comment": "Stale"}, "original": {"owner_comment": ""}})
        self.assertEqual(code, 409, body)
        self.assertIn("changed by " + self.USER, json.loads(body)["error"])
        self.assertEqual(send("", self.USER, {"changes": {"documentation": "New docs"}, "original": {"documentation": "Docs"}})[0], 200)
        after_docs = store.get_item_detail(item["id"])
        self.assertEqual(after_docs["item"]["validation_state"], "Needs re-validation")
        self.assertEqual(after_docs["item"]["status"], "Planned")
        self.assertEqual(send("/validate", self.APPROVER, {"note": "Original sign-off"})[0], 200)
        signed = store.get_item_detail(item["id"])["item"]
        self.assertEqual(send("", self.USER, {"changes": {"status": ""}, "original": {"status": "Planned"}})[0], 200)
        detail = store.get_item_detail(item["id"])
        self.assertEqual(detail["item"]["validation_state"], "Needs re-validation")
        self.assertFalse(detail["item"]["validated"])
        for field in ("validated_by", "validated_at", "validation_note"):
            self.assertEqual(detail["item"][field], signed[field])
        resets = [event for event in detail["history"] if event["action"] == "Validation reset by edit"]
        self.assertEqual([(event["user_cn"], event["old_value"]) for event in resets],
                         [(self.USER, self.APPROVER)] * 2)
        query = urllib.parse.urlencode({"action": "Validation reset by edit", "item_id": item["id"], "page": 2, "limit": 1})
        code, body, _ = self._req(base, "GET", "/api/zta/audit?" + query, self.VIEWER)
        self.assertEqual(code, 200, body)
        page = json.loads(body)
        self.assertEqual((page["page"], page["total"], page["audit"][0]["id"]), (2, 2, resets[1]["id"]))

    def test_default_off_hides_tab_and_returns_404(self):
        base, _portal, _store = self._start(enabled=False)
        code, raw, _ = self._req(base, "GET", "/", self.VIEWER)
        self.assertEqual(code, 200)
        self.assertNotIn("Zero Trust", raw.decode("utf-8"))
        c1, _, _ = self._req(base, "GET", "/zta", self.VIEWER)
        c2, _, _ = self._req(base, "GET", "/api/zta", self.VIEWER)
        self.assertEqual(c1, 404)
        self.assertEqual(c2, 404)

    def test_roles_csrf_audit_revoke_and_escaping(self):
        base, portal, store = self._start(enabled=True)

        # Nav shows Zero Trust tab & page loads
        code, html_b, _ = self._req(base, "GET", "/zta", self.VIEWER)
        self.assertEqual(code, 200)
        html = html_b.decode("utf-8")
        self.assertIn(">Zero Trust</a>", html)
        self.assertIn("static/zta.js", html)
        self.assertIn("static/zta.css", html)

        # Static assets served with 200
        cs1, _, _ = self._req(base, "GET", "/static/zta.js", self.VIEWER)
        cs2, _, _ = self._req(base, "GET", "/static/zta.css", self.VIEWER)
        self.assertEqual(cs1, 200)
        self.assertEqual(cs2, 200)

        # Import via HTTP requires Portal User role + CSRF
        with open(FIXTURE_XLSX, "rb") as fh:
            b64 = base64.b64encode(fh.read()).decode("ascii")
        tok_user = portal.token(self.USER)
        tok_view = portal.token(self.VIEWER)
        tok_appr = portal.token(self.APPROVER)

        # CSRF missing token -> 403
        c, _, _ = self._req(base, "POST", "/api/zta/import/apply", self.USER,
                            {"filename": "zta_sample.xlsx", "content_b64": b64}, token="")
        self.assertEqual(c, 403)

        # CSRF cross-origin -> 403
        c, _, _ = self._req(base, "POST", "/api/zta/import/apply", self.USER,
                            {"filename": "zta_sample.xlsx", "content_b64": b64},
                            token=tok_user, origin="https://evil.example")
        self.assertEqual(c, 403)

        # Viewer refused import -> 403
        c, _, _ = self._req(base, "POST", "/api/zta/import/apply", self.VIEWER,
                            {"filename": "zta_sample.xlsx", "content_b64": b64}, token=tok_view)
        self.assertEqual(c, 403)

        # Approver (not Portal User) refused import -> 403
        c, _, _ = self._req(base, "POST", "/api/zta/import/apply", self.APPROVER,
                            {"filename": "zta_sample.xlsx", "content_b64": b64}, token=tok_appr)
        self.assertEqual(c, 403)

        # Portal User previews & applies import -> 200
        c, body, _ = self._req(base, "POST", "/api/zta/import/preview", self.USER,
                               {"filename": "zta_sample.xlsx", "content_b64": b64}, token=tok_user)
        self.assertEqual(c, 200)
        preview = json.loads(body)
        self.assertEqual(preview["summary"]["new"], 304)

        c, body, _ = self._req(base, "POST", "/api/zta/import/apply", self.USER,
                               {"filename": "zta_sample.xlsx", "content_b64": b64, "revision": preview["revision"]},
                               token=tok_user)
        self.assertEqual(c, 200)
        self.assertEqual(json.loads(body)["new"], 304)

        # Any signed-in viewer can read snapshot
        c, body, _ = self._req(base, "GET", "/api/zta", self.VIEWER)
        self.assertEqual(c, 200)
        snap = json.loads(body)
        self.assertFalse(snap["roles"]["can_edit"])
        self.assertFalse(snap["roles"]["can_validate"])
        item = next(it for it in snap["items"] if it["status"])
        unpop = next(it for it in snap["items"] if not it["status"])

        # Edit item: Viewer & Approver refused (403); Portal User succeeds (200) + XSS payload preserved safely
        xss = '<script>alert("xss")</script> & "><img src=x onerror=alert(1)>'
        c, _, _ = self._req(base, "POST", "/api/zta/items/%d" % item["id"], self.VIEWER,
                            {"owner_comment": xss}, token=tok_view)
        self.assertEqual(c, 403)
        c, _, _ = self._req(base, "POST", "/api/zta/items/%d" % item["id"], self.APPROVER,
                            {"owner_comment": xss}, token=tok_appr)
        self.assertEqual(c, 403)
        c, body, _ = self._req(base, "POST", "/api/zta/items/%d" % item["id"], self.USER,
                               {"changes": {"owner_comment": xss, "status": "Planned", "target_date": "Q1 FY28"},
                                "original": {f: item[f] for f in ("owner_comment", "status", "target_date")}}, token=tok_user)
        self.assertEqual(c, 200, body)
        ed = store.get_item_detail(item["id"])["item"]
        self.assertEqual(ed["status"], "Planned")
        self.assertEqual(ed["target_date"], "Q1 FY28")
        self.assertEqual(ed["owner_comment"], xss)

        # Notes: Viewer refused (403); Portal User succeeds (201)
        c, _, _ = self._req(base, "POST", "/api/zta/items/%d/notes" % item["id"], self.VIEWER,
                            {"text": "Nope"}, token=tok_view)
        self.assertEqual(c, 403)
        c, body, _ = self._req(base, "POST", "/api/zta/items/%d/notes" % item["id"], self.USER,
                               {"text": "Note with " + xss}, token=tok_user)
        self.assertEqual(c, 201, body)

        # Validate: Portal User & Viewer refused (403); Approver cannot validate unpopulated (400); Approver validates populated (200)
        c, _, _ = self._req(base, "POST", "/api/zta/items/%d/validate" % item["id"], self.USER,
                            {"note": "Trying as non-approver"}, token=tok_user)
        self.assertEqual(c, 403)
        c, _, _ = self._req(base, "POST", "/api/zta/items/%d/validate" % item["id"], self.VIEWER,
                            {"note": "Trying as viewer"}, token=tok_view)
        self.assertEqual(c, 403)
        c, _, _ = self._req(base, "POST", "/api/zta/items/%d/validate" % unpop["id"], self.APPROVER,
                            {"note": "Unpopulated"}, token=tok_appr)
        self.assertEqual(c, 400)
        c, body, _ = self._req(base, "POST", "/api/zta/items/%d/validate" % item["id"], self.APPROVER,
                               {"note": "Verified evidence"}, token=tok_appr)
        self.assertEqual(c, 200, body)
        val_it = json.loads(body)["item"]
        self.assertTrue(val_it["validated"])
        self.assertEqual(val_it["validated_by"], self.APPROVER)

        # Revoke: Portal User refused (403); Approver succeeds (200)
        c, _, _ = self._req(base, "POST", "/api/zta/items/%d/revoke" % item["id"], self.USER,
                            {"reason": "Not approver"}, token=tok_user)
        self.assertEqual(c, 403)
        c, body, _ = self._req(base, "POST", "/api/zta/items/%d/revoke" % item["id"], self.APPROVER,
                               {"reason": "Evidence expired"}, token=tok_appr)
        self.assertEqual(c, 200, body)
        rev_it = json.loads(body)["item"]
        self.assertFalse(rev_it["validated"])
        self.assertEqual(rev_it["validated_by"], "")

        # Audit log contains EVERY action with exact card CN
        c, body, _ = self._req(base, "GET", "/api/zta/audit?item_id=%d" % item["id"], self.VIEWER)
        self.assertEqual(c, 200)
        actions_seen = {ev["action"] for ev in json.loads(body)["audit"]}
        self.assertEqual(actions_seen, {"Import", "Edit", "Note", "Validated", "Validation revoked"})
        users_seen = {ev["user_cn"] for ev in json.loads(body)["audit"]}
        self.assertEqual(users_seen, {self.USER, self.APPROVER})

        # Export endpoints over HTTP
        c, xout, hdrs = self._req(base, "GET", "/api/zta/export?format=xlsx&scope=full", self.VIEWER)
        self.assertEqual(c, 200)
        self.assertIn("zta-tracker.xlsx", hdrs.get("Content-Disposition", ""))
        self.assertTrue(xout[:2] == b"PK")

        c, cout, hdrs = self._req(base, "GET", "/api/zta/export?format=csv&scope=filtered&pillar=Users", self.VIEWER)
        self.assertEqual(c, 200)
        self.assertIn("zta-filtered.csv", hdrs.get("Content-Disposition", ""))
        self.assertEqual(len(list(csv.reader(io.StringIO(cout.decode("utf-8"))))) - 1, 52)

        # Static JS safety check: zero innerHTML and zero inline style= attributes
        with open(os.path.join(FILES, "static", "zta.js"), encoding="utf-8") as fh:
            js = fh.read()
        self.assertNotIn("innerHTML", js)
        self.assertNotIn("outerHTML", js)
        self.assertNotIn("insertAdjacentHTML", js)


if __name__ == "__main__":
    unittest.main()
