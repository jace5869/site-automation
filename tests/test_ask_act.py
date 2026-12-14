#!/usr/bin/env python3
"""Exercise the actual HTTP handlers, SQLite and an isolated fake ACT process without sockets."""
import json
import os
import re
import shutil
import sqlite3
import subprocess
import time
import unittest
from unittest.mock import Mock, patch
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
SEED = "Email %s | phone %s | SSN %s | DoD ID %s | DOB: %s\ncard %s" % tuple(PII)
FAKE = """
import json, os, sys, pathlib, time
assert all(os.environ[k] == v for k,v in dict(ACT_TOOLS="0", ACT_JSON_MODE="0",
    ACT_PREFILL="0", ACT_NO_BANNER="1", ACT_PSEUDONYMIZE="1", ACT_PROVIDER="genai").items())
assert "PORTAL_AAP_TOKEN" not in os.environ
assert "--non-interactive" in sys.argv and "--allow-piped-upload" in sys.argv
if "Rewrite" in sys.argv[-1]:
    assert "executive summary" in sys.argv[-1]
else:
    assert "[R12]" in sys.argv[-1] and "[S:tap]" in sys.argv[-1]
text = sys.stdin.read()
pathlib.Path(__file__).with_suffix(".stdin").write_text(text)
if "pause" in text:
    pathlib.Path(__file__).with_suffix(".pid").write_text(str(os.getpid()))
    time.sleep(20)
if "fail" in text:
    sys.exit(1)
answer = "host-01 at ip-01 [R1] [S:tap] reader@corp.example.mil"
if "S:file-12" in text:
    answer += " [S:file-12]"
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

    def test_container_evidence(self):
        c = dict(name="api-main", owner="root", id="a" * 64, image="example", state="running", health="unhealthy",
                 restarts=0, ports={"80/tcp": []}, created="yesterday", started="today", reasons=["timeout"],
                 warnings=["slow"], pod="worker", labels={"com.docker.compose.project": "tools"})
        doc = dict(hosts=[dict(name=HOST, containers=[c, dict(c, name="other", id="b" * 64)])])
        identity = [HOST, "root", c["id"]]
        key = json.dumps(identity)
        read = Mock(return_value="oldest\n" + "middle\n" * 200 + "password=secret\nnewest")
        cfg = self.cfg.ask_act
        cfg.max_chars = 600
        context = engine.container_context(doc, key, None, "logs", 42, read)
        read.assert_called_once_with(42, tuple(identity), "logs")
        sent = engine.preview(cfg, "", context)
        self.assertIn("api-main", context[1][0])
        for word in ("S:container", "name: person-", "tools", "timeout", "slow", "worker", "yesterday", "today",
                     "restarts: 0", "80/tcp", "S:logs", "newest", "[removed]"):
            self.assertIn(word, sent["text"])
        for word in ("oldest", "secret", HOST, "other"):
            self.assertNotIn(word, sent["text"])
        self.assertIn("newest", sent["notice"])
        self.assertLessEqual(len(sent["text"].split("\n\n", 1)[1]), 600)
        cfg.max_chars = 150
        small = engine.preview(cfg, "", context)
        self.assertIn("newest", small["text"])
        self.assertIn("facts shortened", small["notice"])
        cfg.max_chars = 600
        read.return_value = {"unit": "api.service"}
        inspect = engine.container_context(doc, key, None, "inspect", 43, read)
        self.assertIn("S:inspect", inspect[1][1])
        self.assertIn("api.service", inspect[1][1])
        self.assertEqual(engine.citations("[S:container] [S:logs] [S:inspect]"), ["S:container", "S:logs", "S:inspect"])
        fleet = engine.container_context(doc, "fleet", [1, 2], "logs", 42, read)
        self.assertIn("R2 Host", fleet[1][1])
        self.assertNotIn("other", str(fleet))
        self.assertIsNone(engine.container_context(doc, '["other","root","id"]', None, "logs", 42, read))
        self.assertEqual(read.call_count, 2)
        with patch.dict(c, name="logs"):
            context = engine.container_context(doc, key, None, "logs", 42, read)
            self.assertIn("S:logs", engine.preview(cfg, "", context)["text"])

    def test_container_permissions_and_output(self):
        import containers_page
        c = dict(name="worker", owner="root", id="abc")
        page = dict(kind="container", key=json.dumps([HOST, "root", "abc"]), pane="logs",
                    job_id=42, question="Why?", request_id="q2", output="forged")
        history = BASE + "/history?" + urlencode(dict(kind="container", key=page["key"]))
        for url, body in [(BASE, page), (BASE + "/preview", page), (history, None)]:
            self.assertEqual(self.http(url, body=body, cn=fixture.PERSON)[0], 403)
        self.save_pages({"containers": {"View": {"person": [fixture.PERSON], "group": []}}})
        self.assertIn('id="ask-act"', self.http("/containers", cn=fixture.PERSON)[1])
        template = "Podman - container action"
        values = dict(target=HOST, podman_user="root", podman_container="abc", podman_action="logs")
        rec = dict(action="podman_action", kind="job", template_name=template, limit=HOST, values=values)
        job = dict(id=42, name=template, limit=HOST, extra_vars=json.dumps(values), artifacts=dict(podman_result="verified"))
        self.portal.launched = Mock(return_value={42: rec})
        self.portal.may_see = Mock(return_value=False)
        self.portal.aap.call = Mock(return_value=(200, job))
        self.cfg.report_db = True

        def preview(**changes):
            code, data, _ = self.http(BASE + "/preview", cn=fixture.PERSON, body=dict(page, **changes))
            self.assertEqual(code, 200, data)
            self.assertNotIn("forged", data)
            return json.loads(data)["text"]

        missing = "logs not loaded - open Logs first"
        with patch.object(containers_page, "read", return_value={"hosts": [dict(name=HOST, containers=[c])]}):
            stale = dict(page, read_at="old")
            self.assertEqual(self.http(BASE + "/preview", cn=fixture.PERSON, body=stale)[0], 409)
            self.assertIn(missing, preview())
            self.portal.may_see.assert_called_once_with(fixture.PERSON, rec)
            self.portal.may_see.return_value = True
            self.assertIn(missing, preview(job_id=41))
            self.assertIn(missing, preview(pane="inspect"))
            for k in values:
                with patch.dict(values, {k: "other"}):
                    self.assertIn(missing, preview())
            self.portal.aap.call.assert_not_called()
            self.assertIn("verified", preview())
            self.portal.aap.call.assert_called_once_with("GET", "jobs/42/")
            with patch.dict(job, extra_vars=dict(values, podman_container="different")):
                self.assertIn(missing, preview())
            job["name"] = "Other"
            self.assertIn(missing, preview())
            self.assertIn("event: answer", self.http(BASE, body=page, cn=fixture.PERSON)[1])
            self.assertIn("Why?", self.http(history, cn=fixture.PERSON)[1])
        self.cfg.operations = False
        self.assertEqual(self.http(history, cn=fixture.PERSON)[0], 403)
        self.cfg.operations, self.cfg.act_enabled = True, False
        self.assertNotIn('id="ask-act"', self.http("/containers", cn=fixture.PERSON)[1])
        self.assertEqual(self.http(BASE, body=page, cn=fixture.PERSON)[0], 403)

    def test_container_button(self):
        script = (Path(engine.__file__).parent / "static/containers.js").read_text()
        self.assertNotIn("act_triage", script)
        self.assertIn("window.askActContainer(", script)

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

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_inline_citations(self):
        js = (Path(engine.__file__).parent / "static/ask-act.js").read_text()
        renderer = js[js.index("  const sections ="):js.index("  function showSource")]
        subprocess.run(["node", "-e", """
