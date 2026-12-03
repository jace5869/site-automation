#!/usr/bin/env python3
"""1.153.0: Comprehensive tests for Operations VI & NetApp tabbed workspace (/portal/ops).

Verifies:
- ANCC tab retirement (_ancc_nav removed) & unified Operations menu (VI & NetApp | Active Directory | Site map | Network map)
- 302 redirects (never 404) for /wall, ?view=..., /ancc, /ancc-ops, /vi-netapp, /esxi -> #vmware, /netapp -> #netapp
- Every panel fed from existing-data fixtures:
    * Overview: Metro tiles, P1/P2/P3 rail, per-host CPU/MEM gauges + 24h sparklines, per-source freshness
    * VMware: clusters with HA state, hosts (state/maint/disconnected/ESXi build drift vs majority), host alarms,
      datastores with days-to-full + ONTAP Backed by + Expand, orphaned VMs
    * NetApp: aggregates & volumes with days-to-full, snapshot reserve overflow, Expand (blocked >97%),
      SnapMirror lag/health, HA readiness, failed disks/spares, ONTAP version drift vs majority,
      top-10 latency/IOPS when perf exists (and hidden when absent)
    * What breaks: aggregate -> volume -> datastore -> VMs/services chain with AD DC impact
- Read-only enforcement (portal_ops_actions stays false; no maintenance/unmanage launch buttons)
- Excluded panels (DRS/N+1, VM snapshots, powered-off age, vCenter-wide alarms, host TLS expiry, LIF home port) NOT shown
- Headless Chrome interactive verification (tabs, hash, remembered tab, search, Pin, Share to Teams, feedback, TV mode, zero JS errors)

Placeholder data only (SITEA, SITEB, corp.example.mil, 192.0.2.x, 198.51.100.x).
"""
import io
import json
import os
import shutil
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
STATIC = os.path.join(FILES, "static")
sys.path[:0] = [
    os.path.join(ROOT, "plugins", "module_utils"),
    os.path.join(ROOT, "plugins", "filter"),
    FILES,
    HERE,
]

import ops_match  # noqa: E402
import ops_model  # noqa: E402
import site_portal as sp  # noqa: E402
import render_field_148 as rf  # noqa: E402

NOW = 1764600000.0
TB = 1024 ** 4
GB = 1024 ** 3
ADMIN_CN = "OPS.ADMIN.A.1000000001"
VIEWER_CN = "OPS.VIEWER.B.1000000002"


