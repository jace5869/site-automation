#!/usr/bin/env python3
"""Generate deterministic field-shaped fixture data for 1.148 portal & wall tests.

Placeholders only: invented site codes (xa01..xq14, xm01), placeholder domain
corp.example.mil, and RFC 2544 benchmark IPs (198.18.0.0/15).

Usage:
    python3 tests/fixtures/field_148/make_fixture.py
"""
import datetime
import json
import os
import random

SEED = 148001
BASE_NOW = 1764500000  # deterministic reference epoch; harness shifts to live now
DOMAIN = "corp.example.mil"
TB = 1024 ** 4
GB = 1024 ** 3

# 15 site codes (14 single-site + 1 multi-site xm01), each mapped to a long loc_* group
# name that deliberately does NOT equal the site code (matching the field).
SITES = [
    ("xa01", "loc_Northwood_Operations_Campus", (39.1200, -77.2100)),
    ("xb02", "loc_Bayside_Command_Annex", (38.8400, -104.8200)),
    ("xc03", "loc_Cedar_Ridge_Field_Station", (32.7150, -117.1600)),
    ("xd04", "loc_Delta_Plains_Depot", (48.7750, 9.1820)),
    ("xe05", "loc_Eastport_Logistics_Hub", (49.4400, 7.6000)),
    ("xf06", "loc_Fairview_Training_Center", (52.3700, 1.4100)),
    ("xg07", "loc_Granite_Peak_Relay", (35.6800, 139.3400)),
    ("xh08", "loc_Harborview_Support_Facility", (40.7100, -74.0060)),
    ("xj09", "loc_Juniper_Valley_Detachment", (45.5200, -122.6800)),
    ("xk10", "loc_Kestrel_Mesa_Outpost", (36.1700, -115.1400)),
    ("xl11", "loc_Lakefront_Data_Center", (41.8800, -87.6300)),
    ("xn12", "loc_Northstar_Joint_Annex", (47.6100, -122.3300)),
    ("xp13", "loc_Pinecrest_Communications_Node", (35.2200, -80.8400)),
    ("xq14", "loc_Quarry_Point_Substation", (30.2700, -97.7400)),
    ("xm01", "loc_MultiSite_Enterprise_Shared_Core", (38.9000, -77.0400)),
]

SITE_TO_LOC = {code: loc for code, loc, _ in SITES}
SITE_TO_COORD = {code: coord for code, _, coord in SITES}
SINGLE_SITES = [code for code, _, _ in SITES if code != "xm01"]

# 20 role tokens with uneven counts summing to exactly 967 nodes.
ROLE_COUNTS = [
    ("vc", 2),
    ("ca", 2),
    ("wsus", 4),
    ("sccm", 6),
    ("esx", 6),
    ("ib", 15),
    ("mail", 20),
    ("av", 24),
    ("dc", 28),
    ("bkp", 30),
    ("log", 38),
    ("prt", 44),
    ("ibe", 52),
    ("ssn", 62),
    ("fs", 84),
    ("sql", 96),
    ("dbv", 106),
    ("web", 112),
    ("app", 116),
    ("ntw", 120),
]
assert sum(c for _, c in ROLE_COUNTS) == 967

# 100 svc_* group names (uneven sizes: 10 empty, rest spanning 1..110 nodes with overlap).
SVC_GROUPS = [
    "svc_Directory_Services",
    "svc_Enterprise_Database",
    "svc_Virtualization_Platform",
    "svc_Core_Messaging",
    "svc_Web_FrontEnd",
    "svc_App_Tier_Alpha",
    "svc_App_Tier_Beta",
    "svc_App_Tier_Gamma",
    "svc_App_Tier_Delta",
    "svc_Backup_Archive",
    "svc_Print_Spooler",
    "svc_Endpoint_AV",
    "svc_Patch_WSUS",
    "svc_Config_SCCM",
    "svc_PKI_CertAuthority",
    "svc_SIEM_Logging",
    "svc_Identity_Broker",
    "svc_File_Shares_Core",
    "svc_File_Shares_Regional",
    "svc_SQL_Reporting",
    "svc_SQL_Analytics",
    "svc_SQL_Transactional",
    "svc_Session_Broker",
    "svc_Session_Gateway",
    "svc_Inbound_Edge",
    "svc_Internal_Bus",
    "svc_Portal_Gateway",
    "svc_Portal_API",
    "svc_Monitoring_Collectors",
    "svc_Monitoring_Pollers",
    "svc_DNS_Authoritative",
    "svc_DNS_Resolvers",
    "svc_DHCP_Core",
    "svc_NTP_Stratum2",
    "svc_RADIUS_Auth",
    "svc_TACACS_Access",
    "svc_Syslog_Ingest",
    "svc_Syslog_Archive",
    "svc_Metrics_Pipeline",
    "svc_Audit_Vault",
    "svc_Artifact_Registry",
    "svc_Build_Runners",
    "svc_Container_Hub",
    "svc_Proxy_Egress",
    "svc_Proxy_Ingress",
    "svc_Load_Balancers",
    "svc_WAF_Inspection",
    "svc_Email_Relay",
    "svc_Email_Archive",
    "svc_Calendar_Sync",
    "svc_Chat_Bridge",
    "svc_Voice_Session",
    "svc_Video_MCU",
    "svc_VDI_Connection",
    "svc_VDI_Profiles",
    "svc_VDI_AppVolumes",
    "svc_Storage_Management",
    "svc_Tape_Library",
    "svc_Snapshot_Catalog",
    "svc_DR_Replication",
    "svc_DR_Orchestration",
    "svc_Compliance_Scanner",
    "svc_Vuln_Assessment",
    "svc_STIG_Collector",
    "svc_Asset_Inventory",
    "svc_CMDB_Sync",
    "svc_Ticketing_Bridge",
    "svc_Change_Workflow",
    "svc_HR_Portal",
    "svc_Logistics_ERP",
    "svc_Supply_Tracker",
    "svc_Fleet_Dispatch",
    "svc_Training_LMS",
    "svc_Document_DMS",
    "svc_Records_Retention",
    "svc_GIS_Mapping",
    "svc_Weather_Feed",
    "svc_Telemetry_Bus",
    "svc_Sensor_Ingest",
    "svc_Batch_Scheduler",
    "svc_ETL_Warehouse",
    "svc_BI_Dashboards",
    "svc_Search_Index",
    "svc_Cache_Cluster",
    "svc_Queue_Workers",
    "svc_Secrets_Vault",
    "svc_KMS_Encryption",
    "svc_HSM_Proxy",
    "svc_Bastion_Jump",
    "svc_PAM_Session",
    # 10 empty svc_* groups (decommissioned / unused in field)
    "svc_Legacy_Fax",
    "svc_Decomm_Portal_2022",
    "svc_Pilot_Analytics_Old",
    "svc_Staging_Sandbox_Empty",
    "svc_Archive_Migration_Hold",
    "svc_Lab_Temp_Pool",
    "svc_Retired_Intranet",
    "svc_Test_Queue_Unused",
    "svc_Vendor_Trial_Empty",
    "svc_Pending_Onboarding",
]
assert len(SVC_GROUPS) == 100

OS_GROUPS = [
    "os_RHEL_8",
    "os_RHEL_9",
    "os_Windows_Server_2019",
    "os_Windows_Server_2022",
    "os_Windows_Server_2025",
    "os_VMware_ESXi",
    "os_VMware_Photon",
    "os_Cisco_IOS_XE",
    "os_Juniper_Junos",
    "os_Appliance_Linux",
]

ODD_GROUPS = [
    "Core Infrastructure Team",
    "NetOps - Watchlist (24x7)",
    "Legacy Apps - Do Not Touch",
    "MixedCase_SpecialGroup",
    "Parent_Nested_All_Critical",
]

