#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""1.167.0: E2E test for ServiceNow - demand sync (strictly GET-only against fake ServiceNow)."""
import json
import os
import re
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "roles", "site_portal_stack", "files"))
sys.path.insert(0, os.path.join(ROOT, "roles", "servicenow", "library"))

import demands_store as ds  # noqa: E402
import site_servicenow_demand_sync as sync_mod  # noqa: E402
from test_demands_store import make_docx  # noqa: E402


class TestArtifactLabels(unittest.TestCase):
    def test_label_rules_match_portal(self):
        cases = {
            "TAP": ["DMNDN0001236_Pilot_TAP_v3.docx", "TAP_Diagram.png", "tap-quote.msg", "plan.tap.pdf"],
            "Business case": ["Business_Case_Analysis.docx", "BCA_ROM_estimate.xlsx", "cba.pdf", "Justification-v2.docx",
                              "BusinessCase.pptx", "Business Case Analysis v2.pdf"],
            "Quote": [word + "_v2.PDF" for word in ("quote", "quotation", "pricing", "price", "estimate", "BOM", "ROM")],
            "Diagram": ["design.vsd", "design.VSDX", "design.drawio", "diagram.png", "topology.jpg",
                        "Architecture.jpeg", "network_flow.SVG", "flow.pdf"],
            "Other": ["tapir.docx", "staple.pdf", "tap2.png", "quoted.xlsx", "priceless.pdf", "chromium.txt",
                      "from.docx", "flowchart.png", "diagram.docx", "site.pdf", "meeting_notes.docx",
                      "business.docx", "case_study.pdf", "bcas.docx", "mail.msg", "meeting.EML"],
        }
        for label, files in cases.items():
            for name in files:
                with self.subTest(name=name):
                    result = ds.infer_artifact_label(name)
                    self.assertEqual(result[0], label)
                    self.assertTrue(result[1])
                    self.assertEqual(sync_mod.infer_artifact_label(name), result)

    def test_sync_refresh_preserves_manual_label(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "labels.sqlite")
            store = ds.DemandsStore(lambda: sqlite3.connect(path))
            self.assertEqual(store.ensure_schema(), (True, ""))
            num = "DMNDN0000001"
            store.create_demand(dict(number=num, title="SITEA"), "J. Chen")

            def sync(name):
                rows = [dict(sys_id="a" * 32, file_name=name, hash=name)]
                with patch.object(sync_mod, "_sn_list_attachments", return_value=(rows, False)), \
                     patch.object(sync_mod, "_sn_download_attachment_file", return_value=(b"data", False, False)):
                    conn = sqlite3.connect(path)
                    try:
                        sync_mod._sync_demand_attachments(conn.cursor(), True, None, "", "", "", 1,
                                                          num, "b" * 32, ds.utc_now())
                        conn.commit()
                    finally:
                        conn.close()
                return store.get_demand(num, user_cn="J. Chen", can_write=True)["attachments"][0]

            row = sync("plan.drawio")
            self.assertEqual(row["label"], "Diagram")
            self.assertTrue(row["label_auto"])
            self.assertEqual(sync("pricing.pdf")["label"], "Quote")
            self.assertEqual(store.update_attachment_label(num, row["id"], "Other", "J. Chen")[0], 200)
            row = sync("TAP.pdf")
            self.assertEqual((row["label"], row["label_auto"], row["label_rule"]), ("Other", False, ""))


