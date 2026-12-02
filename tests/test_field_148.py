#!/usr/bin/env python3
"""Acceptance gates for real portal views rendered against the field-shaped 1.148 fixture.

Runs tests/render_field_148.py headless and fails on:
  1. Horizontal scroll at 1280x800 or 800x600
  2. Any JS console error or uncaught exception
  3. Any ESXi host or vCenter appliance drawn/classified as a VM
  4. Any view rendering zero rows/tiles when the fixture has data for it

Usage:
    TMPDIR=$HOME/.cache/sa-test-tmp PATH=$HOME/.cache/sa-venv222/bin:$PATH \\
        python3 tests/test_field_148.py
"""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FILES = os.path.join(ROOT, "roles", "site_portal_stack", "files")
UTILS = os.path.join(ROOT, "plugins", "module_utils")
for _p in (HERE, FILES, UTILS):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import render_field_148 as harness  # noqa: E402
import wall_fleet  # noqa: E402
import wall_model  # noqa: E402


class ServiceSiteRuleTests(unittest.TestCase):
    """Unit tests for 1.148.0 service-name, site-order, VM/infra, and stale/down precedence rules."""

    def test_new_names_resolve_service_type_and_site(self):
        r1 = wall_model.resolve_node_service_site("ntxa01ansbcmv01.example.test")
        self.assertEqual(r1["site"], "xa01")
        self.assertEqual(r1["service_part"], "ansb")
        self.assertEqual(r1["type_part"], "cmv")
        self.assertEqual(r1["services"][0]["name"], "Ansible")
        self.assertEqual(r1["services"][0]["source_kind"], "name")

        r2 = wall_model.resolve_node_service_site("npxb02dbsedbv01")
        self.assertEqual(r2["site"], "xb02")
        self.assertEqual(r2["service_part"], "dbse")
        self.assertEqual(r2["type_part"], "dbv")
        self.assertEqual(r2["services"][0]["name"], "Database")

    def test_longest_key_match_and_unassigned(self):
        custom = {"ac": {"name": "AC Short", "pri": 3}, "acas": {"name": "ACAS", "pri": 1}}
        r_hit = wall_model.resolve_node_service_site("ntxa01acascmv01", service_names=custom)
        self.assertEqual(r_hit["services"][0]["name"], "ACAS")
        self.assertEqual(r_hit["services"][0]["pri"], 1)

        r_miss = wall_model.resolve_node_service_site("ntxa01foobcmv01")
        self.assertEqual(r_miss["services"][0]["name"], "Unassigned (foob)")
        self.assertEqual(r_miss["services"][0]["source_kind"], "unassigned")

    def test_old_a_name_uses_sw_group_with_tag(self):
        r = wall_model.resolve_node_service_site("naxa01cmv07", groups=("svc_Directory", "loc_Ignore"))
        self.assertEqual(r["site"], "xa01")
        self.assertEqual(r["naming"], "old")
        self.assertEqual(r["services"][0]["name"], "Directory")
        self.assertEqual(r["services"][0]["source_kind"], "sw_group")
        self.assertEqual(r["services"][0]["source_tag"], "from SolarWinds group")

    def test_shipped_default_service_names_exact_and_unknown_unassigned(self):
        expected = {
            "adir": {"name": "Active Directory", "pri": 1},
            "dbse": {"name": "Database", "pri": 1},
            "dbv":  {"name": "Database", "pri": 1},
            "vmp":  {"name": "Virtual Infrastructure", "pri": 1},
            "vcv":  {"name": "Virtual Infrastructure", "pri": 1},
            "dsc":  {"name": "NetApp", "pri": 1},
            "acas": {"name": "ACAS", "pri": 2},
            "iav":  {"name": "ACAS", "pri": 2},
            "nmv":  {"name": "Network Management", "pri": 2},
            "ansb": {"name": "Ansible", "pri": 2},
            "crfs": {"name": "CRFS", "pri": 3},
        }
        self.assertEqual(wall_model.DEFAULT_SERVICE_NAMES, expected)
        self.assertEqual(wall_model.opts_of({})["service_names"], expected)

        defaults_yml = os.path.join(ROOT, "roles", "site_portal_stack", "defaults", "main.yml")
        try:
            import yaml
            with open(defaults_yml, "r", encoding="utf-8") as fh:
                role_defaults = yaml.safe_load(fh)
            self.assertEqual(role_defaults.get("portal_wall_service_names"), expected)
            self.assertEqual(role_defaults.get("portal_wall_service_hosts"), {})
        except ImportError:
            pass

        for host, exp_name, exp_pri in (
            ("ntxa01iavcmv01", "ACAS", 2),
            ("ntxa01nmvcmv01", "Network Management", 2),
            ("ntxa01vmp01", "Virtual Infrastructure", 1),
            ("ntxa01vmpesx01", "Virtual Infrastructure", 1),
            ("ntxa01vcv01", "Virtual Infrastructure", 1),
            ("ntxa01vcvapp01", "Virtual Infrastructure", 1),
            ("ntxa01dsc01", "NetApp", 1),
            ("ntxa01crfs01", "CRFS", 3),
            ("ntxa01crfscmv01", "CRFS", 3),
        ):
            r = wall_model.resolve_node_service_site(host)
            self.assertEqual(r["services"][0]["name"], exp_name, (host, r))
            self.assertEqual(r["services"][0]["pri"], exp_pri, (host, r))
            self.assertNotEqual(r["services"][0]["name"], "VI")

        r_unknown = wall_model.resolve_node_service_site("ntxa01sqlxcmv01")
        self.assertEqual(r_unknown["services"][0]["name"], "Unassigned (sqlx)")
        self.assertEqual(r_unknown["services"][0]["source_kind"], "unassigned")

        for removed in ("dc", "sql", "web", "app", "fs", "bkp", "mail", "log", "prt", "av", "wsus", "sccm", "ca"):
            self.assertNotIn(removed, wall_model.DEFAULT_SERVICE_NAMES)

    def test_svc_groups_fold_by_longest_prefix_and_strip_underscores(self):
        r_def = wall_model.resolve_node_service_site("naxa01db01", groups=("svc_Enterprise_Database",))
        self.assertEqual(r_def["services"][0]["name"], "Database", r_def["services"])
        custom = {
            "sql": {"name": "Database", "pri": 1},
            "fs":  {"name": "File Shares", "pri": 2},
            "app": {"name": "App Tier", "pri": 2},
        }
        for g in ("svc_SQL_Transactional", "svc_SQL_Reporting"):
            r = wall_model.resolve_node_service_site("naxa01db01", groups=(g,), service_names=custom)
            self.assertEqual(r["services"][0]["name"], "Database", (g, r["services"]))
        for g in ("svc_File_Shares_Core", "svc_File_Shares_Regional"):
            r = wall_model.resolve_node_service_site("naxa01fs01", groups=(g,), service_names=custom)
            self.assertEqual(r["services"][0]["name"], "File Shares", (g, r["services"]))
        for g in ("svc_App_Tier_Alpha", "svc_App_Tier_Gamma"):
            r = wall_model.resolve_node_service_site("naxa01ap01", groups=(g,), service_names=custom)
            self.assertEqual(r["services"][0]["name"], "App Tier", (g, r["services"]))
        r_ca = wall_model.resolve_node_service_site("naxa01ap02", groups=("svc_Cache_Cluster",))
        self.assertEqual(r_ca["services"][0]["name"], "Cache Cluster")
        self.assertNotIn("_", r_ca["services"][0]["name"])
        r_log = wall_model.resolve_node_service_site("naxa01ap03", groups=("svc_Logistics_ERP",))
        self.assertEqual(r_log["services"][0]["name"], "Logistics ERP")

    def test_order_sites_prefixes_then_az(self):
        got = wall_model.order_sites(
            ["xd02", "xa01", "xb02", "xc01", "zz01", "aa01"],
            ["xa01", "xb02", "xc", "xd"],
        )
        self.assertEqual(got, ["xa01", "xb02", "xc01", "xd02", "aa01", "zz01"])

    def test_esxi_vcenter_photon_never_vms_and_down_stale_rules(self):
        import datetime as _dt
        now = 1_800_000_000
        at_curr = now - 10
        at_stale = now - 7200
        sync_curr = _dt.datetime.fromtimestamp(at_curr, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        sync_old = _dt.datetime.fromtimestamp(at_stale, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        snap = {
            "state": "ok",
            "at": at_curr,
            "groups_at": at_curr,
            "nodes": [
                {"NodeID": 1, "Caption": "npxa01esxi01", "DNS": "npxa01esxi01.example.test", "IPAddress": "192.0.2.1", "Status": 1, "ResponseTime": 1, "PercentLoss": 0, "UnManaged": False, "StatusDescription": "Node status is Up.", "Vendor": "VMware", "MachineType": "VMware ESXi 8", "LastSync": sync_curr},
                {"NodeID": 2, "Caption": "npxa01vcenter01", "DNS": "npxa01vcenter01.example.test", "IPAddress": "192.0.2.2", "Status": 1, "ResponseTime": 1, "PercentLoss": 0, "UnManaged": False, "StatusDescription": "Node status is Up.", "Vendor": "VMware", "MachineType": "VMware Photon OS", "LastSync": sync_curr},
                {"NodeID": 3, "Caption": "npxa01acascmv01", "DNS": "npxa01acascmv01.example.test", "IPAddress": "192.0.2.3", "Status": 2, "ResponseTime": -1, "PercentLoss": 100, "UnManaged": False, "StatusDescription": "Node status is Down.", "Vendor": "Linux", "MachineType": "Linux", "LastSync": sync_curr},
                {"NodeID": 4, "Caption": "npxa01acascmv02", "DNS": "npxa01acascmv02.example.test", "IPAddress": "192.0.2.4", "Status": 1, "ResponseTime": 1, "PercentLoss": 0, "UnManaged": False, "StatusDescription": "Node status is Up.", "Vendor": "Linux", "MachineType": "Linux", "LastSync": sync_old},
                {"NodeID": 5, "Caption": "npxa01dbsecmv01", "DNS": "npxa01dbsecmv01.example.test", "IPAddress": "192.0.2.5", "Status": 1, "ResponseTime": 2, "PercentLoss": 0, "UnManaged": False, "StatusDescription": "Node status is Up.", "Vendor": "Linux", "MachineType": "Linux", "LastSync": sync_old},
            ],
            "groups": {
                "list": [(10, "svc_Infrastructure", 1)],
                "members": {"1": [10], "2": [10]},
            },
        }
        view = {
            "sources": {
                "vc1": {
                    "kind": "vcenter",
                    "name": "vcenter01",
                    "state": "ok",
                    "at": now - 10,
                    "snap": {
                        "hosts": [{"name": "npxa01esxi01.example.test", "state": "connected"}],
                        "vms": [
                            {"name": "npxa01esxi01", "guest": "npxa01esxi01.example.test", "ip": ["192.0.2.1"], "host": "npxa01esxi01.example.test", "power": "poweredOn"},
                            {"name": "npxa01vcenter01", "guest": "npxa01vcenter01.example.test", "ip": ["192.0.2.2"], "host": "npxa01esxi01.example.test", "power": "poweredOn"},
                            {"name": "npxa01acascmv01", "guest": "npxa01acascmv01.example.test", "ip": ["192.0.2.3"], "host": "npxa01esxi01.example.test", "power": "poweredOn"},
                        ],
                    },
                }
            },
            "history": {},
        }
        fo, _ = wall_fleet.opts_of({"group_by": "groups"})
        fleet = wall_fleet.model(snap, view, fo, now)
        cl = wall_model.classify_fleet_nodes(fleet, {}, now)
        by_name = {n["name"]: n for n in cl["nodes"]}
        self.assertFalse(by_name["npxa01esxi01"]["is_vm"])
        self.assertFalse(by_name["npxa01vcenter01"]["is_vm"])
        self.assertTrue(by_name["npxa01esxi01"]["is_infra"])
        self.assertTrue(by_name["npxa01vcenter01"]["is_infra"])
        self.assertTrue(by_name["npxa01acascmv01"]["is_vm"])
        # Confirmed down wins over stale/up; stale poll is never green ("up")
        ob = wall_model.build_ops_board(fleet, {"ops_board_area": "site"}, now)
        ac_row = next(r for r in ob["rows"] if r["name"] == "ACAS")
        self.assertEqual(ac_row["cells"]["XA01"]["status"], "down")
        self.assertEqual(ac_row["cells"]["XA01"]["counts"]["down"], 1)
        db_row = next(r for r in ob["rows"] if r["name"] == "Database")
        self.assertEqual(db_row["cells"]["XA01"]["status"], "stale")
        self.assertNotEqual(db_row["cells"]["XA01"]["status"], "up")
        # Stale/truncated feed is never green ("up")
        snap_stale = dict(snap, at=at_stale, groups_at=at_stale)
        fleet_stale = wall_fleet.model(snap_stale, view, fo, now)
        ob_stale = wall_model.build_ops_board(fleet_stale, {"ops_board_area": "site"}, now)
        self.assertTrue(ob_stale["feed"]["stale"])
        db_stale = next(r for r in ob_stale["rows"] if r["name"] == "Database")
        self.assertNotEqual(db_stale["cells"]["XA01"]["status"], "up")



class NetworkEquipmentClassifierTests(unittest.TestCase):
    """1.149.0: Unit & per-view tests for single wall_model.classify_network_equipment()."""

    def test_enterprise_oids_and_device_classes(self):
        cases = [
            ("naxa01sw01", "Cisco", "Catalyst 9300", "1.3.6.1.4.1.9.1.2494", "SNMP", "Switch"),
            ("naxa01rtr01", "Juniper Networks", "MX480 Router", "1.3.6.1.4.1.2636.1.1.1.2.25", "SNMP", "Router"),
            ("naxa01fw01", "Palo Alto Networks", "PA-5220", "1.3.6.1.4.1.25461.2.3.43", "SNMP", "Firewall"),
            ("naxa01lb01", "F5 Networks", "BIG-IP 4200v", "1.3.6.1.4.1.3375.2.1.3.4.111", "SNMP", "Load balancer"),
            ("naxa01wlc01", "Aruba Networks", "Aruba 7220", "1.3.6.1.4.1.14823.1.1.33", "SNMP", "Wireless"),
            ("naxa01sw02", "HPE", "ProCurve 2930F", "1.3.6.1.4.1.11.2.3.7.11.181", "SNMP", "Switch"),
            ("naxa01fw02", "Fortinet", "FortiGate 600E", "1.3.6.1.4.1.12356.101.1.6001", "SNMP", "Firewall"),
            ("naxa01sw03", "Arista Networks", "DCS-7050SX", "1.3.6.1.4.1.30065.1.3011.7050", "SNMP", "Switch"),
            ("naxa01wan01", "Riverbed", "SteelHead CX", "1.3.6.1.4.1.17163.1.1", "SNMP", "Network appliance"),
            ("naxa01ups01", "APC", "Smart-UPS 3000", "1.3.6.1.4.1.318.1.3.27", "SNMP", "Power (UPS/PDU)"),
            ("naxa01ups02", "Eaton", "9PX UPS", "1.3.6.1.4.1.534.1", "SNMP", "Power (UPS/PDU)"),
            ("naxa01pdu01", "Raritan", "PX3 Rack PDU", "1.3.6.1.4.1.13742.6", "SNMP", "Power (UPS/PDU)"),
            ("naxa01con01", "Raritan", "Dominion SX II Console", "1.3.6.1.4.1.13742.2", "SNMP", "Out-of-band / console"),
            ("naxa01ibx01", "Infoblox", "Trinzic NIOS", "1.3.6.1.4.1.7779.1.1402", "SNMP", "Network appliance"),
            ("naxa01tap01", "Gigamon", "GigaVUE-HC2", "1.3.6.1.4.1.26866.3.1", "SNMP", "Network appliance"),
            ("naxa01ix01", "Ixia", "Vision ONE", "1.3.6.1.4.1.3054.1", "SNMP", "Network appliance"),
        ]
        for name, vendor, model, oid, sub, exp_cls in cases:
            r = wall_model.classify_network_equipment({
                "name": name, "vendor": vendor, "machine_type": model,
                "sys_object_id": oid, "object_sub_type": sub,
            })
            self.assertTrue(r["is_network"], (name, r))
            self.assertEqual(r["device_class"], exp_cls, (name, r))
            self.assertTrue(r["summary"].startswith("classified as network equipment: "), r)
            self.assertGreaterEqual(r["score"], wall_model.NET_SCORE_THRESHOLD, r)

    def test_negative_evidence_vetoes_and_server_hardware(self):
        ctx = wall_model.extract_network_context(
            view={"sources": {"vc1": {"kind": "vcenter", "name": "vc01.example.test", "snap": {
                "hosts": [{"name": "naxa01esx01.example.test", "ip": "192.0.2.10"}],
                "vms": [{"name": "naxa01sw99", "guest": "naxa01sw99.example.test", "ip": ["192.0.2.11"]}],
            }}}},
            ad_run={"dcs": [{"dc": "naxa01dc01.example.test"}], "computers": ["naxb02fw99.example.test"]},
        )
        # 1. VM in vCenter named like a switch -> NEVER network
        r_vm = wall_model.classify_network_equipment(
            {"name": "naxa01sw99", "ip": "192.0.2.11", "vendor": "Cisco", "machine_type": "Catalyst 9300", "object_sub_type": "SNMP"},
            context=ctx,
        )
        self.assertFalse(r_vm["is_network"], r_vm)
        self.assertFalse(r_vm["maybe_network"], r_vm)
        self.assertTrue(r_vm["vetoed"], r_vm)

        # 2. ESXi host -> NEVER network
        r_esx = wall_model.classify_network_equipment(
            {"name": "naxa01esx01", "ip": "192.0.2.10", "vendor": "VMware", "machine_type": "VMware ESXi 8.0", "object_sub_type": "SNMP"},
            context=ctx,
        )
        self.assertFalse(r_esx["is_network"], r_esx)
        self.assertTrue(r_esx["vetoed"], r_esx)

        # 3. AD computer named like a firewall -> NEVER network
        r_ad = wall_model.classify_network_equipment(
            {"name": "naxb02fw99", "vendor": "Generic", "machine_type": "Firewall Appliance", "object_sub_type": "SNMP"},
            context=ctx,
        )
        self.assertFalse(r_ad["is_network"], r_ad)
        self.assertFalse(r_ad["maybe_network"], r_ad)
        self.assertTrue(r_ad["vetoed"], r_ad)

        # 4. Windows/Linux server on Cisco UCS or HPE ProLiant -> NEVER network
        r_ucs = wall_model.classify_network_equipment(
            {"name": "naxa01app01", "vendor": "Cisco", "machine_type": "UCS C240 M6", "os": "Red Hat Enterprise Linux 9", "object_sub_type": "Agent", "groups": ["os_RHEL_9"]},
            context=ctx,
        )
        self.assertFalse(r_ucs["is_network"], r_ucs)
        self.assertTrue(r_ucs["vetoed"], r_ucs)

        r_hpe = wall_model.classify_network_equipment(
            {"name": "naxa01win01", "vendor": "Hewlett Packard Enterprise", "machine_type": "ProLiant DL380 Gen10", "os": "Windows Server 2022", "object_sub_type": "WMI"},
            context=ctx,
        )
        self.assertFalse(r_hpe["is_network"], r_hpe)
        self.assertTrue(r_hpe["vetoed"], r_hpe)

    def test_maybe_network_interfaces_net_group_and_overrides(self):
        # Low-score unsure node: name token + ICMP -> maybe_network=True, is_network=False
        r_maybe = wall_model.classify_network_equipment(
            {"name": "naxa01gw01", "vendor": "Unknown", "machine_type": "", "object_sub_type": "ICMP"},
        )
        self.assertFalse(r_maybe["is_network"], r_maybe)
        self.assertTrue(r_maybe["maybe_network"], r_maybe)
        self.assertTrue(r_maybe["reasons"], r_maybe)

        # Adding 24 interfaces pushes it over threshold into is_network=True
        r_if = wall_model.classify_network_equipment(
            {"name": "naxa01gw01", "vendor": "Unknown", "machine_type": "", "object_sub_type": "SNMP", "interface_count": 24},
        )
        self.assertTrue(r_if["is_network"], r_if)
        self.assertIn("24 interfaces", r_if["summary"])

        # net_ group classifies generic node as network
        r_grp = wall_model.classify_network_equipment(
            {"name": "naxa01box01", "vendor": "", "machine_type": "", "groups": ["net_Core"]},
        )
        self.assertTrue(r_grp["is_network"], r_grp)
        self.assertEqual(r_grp["device_class"], "Other network")

        # Overrides: force (beats VM veto), never (beats Cisco OID), class override
        ctx_vm = {"vc_vm_names": {"vfw01"}}
        o_force = wall_model.opts_of({
            "network_force": ["vfw*"],
            "network_never": ["naxa01sw*"],
            "network_class": {"vfw*": "Firewall", "naxa01box*": "Out-of-band / console"},
        })
        r_f = wall_model.classify_network_equipment(
            {"name": "vfw01", "is_vm": True, "vendor": "VMware"}, context=ctx_vm, opts=o_force
        )
        self.assertTrue(r_f["is_network"], r_f)
        self.assertEqual(r_f["device_class"], "Firewall")
        self.assertEqual(r_f["override"], "force")
        self.assertIn("portal_wall_network_force", r_f["summary"])

        r_n = wall_model.classify_network_equipment(
            {"name": "naxa01sw01", "vendor": "Cisco", "sys_object_id": "1.3.6.1.4.1.9.1.2494"}, opts=o_force
        )
        self.assertFalse(r_n["is_network"], r_n)
        self.assertEqual(r_n["override"], "never")

        r_c = wall_model.classify_network_equipment(
            {"name": "naxa01box01", "groups": ["net_Core"]}, opts=o_force
        )
        self.assertTrue(r_c["is_network"], r_c)
        self.assertEqual(r_c["device_class"], "Out-of-band / console")

    def test_every_view_uses_single_classifier(self):
        import datetime as _dt
        import wall_health
        now = 1_800_000_000
        sync = _dt.datetime.fromtimestamp(now - 10, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        snap = {
            "state": "ok", "at": now - 10, "groups_at": now - 10,
            "nodes": [
                {"NodeID": 1, "Caption": "naxa01sw01", "DNS": "naxa01sw01.example.test", "IPAddress": "192.0.2.1", "Status": 2, "ResponseTime": -1, "PercentLoss": 100, "UnManaged": False, "StatusDescription": "Node status is Down.", "Vendor": "Cisco", "MachineType": "Catalyst 9300", "SysObjectID": "1.3.6.1.4.1.9.1.2494", "ObjectSubType": "SNMP", "LastSync": sync},
                {"NodeID": 2, "Caption": "naxa01fw01", "DNS": "naxa01fw01.example.test", "IPAddress": "192.0.2.2", "Status": 1, "ResponseTime": 5, "PercentLoss": 0, "UnManaged": False, "StatusDescription": "Node status is Up.", "Vendor": "Palo Alto Networks", "MachineType": "PA-5220", "SysObjectID": "1.3.6.1.4.1.25461.2.3.43", "ObjectSubType": "SNMP", "LastSync": sync},
                {"NodeID": 3, "Caption": "naxa01sw99", "DNS": "naxa01sw99.example.test", "IPAddress": "192.0.2.3", "Status": 1, "ResponseTime": 3, "PercentLoss": 0, "UnManaged": False, "StatusDescription": "Node status is Up.", "Vendor": "VMware, Inc.", "MachineType": "VMware Virtual Platform", "ObjectSubType": "Agent", "LastSync": sync},
                {"NodeID": 4, "Caption": "naxb02fw99", "DNS": "naxb02fw99.example.test", "IPAddress": "192.0.2.4", "Status": 1, "ResponseTime": 4, "PercentLoss": 0, "UnManaged": False, "StatusDescription": "Node status is Up.", "Vendor": "Generic", "MachineType": "Firewall Appliance", "ObjectSubType": "SNMP", "LastSync": sync},
                {"NodeID": 5, "Caption": "naxa01gw91", "DNS": "naxa01gw91.example.test", "IPAddress": "192.0.2.5", "Status": 1, "ResponseTime": 4, "PercentLoss": 0, "UnManaged": False, "StatusDescription": "Node status is Up.", "Vendor": "Unknown", "MachineType": "", "ObjectSubType": "ICMP", "LastSync": sync},
            ],
            "groups": {
                "list": [(10, "svc_Core_Apps", 2)],
                "members": {"1": [10], "2": [10], "3": [10], "4": [10], "5": [10]},
            },
        }
        view = {"sources": {"vc1": {"kind": "vcenter", "name": "vc01", "state": "ok", "at": now - 10, "snap": {
            "hosts": [{"name": "naxa01esx01", "state": "connected"}],
            "vms": [{"name": "naxa01sw99", "guest": "naxa01sw99.example.test", "ip": ["192.0.2.3"], "host": "naxa01esx01", "power": "poweredOn"}],
        }}}, "history": {}}
        ad_run = {"dcs": [], "computers": ["naxb02fw99.example.test"]}
        ctx = wall_model.extract_network_context(view=view, ad_run=ad_run)
        fo, _ = wall_fleet.opts_of({"group_by": "groups"})
        fleet = wall_fleet.model(snap, view, fo, now)

        # 1. Services view
        svcs = wall_model.build_services_board(fleet, {}, now, context=ctx)
        svc_node_names = {n["name"] for s in svcs["services"] for n in s["nodes"]}
        net_node_names = {n["name"] for n in svcs["network"]["nodes"]}
        self.assertEqual(net_node_names, {"naxa01sw01", "naxa01fw01"})
        self.assertEqual(svc_node_names, {"naxa01sw99", "naxb02fw99", "naxa01gw91"})
        self.assertEqual(svcs["network"]["classes"][0]["name"], "Switch")  # worst-first (Switch has down node)
        self.assertEqual([m["name"] for m in svcs["maybe_network"]], ["naxa01gw91"])
        sw_node = next(n for n in svcs["network"]["nodes"] if n["name"] == "naxa01sw01")
        self.assertIn("classified as network equipment:", sw_node["network_summary"])

        # 2. Ops board view
        ob = wall_model.build_ops_board(fleet, {}, now, context=ctx)
        ob_svc_names = {n["name"] for n in ob["nodes"]}
        self.assertEqual(ob_svc_names, {"naxa01sw99", "naxb02fw99", "naxa01gw91"})
        self.assertEqual({n["name"] for n in ob["network_equipment"]["nodes"]}, {"naxa01sw01", "naxa01fw01"})
        self.assertEqual(ob["network_equipment"]["classes"][0]["name"], "Switch")
        self.assertEqual([m["name"] for m in ob["maybe_network"]], ["naxa01gw91"])

        # 3. Teams share (build_down_summary)
        ds = wall_model.build_down_summary({}, fleet, None, now, o={}, context=ctx)
        dn = next(n for n in ds["nodes"] if n["name"] == "naxa01sw01")
        self.assertEqual(dn["svc"], "Network equipment")
        self.assertEqual(dn["network_class"], "Switch")
        self.assertIn("classified as network equipment:", dn["network_summary"])

        # 4. Site map counts
        sw_snap = {
            "read_at": now - 10,
            "nodes": [
                {"id": 1, "name": "naxa01sw01", "ip": "192.0.2.1", "status_code": 2, "vendor": "Cisco", "model": "Catalyst 9300", "sys_object_id": "1.3.6.1.4.1.9.1.2494", "object_sub_type": "SNMP", "last_sync": now - 10},
                {"id": 2, "name": "naxa01fw01", "ip": "192.0.2.2", "status_code": 1, "vendor": "Palo Alto Networks", "model": "PA-5220", "sys_object_id": "1.3.6.1.4.1.25461.2.3.43", "object_sub_type": "SNMP", "last_sync": now - 10},
                {"id": 3, "name": "naxa01sw99", "ip": "192.0.2.3", "status_code": 1, "vendor": "VMware, Inc.", "model": "VMware Virtual Platform", "object_sub_type": "Agent", "last_sync": now - 10},
                {"id": 4, "name": "naxb02fw99", "ip": "192.0.2.4", "status_code": 1, "vendor": "Generic", "model": "Firewall Appliance", "object_sub_type": "SNMP", "last_sync": now - 10},
            ],
            "interfaces": [], "connections": [], "groups": {},
        }
        sm = wall_health.build_sitemap(
            sw_snap, {"state": "ok", "asof": now - 10}, {}, None, now,
            site_map_coords={"xa01": [39.1, -77.2], "xb02": [38.8, -104.8]},
            context=ctx,
        )
        by_site = {s["id"]: s for s in sm["sites"]}
        self.assertEqual(by_site["xa01"]["network_nodes"], 2)
        self.assertEqual(by_site["xa01"]["network_down"], 1)
        self.assertEqual(by_site["xa01"]["service_nodes"], 1)
        self.assertEqual(by_site["xb02"]["network_nodes"], 0)
        self.assertEqual(by_site["xb02"]["service_nodes"], 1)


class Field148FixtureTests(unittest.TestCase):
    """Verify the generated fixture matches the real-world field shape."""

    def test_fixture_shape_invariants(self):
        fx = harness.load_fixture()
        sw = fx["solarwinds"]
        vc = fx["vcenters"]
        ad = fx["ad"]
        pc = fx["portal_config"]
        c = fx["manifest"]["counts"]

        self.assertEqual(len(sw["nodes"]), 967)
        self.assertEqual(c["up"], 821)
        self.assertEqual(c["down"], 18)
        self.assertEqual(c["warning"], 10)
        self.assertEqual(c["unmanaged"] + c["unknown"], 967 - 821 - 18 - 10)
        self.assertEqual(c["sites"], 15)
        self.assertGreaterEqual(c["xm01_nodes"], 35)
        self.assertEqual(c["roles"], 20)
        self.assertEqual(c["svc_groups"], 100)
        self.assertEqual(c["loc_groups"], 15)
        self.assertEqual(c["os_groups"], 10)
        self.assertEqual(c["maps_guid_groups"], 25)
        self.assertEqual(c["odd_groups"], 5)
        self.assertEqual(c["esxi_hosts"], 6)
        self.assertEqual(c["vcenter_appliances"], 2)
        self.assertEqual(sw["interfaces_http_error"], 400)
        self.assertEqual(c["volumes_at_100"], 1)
        self.assertEqual(len(vc["vcenters"]), 2)
        self.assertEqual(len(vc["vcenters"][0]["snap"]["vms"]), 600)
        self.assertEqual(vc["vcenters"][1]["age_s"], 1500)
        self.assertEqual(vc["ontap"], [])
        self.assertEqual(len(ad["dcs"]), 28)
        self.assertEqual(c["ad_max_lag_min"], 15.0)
        self.assertEqual(len(pc["portal_site_map_coords"]), 8)


@unittest.skipUnless(harness.find_browser(), "no headless Chrome/Chromium available")
class Field148AcceptanceGates(unittest.TestCase):
    """Headless browser acceptance gates across all 7 views at 1280x800 and 800x600."""

    @classmethod
    def setUpClass(cls):
        cls.tmp_out = tempfile.mkdtemp(prefix="sa-gate148-", dir=os.environ.get("TMPDIR"))
        cls.report = harness.run_harness(out_dir=cls.tmp_out, make_shots=False)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp_out, ignore_errors=True)

    def test_gate_no_horizontal_scroll(self):
        bad = []
        for v in self.report["views"]:
            for c in v["combos"]:
                if c["hscroll"] or c["wider_elements"]:
                    bad.append(
                        "%s [%dx%d %s]: scrollW=%d viewport=%d wider=%d"
                        % (v["id"], c["w"], c["h"], c["theme"], c["doc_scroll_w"], c["viewport_w"], len(c["wider_elements"]))
                    )
        self.assertEqual(bad, [], "Horizontal scroll detected:\n  " + "\n  ".join(bad))

    def test_gate_no_js_console_errors(self):
        bad = []
        for v in self.report["views"]:
            for c in v["combos"]:
                for err in c.get("console_errors") or []:
                    bad.append("%s [%dx%d %s]: %s" % (v["id"], c["w"], c["h"], c["theme"], err))
        self.assertEqual(bad, [], "JS console errors detected:\n  " + "\n  ".join(bad))

    def test_gate_no_esxi_or_vcenter_drawn_as_vm(self):
        bad = []
        for h in self.report.get("api_infra_as_vm") or []:
            bad.append("API %s: %s (%s) model=%r" % (h["api"], h["name"], h["kind"], h.get("model")))
        for v in self.report["views"]:
            for c in v["combos"]:
                for dh in c.get("dom_infra_as_vm") or []:
                    bad.append("DOM %s [%dx%d %s]: %s" % (v["id"], c["w"], c["h"], c["theme"], dh))
        self.assertEqual(bad, [], "ESXi/vCenter node drawn or classified as a VM:\n  " + "\n  ".join(bad))

    def test_gate_no_view_renders_zero_rows(self):
        bad = []
        for v in self.report["views"]:
            if not v.get("expect_data"):
                continue
            for c in v["combos"]:
                if (c.get("primary_drawn") or 0) <= 0:
                    bad.append(
                        "%s [%dx%d %s]: primary_drawn=0 counts=%s ready=%s"
                        % (v["id"], c["w"], c["h"], c["theme"], c.get("counts"), c.get("ready"))
                    )
        self.assertEqual(bad, [], "View rendered zero rows despite fixture data:\n  " + "\n  ".join(bad))

    def test_gate_services_resolve_per_rules(self):
        s = self.report.get("service_summary") or {}
        named_svcs = s.get("named_services") or []
        named_nodes = int(s.get("named_nodes") or 0)
        unassigned_nodes = int(s.get("unassigned_nodes") or 0)
        sw_nodes = int(s.get("sw_group_nodes") or 0)
        self.assertGreaterEqual(len(named_svcs), 5, "Too few named services: %r" % (named_svcs,))
        self.assertGreater(named_nodes, unassigned_nodes * 4, "Too many Unassigned nodes (%d vs %d named)" % (unassigned_nodes, named_nodes))
        self.assertGreater(sw_nodes, 0, "Expected old 'a' hostnames resolved from SolarWinds groups")

    def test_gate_site_order_respected(self):
        cfg_order = ((harness.load_fixture().get("portal_config") or {}).get("wall_opts") or {}).get("site_order") or list(wall_model.DEFAULT_SITE_ORDER)
        checked = 0
        for v in self.report["views"]:
            if v["id"] not in ("opsboard", "service_detail", "sitemap"):
                continue
            for c in v["combos"]:
                if c["w"] != 1280:
                    continue
                dom_sites = c.get("site_order_dom") or []
                self.assertTrue(dom_sites, "%s [%dx%d %s]: site_order_dom empty" % (v["id"], c["w"], c["h"], c["theme"]))
                if v["id"] == "opsboard":
                    expected = wall_model.order_areas(dom_sites, cfg_order, "country")
                else:
                    expected = wall_model.order_sites(dom_sites, cfg_order)
                self.assertEqual(dom_sites, expected, "%s [%dx%d %s]: site order mismatch" % (v["id"], c["w"], c["h"], c["theme"]))
                checked += 1
        self.assertGreaterEqual(checked, 6)

    def test_gate_opsboard_row_labels_clean_and_unique(self):
        checked = 0
        for v in self.report["views"]:
            if v["id"] != "opsboard":
                continue
            for c in v["combos"]:
                labels = c.get("row_labels") or []
                self.assertTrue(labels, "opsboard [%dx%d %s]: row_labels empty" % (c["w"], c["h"], c["theme"]))
                bad_tok = [lbl for lbl in labels if lbl != "Unassigned (no SolarWinds svc_ group)" and ("_" in lbl or "svc_" in lbl.lower())]
                self.assertEqual(bad_tok, [], "opsboard [%dx%d %s]: raw _ or svc_ label: %r" % (c["w"], c["h"], c["theme"], bad_tok))
                seen = {}
                dups = []
                for lbl in labels:
                    k = lbl.casefold()
                    if k in seen:
                        dups.append((seen[k], lbl))
                    seen[k] = lbl
                self.assertEqual(dups, [], "opsboard [%dx%d %s]: duplicate display labels: %r" % (c["w"], c["h"], c["theme"], dups))
                checked += 1
        self.assertGreaterEqual(checked, 4)

    def test_gate_sitemap_callout_grid_and_wan_matrix(self):
        checked = 0
        for v in self.report["views"]:
            if v["id"] != "sitemap":
                continue
            for c in v["combos"]:
                cnt = c.get("counts") or {}
                self.assertGreaterEqual(cnt.get("callout_layers") or 0, 1, "sitemap missing callout_layer: %r" % (cnt,))
                self.assertGreaterEqual(cnt.get("callouts") or 0, 1, "sitemap missing callouts: %r" % (cnt,))
                self.assertGreaterEqual(cnt.get("all_grids") or 0, 1, "sitemap missing all-sites grid: %r" % (cnt,))
                self.assertGreaterEqual(cnt.get("all_sites") or 0, 1, "sitemap missing all-sites cards: %r" % (cnt,))
                self.assertGreaterEqual(cnt.get("wan_cards") or 0, 1, "sitemap missing WAN matrix card: %r" % (cnt,))
                self.assertGreaterEqual(cnt.get("wan_grids") or 0, 1, "sitemap missing WAN matrix grid: %r" % (cnt,))
                self.assertGreaterEqual(cnt.get("wan_pairs") or 0, 1, "sitemap missing WAN matrix pairs: %r" % (cnt,))
                self.assertEqual(cnt.get("split_side") or 0, 0, "sitemap still showing old split side list: %r" % (cnt,))
                checked += 1
        self.assertGreaterEqual(checked, 4)

    def test_gate_no_raw_svc_prefix_outside_sw_group_tag(self):
        bad = []
        checked = 0
        for v in self.report["views"]:
            if v["id"] not in ("monitor", "opsboard", "service_detail"):
                continue
            for c in v["combos"]:
                checked += 1
                for hit in c.get("raw_svc_text_nodes") or []:
                    bad.append(
                        "%s [%dx%d %s]: %s -> %r"
                        % (v["id"], c["w"], c["h"], c["theme"], hit.get("sel"), hit.get("text"))
                    )
        self.assertGreaterEqual(checked, 12)
        self.assertEqual(
            bad, [],
            "Visible text node starting with 'svc_' outside 'from SolarWinds group' tag:\n  " + "\n  ".join(bad),
        )


class TestShareDowntime1484(unittest.TestCase):
    """1.148.4: ANCC Share to Teams downtime/unmanage duration (Berlin time) across collector & all share paths."""

    STATIC_DIR = os.path.join(ROOT, "roles", "site_portal_stack", "files", "static")

    def _run_node(self, script):
        import subprocess
        res = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
        if res.returncode != 0:
            self.fail("Node test failed (rc=%d):\nSTDOUT:\n%s\nSTDERR:\n%s" % (res.returncode, res.stdout, res.stderr))
        return res.stdout

    def test_collector_reads_unmanage_and_last_uptime_poll_with_fallback(self):
        import site_swis

        class StubClient:
            def __init__(self, refuse=()):
                self.refuse = set(refuse)
                self.queries = []

            def query(self, swql, params=None):
                self.queries.append(swql)
                for col in self.refuse:
                    if col in swql:
                        raise site_swis.SwisError("Column %s not found" % col, "query")
                return [
                    {
                        "NodeID": 1, "Caption": "npxa01app01", "DNS": "npxa01app01.example.test",
                        "IPAddress": "192.0.2.10", "Status": 2, "StatusDescription": "Node status is Down.",
                        "Vendor": "Linux", "MachineType": "Linux", "ResponseTime": -1, "PercentLoss": 100,
                        "UnManaged": False, "LastSync": "2026-12-01T07:21:00Z",
                        "LastSystemUpTimePollUtc": "2026-12-01T04:10:00Z",
                    },
                    {
                        "NodeID": 2, "Caption": "npxa01app02", "DNS": "npxa01app02.example.test",
                        "IPAddress": "192.0.2.11", "Status": 9, "StatusDescription": "Node is Unmanaged.",
                        "Vendor": "Linux", "MachineType": "Linux", "ResponseTime": -1, "PercentLoss": 0,
                        "UnManaged": True, "LastSync": "2026-12-01T07:21:00Z",
                        "UnManageFrom": "2026-11-29T08:00:00Z", "UnManageUntil": "2026-12-03T08:00:00Z",
                    },
                ]

        opts, _ = wall_fleet.opts_of({})
        c_ok = StubClient()
        rows, cut, notes = wall_fleet.read_nodes(c_ok, opts)
        self.assertFalse(cut)
        self.assertEqual(len(rows), 2)
        for col in ("N.UnManaged", "N.UnManageFrom", "N.UnManageUntil", "N.LastSystemUpTimePollUtc"):
            self.assertIn(col, c_ok.queries[0])

        # Refused optional column falls back cleanly without breaking the read
        c_ref = StubClient(refuse=("UnManageUntil",))
        refused = set()
        rows2, _, notes2 = wall_fleet.read_nodes(c_ref, opts, refused=refused)
        self.assertEqual(len(rows2), 2)
        self.assertIn("UnManageUntil", refused)
        self.assertTrue(any("UnManageUntil" in n for n in notes2))

    def test_fleet_model_downtime_sources_and_unmanage_sentinels(self):
        # 2026-12-01T07:22:00Z = 01 Dec 08:22 CET
        now = wall_fleet.epoch("2026-12-01T07:22:00Z")
        sync = "2026-12-01T07:21:30Z"
        opts, _ = wall_fleet.opts_of({})
        since_tracker = wall_fleet.Since()

        # First poll: node 1 is UP, node 2 is already DOWN with LastSystemUpTimePollUtc, node 3 is DOWN with no start,
        # node 4 is UNMANAGED with sentinel 9999 end, node 5 is UNMANAGED with active window.
        rows1 = [
            {"NodeID": 1, "Caption": "n1", "IPAddress": "192.0.2.1", "Status": 1, "StatusDescription": "Node status is Up.", "ResponseTime": 2, "PercentLoss": 0, "UnManaged": False, "LastSync": sync, "_read_at": now - 120},
            {"NodeID": 2, "Caption": "n2", "IPAddress": "192.0.2.2", "Status": 2, "StatusDescription": "Node status is Down.", "ResponseTime": -1, "PercentLoss": 100, "UnManaged": False, "LastSync": sync, "LastSystemUpTimePollUtc": "2026-12-01T04:10:00Z", "_read_at": now - 120},
            {"NodeID": 3, "Caption": "n3", "IPAddress": "192.0.2.3", "Status": 2, "StatusDescription": "Node status is Down.", "ResponseTime": -1, "PercentLoss": 100, "UnManaged": False, "LastSync": sync, "LastSystemUpTimePollUtc": None, "_read_at": now - 120},
            {"NodeID": 4, "Caption": "n4", "IPAddress": "192.0.2.4", "Status": 9, "StatusDescription": "Node is Unmanaged.", "ResponseTime": -1, "PercentLoss": 0, "UnManaged": True, "LastSync": sync, "UnManageFrom": "2026-11-29T08:00:00Z", "UnManageUntil": "9999-12-31T23:59:59Z", "_read_at": now - 120},
            {"NodeID": 5, "Caption": "n5", "IPAddress": "192.0.2.5", "Status": 9, "StatusDescription": "Node is Unmanaged.", "ResponseTime": -1, "PercentLoss": 0, "UnManaged": True, "LastSync": sync, "UnManageFrom": "2026-11-29T08:00:00Z", "UnManageUntil": "2026-12-03T08:00:00Z", "_read_at": now - 120},
        ]
        snap1 = {"state": "ok", "at": now - 120, "nodes": rows1, "groups": {"list": [], "members": {}, "cut": False}, "groups_at": now - 120}
        wall_fleet.model(snap1, None, opts, now - 120, since=since_tracker)

        # Second poll: node 1 transitions UP -> DOWN (tracker observes exact transition)
        rows2 = [dict(r, _read_at=now - 10) for r in rows1]
        rows2[0] = dict(rows2[0], Status=2, StatusDescription="Node status is Down.", ResponseTime=-1, PercentLoss=100)
        snap2 = {"state": "ok", "at": now - 10, "nodes": rows2, "groups": {"list": [], "members": {}, "cut": False}, "groups_at": now - 10}
        fm = wall_fleet.model(snap2, None, opts, now, since=since_tracker)
        by_name = {r[1]: r for r in fm["nodes"]}
        nmeta = fm.get("node_meta") or {}

        # n1: exact transition from Since tracker
        self.assertEqual(by_name["n1"][7], 1)
        self.assertEqual(nmeta[by_name["n1"][13]]["down_since_src"], "tracker")
        # n2: fallback to LastSystemUpTimePollUtc
        self.assertEqual(by_name["n2"][6], round(wall_fleet.epoch("2026-12-01T04:10:00Z")))
        self.assertEqual(by_name["n2"][7], 1)
        self.assertEqual(nmeta[by_name["n2"][13]]["down_since_src"], "LastSystemUpTimePollUtc")
        # n3: unknown start (not exact, no LastSystemUpTimePollUtc)
        self.assertEqual(by_name["n3"][7], 0)
        # n4: unmanaged with 9999 sentinel -> unmanage_until is None
        m4 = nmeta[by_name["n4"][13]]
        self.assertEqual(m4["unmanaged"], 1)
        self.assertEqual(m4["unmanage_from"], round(wall_fleet.epoch("2026-11-29T08:00:00Z")))
        self.assertIsNone(m4.get("unmanage_until"))
        # n5: unmanaged with active window
        m5 = nmeta[by_name["n5"][13]]
        self.assertEqual(m5["unmanaged"], 1)
        self.assertEqual(m5["unmanage_until"], round(wall_fleet.epoch("2026-12-03T08:00:00Z")))

    def test_field_148_fixture_has_unmanaged_windows_and_propagates_to_services(self):
        fx = harness.load_fixture()
        sw_nodes = fx["solarwinds"]["nodes"]
        um = [n for n in sw_nodes if n.get("UnManaged")]
        self.assertGreaterEqual(len(um), 10)
        with_end = [n for n in um if n.get("UnManageFrom") and n.get("UnManageUntil")]
        no_end = [n for n in um if n.get("UnManageFrom") and not n.get("UnManageUntil")]
        self.assertGreater(len(with_end), 0)
        self.assertGreater(len(no_end), 0)

        now = float(fx["solarwinds"].get("base_now") or fx.get("base_now") or 1796083200)
        opts, _ = wall_fleet.opts_of({})
        snap = {
            "state": "ok", "at": now - 15, "nodes": [dict(n, _read_at=now - 15) for n in sw_nodes],
            "groups": {"list": [[c["ContainerID"], c["Name"], c["Status"]] for c in fx["solarwinds"]["containers"]],
                       "members": fx["solarwinds"].get("members") or {}, "cut": False},
            "groups_at": now - 15,
        }
        fm = wall_fleet.model(snap, None, opts, now)
        svc = wall_model.build_services_board(fm, {}, now)
        all_svc_nodes = [n for s in svc["services"] for n in s["nodes"]]
        um_svc = [n for n in all_svc_nodes if n.get("unmanaged")]
        self.assertGreater(len(um_svc), 0)
        self.assertTrue(any(n.get("unmanage_from") and n.get("unmanage_until") and n["unmanage_until"] > now for n in um_svc))
        self.assertTrue(any(n.get("unmanage_from") and n.get("unmanage_until") is None for n in um_svc))
        self.assertTrue(any(n.get("unmanage_from") and n.get("unmanage_until") and n["unmanage_until"] < now for n in um_svc))

    def test_js_duration_formatting_and_all_share_paths(self):
        import json
        static_dir = str(self.STATIC_DIR)
        script = r"""
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const assert = require("assert");

const STATIC = %s;
function makeEl(tag) {
  const el = {
    tagName: String(tag || "div").toUpperCase(),
    className: "",
    attrs: {},
    style: {},
    children: [],
    textContent: "",
    listeners: {},
    classList: {
      _s: new Set(),
      add(...xs) { xs.forEach(x => this._s.add(x)); },
      remove(...xs) { xs.forEach(x => this._s.delete(x)); },
      toggle(x, f) { if (f === undefined ? !this._s.has(x) : f) this._s.add(x); else this._s.delete(x); },
      contains(x) { return this._s.has(x); }
    },
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k]; },
    appendChild(c) { if (c) { this.children.push(c); c.parentNode = this; } return c; },
    removeChild(c) { const i = this.children.indexOf(c); if (i >= 0) this.children.splice(i, 1); return c; },
    insertBefore(c, ref) { this.children.push(c); return c; },
    addEventListener(ev, fn) { (this.listeners[ev] = this.listeners[ev] || []).push(fn); },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    getBoundingClientRect() { return {left: 0, top: 0, width: 100, height: 24, bottom: 24}; },
    focus() {},
    scrollIntoView() {},
    getContext() {
      return {
        fillStyle: "", strokeStyle: "", font: "", textAlign: "", textBaseline: "", lineWidth: 1,
        scale() {}, fillRect() {}, fillText() {}, strokeRect() {}, beginPath() {}, moveTo() {}, lineTo() {}, stroke() {},
        setLineDash() {}, createLinearGradient() { return {addColorStop() {}}; },
        measureText(t) { return {width: String(t || "").length * 7}; }
      };
    },
    toDataURL() { return "data:image/png;base64,AA=="; }
  };
  return el;
}

const sandbox = {
  console, Date, Math, Number, String, Array, Object, Boolean, RegExp, JSON, Promise, Set, Map, Intl, Error, TypeError,
  encodeURIComponent, decodeURIComponent, isNaN, isFinite, parseInt, parseFloat,
  setTimeout: () => 0, clearTimeout: () => {}, setInterval: () => 0, clearInterval: () => {},
  requestAnimationFrame: (fn) => fn(),
  addEventListener: () => {},
  removeEventListener: () => {},
  localStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
  sessionStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
  matchMedia: () => ({ matches: false, addEventListener: () => {} }),
  performance: { now: () => 1000 },
  location: { origin: "https://portal.example.test", href: "https://portal.example.test/portal/wall", search: "", pathname: "/portal/wall" },
  navigator: { clipboard: { writeText: () => Promise.resolve() } },
  document: {
    createElement: (t) => makeEl(t),
    createElementNS: (_ns, t) => makeEl(t),
    createTextNode: (t) => ({ nodeType: 3, textContent: String(t) }),
    body: makeEl("body"),
    documentElement: makeEl("html"),
    querySelector: () => null,
    querySelectorAll: () => [],
    getElementById: () => null,
    addEventListener: () => {}
  }
};
sandbox.window = sandbox;
sandbox.globalThis = sandbox;
vm.createContext(sandbox);

function loadJs(name) {
  const code = fs.readFileSync(path.join(STATIC, name), "utf8");
  vm.runInContext(code, sandbox, { filename: name });
}

// 1. Load wall-share.js and unit-test duration formatting + every case
loadJs("wall-share.js");
const SH = sandbox.SAWallShare;

assert.strictEqual(SH.fmtCompactDur(0), "0m");
assert.strictEqual(SH.fmtCompactDur(45 * 60), "45m");
assert.strictEqual(SH.fmtCompactDur(3 * 3600 + 12 * 60), "3h 12m");
assert.strictEqual(SH.fmtCompactDur(2 * 3600), "2h");
assert.strictEqual(SH.fmtCompactDur(2 * 86400 + 4 * 3600), "2d 4h");
assert.strictEqual(SH.fmtCompactDur(3 * 86400), "3d");

// Berlin winter (CET) and summer (CEST)
assert.strictEqual(SH.fmtBerlinTime(Date.parse("2026-12-01T04:10:00Z") / 1000), "01 Dec 05:10 CET");
assert.strictEqual(SH.fmtBerlinTime(Date.parse("2026-07-15T10:30:00Z") / 1000), "15 Jul 12:30 CEST");

const NOW_MS = Date.parse("2026-12-01T07:22:00Z"); // 01 Dec 08:22 CET
const NOW_S = NOW_MS / 1000;

// DOWN known start: 01 Dec 05:10 CET -> 3h 12m
const downKnown = { name: "npxa01acas01", ip: "192.0.2.10", status: "down", since: Date.parse("2026-12-01T04:10:00Z") / 1000, since_exact: true };
assert.strictEqual(SH.nodeDowntime(downKnown, NOW_S), "down 3h 12m (since 01 Dec 05:10 CET)");

// DOWN unknown start (missing since or exact=false)
const downUnknown = { name: "npxa01acas02", ip: "192.0.2.11", status: "down", since: null, since_exact: false };
assert.strictEqual(SH.nodeDowntime(downUnknown, NOW_S), "down (start time not known)");
assert.strictEqual(SH.nodeDowntime({ status: "down", since: NOW_S - 600, exact: false }, NOW_S), "down (start time not known)");

// UNMANAGED with end (2d 4h, since 29 Nov 09:00 CET, until 03 Dec 09:00 CET)
const NOW_UM = Date.parse("2026-12-01T12:00:00Z") / 1000; // 01 Dec 13:00 CET
const umWithEnd = {
  name: "npxa01db01", ip: "192.0.2.20", status: "unmgd", unmanaged: true,
  unmanage_from: Date.parse("2026-11-29T08:00:00Z") / 1000,
  unmanage_until: Date.parse("2026-12-03T08:00:00Z") / 1000
};
assert.strictEqual(SH.nodeDowntime(umWithEnd, NOW_UM), "unmanaged 2d 4h (since 29 Nov 09:00 CET, until 03 Dec 09:00 CET)");

// UNMANAGED without end (null or 9999 sentinel)
const umNoEnd = {
  name: "npxa01db02", ip: "192.0.2.21", status: "unmgd", unmanaged: true,
  unmanage_from: Date.parse("2026-11-29T08:00:00Z") / 1000,
  unmanage_until: null
};
assert.strictEqual(SH.nodeDowntime(umNoEnd, NOW_UM), "unmanaged 2d 4h (since 29 Nov 09:00 CET, no end set)");
assert.strictEqual(SH.nodeDowntime(Object.assign({}, umNoEnd, { unmanage_until: "9999-12-31T23:59:59Z" }), NOW_UM), "unmanaged 2d 4h (since 29 Nov 09:00 CET, no end set)");

// UNMANAGED ended window (UnManageUntil in the past)
const umEnded = {
  name: "npxa01db03", ip: "192.0.2.22", status: "unmgd", unmanaged: true,
  unmanage_from: Date.parse("2026-11-29T08:00:00Z") / 1000,
  unmanage_until: Date.parse("2026-11-30T08:00:00Z") / 1000
};
assert.strictEqual(SH.nodeDowntime(umEnded, NOW_UM), "unmanaged 2d 4h (since 29 Nov 09:00 CET, unmanage window ended 30 Nov 09:00 CET)");

// UP / WARN unchanged
assert.strictEqual(SH.nodeDowntime({ status: "up" }, NOW_S), "");
assert.strictEqual(SH.nodeDowntime({ status: "warn", since: NOW_S - 600, exact: true }, NOW_S), "");

// Path 1: wall-share.js (SAWallShare.text)
const shareCondTxt = SH.text({
  sev: "crit", area: "Monitor", title: "ACAS: 2 nodes down", since: "05:10", age: "3h 12m",
  now: NOW_S, nodes: [downKnown, downUnknown],
  src: "SolarWinds", asof: "08:22", check: "SolarWinds", link: "https://portal.example.test/portal/wall"
});
assert(shareCondTxt.includes("npxa01acas01 (192.0.2.10): down 3h 12m (since 01 Dec 05:10 CET)"), shareCondTxt);
assert(shareCondTxt.includes("npxa01acas02 (192.0.2.11): down (start time not known)"), shareCondTxt);

// Path 2: wall-services.js (load wall-cards.js first for SAWallFresh, matching site_portal.py load order)
loadJs("wall-cards.js");
loadJs("wall-services.js");
const FUT_VU = Math.floor(Date.now() / 1000) + 3600;
const svcPlain = sandbox.SAWallServices._buildSharePlain(
  "ACAS (4)", "ANCC Services",
  [
    Object.assign({}, downKnown, { site: "xa01", svcName: "ACAS", raw_status: "down", valid_until: FUT_VU }),
    Object.assign({}, downUnknown, { site: "xa01", svcName: "ACAS", raw_status: "down", valid_until: FUT_VU }),
    Object.assign({}, umWithEnd, { site: "xa01", svcName: "ACAS", raw_status: "unmgd", valid_until: FUT_VU }),
    { name: "npxa01acas09", ip: "192.0.2.99", site: "xa01", svcName: "ACAS", status: "up", raw_status: "up", valid_until: FUT_VU, why: "" }
  ],
  false, NOW_S
);
assert(svcPlain.includes("down 3h 12m (since 01 Dec 05:10 CET)"), svcPlain);
assert(svcPlain.includes("down (start time not known)"), svcPlain);
assert(svcPlain.includes("unmanaged 1d 23h (since 29 Nov 09:00 CET, until 03 Dec 09:00 CET)"), svcPlain);
assert(!svcPlain.split("\n").find(l => l.includes("npxa01acas09")).includes("down"), svcPlain);

// Path 3: wall-fleet.js
loadJs("wall-fleet.js");
const fleetTxt = sandbox.SAWallFleet.nodes.text([
  { st: "DOWN", sev: "crit", name: "npxa01acas01", svc: "ACAS", ip: "192.0.2.10",
    phrase: SH.nodeDowntime(downKnown, NOW_S), since: downKnown.since * 1000, exact: true }
], { src: "SolarWinds", asof: "08:22", link: "https://portal.example.test/portal/wall?area=monitor" });
assert(fleetTxt.includes("down 3h 12m (since 01 Dec 05:10 CET)"), fleetTxt);

// Path 4: wall-cards.js (ESXi outage card)
const esxiModel = sandbox.SAWallCards.esxi.build({
  now: NOW_S, zone: "Europe/Berlin", enclave: "SITEA",
  feeds: { "vc:vc01": { state: "ok", asof: NOW_S - 10 } },
  cards: { esxi: { configured: true, fresh: "ok", hosts: [
    { name: "sitea-esx01", vc: "vc01", cluster: "CL1", ip: "192.0.2.5", since: Date.parse("2026-12-01T04:10:00Z") / 1000, feed: "vc:vc01", vms: [] },
    { name: "sitea-esx02", vc: "vc01", cluster: "CL1", ip: "192.0.2.6", since: null, feed: "vc:vc01", vms: [] }
  ] } }
}, { now: NOW_S });
const esxiTxt = sandbox.SAWallCards.esxi.text(esxiModel);
assert(esxiTxt.includes("down 3h 12m (since 01 Dec 05:10 CET)"), esxiTxt);
assert(esxiTxt.includes("down (start time not known)"), esxiTxt);

// Path 5: portal.js (SAPortalCopy.formatOneServer & formatAllShown)
loadJs("portal.js");
const pOneDown = sandbox.SAPortalCopy.formatOneServer(
  { host: "npxa01acas01", ip: "192.0.2.10", sev: "critical", statusLabel: "DOWN", since: downKnown.since, since_exact: true, findings: [] },
  { site: "SITEA", report: "Ops monitor", now: NOW_S }
);
assert(pOneDown.plain.includes("down 3h 12m (since 01 Dec 05:10 CET)"), pOneDown.plain);
const pOneUm = sandbox.SAPortalCopy.formatOneServer(
  { host: "npxa01db01", ip: "192.0.2.20", sev: "unknown", statusLabel: "UNMANAGED", unmanaged: true, unmanage_from: umWithEnd.unmanage_from, unmanage_until: umWithEnd.unmanage_until, findings: [] },
  { site: "SITEA", report: "Ops monitor", now: NOW_UM }
);
assert(pOneUm.plain.includes("unmanaged 2d 4h (since 29 Nov 09:00 CET, until 03 Dec 09:00 CET)"), pOneUm.plain);
const pAll = sandbox.SAPortalCopy.formatAllShown(
  [
    { host: "npxa01acas01", sev: "critical", statusLabel: "DOWN", worst: "Node unreachable", since: downKnown.since, since_exact: true },
    { host: "npxa01ok01", sev: "ok", statusLabel: "UP", worst: "OK" }
  ],
  { site: "SITEA", report: "Ops monitor", now: NOW_S }
);
assert(pAll.plain.includes("down 3h 12m (since 01 Dec 05:10 CET)"), pAll.plain);

// Path 6: wall-health.js (condToServer -> SAPortalCopy.formatOneServer)
loadJs("wall-health.js");
const healthSrv = sandbox.SAWallHealth._condToServer({
  domain: "net", bucket: "down", sev: "crit", obj: "npxa01rtr01", ip: "192.0.2.30",
  title: "Node unreachable", val_text: "DOWN (3 polls)",
  since: downKnown.since, since_exact: true, detail: "Node status is Down."
}, NOW_S);
const healthPlain = sandbox.SAPortalCopy.formatOneServer(healthSrv, { site: "SITEA", report: "Network & AD health", now: NOW_S }).plain;
assert(healthPlain.includes("down 3h 12m (since 01 Dec 05:10 CET)"), healthPlain);

// 1.148.4 part 2: LastSystemUpTimePollUtc fallback uses 'down about ... (last answered ...)'
const downLup = { status: "down", since: Date.parse("2026-12-01T04:10:00Z") / 1000, since_exact: true, down_since_src: "LastSystemUpTimePollUtc" };
assert.strictEqual(SH.nodeDowntime(downLup, NOW_S), "down about 3h 12m (last answered 01 Dec 05:10 CET)");

// Paths 7 & 8: site-map.js & wall-page.js share-text wiring verified via live nodeDowntime + source check
for (const fname of ["site-map.js", "wall-page.js"]) {
  const src = fs.readFileSync(path.join(STATIC, fname), "utf8");
  assert(src.includes("nodeDowntime"), fname + " missing nodeDowntime integration");
}
console.log("ALL_SHARE_PATHS_OK");
""" % json.dumps(static_dir)
        out = self._run_node(script)
        self.assertIn("ALL_SHARE_PATHS_OK", out)


class TestAddendum1484Part2(unittest.TestCase):
    def test_unassigned_never_shows_question_mark(self):
        # Old names without a svc_ group -> "Unassigned (no SolarWinds svc_ group)" (with or without trailing letters)
        for host in ("naxa01cmv07", "naxa0101", "naxa01-01"):
            r = wall_model.resolve_node_service_site(host, groups=())
            self.assertEqual(r["naming"], "old", host)
            self.assertEqual(len(r["services"]), 1, host)
            svc = r["services"][0]
            self.assertEqual(svc["name"], "Unassigned (no SolarWinds svc_ group)", (host, svc))
            self.assertNotIn("?", svc["name"])
            self.assertNotIn("?", svc["source"])
            self.assertNotIn("?", svc["token"])

        # New names with no service letters -> "Unassigned (no service letters)"
        for host in ("ntxa0101", "npxa01-99"):
            r = wall_model.resolve_node_service_site(host, groups=())
            self.assertEqual(r["naming"], "new", host)
            self.assertEqual(len(r["services"]), 1, host)
            svc = r["services"][0]
            self.assertEqual(svc["name"], "Unassigned (no service letters)", (host, svc))
            self.assertNotIn("?", svc["name"])
            self.assertNotIn("?", svc["source"])
            self.assertNotIn("?", svc["token"])

    def test_services_and_opsboard_strict_priority_sort_unassigned_unknown_last(self):
        now = 1796112000.0
        # Build nodes where Unassigned, Service Unknown, and P3 have DOWN nodes, while P1 and P2 are UP
        fleet = {
            "now": now,
            "feed": {"state": "ok", "asof": now - 10, "late": 180, "stale": 600},
            "valid_until": now + 600,
            "group_by": "groups",
            "groups": [
                {"name": "svc_Zeta_P3", "kind": "g", "i": 0},
                {"name": "svc_Beta_P2", "kind": "g", "i": 1},
                {"name": "svc_Alpha_P1", "kind": "g", "i": 2},
            ],
            "nodes": [
                # [g_idx, name, ip, code, rt, loss, since, exact, why, vm, host_i, vc_i, flags, nid, vc_at, polled, site, model_i, verdict, until]
                [2, "naxa01ap01", "192.0.2.1", "u", 5, 0, 0, 0, "Up", "", -1, -1, "", "1", None, now - 10, "xa01", -1, "up", now + 600],
                [1, "naxa01ap02", "192.0.2.2", "u", 5, 0, 0, 0, "Up", "", -1, -1, "", "2", None, now - 10, "xa01", -1, "up", now + 600],
                [0, "naxa01ap03", "192.0.2.3", "d", -1, 100, now - 300, 1, "Down", "", -1, -1, "", "3", None, now - 10, "xa01", -1, "down", now + 600],
                [-1, "ntxa01foobcmv01", "192.0.2.4", "d", -1, 100, now - 300, 1, "Down", "", -1, -1, "", "4", None, now - 10, "xa01", -1, "down", now + 600],
                [-1, "legacybox01", "192.0.2.5", "d", -1, 100, now - 300, 1, "Down", "", -1, -1, "", "5", None, now - 10, "", -1, "down", now + 600],
            ],
            "all_groups": {
                "names": ["svc_Zeta_P3", "svc_Beta_P2", "svc_Alpha_P1"],
                "by_node": {"1": [2], "2": [1], "3": [0]},
            },
        }
        opts = wall_model.opts_of({
            "service_priority": {"Alpha P1": 1, "Beta P2": 2, "Zeta P3": 3},
        })
        svc_doc = wall_model.build_services_board(fleet, opts, now)
        svc_names = [s["name"] for s in svc_doc["services"]]
        self.assertEqual(svc_names, ["Alpha P1", "Beta P2", "Zeta P3", "Unassigned (foob)", "Service Unknown"])

        ob = wall_model.build_ops_board(fleet, opts, now)
        row_names = [r["name"] for r in ob["rows"]]
        self.assertEqual(row_names, ["Alpha P1", "Beta P2", "Zeta P3", "Unassigned (foob)", "Service Unknown"])

    def test_wall_header_no_view_seg_no_theme_btn_no_strata_metro(self):
        import site_portal as sp
        self.assertEqual(sp.WALL_STYLES, ("lights", "cockpit", "map"))
        self.assertNotIn("wall-styles.js", sp.WALL_STATIC)
        self.assertNotIn("wall-styles.css", sp.WALL_STATIC)
        with open(os.path.join(ROOT, "roles", "site_portal_stack", "files", "static", "wall-page.js"), "r", encoding="utf-8") as fh:
            wp_js = fh.read()
        self.assertNotIn('id: "themeBtn"', wp_js)
        self.assertNotIn("hseg.style", wp_js)
        self.assertNotIn("SAWallStyles", wp_js)
        self.assertFalse(os.path.exists(os.path.join(ROOT, "roles", "site_portal_stack", "files", "static", "wall-styles.js")))
        self.assertFalse(os.path.exists(os.path.join(ROOT, "roles", "site_portal_stack", "files", "static", "wall-styles.css")))


class TestOpsBoard1490(unittest.TestCase):
    """1.149.0: Ops board model, priority sort, area order, alerts split, temperatures, and owner custom property."""

    def test_ops_board_uses_best_host_priority_in_either_order(self):
        now = 1_800_000_000
        nodes = [
            [-1, "app%02d" % pri, "192.0.2.%d" % pri, "u", 5, 0, 0, 0, "Up", "",
             -1, -1, "", str(pri), None, now, "xa01", -1, "up", now + 600]
            for pri in (3, 1)
        ]
        opts = {"service_hosts": {"app03": {"name": "Apps", "pri": 3},
                                  "app01": {"name": "Apps", "pri": 1}}}
        for rows in (nodes, nodes[::-1]):
            board = wall_model.build_ops_board({"nodes": rows}, opts, now)
            self.assertEqual([(r["name"], r["pri"]) for r in board["rows"]], [("Apps", 1)])

    def test_teams_down_report_excludes_ad_controller_from_network(self):
        now = 1_800_000_000
        sync = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 10))
        snap = {"state": "ok", "at": now - 10, "groups_at": now - 10,
                "nodes": [{"NodeID": 1, "Caption": "server01", "IPAddress": "192.0.2.1",
                           "Status": 2, "PercentLoss": 100, "ResponseTime": -1,
                           "StatusDescription": "Node status is Down.", "LastSync": sync}],
                "groups": {"list": [(1, "net_switch", 2)], "members": {"1": [1]}}}
        fleet = wall_fleet.model(snap, None, wall_fleet.opts_of({})[0], now)
        health = {"ad": {"dcs": [{"name": "server01.example.test"}]}}
        result = wall_model.build({}, None, None, {}, None, now, fleet=fleet, health=health)
        down = next(n for n in result["down_summary"]["nodes"] if n["name"] == "server01")
        self.assertNotEqual(down["svc"], "Network equipment")

    def test_sitemap_counts_down_node_classified_by_group(self):
        import wall_health
        now = 1_800_000_000
        snap = {"read_at": now, "groups": {42: ["net_switch"]},
                "nodes": [{"id": 42, "name": "naxa01ap01", "status_code": 2, "last_sync": now}]}
        model = wall_health.build_sitemap(snap, None, {}, None, now,
                                          site_map_coords={"xa01": [39.1, -77.2]})
        site = next(s for s in model["sites"] if s["id"] == "xa01")
        self.assertEqual(site["network_down"], 1)

    def test_area_code_and_order_areas(self):
        self.assertEqual(wall_model.area_code_of("xa01", "country"), "XA")
        self.assertEqual(wall_model.area_code_of("xb02", "country"), "XB")
        self.assertEqual(wall_model.area_code_of("xc01", "country"), "XC")
        self.assertEqual(wall_model.area_code_of("??", "country"), "??")
        self.assertEqual(wall_model.area_code_of("xa01", "site"), "XA01")
        self.assertEqual(wall_model.area_code_of("??", "site"), "??")

        ordered = wall_model.order_areas(
            ["XD", "XA", "XB", "FR", "XC", "??", "BE"],
            site_order=["xa01", "xb02", "xc", "xd"],
            area_mode="country",
        )
        self.assertEqual(ordered, ["XA", "XB", "XC", "XD", "BE", "FR", "??"])

        ordered_sites = wall_model.order_areas(
            ["FR01", "XA01", "DE01", "XB02", "??", "BE01"],
            site_order=["xa01", "xb02", "xc", "xd"],
            area_mode="site",
        )
        self.assertEqual(ordered_sites, ["XA01", "XB02", "BE01", "DE01", "FR01", "??"])

    def test_build_ops_board_priority_sort_stale_safety_alerts_and_owner(self):
        now = 1796112000.0
        fleet = {
            "now": now,
            "feed": {"state": "ok", "asof": now - 10, "late": 180, "stale": 600},
            "valid_until": now + 600,
            "group_by": "groups",
            "groups": [
                {"name": "svc_Zeta_P3", "kind": "g", "i": 0},
                {"name": "svc_Alpha_P2", "kind": "g", "i": 1},
                {"name": "svc_Bravo_P1", "kind": "g", "i": 2},
                {"name": "svc_Alpha_P1", "kind": "g", "i": 3},
            ],
            "nodes": [
                [0, "zzxa01ap01", "192.0.2.1", "d", -1, 100, now - 600, 1, "Down", "", -1, -1, "", "1", None, now - 10, "xa01", -1, "down", now + 600],
                [1, "zzxb02ap02", "192.0.2.2", "w", 150, 10, now - 300, 1, "Warn", "", -1, -1, "", "2", None, now - 10, "xb02", -1, "warn", now + 600],
                [2, "zzfr01ap03", "192.0.2.3", "u", 5, 0, 0, 0, "Up", "", -1, -1, "", "3", None, now - 10, "fr01", -1, "up", now + 600],
                [3, "zzbe01ap04", "192.0.2.4", "u", 5, 0, 0, 0, "Up", "", -1, -1, "", "4", None, now - 10, "be01", -1, "up", now + 600],
                [-1, "legacybox01", "192.0.2.5", "u", 5, 0, 0, 0, "Up", "", -1, -1, "", "5", None, now - 10, "", -1, "up", now + 600],
            ],
            "all_groups": {
                "names": ["svc_Zeta_P3", "svc_Alpha_P2", "svc_Bravo_P1", "svc_Alpha_P1"],
                "by_node": {"1": [0], "2": [1], "3": [2], "4": [3]},
            },
            "node_props": {
                "1": {"owner": "OPS-CORE"},
                "2": {"owner": "SYS-WIN"},
            },
            "alerts": [
                {"id": 1, "node_id": "1", "node_caption": "zzxa01ap01", "entity_type": "Orion.Nodes", "message": "Node down", "triggered_at": now - 1200, "acknowledged": False},
                {"id": 2, "node_id": "2", "node_caption": "zzxb02ap02", "entity_type": "Orion.Nodes", "message": "Packet loss", "triggered_at": now - 900, "acknowledged": False},
                {"id": 3, "node_id": "1", "node_caption": "zzxa01ap01", "entity_type": "Orion.Nodes", "message": "Acked", "triggered_at": now - 1800, "acknowledged": True},
            ],
            "temps": [
                {"node_id": "1", "min": 32.0, "avg": 38.0, "max": 44.0, "unit": "C", "status": "up", "sensor_count": 2},
            ],
        }
        opts = {
            "service_priority": {"Alpha P1": 1, "Bravo P1": 1, "Alpha P2": 2, "Zeta P3": 3},
            "site_order": ["xa01", "xb02"],
            "ops_board_area": "country",
            "ops_board_owner_property": "Owner",
        }
        ob = wall_model.build_ops_board(fleet, opts, now)
        self.assertEqual([a["code"] for a in ob["areas"]], ["XA", "XB", "BE", "FR", "??"])
        self.assertEqual([r["name"] for r in ob["rows"]], ["Alpha P1", "Bravo P1", "Alpha P2", "Service Unknown", "Zeta P3"] if False else ["Alpha P1", "Bravo P1", "Alpha P2", "Zeta P3", "Service Unknown"])
        self.assertEqual([r["pri"] for r in ob["rows"]], [1, 1, 2, 3, 4])
        self.assertEqual(len(ob["alerts"]["node_down"]), 1)
        self.assertEqual(len(ob["alerts"]["other"]), 1)
        self.assertEqual(len(ob["alerts"]["acknowledged"]), 1)
        self.assertEqual(ob["alerts"]["node_down"][0]["owner"], "OPS-CORE")
        self.assertEqual(ob["owners"], ["OPS-CORE", "SYS-WIN"])
        self.assertTrue(ob["alerts_status"]["read"])
        self.assertTrue(ob["temperatures_status"]["read"])
        self.assertEqual(len(ob["temperatures"]), 1)

        # Empty owner_property hides owners
        ob_no_own = wall_model.build_ops_board(fleet, dict(opts, ops_board_owner_property=""), now)
        self.assertEqual(ob_no_own["owner_property"], "")
        self.assertEqual(ob_no_own["owners"], [])
        self.assertEqual(ob_no_own["alerts"]["node_down"][0]["owner"], "")

        # Stale feed -> no green cell
        stale_fleet = dict(fleet, feed={"state": "ok", "asof": now - 900, "late": 180, "stale": 600}, valid_until=now - 10)
        ob_stale = wall_model.build_ops_board(stale_fleet, opts, now)
        for r in ob_stale["rows"]:
            for c in r["cells"].values():
                if c is not None:
                    self.assertNotEqual(c["status"], "up")

        # Unread alerts & temps -> read=False with reason
        unread_fleet = dict(fleet, alerts=None, alerts_why="SWIS alerts query failed", temps=None, temps_why="HardwareHealth absent")
        ob_unread = wall_model.build_ops_board(unread_fleet, opts, now)
        self.assertFalse(ob_unread["alerts_status"]["read"])
        self.assertIn("SWIS alerts query failed", ob_unread["alerts_status"]["why"])
        self.assertEqual(ob_unread["alerts"], {"node_down": [], "other": [], "acknowledged": []})
        self.assertFalse(ob_unread["temperatures_status"]["read"])
        self.assertEqual(ob_unread["temperatures"], [])


