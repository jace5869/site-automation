#!/usr/bin/env python3
"""1.189.0: VI & NetApp Glance UI (Layout A) tests.

Covers:
- One VI & NetApp page: no Ops wall in the menu, /portal/wall -> /portal/ops (access checks preserved)
- data-only-tab="netapp" mode when portal_operations is off
- Static CSP / offline / safety rules on vi-netapp.js and vi-netapp.css
- Headless Chrome E2E against sample data (glance-3.json when present, built-in placeholder fallback otherwise):
  * live (3 centers), all good, not read, 1 center, missing new keys (never "All good"), API 503 error
  * NOTES.md section 6 click table (T1-T6) + deep links (#whatbreaks, #vmware/host/<name>, #aggr=<id>)
  * keyboard (Tab order, focus ring, Enter opens sheet with focus inside, Esc returns focus to exact row)
  * hostile names (<img src=x onerror=window.__xss=1>) rendered strictly as text
  * refresh keeps state (node identity, scrollY, open fold, search focus + typed text, open sheet), ETag 304, 503 banner
  * real wiring: feedback POST w/ CSRF, pin, center filter, Read-only chip, host action POST, Ask ACT marking, Share to Teams, groups
  * wall view at 1920x1080: live, all good, not read, failed refresh stale banner, Exit TV view
  * zero side scroll and zero clipped text at 1280 and 800 light + dark
  * optional screenshots into GLANCE_SHOTS dir
"""
import copy
import hashlib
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
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
ROLE = os.path.join(ROOT, "roles", "site_portal_stack")
FILES = os.path.join(ROLE, "files")
STATIC = os.path.join(FILES, "static")
for p in (HERE, FILES, os.path.join(ROOT, "plugins", "module_utils"), os.path.join(ROOT, "plugins", "filter")):
    if p not in sys.path:
        sys.path.insert(0, p)

import render_field_148 as rf  # noqa: E402
import site_portal as sp  # noqa: E402
from page_access_fixture import grant_pages  # noqa: E402

ADMIN_CN = "ADMIN.ALICE.A.9999000001"
RUNNER_CN = "RUNNER.BOB.B.9999000002"
VIEWER_CN = "VIEWER.CAROL.C.9999000003"
OUTSIDER_CN = "OUTSIDER.DAN.D.9999000004"

SAMPLE_PATH = os.path.expanduser("~/relpub/ux/vi-glance/src/glance-3.json")


