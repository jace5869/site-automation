#!/usr/bin/env python3
"""1.150.0: Unit & HTTP tests for ANCC Operations (VI + NetApp) model, AAP action
contract, role gating, and server-side per-tile/alert feedback store.
Placeholder data only (xa01, xb02, corp.example.mil, 192.0.2.x).
"""
import io
import json
import os
import shutil
import stat
import sys
import tempfile
import time
from page_access_fixture import grant_pages
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FILES = os.path.join(ROOT, "roles", "site_portal_stack", "files")
sys.path[:0] = [
    os.path.join(ROOT, "plugins", "module_utils"),
    os.path.join(ROOT, "plugins", "filter"),
    FILES,
]

import ops_match  # noqa: E402
import ops_model  # noqa: E402
import site_portal as sp  # noqa: E402

NOW = 1764500000.0
TB = 1024 ** 4
ADMIN_CN = "OPS.ADMIN.A.1000000001"
RUNNER_CN = "OPS.RUNNER.B.1000000002"
VIEWER_CN = "OPS.VIEWER.C.1000000003"


def _make_sample_view(now=NOW):
    ser1 = "800015100001"
    naa1 = ops_match.serial_to_naa(ser1)
    vc1_snap = {
        "site": "xa01",
        "cert_days": 19,
        "svc_health": {"healthy": 14, "total": 14, "note": "All vCenter services running"},
        "clusters": [
            {"name": "CL-XA01-PROD", "vsan": True, "ha": True, "hosts": ["esx-xa01-01.corp.example.mil", "esx-xa01-02.corp.example.mil", "esx-xa01-03.corp.example.mil", "esx-xa01-04.corp.example.mil"]},
        ],
        "hosts": [
            {
                "name": "esx-xa01-01.corp.example.mil", "cluster": "CL-XA01-PROD", "state": "connected", "maint": False,
                "cpu_pct": 54.0, "mem_pct": 68.0, "latency_ms": 2.4, "net_gbps": 3.2, "ip": "192.0.2.11",
                "vms": ["dc01-xa01.corp.example.mil", "app-xa01-01"], "datastores": ["DS-XA01-NVME-01"],
                "snapshots": {"count": 1, "oldest_days": 4, "size_gb": 18},
            },
            {
                "name": "esx-xa01-02.corp.example.mil", "cluster": "CL-XA01-PROD", "state": "connected", "maint": False,
                "cpu_pct": 94.0, "mem_pct": 91.0, "latency_ms": 17.5, "net_gbps": 6.1, "ip": "192.0.2.12",
                "vms": ["pay-xa01-02"], "datastores": ["DS-XA01-NVME-01"],
                "snapshots": {"count": 3, "oldest_days": 21, "size_gb": 420},
                "triggered": [["Host memory status", "yellow"]],
            },
            {
                "name": "esx-xa01-03.corp.example.mil", "cluster": "CL-XA01-PROD", "state": "connected", "maint": True,
                "maint_reason": "Planned ESXi patch window", "cpu_pct": 6.0, "mem_pct": 14.0, "latency_ms": 0.4,
                "ip": "192.0.2.13", "vms": [], "datastores": ["DS-XA01-NVME-01"],
                "triggered": [["Host hardware fan status", "red"]],  # MUST be suppressed in maintenance
            },
            {
                "name": "esx-xa01-04.corp.example.mil", "cluster": "CL-XA01-PROD", "state": "notResponding", "maint": False,
                "since": now - 2280, "cpu_pct": None, "mem_pct": None, "ip": "192.0.2.14",
                "vms": ["dc02-xa01.corp.example.mil", "sql-xa01-01"], "datastores": ["DS-XA01-NVME-01"],
            },
        ],
        "datastores": [
            {
                "name": "DS-XA01-NVME-01", "type": "VMFS", "capacity": 30 * TB, "free": 2 * TB,
                "accessible": True, "shared": True, "vmfs_extents": [naa1],
                "hosts": ["esx-xa01-01.corp.example.mil", "esx-xa01-02.corp.example.mil", "esx-xa01-04.corp.example.mil"],
                "vms": 5, "vm_names": ["dc01-xa01.corp.example.mil", "dc02-xa01.corp.example.mil", "pay-xa01-02", "sql-xa01-01", "app-xa01-01"],
            },
        ],
        "vms": [
            {"name": "dc01-xa01.corp.example.mil", "host": "esx-xa01-01.corp.example.mil", "power": "poweredOn", "conn": "connected", "heartbeat": "green", "tools": "guestToolsRunning", "cpu_pct": 22},
            {"name": "app-xa01-01", "host": "esx-xa01-01.corp.example.mil", "power": "poweredOn", "conn": "connected", "heartbeat": "green", "tools": "guestToolsRunning", "cpu_pct": 30},
            {"name": "pay-xa01-02", "host": "esx-xa01-02.corp.example.mil", "power": "poweredOn", "conn": "connected", "heartbeat": "green", "tools": "guestToolsRunning", "cpu_pct": 100.0},
            {"name": "dc02-xa01.corp.example.mil", "host": "esx-xa01-04.corp.example.mil", "power": "poweredOn", "conn": "inaccessible", "heartbeat": "red", "tools": "guestToolsNotRunning", "cpu_pct": 0},
            {"name": "sql-xa01-01", "host": "esx-xa01-04.corp.example.mil", "power": "poweredOn", "conn": "disconnected", "heartbeat": "red", "tools": "guestToolsNotRunning", "cpu_pct": 0},
        ],
    }
    vc2_snap = {
        "site": "xb02",
        "cert_days": 140,
        "svc_health": {"healthy": 13, "total": 14, "note": "vpxd-svcs restarting"},
        "clusters": [
            {"name": "CL-XB02-CORE", "vsan": False, "ha": True, "hosts": ["esx-xb02-01.corp.example.mil", "esx-xb02-02.corp.example.mil"]},
        ],
        "hosts": [
            {
                "name": "esx-xb02-01.corp.example.mil", "cluster": "CL-XB02-CORE", "state": "connected", "maint": False,
                "cpu_pct": 42.0, "mem_pct": 60.0, "latency_ms": 2.0, "ip": "192.0.2.21",
                "vms": ["auth-xb02-01"], "datastores": ["DS-XB02-DR-01"],
            },
            {
                "name": "esx-xb02-02.corp.example.mil", "cluster": "CL-XB02-CORE", "state": "connected", "maint": False,
                "cpu_pct": 39.0, "mem_pct": 55.0, "latency_ms": 1.6, "ip": "192.0.2.22",
                "vms": [], "datastores": ["DS-XB02-DR-01"],
            },
        ],
        "datastores": [
            {
                "name": "DS-XB02-DR-01", "type": "NFS", "capacity": 20 * TB, "free": 3 * TB,
                "accessible": True, "shared": True, "nas_hosts": ["192.0.2.50"], "nas_path": "/vol_xb02_dr",
                "hosts": ["esx-xb02-01.corp.example.mil", "esx-xb02-02.corp.example.mil"],
                "vms": 1, "vm_names": ["auth-xb02-01"],
            },
        ],
        "vms": [
            {"name": "auth-xb02-01", "host": "esx-xb02-01.corp.example.mil", "power": "poweredOn", "conn": "connected", "heartbeat": "red", "tools": "guestToolsNotRunning", "tools_seen": True, "cpu_pct": 12},
        ],
    }
    ontap_snap = {
        "cluster": "ontap-xa01.corp.example.mil",
        "aggrs": [
            {"name": "aggr1_nvme_xa01", "node": "ontap-xa01-n1", "size": 60 * TB, "used": int(58.8 * TB), "is_root": False},
            {"name": "aggr2_sas_xa01", "node": "ontap-xa01-n2", "size": 100 * TB, "used": int(78 * TB), "is_root": False},
        ],
        "volumes": [
            {"name": "vol_xa01_nvme", "svm": "svm_xa01", "aggr": "aggr1_nvme_xa01", "state": "online", "size": 30 * TB, "used": 28 * TB, "is_svm_root": False},
            {"name": "vol_xb02_dr", "svm": "svm_xb02", "aggr": "aggr2_sas_xa01", "state": "online", "junction": "/vol_xb02_dr", "size": 20 * TB, "used": 17 * TB, "is_svm_root": False},
        ],
        "luns": [
            {"name": "lun_xa01_nvme", "path": "/vol/vol_xa01_nvme/lun_xa01_nvme", "svm": "svm_xa01", "volume": "vol_xa01_nvme", "aggr": "aggr1_nvme_xa01", "serial": ser1, "state": "online", "size": 30 * TB, "used": 28 * TB},
        ],
        "interfaces": [
            {"svm": "svm_xb02", "ip": "192.0.2.50"},
        ],
        "snapmirror": [
            {"src": "svm_xa01:vol_xa01_nvme", "dst": "svm_xb02:vol_xa01_nvme_dr", "state": "snapmirrored", "healthy": True, "lag_s": 80 * 3600},
        ],
    }
    history = {
        ("vc:vc01.corp.example.mil", "host", "esx-xa01-01.corp.example.mil", "cpu"): [(now - 3600 * (12 - i), 40 + i) for i in range(12)],
        ("vc:vc01.corp.example.mil", "host", "esx-xa01-01.corp.example.mil", "mem"): [(now - 3600 * (12 - i), 60 + i * 0.5) for i in range(12)],
    }
    return {
        "sources": {
            "vc:vc01.corp.example.mil": {"kind": "vcenter", "name": "vc01.corp.example.mil", "state": "ok", "at": now - 15, "snap": vc1_snap},
            "vc:vc02.corp.example.mil": {"kind": "vcenter", "name": "vc02.corp.example.mil", "state": "ok", "at": now - 20, "snap": vc2_snap},
            "ontap:ontap-xa01.corp.example.mil": {"kind": "ontap", "name": "ontap-xa01.corp.example.mil", "state": "ok", "at": now - 25, "snap": ontap_snap},
        },
        "history": history,
    }


