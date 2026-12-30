#!/usr/bin/env python3
"""1.157.0: Comprehensive tests for VI & NetApp gate cuts (A1-A9), ANCC removal (B),
in-place keyed refresh + portalResponseJson (C), the read-only alert list (no acknowledge, no snooze) and the gate-2/gate-3 cuts.

Placeholder data only (SITEA, SITEB, corp.example.mil, 192.0.2.x, 198.51.100.x).
"""
import copy
import datetime
import io
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from page_access_fixture import grant_pages
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest import mock

import yaml
from jinja2 import StrictUndefined
from jinja2.nativetypes import NativeEnvironment

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = os.path.join(REPO, "roles", "site_portal_stack", "files")
STATIC = os.path.join(FILES, "static")
for _p in (
    FILES,
    os.path.join(REPO, "plugins", "module_utils"),
    os.path.join(REPO, "plugins", "filter"),
    os.path.join(REPO, "roles", "ontap_report", "library"),
    os.path.join(REPO, "tests"),
):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ansible.module_utils  # noqa: E402
import site_ontap_live  # noqa: E402
import site_report_db  # noqa: E402
for _mu_name, _mu_mod in (("site_report_db", site_report_db), ("site_ontap_live", site_ontap_live)):
    sys.modules.setdefault("ansible.module_utils." + _mu_name, _mu_mod)
    setattr(ansible.module_utils, _mu_name, _mu_mod)

import ontap_live_filters as olf  # noqa: E402
import ops_match  # noqa: E402
import ops_model  # noqa: E402
import render_field_148 as rf  # noqa: E402
import site_ontap_live_db as ldb  # noqa: E402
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

# 1.189.0: "Refresh now" and the center filter live in the More menu
_MENU_JS = ("(function(){ var b = Array.from(document.querySelectorAll('.gl-head-r button')).find(function(x){ return /More/.test(x.textContent); }); "
            "if (b.getAttribute('aria-expanded') !== 'true') b.click(); "
            "return Array.from(document.querySelectorAll('.gl-menu:not([hidden]) .gl-menu-item')).find(function(x){ return x.textContent.indexOf('__LABEL__') >= 0; }).click(); })()")
REFRESH_JS = _MENU_JS.replace("__LABEL__", "Refresh now")
FILTER_JS = "document.querySelector('.gl-site-pill').hidden ? 'ALL' : document.querySelector('.gl-site-pill').textContent"


def pick_center(label):
    return _MENU_JS.replace("__LABEL__", label)


def glance_js(n):
    """The 1.189.0 page keys: n=1 one critical cause, n=0 nothing wrong."""
    if not n:
        return ("causes: [], counts: {p1: 0, p2: 0, p3: 0, alerts: 0}, verdict: {sev: 'ok', text: 'All good', sub: ''}, "
                "read: {ok: 1, total: 1, not_read: [], oldest_text: '1m ago', as_of: ''}, center_health: []")
    return ("causes: [{id: 'c1', key: 'host_down:c1', kind: 'host_down', pri: 'P1', sev: 'crit', site: '', obj_kind: 'host', obj_id: 'esx99', obj_name: 'esx99', "
            "alerts: ['vcenter|abc|host_down'], members: [], related: [], title: 'NEW P1 HOST DOWN', short: 'NEW P1 HOST DOWN', where: 'esx99', age: '', since: 1764500100, "
            "chain: {}, impact: {services: [], vms: 0, p1_vms: null, ad_dcs: [], hosts: [], text: 'live'}, links: [], next: 'Check first: ping.'}], "
            "counts: {p1: 1, p2: 0, p3: 0, alerts: 1}, verdict: {sev: 'crit', text: '1 critical problem needs action now: NEW P1 HOST DOWN.', sub: ''}, "
            "read: {ok: 1, total: 1, not_read: [], oldest_text: '1m ago', as_of: ''}, center_health: []")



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
        self.assertIn("na.expand_label", js)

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
            "PORTAL_SITE_MAP": "1", "PORTAL_SWIS_URL": "https://sw.example.mil",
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
            "/ad", "/sitemap", "/access", "/admin",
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


class InPlaceRefreshAndAlertUiChromeTests(unittest.TestCase):
    """Headless Chrome tests for C (marked DOM node survives refresh) and the read-only alert list."""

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
        grant_pages(cfg, ["ops"], [RUNNER_CN, VIEWER_CN])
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

    def test_c_in_place_refresh_and_read_only_cause_list(self):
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
        self.assertTrue(cdp.wait_js("document.querySelectorAll('#vi-netapp .gl-cause[data-cause]').length >= 3", timeout=15))

        # C: Mark a live datastore row & cause row DOM node, focus the cause, scroll, mutate server value, trigger refresh!
        ds0_name = view["sources"]["vc:vc01.sitea.corp.example.mil"]["snap"]["datastores"][0]["name"]
        cdp.js("""(function(){
          var row = document.querySelector('#vi-netapp .gl-cause[data-cause]');
          var tile = Array.from(document.querySelectorAll('[data-pane="vmware"] tr[data-vn-key^="dsrow:"]')).find(function (r) { return r.innerText.indexOf('%s') >= 0 || r.textContent.indexOf('%s') >= 0; });
          window.__markedRow = row;
          window.__markedTile = tile;
          row.__aliveMark = 'kept-1570';
          row.focus();
          window.scrollTo(0, 120);
        })()""" % (ds0_name, ds0_name))

        # Mutate datastore usage on server before triggering in-place refresh (capacity is 20 TB -> free=1.6 TB => 92.0%)
        ds0 = view["sources"]["vc:vc01.sitea.corp.example.mil"]["snap"]["datastores"][0]
        ds0["free"] = int(0.08 * ds0["capacity"])
        cdp.js(REFRESH_JS + "; window.__markedRow.focus({preventScroll: true});")      # the menu takes the focus; the answer lands after this
        self.assertTrue(cdp.wait_js("window.__markedTile.isConnected && /(^|[^0-9])92 ?%/.test(window.__markedTile.textContent)", timeout=10))

        # Verify EXACT same DOM nodes survived refresh, focus kept, scroll kept!
        kept = cdp.js("""(function(){
          var row = window.__markedRow;
          return {
            sameRow: row.isConnected && document.querySelectorAll('.gl-cause[data-cause="' + row.getAttribute('data-cause') + '"]').length === 1,
            sameTile: window.__markedTile.isConnected,
            mark: row.__aliveMark,
            focused: document.activeElement === row,
            scrollY: window.scrollY
          };
        })()""")
        self.assertTrue(kept["sameRow"], kept)
        self.assertTrue(kept["sameTile"], kept)
        self.assertEqual(kept["mark"], "kept-1570")
        self.assertTrue(kept["focused"])
        self.assertGreaterEqual(kept["scrollY"], 100)

        # Read-only list: no acknowledge, no snooze, no drawer, no triage strip - for Run users and viewers alike
        for cn in (RUNNER_CN, VIEWER_CN):
            cn_box[0] = cn
            cdp.go(base + "/portal/ops?freeze=1&as=" + cn[:3].lower() + "#overview")
            self.assertTrue(cdp.wait_js("document.querySelectorAll('#vi-netapp .gl-cause[data-cause]').length >= 3", timeout=15))
            self.assertEqual(cdp.js("document.querySelectorAll('#vn-triage-strip, #vn-alert-drawer, #vn-alert-modal, #vn-snoozed-chip, .vn-aw-pick, [data-act=\"alert-ack\"], [data-act=\"alert-undo\"], [data-act=\"alert-snooze\"]').length"), 0)
            ws_txt = cdp.js("document.getElementById('vi-netapp').innerText")
            for word in ("Acknowledge", "Snooze", "Undo"):
                self.assertNotIn(word, ws_txt)
            self.assertEqual(cdp.js("document.querySelectorAll('#vi-netapp .gl-cause button, #vi-netapp .gl-cause input').length"), 0)


