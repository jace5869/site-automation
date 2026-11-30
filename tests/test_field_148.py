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
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import render_field_148 as harness  # noqa: E402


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


if __name__ == "__main__":
    unittest.main(verbosity=2)
