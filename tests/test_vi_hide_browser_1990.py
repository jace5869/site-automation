#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""1.199.0 Piece 1: Headless Chrome E2E test for Hide or ignore objects on VI & NetApp.

Follows tests/test_ops_sources_browser_1980.py: serves the real vi_netapp_page with
data-hide-src injected and a local Section-2 contract stub on 127.0.0.1 (ports 19955..19990).
Placeholders only: SITEA, SITEB, corp.example.mil, 192.0.2.x, OPERATOR1, OPERATOR2.
"""
import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = os.path.join(REPO, "roles", "site_portal_stack", "files")
if FILES not in sys.path:
    sys.path.insert(0, FILES)
if os.path.join(REPO, "tests") not in sys.path:
    sys.path.insert(0, os.path.join(REPO, "tests"))

import ops_glance  # noqa: E402
import ops_model  # noqa: E402
import render_field_148 as rf  # noqa: E402
import site_portal as sp  # noqa: E402
import ops_vm_history  # noqa: E402  (after site_portal, which sets the module path)

BROWSER = rf.find_browser()
OP1 = "OPERATOR1"
OP2 = "OPERATOR2"
TODAY = "2026-12-28"
NOW_ISO = "2026-12-28T15:10:00+01:00"
LONG_VOL = "vol_sitea_extremely_long_name_for_retention_archive_testing_2026_cluster01_prod"
HOSTILE = '<img src=x onerror="window.__xss=1">bad'


def _bind_server(handler_cls, start=19955, end=19985):
    last_err = None
    for port in range(start, end + 1):
        try:
            return ThreadingHTTPServer(("127.0.0.1", port), handler_cls)
        except OSError as exc:
            last_err = exc
    raise RuntimeError("No free port in %d..%d: %s" % (start, end, last_err))


class HideStub:
    """In-memory stand-in for Piece 2 (/api/ops + /api/ops/hide + /api/ops/pins)."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.rev = 2
        self.pins_rev = 1
        self.can_hide = True
        self.can_pin = True
        self.damaged = False
        self.fail_next_hide = None   # tuple (status, code, error)
        self.fail_next_pin = None    # tuple (status, code, error)
        self.force_calm = False
        self.undo_seq = 0
        self.undo_map = {}
        self.entry_seq = 10
        self.rule_seq = 10
        self.post_log = []
        self.pins = [
            {"kind": "vol", "id": "na-sitea-01:svm_a:vol_pinned_01", "name": "vol_pinned_01", "site": "SITEA", "cluster": "na-sitea-01", "by": OP1, "at": NOW_ISO},
            {"kind": "vol", "id": "na-sitea-01:svm_a:vol_ign_pin", "name": "vol_ign_pin", "site": "SITEA", "cluster": "na-sitea-01", "by": OP1, "at": NOW_ISO},
        ]
        self.aggrs = [
            {"id": "na-sitea-01:aggr1_sitea", "name": "aggr1_sitea", "site": "SITEA", "cluster": "na-sitea-01", "node": "na-sitea-01a", "pct": 92.0, "warn": 80, "crit": 90, "sev": "crit", "free_text": "1.2 TB", "size_text": "15 TB", "days_text": "9d", "days": 9},
            {"id": "na-siteb-01:aggr1_siteb", "name": "aggr1_siteb", "site": "SITEB", "cluster": "na-siteb-01", "node": "na-siteb-01a", "pct": 58.0, "warn": 80, "crit": 90, "sev": "ok", "free_text": "4.2 TB", "size_text": "10 TB", "days_text": "180d", "days": 180},
        ]
        self.vols = [
            {"id": "na-sitea-01:svm_a:vol_pinned_01", "name": "vol_pinned_01", "site": "SITEA", "cluster": "na-sitea-01", "svm": "svm_a", "aggr": "aggr1_sitea", "aggr_id": "na-sitea-01:aggr1_sitea", "pct": 62.0, "warn": 80, "crit": 90, "sev": "ok", "free_text": "1.9 TB", "size_text": "5 TB", "days_text": "120d", "days": 120, "proto": "NFS", "ds_names": ["DS-SITEA-PROD01"]},
            {"id": "na-sitea-01:svm_a:vol_ign_pin", "name": "vol_ign_pin", "site": "SITEA", "cluster": "na-sitea-01", "svm": "svm_a", "aggr": "aggr1_sitea", "aggr_id": "na-sitea-01:aggr1_sitea", "pct": 85.0, "warn": 80, "crit": 90, "sev": "warn", "free_text": "0.5 TB", "size_text": "3 TB", "days_text": "20d", "days": 20, "proto": "NFS"},
            {"id": "na-sitea-01:svm_a:vol_crit_hid", "name": "vol_crit_hid", "site": "SITEA", "cluster": "na-sitea-01", "svm": "svm_a", "aggr": "aggr1_sitea", "aggr_id": "na-sitea-01:aggr1_sitea", "pct": 95.0, "warn": 80, "crit": 90, "sev": "crit", "free_text": "0.1 TB", "size_text": "2 TB", "days_text": "2d", "days": 2, "proto": "NFS"},
            {"id": "na-sitea-01:svm_a:vol_crit_back", "name": "vol_crit_back", "site": "SITEA", "cluster": "na-sitea-01", "svm": "svm_a", "aggr": "aggr1_sitea", "aggr_id": "na-sitea-01:aggr1_sitea", "pct": 93.0, "warn": 80, "crit": 90, "sev": "crit", "free_text": "0.2 TB", "size_text": "3 TB", "days_text": "4d", "days": 4, "proto": "NFS"},
            {"id": "na-sitea-01:svm_a:vol_lun_01", "name": "vol_lun_01", "site": "SITEA", "cluster": "na-sitea-01", "svm": "svm_a", "aggr": "aggr1_sitea", "aggr_id": "na-sitea-01:aggr1_sitea", "pct": 70.0, "warn": 80, "crit": 90, "sev": "ok", "free_text": "0.6 TB", "size_text": "2 TB", "days_text": "90d", "days": 90, "proto": "iSCSI", "lun_count": 2, "lun_state": "online"},
            {"id": "na-sitea-01:svm_a:" + LONG_VOL, "name": LONG_VOL, "site": "SITEA", "cluster": "na-sitea-01", "svm": "svm_a", "aggr": "aggr1_sitea", "aggr_id": "na-sitea-01:aggr1_sitea", "pct": 83.0, "warn": 80, "crit": 90, "sev": "warn", "free_text": "0.8 TB", "size_text": "4.5 TB", "days_text": "28d", "days": 28, "proto": "NFS"},
            {"id": "na-siteb-01:svm_lab:vol_lab_01", "name": "vol_lab_01", "site": "SITEB", "cluster": "na-siteb-01", "svm": "svm_lab", "aggr": "na-siteb-01:aggr1_siteb", "aggr_id": "na-siteb-01:aggr1_siteb", "pct": 40.0, "warn": 80, "crit": 90, "sev": "ok", "free_text": "1.2 TB", "size_text": "2 TB", "days_text": "200d", "days": 200, "proto": "NFS"},
            {"id": "na-siteb-01:svm_lab:vol_lab_02", "name": "vol_lab_02", "site": "SITEB", "cluster": "na-siteb-01", "svm": "svm_lab", "aggr": "na-siteb-01:aggr1_siteb", "aggr_id": "na-siteb-01:aggr1_siteb", "pct": 55.0, "warn": 80, "crit": 90, "sev": "ok", "free_text": "0.9 TB", "size_text": "2 TB", "days_text": "150d", "days": 150, "proto": "NFS"},
            {"id": "na-siteb-01:svm_mixed:vol_mix_01", "name": "vol_mix_01", "site": "SITEB", "cluster": "na-siteb-01", "svm": "svm_mixed", "aggr": "na-siteb-01:aggr1_siteb", "aggr_id": "na-siteb-01:aggr1_siteb", "pct": 30.0, "warn": 80, "crit": 90, "sev": "ok", "free_text": "1.4 TB", "size_text": "2 TB", "days_text": "300d", "days": 300, "proto": "NFS"},
            {"id": "na-sitea-01:svm_mixed:vol_mix_02", "name": "vol_mix_02", "site": "SITEA", "cluster": "na-sitea-01", "svm": "svm_mixed", "aggr": "na-sitea-01:aggr1_sitea", "aggr_id": "na-sitea-01:aggr1_sitea", "pct": 35.0, "warn": 80, "crit": 90, "sev": "ok", "free_text": "1.3 TB", "size_text": "2 TB", "days_text": "300d", "days": 300, "proto": "NFS"},
        ]
        self.luns = [
            {"id": "na-sitea-01:svm_a:vol_lun_01:lun_01", "vol_id": "na-sitea-01:svm_a:vol_lun_01", "name": "lun_01", "path": "/vol/vol_lun_01/lun_01", "size_text": "1 TB", "state": "online", "sev": "ok", "site": "SITEA", "where": "na-sitea-01 \u00b7 svm_a \u00b7 vol_lun_01"},
            {"id": "na-sitea-01:svm_a:vol_lun_01:lun_02", "vol_id": "na-sitea-01:svm_a:vol_lun_01", "name": "lun_02", "path": "/vol/vol_lun_01/lun_02", "size_text": "1 TB", "state": "offline", "sev": "crit", "site": "SITEA", "where": "na-sitea-01 \u00b7 svm_a \u00b7 vol_lun_01"},
        ]
        self.dss = [
            {"id": "vc-a:DS-SITEA-PROD01", "name": "DS-SITEA-PROD01", "site": "SITEA", "vc": "sitea-vc01.corp.example.mil", "type": "NFS", "used_pct": 72.0, "warn": 80, "crit": 90, "sev": "ok", "accessible": True, "cap_text": "5 TB", "free_text": "1.4 TB", "days_text": "120d", "vm_count": 4, "p1_count": 1, "hosts": ["esx01.corp.example.mil"]},
            {"id": "vc-a:DS-LAB-01", "name": "DS-LAB-01", "site": "SITEA", "vc": "sitea-vc01.corp.example.mil", "type": "NFS", "used_pct": 88.0, "warn": 80, "crit": 90, "sev": "warn", "accessible": True, "cap_text": "2 TB", "free_text": "0.2 TB", "days_text": "14d", "vm_count": 1, "p1_count": 0, "hosts": ["esx01.corp.example.mil"]},
            {"id": "vc-a:DS-LAB-02", "name": "DS-LAB-02", "site": "SITEA", "vc": "sitea-vc01.corp.example.mil", "type": "NFS", "used_pct": 44.0, "warn": 80, "crit": 90, "sev": "ok", "accessible": True, "cap_text": "2 TB", "free_text": "1.1 TB", "days_text": "200d", "vm_count": 0, "p1_count": 0, "hosts": ["esx01.corp.example.mil"]},
        ]
        self.entries = [
            {"id": "e1", "kind": "vol", "ref": "na-sitea-01:svm_a:vol_ign_pin", "name": "vol_ign_pin", "site": "SITEA", "where": "na-sitea-01 \u00b7 svm_a", "mode": "ignore", "reason": "test", "note": "", "until": "2027-01-02", "crit": "stay", "by": OP1, "at": NOW_ISO},
            {"id": "e2", "kind": "vol", "ref": "na-sitea-01:svm_a:vol_crit_hid", "name": "vol_crit_hid", "site": "SITEA", "where": "na-sitea-01 \u00b7 svm_a", "mode": "hide", "reason": "ticket", "note": "", "until": "", "crit": "stay", "by": OP1, "at": NOW_ISO},
            {"id": "e3", "kind": "vol", "ref": "na-sitea-01:svm_a:vol_crit_back", "name": "vol_crit_back", "site": "SITEA", "where": "na-sitea-01 \u00b7 svm_a", "mode": "hide", "reason": "retire", "note": "", "until": "", "crit": "back", "by": OP2, "at": NOW_ISO},
            {"id": "e4", "kind": "lun", "ref": "na-sitea-01:svm_a:vol_lun_01:lun_02", "name": "lun_02", "site": "SITEA", "where": "na-sitea-01 \u00b7 svm_a \u00b7 vol_lun_01", "mode": "hide", "reason": "copy", "note": "", "until": "", "crit": "stay", "by": OP2, "at": NOW_ISO},
            {"id": "e5", "kind": "ds", "ref": "vc-a:DS-LAB-01", "name": "DS-LAB-01", "site": "SITEA", "where": "sitea-vc01", "mode": "ignore", "reason": "other", "note": HOSTILE, "until": "2027-01-01", "crit": "back", "by": OP1, "at": NOW_ISO},
        ]
        self.rules = [
            {"id": "r1", "scope": "prefix", "what": "ds", "value": "DS-LAB-", "label": "DS-LAB-", "mode": "ignore", "reason": "test", "note": "", "until": "", "crit": "back", "by": OP2, "at": NOW_ISO},
        ]
        self.history = [
            {"revision": 2, "op": "expire", "id": "e0", "kind": "vol", "name": "vol_expired_old", "until": "2026-12-27", "mode": "hide", "reason": "test", "note": "", "by": "automatic", "at": "2026-12-28T00:01:00+01:00"},
            {"revision": 1, "op": "set", "id": "e1", "kind": "vol", "name": "vol_ign_pin", "mode": "ignore", "reason": "test", "note": "", "by": OP1, "at": NOW_ISO},
        ]
        for i in range(34):
            self.history.append({"revision": 100 + i, "op": "remove", "id": "eh%d" % i, "kind": "vol", "name": "vol_hist_%02d" % i, "mode": "hide", "reason": "retire", "note": "", "by": OP2, "at": "2026-12-20T10:00:00+01:00"})

    def _is_pinned(self, kind, oid):
        return any(p["kind"] == kind and p["id"] == oid for p in self.pins)

    def _resolve(self, kind, obj):
        if self.damaged:
            return None
        oid = obj["id"]
        src = None
        via = "item"
        for e in self.entries:
            if e["kind"] == kind and e["ref"] == oid:
                src = e
                break
        if not src and kind == "vol":
            for e in self.entries:
                if e["kind"] == "aggr" and e["mode"] == "hide" and e["ref"] == obj.get("aggr_id"):
                    src = e
                    via = "aggr"
                    break
        if not src and kind == "lun":
            for e in self.entries:
                if e["kind"] == "vol" and e["ref"] == obj.get("vol_id"):
                    src = e
                    via = "vol"
                    break
        if not src:
            for r in self.rules:
                hit = (
                    (r["scope"] == "svm" and kind == "vol" and obj.get("svm") == r["value"])
                    or (r["scope"] == "aggr" and ((kind == "aggr" and oid == r["value"]) or (kind == "vol" and obj.get("aggr_id") == r["value"])))
                    or (r["scope"] == "prefix" and kind == r["what"] and str(obj.get("name", "")).startswith(r["value"]))
                )
                if hit:
                    src = r
                    via = "rule"
                    break
        if not src:
            return None
        sev = obj.get("sev", "ok")
        if src["mode"] == "show":
            return {"mode": "show", "via": via, "src": src["id"], "quiet": False, "hidden": False, "back": False, "pinKept": False, "critKept": False, "exception": True}
        back = (sev == "crit" and src.get("crit", "back") == "back")
        pin_kept = (src["mode"] == "hide" and kind != "lun" and self._is_pinned(kind, oid))
        quiet = (not back and not pin_kept)
        hidden = quiet and src["mode"] == "hide"
        crit_kept = quiet and sev == "crit"
        return {"mode": src["mode"], "via": via, "src": src["id"], "quiet": quiet, "hidden": hidden, "back": back, "pinKept": pin_kept, "critKept": crit_kept, "exception": False}

    def _choices(self):
        out = []
        svms = {}
        for v in self.vols:
            svms.setdefault(v["svm"], {"n": 0, "sites": set()})
            svms[v["svm"]]["n"] += 1
            svms[v["svm"]]["sites"].add(v["site"])
        for svm, info in sorted(svms.items()):
            out.append({"scope": "svm", "what": "vol", "value": svm, "label": svm, "where": ", ".join(sorted(info["sites"])), "n": info["n"]})
        for a in self.aggrs:
            cnt = sum(1 for v in self.vols if v.get("aggr_id") == a["id"])
            out.append({"scope": "aggr", "what": "vol", "value": a["id"], "label": a["name"], "where": a["cluster"], "n": cnt})
        for pref in ("vol_lab_", "vol_crit_"):
            cnt = sum(1 for v in self.vols if v["name"].startswith(pref))
            if cnt:
                out.append({"scope": "prefix", "what": "vol", "value": pref, "label": pref, "where": "volumes", "n": cnt})
        cnt_ds = sum(1 for d in self.dss if d["name"].startswith("DS-LAB-"))
        if cnt_ds:
            out.append({"scope": "prefix", "what": "ds", "value": "DS-LAB-", "label": "DS-LAB-", "where": "SITEA", "n": cnt_ds})
        return out

    def _eval(self):
        vis_aggrs, vis_vols, vis_dss = [], [], []
        rows = []
        n = {"hidden": 0, "ignored": 0, "back": 0, "pinKept": 0, "critKept": 0, "notCounted": 0, "items": len(self.entries), "rules": len(self.rules)}

        def bump(st, sev):
            if st["hidden"]:
                n["hidden"] += 1
            elif st["quiet"]:
                n["ignored"] += 1
            if st["back"]:
                n["back"] += 1
            if st["pinKept"]:
                n["pinKept"] += 1
            if st["critKept"]:
                n["critKept"] += 1
            if st["quiet"] and sev in ("crit", "warn"):
                n["notCounted"] += 1

        for a in self.aggrs:
            ac = copy.deepcopy(a)
            st = self._resolve("aggr", ac)
            if st:
                ac["hx"] = st
                bump(st, ac["sev"])
                rows.append({"kind": "aggr", "id": ac["id"], "name": ac["name"], "site": ac["site"], "where": ac["cluster"], "sev": ac["sev"], "availability": "", "state": st})
                if st["hidden"]:
                    continue
            vis_aggrs.append(ac)

        luns_by_vol = {}
        for l in self.luns:
            lc = copy.deepcopy(l)
            st = self._resolve("lun", lc)
            if st:
                lc["hx"] = st
                bump(st, lc["sev"])
                rows.append({"kind": "lun", "id": lc["id"], "name": lc["name"], "site": lc["site"], "where": lc["where"], "sev": lc["sev"], "availability": "", "state": st})
            luns_by_vol.setdefault(lc["vol_id"], []).append(lc)

        for v in self.vols:
            vc = copy.deepcopy(v)
            v_luns = luns_by_vol.get(vc["id"], [])
            if v_luns:
                vc["lun_rows"] = [l for l in v_luns if not (l.get("hx") and l["hx"]["hidden"])]
                vc["hidden_luns"] = sum(1 for l in v_luns if l.get("hx") and l["hx"]["hidden"])
            st = self._resolve("vol", vc)
            if st:
                vc["hx"] = st
                bump(st, vc["sev"])
                rows.append({"kind": "vol", "id": vc["id"], "name": vc["name"], "site": vc["site"], "where": vc["cluster"] + " \u00b7 " + vc["svm"], "sev": vc["sev"], "availability": "", "state": st})
                if st["hidden"]:
                    continue
            vis_vols.append(vc)

        for d in self.dss:
            dc = copy.deepcopy(d)
            st = self._resolve("ds", dc)
            if st:
                dc["hx"] = st
                bump(st, dc["sev"])
                rows.append({"kind": "ds", "id": dc["id"], "name": dc["name"], "site": dc["site"], "where": dc["vc"].split(".")[0], "sev": dc["sev"], "availability": "", "state": st})
                if st["hidden"]:
                    continue
            vis_dss.append(dc)

        return vis_aggrs, vis_vols, vis_dss, rows, n

    def ops_doc(self):
        vis_aggrs, vis_vols, vis_dss, rows, n = self._eval()
        err = "SA-HIDE-07: Hide list cannot be read \u2014 fix or restore ops-hide.json. See docs/SITE_PORTAL.md#sa-hide-07" if self.damaged else ""
        doc = ops_model.build_ops_model(None, now=time.time(), me={
            "links": [], "user": OP1, "can_run": False, "can_pin": self.can_pin, "can_hide": self.can_hide,
            "access_contact": "Team Ops", "actions_enabled": False, "is_admin": True, "can_feedback": False, "templates": {},
        })
        calm = self.force_calm
        p1 = 0 if calm else sum(1 for v in vis_vols if not (v.get("hx") and v["hx"]["quiet"]) and v["sev"] == "crit")
        doc.update({
            "centers": [{"code": "SITEA", "place": "Main campus"}, {"code": "SITEB", "place": "East campus"}],
            "summary": {"hosts_total": 2, "hosts_online": 2, "hosts_down": 0, "hosts_maint": 0, "clusters": 1, "datastores": len(vis_dss), "aggregates": len(vis_aggrs), "volumes": len(vis_vols), "orphaned_vms": 0, "host_alarms": 0, "hosts_unmanaged": 0},
            "counts": {"p1": p1, "p2": 0, "p3": 0, "alerts": p1},
            "verdict": {
                "sev": "ok" if calm or p1 == 0 else "crit",
                "text": "Nothing needs action." if calm or p1 == 0 else ("%d critical problem needs action now." % p1),
                "sub": ("%d not counted (ignored or hidden)" % n["notCounted"]) if n["notCounted"] else "",
            },
            "read": {"ok": 2, "total": 2, "not_read": [], "oldest_text": "1m ago", "as_of": "2026-12-28 15:10 CET"},
            "center_health": [
                {"code": "SITEA", "place": "Main campus", "p1": p1, "p2": 0, "p3": 0, "vmware": {"name": "sitea-vc01", "read": True, "age_text": "1m ago", "state": "ok", "hosts_total": 2, "hosts_up": 2, "hosts_maint": 0, "n1_short": [], "problems": []}, "netapp": {"name": "na-sitea-01", "read": True, "age_text": "1m ago", "state": "ok" if calm or p1 == 0 else "crit", "aggr_worst": {"name": "aggr1_sitea", "pct": 92.0, "sev": "crit", "days_text": "9d"}, "sm_total": 0, "sm_ok": 0, "problems": []}},
                {"code": "SITEB", "place": "East campus", "p1": 0, "p2": 0, "p3": 0, "vmware": {"name": "siteb-vc01", "read": True, "age_text": "1m ago", "state": "none", "hosts_total": 0, "hosts_up": 0, "hosts_maint": 0, "n1_short": [], "problems": []}, "netapp": {"name": "na-siteb-01", "read": True, "age_text": "1m ago", "state": "ok", "aggr_worst": {"name": "aggr1_siteb", "pct": 58.0, "sev": "ok", "days_text": "180d"}, "sm_total": 0, "sm_ok": 0, "problems": []}},
            ],
            "causes": [] if calm else [
                {"id": "c-vol-crit", "key": "vol:crit", "kind": "capacity", "pri": "P1", "sev": "crit", "site": "SITEA", "obj_kind": "vol", "obj_id": "na-sitea-01:svm_a:vol_crit_back", "obj_name": "vol_crit_back", "title": "vol_crit_back 93% full", "where": "SITEA \u00b7 na-sitea-01", "impact": {"text": "3 VMs", "services": []}, "next": "Expand volume"},
            ],
            "pins": self.pins,
            "pins_revision": self.pins_rev,
            "pins_error": "",
            "vcenters": [{"name": "sitea-vc01.corp.example.mil", "short": "sitea-vc01", "site": "SITEA", "up": True, "state": "ok", "fresh": "ok", "cert_days": 180, "clusters": [{"id": "vc-a:cl1", "name": "SITEA-CL1", "hosts": [{"id": "vc-a:esx01", "name": "esx01.corp.example.mil", "short": "esx01", "site": "SITEA", "state": "ok", "cpu": 30, "mem": 40, "vm_count": 2, "vms": []}]}]}],
            "vmware": {"clusters": [{"id": "vc-a:cl1", "name": "SITEA-CL1", "site": "SITEA", "sev": "ok", "hosts_total": 1, "hosts_online": 1, "hosts_down": 0, "hosts_maint": 0, "n_plus_one": False, "ha": True, "drs": True, "cpu_avg": 30, "mem_avg": 40}], "ds_warn": 80, "ds_crit": 90, "limits": {"cpu": [70, 85], "mem": [75, 90]}},
            "datastores": vis_dss,
            "netapp": {"configured": True, "aggr_warn": 80, "aggr_crit": 90, "vol_warn": 80, "vol_crit": 90, "aggregates": vis_aggrs, "volumes": vis_vols, "snapmirror": [], "nodes": [], "disks": {"available": True, "rows": []}, "ems": {"available": True, "rows": [], "counts": {"events": 0, "hours": 24}, "errors": []}, "versions": []},
            "hx": {"revision": self.rev, "today": TODAY, "n": n, "error": err},
        })
        def _counted(rows_in):
            return [r for r in rows_in if not (r.get("hx") and r["hx"]["quiet"])]
        c_model = {"datastores": _counted(vis_dss), "netapp": {"aggregates": _counted(vis_aggrs), "volumes": _counted(vis_vols)}}
        doc.update(ops_glance.counted_storage(c_model))
        for ch in doc["center_health"]:
            code = ch["code"]
            ch_model = {
                "datastores": [r for r in c_model["datastores"] if r["site"] == code],
                "netapp": {
                    "aggregates": [r for r in c_model["netapp"]["aggregates"] if r["site"] == code],
                    "volumes": [r for r in c_model["netapp"]["volumes"] if r["site"] == code],
                },
            }
            ch.update(ops_glance.counted_storage(ch_model))
        return doc

    def hide_doc(self):
        _, _, _, rows, n = self._eval()
        err = "SA-HIDE-07: Hide list cannot be read \u2014 fix or restore ops-hide.json. See docs/SITE_PORTAL.md#sa-hide-07" if self.damaged else ""
        return {
            "revision": self.rev,
            "today": TODAY,
            "n": n,
            "entries": self.entries,
            "rules": self.rules,
            "rows": rows,
            "choices": self._choices(),
            "history": self.history,
            "error": err,
        }

    def detail(self, kind, oid):
        pool = {"aggr": self.aggrs, "vol": self.vols, "ds": self.dss, "lun": self.luns}.get(kind, [])
        for o in pool:
            if o["id"] == oid:
                oc = copy.deepcopy(o)
                st = self._resolve(kind, oc)
                if st:
                    oc["hx"] = st
                return 200, {"revision": self.rev, "kind": kind, "object": oc, "state": st}
        return 404, {"code": "SA-HIDE-03", "error": "Object or rule no longer found \u2014 refresh the list."}

    def _snapshot(self):
        return copy.deepcopy((self.entries, self.rules, self.history))

    def post_hide(self, body):
        self.post_log.append(copy.deepcopy(body))
        op = body.get("op")
        if op == "preview":
            scope, what, val = body.get("scope"), body.get("what") or "vol", body.get("value")
            hits = []
            if scope == "svm":
                hits = [v for v in self.vols if v["svm"] == val]
            elif scope == "aggr":
                hits = [a for a in self.aggrs if a["id"] == val] + [v for v in self.vols if v.get("aggr_id") == val]
            elif scope == "prefix":
                src_list = self.dss if what == "ds" else self.vols
                hits = [o for o in src_list if o["name"].startswith(val or "")]
            def _rule_hits(r, h):
                kind = "ds" if h in self.dss else "aggr" if h in self.aggrs else "vol"
                if r["scope"] == "svm":
                    return kind == "vol" and h.get("svm") == r["value"]
                if r["scope"] == "aggr":
                    return (kind == "aggr" and h["id"] == r["value"]) or (kind == "vol" and h.get("aggr_id") == r["value"])
                return r["what"] == kind and h["name"].startswith(r["value"])
            overlaps = sum(1 for h in hits if any(_rule_hits(r, h) for r in self.rules))
            return 200, {
                "revision": self.rev,
                "n": len(hits),
                "critical": sum(1 for h in hits if h.get("sev") == "crit"),
                "warning": sum(1 for h in hits if h.get("sev") == "warn"),
                "notread": sum(1 for h in hits if h.get("sev") == "notread"),
                "ok": sum(1 for h in hits if h.get("sev") == "ok"),
                "pinned": sum(1 for h in hits if self._is_pinned("ds" if what == "ds" else "vol", h["id"])),
                "exceptions": 0,
                "overlaps": overlaps,
                "sample": [h["name"] for h in hits[:6]],
            }
        if self.fail_next_hide is not None:
            st, code, msg = self.fail_next_hide
            self.fail_next_hide = None
            return st, {"code": code, "error": msg, "revision": self.rev}
        if not self.can_hide:
            return 403, {"code": "SA-HIDE-01", "error": "Hide access needed \u2014 ask the portal admin to add Hide in Admin > Access."}
        if body.get("revision") != self.rev:
            return 409, {"code": "SA-HIDE-04", "error": "The list changed \u2014 review the latest list and save again.", "revision": self.rev}
        if op == "restore":
            uid = body.get("undo_id")
            snap = self.undo_map.pop(uid, None)
            if not snap or snap["rev"] != self.rev:
                return 409, {"code": "SA-HIDE-09", "error": "Undo expired or the list changed \u2014 open Hidden and ignored.", "revision": self.rev}
            self.entries, self.rules, self.history = snap["data"]
            self.rev += 1
            self.history.insert(0, {"revision": self.rev, "op": "restore", "id": "u", "name": "Last change", "by": OP1, "at": NOW_ISO})
            _, _, _, _, n = self._eval()
            return 200, {"revision": self.rev, "changed": 1, "undo_id": "", "n": n}

        prev = self._snapshot()
        changed = 0
        if op == "set":
            items = body.get("items") or []
            if len(items) > 100:
                return 413, {"code": "SA-HIDE-06", "error": "List or selection too large \u2014 remove old entries or use a rule."}
            for it in items:
                k, oid = it["kind"], it["id"]
                if body.get("mode") == "hide" and k != "lun" and self._is_pinned(k, oid):
                    return 409, {"code": "SA-HIDE-05", "error": "Pinned for the team \u2014 unpin first or pick Ignore."}
                self.entries = [e for e in self.entries if not (e["kind"] == k and e["ref"] == oid)]
                self.entry_seq += 1
                eid = "e%d" % self.entry_seq
                obj = next((x for x in (self.aggrs + self.vols + self.dss + self.luns) if x["id"] == oid), {"name": oid, "site": ""})
                self.entries.append({
                    "id": eid, "kind": k, "ref": oid, "name": obj["name"], "site": obj.get("site", ""), "where": "",
                    "mode": body.get("mode", "hide"), "reason": body.get("reason", "test"), "note": body.get("note", ""),
                    "until": body.get("until", ""), "crit": body.get("crit", "back"), "by": OP1, "at": NOW_ISO,
                })
                changed += 1
                self.history.insert(0, {"revision": self.rev + 1, "op": "set", "id": eid, "kind": k, "name": obj["name"], "mode": body.get("mode", "hide"), "reason": body.get("reason", "test"), "by": OP1, "at": NOW_ISO})
        elif op == "add_rule":
            self.rule_seq += 1
            rid = "r%d" % self.rule_seq
            self.rules.append({
                "id": rid, "scope": body["scope"], "what": body.get("what") or "vol", "value": body["value"], "label": body["value"],
                "mode": body.get("mode", "ignore"), "reason": body.get("reason", "test"), "note": body.get("note", ""),
                "until": body.get("until", ""), "crit": body.get("crit", "back"), "by": OP1, "at": NOW_ISO,
            })
            changed = 1
            self.history.insert(0, {"revision": self.rev + 1, "op": "add_rule", "id": rid, "name": body["value"], "mode": body.get("mode", "ignore"), "reason": body.get("reason", "test"), "by": OP1, "at": NOW_ISO})
        elif op == "edit":
            tid = body.get("id")
            target = next((x for x in self.entries + self.rules if x["id"] == tid), None)
            if not target:
                return 404, {"code": "SA-HIDE-03", "error": "Object or rule no longer found \u2014 refresh the list."}
            old_p = {k: target.get(k) for k in ("mode", "reason", "until", "crit")}
            for k in ("mode", "reason", "note", "until", "crit"):
                if k in body:
                    target[k] = body[k]
            new_p = {k: target.get(k) for k in ("mode", "reason", "until", "crit")}
            changed = 1
            self.history.insert(0, {"revision": self.rev + 1, "op": "edit", "id": tid, "name": target.get("name") or target.get("label"), "previous": old_p, "new": new_p, "by": OP1, "at": NOW_ISO})
        elif op == "except":
            it = body["item"]
            self.entry_seq += 1
            eid = "e%d" % self.entry_seq
            obj = next((x for x in (self.aggrs + self.vols + self.dss + self.luns) if x["id"] == it["id"]), {"name": it["id"], "site": ""})
            self.entries = [e for e in self.entries if not (e["kind"] == it["kind"] and e["ref"] == it["id"])]
            self.entries.append({
                "id": eid, "kind": it["kind"], "ref": it["id"], "name": obj["name"], "site": obj.get("site", ""), "where": "",
                "mode": "show", "src": body.get("src", ""), "reason": "Exception to rule", "note": "", "until": "", "crit": "back", "by": OP1, "at": NOW_ISO,
            })
            changed = 1
            self.history.insert(0, {"revision": self.rev + 1, "op": "except", "id": eid, "kind": it["kind"], "name": obj["name"], "by": OP1, "at": NOW_ISO})
        elif op == "remove":
            ids = set(body.get("ids") or [])
            self.entries = [e for e in self.entries if e["id"] not in ids and e.get("src") not in ids]
            self.rules = [r for r in self.rules if r["id"] not in ids]
            changed = len(ids)
            self.history.insert(0, {"revision": self.rev + 1, "op": "remove", "id": list(ids)[0] if ids else "", "name": "%d entry" % changed, "by": OP1, "at": NOW_ISO})
        else:
            return 400, {"code": "SA-HIDE-02", "error": "Invalid choice \u2014 pick a reason, valid end date and object or group."}

        self.rev += 1
        self.undo_seq += 1
        uid = "u%d" % self.undo_seq
        self.undo_map[uid] = {"rev": self.rev, "data": prev}
        _, _, _, _, n = self._eval()
        return 200, {"revision": self.rev, "changed": changed, "undo_id": uid, "n": n}

    def post_pins(self, body):
        if self.fail_next_pin is not None:
            st, code, msg = self.fail_next_pin
            self.fail_next_pin = None
            return st, {"code": code, "error": msg}
        op = body.get("op")
        if op == "remove":
            rem = {(x["kind"], x["id"]) for x in (body.get("items") or [])}
            self.pins = [p for p in self.pins if (p["kind"], p["id"]) not in rem]
            self.pins_rev += 1
        return 200, {"pins": self.pins, "revision": self.pins_rev, "removed": 1}


