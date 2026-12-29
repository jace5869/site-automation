#!/usr/bin/env python3
"""Ask ACT changes subjects without losing the thread. No live model or inventory."""
import json
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

FILES = Path(__file__).resolve().parents[1] / "roles/site_portal_stack/files"
sys.path.insert(0, str(FILES))

import ask_act  # noqa: E402
import ask_vmware as vm  # noqa: E402
import test_ask_context_1910 as page  # noqa: E402
import test_ops_glance_1890 as glance  # noqa: E402
from render_field_148 import CdpClient, find_browser  # noqa: E402


def reading(obj, name=""):
    return {"object": obj, "where": [{"field": "name", "op": "eq", "value": name}] if name else []}


class Topics(unittest.TestCase):
    def test_pairs(self):
        first = {
            "List VMs": reading("vm"),
            "Which volumes are full?": reading("volume"),
            "Show host esx01.corp.example.mil": reading("host", "esx01.corp.example.mil"),
            "List datastore ds-01": reading("datastore", "ds-01"),
            "Host alpha": reading("host", "alpha"),
        }
        vms, volumes, host, ds, alpha = first
        pairs = [
            (vms, "datastores under 20%", "fresh"),
            (vms, "data stores", "fresh"),
            (host, "esx02.corp.example.mil", "fresh"),
            (alpha, "host beta", "fresh"),
            (ds, "and ds-02?", "model-decides"),
            (ds, "free space for ds-01?", "model-decides"),
            (host, "What is the CPU usage on esx01.corp.example.mil?", "model-decides"),
            (alpha, "host beta memory", "fresh"),
            (vms, "how many?", "model-decides"),
            (vms, "only powered off", "follow-up"),
            (vms, "only in SITEA", "follow-up"),
            (vms, "sort by memory", "follow-up"),
            (vms, "and with 256 GB", "follow-up"),
            (vms, "What about those?", "follow-up"),
            (vms, "which ones?", "follow-up"),
            (vms, "and their CPU?", "follow-up"),
            (vms, "What needs attention now?", "fresh"),
            (vms, "Which cluster has room for 2 VMs with 4 CPUs and 16 GB?", "fresh"),
            (vms, "room for 5 VMs", "fresh"),
            (vms, "Which VMs have the most memory?", "fresh"),
            (vms, "How much free space is available?", "model-decides"),
            (vms, "show all VMs", "fresh"),
            (vms, "VM app01", "fresh"),
            (vms, "on cluster cl-01", "fresh"),
            (vms, "in vCenter vc01", "fresh"),
            (vms, "ESXi hosts", "fresh"),
            (volumes, "SnapMirror copies", "fresh"),
            (volumes, "snap mirrors", "fresh"),
            (volumes, "only on SVM svm-02", "model-decides"),
            (volumes, "aggregate aggr01", "fresh"),
            (volumes, "snapshots", "fresh"),
            (volumes, "vol_arch", "fresh"),
            (volumes, "and the oldest?", "follow-up"),
        ]
        for before, after, expected in pairs:
            with self.subTest(first=before, second=after):
                self.assertEqual(vm.question_kind(after, first[before]), expected)

    def test_refinements_and_subjectless_questions(self):
        vms = {"object": "vm", "where": [{"field": "cluster", "op": "eq", "value": "SITEA-CL1"}]}
        volumes = {"object": "volume", "where": [{"field": "svm", "op": "eq", "value": "svm1"}]}
        for old, question, expected in (
            (vms, "only those on host esx01.corp.example.mil", "model-decides"),
            (vms, "only on datastore ds-01", "model-decides"),
            (vms, "sort by host", "follow-up"),
            (vms, "only the ones with snapshots", "model-decides"),
            (vms, "and with more than 2 disks", "model-decides"),
            (vms, "which of them are on cluster SITEA-CL1", "model-decides"),
            (vms, "which of those have alarms", "model-decides"),
            (volumes, "only in aggregate aggr1", "model-decides"),
            (volumes, "only those with a snapmirror copy", "model-decides"),
            ({}, "why are these hosts red?", "model-decides"),
            ({}, "explain the second problem", "model-decides"),
            ({}, "which of those servers need a reboot?", "model-decides"),
            ({}, "how many are critical", "model-decides"),
            (vms, "how many are powered off", "model-decides"),
            ({}, "what does the page show?", "model-decides"),
            (vms, "show those VMs again", "follow-up"),
            (vms, "order by host descending", "follow-up"),
            (vms, "explain the third one", "follow-up"),
            (vms, "which host finished first?", "fresh"),
            (vms, "Which cluster has room for 4 more VMs of 8 CPU / 64 GB?", "fresh"),
            (vms, "What should I check first for those alarms?", "fresh"),
        ):
            with self.subTest(question=question):
                self.assertEqual(vm.question_kind(question, old), expected)

    def test_filters_in_groups_and_joins(self):
        old = reading("volume")
        old["where"] = [{"any": [{"field": "svm", "op": "in", "value": ["svm-01", "svm-02"]}]}]
        self.assertEqual(vm.question_kind("only on SVM svm-02", old), "follow-up")
        self.assertEqual(vm.question_kind("only on SVM svm-03", old), "model-decides")
        old = dict(reading("vm"), join=[reading("host", "esx01")])
        self.assertEqual(vm.question_kind("only on ESX01", old), "follow-up")
        self.assertEqual(vm.question_kind("only on esx02", old), "model-decides")

    def test_context_is_metadata_even_for_room_and_older_replies(self):
        for query in (reading("vm"), reading("volume"), {"room": {"count": 2, "vcpus": 4, "memory_gb": 16}}):
            for decision in ("fresh", "merged", None):
                reply = dict(query, context=decision) if decision else query
                parsed = vm.parse_model_reply("BEGIN_ACT_ANALYSIS\n%s\nEND_ACT_ANALYSIS" % json.dumps(reply))
                self.assertEqual(parsed["context"], decision or "merged")
                self.assertEqual(parsed["query"], query)
                self.assertFalse(vm.validate_query(parsed["query"])["problems"])
        self.assertTrue(vm.parse_model_reply('{"object":"host","context":"maybe"}')["error"])
        self.assertTrue(vm.validate_query({"object": "volume", "ask_key": "ca-" + "0" * 16})["problems"])


