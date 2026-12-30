#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""1.167.0: Unit & API tests for demands_store.py and /portal/demands routes/access."""
import base64
from contextlib import closing
import io
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer
from unittest.mock import Mock, patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = os.path.join(ROOT, "roles", "site_portal_stack", "files")
for _p in (FILES, os.path.join(ROOT, "plugins", "filter"), os.path.join(ROOT, "plugins", "module_utils")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import demands_store as ds  # noqa: E402
import site_portal as sp  # noqa: E402
import pymysql  # noqa: E402

DB_WAITS = (2013, 2006, 1205, 1213)
DB_WAIT_MESSAGE = ('SA-DEM-03: the report database did not answer in time - often while '
                   '"ServiceNow - demand sync" is saving. Reload in a minute.')
LEAK_MARKERS = ("portal_rw", "192.0.2.10", "db.corp.example.mil", "SELECT", "Access denied")


def make_docx(paragraphs=None, tables=None, raw_xml=None):
    """Build a minimal valid .docx archive in memory."""
    buf = io.BytesIO()
    if raw_xml is None:
        ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
        parts = []
        for item in (paragraphs or []):
            if isinstance(item, tuple):
                style, text = item
            else:
                style, text = "", item
            esc = (
                str(text)
                .replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
            )
            ppr = '<w:pPr><w:pStyle w:val="%s"/></w:pPr>' % style if style else ""
            parts.append("<w:p>%s<w:r><w:t>%s</w:t></w:r></w:p>" % (ppr, esc))
        for tbl in (tables or []):
            rows_xml = []
            for row in tbl:
                cells_xml = []
                for cell in row:
                    esc = str(cell).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                    cells_xml.append("<w:tc><w:p><w:r><w:t>%s</w:t></w:r></w:p></w:tc>" % esc)
                rows_xml.append("<w:tr>%s</w:tr>" % "".join(cells_xml))
            parts.append("<w:tbl>%s</w:tbl>" % "".join(rows_xml))
        raw_xml = ('<?xml version="1.0" encoding="UTF-8"?>'
                   '<w:document %s><w:body>%s</w:body></w:document>' % (ns, "".join(parts))).encode("utf-8")
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", raw_xml)
    return buf.getvalue()


class FakeAdGroups(object):
    """Minimal AD group stub matching site_ad_groups.Groups.has(bucket, cn)."""

    def __init__(self, membership):
        self._m = membership  # {bucket: set(cns)}

    def has(self, bucket, cn, names=None):
        return cn in self._m.get(bucket, set())


class TestDemandsDocxAndParsing(unittest.TestCase):
    def test_number_parse_from_filename(self):
        self.assertEqual(ds.parse_demand_number_from_filename("DMNDN0001236_PQC_TAP.docx"), "DMNDN0001236")
        self.assertEqual(ds.parse_demand_number_from_filename("dmndn0001235-tap.docx"), "DMNDN0001235")
        self.assertEqual(ds.parse_demand_number_from_filename("DmNdN0001234.docx"), "DMNDN0001234")
        self.assertEqual(ds.parse_demand_number_from_filename("dmndn0001234 draft.docx"), "DMNDN0001234")
        self.assertEqual(ds.parse_demand_number_from_filename("no_number_here.docx"), "")
        self.assertEqual(ds.parse_demand_number_from_filename("DMNDN123_short.docx"), "")
        self.assertEqual(ds.parse_demand_number_from_filename("prefix_DMNDN0001234.docx"), "")

    def test_extract_docx_sections_tables_and_html_safety(self):
        raw = make_docx(
            paragraphs=[
                ("Title", "PQC migration roadmap"),
                "Sequence the transition across SITEA services. <script>alert(1)</script>",
                ("Heading2", "Risks"),
                "Legacy clients may reject updated certificate chains.",
            ],
            tables=[[
                ["Item", "Estimate"],
                ["Discovery", "$20k"],
                ["Pilot", "$45k"],
            ]],
        )
        out = ds.extract_docx(raw)
        self.assertEqual(len(out["sections"]), 2)
        self.assertEqual(out["sections"][0]["heading"], "PQC migration roadmap")
        self.assertIn("<script>alert(1)</script>", out["sections"][0]["blocks"][0]["text"])
        self.assertEqual(out["sections"][1]["heading"], "Risks")
        tbl_blocks = [b for b in out["sections"][1]["blocks"] if b["type"] == "table"]
        self.assertEqual(len(tbl_blocks), 1)
        self.assertEqual(tbl_blocks[0]["rows"][1], ["Discovery", "$20k"])

    def test_extract_docx_rejects_malformed_missing_xxe_zipbomb_and_oversize(self):
        with self.assertRaises(ValueError):
            ds.extract_docx(b"not a zip file")

        # Corrupted zip
        with self.assertRaises(ValueError):
            ds.extract_docx(b"PK\x03\x04corrupted")

        # Missing word/document.xml
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("other.txt", "hello")
        with self.assertRaises(ValueError):
            ds.extract_docx(buf.getvalue())

        # Malformed XML
        with self.assertRaises(ValueError):
            ds.extract_docx(make_docx(raw_xml=b"<w:document><unclosed>"))

        # XXE / DOCTYPE rejected
        xxe = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><w:document/>'
        with self.assertRaises(ValueError):
            ds.extract_docx(make_docx(raw_xml=xxe))

        # Zip bomb (high compression ratio > 100x on >1 MB uncompressed)
        bomb_buf = io.BytesIO()
        with zipfile.ZipFile(bomb_buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("word/document.xml", "<w:document/>")
            zf.writestr("word/padding.txt", "A" * (5 * 1024 * 1024))
        with self.assertRaises(ValueError):
            ds.extract_docx(bomb_buf.getvalue())

        # Size cap (> MAX_TAP_BYTES)
        orig_cap = ds.MAX_TAP_BYTES
        try:
            ds.MAX_TAP_BYTES = 128
            with self.assertRaises(ValueError):
                ds.extract_docx(make_docx(paragraphs=["Hello " * 50]))
        finally:
            ds.MAX_TAP_BYTES = orig_cap

    def test_activity_audit_immutability_static_check(self):
        with open(os.path.join(FILES, "demands_store.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIsNone(re.search(r"\b(UPDATE|DELETE)\s+(?:FROM\s+)?demand_activity\b", src, re.IGNORECASE))

    def test_p1_ad_groups_resolver_includes_demands_roles(self):
        import site_ad_groups as adg
        self.assertIn("demands_read", adg.ROLES)
        self.assertIn("demands_write", adg.ROLES)
        grp = adg.Groups(
            {"demands_read": ["EA-Demands-Read"], "demands_write": ["EA-Demands-Write"]},
            {"url": "ldaps://dc1.corp.example.mil", "user": "bind", "password": "pw", "base": "DC=corp,DC=example,DC=mil"},
            "{edipi}@mil",
            300,
        )
        self.assertEqual(grp.want.get("demands_read"), ["EA-Demands-Read"])
        self.assertEqual(grp.want.get("demands_write"), ["EA-Demands-Write"])

    def test_p1_nginx_demands_upload_body_limits(self):
        from jinja2 import Environment, FileSystemLoader
        env = Environment(loader=FileSystemLoader(os.path.join(FILES, "..", "templates")))
        env.filters["regex_replace"] = lambda value, pattern, repl: re.sub(pattern, repl, value)
        conf = env.get_template("portal-location.conf.j2").render(
            portal_path="/portal/", _portal_resolvers=["192.0.2.1"], _portal_net_name="portal"
        )
        limits = dict(re.findall(r"^location (.+) \{\n(?:(?!^\}).*\n)*?    client_max_body_size (\w+);", conf, re.M))
        dm_locs = {k: v for k, v in limits.items() if "api/demands" in k}
        self.assertTrue(dm_locs, "Expected nginx location for /api/demands upload routes; got %r" % (limits,))
        for loc, lim in dm_locs.items():
            self.assertEqual(lim, "28m", "Expected 28m limit for %s" % loc)
            m = re.match(r'^~\*\s+"(.+)"$', loc)
            self.assertIsNotNone(m, "Expected case-insensitive regex location for demands uploads: %s" % loc)
            pat = re.compile(m.group(1), re.IGNORECASE)
            for route in (
                "/portal/api/demands/tap",
                "/portal/api/demands/DMNDN0001234/tap",
                "/portal/api/demands/dmndn0001234/messages",
                "/portal/api/demands/DMNDN0001234/attachments",
            ):
                self.assertTrue(pat.search(route), "Nginx location did not match %s" % route)
            self.assertIsNone(pat.search("/portal/api/demands"))
            self.assertIsNone(pat.search("/portal/api/demands/DMNDN0001234/stage"))

    def test_p1_docx_stream_decompression_ignores_forged_zip_metadata(self):
        # Craft a valid zip whose word/document.xml decompresses to > cap, then forge file_size in headers to 10 bytes.
        payload = ('<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                   '<w:body><w:p><w:r><w:t>' + ("A" * 200000) + '</w:t></w:r></w:p></w:body></w:document>').encode("utf-8")
        raw_zip = bytearray(make_docx(raw_xml=payload))
        orig_len_le = len(payload).to_bytes(4, "little")
        forged_len_le = (10).to_bytes(4, "little")
        # Patch every occurrence of the real uncompressed size (local header + central directory) to 10
        idx = 0
        patched = 0
        while True:
            pos = raw_zip.find(orig_len_le, idx)
            if pos == -1:
                break
            raw_zip[pos:pos + 4] = forged_len_le
            idx = pos + 4
            patched += 1
        self.assertGreaterEqual(patched, 2)
        orig_cap = ds.MAX_DOCX_MEMBER
        orig_read = zipfile.ZipFile.read
        def _forbid_whole_read(self_zf, *a, **kw):
            raise AssertionError("extract_docx must stream via zf.open() in chunks, not zf.read()")
        try:
            ds.MAX_DOCX_MEMBER = 65536
            zipfile.ZipFile.read = _forbid_whole_read
            with self.assertRaises(ValueError):
                ds.extract_docx(bytes(raw_zip))
        finally:
            zipfile.ZipFile.read = orig_read
            ds.MAX_DOCX_MEMBER = orig_cap

    def test_p2_docx_rejects_doctype_entity_after_prefix_and_utf16(self):
        # 1. DOCTYPE placed after 70 KiB of leading spaces (past old 65536-byte prefix check)
        pad = b" " * 70000
        late_dtd = (b'<?xml version="1.0"?>' + pad +
                    b'<!DOCTYPE foo [<!ENTITY a "1234567890">]>'
                    b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                    b'<w:body><w:p><w:r><w:t>&a;</w:t></w:r></w:p></w:body></w:document>')
        with self.assertRaises(ValueError):
            ds.extract_docx(make_docx(raw_xml=late_dtd))

        # 2. UTF-16 encoded XML with DOCTYPE
        utf16_dtd = (
            '<?xml version="1.0" encoding="UTF-16"?>'
            '<!DOCTYPE foo [<!ENTITY a "boom">]>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body><w:p><w:r><w:t>&a;</w:t></w:r></w:p></w:body></w:document>'
        ).encode("utf-16")
        with self.assertRaises(ValueError):
            ds.extract_docx(make_docx(raw_xml=utf16_dtd))

    def test_p2_ascii_only_digits_in_demand_number(self):
        arabic = "DMNDN\u0660\u0661\u0662\u0663\u0664\u0665\u0666"
        self.assertEqual(ds.normalize_demand_number(arabic), "")
        self.assertEqual(ds.parse_demand_number_from_filename(arabic + "_tap.docx"), "")
        self.assertEqual(ds.normalize_date("\u0662\u0660\u0662\u0666-\u0661\u0662-\u0661\u0661"), "")

    def test_r2_docx_rejects_bzip2_and_lzma_members(self):
        doc_xml = (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            b'<w:body><w:p><w:r><w:t>Hello</w:t></w:r></w:p></w:body></w:document>'
        )
        for method in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", method) as zf:
                zf.writestr("word/document.xml", doc_xml)
            out = ds.extract_docx(buf.getvalue())
            self.assertIn("Hello", out["summary"])
        for method in (zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", method) as zf:
                zf.writestr("word/document.xml", doc_xml)
            with self.assertRaises(ValueError) as ctx:
                ds.extract_docx(buf.getvalue())
            self.assertIn("compression", str(ctx.exception).lower())


class TestDemandsStoreSQLite(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
        self.tmp.close()
        self.store = ds.DemandsStore(lambda: sqlite3.connect(self.tmp.name), default_sn_url="https://sn.corp.example.mil")
        ok, err = self.store.ensure_schema()
        self.assertTrue(ok, err)

    def tearDown(self):
        try:
            os.unlink(self.tmp.name)
        except OSError:
            pass

    def _attachment_migration(self):
        statements = []
        conn = sqlite3.connect(self.tmp.name)
        conn.set_trace_callback(statements.append)
        self.assertEqual(ds.DemandsStore(lambda: conn).ensure_schema(), (True, ""))
        return [s for s in statements if s.startswith(("SELECT id FROM demand_attachments",
                                                     "UPDATE demand_attachments"))]

    def test_lock_no_retired_labels_skips_update(self):
        num = "DMNDN0000001"
        self.store.create_demand(dict(number=num, title="SITEA"), "Writer")
        self.assertEqual(self.store.add_attachment(num, b"data", "one.txt", "Writer")[0], 201)
        self.assertEqual(self._attachment_migration(), [
            "SELECT id FROM demand_attachments WHERE label='Email' LIMIT 1"])

    def test_lock_retired_labels_read_before_keyed_updates(self):
        num = "DMNDN0000001"
        self.store.create_demand(dict(number=num, title="SITEA"), "Writer")
        for name in ("one.txt", "two.txt", "three.txt"):
            self.assertEqual(self.store.add_attachment(num, b"data", name, "Writer")[0], 201)
        with closing(sqlite3.connect(self.tmp.name)) as conn:
            conn.execute("UPDATE demand_attachments SET label='Email' WHERE id IN (1,3)")
            conn.commit()
            sql = self._attachment_migration()
            self.assertEqual(sql[0], "SELECT id FROM demand_attachments WHERE label='Email' LIMIT 1")
            writes = [s for s in sql if s.startswith("UPDATE")]
            self.assertEqual(len(writes), 2)
            for stmt, key in zip(writes, (1, 3)):
                self.assertIn("WHERE id=%d AND label='Email'" % key, stmt)
            rows = conn.execute("SELECT label, label_rule FROM demand_attachments ORDER BY id").fetchall()
            self.assertEqual(rows[::2], [("Other", "Email label retired")] * 2)
            self.assertNotEqual(rows[1][1], "Email label retired")

    def test_lock_mysql_default_keeps_server_setting(self):
        db = Mock()
        store = ds.DemandsStore(lambda: db)
        store._run(lambda conn, cur, sq: cur.execute("SELECT 1"))
        db.cursor.return_value.execute.assert_called_once_with("SELECT 1")

    def test_lock_schema_retry_delay(self):
        for number in DB_WAITS + (1142,):
            with self.subTest(number=number), patch.object(ds.time, "time", return_value=100) as clock:
                store = ds.DemandsStore(self.store._connect)

                def fail():
                    if number in DB_WAITS:
                        clock.return_value += 10  # time spent waiting for the lock
                    raise pymysql.err.OperationalError(number, "Access denied for user 'portal_rw'@'192.0.2.10'")

                with patch.object(store, "_connect", side_effect=fail):
                    ok, msg = store.ensure_schema()
                self.assertFalse(ok)
                expected = DB_WAIT_MESSAGE if number in DB_WAITS else ds.DB_PERM_ERROR
                self.assertEqual(msg, expected)
                for marker in ("portal_rw", "192.0.2.10", "db.corp.example.mil", "Access denied", "SELECT * FROM"):
                    self.assertNotIn(marker, msg)
                clock.return_value += 9 if number in DB_WAITS else 59
                self.assertEqual(store.schema_error, msg)
                clock.return_value += 1
                self.assertEqual(store.schema_error, "")

    def test_f1_classify_db_error_table(self):
        for code in DB_WAITS:
            with self.subTest(wait_mysql=code):
                exc = pymysql.err.OperationalError(code, "db.corp.example.mil")
                self.assertEqual(ds.classify_db_error(exc), ("wait", DB_WAIT_MESSAGE))
                self.assertTrue(ds.is_db_wait_error(exc))
                self.assertEqual(ds.request_error(exc), DB_WAIT_MESSAGE)
            with self.subTest(wait_sqlite=code):
                exc = sqlite3.OperationalError(code, "locked")
                self.assertEqual(ds.classify_db_error(exc), ("wait", DB_WAIT_MESSAGE))
        for exc in (pymysql.err.InterfaceError(0, ""), sqlite3.InterfaceError(0, "")):
            with self.subTest(lost=repr(exc)):
                self.assertEqual(ds.classify_db_error(exc), ("wait", DB_WAIT_MESSAGE))
                self.assertTrue(ds.is_db_wait_error(exc))
        for exc in (KeyError(2013), ValueError(2013), RuntimeError(2013, "driver")):
            with self.subTest(non_db=repr(exc)):
                self.assertEqual(ds.classify_db_error(exc), (None, ""))
                self.assertFalse(ds.is_db_wait_error(exc))
                self.assertNotEqual(ds.request_error(exc), DB_WAIT_MESSAGE)
        for bad_arg in (2013.0, True, False, "2013"):
            with self.subTest(bad_arg=repr(bad_arg)):
                exc = pymysql.err.OperationalError(bad_arg, "portal_rw@192.0.2.10")
                self.assertEqual(ds.classify_db_error(exc), ("database", ds.db_error_message()))
                self.assertFalse(ds.is_db_wait_error(exc))
        e1045 = pymysql.err.OperationalError(1045, "Access denied for user 'portal_rw'@'192.0.2.10'")
        self.assertEqual(ds.classify_db_error(e1045), ("database", ds.db_error_message(1045)))
        self.assertEqual(ds.request_error(e1045), ds.db_error_message(1045))
        e1064 = pymysql.err.ProgrammingError(1064, "You have an error in your SQL syntax near 'SELECT * FROM demands'")
        self.assertEqual(ds.classify_db_error(e1064), ("database", ds.db_error_message(1064)))
        for msg in (ds.request_error(e1045), ds.request_error(e1064)):
            for marker in LEAK_MARKERS:
                self.assertNotIn(marker, msg)

    def test_f3_explain_db_err_no_raw_text(self):
        cases = [
            (pymysql.err.OperationalError(1045, "Access denied for user 'portal_rw'@'192.0.2.10'"), ds.db_error_message(1045)),
            (pymysql.err.OperationalError(2003, "Can't connect to MySQL server on 'db.corp.example.mil'"), ds.db_error_message(2003)),
            (pymysql.err.ProgrammingError(1064, "You have an error in your SQL syntax near 'SELECT * FROM demands'"), ds.db_error_message(1064)),
            (pymysql.err.OperationalError(1142, "CREATE command denied to user 'portal_rw'@'192.0.2.10' for table 'demands'"), ds.DB_PERM_ERROR),
            (pymysql.err.OperationalError(2013, "Lost connection to db.corp.example.mil"), DB_WAIT_MESSAGE),
            (pymysql.err.InterfaceError(0, ""), DB_WAIT_MESSAGE),
            (RuntimeError("Access denied for user 'portal_rw'@'192.0.2.10' SELECT"), ds.db_error_message()),
            (PermissionError("Access denied for user 'portal_rw'@'192.0.2.10'"), ds.db_error_message()),
        ]
        for exc, expected in cases:
            with self.subTest(exc=repr(exc)):
                got = ds._explain_db_err(exc)
                self.assertEqual(got, expected)
                for marker in ("portal_rw", "192.0.2.10", "db.corp.example.mil", "Access denied", "SELECT * FROM"):
                    self.assertNotIn(marker, got)
                store = ds.DemandsStore(Mock(side_effect=exc))
                ok, err = store.ensure_schema()
                self.assertFalse(ok)
                self.assertEqual(err, expected)
                self.assertEqual(store._schema_error, expected)

    def test_f4_ensure_publish_loss_not_swallowed_and_retry_keeps_wait(self):
        executed = []

        class _DeadConn(object):
            def __init__(self):
                self.open = True
                self.lost = False

            def cursor(self):
                return self

            def execute(self, sql, *args):
                executed.append(sql)
                if self.lost:
                    raise pymysql.err.InterfaceError(0, "")
                if "CREATE TABLE IF NOT EXISTS demand_publish (" in sql:
                    self.lost = True
                    self.open = False
                    raise pymysql.err.OperationalError(2013, "Lost connection to db.corp.example.mil")

            def fetchall(self):
                return []

            def rollback(self):
                pass

            def close(self):
                pass

        with patch.object(ds, "_is_sqlite_conn", return_value=False):
            store = ds.DemandsStore(_DeadConn)
            ok, err = store.ensure_schema()
        self.assertFalse(ok)
        self.assertEqual(err, DB_WAIT_MESSAGE)
        self.assertEqual(store._schema_error, DB_WAIT_MESSAGE)
        self.assertEqual(store._schema_retry_delay(), 10)
        pub_idx = next(i for i, sql in enumerate(executed) if "CREATE TABLE IF NOT EXISTS demand_publish (" in sql)
        self.assertEqual(executed[pub_idx + 1:], [], "No statement may run on a dead connection: %r" % executed[pub_idx + 1:])

        # Retry through publish_history preserves SA-DEM-03 instead of PUBLISH_RETRY.
        store2 = ds.DemandsStore(_DeadConn)
        store2._publish_retry = ds.demand_tables(False)[0]
        for exc in (pymysql.err.OperationalError(1205, "lock wait"), pymysql.err.InterfaceError(0, "")):
            with self.subTest(retry_exc=repr(exc)):
                class _RetryCur(object):
                    def execute(self, sql, *args):
                        raise exc

                class _RetryConn(object):
                    open = True
                    def cursor(self):
                        return _RetryCur()
                    def rollback(self):
                        pass
                    def close(self):
                        pass

                with patch.object(ds, "_is_sqlite_conn", return_value=False), \
                        patch.object(store2, "_session_lock_wait"), \
                        patch.object(store2, "_connect", return_value=_RetryConn()):
                    with self.assertRaises(RuntimeError) as caught:
                        store2.publish_history("DMNDN0000001")
                self.assertEqual(str(caught.exception), DB_WAIT_MESSAGE)
                self.assertEqual(ds.classify_db_error(caught.exception.__cause__), ("wait", DB_WAIT_MESSAGE))
                self.assertFalse(store2.publish_error)

    def test_f5_session_lock_wait_refused_continues_and_loss_raises(self):
        for refused in (
            pymysql.err.OperationalError(1193, "Unknown system variable"),
            pymysql.err.OperationalError(1227, "Access denied"),
            pymysql.err.OperationalError(1238, "Variable is read only"),
            pymysql.err.OperationalError(1045, "refused on open conn"),
        ):
            with self.subTest(refused=repr(refused)):
                seen = []

                class _Cur(object):
                    def execute(self, sql, *args):
                        seen.append(sql)
                        if sql.startswith("SET SESSION"):
                            raise refused
                    def close(self):
                        pass

                class _Conn(object):
                    open = True
                    def cursor(self):
                        return _Cur()
                    def rollback(self):
                        pass
                    def close(self):
                        pass

                store = ds.DemandsStore(_Conn, lock_wait=10)
                with patch.object(ds, "_is_sqlite_conn", return_value=False), \
                        self.assertLogs(ds._log, level="WARNING") as cm:
                    out = store._run(lambda conn, cur, sq: (cur.execute("SELECT 1"), "ok")[1])
                self.assertEqual(out, "ok")
                self.assertEqual(seen, ["SET SESSION innodb_lock_wait_timeout = 10", "SELECT 1"])
                self.assertEqual(len(cm.output), 1)

        for lost in (
            pymysql.err.OperationalError(2013, "Lost connection"),
            pymysql.err.OperationalError(2006, "gone away"),
            pymysql.err.InterfaceError(0, ""),
        ):
            with self.subTest(lost=repr(lost)):
                seen = []

                class _CurLost(object):
                    def execute(self, sql, *args):
                        seen.append(sql)
                        raise lost
                    def close(self):
                        pass

                class _ConnLost(object):
                    open = False
                    def cursor(self):
                        return _CurLost()
                    def rollback(self):
                        pass
                    def close(self):
                        pass

                store = ds.DemandsStore(_ConnLost, lock_wait=10)
                with patch.object(ds, "_is_sqlite_conn", return_value=False):
                    with self.assertRaises(type(lost)):
                        store._run(lambda conn, cur, sq: cur.execute("SELECT 1"))
                self.assertEqual(seen, ["SET SESSION innodb_lock_wait_timeout = 10"])

    def test_f6_schema_retry_rechecked_under_lock_two_threads(self):
        both_passed_check = threading.Barrier(2, timeout=2)
        orig_ensure = ds.DemandsStore.ensure_schema
        calls = []

        def slow_fail():
            calls.append(1)
            raise pymysql.err.OperationalError(1205, "Lock wait timeout exceeded")

        store = ds.DemandsStore(slow_fail)
        store._schema_error = DB_WAIT_MESSAGE
        store._schema_tried = time.time() - 20
        results = []

        def racing_ensure(self_store, *args, **kwargs):
            # Both threads have already seen the retry as due before taking _lock.
            both_passed_check.wait()
            return orig_ensure(self_store, *args, **kwargs)

        def reader():
            results.append(store.schema_error)

        with patch.object(ds.DemandsStore, "ensure_schema", racing_ensure):
            t1 = threading.Thread(target=reader)
            t2 = threading.Thread(target=reader)
            t1.start()
            t2.start()
            t1.join(timeout=2)
            t2.join(timeout=2)
        self.assertEqual(results, [DB_WAIT_MESSAGE, DB_WAIT_MESSAGE])
        self.assertEqual(len(calls), 1, "Queued request must recheck retry delay under the lock")

    def test_attachment_text_contract(self):
        num = "DMNDN0000001"
        self.store.create_demand(dict(number=num, title="SITEA"), "Writer")
        for name in ("notes.txt", "plan.md"):
            self.assertEqual(self.store.add_attachment(num, b"First", name, "Writer")[0], 201)

        def files():
            items = self.store.get_demand(num)["attachments"]
            self.store.attachment_text(num, items)
            return items

        def extract(name, raw, note, size):
            return "read", raw.decode(), ""

        self.assertNotIn("text", files()[0])
        self.assertEqual(self.store.cache_attachment_text(extract, 1), 1)
        first, second = files()
        self.assertEqual(first["text"](), "First")
        self.assertEqual(first["text_chars"], 5)
        self.assertNotIn("text", second)
        self.assertEqual(self.store.act_queue(5, require_text=True), ([], 1))
        self.assertEqual(self.store.cache_attachment_text(extract, 1), 1)
        self.assertEqual(self.store.cache_attachment_text(extract, 1), 0)
        self.assertEqual(self.store.act_queue(5, require_text=True), ([num], 0))

        def replace(conn, cur, sq):
            cur.execute(self.store._q("UPDATE demand_attachments SET source='servicenow',sha256=%s,file_bytes=%s "
                                      "WHERE id=%s", sq), ("a"*64, b"Other", first["id"]))
            conn.commit()
        self.store._run(replace)
        self.assertNotIn("text", files()[0])
        self.assertEqual(self.store.cache_attachment_text(extract, 2), 1)
        self.assertEqual(files()[0]["text"](), "Other")
        self.assertEqual(first["text"](), "")
        wrong = dict(id=first["id"], sha256="a"*64)
        self.store.attachment_text("DMNDN0000002", [wrong])
        self.assertNotIn("text", wrong)
        self.assertEqual(self.store.act_input(num, full=True, cached=True)["files"][0][6], "Other")

    def test_mine_cardholder_case(self):
        me = "DOE.JANE.Q.1234567890"
        nums = ["DMNDN000000%d" % i for i in range(1, 5)]
        for n in nums:
            lead = me.lower() if n == nums[0] else "Other"
            self.store.create_demand(dict(number=n, title="Local", ea_lead=lead), "Importer")
        self.store.add_message(nums[1], "Test", me.lower())
        self.store.add_attachment(nums[2], b"test", "note.txt", me.lower())
        self.store.add_message(nums[3], "Test", "doé.jane.q.1234567890")
        doc = self.store.list_demands(user_cn=me, mine=True, open=True)
        self.assertEqual([r["mine_reasons"] for r in doc["demands"]],
                         [["ea_lead"], ["commented"], ["uploaded"]])

    def test_closed_state_case(self):
        n = "DMNDN0000001"
        self.store.create_demand(dict(number=n, title="Local"), "Importer")
        self.store.apply_sn_snapshots([dict(number=n, state="COMPLETED")])
        for stage in ("COMPLETED", "Completed", "completed"):
            for hidden in (True, False):
                doc = self.store.list_demands(sn_state=[stage], open=hidden)
                self.assertEqual(doc["matched"], 0 if hidden else 1)
                self.assertEqual(doc["lanes"], [dict(value=stage, count=1)])

    def test_literal_none_lead(self):
        for i, lead in enumerate(("none", "", "__none__"), 1):
            n = "DMNDN000000%d" % i
            self.store.create_demand(dict(number=n, title="Local", ea_lead=lead), "Importer")
            if not lead:
                self.store.update_demand(n, dict(ea_lead=""), "Importer")
        for i, value in enumerate(("none", "__none__", "__none____none__"), 1):
            doc = self.store.list_demands(ea_lead=[value])
            self.assertEqual([r["number"] for r in doc["demands"]], ["DMNDN000000%d" % i])
            self.assertIn(dict(value=value, count=1), doc["facets"]["ea_lead"])

    def test_hide_closed_includes_rejected(self):
        nums = ["DMNDN0002001", "DMNDN0002002", "DMNDN0002003"]
        for n in nums:
            self.assertEqual(self.store.create_demand(dict(number=n, title="Local"), "Importer")[0], 201)
        self.store.apply_sn_snapshots([dict(number=n, state=st) for n, st in zip(nums, ["Approved", "Rejected", "rejected "])])
        self.assertEqual([r["number"] for r in self.store.list_demands(open=True)["demands"]], nums[:1])
        self.assertEqual([r["number"] for r in self.store.list_demands()["demands"]], nums)

    def test_search_contract(self):
        # Also exercised unchanged against MySQL by run_demands_search_mysql_test.sh.
        me = "DOE.JANE.Q.1234567890"
        nums = ["DMNDN%07d" % n for n in range(1342, 1350)]
        states = ["Screening", "Qualified", "Screening", "Submitted", "Draft", "Approved",
                  "Completed", "Canceled"]
        snapshots = []
        for i, n in enumerate(nums):
            code, _ = self.store.create_demand(dict(
                number=n, title="Local", ea_lead=me if i == 0 else "Other",
                stage="TAP drafting" if i == 1 else "First look"), "Importer")
            self.assertEqual(code, 201)
            snapshots.append(dict(number=n, state=states[i], portfolio="Cloud" if i < 6 else "",
                                  business_unit="Edge", requested_by="JANE doe" if i in (0, 1) else "Alex",
                                  short_description="Phase %d" % [2, 10, 2, 1, 10, 2, 3, 5][i],
                                  due_date="2027-01-0%d" % (8 - i)))
        self.store.apply_sn_snapshots(snapshots)
        for i in [0, 2]:
            self.assertEqual(self.store.add_message(nums[i], "Test", me)[0], 201)
        for i in [0, 3]:
            self.assertEqual(self.store.add_attachment(nums[i], b"test", "note.txt", me)[0], 201)

        def seed(conn, cur, sq):
            cur.execute(self.store._q("UPDATE demands SET ea_lead='', updated_at=%s WHERE number=%s", sq),
                        ("2000-01-01T00:00:00Z", nums[4]))
            conn.commit()
        self.store._run(seed)

        def get(**opts):
            return self.store.list_demands(user_cn=me, **opts)

        def numbers(**opts):
            return [r["number"] for r in get(**opts)["demands"]]

        doc = get(limit=1)
        self.assertEqual(doc["glance"], dict(matched=8, first_look=2, drafting=1))
        self.assertEqual(doc["quick_counts"], dict(all=8, mine=4, first_look=2, stale=1))
        self.assertEqual(doc["mine_count"], 4)
        self.assertEqual(doc["me_names"], ["Jane Doe"])
        self.assertEqual([r["mine_reasons"] for r in get(mine=True)["demands"]], [
            ["ea_lead", "requested_by", "commented", "uploaded"], ["requested_by"], ["commented"], ["uploaded"]])
        self.assertEqual(self.store.list_demands(user_cn="Importer", mine=True)["matched"], 0)
        self.assertEqual(numbers(q="342"), nums[:1])
        self.assertEqual(numbers(q="dmndn134"), nums)
        self.assertEqual(numbers(q="pHaSe 10"), [nums[1], nums[4]])
        self.assertEqual(numbers(q="eDGe"), nums[6:])
        self.assertEqual(numbers(q="jane"), nums[:2])
        self.assertEqual(get(q="1342")["exact_number"], nums[0])
        self.assertEqual(get(q=nums[-1].lower(), open=True)["exact_number"], nums[-1])
        self.assertEqual(numbers(preset="first_look"), [nums[0], nums[2]])
        self.assertEqual(numbers(preset="first_look", stage_view="both"), nums[:1] + nums[2:])
        self.assertEqual(numbers(preset="first_look", stage_view="servicenow_only",
                                 sn_ea_states=["Qualified", "Approved"]), nums[1:2])
        self.assertEqual(numbers(preset="stale"), nums[4:5])
        self.assertEqual(numbers(open=True), nums[:6])
        self.assertEqual(numbers(ea_lead=["__none__"]), nums[4:5])
        self.assertEqual(numbers(ea_lead=["__none__", me]), [nums[0], nums[4]])
        self.assertEqual(numbers(portfolio=["Cloud", "Edge"], requested_by=["Alex"],
                                 sn_state=["Draft", "Canceled"]), [nums[4], nums[7]])
        self.assertEqual(numbers(requested_by=["Alex", "JANE doe"]), nums)
        doc = get(portfolio=["Cloud"], requested_by=["Alex"], open=True, preset="stale")
        self.assertEqual(doc["quick_counts"], dict(all=4, mine=2, first_look=1, stale=1))
        self.assertEqual(doc["matched"], 1)
        doc = get(portfolio=["Cloud"], requested_by=["Alex"])
        facets = {k: {v["value"]: v["count"] for v in vs} for k, vs in doc["facets"].items()}
        self.assertEqual(facets["portfolio"], {"Cloud": 4, "Edge": 2})
        self.assertEqual(facets["requested_by"], {"Alex": 4, "JANE doe": 2})
        self.assertEqual(facets["ea_lead"], {"Other": 3, "__none__": 1})
        self.assertEqual(facets["sn_state"], dict(Screening=1, Submitted=1, Draft=1, Approved=1))
        doc = get(open=True, sn_state=["Canceled"])
        self.assertEqual(doc["matched"], 0)
        self.assertIn(dict(value="Canceled", count=0), doc["facets"]["sn_state"])
        self.assertIn(dict(value="Canceled", count=1), doc["lanes"])
        self.assertEqual(numbers(sort="due_date"), nums[::-1])
        self.assertEqual(numbers(sort="stage")[0], nums[4])
        self.assertEqual(numbers(sort="portfolio", dir="desc")[:2], nums[6:])
        self.assertEqual(numbers(sort="ea_lead")[0], nums[4])
        for direction, order in [("desc", [1, 4, 0, 2, 5, 3]), ("asc", [3, 0, 2, 5, 1, 4])]:
            after, seen = "", []
            for page in range(3):
                doc = get(sort="title", dir=direction, portfolio=["Cloud"], limit=2, after=after)
                seen.extend(r["number"] for r in doc["demands"])
                self.assertEqual(doc["matched"], 6)
                self.assertEqual(doc["has_more"], page < 2)
                after = doc["next_after"]
            self.assertEqual(seen, [nums[i] for i in order])
            self.assertFalse(after)

        with self.assertRaises(ValueError):
            get(sort="title", after="invalid!")
        with self.assertRaises(ValueError):
            get(sort="stage", after=get(sort="title", limit=1)["next_after"])
        self.assertEqual(numbers(sort="number", dir="desc", after=nums[2]), [nums[1], nums[0]])
        self.assertEqual(get(q="DMNDN0009999")["exact_number"], "")
        for field in ("q", "portfolio", "requested_by", "sn_state", "ea_lead"):
            self.assertEqual(get(**{field: "%' OR 1=1 --"})["matched"], 0)

    def test_search_beyond_default_page(self):
        with closing(sqlite3.connect(self.tmp.name)) as conn, conn:
            conn.executemany(
                "INSERT INTO demands (number, title, tags_json, stage_history_json) VALUES (?, ?, '[]', '{}')",
                [("DMNDN%07d" % i, "Late match" if i == 205 else "Other") for i in range(1, 206)])
        first = self.store.list_demands(stage_view="both")
        self.assertEqual(len(first["demands"]), 200)
        self.assertEqual(first["glance"]["first_look"], 205)
        match = self.store.list_demands(q="late MATCH")
        self.assertEqual([r["number"] for r in match["demands"]], ["DMNDN0000205"])

    def test_numbered_pages_and_board(self):
        nums = ["DMNDN%07d" % i for i in range(1, 84)]
        with closing(sqlite3.connect(self.tmp.name)) as conn, conn:
            conn.executemany(
                "INSERT INTO demands (number, title, stage, tags_json, stage_history_json) VALUES (?, ?, ?, '[]', '{}')",
                [(num, "Batch %d" % (i % 3), "Intake" if i < 53 else "First look") for i, num in enumerate(nums)])
        get = self.store.list_demands
        self.assertEqual(get(page=1)["size"], 25)
        self.assertEqual(get(size=0)["size"], 10)
        self.assertEqual(get(size=999)["size"], 100)
        self.assertEqual(get(page=-1)["page"], 1)
        self.assertEqual(get(page=30, q="missing")["page"], 1)
        opts = dict(q="batch", local_stage="Intake", stage_view="both", sort="title", dir="desc")
        expected = nums[2:53:3] + nums[1:53:3] + nums[:53:3]
        for n in (1, 2, 3, 999):
            doc = get(page=n, **opts)
            self.assertEqual((doc["page"], doc["matched"]), (min(n, 3), 53))
            start = (min(n, 3) - 1) * 25
            self.assertEqual([r["number"] for r in doc["demands"]], expected[start:start + 25])
        board = get(board=True, stage_view="both", dir="desc")
        self.assertEqual(board["lane_counts"], {0: 53, 1: 30})
        self.assertEqual([r["number"] for r in board["demands"]], nums[82:57:-1] + nums[52:27:-1])
        self.assertEqual(len(get(board=True)["demands"]), 25)  # Other ServiceNow states

    def test_upload_revisions_and_stage_tracking(self):
        doc1 = make_docx(paragraphs=[("Heading1", "Overview"), "Initial intake text."])
        doc2 = make_docx(paragraphs=[("Heading1", "Overview"), "Revised pilot scope."])

        # Missing number in filename -> needs_number
        code, res = self.store.upload_tap(doc1, "unnamed_tap.docx", "A. Rivera")
        self.assertEqual(code, 400)
        self.assertTrue(res.get("needs_number"))

        # Upload with number creates demand + rev 1
        code, res = self.store.upload_tap(doc1, "dmndn0001236_pqc_tap.docx", "A. Rivera", note="Initial draft")
        self.assertEqual(code, 201)
        self.assertTrue(res["created"])
        self.assertEqual(res["number"], "DMNDN0001236")
        self.assertEqual(res["rev"], 1)

        # Second upload creates rev 2
        code, res2 = self.store.upload_tap(doc2, "DMNDN0001236_PQC_v2.docx", "J. Chen", note="Scope updated")
        self.assertEqual(code, 201)
        self.assertFalse(res2["created"])
        self.assertEqual(res2["rev"], 2)

        # Mismatched explicit number vs filename rejected
        code, _ = self.store.upload_tap(doc2, "DMNDN0001236_v3.docx", "J. Chen", demand_number="DMNDN0001299")
        self.assertEqual(code, 400)

        # Download original bytes
        fname, raw_out = self.store.get_tap_revision_bytes("DMNDN0001236", 1)
        self.assertEqual(fname, "dmndn0001236_pqc_tap.docx")
        self.assertEqual(raw_out, doc1)

        # Stage move records routing history + activity
        code, mres = self.store.move_stage("DMNDN0001236", "TAP drafting", "A. Rivera")
        self.assertEqual(code, 200)
        self.assertEqual(mres["stage"], "TAP drafting")
        detail = self.store.get_demand("DMNDN0001236", user_cn="A. Rivera", can_write=True)
        self.assertIn("TAP drafting", detail["demand"]["stage_history"])
        self.assertEqual(detail["demand"]["stage_history"]["TAP drafting"]["by"], "A. Rivera")
        self.assertEqual(len(detail["revisions"]), 2)
        self.assertEqual(detail["revisions"][0]["rev"], 2)

    def test_messages_mentions_edit_unread_decisions_and_attachments(self):
        self.store.create_demand({"number": "DMNDN0001240", "title": "Edge telemetry", "ea_lead": "A. Rivera"}, "A. Rivera")

        # Post message with @mention and attachment
        att_payload = {
            "filename": "scope.txt",
            "content_type": "text/plain",
            "data_b64": base64.b64encode(b"SITEA scope notes").decode("ascii"),
        }
        code, m1 = self.store.add_message("DMNDN0001240", "Ready for review @A. Rivera", "J. Chen", attachment=att_payload)
        self.assertEqual(code, 201)
        self.assertIn("A. Rivera", m1["mentions"])
        self.assertIsNotNone(m1["attachment"])
        self.assertTrue(m1["attachment"]["label_auto"])
        self.assertEqual(m1["attachment"]["label"], "Other")

        # Unread per user: A. Rivera sees unread + unread_mention, J. Chen sees 0
        lst_a = self.store.list_demands(user_cn="A. Rivera", can_write=True)["demands"][0]
        lst_j = self.store.list_demands(user_cn="J. Chen", can_write=True)["demands"][0]
        self.assertEqual(lst_a["unread_count"], 1)
        self.assertFalse(lst_a["unread_mention"])   # gate5 cut: no @ badge in the register
        self.assertEqual(lst_j["unread_count"], 0)

        # Mark read for A. Rivera
        code, _ = self.store.mark_read("DMNDN0001240", "A. Rivera")
        self.assertEqual(code, 200)
        lst_a2 = self.store.list_demands(user_cn="A. Rivera", can_write=True)["demands"][0]
        self.assertEqual(lst_a2["unread_count"], 0)
        self.assertFalse(lst_a2["unread_mention"])

        # Reply + edit own message + forbid editing other's message
        code, m2 = self.store.add_message("DMNDN0001240", "Agreed on pilot.", "A. Rivera", parent_id=m1["id"])
        self.assertEqual(code, 201)
        code, _ = self.store.edit_message("DMNDN0001240", m2["id"], "Hijack attempt", "J. Chen")
        self.assertEqual(code, 403)
        code, ed = self.store.edit_message("DMNDN0001240", m2["id"], "Agreed on two-service pilot.", "A. Rivera")
        self.assertEqual(code, 200)
        self.assertTrue(ed["edited_at"])

        # Record decision from message (and block duplicate)
        code, dec = self.store.add_decision("DMNDN0001240", "", "A. Rivera", source_message_id=m2["id"])
        self.assertEqual(code, 201)
        self.assertEqual(dec["body"], "Agreed on two-service pilot.")
        code, _ = self.store.add_decision("DMNDN0001240", "", "A. Rivera", source_message_id=m2["id"])
        self.assertEqual(code, 409)

        # Attachment validation: disallowed extension and size caps
        code, _ = self.store.add_attachment("DMNDN0001240", b"MZ...", "bad.exe", "A. Rivera")
        self.assertEqual(code, 400)
        orig_file_cap = ds.MAX_ATTACHMENT_BYTES
        orig_demand_cap = ds.MAX_DEMAND_ATTACHMENTS_BYTES
        try:
            ds.MAX_ATTACHMENT_BYTES = 10
            code, _ = self.store.add_attachment("DMNDN0001240", b"01234567890", "big.txt", "A. Rivera")
            self.assertEqual(code, 400)
            ds.MAX_ATTACHMENT_BYTES = 100
            ds.MAX_DEMAND_ATTACHMENTS_BYTES = 20
            code, _ = self.store.add_attachment("DMNDN0001240", b"01234567890", "over_demand.txt", "A. Rivera")
            self.assertEqual(code, 400)
        finally:
            ds.MAX_ATTACHMENT_BYTES = orig_file_cap
            ds.MAX_DEMAND_ATTACHMENTS_BYTES = orig_demand_cap

    def test_p2_concurrent_attachment_uploads_enforce_quota(self):
        self.store.create_demand({"number": "DMNDN0001250", "title": "Quota race"}, "A. Rivera")
        orig_file = ds.MAX_ATTACHMENT_BYTES
        orig_total = ds.MAX_DEMAND_ATTACHMENTS_BYTES
        orig_validate = self.store._validate_attachment
        barrier = threading.Barrier(2, timeout=2.0)

        def slow_validate(cur, is_sq, num, raw_bytes, filename):
            res = orig_validate(cur, is_sq, num, raw_bytes, filename)
            try:
                barrier.wait()
            except threading.BrokenBarrierError:
                pass
            return res

        try:
            ds.MAX_ATTACHMENT_BYTES = 100
            ds.MAX_DEMAND_ATTACHMENTS_BYTES = 100
            self.store._validate_attachment = slow_validate
            results = []

            def worker(idx):
                code, out = self.store.add_attachment("DMNDN0001250", b"X" * 60, "part%d.txt" % idx, "A. Rivera")
                results.append((code, out))

            t1 = threading.Thread(target=worker, args=(1,))
            t2 = threading.Thread(target=worker, args=(2,))
            t1.start()
            t2.start()
            t1.join(5)
            t2.join(5)
            codes = sorted(r[0] for r in results)
            self.assertEqual(codes, [201, 400], "Expected one upload to succeed and one to fail quota: %r" % (results,))
        finally:
            self.store._validate_attachment = orig_validate
            ds.MAX_ATTACHMENT_BYTES = orig_file
            ds.MAX_DEMAND_ATTACHMENTS_BYTES = orig_total

    def test_p2_concurrent_demand_edit_does_not_clobber_other_fields_and_409_version(self):
        self.store.create_demand({"number": "DMNDN0001251", "title": "Edit race", "ea_lead": "A. Rivera"}, "A. Rivera")
        detail0 = self.store.get_demand("DMNDN0001251", user_cn="A. Rivera", can_write=True)
        old_updated_at = detail0["demand"]["updated_at"]

        # Verify partial UPDATE SQL only touches changed columns (does not rewrite stage when only ea_lead changes)
        sql_seen = []
        orig_connect = self.store._connect

        class _TraceCur(object):
            def __init__(self, real):
                self._r = real
            def execute(self, sql, params=()):
                sql_seen.append(sql)
                return self._r.execute(sql, params)
            def __getattr__(self, name):
                return getattr(self._r, name)

        class _TraceConn(object):
            def __init__(self, real):
                self._r = real
                self.db = real
            def cursor(self):
                return _TraceCur(self._r.cursor())
            def __getattr__(self, name):
                return getattr(self._r, name)

        self.store._connect = lambda: _TraceConn(orig_connect())
        try:
            code, res = self.store.update_demand("DMNDN0001251", {"ea_lead": "J. Chen"}, "J. Chen")
            self.assertEqual(code, 200, res)
        finally:
            self.store._connect = orig_connect

        updates = [s for s in sql_seen if s.strip().upper().startswith("UPDATE DEMANDS SET")]
        self.assertEqual(len(updates), 1)
        self.assertIn("ea_lead", updates[0])
        self.assertNotIn("stage=", updates[0].replace(" ", ""))

        # Optimistic version check: stale expected_updated_at -> 409 "changed by ..."
        code, res = self.store.update_demand(
            "DMNDN0001251",
            {"next_step": "New step", "expected_updated_at": "1999-01-01T00:00:00Z"},
            "A. Rivera",
        )
        self.assertEqual(code, 409, res)
        self.assertIn("changed by", res.get("error", "").lower())
        self.assertTrue(old_updated_at)

    def test_p2_concurrent_tap_uploads_allocate_distinct_revisions(self):
        self.store.create_demand({"number": "DMNDN0001252", "title": "TAP race"}, "A. Rivera")
        doc1 = make_docx(paragraphs=["Rev A"])
        doc2 = make_docx(paragraphs=["Rev B"])
        results = []
        errors = []
        barrier = threading.Barrier(2, timeout=3.0)

        def worker(doc, fname):
            try:
                barrier.wait()
                code, out = self.store.upload_tap(doc, fname, "A. Rivera")
                results.append((code, out))
            except Exception as exc:  # pylint: disable=broad-except
                errors.append(exc)

        t1 = threading.Thread(target=worker, args=(doc1, "DMNDN0001252_a.docx"))
        t2 = threading.Thread(target=worker, args=(doc2, "DMNDN0001252_b.docx"))
        t1.start()
        t2.start()
        t1.join(5)
        t2.join(5)
        self.assertEqual(errors, [], "Unexpected error during concurrent TAP upload: %r" % (errors,))
        self.assertEqual(sorted(r[0] for r in results), [201, 201], results)
        self.assertEqual(sorted(r[1]["rev"] for r in results), [1, 2], results)

    def test_p2_register_list_does_not_load_extracted_json(self):
        doc1 = make_docx(paragraphs=[("Heading1", "Overview"), "Long body text " * 20])
        code, _ = self.store.upload_tap(doc1, "DMNDN0001253_v1.docx", "A. Rivera", note="Initial")
        self.assertEqual(code, 201)
        code, _ = self.store.upload_tap(doc1, "DMNDN0001253_v2.docx", "A. Rivera", note="Revised")
        self.assertEqual(code, 201)

        sql_seen = []
        orig_connect = self.store._connect

        class _TraceCur(object):
            def __init__(self, real):
                self._r = real
            def execute(self, sql, params=()):
                sql_seen.append(sql)
                return self._r.execute(sql, params)
            def __getattr__(self, name):
                return getattr(self._r, name)

        class _TraceConn(object):
            def __init__(self, real):
                self._r = real
                self.db = real
            def cursor(self):
                return _TraceCur(self._r.cursor())
            def __getattr__(self, name):
                return getattr(self._r, name)

        self.store._connect = lambda: _TraceConn(orig_connect())
        try:
            doc = self.store.list_demands(user_cn="A. Rivera", can_write=True)
        finally:
            self.store._connect = orig_connect

        for q in sql_seen:
            self.assertNotIn("extracted_json", q.lower(), "Register list must not fetch extracted_json: %s" % q)
            self.assertNotIn("docx_bytes", q.lower(), "Register list must not fetch docx_bytes: %s" % q)
        item = [d for d in doc["demands"] if d["number"] == "DMNDN0001253"][0]
        self.assertEqual(item["tap_rev"], 2)


class TestDemandsHttpAndAccess(unittest.TestCase):
    def _make_handler(self, env_extra, group_map=None):
        tmp_dir = tempfile.mkdtemp(prefix="dm-http-")
        db_path = os.path.join(tmp_dir, "demands.sqlite")
        act_file = os.path.join(tmp_dir, "actions.json")
        with open(act_file, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
        store = ds.DemandsStore(lambda: sqlite3.connect(db_path), default_sn_url="https://sn.corp.example.mil")
        store.ensure_schema()

        env = {
            "PORTAL_LISTEN": "127.0.0.1:0",
            "PORTAL_DATA": tmp_dir,
            "PORTAL_REPORTS": tmp_dir,
            "PORTAL_ACTIONS": act_file,
            "PORTAL_AAP_URL": "http://127.0.0.1:9",
            "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_SITE": "SITEA",
            "PORTAL_PATH": "/portal/",
            "PORTAL_ADMINS": json.dumps(["AdminUser"]),
            "PORTAL_DEMANDS": "1",
            "PORTAL_NETAPP": "0",
            "PORTAL_AD": "0",
            "PORTAL_WALL": "0",
            "PORTAL_OPERATIONS": "0",
        }
        env.update(env_extra)
        cfg = sp.Config(env)
        if group_map is not None:
            cfg.ad_groups = FakeAdGroups(group_map)
        portal = sp.Portal(cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
        handler = sp.make_handler(cfg, portal, os.path.join(FILES, "static"), demands_db=store)
        return handler, portal, store, tmp_dir

    def _start_server(self, env_extra, group_map=None):
        handler, portal, store, tmp_dir = self._make_handler(env_extra, group_map)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        return srv, portal, store, tmp_dir

    def test_error_after_the_live_answer_started_is_not_answered_twice(self):
        import io
        handler, portal, store, tmp = self._make_handler({})
        self.addCleanup(shutil.rmtree, tmp)
        for started in (False, True):
            with self.subTest(started=started):
                req = object.__new__(handler)
                req.client_address = ("127.0.0.1", 0)
                req.request_version, req.requestline, req.command, req.path = "HTTP/1.1", "POST / HTTP/1.1", "POST", "/"
                req.headers, req.wfile = {}, io.BytesIO()
                if started:
                    req._event_stream()("status", dict(text="reading"))
                with self.assertLogs(level="WARNING"):
                    req._demands_error(RuntimeError("private-detail"), where="POST")
                out = req.wfile.getvalue().decode()
                self.assertEqual(out.count("HTTP/1."), 1, out[:300])
                self.assertEqual(out.startswith("HTTP/1.0 200") or out.startswith("HTTP/1.1 200"), started)
                self.assertNotIn("private-detail", out)

    def test_lock_mysql_portal_setting_first_on_every_connection(self):
        _, portal, store, tmp = self._make_handler({})
        self.addCleanup(shutil.rmtree, tmp)
        portal.cfg.report_db = {"host": "db.corp.example.mil", "user": "portal_rw"}
        with patch.object(sp.site_report_db, "connect", side_effect=lambda args: (store._connect(), False)):
            sp.make_handler(portal.cfg, portal, os.path.join(FILES, "static"))
        self.assertFalse(portal.demands_db.schema_error)
        for _ in range(2):
            db = Mock()
            with patch.object(sp.site_report_db, "connect", return_value=(db, False)) as connect:
                portal.demands_db._run(lambda conn, cur, sq: cur.execute("SELECT 1"))
            read_timeout = connect.call_args.args[0]["read_timeout"]
            self.assertLess(sp.DEMANDS_LOCK_WAIT, read_timeout)
            self.assertEqual(sp.DEMANDS_LOCK_WAIT, read_timeout - 5)
            self.assertEqual([c.args[0] for c in db.cursor.return_value.execute.call_args_list],
                             ["SET SESSION innodb_lock_wait_timeout = %d" % sp.DEMANDS_LOCK_WAIT, "SELECT 1"])

    def test_lock_page_and_api_errors(self):
        import html
        handler, portal, store, tmp = self._make_handler({"PORTAL_DEMANDS_SN_PUBLISH": "1"})
        self.addCleanup(shutil.rmtree, tmp)
        num = "DMNDN0000001"
        detail = "/" + num
        self.assertEqual(store.create_demand(dict(number=num, title="SITEA"), "Writer")[0], 201)

        def request(method, path, raw=b'{"data_b64":"QQ=="}'):
            req = object.__new__(handler)
            req.path = path
            req.client_address = ("127.0.0.1", 0)
            req.headers = {"X-SSL-Client-Verify": "SUCCESS", "X-SSL-Client-S-DN": "CN=AdminUser",
                           "Host": "localhost", "Origin": "https://localhost",
                           "X-Portal-Token": portal.token("AdminUser"), "Content-Type": "application/json",
                           "Content-Length": str(len(raw))}
            req.rfile = io.BytesIO(raw)
            req._send = lambda code, body, *a, **kw: (code, body)
            return req.do_POST() if method == "POST" else req.do_GET()

        doc = make_docx(paragraphs=["SITEA"])
        raw = json.dumps({"filename": "tap.docx", "data_b64": base64.b64encode(doc).decode()}).encode()
        db = Mock()
        execute = db.cursor.return_value.execute
        execute.side_effect = pymysql.err.OperationalError(1205, "Lock wait timeout exceeded; try restarting transaction")
        with patch.object(store, "_connect", return_value=db) as connect, self.assertLogs(sp.__name__, "WARNING") as logs:
            status, data = request("POST", "/api/demands" + detail + "/tap", raw)
        connect.assert_called_once_with()
        execute.assert_called_once()
        self.assertIn("FOR UPDATE", execute.call_args.args[0])
        self.assertEqual((status, data), (503, {"error": DB_WAIT_MESSAGE}))
        self.assertIn(repr(execute.side_effect), logs.output[0])

        gets = [("", "list_demands"), ("?act_status=" + num, "act_states"),
                (detail + "/revisions/1/download", "get_tap_revision_bytes"),
                (detail + "/attachments/1/download", "get_attachment_bytes"),
                (detail, "get_demand"), (detail + "/publish", "get_demand"),
                (detail + "/publish/preview", "get_demand")]
        posts = [("", "create_demand"), ("/tap", "upload_tap"), (detail, "update_demand")]
        posts += [(detail + "/" + suffix, name) for suffix, name in (
            ("read", "mark_read"), ("stage", "move_stage"), ("ea-step", "move_ea_step"),
            ("tap", "upload_tap"), ("messages", "add_message"), ("messages/1/edit", "edit_message"),
            ("decisions", "add_decision"), ("attachments", "add_attachment"),
            ("attachments/1/label", "update_attachment_label"), ("attachments/1/use-as-tap", "promote_attachment_to_tap"),
            ("act-decide", "decide_review"), ("publish", "get_demand"))]
        for number in DB_WAITS + (1045, 1142):
            exc_msg = "Access denied for user 'portal_rw'@'192.0.2.10' on db.corp.example.mil SELECT"
            expected = DB_WAIT_MESSAGE if number in DB_WAITS else ds.db_error_message(number)
            for method, routes in (("GET", gets), ("POST", posts)):
                for suffix, name in routes:
                    with self.subTest(number=number, method=method, route=suffix), \
                            patch.object(store, name, side_effect=pymysql.err.OperationalError(number, exc_msg)):
                        status, data = request(method, "/api/demands" + suffix)
                        self.assertEqual((status, data), (503, {"error": expected}))
                        for marker in LEAK_MARKERS:
                            self.assertNotIn(marker, str(data))
            for suffix in ("", "/publish", "/publish/preview"):
                with self.subTest(number=number, history=suffix), \
                        patch.object(store, "publish_history", side_effect=pymysql.err.OperationalError(number, exc_msg)):
                    status, data = request("GET", "/api/demands" + detail + suffix)
                    self.assertEqual((status, data), (503, {"error": expected}))
                    for marker in LEAK_MARKERS:
                        self.assertNotIn(marker, str(data))
            if number in DB_WAITS:
                for suffix in ("", "/publish", "/publish/preview"):
                    with self.subTest(number=number, inner_history=suffix), \
                            patch.object(store, "_publish_history", side_effect=pymysql.err.OperationalError(number, exc_msg)):
                        status, data = request("GET", "/api/demands" + detail + suffix)
                        if suffix:
                            self.assertEqual((status, data), (503, {"error": DB_WAIT_MESSAGE}))
                        else:
                            self.assertEqual((status, data["publish"]["error"]), (200, DB_WAIT_MESSAGE))
            for suffix, name in (("act-review", "start"), ("act-review/stop", "stop")):
                with self.subTest(number=number, review=suffix), \
                        patch.object(portal.reviews, name, side_effect=pymysql.err.OperationalError(number, exc_msg)):
                    status, data = request("POST", "/api/demands" + detail + "/" + suffix)
                    self.assertEqual((status, data), (503, {"error": expected}))
                    for marker in LEAK_MARKERS:
                        self.assertNotIn(marker, str(data))
            if number in DB_WAITS:
                store._schema_ok = False
                with patch.object(store, "_connect", side_effect=pymysql.err.OperationalError(number, exc_msg)):
                    store.ensure_schema()
                for method, path in (("GET", "/demands"), ("GET", "/api/demands"), ("POST", "/api/demands")):
                    with self.subTest(number=number, method=method, schema=path):
                        status, data = request(method, path)
                        self.assertNotIn("(%d," % number, str(data))
                        for marker in LEAK_MARKERS:
                            self.assertNotIn(marker, str(data))
                        if path == "/demands":
                            self.assertEqual(status, 200)
                            self.assertIn(DB_WAIT_MESSAGE, html.unescape(data))
                        else:
                            self.assertEqual((status, data), (503, {"error": DB_WAIT_MESSAGE}))
                self.assertEqual(store.ensure_schema(), (True, ""))
        # Audit log must never contain raw DB driver text from any failed request above.
        if portal.log.path and os.path.exists(portal.log.path):
            audit_text = open(portal.log.path, encoding="utf-8").read()
            for marker in LEAK_MARKERS:
                self.assertNotIn(marker, audit_text)
        # Non-DB KeyError(2013) on POST returns clean HTTP 500 without SA-DEM-03 or dropped socket.
        with patch.object(store, "create_demand", side_effect=KeyError(2013)):
            status, data = request("POST", "/api/demands")
            self.assertEqual(status, 500)
            self.assertNotIn("SA-DEM-03", str(data))
            self.assertNotIn("2013", str(data))
        # Review detail path (ready_review / review_outdated) runs inside the protected block.
        fake_doc = {
            "demand": {"number": num, "stage": "Intake", "ea_step": "", "sn_state": "Draft"},
            "attachments": [],
            "revisions": [],
            "tap": {},
            "act_review": {"id": 1, "status": "failed", "error": "boom", "created_at": "2026-12-01T00:00:00Z",
                           "sources": {"code": "ACT-R03"}},
        }
        portal.cfg.act_enabled = True
        try:
            for number in (2013, 1045, 1142):
                expected = DB_WAIT_MESSAGE if number == 2013 else ds.db_error_message(number)
                exc = pymysql.err.OperationalError(number, "Access denied for user 'portal_rw'@'192.0.2.10' SELECT")
                for method_name in ("ready_review", "review_outdated"):
                    if method_name == "review_outdated":
                        ready_patch = patch.object(
                            store, "ready_review",
                            return_value={"id": 1, "status": "ready", "input_hash": "h", "sources": {}, "result": {}},
                        )
                    else:
                        ready_patch = patch.object(store, "ready_review", side_effect=exc)
                    outdated_patch = patch.object(store, "review_outdated", side_effect=exc) if method_name == "review_outdated" else patch.object(store, "review_outdated", return_value=False)
                    with self.subTest(review_detail=method_name, number=number), \
                            patch.object(store, "get_demand", return_value=dict(fake_doc)), \
                            patch.object(store, "publish_history", return_value=[]), \
                            ready_patch, outdated_patch:
                        status, data = request("GET", "/api/demands" + detail)
                        self.assertEqual((status, data), (503, {"error": expected}))
                        for marker in LEAK_MARKERS:
                            self.assertNotIn(marker, str(data))
        finally:
            portal.cfg.act_enabled = False
        # Verify schema_error with 1045/2003 never leaks user/host/SQL on /demands or /api/demands.
        for number, raw in (
            (1045, "Access denied for user 'portal_rw'@'192.0.2.10'"),
            (2003, "Can't connect to MySQL server on 'db.corp.example.mil'"),
        ):
            store._schema_ok = False
            with patch.object(store, "_connect", side_effect=pymysql.err.OperationalError(number, raw)):
                store.ensure_schema()
            status, page_html = request("GET", "/demands")
            self.assertEqual(status, 200)
            self.assertIn(ds.db_error_message(number), html.unescape(page_html))
            status, data = request("GET", "/api/demands")
            self.assertEqual((status, data), (503, {"error": ds.db_error_message(number)}))
            for blob in (html.unescape(page_html), str(data)):
                for marker in LEAK_MARKERS:
                    self.assertNotIn(marker, blob)

    def _req(self, port, method, path, user, body=None, token=None):
        url = "http://127.0.0.1:%d%s" % (port, path)
        hdrs = {
            "X-SSL-Client-Verify": "SUCCESS",
            "X-SSL-Client-S-DN": "CN=%s,OU=TEST,O=SITEA,C=US" % user,
            "Host": "127.0.0.1:%d" % port,
            "Origin": "https://127.0.0.1:%d" % port,
        }
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        if token is not None:
            hdrs["X-Portal-Token"] = token
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_access_default_admins_and_read_write_groups(self):
        # 1. Default (empty read/write groups) => portal admins only
        srv, portal, _store, _td = self._start_server({})
        port = srv.server_address[1]
        try:
            st, _ = self._req(port, "GET", "/api/demands", "RegularUser")
            self.assertEqual(st, 403)
            st, _ = self._req(port, "GET", "/demands", "RegularUser")
            self.assertEqual(st, 403)
            st, html = self._req(port, "GET", "/demands", "AdminUser")
            self.assertEqual(st, 200)
            self.assertIn(b"demands.js", html)
            st, raw = self._req(port, "GET", "/api/demands", "AdminUser")
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(raw)["can_write"])
            # CSRF refused without token
            st, _ = self._req(port, "POST", "/api/demands", "AdminUser", {"number": "DMNDN0001234"})
            self.assertEqual(st, 403)
            # Valid POST with token
            st, raw = self._req(port, "POST", "/api/demands", "AdminUser",
                                {"number": "DMNDN0001234", "title": "Pilot"}, token=portal.token("AdminUser"))
            self.assertEqual(st, 201)
        finally:
            srv.shutdown()
            srv.server_close()

        # 2. Explicit read & write groups
        srv, portal, _store, _td = self._start_server(
            {
                "PORTAL_DEMANDS_READ_GROUPS": json.dumps(["EA-Readers"]),
                "PORTAL_DEMANDS_WRITE_GROUPS": json.dumps(["EA-Writers"]),
            },
            group_map={"demands_read": {"ReaderUser"}, "demands_write": {"WriterUser"}},
        )
        port = srv.server_address[1]
        try:
            # Outsider blocked
            st, _ = self._req(port, "GET", "/api/demands", "Outsider")
            self.assertEqual(st, 403)
            # Reader can GET but cannot POST write
            st, raw = self._req(port, "GET", "/api/demands", "ReaderUser")
            self.assertEqual(st, 200)
            self.assertFalse(json.loads(raw)["can_write"])
            st, _ = self._req(port, "POST", "/api/demands", "ReaderUser",
                              {"number": "DMNDN0001235"}, token=portal.token("ReaderUser"))
            self.assertEqual(st, 403)
            # Writer can upload TAP and download it
            docx_b64 = base64.b64encode(make_docx(paragraphs=[("Heading1", "Scope"), "Test scope."])).decode("ascii")
            st, raw = self._req(port, "POST", "/api/demands/tap", "WriterUser",
                                {"filename": "DMNDN0001235_TAP.docx", "data_b64": docx_b64},
                                token=portal.token("WriterUser"))
            self.assertEqual(st, 201)
            st, dl = self._req(port, "GET", "/api/demands/DMNDN0001235/revisions/1/download", "ReaderUser")
            self.assertEqual(st, 200)
            self.assertTrue(dl.startswith(b"PK\x03\x04"))
            # Reader CAN mark read
            st, _ = self._req(port, "POST", "/api/demands/DMNDN0001235/read", "ReaderUser",
                              {}, token=portal.token("ReaderUser"))
            self.assertEqual(st, 200)
        finally:
            srv.shutdown()
            srv.server_close()

    def _req_full(self, port, method, path, user, body=None, token=None):
        url = "http://127.0.0.1:%d%s" % (port, path)
        hdrs = {
            "X-SSL-Client-Verify": "SUCCESS",
            "X-SSL-Client-S-DN": "CN=%s,OU=TEST,O=SITEA,C=US" % user,
            "Host": "127.0.0.1:%d" % port,
            "Origin": "https://127.0.0.1:%d" % port,
        }
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        if token is not None:
            hdrs["X-Portal-Token"] = token
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.read(), dict(r.headers.items())
        except urllib.error.HTTPError as e:
            return e.code, e.read(), dict(e.headers.items())

    def test_p2_restricted_viewing_admin_gets_default_demands_access(self):
        # Restricted portal viewing (PORTAL_READERS set to someone else), AdminUser only has Admin role
        srv, portal, _store, _td = self._start_server({
            "PORTAL_READERS": json.dumps(["OtherViewer"]),
            "PORTAL_ADMINS": json.dumps(["AdminUser"]),
        })
        port = srv.server_address[1]
        try:
            st, _ = self._req(port, "GET", "/demands", "AdminUser")
            self.assertEqual(st, 200)
            st, raw = self._req(port, "GET", "/api/demands", "AdminUser")
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(raw)["can_write"])
            # Non-admin OtherViewer still gets 403 on Demands (default = admins only)
            st, _ = self._req(port, "GET", "/api/demands", "OtherViewer")
            self.assertEqual(st, 403)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_p2_read_group_can_only_mark_own_read_every_other_write_403(self):
        srv, portal, store, _td = self._start_server(
            {
                "PORTAL_DEMANDS_READ_GROUPS": json.dumps(["EA-Readers"]),
                "PORTAL_DEMANDS_WRITE_GROUPS": json.dumps(["EA-Writers"]),
            },
            group_map={"demands_read": {"ReaderUser"}, "demands_write": {"WriterUser"}},
        )
        port = srv.server_address[1]
        try:
            store.create_demand({"number": "DMNDN0001260", "title": "RBAC check"}, "WriterUser")
            _, msg = store.add_message("DMNDN0001260", "Hello reader", "WriterUser")
            rtok = portal.token("ReaderUser")
            docx_b64 = base64.b64encode(make_docx(paragraphs=["Test"])).decode("ascii")
            txt_b64 = base64.b64encode(b"hello").decode("ascii")

            # Allowed exception: ReaderUser may mark their OWN read marker
            st, _ = self._req(port, "POST", "/api/demands/DMNDN0001260/read", "ReaderUser",
                              {"up_to_message_id": msg["id"]}, token=rtok)
            self.assertEqual(st, 200)

            # Every other write route MUST return 403 for ReaderUser
            write_routes = [
                ("/api/demands", {"number": "DMNDN0001261", "title": "Nope"}),
                ("/api/demands/tap", {"filename": "DMNDN0001261.docx", "data_b64": docx_b64}),
                ("/api/demands/DMNDN0001260", {"ea_lead": "ReaderUser"}),
                ("/api/demands/DMNDN0001260/stage", {"stage": "First look"}),
                ("/api/demands/DMNDN0001260/tap", {"filename": "DMNDN0001260.docx", "data_b64": docx_b64}),
                ("/api/demands/DMNDN0001260/messages", {"body": "Unauthorized post"}),
                ("/api/demands/DMNDN0001260/messages/%d/edit" % msg["id"], {"body": "Hijack"}),
                ("/api/demands/DMNDN0001260/decisions", {"body": "Unauthorized decision"}),
                ("/api/demands/DMNDN0001260/attachments", {"filename": "a.txt", "data_b64": txt_b64}),
            ]
            for route, payload in write_routes:
                st, _ = self._req(port, "POST", route, "ReaderUser", payload, token=rtok)
                self.assertEqual(st, 403, "Expected 403 for ReaderUser on %s, got %d" % (route, st))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_p2_download_non_ascii_filename_rfc6266_header(self):
        srv, portal, store, _td = self._start_server({})
        port = srv.server_address[1]
        try:
            doc = make_docx(paragraphs=["Unicode filename test"])
            code, _ = store.upload_tap(doc, "DMNDN0001265 \u2014 Scope.docx", "AdminUser")
            self.assertEqual(code, 201)
            code, att = store.add_attachment("DMNDN0001265", b"notes", "review \u2014 v1.txt", "AdminUser")
            self.assertEqual(code, 201)

            for path in (
                "/api/demands/DMNDN0001265/revisions/1/download",
                "/api/demands/DMNDN0001265/attachments/%d/download" % att["id"],
            ):
                st, body, hdrs = self._req_full(port, "GET", path, "AdminUser")
                self.assertEqual(st, 200)
                self.assertTrue(body)
                cd = hdrs.get("Content-Disposition", "")
                self.assertTrue(cd.startswith("attachment; "), cd)
                self.assertIn("filename*=UTF-8''", cd)
                self.assertIn("%E2%80%94", cd)
                self.assertEqual(hdrs.get("X-Content-Type-Options"), "nosniff")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_r2_http_pagination_and_all_revisions(self):
        srv, portal, store, _td = self._start_server({})
        port = srv.server_address[1]
        try:
            for i in range(1, 5):
                store.create_demand({"number": "DMNDN00013%02d" % i, "title": "Paged %d" % i}, "AdminUser")
            st, raw = self._req(port, "GET", "/api/demands?limit=2", "AdminUser")
            self.assertEqual(st, 200)
            body = json.loads(raw.decode("utf-8"))
            self.assertEqual(len(body["demands"]), 2)
            self.assertEqual(body["total"], 4)
            self.assertTrue(body["has_more"])
            self.assertEqual(body["next_after"], "DMNDN0001302")
            st2, raw2 = self._req(port, "GET", "/api/demands?limit=2&after=" + body["next_after"], "AdminUser")
            self.assertEqual(st2, 200)
            body2 = json.loads(raw2.decode("utf-8"))
            self.assertEqual([d["number"] for d in body2["demands"]], ["DMNDN0001303", "DMNDN0001304"])
            self.assertFalse(body2["has_more"])
            self.assertEqual(body2["next_after"], "")
            # Invalid cursor returns 400
            st_bad, _ = self._req(port, "GET", "/api/demands?limit=2&after=NOT_A_DEMAND", "AdminUser")
            self.assertEqual(st_bad, 400)
            # all_revisions=1 route parameter
            doc = make_docx(paragraphs=["HTTP rev"])
            store.upload_tap(doc, "DMNDN0001301_v1.docx", "AdminUser")
            store.upload_tap(doc, "DMNDN0001301_v2.docx", "AdminUser")
            st3, raw3 = self._req(port, "GET", "/api/demands/DMNDN0001301?all_revisions=1", "AdminUser")
            self.assertEqual(st3, 200)
            body3 = json.loads(raw3.decode("utf-8"))
            self.assertEqual(len(body3["revisions"]), 2)
            self.assertEqual(body3["revisions_total"], 2)
            self.assertFalse(body3["revisions_has_more"])
        finally:
            srv.shutdown()
            srv.server_close()


class TestDemandsEaStatesSetting(unittest.TestCase):
    def test_empty_ea_states_means_no_ea_moves_and_missing_means_default(self):
        base = {"PORTAL_PATH": "/portal/", "PORTAL_DEMANDS": "1"}
        self.assertEqual(sp.Config(dict(base, PORTAL_DEMANDS_SN_EA_STATES="[]")).demands_sn_ea_states, [])
        self.assertEqual(sp.Config(base).demands_sn_ea_states, list(ds.DEFAULT_SN_EA_STATES))
        self.assertEqual(sp.Config(dict(base, PORTAL_DEMANDS_SN_EA_STATES='["Qualified"]')).demands_sn_ea_states, ["Qualified"])

    def test_settings_file_lists_as_the_deploy_writes_them(self):
        """field 1.167.1: the deploy writes list settings as JSON lists into PORTAL_SETTINGS; the portal crashed on start"""
        import tempfile
        for ea, want in ((["Screening", "Qualified"], ["Screening", "Qualified"]), ([], [])):
            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
                json.dump({"PORTAL_PATH": "/portal/", "PORTAL_DEMANDS": "1", "PORTAL_DEMANDS_SN_EA_STATES": ea,
                           "PORTAL_DEMANDS_ACT_FIELDS": ["Scope", "Business need"] if ea else "Scope, Business need",
                           "PORTAL_DEMANDS_SN_STATES": ["Draft", "Submitted", "Screening", "Qualified", "Approved", "Completed"],
                           "PORTAL_DEMANDS_READ_GROUPS": ["GRP-A"], "PORTAL_DEMANDS_WRITE_GROUPS": []}, fh)
            try:
                cfg = sp.Config({"PORTAL_SETTINGS": fh.name})
            finally:
                os.unlink(fh.name)
            self.assertEqual(cfg.demands_sn_ea_states, want)
            self.assertEqual(cfg.demands_act_fields, ["Scope", "Business need"])
            self.assertEqual(cfg.demands_stage_colors, "portal")
        for raw, want in (("servicenow", "servicenow"), (" ServiceNow ", "servicenow"), ("portal", "portal"), ("blue", "portal"), ("", "portal")):
            self.assertEqual(sp.Config({"PORTAL_PATH": "/portal/", "PORTAL_DEMANDS": "1", "PORTAL_DEMANDS_STAGE_COLORS": raw}).demands_stage_colors, want)
            self.assertEqual(cfg.demands_sn_states[2], "Screening")


class TestDemandsRound2Store(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
        self.tmp.close()
        self.store = ds.DemandsStore(lambda: sqlite3.connect(self.tmp.name), default_sn_url="https://sn.corp.example.mil")
        ok, err = self.store.ensure_schema()
        self.assertTrue(ok, err)

    def tearDown(self):
        try:
            os.unlink(self.tmp.name)
        except OSError:
            pass

    def test_gate4_schema_retry_grant_host_and_one_ownership_rule(self):
        # after the ALTER grant the page recovers without a restart (retry at most once a minute)
        self.store._schema_error = ds.alter_grant_error("portal_ro", "site_reports", "10.0.0.%")
        self.assertIn("'portal_ro'@'10.0.0.%'", self.store._schema_error)
        self.store._schema_tried = 0.0
        self.assertEqual(self.store.schema_error, "")
        # the edit check and the page's "can edit" agree (no Strasse/Strasse-sharp-s mismatch)
        n = "DMNDN0002201"
        self.store.create_demand({"number": n, "title": "Owner rule"}, "Alice")
        code, msg = self.store.add_message(n, "first", "Stra\u00dfe")
        self.assertEqual(code, 201, msg)
        det = self.store.get_demand(n, user_cn="Strasse")
        self.assertFalse(det["messages"][0]["can_edit"])
        self.assertTrue(det["messages"][0]["unread"])

    def test_r2_first_tap_deadlock_1213_and_duplicate_1062_retry_and_409(self):
        doc = make_docx(paragraphs=["Deadlock test"])
        orig_connect = self.store._connect

        class FakeMySqlErr(Exception):
            pass

        def run_with_injected_errors(num, errors):
            calls = [0]
            remaining = list(errors)

            class _ErrCur(object):
                def __init__(self, real):
                    self._r = real
                def execute(self, sql, params=()):
                    if "INSERT INTO demands" in sql and remaining:
                        err = remaining.pop(0)
                        raise err
                    return self._r.execute(sql, params)
                def __getattr__(self, name):
                    return getattr(self._r, name)

            class _ErrConn(object):
                def __init__(self, real):
                    self.db = real
                    self._r = real
                def cursor(self):
                    return _ErrCur(self._r.cursor())
                def __getattr__(self, name):
                    return getattr(self._r, name)

            def _conn():
                calls[0] += 1
                return _ErrConn(orig_connect())

            self.store._connect = _conn
            try:
                code, out = self.store.upload_tap(doc, "%s_tap.docx" % num, "A. Rivera")
            finally:
                self.store._connect = orig_connect
            return code, out, calls[0]

        # 1. Deadlock 1213 once -> retries once in fresh transaction and succeeds (201)
        c1, o1, n1 = run_with_injected_errors(
            "DMNDN0001401",
            [FakeMySqlErr(1213, "Deadlock found when trying to get lock; try restarting transaction")],
        )
        self.assertEqual(c1, 201, o1)
        self.assertEqual(n1, 2)

        # 2. Duplicate key 1062 once -> retries once in fresh transaction and succeeds (201)
        c2, o2, n2 = run_with_injected_errors(
            "DMNDN0001402",
            [FakeMySqlErr(1062, "Duplicate entry")],
        )
        self.assertEqual(c2, 201, o2)
        self.assertEqual(n2, 2)

        # 3. Deadlock 1213 twice -> returns 409 "Someone uploaded at the same time - try again" (never 500)
        c3, o3, n3 = run_with_injected_errors(
            "DMNDN0001403",
            [
                FakeMySqlErr(1213, "Deadlock found when trying to get lock"),
                FakeMySqlErr(1213, "Deadlock found when trying to get lock"),
            ],
        )
        self.assertEqual(c3, 409, o3)
        self.assertEqual(o3.get("error"), "Someone uploaded at the same time - try again")
        self.assertEqual(n3, 2)

    def test_r2_same_second_version_check_conflict(self):
        self.store.create_demand({"number": "DMNDN0001410", "title": "Version race", "ea_lead": "A. Rivera"}, "A. Rivera")
        d0 = self.store.get_demand("DMNDN0001410", user_cn="A. Rivera", can_write=True)
        self.assertEqual(d0["demand"].get("version"), 1)
        # Freeze utc_now to the exact same second for both edits
        orig_now = ds.utc_now
        ds.utc_now = lambda: "2026-12-11T10:00:00Z"
        try:
            c1, o1 = self.store.update_demand(
                "DMNDN0001410", {"ea_lead": "J. Chen", "expected_version": 1}, "A. Rivera"
            )
            self.assertEqual(c1, 200, o1)
            self.assertEqual(o1.get("version"), 2)
            # Second edit in the same second with stale expected_version=1 MUST 409
            c2, o2 = self.store.update_demand(
                "DMNDN0001410", {"ea_lead": "M. Patel", "expected_version": 1}, "J. Chen"
            )
            self.assertEqual(c2, 409, o2)
            self.assertEqual(o2.get("version"), 2)
        finally:
            ds.utc_now = orig_now
        # Unpatched utc_now includes microseconds
        self.assertRegex(ds.utc_now(), r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z$")

    def test_r2_pagination_revisions_and_sql_unread_no_5000_cutoff(self):
        # 1. Register pagination
        for i in range(1, 6):
            self.store.create_demand({"number": "DMNDN000142%d" % i, "title": "Demand %d" % i}, "A. Rivera")
        p1 = self.store.list_demands(user_cn="Viewer.One", limit=2)
        self.assertEqual([d["number"] for d in p1["demands"]], ["DMNDN0001421", "DMNDN0001422"])
        self.assertEqual(p1["total"], 5)
        self.assertTrue(p1["has_more"])
        self.assertEqual(p1["next_after"], "DMNDN0001422")
        p2 = self.store.list_demands(user_cn="Viewer.One", limit=2, after=p1["next_after"])
        self.assertEqual([d["number"] for d in p2["demands"]], ["DMNDN0001423", "DMNDN0001424"])
        self.assertTrue(p2["has_more"])
        p3 = self.store.list_demands(user_cn="Viewer.One", limit=2, after=p2["next_after"])
        self.assertEqual([d["number"] for d in p3["demands"]], ["DMNDN0001425"])
        self.assertFalse(p3["has_more"])
        self.assertEqual(p3["next_after"], "")

        # 2. Revision pagination & "Show all revisions"
        doc = make_docx(paragraphs=["Rev text"])
        for r in range(1, 5):
            c, _ = self.store.upload_tap(doc, "DMNDN0001421_v%d.docx" % r, "A. Rivera", note="rev %d" % r)
            self.assertEqual(c, 201)
        det_limited = self.store.get_demand("DMNDN0001421", user_cn="Viewer.One", rev_limit=2, all_revisions=False)
        self.assertEqual(len(det_limited["revisions"]), 2)
        self.assertEqual(det_limited["revisions_total"], 4)
        self.assertTrue(det_limited["revisions_has_more"])
        det_all = self.store.get_demand("DMNDN0001421", user_cn="Viewer.One", rev_limit=2, all_revisions=True)
        self.assertEqual(len(det_all["revisions"]), 4)
        self.assertFalse(det_all["revisions_has_more"])

        # 3. Unread counts & mentions computed in SQL with NO 5,000 cutoff
        self.store.add_message("DMNDN0001421", "Hello @Viewer.One check this", "A. Rivera")
        self.store.add_message("DMNDN0001421", "Second unread on 1421", "A. Rivera")
        conn = sqlite3.connect(self.tmp.name)
        try:
            conn.executemany(
                "INSERT INTO demand_messages (demand_number, parent_id, author, created_at, body, edited_at, mentions_json) "
                "VALUES (?, NULL, ?, ?, ?, '', '[]')",
                [("DMNDN0001422", "A. Rivera", "2026-12-11T10:00:00Z", "msg %d" % i) for i in range(5050)],
            )
            conn.commit()
        finally:
            conn.close()
        res = self.store.list_demands(user_cn="Viewer.One", limit=10)
        by_num = {d["number"]: d for d in res["demands"]}
        self.assertEqual(by_num["DMNDN0001421"]["unread_count"], 2)
        self.assertFalse(by_num["DMNDN0001421"]["unread_mention"])   # gate5 cut
        self.assertEqual(by_num["DMNDN0001422"]["unread_count"], 5050)
        self.assertFalse(by_num["DMNDN0001422"]["unread_mention"])

    def test_r3_p2_keyset_pagination_no_duplicates_or_stuck_when_rows_arrive(self):
        # Seed higher-numbered demands first
        for n in (10, 11, 12, 13, 14):
            self.store.create_demand({"number": "DMNDN00020%02d" % n, "title": "Init %d" % n}, "A. Rivera")
        p1 = self.store.list_demands(user_cn="A. Rivera", limit=2)
        self.assertEqual([d["number"] for d in p1["demands"]], ["DMNDN0002010", "DMNDN0002011"])
        self.assertTrue(p1["has_more"])
        self.assertEqual(p1["next_after"], "DMNDN0002011")

        # Insert a full page's worth of LOWER-numbered demands between page 1 and page 2
        for n in (1, 2, 3):
            self.store.create_demand({"number": "DMNDN00020%02d" % n, "title": "New lower %d" % n}, "A. Rivera")

        # Keyset pagination advances cleanly past DMNDN0002011 without duplicates or getting stuck
        seen = [d["number"] for d in p1["demands"]]
        cursor = p1["next_after"]
        pages = 0
        while cursor:
            pages += 1
            self.assertLessEqual(pages, 10, "keyset pagination must terminate")
            pg = self.store.list_demands(user_cn="A. Rivera", limit=2, after=cursor)
            nums = [d["number"] for d in pg["demands"]]
            for num in nums:
                self.assertNotIn(num, seen, "duplicate row across keyset pages: %s" % num)
            seen.extend(nums)
            cursor = pg["next_after"] if pg["has_more"] else ""
        self.assertEqual(seen, ["DMNDN0002010", "DMNDN0002011", "DMNDN0002012", "DMNDN0002013", "DMNDN0002014"])

    def test_r3_p2_non_ascii_mention_casefold_agreement(self):
        n = "DMNDN0002101"
        self.store.create_demand({"number": n, "title": "Non-ASCII mention", "ea_lead": "Élodie"}, "Alice")
        code, msg = self.store.add_message(n, "Bonjour @Élodie please review", "Alice")
        self.assertEqual(code, 201, msg)
        self.assertIn("Élodie", msg["mentions"])
        # Both exact case and lowercase non-ASCII user_cn match via casefold() on SQLite
        for u in ("Élodie", "élodie", "ÉLODIE"):
            lst = self.store.list_demands(user_cn=u, limit=20)
            by_num = {d["number"]: d for d in lst["demands"]}
            self.assertFalse(by_num[n]["unread_mention"])   # gate5 cut: the mention is marked in the discussion (below)
            self.assertEqual(by_num[n]["unread_count"], 1)
            det = self.store.get_demand(n, user_cn=u)
            self.assertTrue(det["messages"][0]["unread"])
        # Author self-message with non-ASCII case variant is NOT counted as unread
        code2, _ = self.store.add_message(n, "Replying myself", "élodie")
        self.assertEqual(code2, 201)
        lst2 = self.store.list_demands(user_cn="Élodie", limit=20)
        by_num2 = {d["number"]: d for d in lst2["demands"]}
        self.assertEqual(by_num2[n]["unread_count"], 1)


class TestDemandsRound3AlterGrant(unittest.TestCase):
    def test_r3_p1_missing_version_and_alter_denied_returns_503_sa_dem_01(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        db_path = os.path.join(td.name, "legacy.sqlite")
        # Create pre-existing demands table WITHOUT the version column
        conn = sqlite3.connect(db_path)
        try:
            conn.execute(
                "CREATE TABLE demands ("
                "number TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', stage TEXT NOT NULL DEFAULT 'Intake', "
                "priority TEXT NOT NULL DEFAULT 'Medium', ea_lead TEXT NOT NULL DEFAULT '', "
                "next_step TEXT NOT NULL DEFAULT '', next_step_date TEXT NOT NULL DEFAULT '', "
                "tags_json TEXT NOT NULL DEFAULT '[]', stage_history_json TEXT NOT NULL DEFAULT '{}', "
                "created_by TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '', "
                "updated_by TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT '')"
            )
            conn.commit()
        finally:
            conn.close()

        class _NoAlterCur(object):
            def __init__(self, real):
                self._r = real
            def execute(self, sql, params=()):
                if str(sql).strip().upper().startswith("ALTER TABLE"):
                    raise RuntimeError(1142, "ALTER command denied to user 'portal_demands_rw'@'192.0.2.10' for table 'demands'")
                return self._r.execute(sql, params)
            def __getattr__(self, name):
                return getattr(self._r, name)

        class _NoAlterConn(object):
            def __init__(self, real):
                self.db = real
                self._r = real
            def cursor(self):
                return _NoAlterCur(self._r.cursor())
            def __getattr__(self, name):
                return getattr(self._r, name)

        expected = (
            "SA-DEM-01: the report DB user needs ALTER on demands - "
            "GRANT ALTER ON site_reports.demands TO 'portal_demands_rw'@'%'; then Site portal - deploy"
        )
        store = ds.DemandsStore(
            lambda: _NoAlterConn(sqlite3.connect(db_path)),
            db_user="portal_demands_rw",
            db_name="site_reports",
        )
        ok, err = store.ensure_schema()
        self.assertFalse(ok)
        self.assertEqual(err, expected)
        self.assertEqual(store.schema_error, expected)

        # Start portal HTTP server with this store and verify EVERY Demands API answers 503 with SA-DEM-01
        act_file = os.path.join(td.name, "actions.json")
        with open(act_file, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
        cfg = sp.Config({
            "PORTAL_LISTEN": "127.0.0.1:0",
            "PORTAL_DATA": td.name,
            "PORTAL_REPORTS": td.name,
            "PORTAL_ACTIONS": act_file,
            "PORTAL_AAP_URL": "http://127.0.0.1:9",
            "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_SITE": "SITEA",
            "PORTAL_PATH": "/portal/",
            "PORTAL_ADMINS": json.dumps(["AdminUser"]),
            "PORTAL_DEMANDS": "1",
            "PORTAL_NETAPP": "0",
            "PORTAL_AD": "0",
            "PORTAL_WALL": "0",
            "PORTAL_OPERATIONS": "0",
        })
        portal = sp.Portal(cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
        handler = sp.make_handler(cfg, portal, os.path.join(FILES, "static"), demands_db=store)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        port = srv.server_address[1]
        import http.client
        try:
            def _call(method, path, payload=None):
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                hdrs = {
                    "X-SSL-Client-Verify": "SUCCESS",
                    "X-SSL-Client-S-DN": "CN=AdminUser,OU=TEST,O=SITEA,C=US",
                    "Host": "127.0.0.1:%d" % port,
                    "Origin": "https://127.0.0.1:%d" % port,
                }
                raw = None
                if payload is not None:
                    raw = json.dumps(payload).encode("utf-8")
                    hdrs["Content-Type"] = "application/json"
                    hdrs["X-Portal-Token"] = portal.token("AdminUser")
                c.request(method, path, body=raw, headers=hdrs)
                resp = c.getresponse()
                data = resp.read()
                c.close()
                return resp.status, data

            # HTML page shows the exact SA-DEM-01 line
            import html as html_mod
            st_html, raw_html = _call("GET", "/demands")
            self.assertEqual(st_html, 200)
            self.assertIn(expected, html_mod.unescape(raw_html.decode("utf-8")))

            # Every Demands GET and POST API answers 503 with the exact SA-DEM-01 line
            for method, path, payload in (
                ("GET", "/api/demands", None),
                ("GET", "/api/demands/DMNDN0000001", None),
                ("GET", "/api/demands/DMNDN0000001/revisions/1/download", None),
                ("GET", "/api/demands/DMNDN0000001/attachments/1/download", None),
                ("POST", "/api/demands", {"number": "DMNDN0000001", "title": "x"}),
                ("POST", "/api/demands/DMNDN0000001/read", {"up_to_message_id": 1}),
            ):
                st, raw = _call(method, path, payload)
                self.assertEqual(st, 503, "%s %s -> %s %r" % (method, path, st, raw))
                self.assertEqual(json.loads(raw.decode("utf-8")).get("error"), expected)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_r3_p1_deploy_grant_check_tests_alter_and_warns_sa_dem_01(self):
        # 1. site_portal_db_check.has_table_privilege covers ALTER on site_reports.demands
        import importlib.util
        import ansible.module_utils as amu
        import site_report_db as _srd
        amu.site_report_db = _srd
        sys.modules["ansible.module_utils.site_report_db"] = _srd
        chk_path = os.path.join(ROOT, "roles", "site_portal_stack", "library", "site_portal_db_check.py")
        spec = importlib.util.spec_from_file_location("site_portal_db_check_r3", chk_path)
        db_chk = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(db_chk)

        no_alter = [
            "GRANT USAGE ON *.* TO `portal_rw`@`%`",
            "GRANT SELECT, INSERT, UPDATE, CREATE ON `site_reports`.`demands` TO `portal_rw`@`%`",
            "GRANT SELECT, INSERT, UPDATE, CREATE ON `site_reports`.`demand_messages` TO `portal_rw`@`%`",
        ]
        self.assertFalse(db_chk.has_table_privilege(no_alter, "site_reports", "demands", "ALTER"))

        other_tbl = [
            "GRANT ALTER ON `site_reports`.`demand_messages` TO `portal_rw`@`%`",
            "GRANT ALTER ON `other_db`.`demands` TO `portal_rw`@`%`",
        ]
        self.assertFalse(db_chk.has_table_privilege(other_tbl, "site_reports", "demands", "ALTER"))

        for ok_grants in (
            ["GRANT SELECT, INSERT, UPDATE, CREATE, ALTER ON `site_reports`.`demands` TO `portal_rw`@`%`"],
            ["GRANT SELECT, INSERT, UPDATE, CREATE, ALTER ON `site\\_reports`.* TO `portal_rw`@`%`"],
            ["GRANT ALL PRIVILEGES ON `site_reports`.* TO `portal_rw`@`%`"],
            ["GRANT ALL PRIVILEGES ON *.* TO `portal_rw`@`%`"],
        ):
            self.assertTrue(db_chk.has_table_privilege(ok_grants, "site_reports", "demands", "ALTER"), ok_grants)

        # 2. Site portal - deploy task warns with the same SA-DEM-01 line
        tasks_yml = open(os.path.join(ROOT, "roles", "site_portal_stack", "tasks", "main.yml"), encoding="utf-8").read()
        self.assertIn("_portal_rdb_check.demands_alter", tasks_yml)
        self.assertIn(
            "SA-DEM-01: the report DB user needs ALTER on demands - "
            "GRANT ALTER ON {{ portal_report_db_name }}.demands TO '{{ portal_report_db_user }}'@'<its host: SELECT CURRENT_USER() as that user shows it>'; then Site portal - deploy",
            tasks_yml,
        )

        # 3. docs/PORTAL_DEMANDS.md and CHANGELOG.md list ALTER on site_reports.demands and demand_*
        doc_md = open(os.path.join(ROOT, "docs", "PORTAL_DEMANDS.md"), encoding="utf-8").read()
        self.assertIn("site_reports.demands", doc_md)
        self.assertIn("ALTER", doc_md)
        changelog = open(os.path.join(ROOT, "CHANGELOG.md"), encoding="utf-8").read()
        self.assertIn("site_reports.demands", changelog)
        self.assertIn("ALTER", changelog)

    def test_import_label_migration_and_sync_meta(self):
        old_db = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
        old_db.close()
        try:
            conn = sqlite3.connect(old_db.name)
            try:
                conn.execute(
                    "CREATE TABLE demand_sync_meta ("
                    "id INTEGER PRIMARY KEY, last_read_at TEXT NOT NULL DEFAULT '', "
                    "next_read_at TEXT NOT NULL DEFAULT '', sn_url TEXT NOT NULL DEFAULT '', "
                    "interval_minutes INTEGER NOT NULL DEFAULT 15, last_count INTEGER NOT NULL DEFAULT 0, "
                    "last_error TEXT NOT NULL DEFAULT '')"
                )
                conn.execute(
                    "INSERT INTO demand_sync_meta (id, last_read_at, next_read_at, sn_url, interval_minutes, last_count, last_error) "
                    "VALUES (1, '2026-12-11T09:00:00Z', '2026-12-11T09:15:00Z', 'https://sn.corp.example.mil', 15, 2, '')"
                )
                conn.commit()
            finally:
                conn.close()

            st = ds.DemandsStore(lambda: sqlite3.connect(old_db.name))
            ok, err = st.ensure_schema()
            self.assertTrue(ok, err)
            listing = st.list_demands(user_cn="A. Rivera", can_write=True)
            self.assertEqual(listing["sync"]["import_label"], "")

            conn = sqlite3.connect(old_db.name)
            try:
                conn.execute("UPDATE demand_sync_meta SET import_label = 'Cloud Platform' WHERE id = 1")
                conn.commit()
            finally:
                conn.close()
            listing2 = st.list_demands(user_cn="A. Rivera", can_write=True)
            self.assertEqual(listing2["sync"]["import_label"], "Cloud Platform")
        finally:
            os.unlink(old_db.name)

    def test_extra_fields_json_migration_and_snapshot_diffs(self):
        old_db = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
        old_db.close()
        try:
            conn = sqlite3.connect(old_db.name)
            try:
                conn.execute(
                    "CREATE TABLE demand_sn_snapshots ("
                    "demand_number TEXT PRIMARY KEY, short_description TEXT NOT NULL DEFAULT '', "
                    "state TEXT NOT NULL DEFAULT '', requested_by TEXT NOT NULL DEFAULT '', "
                    "portfolio TEXT NOT NULL DEFAULT '', business_unit TEXT NOT NULL DEFAULT '', "
                    "opened_at TEXT NOT NULL DEFAULT '', due_date TEXT NOT NULL DEFAULT '', "
                    "assignment_group TEXT NOT NULL DEFAULT '', sys_id TEXT NOT NULL DEFAULT '', "
                    "sys_updated_on TEXT NOT NULL DEFAULT '', read_at TEXT NOT NULL DEFAULT '', "
                    "sn_url TEXT NOT NULL DEFAULT '', last_diff_summary TEXT NOT NULL DEFAULT '', "
                    "last_diff_at TEXT NOT NULL DEFAULT '')"
                )
                conn.commit()
            finally:
                conn.close()

            st = ds.DemandsStore(lambda: sqlite3.connect(old_db.name), default_sn_url="https://sn.corp.example.mil")
            ok, err = st.ensure_schema()
            self.assertTrue(ok, err)
            st.create_demand({"number": "DMNDN0005100", "title": "Extra fields"}, "A. Rivera")
            st.apply_sn_snapshots(
                [{
                    "number": "DMNDN0005100", "short_description": "Extra fields", "state": "Screening",
                    "extra_fields": [
                        {"field": "category", "label": "Category", "value": "Strategic"},
                        {"field": "u_arb_due_date", "label": "ARB due date", "value": "2026-12-01"},
                    ],
                }],
                read_at="2026-12-11T09:00:00Z",
            )
            det1 = st.get_demand("DMNDN0005100", user_cn="A. Rivera", can_write=True)
            self.assertEqual(len(det1["sn_snapshot"]["extra_fields"]), 2)
            self.assertEqual(det1["sn_snapshot"]["extra_fields"][1]["value"], "2026-12-01")

            st.apply_sn_snapshots(
                [{
                    "number": "DMNDN0005100", "short_description": "Extra fields", "state": "Screening",
                    "extra_fields": [
                        {"field": "category", "label": "Category", "value": "Strategic"},
                        {"field": "u_arb_due_date", "label": "ARB due date", "value": "2026-12-19"},
                    ],
                }],
                read_at="2026-12-11T09:15:00Z",
            )
            det2 = st.get_demand("DMNDN0005100", user_cn="A. Rivera", can_write=True)
            self.assertIn("ARB due date: 2026-12-01 to 2026-12-19", det2["sn_snapshot"]["last_diff_summary"])
        finally:
            os.unlink(old_db.name)

    def test_mysql_label_migration(self):
        from unittest.mock import Mock
        conn = Mock()
        cur = conn.cursor.return_value
        cur.fetchall.return_value = []
        def execute(sql, *args):
            if sql.startswith(("SELECT label_auto ", "SELECT label_rule ")):
                raise RuntimeError("Unknown column")
        cur.execute.side_effect = execute
        st = ds.DemandsStore(lambda: conn)
        st._run = lambda fn: fn(conn, cur, False)
        self.assertEqual(st.ensure_schema(), (True, ""))
        self.assertTrue(any("CREATE TABLE IF NOT EXISTS demand_publish (" in c.args[0] for c in cur.execute.call_args_list))
        alters = [call.args[0] for call in cur.execute.call_args_list if call.args[0].startswith("ALTER")]
        self.assertEqual(alters, [
            "ALTER TABLE demand_attachments ADD COLUMN label_auto TINYINT(1) NOT NULL DEFAULT 0",
            "ALTER TABLE demand_attachments ADD COLUMN label_rule VARCHAR(128) NOT NULL DEFAULT ''",
        ])

    def test_description_and_sn_attachment_migrations_and_use_as_tap_rbac(self):
        # 1. Pre-existing demand_attachments without source/sn_* columns migrates cleanly
        old_db = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
        old_db.close()
        try:
            conn = sqlite3.connect(old_db.name)
            try:
                conn.execute(
                    "CREATE TABLE demand_attachments ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, demand_number TEXT NOT NULL, message_id INTEGER NULL, "
                    "file_name TEXT NOT NULL, content_type TEXT NOT NULL DEFAULT 'application/octet-stream', "
                    "size_bytes INTEGER NOT NULL, sha256 TEXT NOT NULL, file_bytes BLOB NOT NULL, "
                    "uploaded_by TEXT NOT NULL, uploaded_at TEXT NOT NULL)"
                )
                conn.commit()
            finally:
                conn.close()

            st = ds.DemandsStore(lambda: sqlite3.connect(old_db.name), default_sn_url="https://sn.corp.example.mil")
            ok, err = st.ensure_schema()
            self.assertTrue(ok, err)
            st.create_demand({"number": "DMNDN0005200", "title": "SN att test"}, "A. Rivera")
            docx_raw = make_docx(paragraphs=[("Heading1", "SN TAP"), "Body from ServiceNow."])
            import hashlib
            conn = sqlite3.connect(old_db.name)
            try:
                conn.execute(
                    "INSERT INTO demand_attachments (demand_number, message_id, file_name, content_type, size_bytes, "
                    "sha256, file_bytes, uploaded_by, uploaded_at, source, sn_sys_id, sn_hash, sn_updated_on, sn_note, sn_removed_at) "
                    "VALUES (?, NULL, ?, ?, ?, ?, ?, ?, ?, 'servicenow', ?, ?, ?, '', '')",
                    (
                        "DMNDN0005200", "SN_TAP.docx",
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        len(docx_raw), hashlib.sha256(docx_raw).hexdigest(), docx_raw,
                        "S. Ellis", "2026-12-10T08:00:00Z", "0123456789abcdef0123456789abcdef",
                        "h1", "2026-12-10 08:00:00",
                    ),
                )
                self.assertEqual(conn.execute("SELECT label_auto, label_rule FROM demand_attachments").fetchone(), (0, ""))
                att_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                conn.commit()
            finally:
                conn.close()

            # 2. Portal HTTP POST /api/demands/<num>/attachments/<id>/use-as-tap enforces write group
            import shutil
            import site_portal as sp
            from http.server import ThreadingHTTPServer
            import urllib.request
            import urllib.error
            tmp_dir = tempfile.mkdtemp(prefix="dm-use-tap-")
            self.addCleanup(shutil.rmtree, tmp_dir, ignore_errors=True)
            act_file = os.path.join(tmp_dir, "actions.json")
            with open(act_file, "w", encoding="utf-8") as fh:
                json.dump({"actions": {}}, fh)
            env = {
                "PORTAL_LISTEN": "127.0.0.1:0",
                "PORTAL_DATA": tmp_dir,
                "PORTAL_REPORTS": tmp_dir,
                "PORTAL_ACTIONS": act_file,
                "PORTAL_AAP_URL": "http://127.0.0.1:9",
                "PORTAL_AAP_TOKEN": "tok",
                "PORTAL_SITE": "SITEA",
                "PORTAL_TITLE": "Site portal",
                "PORTAL_PATH": "/portal/",
                "PORTAL_ADMINS": json.dumps(["A. Rivera"]),
                "PORTAL_DEMANDS": "1",
                "PORTAL_DEMANDS_READ_GROUPS": json.dumps(["EA-Read"]),
                "PORTAL_DEMANDS_WRITE_GROUPS": json.dumps(["EA-Write"]),
            }
            cfg = sp.Config(env)

            class FakeAD:
                def has(self, role, cn, names=None):
                    return (role == "demands_read" and cn == "Reader User") or (role == "demands_write" and cn == "Writer User")

            cfg.ad_groups = FakeAD()
            portal = sp.Portal(cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
            handler = sp.make_handler(cfg, portal, os.path.join(ROOT, "roles", "site_portal_stack", "files", "static"), demands_db=st)
            srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))

            def post_as(user_cn):
                tok = portal.token(user_cn)
                req = urllib.request.Request(
                    "http://127.0.0.1:%d/api/demands/DMNDN0005200/attachments/%d/use-as-tap" % (port, att_id),
                    data=b"{}",
                    headers={
                        "Content-Type": "application/json",
                        "X-Portal-Token": tok,
                        "Origin": "https://127.0.0.1:%d" % port,
                        "Host": "127.0.0.1:%d" % port,
                        "X-SSL-Client-Verify": "SUCCESS",
                        "X-SSL-Client-S-DN": "CN=%s,O=SITEA,C=US" % user_cn,
                    },
                    method="POST",
                )
                try:
                    with urllib.request.urlopen(req, timeout=5) as r:
                        return r.status, json.loads(r.read().decode("utf-8"))
                except urllib.error.HTTPError as e:
                    return e.code, json.loads(e.read().decode("utf-8"))

            rc_read, _ = post_as("Reader User")
            self.assertEqual(rc_read, 403)
            rc_write, res_write = post_as("Writer User")
            self.assertEqual(rc_write, 201, res_write)
            self.assertEqual(res_write["rev"], 1)
            det = st.get_demand("DMNDN0005200", user_cn="Writer User", can_write=True)
            self.assertEqual(det["revisions"][0]["uploaded_by"], "Writer User")
            self.assertEqual(det["revisions"][0]["note"], "from ServiceNow attachment SN_TAP.docx")
        finally:
            os.unlink(old_db.name)

    def test_round2_labels_rich_text_xss_display_names_rename_and_publish_gate(self):
        """1.167.0 Round 2: artifact labels, safe markup + XSS, display names & @mentions, rename-ready, publish off/on."""
        import shutil
        import site_portal as sp
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import urllib.request
        import urllib.error

        # 1. Display names & @First Last -> full CN mapping
        cn_alex = "RIVERA.ALEX.M.1234567890"
        cn_pat = "O'CONNOR.PAT.J.9876543210"
        self.assertEqual(ds.display_name(cn_alex), "Alex Rivera")
        self.assertEqual(ds.display_name(cn_pat), "Pat O'Connor")
        self.assertEqual(ds.display_name("SMITH.JANE.1122334455"), "Jane Smith")
        self.assertEqual(ds.display_name("A. Rivera"), "A. Rivera")
        self.assertEqual(ds.display_name("ServiceNow sync"), "ServiceNow sync")
        mentions = ds.parse_mentions("Hey @Alex Rivera and @Pat O'Connor please review", known_users=[cn_alex, cn_pat])
        self.assertIn(cn_alex, mentions)
        self.assertIn(cn_pat, mentions)

        # 2. Safe rich-text markup + XSS defenses (never raw HTML, http(s)/mailto only)
        rendered = ds.render_safe_markup(
            "**Bold** *italic* __under__ `code` [ok](https://corp.example.mil/a) [mail](mailto:ea@corp.example.mil)\n"
            "[badjs](javascript:alert(1)) [baddata](data:text/html,hi) <script>alert(1)</script> <img src=x onerror=alert(2)>\n"
            "> Quoted line\n"
            "- item one\n- item two\n"
            "1. first\n2. second\n"
            "```\n<b>raw</b>\n```"
        )
        self.assertIn("<strong>Bold</strong>", rendered)
        self.assertIn("<em>italic</em>", rendered)
        self.assertIn("<u>under</u>", rendered)
        self.assertIn("<code>code</code>", rendered)
        self.assertIn('<a href="https://corp.example.mil/a" target="_blank" rel="noopener noreferrer">ok</a>', rendered)
        self.assertIn('<a href="mailto:ea@corp.example.mil" target="_blank" rel="noopener noreferrer">mail</a>', rendered)
        self.assertNotIn("javascript:", rendered.split("href=")[1] if "href=javascript" in rendered else "")
        self.assertNotIn('href="javascript:', rendered)
        self.assertNotIn('href="data:', rendered)
        self.assertNotIn("<script>", rendered)
        self.assertNotIn("<img ", rendered)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", rendered)
        self.assertIn("<blockquote>Quoted line</blockquote>", rendered)
        self.assertIn("<ul><li>item one</li><li>item two</li></ul>", rendered)
        self.assertIn("<ol><li>first</li><li>second</li></ol>", rendered)
        self.assertIn("<pre><code>&lt;b&gt;raw&lt;/b&gt;</code></pre>", rendered)
        # Old plain text messages still render cleanly
        self.assertEqual(ds.render_safe_markup("Plain old message."), "<p>Plain old message.</p>")

        # 3. Artifact labels (upload, change + activity log, ServiceNow TAP inference)

        db_fd, db_path = tempfile.mkstemp(suffix=".sqlite")
        os.close(db_fd)
        self.addCleanup(lambda: os.path.exists(db_path) and os.unlink(db_path))
        st = ds.DemandsStore(lambda: sqlite3.connect(db_path), default_sn_url="https://sn.corp.example.mil")
        ok, err = st.ensure_schema()
        self.assertTrue(ok, err)
        st.create_demand({"number": "DMNDN0006100", "title": "Round 2 test", "ea_lead": cn_alex}, cn_alex)
        st.apply_sn_snapshots([{
            "number": "DMNDN0006100", "short_description": "Round 2 test", "state": "Qualified",
            "sys_id": "aaaa1111bbbb2222cccc3333dddd4444", "description": "",
        }])
        # Round 3: sync stores ServiceNow state as-is and never moves portal stage or EA sub-step
        det = st.get_demand("DMNDN0006100", user_cn=cn_alex, can_write=True)
        self.assertEqual(det["demand"]["stage"], "Intake")
        self.assertEqual(det["demand"]["ea_step"], "")
        self.assertEqual(det["demand"]["sn_state"], "Qualified")
        st.apply_sn_snapshots([{
            "number": "DMNDN0006100", "short_description": "Round 2 test", "state": "Screening",
            "sys_id": "aaaa1111bbbb2222cccc3333dddd4444", "description": "",
        }])
        det2 = st.get_demand("DMNDN0006100", user_cn=cn_alex, can_write=True)
        self.assertEqual(det2["demand"]["stage"], "Intake")
        self.assertEqual(det2["demand"]["sn_state"], "Screening")

        code_a, res_a = st.add_attachment("DMNDN0006100", b"pdf-bytes", "Quote_v1.pdf", cn_alex, label="auto")
        self.assertEqual(code_a, 201)
        self.assertEqual(res_a["label"], "Quote")
        self.assertTrue(res_a["label_auto"])
        self.assertIn("quote", res_a["label_rule"])
        code_l, res_l = st.update_attachment_label("DMNDN0006100", res_a["id"], "Diagram", cn_alex)
        self.assertEqual(code_l, 200)
        self.assertEqual(res_l["label"], "Diagram")
        det3 = st.get_demand("DMNDN0006100", user_cn=cn_alex, can_write=True)
        self.assertEqual(det3["attachments"][0]["label"], "Diagram")
        self.assertFalse(det3["attachments"][0]["label_auto"])
        self.assertEqual(det3["attachments"][0]["label_rule"], "")
        self.assertTrue(any(a["kind"] == "attachment_label" and "Quote -> Diagram" in a["summary"] for a in det3["activity"]))
        _, dec_res = st.add_decision("DMNDN0006100", "Approve pilot scope.", cn_alex)

        # 4. HTTP portal test: rename-ready (portal_demands_title) and publishing off by default
        tmp_dir = tempfile.mkdtemp(prefix="dm-r2-")
        self.addCleanup(shutil.rmtree, tmp_dir, ignore_errors=True)
        act_file = os.path.join(tmp_dir, "actions.json")
        with open(act_file, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)

        env = {
            "PORTAL_LISTEN": "127.0.0.1:0",
            "PORTAL_DATA": tmp_dir,
            "PORTAL_REPORTS": tmp_dir,
            "PORTAL_ACTIONS": act_file,
            "PORTAL_AAP_URL": "http://127.0.0.1:1",
            "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_SITE": "SITEA",
            "PORTAL_TITLE": "Site portal",
            "PORTAL_PATH": "/portal/",
            "PORTAL_ADMINS": json.dumps([cn_alex]),
            "PORTAL_DEMANDS": "1",
            "PORTAL_DEMANDS_TITLE": "Intake Queue",
        }
        cfg = sp.Config(env)
        portal = sp.Portal(cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
        handler = sp.make_handler(cfg, portal, os.path.join(ROOT, "roles", "site_portal_stack", "files", "static"), demands_db=st)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))

        def call_portal(method, path, payload=None):
            tok = portal.token(cn_alex)
            data = json.dumps(payload).encode("utf-8") if payload is not None else None
            hdrs = {
                "Host": "127.0.0.1:%d" % port,
                "X-SSL-Client-Verify": "SUCCESS",
                "X-SSL-Client-S-DN": "CN=%s,O=SITEA,C=US" % cn_alex,
            }
            if method == "POST":
                hdrs["Content-Type"] = "application/json"
                hdrs["X-Portal-Token"] = tok
                hdrs["Origin"] = "https://127.0.0.1:%d" % port
            req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path), data=data, headers=hdrs, method=method)
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, r.read().decode("utf-8")
            except urllib.error.HTTPError as e:
                return e.code, e.read().decode("utf-8")

        rc_page, html_page = call_portal("GET", "/demands")
        self.assertEqual(rc_page, 200)
        self.assertIn("Intake Queue", html_page)
        self.assertIn('data-title="Intake Queue"', html_page)
        rc_pub, _body_pub = call_portal("POST", "/api/demands/DMNDN0006100/publish", {"summary": "test"})
        self.assertEqual(rc_pub, 403)

    def test_regate_mention_hyphen_and_edit_keeps_cn(self):
        tmp = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
        tmp.close()
        self.addCleanup(lambda: os.path.exists(tmp.name) and os.unlink(tmp.name))
        st = ds.DemandsStore(lambda: sqlite3.connect(tmp.name))
        self.assertTrue(st.ensure_schema()[0])
        a1, a2, rs = "RIVERA.ALEX.M.1111111111", "RIVERA.ALEX.J.2222222222", "RIVERA-SMITH.ALEX.K.3333333333"
        n = "DMNDN0006300"
        st.create_demand({"number": n, "title": "Regate mentions"}, a1)
        st.add_message(n, "hi", a2)
        st.add_message(n, "hi", rs)
        # picking "Alex Rivera-Smith" never adds "Alex Rivera"
        code, m = st.add_message(n, "ping @Alex Rivera-Smith", a2, explicit_mentions=[rs])
        self.assertEqual((code, m["mentions"]), (201, [rs]))
        # an edit keeps the chosen CN when the name is still in the text
        code, m = st.add_message(n, "ping @Alex Rivera", rs, explicit_mentions=[a1])
        self.assertEqual(m["mentions"], [a1])
        code2, m2 = st.edit_message(n, m["id"], "ping @Alex Rivera, reworded", rs)
        self.assertEqual(code2, 200, m2)
        det = st.get_demand(n, user_cn=rs)
        self.assertEqual([x for x in det["messages"] if x["id"] == m["id"]][0]["mentions"], [a1])

    def test_ambiguous_mentions_require_cn_and_return_hint(self):
        tmp = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
        tmp.close()
        self.addCleanup(lambda: os.path.exists(tmp.name) and os.unlink(tmp.name))
        st = ds.DemandsStore(lambda: sqlite3.connect(tmp.name))
        ok, err = st.ensure_schema()
        self.assertTrue(ok, err)

        cn1 = "RIVERA.ALEX.M.1111111111"
        cn2 = "RIVERA.ALEX.J.2222222222"
        cn_pat = "O'CONNOR.PAT.J.9876543210"
        st.create_demand({"number": "DMNDN0006200", "title": "Mention disambiguation"}, cn1)
        st.add_message("DMNDN0006200", "Second Alex joining.", cn2)
        st.add_message("DMNDN0006200", "Pat joining.", cn_pat)

        # Typed "@Alex Rivera" without picking a CN chip is ambiguous -> not resolved + hint
        mentions_amb = ds.parse_mentions("Hey @Alex Rivera please check", known_users=[cn1, cn2, cn_pat])
        self.assertEqual(mentions_amb, [])
        res_m, hints = ds.resolve_mentions("Hey @Alex Rivera please check", known_users=[cn1, cn2, cn_pat])
        self.assertEqual(res_m, [])
        self.assertEqual(hints, ["2 people named Alex Rivera - pick from the list"])

        code_m1, m1 = st.add_message("DMNDN0006200", "Hey @Alex Rivera please check", cn_pat)
        self.assertEqual(code_m1, 201)
        self.assertEqual(m1["mentions"], [])
        self.assertEqual(m1["mention_hints"], ["2 people named Alex Rivera - pick from the list"])

        # Picking chip with data-cn records ONLY that CN and no ambiguity hint
        code_m2, m2 = st.add_message(
            "DMNDN0006200", "Hey @Alex Rivera please check", cn_pat, explicit_mentions=[cn1],
        )
        self.assertEqual(code_m2, 201)
        self.assertEqual(m2["mentions"], [cn1])
        self.assertEqual(m2["mention_hints"], [])
        det = st.get_demand("DMNDN0006200", user_cn=cn1)
        stored_m2 = [m for m in det["messages"] if m["id"] == m2["id"]][0]
        self.assertEqual(stored_m2["mentions"], [cn1])
        self.assertNotIn(cn2, stored_m2["mentions"])

        # Unambiguous @Pat O'Connor still resolves cleanly
        res_pat, hints_pat = ds.resolve_mentions("Thanks @Pat O'Connor", known_users=[cn1, cn2, cn_pat])
        self.assertEqual(res_pat, [cn_pat])
        self.assertEqual(hints_pat, [])

    def test_alter_grant_error_names_failed_migration_table(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        db_path = os.path.join(td.name, "legacy_att.sqlite")
        # Create pre-existing demand_attachments WITHOUT the label column
        conn = sqlite3.connect(db_path)
        try:
            conn.execute(
                "CREATE TABLE demand_attachments ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, demand_number TEXT NOT NULL, message_id INTEGER NULL, "
                "file_name TEXT NOT NULL, content_type TEXT NOT NULL DEFAULT 'application/octet-stream', "
                "size_bytes INTEGER NOT NULL DEFAULT 0, sha256 TEXT NOT NULL DEFAULT '', file_bytes BLOB, "
                "uploaded_by TEXT NOT NULL DEFAULT '', uploaded_at TEXT NOT NULL DEFAULT '', "
                "source TEXT NOT NULL DEFAULT 'portal', sn_sys_id TEXT NOT NULL DEFAULT '', "
                "sn_hash TEXT NOT NULL DEFAULT '', sn_updated_on TEXT NOT NULL DEFAULT '', "
                "sn_note TEXT NOT NULL DEFAULT '', sn_removed_at TEXT NOT NULL DEFAULT '')"
            )
            conn.commit()
        finally:
            conn.close()

        class _NoAlterCur(object):
            def __init__(self, real):
                self._r = real
            def execute(self, sql, params=()):
                if str(sql).strip().upper().startswith("ALTER TABLE"):
                    raise RuntimeError(1142, "ALTER command denied to user 'portal_demands_rw'@'192.0.2.10' for table 'demand_attachments'")
                return self._r.execute(sql, params)
            def __getattr__(self, name):
                return getattr(self._r, name)

        class _NoAlterConn(object):
            def __init__(self, real):
                self.db = real
                self._r = real
            def cursor(self):
                return _NoAlterCur(self._r.cursor())
            def __getattr__(self, name):
                return getattr(self._r, name)

        store = ds.DemandsStore(
            lambda: _NoAlterConn(sqlite3.connect(db_path)),
            db_user="portal_demands_rw",
            db_name="site_reports",
        )
        ok, err = store.ensure_schema()
        self.assertFalse(ok)
        expected = (
            "SA-DEM-01: the report DB user needs ALTER on demand_attachments - "
            "GRANT ALTER ON site_reports.demand_attachments TO 'portal_demands_rw'@'%'; then Site portal - deploy"
        )
        self.assertEqual(err, expected)
        self.assertEqual(store.schema_error, expected)

    def test_round3_stage_migration_ea_step_api_and_stage_views(self):
        """1.167.0 Round 3: legacy stage -> EA sub-step migration, SA-DEM-01 on ea_step, /ea-step RBAC & audit, stage_view & sn_states."""
        fd, db_path = tempfile.mkstemp(prefix="dm-r3-mig-", suffix=".sqlite")
        os.close(fd)
        self.addCleanup(lambda: os.path.exists(db_path) and os.unlink(db_path))

        # Build a pre-Round-3 demands table (no ea_step / ea_step_done / ea_step_history_json) with all 7 old stages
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
            legacy_rows = [
                ("DMNDN0007001", "Old Intake", "Intake", {"Intake": {"by": "S. Ellis", "at": "2026-12-01T10:00:00Z"}}),
                ("DMNDN0007002", "Old First look", "First look", {"First look": {"by": "A. Rivera", "at": "2026-12-02T10:00:00Z"}}),
                ("DMNDN0007003", "Old TAP drafting", "TAP drafting", {"First look": {"by": "S. Ellis", "at": "2026-12-01T10:00:00Z"}, "TAP drafting": {"by": "A. Rivera", "at": "2026-12-03T10:00:00Z"}}),
                ("DMNDN0007004", "Old TAP review", "TAP review", {"TAP review": {"by": "M. Patel", "at": "2026-12-04T10:00:00Z"}}),
                ("DMNDN0007005", "Old Presented", "Presented", {"Presented": {"by": "J. Chen", "at": "2026-12-05T10:00:00Z"}}),
                ("DMNDN0007006", "Old Funded", "Funded", {"Funded": {"by": "J. Chen", "at": "2026-12-06T10:00:00Z"}}),
                ("DMNDN0007007", "Old Closed", "Closed", {"Closed": {"by": "S. Ellis", "at": "2026-12-07T10:00:00Z"}}),
            ]
            for num, title, stg, hist in legacy_rows:
                conn.execute(
                    "INSERT INTO demands (number, title, stage, stage_history_json, updated_by, updated_at) "
                    "VALUES (?, ?, ?, ?, 'S. Ellis', '2026-12-08T10:00:00Z')",
                    (num, title, stg, json.dumps(hist)),
                )
            conn.commit()
        finally:
            conn.close()

        # Verify SA-DEM-01 when ALTER on demands fails for ea_step
        class _DenyAlterCur(object):
            def __init__(self, real):
                self._r = real
            def execute(self, sql, params=()):
                if str(sql).strip().upper().startswith("ALTER TABLE DEMANDS"):
                    raise RuntimeError(1142, "ALTER command denied to user 'portal_rw'@'192.0.2.5' for table 'demands'")
                return self._r.execute(sql, params)
            def __getattr__(self, name):
                return getattr(self._r, name)

        class _DenyAlterConn(object):
            def __init__(self, real):
                self.db = real
                self._r = real
            def cursor(self):
                return _DenyAlterCur(self._r.cursor())
            def __getattr__(self, name):
                return getattr(self._r, name)

        denied_store = ds.DemandsStore(lambda: _DenyAlterConn(sqlite3.connect(db_path)), db_user="portal_rw", db_name="site_reports")
        ok_d, err_d = denied_store.ensure_schema()
        self.assertFalse(ok_d)
        self.assertIn("SA-DEM-01: the report DB user needs ALTER on demands", err_d)

        # Now run real migration and verify all 7 mappings
        store = ds.DemandsStore(lambda: sqlite3.connect(db_path), default_sn_url="https://sn.corp.example.mil")
        ok, err = store.ensure_schema()
        self.assertTrue(ok, err)

        expected_map = {
            "DMNDN0007001": ("", False),
            "DMNDN0007002": ("First look", False),
            "DMNDN0007003": ("TAP drafting", False),
            "DMNDN0007004": ("TAP review", False),
            "DMNDN0007005": ("Presented", False),
            "DMNDN0007006": ("Presented", True),
            "DMNDN0007007": ("Presented", True),
        }
        for num, (exp_step, exp_done) in expected_map.items():
            det = store.get_demand(num, user_cn="A. Rivera", can_write=True)
            self.assertEqual(det["demand"]["ea_step"], exp_step, num)
            self.assertEqual(det["demand"]["ea_step_done"], exp_done, num)
        self.assertIn("Presented", store.get_demand("DMNDN0007006")["demand"]["ea_step_history"])
        self.assertIn("Presented", store.get_demand("DMNDN0007007")["demand"]["ea_step_history"])

        # HTTP tests: write group moves EA sub-step (logged), read-only gets 403, servicenow_only returns 403
        tmp_dir = tempfile.mkdtemp(prefix="dm-r3-http-")
        self.addCleanup(shutil.rmtree, tmp_dir, ignore_errors=True)
        act_file = os.path.join(tmp_dir, "actions.json")
        with open(act_file, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
        log_file = os.path.join(tmp_dir, "portal.jsonl")

        class _FakeAd(object):
            def has(self, role, cn, names=None):
                if role == "demands_write":
                    return cn == "Writer.User"
                if role == "demands_read":
                    return cn in ("Reader.User", "Writer.User")
                return False

        def _start_portal(stage_view, sn_states=None):
            env = {
                "PORTAL_LISTEN": "127.0.0.1:0",
                "PORTAL_DATA": tmp_dir,
                "PORTAL_REPORTS": tmp_dir,
                "PORTAL_ACTIONS": act_file,
                "PORTAL_AAP_URL": "http://127.0.0.1:1",
                "PORTAL_AAP_TOKEN": "tok",
                "PORTAL_SITE": "SITEA",
                "PORTAL_TITLE": "Site portal",
                "PORTAL_PATH": "/portal/",
                "PORTAL_ADMINS": json.dumps(["Admin.User"]),
                "PORTAL_DEMANDS": "1",
                "PORTAL_DEMANDS_READ_GROUPS": json.dumps(["EA-Read"]),
                "PORTAL_DEMANDS_WRITE_GROUPS": json.dumps(["EA-Write"]),
                "PORTAL_DEMANDS_STAGE_VIEW": stage_view,
                "PORTAL_DEMANDS_SN_STATES": json.dumps(sn_states or []),
                "PORTAL_NETAPP": "0",
                "PORTAL_AD": "0",
                "PORTAL_WALL": "0",
                "PORTAL_OPERATIONS": "0",
            }
            cfg = sp.Config(env)
            cfg.ad_groups = _FakeAd()
            portal = sp.Portal(cfg, log=sp.Log(log_file), cache_catalog=False, start_ad=False)
            handler = sp.make_handler(cfg, portal, os.path.join(FILES, "static"), demands_db=store)
            srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            port = srv.server_address[1]
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            self.addCleanup(lambda s=srv: (s.shutdown(), s.server_close()))
            return port, portal

        def _req(port, portal, method, path, user_cn, payload=None):
            hdrs = {
                "X-SSL-Client-Verify": "SUCCESS",
                "X-SSL-Client-S-DN": "CN=%s,O=SITEA,C=US" % user_cn,
                "Host": "127.0.0.1:%d" % port,
            }
            data = None
            if method == "POST":
                hdrs["Content-Type"] = "application/json"
                hdrs["X-Portal-Token"] = portal.token(user_cn)
                hdrs["Origin"] = "https://127.0.0.1:%d" % port
                data = json.dumps(payload or {}).encode("utf-8")
            req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path), data=data, headers=hdrs, method=method)
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read().decode("utf-8"))

        custom_states = ["New", "Submitted", "Screening", "Qualified", "Approved", "Done"]
        port1, portal1 = _start_portal("servicenow_with_ea_steps", custom_states)
        code, lst = _req(port1, portal1, "GET", "/api/demands", "Reader.User")
        self.assertEqual(code, 200)
        self.assertEqual(lst["stage_view"], "servicenow_with_ea_steps")
        self.assertEqual(lst["sn_states"], custom_states)
        self.assertEqual(lst["ea_steps"], list(ds.EA_STEPS))

        # Reader cannot move EA sub-step -> 403
        code_r, _ = _req(port1, portal1, "POST", "/api/demands/DMNDN0007002/ea-step", "Reader.User", {"ea_step": "TAP drafting"})
        self.assertEqual(code_r, 403)

        # Seed Screening state for DMNDN0007002 so EA sub-step moves are permitted
        store.apply_sn_snapshots(
            [{"number": "DMNDN0007002", "short_description": "Old First look", "state": "Screening"}],
            sn_url="https://sn.corp.example.mil", interval_minutes=15, read_at="2026-12-11T09:00:00Z",
        )

        # Writer moves EA sub-step -> 200, logged in demand_activity and portal log
        code_w, res_w = _req(port1, portal1, "POST", "/api/demands/DMNDN0007002/ea-step", "Writer.User", {"ea_step": "TAP drafting"})
        self.assertEqual(code_w, 200)
        self.assertEqual(res_w["ea_step"], "TAP drafting")
        det_w = store.get_demand("DMNDN0007002", user_cn="Writer.User", can_write=True)
        self.assertEqual(det_w["demand"]["ea_step"], "TAP drafting")
        self.assertEqual(det_w["demand"]["ea_step_history"]["TAP drafting"]["by"], "Writer.User")
        self.assertTrue(any(a["kind"] == "ea_step" and "First look to TAP drafting" in a["summary"] for a in det_w["activity"]))
        with open(log_file, encoding="utf-8") as lfh:
            log_text = lfh.read()
        self.assertIn('"event": "demand_ea_step"', log_text)
        self.assertIn('"ea_step": "TAP drafting"', log_text)

        # Unknown EA sub-step -> 400
        code_bad, _ = _req(port1, portal1, "POST", "/api/demands/DMNDN0007002/ea-step", "Writer.User", {"ea_step": "Bogus"})
        self.assertEqual(code_bad, 400)

        # servicenow_only mode refuses /ea-step and /stage -> 403
        port2, portal2 = _start_portal("servicenow_only")
        code_so1, _ = _req(port2, portal2, "POST", "/api/demands/DMNDN0007002/ea-step", "Writer.User", {"ea_step": "TAP review"})
        self.assertEqual(code_so1, 403)
        code_so2, _ = _req(port2, portal2, "POST", "/api/demands/DMNDN0007002/stage", "Writer.User", {"stage": "TAP review"})
        self.assertEqual(code_so2, 403)

    def test_round3_fix_ea_step_sn_state_guard(self):
        """1.167.0 r3 fix #1: EA sub-step moves allowed only while current SN state is in demands_sn_ea_states; else 409."""
        fd, db_path = tempfile.mkstemp(prefix="dm-r3-fix1-", suffix=".sqlite")
        os.close(fd)
        self.addCleanup(lambda: os.path.exists(db_path) and os.unlink(db_path))
        store = ds.DemandsStore(lambda: sqlite3.connect(db_path), default_sn_url="https://sn.corp.example.mil")
        ok, err = store.ensure_schema()
        self.assertTrue(ok, err)
        store.create_demand({"number": "DMNDN0007201", "title": "State guard test"}, "Writer.User")
        store.apply_sn_snapshots(
            [{"number": "DMNDN0007201", "short_description": "State guard test", "state": "Screening"}],
            sn_url="https://sn.corp.example.mil", interval_minutes=15, read_at="2026-12-11T10:00:00Z",
        )

        tmp_dir = tempfile.mkdtemp(prefix="dm-r3-fix1-http-")
        self.addCleanup(shutil.rmtree, tmp_dir, ignore_errors=True)
        act_file = os.path.join(tmp_dir, "actions.json")
        with open(act_file, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)

        class _FakeAd(object):
            def has(self, role, cn, names=None):
                return role in ("demands_read", "demands_write") and cn == "Writer.User"

        def _start(ea_states=None):
            env = {
                "PORTAL_LISTEN": "127.0.0.1:0", "PORTAL_DATA": tmp_dir, "PORTAL_REPORTS": tmp_dir,
                "PORTAL_ACTIONS": act_file, "PORTAL_AAP_URL": "http://127.0.0.1:1", "PORTAL_AAP_TOKEN": "tok",
                "PORTAL_SITE": "SITEA", "PORTAL_TITLE": "Site portal", "PORTAL_PATH": "/portal/",
                "PORTAL_ADMINS": json.dumps(["Admin.User"]), "PORTAL_DEMANDS": "1",
                "PORTAL_DEMANDS_READ_GROUPS": json.dumps(["EA-Read"]),
                "PORTAL_DEMANDS_WRITE_GROUPS": json.dumps(["EA-Write"]),
                "PORTAL_DEMANDS_STAGE_VIEW": "servicenow_with_ea_steps",
                "PORTAL_NETAPP": "0", "PORTAL_AD": "0", "PORTAL_WALL": "0", "PORTAL_OPERATIONS": "0",
            }
            if ea_states is not None:
                env["PORTAL_DEMANDS_SN_EA_STATES"] = json.dumps(ea_states)
            cfg = sp.Config(env)
            cfg.ad_groups = _FakeAd()
            portal = sp.Portal(cfg, log=sp.Log(os.path.join(tmp_dir, "p.jsonl")), cache_catalog=False, start_ad=False)
            srv = ThreadingHTTPServer(("127.0.0.1", 0), sp.make_handler(cfg, portal, os.path.join(FILES, "static"), demands_db=store))
            port = srv.server_address[1]
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            self.addCleanup(lambda s=srv: (s.shutdown(), s.server_close()))
            return port, portal

        def _req(port, portal, method, path, payload=None):
            hdrs = {
                "X-SSL-Client-Verify": "SUCCESS",
                "X-SSL-Client-S-DN": "CN=Writer.User,O=SITEA,C=US",
                "Host": "127.0.0.1:%d" % port,
            }
            data = None
            if method == "POST":
                hdrs["Content-Type"] = "application/json"
                hdrs["X-Portal-Token"] = portal.token("Writer.User")
                hdrs["Origin"] = "https://127.0.0.1:%d" % port
                data = json.dumps(payload or {}).encode("utf-8")
            req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path), data=data, headers=hdrs, method=method)
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read().decode("utf-8"))

        port, portal = _start()
        c_list, lst = _req(port, portal, "GET", "/api/demands")
        self.assertEqual(c_list, 200)
        self.assertEqual(lst["sn_ea_states"], ["Screening", "Qualified"])

        # Allowed while Screening
        c1, r1 = _req(port, portal, "POST", "/api/demands/DMNDN0007201/ea-step", {"ea_step": "TAP drafting"})
        self.assertEqual(c1, 200)
        self.assertEqual(r1["ea_step"], "TAP drafting")

        # Sync moves demand to Approved -> stale drop returns 409 with exact message and does NOT change ea_step
        store.apply_sn_snapshots(
            [{"number": "DMNDN0007201", "short_description": "State guard test", "state": "Approved"}],
            sn_url="https://sn.corp.example.mil", interval_minutes=15, read_at="2026-12-11T10:15:00Z",
        )
        c2, r2 = _req(port, portal, "POST", "/api/demands/DMNDN0007201/ea-step", {"ea_step": "TAP review"})
        self.assertEqual(c2, 409)
        self.assertEqual(r2["error"], "ServiceNow moved this demand to Approved - reload")
        self.assertEqual(store.get_demand("DMNDN0007201")["demand"]["ea_step"], "TAP drafting")

        # Custom demands_sn_ea_states: allow ["Approved"], refuse ["Screening"]
        port_c, portal_c = _start(ea_states=["Approved"])
        c3, r3 = _req(port_c, portal_c, "POST", "/api/demands/DMNDN0007201/ea-step", {"ea_step": "TAP review"})
        self.assertEqual(c3, 200)
        self.assertEqual(r3["ea_step"], "TAP review")

    def test_round3_fix_servicenow_only_edit_refuses_stage_and_ea_step(self):
        """1.167.0 r3 fix #2: in servicenow_only, POST /api/demands/<num> refuses stage/ea_step with 403."""
        fd, db_path = tempfile.mkstemp(prefix="dm-r3-fix2-", suffix=".sqlite")
        os.close(fd)
        self.addCleanup(lambda: os.path.exists(db_path) and os.unlink(db_path))
        store = ds.DemandsStore(lambda: sqlite3.connect(db_path))
        store.ensure_schema()
        store.create_demand({"number": "DMNDN0007202", "title": "SN only edit test"}, "Writer.User")

        tmp_dir = tempfile.mkdtemp(prefix="dm-r3-fix2-http-")
        self.addCleanup(shutil.rmtree, tmp_dir, ignore_errors=True)
        act_file = os.path.join(tmp_dir, "actions.json")
        with open(act_file, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)

        class _FakeAd(object):
            def has(self, role, cn, names=None):
                return role in ("demands_read", "demands_write") and cn == "Writer.User"

        env = {
            "PORTAL_LISTEN": "127.0.0.1:0", "PORTAL_DATA": tmp_dir, "PORTAL_REPORTS": tmp_dir,
            "PORTAL_ACTIONS": act_file, "PORTAL_AAP_URL": "http://127.0.0.1:1", "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_SITE": "SITEA", "PORTAL_TITLE": "Site portal", "PORTAL_PATH": "/portal/",
            "PORTAL_ADMINS": json.dumps(["Admin.User"]), "PORTAL_DEMANDS": "1",
            "PORTAL_DEMANDS_READ_GROUPS": json.dumps(["EA-Read"]),
            "PORTAL_DEMANDS_WRITE_GROUPS": json.dumps(["EA-Write"]),
            "PORTAL_DEMANDS_STAGE_VIEW": "servicenow_only",
            "PORTAL_NETAPP": "0", "PORTAL_AD": "0", "PORTAL_WALL": "0", "PORTAL_OPERATIONS": "0",
        }
        cfg = sp.Config(env)
        cfg.ad_groups = _FakeAd()
        portal = sp.Portal(cfg, log=sp.Log(os.path.join(tmp_dir, "p.jsonl")), cache_catalog=False, start_ad=False)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), sp.make_handler(cfg, portal, os.path.join(FILES, "static"), demands_db=store))
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))

        def _post(path, payload):
            hdrs = {
                "X-SSL-Client-Verify": "SUCCESS",
                "X-SSL-Client-S-DN": "CN=Writer.User,O=SITEA,C=US",
                "Host": "127.0.0.1:%d" % port,
                "Content-Type": "application/json",
                "X-Portal-Token": portal.token("Writer.User"),
                "Origin": "https://127.0.0.1:%d" % port,
            }
            req = urllib.request.Request(
                "http://127.0.0.1:%d%s" % (port, path),
                data=json.dumps(payload).encode("utf-8"), headers=hdrs, method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read().decode("utf-8"))

        c1, r1 = _post("/api/demands/DMNDN0007202", {"stage": "Closed"})
        self.assertEqual(c1, 403)
        self.assertEqual(r1["error"], "stages follow ServiceNow here")
        self.assertEqual(store.get_demand("DMNDN0007202")["demand"]["stage"], "Intake")

        c2, r2 = _post("/api/demands/DMNDN0007202", {"ea_step": "Presented"})
        self.assertEqual(c2, 403)
        self.assertEqual(r2["error"], "stages follow ServiceNow here")
        self.assertEqual(store.get_demand("DMNDN0007202")["demand"]["ea_step"], "")

        # Ordinary portal field edit still succeeds
        c3, r3 = _post("/api/demands/DMNDN0007202", {"next_step": "Call vendor"})
        self.assertEqual(c3, 200)
        self.assertEqual(store.get_demand("DMNDN0007202")["demand"]["next_step"], "Call vendor")

    def test_round3_fix_migration_cas_preserves_concurrent_ea_move(self):
        """1.167.0 r3 fix #4: legacy-stage -> ea_step migration uses CAS so a concurrent EA move & history are never overwritten."""
        fd, db_path = tempfile.mkstemp(prefix="dm-r3-fix4-", suffix=".sqlite")
        os.close(fd)
        self.addCleanup(lambda: os.path.exists(db_path) and os.unlink(db_path))

        # Legacy table (pre-r3, no ea_step columns) with 1 row at stage='First look'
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
            conn.execute(
                "INSERT INTO demands (number, title, stage, stage_history_json, updated_by, updated_at) "
                "VALUES ('DMNDN0007204', 'Race row', 'First look', ?, 'S. Ellis', '2026-12-08T10:00:00Z')",
                (json.dumps({"First look": {"by": "A. Rivera", "at": "2026-12-02T10:00:00Z"}}),),
            )
            conn.commit()
        finally:
            conn.close()

        # Intercept right after legacy SELECT to simulate a concurrent EA move before Portal A's UPDATE
        raced = {"done": False}
        expected_hist = {
            "First look": {"by": "A. Rivera", "at": "2026-12-02T10:00:00Z"},
            "TAP review": {"by": "Writer.User", "at": "2026-12-11T12:00:00Z"},
        }

        class _RaceCur(object):
            def __init__(self, real):
                self._r = real
            def execute(self, sql, params=()):
                s = str(sql)
                if (
                    not raced["done"]
                    and s.strip().upper().startswith("UPDATE DEMANDS SET EA_STEP=")
                ):
                    raced["done"] = True
                    self._r.execute(
                        "UPDATE demands SET ea_step=?, ea_step_done=0, ea_step_history_json=? WHERE number='DMNDN0007204'",
                        ("TAP review", json.dumps(expected_hist)),
                    )
                return self._r.execute(sql, params)
            def __getattr__(self, name):
                return getattr(self._r, name)

        class _RaceConn(object):
            def __init__(self, real):
                self.db = real
                self._r = real
            def cursor(self):
                return _RaceCur(self._r.cursor())
            def __getattr__(self, name):
                return getattr(self._r, name)

        store = ds.DemandsStore(lambda: _RaceConn(sqlite3.connect(db_path)))
        ok, err = store.ensure_schema()
        self.assertTrue(ok, err)
        self.assertTrue(raced["done"])

        det = store.get_demand("DMNDN0007204")["demand"]
        self.assertEqual(det["ea_step"], "TAP review")
        self.assertEqual(det["ea_step_history"], expected_hist)


if __name__ == "__main__":
    unittest.main()
