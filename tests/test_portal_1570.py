#!/usr/bin/env python3
"""1.157.0: Comprehensive tests for VI & NetApp gate cuts (A1-A9), ANCC removal (B),
in-place keyed refresh + portalResponseJson (C), and Alert Acknowledge + Snooze (D).

Placeholder data only (SITEA, SITEB, corp.example.mil, 192.0.2.x, 198.51.100.x).
"""
import copy
import io
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = os.path.join(REPO, "roles", "site_portal_stack", "files")
STATIC = os.path.join(FILES, "static")
for _p in (FILES, os.path.join(REPO, "plugins", "module_utils"), os.path.join(REPO, "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ops_match  # noqa: E402
import ops_model  # noqa: E402
import render_field_148 as rf  # noqa: E402
import site_portal as sp  # noqa: E402
import wall_live  # noqa: E402
import wall_model  # noqa: E402
from test_portal_vinetapp_153 import (  # noqa: E402
    ADMIN_CN,
    GB,
    NOW,
    TB,
    VIEWER_CN,
    make_rich_fixture,
)

RUNNER_CN = "OPS.RUNNER.C.1000000003"


class GateCutsAndAnccTests(unittest.TestCase):
    """Tests for A1-A8, B (no ANCC), and C (structural in-place refresh + portalResponseJson)."""

    def test_a1_expand_removed_and_plain_link_only(self):
        view, fleet, nal = make_rich_fixture()
        doc = ops_model.build_ops_model(
            view, fleet_snap=fleet, nal_shown=nal, now=NOW,
            expand_url="/portal/actions/netapp_expand",
        )
        self.assertEqual(doc["netapp"]["expand_url"], "/portal/actions/netapp_expand")
        self.assertEqual(doc["netapp"]["expand_label"], "Expand: run NetApp - expand volume")
        self.assertNotIn("expand", doc["netapp"])
        for ds in doc["datastores"]:
            self.assertNotIn("expand", ds)
        for v in doc["netapp"]["volumes"]:
            self.assertNotIn("expand", v)
        with open(os.path.join(STATIC, "vi-netapp.js"), encoding="utf-8") as fh:
            js = fh.read()
        self.assertNotIn("openExpandDialog", js)
        self.assertNotIn("Expand…", js)
        self.assertIn("Expand: run NetApp - expand volume", js)

    def test_a2_backed_by_live_only_single_host_vmfs_and_nfs(self):
        view, fleet, nal = make_rich_fixture()
        vc_snap = view["sources"]["vc:vc01.sitea.corp.example.mil"]["snap"]
        na_snap = view["sources"]["ontap:na-sitea-01"]["snap"]

        # Single-host VMFS (shared=False) with live LUN serial MUST match
        ds_san = next(d for d in vc_snap["datastores"] if d["name"] == "ds_sitea_app02")
        ds_san["shared"] = False
        doc = ops_model.build_ops_model(view, fleet_snap=fleet, nal_shown=nal, now=NOW)
        d_san = next(d for d in doc["datastores"] if d["name"] == "ds_sitea_app02")
        self.assertTrue(d_san["backed_by"]["matched"])
        self.assertEqual(d_san["backed_by"]["protocol"], "VMFS")
        self.assertEqual(d_san["backed_by"]["volume"], "vol_app_lun02")

        # NFS matches by live export path + LIF IP
        d_nfs = next(d for d in doc["datastores"] if d["name"] == "ds_sitea_prod01")
        self.assertTrue(d_nfs["backed_by"]["matched"])
        self.assertTrue(d_nfs["backed_by"]["protocol"].startswith("NFS"))

        # Break NFS export path -> must NOT fall back to DB name match -> "Not verified"
        vc_bad = copy.deepcopy(view)
        ds_nfs_bad = next(d for d in vc_bad["sources"]["vc:vc01.sitea.corp.example.mil"]["snap"]["datastores"] if d["name"] == "ds_sitea_prod01")
        ds_nfs_bad["nas_path"] = "/wrong_export"
        doc_bad = ops_model.build_ops_model(vc_bad, fleet_snap=fleet, nal_shown=nal, now=NOW)
        d_bad = next(d for d in doc_bad["datastores"] if d["name"] == "ds_sitea_prod01")
        self.assertFalse(d_bad["backed_by"]["matched"])
        self.assertEqual(d_bad["vol_name"], "Not verified")

        # Remove live LUNs -> VMFS must NOT fall back to cached DB name match -> "Not verified"
        na_snap_orig = copy.deepcopy(na_snap)
        del na_snap["luns"]
        doc_nolun = ops_model.build_ops_model(view, fleet_snap=fleet, nal_shown=nal, now=NOW)
        d_nolun = next(d for d in doc_nolun["datastores"] if d["name"] == "ds_sitea_app02")
        self.assertFalse(d_nolun["backed_by"]["matched"])
        self.assertEqual(d_nolun["vol_name"], "Not verified")
        view["sources"]["ontap:na-sitea-01"]["snap"] = na_snap_orig

    def test_a3_volume_lists_all_verified_datastores(self):
        view, fleet, nal = make_rich_fixture()
        vc_snap = view["sources"]["vc:vc01.sitea.corp.example.mil"]["snap"]
        # Add a second NFS datastore backed by the SAME live volume vol_prod_sql01
        ds1 = next(d for d in vc_snap["datastores"] if d["name"] == "ds_sitea_prod01")
        ds2 = copy.deepcopy(ds1)
        ds2["name"] = "ds_sitea_prod01_alt"
        vc_snap["datastores"].append(ds2)

        doc = ops_model.build_ops_model(view, fleet_snap=fleet, nal_shown=nal, now=NOW)
        vol = next(v for v in doc["netapp"]["volumes"] if v["name"] == "vol_prod_sql01")
        self.assertEqual(set(vol["ds_names"]), {"ds_sitea_prod01", "ds_sitea_prod01_alt"})
        self.assertEqual(len(vol["datastores"]), 2)
        self.assertIn("ds_sitea_prod01", vol["ds_name"])
        self.assertIn("ds_sitea_prod01_alt", vol["ds_name"])

    def test_a4_volume_shows_worst_lun_state_and_count(self):
        view, fleet, nal = make_rich_fixture()
        na_snap = view["sources"]["ontap:na-sitea-01"]["snap"]
        # Add a second LUN (offline) on an otherwise healthy volume
        na_snap["volumes"].append({
            "name": "vol_san_pair", "svm": "svm_sitea_san", "aggr": "aggr2_ssd_a02",
            "state": "online", "size": 10 * TB, "used": 4 * TB,
            "snap_reserve": 500 * GB, "snap_used": 100 * GB, "is_svm_root": False,
        })
        na_snap["luns"].extend([
            {"name": "lun_ok1", "path": "/vol/vol_san_pair/lun_ok1", "svm": "svm_sitea_san",
             "volume": "vol_san_pair", "aggr": "aggr2_ssd_a02", "serial": "SEROK1111111", "state": "online", "size": 4 * TB, "used": 2 * TB},
            {"name": "lun_off2", "path": "/vol/vol_san_pair/lun_off2", "svm": "svm_sitea_san",
             "volume": "vol_san_pair", "aggr": "aggr2_ssd_a02", "serial": "SEROFF222222", "state": "offline", "size": 4 * TB, "used": 2 * TB},
        ])
        doc = ops_model.build_ops_model(view, fleet_snap=fleet, nal_shown=nal, now=NOW)
        vol = next(v for v in doc["netapp"]["volumes"] if v["name"] == "vol_san_pair")
        self.assertEqual(vol["lun_count"], 2)
        self.assertEqual(vol["lun_label"], "2 LUNs")
        self.assertEqual(vol["lun_sev"], "crit")
        self.assertEqual(vol["lun_state"], "offline")
        self.assertEqual(vol["sev"], "crit")
        self.assertTrue(any(a["condition"] == "lun_state" and "vol_san_pair" in a["title"] for a in doc["alerts"]["p1"]))

    def test_a5_workload_counts_exclude_templates_and_vcls(self):
        view, fleet, nal = make_rich_fixture()
        vc_snap = view["sources"]["vc:vc01.sitea.corp.example.mil"]["snap"]
        vc_snap["vms"].extend([
            {"id": "vm-tpl", "name": "win2022-template", "host": "esx01.sitea.corp.example.mil",
             "power": "poweredOff", "conn": "connected", "template": True},
            {"id": "vm-vcls", "name": "vCLS-001", "host": "esx01.sitea.corp.example.mil",
             "power": "poweredOn", "conn": "connected", "vcls": True},
        ])
        ds = next(d for d in vc_snap["datastores"] if d["name"] == "ds_sitea_prod01")
        ds["vm_names"] = list(ds["vm_names"]) + ["win2022-template", "vCLS-001"]
        ds["vms"] = len(ds["vm_names"])
        h = next(x for x in vc_snap["hosts"] if x["name"] == "esx01.sitea.corp.example.mil")
        h["vms"] = list(h["vms"]) + ["win2022-template", "vCLS-001"]

        doc = ops_model.build_ops_model(view, fleet_snap=fleet, nal_shown=nal, now=NOW)
        ds_row = next(d for d in doc["datastores"] if d["name"] == "ds_sitea_prod01")
        self.assertEqual(ds_row["vm_count"], len(ds_row["vms"]))
        self.assertFalse(any("template" in v["name"] or "vCLS" in v["name"] for v in ds_row["vms"]))
        esx01 = next(x for vc in doc["vcenters"] for c in vc["clusters"] for x in c["hosts"] if x["short"] == "esx01")
        self.assertEqual(esx01["vm_count"], len(esx01["vms"]))
        self.assertFalse(any("template" in v["name"] or "vCLS" in v["name"] for v in esx01["vms"]))

        # Also check wall_live.shape() excludes templates and vCLS from raw counts
        shaped = wall_live.shape([
            ("HostSystem", "h1", {"name": "esx01.corp.example.mil", "runtime.connectionState": "connected",
                                  "vm": [("VirtualMachine", "v1"), ("VirtualMachine", "v2"), ("VirtualMachine", "v3")]}),
            ("Datastore", "d1", {"name": "ds1", "summary.capacity": 100, "summary.freeSpace": 50,
                                 "vm": [("VirtualMachine", "v1"), ("VirtualMachine", "v2"), ("VirtualMachine", "v3")]}),
            ("VirtualMachine", "v1", {"name": "app-vm", "runtime.host": ("HostSystem", "h1"),
                                      "datastore": [("Datastore", "d1")], "runtime.powerState": "poweredOn", "runtime.connectionState": "connected"}),
            ("VirtualMachine", "v2", {"name": "tpl-vm", "runtime.host": ("HostSystem", "h1"),
                                      "datastore": [("Datastore", "d1")], "config.template": "true"}),
            ("VirtualMachine", "v3", {"name": "vCLS-99", "runtime.host": ("HostSystem", "h1"),
                                      "datastore": [("Datastore", "d1")], "config.managedBy.extensionKey": "com.vmware.vim.eam",
                                      "config.managedBy.type": "cluster-agent"}),
        ])
        self.assertEqual([v["name"] for v in shaped["vms"] if not v["template"] and not v["vcls"]], ["app-vm"])
        self.assertEqual(shaped["hosts"][0]["vms"], ["app-vm"])
        self.assertEqual(shaped["datastores"][0]["vms"], 1)
        self.assertEqual(shaped["datastores"][0]["vm_ids"], ["v1"])

    def test_a6_unknown_usage_stays_unknown_never_zero_green(self):
        view, fleet, nal = make_rich_fixture()
        na_snap = view["sources"]["ontap:na-sitea-01"]["snap"]
        na_snap["aggrs"].append({"name": "aggr_unread", "node": "na-sitea-01a", "size": 40 * TB, "used": None, "is_root": False})
        na_snap["volumes"].append({
            "name": "vol_unread", "svm": "svm_sitea_san", "aggr": "aggr_unread",
            "state": "online", "size": 10 * TB, "used": None, "is_svm_root": False,
        })
        nal["volumes"].append({
            "k": "na-db|svm_db|vol_db_unread|lun_x", "c": "na-db", "svm": "svm_db",
            "v": "vol_db_unread", "lun": "lun_x", "name": "vol_db_unread/lun_x", "aggr": "aggr_db",
            "ds": "", "size": 5 * TB, "used": None, "vol_size": 5 * TB, "vol_used": None,
            "pct": None, "free": None, "g": None, "days": None, "st": "unknown", "x": [], "off": "", "site": "SITEA",
        })
        doc = ops_model.build_ops_model(view, fleet_snap=fleet, nal_shown=nal, now=NOW)
        ag = next(a for a in doc["netapp"]["aggregates"] if a["name"] == "aggr_unread")
        self.assertIsNone(ag["pct"])
        self.assertEqual(ag["sev"], "unknown")
        self.assertEqual(ag["cap_text"], "Unknown")
        v_live = next(v for v in doc["netapp"]["volumes"] if v["name"] == "vol_unread")
        self.assertIsNone(v_live["pct"])
        self.assertEqual(v_live["sev"], "unknown")
        self.assertEqual(v_live["cap_text"], "Unknown")
        v_db = next(v for v in doc["netapp"]["volumes"] if v["name"] == "vol_db_unread")
        self.assertIsNone(v_db["pct"])
        self.assertEqual(v_db["sev"], "unknown")
        self.assertEqual(v_db["cap_text"], "Unknown")

    def test_a8_ems_severity_worst_known_and_unread_clusters_separate(self):
        _, _, nal = make_rich_fixture()
        # Critical EMS event + 1 unread cluster -> sev MUST stay "crit" (never lowered to unknown!)
        nal["parts"]["ems"] = {
            "rows": [{"t": "2026-11-30T11:50:00Z", "shown": "11:50", "cluster": "na-sitea-01", "node": "na-sitea-01a",
                      "site": "SITEA", "ev": "disk.fail", "n": 1, "sev": "Emergency", "st": "critical", "msg": "Disk failed"}],
            "counts": {"events": 1, "kinds": 1, "left_out": 0, "hours": 24},
            "errors": ["na-siteb-01: timeout"],
        }
        doc = ops_model.build_ops_model({}, nal_shown=nal, now=NOW)
        ems = doc["netapp"]["ems"]
        self.assertEqual(ems["sev"], "crit")
        self.assertEqual(ems["unread_count"], 1)
        self.assertEqual(ems["unread_label"], "1 cluster not read")

        # 2 errors + 0 events -> sev is "unknown" and label says "2 clusters not read"
        nal["parts"]["ems"] = {
            "rows": [], "counts": {"events": 0, "kinds": 0, "left_out": 0, "hours": 24},
            "errors": ["na-sitea-01: timeout", "na-siteb-01: timeout"],
        }
        doc2 = ops_model.build_ops_model({}, nal_shown=nal, now=NOW)
        self.assertEqual(doc2["netapp"]["ems"]["sev"], "unknown")
        self.assertEqual(doc2["netapp"]["ems"]["unread_label"], "2 clusters not read")

    def test_b_no_ancc_anywhere_user_sees_across_every_portal_page(self):
        # Code titles and model default reasons
        for code, (title, detail) in ops_match.ERRORS.items():
            self.assertNotIn("ANCC", title, code)
            self.assertNotIn("ANCC", detail, code)
        cleaned, err = ops_model.validate_action_request({"action": "unmanage", "hosts": ["esx01.corp.example.mil"], "duration": "1h"})
        self.assertEqual(err, "")
        self.assertNotIn("ANCC", cleaned["reason"])

        # Render EVERY portal page + menu even if legacy PORTAL_WALL_TITLE=ANCC is in env!
        tmp = tempfile.mkdtemp(prefix="no-ancc-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, tmp, True)
        act_path = os.path.join(tmp, "actions.json")
        with open(act_path, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
        cfg = sp.Config({
            "PORTAL_DATA": tmp, "PORTAL_REPORTS": tmp, "PORTAL_ACTIONS": act_path,
            "PORTAL_AAP_URL": "http://127.0.0.1:9", "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_PATH": "/portal/", "PORTAL_WALL": "1", "PORTAL_WALL_TITLE": "ANCC",
            "PORTAL_OPERATIONS": "1", "PORTAL_NETAPP": "1", "PORTAL_AD": "1",
            "PORTAL_SITE_MAP": "1", "PORTAL_NETMAP": "1", "PORTAL_SWIS_URL": "https://sw.example.mil",
            "PORTAL_SWIS_LOGIN": '{"user":"u","password":"p"}',
            "PORTAL_ADMINS": json.dumps([ADMIN_CN]), "PORTAL_READERS": json.dumps([ADMIN_CN, VIEWER_CN]),
        })
        portal = sp.Portal(cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
        h_cls = sp.make_handler(cfg, portal, STATIC)

        def fetch_html(path):
            buf = io.BytesIO()
            h = h_cls.__new__(h_cls)
            h.path, h.command, h.request_version = path, "GET", "HTTP/1.1"
            h.requestline = "GET %s HTTP/1.1" % path
            h.log_message = lambda *a: None
            h.headers = {
                "Host": "portal.example.mil", "X-SSL-Client-Verify": "SUCCESS",
                "X-SSL-Client-S-DN": "CN=" + ADMIN_CN,
            }
            h.client_address = ("192.0.2.9", 50000)
            h.rfile, h.wfile = io.BytesIO(b""), buf
            h.do_GET()
            raw = buf.getvalue()
            head, _, body = raw.partition(b"\r\n\r\n")
            code = int(head.splitlines()[0].split()[1])
            return code, body.decode("utf-8", "replace")

        pages = [
            "/", "/jobs", "/approvals", "/ops", "/ops/feedback",
            "/ad", "/sitemap", "/netmap", "/access", "/admin",
        ]
        for p in pages:
            with self.subTest(page=p):
                code, html = fetch_html(p)
                self.assertEqual(code, 200, (p, code))
                self.assertNotIn("ANCC", html, "User-visible ANCC leaked on page %s" % p)
        # Legacy /wall/feedback page must NOT echo PORTAL_WALL_TITLE=ANCC either!
        wf_html = sp.feedback_page(cfg, ADMIN_CN, sp.WallFeedback(os.path.join(tmp, "wf.jsonl")))
        self.assertNotIn("ANCC", wf_html)

        # Also check wall_model & portal.js fallback strings
        with open(os.path.join(STATIC, "portal.js"), encoding="utf-8") as fh:
            pjs = fh.read()
        self.assertNotIn('"ANCC"', pjs)
        self.assertNotIn("ancc-nodes-down", pjs)

    def test_c_structural_keyed_in_place_refresh_and_portal_response_json(self):
        with open(os.path.join(STATIC, "vi-netapp.js"), encoding="utf-8") as fh:
            js = fh.read()
        # Keyed in-place patcher present and used on refresh (no bodyHost.replaceChildren!)
        self.assertIn("function patchChildrenByKey(", js)
        self.assertIn("function patchNode(", js)
        self.assertIn("data-vn-key", js)
        self.assertNotIn("UI.bodyHost.replaceChildren", js)
        self.assertNotIn("UI.freshDots.replaceChildren", js)
        self.assertNotIn("UI.siteSeg.replaceChildren", js)
        # Every fetch goes through window.portalResponseJson (zero raw .json() calls)
        self.assertIn("window.portalResponseJson", js)
        self.assertEqual(len(re.findall(r"\.\s*json\s*\(", js)), 0, "Direct .json() call found in vi-netapp.js")
        # Strict CSP: zero innerHTML or inline style attribute
        self.assertNotIn("innerHTML", js)
        self.assertNotIn("setAttribute(\"style\"", js)


class AlertAckSnoozeStoreAndApiTests(unittest.TestCase):
    """Tests for D: durable store, atomic save + error reload, audit JSONL, expiry prune,
    worsening re-open, role gating, CSRF, rate limit, and server-authoritative severity."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="alert-1570-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_store_startup_read_only_atomic_save_audit_prune_and_error_reload(self):
        # Startup never writes ops-alert-state.json
        store = ops_model.OpsAlertStore(self.tmp)
        self.assertFalse(os.path.exists(store.path))
        self.assertFalse(os.path.exists(store.audit.path))

        t0 = 1764500000.0
        k1 = ops_model._alert_key("vcenter", "vc1:esx01", "host_down")
        k2 = ops_model._alert_key("ontap", "aggr1", "aggr_capacity")
        res = store.apply(RUNNER_CN, "ack", [k1], note="Checking PSU", live_severities={k1: ("P1", "esx01 DOWN")}, now=t0)
        self.assertTrue(res["ok"])
        self.assertTrue(os.path.isfile(store.path))
        self.assertEqual(os.stat(store.path).st_mode & 0o777, 0o600)
        self.assertTrue(os.path.isfile(store.audit.path))

        # Snooze k2 for 15 minutes
        store.apply(ADMIN_CN, "snooze", [k2], minutes=15, note="Waiting for cleanup", live_severities={k2: ("P2", "aggr1 88%")}, now=t0)

        # Fresh instance reads disk truth identically
        store2 = ops_model.OpsAlertStore(self.tmp)
        states, hist = store2.snapshot(now=t0 + 60)
        self.assertEqual(states[k1]["action"], "ack")
        self.assertEqual(states[k1]["note"], "Checking PSU")
        self.assertEqual(states[k2]["action"], "snooze")
        self.assertEqual(states[k2]["minutes"], 15)
        self.assertEqual(len(hist[k1]), 1)
        self.assertEqual(len(hist[k2]), 1)

        # Audit file is one JSON line per action
        with open(store.audit.path, encoding="utf-8") as fh:
            audit_lines = [json.loads(ln) for ln in fh if ln.strip()]
        self.assertEqual(len(audit_lines), 2)
        self.assertEqual([r["action"] for r in audit_lines], ["ack", "snooze"])

        # Expired snooze is pruned on next save
        k3 = ops_model._alert_key("vcenter", "vc1:ds01", "ds_capacity")
        res3 = store2.apply(RUNNER_CN, "ack", [k3], live_severities={k3: ("P2", "ds01 86%")}, now=t0 + 16 * 60)
        self.assertEqual(res3["pruned"], 1)
        with open(store2.path, encoding="utf-8") as fh:
            on_disk = json.load(fh)
        self.assertNotIn(k2, on_disk["alerts"])
        self.assertIn(k1, on_disk["alerts"])
        self.assertIn(k3, on_disk["alerts"])

        # Simulated save error raises AlertStateSaveError ("Not saved - check again") AND reloads disk truth
        with mock.patch("os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(ops_model.AlertStateSaveError) as ctx:
                store2.apply(ADMIN_CN, "undo", [k1], now=t0 + 17 * 60)
        self.assertIn("Not saved - check again", str(ctx.exception))
        # In-memory state reloaded from disk still has k1 acknowledged!
        states_after, _ = store2.snapshot(now=t0 + 17 * 60)
        self.assertIn(k1, states_after)
        self.assertEqual(states_after[k1]["action"], "ack")

        # Custom snooze max 7 days (10080 min) enforced
        with self.assertRaises(ValueError):
            store2.apply(ADMIN_CN, "snooze", [k1], minutes=0, now=t0 + 18 * 60)
        with self.assertRaises(ValueError):
            store2.apply(ADMIN_CN, "snooze", [k1], minutes=7 * 1440 + 1, now=t0 + 18 * 60)
        res_7d = store2.apply(ADMIN_CN, "snooze", [k1], minutes=7 * 1440, now=t0 + 18 * 60)
        self.assertTrue(res_7d["ok"])

    def test_worsening_reopens_ack_and_snooze_and_tile_colors_follow_unhandled(self):
        store = ops_model.OpsAlertStore(self.tmp)
        view, fleet, nal = make_rich_fixture()
        # Keep only one aggregate in P2 warning (88%) to cleanly trace P2 -> ack/snooze -> P1 worsening
        simple_view = {
            "sources": {
                "ontap:na-sitea-01": {
                    "kind": "ontap", "name": "na-sitea-01", "state": "ok", "at": NOW - 10,
                    "snap": {
                        "cluster": "na-sitea-01", "version": "9.14.1P6", "nodes": [],
                        "aggrs": [{"name": "aggr1", "node": "na-sitea-01a", "size": 100 * TB, "used": 88 * TB, "is_root": False}],
                        "volumes": [], "luns": [], "interfaces": [], "snapmirror": [],
                    },
                },
            },
            "history": {}, "cap_history": {},
        }
        doc0 = ops_model.build_ops_model(simple_view, now=NOW, alert_store=store)
        self.assertEqual(doc0["summary"]["p1"], 0)
        self.assertEqual(doc0["summary"]["p2"], 1)
        self.assertEqual(doc0["tiles"]["split"][0]["color"], "t-amber")
        alert = doc0["alerts"]["p2"][0]
        key = alert["key"]
        self.assertTrue(key.startswith("ontap|") and key.endswith("|aggr_capacity"))

        # Acknowledge at P2 -> excluded from P2 count & tile turns green/teal!
        store.apply(RUNNER_CN, "ack", [key], note="Monitoring", live_severities={key: ("P2", alert["title"])}, now=NOW + 10)
        doc1 = ops_model.build_ops_model(simple_view, now=NOW + 20, alert_store=store)
        self.assertEqual(doc1["summary"]["p2"], 0)
        self.assertEqual(doc1["summary"]["alerts_acked"], 1)
        self.assertEqual(doc1["tiles"]["split"][0]["color"], "t-teal")
        a1 = doc1["alerts"]["p2"][0]
        self.assertEqual(a1["state"], "ack")
        self.assertTrue(a1["handled"])
        self.assertIn("Acknowledged by", a1["state_label"])

        # Severity worsens P2 (88%) -> P1 (98%) -> MUST come back un-acknowledged ("reopened")!
        simple_view["sources"]["ontap:na-sitea-01"]["snap"]["aggrs"][0]["used"] = 98 * TB
        doc2 = ops_model.build_ops_model(simple_view, now=NOW + 30, alert_store=store)
        self.assertEqual(doc2["summary"]["p1"], 1)
        self.assertEqual(doc2["summary"]["alerts_reopened"], 1)
        self.assertEqual(doc2["tiles"]["split"][0]["color"], "t-red")
        a2 = doc2["alerts"]["p1"][0]
        self.assertEqual(a2["key"], key)  # exact same stable key!
        self.assertEqual(a2["state"], "reopened")
        self.assertFalse(a2["handled"])
        self.assertTrue(any(h["kind"] == "reopened" for h in a2["history"]))

        # Snooze at P2, then check active snooze, then expiry, then worsening during snooze
        simple_view["sources"]["ontap:na-sitea-01"]["snap"]["aggrs"][0]["used"] = 88 * TB
        store.apply(ADMIN_CN, "snooze", [key], minutes=30, note="Maintenance window", live_severities={key: ("P2", alert["title"])}, now=NOW + 40)
        doc_snz = ops_model.build_ops_model(simple_view, now=NOW + 100, alert_store=store)
        self.assertEqual(doc_snz["summary"]["p2"], 0)
        self.assertEqual(doc_snz["summary"]["alerts_snoozed"], 1)
        self.assertEqual(doc_snz["alerts"]["p2"][0]["state"], "snoozed")
        self.assertGreater(doc_snz["alerts"]["p2"][0]["snooze"]["remaining_s"], 0)

        # Worsen while snoozed -> returns immediately as reopened!
        simple_view["sources"]["ontap:na-sitea-01"]["snap"]["aggrs"][0]["used"] = 98 * TB
        doc_snz_worse = ops_model.build_ops_model(simple_view, now=NOW + 120, alert_store=store)
        self.assertEqual(doc_snz_worse["summary"]["p1"], 1)
        self.assertEqual(doc_snz_worse["alerts"]["p1"][0]["state"], "reopened")

        # Back to P2 and advance past snooze expiry (keeping live feed fresh) -> returns to open!
        t_exp = NOW + 40 + 31 * 60
        simple_view["sources"]["ontap:na-sitea-01"]["at"] = t_exp - 10
        simple_view["sources"]["ontap:na-sitea-01"]["snap"]["aggrs"][0]["used"] = 88 * TB
        doc_exp = ops_model.build_ops_model(simple_view, now=t_exp, alert_store=store)
        self.assertEqual(doc_exp["summary"]["p2"], 1)
        self.assertEqual(doc_exp["alerts"]["p2"][0]["state"], "open")
        self.assertTrue(any(h["kind"] == "expired" for h in doc_exp["alerts"]["p2"][0]["history"]))

    def test_api_roles_csrf_rate_limit_bulk_and_server_authoritative_sev(self):
        act_path = os.path.join(self.tmp, "actions.json")
        with open(act_path, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
        env = {
            "PORTAL_DATA": self.tmp, "PORTAL_REPORTS": self.tmp, "PORTAL_ACTIONS": act_path,
            "PORTAL_AAP_URL": "http://127.0.0.1:9", "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_PATH": "/portal/", "PORTAL_WALL": "1", "PORTAL_OPERATIONS": "1",
            "PORTAL_ADMINS": json.dumps([ADMIN_CN]),
            "PORTAL_REQUESTERS": json.dumps([RUNNER_CN]),
            "PORTAL_READERS": json.dumps([ADMIN_CN, RUNNER_CN, VIEWER_CN]),
            "PORTAL_OPS_ALERT_RATE_PER_MINUTE": "4",
        }
        cfg = sp.Config(env)
        portal = sp.Portal(cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
        view, fleet, nal = make_rich_fixture()
        wall = sp.WallLive(cfg, portal.log, collector=type("_C", (), {"view": lambda s: view})())
        h_cls = sp.make_handler(cfg, portal, STATIC, wall=wall)

        def call(method, path, cn, body=None, token=None, origin="https://portal.example.mil", ctype="application/json"):
            raw = json.dumps(body).encode("utf-8") if body is not None else b""
            buf = io.BytesIO()
            h = h_cls.__new__(h_cls)
            h.path, h.command, h.request_version = path, method, "HTTP/1.1"
            h.requestline = "%s %s HTTP/1.1" % (method, path)
            h.log_message = lambda *a: None
            h.headers = {
                "Host": "portal.example.mil",
                "X-SSL-Client-Verify": "SUCCESS",
                "X-SSL-Client-S-DN": "CN=" + cn,
            }
            if method == "POST":
                h.headers["Content-Length"] = str(len(raw))
                if ctype:
                    h.headers["Content-Type"] = ctype
                if origin:
                    h.headers["Origin"] = origin
                tok_val = portal.token(cn) if token is None else token
                if tok_val:
                    h.headers["X-Portal-Token"] = tok_val
            h.client_address = ("192.0.2.9", 50000)
            h.rfile, h.wfile = io.BytesIO(raw), buf
            getattr(h, "do_" + method)()
            resp = buf.getvalue()
            head, _, rbody = resp.partition(b"\r\n\r\n")
            code = int(head.splitlines()[0].split()[1])
            hdrs = {}
            for ln in head.decode("latin-1").splitlines()[1:]:
                if ":" in ln:
                    k, v = ln.split(":", 1)
                    hdrs[k.strip().lower()] = v.strip()
            return code, hdrs, json.loads(rbody.decode("utf-8") or "{}")

        # GET /api/ops roles
        c_v, _, d_v = call("GET", "/api/ops", VIEWER_CN)
        self.assertEqual(c_v, 200)
        self.assertFalse(d_v["me"]["can_act_alerts"])
        self.assertEqual(d_v["me"]["role_label"], "View")

        c_r, _, d_r = call("GET", "/api/ops", RUNNER_CN)
        self.assertEqual(c_r, 200)
        self.assertTrue(d_r["me"]["can_act_alerts"])
        self.assertEqual(d_r["me"]["role_label"], "Run")

        c_a, _, d_a = call("GET", "/api/ops", ADMIN_CN)
        self.assertEqual(c_a, 200)
        self.assertTrue(d_a["me"]["can_act_alerts"])
        self.assertEqual(d_a["me"]["role_label"], "Admin")

        alerts = d_r["alerts"]["items"]
        self.assertGreaterEqual(len(alerts), 2)
        p2_item = next(a for a in alerts if a["pri"] == "P2")
        p1_item = next(a for a in alerts if a["pri"] == "P1")

        # 1. View-only user -> 403 Forbidden
        code_v, _, body_v = call("POST", "/api/ops/alerts", VIEWER_CN, {"action": "ack", "items": [p1_item["key"]]})
        self.assertEqual(code_v, 403)
        self.assertIn("Run or Admin", body_v["error"])

        # 2. CSRF checks (missing token, wrong origin, wrong content-type -> 403)
        self.assertEqual(call("POST", "/api/ops/alerts", ADMIN_CN, {"action": "ack", "items": [p1_item["key"]]}, token="")[0], 403)
        self.assertEqual(call("POST", "/api/ops/alerts", ADMIN_CN, {"action": "ack", "items": [p1_item["key"]]}, origin="https://evil.example")[0], 403)
        self.assertEqual(call("POST", "/api/ops/alerts", ADMIN_CN, {"action": "ack", "items": [p1_item["key"]]}, ctype="text/plain")[0], 403)

        # 3. Run user bulk acknowledge (and tries to spoof sev=P1 on a live P2 alert -> server stores live P2!)
        code_b, _, body_b = call("POST", "/api/ops/alerts", RUNNER_CN, {
            "action": "ack",
            "items": [
                {"key": p1_item["key"], "sev": "P1"},
                {"key": p2_item["key"], "sev": "P1"},  # client spoof attempt!
            ],
            "note": "Bulk triage",
        })
        self.assertEqual(code_b, 200)
        self.assertEqual(body_b["count"], 2)
        with open(os.path.join(self.tmp, "ops-alert-state.json"), encoding="utf-8") as fh:
            saved_disk = json.load(fh)
        self.assertEqual(saved_disk["alerts"][p2_item["key"]]["sev"], "P2")  # server ignored spoofed P1!

        # View user sees who acked!
        _, _, d_v2 = call("GET", "/api/ops", VIEWER_CN)
        seen_p1 = next(a for a in d_v2["alerts"]["items"] if a["key"] == p1_item["key"])
        self.assertEqual(seen_p1["state"], "ack")
        self.assertIn("OPS.RUNNER", seen_p1["state_label"])

        # 4. Admin user snooze & undo
        code_s, _, _ = call("POST", "/api/ops/alerts", ADMIN_CN, {"action": "snooze", "items": [p1_item["key"]], "minutes": 60, "note": "Snoozed 1h"})
        self.assertEqual(code_s, 200)
        code_u, _, _ = call("POST", "/api/ops/alerts", ADMIN_CN, {"action": "undo", "items": [p1_item["key"]]})
        self.assertEqual(code_u, 200)

        # 5. Rate limiter triggers HTTP 429 + Retry-After (limit=4/min for ADMIN_CN; 2 used above -> 2 more succeed, 5th returns 429)
        self.assertEqual(call("POST", "/api/ops/alerts", ADMIN_CN, {"action": "ack", "items": [p1_item["key"]]})[0], 200)
        self.assertEqual(call("POST", "/api/ops/alerts", ADMIN_CN, {"action": "undo", "items": [p1_item["key"]]})[0], 200)
        code_429, hdrs_429, body_429 = call("POST", "/api/ops/alerts", ADMIN_CN, {"action": "ack", "items": [p1_item["key"]]})
        self.assertEqual(code_429, 429)
        self.assertIn("retry-after", hdrs_429)
        self.assertIn("wait", body_429["error"].lower())


class InPlaceRefreshAndAlertUiChromeTests(unittest.TestCase):
    """Headless Chrome tests for C (marked DOM node survives refresh) and D (Ack/Snooze/Undo/Bulk/Drawer/Viewer)."""

    def _start_server(self, cn_box, view, fleet, nal, tmp):
        act_path = os.path.join(tmp, "actions.json")
        with open(act_path, "w", encoding="utf-8") as fh:
            json.dump({"actions": {
                "netapp_expand": {
                    "title": "NetApp - expand a volume",
                    "aap": {"type": "job", "name": "NetApp - expand a volume"},
                    "vars": {},
                },
            }}, fh)
        env = {
            "PORTAL_DATA": tmp, "PORTAL_REPORTS": tmp, "PORTAL_ACTIONS": act_path,
            "PORTAL_AAP_URL": "http://127.0.0.1:9", "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_PATH": "/portal/", "PORTAL_WALL": "1", "PORTAL_OPERATIONS": "1",
            "PORTAL_NETAPP": "1", "PORTAL_AD": "1", "PORTAL_SITE_MAP": "1",
            "PORTAL_ADMINS": json.dumps([ADMIN_CN]),
            "PORTAL_REQUESTERS": json.dumps([RUNNER_CN]),
            "PORTAL_READERS": json.dumps([ADMIN_CN, RUNNER_CN, VIEWER_CN]),
        }
        cfg = sp.Config(env)
        portal = sp.Portal(cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
        wall = sp.WallLive(cfg, portal.log, collector=type("_C", (), {"view": lambda s: view})())
        wall.fleet = type("_F", (), {"viewed": lambda s: None, "model": lambda s, v, n: fleet})()
        nal_fake = type("_N", (), {
            "lock": threading.Condition(), "reading": False, "model": nal, "stale": "", "read_at": NOW,
            "viewed": lambda s: None, "tab_soon": lambda s: None,
            "shown_model": lambda s, m, cn, view=None: nal,
        })()
        h_cls = sp.make_handler(cfg, portal, STATIC, wall=wall, nal=nal_fake)
        srv = sp.PortalServer(("127.0.0.1", 0), h_cls)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        inner = "http://127.0.0.1:%d" % srv.server_address[1]

        class Front(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def _proxy(self, method):
                path = self.path[len("/portal"):] if self.path.startswith("/portal/") else self.path
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n > 0 else None
                hdrs = {
                    "X-SSL-Client-Verify": "SUCCESS",
                    "X-SSL-Client-S-DN": "CN=" + cn_box[0],
                    "Host": self.headers.get("Host") or "127.0.0.1",
                    "X-Forwarded-Proto": "https",
                }
                for k in ("Content-Type", "X-Portal-Token"):
                    if self.headers.get(k):
                        hdrs[k] = self.headers.get(k)
                if method == "POST":
                    hdrs["Origin"] = "https://" + hdrs["Host"]
                req = urllib.request.Request(inner + path, data=body, headers=hdrs, method=method)
                try:
                    with urllib.request.urlopen(req, timeout=15) as f:
                        code, raw, hd = f.status, f.read(), f.headers
                except urllib.error.HTTPError as e:
                    code, raw, hd = e.code, e.read(), e.headers
                self.send_response(code)
                for k in ("Content-Type", "Content-Security-Policy"):
                    if hd.get(k):
                        self.send_header(k, hd[k])
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            def do_GET(self): self._proxy("GET")
            def do_POST(self): self._proxy("POST")

        front = ThreadingHTTPServer(("127.0.0.1", 0), Front)
        threading.Thread(target=front.serve_forever, daemon=True).start()
        self.addCleanup(front.server_close)
        self.addCleanup(front.shutdown)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return "http://127.0.0.1:%d" % front.server_address[1]

    def test_c_and_d_in_place_refresh_and_alert_workspace_flows(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        tmp = tempfile.mkdtemp(prefix="chrome-1570-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, tmp, True)
        view, fleet, nal = make_rich_fixture(include_perf=True)
        cn_box = [RUNNER_CN]
        base = self._start_server(cn_box, view, fleet, nal, tmp)

        cdp = rf.CdpClient(browser, width=1280, height=900)
        self.addCleanup(cdp.close)
        cdp.go(base + "/portal/ops?freeze=1#overview")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('#vn-alert-workspace .vn-aw-row[data-alert-key]').length >= 3", timeout=15))

        # C: Mark a live tile & alert row DOM node, open drawer, check 1 alert, focus checkbox, scroll, mutate server value, trigger refresh!
        cdp.js("""(function(){
          var row = document.querySelector('#vn-alert-workspace .vn-aw-row[data-alert-key]');
          var tile = document.querySelector('.vn-tile[data-tile-id="t-ds"]');
          window.__markedRow = row;
          window.__markedTile = tile;
          row.__aliveMark = 'kept-1570';
          row.setAttribute('data-probe-node', 'survived');
          row.querySelector('.vn-aw-drbtn').click();
          var cb = row.querySelector('.vn-aw-pick');
          cb.click();
          cb.focus();
          window.scrollTo(0, 120);
        })()""")
        self.assertTrue(cdp.wait_js("!document.getElementById('vn-alert-drawer').hidden", timeout=5))

        # Mutate datastore usage on server before triggering in-place refresh (capacity is 20 TB -> free=1.6 TB => 92.0%)
        ds0 = view["sources"]["vc:vc01.sitea.corp.example.mil"]["snap"]["datastores"][0]
        ds0["free"] = int(0.08 * ds0["capacity"])
        cdp.js("document.getElementById('vn-now-btn').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.vn-tile[data-tile-id=\"t-ds\"] .vn-tile-big').textContent.includes('92.0%')", timeout=10))

        # Verify EXACT same DOM nodes survived refresh, drawer stayed open, checkbox stayed checked & focused, scroll kept!
        kept = cdp.js("""(function(){
          var row = document.querySelector('#vn-alert-workspace .vn-aw-row[data-alert-key]');
          var tile = document.querySelector('.vn-tile[data-tile-id="t-ds"]');
          var cb = row && row.querySelector('.vn-aw-pick');
          return {
            sameRow: row === window.__markedRow,
            sameTile: tile === window.__markedTile,
            mark: row && row.__aliveMark,
            probeAttr: row && row.getAttribute('data-probe-node'),
            drawerOpen: !document.getElementById('vn-alert-drawer').hidden,
            checked: !!(cb && cb.checked),
            focused: document.activeElement === cb,
            scrollY: window.scrollY
          };
        })()""")
        self.assertTrue(kept["sameRow"], kept)
        self.assertTrue(kept["sameTile"], kept)
        self.assertEqual(kept["mark"], "kept-1570")
        self.assertEqual(kept["probeAttr"], "survived")
        self.assertTrue(kept["drawerOpen"])
        self.assertTrue(kept["checked"])
        self.assertTrue(kept["focused"])
        self.assertGreaterEqual(kept["scrollY"], 100)

        # D: Bulk select 2 alerts in triage strip -> Acknowledge with note -> rows greyed & labelled "Acknowledged by ..."
        p1_before = cdp.js("document.querySelector('.vn-tile[data-tile-id=\"t-p1\"] .vn-tile-big').textContent")
        cdp.js("document.querySelectorAll('#vn-alert-workspace .vn-aw-pick')[1].click()")
        self.assertTrue(cdp.wait_js("document.getElementById('vn-triage-strip').innerText.includes('2 selected')", timeout=5))
        cdp.js("document.querySelector('#vn-triage-strip [data-act=\"alert-ack\"]').click()")
        self.assertTrue(cdp.wait_js("!document.getElementById('vn-alert-modal').hidden", timeout=5))
        cdp.js("document.getElementById('vn-aw-note').value='Investigating NIC link'; document.querySelector('#vn-aw-pop-form button[type=\"submit\"]').click()")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('#vn-alert-workspace .vn-aw-row.is-acked').length === 2", timeout=10))
        ws_txt = cdp.js("document.getElementById('vn-alert-workspace').innerText")
        self.assertIn("Acknowledged by", ws_txt)
        self.assertIn("Investigating NIC link", ws_txt)
        p1_after = cdp.js("document.querySelector('.vn-tile[data-tile-id=\"t-p1\"] .vn-tile-big').textContent")
        self.assertNotEqual(p1_before, p1_after)

        # Drawer shows timestamped history with note + Undo returns alert to open
        cdp.js("document.querySelector('#vn-alert-workspace .vn-aw-row.is-acked .vn-aw-drbtn').click()")
        self.assertTrue(cdp.wait_js("document.getElementById('vn-alert-drawer').innerText.includes('Investigating NIC link')", timeout=5))
        cdp.js("document.querySelector('#vn-alert-drawer [data-act=\"alert-undo\"]').click()")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('#vn-alert-workspace .vn-aw-row.is-acked').length === 1", timeout=10))

        # Snooze an open alert -> hidden from default list, "1 snoozed" chip reveals it with live countdown
        cdp.js("document.querySelector('#vn-alert-workspace .vn-aw-row:not(.is-acked) .vn-aw-drbtn').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('#vn-alert-drawer [data-act=\"alert-snooze\"]')", timeout=5))
        cdp.js("document.querySelector('#vn-alert-drawer [data-act=\"alert-snooze\"]').click()")
        self.assertTrue(cdp.wait_js("!document.getElementById('vn-alert-modal').hidden", timeout=5))
        # Verify custom option reveals custom minutes input
        cdp.js("var s=document.getElementById('vn-aw-duration'); s.value='custom'; s.dispatchEvent(new Event('change',{bubbles:true}));")
        self.assertFalse(cdp.js("document.getElementById('vn-aw-custom-wrap').classList.contains('vn-hidden')"))
        cdp.js("var s=document.getElementById('vn-aw-duration'); s.value='30'; s.dispatchEvent(new Event('change',{bubbles:true})); document.querySelector('#vn-aw-pop-form button[type=\"submit\"]').click()")
        self.assertTrue(cdp.wait_js("document.getElementById('vn-snoozed-chip').innerText.includes('1 snoozed')", timeout=10))
        self.assertEqual(cdp.js("document.querySelectorAll('#vn-alert-workspace .vn-aw-row.is-snoozed').length"), 0)
        cdp.js("document.getElementById('vn-snoozed-chip').click()")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('#vn-alert-workspace .vn-aw-row.is-snoozed').length === 1", timeout=5))
        self.assertTrue(cdp.js("!!document.querySelector('#vn-alert-workspace [data-snooze-until]')"))

        # View-only user sees who acked/snoozed, can open drawer, sees NO triage strip or action buttons
        cn_box[0] = VIEWER_CN
        cdp.go(base + "/portal/ops?freeze=1&as=viewer#overview")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('#vn-alert-workspace .vn-aw-row.is-acked').length === 1 && !document.getElementById('vn-triage-strip')", timeout=15))
        self.assertFalse(cdp.js("!!document.getElementById('vn-triage-strip')"))
        self.assertEqual(cdp.js("document.querySelectorAll('#vn-alert-workspace .vn-aw-pick').length"), 0)
        cdp.js("document.querySelector('#vn-alert-workspace .vn-aw-row.is-acked .vn-aw-drbtn').click()")
        self.assertTrue(cdp.wait_js("!document.getElementById('vn-alert-drawer').hidden", timeout=5))
        dr_txt = cdp.js("document.getElementById('vn-alert-drawer').innerText")
        self.assertIn("View only", dr_txt)
        self.assertIn("Acknowledged by", dr_txt)
        self.assertEqual(cdp.js("document.querySelectorAll('#vn-alert-drawer [data-act=\"alert-ack\"], #vn-alert-drawer [data-act=\"alert-undo\"]').length"), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