# Weighted site distribution (xm01 handled separately at ~40 nodes)
SINGLE_SITE_WEIGHTS = [16, 13, 11, 10, 9, 8, 7, 7, 6, 5, 5, 4, 4, 3]


def _iso(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ip_for(seq):
    """Deterministic unique RFC 2544 IP in 198.18.0.0/15 (allowed by check_public.py)."""
    n = seq + 10
    b1 = 18 + (n // 65025)
    rem = n % 65025
    b2 = 1 + (rem // 250)
    b3 = 1 + (rem % 250)
    return "198.%d.%d.%d" % (b1, b2, b3)


def _pick_env(rng):
    r = rng.random()
    if r < 0.45:
        return "a"
    if r < 0.75:
        return "p"
    if r < 0.90:
        return "t"
    return "d"


def _format_caption(short_lower, rng, force_upper=None, force_fqdn=None):
    upper = (rng.random() < 0.20) if force_upper is None else force_upper
    fqdn = (rng.random() < 0.15) if force_fqdn is None else force_fqdn
    name = short_lower.upper() if upper else short_lower
    if fqdn:
        name = name + "." + (DOMAIN.upper() if upper else DOMAIN)
    return name


def build_fixture():
    rng = random.Random(SEED)

    # 1. Build 967 SolarWinds nodes following the field naming rule.
    # Reserve exact site assignments for special roles (esx=6, vc=2, dc=28, xm01=40).
    seq_per_site_role = {}

    def next_short(env, site, role):
        k = (site, role)
        seq_per_site_role[k] = seq_per_site_role.get(k, 0) + 1
        return "n%s%s%s%02d" % (env, site, role, seq_per_site_role[k])

    raw_specs = []
    # 2 vCenter appliances
    raw_specs.append({"role": "vc", "site": "xa01", "env": "a", "special": "vc_vcsa"})
    raw_specs.append({"role": "vc", "site": "xb02", "env": "p", "special": "vc_photon"})
    # 6 ESXi hosts across 3 primary sites
    for site, env in (("xa01", "a"), ("xa01", "a"), ("xb02", "p"), ("xb02", "p"), ("xc03", "t"), ("xd04", "d")):
        raw_specs.append({"role": "esx", "site": site, "env": env, "special": "esx"})
    # 28 DCs spread across all 14 single sites (2 per site)
    for site in SINGLE_SITES:
        raw_specs.append({"role": "dc", "site": site, "env": "a", "special": "dc"})
        raw_specs.append({"role": "dc", "site": site, "env": "p", "special": "dc"})

    # Allocate ~40 nodes to multi-site code xm01 across common workload roles
    xm01_budget = {
        "app": 8, "web": 7, "dbv": 6, "sql": 5, "ssn": 4, "ibe": 4, "log": 3, "ntw": 3,
    }
    assert sum(xm01_budget.values()) == 40
    for role, cnt in xm01_budget.items():
        for _ in range(cnt):
            raw_specs.append({"role": role, "site": "xm01", "env": _pick_env(rng), "special": ""})

    # Remaining nodes per role distributed unevenly across the 14 single sites
    used_per_role = {}
    for s in raw_specs:
        used_per_role[s["role"]] = used_per_role.get(s["role"], 0) + 1

    for role, total in ROLE_COUNTS:
        rem = total - used_per_role.get(role, 0)
        for _ in range(rem):
            site = rng.choices(SINGLE_SITES, weights=SINGLE_SITE_WEIGHTS, k=1)[0]
            raw_specs.append({"role": role, "site": site, "env": _pick_env(rng), "special": ""})

    assert len(raw_specs) == 967

    # Assign statuses: exact 821 up, 18 down, 10 warning, 88 unmanaged, 30 unknown = 967
    # Keep the 2 vCenter appliances UP, 1 ESXi host DOWN (ntxc03esx01 for outage card) + 5 ESXi UP,
    # all 28 DCs UP (matching "AD: 28 DCs, replication OK").
    statuses = ["up"] * 967
    protected_idx = set()
    esx_indices = []
    for idx, sp in enumerate(raw_specs):
        if sp["special"] in ("vc_vcsa", "vc_photon", "dc"):
            protected_idx.add(idx)
        elif sp["special"] == "esx":
            esx_indices.append(idx)
            protected_idx.add(idx)

    # Make 1 ESXi host down (5th ESXi host: xc03) so VMware outage & down summary have a real ESXi down
    down_esx_idx = esx_indices[4]
    statuses[down_esx_idx] = "down"

    free_indices = [i for i in range(967) if i not in protected_idx]
    rng.shuffle(free_indices)
    cursor = 0
    for i in free_indices[cursor:cursor + 17]:
        statuses[i] = "down"
    cursor += 17
    for i in free_indices[cursor:cursor + 10]:
        statuses[i] = "warn"
    cursor += 10
    for i in free_indices[cursor:cursor + 88]:
        statuses[i] = "unmanaged"
    cursor += 88
    for i in free_indices[cursor:cursor + 30]:
        statuses[i] = "unknown"

    assert statuses.count("up") == 821
    assert statuses.count("down") == 18
    assert statuses.count("warn") == 10
    assert statuses.count("unmanaged") == 88
    assert statuses.count("unknown") == 30

    # Pick which SolarWinds nodes are VMware guests:
    # 560 matched to vCenter1 VMs + 30 SolarWinds VMware nodes NOT in vCenter = 590 VMware guest nodes.
    vm_eligible = [
        i for i, sp in enumerate(raw_specs)
        if sp["role"] not in ("ntw", "esx", "vc")
    ]
    rng.shuffle(vm_eligible)
    sw_vm_matched_set = set(vm_eligible[:560])
    sw_vm_not_in_vc_set = set(vm_eligible[560:590])

    # Special 1.149.0 network-classifier field fixture test cases (keeping exact 967 total & status counts):
    #  - vm_as_switch_idx: a matched vCenter VM whose name looks like a switch (must stay a VM, NOT network)
    #  - ad_as_fw_idx: a non-VM node in AD computers whose name looks like a firewall (must stay in services, NOT network)
    #  - maybe_net_idxs: 2 non-VM, non-AD nodes with weak network tokens & ICMP-only (stay in service + Maybe network list)
    non_vm_non_special = [
        i for i, sp in enumerate(raw_specs)
        if sp["role"] not in ("ntw", "esx", "vc", "dc")
        and i not in sw_vm_matched_set
        and i not in sw_vm_not_in_vc_set
        and statuses[i] == "up"
    ]
    vm_as_switch_idx = next(i for i in vm_eligible[:560] if raw_specs[i]["special"] == "" and statuses[i] == "up")
    ad_as_fw_idx = non_vm_non_special[0]
    maybe_net_idxs = set(non_vm_non_special[1:3])

    # Diverse multi-vendor network equipment profiles covering all 9 device classes:
    # (Vendor, MachineType, SysObjectID, ObjectSubType, OSGroup, InterfaceCount)
    net_profiles = [
        ("Cisco", "Catalyst 9300-48P", "1.3.6.1.4.1.9.1.2494", "SNMP", "os_Cisco_IOS_XE", 52),
        ("Cisco", "ASR 1002-X Router", "1.3.6.1.4.1.9.1.1208", "SNMP", "os_Cisco_IOS_XE", 18),
        ("Cisco", "ASA 5525-X Firewall", "1.3.6.1.4.1.9.1.1902", "SNMP", "os_Appliance_Linux", 10),
        ("Cisco", "WLC 5520 Wireless Controller", "1.3.6.1.4.1.9.1.2170", "SNMP", "os_Appliance_Linux", 8),
        ("Juniper Networks", "EX4300 Switch", "1.3.6.1.4.1.2636.1.1.1.2.63", "SNMP", "os_Juniper_Junos", 48),
        ("Juniper Networks", "MX480 Router", "1.3.6.1.4.1.2636.1.1.1.2.25", "SNMP", "os_Juniper_Junos", 24),
        ("Palo Alto Networks", "PA-5220 Firewall", "1.3.6.1.4.1.25461.2.3.43", "SNMP", "os_Appliance_Linux", 16),
        ("F5 Networks", "BIG-IP 4200v Load Balancer", "1.3.6.1.4.1.3375.2.1.3.4.111", "SNMP", "os_Appliance_Linux", 12),
        ("Aruba Networks", "Aruba 7220 Mobility Controller", "1.3.6.1.4.1.14823.1.1.33", "SNMP", "os_Appliance_Linux", 6),
        ("Hewlett Packard Enterprise", "ProCurve 2930F Switch", "1.3.6.1.4.1.11.2.3.7.11.181", "SNMP", "os_Appliance_Linux", 28),
        ("Fortinet", "FortiGate 600E Firewall", "1.3.6.1.4.1.12356.101.1.6001", "SNMP", "os_Appliance_Linux", 14),
        ("Arista Networks", "DCS-7050SX Switch", "1.3.6.1.4.1.30065.1.3011.7050", "SNMP", "os_Appliance_Linux", 48),
        ("Riverbed Technology", "SteelHead CX-3070", "1.3.6.1.4.1.17163.1.1", "SNMP", "os_Appliance_Linux", 6),
        ("APC", "Smart-UPS RT 3000", "1.3.6.1.4.1.318.1.3.27", "SNMP", "os_Appliance_Linux", 2),
        ("Eaton", "9PX 6000i UPS", "1.3.6.1.4.1.534.1", "SNMP", "os_Appliance_Linux", 2),
        ("Raritan", "PX3-5466R Rack PDU", "1.3.6.1.4.1.13742.6", "SNMP", "os_Appliance_Linux", 2),
        ("Opengear", "IM7248-2-DAC Console Server", "1.3.6.1.4.1.25049.1.72", "SNMP", "os_Appliance_Linux", 4),
        ("Infoblox", "Trinzic TE-1425 NIOS", "1.3.6.1.4.1.7779.1.1402", "SNMP", "os_Appliance_Linux", 4),
        ("Gigamon", "GigaVUE-HC2 Packet Broker", "1.3.6.1.4.1.26866.3.1", "SNMP", "os_Appliance_Linux", 24),
        ("Generic", "Generic Network Device", "", "ICMP", "os_Appliance_Linux", 2),
    ]
    ntw_seen = 0
    maybe_seen = 0

    # Sites with WorldMap points (4 sites not in portal_site_map_coords)
    worldmap_sites = {"xh08", "xj09", "xk10", "xl11"}

    nodes = []
    node_meta = []  # parallel metadata for linking groups, VMs, DCs, volumes
    for idx, sp in enumerate(raw_specs):
        nid = 1001 + idx
        short_lower = next_short(sp["env"], sp["site"], sp["role"])
        special_tag = sp["special"]
        if idx == vm_as_switch_idx:
            short_lower = "na%ssw99" % sp["site"]
            special_tag = "vm_as_switch"
        elif idx == ad_as_fw_idx:
            short_lower = "na%sfw99" % sp["site"]
            special_tag = "ad_as_fw"
        elif idx in maybe_net_idxs:
            maybe_seen += 1
            short_lower = "na%s%s9%d" % (sp["site"], "gw" if maybe_seen == 1 else "ap", maybe_seen)
            special_tag = "maybe_net"
        dns = "%s.%s" % (short_lower, DOMAIN)
        ip = _ip_for(idx)
        st = statuses[idx]
        sys_oid = ""
        obj_sub = "WMI"
        if_count = None
        net_group_name = ""

        if sp["special"] == "vc_vcsa":
            caption = _format_caption(short_lower, rng, force_upper=False, force_fqdn=True)
            vendor, mtype = "VMware Inc.", "VMware vCenter Server Appliance"
            os_grp = "os_VMware_Photon"
            sys_oid, obj_sub = "1.3.6.1.4.1.6876.4.3", "SNMP"
        elif sp["special"] == "vc_photon":
            caption = _format_caption(short_lower, rng, force_upper=False, force_fqdn=False)
            vendor, mtype = "VMware, Inc.", "VMware Photon OS"
            os_grp = "os_VMware_Photon"
            sys_oid, obj_sub = "1.3.6.1.4.1.6876.4.3", "SNMP"
        elif sp["special"] == "esx":
            caption = _format_caption(short_lower, rng, force_upper=False, force_fqdn=True)
            vendor = "VMware Inc."
            mtype = "VMware ESXi 8.0" if (idx % 3 != 0) else "VMware ESX Server"
            os_grp = "os_VMware_ESXi"
            sys_oid, obj_sub = "1.3.6.1.4.1.6876.4.1", "SNMP"
        elif sp["role"] == "ntw":
            caption = _format_caption(short_lower, rng)
            prof = net_profiles[ntw_seen % len(net_profiles)]
            ntw_seen += 1
            vendor, mtype, sys_oid, obj_sub, os_grp, if_count = prof
            if not sys_oid:
                net_group_name = "net_Other_Gear"
            elif ntw_seen % 4 == 0:
                net_group_name = "net_Core_Infrastructure"
        elif idx == ad_as_fw_idx:
            caption = short_lower
            vendor, mtype = "Generic", "Firewall Security Host"
            sys_oid, obj_sub, os_grp = "", "SNMP", ""
        elif idx in maybe_net_idxs:
            caption = short_lower
            vendor, mtype = "Unknown", ""
            sys_oid, obj_sub, os_grp = "", "ICMP", ""
        elif idx in sw_vm_matched_set or idx in sw_vm_not_in_vc_set:
            caption = short_lower if idx == vm_as_switch_idx else _format_caption(short_lower, rng)
            vendor = "VMware, Inc." if (idx % 2 == 0) else "VMware Inc."
            mtype = rng.choice(["VMware Virtual Platform", "VMware7,1", "VMware Virtual Machine"])
            if sp["role"] in ("dc", "wsus", "sccm", "mail", "ca", "prt", "fs"):
                os_grp = rng.choice(["os_Windows_Server_2019", "os_Windows_Server_2022", "os_Windows_Server_2025"])
                sys_oid, obj_sub = "1.3.6.1.4.1.311.1.1.3.1.2", "WMI"
            else:
                os_grp = rng.choice(["os_RHEL_8", "os_RHEL_9", "os_Windows_Server_2022"])
                if "Windows" in os_grp:
                    sys_oid, obj_sub = "1.3.6.1.4.1.311.1.1.3.1.2", "WMI"
                else:
                    sys_oid, obj_sub = "1.3.6.1.4.1.8072.3.2.10", "Agent"
        else:
            caption = _format_caption(short_lower, rng)
            vendor, mtype = rng.choice([
                ("Dell Inc.", "PowerEdge R750"),
                ("Hewlett Packard Enterprise", "ProLiant DL380 Gen10"),
                ("Cisco", "UCS C240 M6"),
            ])
            os_grp = rng.choice(["os_RHEL_8", "os_RHEL_9", "os_Windows_Server_2019", "os_Windows_Server_2022"])
            if "Windows" in os_grp:
                sys_oid, obj_sub = "1.3.6.1.4.1.311.1.1.3.1.2", "WMI"
            else:
                sys_oid, obj_sub = "1.3.6.1.4.1.8072.3.2.10", "Agent"

        unman_from = unman_until = last_up_poll = None
        if st == "up":
            st_code, st_desc, unman = 1, "Node status is Up.", False
            rt, loss = rng.randint(2, 42), 0
        elif st == "down":
            st_code, st_desc, unman = 2, "Node status is Down.", False
            rt, loss = -1, 100
            if idx % 5 != 0:
                down_age_s = 11520 if (idx % 3 == 0) else (900 + ((idx * 1733) % 85500))
                last_up_poll = _iso(BASE_NOW - down_age_s)
        elif st == "warn":
            st_code, st_desc, unman = 3, "Node status is Warning.", False
            rt, loss = rng.randint(115, 255), rng.randint(10, 35)
        elif st == "unmanaged":
            st_code, st_desc, unman = 9, "Node is Unmanaged.", True
            rt, loss = -1, 0
            um_case = idx % 3
            if um_case == 0:
                unman_from = _iso(BASE_NOW - (2 * 86400 + 4 * 3600))
                unman_until = _iso(BASE_NOW + 2 * 86400)
            elif um_case == 1:
                unman_from = _iso(BASE_NOW - (6 * 3600 + 25 * 60))
                unman_until = None
            else:
                unman_from = _iso(BASE_NOW - 3 * 86400)
                unman_until = _iso(BASE_NOW - 4 * 3600)
        else:
            st_code, st_desc, unman = 0, "Node status is Unknown.", False
            rt, loss = -1, 0

        # Location populated with site code for ~90% of nodes, blank for ~10%
        loc_val = sp["site"] if (sp["special"] or rng.random() < 0.90) else ""
        wm_lat = wm_lon = None
        if sp["site"] in worldmap_sites and loc_val:
            base_lat, base_lon = SITE_TO_COORD[sp["site"]]
            wm_lat = round(base_lat + rng.uniform(-0.02, 0.02), 4)
            wm_lon = round(base_lon + rng.uniform(-0.02, 0.02), 4)

        last_sync_age = rng.randint(15, 85)
        nodes.append({
            "NodeID": nid,
            "Caption": caption,
            "DNS": dns,
            "IPAddress": ip,
            "Status": st_code,
            "StatusDescription": st_desc,
            "Vendor": vendor,
            "MachineType": mtype,
            "SysObjectID": sys_oid,
            "ObjectSubType": obj_sub,
            "InterfaceCount": if_count,
            "Location": loc_val,
            "ResponseTime": rt,
            "PercentLoss": loss,
            "UnManaged": unman,
            "UnManageFrom": unman_from,
            "UnManageUntil": unman_until,
            "LastSystemUpTimePollUtc": last_up_poll,
            "LastSync": _iso(BASE_NOW - last_sync_age),
            "LastSyncAgeS": last_sync_age,
            "WmLat": wm_lat,
            "WmLon": wm_lon,
            "Owner": (
                "OPS-DBA" if sp["role"] in ("sql", "dbv")
                else "OPS-AD" if sp["role"] == "dc"
                else "OPS-VIRT" if sp["role"] in ("esx", "vc")
                else "NET-AOR" if sp["role"] == "ntw"
                else "SYS-WIN" if sp["role"] in ("mail", "fs", "wsus", "sccm", "prt")
                else "SEC-OPS" if sp["role"] in ("av", "ca", "log")
                else "SYS-LIN"
            ),
        })
        node_meta.append({
            "nid": nid,
            "idx": idx,
            "short": short_lower,
            "caption": caption,
            "dns": dns,
            "ip": ip,
            "site": sp["site"],
            "role": sp["role"],
            "special": special_tag,
            "status": st,
            "os_grp": os_grp,
            "net_grp": net_group_name,
            "in_vc": idx in sw_vm_matched_set,
            "not_in_vc": idx in sw_vm_not_in_vc_set,
        })

    # 2. Build SolarWinds Groups:
    #    - 100 svc_* groups (10 empty, uneven sizes, overlapping)
    #    - 15 loc_* groups (long names != site codes)
    #    - 10 os_* groups
    #    - 25 MAPS-<GUID> groups
    #    - 5 odd groups (spaces, mixed case, 1 nested group)
    containers = []
    cid_by_name = {}
    next_cid = 200

    def add_container(name, status=1):
        nonlocal next_cid
        cid = next_cid
        next_cid += 1
        containers.append({"ContainerID": cid, "Name": name, "Status": status})
        cid_by_name[name] = cid
        return cid

    for name in SVC_GROUPS:
        add_container(name, 1)
    for _, loc_name, _ in SITES:
        add_container(loc_name, 1)
    for name in OS_GROUPS:
        add_container(name, 1)
    map_guids = []
    for i in range(1, 26):
        gname = "MAPS-%08x-41a0-48b2-9c%02x-%012x" % (0x10000000 + i * 7919, i, 0x200000000000 + i * 104729)
        map_guids.append(gname)
        add_container(gname, 1)
    for name in ODD_GROUPS:
        add_container(name, 1)
    for name in ("net_Core_Infrastructure", "net_Other_Gear"):
        add_container(name, 1)

    members = []  # {"ContainerID": cid, "MemberPrimaryID": mid, "MemberEntityType": "Orion.Nodes"|"Orion.Groups"}
    member_pairs = set()

    def add_member(gname, mid, entity="Orion.Nodes"):
        cid = cid_by_name[gname]
        key = (cid, mid, entity)
        if key not in member_pairs:
            member_pairs.add(key)
            members.append({"ContainerID": cid, "MemberPrimaryID": mid, "MemberEntityType": entity})

    # Role -> primary svc_* group mapping for natural clustering, plus uneven spread across all 90 active svc_* groups
    active_svcs = SVC_GROUPS[:90]
    role_primary_svc = {
        "dc": "svc_Directory_Services",
        "esx": "svc_Virtualization_Platform",
        "vc": "svc_Virtualization_Platform",
        "mail": "svc_Core_Messaging",
        "web": "svc_Web_FrontEnd",
        "bkp": "svc_Backup_Archive",
        "prt": "svc_Print_Spooler",
        "av": "svc_Endpoint_AV",
        "wsus": "svc_Patch_WSUS",
        "sccm": "svc_Config_SCCM",
        "ca": "svc_PKI_CertAuthority",
        "log": "svc_SIEM_Logging",
        "ib": "svc_Internal_Bus",
        "ibe": "svc_Inbound_Edge",
        "ssn": "svc_Session_Broker",
        "fs": "svc_File_Shares_Core",
        "sql": "svc_Enterprise_Database",
        "dbv": "svc_SQL_Transactional",
        "app": "svc_App_Tier_Alpha",
    }
    # Uneven weights for the remaining secondary svc_* groups (heavy-tailed)
    extra_svcs = [s for s in active_svcs if s not in set(role_primary_svc.values())]
    extra_weights = [max(1, int(40 / ((i + 1) ** 0.75))) for i in range(len(extra_svcs))]

    # Guarantee every active svc_* group gets at least 1 node
    non_ntw_meta = [m for m in node_meta if m["role"] != "ntw"]
    for i, sname in enumerate(extra_svcs):
        m = non_ntw_meta[(i * 7 + 3) % len(non_ntw_meta)]
        add_member(sname, m["nid"])

    # Assign svc_*, loc_*, os_*, net_*, MAPS-<GUID>, odd groups
    for m in node_meta:
        nid = m["nid"]
        # os_* group
        if m["os_grp"]:
            add_member(m["os_grp"], nid)
        if m.get("net_grp"):
            add_member(m["net_grp"], nid)
        # loc_* group (~95% of nodes, leaving ~48 without a loc_* group -> ?? column)
        if m["special"] or rng.random() < 0.95:
            add_member(SITE_TO_LOC[m["site"]], nid)

        # svc_* group
        if m["role"] == "ntw":
            # ~30% of network nodes also belong to a svc_* group (must STILL be excluded from services!)
            if rng.random() < 0.30:
                add_member(rng.choice(["svc_Load_Balancers", "svc_Proxy_Ingress", "svc_DNS_Resolvers", "svc_Monitoring_Pollers"]), nid)
        elif m["special"] == "ad_as_fw":
            add_member("svc_Web_FrontEnd", nid)
        elif m["special"] == "vm_as_switch":
            add_member("svc_App_Tier_Alpha", nid)
        elif m["special"] == "maybe_net":
            add_member("svc_Monitoring_Pollers", nid)
        elif m["special"] in ("vc_vcsa", "vc_photon", "esx", "dc"):
            add_member(role_primary_svc[m["role"]], nid)
        else:
            # ~6% of non-network nodes have NO svc_* group -> land in Service Unknown
            if rng.random() >= 0.06:
                if rng.random() < 0.55:
                    add_member(role_primary_svc[m["role"]], nid)
                else:
                    add_member(rng.choices(extra_svcs, weights=extra_weights, k=1)[0], nid)
                # ~22% overlapping membership in a 2nd svc_* group
                if rng.random() < 0.22:
                    add_member(rng.choices(extra_svcs, weights=extra_weights, k=1)[0], nid)
                # ~4% overlapping membership in a 3rd svc_* group
                if rng.random() < 0.04:
                    add_member(rng.choices(active_svcs, k=1)[0], nid)

        # MAPS-<GUID> groups (~45% of nodes)
        if rng.random() < 0.45:
            add_member(rng.choice(map_guids), nid)

    # 5 odd groups (spaces, mixed case, nested group)
    for m in rng.sample(node_meta, 25):
        add_member("Core Infrastructure Team", m["nid"])
    for m in rng.sample(node_meta, 16):
        add_member("NetOps - Watchlist (24x7)", m["nid"])
    for m in rng.sample(node_meta, 12):
        add_member("Legacy Apps - Do Not Touch", m["nid"])
    for m in rng.sample(node_meta, 10):
        add_member("MixedCase_SpecialGroup", m["nid"])
    # Nested group: contains 2 child svc_* groups (Orion.Groups) + 2 direct nodes
    add_member("Parent_Nested_All_Critical", cid_by_name["svc_Directory_Services"], entity="Orion.Groups")
    add_member("Parent_Nested_All_Critical", cid_by_name["svc_Enterprise_Database"], entity="Orion.Groups")
    add_member("Parent_Nested_All_Critical", node_meta[0]["nid"], entity="Orion.Nodes")
    add_member("Parent_Nested_All_Critical", node_meta[2]["nid"], entity="Orion.Nodes")

    # Derive realistic container statuses from direct node members
    status_by_nid = {m["nid"]: m["status"] for m in node_meta}
    members_by_cid = {}
    for row in members:
        if row["MemberEntityType"] == "Orion.Nodes":
            members_by_cid.setdefault(row["ContainerID"], []).append(row["MemberPrimaryID"])
    for c in containers:
        mids = members_by_cid.get(c["ContainerID"], [])
        sts = {status_by_nid.get(mid) for mid in mids}
        if "down" in sts:
            c["Status"] = 2
        elif "warn" in sts:
            c["Status"] = 3
        else:
            c["Status"] = 1

    # 3. Orion.Volumes (healthy + warning + ONE volume at 100.0%)
    volumes = []
    vol_candidates = [m for m in node_meta if m["role"] in ("dbv", "sql", "fs", "app", "web", "log", "bkp") and m["status"] == "up"]
    # Pick 45 nodes for volumes; first one gets the 100% full volume
    chosen_vol_nodes = vol_candidates[:45]
    for vi, m in enumerate(chosen_vol_nodes, start=1):
        vid = 5000 + vi
        size_b = rng.choice([250, 500, 1000, 2000]) * GB
        if vi == 1:
            pct = 100.0
            avail_b = 0
            cap_label = "/var/log"
        elif vi == 2:
            pct = 96.4
            avail_b = int(size_b * (1.0 - pct / 100.0))
            cap_label = "E:\\SQLData"
        elif vi == 3:
            pct = 89.2
            avail_b = int(size_b * (1.0 - pct / 100.0))
            cap_label = "/srv/archive"
        else:
            pct = round(rng.uniform(22.0, 79.0), 1)
            avail_b = int(size_b * (1.0 - pct / 100.0))
            cap_label = rng.choice(["/", "/var", "/opt", "C:\\", "D:\\Data"])
        volumes.append({
            "VolumeID": vid,
            "NodeID": m["nid"],
            "Caption": cap_label,
            "FullName": "%s - %s" % (m["caption"], cap_label),
            "VolumePercentUsed": pct,
            "VolumeSpaceAvailable": avail_b,
            "VolumeSize": size_b,
            "Status": 2 if pct >= 95.0 else (3 if pct >= 85.0 else 1),
        })

    # 4. Orion.TopologyConnections (inter-site WAN links between ntw nodes)
    ntw_by_site = {}
    for m in node_meta:
        if m["role"] == "ntw":
            ntw_by_site.setdefault(m["site"], []).append(m["nid"])
    topology = []
    if_seq = 90001
    hub_sites = ["xa01", "xb02", "xc03", "xd04"]
    all_site_codes = [code for code, _, _ in SITES]
    for i, sc in enumerate(all_site_codes):
        src_list = ntw_by_site.get(sc) or []
        if not src_list:
            continue
        # Connect each site to a hub and next site in ring
        targets = []
        hub = hub_sites[i % len(hub_sites)]
        if hub != sc and ntw_by_site.get(hub):
            targets.append(hub)
        nxt = all_site_codes[(i + 1) % len(all_site_codes)]
        if nxt != sc and nxt not in targets and ntw_by_site.get(nxt):
            targets.append(nxt)
        for tgt in targets:
            topology.append({
                "SrcNodeID": src_list[0],
                "SrcInterfaceID": if_seq,
                "DestNodeID": ntw_by_site[tgt][0],
                "DestInterfaceID": if_seq + 1,
            })
            if_seq += 2

    # 5. Two vCenters:
    #    - vc1 (naxa01vc01.corp.example.mil): CURRENT (age 25s), 6 ESXi hosts, 3 clusters, 8 datastores, 600 VMs
    #      (560 matched to SolarWinds + 39 vc_only following field naming rule + 1 VCSA VM npxb02vc01 = 600 VMs)
    #    - vc2 (npxb02vc01.corp.example.mil): STALE (age 1500s = 25 min ago), 2 hosts, 1 cluster, 2 datastores, 24 VMs
    esx_meta = [m for m in node_meta if m["special"] == "esx"]
    vc_meta = [m for m in node_meta if m["special"] in ("vc_vcsa", "vc_photon")]
    vc1_name = vc_meta[0]["dns"]
    vc2_name = vc_meta[1]["dns"]

    vc1_clusters = {
        "XA01-CL01": [esx_meta[0], esx_meta[1]],
        "XB02-CL01": [esx_meta[2], esx_meta[3]],
        "XC03-CL01": [esx_meta[4], esx_meta[5]],
    }
    vc1_ds_specs = [
        ("DS-XA01-01", "NFS", 16.0, 0.60, "XA01-CL01"),   # 96.2% crit
        ("DS-XA01-02", "VMFS", 12.0, 1.26, "XA01-CL01"),  # 89.5% warn
        ("DS-XA01-03", "VMFS", 16.0, 5.20, "XA01-CL01"),
        ("DS-XB02-01", "NFS", 14.0, 4.10, "XB02-CL01"),
        ("DS-XB02-02", "VMFS", 12.0, 4.80, "XB02-CL01"),
        ("DS-XB02-03", "VMFS", 10.0, 4.90, "XB02-CL01"),
        ("DS-XC03-01", "NFS", 12.0, 3.80, "XC03-CL01"),
        ("DS-XC03-02", "VMFS", 10.0, 4.50, "XC03-CL01"),
    ]
    ds_by_cluster = {}
    for dname, _, _, _, cl in vc1_ds_specs:
        ds_by_cluster.setdefault(cl, []).append(dname)

    # Assemble the 600 VMs for vc1
    vc1_vms = []
    vms_by_host = {m["dns"]: [] for m in esx_meta}
    vms_by_ds = {d[0]: [] for d in vc1_ds_specs}

    matched_meta = [m for m in node_meta if m["in_vc"]]
    assert len(matched_meta) == 560

    vm_id_seq = 1001
    host_cycle = [m["dns"] for m in esx_meta]
    host_cluster = {}
    for cl, hlist in vc1_clusters.items():
        for hm in hlist:
            host_cluster[hm["dns"]] = cl

    def add_vc1_vm(vm_name, guest_dns, ip_addr, host_dns, power="poweredOn", hb="green", cpu=18.0, mem=42.0):
        nonlocal vm_id_seq
        cl = host_cluster[host_dns]
        ds_name = rng.choice(ds_by_cluster[cl])
        vc1_vms.append({
            "id": "vm-%d" % vm_id_seq,
            "name": vm_name,
            "guest": guest_dns,
            "ip": [ip_addr],
            "host": host_dns,
            "power": power,
            "conn": "connected",
            "vcpu": rng.choice([2, 4, 8]),
            "mem_mb": rng.choice([4096, 8192, 16384, 32768]),
            "cpu_pct": cpu,
            "mem_pct": mem,
            "heartbeat": hb,
            "tools": "guestToolsRunning" if power == "poweredOn" else "guestToolsNotRunning",
            "tools_version": "guestToolsCurrent",
            "template": False,
            "tools_seen": True,
        })
        vms_by_host[host_dns].append(vm_name)
        vms_by_ds[ds_name].append(vm_name)
        vm_id_seq += 1

    # 560 matched VMs
    for i, m in enumerate(matched_meta):
        h_dns = host_cycle[i % len(host_cycle)]
        h_down = (h_dns == esx_meta[4]["dns"])
        power = "poweredOff" if m["status"] == "unmanaged" and (i % 4 == 0) else "poweredOn"
        hb = "gray" if h_down or power != "poweredOn" else "green"
        cpu = round(rng.uniform(6.0, 58.0), 1)
        mem = round(rng.uniform(18.0, 74.0), 1)
        if i == 0:
            cpu = 94.5  # sustained high VM for Cockpit / VMware view
        add_vc1_vm(m["caption"], m["dns"], m["ip"], h_dns, power=power, hb=hb, cpu=cpu, mem=mem)

    # 39 vc_only VMs (not in SolarWinds, following the same field naming rule)
    vc_only_roles = ["app", "web", "dbv", "ssn", "ibe", "log", "sql", "fs"]
    for i in range(39):
        site = rng.choice(SINGLE_SITES[:8])
        role = vc_only_roles[i % len(vc_only_roles)]
        env = _pick_env(rng)
        short = next_short(env, site, role)
        cap = _format_caption(short, rng)
        dns = "%s.%s" % (short, DOMAIN)
        ip = _ip_for(1200 + i)
        h_dns = host_cycle[i % 4]
        add_vc1_vm(cap, dns, ip, h_dns, power="poweredOn", hb="green",
                   cpu=round(rng.uniform(5.0, 40.0), 1), mem=round(rng.uniform(20.0, 65.0), 1))

    # + 1 VCSA appliance VM (npxb02vc01) running as a VM on ESXi -> total 600 VMs in vc1
    vc2_m = vc_meta[1]
    add_vc1_vm(vc2_m["caption"], vc2_m["dns"], vc2_m["ip"], esx_meta[2]["dns"], power="poweredOn", hb="green", cpu=24.0, mem=61.0)
    assert len(vc1_vms) == 600

    vc1_hosts = []
    for cl, hlist in vc1_clusters.items():
        for hi, hm in enumerate(hlist):
            is_down = (hm["nid"] == esx_meta[4]["nid"])
            cpu_p = None if is_down else (92.5 if hm["nid"] == esx_meta[1]["nid"] else round(rng.uniform(34.0, 68.0), 1))
            mem_p = None if is_down else (93.0 if hm["nid"] == esx_meta[1]["nid"] else round(rng.uniform(55.0, 81.0), 1))
            vc1_hosts.append({
                "name": hm["dns"],
                "cluster": cl,
                "ip": hm["ip"],
                "version": "VMware ESXi 8.0.2",
                "state": "notResponding" if is_down else "connected",
                "maint": False,
                "hardware": "green",
                "power": "unknown" if is_down else "poweredOn",
                "cpu_pct": cpu_p,
                "mem_pct": mem_p,
                "vms": vms_by_host[hm["dns"]],
                "datastores": ds_by_cluster[cl],
            })

    vc1_datastores = []
    for dname, dtype, cap_tb, free_tb, cl in vc1_ds_specs:
        hnames = [hm["dns"] for hm in vc1_clusters[cl]]
        vc1_datastores.append({
            "name": dname,
            "type": dtype,
            "shared": True,
            "accessible": True,
            "capacity": int(cap_tb * TB),
            "free": int(free_tb * TB),
            "hosts": hnames,
            "vms": len(vms_by_ds[dname]),
            "vm_names": vms_by_ds[dname],
            "nas_hosts": [],
            "nas_host_names": [],
            "nas_path": "",
            "vmfs_extents": [],
        })

    # Stale vCenter 2 (last read 25 minutes ago = 1500s ago)
    vc2_hosts_names = ["naxe05esx91." + DOMAIN, "naxe05esx92." + DOMAIN]
    vc2_vms = []
    for i in range(24):
        short = "naxe05app%02d" % (70 + i)
        vc2_vms.append({
            "id": "vm-stale-%d" % (i + 1),
            "name": short,
            "guest": "%s.%s" % (short, DOMAIN),
            "ip": [_ip_for(1400 + i)],
            "host": vc2_hosts_names[i % 2],
            "power": "poweredOn",
            "conn": "connected",
            "vcpu": 4,
            "mem_mb": 8192,
            "cpu_pct": 21.0,
            "mem_pct": 48.0,
            "heartbeat": "green",
            "tools": "guestToolsRunning",
            "tools_version": "guestToolsCurrent",
            "template": False,
            "tools_seen": True,
        })
    vc2_hosts = [
        {
            "name": hn,
            "cluster": "XE05-CL01",
            "ip": _ip_for(1390 + hi),
            "version": "VMware ESXi 8.0.1",
            "state": "connected",
            "maint": False,
            "hardware": "green",
            "power": "poweredOn",
            "cpu_pct": 44.0,
            "mem_pct": 63.0,
            "vms": [v["name"] for v in vc2_vms if v["host"] == hn],
            "datastores": ["DS-XE05-01"],
        }
        for hi, hn in enumerate(vc2_hosts_names)
    ]
    vc2_datastores = [
        {
            "name": "DS-XE05-01",
            "type": "VMFS",
            "shared": True,
            "accessible": True,
            "capacity": int(10.0 * TB),
            "free": int(4.2 * TB),
            "hosts": vc2_hosts_names,
            "vms": len(vc2_vms),
            "vm_names": [v["name"] for v in vc2_vms],
            "nas_hosts": [],
            "nas_host_names": [],
            "nas_path": "",
            "vmfs_extents": [],
        }
    ]

    # 6. AD: 28 DCs, replication OK, max lag 15 minutes
    dc_meta = [m for m in node_meta if m["special"] == "dc"]
    assert len(dc_meta) == 28
    ad_read_age_s = 300  # AD report job ran 5 min ago
    ad_read_ts = BASE_NOW - ad_read_age_s
    ad_dcs = [
        {
            "dc": m["dns"],
            "site": m["site"],
            "read": True,
            "repl_read": True,
            "status": "ok",
            "worst": "",
        }
        for m in dc_meta
    ]
    ad_links = []
    # Pair DCs within each site + hub-spoke + ring across sites (~96 directed pairs, 3 partitions each)
    for i, dst in enumerate(dc_meta):
        # Partner within same site
        mate = dc_meta[i + 1] if (i % 2 == 0) else dc_meta[i - 1]
        partners = [mate]
        # Hub DCs (xa01) and next-site ring partner
        hub_dc = dc_meta[0 if i % 2 == 0 else 1]
        if hub_dc["dns"] != dst["dns"] and hub_dc not in partners:
            partners.append(hub_dc)
        ring_dc = dc_meta[(i + 2) % len(dc_meta)]
        if ring_dc["dns"] != dst["dns"] and ring_dc not in partners:
            partners.append(ring_dc)
        for p_idx, src in enumerate(partners):
            for nc in ("Domain", "Configuration", "Schema"):
                # Deterministic lags between 2 and 15 min, ensuring exact max lag = 15 min
                if i == 0 and p_idx == 0 and nc == "Domain":
                    lag_min = 15.0
                else:
                    lag_min = float(rng.randint(2, 14))
                ad_links.append({
                    "frm": src["dns"],
                    "to": dst["dns"],
                    "nc": nc,
                    "last_success": _iso(ad_read_ts - int(lag_min * 60)),
                    "lag_min": lag_min,
                    "failures": 0,
                    "error": "",
                })

    # 7. portal_site_map_coords: 7 fixture site codes + 1 unknown key matching nothing
    site_map_coords = {
        code: [SITE_TO_COORD[code][0], SITE_TO_COORD[code][1]]
        for code in ("xa01", "xb02", "xc03", "xd04", "xe05", "xf06", "xg07")
    }
    site_map_coords["xz99"] = [41.5000, -81.6900]  # matches nothing

    # 8. 1.149.0 Ops board fixture data: SolarWinds alerts (Node Down, Other, Acknowledged) & HardwareHealth temperatures
    down_nodes = [n for n in nodes if n["Status"] == 2]
    warn_nodes = [n for n in nodes if n["Status"] == 3]
    up_nodes = [n for n in nodes if n["Status"] == 1]

    alert_configurations = [
        {"AlertID": 501, "Name": "Node is down", "Severity": 2, "Enabled": True},
        {"AlertID": 502, "Name": "High response time or packet loss", "Severity": 1, "Enabled": True},
        {"AlertID": 503, "Name": "Volume space >= 95%", "Severity": 1, "Enabled": True},
        {"AlertID": 504, "Name": "Hardware temperature warning", "Severity": 1, "Enabled": True},
    ]
    alert_objects = []
    alerts = []
    oid_seq = 8100
    aid_seq = 9100

    # 5 unacknowledged Node Down alerts on Orion.Nodes
    down_msgs = [
        "Node Down — primary ICMP poll failed (2 consecutive polls)",
        "Node Down — heartbeat timeout on management interface",
        "Node Down — host unreachable from primary poller",
        "Node Down — agent connection lost",
        "Node Down — site uplink unreachable",
    ]
    for i, dn in enumerate(down_nodes[:5]):
        oid_seq += 1
        aid_seq += 1
        age_s = (19 + i * 23) * 60
        alert_objects.append({
            "AlertObjectID": oid_seq,
            "AlertID": 501,
            "EntityType": "Orion.Nodes",
            "EntityCaption": dn["Caption"],
            "RelatedNodeId": dn["NodeID"],
            "RelatedNodeCaption": dn["Caption"],
        })
        alerts.append({
            "AlertActiveID": aid_seq,
            "AlertObjectID": oid_seq,
            "TriggeredDateTime": _iso(BASE_NOW - age_s),
            "TriggeredAgeS": age_s,
            "TriggeredMessage": down_msgs[i % len(down_msgs)],
            "Acknowledged": False,
        })

    # 4 unacknowledged Other alerts (warning nodes + volume alert)
    for i, wn in enumerate(warn_nodes[:3]):
        oid_seq += 1
        aid_seq += 1
        age_s = (14 + i * 17) * 60
        alert_objects.append({
            "AlertObjectID": oid_seq,
            "AlertID": 502,
            "EntityType": "Orion.Nodes",
            "EntityCaption": wn["Caption"],
            "RelatedNodeId": wn["NodeID"],
            "RelatedNodeCaption": wn["Caption"],
        })
        alerts.append({
            "AlertActiveID": aid_seq,
            "AlertObjectID": oid_seq,
            "TriggeredDateTime": _iso(BASE_NOW - age_s),
            "TriggeredAgeS": age_s,
            "TriggeredMessage": "Packet loss %d%% and response %d ms above threshold" % (wn["PercentLoss"], wn["ResponseTime"]),
            "Acknowledged": False,
        })
    if volumes:
        v0 = volumes[0]
        vnode = next((n for n in nodes if n["NodeID"] == v0["NodeID"]), up_nodes[0])
        oid_seq += 1
        aid_seq += 1
        alert_objects.append({
            "AlertObjectID": oid_seq,
            "AlertID": 503,
            "EntityType": "Orion.Volumes",
            "EntityCaption": "%s — %s" % (vnode["Caption"], v0["Caption"]),
            "RelatedNodeId": vnode["NodeID"],
            "RelatedNodeCaption": vnode["Caption"],
        })
        alerts.append({
            "AlertActiveID": aid_seq,
            "AlertObjectID": oid_seq,
            "TriggeredDateTime": _iso(BASE_NOW - 48 * 60),
            "TriggeredAgeS": 48 * 60,
            "TriggeredMessage": "Volume %s at %.1f%% used" % (v0["Caption"], v0["VolumePercentUsed"]),
            "Acknowledged": False,
        })

    # 3 Acknowledged alerts
    ack_targets = down_nodes[5:7] + warn_nodes[3:4]
    for i, an in enumerate(ack_targets):
        oid_seq += 1
        aid_seq += 1
        age_s = (72 + i * 31) * 60
        is_d = an["Status"] == 2
        alert_objects.append({
            "AlertObjectID": oid_seq,
            "AlertID": 501 if is_d else 504,
            "EntityType": "Orion.Nodes",
            "EntityCaption": an["Caption"],
            "RelatedNodeId": an["NodeID"],
            "RelatedNodeCaption": an["Caption"],
        })
        alerts.append({
            "AlertActiveID": aid_seq,
            "AlertObjectID": oid_seq,
            "TriggeredDateTime": _iso(BASE_NOW - age_s),
            "TriggeredAgeS": age_s,
            "TriggeredMessage": "Acknowledged: scheduled maintenance ticket open" if is_d else "Acknowledged: fan curve inspection scheduled",
            "Acknowledged": True,
        })

    # 7 devices with HardwareHealth temperature sensors
    temp_targets = up_nodes[:5] + warn_nodes[:1] + down_nodes[:1]
    hardware_health = []
    temp_profiles = [
        (34.0, 38.5, 43.0, 1),
        (41.2, 46.8, 52.4, 1),
        (48.0, 54.5, 61.2, 3),
        (29.5, 33.1, 37.0, 1),
        (37.4, 42.0, 47.5, 1),
        (56.0, 63.4, 71.8, 3),
        (31.0, 35.2, 39.6, 1),
    ]
    hw_id = 3000
    for i, tn in enumerate(temp_targets):
        t_min, t_avg, t_max, t_st = temp_profiles[i % len(temp_profiles)]
        for s_idx, (sname, val) in enumerate((("Inlet Ambient Temp", t_min), ("CPU Package Temp", t_avg), ("Exhaust Thermal", t_max))):
            hw_id += 1
            hardware_health.append({
                "ID": hw_id,
                "NodeID": tn["NodeID"],
                "Name": sname,
                "Value": val,
                "Unit": "C",
                "Status": t_st if s_idx == 2 else 1,
                "HardwareCategoryName": "Temperature",
                "IsDeleted": False,
                "IsDisabled": False,
            })

    solarwinds_doc = {
        "base_now": BASE_NOW,
        "seed": SEED,
        "interfaces_http_error": 400,
        "interfaces_error_text": "SolarWinds could not run this query (HTTP 400)",
        "nodes": nodes,
        "containers": containers,
        "container_members": members,
        "volumes": volumes,
        "topology": topology,
        "alert_configurations": alert_configurations,
        "alert_objects": alert_objects,
        "alerts": alerts,
        "hardware_health": hardware_health,
    }
    vcenters_doc = {
        "base_now": BASE_NOW,
        "seed": SEED,
        "ontap": [],
        "vcenters": [
            {
                "key": "vc:" + vc1_name,
                "name": vc1_name,
                "state": "ok",
                "age_s": 25,
                "why": "",
                "snap": {
                    "hosts": vc1_hosts,
                    "clusters": [
                        {"name": cl, "hosts": [hm["dns"] for hm in hlist]}
                        for cl, hlist in vc1_clusters.items()
                    ],
                    "datastores": vc1_datastores,
                    "vms": vc1_vms,
                },
                "sustained_high": {
                    "host_mem": {"name": esx_meta[1]["dns"], "minutes": 22, "level": 93.0, "before": 74.0},
                    "vm_cpu": {"name": matched_meta[0]["caption"], "minutes": 30, "level": 94.5, "before": 48.0},
                },
            },
            {
                "key": "vc:" + vc2_name,
                "name": vc2_name,
                "state": "ok",
                "age_s": 1500,  # STALE: last read 25 minutes ago
                "why": "",
                "snap": {
                    "hosts": vc2_hosts,
                    "clusters": [{"name": "XE05-CL01", "hosts": vc2_hosts_names}],
                    "datastores": vc2_datastores,
                    "vms": vc2_vms,
                },
                "sustained_high": {},
            },
        ],
    }
    ad_computers = [m["dns"] for m in dc_meta]
    ad_fw_meta = next(m for m in node_meta if m["special"] == "ad_as_fw")
    ad_computers.append(ad_fw_meta["dns"])
    vm_sw_meta = next(m for m in node_meta if m["special"] == "vm_as_switch")
    maybe_meta = [m for m in node_meta if m["special"] == "maybe_net"]
    ad_doc = {
        "base_now": BASE_NOW,
        "seed": SEED,
        "read_age_s": ad_read_age_s,
        "read_at": _iso(ad_read_ts),
        "domain": DOMAIN,
        "dcs": ad_dcs,
        "computers": ad_computers,
        "links": ad_links,
    }
    portal_config_doc = {
        "base_now": BASE_NOW,
        "seed": SEED,
        "enclave": "ENCLAVE-N",
        "title": "ANCC",
        "time_zone": "Europe/Berlin",
        "portal_site_map_coords": site_map_coords,
        "portal_site_map_links": [
            ["xa01", "xb02"],
            ["xb02", "xc03"],
            ["xc03", "xd04"],
            ["xd04", "xe05"],
            ["xe05", "xf06"],
            ["xf06", "xg07"],
        ],
        "wall_opts": {
            "service_from": "group:svc_*",
            "site_from": "group:loc_*",
            "service_priority": {
                "Directory_Services": 1,
                "Enterprise_Database": 1,
                "Virtualization_Platform": 1,
                "Core_Messaging": 2,
                "Web_FrontEnd": 2,
            },
            "service_names": {
                "adir": {"name": "Active Directory", "pri": 1},
                "dc":   {"name": "Active Directory", "pri": 1},
                "dbse": {"name": "Database", "pri": 1},
                "dbv":  {"name": "Database", "pri": 1},
                "sql":  {"name": "Database", "pri": 1},
                "acas": {"name": "ACAS", "pri": 2},
                "iav":  {"name": "ACAS", "pri": 2},
                "nmv":  {"name": "Network Management", "pri": 2},
                "ansb": {"name": "Ansible", "pri": 2},
                "web":  {"name": "Web FrontEnd", "pri": 2},
                "app":  {"name": "App Tier", "pri": 2},
                "fs":   {"name": "File Shares", "pri": 2},
                "bkp":  {"name": "Backup Archive", "pri": 2},
                "mail": {"name": "Core Messaging", "pri": 2},
                "log":  {"name": "SIEM Logging", "pri": 3},
                "prt":  {"name": "Print Spooler", "pri": 3},
                "av":   {"name": "Endpoint AV", "pri": 2},
                "wsus": {"name": "Patch WSUS", "pri": 3},
                "sccm": {"name": "Config SCCM", "pri": 3},
                "ca":   {"name": "PKI CertAuthority", "pri": 2},
                "esx":  {"name": "Virtualization Platform", "pri": 1},
                "vc":   {"name": "Virtualization Platform", "pri": 1},
            },
            "site_order": ["xa01", "xb02", "xc", "xd"],
            "tile_shape": "square",
            "cockpit_seconds": 20,
            "ops_board_area": "country",
            "ops_board_owner_property": "Owner",
        },
        "esxi_nodes": [m["caption"] for m in esx_meta],
        "esxi_dns": [m["dns"] for m in esx_meta],
        "vcenter_nodes": [m["caption"] for m in vc_meta],
        "vcenter_dns": [m["dns"] for m in vc_meta],
        "vm_as_switch": vm_sw_meta["caption"],
        "ad_as_firewall": ad_fw_meta["caption"],
        "maybe_network_nodes": [m["caption"] for m in maybe_meta],
    }
    manifest_doc = {
        "seed": SEED,
        "base_now": BASE_NOW,
        "counts": {
            "solarwinds_nodes": len(nodes),
            "up": statuses.count("up"),
            "down": statuses.count("down"),
            "warning": statuses.count("warn"),
            "unmanaged": statuses.count("unmanaged"),
            "unknown": statuses.count("unknown"),
            "sites": len(SITES),
            "xm01_nodes": sum(1 for m in node_meta if m["site"] == "xm01"),
            "roles": len(ROLE_COUNTS),
            "svc_groups": len(SVC_GROUPS),
            "svc_groups_empty": 10,
            "loc_groups": len(SITES),
            "os_groups": len(OS_GROUPS),
            "maps_guid_groups": len(map_guids),
            "odd_groups": len(ODD_GROUPS),
            "esxi_hosts": len(esx_meta),
            "vcenter_appliances": len(vc_meta),
            "sw_vmware_matched": len(matched_meta),
            "sw_vmware_not_in_vc": len(sw_vm_not_in_vc_set),
            "vc1_vms": len(vc1_vms),
            "vc1_vms_not_in_sw": 39,
            "vc2_age_minutes": 25,
            "volumes": len(volumes),
            "volumes_at_100": sum(1 for v in volumes if v["VolumePercentUsed"] >= 100.0),
            "ad_dcs": len(ad_dcs),
            "ad_max_lag_min": max(l["lag_min"] for l in ad_links),
            "site_map_coords_total": len(site_map_coords),
            "site_map_coords_matched": 7,
            "site_map_coords_unknown": 1,
        },
    }
    return {
        "solarwinds.json": solarwinds_doc,
        "vcenters.json": vcenters_doc,
        "ad.json": ad_doc,
        "portal_config.json": portal_config_doc,
        "manifest.json": manifest_doc,
    }


def main():
    out_dir = os.path.dirname(os.path.abspath(__file__))
    docs = build_fixture()
    for fname, payload in docs.items():
        path = os.path.join(out_dir, fname)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, sort_keys=False)
            fh.write("\n")
    print("Generated field_148 fixture in %s:" % out_dir)
    print(json.dumps(docs["manifest.json"]["counts"], indent=2))


if __name__ == "__main__":
    main()
