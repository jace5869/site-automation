#!/usr/bin/env python3
"""1.194.0: team-shared pins on the VI & NetApp page (store, rights, and Chrome E2E)."""
import copy
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FILES = os.path.join(ROOT, "roles", "site_portal_stack", "files")
for p in (HERE, FILES, os.path.join(ROOT, "plugins", "module_utils"), os.path.join(ROOT, "plugins", "filter")):
    if p not in sys.path:
        sys.path.insert(0, p)

import ops_glance  # noqa: E402
import ops_model  # noqa: E402
import ops_pins  # noqa: E402
import portal_access  # noqa: E402
import render_field_148 as rf  # noqa: E402
import site_portal as sp  # noqa: E402
import test_portal_template_grants_1590 as tgrant  # noqa: E402

ADMIN = tgrant.ADMIN
ALICE = tgrant.ALICE
BOB = tgrant.BOB
ALICE_GUID = tgrant.ALICE_GUID
BOB_GUID = tgrant.BOB_GUID
VIEWER = "CAROL.READER.C.1234567899"

OVERFLOW_JS = r"""((w)=>{
  const out=[];
  if (document.documentElement.scrollWidth > w + 1) out.push('doc:'+document.documentElement.scrollWidth+'/'+w);
  document.querySelectorAll('#vi-netapp .gl-card, #vi-netapp .gl-tbl, #vi-netapp .pc-store, #vi-netapp .pc-pins, #vi-netapp .pc-list, #vi-netapp .vp-roll .gl-cause-title, #vi-netapp .pc-count small').forEach(e=>{
    if (!e.offsetWidth) return;
    if (e.scrollWidth > e.clientWidth + 2) out.push((e.tagName+'.'+(e.className||'')).slice(0,40)+':'+e.scrollWidth+'/'+e.clientWidth);
  });
  return out.slice(0,8);
})"""

CLIP_NUM_JS = r"""(()=>{
  const out=[];
  document.querySelectorAll('#vi-netapp td.num, #vi-netapp .pc-pct').forEach(e=>{
    if (!e.offsetWidth) return;
    const cs = getComputedStyle(e);
    if (e.scrollWidth > e.clientWidth + 1 && cs.overflow !== 'visible') out.push(e.className+':'+e.textContent.trim().slice(0,24));
  });
  return out.slice(0,5);
})()"""


