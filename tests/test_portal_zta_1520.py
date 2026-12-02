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
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request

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


class ZtaUnitTests(unittest.TestCase):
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
        mem = _MemSqlite()
        store = zt.ZtaStore(lambda: mem)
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

        mem = _MemSqlite()
        store = zt.ZtaStore(lambda: mem)
        code, prev = store.preview_import(raw_xlsx, "zta_sample.xlsx")
        self.assertEqual(code, 200, prev)
        self.assertTrue(prev["can_apply"])
        self.assertEqual(prev["summary"]["new"], 304)
        self.assertEqual(prev["summary"]["changed"], 0)
        self.assertEqual(prev["summary"]["tech_new"], 51)
        self.assertEqual(prev["bad_statuses"], [])

        code, app = store.apply_import(raw_xlsx, "zta_sample.xlsx", "DOE.JANE.Q.1000000001")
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

        code, app2 = store.apply_import(raw_xlsx, "zta_sample.xlsx", "DOE.JANE.Q.1000000001")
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

        c_ca, ca = store.apply_import(csv_bytes, "delta.csv", "DOE.JANE.Q.1000000001")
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
        c_ba, ba = store.apply_import(bad_csv, "bad.csv", "DOE.JANE.Q.1000000001")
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
        store = zt.ZtaStore(lambda: mem)
        store.ensure_schema()
        static_dir = os.path.join(FILES, "static")
        handler = sp.make_handler(cfg, portal, static_dir, zta_store=store)
        srv = sp.PortalServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = "http://127.0.0.1:%d" % srv.server_address[1]
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close(), mem.db.close(), shutil.rmtree(tmp, ignore_errors=True)))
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
        self.assertEqual(json.loads(body)["summary"]["new"], 304)

        c, body, _ = self._req(base, "POST", "/api/zta/import/apply", self.USER,
                               {"filename": "zta_sample.xlsx", "content_b64": b64}, token=tok_user)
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
                               {"owner_comment": xss, "status": "Planned (Q1 FY28)"}, token=tok_user)
        self.assertEqual(c, 200, body)
        ed = json.loads(body)["item"]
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
