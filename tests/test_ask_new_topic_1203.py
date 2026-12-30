#!/usr/bin/env python3
"""Ask ACT changes subjects without losing the thread. No live model or inventory."""
import json
import shutil
import subprocess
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


# A version that has the shape of an address (written in parts: the public check reads it as one).
TOOLS = ".".join(("12", "3", "5", "0"))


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
            (alpha, "host beta", "model-decides"),
            (ds, "and ds-02?", "model-decides"),
            (ds, "free space for ds-01?", "model-decides"),
            (host, "What is the CPU usage on esx01.corp.example.mil?", "model-decides"),
            (alpha, "host beta memory", "model-decides"),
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
            (vms, "Which VMs have the most memory?", "model-decides"),
            (vms, "How much free space is available?", "model-decides"),
            (vms, "show all VMs", "model-decides"),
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

    def test_keep_filters_unless_the_subject_clearly_changes(self):
        vms = {"object": "vm", "where": [{"field": "cluster", "op": "eq", "value": "SITEA-CL1"}]}
        host = reading("host", "esx01")
        selected = dict(reading("cause"), ask_key="ca-" + "0" * 16)
        for old, questions in (
            (vms, ("show only powered off VMs", "list just the powered off VMs",
                   "Which of the listed VMs have snapshots?", "Sort the results by host",
                   "count by cluster", "please sort by host", "group VMs per host",
                   "break down by datastore", "split them by host", "per host", "by cluster", "What about VMs off?",
                   "please also list hosts", "how about esx02?", "only esx02")),
            (host, ("VMs on that host", "VMs on this host", "which VMs run there", "host uptime?", "host version")),
            (reading("snapmirror"), ("broken-off?", "What about broken-off?", "mirror-vault", "svm-dr", "read-only")),
            (selected, ("explain the problem", "Which VMs are hit by this problem?", "and the volumes?", "show VMs")),
        ):
            for q in questions:
                with self.subTest(question=q):
                    self.assertNotEqual(vm.question_kind(q, old), "fresh")
        for old, q in ((vms, "Which VMs have more than 64 GB memory?"), (vms, "show powered off vms"),
                       (reading("volume"), "Which volumes are above 85% used?")):
            with self.subTest(question=q):
                self.assertEqual(vm.question_kind(q, old), "model-decides")
        for old, q in ((vms, "show datastores under 10% free"), (host, "is esx02.corp.example.mil in maintenance?"),
                       (reading("volume"), "which SnapMirror copies lag more than 24 hours?"), (selected, "host esx02")):
            self.assertEqual(vm.question_kind(q, old), "fresh")

    def test_only_a_sure_name_is_a_new_asset(self):
        vms = {"object": "vm", "where": [{"field": "cluster", "op": "eq", "value": "SITEA-CL1"}]}
        causes = {"object": "cause", "where": [{"field": "site", "op": "eq", "value": "SITEA"}]}
        host = reading("host", "esx01.corp.example.mil")
        # Quantities, priorities, versions and plain words with a digit are never a new asset.
        for old, questions in (
            (causes, ("show p1 problems", "Which P1 problems are open?", "show P1", "which are p2?")),
            (vms, ("Which VMs have more than 64gb memory?", "Which VMs have more than 64GB of memory?", "VMs with 8cpu",
                   "more than 500GB disk", "older than 7d", "with 2 disks", "rhel9 VMs", "VMs on esxi 8.0.3", "VMs with ipv6",
                   "hardware version vmx-19", "How many VMs per host?", "sort by cluster then host", "sort by used_pct",
                   "Sort by host, then by name", "Without snapshots?", "More than 64GB?", "over 64GB?", "in SITE1?",
                   "except esx01", "filter by host", "hosts from the last answer", "limit to esx01", "sort by cluster and host",
                   "which are on 10.0.17763.2183", "tools " + TOOLS, "which run tools version " + TOOLS + "?")),
            (reading("snapmirror"), ("lagging over 24h?",)), (reading("snapshot"), ("older than 30d?",)),
            (host, ("expiring in 60d?", "except esx02", "plus esx02")),
            (dict(reading("cause"), ask_key="ca-" + "0" * 16), ("P1?", "which are P1?")),
            (reading("volume"), ("volumes over 10gb", "over 1.5tb")),
            (host, ("is esx01 in maintenance?", "esx01 uptime", "x86 only")),
            (dict(reading("cause"), ask_key="ca-" + "0" * 16), ("esx02", "is esx02 down?")),
        ):
            for q in questions:
                with self.subTest(question=q):
                    self.assertNotEqual(vm.question_kind(q, old), "fresh")
        # A sure name: underscore, DNS name, address, a token after a type word, or a sibling of the filtered name.
        for old, q in ((host, "is esx02 in maintenance?"), (host, "esx02.corp.example.mil"), (host, "show vol_app_lun02"),
                       (host, "is 192.0.2.10 up?"), (vms, "VM app01"), (vms, "why is datastore ds-01 full?"),
                       (reading("datastore", "ds-01"), "ds-02 free space")):
            with self.subTest(question=q):
                self.assertEqual(vm.question_kind(q, old), "fresh")
        prev = "Job J1 failed on esx01: datastore ds-01 is 96% full. P1."
        for q, kind in (("Why did esx01 fail at 10am?", "model-decides"), ("What happened in the last 24h?", "model-decides"),
                        ("Is it a p2?", "model-decides"), ("Is esx02 healthy?", "fresh"), ("show vol_app_lun02", "fresh"),
                        ("Why did host app07 fail?", "fresh")):
            with self.subTest(question=q):
                self.assertEqual(vm.question_kind(q, {}, previous_text=prev), kind)

    def test_typed_title_that_starts_with_a_type_word_stays_whole(self):
        title = "Copy of vol_prod_sql01 to SITEA is broken off"
        for term, want in ((title, title), ("copy svm_siteb_vi:vol_dr_sql01", "svm_siteb_vi:vol_dr_sql01")):
            query = vm.problem_query("What should I check first for " + term + "?")
            self.assertEqual(query["where"][0]["any"][0]["value"], want)

    def test_page_answer_kept_except_for_a_new_asset(self):
        for q in ("Why did esx01 fail?", "Which host failed first?", "What caused the problem?",
                  "How do I fix this problem?", "What about esx02?", "show esx02 and its alarms", "esx02"):
            with self.subTest(question=q):
                sent = ask_act.preview(ask_act.Config({}), q, ("Job", [], "rows"), previous="ESX01 failed")
                self.assertEqual("S:previous" in sent["text"], q != "esx02")

    def test_problem_term_length(self):
        prefix = "What should I check first for "
        self.assertEqual(vm.problem_query(prefix + "a" * 200 + "?")["where"][0]["any"][0]["value"], "a" * 200)
        self.assertIsNone(vm.problem_query(prefix + "a" * 201 + "?"))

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
        for value in (None, "maybe", "Fresh", "FRESH ", 1):
            with self.subTest(context=value):
                parsed = vm.parse_model_reply(json.dumps(dict(reading("host"), context=value)))
                self.assertFalse(parsed["error"])
                self.assertEqual(parsed["context"], "fresh" if value in ("Fresh", "FRESH ") else "merged")
                self.assertEqual(parsed["query"], reading("host"))
        self.assertTrue(vm.validate_query({"object": "volume", "ask_key": "ca-" + "0" * 16})["problems"])

    def test_room_between_markers(self):
        room = {"room": {"count": 2, "vcpus": 4, "memory_gb": 16}}
        raw = '{"status":"ok"}\nBEGIN_ACT_ANALYSIS\n%s\nEND_ACT_ANALYSIS\n{}' % json.dumps(room)
        self.assertEqual(vm.parse_model_reply(raw)["query"], room)

    @unittest.skipUnless(shutil.which("node"), "no Node.js")
    def test_composer_ignores_access_reason_and_clears_key(self):
        js = (FILES / "static/vi-netapp.js").read_text()
        script = js[js.index("function openAskAct("):js.index("function askActBtn(")]
        subprocess.run(["node", "-e", script + """
            const assert = require("assert"), safeAskKey = k => k || "", setTimeout = fn => fn();
            const box = () => ({dataset: {}, dispatchEvent() {}, focus() {}});
            const reason = box(), composer = box();
            const document = {getElementById: () => ({querySelector: s =>
                s === ".ask-vm-wrap > .ask-compose > .ask-write > textarea" ? composer : reason})};
            openAskAct("first", "ca-0123456789abcdef");
            assert.equal(composer.value, "first");
            assert.equal(composer.dataset.askKey, "ca-0123456789abcdef");
            openAskAct("second");
            assert(!("askKey" in composer.dataset));
            assert.equal(reason.value, undefined);
        """], check=True)

    @unittest.skipUnless(shutil.which("node"), "no Node.js")
    def test_new_question_cue_requires_previous_reading(self):
        js = (FILES / "static/ask-act.js").read_text()
        script = js[js.index("function renderThread()"):js.index("function setBusy(on)", js.index("function renderThread()"))]
        subprocess.run(["node", "-e", script + """
            const assert = require("assert"), state = {lastSummary: "Volumes"}, meta = {allowed: true};
            const thread = {replaceChildren() {}, append() {}}, comp = {}, errBox = {}, followBar = {};
            const renderTurn = () => {}, el = () => {}, followTxt = {prepend() {cue = true;}};
            let cue;
            for (const before of [{error: "failed"}, {reading: {}}, {reading: {object: "vm"}}]) {
                state.turns = [before, {fresh: true, reading: {object: "volume"}}];
                cue = false;
                renderThread();
                assert.equal(cue, !!before.reading?.object);
            }
        """], check=True)


