#!/usr/bin/env python3
"""ANCC 1.147.0 tests: Services view, Lights priority matrix, Ops monitor fold/drawer, source & priority rules."""
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
FILES = os.path.join(ROOT, "roles", "site_portal_stack", "files")
sys.path.insert(0, os.path.join(ROOT, "plugins", "filter"))
sys.path.insert(0, os.path.join(ROOT, "plugins", "module_utils"))
sys.path.insert(0, FILES)
sys.path.insert(0, os.path.join(ROOT, "tests", "wall"))
sys.path.insert(0, os.path.join(ROOT, "tests", "netapp"))

import wall_model as wm  # noqa: E402
import demo  # noqa: E402


NOW = 1764500000
GUID_GRP = "MAPS-a1b2c3d4-1111-2222-3333-444455556666"


def _find_browser():
    for name in ("google-chrome", "chromium", "chromium-browser"):
        p = shutil.which(name)
        if p:
            return p
    for pat in (
        os.path.expanduser("~/.cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux*/chrome-headless-shell"),
        os.path.expanduser("~/.cache/ms-playwright/chromium-*/chrome-linux*/chrome"),
    ):
        hits = sorted(glob.glob(pat))
        if hits and os.access(hits[0], os.X_OK):
            return hits[0]
    return ""


def _sample_fleet(now=NOW, stale=False, extra_props=False):
    asof = (now - 1200) if stale else (now - 20)
    groups = [
        ["svc_Directory", "g", None, {"down": 1, "warn": 0, "up": 2}],
        ["svc_Messaging", "g", None, {"down": 0, "warn": 1, "up": 2}],
        ["svc_Database", "g", None, {"down": 0, "warn": 0, "up": 3}],
        ["svc_Backup", "g", None, {"down": 0, "warn": 0, "up": 2}],
        ["loc_SITEA", "g", None, {"down": 1, "warn": 1, "up": 5}],
        ["loc_SITEB", "g", None, {"down": 0, "warn": 0, "up": 3}],
        ["os_Linux", "g", None, {"down": 1, "warn": 0, "up": 4}],
        [GUID_GRP, "g", None, {"down": 0, "warn": 0, "up": 2}],
        ["net_Switches", "g", None, {"down": 0, "warn": 0, "up": 1}],
    ]
    rows = [
        [0, "SITEA-DC01", "192.0.2.10", "d", None, 100, now - 600, True, "Unreachable", "", 0, -1, "c", "n:1", [], asof, "ICMP timeout", 0, "down", now + 60],
        [0, "SITEA-DC02", "192.0.2.11", "u", 4, 0, now - 7200, True, "Up", "", 0, -1, "", "n:2", [], asof, "Up", 0, "up", now + 60],
        [0, "SITEB-DC01", "192.0.2.21", "u", 9, 0, now - 7200, True, "Up", "", 0, -1, "", "n:3", [], asof, "Up", 0, "up", now + 60],
        [1, "SITEA-EX01", "192.0.2.12", "w", 180, 20, now - 300, True, "Packet loss 20%", "", 0, -1, "", "n:4", [], asof, "20% loss", 0, "warn", now + 60],
        [1, "SITEA-EX02", "192.0.2.13", "u", 6, 0, now - 7200, True, "Up", "", 0, -1, "", "n:5", [], asof, "Up", 0, "up", now + 60],
        [1, "SITEB-EX01", "192.0.2.22", "u", 7, 0, now - 7200, True, "Up", "", 0, -1, "", "n:6", [], asof, "Up", 0, "up", now + 60],
        [2, "SITEA-DB01", "192.0.2.14", "u", 3, 0, now - 7200, True, "Up", "", 0, -1, "", "n:7", [], asof, "Up", 0, "up", now + 60],
        [2, "SITEB-DB01", "192.0.2.23", "u", 8, 0, now - 7200, True, "Up", "", 0, -1, "", "n:8", [], asof, "Up", 0, "up", now + 60],
        [2, "ORPHAN-DB02", "192.0.2.31", "u", 5, 0, now - 7200, True, "Up", "", 0, -1, "", "n:9", [], asof, "Up", 0, "up", now + 60],
        [3, "SITEA-BK01", "192.0.2.15", "u", 4, 0, now - 7200, True, "Up", "", 0, -1, "", "n:10", [], asof, "Up", 0, "up", now + 60],
        [3, "SITEA-BK02", "192.0.2.16", "u", 4, 0, now - 7200, True, "Up", "", 0, -1, "", "n:11", [], asof, "Up", 0, "up", now + 60],
        [6, "UNMAPPED-SRV01", "192.0.2.41", "u", 5, 0, now - 7200, True, "Up", "", 0, -1, "", "n:12", [], asof, "Up", 0, "up", now + 60],
        [8, "NET-SW01", "192.0.2.51", "u", 2, 0, now - 7200, True, "Up", "", 0, -1, "", "n:13", [], asof, "Up", 1, "up", now + 60],
    ]
    gnames = [g[0] for g in groups]
    gi = {nm: idx for idx, nm in enumerate(gnames)}
    raw_map = {
        "n:1": ["svc_Directory", "loc_SITEA", "os_Linux", GUID_GRP],
        "n:2": ["svc_Directory", "loc_SITEA", "os_Linux"],
        "n:3": ["svc_Directory", "loc_SITEB", "os_Linux"],
        "n:4": ["svc_Messaging", "loc_SITEA"],
        "n:5": ["svc_Messaging", "loc_SITEA"],
        "n:6": ["svc_Messaging", "loc_SITEB"],
        "n:7": ["svc_Database", "loc_SITEA", "os_Linux"],
        "n:8": ["svc_Database", "loc_SITEB", "os_Linux"],
        "n:9": ["svc_Database"],
        "n:10": ["svc_Backup", "loc_SITEA"],
        "n:11": ["svc_Backup", "loc_SITEA"],
        "n:12": ["os_Linux", GUID_GRP],
        "n:13": [GUID_GRP, "loc_SITEA", "net_Switches"],
    }
    by_node = {k: [gi[nm] for nm in v] for k, v in raw_map.items()}
    fleet = {
        "v": 2,
        "boot": 1,
        "seq": 2,
        "now": now,
        "zone": "UTC",
        "enclave": "SITEA",
        "title": "ANCC",
        "seconds": 60,
        "group_by": "groups",
        "groups": groups,
        "hosts": ["esx01.corp.example.mil"],
        "models": ["PowerEdge R750", "Catalyst 9300"],
        "vcs": [],
        "vmw": {},
        "nodes": rows,
        "cmp": {},
        "incomplete": [] if not stale else ["SolarWinds age 20m"],
        "notes": [],
        "feed": {"ok": not stale, "asof": asof, "state": "ok", "why": "20m old" if stale else "", "name": "SolarWinds"},
        "all_groups": {"names": gnames, "by_node": by_node},
    }
    if extra_props:
        fleet["node_props"] = {
            "n:1": {"service": "CoreAuth", "site": "SITEA"},
            "n:4": {"service": "Mail", "site": "SITEB"},
            "n:12": {"service": "", "site": ""},
        }
    return fleet


class _SampleSwisReader:
    """Fake wall_fleet.Reader backed by _sample_fleet groups and nodes for HTTP + Chromium E2E tests."""

    def __init__(self, age_s=20, state="ok", empty=False):
        self.age_s = age_s
        self.state = state
        self.empty = empty
        self.viewed_count = 0

    def viewed(self):
        self.viewed_count += 1

    def snapshot(self):
        now = time.time()
        at = now - self.age_s
        sync = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at - 10))
        if self.empty or self.state != "ok":
            return {"state": self.state, "why": "offline" if self.state != "ok" else "", "at": at if self.state == "ok" else None,
                    "tried": now, "fail_since": None, "next_try": now + 60, "nodes": [], "cut": False, "notes": [],
                    "groups": {"list": [], "members": {}}, "groups_at": at, "groups_why": "", "reads": 1}
        fleet = _sample_fleet(now=now, stale=self.age_s >= 600)
        nodes = []
        status_map = {"d": 2, "w": 3, "u": 1, "m": 9}
        desc_map = {
            "d": "Node status is Down.",
            "w": "Node status is Warning.",
            "u": "Node status is Up.",
            "m": "Node is Unmanaged.",
        }
        for idx, r in enumerate(fleet["nodes"], start=1):
            nid = 3000 + idx
            model = fleet["models"][r[17]] if r[17] < len(fleet["models"]) else "PowerEdge R750"
            vendor = "Cisco" if "Catalyst" in model else "Dell Inc."
            st_code = status_map.get(r[3], 1)
            nodes.append({
                "NodeID": nid,
                "Caption": r[1],
                "DNS": str(r[1]).lower() + ".corp.example.mil",
                "IPAddress": r[2],
                "Status": st_code,
                "StatusDescription": desc_map.get(r[3], "Node status is Up."),
                "Vendor": vendor,
                "MachineType": model,
                "ResponseTime": r[4] if r[4] is not None else -1,
                "PercentLoss": r[5] or 0,
                "UnManaged": r[3] == "m",
                "LastSync": sync,
                "_read_at": at,
            })
        gnames = fleet["all_groups"]["names"]
        by_node_idx = fleet["all_groups"]["by_node"]
        glist = [[100 + gi, nm, 1] for gi, nm in enumerate(gnames)]
        members = {}
        for idx, r in enumerate(fleet["nodes"], start=1):
            nid_str = str(3000 + idx)
            cids = [100 + gi for gi in by_node_idx.get(r[13], [])]
            if cids:
                members[nid_str] = cids
        return {
            "state": "ok",
            "why": "",
            "at": at,
            "tried": at,
            "fail_since": None,
            "next_try": at + 60,
            "nodes": nodes,
            "cut": False,
            "notes": [],
            "groups": {"list": glist, "members": members, "cut": False},
            "groups_at": at,
            "groups_why": "",
            "reads": 1,
        }


