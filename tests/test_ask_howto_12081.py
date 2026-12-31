#!/usr/bin/env python3
"""General Ask ACT answers, separate from the last live VI & NetApp query."""
import json
import shutil
import sqlite3
import subprocess
import threading
import unittest
from contextlib import closing
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import test_ask_context_1910 as page
import test_portal_act_chat as chat
import ask_act
import ask_vmware as vm
from render_field_148 import CdpClient, find_browser

URL = "/api/ask-act/vmware"
QUESTION = "How do I delete VM snapshots?"
HOWTO = {
    "title": "Review VM snapshots",
    "answer": "Use the vSphere Client. <b>Check the VM</b>.",
    "before": ["Check space and the risk to running VMs."],
    "steps": ["Select the VM.", "Open the Snapshots tab."],
    "after": ["Check Recent Tasks."],
}
OLD = {"object": "vm", "where": [{"field": "name", "op": "eq", "value": "app01"}]}


class Guidance(unittest.TestCase):
    def test_parser(self):
        raw = dict(HOWTO, title="t" * 140, answer="a" * 650, before=["b" * 333] * 8,
                   steps=["s" * 333] * 16, after=["z" * 333] * 6, url="/actions/bad")
        result = vm.parse_model_reply('BEGIN_ACT_ANALYSIS\n%s\nEND_ACT_ANALYSIS' % json.dumps(
            {"howto": raw, "context": "merged", "job_cards": ["bad"]}), OLD)
        self.assertEqual(result["context"], "fresh")
        self.assertEqual(result["query"], {})
        self.assertEqual(result["howto"], dict(title="t" * 120, answer="a" * 600, before=["b" * 300] * 5,
                                               steps=["s" * 300] * 12, after=["z" * 300] * 4))
        for bad in (False, None, "answer", [], {}, {"answer": " \x00 ", "steps": ["", 1, None, {}]},
                    {"title": "title", "before": ["one"], "answer": 1, "steps": "two"}):
            self.assertTrue(vm.parse_model_reply(json.dumps({"howto": bad}))["error"], bad)
        text = "<img onerror=bad>"
        reply = {"title": 1, "steps": [None, [], {}, True, " \x00" + text + "\x7f\u202e "],
                 "before": "not a list", "after": [123, " check "], "command": "ignored"}
        self.assertEqual(vm.parse_model_reply({"howto": reply})["howto"],
                         dict(title="", answer="", steps=[text], before=[], after=["check"]))
        self.assertEqual(vm.parse_model_reply('{"howto":{"answer":"A cluster feature."}}')["howto"]["steps"], [])

    def test_guard(self):
        for order, job in (
            ("turn on HA", None), ("turn HA off", None), ("enable high availability", None),
            ("turn on DRS", None), ("can you turn off DRS", None), ("stop the SSH service on a host", None),
            ("delete the snapshots", vm.SNAPSHOT_WORKFLOW), ("remove VM snapshots", vm.SNAPSHOT_WORKFLOW),
            ("delete NetApp snapshots", "NetApp - delete snapshots"),
            ("expand a volume", "NetApp - expand a volume"), ("grow an ONTAP volume", "NetApp - expand a volume"),
            ("resync SnapMirror", "NetApp ONTAP health"), ("break SnapMirror", "NetApp ONTAP health"),
            ("put a host in maintenance mode", "VMware - host maintenance mode"),
            ("exit maintenance mode", "VMware - host maintenance mode"),
            ("restart the VM", "VM - restart picked VMs (workflow)"), ("shut down the VM", "VM - shut down"),
            ("power off app01", "VM - shut down"), ("power off app-ha-01", "VM - shut down"), ("delete a VM", None), ("migrate a VM", None),
        ):
            with self.subTest(order=order):
                message, jobs = vm.guard_question(order)
                self.assertIn('\nAsk "how do I ..." for the steps.', message)
                self.assertEqual(jobs, [job] if job else [])
                if not job:
                    self.assertNotIn("VM - shut down", message)
                for prefix in ("How to", "HOW DO I", "How can I", "Steps to", "What is"):
                    self.assertEqual(vm.guard_question(prefix + " " + order + "?"), ("", jobs))
        for q in ("Which VMs are on?", "How many hosts?", "List snapshots", "Is HA on?", "What is HA?"):
            self.assertEqual(vm.guard_question(q), ("", []))
        self.assertTrue(vm.guard_question("Delete the snapshots and explain how to turn on HA")[0])

    def test_orders_after_guidance(self):
        order = "Power off app-ha-01"
        for sep in (". ", "; ", "! ", "? ", "\n", ", and ", " and please ", " and then ", " then "):
            self.assertEqual(vm.guard_question("What is HA" + sep + order), vm.guard_question(order))
        self.assertEqual(vm.guard_question("How do I check HA; delete all VM snapshots"),
                         vm.guard_question("delete all VM snapshots"))
        for q in ("How do I enter maintenance mode and power off the host?",
                  "How do I check app-ha-01.corp.example.mil and restart it?",
                  "How do I check version 8.0 and power off the host?", "What is HA? How do I delete snapshots?"):
            self.assertFalse(vm.guard_question(q)[0], q)

    def test_setting_names_in_dns(self):
        for host in ("ntp.corp.example.mil", "app-ha-01.ha.example.mil"):
            self.assertEqual(vm.guard_question("power off " + host)[1], ["VM - shut down"])
        self.assertEqual(vm.guard_question("turn off HA.")[1], [])

    def test_claim_drops_whole_answer(self):
        for claim in ("I have powered off app-ha-01", "I've enabled HA", "I will change HA", "I’ll start",
                      "I can start the job", "we have changed HA", "Done, HA is now on", "I restarted it"):
            for key in HOWTO:
                value = claim if key in ("title", "answer") else ["Review settings.", claim]
                result = vm.parse_model_reply({"howto": dict(HOWTO, **{key: value})})
                self.assertIsNone(result["howto"], (key, claim))
                self.assertTrue(result["error"])
        good = dict(HOWTO, title="How do I set up HA?", answer="You can enable HA. vCenter will check the hosts.")
        self.assertEqual(vm.parse_model_reply({"howto": good})["howto"], good)

    def test_prompt(self):
        for q in ("What is the memory of those?", "what's the oldest of them"):
            self.assertIn("Previous reading: ", vm.build_model_prompt(q, OLD)[1])
        for q in ("how to turn on HA", QUESTION, "Steps to expand a volume", "Please show me how to delete snapshots"):
            task, prompt = vm.build_model_prompt(q, OLD)
            self.assertEqual(prompt, "Question: " + q)
            self.assertNotIn('or "steps" keys', task)
            for term in ('"howto"', '"missing"', "live data", "ONTAP System Manager", "vSphere Client",
                         "versions differ", "running VMs", "commands or scripts", "one action per step"):
                self.assertIn(term, task)
        self.assertIn("app01", vm.build_model_prompt("only in SITEA", OLD)[1])
        self.assertEqual(vm.howto_scope("How can I use this page?"), ("ops", "vCenter or NetApp"))
        self.assertEqual(vm.howto_scope("How do I grow a volume?"), ("ops", "NetApp"))

    @unittest.skipUnless(shutil.which("node"), "no Node.js")
    def test_copy_and_saved_reading(self):
        js = (page.FILES / "static/ask-act.js").read_text()
        render = js[js.index("function renderHowto("):js.index("function renderTurn(")]
        push = js[js.index("function pushTurn("):js.index("async function downloadCsv(")]
        subprocess.run(["node", "-e", render + push + """
            const assert = require("assert").strict, state = {turns: []};
            const el = (tag, cls, text) => ({tag, text, children: [], append(...args) { this.children.push(...args); }});
            const button = (label, click) => ({label, click}), renderThread = () => {}, saveVmState = () => {};
            let copied;
            const navigator = {clipboard: {writeText: text => { copied = text; }}};
            const reading = {object: "vm"}, parent = el("div");
            pushTurn({reading, title: "VMs"});
            const turn = {howto: JSON.parse(process.argv[1]), note: "General steps.", reading: null};
            pushTurn(turn);
            assert.equal(state.lastReading, reading);
            assert.equal(state.lastSummary, "VMs");
            renderHowto(parent, turn);
            const [reply, actions] = parent.children;
            assert.equal(reply.children.find(n => n.tag === "ol").children.length, 2);
            actions.children[0].click();
            assert.ok(copied.includes("1. Select the VM.\\n2. Open the Snapshots tab."));
            assert.ok(copied.includes(turn.howto.answer));
            const explanation = el("div");
            renderHowto(explanation, {howto: {answer: "Definition"}, note: turn.note});
            assert.equal(explanation.children[0].children.length, 2);
        """, json.dumps(HOWTO)], check=True)


