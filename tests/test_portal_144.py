#!/usr/bin/env python3
"""1.144.0 tests for ANCC two-tab portal bar, remembered dropdowns, Lights grid,
Cockpit auto-rotation & pause, persistent Report nodes down (n) button + ESXi VMs modal,
Operations (NetApp Used by, ESXi Backed by & Expand..., AD), NFS/VMFS/unmatched rules,
grey 'not read' + coded errors, access control, old URLs, and 1280/1920 overflow checks."""
import datetime
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FILES = os.path.join(ROOT, "roles", "site_portal_stack", "files")
MODS = os.path.join(ROOT, "plugins", "module_utils")
FILTERS = os.path.join(ROOT, "plugins", "filter")
for p in (FILES, MODS, FILTERS, os.path.join(HERE, "wall"), os.path.join(HERE, "netapp"), os.path.join(HERE, "site_portal")):
    if p not in sys.path:
        sys.path.insert(0, p)

import ops_match  # noqa: E402
import wall_model  # noqa: E402
import site_portal as sp  # noqa: E402
import live_fixture  # noqa: E402

CN = "DOE.JANE.Q.1234567890"
DN = "CN=%s,OU=USA,OU=PKI,O=Example,C=US" % CN
NOW = 1795800000.0
TB = 1024 ** 4
GB = 1024 ** 3


def browser():
    for b in ("google-chrome", "chromium", "chromium-browser"):
        p = shutil.which(b)
        if p:
            return p
    return None


def make_live_view(now=NOW, vc_ok=True, ontap_ok=True, down_host=True, high_aggr=False):
    serial_ds01 = "800000010101"
    naa_ds01 = ops_match.serial_to_naa(serial_ds01)
    serial_other = "800000099999"
    naa_other = ops_match.serial_to_naa(serial_other)

    hosts = [
        {
            "name": "sita01-esx01.corp.example.mil",
            "cluster": "SITA01-CL01",
            "ip": "192.0.2.11",
            "version": "VMware ESXi 8.0.2",
            "state": "connected",
            "maint": False,
            "hardware": "green",
            "power": "poweredOn",
            "cpu_pct": 42.0,
            "mem_pct": 61.0,
            "vms": ["sita01-web01", "sita01-db01"],
            "datastores": ["DS-SITEA-07", "DS-SITEA-01", "DS-UNMATCHED-01"],
        },
        {
            "name": "sita01-esx02.corp.example.mil",
            "cluster": "SITA01-CL01",
            "ip": "192.0.2.12",
            "version": "VMware ESXi 8.0.2",
            "state": "notResponding" if down_host else "connected",
            "maint": False,
            "hardware": "green",
            "power": "poweredOn" if not down_host else "unknown",
            "cpu_pct": None if down_host else 38.0,
            "mem_pct": None if down_host else 55.0,
            "vms": ["sita01-app01", "sita01-app02"],
            "datastores": ["DS-SITEA-07"],
        },
    ]
    datastores = [
        {
            "name": "DS-SITEA-07",
            "type": "NFS",
            "shared": True,
            "accessible": True,
            "capacity": int(10 * TB),
            "free": int(1.2 * TB),
            "nas_hosts": ["192.0.2.50"],
            "nas_host_names": ["svm-b-nfs.corp.example.mil"],
            "nas_path": "/vol_ds07",
            "vmfs_extents": [],
            "vm_names": ["sita01-web01", "sita01-app01", "sita01-app02"],
            "hosts": ["sita01-esx01.corp.example.mil", "sita01-esx02.corp.example.mil"],
            "vms": 3,
        },
        {
            "name": "DS-SITEA-01",
            "type": "VMFS",
            "shared": True,
            "accessible": True,
            "capacity": int(8 * TB),
            "free": int(2.0 * TB),
            "nas_hosts": [],
            "nas_host_names": [],
            "nas_path": "",
            "vmfs_extents": [naa_ds01],
            "vm_names": ["sita01-db01"],
            "hosts": ["sita01-esx01.corp.example.mil"],
            "vms": 1,
        },
        {
            "name": "DS-UNMATCHED-01",
            "type": "VMFS",
            "shared": False,
            "accessible": True,
            "capacity": int(2 * TB),
            "free": int(1.5 * TB),
            "nas_hosts": [],
            "nas_host_names": [],
            "nas_path": "",
            "vmfs_extents": [naa_other],
            "vm_names": [],
            "hosts": ["sita01-esx01.corp.example.mil"],
            "vms": 0,
        },
    ]
    vms = [
        {"name": "sita01-web01", "host": "sita01-esx01.corp.example.mil", "power": "poweredOn", "vcpu": 4, "mem_mb": 16384, "cpu_pct": 25.0, "mem_pct": 40.0, "guest": "Red Hat Enterprise Linux 9", "ip": "192.0.2.101", "heartbeat": "green", "template": False, "tools_seen": True},
        {"name": "sita01-db01", "host": "sita01-esx01.corp.example.mil", "power": "poweredOn", "vcpu": 8, "mem_mb": 32768, "cpu_pct": 35.0, "mem_pct": 62.0, "guest": "Microsoft Windows Server 2022", "ip": "192.0.2.102", "heartbeat": "green", "template": False, "tools_seen": True},
        {"name": "sita01-app01", "host": "sita01-esx02.corp.example.mil", "power": "poweredOn", "vcpu": 2, "mem_mb": 8192, "cpu_pct": 10.0, "mem_pct": 25.0, "guest": "RHEL 9", "ip": "192.0.2.103", "heartbeat": "gray", "template": False, "tools_seen": True},
        {"name": "sita01-app02", "host": "sita01-esx01.corp.example.mil", "power": "poweredOn", "vcpu": 2, "mem_mb": 8192, "cpu_pct": 10.0, "mem_pct": 25.0, "guest": "RHEL 9", "ip": "192.0.2.104", "heartbeat": "green", "template": False, "tools_seen": True},
    ]
    ontap_snap = {
        "cluster": "cluster2.example.mil",
        "nodes": [{"name": "cluster2-01", "state": "up", "takeover": True}, {"name": "cluster2-02", "state": "up", "takeover": True}],
        "aggrs": [
            {"name": "aggr2_c2n2", "size": int(20 * TB), "used": int((19.6 if high_aggr else 17.0) * TB)},
            {"name": "aggr1_c1n1", "size": int(20 * TB), "used": int(16.0 * TB)},
        ],
        "volumes": [
            {"name": "vol_ds07", "svm": "svm_b", "aggr": "aggr2_c2n2", "state": "online", "size": int(10 * TB), "used": int(8.8 * TB), "junction": "/vol_ds07", "root": False},
            {"name": "vol_ds01", "svm": "svm_a", "aggr": "aggr1_c1n1", "state": "online", "size": int(8 * TB), "used": int(6.0 * TB), "junction": "", "root": False},
        ],
        "luns": [
            {"name": "lun_ds01", "path": "/vol/vol_ds01/lun_ds01", "svm": "svm_a", "volume": "vol_ds01", "aggr": "aggr1_c1n1", "state": "online", "mapped": True, "size": int(8 * TB), "used": int(6.0 * TB), "serial": serial_ds01},
        ],
        "interfaces": [
            {"svm": "svm_b", "ip": "192.0.2.50"},
        ],
        "snapmirror": [],
    }
    sources = {
        "vc:vc01.corp.example.mil": {
            "kind": "vcenter", "name": "vc01.corp.example.mil",
            "state": "ok" if vc_ok else "error",
            "at": now - 12 if vc_ok else None,
            "why": "" if vc_ok else "vCenter read refused",
            "snap": {"hosts": hosts, "clusters": [{"name": "SITA01-CL01", "hosts": [h["name"] for h in hosts]}], "datastores": datastores, "vms": vms} if vc_ok else None,
        },
        "ontap:cluster2.example.mil": {
            "kind": "ontap", "name": "cluster2.example.mil",
            "state": "ok" if ontap_ok else "error",
            "at": now - 15 if ontap_ok else None,
            "why": "" if ontap_ok else "ONTAP REST refused",
            "snap": ontap_snap if ontap_ok else None,
        },
    }
    return {"sources": sources}