def _make_sample_fleet(now=NOW):
    return {
        "feed": {"asof": now - 10, "state": "ok"},
        "nodes": [
            {"caption": "esx-xb02-01.corp.example.mil", "ip": "192.0.2.21", "unmanaged": True, "unmanage_from": now - 2 * 3600, "unmanage_until": now + 2 * 3600, "unmanage_reason": "HBA path test", "groups": ["svc_Virtualization_Platform"]},
            {"caption": "esx-xb02-02.corp.example.mil", "ip": "192.0.2.22", "unmanaged": True, "unmanage_from": now - 14 * 3600, "unmanage_until": None, "unmanage_reason": "NIC swap follow-up", "groups": ["svc_Virtualization_Platform"]},
            {"caption": "dc02-xa01.corp.example.mil", "ip": "192.0.2.32", "groups": ["svc_Directory_Services"]},
            {"caption": "sql-xa01-01", "ip": "192.0.2.33", "groups": ["svc_Enterprise_Database"]},
        ],
    }


class OpsModelTests(unittest.TestCase):
    def test_runway_requires_a_day_and_uses_configured_limits(self):
        for span, warn, crit, expected in ((85499, 30, 7, "none"), (85500, 30, 7, "crit"),
                                           (86399, 30, 7, "crit"), (86400, 5, 2, "warn"),
                                           (86400, 3, 1, "ok"), (86400, 10, 4, "crit")):
            samples = [(NOW - span, 50, 100), (NOW, 60, 100)]
            result = ops_model._calc_runway(samples, 100, 40, days_warn=warn, days_crit=crit)
            self.assertEqual(result[2], expected)
        self.assertEqual(ops_model._calc_runway([], 100, 0)[:3], (0, "<1d", "crit"))

    def test_host_certificate_days_and_alerts(self):
        hosts = []
        for i, days in enumerate((76, 40, 18, -3, None, 2, 1, 0), 1):
            host = {"name": "esx%02d.corp.example.mil" % i, "state": "disconnected" if i == 6 else "connected",
                    "maint": i == 7}
            if days is not None:
                host["cert_not_after"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW + (days + 0.75) * 86400))
            hosts.append(host)
        vc = {"kind": "vcenter", "name": "vc01.corp.example.mil", "state": "ok", "at": NOW, "snap": {"hosts": hosts}}
        doc = ops_model.build_ops_model({"sources": {"vc": vc}}, now=NOW, opts={"cert_warn_days": 40, "cert_crit_days": 18})
        rows = {h["short"]: h for c in doc["vcenters"][0]["clusters"] for h in c["hosts"]}
        self.assertEqual([(h["cert_days"], h["cert_state"]) for _, h in sorted(rows.items())], [
            (76, "ok"), (40, "warn"), (18, "crit"), (-3, "crit"), (None, "unknown"), (None, "unknown"), (1, "crit"), (0, "crit")])
        self.assertEqual(rows["esx04"]["cert_note"], "Expired 3d ago")
        for name in ("esx05", "esx06"):
            self.assertEqual(rows[name]["cert_note"], "Not read")
        alerts = [a for level in ("p1", "p2", "p3") for a in doc["alerts"][level] if a["condition"] == "cert_expiry"]
        self.assertCountEqual([(a["pri"], a["title"]) for a in alerts], [
            ("P3", "esx02 SSL Cert: 40d left"), ("P2", "esx03 SSL Cert: 18d left"),
            ("P2", "esx04 SSL Cert: expired"), ("P2", "esx08 SSL Cert: 0d left")])
        for a in alerts:
            self.assertEqual(a["key"], ops_model._alert_key("host", a["object_id"], "cert_expiry"))

    def test_host_ids_use_full_host_and_vcenter_names(self):
        sources = {}
        for vc in ("vc01.corp.example.mil", "vc01.lab.example.mil"):
            sources[vc] = {"kind": "vcenter", "name": vc, "state": "ok", "at": NOW, "snap": {
                "hosts": [{"name": name, "state": "connected"}
                          for name in ("esx01.corp.example.mil", "esx01.lab.example.mil")],
            }}
        doc = ops_model.build_ops_model({"sources": sources}, now=NOW)
        hosts = [h for vc in doc["vcenters"] for c in vc["clusters"] for h in c["hosts"]]
        self.assertEqual(len(hosts), 4)
        self.assertEqual(len({h["id"] for h in hosts}), 4)

    def test_same_named_clusters_stay_distinct_across_datacenters_and_vcenters(self):
        snap = {
            "clusters": [{"name": "Cluster A", "datacenter": "DC A", "ha": False},
                         {"name": "Cluster A", "datacenter": "DC B", "ha": True}],
            "hosts": [{"name": "esx01.corp.example.mil", "cluster": "Cluster A", "datacenter": "DC A"},
                      {"name": "esx02.corp.example.mil", "cluster": "Cluster A", "datacenter": "DC B"}],
        }
        sources = {vc: {"kind": "vcenter", "name": vc, "state": "ok", "at": NOW, "snap": snap}
                   for vc in ("vc01.corp.example.mil", "vc02.corp.example.mil")}
        doc = ops_model.build_ops_model({"sources": sources}, now=NOW)
        self.assertEqual(len(doc["vcenters"]), 2)
        ids = set()
        for vc in doc["vcenters"]:
            self.assertEqual([(c["name"], [h["name"] for h in c["hosts"]]) for c in vc["clusters"]], [
                ("Cluster A", ["esx01.corp.example.mil"]),
                ("Cluster A", ["esx02.corp.example.mil"]),
            ])
            ids.update(c["id"] for c in vc["clusters"])
        self.assertEqual(len(ids), 4)

    def test_model_vcenters_gauges_priorities_maint_ad_and_lineage(self):
        doc = ops_model.build_ops_model(
            _make_sample_view(),
            fleet_snap=_make_sample_fleet(),
            ad_dcs={"dc01-xa01.corp.example.mil", "dc02-xa01.corp.example.mil"},
            opts={"unmanage_flag_hours": 8, "ds_warn": 80, "ds_crit": 90, "aggr_warn": 85, "aggr_crit": 95},
            now=NOW,
            zone="Europe/Berlin",
            enclave="ENCLAVE-A",
            me={"can_run": True, "is_admin": True, "can_feedback": True},
        )
        self.assertEqual(len(doc["vcenters"]), 2)
        self.assertEqual(doc["summary"]["hosts_total"], 6)
        self.assertEqual(doc["summary"]["hosts_down"], 1)
        self.assertEqual(doc["summary"]["hosts_maint"], 1)
        self.assertEqual(doc["summary"]["hosts_unmanaged"], 2)
        self.assertEqual(doc["summary"]["hosts_unmanaged_flagged"], 1)

        # Maintenance host is grey planned and NEVER in P1 or P2
        p1_titles = [a["title"] for a in doc["alerts"]["p1"]]
        p2_titles = [a["title"] for a in doc["alerts"]["p2"]]
        p3_titles = [a["title"] for a in doc["alerts"]["p3"]]
        self.assertFalse(any("esx-xa01-03" in t for t in p1_titles + p2_titles), (p1_titles, p2_titles))
        self.assertTrue(any("esx-xa01-03" in t and "maintenance" in t.lower() for t in p3_titles), p3_titles)

        # P1 has down host with AD impact tag, locked-up VMs (CPU stuck 100% + heartbeat lost), critical aggregate/DS/SnapMirror
        down_p1 = next(a for a in doc["alerts"]["p1"] if "esx-xa01-04" in a["title"])
        self.assertTrue(down_p1["ad_impact"])
        self.assertEqual(down_p1["ad_dc"], "dc02-xa01.corp.example.mil")
        self.assertTrue(any("pay-xa01-02" in t for t in p1_titles), p1_titles)
        self.assertTrue(any("auth-xb02-01" in t for t in p1_titles), p1_titles)
        self.assertTrue(any("aggr1_nvme_xa01" in t for t in p1_titles), p1_titles)
        self.assertTrue(any("SnapMirror" in t for t in p1_titles), p1_titles)

        # P2 has cert warning (19d), degraded vc02 services, snapshot warning, unmanaged > 8h flag
        self.assertTrue(any("SSL Cert" in t for t in p2_titles), p2_titles)
        self.assertTrue(any("Degraded" in t for t in p2_titles), p2_titles)
        self.assertTrue(any("Snapshots" in t for t in p2_titles), p2_titles)
        self.assertTrue(any("Unmanaged >8h FLAG" in t for t in p2_titles), p2_titles)

        # Per-host 24h sparklines populated from collector history
        h1 = doc["vcenters"][0]["clusters"][0]["hosts"][0]
        self.assertEqual(len(h1["cpu_24h"]), 12)
        self.assertEqual(len(h1["mem_24h"]), 12)

        # Datastore -> NetApp lineage & What Breaks VMs
        ds_nvme = next(d for d in doc["datastores"] if d["name"] == "DS-XA01-NVME-01")
        self.assertTrue(ds_nvme["backed_by"]["matched"])
        self.assertEqual(ds_nvme["backed_by"]["volume"], "vol_xa01_nvme")
        self.assertGreaterEqual(ds_nvme["p1_count"], 2)

        # Both Split (6) and Grid (4) live tiles built
        self.assertEqual(len(doc["tiles"]["split"]), 6)
        self.assertEqual(len(doc["tiles"]["grid"]), 4)

    def test_validate_action_request(self):
        cleaned, err = ops_model.validate_action_request({
            "hosts": ["esx-xa01-01.corp.example.mil", "esx-xa01-01.corp.example.mil"],
            "action": "unmanage",
            "duration": "indef",
            "reason": "CHG-1510\nwindow",
        })
        self.assertEqual(err, "")
        self.assertEqual(cleaned["hosts"], ["esx-xa01-01.corp.example.mil"])
        self.assertEqual(cleaned["duration"], "until")
        self.assertFalse(cleaned["dry_run"])
        self.assertEqual(cleaned["reason"], "CHG-1510 window")

        _, err_bad = ops_model.validate_action_request({"hosts": [], "action": "unmanage", "duration": "4h"})
        self.assertTrue(err_bad)
        _, err_dur = ops_model.validate_action_request({"hosts": ["esx-xa01-01"], "action": "unmanage", "duration": "99h"})
        self.assertTrue(err_dur)
        _, err_host = ops_model.validate_action_request({"hosts": ["bad host;rm"], "action": "remanage"})
        self.assertTrue(err_host)


class OpsFeedbackStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ops-fb-", dir=os.environ.get("TMPDIR"))
        self.path = os.path.join(self.tmp, "ops-feedback.jsonl")
        self.store = ops_model.OpsFeedback(self.path)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_store_validation_permissions_filters_and_csv_escape(self):
        code, res = self.store.add(VIEWER_CN, "tile-p1", "tile", "useful", "=CMD|'/C calc'!A0", "P1 ALERTS", "split", now=NOW)
        self.assertEqual(code, 201)
        self.assertTrue(res["ok"])
        mode = stat.S_IMODE(os.stat(self.path).st_mode)
        self.assertEqual(mode, 0o600)

        self.assertEqual(self.store.add(RUNNER_CN, "p1:hostdown:esx", "alert", "noisy", "too loud", "HOST DOWN", "grid", now=NOW + 10)[0], 201)
        self.assertEqual(self.store.add(RUNNER_CN, "tile-vi", "tile", "wrong", "bad metric", "VI FLEET", "split", now=NOW + 20)[0], 201)

        # Invalid rating / type / empty item_id rejected
        self.assertEqual(self.store.add(VIEWER_CN, "tile-p1", "tile", "meh")[0], 400)
        self.assertEqual(self.store.add(VIEWER_CN, "", "tile", "useful")[0], 400)
        self.assertEqual(self.store.add(VIEWER_CN, "tile-p1", "badtype", "useful")[0], 400)
        self.assertEqual(self.store.add(VIEWER_CN, "tile-p1", "tile", "useful", "x" * 501)[0], 400)

        self.assertEqual(self.store.counts(), {"useful": 1, "wrong": 1, "noisy": 1, "total": 3})
        self.assertEqual(len(self.store.rows(rating="noisy")), 1)
        self.assertEqual(len(self.store.rows(item_type="tile")), 2)

        csv_out = self.store.csv()
        self.assertIn("'=CMD|", csv_out)  # spreadsheet formula neutralized