class Portal(unittest.TestCase):
    def setUp(self):
        self.t = page.AskContext1910()
        self.addCleanup(self.t.doCleanups)
        self.t.setUp()
        self.t.portal.actions["cleanup"] = {
            "name": "cleanup", "title": vm.SNAPSHOT_WORKFLOW, "approval": True, "vars": {},
            "aap": {"name": vm.SNAPSHOT_WORKFLOW, "type": "workflow"},
        }

    def ask(self, question, stream=False, code=200, event="answer", **extra):
        status, out, _ = self.t.http(URL, body=dict(question=question, stream=stream, **extra))
        self.assertEqual(status, code, out)
        if out.startswith("event:"):
            self.assertTrue(stream)
            self.assertIn("event: " + event, out)
            out = out.split("event: " + event + "\ndata: ")[1]
        elif stream and code == 200:
            self.fail("expected SSE")
        return json.loads(out)

    def history(self):
        status, body, _ = self.t.http("/api/ask-act/history?kind=vmware&key=live")
        self.assertEqual(status, 200, body)
        return json.loads(body)["history"]

    def test_real_runner_both_paths_history_and_ratings(self):
        value = dict(HOWTO, before=["Host esx01.corp.example.mil", "token=abc123"])
        for stream in (False, True):
            raw = {"howto": value}
            if stream:
                raw = "BEGIN_ACT_ANALYSIS\n" + json.dumps(raw) + "\nEND_ACT_ANALYSIS"
            self.t.fake.write_text(
                "import json, pathlib, sys\n"
                "pathlib.Path(__file__).with_suffix('.stdin').write_text(sys.stdin.read())\n"
                "pathlib.Path(sys.argv[sys.argv.index('--result-file')+1]).write_text(json.dumps("
                + repr({"summary": raw, "status": "ok", "model": "fake"}) + "))\n")
            with patch.object(self.t.handler, "_vmware_records", side_effect=AssertionError), \
                    patch.object(self.t.handler, "_live_netapp_records", side_effect=AssertionError):
                answer = self.ask(QUESTION, stream, reading=OLD)
            sent = self.t.fake.with_suffix(".stdin").read_text()
            self.assertEqual(sent, "Question: " + QUESTION)
            self.assertEqual(self.ask(QUESTION, reading=OLD, action="preview")["text"], sent)
            self.assertNotIn("abc123", str(answer))
            self.assertNotIn("app01", str(answer))
            self.assertFalse(answer["reading"])
            self.assertEqual(answer["howto"]["steps"], HOWTO["steps"])
            self.assertEqual(answer["job_cards"][0]["template"], vm.SNAPSHOT_WORKFLOW)
            self.assertEqual(answer["job_cards"][0]["run_url"], "/portal/actions/cleanup")
            self.assertEqual(answer["pages"], ["ops"])
            self.assertIn("your vCenter.", answer["note"])
            with closing(sqlite3.connect(self.t.root / "ask-act.sqlite")) as db:
                self.assertEqual(db.execute("SELECT status FROM ask_act_log WHERE id=?", (answer["id"],)).fetchone(), ("ok",))
            for rating in (1, -1):
                code, msg, _ = self.t.http("/api/ask-act/rate", body=dict(kind="vmware", key="live", id=answer["id"], rating=rating))
                self.assertEqual(code, 200, msg)
                item = self.history()[0]
                self.assertEqual(item["rating"], rating)
                self.assertNotIn("corp.example.mil", item["answer"])
                self.assertNotIn("abc123", item["answer"])
                self.assertEqual(json.loads(item["answer"])["howto"]["steps"], HOWTO["steps"])

    @patch.object(ask_act, "run_prompt")
    def test_orders_errors_missing_and_live(self, model):
        for order in ("turn on HA", "delete the snapshots", "What is HA? Power off app-ha-01"):
            result = self.ask(order)
            self.assertEqual(result["model"], "guard")
            if "Power off" not in order:
                self.assertNotIn("VM - shut down", str(result))
        model.assert_not_called()
        for stream in (False, True):
            model.return_value = json.dumps({"howto": HOWTO}), "fake"
            result = self.ask("How to turn on HA", stream, reading=OLD)
            self.assertEqual(result["job_cards"], [])
            self.assertNotIn("Previous reading", model.call_args.args[3])
            model.return_value = '{"howto":{"steps":[42]}}', "fake"
            self.assertIn("error", self.ask("How to turn on HA", stream, 200 if stream else 400, "error"))
            model.return_value = json.dumps({"howto": dict(HOWTO, after=["I'll start it."])}), "fake"
            error = self.ask(QUESTION, stream, 200 if stream else 400, "error")
            self.assertIn("No usable answer", error["error"])
            self.assertNotIn("I'll start", str(error))
            model.return_value = '{"missing":"VM tags"}', "fake"
            self.assertEqual(self.ask("List VM tags", stream)["sentence"], "Not in the live data: VM tags")
            model.return_value = json.dumps(OLD), "fake"
            self.assertEqual(self.ask("only in SITEA", stream, reading=OLD)["reading"]["object"], "vm")
            self.assertIn("app01", model.call_args.args[3])

    @patch.object(ask_act, "run_prompt", return_value=('{"howto":{"answer":"Storage replication."}}', "fake"))
    def test_rights(self, model):
        with patch.object(self.t.handler, "_live_pages_allowed", return_value=set()):
            self.ask("What is HA?", code=403)
            model.assert_not_called()
        with patch.object(self.t.handler, "_live_pages_allowed", return_value={"snapmirror"}):
            result = self.ask("What is SnapMirror?")
            self.assertEqual(result["pages"], ["snapmirror"])
            self.assertIn("your NetApp.", result["note"])
            self.assertEqual(self.history()[0]["id"], result["id"])
            self.ask("What is HA?", code=403)
        with patch.object(self.t.handler, "_live_pages_allowed", return_value={"ops"}):
            self.assertEqual(self.history(), [])
            self.ask("What is SnapMirror?", code=403)
            self.ask("What is a NetApp snapshot?", True, event="error")
            code, _, _ = self.t.http("/api/ask-act/rate", body=dict(kind="vmware", key="live", id=result["id"], rating=1))
            self.assertEqual(code, 403)

    @unittest.skipUnless(find_browser(), "no headless Chrome")
    @patch.object(ask_act, "run_prompt")
    def test_chrome_howto(self, model):
        self.t.cfg.path = "/"
        snap = vm.records_from_view(chat._make_view(), now=chat.NOW)
        snap["records"]["vm"][0]["name"] = "app01"
        self.t.handler._vmware_records = lambda handler: snap
        server = ThreadingHTTPServer(("127.0.0.1", 0), self.t.handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = "http://127.0.0.1:%d" % server.server_port
        self.t.handler._same_origin = lambda h: h.headers.get("Origin") == base
        chrome = CdpClient(find_browser(), width=1280, height=900)
        self.addCleanup(chrome.close)
        chrome.call("Network.enable")
        chrome.call("Network.setExtraHTTPHeaders", headers={
            "X-SSL-Client-Verify": "SUCCESS", "X-SSL-Client-S-DN": "CN=" + page.ADMIN_CN})
        chrome.go(base + "/ops")
        chrome.js("document.getElementById('ask-global-trigger').click()")
        self.assertTrue(chrome.wait_js("!!document.querySelector('.ask-vm-wrap .ask-prompts button')"))
        chrome.js("Object.defineProperty(navigator, 'clipboard', {value: {writeText: async t => {window.copied = t}}})")

        def send(q, reply, count):
            model.return_value = json.dumps(reply), "fake"
            chrome.js("document.querySelector('.ask-vm-wrap .ask-write textarea').value = " + json.dumps(q))
            chrome.js("document.querySelector('.ask-vm-wrap .ask-write .ask-primary').click()")
            self.assertTrue(chrome.wait_js("document.querySelectorAll('.ask-vm-wrap .ask-rate-row').length === %d" % count),
                            chrome.js("document.getElementById('ask-panel').innerText"))

        send("List VM app01", OLD, 1)
        self.assertTrue(chrome.wait_js("!!document.querySelector('.ask-vm-wrap .ask-tbl tbody tr')"))
        send(QUESTION, {"howto": dict(HOWTO, after=["x" * 300])}, 2)
        turn = "document.querySelector('.ask-vm-wrap .ask-thread .ask-turn:last-child')"
        self.assertEqual(chrome.js("Array.from(%s.querySelectorAll('ol li'), n => n.textContent)" % turn), HOWTO["steps"])
        self.assertFalse(chrome.js("!!%s.querySelector('b, .ask-nojob')" % turn))
        self.assertTrue(chrome.js("!!%s.querySelector('.ask-reply ~ .ask-job-card')" % turn))
        for text in ("Check first", "Then check", HOWTO["answer"], "Not read from your vCenter.", "Helpful", "Not helpful"):
            self.assertIn(text, chrome.js(turn + ".innerText"))
        chrome.js(turn + ".querySelector('.ask-actions button').click()")
        self.assertIn("1. Select the VM.\n2. Open the Snapshots tab.", chrome.js("window.copied"))
        chrome.js(turn + ".querySelector('.ask-rate-row button').click()")
        self.assertTrue(chrome.wait_js(turn + """.querySelector('.ask-rate-row button').getAttribute('aria-pressed') === 'true'"""))
        for width in (1280, 800):
            chrome.set_viewport(width, 900)
            for theme in ("light", "dark"):
                with self.subTest(width=width, theme=theme):
                    chrome.js("document.documentElement.dataset.theme = '%s'" % theme)
                    self.assertTrue(chrome.wait_js("innerWidth === %d" % width))
                    self.assertEqual(chrome.js("""[document.documentElement, ...document.querySelectorAll(
                        'main,#ask-panel,.ask-vm-wrap,.ask-thread,.ask-turn,.ask-turn:last-child *')]
                        .filter(n => n.clientWidth && n.scrollWidth > n.clientWidth + 1).map(n => n.className)"""), [])
        chrome.js("""document.querySelector('#ask-panel button[title="Conversation history"]').click()""")
        self.assertTrue(chrome.wait_js("!!document.querySelector('.ask-vm-wrap .ask-entry ol')"))
        chrome.js("document.querySelector('.ask-vm-wrap .ask-history .ask-link').click()")
        send("only in SITEA", {"object": "vm", "where": OLD["where"] + [{"field": "site", "op": "eq", "value": "SITEA"}]}, 3)
        self.assertIn("app01", model.call_args.args[3])


if __name__ == "__main__":
    unittest.main()