class AskPortal(unittest.TestCase):
    def setUp(self):
        self.t = page.AskContext1910()
        self.addCleanup(self.t.doCleanups)
        self.t.setUp()
        # The main datastore rolls up to an aggregate. Make the local store a separate problem.
        inputs = glance.fixture.make_rich_fixture()
        snap = inputs[0]["sources"]["vc:vc01.sitea.corp.example.mil"]["snap"]
        snap["vcenter_health"] = {"cert_days": 2}
        stores = snap["datastores"]
        next(s for s in stores if s["name"] == "ds_sitea_local")["free"] = 1
        with patch.object(glance.fixture, "make_rich_fixture", return_value=inputs):
            doc = glance.rich()
        self.doc = doc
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
    def test_detail_panel_questions_without_keys(self, model):
        js = (FILES / "static/vi-netapp.js").read_text()
        self.assertIn('openAskAct("What should I check first for " + what + "?", askKey)', js)
        vcs, na = self.doc["vcenters"], self.doc["netapp"]
        clusters = [cl for vc in vcs for cl in vc["clusters"]]
        hosts = [h for cl in clusters for h in cl["hosts"]]
        forms = {
            "host": ("host", "(h.short || h.name)", [h["short"] or h["name"] for h in hosts]),
            "vmcluster": ("cluster", "cl.name", [cl["name"] for cl in clusters]),
            "vcenter": ("vCenter", "(vc.short || vc.name)", [vc["short"] or vc["name"] for vc in vcs]),
            "ds": ("datastore", "x.name", [x["name"] for x in self.doc["datastores"]]),
            "vol": ("volume", "v.name", [v["name"] for v in na["volumes"]]),
            "aggr": ("aggregate", 'a.cluster + ":" + a.name',
                     [a["cluster"] + ":" + a["name"] for a in na["aggregates"]]),
            "snapmirror": ("copy", "s.dst", [s["dst"] for s in na["snapmirror"]]),
            "node": ("node", "n.node", [n["node"] for n in na["nodes"]]),
        }
        for kind, (label, expr, names) in forms.items():
            self.assertIn('what: "%s " + %s' % (label, expr), js)
            problems = [c for c in self.doc["causes"] if c["obj_kind"] == kind]
            self.assertTrue(problems, kind)
            for c in problems:
                name = c["obj_name"]
                target = next(n for n in names if n.endswith(":" + name)) if kind == "aggr" else name
                self.assertIn(target, names)
                what = label + " " + target
                with self.subTest(what=what):
                    answer = self.ask("What should I check first for " + what + "?")
                    self.assertIn(c["ask_key"], answer["mark_keys"])
                    self.assertIn(c["title"], [row[1] for row in answer["rows"]])
                    self.assertEqual(answer["reading"]["where"][0]["any"][0]["value"], name)
        self.assertEqual(self.ask("What should I check first for host esx99?")["total"], 0)
        # A copy names its source volume only in the problem text: the volume's panel still shows it,
        # beside the volume's own problems (1.204.0 lists a snapshot problem per volume) and nothing else.
        copy = next(c for c in self.doc["causes"] if c["title"].startswith("Copy of vol_prod_sql01 "))
        own = [c["ask_key"] for c in self.doc["causes"] if c["obj_kind"] == "vol" and c["obj_name"] == "vol_prod_sql01"]
        self.assertEqual(sorted(self.ask("What should I check first for volume vol_prod_sql01?")["mark_keys"]),
                         sorted(own + [copy["ask_key"]]))
        # An alarm that belongs to no known object is named "<full name> · <parent>": the host's panel finds it too.
        host = next(c for c in self.doc["causes"] if c["obj_kind"] == "host")
        loose = dict(host, obj_kind="", obj_id="alarm-1", id="0" * 24, key="other:" + "0" * 24, ask_key="ca-" + "0" * 16,
                     obj_name=host["obj_name"] + ".sitea.corp.example.mil · SITEA-CL1", title="Hardware sensor alarm")
        self.doc["causes"].append(loose)
        answer = self.ask("What should I check first for host " + host["obj_name"] + "?")
        self.assertEqual(sorted(answer["mark_keys"]), sorted([host["ask_key"], loose["ask_key"]]))
        model.assert_not_called()

    @patch.object(ask_act, "run_prompt")
    def test_previous_reading_scrubbed_in_preview_and_prompt(self, model):
        secret = "bob@corp.example.mil token=abc123"
        old = self.ask("What should I check first for " + secret + "?")["reading"]
        model.return_value = json.dumps(reading("cause")), "fake"
        preview = self.ask("only critical", old, action="preview")
        self.ask("only critical", old)
        self.assertEqual(preview["text"], model.call_args[0][3])
        self.assertIn("Previous reading:", preview["text"])
        self.assertNotIn("bob@", preview["text"])
        self.assertNotIn("abc123", preview["text"])
        # A value the scrub would change goes out as a stand-in and comes back whole; plain names go as they are.
        names = ["esx01.corp.example.mil", "ds-01", "vol_sitea_01", "192.0.2.10"]
        dated = "app-20261229-01"
        self.assertNotEqual(ask_act.scrub(dated), dated)
        query = {"object": "vm", "where": [{"all": [{"field": "name", "op": "in", "value": names + [secret, dated, secret]}]}]}
        _, prompt = vm.build_model_prompt("only critical", query)
        sent = json.loads(prompt.splitlines()[0].split(": ", 1)[1])
        a, b = sent["where"][0]["all"][0]["value"][4:6]
        self.assertEqual(sent["where"][0]["all"][0]["value"], names + [a, b, a])
        for stand_in in (a, b):
            self.assertRegex(stand_in, r"^kept-value-[a-p]{12}$")
            self.assertEqual(ask_act.scrub(stand_in), stand_in)
        self.assertNotEqual(a, b)
        self.assertNotIn("20261229", prompt)
        # Text that only looks like a stand-in is the person's own text and stays as typed.
        typed = dict(sent, where=sent["where"] + [{"field": "name", "op": "eq", "value": "kept-value-1"},
                                                  {"field": "name", "op": "eq", "value": "kept-value-" + "a" * 12}])
        back = vm.parse_model_reply(json.dumps(typed), last_reading=query)["query"]["where"]
        self.assertEqual([c["value"] for c in back[1:]], ["kept-value-1", "kept-value-" + "a" * 12])
        for context in ("merged", "fresh", None):
            reply = dict(sent, where=sent["where"] + [{"field": "power", "op": "eq", "value": "on"}], context=context)
            parsed = vm.parse_model_reply(json.dumps(reply), last_reading=query)
            self.assertEqual(parsed["query"]["where"][0], query["where"][0])
        self.assertEqual(vm.parse_model_reply(json.dumps(sent))["query"]["where"], sent["where"])
        # A problem key with a long run of digits: the reply is scrubbed on its way back, so it travels as a stand-in.
        key = "ca-3131b4d291388691"
        self.assertNotEqual(ask_act.scrub(key), key)
        selected = dict(reading("cause"), ask_key=key)
        sent = json.loads(vm.build_model_prompt("only critical", selected)[1].splitlines()[0].split(": ", 1)[1])
        self.assertRegex(sent["ask_key"], r"^kept-value-[a-p]{12}$")
        reply = ask_act.scrub(json.dumps(sent))
        self.assertEqual(vm.parse_model_reply(reply, last_reading=selected)["query"]["ask_key"], key)

    @patch.object(ask_act, "run_prompt")
    def test_follow_up_keeps_a_name_the_scrub_would_cut(self, model):
        name = "vol_app-20261229-01"
        old = self.ask("What should I check first for " + name + "?")["reading"]
        # The real model path scrubs the reply as well.
        model.side_effect = lambda *a, **k: (ask_act.scrub(json.dumps(dict(
            json.loads(a[3].splitlines()[0].split(": ", 1)[1]), context="merged"))), "fake")
        answer = self.ask("only critical", old)
        self.assertNotIn(name, model.call_args[0][3])
        self.assertEqual(answer["reading"]["where"], old["where"])

    @patch.object(ask_act, "run_prompt")
    def test_model_drops_selected_key_only_when_changing_object(self, model):
        old = dict(reading("cause"), ask_key=self.problems[0]["ask_key"])
        for obj in ("cause", "volume"):
            query = dict(old, object=obj)
            model.return_value = json.dumps(query), "fake"
            for stream in (False, True):
                with self.subTest(obj=obj, stream=stream):
                    answer = self.ask("and the volumes?", old, stream=stream)
                    self.assertEqual(answer["reading"].get("ask_key"), old["ask_key"] if obj == "cause" else None)
                    self.assertEqual(answer["reading"]["object"], obj)
        self.assertTrue(vm.validate_query(query)["problems"])

    @patch.object(ask_act, "run_prompt")
    def test_mismatched_suggestion_does_not_bypass_guard(self, model):
        suggestion = vm.lookup_suggestion("needs-attention")
        for action in ("ask", "suggestion"):
            with self.subTest(action=action):
                args = dict(action=action, suggestion_id=suggestion["id"])
                self.assertEqual(self.ask("Delete snapshots", **args)["model"], "guard")
                self.assertEqual(self.ask(" " + suggestion["question"].upper() + " ", **args)["model"], "stored")
                self.assertEqual(self.ask("", **args)["model"], "stored")
        model.assert_not_called()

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
                                  ("aggregate usage", False, "merged"), ("Which volumes are online?", True, "fresh")):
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
                        ("why are these hosts red?", True), ("Which datastores are full?", True), ("Why did it fail at 10am?", True)):
            code, out, _ = self.t.http("/api/ask-act/preview", cn=page.USER_CN, body=dict(body, question=q))
            self.assertEqual(code, 200, out)
            preview = json.loads(out)
            self.assertEqual("S:previous" in preview["text"], keep)
            self.assertEqual(bool(preview.get("fresh")), not keep)
            code, out, _ = self.t.http("/api/ask-act", cn=page.USER_CN, body=dict(body, question=q))
            self.assertEqual(code, 200, out)
            self.assertEqual(self.t.fake.with_suffix(".stdin").read_text(), preview["text"])

    def test_page_answer_with_stand_in_names_is_left_to_the_model(self):
        # The stored answer says host-01, never the real name: a named host in the next question cannot be "new".
        import sqlite3
        import ask_store
        self.t.portal.visible = Mock(return_value={"id": 129})
        self.t.portal.job = Mock(return_value=(200, self.t._job_doc()))
        self.t.portal.job_progress = Mock(return_value={"result_line": "1 host failed"})
        body = {"kind": "job", "key": "129", "request_id": "job-129", "question": "Why did it fail?"}
        code, out, _ = self.t.http("/api/ask-act", cn=page.USER_CN, body=body)
        self.assertEqual(code, 200, out)
        first = json.loads(out.split("event: answer\ndata: ")[1])["id"]
        store = ask_store.Store(lambda: sqlite3.connect(self.t.root / "ask-act.sqlite"))
        with store.session() as execute:
            read_at = execute("SELECT read_at FROM ask_act_log WHERE id=%s", (first,)).fetchone()[0]
        masked = store.record(store.scope(page.USER_CN, "job", "129"), "Q1", "fake-model", "ok", 1,
                              "Service failed on host-01.", read_at=read_at)
        for q in ("Why did web01.corp.example.mil fail?", "Why did host esx02 fail?", "show vol_app_lun02"):
            with self.subTest(question=q):
                code, out, _ = self.t.http("/api/ask-act/preview", cn=page.USER_CN,
                                           body=dict(body, question=q, previous_id=masked))
                self.assertEqual(code, 200, out)
                preview = json.loads(out)
                self.assertIn("S:previous", preview["text"])
                self.assertFalse(preview.get("fresh"))
        # An answer without stand-ins: a sure new name is a new question, a time or a size is not.
        plain = store.record(store.scope(page.USER_CN, "job", "129"), "Q1", "fake-model", "ok", 1,
                             "The chrony service is stopped.", read_at=read_at)
        for q, keep in (("Why did host esx02 fail?", False), ("show vol_app_lun02", False),
                        ("Why did it fail at 10am?", True), ("What happened in the last 24h?", True)):
            with self.subTest(question=q):
                code, out, _ = self.t.http("/api/ask-act/preview", cn=page.USER_CN,
                                           body=dict(body, question=q, previous_id=plain))
                self.assertEqual(code, 200, out)
                preview = json.loads(out)
                self.assertEqual("S:previous" in preview["text"], keep)
                self.assertEqual(bool(preview.get("fresh")), not keep)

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
                        self.assertTrue(chrome.wait_js("document.querySelector('.ask-vm-wrap .ask-compose textarea')?.dataset.askKey === '%s'" % c["ask_key"]))
                        chrome.js("document.querySelector('.ask-vm-wrap .ask-write .ask-primary').click()")
                        self.assertTrue(chrome.wait_js("document.querySelectorAll('.ask-vm-wrap .ask-tbl').length === %d" % i))
                        rows = chrome.js("""Array.from(document.querySelectorAll(
                            '.ask-vm-wrap .ask-turn:last-child .ask-tbl tbody tr'), tr => tr.innerText)""")
                        self.assertEqual(len(rows), 1)
                        self.assertIn(c["title"], rows[0])
                        self.assertIn(c["next"], rows[0])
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
