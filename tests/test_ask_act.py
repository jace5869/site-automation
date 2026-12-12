#!/usr/bin/env python3
"""Exercise the actual HTTP handlers, SQLite and an isolated fake ACT process without sockets."""
import json
import os
import re
import sqlite3
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from urllib.parse import urlencode

import test_page_access_1680 as fixture

sp = fixture.sp
engine = sp.ask_act
BASE = "/api/ask-act"
HOST = "node42.corp.example.mil"
IP = "192.0.2.41"
PII = ["reader@corp.example.mil", "(202) 555-0142", "123-45-6789", "1234567890",
       "02/03/1998", "4111 1111 1111 1111"]
SEED = "Email %s | phone %s | SSN %s | DoD ID %s | DOB %s | card %s" % tuple(PII)
FAKE = """
import json, os, sys, pathlib, time
assert all(os.environ[k] == v for k,v in dict(ACT_TOOLS="0", ACT_JSON_MODE="0",
    ACT_PREFILL="0", ACT_NO_BANNER="1", ACT_PSEUDONYMIZE="1", ACT_PROVIDER="genai").items())
assert "PORTAL_AAP_TOKEN" not in os.environ
assert "--non-interactive" in sys.argv and "--allow-piped-upload" in sys.argv
assert "[R12]" in sys.argv[-1] and "[S:tap]" in sys.argv[-1]
text = sys.stdin.read()
pathlib.Path(__file__).with_suffix(".stdin").write_text(text)
if "pause" in text:
    pathlib.Path(__file__).with_suffix(".pid").write_text(str(os.getpid()))
    time.sleep(20)
if "fail" in text:
    sys.exit(1)
answer = "host-01 at ip-01 [R1] [S:tap] reader@corp.example.mil"
pathlib.Path(sys.argv[sys.argv.index("--result-file")+1]).write_text(json.dumps(
    dict(status="ok", model="example", summary={"message": answer} if "S:tap" in text else answer)))
"""