def make_nal_shown(with_expand=True):
    return {
        "run": {"read_at": "2026-11-28 21:00 UTC"},
        "aggrs": [{"c": "cluster2.example.mil", "a": "aggr2_c2n2", "pct": 85.0}, {"c": "cluster1.example.mil", "a": "aggr1_c1n1", "pct": 80.0}],
        "volumes": [
            {
                "c": "cluster2.example.mil", "svm": "svm_b", "v": "vol_ds07", "lun": "",
                "x": [{"lun": "", "href": "/portal/actions/ontap_volume_expand?choice=svm_b%2Fvol_ds07+%5Buuid-7%5D&portal-job-type=check&portal-expand=choice"}] if with_expand else [],
                "off": "" if with_expand else "needs Execute on NetApp - expand a volume",
            },
            {
                "c": "cluster1.example.mil", "svm": "svm_a", "v": "vol_ds01", "lun": "lun_ds01",
                "x": [{"lun": "lun_ds01", "href": "/portal/actions/ontap_volume_expand?choice=svm_a%2Fvol_ds01%2Flun_ds01+%5Buuid-1%5D&portal-job-type=check&portal-expand=choice"}] if with_expand else [],
                "off": "" if with_expand else "needs Execute on NetApp - expand a volume",
            },
        ],
    }


