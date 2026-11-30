#!/usr/bin/env python3
"""Unit and UI regressions for Site map coordinates, validation, and settings warnings."""
import json
import os
import re
import shutil
import subprocess
import sys
import unittest

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
ROLE = os.path.join(ROOT, "roles", "site_portal_stack")
FILES = os.path.join(ROLE, "files")
STATIC = os.path.join(FILES, "static")
for p in (FILES, os.path.join(ROOT, "plugins", "module_utils"), os.path.join(ROOT, "plugins", "filter")):
    if p not in sys.path:
        sys.path.insert(0, p)

import site_portal as sp  # noqa: E402
import wall_health as wh  # noqa: E402

NOW = 1_800_000_000.0


def read(*parts):
    with open(os.path.join(*parts), encoding="utf-8") as fh:
        return fh.read()


def sample_swis(now=NOW):
    return {
        "read_at": now - 20,
        "url": "https://swis.corp.example.mil:17774",
        "cut": False,
        "nodes": [
            {"id": 1, "name": "SITEA-RTR01.corp.example.mil", "ip": "192.0.2.1",
             "status_code": 1, "status_text": "Up", "vendor": "Cisco", "model": "ISR4451",
             "location": "SITEA, Bldg 1", "resp": 20.0, "loss": 0.0, "unmanaged": False,
             "last_sync": now - 30, "props": {"Lat": 10.0, "Lon": 20.0}, "wm": [38.895, -77.036]},
            {"id": 2, "name": "SITEB-RTR01.corp.example.mil", "ip": "192.0.2.11",
             "status_code": 1, "status_text": "Up", "vendor": "Cisco", "model": "ISR4451",
             "location": "SITEB, Core", "resp": 35.0, "loss": 0.0, "unmanaged": False,
             "last_sync": now - 30, "props": {}, "wm": [50.110, 8.682]},
            {"id": 3, "name": "SITEC-RTR01.corp.example.mil", "ip": "192.0.2.21",
             "status_code": 1, "status_text": "Up", "vendor": "Cisco", "model": "ISR4451",
             "location": "SITEC, Closet 3", "resp": 18.0, "loss": 0.0, "unmanaged": False,
             "last_sync": now - 30, "props": {}, "wm": [0.0, 0.0]},
            {"id": 4, "name": "SITED-RTR01.corp.example.mil", "ip": "192.0.2.31",
             "status_code": 1, "status_text": "Up", "vendor": "Cisco", "model": "ISR4451",
             "location": "SITED, Room 4", "resp": 22.0, "loss": 0.0, "unmanaged": False,
             "last_sync": now - 30, "props": {}, "wm": None},
        ],
        "volumes_read": True, "volumes": [],
        "interfaces_read": True, "interfaces": [],
        "connections": [[1, 100, 2, 200]],
        "topology": "Orion.TopologyConnections", "topology_ok": True,
        "groups": {1: ["Core"], 2: ["Core"], 3: ["Edge"], 4: ["Edge"]},
        "not_read": {},
    }


