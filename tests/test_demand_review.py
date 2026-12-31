#!/usr/bin/env python3
"""Offline demand review pipeline, SQLite and real portal handlers with in-memory HTTP streams."""
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import unittest
import zipfile
import yaml
import time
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

    def test_launch_selector(self):
        tasks = yaml.safe_load((Path(ROOT) / "playbooks/servicenow_demand_sync.yml").read_text())[0]["tasks"]
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["ansible.builtin.include_role"]["tasks_from"], "demand_sync.yml")
        self.assertNotIn("when", tasks[0])

    def test_sync_credentials(self):
        tasks = yaml.safe_load((Path(ROOT) / "roles/servicenow/tasks/demand_sync.yml").read_text())
        args = next(t["site_servicenow_demand_sync"] for t in tasks if "site_servicenow_demand_sync" in t)
        for arg, key in zip(("sn_url", "sn_username", "sn_password", "host", "user", "password"),
                            ("SN_HOST", "SN_USERNAME", "SN_PASSWORD", "REPORT_DB_HOST", "REPORT_DB_USER", "REPORT_DB_PASSWORD")):
            self.assertIn("lookup('ansible.builtin.env', '%s')" % key, args[arg])

    def test_word_secret_table(self):
        raw = make_docx(["Pilot prose"], [[["account", "password"], ["service", "swordfish"]], [["Region", "North"]]])
        withheld = "[table withheld: it mentions a password, token, key or other secret]"
        text = act.attachment("TAP", raw, tap=True)
        context = sp.ask_act.demand_context({"tap": ds.extract_docx(raw, full=True)})
        for text in (text, "\n".join(context[1])):
            self.assertNotIn("swordfish", text)
            self.assertNotIn("account", text)
            self.assertIn(withheld, text)
            self.assertIn("Pilot prose", text)
            self.assertIn("North", text)
        self.assertNotIn("swordfish", act.attachment("plan.docx", raw))
        self.assertIn("Region | North", act.attachment("plan.docx", raw))

    def test_secret_table_gate12(self):
        ask = sp.ask_act
        for header in ("Key", "Encryption Key", "SSH-key", "EncryptionKey"):
            raw = make_docx(["Prose"], [[["Account", header], ["svc", "swordfish"]]])
            self.assertNotIn("swordfish", act.attachment("TAP", raw, tap=True), header)
            self.assertNotIn("swordfish", act.attachment("plan.docx", raw), header)
        for header in ("Key milestones", "Monkey"):
            self.assertIn("swordfish", act.attachment("plan.docx", make_docx([], [[["Account", header], ["svc", "swordfish"]]])))
        cached = "Intro\naccount | password\nservice | swordfish\nRegion | North"
        for name in ("plan.docx", "TAP"):
            self.assertNotIn("swordfish", ask.scrub_attachment(name, cached))
        self.assertIn("Region | North", ask.scrub_attachment("plan.docx", "Intro\n\nRegion | North"))
        long_rows = [["Account", "Note"]] + [["svc%d" % i, "ok"] for i in range(198)] + [["password", "swordfish"]]
        text = "\n".join(ask.tap_lines([{"heading": "", "blocks": [{"type": "table", "rows": long_rows}]}]))
        self.assertNotIn("swordfish", text)
        self.assertNotIn("svc1 ", text)
        self.assertEqual(ask.tap_table([[None], [1, "x"]]), ["", "1 | x"])
        self.assertEqual(ask.tap_table(1), [])
        self.assertEqual(list(ask.tap_lines([None, {"blocks": [None, {"type": "p"}]}])), ["TAP Introduction", "TAP Introduction", ""])

    def test_nested_text(self):
        ppt = archive({"ppt/slides/slide1.xml": "<s><p><p><t>once</t></p></p></s>"})
        self.assertEqual(act.attachment("a.pptx", ppt).count("once"), 1)
        slide = ('<s xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:o="urn:other">'
                 '<a:p><a:t>one</a:t><o:t>ignore</o:t><a:t>two</a:t></a:p></s>')
        self.assertEqual(act.attachment("a.pptx", archive({"ppt/slides/slide1.xml": slide})), "Slide 1\nonetwo")
        sheet = archive({"xl/worksheets/sheet1.xml": "<s><c><c><t>once</t></c></c></s>"})
        self.assertEqual(act.attachment("a.xlsx", sheet).count("once"), 1)
        doc = make_docx(raw_xml=b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                            b'<w:body><w:tbl><w:tr><w:tc><w:p><w:p><w:t>once</w:t></w:p></w:p></w:tc></w:tr>'
                            b'</w:tbl></w:body></w:document>')
        self.assertEqual(act.attachment("a.docx", doc).count("once"), 1)

    def test_expanded_cap(self):
        sheet = archive({"xl/sharedStrings.xml": "<sst><si><t>" + "x"*100 + "</t></si></sst>",
                         "xl/worksheets/sheet1.xml": '<s>' + '<c t="s"><v>0</v></c>'*12 + '</s>'})
        self.store.add_attachment(NUM, sheet, "a.xlsx", WRITER)
        with patch.object(act.ds, "MAX_DOCX_UNCOMPRESSED", 512):
            text, src = act.material(self.store.act_input(NUM, True))
        self.assertEqual(len(text.split("\n", 1)[1]), 512)
        self.assertIn("truncated at 512 chars", src["unread"][0])

    def test_text_cache_reader_retry_and_manual_reuse(self):
        self.store.add_attachment(NUM, b"pdf", "plan.pdf", WRITER)
        self.store.add_attachment(NUM, b"Notes", "notes.txt", WRITER)
        task = dict(op="text", limit=1)
        with patch.object(act.shutil, "which", return_value=None):
            self.assertEqual(act.step(self.store, task)["processed"], 1)
            self.assertEqual(act.step(self.store, task)["processed"], 1)
            self.assertFalse(act.step(self.store, task)["changed"])
            self.ready()
            self.assertFalse(self.store.act_input(NUM)["changed"])
        with patch.object(act.shutil, "which", return_value="pdftotext"), patch.object(
                act, "pdf_text", return_value="PDF body") as reader:
            self.assertTrue(self.store.act_input(NUM)["changed"])
            self.assertEqual(act.step(self.store, task)["processed"], 1)
            self.assertFalse(act.step(self.store, task)["changed"])
            prep = act.step(self.store, dict(self.params, op="prepare"))
            self.assertIn("PDF body", prep["evidence"])
            self.assertIn("Notes", prep["evidence"])
            reader.assert_called_once()
        self.assertEqual(act.extract_text("a.png", b"bytes")[0], "no_text")
        self.assertEqual(act.extract_text("a.zip", b"bytes")[0], "unsupported")
        self.assertEqual(act.extract_text("a.txt", b"", "Exceeds total limit")[0], "too_big")
        self.assertEqual(act.extract_text("a.docx", b"broken")[0], "failed")
        self.assertEqual(act.extract_text("a.txt", b"  ")[0], "no_text")

    def test_attachment_redaction_before_cache_and_send(self):
        files = {"sample.csv": "account,password\nservice,swordfish",
                 "required.csv": "account,Password (required)\nservice,swordfish",
                 "semicolon.csv": "account;password\nservice;swordfish",
                 "tabs.tsv": "account\tAPI_KEY\nservice\tswordfish",
                 "table.txt": "account|private key\nservice|swordfish",
                 "notes.txt": "DB_PASSWORD=swordfish\npostgresql://user:swordfish@db/test\nDOB: 2001-02-28\nPilot notes",
                 "keys.csv": 'account,secret,token\nservice,"swordfish,1",swordfish',
                 "mixed.tsv": "account\tpassword\tnotes, detail\nservice, Alex\tswordfish\tpilot",   # gate 3
                 "single.csv": "password\nswordfish", "single.tsv": "password\nswordfish",              # gate 4
                 "odd.csv": "notes, detail;account;password\npilot;Alex;swordfish",
                 "plain.csv": '"account","notes"\n"service","pilot"',
                 "multi.csv": '"account\nname",password\nservice,swordfish',   # gate 5
                 "wide.csv": ",".join("col%d" % i for i in range(310)) + ",password\n" + "x," * 310 + "swordfish",   # gate 6
                 "words.csv": "project,notes\nSITEA,Tokenization pilot study\nSITEB,pilot",
                 "sep.csv": "sep=;\naccount;password\nAlex;swordfish",                          # gate 7
                 "quote.csv": '"account" ,"password"\nAlex,swordfish'}
        for name, body in files.items():
            self.assertEqual(self.store.add_attachment(NUM, body.encode(), name, WRITER)[0], 201)
        self.assertEqual(self.store.cache_attachment_text(act.extract_text), len(files))
        with closing(sqlite3.connect(self.root / "report.db")) as db, db:
            cached = dict(db.execute("SELECT file_name,text FROM demand_attachment_text WHERE status='read'"))
            self.assertEqual(set(cached), set(files))
            self.assertIn("Pilot notes", cached["notes.txt"])
            for name in files:                                  # gate 4: a table naming a secret column is withheld whole
                if name not in ("notes.txt", "plain.csv"):   # gate 7: words.csv mentions "token" - withheld, safe side
                    self.assertEqual(sp.ask_act.WITHHELD, cached[name].strip(), name)
            self.assertIn('"service","pilot"', cached["plain.csv"])
            self.assertNotIn("swordfish", str(cached))
            self.assertNotIn("2001-02-28", str(cached))
            db.executemany("UPDATE demand_attachment_text SET text=? WHERE file_name=?",
                           [(body, name) for name, body in files.items()])
        detail = self.store.get_demand(NUM)
        self.store.attachment_text(NUM, detail["attachments"])
        ask = sp.ask_act
        preview = ask.preview(ask.Config({}), "check", ask.demand_context(detail))
        review, _ = act.material(self.store.act_input(NUM, full=True, cached=True))
        for text in (preview["text"], review):
            self.assertIn("service", text)
            self.assertNotIn("swordfish", text)
            self.assertNotIn("2001-02-28", text)

    def test_xlsx_secret_columns(self):
        sheet = ('<worksheet><row><c r="A1"><t>account</t></c><c r="B1"><t>Password (required)</t></c></row>'
                 '<row><c r="A2"><t>service</t></c><c r="B2"><t>swordfish</t></c></row></worksheet>')
        raw = archive({"xl/worksheets/sheet1.xml": sheet})
        name = "accounts.xlsx"
        extracted = act.attachment(name, raw)
        self.assertIn("swordfish", extracted)
        for text in (act.extract_text(name, raw)[1], sp.ask_act.scrub_attachment(name, extracted)):
            self.assertEqual(sp.ask_act.WITHHELD, text.strip())   # 1.176.0 gate 7: a sheet naming a secret is withheld whole
            self.assertNotIn("swordfish", text)

    def test_xlsx_spelled_secret_headers(self):                     # gate 8
        for header in ("API Key", "Authorization", "Cookie", "PrivateKey", "api.key", "pass_word", "Pass-Word", "x-api_key"):
            sheet = ('<worksheet><row><c r="A1"><t>account</t></c><c r="B1"><t>%s</t></c></row>'
                     '<row><c r="A2"><t>Alex</t></c><c r="B2"><t>swordfish</t></c></row></worksheet>' % header)
            raw = archive({"xl/worksheets/sheet1.xml": sheet})
            for text in (act.extract_text("accounts.xlsx", raw)[1],
                         sp.ask_act.scrub_attachment("accounts.xlsx", act.attachment("accounts.xlsx", raw))):
                self.assertNotIn("swordfish", text, header)

    def test_pdf_pipe(self):
        tool = self.root / "pdftotext"
        tool.write_text("#!/bin/sh\ntest -p /dev/stdout || exit 1\nexec yes x")
        tool.chmod(0o700)
        self.store.add_attachment(NUM, b"pdf", "a.pdf", WRITER)
        with patch.dict(os.environ, PATH=str(self.root)), patch.object(act.ds, "MAX_DOCX_UNCOMPRESSED", 64):
            text, src = act.material(self.store.act_input(NUM, True))
        self.assertIn("PDF text cut at 64 chars", src["unread"][0])
        self.assertEqual(len(text.split("\n", 1)[1]), 64)

    def test_bad_model_answer(self):
        filters = act.load("alarms", "plugins/filter/vmware_alarm_filters.py")
        raw = json.dumps(dict(items=[dict(id=NUM, estimate_days="1e999", confidence=float("inf"))]))
        item = filters.act_analysis_parse(raw)["by_id"][NUM]
        self.assertIsNone(item["estimate_days"])
        self.assertIsNone(item["confidence"])
        rid = act.step(self.store, dict(self.params, op="prepare"))["rid"]
        for retry in (False, True):
            act.step(self.store, dict(self.params, op="answer", rid=rid, ran=True, raw=raw, retry=retry, model="", unread=[]))
        failed = self.store.get_demand(NUM)["act_review"]
        self.assertEqual(failed["status"], "failed")
        self.assertIn("summary: missing", failed["error"])
        self.params["number"] = "DMNDN0000002"
        self.store.create_demand(dict(number=self.params["number"], title="Next"), WRITER)
        self.ready()
        self.assertEqual(self.store.get_demand(self.params["number"])["act_review"]["status"], "ready")

    def test_cancelled(self):
        with patch.object(ds, "utc_now", return_value="2026-01-01T00:00:00.000000Z"):
            act.step(self.store, dict(self.params, op="prepare", timeout=60))
        with patch.object(ds, "utc_now", return_value="2026-01-01T00:12:00.000000Z"):
            self.assertEqual(self.store.get_demand(NUM)["act_review"]["status"], "running")
            self.assertEqual(self.store.act_queue(1), ([], 0))
        with patch.object(ds, "utc_now", return_value="2026-01-01T00:12:01.000000Z"):
            review = self.store.get_demand(NUM)["act_review"]
            self.assertEqual(review["status"], "failed")
            self.assertEqual(review["error"], "The job stopped before ACT answered")
            self.assertEqual(self.store.act_queue(1), ([NUM], 0))

    def test_stale(self):
        decision = dict(review_id=self.ready(), fields=["Scope"], decision="accept")
        self.store.apply_sn_snapshots([dict(number=NUM, description="Changed")])
        self.assertEqual(self.store.decide_review(NUM, decision, WRITER),
                         (409, {"error": "The TAP or ServiceNow description changed since this review - run ACT review again."}))
        self.assertEqual(self.store.decide_review(NUM, dict(decision, decision="dismiss"), WRITER)[0], 200)

    def test_regate_hash_is_material_only_and_pdf_reader_requeues(self):
        """re-gate: the portal (no pdftotext) and the EE (pdftotext) agree on the hash; a review that could not read a
        PDF is asked again once the EE has the reader, a failed reader is not asked again every run"""
        self.store.add_attachment(NUM, b"%PDF-1.4", "quote.pdf", WRITER, "application/pdf")
        with patch.object(ds.shutil, "which", return_value=None):
            portal = self.store.act_input(NUM)["input_hash"]
        with patch.object(ds.shutil, "which", return_value="/usr/bin/pdftotext"):
            self.assertEqual(self.store.act_input(NUM)["input_hash"], portal)
        rid = self.store.start_review(NUM, 7, portal, {"read": [], "unread": ["quote.pdf - PDF reader missing in the EE"]})
        self.store.finish_review(NUM, rid, "m", ANSWER)
        with patch.object(ds.shutil, "which", return_value=None):
            self.assertFalse(self.store.act_input(NUM)["changed"])
        with patch.object(ds.shutil, "which", return_value="/usr/bin/pdftotext"):
            self.assertTrue(self.store.act_input(NUM)["changed"])
        # re-gate 2: a file NAMED like the note is not the note - no endless requeue
        rid = self.store.start_review(NUM, 9, portal, {"read": [], "unread": ["PDF reader missing.pdf - not read: PDF reader failed"]})
        self.store.finish_review(NUM, rid, "m", ANSWER)
        with patch.object(ds.shutil, "which", return_value="/usr/bin/pdftotext"):
            self.assertFalse(self.store.act_input(NUM)["changed"])
        rid = self.store.start_review(NUM, 8, portal, {"read": [], "unread": ["quote.pdf - PDF reader failed"]})
        self.store.finish_review(NUM, rid, "m", ANSWER)
        with patch.object(ds.shutil, "which", return_value="/usr/bin/pdftotext"):
            self.assertFalse(self.store.act_input(NUM)["changed"])

    def test_regate_parts_get_time(self):
        start = "2026-01-01T00:00:00.000000Z"
        with patch.object(ds, "utc_now", return_value="2026-01-01T00:17:00.000000Z"):
            self.assertTrue(ds.DemandsStore._review_expired(start, {"model_timeout": 180}))
            self.assertFalse(ds.DemandsStore._review_expired(start, {"model_timeout": 180, "parts": 3}))
        with patch.object(ds, "utc_now", return_value="2026-01-01T00:34:01.000000Z"):
            self.assertTrue(ds.DemandsStore._review_expired(start, {"model_timeout": 180, "parts": 3}))

    def test_regate_repeated_shared_string(self):
        import time
        cells = "".join('<c r="A%d" t="s"><v>0</v></c>' % i for i in range(1, 3001))
        xlsx = archive({"xl/sharedStrings.xml": "<sst><si><t>" + " " * 200000 + "SITEA</t></si></sst>",
                        "xl/worksheets/sheet1.xml": "<worksheet><row>" + cells + "</row></worksheet>"})
        began = time.monotonic()
        try:
            act.attachment("big.xlsx", xlsx)
        except ValueError:
            pass                                          # the text cap may stop it - quickly
        self.assertLess(time.monotonic() - began, 5)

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
        wrong = dict(ANSWER, risks=[dict(ANSWER["risks"][0], severity="other")])
        self.assertEqual(act.parse(wrong, ["Scope", "Dependencies"]), dict(ANSWER, risks=[]))

    def test_review_answers(self):
        first, second = ANSWER["fields"]
        gap, risk = ANSWER["gaps"][0], ANSWER["risks"][0]
        only_second = dict(ANSWER, fields=[second])
        no_gaps, no_risks = dict(ANSWER, gaps=[]), dict(ANSWER, risks=[])
        empty = dict(ANSWER, fields=[], gaps=[], risks=[])
        quoted = dict(gap, quote=" Pilot,} ")
        conflict = dict(quoted, quote2="All sites", ref2="Discussion 2")
        valid = dict(ANSWER, gaps=[gap, quoted, conflict], risks=[dict(risk, severity="high"),
                     dict(risk, severity="medium", quote="Pilot"), dict(conflict, severity="low")])
        keys_error = "expected summary, fields, gaps and risks"
        # Each answer has an exact result (or a fixed refusal) and omission counts.
        cases = [
            (ANSWER, ANSWER, {}),
            (valid, valid, {}),
            (empty, empty, {}),
            ('Example {}. ```json\n' + json.dumps(valid)[:-1] + ',}\n```', valid, {}),
            (dict(ANSWER, fields=[dict(first, quote2="Pilot", ref2="TAP 2"), second]), only_second,
             {"fields": {"keys": 1}}),
            (dict(ANSWER, fields=["Scope", second]), only_second, {"fields": {"object": 1}}),
            (dict(ANSWER, fields=[dict(field="Scope"), second]), only_second, {"fields": {"missing": 1}}),
            (dict(ANSWER, fields=[dict(first, quote="Pilot"), second]), only_second, {"fields": {"keys": 1}}),
            (dict(ANSWER, fields=[dict(first, suggest=12), second]), only_second, {"fields": {"invalid": 1}}),
            (dict(ANSWER, fields=[dict(first, suggest=1.5), second]), only_second, {"fields": {"invalid": 1}}),
            (dict(ANSWER, fields=[dict(first, field=[]), second]), only_second, {"fields": {"invalid": 1}}),
            (dict(ANSWER, fields=[dict(first, evidence_quote="  "), second]), only_second, {"fields": {"empty": 1}}),
            (dict(ANSWER, fields=[dict(first, field=" Scope "), second]), only_second, {"fields": {"unknown": 1}}),
            (dict(ANSWER, fields=[first, second, dict(first, suggest="Other")]), only_second, {"fields": {"duplicate": 2}}),
            (dict(ANSWER, fields=[first, first, first]), dict(ANSWER, fields=[]), {"fields": {"duplicate": 3}}),
            (dict(ANSWER, fields=[dict(first, suggest=False), second, first]), only_second,
             {"fields": {"invalid": 1, "duplicate": 1}}),
            (dict(ANSWER, fields=[dict(first, suggest="\ud800"), second]), only_second, {"fields": {"invalid": 1}}),
            (dict(ANSWER, gaps=[dict(gap, note="Extra")]), no_gaps, {"gaps": {"keys": 1}}),
            (dict(ANSWER, gaps=[dict(title="Date", detail="When?", source="TAP 1")]), no_gaps, {"gaps": {"missing": 1}}),
            (dict(ANSWER, gaps=[dict(quoted, ref2="TAP 2")]), no_gaps, {"gaps": {"keys": 1}}),
            (dict(ANSWER, gaps=[dict(conflict, ref2="")]), no_gaps, {"gaps": {"empty": 1}}),
            (dict(ANSWER, gaps=[dict(conflict, quote2="\udfff")]), no_gaps, {"gaps": {"invalid": 1}}),
            (dict(ANSWER, risks=[dict(risk, severity="High")]), no_risks, {"risks": {"invalid": 1}}),
            (dict(ANSWER, risks=[dict(risk, severity=" medium ")]), no_risks, {"risks": {"invalid": 1}}),
            (dict(ANSWER, risks=[dict(risk, severity="urgent")]), no_risks, {"risks": {"invalid": 1}}),
            (dict(ANSWER, risks=[dict(risk, title="\ud800")]), no_risks, {"risks": {"invalid": 1}}),
            (dict(ANSWER, fields=[first, first], gaps=[False], risks=[None, {}]), empty,
             {"fields": {"duplicate": 2}, "gaps": {"object": 1}, "risks": {"object": 1, "missing": 1}}),
            (dict(message=ANSWER, gaps=[], risks=[], answer=empty), ANSWER, {}),
            (dict(message=0, answer=dict(content=dict(summary=ANSWER))), ANSWER, {}),
            (dict(message=dict(answer=dict(content=dict(summary=ANSWER)))), keys_error, {}),
            (dict(message="Draft", answer=ANSWER, summary=ANSWER), "No JSON object in answer", {}),
            (dict(summary="Pilot", risks=[risk]), "No JSON object in answer", {}),
            (dict(ANSWER, message=empty), keys_error, {}),
            (dict(ANSWER, summary="\ud800"), "invalid text encoding", {}),
            (dict(ANSWER, summary=" "), "summary: empty", {}),
            (dict(ANSWER, gaps=None), "gaps: expected a list", {}),
            ('{"private-answer":}', "invalid JSON at character 19", {}),
        ]
        for index, (raw, expected, counts) in enumerate(cases):
            with self.subTest(case=index):
                omitted = {}
                if isinstance(expected, str):
                    with self.assertRaises(ValueError) as caught:
                        act.parse(raw, ["Scope", "Dependencies"], omitted=omitted)
                    self.assertEqual(act.schema.rule(caught.exception), expected)
                else:
                    parsed = act.parse(raw, ["Scope", "Dependencies"], omitted=omitted)
                    self.assertEqual(json.dumps(parsed), json.dumps(expected))
                self.assertEqual(omitted, counts)

    def test_review_omissions(self):
        first, second = ANSWER["fields"]
        bad = [("object", "Scope"), ("missing", dict(field="Scope", suggest="Pilot", evidence_ref="TAP 1")),
               ("unknown", dict(first, field="private-answer"))]
        for value in ("", "  ", None, True, False, [], {"text": "Pilot"}, "\ud800"):
            bad.append(("empty" if value in ("", "  ", None) else "invalid", dict(first, evidence_quote=value)))
        for reason, row in bad:
            with self.subTest(row=row):
                raw = dict(ANSWER, fields=[second, row])
                omitted = {}
                self.assertEqual(act.parse(json.dumps(raw), ["Scope", "Dependencies"], omitted=omitted),
                                 dict(ANSWER, fields=[second]))
                self.assertEqual(omitted, {"fields": {reason: 1}})

    def test_review_finding_omissions(self):
        for group in ("gaps", "risks"):
            base = ANSWER[group][0]
            quote = dict(quote="Pilot")
            full = dict(quote, quote2="All sites", ref2="Discussion 2")
            for extra in (dict(note="Check scope"), dict(full, quote=" "), dict(full, quote=None),
                          dict(full, quote2=[]), dict(full, ref2=False), dict(full, ref2=""),
                          dict(quote, ref2="Discussion 2"), dict(quote, quote2="All sites"),
                          dict(quote2="All sites", ref2="Discussion 2"), dict(full, ref2=2)):
                with self.subTest(group=group, extra=extra):
                    raw = dict(ANSWER, **{group: [dict(base, **extra)]})
                    self.assertEqual(act.parse(raw, ["Scope", "Dependencies"])[group], [])

    def test_review_groups(self):
        names = ["Scope", "Dependencies"]
        with self.assertRaises(act.schema.ReviewError):
            act.parse(dict(ANSWER, confidence=0.9), names)
        for group in ("risks", "fields", "gaps"):
            for missing in (True, False):
                with self.subTest(group=group, missing=missing), self.assertRaises(act.schema.ReviewError):
                    raw = dict(ANSWER, **{group: None})
                    if missing:
                        del raw[group]
                    act.parse(raw, names)

    def test_review_preserves_order_and_quotes(self):
        risk = dict(ref2="Discussion 2", quote2="All sites", quote=" Pilot\nphase 1 ", **ANSWER["risks"][0])
        raw = json.dumps(dict(risks=[risk], **{k: ANSWER[k] for k in ("gaps", "summary", "fields")}))
        omitted = {}
        parsed = act.parse(dict(summary=raw), ["Scope", "Dependencies"], omitted=omitted)
        self.assertEqual(json.dumps(parsed), raw)
        self.assertEqual(omitted, {})

    def test_review_prompt(self):
        task = act.prompt(["Scope"])
        self.assertIn("Every value is a text string", task)
        self.assertIn("quote2 and ref2 only in gaps and risks", task)
        self.assertIn('Leave fields without a verbatim quote out of "fields"', task)

    def test_action_retry_and_omissions(self):
        prep = act.step(self.store, dict(self.params, op="prepare"))
        first = ANSWER["fields"][0]
        raw = dict(ANSWER, fields="private-answer")
        args = dict(self.params, op="answer", rid=prep["rid"], ran=True, raw=raw, retry=False, model="ACT", unread=[])
        again = act.step(self.store, args)
        self.assertTrue(again["again"])
        self.assertEqual(again["task"], prep["task"] + " Fix the previous format error (fields: expected a list).")
        raw = dict(summary="Pilot planned", fields=[dict(first, field="private-answer")], gaps=[], risks=[])
        self.assertTrue(act.step(self.store, dict(args, retry=True, raw=raw))["ready"])
        row = self.store.ready_review(NUM)
        self.assertEqual(row["summary"], "Pilot planned")
        self.assertEqual(row["fields"], [])
        self.assertEqual(row["sources"]["left_out"], "1 entry the model wrote in a wrong form was left out: fields 1")

    def test_shared_request(self):
        def blocked():
            self.fail("Duplicate reached AAP")
        self.assertEqual(self.store.act_launch(NUM, WRITER, lambda: (502, {}))[0], 502)
        self.assertIsNone(self.store.get_demand(NUM)["act_request"])
        self.store.act_launch(NUM, WRITER, lambda: (201, {"job": 45}))
        other = ds.DemandsStore(self.store._connect)
        doc = other.get_demand(NUM, "Jo Chen")
        self.assertFalse(doc["act_mine"])
        req = doc["act_request"]
        self.assertEqual((req["by"], req["job_id"]), ("Alex Rivera", 45))
        row = self.store.list_demands(WRITER)["demands"][0]
        self.assertEqual(row["act_request"], req)
        self.assertTrue(row["act_mine"])
        self.assertEqual(row["act_status"], "Requested")
        self.assertEqual(other.act_launch(NUM, "Jo Chen", blocked)[0], 409)
        other.job_states = lambda ids: {45: "canceled"}
        self.assertIsNone(other.get_demand(NUM)["act_request"])
        self.assertEqual(self.store.get_demand(NUM)["act_ended"], {"job_id": 45, "status": "canceled"})
        with patch.object(ds, "utc_now", return_value="2000-01-01T10:00:00Z"):
            self.store.act_launch(NUM, WRITER, lambda: (201, {"job": 46}))
        self.assertIsNone(self.store.get_demand(NUM)["act_request"])
        self.assertEqual(self.store.act_launch(NUM, WRITER, lambda: (201, {"job": 47}))[0], 201)
        self.store.job_states = lambda ids: {47: "failed"}
        self.assertEqual(self.store.act_launch(NUM, WRITER, lambda: (201, {"job": 48}))[0], 201)
        other.start_review(NUM, 48, "hash", {}, WRITER)
        row = other.list_demands(WRITER)["demands"][0]
        self.assertTrue(row["act_mine"])
        self.assertEqual(row["act_status"], "Running")
        self.assertIsNone(row["act_request"])
        self.assertEqual(other.act_launch(NUM, "Jo Chen", blocked)[0], 409)
        other.job_states = lambda ids: {48: "failed"}
        self.assertEqual(other.get_demand(NUM)["act_review"]["status"], "failed")
        self.assertEqual(other.act_launch(NUM, WRITER, lambda: (201, {"job": 49}))[0], 201)

    def test_concurrent_requests(self):
        barrier = threading.Barrier(2)
        launches = []

        def request(actor):
            store = ds.DemandsStore(self.store._connect)

            def submit():
                launches.append(actor)
                return 201, {"job": 45}

            barrier.wait(timeout=5)
            return store.act_launch(NUM, actor, submit)[0]

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(request, [WRITER, "Jo Chen"])), [201, 409])
        self.assertEqual(len(launches), 1)
        self.assertTrue(self.store.get_demand(NUM, launches[0])["act_mine"])

    def test_running_without_request(self):
        rid = self.store.start_review(NUM, 123, "hash", {}, WRITER)
        self.assertEqual(self.store.act_launch(NUM, WRITER, lambda: self.fail("Duplicate"))[0], 409)
        self.store.finish_review(NUM, rid, "ACT", ANSWER)
        self.assertEqual(self.store.act_launch(NUM, WRITER, lambda: (201, {"job": 124}))[0], 201)

    def portal_requests(self, settings=""):
        acts = self.root / "actions.json"
        acts.write_text(json.dumps(yaml.safe_load((Path(FILES) / "actions.yml").read_text())))
        cfg = sp.Config(dict(PORTAL_DATA=str(self.root), PORTAL_REPORTS=str(self.root),
                             PORTAL_SETTINGS=settings, PORTAL_ACTIONS=str(acts), PORTAL_DEMANDS="1", PORTAL_NETAPP="0",
                             PORTAL_DEMANDS_READ_GROUPS=["Read"], PORTAL_DEMANDS_WRITE_GROUPS=["Write"]))
        cfg.ad_groups = FakeAdGroups({"demands_read": {"Jo Chen"}, "demands_write": {WRITER}})
        cfg.ad_groups.last = None
        portal = sp.Portal(cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
        handler = sp.make_handler(cfg, portal, Path(FILES) / "static", demands_db=self.store)

        def request(user, suffix="", payload=None):
            req = object.__new__(handler)
            req.path = "/api/demands" + (suffix if suffix.startswith("?") else "/" + NUM + suffix)
            req.command = "POST" if suffix.startswith("/") and not suffix.endswith("/live") and (suffix != "/publish" or payload is not None) else "GET"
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

        return cfg, portal, request

    def test_publish_grant(self):
        class Cursor(sqlite3.Cursor):
            def execute(self, sql, *args):
                if "CREATE TABLE IF NOT EXISTS demand_publish" in sql:
                    raise PermissionError("CREATE denied")
                return super().execute(sql, *args)

        class Connection(sqlite3.Connection):
            __module__ = "sqlite3"

            def cursor(self):
                return super().cursor(factory=Cursor)

        self.store = ds.DemandsStore(lambda: sqlite3.connect(self.root / "report.db", factory=Connection))
        self.assertEqual(self.store.ensure_schema(), (True, ""))
        cfg, portal, request = self.portal_requests()
        cfg.demands_sn_publish = True
        code, raw = request(WRITER)
        self.assertEqual(code, 200, raw)
        self.assertFalse(json.loads(raw)["publish"]["enabled"])
        self.assertEqual(json.loads(raw)["publish"]["error"], ds.PUBLISH_GRANT)
        for payload in (None, {"note": "Test"}):
            code, raw = request(WRITER, "/publish", payload)
            self.assertEqual(code, 503)
            self.assertEqual(json.loads(raw)["error"], ds.PUBLISH_GRANT)

    def test_publish_history_unavailable(self):
        cfg, portal, request = self.portal_requests()
        cfg.demands_sn_publish = True
        with sqlite3.connect(self.root / "report.db") as conn:
            conn.execute("DROP TABLE demand_publish")
        code, raw = request(WRITER)
        self.assertEqual(code, 200, raw)
        self.assertEqual(json.loads(raw)["publish"]["error"], ds.PUBLISH_GRANT)
        self.assertEqual(request(WRITER, "/publish", {"note": "Test"})[0], 503)

    def test_publish_history_retries(self):
        cfg, portal, request = self.portal_requests()
        cfg.demands_sn_publish = True
        self.store.apply_sn_snapshots([dict(number=NUM, state="Draft", sys_id="a"*32)])
        with patch.object(self.store, "_publish_history", side_effect=[sqlite3.OperationalError(2013), []]):
            self.assertEqual(request(WRITER, "/publish")[0], 503)
            self.assertFalse(self.store.publish_error)
            self.assertEqual(request(WRITER, "/publish")[0], 200)

    def test_publish(self):
        cfg, portal, request = self.portal_requests()
        body = {"note": "User text", "send_state": True, "state_from": "Draft", "attachments": []}
        self.assertEqual(request(WRITER, "/publish", body)[0], 403)
        self.assertEqual(request(WRITER, "/publish")[0], 403)
        cfg.demands_sn_publish = True
        cfg.demands_sn_publish_state_map = {"Intake": "Submitted"}
        self.assertEqual(request("Jo Chen", "/publish", body)[0], 403)
        self.assertEqual(request("Jo Chen", "/publish")[0], 403)
        code, raw = request(WRITER, "/publish", body)
        self.assertEqual(code, 400)
        self.assertIn("sys_id", json.loads(raw)["error"])
        self.store.apply_sn_snapshots([dict(number=NUM, state="Draft", sys_id="a"*32)])
        code, raw = request(WRITER, "/publish")
        self.assertEqual(code, 200, raw)
        self.assertEqual(json.loads(raw)["publish"]["state_to"], "Submitted")
        body["sys_id"] = json.loads(raw)["publish"]["sn_sys_id"]
        self.assertEqual(body["sys_id"], "a"*32)
        self.store.apply_sn_snapshots([dict(number=NUM, state="Draft", sys_id="b"*32)])
        code, raw = request(WRITER, "/publish", body)
        self.assertEqual(code, 409)
        self.assertEqual(json.loads(raw)["error"], "ServiceNow record changed - reopen Publish")
        body["sys_id"] = "b"*32
        self.assertEqual(request(WRITER, "/publish", dict(body, note="x"*4001))[0], 400)
        self.assertEqual(portal.launch(WRITER, "", "demand_publish", {"demands_publish_id": "1"})[0], 403)
        self.assertEqual(request(WRITER, "/publish", dict(body, state_from="Screening"))[0], 409)
        _, file = self.store.add_attachment(NUM, b"example", "example.txt", WRITER)
        stale = dict(id=file["id"], mode="replace", old_id="b"*32)
        code, raw = request(WRITER, "/publish", dict(body, attachments=[stale]))
        self.assertEqual(code, 409)
        self.assertEqual(json.loads(raw)["error"], "ServiceNow files changed - reopen Publish")
        launches = []

        def aap(method, path, body=None):
            if method == "POST":
                launches.append(body)
                return 201, {"job": 54}
            if path.endswith("survey_spec/"):
                return 200, {"spec": [dict(variable="demands_publish_id", type="text", required=False, max=19)]}
            return 200, dict(name="ServiceNow - demand publish", playbook="playbooks/servicenow_demand_publish.yml",
                             ask_variables_on_launch=False, survey_enabled=True, inventory=1)
        portal.aap.ids["demand_publish"] = (11, "")
        with patch.object(portal.aap, "call", side_effect=aap), patch.object(portal, "refresh"):
            self.assertFalse(portal.aap._takes("job_templates", 11, portal.actions["demand_publish"]))
            code, result = request(WRITER, "/publish", body)
            self.assertEqual(code, 201, result)
            self.assertEqual(json.loads(result)["job_id"], 54)
            code, result = request(WRITER, "/publish", body)
            self.assertEqual(code, 409, result)
            self.assertEqual(json.loads(result), {"error": "A publish for this demand is still running (#1)", "job_id": 54})
            self.assertEqual(launches, [{"extra_vars": {"demands_publish_id": "1"}}])
            row, = self.store.publish_history(NUM)
            self.assertEqual((row["note"], row["state_to"], row["job_id"]), ("User text", "Submitted", 54))

            with sqlite3.connect(self.root / "report.db") as conn:
                self.assertEqual(conn.execute("SELECT sn_sys_id FROM demand_publish").fetchone()[0], body["sys_id"])
                for status, resend in (("ok", False), ("partial", "true")):
                    conn.execute("UPDATE demand_publish SET status=?", (status,))
                    conn.commit()
                    code, raw = request(WRITER, "/publish", dict(body, resend=resend))
                    self.assertEqual(code, 409, raw)
                    self.assertTrue(json.loads(raw)["duplicate_note"])
                    self.assertEqual(json.loads(raw)["error"], "This note was already published (#1, %s, %s). "
                                     "Tick Send again to repeat." % (row["at"], WRITER))
            self.assertEqual(len(launches), 1)
            self.assertEqual(request(WRITER, "/publish", dict(body, resend=True))[0], 201)
            self.assertEqual(len(launches), 2)

            # A file uploaded by a finished publish is not added again before the sync shows it.
            with sqlite3.connect(self.root / "report.db") as conn:
                conn.execute("UPDATE demand_publish SET status='ok', result=?", (json.dumps([{"item": "Plan.docx", "ok": True}]),))
                conn.commit()
            again = dict(number=NUM, sn_sys_id=body["sys_id"], note="", state_from="", state_to="",
                         items=[dict(id=1, name="Plan.docx", mode="add")])
            code, out = self.store.publish_launch(again, WRITER, lambda pid: (201, {"job": 55}))
            self.assertEqual(code, 409, out)
            self.assertTrue(out["duplicate_note"])
            self.assertIn("Plan.docx was already uploaded", out["error"])
            self.assertEqual(self.store.publish_launch(dict(again, resend=True), WRITER, lambda pid: (201, {"job": 55}))[0], 201)

    def fake_portal(self, delay=0, invalid=False, answer=None):
        cfg, portal, request = self.portal_requests()
        cfg.ask_act.has_key = True
        cfg.ask_act.act = str(self.root / "fake_act.py")
        if answer is None:
            answer = json.loads(json.dumps(ANSWER))
            answer["gaps"][0]["quote"] = "Pilot"
        Path(cfg.ask_act.act).write_text(f"""import json, os, sys, time
from pathlib import Path
text = sys.stdin.read()
with Path(__file__).with_suffix('.calls').open('a') as calls:
    calls.write(json.dumps([sys.argv[-1], text, os.environ.get("ACT_MAX_TOKENS")]) + '\\n')
time.sleep({delay})
answer = {'"invalid"' if invalid else repr(answer)} if 'draft EA demand' in sys.argv[-1] else 'Part facts'
with open(sys.argv[sys.argv.index('--result-file') + 1], 'w') as result:
    json.dump(dict(summary=json.dumps(answer), model='fake'), result)
""")
        return cfg, portal, request

    def review_attempt(self, replies, expected="", limit=32768, tasks=None):
        cfg, portal, request = self.portal_requests()
        cfg.ask_act.has_key = True
        cfg.demands_act_max_tokens = limit
        calls = []

        def reply(opts, *args):
            calls.append(dict(opts.env))
            if tasks is not None:
                tasks.append(args[3])
            result = replies[len(calls) - 1]
            if isinstance(result, Exception):
                raise result
            return result, "fake"

        with patch.object(sp.ask_act, "review_call", reply):
            code, run = portal.reviews.start(NUM, WRITER)
            self.assertEqual(code, 200, run)
            run.worker.join(5)
        self.assertFalse(run.worker.is_alive())
        self.assertEqual(len(calls), len(replies))
        self.assertNotIn("ACT_MAX_TOKENS", cfg.ask_act.env)
        self.assertEqual(cfg.ask_act.env["GENAI_TIMEOUT"], "180")
        for env in calls:
            self.assertEqual(env["GENAI_TIMEOUT"], "600")
        doc = self.store.get_demand(NUM)
        row = doc["act_review"]
        event, data = run.events[-1]
        if not expected:
            self.assertEqual(event, "result", data)
            self.assertEqual(row["status"], "ready")
            return calls, row
        self.assertEqual(event, "error")
        self.assertEqual(data["code"], expected)
        self.assertEqual(row["status"], "failed")
        self.assertEqual(data["error"], row["error"])
        self.assertTrue(row["error"].startswith(expected + ": "), row["error"])
        self.assertEqual(row["error"].count(expected), 1)
        self.assertNotIn("\n", row["error"])
        self.assertNotIn("private-answer", row["error"])
        last = json.loads(request(WRITER)[1])["act_last_run"]
        self.assertEqual((last["code"], last["error"]), (expected, row["error"]))
        history = next(a["summary"] for a in doc["activity"] if a["kind"] == "act_failed")
        self.assertIn(row["error"], history)
        self.assertEqual(history.count(expected), 1)
        # Run one iteration of the actual journal copier, without its 30-second wait.
        with patch.object(portal.log, "add") as add, patch.object(sp.time, "sleep", side_effect=StopIteration):
            with self.assertRaises(StopIteration):
                sp.follow_demand_reviews(portal)
        failure, = [rec for (rec,), _ in add.call_args_list if rec["review_id"] == run.rid and rec["status"] == "act_failed"]
        self.assertEqual(failure["number"], NUM)
        self.assertEqual(failure["code"], expected)
        for key in ("code", "exception", "answer_length", "limit_passed"):
            self.assertEqual(failure[key], row["sources"][key])
        for secret in ("SITEA", "private-answer"):
            self.assertNotIn(secret, json.dumps(failure))
        return calls, row

    def test_cut_review(self):
        for raw in ('{"summary":"private-answer', '{"fields":[', '```json\n{"summary":"private-answer'):
            with self.subTest(raw=raw):
                calls, row = self.review_attempt([raw], "ACT-R04")
                self.assertEqual(calls[0]["ACT_MAX_TOKENS"], "32768")
                self.assertEqual(row["error"], "ACT-R04: the model cut the answer at its output limit. "
                                 "Raise demands_act_max_tokens (now 32768) and run Site portal - deploy.")
                self.assertTrue(row["sources"]["limit_passed"])
                self.assertEqual(row["sources"]["exception"], "JSONDecodeError")
                self.assertEqual(row["sources"]["answer_length"], len(raw))
        calls, row = self.review_attempt(['{"summary":'], "ACT-R04", 0)
        self.assertNotIn("ACT_MAX_TOKENS", calls[0])
        self.assertIn("ACT's own limit", row["error"])
        self.assertFalse(row["sources"]["limit_passed"])

    def test_cut_review_prefixes(self):
        for raw in (json.dumps(ANSWER), r'{"x":"}\"[\\\u0041", "items":[true,false,null,-12.3e+45]}'):
            for end in range(1, len(raw)):
                with self.assertRaises(json.JSONDecodeError) as caught:
                    sp.live_review.schema.parse(raw[:end], [])
                self.assertTrue(sp.live_review._format_error(caught.exception, 0, 0).startswith("ACT-R04:"), raw[:end])

    def test_complete_format_errors_retry(self):
        for raw in ('{"summary": "Need 19" rack space", "fields": [], "gaps": [], "risks": []}',
                    '{"summary": "Use "foo {bar" here", "fields": [], "gaps": [], "risks": []}',
                    'Check section {3.2 before proceeding.', r'{"x":"{\"[\\", "items":[]} extra {',
                    '{"x":true} then a quote "'):
            with self.subTest(raw=raw):
                self.review_attempt([raw, raw], "ACT-R05")

    def test_cut_review_after_braces(self):
        for raw in ('Example {}. Review: {"summary":"unfinished',
                    'Review for {DMNDN0000001}:\n```json\n{"summary": "Long review cut at limit'):
            with self.subTest(raw=raw):
                self.review_attempt([raw], "ACT-R04")

    def test_answer_cut_every_prefix(self):
        cut, fence = sp.live_review._answer_cut, "`" * 3
        plain = json.dumps({"summary": "Plain text only", "fields": [{"field": "a", "suggest": "v", "n": -12.5e3,
                                                                       "ok": True, "z": None}], "gaps": ["g"], "risks": []})
        braces = json.dumps({"summary": "A \"q\" {x} \u00e9", "fields": [{"field": "a", "suggest": "v {y} [z]"}],
                             "gaps": [], "risks": []})
        for intro in ("", "Intro {DMNDN0000001}:\n", 'Example {} and {"a":1}. Review: ', fence + "json\n",
                      "See " + fence + "x" + fence + " then ", "Review for {DMNDN0000001 (draft:\n" + fence + "json\n"):
            for answer in (plain, braces):
                for end in range(1, len(answer)):
                    part = answer[:end]
                    # A text that stops on a bracket inside a string cannot be told from a lost quote.
                    doubt = part.count('"') - part.count('\\"') & 1 and part.rstrip()[-1] in "}]"
                    # Nor can a lone brace after a whole object be told from a stray one.
                    doubt = doubt or part == "{" and '{"a":1}' in intro
                    with self.subTest(intro=intro, part=part):
                        self.assertEqual(not doubt, cut(intro + part))
                self.assertFalse(cut(intro + answer))
                self.assertFalse(cut(intro + answer + "\n" + fence + "\nEnd of review."))

    def test_answer_cut_whole_answers(self):
        cut, fence = sp.live_review._answer_cut, "`" * 3
        for raw in (fence + 'json\n{"fields":[],"gaps":[],"risks":[],"summary":"Done}\n' + fence + "\nEnd of review.",
                    '{"fields":[],"summary":"Compare } and {"}', '{"fields":[],"gaps":[],"risks":[],"summary":"Done}',
                    fence + 'json\n{"summary": "Pilot", "fields": [{"field": "Scope", "suggest": "SITEA"}\n' + fence,
                    fence + 'json\n{"fields": [], "gaps": [], "risks": [], "summary": "C:\\temp\\"}\n' + fence,
                    'Here is the draft:\n{"summary": "See config {\\"a\\": 1", "gaps": []}',
                    '{"fields": [1, 2,], "summary": "x",}', '{} then {"x":' + "[" * 100000, "no json at all", "",
                    r'{"x":"{\"[\\", "items":[]} extra {', '{"a": {"k": 1}, {"summary": "Need 19" rack"}'):
            with self.subTest(raw=raw[:60]):
                self.assertFalse(cut(raw))
        for raw in ('Example {} and {"a":1}. Review: {"summary":"cut', "Example {}. Review: {",
                    'Review for {DMNDN0000001} using {"summary": "..."}:\n' + fence + 'json\n{"summary": "Long review cut',
                    'Example {"a": {"b": 1}, "c": {"d": 2}}:\n{"summary": "Long review cut',
                    '{"summary": "run ' + fence + "ls" + fence + " then"):
            with self.subTest(raw=raw[:60]):
                self.assertTrue(cut(raw))
        self.review_attempt(['Example {} and {"a":1}. Review: {"summary":"cut'], "ACT-R04")
        closed = fence + 'json\n{"fields":[],"gaps":[],"risks":[],"summary":"Done}\n' + fence + "\nEnd of review."
        self.review_attempt([closed, closed], "ACT-R05")

    def test_answer_cut_third_review(self):
        cut, fence, tick = sp.live_review._answer_cut, "`" * 3, "`"
        for raw in ('{"x":' + "9" * 4301 + "}", '{"a":' * 50 + "[" + ("9" * 4299 + ",") * 46 + "x",
                    "The response must start with " + tick + '{"summary":"' + tick + ".",
                    "Use " + tick + '{"fields":[{"field":"' + tick + " as the start.",
                    '{"fields":[],"gaps":[],"risks":[],"summary":"Done}\nEnd of review.',
                    "Review for {DMNDN0000001}:\n" + fence + 'json\n{"fields":[],"summary":"Done}\n' + fence,
                    "Review for {DMNDN0000001}: " + fence + '{"fields":[],"gaps":[],"risks":[],"summary":"Done}' + fence,
                    "Review for {DMNDN0000001}:\n" + fence + 'json\n{"fields":[],"summary":"C:\\temp\\"}' + fence):
            with self.subTest(raw=raw[:60]):
                self.assertFalse(cut(raw))
        for raw in ('{"x":' + "9" * 4301 + ',"summary":"cut', fence + 'json\n{"summary":"Run ' + fence + "bash",
                    '{"summary":"line one\nline two","gaps":["cut here',
                    "Example:\n" + fence + '\n{"a":1}\n' + fence + "\nReview:\n" + fence + '\n{"summary":"cut',
                    "Start with " + tick + "{" + tick + ' then:\n{"summary":"cut',
                    fence + 'json\n{"summary": "See ' + fence + '", "fields": ['):
            with self.subTest(raw=raw[:60]):
                self.assertTrue(cut(raw))
        huge = '{"fields":[],"gaps":[],"risks":[],"summary":"x","n":' + "9" * 4301 + "}"
        self.review_attempt([huge, huge], "ACT-R05")
        self.review_attempt(['{"summary":"line one\nline two","gaps":["cut here'], "ACT-R04")

    def test_answer_cut_fourth_review(self):
        cut, fence = sp.live_review._answer_cut, "`" * 3
        done = '{"fields":[],"gaps":[],"risks":[],"summary":"Done}'
        for raw in (fence + "json\r\n" + done + "\r\n" + fence + "\r\nEnd of review.",
                    fence + 'json\r\n{"fields":[],"summary":"Done\r\n' + fence + "\r\nEnd of review.",
                    done + "\r\nEnd of review.", '{"gaps":["When?]\n}\nEnd of review.', done + "\n" + fence):
            with self.subTest(raw=raw[:60]):
                self.assertFalse(cut(raw))
        for raw in ('{"summary": "Review.\nContact: [removed]\nTarget servers will',
                    '{"summary": "Review.\n[table withheld: 3 rows]\nThe plan',
                    fence + 'json\n{"summary": "Review", "risks": [{"title": "Script", "detail": "It runs:\n'
                    + fence + "bash\nsystemctl restart httpd\n" + fence + "\nwithout rollback",
                    fence + 'json\n{"fields":[],"summary":"Run:\n' + fence + "\ncmd\n" + fence + "\nthen",
                    fence + 'json\r\n{"fields":[],"summary":"It is'):
            with self.subTest(raw=raw[:60]):
                self.assertTrue(cut(raw))
        started = time.monotonic()
        self.assertTrue(cut('{"summary":"a' + " " * 40000 + "b"))
        self.assertLess(time.monotonic() - started, 2)  # was 4 seconds: the check ran a slow pattern over the spaces

    def test_review_reads_raw_tab_and_line_break(self):
        raw = json.dumps(ANSWER).replace('"When?"', '"When?\tWho?\nWhere?"')
        self.assertIn("\tWho?\nWhere?", raw)
        answer = sp.live_review.schema.parse(raw, ["Scope", "Dependencies"])
        self.assertEqual(answer["gaps"][0]["detail"], "When?\tWho?\nWhere?")
        self.review_attempt([raw])

    def test_review_format_retry(self):
        wrong = '{"fields":"private-answer"}'
        _, row = self.review_attempt([wrong, wrong], "ACT-R05")
        self.assertIn("summary: missing", row["error"])
        _, row = self.review_attempt(["private-answer"] * 2, "ACT-R06")
        self.assertIn("answered in text", row["error"])
        self.review_attempt([wrong, ANSWER])
        self.review_attempt(['{"fields":wrong}'] * 2, "ACT-R05")

    def test_review_rule_retry(self):
        for raw, rule in ((dict(ANSWER, summary=" "), "summary: empty"),
                          (dict(ANSWER, summary=None), "summary: expected text"),
                          (dict(ANSWER, gaps="private-answer"), "gaps: expected a list"),
                          (dict(ANSWER, fields={}), "fields: expected a list"),
                          (dict(ANSWER, risks=False), "risks: expected a list"),
                          (dict(ANSWER, **{"private-answer": 1}), "expected summary, fields, gaps and risks")):
            with self.subTest(rule=rule):
                tasks = []
                _, row = self.review_attempt([raw, raw], "ACT-R05", tasks=tasks)
                self.assertEqual(tasks[1], tasks[0] + " Fix the previous format error (" + rule + ").")
                self.assertEqual(row["error"], "ACT-R05: " + rule + ". Run the review again.")
                self.assertLessEqual(len(row["error"]), 80)
        for exc in (ValueError("private-answer"), json.JSONDecodeError("private-answer", "", 0)):
            self.assertNotIn("private-answer", sp.live_review._format_error(exc, 0, 1, "{}"))

    def test_review_coverage(self):
        first, second = ANSWER["fields"]
        raw = dict(ANSWER, fields=[dict(second, suggest=12, quote2="Pilot"), dict(second, evidence_quote=""), first],
                   risks=[dict(ANSWER["risks"][0], severity="High"), None])
        _, row = self.review_attempt([raw])
        self.assertEqual(row["fields"], [first])
        self.assertEqual(row["risks"], [])
        line = "4 entries the model wrote in a wrong form were left out: fields 2, risks 2"
        self.assertEqual(row["sources"]["left_out"], line)
        js = (Path(FILES) / "static/demands.js").read_text()
        script = js[js.index("  function reviewSources("):].split("\n  }", 1)[0] + "\n  }"
        subprocess.run(["node", "-e", script + """
const assert = require("node:assert/strict"), esc = String;
const doc = {act_review: JSON.parse(process.argv[1])};
assert.equal(reviewSources(doc).split(process.argv[2]).length, 2);
doc.act_review.sources = {read: ["TAP"], left_out: process.argv[2]};
assert.ok(reviewSources(doc).includes(process.argv[2]));
delete doc.act_review.sources.left_out;
assert.equal(reviewSources(doc), "TAP");
""", json.dumps(row), line], check=True)
        unusable = dict(ANSWER, fields=[dict(first, evidence_quote="")], gaps=[], risks=[])
        _, summary_only = self.review_attempt([unusable])
        self.assertEqual(summary_only["summary"], ANSWER["summary"])
        self.assertEqual(summary_only["fields"], [])
        self.assertEqual(summary_only["sources"]["left_out"], "1 entry the model wrote in a wrong form was left out: fields 1")
        _, clean = self.review_attempt([ANSWER])
        self.assertNotIn("left_out", clean["sources"])

    def test_structured_review_missing_fields(self):
        raw = dict(summary="Pilot planned", risks=ANSWER["risks"])
        self.review_attempt([raw, raw], "ACT-R06")

    def test_review_limit_fallback(self):
        error = sp.ask_act.AskError("error")
        calls, _ = self.review_attempt([error, ANSWER], limit=12000)
        self.assertEqual([c.get("ACT_MAX_TOKENS") for c in calls], ["12000", None])
        calls, _ = self.review_attempt([error, "{}", ANSWER])
        self.assertEqual([c.get("ACT_MAX_TOKENS") for c in calls], ["32768", None, None])
        _, row = self.review_attempt([error, '{"fields":['], "ACT-R04")
        self.assertIn("ACT's own limit", row["error"])
        self.assertFalse(row["sources"]["limit_passed"])
        self.review_attempt([error], "SA-ASK-02", 0)
        self.review_attempt(["{}", error], "SA-ASK-02")
        self.review_attempt([sp.ask_act.AskError("timeout")], "SA-ASK-03")
        self.assertNotIn("ACT_MAX_TOKENS", sp.ask_act.Config({"ACT_MAX_TOKENS": "12345"}).env)

    def test_limit_fallback_across_parts(self):
        parts = [dict(key=str(i), evidence="SITEA", task="Extract facts") for i in (1, 2)]
        with patch.object(sp.live_review.schema, "questions", return_value=parts):
            calls, row = self.review_attempt([sp.ask_act.AskError("error"), "First", "Second", ANSWER])
        self.assertEqual([c.get("ACT_MAX_TOKENS") for c in calls], ["32768", None, None, None])
        self.assertEqual(row["sources"]["parts"], 2)

    def test_review_parts_store_failure(self):
        with patch.object(sp.live_review.schema, "questions", return_value=[{}]), \
                patch.object(self.store, "review_parts", side_effect=sqlite3.OperationalError("private-answer")):
            self.review_attempt([], "ACT-R11")

    def test_all_parts_timeout(self):
        parts = [dict(key=str(i), evidence="SITEA", task="Extract facts") for i in (1, 2)]
        with patch.object(sp.live_review.schema, "questions", return_value=parts):
            for last, code in (("timeout", "SA-ASK-03"), ("error", "SA-ASK-02")):
                with self.subTest(last=last):
                    self.review_attempt([sp.ask_act.AskError("timeout"), sp.ask_act.AskError(last)], code)

    def test_review_failure_causes(self):
        for exc in (FileNotFoundError("private-answer"), json.JSONDecodeError("bad", "private-answer", 0)):
            self.review_attempt([exc], "ACT-R07")
        with patch.object(sp.live_review, "evidence", side_effect=OSError("SITEA private-answer")):
            _, row = self.review_attempt([], "ACT-R10")
            self.assertFalse(row["sources"]["limit_passed"])
        original = self.store.act_input

        def changed(*args, **kwargs):
            data = original(*args, **kwargs)
            if kwargs.get("full"):
                data["input_hash"] = "changed"
            return data

        with patch.object(self.store, "act_input", changed):
            self.review_attempt([], "ACT-R08")
        _, row = self.review_attempt([RuntimeError("private-answer")], "ACT-R03")
        self.assertEqual(row["sources"]["exception"], "RuntimeError")

    def test_review_log_without_saved_activity(self):
        cfg, portal, request = self.portal_requests()
        cfg.ask_act.has_key = True
        with patch.object(portal.log, "add") as add, patch.object(sp.ask_act, "review_call", return_value=(ANSWER, "fake")), \
                patch.object(self.store, "finish_review", side_effect=OSError("private-answer")):
            _, run = portal.reviews.start(NUM, WRITER)
            run.worker.join(5)
        add.assert_called_once()
        event = add.call_args.args[0]
        self.assertEqual((event["number"], event["code"], event["exception"]), (NUM, "ACT-R11", "OSError"))
        self.assertNotIn("private-answer", str(event))
        self.assertNotIn("SITEA", str(event))

    def test_review_start_worker_failure(self):
        cfg, portal, _ = self.portal_requests()
        cfg.ask_act.has_key = True
        attached = []

        def fail_start():
            attached.append(portal.reviews.attach(NUM))
            raise RuntimeError("private-answer")

        with patch.object(threading.Thread, "start", side_effect=fail_start):
            self.assertEqual(portal.reviews.start(NUM, WRITER), (503, {"error": sp.live_review.START_ERROR}))
        self.assertIsNone(portal.reviews.attach(NUM))
        self.assertEqual(self.store.get_demand(NUM)["act_review"]["sources"]["code"], "ACT-R12")
        run, = attached
        self.assertTrue(run.done)
        events = []
        run.stream(lambda event, data: events.append((event, data)))
        self.assertEqual([e for e, _ in events], ["started", "error"])
        self.assertEqual(events[-1][1]["code"], "ACT-R12")
        self.assertEqual(events[-1][1]["error"], sp.live_review.START_ERROR)

    def test_review_blocked_at_start(self):
        cfg, portal, _ = self.portal_requests()
        cfg.ask_act.has_key = True
        start = self.store.start_review

        def close_then_start(*args):
            self.store.apply_sn_snapshots([dict(number=NUM, state="Completed")])
            return start(*args)

        with patch.object(self.store, "start_review", close_then_start):
            result = portal.reviews.start(NUM, WRITER)
        self.assertEqual(result, (409, dict(code="ACT-R09", error=ds.review_blocked("Completed"))))
        self.assertEqual(result, portal.reviews.start(NUM, WRITER))

    def test_review_input_errors(self):
        cfg, portal, _ = self.portal_requests()
        cfg.ask_act.has_key = True
        errors = [(sqlite3.OperationalError, sp.live_review.STORE_ERROR), (OSError, sp.live_review.EVIDENCE_ERROR)]
        if sp.site_report_db.HAS_PYMYSQL:
            errors.append((sp.site_report_db.pymysql.OperationalError, sp.live_review.STORE_ERROR))
        for kind, error in errors:
            with self.subTest(kind=kind), patch.object(self.store, "act_input", side_effect=kind("private-answer")):
                self.assertEqual(portal.reviews.start(NUM, WRITER), (503, {"error": error}))
        self.assertEqual(portal.reviews.start("DMNDN0000002", WRITER), (404, {"error": "Unknown demand"}))

    def test_real_database_error_for_admins_only(self):
        secret = "Lock wait timeout exceeded; try restarting transaction"
        steps = [("act_input", "reading the demand"), ("start_review", "starting the review"), ("finish_review", "saving the review")]
        for method, step in steps:
            with self.subTest(method=method):
                cfg, portal, request = self.portal_requests()
                cfg.ask_act.has_key = True
                boom = sqlite3.OperationalError(1205, secret)
                with patch.object(self.store, method, side_effect=boom), patch.object(portal.log, "add") as add, \
                        patch.object(sp.ask_act, "review_call", return_value=(ANSWER, "fake")):
                    _, body = request(WRITER, "/act-review", {})
                    self.assertIn(b"ACT-R11", body)
                    self.assertNotIn(b"Lock wait", body)
                    self.assertNotIn(b"admin_error", body)
                    self.assertNotIn(b"Lock wait", request(WRITER)[1])
                    self.assertNotIn(b"act_admin_error", request(WRITER)[1])
                    cfg.admins = {WRITER}
                    if method != "finish_review":     # a review whose end was not saved still counts as running
                        self.assertIn(b"OperationalError 1205: " + secret.encode(), request(WRITER, "/act-review", {})[1])
                    self.assertNotIn("Lock wait", str(add.call_args_list))
                # Still there after the admin opens the demand again, and never for someone who only reads
                note = json.loads(request(WRITER)[1])["act_admin_error"]
                self.assertEqual(note["step"], step)
                self.assertIn(secret, note["text"])
                self.assertNotIn(b"Lock wait", request("Jo Chen")[1])
                # The next review that starts clears it
                with patch.object(sp.ask_act, "review_call", return_value=(ANSWER, "fake")):
                    code, run = portal.reviews.start(NUM, WRITER)
                    if code == 200:
                        run.worker.join(5)
                        self.assertIsNone(json.loads(request(WRITER)[1])["act_admin_error"])

    def test_real_database_error_on_a_shared_live_view(self):
        run = sp.live_review.Run(NUM, WRITER, "manual")
        run.cause = {"text": "db " + NUM}
        run.emit("error", dict(error=sp.live_review.STORE_ERROR, code="ACT-R11"))
        seen = {}
        for who, admin in (("reader", False), ("admin", True)):
            run.stream(lambda event, data: seen.setdefault(who, []).append(data), admin)
        self.assertNotIn("admin_error", seen["reader"][-1])
        self.assertEqual(seen["admin"][-1]["admin_error"], {"text": "db " + NUM})
        self.assertNotIn("admin_error", run.events[-1][1])

    def test_admin_text(self):
        text = sp.live_review.admin_text
        self.assertEqual(text(sqlite3.OperationalError("no such table: demands")), "OperationalError: no such table: demands")
        self.assertLessEqual(len(text(sqlite3.OperationalError(1406, "x" * 5000))), 460)
        self.assertNotIn("swordfish", text(ValueError("password=swordfish")))

    def test_review_start_missing_key(self):
        cfg, portal, _ = self.portal_requests()
        cfg.ask_act.has_key = False
        with patch.object(portal.log, "add") as add:
            status, data = portal.reviews.start(NUM, WRITER)
        self.assertEqual(status, 503)
        self.assertTrue(data["error"].startswith("SA-ASK-01:"))
        self.assertEqual(add.call_args.args[0]["code"], "SA-ASK-01")
        self.assertIsNone(self.store.get_demand(NUM)["act_review"])

    def test_review_child_limit(self):
        cfg, _, request = self.fake_portal()
        for limit in (12000, 0):
            cfg.demands_act_max_tokens = limit
            self.assertIn(b"event: result", request(WRITER, "/act-review", {})[1])
        calls = (self.root / "fake_act.calls").read_text().splitlines()
        self.assertEqual([json.loads(line)[2] for line in calls], ["12000", None])

    def test_review_defaults_and_expiry(self):
        cfg, _, _ = self.portal_requests()
        self.assertEqual((cfg.demands_act_max_tokens, cfg.demands_act_model_timeout), (32768, 600))
        for value in (0, "1024", 1000000):
            self.assertEqual(sp.Config({"PORTAL_DEMANDS_ACT_MAX_TOKENS": value}).demands_act_max_tokens, int(value))
        for value in (-1, 1, 1023, 1000001, 1024.5, True, "bad", ""):
            with self.assertRaisesRegex(ValueError, "demands_act_max_tokens"):
                sp.Config({"PORTAL_DEMANDS_ACT_MAX_TOKENS": value})
        start = "2026-01-01T00:00:00Z"
        for src, minutes in (({}, 16), ({"max_tokens": 0}, 30), ({"max_tokens": 32768}, 40),
                             ({"max_tokens": 32768, "parts": 1}, 50)):
            for second in (0, 1):
                with patch.object(ds, "utc_now", return_value="2026-01-01T00:%02d:0%dZ" % (minutes, second)):
                    self.assertEqual(ds.DemandsStore._review_expired(start, src), bool(second))

    def test_review_deploy_settings(self):
        import re
        from jinja2.nativetypes import NativeEnvironment
        defaults = yaml.safe_load((Path(ROOT) / "roles/servicenow/defaults/main.yml").read_text())
        tasks = yaml.safe_load((Path(ROOT) / "roles/site_portal_stack/tasks/main.yml").read_text())
        checks = next(t["ansible.builtin.assert"]["that"] for t in tasks if "ACT review output limit" in t.get("name", ""))
        settings = next(t["vars"]["_settings"] for t in tasks if "_settings" in t.get("vars", {}))
        env = NativeEnvironment()
        env.tests["match"] = lambda value, pattern: bool(re.match(pattern, value))
        for key, default in (("demands_act_max_tokens", 32768), ("demands_act_model_timeout", 600)):
            self.assertEqual(defaults[key], default)
            template = env.from_string(settings["PORTAL_" + key.upper()])
            self.assertEqual(template.render(), default)
            self.assertEqual(template.render({key: 2048}), 2048)
        self.assertEqual(env.from_string(settings["PORTAL_DEMANDS_ACT_MAX_TOKENS"]).render(demands_act_max_tokens=0), 0)
        value = "1024\n"
        self.assertTrue(all(env.compile_expression(check)(demands_act_max_tokens=value) for check in checks))
        rendered = env.from_string(settings["PORTAL_DEMANDS_ACT_MAX_TOKENS"]).render(demands_act_max_tokens=value)
        self.assertEqual(sp.Config({"PORTAL_DEMANDS_ACT_MAX_TOKENS": str(rendered)}).demands_act_max_tokens, 1024)
        for value in (0, 1024, 1000000, -1, 1023, 1000001, 1024.5, True, "bad"):
            valid = all(env.compile_expression(check)(demands_act_max_tokens=value) for check in checks)
            self.assertEqual(valid, value in (0, 1024, 1000000), value)

    def test_legacy_review_error(self):
        rid = self.store.start_review(NUM, 0, "old", {"trigger": "manual"}, WRITER)
        message = "Could not read the evidence or ACT response. Retry the review."
        self.store.finish_review(NUM, rid, "", {}, message)
        _, _, request = self.portal_requests()
        last = json.loads(request(WRITER)[1])["act_last_run"]
        self.assertEqual((last["code"], last["error"]), ("ACT-R03", message))

    @unittest.skipUnless(shutil.which("node"), "Node unavailable")
    def test_review_js_codes_and_clock(self):
        js = (Path(FILES) / "static/demands.js").read_text()
        script = "\n".join(js[js.index("  function " + name + "("):].split("\n  }", 1)[0] + "\n  }"
                           for name in ("reviewError", "elapsed", "reviewClock"))
        subprocess.run(["node", "-e", script + """
const assert = require("node:assert/strict");
for (const code of ["ACT-R03","ACT-R04","ACT-R05","ACT-R06","ACT-R07","ACT-R08","ACT-R10","ACT-R11","ACT-R12",
                    "SA-ASK-01","SA-ASK-02","SA-ASK-03"]) {
  const error = code + ": failed. Retry the review.";
  assert.equal(reviewError({code, error}), error);
  assert.equal(reviewError({code, error: "failed. Retry the review."}), error);
  assert.equal(reviewError({code: "ACT-R03", error}), error);
}
const old = "Could not read the evidence or ACT response. Retry the review.";
assert.equal(reviewError({code: "ACT-R03", error: old}), "ACT-R03: " + old);
let tickTimer, clock = {dataset: {elapsed: new Date(0).toISOString()}};
const app = {querySelector: () => clock};
const setInterval = (fn, ms) => {assert.equal(ms, 1000); return fn;};
reviewClock();
for (const seconds of [181, 599, 601]) {
  Date.now = () => seconds * 1000;
  tickTimer();
  assert.equal(clock.textContent, elapsed(clock.dataset.elapsed));
}
assert.equal(clock.textContent, "(10:01)");
"""], check=True)

    def test_tap_secret_table(self):
        cfg, portal, request = self.fake_portal()
        cfg.ask_act.pseudonymize = True
        raw = make_docx(["Pilot prose"], [[["account", "password"], ["service", "swordfish"]],
                                          [["Region", "North"]]])
        self.store.upload_tap(raw, NUM + ".docx", WRITER)
        self.assertIn(b"event: result", request(WRITER, "/act-review", {})[1])
        context = sp.ask_act.demand_context(self.store.get_demand(NUM))
        for text in (json.loads((self.root / "fake_act.calls").read_text())[1],
                     sp.ask_act.preview(cfg.ask_act, "check", context)["text"]):
            self.assertNotIn("swordfish", text)
            self.assertNotIn("account", text)
            self.assertIn("[table withheld: it mentions a password, token, key or other secret]", text)
            self.assertIn("Pilot prose", text)
            self.assertIn("North", text)

    def test_register_matches_detail_after_discussion(self):
        cfg, portal, request = self.fake_portal()
        self.assertIn(b"event: result", request(WRITER, "/act-review", {})[1])
        self.assertEqual(self.store.list_demands()["demands"][0]["act_status"], "Ready")
        ran = self.store.list_demands()["demands"][0]
        self.assertRegex(ran["act_ran_at"], r"^\d{4}-\d{2}-\d{2}T")       # the ACT column's date and tooltip
        self.store.add_message(NUM, "New information", WRITER)
        self.assertTrue(json.loads(request(WRITER)[1])["act_outdated"])
        self.assertEqual(self.store.list_demands()["demands"][0]["act_status"], "Outdated")
        self.assertIn(b"event: result", request(WRITER, "/act-review", {})[1])
        self.store.add_attachment(NUM, b"Changes", "scope.txt", WRITER)
        self.assertEqual(self.store.list_demands()["demands"][0]["act_status"], "Outdated")
        self.assertTrue(json.loads(request(WRITER)[1])["act_outdated"])

    def test_tap_changes_while_writing(self):
        cfg, portal, request = self.fake_portal()
        self.store.upload_tap(make_docx(["First"]), NUM + ".docx", WRITER)
        original = sp.ask_act.review_call

        def writing(*args):
            self.store.upload_tap(make_docx(["Second"]), NUM + ".docx", WRITER)
            return original(*args)

        with patch.object(sp.ask_act, "review_call", writing):
            stream = request(WRITER, "/act-review", {})[1]
        result = json.loads(stream.split(b"event: result")[1].split(b"data:")[1].splitlines()[0])
        self.assertEqual(result["review"]["tap_rev"], 1)
        self.assertEqual(result["act_outdated"]["tap_rev_now"], 2)
        polled = self.store.act_states([NUM], WRITER)[NUM]
        self.assertEqual(polled["act_review_id"], result["review"]["id"])
        self.assertEqual(polled["act_status"], "Outdated")

    def test_restart_first_review(self):
        digest = self.store.act_input(NUM, live=True)["input_hash"]
        self.store.start_review(NUM, 0, digest, dict(trigger="manual"), WRITER)
        cfg, portal, request = self.fake_portal()
        doc = json.loads(request(WRITER)[1])
        self.assertIsNone(doc["act_live"])
        self.assertEqual(doc["act_last_run"]["error"], "Interrupted - run again")
        self.assertIn(b"event: result", request(WRITER, "/act-review", {})[1])

    def test_live_review(self):
        cfg, portal, request = self.fake_portal()
        self.store.upload_tap(make_docx(["Pilot", "password: neverTap"]), NUM + ".docx", WRITER)
        self.store.apply_sn_snapshots([dict(number=NUM, state="Draft", assignment_group="SITEA",
            description="Project overview", extra_fields=[dict(field="u_token", label="Code", value="neverField"),
                                                         dict(field="scope", label="Scope", value="Extension")])])
        self.store.add_message(NUM, "Confirm timing for host.corp.example.mil", WRITER)
        for name, body in (("scope.txt", b"Estimate"), ("keys.csv", b"password,user\nneverSend,hidden"),
                           ("diagram.png", b"picture")):
            self.store.add_attachment(NUM, body, name, WRITER)
        self.store.cache_attachment_text(act.extract_text)
        # Also defend against an older cache that holds unsanitized text.
        with closing(sqlite3.connect(self.root / "report.db")) as db:
            db.execute("UPDATE demand_attachment_text SET text=? WHERE file_name='keys.csv'", ("password,user\nneverSend,hidden",))
            db.commit()
        self.store.add_attachment(NUM, b"neverRaw", "new.txt", WRITER)
        cfg.demands_act_max_chars = 150
        with patch.object(portal, "launch", side_effect=AssertionError):
            code, stream = request(WRITER, "/act-review", {})
        self.assertEqual(code, 200, stream)
        self.assertIn(b"event: started", stream)
        self.assertIn(b"event: source", stream)
        self.assertIn(b"event: result", stream)
        row = json.loads(request(WRITER)[1])["act_review"]
        self.assertEqual(row["model"], "fake")
        self.assertEqual(row["gaps"][0]["quote"], "Pilot")
        self.assertEqual({i["reason"] for i in row["sources"]["not_read"]}, {"withheld", "no_text", "not_read_yet"})
        calls = [json.loads(line) for line in (self.root / "fake_act.calls").read_text().splitlines()]
        self.assertGreater(len(calls), 2)
        self.assertTrue(all(len(text) <= 150 for task, text, _ in calls[:-1]))
        self.assertIn("Part facts", calls[-1][1])
        text = "".join(t for _, t, _ in calls)
        for value in ("neverTap", "neverField", "neverSend", "neverRaw", "host.corp.example.mil", "Alex Rivera"):
            self.assertNotIn(value, text)
        for value in ("Pilot", "assignment_group", "Extension", "Estimate", "Confirm timing", "priority"):
            self.assertIn(value, text)
        decision = dict(review_id=row["id"], fields=["Scope"], decision="accept")
        self.assertEqual(request(WRITER, "/act-decide", decision)[0], 200)
        self.store.add_message(NUM, "New information", WRITER)
        self.assertTrue(json.loads(request(WRITER)[1])["act_outdated"])

    def test_live_stop_duplicate_and_retry(self):
        rid = self.ready()
        cfg, portal, request = self.fake_portal(delay=10)
        with ThreadPoolExecutor(2) as pool:
            future = pool.submit(request, WRITER, "/act-review", {})
            for _ in range(150):
                if (self.root / "fake_act.calls").exists():
                    break
                time.sleep(.02)
            live = json.loads(request(WRITER)[1])["act_live"]
            self.assertTrue(live)
            self.assertEqual(request(WRITER, "/act-review", {})[0], 409)
            self.assertEqual(sp.live_review.Reviews(cfg, self.store).start(NUM, "Other")[0], 409)
            self.assertEqual(request(WRITER, "/act-review/stop", {"run_id": "wrong"})[0], 409)
            self.assertEqual(request("Jo Chen", "/act-review/stop", live)[0], 403)
            replay = pool.submit(request, "Jo Chen", "/act-review/live")
            time.sleep(.1)
            self.assertEqual(request(WRITER, "/act-review/stop", live)[0], 200)
            for stream in (future, replay):
                body = stream.result(timeout=3)[1]
                self.assertIn(b"event: started", body)
                self.assertIn(b"event: error", body)
        doc = json.loads(request(WRITER)[1])
        self.assertEqual(doc["act_last_run"]["status"], "stopped")
        self.assertEqual(doc["act_review"]["id"], rid)
        _, _, request = self.fake_portal(invalid=True)
        self.assertIn(b"event: error", request(WRITER, "/act-review", {})[1])
        doc = json.loads(request(WRITER)[1])
        self.assertEqual(doc["act_last_run"]["status"], "failed")
        self.assertEqual(doc["act_review"]["id"], rid)
        _, _, request = self.fake_portal()
        self.assertIn(b"event: result", request(WRITER, "/act-review", {})[1])

    def test_automatic_cap_and_closed(self):
        cfg, portal, request = self.fake_portal()
        for state in ("Completed", "Canceled", "Cancelled"):
            self.store.apply_sn_snapshots([dict(number=NUM, state=state)])
            self.assertEqual(request(WRITER, "/act-review", {})[0], 409)
            self.assertIn(state, json.loads(request(WRITER)[1])["act_blocked"]["reason"])
        for n in range(2, 5):
            self.store.create_demand(dict(number="DMNDN%07d" % n, title="SITEA"), WRITER)
        act.step(self.store, dict(op="text", limit=1, review_limit=2))
        cfg.act_enabled = False
        portal.reviews.automatic()
        self.assertFalse(self.store.review_events(0))
        cfg.act_enabled = True
        portal.reviews.automatic()
        portal.reviews.automatic()
        events = self.store.review_events(0)
        self.assertEqual([e["status"] for e in events], ["act_running", "act_ready"] * 2)
        self.assertFalse(self.store.ready_review(NUM))
        self.store.signal_reviews(2)
        portal.reviews.automatic()
        self.assertEqual(len(self.store.review_events(0)), 6)

    def test_auto_lock_and_migration(self):
        with closing(sqlite3.connect(self.root / "report.db")) as db:
            db.execute("ALTER TABLE demand_sync_meta DROP COLUMN review_limit")
            db.commit()
        other = ds.DemandsStore(lambda: sqlite3.connect(self.root / "report.db"))
        self.assertEqual(other.ensure_schema(), (True, ""))
        self.store.apply_sn_snapshots([])
        self.store.signal_reviews(3)
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(lambda s: s.claim_reviews(), [other, self.store])), [0, 3])
        second = "DMNDN0000002"
        self.store.create_demand(dict(number=second, title="SITEA"), WRITER)
        src = dict(trigger="auto")
        self.store.start_review(NUM, 0, self.store.act_input(NUM, live=True)["input_hash"], src)
        with self.assertRaisesRegex(ValueError, "already running"):
            other.start_review(second, 0, other.act_input(second, live=True)["input_hash"], src)

    def test_failed_attempts_preserve_draft(self):
        rid = self.ready()
        digest = self.store.act_input(NUM, live=True)["input_hash"]
        for _ in range(6):
            failed = self.store.start_review(NUM, 0, digest, dict(trigger="manual"))
            self.store.finish_review(NUM, failed, "", {}, "Failed")
        self.assertEqual(self.store.ready_review(NUM)["id"], rid)
        self.assertEqual(self.store.decide_review(NUM, dict(review_id=rid, fields=["Scope"], decision="accept"), WRITER)[0], 200)

    def test_mention_scope(self):
        self.store.create_demand(dict(number="DMNDN0000002", title="SITEA", ea_lead="Other"), "Other")
        self.assertEqual(self.store.get_demand(NUM, WRITER)["mention_users"], [])
        self.store.update_demand(NUM, dict(ea_lead="Lead"), WRITER)
        self.store.add_attachment(NUM, b"text", "scope.txt", "Uploader")
        self.store.upload_tap(make_docx(["Pilot"]), NUM + ".docx", "TAP author")
        self.store.add_message(NUM, "Discussion", "Author")
        self.store.add_message(NUM, "Discussion", WRITER)
        doc = self.store.get_demand(NUM, WRITER)
        self.assertEqual(set(doc["mention_users"]), {"Author", "Lead", "TAP author", "Uploader"})
        self.assertIn("Other", doc["seen_users"])

    def test_portal(self):
        rid = self.ready()
        cfg, portal, request = self.portal_requests()
        self.assertEqual(request("Outsider")[0], 403)
        self.assertFalse(json.loads(request("Jo Chen")[1])["can_write"])
        for user in ("Jo Chen", "Outsider"):
            for action in ("/act-review", "/act-review/stop", "/act-decide"):
                self.assertEqual(request(user, action, {})[0], 403)
        self.assertNotIn("demand_act_review", portal.actions)
        self.assertEqual(request("Outsider", "?act_status=" + NUM)[0], 403)
        decision = dict(review_id=rid, fields=["Scope"], decision="accept", value="forged")
        self.assertEqual(request(WRITER, "/act-decide", decision)[0], 200)
        self.assertEqual(request(WRITER, "/act-decide", decision)[0], 409)
        self.assertEqual(request(WRITER, "/act-decide", dict(decision, fields=["Dependencies"], decision="dismiss"))[0], 200)
        doc = json.loads(request("Jo Chen")[1])
        self.assertEqual(doc["ea_fields"]["Scope"]["value"], "SITEA")
        self.assertNotIn("Dependencies", doc["ea_fields"])
        self.assertIn("act_accept", [a["kind"] for a in doc["activity"]])
        decision["review_id"] = self.ready()
        self.store.upload_tap(make_docx(["Changed"]), NUM + ".docx", WRITER)
        code, result = request(WRITER, "/act-decide", decision)
        self.assertEqual(code, 409)
        self.assertEqual(json.loads(result)["error"],
                         "The TAP or ServiceNow description changed since this review - run ACT review again.")

        for value in (False, "false"):
            settings = self.root / "settings.json"
            settings.write_text(json.dumps({"PORTAL_ACT_ENABLED": value}))
            cfg, portal, request = self.portal_requests(str(settings))
            self.assertFalse(cfg.act_enabled)
            self.assertTrue(portal.actions)
            for name in ("demand_act_review", "act_triage", "stig_fix_rule"):
                self.assertNotIn(name, portal.actions)
                self.assertEqual(portal.launch(WRITER, "192.0.2.1", name, {})[0], 403)
            discovered = {"jt_10": {"playbook": "playbooks/servicenow_demand_sync.yml"},
                          "jt_11": {"aap": {"name": "VM - ask a question"}}}
            self.assertFalse(sp.rules.site_portal_act_actions(discovered, cfg.act_enabled))
            for user in ("Jo Chen", WRITER):
                doc = json.loads(request(user)[1])
                register = json.loads(request(user, "?limit=10")[1])
                self.assertFalse(register["act_enabled"])
                self.assertNotIn("act_status", register["demands"][0])
                self.assertFalse(doc["act_enabled"])
                self.assertIsNone(doc["act_review"])
                self.assertNotIn("act_status", doc)
                for suffix in ("/act-review", "/act-review/stop", "/act-decide", "/act-review/live", "?act_status=" + NUM):
                    code, body = request(user, suffix)
                    self.assertEqual(code, 403)
                    # Locked Demands checks Edit before the ACT switch on these three POSTs.
                    error = "ACT is off on this site (site_act_enabled: false)."
                    if user == "Jo Chen" and suffix in ("/act-review", "/act-review/stop", "/act-decide"):
                        error = sp.portal_access.denied_message(cfg, "demands")
                    self.assertEqual(json.loads(body), {"error": error})


if __name__ == "__main__":
    unittest.main()