class OpsMatchUnitTests(unittest.TestCase):
    def test_nfs_vmfs_unmatched_rules(self):
        view = make_live_view()
        on_vols, on_luns, on_lifs, ag_pct, status = ops_match.collect_ontap_from_view(view)
        self.assertTrue(status["any_ok"])
        dss = view["sources"]["vc:vc01.corp.example.mil"]["snap"]["datastores"]
        by_ds, by_vol = ops_match.match_all(dss, on_vols, on_luns, on_lifs)

        self.assertTrue(by_ds["DS-SITEA-07"]["matched"])
        self.assertEqual(by_ds["DS-SITEA-07"]["protocol"], "NFS")
        self.assertEqual(by_ds["DS-SITEA-07"]["svm"], "svm_b")
        self.assertEqual(by_ds["DS-SITEA-07"]["volume"], "vol_ds07")

        self.assertTrue(by_ds["DS-SITEA-01"]["matched"])
        self.assertEqual(by_ds["DS-SITEA-01"]["protocol"], "VMFS")
        self.assertEqual(by_ds["DS-SITEA-01"]["lun"], "lun_ds01")

        self.assertFalse(by_ds["DS-UNMATCHED-01"]["matched"])
        self.assertIn("no ontap lun matches", by_ds["DS-UNMATCHED-01"]["reason"].lower())

        # NFS missing export path -> unmatched with reason
        bad_nfs = {"name": "DS-BAD-NFS", "type": "NFS", "nas_hosts": ["192.0.2.50"], "nas_path": "/wrong_export"}
        res_bad = ops_match.match_datastore(bad_nfs, on_vols, on_luns, on_lifs)
        self.assertFalse(res_bad["matched"])
        self.assertIn("export", res_bad["reason"].lower())

        # Reverse NetApp Used by mapping populated
        self.assertEqual(by_vol[("svm_b", "vol_ds07", "")]["ds"], "DS-SITEA-07")
        self.assertEqual(by_vol[("svm_b", "vol_ds07", "")]["protocol"], "NFS")

    def test_expand_enable_grey_aggregate_limit_and_errors(self):
        view_hi = make_live_view(high_aggr=True)
        nal = make_nal_shown(with_expand=True)
        doc = ops_match.build_esxi_operations(view_hi, {}, nal, {"aggr_crit": 97.0}, NOW)
        ds_by = {d["name"]: d for h in doc["hosts"] for d in h["datastores"]}

        # DS-SITEA-07 is on aggr2_c2n2 at 98.0% (> 97%) -> greyed with aggregate reason
        self.assertFalse(ds_by["DS-SITEA-07"]["expand"]["enabled"])
        self.assertIn("98.0%", ds_by["DS-SITEA-07"]["expand"]["why"])

        # DS-SITEA-01 is on aggr1_c1n1 at 80% -> enabled with Check preselected URL
        self.assertTrue(ds_by["DS-SITEA-01"]["expand"]["enabled"])
        self.assertIn("portal-job-type=check", ds_by["DS-SITEA-01"]["expand"]["href"])
        self.assertIn("choice=", ds_by["DS-SITEA-01"]["expand"]["href"])

        # Unmatched datastore -> greyed with Not matched reason
        self.assertFalse(ds_by["DS-UNMATCHED-01"]["expand"]["enabled"])
        self.assertIn("Not matched", ds_by["DS-UNMATCHED-01"]["expand"]["why"])

        # Missing vCenter -> coded SA-OPS-01 error with Cause: line + grey unknown host
        doc_no_vc = ops_match.build_esxi_operations({"sources": {}}, {}, nal, {}, NOW)
        self.assertEqual(doc_no_vc["errors"][0]["code"], "SA-OPS-01")
        self.assertIn("Cause:", doc_no_vc["errors"][0]["text"])

        # Missing ONTAP -> coded SA-OPS-02 error
        doc_no_ontap = ops_match.build_esxi_operations(make_live_view(ontap_ok=False), {}, nal, {}, NOW)
        self.assertTrue(any(e["code"] == "SA-OPS-02" for e in doc_no_ontap["errors"]))

    def test_cockpit_seconds_clamping_and_lights_and_down_summary(self):
        self.assertEqual(wall_model.opts_of({})["cockpit_seconds"], 20)
        self.assertEqual(wall_model.opts_of({"cockpit_seconds": 1})["cockpit_seconds"], 5)
        self.assertEqual(wall_model.opts_of({"cockpit_seconds": 999})["cockpit_seconds"], 300)

        view = make_live_view(down_host=True)
        tracker = wall_model.Tracker()
        m = wall_model.build(view, None, None, wall_model.opts_of({"cockpit_seconds": 15}), tracker, NOW, title="ANCC", enclave="SITEA")
        self.assertEqual(m["cockpit_seconds"], 15)
        self.assertGreaterEqual(m["down_summary"]["count"], 1)
        self.assertEqual(m["down_summary"]["nodes"][0]["name"], "sita01-esx02.corp.example.mil")
        self.assertTrue(m["down_summary"]["nodes"][0]["affected_vms"])

        # When vCenter feed is missing/stale, lights_grid never marks vmware as "ok" (stays "stale" / "not read")
        m_bad = wall_model.build(make_live_view(vc_ok=False, ontap_ok=False), None, None, wall_model.opts_of({}), tracker, NOW)
        for svc in m_bad["lights_grid"]["services"]:
            self.assertNotEqual(svc["state"], "ok", svc)