def load_base_sample():
    if os.path.isfile(SAMPLE_PATH):
        with open(SAMPLE_PATH, encoding="utf-8") as fh:
            return json.load(fh)
    now = time.time()
    return {
        "model_version": 1,
        "now": now,
        "as_of": "2026-12-26 10:00 CET",
        "zone": "Europe/Berlin",
        "enclave": "SITEA-UNCLASS",
        "unmanage_flag_hours": 8.0,
        "has_no_site": False,
        "centers": [
            {"code": "SITEA", "place": "Main campus", "vcenter": "sitea-vc01.corp.example.mil", "netapp": "na-sitea-01"},
            {"code": "SITEB", "place": "East campus", "vcenter": "siteb-vc01.corp.example.mil", "netapp": "na-siteb-01"},
        ],
        "summary": {
            "hosts_total": 4, "hosts_online": 3, "hosts_down": 1, "hosts_maint": 0,
            "clusters": 2, "datastores": 2, "aggregates": 2, "volumes": 2,
            "orphaned_vms": 0, "host_alarms": 0, "hosts_unmanaged": 0,
        },
        "counts": {"p1": 1, "p2": 1, "p3": 0, "alerts": 2},
        "verdict": {
            "sev": "crit",
            "text": "1 critical problem needs action now: 1 host down at SITEA.",
            "sub": "1 warning to plan · all 4 feeds read, oldest 1m ago",
        },
        "read": {"ok": 4, "total": 4, "not_read": [], "oldest_text": "1m ago", "as_of": "2026-12-26 10:00 CET"},
        "center_health": [
            {
                "code": "SITEA", "place": "Main campus", "p1": 1, "p2": 0, "p3": 0,
                "vmware": {
                    "name": "sitea-vc01", "read": True, "age_text": "0m ago", "as_of": "2026-12-26 10:00 CET",
                    "state": "crit", "hosts_total": 2, "hosts_up": 1, "hosts_down": 1, "hosts_maint": 0,
                    "n1_short": ["SITEA-PROD"], "ds_worst": {"name": "DS-SITEA-SQL01", "pct": 92.0, "sev": "warn", "days_text": "14d"},
                    "problems": ["host-sitea-esx07"],
                },
                "netapp": {
                    "name": "na-sitea-01", "read": True, "age_text": "1m ago", "state": "ok",
                    "aggr_worst": {"name": "aggr1_sitea_a", "pct": 65.0, "sev": "ok", "days_text": "200d"},
                    "sm_total": 1, "sm_ok": 1, "problems": [],
                },
            },
            {
                "code": "SITEB", "place": "East campus", "p1": 0, "p2": 1, "p3": 0,
                "vmware": {
                    "name": "siteb-vc01", "read": True, "age_text": "0m ago", "as_of": "2026-12-26 10:00 CET",
                    "state": "ok", "hosts_total": 2, "hosts_up": 2, "hosts_down": 0, "hosts_maint": 0,
                    "n1_short": [], "ds_worst": {"name": "DS-SITEB-APP01", "pct": 40.0, "sev": "ok", "days_text": "—"},
                    "problems": [],
                },
                "netapp": {
                    "name": "na-siteb-01", "read": True, "age_text": "1m ago", "state": "warn",
                    "aggr_worst": {"name": "aggr1_siteb_a", "pct": 86.0, "sev": "warn", "days_text": "40d"},
                    "sm_total": 1, "sm_ok": 0, "problems": ["sm-copy-b"],
                },
            },
        ],
        "causes": [
            {
                "id": "host-sitea-esx07", "key": "host:sitea-esx07", "kind": "host_down", "pri": "P1", "sev": "crit",
                "site": "SITEA", "obj_kind": "host", "obj_id": "vc-a:esx07", "obj_name": "sitea-esx07",
                "alerts": ["a1"], "members": [], "related": [], "since": now - 5400, "age": "1h 30m",
                "title": "sitea-esx07 is down", "short": "sitea-esx07 down", "where": "SITEA · cluster SITEA-PROD",
                "impact": {"text": "23 VMs were on this host", "services": [{"name": "Enterprise DB", "pri": "P1", "vms": 4}], "ad_dcs": [], "hosts": ["sitea-esx07"]},
                "next": "Check first: console power state, ping, running tasks.",
                "links": ["ask_act", "actions_maint", "actions_unmanage"],
                "chain": {"host": "sitea-esx07", "cluster": "SITEA-PROD", "site": "SITEA"},
            },
            {
                "id": "sm-copy-b", "key": "sm:b", "kind": "snapmirror", "pri": "P2", "sev": "warn",
                "site": "SITEB", "obj_kind": "snapmirror", "obj_id": "sm-b-1", "obj_name": "vol_app_dr",
                "alerts": ["a2"], "members": [], "related": [], "since": now - 1800, "age": "30m",
                "title": "Copy of vol_app to SITEB is broken off", "short": "copy broken off", "where": "SITEB · SnapMirror",
                "impact": {"text": "DR copy behind", "services": [], "ad_dcs": [], "hosts": []},
                "next": "Check first: is destination mounted?",
                "links": ["ask_act", "snapmirror", "expand", "snapshots"],
                "chain": {"site": "SITEB", "aggr": "aggr1_siteb_a", "aggr_pct": 86.0, "aggr_id": "na-b:aggr1_siteb_a", "vols": [{"name": "vol_app_dr", "pct": 70.0}], "dss": [{"name": "DS-SITEB-APP01", "pct": 40.0, "vms": 2, "p1": 0}], "hosts": ["siteb-esx01"]},
            },
        ],
        "alerts": {
            "items": [
                {"key": "a1", "id": "a1", "pri": "P1", "title": "sitea-esx07 down", "desc": "Host not responding", "age": "1h 30m"},
                {"key": "a2", "id": "a2", "pri": "P2", "title": "SnapMirror broken", "desc": "Copy broken", "age": "30m"},
            ],
            "p1": [{"key": "a1", "id": "a1", "pri": "P1", "title": "sitea-esx07 down"}],
            "p2": [{"key": "a2", "id": "a2", "pri": "P2", "title": "SnapMirror broken"}],
            "p3": [],
        },
        "vcenters": [
            {
                "id": "vc-a", "name": "sitea-vc01.corp.example.mil", "short": "sitea-vc01", "site": "SITEA",
                "state": "ok", "up": True, "version": "8.0.2", "build": "23305546", "age_text": "0m ago", "cert_days": 120, "cert_state": "ok",
                "clusters": [{"id": "cl-a", "name": "SITEA-PROD", "hosts": [
                    {"id": "vc-a:esx07", "name": "sitea-esx07.corp.example.mil", "short": "sitea-esx07", "site": "SITEA", "cluster": "SITEA-PROD", "vc": "sitea-vc01.corp.example.mil", "state": "down", "cpu": None, "mem": None, "vm_count": 1, "ask_key": "h-esx07", "vms": [{"name": "sitea-enter01", "svc": "Enterprise DB", "pri": "P1", "power": "Powered On"}]},
                    {"id": "vc-a:esx01", "name": "sitea-esx01.corp.example.mil", "short": "sitea-esx01", "site": "SITEA", "cluster": "SITEA-PROD", "vc": "sitea-vc01.corp.example.mil", "state": "ok", "cpu": 40.0, "mem": 50.0, "vm_count": 1, "ask_key": "h-esx01", "vms": [{"name": "sitea-app01", "svc": "Portal", "pri": "P2", "power": "Powered On"}]},
                ]}],
            },
            {
                "id": "vc-b", "name": "siteb-vc01.corp.example.mil", "short": "siteb-vc01", "site": "SITEB",
                "state": "ok", "up": True, "version": "8.0.2", "build": "23305546", "age_text": "0m ago", "cert_days": 200, "cert_state": "ok",
                "clusters": [{"id": "cl-b", "name": "SITEB-PROD", "hosts": [
                    {"id": "vc-b:esx01", "name": "siteb-esx01.corp.example.mil", "short": "siteb-esx01", "site": "SITEB", "cluster": "SITEB-PROD", "vc": "siteb-vc01.corp.example.mil", "state": "ok", "cpu": 30.0, "mem": 40.0, "vm_count": 1, "ask_key": "h-b01", "vms": [{"name": "siteb-web01", "svc": "Web", "pri": "P2", "power": "Powered On"}]},
                ]}],
            },
        ],
        "vmware": {
            "ds_warn": 85, "ds_crit": 95, "limits": {"cpu": [80, 92], "mem": [85, 95], "lat": [15, 25]},
            "build_baseline": "VMware ESXi 8.0.2", "build_majority_count": 3, "build_total_with_ver": 3, "build_drift_count": 0,
            "clusters": [
                {"id": "cl-a", "name": "SITEA-PROD", "site": "SITEA", "vc": "sitea-vc01.corp.example.mil", "sev": "crit", "ha": True, "ha_label": "Enabled", "drs": True, "n_plus_one": False, "hosts_total": 2, "hosts_online": 1, "hosts_down": 1, "hosts_maint": 0, "cpu_avg": 40, "mem_avg": 50},
                {"id": "cl-b", "name": "SITEB-PROD", "site": "SITEB", "vc": "siteb-vc01.corp.example.mil", "sev": "ok", "ha": True, "ha_label": "Enabled", "drs": True, "n_plus_one": True, "hosts_total": 2, "hosts_online": 2, "hosts_down": 0, "hosts_maint": 0, "cpu_avg": 30, "mem_avg": 40},
            ],
        },
        "datastores": [
            {"id": "ds-a1", "name": "DS-SITEA-SQL01", "site": "SITEA", "vc": "sitea-vc01.corp.example.mil", "type": "NFS41", "accessible": True, "used_pct": 92.0, "warn": 85, "crit": 95, "sev": "warn", "days_text": "14d", "days_sev": "warn", "cap_text": "10 TB", "free_text": "0.8 TB", "size_text": "10 TB", "vm_count": 4, "p1_count": 1, "vol_name": "vol_a1", "vol_id": "v-a1", "aggr_name": "aggr1_sitea_a", "aggr_id": "na-a:aggr1_sitea_a", "hosts": ["sitea-esx01.corp.example.mil"], "backed_by": {"matched": True, "cluster": "na-sitea-01"}, "ask_key": "ds-a1", "vms": [{"name": "sitea-enter01", "svc": "Enterprise DB", "pri": "P1", "power": "Powered On"}]},
            {"id": "ds-b1", "name": "DS-SITEB-APP01", "site": "SITEB", "vc": "siteb-vc01.corp.example.mil", "type": "NFS41", "accessible": True, "used_pct": 40.0, "warn": 85, "crit": 95, "sev": "ok", "days_text": "—", "days_sev": "ok", "cap_text": "10 TB", "free_text": "6 TB", "size_text": "10 TB", "vm_count": 2, "p1_count": 0, "vol_name": "vol_app_dr", "vol_id": "v-b1", "aggr_name": "aggr1_siteb_a", "aggr_id": "na-b:aggr1_siteb_a", "hosts": ["siteb-esx01.corp.example.mil"], "backed_by": {"matched": True, "cluster": "na-siteb-01"}, "ask_key": "ds-b1", "vms": []},
        ],
        "netapp": {
            "configured": True, "aggr_warn": 85, "aggr_crit": 90, "aggr_max_pct": 95, "vol_warn": 85, "vol_crit": 90,
            "expand_url": "/portal/actions/netapp_expand", "expand_label": "Expand volume",
            "aggregates": [
                {"id": "na-a:aggr1_sitea_a", "name": "aggr1_sitea_a", "cluster": "na-sitea-01", "node": "na-sitea-01a", "site": "SITEA", "pct": 65.0, "warn": 85, "crit": 90, "expand_max_pct": 95, "sev": "ok", "days": 200, "days_text": "200d", "free_text": "35 TB", "size_text": "100 TB", "ds_count": 1, "vm_count": 4},
                {"id": "na-b:aggr1_siteb_a", "name": "aggr1_siteb_a", "cluster": "na-siteb-01", "node": "na-siteb-01a", "site": "SITEB", "pct": 86.0, "warn": 85, "crit": 90, "expand_max_pct": 95, "sev": "warn", "days": 40, "days_text": "40d", "free_text": "14 TB", "size_text": "100 TB", "ds_count": 1, "vm_count": 2},
            ],
            "volumes": [
                {"id": "v-a1", "name": "vol_a1", "svm": "svm_a", "cluster": "na-sitea-01", "aggr": "aggr1_sitea_a", "aggr_id": "na-a:aggr1_sitea_a", "site": "SITEA", "proto": "NFS", "pct": 60.0, "warn": 85, "crit": 90, "sev": "ok", "snap_pct": 20.0, "snap_reserve": 5, "days_text": "—", "cap_text": "10 TB", "free_text": "4 TB", "ds_names": ["DS-SITEA-SQL01"], "ds_ids": ["ds-a1"], "vm_count": 4, "p1_count": 1},
                {"id": "v-b1", "name": "vol_app_dr", "svm": "svm_b", "cluster": "na-siteb-01", "aggr": "aggr1_siteb_a", "aggr_id": "na-b:aggr1_siteb_a", "site": "SITEB", "proto": "NFS", "pct": 70.0, "warn": 85, "crit": 90, "sev": "ok", "snap_pct": 10.0, "snap_reserve": 5, "days_text": "—", "cap_text": "10 TB", "free_text": "3 TB", "ds_names": ["DS-SITEB-APP01"], "ds_ids": ["ds-b1"], "vm_count": 2, "p1_count": 0},
            ],
            "snapmirror": [
                {"id": "sm-b-1", "src": "svm_a:vol_a1", "dst": "svm_b:vol_app_dr", "src_site": "SITEA", "dst_site": "SITEB", "sev": "crit", "state": "broken_off", "health_label": "Broken off", "lag_min": 180, "limit_min": 60, "lag_text": "3h", "limit_text": "1h", "kind": "Mirror"},
                {"id": "sm-a-1", "src": "svm_b:vol_app_dr", "dst": "svm_a:vol_a1", "src_site": "SITEB", "dst_site": "SITEA", "sev": "ok", "state": "snapmirrored", "health_label": "Healthy", "lag_min": 5, "limit_min": 60, "lag_text": "5m", "limit_text": "1h", "kind": "Mirror"},
            ],
            "nodes": [
                {"node": "na-sitea-01a", "cluster": "na-sitea-01", "site": "SITEA", "model": "AFF-A400", "state": "up", "up_days": 120, "takeover": "Possible", "takeover_ok": True, "partner": "na-sitea-01b", "sev": "ok"},
            ],
            "disks": {"available": True, "min_spares": 2, "rows": [{"node": "na-sitea-01a", "cluster": "na-sitea-01", "site": "SITEA", "failed": 0, "spares": 3, "rebuild": 0, "sev": "ok"}], "errors": []},
            "ems": {"available": True, "rows": [], "counts": {"events": 0, "hours": 24}, "errors": []},
            "perf": {"available": False, "rows": [], "errors": []},
            "versions": [{"cluster": "na-sitea-01", "site": "SITEA", "version": "9.14.1P6", "drift": False, "sev": "ok"}],
            "version_baseline": "9.14.1P6",
        },
        "feeds": [{"key": "vc:sitea", "name": "sitea-vc01", "kind": "vcenter", "state": "ok", "fresh": "ok", "age_text": "0m ago"}],
        "me": {"user": VIEWER_CN, "can_run": False, "actions_enabled": False, "is_admin": False, "can_feedback": True, "templates": {}},
    }