@unittest.skipUnless(shutil.which("node"), "no node")
class TestOpsBoardClient1490(unittest.TestCase):
    def run_board_js(self, scenario):
        import subprocess
        script = r"""
const assert = require("node:assert/strict");
const vm = require("node:vm");
const src = require("node:fs").readFileSync(process.argv[1], "utf8");
function makeNode() {
  return {
    children: [], style: {}, setAttribute() {}, addEventListener() {},
    get firstChild() { return this.children[0]; },
    appendChild(child) { this.children.push(child); child.parentNode = this; },
    removeChild(child) { this.children.splice(this.children.indexOf(child), 1); child.parentNode = null; }
  };
}
const document = { createElement: makeNode, createTextNode: String, addEventListener() {}, removeEventListener() {} };
vm.runInNewContext(src.replace(/\}\)\(\);\s*$/, () => process.argv[2] + "\n})();"), {
  window: {}, assert, document, makeNode, console, process
});
"""
        path = os.path.join(FILES, "static", "wall-ops-board.js")
        result = subprocess.run(["node", "-e", script, path, scenario], capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_main_wall_refresh_keeps_existing_poll_timers(self):
        self.run_board_js("""
          const timers = new Map();
          let nextTimer = 0;
          globalThis.setInterval = (fn, delay) => (timers.set(++nextTimer, delay), nextTimer);
          globalThis.clearInterval = id => timers.delete(id);
          globalThis.fetch = () => new Promise(() => {});
          const stage = makeNode(), board = window.SAWallOpsBoard;
          board.render({}, stage);
          const initial = [...timers];
          assert.deepEqual(initial.map(([, delay]) => delay), [30000, 2000]);
          stage.removeChild(stage.firstChild); // wall-page clears the shared stage before refreshing
          board.render({}, stage);
          assert.deepEqual([...timers], initial);
          board.leave();
          assert.equal(timers.size, 0);
        """)

    def test_older_poll_cannot_overwrite_newer_down_response(self):
        self.run_board_js("""
          const pending = [];
          globalThis.fetch = () => new Promise(resolve => pending.push(resolve));
          ST.api = {};
          const older = fetchBoard(), newer = fetchBoard();
          const response = status => ({ok: true, json: () => ({status})});
          pending[1](response("down"));
          newer.then(() => {
            assert.equal(ST.doc.status, "down");
            pending[0](response("up"));
            return older;
          }).then(() => assert.equal(ST.doc.status, "down"))
            .catch(error => { console.error(error); process.exitCode = 1; });
        """)

    def test_temperature_bar_uses_reported_sensor_severity(self):
        self.run_board_js("""
          const panel = buildTempsTable({
            temperatures_status: {read: true},
            temperatures: [{name: "critical", max: 48, status: "down"},
                           {name: "warning", max: 42, status: "warn"},
                           {name: "ok", max: 36, status: "up"}]
          });
          const tbody = panel.children[1].children[1];
          const bars = Array.from(tbody.children, row => row.children[3].children[1].firstChild.className);
          assert.deepEqual(bars, ["ob-t-bar tone-down", "ob-t-bar tone-warn", "ob-t-bar tone-ok"]);
        """)


@unittest.skipUnless(harness.find_browser(), "no headless Chrome/Chromium available")
class TestOpsBoardRenderGates1490(unittest.TestCase):
    """1.149.0: Headless Chrome render gates for ANCC Ops board."""

    def test_ops_board_render_modes_sort_order_drawer_and_nav(self):
        base, stop, fx = harness.start_field_portal()
        self.addCleanup(stop)
        cdp = harness.CdpClient(harness.find_browser(), width=1280, height=900)
        self.addCleanup(cdp.close)

        # 1. Portal home ANCC menu has Ops board and NO Lights
        cdp.go(base + "/portal/")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-nav-dd=\"ancc\"] [data-ancc-view=\"opsboard\"]')", timeout=10))
        self.assertFalse(cdp.js("!!document.querySelector('[data-nav-dd=\"ancc\"] [data-ancc-view=\"lights\"]')"))

        # 2. Ops board wall view loads, tab exists in wall tab bar (NO Lights tab), header has AD panel + Network Coming later + down/not-up counts
        cdp.go(base + "/portal/wall?view=opsboard&freeze=1")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('table.ob-mx tbody tr.ob-mx-row').length > 0", timeout=15))
        time.sleep(0.25)

        info = cdp.js("""(() => {
          const tab = document.querySelector('#anccBar [data-ancc-view="opsboard"]');
          const lightsTab = document.querySelector('#anccBar [data-ancc-view="lights"]');
          const adPanel = document.querySelector('#ob-ad-panel');
          const netLater = document.querySelector('#ob-net-chip[data-ob-net-later="1"]');
          const downChip = document.querySelector('[data-ob-sum="down"]');
          const notUpChip = document.querySelector('[data-ob-sum="not-up"]');
          const rows = Array.from(document.querySelectorAll('table.ob-mx tbody tr.ob-mx-row')).map(tr => ({
            pri: Number(tr.getAttribute('data-pri')),
            svc: tr.getAttribute('data-svc') || ''
          }));
          const areas = Array.from(document.querySelectorAll('table.ob-mx thead th.ob-th-area')).map(th => th.textContent.trim());
          const modeBtns = Array.from(document.querySelectorAll('[data-ob-cells]')).map(b => b.getAttribute('data-ob-cells'));
          const activeMode = document.querySelector('table.ob-mx').getAttribute('data-cells-mode');
          const alertRows = document.querySelectorAll('table.ob-al-tbl tbody tr.ob-al-row').length;
          const tempRows = document.querySelectorAll('table.ob-temp-tbl tbody tr').length;
          const priTexts = Array.from(document.querySelectorAll('.ob-pri-item')).map(e => e.textContent);
          return {
            hasTab: !!tab,
            hasLightsTab: !!lightsTab,
            tabText: tab ? tab.textContent.trim() : '',
            adText: adPanel ? adPanel.textContent.trim() : '',
            adHref: adPanel ? (adPanel.getAttribute('href') || '') : '',
            netLaterText: netLater ? netLater.textContent.trim() : '',
            netLaterDisabled: netLater ? netLater.getAttribute('aria-disabled') : '',
            downChipText: downChip ? downChip.textContent.trim() : '',
            notUpChipText: notUpChip ? notUpChip.textContent.trim() : '',
            rows,
            areas,
            modeBtns,
            activeMode,
            alertRows,
            tempRows,
            priTexts
          };
        })()""")
        self.assertTrue(info["hasTab"])
        self.assertFalse(info["hasLightsTab"])
        self.assertEqual(info["tabText"], "Ops board")
        self.assertIn("AD Health", info["adText"])
        self.assertIn("view=ad", info["adHref"])
        self.assertIn("Coming later", info["netLaterText"])
        self.assertEqual(info["netLaterDisabled"], "true")
        self.assertIn("Down", info["downChipText"])
        self.assertIn("Not up", info["notUpChipText"])
        self.assertEqual(info["modeBtns"], ["squares", "dots", "counts", "hexagons"])
        self.assertEqual(info["activeMode"], "squares")
        self.assertGreater(info["alertRows"], 0)
        self.assertGreater(info["tempRows"], 0)
        self.assertEqual(len(info["priTexts"]), 3)

        # Verify strict priority then A-Z sort
        rows = info["rows"]
        self.assertGreater(len(rows), 10)
        for i in range(1, len(rows)):
            prev_r, cur_r = rows[i - 1], rows[i]
            self.assertLessEqual(prev_r["pri"], cur_r["pri"], (prev_r, cur_r))
            if prev_r["pri"] == cur_r["pri"]:
                p_u = 1 if prev_r["svc"].startswith("Unassigned (") else (2 if prev_r["svc"] == "Service Unknown" else 0)
                c_u = 1 if cur_r["svc"].startswith("Unassigned (") else (2 if cur_r["svc"] == "Service Unknown" else 0)
                self.assertLessEqual((p_u, prev_r["svc"].casefold()), (c_u, cur_r["svc"].casefold()), (prev_r, cur_r))

        # Verify area column order matches order_areas
        cfg_order = ((fx.get("portal_config") or {}).get("wall_opts") or {}).get("site_order") or list(wall_model.DEFAULT_SITE_ORDER)
        expected_areas = wall_model.order_areas(info["areas"], cfg_order, "country")
        self.assertEqual(info["areas"], expected_areas)
        self.assertGreaterEqual(len(info["areas"]), 10)

        # 3. Switch through all 4 Cells modes and check localStorage persistence
        for mode, sel in (("dots", ".ob-dot"), ("counts", ".ob-cnt"), ("hexagons", "svg.ob-hex-svg polygon.ob-hex-poly"), ("squares", ".ob-mk")):
            cdp.js("document.querySelector('[data-ob-cells=%s]').click()" % json.dumps(mode))
            self.assertTrue(cdp.wait_js("document.querySelector('table.ob-mx.mode-%s %s') !== null" % (mode, sel), timeout=5), mode)
            saved = cdp.js("localStorage.getItem('sa.ancc.opsboard.cells')")
            self.assertEqual(saved, mode)

        # Check persistence across reload (with Dots remembered)
        cdp.js("document.querySelector('[data-ob-cells=\"dots\"]').click()")
        time.sleep(0.1)
        cdp.go(base + "/portal/wall?view=opsboard&freeze=1")
        self.assertTrue(cdp.wait_js("document.querySelector('table.ob-mx.mode-dots') !== null", timeout=10))

        # 4. Click a cell -> drawer opens with Close inside and "Open in Services" filtering Services to that service + area
        cell_meta = cdp.js("""(() => {
          const c = document.querySelector('table.ob-mx td.ob-cell.st-down[data-svc]') || document.querySelector('table.ob-mx td.ob-cell[data-svc]');
          if (!c) return null;
          const svc = c.getAttribute('data-svc');
          const area = c.getAttribute('data-area');
          c.click();
          return { svc, area };
        })()""")
        self.assertIsNotNone(cell_meta)
        self.assertTrue(cdp.wait_js("!!document.querySelector('.ob-drawer .ob-drw-close')", timeout=5))
        drw_ok = cdp.js("""(() => {
          const box = document.querySelector('.ob-drawer').getBoundingClientRect();
          const cls = document.querySelector('.ob-drawer .ob-drw-close').getBoundingClientRect();
          const svcBtn = document.querySelector('#ob-drw-open-svc');
          return {
            inside: cls.left >= box.left - 1 && cls.right <= box.right + 1 && cls.top >= box.top - 1 && cls.bottom <= box.bottom + 1,
            closeText: document.querySelector('.ob-drawer .ob-drw-close').textContent.trim(),
            svcBtnText: svcBtn ? svcBtn.textContent.trim() : '',
            nodes: document.querySelectorAll('.ob-drawer .ob-drw-node').length
          };
        })()""")
        self.assertTrue(drw_ok["inside"], drw_ok)
        self.assertEqual(drw_ok["closeText"], "Close")
        self.assertIn("Open in Services", drw_ok["svcBtnText"])
        self.assertGreater(drw_ok["nodes"], 0)

        # Click "Open in Services" -> opens Services filtered to that service + area
        cdp.js("document.querySelector('#ob-drw-open-svc').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.svc-detail-hd .svc-title') && document.querySelectorAll('.svcd-pane').length > 0", timeout=10))
        svc_filtered = cdp.js("""(() => {
          const title = (document.querySelector('.svc-detail-hd .svc-title') || {}).textContent || '';
          const paneSites = Array.from(document.querySelectorAll('.svcd-pane-code')).map(e => e.textContent.trim().toUpperCase());
          return { title: title.trim(), paneSites };
        })()""")
        self.assertEqual(svc_filtered["title"], cell_meta["svc"], svc_filtered)
        area_u = cell_meta["area"].upper()
        for ps in svc_filtered["paneSites"]:
            if area_u == "??":
                self.assertEqual(ps, "??", (area_u, svc_filtered))
            else:
                self.assertTrue(ps == area_u or ps.startswith(area_u), (area_u, svc_filtered))

        # 5. Click AD Health panel on Ops board -> opens AD view
        cdp.go(base + "/portal/wall?view=opsboard&freeze=1")
        self.assertTrue(cdp.wait_js("!!document.querySelector('#ob-ad-panel')", timeout=10))
        cdp.js("document.querySelector('#ob-ad-panel').click()")
        self.assertTrue(cdp.wait_js("!!(document.querySelector('.wh-ttl h1') && document.querySelector('.wh-ttl h1').textContent.includes('Active Directory'))", timeout=10))

        # 6. ?view=lights redirects to Ops board with one-line notice "Lights is now the Ops board"
        cdp.go(base + "/portal/wall?view=lights&freeze=1")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-lights-notice]') && document.querySelectorAll('table.ob-mx tbody tr.ob-mx-row').length > 0", timeout=15))
        n_txt = cdp.js("document.querySelector('[data-lights-notice]').textContent.trim()")
        self.assertIn("Lights is now the Ops board", n_txt)

        # 7. Saved localStorage sa.ancc.view="lights" redirects to Ops board with notice
        cdp.js("localStorage.setItem('sa.ancc.view', 'lights')")
        cdp.go(base + "/portal/wall?freeze=1")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-lights-notice]') && document.querySelectorAll('table.ob-mx tbody tr.ob-mx-row').length > 0", timeout=15))
        n_txt2 = cdp.js("document.querySelector('[data-lights-notice]').textContent.trim()")
        self.assertIn("Lights is now the Ops board", n_txt2)
        self.assertEqual(cdp.js("localStorage.getItem('sa.ancc.view')"), "opsboard")

    def test_ops_board_portal_wall_view_lights_redirect_and_site_mode(self):
        base, stop, fx = harness.start_field_portal(wall_opts_override={"ops_board_area": "site"}, wall_view="lights")
        self.addCleanup(stop)
        cdp = harness.CdpClient(harness.find_browser(), width=1280, height=900)
        self.addCleanup(cdp.close)

        cdp.go(base + "/portal/wall?freeze=1")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-lights-notice]') && document.querySelectorAll('table.ob-mx tbody tr.ob-mx-row').length > 0", timeout=15))
        time.sleep(0.25)
        res = cdp.js("""(() => {
          const notice = (document.querySelector('[data-lights-notice]') || {}).textContent || '';
          const areas = Array.from(document.querySelectorAll('table.ob-mx thead th.ob-th-area')).map(th => th.textContent.trim());
          return { notice: notice.trim(), areas, scrollW: document.documentElement.scrollWidth, innerW: window.innerWidth };
        })()""")
        self.assertIn("Lights is now the Ops board", res["notice"])
        self.assertLessEqual(res["scrollW"], 1280)
        cfg_order = ((fx.get("portal_config") or {}).get("wall_opts") or {}).get("site_order") or list(wall_model.DEFAULT_SITE_ORDER)
        self.assertEqual(res["areas"], wall_model.order_areas(res["areas"], cfg_order, "site"))
        # Site mode has per-site 4-char codes like XA01 / XB02
        self.assertTrue(any(len(a) == 4 for a in res["areas"]), res["areas"])

        # Also check 800px width in site mode has zero side scroll
        cdp.set_viewport(800, 900)
        time.sleep(0.2)
        sw800 = cdp.js("document.documentElement.scrollWidth")
        self.assertLessEqual(sw800, 800)

    def test_ops_board_swis_alert_failure_shows_not_read(self):
        base, stop, _fx = harness.start_field_portal(fail_alerts=True)
        self.addCleanup(stop)
        cdp = harness.CdpClient(harness.find_browser(), width=1280, height=900)
        self.addCleanup(cdp.close)

        cdp.go(base + "/portal/wall?view=opsboard&freeze=1")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('table.ob-mx tbody tr.ob-mx-row').length > 0", timeout=15))
        time.sleep(0.2)
        res = cdp.js("""(() => {
          const tables = Array.from(document.querySelectorAll('[data-ob-alert-table]'));
          return tables.map(t => ({
            key: t.getAttribute('data-ob-alert-table'),
            fakeRows: t.querySelectorAll('tr.ob-al-row').length,
            text: t.innerText.toLowerCase()
          }));
        })()""")
        self.assertEqual(len(res), 3)
        for t in res:
            self.assertEqual(t["fakeRows"], 0, t)
            self.assertIn("not read", t["text"], t)

    def test_network_equipment_across_services_opsboard_and_monitor(self):
        import urllib.request
        base, stop, fx = harness.start_field_portal()
        self.addCleanup(stop)
        pc = fx["portal_config"]
        vm_sw = pc["vm_as_switch"]
        ad_fw = pc["ad_as_firewall"]
        maybe_list = pc["maybe_network_nodes"]

        def _get_json(path):
            req = urllib.request.Request(base + path, headers={"X-Remote-User": harness.DN})
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read().decode("utf-8"))

        # 1. API invariants across Services, Ops board, Ops monitor, Site map
        svcs = _get_json("/portal/api/wall/services")
        ob = _get_json("/portal/api/wall/ops-board")
        fl = _get_json("/portal/api/wall/fleet")
        sm = _get_json("/portal/api/sitemap")

        svc_names = {n["name"] for s in svcs["services"] for n in s["nodes"]}
        net_names = {n["name"] for n in svcs["network"]["nodes"]}
        self.assertEqual(len(net_names), 120)
        self.assertFalse(svc_names & net_names, "Network equipment leaked into services!")
        self.assertIn(vm_sw, svc_names)
        self.assertNotIn(vm_sw, net_names)
        vm_sw_node = next(n for s in svcs["services"] for n in s["nodes"] if n["name"] == vm_sw)
        self.assertTrue(vm_sw_node["is_vm"], vm_sw_node)
        self.assertIn(ad_fw, svc_names)
        self.assertNotIn(ad_fw, net_names)
        self.assertEqual({m["name"] for m in svcs["maybe_network"]}, set(maybe_list))
        self.assertGreaterEqual(len(svcs["network"]["classes"]), 7)

        # Ops board & Ops monitor agree with Services
        self.assertEqual({n["name"] for n in ob["network_equipment"]["nodes"]}, net_names)
        self.assertFalse({n["name"] for n in ob["nodes"]} & net_names)
        self.assertEqual({n["name"] for n in fl["network_equipment"]["nodes"]}, net_names)
        self.assertGreater(sum(s.get("network_nodes", 0) for s in sm["all_sites"]), 100)

        # 2. Browser checks: collapsed by default, class chips, drawer reasons, Maybe network
        cdp = harness.CdpClient(harness.find_browser(), width=1280, height=900)
        self.addCleanup(cdp.close)

        # Services view
        cdp.go(base + "/portal/wall?view=services&freeze=1")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-net-group] .svc-net-toggle')", timeout=15))
        s_init = cdp.js("""(() => ({
          expanded: document.querySelector('.svc-net-toggle').getAttribute('aria-expanded'),
          chips: document.querySelectorAll('.svc-net-chip').length,
          maybe: !!document.querySelector('[data-maybe-network]')
        }))()""")
        self.assertEqual(s_init["expanded"], "false")
        self.assertGreaterEqual(s_init["chips"], 7)
        self.assertTrue(s_init["maybe"])
        cdp.js("document.querySelector('.svc-net-toggle').click()")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.svc-net-cls').length >= 7", timeout=5))
        cdp.js("document.querySelector('.svc-net-cls .svc-tile').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.svc-modal .svc-net-reason')", timeout=5))
        s_reason = cdp.js("document.querySelector('.svc-modal .svc-net-reason').textContent")
        self.assertIn("classified as network equipment:", s_reason)

        # Ops board view
        cdp.go(base + "/portal/wall?view=opsboard&freeze=1")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-ob-net-toggle]')", timeout=15))
        ob_init = cdp.js("""(() => ({
          expanded: document.querySelector('[data-ob-net-toggle]').getAttribute('aria-expanded'),
          chips: document.querySelectorAll('[data-ob-net-class]').length,
          maybe: !!document.querySelector('[data-maybe-network]')
        }))()""")
        self.assertEqual(ob_init["expanded"], "false")
        self.assertGreaterEqual(ob_init["chips"], 7)
        self.assertTrue(ob_init["maybe"])
        cdp.js("document.querySelector('[data-ob-net-class]').click()")
        self.assertTrue(cdp.wait_js("!!document.querySelector('.ob-drawer .ob-drw-net-cls')", timeout=5))
        ob_reason = cdp.js("document.querySelector('.ob-drawer .ob-drw-net-cls').textContent")
        self.assertIn("classified as network equipment:", ob_reason)

        # Ops monitor view
        cdp.go(base + "/portal/wall?view=monitor&freeze=1")
        self.assertTrue(cdp.wait_js("!!document.querySelector('[data-fl-net-toggle]')", timeout=15))
        fl_exp = cdp.js("document.querySelector('[data-fl-net-toggle]').getAttribute('aria-expanded')")
        self.assertEqual(fl_exp, "false")
        cdp.js("document.querySelector('[data-fl-net-toggle]').click()")
        self.assertTrue(cdp.wait_js("document.querySelectorAll('.fl-net-cls-card').length >= 7", timeout=5))


