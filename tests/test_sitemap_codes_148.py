#!/usr/bin/env python3
"""Site-code pins, configured WAN links, and the networking view switch."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
FILES = ROOT / "roles/site_portal_stack/files"
STATIC = FILES / "static"
for path in (FILES, ROOT / "plugins/module_utils", ROOT / "plugins/filter"):
    sys.path.insert(0, str(path))

import site_portal as sp  # noqa: E402
import wall_health as wh  # noqa: E402
from wall_model import site_code_of  # noqa: E402

NOW = 1_800_000_000
COORDS = {"XB02": [39.4, -93.2], "xa01": {"lat": 50.1, "lon": 8.7}, "ms01": [35.0, -80.0]}
CUE = "Coming later - networking is being rebuilt"


def node(nid, name, status=1, **fields):
    d = dict(id=nid, name=name, status_code=status, last_sync=NOW - 10)
    d.update(fields)
    return d


def sitemap(nodes=(), coords=None, links=(), **settings):
    snap = {"nodes": list(nodes), "read_at": NOW - 10, **settings.pop("snapshot", {})}
    return wh.build_sitemap(snap, {}, {}, None, NOW, site_map_coords=COORDS if coords is None else coords,
                            site_map_links=list(links), **settings)


def config(**env):
    return sp.Config({"PORTAL_AAP_URL": "http://127.0.0.1:9", "PORTAL_AAP_TOKEN": "x",
                      "PORTAL_WALL": "1", **env})


class SiteCodeTests(unittest.TestCase):
    def test_short_hostname_site_codes(self):
        # Assemble the requested field-name examples from their naming fields.
        fields = [("a", "xb02", "ntw"), ("a", "xa01", "ibe"), ("a", "xc01", "ib"),
                  ("a", "xd01", "ib"), ("p", "ms01", "ssn"), ("t", "ms01", ""), ("d", "ms01", "")]
        examples = {"n" + env + code + suffix: code for env, code, suffix in fields}
        upper_name = ("na" + "xb02" + "ntw").upper()
        examples.update({
            upper_name: "xb02", upper_name + ".corp.example.mil": "xb02",
            "nt" + "ms01" + ".corp.example.mil": "ms01",
            "na": None, "nait0": None, "naitAB": None, "na12it": None, "nait.03.corp.example.mil": None,
            "": None, None: None,
        })
        for name, code in examples.items():
            with self.subTest(name=name):
                self.assertEqual(site_code_of(name), code)

    def test_configured_pins_use_worst_matching_node(self):
        nodes = [node(1, "NPXB02.corp.example.mil", location="SITEA", wm=[1, 2]),
                 node(2, "npxb02app", 2, location="SITEB"), node(3, "npxa01sw", 3),
                 node(4, "npxc01sw", wm=[3, 4])]
        doc = sitemap(nodes)
        pins = {s["id"]: s for s in doc["sites"]}
        self.assertEqual(set(pins), {"xb02", "xa01", "ms01"})
        self.assertTrue(all(s["placed"] for s in pins.values()))
        self.assertEqual((pins["xb02"]["lat"], pins["xb02"]["lon"]), (39.4, -93.2))
        self.assertEqual((pins["xb02"]["nodes"], pins["xb02"]["status"]), (2, "crit"))
        self.assertEqual(pins["xa01"]["status"], "warn")
        self.assertEqual(pins["ms01"]["status"], "stale")
        self.assertEqual(pins["ms01"]["node_note"], "no nodes with this code")
        self.assertEqual(doc["warnings"], [])
        self.assertTrue(all(s["status"] == "stale" for s in sitemap()["sites"]))

    def test_invalid_key_is_plotted_and_bad_coordinates_are_skipped(self):
        doc = sitemap(coords={"SITEA": [39.4, -93.2], "xb02": [0, 0], "xa01": {"lat": 96, "lon": 9}})
        self.assertEqual([(s["name"], s["status"]) for s in doc["sites"]], [("SITEA", "stale")])
        self.assertEqual(doc["unknown_coord_sites"], ["SITEA"])
        self.assertIn("matches no node names", " ".join(doc["warnings"]))
        self.assertTrue(any("Null Island" in w for w in doc["warnings"]))
        self.assertTrue(any("out of valid range" in w for w in doc["warnings"]))

    def test_wan_link_colours_skip_warning_and_no_inferred_links(self):
        pair = ["XB02", "xa01"]
        router_a = node(1, "npxb02sw", model="cisco switch")
        router_b = node(2, "npxa01sw", vendor="JUNIPER")
        server = node(3, "ntxb02app", 2, model="SITEA server")
        topology = {"connections": [[1, 10, 2, 20]]}
        self.assertEqual(sitemap([router_a, router_b], snapshot=topology)["links"], [])
        for status, expected in [(1, "ok"), (2, "crit"), (3, "warn"), (0, "stale")]:
            with self.subTest(status=status):
                doc = sitemap([router_a, dict(router_b, status_code=status), server],
                              links=[pair, ["xb02", "ms01"], ["xb02", "xc01"]])
                self.assertEqual([(l["a"], l["b"], l["status"]) for l in doc["links"]],
                                 [("xb02", "xa01", expected), ("xb02", "ms01", "stale")])
                self.assertTrue(any("xc01" in w and "skipped" in w for w in doc["warnings"]))
        doc = sitemap([router_a, router_b], links=[pair],
                      snapshot=dict(topology, interfaces=[{"id": 10, "oper_status": 2}]))
        self.assertEqual(doc["links"][0]["status"], "crit")
        self.assertIn("WAN interface down", doc["links"][0]["why"])
        self.assertEqual(doc["counts"]["ok"], 2)
        # 1.149.0: the network equipment classifier knows these routers; a custom network_match only adds devices
        self.assertEqual(sitemap([router_a, router_b], links=[pair], network_match=["*SITEA*"])["links"][0]["status"], "ok")

    def test_settings_reach_site_map_api_model(self):
        c = config(PORTAL_SITE_MAP_COORDS=json.dumps(COORDS),
                   PORTAL_SITE_MAP_LINKS=json.dumps([["xb02", "xa01"]]),
                   PORTAL_WALL_NETWORK_MATCH='["*SITEA*"]')
        board = wh.HealthBoard(c, None)
        board.swis_snap = {"read_at": NOW - 10, "nodes": [
            node(1, "npxb02sw", model="SITEA router"), node(2, "npxa01sw", vendor="SITEA", status=2),
        ]}
        board.swis_meta = {"state": "ok", "asof": NOW - 10}
        doc = json.loads(board.answer_sitemap(now=NOW)[1])
        self.assertEqual(doc["links"][0]["status"], "crit")


class NetworkViewsTests(unittest.TestCase):
    def test_disabled_routes_never_start_map_reader_and_ad_health_remains_available(self):
        c = config(PORTAL_NETMAP="1", PORTAL_SWIS_URL="https://swis.corp.example.mil",
                   PORTAL_SWIS_LOGIN='{"user":"SITEA","password":"x"}', PORTAL_NETAPP="0")
        self.assertFalse(c.wall_network_views)
        self.assertTrue(c.wall_health)
        portal = mock.Mock()
        board = mock.Mock(netlive=None)
        board.answer_health.return_value = (200, "{}", "")
        wall = mock.Mock(health=board)
        with mock.patch.object(sp, "NetLive") as live, mock.patch.object(sp, "NetmapHistoryLive") as history:
            handler_cls = sp.make_handler(c, portal, str(STATIC), wall=wall)
        live.assert_not_called()
        history.assert_not_called()
        handler = object.__new__(handler_cls)
        handler._who = mock.Mock(return_value="SITEA")
        handler._send = mock.Mock()
        handler.headers = {}
        handler.path = "/netmap"
        handler.do_GET()
        code, html = handler._send.call_args.args[:2]
        self.assertEqual(code, 200)
        self.assertIn(CUE, html)
        self.assertNotIn("netmap.js", html)
        for path in ("/api/netmap", "/api/netmap-history"):
            handler.path = path
            handler.do_GET()
            self.assertEqual(handler._send.call_args.args[0], 404)
        board.viewed.assert_not_called()
        handler.path = "/api/wall/health"
        handler.do_GET()
        self.assertEqual(handler._send.call_args.args[0], 200)
        board.viewed.assert_called_once_with(force=False, swis=False)
        for content in (sp.wall_page(c, "SITEA", {}), sp.sitemap_page(c, "SITEA", {})):
            self.assertIn('data-network-disabled="' + CUE + '"', content)
            self.assertIn('aria-disabled="true">Network map', content)
            self.assertNotIn('href="/portal/netmap"', content)

    @unittest.skipUnless(shutil.which("node"), "JavaScript checks need Node")
    def test_disabled_tabs_do_not_request_network_data(self):
        portal_js = (STATIC / "portal.js").read_text()
        subbar = portal_js[portal_js.index("function anccSubbarMount()"):portal_js.index("window.SAOpenDownModal =")]
        harness = """