class SiteMapCoordsModelTests(unittest.TestCase):
    def test_case_insensitive_duplicate_keeps_first_entry(self):
        coords, warnings = wh.parse_site_map_coords({"XX01": [39.4, -93.2], "xx01": [40.0, -75.0]})
        self.assertEqual(coords["xx01"]["coord"], (39.4, -93.2))
        self.assertTrue(any("more than once" in w and "xx01" in w for w in warnings))

    def test_bad_coords_ignored_and_warned_never_crashes(self):
        snap = sample_swis(NOW)
        bad_map = {
            "SITEA": [95.0, 10.0],              # lat out of range -> falls back to SolarWinds
            "SITEB": [0, 0],                    # Null Island -> falls back to SolarWinds
            "SITEC": ["not-a-lat", -77.0],      # non-numeric -> stays unplaced
            "SITED": "39.4, -93.2",             # not a [lat, lon] pair -> stays unplaced
            "BAD_LEN": [39.4],                  # wrong length
            "BAD_LON": [10.0, -181.0],          # lon out of range
            "BAD_BOOL": [True, 10.0],           # bool rejected by valid_coord
            "BAD_NAN": [float("nan"), 10.0],    # NaN rejected by valid_coord
            "BAD_DICT": {"x": 39.4, "y": -93.2},        # dict without lat/lon keys
            "BAD_DICT_HALF": {"lat": 39.4},             # dict missing lon/longitude
            "BAD_NONE": None,
            "": [39.4, -93.2],                  # blank site code
        }
        sm = wh.build_sitemap(
            snap, {"state": "ok", "asof": NOW - 10}, {}, wh.HealthTracker(), NOW,
            site_map_coords=bad_map,
        )
        self.assertEqual(sm["sites"], [])
        # Every bad entry produced a plain warning
        joined = "\n".join(sm["warnings"])
        self.assertEqual(len(sm["warnings"]), len(bad_map))
        for needle in ("SITEA", "out of valid range", "SITEB", "Null Island", "SITEC",
                       "SITED", "expected [lat, lon] or {lat: x, lon: y}", "BAD_LEN", "BAD_LON",
                       "BAD_BOOL", "BAD_NAN", "BAD_DICT", "BAD_DICT_HALF", "BAD_NONE", "blank site code"):
            self.assertIn(needle, joined)

        # Malformed top-level values (bad JSON string, list, int) never crash and warn
        for bad_top in ("{bad json", ["SITEA", 1, 2], 42):
            sm_bad = wh.build_sitemap(snap, {"state": "ok", "asof": NOW - 10}, {}, wh.HealthTracker(), NOW,
                                      site_map_coords=bad_top)
            self.assertTrue(sm_bad["warnings"], bad_top)
            self.assertEqual(sm_bad["sites"], [])

    def test_dict_coord_forms_lat_lon_and_latitude_longitude(self):
        """1.145.0: portal_site_map_coords accepts [lat, lon], {lat, lon}, and {latitude, longitude};
        expected-form warning appears only when neither form fits."""
        snap = sample_swis(NOW)
        sm = wh.build_sitemap(
            snap, {"state": "ok", "asof": NOW - 10}, {}, wh.HealthTracker(), NOW,
            site_map_coords={
                "xx01": {"lat": 39.4, "lon": -93.2},
                "yy02": {"latitude": 51.5074, "longitude": -0.1278},
                "zz03": {"Lat": 34.9, "Lon": -112.8},
                "ww04": [41.88, -87.63],
            },
        )
        by = {s["name"]: s for s in sm["sites"]}
        self.assertEqual((by["xx01"]["lat"], by["xx01"]["lon"]), (39.4, -93.2))
        self.assertEqual(by["xx01"]["coord_source_kind"], "settings")
        self.assertEqual((by["yy02"]["lat"], by["yy02"]["lon"]), (51.5074, -0.1278))
        self.assertEqual(by["yy02"]["coord_source_kind"], "settings")
        self.assertEqual((by["zz03"]["lat"], by["zz03"]["lon"]), (34.9, -112.8))
        self.assertEqual(by["zz03"]["coord_source_kind"], "settings")
        self.assertEqual((by["ww04"]["lat"], by["ww04"]["lon"]), (41.88, -87.63))
        self.assertEqual(by["ww04"]["coord_source_kind"], "settings")
        self.assertEqual(sm["warnings"], [])
        self.assertEqual(sm["unknown_coord_sites"], [])

        # Invalid numeric values inside {lat, lon} / {latitude, longitude} report valid_coord reason,
        # NOT the expected-form warning; malformed dicts report expected-form warning.
        _, warns = wh.parse_site_map_coords({
            "OUT_OF_RANGE": {"lat": 95.0, "lon": 10.0},
            "NULL_ISLAND": {"latitude": 0, "longitude": 0},
            "NON_NUM": {"lat": "north", "lon": -77.0},
            "BOOL_VAL": {"lat": True, "lon": 10.0},
            "NO_KEYS": {"x": 1, "y": 2},
            "ONLY_LAT": {"latitude": 39.4},
        })
        by_w = {w.split("'")[1]: w for w in warns}
        self.assertIn("out of valid range", by_w["OUT_OF_RANGE"])
        self.assertNotIn("expected [lat, lon]", by_w["OUT_OF_RANGE"])
        self.assertIn("Null Island", by_w["NULL_ISLAND"])
        self.assertNotIn("expected [lat, lon]", by_w["NULL_ISLAND"])
        self.assertIn("no latitude/longitude", by_w["NON_NUM"])
        self.assertNotIn("expected [lat, lon]", by_w["NON_NUM"])
        self.assertIn("no latitude/longitude", by_w["BOOL_VAL"])
        self.assertNotIn("expected [lat, lon]", by_w["BOOL_VAL"])
        self.assertIn("expected [lat, lon] or {lat: x, lon: y} / {latitude: x, longitude: y}", by_w["NO_KEYS"])
        self.assertIn("expected [lat, lon] or {lat: x, lon: y} / {latitude: x, longitude: y}", by_w["ONLY_LAT"])