def make_large_ops_doc(crit_vols=4, now=1798448400.0):
    """Build deterministic placeholder VI & NetApp model: 2 centers, 3 clusters (na-siteb-02 unread),
    14 aggregates, 240 volumes (23 warn, `crit_vols` crit), 6 datastores."""
    sites = [("SITEA", "Main campus", "sitea-vc01.corp.example.mil", "na-sitea-01"),
             ("SITEB", "North annex", "siteb-vc01.corp.example.mil", "na-siteb-01")]
    aggrs = []
    for i in range(14):
        if i < 7:
            site, cl, node = "SITEA", "na-sitea-01", "na-sitea-01" + ("a" if i % 2 == 0 else "b")
        elif i < 11:
            site, cl, node = "SITEB", "na-siteb-01", "na-siteb-01" + ("a" if i % 2 == 0 else "b")
        else:
            site, cl, node = "SITEB", "na-siteb-02", "na-siteb-02a"
        stale = (cl == "na-siteb-02")
        pct = 97.0 if i == 0 else (87.0 if i == 7 else round(42.0 + (i * 2.5) % 35, 1))
        sev = "unknown" if stale else ("crit" if pct >= 90 else "warn" if pct >= 85 else "ok")
        name = "aggr%d_%s_%s" % ((i % 7) + 1, site.lower(), "a" if i % 2 == 0 else "b")
        if stale:
            name = "aggr%d_siteb02_%s" % (i - 10, "vault" if i == 13 else "a")
        aggrs.append({
            "id": "%s:%s" % (cl, name),
            "name": name, "cluster": cl, "node": node, "site": site,
            "pct": pct, "warn": 85, "crit": 90, "expand_max_pct": 95,
            "sev": sev, "stale": stale, "stale_label": "last read 3h 12m ago" if stale else "",
            "days": None if stale else (8 if pct >= 90 else 180 + i * 5),
            "days_text": "\u2014" if stale else ("8d" if pct >= 90 else "%dd" % (180 + i * 5)),
            "free_text": "Unknown" if stale else ("1.1 TB" if pct >= 90 else "%.1f TB" % (18.0 - i * 0.4)),
            "size_text": "32 TB", "cap_text": "32 TB",
            "ds_count": 1 if i < 4 else 0, "vm_count": 6 if i < 4 else 0,
            "ask_key": "ag-%d" % i,
        })

    svms_a = ["svm_sitea_vi", "svm_sitea_cif", "svm_sitea_app"]
    svms_b = ["svm_siteb_nas", "svm_siteb_sql"]
    vols = []
    # Deterministic distribution: `crit_vols` critical, 23 warning, rest ok / unread (on na-siteb-02)
    for idx in range(240):
        ag = aggrs[idx % len(aggrs)]
        cl = ag["cluster"]
        site = ag["site"]
        svm = (svms_a if site == "SITEA" else svms_b)[idx % (3 if site == "SITEA" else 2)]
        stale = ag["stale"]
        if idx < crit_vols and not stale:
            pct = round(92.0 + (idx % 6), 1)
            sev = "crit"
            days, dtxt = 5 + idx, "%dd" % (5 + idx)
        elif idx >= crit_vols and idx < crit_vols + 23 and not stale:
            pct = round(85.1 + (idx % 45) * 0.1, 1)
            sev = "warn"
            days, dtxt = 22 + (idx % 20), "%dd" % (22 + (idx % 20))
        elif stale:
            pct = round(50.0 + (idx % 20), 1)
            sev = "unknown"
            days, dtxt = None, "\u2014"
        else:
            pct = round(25.0 + (idx % 48), 1)
            sev = "ok"
            days, dtxt = 240 + (idx % 100), "%dd" % (240 + (idx % 100))
        if idx == 0:
            vname = "vol_sitea_finance_core01"
        elif idx == 1:
            vname = "vol_sitea_outbound_msg01"
        elif idx == 2:
            vname = "vol_siteb_backup_staging_long_term_retention_2024"
        elif idx == 3:
            vname = "vol_sitea_finance_reports02"
        else:
            vname = "vol_%s_%s_%03d" % (site.lower(), "finance" if idx % 17 == 0 else "data", idx)
        vid = "%s:%s:%s" % (cl, svm, vname)
        vols.append({
            "id": vid, "name": vname, "svm": svm, "cluster": cl,
            "aggr": ag["name"], "aggr_id": ag["id"], "site": site,
            "proto": "NFS", "pct": pct, "warn": 85, "crit": 90,
            "sev": sev, "stale": stale, "stale_label": "last read 3h 12m ago" if stale else "",
            "days": days, "days_text": dtxt,
            "free_text": "Unknown" if stale else ("%.1f TB" % max(0.2, (100 - pct) * 0.08)),
            "size_text": "8 TB", "cap_text": "8 TB",
            "snap_pct": None if stale else 18.0, "snap_reserve": 5, "snap_sev": "ok",
            "ds_names": ["DS-SITEA-SQL01"] if idx == 0 else [], "ds_ids": ["ds-a1"] if idx == 0 else [],
            "vm_count": 4 if idx == 0 else 0, "p1_count": 1 if idx == 0 else 0,
            "ask_key": "vol-%d" % idx,
        })

    # Make sure exactly `crit_vols` non-stale crit and 23 non-stale warn even if modulo landed on na-siteb-02.
    live_vols = [v for v in vols if not v["stale"]]
    for i, v in enumerate(live_vols):
        if i < crit_vols:
            v.update(pct=round(92.0 + (i % 6), 1), sev="crit", days=5 + i, days_text="%dd" % (5 + i))
        elif i < crit_vols + 23:
            v.update(pct=round(85.2 + (i % 40) * 0.1, 1), sev="warn", days=20 + (i % 25), days_text="%dd" % (20 + (i % 25)))
        else:
            v.update(pct=round(25.0 + (i % 48), 1), sev="ok", days=240 + (i % 100), days_text="%dd" % (240 + (i % 100)))

    dss = []
    for i in range(6):
        site, _, vc, _ = sites[i % 2]
        pct = 96.0 if i == 0 else 54.0 + i * 3
        name = "DS-%s-SQL01" % site if i < 2 else "DS-%s-APP%02d" % (site, i)
        dss.append({
            "id": "ds-%d" % i, "name": name, "site": site, "vc": vc, "type": "NFS41",
            "accessible": True, "used_pct": pct, "warn": 85, "crit": 95,
            "sev": "crit" if pct >= 95 else "warn" if pct >= 85 else "ok",
            "days_text": "12d" if i == 0 else "240d", "days_sev": "warn" if i == 0 else "ok",
            "cap_text": "10 TB", "free_text": "%.1f TB" % ((100 - pct) * 0.1), "size_text": "10 TB",
            "vm_count": 6, "p1_count": 1 if i == 0 else 0,
            "vol_name": vols[0]["name"] if i == 0 else "", "vol_id": vols[0]["id"] if i == 0 else "",
            "aggr_name": aggrs[0]["name"] if i == 0 else "", "aggr_id": aggrs[0]["id"] if i == 0 else "",
            "hosts": ["sitea-esx01.corp.example.mil" if site == "SITEA" else "siteb-esx01.corp.example.mil"],
            "backed_by": {"matched": i == 0, "cluster": "na-sitea-01" if i == 0 else ""},
            "ask_key": "ds-%d" % i, "vms": [],
        })

    alerts = [
        {"id": "a-host", "key": "a-host", "source": "vcenter", "object_id": "vc-a:esx07",
         "condition": "host_down", "pri": "P1", "site": "SITEA", "asset": "sitea-esx07",
         "title": "sitea-esx07 is down", "desc": "Host not responding", "age": "1h 30m", "since": now - 5400},
        {"id": "a-aggr", "key": "a-aggr", "source": "ontap", "object_id": aggrs[0]["id"],
         "condition": "aggr_capacity", "pri": "P1", "site": "SITEA", "asset": aggrs[0]["name"],
         "title": aggrs[0]["name"] + " 97% full", "desc": "Aggregate near limit", "age": "2d", "since": now - 172800},
        {"id": "a-p2-ha", "key": "a-p2-ha", "source": "ontap", "object_id": "na-siteb-01:na-siteb-01b",
         "condition": "node_health", "pri": "P2", "site": "SITEB", "asset": "na-siteb-01b",
         "title": "na-siteb-01b cannot take over", "desc": "HA off", "age": "3h", "since": now - 10800},
        {"id": "a-p3-m", "key": "a-p3-m", "source": "vcenter", "object_id": "vc-a:esx05",
         "condition": "maint", "pri": "P3", "site": "SITEA", "asset": "sitea-esx05",
         "title": "sitea-esx05 maintenance", "desc": "Planned work", "age": "4h", "since": now - 14400},
    ]
    for v in live_vols:
        if v["sev"] in ("crit", "warn"):
            alerts.append({
                "id": "av-" + v["id"], "key": "av-" + v["id"], "source": "ontap",
                "object_id": v["id"], "condition": "vol_health",
                "pri": "P1" if v["sev"] == "crit" else "P2",
                "site": v["site"], "asset": v["name"],
                "title": "%s at %.0f%%" % (v["name"], v["pct"]), "desc": "Volume at or over limit",
                "age": "1h", "since": now - 3600,
            })

    doc = {
        "model_version": 1, "now": now, "as_of": "2026-12-28 09:20 CET",
        "zone": "Europe/Berlin", "enclave": "SITEA-UNCLASS",
        "unmanage_flag_hours": 8.0, "has_no_site": False,
        "centers": [{"code": c, "place": p, "vcenter": vc, "netapp": na} for c, p, vc, na in sites],
        "summary": {
            "hosts_total": 4, "hosts_online": 3, "hosts_down": 1, "hosts_maint": 0,
            "clusters": 2, "datastores": len(dss), "aggregates": len(aggrs), "volumes": len(vols),
            "orphaned_vms": 0, "host_alarms": 0, "hosts_unmanaged": 0,
        },
        "alerts": {"items": alerts,
                   "p1": [a for a in alerts if a["pri"] == "P1"],
                   "p2": [a for a in alerts if a["pri"] == "P2"],
                   "p3": [a for a in alerts if a["pri"] == "P3"]},
        "vcenters": [
            {"id": "vc-a", "name": "sitea-vc01.corp.example.mil", "short": "sitea-vc01", "site": "SITEA",
             "state": "ok", "up": True, "fresh": "ok", "version": "8.0.2", "build": "23305546",
             "age_text": "0m ago", "cert_days": 120, "cert_state": "ok",
             "clusters": [{"id": "cl-a", "name": "SITEA-PROD", "hosts": [
                 {"id": "vc-a:esx07", "name": "sitea-esx07.corp.example.mil", "short": "sitea-esx07", "site": "SITEA", "cluster": "SITEA-PROD", "vc": "sitea-vc01.corp.example.mil", "state": "down", "cpu": None, "mem": None, "vm_count": 0, "vms": []},
                 {"id": "vc-a:esx01", "name": "sitea-esx01.corp.example.mil", "short": "sitea-esx01", "site": "SITEA", "cluster": "SITEA-PROD", "vc": "sitea-vc01.corp.example.mil", "state": "ok", "cpu": 40.0, "mem": 50.0, "vm_count": 0, "vms": []},
                 {"id": "vc-a:esx05", "name": "sitea-esx05.corp.example.mil", "short": "sitea-esx05", "site": "SITEA", "cluster": "SITEA-PROD", "vc": "sitea-vc01.corp.example.mil", "state": "maint", "cpu": 10.0, "mem": 10.0, "vm_count": 0, "vms": []},
             ]}]},
            {"id": "vc-b", "name": "siteb-vc01.corp.example.mil", "short": "siteb-vc01", "site": "SITEB",
             "state": "ok", "up": True, "fresh": "ok", "version": "8.0.2", "build": "23305546",
             "age_text": "0m ago", "cert_days": 200, "cert_state": "ok",
             "clusters": [{"id": "cl-b", "name": "SITEB-PROD", "hosts": [
                 {"id": "vc-b:esx01", "name": "siteb-esx01.corp.example.mil", "short": "siteb-esx01", "site": "SITEB", "cluster": "SITEB-PROD", "vc": "siteb-vc01.corp.example.mil", "state": "ok", "cpu": 30.0, "mem": 40.0, "vm_count": 0, "vms": []},
             ]}]},
        ],
        "vmware": {
            "ds_warn": 85, "ds_crit": 95, "limits": {"cpu": [80, 92], "mem": [85, 95], "lat": [15, 25]},
            "clusters": [
                {"id": "cl-a", "name": "SITEA-PROD", "site": "SITEA", "vc": "sitea-vc01.corp.example.mil", "sev": "crit", "ha": True, "n_plus_one": False, "hosts_total": 3, "hosts_online": 1, "hosts_down": 1, "hosts_maint": 1},
                {"id": "cl-b", "name": "SITEB-PROD", "site": "SITEB", "vc": "siteb-vc01.corp.example.mil", "sev": "ok", "ha": True, "n_plus_one": True, "hosts_total": 1, "hosts_online": 1, "hosts_down": 0, "hosts_maint": 0},
            ],
        },
        "datastores": dss,
        "netapp": {
            "configured": True, "source": "live", "aggr_warn": 85, "aggr_crit": 90, "aggr_max_pct": 95,
            "vol_warn": 85, "vol_crit": 90, "expand_url": "/portal/actions/netapp_expand", "expand_label": "Expand volume",
            "aggregates": aggrs, "volumes": vols, "snapmirror": [],
            "nodes": [
                {"node": "na-sitea-01a", "cluster": "na-sitea-01", "site": "SITEA", "state": "up", "takeover_ok": True, "takeover": "Possible", "sev": "ok"},
                {"node": "na-siteb-01b", "cluster": "na-siteb-01", "site": "SITEB", "state": "up", "takeover_ok": False, "takeover": "Not possible", "partner": "na-siteb-01a", "sev": "warn"},
            ],
            "disks": {"available": True, "min_spares": 2, "rows": [], "errors": []},
            "ems": {"available": True, "rows": [], "counts": {"events": 0, "hours": 24}, "errors": []},
            "perf": {"available": False, "rows": [], "errors": []},
            "versions": [{"cluster": "na-sitea-01", "site": "SITEA", "version": "9.14.1P6", "drift": False, "sev": "ok"}],
            "version_baseline": "9.14.1P6",
        },
        "feeds": [
            {"key": "vc:a", "name": "vCenter sitea-vc01", "kind": "vcenter", "site": "SITEA", "state": "ok", "fresh": "ok", "age_s": 10, "age_text": "0m ago"},
            {"key": "vc:b", "name": "vCenter siteb-vc01", "kind": "vcenter", "site": "SITEB", "state": "ok", "fresh": "ok", "age_s": 10, "age_text": "0m ago"},
            {"key": "na:a", "name": "ONTAP na-sitea-01", "kind": "ontap", "site": "SITEA", "state": "ok", "fresh": "ok", "age_s": 15, "age_text": "0m ago"},
            {"key": "na:b1", "name": "ONTAP na-siteb-01", "kind": "ontap", "site": "SITEB", "state": "ok", "fresh": "ok", "age_s": 15, "age_text": "0m ago"},
            {"key": "na:b2", "name": "ONTAP na-siteb-02", "kind": "ontap", "site": "SITEB", "state": "error", "fresh": "late", "age_s": 11520, "age_text": "3h 12m ago", "why": "timeout"},
        ],
        "me": {"user": ADMIN, "can_run": False, "can_pin": True, "access_contact": "Team Ops", "actions_enabled": False, "is_admin": True, "can_feedback": True, "templates": {}},
    }
    doc.update(ops_glance.build_glance(doc))
    return doc