const assert = require("node:assert/strict");
const cue = "Coming later - networking is being rebuilt";
const requests = [];
const attrs = {"data-wall": "/portal/wall", "data-netmap": "/portal/netmap", "data-network-disabled": cue};
class Element {
  constructor() { this.children = []; this.attrs = {}; this.classList = {remove() {}, toggle() {}}; }
  appendChild(e) { this.children.push(e); }
  getAttribute(k) { return this.attrs[k] || ""; }
  setAttribute(k, v) { this.attrs[k] = v; }
  replaceChildren(...children) { this.children = children; }
  addEventListener() {}
}
const host = new Element(), wall = new Element(), stage = new Element();
host.attrs = wall.attrs = attrs;
const document = {
  getElementById: id => id === "wall" ? wall : id === "ancc-subbar" ? host : null,
  documentElement: new Element(),
  createElement: () => new Element(),
  createTextNode: String,
  addEventListener() {}
};
const window = {addEventListener() {}}, location = {search: ""};
function setInterval() {}
function fetch(url) { requests.push(url); return new Promise(() => {}); }
"""
        probe = """
anccSubbarMount();
const bar = host.children[0], tabs = bar.children[0].children;
for (const id of ["network", "netmap"]) {
  const tab = tabs.find(tab => tab.getAttribute("data-ancc-view") === id);
  assert.equal(tab.disabled, true);
  assert.equal(tab.href, undefined);
}
assert.equal(bar.children[1].textContent, cue);
assert.equal(tabs.find(tab => tab.getAttribute("data-ancc-view") === "ad").href, "/portal/wall?view=ad");
window.SAWallHealth.render({}, stage, "net");
assert.deepEqual(requests, ["/portal/api/wall"]);
wall.attrs["data-health-src"] = "/portal/api/wall/health";
window.SAWallHealth.render({}, stage, "ad");
assert.deepEqual(requests, ["/portal/api/wall", "/portal/api/wall/health"]);
"""
        subprocess.run(["node", "-"], input=harness + subbar + (STATIC / "wall-health.js").read_text() + probe,
                       text=True, check=True, timeout=10)


if __name__ == "__main__":
    unittest.main()