class EnvAndDeployWiringTests(unittest.TestCase):
    def cfg(self, **env):
        base = {"PORTAL_DATA": "/tmp/sa-1411-test", "PORTAL_REPORTS": "/tmp", "PORTAL_ACTIONS": "/nonexistent",
                "PORTAL_AAP_URL": "http://127.0.0.1:9", "PORTAL_AAP_TOKEN": "x"}
        base.update(env)
        return sp.Config(base)

    def test_portal_config_and_healthboard_wire_site_map_coords(self):
        # JSON string in env var (as from container env)
        c_json = self.cfg(PORTAL_SITE_MAP_COORDS=json.dumps({"sitea": [39.4, -93.2], "SITEZ": [35.0, -80.0]}))
        self.assertEqual(c_json.site_map_coords, {"sitea": [39.4, -93.2], "SITEZ": [35.0, -80.0]})
        self.assertEqual(c_json.site_map_coords_warnings, [])

        # Native dict (as from settings.json)
        c_dict = self.cfg(PORTAL_SITE_MAP_COORDS={"SITEA": [39.4, -93.2]})
        self.assertEqual(c_dict.site_map_coords, {"SITEA": [39.4, -93.2]})

        # Bad JSON / non-mapping never crashes Config and surfaces a plain warning on /api/sitemap
        c_bad = self.cfg(PORTAL_SITE_MAP_COORDS="{not-json")
        self.assertEqual(c_bad.site_map_coords, {})
        self.assertTrue(any("invalid JSON" in w for w in c_bad.site_map_coords_warnings))

        c_list = self.cfg(PORTAL_SITE_MAP_COORDS=["SITEA"])
        self.assertEqual(c_list.site_map_coords, {})
        self.assertTrue(any("mapping" in w for w in c_list.site_map_coords_warnings))

        # End-to-end through HealthBoard.answer_sitemap() with both [lat, lon] and {lat, lon} / {latitude, longitude}
        c_mix = self.cfg(PORTAL_SITE_MAP_COORDS=json.dumps({
            "xx01": {"lat": 39.4, "lon": -93.2},
            "zz03": {"latitude": 34.9, "longitude": -112.8},
            "SITEZ": [35.0, -80.0],
        }))
        hb = wh.HealthBoard(c_mix, None)
        hb.swis_snap = sample_swis(NOW)
        hb.swis_meta = {"state": "ok", "asof": NOW - 10, "why": ""}
        code, body, etag = hb.answer_sitemap(now=NOW)
        self.assertEqual(code, 200)
        self.assertTrue(etag)
        doc = json.loads(body)
        by = {s["name"]: s for s in doc["sites"]}
        self.assertEqual((by["xx01"]["lat"], by["xx01"]["lon"]), (39.4, -93.2))
        self.assertEqual(by["xx01"]["coord_source_kind"], "settings")
        self.assertEqual((by["zz03"]["lat"], by["zz03"]["lon"]), (34.9, -112.8))
        self.assertEqual(by["zz03"]["coord_source_kind"], "settings")
        self.assertEqual(doc["unknown_coord_sites"], ["SITEZ"])
        self.assertTrue(any("SITEZ" in w for w in doc["warnings"]))

        hb_bad = wh.HealthBoard(c_bad, None)
        hb_bad.swis_snap = sample_swis(NOW)
        hb_bad.swis_meta = {"state": "ok", "asof": NOW - 10, "why": ""}
        _, bad_body, _ = hb_bad.answer_sitemap(now=NOW)
        bad_doc = json.loads(bad_body)
        self.assertTrue(any("invalid JSON" in w for w in bad_doc["warnings"]))

    def test_defaults_tasks_all_yml_docs_changelog_and_csp(self):
        defaults = read(ROLE, "defaults", "main.yml")
        tasks = read(ROLE, "tasks", "main.yml")
        all_yml = read(ROOT, "playbooks", "group_vars", "all.yml")
        doc = read(ROOT, "docs", "SITE_PORTAL.md")
        ch = read(ROOT, "CHANGELOG.md")
        js = read(STATIC, "site-map.js")

        # 1.141.1 changelog header present
        self.assertIn("\n## 1.141.1 — 2026-11-28\n", ch)
        # Setting default and comment
        self.assertRegex(defaults, r"(?m)^portal_site_map_coords:\s*\{\}\s*#.*Site code")
        # Task validation and env wiring
        parsed_tasks = yaml.safe_load(tasks)
        settings, = [t["vars"]["_settings"] for t in parsed_tasks if "_settings" in t.get("vars", {})]
        self.assertIn("PORTAL_SITE_MAP_COORDS", settings)
        self.assertIn("portal_site_map_coords", settings["PORTAL_SITE_MAP_COORDS"])
        self.assertIn("portal_site_map_coords is mapping", tasks)
        # Commented example in playbooks/group_vars/all.yml with SITEA/SITEB placeholders (not live)
        self.assertRegex(all_yml, r"(?m)^#\s*portal_site_map_coords:")
        self.assertRegex(all_yml, r"(?m)^#\s+it03:\s*\[")
        self.assertRegex(all_yml, r"(?m)^#\s+de02:\s*\[")
        self.assertNotRegex(all_yml, r"(?m)^portal_site_map_coords:")
        # Docs section 'Site map: coordinates by site code and WAN links'
        self.assertIn("Site map: coordinates by site code and WAN links", doc)
        self.assertIn("portal_site_map_coords", doc)
        # Strict CSP on site-map.js
        self.assertNotIn("innerHTML", js)
        self.assertNotIn("insertAdjacentHTML", js)
        self.assertNotIn("eval(", js)