const assert = require("assert").strict;
const el = () => Object.assign([], {append: Array.prototype.push});
const button = (label, click) => ({label, click});
const $ = () => true, clicks = [], showSource = ref => clicks.push(ref);
const title = "A".repeat(45);
const cell = {cloneNode: () => ({textContent: title, querySelectorAll: () => []})};
const rows = [() => ({cells: [cell]}), () => ({cells: [cell]})];
let report = true, current;
""" + renderer + """
const reply = el(), links = citations(reply, "Report\\nR1 example");
links.append("See [R1], ");
links.append("[R1] [R2] [R99] [S:tap] [S:missing]");
assert.equal(reply.map(x => x.label || x).join(""), "See R1, R1 R2 R99 S:tap S:missing");
assert.equal(links.refs.length, 1);
assert.equal(links.refs[0].label, "Row 1 · " + title.slice(0, 40));
assert.equal(links.refs[0].title, title);
reply.find(x => x.label).click();
links.refs[0].click();
assert.deepEqual(clicks, ["R1", "R1"]);
report = false;
const files = citations(el(), "Demand\\nS:file-12\\nS:file-13", [
  {id:"S:file-12", state:"sent"}, {id:"S:file-13", state:"left out (budget)"}
]);
files.append("[S:file-12] [S:file-13] [S:file-0] [S:file-1x]");
assert.equal(files.refs.length, 1);
files.refs[0].click();
assert.equal(clicks.pop(), "S:file-12");
const history = el(), sectionsInHistory = citations(history);
sectionsInHistory.append("[S:fields] [S:tap] [S:discussion] [S:review] [R1]");
assert.deepEqual(sectionsInHistory.refs.map(x => x.label), ["Fields", "TAP", "Discussion", "ACT review"]);
"""], check=True)

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_file_jump(self):
        js = (Path(engine.__file__).parent / "static/ask-act.js").read_text()
        show = js[js.index("  function showSource"):js.index("  function scope")]
        subprocess.run(["node", "-e", """
