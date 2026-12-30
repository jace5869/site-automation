#!/usr/bin/env python3
"""Tests for the 1.204.1 Ask ACT window: rail 2-line clamp, move, resize, rail splitter, persistence, reset, breakpoints."""
import json
import re
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

REPO = Path(__file__).resolve().parents[1]
FILES = REPO / "roles" / "site_portal_stack" / "files"
STATIC = FILES / "static"
for _p in (str(FILES), str(REPO / "plugins" / "filter"), str(REPO / "plugins" / "module_utils"), str(REPO / "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ask_act  # noqa: E402
import ask_vmware  # noqa: E402
import test_portal_act_chat as chat_fixture  # noqa: E402
from render_field_148 import CdpClient, find_browser  # noqa: E402

sp = chat_fixture.sp
USER_CN = chat_fixture.RUNNER_CN
ADMIN_CN = chat_fixture.ADMIN_CN
HOST = "web01.corp.example.mil"

LONG_Q = (
    "Which datastores on cluster1.corp.example.mil are over 85 percent full "
    "and which VMs on SITEA should we check first before moving snapshots to another volume?"
)
SHORT_Q = "only critical"

FAKE_ACT = """
import json, pathlib, sys
ans = "\\n".join([
    json.dumps({"kind": "summary", "text": "Summary for host-01."}),
    json.dumps({"kind": "done"}),
])
pathlib.Path(sys.argv[sys.argv.index("--result-file") + 1]).write_text(
    json.dumps({"status": "ok", "model": "fake-model", "summary": ans})
)
"""


def _css_block(css, selector):
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
    return m.group(1) if m else ""


def _media_block(css, query):
    idx = css.find(query)
    if idx < 0:
        return ""
    start = css.find("{", idx)
    if start < 0:
        return ""
    depth = 0
    for i in range(start, len(css)):
        if css[i] == "{":
            depth += 1
        elif css[i] == "}":
            depth -= 1
            if depth == 0:
                return css[start + 1:i]
    return ""


class AskWindowStatic12041(unittest.TestCase):
    def test_rail_clamp_on_unpadded_inner_element(self):
        css = (STATIC / "ask-act.css").read_text(encoding="utf-8")
        btn_rule = _css_block(css, ".ask-panel .ask-rail-q")
        inner_rule = _css_block(css, ".ask-panel .ask-rail-qt")
        self.assertTrue(btn_rule, "missing .ask-panel .ask-rail-q rule")
        self.assertTrue(inner_rule, "missing .ask-panel .ask-rail-qt rule")
        self.assertNotIn("line-clamp", btn_rule)
        self.assertIn("-webkit-line-clamp:2", inner_rule)
        self.assertIn("overflow:hidden", inner_rule)
        self.assertIn("padding:0", inner_rule)

        # No rule carrying line-clamp may also have non-zero padding.
        for m in re.finditer(r"([^{}]+)\{([^{}]*line-clamp[^{}]*)\}", css):
            body = m.group(2)
            pad = re.search(r"padding\s*:\s*([^;]+)", body)
            if pad:
                self.assertRegex(pad.group(1).strip(), r"^0(px)?(\s+0(px)?)*$", m.group(1).strip())

    def test_breakpoints_and_reduced_motion(self):
        css = (STATIC / "ask-act.css").read_text(encoding="utf-8")
        m950 = _media_block(css, "@media (max-width:950px)")
        self.assertTrue(m950)
        for cls in (".ask-move-grip", ".ask-resize-grip", ".ask-rail-grip", ".ask-win-reset"):
            self.assertIn(cls, m950)
        self.assertIn("display:none!important", m950)

        m1100 = _media_block(css, "@media (max-width:1100px)")
        self.assertIn(".ask-rail", m1100)
        self.assertIn(".ask-rail-grip", m1100)
        self.assertIn("display:none", m1100)

        reduced = _media_block(css, "@media (prefers-reduced-motion:reduce)")
        self.assertIn(".ask-spinner,.ask-caption,.ask-previous{animation:none}", reduced)
        self.assertIn("transition:none", reduced)

    def test_single_localstorage_key_with_try_catch(self):
        js = (STATIC / "ask-act.js").read_text(encoding="utf-8")
        self.assertIn('const WIN_STORE = "sa_ask_win_v1";', js)
        self.assertEqual(js.count("localStorage.setItem("), 1)
        self.assertIn("localStorage.getItem(WIN_STORE)", js)
        self.assertIn("localStorage.setItem(WIN_STORE", js)
        self.assertIn("try { raw = localStorage.getItem(WIN_STORE); } catch", js)


@unittest.skipUnless(find_browser(), "no headless chrome")
class AskWindowChrome12041(unittest.TestCase):
    def setUp(self):
        self.t = chat_fixture.TestPortalActChatHTTP("test_opener_on_pages_and_scope_switch_on_reports")
        self.t.setUp()
        self.t.cfg.path = "/"
        self.t.cfg.netapp = True
        self.t.cfg.job_output_emoji = False
        self.t.cfg.ops_feedback_enabled = True
        self.t.portal.summary = Mock(return_value={"running": 0, "approvals": 0})
        self.t.portal.approval_of = Mock(return_value=None)
        self.t.portal.GROUPS = sp.Portal.GROUPS
        orig_handler = self.t.srv.RequestHandlerClass
        orig_so = orig_handler._same_origin
        port_local = self.t.port
        orig_handler._same_origin = lambda h: orig_so(h) or (h.headers.get("Origin") == "http://127.0.0.1:%d" % port_local)
        self.addCleanup(setattr, orig_handler, "_same_origin", orig_so)

        self.t.cfg.ask_act = ask_act.Config({"GENAI_KEY": "test", "GENAI_MODEL": "fake-model"})
        fake = self.t.root / "act_win.py"
        fake.write_text(FAKE_ACT, encoding="utf-8")
        self.t.cfg.ask_act.act = str(fake)

        job_doc = {
            "id": 129, "type": "job", "name": "Health check", "action_title": "Health check",
            "status": "failed", "failed": True, "done": True,
            "started_text": "2026-12-27 08:00 CET", "finished_text": "2026-12-27 08:02 CET",
            "requested_by": USER_CN, "limit": HOST, "values": {"target": HOST},
            "readable": [
                {"kind": "task", "task_id": "t1", "task": "Check chrony", "host": "", "text": ""},
                {"kind": "failed", "task_id": "t1", "task": "Check chrony", "host": HOST, "text": "chronyd inactive", "changed": False},
            ],
        }
        self.t.portal.visible = Mock(return_value={"id": 129})
        self.t.portal.job = Mock(return_value=(200, job_doc))
        self.t.portal.job_progress = Mock(return_value={"done": True, "result_line": "1 host failed", "hosts": [{"host": HOST, "state": "failed"}]})
        self.t.portal.job_list = Mock(return_value=[{
            "id": 129, "name": "Health check", "title": "Health check", "action_title": "Health check",
            "status": "failed", "group": "failed", "by": USER_CN, "started": "2026-12-27T07:00:00Z", "elapsed": 120,
            "when_text": "2026-12-27 08:00 CET", "failed": True, "done": True, "type": "job",
            "requested_by": USER_CN, "started_text": "2026-12-27 08:00 CET", "summary": "1 host failed",
        }])
        self.t.portal.snapshot_inventory = Mock(return_value={"run_id": 1, "rows": []})

        ops_doc = {
            "netapp": {
                "configured": True,
                "volumes": [{
                    "id": "v1", "name": "vol_ds03", "cluster": "sitea-ontap01", "svm": "svm_prod",
                    "site": "SITEA", "aggr": "aggr1", "proto": "NFS", "pct": 93.4, "snap_pct": 12.0,
                    "days": 6.0, "state": "online", "sev": "crit", "ds_name": "DS-SITEA-03", "vm_count": 14,
                    "ask_key": ask_vmware.ask_row_key("volume", "sitea-ontap01", "vol_ds03", "svm_prod"),
                }],
                "aggregates": [], "snapmirror": [],
            },
            "glance": {"causes": []},
        }
        self._ops_patch = unittest.mock.patch.object(sp.ops_model, "build_ops_model", return_value=ops_doc)
        self._ops_patch.start()

    def tearDown(self):
        self._ops_patch.stop()
        self.t.tearDown()

    def _wait_for(self, chrome, expr, timeout=8.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if chrome.js(expr):
                return True
            time.sleep(0.08)
        return False

    def _new_chrome(self, width=1280, height=900):
        chrome = CdpClient(find_browser(), width=width, height=height)
        self.addCleanup(chrome.close)
        chrome.call("Network.enable")
        chrome.call("Network.setExtraHTTPHeaders", headers={
            "X-SSL-Client-Verify": "SUCCESS",
            "X-SSL-Client-S-DN": "CN=" + ADMIN_CN,
        })
        return chrome

    def _open_job(self, chrome):
        chrome.go("http://127.0.0.1:%d/jobs/129" % self.t.port)
        self.assertTrue(self._wait_for(chrome, "!!document.getElementById('ask-global-trigger')"))
        chrome.js("document.getElementById('ask-global-trigger').click()")
        self.assertTrue(self._wait_for(chrome, "document.getElementById('ask-panel') && !document.getElementById('ask-panel').hidden"))
        self.assertTrue(self._wait_for(chrome, "getComputedStyle(document.getElementById('ask-panel')).transform === 'none'"))

    def _drag(self, chrome, selector, dx, dy, steps=6):
        pt = chrome.js("""(() => {
            const el = document.querySelector(%s);
            const r = el.getBoundingClientRect();
            return {x: r.left + r.width / 2, y: r.top + r.height / 2};
        })()""" % json.dumps(selector))
        x0, y0 = pt["x"], pt["y"]
        chrome.call("Input.dispatchMouseEvent", type="mousePressed", x=x0, y=y0, button="left", clickCount=1)
        for i in range(1, steps + 1):
            chrome.call("Input.dispatchMouseEvent", type="mouseMoved",
                        x=x0 + dx * i / steps, y=y0 + dy * i / steps, button="left", buttons=1)
        chrome.call("Input.dispatchMouseEvent", type="mouseReleased", x=x0 + dx, y=y0 + dy, button="left", clickCount=1)

    def _press_arrow(self, chrome, selector, key, shift=False):
        code = {"ArrowLeft": 37, "ArrowUp": 38, "ArrowRight": 39, "ArrowDown": 40}[key]
        mods = 8 if shift else 0
        chrome.js("document.querySelector(%s).focus()" % json.dumps(selector))
        for kind in ("keyDown", "keyUp"):
            chrome.call("Input.dispatchKeyEvent", type=kind, key=key, code=key,
                        windowsVirtualKeyCode=code, nativeVirtualKeyCode=code, modifiers=mods)

    def test_rail_two_line_clamp_in_chrome(self):
        chrome = self._new_chrome(1280, 900)
        self._open_job(chrome)
        for q in (LONG_Q, SHORT_Q):
            chrome.js("""(() => {
                const ta = document.querySelector('#ask-panel textarea');
                ta.value = %s;
                document.querySelector('#ask-panel .ask-write .ask-primary').click();
            })()""" % json.dumps(q))
            self.assertTrue(self._wait_for(chrome, "document.querySelector('#ask-panel').getAttribute('aria-busy') !== 'true' && document.querySelectorAll('#ask-panel .ask-rail-q').length >= %d" % (1 if q == LONG_Q else 2)))

        metrics = chrome.js("""(() => {
            return Array.from(document.querySelectorAll('#ask-panel .ask-rail-q')).map(b => {
                const inner = b.querySelector('.ask-rail-qt');
                const br = b.getBoundingClientRect(), ir = inner.getBoundingClientRect();
                const bcs = getComputedStyle(b), ics = getComputedStyle(inner);
                return {
                    title: b.title,
                    text: b.textContent,
                    hasInner: !!inner,
                    innerPadTop: parseFloat(ics.paddingTop),
                    innerPadBottom: parseFloat(ics.paddingBottom),
                    innerH: ir.height,
                    innerScrollH: inner.scrollHeight,
                    innerClientH: inner.clientHeight,
                    lineH: parseFloat(ics.lineHeight),
                    btnH: br.height,
                    btnPadV: parseFloat(bcs.paddingTop) + parseFloat(bcs.paddingBottom),
                    btnBorderV: parseFloat(bcs.borderTopWidth) + parseFloat(bcs.borderBottomWidth),
                };
            });
        })()""")
        self.assertEqual(len(metrics), 2)
        long_m, short_m = metrics
        self.assertTrue(long_m["hasInner"])
        self.assertEqual(long_m["title"], LONG_Q)
        self.assertEqual(long_m["text"], LONG_Q)
        self.assertEqual(long_m["innerPadTop"], 0)
        self.assertEqual(long_m["innerPadBottom"], 0)
        self.assertGreater(long_m["innerScrollH"], long_m["innerClientH"] + 1)
        self.assertLessEqual(abs(long_m["innerH"] - 2 * long_m["lineH"]), 2.5, long_m)
        self.assertLessEqual(abs(long_m["btnH"] - (long_m["innerH"] + long_m["btnPadV"] + long_m["btnBorderV"])), 1.5, long_m)
        self.assertLessEqual(abs(short_m["innerH"] - short_m["lineH"]), 2.5, short_m)

    def test_move_resize_rail_keyboard_storage_reset_and_breakpoints(self):
        chrome = self._new_chrome(1280, 900)
        self._open_job(chrome)
        chrome.js("localStorage.removeItem('sa_ask_win_v1')")
        self._open_job(chrome)

        # Initial state: grips are real buttons with titles/aria-labels; Reset window is hidden.
        init = chrome.js("""(() => {
            const p = document.getElementById('ask-panel');
            const head = p.querySelector('.ask-head');
            const mg = p.querySelector('.ask-move-grip');
            const rg = p.querySelector('.ask-resize-grip');
            const sg = p.querySelector('.ask-rail-grip');
            const rst = p.querySelector('.ask-win-reset');
            const r = p.getBoundingClientRect();
            return {
                left: r.left, top: r.top, w: r.width, h: r.height,
                headCursor: getComputedStyle(head).cursor,
                mgTag: mg.tagName, mgTitle: mg.title, mgAria: mg.getAttribute('aria-label'), mgCursor: getComputedStyle(mg).cursor,
                rgTag: rg.tagName, rgTitle: rg.title, rgAria: rg.getAttribute('aria-label'), rgCursor: getComputedStyle(rg).cursor,
                sgTag: sg.tagName, sgAria: sg.getAttribute('aria-label'), sgCursor: getComputedStyle(sg).cursor,
                rstHidden: rst.hidden,
            };
        })()""")
        self.assertEqual(init["headCursor"], "move")
        self.assertEqual((init["mgTag"], init["mgTitle"], init["mgCursor"]), ("BUTTON", "Drag to move", "move"))
        self.assertTrue(init["mgAria"])
        self.assertEqual((init["rgTag"], init["rgTitle"], init["rgCursor"]), ("BUTTON", "Drag to resize", "nwse-resize"))
        self.assertTrue(init["rgAria"])
        self.assertEqual((init["sgTag"], init["sgCursor"]), ("BUTTON", "col-resize"))
        self.assertTrue(init["sgAria"])
        self.assertTrue(init["rstHidden"])

        # Pressing a head button does not move the window.
        self._drag(chrome, "#ask-panel button[title='Conversation history']", 40, 20)
        after_btn = chrome.js("document.getElementById('ask-panel').getBoundingClientRect().toJSON()")
        self.assertLessEqual(abs(after_btn["left"] - init["left"]), 1)
        self.assertLessEqual(abs(after_btn["top"] - init["top"]), 1)
        self.assertTrue(chrome.js("document.querySelector('#ask-panel .ask-win-reset').hidden"))

        # Drag resize grip smaller, then drag head to move, then drag rail splitter wider.
        self._drag(chrome, "#ask-panel .ask-resize-grip", -200, -140)
        after_resize = chrome.js("document.getElementById('ask-panel').getBoundingClientRect().toJSON()")
        self.assertLess(after_resize["width"], init["w"] - 150)
        self.assertLess(after_resize["height"], init["h"] - 100)
        self.assertFalse(chrome.js("document.querySelector('#ask-panel .ask-win-reset').hidden"))

        self._drag(chrome, "#ask-panel .ask-head .ask-fill", 120, 60)
        after_move = chrome.js("document.getElementById('ask-panel').getBoundingClientRect().toJSON()")
        self.assertGreater(after_move["left"], after_resize["left"] + 80)
        self.assertGreater(after_move["top"], after_resize["top"] + 40)

        rail_before = chrome.js("document.querySelector('#ask-panel .ask-rail').getBoundingClientRect().width")
        self._drag(chrome, "#ask-panel .ask-rail-grip", 72, 0)
        rail_after = chrome.js("document.querySelector('#ask-panel .ask-rail').getBoundingClientRect().width")
        self.assertGreater(rail_after, rail_before + 50)

        # Keyboard arrows: 16 px plain, 64 px with Shift.
        p0 = chrome.js("document.getElementById('ask-panel').getBoundingClientRect().toJSON()")
        self._press_arrow(chrome, "#ask-panel .ask-move-grip", "ArrowRight", False)
        p1 = chrome.js("document.getElementById('ask-panel').getBoundingClientRect().toJSON()")
        self.assertEqual(round(p1["left"] - p0["left"]), 16)
        self._press_arrow(chrome, "#ask-panel .ask-move-grip", "ArrowDown", True)
        p2 = chrome.js("document.getElementById('ask-panel').getBoundingClientRect().toJSON()")
        self.assertEqual(round(p2["top"] - p1["top"]), 64)

        self._press_arrow(chrome, "#ask-panel .ask-resize-grip", "ArrowLeft", False)
        p3 = chrome.js("document.getElementById('ask-panel').getBoundingClientRect().toJSON()")
        self.assertEqual(round(p3["width"] - p2["width"]), -16)
        self._press_arrow(chrome, "#ask-panel .ask-resize-grip", "ArrowUp", True)
        p4 = chrome.js("document.getElementById('ask-panel').getBoundingClientRect().toJSON()")
        self.assertEqual(round(p4["height"] - p3["height"]), -64)

        r0 = chrome.js("document.querySelector('#ask-panel .ask-rail').getBoundingClientRect().width")
        self._press_arrow(chrome, "#ask-panel .ask-rail-grip", "ArrowRight", False)
        r1 = chrome.js("document.querySelector('#ask-panel .ask-rail').getBoundingClientRect().width")
        self.assertEqual(round(r1 - r0), 16)

        # Clamp: dragging far past viewport keeps whole head inside.
        self._drag(chrome, "#ask-panel .ask-head .ask-fill", 2000, 2000)
        clamped = chrome.js("""(() => {
            const p = document.getElementById('ask-panel'), r = p.getBoundingClientRect();
            const hh = p.querySelector('.ask-head').getBoundingClientRect().height;
            return {left: r.left, right: r.right, top: r.top, headBottom: r.top + hh, w: r.width, h: r.height};
        })()""")
        self.assertGreaterEqual(clamped["left"], 0)
        self.assertLessEqual(clamped["right"], 1281)
        self.assertGreaterEqual(clamped["top"], 0)
        self.assertLessEqual(clamped["headBottom"], 901)

        # Stored value persists across reload and applies on /ops too.
        stored = json.loads(chrome.js("localStorage.getItem('sa_ask_win_v1')"))
        self.assertIn("x", stored)
        self.assertIn("w", stored)
        self.assertIn("rail", stored)

        self._open_job(chrome)
        reloaded = chrome.js("document.getElementById('ask-panel').getBoundingClientRect().toJSON()")
        self.assertLessEqual(abs(reloaded["width"] - clamped["w"]), 2)
        self.assertLessEqual(abs(reloaded["left"] - clamped["left"]), 2)
        self.assertFalse(chrome.js("document.querySelector('#ask-panel .ask-win-reset').hidden"))

        # Resize viewport smaller: whole head remains inside viewport, no page overflow.
        chrome.call("Emulation.setDeviceMetricsOverride", width=980, height=500, deviceScaleFactor=1, mobile=False)
        time.sleep(0.1)
        shrunk = chrome.js("""(() => {
            const p = document.getElementById('ask-panel'), r = p.getBoundingClientRect();
            const hh = p.querySelector('.ask-head').getBoundingClientRect().height;
            return {left: r.left, right: r.right, top: r.top, headBottom: r.top + hh,
                    docOver: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1};
        })()""")
        self.assertGreaterEqual(shrunk["left"], 0)
        self.assertLessEqual(shrunk["right"], 981)
        self.assertGreaterEqual(shrunk["top"], 0)
        self.assertLessEqual(shrunk["headBottom"], 501)
        self.assertFalse(shrunk["docOver"])

        # Shared window on /ops reads the same stored geometry and closes with Esc.
        chrome.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
        chrome.go("http://127.0.0.1:%d/ops" % self.t.port)
        self.assertTrue(self._wait_for(chrome, "!!document.getElementById('ask-global-trigger')"))
        chrome.js("document.getElementById('ask-global-trigger').click()")
        self.assertTrue(self._wait_for(chrome, "document.getElementById('ask-panel') && !document.getElementById('ask-panel').hidden"))
        ops_rect = chrome.js("document.getElementById('ask-panel').getBoundingClientRect().toJSON()")
        self.assertLessEqual(abs(ops_rect["width"] - clamped["w"]), 2)
        self.assertFalse(chrome.js("document.querySelector('#ask-panel .ask-win-reset').hidden"))

        # Reset window button restores default and clears storage.
        chrome.js("document.querySelector('#ask-panel .ask-win-reset').click()")
        self.assertIsNone(chrome.js("localStorage.getItem('sa_ask_win_v1')"))
        self.assertTrue(chrome.js("document.querySelector('#ask-panel .ask-win-reset').hidden"))
        reset_r = chrome.js("document.getElementById('ask-panel').getBoundingClientRect().toJSON()")
        self.assertLessEqual(abs(reset_r["left"] - (1280 - reset_r["right"])), 2)

        # Double-click on head resets too.
        self._drag(chrome, "#ask-panel .ask-head .ask-fill", 40, 30)
        self.assertFalse(chrome.js("document.querySelector('#ask-panel .ask-win-reset').hidden"))
        chrome.js("document.querySelector('#ask-panel .ask-head .ask-fill').dispatchEvent(new MouseEvent('dblclick', {bubbles: true}))")
        self.assertIsNone(chrome.js("localStorage.getItem('sa_ask_win_v1')"))
        self.assertTrue(chrome.js("document.querySelector('#ask-panel .ask-win-reset').hidden"))

        # Off-screen, out-of-range, and bad JSON values are ignored.
        for bad in (
            json.dumps({"x": 5000, "y": 5000}),
            json.dumps({"w": 100, "h": 100, "rail": 900}),
            "{bad json",
        ):
            chrome.js("localStorage.setItem('sa_ask_win_v1', %s)" % json.dumps(bad))
            self._open_job(chrome)
            r = chrome.js("document.getElementById('ask-panel').getBoundingClientRect().toJSON()")
            self.assertLessEqual(abs(r["left"] - (1280 - r["right"])), 2, bad)
            self.assertGreaterEqual(r["width"], 1200, bad)
            self.assertTrue(chrome.js("document.querySelector('#ask-panel .ask-win-reset').hidden"), bad)

        # Minimum size (560x360) with a live NetApp table has zero overflow and keeps compose box inside.
        chrome.js("localStorage.setItem('sa_ask_win_v1', %s)" % json.dumps(json.dumps({"x": 80, "y": 80, "w": 560, "h": 360, "rail": 160})))
        chrome.go("http://127.0.0.1:%d/access" % self.t.port)
        chrome.js("document.getElementById('ask-global-trigger').click()")
        self.assertTrue(self._wait_for(chrome, "!!document.querySelector('#ask-panel .ask-prompts button')"))
        chrome.js("Array.from(document.querySelectorAll('#ask-panel .ask-prompts button')).find(b => /Volumes over 85/.test(b.textContent)).click()")
        self.assertTrue(self._wait_for(chrome, "document.querySelector('#ask-panel').innerText.includes('vol_ds03')"))
        time.sleep(0.1)
        mini = chrome.js("""(() => {
            const p = document.getElementById('ask-panel'), pr = p.getBoundingClientRect();
            const th = p.querySelector('.ask-thread:not([hidden])');
            const comp = p.querySelector('.ask-compose:not([hidden])');
            const cr = comp ? comp.getBoundingClientRect() : null;
            return {
                w: pr.width, h: pr.height,
                docOver: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1,
                pOver: p.scrollWidth > p.clientWidth + 1,
                tOver: th ? th.scrollWidth > th.clientWidth + 1 : false,
                compInside: cr ? (cr.bottom <= pr.bottom + 1 && cr.top >= pr.top) : false,
            };
        })()""")
        self.assertEqual((round(mini["w"]), round(mini["h"])), (560, 360))
        self.assertFalse(mini["docOver"], mini)
        self.assertFalse(mini["pOver"], mini)
        self.assertFalse(mini["tOver"], mini)
        self.assertTrue(mini["compInside"], mini)

        # Breakpoint 1020 px: rail and rail splitter hidden; move/resize grips still visible.
        chrome.call("Emulation.setDeviceMetricsOverride", width=1020, height=900, deviceScaleFactor=1, mobile=False)
        time.sleep(0.1)
        b1020 = chrome.js("""(() => {
            const p = document.getElementById('ask-panel');
            return {
                rail: p.querySelector('.ask-rail').getClientRects().length,
                sg: p.querySelector('.ask-rail-grip').getClientRects().length,
                mg: p.querySelector('.ask-move-grip').getClientRects().length,
                rg: p.querySelector('.ask-resize-grip').getClientRects().length,
            };
        })()""")
        self.assertEqual((b1020["rail"], b1020["sg"]), (0, 0))
        self.assertGreater(b1020["mg"], 0)
        self.assertGreater(b1020["rg"], 0)

        # Breakpoints 950 px and 800 px: full screen, no grips, no reset button, no move cursor, no overflow.
        for vw in (950, 800):
            chrome.call("Emulation.setDeviceMetricsOverride", width=vw, height=900, deviceScaleFactor=1, mobile=False)
            time.sleep(0.1)
            bp = chrome.js("""(() => {
                const p = document.getElementById('ask-panel'), r = p.getBoundingClientRect();
                return {
                    w: r.width, h: r.height, left: r.left, top: r.top,
                    mg: p.querySelector('.ask-move-grip').getClientRects().length,
                    rg: p.querySelector('.ask-resize-grip').getClientRects().length,
                    sg: p.querySelector('.ask-rail-grip').getClientRects().length,
                    rst: p.querySelector('.ask-win-reset').getClientRects().length,
                    headCursor: getComputedStyle(p.querySelector('.ask-head')).cursor,
                    docOver: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1,
                    pOver: p.scrollWidth > p.clientWidth + 1,
                };
            })()""")
            self.assertEqual((round(bp["w"]), round(bp["h"]), round(bp["left"]), round(bp["top"])), (vw, 900, 0, 0), (vw, bp))
            self.assertEqual((bp["mg"], bp["rg"], bp["sg"], bp["rst"]), (0, 0, 0, 0), (vw, bp))
            self.assertNotEqual(bp["headCursor"], "move", (vw, bp))
            self.assertFalse(bp["docOver"], (vw, bp))
            self.assertFalse(bp["pOver"], (vw, bp))


if __name__ == "__main__":
    unittest.main()