class AskPortal(unittest.TestCase):
    def setUp(self):
        self.t = page.AskContext1910()
        self.addCleanup(self.t.doCleanups)
        self.t.setUp()
        # The main datastore rolls up to an aggregate. Make the local store a separate problem.
        inputs = glance.fixture.make_rich_fixture()
        stores = inputs[0]["sources"]["vc:vc01.sitea.corp.example.mil"]["snap"]["datastores"]
        next(s for s in stores if s["name"] == "ds_sitea_local")["free"] = 1
        with patch.object(glance.fixture, "make_rich_fixture", return_value=inputs):
            doc = glance.rich()
        self.problems = [next(c for c in doc["causes"] if c["obj_kind"] == k) for k in ("ds", "vol", "snapmirror")]
        builder = patch.object(page.sp.ops_model, "build_ops_model", return_value=doc)
        builder.start()
        self.addCleanup(builder.stop)

    def ask(self, question, previous=None, code=200, **extra):
        status, out, _ = self.t.http("/api/ask-act/vmware", body=dict(
            {"question": question, "reading": previous, "stream": False}, **extra))
        self.assertEqual(status, code, out)
        if out.startswith("event:"):
            self.assertIn("event: answer", out)
            out = out.split("event: answer\ndata: ")[1]
        return json.loads(out)

    @patch.object(ask_act, "run_prompt")
    def test_three_problems_linked_and_typed_without_model_key(self, model):
        self.t.cfg.ask_act = ask_act.Config({})
        previous = reading("host", "esx01")
        for linked in (True, False):
            for c in self.problems:
                term = c["title"] if linked or c["obj_kind"] == "vol" else c["obj_name"]
                answer = self.ask("What should I check first for " + term + "?", previous,
                                  **({"ask_key": c["ask_key"]} if linked else {}))
                self.assertTrue(answer["fresh"])
                self.assertEqual(answer["total"], 1, answer)
                self.assertEqual(answer["mark_keys"], [c["ask_key"]])
                for value in (c["title"], c["impact"]["text"], c["next"]):
                    self.assertIn(value, answer["rows"][0])
                previous = answer["reading"]
                self.assertEqual(previous.get("ask_key"), c["ask_key"] if linked else None)
                self.assertEqual(previous["where"], [] if linked else [{"any": [
                    {"field": f, "op": "contains", "value": term} for f in ("object", "title")]}])
        model.assert_not_called()

    @patch.object(ask_act, "run_prompt")
    def test_key_is_exact_even_when_text_matches_several_and_csv_and_rerun_keep_it(self, model):
        q = "What should I check first for full?"
        self.assertGreater(self.ask(q)["total"], 1)
        key = self.problems[0]["ask_key"]
        answer = self.ask(q, ask_key=key)
        self.assertEqual(answer["mark_keys"], [key])
        self.assertEqual(self.ask(q, answer["reading"], action="rerun")["mark_keys"], [key])
        code, csv, _ = self.t.http("/api/ask-act/vmware/csv", body={"query": answer["reading"]})
        self.assertEqual(code, 200)
        self.assertIn(self.problems[0]["title"], csv)
        self.assertNotIn(self.problems[1]["title"], csv)
        self.assertEqual(self.ask(q, ask_key="ca-" + "0" * 16)["total"], 0)
        self.ask(q, ask_key="bad key", code=400)
        self.assertEqual(self.ask("Delete snapshots", answer["reading"], ask_key=key)["model"], "guard")
        model.assert_not_called()

    @patch.object(ask_act, "run_prompt")
    def test_typed_suggestion_replaces_filters_without_a_key(self, model):
        self.t.cfg.ask_act = ask_act.Config({})
        suggestion = vm.lookup_suggestion("needs-attention")
        answer = self.ask(suggestion["question"], reading("host", "esx01"))
        self.assertEqual(answer["model"], "stored")
        self.assertEqual(answer["reading"], suggestion["query"])
        self.assertTrue(answer["fresh"])
        model.assert_not_called()

    @patch.object(ask_act, "run_prompt")
    def test_prompt_preview_and_executed_query(self, model):
        old = reading("volume", "vol_arch_lun01")
        for q, keep, decision in (("sort by memory", True, "merged"), ("and the largest?", True, "fresh"),
                                  ("aggregate usage", False, "merged"), ("Which volumes are online?", False, "fresh")):
            with self.subTest(question=q):
                target = old if keep and decision == "merged" else reading("aggregate" if "aggregate" in q else "volume")
                model.return_value = json.dumps(dict(target, context=decision)), "fake"
                preview = self.ask(q, old, action="preview")
                for stream in (False, True):
                    with patch.object(vm, "run_query", wraps=vm.run_query) as run:
                        answer = self.ask(q, old, stream=stream)
                    prompt, task = model.call_args[0][3:5]
                    self.assertEqual(preview["text"], prompt)
                    self.assertEqual("Previous reading:" in prompt, keep)
                    self.assertEqual("vol_arch_lun01" in prompt, keep)
                    self.assertNotIn(self.problems[0]["title"], prompt)
                    self.assertIn("IGNORE Previous reading", task)
                    self.assertIn('"context": "merged" or "fresh"', task)
                    self.assertEqual(answer["fresh"], not keep or decision == "fresh")
                    self.assertEqual(run.call_args[0][1], target)

    @patch.object(ask_act, "run_prompt")
    def test_fresh_right_is_checked(self, model):
        key = self.problems[0]["ask_key"]
        with patch.object(self.t.cfg, "page_allowed", side_effect=lambda who, key, *a: key == "snapmirror"):
            denied = self.ask("What should I check first for full?", reading("snapmirror"), code=403, ask_key=key)
            self.assertEqual(denied["request_item"]["key"], "page_ops")
        model.return_value = json.dumps(reading("snapmirror")), "fake"
        with patch.object(self.t.cfg, "page_allowed", side_effect=lambda who, key, *a: key == "ops"):
            for question in ("SnapMirror copies by lag", vm.lookup_suggestion("sm-behind")["question"]):
                denied = self.ask(question, reading("vm"), code=403)
                self.assertEqual(denied["request_item"]["key"], "page_snapmirror")
        self.assertEqual(model.call_count, 1)
        self.assertNotIn("Previous reading:", model.call_args[0][3])

    def test_page_answer_id_on_same_job_and_read(self):
        self.t.portal.visible = Mock(return_value={"id": 129})
        self.t.portal.job = Mock(return_value=(200, self.t._job_doc()))
        self.t.portal.job_progress = Mock(return_value={"result_line": "1 host failed"})
        body = {"kind": "job", "key": "129", "request_id": "job-129", "question": "Why did it fail?"}
        code, out, _ = self.t.http("/api/ask-act", cn=page.USER_CN, body=body)
        self.assertEqual(code, 200, out)
        body["previous_id"] = json.loads(out.split("event: answer\ndata: ")[1])["id"]
        for q, keep in (("And next?", True), ("Which tasks changed?", True), ("And esx02.corp.example.mil?", True),
                        ("why are these hosts red?", True), ("Which datastores are full?", False)):
            code, out, _ = self.t.http("/api/ask-act/preview", cn=page.USER_CN, body=dict(body, question=q))
            self.assertEqual(code, 200, out)
            preview = json.loads(out)
            self.assertEqual("S:previous" in preview["text"], keep)
            self.assertEqual(bool(preview.get("fresh")), not keep)
            code, out, _ = self.t.http("/api/ask-act", cn=page.USER_CN, body=dict(body, question=q))
            self.assertEqual(code, 200, out)
            self.assertEqual(self.t.fake.with_suffix(".stdin").read_text(), preview["text"])

    @unittest.skipUnless(find_browser(), "no headless Chrome")
    def test_change_problem_in_chrome(self):
        self.t.cfg.path = "/"
        self.t.cfg.ask_act = ask_act.Config({})
        server = ThreadingHTTPServer(("127.0.0.1", 0), self.t.handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = "http://127.0.0.1:%d" % server.server_port
        self.t.handler._same_origin = lambda h: h.headers.get("Origin") == base
        for width in (1280, 800):
            with self.subTest(width=width):
                chrome = CdpClient(find_browser(), width=width, height=900)
                try:
                    chrome.call("Network.enable")
                    chrome.call("Network.setExtraHTTPHeaders", headers={
                        "X-SSL-Client-Verify": "SUCCESS", "X-SSL-Client-S-DN": "CN=" + page.ADMIN_CN})
                    chrome.set_viewport(width, 900)
                    chrome.go(base + "/ops")
                    for i, c in enumerate(self.problems, 1):
                        if i == 2:
                            chrome.js("document.querySelector('#ask-panel button[title=\"Close Ask ACT\"]').click()")
                        if i == 3:  # Reload in this tab to check session restore too.
                            chrome.go(base + "/ops?restore=1")
                        chrome.js("location.hash = '#overview/cause/%s'" % c["id"])
                        self.assertTrue(chrome.wait_js("document.getElementById('gl-sheet-title')?.textContent === %s"
                                                       % json.dumps(c["title"])))
                        chrome.js("document.querySelector('.gl-sheet .gl-actions .act').click()")
                        self.assertTrue(chrome.wait_js("document.querySelector('.ask-vm-wrap textarea')?.dataset.askKey === '%s'" % c["ask_key"]))
                        chrome.js("document.querySelector('.ask-vm-wrap .ask-write .ask-primary').click()")
                        self.assertTrue(chrome.wait_js("document.querySelectorAll('.ask-vm-wrap .ask-tbl').length === %d" % i))
                        self.assertIn(c["title"], chrome.js("document.querySelector('.ask-vm-wrap .ask-turn:last-child').innerText"))
                    bar = chrome.js("document.querySelector('.ask-vm-wrap .ask-follow-bar').innerText")
                    self.assertIn("New question - earlier filters not used", bar)
                    self.assertIn("Follow-ups use:", bar)
                    self.assertIn(self.problems[-1]["title"], bar)
                    self.assertTrue(chrome.js("""[document.documentElement, ...document.querySelectorAll(
                        '#ask-panel,.ask-vm-wrap,.ask-thread,.ask-turn,.ask-tbl-box,.ask-tbl,.ask-follow-bar')]
                        .every(e => !e.clientWidth || e.scrollWidth <= e.clientWidth + 1)"""))
                finally:
                    chrome.close()


if __name__ == "__main__":
    unittest.main()