const assert = require("assert").strict, report = false, actions = [], current = null;
const close = () => actions.push("closed"), setTimeout = () => {};
const $ = selector => selector.startsWith("#") ? {
  classList: {add: name => actions.push(name)}, scrollIntoView: () => actions.push(selector)
} : {click: () => actions.push(selector)};
""" + show + """
showSource("S:file-12");
assert.deepEqual(actions, ['[data-act="tab/Artifacts"]', '[data-act="label-filter/All labels"]',
                           "closed", "ask-highlight", "#dm-file-12"]);
"""], check=True)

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
        for value in ("DOB: 2001-02-28", "SSN 123456789",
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
            ("MRN:\t123456, diagnosis:\tdiabetes", "MRN:\t[removed]"),
            ("123 /: 45 == 6789", "[removed]"),
            ("EDIPI / 1234\xa0 567890", "EDIPI / [removed]"),
            ("12:34:56:78:90", "[removed]"),
            ("12::3456 / 7890", "[removed]"),
            ("(202)\t / 555 := 0142", "[removed]"),
            ("+1 / (202) :- 555 . 0142", "[removed]"),
            ("555\xa0 / 0142", "[removed]"),
            ("4111 / 1111 :: 1111\t1111", "[removed]"),
            ("CN=TEST.USER.A.1234567890", "CN=TEST.USER.A.[removed]"),
            ("cell: 5550142", "cell: [removed]"),
            ("EDIPI #1234567890", "EDIPI #[removed]"),
            ("call 1.202.555.0142", "call [removed]"),
            ("date of birth:\t1980-12-31", "date of birth:\t[removed]"),
            ("authorization: Bearer placeholder", "authorization: [removed]"),
            ('{"password":"a\\"b","token":"c"}', '{"password":"[removed]","token":"[removed]"}'),
        ):
            with self.subTest(value=value):
                self.assertEqual(engine.scrub(value), expected)

    def test_scrub_sensitive_keys(self):
        for key in ("password passwd pwd secret token access_token refresh-token API.Key X-API-Key "
                    "client_secret authorization Proxy-Authorization cookie Set-Cookie private_key "
                    "D.O.B. date_of_birth birthdate SSN social_security MRN medical_record diagnosis "
                    "patient EDIPI DoD-ID home_address home_phone personal_email").split() + ["Date of Birth"]:
            for template in ('{"%s": "%s"}', "%s: %s", "%s=%s", "--%s=%s", "--%s %s"):
                with self.subTest(key=key, template=template):
                    self.assertEqual(engine.scrub(template % (key, "placeholder")),
                                     template % (key, "[removed]"))

    def test_scrub_gate_examples(self):
        for prefix, value in (
            ("Authorization: ", "Basic dXNlcjpwYXNzMQ=="),
            ("Authorization: ", "Bearer abcdef=="),
            ("X-API-Key: ", "placeholder"),
            ("access_token=", "placeholder"),
            ("--password=", "placeholder"),
            ("password=", "placeholder,more"),
            ("password=", "placeholder|more"),
            ("password: ", '"abc,def"'),
            ("D.O.B.: ", "1980-12-31"),
            ("diagnosis: ", "asthma, diabetes"),
            ("Home address: ", "12 Example St, Apt 7, Exampletown, NY 10001"),
            ("SSN: ", "123-45-6789"),
        ):
            with self.subTest(prefix=prefix, value=value):
                self.assertEqual(engine.scrub(prefix + value + "\r\nkeep"), prefix + "[removed]\r\nkeep")
        data = '{"dob":"1980-12-31","diagnosis":"diabetes","mrn":"123456","ssn":"123-45-6789","pwd":123,"job":42}'
        self.assertEqual(json.loads(engine.scrub(data)), dict.fromkeys(
            ("dob", "diagnosis", "mrn", "ssn", "pwd"), "[removed]") | {"job": 42})

    def test_scrub_label_space_id(self):
        # gate 4: digit-led values after an ID/birth label with only a space
        for value, want in (("DOB 2001-02-28", "DOB [removed]"), ("SSN 123 45 6789", "SSN [removed]"),
                            ("born 12/31/1980 in town", "born [removed] in town"), ("MRN 123456", "MRN [removed]"),
                            ("EDIPI 1234567890", "EDIPI [removed]"), ("dod id 1234567890", "dod id [removed]")):
            self.assertEqual(engine.scrub(value), want)
        for keep in ("Failed password for root from 192.0.2.1 port 52001 ssh2", "dob-db01 job 12345 failed",
                     "web-mrn01.corp.example.mil 2026-12-12 10:11:12"):
            self.assertEqual(engine.scrub(keep), keep)

    def test_mask_whole_labelled_names_and_section_ids(self):
        m = engine.Masker()
        out = m.mask("S:fields\nrequested_by: S. Ellis\nea_lead: Alex Rivera\nhost: web01 failed twice\nS:tap\nEllis agreed")
        self.assertIn("S:fields", out)
        self.assertIn("S:tap", out)
        self.assertNotIn("Ellis", out)
        self.assertNotIn("Rivera", out)
        self.assertIn("failed twice", out)
        self.assertEqual(m.unmask(out).splitlines()[1], "requested_by: S. Ellis")

    def test_scrub_known_limits(self):
        # Documented in "What the scrub does not catch". Check the preview.
        for value in ("12/31/1980 (DOB)", "Home address:\n12 Example St",
                      "The reader has asthma and lives on Example Street.",
                      "password placeholder", "diagnosis asthma"):
            self.assertEqual(engine.scrub(value), value)

    def test_scrub_adversarial(self):
        size = 600 * 1024
        for pattern in ("x@[", "1-1-1-", "aaaa:"):
            value = pattern * (size // len(pattern))
            start = time.monotonic()
            engine.scrub(value)
            self.assertLess(time.monotonic() - start, 1, pattern)

    def test_scrub_keeps_logs(self):
        for line in (
            "Failed password for root from 192.0.2.1 port 52001 ssh2",
            "2026-12-12T10:11:12+01:00 192.0.2.5 sshd[811]: Accepted publickey",
            "2026-12-12T10:11:12.123+01:00 192.0.2.1 error",
            "AAP job 12345 failed",
            "Patients-db01",
            "version 1.170.0",
            "v2.16.12",
            "4111 1111 1111 1112",
            "Password expires in 3 days",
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

    def test_question_secrets(self):
        question = ("Authorization: Basic placeholder\nBearer placeholder\n"
                    "password=placeholder passwd=placeholder secret=placeholder api_key=placeholder token=placeholder\n"
                    "-----BEGIN RSA PRIVATE KEY-----\nplaceholder\n-----END RSA PRIVATE KEY-----")
        stream = self.http(BASE, body=dict(self.body, question=question))[1]
        sent = self.fake.with_suffix(".stdin").read_text()
        with closing(sqlite3.connect(self.root / "ask-act.sqlite")) as db:
            logged = db.execute("SELECT question_masked FROM ask_act_log").fetchone()[0]
        self.assertNotIn("placeholder", stream + sent + logged)
        self.assertEqual(logged.count("[removed]"), 4)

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

    def test_servicenow_field_labels(self):
        extra = [dict(field="u_dob", label="DOB", value="2001-02-28"),
                 dict(field="u_scope", label="Scope", value="Pilot")]
        ctx = engine.demand_context(dict(sn_snapshot=dict(extra_fields=extra)))
        text = engine.preview(self.cfg.ask_act, "check", ctx)["text"]
        self.assertNotIn("2001-02-28", text)
        self.assertIn("DOB: [removed]", text)
        self.assertIn("Scope: Pilot", text)

    def test_servicenow_multiline_masking(self):
        snapshot = dict(description="123-45-6789\n100 users",
                        extra_fields=[dict(label="Contacts", value="202-555-0101\n202-555-0102")])
        ctx = engine.demand_context(dict(sn_snapshot=snapshot))
        text = engine.preview(self.cfg.ask_act, "check", ctx)["text"]
        self.assertIn("description: [removed]\n  100 users", text)
        self.assertIn("Contacts: [removed]\n  [removed]", text)

    def test_servicenow_sensitive_label_hides_every_line(self):
        snapshot = dict(extra_fields=[dict(label="Password", value="\nswordfish"),
                                      dict(label="Date of birth", value="note\n1980-12-31"),
                                      dict(field="u_home_phone", label="Contact", value="x\n202-555-0101")])
        text = engine.preview(self.cfg.ask_act, "check", engine.demand_context(dict(sn_snapshot=snapshot)))["text"]
        for secret in ("swordfish", "1980-12-31", "202-555-0101"):
            self.assertNotIn(secret, text)
        self.assertIn("Contact: [removed]", text)

    def test_demand_file_budget(self):
        cfg = self.cfg.ask_act
        cfg.pseudonymize = False
        files = [dict(id=i, file_name=name, text_status="read", text="x"*100, uploaded_at=str(i))
                 for i, name in enumerate(("plan.docx", "brief.pdf", "list.xlsx", "notes.md"), 1)]
        files[1].update(source="servicenow", label="TAP")
        for i, status in enumerate((None, "no_text", "unsupported", "too_big", "failed"), 5):
            files.append(dict(id=i, file_name="item.txt", text_status=status))
        detail = dict(demand=dict(title="SITEA"), sn_snapshot=dict(sys_id="record", opened_at="yesterday",
                      extra_fields=[dict(field="custom", label="Custom", value="value here")]),
                      tap="scope", act_review=dict(summary="draft"),
                      messages=[dict(body="old"), dict(body="new")], attachments=files)
        ctx = engine.demand_context(detail)
        sent = engine.preview(cfg, "check", ctx)
        sequence = ["S:fields", "sys_id: record", "opened_at: yesterday", "value here", "S:tap", "S:review",
                    "S:discussion", "new", "old", "S:file-2", "brief.pdf | ServiceNow | TAP",
                    "S:file-1", "plan.docx | portal", "S:file-4", "S:file-3"]
        self.assertEqual(sorted(sequence, key=sent["text"].index), sequence)
        evidence = sent["text"].split("\n\n", 1)[1]
        cfg.max_chars = evidence.index("x"*100, evidence.index("S:file-1")) + 15
        sent = engine.preview(cfg, "check", ctx)
        self.assertEqual(len(sent["text"].split("\n\n", 1)[1]), cfg.max_chars)
        self.assertCountEqual([f["state"] for f in sent["files"]], ["sent", "shortened (15 of 100 chars)",
                              "left out (budget)", "left out (budget)", "not read yet", "no text (scanned/picture)",
                              "unsupported", "too big", "failed"])
        self.assertEqual(engine.citations("[S:file-2] [S:file-0] [S:file-01] [S:file-x]"), ["S:file-2"])
        cfg.max_chars = 10
        cut = engine.preview(cfg, "check", ctx)
        self.assertEqual(len(cut["files"]), 9)
        self.assertNotIn("S:file-", cut["text"])

    def test_attachment_access_and_masking(self):
        self.demands.get_demand.return_value = dict(demand=dict(title="SITEA"), attachments=[
            dict(id=12, file_name="plan.txt", text_status="read", text=HOST + " " + SEED)])
        body = dict(self.body, key="DMNDN0000001", kind="demand")
        for path in (BASE, BASE + "/preview"):
            self.assertEqual(self.http(path, body=body, cn=fixture.PERSON)[0], 403)
        self.demands.attachment_text.assert_not_called()
        preview = json.loads(self.http(BASE + "/preview", body=body)[1])
        self.assertIn("S:file-12", preview["text"])
        self.assertIn("event: answer", self.http(BASE, body=body)[1])
        self.assertEqual(preview["text"], self.fake.with_suffix(".stdin").read_text())
        self.assertIn("[S:file-12]", self.http(BASE + "/history?kind=demand&key=DMNDN0000001")[1])
        for value in PII + [HOST]:
            self.assertNotIn(value, preview["text"])

    def test_no_mask_still_scrubs_demand(self):
        self.cfg.ask_act.pseudonymize = False
        self.demands.get_demand.return_value = dict(demand=dict(title=HOST), tap=dict(summary=SEED),
            messages=[dict(author="Jane Example", body="DOB: 12 June 2003")], act_review=dict(summary="draft"))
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

    def test_formalize_draft_only(self):
        path = BASE + "/formalize"
        self.cfg.ask_act.pseudonymize = False
        self.demands.get_demand.return_value = dict(demand=dict(title="unrelated"))
        body = dict(kind="demand", key="DMNDN0000001", request_id="draft", tone="executive",
                    draft="Review " + HOST + " " + IP + " " + SEED)
        self.assertEqual(self.http(path, body=body, csrf=False)[0], 403)
        self.assertEqual(self.http(path, body=body, cn=fixture.PERSON)[0], 403)
        self.assertEqual(self.http(path, body=dict(body, tone="unknown"))[0], 400)
        code, stream, _ = self.http(path, body=body)
        self.assertEqual(code, 200, stream)
        self.assertIn("event: answer", stream)
        self.assertIn(HOST + " at " + IP, stream)
        sent = self.fake.with_suffix(".stdin").read_text()
        with closing(sqlite3.connect(self.root / "ask-act.sqlite")) as db:
            logged = db.execute("SELECT question_masked FROM ask_act_log WHERE page_kind='formalize'").fetchone()[0]
        self.assertEqual(sent, logged)
        self.assertIn("host-01", sent)
        for value in PII + [HOST, IP, "unrelated"]:
            self.assertNotIn(value, sent)
        self.demands.add_message.assert_not_called()

    def test_off_and_missing_key(self):
        self.cfg.ask_act = engine.Config({})
        self.assertIn("SA-ASK-01", self.http(self.history)[1])
        self.cfg.act_enabled = False
        for path, body in [(self.history, None)] + [(BASE + part, {}) for part in ("", "/stop", "/save", "/rate", "/preview", "/formalize")]:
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