@unittest.skipUnless(shutil.which("node"), "UI DOM tests need Node")
class SiteMapUiTests(unittest.TestCase):
    def test_list_view_details_drawer_side_list_and_warning_banner(self):
        sm = wh.build_sitemap(
            sample_swis(NOW), {"state": "ok", "asof": NOW - 10}, {}, wh.HealthTracker(), NOW,
            site_map_coords={"XX01": [39.4, -93.2], "YY02": [99, 0], "zz03": [35.0, -80.0], "SITEA": [40, -80]},
            site_map_links=[["xx01", "zz03"]],
        )
        payload = json.dumps(sm)
        harness = """
        const assert = require("node:assert/strict");
        class Element {
          constructor(tag) {
            this.tagName = String(tag || "div").toUpperCase();
            this.children = [];
            this.attrs = {};
            this.listeners = {};
            this.className = "";
            this.style = {};
            this.classList = {
              _s: new Set(),
              toggle(k, v) { if (v) this._s.add(k); else this._s.delete(k); },
              add(k) { this._s.add(k); },
              remove(k) { this._s.delete(k); },
              contains(k) { return this._s.has(k); }
            };
          }
          addEventListener(ev, fn) { (this.listeners[ev] ||= []).push(fn); }
          click() { (this.listeners.click || []).forEach(fn => fn({stopPropagation() {}, target: this})); }
          querySelector() { return null; }
          getAttribute(k) { return this.attrs[k] ?? null; }
          setAttribute(k, v) { this.attrs[k] = String(v); }
          get firstChild() { return this.children[0]; }
          appendChild(c) { this.children.push(c); return c; }
          removeChild(c) { this.children.splice(this.children.indexOf(c), 1); }
          findAll(pred, out = []) {
            if (pred(this)) out.push(this);
            for (const c of this.children) if (c instanceof Element) c.findAll(pred, out);
            return out;
          }
          get textContent() { return this.children.map(c => c instanceof Element ? c.textContent : String(c)).join(" "); }
        }
        const page = new Element("div");
        const drawerBack = new Element("div");
        const bodyKids = [];
        const document = {
          documentElement: new Element("html"),
          body: {appendChild(el) { bodyKids.push(el); }, contains: () => true},
          createElement: tag => new Element(tag),
          createElementNS: (ns, tag) => new Element(tag),
          createTextNode: s => String(s),
          addEventListener() {},
          getElementById: id => id === "site-map" ? page : (id === "sm-back" ? drawerBack : null)
        };
        const location = {search: "?view=list", href: "https://portal.corp.example.mil/portal/sitemap"};
        const window = {addEventListener() {}, WALL_LAND: []};
        function setInterval() { return 1; }
        function clearInterval() {}
        const DOC = """ + payload + """;
        function fetch() { return Promise.resolve({ok: true, status: 200, headers: {get: () => '"v1"'}, json: async () => DOC}); }
        const flush = () => new Promise(r => setImmediate(r));
        """
        probe = """
        (async () => {
          await flush();
          await flush();
          const warnBanner = page.findAll(e => e.className.includes("sm-coord-warn"))[0];
          assert.ok(warnBanner, "warning banner must render");
          assert.match(warnBanner.textContent, /SETTINGS WARNING/);
          assert.match(warnBanner.textContent, /YY02.*out of valid range/);
          assert.match(warnBanner.textContent, /SITEA.*matches no node names/);

          const rows = page.findAll(e => e.tagName === "TR");
          assert.equal(rows.length, 4, "header + three configured sites");
          assert.match(rows[0].textContent, /Source/);
          const pinRow = rows.slice(1).find(row => row.children[0]?.textContent.trim() === "xx01");
          assert.match(pinRow.textContent, /39\\.400, -93\\.200/);
          assert.match(pinRow.textContent, /settings/);
          assert.match(pinRow.textContent, /no nodes with this code/);
          pinRow.click();
          assert.match(drawerBack.textContent, /Coordinate source.*settings/);
          assert.match(drawerBack.textContent, /no nodes with this code/);

          const splitBtn = page.findAll(e => e.tagName === "BUTTON" && e.textContent.trim() === "Split")[0];
          splitBtn.click();
          assert.equal(page.findAll(e => e.getAttribute("class") === "sm-link stale").length, 1);
          const sideItems = page.findAll(e => e.className.includes("sm-item "));
          assert.match(sideItems.map(e => e.textContent).join(" "), /xx01.*no nodes with this code/);
        })();
        """
        subprocess.run(["node", "-"], text=True, timeout=10, check=True,
                       input=harness + read(STATIC, "site-map.js") + "\n" + probe)


if __name__ == "__main__":
    unittest.main(verbosity=1)