class Gate1SafetyRulesTests(unittest.TestCase):
    """One dedicated unit test per gate-1 rule (a through q): never hide or lower a P1."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gate1-1570-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _start_chrome_server(self, cn_box, view_box, fleet_box, nal_box, tmp, api_hook=None):
        act_path = os.path.join(tmp, "actions.json")
        with open(act_path, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
        env = {
            "PORTAL_DATA": tmp, "PORTAL_REPORTS": tmp, "PORTAL_ACTIONS": act_path,
            "PORTAL_AAP_URL": "http://127.0.0.1:9", "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_PATH": "/portal/", "PORTAL_WALL": "1", "PORTAL_OPERATIONS": "1",
            "PORTAL_NETAPP": "1", "PORTAL_AD": "1", "PORTAL_SITE_MAP": "1",
            "PORTAL_ADMINS": json.dumps([ADMIN_CN]),
            "PORTAL_REQUESTERS": json.dumps([RUNNER_CN]),
            "PORTAL_READERS": json.dumps([ADMIN_CN, RUNNER_CN, VIEWER_CN]),
        }
        env["PORTAL_WALL_OPTS"] = json.dumps({"site_pattern": "(?i)(SITE[ABC])"})
        cfg = sp.Config(env)
        portal = sp.Portal(cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
        grant_pages(cfg, ["ops"], [RUNNER_CN, VIEWER_CN])
        wall = sp.WallLive(cfg, portal.log, collector=type("_C", (), {"view": lambda s: view_box[0]})())
        wall.fleet = type("_F", (), {"viewed": lambda s: None, "model": lambda s, v, n: fleet_box[0]})()
        nal_fake = type("_N", (), {
            "lock": threading.Condition(), "reading": False,
            "model": property(lambda s: nal_box[0]), "stale": "", "read_at": NOW,
            "viewed": lambda s: None, "tab_soon": lambda s: None,
            "shown_model": lambda s, m, cn, view=None: nal_box[0],
        })()
        h_cls = sp.make_handler(cfg, portal, STATIC, wall=wall, nal=nal_fake)
        srv = sp.PortalServer(("127.0.0.1", 0), h_cls)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        inner = "http://127.0.0.1:%d" % srv.server_address[1]

        class Front(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _proxy(self, method):
                if api_hook is not None and self.path.startswith("/portal/api/ops") and method == "GET":
                    hook_res = api_hook(self.path)
                    if hook_res is not None:
                        code, raw, ctype = hook_res
                        self.send_response(code)
                        self.send_header("Content-Type", ctype)
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                        return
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

            def do_GET(self):
                self._proxy("GET")

            def do_POST(self):
                self._proxy("POST")

        front = ThreadingHTTPServer(("127.0.0.1", 0), Front)
        threading.Thread(target=front.serve_forever, daemon=True).start()
        self.addCleanup(front.server_close)
        self.addCleanup(front.shutdown)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return "http://127.0.0.1:%d" % front.server_address[1]

    def test_gate1_b_unmanage_threshold_parity_and_no_alerts_route(self):
        act_path = os.path.join(self.tmp, "actions.json")
        with open(act_path, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
        now_t = time.time()
        view = {
            "sources": {
                "vc:vc01.sitea.corp.example.mil": {
                    "kind": "vcenter", "name": "vc01.sitea.corp.example.mil", "state": "ok", "at": now_t - 5,
                    "snap": {
                        "site": "SITEA", "clusters": [{"name": "cl01", "ha": True}],
                        "hosts": [{"name": "esx01.sitea.corp.example.mil", "cluster": "cl01", "state": "connected", "maint": False}],
                        "datastores": [{"name": "ds01", "type": "NFS", "capacity": 10 * TB, "free": 2 * TB, "accessible": True, "hosts": ["esx01.sitea.corp.example.mil"]}],
                        "vms": [],
                    },
                },
            },
            "history": {}, "cap_history": {},
        }
        fleet = {
            "feed": {"state": "ok", "asof": now_t - 5},
            "nodes": [{
                "caption": "esx01.sitea.corp.example.mil", "status": "unmanaged",
                "unmanaged": True, "unmanage_from": now_t - 12 * 3600, "unmanage_until": now_t + 24 * 3600,
                "reason": "Patching",
            }],
        }
        env = {
            "PORTAL_DATA": self.tmp, "PORTAL_REPORTS": self.tmp, "PORTAL_ACTIONS": act_path,
            "PORTAL_AAP_URL": "http://127.0.0.1:9", "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_PATH": "/portal/", "PORTAL_WALL": "1", "PORTAL_OPERATIONS": "1",
            "PORTAL_OPS_UNMANAGE_FLAG_HOURS": "24",
            "PORTAL_ADMINS": json.dumps([ADMIN_CN]),
            "PORTAL_REQUESTERS": json.dumps([RUNNER_CN]),
            "PORTAL_READERS": json.dumps([ADMIN_CN, RUNNER_CN, VIEWER_CN]),
        }
        cfg = sp.Config(env)
        portal = sp.Portal(cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
        grant_pages(cfg, ["ops"], [RUNNER_CN, VIEWER_CN])
        wall = sp.WallLive(cfg, portal.log, collector=type("_C", (), {"view": lambda s: view})())
        wall.fleet = type("_F", (), {"viewed": lambda s: None, "model": lambda s, v, n: fleet})()
        h_cls = sp.make_handler(cfg, portal, STATIC, wall=wall)

        def call(method, path, cn, body=None):
            raw = json.dumps(body).encode("utf-8") if body is not None else b""
            buf = io.BytesIO()
            h = h_cls.__new__(h_cls)
            h.path, h.command, h.request_version = path, method, "HTTP/1.1"
            h.requestline = "%s %s HTTP/1.1" % (method, path)
            h.log_message = lambda *a: None
            h.headers = {"Host": "portal.example.mil", "X-SSL-Client-Verify": "SUCCESS", "X-SSL-Client-S-DN": "CN=" + cn}
            if method == "POST":
                h.headers.update({"Content-Length": str(len(raw)), "Content-Type": "application/json", "Origin": "https://portal.example.mil", "X-Portal-Token": portal.token(cn)})
            h.client_address = ("192.0.2.9", 50000)
            h.rfile, h.wfile = io.BytesIO(raw), buf
            getattr(h, "do_" + method)()
            head, _, rbody = buf.getvalue().partition(b"\r\n\r\n")
            return int(head.splitlines()[0].split()[1]), json.loads(rbody.decode("utf-8") or "{}")

        # The acknowledge route is gone (read-only alerts): 404, never a write
        c_gone, _ = call("POST", "/api/ops/alerts", RUNNER_CN, {"action": "ack", "items": []})
        self.assertEqual(c_gone, 404)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "ops-alert-state.json")))

        # 2. 12h unmanaged with 24h threshold is P3 on GET -> POST uses same 24h threshold and stores P3 (not default 8h P2!)
        _, doc_get = call("GET", "/api/ops", RUNNER_CN)
        um_alert = next(a for a in doc_get["alerts"]["items"] if a["condition"] == "unmanaged")
        self.assertEqual(um_alert["pri"], "P3")

    def test_gate1_d_full_sha256_keys_and_vm_moref_uniqueness(self):
        # Two datastore IDs sharing their first 145 characters get distinct sha256 keys
        prefix = "vc01.sitea.corp.example.mil:" + ("long_datastore_prefix_" * 7)
        self.assertGreater(len(prefix), 145)
        k_a = ops_model._alert_key("vcenter", prefix + "01", "ds_capacity")
        k_b = ops_model._alert_key("vcenter", prefix + "02", "ds_capacity")
        self.assertNotEqual(k_a, k_b)
        self.assertEqual(len(k_a.split("|")[1]), 64)

        # Two locked VMs with the SAME short name on one host with different morefs -> two distinct P1 alerts
        view = {
            "sources": {
                "vc:vc01.sitea.corp.example.mil": {
                    "kind": "vcenter", "name": "vc01.sitea.corp.example.mil", "state": "ok", "at": NOW - 5,
                    "snap": {
                        "site": "SITEA", "clusters": [{"name": "cl01", "ha": True}],
                        "hosts": [{"name": "esx01.sitea.corp.example.mil", "cluster": "cl01", "state": "connected", "maint": False}],
                        "datastores": [],
                        "vms": [
                            {"id": "vm-101", "name": "app01.sitea.corp.example.mil", "host": "esx01.sitea.corp.example.mil", "power": "poweredOn", "conn": "connected", "cpu_pct": 100.0, "heartbeat": "red"},
                            {"id": "vm-102", "name": "app01.siteb.corp.example.mil", "host": "esx01.sitea.corp.example.mil", "power": "poweredOn", "conn": "connected", "cpu_pct": 100.0, "heartbeat": "red"},
                        ],
                    },
                },
            },
            "history": {}, "cap_history": {},
        }
        doc = ops_model.build_ops_model(view, now=NOW)
        locked = [a for a in doc["alerts"]["p1"] if a["condition"] == "vm_locked"]
        self.assertEqual(len(locked), 2)
        self.assertNotEqual(locked[0]["key"], locked[1]["key"])

    def test_gate1_g_refresh_request_sequence_drops_older_response(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        view, fleet, nal = make_rich_fixture()
        cn_box = [RUNNER_CN]
        base = self._start_chrome_server(cn_box, [view], [fleet], [nal], self.tmp)
        cdp = rf.CdpClient(browser, width=1280, height=900)
        self.addCleanup(cdp.close)
        cdp.go(base + "/portal/ops?freeze=1#overview")
        self.assertTrue(cdp.wait_js("!!document.querySelector('#vi-netapp .gl-verdict') && !!document.querySelector('#vi-netapp .gl-center')", timeout=15))

        # Wrap fetch so request #1 (old all-clear) resolves AFTER request #2 (new 1 P1)
        cdp.js("""(function(){
          var orig = window.fetch;
          var calls = 0;
          var holdResolve = null;
          window.__releaseSlow = function(){ if (holdResolve) holdResolve(); };
          window.fetch = function(url, opts){
            if (String(url).indexOf('/api/ops') >= 0 && (!opts || !opts.method || opts.method === 'GET')) {
              calls++;
              var c = calls;
              if (c === 1) {
                return new Promise(function(res){
                  holdResolve = function(){
                    res(new Response(JSON.stringify({
                      model_version: 1, now: 1764500100, as_of: 'old-time', zone: 'UTC', feeds: [],
                      summary: {p1: 0, p2: 0, p3: 0, hosts_total: 0, hosts_online: 0, hosts_down: 0, hosts_maint: 0, clusters: 0, datastores: 0, aggregates: 0, volumes: 0},
                      vcenters: [], vmware: {}, datastores: [], netapp: {configured: false, aggregates: [], volumes: [], snapmirror: [], nodes: [], disks: {rows: []}, ems: {rows: []}, versions: [], perf: {rows: []}},
                      what_breaks: {hottest: null, sites: []}, alerts: {p1: [], p2: [], p3: [], items: [], counts: {open: 0}}, me: {can_act_alerts: true}, __GLANCE0__
                    }), {status: 200, headers: {'Content-Type': 'application/json'}}));
                  };
                });
              }
              return Promise.resolve(new Response(JSON.stringify({
                model_version: 1, now: 1764500200, as_of: 'new-time', zone: 'UTC', feeds: [],
                summary: {p1: 1, p2: 0, p3: 0, hosts_total: 0, hosts_online: 0, hosts_down: 0, hosts_maint: 0, clusters: 0, datastores: 0, aggregates: 0, volumes: 0},
                vcenters: [], vmware: {}, datastores: [], netapp: {configured: false, aggregates: [], volumes: [], snapmirror: [], nodes: [], disks: {rows: []}, ems: {rows: []}, versions: [], perf: {rows: []}},
                what_breaks: {hottest: null, sites: []},
                alerts: {p1: [{key: 'vcenter|abc|host_down', pri: 'P1', state: 'open', handled: false, first_seen: 1764500100, title: 'NEW P1 HOST DOWN', desc: 'live', asset: 'esx99', history: []}], p2: [], p3: [], items: [{key: 'vcenter|abc|host_down', pri: 'P1', state: 'open', handled: false, first_seen: 1764500100, title: 'NEW P1 HOST DOWN', desc: 'live', asset: 'esx99', history: []}], counts: {open: 1}},
                me: {can_act_alerts: true}, __GLANCE1__
              }), {status: 200, headers: {'Content-Type': 'application/json'}}));
            }
            return orig.apply(this, arguments);
          };
          %s; %s;
        })()""".replace("__GLANCE0__", glance_js(0)).replace("__GLANCE1__", glance_js(1)) % (REFRESH_JS, REFRESH_JS))
        self.assertTrue(cdp.wait_js("document.getElementById('vi-netapp').innerText.includes('NEW P1 HOST DOWN')", timeout=10))
        cdp.js("window.__releaseSlow()")
        time.sleep(0.3)
        self.assertIn("NEW P1 HOST DOWN", cdp.js("document.getElementById('vi-netapp').innerText"))
        self.assertTrue(cdp.wait_js("document.querySelector('a.gl-tab[data-tab=overview]').innerText.includes('1 critical') && document.querySelector('.gl-verdict').innerText.includes('NEW P1')", timeout=10))

    def test_gate1_h_empty_or_shapeless_200_keeps_last_snapshot_marked_stale(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        view, fleet, nal = make_rich_fixture()
        empty_mode = [False]

        def hook(_path):
            if empty_mode[0]:
                return 200, b"", "application/json"
            return None

        base = self._start_chrome_server([RUNNER_CN], [view], [fleet], [nal], self.tmp, api_hook=hook)
        cdp = rf.CdpClient(browser, width=1280, height=900)
        self.addCleanup(cdp.close)
        cdp.go(base + "/portal/ops?freeze=1#overview")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('#vi-netapp .gl-cause[data-cause]').length >= 2", timeout=15))
        p1_before = cdp.js("document.querySelector('a.gl-tab[data-tab=overview]').innerText")
        self.assertRegex(p1_before, r"[1-9]\d* critical")

        # Return HTTP 200 with empty body -> MUST keep last snapshot, mark stale with time, never "All clear"!
        empty_mode[0] = True
        cdp.js(REFRESH_JS)
        self.assertTrue(cdp.wait_js("!!document.getElementById('vn-refresh-err')", timeout=10))
        self.assertEqual(cdp.js("document.querySelector('a.gl-tab[data-tab=overview]').innerText"), p1_before)
        p1_tile_txt = cdp.js("document.querySelector('.gl-head, #vi-netapp').parentElement.innerText")
        self.assertNotIn("All clear", p1_tile_txt)
        self.assertNotIn("All good", p1_tile_txt)
        self.assertRegex(cdp.js("document.getElementById('vn-refresh-err').innerText"), r"Refresh failed \d\d:\d\d - showing data from \d\d:\d\d")
        self.assertEqual(cdp.js("document.querySelectorAll('.gl-gauge.s-ok').length"), 0)     # an old value is never shown as OK
        self.assertIn("error", cdp.js("document.querySelector('.gl-read-slot').innerText"))

    def test_gate1_i_keyed_patch_replaces_changed_tag_and_preserves_focus_on_reorder(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        view, fleet, nal = make_rich_fixture(now=time.time())  # stale alerts show Not read instead of P2
        aggr = next(a for a in view["sources"]["ontap:na-sitea-01"]["snap"]["aggrs"] if a["name"] == "aggr2_ssd_a02")
        aggr["used"] = int(0.90 * aggr["size"])             # a warning of its own row (volume warnings are one line since 1.194.0)
        base = self._start_chrome_server([RUNNER_CN], [view], [fleet], [nal], self.tmp)
        cdp = rf.CdpClient(browser, width=1280, height=900)
        self.addCleanup(cdp.close)

        # Part 1: a live node with the right key but another tag (<p> where the page draws <a>) is replaced, not patched
        cdp.go(base + "/portal/ops?freeze=1#overview")
        self.assertTrue(cdp.wait_js("!!document.querySelector('a.gl-gauge[data-vn-key=\"gauge:ds\"]')", timeout=15))
        cdp.js("var a=document.querySelector('[data-vn-key=\"gauge:ds\"]'), p=document.createElement('p'); p.setAttribute('data-vn-key','gauge:ds'); a.replaceWith(p);")
        self.assertEqual(cdp.js("document.querySelector('[data-vn-key=\"gauge:ds\"]').tagName"), "P")
        view["sources"]["vc:vc01.sitea.corp.example.mil"]["snap"]["datastores"][0]["free"] -= TB
        cdp.js(REFRESH_JS)
        self.assertTrue(cdp.wait_js("document.querySelector('[data-vn-key=\"gauge:ds\"]').tagName === 'A' && !!document.querySelector('a[data-vn-key=\"gauge:ds\"] svg')", timeout=10))

        # Part 2: Focus preserved when an alert row escalates and reorders earlier via insertBefore
        cdp.go(base + "/portal/ops?freeze=1#overview")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('#vi-netapp .gl-cause[data-cause]').length >= 3", timeout=15))
        # Find the warning about aggr2_ssd_a02 (after the critical rows), focus it, then escalate it to critical
        focused = cdp.js("""(function(){
          document.querySelectorAll('[data-fold-btn="ov:p2"][aria-expanded="false"]').forEach(function(b){ b.click(); });
          var rows = Array.from(document.querySelectorAll('#vi-netapp .gl-cause[data-cause]'));
          var w = rows.find(function(r){ return r.classList.contains('s-warn') && r.innerText.includes('aggr2_ssd_a02 is'); });
          if (!w) return rows.map(function(r){ return r.className + '|' + r.textContent.slice(0, 70); });
          w.focus();
          window.__focusRow = w;
          window.__before = rows.indexOf(w);
          return w.getAttribute('data-cause');
        })()""")
        self.assertIsInstance(focused, str, focused)
        self.assertTrue(cdp.js("document.activeElement === window.__focusRow"))
        # Escalate it from P2 to P1 so the rows reorder
        aggr["used"] = int(0.99 * aggr["size"])
        cdp.js(REFRESH_JS + "; window.__focusRow.focus();")      # the menu takes the focus; the answer lands after this
        # it leaves the warning list for the critical one: same cause, further up, and the keyboard focus goes with it
        self.assertTrue(cdp.wait_js("!!document.querySelector('.gl-cause.s-crit[data-cause=\"%s\"]')" % focused, timeout=10))
        now = "document.querySelector('#vi-netapp .gl-cause[data-cause=\"%s\"]')" % focused
        self.assertEqual(cdp.js("document.querySelectorAll('#vi-netapp .gl-cause[data-cause=\"%s\"]').length" % focused), 1)
        self.assertLess(cdp.js("Array.from(document.querySelectorAll('#vi-netapp .gl-cause[data-cause]')).indexOf(%s)" % now), cdp.js("window.__before"))
        self.assertTrue(cdp.js("document.activeElement === " + now))

    def test_ems_event_is_a_block_not_a_line_of_raw_text(self):
        """1.194.0: a known event in plain words, its facts apart, ONTAP's own text behind a click that stays open; no side scroll."""
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        view, fleet, nal = make_rich_fixture(now=time.time())
        name = "Nblade.noSmbVerNegotiated"
        raw = ('%s: For Vserver "svm_sitea_cif", Data ONTAP(R) could not negotiate with the client "192.0.2.44" because it does not '
               'support any of the SMB protocol versions that the client sent in the list "<PC NETWORK PROGRAM 1.0;LANMAN1.0;'
               'Windows for Workgroups 3.1a;LM1.2X002;LANMAN2.1;NT LM 0.12>".' % name).ljust(420, "x")[:400]
        row = nal["parts"]["ems"]["rows"][0]
        nal["parts"]["ems"]["rows"] += [
            dict(row, ev=name, n=1, st="warning", sev="Error", msg=raw),
            dict(row, ev="made.up.event", n=3, texts=2, st="warning", sev="Error", msg="made.up.event: " + "Something long happened here. " * 9)]
        base = self._start_chrome_server([RUNNER_CN], [view], [fleet], [nal], self.tmp)
        for width in (1280, 800):
            cdp = rf.CdpClient(browser, width=width, height=1000)
            self.addCleanup(cdp.close)
            cdp.go(base + "/portal/ops?freeze=1#netapp/node/na-sitea-01a")
            self.assertTrue(cdp.wait_js("document.querySelectorAll('.gl-sheet .gl-ems > li').length === 3", timeout=15))
            texts = cdp.js("Array.from(document.querySelectorAll('.gl-sheet .gl-ems > li')).map(function(l){return l.innerText;})")
            smb = next(t for t in texts if "over SMB" in t)
            self.assertNotIn("LANMAN", smb)
            self.assertIn("svm_sitea_cif", smb)
            self.assertIn("192.0.2.44", smb)
            other = next(t for t in texts if "made.up.event" in t)
            self.assertEqual(other.count("made.up.event"), 1)
            self.assertIn("3 times", other)
            self.assertIn("latest of 2 different texts", other)
            self.assertIn("Disk 1.0.4 failed", "".join(texts))
            opened = "Array.from(document.querySelectorAll('.gl-sheet .gl-ems details')).filter(function(d){return d.open && d.innerText.includes('LANMAN2.1') && d.innerText.includes('Cut after 400');}).length"
            cdp.js("document.querySelectorAll('.gl-sheet .gl-ems details').forEach(function(d){d.open=true;})")
            self.assertTrue(cdp.wait_js(opened + ' === 1', timeout=5))
            cdp.js(REFRESH_JS)
            time.sleep(1)
            self.assertEqual(cdp.js(opened), 1)             # a refresh does not close what somebody reads
            self.assertTrue(cdp.js("Array.from(document.querySelectorAll('.gl-sheet, .gl-sheet .gl-ems li, .gl-sheet .gl-ems p')).every(function(e){return e.scrollWidth <= e.clientWidth + 1;})"))
            if os.environ.get("EMS_SHOTS"):
                cdp.screenshot(os.path.join(os.environ["EMS_SHOTS"], "ems-%d.png" % width))
            cdp.js("Array.from(document.querySelectorAll('.gl-sheet .gl-kvs a.gl-link')).find(function(a){return a.textContent === 'aggr1_ssd_a01';}).click()")
            self.assertTrue(cdp.wait_js("(document.querySelector('.gl-sheet .gl-sheet-title')||{innerText:''}).innerText.includes('aggr1_ssd_a01')", timeout=5))

    def test_gate1_j_stale_never_improves_keeps_severity_with_last_read_label(self):
        view = {
            "sources": {
                "ontap:na-sitea-01": {
                    "kind": "ontap", "name": "na-sitea-01", "state": "ok", "at": NOW - 900,
                    "snap": {
                        "cluster": "na-sitea-01",
                        "aggrs": [
                            {"name": "aggr_crit99", "node": "n1", "size": 100 * TB, "used": 99 * TB, "is_root": False},
                            {"name": "aggr_warn88", "node": "n1", "size": 100 * TB, "used": 88 * TB, "is_root": False},
                            {"name": "aggr_ok40", "node": "n1", "size": 100 * TB, "used": 40 * TB, "is_root": False},
                        ],
                    },
                },
            },
            "history": {}, "cap_history": {},
        }
        doc = ops_model.build_ops_model(view, opts={"stale": 600}, now=NOW)
        ags = {a["name"]: a for a in doc["netapp"]["aggregates"]}
        self.assertEqual(ags["aggr_crit99"]["sev"], "crit")
        self.assertIn("stale, last read", ags["aggr_crit99"]["stale_label"])
        self.assertEqual(ags["aggr_warn88"]["sev"], "warn")
        self.assertIn("stale, last read", ags["aggr_warn88"]["stale_label"])
        self.assertEqual(ags["aggr_ok40"]["sev"], "unknown")
        # 99%-full stays P1 (NEVER downgraded to P3 watch!)
        self.assertTrue(any("aggr_crit99" in a["title"] and "stale, last read" in a["desc"] for a in doc["alerts"]["p1"]))
        self.assertFalse(any("aggr_crit99" in a["title"] for a in doc["alerts"]["p3"]))
        self.assertTrue(any("aggr_warn88" in a["title"] and "stale, last read" in a["desc"] for a in doc["alerts"]["p2"]))

    def test_gate1_k_one_alert_source_db_only_netapp_crit_warn_in_overview(self):
        nal_db_only = {
            "run": {"as_of": "2026-11-30 11:55 UTC", "read_at": "2026-11-30T11:55:00Z", "job": 1, "old": False, "opts": {}},
            "aggrs": [{"c": "na-db-01", "a": "aggr_full99", "node": "n1", "site": "SITEA", "pct": 99.0, "size": 100 * TB, "free": 1 * TB, "st": "critical"}],
            "volumes": [{"c": "na-db-01", "svm": "svm1", "v": "vol_full96", "site": "SITEA", "aggr": "aggr_full99", "size": 10 * TB, "used": int(9.6 * TB), "free": int(0.4 * TB), "pct": 96.0, "st": "critical"}],
            "parts": {
                "nodes": {"rows": [{"cluster": "na-db-01", "node": "n1", "site": "SITEA", "state": "down", "takeover": "No", "st": "critical"}]},
                "disks": {"rows": [{"cluster": "na-db-01", "node": "n1", "site": "SITEA", "failed": 2, "rebuild": 0, "spares": 0, "st": "critical", "why": "2 broken"}]},
                "ems": {"rows": [{"t": "2026-11-30T11:50:00Z", "cluster": "na-db-01", "node": "n1", "site": "SITEA", "ev": "disk.fail", "n": 1, "sev": "Emergency", "st": "critical", "msg": "Disk failed"}]},
                "perf": {"rows": [{"cluster": "na-db-01", "svm": "svm1", "vol": "vol_full96", "site": "SITEA", "lat": 40.0, "iops": 5000, "mbs": 200.0, "st": "critical"}]},
            },
        }
        doc = ops_model.build_ops_model({}, nal_shown=nal_db_only, now=NOW)
        p1_conds = {a["condition"] for a in doc["alerts"]["p1"]}
        self.assertTrue({"aggr_capacity", "vol_health", "node_health", "disk_health", "ems", "perf_latency"} <= p1_conds, p1_conds)
        self.assertEqual(doc["summary"]["p1_total"], 6)
        self.assertEqual(doc["summary"]["p1"], 3)  # aggregate, volume (including latency), node (including disk and EMS)

    def test_gate1_l_offline_lun_independent_of_volumes_and_unread_lun_state_unknown(self):
        # 1. Volume inventory failed (volumes: None), but LUN list returned an offline LUN -> P1 STILL emitted!
        view = {
            "sources": {
                "ontap:na-sitea-01": {
                    "kind": "ontap", "name": "na-sitea-01", "state": "ok", "at": NOW - 5,
                    "snap": {
                        "cluster": "na-sitea-01",
                        "volumes": None,
                        "luns": [{"name": "lun_down01", "path": "/vol/vol_x/lun_down01", "svm": "svm1", "volume": "vol_x", "state": "offline"}],
                    },
                },
            },
            "history": {}, "cap_history": {},
        }
        doc = ops_model.build_ops_model(view, now=NOW)
        self.assertTrue(any(a["condition"] == "lun_state" and "OFFLINE" in a["title"] for a in doc["alerts"]["p1"]))

        # 2. DB-only LUN whose online/offline state was never read (capacity st="ok", no "state") -> "state unknown", never "ok"!
        nal_db = {
            "run": {"as_of": "2026-11-30 11:55 UTC", "read_at": "2026-11-30T11:55:00Z", "job": 1, "old": False, "opts": {}},
            "aggrs": [],
            "volumes": [{
                "c": "na-db-01", "svm": "svm1", "v": "vol_lun_db", "lun": "lun_db01",
                "vol_size": 10 * TB, "vol_used": 4 * TB, "size": 5 * TB, "used": 2 * TB, "pct": 40.0, "st": "ok",
            }],
            "parts": {},
        }
        doc2 = ops_model.build_ops_model({}, nal_shown=nal_db, now=NOW)
        vol = doc2["netapp"]["volumes"][0]
        self.assertEqual(vol["lun_sev"], "unknown")
        self.assertEqual(vol["lun_state"], "state unknown")

    def test_gate1_m_backed_by_current_cycle_only_and_datacenter_key(self):
        naa1 = ops_match.serial_to_naa("SERDC1111111")
        naa2 = ops_match.serial_to_naa("SERDC2222222")
        view = {
            "sources": {
                "vc:vc01.corp.example.mil": {
                    "kind": "vcenter", "name": "vc01.corp.example.mil", "state": "ok", "at": NOW - 5,
                    "snap": {
                        "site": "SITEA", "clusters": [], "hosts": [], "vms": [],
                        "datastores": [
                            {"name": "ds_shared_name", "datacenter": "DC1", "type": "VMFS", "capacity": 10 * TB, "free": 5 * TB, "accessible": True, "vmfs_extents": [naa1]},
                            {"name": "ds_shared_name", "datacenter": "DC2", "type": "VMFS", "capacity": 10 * TB, "free": 5 * TB, "accessible": True, "vmfs_extents": [naa2]},
                        ],
                    },
                },
                "ontap:na-01": {
                    "kind": "ontap", "name": "na-01", "state": "ok", "at": NOW - 5,
                    "snap": {
                        "cluster": "na-01",
                        "volumes": [
                            {"name": "vol_dc1", "svm": "svm1", "aggr": "ag1", "size": 10 * TB, "used": 5 * TB},
                            {"name": "vol_dc2", "svm": "svm1", "aggr": "ag1", "size": 10 * TB, "used": 5 * TB},
                        ],
                        "luns": [
                            {"name": "lun1", "svm": "svm1", "volume": "vol_dc1", "serial": "SERDC1111111", "state": "online"},
                            {"name": "lun2", "svm": "svm1", "volume": "vol_dc2", "serial": "SERDC2222222", "state": "online"},
                        ],
                        "interfaces": [],
                    },
                },
            },
            "history": {}, "cap_history": {},
        }
        # Same-named datastores in two datacenters under one vCenter get their OWN distinct backing
        doc_ok = ops_model.build_ops_model(view, now=NOW)
        by_dc = {d["datacenter"]: d for d in doc_ok["datastores"]}
        self.assertEqual(by_dc["DC1"]["backed_by"]["volume"], "vol_dc1")
        self.assertEqual(by_dc["DC2"]["backed_by"]["volume"], "vol_dc2")

        # Failed vCenter retaining old snap -> NOT verified
        v_fail_vc = copy.deepcopy(view)
        v_fail_vc["sources"]["vc:vc01.corp.example.mil"]["state"] = "error"
        doc_fvc = ops_model.build_ops_model(v_fail_vc, now=NOW)
        self.assertTrue(all(not d["backed_by"]["matched"] for d in doc_fvc["datastores"]))

        # Expired ONTAP snapshot -> NOT verified
        v_exp_on = copy.deepcopy(view)
        v_exp_on["sources"]["ontap:na-01"]["at"] = NOW - 900
        doc_eon = ops_model.build_ops_model(v_exp_on, opts={"stale": 600}, now=NOW)
        self.assertTrue(all(not d["backed_by"]["matched"] for d in doc_eon["datastores"]))

    def test_ems_clients_texts_and_truncation(self):
        now = datetime.datetime.fromtimestamp(NOW, datetime.timezone.utc)
        smb = "Nblade.noSmbVerNegotiated"

        def event(name, msg, t="bad"):
            return {"node": {"name": "na-01a"}, "message": {"name": name, "severity": "error"}, "log_message": msg, "time": t}

        records = [event(smb, 'Could not negotiate with the client "192.0.2.1"'),
                   event(smb, "Could not negotiate with the client 192.0.2.2, because ..."),
                   event("other", "x" * 400 + "a", NOW - 1), event("other", "x" * 400, NOW),
                   event("other", "x" * 400 + "a"), event("long", "y" * 401)]
        part = olf._ems([{"_name": "na-01", "data": {"ems": {"records": records}}}], {}, now)
        self.assertEqual((part["counts"]["events"], part["counts"]["kinds"]), (6, 4))
        part["rows"].append({"ev": "legacy", "msg": "z" * 400})
        doc = ops_model.build_ops_model({}, nal_shown={"parts": {"ems": part}}, now=NOW)
        rows = doc["netapp"]["ems"]["rows"]
        self.assertCountEqual([r["msg"] for r in rows if r["ev"] == smb], [e["log_message"] for e in records[:2]])
        self.assertEqual(len({a["key"] for a in doc["alerts"]["items"] if smb in a["title"]}), 2)
        other = next(r for r in rows if r["ev"] == "other")
        self.assertEqual((other["n"], other["texts"], other["msg_cut"]), (3, 2, False))
        self.assertEqual({r["ev"] for r in rows if r["msg_cut"] and len(r["msg"]) == 400}, {"long", "legacy"})

    def test_gate1_n_ems_worst_severity_kept_before_row_limit(self):
        now_dt = datetime.datetime(2026, 11, 30, 12, 0, 0, tzinfo=datetime.timezone.utc)
        recs = [{
            "time": "2026-11-30T10:00:00Z",
            "node": {"name": "na-01a"},
            "message": {"name": "callhome.chassis.overtemp", "severity": "emergency"},
            "log_message": "Chassis overtemp",
        }]
        for i in range(55):
            recs.append({
                "time": "2026-11-30T11:%02d:00Z" % (i % 59),
                "node": {"name": "na-01a"},
                "message": {"name": "err.group.%03d" % i, "severity": "error"},
                "log_message": "Routine error %d" % i,
            })
        up = [{"_name": "na-01", "data": {"ems": {"records": recs}, "svms": {"records": []}}}]
        out = olf._ems(up, {"ems_hours": 24, "ems_ignore": [], "ems_ignore_ldap": "never"}, now_dt)
        self.assertEqual(len(out["rows"]), olf.ROWS_MAX)
        self.assertEqual((out["counts"]["events"], out["counts"]["kinds"]), (56, 56))
        self.assertEqual(out["rows"][0]["ev"], "callhome.chassis.overtemp")
        self.assertEqual(out["rows"][0]["sev"], "Emergency")
        self.assertEqual(out["rows"][0]["st"], "critical")

    def test_gate1_o_site_filter_overview_preview_and_disappeared_site_reset(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        naa_a = ops_match.serial_to_naa("SERSITEA1111")
        naa_b = ops_match.serial_to_naa("SERSITEB2222")
        view = {
            "sources": {
                "vc:vc01.corp.example.mil": {
                    "kind": "vcenter", "name": "vc01.corp.example.mil", "state": "ok", "at": NOW - 5,
                    "snap": {
                        "site": "SITEA", "clusters": [{"name": "cl_sitea", "ha": True}, {"name": "cl_siteb", "ha": True}],
                        "hosts": [
                            {"name": "esx01-sitea.corp.example.mil", "cluster": "cl_sitea", "state": "connected", "maint": False, "datastores": ["ds_sitea_ok"]},
                            {"name": "esx01-siteb.corp.example.mil", "cluster": "cl_siteb", "state": "notResponding", "maint": False, "datastores": ["ds_siteb_hot"]},
                        ],
                        "datastores": [
                            {"name": "ds_sitea_ok", "type": "VMFS", "capacity": 10 * TB, "free": 2 * TB, "accessible": True, "hosts": ["esx01-sitea.corp.example.mil"], "vm_names": ["vm_sitea_1"], "vmfs_extents": [naa_a]},
                            {"name": "ds_siteb_hot", "type": "VMFS", "capacity": 10 * TB, "free": int(0.2 * TB), "accessible": True, "hosts": ["esx01-siteb.corp.example.mil"], "vm_names": ["vm_siteb_1", "vm_siteb_2"], "vmfs_extents": [naa_b]},
                            # gate-2 o: no site code and the vCenter carries none either -> labelled "VI", hotter than every site datastore
                            {"name": "sharedds01", "type": "NFS", "capacity": 10 * TB, "free": int(0.1 * TB), "accessible": True, "hosts": ["esx01-sitea.corp.example.mil"], "vm_names": ["vm_sitea_1"]},
                        ],
                        "vms": [
                            {"id": "vm-a1", "name": "vm_sitea_1", "host": "esx01-sitea.corp.example.mil", "power": "poweredOn", "conn": "connected"},
                            {"id": "vm-b1", "name": "vm_siteb_1", "host": "esx01-siteb.corp.example.mil", "power": "poweredOn", "conn": "connected"},
                            {"id": "vm-b2", "name": "vm_siteb_2", "host": "esx01-siteb.corp.example.mil", "power": "poweredOn", "conn": "connected"},
                        ],
                    },
                },
                "ontap:na-01": {
                    "kind": "ontap", "name": "na-01", "state": "ok", "at": NOW - 5,
                    "snap": {
                        "cluster": "na-01",
                        "aggrs": [{"name": "aggr_a", "node": "n1", "size": 10 * TB, "used": 5 * TB}],
                        "volumes": [
                            {"name": "vol_sitea", "svm": "svm_sitea", "aggr": "aggr_a", "size": 10 * TB, "used": 5 * TB},
                            {"name": "vol_siteb", "svm": "svm_siteb", "aggr": "aggr_a", "size": 10 * TB, "used": 5 * TB},
                        ],
                        "luns": [
                            {"name": "lun_a", "svm": "svm_sitea", "volume": "vol_sitea", "serial": "SERSITEA1111", "state": "online"},
                            {"name": "lun_b", "svm": "svm_siteb", "volume": "vol_siteb", "serial": "SERSITEB2222", "state": "online"},
                        ],
                        "interfaces": [],
                    },
                },
            },
            "history": {}, "cap_history": {},
        }
        # Centers follow the owner, even when child names have unrelated prefixes.
        source = view["sources"].pop("vc:vc01.corp.example.mil")
        for idx, code in enumerate(("SITEA", "SITEB", "unassigned")):
            snap = dict(source["snap"], hosts=source["snap"]["hosts"][idx:idx+1],
                        datastores=[source["snap"]["datastores"][idx]])
            view["sources"]["vc:" + code] = dict(source, name=code + "-vc", snap=snap)
        view_box = [view]
        base = self._start_chrome_server([RUNNER_CN], view_box, [None], [None], self.tmp)
        cdp = rf.CdpClient(browser, width=1280, height=900)
        self.addCleanup(cdp.close)
        cdp.go(base + "/portal/ops?freeze=1#overview")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('#vi-netapp .gl-center').length >= 3", timeout=15))
        pane = "document.querySelector('[data-pane=\"vmware\"]').textContent"
        causes = "Array.from(document.querySelectorAll('#vi-netapp .gl-cause')).map(function(x){ return x.textContent; }).join(' ')"
        gauge = "document.querySelector('[data-gauge=\"ds\"]').textContent"
        for word in ("ds_sitea_ok", "ds_siteb_hot", "sharedds01"):
            self.assertIn(word, cdp.js(pane))

        # Select SITEA -> VMware rows, causes and the datastore gauge show ONLY ds_sitea_ok, NOT SITEB's ds_siteb_hot!
        cdp.js(pick_center("SITEA"))
        self.assertTrue(cdp.wait_js("%s.includes('ds_sitea_ok')" % gauge, timeout=5))
        self.assertIn("SITEA", cdp.js(FILTER_JS))
        self.assertIn("ds_sitea_ok", cdp.js(pane))
        for where in (pane, causes, gauge):
            self.assertNotIn("ds_siteb_hot", cdp.js(where))
            # gate-2 o: the hotter "VI"-labelled (unassigned) datastore is NOT admitted to SITEA's rows, causes or gauge
            self.assertNotIn("sharedds01", cdp.js(where))
        cdp.js(pick_center("All centers"))
        self.assertTrue(cdp.wait_js("%s.includes('sharedds01')" % gauge, timeout=5))
        cdp.js(pick_center("SITEA"))
        self.assertTrue(cdp.wait_js("!%s.includes('sharedds01')" % gauge, timeout=5))

        # A disappearing center resets the filter even with unassigned inventory.
        del view["sources"]["vc:SITEA"]
        cdp.js(REFRESH_JS)
        self.assertTrue(cdp.wait_js("!!document.getElementById('vn-site-reset-note')", timeout=10))
        self.assertIn("SITEA", cdp.js("document.getElementById('vn-site-reset-note').innerText"))
        self.assertIn("esx01-siteb", cdp.js("document.getElementById('vi-netapp').innerText"))

    def test_gate1_p_sa_portal_47_warns_when_reader_groups_differ(self):
        # 1. /healthz local probe reports configured_groups from cfg.ad_groups.want
        act_path = os.path.join(self.tmp, "actions.json")
        with open(act_path, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
        cfg = sp.Config({
            "PORTAL_DATA": self.tmp, "PORTAL_REPORTS": self.tmp, "PORTAL_ACTIONS": act_path,
            "PORTAL_AAP_URL": "http://127.0.0.1:9", "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_PATH": "/portal/", "PORTAL_ADMINS": json.dumps([ADMIN_CN]),
        })
        portal = sp.Portal(cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
        now_t = time.time()
        cfg.ad_groups = SimpleNamespace(
            last={"ok": True, "at": now_t - 5, "groups": {"readers": [{"setting": "SG_View", "found": True}]}},
            seconds=300,
            want={"readers": ["SG_View"], "requesters": ["SG_Run"]},
        )
        h_cls = sp.make_handler(cfg, portal, STATIC)
        buf = io.BytesIO()
        h = h_cls.__new__(h_cls)
        h.path, h.command, h.request_version = "/healthz", "GET", "HTTP/1.1"
        h.requestline = "GET /healthz HTTP/1.1"
        h.log_message = lambda *a: None
        h.headers = {"Host": "127.0.0.1"}
        h.client_address = ("127.0.0.1", 50000)
        h.rfile, h.wfile = io.BytesIO(b""), buf
        h.do_GET()
        _, _, rbody = buf.getvalue().partition(b"\r\n\r\n")
        ad_h = json.loads(rbody.decode("utf-8"))["ad_groups"]
        self.assertEqual(ad_h["configured_groups"], ["SG_Run", "SG_View"])

        # 2. check_after.yml SA-PORTAL-47 compares reader groups against configured deployment groups -> differ => WARN
        with open(os.path.join(REPO, "roles/site_portal_stack/tasks/check_after.yml"), encoding="utf-8") as fh:
            facts = yaml.safe_load(fh)[-1]["block"][-1]["ansible.builtin.set_fact"]
        env = NativeEnvironment(undefined=StrictUndefined)
        env.filters["bool"] = bool
        tpl_checks = env.from_string(facts["_portal_after_checks"])
        tpl_ad_sum = env.from_string(facts["_portal_after_summary"]["ad"])

        # Reader only knows SG_View while deploy configured SG_View + SG_Run -> WARN!
        rows_diff = tpl_checks.render(
            _portal_after_healthz={"rc": 0}, _portal_after_proxy={"checks": []},
            _portal_after_aap={"pick": {"on": False}}, portal_check_jinja=False,
            _portal_after_ad={"ok": True, "fresh": True, "age": 10, "ttl": 420, "configured_groups": ["SG_View"], "missing_groups": []},
            _portal_all_ad_groups=["SG_View", "SG_Run"],
        )
        c47 = {r["code"]: r for r in rows_diff}["SA-PORTAL-47"]
        self.assertEqual(c47["status"], "warn")
        self.assertIn("SG_Run", c47["cause"])
        self.assertTrue(tpl_ad_sum.render(
            _portal_after_ad={"ok": True, "fresh": True, "age": 10, "ttl": 420, "configured_groups": ["SG_View"], "missing_groups": []},
            _portal_all_ad_groups=["SG_View", "SG_Run"],
        ).strip().startswith("WARN"))

        # Matching groups -> PASS!
        rows_ok = tpl_checks.render(
            _portal_after_healthz={"rc": 0}, _portal_after_proxy={"checks": []},
            _portal_after_aap={"pick": {"on": False}}, portal_check_jinja=False,
            _portal_after_ad={"ok": True, "fresh": True, "age": 10, "ttl": 420, "configured_groups": ["SG_Run", "SG_View"], "missing_groups": []},
            _portal_all_ad_groups=["SG_View", "SG_Run"],
        )
        self.assertEqual({r["code"]: r for r in rows_ok}["SA-PORTAL-47"]["status"], "pass")

    def test_gate1_q_ontap_live_db_create_false_old_not_null_fails_early_with_code_and_alter(self):
        sent = []

        class Cur(object):
            def __init__(self):
                self.rows = []

            def execute(self, sql, args=()):
                sent.append((sql, args))
                if "information_schema.tables" in sql:
                    self.rows = [(t,) for t in ldb.TABLES]
                elif "information_schema.columns" in sql:
                    table = args[0]
                    cols = ldb.columns([c for c in ldb.CREATE if (" %s (" % table) in c][0])[1]
                    # Simulate pre-1.157.0 schema where used_b / full_used_b are still NOT NULL ("NO")
                    self.rows = [(n, "NO" if n in ("used_b", "full_used_b") else "YES") for n, _d in cols]
                elif "FROM schema_version" in sql:
                    self.rows = [(1,)]
                else:
                    self.rows = []

            def fetchall(self):
                return self.rows

        class Conn(object):
            def cursor(self):
                return Cur()

            def commit(self):
                pass

        with self.assertRaises(RuntimeError) as ctx:
            ldb.schema(Conn(), False)
        msg = str(ctx.exception)
        self.assertIn("SA-ONTAPDB-01", msg)
        self.assertIn("ALTER TABLE ontap_live_volume MODIFY COLUMN used_b BIGINT NULL;", msg)
        self.assertIn("ALTER TABLE ontap_live_volume MODIFY COLUMN full_used_b BIGINT NULL;", msg)
        self.assertIn("ALTER TABLE ontap_live_aggr MODIFY COLUMN used_b BIGINT NULL;", msg)
        # Never wrote or altered anything when create=False
        self.assertFalse(any(q.startswith(("INSERT", "ALTER")) for q, _ in sent))
        # One-line doc anchor present in docs/REPORT_DATABASE.md
        with open(os.path.join(REPO, "docs", "REPORT_DATABASE.md"), encoding="utf-8") as fh:
            doc_txt = fh.read()
        self.assertIn("### SA-ONTAPDB-01", doc_txt)
        self.assertIn("ALTER TABLE ontap_live_volume MODIFY COLUMN used_b BIGINT NULL;", doc_txt)



class Gate2CutTests(unittest.TestCase):
    """1.157.0 gate-2/gate-3 cuts: one regression per finding (d, h, j, k, m, o, p, 5, 6, 7) + the new P1s; no ack, no snooze."""

    _start_chrome_server = Gate1SafetyRulesTests.__dict__["_start_chrome_server"]

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gate2-1570-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    @staticmethod
    def _ontap_view(aggr_used_tb=99, state="ok", at=None, extra=None):
        snap = {"cluster": "na-sitea-01", "aggrs": [{"name": "aggr1", "node": "n1", "size": 100 * TB, "used": aggr_used_tb * TB, "is_root": False}]}
        snap.update(extra or {})
        return {
            "sources": {"ontap:na-sitea-01": {"kind": "ontap", "name": "na-sitea-01", "state": state, "at": NOW - 5 if at is None else at,
                                              "why": "" if state == "ok" else "connection refused", "fail_since": None if state == "ok" else NOW - 60,
                                              "snap": snap}},
            "history": {}, "cap_history": {},
        }

    def test_gate2_d_lun_key_is_the_full_path_two_same_named_luns_two_p1(self):
        view = self._ontap_view(40, extra={
            "volumes": [{"name": "vol1", "svm": "svm1", "aggr": "aggr1", "size": 10 * TB, "used": 4 * TB}],
            "luns": [
                {"name": "lun1", "path": "/vol/vol1/qtree_a/lun1", "svm": "svm1", "volume": "vol1", "state": "offline"},
                {"name": "lun1", "path": "/vol/vol1/qtree_b/lun1", "svm": "svm1", "volume": "vol1", "state": "offline"},
            ],
        })
        doc = ops_model.build_ops_model(view, now=NOW)
        luns = [a for a in doc["alerts"]["p1"] if a["condition"] == "lun_state"]
        self.assertEqual(len(luns), 2)
        self.assertNotEqual(luns[0]["key"], luns[1]["key"])
        self.assertTrue(all("qtree_" in a["desc"] for a in luns))
        vol = doc["netapp"]["volumes"][0]
        self.assertEqual(vol["lun_count"], 2)
        self.assertEqual(vol["sev"], "crit")

    def test_gate2_j_failed_ontap_poll_keeps_last_capacity_samples_stale_with_age(self):
        view = self._ontap_view(99, state="error", at=NOW - 300)
        doc = ops_model.build_ops_model(view, opts={"stale": 600}, now=NOW)
        conds = sorted(a["condition"] for a in doc["alerts"]["p1"])
        self.assertEqual(conds, ["aggr_capacity", "unreachable"])
        ag = doc["netapp"]["aggregates"][0]
        self.assertEqual(ag["sev"], "crit")
        self.assertTrue(ag["stale"])
        self.assertIn("stale, last read", ag["stale_label"])
        self.assertIn("ago)", ag["stale_label"])
        self.assertEqual(ag["pct"], 99.0)
        feed = next(f for f in doc["feeds"] if f["kind"] == "ontap")
        self.assertEqual((feed["state"], feed["fresh"]), ("error", "stale"))
        # A failed poll that never had a snapshot: only the unreachable P1
        v0 = self._ontap_view(99, state="error", at=None)
        v0["sources"]["ontap:na-sitea-01"]["snap"] = None
        v0["sources"]["ontap:na-sitea-01"]["at"] = None
        self.assertEqual([a["condition"] for a in ops_model.build_ops_model(v0, now=NOW)["alerts"]["p1"]], ["unreachable"])

    def _check_rows_and_alerts_agree(self, doc):
        """ONE list: every crit/warn NetApp row has its P1/P2 alert and the tiles count confirmed chains."""
        alerts = doc["alerts"]["items"]
        by_cond = {}
        for a in alerts:
            by_cond.setdefault(a["condition"], []).append(a)
        for row, cond in [(r, "aggr_capacity") for r in doc["netapp"]["aggregates"]] + [(r, "vol_health") for r in doc["netapp"]["volumes"]] + [(r, "node_health") for r in doc["netapp"]["nodes"]]:
            if row["sev"] in ("crit", "warn"):
                want = "P1" if row["sev"] == "crit" else "P2"
                pool = list(by_cond.get(cond, ()))
                if cond == "vol_health" and row.get("snap_sev") in ("crit", "warn"):
                    # 1.204.0: a volume's snapshot finding is its own alert (vol_snapshot); the row shows the worse of the two
                    snap = [a for a in by_cond.get("vol_snapshot", ()) if row["name"] in a["title"]
                            and a["pri"] == ("P1" if row["snap_sev"] == "crit" else "P2")]
                    self.assertTrue(snap, ("vol_snapshot", row["name"], row["snap_sev"]))
                    pool += snap
                    # anything else wrong with the volume still has the volume's own alert
                    if [r for r in row["reason"].split(" \u00b7 ") if not r.startswith(("Snapshot ", "LUN "))]:
                        self.assertTrue([a for a in by_cond.get(cond, ()) if row["name"] in a["title"]], (cond, row["name"], row["reason"]))
                hits = [a for a in pool if (row.get("name") or row.get("node")) in a["title"] and a["pri"] == want]
                if cond == "vol_health" and row.get("alert_sev") not in ("crit", "warn"):
                    # red only because of an offline LUN: that LUN's own P1 is the alert, never a second one for the volume
                    hits = [a for a in by_cond.get("lun_state", ()) if row["name"] in a["title"]]
                self.assertTrue(hits, (cond, row.get("name") or row.get("node"), row["sev"]))
        critical = [a for a in alerts if a["pri"] == "P1"]
        self.assertEqual(doc["summary"]["p1_total"], len(critical))
        self.assertEqual(doc["summary"]["p1"], len({a["chain_id"] for a in critical if not a["not_read"]}))
        self.assertEqual(doc["tiles"]["split"][0]["color"], "t-red" if doc["summary"]["p1"] else ("t-amber" if doc["summary"]["p2"] else "t-teal"))

    def test_gate2_k_db_lun_readings_count_and_row_colour_tiles_alerts_agree(self):
        db_lun = {"c": "na-sitea-01", "svm": "svm1", "v": "vol_lun", "lun": "lun_hot", "site": "SITEA",
                  "vol_size": 10 * TB, "vol_used": 2 * TB, "size": 5 * TB, "used": int(4.95 * TB), "pct": 99.0, "st": "critical"}
        nal = {"run": {"as_of": "2026-11-30 11:55 UTC", "read_at": "2026-11-30T11:55:00Z", "job": 1, "old": False, "opts": {}},
               "aggrs": [], "volumes": [db_lun], "parts": {}}
        # 1 (new P1 #1): live volume inventory present, live LUN inventory NOT read, DB LUN 99% -> P1, row critical
        view = self._ontap_view(40, extra={"volumes": [{"name": "vol_lun", "svm": "svm1", "aggr": "aggr1", "size": 10 * TB, "used": 2 * TB}], "luns": None})
        doc1 = ops_model.build_ops_model(view, nal_shown=nal, now=NOW)
        vol1 = next(v for v in doc1["netapp"]["volumes"] if v["name"] == "vol_lun")
        self.assertEqual(vol1["lun_sev"], "crit")
        self.assertEqual(vol1["sev"], "crit")
        self.assertTrue(any(a["condition"] == "vol_health" and "vol_lun" in a["title"] for a in doc1["alerts"]["p1"]), doc1["alerts"]["p1"])
        self.assertEqual(doc1["summary"]["p1"], 1)
        self._check_rows_and_alerts_agree(doc1)
        stale = dict(nal, run=dict(nal["run"], old=True))
        mixed = ops_model.build_ops_model(view, nal_shown=stale, now=NOW)
        self.assertEqual((mixed["summary"]["p1"], mixed["summary"]["not_read"]), (0, 1))
        self.assertTrue(mixed["alerts"]["p1"][0]["not_read"])
        # 2 (k): DB-only - a 99% LUN in a 20% volume: NetApp row critical AND Overview has the P1
        doc2 = ops_model.build_ops_model({}, nal_shown=nal, now=NOW)
        vol2 = doc2["netapp"]["volumes"][0]
        self.assertEqual(vol2["sev"], "crit")
        self.assertEqual(vol2["pct"], 20.0)
        self.assertEqual(doc2["summary"]["p1"], 1)
        self.assertEqual(doc2["alerts"]["p1"][0]["condition"], "vol_health")
        self.assertIn("lun", doc2["alerts"]["p1"][0]["desc"].lower())
        self.assertEqual(doc2["tiles"]["split"][0]["color"], "t-red")
        self._check_rows_and_alerts_agree(doc2)
        # 3: the rich fixture keeps the invariant too
        view_r, _fleet, nal_r = make_rich_fixture()
        self._check_rows_and_alerts_agree(ops_model.build_ops_model(view_r, nal_shown=nal_r, now=NOW))

    def test_gate2_m_live_collector_carries_the_datacenter(self):
        types = [t for t, _p in wall_live.SPECS]
        self.assertIn("Datacenter", types)
        self.assertEqual(types[-1], "VirtualMachine")       # the fleet spec swaps the last entry
        self.assertEqual(wall_live.DC_PATHS, ("name", "datastore"))
        objs = [
            ("Datacenter", "dc-1", {"name": "DC1", "datastore": [("Datastore", "ds-1")]}),
            ("Datacenter", "dc-2", {"name": "DC2", "datastore": [("Datastore", "ds-2")]}),
            ("Datastore", "ds-1", {"name": "ds_shared", "summary.capacity": "100", "summary.freeSpace": "50", "summary.accessible": "true", "summary.type": "VMFS"}),
            ("Datastore", "ds-2", {"name": "ds_shared", "summary.capacity": "100", "summary.freeSpace": "10", "summary.accessible": "true", "summary.type": "VMFS"}),
            ("Datastore", "ds-3", {"name": "ds_orphan", "summary.capacity": "100", "summary.freeSpace": "10", "summary.accessible": "true", "summary.type": "NFS"}),
        ]
        snap = wall_live.shape(objs)
        dcs = sorted((d["name"], d["datacenter"]) for d in snap["datastores"])
        self.assertEqual(dcs, [("ds_orphan", ""), ("ds_shared", "DC1"), ("ds_shared", "DC2")])
        # the host carries the datacenter of its datastores (same map)
        objs.append(("HostSystem", "host-2", {"name": "esx-dc2.corp.example.mil", "datastore": [("Datastore", "ds-2")], "runtime.connectionState": "connected"}))
        snap_h = wall_live.shape(objs)
        self.assertEqual([(h["name"], h["datacenter"]) for h in snap_h["hosts"]], [("esx-dc2.corp.example.mil", "DC2")])
        # ops_match keys on (vc, datacenter, name): both same-named datastores keep their own backing
        res, _ = ops_match.match_all(
            [dict(d, vc="vc01") for d in snap["datastores"] if d["name"] == "ds_shared"], [], [], [])
        self.assertIn(("vc01", "DC1", "ds_shared"), res)
        self.assertIn(("vc01", "DC2", "ds_shared"), res)

    def test_gate2_p_last_group_removed_but_reader_still_grants_is_warn(self):
        with open(os.path.join(REPO, "roles/site_portal_stack/tasks/check_after.yml"), encoding="utf-8") as fh:
            facts = yaml.safe_load(fh)[-1]["block"][-1]["ansible.builtin.set_fact"]
        env = NativeEnvironment(undefined=StrictUndefined)
        env.filters["bool"] = bool
        tpl = env.from_string(facts["_portal_after_checks"])
        base = dict(_portal_after_healthz={"rc": 0}, _portal_after_proxy={"checks": []}, _portal_after_aap={"pick": {"on": False}}, portal_check_jinja=False, _portal_all_ad_groups=[])
        # No groups configured any more, but the running reader still reports a Run group -> WARN naming it
        rows = tpl.render(_portal_after_ad={"ok": True, "fresh": True, "age": 10, "ttl": 420, "configured_groups": ["SG_Run"], "missing_groups": []}, **base)
        c47 = {r["code"]: r for r in rows}["SA-PORTAL-47"]
        self.assertEqual(c47["status"], "warn")
        self.assertIn("SG_Run", c47["cause"])
        self.assertIn("deploy", c47["fix"])
        # Reader reports groups as a mapping of rows -> WARN too
        rows2 = tpl.render(_portal_after_ad={"ok": True, "groups": {"requesters": [{"setting": "SG_Run", "found": True}]}}, **base)
        self.assertEqual({r["code"]: r for r in rows2}["SA-PORTAL-47"]["status"], "warn")
        # Nothing configured and the reader has nothing either -> SKIP
        rows3 = tpl.render(_portal_after_ad={"ok": True, "fresh": True, "age": 10, "ttl": 420, "configured_groups": [], "missing_groups": []}, **base)
        self.assertEqual({r["code"]: r for r in rows3}["SA-PORTAL-47"]["status"], "skip")
        rows4 = tpl.render(_portal_after_ad={}, **base)
        self.assertEqual({r["code"]: r for r in rows4}["SA-PORTAL-47"]["status"], "skip")

    def test_gate2_expected_alarms_are_info_never_p1_p2_never_a_tile_colour(self):
        pat = "When ESXi Certificate Mode is set to custom*"
        view = {
            "sources": {
                "vc:vc01.sitea.corp.example.mil": {
                    "kind": "vcenter", "name": "vc01.sitea.corp.example.mil", "state": "ok", "at": NOW - 5,
                    "snap": {
                        "site": "SITEA", "clusters": [{"name": "cl01", "ha": True}],
                        "vc_alarms": [{"name": "When ESXi Certificate Mode is set to custom (vc)", "color": "red"}, {"name": "Datastore usage on disk", "color": "yellow"}],
                        "hosts": [{"name": "esx01.sitea.corp.example.mil", "cluster": "cl01", "state": "connected", "maint": False,
                                   "triggered": [["When ESXi Certificate Mode is set to custom", "red"], ["Host memory usage", "yellow"]]}],
                        "datastores": [], "vms": [],
                    },
                },
            },
            "history": {}, "cap_history": {},
        }
        doc = ops_model.build_ops_model(view, opts={"alarm_info": [pat]}, now=NOW)
        titles = [a["title"] for a in doc["alerts"]["p1"] + doc["alerts"]["p2"]]
        self.assertFalse(any("Certificate Mode" in t for t in titles), titles)
        self.assertTrue(any("Datastore usage" in t for t in titles))
        self.assertTrue(any("memory usage" in t for t in titles))
        self.assertEqual(doc["summary"]["p1"], 0)
        self.assertNotEqual(doc["tiles"]["split"][0]["color"], "t-red")
        vc_al = {a["name"]: a for a in doc["vcenters"][0]["alarms"]}
        self.assertEqual(vc_al["When ESXi Certificate Mode is set to custom (vc)"]["sev"], "info")
        self.assertTrue(vc_al["When ESXi Certificate Mode is set to custom (vc)"]["expected"])
        ha = {a["alarm"]: a for a in doc["vmware"]["host_alarms"]}
        self.assertEqual((ha["When ESXi Certificate Mode is set to custom"]["sev"], ha["When ESXi Certificate Mode is set to custom"]["expected"]), ("info", True))
        self.assertEqual(ha["Host memory usage"]["sev"], "warn")
        host = doc["vmware"]["clusters"][0]["hosts"][0] if doc["vmware"]["clusters"] and doc["vmware"]["clusters"][0].get("hosts") else None
        if host is not None:
            self.assertEqual(host["state"], "warn")        # the real yellow alarm, not the expected red one
        # Without the pattern the same alarm is a P1 (the setting decides)
        doc0 = ops_model.build_ops_model(view, now=NOW)
        self.assertTrue(any("Certificate Mode" in a["title"] for a in doc0["alerts"]["p1"]))
        # The portal reads the list from PORTAL_WALL_OPTS (alarm_info), the same place the wall model reads it
        cfg = sp.Config({"PORTAL_DATA": self.tmp, "PORTAL_REPORTS": self.tmp, "PORTAL_AAP_URL": "http://127.0.0.1:9", "PORTAL_AAP_TOKEN": "tok",
                         "PORTAL_PATH": "/portal/", "PORTAL_WALL_OPTS": json.dumps({"alarm_info": [pat]})})
        self.assertEqual(cfg.wall_opts["alarm_info"], [pat])
        self.assertEqual(sp.Config({"PORTAL_DATA": self.tmp, "PORTAL_REPORTS": self.tmp, "PORTAL_AAP_URL": "http://127.0.0.1:9", "PORTAL_AAP_TOKEN": "tok",
                                    "PORTAL_PATH": "/portal/"}).wall_opts["alarm_info"], [])

    def test_gate3_no_snooze_no_old_alert_state_anywhere(self):
        # 1.204.0 brought Acknowledge (on the shared hide list, tests/test_ops_attn_1204.py); the old alert state stays gone
        code = ("roles/site_portal_stack/files/static/vi-netapp.js", "roles/site_portal_stack/files/static/vi-netapp.css",
                "roles/site_portal_stack/files/site_portal.py", "roles/site_portal_stack/files/ops_model.py",
                "roles/site_portal_stack/files/ops_glance.py",
                "roles/site_portal_stack/defaults/main.yml", "roles/site_portal_stack/tasks/main.yml",
                "tests/test_no_side_scroll.py")
        allowed = ("read-only alerts", "no ack/snooze", "no snooze", "alerts read-only: no ack/snooze api", "read-only alert list")
        for rel in code:
            with open(os.path.join(REPO, rel), encoding="utf-8") as fh:
                txt = fh.read().lower()
            for ok_phrase in allowed:
                txt = txt.replace(ok_phrase, "")
            for bad in ("snooze", "api/ops/alerts", "ops-alert-state", "ops-alert-audit", "alert-ack", "alert-undo",
                        "alert_max_snooze", "alert_rate_per_minute", "can_act_ops_alerts", "triage-strip", "vn-alert-drawer", "vn-alert-modal"):
                self.assertNotIn(bad, txt, (rel, bad))
        with open(os.path.join(REPO, "tests/site_portal/run_portal_test.sh"), encoding="utf-8") as fh:
            e2e = fh.read()
        self.assertIn("no /api/ops/alerts route", e2e)
        for bad in ('"action":"undo"', "al_csrf", "al_run", "first_seen"):
            self.assertNotIn(bad, e2e, bad)
        for rel in ("docs/SITE_PORTAL.md", "CHANGELOG.md"):
            with open(os.path.join(REPO, rel), encoding="utf-8") as fh:
                txt = fh.read().lower()
            if rel == "CHANGELOG.md":
                txt = txt.split("## 1.156.1")[0]
            self.assertNotIn("portal_ops_alert_", txt, rel)
            self.assertNotIn("/api/ops/alerts", txt, rel)
        with open(os.path.join(REPO, "docs/SITE_PORTAL.md"), encoding="utf-8") as fh:
            doc_txt = fh.read().lower()
        self.assertNotIn("acknowledge comes in a later release", doc_txt)
        self.assertNotIn("no acknowledge", doc_txt)
        self.assertIn("there is no snooze", doc_txt)
        for gone_attr in ("OpsAlertStore", "OpsAlertAuditLog", "AlertRateLimiter", "ALERT_ACTIONS", "ALERT_STATE_UNREADABLE_BANNER"):
            self.assertFalse(hasattr(ops_model, gone_attr), gone_attr)
        self.assertFalse(hasattr(sp.Portal, "can_act_ops_alerts"))
        # an old state file is never read: no banner, no error, nothing hidden
        with open(os.path.join(self.tmp, "ops-alert-state.json"), "w", encoding="utf-8") as fh:
            fh.write("{corrupt")
        doc = ops_model.build_ops_model(self._ontap_view(99), now=NOW)
        self.assertEqual(doc["summary"]["p1"], 1)
        self.assertNotIn("state_unreadable", doc["alerts"])
        self.assertNotIn("handled", doc["alerts"]["p1"][0])

    def test_gate3_d_db_lun_fallback_keys_by_the_full_path(self):
        run = {"as_of": "2026-11-30 11:55 UTC", "read_at": "2026-11-30T11:55:00Z", "job": 1, "old": False, "opts": {}}
        q1 = {"c": "na-sitea-01", "svm": "svm1", "v": "vol1", "lun": "/vol/vol1/q1/lun", "site": "SITEA",
              "vol_size": 10 * TB, "vol_used": 2 * TB, "size": 5 * TB, "used": int(4.95 * TB), "pct": 99.0, "st": "critical"}
        q2 = dict(q1, lun="/vol/vol1/q2/lun", used=1 * TB, pct=20.0, st="ok")
        nal = {"run": run, "aggrs": [], "volumes": [q1, q2], "parts": {}}
        # DB-only: q1/lun 99% and q2/lun 20% are TWO LUNs of one volume (one row critical because of q1)
        doc = ops_model.build_ops_model({}, nal_shown=nal, now=NOW)
        vol = doc["netapp"]["volumes"][0]
        self.assertEqual(vol["lun_count"], 2)
        self.assertEqual(sorted(x["name"] for x in vol["lun_states"]), ["q1/lun", "q2/lun"])
        self.assertEqual(vol["sev"], "crit")
        self.assertEqual(doc["summary"]["p1"], 1)
        # Live inventory + DB: the same full path is one LUN, a different qtree is another
        view = self._ontap_view(40, extra={
            "volumes": [{"name": "vol1", "svm": "svm1", "aggr": "aggr1", "size": 10 * TB, "used": 2 * TB}],
            "luns": [{"name": "lun", "path": "/vol/vol1/q1/lun", "svm": "svm1", "volume": "vol1", "state": "online"}],
        })
        doc2 = ops_model.build_ops_model(view, nal_shown=nal, now=NOW)
        vol2 = next(v for v in doc2["netapp"]["volumes"] if v["name"] == "vol1")
        self.assertEqual(sorted(x["name"] for x in vol2["lun_states"]), ["q1/lun", "q2/lun"])
        self.assertEqual(next(x for x in vol2["lun_states"] if x["name"].endswith("q1/lun"))["state"], "online")   # the live reading, not the DB one
        # The Expand lookup keys the DB row by the same full path
        by_vol, by_lun, _ag, _mx = ops_match._build_nal_indexes(nal)
        self.assertIn(("na-sitea-01", "svm1", "vol1", "q1/lun"), by_lun)
        self.assertIn(("na-sitea-01", "svm1", "vol1", "q2/lun"), by_lun)
        self.assertEqual(ops_model.lun_rel("/vol/vol1/q1/lun", "vol1"), "q1/lun")
        self.assertEqual(ops_model.lun_rel("/vol/vol1/lun", "vol1"), "lun")
        self.assertEqual(ops_model.lun_rel("lun", "vol1"), "lun")

    def test_gate5_outage_shows_retained_live_values_only_db_fills_unseen_objects(self):
        read_at = datetime.datetime.fromtimestamp(NOW - 100, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        run = {"as_of": "2026-11-30 11:55 UTC", "read_at": read_at, "job": 1, "old": False, "opts": {}}

        def db(aggr_pct, extra_vols=(), aggr_name="aggr1"):
            return {"run": run, "aggrs": [{"c": "na-sitea-01", "a": aggr_name, "node": "n1", "site": "SITEA", "pct": aggr_pct, "size": 100 * TB, "free": 1 * TB, "st": "critical" if (aggr_pct or 0) >= 97 else "ok"}],
                    "volumes": list(extra_vols), "parts": {}}
        # retained 99% stays a P1 (its own threshold, its read time) beside the outage P1; a DB 50% row never lowers it
        doc = ops_model.build_ops_model(self._ontap_view(99, state="error", at=NOW - 300), nal_shown=db(50.0), opts={"stale": 600}, now=NOW)
        ag = doc["netapp"]["aggregates"][0]
        self.assertEqual((ag["pct"], ag["sev"], len(doc["netapp"]["aggregates"])), (99.0, "crit", 1))
        self.assertIn("stale, last read", ag["stale_label"])
        self.assertEqual(sorted(a["condition"] for a in doc["alerts"]["p1"]), ["aggr_capacity", "unreachable"])
        # a DB row never changes a live-seen object: retained 20% + DB 99% stays 20% (the live sample, stale), no capacity P1
        doc2 = ops_model.build_ops_model(self._ontap_view(20, state="error", at=NOW - 300), nal_shown=db(99.0), opts={"stale": 600}, now=NOW)
        ag2 = doc2["netapp"]["aggregates"][0]
        self.assertEqual((ag2["pct"], ag2["sev"], len(doc2["netapp"]["aggregates"])), (20.0, "unknown", 1))
        self.assertEqual([a["condition"] for a in doc2["alerts"]["p1"]], ["unreachable"])
        # a DB-only object (live never saw it) still raises its P1 during the outage
        doc3 = ops_model.build_ops_model(self._ontap_view(20, state="error", at=NOW - 300), nal_shown=db(99.0, aggr_name="aggr_db_only"), opts={"stale": 600}, now=NOW)
        self.assertEqual(sorted((a["name"], a["sev"]) for a in doc3["netapp"]["aggregates"]), [("aggr1", "unknown"), ("aggr_db_only", "crit")])
        self.assertEqual(sorted(a["condition"] for a in doc3["alerts"]["p1"]), ["aggr_capacity", "unreachable"])
        self.assertIn("aggr_db_only", next(a["title"] for a in doc3["alerts"]["p1"] if a["condition"] == "aggr_capacity"))
        # volumes: retained offline stays P1; retained snapshot overflow stays P1; a DB 99% row never raises a retained 20%
        vol_live = {"name": "vol1", "svm": "svm1", "aggr": "aggr1", "size": 10 * TB, "used": 2 * TB}
        db_vol99 = {"c": "na-sitea-01", "svm": "svm1", "v": "vol1", "site": "SITEA", "aggr": "aggr1", "size": 10 * TB, "used": int(9.9 * TB), "free": int(0.1 * TB), "pct": 99.0, "st": "critical"}
        for live_v, want_sev, want_p1 in (
            (dict(vol_live, state="offline"), "crit", ["unreachable", "vol_health"]),
            (dict(vol_live, snap_reserve=1 * GB, snap_used=2 * GB), "crit", ["unreachable", "vol_snapshot"]),
            (vol_live, "unknown", ["unreachable"]),
        ):
            view_v = self._ontap_view(20, state="error", at=NOW - 300, extra={"volumes": [live_v]})
            doc_v = ops_model.build_ops_model(view_v, nal_shown=db(50.0, extra_vols=[db_vol99]), opts={"stale": 600}, now=NOW)
            vols = [v for v in doc_v["netapp"]["volumes"] if v["name"] == "vol1"]
            self.assertEqual(len(vols), 1)
            self.assertEqual((vols[0]["pct"], vols[0]["sev"]), (20.0, want_sev))
            self.assertIn("stale, last read", vols[0]["stale_label"])
            self.assertEqual(sorted(a["condition"] for a in doc_v["alerts"]["p1"]), want_p1)
        # LUNs: a LUN live has seen keeps its live reading during the outage (a DB "offline" row for it adds nothing); unseen DB LUNs count
        nal_l = {"run": run, "aggrs": [], "parts": {}, "volumes": [
            {"c": "na-sitea-01", "svm": "svm1", "v": "vol1", "lun": "/vol/vol1/lun1", "site": "SITEA", "vol_size": 10 * TB, "vol_used": 2 * TB, "size": 5 * TB, "used": 1 * TB, "pct": 20.0, "st": "ok", "state": "offline"},
            {"c": "na-sitea-01", "svm": "svm1", "v": "vol1", "lun": "/vol/vol1/lun_db", "site": "SITEA", "vol_size": 10 * TB, "vol_used": 2 * TB, "size": 5 * TB, "used": 1 * TB, "pct": 20.0, "st": "ok", "state": "offline"}]}
        view_l = self._ontap_view(20, state="error", at=NOW - 300, extra={"volumes": [vol_live], "luns": [{"name": "lun1", "path": "/vol/vol1/lun1", "svm": "svm1", "volume": "vol1", "state": "online"}]})
        doc_l = ops_model.build_ops_model(view_l, nal_shown=nal_l, opts={"stale": 600}, now=NOW)
        vol_l = next(v for v in doc_l["netapp"]["volumes"] if v["name"] == "vol1")
        self.assertEqual(sorted((x["name"], x["state"]) for x in vol_l["lun_states"]), [("lun1", "online"), ("lun_db", "offline")])
        lun_p1 = [a for a in doc_l["alerts"]["p1"] if a["condition"] == "lun_state"]
        self.assertEqual(len(lun_p1), 1)
        self.assertIn("lun_db", lun_p1[0]["desc"])

    def test_gate6_retained_online_lun_usage_is_judged_and_runway_is_live_only(self):
        read_at = datetime.datetime.fromtimestamp(NOW - 100, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        run = {"as_of": "2026-11-30 11:55 UTC", "read_at": read_at, "job": 1, "old": False, "opts": {}}
        # 1. failed poll, retained ONLINE LUN at 99% used in a 20% volume (DB critical too) -> capacity P1 from the retained live usage, stale-marked
        nal = {"run": run, "aggrs": [], "parts": {}, "volumes": [
            {"c": "na-sitea-01", "svm": "svm1", "v": "vol1", "lun": "/vol/vol1/lun1", "site": "SITEA", "vol_size": 10 * TB, "vol_used": 2 * TB,
             "size": 5 * TB, "used": int(4.95 * TB), "pct": 99.0, "st": "critical", "state": "online"}]}
        view = self._ontap_view(20, state="error", at=NOW - 300, extra={
            "volumes": [{"name": "vol1", "svm": "svm1", "aggr": "aggr1", "size": 10 * TB, "used": 2 * TB}],
            "luns": [{"name": "lun1", "path": "/vol/vol1/lun1", "svm": "svm1", "volume": "vol1", "state": "online", "size": 5 * TB, "used": int(4.95 * TB)}],
        })
        doc = ops_model.build_ops_model(view, nal_shown=nal, opts={"stale": 600}, now=NOW)
        vol = next(v for v in doc["netapp"]["volumes"] if v["name"] == "vol1")
        self.assertEqual([(x["name"], x["sev"]) for x in vol["lun_states"]], [("lun1", "crit")])
        self.assertIn("99%", vol["lun_state"])
        self.assertEqual((vol["pct"], vol["sev"], vol["alert_sev"]), (20.0, "crit", "crit"))
        self.assertIn("stale, last read", vol["stale_label"])
        self.assertEqual(sorted(a["condition"] for a in doc["alerts"]["p1"]), ["unreachable", "vol_health"])
        vol_alert = next(a for a in doc["alerts"]["p1"] if a["condition"] == "vol_health")
        self.assertIn("stale, last read", vol_alert["desc"])
        self.assertNotIn("20% (CRIT)", vol_alert["title"])
        # the same LUN at 20% used -> no capacity alert (state unknown while stale, usage fine)
        view["sources"]["ontap:na-sitea-01"]["snap"]["luns"][0]["used"] = 1 * TB
        doc_ok = ops_model.build_ops_model(view, nal_shown=nal, opts={"stale": 600}, now=NOW)
        self.assertEqual([a["condition"] for a in doc_ok["alerts"]["p1"]], ["unreachable"])

        # 2. failed poll, retained 100 GiB volume with used=None, live history growing 1 GiB/day, DB 30 GiB used with a 2-day estimate
        #    -> runway unknown, no runway P1 (never a DB estimate); only the outage P1
        view_r = self._ontap_view(20, state="error", at=NOW - 300, extra={
            "volumes": [{"name": "vol_r", "svm": "svm1", "aggr": "aggr1", "size": 100 * GB, "used": None}]})
        view_r["cap_history"] = {("vol", "ontap:na-sitea-01", "svm1", "vol_r"): [(NOW - 86400 * (6 - i), (20 + i) * GB, 100 * GB) for i in range(7)]}
        nal_r = {"run": run, "aggrs": [], "parts": {}, "volumes": [
            {"c": "na-sitea-01", "svm": "svm1", "v": "vol_r", "site": "SITEA", "aggr": "aggr1", "size": 100 * GB, "used": 30 * GB, "free": 70 * GB, "pct": 30.0,
             "st": "critical", "days": 2.0, "g": 35.0, "src": "volume used"}]}
        doc_r = ops_model.build_ops_model(view_r, nal_shown=nal_r, opts={"stale": 600}, now=NOW)
        vol_r = next(v for v in doc_r["netapp"]["volumes"] if v["name"] == "vol_r")
        self.assertIsNone(vol_r["pct"])
        self.assertIsNone(vol_r["days"])
        self.assertEqual(vol_r["days_sev"], "unknown")
        self.assertEqual(vol_r["sev"], "unknown")
        self.assertEqual([a["condition"] for a in doc_r["alerts"]["p1"]], ["unreachable"])
        self.assertEqual(doc_r["alerts"]["p2"], [])
        # with a retained used value the live history (1 GiB/day, 74 GiB free) gives a long runway - still no DB 2-day estimate
        view_r["sources"]["ontap:na-sitea-01"]["snap"]["volumes"][0]["used"] = 26 * GB
        vol_r2 = next(v for v in ops_model.build_ops_model(view_r, nal_shown=nal_r, opts={"stale": 600}, now=NOW)["netapp"]["volumes"] if v["name"] == "vol_r")
        self.assertTrue(vol_r2["days"] is None or vol_r2["days"] > 30, vol_r2["days"])
        self.assertNotIn(vol_r2["days_sev"], ("crit", "warn"))

    def test_gate5_lun_rel_standalone_module_imports_without_ops_model(self):
        import subprocess
        self.assertEqual(ops_model.lun_rel, ops_match.lun_rel)
        with open(os.path.join(REPO, "roles/site_portal_stack/tasks/main.yml"), encoding="utf-8") as fh:
            self.assertIn("{src: ontap_keys.py, dest: ontap_keys.py}", fh.read())
        iso = os.path.join(self.tmp, "iso")
        os.makedirs(iso)
        for name in ("netapp_live.py", "ontap_keys.py"):
            shutil.copy(os.path.join(FILES, name), iso)
        code = "import sys; sys.path[:] = [%r] + [p for p in sys.path if 'site_portal_stack' not in p]; import netapp_live, ontap_keys; " \
               "assert 'ops_model' not in sys.modules and 'ops_match' not in sys.modules; print(ontap_keys.lun_rel('/vol/v/q/l', 'v'))" % iso
        out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr[-600:])
        self.assertEqual(out.stdout.strip(), "q/l")

    def test_gate4_3_offline_lun_p1_without_the_optional_ops_match_module(self):
        view = self._ontap_view(40, extra={
            "volumes": [{"name": "vol1", "svm": "svm1", "aggr": "aggr1", "size": 10 * TB, "used": 2 * TB}],
            "luns": [{"name": "lun1", "path": "/vol/vol1/q1/lun1", "svm": "svm1", "volume": "vol1", "state": "offline"}],
        })
        with mock.patch.object(ops_model, "ops_match", None):
            doc = ops_model.build_ops_model(view, now=NOW)
        self.assertEqual([a["condition"] for a in doc["alerts"]["p1"]], ["lun_state"])
        self.assertIn("q1/lun1", doc["alerts"]["p1"][0]["desc"])
        self.assertEqual(ops_model.lun_rel("/vol/vol1/q1/lun1", "vol1"), "q1/lun1")
        self.assertIs(ops_model.lun_rel, ops_match.lun_rel)

    def test_gate4_2_offline_lun_in_a_healthy_volume_is_one_p1(self):
        # live: one offline LUN in a 20%-used volume -> ONE P1 (the LUN); the row is red and says offline, no "vol1 at 20% (CRIT)"
        view = self._ontap_view(40, extra={
            "volumes": [{"name": "vol1", "svm": "svm1", "aggr": "aggr1", "size": 10 * TB, "used": 2 * TB}],
            "luns": [{"name": "lun1", "path": "/vol/vol1/lun1", "svm": "svm1", "volume": "vol1", "state": "offline"}],
        })
        doc = ops_model.build_ops_model(view, now=NOW)
        self.assertEqual([a["condition"] for a in doc["alerts"]["p1"]], ["lun_state"])
        self.assertEqual(doc["summary"]["p1"], 1)
        vol = next(v for v in doc["netapp"]["volumes"] if v["name"] == "vol1")
        self.assertEqual((vol["sev"], vol["lun_state"], vol["alert_sev"]), ("crit", "offline", "ok"))
        self.assertFalse(any("20%" in a["title"] for a in doc["alerts"]["items"]))
        self._check_rows_and_alerts_agree(doc)
        # after recovery the volume at 99% is ONE active P1 (its own)
        view["sources"]["ontap:na-sitea-01"]["snap"]["luns"][0]["state"] = "online"
        view["sources"]["ontap:na-sitea-01"]["snap"]["volumes"][0]["used"] = int(9.9 * TB)
        doc2 = ops_model.build_ops_model(view, now=NOW + 60)
        self.assertEqual([a["condition"] for a in doc2["alerts"]["p1"]], ["vol_health"])
        # DB-only: an offline LUN row in a 20%-used volume -> one P1 as well
        nal = {"run": {"as_of": "x", "read_at": "2026-11-30T11:55:00Z", "job": 1, "old": False, "opts": {}}, "aggrs": [], "parts": {},
               "volumes": [{"c": "na-sitea-01", "svm": "svm1", "v": "vol1", "lun": "/vol/vol1/lun1", "site": "SITEA", "vol_size": 10 * TB, "vol_used": 2 * TB,
                            "size": 5 * TB, "used": 1 * TB, "pct": 20.0, "st": "ok", "state": "offline"}]}
        doc3 = ops_model.build_ops_model({}, nal_shown=nal, now=NOW)
        self.assertEqual([a["condition"] for a in doc3["alerts"]["p1"]], ["lun_state"])
        self.assertEqual(doc3["netapp"]["volumes"][0]["sev"], "crit")
        # a 99% DB LUN reading (capacity, not state) still raises the volume alert (k)
        nal_cap = {"run": nal["run"], "aggrs": [], "parts": {}, "volumes": [dict(nal["volumes"][0], used=int(4.95 * TB), pct=99.0, st="critical", state="online")]}
        self.assertEqual([a["condition"] for a in ops_model.build_ops_model({}, nal_shown=nal_cap, now=NOW)["alerts"]["p1"]], ["vol_health"])

    def test_gate4_p2_serial_matched_datastore_used_by_with_qtree_lun(self):
        naa = ops_match.serial_to_naa("SERQ1LUN0001")
        view = {"sources": {
            "vc:vc01.corp.example.mil": {"kind": "vcenter", "name": "vc01.corp.example.mil", "state": "ok", "at": NOW - 5,
                                         "snap": {"site": "SITEA", "clusters": [], "hosts": [], "vms": [],
                                                  "datastores": [{"name": "ds01", "datacenter": "DC1", "type": "VMFS", "capacity": 10 * TB, "free": 5 * TB, "accessible": True, "hosts": ["esx01"], "vmfs_extents": [naa]}]}},
            "ontap:na-01": {"kind": "ontap", "name": "na-01", "state": "ok", "at": NOW - 5,
                            "snap": {"cluster": "na-01", "volumes": [{"name": "vol1", "svm": "svm1", "aggr": "ag1", "size": 10 * TB, "used": 5 * TB}],
                                     "luns": [{"name": "lun1", "path": "/vol/vol1/q1/lun1", "svm": "svm1", "volume": "vol1", "serial": "SERQ1LUN0001", "state": "online"}], "interfaces": []}},
        }, "history": {}, "cap_history": {}}
        on_vols, on_luns, on_lifs, _pct, _st = ops_match.collect_ontap_from_view(view, now=NOW)
        ds = dict(view["sources"]["vc:vc01.corp.example.mil"]["snap"]["datastores"][0], vc="vc01.corp.example.mil")
        backing, vol_to_ds = ops_match.match_all([ds], on_vols, on_luns, on_lifs)
        self.assertEqual(backing[("vc01.corp.example.mil", "DC1", "ds01")]["lun"], "q1/lun1")
        self.assertIn(("na-01", "svm1", "vol1", "q1/lun1"), vol_to_ds)
        # the NetApp page's "Used by" for the DB row of that LUN (its lun is the same qtree/lun key)
        fake = SimpleNamespace(expand=lambda cn, run: {"on": False, "values": {}, "why": "", "fixed_run": "", "template": "", "job_type": False, "name": ""},
                               cfg=SimpleNamespace(wall_opts={}, path="/portal/", netapp_old_minutes=120, tz_name="UTC", tz=datetime.timezone.utc))
        m = {"run": {"read_at": "2026-11-30T11:55:00Z", "opts": {}}, "aggrs": [], "parts": {}, "left_out": {},
             "volumes": [{"k": "na-01|svm1|vol1|q1/lun1", "c": "na-01", "svm": "svm1", "v": "vol1", "lun": "q1/lun1", "name": "vol1/q1/lun1", "luns": 1, "aggr": "ag1",
                          "size": 5 * TB, "used": 2 * TB, "pct": 40.0, "free": 3 * TB, "vol_size": 10 * TB, "vol_used": 5 * TB, "ds": "", "st": "ok", "x": []}]}
        shown = sp.NetappLive.shown_model(fake, m, RUNNER_CN, view=view)
        self.assertEqual([u["datastore"] for u in shown["volumes"][0]["used_by"]], ["ds01"])

    def test_gate3_6_expected_alarm_needs_a_real_name_and_never_lights_host_hardware(self):
        def vc_view(triggered):
            return {"sources": {"vc:vc01.sitea.corp.example.mil": {
                "kind": "vcenter", "name": "vc01.sitea.corp.example.mil", "state": "ok", "at": NOW - 5,
                "snap": {"site": "SITEA", "clusters": [{"name": "cl01", "ha": True}],
                         "hosts": [{"name": "esx01.sitea.corp.example.mil", "cluster": "cl01", "state": "connected", "maint": False, "triggered": triggered}],
                         "datastores": [], "vms": []}}}, "history": {}, "cap_history": {}}
        # (i) a red alarm whose name could not be read: the fallback text "Host alarm" never matches "Host *" -> still a P1
        doc = ops_model.build_ops_model(vc_view([[None, "red"]]), opts={"alarm_info": ["Host *"]}, now=NOW)
        self.assertEqual(doc["summary"]["p1"], 1)
        self.assertTrue(any(a["condition"].startswith("host_alarm:") for a in doc["alerts"]["p1"]))
        doc_vc = ops_model.build_ops_model({"sources": {"vc:vc01.sitea.corp.example.mil": {
            "kind": "vcenter", "name": "vc01.sitea.corp.example.mil", "state": "ok", "at": NOW - 5,
            "snap": {"site": "SITEA", "clusters": [], "hosts": [], "datastores": [], "vms": [], "vc_alarms": [{"name": "", "color": "red"}]}}},
            "history": {}, "cap_history": {}}, opts={"alarm_info": ["vCenter *"]}, now=NOW)
        self.assertEqual(doc_vc["summary"]["p1"], 1)
        # (ii) the sole red alarm is expected: the wall model's hardware condition is skipped too -> no P1, no tile colour
        o = wall_model.opts_of({"alarm_info": ["Host hardware fan status"]})
        self.assertEqual(o["alarm_info"], ["Host hardware fan status"])
        h = {"triggered": [["Host hardware fan status", "red"]]}
        self.assertEqual(wall_model.hardware_of(h, o), "green")
        self.assertEqual(h["alarms"], [])
        self.assertEqual(wall_model.hardware_of({"triggered": [["Host hardware fan status", "red"]]}, wall_model.opts_of({})), "red")
        view = vc_view([["Host hardware fan status", "red"]])
        part, conds, _feeds, _ok = wall_model.vmware_part(view, o, NOW)
        self.assertFalse([c for c in conds if c.get("kind") == "hardware"], conds)
        doc2 = ops_model.build_ops_model(view, wall_m={"conds": conds}, opts=o, now=NOW)
        self.assertEqual((doc2["summary"]["p1"], doc2["summary"]["p2"]), (0, 0))
        self.assertEqual(doc2["tiles"]["split"][0]["color"], "t-teal")
        host = doc2["vcenters"][0]["clusters"][0]["hosts"][0]
        self.assertEqual(host["state"], "ok")
        self.assertEqual([(a["name"], a["sev"], a["expected"]) for a in host["alarms"]], [("Host hardware fan status", "info", True)])
        # Without the pattern the same alarm is a P1 through the wall condition
        o0 = wall_model.opts_of({})
        _p, conds0, _f, _k = wall_model.vmware_part(view, o0, NOW)
        self.assertTrue([c for c in conds0 if c.get("kind") == "hardware"])
        self.assertGreaterEqual(ops_model.build_ops_model(view, wall_m={"conds": conds0}, opts=o0, now=NOW)["summary"]["p1"], 1)

    def test_gate3_p_ad_summary_says_warn_when_sa_portal_47_warns(self):
        with open(os.path.join(REPO, "roles/site_portal_stack/tasks/check_after.yml"), encoding="utf-8") as fh:
            facts = yaml.safe_load(fh)[-1]["block"][-1]["ansible.builtin.set_fact"]
        env = NativeEnvironment(undefined=StrictUndefined)
        env.filters["bool"] = bool
        tpl_checks = env.from_string(facts["_portal_after_checks"])
        tpl_ad = env.from_string(facts["_portal_after_summary"]["ad"])
        base = dict(_portal_after_healthz={"rc": 0}, _portal_after_proxy={"checks": []}, _portal_after_aap={"pick": {"on": False}}, portal_check_jinja=False, _portal_all_ad_groups=[])
        for ad in ({"ok": True, "fresh": True, "age": 10, "ttl": 420, "configured_groups": ["SG_Run"], "missing_groups": []},
                   {"ok": True, "groups": {"requesters": [{"setting": "SG_Run", "found": True}]}}):
            c47 = {r["code"]: r for r in tpl_checks.render(_portal_after_ad=ad, **base)}["SA-PORTAL-47"]
            summary = tpl_ad.render(_portal_after_ad=ad, _portal_all_ad_groups=[]).strip()
            self.assertEqual(c47["status"], "warn")
            self.assertTrue(summary.startswith("WARN"), summary)
            self.assertIn("SG_Run", summary)
        for ad in ({"ok": True, "fresh": True, "age": 10, "ttl": 420, "configured_groups": [], "missing_groups": []}, {}):
            c47 = {r["code"]: r for r in tpl_checks.render(_portal_after_ad=ad, **base)}["SA-PORTAL-47"]
            self.assertEqual(c47["status"], "skip")
            self.assertTrue(tpl_ad.render(_portal_after_ad=ad, _portal_all_ad_groups=[]).strip().startswith("SKIP"))

    # ---- browser: the one refresh rule (new P1 #2, #3) ----
    _OLD_BOARD = ("model_version: 1, now: 1764500100, as_of: 'old-time', zone: 'UTC', feeds: [], "
                  "summary: {p1: 1, p2: 0, p3: 0, hosts_total: 0, hosts_online: 0, hosts_down: 0, hosts_maint: 0, clusters: 0, datastores: 0, aggregates: 0, volumes: 0}, "
                  "vcenters: [], vmware: {}, datastores: [], netapp: {configured: false, aggregates: [], volumes: [], snapmirror: [], nodes: [], disks: {rows: []}, ems: {rows: []}, versions: [], perf: {rows: []}}, "
                  "what_breaks: {hottest: null, sites: []}, me: {can_act_alerts: true}")
    _P1 = "{key: 'vcenter|abc|host_down', pri: 'P1', state: 'open', handled: false, first_seen: 1764500100, title: 'NEW P1 HOST DOWN', desc: 'live', asset: 'esx99', history: []}"

    def _board(self, alerts_js, extra="", glance=None):
        n = 0 if "p1: []" in alerts_js else 1
        return "{" + self._OLD_BOARD + ", alerts: " + alerts_js + ", " + (glance or glance_js(n)) + extra + "}"

    def test_gate2_new_p1_2_failed_newer_refresh_does_not_advance_applied_seq(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        view, fleet, nal = make_rich_fixture()
        base = self._start_chrome_server([RUNNER_CN], [view], [fleet], [nal], self.tmp)
        cdp = rf.CdpClient(browser, width=1280, height=900)
        self.addCleanup(cdp.close)
        cdp.go(base + "/portal/ops?freeze=1#overview")
        self.assertTrue(cdp.wait_js("!!document.querySelector('#vi-netapp .gl-verdict') && !!document.querySelector('#vi-netapp .gl-center')", timeout=15))
        valid = self._board("{p1: [" + self._P1 + "], p2: [], p3: [], items: [" + self._P1 + "], counts: {open: 1}}")
        # Request #1 (valid, 1 P1) is slow; request #2 fails (500) at once
        cdp.js("""(function(){
          var orig = window.fetch, calls = 0, hold = null;
          window.__releaseSlow = function(){ if (hold) hold(); };
          window.fetch = function(url, opts){
            if (String(url).indexOf('/api/ops') >= 0 && String(url).indexOf('/api/ops/') < 0 && (!opts || !opts.method || opts.method === 'GET')) {
              calls++;
              if (calls === 1) return new Promise(function(res){ hold = function(){ res(new Response(JSON.stringify(%s), {status: 200, headers: {'Content-Type': 'application/json'}})); }; });
              return Promise.resolve(new Response(JSON.stringify({error: 'boom'}), {status: 500, headers: {'Content-Type': 'application/json'}}));
            }
            return orig.apply(this, arguments);
          };
          %s; %s;
        })()""" % (valid, REFRESH_JS, REFRESH_JS))
        self.assertTrue(cdp.wait_js("!!document.getElementById('vn-refresh-err')", timeout=10))
        self.assertNotIn("All good", cdp.js("document.getElementById('vi-netapp').innerText"))
        self.assertEqual(cdp.js("document.querySelectorAll('.gl-gauge.s-ok').length"), 0)
        # The earlier in-flight VALID answer still lands: the failed refresh did not advance appliedSeq
        cdp.js("window.__releaseSlow()")
        self.assertTrue(cdp.wait_js("document.getElementById('vi-netapp').innerText.includes('NEW P1 HOST DOWN')", timeout=10))
        self.assertFalse(cdp.js("!!document.getElementById('vn-refresh-err')"))
        self.assertTrue(cdp.wait_js("document.querySelector('a.gl-tab[data-tab=overview]').innerText.includes('1 critical') && document.querySelector('.gl-verdict').innerText.includes('NEW P1')", timeout=10))

    def test_gate2_new_p1_3_null_alert_or_render_throw_keeps_old_board_with_banner(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        view, fleet, nal = make_rich_fixture()
        null_alert = self._board("{p1: [" + self._P1 + "], p2: [], p3: [], items: [null, " + self._P1 + "], counts: {open: 1}}")
        throwing = self._board("{p1: [], p2: [], p3: [], items: [], counts: {open: 0}}", glance=glance_js(0).replace("causes: []", "causes: [null]")).replace(
            "datastores: []", "datastores: [{name: 'ds_bad', used_pct: 50, site: 'SITEA'}]")

        base = self._start_chrome_server([RUNNER_CN], [view], [fleet], [nal], self.tmp)
        cdp = rf.CdpClient(browser, width=1280, height=900)
        self.addCleanup(cdp.close)
        cdp.go(base + "/portal/ops?freeze=1#overview")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('#vi-netapp .gl-cause[data-cause]').length >= 2", timeout=15))
        rows_before = cdp.js("document.querySelectorAll('#vi-netapp .gl-cause[data-cause]').length")
        p1_before = cdp.js("document.querySelector('a.gl-tab[data-tab=overview]').innerText")
        cdp.js("""(function(){
          var orig = window.fetch;
          window.__mode = null;
          window.fetch = function(url, opts){
            if (window.__mode && String(url).indexOf('/api/ops') >= 0 && (!opts || !opts.method || opts.method === 'GET')) {
              return Promise.resolve(new Response(JSON.stringify(window.__mode), {status: 200, headers: {'Content-Type': 'application/json'}}));
            }
            return orig.apply(this, arguments);
          };
        })()""")
        # 1. A 200 with a null alert beside a real P1 -> invalid as a whole: old board kept, banner, nothing green
        cdp.js("window.__mode = %s; %s;" % (null_alert, REFRESH_JS))
        self.assertTrue(cdp.wait_js("!!document.getElementById('vn-refresh-err')", timeout=10))
        self.assertEqual(cdp.js("document.querySelectorAll('#vi-netapp .gl-cause[data-cause]').length"), rows_before)
        self.assertNotIn("NEW P1 HOST DOWN", cdp.js("document.getElementById('vi-netapp').innerText"))
        self.assertEqual(cdp.js("document.querySelector('a.gl-tab[data-tab=overview]').innerText"), p1_before)
        tile_txt = cdp.js("document.querySelector('.gl-head, #vi-netapp').parentElement.innerText")
        self.assertNotIn("All good", tile_txt)
        self.assertEqual(cdp.js("document.querySelectorAll('.gl-gauge.s-ok').length"), 0)
        self.assertNotIn("All clear", tile_txt)
        self.assertRegex(cdp.js("document.getElementById('vn-refresh-err').innerText"), r"Refresh failed \d\d:\d\d - showing data from \d\d:\d\d")
        # 2. A response that validates but throws while drawing -> same outcome (old board, banner), nothing half-drawn
        cdp.js("window.__mode = %s; document.getElementById('vn-refresh-err').textContent = ''; %s;" % (throwing, REFRESH_JS))
        self.assertTrue(cdp.wait_js("/Refresh failed .*(null|undefined)/.test((document.getElementById('vn-refresh-err') || {}).textContent || '')", timeout=10),
                        cdp.js("(document.getElementById('vn-refresh-err') || {}).textContent"))
        self.assertTrue(cdp.js("!!document.getElementById('vn-refresh-err')"))
        self.assertEqual(cdp.js("document.querySelectorAll('#vi-netapp .gl-cause[data-cause]').length"), rows_before)
        self.assertEqual(cdp.js("document.querySelector('a.gl-tab[data-tab=overview]').innerText"), p1_before)
        self.assertNotIn("ds_bad", cdp.js("document.getElementById('vi-netapp').innerText"))
        # 3. A good answer again -> banner gone, appliedSeq moves on
        cdp.js("window.__mode = null; %s;" % REFRESH_JS)
        self.assertTrue(cdp.wait_js("!document.getElementById('vn-refresh-err')", timeout=10))
        self.assertNotIn("Refresh failed", cdp.js("document.getElementById('vi-netapp').innerText"))

    def test_gate3_m_host_panel_looks_datastores_up_by_datacenter(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        naa1 = ops_match.serial_to_naa("SERDC1111111")
        naa2 = ops_match.serial_to_naa("SERDC2222222")
        now_t = time.time()          # the browser server builds with the real clock: fresh reads, verified backing
        view = {
            "sources": {
                "vc:vc01.corp.example.mil": {
                    "kind": "vcenter", "name": "vc01.corp.example.mil", "state": "ok", "at": now_t - 5,
                    "snap": {
                        "site": "SITEA", "clusters": [{"name": "cl01", "ha": True}], "vms": [],
                        "hosts": [
                            {"name": "esx-dc1.corp.example.mil", "cluster": "cl01", "state": "connected", "maint": False, "datacenter": "DC1", "datastores": ["ds01"]},
                            {"name": "esx-dc2.corp.example.mil", "cluster": "cl01", "state": "connected", "maint": False, "datacenter": "DC2", "datastores": ["ds01"]},
                        ],
                        "datastores": [
                            {"name": "ds01", "datacenter": "DC1", "type": "VMFS", "capacity": 10 * TB, "free": 5 * TB, "accessible": True, "hosts": ["esx-dc1.corp.example.mil"], "vmfs_extents": [naa1]},
                            {"name": "ds01", "datacenter": "DC2", "type": "VMFS", "capacity": 10 * TB, "free": 5 * TB, "accessible": True, "hosts": ["esx-dc2.corp.example.mil"], "vmfs_extents": [naa2]},
                        ],
                    },
                },
                "ontap:na-01": {
                    "kind": "ontap", "name": "na-01", "state": "ok", "at": now_t - 5,
                    "snap": {"cluster": "na-01",
                             "volumes": [{"name": "vol_dc1", "svm": "svm1", "aggr": "ag1", "size": 10 * TB, "used": 5 * TB},
                                         {"name": "vol_dc2", "svm": "svm1", "aggr": "ag1", "size": 10 * TB, "used": 5 * TB}],
                             "luns": [{"name": "lun1", "path": "/vol/vol_dc1/lun1", "svm": "svm1", "volume": "vol_dc1", "serial": "SERDC1111111", "state": "online"},
                                      {"name": "lun2", "path": "/vol/vol_dc2/lun2", "svm": "svm1", "volume": "vol_dc2", "serial": "SERDC2222222", "state": "online"}],
                             "interfaces": []},
                },
            },
            "history": {}, "cap_history": {},
        }
        doc = ops_model.build_ops_model(view, now=now_t)
        hosts = [h for vc in doc["vcenters"] for cl in vc["clusters"] for h in cl["hosts"]]
        self.assertEqual(sorted((h["short"], h["datacenter"]) for h in hosts), [("esx-dc1", "DC1"), ("esx-dc2", "DC2")])
        base = self._start_chrome_server([RUNNER_CN], [view], [None], [None], self.tmp)
        cdp = rf.CdpClient(browser, width=1280, height=900)
        self.addCleanup(cdp.close)
        cdp.go(base + "/portal/ops?freeze=1#vmware")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-pane=\"vmware\"] .gl-csec')", timeout=15))
        by = {}
        for h in hosts:                                             # the host panel is where its datastores and volumes are shown
            cdp.js("location.hash = '#vmware/host/' + encodeURIComponent(%s)" % json.dumps(h["id"]))
            self.assertTrue(cdp.wait_js("!!document.querySelector('.gl-sheet') && document.querySelector('.gl-sheet').innerText.includes('%s')" % h["short"], timeout=10))
            # its datastore row opens the datastore of ITS datacenter, and that panel names the volume
            cdp.js("Array.from(document.querySelectorAll('.gl-sheet a[href*=\"/ds/\"]')).find(function(a){ return a.textContent.includes('ds01'); }).click()")
            self.assertTrue(cdp.wait_js("location.hash.indexOf('#vmware/ds/') === 0 && document.querySelector('.gl-sheet').innerText.includes('Mounted on')", timeout=10))
            by[h["short"][-3:]] = cdp.js("document.querySelector('.gl-sheet').textContent")
        self.assertIn("vol_dc1", by["dc1"])
        self.assertNotIn("vol_dc2", by["dc1"])
        self.assertIn("vol_dc2", by["dc2"])
        self.assertNotIn("vol_dc1", by["dc2"])

    def test_gate3_7_render_failure_rollback_keeps_the_selected_site(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        view, fleet, nal = make_rich_fixture()
        base = self._start_chrome_server([RUNNER_CN], [view], [fleet], [nal], self.tmp)
        cdp = rf.CdpClient(browser, width=1280, height=900)
        self.addCleanup(cdp.close)
        cdp.go(base + "/portal/ops?freeze=1#overview")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('#vi-netapp .gl-center').length >= 2", timeout=15))
        site = "SITEA"
        cdp.js(pick_center(site))
        self.assertIn(site, cdp.js(FILTER_JS))
        shown = cdp.js(FILTER_JS)
        # A response that no longer lists the selected site AND throws while drawing (a cause that is not an object)
        bad = self._board("{p1: [], p2: [], p3: [], items: [], counts: {open: 0}}", glance=glance_js(0).replace("causes: []", "causes: [null]")).replace(
            "datastores: []", "datastores: [{name: 'ds_bad', used_pct: 50, site: 'ZZ99'}]")
        cdp.js("""(function(){ var o = window.fetch; window.fetch = function(u, opts){
          if (String(u).indexOf('/api/ops') >= 0 && (!opts || !opts.method || opts.method === 'GET')) return Promise.resolve(new Response(JSON.stringify(%s), {status: 200, headers: {'Content-Type': 'application/json'}}));
          return o.apply(this, arguments); }; %s; })()""" % (bad, REFRESH_JS))
        self.assertTrue(cdp.wait_js("!!document.getElementById('vn-refresh-err')", timeout=10))
        self.assertRegex(cdp.js("document.getElementById('vn-refresh-err').textContent"), r"null|undefined")     # it did fail while drawing
        self.assertEqual(cdp.js(FILTER_JS), shown)
        self.assertFalse(cdp.js("!!document.getElementById('vn-site-reset-note')"))
        self.assertNotIn("ds_bad", cdp.js("document.getElementById('vi-netapp').innerText"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
