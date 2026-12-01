#!/usr/bin/env python3
"""Acceptance gates for real portal views rendered against the field-shaped 1.148 fixture.

Runs tests/render_field_148.py headless and fails on:
  1. Horizontal scroll at 1280x800 or 800x600
  2. Any JS console error or uncaught exception
  3. Any ESXi host or vCenter appliance drawn/classified as a VM
  4. Any view rendering zero rows/tiles when the fixture has data for it

Usage:
    TMPDIR=$HOME/.cache/sa-test-tmp PATH=$HOME/.cache/sa-venv222/bin:$PATH \\
        python3 tests/test_field_148.py
"""
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FILES = os.path.join(ROOT, "roles", "site_portal_stack", "files")
UTILS = os.path.join(ROOT, "plugins", "module_utils")
for _p in (HERE, FILES, UTILS):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import render_field_148 as harness  # noqa: E402
import wall_fleet  # noqa: E402
import wall_model  # noqa: E402


class ServiceSiteRuleTests(unittest.TestCase):
    """Unit tests for 1.148.0 service-name, site-order, VM/infra, and stale/down precedence rules."""

    def test_new_names_resolve_service_type_and_site(self):
        r1 = wall_model.resolve_node_service_site("ntxa01ansbcmv01.example.test")
        self.assertEqual(r1["site"], "xa01")
        self.assertEqual(r1["service_part"], "ansb")
        self.assertEqual(r1["type_part"], "cmv")
        self.assertEqual(r1["services"][0]["name"], "Ansible")
        self.assertEqual(r1["services"][0]["source_kind"], "name")

        r2 = wall_model.resolve_node_service_site("npxb02dbsedbv01")
        self.assertEqual(r2["site"], "xb02")
        self.assertEqual(r2["service_part"], "dbse")
        self.assertEqual(r2["type_part"], "dbv")
        self.assertEqual(r2["services"][0]["name"], "Database")

    def test_longest_key_match_and_unassigned(self):
        custom = {"ac": {"name": "AC Short", "pri": 3}, "acas": {"name": "ACAS", "pri": 1}}
        r_hit = wall_model.resolve_node_service_site("ntxa01acascmv01", service_names=custom)
        self.assertEqual(r_hit["services"][0]["name"], "ACAS")
        self.assertEqual(r_hit["services"][0]["pri"], 1)

        r_miss = wall_model.resolve_node_service_site("ntxa01foobcmv01")
        self.assertEqual(r_miss["services"][0]["name"], "Unassigned (foob)")
        self.assertEqual(r_miss["services"][0]["source_kind"], "unassigned")

    def test_old_a_name_uses_sw_group_with_tag(self):
        r = wall_model.resolve_node_service_site("naxa01cmv07", groups=("svc_Directory", "loc_Ignore"))
        self.assertEqual(r["site"], "xa01")
        self.assertEqual(r["naming"], "old")
        self.assertEqual(r["services"][0]["name"], "Directory")
        self.assertEqual(r["services"][0]["source_kind"], "sw_group")
        self.assertEqual(r["services"][0]["source_tag"], "from SolarWinds group")

    def test_shipped_default_service_names_exact_and_unknown_unassigned(self):
        expected = {
            "adir": {"name": "Active Directory", "pri": 1},
            "dbse": {"name": "Database", "pri": 1},
            "dbv":  {"name": "Database", "pri": 1},
            "acas": {"name": "ACAS", "pri": 2},
            "iav":  {"name": "ACAS", "pri": 2},
            "nmv":  {"name": "Network Management", "pri": 2},
            "ansb": {"name": "Ansible", "pri": 2},
        }
        self.assertEqual(wall_model.DEFAULT_SERVICE_NAMES, expected)
        self.assertEqual(wall_model.opts_of({})["service_names"], expected)

        defaults_yml = os.path.join(ROOT, "roles", "site_portal_stack", "defaults", "main.yml")
        try:
            import yaml
            with open(defaults_yml, "r", encoding="utf-8") as fh:
                role_defaults = yaml.safe_load(fh)
            self.assertEqual(role_defaults.get("portal_wall_service_names"), expected)
        except ImportError:
            pass

        r_iav = wall_model.resolve_node_service_site("ntxa01iavcmv01")
        self.assertEqual(r_iav["services"][0]["name"], "ACAS")
        self.assertEqual(r_iav["services"][0]["pri"], 2)

        r_nmv = wall_model.resolve_node_service_site("ntxa01nmvcmv01")
        self.assertEqual(r_nmv["services"][0]["name"], "Network Management")
        self.assertEqual(r_nmv["services"][0]["pri"], 2)

        r_unknown = wall_model.resolve_node_service_site("ntxa01sqlxcmv01")
        self.assertEqual(r_unknown["services"][0]["name"], "Unassigned (sqlx)")
        self.assertEqual(r_unknown["services"][0]["source_kind"], "unassigned")

        for removed in ("dc", "sql", "web", "app", "fs", "bkp", "mail", "log", "prt", "av", "wsus", "sccm", "ca"):
            self.assertNotIn(removed, wall_model.DEFAULT_SERVICE_NAMES)

    def test_svc_groups_fold_by_longest_prefix_and_strip_underscores(self):
        r_def = wall_model.resolve_node_service_site("naxa01db01", groups=("svc_Enterprise_Database",))
        self.assertEqual(r_def["services"][0]["name"], "Database", r_def["services"])
        custom = {
            "sql": {"name": "Database", "pri": 1},
            "fs":  {"name": "File Shares", "pri": 2},
            "app": {"name": "App Tier", "pri": 2},
        }
        for g in ("svc_SQL_Transactional", "svc_SQL_Reporting"):
            r = wall_model.resolve_node_service_site("naxa01db01", groups=(g,), service_names=custom)
            self.assertEqual(r["services"][0]["name"], "Database", (g, r["services"]))
        for g in ("svc_File_Shares_Core", "svc_File_Shares_Regional"):
            r = wall_model.resolve_node_service_site("naxa01fs01", groups=(g,), service_names=custom)
            self.assertEqual(r["services"][0]["name"], "File Shares", (g, r["services"]))
        for g in ("svc_App_Tier_Alpha", "svc_App_Tier_Gamma"):
            r = wall_model.resolve_node_service_site("naxa01ap01", groups=(g,), service_names=custom)
            self.assertEqual(r["services"][0]["name"], "App Tier", (g, r["services"]))
        r_ca = wall_model.resolve_node_service_site("naxa01ap02", groups=("svc_Cache_Cluster",))
        self.assertEqual(r_ca["services"][0]["name"], "Cache Cluster")
        self.assertNotIn("_", r_ca["services"][0]["name"])
        r_log = wall_model.resolve_node_service_site("naxa01ap03", groups=("svc_Logistics_ERP",))
        self.assertEqual(r_log["services"][0]["name"], "Logistics ERP")

    def test_order_sites_prefixes_then_az(self):
        got = wall_model.order_sites(
            ["us02", "de02", "it03", "dj01", "zz01", "aa01"],
            ["de02", "it03", "dj", "us"],
        )
        self.assertEqual(got, ["de02", "it03", "dj01", "us02", "aa01", "zz01"])

    def test_esxi_vcenter_photon_never_vms_and_down_stale_rules(self):
        import datetime as _dt
        now = 1_800_000_000
        at_curr = now - 10
        at_stale = now - 7200
        sync_curr = _dt.datetime.fromtimestamp(at_curr, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        sync_old = _dt.datetime.fromtimestamp(at_stale, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        snap = {
            "state": "ok",
            "at": at_curr,
            "groups_at": at_curr,
            "nodes": [
                {"NodeID": 1, "Caption": "npde02esxi01", "DNS": "npde02esxi01.example.test", "IPAddress": "192.0.2.1", "Status": 1, "ResponseTime": 1, "PercentLoss": 0, "UnManaged": False, "StatusDescription": "Node status is Up.", "Vendor": "VMware", "MachineType": "VMware ESXi 8", "LastSync": sync_curr},
                {"NodeID": 2, "Caption": "npde02vcenter01", "DNS": "npde02vcenter01.example.test", "IPAddress": "192.0.2.2", "Status": 1, "ResponseTime": 1, "PercentLoss": 0, "UnManaged": False, "StatusDescription": "Node status is Up.", "Vendor": "VMware", "MachineType": "VMware Photon OS", "LastSync": sync_curr},
                {"NodeID": 3, "Caption": "npde02acascmv01", "DNS": "npde02acascmv01.example.test", "IPAddress": "192.0.2.3", "Status": 2, "ResponseTime": -1, "PercentLoss": 100, "UnManaged": False, "StatusDescription": "Node status is Down.", "Vendor": "Linux", "MachineType": "Linux", "LastSync": sync_curr},
                {"NodeID": 4, "Caption": "npde02acascmv02", "DNS": "npde02acascmv02.example.test", "IPAddress": "192.0.2.4", "Status": 1, "ResponseTime": 1, "PercentLoss": 0, "UnManaged": False, "StatusDescription": "Node status is Up.", "Vendor": "Linux", "MachineType": "Linux", "LastSync": sync_old},
                {"NodeID": 5, "Caption": "npde02dbsecmv01", "DNS": "npde02dbsecmv01.example.test", "IPAddress": "192.0.2.5", "Status": 1, "ResponseTime": 2, "PercentLoss": 0, "UnManaged": False, "StatusDescription": "Node status is Up.", "Vendor": "Linux", "MachineType": "Linux", "LastSync": sync_old},
            ],
            "groups": {
                "list": [(10, "svc_Infrastructure", 1)],
                "members": {"1": [10], "2": [10]},
            },
        }
        view = {
            "sources": {
                "vc1": {
                    "kind": "vcenter",
                    "name": "vcenter01",
                    "state": "ok",
                    "at": now - 10,
                    "snap": {
                        "hosts": [{"name": "npde02esxi01.example.test", "state": "connected"}],
                        "vms": [
                            {"name": "npde02esxi01", "guest": "npde02esxi01.example.test", "ip": ["192.0.2.1"], "host": "npde02esxi01.example.test", "power": "poweredOn"},
                            {"name": "npde02vcenter01", "guest": "npde02vcenter01.example.test", "ip": ["192.0.2.2"], "host": "npde02esxi01.example.test", "power": "poweredOn"},
                            {"name": "npde02acascmv01", "guest": "npde02acascmv01.example.test", "ip": ["192.0.2.3"], "host": "npde02esxi01.example.test", "power": "poweredOn"},
                        ],
                    },
                }
            },
            "history": {},
        }
        fo, _ = wall_fleet.opts_of({"group_by": "groups"})
        fleet = wall_fleet.model(snap, view, fo, now)
        cl = wall_model.classify_fleet_nodes(fleet, {}, now)
        by_name = {n["name"]: n for n in cl["nodes"]}
        self.assertFalse(by_name["npde02esxi01"]["is_vm"])
        self.assertFalse(by_name["npde02vcenter01"]["is_vm"])
        self.assertTrue(by_name["npde02esxi01"]["is_infra"])
        self.assertTrue(by_name["npde02vcenter01"]["is_infra"])
        self.assertTrue(by_name["npde02acascmv01"]["is_vm"])
        # Confirmed down wins over stale/up; stale poll is never green ("up")
        lights = wall_model.build_lights_grid({}, fleet, {}, {}, now)
        ac_row = next(r for r in lights["services"] if r["name"] == "ACAS")
        self.assertEqual(ac_row["cells"]["de02"]["status"], "down")
        self.assertEqual(ac_row["cells"]["de02"]["counts"]["down"], 1)
        db_row = next(r for r in lights["services"] if r["name"] == "Database")
        self.assertEqual(db_row["cells"]["de02"]["status"], "stale")
        self.assertNotEqual(db_row["cells"]["de02"]["status"], "up")
        # Stale/truncated feed is never green ("up")
        snap_stale = dict(snap, at=at_stale, groups_at=at_stale)
        fleet_stale = wall_fleet.model(snap_stale, view, fo, now)
        lights_stale = wall_model.build_lights_grid({}, fleet_stale, {}, {}, now)
        self.assertTrue(lights_stale["feed"]["stale"])
        db_stale = next(r for r in lights_stale["services"] if r["name"] == "Database")
        self.assertNotEqual(db_stale["cells"]["de02"]["status"], "up")



class Field148FixtureTests(unittest.TestCase):
    """Verify the generated fixture matches the real-world field shape."""

    def test_fixture_shape_invariants(self):
        fx = harness.load_fixture()
        sw = fx["solarwinds"]
        vc = fx["vcenters"]
        ad = fx["ad"]
        pc = fx["portal_config"]
        c = fx["manifest"]["counts"]

        self.assertEqual(len(sw["nodes"]), 967)
        self.assertEqual(c["up"], 821)
        self.assertEqual(c["down"], 18)
        self.assertEqual(c["warning"], 10)
        self.assertEqual(c["unmanaged"] + c["unknown"], 967 - 821 - 18 - 10)
        self.assertEqual(c["sites"], 15)
        self.assertGreaterEqual(c["xm01_nodes"], 35)
        self.assertEqual(c["roles"], 20)
        self.assertEqual(c["svc_groups"], 100)
        self.assertEqual(c["loc_groups"], 15)
        self.assertEqual(c["os_groups"], 10)
        self.assertEqual(c["maps_guid_groups"], 25)
        self.assertEqual(c["odd_groups"], 5)
        self.assertEqual(c["esxi_hosts"], 6)
        self.assertEqual(c["vcenter_appliances"], 2)
        self.assertEqual(sw["interfaces_http_error"], 400)
        self.assertEqual(c["volumes_at_100"], 1)
        self.assertEqual(len(vc["vcenters"]), 2)
        self.assertEqual(len(vc["vcenters"][0]["snap"]["vms"]), 600)
        self.assertEqual(vc["vcenters"][1]["age_s"], 1500)
        self.assertEqual(vc["ontap"], [])
        self.assertEqual(len(ad["dcs"]), 28)
        self.assertEqual(c["ad_max_lag_min"], 15.0)
        self.assertEqual(len(pc["portal_site_map_coords"]), 8)


@unittest.skipUnless(harness.find_browser(), "no headless Chrome/Chromium available")
class Field148AcceptanceGates(unittest.TestCase):
    """Headless browser acceptance gates across all 7 views at 1280x800 and 800x600."""

    @classmethod
    def setUpClass(cls):
        cls.tmp_out = tempfile.mkdtemp(prefix="sa-gate148-", dir=os.environ.get("TMPDIR"))
        cls.report = harness.run_harness(out_dir=cls.tmp_out, make_shots=False)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp_out, ignore_errors=True)

    def test_gate_no_horizontal_scroll(self):
        bad = []
        for v in self.report["views"]:
            for c in v["combos"]:
                if c["hscroll"] or c["wider_elements"]:
                    bad.append(
                        "%s [%dx%d %s]: scrollW=%d viewport=%d wider=%d"
                        % (v["id"], c["w"], c["h"], c["theme"], c["doc_scroll_w"], c["viewport_w"], len(c["wider_elements"]))
                    )
        self.assertEqual(bad, [], "Horizontal scroll detected:\n  " + "\n  ".join(bad))

    def test_gate_no_js_console_errors(self):
        bad = []
        for v in self.report["views"]:
            for c in v["combos"]:
                for err in c.get("console_errors") or []:
                    bad.append("%s [%dx%d %s]: %s" % (v["id"], c["w"], c["h"], c["theme"], err))
        self.assertEqual(bad, [], "JS console errors detected:\n  " + "\n  ".join(bad))

    def test_gate_no_esxi_or_vcenter_drawn_as_vm(self):
        bad = []
        for h in self.report.get("api_infra_as_vm") or []:
            bad.append("API %s: %s (%s) model=%r" % (h["api"], h["name"], h["kind"], h.get("model")))
        for v in self.report["views"]:
            for c in v["combos"]:
                for dh in c.get("dom_infra_as_vm") or []:
                    bad.append("DOM %s [%dx%d %s]: %s" % (v["id"], c["w"], c["h"], c["theme"], dh))
        self.assertEqual(bad, [], "ESXi/vCenter node drawn or classified as a VM:\n  " + "\n  ".join(bad))

    def test_gate_no_view_renders_zero_rows(self):
        bad = []
        for v in self.report["views"]:
            if not v.get("expect_data"):
                continue
            for c in v["combos"]:
                if (c.get("primary_drawn") or 0) <= 0:
                    bad.append(
                        "%s [%dx%d %s]: primary_drawn=0 counts=%s ready=%s"
                        % (v["id"], c["w"], c["h"], c["theme"], c.get("counts"), c.get("ready"))
                    )
        self.assertEqual(bad, [], "View rendered zero rows despite fixture data:\n  " + "\n  ".join(bad))

    def test_gate_services_resolve_per_rules(self):
        s = self.report.get("service_summary") or {}
        named_svcs = s.get("named_services") or []
        named_nodes = int(s.get("named_nodes") or 0)
        unassigned_nodes = int(s.get("unassigned_nodes") or 0)
        sw_nodes = int(s.get("sw_group_nodes") or 0)
        self.assertGreaterEqual(len(named_svcs), 5, "Too few named services: %r" % (named_svcs,))
        self.assertGreater(named_nodes, unassigned_nodes * 4, "Too many Unassigned nodes (%d vs %d named)" % (unassigned_nodes, named_nodes))
        self.assertGreater(sw_nodes, 0, "Expected old 'a' hostnames resolved from SolarWinds groups")

    def test_gate_site_order_respected(self):
        cfg_order = ((harness.load_fixture().get("portal_config") or {}).get("wall_opts") or {}).get("site_order") or list(wall_model.DEFAULT_SITE_ORDER)
        checked = 0
        for v in self.report["views"]:
            if v["id"] not in ("lights", "service_detail", "sitemap"):
                continue
            for c in v["combos"]:
                if c["w"] != 1280:
                    continue
                dom_sites = c.get("site_order_dom") or []
                self.assertTrue(dom_sites, "%s [%dx%d %s]: site_order_dom empty" % (v["id"], c["w"], c["h"], c["theme"]))
                expected = wall_model.order_sites(dom_sites, cfg_order)
                self.assertEqual(dom_sites, expected, "%s [%dx%d %s]: site order mismatch" % (v["id"], c["w"], c["h"], c["theme"]))
                checked += 1
        self.assertGreaterEqual(checked, 6)

    def test_gate_lights_row_labels_clean_and_unique(self):
        checked = 0
        for v in self.report["views"]:
            if v["id"] != "lights":
                continue
            for c in v["combos"]:
                labels = c.get("row_labels") or []
                self.assertTrue(labels, "lights [%dx%d %s]: row_labels empty" % (c["w"], c["h"], c["theme"]))
                bad_tok = [lbl for lbl in labels if "_" in lbl or "svc_" in lbl.lower()]
                self.assertEqual(bad_tok, [], "lights [%dx%d %s]: raw _ or svc_ label: %r" % (c["w"], c["h"], c["theme"], bad_tok))
                seen = {}
                dups = []
                for lbl in labels:
                    k = lbl.casefold()
                    if k in seen:
                        dups.append((seen[k], lbl))
                    seen[k] = lbl
                self.assertEqual(dups, [], "lights [%dx%d %s]: duplicate display labels: %r" % (c["w"], c["h"], c["theme"], dups))
                checked += 1
        self.assertGreaterEqual(checked, 4)

    def test_gate_sitemap_callout_grid_and_wan_matrix(self):
        checked = 0
        for v in self.report["views"]:
            if v["id"] != "sitemap":
                continue
            for c in v["combos"]:
                cnt = c.get("counts") or {}
                self.assertGreaterEqual(cnt.get("callout_layers") or 0, 1, "sitemap missing callout_layer: %r" % (cnt,))
                self.assertGreaterEqual(cnt.get("callouts") or 0, 1, "sitemap missing callouts: %r" % (cnt,))
                self.assertGreaterEqual(cnt.get("all_grids") or 0, 1, "sitemap missing all-sites grid: %r" % (cnt,))
                self.assertGreaterEqual(cnt.get("all_sites") or 0, 1, "sitemap missing all-sites cards: %r" % (cnt,))
                self.assertGreaterEqual(cnt.get("wan_cards") or 0, 1, "sitemap missing WAN matrix card: %r" % (cnt,))
                self.assertGreaterEqual(cnt.get("wan_grids") or 0, 1, "sitemap missing WAN matrix grid: %r" % (cnt,))
                self.assertGreaterEqual(cnt.get("wan_pairs") or 0, 1, "sitemap missing WAN matrix pairs: %r" % (cnt,))
                self.assertEqual(cnt.get("split_side") or 0, 0, "sitemap still showing old split side list: %r" % (cnt,))
                checked += 1
        self.assertGreaterEqual(checked, 4)

    def test_gate_no_raw_svc_prefix_outside_sw_group_tag(self):
        bad = []
        checked = 0
        for v in self.report["views"]:
            if v["id"] not in ("monitor", "lights", "service_detail"):
                continue
            for c in v["combos"]:
                checked += 1
                for hit in c.get("raw_svc_text_nodes") or []:
                    bad.append(
                        "%s [%dx%d %s]: %s -> %r"
                        % (v["id"], c["w"], c["h"], c["theme"], hit.get("sel"), hit.get("text"))
                    )
        self.assertGreaterEqual(checked, 12)
        self.assertEqual(
            bad, [],
            "Visible text node starting with 'svc_' outside 'from SolarWinds group' tag:\n  " + "\n  ".join(bad),
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