class TestServiceNowDemandSync(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tls_dir = tempfile.mkdtemp(prefix="sn-sync-tls-")
        cls._cert_file = os.path.join(cls._tls_dir, "cert.pem")
        cls._key_file = os.path.join(cls._tls_dir, "key.pem")
        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                "-keyout", cls._key_file, "-out", cls._cert_file,
                "-days", "1", "-subj", "/CN=127.0.0.1",
                "-addext", "subjectAltName=IP:127.0.0.1",
            ],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

    @classmethod
    def tearDownClass(cls):
        for p in (cls._cert_file, cls._key_file):
            try:
                os.unlink(p)
            except OSError:
                pass
        try:
            os.rmdir(cls._tls_dir)
        except OSError:
            pass

    def _wrap_tls(self, srv):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile=self._cert_file, keyfile=self._key_file)
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)

    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
        self.tmp.close()
        self.store = ds.DemandsStore(lambda: sqlite3.connect(self.tmp.name))
        ok, err = self.store.ensure_schema()
        self.assertTrue(ok, err)
        self.store.create_demand({"number": "DMNDN0001234", "title": "Placeholder 1"}, "A. Rivera")
        self.store.create_demand({"number": "DMNDN0001236", "title": "Placeholder 2"}, "A. Rivera")

        self.sn_records = {
            "DMNDN0001234": {
                "number": {"value": "DMNDN0001234", "display_value": "DMNDN0001234"},
                "short_description": {"value": "Demand amendment workflow", "display_value": "Demand amendment workflow"},
                "state": {"value": "2", "display_value": "Screening"},
                "requested_by": {"value": "u1", "display_value": "S. Ellis"},
                "portfolio": {"value": "p1", "display_value": "Governance"},
                "business_unit": {"value": "b1", "display_value": "SITEA HQ"},
                "opened_at": {"value": "2026-12-06 08:00:00", "display_value": "2026-12-06 08:00:00"},
                "due_date": {"value": "2026-12-18", "display_value": "2026-12-18"},
                "assignment_group": {"value": "g1", "display_value": "Enterprise architecture"},
                "sys_id": {"value": "a1b2c3d4e5f60718293a4b5c6d7e8f90", "display_value": "a1b2c3d4e5f60718293a4b5c6d7e8f90"},
                "sys_updated_on": {"value": "2026-12-10 09:00:00", "display_value": "2026-12-10 09:00:00"},
            },
            "DMNDN0001236": {
                "number": {"value": "DMNDN0001236", "display_value": "DMNDN0001236"},
                "short_description": {"value": "PQC migration roadmap", "display_value": "PQC migration roadmap"},
                "state": {"value": "2", "display_value": "Screening"},
                "requested_by": {"value": "u2", "display_value": "M. Patel"},
                "portfolio": {"value": "p2", "display_value": "Cybersecurity"},
                "business_unit": {"value": "b2", "display_value": "SITEA Cyber"},
                "opened_at": {"value": "2026-11-18 10:00:00", "display_value": "2026-11-18 10:00:00"},
                "due_date": {"value": "2026-12-14", "display_value": "2026-12-14"},
                "assignment_group": {"value": "g1", "display_value": "Enterprise architecture"},
                "sys_id": {"value": "11223344556677889900aabbccddeeff", "display_value": "11223344556677889900aabbccddeeff"},
                "sys_updated_on": {"value": "2026-12-10 09:30:00", "display_value": "2026-12-10 09:30:00"},
            },
        }
        self.methods_seen = []
        self.write_attempts = []
        self.get_requests = []
        self.att_list_requests = []
        self.att_file_requests = []
        self.sn_attachments = {}        # table_sys_id -> list of metadata dicts
        self.sn_attachment_bytes = {}   # att_sys_id -> bytes
        self.att_403 = False
        self.import_result_rows = []
        self.redirect_to = ""
        outer = self

        class FakeSN(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def _record_write(self):
                outer.methods_seen.append(self.command)
                outer.write_attempts.append((self.command, self.path))
                self.send_response(405)
                self.end_headers()
                self.wfile.write(b'{"error":"read-only test: write forbidden"}')

            do_POST = _record_write
            do_PUT = _record_write
            do_PATCH = _record_write
            do_DELETE = _record_write

            def do_GET(self):
                outer.methods_seen.append("GET")
                if outer.redirect_to:
                    self.send_response(302)
                    self.send_header("Location", outer.redirect_to)
                    self.end_headers()
                    return
                parsed = urllib.parse.urlsplit(self.path)
                if parsed.path == "/api/now/attachment":
                    qs = urllib.parse.parse_qs(parsed.query)
                    outer.att_list_requests.append((parsed.path, parsed.query, qs))
                    if outer.att_403:
                        self.send_response(403)
                        self.end_headers()
                        self.wfile.write(b'{"error":{"message":"Forbidden"}}')
                        return
                    q = (qs.get("sysparm_query") or [""])[0]
                    m_sid = re.search(r"table_sys_id=([0-9a-fA-F]{32})", q)
                    rows = list(outer.sn_attachments.get(m_sid.group(1).lower(), [])) if m_sid else []
                    body = json.dumps({"result": rows}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                m_att_file = re.match(r"^/api/now/attachment/([0-9a-fA-F]{32})/file$", parsed.path)
                if m_att_file:
                    att_sid = m_att_file.group(1).lower()
                    outer.att_file_requests.append(att_sid)
                    if outer.att_403:
                        self.send_response(403)
                        self.end_headers()
                        self.wfile.write(b'{"error":{"message":"Forbidden"}}')
                        return
                    raw = outer.sn_attachment_bytes.get(att_sid)
                    if raw is None:
                        self.send_response(404)
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                if parsed.path != "/api/now/table/dmn_demand":
                    self.send_response(404)
                    self.end_headers()
                    return
                qs = urllib.parse.parse_qs(parsed.query)
                outer.get_requests.append((parsed.path, parsed.query, qs))
                q = (qs.get("sysparm_query") or [""])[0]
                m = re.match(r"^numberIN(.+)$", q)
                if m:
                    nums = m.group(1).split(",")
                    rows = [outer.sn_records[n] for n in nums if n in outer.sn_records]
                else:
                    # gate6: keyset paging - "number>X" + ORDERBYnumber, no offsets
                    assert "sysparm_offset" not in qs, "offset paging is gone"
                    limit = int((qs.get("sysparm_limit") or ["100"])[0])
                    after = re.search(r"(?:^|\^)number>([^^]+)", q)
                    pool = sorted(outer.import_result_rows, key=lambda r: str((r.get("number") or {}).get("value") if isinstance(r.get("number"), dict) else r.get("number")))
                    num = lambda r: str((r.get("number") or {}).get("value") if isinstance(r.get("number"), dict) else r.get("number"))
                    if after:
                        pool = [r for r in pool if num(r) > after.group(1)]
                    rows = pool[:limit]
                body = json.dumps({"result": rows}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeSN)
        self._wrap_tls(self.srv)
        self.sn_url = "https://127.0.0.1:%d" % self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        try:
            os.unlink(self.tmp.name)
        except OSError:
            pass

    def test_sync_readonly_get_only_and_activity_diffs(self):
        # Run 1: initial sync
        conn = sqlite3.connect(self.tmp.name)
        try:
            res1 = sync_mod.sync_demands(
                conn, sn_url=self.sn_url, username="svc_sn", password="pw",
                ca_path=self._cert_file,
                interval_minutes=15, read_at="2026-12-11T09:42:00Z",
            )
        finally:
            conn.close()

        self.assertEqual(res1["known"], 2)
        self.assertEqual(res1["synced"], 2)
        self.assertEqual(res1["read_at"], "2026-12-11T09:42:00Z")
        self.assertEqual(res1["next_read_at"], "2026-12-11T09:57:00Z")
        self.assertEqual(self.write_attempts, [])
        self.assertTrue(all(m == "GET" for m in self.methods_seen))

        # Verify portal reads snapshot + Open in ServiceNow link
        detail = self.store.get_demand("DMNDN0001236", user_cn="A. Rivera", can_write=True)
        self.assertEqual(detail["demand"]["title"], "PQC migration roadmap")
        self.assertEqual(detail["demand"]["portfolio"], "Cybersecurity")
        self.assertEqual(detail["demand"]["sn_state"], "Screening")
        self.assertEqual(
            detail["demand"]["sn_link"],
            "%s/dmn_demand.do?sys_id=11223344556677889900aabbccddeeff" % self.sn_url,
        )
        self.assertEqual(detail["sync"]["last_read_at"], "2026-12-11T09:42:00Z")
        self.assertEqual(detail["sync"]["next_read_at"], "2026-12-11T09:57:00Z")

        # Run 2: ServiceNow state & due_date change on DMNDN0001236
        self.sn_records["DMNDN0001236"]["state"]["display_value"] = "Qualified"
        self.sn_records["DMNDN0001236"]["due_date"]["display_value"] = "2026-12-20"

        # Check mode writes nothing
        conn = sqlite3.connect(self.tmp.name)
        try:
            chk = sync_mod.sync_demands(
                conn, sn_url=self.sn_url, username="svc_sn", password="pw",
                ca_path=self._cert_file,
                interval_minutes=15, check_mode=True, read_at="2026-12-11T09:57:00Z",
            )
        finally:
            conn.close()
        self.assertEqual(chk["changed_demands"], 1)
        detail_chk = self.store.get_demand("DMNDN0001236", user_cn="A. Rivera", can_write=True)
        self.assertEqual(detail_chk["demand"]["sn_state"], "Screening")

        # Real Run 2 writes diff + activity
        conn = sqlite3.connect(self.tmp.name)
        try:
            res2 = sync_mod.sync_demands(
                conn, sn_url=self.sn_url, username="svc_sn", password="pw",
                ca_path=self._cert_file,
                interval_minutes=15, read_at="2026-12-11T09:57:00Z",
            )
        finally:
            conn.close()
        self.assertEqual(res2["changed_demands"], 1)
        self.assertEqual(self.write_attempts, [])
        self.assertTrue(all(m == "GET" for m in self.methods_seen))

        detail2 = self.store.get_demand("DMNDN0001236", user_cn="A. Rivera", can_write=True)
        self.assertEqual(detail2["demand"]["sn_state"], "Qualified")
        self.assertIn("state: Screening to Qualified", detail2["sn_snapshot"]["last_diff_summary"])
        sn_acts = [a for a in detail2["activity"] if a["kind"] == "sn_sync"]
        self.assertTrue(any("state: Screening to Qualified" in a["summary"] for a in sn_acts))

    def test_p1_refuses_cross_host_redirect_without_leaking_auth(self):
        leaked_headers = []

        class TrapServer(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass
            def do_GET(self):
                leaked_headers.append(dict(self.headers.items()))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"result":[]}')

        trap = ThreadingHTTPServer(("127.0.0.1", 0), TrapServer)
        self._wrap_tls(trap)
        threading.Thread(target=trap.serve_forever, daemon=True).start()
        try:
            self.redirect_to = "https://127.0.0.1:%d/steal" % trap.server_address[1]
            with self.assertRaises(RuntimeError):
                sync_mod.fetch_demands_readonly(
                    self.sn_url, "svc_sn", "super-secret-pw", ["DMNDN0001234"],
                    ca_path=self._cert_file,
                )
            # Trap server must NOT have received any Authorization header
            for h in leaked_headers:
                self.assertNotIn("Authorization", h, "Basic auth leaked across redirect!")
            self.assertEqual(leaked_headers, [], "Redirect should have been refused before contacting target")
        finally:
            self.redirect_to = ""
            trap.shutdown()
            trap.server_close()

    def test_p2_refuses_cleartext_http_url(self):
        with self.assertRaises(ValueError):
            sync_mod.fetch_demands_readonly(
                "http://sn.corp.example.mil", "svc_sn", "super-secret-pw", ["DMNDN0001234"],
            )

    def test_p2_clips_long_diff_summary_to_column_size(self):
        # First sync with 480-char short_description
        self.sn_records["DMNDN0001234"]["short_description"]["display_value"] = "A" * 480
        conn = sqlite3.connect(self.tmp.name)
        try:
            sync_mod.sync_demands(
                conn, sn_url=self.sn_url, username="svc_sn", password="pw",
                ca_path=self._cert_file, read_at="2026-12-11T09:00:00Z",
            )
            # Second sync changes both short_description (480 chars) and portfolio (240 chars) -> >1000-char diff
            self.sn_records["DMNDN0001234"]["short_description"]["display_value"] = "B" * 480
            self.sn_records["DMNDN0001234"]["portfolio"]["display_value"] = "P" * 240
            sync_mod.sync_demands(
                conn, sn_url=self.sn_url, username="svc_sn", password="pw",
                ca_path=self._cert_file, read_at="2026-12-11T09:15:00Z",
            )
            cur = conn.cursor()
            cur.execute("SELECT last_diff_summary FROM demand_sn_snapshots WHERE demand_number = 'DMNDN0001234'")
            snap_diff = cur.fetchone()[0]
            cur.execute("SELECT summary FROM demand_activity WHERE demand_number = 'DMNDN0001234' ORDER BY id DESC LIMIT 1")
            act_diff = cur.fetchone()[0]
        finally:
            conn.close()
        self.assertLessEqual(len(snap_diff), 1000)
        self.assertLessEqual(len(act_diff), 1000)

    def test_p2_check_mode_creates_no_tables(self):
        empty_db = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
        empty_db.close()
        try:
            conn = sqlite3.connect(empty_db.name)
            try:
                res = sync_mod.sync_demands(
                    conn, sn_url=self.sn_url, username="svc_sn", password="pw",
                    ca_path=self._cert_file, check_mode=True, read_at="2026-12-11T09:00:00Z",
                )
                cur = conn.cursor()
                cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
                tables = [r[0] for r in cur.fetchall()]
            finally:
                conn.close()
            self.assertEqual(tables, [], "check_mode must not create any tables, created: %r" % (tables,))
            self.assertEqual(res["known"], 0)
            self.assertEqual(res["synced"], 0)
        finally:
            os.unlink(empty_db.name)

    def test_p2_ascii_only_digits_in_sync_regex(self):
        arabic = "DMNDN\u0660\u0661\u0662\u0663\u0664\u0665\u0666"
        self.assertIsNone(sync_mod.DEMAND_NUM_RE.match(arabic))

    def _make_sn_row(self, number, short_desc="Imported demand", state="Screening", group="Cloud Platform"):
        return {
            "number": {"value": number, "display_value": number},
            "short_description": {"value": short_desc, "display_value": short_desc},
            "state": {"value": "2", "display_value": state},
            "requested_by": {"value": "u9", "display_value": "J. Chen"},
            "portfolio": {"value": "p9", "display_value": "Cloud"},
            "business_unit": {"value": "b9", "display_value": "SITEA Cloud"},
            "opened_at": {"value": "2026-12-10 08:00:00", "display_value": "2026-12-10 08:00:00"},
            "due_date": {"value": "2026-12-22", "display_value": "2026-12-22"},
            "assignment_group": {"value": "g9", "display_value": group},
            "sys_id": {"value": "abcdef0123456789abcdef0123456789", "display_value": "abcdef0123456789abcdef0123456789"},
            "sys_updated_on": {"value": "2026-12-11 08:00:00", "display_value": "2026-12-11 08:00:00"},
        }

    def test_import_query_builder_and_url_encoding(self):
        # Both empty -> import off even if states set
        self.assertEqual(sync_mod.build_import_query([], "", ["2"]), "")
        self.assertEqual(sync_mod.format_import_label([], "", ["2"]), "")

        sid = "0123456789abcdef0123456789abcdef"
        q = sync_mod.build_import_query(
            import_groups=["Cloud Platform", sid],
            import_query="portfolio=Cloud^priority=1",
            import_states=["2", "3"],
        )
        self.assertEqual(
            q,
            "assignment_group.nameINCloud Platform^ORassignment_groupIN%s^portfolio=Cloud^priority=1^stateIN2,3" % sid,
        )

        # Rejects '^' in group names or states and control chars in query
        with self.assertRaises(ValueError):
            sync_mod.build_import_query(import_groups=["Bad^Group"])
        with self.assertRaises(ValueError):
            sync_mod.build_import_query(import_groups=["Good"], import_states=["2^3"])
        with self.assertRaises(ValueError):
            sync_mod.build_import_query(import_query="active=true\nstate=2")
        # gate6: an OR-branch filter and a comma in a group name are refused (the limits would not cover every branch / one name)
        with self.assertRaises(ValueError):
            sync_mod.build_import_query(import_groups=["G"], import_query="portfolio=Cloud^NQpriority=1")
        with self.assertRaises(ValueError):
            sync_mod.build_import_query(import_groups=["A,B"])

        # Verify ^NQ is URL-encoded in query parameter, never string-built into URL path, and strictly GET-only
        self.import_result_rows = [self._make_sn_row("DMNDN0002001", "Cloud landing zone")]
        conn = sqlite3.connect(self.tmp.name)
        try:
            res = sync_mod.sync_demands(
                conn, sn_url=self.sn_url, username="svc_sn", password="pw",
                ca_path=self._cert_file, read_at="2026-12-11T10:00:00Z",
                import_groups=["Cloud Platform", sid],
                import_query="portfolio=Cloud^priority=1",
                import_states=["2", "3"],
            )
        finally:
            conn.close()
        self.assertEqual(res["imported"], 1)
        self.assertEqual(self.write_attempts, [])
        self.assertTrue(all(m == "GET" for m in self.methods_seen))
        import_path, raw_query, qs = self.get_requests[0]
        self.assertEqual(import_path, "/api/now/table/dmn_demand")
        self.assertIn("%5Epriority", raw_query)
        self.assertEqual(qs["sysparm_query"][0], q + "^ORDERBYnumber")   # gate6: keyset order
        expected_fields = sync_mod.build_sysparm_fields(sync_mod.normalize_extra_fields(None))
        self.assertEqual(qs["sysparm_fields"][0], expected_fields)

    def test_import_paging_creates_intake_and_updates_existing(self):
        # 5 rows in ServiceNow import filter: 1 existing (DMNDN0001236) + 4 new; cap import_max=4 with batch_size=2
        self.sn_records["DMNDN0001236"]["state"]["display_value"] = "Qualified"
        self.import_result_rows = [
            self.sn_records["DMNDN0001236"],
            self._make_sn_row("DMNDN0002001", "Imported 1"),
            self._make_sn_row("DMNDN0002002", "Imported 2"),
            self._make_sn_row("DMNDN0002003", "Imported 3"),
            self._make_sn_row("DMNDN0002004", "Imported 4 beyond max"),
        ]
        conn = sqlite3.connect(self.tmp.name)
        try:
            res = sync_mod.sync_demands(
                conn, sn_url=self.sn_url, username="svc_sn", password="pw",
                ca_path=self._cert_file, batch_size=2, import_max=4,
                read_at="2026-12-11T10:15:00Z",
                import_groups=["Cloud Platform"],
            )
        finally:
            conn.close()

        self.assertEqual(res["imported"], 3)
        self.assertTrue(res["import_truncated"])
        self.assertEqual(res["import_label"], "Cloud Platform")
        self.assertEqual(self.write_attempts, [])
        self.assertTrue(all(m == "GET" for m in self.methods_seen))

        # Verify paging params on the first two GETs
        import_gets = [qs for _p, _rq, qs in self.get_requests if not qs["sysparm_query"][0].startswith("numberIN")]
        self.assertEqual(len(import_gets), 2)
        self.assertEqual(import_gets[0]["sysparm_limit"][0], "2")
        self.assertTrue(import_gets[0]["sysparm_query"][0].endswith("ORDERBYnumber"))
        self.assertIn("number>", import_gets[1]["sysparm_query"][0])

        # Verify new demand is in stage Intake, created_by "ServiceNow sync", activity "imported from ServiceNow"
        d1 = self.store.get_demand("DMNDN0002001", user_cn="A. Rivera", can_write=True)
        self.assertEqual(d1["demand"]["stage"], "Intake")
        self.assertEqual(d1["demand"]["created_by"], "ServiceNow sync")
        self.assertEqual(d1["demand"]["title"], "Imported 1")
        self.assertTrue(any(a["summary"] == "imported from ServiceNow" for a in d1["activity"]))
        # DMNDN0002004 was past import_max=4
        self.assertIsNone(self.store.get_demand("DMNDN0002004", user_cn="A. Rivera", can_write=True))
        # Existing demand DMNDN0001236 was updated and DMNDN0001234 (not in filter) was still refreshed
        d1236 = self.store.get_demand("DMNDN0001236", user_cn="A. Rivera", can_write=True)
        self.assertEqual(d1236["demand"]["sn_state"], "Qualified")
        d1234 = self.store.get_demand("DMNDN0001234", user_cn="A. Rivera", can_write=True)
        self.assertEqual(d1234["demand"]["sn_state"], "Screening")
        # Portal list_demands exposes import_label in sync meta and excludes "ServiceNow sync" from seen_users
        listing = self.store.list_demands(user_cn="A. Rivera", can_write=True)
        self.assertEqual(listing["sync"]["import_label"], "Cloud Platform")
        self.assertNotIn("ServiceNow sync", listing["seen_users"])

    def test_import_left_filter_never_deletes_or_moves_and_logs_once(self):
        row = self._make_sn_row("DMNDN0003001", "Leaving filter demand", state="Screening")
        self.sn_records["DMNDN0003001"] = row
        self.import_result_rows = [row]

        # Run 1: import DMNDN0003001
        conn = sqlite3.connect(self.tmp.name)
        try:
            res1 = sync_mod.sync_demands(
                conn, sn_url=self.sn_url, username="svc_sn", password="pw",
                ca_path=self._cert_file, read_at="2026-12-11T10:30:00Z",
                import_groups=["Cloud Platform"],
            )
        finally:
            conn.close()
        self.assertEqual(res1["imported"], 1)

        # Move DMNDN0003001 to TAP drafting in the portal
        self.store.move_stage("DMNDN0003001", "TAP drafting", "A. Rivera")

        # Run 2: DMNDN0003001 leaves the import filter and changes state in ServiceNow
        self.import_result_rows = []
        self.sn_records["DMNDN0003001"]["state"]["display_value"] = "Approved"
        conn = sqlite3.connect(self.tmp.name)
        try:
            res2 = sync_mod.sync_demands(
                conn, sn_url=self.sn_url, username="svc_sn", password="pw",
                ca_path=self._cert_file, read_at="2026-12-11T10:45:00Z",
                import_groups=["Cloud Platform"],
            )
        finally:
            conn.close()
        self.assertEqual(res2["left_filter"], ["DMNDN0003001"])
        d = self.store.get_demand("DMNDN0003001", user_cn="A. Rivera", can_write=True)
        self.assertIsNotNone(d)
        self.assertEqual(d["demand"]["stage"], "TAP drafting")
        self.assertEqual(d["demand"]["sn_state"], "Approved")
        left_acts = [a for a in d["activity"] if a["summary"] == "no longer in the import filter"]
        self.assertEqual(len(left_acts), 1)

        # Run 3: still outside the filter -> must NOT log a second time
        conn = sqlite3.connect(self.tmp.name)
        try:
            res3 = sync_mod.sync_demands(
                conn, sn_url=self.sn_url, username="svc_sn", password="pw",
                ca_path=self._cert_file, read_at="2026-12-11T11:00:00Z",
                import_groups=["Cloud Platform"],
            )
        finally:
            conn.close()
        self.assertEqual(res3["left_filter"], [])
        d_again = self.store.get_demand("DMNDN0003001", user_cn="A. Rivera", can_write=True)
        left_acts_again = [a for a in d_again["activity"] if a["summary"] == "no longer in the import filter"]
        self.assertEqual(len(left_acts_again), 1)
        self.assertEqual(self.write_attempts, [])
        self.assertTrue(all(m == "GET" for m in self.methods_seen))

    def test_import_check_mode_writes_nothing_on_empty_db(self):
        self.import_result_rows = [self._make_sn_row("DMNDN0004001", "Check mode demand")]
        empty_db = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
        empty_db.close()
        try:
            conn = sqlite3.connect(empty_db.name)
            try:
                res = sync_mod.sync_demands(
                    conn, sn_url=self.sn_url, username="svc_sn", password="pw",
                    ca_path=self._cert_file, check_mode=True, read_at="2026-12-11T11:15:00Z",
                    import_groups=["Cloud Platform"],
                )
                cur = conn.cursor()
                cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
                tables = [r[0] for r in cur.fetchall()]
            finally:
                conn.close()
            self.assertEqual(tables, [])
            self.assertEqual(res["imported"], 1)
            self.assertEqual(self.write_attempts, [])
            self.assertTrue(all(m == "GET" for m in self.methods_seen))
        finally:
            os.unlink(empty_db.name)

    def test_extra_fields_validation_sync_absent_columns_and_diffs(self):
        # Default list has the 12 standard dmn_demand columns
        self.assertEqual(
            [(f["field"], f["label"]) for f in sync_mod.DEFAULT_EXTRA_FIELDS],
            [
                ("category", "Category"),
                ("type", "Type"),
                ("priority", "Priority"),
                ("approval", "Approval"),
                ("department", "Department"),
                ("demand_manager", "Demand manager"),
                ("program", "Program"),
                ("investment_class", "Investment class"),
                ("investment_type", "Investment type"),
                ("start_date", "Start date"),
                ("approved_start_date", "Approved start"),
                ("approved_end_date", "Approved end"),
            ],
        )

        # Validation: ^[a-z][a-z0-9_.]{0,79}$
        valid = sync_mod.normalize_extra_fields([
            {"field": "u_arb_due_date", "label": "ARB due date"},
            {"field": "demand_manager.name", "label": "Manager"},
            {"field": "a" * 80, "label": "Max length"},
        ])
        self.assertEqual(len(valid), 3)
        for bad in (
            [{"field": "U_Upper", "label": "Bad"}],
            [{"field": "1leading_digit", "label": "Bad"}],
            [{"field": "bad-hyphen", "label": "Bad"}],
            [{"field": "a,b", "label": "Bad"}],
            [{"field": "a^b", "label": "Bad"}],
            [{"field": "", "label": "Bad"}],
            [{"field": "a" * 81, "label": "Too long"}],
            ["not-a-dict"],
            "not-a-list",
        ):
            with self.assertRaises(ValueError, msg="Expected ValueError for %r" % (bad,)):
                sync_mod.normalize_extra_fields(bad)

        # Add extra columns to FakeSN record; intentionally omit u_missing_col to verify absent columns cause no error
        self.sn_records["DMNDN0001236"]["category"] = {"value": "strategic", "display_value": "Strategic"}
        self.sn_records["DMNDN0001236"]["demand_manager"] = {"value": "u5", "display_value": "J. Chen"}
        self.sn_records["DMNDN0001236"]["u_arb_due_date"] = {"value": "2026-12-01", "display_value": "2026-12-01"}

        custom_fields = [
            {"field": "category", "label": "Category"},
            {"field": "demand_manager", "label": "Demand manager"},
            {"field": "u_arb_due_date", "label": "ARB due date"},
            {"field": "u_missing_col", "label": "Missing column"},
        ]

        # Run 1: initial sync with custom extra fields (GET-only)
        conn = sqlite3.connect(self.tmp.name)
        try:
            res1 = sync_mod.sync_demands(
                conn, sn_url=self.sn_url, username="svc_sn", password="pw",
                ca_path=self._cert_file, read_at="2026-12-11T11:30:00Z",
                extra_fields=custom_fields,
            )
        finally:
            conn.close()

        self.assertEqual(res1["synced"], 2)
        self.assertEqual(self.write_attempts, [])
        self.assertTrue(all(m == "GET" for m in self.methods_seen))
        _, _, qs = self.get_requests[-1]
        requested_cols = qs["sysparm_fields"][0].split(",")
        for col in ("category", "demand_manager", "u_arb_due_date", "u_missing_col"):
            self.assertIn(col, requested_cols)
        self.assertEqual(qs["sysparm_display_value"][0], "all")

        d = self.store.get_demand("DMNDN0001236", user_cn="A. Rivera", can_write=True)
        extras = d["sn_snapshot"]["extra_fields"]
        self.assertEqual(
            extras,
            [
                {"field": "category", "label": "Category", "value": "Strategic"},
                {"field": "demand_manager", "label": "Demand manager", "value": "J. Chen"},
                {"field": "u_arb_due_date", "label": "ARB due date", "value": "2026-12-01"},
            ],
        )
        # Missing column is simply absent
        self.assertFalse(any(e["field"] == "u_missing_col" for e in extras))

        # Run 2: change u_arb_due_date and category -> diffs logged like core fields
        self.sn_records["DMNDN0001236"]["category"]["display_value"] = "Operational"
        self.sn_records["DMNDN0001236"]["u_arb_due_date"]["display_value"] = "2026-12-20"
        conn = sqlite3.connect(self.tmp.name)
        try:
            res2 = sync_mod.sync_demands(
                conn, sn_url=self.sn_url, username="svc_sn", password="pw",
                ca_path=self._cert_file, read_at="2026-12-11T11:45:00Z",
                extra_fields=custom_fields,
            )
        finally:
            conn.close()

        self.assertEqual(res2["changed_demands"], 1)
        self.assertEqual(self.write_attempts, [])
        self.assertTrue(all(m == "GET" for m in self.methods_seen))
        d2 = self.store.get_demand("DMNDN0001236", user_cn="A. Rivera", can_write=True)
        self.assertIn("Category: Strategic to Operational", d2["sn_snapshot"]["last_diff_summary"])
        self.assertIn("ARB due date: 2026-12-01 to 2026-12-20", d2["sn_snapshot"]["last_diff_summary"])
        sn_acts = [a for a in d2["activity"] if a["kind"] == "sn_sync"]
        self.assertTrue(any("ARB due date: 2026-12-01 to 2026-12-20" in a["summary"] for a in sn_acts))

        # Empty extra_fields=[] requests only core SN_FIELDS
        conn = sqlite3.connect(self.tmp.name)
        try:
            sync_mod.sync_demands(
                conn, sn_url=self.sn_url, username="svc_sn", password="pw",
                ca_path=self._cert_file, read_at="2026-12-11T12:00:00Z",
                extra_fields=[],
            )
        finally:
            conn.close()
        _, _, qs_core = self.get_requests[-1]
        self.assertEqual(qs_core["sysparm_fields"][0], ",".join(sync_mod.SN_FIELDS))
        self.assertEqual(self.write_attempts, [])
        self.assertTrue(all(m == "GET" for m in self.methods_seen))

    def test_description_sync_line_breaks_and_clipped_diff(self):
        self.assertIn("description", sync_mod.SN_FIELDS)
        desc_v1 = "Line one of demand description.\nLine two with <script>alert(1)</script> plain text.\n" + ("X" * 500)
        self.sn_records["DMNDN0001236"]["description"] = {"value": desc_v1, "display_value": desc_v1}
        conn = sqlite3.connect(self.tmp.name)
        try:
            sync_mod.sync_demands(
                conn, sn_url=self.sn_url, username="svc_sn", password="pw",
                ca_path=self._cert_file, read_at="2026-12-11T12:00:00Z",
                sync_attachments=False,
            )
        finally:
            conn.close()

        d1 = self.store.get_demand("DMNDN0001236", user_cn="A. Rivera", can_write=True)
        self.assertEqual(d1["sn_snapshot"]["description"], desc_v1)
        self.assertIn("\nLine two", d1["sn_snapshot"]["description"])

        # Update description -> diff logged and clipped to <= 1000 chars
        desc_v2 = "Updated first line.\n" + ("Y" * 1200)
        self.sn_records["DMNDN0001236"]["description"] = {"value": desc_v2, "display_value": desc_v2}
        conn = sqlite3.connect(self.tmp.name)
        try:
            res2 = sync_mod.sync_demands(
                conn, sn_url=self.sn_url, username="svc_sn", password="pw",
                ca_path=self._cert_file, read_at="2026-12-11T12:15:00Z",
                sync_attachments=False,
            )
        finally:
            conn.close()
        self.assertEqual(res2["changed_demands"], 1)
        d2 = self.store.get_demand("DMNDN0001236", user_cn="A. Rivera", can_write=True)
        self.assertEqual(d2["sn_snapshot"]["description"], desc_v2)
        self.assertIn("description:", d2["sn_snapshot"]["last_diff_summary"])
        self.assertLessEqual(len(d2["sn_snapshot"]["last_diff_summary"]), 1000)
        self.assertEqual(self.write_attempts, [])
        self.assertTrue(all(m == "GET" for m in self.methods_seen))

    def test_attachments_list_download_unchanged_overcap_removed_403_and_use_as_tap(self):
        dm_sid = "11223344556677889900aabbccddeeff"  # DMNDN0001236
        att_docx_sid = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa1"
        att_big_sid = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa2"
        att_exe_sid = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa3"
        att_pdf_sid = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa4"
        docx_bytes = make_docx(paragraphs=[("Heading1", "ServiceNow TAP"), "Synced from ServiceNow attachment."])
        pdf_bytes = b"%PDF-1.4\n%fake pdf content\n"

        self.sn_attachments[dm_sid] = [
            {
                "sys_id": att_docx_sid,
                "file_name": "PQC_Intake_Draft.docx",
                "size_bytes": str(len(docx_bytes)),
                "content_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "sys_created_by": "S. Ellis",
                "sys_created_on": "2026-12-10 08:30:00",
                "sys_updated_on": "2026-12-10 08:30:00",
                "hash": "hash-docx-v1",
            },
            {
                "sys_id": att_big_sid,
                "file_name": "Huge_Model.zip",
                "size_bytes": str(sync_mod.MAX_ATTACHMENT_BYTES + 4096),
                "content_type": "application/zip",
                "sys_created_by": "M. Patel",
                "sys_created_on": "2026-12-10 08:35:00",
                "sys_updated_on": "2026-12-10 08:35:00",
                "hash": "hash-big-v1",
            },
            {
                "sys_id": att_exe_sid,
                "file_name": "installer.exe",
                "size_bytes": "1234",
                "content_type": "application/octet-stream",
                "sys_created_by": "M. Patel",
                "sys_created_on": "2026-12-10 08:36:00",
                "sys_updated_on": "2026-12-10 08:36:00",
                "hash": "hash-exe-v1",
            },
            {
                "sys_id": att_pdf_sid,
                "file_name": "Architecture_Brief.pdf",
                "size_bytes": str(len(pdf_bytes)),
                "content_type": "application/pdf",
                "sys_created_by": "J. Chen",
                "sys_created_on": "2026-12-10 08:40:00",
                "sys_updated_on": "2026-12-10 08:40:00",
                "hash": "hash-pdf-v1",
            },
        ]
        self.sn_attachment_bytes[att_docx_sid] = docx_bytes
        self.sn_attachment_bytes[att_pdf_sid] = pdf_bytes

        # Run 1: list + download valid ones; over-cap & blocked type kept as metadata-only without downloading
        conn = sqlite3.connect(self.tmp.name)
        try:
            res1 = sync_mod.sync_demands(
                conn, sn_url=self.sn_url, username="svc_sn", password="pw",
                ca_path=self._cert_file, read_at="2026-12-11T12:00:00Z",
                sync_attachments=True,
            )
        finally:
            conn.close()

        self.assertEqual(res1["attachments_downloaded"], 2)
        self.assertEqual(res1["attachments_metadata_only"], 2)
        self.assertEqual(res1["attachments_removed"], 0)
        self.assertEqual(res1["attachment_note"], "")
        # Verify exact list query & fields
        dm_list_reqs = [qs for _p, _rq, qs in self.att_list_requests if dm_sid in qs["sysparm_query"][0]]
        self.assertEqual(len(dm_list_reqs), 1)
        self.assertEqual(dm_list_reqs[0]["sysparm_query"][0], "table_name=dmn_demand^table_sys_id=" + dm_sid)
        self.assertEqual(dm_list_reqs[0]["sysparm_fields"][0], sync_mod.SN_ATTACHMENT_FIELDS)
        # Only the 2 valid files were downloaded; over-cap and .exe were never fetched
        self.assertEqual(sorted(self.att_file_requests), sorted([att_docx_sid, att_pdf_sid]))

        d1 = self.store.get_demand("DMNDN0001236", user_cn="A. Rivera", can_write=True)
        by_name = {a["file_name"]: a for a in d1["attachments"]}
        self.assertEqual(by_name["PQC_Intake_Draft.docx"]["source"], "servicenow")
        self.assertEqual(by_name["PQC_Intake_Draft.docx"]["sn_sys_id"], att_docx_sid)
        self.assertEqual(by_name["PQC_Intake_Draft.docx"]["sn_hash"], "hash-docx-v1")
        self.assertTrue(by_name["PQC_Intake_Draft.docx"]["has_bytes"])
        self.assertFalse(by_name["Huge_Model.zip"]["has_bytes"])
        self.assertIn("10 MB", by_name["Huge_Model.zip"]["sn_note"])
        self.assertIsNone(self.store.get_attachment_bytes("DMNDN0001236", by_name["Huge_Model.zip"]["id"]))
        self.assertFalse(by_name["installer.exe"]["has_bytes"])
        self.assertIn("not allowed", by_name["installer.exe"]["sn_note"])

        # Run 2: unchanged attachments must NOT be re-downloaded
        self.att_file_requests.clear()
        conn = sqlite3.connect(self.tmp.name)
        try:
            res2 = sync_mod.sync_demands(
                conn, sn_url=self.sn_url, username="svc_sn", password="pw",
                ca_path=self._cert_file, read_at="2026-12-11T12:15:00Z",
                sync_attachments=True,
            )
        finally:
            conn.close()
        self.assertEqual(self.att_file_requests, [])
        self.assertEqual(res2["attachments_downloaded"], 0)
        self.assertEqual(res2["attachments_removed"], 0)

        # Run 3: remove Architecture_Brief.pdf in ServiceNow -> marked removed, row & bytes kept
        self.sn_attachments[dm_sid] = [x for x in self.sn_attachments[dm_sid] if x["sys_id"] != att_pdf_sid]
        conn = sqlite3.connect(self.tmp.name)
        try:
            res3 = sync_mod.sync_demands(
                conn, sn_url=self.sn_url, username="svc_sn", password="pw",
                ca_path=self._cert_file, read_at="2026-12-11T12:30:00Z",
                sync_attachments=True,
            )
        finally:
            conn.close()
        self.assertEqual(res3["attachments_removed"], 1)
        d3 = self.store.get_demand("DMNDN0001236", user_cn="A. Rivera", can_write=True)
        pdf_row = next(a for a in d3["attachments"] if a["file_name"] == "Architecture_Brief.pdf")
        self.assertTrue(pdf_row["sn_removed"])
        self.assertTrue(pdf_row["has_bytes"])
        dl_pdf = self.store.get_attachment_bytes("DMNDN0001236", pdf_row["id"])
        self.assertIsNotNone(dl_pdf)
        self.assertEqual(dl_pdf[2], pdf_bytes)

        # Use as TAP on the synced .docx -> creates new revision via normal TAP upload path
        docx_att = next(a for a in d3["attachments"] if a["file_name"] == "PQC_Intake_Draft.docx")
        code, tap_res = self.store.promote_attachment_to_tap("DMNDN0001236", docx_att["id"], "A. Rivera")
        self.assertEqual(code, 201, tap_res)
        self.assertEqual(tap_res["rev"], 1)
        d_tap = self.store.get_demand("DMNDN0001236", user_cn="A. Rivera", can_write=True)
        self.assertEqual(d_tap["revisions"][0]["uploaded_by"], "A. Rivera")
        self.assertEqual(d_tap["revisions"][0]["note"], "from ServiceNow attachment PQC_Intake_Draft.docx")
        self.assertIn("Synced from ServiceNow attachment.", d_tap["tap"]["summary"])
        # Non-.docx and metadata-only are rejected
        bad_code, _ = self.store.promote_attachment_to_tap("DMNDN0001236", pdf_row["id"], "A. Rivera")
        self.assertEqual(bad_code, 400)

        # Run 4: 403 on attachment API -> one clear note per run, sync continues
        self.att_403 = True
        self.att_list_requests.clear()
        self.sn_records["DMNDN0001234"]["state"]["display_value"] = "Qualified"
        conn = sqlite3.connect(self.tmp.name)
        try:
            res4 = sync_mod.sync_demands(
                conn, sn_url=self.sn_url, username="svc_sn", password="pw",
                ca_path=self._cert_file, read_at="2026-12-11T12:45:00Z",
                sync_attachments=True,
            )
        finally:
            conn.close()
        self.assertEqual(res4["attachment_note"], "the ServiceNow account cannot read sys_attachment")
        self.assertEqual(res4["synced"], 2)
        # Stopped after the first 403 (one clear note per run, did not spam every demand)
        self.assertEqual(len(self.att_list_requests), 1)
        d1234 = self.store.get_demand("DMNDN0001234", user_cn="A. Rivera", can_write=True)
        self.assertEqual(d1234["demand"]["sn_state"], "Qualified")

        # Run 5: sync_attachments=False skips attachment API completely
        self.att_403 = False
        self.att_list_requests.clear()
        conn = sqlite3.connect(self.tmp.name)
        try:
            res5 = sync_mod.sync_demands(
                conn, sn_url=self.sn_url, username="svc_sn", password="pw",
                ca_path=self._cert_file, read_at="2026-12-11T13:00:00Z",
                sync_attachments=False,
            )
        finally:
            conn.close()
        self.assertEqual(self.att_list_requests, [])
        self.assertEqual(res5["attachment_note"], "")

        # Strictly GET-only across the entire test
        self.assertEqual(self.write_attempts, [])
        self.assertTrue(all(m == "GET" for m in self.methods_seen))

    def test_attachment_stream_byte_cap_and_redirect_refusal(self):
        dm_sid = "11223344556677889900aabbccddeeff"
        att_lie_sid = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb1"
        # ServiceNow reports size_bytes=50, but actual file stream is 2048 bytes (> patched 1024-byte cap)
        self.sn_attachments[dm_sid] = [{
            "sys_id": att_lie_sid,
            "file_name": "Misreported.pdf",
            "size_bytes": "50",
            "content_type": "application/pdf",
            "sys_created_by": "S. Ellis",
            "sys_created_on": "2026-12-10 09:00:00",
            "sys_updated_on": "2026-12-10 09:00:00",
            "hash": "hash-lie-1",
        }]
        self.sn_attachment_bytes[att_lie_sid] = b"Z" * 2048

        orig_cap = sync_mod.MAX_ATTACHMENT_BYTES
        sync_mod.MAX_ATTACHMENT_BYTES = 1024
        try:
            conn = sqlite3.connect(self.tmp.name)
            try:
                res = sync_mod.sync_demands(
                    conn, sn_url=self.sn_url, username="svc_sn", password="pw",
                    ca_path=self._cert_file, read_at="2026-12-11T13:15:00Z",
                    sync_attachments=True,
                )
            finally:
                conn.close()
        finally:
            sync_mod.MAX_ATTACHMENT_BYTES = orig_cap

        self.assertEqual(res["attachments_downloaded"], 0)
        self.assertEqual(res["attachments_metadata_only"], 1)
        d = self.store.get_demand("DMNDN0001236", user_cn="A. Rivera", can_write=True)
        att = next(a for a in d["attachments"] if a["file_name"] == "Misreported.pdf")
        self.assertFalse(att["has_bytes"])
        self.assertIn("metadata only", att["sn_note"])

        # Attachment API also refuses HTTP redirects (same opener/rules as table reads)
        self.redirect_to = "https://127.0.0.1:1/steal"
        try:
            opener = sync_mod._make_opener(True, self._cert_file)
            with self.assertRaises(RuntimeError):
                sync_mod._sn_list_attachments(opener, self.sn_url, "dmn_demand", dm_sid, "Basic dGVzdA==", 10)
        finally:
            self.redirect_to = ""

        self.assertEqual(self.write_attempts, [])
        self.assertTrue(all(m == "GET" for m in self.methods_seen))

    def test_sync_does_not_move_stages_and_sn_attachment_labels(self):
        # Round 3: ServiceNow state is stored as-is; sync never alters portal stage or EA sub-step.
        rec_2010 = {
            "number": {"value": "DMNDN0002010", "display_value": "DMNDN0002010"},
            "short_description": {"value": "No stage move import", "display_value": "No stage move import"},
            "description": {"value": "", "display_value": ""},
            "state": {"value": "3", "display_value": "Qualified"},
            "requested_by": {"value": "S. Ellis", "display_value": "S. Ellis"},
            "portfolio": {"value": "Cybersecurity", "display_value": "Cybersecurity"},
            "business_unit": {"value": "SITEA", "display_value": "SITEA"},
            "opened_at": {"value": "2026-12-01", "display_value": "2026-12-01"},
            "due_date": {"value": "2026-12-20", "display_value": "2026-12-20"},
            "assignment_group": {"value": "EA", "display_value": "Enterprise architecture"},
            "sys_id": {"value": "20102010201020102010201020102010", "display_value": "20102010201020102010201020102010"},
            "sys_updated_on": {"value": "2026-12-10 09:00:00", "display_value": "2026-12-10 09:00:00"},
        }
        self.sn_records["DMNDN0002010"] = rec_2010
        self.import_result_rows = [rec_2010]
        tap_sid = "ccccccccccccccccccccccccccccccc1"
        other_sid = "ccccccccccccccccccccccccccccccc2"
        self.sn_attachments["20102010201020102010201020102010"] = [
            {
                "sys_id": tap_sid, "file_name": "DMNDN0002010_TAP_Draft.docx",
                "size_bytes": "12", "content_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "sys_created_by": "S. Ellis", "sys_created_on": "2026-12-10 09:00:00",
                "sys_updated_on": "2026-12-10 09:00:00", "hash": "htap1",
            },
            {
                "sys_id": other_sid, "file_name": "Meeting_Notes.docx",
                "size_bytes": "12", "content_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "sys_created_by": "S. Ellis", "sys_created_on": "2026-12-10 09:00:00",
                "sys_updated_on": "2026-12-10 09:00:00", "hash": "hoth1",
            },
        ]
        self.sn_attachment_bytes[tap_sid] = b"PK\x03\x04tapbytes"
        self.sn_attachment_bytes[other_sid] = b"PK\x03\x04othbytes"

        conn = sqlite3.connect(self.tmp.name)
        try:
            sync_mod.sync_demands(
                conn, sn_url=self.sn_url, username="svc_sn", password="pw",
                ca_path=self._cert_file, read_at="2026-12-11T14:00:00Z",
                import_groups=["Enterprise architecture"], sync_attachments=True,
            )
        finally:
            conn.close()

        d_imp = self.store.get_demand("DMNDN0002010", user_cn="A. Rivera", can_write=True)
        self.assertEqual(d_imp["demand"]["stage"], "Intake")
        self.assertEqual(d_imp["demand"]["ea_step"], "")
        self.assertEqual(d_imp["demand"]["sn_state"], "Qualified")
        self.assertTrue(all(a["label_auto"] and a["label_rule"] for a in d_imp["attachments"]))
        att_labels = {a["file_name"]: a["label"] for a in d_imp["attachments"]}
        self.assertEqual(att_labels["DMNDN0002010_TAP_Draft.docx"], "TAP")
        self.assertEqual(att_labels["Meeting_Notes.docx"], "Other")

        # User sets EA sub-step and portal stage; subsequent SN state transitions must NOT alter either
        self.store.move_ea_step("DMNDN0002010", "TAP drafting", "A. Rivera")
        self.store.move_stage("DMNDN0002010", "TAP drafting", "A. Rivera")

        for next_sn_state, ts in (("Approved", "2026-12-11T14:15:00Z"), ("Completed", "2026-12-11T14:30:00Z"), ("On hold", "2026-12-11T14:45:00Z")):
            self.sn_records["DMNDN0002010"]["state"]["display_value"] = next_sn_state
            conn = sqlite3.connect(self.tmp.name)
            try:
                sync_mod.sync_demands(
                    conn, sn_url=self.sn_url, username="svc_sn", password="pw",
                    ca_path=self._cert_file, read_at=ts, sync_attachments=False,
                )
            finally:
                conn.close()
            det = self.store.get_demand("DMNDN0002010", user_cn="A. Rivera", can_write=True)
            self.assertEqual(det["demand"]["sn_state"], next_sn_state)
            self.assertEqual(det["demand"]["stage"], "TAP drafting")
            self.assertEqual(det["demand"]["ea_step"], "TAP drafting")
            self.assertFalse(any(a["kind"] == "sn_stage" for a in det["activity"]))

        # Sync remains strictly GET-only
        self.assertEqual(self.write_attempts, [])
        self.assertTrue(all(m == "GET" for m in self.methods_seen))

    def test_round3_fix_alter_denied_sa_dem_01(self):
        """1.167.0 r3 fix #5: sync schema step lacking ALTER fails with SA-DEM-01 naming the table and grant."""
        fd, db_path = tempfile.mkstemp(prefix="sn-sync-alter-", suffix=".sqlite")
        os.close(fd)
        self.addCleanup(lambda: os.path.exists(db_path) and os.unlink(db_path))

        # Pre-r3 demands table (missing ea_step)
        conn = sqlite3.connect(db_path)
        try:
            conn.execute(
                "CREATE TABLE demands ("
                "number TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', stage TEXT NOT NULL DEFAULT 'Intake', "
                "priority TEXT NOT NULL DEFAULT 'Medium', ea_lead TEXT NOT NULL DEFAULT '', next_step TEXT NOT NULL DEFAULT '', "
                "next_step_date TEXT NOT NULL DEFAULT '', tags_json TEXT NOT NULL DEFAULT '[]', "
                "stage_history_json TEXT NOT NULL DEFAULT '{}', created_by TEXT NOT NULL DEFAULT '', "
                "created_at TEXT NOT NULL DEFAULT '', updated_by TEXT NOT NULL DEFAULT '', "
                "updated_at TEXT NOT NULL DEFAULT '', version INTEGER NOT NULL DEFAULT 1)"
            )
            conn.commit()
        finally:
            conn.close()

        class _DenyAlterCur(object):
            def __init__(self, real, tbl):
                self._r = real
                self._tbl = tbl
            def execute(self, sql, params=()):
                if str(sql).strip().upper().startswith("ALTER TABLE %s" % self._tbl.upper()):
                    raise RuntimeError(1142, "ALTER command denied to user 'sn_sync'@'192.0.2.9' for table '%s'" % self._tbl)
                return self._r.execute(sql, params)
            def __getattr__(self, name):
                return getattr(self._r, name)

        class _DenyAlterConn(object):
            def __init__(self, real, tbl):
                self.db = real
                self._r = real
                self._tbl = tbl
            def cursor(self):
                return _DenyAlterCur(self._r.cursor(), self._tbl)
            def __getattr__(self, name):
                return getattr(self._r, name)

        raw_conn = sqlite3.connect(db_path)
        try:
            with self.assertRaises(PermissionError) as ctx:
                sync_mod.sync_demands(
                    _DenyAlterConn(raw_conn, "demands"),
                    sn_url=self.sn_url, username="svc_sn", password="pw",
                    ca_path=self._cert_file, read_at="2026-12-11T15:00:00Z",
                    sync_attachments=False,
                )
            self.assertEqual(
                str(ctx.exception),
                "SA-DEM-01: the report DB user needs ALTER on demands - "
                "GRANT ALTER ON site_reports.demands TO 'sn_sync'@'192.0.2.9'; then Site portal - deploy",
            )
        finally:
            raw_conn.close()


if __name__ == "__main__":
    unittest.main()
