#!/usr/bin/env python3
"""1.208.1: a long survey list (SolarWinds nodes, NetApp volumes) has a search box; what is picked is what is sent. In a real browser."""
import json
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_vi_glance_1890 as glance     # noqa: E402  (its portal stand-in)

rf, sp = glance.rf, glance.sp
NODES = ["app%03d.corp.example.mil | 192.0.2.%d | N:%d" % (i, i % 250, 1000 + i) for i in range(1, 601)]
VOLUMES = ["SITEA-svm1 / vol%03d - 1.0 TB [vol|c%d]" % (i, i) for i in range(1, 121)]
FIND = "document.querySelector('.pk-long').parentElement.querySelector('.pk-q')"


class LongListTests(unittest.TestCase):
    _start_server = glance.ViGlanceChromeTests._start_server

    def setUp(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        made, real = [], sp.Portal

        def keep(*a, **k):
            made.append(real(*a, **k))
            return made[-1]
        with patch.object(sp, "Portal", side_effect=keep):
            base, _tmp = self._start_server({"doc": glance.load_base_sample(), "actions": [], "cn": glance.ADMIN_CN})
        action = dict(name="example", title="SolarWinds - unmanage / re-manage hosts", description="", summary="", confirm="", area="", area_from="", described={},
                      icon_override="", kinds=[], button="", when={}, fixes=True, who=[glance.ADMIN_CN], aap={"type": "job", "name": "x"}, limit_from="", limit_inv=None,
                      limit_invs=None, limit_inv_steps=None, limit_inv_name="", template_inventory=None, discovered=False, tid=1, started_by=None, labels=[],
                      sig="", approval=False, job_type={"ask": False, "default": "run"}, os="", cap=0, vars={
            "sw_node_picked": dict(kind="multichoice", label="Picked SolarWinds nodes (optional)", values=NODES, required=False),
            "sw_node_action": dict(kind="choice", label="Action", values=["unmanage", "remanage"], default="unmanage", required=True),
            "volume": dict(kind="choice", label="Volume or LUN", values=VOLUMES, required=False),
            "tags": dict(kind="multichoice", label="Tags", values=["a", "b", "c"], required=False)})
        made[0].builtin["example"] = made[0].actions["example"] = action
        made[0].state = lambda name, a: (True, "")          # no AAP here: the form only
        self.url = base + "/portal/actions/example"
        self.cdp = rf.CdpClient(browser, width=1280, height=900)
        self.addCleanup(self.cdp.close)

    def open(self, width=1280):
        self.cdp.set_viewport(width, 900)
        self.cdp.go("about:blank")
        self.cdp.go(self.url)
        self.assertTrue(self.cdp.wait_js("!!document.querySelector('.pk-long')", timeout=15), self.cdp.js("document.body.innerText.slice(0, 600)"))

    def type(self, text, box=FIND):
        self.cdp.js("(function () { var q = %s; q.value = %s; q.dispatchEvent(new Event('input', {bubbles: true})); })()" % (box, json.dumps(text)))

    def key(self, name, code):
        for kind in ("rawKeyDown", "keyUp"):
            self.cdp.call("Input.dispatchKeyEvent", type=kind, key=name, code=name, windowsVirtualKeyCode=code, nativeVirtualKeyCode=code)

    def rows(self):
        return self.cdp.js("Array.from(document.querySelectorAll('.pk-long .opt')).filter(r => r.offsetHeight).map(r => r.innerText.trim())")

    def test_search_pick_and_send(self):
        shots = os.environ.get("LONG_SHOTS", "")
        for width in (1280, 800):
            self.open(width)
            self.assertEqual(self.cdp.js("document.querySelectorAll('.pk-long').length"), 1)          # the short list stays plain
            self.assertEqual(len(self.rows()), 600)
            self.type("APP04 corp")
            self.assertEqual(self.rows(), NODES[39:49])
            self.assertIn("10 of 600 match, 0 picked", self.cdp.js("document.body.innerText"))
            self.cdp.js("document.querySelectorAll('.pk-long .opt:not([hidden]) input')[1].click()")
            self.type("n:1500")
            self.assertEqual(self.rows(), [NODES[499]])
            self.cdp.js("document.querySelector('.pk-long .opt:not([hidden]) input').click()")
            chips = "Array.from(document.querySelectorAll('.pk-chip > span')).map(x => x.innerText)"
            self.assertEqual(self.cdp.js(chips), [NODES[40], NODES[499]])          # a pick stays in sight when the search hides its row
            if shots:
                self.type("app05")
                self.cdp.screenshot(os.path.join(shots, "nodes-%d.png" % width))
            self.type("no such name")
            self.assertEqual(self.rows(), [])
            self.assertIn("No name matches.", self.cdp.js("document.querySelector('.pk-long').innerText"))
            wide = self.cdp.js("Array.from(document.querySelectorAll('html, .pk-long, .field')).filter(n => n.scrollWidth > n.clientWidth + 1).length")
            self.assertEqual(wide, 0, width)
        self.cdp.js("document.querySelector('.pk-x').click()")
        self.assertEqual(self.sent()["sw_node_picked"], [NODES[499]])
        self.cdp.js("Array.from(document.querySelectorAll('.pk-bar .btn')).filter(b => b.textContent === 'Clear the picks')[0].click()")
        self.assertEqual(self.sent()["sw_node_picked"], [])

    def sent(self):
        """What the form posts: the search boxes are no fields of the job."""
        self.cdp.js("window.SENT = null; window.fetch = function (u, o) { if (o && o.body) window.SENT = o.body; return new Promise(function () {}); };"
                    "document.getElementById('go').disabled = false; document.getElementById('run').requestSubmit();")
        self.assertTrue(self.cdp.wait_js("!!window.SENT", timeout=5))
        doc = json.loads(self.cdp.js("window.SENT"))["vars"]
        self.assertEqual(set(doc), {"sw_node_picked", "sw_node_action", "volume", "tags"})
        return doc

    def test_enter_never_launches(self):
        self.open()
        self.cdp.js("window.SUBMITS = 0; document.getElementById('run').addEventListener('submit', function () { window.SUBMITS++; })")
        stopped = self.cdp.js("(function () { var e = new KeyboardEvent('keydown', {key: 'Enter', bubbles: true, cancelable: true}); return !%s.dispatchEvent(e); })()" % FIND)
        self.assertTrue(stopped)
        self.assertEqual(self.cdp.js("window.SUBMITS"), 0)

    def test_long_drop_down(self):
        self.open()
        sel = "document.querySelector('select[name=volume]')"
        box = sel + ".parentElement.querySelector('.pk-q')"
        self.assertTrue(self.cdp.js("!document.querySelector('select[name=sw_node_action]').parentElement.querySelector('.pk-q')"))
        self.type("vol11", box)
        self.assertEqual(self.cdp.js("Array.from(%s.options).filter(o => !o.hidden && o.value).map(o => o.value)" % sel), VOLUMES[109:119])
        self.assertEqual(self.cdp.js(sel + ".value"), "")          # a search alone picks nothing
        self.cdp.js("(function () { var s = %s; s.value = %s; s.dispatchEvent(new Event('change', {bubbles: true})); })()" % (sel, json.dumps(VOLUMES[112])))
        self.assertEqual(self.cdp.js("[%s.size, %s.value]" % (sel, box)), [0, ""])
        self.type("vol020", box)
        self.assertEqual(self.cdp.js(sel + ".value"), VOLUMES[112])          # searching again keeps the pick, and shows it
        self.assertFalse(self.cdp.js("%s.selectedOptions[0].hidden" % sel))
        self.open()
        self.cdp.js("window.SUBMITS = 0; document.getElementById('run').addEventListener('submit', function () { window.SUBMITS++; })")
        self.type("vol11", box)
        self.cdp.js(sel + ".focus()")
        for n in (109, 110, 111):          # arrow keys walk through the matches only
            self.key("ArrowDown", 40)
            self.assertEqual(self.cdp.js("[%s.value, %s.value, %s.size > 1]" % (sel, box, sel)), [VOLUMES[n], "vol11", True])
        self.key("Enter", 13)
        self.assertEqual(self.cdp.js("[%s.value, %s.value, %s.size, window.SUBMITS]" % (sel, box, sel)), [VOLUMES[111], "", 0, 0])


if __name__ == "__main__":
    unittest.main()
