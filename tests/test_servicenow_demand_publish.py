#!/usr/bin/env python3
"""Exercise urllib and a fake ServiceNow HTTP server over in-memory streams."""
import http.client
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from test_demands_store import ds, ROOT

sys.path.insert(0, os.path.join(ROOT, "roles", "servicenow", "library"))
import site_servicenow_demand_publish as pub  # noqa: E402

NUM = "DMNDN0000001"
SID = "a" * 32
OLD = "b" * 32
NEW = "c" * 32


class ServiceNow(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self):
        target = urlsplit(self.path)
        data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.calls.append((self.command, target.path, parse_qs(target.query), data))
        result = {}
        if self.command == "GET":
            if target.path == "/api/now/table/dmn_demand":
                result = [dict(number=NUM, sys_id=SID)]
            elif target.path == "/api/now/attachment":
                result = [dict(table_name="dmn_demand", table_sys_id=SID, file_name="test file.txt", sys_id=OLD)]
        elif self.command == "POST":
            result = dict(sys_id=NEW)
        self.send_response(403 if self.command == self.server.refuse else 200)
        self.end_headers()
        self.wfile.write(json.dumps({"result": result}).encode())

    do_GET = do_PATCH = do_POST = do_DELETE = reply


class Wire:
    def __init__(self, server):
        self.server = server
        self.request = io.BytesIO()
        self.output = self.request
        self.response = io.BytesIO()

    def sendall(self, data):
        self.output.write(data)

    def makefile(self, mode, *args):
        if args:
            return self.request if mode == "rb" else self.response
        self.request.seek(0)
        self.output = self.response
        ServiceNow(self, ("127.0.0.1", 1), self.server)
        return io.BytesIO(self.response.getvalue())

    def close(self):
        pass