def make_ok_sample(base):
    d = copy.deepcopy(base)
    d["causes"] = []
    d["counts"] = {"p1": 0, "p2": 0, "p3": 0, "alerts": 0}
    d["alerts"] = {"items": [], "p1": [], "p2": [], "p3": []}
    d["verdict"] = {
        "sev": "ok",
        "text": "All good. Every host is up, storage is under its warn limit and all copies are on time.",
        "sub": "All %d feeds read, oldest 1m ago" % d["read"]["total"],
    }
    d["read"]["not_read"] = []
    for ch in d["center_health"]:
        ch["p1"] = ch["p2"] = ch["p3"] = 0
        ch["vmware"]["state"] = "ok"
        ch["vmware"]["problems"] = []
        ch["vmware"]["hosts_down"] = 0
        ch["vmware"]["hosts_up"] = ch["vmware"]["hosts_total"]
        ch["vmware"]["n1_short"] = []
        ch["netapp"]["state"] = "ok"
        ch["netapp"]["problems"] = []
        ch["netapp"]["sm_ok"] = ch["netapp"]["sm_total"]
    for vc in d["vcenters"]:
        for cl in vc["clusters"]:
            for h in cl["hosts"]:
                if h["state"] == "down":
                    h["state"] = "ok"
    for ds in d["datastores"]:
        ds["accessible"] = True
        ds["sev"] = "ok"
        ds["used_pct"] = min(ds.get("used_pct") or 40.0, 55.0)
    for ag in d["netapp"]["aggregates"]:
        ag["sev"] = "ok"
        ag["pct"] = min(ag.get("pct") or 50.0, 60.0)
    for v in d["netapp"]["volumes"]:
        v["sev"] = "ok"
        v["pct"] = min(v.get("pct") or 50.0, 60.0)
    for s in d["netapp"]["snapmirror"]:
        s["sev"] = "ok"
        s["health_label"] = "Healthy"
    return d


def make_notread_sample(base):
    d = copy.deepcopy(base)
    d["read"]["not_read"] = [{"name": "siteb-vc01", "age_text": "41m ago", "why": "HTTP 503 Service Unavailable"}]
    d["verdict"] = {
        "sev": "notread",
        "text": "SITEB vCenter not read for 41m: its hosts and datastores are unknown, not OK.",
        "sub": "1 feed not read",
    }
    for ch in d["center_health"]:
        if ch["code"] == "SITEB":
            ch["vmware"]["state"] = "notread"
            ch["vmware"]["read"] = False
            ch["vmware"]["age_text"] = "41m ago"
    for vc in d["vcenters"]:
        if vc["site"] == "SITEB":
            vc["state"] = "notread"
            vc["why"] = "HTTP 503 Service Unavailable"
            vc["age_text"] = "41m ago"
    return d


def make_one_center_sample(base):
    d = copy.deepcopy(base)
    site = d["centers"][0]["code"]
    d["centers"] = [c for c in d["centers"] if c["code"] == site]
    d["center_health"] = [c for c in d["center_health"] if c["code"] == site]
    d["causes"] = [c for c in d["causes"] if c.get("site") == site]
    d["vcenters"] = [v for v in d["vcenters"] if v.get("site") == site]
    d["vmware"]["clusters"] = [c for c in d["vmware"]["clusters"] if c.get("site") == site]
    d["datastores"] = [x for x in d["datastores"] if x.get("site") == site]
    d["netapp"]["aggregates"] = [x for x in d["netapp"]["aggregates"] if x.get("site") == site]
    d["netapp"]["volumes"] = [x for x in d["netapp"]["volumes"] if x.get("site") == site]
    d["counts"] = {
        "p1": sum(1 for c in d["causes"] if c["pri"] == "P1"),
        "p2": sum(1 for c in d["causes"] if c["pri"] == "P2"),
        "p3": sum(1 for c in d["causes"] if c["pri"] == "P3"),
        "alerts": len(d["alerts"]["items"]),
    }
    return d


def make_missing_keys_sample(base):
    d = copy.deepcopy(base)
    for k in ("causes", "center_health", "verdict", "read", "counts"):
        d.pop(k, None)
    return d


def make_hostile_sample(base):
    xss = "<img src=x onerror=window.__xss=1>"
    d = copy.deepcopy(base)
    d["verdict"]["text"] = "Hostile check " + xss
    d["causes"][0]["title"] = "Down " + xss
    d["causes"][0]["impact"]["text"] = "Hits " + xss
    d["causes"][0]["next"] = "Check " + xss
    d["center_health"][0]["place"] = "Campus " + xss
    d["vcenters"][0]["clusters"][0]["hosts"][0]["vms"][0]["name"] = "vm-" + xss
    d["datastores"][0]["name"] = "DS-" + xss
    return d


def check_no_overflow(cdp, vp_w):
    return cdp.js("""((vpW) => {
      const bad = [];
      if (document.documentElement.scrollWidth > vpW + 1) {
        bad.push("doc:" + document.documentElement.scrollWidth + "/" + vpW);
      }
      for (const el of document.querySelectorAll('#vi-netapp *, .gl-sheet *')) {
        if (el instanceof SVGElement) continue;
        const cs = getComputedStyle(el);
        if (cs.display === 'none' || cs.visibility === 'hidden') continue;
        const r = el.getBoundingClientRect();
        if (r.width < 2 || r.height < 2) continue;
        const diff = el.scrollWidth - el.clientWidth;
        if (diff > 2) {
          if (cs.overflowX === 'auto' || cs.overflowX === 'scroll') {
            bad.push("scroll:" + el.tagName + "." + (el.className || "").toString().slice(0, 30) + ":" + el.scrollWidth + "/" + el.clientWidth);
          } else if ((cs.overflowX === 'hidden' || cs.overflowX === 'clip') && cs.textOverflow !== 'ellipsis') {
            bad.push("clip:" + el.tagName + "." + (el.className || "").toString().slice(0, 30) + ":" + el.scrollWidth + "/" + el.clientWidth);
          }
        }
      }
      return bad;
    })(%d)""" % vp_w)


class StaticAndRouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="viglance-route-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        act_path = os.path.join(self.tmp, "actions.json")
        with open(act_path, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
        self.env = {
            "PORTAL_DATA": self.tmp, "PORTAL_REPORTS": self.tmp, "PORTAL_ACTIONS": act_path,
            "PORTAL_AAP_URL": "http://127.0.0.1:9", "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_PATH": "/portal/", "PORTAL_WALL": "1", "PORTAL_OPERATIONS": "1",
            "PORTAL_NETAPP": "1", "PORTAL_AD": "1", "PORTAL_SITE_MAP": "1",
            "PORTAL_ADMINS": json.dumps([ADMIN_CN]),
            "PORTAL_READERS": json.dumps([ADMIN_CN, RUNNER_CN, VIEWER_CN]),
        }
        self.cfg = sp.Config(self.env)
        self.portal = sp.Portal(self.cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
        self.handler = sp.make_handler(self.cfg, self.portal, STATIC)

    def _req(self, path, cn=VIEWER_CN, handler=None):
        import io
        h = (handler or self.handler).__new__(handler or self.handler)
        h.client_address = ("127.0.0.1", 12345)
        h.path = path
        h.request_version = "HTTP/1.1"
        h.command = "GET"
        h.requestline = "GET %s HTTP/1.1" % path
        h.headers = {"Host": "portal.corp.example.mil"}
        if cn:
            h.headers["X-SSL-Client-Verify"] = "SUCCESS"
            h.headers["X-SSL-Client-S-DN"] = "CN=" + cn
        h.rfile = io.BytesIO(b"")
        h.wfile = io.BytesIO()
        h.do_GET()
        raw = h.wfile.getvalue()
        head, body = raw.split(b"\r\n\r\n", 1)
        lines = head.decode("utf-8").split("\r\n")
        code = int(lines[0].split()[1])
        hdrs = {k.strip().lower(): v.strip() for ln in lines[1:] if ":" in ln for k, v in [ln.split(":", 1)]}
        return code, hdrs, body.decode("utf-8", "replace")

    def test_one_vi_netapp_page_and_no_ops_wall(self):
        code, hdrs, _ = self._req("/wall")
        self.assertEqual(code, 302)
        self.assertEqual(hdrs.get("location"), "/portal/ops")            # 1.189.1: no Ops wall page, one VI & NetApp page
        for tv in ("?wall=1", "?tv=1"):                                  # a TV that is already set up keeps its view
            self.assertEqual(self._req("/wall" + tv)[1].get("location"), "/portal/ops" + tv)
        code_v, hdrs_v, _ = self._req("/wall?view=vmware")
        self.assertEqual(code_v, 302)
        self.assertEqual(hdrs_v.get("location"), "/portal/ops#vmware")

        code_p, hdrs_p, html = self._req("/ops")
        self.assertEqual(code_p, 200)
        self.assertIn("script-src 'self';", hdrs_p["content-security-policy"])
        self.assertIn("style-src 'self';", hdrs_p["content-security-policy"])
        self.assertNotIn("Ops wall", html)
        self.assertNotIn("ops?wall=1", html)
        self.assertNotIn('data-ops-view="wall"', html)
        self.assertNotIn("<script>", html)
        self.assertNotIn(" style=", html)

        # Enforced page access: outsider denied /ops, where /wall sends everybody
        cfg_e = sp.Config(self.env)
        cfg_e.page_access_enforce = True
        p_e = sp.Portal(cfg_e, log=sp.Log(""), cache_catalog=False, start_ad=False)
        grant_pages(cfg_e, ["ops", "wall"], [VIEWER_CN])
        h_e = sp.make_handler(cfg_e, p_e, STATIC)
        self.assertEqual(self._req("/ops", cn=OUTSIDER_CN, handler=h_e)[0], 403)
        self.assertEqual(self._req("/wall", cn=VIEWER_CN, handler=h_e)[0], 302)
        self.assertEqual(self._req("/wall", cn=VIEWER_CN, handler=h_e)[1]["location"], "/portal/ops")
        # The old Ops wall right alone opens no page and shows no menu entry; outsider has empty menu
        grant_pages(cfg_e, ["wall"], [RUNNER_CN])
        self.assertEqual(self._req("/ops", cn=RUNNER_CN, handler=h_e)[0], 403)
        self.assertEqual(sp._ops_nav(cfg_e, "ops", RUNNER_CN), "")
        grant_pages(cfg_e, ["ops"], [RUNNER_CN])
        nav = sp._ops_nav(cfg_e, "ops", RUNNER_CN)
        self.assertIn("NetApp", nav)
        self.assertNotIn("wall", nav.lower())
        self.assertEqual(sp._ops_nav(cfg_e, "ops", OUTSIDER_CN), "")

    def test_static_csp_and_safety_rules(self):
        with open(os.path.join(STATIC, "vi-netapp.js"), encoding="utf-8") as fh:
            js = fh.read()
        for bad in (".innerHTML", ".outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "DOMParser", 'setAttribute("style"', "cssText"):
            self.assertNotIn(bad, js, bad)
        self.assertEqual(len(re.findall(r"\.\s*json\s*\(", js)), 0)
        self.assertNotRegex(js, r"https?://(?!www\.w3\.org/2000/svg)")
        self.assertIn("window.portalResponseJson", js)
        self.assertIn("function patchChildrenByKey(", js)
        self.assertIn("Read-only", js)
        for forbidden in ("VM Snapshots", "Powered-Off-Long", "vCenter Triggered Alarms", "LIFs Not on Home Port", "Cert Expiry", "Enter Maintenance", "openMaintModal", "Snooze", "alert-ack", "alert-undo", "api/ops/alerts", "ANCC"):
            self.assertNotIn(forbidden, js, forbidden)
        with open(os.path.join(STATIC, "vi-netapp.css"), encoding="utf-8") as fh:
            css = fh.read()
        for bad in ("http://", "https://", "@import", "url(", 'data-skin="relay"', "style-relay", "style-strata", "style-metro"):
            self.assertNotIn(bad, css, bad)


class ViGlanceChromeTests(unittest.TestCase):
    def _start_server(self, state):
        tmp = tempfile.mkdtemp(prefix="viglance-e2e-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, tmp, True)
        act_path = os.path.join(tmp, "actions.json")
        with open(act_path, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
        env = {
            "PORTAL_DATA": tmp, "PORTAL_REPORTS": tmp, "PORTAL_ACTIONS": act_path,
            "PORTAL_AAP_URL": "http://127.0.0.1:9", "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_PATH": "/portal/", "PORTAL_WALL": "1", "PORTAL_OPERATIONS": "1",
            "PORTAL_NETAPP": "1", "PORTAL_AD": "1", "PORTAL_SITE_MAP": "1",
            "PORTAL_WALL_FEEDBACK": "1", "PORTAL_OPS_ACTIONS": "0",
            "PORTAL_ADMINS": json.dumps([ADMIN_CN]),
            "PORTAL_READERS": json.dumps([ADMIN_CN, RUNNER_CN, VIEWER_CN]),
            "PORTAL_RUNNERS": json.dumps([RUNNER_CN]),
            "PORTAL_OPS_GROUPS": json.dumps({"SQL": ["sql"]}),
        }
        env.update(state.get("env") or {})
        cfg = sp.Config(env)
        portal = sp.Portal(cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
        grant_pages(cfg, ["ops"], [ADMIN_CN, RUNNER_CN, VIEWER_CN])
        h_cls = sp.make_handler(cfg, portal, STATIC)
        srv = sp.PortalServer(("127.0.0.1", 0), h_cls)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        inner = "http://127.0.0.1:%d" % srv.server_address[1]

        class Front(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def _handle(self, method):
                path = self.path.split("?", 1)[0]
                if path == "/portal/api/ops":
                    if state.get("delay_ops"):
                        time.sleep(state["delay_ops"])
                    if state.get("fail_ops"):
                        raw = b'{"error":"simulated 503 outage"}'
                        self.send_response(503)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                        return
                    payload = state["doc"]
                    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
                    etag = '"%s"' % hashlib.sha256(raw).hexdigest()[:16]
                    if self.headers.get("If-None-Match") == etag:
                        state["got_304"] = True
                        self.send_response(304)
                        self.send_header("ETag", etag)
                        self.end_headers()
                        return
                    state["last_etag"] = etag
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("ETag", etag)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                if path == "/portal/api/ops/action" and method == "POST":
                    ln = int(self.headers.get("Content-Length") or 0)
                    body = json.loads(self.rfile.read(ln).decode("utf-8"))
                    state["actions"].append((self.headers.get("X-Portal-Token"), body))
                    raw = json.dumps({"job": 77, "template": "VMware - host maintenance mode"}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                inner_path = self.path[len("/portal"):] if self.path.startswith("/portal/") else self.path
                hdrs = {
                    "X-SSL-Client-Verify": "SUCCESS",
                    "X-SSL-Client-S-DN": "CN=" + state.get("cn", ADMIN_CN),
                    "Host": self.headers.get("Host") or "127.0.0.1",
                    "X-Forwarded-Proto": "https",
                }
                for hk in ("Content-Type", "X-Portal-Token"):
                    if self.headers.get(hk):
                        hdrs[hk] = self.headers[hk]
                if method == "POST":
                    hdrs["Origin"] = "https://" + hdrs["Host"]
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0)) if method == "POST" else None
                req = urllib.request.Request(inner + inner_path, data=body, headers=hdrs, method=method)
                try:
                    with urllib.request.urlopen(req, timeout=15) as f:
                        code, raw, hd = f.status, f.read(), f.headers
                except urllib.error.HTTPError as e:
                    code, raw, hd = e.code, e.read(), e.headers
                self.send_response(code)
                for k in ("Content-Type", "Content-Security-Policy", "Location", "ETag"):
                    if hd.get(k):
                        self.send_header(k, hd[k])
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            def do_GET(self): self._handle("GET")
            def do_POST(self): self._handle("POST")

        front = ThreadingHTTPServer(("127.0.0.1", 0), Front)
        threading.Thread(target=front.serve_forever, daemon=True).start()
        self.addCleanup(front.server_close)
        self.addCleanup(front.shutdown)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return "http://127.0.0.1:%d" % front.server_address[1], tmp

    def test_full_glance_walk_states_keyboard_xss_refresh_wall(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        base_doc = load_base_sample()
        for v in base_doc["netapp"]["volumes"]:             # as host_sheet.volume_links adds it
            v["snapshots_href"] = "/portal/ops/snapshots?volume=" + v["name"]
        state = {"doc": base_doc, "fail_ops": False, "got_304": False, "actions": [], "cn": ADMIN_CN}
        base_url, tmp = self._start_server(state)
        shots = os.environ.get("GLANCE_SHOTS", "")
        if shots:
            os.makedirs(shots, exist_ok=True)

        cdp = rf.CdpClient(browser, width=1280, height=900)
        self.addCleanup(cdp.close)
        cdp.call("Runtime.enable")
        cdp.call("Log.enable")
        errors = []

        def snap(name):
            if shots:
                time.sleep(0.35)
                cdp.screenshot(os.path.join(shots, name))

        def check_js_clean(label):
            e = cdp.js("window.__glErrs || []")
            self.assertEqual(e, [], label + ": " + str(e))

        cdp.call("Page.addScriptToEvaluateOnNewDocument", source="""
          window.__glErrs = [];
          window.addEventListener('error', ev => window.__glErrs.push('err:' + (ev.message || '')));
          window.addEventListener('unhandledrejection', ev => window.__glErrs.push('rej:' + (ev.reason && ev.reason.message || ev.reason)));
          document.addEventListener('securitypolicyviolation', ev => window.__glErrs.push('csp:' + ev.violatedDirective + ':' + ev.blockedURI));
        """)

        # 1. LIVE 3 centers + NOTES.md section 6 click table
        cdp.go(base_url + "/portal/ops?freeze=1#overview")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.gl-cause').length >= 1 && !!document.querySelector('.gl-verdict.s-crit')", timeout=15))
        check_js_clean("live overview")
        ov_txt = cdp.js("document.getElementById('vi-netapp').innerText")
        # T1: host down visible at 0 clicks; detail opens in 1 click
        self.assertIn("sitea-esx07", ov_txt)
        snap("live-overview-1280-light.png")
        self.assertEqual(check_no_overflow(cdp, 1280), [])

        # Dark theme + 800px overflow checks on live overview
        cdp.js("document.documentElement.dataset.theme='dark'")
        snap("live-overview-1280-dark.png")
        self.assertEqual(check_no_overflow(cdp, 1280), [])
        cdp.set_viewport(800, 900)
        self.assertEqual(check_no_overflow(cdp, 800), [])
        snap("live-overview-800-dark.png")
        cdp.js("document.documentElement.dataset.theme='light'")
        self.assertEqual(check_no_overflow(cdp, 800), [])
        snap("live-overview-800-light.png")
        cdp.set_viewport(1280, 900)

        # Open T1 detail sheet, verify Actions, Guide, Feedback POST, Pin
        cdp.js("document.querySelector('.gl-cause').click()")
        self.assertTrue(cdp.wait_js("!document.querySelector('.gl-sheet').hidden && document.querySelector('.gl-sheet').innerText.includes('VMs that were on')", timeout=5))
        snap("live-detail-1280-light.png")
        # Feedback POST with CSRF
        cdp.js("Array.from(document.querySelectorAll('.gl-sheet button')).find(b => b.textContent.includes('Feedback')).click()")
        cdp.js("Array.from(document.querySelectorAll('.gl-menu-item')).find(b => b.textContent.includes('Useful')).click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.gl-fb-pop button.primary')", timeout=5))
        cdp.js("document.querySelector('.gl-fb-pop input').value='Very clear'; document.querySelector('.gl-fb-pop button.primary').click()")
        self.assertTrue(cdp.wait_js("!document.querySelector('.gl-fb-pop')", timeout=5))
        fb_file = os.path.join(tmp, "ops-feedback.jsonl")
        self.assertTrue(os.path.isfile(fb_file))
        with open(fb_file, encoding="utf-8") as fh:
            fb_rows = [json.loads(ln) for ln in fh if ln.strip()]
        self.assertTrue(any(r.get("rating") == "useful" and r.get("comment") == "Very clear" for r in fb_rows))

        # Esc closes sheet
        cdp.call("Input.dispatchKeyEvent", type="keyDown", key="Escape", code="Escape", windowsVirtualKeyCode=27)
        cdp.call("Input.dispatchKeyEvent", type="keyUp", key="Escape", code="Escape", windowsVirtualKeyCode=27)
        self.assertTrue(cdp.wait_js("document.querySelector('.gl-sheet').hidden", timeout=5))

        # T2: VMware tab + datastore detail + Expand/snapshots + crumb back
        cdp.js("document.querySelector('a.gl-tab[data-tab=\"vmware\"]').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('a.gl-tab[data-tab=\"vmware\"]').classList.contains('active')", timeout=5))
        self.assertIn("to full", cdp.js("document.getElementById('vi-netapp').innerText").lower())
        self.assertEqual(check_no_overflow(cdp, 1280), [])
        snap("live-vmware-1280-light.png")
        cdp.set_viewport(800, 900)
        self.assertEqual(check_no_overflow(cdp, 800), [])
        cdp.set_viewport(1280, 900)
        cdp.js("Array.from(document.querySelectorAll('[data-pane=\"vmware\"] td.name a')).find(a => /DS-SITE/.test(a.textContent)).click()")
        self.assertTrue(cdp.wait_js("!document.querySelector('.gl-sheet').hidden && document.querySelector('.gl-sheet').innerText.includes('NetApp snapshots')", timeout=5))
        cdp.js("document.querySelector('.gl-sheet .gl-crumb').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.gl-sheet').hidden && location.hash === '#overview'", timeout=5))

        # T3: NetApp tab
        cdp.js("document.querySelector('a.gl-tab[data-tab=\"netapp\"]').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('a.gl-tab[data-tab=\"netapp\"]').classList.contains('active')", timeout=5))
        na_txt = cdp.js("document.getElementById('vi-netapp').innerText")
        self.assertIn("Broken off", na_txt)
        self.assertEqual(check_no_overflow(cdp, 1280), [])
        snap("live-netapp-1280-light.png")

        # T4: Search VM by name -> opens host with .hit
        first_vm = cdp.js("''")
        for vc in base_doc["vcenters"]:
            for cl in vc["clusters"]:
                for h in cl["hosts"]:
                    if h.get("vms"):
                        first_vm = h["vms"][0]["name"]
                        break
                if first_vm:
                    break
            if first_vm:
                break
        cdp.js("document.querySelector('a.gl-tab[data-tab=\"overview\"]').click()")
        cdp.js("const i=document.getElementById('vn-global-q'); i.focus(); i.value=%s; i.dispatchEvent(new Event('input',{bubbles:true}));" % json.dumps(first_vm))
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.gl-search-row').length >= 1", timeout=5))
        cdp.js("document.querySelector('.gl-search-row').click()")
        self.assertTrue(cdp.wait_js("!document.querySelector('.gl-sheet').hidden && !!document.querySelector('.gl-sheet .gl-vms li.hit')", timeout=5))
        cdp.js("history.back()")
        self.assertTrue(cdp.wait_js("document.querySelector('.gl-sheet').hidden", timeout=5))

        # T5: N+1 ? cue & Guide toggle
        n1_ok = cdp.js("(()=>{const b=Array.from(document.querySelectorAll('#vi-netapp .gl-term')).find(x=>/N\\+1/.test(x.textContent)); if(!b) return false; b.click(); const p=b.parentElement.querySelector('.gl-term-pop'); return p && getComputedStyle(p).display!=='none';})()")
        self.assertTrue(n1_ok)
        cdp.js("document.querySelector('.gl-head-r button[aria-pressed]').click()")
        self.assertTrue(cdp.js("document.documentElement.classList.contains('gl-guide-off')"))
        cdp.js("document.querySelector('.gl-head-r button[aria-pressed]').click()")
        self.assertFalse(cdp.js("document.documentElement.classList.contains('gl-guide-off')"))

        # Deep links: #whatbreaks and #aggr=<id>
        cdp.go(base_url + "/portal/ops?freeze=1#whatbreaks")
        self.assertTrue(cdp.wait_js("!document.querySelector('.gl-sheet').hidden && document.querySelector('.gl-sheet').innerText.includes('Where it sits')", timeout=10))
        ag_id = base_doc["netapp"]["aggregates"][0]["id"]
        cdp.go(base_url + "/portal/ops?freeze=1#aggr=" + ag_id)
        self.assertTrue(cdp.wait_js("!document.querySelector('.gl-sheet').hidden && document.querySelector('.gl-sheet').innerText.includes('Volumes in it')", timeout=10))

        # Keyboard: Tab reaches search, tabs, term cue, More, cause row; Enter opens; Esc returns focus
        cdp.go(base_url + "/portal/ops?freeze=1#overview")
        cdp.call("Page.reload", ignoreCache=True)
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.gl-cause').length >= 1", timeout=10))
        cdp.js("window.scrollTo(0,0); if (document.activeElement) document.activeElement.blur();")
        reached = set()
        row_id = ""
        fv_ok = False
        for _ in range(160):
            cdp.call("Input.dispatchKeyEvent", type="keyDown", key="Tab", code="Tab", windowsVirtualKeyCode=9)
            cdp.call("Input.dispatchKeyEvent", type="keyUp", key="Tab", code="Tab", windowsVirtualKeyCode=9)
            info = cdp.js("(()=>{const a=document.activeElement; if(!a||a===document.body) return ''; return [a.className,a.textContent.trim().slice(0,20),a.matches(':focus-visible')?'1':'0',a.getAttribute('data-cause')||''].join('||');})()") or ""
            cls, txt, fv, cid = (info.split("||") + ["", "", "", ""])[:4]
            if "gl-input" in cls:
                reached.add("search")
            if "gl-tab" in cls:
                reached.add("tab")
            if "gl-term" in cls:
                reached.add("term")
            if txt.startswith("More"):
                reached.add("more")
            if cls.startswith("gl-cause") and cid:
                reached.add("row")
                row_id = cid
                fv_ok = fv == "1"
                break
        self.assertTrue({"search", "tab", "term", "more", "row"} <= reached, reached)
        self.assertTrue(fv_ok)
        cdp.call("Input.dispatchKeyEvent", type="keyDown", key="Enter", code="Enter", windowsVirtualKeyCode=13, text="\r")
        cdp.call("Input.dispatchKeyEvent", type="keyUp", key="Enter", code="Enter", windowsVirtualKeyCode=13)
        self.assertTrue(cdp.wait_js("!document.querySelector('.gl-sheet').hidden && !!document.activeElement.closest('.gl-sheet')", timeout=5))
        cdp.call("Input.dispatchKeyEvent", type="keyDown", key="Escape", code="Escape", windowsVirtualKeyCode=27)
        cdp.call("Input.dispatchKeyEvent", type="keyUp", key="Escape", code="Escape", windowsVirtualKeyCode=27)
        self.assertTrue(cdp.wait_js("document.querySelector('.gl-sheet').hidden", timeout=5))
        self.assertEqual(cdp.js("document.activeElement.getAttribute('data-cause') || ''"), row_id)

        # More menu: center filter + Share to Teams + Pause + Refresh now (ETag 304)
        cdp.js("Array.from(document.querySelectorAll('.gl-head-r button')).find(b => /More/.test(b.textContent)).click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.gl-menu:not([hidden])')", timeout=5))
        menu_txt = cdp.js("document.querySelector('.gl-menu:not([hidden])').innerText")
        for word in ("All centers", "Resume auto-refresh", "Refresh now", "Group by", "Share to Teams", "Feedback log"):
            self.assertIn(word, menu_txt, word)
        self.assertNotIn("Pinned rows on top", menu_txt)
        cdp.js("Array.from(document.querySelectorAll('.gl-menu:not([hidden]) button')).find(b => /Refresh now/.test(b.textContent)).click()")
        self.assertTrue(cdp.wait_js("document.body.innerText.includes('nothing changed')", timeout=5))
        self.assertTrue(state["got_304"])

        # Refresh keeps state: marked node, scroll, open fold, search focus + text
        cdp.js("""(() => {
          window.__keepNode = document.querySelector('.gl-verdict');
          window.scrollTo(0, 260);
          const f = document.querySelector('.a-foldbtn');
          if (f) f.click();
        })()""")
        state["doc"] = copy.deepcopy(base_doc)
        state["doc"]["now"] += 10
        state["delay_ops"] = 0.25
        cdp.js("Array.from(document.querySelectorAll('.gl-head-r button')).find(b => /More/.test(b.textContent)).click()")
        cdp.js("Array.from(document.querySelectorAll('.gl-menu:not([hidden]) button')).find(b => /Refresh now/.test(b.textContent)).click()")
        cdp.js("const inp=document.getElementById('vn-global-q'); inp.focus(); inp.value='keepme';")
        self.assertTrue(cdp.wait_js("document.body.innerText.includes('Refreshed VI')", timeout=5))
        state["delay_ops"] = 0
        self.assertTrue(cdp.js("window.__keepNode === document.querySelector('.gl-verdict')"))
        self.assertEqual(cdp.js("document.getElementById('vn-global-q').value"), "keepme")
        self.assertEqual(cdp.js("document.activeElement.id"), "vn-global-q")

        # Refresh failure -> error banner, never "All good"
        state["fail_ops"] = True
        cdp.js("Array.from(document.querySelectorAll('.gl-head-r button')).find(b => /More/.test(b.textContent)).click()")
        cdp.js("Array.from(document.querySelectorAll('.gl-menu:not([hidden]) button')).find(b => /Refresh now/.test(b.textContent)).click()")
        self.assertTrue(cdp.wait_js("!!document.getElementById('vn-refresh-err')", timeout=5))
        state["fail_ops"] = False

        def reload_at(url):
            cdp.go(url)
            cdp.call("Page.reload", ignoreCache=True)

        # Read-only chip shown when portal_ops_actions is off
        ro_doc = copy.deepcopy(base_doc)
        ro_doc["me"].update({"actions_enabled": False, "can_run": False})
        state["doc"] = ro_doc
        reload_at(base_url + "/portal/ops?freeze=1#overview")
        self.assertTrue(cdp.wait_js("!document.querySelector('.gl-ro-chip').hidden", timeout=10))
        self.assertIn("Read-only", cdp.js("document.querySelector('.gl-ro-chip').innerText"))

        # Host action POST when portal_ops_actions enabled + runner
        act_doc = copy.deepcopy(base_doc)
        act_doc["me"].update({"actions_enabled": True, "can_run": True})
        state["doc"] = act_doc
        reload_at(base_url + "/portal/ops?freeze=1#overview")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.gl-cause').length >= 1", timeout=10))
        cdp.js("document.querySelector('.gl-cause').click()")
        self.assertTrue(cdp.wait_js("Array.from(document.querySelectorAll('.gl-sheet button')).some(b => b.textContent.includes('Maintenance mode'))", timeout=5))
        cdp.js("Array.from(document.querySelectorAll('.gl-sheet button')).find(b => b.textContent.includes('Maintenance mode')).click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.gl-act-form button.primary')", timeout=5))
        cdp.js("document.querySelector('.gl-act-form button.primary').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.gl-act-status.ok')?.innerText.includes('job 77')", timeout=5))
        self.assertEqual(len(state["actions"]), 1)
        self.assertTrue(state["actions"][0][0])

        # ALL GOOD state
        state["doc"] = make_ok_sample(base_doc)
        reload_at(base_url + "/portal/ops?freeze=1#overview")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.gl-verdict.s-ok') && document.body.innerText.includes('All good')", timeout=10))
        snap("ok-overview-1280-light.png")

        # NOT READ state
        state["doc"] = make_notread_sample(base_doc)
        reload_at(base_url + "/portal/ops?freeze=1#overview")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.gl-verdict.s-notread')", timeout=10))
        self.assertIn("not read", cdp.js("document.getElementById('vi-netapp').innerText").lower())
        snap("notread-overview-1280-light.png")

        # 1 CENTER state
        state["doc"] = make_one_center_sample(base_doc)
        reload_at(base_url + "/portal/ops?freeze=1#overview")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.gl-center').length === 1", timeout=10))
        snap("onecenter-overview-1280-light.png")

        # MISSING NEW KEYS -> never "All good"
        state["doc"] = make_missing_keys_sample(base_doc)
        reload_at(base_url + "/portal/ops?freeze=1#overview")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.gl-verdict.s-notread')", timeout=10))
        miss_txt = cdp.js("document.getElementById('vi-netapp').innerText")
        self.assertNotIn("All good", miss_txt)
        self.assertIn("missing overview summary keys", miss_txt)

        # HOSTILE NAMES -> XSS blocked, literal text
        state["doc"] = make_hostile_sample(base_doc)
        reload_at(base_url + "/portal/ops?freeze=1#overview")
        self.assertTrue(cdp.wait_js("document.body.innerText.includes('<img src=x onerror=window.__xss=1>')", timeout=10))
        self.assertFalse(cdp.js("!!window.__xss"))
        self.assertEqual(cdp.js("document.querySelectorAll('#vi-netapp img').length"), 0)

        # WALL VIEW (1920x1080): live, ok, notread, failed refresh
        cdp.set_viewport(1920, 1080)
        state["doc"] = base_doc
        reload_at(base_url + "/portal/ops?freeze=1&wall=1")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.a-wall') && !!document.querySelector('.gl-wall-exit')", timeout=10))
        self.assertEqual(cdp.js("getComputedStyle(document.querySelector('.appbar')).display"), "none")
        self.assertGreaterEqual(cdp.js("parseFloat(getComputedStyle(document.querySelector('.a-wall h1')).fontSize)"), 48)
        snap("wall-live-1920.png")

        # Wall all-good
        state["doc"] = make_ok_sample(base_doc)
        reload_at(base_url + "/portal/ops?freeze=1&wall=1")
        self.assertTrue(cdp.wait_js("document.querySelector('.a-wall').innerText.includes('All good')", timeout=10))
        snap("wall-ok-1920.png")

        state["doc"] = make_notread_sample(base_doc)
        reload_at(base_url + "/portal/ops?freeze=1&wall=1")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.a-wall-stale')", timeout=10))
        snap("wall-notread-1920.png")

        # Failed refresh on wall
        state["fail_ops"] = True
        reload_at(base_url + "/portal/ops?freeze=1&wall=1")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.a-wall-stale')", timeout=10))
        self.assertNotIn("All good", cdp.js("document.querySelector('.a-wall').innerText"))
        state["fail_ops"] = False

        # Exit TV view returns to /portal/ops
        exit_href = cdp.js("document.querySelector('.gl-wall-exit').getAttribute('href')")
        self.assertNotIn("wall=1", exit_href)

        check_js_clean("final")

    def _full_doc(self, centers=None):
        """/api/ops of the big sample as the real server makes it."""
        from test_no_side_scroll import start_full_portal
        base, stop = start_full_portal(centers=centers)
        try:
            with urllib.request.urlopen(base + "/portal/api/ops", timeout=30) as r:
                return json.loads(r.read().decode("utf-8"))
        finally:
            stop()

    def _gauges(self, cdp):
        return {g["id"]: g for g in json.loads(cdp.js("""JSON.stringify(Array.from(document.querySelectorAll('.gl-gauge')).map(function(n){ return {
            id: n.getAttribute('data-gauge'), tag: n.tagName, href: n.getAttribute('href') || '', cls: n.className, text: n.textContent, tip: n.title,
            green: n.classList.contains('s-ok') || !!n.querySelector('.gl-dial-val.s-ok') && !n.classList.contains('s-notread') && /Inside|All /.test(n.querySelector('.gl-gauge-w').textContent),
            limits: n.querySelectorAll('.gl-dial-lim').length, parts: n.querySelectorAll('.gl-dial-val').length }; }))"""))}

    def test_gauges_show_status_limits_and_never_a_false_green(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        full = self._full_doc()
        state = {"doc": full, "fail_ops": False, "got_304": False, "actions": [], "cn": ADMIN_CN}
        base_url, _tmp = self._start_server(state)
        cdp = rf.CdpClient(browser, width=1280, height=900)
        self.addCleanup(cdp.close)

        def page(doc, tail="#overview", ready="document.querySelectorAll('.gl-gauge').length === 8"):
            state["doc"] = doc
            cdp.go("about:blank")
            cdp.go(base_url + "/portal/ops?freeze=1" + tail)
            self.assertTrue(cdp.wait_js(ready, timeout=15), tail)

        page(full)
        g = self._gauges(cdp)
        self.assertEqual(set(g), {"hosts", "n1", "load", "ds", "aggr", "disks", "takeover", "copies"})
        for gid in ("load", "ds", "aggr"):      # limits are drawn on the dial and written under it
            self.assertEqual(g[gid]["limits"], 3, g[gid])
            self.assertRegex(g[gid]["text"], r"\d+ / \d+ %")
        worst = max(full["netapp"]["aggregates"], key=lambda a: a["pct"] or 0)
        self.assertIn(worst["name"], g["aggr"]["text"])
        self.assertIn("s-" + worst["sev"], g["aggr"]["cls"])
        for gid, one in g.items():              # a word beside every color, and one click to what is behind it
            self.assertEqual(one["tag"], "A", one)
            self.assertTrue(one["tip"], one)
            cdp.js("document.querySelector('[data-gauge=\"%s\"]').click()" % gid)
            self.assertTrue(cdp.wait_js("location.hash === %s" % json.dumps(one["href"]), timeout=5), one)
            if one["href"].count("/") == 2:
                self.assertTrue(cdp.wait_js("!document.querySelector('.gl-sheet').hidden", timeout=5), one)
                self.assertNotIn("not in the list", cdp.js("document.querySelector('.gl-sheet').innerText").lower())
            cdp.js("location.hash = '#overview'")
            # closed means gone from the screen, not only marked hidden
            self.assertTrue(cdp.wait_js("location.hash === '#overview' && (function(s){ return !s || s.hidden && getComputedStyle(s).display === 'none'; })(document.querySelector('.gl-sheet'))", timeout=5), gid)

        # all fine and all read is green; the same numbers with one unread piece are not
        good = copy.deepcopy(full)
        for c in good["center_health"]:
            for w in ("vmware", "netapp"):
                if c.get(w) and c[w].get("present") is not False:
                    c[w]["read"] = True
        for vc in good["vcenters"]:
            for cl in vc["clusters"]:
                for h in cl["hosts"]:
                    h["state"] = "ok"
        for c in good["vmware"]["clusters"]:
            c.update({"n_plus_one": True, "cpu_avg": 40, "mem_avg": 45, "cpu_unread": 0, "mem_unread": 0})
        for x in good["datastores"]:
            x.update({"used_pct": 40.0, "stale": False})
        for x in good["netapp"]["aggregates"]:
            x.update({"pct": 40.0, "stale": False})
        for x in good["netapp"]["nodes"]:
            x["takeover_ok"] = True
        ends = [c["code"] for c in good["center_health"] if c["code"]][:2]
        good["netapp"]["snapmirror"] = [
            {"id": "sm-%d" % i, "cluster": "na-example-01", "src": "svm_a:vol_%d" % i, "dst": "svm_b:vol_%d_dr" % i, "src_site": ends[0], "dst_site": ends[1],
             "state": "snapmirrored", "healthy": True, "sev": "ok", "lag_h": 1.0, "limit_h": 24, "lag_text": "1h", "limit_text": "24h"} for i in (1, 2)]
        proto = dict(good["netapp"]["disks"]["rows"][0], sev="ok", failed=0)
        good["netapp"]["disks"].update({"available": True, "unread_count": 0, "rows": [
            dict(proto, node=n["node"], cluster=n["cluster"], site=n["site"]) for n in good["netapp"]["nodes"]]})
        page(good)
        g = self._gauges(cdp)
        self.assertEqual([v for v in g.values() if "s-ok" not in v["cls"]], [])

        def drop(gid, change):
            d = copy.deepcopy(good)
            change(d)
            page(d)
            one = self._gauges(cdp)[gid]
            self.assertNotIn("s-ok", one["cls"], one)
            self.assertFalse(one["green"], one)
            return one
        drop("hosts", lambda d: d["vcenters"][0]["clusters"][0]["hosts"][0].update(state="unknown"))
        drop("n1", lambda d: d["vmware"]["clusters"][0].update(n_plus_one=None))
        drop("load", lambda d: d["vmware"]["clusters"][0].update(mem_avg=None))
        # an average that leaves a host out is not the cluster's load
        self.assertIn("Not all read", drop("load", lambda d: d["vmware"]["clusters"][0].update(mem_unread=1))["text"])
        planned = copy.deepcopy(good)
        planned["vcenters"][0]["clusters"][0]["hosts"][0]["state"] = "maint"
        page(planned)
        one = self._gauges(cdp)["hosts"]
        self.assertIn("1 in maintenance", one["text"])
        self.assertIn("None down", one["text"])
        self.assertNotIn("All up", one["text"])
        drop("ds", lambda d: d["datastores"][0].update(used_pct=None))
        drop("aggr", lambda d: d["netapp"]["aggregates"][0].update(stale=True))
        self.assertIn("1 not read", drop("disks", lambda d: d["netapp"]["disks"]["rows"].pop())["text"])
        drop("takeover", lambda d: d["netapp"]["nodes"][0].update(takeover_ok=None))
        drop("copies", lambda d: d["netapp"]["snapmirror"][0].update(sev="notread"))
        half = copy.deepcopy(good)
        half["center_health"][0]["netapp"].update({"read": False, "present": True})
        page(half)
        g = self._gauges(cdp)
        self.assertEqual([k for k in ("aggr", "disks", "takeover", "copies") if "s-ok" in g[k]["cls"]], [])
        self.assertEqual([k for k in ("hosts", "n1", "load", "ds") if "s-ok" not in g[k]["cls"]], [])

        # the next read fails: old numbers may stay, green may not
        page(good)
        state["fail_ops"] = True
        cdp.js("Array.from(document.querySelectorAll('.gl-head-r button')).find(b => /More/.test(b.textContent)).click()")
        cdp.js("Array.from(document.querySelectorAll('.gl-menu:not([hidden]) button')).find(b => /Refresh now/.test(b.textContent)).click()")
        self.assertTrue(cdp.wait_js("!!document.getElementById('vn-refresh-err')", timeout=5))
        self.assertEqual([k for k, v in self._gauges(cdp).items() if "s-ok" in v["cls"] or v["green"]], [])
        self.assertNotIn("All good", cdp.js("document.getElementById('vi-netapp').innerText"))
        state["fail_ops"] = False

    def test_ids_menus_and_the_words_after_a_failed_refresh(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        doc = self._full_doc()
        vcs = doc["vcenters"]
        first, second = vcs[0]["clusters"][0], vcs[0]["clusters"][1]
        rows = {c["id"]: c for c in doc["vmware"]["clusters"]}
        row1, row2 = rows[first["id"]], rows[second["id"]]
        # the same name twice in one vCenter, and an id that is still encoded after it is decoded once
        for cl, row, dc in ((first, row1, "DC-ONE"), (second, row2, "DC-TWO")):
            cl["name"] = row["name"] = "Same 100%25 name"
            row["datacenter"] = dc
            cl["id"] = row["id"] = "vc:%s:Same 100%%25 name" % dc
        row2.update(ha=False, n_plus_one=False, cpu_unread=1)
        doc["causes"].insert(0, dict(doc["causes"][0], id="c-ha", key="cluster_ha:c-ha", kind="cluster_ha", pri="P2", sev="warn", obj_kind="vmcluster",
                                     obj_id=row2["id"], obj_name=row2["name"], title="Same name: HA is off"))
        doc["causes"].insert(0, dict(doc["causes"][0], id="c-lun", key="lun_state:c-lun", kind="lun_state", title="lun1 is offline"))
        doc["verdict"] = {"sev": "ok", "text": "All good. Nothing needs action.", "sub": ""}
        doc["read"].update(not_read=[])
        state = {"doc": doc, "fail_ops": False, "got_304": False, "actions": [], "cn": ADMIN_CN}
        base_url, _tmp = self._start_server(state)
        cdp = rf.CdpClient(browser, width=1280, height=900)
        self.addCleanup(cdp.close)
        sheet = "(document.querySelector('.gl-sheet:not([hidden])') || {textContent: ''}).textContent"

        def refresh():
            cdp.js("Array.from(document.querySelectorAll('.gl-head-r button')).find(b => /More/.test(b.textContent)).click()")
            cdp.js("Array.from(document.querySelectorAll('.gl-menu:not([hidden]) button')).find(b => /Refresh now/.test(b.textContent)).click()")

        def go(tail):
            cdp.go("about:blank")
            cdp.go(base_url + "/portal/ops?freeze=1" + tail)

        go("#vmware/cluster/" + urllib.parse.quote(row2["id"], safe=""))
        self.assertTrue(cdp.wait_js(sheet + ".includes('DC-TWO')", timeout=15), cdp.js(sheet))
        self.assertIn("1 host that was not read", cdp.js(sheet))
        doc["vmware"]["clusters"][doc["vmware"]["clusters"].index(row2)]["datacenter"] = "DC-NEW"
        for _ in range(3):
            refresh()
        self.assertTrue(cdp.wait_js(sheet + ".includes('DC-NEW')", timeout=10), cdp.js(sheet))
        self.assertNotIn("Unknown cluster", cdp.js(sheet))

        for cause, words in (("c-ha", "switch HA on again"), ("c-lun", "bring the LUN online")):
            go("#overview/cause/" + cause)
            self.assertTrue(cdp.wait_js(sheet + ".includes(%s)" % json.dumps(words), timeout=15), cdp.js(sheet))
            self.assertIn("owner's", cdp.js(sheet))

        # one click outside closes an open menu, also after the page was drawn again
        go("#overview")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.gl-gauge').length === 8", timeout=15))
        opened = "document.querySelectorAll('.gl-menu-wrap.open').length"
        cdp.js("Array.from(document.querySelectorAll('.gl-head-r button')).find(b => /More/.test(b.textContent)).click()")
        self.assertEqual(cdp.js(opened), 1)
        cdp.js("document.querySelector('.gl-gauges, #vi-netapp').click()")
        self.assertEqual(cdp.js(opened), 0)

        state["fail_ops"] = True
        refresh()
        self.assertTrue(cdp.wait_js("!!document.getElementById('vn-refresh-err')", timeout=5))
        said = cdp.js("document.getElementById('vi-netapp').innerText")
        self.assertIn("The last refresh failed", said)
        self.assertIn("unknown, not OK", said)
        self.assertNotIn("All good", said)
        self.assertNotIn("Nothing needs action", said)

    def test_every_change_step_names_who_agrees(self):
        with open(os.path.join(ROOT, "roles", "site_portal_stack", "files", "static", "vi-netapp.js"), encoding="utf-8") as f:
            book = f.read().split("var RUNBOOK = {", 1)[1].split("\n  };", 1)[0]
        steps = re.findall(r'"(Change\b[^"]*)"', book)
        self.assertGreater(len(steps), 12)
        self.assertEqual([x for x in steps if not re.search(r"owner|network team|storage team|VMware team|portal admin|whoever set it", x)], [])

    def test_wall_fits_one_screen_and_says_what_it_leaves_out(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        # with the reports' banner on: its two bars take their part of the screen
        state = {"doc": None, "fail_ops": False, "got_304": False, "actions": [], "cn": ADMIN_CN,
                 "env": {"PORTAL_BANNER": json.dumps({"on": True, "text": "TEST BANNER", "bg": "#502b85", "fg": "#ffffff"})}}
        base_url, _tmp = self._start_server(state)
        cdp = rf.CdpClient(browser, width=1920, height=1080)
        self.addCleanup(cdp.close)
        for centers in (None, 5):
            state["doc"] = doc = self._full_doc(centers)
            cdp.set_viewport(1920, 1080)
            cdp.go("about:blank")
            cdp.go(base_url + "/portal/ops?freeze=1&wall=1")
            self.assertTrue(cdp.wait_js("document.querySelectorAll('.a-wall .gl-gauge').length === 8", timeout=15))
            self.assertEqual(cdp.js("document.querySelectorAll('.banner').length"), 2)
            self.assertLessEqual(cdp.js("document.documentElement.scrollHeight"), 1080, centers)
            self.assertLessEqual(cdp.js("document.documentElement.scrollWidth"), 1920, centers)
            foot = cdp.js("document.querySelector('.a-wall-foot').getBoundingClientRect().bottom")
            self.assertGreater(foot, 1000, "the wall does not fill the screen")
            self.assertEqual({v["tag"] for v in self._gauges(cdp).values()}, {"DIV"})      # nobody clicks a wall
            txt = cdp.js("document.querySelector('.a-wall').innerText")
            crit = [c for c in doc["causes"] if c["sev"] == "crit"]
            shown = cdp.js("document.querySelectorAll('.a-wall .s-crit[data-vn-key^=\"wall:\"], .a-wall .a-wall-row.s-crit:not([hidden])').length")
            if shown < len(crit):
                self.assertIn("More on the page: %d critical" % (len(crit) - shown), txt)
            rows = cdp.js("[...document.querySelectorAll('.a-wall-row')].filter(r => !r.hidden).length")
            self.assertGreaterEqual(rows, 3, centers)
            left = len(doc["causes"]) - rows
            more = cdp.js("document.querySelector('.a-wall-more').innerText")
            self.assertEqual(sum(int(n) for n in re.findall(r"\d+", more)), left, more)
            # a browser with its own bars leaves less: fewer rows, still no scrolling, the rest counted
            cdp.set_viewport(1920, 940)
            self.assertTrue(cdp.wait_js("document.documentElement.scrollHeight <= 940", timeout=5), centers)
            less = cdp.js("[...document.querySelectorAll('.a-wall-row')].filter(r => !r.hidden).length")
            more = cdp.js("document.querySelector('.a-wall-more').innerText")
            self.assertLess(less, rows + 1)
            self.assertEqual(sum(int(n) for n in re.findall(r"\d+", more)), left + rows - less, more)
            # each hidden row under its own word
            pris = cdp.js("JSON.stringify([...document.querySelectorAll('.a-wall-row')].filter(r => !r.hidden).map(r => r.dataset.pri))")
            for pri, word in (("P1", "critical"), ("P2", "warning"), ("P3", "housekeeping")):
                n = sum(c["pri"] == pri for c in doc["causes"]) - json.loads(pris).count(pri)
                self.assertEqual(int((re.search(r"(\d+) " + word, more) or [0, 0])[1]), n, (pri, more))
            cdp.set_viewport(1920, 1080)

    def test_wall_counts_a_hidden_housekeeping_row_as_housekeeping(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        doc = self._full_doc()
        down = [c for c in doc["causes"] if c["pri"] == "P1"][:1]
        doc["causes"] = down + [dict(down[0], id="p3-%d" % n, key="p3-%d" % n, pri="P3", sev="info", kind="capacity", obj_kind="aggr", title="aggr%d: watch" % n)
                                for n in range(4)]
        import ops_glance
        doc["tv"] = ops_glance.tv_rows(doc["causes"])
        state = {"doc": doc, "fail_ops": False, "got_304": False, "actions": [], "cn": ADMIN_CN}
        base_url, _tmp = self._start_server(state)
        cdp = rf.CdpClient(browser, width=1920, height=900)
        self.addCleanup(cdp.close)
        cdp.set_viewport(1920, 860)
        cdp.go(base_url + "/portal/ops?freeze=1&wall=1")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.a-wall-row').length === 5", timeout=15))
        hidden = cdp.js("document.querySelectorAll('.a-wall-row[hidden]').length")
        self.assertGreater(hidden, 0)
        self.assertEqual(cdp.js("document.querySelector('.a-wall-more').textContent"), "More on the page: %d housekeeping" % hidden)
        self.assertEqual(cdp.js("document.querySelector('.a-wall-row').hidden"), False)

    def test_netapp_only_reader_gets_the_netapp_gauges(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        doc = self._full_doc()
        state = {"doc": doc, "fail_ops": False, "got_304": False, "actions": [], "cn": ADMIN_CN, "env": {"PORTAL_OPERATIONS": "0"}}
        base_url, _tmp = self._start_server(state)
        cdp = rf.CdpClient(browser, width=1280, height=900)
        self.addCleanup(cdp.close)
        cdp.go(base_url + "/portal/netapp?freeze=1")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.gl-gauge').length > 0", timeout=15), cdp.js("document.body.innerText.slice(0, 600)"))
        self.assertEqual(set(self._gauges(cdp)), {"aggr", "disks", "takeover", "copies"})
        self.assertEqual(check_no_overflow(cdp, 1280), [])
        if os.environ.get("GLANCE_SHOTS"):
            cdp.screenshot(os.path.join(os.environ["GLANCE_SHOTS"], "netapp-only-1280-light.png"))

    def test_help_links_exist_and_the_guide_fits_the_problem(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        doc = self._full_doc()
        first = dict(doc["causes"][0], id="c-unread", key="vc_services:c-unread", kind="vc_services", title="na-example-01 cannot be read", not_read=True)
        other = dict(doc["causes"][0], id="c-version", key="drift:c-version", kind="drift", title="na-example-01 runs another ONTAP version")
        doc["causes"] = [first, other] + doc["causes"]
        base_url, _tmp = self._start_server({"doc": doc, "fail_ops": False, "got_304": False, "actions": [], "cn": ADMIN_CN})
        cdp = rf.CdpClient(browser, width=1280, height=900)
        self.addCleanup(cdp.close)

        def panel(route):
            cdp.go("about:blank")
            cdp.go(base_url + "/portal/ops?freeze=1#overview/" + route)
            self.assertTrue(cdp.wait_js("!!document.querySelector('.gl-sheet .gl-guide-inner')", timeout=15), cdp.js("document.body.innerText.slice(0, 600)"))
            return cdp.js("document.querySelector('.gl-sheet').textContent")

        text = panel("cause/c-unread")
        self.assertIn("could not read this system", text)
        self.assertNotIn("5480", text)
        text = panel("cause/c-version")
        self.assertIn("ONTAP version", text)
        self.assertNotIn("ESXi build", text)
        panel("help/help")
        links = json.loads(cdp.js("JSON.stringify(Array.from(document.querySelectorAll('.gl-help-links a')).map(function (a) { return a.getAttribute('href'); }))"))
        with open(os.path.join(ROOT, "docs", "portal_docs_index.yml"), encoding="utf-8") as f:
            docs = yaml.safe_load(f)
        docs = docs if isinstance(docs, list) else next(v for v in docs.values() if isinstance(v, list))
        known = {"/portal/docs/" + d["slug"] for d in docs} | {"/portal/docs/pdf/" + d["pdf"] for d in docs if d.get("pdf")}
        self.assertEqual(links, ["/portal/docs/vi-monitoring-sop",
                                 "/portal/docs/pdf/Site-Automation-VI-Monitoring-SOP.pdf"])
        self.assertLessEqual(set(links), known)
        self.assertEqual(check_no_overflow(cdp, 1280), [])
        if os.environ.get("GLANCE_SHOTS"):
            cdp.screenshot(os.path.join(os.environ["GLANCE_SHOTS"], "help-1280-light.png"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