class Ancc147UnitTests(unittest.TestCase):
    def test_source_rules_and_priority_defaults(self):
        fleet = _sample_fleet()
        opts = {
            "service_from": "group:svc_*",
            "site_from": "group:loc_*",
            "service_priority": {"Directory": 1, "svc_Messaging": 2},
            "tile_shape": "hex",
        }
        board = wm.build_services_board(fleet, opts, NOW, enclave="SITEA", title="ANCC", zone="UTC")
        self.assertEqual(board["tile_shape"], "hex")
        self.assertEqual(board["warnings"], [])

        svc_names = [s["name"] for s in board["services"]]
        self.assertIn("Directory", svc_names)
        self.assertIn("Messaging", svc_names)
        self.assertIn("Database", svc_names)
        self.assertIn("Service Unknown", svc_names)
        self.assertFalse(any("os_" in n.lower() for n in svc_names))
        self.assertFalse(any("maps-" in n.lower() for n in svc_names))

        # Worst-first sort: Directory (1 down) -> Messaging (1 warn) -> healthy -> Service Unknown
        self.assertEqual(svc_names[0], "Directory")
        self.assertEqual(svc_names[1], "Messaging")
        self.assertEqual(svc_names[-1], "Service Unknown")

        # Network equipment collapsed bucket captures net_Switches switch not in svc_*
        self.assertEqual(board["network"]["counts"]["total"], 1)
        self.assertEqual(board["network"]["nodes"][0]["name"], "NET-SW01")

        # Priority assignment (unset -> 3; Service Unknown -> 0)
        by_name = {s["name"]: s for s in board["services"]}
        self.assertEqual(by_name["Directory"]["pri"], 1)
        self.assertEqual(by_name["Messaging"]["pri"], 2)
        self.assertEqual(by_name["Database"]["pri"], 3)
        self.assertEqual(by_name["Service Unknown"]["pri"], 0)

        # Lights matrix mode: ONLY svc_* services and loc_* sites (no Service Unknown, no networking, no org groups)
        res = {"feeds": {"sw:fleet": {"ok": True, "asof": NOW - 20}}, "conds": [], "areas": [], "sites": []}
        lg = wm.build_lights_grid(res, fleet, None, opts, NOW)
        self.assertEqual(lg["mode"], "matrix")
        self.assertEqual([s["code"] for s in lg["sites"]], ["SITEA", "SITEB", "??"])
        self.assertEqual([r["name"] for r in lg["services"]], ["Directory", "Messaging", "Backup", "Database"])
        self.assertNotIn("Service Unknown", [r["name"] for r in lg["services"]])
        self.assertNotIn("Switches", [r["name"] for r in lg["services"]])

    def test_item1_3_lights_excludes_org_and_network_groups(self):
        fleet = _sample_fleet()
        # Add a SolarWinds organisation group with its own node
        fleet["groups"].append(["Org_Finance", "g", None, {"down": 0, "warn": 0, "up": 1}])
        fleet["all_groups"]["names"].append("Org_Finance")
        org_idx = len(fleet["all_groups"]["names"]) - 1
        fleet["nodes"].append([org_idx, "FIN-ORG01", "192.0.2.77", "u", 3, 0, NOW - 3600, True, "Up", "", 0, -1, "", "n:99", [], NOW - 20, "Up", 0, "up", NOW + 60])
        fleet["all_groups"]["by_node"]["n:99"] = [org_idx, fleet["all_groups"]["names"].index("loc_SITEA")]
        res = {"feeds": {"sw:fleet": {"ok": True, "asof": NOW - 20}}, "conds": [], "areas": [], "sites": []}
        lg = wm.build_lights_grid(res, fleet, None, {"service_from": "group:svc_*", "site_from": "group:loc_*"}, NOW)
        svc_names = [r["name"] for r in lg["services"]]
        self.assertEqual(sorted(svc_names), ["Backup", "Database", "Directory", "Messaging"])
        self.assertNotIn("Org_Finance", svc_names)
        self.assertNotIn("Service Unknown", svc_names)
        # Ensure NET-SW01 and FIN-ORG01 are not in any Lights cell
        all_cell_nodes = [
            nd["name"]
            for r in lg["services"]
            for c in r["cells"].values() if c
            for nd in c["nodes"]
        ]
        self.assertNotIn("NET-SW01", all_cell_nodes)
        self.assertNotIn("FIN-ORG01", all_cell_nodes)

    def test_item4_npm_interfaces_not_read_is_not_critical(self):
        import wall_health as wh
        swis_snap = {
            "nodes": [
                {"id": 1, "name": "SITEA-RTR01", "ip": "192.0.2.1", "status_code": 1, "status_text": "Up",
                 "unmanaged": False, "last_sync": NOW - 15, "resp": 5, "loss": 0, "location": "SITEA"},
            ],
            "connections": [],
            "volumes": [],
            "volumes_read": False,
            "interfaces": [],
            "interfaces_read": False,
            "groups": {},
            "not_read": {
                "interfaces": "Orion.NPM.Interfaces not read: SolarWinds could not run this query (HTTP 400)",
                "volumes": "Orion.Volumes not read: HTTP 400",
            },
            "cut": False,
        }
        swis_meta = {"state": "ok", "asof": NOW - 15, "why": ""}
        ad_run = {"read_at": NOW - 60, "dcs": [{"dc": "SITEA-DC01", "site": "SITEA", "read": True, "repl_read": True, "status": "ok"}], "links": []}
        ad_meta = {"state": "ok", "asof": NOW - 60, "why": ""}
        tracker = wh.HealthTracker()
        hm = wh.build_health_model(swis_snap, swis_meta, ad_run, ad_meta, wh.health_opts({}), tracker, NOW)
        self.assertEqual(hm["counts"]["crit"], 0)
        self.assertEqual(hm["counts"]["warn"], 0)
        self.assertEqual(hm["state"], "ok")
        by_id = {f["id"]: f for f in hm["feeds"]}
        self.assertTrue(by_id["interfaces"].get("optional"))
        self.assertEqual(by_id["interfaces"]["fresh"], "not_read")
        self.assertIn("HTTP 400", by_id["interfaces"]["why"])
        # Also verify extend_wall does not add a critical condition for unread optional interfaces
        wall_res = {"feeds": {}, "areas": [], "conds": []}
        wh.extend_wall(wall_res, hm)
        self.assertEqual([c for c in wall_res["conds"] if c.get("sev") == "crit"], [])

    def test_item6_esxi_expand_button_nowrap_css(self):
        css_path = os.path.join(FILES, "static", "esxi-page.css")
        with open(css_path, encoding="utf-8") as fh:
            css = fh.read()
        self.assertIn(".btn.nap-x{", css)
        self.assertIn("white-space:nowrap", css)
        self.assertIn("min-width:78px", css)
        self.assertIn(".ex-subtbl-wrap", css)

    def test_property_rules_and_coded_errors(self):
        fleet = _sample_fleet(extra_props=True)
        opts = {"service_from": "property:ServiceTier", "site_from": "property:SiteCode"}
        board = wm.build_services_board(fleet, opts, NOW)
        names = [s["name"] for s in board["services"]]
        self.assertIn("CoreAuth", names)
        self.assertIn("Mail", names)
        self.assertIn("Service Unknown", names)

        # Invalid source rule -> SA-ANCC-03 warning + safe fallback
        bad_src = wm.build_services_board(_sample_fleet(), {"service_from": "bogus:rule"}, NOW)
        codes = [w["code"] for w in bad_src["warnings"]]
        self.assertIn("SA-ANCC-03", codes)
        self.assertTrue(any("docs/SITE_PORTAL.md#sa-ancc-03" in w["doc"] for w in bad_src["warnings"]))

        # Invalid service priority -> SA-ANCC-04 warning
        bad_pri = wm.build_services_board(_sample_fleet(), {"service_priority": {"Directory": 9}}, NOW)
        self.assertIn("SA-ANCC-04", [w["code"] for w in bad_pri["warnings"]])

    def test_stale_suppresses_green(self):
        fleet = _sample_fleet(stale=True)
        res = {"feeds": {"sw:fleet": {"ok": False, "asof": NOW - 1200}}, "conds": [], "areas": [], "sites": []}
        lg = wm.build_lights_grid(res, fleet, None, {}, NOW)
        self.assertTrue(lg["feed"]["stale"])
        self.assertEqual(lg["stats"]["up"], 0)
        for row in lg["services"]:
            for cell in row["cells"].values():
                if cell is not None:
                    self.assertNotEqual(cell["status"], "up")

    def test_vm_exclude_ignores_esxi_and_vcenter_keeps_guests(self):
        import wall_fleet as wf

        sync = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - 30))
        snap = {
            "state": "ok",
            "why": "",
            "at": NOW - 20,
            "nodes": [
                {
                    "NodeID": 101,
                    "Caption": "SITEA-ESX01.corp.example.mil",
                    "DNS": "sitea-esx01.corp.example.mil",
                    "IPAddress": "192.0.2.101",
                    "Status": 1,
                    "StatusDescription": "Node status is Up.",
                    "Vendor": "VMware Inc.",
                    "MachineType": "VMware ESXi 8.0",
                    "ResponseTime": 3,
                    "PercentLoss": 0,
                    "UnManaged": False,
                    "LastSync": sync,
                    "_read_at": NOW - 20,
                },
                {
                    "NodeID": 102,
                    "Caption": "SITEA-VCSA01.corp.example.mil",
                    "DNS": "sitea-vcsa01.corp.example.mil",
                    "IPAddress": "192.0.2.102",
                    "Status": 1,
                    "StatusDescription": "Node status is Up.",
                    "Vendor": "VMware Inc.",
                    "MachineType": "VMware vCenter Server Appliance",
                    "ResponseTime": 4,
                    "PercentLoss": 0,
                    "UnManaged": False,
                    "LastSync": sync,
                    "_read_at": NOW - 20,
                },
                {
                    "NodeID": 103,
                    "Caption": "SITEA-MGMT01",
                    "DNS": "sitea-vcenter02.corp.example.mil",
                    "IPAddress": "192.0.2.103",
                    "Status": 1,
                    "StatusDescription": "Node status is Up.",
                    "Vendor": "VMware, Inc.",
                    "MachineType": "Linux",
                    "ResponseTime": 4,
                    "PercentLoss": 0,
                    "UnManaged": False,
                    "LastSync": sync,
                    "_read_at": NOW - 20,
                },
                {
                    "NodeID": 104,
                    "Caption": "SITEA-APP01",
                    "DNS": "sitea-app01.corp.example.mil",
                    "IPAddress": "192.0.2.104",
                    "Status": 1,
                    "StatusDescription": "Node status is Up.",
                    "Vendor": "VMware, Inc.",
                    "MachineType": "VMware Virtual Platform",
                    "ResponseTime": 5,
                    "PercentLoss": 0,
                    "UnManaged": False,
                    "LastSync": sync,
                    "_read_at": NOW - 20,
                },
            ],
            "cut": False,
            "notes": [],
            "groups": {"list": [], "members": {}, "cut": False},
            "groups_at": NOW - 20,
            "groups_why": "",
        }
        view = {
            "sources": {
                "vc01.corp.example.mil": {
                    "kind": "vcenter",
                    "name": "vc01.corp.example.mil",
                    "state": "ok",
                    "at": NOW - 15,
                    "snap": {
                        "vms": [
                            {
                                "name": "SITEA-OTHER01",
                                "guest": "sitea-other01.corp.example.mil",
                                "ip": ["192.0.2.200"],
                                "power": "poweredOn",
                                "host": "sitea-esx01.corp.example.mil",
                            }
                        ]
                    },
                }
            }
        }
        opts, bad = wf.opts_of({})
        self.assertEqual(bad, [])
        self.assertEqual(opts["vm_exclude"], ["*ESX*", "*ESXi*", "*vCenter*", "*VCSA*", "*vSphere*", "*Photon*", "*vCenter Server*"])
        fm = wf.model(snap, view, opts, NOW)
        self.assertTrue(fm["cmp"]["vc_read"])
        self.assertEqual(fm["cmp"]["not_in_vc"], 1)
        self.assertEqual(fm["cmp"]["not_in_vc_names"], ["SITEA-APP01"])
        flagged = [r[1] for r in fm["nodes"] if "n" in r[12]]
        self.assertEqual(flagged, ["SITEA-APP01"])
        self.assertIn("*ESX*", fm["cmp"]["vm_exclude"])

    def test_vcenter_and_esxi_not_drawn_or_counted_as_vm_tiles(self):
        import wall_fleet as wf

        sync = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - 30))
        snap = {
            "state": "ok",
            "why": "",
            "at": NOW - 20,
            "nodes": [
                {
                    "NodeID": 201,
                    "Caption": "SITEA-ESX01.corp.example.mil",
                    "DNS": "sitea-esx01.corp.example.mil",
                    "IPAddress": "192.0.2.201",
                    "Status": 1,
                    "StatusDescription": "Node status is Up.",
                    "Vendor": "VMware Inc.",
                    "MachineType": "VMware ESXi 8.0",
                    "ResponseTime": 2,
                    "PercentLoss": 0,
                    "UnManaged": False,
                    "LastSync": sync,
                    "_read_at": NOW - 20,
                },
                {
                    "NodeID": 202,
                    "Caption": "SITEA-VCSA01.corp.example.mil",
                    "DNS": "sitea-vcsa01.corp.example.mil",
                    "IPAddress": "192.0.2.202",
                    "Status": 2,
                    "StatusDescription": "Node status is Down.",
                    "Vendor": "VMware Inc.",
                    "MachineType": "VMware vCenter Server Appliance",
                    "ResponseTime": -1,
                    "PercentLoss": 100,
                    "UnManaged": False,
                    "LastSync": sync,
                    "_read_at": NOW - 20,
                },
                {
                    "NodeID": 203,
                    "Caption": "SITEA-GUEST01.corp.example.mil",
                    "DNS": "sitea-guest01.corp.example.mil",
                    "IPAddress": "192.0.2.203",
                    "Status": 1,
                    "StatusDescription": "Node status is Up.",
                    "Vendor": "VMware, Inc.",
                    "MachineType": "VMware Virtual Platform",
                    "ResponseTime": 4,
                    "PercentLoss": 0,
                    "UnManaged": False,
                    "LastSync": sync,
                    "_read_at": NOW - 20,
                },
                {
                    "NodeID": 204,
                    "Caption": "SITEA-APP02",
                    "DNS": "sitea-app02.corp.example.mil",
                    "IPAddress": "192.0.2.204",
                    "Status": 1,
                    "StatusDescription": "Node status is Up.",
                    "Vendor": "VMware, Inc.",
                    "MachineType": "VMware Virtual Platform",
                    "ResponseTime": 5,
                    "PercentLoss": 0,
                    "UnManaged": False,
                    "LastSync": sync,
                    "_read_at": NOW - 20,
                },
            ],
            "cut": False,
            "notes": [],
            "groups": {
                "list": [
                    [10, "svc_Core", 1],
                    [20, "loc_SITEA", 1],
                ],
                "members": {
                    "201": [10, 20],
                    "202": [10, 20],
                    "203": [10, 20],
                    "204": [10, 20],
                },
                "cut": False,
            },
            "groups_at": NOW - 20,
            "groups_why": "",
        }
        view = {
            "sources": {
                "vc01.corp.example.mil": {
                    "kind": "vcenter",
                    "name": "vc01.corp.example.mil",
                    "state": "ok",
                    "at": NOW - 15,
                    "snap": {
                        "vms": [
                            {
                                "id": "vm-vcsa",
                                "name": "SITEA-VCSA01.corp.example.mil",
                                "guest": "sitea-vcsa01.corp.example.mil",
                                "ip": ["192.0.2.202"],
                                "power": "poweredOff",
                                "template": False,
                                "host": "sitea-esx01.corp.example.mil",
                            },
                            {
                                "id": "vm-vcsa-unmon",
                                "name": "SITEA-VCENTER02.corp.example.mil",
                                "guest": "sitea-vcenter02.corp.example.mil",
                                "ip": ["192.0.2.209"],
                                "power": "poweredOn",
                                "heartbeat": "green",
                                "template": False,
                                "host": "sitea-esx01.corp.example.mil",
                            },
                            {
                                "id": "vm-guest01",
                                "name": "SITEA-GUEST01.corp.example.mil",
                                "guest": "sitea-guest01.corp.example.mil",
                                "ip": ["192.0.2.203"],
                                "power": "poweredOn",
                                "heartbeat": "green",
                                "template": False,
                                "host": "sitea-esx01.corp.example.mil",
                            },
                            {
                                "id": "vm-only01",
                                "name": "SITEA-VCONLY01",
                                "guest": "sitea-vconly01.corp.example.mil",
                                "ip": ["192.0.2.210"],
                                "power": "poweredOn",
                                "heartbeat": "green",
                                "template": False,
                                "host": "sitea-esx01.corp.example.mil",
                            },
                        ]
                    },
                }
            }
        }
        opts, bad = wf.opts_of({})
        self.assertEqual(bad, [])
        fm = wf.model(snap, view, opts, NOW)
        by_name = {r[1]: r for r in fm["nodes"]}

        # Only normal VMware guests are counted in VM comparison metrics
        self.assertEqual(fm["cmp"]["matched"], 1)
        self.assertEqual(fm["cmp"]["not_in_vc"], 1)
        self.assertEqual(fm["cmp"]["not_in_vc_names"], ["SITEA-APP02"])
        self.assertEqual(fm["cmp"]["vc_only"], 1)
        self.assertEqual(fm["cmp"]["ambiguous"], 0)

        # Unmonitored vCenter appliance is never emitted as a grey "vCenter only" VM tile
        vc_only_names = [r[1] for r in fm["nodes"] if "v" in r[12]]
        self.assertEqual(vc_only_names, ["SITEA-VCONLY01"])

        # ESXi host: not matched as VM, keeps own model label and SolarWinds up verdict
        esx = by_name["SITEA-ESX01.corp.example.mil"]
        self.assertEqual(esx[9], "")
        self.assertEqual(esx[12], "")
        self.assertEqual(esx[18], "up")
        self.assertIn("ESXi", fm["models"][esx[17]])

        # vCenter node: not matched as VM, NOT overridden to grey powered-off ("p"/"off"), stays down with own model label
        vcsa = by_name["SITEA-VCSA01.corp.example.mil"]
        self.assertEqual(vcsa[9], "")
        self.assertEqual(vcsa[12], "")
        self.assertEqual(vcsa[3], wf.DOWN)
        self.assertEqual(vcsa[18], "down")
        self.assertIn("vCenter", fm["models"][vcsa[17]])

        # Normal VMware guest: still matched as a VM tile
        guest = by_name["SITEA-GUEST01.corp.example.mil"]
        self.assertEqual(guest[9], "1")
        self.assertEqual(guest[18], "up")

        # Services board (feeds wall-services.js tiles): ESXi & vCenter have vm="" (no VM glyph), guest keeps vm text
        board = wm.build_services_board(fm, {"service_from": "group:svc_*", "site_from": "group:loc_*"}, NOW)
        svc_nodes = {n["name"]: n for s in board["services"] for n in s["nodes"]}
        self.assertEqual(svc_nodes["SITEA-ESX01.corp.example.mil"]["vm"], "")
        self.assertEqual(svc_nodes["SITEA-ESX01.corp.example.mil"]["status"], "up")
        self.assertIn("ESXi", svc_nodes["SITEA-ESX01.corp.example.mil"]["model"])
        self.assertEqual(svc_nodes["SITEA-VCSA01.corp.example.mil"]["vm"], "")
        self.assertEqual(svc_nodes["SITEA-VCSA01.corp.example.mil"]["status"], "down")
        self.assertIn("vCenter", svc_nodes["SITEA-VCSA01.corp.example.mil"]["model"])
        self.assertTrue(svc_nodes["SITEA-GUEST01.corp.example.mil"]["vm"])
        self.assertEqual(svc_nodes["SITEA-GUEST01.corp.example.mil"]["status"], "up")

    def test_codex1_lights_expired_membership_not_green(self):
        import wall_fleet as wf
        snap = _SampleSwisReader(age_s=20).snapshot()
        snap["groups_at"] = NOW - 4800  # membership expired (> 900s + 120s) while node polls are fresh
        opts = wf.opts_of({})[0]
        fm = wf.model(snap, None, opts, NOW)
        lg = wm.build_lights_grid({}, fm, None, {}, NOW)
        self.assertTrue(lg["feed"]["stale"])
        self.assertTrue(lg["feed"]["mem_stale"])
        self.assertEqual(lg["stats"]["up"], 0)
        for row in lg["services"]:
            for cell in row["cells"].values():
                if cell is not None:
                    self.assertNotEqual(cell["status"], "up")

        # Also check node-level freshness: an expired individual node deadline is marked stale, never green
        snap_ok = _SampleSwisReader(age_s=20).snapshot()
        fm_ok = wf.model(snap_ok, None, opts, NOW)
        for idx, r in enumerate(fm_ok["nodes"]):
            if r[1] == "SITEA-DB01":
                r[19] = NOW - 5
                break
        cl = wm.classify_fleet_nodes(fm_ok, {}, NOW)
        db01 = next(n for n in cl["nodes"] if n["name"] == "SITEA-DB01")
        self.assertEqual(db01["status"], "stale")

    def test_codex2_blank_service_and_site_property_matches_nothing(self):
        import wall_fleet as wf
        snap = _SampleSwisReader(age_s=20).snapshot()
        opts_wf = wf.opts_of({"group_by": "custom:Service", "service_from": "property:Service", "site_from": "property:Site"})[0]
        fm = wf.model(snap, None, opts_wf, NOW)
        opts_wm = {"service_from": "property:Service", "site_from": "property:Site"}
        board = wm.build_services_board(fm, opts_wm, NOW)
        svc_names = [s["name"] for s in board["services"]]
        self.assertEqual(svc_names, ["Service Unknown"], svc_names)
        self.assertNotIn("loc_SITEA", svc_names)
        self.assertNotIn("svc_Directory", svc_names)
        self.assertTrue(all(n["site"] == "??" for n in board["services"][0]["nodes"]))
        lg = wm.build_lights_grid({}, fm, None, opts_wm, NOW)
        self.assertEqual(lg["services"], [])

        # Partial custom properties: blank node must still match NO service and NO site (not loc_SITEA)
        fleet_partial = _sample_fleet(extra_props=True)
        fleet_partial["group_by"] = "custom:ServiceTier"
        board2 = wm.build_services_board(fleet_partial, {"service_from": "property:ServiceTier", "site_from": "property:SiteCode"}, NOW)
        names2 = [s["name"] for s in board2["services"]]
        self.assertNotIn("loc_SITEA", names2)
        self.assertNotIn("os_Linux", names2)
        unk_nodes = {n["name"]: n for s in board2["services"] if s["id"] == "unknown" for n in s["nodes"]}
        self.assertIn("UNMAPPED-SRV01", unk_nodes)
        self.assertEqual(unk_nodes["UNMAPPED-SRV01"]["site"], "??")

    def test_codex3_warning_freshness_rule(self):
        import wall_fleet as wf
        opts = wf.opts_of({})[0]
        # 1. Fresh Warning with valid LastSync and StatusDescription reaches Lights as warn
        snap = _SampleSwisReader(age_s=20).snapshot()
        fm = wf.model(snap, None, opts, NOW)
        lg = wm.build_lights_grid({}, fm, None, {}, NOW)
        self.assertEqual(lg["stats"]["warn"], 1)
        msg_row = next(r for r in lg["services"] if r["name"] == "Messaging")
        self.assertEqual(msg_row["cells"]["SITEA"]["status"], "warn")

        # 2. Stale LastSync on the Warning node -> must be stale, NOT warn
        snap_old_poll = _SampleSwisReader(age_s=20).snapshot()
        for r in snap_old_poll["nodes"]:
            if r["Caption"] == "SITEA-EX01":
                r["LastSync"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - 3600))
        fm_old = wf.model(snap_old_poll, None, opts, NOW)
        lg_old = wm.build_lights_grid({}, fm_old, None, {}, NOW)
        self.assertEqual(lg_old["stats"]["warn"], 0)
        msg_old = next(r for r in lg_old["services"] if r["name"] == "Messaging")
        self.assertEqual(msg_old["cells"]["SITEA"]["status"], "stale")

        # 3. Contradictory StatusDescription ("Node status is Up.") with Status=3 -> unk/stale, NOT warn
        snap_bad_desc = _SampleSwisReader(age_s=20).snapshot()
        for r in snap_bad_desc["nodes"]:
            if r["Caption"] == "SITEA-EX01":
                r["StatusDescription"] = "Node status is Up."
        fm_bad = wf.model(snap_bad_desc, None, opts, NOW)
        lg_bad = wm.build_lights_grid({}, fm_bad, None, {}, NOW)
        self.assertEqual(lg_bad["stats"]["warn"], 0)

    def test_codex4_ops_prefix_filter_never_hides_outage(self):
        if not shutil.which("node"):
            self.skipTest("no node")
        import wall_fleet as wf
        snap = {
            "state": "ok", "why": "", "at": NOW - 15,
            "nodes": [
                {"NodeID": 1, "Caption": "SITEA-EX01", "DNS": "sitea-ex01.corp.example.mil", "IPAddress": "192.0.2.10",
                 "Status": 1, "StatusDescription": "Node status is Up.", "Vendor": "Dell Inc.", "MachineType": "PowerEdge",
                 "ResponseTime": 4, "PercentLoss": 0, "UnManaged": False,
                 "LastSync": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - 20)), "_read_at": NOW - 15},
                {"NodeID": 2, "Caption": "SITEA-DB01", "DNS": "sitea-db01.corp.example.mil", "IPAddress": "192.0.2.20",
                 "Status": 2, "StatusDescription": "Node status is Down.", "Vendor": "Dell Inc.", "MachineType": "PowerEdge",
                 "ResponseTime": -1, "PercentLoss": 100, "UnManaged": False,
                 "LastSync": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - 20)), "_read_at": NOW - 15},
            ],
            "cut": False, "notes": [],
            "groups": {"list": [[10, "svc_Mail", 1], [11, "Database", 2], [12, "loc_SITEA", 2], [13, "os_Linux", 2]],
                       "members": {"1": [10, 12, 13], "2": [11, 12, 13]}, "cut": False},
            "groups_at": NOW - 15, "groups_why": "",
        }
        for configured_groups in (["svc_Mail", "Database"], []):
            opts = wf.opts_of({"groups": configured_groups})[0]
            fm = wf.model(snap, None, opts, NOW)
            js_test = r"""
            const fs = require("fs"), vm = require("vm"), assert = require("assert");
            const [dir, input] = process.argv.slice(1);
            const data = Object.assign(JSON.parse(input), {boot: 1, seq: 1});
            let clock = data.now * 1000;
            function el(tag, cls, children, attrs) {
              return {tag, cls, attrs, children: (children || []).filter(x => x != null),
                get firstChild() { return this.children[0]; }, get lastChild() { return this.children.at(-1); },
                appendChild(x) { this.children.push(x); }, removeChild() { this.children.shift(); },
                classList: {add(){}, remove(){}, toggle(){}}, addEventListener(){}};
            }
            const api = {S: {area: "monitor"}, h: el, add(e, kids) { (Array.isArray(kids) ? kids : [kids]).forEach(c => c && e.appendChild(c)); return e; }, NOW: () => clock, W: () => ({}), feed: () => null, unreach: () => false,
              dur: String, styleName: () => "", zoneName: () => "UTC", hm: String, hms: String, ago: String, word: (s, w) => w,
              nowList: () => [], src: "/api/wall"};
            const env = {window: {}, document: {getElementById: () => null}, location: {origin: "https://portal.example.mil"},
              performance: {now: () => clock}, assert, api, data, el, setInterval(){}, setTimeout, clearTimeout, requestAnimationFrame(){}};
            vm.createContext(env);
            const code = fs.readFileSync(dir + "/wall-fleet.js", "utf8");
            vm.runInContext(code.replace(/\}\)\(\);\s*$/, () => "A = api; F = adapt(data); P = {svc: el(), ctxBar: el(), ov: el()}; services(); window._svc = P.svc;\n})();"), env);
            const txt = JSON.stringify(env.window._svc);
            assert(txt.includes("Database"), "Database outage missing: " + txt);
            assert(txt.includes("Mail"), "svc_Mail missing: " + txt);
            assert(txt.includes("1 down"), "1 down missing: " + txt);
            """
            res = subprocess.run(["node", "-e", js_test, os.path.join(FILES, "static"), json.dumps(fm)],
                                 capture_output=True, text=True, timeout=20)
            self.assertEqual(res.returncode, 0, f"configured={configured_groups}: {res.stderr}")

    def test_fix_a_cockpit_missing_kind_renders_generic_group(self):
        if not shutil.which("node"):
            self.skipTest("no node")
        js_test = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const dir = process.argv[1];
        function el(tag, cls, children, attrs) {
          return {tag, cls, attrs: attrs || {}, children: (children || []).filter(x => x != null),
            style: {}, classList: {add(){}, remove(){}, toggle(){}, contains(){ return false; }},
            appendChild(x) { this.children.push(x); }, removeChild() {},
            setAttribute(k, v) { this.attrs[k] = v; }, getAttribute(k) { return this.attrs[k] || null; },
            addEventListener(){}, querySelector(){ return null; }, querySelectorAll(){ return []; }};
        }
        const root = el("div", "", [], {"data-src": "/api/wall", "data-test": "1", "data-view": "cockpit"});
        const env = {
          window: {location: {search: "?view=cockpit&freeze=1", origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=cockpit&freeze=1"},
                   scrollY: 0, scrollTo(){}, innerWidth: 1280, innerHeight: 800, addEventListener(){}, requestAnimationFrame(){}},
          document: {documentElement: el("html"), body: el("body"), getElementById: (id) => id === "wall" ? root : null,
                     createElement: (t) => el(t), createElementNS: (ns, t) => el(t), createTextNode: (t) => t,
                     querySelector: () => null, querySelectorAll: () => [], addEventListener(){}},
          location: {search: "?view=cockpit&freeze=1", origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=cockpit&freeze=1", replace(){}},
          URLSearchParams, Intl, localStorage: {getItem: () => null, setItem(){}},
          matchMedia: () => ({matches: false}),
          fetch: () => new Promise(() => {}), setInterval(){}, setTimeout(){}, clearTimeout(){},
          performance: {now: () => 0}, assert
        };
        env.globalThis = env;
        env.window.document = env.document;
        vm.createContext(env);
        vm.runInContext(fs.readFileSync(dir + "/wall-cards.js", "utf8"), env);
        const code = fs.readFileSync(dir + "/wall-page.js", "utf8");
        const hook = `
          W = adapt({
            now: 1764500000, seconds: 60, late: 180, stale: 600, zone: "UTC",
            kinds: {host: {label: "Host not responding", area: "vmware", sev: "crit", grp: "hostvc"}},
            areas: [{id: "network", name: "Network", short: "Net", on: true, built: true, feeds: ["sw:health"], complete: true, not_on_wall: ""}],
            feeds: {"sw:health": {name: "SolarWinds SWIS", state: "ok", asof: 1764499980}},
            conds: [
              {id: "net:down:1", kind: "net_down", area: "network", sev: "crit", t: "SITEA-SW01: Node unreachable", obj: "SITEA-SW01", start: 1764499700, feed: "sw:health"},
              {id: "net:down:2", kind: "net_down", area: "network", sev: "crit", t: "SITEA-SW02: Node unreachable", obj: "SITEA-SW02", start: 1764499760, feed: "sw:health"}
            ],
            vmware: {hosts: [], clusters: [], datastores: [], vcenters: [], hot: [], building: [], excluded: []},
            storage: {nodes: [0, 0], smRel: 0, ran: {}, excluded: []}
          });
          const items = nowList(null);
          const grouped = groupNow(items);
          assert.strictEqual(grouped.length, 1);
          assert(grouped[0].t.includes("2 · Net down"), "Expected generic group label, got: " + grouped[0].t);
          assert(grouped[0].t.includes("SITEA-SW01"), "Expected member names: " + grouped[0].t);
          const det = DET.kind("net_down");
          assert(det && det.title === "Net down", "DET.kind failed: " + JSON.stringify(det));
          const body = condBody(W.conds[0]);
          assert(body && body.title, "condBody failed");
          assert.strictEqual(DET.grp("missing_grp"), null);
        })();`;
        vm.runInContext(code.replace(/\}\)\(\);\s*$/, () => hook), env);
        """
        res = subprocess.run(["node", "-e", js_test, os.path.join(FILES, "static")],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_fix_b_photon_vcenter_excluded_in_fleet_and_services(self):
        import wall_fleet as wf
        sync = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - 30))
        snap = {
            "state": "ok", "why": "", "at": NOW - 20,
            "nodes": [
                {"NodeID": 301, "Caption": "SITEA-VC02", "DNS": "sitea-vc02.corp.example.mil", "IPAddress": "192.0.2.112",
                 "Status": 1, "StatusDescription": "Node status is Up.", "Vendor": "VMware, Inc.",
                 "MachineType": "VMware Photon OS", "ResponseTime": 6, "PercentLoss": 0, "UnManaged": False,
                 "LastSync": sync, "_read_at": NOW - 20},
                {"NodeID": 302, "Caption": "SITEA-VC03", "DNS": "sitea-vc03.corp.example.mil", "IPAddress": "192.0.2.113",
                 "Status": 1, "StatusDescription": "Node status is Up.", "Vendor": "VMware Inc.",
                 "MachineType": "VMware vCenter Server Appliance", "ResponseTime": 5, "PercentLoss": 0, "UnManaged": False,
                 "LastSync": sync, "_read_at": NOW - 20},
                {"NodeID": 303, "Caption": "SITEA-APP09", "DNS": "sitea-app09.corp.example.mil", "IPAddress": "192.0.2.114",
                 "Status": 1, "StatusDescription": "Node status is Up.", "Vendor": "VMware, Inc.",
                 "MachineType": "VMware Virtual Platform", "ResponseTime": 5, "PercentLoss": 0, "UnManaged": False,
                 "LastSync": sync, "_read_at": NOW - 20},
            ],
            "cut": False, "notes": [],
            "groups": {"list": [[10, "svc_Core", 1], [20, "loc_SITEA", 1]],
                       "members": {"301": [10, 20], "302": [10, 20], "303": [10, 20]}, "cut": False},
            "groups_at": NOW - 20, "groups_why": "",
        }
        view = {
            "sources": {
                "vc01.corp.example.mil": {
                    "kind": "vcenter", "name": "vc01.corp.example.mil", "state": "ok", "at": NOW - 15,
                    "snap": {
                        "vms": [
                            {"id": "vm-vc02", "name": "SITEA-VC02", "guest": "sitea-vc02.corp.example.mil",
                             "ip": ["192.0.2.112"], "power": "poweredOn", "heartbeat": "green", "template": False,
                             "host": "sitea-esx01.corp.example.mil"},
                            {"id": "vm-app09", "name": "SITEA-APP09", "guest": "sitea-app09.corp.example.mil",
                             "ip": ["192.0.2.114"], "power": "poweredOn", "heartbeat": "green", "template": False,
                             "host": "sitea-esx01.corp.example.mil"},
                        ]
                    },
                }
            }
        }
        opts, bad = wf.opts_of({})
        self.assertEqual(bad, [])
        self.assertIn("*Photon*", opts["vm_exclude"])
        self.assertIn("*vCenter Server*", opts["vm_exclude"])
        fm = wf.model(snap, view, opts, NOW)
        by_name = {r[1]: r for r in fm["nodes"]}
        # Neither Photon OS vCenter nor vCenter Server Appliance is matched as a VM or emitted as vCenter-only
        self.assertEqual(fm["cmp"]["matched"], 1)
        self.assertEqual(fm["cmp"]["not_in_vc"], 0)
        self.assertEqual(fm["cmp"]["vc_only"], 0)
        for nm in ("SITEA-VC02", "SITEA-VC03"):
            self.assertEqual(by_name[nm][9], "", f"{nm} should not have vcenter_vm")
            self.assertEqual(by_name[nm][10], -1, f"{nm} should not have ESXi host index")
            self.assertEqual(by_name[nm][12], "", f"{nm} should not have VM flags")
        self.assertEqual(by_name["SITEA-APP09"][9], "1")
        # Services board also strips VM classification even if a fleet payload had vm_code set
        fm_raw = json.loads(json.dumps(fm))
        for r in fm_raw["nodes"]:
            if r[1] == "SITEA-VC02":
                r[9] = "1"
        board = wm.build_services_board(fm_raw, {"service_from": "group:svc_*", "site_from": "group:loc_*"}, NOW)
        svc_nodes = {n["name"]: n for s in board["services"] for n in s["nodes"]}
        self.assertEqual(svc_nodes["SITEA-VC02"]["vm"], "")
        self.assertEqual(svc_nodes["SITEA-VC03"]["vm"], "")
        self.assertTrue(svc_nodes["SITEA-APP09"]["vm"])

    def test_fix_c1_healthy_svc_never_hides_down_net_switch(self):
        if not shutil.which("node"):
            self.skipTest("no node")
        import wall_fleet as wf
        sync = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - 20))
        snap = {
            "state": "ok", "why": "", "at": NOW - 15,
            "nodes": [
                {"NodeID": 1, "Caption": "SITEA-EX01", "DNS": "sitea-ex01.corp.example.mil", "IPAddress": "192.0.2.10",
                 "Status": 1, "StatusDescription": "Node status is Up.", "Vendor": "Dell Inc.", "MachineType": "PowerEdge",
                 "ResponseTime": 4, "PercentLoss": 0, "UnManaged": False, "LastSync": sync, "_read_at": NOW - 15},
                {"NodeID": 2, "Caption": "SITEA-SW01", "DNS": "sitea-sw01.corp.example.mil", "IPAddress": "192.0.2.50",
                 "Status": 2, "StatusDescription": "Node status is Down.", "Vendor": "Cisco", "MachineType": "Catalyst 9300",
                 "ResponseTime": -1, "PercentLoss": 100, "UnManaged": False, "LastSync": sync, "_read_at": NOW - 15},
            ],
            "cut": False, "notes": [],
            "groups": {"list": [[10, "svc_Mail", 1], [11, "net_Switches", 2], [12, "loc_SITEA", 2]],
                       "members": {"1": [10, 12], "2": [11, 12]}, "cut": False},
            "groups_at": NOW - 15, "groups_why": "",
        }
        fm = wf.model(snap, None, wf.opts_of({})[0], NOW)
        js_test = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const [dir, input] = process.argv.slice(1);
        const data = Object.assign(JSON.parse(input), {boot: 1, seq: 1});
        let clock = data.now * 1000;
        function el(tag, cls, children, attrs) {
          return {tag, cls, attrs, children: (children || []).filter(x => x != null),
            get firstChild() { return this.children[0]; }, get lastChild() { return this.children.at(-1); },
            appendChild(x) { this.children.push(x); }, removeChild() { this.children.shift(); },
            classList: {add(){}, remove(){}, toggle(){}}, addEventListener(){}};
        }
        const api = {S: {area: "monitor"}, h: el, add(e, kids) { (Array.isArray(kids) ? kids : [kids]).forEach(c => c && e.appendChild(c)); return e; }, NOW: () => clock, W: () => ({}), feed: () => null, unreach: () => false,
          dur: String, styleName: () => "", zoneName: () => "UTC", hm: String, hms: String, ago: String, word: (s, w) => w,
          nowList: () => [], src: "/api/wall"};
        const env = {window: {}, document: {getElementById: () => null}, location: {origin: "https://portal.example.mil"},
          performance: {now: () => clock}, assert, api, data, el, setInterval(){}, setTimeout, clearTimeout, requestAnimationFrame(){}};
        vm.createContext(env);
        const code = fs.readFileSync(dir + "/wall-fleet.js", "utf8");
        vm.runInContext(code.replace(/\}\)\(\);\s*$/, () => "A = api; F = adapt(data); P = {svc: el(), ctxBar: el(), ov: el()}; services(); window._svc = P.svc;\n})();"), env);
        const txt = JSON.stringify(env.window._svc);
        assert(txt.includes("net_Switches"), "net_Switches down group hidden: " + txt);
        assert(txt.includes("SITEA-SW01"), "down switch missing: " + txt);
        assert(txt.includes("Services with Managed Down (1)"), "expected 1 down group: " + txt);
        """
        res = subprocess.run(["node", "-e", js_test, os.path.join(FILES, "static"), json.dumps(fm)],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_fix_c2_unknown_member_never_folds_confirmed_down_group(self):
        if not shutil.which("node"):
            self.skipTest("no node")
        import wall_fleet as wf
        sync = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - 20))
        snap = {
            "state": "ok", "why": "", "at": NOW - 15,
            "nodes": [
                {"NodeID": 1, "Caption": "SITEA-DB01", "DNS": "sitea-db01.corp.example.mil", "IPAddress": "192.0.2.11",
                 "Status": 2, "StatusDescription": "Node status is Down.", "Vendor": "Dell Inc.", "MachineType": "PowerEdge",
                 "ResponseTime": -1, "PercentLoss": 100, "UnManaged": False, "LastSync": sync, "_read_at": NOW - 15},
                {"NodeID": 2, "Caption": "SITEA-DB02", "DNS": "sitea-db02.corp.example.mil", "IPAddress": "192.0.2.12",
                 "Status": 0, "StatusDescription": "Node status is Unknown.", "Vendor": "Dell Inc.", "MachineType": "PowerEdge",
                 "ResponseTime": -1, "PercentLoss": 0, "UnManaged": False, "LastSync": sync, "_read_at": NOW - 15},
            ],
            "cut": False, "notes": [],
            "groups": {"list": [[10, "svc_Database", 2]], "members": {"1": [10], "2": [10]}, "cut": False},
            "groups_at": NOW - 15, "groups_why": "",
        }
        fm = wf.model(snap, None, wf.opts_of({})[0], NOW)
        js_test = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const [dir, input] = process.argv.slice(1);
        const data = Object.assign(JSON.parse(input), {boot: 1, seq: 1});
        let clock = data.now * 1000;
        function el(tag, cls, children, attrs) {
          return {tag, cls, attrs, children: (children || []).filter(x => x != null),
            get firstChild() { return this.children[0]; }, get lastChild() { return this.children.at(-1); },
            appendChild(x) { this.children.push(x); }, removeChild() { this.children.shift(); },
            classList: {add(){}, remove(){}, toggle(){}}, addEventListener(){}};
        }
        const api = {S: {area: "monitor"}, h: el, add(e, kids) { (Array.isArray(kids) ? kids : [kids]).forEach(c => c && e.appendChild(c)); return e; }, NOW: () => clock, W: () => ({}), feed: () => null, unreach: () => false,
          dur: String, styleName: () => "", zoneName: () => "UTC", hm: String, hms: String, ago: String, word: (s, w) => w,
          nowList: () => [], src: "/api/wall"};
        const env = {window: {}, document: {getElementById: () => null}, location: {origin: "https://portal.example.mil"},
          performance: {now: () => clock}, assert, api, data, el, setInterval(){}, setTimeout, clearTimeout, requestAnimationFrame(){}};
        vm.createContext(env);
        const code = fs.readFileSync(dir + "/wall-fleet.js", "utf8");
        vm.runInContext(code.replace(/\}\)\(\);\s*$/, () => "A = api; F = adapt(data); P = {svc: el(), ctxBar: el(), ov: el()}; services(); window._svc = P.svc;\n})();"), env);
        const txt = JSON.stringify(env.window._svc);
        assert(txt.includes("Services with Managed Down (1)"), "confirmed-down group was folded: " + txt);
        assert(!txt.includes("0 Managed Down"), "should not appear under 0 Managed Down: " + txt);
        assert(txt.includes("1 down"), "down chip missing: " + txt);
        assert(txt.includes("1 not current"), "not current chip missing: " + txt);
        """
        res = subprocess.run(["node", "-e", js_test, os.path.join(FILES, "static"), json.dumps(fm)],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_fix_c3_custom_ops_grouping_truncated_memberships_not_green_in_lights(self):
        import wall_fleet as wf
        sync = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - 20))
        snap = {
            "state": "ok", "why": "", "at": NOW - 15,
            "nodes": [
                {"NodeID": 1, "Caption": "SITEA-APP01", "DNS": "sitea-app01.corp.example.mil", "IPAddress": "192.0.2.10",
                 "Status": 1, "StatusDescription": "Node status is Up.", "Vendor": "Dell Inc.", "MachineType": "PowerEdge",
                 "ResponseTime": 4, "PercentLoss": 0, "UnManaged": False, "LastSync": sync, "cp_group": "App", "_read_at": NOW - 15},
            ],
            "cut": False, "notes": [],
            "groups": {"list": [[10, "svc_App", 1], [11, "loc_SITEA", 1]], "members": {"1": [10, 11]}, "cut": True},
            "groups_at": NOW - 15, "groups_why": "",
        }
        opts = wf.opts_of({"group_by": "custom:Service", "service_from": "group:svc_*", "site_from": "group:loc_*"})[0]
        fm = wf.model(snap, None, opts, NOW)
        self.assertTrue(fm.get("groups_incomplete"))
        self.assertTrue(fm.get("all_groups", {}).get("cut"))
        lg = wm.build_lights_grid({}, fm, None, {"service_from": "group:svc_*", "site_from": "group:loc_*"}, NOW)
        self.assertTrue(lg["feed"]["stale"])
        self.assertTrue(lg["feed"]["mem_stale"])
        self.assertEqual(lg["stats"]["up"], 0)
        for row in lg["services"]:
            for cell in row["cells"].values():
                if cell is not None:
                    self.assertEqual(cell["status"], "stale")

    def test_fix_c4_truncated_swis_inventory_never_green_network_banner(self):
        if not shutil.which("node"):
            self.skipTest("no node")
        import wall_health as wh
        swis_snap = {
            "nodes": [
                {"id": 1, "name": "SITEA-RTR01", "ip": "192.0.2.1", "status_code": 1, "status_text": "Up",
                 "unmanaged": False, "last_sync": NOW - 15, "resp": 5, "loss": 0, "location": "SITEA"},
            ],
            "connections": [], "volumes": [], "volumes_read": False, "interfaces": [], "interfaces_read": False,
            "groups": {}, "not_read": {}, "cut": True,
        }
        hm = wh.build_health_model(
            swis_snap, {"state": "ok", "asof": NOW - 15, "why": ""},
            None, {"state": "never", "asof": None, "why": ""},
            wh.health_opts({}), wh.HealthTracker(), NOW,
        )
        self.assertTrue(hm["cut"])
        self.assertEqual(hm["state"], "stale")
        js_test = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const [dir, input] = process.argv.slice(1);
        const doc = JSON.parse(input);
        function el(tag, cls, children, attrs) {
          return {tag, cls: cls || "", attrs: attrs || {}, children: (children || []).filter(x => x != null),
            style: {}, classList: {add(){}, remove(){}, toggle(){}},
            appendChild(x) { this.children.push(x); }, removeChild() {},
            setAttribute(k, v) { this.attrs[k] = v; }, getAttribute(k) { return this.attrs[k] || ""; },
            addEventListener(){}};
        }
        const stage = el("div");
        const env = {
          window: {}, document: {documentElement: el("html"), body: el("body"),
            createElement: (t) => el(t), createElementNS: (ns, t) => el(t), createTextNode: (t) => t,
            getElementById: () => null, querySelector: () => null, addEventListener(){}},
          location: {origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=network"},
          fetch: () => new Promise(() => {}), setInterval(){}, clearInterval(){}, setTimeout(){}, clearTimeout(){}, assert
        };
        vm.createContext(env);
        vm.runInContext(fs.readFileSync(dir + "/wall-cards.js", "utf8"), env);
        const code = fs.readFileSync(dir + "/wall-health.js", "utf8");
        vm.runInContext(code.replace(/\}\)\(\);\s*$/, () => "ST.stage = stage; ST.viewMode = 'net'; ST.data = doc; draw();\n})();"), Object.assign(env, {stage, doc}));
        const txt = JSON.stringify(stage);
        assert(!txt.includes("wh-ban ok"), "Truncated SWIS produced green banner: " + txt);
        assert(txt.includes("wh-ban stale"), "Expected grey stale banner: " + txt);
        assert(txt.includes("INCOMPLETE") || txt.includes("truncated"), "Expected incomplete/truncated wording: " + txt);
        """
        res = subprocess.run(["node", "-e", js_test, os.path.join(FILES, "static"), json.dumps(hm)],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_fix_c5_lights_and_services_share_exact_service_ids(self):
        fleet = _sample_fleet()
        gnames = fleet["all_groups"]["names"]
        for nm in ("svc_NET", "svc_Net-2"):
            fleet["groups"].append([nm, "g", None, {"down": 0, "warn": 0, "up": 1}])
            gnames.append(nm)
        net_i = gnames.index("svc_NET")
        net2_i = gnames.index("svc_Net-2")
        loc_i = gnames.index("loc_SITEA")
        fleet["nodes"].append([net_i, "SITEA-NETAPP1", "192.0.2.81", "u", 3, 0, NOW - 3600, True, "Up", "", 0, -1, "", "n:81", [], NOW - 20, "Up", 0, "up", NOW + 60])
        fleet["nodes"].append([net2_i, "SITEA-NETAPP2", "192.0.2.82", "u", 3, 0, NOW - 3600, True, "Up", "", 0, -1, "", "n:82", [], NOW - 20, "Up", 0, "up", NOW + 60])
        fleet["all_groups"]["by_node"]["n:81"] = [net_i, loc_i]
        fleet["all_groups"]["by_node"]["n:82"] = [net2_i, loc_i]
        opts = {"service_from": "group:svc_*", "site_from": "group:loc_*"}
        board = wm.build_services_board(fleet, opts, NOW)
        lg = wm.build_lights_grid({"feeds": {"sw:fleet": {"ok": True, "asof": NOW - 20}}, "conds": [], "areas": [], "sites": []}, fleet, None, opts, NOW)
        svc_ids = {s["name"]: s["id"] for s in board["services"] if s["id"] != "unknown"}
        lg_ids = {s["name"]: s["id"] for s in lg["services"]}
        self.assertEqual(lg_ids["NET"], svc_ids["NET"])
        self.assertEqual(lg_ids["Net-2"], svc_ids["Net-2"])
        self.assertNotEqual(lg_ids["NET"], lg_ids["Net-2"])
        self.assertNotIn("net", lg_ids.values())
        self.assertNotIn("unknown", lg_ids.values())

    def test_fix_c6_never_polled_health_does_not_override_fleet_down_switch(self):
        if not shutil.which("node"):
            self.skipTest("no node")
        js_test = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const dir = process.argv[1];
        function el(tag, cls, children, attrs) {
          return {tag, cls: cls || "", attrs: attrs || {}, children: (children || []).filter(x => x != null),
            style: {}, classList: {add(){}, remove(){}, toggle(){}, contains(){ return false; }},
            appendChild(x) { this.children.push(x); }, removeChild() {},
            setAttribute(k, v) { this.attrs[k] = v; }, getAttribute(k) { return this.attrs[k] || null; },
            addEventListener(){}, querySelector(){ return null; }, querySelectorAll(){ return []; }};
        }
        const root = el("div", "", [], {"data-src": "/api/wall", "data-test": "1", "data-view": "lights"});
        const env = {
          window: {location: {search: "?view=lights&freeze=1", origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=lights&freeze=1"},
                   scrollY: 0, scrollTo(){}, innerWidth: 1280, innerHeight: 800, addEventListener(){}, requestAnimationFrame(){}},
          document: {documentElement: el("html"), body: el("body"), getElementById: (id) => id === "wall" ? root : null,
                     createElement: (t) => el(t), createElementNS: (ns, t) => el(t), createTextNode: (t) => t,
                     querySelector: () => null, querySelectorAll: () => [], addEventListener(){}},
          location: {search: "?view=lights&freeze=1", origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=lights&freeze=1", replace(){}},
          URLSearchParams, Intl, localStorage: {getItem: () => null, setItem(){}},
          matchMedia: () => ({matches: false}),
          fetch: () => new Promise(() => {}), setInterval(){}, setTimeout(){}, clearTimeout(){},
          performance: {now: () => 0}, assert
        };
        env.globalThis = env;
        env.window.document = env.document;
        vm.createContext(env);
        vm.runInContext(fs.readFileSync(dir + "/wall-cards.js", "utf8"), env);
        const code = fs.readFileSync(dir + "/wall-page.js", "utf8");
        const hook = `
          W = adapt({
            now: 1764500000, seconds: 60, late: 180, stale: 600, zone: "UTC",
            kinds: {}, areas: [], conds: [],
            feeds: {"sw:fleet": {name: "SolarWinds", state: "ok", asof: 1764499980, late: 180, stale: 600}},
            health: {state: "stale", kpis: [], net_panel: {crit: 0, warn: 0, worst: null}, ad_panel: {crit: 0, warn: 0, worst: null}},
            vmware: {hosts: [], clusters: [], datastores: [], vcenters: [], hot: [], building: [], excluded: []},
            storage: {nodes: [0, 0], smRel: 0, ran: {}, excluded: []}
          });
          const lg = {
            mode: "matrix",
            feed: {state: "ok", asof: 1764499980, stale: false, late: 180, stale_s: 600, valid_until: 1764500160},
            network_summary: {total: 1, up: 0, down: 1, warn: 0, unmgd: 0, stale: 0, valid_until: 1764500160,
                              worst: {name: "SITEA-SW01", ip: "192.0.2.50", status: "down", why: "not answering (100% loss)"}}
          };
          const splitPanels = lHealthSplitPanels(lg);
          const txt = JSON.stringify(splitPanels);
          assert(txt.includes("1 DOWN"), "Expected 1 DOWN from fleet network_summary, got: " + txt);
          assert(!txt.includes("ALL HEALTHY"), "Must not show ALL HEALTHY for down switch: " + txt);
          assert(txt.includes("SITEA-SW01"), "Expected down switch in worst line: " + txt);
        })();`;
        vm.runInContext(code.replace(/\}\)\(\);\s*$/, () => hook), env);
        """
        res = subprocess.run(["node", "-e", js_test, os.path.join(FILES, "static")],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_fix_c7_lights_cells_expire_when_next_request_hangs(self):
        if not shutil.which("node"):
            self.skipTest("no node")
        js_test = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const dir = process.argv[1];
        function el(tag, cls, children, attrs) {
          return {tag, cls: cls || "", attrs: attrs || {}, children: (children || []).filter(x => x != null),
            style: {}, classList: {add(){}, remove(){}, toggle(){}, contains(){ return false; }},
            appendChild(x) { this.children.push(x); }, removeChild() {},
            setAttribute(k, v) { this.attrs[k] = v; }, getAttribute(k) { return this.attrs[k] || null; },
            addEventListener(){}, querySelector(){ return null; }, querySelectorAll(){ return []; }};
        }
        const root = el("div", "", [], {"data-src": "/api/wall", "data-test": "1", "data-view": "lights"});
        const clock = {ms: 1764500000 * 1000};
        const RealDate = Date;
        function FakeDate(...a) { return a.length ? new RealDate(...a) : new RealDate(clock.ms); }
        FakeDate.now = () => clock.ms;
        FakeDate.UTC = RealDate.UTC; FakeDate.parse = RealDate.parse; FakeDate.prototype = RealDate.prototype;
        const env = {
          Date: FakeDate, clock,
          window: {location: {search: "?view=lights", origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=lights"},
                   scrollY: 0, scrollTo(){}, innerWidth: 1280, innerHeight: 800, addEventListener(){}, requestAnimationFrame(){}},
          document: {documentElement: el("html"), body: el("body"), getElementById: (id) => id === "wall" ? root : null,
                     createElement: (t) => el(t), createElementNS: (ns, t) => el(t), createTextNode: (t) => t,
                     querySelector: () => null, querySelectorAll: () => [], addEventListener(){}},
          location: {search: "?view=lights", origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=lights", replace(){}},
          URLSearchParams, Intl, localStorage: {getItem: () => null, setItem(){}},
          matchMedia: () => ({matches: false}),
          fetch: () => new Promise(() => {}), setInterval(){}, setTimeout(){}, clearTimeout(){},
          performance: {now: () => 0}, assert
        };
        env.globalThis = env;
        env.window.document = env.document;
        vm.createContext(env);
        vm.runInContext(fs.readFileSync(dir + "/wall-cards.js", "utf8"), env);
        const code = fs.readFileSync(dir + "/wall-page.js", "utf8");
        const hook = `
          W = adapt({
            now: 1764500000, seconds: 60, late: 180, stale: 600, zone: "UTC",
            kinds: {}, areas: [], conds: [],
            feeds: {"sw:fleet": {name: "SolarWinds", state: "ok", asof: 1764499980, late: 180, stale: 600}},
            lights_grid: {
              mode: "matrix",
              feed: {state: "ok", asof: 1764499980, stale: false, mins: 0, late: 180, stale_s: 600, valid_until: 1764500160},
              sites: [{id: "SITEA", code: "SITEA", label: "SITEA", down: 0, warn: 0}],
              services: [{id: "mail", name: "Mail", pri: 1, down: 0, warn: 0,
                          cells: {SITEA: {status: "up", valid_until: 1764500050, counts: {up: 1, down: 0, warn: 0, total: 1}, nodes: []}}}],
              stats: {up: 1, down: 0, warn: 0, stale: 0, gray: 0, total: 1, total_nodes: 1},
              not_up: [], not_up_total: 0, warnings: []
            },
            vmware: {hosts: [], clusters: [], datastores: [], vcenters: [], hot: [], building: [], excluded: []},
            storage: {nodes: [0, 0], smRel: 0, ran: {}, excluded: []}
          });
          const sig0 = freshSig();
          const out0 = []; lLightsMatrix(W.lights_grid, out0);
          assert(JSON.stringify(out0).includes("lmx-cell st-up"), "Expected green cell while current");

          // Advance past cell valid_until (60s later, next request hung)
          clock.ms = 1764500060 * 1000;
          const sig1 = freshSig();
          assert.notStrictEqual(sig1, sig0, "freshSig must change when cell validity expires");
          const out1 = []; lLightsMatrix(W.lights_grid, out1);
          const t1 = JSON.stringify(out1);
          assert(!t1.includes("lmx-cell st-up"), "Cell stayed green past valid_until: " + t1);
          assert(t1.includes("lmx-cell st-stale"), "Expected grey stale cell: " + t1);
          assert(t1.includes("0 Up"), "Expected 0 Up chip: " + t1);

          // Advance past feed late deadline (250s later, next request still hung)
          clock.ms = 1764500250 * 1000;
          const out2 = []; lLightsMatrix(W.lights_grid, out2);
          const t2 = JSON.stringify(out2);
          assert(t2.includes("NOT CURRENT"), "Expected NOT CURRENT banner past feed deadline: " + t2);
          assert(!t2.includes("lmx-cell st-up"), "Board stayed green past feed deadline: " + t2);
        })();`;
        vm.runInContext(code.replace(/\}\)\(\);\s*$/, () => hook), env);
        """
        res = subprocess.run(["node", "-e", js_test, os.path.join(FILES, "static")],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_fix_c8_services_issues_only_never_reports_healthy_when_all_polls_stale(self):
        if not shutil.which("node"):
            self.skipTest("no node")
        js_test = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const dir = process.argv[1];
        function el(tag, cls, children, attrs) {
          return {tag, className: cls || "", attrs: attrs || {}, children: (children || []).filter(x => x != null),
            style: {}, classList: {add(){}, remove(){}, toggle(){}},
            appendChild(x) { this.children.push(x); }, removeChild() {},
            setAttribute(k, v) { this.attrs[k] = v; }, getAttribute(k) { return this.attrs[k] || ""; },
            addEventListener(){}};
        }
        const root = el("div");
        const env = {
          window: {}, document: {documentElement: el("html"), body: el("body"),
            createElement: (t) => el(t), createElementNS: (ns, t) => el(t), createTextNode: (t) => t,
            getElementById: () => null, querySelector: () => null, addEventListener(){}},
          location: {origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=services"},
          localStorage: {getItem: () => null, setItem(){}},
          fetch: () => new Promise(() => {}), setInterval(){}, clearInterval(){}, setTimeout(){}, clearTimeout(){}, assert
        };
        vm.createContext(env);
        vm.runInContext(fs.readFileSync(dir + "/wall-cards.js", "utf8"), env);
        const code = fs.readFileSync(dir + "/wall-services.js", "utf8");
        const hook = `
          ST.root = root;
          ST.api = {src: "/api/wall"};
          ST.filter = "problems";
          ST.data = {
            enclave: "SITEA",
            feed: {state: "ok", stale: false, mins: 0, why: ""},
            incomplete: ["2 nodes without a current SolarWinds poll"],
            summary: {up: 0, warn: 0, down: 0, unmgd: 0, stale: 2, total: 2},
            services: [
              {id: "dir", name: "Directory", pri: 1, counts: {up: 0, warn: 0, down: 0, unmgd: 0, stale: 2, total: 2},
               nodes: [
                 {key: "dir:1", nid: "1", svcId: "dir", svcName: "Directory", site: "SITEA", name: "SITEA-DC01", ip: "192.0.2.10", status: "stale", raw_status: "up", managed: true, why: "SolarWinds last polled it 30 min ago", vm: "", model: "Dell"},
                 {key: "dir:2", nid: "2", svcId: "dir", svcName: "Directory", site: "SITEA", name: "SITEA-DC02", ip: "192.0.2.11", status: "stale", raw_status: "up", managed: true, why: "SolarWinds last polled it 30 min ago", vm: "", model: "Dell"}
               ]}
            ],
            network: {id: "net", name: "Network equipment", counts: {total: 0}, nodes: []}
          };
          renderBoard();
          const t1 = JSON.stringify(root);
          assert(!t1.includes("All monitored services are healthy"), "Reported healthy when polls are stale: " + t1);
          assert(t1.includes("Directory"), "Expected stale service row in Issues only: " + t1);

          // Also check empty services with boardStale=true never says healthy
          ST.data.feed.stale = true;
          ST.data.services = [];
          renderBoard();
          const t2 = JSON.stringify(root);
          assert(!t2.includes("All monitored services are healthy"), "Reported healthy when boardStale: " + t2);
          assert(t2.includes("Data not current"), "Expected Data not current message: " + t2);
        })();`;
        vm.runInContext(code.replace(/\}\)\(\);\s*$/, () => hook), Object.assign(env, {root}));
        """
        res = subprocess.run(["node", "-e", js_test, os.path.join(FILES, "static")],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_p2_1_photon_appliance_without_guest_os_not_vcenter_only_vm(self):
        import wall_fleet as wf
        import wall_live as wl
        sync = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - 20))
        snap = {
            "state": "ok", "why": "", "at": NOW - 15,
            "nodes": [
                {"NodeID": 1, "Caption": "SITEA-APP01", "DNS": "sitea-app01.corp.example.mil", "IPAddress": "192.0.2.10",
                 "Status": 1, "StatusDescription": "Node status is Up.", "Vendor": "VMware, Inc.",
                 "MachineType": "VMware Virtual Platform", "ResponseTime": 4, "PercentLoss": 0, "UnManaged": False,
                 "LastSync": sync, "_read_at": NOW - 15},
            ],
            "cut": False, "notes": [],
            "groups": {"list": [[10, "svc_App", 1], [11, "loc_SITEA", 1]],
                       "members": {"1": [10, 11]}, "cut": False},
            "groups_at": NOW - 15, "groups_why": "",
        }
        # 1) Live collector shape(fleet=True) must preserve guest_os, guest_id, annotation
        raw_objs = [
            ("HostSystem", "host-1", {"name": "sitea-esx01.corp.example.mil", "runtime.connectionState": "connected", "runtime.powerState": "poweredOn"}),
            ("VirtualMachine", "vm-1", {
                "name": "mgmt01", "runtime.host": ("HostSystem", "host-1"), "runtime.powerState": "poweredOn",
                "config.template": "false", "guestHeartbeatStatus": "green", "guest.ipAddress": "192.0.2.250",
                "guest.hostName": "mgmt01.corp.example.mil", "config.guestFullName": "VMware Photon OS (64-bit)",
                "config.guestId": "vmwarePhoton64Guest", "config.annotation": "VMware vCenter Server Appliance",
            }),
            ("VirtualMachine", "vm-2", {
                "name": "SITEA-APP01", "runtime.host": ("HostSystem", "host-1"), "runtime.powerState": "poweredOn",
                "config.template": "false", "guestHeartbeatStatus": "green", "guest.ipAddress": "192.0.2.10",
                "guest.hostName": "sitea-app01.corp.example.mil", "config.guestFullName": "Red Hat Enterprise Linux 9 (64-bit)",
            }),
        ]
        shaped = wl.shape(raw_objs, fleet=True)
        mgmt_vm = next(v for v in shaped["vms"] if v["name"] == "mgmt01")
        self.assertIn("Photon", mgmt_vm.get("guest_os") or "")
        self.assertIn("Photon", mgmt_vm.get("guest_id") or "")
        self.assertIn("vCenter", mgmt_vm.get("annotation") or "")

        opts = wf.opts_of({})[0]
        # 1a) Shaped live snapshot: mgmt01 excluded via guest_os/guest_id/annotation
        view_live = {"sources": {"vcenter:vc01.corp.example.mil": {
            "kind": "vcenter", "name": "vc01.corp.example.mil", "state": "ok", "at": NOW - 10, "snap": shaped}}}
        fm_live = wf.model(snap, view_live, opts, NOW)
        self.assertEqual(fm_live["cmp"]["vc_only"], 0)
        self.assertNotIn("mgmt01", [r[1] for r in fm_live["nodes"]])

        # 1b) Guest OS full name omitted, guest_id identifies Photon appliance
        view_gid = {"sources": {"vcenter:vc01.corp.example.mil": {
            "kind": "vcenter", "name": "vc01.corp.example.mil", "state": "ok", "at": NOW - 10,
            "snap": {"vms": [
                {"id": "vm-1", "name": "mgmt01", "guest": "mgmt01.corp.example.mil", "ip": ["192.0.2.250"],
                 "power": "poweredOn", "heartbeat": "green", "template": False, "host": "sitea-esx01.corp.example.mil",
                 "guest_id": "vmwarePhoton64Guest"},
                {"id": "vm-2", "name": "SITEA-APP01", "guest": "sitea-app01.corp.example.mil", "ip": ["192.0.2.10"],
                 "power": "poweredOn", "heartbeat": "green", "template": False, "host": "sitea-esx01.corp.example.mil"},
            ]}}}}
        fm_gid = wf.model(snap, view_gid, opts, NOW)
        self.assertEqual(fm_gid["cmp"]["vc_only"], 0)
        self.assertNotIn("mgmt01", [r[1] for r in fm_gid["nodes"]])

        # 1c) Guest OS and guest_id omitted, but exact FQDN matches the vCenter source itself
        view_self = {"sources": {"vcenter:mgmt01.corp.example.mil": {
            "kind": "vcenter", "name": "mgmt01.corp.example.mil", "state": "ok", "at": NOW - 10,
            "snap": {"vms": [
                {"id": "vm-1", "name": "mgmt01", "guest": "mgmt01.corp.example.mil", "ip": ["192.0.2.250"],
                 "power": "poweredOn", "heartbeat": "green", "template": False, "host": "sitea-esx01.corp.example.mil"},
                {"id": "vm-2", "name": "SITEA-APP01", "guest": "sitea-app01.corp.example.mil", "ip": ["192.0.2.10"],
                 "power": "poweredOn", "heartbeat": "green", "template": False, "host": "sitea-esx01.corp.example.mil"},
            ]}}}}
        fm_self = wf.model(snap, view_self, opts, NOW)
        self.assertEqual(fm_self["cmp"]["vc_only"], 0)
        self.assertNotIn("mgmt01", [r[1] for r in fm_self["nodes"]])

    def test_p2_2_services_click_net_opens_net_not_down_net2(self):
        if not shutil.which("node"):
            self.skipTest("no node")
        js_test = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const dir = process.argv[1];
        function el(tag, cls, children, attrs) {
          return {tag, className: cls || "", attrs: attrs || {}, children: (children || []).filter(x => x != null),
            style: {}, classList: {add(){}, remove(){}, toggle(){}},
            appendChild(x) { this.children.push(x); }, removeChild() {},
            setAttribute(k, v) { this.attrs[k] = v; }, getAttribute(k) { return this.attrs[k] || ""; },
            addEventListener(){}};
        }
        const root = el("div");
        const env = {
          window: {}, document: {documentElement: el("html"), body: el("body"),
            createElement: (t) => el(t), createElementNS: (ns, t) => el(t), createTextNode: (t) => t,
            getElementById: () => null, querySelector: () => null, addEventListener(){}},
          location: {origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=services"},
          localStorage: {getItem: () => null, setItem(){}},
          fetch: () => new Promise(() => {}), setInterval(){}, clearInterval(){}, setTimeout(){}, clearTimeout(){}, assert
        };
        vm.createContext(env);
        vm.runInContext(fs.readFileSync(dir + "/wall-cards.js", "utf8"), env);
        const code = fs.readFileSync(dir + "/wall-services.js", "utf8");
        const hook = `
          ST.root = root;
          ST.api = {src: "/api/wall"};
          ST.data = {
            enclave: "SITEA",
            feed: {state: "ok", stale: false, mins: 0, why: ""},
            summary: {up: 1, warn: 0, down: 1, unmgd: 0, stale: 0, total: 2},
            services: [
              // Down Net-2 sorts BEFORE healthy NET; NET's unique id is "net-2" (because "net" is reserved)
              {id: "net-2-2", name: "Net-2", pri: 2, counts: {up: 0, warn: 0, down: 1, unmgd: 0, stale: 0, total: 1},
               nodes: [{key: "net-2-2:1", nid: "1", svcId: "net-2-2", svcName: "Net-2", site: "SITEA", name: "SITEA-NET2-BAD", ip: "192.0.2.82", status: "down", raw_status: "down", managed: true, why: "Down", vm: "", model: "Dell"}]},
              {id: "net-2", name: "NET", pri: 2, counts: {up: 1, warn: 0, down: 0, unmgd: 0, stale: 0, total: 1},
               nodes: [{key: "net-2:2", nid: "2", svcId: "net-2", svcName: "NET", site: "SITEA", name: "SITEA-NET-OK", ip: "192.0.2.81", status: "up", raw_status: "up", managed: true, why: "Up", vm: "", model: "Dell"}]}
            ],
            network: {id: "net", name: "Network equipment", counts: {total: 0}, nodes: []}
          };
          ST.focusService = "net-2";
          renderBoard();
          const txt = JSON.stringify(root);
          assert(txt.includes("SITEA-NET-OK"), "Clicking NET (id net-2) did not open NET: " + txt);
          assert(!txt.includes("SITEA-NET2-BAD"), "Clicking NET (id net-2) wrongly opened Net-2: " + txt);
        })();`;
        vm.runInContext(code.replace(/\}\)\(\);\s*$/, () => hook), Object.assign(env, {root}));
        """
        res = subprocess.run(["node", "-e", js_test, os.path.join(FILES, "static")],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_p2_3_cached_netlive_health_asof_does_not_override_fleet_down_switch(self):
        if not shutil.which("node"):
            self.skipTest("no node")
        js_test = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const dir = process.argv[1];
        function el(tag, cls, children, attrs) {
          return {tag, cls: cls || "", attrs: attrs || {}, children: (children || []).filter(x => x != null),
            style: {}, classList: {add(){}, remove(){}, toggle(){}, contains(){ return false; }},
            appendChild(x) { this.children.push(x); }, removeChild() {},
            setAttribute(k, v) { this.attrs[k] = v; }, getAttribute(k) { return this.attrs[k] || null; },
            addEventListener(){}, querySelector(){ return null; }, querySelectorAll(){ return []; }};
        }
        const root = el("div", "", [], {"data-src": "/api/wall", "data-test": "1", "data-view": "lights"});
        const env = {
          window: {location: {search: "?view=lights&freeze=1", origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=lights&freeze=1"},
                   scrollY: 0, scrollTo(){}, innerWidth: 1280, innerHeight: 800, addEventListener(){}, requestAnimationFrame(){}},
          document: {documentElement: el("html"), body: el("body"), getElementById: (id) => id === "wall" ? root : null,
                     createElement: (t) => el(t), createElementNS: (ns, t) => el(t), createTextNode: (t) => t,
                     querySelector: () => null, querySelectorAll: () => [], addEventListener(){}},
          location: {search: "?view=lights&freeze=1", origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=lights&freeze=1", replace(){}},
          URLSearchParams, Intl, localStorage: {getItem: () => null, setItem(){}},
          matchMedia: () => ({matches: false}),
          fetch: () => new Promise(() => {}), setInterval(){}, setTimeout(){}, clearTimeout(){},
          performance: {now: () => 0}, assert
        };
        env.globalThis = env;
        env.window.document = env.document;
        vm.createContext(env);
        vm.runInContext(fs.readFileSync(dir + "/wall-cards.js", "utf8"), env);
        const code = fs.readFileSync(dir + "/wall-page.js", "utf8");
        const hook = `
          W = adapt({
            now: 1764500000, seconds: 60, late: 180, stale: 600, zone: "UTC",
            kinds: {}, areas: [], conds: [],
            feeds: {
              "sw:fleet": {name: "SolarWinds", state: "ok", asof: 1764499985, late: 180, stale: 600},
              "sw:health": {name: "SolarWinds SWIS", state: "ok", asof: 1764499970, fresh: "ok", late: 180, stale: 600}
            },
            health: {state: "ok", kpis: [], net_panel: {crit: 0, warn: 0, worst: null}, ad_panel: {crit: 0, warn: 0, worst: null}},
            vmware: {hosts: [], clusters: [], datastores: [], vcenters: [], hot: [], building: [], excluded: []},
            storage: {nodes: [0, 0], smRel: 0, ran: {}, excluded: []}
          });
          const lg = {
            mode: "matrix",
            feed: {state: "ok", asof: 1764499985, stale: false, late: 180, stale_s: 600, valid_until: 1764500165},
            network_summary: {total: 1, up: 0, down: 1, warn: 0, unmgd: 0, stale: 0, valid_until: 1764500165,
                              worst: {name: "SITEA-SW01", ip: "192.0.2.50", status: "down", why: "not answering (100% loss)"}}
          };
          const splitPanels = lHealthSplitPanels(lg);
          const txt = JSON.stringify(splitPanels);
          assert(txt.includes("1 DOWN"), "Expected 1 DOWN from fresh fleet switch, got: " + txt);
          assert(!txt.includes("ALL HEALTHY"), "Cached NetLive empty panel overrode fresh down switch with ALL HEALTHY: " + txt);
          assert(txt.includes("SITEA-SW01"), "Expected SITEA-SW01 in worst line: " + txt);
        })();`;
        vm.runInContext(code.replace(/\}\)\(\);\s*$/, () => hook), env);
        """
        res = subprocess.run(["node", "-e", js_test, os.path.join(FILES, "static")],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_p2_4_fresh_health_with_only_stale_switch_polls_never_all_healthy(self):
        if not shutil.which("node"):
            self.skipTest("no node")
        js_test = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const dir = process.argv[1];
        function el(tag, cls, children, attrs) {
          return {tag, cls: cls || "", attrs: attrs || {}, children: (children || []).filter(x => x != null),
            style: {}, classList: {add(){}, remove(){}, toggle(){}, contains(){ return false; }},
            appendChild(x) { this.children.push(x); }, removeChild() {},
            setAttribute(k, v) { this.attrs[k] = v; }, getAttribute(k) { return this.attrs[k] || null; },
            addEventListener(){}, querySelector(){ return null; }, querySelectorAll(){ return []; }};
        }
        const root = el("div", "", [], {"data-src": "/api/wall", "data-test": "1", "data-view": "lights"});
        const env = {
          window: {location: {search: "?view=lights&freeze=1", origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=lights&freeze=1"},
                   scrollY: 0, scrollTo(){}, innerWidth: 1280, innerHeight: 800, addEventListener(){}, requestAnimationFrame(){}},
          document: {documentElement: el("html"), body: el("body"), getElementById: (id) => id === "wall" ? root : null,
                     createElement: (t) => el(t), createElementNS: (ns, t) => el(t), createTextNode: (t) => t,
                     querySelector: () => null, querySelectorAll: () => [], addEventListener(){}},
          location: {search: "?view=lights&freeze=1", origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=lights&freeze=1", replace(){}},
          URLSearchParams, Intl, localStorage: {getItem: () => null, setItem(){}},
          matchMedia: () => ({matches: false}),
          fetch: () => new Promise(() => {}), setInterval(){}, setTimeout(){}, clearTimeout(){},
          performance: {now: () => 0}, assert
        };
        env.globalThis = env;
        env.window.document = env.document;
        vm.createContext(env);
        vm.runInContext(fs.readFileSync(dir + "/wall-cards.js", "utf8"), env);
        const code = fs.readFileSync(dir + "/wall-page.js", "utf8");
        const hook = `
          W = adapt({
            now: 1764500000, seconds: 60, late: 180, stale: 600, zone: "UTC",
            kinds: {}, areas: [], conds: [],
            feeds: {
              "sw:health": {name: "SolarWinds SWIS", state: "ok", asof: 1764499985, fresh: "ok", late: 180, stale: 600}
            },
            health: {
              state: "ok",
              kpis: [{id: "nodes", label: "Monitored nodes", value: "0 / 2", sub: "0 down · 0 warn · 0 unman", state: "stale"}],
              net_panel: {crit: 0, warn: 0, worst: null},
              ad_panel: {crit: 0, warn: 0, worst: null}
            },
            vmware: {hosts: [], clusters: [], datastores: [], vcenters: [], hot: [], building: [], excluded: []},
            storage: {nodes: [0, 0], smRel: 0, ran: {}, excluded: []}
          });
          const lg = {
            mode: "matrix",
            feed: {state: "ok", asof: 1764499985, stale: false, late: 180, stale_s: 600, valid_until: 1764500165},
            network_summary: {total: 2, up: 0, down: 0, warn: 0, unmgd: 0, stale: 2, valid_until: 1764500165, worst: null}
          };
          const splitPanels = lHealthSplitPanels(lg);
          const txt = JSON.stringify(splitPanels);
          assert(!txt.includes("ALL HEALTHY"), "Fresh Health with only stale switch polls showed ALL HEALTHY: " + txt);
          assert(txt.includes("NOT CURRENT"), "Expected NOT CURRENT for stale switch polls: " + txt);
        })();`;
        vm.runInContext(code.replace(/\}\)\(\);\s*$/, () => hook), env);
        """
        res = subprocess.run(["node", "-e", js_test, os.path.join(FILES, "static")],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_p2_5_truncated_interfaces_alone_sets_sw_cut_and_grey_banner(self):
        if not shutil.which("node"):
            self.skipTest("no node")
        import wall_health as wh
        swis_snap = {
            "nodes": [
                {"id": 1, "name": "SITEA-RTR01", "ip": "192.0.2.1", "status_code": 1, "status_text": "Up",
                 "unmanaged": False, "last_sync": NOW - 15, "resp": 5, "loss": 0, "location": "SITEA"},
            ],
            "connections": [], "volumes": [], "volumes_read": False,
            "interfaces": [{"id": 10, "node_id": 1, "name": "Gi0/1", "speed": 1000000000, "status": 1, "oper_status": 1}],
            "interfaces_read": True, "groups": {},
            "not_read": {"interfaces_cut": "interface list cut at 5000 rows"},
            "cut": False,
        }
        hm = wh.build_health_model(
            swis_snap, {"state": "ok", "asof": NOW - 15, "why": ""},
            None, {"state": "never", "asof": None, "why": ""},
            wh.health_opts({}), wh.HealthTracker(), NOW,
        )
        self.assertTrue(hm["cut"], "Truncating interfaces alone must set hm['cut']=True")
        self.assertEqual(hm["state"], "stale")
        js_test = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const [dir, input] = process.argv.slice(1);
        const doc = JSON.parse(input);
        function el(tag, cls, children, attrs) {
          return {tag, cls: cls || "", attrs: attrs || {}, children: (children || []).filter(x => x != null),
            style: {}, classList: {add(){}, remove(){}, toggle(){}},
            appendChild(x) { this.children.push(x); }, removeChild() {},
            setAttribute(k, v) { this.attrs[k] = v; }, getAttribute(k) { return this.attrs[k] || ""; },
            addEventListener(){}};
        }
        const stage = el("div");
        const env = {
          window: {}, document: {documentElement: el("html"), body: el("body"),
            createElement: (t) => el(t), createElementNS: (ns, t) => el(t), createTextNode: (t) => t,
            getElementById: () => null, querySelector: () => null, addEventListener(){}},
          location: {origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=network"},
          fetch: () => new Promise(() => {}), setInterval(){}, clearInterval(){}, setTimeout(){}, clearTimeout(){}, assert
        };
        vm.createContext(env);
        vm.runInContext(fs.readFileSync(dir + "/wall-cards.js", "utf8"), env);
        const code = fs.readFileSync(dir + "/wall-health.js", "utf8");
        vm.runInContext(code.replace(/\}\)\(\);\s*$/, () => "ST.stage = stage; ST.viewMode = 'net'; ST.data = doc; draw();\n})();"), Object.assign(env, {stage, doc}));
        const txt = JSON.stringify(stage);
        assert(!txt.includes("wh-ban ok"), "Truncated interfaces produced green Network banner: " + txt);
        assert(txt.includes("wh-ban stale"), "Expected grey stale Network banner: " + txt);
        """
        res = subprocess.run(["node", "-e", js_test, os.path.join(FILES, "static"), json.dumps(hm)],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_p2_6_expiring_up_member_never_turns_confirmed_down_cell_grey(self):
        fleet = {
            "now": NOW, "seconds": 60,
            "feed": {"ok": True, "state": "ok", "asof": NOW - 15, "late": 180, "stale": 600, "why": ""},
            "poll_stale": 900, "incomplete": [], "hosts": [""], "models": ["Dell"], "vcs": [],
            "groups": [["svc_Database", "g", None, {"down": 1, "warn": 0, "up": 1}],
                       ["loc_SITEA", "g", None, {"down": 1, "warn": 0, "up": 1}]],
            "all_groups": {"names": ["svc_Database", "loc_SITEA"], "by_node": {"n:1": [0, 1], "n:2": [0, 1]},
                           "at": NOW - 15, "stale": False, "cut": False},
            "nodes": [
                # Confirmed down member valid until NOW + 600
                [0, "SITEA-DB01", "192.0.2.11", "d", -1, 100, NOW - 300, True, "Down", "", 0, -1, "", "n:1", [], NOW - 15, "Down", 0, "down", NOW + 600],
                # Up member about to expire at NOW + 30
                [0, "SITEA-DB02", "192.0.2.12", "u", 4, 0, NOW - 3600, True, "Up", "", 0, -1, "", "n:2", [], NOW - 870, "Up", 0, "up", NOW + 30],
            ],
        }
        lg = wm.build_lights_grid({}, fleet, None, {"service_from": "group:svc_*", "site_from": "group:loc_*"}, NOW)
        cell = lg["services"][0]["cells"]["SITEA"]
        self.assertEqual(cell["status"], "down")
        # Cell valid_until must NOT be shortened to the expiring up member's NOW + 30
        self.assertGreater(cell["valid_until"], NOW + 100)

    def test_p2_7_lights_not_up_panel_never_says_all_up_after_sole_cell_expires(self):
        if not shutil.which("node"):
            self.skipTest("no node")
        js_test = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const dir = process.argv[1];
        function el(tag, cls, children, attrs) {
          return {tag, cls: cls || "", attrs: attrs || {}, children: (children || []).filter(x => x != null),
            style: {}, classList: {add(){}, remove(){}, toggle(){}, contains(){ return false; }},
            appendChild(x) { this.children.push(x); }, removeChild() {},
            setAttribute(k, v) { this.attrs[k] = v; }, getAttribute(k) { return this.attrs[k] || null; },
            addEventListener(){}, querySelector(){ return null; }, querySelectorAll(){ return []; }};
        }
        const root = el("div", "", [], {"data-src": "/api/wall", "data-test": "1", "data-view": "lights"});
        const clock = {ms: 1764500000 * 1000};
        const RealDate = Date;
        function FakeDate(...a) { return a.length ? new RealDate(...a) : new RealDate(clock.ms); }
        FakeDate.now = () => clock.ms;
        FakeDate.UTC = RealDate.UTC; FakeDate.parse = RealDate.parse; FakeDate.prototype = RealDate.prototype;
        const env = {
          Date: FakeDate, clock,
          window: {location: {search: "?view=lights", origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=lights"},
                   scrollY: 0, scrollTo(){}, innerWidth: 1280, innerHeight: 800, addEventListener(){}, requestAnimationFrame(){}},
          document: {documentElement: el("html"), body: el("body"), getElementById: (id) => id === "wall" ? root : null,
                     createElement: (t) => el(t), createElementNS: (ns, t) => el(t), createTextNode: (t) => t,
                     querySelector: () => null, querySelectorAll: () => [], addEventListener(){}},
          location: {search: "?view=lights", origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=lights", replace(){}},
          URLSearchParams, Intl, localStorage: {getItem: () => null, setItem(){}},
          matchMedia: () => ({matches: false}),
          fetch: () => new Promise(() => {}), setInterval(){}, setTimeout(){}, clearTimeout(){},
          performance: {now: () => 0}, assert
        };
        env.globalThis = env;
        env.window.document = env.document;
        vm.createContext(env);
        vm.runInContext(fs.readFileSync(dir + "/wall-cards.js", "utf8"), env);
        const code = fs.readFileSync(dir + "/wall-page.js", "utf8");
        const hook = `
          W = adapt({
            now: 1764500000, seconds: 60, late: 180, stale: 600, zone: "UTC",
            kinds: {}, areas: [], conds: [],
            feeds: {"sw:fleet": {name: "SolarWinds", state: "ok", asof: 1764499980, late: 180, stale: 600}},
            lights_grid: {
              mode: "matrix",
              feed: {state: "ok", asof: 1764499980, stale: false, mins: 0, late: 180, stale_s: 600, valid_until: 1764500160},
              sites: [{id: "SITEA", code: "SITEA", label: "SITEA", down: 0, warn: 0}],
              services: [{id: "mail", name: "Mail", pri: 1, down: 0, warn: 0,
                          cells: {SITEA: {status: "up", valid_until: 1764500050, counts: {up: 1, down: 0, warn: 0, total: 1}, nodes: []}}}],
              stats: {up: 1, down: 0, warn: 0, stale: 0, gray: 0, total: 1, total_nodes: 1},
              not_up: [], not_up_total: 0, warnings: []
            },
            vmware: {hosts: [], clusters: [], datastores: [], vcenters: [], hot: [], building: [], excluded: []},
            storage: {nodes: [0, 0], smRel: 0, ran: {}, excluded: []}
          });
          // Advance past the sole up cell's valid_until (while feed is still within late)
          clock.ms = 1764500060 * 1000;
          const out1 = []; lLightsMatrix(W.lights_grid, out1);
          const t1 = JSON.stringify(out1);
          assert(!t1.includes("All monitored service nodes are up"), "Lights still said all service nodes are up after sole cell expired: " + t1);
          assert(t1.includes("Data not current"), "Expected Data not current in Not up panel: " + t1);
        })();`;
        vm.runInContext(code.replace(/\}\)\(\);\s*$/, () => hook), env);
        """
        res = subprocess.run(["node", "-e", js_test, os.path.join(FILES, "static")],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_p2_8_services_issues_only_expires_past_node_deadlines_on_hung_refresh(self):
        if not shutil.which("node"):
            self.skipTest("no node")
        js_test = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const dir = process.argv[1];
        function el(tag, cls, children, attrs) {
          return {tag, className: cls || "", attrs: attrs || {}, children: (children || []).filter(x => x != null),
            style: {}, classList: {add(){}, remove(){}, toggle(){}},
            get firstChild() { return this.children[0] || null; },
            appendChild(x) { this.children.push(x); },
            removeChild(x) { const i = this.children.indexOf(x); if (i >= 0) this.children.splice(i, 1); },
            setAttribute(k, v) { this.attrs[k] = v; }, getAttribute(k) { return this.attrs[k] || ""; },
            addEventListener(){}};
        }
        const root = el("div");
        const clock = {ms: 1764500000 * 1000};
        const RealDate = Date;
        function FakeDate(...a) { return a.length ? new RealDate(...a) : new RealDate(clock.ms); }
        FakeDate.now = () => clock.ms;
        FakeDate.UTC = RealDate.UTC; FakeDate.parse = RealDate.parse; FakeDate.prototype = RealDate.prototype;
        const env = {
          Date: FakeDate, clock,
          window: {}, document: {documentElement: el("html"), body: el("body"),
            createElement: (t) => el(t), createElementNS: (ns, t) => el(t), createTextNode: (t) => t,
            getElementById: () => null, querySelector: () => null, addEventListener(){}},
          location: {origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=services"},
          localStorage: {getItem: () => null, setItem(){}},
          fetch: () => new Promise(() => {}), setInterval(){}, clearInterval(){}, setTimeout(){}, clearTimeout(){}, assert
        };
        vm.createContext(env);
        vm.runInContext(fs.readFileSync(dir + "/wall-cards.js", "utf8"), env);
        const code = fs.readFileSync(dir + "/wall-services.js", "utf8");
        const hook = `
          ST.root = root;
          ST.api = {src: "/api/wall", NOW: () => clock.ms};
          ST.filter = "problems";
          ST.data = {
            enclave: "SITEA",
            feed: {state: "ok", stale: false, asof: 1764499980, late: 180, stale_s: 600, valid_until: 1764500160, mins: 0, why: ""},
            incomplete: [],
            summary: {up: 1, warn: 0, down: 0, unmgd: 0, stale: 0, total: 1},
            services: [
              {id: "mail", name: "Mail", pri: 1, counts: {up: 1, warn: 0, down: 0, unmgd: 0, stale: 0, total: 1},
               nodes: [
                 {key: "mail:1", nid: "1", svcId: "mail", svcName: "Mail", site: "SITEA", name: "SITEA-EX01", ip: "192.0.2.10", status: "up", raw_status: "up", managed: true, why: "Up", vm: "", model: "Dell", valid_until: 1764500050}
               ]}
            ],
            network: {id: "net", name: "Network equipment", counts: {total: 0}, nodes: []}
          };
          renderBoard();
          const t0 = JSON.stringify(root);
          assert(t0.includes("All monitored services are healthy"), "Expected healthy before deadline: " + t0);

          // Advance past every node's deadline while refreshes are hung
          clock.ms = 1764500060 * 1000;
          renderBoard();
          const t1 = JSON.stringify(root);
          assert(!t1.includes("All monitored services are healthy"), "Issues only still reported healthy past node deadline: " + t1);
          assert(t1.includes("Mail"), "Expected expired service row in Issues only: " + t1);
        })();`;
        vm.runInContext(code.replace(/\}\)\(\);\s*$/, () => hook), Object.assign(env, {root}));
        """
        res = subprocess.run(["node", "-e", js_test, os.path.join(FILES, "static")],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_r3_1_cached_netlive_never_turns_lights_all_healthy_on_fleet_switch_expiry(self):
        if not shutil.which("node"):
            self.skipTest("no node")
        import types
        import wall_health as wh

        # 1) Python HealthBoard._swis_fallback marks NetLive fallback cached-only (never green)
        fake_netlive = types.SimpleNamespace(
            lock=threading.Lock(),
            stale="",
            read_at=NOW - 10,
            raw={
                "read_at": NOW - 10,
                "url": "https://swis.corp.example.mil:17774",
                "nodes": [{"id": 1, "name": "SITEA-SW01", "ip": "192.0.2.50", "status_code": 1, "status_text": "Up", "unmanaged": False}],
                "interfaces": [],
                "connections": [],
                "topology": "",
                "topology_ok": False,
                "cut": False,
            },
        )
        cfg = types.SimpleNamespace(
            path="/portal/", wall_health_opts={}, wall_opts={}, netmap_opts={},
            wall_enclave="SITEA", wall_title="Ops", ad=False, netmap=False, netmap_why="",
            site_map=True, wall=True, report_db=None, health_swis_url="", swis_url="",
            swis_user="", swis_password="",
        )
        hb = wh.HealthBoard(cfg, None, ad_db=None, reader=None, netlive=fake_netlive)
        hm = hb.health_model(now=NOW)
        self.assertTrue(hm["cached"])
        self.assertEqual(hm["state"], "stale")
        sw_feed = next(f for f in hm["feeds"] if f["id"] == "swis")
        self.assertTrue(sw_feed["cached"])
        self.assertEqual(sw_feed["fresh"], "stale")
        wall_res = {"feeds": {}, "areas": [], "conds": []}
        wh.extend_wall(wall_res, hm)
        self.assertTrue(wall_res["feeds"]["sw:health"]["cached"])
        self.assertEqual(wall_res["feeds"]["sw:health"]["fresh"], "stale")

        # 2) JS Lights panel: before Health polls (cached NetLive), expiring fleet down switch must go NOT CURRENT, never ALL HEALTHY
        js_test = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const dir = process.argv[1];
        function el(tag, cls, children, attrs) {
          return {tag, cls: cls || "", attrs: attrs || {}, children: (children || []).filter(x => x != null),
            style: {}, classList: {add(){}, remove(){}, toggle(){}, contains(){ return false; }},
            appendChild(x) { this.children.push(x); }, removeChild() {},
            setAttribute(k, v) { this.attrs[k] = v; }, getAttribute(k) { return this.attrs[k] || null; },
            addEventListener(){}, querySelector(){ return null; }, querySelectorAll(){ return []; }};
        }
        const root = el("div", "", [], {"data-src": "/api/wall", "data-test": "1", "data-view": "lights"});
        const clock = {ms: 1764500000 * 1000};
        const RealDate = Date;
        function FakeDate(...a) { return a.length ? new RealDate(...a) : new RealDate(clock.ms); }
        FakeDate.now = () => clock.ms;
        FakeDate.UTC = RealDate.UTC; FakeDate.parse = RealDate.parse; FakeDate.prototype = RealDate.prototype;
        const env = {
          Date: FakeDate, clock,
          window: {location: {search: "?view=lights", origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=lights"},
                   scrollY: 0, scrollTo(){}, innerWidth: 1280, innerHeight: 800, addEventListener(){}, requestAnimationFrame(){}},
          document: {documentElement: el("html"), body: el("body"), getElementById: (id) => id === "wall" ? root : null,
                     createElement: (t) => el(t), createElementNS: (ns, t) => el(t), createTextNode: (t) => t,
                     querySelector: () => null, querySelectorAll: () => [], addEventListener(){}},
          location: {search: "?view=lights", origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=lights", replace(){}},
          URLSearchParams, Intl, localStorage: {getItem: () => null, setItem(){}},
          matchMedia: () => ({matches: false}),
          fetch: () => new Promise(() => {}), setInterval(){}, setTimeout(){}, clearTimeout(){},
          performance: {now: () => 0}, assert
        };
        env.globalThis = env;
        env.window.document = env.document;
        vm.createContext(env);
        vm.runInContext(fs.readFileSync(dir + "/wall-cards.js", "utf8"), env);
        const code = fs.readFileSync(dir + "/wall-page.js", "utf8");
        const hook = `
          W = adapt({
            now: 1764500000, seconds: 60, late: 180, stale: 600, zone: "UTC",
            kinds: {}, areas: [], conds: [],
            feeds: {
              "sw:fleet": {name: "SolarWinds", state: "ok", asof: 1764499985, late: 180, stale: 600},
              "sw:health": {name: "SolarWinds SWIS", state: "ok", asof: 1764499985, fresh: "ok", late: 180, stale: 600}
            },
            health: {state: "ok", kpis: [], net_panel: {crit: 0, warn: 0, worst: null}, ad_panel: {crit: 0, warn: 0, worst: null}},
            lights_grid: {
              mode: "matrix",
              feed: {state: "ok", asof: 1764499985, stale: false, late: 180, stale_s: 600, valid_until: 1764500165},
              services: [], sites: [], not_up: [],
              network_summary: {
                status: "down", total: 1, up: 0, down: 1, warn: 0, unmgd: 0, stale: 0, valid_until: 1764500030,
                nodes: [{name: "SITEA-SW01", ip: "192.0.2.50", status: "down", why: "Down", mins_ago: 5, valid_until: 1764500030}],
                worst: {name: "SITEA-SW01", ip: "192.0.2.50", status: "down", why: "Down"}
              }
            },
            vmware: {hosts: [], clusters: [], datastores: [], vcenters: [], hot: [], building: [], excluded: []},
            storage: {nodes: [0, 0], smRel: 0, ran: {}, excluded: []}
          });
          const sig0 = freshSig();
          const t0 = JSON.stringify(lHealthSplitPanels(W.lights_grid));
          assert(t0.includes("1 DOWN"), "Expected 1 DOWN before switch expiry: " + t0);

          // Advance past fleet switch valid_until (while cached NetLive sw:health is still within late)
          clock.ms = 1764500040 * 1000;
          const sig1 = freshSig();
          assert.notStrictEqual(sig1, sig0, "freshSig must change when fleet switch expires");
          const t1 = JSON.stringify(lHealthSplitPanels(W.lights_grid));
          assert(!t1.includes("ALL HEALTHY"), "Cached NetLive turned expired switch into ALL HEALTHY: " + t1);
          assert(t1.includes("NOT CURRENT"), "Expected NOT CURRENT after switch verdict expired: " + t1);
        })();`;
        vm.runInContext(code.replace(/\}\)\(\);\s*$/, () => hook), env);
        """
        res = subprocess.run(["node", "-e", js_test, os.path.join(FILES, "static")],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_r3_2_topology_only_truncation_marks_sw_cut_and_network_banner_incomplete(self):
        if not shutil.which("node"):
            self.skipTest("no node")
        import wall_health as wh

        swis_snap = {
            "nodes": [
                {"id": 1, "name": "SITEA-RTR01", "ip": "192.0.2.1", "status_code": 1, "status_text": "Up",
                 "unmanaged": False, "last_sync": NOW - 15, "resp": 5, "loss": 0, "location": "SITEA"},
            ],
            "connections": [[1, 10, 1, 11]],
            "topology": "Orion.TopologyConnections",
            "topology_ok": False,
            "volumes": [], "volumes_read": False,
            "interfaces": [], "interfaces_read": False,
            "groups": {},
            "not_read": {"topology": "topology links cut at 10000 rows"},
            "cut": False,
        }
        hm = wh.build_health_model(
            swis_snap, {"state": "ok", "asof": NOW - 15, "why": ""},
            None, {"state": "never", "asof": None, "why": ""},
            wh.health_opts({}), wh.HealthTracker(), NOW,
        )
        self.assertTrue(hm["cut"], "Topology-only truncation must set hm['cut']=True")
        self.assertEqual(hm["state"], "stale")
        nodes_kpi = next(k for k in hm["kpis"] if k["id"] == "nodes")
        self.assertEqual(nodes_kpi["state"], "stale")

        js_test = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const [dir, input] = process.argv.slice(1);
        const doc = JSON.parse(input);
        function el(tag, cls, children, attrs) {
          return {tag, cls: cls || "", attrs: attrs || {}, children: (children || []).filter(x => x != null),
            style: {}, classList: {add(){}, remove(){}, toggle(){}},
            appendChild(x) { this.children.push(x); }, removeChild() {},
            setAttribute(k, v) { this.attrs[k] = v; }, getAttribute(k) { return this.attrs[k] || ""; },
            addEventListener(){}};
        }
        const stage = el("div");
        const env = {
          window: {}, document: {documentElement: el("html"), body: el("body"),
            createElement: (t) => el(t), createElementNS: (ns, t) => el(t), createTextNode: (t) => t,
            getElementById: () => null, querySelector: () => null, addEventListener(){}},
          location: {origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=network"},
          fetch: () => new Promise(() => {}), setInterval(){}, clearInterval(){}, setTimeout(){}, clearTimeout(){}, assert
        };
        vm.createContext(env);
        vm.runInContext(fs.readFileSync(dir + "/wall-cards.js", "utf8"), env);
        const code = fs.readFileSync(dir + "/wall-health.js", "utf8");
        vm.runInContext(code.replace(/\}\)\(\);\s*$/, () => "ST.stage = stage; ST.viewMode = 'net'; ST.data = doc; draw();\n})();"), Object.assign(env, {stage, doc}));
        const txt = JSON.stringify(stage);
        assert(!txt.includes("wh-ban ok"), "Topology-only truncation produced green Network banner: " + txt);
        assert(txt.includes("wh-ban stale"), "Expected grey Network banner for truncated topology: " + txt);
        assert(txt.includes("INCOMPLETE"), "Expected INCOMPLETE tag for truncated topology: " + txt);
        """
        res = subprocess.run(["node", "-e", js_test, os.path.join(FILES, "static"), json.dumps(hm)],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_r3_3_volumes_truncation_keeps_fresh_confirmed_down_switch_red_not_grey(self):
        if not shutil.which("node"):
            self.skipTest("no node")
        import wall_health as wh

        swis_snap = {
            "read_at": NOW - 15,
            "nodes": [
                {"id": 1, "name": "SITEA-SW01", "ip": "192.0.2.1", "status_code": 2, "status_text": "Down",
                 "unmanaged": False, "last_sync": NOW - 15, "resp": -1, "loss": 100, "location": "SITEA", "wm": [38.9, -77.0]},
                {"id": 2, "name": "SITEB-SW01", "ip": "192.0.2.2", "status_code": 1, "status_text": "Up",
                 "unmanaged": False, "last_sync": NOW - 15, "resp": 5, "loss": 0, "location": "SITEB", "wm": [50.1, 8.6]},
            ],
            "connections": [], "interfaces": [], "interfaces_read": False,
            "volumes": [{"id": 10, "node_id": 2, "caption": "/", "pct": 40.0, "status": 1}],
            "volumes_read": True, "volumes_cut": True,
            "groups": {},
            "not_read": {"volumes_cut": "volume list cut at 4000 rows"},
            "cut": False,
        }
        # 1) Site map: xa01 has freshly confirmed down switch -> MUST stay crit (RED); xb02 has no down -> stale (grey/incomplete)
        sm_snap = dict(swis_snap, nodes=[
            {"id": 1, "name": "npxa01sw01", "ip": "192.0.2.1", "status_code": 2, "status_text": "Down",
             "unmanaged": False, "last_sync": NOW - 15, "resp": -1, "loss": 100},
            {"id": 2, "name": "npxb02sw01", "ip": "192.0.2.2", "status_code": 1, "status_text": "Up",
             "unmanaged": False, "last_sync": NOW - 15, "resp": 5, "loss": 0},
        ])
        sm = wh.build_sitemap(
            sm_snap, {"state": "ok", "asof": NOW - 15, "why": ""},
            wh.health_opts({}), wh.HealthTracker(), NOW,
            site_map_coords={"xa01": [38.9, -77.0], "xb02": [50.1, 8.6]},
        )
        by_site = {s["id"]: s for s in sm["sites"]}
        self.assertTrue(sm["cut"])
        self.assertEqual(by_site["xa01"]["status"], "crit", "Volume truncation turned a site with a fresh down switch grey")
        self.assertEqual(by_site["xb02"]["status"], "stale", "Volume truncation left an unaffected site green")
        self.assertEqual(sm["state"], "crit")

        # 2) Health model (2 polls to confirm down): confirmed down switch stays crit (RED) even with volumes truncated
        tr = wh.HealthTracker()
        wh.build_health_model(swis_snap, {"state": "ok", "asof": NOW - 75, "why": ""}, None, {"state": "never"}, wh.health_opts({"down_polls": 2}), tr, NOW - 60)
        hm = wh.build_health_model(swis_snap, {"state": "ok", "asof": NOW - 15, "why": ""}, None, {"state": "never"}, wh.health_opts({"down_polls": 2}), tr, NOW)
        self.assertTrue(hm["cut"])
        self.assertEqual(hm["state"], "crit")
        nodes_kpi = next(k for k in hm["kpis"] if k["id"] == "nodes")
        cap_kpi = next(k for k in hm["kpis"] if k["id"] == "capacity")
        self.assertEqual(nodes_kpi["state"], "crit", "Volume truncation greyed nodes KPI despite fresh down switch")
        self.assertEqual(cap_kpi["state"], "stale", "Truncated volumes KPI must not be green")

    def test_r3_4_hung_refresh_network_only_switch_expires_via_services_timer(self):
        if not shutil.which("node"):
            self.skipTest("no node")
        js_test = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const dir = process.argv[1];
        function el(tag, cls, children, attrs) {
          return {tag, className: cls || "", attrs: attrs || {}, children: (children || []).filter(x => x != null),
            style: {}, classList: {add(){}, remove(){}, toggle(){}},
            get firstChild() { return this.children[0] || null; },
            appendChild(x) { this.children.push(x); },
            removeChild(x) { const i = this.children.indexOf(x); if (i >= 0) this.children.splice(i, 1); },
            setAttribute(k, v) { this.attrs[k] = v; }, getAttribute(k) { return this.attrs[k] || ""; },
            addEventListener(){}};
        }
        const stage = el("div");
        const clock = {ms: 1764500000 * 1000};
        const RealDate = Date;
        function FakeDate(...a) { return a.length ? new RealDate(...a) : new RealDate(clock.ms); }
        FakeDate.now = () => clock.ms;
        FakeDate.UTC = RealDate.UTC; FakeDate.parse = RealDate.parse; FakeDate.prototype = RealDate.prototype;
        const intervals = [];
        const env = {
          Date: FakeDate, clock,
          window: {}, document: {documentElement: el("html"), body: el("body"),
            createElement: (t) => el(t), createElementNS: (ns, t) => el(t), createTextNode: (t) => t,
            getElementById: () => null, querySelector: () => null, addEventListener(){}},
          location: {origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=services"},
          localStorage: {getItem: () => null, setItem(){}},
          fetch: () => new Promise(() => {}),
          setInterval(fn, ms) { intervals.push({fn, ms}); return intervals.length; },
          clearInterval(){}, setTimeout(){}, clearTimeout(){}, assert
        };
        vm.createContext(env);
        vm.runInContext(fs.readFileSync(dir + "/wall-cards.js", "utf8"), env);
        const code = fs.readFileSync(dir + "/wall-services.js", "utf8");
        const hook = `
          ST.netExpanded = true;
          render({src: "/api/wall", NOW: () => clock.ms}, stage);
          ST.data = {
            enclave: "SITEA",
            feed: {state: "ok", stale: false, asof: 1764499980, late: 180, stale_s: 600, valid_until: 1764500160, mins: 0, why: ""},
            incomplete: [],
            summary: {up: 1, warn: 0, down: 0, unmgd: 0, stale: 0, total: 1},
            services: [
              {id: "mail", name: "Mail", pri: 1, counts: {up: 1, warn: 0, down: 0, unmgd: 0, stale: 0, total: 1},
               nodes: [
                 {key: "mail:1", nid: "1", svcId: "mail", svcName: "Mail", site: "SITEA", name: "SITEA-EX01", ip: "192.0.2.10", status: "up", raw_status: "up", managed: true, why: "Up", vm: "", model: "Dell", valid_until: 1764500150}
               ]}
            ],
            network: {
              id: "net", name: "Network equipment",
              counts: {up: 1, warn: 0, down: 0, unmgd: 0, stale: 0, total: 1},
              nodes: [
                {key: "net:9", nid: "9", svcId: "net", svcName: "Network equipment", site: "SITEA", name: "SITEA-SW01", ip: "192.0.2.50", status: "up", raw_status: "up", managed: true, why: "Up", vm: "", model: "Catalyst", valid_until: 1764500040}
              ]
            }
          };
          renderBoard();
          const t0 = JSON.stringify(ST.root);
          assert(t0.includes("SITEA-SW01") && t0.includes('data-key":"net:9","data-status":"up"') || t0.includes('"data-key":"net:9","data-status":"up"'), "Expected green switch before deadline: " + t0);

          // Advance past network-only switch deadline while service member & feed remain valid and refresh hangs
          clock.ms = 1764500050 * 1000;
          const tick = intervals.find(x => x.ms === 2000);
          assert(tick, "Expected 2s freshness tickTimer");
          tick.fn();
          const t1 = JSON.stringify(ST.root);
          assert(!t1.includes('"data-key":"net:9","data-status":"up"'), "Network-only switch stayed green past deadline during hung refresh: " + t1);
          assert(t1.includes('"data-key":"net:9","data-status":"stale"'), "Expected network-only switch to turn stale on timer tick: " + t1);
        })();`;
        vm.runInContext(code.replace(/\}\)\(\);\s*$/, () => hook), Object.assign(env, {stage, intervals}));
        """
        res = subprocess.run(["node", "-e", js_test, os.path.join(FILES, "static")],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_r3_5_monitored_photon_appliance_via_vcenter_guest_os_not_in_not_in_vc(self):
        import wall_fleet as wf
        sync = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - 20))
        snap = {
            "state": "ok", "why": "", "at": NOW - 15,
            "nodes": [
                # Monitored in SolarWinds as generic VMware Virtual Platform (matches vm_match, does NOT match vm_exclude on SolarWinds fields)
                {"NodeID": 1, "Caption": "mgmt01", "DNS": "mgmt01.corp.example.mil", "IPAddress": "192.0.2.250",
                 "Status": 1, "StatusDescription": "Node status is Up.", "Vendor": "VMware, Inc.",
                 "MachineType": "VMware Virtual Platform", "ResponseTime": 3, "PercentLoss": 0, "UnManaged": False,
                 "LastSync": sync, "_read_at": NOW - 15},
                {"NodeID": 2, "Caption": "SITEA-APP01", "DNS": "sitea-app01.corp.example.mil", "IPAddress": "192.0.2.10",
                 "Status": 1, "StatusDescription": "Node status is Up.", "Vendor": "VMware, Inc.",
                 "MachineType": "VMware Virtual Platform", "ResponseTime": 4, "PercentLoss": 0, "UnManaged": False,
                 "LastSync": sync, "_read_at": NOW - 15},
            ],
            "cut": False, "notes": [],
            "groups": {"list": [[10, "svc_Core", 1], [11, "loc_SITEA", 1]],
                       "members": {"1": [10, 11], "2": [10, 11]}, "cut": False},
            "groups_at": NOW - 15, "groups_why": "",
        }
        view = {"sources": {"vcenter:vc01.corp.example.mil": {
            "kind": "vcenter", "name": "vc01.corp.example.mil", "state": "ok", "at": NOW - 10,
            "snap": {"vms": [
                {"id": "vm-1", "name": "mgmt01", "guest": "mgmt01.corp.example.mil", "ip": ["192.0.2.250"],
                 "power": "poweredOn", "heartbeat": "green", "template": False, "host": "sitea-esx01.corp.example.mil",
                 "guest_os": "VMware Photon OS (64-bit)", "guest_id": "vmwarePhoton64Guest"},
                {"id": "vm-2", "name": "SITEA-APP01", "guest": "sitea-app01.corp.example.mil", "ip": ["192.0.2.10"],
                 "power": "poweredOn", "heartbeat": "green", "template": False, "host": "sitea-esx01.corp.example.mil",
                 "guest_os": "Red Hat Enterprise Linux 9 (64-bit)", "guest_id": "rhel9_64Guest"},
            ]}}}}
        opts = wf.opts_of({})[0]
        fm = wf.model(snap, view, opts, NOW)
        by_name = {r[1]: r for r in fm["nodes"]}
        self.assertEqual(fm["cmp"]["matched"], 1)
        self.assertEqual(fm["cmp"]["vc_only"], 0)
        self.assertEqual(fm["cmp"]["not_in_vc"], 0, "Monitored Photon appliance appeared under SolarWinds VMs not found in vCenter")
        self.assertNotIn("mgmt01", fm["cmp"]["not_in_vc_names"])
        self.assertEqual(by_name["mgmt01"][9], "")
        self.assertNotIn("n", by_name["mgmt01"][12])

    def test_r3_6_vcenter_fqdn_does_not_hide_unrelated_workload_with_same_short_name(self):
        import wall_fleet as wf
        sync = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - 20))
        snap = {
            "state": "ok", "why": "", "at": NOW - 15,
            "nodes": [
                {"NodeID": 1, "Caption": "vc01.lab.example", "DNS": "vc01.lab.example", "IPAddress": "192.0.2.99",
                 "Status": 1, "StatusDescription": "Node status is Up.", "Vendor": "VMware, Inc.",
                 "MachineType": "VMware Virtual Platform", "ResponseTime": 4, "PercentLoss": 0, "UnManaged": False,
                 "LastSync": sync, "_read_at": NOW - 15},
            ],
            "cut": False, "notes": [],
            "groups": {"list": [[10, "svc_Lab", 1], [11, "loc_SITEA", 1]],
                       "members": {"1": [10, 11]}, "cut": False},
            "groups_at": NOW - 15, "groups_why": "",
        }
        view = {"sources": {"vcenter:vc01.prod.example": {
            "kind": "vcenter", "name": "vc01.prod.example", "state": "ok", "at": NOW - 10,
            "snap": {"vms": [
                # Real vCenter appliance (exact FQDN match) -> excluded
                {"id": "vm-vc", "name": "vc01.prod.example", "guest": "vc01.prod.example", "ip": ["192.0.2.50"],
                 "power": "poweredOn", "heartbeat": "green", "template": False, "host": "esx01.prod.example"},
                # Unrelated workload sharing only short-name prefix 'vc01' -> MUST remain in VM inventory
                {"id": "vm-lab", "name": "vc01.lab.example", "guest": "vc01.lab.example", "ip": ["192.0.2.99"],
                 "power": "poweredOn", "heartbeat": "green", "template": False, "host": "esx01.prod.example",
                 "guest_os": "Red Hat Enterprise Linux 9 (64-bit)"},
            ]}}}}
        opts = wf.opts_of({})[0]
        fm = wf.model(snap, view, opts, NOW)
        by_name = {r[1]: r for r in fm["nodes"]}
        self.assertEqual(fm["cmp"]["matched"], 1, "vCenter vc01.prod.example hid unrelated workload vc01.lab.example")
        self.assertEqual(fm["cmp"]["not_in_vc"], 0)
        self.assertEqual(fm["cmp"]["vc_only"], 0)
        self.assertEqual(by_name["vc01.lab.example"][9], "1")
        self.assertNotIn("vc01.prod.example", by_name)

    def test_r3_7_two_down_members_lights_recomputes_from_two_to_one_when_first_expires(self):
        if not shutil.which("node"):
            self.skipTest("no node")
        fleet = {
            "now": NOW, "seconds": 60,
            "feed": {"ok": True, "state": "ok", "asof": NOW - 15, "late": 180, "stale": 600, "why": ""},
            "poll_stale": 900, "incomplete": [], "hosts": [""], "models": ["Dell"], "vcs": [],
            "groups": [["svc_Database", "g", None, {"down": 2, "warn": 0, "up": 0}],
                       ["loc_SITEA", "g", None, {"down": 2, "warn": 0, "up": 0}]],
            "all_groups": {"names": ["svc_Database", "loc_SITEA"], "by_node": {"n:1": [0, 1], "n:2": [0, 1]},
                           "at": NOW - 15, "stale": False, "cut": False},
            "nodes": [
                # First down member expires at NOW + 30
                [0, "SITEA-DB01", "192.0.2.11", "d", -1, 100, NOW - 600, True, "Down", "", 0, -1, "", "n:1", [], NOW - 870, "Down", 0, "down", NOW + 30],
                # Second down member stays valid until NOW + 120
                [0, "SITEA-DB02", "192.0.2.12", "d", -1, 100, NOW - 300, True, "Down", "", 0, -1, "", "n:2", [], NOW - 780, "Down", 0, "down", NOW + 120],
            ],
        }
        opts = {"service_from": "group:svc_*", "site_from": "group:loc_*"}
        lg0 = wm.build_lights_grid({}, fleet, None, opts, NOW)
        cell0 = lg0["services"][0]["cells"]["SITEA"]
        self.assertEqual(cell0["status"], "down")
        self.assertEqual(cell0["counts"]["down"], 2)
        self.assertEqual(cell0["next_change_at"], NOW + 30)
        self.assertEqual(len(lg0["not_up"]), 2)
        self.assertTrue(all(x.get("valid_until") is not None for x in lg0["not_up"]))

        # Python recomputation at NOW + 40: 1 down, 1 stale, cell still down
        lg_later = wm.build_lights_grid({}, fleet, None, opts, NOW + 40)
        cell_later = lg_later["services"][0]["cells"]["SITEA"]
        self.assertEqual(cell_later["status"], "down")
        self.assertEqual(cell_later["counts"]["down"], 1)
        self.assertEqual(cell_later["counts"]["stale"], 1)

        # JS client-side expiration of the same lg0 payload as clock advances past NOW + 30
        js_test = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const [dir, lgJson] = process.argv.slice(1);
        const lg0 = JSON.parse(lgJson);
        function el(tag, cls, children, attrs) {
          return {tag, cls: cls || "", attrs: attrs || {}, children: (children || []).filter(x => x != null),
            style: {}, classList: {add(){}, remove(){}, toggle(){}, contains(){ return false; }},
            appendChild(x) { this.children.push(x); }, removeChild() {},
            setAttribute(k, v) { this.attrs[k] = v; }, getAttribute(k) { return this.attrs[k] || null; },
            addEventListener(){}, querySelector(){ return null; }, querySelectorAll(){ return []; }};
        }
        const root = el("div", "", [], {"data-src": "/api/wall", "data-test": "1", "data-view": "lights"});
        const clock = {ms: 1764500000 * 1000};
        const RealDate = Date;
        function FakeDate(...a) { return a.length ? new RealDate(...a) : new RealDate(clock.ms); }
        FakeDate.now = () => clock.ms;
        FakeDate.UTC = RealDate.UTC; FakeDate.parse = RealDate.parse; FakeDate.prototype = RealDate.prototype;
        const env = {
          Date: FakeDate, clock, lg0,
          window: {location: {search: "?view=lights", origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=lights"},
                   scrollY: 0, scrollTo(){}, innerWidth: 1280, innerHeight: 800, addEventListener(){}, requestAnimationFrame(){}},
          document: {documentElement: el("html"), body: el("body"), getElementById: (id) => id === "wall" ? root : null,
                     createElement: (t) => el(t), createElementNS: (ns, t) => el(t), createTextNode: (t) => t,
                     querySelector: () => null, querySelectorAll: () => [], addEventListener(){}},
          location: {search: "?view=lights", origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=lights", replace(){}},
          URLSearchParams, Intl, localStorage: {getItem: () => null, setItem(){}},
          matchMedia: () => ({matches: false}),
          fetch: () => new Promise(() => {}), setInterval(){}, setTimeout(){}, clearTimeout(){},
          performance: {now: () => 0}, assert
        };
        env.globalThis = env;
        env.window.document = env.document;
        vm.createContext(env);
        vm.runInContext(fs.readFileSync(dir + "/wall-cards.js", "utf8"), env);
        const code = fs.readFileSync(dir + "/wall-page.js", "utf8");
        const hook = `
          W = adapt({
            now: 1764500000, seconds: 60, late: 180, stale: 600, zone: "UTC",
            kinds: {}, areas: [], conds: [],
            feeds: {"sw:fleet": {name: "SolarWinds", state: "ok", asof: 1764499985, late: 180, stale: 600}},
            lights_grid: lg0,
            vmware: {hosts: [], clusters: [], datastores: [], vcenters: [], hot: [], building: [], excluded: []},
            storage: {nodes: [0, 0], smRel: 0, ran: {}, excluded: []}
          });
          const sig0 = freshSig();
          const out0 = []; lLightsMatrix(W.lights_grid, out0);
          const t0 = JSON.stringify(out0);
          assert(t0.includes("2✕"), "Expected 2✕ before first expiry: " + t0);
          assert(t0.includes("2↓"), "Expected 2↓ before first expiry: " + t0);
          assert(t0.includes("2 down"), "Expected 2 down in Not-up before first expiry: " + t0);

          // Advance past first down member's valid_until (NOW + 30); second still valid until NOW + 120
          clock.ms = 1764500040 * 1000;
          const sig1 = freshSig();
          assert.notStrictEqual(sig1, sig0, "freshSig must change when first of two down members expires");
          const out1 = []; lLightsMatrix(W.lights_grid, out1);
          const t1 = JSON.stringify(out1);
          assert(t1.includes("lmx-cell st-down"), "Cell must remain down while second down member is still valid: " + t1);
          assert(t1.includes("1✕") && !t1.includes("2✕"), "Cell count must recompute from 2✕ to 1✕: " + t1);
          assert(t1.includes("1↓") && !t1.includes("2↓"), "Row badge must recompute from 2↓ to 1↓: " + t1);
          assert(t1.includes("1D ") && !t1.includes("2D "), "Site header must recompute from 2D to 1D: " + t1);
          assert(t1.includes("1 down") && !t1.includes("2 down"), "Not-up panel must recompute from 2 down to 1 down: " + t1);

          // Advance past second down member's valid_until (NOW + 120) -> cell turns stale
          clock.ms = 1764500130 * 1000;
          const out2 = []; lLightsMatrix(W.lights_grid, out2);
          const t2 = JSON.stringify(out2);
          assert(!t2.includes("lmx-cell st-down"), "Cell must not stay down after both down verdicts expire: " + t2);
          assert(t2.includes("lmx-cell st-stale"), "Cell must be stale after both down verdicts expire: " + t2);
        })();`;
        vm.runInContext(code.replace(/\}\)\(\);\s*$/, () => hook), env);
        """
        res = subprocess.run(["node", "-e", js_test, os.path.join(FILES, "static"), json.dumps(lg0)],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_r3_8_workload_annotated_migrated_from_vcenter_remains_in_vm_inventory(self):
        import wall_fleet as wf
        sync = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - 20))
        snap = {
            "state": "ok", "why": "", "at": NOW - 15,
            "nodes": [
                {"NodeID": 1, "Caption": "SITEA-APP05", "DNS": "sitea-app05.corp.example.mil", "IPAddress": "192.0.2.55",
                 "Status": 1, "StatusDescription": "Node status is Up.", "Vendor": "VMware, Inc.",
                 "MachineType": "VMware Virtual Platform", "ResponseTime": 4, "PercentLoss": 0, "UnManaged": False,
                 "LastSync": sync, "_read_at": NOW - 15},
            ],
            "cut": False, "notes": [],
            "groups": {"list": [[10, "svc_App", 1], [11, "loc_SITEA", 1]],
                       "members": {"1": [10, 11]}, "cut": False},
            "groups_at": NOW - 15, "groups_why": "",
        }
        view = {"sources": {"vcenter:vc01.corp.example.mil": {
            "kind": "vcenter", "name": "vc01.corp.example.mil", "state": "ok", "at": NOW - 10,
            "snap": {"vms": [
                {"id": "vm-5", "name": "SITEA-APP05", "guest": "sitea-app05.corp.example.mil", "ip": ["192.0.2.55"],
                 "power": "poweredOn", "heartbeat": "green", "template": False, "host": "sitea-esx01.corp.example.mil",
                 "guest_os": "Red Hat Enterprise Linux 9 (64-bit)", "guest_id": "rhel9_64Guest",
                 "annotation": "migrated from vCenter", "notes": "legacy vCenter migration"},
                {"id": "vm-6", "name": "SITEA-APP06", "guest": "sitea-app06.corp.example.mil", "ip": ["192.0.2.56"],
                 "power": "poweredOn", "heartbeat": "green", "template": False, "host": "sitea-esx01.corp.example.mil",
                 "guest_os": "Red Hat Enterprise Linux 9 (64-bit)", "guest_id": "rhel9_64Guest",
                 "annotation": "migrated from vCenter"},
            ]}}}}
        opts = wf.opts_of({})[0]
        fm = wf.model(snap, view, opts, NOW)
        by_name = {r[1]: r for r in fm["nodes"]}
        self.assertEqual(fm["cmp"]["matched"], 1, "Workload annotated 'migrated from vCenter' disappeared from VM inventory")
        self.assertEqual(fm["cmp"]["not_in_vc"], 0)
        self.assertEqual(fm["cmp"]["vc_only"], 1, "Unmonitored workload annotated 'migrated from vCenter' disappeared from vCenter-only VMs")
        self.assertEqual(by_name["SITEA-APP05"][9], "1")
        self.assertIn("SITEA-APP06", by_name)

    def test_g4_1_photon_shared_secondary_ip_does_not_exclude_workload(self):
        import wall_fleet as wf
        sync = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - 20))
        snap = {
            "state": "ok", "why": "", "at": NOW - 15,
            "nodes": [
                {"NodeID": 1, "Caption": "mgmt01", "DNS": "mgmt01.corp.example.mil", "IPAddress": "192.0.2.250",
                 "Status": 1, "StatusDescription": "Node status is Up.", "Vendor": "VMware, Inc.",
                 "MachineType": "VMware Virtual Platform", "ResponseTime": 3, "PercentLoss": 0, "UnManaged": False,
                 "LastSync": sync, "_read_at": NOW - 15},
                {"NodeID": 2, "Caption": "SITEA-APP77", "DNS": "sitea-app77.corp.example.mil", "IPAddress": "192.0.2.77",
                 "Status": 1, "StatusDescription": "Node status is Up.", "Vendor": "VMware, Inc.",
                 "MachineType": "VMware Virtual Platform", "ResponseTime": 4, "PercentLoss": 0, "UnManaged": False,
                 "LastSync": sync, "_read_at": NOW - 15},
            ],
            "cut": False, "notes": [],
            "groups": {"list": [[10, "svc_App", 1], [11, "loc_SITEA", 1]],
                       "members": {"1": [10, 11], "2": [10, 11]}, "cut": False},
            "groups_at": NOW - 15, "groups_why": "",
        }
        view = {"sources": {"vcenter:vc01.corp.example.mil": {
            "kind": "vcenter", "name": "vc01.corp.example.mil", "state": "ok", "at": NOW - 10,
            "snap": {"vms": [
                # Photon appliance carries a secondary/VIP IP also present on SITEA-APP77
                {"id": "vm-photon", "name": "mgmt01", "guest": "mgmt01.corp.example.mil",
                 "ip": ["192.0.2.250", "192.0.2.77"],
                 "power": "poweredOn", "heartbeat": "green", "template": False, "host": "sitea-esx01.corp.example.mil",
                 "guest_os": "VMware Photon OS (64-bit)", "guest_id": "vmwarePhoton64Guest"},
                # Real workload sharing secondary IP 192.0.2.77 -> MUST stay in VM matching
                {"id": "vm-app77", "name": "SITEA-APP77", "guest": "sitea-app77.corp.example.mil",
                 "ip": ["192.0.2.77"],
                 "power": "poweredOn", "heartbeat": "green", "template": False, "host": "sitea-esx01.corp.example.mil",
                 "guest_os": "Red Hat Enterprise Linux 9 (64-bit)", "guest_id": "rhel9_64Guest"},
            ]}}}}
        opts = wf.opts_of({})[0]
        fm = wf.model(snap, view, opts, NOW)
        by_name = {r[1]: r for r in fm["nodes"]}
        self.assertEqual(fm["cmp"]["matched"], 1, "Shared secondary IP on Photon appliance excluded real workload")
        self.assertEqual(fm["cmp"]["not_in_vc"], 0)
        self.assertEqual(fm["cmp"]["vc_only"], 0)
        self.assertEqual(by_name["SITEA-APP77"][9], "1")
        self.assertEqual(by_name["mgmt01"][9], "")

    def test_g4_2_truncated_group_membership_keeps_fresh_down_switch_red_in_lights(self):
        if not shutil.which("node"):
            self.skipTest("no node")
        import wall_fleet as wf
        sync = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - 20))
        snap = {
            "state": "ok", "why": "", "at": NOW - 15,
            "nodes": [
                {"NodeID": 1, "Caption": "SITEA-APP01", "DNS": "sitea-app01.corp.example.mil", "IPAddress": "192.0.2.10",
                 "Status": 1, "StatusDescription": "Node status is Up.", "Vendor": "Dell Inc.", "MachineType": "PowerEdge R750",
                 "ResponseTime": 4, "PercentLoss": 0, "UnManaged": False, "LastSync": sync, "_read_at": NOW - 15},
                {"NodeID": 2, "Caption": "SITEA-SW01", "DNS": "sitea-sw01.corp.example.mil", "IPAddress": "192.0.2.50",
                 "Status": 2, "StatusDescription": "Node status is Down.", "Vendor": "Cisco", "MachineType": "Cisco Catalyst 9300",
                 "ResponseTime": -1, "PercentLoss": 100, "UnManaged": False, "LastSync": sync, "_read_at": NOW - 15},
                {"NodeID": 3, "Caption": "SITEA-SW02", "DNS": "sitea-sw02.corp.example.mil", "IPAddress": "192.0.2.51",
                 "Status": 1, "StatusDescription": "Node status is Up.", "Vendor": "Cisco", "MachineType": "Cisco Catalyst 9300",
                 "ResponseTime": 3, "PercentLoss": 0, "UnManaged": False, "LastSync": sync, "_read_at": NOW - 15},
            ],
            "cut": False, "notes": [],
            "groups": {"list": [[10, "svc_App", 1], [11, "loc_SITEA", 1]], "members": {"1": [10, 11]}, "cut": True},
            "groups_at": NOW - 15, "groups_why": "",
        }
        opts = wf.opts_of({})[0]
        fm = wf.model(snap, None, opts, NOW)
        lg = wm.build_lights_grid({}, fm, None, {"service_from": "group:svc_*", "site_from": "group:loc_*"}, NOW)
        self.assertTrue(lg["feed"]["mem_stale"])
        self.assertFalse(lg["feed"]["feed_stale"])
        self.assertEqual(lg["stats"]["up"], 0, "All-up cell must stay stale when group membership is truncated")
        self.assertEqual(lg["services"][0]["cells"]["SITEA"]["status"], "stale")
        self.assertEqual(lg["network_summary"]["status"], "down", "Fresh down Cisco switch was greyed by truncated group membership")
        self.assertEqual(lg["network_summary"]["down"], 1, "Lights reported zero network devices down under group truncation")

        js_test = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const [dir, lgJson] = process.argv.slice(1);
        const lg0 = JSON.parse(lgJson);
        function el(tag, cls, children, attrs) {
          return {tag, cls: cls || "", attrs: attrs || {}, children: (children || []).filter(x => x != null),
            style: {}, classList: {add(){}, remove(){}, toggle(){}, contains(){ return false; }},
            appendChild(x) { this.children.push(x); }, removeChild() {},
            setAttribute(k, v) { this.attrs[k] = v; }, getAttribute(k) { return this.attrs[k] || null; },
            addEventListener(){}, querySelector(){ return null; }, querySelectorAll(){ return []; }};
        }
        const root = el("div", "", [], {"data-src": "/api/wall", "data-test": "1", "data-view": "lights"});
        const clock = {ms: 1764500000 * 1000};
        const RealDate = Date;
        function FakeDate(...a) { return a.length ? new RealDate(...a) : new RealDate(clock.ms); }
        FakeDate.now = () => clock.ms;
        FakeDate.UTC = RealDate.UTC; FakeDate.parse = RealDate.parse; FakeDate.prototype = RealDate.prototype;
        const env = {
          Date: FakeDate, clock, lg0,
          window: {location: {search: "?view=lights", origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=lights"},
                   scrollY: 0, scrollTo(){}, innerWidth: 1280, innerHeight: 800, addEventListener(){}, requestAnimationFrame(){}},
          document: {documentElement: el("html"), body: el("body"), getElementById: (id) => id === "wall" ? root : null,
                     createElement: (t) => el(t), createElementNS: (ns, t) => el(t), createTextNode: (t) => t,
                     querySelector: () => null, querySelectorAll: () => [], addEventListener(){}},
          location: {search: "?view=lights", origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=lights", replace(){}},
          URLSearchParams, Intl, localStorage: {getItem: () => null, setItem(){}},
          matchMedia: () => ({matches: false}),
          fetch: () => new Promise(() => {}), setInterval(){}, setTimeout(){}, clearTimeout(){},
          performance: {now: () => 0}, assert
        };
        env.globalThis = env;
        env.window.document = env.document;
        vm.createContext(env);
        vm.runInContext(fs.readFileSync(dir + "/wall-cards.js", "utf8"), env);
        const code = fs.readFileSync(dir + "/wall-page.js", "utf8");
        const hook = `
          W = adapt({
            now: 1764500000, seconds: 60, late: 180, stale: 600, zone: "UTC",
            kinds: {}, areas: [], conds: [],
            feeds: {"sw:fleet": {name: "SolarWinds", state: "ok", asof: 1764499985, late: 180, stale: 600}},
            lights_grid: lg0,
            vmware: {hosts: [], clusters: [], datastores: [], vcenters: [], hot: [], building: [], excluded: []},
            storage: {nodes: [0, 0], smRel: 0, ran: {}, excluded: []}
          });
          const out0 = []; lLightsMatrix(W.lights_grid, out0);
          const t0 = JSON.stringify(out0);
          assert(t0.includes("1 DOWN"), "Expected Lights Network Health to show 1 DOWN despite truncated membership: " + t0);
          assert(t0.includes("lmx-cell st-stale") && !t0.includes("lmx-cell st-up"), "All-up service cell must remain grey under truncated membership: " + t0);
          assert(!t0.includes("ALL HEALTHY"), "Network panel must never show ALL HEALTHY under truncated membership: " + t0);

          // Advance past the feed/switch deadline -> must expire to NOT CURRENT
          clock.ms = 1764500200 * 1000;
          const out1 = []; lLightsMatrix(W.lights_grid, out1);
          const t1 = JSON.stringify(out1);
          assert(!t1.includes("1 DOWN"), "Expired switch must not stay 1 DOWN: " + t1);
          assert(t1.includes("NOT CURRENT"), "Expired switch must turn NOT CURRENT: " + t1);
        })();`;
        vm.runInContext(code.replace(/\}\)\(\);\s*$/, () => hook), env);
        """
        res = subprocess.run(["node", "-e", js_test, os.path.join(FILES, "static"), json.dumps(lg)],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_g4_3_lights_not_up_counts_all_151_members_beyond_150_cap(self):
        if not shutil.which("node"):
            self.skipTest("no node")
        nodes = []
        by_node = {}
        for i in range(1, 152):
            nid = f"n:{i}"
            # First 150 have longer outage (sort into not_up[:150]) and expire at NOW + 30;
            # 151st sorts last (omitted from not_up[:150]) and stays valid until NOW + 120.
            since = (NOW - 600) if i <= 150 else (NOW - 60)
            until = (NOW + 30) if i <= 150 else (NOW + 120)
            polled = (NOW - 870) if i <= 150 else (NOW - 780)
            nodes.append([0, f"SITEA-N{i:03d}", f"192.0.2.{(i % 200) + 1}", "d", -1, 100, since, True,
                          "Down", "", 0, -1, "", nid, [], polled, "Down", 0, "down", until])
            by_node[nid] = [0, 1]
        fleet = {
            "now": NOW, "seconds": 60,
            "feed": {"ok": True, "state": "ok", "asof": NOW - 15, "late": 180, "stale": 600, "why": ""},
            "poll_stale": 900, "incomplete": [], "hosts": [""], "models": ["Dell"], "vcs": [],
            "groups": [["svc_App", "g", None, {"down": 151, "warn": 0, "up": 0}],
                       ["loc_SITEA", "g", None, {"down": 151, "warn": 0, "up": 0}]],
            "all_groups": {"names": ["svc_App", "loc_SITEA"], "by_node": by_node,
                           "at": NOW - 15, "stale": False, "cut": False},
            "nodes": nodes,
        }
        lg0 = wm.build_lights_grid({}, fleet, None, {"service_from": "group:svc_*", "site_from": "group:loc_*"}, NOW)
        self.assertEqual(len(lg0["not_up"]), 150)
        self.assertEqual(lg0["not_up_total"], 151)
        self.assertEqual(len(lg0.get("not_up_extra") or []), 1)

        js_test = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const [dir, lgJson] = process.argv.slice(1);
        const lg0 = JSON.parse(lgJson);
        function el(tag, cls, children, attrs) {
          return {tag, cls: cls || "", attrs: attrs || {}, children: (children || []).filter(x => x != null),
            style: {}, classList: {add(){}, remove(){}, toggle(){}, contains(){ return false; }},
            appendChild(x) { this.children.push(x); }, removeChild() {},
            setAttribute(k, v) { this.attrs[k] = v; }, getAttribute(k) { return this.attrs[k] || null; },
            addEventListener(){}, querySelector(){ return null; }, querySelectorAll(){ return []; }};
        }
        const root = el("div", "", [], {"data-src": "/api/wall", "data-test": "1", "data-view": "lights"});
        const clock = {ms: 1764500000 * 1000};
        const RealDate = Date;
        function FakeDate(...a) { return a.length ? new RealDate(...a) : new RealDate(clock.ms); }
        FakeDate.now = () => clock.ms;
        FakeDate.UTC = RealDate.UTC; FakeDate.parse = RealDate.parse; FakeDate.prototype = RealDate.prototype;
        const env = {
          Date: FakeDate, clock, lg0,
          window: {location: {search: "?view=lights", origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=lights"},
                   scrollY: 0, scrollTo(){}, innerWidth: 1280, innerHeight: 800, addEventListener(){}, requestAnimationFrame(){}},
          document: {documentElement: el("html"), body: el("body"), getElementById: (id) => id === "wall" ? root : null,
                     createElement: (t) => el(t), createElementNS: (ns, t) => el(t), createTextNode: (t) => t,
                     querySelector: () => null, querySelectorAll: () => [], addEventListener(){}},
          location: {search: "?view=lights", origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=lights", replace(){}},
          URLSearchParams, Intl, localStorage: {getItem: () => null, setItem(){}},
          matchMedia: () => ({matches: false}),
          fetch: () => new Promise(() => {}), setInterval(){}, setTimeout(){}, clearTimeout(){},
          performance: {now: () => 0}, assert
        };
        env.globalThis = env;
        env.window.document = env.document;
        vm.createContext(env);
        vm.runInContext(fs.readFileSync(dir + "/wall-cards.js", "utf8"), env);
        const code = fs.readFileSync(dir + "/wall-page.js", "utf8");
        const hook = `
          W = adapt({
            now: 1764500000, seconds: 60, late: 180, stale: 600, zone: "UTC",
            kinds: {}, areas: [], conds: [],
            feeds: {"sw:fleet": {name: "SolarWinds", state: "ok", asof: 1764499985, late: 180, stale: 600}},
            lights_grid: lg0,
            vmware: {hosts: [], clusters: [], datastores: [], vcenters: [], hot: [], building: [], excluded: []},
            storage: {nodes: [0, 0], smRel: 0, ran: {}, excluded: []}
          });
          const sig0 = freshSig();
          const out0 = []; lLightsMatrix(W.lights_grid, out0);
          assert(JSON.stringify(out0).includes("151 nodes (151 down, 0 warn)"), "Expected 151 down initially");

          // Advance past first 150 down nodes' valid_until (NOW + 30); 151st omitted node still valid until NOW + 120
          clock.ms = 1764500040 * 1000;
          const sig1 = freshSig();
          assert.notStrictEqual(sig1, sig0, "freshSig must change when first 150 expire");
          const out1 = []; lLightsMatrix(W.lights_grid, out1);
          const t1 = JSON.stringify(out1);
          assert(t1.includes("151 nodes (1 down, 0 warn, 150 not current)"), "Not up must count omitted 151st down node, not 0 down: " + t1);

          // Also verify cell-aggregation fallback when not_up_extra is absent on a capped payload
          const lgNoExtra = Object.assign({}, lg0);
          delete lgNoExtra.not_up_extra;
          const out1b = []; lLightsMatrix(lgNoExtra, out1b);
          assert(JSON.stringify(out1b).includes("151 nodes (1 down, 0 warn, 150 not current)"), "Fallback without not_up_extra must still count 151st down node");

          // Advance past 151st node's valid_until (NOW + 120) -> 0 down, 151 not current
          clock.ms = 1764500130 * 1000;
          const sig2 = freshSig();
          assert.notStrictEqual(sig2, sig1, "freshSig must change when 151st down node expires");
          const out2 = []; lLightsMatrix(W.lights_grid, out2);
          assert(JSON.stringify(out2).includes("151 nodes (0 down, 0 warn, 151 not current)"), "Expected 0 down after 151st expires");
        })();`;
        vm.runInContext(code.replace(/\}\)\(\);\s*$/, () => hook), env);
        """
        res = subprocess.run(["node", "-e", js_test, os.path.join(FILES, "static"), json.dumps(lg0)],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_g4_5_missing_last_sync_not_renewed_on_swis_reads(self):
        import wall_health as wh
        swis_snap = {
            "read_at": NOW - 10,
            "nodes": [
                {"id": 1, "name": "SITEA-RTR01", "ip": "192.0.2.1", "status_code": 1, "status_text": "Up",
                 "unmanaged": False, "last_sync": None, "resp": 5, "loss": 0, "location": "SITEA", "wm": [38.9, -77.0]},
            ],
            "connections": [], "volumes": [], "volumes_read": False, "interfaces": [], "interfaces_read": False,
            "groups": {1: ["Core"]}, "not_read": {}, "cut": False,
        }
        ad_run = {"read_at": NOW - 60, "dcs": [{"dc": "SITEA-DC01", "site": "SITEA", "read": True, "repl_read": True, "status": "ok"}], "links": []}
        tr = wh.HealthTracker()
        hm1 = wh.build_health_model(swis_snap, {"state": "ok", "asof": NOW - 10, "why": ""}, ad_run, {"state": "ok", "asof": NOW - 60}, wh.health_opts({}), tr, NOW)
        self.assertEqual(hm1["state"], "stale", "Node with missing LastSync must not produce ok Health verdict")
        nodes_kpi1 = next(k for k in hm1["kpis"] if k["id"] == "nodes")
        self.assertEqual(nodes_kpi1["state"], "stale")
        self.assertEqual(hm1["estate"][0]["up"], 0)
        self.assertEqual(hm1["estate"][0]["stale"], 1)

        # Second fresh SWIS read 600s later MUST NOT renew an Up verdict when LastSync is still missing
        ad_run2 = {"read_at": NOW + 540, "dcs": [{"dc": "SITEA-DC01", "site": "SITEA", "read": True, "repl_read": True, "status": "ok"}], "links": []}
        hm2 = wh.build_health_model(swis_snap, {"state": "ok", "asof": NOW + 590, "why": ""}, ad_run2, {"state": "ok", "asof": NOW + 540}, wh.health_opts({}), tr, NOW + 600)
        self.assertEqual(hm2["state"], "stale", "Subsequent SWIS read renewed Up verdict for node with missing LastSync")
        self.assertEqual(hm2["estate"][0]["up"], 0)
        self.assertEqual(hm2["estate"][0]["stale"], 1)

        # Site map also treats missing LastSync as not current (never green)
        sm_snap = dict(swis_snap, nodes=[
            {"id": 1, "name": "npxa01rtr01", "ip": "192.0.2.1", "status_code": 1, "status_text": "Up",
             "unmanaged": False, "last_sync": None, "resp": 5, "loss": 0},
        ])
        sm = wh.build_sitemap(
            sm_snap, {"state": "ok", "asof": NOW + 590, "why": ""},
            wh.health_opts({}), tr, NOW + 600,
            site_map_coords={"xa01": [38.9, -77.0]},
        )
        self.assertEqual(sm["state"], "stale")
        self.assertEqual(sm["sites"][0]["status"], "stale")
        self.assertEqual(sm["sites"][0]["up"], 0)
        self.assertEqual(sm["sites"][0]["stale"], 1)

    def test_g4_7_site_map_expires_via_sawallfresh_on_hung_refresh(self):
        if not shutil.which("node"):
            self.skipTest("no node")
        import site_portal as sp
        import types
        import wall_health as wh

        # 1) sitemap_page loads wall-cards.js (SAWallFresh) before site-map.js
        cfg = sp.Config({"PORTAL_SITE_MAP": "1", "PORTAL_WALL": "1", "PORTAL_WALL_HEALTH": "1"})
        html = sp.sitemap_page(cfg, "cn", {"wall-land.js": "1", "wall-share.js": "2", "wall-cards.js": "3", "site-map.js": "4", "site-map.css": "5", "wall-page.css": "6"})
        self.assertIn("wall-cards.js?v=3", html)
        self.assertLess(html.index("wall-cards.js"), html.index("site-map.js"))

        # 2) Build live OK site map payload and verify hung refresh expires via SAWallFresh deadline
        swis_snap = {
            "read_at": NOW - 15,
            "nodes": [
                {"id": 1, "name": "npxa01rtr01", "ip": "192.0.2.1", "status_code": 1, "status_text": "Up",
                 "unmanaged": False, "last_sync": NOW - 15, "resp": 5, "loss": 0},
            ],
            "connections": [], "volumes": [], "volumes_read": False, "interfaces": [], "interfaces_read": False,
            "groups": {}, "not_read": {}, "cut": False,
        }
        sm = wh.build_sitemap(
            swis_snap, {"state": "ok", "asof": NOW - 15, "why": ""},
            wh.health_opts({}), wh.HealthTracker(), NOW,
            site_map_coords={"xa01": [38.9, -77.0]},
        )
        self.assertEqual(sm["state"], "ok")
        self.assertIsNotNone(sm["sites"][0].get("valid_until"))
        self.assertIsNotNone(sm["feed"].get("valid_until"))

        js_test = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const [dir, smJson] = process.argv.slice(1);
        const smDoc = JSON.parse(smJson);
        class Element {
          constructor(tag) {
            this.tag = tag || "div"; this.className = ""; this.attrs = {}; this.children = [];
            this.style = {}; this.classList = {add(){}, remove(){}, toggle(){}};
          }
          setAttribute(k, v) { this.attrs[k] = String(v); }
          getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
          get firstChild() { return this.children[0]; }
          appendChild(c) { this.children.push(c); }
          removeChild(c) { const i = this.children.indexOf(c); if (i >= 0) this.children.splice(i, 1); }
          addEventListener() {}
          querySelector() { return null; }
          get textContent() { return this.children.map(c => (c && typeof c === "object") ? c.textContent : String(c)).join(" "); }
          set textContent(v) { this.children = [String(v == null ? "" : v)]; }
        }
        const root = new Element("div");
        root.setAttribute("data-src", "/portal/api/sitemap");
        const clock = {ms: 1764500000 * 1000};
        const RealDate = Date;
        function FakeDate(...a) { return a.length ? new RealDate(...a) : new RealDate(clock.ms); }
        FakeDate.now = () => clock.ms;
        FakeDate.UTC = RealDate.UTC; FakeDate.parse = RealDate.parse; FakeDate.prototype = RealDate.prototype;
        const timers = [];
        const requests = [];
        const env = {
          Date: FakeDate, clock,
          window: {addEventListener(){}, WALL_LAND: []},
          document: {
            documentElement: new Element("html"), body: new Element("body"),
            getElementById: (id) => id === "site-map" ? root : null,
            createElement: (t) => new Element(t), createElementNS: (ns, t) => new Element(t),
            createTextNode: (t) => String(t), addEventListener(){}
          },
          location: {search: "?view=list", href: "https://portal.example.mil/portal/sitemap"},
          URLSearchParams,
          fetch: () => new Promise((ok, fail) => requests.push({ok, fail})),
          setInterval: (fn) => { timers.push(fn); return fn; },
          clearInterval() {},
          assert
        };
        env.globalThis = env;
        env.window.document = env.document;
        vm.createContext(env);
        vm.runInContext(fs.readFileSync(dir + "/wall-cards.js", "utf8"), env);
        vm.runInContext(fs.readFileSync(dir + "/site-map.js", "utf8"), env);
        (async () => {
          const flush = () => new Promise(r => setImmediate(r));
          const tick = (n) => { while (n--) timers.forEach(fn => fn()); };
          // Initial load succeeds with fresh OK map
          requests.shift().ok({status: 200, ok: true, headers: {get: () => ""}, json: async () => smDoc});
          await flush();
          assert(root.textContent.includes("current and OK"), "Expected initial OK banner: " + root.textContent);
          assert(root.textContent.includes("OK 1"), "Expected OK 1 tally initially: " + root.textContent);

          // Next refresh starts at 60s and HANGS forever (never resolves)
          clock.ms += 60 * 1000;
          tick(60);
          assert.strictEqual(requests.length, 1, "Expected refresh request to be in-flight");
          assert(root.textContent.includes("current and OK"), "Still within late deadline at +60s");

          // Advance past feed late / site valid_until deadline (+200s total) while refresh stays hung
          clock.ms += 140 * 1000;
          tick(1);
          assert(!root.textContent.includes("current and OK"), "Hung map refresh stayed 'current and OK' past deadline: " + root.textContent);
          assert(root.textContent.includes("Not current"), "Expected Not current banner after expiry: " + root.textContent);
          assert(root.textContent.includes("OK 0") && root.textContent.includes("Stale 1"), "Expected OK 0 / Stale 1 after expiry: " + root.textContent);
        })().catch(e => { console.error(e); process.exit(1); });
        """
        res = subprocess.run(["node", "-e", js_test, os.path.join(FILES, "static"), json.dumps(sm)],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(res.returncode, 0, res.stderr)

    def _run_sitemap_vm(self, sm_json, js_body, view="wall"):
        """Run site-map.js + wall-cards.js in Node VM with clickable DOM, drawer, and timer support."""
        js_harness = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const [dir, smJson, viewMode] = process.argv.slice(1);
        const smDoc = JSON.parse(smJson);
        class Element {
          constructor(tag) {
            this.tag = tag || "div"; this._className = ""; this.attrs = {}; this.children = [];
            this.style = {}; this._listeners = {};
            this._cls = new Set();
            this.classList = {
              add: (...cs) => cs.forEach(c => { this._cls.add(c); this._className = Array.from(this._cls).join(" "); }),
              remove: (...cs) => cs.forEach(c => { this._cls.delete(c); this._className = Array.from(this._cls).join(" "); }),
              toggle: (c, f) => { const on = f !== undefined ? !!f : !this._cls.has(c); if (on) this._cls.add(c); else this._cls.delete(c); this._className = Array.from(this._cls).join(" "); },
              contains: (c) => this._cls.has(c),
            };
          }
          get className() { return this._className; }
          set className(v) { this._className = String(v || ""); this._cls = new Set(this._className.split(/\s+/).filter(Boolean)); }
          setAttribute(k, v) { this.attrs[k] = String(v); if (k === "class") this.className = v; }
          getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
          get firstChild() { return this.children[0]; }
          appendChild(c) { this.children.push(c); return c; }
          removeChild(c) { const i = this.children.indexOf(c); if (i >= 0) this.children.splice(i, 1); }
          addEventListener(ev, fn) { (this._listeners[ev] = this._listeners[ev] || []).push(fn); }
          click() { (this._listeners.click || []).forEach(fn => fn({stopPropagation(){}, preventDefault(){}, target: this})); }
          findAll(pred, acc = []) {
            if (pred(this)) acc.push(this);
            for (const c of this.children) if (c && typeof c === "object") c.findAll(pred, acc);
            return acc;
          }
          querySelector(sel) {
            if (sel.startsWith("#")) return this.findAll(e => e.getAttribute("id") === sel.slice(1))[0] || null;
            const cls = sel.startsWith(".") ? sel.slice(1) : null;
            return this.findAll(e => cls ? e.className.split(/\s+/).includes(cls) : e.tag === sel)[0] || null;
          }
          querySelectorAll(sel) {
            if (sel.startsWith("#")) return this.findAll(e => e.getAttribute("id") === sel.slice(1));
            const cls = sel.startsWith(".") ? sel.slice(1) : null;
            return this.findAll(e => cls ? e.className.split(/\s+/).includes(cls) : e.tag === sel);
          }
          get textContent() { return this.children.map(c => (c && typeof c === "object") ? c.textContent : String(c)).join(" "); }
          set textContent(v) { this.children = [String(v == null ? "" : v)]; }
        }
        const root = new Element("div");
        root.setAttribute("id", "site-map");
        root.setAttribute("data-src", "/portal/api/sitemap");
        const body = new Element("body");
        body.appendChild(root);
        const byId = (id) => body.findAll(e => e.getAttribute("id") === id)[0] || null;
        const clock = {ms: smDoc.now * 1000};
        const RealDate = Date;
        function FakeDate(...a) { return a.length ? new RealDate(...a) : new RealDate(clock.ms); }
        FakeDate.now = () => clock.ms;
        FakeDate.UTC = RealDate.UTC; FakeDate.parse = RealDate.parse; FakeDate.prototype = RealDate.prototype;
        const timers = [];
        const requests = [];
        const env = {
          Date: FakeDate, clock, smDoc, root, body, byId, timers, requests,
          window: {addEventListener(){}, WALL_LAND: []},
          document: {
            documentElement: new Element("html"), body,
            getElementById: byId,
            createElement: (t) => new Element(t), createElementNS: (ns, t) => new Element(t),
            createTextNode: (t) => String(t), addEventListener(){}
          },
          location: {search: "?view=" + viewMode, href: "https://portal.example.mil/portal/sitemap"},
          URLSearchParams,
          fetch: () => new Promise((ok, fail) => requests.push({ok, fail})),
          setInterval: (fn) => { timers.push(fn); return fn; },
          clearInterval() {},
          assert
        };
        env.globalThis = env;
        env.window.document = env.document;
        vm.createContext(env);
        vm.runInContext(fs.readFileSync(dir + "/wall-cards.js", "utf8"), env);
        vm.runInContext(fs.readFileSync(dir + "/site-map.js", "utf8"), env);
        const flush = () => new Promise(r => setImmediate(r));
        const tick = (n) => { while (n--) timers.forEach(fn => fn()); };
        const deliver = async (doc) => {
          assert(requests.length > 0, "Expected in-flight fetch request");
          requests.shift().ok({status: 200, ok: true, headers: {get: () => ""}, json: async () => doc});
          await flush();
        };
        (async () => {
        """ + js_body + r"""
        })().catch(e => { console.error(e); process.exit(1); });
        """
        res = subprocess.run(["node", "-e", js_harness, os.path.join(FILES, "static"), sm_json, view],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_g5_1_site_map_delayed_delivery_expires_from_server_now(self):
        if not shutil.which("node"):
            self.skipTest("no node")
        import wall_health as wh
        swis_snap = {
            "read_at": NOW - 15,
            "nodes": [
                {"id": 1, "name": "npxa01rtr01", "ip": "192.0.2.1", "status_code": 1, "status_text": "Up",
                 "unmanaged": False, "last_sync": NOW - 15, "resp": 5, "loss": 0},
            ],
            "connections": [], "volumes": [], "volumes_read": False, "interfaces": [], "interfaces_read": False,
            "groups": {}, "not_read": {}, "cut": False,
        }
        sm = wh.build_sitemap(
            swis_snap, {"state": "ok", "asof": NOW - 15, "why": ""},
            wh.health_opts({}), wh.HealthTracker(), NOW,
            site_map_coords={"xa01": [38.9, -77.0]},
        )
        self.assertEqual(sm["state"], "ok")
        # 1) Response generated at NOW (before expiry) but delivered at NOW + 200s (after 180s late expiry)
        self._run_sitemap_vm(json.dumps(sm), r"""
          clock.ms += 200 * 1000;
          await deliver(smDoc);
          assert(!root.textContent.includes("current and OK"), "Delayed response showed 'current and OK': " + root.textContent);
          assert(root.textContent.includes("Not current"), "Expected Not current banner on delayed response: " + root.textContent);
          assert(root.textContent.includes("OK 0") && root.textContent.includes("Stale 1"), "Expected OK 0 / Stale 1: " + root.textContent);
          // 2) Even if a subsequent poll starts AFTER expiry and receives a pre-generated doc from NOW, elapsed time counts from doc.now
          tick(60);
          await deliver(smDoc);
          assert(!root.textContent.includes("current and OK"), "Pre-generated doc delivered after expiry showed 'current and OK': " + root.textContent);
          assert(root.textContent.includes("OK 0") && root.textContent.includes("Stale 1"), "Expected OK 0 / Stale 1 after late delivery");
        """, view="list")

    def test_g5_2_site_map_wan_link_expires_when_endpoint_poll_expires(self):
        if not shutil.which("node"):
            self.skipTest("no node")
        import wall_health as wh
        # Feed is fresh (asof NOW-15, late=180 => valid until NOW+165).
        # xa01 has a WAN interface (ok until NOW+165) AND a Cisco router whose poll expires in 50s (NOW-850 + 900 = NOW+50).
        swis_snap = {
            "read_at": NOW - 15,
            "nodes": [
                {"id": 1, "name": "npxa01rtr01", "ip": "192.0.2.1", "status_code": 1, "status_text": "Up",
                 "unmanaged": False, "last_sync": NOW - 850, "resp": 5, "loss": 0, "vendor": "Cisco", "model": "Cisco ISR"},
                {"id": 2, "name": "npxb01rtr01", "ip": "192.0.2.2", "status_code": 1, "status_text": "Up",
                 "unmanaged": False, "last_sync": NOW - 15, "resp": 5, "loss": 0, "vendor": "Cisco", "model": "Cisco ISR"},
            ],
            "connections": [[1, 101, 2, 201]],
            "interfaces": [
                {"id": 101, "node_id": 1, "oper_status": 1, "status": 1, "in_util": 10, "out_util": 10},
                {"id": 201, "node_id": 2, "oper_status": 1, "status": 1, "in_util": 10, "out_util": 10},
            ],
            "volumes": [], "volumes_read": False, "interfaces_read": True,
            "groups": {}, "not_read": {}, "cut": False,
        }
        sm = wh.build_sitemap(
            swis_snap, {"state": "ok", "asof": NOW - 15, "why": ""},
            wh.health_opts({}), wh.HealthTracker(), NOW,
            site_map_coords={"xa01": [38.9, -77.0], "xb01": [40.7, -74.0]},
            site_map_links=[["xa01", "xb01"]],
        )
        self.assertEqual(sm["links"][0]["status"], "ok")
        self.assertEqual(sm["links"][0]["valid_until"], float(NOW + 50))
        self._run_sitemap_vm(json.dumps(sm), r"""
          await deliver(smDoc);
          const links0 = root.findAll(e => e.className.split(/\s+/).includes("sm-link"));
          assert.strictEqual(links0.length, 1);
          assert(links0[0].className.split(/\s+/).includes("ok"), "Expected OK WAN link initially: " + links0[0].className);
          // Advance 60s: router poll expired (NOW+50), while feed is STILL fresh (valid until NOW+165)
          clock.ms += 60 * 1000;
          tick(1);
          const links1 = root.findAll(e => e.className.split(/\s+/).includes("sm-link"));
          assert.strictEqual(links1.length, 1);
          assert(!links1[0].className.split(/\s+/).includes("ok"), "WAN link stayed green after endpoint poll expired: " + links1[0].className);
          assert(links1[0].className.split(/\s+/).includes("stale"), "Expected stale WAN link after endpoint poll expired: " + links1[0].className);
          const wanCards = root.findAll(e => e.className.split(/\s+/).includes("sm-wan-item"));
          assert(wanCards.length === 1 && !wanCards[0].className.split(/\s+/).includes("ok"), "WAN card stayed green: " + (wanCards[0] && wanCards[0].className));
        """, view="wall")

    def test_g5_3_site_map_lone_up_node_drawer_counts_recompute_on_expiry(self):
        if not shutil.which("node"):
            self.skipTest("no node")
        import wall_health as wh
        swis_snap = {
            "read_at": NOW - 15,
            "nodes": [
                {"id": 1, "name": "npxa01rtr01", "ip": "192.0.2.1", "status_code": 1, "status_text": "Up",
                 "unmanaged": False, "last_sync": NOW - 850, "resp": 5, "loss": 0},
            ],
            "connections": [], "volumes": [], "volumes_read": False, "interfaces": [], "interfaces_read": False,
            "groups": {}, "not_read": {}, "cut": False,
        }
        sm = wh.build_sitemap(
            swis_snap, {"state": "ok", "asof": NOW - 15, "why": ""},
            wh.health_opts({}), wh.HealthTracker(), NOW,
            site_map_coords={"xa01": [38.9, -77.0]},
        )
        # Test BOTH with extra_members and without extra_members (fallbackCounts path)
        for strip_extra in (False, True):
            doc_use = json.loads(json.dumps(sm))
            if strip_extra:
                for s in doc_use["sites"] + doc_use["all_sites"]:
                    s.pop("extra_members", None)
            self._run_sitemap_vm(json.dumps(doc_use), r"""
              await deliver(smDoc);
              const rows = root.findAll(e => e.tag === "tr" && e.textContent.includes("xa01"));
              assert(rows.length >= 1, "Expected xa01 row");
              rows[0].click();
              const back0 = byId("sm-back");
              assert(back0 && back0.textContent.includes("1 up / 0 down / 0 warn / 0 stale (of 1)"), "Initial drawer mismatch: " + (back0 && back0.textContent));
              // Advance past lone node's poll expiry (NOW+50) while feed is still fresh (NOW+165)
              clock.ms += 60 * 1000;
              tick(1);
              const back1 = byId("sm-back");
              assert(back1, "Drawer disappeared unexpectedly");
              assert(!back1.textContent.includes("1 up"), "Expired lone Up node drawer still reported '1 up': " + back1.textContent);
              assert(back1.textContent.includes("0 up / 0 down / 0 warn / 1 stale (of 1)"), "Expected '0 up / 0 down / 0 warn / 1 stale (of 1)': " + back1.textContent);
              assert(back1.textContent.includes("NOT CURRENT"), "Expected NOT CURRENT in drawer: " + back1.textContent);
            """, view="list")

    def test_g5_4_site_map_cluster_popover_expires_and_disappeared_site_drawer_clears(self):
        if not shutil.which("node"):
            self.skipTest("no node")
        import wall_health as wh
        swis_snap = {
            "read_at": NOW - 15,
            "nodes": [
                {"id": 1, "name": "npxa01rtr01", "ip": "192.0.2.1", "status_code": 1, "status_text": "Up",
                 "unmanaged": False, "last_sync": NOW - 850, "resp": 5, "loss": 0},
                {"id": 2, "name": "npxb01rtr01", "ip": "192.0.2.2", "status_code": 1, "status_text": "Up",
                 "unmanaged": False, "last_sync": NOW - 850, "resp": 5, "loss": 0},
            ],
            "connections": [], "volumes": [], "volumes_read": False, "interfaces": [], "interfaces_read": False,
            "groups": {}, "not_read": {}, "cut": False,
        }
        # Same coordinates so both sites cluster together when Cluster nearby is checked
        sm = wh.build_sitemap(
            swis_snap, {"state": "ok", "asof": NOW - 15, "why": ""},
            wh.health_opts({}), wh.HealthTracker(), NOW,
            site_map_coords={"xa01": [38.9, -77.0], "xb01": [38.91, -77.01]},
        )
        self._run_sitemap_vm(json.dumps(sm), r"""
          await deliver(smDoc);
          // Enable "Cluster nearby" checkbox
          const cbs = root.findAll(e => e.tag === "input" && e.getAttribute("type") === "checkbox");
          assert(cbs.length >= 1, "Expected Cluster nearby checkbox");
          cbs[0].checked = true;
          (cbs[0]._listeners.change || []).forEach(fn => fn());
          const clPins = root.findAll(e => e.getAttribute("aria-label") && e.getAttribute("aria-label").includes("sites clustered"));
          assert.strictEqual(clPins.length, 1, "Expected 1 cluster pin");
          clPins[0].click();
          const pop0 = root.querySelector(".sm-pop");
          assert(pop0 && pop0.findAll(e => e.className.split(/\s+/).includes("sm-badge") && e.className.split(/\s+/).includes("ok")).length === 2,
                 "Expected 2 OK badges in open cluster popover");

          // Advance past expiry and tick: open cluster popover must lose green OK badges and show NOT CURRENT
          clock.ms += 60 * 1000;
          tick(1);
          const pop1 = root.querySelector(".sm-pop");
          assert(pop1, "Expected cluster popover to stay open with updated badges");
          const okBadges = pop1.findAll(e => e.className.split(/\s+/).includes("sm-badge") && e.className.split(/\s+/).includes("ok"));
          const staleBadges = pop1.findAll(e => e.className.split(/\s+/).includes("sm-badge") && e.className.split(/\s+/).includes("stale"));
          assert.strictEqual(okBadges.length, 0, "Open cluster popover retained green OK badges past expiry: " + pop1.textContent);
          assert.strictEqual(staleBadges.length, 2, "Expected 2 stale badges in open cluster popover: " + pop1.textContent);

          // Now reset to fresh, open xa01 drawer (OK), then deliver a refresh where xa01 disappeared
          clock.ms = smDoc.now * 1000;
          tick(60);
          await deliver(smDoc);
          const xaCard = root.findAll(e => e.getAttribute("data-site-card") === "xa01")[0];
          assert(xaCard, "Expected xa01 site card");
          xaCard.click();
          const drw0 = byId("sm-back");
          assert(drw0 && drw0.classList.contains("on") && drw0.textContent.includes("OK"), "Expected open OK drawer for xa01");

          const docWithoutXa = JSON.parse(JSON.stringify(smDoc));
          docWithoutXa.sites = docWithoutXa.sites.filter(s => s.id !== "xa01");
          docWithoutXa.all_sites = docWithoutXa.all_sites.filter(s => s.id !== "xa01");
          tick(60);
          await deliver(docWithoutXa);
          const drw1 = byId("sm-back");
          const drwOk = drw1 ? drw1.findAll(e => e.className.split(/\s+/).includes("sm-badge") && e.className.split(/\s+/).includes("ok")) : [];
          assert.strictEqual(drwOk.length, 0, "Drawer whose site disappeared retained old OK badge: " + (drw1 && drw1.textContent));
          assert(!drw1 || !drw1.classList.contains("on"), "Drawer whose site disappeared should close cleanly");
        """, view="wall")

    def test_g5_5_site_map_parallel_wan_links_unique_ids_select_second_link(self):
        if not shutil.which("node"):
            self.skipTest("no node")
        import wall_health as wh
        swis_snap = {
            "read_at": NOW - 15,
            "nodes": [
                {"id": 1, "name": "npxa01rtr01", "ip": "192.0.2.1", "status_code": 1, "status_text": "Up",
                 "unmanaged": False, "last_sync": NOW - 15, "resp": 5, "loss": 0, "vendor": "Cisco", "model": "Cisco ISR"},
                {"id": 2, "name": "npxb01rtr01", "ip": "192.0.2.2", "status_code": 1, "status_text": "Up",
                 "unmanaged": False, "last_sync": NOW - 15, "resp": 5, "loss": 0, "vendor": "Cisco", "model": "Cisco ISR"},
            ],
            "connections": [], "volumes": [], "volumes_read": False, "interfaces": [], "interfaces_read": False,
            "groups": {}, "not_read": {}, "cut": False,
        }
        sm = wh.build_sitemap(
            swis_snap, {"state": "ok", "asof": NOW - 15, "why": ""},
            wh.health_opts({}), wh.HealthTracker(), NOW,
            site_map_coords={"xa01": [38.9, -77.0], "xb01": [40.7, -74.0]},
            site_map_links=[["xa01", "xb01"], ["xa01", "xb01"]],
        )
        self.assertEqual(len(sm["links"]), 2)
        self.assertNotEqual(sm["links"][0]["id"], sm["links"][1]["id"], "Parallel WAN links must have unique IDs")
        self.assertEqual(sm["links"][0]["id"], "xa01--xb01#1")
        self.assertEqual(sm["links"][1]["id"], "xa01--xb01#2")

        # Also prove SAWallFresh.evaluateSiteMap deduplicates colliding IDs from raw docs and selects link #2 accurately
        sm_dup = json.loads(json.dumps(sm))
        sm_dup["links"] = [
            {"id": "xa01--xb01", "a": "xa01", "b": "xb01", "status": "ok", "why": "Primary router healthy", "valid_until": NOW + 165},
            {"id": "xa01--xb01", "a": "xa01", "b": "xb01", "status": "crit", "why": "Secondary router DOWN", "valid_until": NOW + 585},
        ]
        self._run_sitemap_vm(json.dumps(sm_dup), r"""
          await deliver(smDoc);
          const paths = root.findAll(e => e.className.split(/\s+/).includes("sm-link"));
          assert.strictEqual(paths.length, 2, "Expected 2 parallel WAN link paths");
          paths[1].click();
          const back = byId("sm-back");
          assert(back && back.classList.contains("on"), "Expected link drawer open");
          assert(back.textContent.includes("CRITICAL"), "Second link drawer must show CRITICAL: " + back.textContent);
          assert(back.textContent.includes("Secondary router DOWN"), "Second link drawer must show second link's down router: " + back.textContent);
          assert(!back.textContent.includes("Primary router healthy"), "Second link drawer displayed first link's healthy endpoints: " + back.textContent);
        """, view="wall")

    def test_g5_6_membership_expires_first_services_counts_and_lights_drawer_not_green(self):
        if not shutil.which("node"):
            self.skipTest("no node")
        import datetime
        import wall_fleet as wf
        # 1) Python evaluate_members(incomplete=True) must never count Up members as up
        py_ev = wm.evaluate_members(
            [{"name": "n1", "status": "up", "valid_until": NOW + 300}],
            NOW, board_stale=False, incomplete=True,
        )
        self.assertEqual(py_ev["status"], "stale")
        self.assertEqual(py_ev["counts"]["up"], 0)
        self.assertEqual(py_ev["counts"]["stale"], 1)

        # 2) Build Services & Lights where group membership expires at NOW + 40 while node polls & feed stay fresh (NOW + 585)
        sync = datetime.datetime.fromtimestamp(NOW - 15, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        snap = {
            "state": "ok", "why": "", "at": NOW - 15,
            "nodes": [
                {"NodeID": 1, "Caption": "SITEA-APP01", "DNS": "SITEA-APP01.corp.example.mil", "IPAddress": "192.0.2.10",
                 "Status": 1, "StatusDescription": "Node status is Up.", "Vendor": "Dell Inc.", "MachineType": "PowerEdge",
                 "ResponseTime": 4, "PercentLoss": 0, "UnManaged": False, "LastSync": sync, "cp_group": "", "_read_at": NOW - 15},
            ],
            "cut": False, "notes": [],
            "groups": {"list": [[10, "svc_App", 1], [11, "loc_SITEA", 1]], "members": {"1": [10, 11]}, "cut": False},
            "groups_at": NOW - 15, "groups_why": "",
        }
        opts = wf.opts_of({"group_by": "groups", "service_from": "group:svc_*", "site_from": "group:loc_*"})[0]
        fm = wf.model(snap, None, opts, NOW)
        svc_doc = wm.build_services_board(fm, {"service_from": "group:svc_*", "site_from": "group:loc_*"}, NOW)
        lg_doc = wm.build_lights_grid({}, fm, None, {"service_from": "group:svc_*", "site_from": "group:loc_*"}, NOW)
        # Set mem_valid_until to NOW + 40 (expires BEFORE feed.valid_until and node valid_until!)
        svc_doc["feed"]["mem_valid_until"] = NOW + 40
        lg_doc["feed"]["mem_valid_until"] = NOW + 40

        js_test = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const [dir, svcJson, lgJson] = process.argv.slice(1);
        const svcDoc = JSON.parse(svcJson);
        const lgDoc = JSON.parse(lgJson);
        const clock = {ms: 1764500000 * 1000};
        const RealDate = Date;
        function FakeDate(...a) { return a.length ? new RealDate(...a) : new RealDate(clock.ms); }
        FakeDate.now = () => clock.ms;
        FakeDate.UTC = RealDate.UTC; FakeDate.parse = RealDate.parse; FakeDate.prototype = RealDate.prototype;

        class Element {
          constructor(tag) {
            this.tag = tag || "div"; this.className = ""; this.attrs = {}; this.children = [];
            this.style = {}; this._listeners = {}; this._cls = new Set();
            this.classList = {
              add: (...cs) => cs.forEach(c => { this._cls.add(c); this._sync(); }),
              remove: (...cs) => cs.forEach(c => { this._cls.delete(c); this._sync(); }),
              toggle: (c, f) => { const on = f !== undefined ? !!f : !this._cls.has(c); if (on) this._cls.add(c); else this._cls.delete(c); this._sync(); },
              contains: (c) => this._cls.has(c) || this.className.split(/\s+/).includes(c),
            };
          }
          _sync() { this.className = Array.from(new Set((this.className ? this.className.split(/\s+/) : []).concat(Array.from(this._cls)).filter(Boolean))).join(" "); }
          setAttribute(k, v) { this.attrs[k] = String(v); if (k === "class") { this.className = String(v); this._cls = new Set(String(v).split(/\s+/).filter(Boolean)); } }
          getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
          get firstChild() { return this.children[0]; }
          appendChild(c) { this.children.push(c); return c; }
          insertBefore(c, r) { const i = this.children.indexOf(r); if (i >= 0) this.children.splice(i, 0, c); else this.children.unshift(c); return c; }
          removeChild(c) { const i = this.children.indexOf(c); if (i >= 0) this.children.splice(i, 1); }
          addEventListener(ev, fn) { (this._listeners[ev] = this._listeners[ev] || []).push(fn); }
          focus() {}
          findAll(pred, acc = []) {
            if (pred(this)) acc.push(this);
            for (const c of this.children) if (c && typeof c === "object") c.findAll(pred, acc);
            return acc;
          }
          querySelector(sel) {
            if (sel.startsWith(".")) { const k = sel.slice(1); return this.findAll(e => e.className.split(/\s+/).includes(k))[0] || null; }
            if (sel.startsWith("#")) { const k = sel.slice(1); return this.findAll(e => e.getAttribute("id") === k)[0] || null; }
            return this.findAll(e => e.tag === sel)[0] || null;
          }
          querySelectorAll(sel) {
            if (sel.startsWith(".")) { const k = sel.slice(1); return this.findAll(e => e.className.split(/\s+/).includes(k)); }
            return [];
          }
          get textContent() { return this.children.map(c => (c && typeof c === "object") ? c.textContent : String(c)).join(" "); }
          set textContent(v) { this.children = [String(v == null ? "" : v)]; }
        }

        // A) Verify SAWallFresh.evaluateMembers & wall-services.js counts when mem_valid_until expires first
        const svcRoot = new Element("div");
        const svcBody = new Element("body");
        svcBody.appendChild(svcRoot);
        const svcTimers = [];
        const svcEnv = {
          Date: FakeDate, clock,
          window: {location: {search: "?view=services", href: "https://portal.example.mil/portal/wall?view=services"},
                   innerWidth: 1280, innerHeight: 800, addEventListener(){}},
          document: {documentElement: new Element("html"), body: svcBody,
                     createElement: (t) => new Element(t), createElementNS: (ns, t) => new Element(t),
                     createTextNode: (t) => String(t), addEventListener(){}},
          localStorage: {getItem: () => null, setItem(){}},
          fetch: () => Promise.resolve({status: 200, json: async () => svcDoc}),
          setInterval: (fn) => { svcTimers.push(fn); return fn; },
          clearInterval() {},
          assert
        };
        svcEnv.globalThis = svcEnv;
        svcEnv.window.document = svcEnv.document;
        vm.createContext(svcEnv);
        vm.runInContext(fs.readFileSync(dir + "/wall-cards.js", "utf8"), svcEnv);
        vm.runInContext(fs.readFileSync(dir + "/wall-services.js", "utf8"), svcEnv);
        (async () => {
          const flush = () => new Promise(r => setImmediate(r));
          svcEnv.window.SAWallServices.render({src: "/api/wall", NOW: () => clock.ms, unreach: () => false, frozen: () => false, qs: new URLSearchParams()}, svcRoot);
          await flush(); await flush();
          const upPills0 = svcRoot.findAll(e => e.className.split(/\s+/).includes("svc-cnt") && e.className.split(/\s+/).includes("is-up"));
          assert(upPills0.length >= 1, "Expected initial green up pill in Services");

          // Advance past mem_valid_until (NOW+40) while feed & node poll remain fresh
          clock.ms += 50 * 1000;
          svcTimers.forEach(fn => fn());
          const upPills1 = svcRoot.findAll(e => e.className.split(/\s+/).includes("svc-cnt") && e.className.split(/\s+/).includes("is-up"));
          const stalePills1 = svcRoot.findAll(e => e.className.split(/\s+/).includes("svc-cnt") && e.className.split(/\s+/).includes("is-stale"));
          assert.strictEqual(upPills1.length, 0, "Services counts still showed green Up after membership expired: " + svcRoot.textContent);
          assert(stalePills1.length >= 1, "Services counts must show not current after membership expired: " + svcRoot.textContent);

          // B) Verify Lights open drawer rows flip from green Up to grey Stale on freshness tick when membership expires first
          clock.ms = 1764500000 * 1000;
          const wallRoot = new Element("div");
          wallRoot.setAttribute("id", "wall");
          wallRoot.setAttribute("data-src", "/api/wall");
          wallRoot.setAttribute("data-test", "1");
          wallRoot.setAttribute("data-view", "lights");
          const wallBody = new Element("body");
          wallBody.appendChild(wallRoot);
          const wallEnv = {
            Date: FakeDate, clock, lgDoc,
            window: {location: {search: "?view=lights", origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=lights"},
                     scrollY: 0, scrollTo(){}, innerWidth: 1280, innerHeight: 800, addEventListener(){}, requestAnimationFrame(){}},
            document: {documentElement: new Element("html"), body: wallBody,
                       getElementById: (id) => id === "wall" ? wallRoot : null,
                       createElement: (t) => new Element(t), createElementNS: (ns, t) => new Element(t),
                       createTextNode: (t) => String(t), querySelector: () => null, querySelectorAll: () => [], addEventListener(){}},
            location: {search: "?view=lights", origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=lights", replace(){}},
            URLSearchParams, Intl, localStorage: {getItem: () => null, setItem(){}},
          matchMedia: () => ({matches: false}),
            fetch: () => new Promise(() => {}), setInterval(){}, setTimeout(){}, clearTimeout(){},
            performance: {now: () => 0}, assert
          };
          wallEnv.globalThis = wallEnv;
          wallEnv.window.document = wallEnv.document;
          vm.createContext(wallEnv);
          vm.runInContext(fs.readFileSync(dir + "/wall-cards.js", "utf8"), wallEnv);
          const wpCode = fs.readFileSync(dir + "/wall-page.js", "utf8");
          const hook = `
            W = adapt({
              now: 1764500000, seconds: 60, late: 180, stale: 600, zone: "UTC",
              kinds: {}, areas: [], conds: [],
              feeds: {"sw:fleet": {name: "SolarWinds", state: "ok", asof: 1764499985, late: 180, stale: 600}},
              lights_grid: lgDoc,
              vmware: {hosts: [], clusters: [], datastores: [], vcenters: [], hot: [], building: [], excluded: []},
              storage: {nodes: [0, 0], smRel: 0, ran: {}, excluded: []}
            });
            back = h("div");
            card = h("div");
            tip = h("div");
            const svc0 = W.lights_grid.services[0];
            const st0 = W.lights_grid.sites[0];
            const cell0 = svc0.cells[st0.id];
            const sig0 = freshSig();
            openMatrixCellModal(svc0, st0, cell0, W.lights_grid);
            assert(JSON.stringify(card).includes("lmx-dot st-up"), "Expected green row dot initially");
            assert(card.textContent.includes("UP"), "Expected UP label initially");

            // Advance past mem_valid_until (NOW+40) while feed & node poll remain fresh
            clock.ms += 50 * 1000;
            const sig1 = freshSig();
            assert.notStrictEqual(sig1, sig0, "freshSig must change when group membership expires");
            openDetail(openRef, true);
            const cardJson = JSON.stringify(card);
            assert(!cardJson.includes("lmx-dot st-up"), "Lights drawer row kept green st-up after membership expired: " + cardJson);
            assert(cardJson.includes("lmx-dot st-stale"), "Lights drawer row must turn st-stale after membership expired: " + cardJson);
            assert(card.textContent.includes("0 up, 1 not current"), "Lights drawer summary must show 0 up, 1 not current: " + card.textContent);
          })();`;
          vm.runInContext(wpCode.replace(/\}\)\(\);\s*$/, () => hook), wallEnv);
        })().catch(e => { console.error(e); process.exit(1); });
        """
        res = subprocess.run(["node", "-e", js_test, os.path.join(FILES, "static"), json.dumps(svc_doc), json.dumps(lg_doc)],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_g6_1_wan_router_blank_vendor_model_limits_link_validity(self):
        """Gate case: topology-confirmed WAN router with blank vendor/model expiring at +50s
        must cap link valid_until at +50s (min of endpoint validities), never +165s."""
        import wall_health as wh
        swis_snap = {
            "read_at": NOW - 15,
            "nodes": [
                {"id": 1, "name": "npxa01rtr01", "ip": "192.0.2.1", "status_code": 1, "status_text": "Up",
                 "unmanaged": False, "last_sync": NOW - 850, "resp": 5, "loss": 0, "vendor": "", "model": ""},
                {"id": 2, "name": "npxb01rtr01", "ip": "192.0.2.2", "status_code": 1, "status_text": "Up",
                 "unmanaged": False, "last_sync": NOW - 15, "resp": 5, "loss": 0, "vendor": "", "model": ""},
            ],
            "connections": [[1, 101, 2, 201]],
            "interfaces": [
                {"id": 101, "node_id": 1, "oper_status": 1, "status": 1, "in_util": 10, "out_util": 10},
                {"id": 201, "node_id": 2, "oper_status": 1, "status": 1, "in_util": 10, "out_util": 10},
            ],
            "volumes": [], "volumes_read": False, "interfaces_read": True,
            "groups": {}, "not_read": {}, "cut": False,
        }
        sm = wh.build_sitemap(
            swis_snap, {"state": "ok", "asof": NOW - 15, "why": ""},
            wh.health_opts({}), wh.HealthTracker(), NOW,
            site_map_coords={"xa01": [38.9, -77.0], "xb01": [40.7, -74.0]},
            site_map_links=[["xa01", "xb01"]],
        )
        self.assertEqual(sm["links"][0]["status"], "ok")
        self.assertEqual(sm["links"][0]["valid_until"], float(NOW + 50))

        # At NOW + 50, link must already be stale even though feed_ok_until is NOW + 165
        sm_exp = wh.build_sitemap(
            swis_snap, {"state": "ok", "asof": NOW - 15, "why": ""},
            wh.health_opts({}), wh.HealthTracker(), NOW + 50,
            site_map_coords={"xa01": [38.9, -77.0], "xb01": [40.7, -74.0]},
            site_map_links=[["xa01", "xb01"]],
        )
        self.assertEqual(sm_exp["links"][0]["status"], "stale")
        self.assertIsNone(sm_exp["links"][0]["valid_until"])

        # Blank vendor/model topology-confirmed WAN router Down must mark link crit
        swis_down = json.loads(json.dumps(swis_snap))
        swis_down["nodes"][0]["status_code"] = 2
        swis_down["nodes"][0]["status_text"] = "Down"
        sm_down = wh.build_sitemap(
            swis_down, {"state": "ok", "asof": NOW - 15, "why": ""},
            wh.health_opts({}), wh.HealthTracker(), NOW,
            site_map_coords={"xa01": [38.9, -77.0], "xb01": [40.7, -74.0]},
            site_map_links=[["xa01", "xb01"]],
        )
        self.assertEqual(sm_down["links"][0]["status"], "crit")

        if shutil.which("node"):
            self._run_sitemap_vm(json.dumps(sm), r"""
              await deliver(smDoc);
              const links0 = root.findAll(e => e.className.split(/\s+/).includes("sm-link"));
              assert.strictEqual(links0.length, 1);
              assert(links0[0].className.split(/\s+/).includes("ok"), "Expected OK WAN link initially");
              // Advance +55s: blank-vendor router expired at +50s while feed is fresh until +165s
              clock.ms += 55 * 1000;
              tick(1);
              const links1 = root.findAll(e => e.className.split(/\s+/).includes("sm-link"));
              assert(!links1[0].className.split(/\s+/).includes("ok"), "Blank-vendor WAN link stayed green past +50s: " + links1[0].className);
              assert(links1[0].className.split(/\s+/).includes("stale"), "Expected stale WAN link past +50s: " + links1[0].className);
            """, view="wall")

    def test_g6_2_fast_browser_clock_keeps_down_and_expiry_preserves_last_down(self):
        """Gate case: browser clock 60s fast must not expire a confirmed Down node with 50s validity left;
        and when a confirmed Down genuinely expires, it shows as stale-with-last-down, never silently 0 down."""
        if not shutil.which("node"):
            self.skipTest("no node")
        import wall_health as wh
        swis_snap = {
            "read_at": NOW - 15,
            "nodes": [
                {"id": 1, "name": "npxa01rtr01", "ip": "192.0.2.1", "status_code": 2, "status_text": "Down",
                 "unmanaged": False, "last_sync": NOW - 850, "resp": -1, "loss": 100},
            ],
            "connections": [], "volumes": [], "volumes_read": False, "interfaces": [], "interfaces_read": False,
            "groups": {}, "not_read": {}, "cut": False,
        }
        sm = wh.build_sitemap(
            swis_snap, {"state": "ok", "asof": NOW - 15, "why": ""},
            wh.health_opts({}), wh.HealthTracker(), NOW,
            site_map_coords={"xa01": [38.9, -77.0]},
        )
        self.assertEqual(sm["state"], "crit")
        self.assertEqual(sm["counts"]["crit"], 1)
        self.assertEqual(sm["sites"][0]["down"], 1)
        self.assertEqual(sm["sites"][0]["valid_until"], float(NOW + 50))

        # Run site-map.js with browser clock starting 60s FAST (NOW + 60s)
        js_harness = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const [dir, smJson] = process.argv.slice(1);
        const smDoc = JSON.parse(smJson);
        class Element {
          constructor(tag) {
            this.tag = tag || "div"; this.className = ""; this.attrs = {}; this.children = [];
            this.style = {}; this._listeners = {}; this._cls = new Set();
            this.classList = {
              add: (...cs) => cs.forEach(c => { this._cls.add(c); this._sync(); }),
              remove: (...cs) => cs.forEach(c => { this._cls.delete(c); this._sync(); }),
              toggle: (c, f) => { const on = f !== undefined ? !!f : !this._cls.has(c); if (on) this._cls.add(c); else this._cls.delete(c); this._sync(); },
              contains: (c) => this._cls.has(c) || this.className.split(/\s+/).includes(c),
            };
          }
          _sync() { this.className = Array.from(new Set((this.className ? this.className.split(/\s+/) : []).concat(Array.from(this._cls)).filter(Boolean))).join(" "); }
          setAttribute(k, v) { this.attrs[k] = String(v); if (k === "class") { this.className = String(v); this._cls = new Set(String(v).split(/\s+/).filter(Boolean)); } }
          getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
          get firstChild() { return this.children[0]; }
          appendChild(c) { this.children.push(c); return c; }
          removeChild(c) { const i = this.children.indexOf(c); if (i >= 0) this.children.splice(i, 1); }
          addEventListener(ev, fn) { (this._listeners[ev] = this._listeners[ev] || []).push(fn); }
          click() { (this._listeners.click || []).forEach(fn => fn({stopPropagation(){}, preventDefault(){}, target: this})); }
          findAll(pred, acc = []) {
            if (pred(this)) acc.push(this);
            for (const c of this.children) if (c && typeof c === "object") c.findAll(pred, acc);
            return acc;
          }
          querySelector(sel) {
            if (sel.startsWith("#")) return this.findAll(e => e.getAttribute("id") === sel.slice(1))[0] || null;
            const cls = sel.startsWith(".") ? sel.slice(1) : null;
            return this.findAll(e => cls ? e.className.split(/\s+/).includes(cls) : e.tag === sel)[0] || null;
          }
          querySelectorAll(sel) {
            if (sel.startsWith("#")) return this.findAll(e => e.getAttribute("id") === sel.slice(1));
            const cls = sel.startsWith(".") ? sel.slice(1) : null;
            return this.findAll(e => cls ? e.className.split(/\s+/).includes(cls) : e.tag === sel);
          }
          get textContent() { return this.children.map(c => (c && typeof c === "object") ? c.textContent : String(c)).join(" "); }
          set textContent(v) { this.children = [String(v == null ? "" : v)]; }
        }
        const root = new Element("div");
        root.setAttribute("id", "site-map");
        root.setAttribute("data-src", "/portal/api/sitemap");
        const body = new Element("body");
        body.appendChild(root);
        const byId = (id) => body.findAll(e => e.getAttribute("id") === id)[0] || null;
        // Browser clock is 60s FAST relative to server smDoc.now; monotonic clock is independent
        const clock = {ms: (smDoc.now + 60) * 1000};
        const perf = {ms: 1000};
        const RealDate = Date;
        function FakeDate(...a) { return a.length ? new RealDate(...a) : new RealDate(clock.ms); }
        FakeDate.now = () => clock.ms;
        FakeDate.UTC = RealDate.UTC; FakeDate.parse = RealDate.parse; FakeDate.prototype = RealDate.prototype;
        const timers = [];
        const requests = [];
        const env = {
          Date: FakeDate, clock, perf, smDoc, root, body, byId, timers, requests,
          performance: {now: () => perf.ms},
          window: {addEventListener(){}, WALL_LAND: []},
          document: {
            documentElement: new Element("html"), body,
            getElementById: byId,
            createElement: (t) => new Element(t), createElementNS: (ns, t) => new Element(t),
            createTextNode: (t) => String(t), addEventListener(){}
          },
          location: {search: "?view=list", href: "https://portal.example.mil/portal/sitemap"},
          URLSearchParams,
          fetch: () => new Promise((ok, fail) => requests.push({ok, fail})),
          setInterval: (fn) => { timers.push(fn); return fn; },
          clearInterval() {},
          assert
        };
        env.globalThis = env;
        env.window.document = env.document;
        vm.createContext(env);
        vm.runInContext(fs.readFileSync(dir + "/wall-cards.js", "utf8"), env);
        vm.runInContext(fs.readFileSync(dir + "/site-map.js", "utf8"), env);
        const flush = () => new Promise(r => setImmediate(r));
        const tick = (n) => { while (n--) timers.forEach(fn => fn()); };
        (async () => {
          // 1) Direct unit check on monotonic SAWallFresh anchor (no wall-clock responseNowMs)
          const wf = env.window.SAWallFresh;
          assert.strictEqual(wf.responseNowMs, undefined, "responseNowMs must be replaced by monotonic design");
          const anc = wf.monotonicAnchor(smDoc, perf.ms);
          assert.strictEqual(anc.localDeadline(smDoc.sites[0].valid_until), perf.ms + 50 * 1000);
          assert.strictEqual(anc.isExpired(smDoc.sites[0].valid_until, perf.ms + 49 * 1000), false);
          assert.strictEqual(anc.isExpired(smDoc.sites[0].valid_until, perf.ms + 50 * 1000), true);

          // 2) Deliver response while browser clock is 60s fast: confirmed Down (50s left) must stay CRITICAL / Crit 1 / 1 down
          requests.shift().ok({status: 200, ok: true, headers: {get: () => ""}, json: async () => smDoc});
          await flush();
          assert(root.textContent.includes("Crit 1"), "Fast browser clock hid confirmed Down (expected Crit 1): " + root.textContent);
          assert(root.textContent.includes("1 site critical"), "Expected 1 site critical banner: " + root.textContent);
          assert(root.textContent.includes("1 down"), "Expected 1 down in table: " + root.textContent);

          // 3) Advance 40s (still 10s of server validity left): must STILL be confirmed Down
          clock.ms += 40 * 1000;
          perf.ms += 40 * 1000;
          tick(1);
          assert(root.textContent.includes("Crit 1"), "Confirmed Down disappeared 10s before true server expiry: " + root.textContent);

          // 4) Advance another 15s (server time = NOW+55 > NOW+50): Down expires -> must show stale-with-last-down, NEVER silently 0 down
          clock.ms += 15 * 1000;
          perf.ms += 15 * 1000;
          tick(1);
          const evExp = wf.evaluateSiteMap(smDoc, (smDoc.now + 55) * 1000);
          assert.strictEqual(evExp.sites[0].status, "stale", "Expired Down site must show stale status");
          assert.strictEqual(evExp.sites[0].last_down, 1, "Expired Down site must preserve last_down=1");
          assert.strictEqual(evExp.counts.last_down, 1, "Expired Down counts must preserve last_down=1");
          assert(root.textContent.includes("STALE (LAST DOWN)"), "Expired Down must show STALE (LAST DOWN): " + root.textContent);
          assert(root.textContent.includes("+1 last down"), "Expired Down must stay visible in down tally (+1 last down): " + root.textContent);
          assert(root.textContent.includes("1 last down"), "Expired Down must show 1 last down in node counts: " + root.textContent);
          assert(root.textContent.includes("1 site last known down"), "Expired Down banner must report last known down: " + root.textContent);

          // Open drawer and confirm last_down is preserved there too
          const rows = root.findAll(e => e.tag === "tr" && e.textContent.includes("xa01"));
          assert(rows.length >= 1, "Expected xa01 row");
          rows[0].click();
          const back = byId("sm-back");
          assert(back && back.textContent.includes("STALE (LAST DOWN)"), "Drawer must show STALE (LAST DOWN): " + (back && back.textContent));
          assert(back && back.textContent.includes("+1 last down"), "Drawer node counts must preserve +1 last down: " + (back && back.textContent));
        })().catch(e => { console.error(e); process.exit(1); });
        """
        res = subprocess.run(["node", "-e", js_harness, os.path.join(FILES, "static"), json.dumps(sm)],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_g7_1_delayed_request_keeps_expired_down_in_critical_tally(self):
        """Regression (a): request delayed 60s before server timestamps it - a fresh Down with 50s left
        is conservatively expired from send-time t0 and STILL stays in the critical tally as STALE (LAST DOWN)."""
        if not shutil.which("node"):
            self.skipTest("no node")
        import wall_health as wh
        srv_now = NOW + 60
        swis_snap = {
            "read_at": srv_now - 15,
            "nodes": [
                {"id": 1, "name": "npxa01rtr01", "ip": "192.0.2.1", "status_code": 2, "status_text": "Down",
                 "unmanaged": False, "last_sync": srv_now - 850, "resp": -1, "loss": 100},
            ],
            "connections": [], "volumes": [], "volumes_read": False, "interfaces": [], "interfaces_read": False,
            "groups": {}, "not_read": {}, "cut": False,
        }
        sm = wh.build_sitemap(
            swis_snap, {"state": "ok", "asof": srv_now - 15, "why": ""},
            wh.health_opts({}), wh.HealthTracker(), srv_now,
            site_map_coords={"xa01": [38.9, -77.0]},
        )
        self.assertEqual(sm["state"], "crit")
        self.assertEqual(sm["sites"][0]["down"], 1)
        self.assertEqual(sm["sites"][0]["valid_until"], float(srv_now + 50))

        js_harness = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const [dir, smJson] = process.argv.slice(1);
        const smDoc = JSON.parse(smJson);
        class Element {
          constructor(tag) {
            this.tag = tag || "div"; this.className = ""; this.attrs = {}; this.children = [];
            this.style = {}; this._listeners = {}; this._cls = new Set();
            this.classList = {
              add: (...cs) => cs.forEach(c => { this._cls.add(c); this._sync(); }),
              remove: (...cs) => cs.forEach(c => { this._cls.delete(c); this._sync(); }),
              toggle: (c, f) => { const on = f !== undefined ? !!f : !this._cls.has(c); if (on) this._cls.add(c); else this._cls.delete(c); this._sync(); },
              contains: (c) => this._cls.has(c) || this.className.split(/\s+/).includes(c),
            };
          }
          _sync() { this.className = Array.from(new Set((this.className ? this.className.split(/\s+/) : []).concat(Array.from(this._cls)).filter(Boolean))).join(" "); }
          setAttribute(k, v) { this.attrs[k] = String(v); if (k === "class") { this.className = String(v); this._cls = new Set(String(v).split(/\s+/).filter(Boolean)); } }
          getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
          get firstChild() { return this.children[0]; }
          appendChild(c) { this.children.push(c); return c; }
          removeChild(c) { const i = this.children.indexOf(c); if (i >= 0) this.children.splice(i, 1); }
          addEventListener(ev, fn) { (this._listeners[ev] = this._listeners[ev] || []).push(fn); }
          click() { (this._listeners.click || []).forEach(fn => fn({stopPropagation(){}, preventDefault(){}, target: this})); }
          findAll(pred, acc = []) {
            if (pred(this)) acc.push(this);
            for (const c of this.children) if (c && typeof c === "object") c.findAll(pred, acc);
            return acc;
          }
          querySelector(sel) {
            if (sel.startsWith("#")) return this.findAll(e => e.getAttribute("id") === sel.slice(1))[0] || null;
            const cls = sel.startsWith(".") ? sel.slice(1) : null;
            return this.findAll(e => cls ? e.className.split(/\s+/).includes(cls) : e.tag === sel)[0] || null;
          }
          querySelectorAll(sel) {
            if (sel.startsWith("#")) return this.findAll(e => e.getAttribute("id") === sel.slice(1));
            const cls = sel.startsWith(".") ? sel.slice(1) : null;
            return this.findAll(e => cls ? e.className.split(/\s+/).includes(cls) : e.tag === sel);
          }
          get textContent() { return this.children.map(c => (c && typeof c === "object") ? c.textContent : String(c)).join(" "); }
          set textContent(v) { this.children = [String(v == null ? "" : v)]; }
        }
        const root = new Element("div");
        root.setAttribute("id", "site-map");
        root.setAttribute("data-src", "/portal/api/sitemap");
        const body = new Element("body");
        body.appendChild(root);
        const byId = (id) => body.findAll(e => e.getAttribute("id") === id)[0] || null;
        const clock = {ms: (smDoc.now - 60) * 1000};
        const perf = {ms: 1000};
        const RealDate = Date;
        function FakeDate(...a) { return a.length ? new RealDate(...a) : new RealDate(clock.ms); }
        FakeDate.now = () => clock.ms;
        FakeDate.UTC = RealDate.UTC; FakeDate.parse = RealDate.parse; FakeDate.prototype = RealDate.prototype;
        const timers = [];
        const requests = [];
        const env = {
          Date: FakeDate, clock, perf, smDoc, root, body, byId, timers, requests,
          performance: {now: () => perf.ms},
          window: {addEventListener(){}, WALL_LAND: []},
          document: {
            documentElement: new Element("html"), body,
            getElementById: byId,
            createElement: (t) => new Element(t), createElementNS: (ns, t) => new Element(t),
            createTextNode: (t) => String(t), addEventListener(){}
          },
          location: {search: "?view=list", href: "https://portal.example.mil/portal/sitemap"},
          URLSearchParams,
          fetch: () => new Promise((ok, fail) => requests.push({ok, fail})),
          setInterval: (fn) => { timers.push(fn); return fn; },
          clearInterval() {},
          assert
        };
        env.globalThis = env;
        env.window.document = env.document;
        vm.createContext(env);
        vm.runInContext(fs.readFileSync(dir + "/wall-cards.js", "utf8"), env);
        vm.runInContext(fs.readFileSync(dir + "/site-map.js", "utf8"), env);
        const flush = () => new Promise(r => setImmediate(r));
        const tick = (n) => { while (n--) timers.forEach(fn => fn()); };
        (async () => {
          // Request was sent at perf=1000; delay 60s before server timestamps and replies
          perf.ms += 60 * 1000;
          clock.ms += 60 * 1000;
          requests.shift().ok({status: 200, ok: true, headers: {get: () => ""}, json: async () => smDoc});
          await flush();
          // Conservative send-time deadline (1000 + 50000 = 51000 <= 61000) expires the sample,
          // AND the Down stays visible in the critical tally as STALE (LAST DOWN) (never removed silently)
          assert(root.textContent.includes("STALE (LAST DOWN)"), "Delayed Down must show STALE (LAST DOWN): " + root.textContent);
          assert(root.textContent.includes("+1 last down"), "Delayed Down must stay in critical tally (+1 last down): " + root.textContent);
          assert(root.textContent.includes("1 site last known down"), "Delayed Down banner must report 1 site last known down: " + root.textContent);
          // Clicking the Crit tally filter still shows the expired-down site
          const critBtn = root.findAll(e => e.tag === "button" && e.textContent.includes("Crit") && e.textContent.includes("+1 last down"))[0];
          assert(critBtn, "Expected Crit tally button with +1 last down");
          critBtn.click();
          const rows = root.findAll(e => e.tag === "tr" && e.textContent.includes("xa01"));
          assert.strictEqual(rows.length, 1, "Crit filter must still include STALE (LAST DOWN) site xa01");
          assert(rows[0].textContent.includes("STALE (LAST DOWN)"), "Filtered row must show STALE (LAST DOWN)");

          // Subsequent non-delayed poll with fresh server timestamp must NOT be poisoned by prior delay: fresh Down with 50s left is Crit 1
          tick(60);
          assert(requests.length > 0, "Expected next poll fetch");
          const smFresh = JSON.parse(JSON.stringify(smDoc));
          smFresh.now = smDoc.now + 60;
          smFresh.feed.asof = smFresh.now - 15;
          smFresh.feed.valid_until = smFresh.now + 165;
          smFresh.sites[0].valid_until = smFresh.now + 50;
          if (Array.isArray(smFresh.sites[0].extra_members)) {
            smFresh.sites[0].extra_members = smFresh.sites[0].extra_members.map(em => [em[0], smFresh.now + 50]);
          }
          requests.shift().ok({status: 200, ok: true, headers: {get: () => ""}, json: async () => smFresh});
          await flush();
          assert(root.textContent.includes("Crit 1"), "Subsequent non-delayed poll must show Crit 1: " + root.textContent);
          assert(root.textContent.includes("1 site critical"), "Expected 1 site critical on fresh poll: " + root.textContent);
        })().catch(e => { console.error(e); process.exit(1); });
        """
        res = subprocess.run(["node", "-e", js_harness, os.path.join(FILES, "static"), json.dumps(sm)],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_g7_2_fast_browser_clock_corrects_up_turns_not_current_at_50s(self):
        """Regression (b): browser clock starts 60s fast then corrects backward at +55s -
        an Up sample expiring at +50s turns not-current at +50s and stays not-current at +55s."""
        if not shutil.which("node"):
            self.skipTest("no node")
        import wall_health as wh
        swis_snap = {
            "read_at": NOW - 15,
            "nodes": [
                {"id": 1, "name": "npxa01rtr01", "ip": "192.0.2.1", "status_code": 1, "status_text": "Up",
                 "unmanaged": False, "last_sync": NOW - 850, "resp": 2, "loss": 0},
            ],
            "connections": [], "volumes": [], "volumes_read": False, "interfaces": [], "interfaces_read": False,
            "groups": {}, "not_read": {}, "cut": False,
        }
        sm = wh.build_sitemap(
            swis_snap, {"state": "ok", "asof": NOW - 15, "why": ""},
            wh.health_opts({}), wh.HealthTracker(), NOW,
            site_map_coords={"xa01": [38.9, -77.0]},
        )
        self.assertEqual(sm["state"], "ok")
        self.assertEqual(sm["sites"][0]["valid_until"], float(NOW + 50))

        js_harness = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const [dir, smJson] = process.argv.slice(1);
        const smDoc = JSON.parse(smJson);
        class Element {
          constructor(tag) {
            this.tag = tag || "div"; this.className = ""; this.attrs = {}; this.children = [];
            this.style = {}; this._listeners = {}; this._cls = new Set();
            this.classList = {
              add: (...cs) => cs.forEach(c => { this._cls.add(c); this._sync(); }),
              remove: (...cs) => cs.forEach(c => { this._cls.delete(c); this._sync(); }),
              toggle: (c, f) => { const on = f !== undefined ? !!f : !this._cls.has(c); if (on) this._cls.add(c); else this._cls.delete(c); this._sync(); },
              contains: (c) => this._cls.has(c) || this.className.split(/\s+/).includes(c),
            };
          }
          _sync() { this.className = Array.from(new Set((this.className ? this.className.split(/\s+/) : []).concat(Array.from(this._cls)).filter(Boolean))).join(" "); }
          setAttribute(k, v) { this.attrs[k] = String(v); if (k === "class") { this.className = String(v); this._cls = new Set(String(v).split(/\s+/).filter(Boolean)); } }
          getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
          get firstChild() { return this.children[0]; }
          appendChild(c) { this.children.push(c); return c; }
          removeChild(c) { const i = this.children.indexOf(c); if (i >= 0) this.children.splice(i, 1); }
          addEventListener(ev, fn) { (this._listeners[ev] = this._listeners[ev] || []).push(fn); }
          click() { (this._listeners.click || []).forEach(fn => fn({stopPropagation(){}, preventDefault(){}, target: this})); }
          findAll(pred, acc = []) {
            if (pred(this)) acc.push(this);
            for (const c of this.children) if (c && typeof c === "object") c.findAll(pred, acc);
            return acc;
          }
          querySelector(sel) {
            if (sel.startsWith("#")) return this.findAll(e => e.getAttribute("id") === sel.slice(1))[0] || null;
            const cls = sel.startsWith(".") ? sel.slice(1) : null;
            return this.findAll(e => cls ? e.className.split(/\s+/).includes(cls) : e.tag === sel)[0] || null;
          }
          querySelectorAll(sel) {
            if (sel.startsWith("#")) return this.findAll(e => e.getAttribute("id") === sel.slice(1));
            const cls = sel.startsWith(".") ? sel.slice(1) : null;
            return this.findAll(e => cls ? e.className.split(/\s+/).includes(cls) : e.tag === sel);
          }
          get textContent() { return this.children.map(c => (c && typeof c === "object") ? c.textContent : String(c)).join(" "); }
          set textContent(v) { this.children = [String(v == null ? "" : v)]; }
        }

        // Part 1: site-map.js with browser clock starting 60s fast and correcting at +55s
        const root = new Element("div");
        root.setAttribute("id", "site-map");
        root.setAttribute("data-src", "/portal/api/sitemap");
        const body = new Element("body");
        body.appendChild(root);
        const byId = (id) => body.findAll(e => e.getAttribute("id") === id)[0] || null;
        const clock = {ms: (smDoc.now + 60) * 1000};
        const perf = {ms: 1000};
        const RealDate = Date;
        function FakeDate(...a) { return a.length ? new RealDate(...a) : new RealDate(clock.ms); }
        FakeDate.now = () => clock.ms;
        FakeDate.UTC = RealDate.UTC; FakeDate.parse = RealDate.parse; FakeDate.prototype = RealDate.prototype;
        const timers = [];
        const requests = [];
        const env = {
          Date: FakeDate, clock, perf, smDoc, root, body, byId, timers, requests,
          performance: {now: () => perf.ms},
          window: {addEventListener(){}, WALL_LAND: []},
          document: {
            documentElement: new Element("html"), body,
            getElementById: byId,
            createElement: (t) => new Element(t), createElementNS: (ns, t) => new Element(t),
            createTextNode: (t) => String(t), addEventListener(){}
          },
          location: {search: "?view=list", href: "https://portal.example.mil/portal/sitemap"},
          URLSearchParams,
          fetch: () => new Promise((ok, fail) => requests.push({ok, fail})),
          setInterval: (fn) => { timers.push(fn); return fn; },
          clearInterval() {},
          assert
        };
        env.globalThis = env;
        env.window.document = env.document;
        vm.createContext(env);
        vm.runInContext(fs.readFileSync(dir + "/wall-cards.js", "utf8"), env);
        vm.runInContext(fs.readFileSync(dir + "/site-map.js", "utf8"), env);
        const flush = () => new Promise(r => setImmediate(r));
        const tick = (n) => { while (n--) timers.forEach(fn => fn()); };

        // Part 2: wall-page.js with same browser clock jump
        const wRoot = new Element("div");
        wRoot.setAttribute("id", "wall");
        wRoot.setAttribute("data-src", "/api/wall");
        wRoot.setAttribute("data-test", "1");
        wRoot.setAttribute("data-view", "lights");
        const wClock = {ms: (smDoc.now + 60) * 1000};
        const wPerf = {ms: 2000};
        function WFakeDate(...a) { return a.length ? new RealDate(...a) : new RealDate(wClock.ms); }
        WFakeDate.now = () => wClock.ms;
        WFakeDate.UTC = RealDate.UTC; WFakeDate.parse = RealDate.parse; WFakeDate.prototype = RealDate.prototype;
        const wReqs = [];
        const wTimers = [];
        const wEnv = {
          Date: WFakeDate, wClock, wPerf,
          performance: {now: () => wPerf.ms},
          window: {location: {search: "?view=lights", origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=lights"},
                   scrollY: 0, scrollTo(){}, innerWidth: 1280, innerHeight: 800, addEventListener(){}, requestAnimationFrame(){}},
          document: {documentElement: new Element("html"), body: new Element("body"),
                     getElementById: (id) => id === "wall" ? wRoot : null,
                     createElement: (t) => new Element(t), createElementNS: (ns, t) => new Element(t),
                     createTextNode: (t) => String(t), querySelector: () => null, querySelectorAll: () => [], addEventListener(){}},
          location: {search: "?view=lights", origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=lights", replace(){}},
          URLSearchParams, Intl, localStorage: {getItem: () => null, setItem(){}},
          matchMedia: () => ({matches: false}),
          fetch: () => new Promise((ok, fail) => wReqs.push({ok, fail})),
          setInterval: (fn) => { wTimers.push(fn); return fn; }, setTimeout(){}, clearTimeout(){},
          assert
        };
        wEnv.globalThis = wEnv;
        wEnv.window.document = wEnv.document;
        vm.createContext(wEnv);
        vm.runInContext(fs.readFileSync(dir + "/wall-cards.js", "utf8"), wEnv);
        const wCode = fs.readFileSync(dir + "/wall-page.js", "utf8");
        const wHook = `
          window.__testWall = { getStatus: () => lightsCellStatus(W.lights_grid.services[0].cells.SITEA, lightsBoardStale(W.lights_grid)), render };
        })();`;
        vm.runInContext(wCode.replace(/\}\)\(\);\s*$/, () => wHook), wEnv);

        (async () => {
          // Deliver site-map response while browser clock is 60s fast
          requests.shift().ok({status: 200, ok: true, headers: {get: () => ""}, json: async () => smDoc});
          await flush();
          assert(root.textContent.includes("OK 1"), "Expected OK 1 at t=0: " + root.textContent);

          // Deliver wall-page response while browser clock is 60s fast
          const wallDoc = {
            now: smDoc.now, seconds: 60, late: 180, stale: 600, zone: "UTC",
            kinds: {}, areas: [], conds: [],
            feeds: {"sw:fleet": {name: "SolarWinds", state: "ok", asof: smDoc.now - 15, late: 180, stale: 600}},
            lights_grid: {
              mode: "matrix",
              feed: {state: "ok", asof: smDoc.now - 15, stale: false, mins: 0, late: 180, stale_s: 600, valid_until: smDoc.now + 165},
              sites: [{id: "SITEA", code: "SITEA", label: "SITEA", down: 0, warn: 0}],
              services: [{id: "mail", name: "Mail", pri: 1, down: 0, warn: 0,
                          cells: {SITEA: {status: "up", valid_until: smDoc.now + 50, counts: {up: 1, down: 0, warn: 0, total: 1}, nodes: []}}}],
              stats: {up: 1, down: 0, warn: 0, stale: 0, gray: 0, total: 1, total_nodes: 1},
              not_up: [], not_up_total: 0, warnings: []
            },
            vmware: {hosts: [], clusters: [], datastores: [], vcenters: [], hot: [], building: [], excluded: []},
            storage: {nodes: [0, 0], smRel: 0, ran: {}, excluded: []}
          };
          wReqs.shift().ok({status: 200, ok: true, headers: {get: () => ""}, json: async () => wallDoc});
          await flush();
          assert.strictEqual(wEnv.window.__testWall.getStatus(), "up", "Wall Up cell must be up at t=0");

          // +49s: still current (1s left)
          clock.ms += 49 * 1000; perf.ms += 49 * 1000;
          wClock.ms += 49 * 1000; wPerf.ms += 49 * 1000;
          tick(1);
          assert(root.textContent.includes("OK 1"), "Expected OK 1 at +49s: " + root.textContent);
          assert.strictEqual(wEnv.window.__testWall.getStatus(), "up", "Wall Up cell must still be up at +49s");

          // +50s: Up sample expires -> MUST turn NOT CURRENT at +50s
          clock.ms += 1 * 1000; perf.ms += 1 * 1000;
          wClock.ms += 1 * 1000; wPerf.ms += 1 * 1000;
          tick(1);
          assert(root.textContent.includes("NOT CURRENT"), "Up sample must turn NOT CURRENT at +50s: " + root.textContent);
          assert(root.textContent.includes("OK 0"), "Up sample must drop to OK 0 at +50s: " + root.textContent);
          assert.strictEqual(wEnv.window.__testWall.getStatus(), "stale", "Wall Up cell must turn stale at +50s");

          // +55s: browser clock corrects backward by 60s (NTP step) -> MUST STAY NOT CURRENT (never turn green again)
          perf.ms += 5 * 1000;
          clock.ms = (smDoc.now + 55) * 1000;
          wPerf.ms += 5 * 1000;
          wClock.ms = (smDoc.now + 55) * 1000;
          tick(1);
          assert(root.textContent.includes("NOT CURRENT"), "Up sample must stay NOT CURRENT after clock correction at +55s: " + root.textContent);
          assert(root.textContent.includes("OK 0"), "Up sample must stay OK 0 after clock correction at +55s: " + root.textContent);
          assert.strictEqual(wEnv.window.__testWall.getStatus(), "stale", "Wall Up cell must stay stale after clock correction at +55s");
        })().catch(e => { console.error(e); process.exit(1); });
        """
        res = subprocess.run(["node", "-e", js_harness, os.path.join(FILES, "static"), json.dumps(sm)],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(res.returncode, 0, res.stderr)


class Ancc147HttpTests(unittest.TestCase):
    def setUp(self):
        self.reader = _SampleSwisReader(age_s=20)
        self.base, self.stop = demo.portal(
            opts={"service_from": "group:svc_*", "site_from": "group:loc_*", "service_priority": {"Directory": 1, "Messaging": 2}, "tile_shape": "square"},
            fleet=self.reader,
        )
        self.addCleanup(self.stop)

    def _get(self, suffix):
        try:
            with urllib.request.urlopen(self.base + suffix, timeout=10) as r:
                return r.status, r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8")

    def test_api_wall_services_and_disabled_error(self):
        code, body = self._get("api/wall/services")
        self.assertEqual(code, 200)
        doc = json.loads(body)
        self.assertEqual(doc["tile_shape"], "square")
        self.assertGreaterEqual(doc["down_count"], 1)
        self.assertEqual(doc["network"]["counts"]["total"], 1)

        code_html, html = self._get("wall?view=services")
        self.assertEqual(code_html, 200)
        self.assertIn("wall-services.js", html)
        self.assertIn('data-tile-shape="square"', html)

        # Disabled monitor returns SA-ANCC-01
        url2, stop2 = demo.portal(fleet=None)
        self.addCleanup(stop2)
        try:
            urllib.request.urlopen(url2 + "api/wall/services", timeout=10)
            self.fail("Expected 404 when fleet is disabled")
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 404)
            self.assertEqual(json.loads(e.read().decode("utf-8"))["code"], "SA-ANCC-01")


@unittest.skipUnless(_find_browser(), "no headless chromium available")
class Ancc147BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        now_t = int(time.time())
        cls.reader = _SampleSwisReader(age_s=20)
        cls.portal_base, cls.stop_portal = demo.portal(
            opts={
                "service_from": "group:svc_*",
                "site_from": "group:loc_*",
                "service_priority": {"Directory": 1, "Messaging": 2},
                "tile_shape": "square",
            },
            fleet=cls.reader,
            collector=demo.FakeCollector(lambda: demo.view(now_t)),
            env_more={"PORTAL_WALL_NETWORK_VIEWS": "1"},
        )
        cls.drv_dir = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
        drv_dir = cls.drv_dir
        portal_root = cls.portal_base.rsplit("/portal/", 1)[0]

        class Wrapper(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path == "/__drv/drv.html":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(open(os.path.join(drv_dir, "drv.html"), "rb").read())
                    return
                if self.path == "/__drv/drv.js":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/javascript")
                    self.end_headers()
                    self.wfile.write(open(os.path.join(drv_dir, "drv.js"), "rb").read())
                    return
                try:
                    with urllib.request.urlopen(portal_root + self.path, timeout=15) as r:
                        code, ctype, data = r.status, r.headers.get("Content-Type", "text/html"), r.read()
                except urllib.error.HTTPError as e:
                    code, ctype, data = e.code, e.headers.get("Content-Type", "text/plain"), e.read()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.end_headers()
                self.wfile.write(data)

        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), Wrapper)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.stop_portal()
        shutil.rmtree(cls.drv_dir, True)

    def test_services_lights_and_opsmonitor_e2e(self):
        driver_code = r"""
        window.addEventListener("load", async () => {
          const out = {};
          const wait = (ms) => new Promise(r => setTimeout(r, ms));
          async function openFrame(path, w, h, waitSel) {
            const ifr = document.createElement("iframe");
            ifr.width = w; ifr.height = h; ifr.style.border = "0";
            ifr.src = path;
            document.body.appendChild(ifr);
            await new Promise(res => { ifr.onload = res; });
            const t0 = Date.now();
            while (Date.now() - t0 < 8000) {
              const doc = ifr.contentDocument;
              if (doc && (!waitSel || doc.querySelector(waitSel))) break;
              await wait(60);
            }
            await wait(120);
            return ifr;
          }
          try {

          // 1. SERVICES VIEW
          const fSvc = await openFrame("/portal/wall?view=services&freeze=1", 1280, 800, ".svc-row");
          const dS = fSvc.contentDocument;
          out.svc1280Fit = dS.documentElement.scrollWidth <= 1280;
          const rows = Array.from(dS.querySelectorAll(".svc-row:not(.is-net)"));
          out.svcFirstIsDir = rows[0] && rows[0].getAttribute("data-svc-id") === "directory";
          out.svcShareBtnText = rows[0] && rows[0].querySelector(".svc-share-row").textContent.trim();
          const netRow = dS.querySelector(".svc-row.is-net");
          out.netCollapsed = !!netRow && netRow.querySelector(".svc-net-toggle").getAttribute("aria-expanded") === "false";
          out.netShareText = netRow && netRow.querySelector(".svc-share-row").textContent.trim();

          rows[0].querySelector(".svc-row-chk").click();
          await wait(80);
          const rowsAfter = Array.from(dS.querySelectorAll(".svc-row:not(.is-net)"));
          const msgTile = rowsAfter[1].querySelector(".svc-tile");
          msgTile.dispatchEvent(new MouseEvent("click", {bubbles: true, ctrlKey: true}));
          await wait(80);
          out.selBarText = (dS.querySelector(".svc-selcount") || {}).textContent;
          out.hasShareSelBtn = (dS.body.textContent || "").includes("Share selected to Teams");
          const hexBtn = Array.from(dS.querySelectorAll(".svc-seg-btn")).find(b => b.textContent === "Hexagons");
          if (hexBtn) { hexBtn.click(); await wait(80); }
          out.hexTiles = dS.querySelectorAll(".svc-tile.shape-hex").length;
          const rptSvc = dS.getElementById("report-down-btn");
          out.svcReportBtn = rptSvc && !rptSvc.hidden && rptSvc.textContent.trim();
          if (rptSvc) { rptSvc.click(); await wait(120); }
          out.svcReportModal = !!dS.getElementById("sa-down-modal") && !dS.getElementById("sa-down-modal").hidden;

          const fSvc800 = await openFrame("/portal/wall?view=services&freeze=1", 800, 600, ".svc-row");
          fSvc800.contentDocument.documentElement.setAttribute("data-theme", "dark");
          await wait(120);
          out.svc800Fit = fSvc800.contentDocument.documentElement.scrollWidth <= 800;

          // 2. LIGHTS MATRIX (split Network & AD panels, zero X-scroll at 1280/800, full-width Not up below matrix)
          const fLmx = await openFrame("/portal/wall?view=lights&freeze=1", 1280, 800, ".lmx-table");
          const dL = fLmx.contentDocument;
          out.lmx1280Fit = dL.documentElement.scrollWidth <= 1280;
          out.lmxHasPri1 = (dL.body.textContent || "").includes("PRI 1");
          out.lmxHasUnknown = (dL.body.textContent || "").includes("Service Unknown");
          out.lmxHasOnTheWall = (dL.body.textContent || "").includes("On the wall now");
          out.lmxHasNoSite = (dL.body.textContent || "").includes("??");
          out.lmxHasPriNote = (dL.body.textContent || "").includes("portal_wall_service_priority");
          const pNet = dL.getElementById("panelNetwork");
          const pAd = dL.getElementById("panelAD");
          const bNet = dL.getElementById("openNetReportBtn");
          const bAd = dL.getElementById("openAdReportBtn");
          out.lmxSeparateHealthPanels = !!(pNet && pAd && bNet && bAd && !pNet.contains(pAd) && !pAd.contains(pNet));
          out.lmxNetBtnText = bNet ? bNet.textContent.trim() : "";
          out.lmxAdBtnText = bAd ? bAd.textContent.trim() : "";
          const mxCard = dL.querySelector(".lmx-card");
          const nuCard = dL.querySelector(".lmx-notup-card");
          const mxR = mxCard ? mxCard.getBoundingClientRect() : null;
          const nuR = nuCard ? nuCard.getBoundingClientRect() : null;
          out.lmxNotUpBelowFull = !!(mxR && nuR && nuR.top >= mxR.bottom - 1 && nuR.width >= mxR.width - 2);
          const nuStatuses = Array.from(dL.querySelectorAll(".lmx-nu-st")).map(x => x.textContent.trim());
          out.lmxNotUpWorstFirst = nuStatuses.length >= 2 && nuStatuses[0] === "DOWN" && nuStatuses[1] === "WARN";
          const cellBtn = dL.querySelector(".lmx-cell.st-down");
          out.lmxHasTip = !!(cellBtn && cellBtn.getAttribute("data-tip"));
          if (cellBtn) { cellBtn.click(); await wait(120); }
          out.lmxModalOpens = !!dL.querySelector("#dsBack.on");
          out.lmxModalShare = !!(dL.querySelector("#dsCard .share-teams"));
          const closeBtn = dL.querySelector("#dsCard .x");
          if (closeBtn) { closeBtn.click(); await wait(80); }
          // Clicking AD panel button opens AD report (and Network opens Network)
          if (bAd) { bAd.click(); await wait(200); }
          out.lmxAdBtnOpensAd = !!(dL.querySelector(".wh-ttl h1") && dL.querySelector(".wh-ttl h1").textContent.includes("Active Directory"));
          const lmxBarBtn = dL.querySelector('#anccBar [data-ancc-view="lights"]');
          if (lmxBarBtn) { lmxBarBtn.click(); await wait(160); }
          const bNet2 = dL.getElementById("openNetReportBtn");
          if (bNet2) { bNet2.click(); await wait(200); }
          out.lmxNetBtnOpensNet = !!(dL.querySelector(".wh-ttl h1") && dL.querySelector(".wh-ttl h1").textContent.includes("Network"));
          if (lmxBarBtn) { lmxBarBtn.click(); await wait(160); }
          // Clicking a service row opens that service's own page
          const svcRowBtn = dL.querySelector(".lmx-svc-btn");
          out.lmxHasSvcRowBtn = !!svcRowBtn;
          if (svcRowBtn) { svcRowBtn.click(); await wait(350); }
          out.svcDetailPageOpen = !!dL.querySelector(".svc-detail-hd") && !!dL.querySelector(".svc-dt-tbl");
          const fLmx800 = await openFrame("/portal/wall?view=lights&freeze=1", 800, 600, ".lmx-stacked");
          fLmx800.contentDocument.documentElement.setAttribute("data-theme", "dark");
          await wait(120);
          out.lmx800Fit = fLmx800.contentDocument.documentElement.scrollWidth <= 800;
          out.lmx800StackedVisible = fLmx800.contentDocument.defaultView.getComputedStyle(fLmx800.contentDocument.querySelector(".lmx-stacked")).display !== "none";

          // 2b. NETWORK & AD ARE TWO SEPARATE VIEWS + ITEM 7 SHARE TO TEAMS MULTI-SELECT TEXT
          const anccBtns = Array.from(dS.querySelectorAll(".ancc-vbtn")).map(b => b.getAttribute("data-ancc-view"));
          out.anccHasNet = anccBtns.includes("network");
          out.anccHasAd = anccBtns.includes("ad");
          out.anccHasCombinedHealth = anccBtns.includes("health");
          const pc = fSvc.contentWindow.SAPortalCopy;
          const shareMulti = pc.formatAllShown([
            {host: "vol_crit1 [DS-CRIT1]", sev: "critical", worst: "97.2% · 12 GB free", findings: [{sev: "critical", title: "vol_crit1 (97.2% used)"}]},
            {host: "vol_warn1 [DS-WARN1]", sev: "warning", worst: "89.1% · 45 GB free", findings: [{sev: "warning", title: "vol_warn1 (89.1% used)"}]},
            {host: "vol_warn2 [DS-WARN2]", sev: "warning", worst: "86.4% · 60 GB free", findings: [{sev: "warning", title: "vol_warn2 (86.4% used)"}]},
            {host: "vol_ok1 [DS-OK1]", sev: "ok", worst: "40.0% · 500 GB free", findings: []},
            {host: "vol_ok2 [DS-OK2]", sev: "ok", worst: "35.0% · 600 GB free", findings: []},
            {host: "vol_ok3 [DS-OK3]", sev: "ok", worst: "20.0% · 800 GB free", findings: []}
          ], {site: "SITEA", report: "NetApp storage operations", itemWord: "volume"});
          out.sharePlain = shareMulti.plain;

          // 3. OPS MONITOR (svc_* services with site tags inside; no loc_* / net_* / os_* / org / MAPS-GUID cards)
          const fMon = await openFrame("/portal/wall?view=monitor&freeze=1", 1280, 800, ".fl-dcard");
          const dM = fMon.contentDocument;
          out.mon1280Fit = dM.documentElement.scrollWidth <= 1280;
          out.monDownCards = dM.querySelectorAll(".fl-dcard").length;
          out.monFoldRows = dM.querySelectorAll(".fl-fold-row").length;
          out.monHealthBars = dM.querySelectorAll(".fl-hbar").length;
          out.monSiteTags = dM.querySelectorAll(".fl-site-tag").length;
          out.monTileSiteTags = dM.querySelectorAll(".fl-nt-site").length;
          out.monSvcCodes = Array.from(dM.querySelectorAll(".fl-svc-code")).map(x => x.textContent.trim());
          out.monSvcHeaders = Array.from(dM.querySelectorAll(".fl-dcard-ttl b, .fl-fold-name")).map(x => x.textContent.trim());
          out.monTileSwGroups = Array.from(dM.querySelectorAll(".fl-nt-src.is-sw[data-sw-group-tag]")).map(x => x.getAttribute("data-raw-group") || "");
          const siteTagBtn = dM.querySelector(".fl-dcard .fl-site-tag");
          const tilesBefore = dM.querySelectorAll(".fl-dcard .fl-ntile").length;
          if (siteTagBtn) { siteTagBtn.click(); await wait(80); }
          const tilesAfter = dM.querySelectorAll(".fl-dcard .fl-ntile").length;
          out.monSiteFilterWorks = tilesBefore > 0 && tilesAfter <= tilesBefore && !!dM.querySelector(".fl-site-tag.is-active");
          if (dM.querySelector(".fl-site-tag.is-active")) { dM.querySelector(".fl-site-tag.is-active").click(); await wait(80); }
          const csM = (sel) => { const el = dM.querySelector(sel); return el ? parseFloat(dM.defaultView.getComputedStyle(el).fontSize) : 0; };
          out.monBodyPx = csM(".fl-ntile");
          out.monSiteTagPx = csM(".fl-site-tag");
          out.monCtxPx = csM(".fl-ctx-note");
          out.monGroupPx = csM(".fl-dcard-ttl b");
          out.monFoldNamePx = csM(".fl-fold-name");
          out.monFoldCntPx = csM(".fl-fold-cnt");
          out.monWordPx = csM(".fl-fold-word");
          out.monPillPx = csM(".fl-pills .pill");
          const hbEl = dM.querySelector(".fl-hbar");
          out.monHbarPx = hbEl ? hbEl.getBoundingClientRect().height : 0;
          const dCards = Array.from(dM.querySelectorAll(".fl-dcard"));
          out.monDownOnePerRow = dCards.length < 2 || dCards[1].getBoundingClientRect().top >= dCards[0].getBoundingClientRect().bottom - 1;
          const firstFold = dM.querySelector(".fl-fold-row");
          if (firstFold) { firstFold.click(); await wait(80); }
          out.monFoldExpanded = dM.querySelectorAll(".fl-fold-body").length;
          const monText = dM.body.textContent || "";
          out.monHasNetGroup = monText.includes("net_Switches");
          out.monHasOsGroup = monText.includes("os_Linux");
          out.monHasLocGroup = monText.includes("loc_SITEA") || monText.includes("loc_SITEB");
          const panelsBtn = dM.querySelector(".fl-panels-btn");
          out.monPanelsBtn = !!(panelsBtn && panelsBtn.textContent.includes("Panels"));
          if (panelsBtn) { panelsBtn.click(); await wait(120); }
          out.monDrawerOpen = !!dM.querySelector(".fl-drawer.on");
          const fMon800 = await openFrame("/portal/wall?view=monitor&freeze=1", 800, 600, ".fl-dcard");
          fMon800.contentDocument.documentElement.setAttribute("data-theme", "dark");
          await wait(120);
          out.mon800Fit = fMon800.contentDocument.documentElement.scrollWidth <= 800;

          document.getElementById("res").textContent = "OK147:" + JSON.stringify(out);
          } catch (err) {
            document.getElementById("res").textContent = "ERR147:" + String(err && err.stack || err) + " :: " + JSON.stringify(out);
          }
        });
        """
        with open(os.path.join(self.drv_dir, "drv.js"), "w", encoding="utf-8") as fh:
            fh.write(driver_code)
        with open(os.path.join(self.drv_dir, "drv.html"), "w", encoding="utf-8") as fh:
            fh.write('<!doctype html><html><body><pre id="res"></pre><script src="/__drv/drv.js"></script></body></html>')

        prof_dir = os.path.join(self.drv_dir, "chrome-prof")
        os.makedirs(prof_dir, exist_ok=True)
        args = [
            _find_browser(),
            "--no-sandbox",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--user-data-dir=" + prof_dir,
            "--hide-scrollbars",
            "--window-size=1600,1000",
            "--virtual-time-budget=30000",
            "--dump-dom",
            f"http://127.0.0.1:{self.port}/__drv/drv.html",
        ]
        if not _find_browser().endswith("chrome-headless-shell"):
            args.insert(1, "--headless=new")
        dom = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=90).stdout
        m = re.search(r"OK147:(\{.*?\})", dom)
        self.assertIsNotNone(m, dom[-600:])
        res = json.loads(m.group(1))
        self.assertTrue(res["svc1280Fit"], res)
        self.assertTrue(res["svc800Fit"], res)
        self.assertTrue(res["svcFirstIsDir"], res)
        self.assertEqual(res["svcShareBtnText"], "Share service (3)", res)
        self.assertTrue(res["netCollapsed"], res)
        self.assertEqual(res["netShareText"], "Share service (1)", res)
        self.assertIn("4 selected", res["selBarText"], res)
        self.assertTrue(res["hasShareSelBtn"], res)
        self.assertGreater(res["hexTiles"], 0, res)
        self.assertRegex(res["svcReportBtn"], r"^Report nodes down \([1-9]\d*\)", res)
        self.assertTrue(res["svcReportModal"], res)

        self.assertTrue(res["lmx1280Fit"], res)
        self.assertTrue(res["lmx800Fit"], res)
        self.assertTrue(res["lmx800StackedVisible"], res)
        self.assertTrue(res["lmxHasPri1"], res)
        self.assertFalse(res["lmxHasUnknown"], res)
        self.assertFalse(res["lmxHasOnTheWall"], res)
        self.assertTrue(res["lmxHasNoSite"], res)
        self.assertTrue(res["lmxHasPriNote"], res)
        self.assertTrue(res["lmxSeparateHealthPanels"], res)
        self.assertIn("Open Network report", res["lmxNetBtnText"], res)
        self.assertIn("Open AD report", res["lmxAdBtnText"], res)
        self.assertTrue(res["lmxNotUpBelowFull"], res)
        self.assertTrue(res["lmxNotUpWorstFirst"], res)
        self.assertTrue(res["lmxHasTip"], res)
        self.assertTrue(res["lmxModalOpens"], res)
        self.assertTrue(res["lmxModalShare"], res)
        self.assertTrue(res["lmxAdBtnOpensAd"], res)
        self.assertTrue(res["lmxNetBtnOpensNet"], res)
        self.assertTrue(res["lmxHasSvcRowBtn"], res)
        self.assertTrue(res["svcDetailPageOpen"], res)

        self.assertTrue(res["anccHasNet"], res)
        self.assertTrue(res["anccHasAd"], res)
        self.assertFalse(res["anccHasCombinedHealth"], res)
        sp = res["sharePlain"]
        self.assertIn("vol_crit1", sp)
        self.assertIn("vol_warn1", sp)
        self.assertIn("vol_warn2", sp)
        self.assertIn("3 volumes OK", sp)
        self.assertNotIn("vol_ok1", sp)
        self.assertNotIn("vol_ok2", sp)
        self.assertNotIn("vol_ok3", sp)

        self.assertTrue(res["mon1280Fit"], res)
        self.assertTrue(res["mon800Fit"], res)
        self.assertGreaterEqual(res["monDownCards"], 1, res)
        self.assertGreaterEqual(res["monFoldRows"], 3, res)
        self.assertGreaterEqual(res["monHealthBars"], 3, res)
        self.assertGreaterEqual(res["monSiteTags"], 4, res)
        self.assertGreaterEqual(res["monTileSiteTags"], 2, res)
        self.assertIn("Directory", res["monSvcHeaders"], res)
        self.assertEqual([c for c in res["monSvcCodes"] if c.lower().startswith("svc_")], [], res)
        self.assertIn("svc_Directory", res["monTileSwGroups"], res)
        self.assertTrue(res["monSiteFilterWorks"], res)
        self.assertGreaterEqual(res["monBodyPx"], 14, res)
        self.assertGreaterEqual(res["monSiteTagPx"], 14, res)
        self.assertGreaterEqual(res["monCtxPx"], 14, res)
        self.assertGreaterEqual(res["monGroupPx"], 16, res)
        self.assertGreaterEqual(res["monFoldNamePx"], 16, res)
        self.assertGreaterEqual(res["monFoldCntPx"], 16, res)
        self.assertGreaterEqual(res["monWordPx"], 14, res)
        self.assertGreaterEqual(res["monPillPx"], 16, res)
        self.assertGreaterEqual(res["monHbarPx"], 10, res)
        self.assertTrue(res["monDownOnePerRow"], res)
        self.assertEqual(res["monFoldExpanded"], 1, res)
        self.assertFalse(res["monHasNetGroup"], res)
        self.assertFalse(res["monHasOsGroup"], res)
        self.assertFalse(res["monHasLocGroup"], res)
        self.assertTrue(res["monPanelsBtn"], res)
        self.assertTrue(res["monDrawerOpen"], res)

    def test_codex5_lights_ad_row_targets_ad_not_health(self):
        now_t = int(time.time())
        base_no_fleet, stop_no_fleet = demo.portal(
            fleet=None,
            collector=demo.FakeCollector(lambda: demo.view(now_t)),
        )
        self.addCleanup(stop_no_fleet)
        drv_script = r"""
        window.addEventListener("load", async () => {
          const wait = (ms) => new Promise(r => setTimeout(r, ms));
          const ifr = document.createElement("iframe");
          ifr.width = 1280; ifr.height = 800; ifr.style.border = "0";
          ifr.src = "__URL__";
          document.body.appendChild(ifr);
          await new Promise(res => { ifr.onload = res; });
          const t0 = Date.now();
          while (Date.now() - t0 < 8000) {
            if (ifr.contentDocument && ifr.contentDocument.querySelector(".ancc-mx-svc-hd")) break;
            await wait(60);
          }
          await wait(120);
          const doc = ifr.contentDocument;
          const rows = Array.from(doc.querySelectorAll(".ancc-mx-svc-hd"));
          const adBtn = rows.find(b => (b.textContent || "").includes("Active Directory"));
          const netBtn = rows.find(b => (b.textContent || "").includes("Network"));
          const adGoto = adBtn ? adBtn.getAttribute("data-goto") : "";
          const netGoto = netBtn ? netBtn.getAttribute("data-goto") : "";
          if (adBtn) { adBtn.click(); await wait(250); }
          const adTitle = (doc.querySelector(".wh-ttl h1") || {}).textContent || "";
          document.getElementById("res").textContent = "CODEX5:" + JSON.stringify({adGoto, netGoto, adTitle});
        });
        """.replace("__URL__", "/portal/wall?view=lights&freeze=1")
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as td:
            html_p = os.path.join(td, "c5.html")
            js_p = os.path.join(td, "c5.js")
            prof = os.path.join(td, "prof")
            os.makedirs(prof, exist_ok=True)
            with open(js_p, "w", encoding="utf-8") as fh:
                fh.write(drv_script)
            with open(html_p, "w", encoding="utf-8") as fh:
                fh.write('<!doctype html><html><body><pre id="res"></pre><script src="c5.js"></script></body></html>')
            # Serve via tiny local HTTP server so iframe is same-origin with base_no_fleet
            portal_root = base_no_fleet.rsplit("/portal/", 1)[0]

            class H(BaseHTTPRequestHandler):
                def log_message(self, *a):
                    pass

                def do_GET(self):
                    if self.path == "/__c5/c5.html":
                        self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.end_headers()
                        self.wfile.write(open(html_p, "rb").read()); return
                    if self.path == "/__c5/c5.js":
                        self.send_response(200); self.send_header("Content-Type", "application/javascript"); self.end_headers()
                        self.wfile.write(open(js_p, "rb").read()); return
                    try:
                        with urllib.request.urlopen(portal_root + self.path, timeout=15) as r:
                            code, ct, data = r.status, r.headers.get("Content-Type", "text/html"), r.read()
                    except urllib.error.HTTPError as e:
                        code, ct, data = e.code, e.headers.get("Content-Type", "text/plain"), e.read()
                    self.send_response(code); self.send_header("Content-Type", ct); self.end_headers(); self.wfile.write(data)

            srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            self.addCleanup(srv.shutdown)
            self.addCleanup(srv.server_close)
            url_c5 = f"http://127.0.0.1:{srv.server_address[1]}/__c5/c5.html"
            args = [
                _find_browser(), "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage",
                "--user-data-dir=" + prof, "--hide-scrollbars", "--window-size=1280,800",
                "--virtual-time-budget=20000", "--dump-dom", url_c5,
            ]
            if not _find_browser().endswith("chrome-headless-shell"):
                args.insert(1, "--headless=new")
            dom = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=60).stdout
        m = re.search(r"CODEX5:(\{.*?\})", dom)
        self.assertIsNotNone(m, dom[-500:])
        res = json.loads(m.group(1))
        self.assertEqual(res["adGoto"], "ad", res)
        self.assertEqual(res["netGoto"], "network", res)
        self.assertIn("Active Directory", res["adTitle"], res)


if __name__ == "__main__":
    unittest.main(verbosity=1)