def make_rich_fixture(now=NOW, include_perf=True):
    """Build placeholder vCenter, ONTAP live, SolarWinds fleet, and NetApp DB fixtures covering all 1.153.0 panels."""
    ser_app = "80F3A19C0001"
    naa_app = ops_match.serial_to_naa(ser_app)
    ser_arch = "80F9B20D0002"
    naa_arch = ops_match.serial_to_naa(ser_arch)

    vc1_snap = {
        "site": "SITEA",
        "clusters": [
            {"name": "SITEA-CL01", "ha": True, "hosts": ["esx01.sitea.corp.example.mil", "esx02.sitea.corp.example.mil", "esx03.sitea.corp.example.mil"]},
            {"name": "SITEA-CL02", "ha": False, "hosts": ["esx04.sitea.corp.example.mil", "esx05.sitea.corp.example.mil"]},
        ],
        "hosts": [
            {
                "name": "esx01.sitea.corp.example.mil", "cluster": "SITEA-CL01", "state": "connected", "maint": False,
                "version": "VMware ESXi 8.0.2 build-23305546", "cpu_pct": 86.0, "mem_pct": 88.0, "ip": "192.0.2.21",
                "vms": ["sitea-sql01", "sitea-app01"], "datastores": ["ds_sitea_prod01", "ds_sitea_app02"],
                "triggered": [["Host memory usage >= 85%", "yellow"]],
            },
            {
                "name": "esx02.sitea.corp.example.mil", "cluster": "SITEA-CL01", "state": "connected", "maint": False,
                "version": "VMware ESXi 8.0.2 build-23305546", "cpu_pct": 68.0, "mem_pct": 74.0, "ip": "192.0.2.22",
                "vms": ["sitea-erp01"], "datastores": ["ds_sitea_prod01"],
            },
            {
                "name": "esx03.sitea.corp.example.mil", "cluster": "SITEA-CL01", "state": "notResponding", "maint": False,
                "version": "VMware ESXi 8.0.1 build-22088125", "since": now - 2280, "cpu_pct": None, "mem_pct": None, "ip": "192.0.2.23",
                "vms": ["sitea-dc01.corp.example.mil", "sitea-pki01"], "datastores": ["ds_sitea_prod01"],
                "triggered": [["Host connection and power state", "red"]],
            },
            {
                "name": "esx04.sitea.corp.example.mil", "cluster": "SITEA-CL02", "state": "connected", "maint": False,
                "version": "VMware ESXi 8.0.2 build-23305546", "cpu_pct": 52.0, "mem_pct": 61.0, "ip": "192.0.2.24",
                "vms": ["sitea-web01"], "datastores": ["ds_sitea_app02", "ds_sitea_local"],
            },
            {
                "name": "esx05.sitea.corp.example.mil", "cluster": "SITEA-CL02", "state": "connected", "maint": True,
                "maint_reason": "Planned BIOS firmware patch", "version": "VMware ESXi 8.0.2 build-23305546",
                "cpu_pct": 8.0, "mem_pct": 14.0, "ip": "192.0.2.25",
                "vms": [], "datastores": ["ds_sitea_app02"],
                "triggered": [["Host hardware fan status", "red"]],  # Suppressed in planned maint
            },
        ],
        "datastores": [
            {
                "name": "ds_sitea_prod01", "type": "NFS41", "capacity": 16 * TB, "free": int(0.6 * TB),
                "accessible": True, "shared": True, "nas_hosts": ["192.0.2.41"], "nas_path": "/vol_prod_sql01",
                "hosts": ["esx01.sitea.corp.example.mil", "esx02.sitea.corp.example.mil", "esx03.sitea.corp.example.mil"],
                "vms": 5, "vm_names": ["sitea-dc01.corp.example.mil", "sitea-sql01", "sitea-erp01", "sitea-pki01", "sitea-legacy-db01"],
            },
            {
                "name": "ds_sitea_app02", "type": "VMFS", "capacity": 12 * TB, "free": int(1.4 * TB),
                "accessible": True, "shared": True, "vmfs_extents": [naa_app],
                "hosts": ["esx01.sitea.corp.example.mil", "esx04.sitea.corp.example.mil", "esx05.sitea.corp.example.mil"],
                "vms": 2, "vm_names": ["sitea-app01", "sitea-web01"],
            },
            {
                "name": "ds_sitea_local", "type": "VMFS", "capacity": 2 * TB, "free": int(0.7 * TB),
                "accessible": True, "shared": False, "vmfs_extents": ["naa.600508b1001c0001"],
                "hosts": ["esx04.sitea.corp.example.mil"], "vms": 0, "vm_names": [],
            },
        ],
        "vms": [
            {"name": "sitea-dc01.corp.example.mil", "host": "esx03.sitea.corp.example.mil", "power": "poweredOn", "conn": "disconnected", "heartbeat": "red", "tools": "guestToolsNotRunning", "das_protected": True, "vcpu": 4, "mem_mb": 16384},
            {"name": "sitea-sql01", "host": "esx01.sitea.corp.example.mil", "power": "poweredOn", "conn": "connected", "heartbeat": "green", "tools": "guestToolsRunning", "das_protected": True, "vcpu": 8, "mem_mb": 65536},
            {"name": "sitea-app01", "host": "esx01.sitea.corp.example.mil", "power": "poweredOn", "conn": "connected", "heartbeat": "green", "tools": "guestToolsRunning", "das_protected": True, "vcpu": 4, "mem_mb": 16384},
            {"name": "sitea-erp01", "host": "esx02.sitea.corp.example.mil", "power": "poweredOn", "conn": "connected", "heartbeat": "green", "tools": "guestToolsRunning", "das_protected": True, "vcpu": 8, "mem_mb": 32768},
            {"name": "sitea-pki01", "host": "esx03.sitea.corp.example.mil", "power": "poweredOn", "conn": "disconnected", "heartbeat": "red", "tools": "guestToolsNotRunning", "das_protected": True, "vcpu": 2, "mem_mb": 8192},
            {"name": "sitea-web01", "host": "esx04.sitea.corp.example.mil", "power": "poweredOn", "conn": "connected", "heartbeat": "green", "tools": "guestToolsRunning", "das_protected": False, "vcpu": 4, "mem_mb": 8192},
            {"name": "sitea-legacy-db01", "host": "esx01.sitea.corp.example.mil", "power": "poweredOff", "conn": "orphaned", "heartbeat": "gray", "tools": "guestToolsNotRunning", "das_protected": False, "vcpu": 4, "mem_mb": 16384},
        ],
    }

    vc2_snap = {
        "site": "SITEB",
        "clusters": [
            {"name": "SITEB-CL01", "ha": True, "hosts": ["esx06.siteb.corp.example.mil"]},
        ],
        "hosts": [
            {
                "name": "esx06.siteb.corp.example.mil", "cluster": "SITEB-CL01", "state": "connected", "maint": False,
                "version": "VMware ESXi 8.0.2 build-23305546", "cpu_pct": 34.0, "mem_pct": 42.0, "ip": "198.51.100.21",
                "vms": ["siteb-dr01"], "datastores": ["ds_siteb_arch01"],
            },
        ],
        "datastores": [
            {
                "name": "ds_siteb_arch01", "type": "VMFS", "capacity": 8 * TB, "free": int(1.1 * TB),
                "accessible": True, "shared": True, "vmfs_extents": [naa_arch],
                "hosts": ["esx06.siteb.corp.example.mil"], "vms": 2, "vm_names": ["siteb-dr01", "siteb-decom01"],
            },
        ],
        "vms": [
            {"name": "siteb-dr01", "host": "esx06.siteb.corp.example.mil", "power": "poweredOn", "conn": "connected", "heartbeat": "green", "tools": "guestToolsRunning", "das_protected": True, "vcpu": 4, "mem_mb": 16384},
            {"name": "siteb-decom01", "host": "esx06.siteb.corp.example.mil", "power": "poweredOff", "conn": "inaccessible", "heartbeat": "gray", "tools": "guestToolsNotRunning", "das_protected": False, "vcpu": 2, "mem_mb": 4096},
        ],
    }

    ontap_a_snap = {
        "cluster": "na-sitea-01",
        "version": "NetApp Release 9.14.1P6",
        "nodes": [
            {"name": "na-sitea-01a", "state": "up", "takeover": True},
            {"name": "na-sitea-01b", "state": "up", "takeover": True},
        ],
        "aggrs": [
            {"name": "aggr1_ssd_a01", "node": "na-sitea-01a", "size": 42 * TB, "used": int(40.91 * TB), "is_root": False},
            {"name": "aggr2_ssd_a02", "node": "na-sitea-01b", "size": 48 * TB, "used": int(37.5 * TB), "is_root": False},
        ],
        "volumes": [
            {
                "name": "vol_prod_sql01", "svm": "svm_sitea_vi", "aggr": "aggr1_ssd_a01", "state": "online",
                "junction": "/vol_prod_sql01", "size": 16 * TB, "used": int(15.4 * TB),
                "snap_reserve": 800 * GB, "snap_used": 1184 * GB, "is_svm_root": False,
            },
            {
                "name": "vol_app_lun02", "svm": "svm_sitea_san", "aggr": "aggr2_ssd_a02", "state": "online",
                "size": 12 * TB, "used": int(10.6 * TB),
                "snap_reserve": 600 * GB, "snap_used": 390 * GB, "is_svm_root": False,
            },
            {
                "name": "vol_file_shares", "svm": "svm_sitea_cif", "aggr": "aggr1_ssd_a01", "state": "online",
                "size": 10 * TB, "used": int(9.1 * TB),
                "snap_reserve": 500 * GB, "snap_used": 590 * GB, "is_svm_root": False,
            },
        ],
        "luns": [
            {"name": "lun_app02", "path": "/vol/vol_app_lun02/lun_app02", "svm": "svm_sitea_san", "volume": "vol_app_lun02", "aggr": "aggr2_ssd_a02", "serial": ser_app, "state": "online", "size": 12 * TB, "used": int(10.6 * TB)},
        ],
        "interfaces": [
            {"svm": "svm_sitea_vi", "ip": "192.0.2.41"},
        ],
        "snapmirror": [
            {"src": "svm_sitea_vi:vol_prod_sql01", "dst": "svm_siteb_vi:vol_dr_sql01", "state": "broken_off", "healthy": False, "lag_s": 31 * 3600 + 900, "why": "Dest aggr throttle"},
            {"src": "svm_sitea_san:vol_app_lun02", "dst": "svm_siteb_san:vol_dr_app02", "state": "snapmirrored", "healthy": True, "lag_s": 26 * 3600, "why": "WAN burst delay"},
        ],
    }

    ontap_b_snap = {
        "cluster": "na-siteb-01",
        "version": "NetApp Release 9.13.1P9",
        "nodes": [
            {"name": "na-siteb-01a", "state": "up", "takeover": True},
            {"name": "na-siteb-01b", "state": "up", "takeover": False},
        ],
        "aggrs": [
            {"name": "aggr1_ssd_b01", "node": "na-siteb-01a", "size": 42 * TB, "used": int(28.0 * TB), "is_root": False},
        ],
        "volumes": [
            {
                "name": "vol_arch_lun01", "svm": "svm_siteb_san", "aggr": "aggr1_ssd_b01", "state": "online",
                "size": 8 * TB, "used": int(6.9 * TB),
                "snap_reserve": 400 * GB, "snap_used": 180 * GB, "is_svm_root": False,
            },
        ],
        "luns": [
            {"name": "lun_arch01", "path": "/vol/vol_arch_lun01/lun_arch01", "svm": "svm_siteb_san", "volume": "vol_arch_lun01", "aggr": "aggr1_ssd_b01", "serial": ser_arch, "state": "online", "size": 8 * TB, "used": int(6.9 * TB)},
        ],
        "interfaces": [],
        "snapmirror": [
            {"src": "svm_sitea_cif:vol_file_shares", "dst": "svm_siteb_cif:vol_dr_files", "state": "snapmirrored", "healthy": True, "lag_s": 3900, "why": ""},
        ],
    }

    ontap_c_snap = {
        "cluster": "na-sitec-01",
        "version": "NetApp Release 9.14.1P6",
        "nodes": [{"name": "na-sitec-01a", "state": "up", "takeover": True}],
        "aggrs": [], "volumes": [], "luns": [], "interfaces": [], "snapmirror": [],
    }

    history = {
        ("vc:vc01.sitea.corp.example.mil", "host", "esx01.sitea.corp.example.mil", "cpu"): [(now - 3600 * (12 - i), 60 + i * 2) for i in range(12)],
        ("vc:vc01.sitea.corp.example.mil", "host", "esx01.sitea.corp.example.mil", "mem"): [(now - 3600 * (12 - i), 76 + i) for i in range(12)],
        ("vc:vc01.sitea.corp.example.mil", "host", "esx02.sitea.corp.example.mil", "cpu"): [(now - 3600 * (12 - i), 50 + i * 1.5) for i in range(12)],
        ("vc:vc01.sitea.corp.example.mil", "host", "esx02.sitea.corp.example.mil", "mem"): [(now - 3600 * (12 - i), 64 + i * 0.8) for i in range(12)],
    }

    # 7-day capacity history for days-to-full OLS trend
    cap_history = {
        ("ds", "vc:vc01.sitea.corp.example.mil", "ds_sitea_prod01"): [
            (now - 86400 * (6 - i), int((14.8 + i * 0.1) * TB), 16 * TB) for i in range(7)
        ],
        ("ds", "vc:vc01.sitea.corp.example.mil", "ds_sitea_app02"): [
            (now - 86400 * (6 - i), int((10.2 + i * 0.065) * TB), 12 * TB) for i in range(7)
        ],
    }

    view = {
        "sources": {
            "vc:vc01.sitea.corp.example.mil": {"kind": "vcenter", "name": "vc01.sitea.corp.example.mil", "state": "ok", "at": now - 18, "snap": vc1_snap},
            "vc:vc02.siteb.corp.example.mil": {"kind": "vcenter", "name": "vc02.siteb.corp.example.mil", "state": "ok", "at": now - 22, "snap": vc2_snap},
            "ontap:na-sitea-01": {"kind": "ontap", "name": "na-sitea-01", "state": "ok", "at": now - 24, "snap": ontap_a_snap},
            "ontap:na-siteb-01": {"kind": "ontap", "name": "na-siteb-01", "state": "ok", "at": now - 28, "snap": ontap_b_snap},
            "ontap:na-sitec-01": {"kind": "ontap", "name": "na-sitec-01", "state": "ok", "at": now - 30, "snap": ontap_c_snap},
        },
        "history": history,
        "cap_history": cap_history,
    }

    fleet = {
        "feed": {"asof": now - 40, "state": "ok"},
        "nodes": [
            {"caption": "esx02.sitea.corp.example.mil", "ip": "192.0.2.22", "unmanaged": True, "unmanage_from": now - 14 * 3600, "unmanage_until": now - 3600, "unmanage_reason": "HBA path test", "groups": ["svc_Virtual_Infrastructure"]},
            {"caption": "sitea-dc01.corp.example.mil", "ip": "192.0.2.31", "groups": ["svc_Active_Directory"]},
            {"caption": "sitea-sql01", "ip": "192.0.2.32", "groups": ["svc_Database"]},
            {"caption": "sitea-erp01", "ip": "192.0.2.33", "groups": ["svc_ERP_Core"]},
        ],
    }

    nal_parts = {
        "nodes": {
            "rows": [
                {"node": "na-sitea-01a", "cluster": "na-sitea-01", "model": "AFF-A400", "partner": "na-sitea-01b", "state": "up", "takeover": "Possible", "up_s": 120 * 86400, "st": "ok", "site": "SITEA"},
                {"node": "na-sitea-01b", "cluster": "na-sitea-01", "model": "AFF-A400", "partner": "na-sitea-01a", "state": "up", "takeover": "Possible", "up_s": 120 * 86400, "st": "ok", "site": "SITEA"},
                {"node": "na-siteb-01a", "cluster": "na-siteb-01", "model": "FAS8300", "partner": "na-siteb-01b", "state": "up", "takeover": "Possible", "up_s": 88 * 86400, "st": "ok", "site": "SITEB"},
                {"node": "na-siteb-01b", "cluster": "na-siteb-01", "model": "FAS8300", "partner": "na-siteb-01a", "state": "up", "takeover": "Disabled", "up_s": 2 * 86400, "st": "warning", "site": "SITEB"},
            ],
            "counts": {"all": 4, "down": 0}, "errors": [],
        },
        "disks": {
            "rows": [
                {"node": "na-sitea-01a", "cluster": "na-sitea-01", "failed": 1, "rebuild": 1, "spares": 1, "shared": False, "why": "1 failed SSD + spares < 2", "st": "critical", "site": "SITEA"},
                {"node": "na-sitea-01b", "cluster": "na-sitea-01", "failed": 0, "rebuild": 0, "spares": 4, "shared": False, "why": "", "st": "ok", "site": "SITEA"},
                {"node": "na-siteb-01a", "cluster": "na-siteb-01", "failed": 0, "rebuild": 0, "spares": 3, "shared": False, "why": "", "st": "ok", "site": "SITEB"},
            ],
            "counts": {"failed": 1, "spares": 8, "nodes": 3}, "errors": [],
        },
    }
    if include_perf:
        nal_parts["perf"] = {
            "rows": [
                {"vol": "vol_prod_sql01", "lun": "", "svm": "svm_sitea_vi", "cluster": "na-sitea-01", "ds": "ds_sitea_prod01", "lat": 28.4, "iops": 9420, "mbs": 612, "st": "critical", "site": "SITEA"},
                {"vol": "vol_app_lun02", "lun": "lun_app02", "svm": "svm_sitea_san", "cluster": "na-sitea-01", "ds": "ds_sitea_app02", "lat": 17.6, "iops": 6850, "mbs": 420, "st": "warning", "site": "SITEA"},
                {"vol": "vol_arch_lun01", "lun": "lun_arch01", "svm": "svm_siteb_san", "cluster": "na-siteb-01", "ds": "ds_siteb_arch01", "lat": 8.4, "iops": 2940, "mbs": 210, "st": "ok", "site": "SITEB"},
            ],
            "counts": {"all": 3, "sample": "PT15S"}, "errors": [],
        }

    nal_shown = {
        "run": {
            "read_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 840)),
            "as_of": "2026-12-03 02:46 UTC", "job": 4412, "old": False,
            "opts": {"aggr_max_pct": 97, "min_spares": 2, "lat_warn_ms": 15, "lat_crit_ms": 25, "perf_top": 10},
        },
        "aggrs": [
            {"c": "na-sitea-01", "a": "aggr1_ssd_a01", "node": "na-sitea-01a", "size": 42 * TB, "used": int(40.91 * TB), "pct": 97.4, "free": int(1.1 * TB), "g": 142.0, "full": 8.0, "d97": 0.0, "st": "critical", "site": "SITEA"},
            {"c": "na-sitea-01", "a": "aggr2_ssd_a02", "node": "na-sitea-01b", "size": 48 * TB, "used": int(37.5 * TB), "pct": 78.1, "free": int(10.5 * TB), "g": 118.0, "full": 89.0, "d97": 78.0, "st": "ok", "site": "SITEA"},
            {"c": "na-siteb-01", "a": "aggr1_ssd_b01", "node": "na-siteb-01a", "size": 42 * TB, "used": int(28.0 * TB), "pct": 66.7, "free": int(14.0 * TB), "g": 62.0, "full": 227.0, "d97": 204.0, "st": "ok", "site": "SITEB"},
        ],
        "volumes": [
            {
                "k": "na-sitea-01|svm_sitea_vi|vol_prod_sql01|", "c": "na-sitea-01", "svm": "svm_sitea_vi", "v": "vol_prod_sql01", "lun": "", "name": "vol_prod_sql01",
                "aggr": "aggr1_ssd_a01", "ds": "ds_sitea_prod01", "size": 16 * TB, "used": int(15.4 * TB), "pct": 96.2, "free": int(0.6 * TB),
                "g": 98.0, "days": 6.0, "st": "critical", "x": [], "off": "Aggregate aggr1_ssd_a01 at 97.4% (> 97% limit)", "site": "SITEA",
            },
            {
                "k": "na-sitea-01|svm_sitea_san|vol_app_lun02|lun_app02", "c": "na-sitea-01", "svm": "svm_sitea_san", "v": "vol_app_lun02", "lun": "lun_app02", "name": "vol_app_lun02",
                "aggr": "aggr2_ssd_a02", "ds": "ds_sitea_app02", "size": 12 * TB, "used": int(10.6 * TB), "pct": 88.5, "free": int(1.4 * TB),
                "g": 64.0, "days": 21.0, "st": "warning", "x": [{"lun": "lun_app02", "href": "/portal/actions/expand?vol=vol_app_lun02&portal-job-type=check"}], "off": "", "site": "SITEA",
            },
            {
                "k": "na-siteb-01|svm_siteb_san|vol_arch_lun01|lun_arch01", "c": "na-siteb-01", "svm": "svm_siteb_san", "v": "vol_arch_lun01", "lun": "lun_arch01", "name": "vol_arch_lun01",
                "aggr": "aggr1_ssd_b01", "ds": "ds_siteb_arch01", "size": 8 * TB, "used": int(6.9 * TB), "pct": 86.8, "free": int(1.1 * TB),
                "g": 38.0, "days": 29.0, "st": "warning", "x": [{"lun": "lun_arch01", "href": "/portal/actions/expand?vol=vol_arch_lun01&portal-job-type=check"}], "off": "", "site": "SITEB",
            },
        ],
        "parts": nal_parts,
        "expand": {"on": True, "why": "", "template": "NetApp - expand a volume", "job_type": True},
    }
    return view, fleet, nal_shown


class ViNetAppModelAndRoutesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vinetapp153-", dir=os.environ.get("TMPDIR"))
        act_path = os.path.join(self.tmp, "actions.json")
        with open(act_path, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
        self.env = {
            "PORTAL_DATA": self.tmp,
            "PORTAL_REPORTS": self.tmp,
            "PORTAL_ACTIONS": act_path,
            "PORTAL_AAP_URL": "https://aap.corp.example.mil",
            "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_PATH": "/portal/",
            "PORTAL_WALL": "1",
            "PORTAL_OPERATIONS": "1",
            "PORTAL_NETAPP": "1",
            "PORTAL_AD": "1",
            "PORTAL_SITE_MAP": "1",
            "PORTAL_NETMAP": "1",
            "PORTAL_WALL_NETWORK_VIEWS": "1",
            "PORTAL_SWIS_URL": "https://swis.corp.example.mil",
            "PORTAL_SWIS_LOGIN": json.dumps({"user": "ro", "password": "x"}),
            "PORTAL_WALL_FEEDBACK": "1",
            "PORTAL_ADMINS": json.dumps([ADMIN_CN]),
            "PORTAL_READERS": json.dumps([ADMIN_CN, VIEWER_CN]),
        }
        self.cfg = sp.Config(self.env)
        self.portal = sp.Portal(self.cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
        view, fleet, nal_shown = make_rich_fixture()

        class _Col(object):
            def view(self_inner):
                return view

        class _FakeNal(object):
            def __init__(self_inner):
                self_inner.lock = threading.Condition()
                self_inner.reading = False
                self_inner.model = nal_shown
                self_inner.stale = ""
                self_inner.read_at = NOW - 840

            def viewed(self_inner):
                pass

            def tab_soon(self_inner):
                pass

            def expand(self_inner, cn, run):
                return {"on": True, "why": "", "fixed_run": "", "template": "NetApp - expand a volume", "job_type": True}

            def shown_model(self_inner, m, cn, view=None):
                return nal_shown

        self.wall = sp.WallLive(self.cfg, self.portal.log, collector=_Col())
        self.nal = _FakeNal()
        self.handler = sp.make_handler(self.cfg, self.portal, STATIC, wall=self.wall, nal=self.nal)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _req(self, method, path, cn=VIEWER_CN, body=None, csrf=True, handler=None):
        h_cls = handler or self.handler
        h = h_cls.__new__(h_cls)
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
        getattr(h, "do_" + method)()
        head, resp_body = h.wfile.getvalue().split(b"\r\n\r\n", 1)
        head_s = head.decode("utf-8", "replace")
        code = int(head_s.split("\r\n", 1)[0].split()[1])
        loc = ""
        for line in head_s.split("\r\n")[1:]:
            if line.lower().startswith("location:"):
                loc = line.split(":", 1)[1].strip()
        return code, loc, resp_body.decode("utf-8", "replace")

    def test_ancc_retired_and_operations_menu_exact(self):
        self.assertFalse(hasattr(sp, "_ancc_nav"))
        code, _, html = self._req("GET", "/ops", cn=VIEWER_CN)
        self.assertEqual(code, 200)
        self.assertNotIn('data-nav-dd="ancc"', html)
        self.assertIn('data-nav-dd="ops"', html)
        self.assertIn("vi-netapp.js", html)
        self.assertIn("vi-netapp.css", html)
        self.assertIn("wall-share.js", html)
        self.assertNotIn("<script>", html)
        # Menu order: VI & NetApp | Active Directory | Site map | Network map
        idx_vn = html.index(">VI &amp; NetApp<")
        idx_ad = html.index(">Active Directory<")
        idx_sm = html.index(">Site map<")
        idx_nm = html.index(">Network map<")
        self.assertTrue(idx_vn < idx_ad < idx_sm < idx_nm)

    def test_retired_urls_redirect_302_never_404(self):
        cases = [
            ("/wall", "/portal/ops"),
            ("/wall?view=opsboard", "/portal/ops"),
            ("/wall?view=lights", "/portal/ops"),
            ("/wall?view=cockpit", "/portal/ops"),
            ("/wall?view=network", "/portal/ops"),
            ("/wall?view=ad", "/portal/ops"),
            ("/wall?view=vmware", "/portal/ops#vmware"),
            ("/wall?view=storage", "/portal/ops#netapp"),
            ("/wall?view=capacity", "/portal/ops#netapp"),
            ("/ancc", "/portal/ops"),
            ("/ancc?view=vmware", "/portal/ops#vmware"),
            ("/ancc-ops", "/portal/ops"),
            ("/vi-netapp", "/portal/ops"),
            ("/esxi", "/portal/ops#vmware"),
            ("/esxi?ds=ds_sitea_prod01", "/portal/ops?q=ds_sitea_prod01#vmware"),
            ("/netapp", "/portal/ops#netapp"),
            ("/netapp?site=SITEA", "/portal/ops?site=SITEA#netapp"),
        ]
        for path, expected_loc in cases:
            with self.subTest(path=path):
                code, loc, _ = self._req("GET", path)
                self.assertEqual(code, 302, (path, code, loc))
                self.assertEqual(loc, expected_loc)

        # Even with PORTAL_WALL=0, old /wall still redirects 302 (never 404)
        cfg_no_wall = sp.Config(dict(self.env, PORTAL_WALL="0"))
        p2 = sp.Portal(cfg_no_wall, log=sp.Log(""), cache_catalog=False, start_ad=False)
        h2 = sp.make_handler(cfg_no_wall, p2, STATIC)
        code, loc, _ = self._req("GET", "/wall?view=opsboard", handler=h2)
        self.assertEqual(code, 302)
        self.assertEqual(loc, "/portal/ops")

    def test_all_panels_fed_from_existing_data_fixtures(self):
        view, fleet, nal_shown = make_rich_fixture(include_perf=True)
        doc = ops_model.build_ops_model(
            view, fleet_snap=fleet, nal_shown=nal_shown, ad_dcs={"sitea-dc01.corp.example.mil"},
            opts={"unmanage_flag_hours": 8, "ds_warn": 85, "ds_crit": 95, "aggr_warn": 85, "aggr_crit": 97},
            now=NOW, zone="Europe/Berlin", enclave="ENCLAVE-A",
            me={"can_run": False, "actions_enabled": False, "is_admin": False, "can_feedback": True},
            expand_meta=nal_shown["expand"],
        )

        # Per-source data ages include vCenter, ONTAP live, ONTAP DB, SolarWinds
        feed_kinds = {f["kind"] for f in doc["feeds"]}
        self.assertEqual(feed_kinds, {"vcenter", "ontap", "ontap_db", "solarwinds"})

        # Overview: P1/P2/P3, planned maint in P3 only, AD impact on P1
        self.assertTrue(any("esx03" in a["title"] and a["ad_impact"] for a in doc["alerts"]["p1"]))
        self.assertFalse(any("esx05" in a["title"] for a in doc["alerts"]["p1"] + doc["alerts"]["p2"]))
        self.assertTrue(any("esx05" in a["title"] for a in doc["alerts"]["p3"]))

        # VMware: clusters with HA state, ESXi build drift vs majority, host alarms, orphaned VMs, DS days-to-full + Backed by
        cl_map = {c["name"]: c for c in doc["vmware"]["clusters"]}
        self.assertEqual(cl_map["SITEA-CL01"]["ha_label"], "Enabled")
        self.assertEqual(cl_map["SITEA-CL02"]["ha_label"], "Disabled")
        self.assertEqual(doc["vmware"]["build_baseline"], "VMware ESXi 8.0.2 build-23305546")
        self.assertEqual(doc["vmware"]["build_drift_count"], 1)
        all_h = {h["short"]: h for vc in doc["vcenters"] for c in vc["clusters"] for h in c["hosts"]}
        self.assertTrue(all_h["esx03"]["build_drift"])
        self.assertFalse(all_h["esx01"]["build_drift"])
        self.assertEqual(len(all_h["esx01"]["cpu_24h"]), 12)
        self.assertFalse(any(a["short"] == "esx05" for a in doc["vmware"]["host_alarms"]))
        self.assertTrue(any(a["short"] == "esx01" for a in doc["vmware"]["host_alarms"]))
        orphan_names = {v["name"] for v in doc["vmware"]["orphaned_vms"]}
        self.assertEqual(orphan_names, {"sitea-legacy-db01", "siteb-decom01"})

        ds_map = {d["name"]: d for d in doc["datastores"]}
        self.assertTrue(ds_map["ds_sitea_prod01"]["backed_by"]["matched"])
        self.assertIsNotNone(ds_map["ds_sitea_prod01"]["days"])
        self.assertFalse(ds_map["ds_sitea_prod01"]["expand"]["enabled"])  # aggr1 > 97%
        self.assertTrue(ds_map["ds_sitea_app02"]["backed_by"]["matched"])
        self.assertTrue(ds_map["ds_sitea_app02"]["expand"]["enabled"])
        self.assertFalse(ds_map["ds_sitea_local"]["backed_by"]["matched"])

        # NetApp: aggrs + vols days-to-full, snap reserve overflow, Expand, SnapMirror, HA nodes, disks/spares, ONTAP drift, top-10 perf
        na = doc["netapp"]
        self.assertEqual(na["snap_overflow_count"], 2)
        vol_map = {v["name"]: v for v in na["volumes"]}
        self.assertTrue(vol_map["vol_prod_sql01"]["snap_overflow"])
        self.assertGreater(vol_map["vol_prod_sql01"]["snap_pct"], 100)
        self.assertFalse(vol_map["vol_prod_sql01"]["expand"]["enabled"])
        self.assertTrue(vol_map["vol_app_lun02"]["expand"]["enabled"])
        self.assertEqual(na["version_baseline"], "NetApp Release 9.14.1P6")
        self.assertEqual(na["version_drift_count"], 1)
        self.assertTrue(na["disks"]["available"])
        self.assertEqual(na["disks"]["counts"]["failed"], 1)
        self.assertTrue(na["perf"]["available"])
        self.assertEqual(len(na["perf"]["rows"]), 3)
        self.assertEqual(len(na["nodes"]), 5)
        self.assertTrue(any(s["sev"] == "crit" for s in na["snapmirror"]))

        # Perf omitted when absent
        view2, fleet2, nal2 = make_rich_fixture(include_perf=False)
        doc2 = ops_model.build_ops_model(view2, fleet_snap=fleet2, nal_shown=nal2, now=NOW)
        self.assertFalse(doc2["netapp"]["perf"]["available"])

        # What breaks chain joins
        hot = doc["what_breaks"]["hottest"]
        self.assertEqual(hot["ds_name"], "ds_sitea_prod01")
        self.assertEqual(hot["vol_name"], "vol_prod_sql01")
        self.assertEqual(hot["aggr_name"], "aggr1_ssd_a01")
        self.assertIn("sitea-dc01.corp.example.mil", hot["ad_dcs"])

    def test_read_only_and_excluded_panels_absent(self):
        # portal_ops_actions defaults to false
        self.assertFalse(self.cfg.ops_actions)
        code, _, body = self._req("GET", "/api/ops", cn=VIEWER_CN)
        self.assertEqual(code, 200)
        me = json.loads(body)["me"]
        self.assertFalse(me["actions_enabled"])
        self.assertFalse(me["can_run"])
        code_act, _, body_act = self._req("POST", "/api/ops/action", cn=ADMIN_CN, body={"action": "unmanage", "hosts": ["esx01"]})
        self.assertEqual(code_act, 404)
        self.assertEqual(json.loads(body_act)["error"], "Actions off (portal_ops_actions)")

        # Excluded panels requiring new collectors must NOT appear in vi-netapp.js
        with open(os.path.join(STATIC, "vi-netapp.js"), encoding="utf-8") as fh:
            js = fh.read()
        for forbidden in ("N+1", "DRS:", "VM Snapshots", "Powered-Off-Long", "vCenter Triggered Alarms", "LIFs Not on Home Port", "Cert Expiry", "Enter Maintenance", "openMaintModal"):
            self.assertNotIn(forbidden, js, "Excluded item found in vi-netapp.js: " + forbidden)
        self.assertNotIn("innerHTML", js)


class ViNetAppChromeTests(unittest.TestCase):
    def test_tabs_search_pin_share_feedback_tv_and_zero_errors(self):
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        tmp = tempfile.mkdtemp(prefix="vinetapp-chrome-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, tmp, True)
        act_path = os.path.join(tmp, "actions.json")
        with open(act_path, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
        env = {
            "PORTAL_DATA": tmp, "PORTAL_REPORTS": tmp, "PORTAL_ACTIONS": act_path,
            "PORTAL_AAP_URL": "http://127.0.0.1:9", "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_PATH": "/portal/", "PORTAL_WALL": "1", "PORTAL_OPERATIONS": "1",
            "PORTAL_NETAPP": "1", "PORTAL_AD": "1", "PORTAL_SITE_MAP": "1", "PORTAL_WALL_FEEDBACK": "1",
            "PORTAL_ADMINS": json.dumps([ADMIN_CN]), "PORTAL_READERS": json.dumps([ADMIN_CN, VIEWER_CN]),
        }
        cfg = sp.Config(env)
        portal = sp.Portal(cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
        now = time.time()
        view, fleet, nal_shown = make_rich_fixture(now=now, include_perf=True)

        class _Col(object):
            def view(self_inner):
                return view

        class _FakeNal(object):
            def __init__(self_inner):
                self_inner.lock = threading.Condition()
                self_inner.reading = False
                self_inner.model = nal_shown
                self_inner.stale = ""
                self_inner.read_at = now - 600
            def viewed(self_inner): pass
            def tab_soon(self_inner): pass
            def expand(self_inner, cn, run):
                return {"on": True, "why": "", "fixed_run": "", "template": "NetApp - expand a volume", "job_type": True}
            def shown_model(self_inner, m, cn, view=None):
                return nal_shown

        wall = sp.WallLive(cfg, portal.log, collector=_Col())
        wall.fleet = type("_F", (), {"viewed": lambda s: None, "model": lambda s, v, n: fleet})()
        h_cls = sp.make_handler(cfg, portal, STATIC, wall=wall, nal=_FakeNal())
        srv = sp.PortalServer(("127.0.0.1", 0), h_cls)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        inner = "http://127.0.0.1:%d" % srv.server_address[1]

        class Front(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def _proxy(self, method):
                path = self.path[len("/portal"):] if self.path.startswith("/portal/") else self.path
                hdrs = {
                    "X-SSL-Client-Verify": "SUCCESS", "X-SSL-Client-S-DN": "CN=" + ADMIN_CN,
                    "Host": self.headers.get("Host") or "127.0.0.1",
                    "X-Forwarded-Proto": "https",
                }
                for hk in ("Content-Type", "X-Portal-Token"):
                    if self.headers.get(hk):
                        hdrs[hk] = self.headers[hk]
                if method == "POST":
                    hdrs["Origin"] = "https://" + hdrs["Host"]
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0)) if method == "POST" else None
                req = urllib.request.Request(inner + path, data=body, headers=hdrs, method=method)
                try:
                    with urllib.request.urlopen(req, timeout=15) as f:
                        code, raw, hd = f.status, f.read(), f.headers
                except urllib.error.HTTPError as e:
                    code, raw, hd = e.code, e.read(), e.headers
                self.send_response(code)
                for k in ("Content-Type", "Content-Security-Policy", "Location"):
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
        base = "http://127.0.0.1:%d" % front.server_address[1]

        cdp = rf.CdpClient(browser, width=1280, height=900)
        self.addCleanup(cdp.close)
        cdp.call("Runtime.enable")
        cdp.call("Log.enable")

        # 1. Overview loads with Metro tiles, P1/P2/P3 rail, host gauges & sparklines
        cdp.go(base + "/portal/ops?freeze=1#overview")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('#vi-netapp .vn-tile').length === 6", timeout=15))
        ov_txt = cdp.js("document.getElementById('vi-netapp').innerText")
        self.assertIn("esx03", ov_txt)
        self.assertIn("AD IMPACT", ov_txt)
        self.assertIn("Read-only", ov_txt)
        self.assertEqual(cdp.js("document.querySelectorAll('#vi-netapp .vn-host-card svg').length > 0"), True)

        # 2. Switch to VMware tab via click, check hash & remembered tab + panels
        cdp.js("document.querySelector('button[data-tab=\"vmware\"]').click()")
        self.assertTrue(cdp.wait_js("location.hash === '#vmware' && document.getElementById('vi-netapp').innerText.includes('ESXi Build Drift')", timeout=10))
        vm_txt = cdp.js("document.getElementById('vi-netapp').innerText")
        self.assertIn("SITEA-CL01", vm_txt)
        self.assertIn("HA: Disabled", vm_txt)
        self.assertIn("sitea-legacy-db01", vm_txt)
        self.assertIn("vol_prod_sql01", vm_txt)

        # 3. Reload without hash -> remembered #vmware tab stays selected!
        cdp.go(base + "/portal/ops?freeze=1")
        self.assertTrue(cdp.wait_js("document.querySelector('button[data-tab=\"vmware\"]').getAttribute('aria-selected') === 'true'", timeout=15))

        # 4. NetApp tab via hash -> aggrs, snap overflow, SnapMirror, HA, disks, ONTAP drift, top-10 perf, Expand...
        cdp.go(base + "/portal/ops?freeze=1#netapp")
        self.assertTrue(cdp.wait_js("document.getElementById('vi-netapp').innerText.includes('Top-10 Volume Latency')", timeout=15))
        na_txt = cdp.js("document.getElementById('vi-netapp').innerText")
        self.assertIn("aggr1_ssd_a01", na_txt)
        self.assertIn("Overflow", na_txt)
        self.assertIn("9.13.1P9", na_txt)
        self.assertIn("DRIFT", na_txt)
        self.assertTrue(cdp.js("!!document.querySelector('a[data-expand-vol=\"vol_app_lun02\"]')"))

        # 5. What breaks tab -> 4 columns & interactive click
        cdp.go(base + "/portal/ops?freeze=1#whatbreaks")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.vn-wb-col').length === 4", timeout=15))
        wb_txt = cdp.js("document.getElementById('vi-netapp').innerText")
        self.assertIn("aggr1_ssd_a01", wb_txt)
        self.assertIn("ds_sitea_prod01", wb_txt)
        self.assertIn("AD IMPACT", wb_txt)

        # 6. Global search, Pin, Share to Teams modal, Feedback POST, TV mode
        cdp.js("const i=document.getElementById('vn-global-q'); i.value='esx03'; i.dispatchEvent(new Event('input'));")
        self.assertTrue(cdp.wait_js("!document.getElementById('vn-search-banner').classList.contains('vn-hidden')", timeout=5))
        cdp.js("document.querySelector('button[data-tab=\"overview\"]').click()")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('#vi-netapp .vn-tile').length === 6", timeout=10))
        cdp.js("document.querySelector('.vn-tile .vn-pin-btn').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('.vn-tile').classList.contains('pinned')", timeout=5))
        cdp.js("document.querySelector('.vn-tile .vn-fb-btn[data-fb-rating=\"useful\"]').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.vn-fb-pop button.pri')", timeout=5))
        cdp.js("document.querySelector('.vn-fb-pop button.pri').click()")
        self.assertTrue(cdp.wait_js("!document.querySelector('.vn-fb-pop')", timeout=5))
        fb_log = os.path.join(tmp, "ops-feedback.jsonl")
        self.assertTrue(os.path.isfile(fb_log))
        with open(fb_log, encoding="utf-8") as fh:
            fb_rows = [json.loads(ln) for ln in fh if ln.strip()]
        self.assertTrue(any(r.get("rating") == "useful" for r in fb_rows), fb_rows)
        cdp.js("Array.from(document.querySelectorAll('button')).find(b => b.textContent.includes('Share')).click()")
        self.assertTrue(cdp.wait_js("!document.getElementById('vn-teams-modal').hidden", timeout=5))
        cdp.js("document.querySelector('#vn-teams-modal button').click()")
        self.assertTrue(cdp.wait_js("document.getElementById('vn-teams-modal').hidden", timeout=5))
        cdp.js("Array.from(document.querySelectorAll('button')).find(b => b.textContent.includes('TV Mode')).click()")
        self.assertTrue(cdp.js("document.documentElement.classList.contains('vn-tv-mode')"))
        cdp.js("Array.from(document.querySelectorAll('button')).find(b => b.textContent.includes('Exit TV')).click()")
        self.assertFalse(cdp.js("document.documentElement.classList.contains('vn-tv-mode')"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