class Ask(unittest.TestCase):
    http = fixture.PageAccess.http
    save_pages = fixture.PageAccess.save_pages

    def setUp(self):
        fixture.PageAccess.setUp(self)
        self.cfg.ask_act = engine.Config(dict(GENAI_KEY="test", GENAI_MODEL="example", PORTAL_AAP_TOKEN="private"))
        self.fake = self.root / "act.py"
        self.fake.write_text(FAKE)
        self.cfg.ask_act.act = str(self.fake)
        self.cfg.reports = str(self.root / "reports")
        self.page = self.root / "reports/ad/42.html"
        self.page.parent.mkdir(parents=True)
        self.page.write_text("<html><head><title>AD</title></head><body><table><tr><th>Host</th></tr>"
                             "<tr><td>%s</td><td>%s %s</td></tr><tr><td>other</td></tr></table></body></html>"
                             % (HOST, IP, SEED))
        code, page, _ = self.http("/reports/ad/42.html")
        self.assertEqual(code, 200)
        self.key = re.search('data-key="([^"]+)"', page)[1]
        self.body = dict(key=self.key, kind="report", question="Check " + HOST + " " + SEED,
                         request_id="q1", selection=[1], filters="phone (202) 555-0142")
        self.history = BASE + "/history?" + urlencode(dict(kind="report", key=self.key))

    def test_roundtrip_citations_and_cut(self):
        masker = engine.Masker()
        text = f"{HOST} {IP} Jane Example {HOST}"
        masked = masker.mask(text)
        self.assertEqual(masked, "host-01 ip-01 person-01 host-01")
        self.assertEqual(masker.unmask(masked), text)
        self.assertEqual(engine.citations("see [R12], [S:tap] [R12] [R0] [S:script]"), ["R12", "S:tap"])
        self.cfg.ask_act.max_chars = 85
        notice = json.loads(self.http(BASE + "/preview", body=dict(self.body, selection=None))[1])["notice"]
        self.assertRegex(notice, r"ACT sees the first [01] of 2 rows")

    def test_published_run_and_deferred_rows(self):
        report = {"name": "SITEA checks", "when": "2026-12-12T08:03:00Z", "job": 42,
                  "page": "ad/42.html", "latest": "ad/latest.html"}
        (self.page.parent.parent / "index.json").write_text(json.dumps({"reports": [report]}))
        latest = self.page.with_name("latest.html")
        latest.write_bytes(self.page.read_bytes())
        key = re.search('data-key="([^"]+)"', self.http("/reports/ad/latest.html")[1])[1]
        answer = self.http(BASE, body=dict(self.body, key=key))[1]
        self.assertIn("event: answer", answer)
        sent = self.fake.with_suffix(".stdin").read_text()
        self.assertIn("Report: SITEA checks", sent)
        self.assertIn(report["when"], sent)
        self.assertEqual(len(json.loads(self.http(self.history)[1])["history"]), 1)
        data = json.dumps([[["tr", [["id", "r2"]]], ["td", [["data-l", "Owner"]]]],
                           [[0, [1, "Jane Example"]]]])
        html = ('<table><tr><td>first</td></tr><script class="defer-main" type="application/json">'
                + data + '</script></table>')
        ctx = engine.report_context(html, "SITEA", "today", selection=[2])
        text = engine.preview(self.cfg.ask_act, "Explain R2", ctx)["text"]
        self.assertIn("R2 Owner: person-01", text)
        self.assertNotIn("first", text)

    def test_scrub_variants_and_boundaries(self):
        for value in ("born on March 2nd, 1996", "DOB 2001-02-28", "SSN 123456789",
                      "DoD-ID 1234 567890", "+1 (202) 555-0182", "reader+tag@corp.example.mil",
                      "4111-1111-1111-1111"):
            with self.subTest(value=value):
                self.assertIn("[removed]", engine.scrub(value))
        self.cfg.ask_act.max_chars = 18
        sent = engine.preview(self.cfg.ask_act, "check", ("", ["R1 " + PII[0]], "rows"))
        self.assertNotIn("reader", sent["text"])

    def test_spaced_identifiers(self):
        for value in ("123 - 45 - 6789", "DOB: 1980-12-31"):
            with self.subTest(value=value):
                self.assertEqual(engine.scrub(value).split()[-1], "[removed]")

    def test_scrub_removed(self):
        for value, expected in (
            ("SSN 123  45  6789", "SSN [removed]"),
            ("SSN\t123\t45\t6789", "SSN\t[removed]"),
            ("MRN:\t123456, diagnosis:\tdiabetes", "MRN:\t[removed], diagnosis:\t[removed]"),
            ("123 /: 45 == 6789", "[removed]"),
            ("EDIPI / 1234\xa0 567890", "EDIPI / [removed]"),
            ("12:34:56:78:90", "[removed]"),
            ("12::3456 / 7890", "[removed]"),
            ("(202)\t / 555 := 0142", "[removed]"),
            ("+1 / (202) :- 555 . 0142", "[removed]"),
            ("555\xa0 / 0142", "[removed]"),
            ("4111 / 1111 :: 1111\t1111", "[removed]"),
            ("MRN / . = 123456", "MRN / . = [removed]"),
            ("DOB 12 / 31 / 1980", "DOB [removed]"),
            ("date of birth:\t1980-12-31", "date of birth:\t[removed]"),
            ("born on March 2nd, 1996", "born [removed]"),
            ("patient - example value", "patient - [removed]"),
            ("authorization: Bearer placeholder", "authorization: [removed]"),
            ('{"password":"a\\"b","token":"c"}', '{"password":"[removed]","token":"[removed]"}'),
        ):
            with self.subTest(value=value):
                self.assertEqual(engine.scrub(value), expected)

    def test_scrub_credentials(self):
        for key in ("password", "passwd", "secret", "token", "api_key", "apikey",
                    "authorization", "client_secret"):
            for template in ('{"%s": "%s"}', "%s: %s", "%s=%s", "%s / :\t'%s'"):
                with self.subTest(key=key, template=template):
                    self.assertEqual(engine.scrub(template % (key, "placeholder")),
                                     template % (key, "[removed]"))

    def test_scrub_keeps_logs(self):
        for line in (
            "12/12/2026 10:11:12 AAP job 12345 failed",
            "2026-12-12T10:11:12Z vCenter alarm on app01",
            "Dec 12 10:11:12.123 sshd[1234]: session opened",
            "Dec 12 10:11:12 app01 sshd[12345]: session closed",
            "sshd[2345]: Accepted publickey from 192.0.2.41 port 52123 ssh2",
            "type=LOGIN msg=audit(1797066672.123:456): pid=12345 uid=1000",
            "auditd[123]: pid=4321 res=success",
            "phone-proxy01.corp.example.mil job 12345 failed",
            "Patients-db01 datastore latency 42 ms",
            "app-phone: 443 unavailable",
            "app.patient: datastore full",
            "node_diagnosis: unknown",
            "phone.corp.example.mil:443 down",
            "password-proxy: timeout",
            "AAP job 123456789 completed",
            "vCenter alarm 12345 datastore usage 95%",
            "Installed KB5031234 on SITEA",
            "version 8.4.3 build 12345678",
            "12 / 31 / 1980 10:11:12 archived",
            "Datastore report 2026-12-12 10:11:12",
        ):
            with self.subTest(line=line):
                self.assertEqual(engine.scrub(line), line)

    def test_sensitive_fields(self):
        for label in ("MRN", "medical record", "patient", "diagnosis", "DOB", "date of birth",
                      "SSN", "social security", "EDIPI", "DoD ID", "home address", "phone"):
            for sep, end in zip((":", "=", " -", ":"), ",;\n|"):
                prefix = label.swapcase() + sep + " "
                self.assertEqual(engine.scrub(prefix + "example value" + end + "keep"),
                                 prefix + "[removed]" + end + "keep")

    def test_question_secrets(self):
        question = ("Authorization: Basic placeholder\nBearer placeholder\n"
                    "password=placeholder passwd=placeholder secret=placeholder api_key=placeholder token=placeholder\n"
                    "-----BEGIN RSA PRIVATE KEY-----\nplaceholder\n-----END RSA PRIVATE KEY-----")
        stream = self.http(BASE, body=dict(self.body, question=question))[1]
        sent = self.fake.with_suffix(".stdin").read_text()
        with closing(sqlite3.connect(self.root / "ask-act.sqlite")) as db:
            logged = db.execute("SELECT question_masked FROM ask_act_log").fetchone()[0]
        self.assertNotIn("placeholder", stream + sent + logged)
        self.assertEqual(logged.count("[removed]"), 8)

    def test_quote_uses_scrubbed_question(self):
        stream = self.http(BASE, body=dict(self.body, question="Check " + PII[0]))[1]
        answer = json.loads(re.search(r"event: answer\ndata: (.+)", stream)[1])
        self.assertEqual(answer.get("question"), "Check [removed]")
        js = (Path(engine.__file__).parent / "static/ask-act.js").read_text()
        self.assertRegex(js, r"actions\(turn, \{[^}]*question: data\.question\}")

    def test_failed_question_keeps_context_alias(self):
        self.page.write_text(self.page.read_text().replace(HOST, "samplebox"))
        self.body["key"] = re.search('data-key="([^"]+)"', self.http("/reports/ad/42.html")[1])[1]
        self.cfg.ask_act.timeout = 0.3
        for action, status in (("fail", "error"), ("pause", "timeout")):
            self.http(BASE, body=dict(self.body, question=action + " samplebox"))
            with closing(sqlite3.connect(self.root / "ask-act.sqlite")) as db:
                row = db.execute("SELECT question_masked FROM ask_act_log WHERE status=?", (status,)).fetchone()
            self.assertEqual(row, (action + " host-01",))

    def test_range_and_cidr(self):
        value = "192.0.2.1-192.0.2.3 192.0.2.0/24"
        masker = engine.Masker()
        masked = masker.mask(engine.scrub(value))
        self.assertEqual(masked, "ip-01-ip-02 ip-03/24")
        self.assertEqual(masker.unmask(masked), value)

    def test_denied_report_paths(self):
        for rel in ("../ad/42.html", "ad/../ad/42.html", "ad/example-files/42.html", "index.json"):
            body = dict(self.body, key=self.key.split("/")[0] + "/" + rel)
            self.assertEqual(self.http(BASE, body=body)[0], 404)

    def test_stream_and_history(self):
        code, body, headers = self.http(BASE, body=self.body)
        self.assertEqual(code, 200)
        self.assertIn("X-Accel-Buffering: no", headers)
        self.assertIn("text/event-stream", headers)
        events = [(event, json.loads(data)) for event, data in re.findall(r"event: (\w+)\ndata: (.+)", body)]
        self.assertEqual(events[-1][0], "answer", body)
        statuses = [data for event, data in events if event == "status"]
        self.assertEqual(list(dict.fromkeys(d["step"] for d in statuses)),
                         ["scrubbing", "masking", "asking", "writing"])
        elapsed = [d["elapsed"] for d in statuses]
        self.assertGreaterEqual(elapsed[0], 0)
        self.assertEqual(elapsed, sorted(elapsed))
        masking = statuses[1]
        self.assertEqual((masking["names"], masking["rows"], masking["unit"]), (3, 1, "row"))
        asking = statuses[2]
        self.assertEqual(asking["model"], "example")
        self.assertEqual(asking["kb"], round(self.fake.with_suffix(".stdin").stat().st_size / 1024, 2))
        sent = self.fake.with_suffix(".stdin").read_text()
        self.assertEqual(dict(events)["context"]["text"], sent)
        self.assertEqual(json.loads(self.http(BASE + "/preview", body=self.body)[1])["text"], sent)
        self.assertIn("R1 ", sent)
        self.assertNotIn("other", sent)
        self.assertIn("[removed]", sent)
        answer = dict(events)["answer"]
        self.assertIn(HOST + " at " + IP, answer["text"])
        self.assertNotIn(PII[0], answer["text"])
        update = dict(self.body, id=answer["id"], rating=1)
        self.assertEqual(self.http(BASE + "/rate", body=update)[0], 200)
        history = self.http(self.history)[1]
        item = json.loads(history)["history"][0]
        self.assertEqual(item["rating"], 1)
        self.assertIn("host-01", item["answer"])
        with sqlite3.connect(self.root / "ask-act.sqlite") as db:
            audit = str(db.execute("SELECT * FROM ask_act_log").fetchall())
        for value in PII + [HOST, IP]:
            self.assertNotIn(value, sent + history + audit)
        self.assertEqual(self.save_pages({"ad": {"View": {"person": [fixture.PERSON], "group": []}}})[0], 303)
        self.assertFalse(json.loads(self.http(self.history, cn=fixture.PERSON)[1])["history"])
        self.assertEqual(self.http(BASE + "/save", body=update)[0], 200)
        self.assertTrue(json.loads(self.http(self.history, cn=fixture.PERSON)[1])["history"][0]["shared"])
        self.assertEqual(self.http(BASE + "/rate", body=update, cn=fixture.PERSON)[0], 404)

    def test_status_reduced_motion(self):
        static = Path(engine.__file__).parent / "static"
        css = (static / "ask-act.css").read_text()
        reduced = css.split("@media (prefers-reduced-motion:reduce)")[1]
        self.assertIn(".ask-spinner,.ask-caption,.ask-previous{animation:none}", reduced)
        self.assertIn("prefers-reduced-motion: reduce", (static / "ask-act.js").read_text())

    def test_no_mask_still_scrubs_demand(self):
        self.cfg.ask_act.pseudonymize = False
        self.demands.get_demand.return_value = dict(demand=dict(title=HOST), tap=dict(summary=SEED),
            messages=[dict(author="Jane Example", body="born 12 June 2003")], act_review=dict(summary="draft"))
        body = dict(self.body, key="DMNDN0000001", kind="demand")
        stream = self.http(BASE, body=body)[1]
        self.assertIn("event: answer", stream)
        self.assertIn("Name masking off, 4 sections", stream)
        sent = self.fake.with_suffix(".stdin").read_text()
        self.assertIn(HOST, sent)
        for part in ("S:fields", "S:tap", "S:discussion", "S:review", "draft"):
            self.assertIn(part, sent)
        for value in PII + ["12 June 2003"]:
            self.assertNotIn(value, sent)
        self.assertNotIn(HOST, self.http(BASE + "/history?kind=demand&key=DMNDN0000001")[1])

    def test_off_and_missing_key(self):
        self.cfg.ask_act = engine.Config({})
        self.assertIn("SA-ASK-01", self.http(self.history)[1])
        self.cfg.act_enabled = False
        for path, body in [(self.history, None)] + [(BASE + part, {}) for part in ("", "/stop", "/save", "/rate", "/preview")]:
            code, out, _ = self.http(path, body=body)
            self.assertEqual((code, json.loads(out)["error"]), (403, sp.ACT_OFF_ERROR))
        for path in ("/reports/ad/42.html", "/demands"):
            self.assertNotIn("ask-act.js", self.http(path)[1])

    def test_access_csrf_and_stale_page(self):
        self.assertEqual(self.http(BASE, body=self.body, csrf=False)[0], 403)
        for path, body in [(self.history, None), (BASE, self.body), (BASE + "/preview", self.body),
                           (BASE, dict(self.body, kind="demand", key="DMNDN0000001"))]:
            self.assertEqual(self.http(path, body=body, cn=fixture.PERSON)[0], 403)
        self.assertEqual(self.save_pages({"ad": {"View": {"person": [fixture.PERSON], "group": []}}})[0], 303)
        self.assertIn("event: answer", self.http(BASE, body=self.body, cn=fixture.PERSON)[1])
        self.assertEqual(self.http(BASE + "/save", body=self.body, cn=fixture.PERSON)[0], 403)
        self.page.write_text("changed")
        self.assertEqual(self.http(BASE, body=self.body)[0], 409)

    def test_limits_and_stop(self):
        cfg = self.cfg.ask_act
        cfg.parallel, cfg.per_user = 2, 1
        with ThreadPoolExecutor() as pool:
            future = pool.submit(self.http, BASE, body=dict(self.body, question="pause"))
            pidfile = self.fake.with_suffix(".pid")
            for _ in range(300):
                if pidfile.exists() and pidfile.stat().st_size:
                    break
                time.sleep(.01)
            pid = int(pidfile.read_text())
            self.assertEqual(self.http(BASE, body=dict(self.body, request_id="q2"))[0], 429)
            self.assertTrue(engine.reserve(cfg, "other", "q1"))
            self.addCleanup(engine.release, "other", "q1")
            self.assertFalse(engine.reserve(cfg, "third", "q1"))
            self.assertEqual(self.http(BASE + "/stop", body=self.body)[0], 200)
            result = future.result(timeout=3)
            self.assertIn("SA-ASK-04", result[1])
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)
        self.assertIn("SA-ASK-02", self.http(BASE, body=dict(self.body, question="fail"))[1])
        cfg.timeout = 0.1
        self.assertIn("SA-ASK-03", self.http(BASE, body=dict(self.body, question="pause"))[1])


if __name__ == "__main__":
    unittest.main()
