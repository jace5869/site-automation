#!/usr/bin/env python3
"""1.190.0: failures are isolated, private sources never count and links never launch."""
import json
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

import test_page_access_1680 as fixture
import to_fix as tf

sp = fixture.sp
PERSON = fixture.PERSON


class Problems(unittest.TestCase):
    def test_one_line_per_problem_worst_then_oldest(self):
        def row(key, ident, sev, age, **extra):
            return tf.item(key, ident, sev, "Problem", "app01", "/portal/", age, "", "", **extra)
        items = [row("reports", 1, "warn", 2, quiet=True), row("jobs", 4, "crit", 3),
                 row("findings", 2, "crit", 1, ticket="INC0012345"), row("ops", 5, "info", 4),
                 row("tickets", 3, "warn", 1, ticket="INC0012345")]
        doc, _ = tf.build({"jobs": lambda: items + items}, 100)
        self.assertEqual([x["id"] for x in doc["items"]], ["findings:2", "jobs:4", "reports:1", "ops:5"])
        self.assertEqual((doc["n"], doc["crit"], doc["quiet"]), (2, 2, 2))

    def test_hide_1990_verified_storage_only_before_host_totals(self):
        finding = dict(title="vol_1", id="vol_1", severity="critical", evidence="Renewed by hand")
        data = [dict(finding, storage_kind="vol", storage_id="SITEA:s:vol_1"),
                dict(finding, storage_kind="vol", storage_id="SITEA:s2:vol_1"),
                dict(finding, id="cert:app01:vol_1", severity="warning")]
        server = dict(host="app01", findings=data, status="critical")
        policy = Mock()
        policy.finding.return_value = False
        out = tf.filtered_server(server, policy, {("vol", "SITEA:s:vol_1")})
        self.assertEqual(out["findings"], data[1:])
        self.assertEqual(len(server["findings"]), 3)
        report = dict(job="1", when=1, href="/portal/")
        rows = list(tf.findings([(report, out)], "/", {}, {}, False))
        answer, hosts = tf.build({"findings": lambda: rows}, 100)
        self.assertEqual((answer["n"], answer["crit"], len(hosts["app01"])), (1, 0, 1))

    def test_hidden_critical_storage_note_only(self):
        for n, phrase in ((None, ""), (0, ""), (1, "1 critical storage object is"),
                          (2, "2 critical storage objects are")):
            doc = dict(causes=[])
            if n is not None:
                doc["hx"] = dict(n=dict(critKept=n))
            answer = tf.snapshot("/portal/", PERSON, {}, {}, {"ops": lambda: doc}, 0)[0]
            expected = phrase + " hidden or ignored on VI & NetApp and not listed here." if phrase else ""
            self.assertEqual(answer["sources"][0]["note"], expected)
            self.assertEqual((answer["items"], answer["n"], answer["crit"]), ([], 0, 0))

    def test_each_source_fails_alone(self):
        for bad in tf.LABELS:
            providers = {k: Mock(return_value=[]) for k in tf.LABELS}
            providers[bad].side_effect = RuntimeError("sensitive")
            doc, _ = tf.build(providers, 100)
            self.assertEqual([s["key"] for s in doc["sources"] if not s["ok"] and s["why"]], [bad])
            self.assertNotIn("sensitive", json.dumps(doc))

    def test_failed_runs(self):
        def job(i, status, target="app01", age=1):
            return dict(action="check", title="Disk check", target=target, id=i, status=status,
                        started=500000-age, group={"key": "linux"})
        rows = [job(6, "successful"), job(5, "failed"), job(4, "error", "app02"), job(3, "failed", "app02"),
                job(2, "running"), job(1, "failed", "app03", 259201)]
        self.assertEqual([r["where"] for r in tf.jobs(rows, "/portal/", {}, 500000)], ["app02"])
        self.assertFalse(list(tf.tickets([dict(assignee="Other")], "ME", "/portal/")))

    def test_no_untrusted_command(self):
        for name in ("app01;id", "app01\n", "$(id)", "a'|x", "-flag", "a\u202eb"):
            for kind in ("host_load", "cert", "disk_full"):
                self.assertFalse(tf.commands(kind, name))
        self.assertIn("'app01'", tf.commands("host_load", "app01")[0]["text"])

    def test_one_builder_even_on_failure(self):
        cache = tf.Cache(45)
        def work():
            time.sleep(.02)
            return 1
        build = Mock(side_effect=work)
        with ThreadPoolExecutor(5) as pool:
            self.assertEqual(list(pool.map(lambda _: cache.get("ME", build), range(10))), [1]*10)
        build.assert_called_once()
        bad = Mock(side_effect=ValueError("could not read"))
        for _ in range(2):
            self.assertRaises(ValueError, cache.get, "OTHER", bad)
        bad.assert_called_once()


