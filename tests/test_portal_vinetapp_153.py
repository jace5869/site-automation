#!/usr/bin/env python3
"""1.153.0: Comprehensive tests for Operations VI & NetApp tabbed workspace (/portal/ops).

Verifies:
- ANCC tab retirement (_ancc_nav removed) & unified Operations menu (VI & NetApp | Active Directory | Site map)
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
- Excluded panels (VM snapshots, powered-off age, vCenter-wide alarms, LIF home port) NOT shown
- Headless Chrome interactive verification (tabs, hash, remembered tab, search, Pin, Share to Teams, feedback, TV mode, zero JS errors)

Placeholder data only (SITEA, SITEB, corp.example.mil, 192.0.2.x, 198.51.100.x).
"""
import copy
import datetime
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
from page_access_fixture import grant_pages
import unittest
from types import SimpleNamespace
from unittest.mock import Mock
import urllib.error
import urllib.request
from xml.etree import ElementTree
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
import wall_live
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
        "ems": {
            "rows": [
                {"t": "2026-12-03T02:30:00Z", "shown": "2026-12-03 02:30 UTC", "cluster": "na-sitea-01", "node": "na-sitea-01a", "ev": "disk.fail.reported", "n": 2, "st": "critical", "sev": "Alert", "msg": "Disk 1.0.4 failed", "site": "SITEA"},
            ],
            "counts": {"events": 2, "kinds": 1, "left_out": 0, "hours": 24.0}, "errors": [],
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


def center_view(count, now=NOW, unassigned=False):
    """Same VM ids and child names in different vCenters, two paths per service."""
    sources = {}
    for i in range(count + int(unassigned)):
        code = ("SITEA", "SITEB", "SITEC", "SITEA1", "SITEB1")[i] if i < count else "unassigned"
        name = code + "-vc.corp.example.mil"
        vms = [{"id": "vm-%d" % p, "name": "app%d" % p, "svc": "Service %d" % p,
                "pri": "P%d" % p, "power": "poweredOn"} for p in (3, 2, 1)]
        snap = {"site": "SITEC", "hosts": [], "clusters": [], "vms": vms, "datastores": [
            {"name": "SITEB-store%d" % j, "type": "VMFS", "capacity": TB, "free": TB // 100,
             "accessible": True, "vm_ids": ["vm-1", "vm-2", "vm-3"]} for j in (1, 2)]}
        sources["vc:" + name] = {"kind": "vcenter", "name": name, "snap": snap, "state": "ok", "at": now}
        cluster = code + "-na"
        sources["ontap:" + cluster] = {"kind": "ontap", "name": cluster, "state": "ok", "at": now,
            "snap": {"cluster": cluster, "aggrs": [{"name": "SITEC-aggr", "size": TB, "used": TB // 2}]}}
    return {"sources": sources, "history": {}, "cap_history": {}}


CENTER_PATTERN = r"^(SITE[ABC][0-9]*)-"


class CenterTests(unittest.TestCase):
    def test_volume_reason_and_zero_reserve(self):
        view, _, nal = make_rich_fixture()
        src = "ontap:na-sitea-01"
        vol = view["sources"][src]["snap"]["volumes"][2]
        vol.update(size=100, used=63, snap_reserve=0, snap_used=10)

        def read():
            doc = ops_model.build_ops_model(view, nal_shown=nal, now=NOW)
            row = next(v for v in doc["netapp"]["volumes"] if v["name"] == vol["name"])
            titles = [a["title"] for a in doc["alerts"]["items"] if a["object_id"] == row["id"]]
            return row, " ".join(titles)

        row, title = read()
        self.assertEqual((row["sev"], row["snap_sev"], row["snap_overflow"], title), ("ok", "info", False, ""))
        vol.update(used=99)
        self.assertIn("99%", read()[1])
        vol.update(used=63, state="offline")
        self.assertIn("Offline", read()[1])
        vol.update(state="online", snap_reserve=5)
        self.assertIn("Snapshot overflow", read()[1])
        vol.update(snap_reserve=0)
        nal["run"]["opts"].update(days_warn=5, days_crit=1)
        view["cap_history"]["vol", src, vol["svm"], vol["name"]] = [(NOW-86400, 44.5, 100), (NOW, 63, 100)]
        row, title = read()
        self.assertEqual((row["sev"], row["reason"]), ("warn", "Runway 2 d"))
        self.assertIn(row["reason"], title)

    def test_confirmed_chain_counts_and_ems_age(self):
        view, fleet, nal = make_rich_fixture()
        nal["parts"]["ems"]["counts"]["hours"] = 8
        event = nal["parts"]["ems"]["rows"][0]
        event["t"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW-5*3600))
        opts = {"site_pattern": "(?i)(SITE[ABC])"}
        view["sources"]["vc:vc01.sitea.corp.example.mil"]["snap"]["datastores"][0]["free"] = 2 * TB
        doc = ops_model.build_ops_model(view, fleet_snap=fleet, nal_shown=nal, now=NOW, opts=opts)
        items = doc["alerts"]["items"]
        self.assertEqual(next(a["pri"] for a in items if a["condition"] == "ems"), "P2")
        chain = [a for a in items if a.get("chain_label") == "ds_sitea_prod01"]
        self.assertTrue({"vol_health", "aggr_capacity", "ds_capacity"} <= {a["condition"] for a in chain})
        self.assertEqual({a["pri"] for a in chain}, {"P1", "P2"})
        p1, p2 = [{a["chain_id"] for a in items if a["pri"] == pri} for pri in ("P1", "P2")]
        self.assertEqual((doc["summary"]["p1"], doc["summary"]["p2"]), (len(p1), len(p2 - p1)))
        for src in view["sources"].values():
            src["state"] = "error"
        fleet["feed"]["state"] = "error"
        nal["run"]["old"] = True
        doc = ops_model.build_ops_model(view, fleet_snap=fleet, nal_shown=nal, now=NOW, opts=opts)
        counts = doc["alerts"]["counts"]
        self.assertEqual((counts["p1"], counts["p2"]), (0, 0))
        self.assertGreater(counts["not_read"], 0)
        self.assertEqual(counts["not_read"], len(doc["alerts"]["items"]))
        self.assertTrue(doc["alerts"]["p1"])

    def test_owner_centers_priorities_and_distinct_counts(self):
        for count in (1, 3, 5):
            with self.subTest(count=count):
                doc = ops_model.build_ops_model(center_view(count), opts={"site_pattern": CENTER_PATTERN}, now=NOW)
                self.assertEqual(len(doc["centers"]), count)
                self.assertFalse(doc["has_no_site"])
                self.assertEqual(len(doc["tiles"]["split"][2]["faces"]), count)
                self.assertEqual(len(doc["tiles"]["split"][3]["faces"]), count)
                self.assertEqual(len(doc["tiles"]["grid"][2]["faces"]), count)
                rows = doc["what_breaks"]["services"]
                self.assertEqual([r["pri"] for r in rows], sorted(["P1", "P2", "P3"] * count))
                self.assertEqual(len({(r["site"], r["name"]) for r in rows}), 3 * count)
                for row in rows:
                    self.assertEqual((row["vms"], len(set(row["chains"])), row["rank"]), (1, 2, 2))

    def test_volume_alert_does_not_spread_to_a_sibling(self):
        view, fleet, nal = make_rich_fixture()
        snap = view["sources"]["ontap:na-sitea-01"]["snap"]
        for vol in snap["volumes"]:
            vol["aggr"] = "aggr1_ssd_a01"
        snap["luns"][0]["aggr"] = "aggr1_ssd_a01"
        nal["parts"]["perf"]["rows"] = [
            {"cluster": snap["cluster"], "svm": "svm_sitea_vi", "vol": "vol_prod_sql01",
             "lun": "lun1", "lat": 99, "st": "critical"}]
        doc = ops_model.build_ops_model(view, fleet_snap=fleet, nal_shown=nal, now=NOW)
        stores = {d["name"]: d for d in doc["datastores"]}
        hit = next(a for a in doc["alerts"]["items"] if a["condition"] == "perf_latency")
        self.assertTrue(stores["ds_sitea_prod01"]["aggr_id"])
        self.assertEqual(stores["ds_sitea_prod01"]["aggr_id"], stores["ds_sitea_app02"]["aggr_id"])
        self.assertIn(hit["key"], stores["ds_sitea_prod01"]["chain_alerts"])
        self.assertNotIn(hit["key"], stores["ds_sitea_app02"]["chain_alerts"])

    def test_fleet_priorities_and_shared_vm(self):
        view = center_view(1)
        vm = view["sources"]["vc:SITEA-vc.corp.example.mil"]["snap"]["vms"][0]
        del vm["svc"], vm["pri"]
        fleet = {"nodes": [{"caption": vm["name"], "groups": ["svc_Reporting", "svc_Billing", "svc_Billing"]}]}
        opts = {"site_pattern": CENTER_PATTERN, "service_priority": {"Billing": 1, "Reporting": 2}}
        doc = ops_model.build_ops_model(view, fleet_snap=fleet, opts=opts, now=NOW)
        rows = {r["name"]: r for r in doc["what_breaks"]["services"]}
        self.assertEqual((rows["Billing"]["pri"], rows["Reporting"]["pri"]), ("P1", "P2"))
        self.assertEqual(rows["Billing"]["vm_ids"], rows["Reporting"]["vm_ids"])
        self.assertEqual((rows["Billing"]["vms"], len(rows["Billing"]["chains"])), (1, 2))

    def test_no_site_once_and_live_saved_mirror_destinations(self):
        view = center_view(3, unassigned=True)
        view["sources"]["ontap:SITEA-na"]["snap"]["snapmirror"] = [
            {"src_cluster": "SITEA-na", "dst_cluster": "SITEB-na", "src": "svm:a", "dst": "svm:b",
             "state": "broken_off", "healthy": False}]
        _, _, nal = make_rich_fixture()
        nal["parts"]["snapmirror"] = {"rows": [
            {"sc": "SITEB-na", "dc": "SITEC-na", "src": "svm:b", "dst": "svm:c", "site": "SITEA",
             "st": "critical", "healthy": False, "word": "Broken off"}]}
        doc = ops_model.build_ops_model(view, nal_shown=nal, opts={"site_pattern": CENTER_PATTERN}, now=NOW)
        self.assertTrue(doc["has_no_site"])
        self.assertEqual(doc["what_breaks"]["sites"], ["SITEA", "SITEB", "SITEC"])
        self.assertEqual([r["pri"] for r in doc["what_breaks"]["services"] if not r["site"]], ["P1", "P2", "P3"])
        self.assertCountEqual([(r["src_site"], r["dst_site"]) for r in doc["netapp"]["snapmirror"]],
                              [("SITEA", "SITEB"), ("SITEB", "SITEC")])
        self.assertCountEqual([a["site"] for a in doc["alerts"]["items"] if a["condition"] == "snapmirror"],
                              ["SITEB", "SITEC"])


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
            "PORTAL_WALL_NETWORK_VIEWS": "1",
            "PORTAL_SWIS_URL": "https://swis.corp.example.mil",
            "PORTAL_SWIS_LOGIN": json.dumps({"user": "ro", "password": "x"}),
            "PORTAL_WALL_FEEDBACK": "1",
            "PORTAL_ADMINS": json.dumps([ADMIN_CN]),
            "PORTAL_READERS": json.dumps([ADMIN_CN, VIEWER_CN]),
        }
        self.cfg = sp.Config(self.env)
        self.portal = sp.Portal(self.cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
        grant_pages(self.cfg, ["ops", "snapmirror", "ad", "sitemap", "wall"], [VIEWER_CN])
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

    def _req(self, method, path, cn=VIEWER_CN, body=None, csrf=True, handler=None, address="192.0.2.9"):
        h_cls = handler or self.handler
        h = h_cls.__new__(h_cls)
        h.command = method
        h.path = path
        h.request_version = "HTTP/1.1"
        h.requestline = "%s %s HTTP/1.1" % (method, path)
        h.client_address = (address, 4321)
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

    def test_snapmirror_history_routes_and_db(self):
        path = "/api/ops/snapmirror/"
        code, _, body = self._req("GET", path + "days")
        self.assertEqual(code, 200)
        days = json.loads(body)["days"]
        self.assertEqual(len(days), 14)
        self.assertFalse(any(d["runs"] for d in days))
        db_file = os.path.join(self.tmp, "history.sqlite")
        self.nal.db = sp.netapp_live.Database(lambda: sqlite3.connect(db_file), mark="?")
        self.cfg.tz, _ = sp.site_time.zone("Europe/Berlin")
        self.cfg.tz_name = "Europe/Berlin"
        handler = sp.make_handler(self.cfg, self.portal, STATIC, wall=self.wall, nal=self.nal)

        def get(suffix):
            code, _, body = self._req("GET", path + suffix, handler=handler)
            return code, json.loads(body)

        self.assertFalse(any(d["runs"] for d in get("days")[1]["days"]))   # login present, tables not created yet
        today = datetime.datetime.now(self.cfg.tz).date()
        start = datetime.datetime.combine(today, datetime.time.min, self.cfg.tz).astimezone(datetime.timezone.utc)
        counts = {"broken": 0, "lagging": 0, "unknown": 0, "all": 1}
        connection = sqlite3.connect(db_file)
        with connection:
            connection.executescript("CREATE TABLE ontap_live_run(run_id INTEGER, read_at TEXT, clusters TEXT, not_read TEXT, opts TEXT);"
                                     "CREATE TABLE ontap_live_part(run_id INTEGER, part TEXT, body TEXT);")
            for rid, delta, state in ((1, -60, "ok"), (2, 0, "critical"), (3, 0, "unknown"), (4, 60, "ok")):
                at = (start + datetime.timedelta(seconds=delta)).strftime("%Y-%m-%d %H:%M:%S")
                connection.execute("INSERT INTO ontap_live_run VALUES (?, ?, '[]', '[]', '{}')", (rid, at))
                row = {"src": "SITEA://svm/vol", "dst": "SITEB://svm/vol", "st": state, "dc": "SITEB"}
                body = {"counts": dict(counts, broken=int(state == "critical"), unknown=int(state == "unknown")), "rows": [row]}
                connection.execute("INSERT INTO ontap_live_part VALUES (?, ?, ?)", (rid, "nodes" if rid == 4 else "snapmirror", json.dumps(body)))
                if rid in (1, 2):
                    connection.execute("INSERT INTO ontap_live_part VALUES (?, 'sm_summary', ?)", (rid, json.dumps({"worst": state})))
        connection.close()
        self.assertEqual(get("days")[1]["days"][-2:], [
            {"day": (today - datetime.timedelta(days=1)).isoformat(), "runs": 1, "worst": "ok"},
            {"day": today.isoformat(), "runs": 2, "worst": "critical"}])
        self.assertEqual([r["run_id"] for r in get("runs?day=" + today.isoformat())[1]["runs"]], [2, 3])
        self.assertEqual(get("run?at=2")[1]["source"], "history")
        self.assertEqual(get("run?at=2")[1]["counts"]["critical"], 1)
        for suffix, code in (("run?at=0", 400), ("run?at=invalid", 400), ("run?at=9999999999999999999", 400),
                             ("run?at=4", 404), ("run?at=987", 404)):
            status, out = get(suffix)
            self.assertEqual(status, code)
            self.assertIn("SA-PORTAL-50", out["error"])
        self.assertEqual(get("runs?day=2026-02-31")[0], 400)
        for endpoint in ("days", "runs?day=" + today.isoformat(), "run?at=2"):
            self.assertIn(self._req("GET", path + endpoint, cn=None, handler=handler)[0], (401, 403))
            self.cfg.operations = False
            self.assertEqual(get(endpoint)[0], 404)
            self.cfg.operations = True

    def test_snapmirror_overview_preserves_its_row_limit(self):
        full = {"counts": {"all": 51}, "rows": [{"dst": "svm:vol%d" % i} for i in range(51)]}
        overview = sp.netapp_live.model({"opts": {}}, [], [], [("snapmirror", json.dumps(full))])["parts"]["snapmirror"]
        self.assertEqual((len(overview["rows"]), overview["rows"][-1]["dst"], overview["counts"]["all"]), (50, "svm:vol49", 51))

    def test_snapmirror_history_uses_health_collection_outcomes(self):
        run = {"run_id": 11, "read_at": sp.snapmirror_page._iso(NOW), "opts": {},
               "clusters": [{"name": "SITEA", "address": "192.0.2.1"},
                            {"name": "SITEB", "address": "192.0.2.2", "error": "inventory failed"}],
               "not_read": ["192.0.2.2: inventory failed"],
               "part": {"rows": [], "errors": ["192.0.2.1: health connection failed"],
                        "reads": [{"cluster": "SITEA", "address": "192.0.2.1", "error": "health connection failed"},
                                  {"cluster": "SITEB", "address": "192.0.2.2", "error": ""}]}}
        doc = sp.snapmirror_page.build_saved_doc(run)
        self.assertEqual(doc["not_read"], ["SITEA"])
        self.assertEqual(doc["counts"]["clusters_not_read"], 1)
        self.assertEqual([(r["cluster"], r["state"]) for r in doc["reads"]], [("SITEA", "error"), ("SITEB", "ok")])
        self.assertEqual(doc["errors"], ["192.0.2.1: health connection failed"])
        run["part"]["reads"] = []
        self.assertEqual(sp.snapmirror_page.build_saved_doc(run)["reads"], [])
        del run["part"]["reads"]
        run["part"]["rows"] = [{"src": "a:v", "dst": "b:v", "dc": "SITEB", "st": "ok"}]
        for alias in ("SITEA", "192.0.2.1"):
            run["part"]["errors"] = [alias + ": health collection failed"]
            legacy = sp.snapmirror_page.build_saved_doc(run)
            self.assertEqual(legacy["not_read"], ["SITEA"])
            self.assertEqual(legacy["reads"][0]["why"], "health collection failed")

    def test_snapmirror_saved_and_live_relationship(self):
        from ontap_live_filters import _sm_row
        sm = sp.snapmirror_page
        cluster = "SITEB-01"
        rec = {"source": {"path": "svm:primary", "cluster": {"name": "SITEA-01"}},
               "destination": {"path": "svm:backup"}, "healthy": True, "state": "snapmirrored", "lag_time": "PT3H",
               "transfer": {"bytes_transferred": 2048}, "transfer_schedule": {"name": "hourly"}, "policy": {"type": "vault"}}
        saved_row = _sm_row(rec, False, {"_name": cluster}, {"hourly": 3600}, 24 * 3600, 72 * 3600)
        settings = {"site_pattern": "^(SITE[A-Z])"}
        at = sm._iso(NOW)
        saved = sm.build_saved_doc({"run_id": 91, "read_at": at, "clusters": [{"name": cluster}],
                                    "opts": {"lag_warn_hours": 24, "lag_crit_hours": 72}, "not_read": [],
                                    "part": {"rows": [saved_row], "counts": {"all": 2}}}, settings)
        live_row = {"src": "svm:primary", "dst": "svm:backup", "src_cluster": "SITEA-01", "state": "snapmirrored",
                    "healthy": True, "lag_s": 10800, "sched": "hourly", "ptype": "vault", "prog": 2048}
        view = {"sources": {cluster: {"kind": "ontap", "state": "ok", "at": NOW, "snap": {
            "cluster": cluster, "snapmirror": [live_row], "schedules": {"hourly": 3600}}}}}
        live = sm.build_doc(view, settings, NOW)
        for key in ("st", "word", "kind", "lag", "age_s", "read_at", "edge", "src_site", "dst_site", "last_size"):
            self.assertEqual(saved["rows"][0][key], live["rows"][0][key], key)
        self.assertEqual((saved["source"], saved["at"], saved["run_id"]), ("history", at, 91))
        self.assertEqual(saved["edges"], live["edges"])
        self.assertEqual(saved["capacity"], live["capacity"])
        self.assertTrue(saved["incomplete"])
        self.assertIn("1 of 2", saved["errors"][0])

    def test_saved_lag_uses_portal_limits_at_read_time(self):
        sm = sp.snapmirror_page
        row = {"src": "a:v", "dst": "b:v", "healthy": True, "lag": 60 * 3600, "st": "critical", "word": "Lagging"}
        run = {"run_id": 1, "read_at": sm._iso(NOW), "opts": {"lag_crit_hours": 48}, "part": {"rows": [row]},
               "clusters": [], "not_read": []}
        for opts, expected in (({}, "warning"), ({"snapmirror_lag_crit_hours": 50}, "critical"),
                               ({"snapmirror_lag_warn_hours": 65}, "ok")):
            saved = sm.build_saved_doc(run, opts)
            self.assertEqual(saved["rows"][0]["st"], expected)
            self.assertEqual(saved["limits"], sm.build_doc(opts=opts)["limits"])

    def test_ancc_retired_and_operations_menu_exact(self):
        self.assertFalse(hasattr(sp, "_ancc_nav"))
        code, _, html = self._req("GET", "/ops", cn=VIEWER_CN)
        self.assertEqual(code, 200)
        self.assertNotIn('data-nav-dd="ancc"', html)
        self.assertIn('data-nav-dd="ops"', html)
        self.assertIn("vi-netapp.js", html)
        self.assertIn("vi-netapp.css", html)
        self.assertNotIn("wall-share.js", html)
        self.assertNotIn("ANCC", html)
        self.assertNotIn("<script>", html)
        # Menu order: VI & NetApp | Active Directory | Site map
        idx_vn = html.index(">VI &amp; NetApp<")
        idx_ad = html.index(">Active Directory<")
        idx_sm = html.index(">Site map<")
        self.assertTrue(idx_vn < idx_ad < idx_sm)

    def test_sitemap_operations_href(self):
        html = sp.sitemap_page(self.cfg, VIEWER_CN, {})
        self.assertIn('data-ops-url="/portal/ops"', html)

    def test_internal_health_reports_last_ad_refresh(self):
        now_t = time.time()
        cases = (
            (SimpleNamespace(last=None, seconds=300, want={"readers": ["SG_Read"]}), None, False, ["SG_Read"]),
            (
                SimpleNamespace(
                    last={"ok": True, "at": now_t - 10, "groups": {"readers": [{"setting": "SG_Read", "found": True}]}},
                    seconds=300, want={"readers": ["SG_Read"]},
                ),
                True, True, [],
            ),
            (
                SimpleNamespace(
                    last={"ok": True, "at": now_t - 900, "groups": {"readers": [{"setting": "SG_Read", "found": True}]}},
                    seconds=300, want={"readers": ["SG_Read"]},
                ),
                True, False, [],
            ),
            (
                SimpleNamespace(
                    last={"ok": True, "at": now_t - 10, "groups": {"readers": [{"setting": "SG_Read", "found": False}]}},
                    seconds=300, want={"readers": ["SG_Read"]},
                ),
                True, True, ["SG_Read"],
            ),
            (
                SimpleNamespace(
                    last={"ok": False, "at": now_t - 5, "error": "LDAP read failed"},
                    seconds=300, want={"readers": ["SG_Read"]},
                ),
                False, False, ["SG_Read"],
            ),
        )
        for ag_obj, want_ok, want_fresh, want_missing in cases:
            self.cfg.ad_groups = ag_obj
            code, _, body = self._req("GET", "/healthz", cn=None, address="127.0.0.1")
            self.assertEqual(code, 200)
            ad_g = json.loads(body)["ad_groups"]
            self.assertEqual(ad_g["ok"], want_ok)
            self.assertEqual(ad_g["fresh"], want_fresh)
            self.assertEqual(ad_g["missing_groups"], want_missing)
            self.assertGreater(ad_g["ttl"], 0)
        self.assertEqual(self._req("GET", "/healthz", cn=None)[0], 403)

    def test_picker_reports_platform_admin(self):
        self.portal.actions = {"fix": {"vars": {k: {"kind": kind} for k, kind in
                               (("host", "inventory_host"), ("report_job", "text"), ("finding_id", "text"))}}}
        self.portal.aap.call = Mock(return_value=(200, {"results": [{"is_superuser": True}]}))
        self.assertTrue(sp.pick_check(self.portal)["is_superuser"])

    def test_volume_and_lun_ids_preserve_component_boundaries(self):
        self.assertNotEqual(ops_model._vol_id("cl", "svm", "data-lun0"), ops_model._vol_id("cl", "svm", "data", "lun0"))
        self.assertNotEqual(ops_model._vol_id("a:b", "c", "data"), ops_model._vol_id("a", "b:c", "data"))

    def test_datastore_membership_uses_vm_moids(self):
        view, _, _ = make_rich_fixture()
        snap = view["sources"]["vc:vc01.sitea.corp.example.mil"]["snap"]
        vm = dict(snap["vms"][0], id="vm-17", name="duplicate")
        snap["vms"] = [vm, dict(vm, id="vm-18")]
        ds = snap["datastores"][0]
        ds.update(vm_names=["duplicate", "duplicate"], vm_ids=["vm-17", "vm-18"], vms=2)
        doc = ops_model.build_ops_model(view, now=NOW)
        row = next(d for d in doc["datastores"] if d["name"] == ds["name"])
        self.assertEqual({v["id"] for v in row["vms"]}, {"vm-17", "vm-18"})

    def test_collector_shapes_storage_and_failover_fields(self):
        usage = wall_live._val(ElementTree.fromstring(
            '<val xmlns="urn:vim25" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
            'xsi:type="ArrayOfVirtualMachineUsageOnDatastore">'
            '<item><datastore>ds-1</datastore><committed>0</committed></item>'
            '<item><datastore>ds-2</datastore><committed>640</committed></item>'
            '<item><datastore>ds-3</datastore></item></val>'))
        self.assertNotIn("storage.perDatastoreUsage", wall_live.VM_PATHS)
        self.assertIn("configuration.drsConfig.enabled", wall_live.CLUSTER_PATHS)
        snap = wall_live.shape([
            ("VirtualMachine", "vm-1", {"storage.perDatastoreUsage": usage}),
            ("Datastore", "ds-1", {}),
            ("ClusterComputeResource", "cl-1", {"configuration.drsConfig.enabled": "false"}),
            ("HostSystem", "host-1", {"summary.hardware.cpuMhz": "2200", "summary.hardware.numCpuCores": "4",
                                      "summary.quickStats.overallCpuUsage": "1000", "summary.hardware.memorySize": str(8 * GB),
                                      "summary.quickStats.overallMemoryUsage": "512"})])
        self.assertEqual(snap["vms"][0]["committed_by_ds"], {"ds-1": 0, "ds-2": 640})
        self.assertEqual(snap["datastores"][0]["ref"], "ds-1")
        self.assertIs(snap["clusters"][0]["drs"], False)
        host = snap["hosts"][0]
        self.assertEqual((host["cpu_capacity"], host["cpu_used_mhz"], host["mem_capacity"], host["mem_used_mb"]),
                         (8800, 1000, 8 * GB, 512))

    def test_host_spare_and_aggregate_dependencies(self):
        view, _, _ = make_rich_fixture()
        src = view["sources"]["vc:vc01.sitea.corp.example.mil"]
        snap = src["snap"]
        snap.update(version="8.0.3", build="12345")
        snap["clusters"][0]["drs"] = False
        for h in snap["hosts"][:2]:
            h.update(cpu_capacity=100, cpu_used_mhz=35, mem_capacity=100 * GB,
                     mem_used_mb=30 * 1024, boot_time=src["at"] - 86400)
        na = view["sources"]["ontap:na-sitea-01"]["snap"]
        na["snapmirror"][0]["src_cluster"] = na["cluster"]
        ds = snap["datastores"][0]
        ds["ref"] = "datastore-1"
        vm = snap["vms"][0]
        vm.update(id="vm-42", committed_by_ds={"datastore-1": 0, "datastore-2": 5 * GB})
        snap["datastores"].append(dict(ds, ref="datastore-2", name="ds_sitea_other"))
        doc = ops_model.build_ops_model(view, now=NOW)
        vc = next(v for v in doc["vcenters"] if v["name"] == src["name"])
        self.assertEqual((vc["version"], vc["build"]), ("8.0.3", "12345"))
        self.assertEqual(vc["clusters"][0]["hosts"][0]["uptime"], "1d")
        self.assertEqual(vc["clusters"][0]["hosts"][0]["build_number"], "23305546")
        cl = next(c for c in doc["vmware"]["clusters"] if c["name"] == snap["clusters"][0]["name"])
        self.assertIs(cl["drs"], False)
        self.assertIs(cl["n_plus_one"], True)
        hosts = snap["hosts"][:2]
        hosts[0]["cpu_capacity"] *= 2
        hosts[0]["cpu_used_mhz"] = 57
        self.assertIs(ops_model._n_plus_one(hosts, [], 92, 95), False)  # 92% after the bigger host fails
        hosts[0]["cpu_used_mhz"] = 35
        hosts[0]["mem_used_mb"] = 65 * 1024
        self.assertIs(ops_model._n_plus_one(hosts, [], 92, 95), False)
        hosts[0]["mem_capacity"] = None
        self.assertIsNone(ops_model._n_plus_one(hosts, [], 92, 95))
        ag = next(a for a in doc["netapp"]["aggregates"] if a["name"] == "aggr1_ssd_a01")
        volumes = {v["name"]: v for v in doc["netapp"]["volumes"] if v["id"] in ag["volume_ids"]}
        self.assertEqual(set(volumes), {"vol_prod_sql01", "vol_file_shares"})
        self.assertEqual(volumes["vol_prod_sql01"]["mirror_role"], "source")
        self.assertEqual(volumes["vol_file_shares"]["ds_ids"], [])
        stores = [d for d in doc["datastores"] if d["aggr_id"] == ag["id"]]
        self.assertEqual({d["id"] for d in stores}, set(volumes["vol_prod_sql01"]["ds_ids"]))
        self.assertEqual((ag["ds_count"], ag["vm_count"]), (2, 5))
        self.assertEqual({v["committed"] for d in stores for v in d["vms"] if v["id"] == "vm-42"}, {0, 5 * GB})
        self.assertTrue(all(v["committed"] is None for d in stores for v in d["vms"] if not v["id"]))

    def test_no_vm_usage_request(self):
        # 1.161.0 gate: VM disk use per datastore is not read (one request only; a second one could stall the live read)
        src = wall_live.VcenterSource("vc.corp.example.mil", "reader", "placeholder")
        src.view = "view-1"
        src._properties = Mock(side_effect=[[("VirtualMachine", "vm-1", {"name": "app01"})]])
        vm = wall_live.shape(src._retrieve())["vms"][0]
        self.assertEqual(src._properties.call_count, 1)
        self.assertNotIn("storage.perDatastoreUsage", src._properties.call_args_list[0].args[0])
        self.assertEqual(vm["name"], "app01")
        self.assertNotIn("committed_by_ds", vm)

    def test_same_cluster_name_in_two_datacenters(self):
        view, _, _ = make_rich_fixture()
        src = view["sources"]["vc:vc01.sitea.corp.example.mil"]
        snap = src["snap"]
        snap["hosts"] = snap["hosts"][:2]
        snap["clusters"] = []
        for dc, host in zip(("DC1", "DC2"), snap["hosts"]):
            host.update(cluster="CL01", datacenter=dc)
            snap["clusters"].append({"name": "CL01", "hosts": [host["name"]]})
        rows = [c for c in ops_model.build_ops_model(view, now=NOW)["vmware"]["clusters"] if c["vc"] == src["name"]]
        self.assertEqual(len({c["id"] for c in rows}), 2)
        self.assertEqual([(c["hosts_total"], c["n_plus_one"]) for c in rows], [(1, False), (1, False)])

    def test_stale_capacity_verdict_and_mapping(self):
        view, _, nal = make_rich_fixture()
        src = view["sources"]["vc:vc01.sitea.corp.example.mil"]
        for h in src["snap"]["hosts"][:2]:
            h.update(cpu_capacity=100, cpu_used_mhz=35, mem_capacity=100 * GB, mem_used_mb=30 * 1024)
        nal["aggrs"].append(dict(nal["aggrs"][0], a="db-only"))
        for state, age, current in (("ok", 1, True), ("error", 1, False), ("ok", 86400, False)):
            src.update(state=state, at=NOW - age)
            doc = ops_model.build_ops_model(view, nal_shown=nal, now=NOW)
            c = next(c for c in doc["vmware"]["clusters"] if c["name"] == "SITEA-CL01")
            self.assertIs(c["n_plus_one"], True if current else None)
            ag = {a["name"]: a for a in doc["netapp"]["aggregates"]}
            self.assertIs(ag["aggr1_ssd_a01"]["mapping_available"], current)
            self.assertFalse(ag["db-only"]["mapping_available"])

    def test_flexgroup_and_unread_vm_membership(self):
        view, _, _ = make_rich_fixture()
        na = view["sources"]["ontap:na-sitea-01"]["snap"]
        src = wall_live.OntapSource("192.0.2.1", "reader", "placeholder")
        names = [a["name"] for a in na["aggrs"][:2]]
        src._read = Mock(return_value=({"name": na["cluster"]}, [], {"volumes": [
            {"name": "vol_prod_sql01", "aggregates": [{"name": n} for n in names]}]}, {}))
        volume = src.poll()["volumes"][0]
        self.assertEqual(volume["aggrs"], names)
        next(v for v in na["volumes"] if v["name"] == volume["name"])["aggrs"] = volume["aggrs"]
        snap = view["sources"]["vc:vc01.sitea.corp.example.mil"]["snap"]
        ds = snap["datastores"][0]
        ds["vm_ids"] = ["vm-101"]
        snap["datastores"] = [ds, dict(ds, name="ds_other", vm_ids=["vm-102"])]
        doc = ops_model.build_ops_model(view, now=NOW)
        vol = next(v for v in doc["netapp"]["volumes"] if v["name"] == volume["name"])
        for ag in [a for a in doc["netapp"]["aggregates"] if a["name"] in names]:
            self.assertIn(vol["id"], ag["volume_ids"])
            self.assertEqual((ag["ds_count"], ag["vm_count"], ag["vm_unread_count"]), (2, 2, 2))
            self.assertFalse(ag["vm_count_partial"])
        self.assertEqual({i for d in doc["datastores"] for i in d["unread_vm_ids"]}, {"vm-101", "vm-102"})

    def test_db_snapmirror_cluster_keys(self):
        _, _, nal = make_rich_fixture()
        src, dst = nal["volumes"][:2]
        rel = {"src": src["svm"] + ":" + src["v"], "dst": dst["svm"] + ":" + dst["v"]}
        for owners in ({"src_cluster": src["c"], "dst_cluster": dst["c"], "sc": "other", "dc": "other"},
                       {"sc": src["c"], "dc": dst["c"]}):
            nal["parts"]["snapmirror"] = {"rows": [dict(rel, **owners)]}
            na = ops_model.build_ops_model({}, nal_shown=nal, now=NOW)["netapp"]
            roles = {v["name"]: v["mirror_role"] for v in na["volumes"]}
            self.assertEqual((roles[src["v"]], roles[dst["v"]]), ("source", "destination"))
            self.assertEqual(na["snapmirror"][0]["cluster"], dst["c"])

    def test_db_only_snapmirror_without_health_or_lag(self):
        _, _, nal = make_rich_fixture()
        nal["parts"]["snapmirror"] = {"rows": [{"dst": "svm:dst", "word": "Healthy", "st": "ok"}]}
        sm = ops_model.build_ops_model({}, nal_shown=nal, now=NOW)["netapp"]["snapmirror"][0]
        self.assertEqual((sm["sev"], sm["health_label"], sm["healthy"]), ("unknown", "Unknown", None))

    def test_failed_vcenter_site(self):
        for name, site in (("vc", "unknown"), ("vcab12", "unknown"), ("SITEA-vc", "SITEA")):
            doc = ops_model.build_ops_model({"sources": {"v": {"kind": "vcenter", "state": "error", "name": name}}},
                                            opts={"site_pattern": "^(SITE[A-Z])-"}, now=NOW)
            self.assertEqual(doc["alerts"]["p1"][0]["site"], site)

    def test_backed_by_live_only_shared_and_single_host(self):
        # A2: "Backed by" strictly from LIVE LUN serial (shared OR single-host VMFS) or live NFS export+LIF IP; zero DB name fallback.
        view, _, nal = make_rich_fixture()
        vc = view["sources"]["vc:vc01.sitea.corp.example.mil"]
        na = view["sources"]["ontap:na-sitea-01"]
        ds = next(d for d in vc["snap"]["datastores"] if d["name"] == "ds_sitea_app02")

        # Live LUNs present: BOTH shared=True and single-host shared=False VMFS match by LUN serial!
        for shared in (True, False):
            ds.update(type="VMFS", shared=shared)
            doc = ops_model.build_ops_model({"sources": {"vc": vc, "na": na}}, nal_shown=nal, now=NOW)
            row = next(d for d in doc["datastores"] if d["name"] == ds["name"])
            self.assertTrue(row["backed_by"]["matched"], "shared=%s should match via live LUN serial" % shared)
            self.assertEqual(row["backed_by"]["volume"], "vol_app_lun02")
            self.assertNotIn("expand", row)

        # vSAN / local never match even with DB rows
        for kind in ("vsan", "local"):
            ds.update(type=kind, shared=True)
            doc = ops_model.build_ops_model({"sources": {"vc": vc, "na": na}}, nal_shown=nal, now=NOW)
            row = next(d for d in doc["datastores"] if d["name"] == ds["name"])
            self.assertFalse(row["backed_by"]["matched"])
            self.assertEqual(row["vol_name"], "Not verified")

        # Remove live LUNs -> NO cached DB name match fallback allowed (shows "Not verified")
        ds.update(type="VMFS", shared=True)
        na_no_luns = copy.deepcopy(na)
        del na_no_luns["snap"]["luns"]
        doc = ops_model.build_ops_model({"sources": {"vc": vc, "na": na_no_luns}}, nal_shown=nal, now=NOW)
        row = next(d for d in doc["datastores"] if d["name"] == ds["name"])
        self.assertFalse(row["backed_by"]["matched"])
        self.assertEqual(row["vol_name"], "Not verified")
        self.assertFalse(any(row["id"] in (v.get("ds_ids") or ()) for v in doc["netapp"]["volumes"]))

    def test_retired_urls_redirect_302_never_404(self):
        cases = [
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
            expand_url="/portal/actions/netapp_expand",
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
        self.assertNotIn("expand", ds_map["ds_sitea_prod01"])
        self.assertTrue(ds_map["ds_sitea_app02"]["backed_by"]["matched"])
        self.assertNotIn("expand", ds_map["ds_sitea_app02"])
        self.assertFalse(ds_map["ds_sitea_local"]["backed_by"]["matched"])
        self.assertEqual(ds_map["ds_sitea_local"]["vol_name"], "Not verified")

        # NetApp: aggrs + vols days-to-full, snap reserve overflow, plain expand link, SnapMirror, HA nodes, disks/spares, ONTAP drift, top-10 perf
        na = doc["netapp"]
        self.assertEqual(na["expand_url"], "/portal/actions/netapp_expand")
        self.assertEqual(na["expand_label"], "Expand: run NetApp - expand volume")
        self.assertEqual(na["snap_overflow_count"], 2)
        vol_map = {v["name"]: v for v in na["volumes"]}
        self.assertTrue(vol_map["vol_prod_sql01"]["snap_overflow"])
        self.assertGreater(vol_map["vol_prod_sql01"]["snap_pct"], 100)
        self.assertNotIn("expand", vol_map["vol_prod_sql01"])
        self.assertNotIn("expand", vol_map["vol_app_lun02"])
        self.assertEqual(vol_map["vol_app_lun02"]["lun_count"], 1)
        self.assertEqual(vol_map["vol_app_lun02"]["lun_label"], "1 LUN")
        self.assertEqual(vol_map["vol_app_lun02"]["lun_sev"], "ok")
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
        for forbidden in ("VM Snapshots", "Powered-Off-Long", "vCenter Triggered Alarms", "LIFs Not on Home Port", "Cert Expiry", "Enter Maintenance", "openMaintModal"):
            self.assertNotIn(forbidden, js, "Excluded item found in vi-netapp.js: " + forbidden)
        self.assertNotIn("innerHTML", js)

    # ---- Gate 1 focused regression tests (one per P1 + key P2s) ----

    def test_p1_01_db_name_match_does_not_override_failed_live_match(self):
        view, fleet, nal = make_rich_fixture()
        # Local VMFS datastore sharing the exact name of a DB NetApp volume
        view["sources"]["vc:vc01.sitea.corp.example.mil"]["snap"]["datastores"].append({
            "name": "ds_sitea_app02_collision", "type": "VMFS", "capacity": 2 * TB, "free": 1 * TB,
            "accessible": True, "shared": False, "vmfs_extents": ["naa.600508b1001c9999"],
            "hosts": ["esx04.sitea.corp.example.mil"], "vms": 0, "vm_names": [],
        })
        nal["volumes"].append({
            "k": "na-sitea-01|svm_sitea_san|vol_old|lun_old", "c": "na-sitea-01", "svm": "svm_sitea_san",
            "v": "vol_old", "lun": "lun_old", "name": "vol_old", "aggr": "aggr2_ssd_a02",
            "ds": "ds_sitea_app02_collision", "size": 4 * TB, "used": 2 * TB, "pct": 50.0, "free": 2 * TB,
            "g": 10.0, "days": 90.0, "st": "ok",
            "x": [{"lun": "lun_old", "href": "/portal/actions/expand?vol=vol_old"}], "off": "", "site": "SITEA",
        })
        doc = ops_model.build_ops_model(view, fleet_snap=fleet, nal_shown=nal, now=NOW)
        ds = next(d for d in doc["datastores"] if d["name"] == "ds_sitea_app02_collision")
        self.assertFalse(ds["backed_by"]["matched"])
        self.assertEqual(ds["vol_name"], "Not verified")
        self.assertNotIn("expand", ds)
        self.assertIsNone(ds["days"])

    def test_p1_02_ha_readiness_handles_report_db_no_takeover(self):
        view, fleet, nal = make_rich_fixture()
        # Live node up with takeover=None (pre-9.8 ONTAP) + report DB says "No"
        view["sources"]["ontap:na-siteb-01"]["snap"]["nodes"][1]["takeover"] = None
        nal["parts"]["nodes"]["rows"][3]["takeover"] = "No"
        doc = ops_model.build_ops_model(view, fleet_snap=fleet, nal_shown=nal, now=NOW)
        node = next(n for n in doc["netapp"]["nodes"] if n["node"] == "na-siteb-01b")
        self.assertEqual(node["takeover"], "No")
        self.assertFalse(node["takeover_ok"])
        self.assertEqual(node["sev"], "warn")

    def test_p1_03_ontap_volume_uses_configured_volume_limits(self):
        view, fleet, nal = make_rich_fixture()
        # vol_file_shares is 91.0% used (9.1/10 TB) with snap_overflow disabled for clean % test
        vf = next(v for v in view["sources"]["ontap:na-sitea-01"]["snap"]["volumes"] if v["name"] == "vol_file_shares")
        vf["snap_used"] = 100 * GB
        doc = ops_model.build_ops_model(
            view, fleet_snap=fleet, nal_shown=nal, now=NOW,
            opts={"ds_warn": 85, "ds_crit": 95, "volume_warn": 80, "volume_crit": 90},
        )
        vol = next(v for v in doc["netapp"]["volumes"] if v["name"] == "vol_file_shares")
        self.assertEqual(vol["sev"], "crit")
        self.assertEqual(vol["warn"], 80.0)
        self.assertEqual(vol["crit"], 90.0)

    def test_p1_04_db_aggregate_uses_report_thresholds(self):
        _, _, nal = make_rich_fixture()
        nal["run"]["opts"].update({"aggr_warn_pct": 85, "aggr_crit_pct": 90, "aggr_max_pct": 90})
        nal["aggrs"] = [
            {"c": "na-dbonly-01", "a": "aggr_db92", "node": "na-dbonly-01a", "size": 10 * TB, "used": int(9.2 * TB),
             "pct": 92.0, "free": int(0.8 * TB), "g": 20.0, "full": 40.0, "d97": 10.0, "st": "critical", "site": "SITEA"},
        ]
        doc = ops_model.build_ops_model({"sources": {}}, nal_shown=nal, opts={"aggr_warn": 85, "aggr_crit": 97}, now=NOW)
        ag = next(a for a in doc["netapp"]["aggregates"] if a["name"] == "aggr_db92")
        self.assertEqual(ag["sev"], "crit")
        self.assertEqual(ag["crit"], 90.0)
        self.assertEqual(ag["expand_max_pct"], 90.0)

    def test_p1_05_live_volume_preserves_multiple_db_luns(self):
        view, fleet, nal = make_rich_fixture()
        # Add a live volume hosting TWO LUNs in DB (both with live LUN list and without live LUN list)
        view["sources"]["ontap:na-sitea-01"]["snap"]["volumes"].append({
            "name": "vol_multi_lun", "svm": "svm_sitea_san", "aggr": "aggr2_ssd_a02", "state": "online",
            "size": 10 * TB, "used": 6 * TB, "snap_reserve": 500 * GB, "snap_used": 100 * GB, "is_svm_root": False,
        })
        nal["volumes"].extend([
            {"k": "na-sitea-01|svm_sitea_san|vol_multi_lun|lun_a", "c": "na-sitea-01", "svm": "svm_sitea_san",
             "v": "vol_multi_lun", "lun": "lun_a", "name": "vol_multi_lun/lun_a", "aggr": "aggr2_ssd_a02",
             "ds": "ds_lun_a", "size": 4 * TB, "used": 3 * TB, "pct": 75.0, "free": 1 * TB, "g": 50.0, "days": 20.0,
             "st": "warning", "x": [{"lun": "lun_a", "href": "/portal/actions/expand?lun=lun_a"}], "off": "", "site": "SITEA"},
            {"k": "na-sitea-01|svm_sitea_san|vol_multi_lun|lun_b", "c": "na-sitea-01", "svm": "svm_sitea_san",
             "v": "vol_multi_lun", "lun": "lun_b", "name": "vol_multi_lun/lun_b", "aggr": "aggr2_ssd_a02",
             "ds": "ds_lun_b", "size": 4 * TB, "used": 3.5 * TB, "pct": 87.5, "free": 0.5 * TB, "g": 40.0, "days": 12.0,
             "st": "warning", "x": [{"lun": "lun_b", "href": "/portal/actions/expand?lun=lun_b"}], "off": "", "site": "SITEA"},
        ])
        doc = ops_model.build_ops_model(view, fleet_snap=fleet, nal_shown=nal, now=NOW)
        rows = [v for v in doc["netapp"]["volumes"] if v["name"] == "vol_multi_lun"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["luns"], ["lun_a", "lun_b"])
        self.assertEqual(rows[0]["lun_count"], 2)
        self.assertEqual(rows[0]["lun_label"], "2 LUNs")
        self.assertEqual(rows[0]["pct"], 60.0)
        self.assertIsNone(rows[0]["days"])
        self.assertNotIn("expand", rows[0])

        for row in nal["volumes"][-2:]:
            row.update(vol_size=10 * TB, vol_used=10 * TB)
        doc = ops_model.build_ops_model({}, nal_shown=nal, now=NOW)
        db_vol = next(v for v in doc["netapp"]["volumes"] if v["name"] == "vol_multi_lun")
        self.assertEqual((db_vol["pct"], db_vol["days"], db_vol["sev"], db_vol["luns"]), (100, 0, "crit", ["lun_a", "lun_b"]))
        self.assertNotIn("expand", db_vol)

    def test_p1_06_db_volume_severity_includes_days_to_full(self):
        _, _, nal = make_rich_fixture()
        nal["volumes"] = [
            {"k": "na-db-01|svm_a|vol_fast|", "c": "na-db-01", "svm": "svm_a", "v": "vol_fast", "lun": "",
             "name": "vol_fast", "aggr": "aggr1", "ds": "", "size": 10 * TB, "used": 5 * TB, "pct": 50.0, "free": 5 * TB,
             "g": 5000.0, "days": 1.0, "st": "critical", "x": [], "off": "", "site": "SITEA"},
        ]
        doc = ops_model.build_ops_model({"sources": {}}, nal_shown=nal, now=NOW)
        vol = doc["netapp"]["volumes"][0]
        self.assertEqual(vol["sev"], "crit")
        self.assertEqual(vol["days_sev"], "crit")

    def test_p1_07_live_snapmirror_does_not_hide_db_only_clusters(self):
        view, fleet, nal = make_rich_fixture()
        nal["parts"]["snapmirror"] = {
            "rows": [
                {"st": "critical", "word": "Broken off", "src": "svm_d:vol_d", "dst": "svm_e:vol_e",
                 "dc": "na-dbonly-02", "state": "broken_off", "why": "Link down", "lag": 90000, "sched": "hourly", "site": "SITEB"},
            ],
            "counts": {"all": 1, "broken": 1, "lagging": 0}, "errors": [],
        }
        doc = ops_model.build_ops_model(view, fleet_snap=fleet, nal_shown=nal, now=NOW)
        dsts = {(s["cluster"], s["dst"]): s for s in doc["netapp"]["snapmirror"]}
        self.assertIn(("na-dbonly-02", "svm_e:vol_e"), dsts)
        self.assertEqual(dsts[("na-dbonly-02", "svm_e:vol_e")]["sev"], "crit")
        self.assertIn(("na-sitea-01", "svm_siteb_vi:vol_dr_sql01"), dsts)

    def test_p1_08_db_cluster_version_reads_ontap_field(self):
        _, _, nal = make_rich_fixture()
        nal["parts"]["clusters"] = {
            "rows": [
                {"name": "na-db-01", "ontap": "9.14.1P6", "st": "ok", "site": "SITEA"},
                {"name": "na-db-02", "ontap": "9.14.1P6", "st": "ok", "site": "SITEA"},
                {"name": "na-db-03", "ontap": "9.12.1P4", "st": "ok", "site": "SITEB"},
            ],
        }
        doc = ops_model.build_ops_model({"sources": {}}, nal_shown=nal, now=NOW)
        vers = {v["cluster"]: v for v in doc["netapp"]["versions"]}
        self.assertEqual(set(vers.keys()), {"na-db-01", "na-db-02", "na-db-03"})
        self.assertTrue(vers["na-db-03"]["drift"])
        self.assertEqual(doc["netapp"]["version_drift_count"], 1)

    def test_p1_09_perf_missing_metrics_stay_none(self):
        _, _, nal = make_rich_fixture(include_perf=False)
        nal["parts"]["perf"] = {
            "rows": [
                {"vol": "vol_iops_only", "lun": "", "svm": "svm_a", "cluster": "na-sitea-01",
                 "ds": "ds_1", "lat": None, "iops": 4200, "mbs": None, "st": "ok", "site": "SITEA"},
            ],
            "counts": {"all": 1, "sample": "PT15S"}, "errors": [],
        }
        doc = ops_model.build_ops_model({"sources": {}}, nal_shown=nal, now=NOW)
        row = doc["netapp"]["perf"]["rows"][0]
        self.assertIsNone(row["lat"])
        self.assertIsNone(row["mbs"])
        self.assertEqual(row["iops"], 4200)
        self.assertEqual(row["sev"], "unknown")

    def test_p1_10_zero_free_space_overrides_old_db_forecast_without_history(self):
        view, fleet, nal = make_rich_fixture()
        view["cap_history"] = {}  # No live history samples!
        ds0 = view["sources"]["vc:vc01.sitea.corp.example.mil"]["snap"]["datastores"][0]
        ds0["free"] = 0
        nal["volumes"][0]["days"] = 30.0
        doc = ops_model.build_ops_model(view, fleet_snap=fleet, nal_shown=nal, now=NOW)
        ds = next(d for d in doc["datastores"] if d["name"] == "ds_sitea_prod01")
        self.assertEqual(ds["days"], 0.0)
        self.assertEqual(ds["days_text"], "<1d")
        self.assertEqual(ds["days_sev"], "crit")

    def test_p1_11_netapp_route_works_when_operations_off(self):
        cfg_no_ops = sp.Config(dict(self.env, PORTAL_OPERATIONS="0", PORTAL_NETAPP="1"))
        p2 = sp.Portal(cfg_no_ops, log=sp.Log(""), cache_catalog=False, start_ad=False)
        h2 = sp.make_handler(cfg_no_ops, p2, STATIC, wall=self.wall, nal=self.nal)
        code_n, _, html_n = self._req("GET", "/netapp", cn=VIEWER_CN, handler=h2)
        self.assertEqual(code_n, 200)
        self.assertIn('data-only-tab="netapp"', html_n)
        self.assertIn('data-src="/portal/api/ops?scope=netapp"', html_n)
        code_api, _, body_api = self._req("GET", "/api/ops?scope=netapp", cn=VIEWER_CN, handler=h2)
        self.assertEqual(code_api, 200)
        doc_api = json.loads(body_api)
        self.assertTrue(doc_api["netapp"]["configured"])
        self.assertEqual(doc_api["vcenters"], [])
        # /ops and unscoped /api/ops still 404 when portal_operations: false
        self.assertEqual(self._req("GET", "/ops", cn=VIEWER_CN, handler=h2)[0], 404)
        self.assertEqual(self._req("GET", "/api/ops", cn=VIEWER_CN, handler=h2)[0], 404)

    def test_p1_12_cached_netapp_db_preserves_stale_error(self):
        self.nal.stale = "Report DB connection refused"
        try:
            code, _, body = self._req("GET", "/api/ops", cn=VIEWER_CN)
            self.assertEqual(code, 200)
            doc = json.loads(body)
            db_feed = next(f for f in doc["feeds"] if f["kind"] == "ontap_db")
            self.assertEqual(db_feed["fresh"], "stale")
            self.assertEqual(db_feed["state"], "error")
            self.assertIn("connection refused", db_feed["why"])
            self.assertTrue(doc["netapp"]["db_old"])
        finally:
            self.nal.stale = ""

    def test_p1_13_snapmirror_health_label_not_solely_from_severity(self):
        view, fleet, nal = make_rich_fixture()
        view["sources"]["ontap:na-sitea-01"]["snap"]["snapmirror"] = [
            {"src": "svm_a:v1", "dst": "svm_b:v1_dr", "state": "snapmirrored", "healthy": True, "lag_s": 80 * 3600, "why": ""},
            {"src": "svm_a:v2", "dst": "svm_b:v2_dr", "state": "snapmirrored", "healthy": None, "lag_s": None, "why": ""},
        ]
        doc = ops_model.build_ops_model(view, fleet_snap=fleet, nal_shown=nal, now=NOW)
        by_dst = {s["dst"]: s for s in doc["netapp"]["snapmirror"]}
        self.assertEqual(by_dst["svm_b:v1_dr"]["sev"], "crit")
        self.assertNotIn("BROKEN", by_dst["svm_b:v1_dr"]["health_label"].upper())
        self.assertIn("Lagging", by_dst["svm_b:v1_dr"]["health_label"])
        self.assertEqual(by_dst["svm_b:v2_dr"]["sev"], "unknown")
        self.assertEqual(by_dst["svm_b:v2_dr"]["health_label"], "Not read")

    def test_p1_17_sparkline_real_window_and_p2_alarm_age_ems_alert_site(self):
        view, fleet, nal = make_rich_fixture()
        # 65-minute collector retention window (not 24h)
        view["history"] = {
            ("vc:vc01.sitea.corp.example.mil", "host", "esx01.sitea.corp.example.mil", "cpu"): [
                (NOW - 3900 + i * 300, 70 + i) for i in range(14)
            ],
        }
        doc = ops_model.build_ops_model(view, fleet_snap=fleet, nal_shown=nal, now=NOW)
        esx01 = next(h for vc in doc["vcenters"] for c in vc["clusters"] for h in c["hosts"] if h["short"] == "esx01")
        self.assertEqual(esx01["cpu_window"], "last 65 min")
        # P2 #24: Triggered host alarm age must NOT be the 18s collector poll age
        al = next(a for a in doc["vmware"]["host_alarms"] if a["short"] == "esx01")
        self.assertEqual(al["age"], "Active")
        # P2 #29: Every P1/P2 alert has a site field
        self.assertTrue(all("site" in a for a in doc["alerts"]["p1"] + doc["alerts"]["p2"]))
        # P2 #21: EMS events included in NetApp payload
        self.assertTrue(doc["netapp"]["ems"]["available"])
        self.assertEqual(len(doc["netapp"]["ems"]["rows"]), 1)
        self.assertEqual(doc["netapp"]["ems"]["rows"][0]["ev"], "disk.fail.reported")

    def test_p1_19_20_retired_wall_harnesses_updated(self):
        with open(os.path.join(HERE, "render_field_148.py"), encoding="utf-8") as fh:
            rf_src = fh.read()
        with open(os.path.join(HERE, "site_portal", "run_portal_test.sh"), encoding="utf-8") as fh:
            sh_src = fh.read()
        with open(os.path.join(STATIC, "site-map.js"), encoding="utf-8") as fh:
            sm_src = fh.read()
        self.assertNotIn("/portal/api/wall/fleet", rf_src)
        self.assertIn("/portal/api/ops", rf_src)
        self.assertIn("vi-netapp.js", sh_src)
        self.assertNotIn('id=\\"wall\\"', sh_src)
        # P2 #22: site-map.js does not fall back to /portal/ad when data-ad-url=""
        self.assertNotIn('getAttribute("data-ad-url") || "/portal/ad"', sm_src)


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
        env["PORTAL_WALL_OPTS"] = json.dumps({"site_pattern": "(?i)(SITE[ABC])"})
        env["PORTAL_OPS_GROUPS"] = json.dumps({"Local stores": ["local"]})
        cfg = sp.Config(env)
        portal = sp.Portal(cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
        grant_pages(cfg, ["ops"], [VIEWER_CN])
        now = time.time()
        view, fleet, nal_shown = make_rich_fixture(now=now, include_perf=True)
        snap = view["sources"]["vc:vc01.sitea.corp.example.mil"]["snap"]
        for host, days in zip(snap["hosts"], (76, 25, 4, -3, 7)):
            host["cert_not_after"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + (days + 0.5) * 86400))
        snap["datastores"].append(dict(snap["datastores"][2], name="ds_local_unread", accessible=False, capacity=None, free=None))
        snap["datastores"][0]["ref"] = "datastore-1"
        for i, vm in enumerate(snap["vms"]):
            vm["id"] = "vm-%d" % i
            if vm["name"] == "sitea-sql01":
                vm["committed_by_ds"] = {"datastore-1": 80 * GB}
        ds = snap["datastores"][0]
        ds["vm_ids"] = [vm["id"] for vm in snap["vms"] if vm["name"] in ds["vm_names"]] + ["vm-101", "vm-102"]
        nal_shown["parts"]["ems"]["errors"] = ["read failed"]
        view["sources"]["ontap:na-sitea-01"]["snap"]["volumes"][0]["used"] = 10 * TB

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
        self.assertIn("Not read", cdp.js("document.querySelector('.vn-aw-legend').innerText"))
        self.assertTrue(cdp.js("""parseInt(document.querySelector('[data-tile-id="t-p1"] .vn-tile-big').textContent)
            === parseInt(document.querySelector('[data-fold="aw:P1"] .vn-chip').textContent)"""))
        self.assertEqual(cdp.js("document.querySelectorAll('#vi-netapp .vn-host-card svg').length > 0"), True)

        from test_portal_145 import open_share
        alert = ".vn-aw-row:has(.share-teams)"
        open_share(self, cdp, alert + " .share-teams", cdp.js("document.querySelector(%s).firstChild.textContent" %
                                                              json.dumps(alert + " h3")))

        # What breaks (P1/P2 > center > service): no side scroll at 1280 and 800, light and dark.
        cdp.js("document.querySelector('[data-tab=whatbreaks]').click()")
        cdp.js("document.querySelector('[data-act=wbs-all][data-open=true]').click()")
        self.assertTrue(cdp.js("""Array.from(document.querySelectorAll('.vn-part')).some(part =>
            part.querySelector('.vn-reason.crit')?.textContent.includes('Snapshot overflow') &&
            !!part.querySelector('.vn-meter-fill.ok'))"""))
        self.assertIn("sitea-dc01", cdp.js("document.querySelector('.vn-impact-names').innerText"))
        for width in (1280, 800):
            cdp.set_viewport(width, 900)
            for theme in ("light", "dark"):
                cdp.js("document.documentElement.dataset.theme=" + json.dumps(theme))
                bad = cdp.js("Array.from(document.querySelectorAll('#vi-netapp table, #vi-netapp td, .vn-panel, html')).filter(n=>n.clientWidth && n.scrollWidth>n.clientWidth+1).map(n=>n.tagName+'.'+n.className+' '+n.scrollWidth+'/'+n.clientWidth).join(' | ')")
                self.assertFalse(bad, "what breaks %d %s: %s" % (width, theme, bad))
                if os.environ.get("VI_NETAPP_SHOTS"):
                    time.sleep(1)   # theme transitions settle before the picture
                    cdp.screenshot(os.path.join(os.environ["VI_NETAPP_SHOTS"], "whatbreaks-%d-%s.png" % (width, theme)))
        cdp.set_viewport(1280, 900)
        cdp.js("document.querySelector('[data-tab=overview]').click()")

        # Aggregate drawer has three entry points, restores focus, and patches expanded details in place.
        for tab, selector in (("overview", ".vn-tile[data-hot-aggr]"), ("netapp", ".vn-aggr-row"),
                              ("vmware", "[data-vn-key='vi:dsf'] button[data-aggr]")):
            cdp.js("document.querySelector('[data-tab=%s]').click()" % tab)
            cdp.js("document.querySelector(%s).click()" % json.dumps(selector))
            self.assertTrue(cdp.wait_js("location.hash.startsWith('#aggr=') && document.querySelector('dialog[open] [data-close-aggr]') === document.activeElement"))
            self.assertIn("Storage dependencies", cdp.js("document.querySelector('dialog[open]').innerText"))
            if tab == "vmware":
                self.assertIn("sitea-sql01", cdp.js("document.querySelector('dialog .vn-store tbody tr').innerText"))
                self.assertIn("80 GiB", cdp.js("document.querySelector('dialog .vn-store tbody tr').innerText"))
                cdp.js("Object.defineProperty(navigator, 'clipboard', {configurable:true, value:{writeText:async t=>window.copied=t}});"
                       "document.querySelector('[data-copy-aggr]').click()")
                copied = cdp.js("window.copied")
                for vid in ("vm-101", "vm-102"):
                    self.assertIn("VM " + vid + " · not read in detail", copied)
                self.assertIn("7 VMs, 2 not read in detail", copied)
                cdp.js("window.moreVMs=document.querySelector('dialog .vn-more'); moreVMs.open=true")
                cdp.js("document.getElementById('vn-now-btn').click()")
                self.assertTrue(cdp.wait_js("document.querySelector('.vn-toast')?.textContent.includes('Refreshed VI')"))
                self.assertTrue(cdp.js("moreVMs.isConnected && moreVMs.open && document.querySelector('dialog').open"))
                cdp.call("Page.reload", ignoreCache=True)
                self.assertTrue(cdp.wait_js("!!document.querySelector('dialog[open] .vn-dependency')"))
                for width in (1280, 800):
                    cdp.set_viewport(width, 900)
                    for theme in ("light", "dark"):
                        cdp.js("document.documentElement.dataset.theme=" + json.dumps(theme))
                        bad = cdp.js("Array.from(document.querySelectorAll('#vi-netapp table, #vi-netapp td, .vn-panel, dialog, html')).filter(n=>n.clientWidth && n.scrollWidth>n.clientWidth+1).map(n=>n.tagName+'.'+n.className+' '+n.scrollWidth+'/'+n.clientWidth+' '+(n.textContent||'').slice(0,80)).join(' | ')")
                        self.assertFalse(bad, "%d %s: %s" % (width, theme, bad))
                        self.assertAlmostEqual(cdp.js("document.querySelector('dialog[open]').getBoundingClientRect().width"),
                                               420 if width == 1280 else 800, delta=1)
                        aggr = cdp.js("document.querySelector('#vn-aggr-title').textContent")
                        open_share(self, cdp, ".vn-aggr-body > .share-teams", aggr)
                        affected = open_share(self, cdp, ".vn-aggr-body .vn-row .share-teams", "Affected list · " + aggr.split(":")[-1])
                        self.assertIn("sitea-sql01", affected)
                        shots = os.environ.get("VI_NETAPP_SHOTS")
                        if shots:
                            os.makedirs(shots, exist_ok=True)
                            cdp.screenshot(os.path.join(shots, "aggregate-%d-%s.png" % (width, theme)))
                        cdp.js("document.querySelector('[data-close-aggr]').click()")
                        self.assertTrue(cdp.js("Array.from(document.querySelectorAll('#vn-body table, #vn-body td, .vn-panel, html')).every(n=>!n.clientWidth || n.scrollWidth<=n.clientWidth+1)"))
                        if shots:
                            cdp.screenshot(os.path.join(shots, "vmware-%d-%s.png" % (width, theme)))
                        cdp.js("document.querySelector(%s).click()" % json.dumps(selector))
                cdp.set_viewport(1280, 900)
            cdp.call("Input.dispatchKeyEvent", type="keyDown", key="Escape", code="Escape", windowsVirtualKeyCode=27)
            cdp.call("Input.dispatchKeyEvent", type="keyUp", key="Escape", code="Escape", windowsVirtualKeyCode=27)
            self.assertTrue(cdp.wait_js("!document.querySelector('dialog[open]') && location.hash === '#%s'" % tab))
            if tab != "vmware":
                self.assertTrue(cdp.js("document.activeElement.matches('button[data-aggr]')"))

        # 2. Switch to VMware tab via click, check hash & remembered tab + panels
        cdp.js("document.querySelector('button[data-tab=\"vmware\"]').click()")
        self.assertTrue(cdp.wait_js("location.hash === '#vmware' && document.getElementById('vi-netapp').innerText.includes('Most hosts: ') && !document.getElementById('vi-netapp').innerText.includes('ESXi Build Drift')", timeout=10))
        certs = cdp.js("""Array.from(document.querySelectorAll('tr[data-vn-key^="hrow:"]'), row => {
          const chip = row.cells[5].querySelector('.vn-chip');
          return [row.querySelector('strong').textContent.split('.')[0], chip.textContent, chip.className, chip.title];
        })""")
        cells = {name: (label, cls, title) for name, label, cls, title in certs}
        for name, label, state in (("esx01", "76d", "ok"), ("esx02", "25d", "warn"), ("esx03", "Not read", "unknown"),
                                   ("esx04", "Expired", "crit"), ("esx05", "7d", "crit")):
            self.assertEqual(cells[name][:2], (label, "vn-chip " + state))
        self.assertEqual(cells["esx04"][2], "Expired 3d ago")
        # Multiple centers start grouped by center; this part checks the word rules and page groups
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-act=grp-mode][data-v=center][aria-pressed=true]')"))
        cdp.js("document.querySelector('[data-act=grp-mode][data-v=all]').click()")
        group = "[data-vn-key='vi:dsf'] [aria-label='Local stores group']"
        toggle = "document.querySelector(%s).click()" % json.dumps(group + " [data-act=grp-toggle]")
        self.assertTrue(cdp.wait_js("!!document.querySelector(%s)" % json.dumps(group)))
        cdp.js(toggle)
        cdp.js(toggle)
        self.assertIn("ds_sitea_local", cdp.js("document.querySelector(%s).innerText" % json.dumps(group)))
        row = "document.querySelector(%s)" % json.dumps(group + " tr[data-vn-key$=ds_local_unread]")
        self.assertEqual(cdp.js(row + ".querySelector('.crit').textContent"), "Inaccessible")
        self.assertIn("Unknown", cdp.js(row + ".innerText"))
        vm_txt = cdp.js("document.getElementById('vi-netapp').innerText")
        self.assertIn("SITEA-CL01", vm_txt)
        self.assertIn("HA: Disabled", vm_txt)
        self.assertIn("sitea-legacy-db01", vm_txt)
        cdp.js("document.querySelector('[data-act=toggle-host]').click()")
        self.assertIn("vol_prod_sql01", cdp.js("document.querySelector('#vn-body').innerText"))

        for kind in ("hrow", "dsrow"):
            row = "tr[data-vn-key^='" + kind + ":']"
            name = cdp.js("document.querySelector(%s).textContent" % json.dumps(row + " strong.vn-mono"))
            open_share(self, cdp, row + " .share-teams", name)

        # A1: Plain expand link on VMware tab (no prefill, no Expand... button)
        self.assertIn("Expand: run NetApp - expand volume", vm_txt)
        self.assertFalse(cdp.js("!!document.querySelector('a[data-expand-ds]')"))
        self.assertFalse(cdp.js("(document.querySelector('a[data-expand-link]').getAttribute('href') || '').includes('?')"))

        # 3. Reload without hash -> remembered #vmware tab stays selected!
        cdp.go(base + "/portal/ops?freeze=1")
        self.assertTrue(cdp.wait_js("document.querySelector('button[data-tab=\"vmware\"]').getAttribute('aria-selected') === 'true'", timeout=15))

        # 4. NetApp tab via hash -> aggrs, snap overflow, SnapMirror, HA, disks, ONTAP drift, top-10 perf, plain expand link
        cdp.go(base + "/portal/ops?freeze=1#netapp")
        self.assertTrue(cdp.wait_js("document.getElementById('vi-netapp').innerText.includes('Top-10 Volume Latency')", timeout=15))
        na_txt = cdp.js("document.getElementById('vi-netapp').innerText")
        self.assertIn("aggr1_ssd_a01", na_txt)
        self.assertIn("Overflow", na_txt)
        self.assertIn("9.13.1P9", na_txt)
        self.assertIn("DRIFT", na_txt)
        self.assertIn("Expand: run NetApp - expand volume", na_txt)
        self.assertFalse(cdp.js("!!document.querySelector('a[data-expand-vol]')"))
        self.assertFalse(cdp.js("(document.querySelector('a[data-expand-link]').getAttribute('href') || '').includes('?')"))

        # 5. What breaks tab -> 4 columns & interactive click
        cdp.go(base + "/portal/ops?freeze=1#whatbreaks")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.vn-wb-col').length === 4", timeout=15))
        wb_txt = cdp.js("document.getElementById('vi-netapp').innerText")
        self.assertIn("aggr1_ssd_a01", wb_txt)
        self.assertIn("ds_sitea_prod01", wb_txt)
        self.assertIn("AD IMPACT", wb_txt)

        # 6. Global search, Pin, Feedback POST, Share to Teams, TV mode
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
        open_share(self, cdp, ".vn-title-grp .share-teams", "Overview")
        cdp.js("Array.from(document.querySelectorAll('button')).find(b => b.textContent.includes('TV Mode')).click()")
        self.assertTrue(cdp.js("document.documentElement.classList.contains('vn-tv-mode')"))
        cdp.js("Array.from(document.querySelectorAll('button')).find(b => b.textContent.includes('Exit TV')).click()")
        self.assertFalse(cdp.js("document.documentElement.classList.contains('vn-tv-mode')"))

        # A8: EMS events panel keeps worst KNOWN critical severity AND shows "1 cluster not read" separately
        cdp.js("document.querySelector('#vn-global-q').value=''; document.querySelector('#vn-global-q').dispatchEvent(new Event('input'));")
        cdp.js("document.querySelector('button[data-tab=\"netapp\"]').click()")
        self.assertTrue(cdp.wait_js("!!document.getElementById('vn-ems-panel')", timeout=5))
        ems_txt = cdp.js("document.getElementById('vn-ems-panel').innerText")
        self.assertIn("disk.fail.reported", ems_txt)
        self.assertIn("1 cluster not read", ems_txt)
        self.assertEqual(cdp.js("document.querySelector('#vn-ems-panel [data-ems-sev]').getAttribute('data-ems-sev')"), "crit")
        self.assertIn("lun_app02", cdp.js("document.getElementById('vn-body').innerText"))

        # P2 #28: Pin Tab per tab (pin VMware, visit NetApp -> NetApp NOT pinned, reload restores VMware)
        cdp.js("document.querySelector('button[data-tab=\"vmware\"]').click()")
        self.assertTrue(cdp.wait_js("document.querySelector('button[data-tab=\"vmware\"]').getAttribute('aria-selected')==='true'", timeout=5))
        cdp.js("Array.from(document.querySelectorAll('button')).find(b => b.textContent.includes('Pin Tab')).click()")
        self.assertTrue(cdp.wait_js("Array.from(document.querySelectorAll('button')).some(b => b.textContent.includes('Tab Pinned'))", timeout=5))
        cdp.js("document.querySelector('button[data-tab=\"netapp\"]').click()")
        self.assertTrue(cdp.wait_js("Array.from(document.querySelectorAll('button')).some(b => b.textContent.includes('Pin Tab'))", timeout=5))
        cdp.call("Page.reload", ignoreCache=True)
        self.assertTrue(cdp.wait_js("document.querySelector('button[data-tab=\"vmware\"]').getAttribute('aria-selected')==='true'", timeout=15))

        cdp.go(base + "/portal/ops?freeze=1&site=ALL#netapp")
        self.assertTrue(cdp.wait_js("document.querySelector('button[data-tab=\"netapp\"]').getAttribute('aria-selected')==='true'"))
        # P2 #23: Long unbroken search term causes zero horizontal scroll at 800px
        cdp.set_viewport(800, 700)
        cdp.js("(function(){var inp=document.getElementById('vn-global-q'); inp.value='A'.repeat(160); inp.dispatchEvent(new Event('input'));})()")
        self.assertTrue(cdp.wait_js("!document.getElementById('vn-search-banner').classList.contains('vn-hidden')", timeout=5))
        self.assertLessEqual(cdp.js("document.documentElement.scrollWidth"), 801)
        cdp.js("(function(){var inp=document.getElementById('vn-global-q'); inp.value=''; inp.dispatchEvent(new Event('input'));})()")
        cdp.set_viewport(1280, 900)

        # P2 #26: What breaks filters by site selection
        cdp.js("document.querySelector('button[data-tab=\"whatbreaks\"]').click()")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.vn-wb-col').length === 4", timeout=10))
        cdp.js("document.querySelector('#vn-site-filter button[data-site=\"SITEB\"]').click()")
        self.assertTrue(cdp.wait_js("!document.getElementById('vn-body').innerText.includes('ds_sitea_prod01')", timeout=5))
        self.assertIn("ds_siteb_arch01", cdp.js("document.getElementById('vn-body').innerText"))

    def test_p1_14_15_16_18_and_inspect_chrome_regressions(self):
        """Focused Chrome tests for P1 #14 (cluster-qualified aggr), P1 #15 (deduped VM counts),
        P1 #16 (refresh failure banner & stale badges), P1 #18 (two vCenters with datastore 'prod'),
        and P2 #30 (Inspect selects second datastore)."""
        browser = rf.find_browser()
        if not browser:
            self.skipTest("no headless Chrome found")
        tmp = tempfile.mkdtemp(prefix="vinetapp-p1-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(shutil.rmtree, tmp, True)
        act_path = os.path.join(tmp, "actions.json")
        with open(act_path, "w", encoding="utf-8") as fh:
            json.dump({"actions": {}}, fh)
        env = {
            "PORTAL_DATA": tmp, "PORTAL_REPORTS": tmp, "PORTAL_ACTIONS": act_path,
            "PORTAL_AAP_URL": "http://127.0.0.1:9", "PORTAL_AAP_TOKEN": "tok",
            "PORTAL_PATH": "/portal/", "PORTAL_WALL": "1", "PORTAL_OPERATIONS": "1",
            "PORTAL_NETAPP": "1", "PORTAL_AD": "1", "PORTAL_SITE_MAP": "1",
            "PORTAL_ADMINS": json.dumps([ADMIN_CN]), "PORTAL_READERS": json.dumps([ADMIN_CN, VIEWER_CN]),
        }
        cfg = sp.Config(env)
        portal = sp.Portal(cfg, log=sp.Log(""), cache_catalog=False, start_ad=False)
        now = time.time()
        grant_pages(cfg, ["ops"], [VIEWER_CN])
        # Two vCenters both with datastore named "prod", two ONTAP clusters both with "aggr1",
        # one P1 VM spanning two datastores on clA/aggr1, and two inaccessible datastores for Inspect.
        vc1 = {
            "site": "SITEA",
            "clusters": [{"name": "CL-A", "ha": True, "hosts": ["esx-a1.corp.example.mil"]}],
            "hosts": [{"name": "esx-a1.corp.example.mil", "cluster": "CL-A", "state": "connected", "maint": False,
                       "version": "ESXi 8.0.2", "cpu_pct": 40.0, "mem_pct": 50.0, "vms": ["vm-shared-p1"],
                       "datastores": ["prod", "ds_a2"]}],
            "datastores": [
                {"name": "prod", "type": "NFS41", "capacity": 10 * TB, "free": 1 * TB, "accessible": False,
                 "nas_hosts": ["192.0.2.10"], "nas_path": "/vol_a1", "hosts": ["esx-a1.corp.example.mil"],
                 "vms": 1, "vm_names": ["vm-shared-p1"]},
                {"name": "ds_a2", "type": "NFS41", "capacity": 10 * TB, "free": 1 * TB, "accessible": False,
                 "nas_hosts": ["192.0.2.10"], "nas_path": "/vol_a2", "hosts": ["esx-a1.corp.example.mil"],
                 "vms": 1, "vm_names": ["vm-shared-p1"]},
            ],
            "vms": [{"name": "vm-shared-p1", "host": "esx-a1.corp.example.mil", "power": "poweredOn", "conn": "connected",
                     "pri": "P1", "svc": "CoreDB", "das_protected": True}],
        }
        vc2 = {
            "site": "SITEB",
            "clusters": [{"name": "CL-B", "ha": True, "hosts": ["esx-b1.corp.example.mil"]}],
            "hosts": [{"name": "esx-b1.corp.example.mil", "cluster": "CL-B", "state": "connected", "maint": False,
                       "version": "ESXi 8.0.2", "cpu_pct": 30.0, "mem_pct": 40.0, "vms": ["vm-only-b"],
                       "datastores": ["prod"]}],
            "datastores": [
                {"name": "prod", "type": "NFS41", "capacity": 8 * TB, "free": 4 * TB, "accessible": True,
                 "nas_hosts": ["198.51.100.10"], "nas_path": "/vol_b1", "hosts": ["esx-b1.corp.example.mil"],
                 "vms": 1, "vm_names": ["vm-only-b"]},
            ],
            "vms": [{"name": "vm-only-b", "host": "esx-b1.corp.example.mil", "power": "poweredOn", "conn": "connected",
                     "pri": "P2", "svc": "WebB", "das_protected": True}],
        }
        # Same name, distinct moids. Only vm-1 spans both datastores.
        vc1["vms"][0]["id"] = "vm-1"
        vc1["vms"].append(dict(vc1["vms"][0], id="vm-2"))
        vc1["datastores"][0].update(vm_ids=["vm-1", "vm-2"], vms=2)
        vc1["datastores"][1].update(vm_ids=["vm-1"], vms=1)
        for n in (3, 5):
            vc1["datastores"].append(dict(vc1["datastores"][0], name="count-%d" % n, vm_ids=[], vm_names=[], vms=n))
        cl_a = {
            "cluster": "na-cla", "version": "9.14.1P6",
            "nodes": [{"name": "na-cla-01", "state": "up", "takeover": True}],
            "aggrs": [{"name": "aggr1", "node": "na-cla-01", "size": 40 * TB, "used": 20 * TB, "is_root": False}],
            "volumes": [
                {"name": "vol_a1", "svm": "svm_a", "aggr": "aggr1", "state": "online", "junction": "/vol_a1", "size": 10 * TB, "used": 9 * TB},
                {"name": "vol_a2", "svm": "svm_a", "aggr": "aggr1", "state": "online", "junction": "/vol_a2", "size": 10 * TB, "used": 9 * TB},
            ],
            "luns": [], "interfaces": [{"svm": "svm_a", "ip": "192.0.2.10"}], "snapmirror": [],
        }
        cl_b = {
            "cluster": "na-clb", "version": "9.14.1P6",
            "nodes": [{"name": "na-clb-01", "state": "up", "takeover": True}],
            "aggrs": [{"name": "aggr1", "node": "na-clb-01", "size": 40 * TB, "used": 10 * TB, "is_root": False}],
            "volumes": [
                {"name": "vol_b1", "svm": "svm_b", "aggr": "aggr1", "state": "online", "junction": "/vol_b1", "size": 8 * TB, "used": 4 * TB},
            ],
            "luns": [], "interfaces": [{"svm": "svm_b", "ip": "198.51.100.10"}], "snapmirror": [],
        }
        view = {
            "sources": {
                "vc:vc-a.corp.example.mil": {"kind": "vcenter", "name": "vc-a.corp.example.mil", "state": "ok", "at": now - 10, "snap": vc1},
                "vc:vc-b.corp.example.mil": {"kind": "vcenter", "name": "vc-b.corp.example.mil", "state": "ok", "at": now - 10, "snap": vc2},
                "ontap:na-cla": {"kind": "ontap", "name": "na-cla", "state": "ok", "at": now - 10, "snap": cl_a},
                "ontap:na-clb": {"kind": "ontap", "name": "na-clb", "state": "ok", "at": now - 10, "snap": cl_b},
            },
            "history": {}, "cap_history": {},
        }
        fail_api = [False]
        wall = sp.WallLive(cfg, portal.log, collector=type("_C", (), {"view": lambda s: view})())
        h_cls = sp.make_handler(cfg, portal, STATIC, wall=wall)
        srv = sp.PortalServer(("127.0.0.1", 0), h_cls)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        inner = "http://127.0.0.1:%d" % srv.server_address[1]

        class Front(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                if fail_api[0] and self.path.startswith("/portal/api/ops"):
                    raw = b'{"error":"simulated outage"}'
                    self.send_response(503)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                path = self.path[len("/portal"):] if self.path.startswith("/portal/") else self.path
                hdrs = {"X-SSL-Client-Verify": "SUCCESS", "X-SSL-Client-S-DN": "CN=" + ADMIN_CN, "Host": self.headers.get("Host") or "127.0.0.1"}
                req = urllib.request.Request(inner + path, headers=hdrs)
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

        front = ThreadingHTTPServer(("127.0.0.1", 0), Front)
        threading.Thread(target=front.serve_forever, daemon=True).start()
        self.addCleanup(front.server_close)
        self.addCleanup(front.shutdown)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        base = "http://127.0.0.1:%d" % front.server_address[1]

        cdp = rf.CdpClient(browser, width=1280, height=900)
        self.addCleanup(cdp.close)

        # P1 #18: VMware hierarchy shows distinct ONTAP backings for same-named 'prod' datastore across two vCenters
        cdp.go(base + "/portal/ops?freeze=1#vmware")
        self.assertTrue(cdp.wait_js("document.getElementById('vi-netapp').innerText.includes('esx-a1')", timeout=15))
        # Expand all hosts
        cdp.js("Array.from(document.querySelectorAll('button')).find(b => b.textContent.includes('Expand / Collapse All')).click()")
        cdp.js("if(!document.getElementById('vi-netapp').innerText.includes('vol_b1')){Array.from(document.querySelectorAll('button')).find(b => b.textContent.includes('Expand / Collapse All')).click();}")
        self.assertTrue(cdp.wait_js("document.getElementById('vi-netapp').innerText.includes('vol_a1') && document.getElementById('vi-netapp').innerText.includes('vol_b1')", timeout=5))

        # The cluster-qualified chain includes two identified P1s and overlapping count-only memberships.
        cdp.go(base + "/portal/ops?freeze=1#whatbreaks")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.vn-wb-col').length === 4", timeout=10))
        cdp.js("Array.from(document.querySelectorAll('.vn-wb-col')[0].querySelectorAll('button.vn-wb-node')).find(b => b.innerText.includes('na-cla')).click()")
        self.assertTrue(cdp.wait_js("document.querySelector('#vn-body .vn-wb-summary').innerText.includes('at least 5 VMs (at least 2 P1)')", timeout=5))
        wb_txt = cdp.js("document.querySelector('#vn-body .vn-wb-summary').innerText")
        self.assertNotIn("WebB", wb_txt)

        # P2 #30: the second inaccessible datastore's (ds_a2) alert row jumps to ds_a2 in What breaks (read-only list, no drawer)
        cdp.go(base + "/portal/ops?freeze=1#overview")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.vn-aw-row[data-alert-key]').length >= 2", timeout=10))
        cdp.js("var q=document.getElementById('vn-global-q'); q.value='INACCESSIBLE'; q.dispatchEvent(new Event('input'))")
        cdp.js("Array.from(document.querySelectorAll('.vn-aw-row[data-alert-key]')).find(c => c.innerText.includes('ds_a2')).querySelector('[data-act=\"alert-jump\"]').click()")
        self.assertTrue(cdp.wait_js("location.hash === '#whatbreaks' && document.querySelector('#vn-body .vn-wb-summary').innerText.includes('ds_a2')", timeout=5))

        # P1 #16: Refresh error after initial load shows alert banner and marks all feed badges stale (zero green badges)
        cdp.js("document.querySelector('button[data-tab=\"overview\"]').click()")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('#vi-netapp .vn-tile').length === 6", timeout=5))
        fail_api[0] = True
        cdp.js("document.getElementById('vn-now-btn').click()")
        self.assertTrue(cdp.wait_js("!!document.getElementById('vn-refresh-err')", timeout=5))
        self.assertEqual(cdp.js("document.querySelectorAll('#vn-feeds .vn-age.ok').length"), 0)
        self.assertGreater(cdp.js("document.querySelectorAll('#vn-feeds .vn-age.stale').length"), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
