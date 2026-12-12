#!/usr/bin/env python3
"""Offline demand review pipeline, SQLite and real portal handlers with in-memory HTTP streams."""
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
import zipfile
import yaml
from pathlib import Path
from unittest.mock import patch

from test_demands_store import ds, sp, FILES, ROOT, make_docx, FakeAdGroups

sys.path.insert(0, os.path.join(ROOT, "plugins", "action"))
import site_demand_review as act  # noqa: E402
sys.path.insert(0, os.path.join(ROOT, "roles", "servicenow", "library"))
import site_servicenow_demand_sync as sync  # noqa: E402

NUM = "DMNDN0000001"
WRITER = "RIVERA.ALEX.M.1234567890"
ANSWER = dict(summary="SITEA pilot", fields=[
    dict(field="Scope", suggest="SITEA", evidence_quote="Pilot", evidence_ref="TAP 3.2 Scope"),
    dict(field="Dependencies", suggest="None", evidence_quote="None", evidence_ref="Discussion 1")],
    gaps=[dict(title="Date", detail="When?", ref="TAP 3.2")],
    risks=[dict(title="Timing", severity="low", detail="Unknown", ref="TAP 3.2")])


def archive(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for path, content in files.items():
            z.writestr(path, content)
    return out.getvalue()


class Review(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = ds.DemandsStore(lambda: sqlite3.connect(self.root / "report.db"))
        self.assertEqual(self.store.ensure_schema(), (True, ""))
        self.store.create_demand(dict(number=NUM, title="SITEA"), WRITER)
        self.params = dict(number=NUM, fields="Scope, Dependencies", job=123, actor=WRITER, limit=600000)

    def test_extract(self):
        xml = '<worksheet><row><c r="A1" t="s"><v>0</v></c><c r="B1"><v>25</v></c></row></worksheet>'
        xlsx = archive({"xl/sharedStrings.xml": "<sst><si><t>SITEA</t></si></sst>", "xl/worksheets/sheet1.xml": xml})
        self.assertIn("A1  SITEA", act.attachment("pilot.xlsx", xlsx))
        self.assertIn("25", act.attachment("pilot.xlsx", xlsx))
        ppt = archive({"ppt/slides/slide2.xml": "<s><p><r><t>Scope</t></r></p></s>"})
        self.assertIn("Slide 2\nScope", act.attachment("pilot.pptx", ppt))
        for ext in ("eml", "csv", "md", "txt"):
            self.assertEqual(act.attachment("pilot." + ext, b"Pilot\nSITEA"), "Pilot\nSITEA")
        for bad in (b"a" * 1500000, '<!DOCTYPE x [<!ENTITY a "a">]><x/>'.encode("utf-16")):
            with self.assertRaises(ValueError):
                act.attachment("pilot.xlsx", archive({"xl/worksheets/sheet1.xml": bad}))
        with patch.object(act.shutil, "which", return_value=None):
            with self.assertRaisesRegex(ValueError, "PDF reader missing in the EE"):
                act.attachment("pilot.pdf", b"pdf")
        tool = self.root / "pdftotext"
        tool.write_text("#!/bin/sh\nprintf SITEA")
        tool.chmod(0o700)
        with patch.dict(os.environ, PATH=str(self.root)):
            self.assertEqual(act.attachment("pilot.pdf", b"pdf"), "SITEA")

    def test_full_snapshot(self):
        extra = [dict(field="scope", label="Scope")]
        row = dict(number=NUM, description="a" * 33000 + "End", scope="b" * 66000 + "Last")
        parsed = sync._parse_sn_row(row, extra)
        with patch.object(sync, "fetch_demands_readonly", return_value=[parsed]):
            self.store._run(lambda conn, cur, sq: sync.sync_demands(
                conn, "https://corp.example.mil", "", "", extra_fields=extra, sync_attachments=False))
        text, _ = act.material(self.store.act_input(NUM, True))
        self.assertIn(row["description"], text)
        self.assertIn(row["scope"], text)

    def test_order_and_all_material(self):
        self.store.upload_tap(make_docx(["Old"]), NUM + ".docx", WRITER)
        raw = make_docx([("Heading1", "3.2 Scope"), "x" * 4500 + "End"], [[["y" * 1200 + "Last"]]])
        self.store.upload_tap(raw, NUM + ".docx", WRITER)
        self.assertIn("Last", act.attachment("pilot.docx", raw))
        snap = dict(number=NUM, description="Description here", extra_fields=[dict(field="type", label="Type", value="Pilot")])
        self.store.apply_sn_snapshots([snap])
        self.store.add_attachment(NUM, b"Letter", "pilot.eml", WRITER)
        self.store.add_attachment(NUM, b"image", "pilot.png", WRITER)
        self.store.add_message(NUM, "Answer", WRITER)
        text, src = act.material(self.store.act_input(NUM, True))
        self.assertNotIn("Old", text)
        self.assertIn("pilot.png - not read (picture)", src["unread"][0])
        sequence = ["TAP 3.2 Scope", "End", "Last", "Description here", "Pilot", "Letter", "by Alex Rivera\nAnswer"]
        self.assertEqual(sorted(sequence, key=text.index), sequence)
        digest = self.store.act_input(NUM)["input_hash"]
        self.store.apply_sn_snapshots([snap])
        self.assertEqual(digest, self.store.act_input(NUM)["input_hash"])
        self.ready()
        self.assertEqual(self.store.act_queue(5), ([], 0))
        self.assertEqual(self.store.act_queue(5, NUM), ([NUM], 0))
        self.assertEqual(self.store.list_demands()["demands"][0]["act_status"], "Ready")
        self.store.apply_sn_snapshots([dict(snap, description="Changed")])
        self.assertEqual(self.store.list_demands()["demands"][0]["act_status"], "Outdated")
        self.assertEqual(self.store.act_queue(5), ([NUM], 0))
        self.ready()
        self.store.upload_tap(raw, NUM + ".docx", WRITER)
        self.assertEqual(self.store.list_demands()["demands"][0]["act_status"], "Outdated")

    def test_cap_and_split(self):
        for n in ("DMNDN0000003", "DMNDN0000002"):
            self.store.create_demand(dict(number=n, title="Pilot"), WRITER)
        self.store.add_message(NUM, "SITEA", WRITER)
        self.assertEqual(self.store.act_queue(1), (["DMNDN0000003"], 2))
        with self.assertRaises(ValueError):
            self.store.act_queue(1, NUM + "\n")
        text = "SITEA" * 90
        parts = act.questions(text, 71)
        self.assertEqual(len(parts), 7)
        self.assertEqual("".join(p["evidence"] for p in parts), text)
        facts, unread = act.combine({"1": dict(ran=True, raw="TAP 3.2"), "2": dict(ran=False, reason="timeout")})
        self.assertIn("TAP 3.2", facts)
        self.assertIn("Part 2", unread[0])

    def ready(self):
        prep = act.step(self.store, dict(self.params, op="prepare"))
        outcome = act.step(self.store, dict(self.params, op="answer", rid=prep["rid"], ran=True, raw="\x60\x60\x60json\n" +
                           json.dumps(ANSWER) + "\n\x60\x60\x60", retry=False, model="ACT", unread=[]))
        self.assertTrue(outcome["ready"])
        return prep["rid"]

    def test_retry_and_retention(self):
        rid = act.step(self.store, dict(self.params, op="prepare"))["rid"]
        a = dict(self.params, op="answer", rid=rid, ran=True, raw="{}", retry=False, model="ACT", unread=["Part 3"])
        self.assertTrue(act.step(self.store, a)["again"])
        self.assertFalse(act.step(self.store, dict(a, retry=True))["ready"])
        r = self.store.get_demand(NUM)["act_review"]
        self.assertEqual([e["status"] for e in self.store.review_events(0)], ["act_running", "act_failed"])
        self.assertEqual(r["status"], "failed")
        self.assertIn("two attempts", r["error"])
        self.assertEqual(r["sources"]["unread"], ["Part 3"])
        for _ in range(6):
            self.ready()
        self.assertEqual(self.store._run(lambda c, cur, sq: cur.execute("SELECT COUNT(*) FROM demand_act_reviews").fetchone()[0]), 5)
        with self.assertRaises(ValueError):
            act.parse(dict(ANSWER, risks=[dict(ANSWER["risks"][0], severity="other")]), ["Scope", "Dependencies"])

    def test_portal(self):
        rid = self.ready()
        acts = self.root / "actions.json"
        acts.write_text(json.dumps(yaml.safe_load((Path(FILES) / "actions.yml").read_text())))
        cfg = sp.Config(dict(PORTAL_DATA=str(self.root), PORTAL_REPORTS=str(self.root),
                             PORTAL_ACTIONS=str(acts), PORTAL_DEMANDS="1", PORTAL_NETAPP="0",
                             PORTAL_DEMANDS_READ_GROUPS=["Read"], PORTAL_DEMANDS_WRITE_GROUPS=["Write"]))
        cfg.ad_groups = FakeAdGroups({"demands_read": {"Jo Chen"}, "demands_write": {WRITER}})
        cfg.ad_groups.last = None
        portal = sp.Portal(cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
        handler = sp.make_handler(cfg, portal, Path(FILES) / "static", demands_db=self.store)

        def request(user, suffix="", payload=None):
            req = object.__new__(handler)
            req.path = "/api/demands/" + NUM + suffix
            req.command = "POST" if suffix else "GET"
            data = json.dumps(payload or {}).encode()
            req.headers = {"X-Forwarded-Proto": "https", sp.VERIFY_HEADER: "SUCCESS", sp.DN_HEADER: "CN=" + user,
                           "Host": "corp.example.mil", "Origin": "https://corp.example.mil", "Content-Type": "application/json",
                           "Content-Length": str(len(data)), "X-Portal-Token": portal.token(user)}
            req.client_address = ("192.0.2.1", 1234)
            req.request_version, req.requestline = "HTTP/1.0", req.command + " " + req.path
            req.wfile, req.rfile = io.BytesIO(), io.BytesIO(data)
            getattr(req, "do_" + req.command)()
            headers, body = req.wfile.getvalue().split(b"\r\n\r\n", 1)
            return int(headers.split()[1]), body

        self.assertEqual(request("Outsider")[0], 403)
        self.assertFalse(json.loads(request("Jo Chen")[1])["can_write"])
        for user in ("Jo Chen", "Outsider"):
            for action in ("/act-run", "/act-decide"):
                self.assertEqual(request(user, action)[0], 403)
        def aap(method, path, body=None):
            if method == "POST":
                self.assertEqual(path, "job_templates/10/launch/")
                self.assertEqual(body["extra_vars"], {"demands_act_only": NUM, "portal_requested_by": WRITER})
                return 201, {"job": 45}
            return 200, dict(name="ServiceNow - demand sync", playbook="playbooks/servicenow_demand_sync.yml",
                             ask_variables_on_launch=True, inventory=1)
        portal.aap.ids["demand_act_review"] = (10, "")
        with patch.object(portal.aap, "call", side_effect=aap), patch.object(portal, "refresh"):
            self.assertEqual(portal.launch("Jo Chen", "192.0.2.1", "demand_act_review", {"demands_act_only": NUM})[0], 403)
            code, result = request(WRITER, "/act-run")
            self.assertEqual(code, 201, result)
            self.assertEqual(json.loads(result)["job_id"], 45)
        decision = dict(review_id=rid, fields=["Scope"], decision="accept", value="forged")
        self.assertEqual(request(WRITER, "/act-decide", decision)[0], 200)
        self.assertEqual(request(WRITER, "/act-decide", decision)[0], 409)
        self.assertEqual(request(WRITER, "/act-decide", dict(decision, fields=["Dependencies"], decision="dismiss"))[0], 200)
        doc = json.loads(request("Jo Chen")[1])
        self.assertEqual(doc["ea_fields"]["Scope"]["value"], "SITEA")
        self.assertNotIn("Dependencies", doc["ea_fields"])
        self.assertIn("act_accept", [a["kind"] for a in doc["activity"]])


if __name__ == "__main__":
    unittest.main()