class Scoped(unittest.TestCase):
    setUp = fixture.PageAccess.setUp
    http = fixture.PageAccess.http
    seed_pages = fixture.PageAccess.seed_pages

    def test_hidden_sources_and_cost(self):
        self.seed_pages({})
        self.cfg.reports = str(self.root)
        (self.root / "index.json").write_text(json.dumps({"reports": [
            dict(name="Active Directory - health report", status="unknown", latest="ad/latest.html"),
            dict(name="Health", status="unknown", latest="linux/latest.html")]}))
        with patch.object(self.portal, "job_list", return_value=[]) as jobs, patch.object(tf, "queue") as tickets:
            self.assertIsNone(self.portal.summary(PERSON)["tofix"])
            jobs.reset_mock()
            for _ in range(2):
                code, text, _ = self.http("/api/tofix", PERSON)
                self.assertEqual(code, 200)
                doc = json.loads(text)
                self.assertEqual({s["key"] for s in doc["sources"]}, {"jobs", "reports", "findings"})
                self.assertFalse([s for s in doc["sources"] if s["key"] == "findings"][0]["ok"])   # no data file: not checked
                self.assertEqual([x["title"] for x in doc["items"]], ["Health"])
                self.assertEqual(doc["quiet"], 1)
            jobs.assert_called_once()
            tickets.assert_not_called()
            self.assertEqual(self.portal.summary(PERSON)["tofix"], 0)
            self.seed_pages({"ad": {"View": {"group": [], "person": [PERSON]}}})
            self.assertIsNone(self.portal.summary(PERSON)["tofix"])

    def test_authorized_providers_and_immediate_revocation(self):
        grant = {"View": {"group": [], "person": [PERSON]}}
        self.seed_pages({"ops": grant, "insights": grant})
        cause = dict(obj_name="app01", kind="host_down", obj_kind="host", id="down",
                     sev="crit", title="Host down", where="SITEA", since=1, impact={}, next="Check", age="1h",
                     chain={}, links=[])
        queue = [dict(number="INC0012345", assignee=PERSON, reasons="due", age=2, title="Due soon")]
        with patch.object(sp.ops_model, "build_ops_model", return_value={"causes": [cause]}) as ops, \
                patch.object(tf, "queue", return_value=queue) as tickets:
            for _ in range(2):
                doc = json.loads(self.http("/api/tofix", PERSON)[1])
                self.assertEqual((doc["n"], doc["crit"]), (2, 1))
            self.seed_pages({})
            self.assertIsNone(self.portal.summary(PERSON)["tofix"])
            code, text, _ = self.http("/api/tofix", PERSON)
            self.assertEqual(code, 200)                    # read again at once, without the pages taken away
            self.assertEqual((json.loads(text)["n"], json.loads(text)["items"]), (0, []))
            self.assertNotIn("app01", text)
            self.assertNotIn("INC0012345", self.http("/api/find?q=INC", PERSON)[1])
            ops.assert_called_once()
            tickets.assert_called_once()

    def test_unread_hosts_are_no_all_clear(self):
        self.seed_pages({"ops": {"View": {"group": [], "person": [PERSON]}}})
        for incomplete in (True, False):
            verdict = dict(sev="notread" if incomplete else "ok", incomplete=incomplete)
            doc = dict(causes=[], vcenters=[], read=dict(total=2, ok=2, not_read=[]), verdict=verdict)
            self.portal.fix_cache.values.clear()
            with patch.object(sp.ops_model, "build_ops_model", return_value=doc):
                sources = json.loads(self.http("/api/tofix", PERSON)[1])["sources"]
            self.assertEqual([s["ok"] for s in sources if s["key"] == "ops"], [not incomplete])

    def test_queue_without_names_says_so(self):
        for name, said in ((None, True), ("OTHER", False)):
            rows = [dict(number="INC0012345", assignee=name, reasons="breached", age=2, title="Late")]
            answer = tf.snapshot("/portal/", PERSON, {}, {}, {"tickets": lambda rows=rows: rows}, 0)[0]
            self.assertEqual((answer["sources"][0]["ok"], bool(answer["sources"][0]["note"])), (True, said))

    def test_summary_follows_a_revoked_grant_at_once(self):
        self.seed_pages({})
        with patch.object(self.portal, "job_list", return_value=[]) as jobs:
            for _ in range(2):
                self.portal.summary(PERSON)
            jobs.assert_called_once()
            with patch.object(self.cfg, "template_grant_keys", return_value={"job_1": "Example"}):
                self.portal.summary(PERSON)
            self.assertEqual(jobs.call_count, 2)
            self.portal.summary(PERSON)
            self.assertEqual(jobs.call_count, 3)

    def test_waiting_workflow_and_failed_run_cost(self):
        self.seed_pages({})
        for jid in (1, 2):
            self.portal.log.add(dict(event="launch", job_id=jid, action="example", user=PERSON, limit="app01"))
        self.portal.pend = (time.time(), (200, {"rows": [{"summary_fields": {"source_workflow_job": {"id": 2}}}]}))
        result = (200, {"results": [dict(id=2, status="running"), dict(id=1, status="failed")]})
        with patch.object(self.portal.aap, "call", return_value=result) as request:
            row = self.portal.job_list(PERSON)[0]
            self.assertTrue(row["waiting"])
            self.assertEqual(row["status"], "waiting for approval")
            request.reset_mock()
            for _ in range(2):
                doc = json.loads(self.http("/api/tofix", PERSON)[1])
                self.assertEqual([x["id"] for x in doc["items"]], ["jobs:1"])
            request.assert_called_once()

    def test_published_findings(self):
        self.seed_pages({})
        self.cfg.reports = str(self.root)
        row = dict(name="Linux health", latest="latest.html", job=17)
        (self.root / "index.json").write_text(json.dumps({"reports": [row]}))
        action = self.portal.actions["example"]
        action.update(kinds=["disk_full"], button="Clean up")
        f = dict(id="disk:/var", title="Disk full", severity="critical", hint="never copy this", buttons=[
            dict(action="example", url="https://corp.example.mil/actions/example?target=app01&report_job=17&finding_id=disk_full:app01:/var")])
        doc = {"job": 17, "report": {"sections": [{"server_view": True, "servers": [{"host": "app01", "findings": [f, f]}]}]}}
        (self.root / "latest.json").write_text(json.dumps(doc))
        code, text, _ = self.http("/api/tofix", "DEFAULT")
        self.assertEqual(code, 200)
        self.assertNotIn("never copy", text)
        items = json.loads(text)["items"]
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0]["buttons"][0]["href"].startswith(self.cfg.path + "actions/example?"))
        self.assertEqual(self.portal.summary("DEFAULT")["tofix"], 1)
        self.assertEqual([s["ok"] for s in json.loads(text)["sources"] if s["key"] == "findings"], [True])
        (self.root / "latest.json").write_text(json.dumps(dict(doc, job=16)))      # another run's data
        self.portal.fix_cache.values.clear()
        doc = json.loads(self.http("/api/tofix", "DEFAULT")[1])
        self.assertEqual([s["ok"] for s in doc["sources"] if s["key"] == "findings"], [False])


if __name__ == "__main__":
    unittest.main()