class TestFeedback1484i(unittest.TestCase):
    """1.148.4 feedback: VI/NetApp/CRFS tokens, portal_wall_service_hosts, strict P1-P3 sorting per view, AD site DC drawers."""

    STATIC_DIR = os.path.join(ROOT, "roles", "site_portal_stack", "files", "static")

    def _run_node(self, script):
        import subprocess
        res = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
        if res.returncode != 0:
            self.fail("Node test failed (rc=%d):\nSTDOUT:\n%s\nSTDERR:\n%s" % (res.returncode, res.stdout, res.stderr))
        return res.stdout

    def test_vmp_vcv_esxi_vcenter_land_in_virtual_infrastructure_never_vms(self):
        import datetime as _dt
        now = 1_800_000_000
        sync = _dt.datetime.fromtimestamp(now - 15, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        snap = {
            "state": "ok", "at": now - 10, "groups_at": now - 10,
            "nodes": [
                {"NodeID": 1, "Caption": "npxa01vmp01", "DNS": "npxa01vmp01.example.test", "IPAddress": "192.0.2.11", "Status": 1, "ResponseTime": 2, "PercentLoss": 0, "UnManaged": False, "StatusDescription": "Node status is Up.", "Vendor": "VMware", "MachineType": "VMware Virtual Platform", "LastSync": sync},
                {"NodeID": 2, "Caption": "npxa01vcv01", "DNS": "npxa01vcv01.example.test", "IPAddress": "192.0.2.12", "Status": 1, "ResponseTime": 2, "PercentLoss": 0, "UnManaged": False, "StatusDescription": "Node status is Up.", "Vendor": "VMware", "MachineType": "VMware Virtual Platform", "LastSync": sync},
                {"NodeID": 3, "Caption": "hv01.example.test", "DNS": "hv01.example.test", "IPAddress": "192.0.2.13", "Status": 1, "ResponseTime": 2, "PercentLoss": 0, "UnManaged": False, "StatusDescription": "Node status is Up.", "Vendor": "Dell Inc.", "MachineType": "PowerEdge", "LastSync": sync},
                {"NodeID": 4, "Caption": "npxa01dsc01", "DNS": "npxa01dsc01.example.test", "IPAddress": "192.0.2.14", "Status": 1, "ResponseTime": 2, "PercentLoss": 0, "UnManaged": False, "StatusDescription": "Node status is Up.", "Vendor": "NetApp", "MachineType": "ONTAP", "LastSync": sync},
                {"NodeID": 5, "Caption": "npxa01crfs01", "DNS": "npxa01crfs01.example.test", "IPAddress": "192.0.2.15", "Status": 1, "ResponseTime": 2, "PercentLoss": 0, "UnManaged": False, "StatusDescription": "Node status is Up.", "Vendor": "Linux", "MachineType": "VMware Virtual Platform", "LastSync": sync},
            ],
            "groups": {"list": [(10, "svc_Core", 1)], "members": {"3": [10]}},
        }
        view = {
            "sources": {
                "vcenter:npxa01vcv01.example.test": {
                    "kind": "vcenter", "name": "npxa01vcv01.example.test", "state": "ok", "at": now - 10,
                    "snap": {
                        "hosts": [{"name": "hv01.example.test", "state": "connected"}],
                        "vms": [
                            {"id": "vm-vcv", "name": "npxa01vcv01", "guest": "npxa01vcv01.example.test", "ip": ["192.0.2.12"], "host": "hv01.example.test", "power": "poweredOn"},
                            {"id": "vm-crfs", "name": "npxa01crfs01", "guest": "npxa01crfs01.example.test", "ip": ["192.0.2.15"], "host": "hv01.example.test", "power": "poweredOn"},
                        ],
                    },
                }
            },
            "history": {},
        }
        fo, _ = wall_fleet.opts_of({"group_by": "groups"})
        fleet = wall_fleet.model(snap, view, fo, now)
        # vcv and vmp and hv01 (ESXi host) are NEVER matched as VMs or emitted as vCenter-only
        self.assertEqual(fleet["cmp"]["matched"], 1)
        self.assertEqual(fleet["cmp"]["not_in_vc"], 0)
        self.assertEqual(fleet["cmp"]["vc_only"], 0)
        board = wall_model.build_services_board(fleet, {}, now)
        by_svc = {s["name"]: s for s in board["services"]}
        self.assertIn("Virtual Infrastructure", by_svc)
        self.assertEqual(by_svc["Virtual Infrastructure"]["pri"], 1)
        vi_nodes = {n["name"]: n for n in by_svc["Virtual Infrastructure"]["nodes"]}
        for nm in ("npxa01vmp01", "npxa01vcv01", "hv01.example.test"):
            self.assertIn(nm, vi_nodes)
            self.assertFalse(vi_nodes[nm]["is_vm"], nm)
            self.assertTrue(vi_nodes[nm]["is_infra"], nm)
            self.assertEqual(vi_nodes[nm]["vm"], "", nm)
        self.assertIn("NetApp", by_svc)
        self.assertEqual(by_svc["NetApp"]["pri"], 1)
        self.assertIn("CRFS", by_svc)
        self.assertEqual(by_svc["CRFS"]["pri"], 3)
        self.assertTrue(by_svc["CRFS"]["nodes"][0]["is_vm"])

    def test_service_hosts_first_case_insensitive_specificity_and_drawer_tags(self):
        sh = {
            "*xa01*": "Broad Catch",
            "*XA01CMV07*": "STIG Manager",
            "naxa01cmv07": {"name": "Exact STIG Manager", "pri": 2},
            "*xa01ansb*": {"name": "Custom Override", "pri": 1},
            "****a*": "Weak Stars",
            "*ab*": {"name": "Specific AB", "pri": 2},
        }
        # Exact match beats wildcard glob (case-insensitive) and beats svc_ group
        r_exact = wall_model.resolve_node_service_site("NAXA01CMV07.example.test", groups=("svc_Other",), service_hosts=sh)
        self.assertEqual(r_exact["services"][0]["name"], "Exact STIG Manager")
        self.assertEqual(r_exact["services"][0]["pri"], 2)
        self.assertEqual(r_exact["services"][0]["source_kind"], "service_hosts")
        self.assertEqual(r_exact["services"][0]["source_tag"], "from portal_wall_service_hosts")

        # Longer/more specific wildcard beats broader wildcard (case-insensitive)
        r_glob = wall_model.resolve_node_service_site("nbxa01cmv07", groups=("svc_Other",), service_hosts=sh)
        self.assertEqual(r_glob["services"][0]["name"], "STIG Manager")
        self.assertEqual(r_glob["services"][0]["pri"], 3)
        self.assertEqual(r_glob["services"][0]["source_tag"], "from portal_wall_service_hosts")

        # Checked FIRST: overrides new-style name token (ansb -> Ansible)
        r_override = wall_model.resolve_node_service_site("ntxa01ansbcmv01", service_hosts=sh)
        self.assertEqual(r_override["services"][0]["name"], "Custom Override")
        self.assertEqual(r_override["services"][0]["pri"], 1)
        self.assertEqual(r_override["services"][0]["source_tag"], "from portal_wall_service_hosts")

        # Specificity: more literal chars beats many '*' wildcards
        r_spec = wall_model.resolve_node_service_site("zzab01", service_hosts=sh)
        self.assertEqual(r_spec["services"][0]["name"], "Specific AB")

        # String form matching a known service name inherits its pri from DEFAULT_SERVICE_NAMES
        r_inherit = wall_model.resolve_node_service_site("naxa01dc01", service_hosts={"*xa01dc01*": "Active Directory"})
        self.assertEqual(r_inherit["services"][0]["name"], "Active Directory")
        self.assertEqual(r_inherit["services"][0]["pri"], 1)
        self.assertEqual(r_inherit["services"][0]["source_tag"], "from portal_wall_service_hosts")

        # Verify drawer tag propagates into Services and the Ops board
        now = 1_800_000_000.0
        fleet = {
            "now": now,
            "feed": {"state": "ok", "asof": now - 10, "late": 180, "stale": 600},
            "valid_until": now + 600,
            "group_by": "groups",
            "groups": [["svc_Other", "g", "u"]],
            "nodes": [
                [0, "naxa01cmv07", "192.0.2.7", "u", 5, 0, 0, 0, "Up", "", -1, -1, "", "7", [], now - 10, "", -1, "up", now + 600],
            ],
            "all_groups": {"names": ["svc_Other"], "by_node": {"7": [0]}},
        }
        opts = wall_model.opts_of({"service_hosts": {"*xa01cmv07*": "STIG Manager"}})
        sb = wall_model.build_services_board(fleet, opts, now)
        self.assertEqual(sb["services"][0]["name"], "STIG Manager")
        self.assertEqual(sb["services"][0]["nodes"][0]["source_tag"], "from portal_wall_service_hosts")
        self.assertEqual(sb["services"][0]["nodes"][0]["source_kind"], "service_hosts")
        ob = wall_model.build_ops_board(fleet, dict(opts, ops_board_area="site"), now)
        cell_node = ob["rows"][0]["cells"]["XA01"]["nodes"][0]
        self.assertEqual(cell_node["source_tag"], "from portal_wall_service_hosts")
        self.assertEqual(cell_node["source_kind"], "service_hosts")

    def test_strict_p1_p2_p3_sorting_across_all_views_pickers_and_teams_share(self):
        # Verify strict P1 -> P2 -> P3 across views. Within a priority, the Ops board
        # uses name order, and Services, monitor, pickers and shares use worst state first.
        # 1) Services (wall_model + wall-services.js)
        # 2) Ops board rows (wall_model + wall-ops-board.js)
        # 3) Ops monitor swimlanes (wall-fleet.js downGroups, foldGroups, spotOrder)
        # 4) Service pickers (wall-services.js svcd-picker)
        # 5) Teams share (wall-services.js shareNodesToTeams, wall-fleet.js sortShareRows, wall_model.build_down_summary)
        now = 1_800_000_000.0
        fleet = {
            "now": now,
            "feed": {"state": "ok", "asof": now - 10, "late": 180, "stale": 600},
            "valid_until": now + 600,
            "group_by": "groups",
            "groups": [],
            "nodes": [
                # P3 DOWN (CRFS) - must sort AFTER P1 UP and P2 WARN/UP
                [0, "npxa01crfs01", "192.0.2.31", "d", -1, 100, now - 600, 1, "Down", "", -1, -1, "", "31", [], now - 10, "", -1, "down", now + 600],
                # P2 DOWN (Ansible) and P2 UP (ACAS) -> Ansible before ACAS, both after P1
                [0, "npxa01ansbcmv01", "192.0.2.21", "d", -1, 100, now - 500, 1, "Down", "", -1, -1, "", "21", [], now - 10, "", -1, "down", now + 600],
                [0, "npxa01acascmv01", "192.0.2.22", "u", 5, 0, 0, 0, "Up", "", -1, -1, "", "22", [], now - 10, "", -1, "up", now + 600],
                # P1 UP (Active Directory), P1 WARN (Database), P1 DOWN (NetApp) -> NetApp, Database, Active Directory
                [0, "npxa01adircmv01", "192.0.2.11", "u", 5, 0, 0, 0, "Up", "", -1, -1, "", "11", [], now - 10, "", -1, "up", now + 600],
                [0, "npxa01dbsecmv01", "192.0.2.12", "w", 20, 5, now - 200, 1, "Warn", "", -1, -1, "", "12", [], now - 10, "", -1, "warn", now + 600],
                [0, "npxa01dsc01", "192.0.2.13", "d", -1, 100, now - 100, 1, "Down", "", -1, -1, "", "13", [], now - 10, "", -1, "down", now + 600],
                # P1 UP tie-break A-Z: Virtual Infrastructure after Active Directory
                [0, "npxa01vmp01", "192.0.2.14", "u", 5, 0, 0, 0, "Up", "", -1, -1, "", "14", [], now - 10, "", -1, "up", now + 600],
            ],
            "all_groups": {"names": [], "by_node": {}},
        }
        expected_order = [
            "NetApp",                  # P1 down
            "Database",                # P1 warn
            "Active Directory",        # P1 up (A before V)
            "Virtual Infrastructure",  # P1 up
            "Ansible",                 # P2 down
            "ACAS",                    # P2 up
            "CRFS",                    # P3 down
        ]
        sb = wall_model.build_services_board(fleet, {}, now)
        self.assertEqual([s["name"] for s in sb["services"]], expected_order)

        ob = wall_model.build_ops_board(fleet, {}, now)
        self.assertEqual([r["name"] for r in ob["rows"]], [
            "Active Directory", "Database", "NetApp", "Virtual Infrastructure",
            "ACAS", "Ansible", "CRFS",
        ])

        ds = wall_model.build_down_summary({}, fleet, None, now, {})
        self.assertEqual([n["svc"] for n in ds["nodes"]], ["NetApp", "Ansible", "CRFS"])

        # JS verification across Services, Picker, Ops monitor swimlanes, and Teams share
        import json as _json
        js_code = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const staticDir = %s;
        const sbData = %s;
        const expected = %s;
        // Shuffle services to verify client-side sorting enforces P1->P2->P3->worst->name
        const shuffled = Object.assign({}, sbData, {services: sbData.services.slice().reverse()});

        function mkEl(tag, cls, kids, attrs) {
          const obj = {
            tagName: String(tag || "div").toUpperCase(), className: cls || "", style: {}, attrs: Object.assign({}, attrs || {}),
            children: [], textContent: "", value: "", selected: false,
            setAttribute(k, v) { this.attrs[k] = String(v); },
            getAttribute(k) { return this.attrs[k] || null; },
            appendChild(c) { if (c != null) this.children.push(c); return c; },
            removeChild(c) { const i = this.children.indexOf(c); if (i >= 0) this.children.splice(i, 1); },
            get firstChild() { return this.children[0] || null; },
            classList: { add(){}, remove(){}, toggle(){}, contains(){ return false; } },
            addEventListener(){}, querySelector(){ return null; }, querySelectorAll(){ return []; },
            focus(){}
          };
          if (typeof kids === "string") obj.textContent = kids;
          else if (Array.isArray(kids)) kids.forEach(c => { if (c != null) obj.children.push(c); });
          return obj;
        }
        function collectText(node, clsMatch, out) {
          if (!node || typeof node !== "object") return;
          if (clsMatch && String(node.className || "").split(/\s+/).includes(clsMatch)) {
            out.push(node.textContent || (node.children || []).filter(x => typeof x === "string").join(""));
          }
          (node.children || []).forEach(c => collectText(c, clsMatch, out));
        }

        // 1 & 4 & 5a: wall-services.js (Services board, Picker, Teams share, and portal_wall_service_hosts drawer tag)
        let sharedPlain = "";
        const docSvc = {
          createElement(t) { return mkEl(t); },
          createTextNode(s) { return String(s); },
          body: mkEl("body"),
          getElementById() { return null; },
          addEventListener(){},
        };
        const freshStub = {
          isBoardStale: () => false,
          normStatus: (s) => String(s || "stale").toLowerCase(),
          memberStatus: (n, nowMs, opts) => (opts && opts.boardStale ? "stale" : String((n && n.status) || "stale")),
          evaluateMembers: (nodes, nowMs, opts) => {
            const c = {up: 0, warn: 0, down: 0, stale: 0, unmgd: 0, gray: 0, total: (nodes || []).length};
            (nodes || []).forEach(n => {
              const st = opts && opts.boardStale ? "stale" : String((n && n.status) || "stale");
              if (st === "down") c.down++; else if (st === "warn") c.warn++; else if (st === "up") c.up++; else if (st === "unmgd") { c.unmgd++; c.gray++; } else c.stale++;
            });
            return {status: c.down ? "down" : c.warn ? "warn" : c.stale ? "stale" : c.up ? "up" : "gray", counts: c};
          },
        };
        const ctxSvc = {
          window: {
            SAPortalCopy: {
              createFeedbackBar: () => mkEl("div"),
              shareToTeams: (o) => { sharedPlain = o.plain || ""; },
            },
            SAWallShare: null,
            SAWallFresh: freshStub,
          },
          document: docSvc, location: {origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/wall?view=services"},
          navigator: {}, performance: {now: () => 1000}, setTimeout, clearTimeout, setInterval(){}, clearInterval(){},
          localStorage: {getItem(){ return null; }, setItem(){}},
          console, Date, Math, Object, Array, String, Number, RegExp, JSON, Promise,
          fetch: () => Promise.resolve({status: 200, json: () => Promise.resolve(shuffled)}),
        };
        ctxSvc.window.document = docSvc;
        vm.createContext(ctxSvc);
        const svcCode = fs.readFileSync(staticDir + "/wall-services.js", "utf8");
        vm.runInContext(svcCode.replace(/\}\)\(\);\s*$/, () => `
          ST.data = shuffled;
          window._testSvc = {
            sortServicesList,
            shareNodesToTeams,
            openNodeModal,
            renderPicker(d) {
              ST.root = mkEl("div"); ST.data = d; ST.focusService = d.services[0].id;
              renderServicePage(d.services[0], d, false);
              return ST.root;
            }
          };
        })();`), Object.assign(ctxSvc, {shuffled, mkEl}));
        // Services sort check
        const sortedSvc = ctxSvc.window._testSvc.sortServicesList(shuffled.services, false).map(s => s.name);
        assert.deepStrictEqual(sortedSvc, expected, "Services sort mismatch: " + JSON.stringify(sortedSvc));
        // Drawer tag check for portal_wall_service_hosts in wall-services.js openNodeModal
        ctxSvc.window._testSvc.openNodeModal({key: "sm:1", name: "naxa01cmv07", svcName: "STIG Manager", site: "xa01", status: "up", source_kind: "service_hosts", source_tag: "from portal_wall_service_hosts", service_host_glob: "*xa01cmv07*"}, null);
        assert(JSON.stringify(docSvc.body).includes("from portal_wall_service_hosts"), "wall-services openNodeModal missing portal_wall_service_hosts tag");
        // Picker option order check
        const pickerRoot = ctxSvc.window._testSvc.renderPicker(shuffled);
        const findSel = (n) => {
          if (!n || typeof n !== "object") return null;
          if (n.className === "svcd-picker") return n;
          for (const c of (n.children || [])) { const r = findSel(c); if (r) return r; }
          return null;
        };
        const pickerEl = findSel(pickerRoot);
        assert(pickerEl, "svcd-picker not found");
        const pickerOrder = pickerEl.children.map(o => String((o.children || []).join("") || o.textContent || "").replace(/\s*\(\d+\)$/, ""));
        assert.deepStrictEqual(pickerOrder, expected, "Picker order mismatch: " + JSON.stringify(pickerOrder));
        // Services Teams share sort check (P3 down + P2 down + P1 up/warn/down)
        const allNodes = shuffled.services.reduce((a, s) => a.concat(s.nodes), []);
        ctxSvc.window._testSvc.shareNodesToTeams({title: "Selected", subtitle: "Test", nodes: allNodes, stale: false});
        const shareLines = sharedPlain.split("\n").filter(l => l.startsWith("- "));
        const shareNames = shareLines.map(l => (l.match(/\b(npxa01[a-z0-9]+)\b/) || [])[1]);
        assert.deepStrictEqual(shareNames, ["npxa01dsc01", "npxa01dbsecmv01", "npxa01adircmv01", "npxa01vmp01", "npxa01ansbcmv01", "npxa01acascmv01", "npxa01crfs01"], "Services Teams share order mismatch: " + JSON.stringify(shareNames));

        // 3 & 5b: wall-fleet.js (Ops monitor swimlanes downGroups, foldGroups, spotOrder, sortShareRows)
        const fleetData = {
          now: sbData.now, boot: 1, seq: 1, seconds: 60, late: 180, stale: 600, group_by: "groups",
          feed: {state: "ok", asof: sbData.now - 10, late: 180, stale: 600},
          verdict: {valid_until: sbData.now + 600},
          groups: [["Workloads (no group)", "n", ""]], hosts: [], models: [], vcs: [],
          nodes: allNodes.map((n, idx) => [0, n.name, n.ip, n.status === "down" ? "d" : n.status === "warn" ? "w" : "u", 5, 0, n.since || 0, 1, n.why, "", -1, -1, "", n.nid, [], sbData.now - 10, "", -1, n.status, sbData.now + 600]),
          resolved_services: shuffled,
        };
        const apiF = {
          S: {area: "monitor"}, h: mkEl, add(e, kids) { (Array.isArray(kids) ? kids : [kids]).forEach(c => c && e.appendChild(c)); return e; },
          NOW: () => sbData.now * 1000, W: () => ({}), feed: () => null, unreach: () => false,
          dur: String, styleName: () => "", zoneName: () => "UTC", hm: String, hms: String, ago: String, word: (s, w) => w,
          nowList: () => [], src: "/api/wall"
        };
        const ctxFl = {
          window: {}, document: {getElementById: () => null}, location: {origin: "https://portal.example.mil"},
          performance: {now: () => sbData.now * 1000}, setInterval(){}, setTimeout, clearTimeout, requestAnimationFrame(){},
          console, Date, Math, Object, Array, String, Number, RegExp, JSON,
        };
        vm.createContext(ctxFl);
        const flCode = fs.readFileSync(staticDir + "/wall-fleet.js", "utf8");
        vm.runInContext(flCode.replace(/\}\)\(\);\s*$/, () => `
          A = apiF; F = adapt(fleetData); P = {svc: mkEl("div"), ctxBar: mkEl("div"), ov: mkEl("div")};
          services();
          window._flOut = {
            svcDom: P.svc,
            spot: spotOrder().map(g => g.label || g.name),
            shareRows: sortShareRows(F.nodes.map(share)).map(r => r.svc),
          };
        })();`), Object.assign(ctxFl, {apiF, fleetData, mkEl}));
        // Spotlight order is strictly P1 -> P2 -> P3 -> worst -> name
        assert.deepStrictEqual(Array.from(ctxFl.window._flOut.spot), expected, "Monitor spotOrder mismatch: " + JSON.stringify(ctxFl.window._flOut.spot));
        // Monitor down swimlanes strictly P1 -> P2 -> P3
        const downCards = [];
        const foldRows = [];
        function walkFl(n) {
          if (!n || typeof n !== "object") return;
          if (String(n.className || "").includes("fl-dcard-nm-row")) {
            const b = (n.children || []).find(c => c && c.tagName === "B");
            if (b) downCards.push((b.children || [])[0] || b.textContent);
          }
          if (String(n.className || "").includes("fl-fold-name")) {
            foldRows.push((n.children || [])[0] || n.textContent);
          }
          (n.children || []).forEach(walkFl);
        }
        walkFl(ctxFl.window._flOut.svcDom);
        assert.deepStrictEqual(downCards, ["NetApp", "Ansible", "CRFS"], "Monitor down swimlanes order mismatch: " + JSON.stringify(downCards));
        assert.deepStrictEqual(foldRows, ["Database", "Active Directory", "Virtual Infrastructure", "ACAS"], "Monitor fold rows order mismatch: " + JSON.stringify(foldRows));
        // Monitor Teams share rows strictly P1 -> P2 -> P3 -> worst -> name
        assert.deepStrictEqual(Array.from(ctxFl.window._flOut.shareRows), expected, "Monitor Teams share order mismatch: " + JSON.stringify(ctxFl.window._flOut.shareRows));
        console.log("ALL_SORT_OK");
        """ % (_json.dumps(self.STATIC_DIR), _json.dumps(sb), _json.dumps(expected_order))
        out = self._run_node(js_code)
        self.assertIn("ALL_SORT_OK", out)

    def test_ad_site_callouts_and_grid_headers_open_accessible_dc_drawer(self):
        # Verify CSS visible cues (cursor + hover) in both ad-page.css and wall-health.css
        for css_name, callout_cls, hdr_cls in (
            ("ad-page.css", ".adp-callout", ".adp-mx-site-btn"),
            ("wall-health.css", ".ad-callout", ".ad-mx-site-btn"),
        ):
            with open(os.path.join(self.STATIC_DIR, css_name), "r", encoding="utf-8") as fh:
                css = fh.read()
            self.assertIn(callout_cls + "{cursor:pointer}", css, css_name)
            self.assertIn(callout_cls + ":hover", css, css_name)
            self.assertIn(hdr_cls + "{", css, css_name)
            self.assertIn("cursor:pointer", css, css_name)
            self.assertIn(hdr_cls + ":hover", css, css_name)

        # Verify wall-health.js click + keyboard on callout & grid header opens site DC drawer with name, state, last repl, lag, failing partners & Close inside
        js_code = r"""
        const fs = require("fs"), vm = require("vm"), assert = require("assert");
        const staticDir = %s;
        function mkNode(tag) {
          const listeners = {};
          const el = {
            tagName: String(tag || "div").toUpperCase(),
            className: "", attrs: {}, dataset: {}, style: {}, children: [], textContent: "", isConnected: true,
            focused: false,
            setAttribute(k, v) { this.attrs[k] = String(v); if (k === "class") this.className = String(v); if (k === "id") this.id = String(v); },
            getAttribute(k) { return k === "class" ? this.className : (this.attrs[k] ?? null); },
            appendChild(c) { if (c != null) { this.children.push(c); c.parentNode = this; } return c; },
            append(...args) { args.forEach(c => this.appendChild(typeof c === "string" ? {textContent: c, children: []} : c)); },
            removeChild(c) { const i = this.children.indexOf(c); if (i >= 0) this.children.splice(i, 1); },
            replaceChildren(...args) { this.children = []; this.append(...args); },
            get firstChild() { return this.children[0] || null; },
            classList: {
              set: new Set(),
              add(c) { this.set.add(c); }, remove(c) { this.set.delete(c); },
              contains(c) { return this.set.has(c); }, toggle(c, on) { if (on) this.set.add(c); else this.set.delete(c); }
            },
            addEventListener(ev, fn) { (listeners[ev] = listeners[ev] || []).push(fn); },
            dispatch(ev, eObj) { (listeners[ev] || []).forEach(fn => fn(eObj || {target: el, preventDefault(){}})); },
            focus() { this.focused = true; },
            querySelectorAll() { return []; }, querySelector(sel) { return findAll(this, x => x.tagName === String(sel || "").toUpperCase())[0] || null; },
          };
          return el;
        }
        function allText(n) {
          if (!n) return "";
          if (typeof n === "string") return n;
          return (n.textContent || "") + " " + (n.children || []).map(allText).join(" ");
        }
        function findAll(n, pred, out) {
          out = out || [];
          if (!n || typeof n !== "object") return out;
          if (pred(n)) out.push(n);
          (n.children || []).forEach(c => findAll(c, pred, out));
          return out;
        }
        const docListeners = {};
        const body = mkNode("body");
        const doc = {
          body, documentElement: mkNode("html"), activeElement: null,
          createElement: mkNode, createElementNS: (_, t) => mkNode(t),
          createTextNode: (s) => ({textContent: String(s), children: []}),
          getElementById(id) { return findAll(body, x => x.id === id)[0] || null; },
          addEventListener(ev, fn) { (docListeners[ev] = docListeners[ev] || []).push(fn); },
          dispatchDoc(ev, eObj) { (docListeners[ev] || []).forEach(fn => fn(eObj)); },
        };
        const adDoc = {
          now: 1800000000, zone: "UTC", enclave: "TEST",
          feeds: [{id: "adjob", name: "AD health", state: "ok", fresh: "ok", asof: 1799999900, late: 5400, stale: 10800}],
          kpis: [], conds: [], suppressed: [], sites: [], trends: [], links: {},
          ad: {
            read: true,
            sites: [
              {code: "xa01", label: "XA01", dc_count: 2, read_count: 2, repl_read_count: 2, dcs: ["dc01.corp.example.mil", "dc02.corp.example.mil"], worst: "crit", max_lag_min: 180, placed: true, lat: 50.1, lon: 8.7},
              {code: "xb02", label: "XB02", dc_count: 1, read_count: 1, repl_read_count: 1, dcs: ["dc03.corp.example.mil"], worst: "ok", max_lag_min: 12, placed: true, lat: 41.9, lon: 12.5},
            ],
            dcs: [
              {id: "dc01.corp.example.mil", name: "dc01.corp.example.mil", short: "dc01", site: "xa01", read: true, repl_read: true, status: "ok", worst: ""},
              {id: "dc02.corp.example.mil", name: "dc02.corp.example.mil", short: "dc02", site: "xa01", read: true, repl_read: true, status: "crit", worst: "RPC unavailable"},
              {id: "dc03.corp.example.mil", name: "dc03.corp.example.mil", short: "dc03", site: "xb02", read: true, repl_read: true, status: "ok", worst: ""},
            ],
            pairs: [
              {src: "dc01.corp.example.mil", dst: "dc02.corp.example.mil", src_short: "dc01", dst_short: "dc02", src_site: "xa01", dst_site: "xa01", status: "crit", lag_min: 180, failures: 4, error: "RPC server unavailable", last_success: "2026-12-01T08:00:00Z", partitions: [{nc: "Domain", lag_min: 180, failures: 4, last_success: "2026-12-01T08:00:00Z", status: "crit"}]},
              {src: "dc03.corp.example.mil", dst: "dc01.corp.example.mil", src_short: "dc03", dst_short: "dc01", src_site: "xb02", dst_site: "xa01", status: "ok", lag_min: 12, failures: 0, error: "", last_success: "2026-12-01T10:45:00Z", partitions: [{nc: "Domain", lag_min: 12, failures: 0, last_success: "2026-12-01T10:45:00Z", status: "ok"}]},
            ],
            site_pairs: {
              "xa01>xa01": {key: "xa01>xa01", src_site: "xa01", dst_site: "xa01", status: "crit", max_lag_min: 180, failures: 4, pair_count: 1, pairs: []},
              "xb02>xa01": {key: "xb02>xa01", src_site: "xb02", dst_site: "xa01", status: "ok", max_lag_min: 12, failures: 0, pair_count: 1, pairs: []},
            },
            corridors: [{a: "xa01", b: "xb02", status: "ok", max_lag_min: 12, failures: 0, pair_count: 1, both_placed: true}],
          }
        };
        const ctx = {
          window: {WALL_LAND: []}, document: doc, location: {origin: "https://portal.example.mil", search: "?view=ad", href: "https://portal.example.mil/portal/wall?view=ad"},
          URLSearchParams, performance: {now: () => 1000}, setInterval(){ return 1; }, clearInterval(){}, setTimeout, clearTimeout,
          fetch: () => Promise.resolve({ok: true, status: 200, headers: {get(){ return ""; }}, json: () => Promise.resolve(adDoc)}),
          console, Date, Math, Object, Array, String, Number, RegExp, JSON,
        };
        vm.createContext(ctx);
        const whCode = fs.readFileSync(staticDir + "/wall-health.js", "utf8");
        vm.runInContext(whCode.replace(/\}\)\(\);\s*$/, () => `
          ST.stage = mkNode("div"); ST.viewMode = "ad"; ST.data = adDoc; ST.adSelCell = "xa01>xa01";
          draw();
          window._whStage = ST.stage;
          window._whState = ST;
        })();`), Object.assign(ctx, {mkNode, adDoc}));

        // 1) Clickable map callout + keyboard Enter opens drawer listing site DCs
        const callouts = findAll(ctx.window._whStage, x => x.getAttribute && x.getAttribute("data-site-callout") === "xa01");
        assert.strictEqual(callouts.length, 1, "expected xa01 map callout");
        assert.strictEqual(callouts[0].getAttribute("role"), "button");
        assert.strictEqual(callouts[0].getAttribute("tabindex"), "0");
        callouts[0].dispatch("keydown", {key: "Enter", preventDefault(){}});
        const back = doc.getElementById("wh-back");
        assert(back && back.classList.contains("on"), "drawer should open on Enter");
        const drwTxt = allText(back);
        assert(drwTxt.includes("dc02.corp.example.mil"), "DC name missing: " + drwTxt);
        assert(drwTxt.includes("dc01.corp.example.mil"), "DC2 name missing: " + drwTxt);
        assert(drwTxt.includes("CRITICAL"), "DC state missing: " + drwTxt);
        assert(drwTxt.includes("3.0h") || drwTxt.includes("180"), "DC lag missing: " + drwTxt);
        assert(drwTxt.includes("dc01") && drwTxt.includes("4f"), "Failing partner missing: " + drwTxt);
        assert(findAll(back, x => x.className === "wh-drw-x").length === 1, "Close X inside drawer missing");
        // Escape closes drawer
        doc.dispatchDoc("keydown", {key: "Escape"});
        assert(!back.classList.contains("on"), "Escape should close drawer");

        // 2) Site-by-site grid header button opens same drawer
        const hdrBtns = findAll(ctx.window._whStage, x => x.getAttribute && x.getAttribute("data-site-hdr") === "xa01");
        assert(hdrBtns.length >= 2, "expected both column and row site header buttons for xa01");
        hdrBtns[0].dispatch("click");
        assert(back.classList.contains("on"), "grid header click should open site drawer");
        assert(allText(back).includes("dc02.corp.example.mil"), "grid header drawer missing DC");

        // 3) Verify /portal/ad (ad-page.js) map callout (click + Enter) and grid header open .adp-drw with Close inside
        const adBody = mkNode("body");
        const adRoot = mkNode("div"); adRoot.id = "ad"; adRoot.setAttribute("data-src", "/portal/api/ad");
        adBody.appendChild(adRoot);
        const adDocListeners = {};
        const adDocDom = {
          body: adBody, documentElement: mkNode("html"), activeElement: null,
          createElement: mkNode, createElementNS: (_, t) => mkNode(t),
          createTextNode: (s) => ({textContent: String(s), children: []}),
          getElementById(id) { return findAll(adBody, x => x.id === id)[0] || null; },
          querySelector(sel) { return sel === ".adp-chart" ? null : null; },
          addEventListener(ev, fn) { (adDocListeners[ev] = adDocListeners[ev] || []).push(fn); },
          dispatchDoc(ev, eObj) { (adDocListeners[ev] || []).forEach(fn => fn(eObj)); },
        };
        const adPagePayload = {
          old_after: 90, poll: 60, sw: {on: false, stale: ""},
          db: {
            on: true, age: 5, stale: "", missing: false, refreshing: false,
            model: {
              run: {as_of: "2026-12-01 11:00", age_min: 5, old: false, repl_read: true, repl_all: true},
              dcs: [
                {dc: "dc01.corp.example.mil", site: "xa01", read: true, repl_read: true, now: "ok", trend: []},
                {dc: "dc02.corp.example.mil", site: "xa01", read: true, repl_read: true, now: "critical", trend: []},
                {dc: "dc03.corp.example.mil", site: "xb02", read: true, repl_read: true, now: "ok", trend: []},
              ],
              links: [], hist: [], times: [],
              site_model: {
                sites: adDoc.ad.sites, dcs: adDoc.ad.dcs, pairs: adDoc.ad.pairs,
                site_pairs: adDoc.ad.site_pairs, corridors: adDoc.ad.corridors,
              },
            },
          },
        };
        const ctxAdp = {
          window: {WALL_LAND: [], fetch: () => new Promise(() => {}), addEventListener(){}},
          document: adDocDom, location: {origin: "https://portal.example.mil", href: "https://portal.example.mil/portal/ad"},
          fetch: () => new Promise(() => {}),
          setTimeout() { return 1; }, clearTimeout(){},
          console, Date, Math, Object, Array, String, Number, RegExp, JSON, Promise, Set,
        };
        vm.createContext(ctxAdp);
        vm.runInContext(fs.readFileSync(staticDir + "/ad-page.js", "utf8"), ctxAdp);
        ctxAdp.window.adPage.draw(adPagePayload);
        const adpCallouts = findAll(adRoot, x => x.getAttribute && x.getAttribute("data-site-callout") === "xa01");
        assert.strictEqual(adpCallouts.length, 1, "expected xa01 callout on /portal/ad");
        assert.strictEqual(adpCallouts[0].getAttribute("role"), "button");
        assert.strictEqual(adpCallouts[0].getAttribute("tabindex"), "0");
        adpCallouts[0].dispatch("keydown", {key: " ", preventDefault(){}});
        const adpBack = adDocDom.getElementById("adp-drw-back");
        assert(adpBack && adpBack.classList.contains("on"), "/portal/ad drawer should open on Space");
        const adpTxt = allText(adpBack);
        assert(adpTxt.includes("dc02.corp.example.mil"), "/portal/ad drawer missing DC2: " + adpTxt);
        assert(adpTxt.includes("CRITICAL"), "/portal/ad drawer missing state: " + adpTxt);
        assert(adpTxt.includes("3.0h"), "/portal/ad drawer missing lag: " + adpTxt);
        assert(adpTxt.includes("dc01") && adpTxt.includes("4f"), "/portal/ad drawer missing failing partner: " + adpTxt);
        assert(findAll(adpBack, x => x.className === "adp-drw-x").length === 1, "/portal/ad Close X inside drawer missing");
        adDocDom.dispatchDoc("keydown", {key: "Escape"});
        assert(!adpBack.classList.contains("on"), "/portal/ad Escape should close drawer");
        const adpHdrs = findAll(adRoot, x => x.getAttribute && x.getAttribute("data-site-hdr") === "xa01");
        assert(adpHdrs.length >= 2, "expected /portal/ad site-by-site grid header buttons");
        adpHdrs[0].dispatch("click");
        assert(adpBack.classList.contains("on"), "/portal/ad grid header click should open drawer");
        console.log("AD_DRAWER_OK");
        """ % (__import__("json").dumps(self.STATIC_DIR),)
        out = self._run_node(js_code)
        self.assertIn("AD_DRAWER_OK", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