class FakeLog:
    def __init__(self):
        self.events = []
        self.lock = threading.Lock()

    def add(self, rec):
        with self.lock:
            self.events.append(dict(rec))

    def read(self, event=None, limit=200):
        with self.lock:
            rows = [e for e in self.events if event is None or e.get("event") == event]
            return rows[-limit:]


class PinStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ops-pins-store-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.now = 1798448400.0
        self.log = FakeLog()
        self.store = ops_pins.PinStore(self.tmp, log=self.log, now_fn=lambda: self.now)
        self.doc = make_large_ops_doc(now=self.now)
        self.inv = ops_pins.inventory_from_ops_doc(self.doc)

    def _keys(self, kind=None):
        return [k for k in self.inv if kind is None or k[0] == kind]

    def test_add_spoof_ignored_and_unknown_refused(self):
        k = self._keys("aggr")[0]
        res = self.store.change(ALICE, {
            "op": "add",
            "items": [{"kind": k[0], "id": k[1], "name": "EVIL", "site": "BAD", "cluster": "FAKE", "last": {"pct": 1}}],
        }, self.inv)
        self.assertEqual(res["revision"], 1)
        p = res["pins"][0]
        self.assertEqual((p["name"], p["site"], p["cluster"]), (self.inv[k]["name"], self.inv[k]["site"], self.inv[k]["cluster"]))
        self.assertEqual(p["by"], ALICE)
        self.assertEqual(p["last"]["pct"], self.inv[k]["pct"])
        self.assertEqual(self.log.read("ops_pins_changed")[-1]["op"], "add")
        with self.assertRaises(ValueError):
            self.store.change(ALICE, {"op": "add", "items": [{"kind": "vol", "id": "does:not:exist"}]}, self.inv)

    def test_limit_40_refused(self):
        ks = self._keys("vol")[:41]
        res = self.store.change(ALICE, {"op": "add", "items": [{"kind": k[0], "id": k[1]} for k in ks[:40]]}, self.inv)
        self.assertEqual(len(res["pins"]), 40)
        with self.assertRaisesRegex(ValueError, "40 pins"):
            self.store.change(ALICE, {"op": "add", "items": [{"kind": ks[40][0], "id": ks[40][1]}]}, self.inv)
        self.assertEqual(len(self.store.read()["pins"]), 40)

    def test_concurrent_writers_both_preserved(self):
        ks = self._keys("vol")[:20]
        errs = []

        def worker(actor, batch):
            try:
                for k in batch:
                    self.store.change(actor, {"op": "add", "items": [{"kind": k[0], "id": k[1]}]}, self.inv)
            except Exception as exc:  # noqa: BLE001
                errs.append(exc)

        t1 = threading.Thread(target=worker, args=(ALICE, ks[:10]))
        t2 = threading.Thread(target=worker, args=(BOB, ks[10:20]))
        t1.start(); t2.start(); t1.join(); t2.join()
        self.assertEqual(errs, [])
        got = self.store.read()
        self.assertEqual(len(got["pins"]), 20)
        self.assertEqual(got["revision"], 20)

    def test_damaged_file_fails_closed_and_untouched(self):
        path = os.path.join(self.tmp, "ops-pins.json")
        bad_bytes = b"{corrupt json"
        with open(path, "wb") as fh:
            fh.write(bad_bytes)
        rd = self.store.read()
        self.assertEqual(rd["pins"], [])
        self.assertIn("SA-OPS-06", rd["error"])
        with self.assertRaises(ops_pins.PinStoreDamagedError):
            self.store.change(ALICE, {"op": "add", "items": [{"kind": self._keys("aggr")[0][0], "id": self._keys("aggr")[0][1]}]}, self.inv)
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), bad_bytes)

    def test_oversized_number_is_damaged(self):
        for field in ("last_written_at", "revision"):
            doc = {"schema": 1, "revision": 0, "pins": [], field: 10 ** 400}
            with open(self.store.path, "w", encoding="utf-8") as fh:
                json.dump(doc, fh)
            self.assertIn("SA-OPS-06", self.store.read()["error"])

    def test_bad_schema_and_symlink_damaged(self):
        path = os.path.join(self.tmp, "ops-pins.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"schema": 99, "revision": 0, "pins": []}, fh)
        self.assertIn("SA-OPS-06", self.store.read()["error"])
        os.unlink(path)
        target = os.path.join(self.tmp, "other.json")
        with open(target, "w", encoding="utf-8") as fh:
            json.dump({"schema": 1, "revision": 0, "pins": []}, fh)
        os.symlink(target, path)
        self.assertIn("SA-OPS-06", self.store.read()["error"])

    def test_move_stale_revision_409_and_add_remove_merge(self):
        k1, k2, k3 = self._keys("vol")[:3]
        r1 = self.store.change(ALICE, {"op": "add", "items": [{"kind": k1[0], "id": k1[1]}, {"kind": k2[0], "id": k2[1]}]}, self.inv)
        # Bob adds k3 on newer revision
        r2 = self.store.change(BOB, {"op": "add", "items": [{"kind": k3[0], "id": k3[1]}]}, self.inv)
        self.assertEqual(r2["revision"], r1["revision"] + 1)
        # Alice tries move with stale revision r1 -> PinConflictError returning r2 list
        with self.assertRaises(ops_pins.PinConflictError) as ctx:
            self.store.change(ALICE, {
                "op": "move", "revision": r1["revision"],
                "item": {"kind": k1[0], "id": k1[1]}, "target": {"kind": k2[0], "id": k2[1]}, "after": True,
            }, self.inv)
        self.assertEqual(ctx.exception.revision, r2["revision"])
        self.assertEqual(len(ctx.exception.pins), 3)
        # Alice removes k1 with old revision -> merges cleanly, Bob's k3 kept
        r3 = self.store.change(ALICE, {"op": "remove", "revision": r1["revision"], "items": [{"kind": k1[0], "id": k1[1]}]}, self.inv)
        self.assertEqual([p["id"] for p in r3["pins"]], [k2[1], k3[1]])

    def test_undo_preserves_other_persons_later_pin(self):
        k1, k2, k3 = self._keys("vol")[:3]
        r1 = self.store.change(ALICE, {"op": "add", "items": [{"kind": k1[0], "id": k1[1]}, {"kind": k2[0], "id": k2[1]}]}, self.inv)
        # Alice removes k1, Bob adds k3 right after, Alice clicks Undo
        rm = self.store.change(ALICE, {"op": "remove", "items": [{"kind": k1[0], "id": k1[1]}]}, self.inv)
        self.store.change(BOB, {"op": "add", "items": [{"kind": k3[0], "id": k3[1]}]}, self.inv)
        restored = self.store.change(ALICE, {"op": "restore", "undo_id": rm["undo_id"]}, self.inv)
        self.assertEqual([p["id"] for p in restored["pins"]], [k1[1], k2[1], k3[1]])
        # Bob undoes his k3 add -> Alice's k1 & k2 stay
        # (test add-undo separately)
        add_bob = self.store.change(BOB, {"op": "add", "items": [{"kind": self._keys("ds")[0][0], "id": self._keys("ds")[0][1]}]}, self.inv)
        self.store.change(ALICE, {"op": "add", "items": [{"kind": self._keys("aggr")[0][0], "id": self._keys("aggr")[0][1]}]}, self.inv)
        undone = self.store.change(BOB, {"op": "restore", "undo_id": add_bob["undo_id"]}, self.inv)
        ids = [p["id"] for p in undone["pins"]]
        self.assertNotIn(self._keys("ds")[0][1], ids)
        self.assertIn(self._keys("aggr")[0][1], ids)
        self.assertIn(k1[1], ids)
        # Bob cannot consume Alice's undo token
        rm2 = self.store.change(ALICE, {"op": "remove", "items": [{"kind": k2[0], "id": k2[1]}]}, self.inv)
        with self.assertRaises(ValueError):
            self.store.change(BOB, {"op": "restore", "undo_id": rm2["undo_id"]}, self.inv)

    def test_undo_add_keeps_same_item_repinned_by_someone_else(self):
        items = [dict(kind=k, id=i) for k, i in self._keys("vol")[:2]]
        first = self.store.change(ALICE, {"op": "add", "items": items}, self.inv)
        self.store.change(BOB, {"op": "remove", "items": items[:1]}, self.inv)
        self.store.change(BOB, {"op": "add", "items": items[:1]}, self.inv)
        result = self.store.change(ALICE, {"op": "restore", "undo_id": first["undo_id"]}, self.inv)
        self.assertEqual([(p["id"], p["by"]) for p in result["pins"]], [(items[0]["id"], BOB)])

    def test_last_refresh_throttled_and_kept_when_unread(self):
        good_k = self._keys("aggr")[0]
        self.store.change(ALICE, {"op": "add", "items": [{"kind": good_k[0], "id": good_k[1]}]}, self.inv)
        rev0 = self.store.read()["revision"]
        # First refresh populates last_written_at from the good read
        inv2 = copy.deepcopy(self.inv)
        inv2[good_k]["pct"] = 99.0
        self.assertTrue(self.store.refresh_last(inv2, now=self.now))
        self.assertEqual(self.store.read()["pins"][0]["last"]["pct"], 99.0)
        # Within 15 min -> no write (throttled)
        inv2[good_k]["pct"] = 97.5
        self.now += 600
        self.assertFalse(self.store.refresh_last(inv2, now=self.now))
        self.assertEqual(self.store.read()["pins"][0]["last"]["pct"], 99.0)
        # After 15 min, unread cluster -> last kept unchanged
        self.now += 600
        inv2[good_k]["good"] = False
        inv2[good_k]["pct"] = None
        self.assertFalse(self.store.refresh_last(inv2, now=self.now))
        self.assertEqual(self.store.read()["pins"][0]["last"]["pct"], 99.0)
        # After another 15 min, good read -> updated WITHOUT bumping revision
        self.now += 1000
        inv2[good_k]["good"] = True
        inv2[good_k]["pct"] = 98.4
        inv2[good_k]["free"] = "0.5 TB"
        self.assertTrue(self.store.refresh_last(inv2, now=self.now))
        after = self.store.read()
        self.assertEqual(after["revision"], rev0)
        self.assertEqual(after["pins"][0]["last"]["pct"], 98.4)
        self.assertEqual(after["pins"][0]["last"]["free"], "0.5 TB")


class PinRightsTests(unittest.TestCase):
    setUp = tgrant.TemplateGrantTests.setUp
    http = tgrant.TemplateGrantTests.http

    def _save_access(self, changes, **fields):
        form = dict(
            op="access-save", changes=json.dumps(changes), object_guid=ALICE_GUID,
            target_type="person", subject=ALICE, reason="SITEA pin test", expiry="8h",
            revision=self.cfg.access.revision(*self.cfg.access.read()),
            revision_grants=self.cfg.grant_store.revision(),
        )
        form.update(fields)
        return self.http("/admin", form=form)

    def _seed_ops_doc(self):
        doc = make_large_ops_doc()
        ag = doc["netapp"]["aggregates"][0]
        return ag

    def test_locked_page_effective_view_after_pin_only(self):
        for role, value in (("mode", "locked"), ("pin", True)):
            self.assertEqual(self._save_access([dict(key="page_ops", role=role, value=value)])[0], 303)
        self.assertTrue(self.cfg.page_enforced("ops"))
        self.assertFalse(self.cfg.page_allowed(ALICE, "ops", "View"))
        st, body, _ = self._save_access([dict(key="page_ops", role="view", effective=True, value=True)])
        self.assertEqual(st, 303, body)
        self.assertTrue(self.cfg.page_allowed(ALICE, "ops", "View"))
        self.assertTrue(self.cfg.page_allowed(ALICE, "ops", "Pin"))

    def test_pin_right_traps_admin_blocked_expired_and_export(self):
        # Role name distinct from read/write
        self.assertEqual(portal_access.page_role("ops", "Pin"), "page_ops_pin")
        self.assertEqual(portal_access.page_role("ops", "View"), "page_ops_read")
        # Legacy Pin entry must NOT auto-lock VI & NetApp for everyone else
        self.assertEqual(portal_access.page_mode(self.cfg, "ops", {"ops": {"Pin": {"person": [ALICE], "group": []}}}), "open")
        self.assertFalse(self.cfg.page_enforced("ops"))
        # Existing /ops POSTs stay View, only POST /api/ops/pins asks for Pin
        self.assertEqual(portal_access.page_routes("/api/ops/pins", "POST"), [("ops", "Pin")])
        self.assertEqual(portal_access.page_routes("/api/ops/pins", "GET"), [("ops", "View")])
        self.assertEqual(portal_access.page_routes("/api/ops/feedback", "POST"), [("ops", "View")])
        self.assertEqual(portal_access.page_routes("/api/ops/action", "POST"), [("ops", "View")])
        self.assertEqual(portal_access.page_routes("/api/ops/groups", "POST"), [("ops", "View")])

        # Export / import round-trip keeps Pin section
        doc = dict(portal_access.empty(), portal_page_access={"ops": {"Pin": {"person": [ALICE], "group": []}}})
        ytxt = portal_access.yaml_text(doc)
        self.assertEqual(portal_access.parse_import(ytxt, {})["portal_page_access"]["ops"]["Pin"]["person"], [ALICE])

        # Pin WITHOUT View gives neither View nor Pin (ALICE is outside viewers)
        self.cfg.readers = [VIEWER]
        self.cfg.my_access = True
        st, body, _ = self._save_access([dict(key="page_ops", role="pin", value=True)])
        self.assertEqual(st, 303, body)
        self.cfg.grant_store.reload()
        self.assertFalse(self.cfg.page_allowed(ALICE, "ops", "View"))
        self.assertFalse(self.cfg.page_allowed(ALICE, "ops", "Pin"))
        self.assertEqual(self.http("/ops", ALICE)[0], 403)
        self.assertEqual(self.http("/api/ops/pins", ALICE, body={"op": "add", "items": []})[0], 403)

        # Grant View + Pin -> Alice may pin; reader without Pin gets 403 on POST /api/ops/pins
        st, body, _ = self._save_access([dict(key="page_ops", role="view", value=True)])
        self.assertEqual(st, 303, body)
        self.cfg.grant_store.reload()
        self.assertTrue(self.cfg.page_allowed(ALICE, "ops", "View"))
        self.assertTrue(self.cfg.page_allowed(ALICE, "ops", "Pin"))
        self.assertFalse(self.cfg.page_allowed(ALICE, "ops", "Hide"))
        self.assertEqual(self.http("/api/ops/hide", ALICE, body={"op": "set"})[0], 403)
        self.assertTrue(self.cfg.page_allowed(ADMIN, "ops", "Pin"))
        self.assertFalse(self.cfg.page_allowed(VIEWER, "ops", "Pin"))
        self.assertTrue(self.cfg.page_allowed(VIEWER, "ops", "View"))

        # Admin check + My access know Pin
        chk = json.loads(self.http("/api/admin/page-access?q=" + ALICE)[1])
        self.assertIn("Pin", chk["ops"])
        self.assertTrue(chk["ops"]["Pin"])
        my = json.loads(self.http("/api/access", ALICE)[1])["pages"]
        ops_p = next(p for p in my if p["label"] == "VI & NetApp")
        self.assertEqual(portal_access.PAGES["ops"]["levels"], ("View", "Pin", "Hide", "Sources"))
        self.assertEqual(ops_p["levels"], ["View", "Pin"])

        # Reader without Pin can still POST feedback, gets 403 on POST /api/ops/pins
        fb_code, _, _ = self.http("/api/ops/feedback", VIEWER, body={"item_id": "x", "item_type": "alert", "rating": "useful"})
        self.assertEqual(fb_code, 201)
        pin_code, pin_body, _ = self.http("/api/ops/pins", VIEWER, body={"op": "add", "items": [{"kind": "aggr", "id": "a:b"}]})
        self.assertEqual(pin_code, 403, pin_body)
        self.assertIn("Pin access", pin_body)

        # Access request accepts page_ops:pin
        req_code, req_body, _ = self.http("/api/access-requests", VIEWER, body={"item_kind": "page", "item_key": "page_ops:pin", "reason": "need to pin"})
        self.assertIn(req_code, (201, 503), req_body)  # 503 if template fixture has no access_requests db

        # Blocking Alice revokes both View and Pin
        st, body, _ = self._save_access([dict(key="page_ops", role="block", value=True)])
        self.assertEqual(st, 303, body)
        self.assertFalse(self.cfg.page_allowed(ALICE, "ops", "View"))
        self.assertFalse(self.cfg.page_allowed(ALICE, "ops", "Pin"))
        self._save_access([dict(key="page_ops", role="block", value=False)])

        # Expiry removes Pin right
        self.now += 8 * 3600 + 10
        self.cfg.grant_store.reload()
        self.assertFalse(self.cfg.page_allowed(ALICE, "ops", "Pin"))

    def test_glance_rollup_counts_match_rows(self):
        doc = make_large_ops_doc(crit_vols=4)
        # P1: host_down + aggr (absorbs its child crit vol) + 3 remaining crit vols = 5
        # P2: 23 warn vols (rolled up = 1) + node_ha = 2; P3: 1
        self.assertEqual(doc["counts"]["p1"], 5)
        self.assertEqual(doc["counts"]["p2"], 2)
        self.assertEqual(doc["counts"]["p3"], 1)
        # Verdict with only P2 mentions rolled-up volumes
        d2 = copy.deepcopy(doc)
        d2["alerts"]["items"] = [a for a in d2["alerts"]["items"] if a["pri"] != "P1"]
        for f in d2["feeds"]:
            f.update(state="ok", fresh="ok", age_s=10)
        for v in d2["netapp"]["volumes"]:
            if v["sev"] == "crit":
                v["sev"] = "ok"
            if v["stale"]:
                v["stale"] = False
                v["sev"] = "ok"
        for a in d2["netapp"]["aggregates"]:
            if a["stale"]:
                a["stale"] = False
                a["sev"] = "ok"
        d2.update(ops_glance.build_glance(d2))
        self.assertEqual(d2["counts"]["p2"], 2)
        self.assertIn("23 volumes at or over warn limit", d2["verdict"]["text"])


class PinPageTests(unittest.TestCase):
    def page(self, doc, check):
        # Exercise the page functions before boot, with no browser or sockets.
        with open(os.path.join(FILES, "static", "vi-netapp.js"), encoding="utf-8") as fh:
            source = fh.read().split("  /* ---------- boot ---------- */")[0]
        setup = """
        const assert = require('node:assert/strict');
        const window = {location:{}, addEventListener(){}};
        const node = () => ({children:[], style:{}, classList:{toggle(){}, add(){}, remove(){}, contains(){return false;}}, addEventListener(k,f){this[k]=f},
            appendChild(n){this.children.push(n)}, setAttribute(k,v){this[k]=v},
            getAttribute(k){return k==='data-pins-src' ? '/pins' : ''}});
        const document = {documentElement:node(), getElementById:node, createElement:node,
            createElementNS:node, createTextNode:textContent=>({textContent}), addEventListener(){}, querySelector(){}};
        const nodes = n => [n, ...(n.children || []).flatMap(nodes)];
        const text = n => nodes(n).map(x=>x.textContent).join('');
        """
        source += "\nST.data = " + json.dumps(doc) + ";\n" + check + "\n})();"
        subprocess.run(["node"], input=setup + source, text=True, check=True, timeout=10)

    def test_move_conflict_keeps_current_pins_visible(self):
        self.page({"me": {"can_pin": True}}, """
            const reply = {conflict:true, pins:[{kind:'vol',id:'v'}], revision:3, error:'Pins changed'};
            global.fetch = async () => ({status:409, text:async () => JSON.stringify(reply)});
            let messages = [];
            toast = msg => messages.push(msg);
            renderAll = () => {};
            pinPost({op:'move'});
            setImmediate(() => {
                assert.deepEqual(messages, ['Pins changed']);
                assert.equal(ST.pinsRev, 3);
                assert.deepEqual(pinList(), reply.pins);
                assert.ok(canPin());
            });
        """)

    def test_unmatched_volumes_have_rows(self):
        doc = make_large_ops_doc()
        na = doc["netapp"]
        na["volumes"] = na["volumes"][42:44]
        na["volumes"][0]["aggr_id"] = ""
        na["volumes"][1]["aggr_id"] = "missing"
        self.page(doc, """
            for (const q of ['', 'state=ok']) {
                vfRead(q);
                const list = vpStorageSection();
                assert.ok(text(list).includes('Aggregate not read'));
                assert.ok(text(list).includes('2 volumes'));
                assert.equal(nodes(list).filter(x=>x['data-vn-key']?.startsWith('pc:vol:')).length, 2);
            }
        """)

    def test_ems_inherited_names_are_plain_events(self):
        self.page(make_large_ops_doc(), """
            for (const ev of ['constructor', '__proto__']) {
                const row = emsList([{ev, n:3, texts:2, msg:'Example'}], true);
                assert.ok(text(row).includes(ev));
                assert.ok(text(row).includes('latest of 2 different texts'));
            }
        """)

    def test_rollup_only_counts_capacity_warnings(self):
        doc = make_large_ops_doc()
        for v, pct in zip(doc["netapp"]["volumes"][4:6], (50, 84.9)):
            v.update(pct=pct, reason="Snapshot reserve high")
        doc["netapp"]["volumes"][6]["pct"] = 85  # exactly at the limit counts, as in ops_model
        doc.update(ops_glance.build_glance(doc))
        rolled, other = ops_glance._warnings(doc["netapp"]["volumes"], doc["netapp"], doc["causes"])
        self.assertEqual(len(rolled), 19)
        self.assertEqual(len(other), 3)
        self.assertEqual(doc["counts"]["p2"], 4)
        self.assertEqual(doc["center_health"][0]["p2"], 3)
        self.assertEqual(sum("snapshot reserve high" in c["title"] for c in doc["causes"]), 2)
        self.page(doc, """
            const roll = volWarnRow();
            assert.ok(text(roll).includes('19 volumes at or over their warn limit'));
            assert.ok(text(vpOverSection([])).includes('At or over a limit'));
            assert.equal(VF_STATES.find(s=>s[0]==='over')[1], 'At or over a limit');
            assert.equal(ST.data.causes.filter(c=>c.pri==='P2' && !isRolledVolWarn(c)).length, 3);
            vfRead(parseHash(roll['data-go']).id);
            assert.equal(volsShown().length, 19);
            vfRead('state=warn');
            assert.equal(volsShown().length, 23);
            assert.ok(volsShown().filter(vpOverLimit).every(v=>v.pct>=v.warn));

            // Acked volume leaves both roll-up and its link.
            const w = volWarnCauses();
            w[0].ack = {who: 'op', when: '2026-12-28T09:00:00Z', note: 'working'};
            const rAck = volWarnRow();
            assert.ok(text(rAck).includes('18 volumes at or over their warn limit'));
            vfRead(parseHash(rAck['data-go']).id);
            assert.equal(volsShown().length, 18);

            // Hidden/ignored volume leaves both roll-up and its link.
            findVolId(w[1].obj_id).hx = {quiet: true};
            const rIgn = volWarnRow();
            assert.ok(text(rIgn).includes('17 volumes at or over their warn limit'));
            vfRead(parseHash(rIgn['data-go']).id);
            assert.equal(volsShown().length, 17);

            // Open P2 capacity cause on a volume marked crit (e.g. snapshot reserve overflow) stays in both.
            findVolId(w[2].obj_id).sev = 'crit';
            const rCrit = volWarnRow();
            assert.ok(text(rCrit).includes('17 volumes at or over their warn limit'));
            vfRead(parseHash(rCrit['data-go']).id);
            assert.equal(volsShown().length, 17);
            assert.ok(volsShown().some(v=>v.id===w[2].obj_id));
        """)

    def test_h4_prunes_undrawn_ticks_form_and_menu(self):
        doc = make_large_ops_doc()
        doc["me"] = {"can_hide": True, "can_pin": True, "access_contact": "Team Ops"}
        doc["hx"] = {"revision": 1, "n": {}}
        doc["causes"][0]["hide_policy"] = {"hide": "any"}
        self.page(doc, """
            const pane = el('div');
            pane.replaceChildren = () => { pane.children = []; };
            const origPatch = patchChildrenByKey;
            const origKey = keyParts;
            patchChildrenByKey = (cur, next) => { cur.children = next.children; };
            keyParts = () => {};
            HIDE_SRC = '/hide';
            let removedMenu = false;
            ATTN.ticks = Object.create(null);
            ATTN.ticks['ghost-grp'] = {'ghost-key': true};
            ATTN.ackForm = {formKey: 'row:ghost-key', keys: ['ghost-key'], label: 'Ghost', note: '', busy: false, err: '', openRev: 1};
            ATTN.menu = {parentNode: {removeChild() { removedMenu = true; }}};
            ATTN.menuKey = 'cause|ghost-key';
            ATTN.holdUntil = Date.now() + 60000;
            assert.equal(attnIsHeld(), true);
            renderOverview(pane);
            assert.equal(attnIsHeld(), false, 'H4: attnIsHeld() stayed true with undrawn tick/form/menu');
            assert.equal(Object.keys(ATTN.ticks).length, 0);
            assert.equal(ATTN.ackForm, null);
            assert.equal(ATTN.menu, null);
            assert.equal(removedMenu, true);
            assert.equal(ATTN.holdUntil, 0);
            // A tick on a drawn open group member survives; closing the group prunes it
            const vw = volWarnCauses();
            assert.ok(vw.length >= 2);
            ATTN.openGrps['volwarn'] = true;
            ATTN.ticks = Object.create(null);
            ATTN.ticks['volwarn'] = {[vw[0].key]: true, 'ghost-member': true};
            renderOverview(pane);
            assert.equal(attnIsHeld(), true, 'H4: live drawn tick should stay held');
            assert.deepEqual(Object.keys(ATTN.ticks['volwarn']), [vw[0].key]);
            ATTN.openGrps['volwarn'] = false;
            renderOverview(pane);
            assert.equal(attnIsHeld(), false, 'H4: closing group should prune its tick');
            assert.equal(Object.keys(ATTN.ticks).length, 0);
            patchChildrenByKey = origPatch;
            keyParts = origKey;
        """)

    def test_aggregate_details_link_all_grouped_critical_volumes(self):
        doc = make_large_ops_doc()
        vols = doc["netapp"]["volumes"]
        vols[1].update(aggr=vols[0]["aggr"], aggr_id=vols[0]["aggr_id"])
        vols.reverse()  # both critical members beyond the first three chain boxes
        doc.update(ops_glance.build_glance(doc))
        self.page(doc, """
            const c = ST.data.causes.find(c=>c.obj_kind==='aggr');
            const row = causeRow(c, {compact:true});
            assert.ok(text(row).includes('4 volumes'));
            let opened;
            openSheet = opts => opened = el('div', null, opts.body);
            nav = hash => detail(parseHash(hash), false);
            row.click();
            for (const v of ST.data.netapp.volumes.slice(-2))
                assert.ok(nodes(opened).some(x=>x.href==='#netapp/vol/'+encodeURIComponent(v.id)));
        """)

    def test_all_over_limit_volumes_accounted_once_in_needs_attention(self):
        cases = [
            ("crit4", make_large_ops_doc(crit_vols=4)),
            ("crit9", make_large_ops_doc(crit_vols=9)),
        ]
        doc_p2 = make_large_ops_doc(crit_vols=4)
        ag7 = doc_p2["netapp"]["aggregates"][7]  # 87% warn
        doc_p2["alerts"]["items"].append({
            "id": "a-aggr7", "key": "a-aggr7", "source": "ontap",
            "object_id": ag7["id"], "condition": "aggr_capacity", "pri": "P2",
            "site": ag7["site"], "asset": ag7["name"],
            "title": ag7["name"] + " 87% full", "desc": "Aggregate near limit",
            "age": "1d", "since": doc_p2["now"] - 86400,
        })
        doc_p2.update(ops_glance.build_glance(doc_p2))
        cases.append(("crit4_with_p2_aggr", doc_p2))

        for label, doc in cases:
            self.page(doc, """
                const seen = {};
                const addOnce = (id, where) => {
                    assert.ok(!seen[id], '%s: volume ' + id + ' appeared twice (' + seen[id] + ' and ' + where + ')');
                    seen[id] = where;
                };
                for (const c of ST.data.causes) {
                    if (!c.ack && c.kind === 'capacity' && c.obj_kind === 'vol' && c.pri === 'P1') {
                        addOnce(c.obj_id, 'p1-vol');
                    }
                    if (!c.ack && c.obj_kind === 'aggr') {
                        for (const v of groupedCriticalVolumes(c)) {
                            addOnce(v.id, 'aggr-' + c.pri + '-' + c.obj_name);
                        }
                    }
                }
                for (const c of volWarnCauses()) {
                    addOnce(c.obj_id, 'vol-warn-group');
                }
                vfRead('state=warn');
                const naWarn = volsShown().filter(v => vpOverLimit(v, 'vol')).map(v => v.id);
                vfRead('state=crit');
                const naCrit = volsShown().filter(v => vpOverLimit(v, 'vol')).map(v => v.id);
                const naAll = [...new Set([...naWarn, ...naCrit])].sort();
                const attnAll = Object.keys(seen).sort();
                assert.equal(attnAll.length, naWarn.length + naCrit.length, '%s: count mismatch attn=' + attnAll.length + ' warn=' + naWarn.length + ' crit=' + naCrit.length);
                assert.deepEqual(attnAll, naAll, '%s: volume set mismatch');
            """ % (label, label, label))

    def test_datastore_pin_full_vcenter_and_preview_names(self):
        for a, b, short in (("vc01.a.example.mil", "vc01.b.example.mil", "vc01"), ("192.0.2.1", "192.0.2.2", "192")):
            doc = make_large_ops_doc()
            ds = doc["datastores"][0]
            ds["vc"] = b
            pin = ops_pins.inventory_from_ops_doc(doc)[("ds", ds["id"])]
            self.assertEqual((pin["kind"], pin["id"], pin["cluster"]), ("ds", ds["id"], b))
            doc["datastores"] = []
            doc["vcenters"] = [dict(name=a, short=short, up=True, state="ok", fresh="ok")]
            doc["read"]["not_read"] = []
            self.page(doc, "const pin = %s;\n" % json.dumps(pin) + """
                const vc = ST.data.vcenters[0], b = pin.cluster;
                const view = cluster => pinView({...pin, cluster});
                assert.equal(view(b).word, 'Not read');
                assert.equal(view(b).cluster, vc.short==='192' ? b : vc.short);
                ST.data.vcenters.push({...vc, name:b, up:false});
                assert.equal(view(vc.short).word, 'Not read');
                ST.data.vcenters[1].up = true;
                ST.data.read.not_read.push({name:'vCenter '+b});
                assert.equal(view(vc.name).word, 'Not found');
                assert.equal(view(b).word, 'Not read');
                assert.equal(view(vc.short).word, 'Not read');
                ST.data.read.not_read = [];
                assert.equal(view(b).word, 'Not found');
                assert.equal(view(vc.short).word, 'Not read');       // a first label alone names no vCenter
            """)

    def test_missing_pin_requires_successful_cluster_read(self):
        doc = make_large_ops_doc()
        src = dict(kind="ontap", name="192.0.2.1", state="ok", at=doc["now"], snap={"cluster": "na-sitea-01"})
        doc["feeds"] = ops_model.build_ops_model({"sources": {"na:a": src}}, now=doc["now"])["feeds"]
        self.page(doc, """
            const word = (cluster, kind='vol') => pinView({kind,id:'missing',cluster}).word;
            assert.equal(word('na-absent'), 'Not read');
            assert.equal(word('na-siteb-02'), 'Not read');
            assert.equal(word('na-sitea-01'), 'Not found');
            assert.equal(word('missing', 'ds'), 'Not read');
            assert.equal(word(ST.data.vcenters[0].name, 'ds'), 'Not found');
            assert.equal(word(ST.data.vcenters[0].short, 'ds'), 'Not read');
            ST.data.feeds.find(f=>f.key==='na:a').read = false;
            assert.equal(word('na-sitea-01'), 'Not read');
        """)


class PinChromeE2ETests(unittest.TestCase):
    def _start_server(self, tmp, state, reader_mode=False):
        act_path = os.path.join(tmp, "actions.json")
        with open(act_path, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
        env = {
            "PORTAL_DATA": tmp, "PORTAL_REPORTS": tmp, "PORTAL_ACTIONS": act_path,
            "PORTAL_AAP_URL": "http://127.0.0.1:9", "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_PATH": "/portal/", "PORTAL_WALL": "1", "PORTAL_OPERATIONS": "1",
            "PORTAL_NETAPP": "1", "PORTAL_AD": "1", "PORTAL_SITE_MAP": "1",
            "PORTAL_WALL_TEST": "1", "PORTAL_TIME_ZONE": "Europe/Berlin",
            "PORTAL_ACCESS_CONTACT": "Team Ops",
            "PORTAL_ADMINS": json.dumps([ADMIN]),
            "PORTAL_READERS": json.dumps([ADMIN, VIEWER]),
            "PORTAL_OPS_GROUPS": "{}",
            "PORTAL_ACT_ENABLED": "0",
        }
        cfg = sp.Config(env)
        portal = sp.Portal(cfg, log=sp.Log(os.path.join(tmp, "log.jsonl")), cache_catalog=False, start_ad=False)
        ops_pin_store = ops_pins.PinStore(tmp, log=portal.log)
        handler = sp.make_handler(cfg, portal, os.path.join(FILES, "static"))
        srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        app_port = srv.server_address[1]
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        class Front(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _user(self):
                return VIEWER if state.get("reader") else ADMIN

            def _json(self, code, obj, extra=()):
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                for k, v in extra:
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                path = self.path.split("?", 1)[0]
                if path == "/portal/api/ops":
                    if state.get("delay_ops"):
                        time.sleep(state["delay_ops"])
                    doc = copy.deepcopy(state["doc"])
                    pdoc = ops_pin_store.read()
                    doc["pins"] = pdoc["pins"]
                    doc["pins_revision"] = pdoc["revision"]
                    doc["pins_error"] = pdoc["error"]
                    doc["me"]["can_pin"] = not state.get("reader")
                    doc["me"]["user"] = self._user()
                    doc["me"]["access_contact"] = "Team Ops"
                    etag = '"ops-%d-%d"' % (state["ver"], pdoc["revision"])
                    if self.headers.get("If-None-Match") == etag:
                        self.send_response(304)
                        self.send_header("ETag", etag)
                        self.end_headers()
                        return
                    return self._json(200, doc, [("ETag", etag)])
                if path == "/portal/api/ops/pins":
                    pdoc = ops_pin_store.read()
                    return self._json(200, {"pins": pdoc["pins"], "revision": pdoc["revision"],
                                            "can_pin": not state.get("reader"), "error": pdoc["error"]})
                if path == "/portal/api/ops/groups":
                    return self._json(200, {"rules": [], "groups": [], "revision": 0, "can_edit": False, "warnings": []})
                self._proxy(b"")

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n)
                path = self.path.split("?", 1)[0]
                if path == "/portal/api/ops/pins":
                    if state.get("reader"):
                        return self._json(403, {"error": portal_access.denied_message(cfg, "ops", "Pin")})
                    payload = json.loads(body.decode("utf-8") or "{}")
                    inv = ops_pins.inventory_from_ops_doc(state["doc"])
                    try:
                        out = ops_pin_store.change(self._user(), payload, inv)
                        return self._json(200, out)
                    except ops_pins.PinConflictError as exc:
                        return self._json(409, {"error": str(exc), "conflict": True, "pins": exc.pins, "revision": exc.revision})
                    except ops_pins.PinStoreDamagedError as exc:
                        return self._json(503, {"error": str(exc), "code": exc.code})
                    except ValueError as exc:
                        return self._json(400, {"error": str(exc)})
                self._proxy(body)

            def _proxy(self, body):
                hdrs = {"X-SSL-Client-Verify": "SUCCESS", "X-SSL-Client-S-DN": "CN=" + self._user()}
                for k in ("Content-Type", "X-Portal-Token", "Origin", "If-None-Match"):
                    if self.headers.get(k):
                        hdrs[k] = self.headers[k]
                upstream = self.path[7:] if self.path.startswith("/portal/") else self.path
                req = urllib.request.Request("http://127.0.0.1:%d%s" % (app_port, upstream),
                                             data=body if self.command == "POST" else None, headers=hdrs, method=self.command)
                try:
                    with urllib.request.urlopen(req, timeout=10) as resp:
                        raw = resp.read()
                        self.send_response(resp.status)
                        for k, v in resp.headers.items():
                            if k.lower() not in ("transfer-encoding", "connection", "content-length"):
                                self.send_header(k, v)
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                except urllib.error.HTTPError as exc:
                    raw = exc.read()
                    self.send_response(exc.code)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)

        front = ThreadingHTTPServer(("127.0.0.1", 0), Front)
        threading.Thread(target=front.serve_forever, daemon=True).start()
        self.addCleanup(front.server_close)
        self.addCleanup(front.shutdown)
        return "http://127.0.0.1:%d" % front.server_address[1], ops_pin_store

    def test_chrome_pins_full_flow_and_shots(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        try:
            socket.socket().close()
        except PermissionError:
            self.skipTest("DevTools sockets blocked by sandbox")

        tmp = tempfile.mkdtemp(prefix="ops-pins-e2e-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, tmp, True)
        doc4 = make_large_ops_doc(crit_vols=4)
        doc9 = make_large_ops_doc(crit_vols=9)
        state = {"doc": doc4, "ver": 1, "reader": False}
        base_url, store = self._start_server(tmp, state)
        shots = os.environ.get("PINS_SHOTS", "")
        if shots:
            os.makedirs(shots, exist_ok=True)

        cdp = rf.CdpClient(browser, width=1280, height=900)
        self.addCleanup(cdp.close)
        cdp.call("Runtime.enable")
        cdp.call("Log.enable")
        cdp.console_errors.clear()

        def snap(name):
            if shots:
                time.sleep(0.25)
                cdp.screenshot(os.path.join(shots, name))

        def check_layout(tag, w):
            ov = cdp.js("%s(%d)" % (OVERFLOW_JS, w))
            self.assertEqual(ov, [], "%s overflow: %s" % (tag, ov))
            clip = cdp.js(CLIP_NUM_JS)
            self.assertEqual(clip, [], "%s clipped nums: %s" % (tag, clip))

        def seed_pins(count, add_gone=False):
            pfile = store.path
            if os.path.exists(pfile):
                os.unlink(pfile)
            inv = ops_pins.inventory_from_ops_doc(state["doc"])
            keys = [("aggr", a["id"]) for a in state["doc"]["netapp"]["aggregates"][:2]] + \
                   [("ds", d["id"]) for d in state["doc"]["datastores"][:1]] + \
                   [("vol", v["id"]) for v in state["doc"]["netapp"]["volumes"]]
            pick = keys[:count]
            if pick:
                store.change(ADMIN, {"op": "add", "items": [{"kind": k, "id": i} for k, i in pick]}, inv)
            if add_gone:
                with open(pfile, encoding="utf-8") as fh:
                    d = json.load(fh)
                d["pins"].append({
                    "kind": "vol", "id": "na-sitea-01:svm_sitea_vi:vol_migration_old_2024",
                    "name": "vol_migration_old_2024", "site": "SITEA", "cluster": "na-sitea-01",
                    "by": "Alex Rivera", "at": "2026-12-10T09:00:00Z",
                    "last": {"at": "2026-12-14T09:00:00Z", "pct": 41.0, "free": "2.4 TB"},
                })
                d["revision"] += 1
                with open(pfile, "w", encoding="utf-8") as fh:
                    json.dump(d, fh)

        # Seed old per-browser key and confirm boot removes it.
        cdp.go(base_url + "/portal/ops?freeze=1#overview")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-vn-key=\"ov:pins\"]')", timeout=15))
        cdp.js("localStorage.setItem('sa.viglance.pins', '{\"x\":1}'); localStorage.setItem('site-report-theme', 'light');")
        cdp.call("Page.reload", ignoreCache=True)
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-vn-key=\"ov:pins\"]')", timeout=15))
        self.assertIsNone(cdp.js("localStorage.getItem('sa.viglance.pins')"))

        # Test 0, 3, 12, 40 pins at 1280 and 800
        for w in (1280, 800):
            cdp.set_viewport(w, 900)
            for count in (0, 3, 12, 40):
                seed_pins(count)
                state["ver"] += 1
                cdp.go(base_url + "/portal/ops?freeze=1#overview")
                cdp.call("Page.reload", ignoreCache=True)
                self.assertTrue(cdp.wait_js("!!document.querySelector('[data-vn-key=\"ov:pins\"]')", timeout=15))
                if count == 0:
                    self.assertTrue(cdp.js("!!document.querySelector('[data-vn-key=\"pc:empty\"] [data-go=\"#netapp\"]')"))
                elif count == 40:
                    self.assertEqual(cdp.js("document.querySelectorAll('[data-pin-item]').length"), 8)
                    cdp.js("document.querySelector('[data-fold-tog=\"pc:more\"]').click()")
                    self.assertEqual(cdp.js("document.querySelectorAll('[data-pin-item]').length"), 40)
                check_layout("%d-%dpins" % (w, count), w)

        # Capture Overview 1280 and 800 with 6 pins + 1 gone pin
        seed_pins(5, add_gone=True)
        state["ver"] += 1
        cdp.set_viewport(1280, 900)
        cdp.go(base_url + "/portal/ops?freeze=1#overview")
        cdp.call("Page.reload", ignoreCache=True)
        self.assertTrue(cdp.wait_js("document.querySelectorAll('[data-pin-item]').length === 6", timeout=15))
        self.assertIn("21 volumes at or over their warn limit", cdp.js("document.querySelector('.vp-roll').innerText"))
        self.assertIn("No longer on the NetApp", cdp.js("document.querySelector('[data-vn-key=\"ov:pins\"]').innerText"))
        check_layout("overview-1280", 1280)
        snap("overview-1280.png")

        # Unpin + 6s Undo + move down/up + drag + pin detail
        cdp.js("document.querySelector('[data-fold-tog=\"pc:arrange\"]').click()")
        vis_before = cdp.js("[...document.querySelectorAll('[data-pin-item]')].map(e=>e.getAttribute('data-pin-item'))")
        cdp.js("document.querySelector('[data-unpin=\"%s\"]').click()" % vis_before[1])
        self.assertTrue(cdp.wait_js("document.querySelectorAll('[data-pin-item]').length === 5", timeout=5))
        cdp.js("document.querySelector('.vp-undo button').click()")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('[data-pin-item]').length === 6", timeout=5))
        vis_after_undo = cdp.js("[...document.querySelectorAll('[data-pin-item]')].map(e=>e.getAttribute('data-pin-item'))")
        self.assertEqual(vis_after_undo, vis_before)

        cdp.js("document.querySelector('[data-pin-down=\"%s\"]').click()" % vis_before[0])
        self.assertTrue(cdp.wait_js("[...document.querySelectorAll('[data-pin-item]')].slice(0,2).map(e=>e.getAttribute('data-pin-item')).join(',') === %s" % json.dumps(vis_before[1] + "," + vis_before[0]), timeout=5))
        cdp.js("document.querySelector('[data-pin-up=\"%s\"]').click()" % vis_before[0])
        self.assertTrue(cdp.wait_js("[...document.querySelectorAll('[data-pin-item]')].slice(0,2).map(e=>e.getAttribute('data-pin-item')).join(',') === %s" % json.dumps(vis_before[0] + "," + vis_before[1]), timeout=5))

        # Drag 1st onto 3rd (after)
        cdp.js("""(()=>{const q=k=>document.querySelector('[data-pin-item="'+k+'"]'),a=q(%s),b=q(%s),dt=new DataTransfer(),r=b.getBoundingClientRect();
          const f=(n,t,x,y)=>t.dispatchEvent(new DragEvent(n,{bubbles:true,cancelable:true,dataTransfer:dt,clientX:x,clientY:y}));
          f('dragstart',a,0,0);f('dragover',b,r.right-3,r.bottom-3);f('drop',b,r.right-3,r.bottom-3);f('dragend',a,0,0)})()""" % (json.dumps(vis_before[0]), json.dumps(vis_before[2])))
        self.assertTrue(cdp.wait_js("[...document.querySelectorAll('[data-pin-item]')].slice(0,3).map(e=>e.getAttribute('data-pin-item')).join(',') === %s" % json.dumps(",".join([vis_before[1], vis_before[2], vis_before[0]])), timeout=5))

        # Gone pin detail
        cdp.js("document.querySelector('[data-pin-item$=\"vol_migration_old_2024\"] .pc-open').click()")
        self.assertTrue(cdp.wait_js("!document.querySelector('.gl-sheet').hidden && document.querySelector('.gl-sheet').innerText.includes('No longer on the NetApp')", timeout=5))
        cdp.js("history.back()")
        self.assertTrue(cdp.wait_js("document.querySelector('.gl-sheet').hidden", timeout=5))

        # Roll-up opens #netapp/list/state%3Dwarn%26capacity%3D1 & Back works
        cdp.js("document.querySelector('.vp-roll').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('[data-vf=state]') && document.querySelector('[data-vf=state]').value === 'warn'", timeout=5))
        self.assertIn("#netapp/list/", cdp.js("location.hash"))
        self.assertEqual(cdp.js("document.querySelectorAll('#vp-vols [data-pin^=\"vol|\"]').length"), 21)
        check_layout("netapp-warn-1280", 1280)
        cdp.js("history.back()")
        self.assertTrue(cdp.wait_js("location.hash === '#overview'", timeout=5))

        # NetApp tab screenshots (1280 & 800), search keeps focus, filters, ticks + Pin several
        cdp.set_viewport(1280, 900)
        cdp.js("document.querySelector('a.gl-tab[data-tab=\"netapp\"]').click()")
        self.assertTrue(cdp.wait_js("!!document.getElementById('vp-vols')", timeout=5))
        check_layout("netapp-1280", 1280)
        snap("netapp-1280.png")

        cdp.js("const q=document.getElementById('vp-q'); q.focus(); q.value='finance'; q.dispatchEvent(new Event('input',{bubbles:true}));")
        time.sleep(0.3)
        self.assertEqual(cdp.js("document.activeElement.id"), "vp-q")
        self.assertGreater(cdp.js("document.querySelectorAll('#vp-vols [data-pin^=\"vol|\"]').length"), 0)
        cdp.js("document.querySelector('[data-vf-clear]').click()")
        self.assertEqual(cdp.js("document.getElementById('vp-q').value"), "")

        # Ticks + refresh resilience (keeps open fold, ticks, scroll, focus, running drag)
        cdp.js("document.querySelector('[data-fold-tog=\"pc:over\"]').click()")
        ks = cdp.js("[...document.querySelectorAll('#vp-vols [data-tick^=\"vol|\"]')].filter(e=>{const b=document.querySelector('[data-pin=\"'+CSS.escape(e.getAttribute('data-tick'))+'\"]');return b&&b.getAttribute('aria-pressed')==='false'}).slice(0,3).map(e=>e.getAttribute('data-tick'))")
        self.assertEqual(len(ks), 3)
        for k in ks:
            cdp.js("document.querySelector('[data-tick=\"%s\"]').click()" % k)
        self.assertIn("Pin 3 to overview", cdp.js("document.querySelector('.vp-tickbar').innerText"))
        state["ver"] += 1
        state["delay_ops"] = 0.25
        cdp.js("Array.from(document.querySelectorAll('.gl-head-r button')).find(b => /More/.test(b.textContent)).click(); Array.from(document.querySelectorAll('.gl-menu:not([hidden]) button')).find(b => /Refresh now/.test(b.textContent)).click();")
        cdp.js("window.scrollTo(0, 140); document.getElementById('vp-q').focus();")
        self.assertTrue(cdp.wait_js("document.body.innerText.includes('Refreshed VI')", timeout=5))
        state["delay_ops"] = 0
        self.assertEqual(cdp.js("document.querySelector('[data-fold-tog=\"pc:over\"]').getAttribute('aria-expanded')"), "true")
        self.assertIn("Pin 3 to overview", cdp.js("document.querySelector('.vp-tickbar').innerText"))
        self.assertEqual(cdp.js("document.activeElement.id"), "vp-q")
        cdp.js("document.querySelector('[data-pin-ticked]').click()")
        self.assertTrue(cdp.wait_js("!document.querySelector('.vp-tickbar')", timeout=5))
        self.assertEqual(len(store.read()["pins"]), 9)

        # NetApp 800 & Overview 800 shots
        cdp.js("document.querySelectorAll('.gl-toast').forEach(e=>e.remove()); window.scrollTo(0, 0);")
        cdp.set_viewport(800, 900)
        check_layout("netapp-800", 800)
        snap("netapp-800.png")
        cdp.js("document.querySelector('a.gl-tab[data-tab=\"overview\"]').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-vn-key=\"ov:pins\"]')", timeout=5))
        cdp.js("const ab=document.querySelector('[data-fold-tog=\"pc:arrange\"][aria-expanded=\"true\"]'); if(ab) ab.click(); window.scrollTo(0, 0);")
        check_layout("overview-800", 800)
        snap("overview-800.png")

        # Running drag defers live refresh until dragend
        cdp.set_viewport(1280, 900)
        cdp.js("(()=>{const a=document.querySelector('[data-pin-item]'); a.dispatchEvent(new DragEvent('dragstart',{bubbles:true,cancelable:true,dataTransfer:new DataTransfer()}));})()")
        state["ver"] += 1
        state["doc"]["counts"]["p1"] = state["doc"]["counts"]["p1"]  # bump etag via ver
        cdp.js("Array.from(document.querySelectorAll('.gl-head-r button')).find(b => /More/.test(b.textContent)).click(); Array.from(document.querySelectorAll('.gl-menu:not([hidden]) button')).find(b => /Refresh now/.test(b.textContent)).click();")
        time.sleep(0.3)
        self.assertTrue(cdp.js("document.querySelector('[data-pin-item]').classList.contains('vp-dragging')"))
        cdp.js("document.querySelector('[data-pin-item]').dispatchEvent(new DragEvent('dragend',{bubbles:true}))")
        self.assertTrue(cdp.wait_js("document.body.innerText.includes('Refreshed VI')", timeout=5))

        # 9 critical volumes grouped by center (vols[0] absorbed into aggr1_sitea_a -> 6 SITEA + 2 SITEB)
        state["doc"] = doc9
        state["ver"] += 1
        cdp.set_viewport(1280, 900)
        cdp.call("Page.reload", ignoreCache=True)
        self.assertTrue(cdp.wait_js(
            "document.querySelectorAll('.attn-grp.s-crit').length === 2 && "
            "document.querySelector('main').innerText.includes('6 volumes nearly full in SITEA') && "
            "document.querySelector('main').innerText.includes('2 volumes nearly full in SITEB')",
            timeout=10,
        ))
        self.assertEqual(cdp.js("[...document.querySelectorAll('.attn-grp.s-crit .attn-cnt')].map(e=>e.textContent)"), ["6", "2"])
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-grp.s-crit .attn-tbl').length"), 0)
        check_layout("crit9-1280", 1280)
        cdp.js("document.querySelector('.attn-grp.s-crit .attn-gtoggle').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.attn-grp.s-crit.open .attn-tbl')", timeout=5))
        self.assertEqual(cdp.js("document.querySelectorAll('.attn-grp.s-crit.open .attn-tbl tbody tr').length"), 6)
        check_layout("crit9-open-1280", 1280)

        # Reader view (no buttons, quiet access contact line)
        state["doc"] = doc4
        state["reader"] = True
        state["ver"] += 1
        cdp.go(base_url + "/portal/ops?freeze=1#overview")
        cdp.call("Page.reload", ignoreCache=True)
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-vn-key=\"ov:pins\"]')", timeout=10))
        self.assertEqual(cdp.js("document.querySelectorAll('[data-pin],[data-unpin],[data-pin-up],[data-pin-down]').length"), 0)
        self.assertIn("Ask Team Ops for Pin access", cdp.js("document.querySelector('[data-vn-key=\"ov:pins\"]').innerText"))
        check_layout("reader-1280", 1280)
        snap("reader-1280.png")
        state["reader"] = False

        # TV view 1920x1080 with 0, 6, 30 pins
        for pcount in (0, 6, 30):
            seed_pins(pcount)
            state["ver"] += 1
            cdp.set_viewport(1920, 1080)
            cdp.go(base_url + "/portal/ops?freeze=1&wall=1")
            self.assertTrue(cdp.wait_js("!!document.querySelector('.a-wall')", timeout=10))
            dims = cdp.js("[document.documentElement.scrollHeight, document.documentElement.scrollWidth]")
            self.assertLessEqual(dims[0], 1081, "wall %d height %s" % (pcount, dims))
            self.assertLessEqual(dims[1], 1920, "wall %d width %s" % (pcount, dims))
            self.assertEqual(cdp.js("document.querySelectorAll('[data-pin],[data-unpin],[data-pin-up]').length"), 0)
            if pcount == 30:
                self.assertIn("8 of 30", cdp.js("document.querySelector('.vp-wall-h').innerText"))
            if pcount == 6:
                snap("tv-1920.png")

        # Damaged ops-pins.json: page still opens and shows SA-OPS-06
        with open(store.path, "wb") as fh:
            fh.write(b"{broken")
        state["ver"] += 1
        cdp.set_viewport(1280, 900)
        cdp.go(base_url + "/portal/ops?freeze=1#overview")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.vp-err')", timeout=10))
        self.assertIn("SA-OPS-06", cdp.js("document.querySelector('.vp-err').innerText"))
        self.assertEqual(list(cdp.console_errors), [])


if __name__ == "__main__":
    unittest.main(verbosity=1)