class _FakeAap(object):
    def __init__(self):
        self.ready = ""
        self.user = "svc-portal"
        self.calls = []
        self.templates = {
            "SolarWinds - unmanage / re-manage hosts": {"id": 401, "name": "SolarWinds - unmanage / re-manage hosts", "ask_variables_on_launch": True},
            "VMware - host maintenance mode": {"id": 402, "name": "VMware - host maintenance mode", "ask_variables_on_launch": True},
            "Custom - Maint": {"id": 403, "name": "Custom - Maint", "ask_variables_on_launch": True},
        }
        self.next_job = 7700

    def discover(self, builtin):
        return {"actions": {}, "skipped": [], "clashes": [], "seen": 0, "error": ""}

    def call(self, method, path, body=None):
        self.calls.append((method, path, body))
        if method == "GET" and path.startswith("job_templates/?name="):
            import urllib.parse
            name = urllib.parse.unquote(path.split("name=", 1)[1])
            t = self.templates.get(name)
            return 200, {"results": [t] if t else []}
        if method == "GET" and path.startswith("job_templates/") and path.endswith("/"):
            tid = int(path.split("/")[1])
            for t in self.templates.values():
                if t["id"] == tid:
                    return 200, t
            return 404, {"detail": "Not found"}
        if method == "POST" and path.endswith("/launch/"):
            self.next_job += 1
            return 201, {"job": self.next_job, "status": "pending"}
        return 404, {"detail": "Unhandled fake AAP path: " + path}


class OpsEndpointRoleGatingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ops-ep-", dir=os.environ.get("TMPDIR"))
        act_path = os.path.join(self.tmp, "actions.json")
        with open(act_path, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
        env = {
            "PORTAL_DATA": self.tmp,
            "PORTAL_REPORTS": self.tmp,
            "PORTAL_ACTIONS": act_path,
            "PORTAL_AAP_URL": "https://aap.corp.example.mil",
            "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_PATH": "/portal/",
            "PORTAL_WALL": "1",
            "PORTAL_WALL_MONITOR_OPTS": {},
            "PORTAL_OPERATIONS": "1",
            "PORTAL_WALL_FEEDBACK": "1",
            "PORTAL_ADMINS": json.dumps([ADMIN_CN]),
            "PORTAL_REQUESTERS": json.dumps([RUNNER_CN]),
            "PORTAL_READERS": json.dumps([ADMIN_CN, RUNNER_CN, VIEWER_CN]),
        }
        self.cfg = sp.Config(env)
        self.aap = _FakeAap()
        self.portal = sp.Portal(self.cfg, aap=self.aap, log=sp.Log(""), cache_catalog=False, start_ad=False)
        grant_pages(self.cfg, ["ops"], [RUNNER_CN, VIEWER_CN])
        view = _make_sample_view()

        class _Col(object):
            def view(self_inner):
                return view

        class _FleetReader(object):
            def viewed(self_inner):
                pass

            def snapshot(self_inner):
                now = time.time()
                return {"state": "ok", "at": now, "nodes": [
                    {"NodeID": 21, "Caption": "esx-xb02-01.corp.example.mil", "UnManaged": True,
                     "UnManageFrom": sp.now_iso(now - 2 * 3600), "UnManageUntil": sp.now_iso(now + 2 * 3600)},
                    {"NodeID": 22, "Caption": "esx-xb02-02.corp.example.mil", "UnManaged": True,
                     "UnManageFrom": sp.now_iso(now - 14 * 3600), "UnManageUntil": sp.now_iso(now - 3600)},
                    {"NodeID": 11, "Caption": "esx-xa01-01.corp.example.mil", "Status": 2,
                     "LastSync": sp.now_iso(now - 5)},
                    {"NodeID": 12, "Caption": "esx-xa01-02.corp.example.mil", "Status": 2,
                     "LastSync": sp.now_iso(now - 86400)},
                ]}

        self.wall = sp.WallLive(self.cfg, self.portal.log, collector=_Col())
        self.wall.fleet = sp.wall_fleet.Board(self.cfg, self.portal.log, reader=_FleetReader())
        self.handler = sp.make_handler(self.cfg, self.portal, os.path.join(FILES, "static"), wall=self.wall)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _req(self, method, path, cn=RUNNER_CN, body=None, csrf=True):
        h = self.handler.__new__(self.handler)
        h.command = method
        h.path = path
        h.request_version = "HTTP/1.1"
        h.requestline = "%s %s HTTP/1.1" % (method, path)
        h.client_address = ("192.0.2.9", 4321)
        hdrs = {"Host": "portal.corp.example.mil"}
        if cn:
            hdrs["X-SSL-Client-Verify"] = "SUCCESS"
            hdrs["X-SSL-Client-S-DN"] = "CN=%s,O=Example,C=US" % cn
        raw = b""
        if body is not None:
            raw = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
            hdrs["Content-Length"] = str(len(raw))
        if method == "POST" and csrf and cn:
            hdrs["Origin"] = "https://portal.corp.example.mil"
            hdrs["X-Forwarded-Proto"] = "https"
            hdrs["X-Portal-Token"] = self.portal.token(cn)
        h.headers = hdrs
        h.rfile = io.BytesIO(raw)
        h.wfile = io.BytesIO()
        if method == "GET":
            h.do_GET()
        else:
            h.do_POST()
        head, resp_body = h.wfile.getvalue().split(b"\r\n\r\n", 1)
        code = int(head.decode("utf-8").split("\r\n", 1)[0].split()[1])
        return code, resp_body.decode("utf-8")

    def test_page_and_api_and_role_flags(self):
        self.cfg.ops_actions = True
        # Unauthenticated -> 403
        code_u, _ = self._req("GET", "/ops", cn=None)
        self.assertEqual(code_u, 403)

        # Page loads with CSP-safe scripts and no inline script/style
        code, html = self._req("GET", "/ops", cn=RUNNER_CN)
        self.assertEqual(code, 200)
        self.assertIn("vi-netapp.js", html)
        self.assertIn("vi-netapp.css", html)
        self.assertNotIn("wall-share.js", html)
        self.assertNotIn("<script>", html)

        # Runner gets can_run=True; Viewer gets can_run=False; Admin gets is_admin=True
        c_r, b_r = self._req("GET", "/api/ops", cn=RUNNER_CN)
        self.assertEqual(c_r, 200)
        dr = json.loads(b_r)
        self.assertTrue(dr["me"]["can_run"])
        self.assertFalse(dr["me"]["is_admin"])
        self.assertEqual(dr["me"]["templates"]["unmanage"], "SolarWinds - unmanage / re-manage hosts")
        self.assertEqual(dr["me"]["templates"]["maint"], "VMware - host maintenance mode")

        c_v, b_v = self._req("GET", "/api/ops", cn=VIEWER_CN)
        self.assertEqual(c_v, 200)
        self.assertFalse(json.loads(b_v)["me"]["can_run"])

        c_a, b_a = self._req("GET", "/api/ops", cn=ADMIN_CN)
        self.assertEqual(c_a, 200)
        self.assertTrue(json.loads(b_a)["me"]["is_admin"])
        self.assertFalse(json.loads(b_a)["me"]["can_run"])

    def test_action_launch_contract_and_role_gating(self):
        self.cfg.ops_actions = sp.Config({"PORTAL_OPS_ACTIONS": "1"}).ops_actions
        payload = {"hosts": ["esx-xa01-01.corp.example.mil"], "action": "unmanage", "duration": "4h", "reason": "CHG-1510"}

        # Missing CSRF -> 403
        c_csrf, _ = self._req("POST", "/api/ops/action", cn=RUNNER_CN, body=payload, csrf=False)
        self.assertEqual(c_csrf, 403)

        # Viewer without run role -> 403
        c_view, _ = self._req("POST", "/api/ops/action", cn=VIEWER_CN, body=payload)
        self.assertEqual(c_view, 403)

        # Admin without run role -> 403
        c_adm, _ = self._req("POST", "/api/ops/action", cn=ADMIN_CN, body=payload)
        self.assertEqual(c_adm, 403)

        # Runner launches SolarWinds unmanage template with exact extra_vars contract
        c_ok, b_ok = self._req("POST", "/api/ops/action", cn=RUNNER_CN, body=payload)
        self.assertEqual(c_ok, 200, b_ok)
        res = json.loads(b_ok)
        self.assertTrue(res["ok"])
        self.assertEqual(res["job"], 7701)
        self.assertEqual(res["job_url"], "/portal/jobs/7701")
        self.assertEqual(res["template"], "SolarWinds - unmanage / re-manage hosts")
        launch_call = [c for c in self.aap.calls if c[0] == "POST"][-1]
        self.assertEqual(launch_call[1], "job_templates/401/launch/")
        self.assertEqual(launch_call[2], {
            "extra_vars": {
                "hosts": ["esx-xa01-01.corp.example.mil"],
                "action": "unmanage",
                "duration": "4h",
                "reason": "CHG-1510",
                "dry_run": False,
            }
        })

        # Custom portal_ops_maint_template respected for maintenance mode
        self.cfg.ops_maint_template = "Custom - Maint"
        c_m, b_m = self._req("POST", "/api/ops/action", cn=RUNNER_CN, body={
            "hosts": ["esx-xa01-01.corp.example.mil", "esx-xa01-02.corp.example.mil"],
            "action": "enter_maintenance",
            "duration": "",
            "reason": "BIOS patch",
        })
        self.assertEqual(c_m, 200, b_m)
        res_m = json.loads(b_m)
        self.assertEqual(res_m["template"], "Custom - Maint")
        launch_m = [c for c in self.aap.calls if c[0] == "POST"][-1]
        self.assertEqual(launch_m[1], "job_templates/403/launch/")
        self.assertEqual(launch_m[2]["extra_vars"]["dry_run"], False)
        self.assertEqual(launch_m[2]["extra_vars"]["action"], "enter_maintenance")

    def test_actions_default_off_for_runner_and_api_skips_aap(self):
        self.assertFalse(self.cfg.ops_actions)
        code, raw = self._req("GET", "/api/ops")
        self.assertEqual(code, 200)
        me = json.loads(raw)["me"]
        self.assertFalse(me["actions_enabled"])
        self.assertFalse(me["can_run"])
        calls = list(self.aap.calls)
        for cn, csrf in ((RUNNER_CN, True), (RUNNER_CN, False), (None, False)):
            code, raw = self._req("POST", "/api/ops/action", cn=cn, body={}, csrf=csrf)
            self.assertEqual(code, 404 if cn else 403)
            if cn:
                self.assertEqual(json.loads(raw)["error"], "Actions off (portal_ops_actions)")
        self.assertEqual(self.portal.launch_ops_action(RUNNER_CN, "192.0.2.9", {})[0], 404)
        self.assertEqual(self.aap.calls, calls)

    def test_api_reads_live_fleet_array_rows_and_shows_unmanage_windows(self):
        self.assertIsNone(self.wall.fleet.cached)
        code, raw = self._req("GET", "/api/ops")
        self.assertEqual(code, 200)
        self.assertTrue(all(isinstance(row, list) for row in self.wall.fleet.cached["nodes"]))
        doc = json.loads(raw)
        hosts = {h["short"]: h for vc in doc["vcenters"] for c in vc["clusters"] for h in c["hosts"]}
        active = hosts["esx-xb02-01"]["unmanaged"]
        overdue = hosts["esx-xb02-02"]["unmanaged"]
        self.assertFalse(active["flagged"])
        self.assertTrue(active["left_text"].endswith(" left"))
        self.assertTrue(overdue["flagged"])
        self.assertIn("Window ended", overdue["left_text"])
        self.assertTrue(any("esx-xb02-02" in alert["title"] and "Unmanaged" in alert["title"]
                            for alert in doc["alerts"]["p2"]))

    def test_api_shows_fresh_solarwinds_feed(self):
        code, raw = self._req("GET", "/api/ops")
        self.assertEqual(code, 200)
        feed = next(f for f in json.loads(raw)["feeds"] if f["key"] == "sw:fleet")
        self.assertEqual(feed["state"], "ok")
        self.assertEqual(feed["fresh"], "ok")
        self.assertIsNotNone(feed["age_s"])
        self.assertNotEqual(feed["age_text"], "Not read")

    def test_api_uses_current_solarwinds_node_verdict(self):
        code, raw = self._req("GET", "/api/ops")
        self.assertEqual(code, 200)
        hosts = {h["short"]: h for vc in json.loads(raw)["vcenters"] for c in vc["clusters"] for h in c["hosts"]}
        self.assertEqual(hosts["esx-xa01-01"]["sw_status"], "Down")
        self.assertEqual(hosts["esx-xa01-02"]["sw_status"], "Unknown")

    def test_feedback_post_and_admin_only_list(self):
        # Viewer can submit tile/alert feedback
        c_post, b_post = self._req("POST", "/api/ops/feedback", cn=VIEWER_CN, body={
            "item_id": "tile-p1", "item_type": "tile", "item_title": "P1 ALERTS",
            "rating": "useful", "comment": "Clear on TV wall", "layout": "split",
        })
        self.assertEqual(c_post, 201, b_post)

        # Non-admin refused on HTML, CSV, and JSON admin list
        for p in ("/ops/feedback", "/ops/feedback.csv", "/api/ops/feedback"):
            self.assertEqual(self._req("GET", p, cn=VIEWER_CN)[0], 403, p)
            self.assertEqual(self._req("GET", p, cn=RUNNER_CN)[0], 403, p)

        # Admin sees HTML, CSV, and JSON
        c_h, b_h = self._req("GET", "/ops/feedback", cn=ADMIN_CN)
        self.assertEqual(c_h, 200)
        self.assertIn("Clear on TV wall", b_h)
        self.assertIn("P1 ALERTS", b_h)

        c_c, b_c = self._req("GET", "/ops/feedback.csv", cn=ADMIN_CN)
        self.assertEqual(c_c, 200)
        self.assertIn("useful", b_c)

        c_j, b_j = self._req("GET", "/api/ops/feedback", cn=ADMIN_CN)
        self.assertEqual(c_j, 200)
        dj = json.loads(b_j)
        self.assertEqual(dj["counts"]["useful"], 1)
        self.assertEqual(len(dj["rows"]), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