@unittest.skipUnless(BROWSER, "no google-chrome or chromium")
class ViHideBrowserTests(unittest.TestCase):
    def _start(self, stub):
        tmp = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, tmp, True)
        act_path = os.path.join(tmp, "actions.json")
        with open(act_path, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
        cfg = sp.Config({
            "PORTAL_DATA": tmp, "PORTAL_REPORTS": tmp, "PORTAL_ACTIONS": act_path,
            "PORTAL_AAP_URL": "http://127.0.0.1:9", "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_PATH": "/portal/", "PORTAL_WALL": "1", "PORTAL_OPERATIONS": "1",
            "PORTAL_NETAPP": "1", "PORTAL_AD": "1", "PORTAL_SITE_MAP": "1",
            "PORTAL_WALL_TEST": "1", "PORTAL_TIME_ZONE": "Europe/Berlin",
            "PORTAL_ACCESS_CONTACT": "Team Ops",
            "PORTAL_ADMINS": json.dumps([OP1]), "PORTAL_READERS": json.dumps([OP1, OP2]),
            "PORTAL_ACT_ENABLED": "0",
        })
        statics = {fn: "1" for fn in os.listdir(os.path.join(FILES, "static")) if os.path.isfile(os.path.join(FILES, "static", fn))}

        class Front(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, data, ctype="application/json"):
                raw = data.encode("utf-8") if isinstance(data, str) else json.dumps(data).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                full = self.path
                path = full.split("?", 1)[0]
                qs = full.split("?", 1)[1] if "?" in full else ""
                if path in ("/portal/ops", "/portal/"):
                    html = sp.vi_netapp_page(cfg, OP1, statics, token="tok")
                    return self._send(200, html, "text/html; charset=utf-8")
                if path == "/portal/static/banner.css":
                    return self._send(200, "", "text/css")
                if path.startswith("/portal/static/"):
                    fn = path[len("/portal/static/"):]
                    fp = os.path.join(FILES, "static", fn)
                    if os.path.isfile(fp):
                        ct = "text/css" if fn.endswith(".css") else "application/javascript" if fn.endswith(".js") else "application/octet-stream"
                        with open(fp, "rb") as fh:
                            raw = fh.read()
                        self.send_response(200)
                        self.send_header("Content-Type", ct)
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                        return
                    return self._send(404, {"error": "not found"})
                if path == "/portal/api/ops":
                    return self._send(200, stub.ops_doc())
                if path == "/portal/api/ops/hide":
                    if "kind=" in qs and "id=" in qs:
                        from urllib.parse import parse_qs
                        p = parse_qs(qs)
                        code, payload = stub.detail(p["kind"][0], p["id"][0])
                        return self._send(code, payload)
                    return self._send(200, stub.hide_doc())
                if path == "/portal/api/ops/pins":
                    return self._send(200, {"pins": stub.pins, "revision": stub.pins_rev, "can_pin": stub.can_pin, "error": ""})
                if path == "/portal/api/ops/groups":
                    return self._send(200, {"rules": [], "groups": [], "revision": 0, "shared": True, "default_mode": "cluster", "can_edit": False, "warnings": []})
                if path == "/portal/api/ops/sources":
                    return self._send(200, {"can_edit": False, "enabled": True, "damaged": False, "damaged_why": "", "stopped": {"on": False, "why": ""}, "aap": {"ok": True, "code": ""}, "domains": ["corp.example.mil"], "zone": "Europe/Berlin", "contact": "Team Ops", "sources": []})
                if path == "/portal/api/ops/rightsize":
                    return self._send(200, {"state": "empty", "message": 'No right-sizing results yet. Run "VM - right-sizing report" with a Report database credential.', "report_job": "VM - right-sizing report", "vms": [], "clusters": [], "counts": {}})
                if path == "/portal/api/ops/vm-history":    # 1.207.0: the VMware tab reads the history line on load
                    return self._send(*ops_vm_history.list_history(None, "%s", None, cfg, OP1))
                if path == "/portal/api/summary":
                    return self._send(200, {"approvals": 0, "running": 0})
                return self._send(404, {"error": "not found"})

            def do_POST(self):
                path = self.path.split("?", 1)[0]
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
                if path == "/portal/api/ops/hide":
                    code, payload = stub.post_hide(body)
                    return self._send(code, payload)
                if path == "/portal/api/ops/pins":
                    code, payload = stub.post_pins(body)
                    return self._send(code, payload)
                return self._send(404, {"error": "not found"})

        srv = _bind_server(Front)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def _check_fit(self, cdp, label, vw, allow_409_503=False):
        res = cdp.js("""(() => {
          const de = document.documentElement;
          const badInner = [];
          for (const sel of ['.gl-sheet', '.gl-sheet-body', '.hx-pop', '.hx-vs', '.hx-luns', '.pc-table', '.gl-tbl', '.hx-rulebar', '.hx-list', '.a-wall']) {
            for (const el of document.querySelectorAll(sel)) {
              const st = getComputedStyle(el);
              if (el.hidden || st.display === 'none' || st.visibility === 'hidden' || el.offsetParent === null) continue;
              if (el.scrollWidth > el.clientWidth + 2) {
                badInner.push({sel, sw: el.scrollWidth, cw: el.clientWidth});
              }
            }
          }
          const unlabelled = [...document.querySelectorAll('button')].filter(b => {
            const st = getComputedStyle(b);
            if (b.hidden || st.display === 'none' || st.visibility === 'hidden' || b.offsetParent === null) return false;
            return !((b.textContent || '').trim() || (b.getAttribute('aria-label') || '').trim() || (b.getAttribute('title') || '').trim());
          }).length;
          return {
            deSW: de.scrollWidth, vw: window.innerWidth,
            badInner, unlabelled, xss: !!window.__xss,
            chips: document.querySelectorAll('.hx-chip').length,
          };
        })()""")
        self.assertLessEqual(res["deSW"], res["vw"] + 1, "%s %dpx page overflow %s" % (label, vw, res))
        self.assertEqual(res["badInner"], [], "%s %dpx inner overflow %s" % (label, vw, res))
        self.assertEqual(res["unlabelled"], 0, "%s %dpx unlabelled buttons" % (label, vw))
        self.assertFalse(res["xss"], "%s XSS fired!" % label)
        if not label.startswith("wall"):
            self.assertEqual(res["chips"], 1, "%s duplicate/missing header chip: %s" % (label, res["chips"]))
        errs = [e for e in cdp.console_errors if not (allow_409_503 and any(c in e for c in ("409", "503")))]
        self.assertEqual(errs, [], "%s %dpx JS errors: %s" % (label, vw, errs))

    def test_fit_themes_widths_and_tv_view(self):
        stub = HideStub()
        port = self._start(stub)
        cdp = rf.CdpClient(BROWSER, width=1280, height=900)
        self.addCleanup(cdp.close)
        cdp.call("Runtime.enable")
        cdp.call("Log.enable")
        url = "http://127.0.0.1:%d/portal/ops" % port

        for theme in ("light", "dark"):
            for vw in (1280, 800):
                cdp.set_viewport(vw, 900)
                cdp.console_errors.clear()
                cdp.go(url + "#overview")
                cdp.wait_js("!!document.querySelector('.hx-chip')", timeout=10)
                cdp.js("document.documentElement.setAttribute('data-theme', %s)" % json.dumps(theme))
                chip_txt = cdp.js("document.querySelector('.hx-chip').textContent")
                self.assertIn("2 hidden", chip_txt)
                self.assertIn("3 ignored", chip_txt)
                self.assertIn("2 critical kept out of sight", chip_txt)
                self._check_fit(cdp, "overview-" + theme, vw)

                # VMware tab (datastore grey row + rule bar)
                cdp.js("location.hash='#vmware'")
                cdp.wait_js("!!document.querySelector('.hx-ds-rulebar')", timeout=10)
                self._check_fit(cdp, "vmware-" + theme, vw)

                # NetApp tab (Hide col + Ignored chip + aggregate cascade)
                cdp.js("location.hash='#netapp'")
                cdp.wait_js("!!document.querySelector('.hx-hide-btn')", timeout=10)
                self._check_fit(cdp, "netapp-" + theme, vw)

                # Sheet: Objects, Rules, History + C comparison table
                cdp.js("document.querySelector('.hx-chip').click()")
                cdp.wait_js("!!document.querySelector('.hx-vs')", timeout=10)
                sheet_txt = cdp.js("document.querySelector('.gl-sheet').innerText")
                self.assertIn("Hide vs Ignore: what counts where", sheet_txt)
                self.assertIn("E-mail reports still list these objects.", sheet_txt)
                self.assertNotIn("bad", cdp.js("window.__xss ? 'XSS' : ''"))
                self._check_fit(cdp, "sheet-objects-" + theme, vw)

                cdp.js("document.querySelector('[data-hx-tab=\"rules\"]').click()")
                cdp.wait_js("!!document.querySelector('.hx-rule')", timeout=10)
                self._check_fit(cdp, "sheet-rules-" + theme, vw)

                cdp.js("document.querySelector('[data-hx-tab=\"history\"]').click()")
                cdp.wait_js("!!document.querySelector('.hx-row.hist')", timeout=10)
                ht = cdp.js("document.querySelector('.gl-sheet').innerText")
                self.assertIn("10,000 rows or 90 days", ht)
                self.assertIn("End date passed", ht)
                self._check_fit(cdp, "sheet-history-" + theme, vw)

                # TV view — Director Decision #2: red cue stays visible even when calm
                stub.force_calm = True
                cdp.go(url + "?wall=1")
                cdp.wait_js("!!document.querySelector('.hx-wall-crit')", timeout=10)
                wall_txt = cdp.js("document.querySelector('.a-wall').innerText")
                self.assertIn("critical kept out of sight", wall_txt)
                self.assertIn("Ignored, not counted", wall_txt)
                self._check_fit(cdp, "wall-" + theme, vw)
                stub.force_calm = False

    def test_flows_unpin_rules_reader_conflicts_and_luns(self):
        stub = HideStub()
        port = self._start(stub)
        cdp = rf.CdpClient(BROWSER, width=1280, height=900)
        self.addCleanup(cdp.close)
        cdp.call("Runtime.enable")
        cdp.call("Log.enable")
        url = "http://127.0.0.1:%d/portal/ops" % port

        # 1. History pagination (30 + Show more)
        cdp.go(url + "#netapp/hidden/history")
        cdp.wait_js("document.querySelectorAll('.hx-row.hist').length === 30", timeout=10)
        cdp.js("[...document.querySelectorAll('.gl-sheet button')].find(b => b.textContent.includes('Show more')).click()")
        cdp.wait_js("document.querySelectorAll('.hx-row.hist').length > 30", timeout=10)

        # 2. LUN list + hidden LUN fold + deep link #netapp/lun/<id>
        cdp.go(url + "#netapp/lun/na-sitea-01%3Asvm_a%3Avol_lun_01%3Alun_02")
        cdp.wait_js("!!document.querySelector('.hx-lun-selected')", timeout=10)
        self.assertIn("1 hidden LUN", cdp.js("document.querySelector('.gl-sheet').innerText"))

        # 3. Rule bar exact match vs negative substring/combined filter check
        cdp.go(url + "#netapp/list/svm%3Dsvm_lab")
        cdp.wait_js("!!document.querySelector('.hx-rulebar:not(.hx-ds-rulebar)')", timeout=10)
        self.assertIn("Make these 2 a rule", cdp.js("document.querySelector('.hx-rulebar:not(.hx-ds-rulebar)').textContent"))
        # Combined filter (svm + state) must NOT offer a wider rule
        cdp.go(url + "#netapp/list/svm%3Dsvm_lab%26state%3Dok")
        cdp.wait_js("!!document.querySelector('#vp-vols')", timeout=10)
        self.assertFalse(cdp.js("!!document.querySelector('.hx-rulebar:not(.hx-ds-rulebar)')"))
        # the VMware pane is drawn with the hide list too while another tab is open (a tab switch does not draw it again)
        self.assertTrue(cdp.js("!!document.querySelector('.hx-ds-rulebar')"))
        # Substring q must NOT offer a wider rule
        cdp.go(url + "#netapp/list/q%3Dlab")
        cdp.wait_js("!!document.querySelector('#vp-vols')", timeout=10)
        self.assertFalse(cdp.js("!!document.querySelector('.hx-rulebar:not(.hx-ds-rulebar)')"))

        # Prefill rule from exact SVM bar + preview + save + exception
        cdp.go(url + "#netapp/list/svm%3Dsvm_lab")
        cdp.wait_js("!!document.querySelector('.hx-rbar-btn')", timeout=10)
        cdp.js("document.querySelector('.hx-rbar-btn').click()")
        cdp.wait_js("document.querySelector('#hx-rule-preview-box') && document.querySelector('#hx-rule-preview-box').textContent.includes('Covers 2 now')", timeout=10)
        cdp.js("""(() => {
          const s = document.querySelector('#hx-rule-form-wrap select[aria-label="Why"]');
          s.value = 'test'; s.dispatchEvent(new Event('change', {bubbles: true}));
        })()""")
        cdp.js("[...document.querySelectorAll('#hx-rule-form-wrap button')].find(b => b.textContent.includes('Save the rule')).click()")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.hx-rule').length >= 2", timeout=10))
        # Open + Add a rule, type unsaved Other note, trigger refresh -> form stays intact
        cdp.js("[...document.querySelectorAll('.gl-sheet button')].find(b => b.textContent.includes('Add a rule')).click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('#hx-rule-form-wrap select[aria-label=\"Kind of group\"]')", timeout=10))
        cdp.js("""(() => {
          const sc = document.querySelector('#hx-rule-form-wrap select[aria-label="Kind of group"]');
          sc.value = 'svm'; sc.dispatchEvent(new Event('change', {bubbles: true}));
        })()""")
        self.assertTrue(cdp.wait_js("!!document.querySelector('#hx-rule-form-wrap select[aria-label=\"Which group\"]')", timeout=10))
        cdp.js("""(() => {
          const v = document.querySelector('#hx-rule-form-wrap select[aria-label="Which group"]');
          v.value = 'svm_lab'; v.dispatchEvent(new Event('change', {bubbles: true}));
        })()""")
        self.assertTrue(cdp.wait_js("!!document.querySelector('#hx-rule-form-wrap select[aria-label=\"Why\"]')", timeout=10))
        cdp.js("""(() => {
          const s = document.querySelector('#hx-rule-form-wrap select[aria-label="Why"]');
          s.value = 'other'; s.dispatchEvent(new Event('change', {bubbles: true}));
          const n = document.querySelector('#hx-rule-form-wrap input[aria-label="Short note"]');
          n.value = 'keep me'; n.dispatchEvent(new Event('input', {bubbles: true}));
        })()""")
        cdp.js("window.__viOps.refresh()")
        time.sleep(0.3)
        self.assertEqual(cdp.js("document.querySelector('#hx-rule-form-wrap input[aria-label=\"Short note\"]').value"), "keep me")
        cdp.js("[...document.querySelectorAll('#hx-rule-form-wrap button')].find(b => b.textContent.trim() === 'Cancel').click()")
        # Undo toast check + Not this one exception
        self.assertTrue(cdp.wait_js("!!document.querySelector('.hx-rule')", timeout=10))
        cdp.js("[...document.querySelectorAll('.hx-rule button')].find(b => b.textContent.includes('Not this one')).click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.hx-rule-cov-row button')", timeout=10))
        cdp.js("document.querySelector('.hx-rule-cov-row button').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.vp-undo:not([hidden])')", timeout=10))

        # 4. Bulk ticks with can_hide=True, can_pin=False (no Pin button in tickbar)
        stub.can_pin = False
        cdp.go("about:blank")
        cdp.go(url + "#netapp")
        cdp.wait_js("document.querySelectorAll('.vp-tick input[data-tick]').length > 0", timeout=10)
        cdp.js("document.querySelector('.vp-tick input[data-tick]').click()")
        cdp.wait_js("!!document.querySelector('.hx-tickbtn')", timeout=10)
        self.assertFalse(cdp.js("!!document.querySelector('[data-pin-ticked]')"))
        stub.can_pin = True

        # 5. Director Decision #1: Two-step Unpin and hide — partial failure (unpin OK, hide fails)
        cdp.go("about:blank")
        cdp.go(url + "#netapp/vol/na-sitea-01%3Asvm_a%3Avol_pinned_01")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.gl-sheet [data-hx-open=\"vol|na-sitea-01:svm_a:vol_pinned_01\"]')", timeout=10))
        cdp.js("document.querySelector('.gl-sheet [data-hx-open=\"vol|na-sitea-01:svm_a:vol_pinned_01\"]').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.hx-pop')", timeout=10))
        self.assertIn("Pinned: unpin first", cdp.js("document.querySelector('.hx-pop').innerText"))
        cdp.js("""(() => {
          const s = document.querySelector('.hx-pop select[aria-label="Why"]');
          s.value = 'retire'; s.dispatchEvent(new Event('change', {bubbles: true}));
        })()""")
        # Auto-refresh during edit preserves unsaved pop-up input
        cdp.js("window.__viOps.refresh()")
        time.sleep(0.3)
        self.assertEqual(cdp.js("document.querySelector('.hx-pop select[aria-label=\"Why\"]').value"), "retire")
        stub.fail_next_hide = (503, "SA-HIDE-08", "Changes could not be saved \u2014 check the portal data volume.")
        cdp.js("[...document.querySelectorAll('.hx-pop button')].find(b => b.textContent.includes('Unpin and hide')).click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.hx-pop').innerText.includes('Step 1: Unpin')", timeout=10))
        cdp.js("[...document.querySelectorAll('.hx-pop button')].find(b => b.textContent.includes('Confirm: unpin then hide')).click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.hx-pop .hx-pop-err') && document.querySelector('.hx-pop .hx-pop-err').textContent.includes('Unpinned, but Hide failed')", timeout=10))
        self.assertFalse(stub._is_pinned("vol", "na-sitea-01:svm_a:vol_pinned_01"))
        self.assertIn("stays unpinned and shown", cdp.js("document.querySelector('.hx-pop .hx-pop-err').textContent"))

        # 6. Escape closes pop-up first (leaving detail sheet open)
        cdp.js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))")
        self.assertTrue(cdp.wait_js("!document.querySelector('.hx-pop')", timeout=10))
        self.assertTrue(cdp.js("!!document.querySelector('.gl-sheet') && !document.querySelector('.gl-sheet').hidden"))

        # 7. Reader mode (no change buttons, exact contact line)
        stub.can_hide = False
        cdp.go("about:blank")
        cdp.go(url + "#netapp/hidden/objects")
        cdp.wait_js("!!document.querySelector('.hx-ro')", timeout=10)
        ro_txt = cdp.js("document.querySelector('.gl-sheet').innerText")
        self.assertIn("You can look, not change. Ask Team Ops for Hide in Admin > Access.", ro_txt)
        self.assertFalse(cdp.js("[...document.querySelectorAll('.gl-sheet button')].some(b => /Bring back|Add a rule|Save/.test(b.textContent))"))
        stub.can_hide = True

        # 8. Damaged list banner (SA-HIDE-07)
        stub.damaged = True
        cdp.console_errors.clear()
        cdp.go("about:blank")
        cdp.go(url + "#overview")
        cdp.wait_js("!!document.querySelector('#vn-hide-err')", timeout=10)
        self.assertIn("SA-HIDE-07", cdp.js("document.querySelector('#vn-hide-err').textContent"))
        stub.damaged = False

    def test_large_list_conflict_and_reduced_motion(self):
        stub = HideStub()
        # Inject 5,000 rows into stub hide doc to verify chunked folding stays fast and fits
        extra_rows = []
        for i in range(5000):
            extra_rows.append({"kind": "vol", "id": "na-sitea-01:svm_bulk:v%05d" % i, "name": "v%05d" % i, "site": "SITEA", "where": "na-sitea-01 \u00b7 svm_bulk", "sev": "ok", "availability": "", "state": {"mode": "hide", "via": "item", "src": "e2", "quiet": True, "hidden": True, "back": False, "pinKept": False, "critKept": False, "exception": False}})
        orig_hide_doc = stub.hide_doc
        stub.hide_doc = lambda: dict(orig_hide_doc(), rows=extra_rows)
        port = self._start(stub)
        cdp = rf.CdpClient(BROWSER, width=1280, height=900)
        self.addCleanup(cdp.close)
        cdp.call("Runtime.enable")
        cdp.call("Log.enable")
        cdp.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-reduced-motion", "value": "reduce"}])
        url = "http://127.0.0.1:%d/portal/ops" % port
        cdp.go(url + "#netapp/hidden/objects")
        cdp.wait_js("document.querySelectorAll('.hx-row').length === 8", timeout=10)
        anim = cdp.js("getComputedStyle(document.querySelector('.hx-dot')).animationName")
        self.assertEqual(anim, "none")
        self._check_fit(cdp, "bulk-5000", 1280)

        # Conflict SA-HIDE-04 returns 409 and updates revision
        stub.hide_doc = orig_hide_doc
        cdp.console_errors.clear()
        cdp.go(url + "#netapp")
        cdp.wait_js("!!document.querySelector('[data-hx-open=\"aggr|na-siteb-01:aggr1_siteb\"]')", timeout=10)
        cdp.js("document.querySelector('[data-hx-open=\"aggr|na-siteb-01:aggr1_siteb\"]').click()")
        cdp.wait_js("!!document.querySelector('.hx-pop')", timeout=10)
        self.assertIn("Hiding an aggregate hides its volumes too", cdp.js("document.querySelector('.hx-pop').innerText"))
        # Simulate another operator saving first
        stub.rev += 1
        cdp.js("""(() => {
          const s = document.querySelector('.hx-pop select[aria-label="Why"]');
          s.value = 'copy'; s.dispatchEvent(new Event('change', {bubbles: true}));
          [...document.querySelectorAll('.hx-pop button')].find(b => b.textContent.includes('Save for the team')).click();
        })()""")
        cdp.wait_js("document.querySelector('.hx-pop .hx-pop-err') && document.querySelector('.hx-pop .hx-pop-err').textContent.includes('SA-HIDE-04')", timeout=10)

    def test_look_fixes_1280_and_800(self):
        stub = HideStub()
        # Mutate only this stub instance so existing test counts stay intact:
        # 1) Add LONG_VOL as hidden so Objects sheet tests single-line ellipsis on an ~80-char name.
        stub.entries.append({
            "id": "e6", "kind": "vol", "ref": "na-sitea-01:svm_a:" + LONG_VOL, "name": LONG_VOL,
            "site": "SITEA", "where": "na-sitea-01 \u00b7 svm_a",
            "mode": "hide", "reason": "retire", "note": "", "until": "", "crit": "stay",
            "by": OP1, "at": NOW_ISO,
        })
        # 2) Add a second rule so the new rule form and preview sit below the fold on Rules tab.
        stub.rules.append({
            "id": "r2", "scope": "prefix", "what": "vol", "value": "vol_mix_", "label": "vol_mix_",
            "mode": "ignore", "reason": "test", "note": "", "until": "", "crit": "back",
            "by": OP2, "at": NOW_ISO,
        })
        port = self._start(stub)
        cdp = rf.CdpClient(BROWSER, width=1280, height=900)
        self.addCleanup(cdp.close)
        cdp.call("Runtime.enable")
        cdp.call("Log.enable")
        url = "http://127.0.0.1:%d/portal/ops" % port

        def assert_tags_uncut(label, vw):
            bad = cdp.js("""(() => {
              const out = [];
              for (const el of document.querySelectorAll('.hx-tag')) {
                const st = getComputedStyle(el);
                if (el.hidden || st.display === 'none' || st.visibility === 'hidden' || el.offsetParent === null) continue;
                const tol = %d >= 1200 ? 0 : 1;
                if (el.scrollWidth > el.clientWidth + tol) {
                  out.push({txt: (el.textContent || '').trim(), sw: el.scrollWidth, cw: el.clientWidth, title: el.getAttribute('title') || ''});
                }
              }
              return out;
            })()""" % vw)
            self.assertEqual(bad, [], "%s %dpx clipped .hx-tag: %s" % (label, vw, bad))

        def assert_pop_notes_plain(label, vw):
            info = cdp.js("""(() => {
              const pop = document.querySelector('.hx-pop');
              if (!pop) return {missing: true, notes: []};
              const notes = [...pop.querySelectorAll('p.hx-note')].map(p => {
                const st = getComputedStyle(p);
                const pr = p.getBoundingClientRect();
                const par = p.parentElement.getBoundingClientRect();
                return {
                  txt: (p.textContent || '').trim().slice(0, 60),
                  borderTopStyle: st.borderTopStyle,
                  cursor: st.cursor,
                  sh: p.scrollHeight, ch: p.clientHeight,
                  sw: p.scrollWidth, cw: p.clientWidth,
                  bottom: Math.round(pr.bottom), parBottom: Math.round(par.bottom),
                };
              });
              return {missing: false, notes};
            })()""")
            self.assertFalse(info["missing"], "%s %dpx popover missing" % (label, vw))
            self.assertGreater(len(info["notes"]), 0, "%s %dpx expected at least one p.hx-note" % (label, vw))
            for n in info["notes"]:
                self.assertEqual(n["borderTopStyle"], "none", "%s %dpx p.hx-note has input border: %s" % (label, vw, n))
                self.assertNotEqual(n["cursor"], "text", "%s %dpx p.hx-note has text cursor: %s" % (label, vw, n))
                self.assertLessEqual(n["sh"], n["ch"] + 1, "%s %dpx p.hx-note vertically clipped: %s" % (label, vw, n))
                self.assertLessEqual(n["sw"], n["cw"] + 1, "%s %dpx p.hx-note horizontally clipped: %s" % (label, vw, n))
                self.assertLessEqual(n["bottom"], n["parBottom"] + 1, "%s %dpx p.hx-note overflows parent bottom: %s" % (label, vw, n))

        for vw in (1280, 800):
            cdp.set_viewport(vw, 900)
            cdp.console_errors.clear()

            # Navigate to #netapp in light theme and expand aggr1_sitea so vol_ign_pin is visible
            cdp.go(url + "#netapp")
            cdp.wait_js("!!document.querySelector('.hx-chip') && !!document.querySelector('.hx-hide-btn')", timeout=10)
            cdp.js("document.documentElement.setAttribute('data-theme', 'light')")
            cdp.js("""(() => {
              const b = document.querySelector('[data-fold-tog="pc:all:na-sitea-01:aggr1_sitea"]');
              if (b && b.getAttribute('aria-expanded') !== 'true') b.click();
            })()""")
            self.assertTrue(cdp.wait_js("!!document.querySelector('tr[data-vn-key^=\"pc:vol:na-sitea-01:svm_a:vol_ign_pin:\"]')", timeout=10))

            # Check 2: State column shows real state; Hide column owns tags; no tag clipped
            row_info = cdp.js("""(() => {
              function rowOf(volId) {
                const tr = document.querySelector('tr[data-vn-key^="pc:vol:' + volId + ':"]');
                if (!tr) return null;
                const st = tr.querySelector('td.pc-state');
                const hxTag = tr.querySelector('td.hx-col .hx-tag');
                return {
                  stateTxt: st ? (st.textContent || '').trim() : '',
                  tagTxt: hxTag ? (hxTag.textContent || '').trim() : '',
                  tagFontSize: hxTag ? getComputedStyle(hxTag).fontSize : '',
                  tagTitle: hxTag ? (hxTag.getAttribute('title') || '') : '',
                  btnTitle: (tr.querySelector('td.hx-col .hx-state-btn') || {}).title || '',
                };
              }
              return {
                critBack: rowOf('na-sitea-01:svm_a:vol_crit_back'),
                ignPin: rowOf('na-sitea-01:svm_a:vol_ign_pin'),
              };
            })()""")
            self.assertIsNotNone(row_info["critBack"], "vol_crit_back row missing at %dpx" % vw)
            self.assertIsNotNone(row_info["ignPin"], "vol_ign_pin row missing at %dpx" % vw)
            self.assertIn("Critical", row_info["critBack"]["stateTxt"])
            self.assertNotIn("Back: critical", row_info["critBack"]["stateTxt"])
            self.assertIn("Warning", row_info["ignPin"]["stateTxt"])
            self.assertNotIn("Ignored", row_info["ignPin"]["stateTxt"])
            self.assertIn("Back: critical", row_info["critBack"]["tagTxt"])
            if vw >= 1200:
                self.assertNotEqual(row_info["critBack"]["tagFontSize"], "0px", "Back: critical tag hidden at 1280px")
            else:
                self.assertEqual(row_info["critBack"]["tagFontSize"], "0px", "Expected icon-only tag at 800px")
                self.assertTrue(bool(row_info["critBack"]["tagTitle"] or row_info["critBack"]["btnTitle"]))
            assert_tags_uncut("netapp", vw)

            # Check 5: the Hidden list chip matches the header chip (page-wide); Ignored is this list's own filter
            chip_nums = cdp.js("""(() => {
              const hdr = (document.querySelector('.hx-chip') || {}).textContent || '';
              const hm = hdr.match(/(\\d+)\\s+hidden/);
              const im = hdr.match(/(\\d+)\\s+ignored/);
              const listHid = document.querySelector('[data-vn-key="vfc:hidden"] b');
              const listIgn = document.querySelector('[data-vn-key="vfc:ignored"] b');
              return {
                hdrHidden: hm ? Number(hm[1]) : 0,
                hdrIgnored: im ? Number(im[1]) : 0,
                listHidden: listHid ? Number(listHid.textContent.trim()) : null,
                listIgnored: listIgn ? Number(listIgn.textContent.trim()) : null,
              };
            })()""")
            self.assertEqual(chip_nums["listHidden"], chip_nums["hdrHidden"], "%dpx list Hidden chip != header: %s" % (vw, chip_nums))
            # the Ignored chip is a filter of this list: its number is what the click shows, not the page-wide one
            self.assertTrue(0 < chip_nums["listIgnored"] <= chip_nums["hdrIgnored"], "%dpx list Ignored chip: %s" % (vw, chip_nums))
            cdp.js("document.querySelector('[data-vn-key=\"vfc:ignored\"]').click()")
            cdp.wait_js("(document.querySelector('[data-vn-key=\"vfc:ignored\"]') || {}).getAttribute && document.querySelector('[data-vn-key=\"vfc:ignored\"]').getAttribute('aria-pressed') === 'true'", timeout=10)
            shown = cdp.js("""(() => {
              const ids = new Set();
              document.querySelectorAll('[data-hx-open^="vol|"]').forEach((b) => { if (!b.closest('.gl-sheet')) ids.add(b.getAttribute('data-hx-open')); });
              return ids.size;
            })()""")
            self.assertEqual(shown, chip_nums["listIgnored"], "%dpx Ignored chip says %s, the click shows %s volumes" % (vw, chip_nums["listIgnored"], shown))
            cdp.js("document.querySelector('[data-vn-key=\"vfc:ignored\"]').click()")
            cdp.wait_js("document.querySelector('[data-vn-key=\"vfc:ignored\"]').getAttribute('aria-pressed') === 'false'", timeout=10)

            # Check 1 + 6(a) + 6(c): compact pinned popover reason, unpin wording, plain p.hx-note
            cdp.js("document.querySelector('[data-hx-open=\"vol|na-sitea-01:svm_a:vol_ign_pin\"]').click()")
            cdp.wait_js("!!document.querySelector('.hx-pop')", timeout=10)
            pin_reason = cdp.js("""(() => {
              const el = document.querySelector('.hx-pop .hx-form.compact .hx-mode.off small');
              if (!el) return null;
              return {txt: (el.textContent || '').trim(), display: getComputedStyle(el).display, h: el.offsetHeight};
            })()""")
            self.assertIsNotNone(pin_reason, "%dpx compact pinned reason element missing" % vw)
            self.assertNotEqual(pin_reason["display"], "none", "%dpx compact pinned reason hidden" % vw)
            self.assertGreater(pin_reason["h"], 0, "%dpx compact pinned reason has zero height" % vw)
            self.assertEqual(pin_reason["txt"], "Pinned: unpin first")

            # Click "Unpin and hide" to inspect Step 1/2 wording and note style
            cdp.js("[...document.querySelectorAll('.hx-pop button')].find(b => b.textContent.includes('Unpin and hide')).click()")
            cdp.wait_js("!!document.querySelector('.hx-pop .hx-unpin-steps')", timeout=10)
            unpin_txt = cdp.js("document.querySelector('.hx-pop .hx-unpin-steps').innerText")
            self.assertIn("Two steps: unpin, then hide", unpin_txt)
            self.assertNotIn("not atomic", unpin_txt)
            assert_pop_notes_plain("unpin-pop", vw)

            # Aggregate cascade note
            cdp.js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))")
            cdp.wait_js("!document.querySelector('.hx-pop')", timeout=10)
            cdp.js("document.querySelector('[data-hx-open=\"aggr|na-siteb-01:aggr1_siteb\"]').click()")
            cdp.wait_js("!!document.querySelector('.hx-pop')", timeout=10)
            assert_pop_notes_plain("aggr-pop", vw)
            cdp.js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))")
            cdp.wait_js("!document.querySelector('.hx-pop')", timeout=10)

            # Check 3: "Hidden and ignored" sheet object names on one line with ellipsis + title
            cdp.js("document.querySelector('.hx-chip').click()")
            cdp.wait_js("!!document.querySelector('.gl-sheet .hx-name')", timeout=10)
            assert_tags_uncut("sheet-objects", vw)
            names_info = cdp.js("""(() => {
              const items = [...document.querySelectorAll('.gl-sheet .hx-name')].filter(el => el.offsetParent !== null).map(el => {
                const st = getComputedStyle(el);
                const r = el.getBoundingClientRect();
                return {
                  txt: (el.textContent || '').trim(),
                  title: (el.getAttribute('title') || '').trim(),
                  whiteSpace: st.whiteSpace,
                  textOverflow: st.textOverflow,
                  overflowX: st.overflowX,
                  rects: el.getClientRects().length,
                  h: Math.round(r.height),
                  sw: el.scrollWidth,
                  cw: el.clientWidth,
                };
              });
              return items;
            })()""")
            self.assertGreater(len(names_info), 0, "%dpx no .hx-name rows in sheet" % vw)
            long_hit = None
            for nm in names_info:
                self.assertEqual(nm["whiteSpace"], "nowrap", "%dpx .hx-name wrapped: %s" % (vw, nm))
                self.assertEqual(nm["textOverflow"], "ellipsis", "%dpx .hx-name missing ellipsis: %s" % (vw, nm))
                self.assertEqual(nm["overflowX"], "hidden", "%dpx .hx-name overflowX not hidden: %s" % (vw, nm))
                self.assertEqual(nm["rects"], 1, "%dpx .hx-name multi-line rects: %s" % (vw, nm))
                self.assertLessEqual(nm["h"], 24, "%dpx .hx-name too tall: %s" % (vw, nm))
                self.assertTrue(bool(nm["title"]), "%dpx .hx-name missing title: %s" % (vw, nm))
                if LONG_VOL in nm["txt"]:
                    long_hit = nm
            self.assertIsNotNone(long_hit, "%dpx LONG_VOL missing from Hidden and ignored sheet" % vw)
            self.assertGreater(long_hit["sw"], long_hit["cw"], "%dpx expected LONG_VOL to be ellipsized: %s" % (vw, long_hit))

            # Check 6(d): New rule form opened from filter bar scrolls into view
            cdp.js("location.hash='#netapp/list/svm%3Dsvm_lab'")
            cdp.wait_js("!!document.querySelector('.hx-rbar-btn')", timeout=10)
            cdp.js("document.querySelector('.hx-rbar-btn').click()")
            cdp.wait_js("document.querySelector('#hx-rule-preview-box') && document.querySelector('#hx-rule-preview-box').textContent.includes('Covers 2 now')", timeout=10)
            time.sleep(0.15)
            rf_pos = cdp.js("""(() => {
              const body = document.querySelector('.gl-sheet-body');
              const rf = document.getElementById('hx-rule-form-wrap');
              const pv = document.getElementById('hx-rule-preview-box');
              const br = body.getBoundingClientRect();
              const rr = rf.getBoundingClientRect();
              const pr = pv.getBoundingClientRect();
              return {
                scrollTop: Math.round(body.scrollTop),
                bodyTop: Math.round(br.top), bodyBottom: Math.round(br.bottom),
                rfTop: Math.round(rr.top), pvTop: Math.round(pr.top), pvBottom: Math.round(pr.bottom),
              };
            })()""")
            self.assertGreater(rf_pos["scrollTop"], 0, "%dpx sheet did not scroll to rule form: %s" % (vw, rf_pos))
            self.assertGreaterEqual(rf_pos["rfTop"], rf_pos["bodyTop"] - 2, "%dpx rule form top above sheet viewport: %s" % (vw, rf_pos))
            self.assertGreaterEqual(rf_pos["pvTop"], rf_pos["bodyTop"] - 2, "%dpx rule preview top above viewport: %s" % (vw, rf_pos))
            self.assertLessEqual(rf_pos["pvBottom"], rf_pos["bodyBottom"] + 2, "%dpx rule preview below fold: %s" % (vw, rf_pos))

            # Check 4: Datastores table at 800 with Hide column keeps "Used (limits)" header uncut
            cdp.js("location.hash='#vmware'")
            cdp.wait_js("!!document.querySelector('.hx-ds-rulebar') && !!document.querySelector('.gl-tbl')", timeout=10)
            assert_tags_uncut("vmware", vw)
            ds_hdr = cdp.js("""(() => {
              const th = [...document.querySelectorAll('.gl-tbl th.bar')].find(x => (x.textContent || '').trim().startsWith('Used ('));
              if (!th) return null;
              const tbl = th.closest('table');
              const vmsTh = tbl.querySelector('th.ds-vms');
              return {
                txt: th.textContent.trim(),
                sw: th.scrollWidth, cw: th.clientWidth,
                vmsDisplay: vmsTh ? getComputedStyle(vmsTh).display : 'missing',
              };
            })()""")
            self.assertIsNotNone(ds_hdr, "%dpx Datastores 'Used (...)' header missing" % vw)
            self.assertLessEqual(ds_hdr["sw"], ds_hdr["cw"] + 1, "%dpx Datastores Used header cut: %s" % (vw, ds_hdr))
            if vw <= 900:
                self.assertEqual(ds_hdr["vmsDisplay"], "none", "%dpx expected ds-vms column hidden" % vw)
                cdp.js("[...document.querySelectorAll('.gl-tbl a.gl-name')].find(a => a.textContent.trim() === 'DS-SITEA-PROD01').click()")
                cdp.wait_js("!!document.querySelector('.gl-sheet') && !document.querySelector('.gl-sheet').hidden && document.querySelector('.gl-sheet').innerText.includes('DS-SITEA-PROD01')", timeout=10)
                ds_sheet = cdp.js("document.querySelector('.gl-sheet').innerText")
                self.assertIn("VMs", ds_sheet)
                self.assertIn("4 (1 P1)", ds_sheet)
            else:
                self.assertNotEqual(ds_hdr["vmsDisplay"], "none", "%dpx expected ds-vms column visible" % vw)

            # Check 6(b): TV view red cue dot and text together, left aligned
            stub.force_calm = True
            cdp.go(url + "?wall=1")
            cdp.wait_js("!!document.querySelector('.hx-wall-crit')", timeout=10)
            tv_cue = cdp.js("""(() => {
              const bar = document.querySelector('.hx-wall-crit');
              const dot = bar.querySelector('.hx-dot');
              const txt = bar.querySelector('.num');
              const dr = dot.getBoundingClientRect();
              const rng = document.createRange();
              rng.selectNodeContents(txt);
              const tr = rng.getBoundingClientRect();
              return {
                textAlign: getComputedStyle(txt).textAlign,
                gap: Math.round(tr.left - dr.right),
              };
            })()""")
            self.assertIn(tv_cue["textAlign"], ("left", "start"), "%dpx TV red cue text not left-aligned: %s" % (vw, tv_cue))
            self.assertGreaterEqual(tv_cue["gap"], 0, "%dpx TV red cue overlaps dot: %s" % (vw, tv_cue))
            self.assertLessEqual(tv_cue["gap"], 24, "%dpx TV red cue sits apart from dot: %s" % (vw, tv_cue))
            self._check_fit(cdp, "wall-look", vw)
            stub.force_calm = False


if __name__ == "__main__":
    unittest.main(verbosity=1)