class Publish(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "db")
        self.store = ds.DemandsStore(lambda: sqlite3.connect(path))
        self.assertTrue(self.store.ensure_schema()[0])
        self.store.create_demand(dict(number=NUM, title="Example"), "Writer")
        self.conn = sqlite3.connect(path)
        self.addCleanup(self.conn.close)
        self.conn.execute("DROP TABLE demand_publish")
        self.store = ds.DemandsStore(lambda: sqlite3.connect(path))
        self.assertTrue(self.store.ensure_schema()[0])
        _, file = self.store.add_attachment(NUM, b"example", "test file.txt", "Writer")
        self.doc = self.store.get_demand(NUM)
        self.body = dict(note="My update", send_state=True, attachments=[dict(id=file["id"], mode="replace")])
        self.doc["attachments"].append(dict(id=9, file_name="test file.txt", source="servicenow", sn_removed=False, sn_sys_id=OLD))
        self.preview = ds.publish_preview(self.doc, {"Intake": "Submitted"}, ds.DEFAULT_SN_STATES)
        self.request = ds.publish_request(self.doc, self.preview, self.body)
        self.store.publish_launch(self.request, "Writer", lambda pid: (201, {"job": 43}))
        self.params = dict(publish_id="1", sn_url="https://sn.example.mil", sn_username="user",
                           sn_password="placeholder", timeout=1, validate_certs=True, ca_path="")
        self.calls, self.refuse = [], ""
        self.enterContext(patch.object(http.client.HTTPSConnection, "connect",
                                       lambda conn: setattr(conn, "sock", Wire(self))))
        self.enterContext(patch.dict(os.environ, {"no_proxy": "*"}))

    def test_once_and_replace(self):
        result = pub.publish(self.conn, self.params)
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual([r[0] for r in self.calls], ["GET", "PATCH", "GET", "POST", "DELETE"])
        self.assertEqual(self.calls[1][1], "/api/now/table/dmn_demand/" + SID)
        self.assertEqual(json.loads(self.calls[1][3]), {"work_notes": "My update", "state": "Submitted"})
        self.assertEqual(self.calls[3][1:], ("/api/now/attachment/file",
                         dict(table_name=["dmn_demand"], table_sys_id=[SID], file_name=["test file.txt"]), b"example"))
        self.assertEqual(self.calls[4][1], "/api/now/attachment/" + OLD)
        with self.assertRaisesRegex(ValueError, "SA-SNPUB-02"):
            pub.publish(self.conn, self.params)
        self.assertEqual(len(self.calls), 5)
        self.assertTrue(self.store.publish_history(NUM)[0]["finished_at"])

    def test_add_and_unmapped(self):
        self.doc["attachments"].pop()
        preview = ds.publish_preview(self.doc, {}, [])
        request = ds.publish_request(self.doc, preview, dict(self.body, attachments=[dict(id=1, mode="add")]))
        self.store.publish_launch(request, "Writer", lambda pid: (201, {"job": 44}))
        result = pub.publish(self.conn, dict(self.params, publish_id="2"))
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual([r[0] for r in self.calls], ["GET", "PATCH", "POST"])
        self.assertEqual(json.loads(self.calls[1][3]), {"work_notes": "My update"})

    def test_replaced_since_sync(self):
        with patch(__name__ + ".OLD", "f" * 32):
            result = pub.publish(self.conn, self.params)
        self.assertEqual(result["status"], "partial")
        self.assertEqual([r[0] for r in self.calls], ["GET", "PATCH", "GET"])

    def test_upload_failed(self):
        self.refuse = "POST"
        result = pub.publish(self.conn, self.params)
        self.assertEqual(result["status"], "partial", result)
        self.assertNotIn("DELETE", [r[0] for r in self.calls])
        self.assertIn("SA-SNPUB-06", self.store.publish_history(NUM)[0]["result"][-1]["error"])

    def test_delete_failed(self):
        self.refuse = "DELETE"
        result = pub.publish(self.conn, self.params)
        self.assertEqual(result["status"], "partial", result)
        self.assertIn("SA-SNPUB-07", result["results"][-1]["error"])

    def test_check(self):
        before = self.conn.total_changes
        plan = pub.publish(self.conn, self.params, check=True)
        self.assertIn("refuses to claim", plan["msg"])
        self.assertEqual(self.conn.total_changes, before)
        self.assertFalse(self.calls)
        self.assertEqual(self.store.publish_history(NUM)[0]["status"], "queued")

    def test_state_map_and_validation(self):
        self.doc["demand"].update(stage="First look", ea_step="TAP review")
        mapping = {"First look": "Draft", "First look/TAP review": "Screening"}
        self.assertEqual(ds.publish_preview(self.doc, mapping, ds.DEFAULT_SN_STATES)["state_to"], "Screening")
        self.doc["demand"]["sn_state"] = "Approved"
        self.assertTrue(ds.publish_preview(self.doc, mapping, ds.DEFAULT_SN_STATES)["behind"])
        preview = ds.publish_preview(self.doc, {}, [])
        self.assertFalse(ds.publish_request(self.doc, preview, self.body)["state_to"])
        for bad in (dict(id=9, mode="replace"), dict(id=99, mode="add"), dict(id=1, mode="add")):
            with self.assertRaises(ValueError):
                ds.publish_request(self.doc, preview, dict(attachments=[bad]))

    def test_interrupted_job(self):
        self.store.job_states = lambda jobs: {43: "canceled"}
        self.assertEqual(self.store.publish_history(NUM)[0]["status"], "failed")
        with self.assertRaisesRegex(ValueError, "SA-SNPUB-02"):
            pub.publish(self.conn, self.params)
        self.assertFalse(self.calls)

    def test_launch_failure(self):
        self.store.publish_launch(self.request, "Writer", lambda pid: (502, {"error": "failed"}))
        first = self.store.publish_history(NUM)[0]
        self.assertEqual(first["status"], "failed")
        self.assertIn("SA-SNPUB-01", first["result"][0]["error"])

    def test_failure(self):
        self.refuse = "GET"
        self.assertEqual(pub.publish(self.conn, self.params)["status"], "failed")
        self.assertEqual(len(self.calls), 1)


if __name__ == "__main__":
    unittest.main()