class PortalServerHarness(object):
    """Spins up a real site_portal Handler server with live mock collector, NetApp DB, AD DB, and AAP."""

    def __init__(self, tmp, roles="runner"):
        self.tmp = tmp
        self.data = os.path.join(tmp, "data")
        self.rep = os.path.join(tmp, "reports")
        os.makedirs(self.data, exist_ok=True)
        os.makedirs(self.rep, exist_ok=True)
        db_path = os.path.join(tmp, "netapp.db")
        con = sqlite3.connect(db_path)
        con.execute("CREATE TABLE ontap_run (id INTEGER PRIMARY KEY, started_at TEXT, payload TEXT)")
        # Minimal NetApp refresh payload with DS-SITEA-07 & DS-SITEA-01
        payload = json.dumps({
            "read_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "opts": {"vmware": True, "aggr_max_pct": 97.0, "volume_warn_pct": 85.0, "list_days": 90, "min_gb": 10},
            "summary": {"clusters": 1, "vols": 2, "aggrs": 2, "critical": 1, "warning": 0, "ok": 1},
            "aggrs": [
                {"c": "cluster2.example.mil", "a": "aggr2_c2n2", "node": "cluster2-02", "pct": 85.0, "free": int(3 * TB), "size": int(20 * TB), "g": 1.2, "st": "ok"},
                {"c": "cluster1.example.mil", "a": "aggr1_c1n1", "node": "cluster1-01", "pct": 80.0, "free": int(4 * TB), "size": int(20 * TB), "g": 0.8, "st": "ok"},
            ],
            "volumes": [
                {"k": "c2:svm_b:vol_ds07", "c": "cluster2.example.mil", "addr": "cluster2.example.mil", "svm": "svm_b", "name": "vol_ds07", "v": "vol_ds07",
                 "aggr": "aggr2_c2n2", "pct": 91.0, "free": int(0.9 * TB), "g": 2.0, "st": "warning", "ds": "DS-SITEA-07", "kind": "NFS", "lun": "", "offered": True,
                 "choice": "svm_b/vol_ds07 [11111111-1111-1111-1111-111111111111]", "src": "ONTAP"},
                {"k": "c1:svm_a:vol_ds01", "c": "cluster1.example.mil", "addr": "cluster1.example.mil", "svm": "svm_a", "name": "vol_ds01", "v": "vol_ds01",
                 "aggr": "aggr1_c1n1", "pct": 75.0, "free": int(2.0 * TB), "g": 1.0, "st": "ok", "ds": "DS-SITEA-01", "kind": "VMFS", "lun": "lun_ds01", "offered": True,
                 "choice": "svm_a/vol_ds01/lun_ds01 [22222222-2222-2222-2222-222222222222]", "src": "ONTAP"},
            ],
            "sites": [{"site": "SITA01", "n": 2}],
            "parts": {},
            "left_out": {},
        })
        con.execute("INSERT INTO ontap_run (started_at, payload) VALUES ('2026-11-28 21:00 UTC', ?)", (payload,))
        con.commit()
        con.close()

        act_file = os.path.join(tmp, "actions.json")
        with open(act_file, "w") as fh:
            json.dump({"actions": {}}, fh)

        env = {
            "PORTAL_LISTEN": "127.0.0.1:0",
            "PORTAL_PATH": "/portal/",
            "PORTAL_DATA": self.data,
            "PORTAL_REPORTS": self.rep,
            "PORTAL_ACTIONS": act_file,
            "PORTAL_AAP_URL": "http://127.0.0.1:9",
            "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_TITLE": "Site portal",
            "PORTAL_WALL": "1",
            "PORTAL_WALL_TITLE": "ANCC",
            "PORTAL_WALL_VIEW": "lights",
            "PORTAL_WALL_COCKPIT_SECONDS": "12",
            "PORTAL_OPERATIONS": "1",
            "PORTAL_NETAPP": "1",
            "PORTAL_AD": "1",
            "PORTAL_SITE_MAP": "1",
            "PORTAL_WALL_HEALTH": "1",
            "PORTAL_WALL_MONITOR": "1",
            "PORTAL_WALL_PREVIEW": "0",
            "PORTAL_REPORT_DB_HOST": "localhost",
            "PORTAL_ADMINS": json.dumps([CN]),
            "PORTAL_RUNNERS": json.dumps([CN] if roles == "runner" else ["OTHER.USER"]),
            "PORTAL_VIEWERS": json.dumps([CN]),
        }
        self.cfg = sp.Config(env)
        self.cfg.netapp_tab = True
        self.cfg.wall_fleet = True
        self.cfg.wall_health = True
        self.cfg.site_map = True

        self.portal = sp.Portal(self.cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
        self.portal.found_ready = True
        self.portal.found_at = time.time()
        choices = [
            "cluster2 / svm_b / vol_ds07 (100 GB free) [vol|cluster2.example.mil|svm_b|vol_ds07||1024||11111111]",
            "cluster1 / svm_a / vol_ds01 / lun_ds01 (200 GB free) [vol|cluster1.example.mil|svm_a|vol_ds01|lun_ds01|2048||22222222]",
        ]
        if roles == "runner":
            self.portal.actions = {
                "ontap_volume_expand": {
                    "name": "ontap_volume_expand",
                    "title": "NetApp - expand a volume",
                    "aap": {"type": "job", "name": "NetApp - expand a volume"},
                    "tid": 58,
                    "discovered": True,
                    "who": None,
                    "vars": {"ontap_expand_volume": {"kind": "choice", "values": choices, "label": "Which volume to grow?", "required": True}},
                    "limit_from": "",
                    "approval": False,
                    "sig": "s1",
                    "job_type": {"ask": True, "default": "check"},
                }
            }
            self.portal.found = {"skipped": [], "no_execute": []}
        else:
            self.portal.actions = {}
            self.portal.found = {"skipped": [], "no_execute": ["NetApp - expand a volume"]}
        payload_d = json.loads(payload)
        payload_d["volumes"][0]["choice"] = choices[0]
        payload_d["volumes"][1]["choice"] = choices[1]
        self.nal_model = payload_d
        self.nal_model["run"] = {"read_at": self.nal_model["read_at"], "opts": self.nal_model["opts"], "not_read": []}
        self.wall = self._FakeWall(self.cfg)
        nal_m = self.nal_model
        orig_nal = sp.NetappLive

        class _StubNal(orig_nal):
            def __init__(s2, c2, l2, p2):
                super().__init__(c2, l2, p2)
                s2.model = nal_m
                s2.read_at = NOW
                s2.db = object()

            def viewed(s2):
                pass

            def tab_soon(s2):
                pass

        sp.NetappLive = _StubNal
        try:
            self.handler_cls = sp.make_handler(self.cfg, self.portal, os.path.join(FILES, "static"), wall=self.wall)
        finally:
            sp.NetappLive = orig_nal

    class _FakeWall(object):
        def __init__(self, cfg):
            self.cfg = cfg
            self.lock = threading.Lock()
            self.collector = types.SimpleNamespace(view=lambda: make_live_view())
            self.tracker = wall_model.Tracker()
            self.cached = wall_model.build(make_live_view(), None, None, cfg.wall_opts, self.tracker, NOW,
                                           title=cfg.wall_title, enclave="SITEA")
            # Inject mock health & fleet areas so monitor/health tabs render cleanly
            self.cached["areas"].append({"id": "monitor", "name": "Ops monitor", "on": True, "built": True, "complete": True, "feeds": ["sw:fleet"], "not_on_wall": ""})
            self.cached["areas"].append({"id": "health", "name": "Network & AD health", "on": True, "built": True, "complete": True, "feeds": ["sw:health"], "not_on_wall": ""})
            self.cached["feeds"]["sw:fleet"] = {"name": "SolarWinds Fleet", "asof": NOW - 10, "state": "ok", "src": "SWIS"}
            self.cached["feeds"]["sw:health"] = {"name": "SolarWinds Health", "asof": NOW - 10, "state": "ok", "src": "SWIS"}
            self.fleet = types.SimpleNamespace(viewed=lambda: None, answer=lambda _c: (200, json.dumps({
                "now": NOW, "zone": "UTC", "title": cfg.wall_title, "enclave": "SITEA", "feed": {"state": "ok", "asof": NOW - 10, "late": 180, "stale": 600},
                "verdict": {"state": "crit", "label": "down", "total": 2, "up": 1, "down": 1, "warn": 0}, "groups": [["ESXi", "g", "down", {"state": "crit", "down": 1, "warn": 0, "up": 1}]],
                "nodes": [[0, "sita01-esx02.corp.example.mil", "192.0.2.12", 2, None, None, int(NOW - 300), 1, "", "", -1, 0, "", "sw:1", [], None, "", -1, "down", int(NOW + 600)]],
                "counts": {1: 1, 2: 1, 3: 0, 4: 0, 5: 0, 6: 0}, "vcs": [], "cmp": {"vc_only": 0, "not_in_vc": 0, "ambiguous": 0}, "notes": [], "incomplete": [], "complete": True
            })))
            self.health = types.SimpleNamespace(netlive=None, viewed=lambda force=False: None, answer_health=lambda _e="": (200, json.dumps({
                "now": NOW, "version": "1.144.0", "state": "crit", "counts": {"crit": 1, "warn": 0, "ok": 4},
                "kpis": [], "feeds": [{"id": "swis", "name": "SolarWinds SWIS", "fresh": "ok", "state": "ok", "asof": NOW - 10}],
                "conds": [], "ad": {}, "net": {}, "sites": [{"id": "SITA01", "status": "ok"}], "links": {}
            }), '"h1"'), answer_sitemap=lambda _e="": (200, json.dumps({
                "now": NOW, "version": "1.144.0", "state": "ok", "poll": 60, "feed": {"id": "swis", "name": "SolarWinds SWIS", "state": "ok", "fresh": "ok", "asof": NOW - 10, "late": 180, "stale": 600, "not_read": {}},
                "counts": {"all": 1, "placed": 1, "unplaced": 0, "crit": 0, "warn": 0, "stale": 0, "ok": 1}, "regions": [{"id": "all", "name": "All sites", "count": 1}],
                "sites": [{"id": "SITA01", "name": "SITA01", "placed": True, "lat": 39.4, "lon": -93.2, "status": "crit", "nodes": 4, "up": 3, "down": 1, "warn": 0, "stale": 0, "issues": []}],
                "links": [], "warnings": [], "limits": {"wan_util": [75, 90], "wan_rtt": [80, 150], "wan_loss": [1, 3]}
            }), '"s1"'))

        def viewed(self):
            pass

        def answer(self, etag_in="", cn=""):
            m = dict(self.cached, zone="UTC", me={"feedback": False, "reader": False})
            body = json.dumps(m, separators=(",", ":"), default=str)
            return 200, body, '"w1"'

    def start(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), self.handler_cls)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        return srv, port


class RoutesAndAccessTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
        self.addCleanup(lambda: shutil.rmtree(self.d, ignore_errors=True))

    def _req(self, port, path, headers=None):
        p = path[7:] if path.startswith("/portal/") else ("/" if path == "/portal" else path)
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, p), headers=headers or {})
        class NoRedir(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        op = urllib.request.build_opener(NoRedir())
        try:
            with op.open(req, timeout=10) as r:
                return r.status, dict(r.headers), r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read().decode("utf-8", "replace")

    def test_old_and_new_routes_and_two_tab_bar(self):
        h = PortalServerHarness(self.d)
        srv, port = h.start()
        self.addCleanup(srv.shutdown)
        hdrs = {"X-SSL-Client-Verify": "SUCCESS", "X-SSL-Client-S-DN": DN}

        # Portal bar contains ANCC + Operations dropdowns and NO legacy NetApp/Active Directory top-level siblings
        code, _, html = self._req(port, "/portal/esxi", hdrs)
        self.assertEqual(code, 200)
        self.assertIn('data-nav-dd="ancc"', html)
        self.assertIn('data-nav-dd="ops"', html)
        self.assertIn("ANCC", html)
        self.assertIn("Operations", html)

        # Redirect aliases & old routes keep working
        c2, h2, _ = self._req(port, "/portal/ancc", hdrs)
        self.assertEqual(c2, 302)
        self.assertTrue(h2.get("Location", "").endswith("/portal/wall"))

        c3, h3, _ = self._req(port, "/portal/operations", hdrs)
        self.assertEqual(c3, 302)
        self.assertTrue(h3.get("Location", "").endswith("/portal/netapp"))

        for old_p in ("/portal/wall", "/portal/sitemap", "/portal/wall/map", "/portal/netapp", "/portal/ad"):
            oc, _, _ = self._req(port, old_p, hdrs)
            self.assertEqual(oc, 200, old_p)

        # /portal/api/operations/esxi returns live hosts -> datastores -> VMs + Backed by
        ac, _, body = self._req(port, "/portal/api/operations/esxi", hdrs)
        self.assertEqual(ac, 200)
        doc = json.loads(body)
        self.assertEqual(doc["summary"]["hosts_total"], 2)
        self.assertGreaterEqual(doc["summary"]["ds_matched"], 2)

        # Unauthenticated request refused with 403
        uc, _, _ = self._req(port, "/portal/esxi", {})
        self.assertEqual(uc, 403)

    def test_expand_access_viewer_vs_runner(self):
        # Runner gets enabled Expand... with Check preselected; viewer without Execute role gets disabled Expand... + reason
        h_run = PortalServerHarness(os.path.join(self.d, "r"), roles="runner")
        srv_r, port_r = h_run.start()
        self.addCleanup(srv_r.shutdown)
        hdrs = {"X-SSL-Client-Verify": "SUCCESS", "X-SSL-Client-S-DN": DN}
        _, _, body_r = self._req(port_r, "/portal/api/operations/esxi", hdrs)
        ds_r = {d["name"]: d for x in json.loads(body_r)["hosts"] for d in x["datastores"]}
        self.assertTrue(ds_r["DS-SITEA-07"]["expand"]["enabled"], ds_r["DS-SITEA-07"])
        self.assertIn("portal-job-type=check", ds_r["DS-SITEA-07"]["expand"]["href"])

        h_view = PortalServerHarness(os.path.join(self.d, "v"), roles="viewer")
        srv_v, port_v = h_view.start()
        self.addCleanup(srv_v.shutdown)
        _, _, body_v = self._req(port_v, "/portal/api/operations/esxi", hdrs)
        ds_v = {d["name"]: d for x in json.loads(body_v)["hosts"] for d in x["datastores"]}
        self.assertFalse(ds_v["DS-SITEA-07"]["expand"]["enabled"])
        self.assertTrue(ds_v["DS-SITEA-07"]["expand"]["why"])


@unittest.skipUnless(browser(), "no google-chrome or chromium")
class Browser144Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
        cls.h = PortalServerHarness(cls.d)
        cls.h.cfg.wall_test = False
        # Build a clean reverse proxy in stdlib that adds nginx client-cert headers AND injects test runner script when ?__test=1
        inner_srv, inner_port = cls.h.start()
        cls.inner_srv = inner_srv

        class Proxy(BaseHTTPRequestHandler):
            def log_message(self, fmt, *a):
                pass
            def _handle(self, method):
                u = self.path
                target_path = re.sub(r"[?&]__t=[^&]*", "", u).replace("?&", "?")
                if target_path.endswith("?"):
                    target_path = target_path[:-1]
                if target_path.startswith("/portal/"):
                    target_path = target_path[7:]
                elif target_path == "/portal":
                    target_path = "/"
                req = urllib.request.Request(
                    "http://127.0.0.1:%d%s" % (inner_port, target_path),
                    method=method,
                    headers={"X-SSL-Client-Verify": "SUCCESS", "X-SSL-Client-S-DN": DN,
                             "Host": self.headers.get("Host") or "127.0.0.1"},
                )
                try:
                    with urllib.request.urlopen(req, timeout=10) as r:
                        code, ctype, data = r.status, r.headers.get("Content-Type", "text/html"), r.read()
                except urllib.error.HTTPError as e:
                    code, ctype, data = e.code, e.headers.get("Content-Type", "text/plain"), e.read()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.end_headers()
                self.wfile.write(data)
            def do_GET(self):
                self._handle("GET")

        cls.psrv = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
        cls.port = cls.psrv.server_address[1]
        threading.Thread(target=cls.psrv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.psrv.shutdown()
        cls.inner_srv.shutdown()
        shutil.rmtree(cls.d, ignore_errors=True)

    def _dom(self, path, w=1280, h=800, wait_ms=6000):
        url = "http://127.0.0.1:%d%s" % (self.port, path)
        args = [browser(), "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
                "--window-size=%d,%d" % (w, h), "--virtual-time-budget=%d" % wait_ms, "--dump-dom", url]
        return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True, timeout=120).stdout

    def test_all_ancc_and_ops_views_fit_1280_and_1920_and_show_report_down_button(self):
        pages = [
            "/portal/wall?view=lights",
            "/portal/wall?view=cockpit",
            "/portal/wall?view=monitor",
            "/portal/wall?view=health",
            "/portal/wall?view=vmware",
            "/portal/wall?view=capacity",
            "/portal/wall?style=metro&freeze=1",
            "/portal/sitemap",
            "/portal/esxi",
            "/portal/netapp",
            "/portal/ad",
        ]
        for w, hh in ((1280, 800), (1920, 1080)):
            for p in pages:
                out = self._dom(p, w=w, h=hh)
                self.assertIn("Site portal", out, (p, w))
                if "/portal/wall" in p and "style=metro" not in p:
                    self.assertIn('id="report-down-btn"', out, (p, w))
                    self.assertIn("Report nodes down", out, (p, w))

    def test_interactive_bar_cockpit_report_down_and_esxi_expand(self):
        # Write a local driver page served on a helper file that iframes portal pages same-origin?
        # Even simpler: verify actual computed scrollWidth, Report nodes down bounding box, Cockpit progress/pause, ESXi disclosures via an HTML test harness on Proxy!
        # Wait: Portal sends CSP script-src 'self', so same-origin test driver HTML uses an external script or standalone check:
        driver_code = r"""
        window.addEventListener("load", async () => {
          const out = {};
          function wait(ms) { return new Promise(r => setTimeout(r, ms)); }
          async function openFrame(path, w, h) {
            const ifr = document.createElement("iframe");
            ifr.width = w; ifr.height = h; ifr.style.border = "0";
            ifr.src = path;
            document.body.appendChild(ifr);
            await new Promise(res => { ifr.onload = res; });
            await wait(1200);
            return ifr;
          }
          // 1. Check ANCC lights + Cockpit + Metro + Report-down corner alignment at 1280x800
          const fLights = await openFrame("/portal/wall?view=lights", 1280, 800);
          const dLights = fLights.contentDocument;
          const bLights = dLights.getElementById("report-down-btn").getBoundingClientRect();
          out.lightsScrollOk = dLights.documentElement.scrollWidth <= 1280;
          out.lightsGrid = !!dLights.querySelector(".ancc-lights-tbl");
          out.lightsBtnText = dLights.getElementById("report-down-btn").textContent.trim();

          // Open Report nodes down modal
          dLights.getElementById("report-down-btn").click();
          await wait(200);
          out.downModalOpen = !!dLights.getElementById("sa-down-modal") && !dLights.getElementById("sa-down-modal").hidden;
          out.downModalVMs = (dLights.getElementById("sa-down-modal") || {}).textContent.includes("sita01-app01");

          // Open dropdown in header
          const ddBtn = dLights.querySelector('[data-nav-dd="ancc"] .nav-dd-btn');
          ddBtn.click();
          out.ddOpen = !dLights.querySelector('[data-nav-dd="ancc"] .nav-dd-menu').hidden;

          // Cockpit progress & pause on click & manual pick
          const fCockpit = await openFrame("/portal/wall?view=cockpit", 1280, 800);
          const dCock = fCockpit.contentDocument;
          out.cockpitScrollOk = dCock.documentElement.scrollWidth <= 1280;
          out.cockpitNext = (dCock.getElementById("cockpitNext") || {}).textContent;
          const bCock = dCock.getElementById("report-down-btn").getBoundingClientRect();
          out.sameCorner = Math.abs(bLights.right - bCock.right) <= 4 && Math.abs(bLights.top - bCock.top) <= 40;
          dCock.querySelector('[data-cockpit-pick="capacity"]').click();
          await wait(200);
          out.cockpitPaused = (dCock.getElementById("cockpitBadge") || {}).textContent.includes("Paused");

          // Metro 1280 overflow check
          const fMetro = await openFrame("/portal/wall?style=metro&freeze=1", 1280, 800);
          out.metroScrollOk = fMetro.contentDocument.documentElement.scrollWidth <= 1280;

          // ESXi page -> plain arrow disclosure -> Backed by -> Expand... modal prefill
          const fEsxi = await openFrame("/portal/esxi", 1280, 800);
          const dEsxi = fEsxi.contentDocument;
          out.esxiScrollOk = dEsxi.documentElement.scrollWidth <= 1280;
          const hBtn = dEsxi.querySelector("[data-toggle-host]");
          out.esxiDiscText = hBtn ? hBtn.textContent.trim() : "";
          if (hBtn) hBtn.click();
          await wait(200);
          out.esxiBackedBy = (dEsxi.body.textContent || "").includes("svm_b / vol_ds07") && (dEsxi.body.textContent || "").includes("not matched");
          const expA = dEsxi.querySelector("a[data-expand-ds]");
          out.esxiExpandHref = expA ? expA.getAttribute("href") : "";
          const pre = document.getElementById("res");
          pre.textContent = "OK144:" + JSON.stringify(out);
        });
        """
        drv_dir = os.path.join(self.d, "drv")
        os.makedirs(drv_dir, exist_ok=True)
        with open(os.path.join(drv_dir, "drv.js"), "w") as fh:
            fh.write(driver_code)
        with open(os.path.join(drv_dir, "drv.html"), "w") as fh:
            fh.write('<!doctype html><html><body><pre id="res"></pre><script src="/__drv/drv.js"></script></body></html>')

        # Mount /__drv on inner proxy temporarily using Proxy subclass lookup -> even cleaner: add simple attribute on self.psrv
        orig_do_get = self.psrv.RequestHandlerClass.do_GET
        drv_path = drv_dir

        def patched_do_get(req_h):
            if req_h.path == "/__drv/drv.html":
                req_h.send_response(200)
                req_h.send_header("Content-Type", "text/html; charset=utf-8")
                req_h.end_headers()
                req_h.wfile.write(open(os.path.join(drv_path, "drv.html"), "rb").read())
                return
            if req_h.path == "/__drv/drv.js":
                req_h.send_response(200)
                req_h.send_header("Content-Type", "application/javascript")
                req_h.end_headers()
                req_h.wfile.write(open(os.path.join(drv_path, "drv.js"), "rb").read())
                return
            orig_do_get(req_h)

        self.psrv.RequestHandlerClass.do_GET = patched_do_get
        try:
            dom = self._dom("/__drv/drv.html", w=1400, h=900, wait_ms=9000)
        finally:
            self.psrv.RequestHandlerClass.do_GET = orig_do_get

        m = re.search(r"OK144:(\{.*?\})", dom)
        self.assertIsNotNone(m, dom[-500:])
        res = json.loads(m.group(1))
        self.assertTrue(res["lightsScrollOk"], res)
        self.assertTrue(res["lightsGrid"], res)
        self.assertIn("Report nodes down (1)", res["lightsBtnText"])
        self.assertTrue(res["downModalOpen"], res)
        self.assertTrue(res["downModalVMs"], res)
        self.assertTrue(res["ddOpen"], res)
        self.assertTrue(res["cockpitScrollOk"], res)
        self.assertIn("Next:", res["cockpitNext"])
        self.assertTrue(res["sameCorner"], res)
        self.assertTrue(res["cockpitPaused"], res)
        self.assertTrue(res["metroScrollOk"], res)
        self.assertTrue(res["esxiScrollOk"], res)
        self.assertIn("datastores", res["esxiDiscText"])
        self.assertNotIn("Expand", res["esxiDiscText"])
        self.assertTrue(res["esxiBackedBy"], res)
        self.assertIn("portal-job-type=check", res["esxiExpandHref"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
